"""Manual, cancellable check-in rounds with per-action evidence and reliable failures."""
import asyncio
import copy
import inspect
import json
import logging
import random
import re
import threading
import time
from contextvars import ContextVar

from .paths import BASE_DIR, resolve_image_path
from .proxy import is_real_web_engine
from .config import clean_title
from .history import append_history
from .locks import FileLock, LockBusyError
from .logic import (click_steps, delay_range, group_actions, infer_method,
                    judge_replies, merge_action_results, pick, pick_result_reply, status_of, recheck_eligible)
from .migration import resolve_max_concurrency
from .state import load_state, prune_state, record_last, record_title
from .storage import atomic_write
from .timeutil import now as local_now, set_timezone, reset_timezone

log = logging.getLogger('checkin')
_UI_LOCK = threading.RLock()
ACTIVITY = {'act': '', 'accounts': {}}
CAPTURE = {'items': [], 'window': 0}
PROBE = {'running': False, 'progress': '', 'result': None, 'started': ''}
_LAUNCH_SEM = ContextVar('checkin_launch_sem', default=None)
_WORKER_SEM = ContextVar('checkin_worker_sem', default=None)


def ui_snapshot():
    with _UI_LOCK:
        return copy.deepcopy(ACTIVITY.get('accounts', {})), copy.deepcopy(PROBE), str(ACTIVITY.get('act', ''))


def order_chain_members(members):
    return sorted(members, key=lambda group: 0 if group.get('primary') else 1)


def _jsonable(value):
    if isinstance(value, set):
        return sorted(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


def save_capture():
    if not CAPTURE['items']:
        return None
    path = BASE_DIR / 'logs' / f'capture-{local_now():%Y%m%d-%H%M%S-%f}.json'
    items = list({(r['account'], r['chat']): r for r in CAPTURE['items']}.values())
    payload = {'time': f'{local_now():%Y-%m-%d %H:%M:%S}',
               'window_seconds': CAPTURE['window'], 'total_groups': len(items),
               'items': items}
    atomic_write(path, json.dumps(_jsonable(payload), ensure_ascii=False, indent=2))
    return path


def _progress(name, stage, group=None, **extra):
    item = {'stage': stage, 'chat': str((group or {}).get('chat', '')),
            'name': (group or {}).get('title') or str((group or {}).get('chat', '')), **extra}
    with _UI_LOCK:
        ACTIVITY['accounts'][name] = item
        ACTIVITY['act'] = f'[{name}] {stage}：{item["name"]}'


def share_result_to_members(state, name, today, system, members, winner_chat):
    shared = {}
    winner = state.get('_last', {}).get(name, {}).get(str(winner_chat), {})
    winner_name = winner.get('name') or next((g.get('title') for g in members if str(g['chat']) == str(winner_chat)), None) or str(winner_chat)
    for group in members:
        if group.get('enabled') is False:
            continue
        chat = str(group.get('chat'))
        previous = state.get('_last', {}).get(name, {}).get(chat, {})
        if chat == str(winner_chat) or (state.get(name, {}).get(chat) == today and previous.get('confirm') == 'success'):
            continue
        result = {'name': group.get('title') or chat, 'chat': chat, 'ok': True,
                  'confirm': 'success', 'clicked': False, 'with_image': False,
                  'error': None, 'sent': bool(previous.get('sent')), 'stage': 'completed', 'source': 'shared',
                  'draft_warning': previous.get('draft_warning') or '',
                  'shared_from': {'chat': str(winner_chat), 'name': winner_name},
                  'replies': [f'共用系统「{system}」已由「{winner_name}」完成签到', *winner.get('replies', [])],
                  'evidence': winner.get('evidence', [])}
        record_last(state, name, chat, result, mark_date=today, today=today)
        append_history(name, result)
        CAPTURE['items'].append({'account': name, **result})
        shared[chat] = result
    return shared


def _result(group, actions, engine=None, error=None, cfg=None):
    merged = merge_action_results(actions) if actions else {'ok': False, 'clicked': False, 'with_image': False, 'error': None}
    confirms = [action.get('confirm', 'unconfirmed') for action in actions]
    has_uncertain_dispatch = any(
        action.get('confirm') == 'unconfirmed' and action.get('sent') is not False
        for action in actions
    )
    confirm = 'failed' if error or not merged['ok'] else ('failed' if 'failed' in confirms else 'unconfirmed' if 'unconfirmed' in confirms else 'success')
    if has_uncertain_dispatch and confirm == 'failed':
        confirm = 'unconfirmed'
    if confirm == 'success' and any(action.get('buttons_complete') is False for action in actions):
        confirm = 'unconfirmed'
    trusted = [text for action in actions for text in action.get('trusted_replies', [])]
    replies = [text for action in actions for text in action.get('replies', [])]
    evidence = [item for action in actions for item in action.get('evidence', [])]
    actual_error = str(error) if error else merged.get('error')
    if any(action.get('sent') is True for action in actions):
        sent = True
    elif any(action.get('sent') is None for action in actions):
        sent = None
    else:
        sent = False
    warning = '；'.join(action['warning'] for action in actions if action.get('warning'))
    act_draft_warns = [action['draft_warning'] for action in actions if action.get('draft_warning')]
    eng_draft_warn = getattr(engine, 'last_draft_warning', None) or ''
    if eng_draft_warn and eng_draft_warn not in act_draft_warns and not any(eng_draft_warn in w for w in act_draft_warns):
        act_draft_warns.append(eng_draft_warn)
    draft_warning = '；'.join(dict.fromkeys(act_draft_warns))
    sources = {item.get('source') for item in evidence}
    source = next((kind for kind in ('button_popup', 'reply_to_sent', 'mention_self', 'private_chat') if kind in sources), 'unknown')
    waiting = '已点击按钮，尚未取得可关联的反馈' if any(action.get('button_only') for action in actions) else '已发送，尚未捕获与本轮消息关联的签到反馈'
    fallback_text = waiting if sent is True else ('发送结果待核对，请先检查 Telegram，不要直接重发' if sent is None else '')
    return {'chat': str(group['chat']), 'name': group.get('title') or str(group['chat']),
            'ok': merged['ok'] and not error, 'confirm': confirm,
            'clicked': merged['clicked'], 'with_image': merged['with_image'],
            'sent': sent, 'error': actual_error, 'stage': 'failed' if confirm == 'failed' else 'completed' if confirm == 'success' else 'awaiting_confirmation',
            'draft_warning': draft_warning,
            'source': source, 'replies': trusted, 'raw_replies': replies, 'evidence': evidence,
            'actions': _jsonable(actions),
            'result_text': '' if actual_error else pick_result_reply(group, cfg or {}, trusted, confirm) or warning or fallback_text,
            'expected_peer': getattr(engine, '_expected_peer', None),
            'actual_peer': getattr(engine, '_last_actual_peer', None)}


def _store(state, name, group, result, today, history=True, *, preserve_prior_mark=False):
    # An unconfirmed send is remembered to prevent accidental duplicate sends.
    # 当确凿未发送（sent is False 且未达成功/待核对）时，仅当本群此前当日无已签标记才回滚本轮 checkpoint 预写的当日标记。
    if result['confirm'] in ('success', 'unconfirmed') or result.get('sent') is not False:
        mark_date = today
    elif preserve_prior_mark:
        mark_date = today
    else:
        mark_date = False
    record_last(state, name, result['chat'], result, mark_date=mark_date, today=today)
    if history:
        append_history(name, result)
    log.info('[%s] %s：%s%s', name, result['name'], status_of(result), f'，{result["error"]}' if result.get('error') else '')


def _accepts_kw(fn, name):
    params = inspect.signature(fn).parameters.values()
    return any(p.name == name or p.kind == inspect.Parameter.VAR_KEYWORD for p in params)


async def _send_group_actions(engine, state, name, group, cfg, lo, hi, today=None):
    from web_engine import AccountFrozenError, ChatRestrictedError, TopicSelectionError
    engine.last_draft_warning = None
    today = today or f'{local_now():%Y-%m-%d}'
    configured_actions = group_actions(group)
    all_button_only = bool(configured_actions) and all((a.get('method') or infer_method(a)) == 'button_only' for a in configured_actions)
    _progress(name, '打开会话', group)
    open_kwargs = {'require_composer': False} if all_button_only and _accepts_kw(engine.open_chat, 'require_composer') else {}
    for attempt in range(2):
        try:
            await engine.open_chat(str(group['chat']), group.get('title'), group.get('topic'), group.get('folder'), group.get('topic_id'), **open_kwargs)
            break
        except (TopicSelectionError, AccountFrozenError, ChatRestrictedError):
            raise
        except RuntimeError as error:
            if attempt == 0 and re.search(r'超过\s*\d+\s*秒', str(error)):
                log.warning('[%s] %s 首次打开超时（未发送），重试一次', name, group.get('title') or group['chat'])
                await asyncio.sleep(1.0)
                continue
            raise
    await engine.assert_destination()
    cancelled_holder = {}
    if all_button_only:
        try:
            return await _execute_group_actions(engine, state, name, group, cfg, lo, hi, today=today, cancelled_holder=cancelled_holder)
        except asyncio.CancelledError:
            if 'result' in cancelled_holder:
                _store(state, name, group, cancelled_holder['result'], today)
            raise
    try:
        async with engine.preserve_draft():
            outcome = await _execute_group_actions(engine, state, name, group, cfg, lo, hi, today=today, cancelled_holder=cancelled_holder)
    except asyncio.CancelledError:
        if 'result' in cancelled_holder:
            cancelled_result = cancelled_holder['result']
            if engine.last_draft_warning:
                cancelled_result['draft_warning'] = '；'.join(filter(None, (cancelled_result.get('draft_warning'), engine.last_draft_warning)))
            _store(state, name, group, cancelled_result, today)
        elif engine.last_draft_warning:
            cancelled_result = _result(group, [], engine, '用户取消任务，原草稿未完全恢复，请人工核对', cfg=cfg)
            cancelled_result['draft_warning'] = engine.last_draft_warning
            _store(state, name, group, cancelled_result, today)
        raise
    if engine.last_draft_warning and outcome[1]:
        outcome[1][-1]['draft_warning'] = engine.last_draft_warning
    return outcome


async def _wait_until(deadline):
    # Some event loops can wake a timer before its requested deadline.
    while (remaining := deadline - time.monotonic()) > 0:
        await asyncio.sleep(remaining)


def _group_reply_wait(group, cfg):
    raw = (group or {}).get('reply_wait_seconds')
    return float(raw if raw is not None else (cfg or {}).get('reply_wait_seconds', 6))


async def _watch_feedback(engine, boundary, group, cfg, *, sent_mids, started_at=None, min_wait=0.0, max_wait=None, **extra):
    configured_wait = _group_reply_wait(group, cfg)
    wait_seconds = max(configured_wait, min_wait) if configured_wait >= 1.0 else configured_wait
    if max_wait is not None:
        wait_seconds = min(wait_seconds, float(max_wait))
    return await engine.watch_new_incoming(
        boundary, wait_seconds,
        group.get('reply_mode') or cfg.get('reply_mode') or 'reply_only',
        idle_after=0.8,
        sent_mids=sent_mids, started_at=started_at,
        is_complete=lambda trusted: judge_replies(group, cfg, trusted, trusted) != 'unconfirmed',
        **extra)


def _reconcile_action_warning(action):
    if not action.get('warning'):
        return
    has_server_mid = any('.' not in str(m) for m in (action.get('sent_mids') or []))
    if has_server_mid or action.get('confirmed_by_reply') or action.get('confirm') != 'unconfirmed':
        if action.get('buttons_complete') is False and not action.get('button_only'):
            action['warning'] = '必需按钮尚未完成，请核对原消息，不要重新发送口令'
        else:
            action.pop('warning', None)


def _judge_action(group, cfg, action):
    confirm = judge_replies(group, cfg, action['replies'], action['trusted_replies'])
    return 'unconfirmed' if confirm == 'success' and action.get('buttons_complete') is False else confirm


def _is_browser_crash_error(error):
    """Return True when an exception indicates the Playwright page/context/browser crashed or closed."""
    if error is None:
        return False
    cls_name = type(error).__name__
    msg = str(error).lower()
    if cls_name == 'TargetClosedError':
        return True
    return any(sig in msg for sig in (
        'target page, context or browser has been closed',
        'browser has been closed',
        'page crashed',
        'execution context was destroyed',
        'connection closed while reading from the driver',
        'target closed',
    ))


def _clear_engine_peer_state(engine):
    if engine is None:
        return
    if hasattr(engine, '_dispatch_attempted'):
        engine._dispatch_attempted = False
    if hasattr(engine, '_expected_peer'):
        engine._expected_peer = None
    if hasattr(engine, '_last_actual_peer'):
        engine._last_actual_peer = None
    if hasattr(engine, '_active_mids'):
        engine._active_mids = None
    if hasattr(engine, '_last_button_mid'):
        engine._last_button_mid = None
    if hasattr(engine, '_last_button_initial_text'):
        engine._last_button_initial_text = None
    if hasattr(engine, '_last_button_initial_buttons'):
        engine._last_button_initial_buttons = None
    if hasattr(engine, '_jumped_button_slice'):
        engine._jumped_button_slice = False


async def _refresh_boundary_after_wait(engine, boundary):
    if not (isinstance(boundary, dict) and boundary.get('peer') and hasattr(engine, 'page') and getattr(engine, 'page', None) and hasattr(engine, '_IN_COLLECT_JS')):
        return
    try:
        obs = await engine.page.evaluate(engine._IN_COLLECT_JS, {'peer': boundary['peer'], 'reset': False})
        seen_set = {str(m) for m in (boundary.get('seen') or ())}
        items = obs.get('items') or []
        seen_set.update(str(it['mid']) for it in items if it.get('mid') is not None)
        boundary['seen'] = sorted(seen_set)
        boundary['cutoff'] = max(float(boundary.get('cutoff') or 0.0), time.time())
        try:
            from web_engine import _short_mid_int
            peer_str = str(boundary.get('peer') or '')
            cur_max = int(boundary.get('max_mid') or 0)
            for it in items:
                sm = _short_mid_int(peer_str, it.get('mid'))
                if sm > cur_max:
                    cur_max = sm
            if cur_max > 0:
                boundary['max_mid'] = cur_max
        except Exception:
            pass
    except Exception:
        pass


async def _execute_group_actions(engine, state, name, group, cfg, lo, hi, today=None, cancelled_holder=None):
    """Each required action has its own boundary, sent IDs, confirmation and error."""
    import web_engine
    from web_engine import ChatRestrictedError
    today = today or f'{local_now():%Y-%m-%d}'
    info = await engine.opened_chat_info()
    title = clean_title(info.get('title'))
    if len(title) >= 2 and not group.get('topic'):
        record_title(state, str(group['chat']), title)
    mode = group.get('reply_mode') or cfg.get('reply_mode') or 'reply_only'
    actions = []
    group_sent_at = None
    for index, configured in enumerate(group_actions(group), 1):
        method = configured.get('method') or infer_method(configured)
        if hasattr(engine, '_dispatch_attempted'):
            engine._dispatch_attempted = False
        _progress(name, '准备动作', group, action=index, sent_at=group_sent_at)
        before = set(engine.last_sent_mids)
        boundary = {}
        action = {'method': method, 'ok': False, 'clicked': False, 'with_image': False, 'error': None,
                  'sent': False, 'replies': [], 'trusted_replies': [], 'evidence': [],
                  'confirm': 'unconfirmed', 'boundary': boundary, 'sent_mids': []}
        if method in ('command_button', 'button_only'):
            action['buttons_complete'] = False
        button_only = method == 'button_only'
        if button_only:
            action['button_only'] = True
        dispatch_prepared = False
        def checkpoint(known_sent=False):
            pending = copy.deepcopy(action)
            if not known_sent:
                pending.update(sent=None, warning='操作结果待核对；若进程中断，请先检查 Telegram，避免重复签到' if button_only else '发送请求待核对；若进程中断，请先检查 Telegram，不要直接重发')
            result = _result(group, [*actions, pending], engine, cfg=cfg)
            result.update(confirm='unconfirmed', stage='awaiting_confirmation',
                          sent=True if known_sent or any(a.get('sent') for a in actions) else None,
                          result_text=('已点击按钮，等待反馈' if button_only else '消息已发出，等待完成签到动作与反馈') if known_sent else pending['warning'])
            record_last(state, name, str(group['chat']), result, mark_date=today, today=today)
        async def before_dispatch():
            nonlocal dispatch_prepared
            checkpoint()
            dispatch_prepared = True
        clicked_button_mids = set()
        if hasattr(engine, '_active_mids'):
            engine._active_mids = None
        try:
            boundary = await engine.snapshot_incoming(mode)
            action['boundary'] = boundary
            next_send_at = getattr(engine, '_next_send_at', 0)
            remaining = next_send_at - time.monotonic()
            if remaining > 0:
                _progress(name, '等待发送间隔', group, action=index, sent_at=group_sent_at)
                await _wait_until(next_send_at)
                await _refresh_boundary_after_wait(engine, boundary)
            _progress(name, '点击按钮' if button_only else '发送', group, action=index, sent_at=group_sent_at)
            engine.before_send = before_dispatch
            if button_only:
                boundary['button_only'] = True
                action['button_mid'] = await engine.click_existing_button(configured['click_button'], configured.get('button_message'), 0)
                if getattr(engine, '_last_button_initial_text', None) is not None:
                    action['button_initial_text'] = engine._last_button_initial_text
                if getattr(engine, '_last_button_initial_buttons', None) is not None:
                    action['button_initial_buttons'] = list(engine._last_button_initial_buttons)
                action.update(clicked=True, buttons_complete=True)
            elif method in ('image_text', 'image_only'):
                action['with_image'] = True
                action['sent_text'] = pick(configured.get('message')) if method == 'image_text' else None
                picked_image = pick(configured.get('image'))
                for slow_try in range(2):
                    try:
                        await engine.send_image(picked_image, action['sent_text'])
                        break
                    except ChatRestrictedError as slow_err:
                        rest = getattr(slow_err, 'restriction', None)
                        wait_s = rest.get('wait_seconds') if isinstance(rest, dict) and rest.get('kind') == 'slow_mode' else None
                        if slow_try == 0 and getattr(slow_err, 'sent', None) is False and not dispatch_prepared and isinstance(wait_s, (int, float)) and 0 < wait_s <= 30:
                            sleep_s = float(wait_s) + 1.0
                            log.info('[%s] %s 遇到短慢速模式冷却（%s 秒），等待后发送（未发送）', name, group.get('title') or group['chat'], int(wait_s))
                            _progress(name, f'慢速冷却等待 {int(round(sleep_s))} 秒', group, action=index, sent_at=group_sent_at)
                            await _wait_until(time.monotonic() + sleep_s)
                            await _refresh_boundary_after_wait(engine, boundary)
                            _progress(name, '发送', group, action=index, sent_at=group_sent_at)
                            continue
                        raise
            else:
                action['sent_text'] = pick(configured.get('message')) or '签到'
                for slow_try in range(2):
                    try:
                        await engine.send_text(action['sent_text'])
                        break
                    except ChatRestrictedError as slow_err:
                        rest = getattr(slow_err, 'restriction', None)
                        wait_s = rest.get('wait_seconds') if isinstance(rest, dict) and rest.get('kind') == 'slow_mode' else None
                        if slow_try == 0 and getattr(slow_err, 'sent', None) is False and not dispatch_prepared and isinstance(wait_s, (int, float)) and 0 < wait_s <= 30:
                            sleep_s = float(wait_s) + 1.0
                            log.info('[%s] %s 遇到短慢速模式冷却（%s 秒），等待后发送（未发送）', name, group.get('title') or group['chat'], int(wait_s))
                            _progress(name, f'慢速冷却等待 {int(round(sleep_s))} 秒', group, action=index, sent_at=group_sent_at)
                            await _wait_until(time.monotonic() + sleep_s)
                            await _refresh_boundary_after_wait(engine, boundary)
                            _progress(name, '发送', group, action=index, sent_at=group_sent_at)
                            continue
                        raise
            action['sent'] = True
            if getattr(engine, '_last_send_confirmed_by_reply', False):
                action['confirmed_by_reply'] = True
            engine._next_send_at = (getattr(engine, 'send_started_monotonic', None) or time.monotonic()) + random.uniform(lo, hi)
            group_sent_at = group_sent_at or getattr(engine, 'send_started_at', None)
            outgoing_mids = sorted(engine.last_sent_mids - before)
            action['sent_mids'] = list(outgoing_mids)
            engine._active_mids = set(outgoing_mids)
            if method == 'command_button':
                checkpoint(known_sent=True)
                _progress(name, '点击按钮', group, action=index, sent_at=group_sent_at)
                for button in click_steps(configured):
                    if not await engine.click_button(button):
                        raise RuntimeError(f'未找到本轮消息对应的按钮「{button}」；已发送口令，请勿直接重发')
                    action['clicked'] = True
                    if getattr(engine, '_last_button_mid', None):
                        clicked_button_mids.add(str(engine._last_button_mid))
                if getattr(engine, '_last_button_mid', None):
                    action['button_mid'] = engine._last_button_mid
                if getattr(engine, '_last_button_initial_text', None) is not None:
                    action['button_initial_text'] = engine._last_button_initial_text
                if getattr(engine, '_last_button_initial_buttons', None) is not None:
                    action['button_initial_buttons'] = list(engine._last_button_initial_buttons)
                action['buttons_complete'] = True
            action['ok'] = True
            action['sent_mids'] = sorted(outgoing_mids)
            checkpoint(known_sent=True)
            _progress(name, '等待反馈', group, action=index, sent_at=group_sent_at)
            watch_sig = inspect.signature(engine.watch_new_incoming).parameters
            if button_only:
                if 'check_popup' in watch_sig:
                    watch_extra = {
                        'check_popup': True,
                        'watch_button_mid': action.get('button_mid'),
                        'button_initial_text': getattr(engine, '_last_button_initial_text', None),
                    }
                    if 'button_initial_buttons' in watch_sig:
                        watch_extra['button_initial_buttons'] = getattr(engine, '_last_button_initial_buttons', None)
                    action['replies'] = await _watch_feedback(
                        engine, boundary, group, cfg, sent_mids=action['sent_mids'],
                        started_at=getattr(engine, 'send_started_monotonic', None), min_wait=8.0, **watch_extra,
                    )
                    action['sent_mids'] = getattr(engine, 'last_allowed_mids', action['sent_mids'])
                    action['trusted_replies'] = list(engine.last_replied)
                    action['evidence'] = list(engine.last_evidence)
                else:
                    popup = await engine.read_button_popup(_group_reply_wait(group, cfg))
                    if popup:
                        action.update(replies=[popup], trusted_replies=[popup], evidence=[
                            {'source': 'button_popup', 't': popup, 'mid': action['button_mid'], 'ts': time.time()}
                        ])
                    else:
                        action['replies'] = await _watch_feedback(engine, boundary, group, cfg, sent_mids=action['sent_mids'], started_at=getattr(engine, 'send_started_monotonic', None), min_wait=8.0)
                        action['sent_mids'] = getattr(engine, 'last_allowed_mids', action['sent_mids'])
                        action['trusted_replies'] = list(engine.last_replied)
                        action['evidence'] = list(engine.last_evidence)
            else:
                watch_extra = {}
                if method == 'command_button' and action.get('clicked') and 'check_popup' in watch_sig:
                    watch_extra = {
                        'check_popup': True,
                        'watch_button_mid': action.get('button_mid'),
                        'button_initial_text': getattr(engine, '_last_button_initial_text', None),
                    }
                    if 'button_initial_buttons' in watch_sig:
                        watch_extra['button_initial_buttons'] = getattr(engine, '_last_button_initial_buttons', None)
                reply_target_mids = sorted(engine._active_mids) if method == 'command_button' else action['sent_mids']
                action['replies'] = await _watch_feedback(
                    engine, boundary, group, cfg, sent_mids=reply_target_mids,
                    started_at=getattr(engine, 'send_started_monotonic', None),
                    min_wait=8.0 if method in ('command_button', 'image_text', 'image_only') else 0.0, **watch_extra,
                )
                excl_mids = clicked_button_mids | ({str(action.get('button_mid'))} if action.get('button_mid') else set())
                allowed_after = [m for m in getattr(engine, 'last_allowed_mids', action['sent_mids']) if m in set(outgoing_mids) or m not in excl_mids]
                action['sent_mids'] = allowed_after if (outgoing_mids or allowed_after) else action['sent_mids']
                action['trusted_replies'] = list(engine.last_replied)
                action['evidence'] = list(engine.last_evidence)
            action['confirm'] = _judge_action(group, cfg, action)
            _reconcile_action_warning(action)
        except asyncio.CancelledError:
            unsettled = dispatch_prepared or action['sent'] or any(a.get('sent') for a in actions)
            if unsettled:
                action['ok'] = True
                action['confirm'] = 'unconfirmed'
                action['error'] = None
                action['warning'] = '用户取消任务；消息已发出或状态待核对，可稍后只读补查反馈，不要重复发送'
                if dispatch_prepared and not action['sent']:
                    action['sent'] = None
            else:
                action['error'] = '用户取消任务；本次未发送'
                action['confirm'] = 'failed'
            actions.append(action)
            result = _result(group, actions, engine, None if unsettled else action['error'], cfg=cfg)
            if unsettled:
                result.update(confirm='unconfirmed', stage='awaiting_confirmation', sent=True if any(a.get('sent') for a in actions) else None)
            if cancelled_holder is not None:
                cancelled_holder['result'] = result
            else:
                _store(state, name, group, result, today)
            raise
        except (web_engine.AccountFrozenError, web_engine.LoginRequiredError) as fatal_err:
            action['error'] = str(fatal_err)
            action['confirm'] = 'failed'
            if getattr(fatal_err, 'sent', None) is True or action['sent']:
                action['sent'] = True
                action['confirm'] = 'unconfirmed'
                action['ok'] = True
                action['error'] = None
                action['warning'] = f'消息已发出，后续检测到账号异常（{fatal_err}），请先核对 Telegram'
            elif (dispatch_prepared or getattr(engine, '_dispatch_attempted', False)) and getattr(fatal_err, 'sent', None) is not False:
                action['sent'] = None
                action['confirm'] = 'unconfirmed'
                action['ok'] = True
                action['error'] = None
                action['warning'] = f'发送过程中检测到账号异常（{fatal_err}），请先核对 Telegram'
            actions.append(action)
            fatal_err.partial_actions = actions
            raise
        except Exception as error:
            if (
                _is_browser_crash_error(error)
                and not actions
                and not action['sent']
                and not dispatch_prepared
                and not getattr(engine, '_dispatch_attempted', False)
                and getattr(error, 'sent', None) is not True
                and getattr(error, 'uncertain', None) is not True
            ):
                raise
            action['sent'] = action['sent'] or bool(getattr(error, 'sent', False))
            if action['sent']:
                engine._next_send_at = (getattr(engine, 'send_started_monotonic', None) or time.monotonic()) + random.uniform(lo, hi)
            dispatched_unknown = (
                not action['sent']
                and (dispatch_prepared or getattr(engine, '_dispatch_attempted', False))
                and getattr(error, 'sent', None) is not False
            )
            if getattr(error, 'uncertain', False) or dispatched_unknown:
                if not action['sent'] and getattr(error, 'sent', None) is not True:
                    action['sent'] = None
                warn_text = str(error) if getattr(error, 'uncertain', False) else f'发送启动后发生异常，发送状态待核对（{type(error).__name__}: {error}）；请先核对 Telegram，勿重复发送'
                action.update(ok=True, confirm='unconfirmed', warning=warn_text)
                if button_only:
                    if not action.get('button_mid') and getattr(engine, '_last_button_mid', None):
                        action['button_mid'] = engine._last_button_mid
                    if action.get('button_initial_text') is None and getattr(engine, '_last_button_initial_text', None) is not None:
                        action['button_initial_text'] = engine._last_button_initial_text
                    if action.get('button_initial_buttons') is None and getattr(engine, '_last_button_initial_buttons', None) is not None:
                        action['button_initial_buttons'] = list(engine._last_button_initial_buttons)
                if action.get('buttons_complete') is False and not button_only:
                    action['warning'] += '；必需按钮尚未完成，请核对原消息，不要重新发送口令'
                group_sent_at = group_sent_at or getattr(engine, 'send_started_at', None)
                _progress(name, '核对发送与反馈', group, action=index, sent_at=group_sent_at)
                action['sent_mids'] = sorted(engine.last_sent_mids - before)
                # Keep the observer alive even when a bot deleted the outgoing bubble too soon.
                try:
                    watch_sig = inspect.signature(engine.watch_new_incoming).parameters
                    watch_extra = {}
                    if (button_only or (method == 'command_button' and action.get('clicked'))) and 'check_popup' in watch_sig:
                        watch_extra = {
                            'check_popup': True,
                            'watch_button_mid': action.get('button_mid'),
                            'button_initial_text': action.get('button_initial_text'),
                        }
                        if 'button_initial_buttons' in watch_sig:
                            watch_extra['button_initial_buttons'] = action.get('button_initial_buttons')
                    if action.get('buttons_complete') is not False or button_only or action.get('sent') is not False:
                        fallback_started = getattr(engine, 'send_started_monotonic', None)
                        if fallback_started is not None:
                            min_window = max(0.0, _group_reply_wait(group, cfg) - 2.0)
                            fallback_started = max(fallback_started, time.monotonic() - min_window)
                        watch_mids = sorted(getattr(engine, '_active_mids', set()) or action['sent_mids']) if method == 'command_button' else action['sent_mids']
                        action['replies'] = await _watch_feedback(engine, boundary, group, cfg, sent_mids=watch_mids, started_at=fallback_started, **watch_extra)
                        excl_mids_err = clicked_button_mids | ({str(action.get('button_mid'))} if action.get('button_mid') else set())
                        orig_out_set = set(action['sent_mids'])
                        allowed_after_err = [m for m in getattr(engine, 'last_allowed_mids', action['sent_mids']) if m in orig_out_set or m not in excl_mids_err]
                        action['sent_mids'] = allowed_after_err if (orig_out_set or not excl_mids_err) else action['sent_mids']
                        action['trusted_replies'] = list(engine.last_replied)
                        action['evidence'] = list(engine.last_evidence)
                        if button_only and judge_replies(group, cfg, action['replies'], action['trusted_replies']) == 'success':
                            action['clicked'] = True
                            action['buttons_complete'] = True
                        action['confirm'] = _judge_action(group, cfg, action)
                    _reconcile_action_warning(action)
                except asyncio.CancelledError:
                    action.update(error='用户取消反馈核对；发送状态待核对', confirm='unconfirmed')
                    actions.append(action)
                    cancelled_result = _result(group, actions, engine, cfg=cfg)
                    if cancelled_holder is not None:
                        cancelled_holder['result'] = cancelled_result
                    else:
                        _store(state, name, group, cancelled_result, today)
                    raise
                except Exception as feedback_error:
                    action['warning'] += f'；反馈采集未完成：{feedback_error}'
            elif button_only and action.get('clicked'):
                action.update(ok=True, confirm='unconfirmed', warning=f'按钮已点击，反馈读取未完成：{error}')
            elif action.get('sent') is True and action.get('buttons_complete') is not False:
                action.update(ok=True, confirm='unconfirmed', error=None, warning=f'消息已发出，后续反馈读取未完成（{type(error).__name__}: {error}）；请优先只读补查，勿重发')
            else:
                action['error'] = f'{type(error).__name__}: {error}'
                action['confirm'] = 'failed'
        finally:
            engine.before_send = None
        actions.append(action)
        if action['confirm'] == 'failed' or action.get('warning'):
            break
    return group.get('title') or str(group['chat']), actions, None, mode


def _button_watch_extra(engine, action):
    extra = {}
    if action.get('button_mid') and _accepts_kw(engine.watch_new_incoming, 'watch_button_mid'):
        extra['watch_button_mid'] = action['button_mid']
    for key in ('button_initial_text', 'button_initial_buttons'):
        if key in action and _accepts_kw(engine.watch_new_incoming, key):
            extra[key] = action[key]
    return extra


def _merge_recheck_feedback(action, engine, replies):
    action['replies'] = list(dict.fromkeys([*action.get('replies', []), *replies]))
    action['trusted_replies'] = list(dict.fromkeys([*action.get('trusted_replies', []), *engine.last_replied]))
    evidence = {(item.get('mid'), item.get('t')): item for item in action.get('evidence', [])}
    evidence.update({(item.get('mid'), item.get('t')): item for item in engine.last_evidence})
    action['evidence'] = list(evidence.values())


def _finalize_recheck_action(action, group, cfg):
    action.setdefault('replies', [])
    action.setdefault('trusted_replies', [])
    action.setdefault('ok', not action.get('error'))
    action['confirm'] = _judge_action(group, cfg, action)
    _reconcile_action_warning(action)
    if action['confirm'] == 'success' and action.get('sent') is not False:
        action['ok'] = True
    if action.get('ok') and action['confirm'] != 'unconfirmed':
        action['error'] = None
        action.pop('warning', None)


async def _recheck(engine, group, result, cfg):
    # Work on a private copy; the previous result may be referenced by live state.
    result = {'actions': copy.deepcopy(result['actions'])}
    open_kwargs = {'require_composer': False} if _accepts_kw(engine.open_chat, 'require_composer') else {}
    await engine.open_chat(str(group['chat']), group.get('title'), group.get('topic'), group.get('folder'), group.get('topic_id'), **open_kwargs)
    await engine._scroll_chat_bottom()
    configured = group_actions(group)
    for index, action in enumerate(result['actions']):
        engine._automation_text = None
        reviewable_failure = action.get('confirm') == 'failed' and action.get('ok') and not action.get('error')
        if action.get('button_only'):
            if not (action.get('clicked') or (action.get('sent') is not False and bool(action.get('button_mid')))):
                continue
            if action.get('confirm') != 'unconfirmed' and not reviewable_failure:
                continue
            boundary = action.get('boundary') or {}
            if boundary.get('peer'):
                if action.get('button_mid') and hasattr(engine, 'inspect_message_by_mid'):
                    try:
                        await engine.inspect_message_by_mid(boundary, action['button_mid'])
                    except Exception:
                        pass
                await engine.collect_feedback_history(boundary)
                is_group_peer = str(boundary.get('peer', '')).startswith('-')
                # 群聊中公共固定按钮不能作为个人 sent_mids，否则群友回复该消息会被误归属到本账号
                reply_target_mids = [] if is_group_peer else ([str(action['button_mid'])] if action.get('button_mid') else [])
                watch_extra = _button_watch_extra(engine, action)
                replies = await _watch_feedback(engine, boundary, group, cfg, sent_mids=reply_target_mids, max_wait=1.5, **watch_extra)
                _merge_recheck_feedback(action, engine, replies)
            _finalize_recheck_action(action, group, cfg)
            continue
        if index < len(configured) and infer_method(configured[index]) == 'command_button' and not action.get('clicked'):
            action.setdefault('buttons_complete', False)
        if action.get('buttons_complete') is False and action.get('confirm') == 'success':
            action['confirm'] = 'unconfirmed'
        if (action.get('confirm') != 'unconfirmed' and not reviewable_failure) or (action.get('sent') is False and not action.get('sent_mids')):
            continue
        history = await engine.collect_feedback_history(action['boundary'])
        ids = set(action.get('sent_mids') or [])
        for old, new in history.get('aliases', []):
            if str(old) in ids:
                ids.add(str(new))
        action['sent_mids'] = sorted(ids)
        text = action.get('sent_text')
        if text is None and index < len(configured):
            candidate = configured[index].get('message')
            text = candidate if isinstance(candidate, str) else None
        engine._automation_text = text
        has_server_mid = any('.' not in str(m) for m in (action.get('sent_mids') or []))
        if not has_server_mid:
            recovered = await engine.recover_sent_mids(action['boundary'], text)
            if recovered['sent_mids']:
                action['sent_mids'] = sorted(set(action.get('sent_mids') or []) | set(recovered['sent_mids']))
                action['id_recovery'] = recovered
                has_server_mid = any('.' not in str(m) for m in action['sent_mids'])
        if not has_server_mid and not str((action.get('boundary') or {}).get('peer', '')).isdigit() and not (action.get('clicked') and action.get('button_mid')):
            if action.get('trusted_replies'):
                _finalize_recheck_action(action, group, cfg)
            continue
        outgoing_mids = list(action['sent_mids'])
        reply_target_mids = sorted(set(outgoing_mids) | ({str(action['button_mid'])} if action.get('clicked') and action.get('button_mid') else set()))
        watch_extra = _button_watch_extra(engine, action) if action.get('clicked') and action.get('button_mid') else {}
        engine.last_sent_mids.update(outgoing_mids)
        replies = await _watch_feedback(engine, action['boundary'], group, cfg, sent_mids=reply_target_mids, max_wait=1.5, **watch_extra)
        allowed_after = [m for m in getattr(engine, 'last_allowed_mids', outgoing_mids) if m in set(outgoing_mids) or m != str(action.get('button_mid') or '')]
        action['sent_mids'] = allowed_after if outgoing_mids else action['sent_mids']
        _merge_recheck_feedback(action, engine, replies)
        if action.get('sent') is None and (has_server_mid or action.get('trusted_replies')):
            action['sent'] = True
        _finalize_recheck_action(action, group, cfg)
    return _result(group, result['actions'], engine, cfg=cfg)


def _blocked_systems(members, state, name, today):
    blocked = set()
    last_acc = state.get('_last', {}).get(name, {})
    done_acc = state.get(name, {})
    for group in members:
        system = group.get('share_group')
        if not system:
            continue
        chat = str(group['chat'])
        prev = last_acc.get(chat, {})
        if done_acc.get(chat) == today:
            blocked.add(system)
        elif isinstance(prev, dict) and prev.get('date') == today and (prev.get('confirm') in ('success', 'unconfirmed') or prev.get('sent') is not False):
            blocked.add(system)
    return blocked


def _sync_completed_systems(members, state, name, today):
    """Propagate an existing same-day system win to newly added incomplete members."""
    last_acc = state.get('_last', {}).get(name, {})
    done_acc = state.get(name, {})
    by_system = {}
    for group in members:
        system = group.get('share_group')
        if system:
            by_system.setdefault(system, []).append(group)
    for system, sys_members in by_system.items():
        active_members = [g for g in sys_members if g.get('enabled') is not False]
        winner_chat = next(
            (
                str(group['chat']) for group in sys_members
                if done_acc.get(str(group['chat'])) == today
                and isinstance(last_acc.get(str(group['chat']), {}), dict)
                and last_acc.get(str(group['chat']), {}).get('date', today) == today
                and last_acc.get(str(group['chat']), {}).get('confirm') == 'success'
            ),
            None,
        )
        if winner_chat is not None and any(done_acc.get(str(group['chat'])) != today for group in active_members):
            share_result_to_members(state, name, today, system, active_members, winner_chat)


def _group_selected_for_web_round(group, name, state, today, blocked, selected, recheck):
    chat = str(group['chat'])
    if selected is not None:
        return chat in selected
    if recheck:
        last_rec = state.get('_last', {}).get(name, {}).get(chat, {})
        if (
            isinstance(last_rec, dict)
            and last_rec.get('date') == today
            and last_rec.get('confirm') != 'success'
            and recheck_eligible(last_rec, today)
        ):
            return True
        return False
    if state.get(name, {}).get(chat) == today:
        return False
    return group.get('enabled') is not False and group.get('share_group') not in blocked


async def _launch_with_lock_retry(engine, name, *, attempts=3, on_wait=None):
    """Launch engine with short backoff retries when another task just released the account lock."""
    for lock_try in range(attempts + 1):
        try:
            await engine.launch()
            return
        except RuntimeError as err:
            msg = str(err)
            if (
                isinstance(err, LockBusyError)
                or '已有另一个进程' in msg
                or '正在被其他进程使用' in msg
                or '其他进程正在使用' in msg
                or '被占用' in msg
                or '占用' in msg
                or 'lock' in msg.lower()
            ) and lock_try < attempts:
                if on_wait is not None:
                    on_wait(lock_try + 1, attempts)
                await asyncio.sleep(1.5 * (lock_try + 1))
                continue
            raise


async def _web_account_worker(account, cfg, state, today, lo, hi, wait_seconds, chats, recheck=False):
    import web_engine
    WebEngine = web_engine.WebEngine
    name = account['name']
    members = account.get('groups', [])
    blocked = set() if (chats is not None or recheck) else _blocked_systems(members, state, name, today)
    selected = [
        group for group in members
        if _group_selected_for_web_round(group, name, state, today, blocked, chats, recheck)
    ]
    if not selected:
        return {}
    engine = WebEngine(account, cfg)
    results, pending = {}, []
    launch_sem = _LAUNCH_SEM.get()
    worker_sem = _WORKER_SEM.get()
    engine_closed = False
    rebuilds = 0
    max_rebuilds = 2

    async def _close_once():
        nonlocal engine_closed
        if engine_closed:
            return
        engine_closed = True
        try:
            await engine.close()
        except Exception:
            log.exception('[%s] 关闭浏览器失败', name)

    async def _boot_engine(*, recreate=False):
        nonlocal engine, engine_closed, rebuilds
        if recreate:
            rebuilds += 1
            await _close_once()
            engine = WebEngine(account, cfg)
            engine_closed = False
        if is_real_web_engine(engine, cfg) and hasattr(engine, 'preflight_network'):
            _progress(name, '检测网络代理')
            await engine.preflight_network()
        if launch_sem is not None:
            async with launch_sem:
                _progress(name, '重建浏览器会话' if recreate else '启动浏览器')
                await _launch_with_lock_retry(
                    engine,
                    name,
                    attempts=3,
                    on_wait=lambda i, total: _progress(name, f'等待账号会话锁释放（{i}/{total}）'),
                )
        else:
            _progress(name, '重建浏览器会话' if recreate else '启动浏览器')
            await _launch_with_lock_retry(
                engine,
                name,
                attempts=3,
                on_wait=lambda i, total: _progress(name, f'等待账号会话锁释放（{i}/{total}）'),
            )
        _progress(name, '校验登录状态')
        await engine.ensure_login()

    async def _ensure_alive_before_group():
        if rebuilds < max_rebuilds and hasattr(engine, 'is_page_alive'):
            alive = bool(engine.is_page_alive())
            if alive and is_real_web_engine(engine, cfg) and hasattr(engine, 'probe_page_responsive'):
                alive = await engine.probe_page_responsive(timeout=3.0)
            if not alive and (is_real_web_engine(engine, cfg) or getattr(engine, 'page', None) is not None):
                log.warning('[%s] 检测到浏览器页面已关闭或崩溃，自动重建会话继续后续群（%s/%s）', name, rebuilds + 1, max_rebuilds)
                await _boot_engine(recreate=True)

    async def _run_body():
        await _boot_engine(recreate=False)
        if recheck:
            abort_error = None
            for group in selected:
                _clear_engine_peer_state(engine)
                previous = state.get('_last', {}).get(name, {}).get(str(group['chat']), {})
                if state.get(name, {}).get(str(group['chat'])) == today and previous.get('confirm') == 'success':
                    results[str(group['chat'])] = (group, previous)
                    continue
                if not recheck_eligible(previous, today):
                    prev_actions = previous.get('actions') or []
                    result = _result(group, prev_actions, None, cfg=cfg)
                    result.update(error='旧结果缺少可靠发送边界，无法安全补查；请先在 Telegram 核对', stage='recheck_failed')
                    results[result['chat']] = (group, result)
                    continue
                _progress(name, '仅补查反馈', group)
                try:
                    await _ensure_alive_before_group()
                    try:
                        result = await _recheck(engine, group, {'actions': previous['actions']}, cfg)
                    except (web_engine.AccountFrozenError, web_engine.LoginRequiredError):
                        raise
                    except Exception as first_err:
                        if _is_browser_crash_error(first_err) and rebuilds < max_rebuilds:
                            log.warning('[%s] %s 只读补查遇到浏览器异常，重建会话后重试一次：%s', name, group.get('title') or group['chat'], first_err)
                            await _boot_engine(recreate=True)
                            _progress(name, '仅补查反馈', group)
                            result = await _recheck(engine, group, {'actions': previous['actions']}, cfg)
                        else:
                            raise
                    if previous.get('draft_warning') and not result.get('draft_warning'):
                        result['draft_warning'] = previous['draft_warning']
                except asyncio.CancelledError:
                    raise
                except (web_engine.AccountFrozenError, web_engine.LoginRequiredError) as error:
                    abort_error = error
                    result = _result(group, copy.deepcopy(previous['actions']), cfg=cfg)
                    for field in ('expected_peer', 'actual_peer', 'draft_warning'):
                        if previous.get(field) and not result.get(field):
                            result[field] = previous[field]
                    recheck_err = f'补查未完成：{error}'
                    result['error'] = previous.get('error') or recheck_err
                    result.update(recheck_error=recheck_err, stage='recheck_failed')
                except Exception as error:
                    result = _result(group, copy.deepcopy(previous['actions']), cfg=cfg)
                    for field in ('expected_peer', 'actual_peer', 'draft_warning'):
                        if previous.get(field) and not result.get(field):
                            result[field] = previous[field]
                    recheck_err = f'补查未完成：{error}'
                    result['error'] = previous.get('error') or recheck_err
                    result.update(recheck_error=recheck_err, stage='recheck_failed')
                results[result['chat']] = (group, result)
                _store(state, name, group, result, today)
                if abort_error is not None:
                    log.error('[%s] 补查阶段检测到账号冻结或登录失效，终止该账号后续补查：%s', name, abort_error)
                    break
                if result['confirm'] == 'success' and group.get('share_group'):
                    all_members = [g for g in members if g.get('share_group') == group['share_group']]
                    shared = share_result_to_members(state, name, today, group['share_group'], all_members, result['chat'])
                    for chat, shared_result in shared.items():
                        if chat in results:
                            results[chat] = (results[chat][0], shared_result)
            if abort_error is not None:
                for group in selected:
                    chat_id = str(group['chat'])
                    if chat_id in results:
                        continue
                    previous = state.get('_last', {}).get(name, {}).get(chat_id, {})
                    if isinstance(previous, dict) and previous.get('date') == today and previous.get('actions'):
                        preserved = copy.deepcopy(previous)
                        preserved['recheck_error'] = f'补查未完成：{abort_error}'
                        preserved['stage'] = 'recheck_failed'
                        results[chat_id] = (group, preserved)
                        record_last(state, name, chat_id, preserved, today=today, cfg=cfg)
        else:
            solo, chains = [], {}
            for group in selected:
                if group.get('share_group'):
                    chains.setdefault(group['share_group'], []).append(group)
                else:
                    solo.append(group)
            work = [(None, [group]) for group in solo] + [(key, order_chain_members(groups)) for key, groups in chains.items()]
            frozen_error = None
            flushed_pending = set()
            try:
                for system, groups in work:
                    for group in groups:
                        _clear_engine_peer_state(engine)
                        chat_id = str(group['chat'])
                        had_prior_today_mark = (state.get(name, {}).get(chat_id) == today)
                        try:
                            await _ensure_alive_before_group()
                            try:
                                _, actions, _, _ = await _send_group_actions(engine, state, name, group, cfg, lo, hi, today=today)
                            except (web_engine.AccountFrozenError, web_engine.LoginRequiredError):
                                raise
                            except Exception as first_err:
                                cur_rec = state.get('_last', {}).get(name, {}).get(chat_id, {})
                                has_checkpoint = isinstance(cur_rec, dict) and cur_rec.get('date') == today and cur_rec.get('stage') == 'awaiting_confirmation'
                                safe_unsent = (
                                    _is_browser_crash_error(first_err)
                                    and getattr(first_err, 'sent', None) is not True
                                    and getattr(first_err, 'uncertain', None) is not True
                                    and not getattr(engine, '_dispatch_attempted', False)
                                    and not has_checkpoint
                                    and rebuilds < max_rebuilds
                                )
                                if safe_unsent:
                                    saved_draft_warn = getattr(engine, 'last_draft_warning', None) or ''
                                    log.warning('[%s] %s 在未发送阶段遭遇浏览器异常，重建会话后重试一次：%s', name, group.get('title') or chat_id, first_err)
                                    await _boot_engine(recreate=True)
                                    _clear_engine_peer_state(engine)
                                    try:
                                        _, actions, _, _ = await _send_group_actions(engine, state, name, group, cfg, lo, hi, today=today)
                                    finally:
                                        if saved_draft_warn:
                                            cur_warn = getattr(engine, 'last_draft_warning', None) or ''
                                            engine.last_draft_warning = '；'.join(filter(None, (saved_draft_warn, cur_warn)))
                                else:
                                    raise
                            result = _result(group, actions, engine, cfg=cfg)
                        except asyncio.CancelledError:
                            raise
                        except (web_engine.AccountFrozenError, web_engine.LoginRequiredError) as error:
                            partial_acts = getattr(error, 'partial_actions', None) or []
                            result = _result(group, partial_acts, engine, None if partial_acts else f'{type(error).__name__}: {error}', cfg=cfg)
                            frozen_error = error
                        except Exception as error:
                            result = _result(group, [], engine, f'{type(error).__name__}: {error}', cfg=cfg)
                        results[result['chat']] = (group, result)
                        needs_check = result['confirm'] == 'unconfirmed' and cfg.get('reply_second_pass') and recheck_eligible(result)
                        store_kw = {'history': not needs_check}
                        if had_prior_today_mark and _accepts_kw(_store, 'preserve_prior_mark'):
                            store_kw['preserve_prior_mark'] = True
                        _store(state, name, group, result, today, **store_kw)
                        if frozen_error is not None:
                            log.error('[%s] 检测到账号不可用（冻结或登录失效），立即终止该账号后续会话：%s', name, frozen_error)
                            break
                        if needs_check:
                            pending.append((group, result))
                        if result['confirm'] == 'success' and system:
                            all_members = [g for g in members if g.get('share_group') == system]
                            shared = share_result_to_members(state, name, today, system, all_members, result['chat'])
                            selected_chats = {str(g['chat']) for g in selected}
                            for item in all_members:
                                chat = str(item['chat'])
                                if chat in shared and (chat in results or chat in selected_chats):
                                    results[chat] = (item, shared[chat])
                            break
                        # A sent or uncertain command must not fan out into more sends.
                        if system and (result['confirm'] == 'unconfirmed' or result.get('sent') is not False):
                            break
                    if frozen_error is not None:
                        break
                if frozen_error is not None:
                    for group in selected:
                        chat_id = str(group['chat'])
                        if chat_id not in results:
                            prev_rec = state.get('_last', {}).get(name, {}).get(chat_id, {})
                            if state.get(name, {}).get(chat_id) == today or (
                                isinstance(prev_rec, dict) and prev_rec.get('date') == today
                                and (prev_rec.get('confirm') == 'success' or prev_rec.get('sent') is not False)
                            ):
                                if isinstance(prev_rec, dict) and prev_rec.get('date') == today:
                                    results[chat_id] = (group, prev_rec)
                                continue
                            skipped = _result(group, [], None, frozen_error, cfg=cfg)
                            results[skipped['chat']] = (group, skipped)
                            _store(state, name, group, skipped, today)
                    for p_idx, (p_group, p_res) in enumerate(pending):
                        p_res['recheck_error'] = f'已跳过二次补查（账号异常）：{frozen_error}'
                        record_last(state, name, p_res['chat'], p_res, today=today, cfg=cfg)
                        append_history(name, p_res)
                        flushed_pending.add(p_idx)
                recheck_abort_err = None
                for p_idx, (group, result) in enumerate(pending):
                    if frozen_error is not None:
                        break
                    if recheck_abort_err is not None:
                        result['recheck_error'] = f'二次补查已中止：{recheck_abort_err}'
                        record_last(state, name, result['chat'], result, today=today, cfg=cfg)
                        append_history(name, result)
                        flushed_pending.add(p_idx)
                        continue
                    _clear_engine_peer_state(engine)
                    chat_id = str(group['chat'])
                    latest_prev = state.get('_last', {}).get(name, {}).get(chat_id, {})
                    if state.get(name, {}).get(chat_id) == today and latest_prev.get('confirm') == 'success':
                        results[chat_id] = (group, latest_prev)
                        flushed_pending.add(p_idx)
                        continue
                    _progress(name, '补查反馈', group)
                    try:
                        await _ensure_alive_before_group()
                        try:
                            updated = await _recheck(engine, group, result, cfg)
                        except (asyncio.CancelledError, web_engine.AccountFrozenError, web_engine.LoginRequiredError):
                            raise
                        except Exception as first_err:
                            if not (_is_browser_crash_error(first_err) and rebuilds < max_rebuilds):
                                raise
                            log.warning('[%s] 同轮二次补查 %s 时浏览器异常断开，重建会话后只读重查：%s', name, group.get('title') or chat_id, first_err)
                            await _boot_engine(recreate=True)
                            _progress(name, '补查反馈', group)
                            updated = await _recheck(engine, group, result, cfg)
                        if result.get('draft_warning') and not updated.get('draft_warning'):
                            updated['draft_warning'] = result['draft_warning']
                        results[updated['chat']] = (group, updated)
                        _store(state, name, group, updated, today)
                        flushed_pending.add(p_idx)
                        if updated['confirm'] == 'success' and group.get('share_group'):
                            shared = share_result_to_members(state, name, today, group['share_group'], [g for g in members if g.get('share_group') == group['share_group']], updated['chat'])
                            selected_map = {str(g['chat']): g for g in selected}
                            for chat, shared_result in shared.items():
                                if chat in results:
                                    results[chat] = (results[chat][0], shared_result)
                                elif chat in selected_map:
                                    results[chat] = (selected_map[chat], shared_result)
                    except asyncio.CancelledError:
                        append_history(name, result)
                        flushed_pending.add(p_idx)
                        raise
                    except (web_engine.AccountFrozenError, web_engine.LoginRequiredError) as abort_err:
                        recheck_abort_err = abort_err
                        log.error('[%s] 同轮二次补查检测到账号冻结或登录失效，终止剩余补查：%s', name, abort_err)
                        result['recheck_error'] = str(abort_err)
                        record_last(state, name, result['chat'], result, today=today, cfg=cfg)
                        append_history(name, result)
                        flushed_pending.add(p_idx)
                    except Exception as error:
                        result['recheck_error'] = str(error)
                        record_last(state, name, result['chat'], result, today=today, cfg=cfg)
                        append_history(name, result)
                        flushed_pending.add(p_idx)
            finally:
                for p_idx, (p_group, res_item) in enumerate(pending):
                    if p_idx not in flushed_pending:
                        try:
                            append_history(name, res_item)
                        except Exception:
                            log.exception('[%s] 退出时写入待核对历史失败：%s', name, p_group.get('chat'))

    try:
        if worker_sem is not None:
            _progress(name, '排队等待并发槽位')
            async with worker_sem:
                try:
                    await _run_body()
                finally:
                    await _close_once()
        else:
            await _run_body()
    except asyncio.CancelledError:
        _progress(name, '已取消')
        raise
    except Exception as error:
        # Startup, login and unexpected worker failures are visible for every affected target.
        for group in selected:
            chat_id = str(group['chat'])
            if chat_id not in results:
                previous = state.get('_last', {}).get(name, {}).get(chat_id, {})
                already_marked_today = state.get(name, {}).get(chat_id) == today
                if recheck:
                    if isinstance(previous, dict) and previous.get('date') == today:
                        preserved = copy.deepcopy(previous)
                        preserved['recheck_error'] = f'补查启动失败：{error}'
                        preserved['stage'] = 'recheck_failed'
                        results[chat_id] = (group, preserved)
                        record_last(state, name, chat_id, preserved, today=today, cfg=cfg)
                        continue
                    if already_marked_today:
                        preserved = _result(group, [], None, error, cfg=cfg)
                        preserved['recheck_error'] = f'补查启动失败：{error}'
                        preserved['stage'] = 'recheck_failed'
                        results[chat_id] = (group, preserved)
                        record_last(state, name, chat_id, preserved, today=today, cfg=cfg)
                        continue
                elif already_marked_today or (
                    isinstance(previous, dict) and previous.get('date') == today
                    and (previous.get('confirm') == 'success' or previous.get('sent') is not False)
                ):
                    if isinstance(previous, dict) and previous.get('date') == today:
                        results[chat_id] = (group, previous)
                    continue
                result = _result(group, [], None, error, cfg=cfg)
                results[result['chat']] = (group, result)
                _store(state, name, group, result, today)
    finally:
        await _close_once()
    for group, result in results.values():
        CAPTURE['items'].append({'account': name, **result})
    _progress(name, '已完成')
    retry = [chat for chat, (_, result) in results.items() if result['confirm'] != 'success']
    return {name: retry} if retry else {}


async def run_web_round(cfg, state, only=None, chats=None, chats_by_account=None, recheck=False, accounts=None, today=None, lock_held=False):
    lock = None if lock_held else FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock').acquire()
    zone_token = set_timezone(cfg)
    sem_token = None
    worker_token = None
    tasks = []
    try:
        loaded_state = load_state()
        state.clear()
        state.update(loaded_state)
        prune_state(cfg, state)
        today = today or f'{local_now():%Y-%m-%d}'
        lo, hi = delay_range(cfg.get('group_delay_seconds'), (1, 3))
        wait = float(cfg.get('reply_wait_seconds', 6))
        CAPTURE.update(items=[], window=wait)
        with _UI_LOCK:
            ACTIVITY.update(act='', accounts={})
        delay_lo, delay_hi = delay_range(cfg.get('account_delay_seconds'), (0, 0))
        sem_token = _LAUNCH_SEM.set(asyncio.Semaphore(1))
        max_workers = resolve_max_concurrency(cfg)
        worker_token = _WORKER_SEM.set(asyncio.Semaphore(max_workers))
        for account in cfg.get('accounts', []):
            if not only and not chats_by_account and account.get('enabled') is False:
                continue
            if only and account['name'] != only:
                continue
            if accounts and account['name'] not in accounts:
                continue
            if chats_by_account is not None and account['name'] not in chats_by_account:
                continue
            selected = (chats_by_account or {}).get(account['name'], chats)
            if selected is None and not recheck:
                _sync_completed_systems(account.get('groups', []), state, account['name'], today)
            blocked = set() if (selected is not None or recheck) else _blocked_systems(account.get('groups', []), state, account['name'], today)
            todo = any(
                _group_selected_for_web_round(g, account['name'], state, today, blocked, selected, recheck)
                for g in account.get('groups', [])
            )
            if not todo:
                continue
            if tasks and delay_hi:
                await _wait_until(time.monotonic() + random.uniform(delay_lo, delay_hi))
            tasks.append(asyncio.create_task(_web_account_worker(account, cfg, state, today, lo, hi, wait, selected, recheck)))
            if delay_hi:
                await asyncio.sleep(0)  # Start this worker before timing the next account's interval.
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        retries = {}
        first_error = None
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                if isinstance(outcome, asyncio.CancelledError):
                    raise outcome
                if first_error is None:
                    first_error = outcome
                log.exception('账号任务异常', exc_info=outcome)
            else:
                retries.update(outcome)
        if first_error is not None:
            raise first_error
        return retries
    finally:
        try:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if any(not task.done() for task in tasks):
                cancel_gather = asyncio.gather(*tasks, return_exceptions=True)
                while not cancel_gather.done():
                    try:
                        await asyncio.shield(cancel_gather)
                    except asyncio.CancelledError:
                        pass
            with _UI_LOCK:
                ACTIVITY['act'] = ''
            try:
                save_capture()
            except Exception as cap_err:
                log.warning('保存本轮审计快照失败（不影响签到结果）：%s', cap_err)
        finally:
            if lock is not None:
                lock.release()
            reset_timezone(zone_token)
            if sem_token is not None:
                _LAUNCH_SEM.reset(sem_token)
            if worker_token is not None:
                _WORKER_SEM.reset(worker_token)


async def _probe_account(account, cfg, chats=None):
    from web_engine import WebEngine
    name = account['name']
    start = time.monotonic()
    result = {'account': name, 'login': None, 'chats': [], 'error': None, 'elapsed': 0}
    engine = WebEngine(account, cfg)
    launch_sem = _LAUNCH_SEM.get()
    worker_sem = _WORKER_SEM.get()
    engine_closed = False

    async def _close_once():
        nonlocal engine_closed
        if engine_closed:
            return
        engine_closed = True
        try:
            await engine.close()
        except Exception:
            log.exception('[%s] 关闭校验浏览器会话失败', name)

    async def _run_probe():
        if is_real_web_engine(engine, cfg) and hasattr(engine, 'preflight_network'):
            _progress(name, '检测网络代理')
            with _UI_LOCK:
                PROBE['progress'] = ACTIVITY['act']
            await engine.preflight_network()
        def _on_probe_wait(i, total):
            _progress(name, f'等待账号会话锁释放（{i}/{total}）')
            with _UI_LOCK:
                PROBE['progress'] = ACTIVITY['act']

        if launch_sem is not None:
            async with launch_sem:
                _progress(name, '启动浏览器')
                with _UI_LOCK:
                    PROBE['progress'] = ACTIVITY['act']
                await _launch_with_lock_retry(engine, name, attempts=3, on_wait=_on_probe_wait)
                result['login'] = await engine.is_logged_in()
        else:
            _progress(name, '启动浏览器')
            with _UI_LOCK:
                PROBE['progress'] = ACTIVITY['act']
            await _launch_with_lock_retry(engine, name, attempts=3, on_wait=_on_probe_wait)
            result['login'] = await engine.is_logged_in()
        if not result['login']:
            raise RuntimeError('未登录，需要扫码')
        for group in account.get('groups', []):
            if chats is None and group.get('enabled') is False:
                continue
            if chats is not None and str(group['chat']) not in chats:
                continue
            _progress(name, '只读体检', group)
            with _UI_LOCK:
                PROBE['progress'] = ACTIVITY['act']
            actions = group_actions(group)
            methods = [a.get('method') or infer_method(a) for a in actions]
            probe_method = (
                'button_only' if (methods and all(m == 'button_only' for m in methods))
                else ('image_text' if any(m in ('image_text', 'image_only') for m in methods)
                      else (methods[0] if methods else 'text'))
            )
            chat_res = await engine.probe_chat(str(group['chat']), group.get('title'), group.get('topic'), group.get('folder'), probe_method, group.get('topic_id'))
            if chat_res.get('ok'):
                for act, m in zip(actions, methods):
                    if m not in ('image_text', 'image_only'):
                        continue
                    raw_img = act.get('image')
                    img_items = list(raw_img) if isinstance(raw_img, (list, tuple)) else ([raw_img] if raw_img is not None else [])
                    for item in img_items:
                        full = resolve_image_path(item)
                        if not full.is_file():
                            chat_res.update(ok=False, error=f'配置的图片不存在：{full}')
                            break
                    if not chat_res.get('ok'):
                        break
            result['chats'].append(chat_res)
            err_txt = str(chat_res.get('error') or '')
            if err_txt and any(kw in err_txt for kw in ('账号已被冻结', '账号登录已失效')):
                result['error'] = err_txt
                break

    try:
        if worker_sem is not None:
            _progress(name, '排队等待并发槽位')
            async with worker_sem:
                try:
                    await _run_probe()
                finally:
                    await _close_once()
        else:
            await _run_probe()
    except asyncio.CancelledError:
        result['error'] = '用户取消体检'
        raise
    except Exception as error:
        result['error'] = str(error)
    finally:
        await _close_once()
        result['elapsed'] = round(time.monotonic() - start, 2)
    return result


async def run_probe_round(cfg, only=None, chats=None):
    lock = FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock').acquire()
    zone_token = set_timezone(cfg)
    sem_token = None
    worker_token = None
    tasks = []
    with _UI_LOCK:
        ACTIVITY.update(act='', accounts={})
        PROBE.update(running=True, progress='准备体检', result=None, started=f'{local_now():%Y-%m-%d %H:%M:%S}')
    try:
        sem_token = _LAUNCH_SEM.set(asyncio.Semaphore(1))
        max_workers = resolve_max_concurrency(cfg)
        worker_token = _WORKER_SEM.set(asyncio.Semaphore(max_workers))
        candidates = [
            a for a in cfg.get('accounts', [])
            if (a['name'] == only if only else (chats is not None or a.get('enabled') is not False))
        ]
        if chats is not None:
            targets = [a for a in candidates if any(str(g['chat']) in chats for g in a.get('groups', []))]
        else:
            with_groups = [a for a in candidates if any(g.get('enabled') is not False for g in a.get('groups', []))]
            targets = candidates if only else (with_groups or candidates)
        tasks = [asyncio.create_task(_probe_account(a, cfg, chats)) for a in targets]
        accounts = await asyncio.gather(*tasks)
        total = sum(len(a['chats']) for a in accounts)
        ok = sum(chat['ok'] for a in accounts for chat in a['chats'])
        res = {'time': PROBE['started'], 'accounts': accounts, 'summary': {'total': total, 'ok': ok, 'bad': total-ok, 'account_errors': sum(bool(a['error']) for a in accounts)}}
        with _UI_LOCK:
            PROBE['result'] = res
            return PROBE['result']
    finally:
        try:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if any(not task.done() for task in tasks):
                cancel_gather = asyncio.gather(*tasks, return_exceptions=True)
                while not cancel_gather.done():
                    try:
                        await asyncio.shield(cancel_gather)
                    except asyncio.CancelledError:
                        pass
            with _UI_LOCK:
                PROBE.update(running=False, progress='')
                ACTIVITY['act'] = ''
        finally:
            lock.release()
            reset_timezone(zone_token)
            if sem_token is not None:
                _LAUNCH_SEM.reset(sem_token)
            if worker_token is not None:
                _WORKER_SEM.reset(worker_token)
