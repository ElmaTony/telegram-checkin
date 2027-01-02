#!/usr/bin/env python3
"""Local control panel: atomic jobs, full evidence, safe configuration and sessions."""
import asyncio
import concurrent.futures
import copy
import csv
import hashlib
import io
import ipaddress
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from collections import Counter, deque
from datetime import datetime, timedelta
from pathlib import Path

import yaml
from flask import Flask, Response, jsonify, redirect, request
from werkzeug.exceptions import HTTPException

from core import BASE_DIR
from core.paths import RESOURCE_DIR, account_lock_path, login_command, resolve_image_path, visible_browser_available
from core.config import CONFIG_PATH, load_config, normalize_config, safe_name, save_config, validate_config
from core.history import HISTORY_DIR
from core.locks import FileLock, disable_windows_quick_edit
from core.log import LOG_PATH, setup_logging
from core.proxy import _make_direct_opener, check_network_readiness, is_real_web_engine
from core.logic import (group_actions, infer_method, judge_replies, feedback_hint, recheck_eligible, _kw_hit,
                        _result_keyword_hit, DEFAULT_SUCCESS_KW, DEFAULT_FAIL_KW)
from core.runner import ACTIVITY, _UI_LOCK, _blocked_systems, run_probe_round, run_web_round, ui_snapshot
from core import state as _state_mod
from core.state import load_state, save_state
from core.storage import atomic_write
from core.timeutil import date_for, now as local_now
from core import scheduler, notifications, messager, updater, migration
from core.messager_auth import MessagerAuthError, extract_uid_from_local_storage, write_account_uid_cache

HOST = '127.0.0.1'
GUI_HTML = RESOURCE_DIR / 'gui.html'
MOBILE_HTML = RESOURCE_DIR / 'mobile.html'
app = Flask(__name__, static_folder=str(RESOURCE_DIR/'static'))
app.config['MAX_CONTENT_LENGTH'] = 32 * 1024 * 1024
app.json.ensure_ascii = False
log = logging.getLogger('checkin')
BOT = {'loop': None, 'busy': False, 'scanning': False, 'cfg_error': None, 'task': None,
       'cancel_requested': False, 'login_process': None, 'qr_session': None, 'job': None}
TRIGGER = {'event': threading.Event(), 'only': None, 'chats': None, 'chats_by_account': None, 'mode': 'checkin', 'notify': True, 'run_messager': True}
_lock = threading.RLock()
_ACCOUNT_BUSY_LOCK = threading.Lock()
_ACCOUNT_BUSY_SNAPSHOT = {'scanning': False, 'scan_account': '', 'login_active': False, 'login_account': '', 'login_process': None, 'qr_session': None}
_test_push_lock = threading.Lock()
SCHEDULER = None
_RUNTIME_LISTEN = {'host': None, 'port': None, 'token': '', 'dual_stack': False}
_RESTART_STATE = {'closing': False, 'pending': False}
_ORIGINAL_LOAD_STATE = load_state
_CACHE_LOCK = threading.RLock()
_CFG_CACHE = {'sig': None, 'data': None}
_STATE_CACHE = {'sig': None, 'data': None}


def _invalidate_cfg_cache():
    with _CACHE_LOCK:
        _CFG_CACHE['sig'] = None
        _CFG_CACHE['data'] = None
    with _lock:
        BOT['cfg_error'] = None


def _invalidate_state_cache():
    with _CACHE_LOCK:
        _STATE_CACHE['sig'] = None
        _STATE_CACHE['data'] = None


class _LoopNotReadyError(RuntimeError):
    pass


def _safe_now(cfg=None):
    try:
        return local_now(cfg if cfg is not None else read_cfg())
    except Exception:
        return local_now()


def read_cfg(*, readonly=False):
    if not CONFIG_PATH.exists():
        return {'accounts': []}
    try:
        st = CONFIG_PATH.stat()
        sig = (str(CONFIG_PATH), st.st_mtime_ns, st.st_size)
        with _CACHE_LOCK:
            if _CFG_CACHE['sig'] == sig and isinstance(_CFG_CACHE['data'], dict):
                return _CFG_CACHE['data'] if readonly else copy.deepcopy(_CFG_CACHE['data'])
        value = yaml.safe_load(CONFIG_PATH.read_text(encoding='utf-8')) or {}
        if not isinstance(value, dict):
            raise ValueError('配置必须是对象')
        normalize_config(value)
        with _CACHE_LOCK:
            _CFG_CACHE['sig'] = sig
            _CFG_CACHE['data'] = value if readonly else copy.deepcopy(value)
        return value
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise ValueError(f'无法读取配置：{error}') from error


_ORIGINAL_READ_CFG = read_cfg


def _cached_gui_token():
    if read_cfg is not _ORIGINAL_READ_CFG:
        return str(read_cfg().get('gui_token') or '').strip()
    if not CONFIG_PATH.exists():
        listen_host = str(_RUNTIME_LISTEN.get('host') or '').strip().lower().strip('[]')
        if listen_host and listen_host not in ('127.0.0.1', 'localhost', '::1') and _RUNTIME_LISTEN.get('token'):
            raise ValueError('配置文件暂时缺失，沿用已启用访问令牌')
        return ''
    try:
        st = CONFIG_PATH.stat()
        sig = (str(CONFIG_PATH), st.st_mtime_ns, st.st_size)
        with _CACHE_LOCK:
            if _CFG_CACHE['sig'] == sig and isinstance(_CFG_CACHE['data'], dict):
                return str(_CFG_CACHE['data'].get('gui_token') or '').strip()
    except OSError as error:
        raise ValueError(f'配置暂时不可读：{error}') from error
    return str(read_cfg().get('gui_token') or '').strip()


def _fast_load_state(*, readonly=False):
    if load_state is not _ORIGINAL_LOAD_STATE:
        return load_state()
    spath = _state_mod.STATE_PATH
    try:
        if not spath.exists():
            if spath.with_suffix('.json.bak').exists():
                return load_state()
            return {}
        st = spath.stat()
        sig = (str(spath), st.st_mtime_ns, st.st_size)
        with _CACHE_LOCK:
            if _STATE_CACHE['sig'] == sig and isinstance(_STATE_CACHE['data'], dict):
                return _STATE_CACHE['data'] if readonly else copy.deepcopy(_STATE_CACHE['data'])
    except OSError:
        return load_state()
    loaded = load_state()
    if isinstance(loaded, dict):
        with _CACHE_LOCK:
            _STATE_CACHE['sig'] = sig
            _STATE_CACHE['data'] = loaded if readonly else copy.deepcopy(loaded)
    return loaded


def _sync_account_busy_snapshot():
    """在持有 _lock 或更新 BOT 状态后同步不可变快照，供 MESSAGER 无锁读取避免 AB-BA 互锁。"""
    job = BOT.get('job') or {}
    qr = BOT.get('qr_session')
    proc = BOT.get('login_process')
    snap = {
        'scanning': bool(BOT.get('scanning')),
        'scan_account': str(job.get('scan_account') or '').strip(),
        'login_active': bool(qr is not None or proc is not None),
        'login_account': str(job.get('scan_account') or job.get('account') or '').strip(),
        'login_process': proc,
        'qr_session': qr,
    }
    with _ACCOUNT_BUSY_LOCK:
        _ACCOUNT_BUSY_SNAPSHOT.clear()
        _ACCOUNT_BUSY_SNAPSHOT.update(snap)


def _is_account_busy_for_messager(account_name):
    """Return True when the given account is occupied by web scanning, QR login, or interactive login."""
    acc = str(account_name or '').strip()
    if not acc:
        return False
    # 仅读取轻锁快照，严禁获取 gui._lock，彻底消除 gui._lock ↔ MESSAGER._lock 互锁死锁
    with _ACCOUNT_BUSY_LOCK:
        snap = dict(_ACCOUNT_BUSY_SNAPSHOT)
    if snap['scanning']:
        scan_acc = snap['scan_account']
        if not scan_acc or scan_acc == acc:
            return True
    proc = snap.get('login_process')
    qr = snap.get('qr_session')
    proc_alive = False
    if proc is not None:
        try:
            proc_alive = proc.poll() is None
        except Exception:
            proc_alive = False
    qr_alive = False
    if qr is not None:
        try:
            qr_alive = not qr.is_finished()
        except Exception:
            qr_alive = False
    if proc_alive or qr_alive:
        login_acc = snap['login_account']
        if not login_acc or login_acc == acc:
            return True
    return False


def _is_updating_or_restarting_for_messager():
    if _RESTART_STATE.get('pending') or _RESTART_STATE.get('closing'):
        return True
    try:
        if updater.get_update_progress().get('in_progress'):
            return True
    except Exception:
        pass
    return False


MESSAGER = messager.MessagerService(
    read_cfg,
    lambda: bool(BOT['busy'] and not BOT['scanning']),
    recover_on_init=False,
    is_account_busy=_is_account_busy_for_messager,
    is_updating=_is_updating_or_restarting_for_messager,
)


def revision(cfg):
    return hashlib.sha256(json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def body():
    if request.content_length and request.content_length > 16 * 1024 * 1024:
        raise ValueError('请求正文过大（上限 16 MB）')
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise ValueError('请求正文必须是 JSON 对象')
    return value


def _busy_msg():
    return '当前任务正在运行或排队，请等待结束或取消任务'


def _refresh_login():
    changed = False
    process = BOT.get('login_process')
    if process is not None and process.poll() is not None:
        returncode = process.returncode
        cancelled = bool(BOT.get('cancel_requested'))
        BOT.update(busy=False, scanning=False, login_process=None, cancel_requested=False)
        changed = True
        if BOT.get('job'):
            status = 'completed' if returncode == 0 else ('cancelled' if cancelled else 'failed')
            error = '' if status != 'failed' else '登录未完成，请重试扫码'
            BOT['job'].update(status=status, error=error, ended=f'{_safe_now():%H:%M:%S}')
    qr = BOT.get('qr_session')
    if qr is not None and qr.is_finished():
        snap = qr.snapshot()
        BOT.update(busy=False, scanning=False, qr_session=None, cancel_requested=False)
        changed = True
        if BOT.get('job'):
            st = snap.get('status')
            status = 'completed' if st == 'completed' else ('cancelled' if st == 'cancelled' else 'failed')
            error = snap.get('error') or ('' if status != 'failed' else '登录未完成，请重试扫码')
            BOT['job'].update(status=status, error=error, ended=f'{_safe_now():%H:%M:%S}')
    if changed:
        _sync_account_busy_snapshot()


def _assert_not_restarting():
    if _RESTART_STATE.get('pending') or _RESTART_STATE.get('closing'):
        raise RuntimeError('服务即将重启以应用更新，请稍候片刻再操作')


def _assert_not_updating():
    try:
        if updater.is_updater_locked(BASE_DIR):
            raise RuntimeError('正在下载或安装版本更新，请等待完成后再启动新任务')
        snap = updater.read_update_status(base_dir=BASE_DIR)
        if snap.get('in_progress') or (snap.get('progress') or {}).get('in_progress'):
            raise RuntimeError('正在下载或安装版本更新，请等待完成后再启动新任务')
    except RuntimeError:
        raise
    except Exception:
        pass


def _schedule_graceful_restart(cb, payload, delay_sec, target_ver, *, from_update=True, progress_msg=''):
    with _lock:
        if _RESTART_STATE.get('pending') or _RESTART_STATE.get('closing'):
            return False
        _RESTART_STATE['pending'] = True
        if from_update and progress_msg:
            updater._set_progress('restarting', progress_msg, in_progress=True, percent=100, cancellable=False, target_version=target_ver)

    def _fire():
        with _lock:
            _refresh_login()
            still_busy = bool(BOT['busy'] or BOT['scanning'] or MESSAGER.active)
            if still_busy:
                _RESTART_STATE['pending'] = False
        if still_busy:
            if from_update:
                log.info('[自动更新] 新版本 v%s 已就绪，当前有任务正在执行，已推迟自动重启', target_ver)
                updater._set_progress(
                    'restart_deferred',
                    f'v{target_ver} 安装完成，当前有任务运行已暂停自动重启，请在空闲时点击「立即重启启用」',
                    in_progress=False,
                    percent=100,
                    cancellable=False,
                    target_version=target_ver,
                )
            else:
                log.info('[远程控制] 监听配置已保存，当前有任务正在执行，已推迟自动重启')
            return
        try:
            cb(payload)
        finally:
            if not _RESTART_STATE.get('closing'):
                with _lock:
                    _RESTART_STATE['pending'] = False
                if from_update:
                    updater._set_progress(
                        'restart_deferred',
                        f'v{target_ver} 重启已暂缓（检测到任务正忙或重启跳过），请在空闲时点击「立即重启启用」',
                        in_progress=False,
                        percent=100,
                        cancellable=False,
                        target_version=target_ver,
                    )

    threading.Timer(delay_sec, _fire).start()
    return True


def _reserve(mode, scanning=False, show_browser=True, scan_account=''):
    _assert_not_restarting()
    _assert_not_updating()
    _refresh_login()
    if BOT['busy'] or BOT['scanning']:
        raise RuntimeError(_busy_msg())
    if mode == 'login' and not visible_browser_available():
        raise ValueError('当前服务器没有可视桌面，请在服务器桌面或 X11 转发环境中完成首次扫码登录')
    show_browser = show_browser and visible_browser_available()
    job = {'id': uuid.uuid4().hex, 'mode': mode, 'status': 'queued',
           'created': _safe_now().isoformat(timespec='seconds'), 'error': '', 'retry_map': {},
           'show_browser': show_browser}
    if scan_account:
        job['scan_account'] = str(scan_account)
    with _UI_LOCK:
        ACTIVITY.update(act='', accounts={})
    BOT.update(busy=True, scanning=scanning, job=job, cancel_requested=False)
    _sync_account_busy_snapshot()
    return job['id']


def _release_trigger_round_lock():
    lk = TRIGGER.pop('round_lock', None)
    if lk is not None:
        try:
            lk.release()
        except Exception:
            pass


def _release(job_id, status='completed', error=''):
    with _lock:
        job = BOT.get('job')
        if job and job['id'] == job_id and (BOT['busy'] or job.get('status') in ('queued', 'running', 'cancelling')):
            _release_trigger_round_lock()
            _invalidate_state_cache()
            BOT.update(busy=False, scanning=False, task=None)
            job.update(status=status, error=error, ended=f'{_safe_now():%H:%M:%S}')
            _sync_account_busy_snapshot()
            if job.get('scheduled'):
                try:
                    try:
                        sched_cfg = read_cfg()
                    except (RuntimeError, OSError, ValueError):
                        sched_cfg = None
                    scheduler.complete(job_id, status, error, sched_cfg)
                except (RuntimeError, OSError, ValueError):
                    log.exception('无法保存定时任务结束状态，请核对后再操作')


async def _submit_scheduled(cfg, current):
    if updater.is_updater_locked(BASE_DIR) or updater.get_update_progress().get('in_progress'):
        return False
    await MESSAGER.wait_until_idle_slot(timeout=90.0)
    with _lock:
        _refresh_login()
        if _RESTART_STATE.get('pending') or _RESTART_STATE.get('closing'):
            return False
        if updater.is_updater_locked(BASE_DIR) or updater.get_update_progress().get('in_progress'):
            return False
        if BOT['busy'] or BOT['scanning']:
            return False
        try:
            round_lock = FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock').acquire()
        except RuntimeError:
            return False
        job_id = None
        try:
            schedule = cfg.get('schedule') if isinstance(cfg.get('schedule'), dict) else {}
            job_id = _reserve('checkin', show_browser=not schedule.get('headless', True))
            BOT['job']['scheduled'] = True
            BOT['job']['notify'] = True
            BOT['job']['run_messager'] = True
            if not scheduler.claim(cfg, job_id, current):
                BOT['job']['scheduled'] = False
                _release(job_id, 'cancelled')
                return False
            _release_trigger_round_lock()
            claimed_date = date_for(cfg, current) if current is not None else f'{local_now(cfg):%Y-%m-%d}'
            TRIGGER.update(
                only=None, chats=None, chats_by_account=None, mode='checkin',
                scheduled_accounts=schedule.get('accounts', []), notify=True, run_messager=True,
                round_lock=round_lock, round_date=claimed_date,
            )
            round_lock = None
            TRIGGER['event'].set()
        except BaseException:
            if job_id is not None:
                if BOT.get('job') and BOT['job'].get('id') == job_id:
                    BOT['job']['scheduled'] = False
                _release(job_id, 'failed', '定时任务未能持久化，未执行')
            raise
        finally:
            if round_lock is not None:
                round_lock.release()
    return True


def call(coro, timeout=240):
    if not BOT['loop'] or not BOT['loop'].is_running():
        coro.close()
        raise _LoopNotReadyError('后台尚未就绪，请稍后重试')
    future = asyncio.run_coroutine_threadsafe(coro, BOT['loop'])
    try:
        return future.result(timeout=timeout)
    except TimeoutError:
        future.cancel()  # The coroutine finally owns release; never unlock a live browser early.
        raise TimeoutError('读取超时，已请求停止；浏览器清理结束前保持占用')


async def bot_loop():
    while not BOT.get('stopping'):
        while not TRIGGER['event'].is_set():
            if BOT.get('stopping'):
                return
            await asyncio.sleep(.15)
        with _lock:
            if not TRIGGER['event'].is_set():
                continue
            only, chats, chats_by_account, mode = TRIGGER['only'], TRIGGER['chats'], TRIGGER.get('chats_by_account'), TRIGGER['mode']
            should_notify = bool(TRIGGER.get('notify', True))
            should_run_messager = bool(TRIGGER.get('run_messager', True)) and mode == 'checkin'
            job_id = BOT['job']['id']
            scheduled = bool(BOT['job'].get('scheduled'))
            scheduled_accounts = list(TRIGGER.get('scheduled_accounts') or []) if scheduled else []
            held_round_lock = TRIGGER.pop('round_lock', None)
            claimed_round_date = TRIGGER.pop('round_date', None) if scheduled else TRIGGER.pop('round_date', None) and None
            TRIGGER['event'].clear()
            BOT['job']['status'] = 'running'
        source = '每日定时签到' if scheduled else '手动签到'
        cfg = None
        round_date = None
        try:
            cfg = load_config()
            round_date = claimed_round_date or f'{local_now(cfg):%Y-%m-%d}'
            if scheduled:
                scheduler.complete(job_id, 'running', cfg=cfg)
            # Manual tasks explicitly choose a visible browser; never inherit an audit's mode.
            job_show_browser = bool(BOT['job'].get('show_browser', True))
            cfg['web_headless'] = not job_show_browser
            BOT['cfg_error'] = None
            async def _run_operation():
                nonlocal held_round_lock
                await MESSAGER.wait_until_idle_slot(timeout=90.0)
                if mode == 'probe':
                    return await run_probe_round(cfg, only, chats)
                lock_already_held = held_round_lock is not None
                try:
                    round_res = await run_web_round(
                        cfg, load_state(), only, chats,
                        chats_by_account=chats_by_account,
                        recheck=mode == 'recheck',
                        accounts=scheduled_accounts,
                        today=round_date,
                        lock_held=lock_already_held,
                    )
                    if mode == 'checkin' and scheduled and round_res and not BOT.get('cancel_requested') and not BOT.get('stopping'):
                        from checkin import maybe_auto_recheck, maybe_auto_retry_unsent
                        _, round_res = await maybe_auto_retry_unsent(
                            run_web_round, cfg, round_res, today=round_date, accounts=scheduled_accounts, lock_held=lock_already_held
                        )
                        if round_res and not BOT.get('cancel_requested') and not BOT.get('stopping'):
                            _, round_res = await maybe_auto_recheck(
                                run_web_round, cfg, round_res, today=round_date, accounts=scheduled_accounts, lock_held=lock_already_held
                            )
                finally:
                    if held_round_lock is not None:
                        try:
                            held_round_lock.release()
                        except Exception:
                            pass
                        held_round_lock = None
                return round_res
            task = asyncio.create_task(_run_operation())
            with _lock:
                BOT['task'] = task
                if BOT['cancel_requested']:
                    task.cancel()
            result = await task
            notify_accounts = list(chats_by_account.keys()) if chats_by_account else scheduled_accounts
            if mode != 'probe':
                with _lock:
                    BOT['job']['retry_map'] = result
            if mode == 'checkin':
                if should_notify:
                    notification = await _notify_job(cfg, only=only, chats=chats, chats_by_account=chats_by_account, accounts=notify_accounts, source=source, today=round_date)
                else:
                    notification = {'ok': True, 'skipped': True, 'reason': 'single_chat'}
                with _lock:
                    BOT['job']['notification'] = notification
            _release(job_id)
            if mode == 'checkin' and should_run_messager and not BOT.get('stopping'):
                linked_accounts = [only] if only else (list(chats_by_account.keys()) if chats_by_account else (scheduled_accounts if scheduled_accounts else None))
                try:
                    enqueue_res = MESSAGER.enqueue_checkin_tasks(
                        cfg,
                        BOT['loop'],
                        accounts=linked_accounts,
                        visible_ok=visible_browser_available(),
                        show_browser=False if (scheduled and not job_show_browser) else None,
                        triggered_by_checkin=True,
                        scheduled_run=scheduled,
                    )
                    if enqueue_res.get('queued'):
                        log.info('[签到联动发言] 签到已完成，已自动触发 %d 个关联发言任务', enqueue_res['queued'])
                    elif enqueue_res.get('deferred'):
                        log.info('[签到联动发言] 签到已完成，%d 个带预约时间的关联发言方案将按各自预约时间准点执行', enqueue_res['deferred'])
                except Exception as msg_err:
                    log.warning('[签到联动发言] 触发关联发言任务未完成：%s', msg_err)
        except asyncio.CancelledError:
            notify_accounts = list(chats_by_account.keys()) if chats_by_account else scheduled_accounts
            if cfg is not None and mode == 'checkin' and not BOT.get('stopping'):
                if should_notify:
                    notification = await _notify_job(cfg, only=only, chats=chats, chats_by_account=chats_by_account, accounts=notify_accounts, cancelled=True, source=source, today=round_date)
                else:
                    notification = {'ok': True, 'skipped': True, 'reason': 'single_chat'}
                with _lock:
                    BOT['job']['notification'] = notification
            _release(job_id, 'cancelled')
        except (Exception, SystemExit) as error:
            notify_accounts = list(chats_by_account.keys()) if chats_by_account else scheduled_accounts
            BOT['cfg_error'] = str(error) if isinstance(error, SystemExit) else None
            log.exception('任务执行失败')
            if cfg is not None and mode == 'checkin':
                if should_notify:
                    notification = await _notify_job(cfg, only=only, chats=chats, chats_by_account=chats_by_account, accounts=notify_accounts, error=str(error), source=source, today=round_date)
                else:
                    notification = {'ok': True, 'skipped': True, 'reason': 'single_chat'}
                with _lock:
                    BOT['job']['notification'] = notification
            _release(job_id, 'failed', str(error))
        finally:
            if held_round_lock is not None:
                try:
                    held_round_lock.release()
                except Exception:
                    pass
                held_round_lock = None


async def _notify_job(cfg, **kwargs):
    try:
        return await notifications.notify_round(cfg, load_state(), **kwargs)
    except Exception:
        return {'ok': False, 'error': '通知未完成，签到结果请在控制台核对'}


@app.errorhandler(ValueError)
def invalid_input(error):
    return jsonify(ok=False, error=str(error)), 400


@app.errorhandler(MessagerAuthError)
def messager_auth_error(error):
    return jsonify(
        ok=False,
        error=str(error),
        auth_code=getattr(error, 'code', 'unauthorized'),
        uid=getattr(error, 'uid', ''),
        account=getattr(error, 'account', ''),
        jti=getattr(error, 'jti', ''),
    ), 403


class RevisionConflictError(RuntimeError):
    """Raised when a save payload carries a stale config revision."""


@app.errorhandler(RevisionConflictError)
def revision_conflict(error):
    return jsonify(ok=False, error=str(error), code='revision_conflict'), 409


@app.errorhandler(RuntimeError)
def conflict(error):
    return jsonify(ok=False, error=str(error)), 409


@app.errorhandler(TimeoutError)
def timed_out(error):
    return jsonify(ok=False, error=str(error)), 408


@app.errorhandler(OSError)
def file_error(error):
    log.exception('本地文件操作失败')
    return jsonify(ok=False, error=f'本地文件操作未完成：{error}'), 503


@app.errorhandler(HTTPException)
def http_error(error):
    if request.path.startswith('/api/'):
        return jsonify(ok=False, error=error.description or str(error)), error.code or 500
    return error


@app.errorhandler(Exception)
def internal_error(error):
    if isinstance(error, HTTPException):
        return http_error(error)
    log.exception('接口请求发生未捕获异常：%s', request.path)
    if request.path.startswith('/api/'):
        return jsonify(ok=False, error='服务器内部错误，请查看日志'), 500
    return Response('Internal Server Error', status=500, mimetype='text/plain')


def _app_version():
    return updater.BOOT_VERSION


def _render_shell_html(html_path):
    html = html_path.read_text(encoding='utf-8')
    ver = _app_version()
    if ver:
        qver = urllib.parse.quote(ver, safe='')
        for asset in ('design-tokens.css', 'app.css', 'app.js', 'mobile.css', 'mobile.js'):
            html = html.replace(f'"/static/{asset}"', f'"/static/{asset}?v={qver}"')
    return Response(html, mimetype='text/html')


@app.get('/')
def index():
    return _render_shell_html(GUI_HTML)


@app.get('/m')
def mobile_index():
    return _render_shell_html(MOBILE_HTML)


@app.get('/mobile')
def mobile_redirect():
    return redirect('/m', code=302)


@app.get('/manifest.webmanifest')
def web_manifest():
    payload = {
        'name': 'Telegram 签到 · 远程控制',
        'short_name': 'TG 签到',
        'description': 'Telegram Web 多账号自动化签到与发言远程控制工作台',
        'start_url': '/m',
        'scope': '/',
        'display': 'standalone',
        'background_color': '#eef2f7',
        'theme_color': '#007AFF',
        'icons': [
            {
                'src': '/static/icon.svg',
                'sizes': 'any',
                'type': 'image/svg+xml',
                'purpose': 'any maskable',
            }
        ],
    }
    return Response(json.dumps(payload, ensure_ascii=False), mimetype='application/manifest+json')


@app.get('/favicon.ico')
def favicon():
    icon_path = RESOURCE_DIR / 'static' / 'icon.svg'
    if icon_path.is_file():
        return Response(icon_path.read_bytes(), mimetype='image/svg+xml')
    return Response(status=204)


_STATUS_ACTION_KEYS = ('method', 'confirm', 'sent', 'clicked', 'buttons_complete',
                       'button_only', 'button_mid', 'sent_mids', 'confirmed_by_reply', 'error', 'warning')
_STATUS_EVIDENCE_KEYS = ('mid', 't', 'source', 'rm')


def _slim_actions(actions):
    return [{k: a[k] for k in _STATUS_ACTION_KEYS if k in a}
            for a in (actions or []) if isinstance(a, dict)]


def _slim_evidence(items):
    trusted, unrelated = [], []
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        slim = {k: item[k] for k in _STATUS_EVIDENCE_KEYS if k in item}
        is_unrelated = slim.get('source') == 'unrelated'
        if isinstance(slim.get('t'), str):
            limit = 300 if is_unrelated else 1200
            if len(slim['t']) > limit:
                slim['t'] = slim['t'][:limit - 1] + '…'
        (unrelated if is_unrelated else trusted).append(slim)
    return [*trusted, *unrelated[-12:]]


@app.get('/api/status')
def api_status():
    with _lock:
        _refresh_login()
    cfg_read_err = None
    try:
        cfg = read_cfg(readonly=True) if read_cfg is _ORIGINAL_READ_CFG else read_cfg()
        val_err = validate_config(cfg)
        if val_err:
            cfg_read_err = val_err
            if not isinstance(cfg, dict) or not isinstance(cfg.get('accounts'), list):
                cfg = {'accounts': []}
    except ValueError as err:
        cfg = {'accounts': []}
        cfg_read_err = str(err)
    try:
        with _lock:
            is_busy_now = bool(BOT.get('busy'))
        state = load_state() if is_busy_now else _fast_load_state(readonly=True)
        if not isinstance(state, dict):
            state = {}
    except Exception:
        state = {}
    try:
        now_dt = local_now(cfg)
    except Exception:
        now_dt = local_now({})
    today = f'{now_dt:%Y-%m-%d}'
    profiles_dir = BASE_DIR / 'data' / 'web_profiles'
    accounts = []
    raw_accounts = cfg.get('accounts') if isinstance(cfg.get('accounts'), list) else []
    raw_last_all = state.get('_last') if isinstance(state.get('_last'), dict) else {}
    raw_chat_cache_all = state.get('_chat_cache') if isinstance(state.get('_chat_cache'), dict) else {}
    raw_titles = state.get('_titles') if isinstance(state.get('_titles'), dict) else {}
    safe_judge_cfg = {
        'success_keywords': cfg.get('success_keywords') if isinstance(cfg.get('success_keywords'), list) else [],
        'fail_keywords': cfg.get('fail_keywords') if isinstance(cfg.get('fail_keywords'), list) else [],
    }
    if not cfg_read_err:
        with _lock:
            if BOT['cfg_error']:
                BOT['cfg_error'] = None
    for account in raw_accounts:
        if not isinstance(account, dict) or not isinstance(account.get('name'), str) or not account['name'].strip():
            continue
        raw_acc_groups = account.get('groups')
        raw_groups = [g for g in raw_acc_groups if isinstance(g, dict) and g.get('chat') is not None] if isinstance(raw_acc_groups, list) else []
        groups = []
        blocked = _blocked_systems(raw_groups, state, account['name'], today)
        chat_cache = raw_chat_cache_all.get(account['name']) if isinstance(raw_chat_cache_all.get(account['name']), dict) else {}
        cache_lists = chat_cache.get('lists') if isinstance(chat_cache.get('lists'), dict) else {}
        cache_topics = chat_cache.get('topics') if isinstance(chat_cache.get('topics'), dict) else {}
        forum_ids = {str(item['id']) for dialogs in cache_lists.values() if isinstance(dialogs, list) for item in dialogs if isinstance(item, dict) and item.get('is_forum') and item.get('id') is not None}
        forum_ids.update(str(chat) for chat, item in cache_topics.items() if isinstance(item, dict) and item.get('is_forum'))
        acc_last_map = raw_last_all.get(account['name']) if isinstance(raw_last_all.get(account['name']), dict) else {}
        acc_done_map = state.get(account['name']) if isinstance(state.get(account['name']), dict) else {}
        acc_last_error = ''
        acc_last_error_ts = ''
        for group in raw_groups:
            chat = str(group['chat'])
            raw_latest = acc_last_map.get(chat)
            latest = raw_latest if isinstance(raw_latest, dict) and raw_latest.get('date') == today else {}
            done = acc_done_map.get(chat) == today
            actions = group_actions(group)
            safe_group = group if (
                (not isinstance(group.get('success_keywords'), (int, float, bool, str)))
                and (not isinstance(group.get('fail_keywords'), (int, float, bool, str)))
            ) else {**group, 'success_keywords': [], 'fail_keywords': []}
            raw_ev = latest.get('evidence') if isinstance(latest.get('evidence'), list) else []
            candidates=[item for item in raw_ev if isinstance(item, dict) and item.get('source')=='unrelated'
                        and any(word in str(item.get('t','')) for word in ('签到','打卡','积分'))
                        and judge_replies(safe_group,safe_judge_cfg,[str(item.get('t',''))])!='unconfirmed']
            g_confirm = latest.get('confirm') or ('success' if done else None)
            if group.get('enabled') is not False and g_confirm in ('failed', 'unconfirmed'):
                g_err = str(latest.get('error') or latest.get('recheck_error') or latest.get('detail') or '').strip()
                g_ts = str(latest.get('time') or '')
                if g_err and g_ts >= acc_last_error_ts:
                    acc_last_error = g_err[:180]
                    acc_last_error_ts = g_ts
            share_grp = group.get('share_group') if isinstance(group.get('share_group'), str) else ''
            groups.append({**latest, 'actions': _slim_actions(latest.get('actions')),
                           'evidence': _slim_evidence(raw_ev), 'chat': chat,
                           'candidate_replies': candidates, 'feedback_hint': feedback_hint(safe_group, safe_judge_cfg, latest),
                           'name': group.get('title') or raw_titles.get(chat) or chat,
                           'method': infer_method(actions[0]), 'methods': [infer_method(action) for action in actions], 'action_count': len(actions),
                           'share_group': share_grp, 'topic': group.get('topic', ''),
                           'enabled': group.get('enabled') is not False,
                           'reply_wait_seconds': group.get('reply_wait_seconds'),
                           'system_blocked': bool(share_grp and share_grp in blocked and not done and not latest.get('confirm')),
                           'topic_id': group.get('topic_id'), 'is_forum': bool(group.get('is_forum') or group.get('topic') or chat in forum_ids),
                           'source': latest.get('source') or ('legacy' if latest or done else 'unknown'),
                           'done': done, 'confirm': g_confirm,
                           'can_recheck': recheck_eligible(latest, today)})
        try:
            prof = safe_name(account['name'])
            is_logged = (profiles_dir / f'{prof}.loggedin').is_file()
            staged_session = (profiles_dir / f'{prof}.session.json').is_file()
        except ValueError:
            is_logged = False
            staged_session = False
        active_groups = [g for g in groups if g['enabled']]
        accounts.append({'name': account['name'], 'status': '上次已登录' if is_logged else '待扫码',
                         'enabled': account.get('enabled') is not False,
                         'web_proxy': str(account.get('web_proxy') or ''),
                         'staged_session': staged_session,
                         'last_error': acc_last_error,
                         'done': sum(g['confirm'] == 'success' for g in active_groups), 'total': len(active_groups), 'groups': groups})
    with _lock:
        _refresh_login()
        busy = BOT['busy']
        scanning = bool(BOT['scanning'])
        job_snapshot = copy.deepcopy(BOT['job'])
        cfg_error = BOT['cfg_error'] or cfg_read_err
    progress_snapshot, probe_snapshot, activity_act = ui_snapshot()
    can_restart = bool(_UPDATE_RESTART_CALLBACK)
    return jsonify(accounts=accounts, today=today, busy=busy, scanning=scanning, activity=activity_act,
                   version=_app_version(), boot_id=updater.BOOT_ID,
                   browser={'visible_available': visible_browser_available()}, server_time=now_dt.timestamp(),
                   progress=progress_snapshot, job=job_snapshot, cfg_error=cfg_error, probe=probe_snapshot,
                   automation={**scheduler.describe(cfg), 'active': bool(SCHEDULER and SCHEDULER.active),
                               'service_error': SCHEDULER.error if SCHEDULER else '',
                               'notifications_enabled': bool((cfg.get('notifications') or {}).get('enabled')),
                               'only_on_issues': bool((cfg.get('notifications') or {}).get('only_on_issues')),
                               'sendkey_configured': bool(notifications.key_status().get('configured'))},
                   notification=notifications.last_status(),
                   auto_update=copy.deepcopy(cfg.get('auto_update') if isinstance(cfg.get('auto_update'), dict) else {}),
                   update_status=updater.read_update_status(base_dir=BASE_DIR, can_self_restart=can_restart),
                   messager=MESSAGER.summary(cfg))


@app.get('/api/automation')
def api_automation_get():
    cfg = read_cfg()
    payload = MESSAGER.get_payload(cfg)
    messager_windows = []
    for t in payload.get('tasks', []):
        if not isinstance(t, dict):
            continue
        label = t.get('name') or t.get('title') or t.get('chat') or ''
        res = t.get('reservation')
        has_scheme_res = bool(isinstance(res, dict) and res.get('enabled'))
        for w in messager.iter_scheduled_windows(t, include_once=True, include_checkin_linked=not has_scheme_res):
            messager_windows.append({
                'id': f"{t.get('id', '')}::{w.get('id', '')}",
                'name': label,
                'start_time': w.get('start_time', ''),
                'end_time': w.get('end_time', ''),
                'schedule_mode': w.get('schedule_mode', 'daily'),
                'daily_enabled': bool(w.get('daily_enabled')),
                'once_enabled': bool(w.get('once_enabled')),
            })
        if isinstance(res, dict) and res.get('enabled') and res.get('start_time') and res.get('end_time'):
            messager_windows.append({
                'id': f"{t.get('id', '')}::__scheme__",
                'name': f'{label}（预约启动窗）',
                'start_time': res.get('start_time', ''),
                'end_time': res.get('end_time', ''),
                'schedule_mode': res.get('schedule_mode', 'once'),
                'weekdays': list(res.get('weekdays') or []),
                'daily_enabled': res.get('schedule_mode') == 'daily',
                'once_enabled': res.get('schedule_mode') == 'once',
                'weekly_enabled': res.get('schedule_mode') == 'weekly',
            })
    state_runs_map = (payload.get('state') or {}).get('runs')
    active_slots = list(state_runs_map.values()) if isinstance(state_runs_map, dict) and state_runs_map else [payload.get('state') or {}]
    for rt_state in active_slots:
        if not isinstance(rt_state, dict):
            continue
        rt_task = rt_state.get('task') or {}
        rt_enabled = rt_task.get('windows_enabled', rt_task.get('mode') == 'window')
        if rt_state.get('status') in messager.ACTIVE_STATUSES and rt_enabled:
            rt_label = rt_task.get('name') or rt_task.get('title') or rt_task.get('chat') or '当前活动任务'
            rt_wins = rt_task.get('windows') if isinstance(rt_task.get('windows'), list) and rt_task.get('windows') else [rt_task]
            for w in rt_wins:
                if not isinstance(w, dict) or not w.get('start_time') or not w.get('end_time'):
                    continue
                messager_windows.append({
                    'id': f"{rt_task.get('id', '')}::{w.get('id', 'active')}",
                    'name': rt_label,
                    'start_time': w.get('start_time', ''),
                    'end_time': w.get('end_time', ''),
                    'daily_enabled': bool(w.get('daily_enabled', rt_task.get('daily_enabled'))),
                    'active_run': True,
                })
    sch = cfg.get('schedule') if isinstance(cfg.get('schedule'), dict) else {}
    return jsonify(ok=True, **scheduler.describe(cfg), notifications=cfg.get('notifications', {}),
                   key=notifications.key_status(), notification=notifications.last_status(), revision=revision(cfg),
                   active=bool(SCHEDULER and SCHEDULER.active), service_error=SCHEDULER.error if SCHEDULER else '',
                   messager_windows=messager_windows,
                   schedule_extra={
                       'auto_retry_failed': bool(sch.get('auto_retry_failed', True)),
                       'auto_retry_delay_seconds': int(30 if sch.get('auto_retry_delay_seconds') is None else sch.get('auto_retry_delay_seconds')),
                       'auto_recheck': bool(sch.get('auto_recheck', True)),
                       'auto_recheck_delay_seconds': int(45 if sch.get('auto_recheck_delay_seconds') is None else sch.get('auto_recheck_delay_seconds')),
                       'auto_resume_messager': bool(sch.get('auto_resume_messager', True)),
                   },
                   low_resource_mode=migration.is_low_resource_mode(cfg),
                   auto_update=copy.deepcopy(cfg.get('auto_update') if isinstance(cfg.get('auto_update'), dict) else {}),
                   update_status=updater.read_update_status(base_dir=BASE_DIR, can_self_restart=bool(_UPDATE_RESTART_CALLBACK)),
                   messager_max_concurrency=migration.resolve_max_concurrency(cfg))


_SCHEDULE_EXTRA_KEYS = (
    'auto_retry_failed',
    'auto_retry_delay_seconds',
    'auto_recheck',
    'auto_recheck_delay_seconds',
    'auto_resume_messager',
)


@app.post('/api/automation')
def api_automation_save():
    data = body()
    if 'sendkey' in data and not isinstance(data['sendkey'], str):
        raise ValueError('SendKey 必须是字符串')
    key = data.get('sendkey', '').strip()
    if key:
        notifications.validate_key(key)
    if 'clear_sendkey' in data and not isinstance(data['clear_sendkey'], bool):
        raise ValueError('clear_sendkey 必须是布尔值')
    if key and data.get('clear_sendkey'):
        raise ValueError('不能同时替换和删除 SendKey')
    with _lock, FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock'):
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy']:
            raise RuntimeError(_busy_msg())
        cfg = read_cfg()
        _verify_revision(data, cfg)
        old_sch = cfg.get('schedule') if isinstance(cfg.get('schedule'), dict) else {}
        new_sch = copy.deepcopy(data.get('schedule', old_sch))
        if isinstance(new_sch, dict):
            for ext_key in _SCHEDULE_EXTRA_KEYS:
                if ext_key not in new_sch and ext_key in old_sch:
                    new_sch[ext_key] = old_sch[ext_key]
            if isinstance(data.get('schedule_extra'), dict):
                for ext_key in _SCHEDULE_EXTRA_KEYS:
                    if ext_key in data['schedule_extra']:
                        new_sch[ext_key] = data['schedule_extra'][ext_key]
        old_noti = cfg.get('notifications') if isinstance(cfg.get('notifications'), dict) else {}
        new_noti = copy.deepcopy(data.get('notifications', old_noti))
        if isinstance(new_noti, dict) and 'messager_alerts' not in new_noti and 'messager_alerts' in old_noti:
            new_noti['messager_alerts'] = old_noti['messager_alerts']
        cfg.update(schedule=new_sch, notifications=new_noti)
        if isinstance(data.get('auto_update'), dict):
            cur_au = dict(cfg.get('auto_update') or {}) if isinstance(cfg.get('auto_update'), dict) else {}
            for au_key in ('enabled', 'check_interval_hours', 'apply_automatically', 'proxy'):
                if au_key in data['auto_update']:
                    cur_au[au_key] = data['auto_update'][au_key]
            cfg['auto_update'] = cur_au
        if 'messager_max_concurrency' in data and data['messager_max_concurrency'] is not None:
            cfg['messager_max_concurrency'] = data['messager_max_concurrency']
        if 'low_resource_mode' in data and data['low_resource_mode'] is not None:
            cfg['low_resource_mode'] = data['low_resource_mode']
        error = validate_config(cfg)
        if error:
            raise ValueError(error)
        MESSAGER.validate_checkin_schedule(cfg)
        key_change = bool(key or data.get('clear_sendkey'))
        previous_secret_raw = notifications.SECRETS_PATH.read_bytes() if key_change and notifications.SECRETS_PATH.exists() else None
        try:
            if key_change:
                notifications.save_key(key)
            if (cfg.get('notifications') or {}).get('enabled') and not notifications.key_status()['configured']:
                raise ValueError('启用微信推送前请先保存有效 SendKey')
            with FileLock(BASE_DIR / 'data' / 'locks' / 'config.lock').acquire(timeout=5.0):
                save_config(cfg)
            _invalidate_cfg_cache()
        except BaseException:
            if key_change:
                if previous_secret_raw is not None:
                    tmp_sec = notifications.SECRETS_PATH.with_name(f'.{notifications.SECRETS_PATH.name}.{uuid.uuid4().hex}.tmp')
                    try:
                        tmp_sec.parent.mkdir(parents=True, exist_ok=True)
                        tmp_sec.write_bytes(previous_secret_raw)
                        if os.name != 'nt':
                            tmp_sec.chmod(0o600)
                        os.replace(tmp_sec, notifications.SECRETS_PATH)
                    except OSError:
                        try:
                            tmp_sec.unlink(missing_ok=True)
                        except OSError:
                            pass
                elif notifications.SECRETS_PATH.exists():
                    try:
                        notifications.SECRETS_PATH.unlink()
                    except OSError:
                        pass
            raise
    return api_automation_get()


@app.post('/api/notifications/test')
def api_notification_test():
    body()
    # Limit accidental double-clicks; test and production delivery each use one request.
    if not _test_push_lock.acquire(blocking=False):
        raise RuntimeError('测试通知正在发送，请等待结果')
    try:
        previous = notifications.last_status()
        if previous.get('kind') == 'test' and previous.get('ok') and previous.get('time'):
            try:
                if 0 <= (local_now(read_cfg()) - datetime.fromisoformat(previous['time'])).total_seconds() < 30:
                    raise RuntimeError('请等待 30 秒再测试，避免重复占用推送额度')
            except (ValueError, TypeError):
                pass
        result = notifications.send_preview(read_cfg(), load_state())
    finally:
        _test_push_lock.release()
    return jsonify(**result), 200 if result['ok'] else 502


@app.get('/api/config')
def api_config_get():
    cfg = read_cfg()
    rev = revision(cfg)
    public_cfg = {k: v for k, v in cfg.items() if k != 'gui_token'}
    return jsonify(**public_cfg, _revision=rev, _effective_low_resource_mode=migration.is_low_resource_mode(cfg))


@app.post('/api/config/parse')
def api_config_parse():
    data = body()
    text = data.get('text')
    if not isinstance(text, str) or not text.strip():
        raise ValueError('请提供非空的 JSON 或 YAML 配置内容')
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ValueError(f'配置格式无法解析：{error}') from error
    if not isinstance(parsed, dict) or not isinstance(parsed.get('accounts'), list):
        raise ValueError('配置文件必须为对象且包含 accounts 数组')
    parsed_for_validate = copy.deepcopy(parsed)
    if not str(parsed_for_validate.get('gui_token') or '').strip():
        raw_host = str(parsed_for_validate.get('gui_host') or '').strip().lower().strip('[]')
        if raw_host and raw_host not in ('127.0.0.1', 'localhost', '::1'):
            cur_tok = _current_token()
            if cur_tok:
                parsed_for_validate['gui_token'] = cur_tok
    error = validate_config(parsed_for_validate)
    if error:
        raise ValueError(error)
    parsed.pop('gui_token', None)
    normalize_config(parsed)
    try:
        json.dumps(parsed, ensure_ascii=False)
    except TypeError as error:
        raise ValueError('配置包含不支持的数据类型，请检查日期或特殊标签') from error
    return jsonify(ok=True, cfg=parsed)


def _verify_revision(data, current):
    if data.get('revision') and data['revision'] != revision(current):
        raise RevisionConflictError('配置已被其他窗口修改，请重新载入并合并你的草稿')


_ALLOWED_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp'}
_MAX_IMAGE_UPLOAD_BYTES = 10 * 1024 * 1024


@app.post('/api/images/upload')
def api_images_upload():
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT.get('busy') and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍候完成后再上传图片')
    uploaded = request.files.get('file') if request.files else None
    if uploaded is None:
        raise ValueError('请选择要上传的图片文件')
    raw_name = str(uploaded.filename or '')
    ext = Path(raw_name).suffix.lower()
    if ext not in _ALLOWED_IMAGE_EXTS:
        raise ValueError('仅支持 png / jpg / jpeg / gif / webp / bmp 格式图片')
    raw_bytes = uploaded.read(_MAX_IMAGE_UPLOAD_BYTES + 1)
    if not raw_bytes:
        raise ValueError('图片文件不能为空')
    if len(raw_bytes) > _MAX_IMAGE_UPLOAD_BYTES:
        raise ValueError('图片文件大小不能超过 10 MB')
    stem = re.sub(r'[^A-Za-z0-9._-]+', '-', Path(raw_name).stem).strip('._-') or 'image'
    digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
    fname = f'{stem[:32]}-{digest}{ext}'
    img_dir = BASE_DIR / 'images'
    img_dir.mkdir(parents=True, exist_ok=True)
    dest = img_dir / fname
    if not dest.exists():
        tmp = img_dir / f'.{fname}.{uuid.uuid4().hex}.tmp'
        try:
            tmp.write_bytes(raw_bytes)
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    rel_path = f'images/{fname}'
    return jsonify(ok=True, path=rel_path, url=f'/api/images/preview?path={urllib.parse.quote(rel_path, safe="/")}')


@app.get('/api/images/preview')
def api_images_preview():
    raw_path = str(request.args.get('path') or '').strip()
    if not raw_path:
        raise ValueError('缺少图片路径参数')
    images_root = (BASE_DIR / 'images').resolve()
    resolved = resolve_image_path(raw_path, base_dir=BASE_DIR).resolve()
    try:
        resolved.relative_to(images_root)
    except ValueError:
        return jsonify(ok=False, error='仅支持预览 images 目录内的图片'), 403
    if resolved.suffix.lower() not in _ALLOWED_IMAGE_EXTS:
        return jsonify(ok=False, error='不支持的图片格式'), 403
    if not resolved.is_file():
        return jsonify(ok=False, error='图片文件不存在'), 404
    mimetype, _ = mimetypes.guess_type(str(resolved))
    return Response(
        resolved.read_bytes(),
        mimetype=mimetype or 'application/octet-stream',
        headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, max-age=300'},
    )


@app.post('/api/config')
def api_config_save():
    data = body()
    has_wrapper = 'cfg' in data
    cfg = data.get('cfg', data)
    if not isinstance(cfg, dict):
        raise ValueError('配置必须是对象')
    cfg = copy.deepcopy(cfg)
    cfg.pop('_revision', None)
    cfg.pop('_effective_low_resource_mode', None)
    if not has_wrapper:
        cfg.pop('revision', None)
        cfg.pop('renames', None)
    renames = data.get('renames', {})
    if not isinstance(renames, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in renames.items()):
        raise ValueError('renames 必须是账号名映射')
    active_renames = {old: new for old, new in renames.items() if old != new}
    if len(set(active_renames.values())) != len(active_renames):
        raise ValueError('不能将多个旧账号同时改名为同一账号')
    if active_renames and isinstance(cfg.get('schedule'), dict) and isinstance(cfg['schedule'].get('accounts'), list):
        cfg['schedule']['accounts'] = list(dict.fromkeys(active_renames.get(name, name) for name in cfg['schedule']['accounts']))
    from web_engine import PROFILES_DIR
    warnings = []
    with _lock, FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock'):
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy']:
            raise RuntimeError(_busy_msg())
        current = read_cfg()
        _verify_revision(data, current)
        if 'gui_token' not in cfg and 'gui_token' in current:
            cfg['gui_token'] = current['gui_token']
        listen_host = str(_RUNTIME_LISTEN.get('host') or '').strip().lower().strip('[]')
        if (listen_host and listen_host not in ('127.0.0.1', 'localhost', '::1')
                and not os.environ.get('CHECKIN_GUI_TOKEN', '').strip()
                and not str(cfg.get('gui_token') or '').strip()):
            raise ValueError('监听非本机地址时不能清空 gui_token')
        if (isinstance(current.get('schedule'), dict)
                and isinstance(cfg.get('schedule'), dict)
                and isinstance(cfg.get('accounts'), list)):
            valid_names = {a.get('name') for a in cfg['accounts'] if isinstance(a, dict) and isinstance(a.get('name'), str)}
            sch_accounts = cfg['schedule'].get('accounts')
            if isinstance(sch_accounts, list) and all(isinstance(n, str) for n in sch_accounts) and len(set(sch_accounts)) == len(sch_accounts):
                had_selected = bool(sch_accounts)
                filtered = [n for n in sch_accounts if n in valid_names]
                cfg['schedule']['accounts'] = filtered
                if (cfg['schedule'].get('enabled') is True and current['schedule'].get('enabled') is True
                        and ((had_selected and not filtered) or not any(
                            a.get('enabled') is not False and isinstance(a.get('groups'), list) and any((not isinstance(g, dict) or g.get('enabled') is not False) for g in a['groups'])
                            for a in cfg['accounts'] if isinstance(a, dict) and (not filtered or a.get('name') in filtered)
                        ))):
                    cfg['schedule']['enabled'] = False
                    warnings.append('已自动关闭定时计划（当前计划范围内已无可用签到会话）')
        error = validate_config(cfg)
        if error:
            raise ValueError(error)
        MESSAGER.validate_checkin_schedule(cfg)
        normalize_config(cfg)
        old_names = {a['name'] for a in (current.get('accounts') or []) if isinstance(a, dict) and isinstance(a.get('name'), str)}
        new_names = {a['name'] for a in cfg.get('accounts', []) if isinstance(a, dict) and isinstance(a.get('name'), str)}
        for old, new in active_renames.items():
            if old not in old_names or new not in new_names:
                raise ValueError('改名映射中的账号不存在')
        removed_accounts = old_names - new_names - set(active_renames.keys())
        overwritten_names = (set(active_renames.values()) & old_names) - set(active_renames.keys())
        if overwritten_names:
            conflict_list = '、'.join(sorted(overwritten_names))
            raise ValueError(f'新账号名「{conflict_list}」与正在移除的旧账号冲突，请先删除旧账号并保存配置后再执行改名')
        removed_profile_cf = {safe_name(n).casefold() for n in removed_accounts}
        rename_dst_conflict = [
            f'{old}→{new}'
            for old, new in active_renames.items()
            if safe_name(new).casefold() in removed_profile_cf and safe_name(new).casefold() != safe_name(old).casefold()
        ]
        if rename_dst_conflict:
            raise ValueError(f'账号改名目标（{"、".join(rename_dst_conflict)}）与正在移除的旧账号会话文件名冲突，请先删除旧账号并保存后再改名')
        blocked_acc = next((acc for acc in ({*active_renames.keys(), *removed_accounts}) if MESSAGER.uses_account(acc)), None)
        if blocked_acc:
            raise RuntimeError(f'账号「{blocked_acc}」正在执行群聊发言任务，请先停止发言任务后再修改或移除')
        BOT['busy'] = True
        state = load_state()
        locks, staged_moves, final_moves, removed_uid_moves = [], [], [], []
        staging_dir = None
        messager_snapshot = None
        original_state = copy.deepcopy(state)
        original_text = CONFIG_PATH.read_text(encoding='utf-8') if CONFIG_PATH.exists() else None
        config_written = False
        try:
            blocked_acc = next((acc for acc in ({*active_renames.keys(), *removed_accounts}) if MESSAGER.uses_account(acc)), None)
            if blocked_acc:
                raise RuntimeError(f'账号「{blocked_acc}」正在执行群聊发言任务，请先停止发言任务后再修改或移除')
            new_profile_cf_set = {safe_name(n).casefold() for n in new_names if isinstance(n, str)}
            lock_names = sorted(
                {safe_name(name).casefold() for pair in active_renames.items() for name in pair}
                | {safe_name(rem).casefold() for rem in removed_accounts}
            )
            for key in lock_names:
                locks.append(FileLock(account_lock_path(PROFILES_DIR.parent.parent, key)).acquire())
            if active_renames:
                moving_sources = {safe_name(old).casefold() for old in active_renames}
                pairs = []
                for old, new in active_renames.items():
                    old_profile, new_profile = safe_name(old), safe_name(new)
                    dst = PROFILES_DIR / new_profile
                    dst_marker = PROFILES_DIR / (new_profile + '.loggedin')
                    dst_session = PROFILES_DIR / (new_profile + '.session.json')
                    dst_bak = PROFILES_DIR / (new_profile + '.session.applied.bak')
                    dst_uid = PROFILES_DIR / (new_profile + '.uid.json')
                    if (dst.exists() or dst_marker.exists() or dst_session.exists() or dst_bak.exists() or dst_uid.exists()) and new_profile.casefold() not in moving_sources and old_profile.casefold() != new_profile.casefold():
                        raise RuntimeError('新账号名对应的登录会话已存在，请更换名称')
                    pairs.append((old_profile, new_profile))
                staging_root = PROFILES_DIR.parent / 'session-rename'
                staging_dir = staging_root / uuid.uuid4().hex
                staging_dir.mkdir(parents=True, exist_ok=True)
                for idx, (old_profile, new_profile) in enumerate(pairs):
                    for suffix in ('', '.loggedin', '.session.json', '.session.applied.bak', '.uid.json'):
                        source = PROFILES_DIR / (old_profile + suffix)
                        target = PROFILES_DIR / (new_profile + suffix)
                        if source.exists() and old_profile != new_profile:
                            temp = staging_dir / f'{idx}{suffix or ".dir"}'
                            source.rename(temp)
                            staged_moves.append((source, temp, target))
                for source, temp, target in staged_moves:
                    temp.rename(target)
                    final_moves.append((source, target))
                popped_top = {old: state.pop(old) for old in active_renames if old in state}
                for old, val in popped_top.items():
                    state[active_renames[old]] = val
                for key in ('_last', '_chat_cache'):
                    bucket = state.get(key)
                    if isinstance(bucket, dict):
                        popped = {old: bucket.pop(old) for old in active_renames if old in bucket}
                        for old, val in popped.items():
                            bucket[active_renames[old]] = val
            if removed_accounts:
                for rem in sorted(removed_accounts):
                    state.pop(rem, None)
                    for key in ('_last', '_chat_cache'):
                        bucket = state.get(key)
                        if isinstance(bucket, dict):
                            bucket.pop(rem, None)
                    try:
                        rem_prof = safe_name(rem)
                        if rem_prof.casefold() not in new_profile_cf_set:
                            uid_src = (PROFILES_DIR.resolve() / (rem_prof + '.uid.json')).resolve()
                            if uid_src.parent == PROFILES_DIR.resolve() and uid_src.exists():
                                if staging_dir is None:
                                    staging_dir = PROFILES_DIR.parent / 'session-rename' / uuid.uuid4().hex
                                    staging_dir.mkdir(parents=True, exist_ok=True)
                                uid_tmp = staging_dir / f'rm-{len(removed_uid_moves)}.uid.json'
                                uid_src.rename(uid_tmp)
                                removed_uid_moves.append((uid_src, uid_tmp))
                            if any((PROFILES_DIR / f'{rem_prof}{suf}').exists() for suf in ('', '.loggedin', '.session.json', '.session.applied.bak')):
                                warnings.append(f'账号「{rem}」已从配置移除，但本地登录会话仍保留（如需彻底清理请手动删除会话文件）')
                    except ValueError:
                        pass
                if isinstance(state.get('_titles'), dict):
                    remaining_chats = {str(g.get('chat')) for a in cfg.get('accounts', []) for g in a.get('groups', [])}
                    for title_chat in list(state['_titles'].keys()):
                        if title_chat not in remaining_chats:
                            state['_titles'].pop(title_chat, None)
            with FileLock(BASE_DIR / 'data' / 'locks' / 'config.lock').acquire(timeout=5.0):
                save_config(cfg)
            _invalidate_cfg_cache()
            config_written = True
            if active_renames or removed_accounts:
                save_state(state)
                _invalidate_state_cache()
                messager_snapshot = MESSAGER.apply_account_changes(active_renames, removed_accounts)
            for _uid_src, uid_tmp in removed_uid_moves:
                if uid_tmp.exists():
                    try:
                        uid_tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
            for acc_key in ({*removed_accounts, *active_renames.keys(), *active_renames.values()}):
                MESSAGER.auth_service.invalidate_uid_cache(acc_key)
        except BaseException:
            if messager_snapshot is not None:
                MESSAGER.restore_account_snapshot(messager_snapshot)
            for uid_src, uid_tmp in reversed(removed_uid_moves):
                if uid_tmp.exists():
                    uid_tmp.rename(uid_src)
            if final_moves:
                rollback_dir = PROFILES_DIR.parent / 'session-rename' / ('rb-' + uuid.uuid4().hex)
                rollback_dir.mkdir(parents=True, exist_ok=True)
                rb_temp = []
                for idx, (source, target) in enumerate(reversed(final_moves)):
                    if target.exists():
                        tmp = rollback_dir / str(idx)
                        target.rename(tmp)
                        rb_temp.append((source, tmp))
                for source, tmp in rb_temp:
                    tmp.rename(source)
                shutil.rmtree(rollback_dir, ignore_errors=True)
            for source, temp, _ in reversed(staged_moves):
                if temp.exists():
                    temp.rename(source)
            if config_written:
                if original_text is not None:
                    atomic_write(CONFIG_PATH, original_text)
                else:
                    CONFIG_PATH.unlink(missing_ok=True)
                _invalidate_cfg_cache()
                save_state(original_state)
                _invalidate_state_cache()
            MESSAGER.auth_service.invalidate_uid_cache()
            raise
        finally:
            BOT['busy'] = False
            if staging_dir and staging_dir.exists():
                if not any(staging_dir.iterdir()):
                    shutil.rmtree(staging_dir, ignore_errors=True)
                else:
                    log.warning('改名暂存目录仍有未恢复文件，已保留以防会话丢失：%s', staging_dir)
            for lock in locks:
                lock.release()
    return jsonify(ok=True, warnings=warnings, revision=revision(cfg))


def _queue(mode):
    data = body()
    show_browser = data.get('show_browser', visible_browser_available())
    if not isinstance(show_browser, bool):
        raise ValueError('show_browser 必须是布尔值')
    if data.get('account') is not None and not isinstance(data['account'], str):
        raise ValueError('account 必须是账号名字符串')
    if isinstance(data.get('account'), str) and not data['account'].strip():
        raise ValueError('指定账号不能为空；执行全部账号时请省略 account')
    account = data.get('account') or None
    chats = data.get('chats')
    if chats is not None and (not isinstance(chats, list) or not chats or len(chats)>1000 or any(not isinstance(c, str) for c in chats)):
        raise ValueError('chats 必须是非空字符串数组，最多 1000 项')
    raw_cba = data.get('chats_by_account')
    req_cba = None
    total_cba_chats = 0
    if raw_cba is not None:
        if account is not None or chats is not None:
            raise ValueError('chats_by_account 不能与 account 或 chats 同时指定')
        if mode == 'probe':
            raise ValueError('只读体检暂不支持 chats_by_account 参数')
        if not isinstance(raw_cba, dict) or not raw_cba:
            raise ValueError('chats_by_account 必须是非空对象')
        req_cba = {}
        for acc_k, ch_list in raw_cba.items():
            if not isinstance(acc_k, str) or not acc_k.strip():
                raise ValueError('chats_by_account 的账号名必须是非空字符串')
            if not isinstance(ch_list, list) or not ch_list or any(not isinstance(c, str) or not c.strip() for c in ch_list):
                raise ValueError(f'账号「{acc_k}」的群聊列表必须是非空字符串数组')
            dedup_chats = list(dict.fromkeys(c.strip() for c in ch_list))
            req_cba[acc_k.strip()] = dedup_chats
            total_cba_chats += len(dedup_chats)
        if total_cba_chats < 1 or total_cba_chats > 1000:
            raise ValueError('批量选择的会话总数必须在 1 到 1000 之间')
    notify = data.get('notify')
    if notify is not None and not isinstance(notify, bool):
        raise ValueError('notify 必须是布尔值')
    is_partial_subset = bool((chats is not None and len(set(chats)) == 1) or req_cba is not None)
    should_notify = (not is_partial_subset) if notify is None else notify
    run_messager = data.get('run_messager')
    if run_messager is not None and not isinstance(run_messager, bool):
        raise ValueError('run_messager 必须是布尔值')
    should_run_messager = (mode == 'checkin' and not is_partial_subset) if run_messager is None else (bool(run_messager) and mode == 'checkin')
    with _lock:
        cfg = read_cfg()
        error = validate_config(cfg)
        if error:
            raise ValueError(error)
        acc_map = {a['name']: a for a in cfg.get('accounts', []) if isinstance(a, dict) and a.get('name')}
        if account is not None and account not in acc_map:
            raise ValueError('找不到指定账号')
        if req_cba is not None:
            for acc_k, ch_list in req_cba.items():
                if acc_k not in acc_map:
                    raise ValueError(f'找不到指定账号：{acc_k}')
                valid_set = {str(g['chat']) for g in acc_map[acc_k].get('groups', [])}
                if not set(ch_list).issubset(valid_set):
                    raise ValueError(f'账号「{acc_k}」存在不在配置中的指定会话')
            chosen = [acc_map[acc_k] for acc_k in req_cba]
        else:
            chosen = [a for a in cfg.get('accounts', []) if not account or a['name'] == account]
        if not chosen:
            raise ValueError('尚未配置账号，请先添加账号')
        if mode != 'probe' and not any(a.get('groups') for a in chosen):
            raise ValueError('没有可执行的签到会话，请先添加账号和群')
        if chats and not set(chats).issubset({str(g['chat']) for a in chosen for g in a.get('groups', [])}):
            raise ValueError('指定会话不在当前账号配置中')
        chats_by_account = req_cba
        if mode == 'recheck':
            today_str = f'{local_now(cfg):%Y-%m-%d}'
            state_last = load_state().get('_last', {})
            if req_cba is not None:
                for acc_k, ch_list in req_cba.items():
                    acc_last_map = state_last.get(acc_k) if isinstance(state_last, dict) else None
                    if not isinstance(acc_last_map, dict):
                        acc_last_map = {}
                    if any(not recheck_eligible(acc_last_map.get(chat) if isinstance(acc_last_map.get(chat), dict) else {}, today_str) for chat in ch_list):
                        raise ValueError('只能补查今天且保留发送消息 ID 或可靠发送边界的结果；旧记录请先在 Telegram 核对')
            elif chats is not None:
                if not account:
                    raise ValueError('补查指定会话时必须提供账号')
                acc_last_map = state_last.get(account) if isinstance(state_last, dict) else None
                if not isinstance(acc_last_map, dict):
                    acc_last_map = {}
                if any(not recheck_eligible(acc_last_map.get(chat) if isinstance(acc_last_map.get(chat), dict) else {}, today_str) for chat in chats):
                    raise ValueError('只能补查今天且保留发送消息 ID 或可靠发送边界的结果；旧记录请先在 Telegram 核对')
            else:
                chats_by_account = {}
                for item in chosen:
                    if not account and item.get('enabled') is False:
                        continue
                    acc_last = state_last.get(item['name'])
                    if not isinstance(acc_last, dict):
                        continue
                    eligible = []
                    for g in item.get('groups', []):
                        if not isinstance(g, dict) or g.get('enabled') is False:
                            continue
                        chat_key = str(g['chat'])
                        rec = acc_last.get(chat_key)
                        if (
                            isinstance(rec, dict)
                            and rec.get('date') == today_str
                            and rec.get('confirm') != 'success'
                            and recheck_eligible(rec, today_str)
                        ):
                            eligible.append(chat_key)
                    if eligible:
                        chats_by_account[item['name']] = eligible
                if not chats_by_account:
                    raise ValueError('当前范围内没有可安全补查的待核对会话')
        job_id = _reserve(mode, show_browser=show_browser)
        BOT['job']['notify'] = should_notify
        BOT['job']['run_messager'] = should_run_messager
        TRIGGER.update(only=account, chats=chats, chats_by_account=chats_by_account, mode=mode, scheduled_accounts=[], notify=should_notify, run_messager=should_run_messager)
        TRIGGER['event'].set()
    return jsonify(ok=True, job_id=job_id), 202


@app.post('/api/checkin_now')
def api_checkin_now():
    return _queue('checkin')


@app.post('/api/recheck')
def api_recheck():
    return _queue('recheck')


@app.post('/api/probe')
def api_probe():
    return _queue('probe')


@app.post('/api/cancel')
def api_cancel():
    body()
    with _lock:
        _refresh_login()
        if BOT.get('login_process'):
            BOT['cancel_requested'] = True
            if BOT.get('job'):
                BOT['job']['status'] = 'cancelling'
            try:
                BOT['login_process'].terminate()
            except OSError:
                pass
            return jsonify(ok=True)
        if BOT.get('qr_session'):
            BOT['cancel_requested'] = True
            if BOT.get('job'):
                BOT['job']['status'] = 'cancelling'
            qr = BOT['qr_session']
            if BOT.get('loop') and BOT['loop'].is_running():
                BOT['loop'].call_soon_threadsafe(qr.cancel)
            else:
                qr.cancel()
            return jsonify(ok=True)
        if not BOT['busy']:
            return jsonify(ok=True)
        BOT['cancel_requested'] = True
        if BOT.get('job'):
            BOT['job']['status'] = 'cancelling'
        job_mode = (BOT.get('job') or {}).get('mode')
        if BOT['task']:
            BOT['loop'].call_soon_threadsafe(BOT['task'].cancel)
        elif TRIGGER['event'].is_set():
            TRIGGER['event'].clear()
            _release_trigger_round_lock()
            _release(BOT['job']['id'], 'cancelled')
        elif job_mode in ('cloud_export', 'cloud_diagnose'):
            return jsonify(ok=True, note='已标记取消，当前同步步骤收尾后自动释放占用')
    return jsonify(ok=True)


@app.post('/api/web_login')
def api_web_login():
    data = body()
    account = data.get('account')
    mode = data.get('mode', 'auto')
    if not isinstance(mode, str) or mode not in ('auto', 'qr', 'window'):
        raise ValueError('登录模式无效（auto / qr / window）')
    use_qr = mode == 'qr' or (mode == 'auto' and not visible_browser_available())
    with _lock:
        cfg = read_cfg()
        acc_obj = next((a for a in cfg.get('accounts', []) if a.get('name') == account), None)
        if not isinstance(account, str) or not acc_obj:
            raise ValueError('找不到指定账号，请先保存配置')
        if MESSAGER.uses_account(account):
            raise RuntimeError(f'账号「{account}」正在执行群聊发言任务，请先停止发言任务后再登录')
        if not use_qr:
            job_id = _reserve('login', scan_account=account)
            try:
                process = subprocess.Popen(login_command(account),
                                           cwd=BASE_DIR, creationflags=0x08000000 if os.name == 'nt' else 0)
                BOT.update(login_process=process)
                BOT['job'].update(status='running', account=account)
                _sync_account_busy_snapshot()
            except Exception:
                _release(job_id, 'failed', '登录浏览器启动失败')
                raise
            return jsonify(ok=True, job_id=job_id, login_mode='window'), 202

        if not BOT['loop'] or not BOT['loop'].is_running():
            raise _LoopNotReadyError('后台尚未就绪，请稍后重试')
        from web_engine import HeadlessQrLoginSession
        job_id = _reserve('qr_login', scanning=True, show_browser=False, scan_account=account)

        def _on_qr_done(session):
            with _lock:
                if BOT.get('qr_session') is session:
                    _refresh_login()

        session = HeadlessQrLoginSession(acc_obj, cfg, on_done=_on_qr_done)
        BOT.update(qr_session=session)
        BOT['job'].update(status='running', account=account)
        _sync_account_busy_snapshot()
        try:
            BOT['loop'].call_soon_threadsafe(lambda: BOT['loop'].create_task(session.run()))
        except Exception:
            BOT.update(qr_session=None)
            _sync_account_busy_snapshot()
            _release(job_id, 'failed', '网页扫码会话启动失败')
            raise
    return jsonify(ok=True, job_id=job_id, login_mode='qr'), 202


@app.get('/api/web_login/state')
def api_web_login_state():
    with _lock:
        _refresh_login()
        qr = BOT.get('qr_session')
        job = copy.deepcopy(BOT.get('job'))
    if qr is not None:
        return jsonify(qr.snapshot())
    if job and job.get('mode') == 'qr_login':
        return jsonify({
            'ok': True,
            'active': job.get('status') in ('queued', 'running', 'cancelling'),
            'account': job.get('account', ''),
            'status': job.get('status', 'idle'),
            'phase': job.get('error') or ('登录成功，已保存离线会话' if job.get('status') == 'completed' else '扫码登录已结束'),
            'qr_image': '',
            'qr_seq': 0,
            'password_hint': '',
            'password_submitting': False,
            'password_error': '',
            'error': job.get('error', ''),
            'remaining_seconds': 0,
        })
    return jsonify({'ok': True, 'active': False, 'status': 'idle'})


@app.post('/api/web_login/password')
def api_web_login_password():
    data = body()
    pwd = data.get('password')
    if not isinstance(pwd, str) or not pwd:
        raise ValueError('请输入两步验证密码')
    with _lock:
        _refresh_login()
        qr = BOT.get('qr_session')
    if qr is None:
        raise RuntimeError('当前没有进行中的网页扫码登录会话')
    snap = call(qr.submit_password(pwd), timeout=25)
    with _lock:
        _refresh_login()
    return jsonify(snap)


def _scan(account_name, folder='', refresh=False, folders_only=False, topic_chat=None, title=''):
    cfg = read_cfg()
    account = next((a for a in cfg.get('accounts', []) if a['name'] == account_name), None)
    if not account:
        raise ValueError('找不到指定账号')
    if topic_chat is not None:
        if not isinstance(topic_chat, str) or not re.fullmatch(r'-?[0-9]+', topic_chat.strip()):
            raise ValueError('请先选择数字会话 ID')
        topic_chat = topic_chat.strip()
    cache = load_state().get('_chat_cache', {}).get(account_name, {})
    topic_cache = cache.get('topics', {}).get(topic_chat, {})
    # Windows clocks can round datetime.now() slightly behind time.time().
    # Accept subsecond skew without treating a freshly written cache as stale.
    if topic_chat is not None and not refresh and topic_cache and -1 <= local_now().timestamp()-topic_cache.get('checked_at', 0) < 300:
        return {'ok':True, **topic_cache, 'cached':True}
    cached_dialogs = cache.get('lists', {}).get(folder)
    if topic_chat is None and not refresh and not folders_only and cached_dialogs and all('is_forum' in item for item in cached_dialogs):
        return {'ok': True, 'dialogs': cached_dialogs, 'folders': cache.get('folders', []), 'cached': True, 'updated': cache.get('updated')}
    with _lock:
        job_id = _reserve('scan', scanning=True, show_browser=False, scan_account=account_name)
    scan_entered = threading.Event()
    async def scan():
        scan_entered.set()
        from web_engine import WebEngine
        engine = WebEngine(account, {**cfg, 'web_headless': True})
        failed = None
        try:
            with _lock:
                BOT['task'] = asyncio.current_task()
                if BOT['cancel_requested']:
                    raise asyncio.CancelledError()
                BOT['job']['status'] = 'running'
            await MESSAGER.wait_account_idle_slot(account_name, timeout=90.0)
            if not messager._try_lock_free(BASE_DIR / 'data' / 'locks' / 'round.lock'):
                raise RuntimeError('当前正在执行签到或体检任务，请等待完成后再读取会话列表')
            if is_real_web_engine(engine, cfg) and hasattr(engine, 'preflight_network'):
                await engine.preflight_network()
            await engine.launch()
            if topic_chat is not None:
                result = await engine.list_topics(topic_chat, title, folder or None)
                with FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock'):
                    state = load_state()
                    saved = {**result, 'chat':topic_chat, 'checked_at':local_now().timestamp()}
                    cache = state.setdefault('_chat_cache', {}).setdefault(account_name, {})
                    cache.setdefault('topics', {})[topic_chat] = saved
                    for dialogs in cache.get('lists', {}).values():
                        for dialog in dialogs:
                            if str(dialog.get('id')) == topic_chat:
                                dialog['is_forum'] = result['is_forum']
                                if result['is_forum']:dialog['type'] = '论坛群 · 含话题'
                    save_state(state)
                _invalidate_state_cache()
                return {'ok':True, **saved, 'cached':False}
            if folders_only:
                return {'ok': True, 'folders': await engine.list_folders()}
            dialogs = await engine.list_chats(folder=folder or None)
            folders = await engine.list_folders()
            if not dialogs:
                return {'ok': True, 'dialogs': [], 'folders': folders, 'cached': False}
            with FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock'):
                state = load_state()  # Do not overwrite with the snapshot from before scanning.
                cache = state.setdefault('_chat_cache', {}).setdefault(account_name, {})
                cache.setdefault('lists', {})[folder] = dialogs
                cache.update(folders=folders, updated=f'{local_now(read_cfg()):%Y-%m-%d %H:%M}')
                for dialog in dialogs:
                    if dialog.get('id') and dialog.get('title'):
                        state.setdefault('_titles', {})[str(dialog['id'])] = dialog['title']
                save_state(state)
            _invalidate_state_cache()
            return {'ok': True, 'dialogs': dialogs, 'folders': folders, 'cached': False, 'updated': cache['updated']}
        except BaseException as error:
            failed = error
            raise
        finally:
            try:
                await engine.close()
            finally:
                cancelled = isinstance(failed, asyncio.CancelledError)
                _release(job_id, 'cancelled' if cancelled else ('failed' if failed else 'completed'), '' if cancelled else str(failed or ''))
    try:
        return call(scan(), timeout=300)
    except _LoopNotReadyError:
        _release(job_id, 'failed', '后台尚未就绪')
        raise
    except (asyncio.CancelledError, concurrent.futures.CancelledError):
        _release(job_id, 'cancelled')
        raise RuntimeError('已取消读取操作') from None
    except TimeoutError:
        if not scan_entered.is_set():
            _release(job_id, 'failed', '读取会话超时')
        raise
    except BaseException as err:
        if not scan_entered.is_set():
            _release(job_id, 'failed', str(err) or '读取会话失败')
        raise


@app.get('/api/dialogs')
def api_dialogs():
    return jsonify(_scan(request.args.get('account'), request.args.get('folder', ''), request.args.get('refresh') == '1'))


@app.get('/api/topics')
def api_topics():
    return jsonify(_scan(request.args.get('account'), folder=request.args.get('folder', ''),
                         refresh=request.args.get('refresh') == '1', topic_chat=request.args.get('chat', ''),
                         title=request.args.get('title', '')[:512]))


def _session_paths(name):
    from web_engine import PROFILES_DIR
    root = PROFILES_DIR.resolve()
    sname = safe_name(name)
    profile = (root / sname).resolve()
    marker = (root / (sname + '.loggedin')).resolve()
    session_file = (root / (sname + '.session.json')).resolve()
    if profile.parent != root or marker.parent != root or session_file.parent != root or profile == root:
        raise ValueError('会话路径越界，已拒绝删除')
    return profile, marker, session_file


def _delete_session(name):
    from web_engine import PROFILES_DIR
    profile, marker, session_file = _session_paths(name)
    bak_file = (PROFILES_DIR.resolve() / (safe_name(name) + '.session.applied.bak')).resolve()
    uid_file = (PROFILES_DIR.resolve() / (safe_name(name) + '.uid.json')).resolve()
    with FileLock(account_lock_path(PROFILES_DIR.parent.parent, safe_name(name))):
        if profile.exists():
            shutil.rmtree(profile)
        marker.unlink(missing_ok=True)
        session_file.unlink(missing_ok=True)
        if bak_file.parent == PROFILES_DIR.resolve():
            bak_file.unlink(missing_ok=True)
        if uid_file.parent == PROFILES_DIR.resolve():
            uid_file.unlink(missing_ok=True)
    MESSAGER.auth_service.invalidate_uid_cache(name)


@app.post('/api/delete_session')
def api_delete_session():
    data = body()
    name = data.get('account')
    with _lock, FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock'):
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy']:
            raise RuntimeError(_busy_msg())
        cur_accounts = read_cfg().get('accounts')
        valid_acc_names = {a['name'] for a in cur_accounts if isinstance(a, dict) and isinstance(a.get('name'), str)} if isinstance(cur_accounts, list) else set()
        if not isinstance(name, str) or name not in valid_acc_names:
            raise ValueError('找不到指定账号，未删除任何会话')
        if MESSAGER.uses_account(name):
            raise RuntimeError(f'账号「{name}」正在执行群聊发言任务，请先停止发言任务后再清除会话')
        BOT['busy'] = True
        try:
            if MESSAGER.uses_account(name):
                raise RuntimeError(f'账号「{name}」正在执行群聊发言任务，请先停止发言任务后再清除会话')
            _delete_session(name)
            state = load_state()
            if isinstance(state.get('_chat_cache'), dict) and name in state['_chat_cache']:
                state['_chat_cache'].pop(name, None)
                save_state(state)
                _invalidate_state_cache()
        finally:
            BOT['busy'] = False
    return jsonify(ok=True)


@app.post('/api/delete_account')
def api_delete_account():
    data = body()
    name = data.get('account')
    with _lock, FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock'):
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy']:
            raise RuntimeError(_busy_msg())
        cfg = read_cfg()
        _verify_revision(data, cfg)
        valid_del_names = {a['name'] for a in (cfg.get('accounts') or []) if isinstance(a, dict) and isinstance(a.get('name'), str)}
        if not isinstance(name, str) or name not in valid_del_names:
            raise ValueError('找不到指定账号')
        if MESSAGER.uses_account(name):
            raise RuntimeError(f'账号「{name}」正在执行群聊发言任务，请先停止发言任务后再删除账号')
        BOT['busy'] = True
        try:
            if MESSAGER.uses_account(name):
                raise RuntimeError(f'账号「{name}」正在执行群聊发言任务，请先停止发言任务后再删除账号')
            from web_engine import PROFILES_DIR
            profile, marker, session_file = _session_paths(name)
            # Stage the explicit deletion on the same volume. A failed config write can roll it back.
            trash_root = (PROFILES_DIR.parent / 'session-trash').resolve()
            trash = trash_root / uuid.uuid4().hex
            if trash.parent != trash_root:
                raise ValueError('删除暂存路径无效')
            staged = []
            original_text = CONFIG_PATH.read_text(encoding='utf-8') if CONFIG_PATH.exists() else None
            state = load_state()
            original_state = copy.deepcopy(state)
            state.pop(name, None)
            for key in ('_last', '_chat_cache'):
                if isinstance(state.get(key), dict):
                    state[key].pop(name, None)
            warnings = []
            with FileLock(account_lock_path(PROFILES_DIR.parent.parent, safe_name(name))):
                trash.mkdir(parents=True)
                committed = False
                config_written = False
                try:
                    cfg['accounts'] = [a for a in cfg['accounts'] if a['name'] != name]
                    if isinstance(state.get('_titles'), dict):
                        remaining_chats = {str(g.get('chat')) for a in cfg['accounts'] for g in a.get('groups', [])}
                        for title_chat in list(state['_titles'].keys()):
                            if title_chat not in remaining_chats:
                                state['_titles'].pop(title_chat, None)
                    if isinstance(cfg.get('schedule'), dict) and isinstance(cfg['schedule'].get('accounts'), list):
                        had_selected = bool(cfg['schedule']['accounts'])
                        cfg['schedule']['accounts'] = [acc for acc in cfg['schedule']['accounts'] if acc != name]
                        if cfg['schedule'].get('enabled') and ((had_selected and not cfg['schedule']['accounts']) or not any(
                            a.get('enabled') is not False and any((not isinstance(g, dict) or g.get('enabled') is not False) for g in (a.get('groups') or []))
                            for a in cfg['accounts']
                            if not cfg['schedule']['accounts'] or a['name'] in cfg['schedule']['accounts']
                        )):
                            cfg['schedule']['enabled'] = False
                            warnings.append('已自动关闭定时计划（删除账号后已无可用定时签到会话）')
                    error = validate_config(cfg)
                    if error:
                        raise ValueError(error)
                    bak_file = (PROFILES_DIR.resolve() / (safe_name(name) + '.session.applied.bak')).resolve()
                    uid_file = (PROFILES_DIR.resolve() / (safe_name(name) + '.uid.json')).resolve()
                    session_sources = [profile, marker, session_file]
                    if bak_file.parent == PROFILES_DIR.resolve():
                        session_sources.append(bak_file)
                    if uid_file.parent == PROFILES_DIR.resolve():
                        session_sources.append(uid_file)
                    for source in session_sources:
                        if source.exists():
                            target = trash / source.name
                            source.rename(target)
                            staged.append((source, target))
                    with FileLock(BASE_DIR / 'data' / 'locks' / 'config.lock').acquire(timeout=5.0):
                        save_config(cfg)
                    _invalidate_cfg_cache()
                    config_written = True
                    save_state(state)
                    _invalidate_state_cache()
                    MESSAGER.remove_account(name)
                    committed = True
                    MESSAGER.auth_service.invalidate_uid_cache(name)
                except BaseException:
                    for source, target in reversed(staged):
                        if target.exists():
                            target.rename(source)
                    if config_written:
                        if original_text is not None:
                            atomic_write(CONFIG_PATH, original_text)
                        else:
                            CONFIG_PATH.unlink(missing_ok=True)
                        _invalidate_cfg_cache()
                        save_state(original_state)
                        _invalidate_state_cache()
                    MESSAGER.auth_service.invalidate_uid_cache(name)
                    raise
                finally:
                    # trash is an exact generated child of the verified task-owned trash root.
                    if committed and trash.exists():
                        try:
                            shutil.rmtree(trash)
                        except OSError:
                            warnings.append(f'账号配置已移除；会话暂存目录仍被占用，关闭相关浏览器后清理：{trash}')
                    elif trash.exists() and not any(trash.iterdir()):
                        trash.rmdir()
        finally:
            BOT['busy'] = False
    return jsonify(ok=True, revision=revision(cfg), warnings=warnings)


@app.post('/api/judge')
def api_judge():
    data = body()
    text, group = data.get('text'), data.get('group', {})
    if not isinstance(text, str) or not isinstance(group, dict):
        raise ValueError('请输入反馈文本和群规则')
    for key in ('success_keywords', 'fail_keywords'):
        if key in group and (not isinstance(group[key], list) or any(not isinstance(w, str) for w in group[key])):
            raise ValueError('判定词必须是字符串数组')
    cfg = read_cfg()
    settings = data.get('settings', {})
    if not isinstance(settings, dict):
        raise ValueError('测试设置必须是对象')
    for key in ('success_keywords', 'fail_keywords'):
        if key in settings:
            if not isinstance(settings[key], list) or any(not isinstance(word, str) for word in settings[key]):
                raise ValueError('判定词必须是字符串数组')
            cfg[key] = settings[key]
    confirm = judge_replies(group, cfg, [text], [text])
    keys = ('success_keywords', 'fail_keywords')
    defaults = {'success_keywords': DEFAULT_SUCCESS_KW, 'fail_keywords': DEFAULT_FAIL_KW}
    hits = {key: [word for word in (group.get(key) or cfg.get(key) or defaults[key]) if (_kw_hit(text, word) if group.get(key) else _result_keyword_hit(text, word))] for key in keys}
    return jsonify(ok=True, confirm=confirm, hits=hits, note='仅测试话术匹配，不验证消息归属，也不发送消息')


def _unescape_csv_cell(value):
    s = str(value or '')
    if len(s) >= 2 and s[0] == "'" and (s[1:].lstrip().startswith(('=', '+', '-', '@')) or s[1] in ('\t', '\r')):
        return s[1:]
    return s


def _history_rows(collect_accounts=False, date_from=None, date_to=None):
    rows = []
    accounts = set()
    scoped = date_from is not None or date_to is not None
    f_from = date_from if date_from is not None else request.args.get('from', '')
    f_to = date_to if date_to is not None else request.args.get('to', '')
    f_acc = '' if scoped else request.args.get('account', '')
    f_status = '' if scoped else request.args.get('status', '')
    f_q = '' if scoped else request.args.get('q', '').lower()
    for path in sorted(HISTORY_DIR.glob('*.csv'), reverse=True):
        if not collect_accounts and re.fullmatch(r'\d{4}-\d{2}', path.stem):
            if re.match(r'^\d{4}-\d{2}', f_from) and path.stem < f_from[:7]:
                continue
            if re.match(r'^\d{4}-\d{2}', f_to) and path.stem > f_to[:7]:
                continue
        try:
            with path.open(encoding='utf-8-sig', errors='replace', newline='') as stream:
                reader = csv.reader(line.replace('\x00', '') for line in stream)
                next(reader, None)
                for row in reader:
                    if len(row) < 5:
                        continue
                    clean_row = [row[0], _unescape_csv_cell(row[1]), _unescape_csv_cell(row[2]), row[3], _unescape_csv_cell(row[4])]
                    if collect_accounts and clean_row[1]:
                        accounts.add(clean_row[1])
                    item = dict(zip(('time', 'account', 'group', 'status', 'detail'), clean_row))
                    if f_acc and item['account'] != f_acc:
                        continue
                    if f_status and item['status'] != f_status:
                        continue
                    if f_q and f_q not in ' '.join(clean_row).lower():
                        continue
                    if f_from and item['time'][:10] < f_from:
                        continue
                    if f_to and item['time'][:10] > f_to:
                        continue
                    rows.append(item)
        except (csv.Error, OSError):
            log.warning('部分执行记录文件损坏或当前被占用，已跳过：%s', path.name)
    ordered = sorted(rows, key=lambda row: row['time'], reverse=True)
    return (ordered, sorted(accounts)) if collect_accounts else ordered


def _parse_int_arg(name, default, lo, hi):
    raw = request.args.get(name)
    if raw is None or raw == '':
        return default
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError(f'参数 {name} 必须是整数') from error
    return max(lo, min(hi, value))


@app.get('/api/history')
def api_history():
    page = _parse_int_arg('page', 1, 1, 100000)
    limit = _parse_int_arg('limit', 100, 1, 1000)
    rows, accounts = _history_rows(collect_accounts=True)
    total = len(rows)
    max_page = max(1, (total + limit - 1) // limit)
    if page > max_page:
        page = max_page
    counts = Counter(row['status'] for row in rows)
    return jsonify(ok=True, rows=rows[(page-1)*limit:page*limit], total=total, counts=counts, accounts=accounts, page=page, limit=limit)


@app.get('/api/history/download')
def api_history_download():
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(['时间', '账号', '群聊', '状态', '详情'])
    for row in _history_rows():
        writer.writerow([
            ("'" + value) if (value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r'))) else value
            for value in row.values()
        ])
    return Response('\ufeff' + stream.getvalue(), mimetype='text/csv', headers={'Content-Disposition': 'attachment; filename=checkin-history.csv'})


@app.get('/api/stats')
def api_stats():
    days = _parse_int_arg('days', 30, 1, 365)
    cfg = read_cfg()
    now_dt = local_now(cfg)
    today_str = f'{now_dt:%Y-%m-%d}'
    since = f'{now_dt - timedelta(days=days-1):%Y-%m-%d}'
    keys = ('成功', '未确认', '失败')
    total, by_day, by_account = dict.fromkeys(keys, 0), {}, {}
    for row in _history_rows(date_from=since, date_to=today_str):
        if not since <= row['time'][:10] <= today_str:
            continue
        day, account, status = row['time'][:10], row['account'], row['status']
        if status not in keys:
            status = '失败'
        by_day.setdefault(day, dict.fromkeys(keys, 0))[status] += 1
        by_account.setdefault(account, dict.fromkeys(keys, 0))[status] += 1
        total[status] += 1
    cfg_names = [a.get('name') for a in cfg.get('accounts', []) if isinstance(a, dict) and isinstance(a.get('name'), str)]
    ordered_accounts = [
        *(name for name in dict.fromkeys(cfg_names) if name in by_account),
        *sorted(name for name in by_account if name not in set(cfg_names)),
    ]
    return jsonify(ok=True, days=days, total=total, per_day=[{'date': key, **value} for key, value in sorted(by_day.items())], per_acc=[{'account': key, **by_account[key]} for key in ordered_accounts], basis='执行记录（含手动重签）')


_LOG_HEAD = re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}')


def _collect_log_records(stream_lines, records, level='', query=''):
    record = []

    def flush():
        if not record:
            return
        head = record[0]
        if (not level or f'[{level}]' in head) and (not query or query in ''.join(record).lower()):
            records.append(record[:100])

    for line in stream_lines:
        if _LOG_HEAD.match(line):
            flush()
            record = [line]
        elif record:
            if len(record) < 100:
                record.append(line)
        else:
            record = [line]
    flush()


def _read_log_tail(path, records, max_bytes=262144, level='', query=''):
    with path.open('rb') as stream:
        size = stream.seek(0, os.SEEK_END)
        offset = max(0, size - max_bytes)
        stream.seek(offset)
        chunk = stream.read().decode('utf-8', errors='replace')
    split_lines = chunk.splitlines(keepends=True)
    if offset > 0 and split_lines:
        split_lines = split_lines[1:]
        first_head = next((i for i, line in enumerate(split_lines) if _LOG_HEAD.match(line)), None)
        split_lines = split_lines[first_head:] if first_head is not None else []
    _collect_log_records(split_lines, records, level=level, query=query)


@app.get('/api/logs')
def api_logs():
    level, query = request.args.get('level', ''), request.args.get('q', '').lower()
    if level not in ('', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'):
        raise ValueError('日志级别无效')
    records = deque(maxlen=500)
    max_scan_bytes = 4 * 1024 * 1024
    try:
        if LOG_PATH.exists():
            rotated = LOG_PATH.with_name(LOG_PATH.name + '.1')
            if not level and not query:
                if LOG_PATH.stat().st_size > 262144:
                    _read_log_tail(LOG_PATH, records)
                else:
                    if rotated.exists():
                        try:
                            _read_log_tail(rotated, records)
                        except FileNotFoundError:
                            pass
                    _read_log_tail(LOG_PATH, records, max_bytes=max_scan_bytes)
            else:
                if rotated.exists():
                    try:
                        _read_log_tail(rotated, records, max_bytes=max_scan_bytes, level=level, query=query)
                    except FileNotFoundError:
                        pass
                _read_log_tail(LOG_PATH, records, max_bytes=max_scan_bytes, level=level, query=query)
    except FileNotFoundError:
        pass
    return jsonify(ok=True, text=''.join(line for rec in records for line in rec))


@app.get('/api/logs/download')
def api_logs_download():
    return Response(LOG_PATH.read_bytes() if LOG_PATH.exists() else b'', mimetype='text/plain', headers={'Content-Disposition': 'attachment; filename=checkin.log'})


@app.get('/api/messager')
def api_messager_get():
    cfg = read_cfg()
    normalize_config(cfg)
    raw_inc = str(request.args.get('include_local_corpus', '1')).strip().lower()
    include_local_corpus = raw_inc not in ('0', 'false', 'no')
    if not include_local_corpus:
        return jsonify(ok=True, **MESSAGER.get_payload(cfg, include_local_corpus=False))
    return jsonify(ok=True, **MESSAGER.get_payload(cfg))


@app.post('/api/messager/tasks')
def api_messager_save_tasks():
    data = body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍后再保存发言方案')
        cfg = read_cfg()
        normalize_config(cfg)
        return jsonify(ok=True, **MESSAGER.save_tasks(data.get('tasks'), cfg))


@app.post('/api/messager/presets/rename')
def api_messager_rename_preset():
    data = body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍后再重命名方案')
        cfg = read_cfg()
        normalize_config(cfg)
        return jsonify(ok=True, **MESSAGER.rename_preset(data.get('id'), data.get('name'), cfg))


@app.post('/api/messager/reserve')
def api_messager_reserve():
    data = body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍后再修改预约配置')
        cfg = read_cfg()
        error = validate_config(cfg)
        if error:
            raise ValueError(error)
        normalize_config(cfg)
        mode = 'manual' if data.get('action') == 'cancel' else data.get('schedule_mode', 'once')
        res = MESSAGER.reserve_preset(
            data.get('preset_id'),
            cfg,
            start_time=data.get('start_time'),
            end_time=data.get('end_time'),
            stop_time=data.get('stop_time'),
            schedule_mode=mode,
            weekdays=data.get('weekdays'),
            random_start=data.get('random_start'),
            window_count=data.get('count'),
            window_id=data.get('window_id'),
            name=data.get('name'),
            show_browser=data.get('show_browser'),
        )
        return jsonify(ok=True, **res)


def _scan_conflict_message(scan_acc, job=None, *, suffix='后再启动发言'):
    mode = str((job or {}).get('mode') or '').strip()
    action_label = {
        'messager_probe': '预检目标群',
        'detect_uid': '识别账号 UID',
        'qr_login': '进行扫码登录',
        'login': '进行扫码登录',
    }.get(mode, '读取会话列表')
    return f'账号「{scan_acc}」正在{action_label}，请等待完成{suffix}'


def _messager_slot_account_for_run_id(cfg, run_id):
    rid = str(run_id or '').strip()
    if not rid:
        return ''
    try:
        summary = MESSAGER.summary(cfg)
    except Exception:
        return ''
    if not isinstance(summary, dict):
        return ''
    for item in summary.get('runs') or []:
        if isinstance(item, dict) and str(item.get('run_id') or '') == rid:
            return str(item.get('account') or '').strip()
    if str(summary.get('run_id') or '') == rid:
        return str(summary.get('account') or '').strip()
    return ''


@app.post('/api/messager/start')
def api_messager_start():
    data = body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and not BOT['scanning']:
            raise RuntimeError('当前正在执行签到或体检任务，请等待完成后再启动群聊发言')
        cfg = read_cfg()
        error = validate_config(cfg)
        if error:
            raise ValueError(error)
        normalize_config(cfg)
        active_job = BOT.get('job') or {}
        scan_acc = str(active_job.get('scan_account') or '') if BOT['scanning'] else ''
        if BOT['scanning'] and not scan_acc:
            raise RuntimeError(_scan_conflict_message('当前账号', active_job, suffix='后再启动发言'))
        if data.get('preset_id'):
            if scan_acc:
                pid_str = str(data.get('preset_id') or '').strip()
                t_match = next((t for t in messager.load_tasks(cfg, base_dir=BASE_DIR) if isinstance(t, dict) and str(t.get('id') or '') == pid_str), None)
                if t_match and t_match.get('account') == scan_acc:
                    raise RuntimeError(_scan_conflict_message(scan_acc, active_job, suffix='后再启动发言'))
            show_browser = data.get('show_browser')
            if show_browser is not None and not isinstance(show_browser, bool):
                raise ValueError('show_browser 必须是布尔值')
            ignore_windows = data.get('ignore_windows', False)
            if not isinstance(ignore_windows, bool):
                raise ValueError('ignore_windows 必须是布尔值')
            run_id = MESSAGER.start_preset(
                data.get('preset_id'),
                cfg,
                BOT['loop'],
                visible_ok=visible_browser_available(),
                show_browser=show_browser,
                ignore_windows=ignore_windows,
            )
        else:
            if scan_acc and str(data.get('account') or '').strip() == scan_acc:
                raise RuntimeError(_scan_conflict_message(scan_acc, active_job, suffix='后再启动发言'))
            ignore_windows = data.get('ignore_windows', False)
            if not isinstance(ignore_windows, bool):
                raise ValueError('ignore_windows 必须是布尔值')
            run_id = MESSAGER.start(
                data,
                cfg,
                BOT['loop'],
                visible_ok=visible_browser_available(),
                ignore_windows=ignore_windows,
            )
    return jsonify(ok=True, run_id=run_id), 202


def _parse_messager_scope(data):
    account = data.get('account')
    run_id = data.get('run_id')
    if account is not None and not isinstance(account, str):
        raise ValueError('account 必须是字符串')
    if run_id is not None and not isinstance(run_id, str):
        raise ValueError('run_id 必须是字符串')
    acc_val = None if (not account or account == '__all__') else account.strip() or None
    rid_val = run_id.strip() or None if isinstance(run_id, str) else None
    return acc_val, rid_val


@app.post('/api/messager/continue')
def api_messager_continue():
    data = body()
    account, run_id = _parse_messager_scope(data)
    show_browser = data.get('show_browser')
    if show_browser is not None and not isinstance(show_browser, bool):
        raise ValueError('show_browser 必须是布尔值')
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and not BOT['scanning']:
            raise RuntimeError('当前正在执行签到或体检任务，请等待完成后再继续群聊发言')
        cfg = read_cfg()
        error = validate_config(cfg)
        if error:
            raise ValueError(error)
        normalize_config(cfg)
        active_job = BOT.get('job') or {}
        scan_acc = str(active_job.get('scan_account') or '') if BOT['scanning'] else ''
        if scan_acc:
            target_acc = account or _messager_slot_account_for_run_id(cfg, run_id)
            if not target_acc or target_acc == scan_acc:
                raise RuntimeError(_scan_conflict_message(scan_acc, active_job, suffix='后再继续发言'))
        run_id_res = MESSAGER.continue_unfinished(
            cfg,
            BOT['loop'],
            visible_ok=visible_browser_available(),
            show_browser=show_browser,
            account=account,
            run_id=run_id,
        )
    return jsonify(ok=True, run_id=run_id_res), 202


@app.post('/api/messager/run_checkin_linked')
def api_messager_run_checkin_linked():
    data = body()
    account = data.get('account')
    if account is not None and not isinstance(account, str):
        raise ValueError('account 必须是账号名字符串')
    show_browser = data.get('show_browser')
    if show_browser is not None and not isinstance(show_browser, bool):
        raise ValueError('show_browser 必须是布尔值')
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and not BOT['scanning']:
            raise RuntimeError('当前正在执行签到或体检任务，请等待完成后再启动群聊发言')
        active_job = BOT.get('job') or {}
        scan_acc = str(active_job.get('scan_account') or '') if BOT['scanning'] else ''
        if scan_acc and (not account or account == scan_acc):
            raise RuntimeError(_scan_conflict_message(scan_acc, active_job, suffix='后再启动发言'))
        cfg = read_cfg()
        error = validate_config(cfg)
        if error:
            raise ValueError(error)
        normalize_config(cfg)
        if account and account not in {a['name'] for a in cfg.get('accounts', [])}:
            raise ValueError('找不到指定账号')
        accounts_scope = [account] if account else None
        res = MESSAGER.enqueue_checkin_tasks(
            cfg,
            BOT['loop'],
            accounts=accounts_scope,
            visible_ok=visible_browser_available(),
            show_browser=show_browser,
            triggered_by_checkin=False,
            scheduled_run=False,
        )
        if not res.get('queued'):
            if res.get('deferred'):
                raise ValueError(f"关联发言方案已配置预约时间（共 {res['deferred']} 个），将在预约时间自动执行；如需破例立即运行请在对应方案行点击「立即发言」")
            if res.get('auth_skipped'):
                reasons = res.get('auth_skipped_reasons') or []
                msg = reasons[0] if len(reasons) == 1 else f"当前范围内 {res['auth_skipped']} 个签到关联发言方案均未通过账号授权：{reasons[0] if reasons else '请先导入授权码'}"
                raise MessagerAuthError(msg, code='unauthorized', account=account or '')
            raise ValueError('当前范围内没有待执行的签到关联发言任务（或今日配额已完成）')
    return jsonify(ok=True, **res), 202


@app.post('/api/messager/stop')
def api_messager_stop():
    data = body()
    account, run_id = _parse_messager_scope(data)
    return jsonify(**MESSAGER.stop(account=account, run_id=run_id))


@app.post('/api/messager/pause')
def api_messager_pause():
    data = body()
    account, run_id = _parse_messager_scope(data)
    return jsonify(**MESSAGER.pause(account=account, run_id=run_id))


@app.post('/api/messager/resume')
def api_messager_resume():
    data = body()
    account, run_id = _parse_messager_scope(data)
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and not BOT['scanning']:
            raise RuntimeError(_busy_msg())
        cfg = read_cfg()
        normalize_config(cfg)
        active_job = BOT.get('job') or {}
        scan_acc = str(active_job.get('scan_account') or '') if BOT['scanning'] else ''
        if scan_acc:
            eff_acc = account or (_messager_slot_account_for_run_id(cfg, run_id) if run_id else '')
            if not eff_acc or eff_acc == '__all__' or eff_acc == scan_acc:
                raise RuntimeError(_scan_conflict_message(scan_acc, active_job, suffix='后再恢复发言'))
        return jsonify(**MESSAGER.resume(cfg=cfg, account=account, run_id=run_id))


@app.post('/api/messager/adjust')
def api_messager_adjust():
    data = body()
    account, run_id = _parse_messager_scope(data)
    resume_after = data.get('resume', False)
    if not isinstance(resume_after, bool):
        raise ValueError('resume 必须是布尔值')
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        cfg = read_cfg()
        normalize_config(cfg)
        if resume_after:
            if BOT['busy'] and not BOT['scanning']:
                raise RuntimeError(_busy_msg())
            active_job = BOT.get('job') or {}
            scan_acc = str(active_job.get('scan_account') or '') if BOT['scanning'] else ''
            if scan_acc:
                eff_acc = account or (_messager_slot_account_for_run_id(cfg, run_id) if run_id else '')
                if not eff_acc or eff_acc == '__all__' or eff_acc == scan_acc:
                    raise RuntimeError(_scan_conflict_message(scan_acc, active_job, suffix='后再应用调整并恢复发言'))
        return jsonify(**MESSAGER.adjust_paused(
            data,
            cfg=cfg,
            account=account,
            run_id=run_id,
            visible_ok=visible_browser_available(),
            resume_after=resume_after,
        ))


@app.post('/api/messager/dismiss')
def api_messager_dismiss():
    data = body()
    account, run_id = _parse_messager_scope(data)
    return jsonify(**MESSAGER.dismiss_runs(account=account, run_id=run_id))


@app.get('/api/messager/corpus_files')
def api_messager_corpus_files():
    return jsonify(ok=True, corpus_files=messager.list_corpus_files(MESSAGER._base_dir))


@app.post('/api/messager/corpus_files/upload')
def api_messager_corpus_upload():
    files = request.files.getlist('files') or request.files.getlist('file')
    if not files:
        single = request.files.get('file')
        files = [single] if single else []
    files = [f for f in files if f and (getattr(f, 'filename', '') or '').strip()]
    if not files:
        raise ValueError('请至少选择一个 .txt 语料文件')
    uploaded = []
    skipped_too_long = 0
    errors = []
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍后再上传语料')
        for f in files:
            fname = str(getattr(f, 'filename', '') or 'corpus.txt')
            raw_bytes = f.read(messager.MAX_CORPUS_FILE_BYTES + 1)
            if len(raw_bytes) > messager.MAX_CORPUS_FILE_BYTES:
                limit_mb = messager.MAX_CORPUS_FILE_BYTES // (1024 * 1024)
                errors.append(f'{Path(fname).name}：文件超过 {limit_mb} MiB 上限')
                continue
            try:
                res = messager.save_corpus_txt_file(fname, raw_bytes, base_dir=MESSAGER._base_dir)
                uploaded.append(res['entry'])
                skipped_too_long += int(res.get('skipped_too_long') or 0)
            except ValueError as err:
                errors.append(f'{Path(fname).name}：{err}')
        if not uploaded:
            raise ValueError('；'.join(errors) if errors else '语料 TXT 上传失败')
        cfg = read_cfg()
        normalize_config(cfg)
    return jsonify(
        ok=True,
        uploaded=uploaded,
        skipped_too_long=skipped_too_long,
        warnings=errors,
        corpus_files=messager.list_corpus_files(MESSAGER._base_dir),
    )


@app.post('/api/messager/corpus_files/rename')
def api_messager_corpus_rename():
    data = body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍后再重命名语料')
        cfg = read_cfg()
        normalize_config(cfg)
        return jsonify(ok=True, **MESSAGER.rename_corpus_file(data.get('id'), data.get('name'), cfg=cfg))


@app.post('/api/messager/corpus_files/delete')
def api_messager_corpus_delete():
    data = body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍后再删除语料')
        cfg = read_cfg()
        normalize_config(cfg)
        return jsonify(ok=True, **MESSAGER.delete_corpus_file(data.get('id'), cfg=cfg))


@app.get('/api/messager/corpus_files/<file_id>/preview')
def api_messager_corpus_preview(file_id):
    fid = str(file_id or '').strip()
    entries = messager.list_corpus_files(MESSAGER._base_dir)
    entry = next((it for it in entries if it.get('id') == fid), None)
    if entry is None:
        raise ValueError('找不到指定的本地语料 TXT 文件')
    lines = messager.read_corpus_txt_lines(fid, base_dir=MESSAGER._base_dir, limit=50)
    return jsonify(ok=True, entry=entry, lines=lines)


_UPDATE_RESTART_CALLBACK = None


@app.post('/api/update/check')
def api_update_check():
    body()
    cfg = read_cfg()
    res = updater.check_for_updates(cfg, base_dir=BASE_DIR, refresh_writable=True, force_refresh=True)
    res['can_self_restart'] = bool(_UPDATE_RESTART_CALLBACK)
    return jsonify(**res)


@app.post('/api/update/apply')
def api_update_apply():
    data = body()
    raw_async = data.get('async', False)
    raw_auto_restart = data.get('auto_restart', True)
    if not isinstance(raw_async, bool):
        raise ValueError('async 参数必须是布尔值')
    if not isinstance(raw_auto_restart, bool):
        raise ValueError('auto_restart 参数必须是布尔值')
    run_async = raw_async
    auto_restart = raw_auto_restart
    with _lock:
        _assert_not_restarting()
        if updater.is_updater_locked(BASE_DIR):
            raise RuntimeError('正在下载或安装版本更新，请等待完成后再启动新任务')
        _refresh_login()
        if BOT['busy'] or BOT['scanning'] or MESSAGER.active:
            raise RuntimeError('当前有正在执行的签到或群聊发言任务，请等待完成后再更新')
        cfg = read_cfg()
    if run_async:
        def _after_async(res):
            cb = _UPDATE_RESTART_CALLBACK
            if res.get('updated') and res.get('restart_required') and auto_restart and callable(cb):
                ver = res.get('applied_version', '')
                with _lock:
                    _refresh_login()
                    still_busy = bool(BOT['busy'] or BOT['scanning'] or MESSAGER.active)
                if still_busy:
                    log.info('[自动更新] 新版本 v%s 已就绪，当前有任务正在执行，已推迟自动重启', ver)
                    updater._set_progress(
                        'restart_deferred',
                        f'v{ver} 安装完成，当前有任务运行已暂停自动重启，请在空闲时点击「立即重启启用」',
                        in_progress=False,
                        percent=100,
                        cancellable=False,
                        target_version=ver,
                    )
                    return
                msg_txt = (
                    f'正在退出服务并由独立更新器无锁替换 v{ver}，随后自动重启…'
                    if res.get('deferred_swap')
                    else f'v{ver} 安装完成，正在平滑重启服务…'
                )
                if not _schedule_graceful_restart(cb, res, 1.2, ver, from_update=True, progress_msg=msg_txt):
                    updater._set_progress(
                        'restart_deferred',
                        f'已有其他重启流程正在进行，请在服务恢复后核对 v{ver} 是否已启用',
                        in_progress=False,
                        percent=100,
                        cancellable=False,
                        target_version=ver,
                    )
            elif res.get('updated') and res.get('restart_required'):
                ver = res.get('applied_version', '')
                updater._set_progress(
                    'completed',
                    f'v{ver} 已准备就绪，请手动重启服务生效',
                    in_progress=False,
                    percent=100,
                    cancellable=False,
                    target_version=ver,
                )

        started = updater.start_async_update(cfg, base_dir=BASE_DIR, on_complete=_after_async)
        return jsonify(**started), 202
    res = updater.apply_update(cfg, base_dir=BASE_DIR)
    cb = _UPDATE_RESTART_CALLBACK
    did_restart = False
    if res.get('updated') and res.get('restart_required') and auto_restart and callable(cb):
        with _lock:
            _refresh_login()
            still_busy = bool(BOT['busy'] or BOT['scanning'] or MESSAGER.active)
        if not still_busy:
            ver = res.get('applied_version', '')
            if updater.is_systemd_managed() or auto_restart or res.get('deferred_swap'):
                msg_txt = (
                    f'正在退出服务并由独立更新器无锁替换 v{ver}，随后自动重启…'
                    if res.get('deferred_swap')
                    else f'v{ver} 安装完成，正在平滑重启服务…'
                )
                did_restart = bool(_schedule_graceful_restart(cb, res, 1.5, ver, from_update=True, progress_msg=msg_txt))
    if not did_restart and res.get('updated') and res.get('restart_required') and res.get('deferred_swap'):
        ver = res.get('applied_version', '')
        updater._set_progress(
            'completed',
            f'v{ver} 已准备就绪，请手动重启服务生效',
            in_progress=False,
            percent=100,
            cancellable=False,
            target_version=ver,
        )
    return jsonify(**res)


@app.post('/api/update/cancel')
def api_update_cancel():
    body()
    res = updater.cancel_async_update()
    return jsonify(**res)


@app.post('/api/update/restart')
def api_update_restart():
    body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] or BOT['scanning'] or MESSAGER.active:
            raise RuntimeError('当前有正在执行的签到或群聊发言任务，请等待完成后再重启服务')
    cb = _UPDATE_RESTART_CALLBACK
    if not callable(cb):
        raise RuntimeError('当前嵌入运行环境不支持远程自重启，请在服务器终端手动重启进程')
    raw_status_path = updater.update_status_path(BASE_DIR)
    if raw_status_path.is_file():
        try:
            raw_snap = json.loads(raw_status_path.read_text(encoding='utf-8-sig'))
            if isinstance(raw_snap, dict):
                raw_plan = str(raw_snap.get('swap_plan_path') or '').strip()
                if raw_plan and not Path(raw_plan).is_file():
                    raise RuntimeError('更新暂存替换计划已缺失或过期，请先重新点击「立即更新」下载安装包')
        except (OSError, ValueError):
            pass
    snap = updater.read_update_status(base_dir=BASE_DIR)
    swap_plan = str(snap.get('swap_plan_path') or '').strip()
    if swap_plan and not Path(swap_plan).is_file():
        raise RuntimeError('更新暂存替换计划已缺失或过期，请先重新点击「立即更新」下载安装包')
    target_ver = snap.get('applied_version') or snap.get('current_version') or _app_version()
    deferred = bool(snap.get('deferred_swap'))
    payload = {'applied_version': target_ver, 'swap_plan_path': swap_plan}
    scheduled = _schedule_graceful_restart(
        cb,
        payload,
        0.8,
        target_ver,
        from_update=True,
        progress_msg=f'正在平滑重启控制台服务（v{target_ver}）…',
    )
    if not scheduled:
        return jsonify(ok=False, restarting=False, deferred_swap=deferred, target_version=target_ver, error='已有重启流程正在进行，请稍候刷新页面'), 409
    return jsonify(ok=True, restarting=True, deferred_swap=deferred, target_version=target_ver), 202


@app.get('/api/cloud/export')
def api_cloud_export():
    include_messager = request.args.get('include_messager', '1').strip().lower() not in ('0', 'false', 'no')
    include_history = request.args.get('include_history', '1').strip().lower() not in ('0', 'false', 'no')
    with _lock:
        _refresh_login()
        if BOT['busy'] or BOT['scanning'] or MESSAGER.active:
            raise RuntimeError('当前有正在执行的签到或群聊发言任务，请等待完成后再导出迁移数据包')
        job_id = _reserve('cloud_export', scanning=False, show_browser=False)
        BOT['job']['status'] = 'running'
    tmp_dir = None
    failed = None
    cancelled = False
    try:
        tmp_dir = Path(tempfile.mkdtemp(prefix='tg_cloud_exp_'))
        bundle_path = tmp_dir / 'cloud-migration-bundle.zip'
        with FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock'):
            with _lock:
                if BOT.get('cancel_requested'):
                    cancelled = True
            if cancelled:
                return jsonify(ok=False, error='导出任务已取消'), 409
            asyncio.run(
                migration.export_cloud_bundle_async(
                    bundle_path,
                    base_dir=BASE_DIR,
                    include_messager=include_messager,
                    include_history=include_history,
                )
            )
            with _lock:
                if BOT.get('cancel_requested'):
                    cancelled = True
            if cancelled:
                return jsonify(ok=False, error='导出任务已取消'), 409
            payload_bytes = bundle_path.read_bytes()
    except BaseException as err:
        failed = err
        raise
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        _release(job_id, 'cancelled' if cancelled else ('failed' if failed else 'completed'), '' if cancelled else (str(failed) if failed else ''))
    ver_tag = _app_version() or 'latest'
    return Response(
        payload_bytes,
        mimetype='application/zip',
        headers={'Content-Disposition': f'attachment; filename=telegram-checkin-cloud-bundle-{ver_tag}.zip'},
    )


@app.post('/api/cloud/import')
def api_cloud_import():
    uploaded = request.files.get('file') if request.files else None
    raw_bytes = uploaded.read() if uploaded is not None else request.get_data()
    if not raw_bytes:
        raise ValueError('请提供非空的云端迁移数据包 (.zip)')
    tmp_dir = Path(tempfile.mkdtemp(prefix='tg_cloud_imp_'))
    bundle_path = tmp_dir / 'cloud-migration-bundle.zip'
    try:
        bundle_path.write_bytes(raw_bytes)
        with _lock, FileLock(BASE_DIR / 'data' / 'locks' / 'round.lock'):
            _assert_not_restarting()
            _assert_not_updating()
            _refresh_login()
            if BOT['busy'] or BOT['scanning'] or MESSAGER.active:
                raise RuntimeError('当前有正在执行的签到或群聊发言任务，请等待完成后再导入迁移数据包')
            BOT['busy'] = True
            try:
                if MESSAGER.active:
                    raise RuntimeError('当前有正在执行的签到或群聊发言任务，请等待完成后再导入迁移数据包')
                try:
                    old_cfg = read_cfg()
                except ValueError:
                    old_cfg = {}
                old_token = str(old_cfg.get('gui_token') or _RUNTIME_LISTEN.get('token') or '').strip()
                listen_host = _RUNTIME_LISTEN.get('host')
                env_token = os.environ.get('CHECKIN_GUI_TOKEN', '').strip()
                from zipfile import BadZipFile
                try:
                    res = migration.import_cloud_bundle(bundle_path, base_dir=BASE_DIR, cloud_adapt=True)
                except BadZipFile:
                    raise ValueError('上传的文件不是有效的 .zip 压缩包') from None
                _invalidate_cfg_cache()
                _invalidate_state_cache()
                if not env_token and old_token:
                    try:
                        new_cfg = read_cfg()
                        if not str(new_cfg.get('gui_token') or '').strip():
                            new_cfg['gui_token'] = old_token
                            with FileLock(BASE_DIR / 'data' / 'locks' / 'config.lock').acquire(timeout=5.0):
                                save_config(new_cfg)
                            _invalidate_cfg_cache()
                            res.setdefault('adaptations', []).append('已保留当前控制台访问令牌以确保远程连接不中断')
                    except ValueError:
                        pass
                if not MESSAGER.reload_from_disk():
                    raise RuntimeError('导入数据包已写入磁盘，但群聊发言服务正忙未能重载新状态，请停止发言后重启控制台')
                MESSAGER.auth_service.invalidate_all_caches()
                scheduler._invalidate_runtime_cache()
                notifications._invalidate_status_cache()
            finally:
                BOT['busy'] = False
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return jsonify(**res)


@app.post('/api/cloud/diagnose')
def api_cloud_diagnose():
    body()
    with _lock:
        _refresh_login()
        if BOT['busy'] or BOT['scanning'] or MESSAGER.active:
            raise RuntimeError('当前有正在执行的任务，请等待结束后再运行环境与网络自检')
        try:
            cfg = read_cfg()
        except ValueError:
            cfg = {}
        job_id = _reserve('cloud_diagnose', scanning=False, show_browser=False)
        BOT['job']['status'] = 'running'
    from core.diagnostics import diagnose
    failed = None
    cancelled = False
    try:
        with _lock:
            if BOT.get('cancel_requested'):
                cancelled = True
        if cancelled:
            return jsonify(ok=False, error='自检任务已取消'), 409
        report = asyncio.run(diagnose(browser=True, network=True, cfg=cfg))
        with _lock:
            if BOT.get('cancel_requested'):
                cancelled = True
        if cancelled:
            return jsonify(ok=False, error='自检任务已取消'), 409
    except BaseException as err:
        failed = err
        raise
    finally:
        _release(job_id, 'cancelled' if cancelled else ('failed' if failed else 'completed'), '' if cancelled else (str(failed) if failed else ''))
    return jsonify(**report)


@app.post('/api/network/check')
def api_network_check():
    data = body()
    with _lock:
        _refresh_login()
        try:
            cfg = copy.deepcopy(read_cfg())
        except ValueError:
            cfg = {}
    if isinstance(data, dict):
        if 'web_proxy' in data and data.get('web_proxy') is not None:
            if not isinstance(data.get('web_proxy'), str):
                raise ValueError('web_proxy 必须是字符串')
            cfg['web_proxy'] = data.get('web_proxy').strip()
        if 'web_proxy_host' in data and data.get('web_proxy_host') is not None:
            if not isinstance(data.get('web_proxy_host'), str):
                raise ValueError('web_proxy_host 必须是字符串')
            cfg['web_proxy_host'] = data.get('web_proxy_host').strip()
    acc_name = str(data.get('account') or '').strip() if isinstance(data, dict) else ''
    account = next((a for a in (cfg.get('accounts') or []) if a.get('name') == acc_name), None) if acc_name else None
    include_github = bool(data.get('include_github', True)) if isinstance(data, dict) else True
    res = check_network_readiness(cfg, account=account, include_github=include_github)
    return jsonify(**res)


@app.post('/api/messager/probe')
def api_messager_probe():
    data = body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] or BOT['scanning']:
            raise RuntimeError('当前正在执行签到、体检或扫描任务，请等待完成后再检查目标群')
        cfg = read_cfg()
        error = validate_config(cfg)
        if error:
            raise ValueError(error)
        normalize_config(cfg)
        job_id = _reserve('messager_probe', scanning=True, show_browser=False, scan_account=str(data.get('account') or '').strip())

    probe_entered = threading.Event()

    async def _probe_target():
        probe_entered.set()
        failed = None
        try:
            with _lock:
                BOT['task'] = asyncio.current_task()
                if BOT['cancel_requested']:
                    raise asyncio.CancelledError()
                if BOT.get('job') and BOT['job'].get('id') == job_id:
                    BOT['job']['status'] = 'running'
            return await MESSAGER.probe_target(data, cfg, caller_reserved=True)
        except BaseException as err:
            failed = err
            raise
        finally:
            cancelled = isinstance(failed, asyncio.CancelledError)
            _release(job_id, 'cancelled' if cancelled else ('failed' if failed else 'completed'), '' if cancelled else str(failed or ''))

    try:
        res = call(_probe_target(), timeout=90)
        return jsonify(**res)
    except _LoopNotReadyError:
        _release(job_id, 'failed', '后台尚未就绪')
        raise
    except (asyncio.CancelledError, concurrent.futures.CancelledError):
        _release(job_id, 'cancelled')
        raise RuntimeError('已取消目标检查') from None
    except TimeoutError:
        if not probe_entered.is_set():
            _release(job_id, 'failed', '检查目标超时')
        raise
    except BaseException as err:
        if not probe_entered.is_set():
            _release(job_id, 'failed', str(err) or '检查目标失败')
        raise


@app.post('/api/messager/cleanup')
def api_messager_cleanup():
    body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] or BOT['scanning']:
            raise RuntimeError('当前正在执行签到、体检或扫描任务，请等待完成后再清理待删消息')
        cfg = read_cfg()
        error = validate_config(cfg)
        if error:
            raise ValueError(error)
        normalize_config(cfg)
        run_id = MESSAGER.cleanup_pending_deletes(cfg, BOT['loop'], visible_ok=visible_browser_available())
    return jsonify(ok=True, run_id=run_id), 202


@app.post('/api/messager/clear_deletes')
def api_messager_clear_deletes():
    body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍后再清理待删记录')
        cfg = read_cfg()
        normalize_config(cfg)
        return jsonify(ok=True, **MESSAGER.clear_pending_deletes(cfg))


@app.get('/api/messager/auth')
def api_messager_auth_get():
    cfg = read_cfg()
    normalize_config(cfg)
    return jsonify(ok=True, auth=MESSAGER.auth_service.get_status_summary(cfg))


@app.post('/api/messager/auth/import')
def api_messager_auth_import():
    data = body()
    tokens = data.get('tokens')
    if tokens is None and isinstance(data.get('token'), str):
        tokens = data.get('token')
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍后再导入授权码')
        res = MESSAGER.auth_service.import_tokens(tokens)
        if res.get('imported_count', 0) == 0 and not res.get('skipped_duplicates') and res.get('rejected'):
            first_reason = res['rejected'][0].get('reason') or '授权码无效'
            return jsonify(ok=False, error=f'未导入任何授权码：{first_reason}', **res), 400
        cfg = read_cfg()
        normalize_config(cfg)
        MESSAGER.auth_service.auto_detect_missing_uids(cfg)
    return jsonify(ok=True, **res, auth=MESSAGER.auth_service.get_status_summary(cfg))


@app.post('/api/messager/auth/remove')
def api_messager_auth_remove():
    data = body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍后再移除授权码')
        res = MESSAGER.auth_service.remove_token(data.get('jti'))
        cfg = read_cfg()
        normalize_config(cfg)
        MESSAGER.auth_service.auto_detect_missing_uids(cfg)
    return jsonify(ok=True, **res, auth=MESSAGER.auth_service.get_status_summary(cfg))


@app.post('/api/messager/auth/sync')
def api_messager_auth_sync():
    body()
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍后再同步吊销状态')
        cfg = read_cfg()
        normalize_config(cfg)
    sync_res = MESSAGER.auth_service.sync_revocation(cfg, force=True)
    return jsonify(ok=True, sync=sync_res, auth=MESSAGER.auth_service.get_status_summary(cfg))


@app.post('/api/messager/auth/detect_uid')
def api_messager_auth_detect_uid():
    data = body()
    account = data.get('account')
    if not isinstance(account, str) or not account.strip():
        raise ValueError('请指定要识别 UID 的账号名称')
    acc_name = account.strip()
    from web_engine import PROFILES_DIR
    with _lock:
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT['busy'] or BOT['scanning']:
            raise RuntimeError('当前正在执行签到、体检或扫描任务，请等待完成后再识别 UID')
        cfg = read_cfg()
        error = validate_config(cfg)
        if error:
            raise ValueError(error)
        normalize_config(cfg)
        if acc_name not in {a.get('name') for a in cfg.get('accounts', []) if isinstance(a, dict)}:
            raise ValueError(f'找不到账号「{acc_name}」')
        if MESSAGER.uses_account(acc_name):
            raise RuntimeError(f'账号「{acc_name}」正在执行群聊发言任务，请稍候再识别 UID')
        sname = safe_name(acc_name)
        profiles_root = PROFILES_DIR.resolve()
        profile_dir = (profiles_root / sname).resolve()
        if profile_dir.parent != profiles_root:
            raise ValueError('会话目录路径无效')
        off_uid, off_src = MESSAGER.auth_service.detect_account_uid_offline(acc_name, profiles_dir=profiles_root)
        if off_uid:
            cache_src = off_src if str(off_src).startswith('offline:') else f'offline:{off_src}'
            write_account_uid_cache(
                acc_name,
                off_uid,
                source=cache_src,
                base_dir=PROFILES_DIR.parent.parent,
                profiles_dir=profiles_root,
            )
            MESSAGER.auth_service.invalidate_uid_cache(acc_name)
            return jsonify(ok=True, uid=off_uid, source=off_src, auth=MESSAGER.auth_service.get_status_summary(cfg))
        if not profile_dir.is_dir():
            raise ValueError(f'账号「{acc_name}」尚未扫码登录或无本地会话，请先登录账号')
        job_id = _reserve('detect_uid', scanning=True, show_browser=False, scan_account=acc_name)

    detect_entered = threading.Event()

    async def _extract():
        detect_entered.set()
        failed = None
        try:
            with _lock:
                BOT['task'] = asyncio.current_task()
                if BOT['cancel_requested']:
                    raise asyncio.CancelledError()
                if BOT.get('job') and BOT['job'].get('id') == job_id:
                    BOT['job']['status'] = 'running'
            return await migration.extract_profile_local_storage(
                profile_dir,
                lock_base_dir=PROFILES_DIR.parent.parent,
                channel=cfg.get('web_browser_channel'),
            )
        except BaseException as err:
            failed = err
            raise
        finally:
            cancelled = isinstance(failed, asyncio.CancelledError)
            _release(job_id, 'cancelled' if cancelled else ('failed' if failed else 'completed'), '' if cancelled else str(failed or ''))

    try:
        storage = call(_extract(), timeout=60)
    except _LoopNotReadyError:
        _release(job_id, 'failed', '后台尚未就绪')
        raise
    except (asyncio.CancelledError, concurrent.futures.CancelledError):
        _release(job_id, 'cancelled')
        raise RuntimeError('已取消识别 UID') from None
    except TimeoutError:
        if not detect_entered.is_set():
            _release(job_id, 'failed', '识别 UID 超时')
        raise
    except BaseException as err:
        if not detect_entered.is_set():
            _release(job_id, 'failed', str(err) or '识别 UID 失败')
        raise
    uid, src = extract_uid_from_local_storage(storage or {})
    if not uid:
        if src == 'ambiguous':
            raise ValueError('该账号浏览器目录内存在多个活跃会话且无法离线唯一识别，请在群聊发言面板点击一次「检查目标群」只读核验以自动提取真实 UID')
        raise ValueError('暂未在本地会话中检测到已登录的 Telegram UID（请先扫码登录，或在群聊发言面板点击一次「检查目标群」自动读取）')
    write_account_uid_cache(
        acc_name,
        uid,
        source=src,
        base_dir=PROFILES_DIR.parent.parent,
        profiles_dir=profiles_root,
    )
    MESSAGER.auth_service.invalidate_uid_cache(acc_name)
    return jsonify(ok=True, uid=uid, source=src, auth=MESSAGER.auth_service.get_status_summary(cfg))


_TUN_FAKE_NET = ipaddress.ip_network('198.18.0.0/15')
_CGNAT_NET = ipaddress.ip_network('100.64.0.0/10')
_RFC1918_NETS = (
    ipaddress.ip_network('192.168.0.0/16'),
    ipaddress.ip_network('10.0.0.0/8'),
    ipaddress.ip_network('172.16.0.0/12'),
)


def _discover_lan_ips():
    candidates = {}

    def _add(ip_str, *, preferred=False):
        try:
            addr = ipaddress.ip_address(str(ip_str or '').strip())
        except ValueError:
            return
        if (
            addr.version != 4
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_unspecified
            or addr.is_multicast
            or addr in _TUN_FAKE_NET
        ):
            return
        text = str(addr)
        is_rfc1918 = any(addr in net for net in _RFC1918_NETS)
        is_cgnat = addr in _CGNAT_NET
        ends_dot_one = text.endswith('.1')
        if is_rfc1918 and not ends_dot_one:
            tier = 0 if preferred else 1
        elif is_rfc1918:
            tier = 2
        elif is_cgnat:
            tier = 3
        else:
            tier = 4
        key = (tier, 0 if preferred else 1, text)
        prev = candidates.get(text)
        if prev is None or key < prev:
            candidates[text] = key

    for probe_target in ('192.168.255.254', '192.0.2.1'):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect((probe_target, 80))  # 仅利用系统路由表定位本机出口私网 IP，不发出实际流量
            _add(sock.getsockname()[0], preferred=True)
        except OSError:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if info and len(info) >= 5 and info[4]:
                _add(info[4][0], preferred=False)
    except OSError:
        pass
    return [ip for ip, _score in sorted(candidates.items(), key=lambda item: item[1])]


def _is_loopback_peer(addr):
    raw = str(addr or '').strip().lower().strip('[]')
    if not raw:
        return False
    if raw == 'localhost':
        return True
    try:
        return ipaddress.ip_address(raw).is_loopback
    except ValueError:
        return False


def _external_request_mobile_url():
    # 仅信任来自本机回环反代的 X-Forwarded-Host / X-Forwarded-Proto，防止公网直连伪造
    from_loopback = _is_loopback_peer(request.remote_addr)
    fwd_host = str(request.headers.get('X-Forwarded-Host') or '').split(',')[0].strip() if from_loopback else ''
    raw_host = fwd_host or str(request.host or '').strip()
    if not raw_host or any(ch in raw_host for ch in ('/', '\\', '@', ' ', '\r', '\n')):
        return ''
    if raw_host.startswith('['):
        hostname = raw_host[1:].split(']', 1)[0].strip().lower()
    elif raw_host.count(':') == 1:
        hostname = raw_host.split(':', 1)[0].strip().lower()
    else:
        hostname = raw_host.strip().lower()
    if hostname in ('127.0.0.1', 'localhost', '::1', ''):
        return ''
    try:
        if ipaddress.ip_address(hostname) in _TUN_FAKE_NET:
            return ''
    except ValueError:
        pass
    fwd_proto = str(request.headers.get('X-Forwarded-Proto') or '').split(',')[0].strip().lower() if from_loopback else ''
    scheme = fwd_proto if fwd_proto in ('http', 'https') else (request.scheme if request.scheme in ('http', 'https') else 'http')
    return _normalize_public_mobile_url(f'{scheme}://{raw_host}/m')


def _normalize_public_mobile_url(raw_url):
    text = str(raw_url or '').strip()
    if not text:
        return ''
    if any(ch in text for ch in ('\r', '\n', '\t', ' ', '#', '?')):
        return ''
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return ''
    scheme = (parsed.scheme or '').lower()
    if scheme not in ('http', 'https') or not parsed.netloc or not parsed.hostname:
        return ''
    path = (parsed.path or '').rstrip('/')
    if not path.endswith('/m'):
        path = f'{path}/m'
    return urllib.parse.urlunsplit((scheme, parsed.netloc, path, '', ''))


def _is_global_public_ip(raw_ip):
    text = str(raw_ip or '').strip()
    if not text:
        return False
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return False
    return (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and addr not in _TUN_FAKE_NET
    )


def _effective_listen_port():
    try:
        _host, port, _token = _gui_listen()
    except ValueError:
        port = int(_RUNTIME_LISTEN.get('port') or 8577)
    return int(_RUNTIME_LISTEN.get('port') or port or 8577)


@app.get('/api/remote-info')
def api_remote_info():
    try:
        host, port, token = _gui_listen()
    except ValueError:
        host = str(_RUNTIME_LISTEN.get('host') or HOST).strip()
        port = int(_RUNTIME_LISTEN.get('port') or 8577)
        token = str(_RUNTIME_LISTEN.get('token') or '').strip()
    try:
        cfg_pub_raw = str(read_cfg().get('gui_public_url') or '').strip()
    except ValueError:
        cfg_pub_raw = ''
    public_url = _normalize_public_mobile_url(cfg_pub_raw)
    eff_host = str(_RUNTIME_LISTEN.get('host') or host or HOST).strip()
    eff_port = int(_RUNTIME_LISTEN.get('port') or port)
    eff_token = str(_current_token() or token or '').strip()
    low_host = eff_host.lower().strip('[]')
    is_loopback = low_host in ('127.0.0.1', 'localhost', '::1', '')
    is_v6_any = low_host in ('::', '::0')
    dual_stack = bool(_RUNTIME_LISTEN.get('dual_stack'))
    lan_ips = _discover_lan_ips()
    only_private_lan_ips = bool(lan_ips) and all(not _is_global_public_ip(ip) for ip in lan_ips)
    ext_url = _external_request_mobile_url()
    urls = []
    if ext_url:
        urls.append(ext_url)
    if public_url and public_url not in urls:
        urls.append(public_url)
    if is_loopback:
        if f'http://127.0.0.1:{eff_port}/m' not in urls:
            urls.append(f'http://127.0.0.1:{eff_port}/m')
    elif low_host == '0.0.0.0' or (is_v6_any and dual_stack):
        for ip in lan_ips:
            u = f'http://{ip}:{eff_port}/m'
            if u not in urls:
                urls.append(u)
        if f'http://127.0.0.1:{eff_port}/m' not in urls:
            urls.append(f'http://127.0.0.1:{eff_port}/m')
    elif is_v6_any:
        v6_u = f'http://[::1]:{eff_port}/m'
        if v6_u not in urls:
            urls.append(v6_u)
    else:
        host_fmt = f'[{low_host}]' if ':' in low_host and not low_host.startswith('[') else eff_host
        u = f'http://{host_fmt}:{eff_port}/m'
        if u not in urls:
            urls.append(u)
    reachable_urls = [u for u in urls if not re.match(r'^https?://(127\.0\.0\.1|localhost|\[::1\])[:/]', u, re.I)]
    return jsonify(
        ok=True,
        host=eff_host,
        port=eff_port,
        is_loopback=is_loopback,
        token_required=bool(eff_token),
        lan_ips=lan_ips,
        only_private_lan_ips=only_private_lan_ips,
        public_url=public_url,
        suggested_urls=urls,
        reachable_urls=reachable_urls,
        current_access_url=ext_url,
        via_external_host=bool(ext_url),
        env_locked_host=bool(os.environ.get('CHECKIN_GUI_HOST', '').strip()),
        env_locked_port=bool(os.environ.get('CHECKIN_GUI_PORT', '').strip()),
        env_locked_token=bool(os.environ.get('CHECKIN_GUI_TOKEN', '').strip()),
        can_self_restart=bool(_UPDATE_RESTART_CALLBACK),
        is_systemd=updater.is_systemd_managed(),
        platform=sys.platform,
    )


@app.get('/api/remote-info/public-ip')
def api_remote_public_ip():
    """Probe the host's direct egress public IP (explicitly bypassing any local proxy)."""
    eff_port = _effective_listen_port()
    opener = _make_direct_opener()
    endpoints = ('https://4.ipw.cn', 'https://api.ipify.org', 'https://ifconfig.me/ip')
    for ep in endpoints:
        req = urllib.request.Request(ep, headers={'User-Agent': 'telegram-checkin-remote-probe'})
        try:
            with opener.open(req, timeout=3.5) as resp:
                raw_txt = resp.read(128).decode('utf-8', errors='ignore').strip()
        except Exception:
            continue
        first_line = raw_txt.splitlines()[0].strip() if raw_txt else ''
        if _is_global_public_ip(first_line):
            ip_obj = ipaddress.ip_address(first_line)
            ip_str = str(ip_obj)
            fmt_ip = f'[{ip_str}]' if ip_obj.version == 6 else ip_str
            return jsonify(
                ok=True,
                ip=ip_str,
                mobile_url=f'http://{fmt_ip}:{eff_port}/m',
                source=ep,
            )
    return jsonify(ok=False, error='未能探测到服务器公网 IP，请检查服务器外网连通性或手动填写公网 IP / 域名'), 502


@app.post('/api/remote-access')
def api_remote_access():
    data = body()
    has_enable = 'enable_remote' in data
    enable_remote = data.get('enable_remote', True)
    if not isinstance(enable_remote, bool):
        raise ValueError('enable_remote 必须是布尔值')
    restart = data.get('restart', True)
    if not isinstance(restart, bool):
        raise ValueError('restart 必须是布尔值')
    has_host = 'host' in data
    req_host = data.get('host')
    if req_host is not None and not isinstance(req_host, str):
        raise ValueError('host 必须是字符串')
    req_port = data.get('port')
    if req_port is not None and (isinstance(req_port, bool) or not isinstance(req_port, int) or not 1 <= req_port <= 65535):
        raise ValueError('port 必须是 1–65535 的整数')
    req_token = data.get('token')
    if req_token is not None and not isinstance(req_token, str):
        raise ValueError('token 必须是字符串')
    if isinstance(req_token, str):
        _validate_ascii_token(req_token)
    generate_token = data.get('generate_token', True)
    if not isinstance(generate_token, bool):
        raise ValueError('generate_token 必须是布尔值')
    has_public_url = 'public_url' in data
    req_public_url = data.get('public_url')
    if has_public_url and req_public_url is not None and not isinstance(req_public_url, str):
        raise ValueError('public_url 必须是字符串')

    norm_public_url = ''
    if has_public_url:
        raw_pub = str(req_public_url or '').strip()
        if raw_pub:
            norm_public_url = _normalize_public_mobile_url(raw_pub)
            if not norm_public_url:
                raise ValueError('public_url 必须是有效的 http:// 或 https:// 地址（不含查询参数或片段）')

    update_listen_host = has_enable or has_host
    target_host = None
    if update_listen_host:
        target_host = (
            req_host.strip()
            if isinstance(req_host, str) and req_host.strip()
            else ('0.0.0.0' if enable_remote else '127.0.0.1')
        )
    env_host = os.environ.get('CHECKIN_GUI_HOST', '').strip()
    env_port = os.environ.get('CHECKIN_GUI_PORT', '').strip()
    env_token = os.environ.get('CHECKIN_GUI_TOKEN', '').strip()
    clean_req_tok_pre = req_token.strip() if isinstance(req_token, str) else ''

    if target_host is not None and env_host and env_host.lower().strip('[]') != target_host.lower().strip('[]'):
        if updater.is_systemd_managed():
            raise RuntimeError(
                f'当前监听地址已由环境变量 CHECKIN_GUI_HOST={env_host} 锁定；'
                '请在服务器修改 /etc/telegram-checkin.env 中的 CHECKIN_GUI_HOST=0.0.0.0 并配置 CHECKIN_GUI_TOKEN 后执行 sudo systemctl restart telegram-checkin'
            )
        raise RuntimeError(
            f'当前监听地址已由环境变量 CHECKIN_GUI_HOST={env_host} 锁定；请在启动脚本或系统环境变量中修改后再重启服务'
        )
    if req_port is not None and env_port and str(req_port) != env_port:
        raise RuntimeError(f'当前监听端口已由环境变量 CHECKIN_GUI_PORT={env_port} 锁定，请在启动环境修改后再重启服务')
    if clean_req_tok_pre and env_token and clean_req_tok_pre != env_token:
        raise RuntimeError('当前访问令牌已由环境变量 CHECKIN_GUI_TOKEN 锁定，请在启动环境修改后再重启服务')

    cb = _UPDATE_RESTART_CALLBACK
    busy_deferred = False
    cfg_lock = FileLock(BASE_DIR / 'data' / 'locks' / 'config.lock')
    with _lock, cfg_lock.acquire(timeout=5.0):
        _assert_not_restarting()
        _assert_not_updating()
        _refresh_login()
        if BOT.get('busy') and (BOT.get('job') or {}).get('mode') == 'cloud_export':
            raise RuntimeError('当前正在导出云端迁移包，请稍候完成后再修改远程访问配置')
        busy_deferred = bool(restart and (BOT['busy'] or BOT['scanning'] or MESSAGER.active))
        cfg = read_cfg()
        if 'revision' in data and data.get('revision') is not None:
            if not isinstance(data.get('revision'), str):
                raise ValueError('revision 参数必须是字符串')
            _verify_revision(data, cfg)
        new_cfg = copy.deepcopy(cfg)
        if target_host is not None:
            new_cfg['gui_host'] = target_host
        if req_port is not None:
            new_cfg['gui_port'] = int(req_port)
        elif not new_cfg.get('gui_port'):
            new_cfg['gui_port'] = int(_RUNTIME_LISTEN.get('port') or 8577)

        if has_public_url:
            if norm_public_url:
                new_cfg['gui_public_url'] = norm_public_url
            else:
                new_cfg.pop('gui_public_url', None)

        eff_target_host = str(new_cfg.get('gui_host') or HOST)
        generated_token = ''
        host_norm = eff_target_host.lower().strip('[]')
        is_non_local = host_norm not in ('127.0.0.1', 'localhost', '::1', '')
        clean_req_tok = req_token.strip() if isinstance(req_token, str) else ''
        if not update_listen_host and not clean_req_tok:
            generate_token = False
        if clean_req_tok:
            new_cfg['gui_token'] = clean_req_tok
        elif is_non_local and not env_token and not str(new_cfg.get('gui_token') or '').strip():
            if not generate_token:
                raise ValueError('开启局域网/远程访问前必须配置访问令牌 gui_token')
            generated_token = secrets.token_urlsafe(24)
            new_cfg['gui_token'] = generated_token

        err = validate_config(new_cfg)
        if err:
            raise ValueError(err)
        normalize_config(new_cfg)
        save_config(new_cfg)
        _invalidate_cfg_cache()

    restarting = False
    if restart and not busy_deferred and callable(cb):
        ver = _app_version()
        restarting = bool(_schedule_graceful_restart(cb, {'applied_version': ver}, 0.8, ver, from_update=False))

    msg = (
        '远程监听配置已保存；当前有签到、扫描或群聊发言任务正在运行，未自动重启，待任务空闲或手动重启控制台后生效'
        if busy_deferred
        else ''
    )
    return jsonify(
        ok=True,
        gui_host=new_cfg.get('gui_host', HOST),
        gui_port=int(new_cfg.get('gui_port') or 8577),
        gui_public_url=str(new_cfg.get('gui_public_url') or ''),
        token_configured=bool(env_token or str(new_cfg.get('gui_token') or '').strip()),
        generated_token=generated_token,
        restarting=restarting,
        deferred_restart=busy_deferred,
        message=msg,
        can_self_restart=bool(callable(cb)),
        revision=revision(new_cfg),
    ), (202 if restarting else 200)


def _validate_ascii_token(tok):
    text = str(tok or '').strip()
    if text and any(ord(c) < 0x21 or ord(c) > 0x7E for c in text):
        raise ValueError('访问令牌仅允许可见 ASCII 字符（不能包含中文、空格或控制字符）')
    return text


def _gui_listen():
    cfg = read_cfg()
    env_host = os.environ.get('CHECKIN_GUI_HOST', '').strip()
    env_port = os.environ.get('CHECKIN_GUI_PORT', '').strip()
    env_token = os.environ.get('CHECKIN_GUI_TOKEN', '').strip()
    host = env_host or str(cfg.get('gui_host') or HOST).strip() or HOST
    raw_port = env_port or cfg.get('gui_port') or 8577
    try:
        port = int(raw_port)
    except (TypeError, ValueError) as err:
        raise ValueError(f'gui_port 必须是 1–65535 的整数（当前：{raw_port}）') from err
    if not 1 <= port <= 65535:
        raise ValueError(f'gui_port 必须是 1–65535 的整数（当前：{port}）')
    token = _validate_ascii_token(env_token or str(cfg.get('gui_token') or '').strip())
    return host, port, token


def _current_token():
    env_token = os.environ.get('CHECKIN_GUI_TOKEN', '').strip()
    if env_token:
        return env_token
    try:
        cfg_token = _cached_gui_token()
        if cfg_token:
            _RUNTIME_LISTEN['token'] = cfg_token
            return cfg_token
    except ValueError:
        return _RUNTIME_LISTEN.get('token', '')
    listen_host = str(_RUNTIME_LISTEN.get('host') or '').strip().lower().strip('[]')
    if listen_host and listen_host not in ('127.0.0.1', 'localhost', '::1') and _RUNTIME_LISTEN.get('token'):
        return _RUNTIME_LISTEN['token']
    # 回环模式下配置已清空令牌时同步清掉内存残留，避免误锁本机
    _RUNTIME_LISTEN['token'] = ''
    return ''


def _extract_host_only(raw_host):
    text = str(raw_host or '').strip().lower()
    if not text:
        return ''
    if text.startswith('['):
        return text[1:].split(']', 1)[0].strip()
    if text.count(':') == 1:
        return text.split(':', 1)[0].strip()
    return text


def _normalize_origin_netloc(raw_netloc, scheme=''):
    text = str(raw_netloc or '').strip().lower()
    if not text:
        return ''
    sch = str(scheme or '').strip().lower()
    # 剥离与协议匹配的默认端口（HTTP :80 / HTTPS :443）
    if text.startswith('['):
        if ']:' in text:
            host_part, port_part = text.rsplit(':', 1)
            if (sch == 'http' and port_part == '80') or (sch == 'https' and port_part == '443') or (not sch and port_part in ('80', '443')):
                return host_part
        return text
    if text.count(':') == 1:
        host_part, port_part = text.split(':', 1)
        if (sch == 'http' and port_part == '80') or (sch == 'https' and port_part == '443') or (not sch and port_part in ('80', '443')):
            return host_part
    return text


def _allowed_origins():
    allowed = set()
    is_loopback = _is_loopback_peer(request.remote_addr)
    raw_fwd_proto = str(request.headers.get('X-Forwarded-Proto') or '').split(',')[0].strip().lower() if is_loopback else ''
    req_scheme = raw_fwd_proto if raw_fwd_proto in ('http', 'https') else str(request.scheme or 'http').strip().lower()
    if req_scheme not in ('http', 'https'):
        req_scheme = 'http'
    req_host = str(request.host or '').strip().lower()
    if req_host:
        allowed.add((req_scheme, req_host))
        allowed.add((req_scheme, _normalize_origin_netloc(req_host, req_scheme)))
    # 仅在回环反代且已启用令牌保护时接受 X-Forwarded-Host，避免外部伪造污染白名单
    if is_loopback and bool(_current_token()):
        fwd_host = str(request.headers.get('X-Forwarded-Host') or '').split(',')[0].strip().lower()
        if fwd_host and not any(ch in fwd_host for ch in ('/', '\\', '@', ' ', '\r', '\n')):
            allowed.add((req_scheme, fwd_host))
            allowed.add((req_scheme, _normalize_origin_netloc(fwd_host, req_scheme)))
    try:
        pub = str(read_cfg().get('gui_public_url') or '').strip()
        if pub:
            parsed_pub = urllib.parse.urlsplit(pub)
            pub_scheme = parsed_pub.scheme.strip().lower()
            if pub_scheme in ('http', 'https') and parsed_pub.netloc:
                pub_netloc = parsed_pub.netloc.lower()
                allowed.add((pub_scheme, pub_netloc))
                allowed.add((pub_scheme, _normalize_origin_netloc(pub_netloc, pub_scheme)))
    except Exception:
        pass
    return {(sch, nl) for sch, nl in allowed if sch and nl}


@app.before_request
def _require_token():
    if not request.path.startswith('/api/'):
        return None
    sec_fetch_site = str(request.headers.get('Sec-Fetch-Site') or '').strip().lower()
    if sec_fetch_site == 'cross-site':
        return jsonify(ok=False, error='拒绝跨站请求'), 403
    origin = str(request.headers.get('Origin') or '').strip()
    if origin:
        if origin.lower() == 'null':
            return jsonify(ok=False, error='拒绝来自隔离源的跨站请求'), 403
        try:
            parsed_origin = urllib.parse.urlsplit(origin)
            origin_scheme = parsed_origin.scheme.strip().lower()
            origin_netloc = parsed_origin.netloc.strip().lower()
            origin_norm = _normalize_origin_netloc(origin_netloc, origin_scheme)
        except ValueError:
            return jsonify(ok=False, error='无效的 Origin 请求头'), 403
        if origin_scheme not in ('http', 'https') or not origin_netloc:
            return jsonify(ok=False, error='拒绝跨站请求（Origin 校验未通过）'), 403
        allowed_origins = _allowed_origins()
        if (origin_scheme, origin_netloc) not in allowed_origins and (origin_scheme, origin_norm) not in allowed_origins:
            return jsonify(ok=False, error='拒绝跨站请求（Origin 校验未通过）'), 403
    token = _current_token()
    if token:
        if not secrets.compare_digest(request.headers.get('X-Token', ''), token):
            return jsonify(ok=False, error='需要访问令牌'), 401
        return None
    listen_host = str(_RUNTIME_LISTEN.get('host') or HOST).strip().lower().strip('[]')
    if listen_host in ('127.0.0.1', 'localhost', '::1', ''):
        req_hostname = _extract_host_only(request.host)
        if req_hostname and req_hostname not in ('127.0.0.1', 'localhost', '::1'):
            return jsonify(ok=False, error='本机模式拒绝非回环 Host 访问（请配置访问令牌 gui_token 后再远程或反代访问）'), 403


@app.after_request
def _security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'no-referrer')
    if request.path == '/api/images/preview' and response.status_code == 200:
        response.headers.setdefault('Cache-Control', 'private, max-age=300')
    elif request.path.startswith('/api/') or request.path.startswith('/static/') or request.path in ('/', '/m', '/mobile', '/manifest.webmanifest'):
        response.headers['Cache-Control'] = 'no-store'
    if _RESTART_STATE.get('closing'):
        response.headers['Connection'] = 'close'
    return response


def _close_waitress_server(server):
    """Close listening socket(s) AND active keep-alive channels for TcpWSGIServer & MultiSocketServer."""
    if server is None:
        return
    ch_map = getattr(server, '_map', None)
    if ch_map is None:
        ch_map = getattr(server, 'map', None)
    triggers = []
    srv_trig = getattr(server, 'trigger', None)
    if srv_trig is not None:
        triggers.append(srv_trig)
    if isinstance(ch_map, dict):
        for ch in list(ch_map.values()):
            tr = getattr(ch, 'trigger', None)
            if tr is not None and tr not in triggers:
                triggers.append(tr)
    for tr in triggers:
        if hasattr(tr, 'pull_trigger'):
            try:
                tr.pull_trigger()
            except Exception:
                pass
    if hasattr(server, '_map'):
        try:
            server.close()
        except Exception:
            pass
    if isinstance(ch_map, dict):
        for ch in list(ch_map.values()):
            if ch is server:
                continue
            try:
                ch.close()
            except Exception:
                pass
    for tr in triggers:
        try:
            tr.close()
        except Exception:
            pass


def _optimal_server_threads():
    try:
        mem_mb = migration._detect_host_memory_mb()
    except Exception:
        mem_mb = None
    if (isinstance(mem_mb, int) and 0 < mem_mb <= 2800) or (os.cpu_count() or 2) <= 2:
        return 4
    return 6


_ORIG_URLOPEN = urllib.request.urlopen


def _probe_existing_gui(host, port, token):
    raw_norm = str(host or '').strip().lower().strip('[]')
    if raw_norm in ('0.0.0.0', ''):
        probe_hosts = ['127.0.0.1']
    elif raw_norm in ('::', '::0', 'localhost'):
        probe_hosts = ['127.0.0.1', '[::1]']
    elif ':' in raw_norm:
        probe_hosts = [f'[{raw_norm}]']
    else:
        probe_hosts = [raw_norm]
    headers = {'X-Token': token, 'Connection': 'close'} if token else {'Connection': 'close'}
    for probe_host in probe_hosts:
        req = urllib.request.Request(f'http://{probe_host}:{port}/api/status', headers=headers)
        try:
            cm = (
                urllib.request.urlopen(req, timeout=2.0)
                if urllib.request.urlopen is not _ORIG_URLOPEN
                else urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=2.0)
            )
            with cm as resp:
                payload = json.loads(resp.read().decode('utf-8'))
            if isinstance(payload, dict) and 'accounts' in payload and 'messager' in payload:
                return {'is_gui': True, 'version': str(payload.get('version') or ''), 'auth_required': False}
        except urllib.error.HTTPError as http_err:
            if http_err.code == 401:
                try:
                    err_payload = json.loads(http_err.read().decode('utf-8'))
                    if isinstance(err_payload, dict) and '需要访问令牌' in str(err_payload.get('error') or ''):
                        return {'is_gui': True, 'version': '', 'auth_required': True}
                except Exception:
                    pass
        except Exception:
            pass
    return {'is_gui': False, 'version': '', 'auth_required': False}


def _report_instance_conflict(host, port, token, url, cause_err=None):
    cur_ver = _app_version()
    existing = _probe_existing_gui(host, port, token)
    if existing.get('auth_required'):
        log.error(
            '端口 %s 已被启用访问令牌的 Telegram Checkin 控制台占用，请核对令牌或先关闭旧进程后再启动。',
            port,
        )
    elif existing['is_gui'] and cur_ver and existing['version'] == cur_ver:
        log.info('本地控制台 v%s 已在 %s 运行', cur_ver, url)
        if os.environ.get('CHECKIN_NO_BROWSER') != '1':
            webbrowser.open(url)
        return True
    elif existing['is_gui']:
        old_desc = f"v{existing['version']}" if existing['version'] else '早期旧版本'
        log.error(
            '端口 %s 已被 %s 控制台占用（当前代码为 v%s）。为避免浏览器连入旧版本界面，未打开网页；请先关闭旧进程后再启动。',
            port, old_desc, cur_ver or '未知',
        )
    elif cause_err is not None:
        log.error('端口 %s 已被其他进程占用，无法启动控制台：%s', port, cause_err)
    else:
        log.error('当前数据目录已有另一 Telegram Checkin 控制台实例正在运行，请勿重复启动。')
    raise SystemExit(1) from None


def run():
    global SCHEDULER, _UPDATE_RESTART_CALLBACK
    disable_windows_quick_edit()
    setup_logging()
    updater.cleanup_upgrade_trash(base_dir=BASE_DIR)
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    host, port, token = _gui_listen()
    host_norm = host.lower().strip('[]')
    if host_norm not in ('127.0.0.1', 'localhost', '::1') and not token:
        raise ValueError('监听非本机地址前必须设置 CHECKIN_GUI_TOKEN 或 gui_token')
    is_v6_any = host_norm in ('::', '::0')
    _RUNTIME_LISTEN.update(host=host, port=port, token=token, dual_stack=False)
    with _lock:
        _RESTART_STATE.update(closing=False, pending=False)
    url_host = f'[{host_norm}]' if ':' in host_norm else host
    browser_host = '127.0.0.1' if host_norm in ('0.0.0.0', '') else ('[::1]' if is_v6_any else url_host)
    url = f'http://{browser_host}:{port}'
    listen_url = f'http://{url_host}:{port}'
    from waitress import create_server
    restart_wait = os.environ.pop('CHECKIN_RESTART_WAIT', '').strip() == '1'
    gui_lock = FileLock(BASE_DIR / 'data' / 'locks' / 'gui.lock', busy_message='控制台服务已在运行')
    bind_deadline = time.monotonic() + (20.0 if restart_wait else 0.0)
    while not gui_lock.try_acquire():
        if restart_wait and time.monotonic() < bind_deadline:
            time.sleep(0.3)
            continue
        if _report_instance_conflict(host, port, token, url):
            return

    server = None
    threads_count = _optimal_server_threads()
    try:
        while True:
            if not restart_wait:
                existing = _probe_existing_gui(host, port, token)
                if existing.get('is_gui') or existing.get('auth_required'):
                    gui_lock.release()
                    if _report_instance_conflict(host, port, token, url):
                        return
            try:
                if is_v6_any:
                    try:
                        server = create_server(app, listen=f'0.0.0.0:{port} [::]:{port}', threads=threads_count)
                        _RUNTIME_LISTEN['dual_stack'] = True
                        url = f'http://127.0.0.1:{port}'
                    except OSError:
                        _RUNTIME_LISTEN['dual_stack'] = False
                        server = create_server(app, host=host_norm, port=port, threads=threads_count)
                        url = f'http://[::1]:{port}'
                else:
                    server = create_server(app, host=host_norm if ':' in host_norm else host, port=port, threads=threads_count)
                break
            except OSError as bind_err:
                if restart_wait and time.monotonic() < bind_deadline:
                    time.sleep(0.35)
                    continue
                gui_lock.release()
                if _report_instance_conflict(host, port, token, url, cause_err=bind_err):
                    return
    except BaseException:
        gui_lock.release()
        raise

    BOT['loop'] = asyncio.new_event_loop()
    BOT['stopping'] = False
    MESSAGER.recover_stale_state()
    SCHEDULER = scheduler.DailyScheduler(read_cfg, _submit_scheduled)
    restart_plan = {'triggered': False, 'spawn_needed': False, 'version': '', 'swap_plan_path': ''}

    def _trigger_service_restart(res):
        with _lock:
            if restart_plan['triggered']:
                return
            _refresh_login()
            if BOT['busy'] or BOT['scanning'] or MESSAGER.active:
                log.info('[自动更新] 触发重启时检测到任务正忙，已跳过本次自动重启')
                return
            restart_plan['triggered'] = True
            _RESTART_STATE['closing'] = True
        ver_str = str(res.get('applied_version') or '')
        restart_plan['version'] = ver_str
        restart_plan['swap_plan_path'] = str(res.get('swap_plan_path') or '')
        under_systemd = updater.is_systemd_managed()
        if under_systemd:
            log.info('[自动更新] 新版本 v%s 已就绪，正在释放锁并优雅退出以便 systemd 重启服务', ver_str)
        elif restart_plan['swap_plan_path']:
            restart_plan['spawn_needed'] = True
            log.info('[自动更新] 新版本 v%s 替换计划已就绪，正在释放锁并交由独立更新器完成无锁替换后重启', ver_str)
        else:
            restart_plan['spawn_needed'] = True
            log.info('[自动更新] 新版本 v%s 已就绪，正在排空连接并释放全部锁后拉起接替服务进程', ver_str)
        _close_waitress_server(server)

    _UPDATE_RESTART_CALLBACK = _trigger_service_restart
    auto_updater = updater.AutoUpdateScheduler(
        read_cfg,
        lambda: BOT['busy'] or BOT['scanning'] or MESSAGER.active,
        on_restart_requested=_trigger_service_restart,
    )
    workers = []
    def background():
        asyncio.set_event_loop(BOT['loop'])
        try:
            boot_cfg = read_cfg()
        except (Exception, SystemExit):
            boot_cfg = {}
        boot_sch = boot_cfg.get('schedule') if isinstance(boot_cfg.get('schedule'), dict) else {}

        def _resume_interrupted_messager(eff_loop):
            try:
                cur_boot_cfg = read_cfg()
            except (Exception, SystemExit):
                cur_boot_cfg = boot_cfg
            cur_sch = cur_boot_cfg.get('schedule') if isinstance(cur_boot_cfg.get('schedule'), dict) else {}
            vis_ok = visible_browser_available()
            MESSAGER.resume_boot_interrupted(
                cur_boot_cfg,
                eff_loop,
                visible_ok=vis_ok and not bool(cur_boot_cfg.get('web_headless', False)),
                show_browser=False if cur_sch.get('headless', True) else None,
            )

        def _gui_sched_visible_ok():
            try:
                cur_c = read_cfg()
                return visible_browser_available() and not bool(cur_c.get('web_headless', False))
            except Exception:
                return visible_browser_available()

        workers.extend([
            BOT['loop'].create_task(SCHEDULER.run()),
            BOT['loop'].create_task(MESSAGER.run_scheduler(BOT['loop'], visible_ok_fn=_gui_sched_visible_ok, on_acquired=_resume_interrupted_messager)),
            BOT['loop'].create_task(auto_updater.run()),
            BOT['loop'].create_task(bot_loop()),
        ])
        BOT['loop'].run_forever()
    threading.Thread(target=background, daemon=True).start()
    log.info('控制台地址：%s（监听：%s）', url, listen_url)
    if os.environ.get('CHECKIN_NO_BROWSER') != '1':
        threading.Timer(1, lambda: webbrowser.open(url)).start()
    try:
        try:
            server.run()
        except OSError:
            if not _RESTART_STATE.get('closing'):
                raise
    finally:
        _RESTART_STATE['closing'] = True
        _close_waitress_server(server)
        with _lock:
            proc = BOT.get('login_process')
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                BOT['login_process'] = None
        async def shutdown():
            BOT['stopping'] = True
            auto_updater.stop()
            qr = BOT.get('qr_session')
            if qr is not None:
                qr.cancel()
            if BOT.get('task') and not BOT['task'].done():
                BOT['task'].cancel()
            if TRIGGER['event'].is_set() and BOT.get('job'):
                TRIGGER['event'].clear()
                _release_trigger_round_lock()
                _release(BOT['job']['id'], 'cancelled')
            for idx in range(max(0, len(workers) - 1)):
                workers[idx].cancel()
            if qr is not None:
                await qr.wait_closed(timeout=10)
            await MESSAGER.shutdown()
            await asyncio.gather(*workers, return_exceptions=True)
        try:
            asyncio.run_coroutine_threadsafe(shutdown(), BOT['loop']).result(timeout=45)
        except Exception:
            log.warning('关闭后台事件循环超时，强制收尾释放文件锁')
        finally:
            try:
                BOT['loop'].call_soon_threadsafe(BOT['loop'].stop)
            except Exception:
                pass
            td = getattr(server, 'task_dispatcher', None)
            if td is not None and hasattr(td, 'shutdown'):
                try:
                    td.shutdown()
                except Exception:
                    pass
            gui_lock.release()
        if restart_plan['spawn_needed'] or restart_plan['swap_plan_path']:
            try:
                if restart_plan['swap_plan_path']:
                    try:
                        new_pid = updater.spawn_deferred_swap_helper(
                            restart_plan['swap_plan_path'],
                            relaunch=bool(restart_plan['spawn_needed']),
                        )
                        log.info('[自动更新] 已在全部锁释放后拉起外部替换器（v%s，辅助 PID=%s）', restart_plan['version'], new_pid)
                    except Exception as swap_err:
                        log.exception('[自动更新] 启动外部替换器失败，尝试直接拉起接替服务进程（v%s）', restart_plan['version'])
                        try:
                            # 记录失败退避并清除失效的 deferred_swap，避免重启后 45 秒周期无限循环
                            updater._record_update_failure(
                                BASE_DIR,
                                str(restart_plan['version'] or ''),
                                f'启动外部无锁替换器失败：{swap_err}',
                                clear_deferred=True,
                            )
                        except Exception:
                            pass
                        if restart_plan['spawn_needed']:
                            new_pid = updater.spawn_replacement_process()
                            log.info('[自动更新] 已通过兜底路径拉起接替服务进程（v%s，PID=%s）', restart_plan['version'], new_pid)
                else:
                    new_pid = updater.spawn_replacement_process()
                    log.info('[自动更新] 已在全部锁释放后拉起新版本服务进程（v%s，PID=%s）', restart_plan['version'], new_pid)
            except Exception:
                log.exception('[自动更新] 拉起接替进程失败，请手动重启控制台以启用 v%s', restart_plan['version'])
        try:
            logging.shutdown()
        except Exception:
            pass


if __name__ == '__main__':
    run()
