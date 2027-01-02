#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Telegram 自动签到（手动单次执行 / 每日定时服务）。

不需要申请 api_id/api_hash：Playwright 驱动真实浏览器操作 web.telegram.org/k/，
扫码登录一次即可。多账号各自独立会话。

默认跑一次后退出；--schedule 常驻执行每日定时签到。

隐私保证：除正式签到的发送动作外，脚本不会向任何群聊/频道/私聊发送消息。

用法：
    python checkin.py                        跑一轮全部账号，跑完退出
    python checkin.py --account 主号          只跑指定账号
    python checkin.py --gui                  打开网页控制台（等价 python gui.py）
    python checkin.py --selftest             跑逻辑自检（不连接 Telegram）
    python checkin.py --recheck              只读补查今日未确认会话（不重发）
    python checkin.py --probe                只读体检账号登录与目标会话（不发送）
    python checkin.py --schedule             每日定时服务（无需打开 GUI）
    python checkin.py --notify-test          测试 Server酱微信推送
首次登录：python web_engine.py login 账号名（或 GUI 总览页点「扫码登录」）

代码结构：
    core/config.py    配置读写校验          core/state.py   运行状态持久化
    core/logic.py     纯逻辑（判定/归一）    core/history.py 打卡记录
    core/runner.py    签到执行器（多账号并行）
    web_engine.py     网页版引擎（Playwright）
    gui.py/gui.html   本地网页控制台
"""

import argparse
import asyncio
import inspect
import json
import logging
import os
import sys
import uuid

from core.config import load_config, read_config, validate_config
from core.locks import disable_windows_quick_edit
from core.log import setup_logging
from core.logic import (click_steps, collect_recheck_targets, collect_unsent_retry_targets,
                        group_actions, infer_method, judge_replies, merge_action_results)
from core.paths import configure_browser_path, visible_browser_available
from core.runner import ACTIVITY, _UI_LOCK, clean_title, run_probe_round, run_web_round
from core.state import load_state
from core.timeutil import now as local_now
from core import scheduler, notifications, messager, updater

log = logging.getLogger("checkin")


def selftest():
    """纯逻辑回归自检（不连接 Telegram）：python checkin.py --selftest"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ok = []

    def check(name, actual, expected):
        good = actual == expected
        ok.append(good)
        print(("  ✔ " if good else "  ✘ ") + f"{name}: {actual!r}"
              + ("" if good else f"（期望 {expected!r}）"))

    g_kw = {"success_keywords": ["签到成功，获得简介推广奖励",
                                 "签到失败，您今天已经签到过了"]}
    print("[判定] 群自定义词优先：")
    check("自定义成功词命中", judge_replies(g_kw, {}, ["签到成功，获得简介推广奖励；以账户记录为准"]), "success")
    check("自定义已签到=成功", judge_replies(g_kw, {}, ["签到失败，您今天已经签到过了。"]), "success")
    check("已打过卡=成功", judge_replies({}, {}, ["打卡失败，你今天已经打过卡了"]), "success")
    check("已经签过=成功", judge_replies({}, {}, ["签到失败，您今天已经签过了"]), "success")
    check("已完成签到=成功", judge_replies({}, {}, ["签到失败，您今日已完成签到"], ["签到失败，您今日已完成签到"]), "success")
    check("已完成打卡=成功", judge_replies({}, {}, ["打卡失败，今天已完成打卡"], ["打卡失败，今天已完成打卡"]), "success")
    check("无需重复打卡=成功", judge_replies({}, {}, ["打卡失败：今日无需重复打卡"]), "success")
    check("请勿重复签到=成功", judge_replies({}, {}, ["签到失败，请勿重复签到"]), "success")
    check("无词兜底全局失败", judge_replies({}, {}, ["签到失败"]), "failed")
    check("无词兜底全局成功", judge_replies({}, {}, ["签到成功"]), "success")
    check("都没命中=未确认", judge_replies({}, {}, ["你好呀"]), "unconfirmed")
    check("空反馈=未确认", judge_replies({}, {}, []), "unconfirmed")
    check("兜底全池忽略泛失败词", judge_replies({}, {}, ["本轮游戏失败扣款名单", "闲聊"]), "unconfirmed")
    check("回复我的池泛失败词生效", judge_replies({}, {}, [], ["操作失败，请重试"]), "failed")
    check("回复我的池成功词命中", judge_replies({}, {}, [], ["签到成功，积分加20"]), "success")
    print("[标题] 页面抓取的群名清洗：")
    check("PUA 图标字形清空", clean_title("\ue92b\ue921\ue92d"), "")
    check("正常群名保留", clean_title(" 示例助手 "), "示例助手")
    check("图标+文字只留文字", clean_title("\ue92b示例讨论群\ue92d"), "示例讨论群")

    print("[判定] 判定词支持 {n} 通配（数字每天变）：")
    real = ["你今天已经签到过了，是今天第 172 位签到。",
            "本次原奖励：+10 群金币",
            "🏅 今天第 172 位签到｜🔥 连续签到 2 天｜💰群金币余额 62389"]
    check("{n} 匹配今天的名次",
          judge_replies({"success_keywords": ["第 {n} 位签到"]}, {}, real), "success")
    check("{n} 匹配明天的名次",
          judge_replies({"success_keywords": ["第 {n} 位签到"]}, {},
                        ["你今天已经签到过了，是今天第 173 位签到。"]), "success")
    check("写死数字会失效（对照组）",
          judge_replies({"success_keywords": ["第 172 位签到"]}, {},
                        ["你今天已经签到过了，是今天第 173 位签到。"]), "unconfirmed")
    check("打卡说法也能通配",
          judge_replies({"success_keywords": ["第 {n} 位打卡"]}, {},
                        ["你今天已经打过卡了，是今天第 38 位打卡，明天再来即可。"]), "success")
    check("普通词仍是包含匹配",
          judge_replies({"success_keywords": ["已经签到过了"]}, {}, real), "success")
    check("{n} 也用于失败词",
          judge_replies({"fail_keywords": ["距下次签到还有 {n} 小时"]}, {},
                        ["签到失败，距下次签到还有 6 小时"]), "failed")
    check("X 与 {n} 等价",
          judge_replies({"success_keywords": ["第 X 位签到"]}, {}, real), "success")
    check("X 后面没空格也能命中",
          judge_replies({"success_keywords": ["第 X位签到"]}, {}, real), "success")
    check("X 不会被当占位符误伤字母词",
          judge_replies({"success_keywords": ["Xbox 群"]}, {}, ["Xbox 群 签到成功"]), "success")

    print("[归一] actions/老配置：")
    check("老单方式", group_actions({"chat": 1, "method": "text", "message": "签到"}),
          [{"method": "text", "message": "签到"}])
    check("多步 actions", [a["method"] for a in group_actions(
        {"chat": 1, "actions": [{"method": "image_text", "message": "打卡", "image": "x.png"},
                                {"method": "text", "message": "签到"}]})],
          ["image_text", "text"])
    check("空 actions 兜底", group_actions({"chat": 1, "actions": ["oops"], "method": "text"}),
          [{"method": "text"}])
    check("老配置识别图片", infer_method({"image": "a.jpg", "message": "打卡"}), "image_text")

    print("[汇总] 多动作合并：")
    m = merge_action_results([
        {"ok": True, "clicked": False, "with_image": True, "replies": ["打卡成功"],
         "error": None, "confirm": "success"},
        {"ok": True, "clicked": False, "with_image": False, "replies": ["签到成功"],
         "error": None, "confirm": "success"}])
    check("全 ok", m["ok"], True)
    check("带判定取最坏(全成功)", m["confirm"], "success")
    m_worst = merge_action_results([
        {"ok": True, "clicked": False, "with_image": False, "replies": [], "error": None,
         "confirm": "success"},
        {"ok": True, "clicked": False, "with_image": False, "replies": [], "error": None,
         "confirm": "failed"}])
    check("带判定取最坏(一败)", m_worst["confirm"], "failed")
    check("无判定字段按未确认", merge_action_results([
        {"ok": True, "clicked": False, "with_image": False, "replies": [], "error": None},
        {"ok": True, "clicked": False, "with_image": False, "replies": [], "error": None},
    ])["confirm"], "unconfirmed")
    m2 = merge_action_results([
        {"ok": True, "clicked": False, "with_image": False, "replies": [], "error": None},
        {"ok": False, "clicked": False, "with_image": False, "replies": [], "error": "超时"}])
    check("一步失败整体失败", m2["ok"], False)
    check("错误带动作序号", m2["error"], "动作2: 超时")
    check("按钮未找到的诊断不被吞", merge_action_results([
        {"ok": True, "clicked": False, "with_image": False, "error": None,
         "replies": ["⚠ 未找到按钮「确定签到」（第 1/1 级）"]}])["replies"],
          ["⚠ 未找到按钮「确定签到」（第 1/1 级）"])

    print("[校验] 配置：")
    check("method 拼写报错", "method" in (validate_config({"accounts": [
        {"name": "A", "groups": [{"chat": 1, "method": "txt"}]}]}) or ""), True)
    check("账号名冲突报错", "冲突" in (validate_config({"accounts": [
        {"name": "A/B", "groups": [{"chat": 1, "method": "text"}]},
        {"name": "A_B", "groups": [{"chat": 2, "method": "text"}]}]}) or ""), True)
    check("空群账号允许", validate_config({"accounts": [
        {"name": "T", "groups": []}]}) is None, True)

    print("[按钮] 多级按钮序列：")
    check("单按钮", click_steps({"click_button": "确定签到"}), ["确定签到"])
    check("多级按钮", click_steps({"click_button": ["确定签到", "领取奖励"]}),
          ["确定签到", "领取奖励"])
    check("空按钮", click_steps({}), [])

    print("[共用系统] 主签到群优先：")
    from core.runner import order_chain_members as _ord
    check("主签到群排到队头",
          [g["chat"] for g in _ord([{"chat": "1"}, {"chat": "2", "primary": True},
                                    {"chat": "3"}])],
          ["2", "1", "3"])
    check("没有主群时保持配置顺序",
          [g["chat"] for g in _ord([{"chat": "1"}, {"chat": "2"}])], ["1", "2"])
    check("主群本来就在最前时顺序不变",
          [g["chat"] for g in _ord([{"chat": "1", "primary": True}, {"chat": "2"}])],
          ["1", "2"])

    print("[共用系统] 一个签中 → 全组标记成功：")
    import core.runner as _R
    import core.state as _S
    _save, _hist = _S.save_state, _R.append_history
    _S.save_state = lambda st: None      # 纯内存，不落盘
    _R.append_history = lambda *a, **k: None
    try:
        from core.timeutil import now as _now
        _t = _now().strftime("%Y-%m-%d")
        _st = {}
        # A 先尝试并失败，B 成功，C 还没轮到
        _S.record_last(_st, "ACC", "A", {"ok": False, "confirm": "failed", "replies": []})
        _S.mark_done(_st, "ACC", "B", _t)
        _S.record_last(_st, "ACC", "B", {"ok": True, "confirm": "success",
                                         "replies": ["签到成功"]})
        _R.share_result_to_members(_st, "ACC", _t, "sys",
                                   [{"chat": "A"}, {"chat": "B"}, {"chat": "C"}], "B")
        _conf = {c: _st["_last"]["ACC"][c]["confirm"] for c in ("A", "B", "C")}
        check("之前失败的成员被覆盖成成功", _conf["A"], "success")
        check("成功者本身保持成功", _conf["B"], "success")
        check("没跑到的成员也标记成功", _conf["C"], "success")
        check("全组都记成今日已完成",
              all(_st["ACC"][c] == _t for c in ("A", "B", "C")), True)
        check("代签保留来源与成功反馈",
              _st["_last"]["ACC"]["A"]["shared_from"]["chat"] == "B"
              and "签到成功" in _st["_last"]["ACC"]["A"]["detail"], True)
    finally:
        _S.save_state, _R.append_history = _save, _hist

    print()
    if all(ok):
        print(f"✅ 自检全部通过（{len(ok)} 项）")
        return 0
    print(f"❌ 自检有 {ok.count(False)} 项失败")
    return 1


def parse_only(argv):
    """解析 --account 参数。"""
    if "--account" in argv:
        i = argv.index("--account")
        if i + 1 >= len(argv):
            sys.exit("--account 后面要跟账号名，例如：python checkin.py --account 主号")
        return argv[i + 1]
    return None


def _prepare_account_scope(only=None):
    setup_logging()
    cfg = load_config()
    if only is None:
        only = parse_only(sys.argv[1:])
    if not cfg.get("accounts"):
        sys.exit("尚未配置账号，请先打开控制台添加账号与会话")
    if only and only not in {a["name"] for a in cfg["accounts"]}:
        sys.exit(f"找不到账号：{only}")
    return cfg, only


async def main(only=None):
    cfg, only = _prepare_account_scope(only)
    state = load_state()
    round_date = f"{local_now(cfg):%Y-%m-%d}"

    log.info("开始签到%s（单次执行，跑完即退出）",
             f"（账号：{only}）" if only else "")
    try:
        retry_map = await run_web_round(cfg, state, only, today=round_date)
    except asyncio.CancelledError:
        try:
            fresh_state = load_state()
        except Exception:
            fresh_state = state
        await notifications.notify_round(cfg, fresh_state, only=only, cancelled=True, today=round_date)
        raise
    except RuntimeError as error:
        if "正在被其他进程使用" in str(error):
            log.warning("%s", error)
            return 1
        try:
            fresh_state = load_state()
        except Exception:
            fresh_state = state
        await notifications.notify_round(cfg, fresh_state, only=only, error='任务异常', today=round_date)
        raise
    except Exception:
        try:
            fresh_state = load_state()
        except Exception:
            fresh_state = state
        await notifications.notify_round(cfg, fresh_state, only=only, error='任务异常', today=round_date)
        raise
    await notifications.notify_round(cfg, load_state(), only=only, today=round_date)
    if retry_map:
        log.warning("有未确认或未成功的会话（已发送项请先 --recheck 只读补查，勿盲目重发）：%s", retry_map)
    else:
        log.info("本轮全部完成")
    linked_presets = [
        t for t in messager.load_tasks(cfg)
        if isinstance(t, dict) and t.get('join_checkin') and (only is None or t.get('account') == only)
    ]
    if linked_presets:
        msg_svc = messager.MessagerService(lambda: cfg, lambda: False)
        try:
            vis_ok = visible_browser_available() and not bool(cfg.get('web_headless', False))
            show_br = False if cfg.get('web_headless', False) else None
            enqueue_res = msg_svc.enqueue_checkin_tasks(
                cfg,
                asyncio.get_running_loop(),
                accounts=[only] if only else None,
                visible_ok=vis_ok,
                show_browser=show_br,
                triggered_by_checkin=True,
                scheduled_run=False,
            )
            if enqueue_res.get('queued'):
                log.info('[签到联动发言] 签到已完成，已启动 %d 个关联发言任务', enqueue_res['queued'])
                await msg_svc.wait_all_done()
            elif enqueue_res.get('deferred'):
                log.info('[签到联动发言] %d 个关联发言方案已配置预约时段，请保持后台定时服务（--gui 或 --schedule）运行以按预约时间自动发送', enqueue_res['deferred'])
        except Exception as msg_err:
            log.warning('[签到联动发言] 关联发言执行异常，不影响本轮签到结果：%s', msg_err)
        finally:
            await msg_svc.shutdown()
    return 1 if retry_map else 0


def _merge_unresolved_retry_map(cfg, fresh_state, today, prev_retry_map, sub_retry, *, attempted_targets=None, only=None, accounts=None):
    merged_retry = {}
    last_all = fresh_state.get('_last') or {}
    selected_set = set(accounts) if accounts else None
    prev_map = prev_retry_map or {}
    sub_map = sub_retry or {}
    targets_map = attempted_targets or {}
    for acc in cfg.get('accounts') or []:
        if not isinstance(acc, dict):
            continue
        aname = acc.get('name') or ''
        if not only and acc.get('enabled') is False:
            continue
        if not aname or (only and aname != only) or (selected_set is not None and aname not in selected_set):
            continue
        done_acc = fresh_state.get(aname) or {}
        acc_last = last_all.get(aname) or {}
        attempted_set = {str(x) for x in (targets_map.get(aname) or [])}
        sub_set = {str(x) for x in (sub_map.get(aname) or [])}
        prev_set = {str(x) for x in (prev_map.get(aname) or [])}
        unresolved = []
        for grp in acc.get('groups') or []:
            if not isinstance(grp, dict) or grp.get('enabled') is False:
                continue
            cid = str(grp.get('chat') or '')
            if not cid:
                continue
            prev = acc_last.get(cid) if isinstance(acc_last, dict) else None
            is_ok = (
                isinstance(done_acc, dict)
                and done_acc.get(cid) == today
                and (not isinstance(prev, dict) or prev.get('date') != today or prev.get('confirm') == 'success')
            )
            if is_ok:
                continue
            if cid in attempted_set:
                if cid in sub_set:
                    unresolved.append(cid)
            elif isinstance(prev, dict) and prev.get('date') == today and prev.get('confirm') != 'success':
                unresolved.append(cid)
            elif cid in prev_set or cid in sub_set:
                unresolved.append(cid)
        if unresolved:
            merged_retry[aname] = unresolved
    return merged_retry


def _round_accepts_kw(fn, kw_name):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return kw_name in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


def _round_accepts_today(fn):
    return _round_accepts_kw(fn, 'today')


async def maybe_auto_retry_unsent(run_round_fn, cfg, retry_map, *, today, accounts=None, only=None, sleep_fn=asyncio.sleep, lock_held=False):
    """每日定时签到后若存在确凿未发出（sent=False）且属于瞬时超时/网络抖动的失败项，冷却后安全自动补试一轮。"""
    schedule = cfg.get('schedule') if isinstance(cfg.get('schedule'), dict) else {}
    if not retry_map or not bool(schedule.get('auto_retry_failed', True)):
        return load_state(), retry_map
    state = load_state()
    targets = collect_unsent_retry_targets(cfg, state, today, only=only, accounts=accounts)
    if not targets:
        return state, retry_map
    raw_delay = schedule.get('auto_retry_delay_seconds', 30)
    delay = max(0, min(300, int(30 if raw_delay is None else raw_delay)))
    total_chats = sum(len(v) for v in targets.values())
    log.info('[瞬时故障补试] 本轮有 %d 个账号共 %d 个未发送瞬时失败会话，将在 %d 秒后安全补跑一次', len(targets), total_chats, delay)
    if delay > 0:
        with _UI_LOCK:
            ACTIVITY['act'] = f'等待瞬时故障补试（{delay}s）'
        try:
            await sleep_fn(delay)
        finally:
            with _UI_LOCK:
                if ACTIVITY.get('act', '').startswith('等待瞬时故障补试'):
                    ACTIVITY['act'] = ''
    state = load_state()
    targets = collect_unsent_retry_targets(cfg, state, today, only=only, accounts=accounts)
    if not targets:
        return state, retry_map
    try:
        extra_kw = {}
        if _round_accepts_today(run_round_fn):
            extra_kw['today'] = today
        if lock_held and _round_accepts_kw(run_round_fn, 'lock_held'):
            extra_kw['lock_held'] = True
        sub_retry = await run_round_fn(
            cfg,
            state,
            only=only,
            chats_by_account=targets,
            accounts=accounts,
            recheck=False,
            **extra_kw,
        )
        fresh_state = load_state()
        merged_retry = _merge_unresolved_retry_map(
            cfg,
            fresh_state,
            today,
            retry_map,
            sub_retry,
            attempted_targets=targets,
            only=only,
            accounts=accounts,
        )
        return fresh_state, merged_retry
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception('[瞬时故障补试] 安全补跑执行异常，保留原执行记录继续后续流程')
        return load_state(), retry_map


async def maybe_auto_recheck(run_round_fn, cfg, retry_map, *, today, accounts=None, only=None, sleep_fn=asyncio.sleep, lock_held=False):
    """每日定时签到后如仍存在未确认且可安全补查的会话，延迟执行一次只读补查（不重发）。"""
    schedule = cfg.get('schedule') if isinstance(cfg.get('schedule'), dict) else {}
    if not retry_map or not bool(schedule.get('auto_recheck', True)):
        return load_state(), retry_map
    state = load_state()
    targets = collect_recheck_targets(cfg, state, today, only=only, accounts=accounts)
    if not targets:
        return state, retry_map
    raw_delay = schedule.get('auto_recheck_delay_seconds', 45)
    delay = max(0, min(300, int(45 if raw_delay is None else raw_delay)))
    log.info('[自动补查] 本轮有 %d 个账号存在未确认会话，将在 %d 秒后执行只读补查（不重发消息）', len(targets), delay)
    if delay > 0:
        with _UI_LOCK:
            ACTIVITY['act'] = f'等待自动只读补查（{delay}s）'
        try:
            await sleep_fn(delay)
        finally:
            with _UI_LOCK:
                if ACTIVITY.get('act', '').startswith('等待自动只读补查'):
                    ACTIVITY['act'] = ''
    state = load_state()
    targets = collect_recheck_targets(cfg, state, today, only=only, accounts=accounts)
    if not targets:
        return state, retry_map
    try:
        extra_kw = {}
        if _round_accepts_today(run_round_fn):
            extra_kw['today'] = today
        if lock_held and _round_accepts_kw(run_round_fn, 'lock_held'):
            extra_kw['lock_held'] = True
        next_retry = await run_round_fn(
            cfg,
            state,
            only=only,
            chats_by_account=targets,
            accounts=accounts,
            recheck=True,
            **extra_kw,
        )
        fresh_state = load_state()
        merged_retry = _merge_unresolved_retry_map(
            cfg,
            fresh_state,
            today,
            retry_map,
            next_retry,
            attempted_targets=targets,
            only=only,
            accounts=accounts,
        )
        return fresh_state, merged_retry
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception('[自动补查] 只读补查执行异常，将按当前已确认结果继续')
        return load_state(), retry_map


async def recheck_main(only=None):
    cfg, only = _prepare_account_scope(only)
    state = load_state()
    today = f"{local_now(cfg):%Y-%m-%d}"
    chats_by_account = collect_recheck_targets(cfg, state, today, only=only)
    if not chats_by_account:
        log.info("今日没有待补查的未确认会话")
        return 0
    log.info("开始只读补查%s（不重发消息）", f"（账号：{only}）" if only else "")
    try:
        retry_map = await run_web_round(cfg, state, only=only, chats_by_account=chats_by_account, recheck=True, today=today)
    except RuntimeError as error:
        if "正在被其他进程使用" in str(error):
            log.warning("%s", error)
            return 1
        raise
    if retry_map:
        log.warning("补查后仍有未确认会话：%s", retry_map)
    else:
        log.info("待补查会话已全部确认")
    return 1 if retry_map else 0


async def probe_main(only=None):
    cfg, only = _prepare_account_scope(only)
    log.info("开始只读体检%s（不发送消息）", f"（账号：{only}）" if only else "")
    try:
        report = await run_probe_round(cfg, only=only)
    except RuntimeError as error:
        if "正在被其他进程使用" in str(error):
            log.warning("%s", error)
            return 1
        raise
    print(json.dumps(report, ensure_ascii=False, indent=2))
    summary = report.get("summary") or {}
    return 0 if (not summary.get("bad") and not summary.get("account_errors")) else 1


async def scheduled_main():
    setup_logging()
    checkin_busy = False
    msg_svc = messager.MessagerService(read_config, lambda: checkin_busy)

    def _sched_visible_ok():
        try:
            cfg = read_config()
            sch = cfg.get('schedule') if isinstance(cfg.get('schedule'), dict) else {}
            return (not bool(sch.get('headless', True))) and visible_browser_available()
        except (Exception, SystemExit):
            return False

    def _on_messager_sched_acquired(eff_loop):
        try:
            boot_cfg = read_config()
        except (Exception, SystemExit):
            boot_cfg = {}
        boot_sch = boot_cfg.get('schedule') if isinstance(boot_cfg.get('schedule'), dict) else {}
        msg_svc.resume_boot_interrupted(
            boot_cfg,
            eff_loop,
            visible_ok=_sched_visible_ok(),
            show_browser=False if boot_sch.get('headless', True) else None,
        )

    async def submit(cfg, current):
        nonlocal checkin_busy
        if updater.is_updater_locked() or updater.get_update_progress().get('in_progress'):
            return False
        job_id = uuid.uuid4().hex
        schedule = cfg.get('schedule') if isinstance(cfg.get('schedule'), dict) else {}
        selected = schedule.get('accounts', [])
        from core.timeutil import date_for
        round_date = date_for(cfg, current) if current is not None else f"{local_now(cfg):%Y-%m-%d}"
        should_enqueue_linked = False
        async with msg_svc.yield_for_checkin(timeout=90.0):
            # Reserve the round before claiming. Another GUI/CLI round can finish first.
            from core.locks import FileLock
            try:
                reserve = FileLock(scheduler.BASE_DIR / 'data' / 'locks' / 'round.lock').acquire()
            except RuntimeError:
                return False
            if updater.is_updater_locked() or updater.get_update_progress().get('in_progress'):
                reserve.release()
                return False
            state = None
            status, error = 'completed', ''
            try:
                try:
                    # 礼让发言浏览器等待最多可达 90 秒，拿到轮次锁后重取当前时间防 23:59:55→00:01 跨午夜写错日期触发连发
                    effective_now = local_now(cfg) if current is not None else None
                    if effective_now is not None and current is not None:
                        if date_for(cfg, effective_now) != date_for(cfg, current):
                            if not scheduler.is_due(cfg, scheduler.read_runtime(), effective_now):
                                return False
                            current = effective_now
                            round_date = date_for(cfg, effective_now)
                    if not scheduler.claim(cfg, job_id, current):
                        return False
                    cfg = dict(cfg)
                    cfg['web_headless'] = schedule.get('headless', True)
                    checkin_busy = True
                    scheduler.complete(job_id, 'running', cfg=cfg)
                    state = load_state()
                    retry_map = await run_web_round(
                        cfg, state, accounts=selected, today=round_date, lock_held=True
                    )
                    if retry_map:
                        state, retry_map = await maybe_auto_retry_unsent(
                            run_web_round, cfg, retry_map, today=round_date, accounts=selected, lock_held=True
                        )
                    if retry_map:
                        state, _ = await maybe_auto_recheck(
                            run_web_round, cfg, retry_map, today=round_date, accounts=selected, lock_held=True
                        )
                finally:
                    reserve.release()
            except asyncio.CancelledError:
                status = 'cancelled'
                try:
                    fresh_state = load_state()
                except Exception:
                    fresh_state = state or {}
                await notifications.notify_round(cfg, fresh_state, accounts=selected, cancelled=True, source='每日定时签到', today=round_date)
                raise
            except Exception as failure:
                status, error = 'failed', str(failure)
                log.exception("定时签到任务执行失败")
                try:
                    fresh_state = load_state()
                except Exception:
                    fresh_state = state
                if fresh_state is not None:
                    await notifications.notify_round(cfg, fresh_state, accounts=selected, error='任务异常', source='每日定时签到', today=round_date)
                elif (cfg.get('notifications') or {}).get('enabled'):
                    await asyncio.to_thread(
                        notifications.send, '❌ 签到任务中断',
                        '## 📋 签到结果\n\n> ❌ 定时签到未能读取运行状态，已停止执行；请在控制台核对状态文件与运行日志。',
                        cfg=cfg, short='定时签到任务异常中断',
                    )
            else:
                try:
                    fresh_state = load_state()
                except Exception:
                    fresh_state = state or {}
                await notifications.notify_round(cfg, fresh_state, accounts=selected, source='每日定时签到', today=round_date)
                should_enqueue_linked = True
            finally:
                checkin_busy = False
                scheduler.complete(job_id, status, error, cfg)
        if should_enqueue_linked:
            try:
                sched_headless = bool(schedule.get('headless', True))
                vis_ok = (not sched_headless) and visible_browser_available()
                enqueue_res = msg_svc.enqueue_checkin_tasks(
                    cfg,
                    asyncio.get_running_loop(),
                    accounts=selected if selected else None,
                    visible_ok=vis_ok,
                    show_browser=False if sched_headless else None,
                    triggered_by_checkin=True,
                )
                if enqueue_res.get('queued'):
                    log.info('[签到联动发言] 每日定时签到已完成，已自动入队 %d 个关联发言任务', enqueue_res['queued'])
                elif enqueue_res.get('deferred'):
                    log.info('[签到联动发言] 每日定时签到已完成，%d 个带预约时间的关联发言方案将按各自预约时间准点执行', enqueue_res['deferred'])
            except Exception:
                log.exception('[签到联动发言] 每日定时签到后入队关联发言任务失败')
        return True

    restart_exit = False
    restart_res = {}
    sched_task = None
    msg_task = None
    upd_svc = None

    def _request_restart(res):
        nonlocal restart_exit, restart_res
        restart_exit = True
        restart_res = dict(res or {})
        log.info('[自动更新] 已完成版本 v%s 升级，准备退出当前定时服务以启用新版本', restart_res.get('applied_version', ''))
        if upd_svc is not None:
            upd_svc.stop()
        if sched_task is not None and not sched_task.done():
            sched_task.cancel()
        if msg_task is not None and not msg_task.done():
            msg_task.cancel()

    upd_svc = updater.AutoUpdateScheduler(
        read_config,
        lambda: checkin_busy or msg_svc.active,
        on_restart_requested=_request_restart,
    )

    log.info('每日定时服务已启动；按配置时间执行，Ctrl+C 停止')
    sched_task = asyncio.create_task(scheduler.DailyScheduler(read_config, submit).run())
    msg_task = asyncio.create_task(msg_svc.run_scheduler(visible_ok_fn=_sched_visible_ok, on_acquired=_on_messager_sched_acquired))
    upd_task = asyncio.create_task(upd_svc.run())
    all_tasks = (sched_task, msg_task, upd_task)
    try:
        done, pending = await asyncio.wait(all_tasks, return_when=asyncio.FIRST_COMPLETED)
        if not restart_exit:
            for finished in done:
                exc = finished.exception()
                if exc is not None and not isinstance(exc, asyncio.CancelledError):
                    log.error('定时守护子任务意外退出，正在中止服务以便重启恢复：%s', exc)
                    for other in pending:
                        other.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                    raise exc
            if pending:
                results = await asyncio.gather(*pending, return_exceptions=True)
                if not restart_exit:
                    for item in results:
                        if isinstance(item, BaseException) and not isinstance(item, asyncio.CancelledError):
                            raise item
        elif pending:
            for other in pending:
                other.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
    except BaseException:
        for t in all_tasks:
            if t is not None and not t.done():
                t.cancel()
        await asyncio.gather(*all_tasks, return_exceptions=True)
        raise
    finally:
        if upd_svc is not None:
            upd_svc.stop()
        await msg_svc.shutdown(timeout=15.0)
    if restart_exit and not updater.is_systemd_managed():
        try:
            swap_plan = restart_res.get('swap_plan_path')
            if swap_plan:
                new_pid = updater.spawn_deferred_swap_helper(swap_plan, relaunch=True)
                log.info('[自动更新] 已启动退出后替换器并准备拉起新版本定时守护进程（辅助 PID=%s）', new_pid)
            else:
                new_pid = updater.spawn_replacement_process()
                log.info('[自动更新] 已拉起新版本定时守护进程（PID=%s）', new_pid)
        except Exception:
            log.exception('[自动更新] 拉起新版本定时守护进程失败，请手动重启 --schedule')
    return 0


def _parse_cli(argv):
    parser = argparse.ArgumentParser(description='Telegram 自动签到')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--gui', action='store_true', help='打开网页控制台')
    mode.add_argument('--selftest', action='store_true', help='跑逻辑自检（不连接 Telegram）')
    mode.add_argument('--schedule', action='store_true', help='每日定时服务（无需打开 GUI）')
    mode.add_argument('--recheck', action='store_true', help='只读补查今日未确认项（不重发）')
    mode.add_argument('--probe', action='store_true', help='只读体检账号登录与目标会话（不发送）')
    mode.add_argument('--notify-test', action='store_true', help='测试 Server酱微信推送')
    parser.add_argument('--account', help='只跑指定账号（用于单次签到、--recheck 或 --probe）')
    args = parser.parse_args(argv)
    if args.account and (args.gui or args.selftest or args.schedule or args.notify_test):
        parser.error('--account 仅可用于单次执行签到、--recheck 或 --probe')
    return args


if __name__ == "__main__":
    disable_windows_quick_edit()
    configure_browser_path()
    args = _parse_cli(sys.argv[1:])
    if args.gui:
        import gui
        gui.run()
    elif args.selftest:
        sys.exit(selftest())
    elif args.notify_test:
        setup_logging()
        result = notifications.send_preview(load_config(), load_state())
        sys.exit(0 if result['ok'] else 1)
    else:
        coro = (
            scheduled_main() if args.schedule
            else recheck_main(args.account) if args.recheck
            else probe_main(args.account) if args.probe
            else main(args.account)
        )
        try:
            sys.exit(asyncio.run(coro))
        except KeyboardInterrupt:
            print("\n已中断")
            sys.exit(130)
