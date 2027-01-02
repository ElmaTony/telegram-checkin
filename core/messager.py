"""Anti-flood group chat messager with batch pacing, daily window scheduling and check-in buffer guardrails."""
import asyncio
import copy
import hashlib
import inspect
import json
import logging
import math
import random
import re
import shutil
import threading
import time
import uuid
import weakref
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import BASE_DIR as CORE_BASE_DIR
from . import messager_corpus as _corpus_mod
from . import messager_schedule as _schedule_mod
from .config import clean_title, normalize_config, safe_name, validate_config
from .locks import FileLock
from .messager_auth import MessagerAuthError, MessagerAuthService, read_account_uid_cache
from .migration import resolve_max_concurrency
from .notifications import notify_messager_event
from .paths import visible_browser_available
from .proxy import ProxyConnectivityError, is_real_web_engine
from .storage import atomic_write
from .timeutil import now as local_now, reset_timezone, set_timezone

log = logging.getLogger('checkin.messager')

MIN_INTERVAL_SECONDS = 3
MAX_INTERVAL_SECONDS = 86400
DEFAULT_INTERVAL_MIN = 5
DEFAULT_INTERVAL_MAX = 15
MAX_TOTAL_COUNT = 5000
DEFAULT_BATCH_SIZE = 10
MAX_BATCH_SIZE = 500
MAX_REST_EVERY = 500
REST_MIN_FLOOR = 10
DEFAULT_REST_MIN = 300
DEFAULT_REST_MAX = 600
MAX_REST_SECONDS = 86400
MAX_WINDOWS = 12
CROSS_RUN_JITTER_RANGE = (1.0, 4.0)
CHECKIN_BUFFER_MINUTES = 30
MAX_MESSAGE_LENGTH = 500
MAX_MESSAGES_POOL = 50000
CORPUS_TXT_DIR_NAME = 'corpus_txt'
MAX_CORPUS_FILE_LINES = 100000
MAX_CORPUS_FILE_BYTES = 16 * 1024 * 1024
MAX_CORPUS_FILES = 100
CORPUS_FILE_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{2,40}$')
_CORPUS_INDEX_LOCK = threading.RLock()
MAX_TASKS = 50
MAX_LOG_ENTRIES = 50
MAX_RECENT_TEXTS = 3000
MIN_MAX_PER_MINUTE = 1
MAX_PER_MINUTE = 60
DEFAULT_MAX_PER_MINUTE = 0
RATE_LIMIT_WINDOW_SECONDS = 60.0
MAX_RECENT_SEND_TIMESTAMPS = 180
VALID_SCHEDULE_MODES = {'manual', 'once', 'daily'}
VALID_RESERVATION_MODES = {'manual', 'once', 'daily', 'weekly'}
WEEKDAY_LABELS = {1: '周一', 2: '周二', 3: '周三', 4: '周四', 5: '周五', 6: '周六', 7: '周日'}
MIN_DELETE_AFTER_SECONDS = 5
MAX_DELETE_AFTER_SECONDS = 86400
DEFAULT_DELETE_AFTER_SECONDS = 60
MAX_TRANSIENT_RETRIES = 12
TRANSIENT_RETRY_DELAYS = (5, 10, 15, 25, 40, 60, 90, 120, 180, 240, 300, 300)
MAX_TOPIC_RETRIES = 4
TOPIC_RETRY_DELAYS = (5, 10, 20, 30)
MAX_AUTO_RESUME_RETRIES = 6
AUTO_RETRY_BACKOFFS = (30, 60, 120, 300, 600, 900)
DEFAULT_MAX_CONCURRENCY = 3
MAX_CONCURRENCY = 10
CLEANUP_SLOT = '__cleanup__'

BASE_DIR = CORE_BASE_DIR
TASKS_PATH = BASE_DIR / 'data' / 'messager.json'
STATE_PATH = BASE_DIR / 'data' / 'messager-state.json'
LOCAL_CORPUS_FILE = 'local-corpus.json'

_CHAT_RE = re.compile(r'^-?\d+$|^@[A-Za-z0-9_]{3,}$')
_HHMM_RE = re.compile(r'^(?:[01]\d|2[0-3]):[0-5]\d$')
_OFFICIAL_FLOOD_MSG_RE = re.compile(
    r'PEER_FLOOD|Too[\s_]*Many[\s_]*Requests|FLOOD[_\s]*WAIT|双向联系人|mutual contacts|发送过于频繁|垃圾信息',
    re.IGNORECASE,
)
ACTIVE_STATUSES = {'running', 'waiting', 'waiting_checkin', 'paused', 'stopping'}

_START_EXTRA_KEYS = frozenset({
    'scheduled_anchor',
    'scheduled_run_key',
    'scheduled_window',
    'triggered_by_reservation',
    'ignore_windows',
    'ignore_checkin_buffer',
})


def _filter_start_kwargs(extra_kw):
    """Filter queued kwargs to the whitelist accepted by MessagerService.start."""
    if not isinstance(extra_kw, dict):
        return {}
    return {k: v for k, v in extra_kw.items() if k in _START_EXTRA_KEYS}


def _is_non_retryable_resume_error(err):
    """Return True only for permanent schedule/config expiration, not transient checkin buffers or busy locks."""
    msg = str(err or '')
    if any(k in msg for k in ('保护', '避让', '签到', '清理', '占用', '请先停止', '未就绪')):
        return False
    return True


def _consume_once_markers(service, markers):
    """Mark queued once-only schemes or sub-windows consumed only after launch succeeds."""
    for kind, payload in markers or ():
        try:
            if kind == 'scheme':
                service._mark_once_scheme_consumed(payload)
            elif kind == 'window' and isinstance(payload, (tuple, list)) and len(payload) == 2:
                service._mark_once_window_consumed(payload[0], payload[1])
        except Exception:
            log.exception('[群聊发言] 消费单次预约标记失败：%s', payload)


def _resolve_same_round_window(w_obj, slot, now_dt, *, has_unexpired_hard_stop=False, hard_stop_ts=None):
    """在原中断轮次锚点日内解析子时段边界，严禁把当日已结束的白天时段滚向次日。"""
    if not isinstance(w_obj, dict) or not w_obj.get('start_time') or not w_obj.get('end_time'):
        return None
    st_str = str(w_obj['start_time']).strip()
    et_str = str(w_obj['end_time']).strip()
    tz = now_dt.tzinfo
    started_dt = None
    raw_started = str((slot or {}).get('started_at') or '').strip()
    if raw_started:
        try:
            parsed_st = datetime.fromisoformat(raw_started)
            started_dt = parsed_st.astimezone(tz) if (parsed_st.tzinfo and tz) else parsed_st.replace(tzinfo=tz)
        except ValueError:
            started_dt = None
    anchor_d = None
    raw_qdate = str((slot or {}).get('quota_date') or '').strip()
    if raw_qdate:
        try:
            anchor_d = date.fromisoformat(raw_qdate)
        except ValueError:
            anchor_d = None
    if anchor_d is None:
        anchor_d = started_dt.date() if started_dt is not None else now_dt.date()

    def _bounds_on(d_obj):
        sh, sm = map(int, st_str.split(':'))
        eh, em = map(int, et_str.split(':'))
        ws = datetime.combine(d_obj, dt_time(sh, sm), tzinfo=tz)
        we = datetime.combine(d_obj, dt_time(eh, em), tzinfo=tz)
        if we <= ws:
            we += timedelta(days=1)
        return ws, we

    # 1) 若当前正在该时段内，优先校验是否属于同一轮次
    anc, w_start, w_end = active_window_for_now(st_str, et_str, now_dt)
    if anc:
        if started_dt is None or w_start >= started_dt - timedelta(hours=12):
            if _elapsed_sec(w_end, now_dt) >= 5 and (hard_stop_ts is None or w_start.timestamp() < float(hard_stop_ts)):
                return w_start, w_end

    # 2) 按原轮次锚点日计算当日边界
    try:
        d_s, d_e = _bounds_on(anchor_d)
    except (ValueError, TypeError):
        return None
    if _elapsed_sec(d_e, now_dt) >= 5 and (hard_stop_ts is None or d_s.timestamp() < float(hard_stop_ts)):
        return d_s, d_e

    # 3) 仅对明确属于跨午夜次日凌晨段的子时段（原锚点日该时段早于本轮启动时刻）允许落到 anchor_d + 1
    next_d = anchor_d + timedelta(days=1)
    next_s, next_e = _bounds_on(next_d)
    cross_midnight_followup = (
        (started_dt is not None and d_e <= started_dt and next_s > started_dt and _elapsed_sec(next_s, started_dt) < 18 * 3600)
        or (
            started_dt is None
            and has_unexpired_hard_stop
            and hard_stop_ts is not None
            and next_s > now_dt
            and next_s.timestamp() < float(hard_stop_ts)
            and _elapsed_sec(next_s, now_dt) < 18 * 3600
        )
    )
    if cross_midnight_followup and _elapsed_sec(next_e, now_dt) >= 5 and (hard_stop_ts is None or next_s.timestamp() < float(hard_stop_ts)):
        return next_s, next_e
    return None


def _rebuild_resumable_segments(slot, prev_task, rem_count, now_dt, active_win_bounds, has_unexpired_hard_stop=False, hard_stop_ts=None):
    """Reconstruct remaining multi-segment schedule without pulling future sub-window quotas forward."""
    if rem_count <= 0 or not isinstance(prev_task, dict):
        return None
    sp_list = slot.get('segment_progress')
    segments = []
    expired_window_rem = 0
    if isinstance(sp_list, list) and sp_list:
        for sp in sp_list:
            if not isinstance(sp, dict):
                continue
            sp_sent = max(0, _safe_int(sp.get('sent'), 0))
            s_rem = max(0, _safe_int(sp.get('count'), 0) - sp_sent)
            if s_rem <= 0:
                continue
            kind = str(sp.get('kind') or 'immediate')
            if kind == 'immediate':
                segments.append({
                    'kind': 'immediate',
                    'count': s_rem,
                    'min_count': 0,
                    'window_label': '',
                    'window': None,
                    'window_start': None,
                    'window_end': None,
                })
                continue
            w_obj = sp.get('window') if isinstance(sp.get('window'), dict) else None
            w_label = str(sp.get('window_label') or '')
            if not w_label and w_obj is not None:
                w_label = f"{w_obj.get('start_time', '')}–{w_obj.get('end_time', '')}"
            if w_obj is None or not w_obj.get('start_time') or not w_obj.get('end_time'):
                expired_window_rem += s_rem
                continue
            try:
                resolved = _resolve_same_round_window(
                    w_obj, slot, now_dt,
                    has_unexpired_hard_stop=has_unexpired_hard_stop,
                    hard_stop_ts=hard_stop_ts,
                )
            except ValueError:
                expired_window_rem += s_rem
                continue
            if not resolved:
                expired_window_rem += s_rem
                continue
            w_start, w_end = resolved
            orig_min = max(0, _safe_int(sp.get('min_count'), _safe_int(w_obj.get('min_count'), 0)))
            rem_min = min(s_rem, max(0, orig_min - sp_sent)) if orig_min > 0 else 0
            segments.append({
                'kind': 'window',
                'window': copy.deepcopy(w_obj),
                'window_label': w_label,
                'count': s_rem,
                'min_count': rem_min,
                'window_start': w_start,
                'window_end': w_end,
            })
        if segments:
            imm_segs = [s for s in segments if s['kind'] == 'immediate']
            win_segs = [s for s in segments if s['kind'] == 'window']
            win_segs.sort(key=lambda s: s['window_start'])
            segments = imm_segs + win_segs
            cur_sum = sum(int(s['count']) for s in segments)
            effective_rem = max(0, rem_count - expired_window_rem)
            if cur_sum > rem_count:
                excess = cur_sum - rem_count
                for s in segments:
                    if s['kind'] == 'immediate' and excess > 0:
                        cut = min(int(s['count']), excess)
                        s['count'] = int(s['count']) - cut
                        excess -= cut
                for s in reversed(segments):
                    if excess <= 0:
                        break
                    cut = min(int(s['count']), excess)
                    s['count'] = int(s['count']) - cut
                    excess -= cut
                segments = [s for s in segments if int(s['count']) > 0]
            elif cur_sum < effective_rem:
                diff = effective_rem - cur_sum
                imm_seg = next((s for s in reversed(segments) if s['kind'] == 'immediate'), None)
                if imm_seg is not None:
                    imm_seg['count'] = int(imm_seg['count']) + diff
                elif not slot.get('window_constrained'):
                    segments.append({
                        'kind': 'immediate',
                        'count': diff,
                        'min_count': 0,
                        'window_label': '',
                        'window': None,
                        'window_start': None,
                        'window_end': None,
                    })
            if segments:
                return segments

    if active_win_bounds is None and prev_task.get('windows_enabled'):
        fut_wins = []
        for w_obj in prev_task.get('windows') or ():
            if not isinstance(w_obj, dict) or not w_obj.get('start_time') or not w_obj.get('end_time'):
                continue
            try:
                resolved = _resolve_same_round_window(
                    w_obj, slot, now_dt,
                    has_unexpired_hard_stop=has_unexpired_hard_stop,
                    hard_stop_ts=hard_stop_ts,
                )
            except ValueError:
                continue
            if resolved:
                w_start, w_end = resolved
                if w_start > now_dt and _elapsed_sec(w_end, now_dt) >= 5:
                    fut_wins.append((w_obj, w_start, w_end))
        if fut_wins:
            fut_wins.sort(key=lambda item: item[1])
            fut_alloc = []
            avail = rem_count
            for w_obj, w_start, w_end in reversed(fut_wins):
                w_want = min(max(0, _safe_int(w_obj.get('count'), 0)), avail)
                if w_want > 0:
                    fut_alloc.append({
                        'kind': 'window',
                        'window': copy.deepcopy(w_obj),
                        'window_label': f"{w_obj.get('start_time', '')}–{w_obj.get('end_time', '')}",
                        'count': w_want,
                        'min_count': max(0, _safe_int(w_obj.get('min_count'), 0)),
                        'window_start': w_start,
                        'window_end': w_end,
                    })
                    avail -= w_want
            fut_alloc.reverse()
            segs_out = []
            if avail > 0:
                segs_out.append({
                    'kind': 'immediate',
                    'count': avail,
                    'min_count': 0,
                    'window_label': '',
                    'window': None,
                    'window_start': None,
                    'window_end': None,
                })
            segs_out.extend(fut_alloc)
            if segs_out:
                return segs_out
    return None


def _build_segment_progress(segments):
    """Snapshot per-segment targets and counts for pause/resume/adjust continuity."""
    out = []
    for seg in segments or ():
        if not isinstance(seg, dict):
            continue
        out.append({
            'kind': str(seg.get('kind') or 'immediate'),
            'window_label': str(seg.get('window_label') or ''),
            'count': int(seg.get('count') or 0),
            'min_count': max(0, _safe_int(seg.get('min_count'), 0)),
            'sent': max(0, _safe_int(seg.get('sent'), 0)),
            'window': copy.deepcopy(seg.get('window')) if isinstance(seg.get('window'), dict) else None,
        })
    return out


class RiskHaltError(RuntimeError):
    """Raised when Telegram rate limits, bans, restrictions or uncertain state occur."""


def target_key(account, chat):
    """Build normalized ledger key combining account name and peer id."""
    return f'{str(account or "").strip()}::{str(chat or "").strip().lstrip("#")}'


def _tasks_file(base_dir=None):
    return (base_dir / 'data' / 'messager.json') if base_dir is not None else TASKS_PATH


def _state_file(base_dir=None):
    return (base_dir / 'data' / 'messager-state.json') if base_dir is not None else STATE_PATH


def _run_lock_file(base_dir=None):
    return _root_dir(base_dir) / 'data' / 'locks' / 'messager-run.lock'


def _account_run_lock_file(account, base_dir=None):
    raw = str(account or '').strip()
    if raw == CLEANUP_SLOT:
        slug = 'cleanup'
    else:
        try:
            slug = safe_name(raw).casefold()
        except ValueError:
            slug = hashlib.sha1(raw.encode('utf-8')).hexdigest()[:12]
    return _root_dir(base_dir) / 'data' / 'locks' / f'messager-run-{slug}.lock'


def _root_dir(base_dir=None):
    return Path(base_dir) if base_dir is not None else BASE_DIR


# 由 core.messager_corpus 与 core.messager_schedule 拆出，以下薄包装保留 100% 导出与测试 mock 兼容性
from .messager_schedule import (
    _safe_int,
    _strict_int,
    _hhmm_to_minutes,
    _minutes_to_hhmm,
    _window_segments_24h,
    windows_overlap,
    _win_schedule_mode,
    iter_scheduled_windows,
    iter_daily_windows,
    resolve_next_window_anchor,
    format_weekdays_label,
    _parse_weekdays,
    _reservation_trigger_offset_seconds,
    normalize_scheme_reservation,
    resolve_task_stop_dt,
    resolve_reservation_stop_dt,
    resolve_next_scheme_reservation,
    _max_messages_for_duration,
    estimate_segment_seconds,
    forbidden_checkin_band,
    window_checkin_gap_minutes,
    checkin_schedule_info,
    parse_messages,
    _parse_int,
    _parse_hhmm,
    _elapsed_sec,
    compute_window_bounds,
    active_window_for_now,
    MessageDeck,
    _intra_delay,
    compute_next_delay,
)
from .messager_corpus import (
    _corpus_txt_dir as _raw_corpus_txt_dir,
    _corpus_index_path as _raw_corpus_index_path,
    _corpus_file_path as _raw_corpus_file_path,
    _decode_txt_bytes,
    _load_corpus_index_locked as _raw_load_corpus_index_locked,
    _save_corpus_index_locked as _raw_save_corpus_index_locked,
)


def load_local_corpus(base_dir=None):
    return _corpus_mod.load_local_corpus(
        base_dir=base_dir if base_dir is not None else BASE_DIR,
        local_corpus_file=LOCAL_CORPUS_FILE,
        max_msg_len=MAX_MESSAGE_LENGTH,
    )


def _corpus_txt_dir(base_dir=None):
    return _raw_corpus_txt_dir(base_dir if base_dir is not None else BASE_DIR)


def _corpus_index_path(base_dir=None):
    return _raw_corpus_index_path(base_dir if base_dir is not None else BASE_DIR)


def _corpus_file_path(file_id, base_dir=None):
    return _raw_corpus_file_path(file_id, base_dir if base_dir is not None else BASE_DIR)


def _load_corpus_index_locked(base_dir=None):
    return _raw_load_corpus_index_locked(base_dir if base_dir is not None else BASE_DIR)


def _save_corpus_index_locked(items, base_dir=None):
    return _raw_save_corpus_index_locked(items, base_dir if base_dir is not None else BASE_DIR)


def list_corpus_files(base_dir=None):
    return _corpus_mod.list_corpus_files(base_dir=base_dir if base_dir is not None else BASE_DIR)


def save_corpus_txt_file(filename, raw_bytes, *, name=None, base_dir=None):
    return _corpus_mod.save_corpus_txt_file(
        filename,
        raw_bytes,
        name=name,
        base_dir=base_dir if base_dir is not None else BASE_DIR,
        max_bytes=MAX_CORPUS_FILE_BYTES,
        max_lines=MAX_CORPUS_FILE_LINES,
        max_files=MAX_CORPUS_FILES,
        max_msg_len=MAX_MESSAGE_LENGTH,
    )


def read_corpus_txt_lines(file_id, base_dir=None, *, limit=None):
    return _corpus_mod.read_corpus_txt_lines(
        file_id,
        base_dir=base_dir if base_dir is not None else BASE_DIR,
        limit=limit,
        max_msg_len=MAX_MESSAGE_LENGTH,
    )


def rename_corpus_txt_file(file_id, new_name, base_dir=None):
    return _corpus_mod.rename_corpus_txt_file(
        file_id,
        new_name,
        base_dir=base_dir if base_dir is not None else BASE_DIR,
    )


def delete_corpus_txt_file(file_id, base_dir=None):
    return _corpus_mod.delete_corpus_txt_file(
        file_id,
        base_dir=base_dir if base_dir is not None else BASE_DIR,
    )


def resolve_task_messages(task, base_dir=None):
    return _corpus_mod.resolve_task_messages(
        task,
        base_dir=base_dir if base_dir is not None else BASE_DIR,
        max_msg_len=MAX_MESSAGE_LENGTH,
    )


def estimate_scheme_completion(task, start_dt=None, *, cfg=None, next_reservation=None, roll_ended_windows=False):
    return _schedule_mod.estimate_scheme_completion(
        task,
        start_dt=start_dt,
        cfg=cfg,
        next_reservation=next_reservation,
        roll_ended_windows=roll_ended_windows,
        now_fn=local_now,
    )


def compute_upcoming_reservations(tasks, runtime_state=None, now_dt=None, cfg=None):
    return _schedule_mod.compute_upcoming_reservations(
        tasks,
        runtime_state=runtime_state,
        now_dt=now_dt,
        cfg=cfg,
        now_fn=local_now,
    )


def _read_schedule_runtime(base_dir=None):
    return _schedule_mod._read_schedule_runtime(base_dir=base_dir)


def checkin_buffer_wait_seconds(cfg, now_dt=None, *, triggered_by_checkin=False, base_dir=None):
    return _schedule_mod.checkin_buffer_wait_seconds(
        cfg,
        now_dt=now_dt,
        triggered_by_checkin=triggered_by_checkin,
        base_dir=base_dir,
        now_fn=local_now,
    )


_TASKS_CACHE_LOCK = threading.RLock()
_TASKS_CACHE = OrderedDict()
_MAX_TASKS_CACHE_ENTRIES = 8


def _invalidate_tasks_cache(path):
    key = str(Path(path).resolve())
    with _TASKS_CACHE_LOCK:
        _TASKS_CACHE.pop(key, None)


def validate_messager_task(raw, cfg=None, *, now_dt=None, for_start=False, require_id=False, ignore_checkin_buffer=False, allow_manual_checkin_gap=False, allow_scheme_checkin_gap=False, ignore_windows=False, roll_ended_windows=False, base_dir=None):
    """Validate and normalize a group messager configuration payload."""
    if not isinstance(raw, dict):
        raise ValueError('发言任务配置必须是对象')
    task_id = str(raw.get('id') or '').strip()
    if require_id and not task_id:
        raise ValueError('任务预设缺少 id')
    if not task_id:
        task_id = uuid.uuid4().hex[:12]

    account = str(raw.get('account') or '').strip()
    if not account:
        raise ValueError('请选择发送账号')
    configured_accounts = [a.get('name') for a in (cfg or {}).get('accounts', []) if isinstance(a, dict)]
    if for_start or configured_accounts:
        if account not in configured_accounts:
            raise ValueError(f'账号「{account}」不在当前已保存配置中')

    chat = str(raw.get('chat') or '').strip().lstrip('#')
    if not _CHAT_RE.fullmatch(chat):
        raise ValueError('请输入有效的数字会话 ID 或 @用户名')
    title = clean_title(raw.get('title') or '')[:120]
    folder = str(raw.get('folder') or '').strip()[:64]
    is_forum = bool(raw.get('is_forum'))
    raw_topic = str(raw.get('topic') or '').strip()
    topic = clean_title(raw_topic) or raw_topic
    topic_id = str(raw.get('topic_id') or '').strip()
    if is_forum:
        if not topic or not (topic_id.isdigit() and int(topic_id) > 0):
            raise ValueError('论坛群必须先识别并选择具体发送话题')
    elif not topic:
        topic_id = ''
    elif topic_id and not (topic_id.isdigit() and int(topic_id) > 0):
        raise ValueError('topic_id 必须是正整数字符串')

    raw_cf = str(raw.get('corpus_file') or '').strip()
    if raw_cf:
        if not CORPUS_FILE_ID_RE.fullmatch(raw_cf):
            raise ValueError('语料 TXT 文件标识无效')
        cf_count = _corpus_mod.stat_corpus_txt_file(raw_cf, base_dir=base_dir)
        if cf_count <= 0:
            raise ValueError('所选语料 TXT 文件内容为空，请重新上传或切换')
        if cf_count > MAX_CORPUS_FILE_LINES:
            raise ValueError(f'语料 TXT 最多允许 {MAX_CORPUS_FILE_LINES} 条发言')
        cf_entry = next((it for it in list_corpus_files(base_dir=base_dir) if it.get('id') == raw_cf), None)
        corpus_file = raw_cf
        corpus_file_name = (cf_entry.get('name') if cf_entry else '') or clean_title(str(raw.get('corpus_file_name') or raw_cf))[:60] or raw_cf
        corpus_file_count = cf_count
        messages = []
    else:
        corpus_file = ''
        corpus_file_name = ''
        corpus_file_count = 0
        messages = parse_messages(raw.get('messages', []))
    order = str(raw.get('order') or 'random').strip()
    if order not in ('random', 'sequential'):
        raise ValueError('内容发送顺序只能为 random（随机洗牌）或 sequential（按顺序）')

    raw_mode = raw.get('mode')
    if raw_mode is not None and str(raw_mode).strip() not in ('interval', 'window'):
        raise ValueError('发送模式只能为 interval（分批间隔）或 window（指定时间段）')
    if 'windows_enabled' in raw and raw.get('windows_enabled') is not None:
        if not isinstance(raw.get('windows_enabled'), bool):
            raise ValueError('windows_enabled 必须是布尔值')
        windows_enabled = bool(raw.get('windows_enabled'))
    else:
        windows_enabled = str(raw_mode or 'interval').strip() == 'window'
    mode = 'window' if windows_enabled else 'interval'

    total_count = _parse_int(raw.get('total_count'), '总发送条数', 1, MAX_TOTAL_COUNT)

    raw_lo = raw.get('interval_min_seconds', DEFAULT_INTERVAL_MIN)
    if raw_lo is None or raw_lo == '':
        raw_lo = DEFAULT_INTERVAL_MIN
    if isinstance(raw_lo, bool):
        raise ValueError('句间最小间隔必须是整数（秒）')
    try:
        lo = int(raw_lo)
    except (TypeError, ValueError) as error:
        raise ValueError('句间最小间隔必须是整数（秒）') from error
    if lo < MIN_INTERVAL_SECONDS:
        raise ValueError(f'为避免触发风控，句间最小间隔不能低于 {MIN_INTERVAL_SECONDS} 秒（当前 {lo} 秒）')
    if lo > MAX_INTERVAL_SECONDS:
        raise ValueError(f'句间最小间隔不能超过 {MAX_INTERVAL_SECONDS} 秒')

    if 'interval_max_seconds' in raw and raw.get('interval_max_seconds') not in (None, ''):
        raw_hi = raw.get('interval_max_seconds')
    elif 'interval_min_seconds' in raw and raw.get('interval_min_seconds') not in (None, ''):
        raw_hi = max(lo, DEFAULT_INTERVAL_MAX) if lo == DEFAULT_INTERVAL_MIN else lo
    else:
        raw_hi = max(lo, DEFAULT_INTERVAL_MAX)
    if isinstance(raw_hi, bool):
        raise ValueError('句间最大间隔必须是整数（秒）')
    try:
        hi = int(raw_hi)
    except (TypeError, ValueError) as error:
        raise ValueError('句间最大间隔必须是整数（秒）') from error
    if hi < lo:
        raise ValueError('句间最大间隔不能小于最小间隔')
    if hi > MAX_INTERVAL_SECONDS:
        raise ValueError(f'句间最大间隔不能超过 {MAX_INTERVAL_SECONDS} 秒')

    raw_batch = raw.get('batch_size')
    rest_every = _parse_int(raw.get('rest_every', 0), '阶段休息间隔条数', 0, MAX_REST_EVERY, default=0)
    if raw_batch is None or raw_batch == '':
        batch_size = min(MAX_BATCH_SIZE, rest_every) if rest_every > 0 else DEFAULT_BATCH_SIZE
    else:
        batch_size = _parse_int(raw_batch, '每批发送条数', 1, MAX_BATCH_SIZE)

    rest_min = _parse_int(
        raw.get('rest_min_seconds', DEFAULT_REST_MIN),
        '批间休息最短时长',
        REST_MIN_FLOOR,
        MAX_REST_SECONDS,
        default=DEFAULT_REST_MIN,
    )
    raw_rest_max = raw.get('rest_max_seconds')
    rest_max = (
        max(DEFAULT_REST_MAX, rest_min)
        if raw_rest_max is None or raw_rest_max == ''
        else _parse_int(raw_rest_max, '批间休息最长时长', REST_MIN_FLOOR, MAX_REST_SECONDS)
    )
    if rest_max < rest_min:
        raise ValueError('批间休息最长时长不能小于最短时长')

    raw_mpm_enabled = raw.get('max_per_minute_enabled')
    if raw_mpm_enabled is not None and not isinstance(raw_mpm_enabled, bool):
        raise ValueError('max_per_minute_enabled 必须是布尔值')
    raw_mpm = raw.get('max_per_minute')
    if raw_mpm_enabled is False:
        max_per_minute = 0
    elif raw_mpm_enabled is True:
        if raw_mpm is None or raw_mpm == '' or (not isinstance(raw_mpm, bool) and str(raw_mpm).strip() == '0') or raw_mpm == 0:
            raise ValueError(f'已开启每分钟发言上限，请填写 {MIN_MAX_PER_MINUTE} 到 {MAX_PER_MINUTE} 之间的整数')
        max_per_minute = _parse_int(raw_mpm, '每分钟最多发言条数', MIN_MAX_PER_MINUTE, MAX_PER_MINUTE)
    elif raw_mpm is None or raw_mpm == '' or (not isinstance(raw_mpm, bool) and str(raw_mpm).strip() == '0') or raw_mpm == 0:
        if isinstance(raw_mpm, bool):
            raise ValueError('每分钟最多发言条数必须是整数')
        max_per_minute = 0
    else:
        max_per_minute = _parse_int(raw_mpm, '每分钟最多发言条数', MIN_MAX_PER_MINUTE, MAX_PER_MINUTE)

    show_browser = raw.get('show_browser', True)
    if not isinstance(show_browser, bool):
        raise ValueError('show_browser 必须是布尔值')

    join_checkin = raw.get('join_checkin', False)
    if not isinstance(join_checkin, bool):
        raise ValueError('join_checkin 必须是布尔值')

    delete_after_enabled = raw.get('delete_after_enabled', False)
    if not isinstance(delete_after_enabled, bool):
        raise ValueError('delete_after_enabled 必须是布尔值')
    if delete_after_enabled:
        delete_after_seconds = _parse_int(
            raw.get('delete_after_seconds', DEFAULT_DELETE_AFTER_SECONDS),
            '发送后删除保留秒数',
            MIN_DELETE_AFTER_SECONDS,
            MAX_DELETE_AFTER_SECONDS,
            default=DEFAULT_DELETE_AFTER_SECONDS,
        )
    else:
        raw_del_sec = raw.get('delete_after_seconds')
        if raw_del_sec is None or raw_del_sec == '':
            delete_after_seconds = DEFAULT_DELETE_AFTER_SECONDS
        else:
            parsed_del = _safe_int(raw_del_sec, DEFAULT_DELETE_AFTER_SECONDS)
            delete_after_seconds = max(MIN_DELETE_AFTER_SECONDS, min(MAX_DELETE_AFTER_SECONDS, parsed_del))

    raw_daily_enabled = raw.get('daily_enabled', False)
    if not isinstance(raw_daily_enabled, bool):
        raise ValueError('daily_enabled 必须是布尔值')

    raw_windows = raw.get('windows')
    if raw_windows is not None and not isinstance(raw_windows, list):
        raise ValueError('时间段配置必须是数组')

    if raw_windows is None:
        raw_windows_list = [{
            'id': 'win-1',
            'start_time': raw.get('start_time', '20:00'),
            'end_time': raw.get('end_time', '22:00'),
            'count': total_count,
            'daily_enabled': raw_daily_enabled,
        }]
    else:
        raw_windows_list = raw_windows

    if windows_enabled and not raw_windows_list:
        raise ValueError('启用「每日 / 指定时间段定量发送」后请至少添加 1 个时间段')
    if len(raw_windows_list) > MAX_WINDOWS:
        raise ValueError(f'最多允许配置 {MAX_WINDOWS} 个时间段')

    windows = []
    seen_wids = set()
    for idx, item in enumerate(raw_windows_list, 1):
        if not isinstance(item, dict):
            raise ValueError(f'第 {idx} 个时间段配置必须是对象')
        wid = str(item.get('id') or '').strip() or f'win-{idx}'
        if wid in seen_wids:
            wid = f'win-{idx}-{uuid.uuid4().hex[:6]}'
        seen_wids.add(wid)
        raw_daily = item.get('daily_enabled', False)
        if not isinstance(raw_daily, bool):
            raise ValueError(f'第 {idx} 个时间段的 daily_enabled 必须是布尔值')
        raw_once = item.get('once_enabled', False)
        if not isinstance(raw_once, bool):
            raise ValueError(f'第 {idx} 个时间段的 once_enabled 必须是布尔值')
        raw_smode = item.get('schedule_mode')
        if raw_smode is not None:
            if not isinstance(raw_smode, str) or raw_smode.strip().lower() not in VALID_SCHEDULE_MODES:
                raise ValueError(f'第 {idx} 个时间段的 schedule_mode 无效（manual / once / daily）')
            smode = raw_smode.strip().lower()
        elif raw_daily:
            smode = 'daily'
        elif raw_once:
            smode = 'once'
        else:
            smode = 'manual'
        once_anchor = str(item.get('once_anchor_date') or '').strip()
        if once_anchor and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', once_anchor):
            once_anchor = ''
        raw_min = item.get('min_count')
        if isinstance(raw_min, bool):
            raise ValueError(f'第 {idx} 个时间段的最低发送条数必须是整数')
        if raw_min is None or raw_min == '' or raw_min == 0:
            w_min_count = 0
        else:
            w_min_count = _parse_int(raw_min, f'第 {idx} 个时间段的最低发送条数（不少于 X 条）', 1, MAX_TOTAL_COUNT)
        if windows_enabled:
            w_start = _parse_hhmm(item.get('start_time', '20:00'), f'第 {idx} 个时间段的开始时间')
            w_end = _parse_hhmm(item.get('end_time', '22:00'), f'第 {idx} 个时间段的结束时间')
            if w_start == w_end:
                raise ValueError(f'第 {idx} 个时间段的开始时间与结束时间不能相同')
            w_count = _parse_int(item.get('count', total_count), f'第 {idx} 个时间段的发送条数', 1, MAX_TOTAL_COUNT)
        else:
            s_cand = str(item.get('start_time') or '20:00').strip()
            e_cand = str(item.get('end_time') or '22:00').strip()
            w_start = s_cand if _HHMM_RE.fullmatch(s_cand) else '20:00'
            w_end = e_cand if _HHMM_RE.fullmatch(e_cand) else '22:00'
            w_count = max(1, min(total_count, _safe_int(item.get('count'), total_count)))
            w_min_count = min(w_count, w_min_count) if w_min_count > 0 else 0
        win_obj = {
            'id': wid,
            'start_time': w_start,
            'end_time': w_end,
            'count': w_count,
            'min_count': w_min_count,
            'schedule_mode': smode if windows_enabled else 'manual',
            'daily_enabled': bool(windows_enabled and smode == 'daily'),
            'once_enabled': bool(windows_enabled and smode == 'once'),
        }
        if win_obj['schedule_mode'] == 'manual' and item.get('auto_disabled'):
            win_obj['auto_disabled'] = True
        if win_obj['once_enabled'] and once_anchor:
            win_obj['once_anchor_date'] = once_anchor
        windows.append(win_obj)

    first_start = windows[0]['start_time'] if windows else str(raw.get('start_time') or '20:00')
    first_end = windows[0]['end_time'] if windows else str(raw.get('end_time') or '22:00')
    name = clean_title(raw.get('name') or '')[:80] or (title or chat)
    has_daily = bool(windows_enabled and any(w['schedule_mode'] == 'daily' for w in windows))
    has_once = bool(windows_enabled and any(w['schedule_mode'] == 'once' for w in windows))
    sch_info = checkin_schedule_info(cfg)
    eff_ignore_windows = bool(ignore_windows or raw.get('ignore_windows', False))
    raw_res_in = copy.deepcopy(raw.get('reservation')) if isinstance(raw.get('reservation'), dict) else None
    if raw.get('stop_time_enabled') is False:
        stop_t = ''
    elif 'stop_time' in raw:
        raw_stop_val = raw.get('stop_time')
        if raw_stop_val not in (None, '') and not isinstance(raw_stop_val, str):
            raise ValueError('每日最晚停止时间格式无效（HH:MM）')
        raw_stop = str(raw_stop_val or '').strip()
        stop_t = _parse_hhmm(raw_stop, '每日最晚停止时间') if raw_stop else ''
    elif isinstance(raw_res_in, dict):
        raw_stop_res = raw_res_in.get('stop_time')
        if raw_stop_res not in (None, '') and not isinstance(raw_stop_res, str):
            raise ValueError('每日最晚停止时间格式无效（HH:MM）')
        raw_stop = str(raw_stop_res or '').strip()
        stop_t = _parse_hhmm(raw_stop, '每日最晚停止时间') if raw_stop else ''
    else:
        stop_t = ''
    if isinstance(raw_res_in, dict):
        raw_res_in['stop_time'] = stop_t
    reservation = normalize_scheme_reservation(
        raw_res_in if isinstance(raw_res_in, dict) else raw.get('reservation'),
        sch_info=sch_info,
        allow_manual_checkin_gap=bool(allow_scheme_checkin_gap or eff_ignore_windows or ignore_checkin_buffer),
    )
    if stop_t and reservation.get('enabled'):
        res_st = str(reservation.get('start_time') or '').strip()
        res_et = str(reservation.get('end_time') or '').strip()
        if stop_t == res_st:
            raise ValueError('每日最晚停止时间不能与预约开始时间相同')
        st_m = _hhmm_to_minutes(res_st)
        et_m = _hhmm_to_minutes(res_et)
        stop_m = _hhmm_to_minutes(stop_t)
        if ((stop_m - st_m) % 1440) < ((et_m - st_m) % 1440):
            raise ValueError(f'每日最晚停止时间（{stop_t}）不能早于预约启动时间窗结束时间（{res_et}）')
    reservation['stop_time'] = stop_t
    result = {
        'id': task_id,
        'name': name,
        'account': account,
        'chat': chat,
        'title': title,
        'folder': folder,
        'is_forum': is_forum,
        'topic': topic,
        'topic_id': topic_id,
        'messages': messages,
        'corpus_file': corpus_file,
        'corpus_file_name': corpus_file_name,
        'corpus_file_count': corpus_file_count,
        'order': order,
        'mode': mode,
        'windows_enabled': windows_enabled,
        'windows': windows,
        'total_count': total_count,
        'interval_min_seconds': lo,
        'interval_max_seconds': hi,
        'batch_size': batch_size,
        'rest_every': rest_every,
        'rest_min_seconds': rest_min,
        'rest_max_seconds': rest_max,
        'start_time': first_start,
        'end_time': first_end,
        'stop_time': stop_t,
        'daily_enabled': has_daily,
        'once_enabled': has_once,
        'reservation': reservation,
        'has_reservation': bool(reservation['enabled'] or has_daily or has_once),
        'show_browser': show_browser,
        'join_checkin': bool(join_checkin),
        'delete_after_enabled': bool(delete_after_enabled),
        'delete_after_seconds': delete_after_seconds,
        'max_per_minute': max_per_minute,
    }

    if not windows_enabled:
        ref_now = (now_dt or local_now(cfg)) if for_start else None
        if for_start and not ignore_checkin_buffer and sch_info['enabled']:
            wait_sec = checkin_buffer_wait_seconds(cfg, now_dt=ref_now, base_dir=base_dir)
            if wait_sec > 0:
                raise ValueError(
                    f"当前处于每日定时签到（{sch_info['time']}）前后 {CHECKIN_BUFFER_MINUTES} 分钟保护期"
                    f"（请避开 {sch_info['avoid_start']}–{sch_info['avoid_end']}）"
                )
        return result, {
            'window_start': None,
            'window_end': None,
            'segments': [{'kind': 'immediate', 'count': total_count, 'min_count': 0, 'window_start': None, 'window_end': None}],
        }

    window_sum = sum(w['count'] for w in windows)
    if not (for_start and eff_ignore_windows):
        if window_sum > total_count:
            raise ValueError(
                f'各时间段设定发送条数合计（{window_sum} 条）不能超过按分批间隔定量发送的计划总条数（{total_count} 条）'
            )
        for idx in range(len(windows)):
            for jdx in range(idx + 1, len(windows)):
                w1, w2 = windows[idx], windows[jdx]
                if windows_overlap(w1['start_time'], w1['end_time'], w2['start_time'], w2['end_time']):
                    raise ValueError(
                        f"第 {idx + 1} 个时间段（{w1['start_time']}–{w1['end_time']}）与"
                        f"第 {jdx + 1} 个时间段（{w2['start_time']}–{w2['end_time']}）存在重叠，请调整"
                    )
        if sch_info['enabled']:
            for idx, w in enumerate(windows, 1):
                if allow_manual_checkin_gap and not for_start and w.get('schedule_mode') not in ('once', 'daily'):
                    continue
                gap = window_checkin_gap_minutes(w['start_time'], w['end_time'], sch_info['time'])
                if gap < CHECKIN_BUFFER_MINUTES:
                    prefix = f'第 {idx} 个' if len(windows) > 1 else '群聊发言'
                    raise ValueError(
                        f"当前已启用每日定时签到（{sch_info['time']}），{prefix}时间段"
                        f"（{w['start_time']}–{w['end_time']}）须与签到时间至少间隔 {CHECKIN_BUFFER_MINUTES} 分钟"
                        f"（当前相差 {gap} 分钟，请避开 {sch_info['avoid_start']}–{sch_info['avoid_end']}）"
                    )

        eff_min_gap = float(lo)
        for idx, w in enumerate(windows, 1):
            w_min = int(w.get('min_count') or 0)
            if w_min > 0 and w['count'] < w_min:
                raise ValueError(
                    f"时间段 {w['start_time']}–{w['end_time']} 设定条数（{w['count']} 条）"
                    f"不能少于其数量条件（不少于 {w_min} 条）"
                )
            total_window_sec, _, _ = compute_window_bounds(w['start_time'], w['end_time'], None)
            max_safe = _max_messages_for_duration(total_window_sec, eff_min_gap, max_per_minute)
            rate_desc = f'且每分钟上限 ≤{max_per_minute} 条' if max_per_minute > 0 else ''
            if w_min > 1 and (w_min > max_safe or (w_min - 1) * eff_min_gap > total_window_sec):
                raise ValueError(
                    f"时间段 {w['start_time']}–{w['end_time']} 在句间 ≥{lo} 秒间隔{rate_desc}下最多可发送 {max_safe} 条，"
                    f"无法满足「不少于 {w_min} 条」条件"
                )
            if w['count'] > 1 and (w['count'] > max_safe or (w['count'] - 1) * eff_min_gap > total_window_sec):
                raise ValueError(
                    f"时间段 {w['start_time']}–{w['end_time']} 在句间 ≥{lo} 秒间隔{rate_desc}下最多可发送 {max_safe} 条"
                    f"（当前设定 {w['count']} 条），请调整间隔/限速或减少该时段条数"
                )
    else:
        eff_min_gap = float(lo)

    if not for_start:
        return result, {'window_start': None, 'window_end': None, 'segments': []}

    ref_now = now_dt or local_now(cfg)
    if eff_ignore_windows:
        if sch_info['enabled'] and not ignore_checkin_buffer:
            wait_sec = checkin_buffer_wait_seconds(cfg, now_dt=ref_now, base_dir=base_dir)
            if wait_sec > 0:
                raise ValueError(
                    f"当前处于每日定时签到（{sch_info['time']}）前后 {CHECKIN_BUFFER_MINUTES} 分钟保护期"
                    f"（请避开 {sch_info['avoid_start']}–{sch_info['avoid_end']}）"
                )
        return result, {
            'window_start': None,
            'window_end': None,
            'segments': [{'kind': 'immediate', 'count': total_count, 'min_count': 0, 'window_start': None, 'window_end': None}],
        }

    immediate_count = total_count - window_sum
    segments = []
    if immediate_count > 0:
        if sch_info['enabled'] and not ignore_checkin_buffer:
            wait_sec = checkin_buffer_wait_seconds(cfg, now_dt=ref_now, base_dir=base_dir)
            if wait_sec > 0:
                raise ValueError(
                    f"当前处于每日定时签到（{sch_info['time']}）前后 {CHECKIN_BUFFER_MINUTES} 分钟保护期"
                    f"（请避开 {sch_info['avoid_start']}–{sch_info['avoid_end']}），暂无法立即发送剩余 {immediate_count} 条"
                )
        segments.append({'kind': 'immediate', 'count': immediate_count, 'min_count': 0, 'window_start': None, 'window_end': None})

    win_segments = []
    ended_errors = []
    for w in windows:
        w_min = int(w.get('min_count') or 0)
        win_label = f"{w['start_time']}–{w['end_time']}"
        try:
            _, active_start, active_end = compute_window_bounds(
                w['start_time'], w['end_time'], ref_now, roll_if_ended=roll_ended_windows,
            )
        except ValueError as err:
            if w_min > 0 or (len(windows) == 1 and immediate_count == 0):
                raise ValueError(
                    f"时间段（{win_label}）已结束，无法满足「不少于 {w_min} 条」数量条件" if w_min > 0 else str(err)
                ) from err
            ended_errors.append(str(err))
            continue
        effective_sec = _elapsed_sec(active_end, active_start)
        if effective_sec < 5:
            msg = f"当前时间段（{win_label}）剩余时间不足以开始发送"
            if w_min > 0:
                raise ValueError(f"时间段（{win_label}）剩余时间不足，无法满足「不少于 {w_min} 条」数量条件")
            if len(windows) == 1 and immediate_count == 0:
                raise ValueError(msg)
            ended_errors.append(msg)
            continue
        seg_count = w['count']
        max_rem = max(1, _max_messages_for_duration(effective_sec, eff_min_gap, max_per_minute))
        if seg_count > max_rem or (seg_count > 1 and (seg_count - 1) * eff_min_gap > effective_sec):
            if w_min > 0 and max_rem < w_min:
                raise ValueError(
                    f"时间段（{win_label}）剩余有效时间仅够发送 {max_rem} 条，无法满足「不少于 {w_min} 条」条件"
                )
            seg_count = min(seg_count, max_rem)
        win_segments.append({
            'kind': 'window',
            'window': w,
            'window_label': win_label,
            'count': seg_count,
            'min_count': w_min,
            'window_start': active_start,
            'window_end': active_end,
        })
    win_segments.sort(key=lambda seg: seg['window_start'])
    segments.extend(win_segments)
    if not segments:
        raise ValueError(ended_errors[0] if ended_errors else '今日设定的全部时间段均已结束，请调整时间段')
    first_win = win_segments[0] if win_segments else None
    return result, {
        'window_start': first_win['window_start'] if first_win else None,
        'window_end': first_win['window_end'] if first_win else None,
        'segments': segments,
    }




def load_tasks(cfg=None, base_dir=None, *, copy_result=True):
    path = _tasks_file(base_dir)
    if not path.exists():
        return []
    try:
        st = path.stat()
        sig = (st.st_mtime_ns, st.st_size)
        cache_key = str(path.resolve())
    except OSError:
        sig = None
        cache_key = None
    if sig is not None and cache_key is not None:
        with _TASKS_CACHE_LOCK:
            cached = _TASKS_CACHE.get(cache_key)
            if cached is not None and cached[0] == sig:
                _TASKS_CACHE.move_to_end(cache_key)
                return copy.deepcopy(cached[1]) if copy_result else cached[1]
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    raw_tasks = data.get('tasks') if isinstance(data, dict) else data
    if not isinstance(raw_tasks, list):
        return []
    out = []
    for item in raw_tasks:
        if not isinstance(item, dict):
            continue
        if not str(item.get('stop_time') or '').strip():
            res = item.get('reservation')
            if isinstance(res, dict):
                res_stop = str(res.get('stop_time') or '').strip()
                if res_stop:
                    item = {**item, 'stop_time': res_stop}
        out.append(item)
    if sig is not None and cache_key is not None:
        with _TASKS_CACHE_LOCK:
            _TASKS_CACHE[cache_key] = (sig, out)
            _TASKS_CACHE.move_to_end(cache_key)
            while len(_TASKS_CACHE) > _MAX_TASKS_CACHE_ENTRIES:
                _TASKS_CACHE.popitem(last=False)
    return copy.deepcopy(out) if copy_result else out


def save_tasks_file(tasks, base_dir=None):
    path = _tasks_file(base_dir)
    atomic_write(path, json.dumps({'tasks': tasks}, ensure_ascii=False, indent=2))
    _invalidate_tasks_cache(path)


def default_account_run(account=''):
    return {
        'run_id': None,
        'account': str(account or ''),
        'status': 'idle',
        'phase': '',
        'task': None,
        'sent_count': 0,
        'total_count': 0,
        'deleted_count': 0,
        'started_at': None,
        'ended_at': None,
        'next_send_at': None,
        'stop_reason': '',
        'risk_error': '',
        'hard_stop_ts': None,
        'hard_stop_time': '',
        'hard_stop_at': '',
        'stopped_by_cutoff': False,
        'auto_resume_blocked': False,
        'scheduled_run': False,
        'quota_date': '',
        'window_constrained': False,
        'recoverable_failure': False,
        'auto_retry_count': 0,
        'next_auto_retry_at': None,
        'unmet_conditions': [],
        'logs': [],
        'triggered_by_checkin': False,
        'cleanup_mode': False,
        'pause_requested': False,
        'sending_now': False,
        'sending_finished': False,
        'segment_progress': [],
    }


def default_runtime_state():
    return {
        'run_id': None,
        'status': 'idle',
        'phase': '',
        'task': None,
        'sent_count': 0,
        'total_count': 0,
        'deleted_count': 0,
        'started_at': None,
        'ended_at': None,
        'next_send_at': None,
        'stop_reason': '',
        'risk_error': '',
        'hard_stop_time': '',
        'hard_stop_at': '',
        'stopped_by_cutoff': False,
        'auto_resume_blocked': False,
        'recoverable_failure': False,
        'auto_retry_count': 0,
        'next_auto_retry_at': None,
        'unmet_conditions': [],
        'logs': [],
        'primary_account': '',
        'runs': {},
        'pending_deletes': [],
        'last_sent_by_account': {},
        'last_sent_by_target': {},
        'daily_counts': {},
        'task_daily_counts': {},
        'daily_runs': {},
        'recent_sent_texts': {},
        'recent_send_timestamps': {},
        'task_cursors': {},
    }


def _normalize_pending_deletes(raw_list):
    if not isinstance(raw_list, list):
        return []
    out = []
    seen_ids = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        mid = str(item.get('mid') or '').strip()
        text = str(item.get('text') or '')
        account = str(item.get('account') or '').strip()
        chat = str(item.get('chat') or '').strip().lstrip('#')
        if not (mid.isdigit() and int(mid) > 0 and text.strip() and account and chat):
            continue
        iid = str(item.get('id') or '').strip() or uuid.uuid4().hex[:12]
        if iid in seen_ids:
            continue
        seen_ids.add(iid)
        sent_ts = item.get('sent_ts')
        due_ts = item.get('due_ts')
        out.append({
            'id': iid,
            'mid': mid,
            'text': text,
            'sent_ts': float(sent_ts) if isinstance(sent_ts, (int, float)) else 0.0,
            'due_ts': float(due_ts) if isinstance(due_ts, (int, float)) else 0.0,
            'due_at': str(item.get('due_at') or ''),
            'run_id': str(item.get('run_id') or ''),
            'account': account,
            'chat': chat,
            'title': str(item.get('title') or ''),
            'folder': str(item.get('folder') or ''),
            'is_forum': bool(item.get('is_forum')),
            'topic': str(item.get('topic') or ''),
            'topic_id': str(item.get('topic_id') or ''),
            'index': _safe_int(item.get('index'), 0),
            'attempts': max(0, _safe_int(item.get('attempts'), 0)),
            'deferred_attempts': max(0, _safe_int(item.get('deferred_attempts'), 0)),
            'last_attempt_ts': float(item.get('last_attempt_ts') or 0.0) if isinstance(item.get('last_attempt_ts'), (int, float)) else 0.0,
        })
    return out


def _normalize_ledger(raw, today_str=None):
    acc_map = raw.get('last_sent_by_account')
    tgt_map = raw.get('last_sent_by_target')
    daily_map = raw.get('daily_counts')
    task_daily_map = raw.get('task_daily_counts')
    runs_map = raw.get('daily_runs')
    recent_map = raw.get('recent_sent_texts')
    recent_ts_map = raw.get('recent_send_timestamps')
    cursor_map = raw.get('task_cursors')
    clean_acc = {str(k): float(v) for k, v in acc_map.items() if isinstance(v, (int, float))} if isinstance(acc_map, dict) else {}
    clean_tgt = {str(k): float(v) for k, v in tgt_map.items() if isinstance(v, (int, float))} if isinstance(tgt_map, dict) else {}
    clean_daily = {}
    clean_task_daily = {}
    clean_runs = {}
    clean_recent = {}
    clean_recent_ts = {}
    clean_cursors = {}
    cutoff_str = None
    if today_str:
        try:
            cutoff_str = (datetime.strptime(today_str, '%Y-%m-%d') - timedelta(days=6)).strftime('%Y-%m-%d')
        except ValueError:
            cutoff_str = None
    for src, dst in ((daily_map, clean_daily), (task_daily_map, clean_task_daily)):
        if isinstance(src, dict):
            for day, counts in src.items():
                day_s = str(day)
                if cutoff_str and day_s < cutoff_str:
                    continue
                if isinstance(counts, dict):
                    day_clean = {str(k): int(v) for k, v in counts.items() if isinstance(v, (int, float)) and not isinstance(v, bool) and int(v) > 0}
                    if day_clean:
                        dst[day_s] = day_clean
    if isinstance(runs_map, dict):
        for tid, rec in runs_map.items():
            if not isinstance(rec, dict) or not isinstance(rec.get('last_date'), str):
                continue
            if cutoff_str and rec['last_date'] < cutoff_str:
                continue
            clean_runs[str(tid)] = dict(rec)
    if isinstance(recent_map, dict):
        for k, vals in recent_map.items():
            if isinstance(vals, list):
                cleaned_list = [str(x).strip() for x in vals if isinstance(x, str) and x.strip()]
                if cleaned_list:
                    clean_recent[str(k)] = cleaned_list[-MAX_RECENT_TEXTS:]
    if isinstance(recent_ts_map, dict):
        for k, vals in recent_ts_map.items():
            if isinstance(vals, list):
                cleaned_ts = sorted(
                    float(x) for x in vals
                    if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x)) and float(x) > 0.0
                )
                if cleaned_ts:
                    clean_recent_ts[str(k)] = cleaned_ts[-MAX_RECENT_SEND_TIMESTAMPS:]
    if isinstance(cursor_map, dict):
        for k, v in cursor_map.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and int(v) >= 0:
                clean_cursors[str(k)] = int(v)
    return {
        'pending_deletes': _normalize_pending_deletes(raw.get('pending_deletes')),
        'last_sent_by_account': clean_acc,
        'last_sent_by_target': clean_tgt,
        'daily_counts': clean_daily,
        'task_daily_counts': clean_task_daily,
        'daily_runs': clean_runs,
        'recent_sent_texts': clean_recent,
        'recent_send_timestamps': clean_recent_ts,
        'task_cursors': clean_cursors,
    }


async def _close_engine_safe(engine):
    if engine is None:
        return None
    cur = asyncio.current_task()
    if cur is not None and callable(getattr(cur, 'cancelling', None)) and cur.cancelling() > 0:
        t = asyncio.ensure_future(engine.close())
        while not t.done():
            try:
                await asyncio.shield(t)
            except asyncio.CancelledError:
                continue
        return t.result()
    return await engine.close()


def _try_lock_free(path):
    lock = FileLock(path)
    try:
        lock.acquire()
    except RuntimeError:
        return False
    else:
        lock.release()
        return True


def _is_run_lock_free(base_dir=None, account=None):
    if not _try_lock_free(_run_lock_file(base_dir)):
        return False
    if account:
        return _try_lock_free(_account_run_lock_file(account, base_dir))
    return True


def _normalize_run_entry(acc_key, raw):
    entry = default_account_run(acc_key)
    if isinstance(raw, dict):
        for key in entry:
            if key in raw and key != 'account':
                entry[key] = raw[key]
    if not isinstance(entry.get('logs'), list):
        entry['logs'] = []
    if not isinstance(entry.get('unmet_conditions'), list):
        entry['unmet_conditions'] = []
    if not isinstance(entry.get('segment_progress'), list):
        entry['segment_progress'] = []
    return entry


def load_runtime_state(base_dir=None, *, recover=True):
    path = _state_file(base_dir)
    base = default_runtime_state()
    if not path.exists():
        return base
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            return base
        state = {**base, **raw}
        ledger = _normalize_ledger(state)
        state.update(ledger)
        raw_runs = state.get('runs')
        runs = {}
        if isinstance(raw_runs, dict):
            for acc_k, rec in raw_runs.items():
                if isinstance(acc_k, str) and acc_k and isinstance(rec, dict):
                    runs[acc_k] = _normalize_run_entry(acc_k, rec)
        if not runs and state.get('run_id') and isinstance(state.get('task'), dict) and state['task'].get('account'):
            acc_k = str(state['task']['account'])
            runs[acc_k] = _normalize_run_entry(acc_k, state)
        state['runs'] = runs

        changed = False
        if recover:
            for acc_k, rec in runs.items():
                prev_st = rec.get('status')
                if prev_st in ACTIVE_STATUSES and _is_run_lock_free(base_dir=base_dir, account=acc_k):
                    was_user_paused = prev_st in {'paused', 'stopping'}
                    rec['status'] = 'interrupted'
                    rec['next_send_at'] = None
                    rec['pause_requested'] = False
                    rec['sending_now'] = False
                    if was_user_paused:
                        rec['auto_resume_blocked'] = True
                        rec['phase'] = '进程已重启，上次发言任务在暂停/停止状态下中断，未自动续发（可手动继续）'
                        rec['stop_reason'] = rec.get('stop_reason') or '重启前任务处于暂停或停止状态，未自动续发'
                    else:
                        rec['phase'] = '进程已重启，上次发言任务已中断，请核对后重新发起'
                        rec['stop_reason'] = rec.get('stop_reason') or '服务进程重启，未自动续发'
                    changed = True
            top_acc = ((state.get('task') or {}).get('account') if isinstance(state.get('task'), dict) else None) or None
            top_prev_st = state.get('status')
            if top_prev_st in ACTIVE_STATUSES and _is_run_lock_free(base_dir=base_dir, account=top_acc):
                was_top_paused = top_prev_st in {'paused', 'stopping'}
                state['status'] = 'interrupted'
                state['next_send_at'] = None
                if was_top_paused:
                    state['auto_resume_blocked'] = True
                    state['phase'] = '进程已重启，上次发言任务在暂停/停止状态下中断，未自动续发（可手动继续）'
                    state['stop_reason'] = state.get('stop_reason') or '重启前任务处于暂停或停止状态，未自动续发'
                else:
                    state['phase'] = '进程已重启，上次发言任务已中断，请核对后重新发起'
                    state['stop_reason'] = state.get('stop_reason') or '服务进程重启，未自动续发'
                changed = True
            if changed:
                atomic_write(path, json.dumps(state, ensure_ascii=False, indent=2))
        if not isinstance(state.get('logs'), list):
            state['logs'] = []
        return state
    except (OSError, ValueError) as err:
        log.warning('[群聊发言] 状态文件读取或解析异常，已安全回退为空状态：%s', err)
        if isinstance(err, ValueError) and path.is_file():
            try:
                corrupt_bak = path.with_name(f'messager-state.corrupt-{int(time.time())}.bak')
                shutil.copy2(path, corrupt_bak)
            except OSError:
                pass
        return base


def _default_engine_factory(account, cfg):
    from web_engine import WebEngine
    return WebEngine(account, cfg)


class MessagerService:
    """Background service managing per-account, rate-limited parallel group chat message runs."""

    def __init__(
        self,
        read_cfg,
        is_checkin_busy,
        *,
        is_account_busy=None,
        is_updating=None,
        base_dir=None,
        engine_factory=None,
        sleep_fn=asyncio.sleep,
        post_send_settle=1.2,
        pre_send_settle=None,
        rng=None,
        recover_on_init=True,
        auth_service=None,
    ):
        self._read_cfg = read_cfg
        self._raw_is_checkin_busy = is_checkin_busy
        self._raw_is_account_busy = is_account_busy
        self._raw_is_updating = is_updating
        self._checkin_yield_depth = 0
        self._is_checkin_busy = lambda: bool(self._checkin_yield_depth > 0 or self._raw_is_checkin_busy())
        self._is_account_busy = (lambda acc: bool(self._raw_is_account_busy(acc))) if callable(is_account_busy) else (lambda _acc: False)
        self._base_dir = base_dir
        self._engine_factory = engine_factory or _default_engine_factory
        self._sleep = sleep_fn
        self._post_send_settle = float(post_send_settle)
        if pre_send_settle is None:
            pre_send_settle = (0.8, 1.8) if (sleep_fn is asyncio.sleep and self._post_send_settle > 0) else (0.0, 0.0)
        self._pre_send_settle = (float(pre_send_settle[0]), float(pre_send_settle[1]))
        self._rng = rng or random
        self._lock = threading.RLock()
        self._loop = None
        self._ctxs = {}
        self._run_locks = {}
        self._pending_queues = {}
        self._loop_gates = weakref.WeakKeyDictionary()
        self._primary_account = ''
        self._sim_clock_offset = 0.0
        self._last_bg_cleanup_ts = 0.0
        self._recovered = bool(recover_on_init)
        self._recover_on_init = bool(recover_on_init)
        self._state = load_runtime_state(base_dir=base_dir, recover=recover_on_init)
        self._primary_account = str(self._state.get('primary_account') or '')
        self._state_mtime_ns = self._read_state_mtime_ns()
        self._deleted_pd_sigs = set()
        self._owned_pd_sigs = set()
        self._dismissed_run_ids = set()
        self._cfg_cache = None
        self.scheduler_active = False
        self.scheduler_error = ''
        self._auth = auth_service if auth_service is not None else MessagerAuthService(base_dir=self._base_dir)
        self._auth_skip_log_at = {}

    @property
    def auth_service(self):
        return self._auth

    def _assert_account_authorized_prelaunch(self, account, cfg):
        return self._auth.assert_prelaunch(account, cfg=cfg)

    def _log_auth_skip_throttled(self, prefix, account, key_id, reason):
        now_m = time.monotonic()
        t_key = f'{prefix}:{account}:{key_id}'
        with self._lock:
            prev = self._auth_skip_log_at.get(t_key, 0.0)
            if now_m - prev < 3600.0:
                return
            self._auth_skip_log_at[t_key] = now_m
        log.info('%s 跳过未授权账号「%s」：%s', prefix, account, reason)

    async def _verify_runtime_account_auth(self, engine, account, cfg):
        """Gate B: verify real Telegram UID from runtime engine (or test fixture cache) before opening chat."""
        real_uid = None
        source = 'runtime'
        if hasattr(engine, 'resolve_self_user_id'):
            real_uid = await engine.resolve_self_user_id(persist=True, retries=3)
            source = 'runtime:web'
        elif is_real_web_engine(engine, cfg):
            if hasattr(engine, 'current_user_peer'):
                real_uid = await engine.current_user_peer()
                source = 'runtime:peer'
        else:
            cached = read_account_uid_cache(account, base_dir=self._base_dir)
            if cached and cached.get('uid'):
                real_uid = cached['uid']
                source = 'cache_test'
            elif getattr(engine, '_self_peer', None):
                real_uid = getattr(engine, '_self_peer')
                source = 'fake:self_peer'
        return self._auth.check_runtime_uid(account, real_uid, source=source)

    def _ctx_for(self, account):
        key = str(account or '')
        with self._lock:
            ctx = self._ctxs.get(key)
            if ctx is None:
                ctx = {
                    'task': None,
                    'stop_requested': False,
                    'pause_requested': False,
                    'sending_now': False,
                    'sending_finished': False,
                    'cleanup_mode': False,
                    'triggered_by_checkin': False,
                    'scheduled_run': False,
                    'window_end_ts': None,
                    'segment_start_sent': 0,
                    'segment_end_sent': None,
                    'segment_min_count': 0,
                    'has_more_segments': False,
                    'task_ref': None,
                    'deck_ref': None,
                    'segments': None,
                    'cur_seg_idx': 0,
                    'cur_seg_sent': 0,
                    'sent_total': 0,
                    'planned_total': 0,
                    'adjusted_rev': 0,
                    'quota_date': None,
                    'hard_stop_ts': None,
                    'hard_stop_time': '',
                    'official_flood_hits': 0,
                    'send_error_hits': 0,
                }
                self._ctxs[key] = ctx
            return ctx

    def _get_loop_gate(self, loop):
        with self._lock:
            gate = self._loop_gates.get(loop)
            if gate is None:
                gate = {'cond': asyncio.Condition(), 'active': 0, 'launching': False}
                self._loop_gates[loop] = gate
            return gate

    def _max_concurrency(self, cfg=None):
        eff = cfg if isinstance(cfg, dict) else self._safe_cfg()
        return resolve_max_concurrency(eff)

    def _read_state_mtime_ns(self):
        try:
            return _state_file(self._base_dir).stat().st_mtime_ns
        except OSError:
            return None

    def _acquire_account_lock(self, account):
        key = str(account or '')
        with self._lock:
            if key in self._run_locks:
                return
            lock = FileLock(_account_run_lock_file(key, self._base_dir))
            try:
                lock.acquire()
            except RuntimeError as err:
                msg = '已有其他进程正在执行清理任务，请稍后重试' if key == CLEANUP_SLOT else f'账号「{key}」已有其他进程正在执行群聊发言，请稍后重试'
                raise RuntimeError(msg) from err
            self._run_locks[key] = lock

    def _release_account_lock(self, account):
        key = str(account or '')
        with self._lock:
            lock = self._run_locks.pop(key, None)
            if lock is not None:
                lock.release()

    def _release_all_run_locks(self):
        with self._lock:
            for key in list(self._run_locks):
                self._release_account_lock(key)

    def _is_account_active_locked(self, account):
        key = str(account or '')
        if not key:
            return False
        ctx = self._ctxs.get(key)
        if ctx and ctx.get('task') is not None and not ctx['task'].done():
            return True
        if key in self._run_locks:
            return True
        runs = self._state.get('runs') or {}
        slot = runs.get(key)
        if isinstance(slot, dict) and slot.get('status') in ACTIVE_STATUSES:
            if not self._recovered and _is_run_lock_free(base_dir=self._base_dir, account=key):
                return False
            return True
        return False

    def _cleanup_active_locked(self):
        cctx = self._ctxs.get(CLEANUP_SLOT)
        if cctx and cctx.get('task') is not None and not cctx['task'].done():
            return True
        if CLEANUP_SLOT in self._run_locks:
            return True
        runs = self._state.get('runs') or {}
        cslot = runs.get(CLEANUP_SLOT)
        if isinstance(cslot, dict) and cslot.get('status') in ACTIVE_STATUSES:
            if not self._recovered and _is_run_lock_free(base_dir=self._base_dir, account=CLEANUP_SLOT):
                return False
            return True
        return False

    def _any_active_locked(self):
        if any(ctx.get('task') is not None and not ctx['task'].done() for ctx in self._ctxs.values()):
            return True
        if self._run_locks:
            return True
        runs = self._state.get('runs') or {}
        for acc_k, r in runs.items():
            if isinstance(r, dict) and r.get('status') in ACTIVE_STATUSES:
                if not self._recovered and _is_run_lock_free(base_dir=self._base_dir, account=acc_k):
                    continue
                return True
        if self._state.get('status') in ACTIVE_STATUSES:
            top_acc = ((self._state.get('task') or {}).get('account') if isinstance(self._state.get('task'), dict) else None) or None
            if not self._recovered and _is_run_lock_free(base_dir=self._base_dir, account=top_acc):
                return False
            return True
        return False

    def _any_sending_locked(self):
        return any(bool(ctx.get('sending_now')) for ctx in self._ctxs.values())

    def _sync_primary_state_locked(self, preferred_account=None):
        runs = self._state.setdefault('runs', {})
        if preferred_account is not None and preferred_account in runs:
            self._primary_account = str(preferred_account)
        chosen_key = None
        if self._primary_account and isinstance(runs.get(self._primary_account), dict):
            if runs[self._primary_account].get('status') in ACTIVE_STATUSES:
                chosen_key = self._primary_account
        if chosen_key is None:
            active_keys = [k for k, v in runs.items() if isinstance(v, dict) and v.get('status') in ACTIVE_STATUSES]
            if active_keys:
                chosen_key = active_keys[-1]
        if chosen_key is None and self._primary_account and isinstance(runs.get(self._primary_account), dict):
            chosen_key = self._primary_account
        if chosen_key is None and runs:
            chosen_key = list(runs.keys())[-1]

        if chosen_key is not None:
            src = runs[chosen_key]
            self._primary_account = chosen_key
            self._state['primary_account'] = chosen_key
            for field in (
                'run_id', 'status', 'phase', 'task', 'sent_count', 'total_count',
                'started_at', 'ended_at', 'next_send_at', 'stop_reason', 'risk_error',
                'hard_stop_time', 'hard_stop_at', 'stopped_by_cutoff',
                'auto_resume_blocked', 'sending_finished',
                'recoverable_failure', 'auto_retry_count', 'next_auto_retry_at',
                'unmet_conditions', 'logs',
            ):
                self._state[field] = copy.deepcopy(src.get(field))
            if chosen_key != CLEANUP_SLOT and src.get('deleted_count') is not None:
                self._state['deleted_count'] = int(src.get('deleted_count') or 0)
        else:
            self._primary_account = ''
            self._state['primary_account'] = ''
            self._state.update(
                run_id=None,
                status='idle',
                phase='',
                task=None,
                sent_count=0,
                total_count=0,
                started_at=None,
                ended_at=None,
                next_send_at=None,
                stop_reason='',
                risk_error='',
                hard_stop_time='',
                hard_stop_at='',
                stopped_by_cutoff=False,
                auto_resume_blocked=False,
                sending_finished=False,
                recoverable_failure=False,
                auto_retry_count=0,
                next_auto_retry_at=None,
                unmet_conditions=[],
                logs=[],
            )

    @property
    def _task(self):
        with self._lock:
            if self._primary_account:
                p_task = (self._ctxs.get(self._primary_account) or {}).get('task')
                if p_task is not None and not p_task.done():
                    return p_task
            for ctx in self._ctxs.values():
                t = ctx.get('task')
                if t is not None and not t.done():
                    return t
            return None

    @property
    def _pending_queue(self):
        with self._lock:
            out = []
            for q in self._pending_queues.values():
                for item in q:
                    out.append((item[0], item[1]))
            return out

    def recover_stale_state(self):
        """Convert stale active runtime state left by an exited process into interrupted."""
        with self._lock:
            self._recovered = True
            runs = self._state.get('runs') or {}
            has_raw_active = (
                self._state.get('status') in ACTIVE_STATUSES
                or any(isinstance(r, dict) and r.get('status') in ACTIVE_STATUSES for r in runs.values())
            )
            if not self._run_locks and self._task is None and has_raw_active:
                self._state = load_runtime_state(base_dir=self._base_dir, recover=True)
                self._primary_account = str(self._state.get('primary_account') or '')
                self._state_mtime_ns = self._read_state_mtime_ns()

    def reload_from_disk(self):
        """Force reloading runtime state from disk when no local run is active."""
        with self._lock:
            if self._run_locks or self._task is not None or self._any_active_locked():
                return False
            self._pending_queues.clear()
            self._deleted_pd_sigs.clear()
            self._owned_pd_sigs.clear()
            self._dismissed_run_ids.clear()
            self._cfg_cache = None
            with _TASKS_CACHE_LOCK:
                _TASKS_CACHE.clear()
            try:
                _corpus_mod.invalidate_corpus_caches()
            except Exception:
                pass
            self._state = load_runtime_state(base_dir=self._base_dir, recover=True)
            self._primary_account = str(self._state.get('primary_account') or '')
            self._state_mtime_ns = self._read_state_mtime_ns()
            return True

    def _sync_external_state(self):
        """Reload messager-state.json when updated by an external scheduler/CLI process."""
        path = _state_file(self._base_dir)
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            return
        with self._lock:
            if mtime_ns == self._state_mtime_ns or self._run_locks or self._task is not None:
                return
            if self._any_active_locked():
                return
            disk_state = load_runtime_state(base_dir=self._base_dir, recover=True)
            self._state = disk_state
            self._primary_account = str(self._state.get('primary_account') or '')
            self._state_mtime_ns = self._read_state_mtime_ns()

    def _wall_ts(self):
        return time.time() + self._sim_clock_offset

    def _rate_clock_ts(self, cfg=None):
        eff_cfg = cfg if cfg is not None else self._safe_cfg()
        base_ts = local_now(eff_cfg).timestamp()
        if self._sleep is not asyncio.sleep:
            return base_ts + self._sim_clock_offset
        return base_ts

    async def _sleep_tracked(self, seconds):
        val = max(0.0, float(seconds))
        if self._sleep is not asyncio.sleep:
            self._sim_clock_offset += val
        await self._sleep(val)

    def _mark_deleted_pd_sig_locked(self, item):
        if not isinstance(item, dict):
            return
        sig = (str(item.get('id') or ''), str(item.get('mid') or ''))
        if not (sig[0] or sig[1]):
            return
        if len(self._deleted_pd_sigs) >= 2000:
            self._deleted_pd_sigs.clear()
        self._deleted_pd_sigs.add(sig)
        self._owned_pd_sigs.discard(sig)

    def _unmark_deleted_pd_sig_locked(self, item):
        if not isinstance(item, dict):
            return
        sig = (str(item.get('id') or ''), str(item.get('mid') or ''))
        self._deleted_pd_sigs.discard(sig)
        if sig[0] or sig[1]:
            if len(self._owned_pd_sigs) >= 2000:
                self._owned_pd_sigs.clear()
            self._owned_pd_sigs.add(sig)

    def _mark_dismissed_run_id_locked(self, slot_or_id):
        rid = str((slot_or_id.get('run_id') if isinstance(slot_or_id, dict) else slot_or_id) or '').strip()
        if not rid:
            return
        if len(self._dismissed_run_ids) >= 500:
            self._dismissed_run_ids.clear()
        self._dismissed_run_ids.add(rid)

    def _save_state(self):
        # 跨进程读写合并，防止多进程并发发言相互覆写待删队列、账本或限速滑窗
        path = _state_file(self._base_dir)
        lock_path = _root_dir(self._base_dir) / 'data' / 'locks' / 'messager-state.lock'
        lock = None
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock = FileLock(lock_path).acquire(timeout=5.0)
        except Exception:
            lock = None
        try:
            if path.is_file():
                try:
                    cur_mtime = path.stat().st_mtime_ns
                except OSError:
                    cur_mtime = 0
                prev_mtime = getattr(self, '_state_mtime_ns', None)
                if cur_mtime and cur_mtime != prev_mtime:
                    try:
                        disk_st = load_runtime_state(base_dir=self._base_dir, recover=False)
                        if isinstance(disk_st, dict):
                            own_active_runs = set(self._run_locks.keys()) | {
                                ak for ak, actx in self._ctxs.items()
                                if isinstance(actx, dict) and actx.get('task') is not None and not actx['task'].done()
                            }
                            dismissed_ids = getattr(self, '_dismissed_run_ids', set())
                            deleted_pd = getattr(self, '_deleted_pd_sigs', set())
                            owned_pd = getattr(self, '_owned_pd_sigs', set())
                            disk_runs = disk_st.get('runs')
                            if isinstance(disk_runs, dict):
                                cur_runs = self._state.setdefault('runs', {})
                                for rk, rv in disk_runs.items():
                                    if rk in own_active_runs or not isinstance(rv, dict):
                                        continue
                                    rid = str(rv.get('run_id') or '').strip()
                                    if rid and rid in dismissed_ids:
                                        continue
                                    cv = cur_runs.get(rk)
                                    if not isinstance(cv, dict):
                                        cur_runs[rk] = rv
                                    else:
                                        cur_rid = str(cv.get('run_id') or '').strip()
                                        disk_active = rv.get('status') in ACTIVE_STATUSES
                                        cur_active = cv.get('status') in ACTIVE_STATUSES
                                        disk_ts = str(rv.get('ended_at') or rv.get('started_at') or '')
                                        cur_ts = str(cv.get('ended_at') or cv.get('started_at') or '')
                                        if (disk_active and not cur_active) or (rid and rid != cur_rid and disk_ts >= cur_ts):
                                            cur_runs[rk] = rv
                            disk_pd = disk_st.get('pending_deletes')
                            if isinstance(disk_pd, list):
                                disk_pd_by_sig = {}
                                for x in disk_pd:
                                    if isinstance(x, dict):
                                        disk_pd_by_sig[(str(x.get('id') or ''), str(x.get('mid') or ''))] = x
                                raw_cur_pd = self._state.get('pending_deletes') or []
                                cur_pd = []
                                seen_pd = set()
                                for item in raw_cur_pd:
                                    if not isinstance(item, dict):
                                        continue
                                    sig = (str(item.get('id') or ''), str(item.get('mid') or ''))
                                    acc_it = str(item.get('account') or '')
                                    # 外部进程已清理且本进程未持有/未新建的待删条目不再复活
                                    if sig not in disk_pd_by_sig and sig not in owned_pd and acc_it not in own_active_runs:
                                        continue
                                    if sig not in seen_pd:
                                        merged_item = dict(item)
                                        disk_item = disk_pd_by_sig.get(sig)
                                        if isinstance(disk_item, dict):
                                            # 跨进程合并时保留更高的重试/退避进度，防止覆写外部进程的指数退避状态
                                            cur_lat = float(merged_item.get('last_attempt_ts') or 0.0)
                                            dsk_lat = float(disk_item.get('last_attempt_ts') or 0.0)
                                            if dsk_lat > cur_lat:
                                                merged_item = dict(disk_item)
                                            merged_item['attempts'] = max(int(item.get('attempts') or 0), int(disk_item.get('attempts') or 0))
                                            merged_item['deferred_attempts'] = max(int(item.get('deferred_attempts') or 0), int(disk_item.get('deferred_attempts') or 0))
                                            merged_item['last_attempt_ts'] = max(cur_lat, dsk_lat)
                                            merged_item['due_ts'] = max(float(item.get('due_ts') or 0.0), float(disk_item.get('due_ts') or 0.0))
                                        cur_pd.append(merged_item)
                                        seen_pd.add(sig)
                                for item in disk_pd:
                                    if isinstance(item, dict):
                                        sig = (str(item.get('id') or ''), str(item.get('mid') or ''))
                                        if sig not in seen_pd and sig not in deleted_pd:
                                            cur_pd.append(item)
                                            seen_pd.add(sig)
                                self._state['pending_deletes'] = cur_pd
                            disk_recent = disk_st.get('recent_sent_texts')
                            if isinstance(disk_recent, dict):
                                cur_recent = self._state.setdefault('recent_sent_texts', {})
                                for rtk, rtv in disk_recent.items():
                                    if isinstance(rtv, list):
                                        merged_r = list(dict.fromkeys([
                                            *(str(x) for x in rtv if isinstance(x, str) and x.strip()),
                                            *(str(x) for x in (cur_recent.get(rtk) or []) if isinstance(x, str) and x.strip()),
                                        ]))
                                        cur_recent[rtk] = merged_r[-MAX_RECENT_TEXTS:]
                            disk_cursors = disk_st.get('task_cursors')
                            if isinstance(disk_cursors, dict):
                                cur_cursors = self._state.setdefault('task_cursors', {})
                                for ck, cv in disk_cursors.items():
                                    if isinstance(cv, (int, float)) and not isinstance(cv, bool):
                                        cur_v = cur_cursors.get(ck, 0)
                                        cur_cursors[ck] = max(int(cur_v if isinstance(cur_v, (int, float)) and not isinstance(cur_v, bool) else 0), int(cv))
                            disk_ts = disk_st.get('recent_send_timestamps')
                            if isinstance(disk_ts, dict):
                                cur_ts = self._state.setdefault('recent_send_timestamps', {})
                                for tk, tv in disk_ts.items():
                                    if isinstance(tv, list):
                                        merged_ts = sorted({float(x) for x in [*(cur_ts.get(tk) or []), *tv] if isinstance(x, (int, float)) and not isinstance(x, bool)})
                                        cur_ts[tk] = merged_ts[-200:]
                            disk_dr = disk_st.get('daily_runs')
                            if isinstance(disk_dr, dict):
                                cur_dr = self._state.setdefault('daily_runs', {})
                                for dk, dv in disk_dr.items():
                                    if not isinstance(dv, dict):
                                        continue
                                    cv = cur_dr.get(dk)
                                    if not isinstance(cv, dict) or str(dv.get('last_date') or '') > str(cv.get('last_date') or ''):
                                        cur_dr[dk] = dv
                            for count_bucket in ('task_daily_counts', 'daily_counts'):
                                disk_cb = disk_st.get(count_bucket)
                                if isinstance(disk_cb, dict):
                                    cur_cb = self._state.setdefault(count_bucket, {})
                                    for day_k, day_v in disk_cb.items():
                                        if not isinstance(day_v, dict):
                                            continue
                                        target_day = cur_cb.setdefault(day_k, {})
                                        if not isinstance(target_day, dict):
                                            target_day = {}
                                            cur_cb[day_k] = target_day
                                        for item_k, item_v in day_v.items():
                                            if isinstance(item_v, (int, float)) and not isinstance(item_v, bool):
                                                cur_v = target_day.get(item_k, 0)
                                                target_day[item_k] = max(int(cur_v if isinstance(cur_v, (int, float)) and not isinstance(cur_v, bool) else 0), int(item_v))
                            for last_bucket in ('last_sent_by_account', 'last_sent_by_target'):
                                disk_lb = disk_st.get(last_bucket)
                                if isinstance(disk_lb, dict):
                                    cur_lb = self._state.setdefault(last_bucket, {})
                                    for lk, lv in disk_lb.items():
                                        if isinstance(lv, (int, float)) and not isinstance(lv, bool):
                                            cur_v = cur_lb.get(lk, 0.0)
                                            cur_lb[lk] = max(float(cur_v if isinstance(cur_v, (int, float)) and not isinstance(cur_v, bool) else 0.0), float(lv))
                    except Exception:
                        pass
            atomic_write(path, json.dumps(self._state, ensure_ascii=False, indent=2))
            self._state_mtime_ns = self._read_state_mtime_ns()
        finally:
            if lock is not None:
                try:
                    lock.release()
                except Exception:
                    pass

    def _ledger_copy(self, today_str=None):
        with self._lock:
            return copy.deepcopy(_normalize_ledger(self._state, today_str=today_str))

    def _minute_rate_wait_needed(self, account, chat, max_per_minute, now_ts=None, cfg=None):
        limit = _safe_int(max_per_minute, 0)
        if limit <= 0:
            return 0.0
        now_v = float(now_ts) if now_ts is not None else self._rate_clock_ts(cfg)
        tkey = target_key(account, chat)
        cutoff = now_v - RATE_LIMIT_WINDOW_SECONDS
        upper = now_v + 5.0
        with self._lock:
            raw_list = list((self._state.get('recent_send_timestamps') or {}).get(tkey) or ())
        active = sorted(
            float(ts) for ts in raw_list
            if isinstance(ts, (int, float)) and not isinstance(ts, bool) and cutoff < float(ts) <= upper
        )
        if len(active) < limit:
            return 0.0
        oldest_blocking = active[-limit]
        wait_sec = min(float(RATE_LIMIT_WINDOW_SECONDS) + 1.0, (oldest_blocking + RATE_LIMIT_WINDOW_SECONDS) - now_v + 0.05)
        return max(0.0, round(wait_sec, 2))

    def _cross_run_cooldown_needed(self, account, chat, now_ts, min_gap=MIN_INTERVAL_SECONDS):
        tkey = target_key(account, chat)
        with self._lock:
            acc_ts = float((self._state.get('last_sent_by_account') or {}).get(account) or 0.0)
            tgt_ts = float((self._state.get('last_sent_by_target') or {}).get(tkey) or 0.0)
        last_ts = max(acc_ts, tgt_ts)
        if last_ts <= 0:
            return 0.0
        elapsed = float(now_ts) - last_ts
        floor_sec = float(max(MIN_INTERVAL_SECONDS, min_gap))
        if 0.0 <= elapsed < floor_sec:
            return floor_sec - elapsed
        return 0.0

    def _record_sent_ledger(self, account, chat, cfg, task_id=None, *, quota_date=None, sent_text=None, cursor=None):
        now_dt = local_now(cfg)
        now_ts = now_dt.timestamp()
        rate_ts = self._rate_clock_ts(cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        quota_key = str(quota_date or today_str)
        tkey = target_key(account, chat)
        rkey = str(task_id or '').strip() or tkey
        with self._lock:
            ledger = _normalize_ledger(self._state, today_str=today_str)
            ledger['last_sent_by_account'][account] = now_ts
            ledger['last_sent_by_target'][tkey] = now_ts
            ts_bucket = ledger['recent_send_timestamps'].setdefault(tkey, [])
            ts_bucket.append(float(rate_ts))
            keep_floor = float(rate_ts) - 3600.0
            ts_bucket[:] = sorted(ts for ts in ts_bucket if ts >= keep_floor)[-MAX_RECENT_SEND_TIMESTAMPS:]
            day_bucket = ledger['daily_counts'].setdefault(today_str, {})
            day_bucket[tkey] = int(day_bucket.get(tkey) or 0) + 1
            if task_id:
                task_bucket = ledger['task_daily_counts'].setdefault(quota_key, {})
                task_bucket[str(task_id)] = int(task_bucket.get(str(task_id)) or 0) + 1
            clean_txt = str(sent_text or '').strip()
            if clean_txt:
                rec_bucket = ledger['recent_sent_texts'].setdefault(rkey, [])
                if rec_bucket and rec_bucket[-1] == clean_txt:
                    pass
                else:
                    rec_bucket.append(clean_txt)
                    if len(rec_bucket) > MAX_RECENT_TEXTS:
                        del rec_bucket[:-MAX_RECENT_TEXTS]
            if task_id and cursor is not None:
                ledger['task_cursors'][str(task_id)] = max(0, int(cursor))
            self._state.update(ledger)

    @property
    def active(self):
        with self._lock:
            return self._any_active_locked()

    def uses_account(self, name):
        target = str(name or '')
        if not target:
            return False
        with self._lock:
            if self._is_account_active_locked(target):
                return True
            if self._pending_queues.get(target):
                return True
            if self._cleanup_active_locked():
                if any(isinstance(it, dict) and it.get('account') == target for it in (self._state.get('pending_deletes') or [])):
                    return True
            return False

    def _slot_eta(self, slot, now_dt, eff_cfg, pending_deletes):
        st_val = slot.get('status', 'idle')
        task = slot.get('task') or {}
        sent_val = int(slot.get('sent_count') or 0)
        total_val = int(slot.get('total_count') or 0)
        est_finish_at = None
        est_rem_seconds = None
        if st_val in ACTIVE_STATUSES and isinstance(task, dict) and total_val > 0 and not slot.get('cleanup_mode'):
            rem_to_send = max(0, total_val - sent_val)
            if rem_to_send > 0:
                rem_task = copy.deepcopy(task)
                rem_task['total_count'] = rem_to_send
                rem_task['windows_enabled'] = False
                rem_eta = estimate_scheme_completion(rem_task, start_dt=now_dt, cfg=eff_cfg)
                if rem_eta:
                    est_finish_at = rem_eta['finish_at']
                    est_rem_seconds = rem_eta['total_seconds']
            elif task.get('delete_after_enabled'):
                acc_name = slot.get('account') or task.get('account') or ''
                pending = [it for it in (pending_deletes or []) if isinstance(it, dict) and (not acc_name or it.get('account') == acc_name)]
                if pending:
                    max_due_ts = max(float(it.get('due_ts') or 0.0) for it in pending)
                    wait_del = max(0.0, max_due_ts - self._wall_ts())
                    est_rem_seconds = int(round(wait_del))
                    est_finish_at = (now_dt + timedelta(seconds=wait_del)).isoformat(timespec='seconds')
        return est_finish_at, est_rem_seconds

    def _remaining_for_adjust_locked(self, slot, ctx, sent_val, total_val):
        """计算用于微调展示与提交基准的真实剩余条数（多段任务排除已作废前段配额）。"""
        if isinstance(ctx, dict):
            segs = ctx.get('segments')
            cur_idx = int(ctx.get('cur_seg_idx') or 0)
            cur_seg_sent = int(ctx.get('cur_seg_sent') or 0)
            if isinstance(segs, list) and segs and 0 <= cur_idx < len(segs):
                return max(0, int(segs[cur_idx].get('count') or 0) - cur_seg_sent) + sum(
                    max(0, int(s.get('count') or 0)) for s in segs[cur_idx + 1:]
                )
        sp_list = slot.get('segment_progress') if isinstance(slot, dict) else None
        if isinstance(sp_list, list) and sp_list:
            # 仅统计尚未结束或仍需继续发送的段
            return sum(max(0, int(s.get('count') or 0) - int(s.get('sent') or 0)) for s in sp_list if isinstance(s, dict))
        return max(0, int(total_val or 0) - int(sent_val or 0))

    def _summarize_slot_locked(self, slot, ctx, now_dt, eff_cfg, pending_deletes):
        task = slot.get('task') or {}
        st_val = slot.get('status', 'idle')
        acc_name = slot.get('account') or task.get('account') or ''
        live_in_proc = bool(ctx and ctx.get('task') and not ctx['task'].done())
        if (
            st_val in ACTIVE_STATUSES
            and not self._recover_on_init
            and not live_in_proc
            and _is_run_lock_free(base_dir=self._base_dir, account=acc_name or None)
        ):
            st_val = 'interrupted'
        sent_val = int(slot.get('sent_count') or 0)
        total_val = int(slot.get('total_count') or 0)
        has_corpus = bool(isinstance(task, dict) and (task.get('messages') or task.get('corpus_file')))
        can_continue = self._slot_can_continue(st_val, slot, sent_val, total_val, has_corpus)
        est_finish_at, est_rem_seconds = self._slot_eta(
            {**slot, 'status': st_val} if st_val != slot.get('status') else slot,
            now_dt, eff_cfg, pending_deletes,
        )
        acc_queue = self._pending_queues.get(acc_name) or []
        is_active = st_val in ACTIVE_STATUSES
        is_paused = (st_val == 'paused')
        cleanup_mode = bool((ctx.get('cleanup_mode') if ctx else slot.get('cleanup_mode')) and is_active)
        sending_now = bool((ctx.get('sending_now') if ctx else slot.get('sending_now')) and is_active)
        sending_finished = bool((ctx.get('sending_finished') if ctx else slot.get('sending_finished')) and is_active)
        can_adjust = bool(is_paused and not cleanup_mode and not sending_now and not sending_finished)
        adj_rem = self._remaining_for_adjust_locked(slot, ctx, sent_val, total_val) if (is_active and not cleanup_mode and not sending_finished) else 0
        slot_pending_cnt = sum(
            1 for it in (pending_deletes or ())
            if isinstance(it, dict) and (not acc_name or it.get('account') == acc_name)
        )
        stop_t_val = str((task.get('stop_time') if isinstance(task, dict) else '') or slot.get('hard_stop_time') or '').strip()
        return {
            'run_id': slot.get('run_id'),
            'account': acc_name,
            'active': is_active,
            'paused': is_paused,
            'pause_requested': bool((ctx.get('pause_requested') if ctx else slot.get('pause_requested')) and not is_paused),
            'cleanup_mode': cleanup_mode,
            'status': st_val,
            'phase': slot.get('phase', ''),
            'sending_now': sending_now,
            'sent_count': sent_val,
            'total_count': total_val,
            'can_continue': can_continue,
            'remaining_count': max(0, total_val - sent_val) if can_continue else 0,
            'can_adjust': can_adjust,
            'adjustable_remaining': adj_rem,
            'batch_size': int(task.get('batch_size') or DEFAULT_BATCH_SIZE),
            'interval_min_seconds': int(task.get('interval_min_seconds') or DEFAULT_INTERVAL_MIN),
            'interval_max_seconds': int(task.get('interval_max_seconds') or DEFAULT_INTERVAL_MAX),
            'rest_min_seconds': int(task.get('rest_min_seconds') or DEFAULT_REST_MIN),
            'rest_max_seconds': int(task.get('rest_max_seconds') or DEFAULT_REST_MAX),
            'max_per_minute': max(0, _safe_int(task.get('max_per_minute'), 0)),
            'show_browser': bool(task.get('show_browser', False)),
            'max_total_count': MAX_TOTAL_COUNT,
            'corpus_file': str(task.get('corpus_file') or ''),
            'corpus_file_name': str(task.get('corpus_file_name') or ''),
            'corpus_file_count': int(task.get('corpus_file_count') or 0),
            'deleted_count': int(slot.get('deleted_count') or 0),
            'pending_delete_count': slot_pending_cnt,
            'delete_after_enabled': bool(task.get('delete_after_enabled')),
            'delete_after_seconds': int(task.get('delete_after_seconds') or DEFAULT_DELETE_AFTER_SECONDS),
            'task_id': str(task.get('id') or ''),
            'task_name': task.get('name') or task.get('title') or task.get('chat', ''),
            'chat': task.get('chat', ''),
            'target_name': task.get('title') or task.get('chat', ''),
            'topic': task.get('topic', ''),
            'mode': task.get('mode', ''),
            'windows_enabled': bool(task.get('windows_enabled', task.get('mode') == 'window')),
            'daily_enabled': bool(task.get('daily_enabled')),
            'once_enabled': bool(task.get('once_enabled')),
            'triggered_by_checkin': bool(ctx.get('triggered_by_checkin') if ctx else slot.get('triggered_by_checkin')),
            'queued_count': len(acc_queue),
            'queued_ids': [it[0].get('id') for it in acc_queue if isinstance(it[0], dict) and it[0].get('id')],
            'estimated_finish_at': est_finish_at,
            'estimated_remaining_seconds': est_rem_seconds,
            'next_send_at': slot.get('next_send_at'),
            'started_at': slot.get('started_at'),
            'ended_at': slot.get('ended_at'),
            'stop_reason': slot.get('stop_reason', ''),
            'risk_error': slot.get('risk_error', ''),
            'stop_time': stop_t_val,
            'hard_stop_time': str(slot.get('hard_stop_time') or ''),
            'hard_stop_at': str(slot.get('hard_stop_at') or ''),
            'stopped_by_cutoff': bool(slot.get('stopped_by_cutoff', False)),
            'auto_resume_blocked': bool(slot.get('auto_resume_blocked', False)),
            'recoverable_failure': bool(slot.get('recoverable_failure', False)) if not is_active else False,
            'auto_retry_count': int(slot.get('auto_retry_count') or 0),
            'max_auto_retries': MAX_AUTO_RESUME_RETRIES,
            'next_auto_retry_at': slot.get('next_auto_retry_at') if not is_active else None,
            'unmet_conditions': list(slot.get('unmet_conditions') or []),
            'logs': list((slot.get('logs') or [])[-15:]),
        }

    @staticmethod
    def _slot_can_continue(st_val, slot_like, sent_val, total_val, has_corpus, *, ignore_cutoff=False):
        if not has_corpus or not isinstance(slot_like, dict):
            return False
        if not ignore_cutoff and slot_like.get('stopped_by_cutoff'):
            return False
        if total_val <= 0 or sent_val >= total_val:
            return False
        if st_val == 'stopped':
            return sent_val > 0
        if st_val in {'failed', 'interrupted'}:
            return sent_val >= 0
        return False

    @staticmethod
    def _is_finished_slot_sticky(slot_like, acc_name='', pending_deletes=()):
        if not isinstance(slot_like, dict):
            return False
        st = slot_like.get('status')
        if st in {'halted_risk', 'failed', 'interrupted'}:
            return True
        if slot_like.get('unmet_conditions'):
            return True
        if 'can_continue' in slot_like:
            if slot_like.get('can_continue'):
                return True
        else:
            task = slot_like.get('task')
            sent_v = int(slot_like.get('sent_count') or 0)
            total_v = int(slot_like.get('total_count') or 0)
            if (
                st == 'stopped'
                and not slot_like.get('stopped_by_cutoff')
                and isinstance(task, dict)
                and bool(task.get('messages') or task.get('corpus_file'))
                and 0 < sent_v < total_v
            ):
                return True
        if 'pending_delete_count' in slot_like:
            if int(slot_like.get('pending_delete_count') or 0) > 0:
                return True
        elif any(isinstance(it, dict) and (not acc_name or it.get('account') == acc_name) for it in (pending_deletes or ())):
            return True
        return False

    def _prune_finished_runs_locked(self, today_str, *, keep_recent_after=None, exclude_account=None, save=False):
        runs = self._state.get('runs')
        if not isinstance(runs, dict) or not runs:
            return False
        pending_deletes = list(self._state.get('pending_deletes') or [])
        changed = False
        for acc_k in list(runs.keys()):
            if exclude_account and acc_k == exclude_account:
                continue
            slot = runs.get(acc_k)
            if not isinstance(slot, dict) or slot.get('status') == 'idle':
                if isinstance(slot, dict):
                    self._mark_dismissed_run_id_locked(slot)
                runs.pop(acc_k, None)
                changed = True
                continue
            st = slot.get('status')
            if st in ACTIVE_STATUSES:
                continue
            if acc_k == CLEANUP_SLOT:
                self._mark_dismissed_run_id_locked(slot)
                runs.pop(acc_k, None)
                changed = True
                continue
            if self._is_finished_slot_sticky(slot, acc_k, pending_deletes):
                continue
            stamp = str(slot.get('ended_at') or slot.get('started_at') or '').strip()
            day_part = stamp[:10] if len(stamp) >= 10 else ''
            if today_str and day_part and day_part < today_str:
                self._mark_dismissed_run_id_locked(slot)
                runs.pop(acc_k, None)
                changed = True
                continue
            if keep_recent_after is not None:
                # Prune prior finished slots that ended before the current active batch/run started
                if not stamp or stamp < keep_recent_after:
                    self._mark_dismissed_run_id_locked(slot)
                    runs.pop(acc_k, None)
                    changed = True
        if changed and save:
            self._sync_primary_state_locked()
            self._save_state()
        return changed

    def _prune_finished_for_launch_locked(self, today_str, now_dt, acc_name, *, own_started_at=None):
        """Prune stale finished runs older than the earliest active/resumed wave origin."""
        anchors = [
            str(r.get('started_at') or '')
            for k, r in (self._state.get('runs') or {}).items()
            if k != acc_name and isinstance(r, dict) and r.get('status') in ACTIVE_STATUSES and r.get('started_at')
        ]
        if own_started_at:
            anchors.append(str(own_started_at))
        prune_cutoff = min(anchors) if anchors else now_dt.isoformat(timespec='seconds')
        return self._prune_finished_runs_locked(today_str, keep_recent_after=prune_cutoff, exclude_account=acc_name)

    def _build_runs_summary_locked(self, now_dt, eff_cfg):
        pending_deletes = list(self._state.get('pending_deletes') or [])
        today_str = now_dt.strftime('%Y-%m-%d')
        raw_runs = self._state.get('runs') or {}
        runs_summary = []
        for acc_k, slot in raw_runs.items():
            if not isinstance(slot, dict) or slot.get('status') == 'idle':
                continue
            if acc_k == CLEANUP_SLOT and slot.get('status') not in ACTIVE_STATUSES:
                continue
            runs_summary.append(self._summarize_slot_locked(slot, self._ctxs.get(acc_k), now_dt, eff_cfg, pending_deletes))
        active_list = sorted([r for r in runs_summary if r['active']], key=lambda r: r.get('started_at') or '', reverse=True)
        finished_list = sorted([r for r in runs_summary if not r['active']], key=lambda r: r.get('ended_at') or r.get('started_at') or '', reverse=True)
        if active_list:
            start_times = [str(r.get('started_at') or '') for r in active_list if r.get('started_at')]
            earliest_active = min(start_times) if start_times else ''
            kept_finished = []
            for r in finished_list:
                if self._is_finished_slot_sticky(r, r.get('account', ''), pending_deletes):
                    kept_finished.append(r)
                    continue
                stamp = str(r.get('ended_at') or r.get('started_at') or '').strip()
                day_part = stamp[:10] if len(stamp) >= 10 else ''
                if today_str and day_part and day_part < today_str:
                    continue
                if earliest_active and (not stamp or stamp < earliest_active):
                    continue
                kept_finished.append(r)
            finished_list = kept_finished
        else:
            finished_list = [
                r for r in finished_list
                if self._is_finished_slot_sticky(r, r.get('account', ''), pending_deletes)
                or not (today_str and len(str(r.get('ended_at') or r.get('started_at') or '')) >= 10 and str(r.get('ended_at') or r.get('started_at') or '')[:10] < today_str)
            ]
        return active_list + finished_list

    def summary(self, cfg=None):
        eff_cfg = cfg if cfg is not None else self._safe_cfg()
        self._sync_external_state()
        now_dt = local_now(eff_cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        with self._lock:
            s = self._state
            task = s.get('task') or {}
            tasks = load_tasks(eff_cfg, base_dir=self._base_dir, copy_result=False)
            task_daily = (s.get('task_daily_counts') or {}).get(today_str) or {}
            queued_ids = [
                item[0].get('id')
                for item in self._pending_queue
                if isinstance(item, tuple) and isinstance(item[0], dict) and item[0].get('id')
            ]
            reservations = compute_upcoming_reservations(tasks, s, now_dt=now_dt, cfg=eff_cfg)
            tasks_summary = []
            for t in tasks:
                if not isinstance(t, dict):
                    continue
                tid = str(t.get('id') or '')
                wins = t.get('windows') or []
                win_on = bool(t.get('windows_enabled', t.get('mode') == 'window'))
                try:
                    scheme_res = normalize_scheme_reservation(t.get('reservation'), allow_manual_checkin_gap=True)
                except (ValueError, TypeError) as err:
                    log.warning('[群聊发言] 预设「%s」预约字段异常，summary 已忽略预约信息：%s', tid, err)
                    scheme_res = {'enabled': False, 'schedule_mode': 'once', 'start_time': '', 'end_time': '', 'weekdays': [], 'random_start': True, 'stop_time': ''}
                has_once = bool(t.get('once_enabled') or (win_on and any(isinstance(w, dict) and _win_schedule_mode(w) == 'once' for w in wins)))
                has_daily = bool(
                    t.get('daily_enabled')
                    or (win_on and any(isinstance(w, dict) and _win_schedule_mode(w) == 'daily' for w in wins))
                    or (win_on and bool(t.get('join_checkin')) and not scheme_res.get('enabled') and bool(wins))
                )
                next_scheme_res = next(
                    (r for r in reservations if r['task_id'] == tid and r.get('kind') == 'scheme' and not r['expired']),
                    None,
                )
                next_res = next_scheme_res or next((r for r in reservations if r['task_id'] == tid and not r['expired']), None)
                eta_now = estimate_scheme_completion(t, start_dt=now_dt, cfg=eff_cfg)
                eta_res = estimate_scheme_completion(t, cfg=eff_cfg, next_reservation=next_scheme_res, roll_ended_windows=True) if next_scheme_res else None
                tasks_summary.append({
                    'id': tid,
                    'name': t.get('name') or t.get('title') or t.get('chat') or '',
                    'account': t.get('account', ''),
                    'chat': str(t.get('chat') or ''),
                    'title': t.get('title') or '',
                    'topic': t.get('topic') or '',
                    'is_forum': bool(t.get('is_forum')),
                    'total_count': int(t.get('total_count') or 0),
                    'today_sent': int(task_daily.get(tid) or 0) if tid else 0,
                    'join_checkin': bool(t.get('join_checkin')),
                    'daily_enabled': has_daily,
                    'once_enabled': has_once,
                    'stop_time': str(t.get('stop_time') or scheme_res.get('stop_time') or ''),
                    'reservation': scheme_res,
                    'has_reservation': bool(scheme_res.get('enabled') or has_daily or has_once),
                    'next_reservation': next_res,
                    'estimate': eta_res or eta_now,
                    'estimate_if_now': eta_now,
                    'windows_enabled': bool(t.get('windows_enabled', t.get('mode') == 'window')),
                    'batch_size': int(t.get('batch_size') or DEFAULT_BATCH_SIZE),
                    'interval_min_seconds': int(t.get('interval_min_seconds') or DEFAULT_INTERVAL_MIN),
                    'interval_max_seconds': int(t.get('interval_max_seconds') or DEFAULT_INTERVAL_MAX),
                    'rest_min_seconds': int(t.get('rest_min_seconds') or DEFAULT_REST_MIN),
                    'rest_max_seconds': int(t.get('rest_max_seconds') or DEFAULT_REST_MAX),
                    'max_per_minute': max(0, _safe_int(t.get('max_per_minute'), 0)),
                    'delete_after_enabled': bool(t.get('delete_after_enabled')),
                    'delete_after_seconds': int(t.get('delete_after_seconds') or DEFAULT_DELETE_AFTER_SECONDS),
                    'show_browser': bool(t.get('show_browser', True)),
                    'corpus_file': str(t.get('corpus_file') or ''),
                    'corpus_file_name': str(t.get('corpus_file_name') or ''),
                    'corpus_file_count': int(t.get('corpus_file_count') or 0),
                })

            pending_deletes = list(s.get('pending_deletes') or [])
            runs_summary = self._build_runs_summary_locked(now_dt, eff_cfg)

            active_runs = [r for r in runs_summary if r['active'] and r['account'] != CLEANUP_SLOT]
            active_accounts = [r['account'] for r in active_runs]
            primary_acc = self._primary_account or (task.get('account') if isinstance(task, dict) else '') or ''
            primary_ctx = self._ctxs.get(primary_acc) or {}
            st_val = s.get('status', 'idle')
            live_primary = bool(primary_ctx.get('task') and not primary_ctx['task'].done())
            if (
                st_val in ACTIVE_STATUSES
                and not self._recover_on_init
                and not live_primary
                and _is_run_lock_free(base_dir=self._base_dir, account=primary_acc or None)
            ):
                st_val = 'interrupted'
            sent_val = int(s.get('sent_count') or 0)
            total_val = int(s.get('total_count') or 0)
            has_primary_corpus = bool(isinstance(task, dict) and (task.get('messages') or task.get('corpus_file')))
            can_continue = self._slot_can_continue(st_val, s, sent_val, total_val, has_primary_corpus)
            any_active = bool(runs_summary and any(r['active'] for r in runs_summary)) or (not runs_summary and st_val in ACTIVE_STATUSES)
            est_finish_at, est_rem_seconds = self._slot_eta(
                {
                    'status': st_val, 'task': task, 'sent_count': sent_val, 'total_count': total_val,
                    'account': primary_acc, 'cleanup_mode': bool(primary_ctx.get('cleanup_mode')),
                },
                now_dt, eff_cfg, pending_deletes,
            )
            return {
                'run_id': s.get('run_id'),
                'active': any_active,
                'active_count': len(active_accounts) if active_accounts else (1 if any_active else 0),
                'active_accounts': active_accounts,
                'runs': runs_summary,
                'paused': st_val == 'paused',
                'pause_requested': bool(primary_ctx.get('pause_requested') and st_val != 'paused'),
                'cleanup_mode': bool(primary_ctx.get('cleanup_mode') or self._cleanup_active_locked()),
                'status': st_val,
                'phase': s.get('phase', ''),
                'sending_now': self._any_sending_locked(),
                'sent_count': sent_val,
                'total_count': total_val,
                'can_continue': can_continue,
                'remaining_count': max(0, total_val - sent_val) if can_continue else 0,
                'can_adjust': bool(st_val == 'paused' and not (primary_ctx.get('cleanup_mode') or self._cleanup_active_locked()) and not primary_ctx.get('sending_now') and not primary_ctx.get('sending_finished') and not s.get('sending_finished')),
                'adjustable_remaining': self._remaining_for_adjust_locked(
                    (self._state.get('runs') or {}).get(primary_acc) or s,
                    primary_ctx,
                    sent_val,
                    total_val,
                ) if (any_active and not (primary_ctx.get('cleanup_mode') or self._cleanup_active_locked()) and not primary_ctx.get('sending_finished') and not s.get('sending_finished')) else 0,
                'batch_size': int(task.get('batch_size') or DEFAULT_BATCH_SIZE) if isinstance(task, dict) else DEFAULT_BATCH_SIZE,
                'interval_min_seconds': int(task.get('interval_min_seconds') or DEFAULT_INTERVAL_MIN) if isinstance(task, dict) else DEFAULT_INTERVAL_MIN,
                'interval_max_seconds': int(task.get('interval_max_seconds') or DEFAULT_INTERVAL_MAX) if isinstance(task, dict) else DEFAULT_INTERVAL_MAX,
                'rest_min_seconds': int(task.get('rest_min_seconds') or DEFAULT_REST_MIN) if isinstance(task, dict) else DEFAULT_REST_MIN,
                'rest_max_seconds': int(task.get('rest_max_seconds') or DEFAULT_REST_MAX) if isinstance(task, dict) else DEFAULT_REST_MAX,
                'max_per_minute': max(0, _safe_int(task.get('max_per_minute'), 0)) if isinstance(task, dict) else 0,
                'show_browser': bool(task.get('show_browser', False)) if isinstance(task, dict) else False,
                'max_total_count': MAX_TOTAL_COUNT,
                'deleted_count': int(s.get('deleted_count') or 0),
                'pending_delete_count': len(pending_deletes),
                'delete_after_enabled': bool(task.get('delete_after_enabled')),
                'delete_after_seconds': int(task.get('delete_after_seconds') or DEFAULT_DELETE_AFTER_SECONDS),
                'task_id': str(task.get('id') or ''),
                'task_name': task.get('name') or task.get('title') or task.get('chat', ''),
                'account': task.get('account', ''),
                'chat': task.get('chat', ''),
                'target_name': task.get('title') or task.get('chat', ''),
                'topic': task.get('topic', ''),
                'mode': task.get('mode', ''),
                'windows_enabled': bool(task.get('windows_enabled', task.get('mode') == 'window')),
                'daily_enabled': bool(task.get('daily_enabled')),
                'once_enabled': bool(task.get('once_enabled')),
                'triggered_by_checkin': bool(primary_ctx.get('triggered_by_checkin')),
                'queued_count': len(self._pending_queue),
                'queued_ids': queued_ids,
                'tasks_summary': tasks_summary,
                'upcoming_reservations': [r for r in reservations if not r['expired']],
                'estimated_finish_at': est_finish_at,
                'estimated_remaining_seconds': est_rem_seconds,
                'next_send_at': s.get('next_send_at'),
                'started_at': s.get('started_at'),
                'ended_at': s.get('ended_at'),
                'stop_reason': s.get('stop_reason', ''),
                'risk_error': s.get('risk_error', ''),
                'stop_time': str((task.get('stop_time') if isinstance(task, dict) else '') or s.get('hard_stop_time') or ''),
                'hard_stop_time': str(s.get('hard_stop_time') or ''),
                'hard_stop_at': str(s.get('hard_stop_at') or ''),
                'stopped_by_cutoff': bool(s.get('stopped_by_cutoff', False)),
                'recoverable_failure': bool(s.get('recoverable_failure', False)) if st_val not in ACTIVE_STATUSES else False,
                'auto_retry_count': int(s.get('auto_retry_count') or 0),
                'max_auto_retries': MAX_AUTO_RESUME_RETRIES,
                'next_auto_retry_at': s.get('next_auto_retry_at') if st_val not in ACTIVE_STATUSES else None,
                'unmet_conditions': list(s.get('unmet_conditions') or []),
                'scheduler_active': self.scheduler_active,
                'auth_sig': self._build_auth_sig_locked(eff_cfg),
                'corpus_sig': self._build_corpus_sig(),
            }

    def _build_auth_sig_locked(self, eff_cfg):
        try:
            a = self._auth.get_status_summary(eff_cfg)
            rev = a.get('revocation') or {}
            acc_sig = ';'.join(
                f"{k}:{v.get('status','')}:{v.get('uid','')}:{int(bool(v.get('authorized')))}:{int(bool(v.get('logged_in')))}"
                for k, v in sorted((a.get('accounts') or {}).items())
            )
            return '|'.join([
                str(a.get('license_count', 0)),
                str(a.get('authorized_count', 0)),
                str(a.get('known_uid_count', 0)),
                str(rev.get('seq', 0)),
                str(int(bool(a.get('corrupted_license_file')))),
                str(int(bool(a.get('clock_rollback_detected')))),
                acc_sig,
            ])
        except Exception:
            return ''

    def _is_updating_now(self):
        if callable(self._raw_is_updating):
            try:
                if self._raw_is_updating():
                    return True
            except Exception:
                pass
        try:
            lock_file = _root_dir(self._base_dir) / 'data' / 'locks' / 'updater.lock'
            if lock_file.exists():
                probe = FileLock(lock_file)
                if probe.try_acquire():
                    probe.release()
                else:
                    return True
        except Exception:
            pass
        return False

    def _build_corpus_sig(self):
        try:
            files = list_corpus_files(self._base_dir)
            return '|'.join(
                f"{f.get('id','')}:{f.get('updated_at','')}:{f.get('line_count', f.get('count', 0))}:{f.get('name','')}"
                for f in files
            )
        except Exception:
            return ''

    def get_payload(self, cfg=None, *, include_local_corpus=True):
        eff_cfg = cfg if cfg is not None else self._safe_cfg()
        self._sync_external_state()
        now_dt = local_now(eff_cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        with self._lock:
            tasks = load_tasks(eff_cfg, base_dir=self._base_dir)
            daily_counts = (self._state.get('daily_counts') or {}).get(today_str) or {}
            today_task_counts = (self._state.get('task_daily_counts') or {}).get(today_str) or {}
            daily_runs = self._state.get('daily_runs') or {}
            upcoming_reservations = compute_upcoming_reservations(tasks, self._state, now_dt=now_dt, cfg=eff_cfg)
            state_copy = copy.deepcopy(self._state)
            primary_acc = self._primary_account or ((state_copy.get('task') or {}).get('account') if isinstance(state_copy.get('task'), dict) else '') or ''
            primary_ctx = self._ctxs.get(primary_acc) or {}
            state_copy['pause_requested'] = bool(primary_ctx.get('pause_requested') and state_copy.get('status') != 'paused')
            for acc_k, r in (state_copy.get('runs') or {}).items():
                if isinstance(r, dict):
                    c = self._ctxs.get(acc_k) or {}
                    r['pause_requested'] = bool(c.get('pause_requested') and r.get('status') != 'paused')
                    r['sending_now'] = bool(c.get('sending_now'))
            runs_summary = self._build_runs_summary_locked(now_dt, eff_cfg)
            return {
                'tasks': tasks,
                'state': state_copy,
                'runs': runs_summary,
                'today': today_str,
                'today_counts': copy.deepcopy(daily_counts),
                'today_task_counts': copy.deepcopy(today_task_counts),
                'daily_runs': copy.deepcopy(daily_runs),
                'upcoming_reservations': upcoming_reservations,
                'checkin_schedule': checkin_schedule_info(eff_cfg),
                'local_corpus': load_local_corpus(self._base_dir) if include_local_corpus else {'available': False, 'count': 0, 'categories': {}},
                'corpus_files': list_corpus_files(self._base_dir),
                'auth': self._auth.get_status_summary(eff_cfg),
                'scheduler': {'active': self.scheduler_active, 'error': self.scheduler_error},
                'guardrails': {
                    'min_interval_seconds': MIN_INTERVAL_SECONDS,
                    'max_interval_seconds': MAX_INTERVAL_SECONDS,
                    'default_interval_min': DEFAULT_INTERVAL_MIN,
                    'default_interval_max': DEFAULT_INTERVAL_MAX,
                    'max_total_count': MAX_TOTAL_COUNT,
                    'default_batch_size': DEFAULT_BATCH_SIZE,
                    'max_batch_size': MAX_BATCH_SIZE,
                    'rest_min_floor': REST_MIN_FLOOR,
                    'default_rest_min': DEFAULT_REST_MIN,
                    'default_rest_max': DEFAULT_REST_MAX,
                    'max_rest_seconds': MAX_REST_SECONDS,
                    'max_windows': MAX_WINDOWS,
                    'max_per_minute_limit': MAX_PER_MINUTE,
                    'rate_limit_window_seconds': int(RATE_LIMIT_WINDOW_SECONDS),
                    'checkin_buffer_minutes': CHECKIN_BUFFER_MINUTES,
                    'max_message_length': MAX_MESSAGE_LENGTH,
                    'max_messages_pool': MAX_MESSAGES_POOL,
                    'max_corpus_file_lines': MAX_CORPUS_FILE_LINES,
                    'max_corpus_file_bytes': MAX_CORPUS_FILE_BYTES,
                    'max_corpus_files': MAX_CORPUS_FILES,
                    'min_delete_after_seconds': MIN_DELETE_AFTER_SECONDS,
                    'max_delete_after_seconds': MAX_DELETE_AFTER_SECONDS,
                    'default_delete_after_seconds': DEFAULT_DELETE_AFTER_SECONDS,
                    'max_concurrency': self._max_concurrency(eff_cfg),
                },
            }

    def validate_checkin_schedule(self, cfg):
        """Reject check-in schedules that fall within +-30 min of scheduled (scheme/daily/once) windows or active windows."""
        info = checkin_schedule_info(cfg)
        if not info['enabled']:
            return
        with self._lock:
            tasks = load_tasks(cfg, base_dir=self._base_dir, copy_result=False)
            windows_to_check = []
            for t in tasks:
                label = t.get('name') or t.get('title') or t.get('chat') or '群聊发言方案'
                res = t.get('reservation')
                has_scheme_res = bool(isinstance(res, dict) and res.get('enabled'))
                if has_scheme_res and res.get('start_time') and res.get('end_time'):
                    windows_to_check.append((f'{label}（预约启动窗）', res['start_time'], res['end_time']))
                for w in iter_scheduled_windows(t, include_once=True, include_checkin_linked=not has_scheme_res):
                    windows_to_check.append((label, w['start_time'], w['end_time']))
            active_rt_tasks = []
            for slot in (self._state.get('runs') or {}).values():
                if isinstance(slot, dict) and slot.get('status') in ACTIVE_STATUSES and isinstance(slot.get('task'), dict):
                    active_rt_tasks.append(slot['task'])
            if not active_rt_tasks and self._state.get('status') in ACTIVE_STATUSES and isinstance(self._state.get('task'), dict):
                active_rt_tasks.append(self._state['task'])
            for rt_task in active_rt_tasks:
                label = rt_task.get('name') or rt_task.get('title') or rt_task.get('chat') or '当前活动发言'
                rt_wins = rt_task.get('windows')
                rt_enabled = rt_task.get('windows_enabled', rt_task.get('mode') == 'window')
                if rt_enabled and isinstance(rt_wins, list) and rt_wins:
                    for w in rt_wins:
                        if isinstance(w, dict) and w.get('start_time') and w.get('end_time'):
                            windows_to_check.append((label, w['start_time'], w['end_time']))
                elif rt_enabled and rt_task.get('start_time') and rt_task.get('end_time'):
                    windows_to_check.append((label, rt_task['start_time'], rt_task['end_time']))
        for label, raw_s, raw_e in windows_to_check:
            start_t = str(raw_s or '').strip()
            end_t = str(raw_e or '').strip()
            if not (_HHMM_RE.fullmatch(start_t) and _HHMM_RE.fullmatch(end_t)):
                continue
            gap = window_checkin_gap_minutes(start_t, end_t, info['time'])
            if gap < CHECKIN_BUFFER_MINUTES:
                raise ValueError(
                    f"每日定时签到时间（{info['time']}）与已启用的群聊发言时间段「{label}」"
                    f"（{start_t}–{end_t}）间隔不足 {CHECKIN_BUFFER_MINUTES} 分钟（当前相差 {gap} 分钟），请先调整其中一方"
                )

    def save_tasks(self, raw_tasks, cfg=None):
        if not isinstance(raw_tasks, list):
            raise ValueError('tasks 必须是数组')
        if len(raw_tasks) > MAX_TASKS:
            raise ValueError(f'预设任务最多保存 {MAX_TASKS} 个')
        self._sync_external_state()
        existing_by_id = {
            str(t.get('id') or ''): t
            for t in load_tasks(cfg, base_dir=self._base_dir)
            if isinstance(t, dict) and t.get('id')
        }
        now_dt = local_now(cfg or self._safe_cfg())
        normalized = []
        seen_ids = set()
        for item in raw_tasks:
            clean, _ = validate_messager_task(item, cfg, for_start=False, allow_manual_checkin_gap=True, base_dir=self._base_dir)
            if clean['id'] in seen_ids:
                clean['id'] = uuid.uuid4().hex[:12]
            seen_ids.add(clean['id'])
            prev_t = existing_by_id.get(clean['id']) if isinstance(existing_by_id, dict) else None
            # 为新保存（未显式指定锚点）或时间变更的单次预约（方案级与子时段级）固化 once_anchor_date，避免错过窗口后永不过期次日静默触发
            res_cfg = clean.get('reservation')
            if isinstance(res_cfg, dict) and res_cfg.get('enabled') and res_cfg.get('schedule_mode') == 'once':
                prev_res = (prev_t.get('reservation') or {}) if isinstance(prev_t, dict) else {}
                res_time_changed = bool(
                    prev_t is not None
                    and prev_res.get('enabled')
                    and prev_res.get('schedule_mode') == 'once'
                    and (prev_res.get('start_time') != res_cfg.get('start_time') or prev_res.get('end_time') != res_cfg.get('end_time'))
                    and res_cfg.get('once_anchor_date') == prev_res.get('once_anchor_date')
                )
                if not res_cfg.get('once_anchor_date') or res_time_changed:
                    try:
                        res_anchor, _, _, _, _, _, _ = resolve_next_scheme_reservation(clean['id'], {**res_cfg, 'once_anchor_date': ''}, now_dt)
                        res_cfg['once_anchor_date'] = res_anchor
                    except ValueError:
                        pass
            prev_wins_by_id = {
                str(pw.get('id') or ''): pw
                for pw in ((prev_t.get('windows') or []) if isinstance(prev_t, dict) else [])
                if isinstance(pw, dict) and pw.get('id')
            }
            for w in (clean.get('windows') or []):
                if isinstance(w, dict) and w.get('schedule_mode') == 'once':
                    pw = prev_wins_by_id.get(str(w.get('id') or '')) or {}
                    w_time_changed = bool(
                        pw
                        and pw.get('schedule_mode') == 'once'
                        and (pw.get('start_time') != w.get('start_time') or pw.get('end_time') != w.get('end_time'))
                        and w.get('once_anchor_date') == pw.get('once_anchor_date')
                    )
                    if not w.get('once_anchor_date') or w_time_changed:
                        try:
                            w_anchor, _, _, _ = resolve_next_window_anchor(
                                {**w, 'once_anchor_date': ''}, now_dt,
                            )
                            w['once_anchor_date'] = w_anchor
                        except ValueError:
                            pass
            normalized.append(clean)
        with self._lock:
            save_tasks_file(normalized, base_dir=self._base_dir)
            keep_ids = {t['id'] for t in normalized}
            for acc_q_k in list(self._pending_queues.keys()):
                cur_q = self._pending_queues.get(acc_q_k) or []
                kept_q = [it for it in cur_q if not (isinstance(it, tuple) and isinstance(it[0], dict) and it[0].get('id') and str(it[0].get('id')) not in keep_ids)]
                if kept_q:
                    self._pending_queues[acc_q_k] = kept_q
                else:
                    self._pending_queues.pop(acc_q_k, None)
            state_changed = False
            runs = self._state.get('daily_runs')
            if isinstance(runs, dict):
                removed = [key for key in runs if key.split('::', 1)[0] not in keep_ids]
                if removed:
                    for key in removed:
                        runs.pop(key, None)
                    state_changed = True
            task_daily = self._state.get('task_daily_counts')
            if isinstance(task_daily, dict):
                for bucket in task_daily.values():
                    if isinstance(bucket, dict):
                        for tid in [k for k in bucket if k not in keep_ids]:
                            bucket.pop(tid, None)
                            state_changed = True
            recent_texts = self._state.get('recent_sent_texts')
            if isinstance(recent_texts, dict):
                for rkey in [k for k in recent_texts if '::' not in k and k not in keep_ids]:
                    recent_texts.pop(rkey, None)
                    state_changed = True
            cursors_map = self._state.get('task_cursors')
            if isinstance(cursors_map, dict):
                for tid in [k for k in cursors_map if k not in keep_ids]:
                    cursors_map.pop(tid, None)
                    state_changed = True
            if state_changed:
                self._save_state()
        return self.get_payload(cfg)

    def rename_preset(self, preset_id, name, cfg=None):
        pid = str(preset_id or '').strip()
        if not pid:
            raise ValueError('请指定发言方案 id')
        if not isinstance(name, str):
            raise ValueError('方案名称必须是字符串')
        new_name = clean_title(name)[:80]
        if not new_name:
            raise ValueError('请输入有效的方案名称')
        self._sync_external_state()
        with self._lock:
            tasks = load_tasks(cfg, base_dir=self._base_dir)
            idx = next((i for i, t in enumerate(tasks) if isinstance(t, dict) and str(t.get('id') or '') == pid), None)
            if idx is None:
                raise ValueError('找不到指定的已保存发言方案')
            updated = copy.deepcopy(tasks[idx])
            updated['name'] = new_name
            clean_updated, _ = validate_messager_task(updated, cfg, for_start=False, allow_manual_checkin_gap=True, allow_scheme_checkin_gap=True, base_dir=self._base_dir)
            tasks[idx] = clean_updated
            save_tasks_file(tasks, base_dir=self._base_dir)
        return self.get_payload(cfg)

    def rename_corpus_file(self, file_id, new_name, cfg=None):
        """Rename a stored corpus TXT file and sync preset references."""
        fid = str(file_id or '').strip()
        if not fid:
            raise ValueError('请指定语料 TXT 文件 id')
        updated_entry = rename_corpus_txt_file(fid, new_name, base_dir=self._base_dir)
        self._sync_external_state()
        with self._lock:
            tasks = load_tasks(cfg, base_dir=self._base_dir)
            changed = False
            for t in tasks:
                if isinstance(t, dict) and str(t.get('corpus_file') or '') == fid:
                    if t.get('corpus_file_name') != updated_entry['name']:
                        t['corpus_file_name'] = updated_entry['name']
                        changed = True
            if changed:
                save_tasks_file(tasks, base_dir=self._base_dir)
            for acc_k, slot in (self._state.get('runs') or {}).items():
                if isinstance(slot, dict) and isinstance(slot.get('task'), dict) and str(slot['task'].get('corpus_file') or '') == fid:
                    slot['task']['corpus_file_name'] = updated_entry['name']
                ctx_acc = self._ctxs.get(acc_k)
                if isinstance(ctx_acc, dict) and isinstance(ctx_acc.get('task_ref'), dict) and str(ctx_acc['task_ref'].get('corpus_file') or '') == fid:
                    ctx_acc['task_ref']['corpus_file_name'] = updated_entry['name']
            for q in self._pending_queues.values():
                for q_item in q:
                    if isinstance(q_item, tuple) and isinstance(q_item[0], dict) and str(q_item[0].get('corpus_file') or '') == fid:
                        q_item[0]['corpus_file_name'] = updated_entry['name']
            self._sync_primary_state_locked()
            self._save_state()
        payload = self.get_payload(cfg)
        return {**payload, 'corpus_file': updated_entry}

    def delete_corpus_file(self, file_id, cfg=None):
        """Delete a stored corpus TXT file after ensuring no active run or saved preset relies on it."""
        fid = str(file_id or '').strip()
        if not fid:
            raise ValueError('请指定语料 TXT 文件 id')
        self._sync_external_state()
        with self._lock:
            for acc_k, slot in (self._state.get('runs') or {}).items():
                if not isinstance(slot, dict):
                    continue
                st_val = slot.get('status')
                sent_n = int(slot.get('sent_count') or 0)
                tot_n = int(slot.get('total_count') or 0)
                is_resumable = (
                    st_val in {'stopped', 'failed', 'interrupted'}
                    and not slot.get('stopped_by_cutoff')
                    and tot_n > 0
                    and (sent_n < tot_n)
                    and (sent_n > 0 or st_val in {'failed', 'interrupted'})
                )
                if st_val in ACTIVE_STATUSES or slot.get('recoverable_failure') or is_resumable:
                    t = slot.get('task') or {}
                    if str(t.get('corpus_file') or '') == fid:
                        kind_desc = '当前活动发言任务' if st_val in ACTIVE_STATUSES else '待续发断点发言任务'
                        raise RuntimeError(f'账号「{acc_k}」的{kind_desc}正在使用该语料 TXT，请先停止或清除任务后再删除')
            for q in self._pending_queues.values():
                for item in q:
                    if isinstance(item, tuple) and isinstance(item[0], dict) and str(item[0].get('corpus_file') or '') == fid:
                        raise RuntimeError('当前排队中的发言任务正在引用该语料 TXT，请等待或清空队列后再删除')
            tasks = load_tasks(cfg, base_dir=self._base_dir)
            in_use = [str(t.get('name') or t.get('title') or t.get('chat') or t.get('id')) for t in tasks if isinstance(t, dict) and str(t.get('corpus_file') or '') == fid]
            if in_use:
                raise ValueError(f"以下已保存方案正在使用该语料 TXT：{'、'.join(in_use[:5])}{' 等' if len(in_use) > 5 else ''}，请先切换它们的语料后再删除")
            delete_corpus_txt_file(fid, base_dir=self._base_dir)
        return self.get_payload(cfg)

    def dismiss_runs(self, account=None, run_id=None):
        """Remove finished/non-active run slots from runtime state so stale cards disappear cleanly."""
        self._sync_external_state()
        with self._lock:
            runs = self._state.get('runs')
            if not isinstance(runs, dict):
                return {'ok': True, 'dismissed': 0, 'active': self._any_active_locked()}
            pending_deletes = [it for it in (self._state.get('pending_deletes') or []) if isinstance(it, dict)]
            dismissed = 0
            if account or run_id:
                matched = []
                for acc_k, slot in list(runs.items()):
                    if not isinstance(slot, dict):
                        continue
                    if account and acc_k != account:
                        continue
                    if run_id and slot.get('run_id') != run_id:
                        continue
                    matched.append((acc_k, slot))
                for acc_k, slot in matched:
                    if slot.get('status') in ACTIVE_STATUSES:
                        raise RuntimeError('正在运行的任务槽不能关闭，请先停止任务')
                    if any(it.get('account') == acc_k for it in pending_deletes):
                        raise RuntimeError(f'账号「{acc_k}」仍有待定时撤回的消息，请先清理或忽略待删记录后再关闭状态卡')
                for acc_k, slot in matched:
                    self._mark_dismissed_run_id_locked(slot)
                    runs.pop(acc_k, None)
                    dismissed += 1
            else:
                for acc_k in list(runs.keys()):
                    slot = runs.get(acc_k)
                    if not isinstance(slot, dict) or slot.get('status') not in ACTIVE_STATUSES:
                        if any(it.get('account') == acc_k for it in pending_deletes):
                            continue
                        if isinstance(slot, dict):
                            self._mark_dismissed_run_id_locked(slot)
                        runs.pop(acc_k, None)
                        dismissed += 1
            if not runs and self._state.get('status') not in ACTIVE_STATUSES:
                self._primary_account = ''
                self._state['primary_account'] = ''
                self._state.update(
                    run_id=None, status='idle', phase='', task=None,
                    sent_count=0, total_count=0, started_at=None, ended_at=None,
                    next_send_at=None, stop_reason='', risk_error='',
                    hard_stop_time='', hard_stop_at='', stopped_by_cutoff=False,
                    recoverable_failure=False, auto_retry_count=0, next_auto_retry_at=None,
                    unmet_conditions=[], logs=[],
                )
            else:
                self._sync_primary_state_locked()
            self._save_state()
            return {'ok': True, 'dismissed': dismissed, 'active': self._any_active_locked()}

    def reserve_preset(
        self,
        preset_id,
        cfg,
        *,
        start_time=None,
        end_time=None,
        stop_time=None,
        schedule_mode='once',
        weekdays=None,
        random_start=None,
        window_count=None,
        window_id=None,
        name=None,
        show_browser=None,
    ):
        """Configure or cancel a whole-scheme start-window reservation without altering sub-windows or total_count."""
        pid = str(preset_id or '').strip()
        if not pid:
            raise ValueError('请指定要预约的发言方案')
        smode = str(schedule_mode or 'once').strip().lower()
        if smode not in VALID_RESERVATION_MODES:
            raise ValueError('预约模式无效（支持 once / daily / weekly / manual）')
        if show_browser is not None and not isinstance(show_browser, bool):
            raise ValueError('show_browser 必须是布尔值')
        if random_start is not None and not isinstance(random_start, bool):
            raise ValueError('random_start 必须是布尔值')
        self._sync_external_state()
        now_dt = local_now(cfg)
        sch_info = checkin_schedule_info(cfg)
        with self._lock:
            tasks = load_tasks(cfg, base_dir=self._base_dir)
            idx = next((i for i, t in enumerate(tasks) if isinstance(t, dict) and str(t.get('id') or '') == pid), None)
            if idx is None:
                raise ValueError('找不到指定的已保存发言方案')
            target = copy.deepcopy(tasks[idx])
            if smode != 'manual':
                self._assert_account_authorized_prelaunch(target.get('account'), cfg)
            if isinstance(name, str) and name.strip():
                target['name'] = clean_title(name)[:80] or target.get('name')
            if show_browser is not None:
                target['show_browser'] = show_browser
            wid_target = str(window_id or '').strip()

            # Legacy compatibility: cancelling a specific sub-window daily/once flag keeps scheme reservation intact.
            if smode == 'manual' and wid_target and wid_target != '__scheme__':
                cur_wins = list(target.get('windows') or [])
                if wid_target == '__all__':
                    for w in cur_wins:
                        if isinstance(w, dict):
                            w['schedule_mode'] = 'manual'
                            w['daily_enabled'] = False
                            w['once_enabled'] = False
                            if target.get('join_checkin'):
                                w['auto_disabled'] = True
                            w.pop('once_anchor_date', None)
                    target['daily_enabled'] = False
                    target['once_enabled'] = False
                else:
                    win_idx = next((i for i, w in enumerate(cur_wins) if isinstance(w, dict) and str(w.get('id') or '') == wid_target), None)
                    if win_idx is not None:
                        cur_wins[win_idx]['schedule_mode'] = 'manual'
                        cur_wins[win_idx]['daily_enabled'] = False
                        cur_wins[win_idx]['once_enabled'] = False
                        if target.get('join_checkin'):
                            cur_wins[win_idx]['auto_disabled'] = True
                        cur_wins[win_idx].pop('once_anchor_date', None)
                    else:
                        raise ValueError('找不到指定的发言子时段')
                target['windows'] = cur_wins
                clean_target, _ = validate_messager_task(target, cfg, for_start=False, allow_manual_checkin_gap=True, allow_scheme_checkin_gap=True, base_dir=self._base_dir)
                tasks[idx] = clean_target
                save_tasks_file(tasks, base_dir=self._base_dir)
                for acc_q_k in list(self._pending_queues.keys()):
                    cur_q = self._pending_queues.get(acc_q_k) or []
                    kept_q = [
                        it for it in cur_q
                        if not (
                            isinstance(it, tuple)
                            and isinstance(it[0], dict)
                            and str(it[0].get('id') or '') == pid
                            and len(it) > 3
                            and isinstance(it[3], dict)
                            and (wid_target == '__all__' or str((it[3].get('scheduled_window') or {}).get('id') or '') == wid_target)
                        )
                    ]
                    if kept_q:
                        self._pending_queues[acc_q_k] = kept_q
                    else:
                        self._pending_queues.pop(acc_q_k, None)
                payload = self.get_payload(cfg)
                return {**payload, 'reserved_task': clean_target}

            prev_res = target.get('reservation') if isinstance(target.get('reservation'), dict) else {}
            prev_stop = str(target.get('stop_time') or prev_res.get('stop_time') or '').strip()
            if smode == 'manual':
                target['stop_time'] = prev_stop
                target['reservation'] = {
                    'enabled': False,
                    'schedule_mode': 'manual',
                    'start_time': str(prev_res.get('start_time') or '20:00'),
                    'end_time': str(prev_res.get('end_time') or '20:30'),
                    'stop_time': prev_stop,
                    'weekdays': list(prev_res.get('weekdays') or []),
                    'random_start': bool(prev_res.get('random_start', False)),
                }
                for acc_q_k in list(self._pending_queues.keys()):
                    cur_q = self._pending_queues.get(acc_q_k) or []
                    kept_q = [
                        it for it in cur_q
                        if not (
                            isinstance(it, tuple)
                            and isinstance(it[0], dict)
                            and str(it[0].get('id') or '') == pid
                            and len(it) > 3
                            and isinstance(it[3], dict)
                            and it[3].get('triggered_by_reservation')
                        )
                    ]
                    if kept_q:
                        self._pending_queues[acc_q_k] = kept_q
                    else:
                        self._pending_queues.pop(acc_q_k, None)
                # When cancelling without window_id, also clear any legacy window-level once flags for clean UX.
                cur_wins = list(target.get('windows') or [])
                for w in cur_wins:
                    if isinstance(w, dict) and _win_schedule_mode(w) == 'once':
                        w['schedule_mode'] = 'manual'
                        w['once_enabled'] = False
                        w.pop('once_anchor_date', None)
                target['windows'] = cur_wins
                target['once_enabled'] = False
            else:
                st = _parse_hhmm(start_time if start_time is not None else str(prev_res.get('start_time') or '20:00'), '预约开始时间')
                et = _parse_hhmm(end_time if end_time is not None else str(prev_res.get('end_time') or '20:30'), '预约结束时间')
                if st == et:
                    raise ValueError('预约开始时间与结束时间不能相同')
                if stop_time is not None and not isinstance(stop_time, str):
                    raise ValueError('每日最晚停止时间格式无效（HH:MM）')
                eff_stop = prev_stop if stop_time is None else str(stop_time or '').strip()
                eff_weekdays = _parse_weekdays(weekdays if weekdays is not None else prev_res.get('weekdays'))
                eff_random = bool(prev_res.get('random_start', False)) if random_start is None else bool(random_start)
                cand_res = normalize_scheme_reservation(
                    {
                        'enabled': True,
                        'schedule_mode': smode,
                        'start_time': st,
                        'end_time': et,
                        'stop_time': eff_stop,
                        'weekdays': eff_weekdays,
                        'random_start': eff_random,
                    },
                    sch_info=sch_info,
                    allow_manual_checkin_gap=False,
                )
                if smode == 'once':
                    anchor_date, _, _, _, _, _, _ = resolve_next_scheme_reservation(pid, cand_res, now_dt)
                    cand_res['once_anchor_date'] = anchor_date
                target['stop_time'] = cand_res['stop_time']
                target['reservation'] = cand_res

            clean_target, _ = validate_messager_task(
                target,
                cfg,
                for_start=False,
                allow_manual_checkin_gap=True,
                base_dir=self._base_dir,
            )
            tasks[idx] = clean_target
            if smode in ('once', 'daily', 'weekly'):
                runs = self._state.get('daily_runs')
                if isinstance(runs, dict):
                    scheme_rk = f"{clean_target['id']}::__scheme__"
                    if scheme_rk in runs:
                        runs.pop(scheme_rk, None)
                        self._save_state()
            save_tasks_file(tasks, base_dir=self._base_dir)
            payload = self.get_payload(cfg)
            return {**payload, 'reserved_task': clean_target}

    @staticmethod
    def _remap_account_in_bucket(bucket, renames_map, removed_set, *, sep=None):
        """Single-pass remap/prune of dict keys by account name or `account::...` prefix."""
        if not isinstance(bucket, dict):
            return False
        new_bucket = {}
        changed = False
        for key, val in bucket.items():
            if sep:
                if sep in key:
                    acc, rest = key.split(sep, 1)
                    if acc in removed_set:
                        changed = True
                        continue
                    mapped = renames_map.get(acc, acc)
                    new_key = f'{mapped}{sep}{rest}'
                    if new_key != key:
                        changed = True
                    new_bucket[new_key] = val
                else:
                    new_bucket[key] = val
            else:
                if key in removed_set:
                    changed = True
                    continue
                mapped = renames_map.get(key, key)
                if mapped != key:
                    changed = True
                new_bucket[mapped] = val
        if changed:
            bucket.clear()
            bucket.update(new_bucket)
        return changed

    def _snapshot_account_state(self):
        with self._lock:
            return {
                'tasks': copy.deepcopy(load_tasks(base_dir=self._base_dir)),
                'state': copy.deepcopy(self._state),
                'primary': self._primary_account,
                'queues': copy.deepcopy(self._pending_queues),
                'ctxs': dict(self._ctxs),
            }

    def restore_account_snapshot(self, snapshot):
        """Restore messager tasks and runtime state after a failed config rollback."""
        if not isinstance(snapshot, dict):
            return
        with self._lock:
            save_tasks_file(copy.deepcopy(snapshot['tasks']), base_dir=self._base_dir)
            self._state = copy.deepcopy(snapshot['state'])
            self._primary_account = snapshot['primary']
            self._pending_queues = copy.deepcopy(snapshot['queues'])
            self._ctxs = dict(snapshot['ctxs'])
            self._sync_primary_state_locked()
            self._save_state()

    def apply_account_changes(self, renames=None, removed=None):
        """Atomically apply batch account renames (even swaps/chains) and removals."""
        renames_map = {str(k): str(v) for k, v in (renames or {}).items() if str(k) and str(v) and str(k) != str(v)}
        removed_set = {str(x) for x in (removed or ()) if str(x)}
        if not renames_map and not removed_set:
            return None
        self._sync_external_state()
        affected = set(renames_map.keys()) | removed_set
        with self._lock:
            for acc in sorted(affected):
                if self._is_account_active_locked(acc) or self._pending_queues.get(acc) or (
                    self._cleanup_active_locked()
                    and any(isinstance(it, dict) and it.get('account') == acc for it in (self._state.get('pending_deletes') or []))
                ):
                    raise RuntimeError(f'账号「{acc}」正在执行或排队群聊发言任务，请先停止后再修改')
            snapshot = {
                'tasks': copy.deepcopy(load_tasks(base_dir=self._base_dir)),
                'state': copy.deepcopy(self._state),
                'primary': self._primary_account,
                'queues': copy.deepcopy(self._pending_queues),
                'ctxs': dict(self._ctxs),
            }
            try:
                tasks = load_tasks(base_dir=self._base_dir)
                new_tasks = []
                tasks_changed = False
                for task in tasks:
                    acc = task.get('account')
                    if acc in removed_set:
                        tasks_changed = True
                        continue
                    if acc in renames_map:
                        task['account'] = renames_map[acc]
                        tasks_changed = True
                    new_tasks.append(task)
                if tasks_changed:
                    save_tasks_file(new_tasks, base_dir=self._base_dir)
                keep_ids = {t.get('id') for t in new_tasks if isinstance(t, dict) and t.get('id')}

                new_queues = {}
                for acc, q in self._pending_queues.items():
                    if acc in removed_set:
                        continue
                    mapped = renames_map.get(acc, acc)
                    for item in q:
                        if isinstance(item[0], dict):
                            item[0]['account'] = mapped
                    new_queues.setdefault(mapped, []).extend(q)
                self._pending_queues = new_queues

                new_ctxs = {}
                for acc, ctx in self._ctxs.items():
                    if acc in removed_set:
                        continue
                    new_ctxs[renames_map.get(acc, acc)] = ctx
                self._ctxs = new_ctxs

                state_changed = False
                runs_dict = self._state.get('runs')
                if isinstance(runs_dict, dict):
                    new_runs = {}
                    for acc, slot in runs_dict.items():
                        if acc in removed_set:
                            self._mark_dismissed_run_id_locked(slot)
                            state_changed = True
                            continue
                        mapped = renames_map.get(acc, acc)
                        if mapped != acc:
                            state_changed = True
                        if isinstance(slot, dict):
                            slot['account'] = mapped
                            if isinstance(slot.get('task'), dict):
                                slot['task']['account'] = mapped
                        new_runs[mapped] = slot
                    if state_changed:
                        self._state['runs'] = new_runs

                if self._primary_account in removed_set:
                    self._primary_account = ''
                    self._state['primary_account'] = ''
                    state_changed = True
                elif self._primary_account in renames_map:
                    self._primary_account = renames_map[self._primary_account]
                    self._state['primary_account'] = self._primary_account
                    state_changed = True

                state_task = self._state.get('task')
                if isinstance(state_task, dict):
                    st_acc = state_task.get('account')
                    if st_acc in removed_set:
                        self._state['task'] = None
                        state_changed = True
                    elif st_acc in renames_map:
                        state_task['account'] = renames_map[st_acc]
                        state_changed = True

                if self._remap_account_in_bucket(self._state.get('last_sent_by_account'), renames_map, removed_set):
                    state_changed = True
                if self._remap_account_in_bucket(self._state.get('last_sent_by_target'), renames_map, removed_set, sep='::'):
                    state_changed = True
                if self._remap_account_in_bucket(self._state.get('recent_send_timestamps'), renames_map, removed_set, sep='::'):
                    state_changed = True
                daily_map = self._state.get('daily_counts')
                if isinstance(daily_map, dict):
                    for bucket in daily_map.values():
                        if self._remap_account_in_bucket(bucket, renames_map, removed_set, sep='::'):
                            state_changed = True

                if removed_set:
                    runs_map = self._state.get('daily_runs')
                    if isinstance(runs_map, dict):
                        for key in [k for k in runs_map if k.split('::', 1)[0] not in keep_ids]:
                            runs_map.pop(key, None)
                            state_changed = True
                    task_daily = self._state.get('task_daily_counts')
                    if isinstance(task_daily, dict):
                        for bucket in task_daily.values():
                            if isinstance(bucket, dict):
                                for tid in [k for k in bucket if k not in keep_ids]:
                                    bucket.pop(tid, None)
                                    state_changed = True
                    cursors_map = self._state.get('task_cursors')
                    if isinstance(cursors_map, dict):
                        for tid in [k for k in cursors_map if k not in keep_ids]:
                            cursors_map.pop(tid, None)
                            state_changed = True

                recent_map = self._state.get('recent_sent_texts')
                if isinstance(recent_map, dict):
                    if self._remap_account_in_bucket(recent_map, renames_map, removed_set, sep='::'):
                        state_changed = True
                    if removed_set:
                        for key in [k for k in recent_map if '::' not in k and k not in keep_ids]:
                            recent_map.pop(key, None)
                            state_changed = True

                pending = self._state.get('pending_deletes')
                if isinstance(pending, list):
                    new_pending = []
                    p_changed = False
                    for item in pending:
                        if isinstance(item, dict):
                            acc = item.get('account')
                            if acc in removed_set:
                                self._mark_deleted_pd_sig_locked(item)
                                p_changed = True
                                continue
                            if acc in renames_map:
                                item['account'] = renames_map[acc]
                                p_changed = True
                        new_pending.append(item)
                    if p_changed:
                        self._state['pending_deletes'] = new_pending
                        state_changed = True

                if state_changed:
                    self._sync_primary_state_locked()
                    self._save_state()
                self._auth.invalidate_uid_cache()
                return snapshot
            except BaseException:
                # 任一步落盘失败时立即原子回滚，防止 messager.json 与 config.yaml 账号名分裂
                try:
                    save_tasks_file(snapshot['tasks'], base_dir=self._base_dir)
                except Exception:
                    log.exception('[群聊发言] 回滚 messager.json 失败')
                self._state = copy.deepcopy(snapshot['state'])
                self._primary_account = snapshot['primary']
                self._pending_queues = copy.deepcopy(snapshot['queues'])
                self._ctxs = dict(snapshot['ctxs'])
                try:
                    self._save_state()
                except Exception:
                    log.exception('[群聊发言] 回滚 messager-state.json 失败')
                raise

    def rename_account(self, old_name, new_name):
        self._sync_external_state()
        if self.uses_account(old_name):
            raise RuntimeError(f'账号「{old_name}」正在执行或排队群聊发言任务，请先停止后再重命名')
        with self._lock:
            if self._is_account_active_locked(old_name) or self._pending_queues.get(old_name):
                raise RuntimeError(f'账号「{old_name}」正在执行或排队群聊发言任务，请先停止后再重命名')
            tasks = load_tasks(base_dir=self._base_dir)
            changed = False
            for task in tasks:
                if task.get('account') == old_name:
                    task['account'] = new_name
                    changed = True
            if changed:
                save_tasks_file(tasks, base_dir=self._base_dir)
            if old_name in self._pending_queues:
                old_q = self._pending_queues.pop(old_name)
                for item in old_q:
                    if isinstance(item[0], dict):
                        item[0]['account'] = new_name
                self._pending_queues.setdefault(new_name, []).extend(old_q)
            if old_name in self._ctxs:
                self._ctxs[new_name] = self._ctxs.pop(old_name)
            state_changed = False
            runs_dict = self._state.get('runs')
            if isinstance(runs_dict, dict) and old_name in runs_dict:
                slot = runs_dict.pop(old_name)
                if isinstance(slot, dict):
                    slot['account'] = new_name
                    if isinstance(slot.get('task'), dict):
                        slot['task']['account'] = new_name
                    runs_dict[new_name] = slot
                    state_changed = True
            if self._primary_account == old_name:
                self._primary_account = new_name
                self._state['primary_account'] = new_name
                state_changed = True
            state_task = self._state.get('task')
            if isinstance(state_task, dict) and state_task.get('account') == old_name:
                state_task['account'] = new_name
                state_changed = True
            old_prefix = f'{old_name}::'
            new_prefix = f'{new_name}::'
            acc_map = self._state.get('last_sent_by_account')
            if isinstance(acc_map, dict) and old_name in acc_map:
                acc_map[new_name] = acc_map.pop(old_name)
                state_changed = True
            tgt_map = self._state.get('last_sent_by_target')
            if isinstance(tgt_map, dict):
                for key in list(tgt_map.keys()):
                    if key.startswith(old_prefix):
                        tgt_map[new_prefix + key[len(old_prefix):]] = tgt_map.pop(key)
                        state_changed = True
            daily_map = self._state.get('daily_counts')
            if isinstance(daily_map, dict):
                for bucket in daily_map.values():
                    if not isinstance(bucket, dict):
                        continue
                    for key in list(bucket.keys()):
                        if key.startswith(old_prefix):
                            bucket[new_prefix + key[len(old_prefix):]] = bucket.pop(key)
                            state_changed = True
            recent_map = self._state.get('recent_sent_texts')
            if isinstance(recent_map, dict):
                for key in list(recent_map.keys()):
                    if key.startswith(old_prefix):
                        recent_map[new_prefix + key[len(old_prefix):]] = recent_map.pop(key)
                        state_changed = True
            ts_map = self._state.get('recent_send_timestamps')
            if isinstance(ts_map, dict):
                for key in list(ts_map.keys()):
                    if key.startswith(old_prefix):
                        ts_map[new_prefix + key[len(old_prefix):]] = ts_map.pop(key)
                        state_changed = True
            pending = self._state.get('pending_deletes')
            if isinstance(pending, list):
                for item in pending:
                    if isinstance(item, dict) and item.get('account') == old_name:
                        item['account'] = new_name
                        state_changed = True
            if state_changed:
                self._sync_primary_state_locked()
                self._save_state()
        self._auth.invalidate_uid_cache()

    def remove_account(self, name):
        self._sync_external_state()
        with self._lock:
            if self._is_account_active_locked(name) or self._pending_queues.get(name) or (
                self._cleanup_active_locked()
                and any(isinstance(it, dict) and it.get('account') == name for it in (self._state.get('pending_deletes') or []))
            ):
                raise RuntimeError(f'账号「{name}」正在执行群聊发言任务，请先停止发言任务后再删除')
            tasks = load_tasks(base_dir=self._base_dir)
            filtered = [t for t in tasks if t.get('account') != name]
            if len(filtered) != len(tasks):
                save_tasks_file(filtered, base_dir=self._base_dir)
            self._pending_queues.pop(name, None)
            self._ctxs.pop(name, None)
            keep_ids = {t.get('id') for t in filtered if isinstance(t, dict) and t.get('id')}
            state_changed = False
            runs_dict = self._state.get('runs')
            if isinstance(runs_dict, dict) and name in runs_dict:
                self._mark_dismissed_run_id_locked(runs_dict.pop(name, None))
                state_changed = True
            top_task = self._state.get('task')
            if isinstance(top_task, dict) and top_task.get('account') == name:
                self._state['task'] = None
                state_changed = True
            if self._primary_account == name:
                self._primary_account = ''
                self._state['primary_account'] = ''
                state_changed = True
            prefix = f'{name}::'
            acc_map = self._state.get('last_sent_by_account')
            if isinstance(acc_map, dict) and name in acc_map:
                acc_map.pop(name, None)
                state_changed = True
            tgt_map = self._state.get('last_sent_by_target')
            if isinstance(tgt_map, dict):
                for key in list(tgt_map.keys()):
                    if key.startswith(prefix):
                        tgt_map.pop(key, None)
                        state_changed = True
            daily_map = self._state.get('daily_counts')
            if isinstance(daily_map, dict):
                for bucket in daily_map.values():
                    if not isinstance(bucket, dict):
                        continue
                    for key in list(bucket.keys()):
                        if key.startswith(prefix):
                            bucket.pop(key, None)
                            state_changed = True
            runs_map = self._state.get('daily_runs')
            if isinstance(runs_map, dict):
                for key in list(runs_map.keys()):
                    if key.split('::', 1)[0] not in keep_ids:
                        runs_map.pop(key, None)
                        state_changed = True
            task_daily = self._state.get('task_daily_counts')
            if isinstance(task_daily, dict):
                for bucket in task_daily.values():
                    if isinstance(bucket, dict):
                        for tid in [k for k in bucket if k not in keep_ids]:
                            bucket.pop(tid, None)
                            state_changed = True
            recent_map = self._state.get('recent_sent_texts')
            if isinstance(recent_map, dict):
                for key in list(recent_map.keys()):
                    if key.startswith(prefix) or ('::' not in key and key not in keep_ids):
                        recent_map.pop(key, None)
                        state_changed = True
            ts_map = self._state.get('recent_send_timestamps')
            if isinstance(ts_map, dict):
                for key in list(ts_map.keys()):
                    if key.startswith(prefix):
                        ts_map.pop(key, None)
                        state_changed = True
            cursors_map = self._state.get('task_cursors')
            if isinstance(cursors_map, dict):
                for tid in [k for k in cursors_map if k not in keep_ids]:
                    cursors_map.pop(tid, None)
                    state_changed = True
            pending = self._state.get('pending_deletes')
            if isinstance(pending, list):
                kept_pending = []
                for item in pending:
                    if isinstance(item, dict) and item.get('account') != name:
                        kept_pending.append(item)
                    elif isinstance(item, dict):
                        self._mark_deleted_pd_sig_locked(item)
                if len(kept_pending) != len(pending):
                    self._state['pending_deletes'] = kept_pending
                    state_changed = True
            if state_changed:
                self._sync_primary_state_locked()
                self._save_state()
        self._auth.invalidate_uid_cache(name)

    def _append_log(self, entry, *, account=None):
        if account:
            slot = (self._state.get('runs') or {}).get(account)
            if isinstance(slot, dict):
                slogs = slot.setdefault('logs', [])
                slogs.append(entry)
                if len(slogs) > MAX_LOG_ENTRIES:
                    del slogs[:-MAX_LOG_ENTRIES]
        if account is None or account == self._primary_account:
            logs = self._state.setdefault('logs', [])
            logs.append(entry)
            if len(logs) > MAX_LOG_ENTRIES:
                del logs[:-MAX_LOG_ENTRIES]

    def _set_phase(self, status, phase, *, next_send_at=None, error=None, reason=None, account=None):
        with self._lock:
            acc = str(account or self._primary_account or '')
            runs = self._state.setdefault('runs', {})
            slot = runs.get(acc) if acc else None
            if isinstance(slot, dict):
                slot['status'] = status
                slot['phase'] = phase
                slot['next_send_at'] = next_send_at
                if error is not None:
                    slot['risk_error'] = error
                if reason is not None:
                    slot['stop_reason'] = reason
                self._sync_primary_state_locked()
            else:
                self._state['status'] = status
                self._state['phase'] = phase
                self._state['next_send_at'] = next_send_at
                if error is not None:
                    self._state['risk_error'] = error
                if reason is not None:
                    self._state['stop_reason'] = reason
            self._save_state()

    def _finish_locked(self, status, reason='', risk_error='', cfg=None, *, account=None):
        now_dt = local_now(cfg)
        acc = str(account or self._primary_account or '')
        with self._lock:
            ctx = self._ctx_for(acc) if acc else None
            if ctx is not None:
                ctx['sending_now'] = False
                ctx['cleanup_mode'] = False
                ctx['stop_requested'] = False
                ctx['pause_requested'] = False
                ctx['window_end_ts'] = None
                ctx['segment_end_sent'] = None
                ctx['segment_min_count'] = 0
                ctx['quota_date'] = None
                ctx['triggered_by_checkin'] = False
                ctx['scheduled_run'] = False
                ctx['official_flood_hits'] = 0
                ctx['send_error_hits'] = 0
                ctx['task'] = None
            runs = self._state.setdefault('runs', {})
            slot = runs.get(acc) if acc else None
            ended_iso = now_dt.isoformat(timespec='seconds')
            if isinstance(slot, dict):
                slot.update(
                    status=status,
                    phase=reason or status,
                    next_send_at=None,
                    stop_reason=reason,
                    risk_error=risk_error,
                    ended_at=ended_iso,
                    sending_now=False,
                    pause_requested=False,
                    cleanup_mode=False,
                )
                self._sync_primary_state_locked()
            else:
                self._state.update(
                    status=status,
                    phase=reason or status,
                    next_send_at=None,
                    stop_reason=reason,
                    risk_error=risk_error,
                    ended_at=ended_iso,
                )
            self._save_state()
            if acc:
                self._release_account_lock(acc)
            else:
                self._release_all_run_locks()

    def _mark_scheme_subwindows_claimed(self, ledger, task, anchor_date, now_dt, run_id):
        if not isinstance(task, dict) or not task.get('windows_enabled'):
            return
        tid = str(task.get('id') or '')
        if not tid:
            return
        for w in task.get('windows') or []:
            if not isinstance(w, dict):
                continue
            wid = str(w.get('id') or '').strip()
            if wid:
                ledger['daily_runs'][f'{tid}::{wid}'] = {
                    'last_date': anchor_date,
                    'run_id': run_id,
                    'started_at': now_dt.isoformat(timespec='seconds'),
                    'status': 'started_by_scheme',
                }

    def _attach_loop(self, account, run_id, task, bounds, cfg, *, initial_sent=0, deck_start_index=0, avoid_recent=None):
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        def _attach():
            with self._lock:
                slot = (self._state.get('runs') or {}).get(account) or {}
                if slot.get('run_id') != run_id:
                    return
                ctx = self._ctx_for(account)
                if ctx['stop_requested']:
                    self._finish_locked('stopped', '已手动停止群聊发言任务', cfg=cfg, account=account)
                    return
                t = self._loop.create_task(
                    self._run_loop(
                        account, run_id, task, bounds,
                        initial_sent=initial_sent,
                        deck_start_index=deck_start_index,
                        avoid_recent=avoid_recent,
                    )
                )
                ctx['task'] = t

        try:
            if running_loop is self._loop:
                _attach()
            else:
                self._loop.call_soon_threadsafe(_attach)
        except BaseException as err:
            self._finish_locked('failed', f'启动群聊发言任务失败：{err}', str(err), cfg=cfg, account=account)
            raise

    def start(
        self,
        raw_task,
        cfg,
        loop,
        *,
        visible_ok=True,
        scheduled_anchor=None,
        scheduled_run_key=None,
        scheduled_window=None,
        triggered_by_checkin=False,
        triggered_by_reservation=False,
        scheduled_run=None,
        keep_queue=False,
        ignore_windows=False,
        ignore_checkin_buffer=False,
        use_saved_cursor=False,
    ):
        if loop is None or not loop.is_running():
            raise RuntimeError('后台事件循环尚未就绪，请稍后重试')
        if self._is_updating_now():
            raise RuntimeError('系统正在执行自动更新或准备重启，请等待完成后再启动发言任务')
        self._sync_external_state()
        now_dt = local_now(cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        if scheduled_window is not None:
            task, _ = validate_messager_task(
                raw_task, cfg, now_dt=now_dt, for_start=False, allow_manual_checkin_gap=True, base_dir=self._base_dir
            )
            win_count = min(int(scheduled_window['count']), int(task['total_count']))
            win_min = max(0, _safe_int(scheduled_window.get('min_count'), 0))
            if win_min > 0 and win_count < win_min:
                raise ValueError(f"当前时间段条数（{win_count} 条）少于其数量条件（不少于 {win_min} 条）")
            act_anchor, act_start, act_end = active_window_for_now(
                scheduled_window['start_time'], scheduled_window['end_time'], now_dt
            )
            if not act_anchor or (scheduled_anchor and act_anchor != scheduled_anchor):
                raise ValueError('排队中的定时子时段已结束过期，跳过启动')
            active_start = max(now_dt, act_start)
            active_end = act_end
            eff_sec = _elapsed_sec(active_end, active_start)
            eff_min = float(task['interval_min_seconds'])
            eff_mpm = max(0, _safe_int(task.get('max_per_minute'), DEFAULT_MAX_PER_MINUTE))
            win_cap = _max_messages_for_duration(eff_sec, eff_min, eff_mpm)
            if eff_sec < 5 or win_count > win_cap:
                if eff_mpm > 0 and (win_count <= 1 or (win_count - 1) * eff_min <= eff_sec):
                    raise ValueError(f'当前时间段剩余时间按每分钟最多 {eff_mpm} 条限制最多可发 {win_cap} 条，无法完成 {win_count} 条定时发送')
                raise ValueError('当前时间段剩余有效时间不足以完成本时段定时发送')
            bounds = {
                'window_start': active_start,
                'window_end': active_end,
                'segments': [{
                    'kind': 'window',
                    'window': scheduled_window,
                    'window_label': f"{scheduled_window['start_time']}–{scheduled_window['end_time']}",
                    'count': win_count,
                    'min_count': win_min,
                    'window_start': active_start,
                    'window_end': active_end,
                }],
            }
            planned_total = win_count
        else:
            task, bounds = validate_messager_task(
                raw_task,
                cfg,
                now_dt=now_dt,
                for_start=True,
                ignore_checkin_buffer=bool(triggered_by_checkin or ignore_checkin_buffer),
                ignore_windows=bool(ignore_windows),
                roll_ended_windows=bool(triggered_by_reservation),
                base_dir=self._base_dir,
            )
            segments = bounds.get('segments') or [{
                'kind': 'window' if bounds.get('window_end') is not None else 'immediate',
                'count': task['total_count'],
                'min_count': 0,
                'window_start': bounds.get('window_start'),
                'window_end': bounds.get('window_end'),
            }]
            bounds['segments'] = segments
            planned_total = sum(int(s['count']) for s in segments)
        task['show_browser'] = bool(task['show_browser'] and visible_ok)
        acc_name = task['account']
        account_obj = next((a for a in cfg.get('accounts', []) if a.get('name') == acc_name), None)
        if account_obj is None:
            raise ValueError('找不到指定的发送账号')
        self._assert_account_authorized_prelaunch(acc_name, cfg)
        is_sched = bool(scheduled_anchor or triggered_by_reservation or triggered_by_checkin) if scheduled_run is None else bool(scheduled_run)
        hard_stop_dt = None
        hard_stop_time = ''
        res_cfg = task.get('reservation') if isinstance(task.get('reservation'), dict) else {}
        eff_stop_time = str(task.get('stop_time') or res_cfg.get('stop_time') or '').strip()
        if eff_stop_time:
            if triggered_by_reservation and res_cfg.get('enabled'):
                hard_stop_dt = resolve_task_stop_dt(
                    eff_stop_time,
                    now_dt,
                    anchor_date=scheduled_anchor or now_dt.date(),
                    anchor_start_hhmm=str(res_cfg.get('start_time') or ''),
                    tzinfo=now_dt.tzinfo,
                )
            elif scheduled_window is not None:
                hard_stop_dt = resolve_task_stop_dt(
                    eff_stop_time,
                    now_dt,
                    anchor_date=scheduled_anchor or now_dt.date(),
                    anchor_start_hhmm=str(scheduled_window.get('start_time') or ''),
                    tzinfo=now_dt.tzinfo,
                )
            elif triggered_by_checkin and is_sched and checkin_schedule_info(cfg).get('enabled'):
                sched_info = checkin_schedule_info(cfg)
                sched_hm = str(sched_info.get('time') or '')
                anchor_dt = now_dt.date()
                # 跨午夜签到（例如 23:55 定时触发，实际进入发言已过 00:00）回退一天作为锚点日期
                if re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', sched_hm):
                    sh_h, sh_m = int(sched_hm[:2]), int(sched_hm[3:])
                    if sh_h >= 20 and now_dt.hour < 4:
                        anchor_dt = anchor_dt - timedelta(days=1)
                hard_stop_dt = resolve_task_stop_dt(
                    eff_stop_time,
                    now_dt,
                    anchor_date=anchor_dt,
                    anchor_start_hhmm=sched_hm,
                    tzinfo=now_dt.tzinfo,
                )
            else:
                hard_stop_dt = resolve_task_stop_dt(eff_stop_time, now_dt, tzinfo=now_dt.tzinfo)
            if hard_stop_dt is not None:
                hard_stop_time = eff_stop_time
        run_id = uuid.uuid4().hex[:12]
        with self._lock:
            if hard_stop_dt is not None:
                if _elapsed_sec(hard_stop_dt, now_dt) < 5:
                    raise ValueError(f'已到达设定的每日最晚停止时间（{hard_stop_time}），不再启动本次预约发言')
                bounds['hard_stop_dt'] = hard_stop_dt
                bounds['hard_stop_time'] = hard_stop_time
            if self._is_checkin_busy():
                raise RuntimeError('当前正在执行签到或扫描任务，请等待完成后再启动群聊发言')
            if self._cleanup_active_locked():
                raise RuntimeError('当前正在清理待删消息，请等待完成后再启动群聊发言')
            if self._is_account_active_locked(acc_name):
                raise RuntimeError(f'账号「{acc_name}」已有群聊发言任务正在运行，请先停止当前任务')
            ledger = self._ledger_copy(today_str=today_str)
            if scheduled_window is not None and scheduled_anchor:
                if scheduled_run_key:
                    claimed_sw = (ledger.get('daily_runs') or {}).get(scheduled_run_key) or {}
                    if str(claimed_sw.get('last_date') or '') >= str(scheduled_anchor):
                        raise ValueError('当前时间段今日已认领执行，跳过重复发送')
                sw_tid = str(task.get('id') or '')
                if sw_tid:
                    sw_sent = int(((ledger.get('task_daily_counts') or {}).get(str(scheduled_anchor)) or {}).get(sw_tid) or 0)
                    sw_rem = max(0, int(task['total_count']) - sw_sent)
                    if sw_rem <= 0:
                        raise ValueError('今日发送配额已达上限')
                    if planned_total > sw_rem:
                        sw_min = int((bounds['segments'][0].get('min_count') or 0))
                        if sw_min > 0 and sw_rem < sw_min:
                            raise ValueError(f'今日剩余发送配额（{sw_rem} 条）不足以满足本时段不少于 {sw_min} 条条件')
                        bounds['segments'][0]['count'] = sw_rem
                        planned_total = sw_rem
            if triggered_by_reservation and scheduled_anchor and scheduled_window is None:
                task_daily_tmp = (ledger.get('task_daily_counts') or {}).get(str(scheduled_anchor)) or {}
                tid_res = str(task.get('id') or '')
                sent_anchor = int(task_daily_tmp.get(tid_res) or 0)
                if sent_anchor >= int(task['total_count']):
                    raise ValueError('今日发送配额已达上限')
                if tid_res:
                    dr_map = ledger.get('daily_runs') or {}
                    kept_segs = []
                    for seg in bounds['segments']:
                        if seg.get('kind') == 'window' and isinstance(seg.get('window'), dict):
                            sw_id = str(seg['window'].get('id') or '').strip()
                            sw_claimed = dr_map.get(f'{tid_res}::{sw_id}') or {} if sw_id else {}
                            if sw_id and str(sw_claimed.get('last_date') or '') >= str(scheduled_anchor):
                                continue
                        kept_segs.append(seg)
                    if kept_segs:
                        bounds['segments'] = kept_segs
                        planned_total = sum(int(s['count']) for s in kept_segs)
                if sent_anchor > 0:
                    rem_quota = int(task['total_count']) - sent_anchor
                    cur_sum = sum(int(s['count']) for s in bounds['segments'])
                    if cur_sum > rem_quota:
                        excess = cur_sum - rem_quota
                        segs_new = copy.deepcopy(bounds['segments'])
                        for seg in segs_new:
                            if seg.get('kind') == 'immediate' and excess > 0:
                                cut = min(int(seg['count']), excess)
                                seg['count'] = int(seg['count']) - cut
                                excess -= cut
                        for seg in reversed(segs_new):
                            if excess <= 0:
                                break
                            s_min = int(seg.get('min_count') or 0)
                            can_cut = max(0, int(seg['count']) - s_min)
                            cut = min(can_cut, excess)
                            seg['count'] = int(seg['count']) - cut
                            excess -= cut
                        segs_new = [s for s in segs_new if int(s.get('count') or 0) > 0]
                        if not segs_new:
                            raise ValueError('今日发送配额已达上限')
                        bounds['segments'] = segs_new
                        planned_total = sum(int(s['count']) for s in segs_new)
            eff_min = float(task['interval_min_seconds'])
            eff_mpm = max(0, _safe_int(task.get('max_per_minute'), DEFAULT_MAX_PER_MINUTE))
            seg0 = bounds['segments'][0]
            if seg0['kind'] == 'window' and seg0.get('window_end') is not None:
                need_cd = self._cross_run_cooldown_needed(acc_name, task['chat'], now_dt.timestamp(), min_gap=eff_min)
                wait_before_start = max(0.0, _elapsed_sec(seg0['window_start'], now_dt))
                rem_cd = max(0.0, need_cd - wait_before_start)
                if rem_cd > 0:
                    eff_after_cd = _elapsed_sec(seg0['window_end'], max(now_dt, seg0['window_start'])) - rem_cd
                    if eff_after_cd < 5:
                        raise ValueError(
                            f'距上次发言尚需等待 {int(round(need_cd))} 秒间隔，'
                            '计入冷却后当前时间段即将结束'
                        )
                    max_rem = _max_messages_for_duration(eff_after_cd, eff_min, eff_mpm)
                    if seg0['count'] > max_rem:
                        seg0_min = int(seg0.get('min_count') or 0)
                        if seg0_min > 0 and max_rem < seg0_min:
                            raise ValueError(
                                f"计入冷却后当前时间段（{seg0.get('window_label') or ''}）仅够发送 {max_rem} 条，"
                                f"无法满足「不少于 {seg0_min} 条」条件"
                            )
                        seg0['count'] = min(seg0['count'], max_rem)
                        planned_total = sum(int(s['count']) for s in bounds['segments'])
            if scheduled_anchor:
                ledger['daily_runs'][scheduled_run_key or task['id']] = {
                    'last_date': scheduled_anchor,
                    'run_id': run_id,
                    'started_at': now_dt.isoformat(timespec='seconds'),
                    'status': 'started',
                }
                if triggered_by_reservation:
                    self._mark_scheme_subwindows_claimed(ledger, task, scheduled_anchor, now_dt, run_id)
            rkey = str(task.get('id') or '').strip() or target_key(acc_name, task['chat'])
            avoid_recent = list((ledger.get('recent_sent_texts') or {}).get(rkey) or [])
            start_idx = int((ledger.get('task_cursors') or {}).get(str(task.get('id') or ''), 0)) if (use_saved_cursor and task['order'] == 'sequential') else 0
            self._prune_finished_for_launch_locked(today_str, now_dt, acc_name)
            self._acquire_account_lock(acc_name)
            prev_runs_entry = copy.deepcopy((self._state.get('runs') or {}).get(acc_name))
            had_prev_run = acc_name in (self._state.get('runs') or {})
            prev_ctx = dict(self._ctxs.get(acc_name) or {})
            had_prev_ctx = acc_name in self._ctxs
            prev_queue = self._pending_queues.get(acc_name)
            prev_primary_acc = self._primary_account
            prev_state_snap = copy.deepcopy(self._state) if not had_prev_run else None
            try:
                if not keep_queue:
                    self._pending_queues.pop(acc_name, None)
                seg_progress = _build_segment_progress(bounds.get('segments'))
                ctx = self._ctx_for(acc_name)
                ctx.update(
                    task=None,
                    task_ref=task,
                    deck_ref=None,
                    segments=bounds.get('segments'),
                    cur_seg_idx=0,
                    cur_seg_sent=0,
                    sent_total=0,
                    planned_total=planned_total,
                    adjusted_rev=0,
                    stop_requested=False,
                    pause_requested=False,
                    sending_now=False,
                    sending_finished=False,
                    cleanup_mode=False,
                    triggered_by_checkin=bool(triggered_by_checkin),
                    scheduled_run=is_sched,
                    window_end_ts=seg0['window_end'].timestamp() if seg0.get('window_end') is not None else None,
                    segment_start_sent=0,
                    segment_end_sent=int(seg0['count']),
                    segment_min_count=int(seg0.get('min_count') or 0),
                    has_more_segments=len(bounds['segments']) > 1,
                    segment_progress=seg_progress,
                    quota_date=str(scheduled_anchor) if scheduled_anchor else None,
                    hard_stop_ts=hard_stop_dt.timestamp() if hard_stop_dt is not None else None,
                    hard_stop_time=hard_stop_time,
                    official_flood_hits=0,
                    send_error_hits=0,
                )
                self._loop = loop
                start_phase = '准备启动预约发言方案' if triggered_by_reservation else (
                    '准备启动定时发言任务' if scheduled_anchor else (
                        '签到完成 · 准备启动关联发言任务' if triggered_by_checkin else '准备启动发言任务'
                    )
                )
                slot = {
                    'run_id': run_id,
                    'account': acc_name,
                    'status': 'running',
                    'phase': start_phase,
                    'task': copy.deepcopy(task),
                    'sent_count': 0,
                    'total_count': planned_total,
                    'deleted_count': 0,
                    'started_at': now_dt.isoformat(timespec='seconds'),
                    'ended_at': None,
                    'next_send_at': None,
                    'stop_reason': '',
                    'risk_error': '',
                    'unmet_conditions': [],
                    'logs': [],
                    'triggered_by_checkin': bool(triggered_by_checkin),
                    'scheduled_run': is_sched,
                    'quota_date': str(scheduled_anchor or today_str),
                    'hard_stop_ts': hard_stop_dt.timestamp() if hard_stop_dt is not None else None,
                    'hard_stop_time': hard_stop_time,
                    'hard_stop_at': hard_stop_dt.isoformat(timespec='seconds') if hard_stop_dt is not None else '',
                    'stopped_by_cutoff': False,
                    'recoverable_failure': False,
                    'auto_retry_count': 0,
                    'next_auto_retry_at': None,
                    'window_constrained': bool(seg0['kind'] == 'window'),
                    'cleanup_mode': False,
                    'pause_requested': False,
                    'sending_now': False,
                    'sending_finished': False,
                    'segment_progress': copy.deepcopy(seg_progress),
                }
                self._state.setdefault('runs', {})[acc_name] = slot
                self._state.update(ledger)
                self._sync_primary_state_locked(preferred_account=acc_name)
                self._save_state()
            except BaseException:
                if prev_state_snap is not None:
                    self._state = prev_state_snap
                else:
                    runs_rb = self._state.setdefault('runs', {})
                    if had_prev_run:
                        runs_rb[acc_name] = prev_runs_entry
                    else:
                        runs_rb.pop(acc_name, None)
                    self._sync_primary_state_locked(preferred_account=prev_primary_acc or None)
                self._primary_account = prev_primary_acc
                if had_prev_ctx:
                    self._ctxs[acc_name] = prev_ctx
                else:
                    self._ctxs.pop(acc_name, None)
                if prev_queue is not None:
                    self._pending_queues[acc_name] = prev_queue
                self._release_account_lock(acc_name)
                raise
        self._attach_loop(acc_name, run_id, task, bounds, cfg, deck_start_index=start_idx, avoid_recent=avoid_recent)
        return run_id

    def start_preset(self, preset_id, cfg, loop, *, visible_ok=True, show_browser=None, triggered_by_checkin=False, ignore_windows=False):
        pid = str(preset_id or '').strip()
        if not pid:
            raise ValueError('请指定发言预设 id')
        tasks = load_tasks(cfg, base_dir=self._base_dir)
        target = next((t for t in tasks if isinstance(t, dict) and str(t.get('id') or '') == pid), None)
        if target is None:
            raise ValueError('找不到指定的已保存发言方案')
        run_task = copy.deepcopy(target)
        if show_browser is not None:
            if not isinstance(show_browser, bool):
                raise ValueError('show_browser 必须是布尔值')
            run_task['show_browser'] = show_browser
        return self.start(
            run_task,
            cfg,
            loop,
            visible_ok=visible_ok,
            triggered_by_checkin=triggered_by_checkin,
            ignore_windows=ignore_windows,
            use_saved_cursor=True,
        )

    def _find_resumable_slot_locked(self, *, account=None, run_id=None, ignore_cutoff=False):
        runs = self._state.get('runs') or {}
        candidates = []
        for acc_k, slot in runs.items():
            if acc_k == CLEANUP_SLOT or not isinstance(slot, dict):
                continue
            if account and acc_k != account:
                continue
            if run_id and slot.get('run_id') != run_id:
                continue
            candidates.append((acc_k, slot))
        if self._primary_account:
            candidates.sort(key=lambda pair: (0 if pair[0] == self._primary_account else 1, pair[1].get('ended_at') or pair[1].get('started_at') or ''), reverse=False)
        for acc_k, slot in candidates:
            st_val = slot.get('status')
            prev_task = slot.get('task')
            sent_now = int(slot.get('sent_count') or 0)
            planned_total = int(slot.get('total_count') or 0)
            has_corpus = bool(isinstance(prev_task, dict) and (prev_task.get('messages') or prev_task.get('corpus_file')))
            if self._slot_can_continue(st_val, slot, sent_now, planned_total, has_corpus, ignore_cutoff=ignore_cutoff):
                return acc_k, slot
        # Fallback for legacy single-run state without runs map
        top_task = self._state.get('task')
        top_corpus = bool(isinstance(top_task, dict) and (top_task.get('messages') or top_task.get('corpus_file')))
        if (
            not candidates
            and isinstance(top_task, dict)
            and (not account or top_task.get('account') == account)
            and (not run_id or self._state.get('run_id') == run_id)
            and self._slot_can_continue(
                self._state.get('status'),
                self._state,
                int(self._state.get('sent_count') or 0),
                int(self._state.get('total_count') or 0),
                top_corpus,
                ignore_cutoff=ignore_cutoff,
            )
        ):
            return str(top_task.get('account') or ''), self._state
        return None, None

    def continue_unfinished(self, cfg, loop, *, visible_ok=True, show_browser=None, account=None, run_id=None, auto_resume=False, auto_retry_attempt=None):
        """Resume an interrupted/stopped/failed run from its sent_count breakpoint."""
        if loop is None or not loop.is_running():
            raise RuntimeError('后台事件循环尚未就绪，请稍后重试')
        if self._is_updating_now():
            raise RuntimeError('系统正在执行自动更新或准备重启，请等待完成后再继续发言')
        if show_browser is not None and not isinstance(show_browser, bool):
            raise ValueError('show_browser 必须是布尔值')
        self._sync_external_state()
        now_dt = local_now(cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        with self._lock:
            if self._is_checkin_busy():
                raise RuntimeError('当前正在执行签到或扫描任务，请等待完成后再继续发言')
            if self._cleanup_active_locked():
                raise RuntimeError('当前正在清理待删消息，请等待完成后再继续发言')
            acc_name, slot = self._find_resumable_slot_locked(account=account, run_id=run_id, ignore_cutoff=bool(auto_resume))
            if slot is None or not acc_name:
                if account and self._is_account_active_locked(account):
                    raise RuntimeError(f'账号「{account}」已有群聊发言任务正在运行，请先停止当前任务')
                if not account and not run_id and self._any_active_locked():
                    raise RuntimeError('已有群聊发言任务正在运行，请先停止当前任务')
                raise ValueError('当前没有可续发的未完成发言任务')
            if self._is_account_active_locked(acc_name):
                raise RuntimeError(f'账号「{acc_name}」已有群聊发言任务正在运行，请先停止当前任务')
            prev_task = slot.get('task')
            if auto_resume and slot.get('stopped_by_cutoff'):
                raise ValueError('原预约发言任务已按每日最晚停止时间正常停止，跳过自动续发')
            if auto_resume and auto_retry_attempt is not None and slot.get('status') == 'failed' and not slot.get('recoverable_failure'):
                raise ValueError('原异常任务已标记为不可自动恢复，跳过自动重试')
            active_win_bounds = None
            slot_hard_ts_pre = slot.get('hard_stop_ts')
            has_unexpired_hs_pre = (slot_hard_ts_pre is not None and now_dt.timestamp() < float(slot_hard_ts_pre) - 5)
            was_win_constrained = (
                bool(slot['window_constrained'])
                if 'window_constrained' in slot
                else bool(isinstance(prev_task, dict) and prev_task.get('windows_enabled', prev_task.get('mode') == 'window'))
            )
            if auto_resume and isinstance(prev_task, dict):
                slot_date = str(slot.get('quota_date') or str(slot.get('started_at') or '')[:10]).strip()
                if was_win_constrained:
                    for w in prev_task.get('windows') or []:
                        if not isinstance(w, dict):
                            continue
                        try:
                            anc, w_start, w_end = active_window_for_now(str(w.get('start_time') or ''), str(w.get('end_time') or ''), now_dt)
                            if anc:
                                active_win_bounds = (
                                    anc,
                                    w_start,
                                    w_end,
                                    max(0, _safe_int(w.get('min_count'), 0)),
                                    f"{w.get('start_time', '')}–{w.get('end_time', '')}",
                                    w,
                                )
                                break
                        except ValueError:
                            continue
                    if active_win_bounds is None:
                        has_upcoming_today = False
                        sp_check = slot.get('segment_progress')
                        if isinstance(sp_check, list):
                            for sp_item in sp_check:
                                if not isinstance(sp_item, dict) or sp_item.get('kind') != 'window':
                                    continue
                                if max(0, _safe_int(sp_item.get('count'), 0) - _safe_int(sp_item.get('sent'), 0)) <= 0:
                                    continue
                                w_chk = sp_item.get('window') if isinstance(sp_item.get('window'), dict) else None
                                if not w_chk or not w_chk.get('start_time') or not w_chk.get('end_time'):
                                    continue
                                try:
                                    resolved_chk = _resolve_same_round_window(
                                        w_chk, slot, now_dt,
                                        has_unexpired_hard_stop=has_unexpired_hs_pre,
                                        hard_stop_ts=slot_hard_ts_pre,
                                    )
                                    if resolved_chk is not None:
                                        has_upcoming_today = True
                                        break
                                except ValueError:
                                    continue
                        if not has_upcoming_today:
                            raise ValueError('原发言任务受指定时间段限制且当前已超出该时间段，跳过跨时段自动续发')
                    if slot_date and slot_date not in (today_str, active_win_bounds[0] if active_win_bounds else today_str) and not has_unexpired_hs_pre:
                        raise ValueError('原中断发言任务已跨日过期，跳过自动续发')
                elif slot_date and slot_date != today_str and not has_unexpired_hs_pre:
                    raise ValueError('原中断发言任务非当日记录，跳过跨日自动续发')
            sent_now = int(slot.get('sent_count') or 0)
            planned_total = int(slot.get('total_count') or 0)
            rem_count = planned_total - sent_now
            inherited_trig = bool(slot.get('triggered_by_checkin', False))
            run_task = copy.deepcopy(prev_task)
            if show_browser is not None:
                run_task['show_browser'] = bool(show_browser)
            validated_task, _ = validate_messager_task(
                run_task,
                cfg,
                now_dt=now_dt,
                for_start=True,
                ignore_windows=True,
                ignore_checkin_buffer=inherited_trig,
                base_dir=self._base_dir,
            )
            validated_task['show_browser'] = bool(validated_task['show_browser'] and visible_ok)
            account_obj = next((a for a in cfg.get('accounts', []) if a.get('name') == validated_task['account']), None)
            if account_obj is None:
                raise ValueError('找不到指定的发送账号')
            self._assert_account_authorized_prelaunch(acc_name, cfg)
            new_run_id = uuid.uuid4().hex[:12]
            ledger = self._ledger_copy(today_str=today_str)
            rkey = str(validated_task.get('id') or '').strip() or target_key(validated_task['account'], validated_task['chat'])
            avoid_recent = list((ledger.get('recent_sent_texts') or {}).get(rkey) or [])
            existing_logs = list(slot.get('logs') or [])
            existing_deleted = int(slot.get('deleted_count') or 0)
            cand_hard_ts = slot.get('hard_stop_ts')
            cand_hard_time = str(slot.get('hard_stop_time') or '')
            cand_hard_at = str(slot.get('hard_stop_at') or '')
            eff_stop_task = str(
                validated_task.get('stop_time')
                or ((validated_task.get('reservation') or {}).get('stop_time') if isinstance(validated_task.get('reservation'), dict) else '')
                or cand_hard_time
                or ''
            ).strip()
            if cand_hard_ts is None and eff_stop_task:
                if auto_resume:
                    prev_res = (prev_task.get('reservation') if isinstance(prev_task, dict) and isinstance(prev_task.get('reservation'), dict) else {})
                    anchor_hint = str(slot.get('quota_date') or str(slot.get('started_at') or '')[:10] or today_str)
                    started_iso = str(slot.get('started_at') or '').strip()
                    ref_started = None
                    if started_iso:
                        try:
                            ref_started = datetime.fromisoformat(started_iso)
                            if ref_started.tzinfo is None and now_dt.tzinfo is not None:
                                ref_started = ref_started.replace(tzinfo=now_dt.tzinfo)
                        except ValueError:
                            ref_started = None
                    anchor_st = str(prev_res.get('start_time') or '') if (slot.get('scheduled_run') and prev_res.get('enabled')) else ''
                    hs_dt = resolve_task_stop_dt(
                        eff_stop_task,
                        ref_started or now_dt,
                        anchor_date=anchor_hint if anchor_st else None,
                        anchor_start_hhmm=anchor_st,
                        tzinfo=now_dt.tzinfo,
                    )
                    if hs_dt is not None:
                        cand_hard_ts = hs_dt.timestamp()
                        cand_hard_time = eff_stop_task
                        cand_hard_at = hs_dt.isoformat(timespec='seconds')
                else:
                    hs_dt = resolve_task_stop_dt(eff_stop_task, now_dt, tzinfo=now_dt.tzinfo)
                    if hs_dt is not None:
                        cand_hard_ts = hs_dt.timestamp()
                        cand_hard_time = eff_stop_task
                        cand_hard_at = hs_dt.isoformat(timespec='seconds')
            cont_hard_ts = None
            cont_hard_time = ''
            cont_hard_at = ''
            if cand_hard_ts is not None:
                if now_dt.timestamp() >= float(cand_hard_ts) - 5:
                    if auto_resume:
                        raise ValueError('原发言任务已超过设定的每日最晚停止时间，跳过自动续发')
                    if eff_stop_task:
                        hs_next = resolve_task_stop_dt(eff_stop_task, now_dt, tzinfo=now_dt.tzinfo)
                        if hs_next is not None:
                            cont_hard_ts = hs_next.timestamp()
                            cont_hard_time = eff_stop_task
                            cont_hard_at = hs_next.isoformat(timespec='seconds')
                else:
                    cont_hard_ts = float(cand_hard_ts)
                    cont_hard_time = cand_hard_time or eff_stop_task
                    cont_hard_at = cand_hard_at or datetime.fromtimestamp(cont_hard_ts, tz=now_dt.tzinfo).isoformat(timespec='seconds')
            rebuilt_segs = _rebuild_resumable_segments(
                slot,
                prev_task if isinstance(prev_task, dict) else validated_task,
                rem_count,
                now_dt,
                active_win_bounds,
                has_unexpired_hard_stop=(cont_hard_ts is not None),
                hard_stop_ts=cont_hard_ts,
            )
            if rebuilt_segs:
                seg0 = rebuilt_segs[0]
                bounds = {
                    'window_start': seg0.get('window_start'),
                    'window_end': seg0.get('window_end'),
                    'segments': rebuilt_segs,
                }
                ctx_win_end_ts = seg0['window_end'].timestamp() if seg0.get('window_end') is not None else None
                ctx_seg_min = max(0, _safe_int(seg0.get('min_count'), 0))
                ctx_sched_run = bool(
                    slot.get('scheduled_run')
                    or (isinstance(prev_task, dict) and (
                        prev_task.get('daily_enabled')
                        or prev_task.get('once_enabled')
                        or prev_task.get('has_reservation')
                        or (isinstance(prev_task.get('reservation'), dict) and prev_task['reservation'].get('enabled'))
                    ))
                )
                ctx_quota_date = str(slot.get('quota_date') or (active_win_bounds[0] if active_win_bounds else today_str))
            elif active_win_bounds is not None:
                anc, w_start, w_end, w_min, w_label, w_obj = active_win_bounds
                if _elapsed_sec(w_end, now_dt) < 5:
                    raise ValueError('原发言任务受指定时间段限制且当前时间段即将结束，跳过自动续发')
                bounds = {
                    'window_start': w_start,
                    'window_end': w_end,
                    'segments': [{
                        'kind': 'window',
                        'window': w_obj,
                        'window_label': w_label,
                        'count': rem_count,
                        'min_count': w_min,
                        'window_start': w_start,
                        'window_end': w_end,
                    }],
                }
                ctx_win_end_ts = w_end.timestamp()
                ctx_seg_min = w_min
                ctx_sched_run = bool(
                    slot.get('scheduled_run')
                    or prev_task.get('daily_enabled')
                    or prev_task.get('once_enabled')
                    or prev_task.get('has_reservation')
                    or (isinstance(prev_task.get('reservation'), dict) and prev_task['reservation'].get('enabled'))
                )
                ctx_quota_date = str(slot.get('quota_date') or anc)
            else:
                bounds = {
                    'window_start': None,
                    'window_end': None,
                    'segments': [{'kind': 'immediate', 'count': rem_count, 'window_start': None, 'window_end': None}],
                }
                ctx_win_end_ts = None
                ctx_seg_min = 0
                ctx_sched_run = bool(slot.get('scheduled_run', False))
                ctx_quota_date = str(slot.get('quota_date') or today_str)
            segs_list = bounds['segments']
            new_planned = sent_now + sum(int(s['count']) for s in segs_list)
            planned_total = new_planned
            rem_count = planned_total - sent_now
            seg_progress = _build_segment_progress(segs_list)
            self._prune_finished_for_launch_locked(today_str, now_dt, acc_name, own_started_at=slot.get('started_at'))
            self._acquire_account_lock(acc_name)
            prev_runs_entry = copy.deepcopy((self._state.get('runs') or {}).get(acc_name))
            had_prev_run = acc_name in (self._state.get('runs') or {})
            prev_ctx = dict(self._ctxs.get(acc_name) or {})
            had_prev_ctx = acc_name in self._ctxs
            prev_queue = self._pending_queues.get(acc_name)
            prev_primary_acc = self._primary_account
            prev_state_snap = copy.deepcopy(self._state)
            try:
                self._pending_queues.pop(acc_name, None)
                ctx = self._ctx_for(acc_name)
                ctx.update(
                    task=None,
                    task_ref=validated_task,
                    deck_ref=None,
                    segments=segs_list,
                    cur_seg_idx=0,
                    cur_seg_sent=0,
                    sent_total=sent_now,
                    planned_total=planned_total,
                    adjusted_rev=0,
                    stop_requested=False,
                    pause_requested=False,
                    sending_now=False,
                    sending_finished=False,
                    cleanup_mode=False,
                    triggered_by_checkin=inherited_trig,
                    scheduled_run=ctx_sched_run,
                    window_end_ts=ctx_win_end_ts,
                    segment_start_sent=sent_now,
                    segment_end_sent=sent_now + int(segs_list[0]['count']),
                    segment_min_count=ctx_seg_min,
                    has_more_segments=len(segs_list) > 1,
                    segment_progress=seg_progress,
                    quota_date=ctx_quota_date,
                    hard_stop_ts=cont_hard_ts,
                    hard_stop_time=cont_hard_time,
                    official_flood_hits=0,
                    send_error_hits=0,
                )
                if cont_hard_ts is not None:
                    bounds['hard_stop_ts'] = cont_hard_ts
                    bounds['hard_stop_time'] = cont_hard_time
                self._loop = loop
                retry_num = int(auto_retry_attempt) if (auto_resume and auto_retry_attempt is not None) else 0
                cont_phase = (
                    f'自动重试续发（第 {retry_num}/{MAX_AUTO_RESUME_RETRIES} 次，从第 {sent_now + 1} / {planned_total} 条继续，剩余 {rem_count} 条）'
                    if retry_num > 0
                    else (
                        f'断点续发（重新开始 {planned_total} 条）'
                        if sent_now == 0
                        else f'断点续发（从第 {sent_now + 1} / {planned_total} 条继续，剩余 {rem_count} 条）'
                    )
                )
                new_slot = {
                    'run_id': new_run_id,
                    'account': acc_name,
                    'status': 'running',
                    'phase': cont_phase,
                    'task': copy.deepcopy(validated_task),
                    'sent_count': sent_now,
                    'total_count': planned_total,
                    'deleted_count': existing_deleted,
                    'started_at': slot.get('started_at') or now_dt.isoformat(timespec='seconds'),
                    'ended_at': None,
                    'next_send_at': None,
                    'stop_reason': '',
                    'risk_error': '',
                    'unmet_conditions': [],
                    'logs': existing_logs[-MAX_LOG_ENTRIES:],
                    'triggered_by_checkin': inherited_trig,
                    'scheduled_run': ctx_sched_run,
                    'quota_date': ctx_quota_date,
                    'hard_stop_ts': cont_hard_ts,
                    'hard_stop_time': cont_hard_time,
                    'hard_stop_at': cont_hard_at,
                    'stopped_by_cutoff': False,
                    'recoverable_failure': False,
                    'auto_retry_count': retry_num,
                    'next_auto_retry_at': None,
                    'window_constrained': bool(segs_list[0].get('kind') == 'window'),
                    'cleanup_mode': False,
                    'pause_requested': False,
                    'sending_now': False,
                    'sending_finished': False,
                    'segment_progress': copy.deepcopy(seg_progress),
                }
                self._state.setdefault('runs', {})[acc_name] = new_slot
                self._state.update(ledger)
                self._sync_primary_state_locked(preferred_account=acc_name)
                cursor_start = (
                    int((ledger.get('task_cursors') or {}).get(str(validated_task.get('id') or ''), sent_now))
                    if validated_task.get('order') == 'sequential'
                    else sent_now
                )
                self._save_state()
            except BaseException:
                self._state = prev_state_snap
                self._primary_account = prev_primary_acc
                if had_prev_run and acc_name in (self._state.get('runs') or {}):
                    self._state['runs'][acc_name] = prev_runs_entry
                if had_prev_ctx:
                    self._ctxs[acc_name] = prev_ctx
                else:
                    self._ctxs.pop(acc_name, None)
                if prev_queue is not None:
                    self._pending_queues[acc_name] = prev_queue
                self._release_account_lock(acc_name)
                raise
        self._attach_loop(acc_name, new_run_id, validated_task, bounds, cfg, initial_sent=sent_now, deck_start_index=cursor_start, avoid_recent=avoid_recent)
        return new_run_id

    def resume_boot_interrupted(self, cfg, loop, *, visible_ok=True, show_browser=None):
        """Auto-resume interrupted messager slots on startup; defer transient errors to scheduler_tick."""
        sch = cfg.get('schedule') if isinstance(cfg, dict) else {}
        if isinstance(sch, dict) and not sch.get('auto_resume_messager', True):
            return []
        resumed = []
        now_dt = local_now(cfg)
        for run_item in self.summary(cfg).get('runs') or []:
            if run_item.get('status') not in {'interrupted', 'failed'}:
                continue
            if run_item.get('auto_resume_blocked'):
                continue
            if run_item.get('status') == 'failed' and not run_item.get('recoverable_failure'):
                continue
            if not run_item.get('can_continue'):
                continue
            acc_name = run_item.get('account') or None
            cur_retry = int(run_item.get('auto_retry_count') or 0)
            try:
                rid = self.continue_unfinished(
                    cfg,
                    loop,
                    visible_ok=visible_ok,
                    show_browser=show_browser,
                    account=acc_name,
                    auto_resume=True,
                    auto_retry_attempt=cur_retry + 1 if run_item.get('status') == 'failed' else 0,
                )
                resumed.append(acc_name or '')
                log.info('[断点自动恢复] 已自动接续中断的群聊发言任务（账号：%s，run_id=%s）', acc_name or '默认', rid)
            except MessagerAuthError as auth_err:
                log.warning('[断点自动恢复] 账号「%s」暂未通过发言授权校验，停止自动接续：%s', acc_name or '默认', auth_err)
                if not auth_err.retryable:
                    with self._lock:
                        s_drop = (self._state.get('runs') or {}).get(acc_name or '')
                        if isinstance(s_drop, dict):
                            s_drop['recoverable_failure'] = False
                            s_drop['next_auto_retry_at'] = None
                            s_drop['auto_retry_count'] = MAX_AUTO_RESUME_RETRIES
                            self._sync_primary_state_locked()
                            self._save_state()
            except ValueError as resume_err:
                if _is_non_retryable_resume_error(resume_err):
                    log.warning('[断点自动恢复] 跳过自动接续（账号：%s）：%s', acc_name or '默认', resume_err)
                    with self._lock:
                        s_drop = (self._state.get('runs') or {}).get(acc_name or '')
                        if isinstance(s_drop, dict):
                            s_drop['recoverable_failure'] = False
                            s_drop['next_auto_retry_at'] = None
                            s_drop['auto_retry_count'] = MAX_AUTO_RESUME_RETRIES
                            self._sync_primary_state_locked()
                            self._save_state()
                else:
                    log.warning('[断点自动恢复] 当前处于保护期或资源暂忙，30 秒后重试自动接续（账号：%s）：%s', acc_name or '默认', resume_err)
                    with self._lock:
                        s_defer = (self._state.get('runs') or {}).get(acc_name or '')
                        if isinstance(s_defer, dict):
                            s_defer['recoverable_failure'] = True
                            s_defer['next_auto_retry_at'] = (now_dt + timedelta(seconds=30)).isoformat(timespec='seconds')
                            self._sync_primary_state_locked()
                            self._save_state()
            except Exception as resume_err:
                log.warning('[断点自动恢复] 启动即接续暂未就绪，将在 30 秒后自动重试（账号：%s）：%s', acc_name or '默认', resume_err)
                with self._lock:
                    s_defer = (self._state.get('runs') or {}).get(acc_name or '')
                    if isinstance(s_defer, dict):
                        s_defer['recoverable_failure'] = True
                        s_defer['next_auto_retry_at'] = (now_dt + timedelta(seconds=30)).isoformat(timespec='seconds')
                        self._sync_primary_state_locked()
                        self._save_state()
        return resumed

    def _queue_has_run_key_locked(self, account, task_id, run_key=None):
        for item in self._pending_queues.get(str(account or ''), ()):
            t_obj = item[0] if isinstance(item, tuple) and item else None
            kw = item[3] if (isinstance(item, tuple) and len(item) > 3 and isinstance(item[3], dict)) else {}
            if run_key and kw.get('scheduled_run_key') == run_key:
                return True
            if isinstance(t_obj, dict) and t_obj.get('id') == task_id and not run_key:
                return True
        return False

    def _drain_pending_queues(self, cfg, loop, *, visible_ok=True):
        """Start queued per-account tasks (including due reservations queued while busy) whenever accounts become idle."""
        if loop is None or not loop.is_running():
            return []
        started = []
        once_markers_to_consume = []
        with self._lock:
            if self._is_checkin_busy() or self._cleanup_active_locked():
                return []
            now_dt = local_now(cfg)
            in_buf = checkin_buffer_wait_seconds(cfg, now_dt=now_dt, base_dir=self._base_dir) > 0
            for acc in list(self._pending_queues.keys()):
                if self._is_account_active_locked(acc) or self._is_account_busy(acc):
                    continue
                acc_q = self._pending_queues.get(acc) or []
                while acc_q:
                    head = acc_q[0]
                    next_task, next_trig = head[0], bool(head[1])
                    next_sched = bool(head[2]) if len(head) > 2 else True
                    extra_kw = dict(head[3]) if (len(head) > 3 and isinstance(head[3], dict)) else {}
                    if in_buf and not next_trig and not extra_kw.get('ignore_checkin_buffer'):
                        break
                    acc_q.pop(0)
                    expires_at_ts = extra_kw.pop('_expires_at_ts', None)
                    consume_scheme = extra_kw.pop('_consume_once_scheme', None)
                    consume_win = extra_kw.pop('_consume_once_window', None)
                    if expires_at_ts is not None and now_dt.timestamp() >= float(expires_at_ts):
                        rk_exp = extra_kw.get('scheduled_run_key')
                        anc_exp = extra_kw.get('scheduled_anchor')
                        if rk_exp and anc_exp:
                            self._state.setdefault('daily_runs', {})[rk_exp] = {
                                'last_date': str(anc_exp),
                                'status': 'missed_window',
                                'started_at': now_dt.isoformat(timespec='seconds'),
                            }
                            self._save_state()
                        if consume_scheme:
                            once_markers_to_consume.append(('scheme', consume_scheme))
                        if consume_win:
                            once_markers_to_consume.append(('window', consume_win))
                        log.warning('[群聊发言] [%s] 排队中的预约/时段任务「%s」已超过启动时间窗，已跳过', acc, next_task.get('name') or next_task.get('chat'))
                        continue
                    if 'caller_visible_ok' in extra_kw:
                        vis_flag = bool(extra_kw.pop('caller_visible_ok')) and visible_ok
                    elif extra_kw.pop('use_caller_visible_ok', False):
                        vis_flag = visible_ok
                    else:
                        vis_flag = bool(next_task.get('show_browser', True)) and visible_ok
                    try:
                        rid = self.start(
                            next_task,
                            cfg,
                            loop,
                            visible_ok=vis_flag,
                            triggered_by_checkin=next_trig,
                            scheduled_run=next_sched,
                            keep_queue=True,
                            use_saved_cursor=True,
                            **_filter_start_kwargs(extra_kw),
                        )
                        started.append(rid)
                        if consume_scheme:
                            once_markers_to_consume.append(('scheme', consume_scheme))
                        if consume_win:
                            once_markers_to_consume.append(('window', consume_win))
                        break
                    except Exception as err:
                        log.warning('[群聊发言] [%s] 出队启动任务「%s」未完成，已跳过：%s', acc, next_task.get('name') or next_task.get('chat'), err)
                if not acc_q:
                    self._pending_queues.pop(acc, None)
        _consume_once_markers(self, once_markers_to_consume)
        return started

    def enqueue_checkin_tasks(self, cfg, loop, *, accounts=None, visible_ok=True, show_browser=None, triggered_by_checkin=True, scheduled_run=True):
        if loop is None or not loop.is_running():
            raise RuntimeError('后台事件循环尚未就绪，请稍后重试')
        self._sync_external_state()
        now_dt = local_now(cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        account_set = {str(a) for a in accounts} if accounts else None
        tasks = load_tasks(cfg, base_dir=self._base_dir)
        once_schemes_to_consume = []
        once_windows_to_consume = []
        with self._lock:
            existing_ids = {
                t.get('id')
                for t, _ in self._pending_queue
                if isinstance(t, dict) and t.get('id')
            }
            for slot in (self._state.get('runs') or {}).values():
                if isinstance(slot, dict) and slot.get('status') in ACTIVE_STATUSES:
                    cid = (slot.get('task') or {}).get('id')
                    if cid:
                        existing_ids.add(cid)
            if self._state.get('status') in ACTIVE_STATUSES:
                cur_id = (self._state.get('task') or {}).get('id')
                if cur_id:
                    existing_ids.add(cur_id)
            task_daily = (self._state.get('task_daily_counts') or {}).get(today_str) or {}
            daily_runs = self._state.get('daily_runs') or {}
            by_account = {}
            acc_task_ids = {}
            all_ids = []
            deferred_ids = []
            auth_skipped_reasons = []
            for raw_t in tasks:
                if not isinstance(raw_t, dict) or not raw_t.get('join_checkin'):
                    continue
                if account_set is not None and raw_t.get('account') not in account_set:
                    continue
                try:
                    clean, _ = validate_messager_task(raw_t, cfg, for_start=False, allow_manual_checkin_gap=True, base_dir=self._base_dir)
                except ValueError as err:
                    log.warning('[群聊发言] 跳过无效的签到关联预设「%s」：%s', raw_t.get('name') or raw_t.get('chat'), err)
                    continue
                if clean['id'] in existing_ids:
                    continue
                auth_res = self._auth.check_account_prelaunch(clean['account'], cfg=cfg)
                if not auth_res.get('authorized'):
                    auth_reason = auth_res.get('reason') or f"账号「{clean['account']}」未获得自动发言授权"
                    auth_skipped_reasons.append(auth_reason)
                    self._log_auth_skip_throttled('[签到联动发言]', clean['account'], clean['id'], auth_reason)
                    continue
                sent_today = int(task_daily.get(clean['id']) or 0)
                scheme_res = clean.get('reservation') if isinstance(clean.get('reservation'), dict) else {}

                # 1) 整套方案已开启预约：严格按预约方案日期与启动窗执行，绝不在签到后抹除预约提前抢跑
                if scheme_res.get('enabled'):
                    scheme_rk = f"{clean['id']}::__scheme__"
                    scheme_claimed = daily_runs.get(scheme_rk) or {}
                    scheme_claimed_date = str(scheme_claimed.get('last_date') or '') if isinstance(scheme_claimed, dict) else ''
                    due_now = False
                    s_anchor = ''
                    try:
                        s_anchor, _, s_end, _, s_active, s_due, s_exp = resolve_next_scheme_reservation(
                            clean['id'], scheme_res, now_dt, claimed_date=scheme_claimed_date,
                        )
                        if not s_exp and s_active and s_due and scheme_claimed_date < s_anchor:
                            due_now = True
                    except ValueError:
                        due_now = False
                    if not due_now:
                        deferred_ids.append(clean['id'])
                        log.info(
                            '[签到联动发言] 关联预设「%s」已配置预约方案（%s–%s），将严格按预约时间执行，不在签到后提前发送',
                            clean['name'], scheme_res.get('start_time'), scheme_res.get('end_time'),
                        )
                        continue
                    sent_for_anchor = int(((self._state.get('task_daily_counts') or {}).get(s_anchor) or {}).get(clean['id']) or 0)
                    if int(clean['total_count']) - sent_for_anchor <= 0:
                        continue
                    run_task = copy.deepcopy(clean)
                    if show_browser is not None:
                        run_task['show_browser'] = bool(show_browser)
                    run_task['show_browser'] = bool(run_task.get('show_browser', True) and visible_ok)
                    extra_kw = {
                        'scheduled_anchor': s_anchor,
                        'scheduled_run_key': scheme_rk,
                        'triggered_by_reservation': True,
                        'ignore_checkin_buffer': bool(triggered_by_checkin),
                        '_expires_at_ts': s_end.timestamp(),
                    }
                    if str(scheme_res.get('schedule_mode') or '').lower() == 'once':
                        extra_kw['_consume_once_scheme'] = clean['id']
                    by_account.setdefault(run_task['account'], []).append((run_task, bool(triggered_by_checkin), True, extra_kw))
                    acc_task_ids.setdefault(run_task['account'], []).append(clean['id'])
                    existing_ids.add(clean['id'])
                    all_ids.append(clean['id'])
                    continue

                # 2) 未开整套预约但启用了指定时间段：严格遵守各子时段，绝不将 windows_enabled 抹为 False 抢跑子时段配额
                if clean.get('windows_enabled'):
                    sched_wins = iter_scheduled_windows(clean, include_once=True, include_checkin_linked=True)
                    wins_list = [w for w in (clean.get('windows') or []) if isinstance(w, dict)]
                    win_sum = sum(max(0, _safe_int(w.get('count'), 0)) for w in wins_list)
                    imm_quota = max(0, int(clean['total_count']) - win_sum)
                    claimed_win_quota = sum(
                        max(0, _safe_int(w.get('count'), 0))
                        for w in wins_list
                        if str((daily_runs.get(f"{clean['id']}::{w.get('id')}") or {}).get('last_date') or '') == today_str
                    )
                    unclaimed_win_quota = max(0, win_sum - claimed_win_quota)
                    rem_total = max(0, int(clean['total_count']) - sent_today)
                    if rem_total <= 0:
                        continue
                    eff_mpm = max(0, _safe_int(clean.get('max_per_minute'), DEFAULT_MAX_PER_MINUTE))
                    # 检查当前时刻是否恰好落在某个尚未认领的活跃子时段内
                    due_win_item = None
                    for sw in sched_wins:
                        rk = f"{clean['id']}::{sw['id']}"
                        claimed = daily_runs.get(rk) or {}
                        try:
                            anchor_d, w_start, w_end, is_act = resolve_next_window_anchor(sw, now_dt)
                        except ValueError:
                            continue
                        if not is_act or str(claimed.get('last_date') or '') >= anchor_d:
                            continue
                        sent_anc = int(((self._state.get('task_daily_counts') or {}).get(anchor_d) or {}).get(clean['id']) or 0)
                        rem_anc = max(0, int(clean['total_count']) - sent_anc)
                        if rem_anc <= 0:
                            continue
                        target_here = min(_safe_int(sw.get('count'), rem_anc), rem_anc)
                        eff_sec = _elapsed_sec(w_end, now_dt)
                        eff_min = float(clean['interval_min_seconds'])
                        w_min = max(0, _safe_int(sw.get('min_count'), 0))
                        if eff_sec >= 5 and target_here <= _max_messages_for_duration(eff_sec, eff_min, eff_mpm):
                            if w_min <= 0 or target_here >= w_min:
                                due_win_item = (sw, rk, anchor_d, target_here)
                                break
                    added_win = False
                    if due_win_item is not None:
                        sw, rk, anchor_d, target_here = due_win_item
                        run_task = copy.deepcopy(clean)
                        if show_browser is not None:
                            run_task['show_browser'] = bool(show_browser)
                        run_task['show_browser'] = bool(run_task.get('show_browser', True) and visible_ok)
                        extra_kw = {
                            'scheduled_anchor': anchor_d,
                            'scheduled_run_key': rk,
                            'scheduled_window': {**sw, 'count': target_here},
                            'ignore_checkin_buffer': bool(triggered_by_checkin),
                        }
                        if _win_schedule_mode(sw) == 'once':
                            extra_kw['_consume_once_window'] = (clean['id'], sw['id'])
                        by_account.setdefault(run_task['account'], []).append((run_task, bool(triggered_by_checkin), True, extra_kw))
                        acc_task_ids.setdefault(run_task['account'], []).append(clean['id'])
                        added_win = True
                    # 计算未被任何时间段包裹的纯即时配额余量（即使刚刚已安排活跃子时段，也不丢弃未安排的即时余量）
                    imm_rem = max(0, min(imm_quota, rem_total - unclaimed_win_quota))
                    if imm_rem > 0:
                        run_task = copy.deepcopy(clean)
                        run_task['windows_enabled'] = False
                        run_task['mode'] = 'interval'
                        run_task['daily_enabled'] = False
                        run_task['once_enabled'] = False
                        run_task['has_reservation'] = False
                        run_task['total_count'] = imm_rem
                        if show_browser is not None:
                            run_task['show_browser'] = bool(show_browser)
                        run_task['show_browser'] = bool(run_task.get('show_browser', True) and visible_ok)
                        by_account.setdefault(run_task['account'], []).append((run_task, bool(triggered_by_checkin), bool(scheduled_run), {}))
                        acc_task_ids.setdefault(run_task['account'], []).append(clean['id'])
                    if added_win or imm_rem > 0:
                        existing_ids.add(clean['id'])
                        all_ids.append(clean['id'])
                    else:
                        deferred_ids.append(clean['id'])
                        log.info(
                            '[签到联动发言] 关联预设「%s」已设定发送时间段，各时段配额将严格在对应时间段自动执行',
                            clean['name'],
                        )
                    continue

                # 3) 纯随签到即发模式（无方案预约、无指定时间段）
                rem = max(0, int(clean['total_count']) - sent_today)
                if rem <= 0:
                    continue
                run_task = copy.deepcopy(clean)
                run_task['windows_enabled'] = False
                run_task['mode'] = 'interval'
                run_task['daily_enabled'] = False
                run_task['once_enabled'] = False
                run_task['has_reservation'] = False
                run_task['total_count'] = rem
                if show_browser is not None:
                    run_task['show_browser'] = bool(show_browser)
                run_task['show_browser'] = bool(run_task.get('show_browser', True) and visible_ok)
                by_account.setdefault(run_task['account'], []).append((run_task, bool(triggered_by_checkin), bool(scheduled_run), {}))
                acc_task_ids.setdefault(run_task['account'], []).append(clean['id'])
                existing_ids.add(clean['id'])
                all_ids.append(clean['id'])

            if not all_ids:
                return {
                    'started': False,
                    'queued': 0,
                    'task_ids': [],
                    'deferred': len(deferred_ids),
                    'deferred_ids': deferred_ids,
                    'auth_skipped': len(auth_skipped_reasons),
                    'auth_skipped_reasons': auth_skipped_reasons,
                }

            started_ids = []
            succeeded_accounts = set()
            succeeded_task_ids = set()
            failed_task_ids = set()
            for acc, acc_items in by_account.items():
                if self._is_account_active_locked(acc) or self._is_account_busy(acc) or self._cleanup_active_locked():
                    self._pending_queues.setdefault(acc, []).extend(acc_items)
                    succeeded_accounts.add(acc)
                    succeeded_task_ids.update(acc_task_ids.get(acc, []))
                    continue
                q = self._pending_queues.setdefault(acc, [])
                prev_len = len(q)
                started_this_acc = False
                acc_ids_list = acc_task_ids.get(acc, [])
                for item_idx, item in enumerate(acc_items):
                    it_task, it_trig, it_sched = item[0], item[1], item[2]
                    it_kw = dict(item[3]) if (len(item) > 3 and isinstance(item[3], dict)) else {}
                    consume_scheme = it_kw.pop('_consume_once_scheme', None)
                    consume_win = it_kw.pop('_consume_once_window', None)
                    rem_items = acc_items[item_idx + 1:]
                    q.extend(rem_items)
                    try:
                        rid = self.start(
                            it_task,
                            cfg,
                            loop,
                            visible_ok=visible_ok,
                            triggered_by_checkin=it_trig,
                            scheduled_run=it_sched,
                            keep_queue=True,
                            use_saved_cursor=True,
                            **_filter_start_kwargs(it_kw),
                        )
                        started_ids.append(rid)
                        succeeded_accounts.add(acc)
                        succeeded_task_ids.update(acc_ids_list[item_idx:])
                        started_this_acc = True
                        if consume_scheme:
                            once_schemes_to_consume.append((acc, consume_scheme))
                        if consume_win and isinstance(consume_win, (tuple, list)) and len(consume_win) == 2:
                            once_windows_to_consume.append((acc, consume_win[0], consume_win[1]))
                        break
                    except BaseException as err:
                        del q[prev_len:]
                        if isinstance(err, (KeyboardInterrupt, SystemExit)):
                            raise
                        if item_idx < len(acc_ids_list):
                            failed_task_ids.add(acc_ids_list[item_idx])
                        log.warning('[签到联动发言] 账号「%s」预设启动失败，继续尝试后续预设：%s', acc, err)
                if not started_this_acc:
                    log.warning('[签到联动发言] 账号「%s」本轮无可启动预设，已跳过并继续其余账号', acc)
            truly_failed = failed_task_ids - succeeded_task_ids
            if truly_failed:
                all_ids = [tid for tid in all_ids if tid not in truly_failed]
        for acc, tid in once_schemes_to_consume:
            if acc in succeeded_accounts:
                self._mark_once_scheme_consumed(tid)
        for acc, tid, wid in once_windows_to_consume:
            if acc in succeeded_accounts:
                self._mark_once_window_consumed(tid, wid)
        return {
            'started': bool(started_ids),
            'run_id': started_ids[0] if started_ids else None,
            'run_ids': started_ids,
            'queued': len(all_ids),
            'task_ids': all_ids,
            'deferred': len(deferred_ids),
            'deferred_ids': deferred_ids,
            'auth_skipped': len(auth_skipped_reasons),
            'auth_skipped_reasons': auth_skipped_reasons,
        }

    def _mark_once_scheme_consumed(self, task_id):
        """Reset a consumed or expired whole-scheme once reservation back to manual while preserving daily_runs audit."""
        with self._lock:
            tasks = load_tasks(base_dir=self._base_dir)
            changed = False
            for t in tasks:
                if not isinstance(t, dict) or str(t.get('id') or '') != str(task_id or ''):
                    continue
                res = t.get('reservation')
                if isinstance(res, dict) and res.get('enabled') and str(res.get('schedule_mode') or '').lower() == 'once':
                    res['enabled'] = False
                    res['schedule_mode'] = 'manual'
                    res.pop('once_anchor_date', None)
                    t['has_reservation'] = bool(t.get('daily_enabled') or t.get('once_enabled'))
                    changed = True
            if changed:
                save_tasks_file(tasks, base_dir=self._base_dir)

    def _mark_once_window_consumed(self, task_id, win_id):
        """Reset a consumed or expired once-reservation window back to manual while preserving daily_runs audit."""
        with self._lock:
            tasks = load_tasks(base_dir=self._base_dir)
            changed = False
            for t in tasks:
                if not isinstance(t, dict) or str(t.get('id') or '') != str(task_id or ''):
                    continue
                wins = t.get('windows')
                res_on = bool(isinstance(t.get('reservation'), dict) and t['reservation'].get('enabled'))
                if isinstance(wins, list) and wins:
                    for w in wins:
                        if isinstance(w, dict) and str(w.get('id') or '') == str(win_id or '') and _win_schedule_mode(w) == 'once':
                            w['schedule_mode'] = 'manual'
                            w['once_enabled'] = False
                            w['daily_enabled'] = False
                            w.pop('once_anchor_date', None)
                            changed = True
                    if changed:
                        t['once_enabled'] = any(_win_schedule_mode(w) == 'once' for w in wins if isinstance(w, dict))
                        t['daily_enabled'] = any(_win_schedule_mode(w) == 'daily' for w in wins if isinstance(w, dict))
                        t['has_reservation'] = bool(res_on or t['once_enabled'] or t['daily_enabled'])
                elif t.get('once_enabled'):
                    t['once_enabled'] = False
                    t['has_reservation'] = bool(res_on or t.get('daily_enabled'))
                    changed = True
            if changed:
                save_tasks_file(tasks, base_dir=self._base_dir)

    def scheduler_tick(self, loop, *, visible_ok=True):
        """Check whole-scheme reservations and independent daily/once sub-windows per account in parallel."""
        if loop is None or not loop.is_running():
            return False
        if self._is_updating_now():
            return False
        self._sync_external_state()
        cfg = self._safe_cfg()
        if validate_config(cfg):
            return False
        now_dt = local_now(cfg)
        buf_wait = checkin_buffer_wait_seconds(cfg, now_dt=now_dt, base_dir=self._base_dir)
        in_buffer = buf_wait > 0
        triggered_any = False

        if not in_buffer:
            drained = self._drain_pending_queues(cfg, loop, visible_ok=visible_ok)
            if drained:
                triggered_any = True

        with self._lock:
            checkin_or_cleanup_busy = bool(self._is_checkin_busy() or self._cleanup_active_locked())
            tasks = load_tasks(cfg, base_dir=self._base_dir)
            daily_runs = dict(self._state.get('daily_runs') or {})
            task_daily_map = copy.deepcopy(self._state.get('task_daily_counts') or {})

        sys_blocked = bool(in_buffer or checkin_or_cleanup_busy)

        # Pass 1: Whole-scheme reservations (per-account isolation + automatic queueing when account/system is busy)
        for raw_task in tasks:
            if not isinstance(raw_task, dict):
                continue
            raw_res = raw_task.get('reservation')
            if not (isinstance(raw_res, dict) and raw_res.get('enabled')):
                continue
            try:
                task, _ = validate_messager_task(raw_task, cfg, for_start=False, allow_manual_checkin_gap=True, base_dir=self._base_dir)
            except ValueError as err:
                log.warning('[群聊预约] 跳过冲突预设「%s」：%s', raw_task.get('name') or raw_task.get('chat'), err)
                continue
            res_cfg = task.get('reservation') or {}
            if not res_cfg.get('enabled'):
                continue
            smode = str(res_cfg.get('schedule_mode') or 'once').lower()
            scheme_run_key = f"{task['id']}::__scheme__"
            claimed = daily_runs.get(scheme_run_key) or {}
            claimed_date = str(claimed.get('last_date') or '') if isinstance(claimed, dict) else ''
            try:
                anchor_date, win_start, win_end, trigger_dt, is_active, is_due, expired = resolve_next_scheme_reservation(
                    task['id'], res_cfg, now_dt, claimed_date=claimed_date,
                )
            except ValueError:
                continue
            if smode == 'once' and expired:
                with self._lock:
                    runs = self._state.setdefault('daily_runs', {})
                    runs[scheme_run_key] = {
                        'last_date': anchor_date,
                        'status': 'missed_window',
                        'started_at': now_dt.isoformat(timespec='seconds'),
                    }
                    self._save_state()
                self._mark_once_scheme_consumed(task['id'])
                log.warning(
                    '[群聊预约] 单次方案预约「%s」（%s %s–%s）已过期未触发，已自动复位',
                    task['name'], anchor_date, res_cfg.get('start_time'), res_cfg.get('end_time'),
                )
                continue
            if not (is_active and is_due):
                continue
            eff_scheme_stop = str(task.get('stop_time') or res_cfg.get('stop_time') or '').strip()
            stop_dt = resolve_task_stop_dt(
                eff_scheme_stop,
                now_dt,
                anchor_date=win_start.date(),
                anchor_start_hhmm=str(res_cfg.get('start_time') or ''),
                tzinfo=now_dt.tzinfo,
            )
            if stop_dt is not None and now_dt >= stop_dt:
                continue
            if claimed_date >= anchor_date:
                continue
            sent_for_anchor = int((task_daily_map.get(anchor_date) or {}).get(task['id']) or 0)
            rem_quota = max(0, int(task['total_count']) - sent_for_anchor)
            if rem_quota <= 0:
                with self._lock:
                    runs = self._state.setdefault('daily_runs', {})
                    runs[scheme_run_key] = {
                        'last_date': anchor_date,
                        'status': 'quota_reached',
                        'started_at': now_dt.isoformat(timespec='seconds'),
                    }
                    self._save_state()
                if smode == 'once':
                    self._mark_once_scheme_consumed(task['id'])
                continue

            # 若仅因处于签到保护期暂缓，且保护期结束时预约启动窗依然宽裕（剩余 >60 秒），则等保护期过后再准点启动；
            # 若同账号正在执行其他发言任务或签到正在执行，排入该账号内存队列并在真正出队启动后再消费单次预约标记。
            if in_buffer and not checkin_or_cleanup_busy and _elapsed_sec(win_end, now_dt) > (buf_wait + 60.0):
                continue

            auth_pre = self._auth.check_account_prelaunch(task['account'], cfg=cfg)
            if not auth_pre.get('authorized'):
                self._log_auth_skip_throttled('[群聊预约]', task['account'], task['id'], auth_pre.get('reason') or '未授权')
                continue

            should_queue = False
            with self._lock:
                if self._queue_has_run_key_locked(task['account'], task['id'], scheme_run_key):
                    continue
                if sys_blocked or self._is_account_active_locked(task['account']) or self._is_account_busy(task['account']):
                    should_queue = True
                    queued_kw = {
                        'scheduled_anchor': anchor_date,
                        'scheduled_run_key': scheme_run_key,
                        'triggered_by_reservation': True,
                        'caller_visible_ok': bool(visible_ok),
                    }
                    scheme_stop = str(task.get('stop_time') or res_cfg.get('stop_time') or '').strip()
                    if scheme_stop:
                        try:
                            stop_dt_q = resolve_task_stop_dt(
                                scheme_stop,
                                now_dt,
                                anchor_date=win_start.date(),
                                anchor_start_hhmm=res_cfg.get('start_time') or '',
                                tzinfo=now_dt.tzinfo,
                            )
                            if stop_dt_q is not None:
                                queued_kw['_expires_at_ts'] = stop_dt_q.timestamp()
                        except ValueError:
                            pass
                    if '_expires_at_ts' not in queued_kw:
                        # 未配置 stop_time 时允许跨越短启动窗等待同号前序任务完成，仅以 6 小时作安全防陈旧上限
                        queued_kw['_expires_at_ts'] = max(win_end.timestamp(), now_dt.timestamp()) + 6 * 3600
                    if smode == 'once':
                        queued_kw['_consume_once_scheme'] = task['id']
                    self._pending_queues.setdefault(task['account'], []).append((
                        copy.deepcopy(task),
                        False,
                        True,
                        queued_kw,
                    ))
                    # 仅在内存队列中排队时暂不落盘 daily_runs 认领，避免进程重启或异常清队列导致永久漏发
            if should_queue:
                mode_lbl = '单次方案预约' if smode == 'once' else ('每日方案预约' if smode == 'daily' else f"{format_weekdays_label(res_cfg.get('weekdays'))}方案预约")
                log.info('[群聊预约] 已到点认领%s「%s」（%s–%s），账号或系统当前忙碌，已排入队列等待立即接续执行', mode_lbl, task['name'], res_cfg.get('start_time'), res_cfg.get('end_time'))
                triggered_any = True
                continue

            try:
                self.start(
                    task, cfg, loop,
                    visible_ok=visible_ok,
                    scheduled_anchor=anchor_date,
                    scheduled_run_key=scheme_run_key,
                    triggered_by_reservation=True,
                    scheduled_run=True,
                    keep_queue=True,
                    use_saved_cursor=True,
                )
                with self._lock:
                    live_dr = self._state.get('daily_runs') or {}
                    daily_runs[scheme_run_key] = dict(live_dr.get(scheme_run_key) or {'last_date': anchor_date})
                    for w_sub in (task.get('windows') or []):
                        if isinstance(w_sub, dict) and w_sub.get('id'):
                            sub_rk = f"{task['id']}::{w_sub['id']}"
                            if sub_rk in live_dr:
                                daily_runs[sub_rk] = dict(live_dr[sub_rk])
                if smode == 'once':
                    self._mark_once_scheme_consumed(task['id'])
                mode_lbl = '单次方案预约' if smode == 'once' else ('每日方案预约' if smode == 'daily' else f"{format_weekdays_label(res_cfg.get('weekdays'))}方案预约")
                log.info('[群聊预约] 已按启动窗（%s–%s）触发%s「%s」', res_cfg.get('start_time'), res_cfg.get('end_time'), mode_lbl, task['name'])
                triggered_any = True
            except Exception as err:
                log.warning('[群聊预约] 启动预设「%s」未完成：%s', task['name'], err)
                continue

        # Pass 2: Independent specific sub-windows (per-account isolation, including checkin-linked timed windows;
        # still runs when sys_blocked so expired once-windows reset and due windows enqueue cleanly)
        with self._lock:
            daily_runs.update({k: dict(v) for k, v in (self._state.get('daily_runs') or {}).items() if isinstance(v, dict)})
            active_or_queued_scheme_ids = set()
            for r_slot in (self._state.get('runs') or {}).values():
                if isinstance(r_slot, dict) and r_slot.get('status') in ACTIVE_STATUSES:
                    t_sl = r_slot.get('task')
                    if isinstance(t_sl, dict) and t_sl.get('id'):
                        active_or_queued_scheme_ids.add(str(t_sl['id']))
            for q_items in self._pending_queues.values():
                for q_it in q_items:
                    if isinstance(q_it, tuple) and isinstance(q_it[0], dict) and q_it[0].get('id'):
                        q_kw = q_it[3] if (len(q_it) > 3 and isinstance(q_it[3], dict)) else {}
                        if q_kw.get('triggered_by_reservation'):
                            active_or_queued_scheme_ids.add(str(q_it[0]['id']))
        for raw_task in tasks:
            if not isinstance(raw_task, dict):
                continue
            if str(raw_task.get('id') or '') in active_or_queued_scheme_ids:
                continue
            raw_res = raw_task.get('reservation')
            has_scheme_res = bool(isinstance(raw_res, dict) and raw_res.get('enabled'))
            # 整套方案已启用预约时，所有子时段由整套方案预约托管，避免在非预约日独立越权触发
            if has_scheme_res:
                continue
            scheduled_windows = iter_scheduled_windows(raw_task, include_once=True, include_checkin_linked=True)
            if not scheduled_windows:
                continue
            try:
                task, _ = validate_messager_task(raw_task, cfg, for_start=False, allow_manual_checkin_gap=True, base_dir=self._base_dir)
            except ValueError as err:
                log.warning('[群聊定时发言] 跳过冲突预设「%s」：%s', raw_task.get('name') or raw_task.get('chat'), err)
                continue
            validated_windows = {w['id']: w for w in iter_scheduled_windows(task, include_once=True, include_checkin_linked=not has_scheme_res)}
            if not validated_windows:
                continue
            sch_info_tick = checkin_schedule_info(cfg)
            for win in validated_windows.values():
                if sch_info_tick['enabled']:
                    gap_win = window_checkin_gap_minutes(win['start_time'], win['end_time'], sch_info_tick['time'])
                    if gap_win < CHECKIN_BUFFER_MINUTES:
                        log.warning(
                            '[群聊定时发言] 跳过与每日签到（%s）冲突的子时段「%s」（%s–%s，间隔 %d 分钟）',
                            sch_info_tick['time'], task['name'], win['start_time'], win['end_time'], gap_win,
                        )
                        continue
                smode = _win_schedule_mode(win)
                run_key = f"{task['id']}::{win['id']}"
                if smode == 'once':
                    try:
                        anchor_date, win_start, win_end, is_active = resolve_next_window_anchor(win, now_dt)
                    except ValueError:
                        continue
                    if now_dt >= win_end:
                        with self._lock:
                            runs = self._state.setdefault('daily_runs', {})
                            runs[run_key] = {
                                'last_date': anchor_date,
                                'status': 'missed_window',
                                'started_at': now_dt.isoformat(timespec='seconds'),
                            }
                            self._save_state()
                        self._mark_once_window_consumed(task['id'], win['id'])
                        log.warning(
                            '[群聊定时发言] 单次预约「%s」（%s %s–%s）已过期未触发，已自动复位',
                            task['name'], anchor_date, win['start_time'], win['end_time'],
                        )
                        continue
                    if not is_active:
                        continue
                else:
                    try:
                        anchor_date, win_start, win_end = active_window_for_now(win['start_time'], win['end_time'], now_dt)
                    except ValueError:
                        continue
                    if not anchor_date:
                        continue
                sent_for_anchor = int((task_daily_map.get(anchor_date) or {}).get(task['id']) or 0)
                rem_quota = max(0, int(task['total_count']) - sent_for_anchor)
                claimed = daily_runs.get(run_key) or (daily_runs.get(task['id']) if len(validated_windows) == 1 else None) or {}
                if claimed.get('last_date', '') >= anchor_date:
                    continue
                eff_win_stop = str(task.get('stop_time') or '').strip()
                if eff_win_stop:
                    win_stop_dt = resolve_task_stop_dt(
                        eff_win_stop,
                        now_dt,
                        anchor_date=win_start.date(),
                        anchor_start_hhmm=win['start_time'],
                        tzinfo=now_dt.tzinfo,
                    )
                    if win_stop_dt is not None and now_dt >= win_stop_dt:
                        if smode == 'once':
                            with self._lock:
                                runs = self._state.setdefault('daily_runs', {})
                                runs[run_key] = {
                                    'last_date': anchor_date,
                                    'status': 'missed_window',
                                    'started_at': now_dt.isoformat(timespec='seconds'),
                                }
                                self._save_state()
                            self._mark_once_window_consumed(task['id'], win['id'])
                        continue
                if rem_quota <= 0:
                    with self._lock:
                        runs = self._state.setdefault('daily_runs', {})
                        runs[run_key] = {
                            'last_date': anchor_date,
                            'status': 'quota_reached',
                            'started_at': now_dt.isoformat(timespec='seconds'),
                        }
                        self._save_state()
                    if smode == 'once':
                        self._mark_once_window_consumed(task['id'], win['id'])
                    continue
                target_here = min(int(win['count']), rem_quota)
                win_min = max(0, _safe_int(win.get('min_count'), 0))
                eff_sec = _elapsed_sec(win_end, now_dt)
                eff_min = float(task['interval_min_seconds'])
                eff_mpm = max(0, _safe_int(task.get('max_per_minute'), DEFAULT_MAX_PER_MINUTE))
                win_cap = _max_messages_for_duration(eff_sec, eff_min, eff_mpm)
                if eff_sec >= 5 and target_here > win_cap and win_cap >= 1:
                    if smode == 'once' or _elapsed_sec(now_dt, win_start) <= 90.0:
                        if win_min <= 0 or win_cap >= win_min:
                            target_here = min(target_here, win_cap)
                insufficient_min = win_min > 0 and target_here < win_min
                if insufficient_min or eff_sec < 5 or target_here > win_cap:
                    with self._lock:
                        runs = self._state.setdefault('daily_runs', {})
                        runs[run_key] = {
                            'last_date': anchor_date,
                            'status': 'missed_window',
                            'started_at': now_dt.isoformat(timespec='seconds'),
                        }
                        self._save_state()
                    if smode == 'once':
                        self._mark_once_window_consumed(task['id'], win['id'])
                    log.warning(
                        '[群聊定时发言] 预设「%s」今日时间段（%s–%s）%s，本次不再自动补发',
                        task['name'], win['start_time'], win['end_time'],
                        f'剩余容量或配额不足以满足「不少于 {win_min} 条」条件' if win_min > 0 else f'剩余时间或每分钟上限不足以完成 {target_here} 条发送',
                    )
                    continue
                if in_buffer and not checkin_or_cleanup_busy and _elapsed_sec(win_end, now_dt) > (buf_wait + 60.0):
                    continue
                auth_win = self._auth.check_account_prelaunch(task['account'], cfg=cfg)
                if not auth_win.get('authorized'):
                    self._log_auth_skip_throttled('[群聊定时发言]', task['account'], f"{task['id']}::{win['id']}", auth_win.get('reason') or '未授权')
                    continue
                win_spec = {**win, 'count': target_here}
                queued_sub = False
                with self._lock:
                    if self._queue_has_run_key_locked(task['account'], task['id'], run_key):
                        break
                    if sys_blocked or self._is_account_active_locked(task['account']) or self._is_account_busy(task['account']):
                        queued_sub = True
                        queued_sub_kw = {
                            'scheduled_anchor': anchor_date,
                            'scheduled_run_key': run_key,
                            'scheduled_window': win_spec,
                            'caller_visible_ok': bool(visible_ok),
                            '_expires_at_ts': win_end.timestamp(),
                        }
                        if smode == 'once':
                            queued_sub_kw['_consume_once_window'] = (task['id'], win['id'])
                        self._pending_queues.setdefault(task['account'], []).append((
                            copy.deepcopy(task),
                            False,
                            True,
                            queued_sub_kw,
                        ))
                        # 仅排入待启动队列，实际启动后再落盘 daily_runs 认领，避免重启丢失
                if queued_sub:
                    log.info('[群聊定时发言] 时段任务「%s」（%s–%s · %d 条）已到点认领并排入该账号队列', task['name'], win['start_time'], win['end_time'], target_here)
                    triggered_any = True
                    break
                try:
                    self.start(
                        task, cfg, loop,
                        visible_ok=visible_ok,
                        scheduled_anchor=anchor_date,
                        scheduled_run_key=run_key,
                        scheduled_window=win_spec,
                        scheduled_run=True,
                        keep_queue=True,
                        use_saved_cursor=True,
                    )
                    with self._lock:
                        daily_runs[run_key] = dict((self._state.get('daily_runs') or {}).get(run_key) or {'last_date': anchor_date})
                    if smode == 'once':
                        self._mark_once_window_consumed(task['id'], win['id'])
                    mode_lbl = '单次预约' if smode == 'once' else '每日定时'
                    log.info('[群聊定时发言] 已触发%s任务「%s」（%s–%s · %d 条）', mode_lbl, task['name'], win['start_time'], win['end_time'], target_here)
                    triggered_any = True
                    break
                except Exception as err:
                    log.warning('[群聊定时发言] 启动预设「%s」时段（%s–%s）未完成：%s', task['name'], win['start_time'], win['end_time'], err)
                    continue

        # Pass 3: 空闲账号意外中断 / 可恢复瞬时异常自动退避续发自愈
        auto_resume_on = bool(((cfg.get('schedule') or {}) if isinstance(cfg, dict) else {}).get('auto_resume_messager', True))
        if auto_resume_on and not sys_blocked:
            retry_candidates = []
            with self._lock:
                runs_map = self._state.get('runs') or {}
                for acc_k, slot in runs_map.items():
                    if acc_k == CLEANUP_SLOT or not isinstance(slot, dict):
                        continue
                    st_val = slot.get('status')
                    if st_val not in {'interrupted', 'failed'}:
                        continue
                    if slot.get('stopped_by_cutoff') or slot.get('auto_resume_blocked'):
                        continue
                    if st_val == 'failed' and not slot.get('recoverable_failure'):
                        continue
                    if self._is_account_active_locked(acc_k) or self._is_account_busy(acc_k) or self._pending_queues.get(acc_k):
                        continue
                    cur_retry = int(slot.get('auto_retry_count') or 0)
                    if cur_retry >= MAX_AUTO_RESUME_RETRIES:
                        continue
                    prev_task = slot.get('task')
                    sent_v = int(slot.get('sent_count') or 0)
                    total_v = int(slot.get('total_count') or 0)
                    has_c = bool(isinstance(prev_task, dict) and (prev_task.get('messages') or prev_task.get('corpus_file')))
                    if not self._slot_can_continue(st_val, slot, sent_v, total_v, has_c):
                        continue
                    next_at_str = str(slot.get('next_auto_retry_at') or '').strip()
                    if next_at_str:
                        try:
                            next_at_dt = datetime.fromisoformat(next_at_str)
                            if next_at_dt.tzinfo is None and now_dt.tzinfo is not None:
                                next_at_dt = next_at_dt.replace(tzinfo=now_dt.tzinfo)
                            if now_dt < next_at_dt:
                                continue
                        except ValueError:
                            pass
                    retry_candidates.append((acc_k, cur_retry))
            for acc_k, cur_retry in retry_candidates:
                try:
                    self.continue_unfinished(
                        cfg, loop,
                        visible_ok=visible_ok,
                        account=acc_k,
                        auto_resume=True,
                        auto_retry_attempt=cur_retry + 1,
                    )
                    log.info('[群聊发言] [%s] 自动重试续发已拉起（第 %d/%d 次）', acc_k, cur_retry + 1, MAX_AUTO_RESUME_RETRIES)
                    triggered_any = True
                except MessagerAuthError as auth_err:
                    log.warning('[群聊发言] [%s] 授权未通过，跳过自动重试续发：%s', acc_k, auth_err)
                    if not auth_err.retryable:
                        with self._lock:
                            s_drop = (self._state.get('runs') or {}).get(acc_k)
                            if isinstance(s_drop, dict):
                                s_drop['recoverable_failure'] = False
                                s_drop['next_auto_retry_at'] = None
                                s_drop['auto_retry_count'] = MAX_AUTO_RESUME_RETRIES
                                self._sync_primary_state_locked()
                                self._save_state()
                except ValueError as err:
                    if _is_non_retryable_resume_error(err):
                        log.info('[群聊发言] [%s] 跳过自动重试续发：%s', acc_k, err)
                        with self._lock:
                            s_drop = (self._state.get('runs') or {}).get(acc_k)
                            if isinstance(s_drop, dict):
                                s_drop['recoverable_failure'] = False
                                s_drop['next_auto_retry_at'] = None
                                s_drop['auto_retry_count'] = MAX_AUTO_RESUME_RETRIES
                                self._sync_primary_state_locked()
                                self._save_state()
                    else:
                        log.warning('[群聊发言] [%s] 当前处于保护期或资源暂忙，稍后重试：%s', acc_k, err)
                        with self._lock:
                            s_defer = (self._state.get('runs') or {}).get(acc_k)
                            if isinstance(s_defer, dict):
                                s_defer['recoverable_failure'] = True
                                s_defer['next_auto_retry_at'] = (now_dt + timedelta(seconds=30)).isoformat(timespec='seconds')
                                self._sync_primary_state_locked()
                                self._save_state()
                except Exception as err:
                    log.warning('[群聊发言] [%s] 本轮自动重试暂未就绪，稍后重试：%s', acc_k, err)
                    with self._lock:
                        s_defer = (self._state.get('runs') or {}).get(acc_k)
                        if isinstance(s_defer, dict):
                            s_defer['next_auto_retry_at'] = (now_dt + timedelta(seconds=30)).isoformat(timespec='seconds')
                            self._sync_primary_state_locked()
                            self._save_state()

        if triggered_any:
            return True

        # 后台静默清理此前中断或中止残留的到期自动删除消息（按空闲账号独立清理，不被长跑中的其他账号阻塞）
        wall_now = self._wall_ts()
        with self._lock:
            if self._is_checkin_busy() or self._cleanup_active_locked() or (wall_now - self._last_bg_cleanup_ts) < 30.0:
                return False
            due_orphans = [
                it for it in (self._state.get('pending_deletes') or [])
                if isinstance(it, dict)
                and not self._is_account_active_locked(it.get('account'))
                and not self._is_account_busy(it.get('account'))
                and float(it.get('due_ts') or 0.0) <= wall_now
                and int(it.get('attempts') or 0) < 3
                and int(it.get('deferred_attempts') or 0) < 6
                and (wall_now - float(it.get('last_attempt_ts') or 0.0)) >= max(
                    min(300.0, 30.0 * (2 ** min(4, int(it.get('attempts') or 0)))),
                    min(21600.0, 30.0 * (3 ** min(6, int(it.get('deferred_attempts') or 0)))) if int(it.get('deferred_attempts') or 0) > 0 else 0.0,
                )
            ]
        if due_orphans:
            try:
                self._last_bg_cleanup_ts = wall_now
                self.cleanup_pending_deletes(cfg, loop, visible_ok=False, due_only=True, idle_accounts_only=True)
                log.info('[群聊发言] 后台已拉起清理 %d 条空闲账号到期遗留待删消息', len(due_orphans))
                return True
            except Exception as err:
                log.debug('[群聊发言] 后台自动清理遗留待删消息跳过：%s', err)
        return False

    async def run_scheduler(self, loop=None, *, poll_interval=5.0, visible_ok_fn=None, on_acquired=None):
        """Monitor enabled daily messager windows once per day across restarts with automatic lock takeover."""
        lock = FileLock(
            _root_dir(self._base_dir) / 'data' / 'locks' / 'messager-scheduler.lock',
            busy_message='其他进程正在管理群聊定时发言',
        )
        try:
            while not lock.try_acquire():
                if self.scheduler_error != '其他进程正在管理群聊定时发言（等待自动接管）':
                    self.scheduler_error = '其他进程正在管理群聊定时发言（等待自动接管）'
                    log.info(self.scheduler_error)
                await asyncio.sleep(float(poll_interval))
            self.scheduler_active = True
            self.scheduler_error = ''
            eff_loop = loop or asyncio.get_running_loop()
            if callable(on_acquired):
                try:
                    on_acquired(eff_loop)
                except Exception as err:
                    log.warning('群聊定时发言启动接管回调异常：%s', err)
            while True:
                try:
                    vis = bool(visible_ok_fn()) if visible_ok_fn is not None else False
                    self.scheduler_tick(eff_loop, visible_ok=vis)
                    self.scheduler_error = ''
                except Exception as err:
                    msg = str(err)
                    if msg != self.scheduler_error:
                        log.warning('群聊定时发言巡检异常：%s', msg)
                    self.scheduler_error = msg
                await asyncio.sleep(float(poll_interval))
        finally:
            self.scheduler_active = False
            lock.release()

    def _resolve_targets_locked(self, *, account=None, run_id=None):
        runs = self._state.get('runs') or {}
        targets = []
        for acc_k, slot in runs.items():
            if not isinstance(slot, dict):
                continue
            if account and acc_k != account:
                continue
            if run_id and slot.get('run_id') != run_id:
                continue
            if slot.get('status') in ACTIVE_STATUSES:
                targets.append((acc_k, slot))
        return targets

    def pause(self, account=None, run_id=None):
        with self._lock:
            targets = self._resolve_targets_locked(account=account, run_id=run_id)
            pausable = [(acc, sl) for acc, sl in targets if sl.get('status') in {'running', 'waiting', 'waiting_checkin', 'paused'}]
            if account is None and run_id is None:
                pausable = [
                    (acc, sl) for acc, sl in pausable
                    if acc != CLEANUP_SLOT
                    and not self._ctx_for(acc).get('cleanup_mode')
                    and not (self._ctx_for(acc).get('sending_finished') or sl.get('sending_finished'))
                ]
            if not pausable:
                if account is None and run_id is None and any(
                    self._ctx_for(acc).get('sending_finished') or sl.get('sending_finished')
                    for acc, sl in targets
                ):
                    raise RuntimeError('所有活动发言任务均已发完并正在等待定时撤回，不支持暂停，请等待完成或直接停止')
                raise RuntimeError('当前没有可暂停的活动发言任务')
            if any(acc == CLEANUP_SLOT or (self._ctx_for(acc).get('cleanup_mode')) for acc, _ in pausable):
                raise RuntimeError('待删消息清理不支持暂停，请等待完成或直接停止')
            if any(self._ctx_for(acc).get('sending_finished') or sl.get('sending_finished') for acc, sl in pausable):
                raise RuntimeError('消息已全部发完并正在等待定时撤回，不支持暂停，请等待完成或直接停止')
            any_sending = False
            all_paused = True
            for acc, slot in pausable:
                ctx = self._ctx_for(acc)
                ctx['pause_requested'] = True
                if slot.get('status') == 'paused':
                    continue
                if ctx['sending_now']:
                    slot['phase'] = '正在完成本条发送并安全恢复草稿后进入暂停…'
                    slot['pause_requested'] = True
                    any_sending = True
                    all_paused = False
                else:
                    slot['status'] = 'paused'
                    slot['phase'] = '已暂停发送（保留当前进度与语料队列）'
                    slot['next_send_at'] = None
                    slot['pause_requested'] = False
            self._sync_primary_state_locked()
            self._save_state()
            return {
                'ok': True,
                'active': True,
                'paused': all_paused and not any_sending,
                'pause_requested': any_sending,
                'status': 'paused' if (all_paused and not any_sending) else self._state.get('status', 'running'),
            }

    def resume(self, cfg=None, *, account=None, run_id=None):
        with self._lock:
            targets = self._resolve_targets_locked(account=account, run_id=run_id)
            resumable = [
                (acc, sl) for acc, sl in targets
                if sl.get('status') == 'paused' or self._ctx_for(acc).get('pause_requested')
            ]
            if not resumable:
                raise RuntimeError('当前发言任务未处于暂停状态')
            eff_cfg = cfg if cfg is not None else self._safe_cfg()
            for acc, _sl in resumable:
                self._assert_account_authorized_prelaunch(acc, eff_cfg)
            now_dt = local_now(eff_cfg)
            for acc, slot in resumable:
                ctx = self._ctx_for(acc)
                task = slot.get('task') or {}
                if ctx.get('window_end_ts') is not None and not ctx.get('sending_finished') and not slot.get('sending_finished'):
                    sent_now = int(slot.get('sent_count') or 0)
                    seg_end = ctx['segment_end_sent'] if ctx.get('segment_end_sent') is not None else int(slot.get('total_count') or task.get('total_count') or 0)
                    rem_count = max(0, seg_end - sent_now)
                    if rem_count <= 0:
                        continue
                    eff_min = float(max(MIN_INTERVAL_SECONDS, _safe_int(task.get('interval_min_seconds'), DEFAULT_INTERVAL_MIN)))
                    eff_mpm = max(0, _safe_int(task.get('max_per_minute'), DEFAULT_MAX_PER_MINUTE))
                    segs_r = ctx.get('segments')
                    cur_i_r = int(ctx.get('cur_seg_idx') or 0)
                    cur_ws = segs_r[cur_i_r].get('window_start') if (isinstance(segs_r, list) and 0 <= cur_i_r < len(segs_r) and isinstance(segs_r[cur_i_r], dict)) else None
                    eff_start_ts = max(now_dt.timestamp(), cur_ws.timestamp()) if cur_ws is not None else now_dt.timestamp()
                    eff_sec = float(ctx['window_end_ts']) - eff_start_ts
                    has_more_segs = bool(ctx.get('has_more_segments'))
                    if eff_sec < 5:
                        if not has_more_segs:
                            raise ValueError('当前设定时间段已结束或即将结束，无法继续；请停止任务后调整')
                    else:
                        seg_min_req = int(ctx.get('segment_min_count') or 0)
                        max_rem = _max_messages_for_duration(eff_sec, eff_min, eff_mpm)
                        if seg_min_req > 0 and rem_count > max_rem:
                            seg_done = max(0, sent_now - int(ctx.get('segment_start_sent') or 0))
                            if not has_more_segs and (seg_done + max_rem) < seg_min_req:
                                limit_hint = f'≥{int(eff_min)} 秒间隔' + (f'且每分钟≤{eff_mpm} 条' if eff_mpm > 0 else '')
                                raise ValueError(
                                    f'当前时间段剩余时间仅够按{limit_hint}发送 {max_rem} 条（还剩 {rem_count} 条未发，'
                                    f'无法满足本时段不少于 {seg_min_req} 条条件），无法继续；请停止任务后调整'
                                )
            for acc, slot in resumable:
                ctx = self._ctx_for(acc)
                ctx['pause_requested'] = False
                slot['pause_requested'] = False
                if slot.get('status') == 'paused':
                    slot['status'] = 'waiting'
                    slot['phase'] = '已恢复发言任务，继续准备发送…'
            self._sync_primary_state_locked()
            self._save_state()
            return {'ok': True, 'active': True, 'paused': False, 'status': self._state.get('status', 'waiting')}

    def adjust_paused(self, updates, cfg=None, *, account=None, run_id=None, visible_ok=True, resume_after=False):
        """Adjust remaining count and pacing options for a paused messager slot (optionally resuming immediately)."""
        if not isinstance(updates, dict):
            raise ValueError('调整参数必须是 JSON 对象')
        if not isinstance(resume_after, bool):
            raise ValueError('resume 必须是布尔值')
        eff_cfg = cfg if cfg is not None else self._safe_cfg()
        now_dt = local_now(eff_cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        with self._lock:
            targets = self._resolve_targets_locked(account=account, run_id=run_id)
            if not targets:
                raise RuntimeError('当前没有可调整的发言任务')
            if len(targets) > 1:
                raise ValueError('当前有多个并行发言任务，请指定要调整的账号')
            acc, slot = targets[0]
            ctx = self._ctx_for(acc)
            if acc == CLEANUP_SLOT or ctx.get('cleanup_mode') or slot.get('cleanup_mode'):
                raise RuntimeError('待删消息清理任务不支持暂停调整')
            if ctx.get('sending_now') or slot.get('sending_now'):
                raise RuntimeError('当前消息正在安全发送并恢复草稿中，请稍候进入暂停后再调整')
            if ctx.get('sending_finished') or slot.get('sending_finished'):
                raise RuntimeError('消息已全部发送完毕，正在等待自动删除，不支持暂停微调')
            if slot.get('status') != 'paused':
                if ctx.get('pause_requested') or slot.get('pause_requested'):
                    raise RuntimeError('任务正在安全完成本步后进入暂停，请稍候片刻再调整')
                raise RuntimeError('仅支持在发言任务已暂停时调整运行参数')
            if resume_after:
                self._assert_account_authorized_prelaunch(acc, eff_cfg)

            task_slot = slot.get('task')
            if not isinstance(task_slot, dict):
                task_slot = {}
                slot['task'] = task_slot
            task_ref = ctx.get('task_ref') if isinstance(ctx.get('task_ref'), dict) else task_slot

            segments = ctx.get('segments')
            cur_idx = int(ctx.get('cur_seg_idx') or 0)
            cur_seg_sent = int(ctx.get('cur_seg_sent') or 0)
            sent_now = int(slot.get('sent_count') or 0)
            cur_total = int(slot.get('total_count') or task_slot.get('total_count') or 0)
            if isinstance(segments, list) and segments and 0 <= cur_idx < len(segments):
                cur_rem = max(0, int(segments[cur_idx].get('count') or 0) - cur_seg_sent) + sum(
                    max(0, int(s.get('count') or 0)) for s in segments[cur_idx + 1:]
                )
            else:
                cur_rem = max(0, cur_total - sent_now)

            has_rem = ('remaining_count' in updates and updates.get('remaining_count') is not None and updates.get('remaining_count') != '')
            has_tot = ('total_count' in updates and updates.get('total_count') is not None and updates.get('total_count') != '')
            if has_rem:
                new_rem = _strict_int(updates['remaining_count'], '剩余发送数量')
                if new_rem < 1:
                    raise ValueError('剩余发送数量至少为 1 条；若无需继续发送请点击停止任务')
                if sent_now + new_rem > MAX_TOTAL_COUNT:
                    raise ValueError(f'调整后总发送条数（已发 {sent_now} + 剩余 {new_rem} = {sent_now + new_rem}）不能超过上限 {MAX_TOTAL_COUNT} 条')
                if has_tot:
                    req_tot = _strict_int(updates['total_count'], '计划总发送条数')
                    if req_tot != sent_now + new_rem:
                        raise ValueError('total_count 与 sent_count + remaining_count 不一致')
            elif has_tot:
                req_tot = _strict_int(updates['total_count'], '计划总发送条数')
                new_rem = req_tot - sent_now
                if new_rem < 1:
                    raise ValueError(f'计划总发送条数至少须大于已发条数（当前已发 {sent_now} 条）')
                if req_tot > MAX_TOTAL_COUNT:
                    raise ValueError(f'计划总发送条数不能超过上限 {MAX_TOTAL_COUNT} 条')
            else:
                new_rem = cur_rem
            new_total = sent_now + new_rem

            old_batch = max(1, min(MAX_BATCH_SIZE, _safe_int(task_slot.get('batch_size'), DEFAULT_BATCH_SIZE)))
            if 'batch_size' in updates and updates.get('batch_size') not in (None, ''):
                new_batch = _strict_int(updates['batch_size'], '每批连续发送条数')
                if not 1 <= new_batch <= MAX_BATCH_SIZE:
                    raise ValueError(f'每批连续发送条数必须在 1 到 {MAX_BATCH_SIZE} 之间')
            else:
                new_batch = old_batch

            old_int_min = max(MIN_INTERVAL_SECONDS, _safe_int(task_slot.get('interval_min_seconds'), DEFAULT_INTERVAL_MIN))
            old_int_max = max(old_int_min, _safe_int(task_slot.get('interval_max_seconds'), DEFAULT_INTERVAL_MAX))
            if 'interval_min_seconds' in updates and updates.get('interval_min_seconds') not in (None, ''):
                new_int_min = _strict_int(updates['interval_min_seconds'], '句间最短秒数')
                if not MIN_INTERVAL_SECONDS <= new_int_min <= MAX_INTERVAL_SECONDS:
                    raise ValueError(f'句间最短秒数必须在 {MIN_INTERVAL_SECONDS} 到 {MAX_INTERVAL_SECONDS} 之间')
            else:
                new_int_min = old_int_min
            if 'interval_max_seconds' in updates and updates.get('interval_max_seconds') not in (None, ''):
                new_int_max = _strict_int(updates['interval_max_seconds'], '句间最长秒数')
                if not MIN_INTERVAL_SECONDS <= new_int_max <= MAX_INTERVAL_SECONDS:
                    raise ValueError(f'句间最长秒数必须在 {MIN_INTERVAL_SECONDS} 到 {MAX_INTERVAL_SECONDS} 之间')
            else:
                new_int_max = max(new_int_min, old_int_max)
            if new_int_max < new_int_min:
                raise ValueError('句间最长秒数不能小于最短秒数')

            old_rest_min = max(REST_MIN_FLOOR, _safe_int(task_slot.get('rest_min_seconds'), DEFAULT_REST_MIN))
            old_rest_max = max(old_rest_min, _safe_int(task_slot.get('rest_max_seconds'), DEFAULT_REST_MAX))
            if 'rest_min_seconds' in updates and updates.get('rest_min_seconds') not in (None, ''):
                new_rest_min = _strict_int(updates['rest_min_seconds'], '批间休息最短秒数')
                if not REST_MIN_FLOOR <= new_rest_min <= MAX_REST_SECONDS:
                    raise ValueError(f'批间休息最短秒数必须在 {REST_MIN_FLOOR} 到 {MAX_REST_SECONDS} 之间')
            else:
                new_rest_min = old_rest_min
            if 'rest_max_seconds' in updates and updates.get('rest_max_seconds') not in (None, ''):
                new_rest_max = _strict_int(updates['rest_max_seconds'], '批间休息最长秒数')
                if not REST_MIN_FLOOR <= new_rest_max <= MAX_REST_SECONDS:
                    raise ValueError(f'批间休息最长秒数必须在 {REST_MIN_FLOOR} 到 {MAX_REST_SECONDS} 之间')
            else:
                new_rest_max = max(new_rest_min, old_rest_max)
            if new_rest_max < new_rest_min:
                raise ValueError('批间休息最长秒数不能小于最短秒数')

            old_del_on = bool(task_slot.get('delete_after_enabled', False))
            old_del_sec = max(MIN_DELETE_AFTER_SECONDS, min(MAX_DELETE_AFTER_SECONDS, _safe_int(task_slot.get('delete_after_seconds'), DEFAULT_DELETE_AFTER_SECONDS)))
            if 'delete_after_enabled' in updates and updates.get('delete_after_enabled') is not None:
                if not isinstance(updates['delete_after_enabled'], bool):
                    raise ValueError('delete_after_enabled 必须是布尔值')
                new_del_on = bool(updates['delete_after_enabled'])
            else:
                new_del_on = old_del_on
            if 'delete_after_seconds' in updates and updates.get('delete_after_seconds') not in (None, ''):
                new_del_sec = _strict_int(updates['delete_after_seconds'], '发送后保留秒数')
                if not MIN_DELETE_AFTER_SECONDS <= new_del_sec <= MAX_DELETE_AFTER_SECONDS:
                    raise ValueError(f'发送后保留秒数必须在 {MIN_DELETE_AFTER_SECONDS} 到 {MAX_DELETE_AFTER_SECONDS} 之间')
            else:
                new_del_sec = old_del_sec

            old_mpm = max(0, min(MAX_PER_MINUTE, _safe_int(task_slot.get('max_per_minute'), DEFAULT_MAX_PER_MINUTE)))
            if 'max_per_minute' in updates and updates.get('max_per_minute') not in (None, ''):
                new_mpm = _strict_int(updates['max_per_minute'], '每分钟发言数量上限')
                if new_mpm != 0 and not (MIN_MAX_PER_MINUTE <= new_mpm <= MAX_PER_MINUTE):
                    raise ValueError(f'每分钟发言数量上限须为 0（不限）或 {MIN_MAX_PER_MINUTE} 到 {MAX_PER_MINUTE} 之间的整数')
            else:
                new_mpm = old_mpm

            old_show = bool(task_slot.get('show_browser', False))
            if 'show_browser' in updates and updates.get('show_browser') is not None:
                if not isinstance(updates['show_browser'], bool):
                    raise ValueError('show_browser 必须是布尔值')
                new_show = bool(updates['show_browser'])
                if new_show and not visible_ok:
                    raise ValueError('当前服务器无可视桌面，无法切换显示发送窗口')
            else:
                new_show = old_show

            old_stop_time = str(task_slot.get('stop_time') or slot.get('hard_stop_time') or '').strip()
            has_stop_update = 'stop_time' in updates
            if has_stop_update:
                raw_st = updates.get('stop_time')
                if raw_st is None or str(raw_st).strip() == '':
                    new_stop_time = ''
                elif not isinstance(raw_st, str):
                    raise ValueError('每日最晚停止时间格式无效（HH:MM）')
                else:
                    new_stop_time = _parse_hhmm(raw_st.strip(), '每日最晚停止时间')
            else:
                new_stop_time = old_stop_time

            old_cf = str(task_slot.get('corpus_file') or '').strip()
            new_cf = old_cf
            new_cf_name = str(task_slot.get('corpus_file_name') or '')
            new_cf_count = int(task_slot.get('corpus_file_count') or 0)
            new_deck = None
            new_inline_messages = None
            if 'corpus_file' in updates:
                req_cf = '' if updates['corpus_file'] is None else str(updates['corpus_file']).strip()
                if req_cf != old_cf:
                    rkey = str(task_slot.get('id') or '').strip() or target_key(acc, task_slot.get('chat', ''))
                    avoid_recent = list(((self._state.get('recent_sent_texts') or {}).get(rkey)) or [])
                    if req_cf:
                        if not CORPUS_FILE_ID_RE.fullmatch(req_cf):
                            raise ValueError('语料 TXT 文件标识无效')
                        cf_lines = read_corpus_txt_lines(req_cf, base_dir=self._base_dir)
                        if not cf_lines:
                            raise ValueError('所选语料 TXT 文件内容为空')
                        if len(cf_lines) > MAX_CORPUS_FILE_LINES:
                            raise ValueError(f'语料 TXT 最多允许 {MAX_CORPUS_FILE_LINES} 条发言')
                        cf_entry = next((it for it in list_corpus_files(base_dir=self._base_dir) if it.get('id') == req_cf), None)
                        new_cf = req_cf
                        new_cf_name = (cf_entry.get('name') if cf_entry else '') or req_cf
                        new_cf_count = len(cf_lines)
                        new_inline_messages = []
                        new_deck = MessageDeck(cf_lines, order=task_slot.get('order', 'random'), rng=self._rng, avoid_recent=avoid_recent)
                    else:
                        if 'messages' in updates and updates.get('messages') is not None:
                            new_inline_messages = parse_messages(updates['messages'])
                        elif isinstance(task_slot.get('messages'), list) and task_slot.get('messages'):
                            new_inline_messages = list(task_slot['messages'])
                        else:
                            raise ValueError('当前任务未保留手动文本池，请保持使用语料 TXT 或停止后重新配置')
                        new_cf = ''
                        new_cf_name = ''
                        new_cf_count = 0
                        new_deck = MessageDeck(new_inline_messages, order=task_slot.get('order', 'random'), rng=self._rng, avoid_recent=avoid_recent)

            segments = ctx.get('segments')
            new_segments = None
            cur_idx = int(ctx.get('cur_seg_idx') or 0)
            cur_seg_sent = int(ctx.get('cur_seg_sent') or 0)
            if isinstance(segments, list) and segments and 0 <= cur_idx < len(segments):
                new_segments = copy.deepcopy(segments)
                old_cur_rem = max(0, int(new_segments[cur_idx].get('count') or 0) - cur_seg_sent)
                delta = new_rem - cur_rem
                if delta > 0:
                    if cur_idx == len(new_segments) - 1:
                        target_idx = cur_idx
                    else:
                        imm_idx = next((i for i in range(len(new_segments) - 1, cur_idx, -1) if new_segments[i].get('kind') == 'immediate'), None)
                        if imm_idx is not None:
                            target_idx = imm_idx
                        elif new_segments[cur_idx].get('kind') == 'window' and ctx.get('window_end_ts') is not None:
                            cur_ws_adj = new_segments[cur_idx].get('window_start')
                            cur_start_ts = max(now_dt.timestamp(), cur_ws_adj.timestamp()) if cur_ws_adj is not None else now_dt.timestamp()
                            eff_sec_cur = float(ctx['window_end_ts']) - cur_start_ts
                            cand_cur_rem = old_cur_rem + delta
                            if eff_sec_cur >= 5 and cand_cur_rem <= _max_messages_for_duration(eff_sec_cur, float(new_int_min), new_mpm):
                                target_idx = cur_idx
                            else:
                                target_idx = len(new_segments) - 1
                        else:
                            target_idx = cur_idx
                    new_segments[target_idx]['count'] = int(new_segments[target_idx].get('count') or 0) + delta
                elif delta < 0:
                    rem_cut = -delta
                    for i in range(len(new_segments) - 1, cur_idx - 1, -1):
                        if rem_cut <= 0:
                            break
                        floor_cnt = cur_seg_sent if i == cur_idx else 0
                        cur_cnt = int(new_segments[i].get('count') or 0)
                        can_cut = max(0, cur_cnt - floor_cnt)
                        if can_cut > 0:
                            cut = min(can_cut, rem_cut)
                            new_cnt = cur_cnt - cut
                            new_segments[i]['count'] = new_cnt
                            if int(new_segments[i].get('min_count') or 0) > new_cnt:
                                new_segments[i]['min_count'] = new_cnt
                            rem_cut -= cut
                    if rem_cut > 0:
                        raise ValueError('当前分段已完成进度与剩余数量冲突，无法继续调少')

                # 提前校验后续时间段窗口容量（无论增条还是收紧间隔/每分钟上限均校验）
                if delta > 0 or new_int_min > old_int_min or new_mpm != old_mpm:
                    for s_idx in range(cur_idx + 1, len(new_segments)):
                        seg_chk = new_segments[s_idx]
                        if seg_chk.get('kind') != 'window' or int(seg_chk.get('count') or 0) <= 0:
                            continue
                        t_win_start = seg_chk.get('window_start')
                        t_win_end = seg_chk.get('window_end')
                        if t_win_end is not None:
                            t_eff_start = t_win_start if (t_win_start is not None and t_win_start > now_dt) else now_dt
                            t_sec = _elapsed_sec(t_win_end, t_eff_start)
                            t_cap = _max_messages_for_duration(t_sec, float(max(MIN_INTERVAL_SECONDS, new_int_min)), new_mpm)
                            if int(seg_chk.get('count') or 0) > t_cap:
                                lbl = seg_chk.get('window_label') or '后续时间段'
                                raise ValueError(f'目标时间段剩余时间按当前间隔最多可发 {t_cap} 条（{lbl}），请调小剩余条数或放宽限制')
                new_cur_rem = max(0, int(new_segments[cur_idx].get('count') or 0) - cur_seg_sent)
                has_more = any(int(s.get('count') or 0) > 0 for s in new_segments[cur_idx + 1:])
                if ctx.get('window_end_ts') is not None:
                    cur_ws_end = new_segments[cur_idx].get('window_start')
                    cur_start_end_ts = max(now_dt.timestamp(), cur_ws_end.timestamp()) if cur_ws_end is not None else now_dt.timestamp()
                    eff_sec = float(ctx['window_end_ts']) - cur_start_end_ts
                    eff_min = float(max(MIN_INTERVAL_SECONDS, new_int_min))
                    win_cap = _max_messages_for_duration(eff_sec, eff_min, new_mpm)
                    if new_cur_rem > 0 and eff_sec < 5 and (not has_more or new_cur_rem > old_cur_rem):
                        raise ValueError('当前设定时间段已结束或即将结束，无法继续；请停止任务后调整')
                    if new_cur_rem > win_cap and (eff_sec >= 5 or not has_more or new_cur_rem > old_cur_rem):
                        if not has_more or new_cur_rem > old_cur_rem or new_int_min > old_int_min or new_mpm != old_mpm:
                            hint = f'≥{int(eff_min)} 秒间隔' + (f'且每分钟≤{new_mpm} 条' if new_mpm > 0 else '')
                            raise ValueError(
                                f'当前时间段剩余时间按{hint}最多可再发 {win_cap} 条，请调小剩余条数或放宽限制'
                            )
                        seg_min_req = int(new_segments[cur_idx].get('min_count') or 0)
                        seg_done = max(0, sent_now - int(ctx.get('segment_start_sent') or 0))
                        if resume_after and seg_min_req > 0 and (seg_done + win_cap) < seg_min_req:
                            raise ValueError(
                                f'当前时间段剩余时间最多可再发 {win_cap} 条（还剩 {new_cur_rem} 条未发，'
                                f'无法满足本时段不少于 {seg_min_req} 条条件），无法继续；请停止任务后调整'
                            )

            changes = []
            if new_rem != cur_rem:
                changes.append(f'剩余 {new_rem} 条（总计 {new_total} 条）')
            if new_batch != old_batch:
                changes.append(f'每批 {new_batch} 条')
            if (new_int_min, new_int_max) != (old_int_min, old_int_max):
                changes.append(f'句间 {new_int_min}–{new_int_max}s')
            if (new_rest_min, new_rest_max) != (old_rest_min, old_rest_max):
                changes.append(f'批休 {new_rest_min}–{new_rest_max}s')
            if new_mpm != old_mpm:
                changes.append(f'每分钟上限 {new_mpm} 条' if new_mpm > 0 else '关闭每分钟上限')
            if new_del_on != old_del_on or (new_del_on and new_del_sec != old_del_sec):
                changes.append(f'自动撤回 {new_del_sec}s' if new_del_on else '关闭自动撤回')
            if new_show != old_show:
                changes.append('显示窗口' if new_show else '后台发送')
            if has_stop_update and new_stop_time != old_stop_time:
                changes.append(f'自动停止 {new_stop_time}' if new_stop_time else '关闭自动停止')
            if new_cf != old_cf:
                changes.append(f'切换语料「{new_cf_name}」' if new_cf else '切换为手动文本池')

            patch_fields = {
                'total_count': new_total,
                'batch_size': new_batch,
                'interval_min_seconds': new_int_min,
                'interval_max_seconds': new_int_max,
                'rest_min_seconds': new_rest_min,
                'rest_max_seconds': new_rest_max,
                'max_per_minute': new_mpm,
                'delete_after_enabled': new_del_on,
                'delete_after_seconds': new_del_sec,
                'show_browser': new_show,
                'stop_time': new_stop_time,
                'corpus_file': new_cf,
                'corpus_file_name': new_cf_name,
                'corpus_file_count': new_cf_count,
            }
            if new_inline_messages is not None:
                patch_fields['messages'] = new_inline_messages
            task_slot.update(copy.deepcopy(patch_fields))
            if isinstance(task_slot.get('reservation'), dict):
                task_slot['reservation']['stop_time'] = new_stop_time
            if task_ref is not task_slot:
                task_ref.update(copy.deepcopy(patch_fields))
                if isinstance(task_ref.get('reservation'), dict):
                    task_ref['reservation']['stop_time'] = new_stop_time
            if has_stop_update and new_stop_time != old_stop_time:
                if new_stop_time:
                    hs_dt = resolve_task_stop_dt(new_stop_time, now_dt, tzinfo=now_dt.tzinfo)
                    hs_ts = hs_dt.timestamp() if hs_dt is not None else None
                    hs_iso = hs_dt.isoformat(timespec='seconds') if hs_dt is not None else ''
                else:
                    hs_ts = None
                    hs_iso = ''
                ctx['hard_stop_ts'] = hs_ts
                ctx['hard_stop_time'] = new_stop_time
                slot['hard_stop_ts'] = hs_ts
                slot['hard_stop_time'] = new_stop_time
                slot['hard_stop_at'] = hs_iso
            if new_deck is not None:
                ctx['deck_ref'] = new_deck

            slot['total_count'] = new_total
            ctx['planned_total'] = new_total
            ctx['adjusted_rev'] = int(ctx.get('adjusted_rev') or 0) + 1
            if new_segments is not None and isinstance(segments, list):
                segments[:] = new_segments
                ctx['segment_end_sent'] = int(ctx.get('segment_start_sent') or 0) + int(segments[cur_idx].get('count') or 0)
                ctx['segment_min_count'] = max(0, _safe_int(segments[cur_idx].get('min_count'), 0))
                ctx['has_more_segments'] = any(int(s.get('count') or 0) > 0 for s in segments[cur_idx + 1:])
                old_sp = ctx.get('segment_progress') if isinstance(ctx.get('segment_progress'), list) else []
                updated_sp = _build_segment_progress(segments)
                for idx_sp, item_sp in enumerate(updated_sp):
                    if idx_sp == cur_idx:
                        item_sp['sent'] = cur_seg_sent
                    elif idx_sp < len(old_sp) and isinstance(old_sp[idx_sp], dict):
                        item_sp['sent'] = max(0, _safe_int(old_sp[idx_sp].get('sent'), 0))
                ctx['segment_progress'] = updated_sp
                slot['segment_progress'] = copy.deepcopy(updated_sp)
            else:
                ctx['segment_end_sent'] = new_total
                sp_list = slot.get('segment_progress')
                if isinstance(sp_list, list) and sp_list:
                    sp_list[0]['count'] = new_total
                    sp_list[0]['sent'] = sent_now
                    ctx['segment_progress'] = copy.deepcopy(sp_list)

            if changes:
                self._append_log({
                    'time': now_dt.isoformat(timespec='seconds'),
                    'text': f"已暂停微调：{' · '.join(changes)}",
                    'ok': True,
                }, account=acc)

            if resume_after:
                ctx['pause_requested'] = False
                slot['pause_requested'] = False
                slot['status'] = 'waiting'
                slot['phase'] = f'已应用调整并恢复发言（剩余 {new_rem} 条，共 {new_total} 条）'
            else:
                slot['phase'] = f'已暂停发送（已调整：剩余 {new_rem} 条，共 {new_total} 条）'
            self._sync_primary_state_locked(preferred_account=acc)
            self._save_state()
            pending_deletes = list(self._state.get('pending_deletes') or [])
            run_summary = self._summarize_slot_locked(slot, ctx, now_dt, eff_cfg, pending_deletes)
            return {
                'ok': True,
                'active': True,
                'paused': not resume_after,
                'status': slot['status'],
                'run': run_summary,
                'changes': changes,
            }

    def stop(self, account=None, run_id=None):
        with self._lock:
            targets = self._resolve_targets_locked(account=account, run_id=run_id)
            if account:
                self._pending_queues.pop(account, None)
            elif run_id:
                for acc, _ in targets:
                    self._pending_queues.pop(acc, None)
            else:
                self._pending_queues.clear()
            if not targets:
                return {'ok': True, 'active': self._any_active_locked(), 'status': self._state.get('status', 'idle')}
            for acc, slot in targets:
                ctx = self._ctx_for(acc)
                ctx['stop_requested'] = True
                ctx['pause_requested'] = False
                slot['pause_requested'] = False
                slot['recoverable_failure'] = False
                slot['next_auto_retry_at'] = None
                slot['status'] = 'stopping'
                if ctx['sending_now']:
                    slot['phase'] = '正在完成本条发送并安全恢复草稿后停止…'
                else:
                    slot['phase'] = '正在停止任务…'
                    t = ctx.get('task')
                    if t and not t.done() and self._loop:
                        self._loop.call_soon_threadsafe(t.cancel)
                    elif t is None or t.done():
                        # 协程已异常结束但未能进入常规收尾时，直接落盘释放槽位与账号锁防止永久卡死
                        self._finish_locked('stopped', '已手动停止群聊发言（已清理异常退出任务槽）', cfg=self._safe_cfg(), account=acc)
            self._sync_primary_state_locked()
            self._save_state()
        return {'ok': True, 'active': self._any_active_locked(), 'status': self._state.get('status', 'stopping')}

    async def probe_target(self, raw, cfg, *, caller_reserved=False):
        """Read-only target pre-check verifying login, chat/topic access, and no restrictions."""
        if not isinstance(raw, dict):
            raise ValueError('预检参数必须是对象')
        account_name = str(raw.get('account') or '').strip()
        if not account_name:
            raise ValueError('请选择发送账号')
        account = next(
            (a for a in (cfg or {}).get('accounts', []) if isinstance(a, dict) and a.get('name') == account_name),
            None,
        )
        if account is None:
            raise ValueError(f'账号「{account_name}」不在当前已保存配置中')
        chat = str(raw.get('chat') or '').strip().lstrip('#')
        if not _CHAT_RE.fullmatch(chat):
            raise ValueError('请输入有效的数字会话 ID 或 @用户名')
        title = str(raw.get('title') or '').strip()[:120]
        folder = str(raw.get('folder') or '').strip()[:64]
        is_forum = bool(raw.get('is_forum'))
        topic = str(raw.get('topic') or '').strip()
        topic_id = str(raw.get('topic_id') or '').strip()
        if is_forum and (not topic or not (topic_id.isdigit() and int(topic_id) > 0)):
            raise ValueError('论坛群必须先识别并选择具体发送话题后再检查')
        with self._lock:
            acc_sending = bool((self._ctxs.get(account_name) or {}).get('sending_now'))
            cleanup_uses_acc = self._cleanup_active_locked() and any(
                isinstance(it, dict) and it.get('account') == account_name
                for it in (self._state.get('pending_deletes') or [])
            )
            if (not caller_reserved and self._is_checkin_busy()) or acc_sending or cleanup_uses_acc:
                raise RuntimeError('当前有任务正在占用该账号浏览器，请稍后再执行只读检查')
        lock_path = _root_dir(self._base_dir) / 'data' / 'locks' / 'round.lock'
        if not _try_lock_free(lock_path):
            raise RuntimeError('当前正在执行签到或体检任务，请等待完成后再执行只读检查')
        run_cfg = copy.deepcopy(cfg or {})
        run_cfg['web_headless'] = True
        zone_token = None
        engine = None
        started = time.monotonic()
        try:
            zone_token = set_timezone(run_cfg)
            engine = self._engine_factory(account, run_cfg)
            if is_real_web_engine(engine, run_cfg) and hasattr(engine, 'preflight_network'):
                await engine.preflight_network()
            await engine.launch()
            if hasattr(engine, 'is_logged_in'):
                if not await engine.is_logged_in():
                    return {
                        'ok': False, 'account': account_name, 'chat': chat,
                        'name': title or chat, 'topic': topic, 'composer': False,
                        'error': '账号尚未登录或登录态失效，请先扫码登录',
                        'elapsed': round(time.monotonic() - started, 2),
                    }
            elif hasattr(engine, 'ensure_login'):
                await engine.ensure_login()
            probed_uid = ''
            if hasattr(engine, 'resolve_self_user_id'):
                try:
                    probed_uid = await engine.resolve_self_user_id(persist=True, retries=2) or ''
                except Exception:
                    probed_uid = ''
            if probed_uid:
                self._auth.invalidate_uid_cache(account_name)
            auth_info = (
                self._auth.verify_uid(probed_uid)
                if probed_uid
                else self._auth.check_account_prelaunch(account_name, cfg=cfg)
            )
            await engine.open_chat(
                chat,
                title or None,
                topic or None,
                folder or None,
                topic_id or None,
                require_composer=True,
            )
            if hasattr(engine, 'detect_send_restriction'):
                risk = await engine.detect_send_restriction(check_popups=True)
                if risk:
                    return {
                        'ok': False, 'account': account_name, 'chat': chat,
                        'name': title or chat, 'topic': topic, 'composer': False,
                        'uid': probed_uid,
                        'auth': auth_info,
                        'error': risk['reason'],
                        'elapsed': round(time.monotonic() - started, 2),
                    }
            return {
                'ok': True, 'account': account_name, 'chat': chat,
                'name': title or chat, 'topic': topic, 'composer': True,
                'uid': probed_uid,
                'auth': auth_info,
                'error': '',
                'elapsed': round(time.monotonic() - started, 2),
            }
        except Exception as err:
            return {
                'ok': False, 'account': account_name, 'chat': chat,
                'name': title or chat, 'topic': topic, 'composer': False,
                'error': str(err),
                'elapsed': round(time.monotonic() - started, 2),
            }
        finally:
            try:
                if engine is not None:
                    await _close_engine_safe(engine)
            except Exception:
                log.exception('[群聊发言] 关闭探测浏览器会话失败')
            finally:
                if zone_token is not None:
                    reset_timezone(zone_token)

    def is_account_sending(self, account):
        acc = str(account or '').strip()
        if not acc:
            return False
        with self._lock:
            if bool((self._ctxs.get(acc) or {}).get('sending_now')):
                return True
            if self._cleanup_active_locked():
                return any(isinstance(it, dict) and it.get('account') == acc for it in (self._state.get('pending_deletes') or []))
            return False

    async def wait_account_idle_slot(self, account, timeout=90.0):
        """Wait only for the specified single account's in-flight batch to finish without blocking other accounts."""
        acc = str(account or '').strip()
        if not acc:
            return await self.wait_until_idle_slot(timeout=timeout)
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            if not self.is_account_sending(acc):
                return True
            await self._sleep(0.15)
        raise RuntimeError(f'账号「{acc}」发言任务正在完成当前发送与草稿恢复，超时未释放锁；请稍后重试')

    @asynccontextmanager
    async def yield_for_checkin(self, timeout=90.0):
        """Signal active messager batches to yield immediately after current dispatch, wait for idle, and restore on exit."""
        with self._lock:
            self._checkin_yield_depth += 1
        try:
            await self.wait_until_idle_slot(timeout=timeout, request_yield=False)
            yield
        finally:
            with self._lock:
                self._checkin_yield_depth = max(0, self._checkin_yield_depth - 1)

    async def wait_until_idle_slot(self, timeout=90.0, *, request_yield=True):
        """Wait for all in-flight account batches to finish, preserve drafts and release locks."""
        if request_yield:
            with self._lock:
                self._checkin_yield_depth += 1
        try:
            deadline = time.monotonic() + float(timeout)
            while time.monotonic() < deadline:
                with self._lock:
                    sending = self._any_sending_locked()
                if not sending:
                    return True
                await self._sleep(0.15)
            raise RuntimeError('群聊发言任务正在完成当前发送与草稿恢复，超时未释放锁；请稍后重试')
        finally:
            if request_yield:
                with self._lock:
                    self._checkin_yield_depth = max(0, self._checkin_yield_depth - 1)

    async def wait_all_done(self):
        """Wait until all active account messager runs and per-account queues finish."""
        while True:
            with self._lock:
                tasks = [
                    ctx['task'] for ctx in self._ctxs.values()
                    if ctx.get('task') is not None and not ctx['task'].done()
                ]
                has_active = self._any_active_locked() or bool(self._pending_queues)
            if not tasks and not has_active:
                return
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            else:
                await asyncio.sleep(0.05)

    async def shutdown(self, timeout=30.0):
        with self._lock:
            self._pending_queues.clear()
            tasks = []
            for acc_k, slot in list((self._state.get('runs') or {}).items()):
                if isinstance(slot, dict) and slot.get('status') in ACTIVE_STATUSES:
                    ctx = self._ctx_for(acc_k)
                    ctx['stop_requested'] = True
                    ctx['pause_requested'] = False
                    slot['pause_requested'] = False
                    slot['status'] = 'stopping'
                    if ctx['sending_now']:
                        slot['phase'] = '服务关闭中，正在恢复原草稿并安全停止…'
                    else:
                        t = ctx.get('task')
                        if t and not t.done():
                            t.cancel()
                    if ctx.get('task') and not ctx['task'].done():
                        tasks.append(ctx['task'])
            for ctx in self._ctxs.values():
                t = ctx.get('task')
                if t and not t.done() and t not in tasks:
                    ctx['stop_requested'] = True
                    t.cancel()
                    tasks.append(t)
            if tasks or self._any_active_locked():
                self._sync_primary_state_locked()
                self._save_state()
        if not tasks:
            self._release_all_run_locks()
            self._auth.shutdown(timeout=1.5)
            return
        try:
            await asyncio.wait_for(asyncio.gather(*[asyncio.shield(t) for t in tasks], return_exceptions=True), timeout=float(timeout))
        except asyncio.TimeoutError:
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        finally:
            self._release_all_run_locks()
            self._auth.shutdown(timeout=1.5)

    async def _wait_if_paused(self, account=None):
        acc = str(account or self._primary_account or '')
        ctx = self._ctx_for(acc)
        announced = False
        while True:
            with self._lock:
                if ctx['stop_requested']:
                    raise asyncio.CancelledError()
                if not ctx['pause_requested']:
                    return announced
                slot = (self._state.get('runs') or {}).get(acc)
                cur_status = slot.get('status') if isinstance(slot, dict) else self._state.get('status')
                if not announced or cur_status != 'paused':
                    if isinstance(slot, dict):
                        slot['status'] = 'paused'
                        slot['phase'] = '已暂停发送（保留当前进度与语料队列）'
                        slot['next_send_at'] = None
                        slot['pause_requested'] = False
                        self._sync_primary_state_locked()
                    else:
                        self._state['status'] = 'paused'
                        self._state['phase'] = '已暂停发送（保留当前进度与语料队列）'
                        self._state['next_send_at'] = None
                    self._save_state()
                    announced = True
            await asyncio.sleep(0.05)

    async def _sleep_cancellable(self, seconds, target_status='waiting', phase_prefix='等待下次安全发送', deadline_ts=None, *, use_hard_stop=True, absolute_wall_ts=None, account=None):
        acc = str(account or self._primary_account or '')
        ctx = self._ctx_for(acc)
        remaining = float(seconds)

        def _effective_deadline():
            with self._lock:
                dyn_hs = ctx.get('hard_stop_ts') if use_hard_stop else None
            cands = [float(v) for v in (deadline_ts, dyn_hs) if v is not None]
            return min(cands) if cands else None

        eff_dl = _effective_deadline()
        if absolute_wall_ts is not None and self._sleep is asyncio.sleep:
            remaining = max(0.0, float(absolute_wall_ts) - local_now(self._safe_cfg()).timestamp())
        if eff_dl is not None:
            rem_cap = max(0.0, eff_dl - local_now(self._safe_cfg()).timestamp())
            remaining = min(remaining, rem_cap)
        if remaining <= 0:
            return
        next_at = (local_now(self._safe_cfg()) + timedelta(seconds=remaining)).isoformat(timespec='seconds')
        self._set_phase(target_status, f'{phase_prefix}（约 {int(round(remaining))} 秒）', next_send_at=next_at, account=acc)
        if self._sleep is not asyncio.sleep:
            rev_before = int(ctx.get('adjusted_rev') or 0)
            resumed = await self._wait_if_paused(acc)
            if resumed:
                with self._lock:
                    segs = ctx.get('segments')
                    c_idx = int(ctx.get('cur_seg_idx') or 0)
                    c_sent = int(ctx.get('cur_seg_sent') or 0)
                    if isinstance(segs, list) and 0 <= c_idx < len(segs) and c_sent >= int(segs[c_idx].get('count') or 0):
                        return
                    if int(ctx.get('adjusted_rev') or 0) != rev_before and '休息' in phase_prefix:
                        t_ref = ctx.get('task_ref') or {}
                        rest_cap = float(max(MIN_INTERVAL_SECONDS, _safe_int(t_ref.get('rest_max_seconds'), DEFAULT_REST_MAX)))
                        remaining = min(remaining, rest_cap)
                if absolute_wall_ts is not None:
                    remaining = min(remaining, max(0.0, float(absolute_wall_ts) - self._rate_clock_ts()))
                eff_dl = _effective_deadline()
                if eff_dl is not None:
                    remaining = min(remaining, max(0.0, eff_dl - local_now(self._safe_cfg()).timestamp()))
                next_at = (local_now(self._safe_cfg()) + timedelta(seconds=remaining)).isoformat(timespec='seconds')
                self._set_phase(target_status, f'{phase_prefix}（约 {int(round(remaining))} 秒）', next_send_at=next_at, account=acc)
            with self._lock:
                if ctx['stop_requested']:
                    raise asyncio.CancelledError()
            if remaining > 0:
                await self._sleep_tracked(remaining)
            await self._wait_if_paused(acc)
            with self._lock:
                if ctx['stop_requested']:
                    raise asyncio.CancelledError()
            return
        deadline = time.monotonic() + remaining
        while True:
            with self._lock:
                if ctx['stop_requested']:
                    raise asyncio.CancelledError()
                pause_now = ctx['pause_requested']
            if pause_now:
                paused_left = max(0.0, deadline - time.monotonic())
                rev_before = int(ctx.get('adjusted_rev') or 0)
                await self._wait_if_paused(acc)
                with self._lock:
                    segs = ctx.get('segments')
                    c_idx = int(ctx.get('cur_seg_idx') or 0)
                    c_sent = int(ctx.get('cur_seg_sent') or 0)
                    if isinstance(segs, list) and 0 <= c_idx < len(segs) and c_sent >= int(segs[c_idx].get('count') or 0):
                        return
                    if int(ctx.get('adjusted_rev') or 0) != rev_before and '休息' in phase_prefix:
                        t_ref = ctx.get('task_ref') or {}
                        rest_cap = float(max(MIN_INTERVAL_SECONDS, _safe_int(t_ref.get('rest_max_seconds'), DEFAULT_REST_MAX)))
                        paused_left = min(paused_left, rest_cap)
                if absolute_wall_ts is not None:
                    # 绝对墙钟目标（如窗口开始、待删到期、滑窗释放）在暂停恢复后不叠加平移等待
                    paused_left = max(0.0, float(absolute_wall_ts) - local_now(self._safe_cfg()).timestamp())
                eff_dl = _effective_deadline()
                if eff_dl is not None:
                    paused_left = min(paused_left, max(0.0, eff_dl - local_now(self._safe_cfg()).timestamp()))
                deadline = time.monotonic() + paused_left
                resumed_at = (local_now(self._safe_cfg()) + timedelta(seconds=paused_left)).isoformat(timespec='seconds')
                self._set_phase(target_status, f'{phase_prefix}（约 {int(round(paused_left))} 秒）', next_send_at=resumed_at, account=acc)
            left = (float(absolute_wall_ts) - local_now(self._safe_cfg()).timestamp()) if absolute_wall_ts is not None else (deadline - time.monotonic())
            eff_dl = _effective_deadline()
            if eff_dl is not None:
                left = min(left, eff_dl - local_now(self._safe_cfg()).timestamp())
            if left <= 0:
                break
            await self._sleep(min(left, 0.15))

    async def _wait_intra_batch(self, seconds, window_end_ts, *, sent_now, total_count, engine=None, task=None, skip_delete_ids=None, account=None):
        """Sleep inside an open batch while reacting quickly to stop/pause/check-in signals and due deletes."""
        acc = str(account or (task or {}).get('account') or self._primary_account or '')
        ctx = self._ctx_for(acc)
        remaining = float(seconds)
        next_at = (local_now(self._safe_cfg()) + timedelta(seconds=remaining)).isoformat(timespec='seconds')
        self._set_phase('running', f'同批发送中（{sent_now}/{total_count}）· 距下句约 {int(round(remaining))} 秒', next_send_at=next_at, account=acc)
        did_delete_touch = False

        async def _maybe_clean_intra():
            nonlocal did_delete_touch
            if engine is not None and task is not None and task.get('delete_after_enabled'):
                _, handled = await self._delete_due_in_open_engine(
                    engine,
                    task,
                    due_before=self._wall_ts(),
                    allow_hash_jump=False,
                    respect_stop=True,
                    exclude_ids=skip_delete_ids,
                    not_in_view_out=skip_delete_ids,
                    account=acc,
                )
                if handled > 0:
                    did_delete_touch = True

        if self._sleep is not asyncio.sleep:
            with self._lock:
                if ctx['stop_requested'] or ctx['pause_requested']:
                    return 'yield'
            if engine is not None and task is not None and task.get('delete_after_enabled'):
                left = remaining
                while left > 0:
                    due_items = self._matching_pending_deletes(
                        task,
                        due_before=self._wall_ts() + left,
                        exclude_ids=skip_delete_ids,
                    )
                    if not due_items:
                        break
                    wait_part = max(0.0, min(left, float(due_items[0]['due_ts']) - self._wall_ts()))
                    if wait_part > 0:
                        await self._sleep_tracked(wait_part)
                        left -= wait_part
                    with self._lock:
                        if ctx['stop_requested'] or ctx['pause_requested']:
                            return 'yield'
                    await _maybe_clean_intra()
                if left > 0:
                    await self._sleep_tracked(left)
            else:
                await self._sleep_tracked(remaining)
            with self._lock:
                if ctx['stop_requested'] or ctx['pause_requested']:
                    return 'yield'
            await _maybe_clean_intra()
            cfg = self._safe_cfg()
            if self._is_checkin_busy() or self._buffer_wait(cfg, account=acc) > 0:
                return 'yield'
            if window_end_ts is not None and local_now(cfg).timestamp() >= window_end_ts:
                return 'window_end'
            if did_delete_touch and engine is not None:
                await self._best_effort_align_bottom(engine, timeout=2.5)
            return 'ok'

        deadline = time.monotonic() + remaining
        while True:
            with self._lock:
                if ctx['stop_requested'] or ctx['pause_requested']:
                    return 'yield'
            cfg = self._safe_cfg()
            if self._is_checkin_busy() or self._buffer_wait(cfg, account=acc) > 0:
                return 'yield'
            if window_end_ts is not None and local_now(cfg).timestamp() >= window_end_ts:
                return 'window_end'
            await _maybe_clean_intra()
            left = deadline - time.monotonic()
            if left <= 0:
                if did_delete_touch and engine is not None:
                    await self._best_effort_align_bottom(engine, timeout=2.5)
                return 'ok'
            await self._sleep(min(left, 0.15))

    def _buffer_wait(self, cfg, now_dt=None, *, account=None):
        acc = str(account or self._primary_account or '')
        trig = bool(self._ctx_for(acc).get('triggered_by_checkin')) if acc else False
        return checkin_buffer_wait_seconds(
            cfg,
            now_dt=now_dt,
            triggered_by_checkin=trig,
            base_dir=self._base_dir,
        )

    async def _yield_for_checkin(self, account=None, *, ignore_hard_stop=False):
        acc = str(account or self._primary_account or '')
        ctx = self._ctx_for(acc)
        announced_mode = None
        while True:
            await self._wait_if_paused(acc)
            with self._lock:
                if ctx['stop_requested']:
                    raise asyncio.CancelledError()
                hs_ts = None if ignore_hard_stop else ctx.get('hard_stop_ts')
            cfg = self._safe_cfg()
            if hs_ts is not None and local_now(cfg).timestamp() >= float(hs_ts):
                return
            busy = self._is_checkin_busy()
            buf_wait = self._buffer_wait(cfg, account=acc)
            if not busy and buf_wait <= 0:
                return
            if busy and announced_mode != 'busy':
                self._set_phase('waiting_checkin', '当前正在执行签到或扫描，已暂停发言并让路', next_send_at=None, account=acc)
                announced_mode = 'busy'
            elif not busy and buf_wait > 0 and announced_mode != 'buffer':
                info = checkin_schedule_info(cfg)
                resume_at = (local_now(cfg) + timedelta(seconds=buf_wait)).isoformat(timespec='seconds')
                self._set_phase(
                    'waiting_checkin',
                    f"避让每日定时签到（{info['time']}）前后 {CHECKIN_BUFFER_MINUTES} 分钟保护窗口",
                    next_send_at=resume_at,
                    account=acc,
                )
                announced_mode = 'buffer'
            await self._sleep(0.5 if self._sleep is asyncio.sleep else min(max(0.05, buf_wait), 0.5))

    def _safe_cfg(self):
        try:
            from . import config as _cfg_mod
            if self._read_cfg is _cfg_mod.read_config:
                cpath = _cfg_mod.CONFIG_PATH
                if cpath.is_file():
                    st = cpath.stat()
                    sig = (str(cpath), st.st_mtime_ns, st.st_size)
                    cached = self._cfg_cache
                    if cached and cached[0] == sig:
                        return copy.deepcopy(cached[1])
                    cfg = self._read_cfg()
                    if isinstance(cfg, dict):
                        normalize_config(cfg)
                        self._cfg_cache = (sig, copy.deepcopy(cfg))
                    return cfg
                self._cfg_cache = None
            cfg = self._read_cfg()
            if isinstance(cfg, dict):
                normalize_config(cfg)
            return cfg
        except (Exception, SystemExit):
            return {'accounts': []}

    @asynccontextmanager
    async def _browser_slot(self, cfg, account=None, *, ignore_hard_stop=False):
        """Coordinate parallel multi-account browser sessions within max_concurrency while yielding to check-in rounds."""
        acc = str(account or self._primary_account or '')
        ctx = self._ctx_for(acc)
        round_lock_path = _root_dir(self._base_dir) / 'data' / 'locks' / 'round.lock'
        loop = asyncio.get_running_loop()
        gate = self._get_loop_gate(loop)
        max_conc = self._max_concurrency(cfg)
        lock_wait_since = None
        announced_queue = False
        acquired = False
        paused_abort = False
        hard_stop_abort = False
        while True:
            with self._lock:
                if ctx['stop_requested']:
                    raise asyncio.CancelledError()
                if ctx['pause_requested'] and acc != CLEANUP_SLOT:
                    paused_abort = True
                    break
                hs_ts_now = None if ignore_hard_stop else ctx.get('hard_stop_ts')
            if hs_ts_now is not None and acc != CLEANUP_SLOT and local_now(self._safe_cfg()).timestamp() >= float(hs_ts_now):
                hard_stop_abort = True
                break
            if self._is_checkin_busy() or self._is_account_busy(acc) or self._buffer_wait(self._safe_cfg(), account=acc) > 0:
                lock_wait_since = None
                if self._is_account_busy(acc) and not self._is_checkin_busy() and self._buffer_wait(self._safe_cfg(), account=acc) <= 0:
                    await self._sleep(0.25)
                else:
                    await self._yield_for_checkin(acc, ignore_hard_stop=ignore_hard_stop)
                continue
            if not _try_lock_free(round_lock_path):
                if lock_wait_since is None:
                    lock_wait_since = time.monotonic()
                elif time.monotonic() - lock_wait_since >= 180.0:
                    raise RuntimeError('系统执行锁正被其他任务占用，无法开启本批发言')
                await self._sleep(0.25)
                continue
            lock_wait_since = None
            max_conc = self._max_concurrency(self._safe_cfg() or cfg)
            async with gate['cond']:
                while gate['active'] >= max_conc:
                    with self._lock:
                        if ctx['stop_requested']:
                            raise asyncio.CancelledError()
                        if ctx['pause_requested'] and acc != CLEANUP_SLOT:
                            paused_abort = True
                            break
                        hs_ts_wait = None if ignore_hard_stop else ctx.get('hard_stop_ts')
                    if hs_ts_wait is not None and acc != CLEANUP_SLOT and local_now(self._safe_cfg()).timestamp() >= float(hs_ts_wait):
                        hard_stop_abort = True
                        break
                    if self._is_checkin_busy() or self._is_account_busy(acc) or self._buffer_wait(self._safe_cfg(), account=acc) > 0:
                        break
                    if not announced_queue and acc and acc != CLEANUP_SLOT:
                        announced_queue = True
                        self._set_phase(
                            'waiting',
                            f'排队等待并发浏览器槽位（当前已有 {gate["active"]}/{max_conc} 个账号并发运行中）…',
                            next_send_at=None,
                            account=acc,
                        )
                    try:
                        await asyncio.wait_for(gate['cond'].wait(), timeout=0.4)
                    except asyncio.TimeoutError:
                        max_conc = self._max_concurrency(self._safe_cfg() or cfg)
                if (
                    not paused_abort
                    and not hard_stop_abort
                    and gate['active'] < max_conc
                    and not self._is_checkin_busy()
                    and not self._is_account_busy(acc)
                    and self._buffer_wait(self._safe_cfg(), account=acc) <= 0
                    and _try_lock_free(round_lock_path)
                ):
                    gate['active'] += 1
                    acquired = True
            if paused_abort or hard_stop_abort or acquired:
                break
        try:
            yield (gate if acquired else None)
        finally:
            if acquired:
                async def _release_slot():
                    async with gate['cond']:
                        gate['active'] = max(0, gate['active'] - 1)
                        gate['cond'].notify_all()
                rel_task = asyncio.create_task(_release_slot())
                cancelled = False
                while not rel_task.done():
                    try:
                        await asyncio.shield(rel_task)
                    except asyncio.CancelledError:
                        cancelled = True
                if cancelled:
                    raise asyncio.CancelledError()

    @asynccontextmanager
    async def _launch_slot(self, gate):
        """Stagger browser launches one-by-one so multi-account parallel startup does not spike CPU."""
        async with gate['cond']:
            while gate['launching']:
                await gate['cond'].wait()
            gate['launching'] = True
        try:
            yield
        finally:
            async def _release_launch():
                async with gate['cond']:
                    gate['launching'] = False
                    gate['cond'].notify_all()
            rel_task = asyncio.create_task(_release_launch())
            cancelled = False
            while not rel_task.done():
                try:
                    await asyncio.shield(rel_task)
                except asyncio.CancelledError:
                    cancelled = True
            if cancelled:
                raise asyncio.CancelledError()

    def _matching_pending_deletes(self, target_spec=None, *, due_before=None, run_id=None, exclude_ids=None, allowed_accounts=None):
        with self._lock:
            items = list(self._state.get('pending_deletes') or [])
        skip = {str(x) for x in exclude_ids} if exclude_ids else None
        acc_allow = {str(a) for a in allowed_accounts} if allowed_accounts is not None else None
        out = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if skip and str(item.get('id') or '') in skip:
                continue
            if acc_allow is not None and str(item.get('account') or '') not in acc_allow:
                continue
            if run_id is not None and item.get('run_id') != run_id:
                continue
            if target_spec is not None:
                if item.get('account') != target_spec.get('account'):
                    continue
                if str(item.get('chat') or '') != str(target_spec.get('chat') or '').lstrip('#'):
                    continue
                if str(item.get('topic_id') or '') != str(target_spec.get('topic_id') or ''):
                    continue
                if str(item.get('topic') or '') != str(target_spec.get('topic') or ''):
                    continue
            if due_before is not None and float(item.get('due_ts') or 0.0) > float(due_before):
                continue
            out.append(copy.deepcopy(item))
        out.sort(key=lambda x: (float(x.get('due_ts') or 0.0), int(x.get('index') or 0)))
        return out

    def _apply_delete_outcome(self, item_id, mid, res, *, account=None, allow_hash_jump=True):
        status = str((res or {}).get('status') or 'error')
        reason = str((res or {}).get('reason') or '')
        with self._lock:
            pending = self._state.get('pending_deletes') or []
            kept = []
            target_acc = account
            for item in pending:
                if item.get('id') != item_id:
                    kept.append(item)
                    continue
                if not target_acc:
                    target_acc = item.get('account')
                if status in ('deleted', 'already_gone', 'skipped_mismatch'):
                    self._mark_deleted_pd_sig_locked(item)
                    continue
                if status == 'not_in_view':
                    if not allow_hash_jump:
                        kept.append(item)
                        continue
                    attempts = int(item.get('attempts') or 0) + 1
                    if attempts < 3:
                        backoff = 5 * (2 ** (attempts - 1))
                        updated = dict(item)
                        updated['attempts'] = attempts
                        updated['last_attempt_ts'] = self._wall_ts()
                        updated['due_ts'] = max(float(item.get('due_ts') or 0.0), self._wall_ts()) + backoff
                        kept.append(updated)
                    else:
                        self._mark_deleted_pd_sig_locked(item)
                    continue
                if status == 'deferred_retry':
                    def_attempts = int(item.get('deferred_attempts') or 0) + 1
                    backoff_steps = (15, 30, 60, 300, 900, 3600, 21600)
                    backoff = backoff_steps[min(def_attempts - 1, len(backoff_steps) - 1)]
                    updated = dict(item)
                    updated['deferred_attempts'] = def_attempts
                    updated['last_attempt_ts'] = self._wall_ts()
                    updated['due_ts'] = max(float(item.get('due_ts') or 0.0), self._wall_ts()) + backoff
                    kept.append(updated)
                    continue
                attempts = int(item.get('attempts') or 0) + 1
                if attempts < 3:
                    backoff = 5 * (2 ** (attempts - 1))
                    updated = dict(item)
                    updated['attempts'] = attempts
                    updated['last_attempt_ts'] = self._wall_ts()
                    updated['due_ts'] = max(float(item.get('due_ts') or 0.0), self._wall_ts()) + backoff
                    kept.append(updated)
                else:
                    self._mark_deleted_pd_sig_locked(item)
            self._state['pending_deletes'] = kept
            if status == 'deleted':
                runs_map = self._state.get('runs') or {}
                if target_acc:
                    slot = runs_map.get(target_acc)
                    if isinstance(slot, dict):
                        slot['deleted_count'] = int(slot.get('deleted_count') or 0) + 1
                cleanup_slot = runs_map.get(CLEANUP_SLOT)
                if isinstance(cleanup_slot, dict) and cleanup_slot.get('status') in ACTIVE_STATUSES:
                    cleanup_slot['deleted_count'] = int(cleanup_slot.get('deleted_count') or 0) + 1
                primary_acc = self._primary_account or ''
                if not target_acc or target_acc == primary_acc or primary_acc == CLEANUP_SLOT:
                    self._state['deleted_count'] = int(self._state.get('deleted_count') or 0) + 1
            if status != 'not_in_view':
                primary_acc = self._primary_account or ''
                log_lists = []
                if not target_acc or target_acc == primary_acc or primary_acc == CLEANUP_SLOT:
                    if isinstance(self._state.get('logs'), list):
                        log_lists.append(self._state['logs'])
                if target_acc:
                    slot = (self._state.get('runs') or {}).get(target_acc)
                    if isinstance(slot, dict) and isinstance(slot.get('logs'), list):
                        log_lists.append(slot['logs'])
                for logs_arr in log_lists:
                    for entry in reversed(logs_arr):
                        if isinstance(entry, dict) and str(entry.get('mid') or '') == str(mid):
                            if status in ('deleted', 'already_gone', 'skipped_mismatch'):
                                entry['delete_status'] = status
                                if reason and status == 'skipped_mismatch':
                                    entry['delete_note'] = reason
                            elif entry.get('delete_status') == 'scheduled' and all(x.get('id') != item_id for x in kept):
                                entry['delete_status'] = 'delete_failed'
                                if reason:
                                    entry['delete_note'] = reason
                            break
            self._save_state()
        return status

    async def _delete_due_in_open_engine(
        self,
        engine,
        target_spec,
        *,
        due_before=None,
        allow_hash_jump=True,
        respect_stop=True,
        exclude_ids=None,
        not_in_view_out=None,
        account=None,
    ):
        if not hasattr(engine, 'delete_own_message'):
            return 0, 0
        acc = str(account or (target_spec or {}).get('account') or self._primary_account or '')
        ctx = self._ctx_for(acc)
        items = self._matching_pending_deletes(target_spec, due_before=due_before, exclude_ids=exclude_ids)
        if not items:
            return 0, 0
        deleted = 0
        handled = 0
        for idx, item in enumerate(items):
            if self._is_checkin_busy():
                log.info('[群聊发言] [%s] 检测到签到任务等待，暂缓剩余待删消息清理并让出浏览器', acc)
                break
            if respect_stop:
                with self._lock:
                    if ctx['stop_requested']:
                        break
            try:
                res = await engine.delete_own_message(
                    item['mid'],
                    item['text'],
                    sent_ts=item.get('sent_ts'),
                    allow_hash_jump=allow_hash_jump,
                )
            except Exception as err:
                res = {'ok': False, 'status': 'error', 'reason': str(err)}
            status = self._apply_delete_outcome(item['id'], item['mid'], res, account=item.get('account'), allow_hash_jump=allow_hash_jump)
            if status == 'not_in_view':
                if not_in_view_out is not None:
                    not_in_view_out.add(str(item['id']))
                continue
            handled += 1
            if status == 'deleted':
                deleted += 1
                log.info('[群聊发言] [%s] 已定时自动删除消息 mid=%s（#%s）', item['account'], item['mid'], item.get('index', '?'))
            elif status == 'already_gone':
                log.info('[群聊发言] [%s] 消息 mid=%s 已不存在，跳过删除', item['account'], item['mid'])
            elif status == 'skipped_mismatch':
                log.warning('[群聊发言] [%s] 已放弃删除 mid=%s：%s', item['account'], item['mid'], res.get('reason') or '核验不通过')
            else:
                log.warning('[群聊发言] [%s] 删除 mid=%s 未成功：%s', item['account'], item['mid'], res.get('reason') or status)
            if idx + 1 < len(items):
                await asyncio.sleep(0.25 if self._sleep is asyncio.sleep else 0)
        return deleted, handled

    async def _run_delete_pass(self, cfg, *, show_browser=False, due_before=None, force_all=False, run_id=None, respect_stop=True, slot_account=None, allowed_accounts=None):
        from web_engine import AccountFrozenError, ChatRestrictedError, LoginRequiredError, TopicSelectionError
        items = self._matching_pending_deletes(
            None,
            due_before=None if force_all else (due_before if due_before is not None else self._wall_ts()),
            run_id=run_id,
            allowed_accounts=allowed_accounts,
        )
        if not items:
            return 0, 0
        groups = {}
        for item in items:
            key = (item['account'], item['chat'], item.get('topic_id', ''), item.get('topic', ''))
            groups.setdefault(key, []).append(item)

        ctrl_acc = str(slot_account or CLEANUP_SLOT)
        ctx = self._ctx_for(ctrl_acc)
        run_cfg = copy.deepcopy(cfg)
        run_cfg['web_headless'] = not show_browser
        total_deleted = 0
        total_skipped = 0
        async with self._browser_slot(run_cfg, account=ctrl_acc, ignore_hard_stop=True) as gate:
            if gate is None:
                return 0, 0
            with self._lock:
                if ctrl_acc != CLEANUP_SLOT and (ctx['pause_requested'] or ctx['stop_requested']):
                    return 0, 0
                ctx['sending_now'] = True
            zone_token = set_timezone(run_cfg)
            try:
                for (acc_name, chat, topic_id, topic), grp_items in groups.items():
                    if self._is_checkin_busy():
                        log.info('[群聊发言] 检测到签到任务等待，暂缓后续待删分组清理并让出浏览器')
                        break
                    if self._is_account_busy(acc_name):
                        log.info('[群聊发言] [%s] 账号正忙（扫码或扫描中），暂缓该账号待删消息清理', acc_name)
                        continue
                    if respect_stop:
                        with self._lock:
                            if ctx['stop_requested']:
                                break
                    account = next((a for a in cfg.get('accounts', []) if a.get('name') == acc_name), None)
                    if account is None:
                        for it in grp_items:
                            self._apply_delete_outcome(it['id'], it['mid'], {'ok': False, 'status': 'skipped_mismatch', 'reason': '账号已不存在'}, account=acc_name)
                            total_skipped += 1
                        continue
                    engine = self._engine_factory(account, run_cfg)
                    try:
                        if is_real_web_engine(engine, run_cfg) and hasattr(engine, 'preflight_network'):
                            self._set_phase('running', f'正在检测网络代理以清理「{grp_items[0].get("title") or chat}」…', next_send_at=None, account=ctrl_acc)
                            await engine.preflight_network()
                        self._set_phase('running', f'正在核对并安全清理「{grp_items[0].get("title") or chat}」到期消息…', next_send_at=None, account=ctrl_acc)
                        async with self._launch_slot(gate):
                            await engine.launch()
                        await engine.ensure_login()
                        await engine.open_chat(
                            chat,
                            grp_items[0].get('title') or None,
                            topic or None,
                            grp_items[0].get('folder') or None,
                            topic_id or None,
                            require_composer=False,
                        )
                        await self._best_effort_align_bottom(engine, timeout=5.0)
                        eng_page = getattr(engine, 'page', None)
                        if eng_page is not None and hasattr(eng_page, 'evaluate'):
                            slice_deadline = time.monotonic() + (3.0 if self._sleep is asyncio.sleep else 0.05)
                            while time.monotonic() < slice_deadline:
                                try:
                                    slice_ready = await eng_page.evaluate(
                                        "() => !!(document.querySelector('.chat.active .bubbles .bubble[data-mid], .bubbles .bubble[data-mid]') || document.querySelector('.no-messages, .empty-placeholder, .bubbles-empty'))"
                                    )
                                    if slice_ready:
                                        break
                                except Exception:
                                    break
                                await asyncio.sleep(0.15 if self._sleep is asyncio.sleep else 0)
                        if not hasattr(engine, 'delete_own_message'):
                            for it in grp_items:
                                self._apply_delete_outcome(it['id'], it['mid'], {'ok': False, 'status': 'skipped_mismatch', 'reason': '引擎不支持消息删除'}, account=acc_name)
                                total_skipped += 1
                            continue
                        target_spec = {'account': acc_name, 'chat': chat, 'topic': topic, 'topic_id': topic_id}
                        d_cnt, _ = await self._delete_due_in_open_engine(
                            engine,
                            target_spec,
                            due_before=None if force_all else (due_before if due_before is not None else self._wall_ts()),
                            allow_hash_jump=True,
                            respect_stop=respect_stop,
                            account=ctrl_acc,
                        )
                        total_deleted += d_cnt
                    except ProxyConnectivityError as err:
                        log.warning('[群聊发言] [%s] 清理待删消息时网络或代理未通，已保留记录稍后重试：%s', acc_name, err)
                        for it in grp_items:
                            self._apply_delete_outcome(it['id'], it['mid'], {'ok': False, 'status': 'deferred_retry', 'reason': str(err)}, account=acc_name)
                    except TopicSelectionError as err:
                        # 话题切换可能因短暂 DOM 未就绪失败，保留待删条目待后续重试而非永久弃删
                        log.warning('[群聊发言] [%s] 清理待删消息时话题定位暂未完成，已保留待重试：%s', acc_name, err)
                        for it in grp_items:
                            self._apply_delete_outcome(it['id'], it['mid'], {'ok': False, 'status': 'deferred_retry', 'reason': str(err)}, account=acc_name)
                    except (AccountFrozenError, ChatRestrictedError) as err:
                        for it in grp_items:
                            self._apply_delete_outcome(it['id'], it['mid'], {'ok': False, 'status': 'skipped_mismatch', 'reason': str(err)}, account=acc_name)
                            total_skipped += 1
                    except LoginRequiredError as err:
                        log.warning('[群聊发言] [%s] 清理待删消息时账号登录态失效，已保留记录待重新登录后处理：%s', acc_name, err)
                        for it in grp_items:
                            self._apply_delete_outcome(it['id'], it['mid'], {'ok': False, 'status': 'deferred_retry', 'reason': str(err)}, account=acc_name)
                    except Exception as err:
                        err_txt = str(err)
                        is_lock_busy = '正在被其他进程使用' in err_txt or '资源暂忙' in err_txt or 'lock' in err_txt.lower()
                        log.warning('[群聊发言] 清理批次打开或执行异常：%s', err)
                        for it in grp_items:
                            self._apply_delete_outcome(
                                it['id'],
                                it['mid'],
                                {'ok': False, 'status': 'deferred_retry' if is_lock_busy else 'error', 'reason': err_txt},
                                account=acc_name,
                            )
                    finally:
                        try:
                            await _close_engine_safe(engine)
                        except Exception:
                            log.exception('[群聊发言] 关闭删帖浏览器会话失败')
            finally:
                with self._lock:
                    ctx['sending_now'] = False
                reset_timezone(zone_token)
        return total_deleted, total_skipped

    def cleanup_pending_deletes(self, cfg, loop, *, visible_ok=True, due_only=False, idle_accounts_only=False):
        if loop is None or not loop.is_running():
            raise RuntimeError('后台事件循环尚未就绪，请稍后重试')
        if self._is_updating_now():
            raise RuntimeError('系统正在执行自动更新或准备重启，请等待完成后再清理待删消息')
        self._sync_external_state()
        now_dt = local_now(cfg)
        with self._lock:
            if self._is_checkin_busy():
                raise RuntimeError('当前正在执行签到或体检任务，请等待完成后再清理待删消息')
            if self._cleanup_active_locked():
                raise RuntimeError('当前已有待删消息清理任务正在运行，请稍候')
            all_pending = [it for it in (self._state.get('pending_deletes') or []) if isinstance(it, dict)]
            due_candidates = [it for it in all_pending if (not due_only or float(it.get('due_ts') or 0.0) <= self._wall_ts())]
            if not due_candidates:
                raise ValueError('当前没有可清理的到期或待删除消息记录')
            idle_pending = [
                it for it in due_candidates
                if not self._is_account_active_locked(it.get('account'))
                and not self._is_account_busy(it.get('account'))
            ]
            if not idle_pending:
                if idle_accounts_only:
                    raise ValueError('当前没有空闲账号的到期消息可清理')
                raise RuntimeError('待删消息所属账号正在运行群聊发言、扫码或扫描任务，请等待空闲或停止对应任务后再清理')
            pending = idle_pending
            allowed_accs = sorted({str(it.get('account') or '') for it in pending if it.get('account')})
            run_id = uuid.uuid4().hex[:12]
            first = pending[0]
            prev_task = self._state.get('task')
            if isinstance(prev_task, dict) and (prev_task.get('messages') or prev_task.get('corpus_file')):
                cleanup_task = copy.deepcopy(prev_task)
                cleanup_task['show_browser'] = bool(visible_ok)
                cleanup_task['delete_after_enabled'] = True
            else:
                cleanup_task = {
                    'account': first.get('account', ''),
                    'chat': first.get('chat', ''),
                    'title': first.get('title') or first.get('chat', ''),
                    'topic': first.get('topic', ''),
                    'show_browser': bool(visible_ok),
                    'delete_after_enabled': True,
                }
            self._acquire_account_lock(CLEANUP_SLOT)
            prev_state_snap = copy.deepcopy(self._state)
            prev_ctx = dict(self._ctxs.get(CLEANUP_SLOT) or {})
            had_prev_ctx = CLEANUP_SLOT in self._ctxs
            prev_primary_acc = self._primary_account
            try:
                ctx = self._ctx_for(CLEANUP_SLOT)
                ctx.update(
                    task=None,
                    stop_requested=False,
                    pause_requested=False,
                    sending_now=False,
                    cleanup_mode=True,
                    triggered_by_checkin=False,
                    scheduled_run=False,
                )
                self._loop = loop
                base_deleted = int(self._state.get('deleted_count') or 0)
                prev_primary = self._primary_account
                prev_status = self._state.get('status')
                prev_sent = int(self._state.get('sent_count') or 0)
                prev_total = int(self._state.get('total_count') or 0)
                prev_risk_error = str(self._state.get('risk_error') or '')
                preserve_unfinished = bool(
                    prev_status in {'stopped', 'failed', 'interrupted', 'halted_risk'}
                    and (
                        prev_status == 'halted_risk'
                        or (
                            isinstance(prev_task, dict)
                            and bool(prev_task.get('messages') or prev_task.get('corpus_file'))
                            and prev_total > 0
                            and prev_sent < prev_total
                            and (prev_sent > 0 or prev_status in {'failed', 'interrupted'})
                        )
                    )
                )
                cleanup_slot = {
                    'run_id': run_id,
                    'account': CLEANUP_SLOT,
                    'status': 'running',
                    'phase': f'准备核对并安全删除{"到期" if due_only else "剩余"} {len(pending)} 条消息…',
                    'task': cleanup_task,
                    'sent_count': prev_sent,
                    'total_count': prev_total,
                    'deleted_count': base_deleted,
                    'started_at': now_dt.isoformat(timespec='seconds'),
                    'ended_at': None,
                    'next_send_at': None,
                    'stop_reason': '',
                    'risk_error': '',
                    'unmet_conditions': [],
                    'logs': list(self._state.get('logs') or []),
                    'triggered_by_checkin': False,
                    'cleanup_mode': True,
                    'pause_requested': False,
                    'sending_now': False,
                }
                has_other_active = any(
                    k != CLEANUP_SLOT and isinstance(r, dict) and r.get('status') in ACTIVE_STATUSES
                    for k, r in (self._state.get('runs') or {}).items()
                )
                self._state.setdefault('runs', {})[CLEANUP_SLOT] = cleanup_slot
                if not has_other_active:
                    self._sync_primary_state_locked(preferred_account=CLEANUP_SLOT)
                    self._state['deleted_count'] = base_deleted
                else:
                    self._sync_primary_state_locked()
                self._save_state()
            except BaseException:
                self._state = prev_state_snap
                self._primary_account = prev_primary_acc
                if had_prev_ctx:
                    self._ctxs[CLEANUP_SLOT] = prev_ctx
                else:
                    self._ctxs.pop(CLEANUP_SLOT, None)
                self._release_account_lock(CLEANUP_SLOT)
                raise

        def _finish_cleanup(status, phase_msg, err_msg=''):
            with self._lock:
                self._finish_locked(status, phase_msg, err_msg, cfg=self._safe_cfg(), account=CLEANUP_SLOT)
                popped_cleanup = self._state.get('runs', {}).pop(CLEANUP_SLOT, None)
                if isinstance(popped_cleanup, dict):
                    self._mark_dismissed_run_id_locked(popped_cleanup)
                remaining_runs = {
                    k: r for k, r in (self._state.get('runs') or {}).items()
                    if k != CLEANUP_SLOT and isinstance(r, dict)
                }
                other_active = any(r.get('status') in ACTIVE_STATUSES for r in remaining_runs.values())
                if other_active:
                    self._sync_primary_state_locked()
                elif remaining_runs:
                    # 仍有其他账号槽位（如刚触发的风控熔断或失败状态）时保留真实主槽状态，避免被清理任务覆写
                    if preserve_unfinished and prev_primary and isinstance(remaining_runs.get(prev_primary), dict):
                        ps = remaining_runs[prev_primary]
                        ps['status'] = prev_status
                        ps['phase'] = phase_msg
                        ps['risk_error'] = prev_risk_error
                        self._sync_primary_state_locked(preferred_account=prev_primary)
                    else:
                        self._sync_primary_state_locked(preferred_account=prev_primary if prev_primary in remaining_runs else None)
                else:
                    self._state.update(
                        status=status,
                        phase=phase_msg,
                        risk_error=err_msg,
                        stop_reason=phase_msg,
                    )
                self._save_state()

        async def _cleanup_job():
            try:
                deleted_cnt, _ = await self._run_delete_pass(
                    cfg,
                    show_browser=visible_ok,
                    due_before=self._wall_ts() if due_only else None,
                    force_all=not due_only,
                    respect_stop=True,
                    slot_account=CLEANUP_SLOT,
                    allowed_accounts=allowed_accs or None,
                )
                with self._lock:
                    rem_cnt = len(self._state.get('pending_deletes') or [])
                    stopped = ctx['stop_requested']
                if stopped:
                    stop_msg = f'已停止清理（本次已安全删除 {deleted_cnt} 条，剩余 {rem_cnt} 条）'
                    if preserve_unfinished:
                        _finish_cleanup(prev_status, f'{stop_msg} · 原发言进度 {prev_sent} / {prev_total} 条可继续', prev_risk_error)
                    else:
                        _finish_cleanup('stopped', stop_msg)
                else:
                    msg = f'待删消息清理完成：已安全删除 {deleted_cnt} 条'
                    if rem_cnt:
                        msg += f'，尚有 {rem_cnt} 条待重试'
                    if preserve_unfinished:
                        _finish_cleanup(prev_status, f'{msg} · 原发言进度 {prev_sent} / {prev_total} 条可继续', prev_risk_error)
                    else:
                        _finish_cleanup('completed', msg)
            except asyncio.CancelledError:
                if preserve_unfinished:
                    _finish_cleanup(prev_status, f'已手动停止清理待删消息 · 原发言进度 {prev_sent} / {prev_total} 条可继续', prev_risk_error)
                else:
                    _finish_cleanup('stopped', '已手动停止清理待删消息')
            except Exception as err:
                log.exception('[群聊发言] 手动清理待删消息失败：%s', err)
                _finish_cleanup('failed', f'清理待删消息异常：{err}', str(err))

        def _attach():
            with self._lock:
                cslot = (self._state.get('runs') or {}).get(CLEANUP_SLOT) or {}
                if cslot.get('run_id') != run_id:
                    return
                if ctx['stop_requested']:
                    if preserve_unfinished:
                        _finish_cleanup(prev_status, f'已手动停止清理待删消息 · 原发言进度 {prev_sent} / {prev_total} 条可继续', prev_risk_error)
                    else:
                        _finish_cleanup('stopped', '已手动停止清理待删消息')
                    return
                t = loop.create_task(_cleanup_job())
                ctx['task'] = t

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        try:
            if running_loop is loop:
                _attach()
            else:
                loop.call_soon_threadsafe(_attach)
        except BaseException as err:
            _finish_cleanup('failed', f'启动待删消息清理任务失败：{err}', str(err))
            raise
        return run_id

    def clear_pending_deletes(self, cfg=None):
        self._sync_external_state()
        with self._lock:
            if self._any_active_locked():
                raise RuntimeError('任务正在运行中，请先停止后再清空待删记录')
            for item in (self._state.get('pending_deletes') or []):
                self._mark_deleted_pd_sig_locked(item)
            self._state['pending_deletes'] = []
            self._save_state()
        return self.get_payload(cfg)

    async def _best_effort_align_bottom(self, engine, timeout=5.0):
        if not hasattr(engine, '_scroll_chat_bottom'):
            return
        try:
            await asyncio.wait_for(engine._scroll_chat_bottom(), timeout=float(timeout))
        except Exception as err:
            log.debug('[群聊发言] 底部视图对齐未完成（继续安全发送）：%s', err)
            page = getattr(engine, 'page', None)
            latest_js = getattr(engine, '_LATEST_VIEW_JS', None)
            if page is not None and latest_js:
                try:
                    await page.evaluate(
                        latest_js,
                        {'peer': str(getattr(engine, '_expected_peer', '') or ''), 'forceClick': True, 'align': True},
                    )
                except Exception:
                    pass

    def _resolve_restriction(self, risk):
        kind = str((risk or {}).get('kind') or '')
        subkind = str((risk or {}).get('subkind') or '')
        reason = str((risk or {}).get('reason') or '')
        wait_sec = (risk or {}).get('wait_seconds')
        official = bool((risk or {}).get('official_risk'))
        if kind == 'slow_mode' or subkind == 'slow_mode':
            cd = min(600, max(5, _safe_int(wait_sec, 15))) + 2
            return {
                'action': 'cooldown',
                'seconds': cd,
                'kind': 'slow_mode',
                'phase': f'群聊处于慢速模式冷却，自动等待 {cd} 秒后继续',
                'reason': reason,
            }
        if kind == 'frozen' or subkind == 'frozen':
            return {'action': 'halt', 'reason': reason}
        is_official_flood = (
            subkind == 'official_flood'
            or official
            or (kind == 'flood_or_restricted' and bool(_OFFICIAL_FLOOD_MSG_RE.search(reason)))
        )
        if is_official_flood:
            parsed_wait = _safe_int(wait_sec, 0)
            if 1 <= parsed_wait <= 90 and 'PEER_FLOOD' not in reason.upper():
                return {'action': 'official_flood_short', 'seconds': parsed_wait, 'kind': 'official_flood', 'reason': reason}
            return {'action': 'halt', 'reason': f'触发 Telegram 官方限流/风控：{reason}'}
        if kind == 'restricted' or subkind == 'group_restricted' or kind == 'flood_or_restricted':
            msg = reason if '非 Telegram 官方' in reason else f'群内发言权限受限（非 Telegram 官方账号风控）：{reason}'
            return {'action': 'halt', 'reason': msg}
        if kind == 'send_error':
            return {'action': 'send_error', 'seconds': 15, 'kind': 'send_error', 'reason': reason}
        return {'action': 'halt', 'reason': reason}

    def _apply_restriction(self, risk, *, sent_in_batch=0, account=None):
        acc = str(account or self._primary_account or '')
        ctx = self._ctx_for(acc)
        plan = self._resolve_restriction(risk)
        act = plan['action']
        if act == 'halt':
            raise RiskHaltError(plan['reason'])
        if act == 'official_flood_short':
            ctx['official_flood_hits'] += 1
            if ctx['official_flood_hits'] > 1:
                raise RiskHaltError(f"连续触发 Telegram 官方限流，已停止保护账号（{plan['reason']}）")
            jitter = self._rng.uniform(6.0, 12.0) if self._sleep is asyncio.sleep else 6.0
            wait_val = round(float(plan['seconds']) + jitter, 1)
            return {
                'sent': sent_in_batch,
                'cooldown': (wait_val, f"触发 Telegram 官方短时限流（{plan['seconds']} 秒），自动退避等待后继续", 'official_flood'),
            }
        if act == 'send_error':
            ctx['send_error_hits'] += 1
            if ctx['send_error_hits'] > 2:
                raise RiskHaltError(plan['reason'])
            return {
                'sent': sent_in_batch,
                'cooldown': (float(plan['seconds']), f"消息发送暂未成功，等待 {plan['seconds']} 秒后重试（第 {ctx['send_error_hits']}/2 次）", 'send_error'),
            }
        return {'sent': sent_in_batch, 'cooldown': (float(plan['seconds']), plan['phase'], plan['kind'])}

    async def _send_batch(self, task, deck, sent_so_far, window_end_ts, *, seg_sent=0, seg_total=None, global_total=None, run_id=None, hard_stop_ts=None, hard_stop_time=''):
        """Send up to batch_size messages in one browser session while atomically protecting any draft."""
        from web_engine import AccountFrozenError, ChatRestrictedError, LoginRequiredError, TopicSelectionError
        cfg = self._safe_cfg()
        acc_name = task['account']
        ctx = self._ctx_for(acc_name)
        with self._lock:
            task = copy.deepcopy(ctx.get('task_ref') or task)
            if ctx.get('deck_ref') is not None:
                deck = ctx['deck_ref']
        account = next((a for a in cfg.get('accounts', []) if a.get('name') == acc_name), None)
        if account is None:
            raise ValueError(f'账号「{acc_name}」已从配置中移除，任务停止')
        run_cfg = copy.deepcopy(cfg)
        run_cfg['web_headless'] = not task.get('show_browser', False)

        batch_limit = max(1, min(MAX_BATCH_SIZE, _safe_int(task.get('batch_size'), 1)))
        seg_target = int(seg_total if seg_total is not None else task['total_count'])
        target_total = int(global_total if global_total is not None else task['total_count'])
        rem_in_batch = (batch_limit - (seg_sent % batch_limit)) if batch_limit > 1 else 1
        max_here = min(rem_in_batch, max(0, seg_target - seg_sent))
        if max_here <= 0:
            return {'sent': 0}

        async with self._browser_slot(run_cfg, account=acc_name) as gate:
            with self._lock:
                if ctx['stop_requested']:
                    raise asyncio.CancelledError()
                if ctx['pause_requested']:
                    return {'sent': 0, 'paused_early': True}
                has_ctx_hs = 'hard_stop_ts' in ctx
                cur_hs_ts = ctx.get('hard_stop_ts')
                cur_hs_time = str(ctx.get('hard_stop_time') or ('' if has_ctx_hs and cur_hs_ts is None else hard_stop_time))
            eff_hs_ts = cur_hs_ts if has_ctx_hs else hard_stop_ts
            if eff_hs_ts is not None and local_now(self._safe_cfg()).timestamp() >= float(eff_hs_ts):
                return {'sent': 0, 'hard_stop_hit': True}
            if gate is None:
                return {'sent': 0, 'paused_early': True}
            with self._lock:
                if ctx['stop_requested']:
                    raise asyncio.CancelledError()
                if ctx['pause_requested']:
                    return {'sent': 0, 'paused_early': True}
                ctx['sending_now'] = True
                slot = (self._state.get('runs') or {}).get(acc_name)
                if isinstance(slot, dict):
                    slot['sending_now'] = True
            engine = None
            zone_token = set_timezone(run_cfg)
            sent_in_batch = 0
            stop_after_batch_reason = None
            hard_stop_hit = False
            in_dispatch_zone = False

            def _cur_hs_state():
                with self._lock:
                    if 'hard_stop_ts' in ctx:
                        val = ctx.get('hard_stop_ts')
                        lbl = str(ctx.get('hard_stop_time') or '')
                        return val, lbl
                return eff_hs_ts, cur_hs_time

            def _reached_hard_stop(offset_sec=0.0):
                hs_val, _ = _cur_hs_state()
                return hs_val is not None and (local_now(self._safe_cfg()).timestamp() + float(offset_sec)) >= float(hs_val)
            intra_not_in_view_ids = set()

            def _record_draft_warning():
                warn = str(getattr(engine, 'last_draft_warning', '') or '').strip() if engine is not None else ''
                if not warn:
                    return ''
                cfg_w = self._safe_cfg()
                with self._lock:
                    slot_w = (self._state.get('runs') or {}).get(acc_name)
                    self._append_log({
                        'time': local_now(cfg_w).isoformat(timespec='seconds'),
                        'text': f'原草稿恢复告警：{warn}',
                        'ok': False,
                        'risk': True,
                    }, account=acc_name)
                    if isinstance(slot_w, dict):
                        slot_w['risk_error'] = warn
                        self._sync_primary_state_locked()
                    else:
                        self._state['risk_error'] = warn
                    self._save_state()
                log.warning('[群聊发言] [%s] 原草稿恢复需要人工核对：%s', acc_name, warn)
                return warn

            async def _snapshot_for_send(eng, scroll=True):
                if not scroll:
                    try:
                        if 'scroll' in inspect.signature(eng.snapshot_incoming).parameters:
                            return await eng.snapshot_incoming('reply_only', scroll=False)
                    except (TypeError, ValueError):
                        pass
                return await eng.snapshot_incoming('reply_only')

            try:
                engine = self._engine_factory(account, run_cfg)
                if is_real_web_engine(engine, run_cfg) and hasattr(engine, 'preflight_network'):
                    self._set_phase('running', f'检测网络代理：{task.get("title") or task["chat"]}', account=acc_name)
                    await engine.preflight_network()
                self._set_phase('running', f'启动浏览器并进入「{task.get("title") or task["chat"]}」', account=acc_name)
                async with self._launch_slot(gate):
                    await engine.launch()
                await engine.ensure_login()
                auth_ver = await self._verify_runtime_account_auth(engine, acc_name, run_cfg)
                verified_uid = auth_ver['uid']
                await engine.open_chat(
                    task['chat'],
                    task.get('title') or None,
                    task.get('topic') or None,
                    task.get('folder') or None,
                    task.get('topic_id') or None,
                    require_composer=True,
                )
                await self._best_effort_align_bottom(engine, timeout=5.0)
                if hasattr(engine, 'detect_send_restriction'):
                    pre_risk = await engine.detect_send_restriction(check_popups=True)
                    if pre_risk:
                        return self._apply_restriction(pre_risk, sent_in_batch=sent_in_batch, account=acc_name)
                if task.get('delete_after_enabled'):
                    _, handled_pre = await self._delete_due_in_open_engine(
                        engine, task, due_before=self._wall_ts(), allow_hash_jump=True, respect_stop=True, account=acc_name,
                    )
                    if handled_pre > 0:
                        await self._best_effort_align_bottom(engine, timeout=3.0)
                        if hasattr(engine, 'assert_destination'):
                            await engine.assert_destination(require_composer=True)
                pre_lo, pre_hi = self._pre_send_settle
                if pre_hi > 0:
                    await self._sleep_tracked(self._rng.uniform(pre_lo, max(pre_lo, pre_hi)))

                with self._lock:
                    if ctx['stop_requested']:
                        raise asyncio.CancelledError()
                    if ctx['pause_requested']:
                        return {'sent': 0, 'paused_early': True}
                if self._is_checkin_busy() or self._buffer_wait(self._safe_cfg(), account=acc_name) > 0:
                    return {'sent': 0, 'paused_early': True}

                early_result = None
                stop_inside_draft = False
                async with engine.preserve_draft():
                    for idx_in_batch in range(max_here):
                        with self._lock:
                            if ctx['stop_requested']:
                                stop_inside_draft = True
                                break
                            if ctx['pause_requested']:
                                early_result = {'sent': sent_in_batch, 'paused_early': True}
                                break
                        if self._is_checkin_busy() or self._buffer_wait(self._safe_cfg(), account=acc_name) > 0:
                            early_result = {'sent': sent_in_batch, 'paused_early': True}
                            break
                        hs_now_val, hs_now_lbl = _cur_hs_state()
                        if idx_in_batch > 0:
                            delay, tag = compute_next_delay(
                                task,
                                seg_sent + sent_in_batch,
                                local_now(self._safe_cfg()).timestamp(),
                                window_end_ts,
                                rng=self._rng,
                                segment_total=seg_target,
                            )
                            if delay is None:
                                stop_after_batch_reason = tag
                                break
                            if tag == 'rest_break':
                                break
                            if _reached_hard_stop(delay):
                                hard_stop_hit = True
                                stop_after_batch_reason = f'已到达设定的每日最晚停止时间（{hs_now_lbl}），已安全停止剩余发送'
                                break
                            eff_wait_end = min([v for v in (window_end_ts, hs_now_val) if v is not None], default=None)
                            outcome = await self._wait_intra_batch(
                                delay,
                                eff_wait_end,
                                sent_now=sent_so_far + sent_in_batch,
                                total_count=target_total,
                                engine=engine,
                                task=task,
                                skip_delete_ids=intra_not_in_view_ids,
                                account=acc_name,
                            )
                            if outcome == 'window_end':
                                _, hs_end_lbl = _cur_hs_state()
                                if _reached_hard_stop(0.0):
                                    hard_stop_hit = True
                                    stop_after_batch_reason = f'已到达设定的每日最晚停止时间（{hs_end_lbl}），已安全停止剩余发送'
                                else:
                                    stop_after_batch_reason = '已到达设定时间段结束边界，已安全停止剩余发送'
                                break
                            if outcome != 'ok':
                                break
                            if hasattr(engine, 'detect_send_restriction'):
                                step_risk = await engine.detect_send_restriction(check_popups=True)
                                if step_risk:
                                    early_result = self._apply_restriction(step_risk, sent_in_batch=sent_in_batch, account=acc_name)
                                    break
                            if hasattr(engine, 'assert_destination'):
                                try:
                                    await engine.assert_destination(require_composer=True)
                                except (AccountFrozenError, ChatRestrictedError, TopicSelectionError):
                                    raise
                                except Exception:
                                    log.warning('[群聊发言] [%s] 批内目标话题发生漂移，尝试自动重新进入「%s」…', acc_name, task.get('topic') or task.get('title') or task['chat'])
                                    await engine.open_chat(
                                        task['chat'],
                                        task.get('title') or None,
                                        task.get('topic') or None,
                                        task.get('folder') or None,
                                        task.get('topic_id') or None,
                                        require_composer=True,
                                    )

                        hs_now_val, hs_now_lbl = _cur_hs_state()
                        if _reached_hard_stop(0.0):
                            hard_stop_hit = True
                            stop_after_batch_reason = f'已到达设定的每日最晚停止时间（{hs_now_lbl}），已安全停止剩余发送'
                            break
                        if window_end_ts is not None and local_now(self._safe_cfg()).timestamp() >= window_end_ts:
                            stop_after_batch_reason = '已到达设定时间段结束边界，已安全停止剩余发送'
                            break

                        with self._lock:
                            eff_mpm = max(0, _safe_int((ctx.get('task_ref') or task).get('max_per_minute'), DEFAULT_MAX_PER_MINUTE))
                            mpm_wait = self._minute_rate_wait_needed(acc_name, task['chat'], eff_mpm, now_ts=self._rate_clock_ts()) if eff_mpm > 0 else 0.0
                        if mpm_wait > 0:
                            if _reached_hard_stop(mpm_wait):
                                hard_stop_hit = True
                                stop_after_batch_reason = f'已到达设定的每日最晚停止时间（{hs_now_lbl}），已安全停止剩余发送'
                                break
                            if window_end_ts is not None and local_now(self._safe_cfg()).timestamp() + mpm_wait >= window_end_ts:
                                stop_after_batch_reason = '已到达设定时间段结束边界，已安全停止剩余发送'
                                break
                            if mpm_wait <= 8.0:
                                eff_wait_end = min([v for v in (window_end_ts, hs_now_val) if v is not None], default=None)
                                wait_pad = mpm_wait + (0.05 if self._sleep is not asyncio.sleep else 0.15)
                                outcome = await self._wait_intra_batch(
                                    wait_pad,
                                    eff_wait_end,
                                    sent_now=sent_so_far + sent_in_batch,
                                    total_count=target_total,
                                    engine=engine,
                                    task=task,
                                    skip_delete_ids=intra_not_in_view_ids,
                                    account=acc_name,
                                )
                                if outcome == 'window_end':
                                    _, hs_end_lbl = _cur_hs_state()
                                    if _reached_hard_stop(0.0):
                                        hard_stop_hit = True
                                        stop_after_batch_reason = f'已到达设定的每日最晚停止时间（{hs_end_lbl}），已安全停止剩余发送'
                                    else:
                                        stop_after_batch_reason = '已到达设定时间段结束边界，已安全停止剩余发送'
                                    break
                                if outcome != 'ok':
                                    break
                            else:
                                early_result = {'sent': sent_in_batch, 'rate_limit_wait': mpm_wait}
                                break

                        with self._lock:
                            atom_mpm = max(0, _safe_int((ctx.get('task_ref') or task).get('max_per_minute'), DEFAULT_MAX_PER_MINUTE))
                            atom_wait = self._minute_rate_wait_needed(acc_name, task['chat'], atom_mpm, now_ts=self._rate_clock_ts()) if atom_mpm > 0 else 0.0
                        if atom_wait > 0.05:
                            _, hs_atom_lbl = _cur_hs_state()
                            if _reached_hard_stop(atom_wait):
                                hard_stop_hit = True
                                stop_after_batch_reason = f'已到达设定的每日最晚停止时间（{hs_atom_lbl}），已安全停止剩余发送'
                                break
                            if window_end_ts is not None and local_now(self._safe_cfg()).timestamp() + atom_wait >= window_end_ts:
                                stop_after_batch_reason = '已到达设定时间段结束边界，已安全停止剩余发送'
                                break
                            early_result = {'sent': sent_in_batch, 'rate_limit_wait': atom_wait}
                            break

                        mid_auth = self._auth.verify_uid(verified_uid)
                        if not mid_auth.get('authorized'):
                            stop_after_batch_reason = mid_auth.get('reason') or '自动发言授权已到期或被吊销，已停止后续发送'
                            early_result = {
                                'sent': sent_in_batch,
                                'auth_expired_stop': True,
                                'auth_stop_reason': stop_after_batch_reason,
                            }
                            break

                        with self._lock:
                            if ctx['stop_requested']:
                                stop_inside_draft = True
                                break
                            if ctx['pause_requested']:
                                early_result = {'sent': sent_in_batch, 'paused_early': True}
                                break
                        if self._is_checkin_busy() or self._buffer_wait(self._safe_cfg(), account=acc_name) > 0:
                            early_result = {'sent': sent_in_batch, 'paused_early': True}
                            break

                        await _snapshot_for_send(engine, scroll=False)
                        if hasattr(engine, 'page') and getattr(engine, 'page', None) and hasattr(engine, '_ARM_POPUP_CAPTURE_JS'):
                            try:
                                await engine.page.evaluate(engine._ARM_POPUP_CAPTURE_JS)
                            except Exception:
                                pass
                        message_text = deck.next()
                        before_mids = set(getattr(engine, 'last_sent_mids', ()) or ())
                        cur_num = sent_so_far + sent_in_batch + 1
                        self._set_phase('running', f'正在发送第 {cur_num} / {target_total} 条（已保护原会话草稿）', next_send_at=None, account=acc_name)
                        send_ts = time.time()
                        in_dispatch_zone = True
                        uncertain_submitted = False
                        post_check_failed = False
                        try:
                            await engine.send_text(message_text)
                        except Exception as err:
                            if hasattr(engine, 'detect_send_restriction'):
                                post_risk = await engine.detect_send_restriction(since_ts=send_ts, check_popups=True)
                                if post_risk:
                                    if (
                                        not getattr(engine, '_dispatch_attempted', False)
                                        or post_risk.get('kind') in ('slow_mode', 'send_error')
                                        or getattr(err, 'sent', None) is False
                                    ):
                                        deck.rewind(message_text)
                                    early_result = self._apply_restriction(post_risk, sent_in_batch=sent_in_batch, account=acc_name)
                                    break
                            if isinstance(err, AccountFrozenError):
                                raise RiskHaltError(str(err)) from err
                            if isinstance(err, ChatRestrictedError):
                                raise RiskHaltError(f'群内发言权限受限（非 Telegram 官方账号风控）：{err}') from err
                            if getattr(err, 'uncertain', False):
                                composer_still_has_text = '输入框尚未清空' in str(err)
                                if not composer_still_has_text and hasattr(engine, '_composer_text'):
                                    try:
                                        composer_still_has_text = bool((await engine._composer_text() or '').strip())
                                    except Exception:
                                        pass
                                if composer_still_has_text:
                                    in_dispatch_zone = False
                                    deck.rewind(message_text)
                                    log.warning('[群聊发言] [%s] 发送提交结果不明且输入框未清空，停止自动重发等待人工核对：%s', acc_name, err)
                                    uncertain_err = RuntimeError('发送提交结果不明且输入框尚未清空，为避免重复发言与草稿污染已停止自动重发，请先在 Telegram 核对')
                                    uncertain_err.uncertain = True
                                    raise uncertain_err from err
                                uncertain_submitted = True
                                await self._best_effort_align_bottom(engine, timeout=1.5)
                                if hasattr(engine, 'recover_sent_mids'):
                                    try:
                                        rec = await engine.recover_sent_mids(
                                            {'peer': str(getattr(engine, '_expected_peer', '') or ''), 'cutoff': send_ts, 'seen': sorted(str(x) for x in before_mids)},
                                            message_text,
                                        )
                                        if rec and rec.get('sent_mids'):
                                            engine.last_sent_mids.update(str(m) for m in rec['sent_mids'])
                                    except Exception:
                                        pass
                                log.warning('[群聊发言] [%s] 消息已提交但暂未确认正式 ID，继续后续发送（不中断任务）：%s', acc_name, err)
                            elif getattr(err, 'sent', None) is False or (not isinstance(err, ValueError) and getattr(engine, '_dispatch_attempted', True) is False):
                                in_dispatch_zone = False
                                deck.rewind(message_text)
                                early_result = {'sent': sent_in_batch, 'transient_error': str(err)}
                                break
                            else:
                                raise
                        in_dispatch_zone = False
                        if not uncertain_submitted and self._post_send_settle > 0:
                            try:
                                await self._sleep_tracked(self._post_send_settle)
                            except Exception as settle_err:
                                log.debug('[群聊发言] [%s] 发后等待阶段异常（消息已发送）：%s', acc_name, settle_err)
                                post_check_failed = True
                        post_risk = None
                        if not post_check_failed and hasattr(engine, 'detect_send_restriction'):
                            try:
                                post_risk = await engine.detect_send_restriction(since_ts=send_ts, check_popups=True)
                            except Exception as risk_err:
                                log.debug('[群聊发言] [%s] 发后风控检测异常（消息已发送）：%s', acc_name, risk_err)
                                post_check_failed = True
                            if post_risk and post_risk.get('kind') == 'send_error':
                                pre_sent_mids = sorted(set(getattr(engine, 'last_sent_mids', ()) or ()) - before_mids)
                                pre_server_mids = [str(m) for m in pre_sent_mids if str(m).isdigit() and int(str(m)) > 0]
                                if pre_server_mids:
                                    log.warning('[群聊发言] [%s] 已确认获得正式消息 ID %s，忽略发后残留 send_error 检测误报', acc_name, pre_server_mids[-1])
                                    post_risk = None
                                else:
                                    deck.rewind(message_text)
                                    early_result = self._apply_restriction(post_risk, sent_in_batch=sent_in_batch, account=acc_name)
                                    break
                        sent_mids = sorted(set(getattr(engine, 'last_sent_mids', ()) or ()) - before_mids)
                        server_mids = [str(m) for m in sent_mids if str(m).isdigit() and int(str(m)) > 0]
                        if not server_mids and hasattr(engine, 'page') and getattr(engine, 'page', None):
                            peer_expected = str(getattr(engine, '_expected_peer', '') or '')
                            wait_mid_budget = 2.2 if (task.get('delete_after_enabled') and self._sleep is asyncio.sleep) else 0.0
                            mid_deadline = time.monotonic() + wait_mid_budget
                            while True:
                                if hasattr(engine, '_IN_COLLECT_JS'):
                                    try:
                                        obs = await engine.page.evaluate(engine._IN_COLLECT_JS, {'peer': peer_expected, 'reset': False})
                                        for old, new in obs.get('aliases', []):
                                            if str(old) not in before_mids and (str(old) in sent_mids or not sent_mids) and str(new).isdigit() and int(str(new)) > 0:
                                                if str(new) not in server_mids:
                                                    server_mids.append(str(new))
                                                engine.last_sent_mids.add(str(new))
                                        if not server_mids:
                                            for item_rec in obs.get('items', []):
                                                m_val = str(item_rec.get('mid') or '')
                                                if (
                                                    item_rec.get('out')
                                                    and not item_rec.get('pending')
                                                    and m_val.isdigit()
                                                    and int(m_val) > 0
                                                    and m_val not in before_mids
                                                    and int(item_rec.get('ts') or 0) >= int(send_ts) - 5
                                                ):
                                                    server_mids.append(m_val)
                                                    engine.last_sent_mids.add(m_val)
                                    except Exception:
                                        pass
                                if not server_mids and hasattr(engine, 'recover_sent_mids'):
                                    try:
                                        rec = await engine.recover_sent_mids(
                                            {'peer': peer_expected, 'cutoff': send_ts, 'seen': sorted(str(x) for x in before_mids)},
                                            message_text,
                                        )
                                        for m_val in (rec or {}).get('sent_mids') or ():
                                            ms = str(m_val)
                                            if ms.isdigit() and int(ms) > 0 and ms not in before_mids:
                                                if ms not in server_mids:
                                                    server_mids.append(ms)
                                                engine.last_sent_mids.add(ms)
                                    except Exception:
                                        pass
                                if server_mids or time.monotonic() >= mid_deadline:
                                    break
                                await asyncio.sleep(0.2)
                        official_mid = server_mids[-1] if server_mids else ''
                        in_dispatch_zone = False

                        cfg_after = self._safe_cfg()
                        sent_in_batch += 1
                        entry = {
                            'index': sent_so_far + sent_in_batch,
                            'time': local_now(run_cfg).isoformat(timespec='seconds'),
                            'text': message_text[:120],
                            'mid': official_mid or (sent_mids[-1] if sent_mids else ''),
                            'ok': True,
                        }
                        pending_item = None
                        if task.get('delete_after_enabled'):
                            del_sec = int(task.get('delete_after_seconds') or DEFAULT_DELETE_AFTER_SECONDS)
                            if official_mid:
                                due_wall = self._wall_ts() + del_sec
                                due_at_iso = (local_now(run_cfg) + timedelta(seconds=del_sec)).isoformat(timespec='seconds')
                                entry['delete_status'] = 'scheduled'
                                entry['delete_due_at'] = due_at_iso
                                pending_item = {
                                    'id': uuid.uuid4().hex[:12],
                                    'mid': official_mid,
                                    'text': message_text,
                                    'sent_ts': send_ts,
                                    'due_ts': due_wall,
                                    'due_at': due_at_iso,
                                    'run_id': str(run_id or ''),
                                    'account': acc_name,
                                    'chat': str(task['chat']),
                                    'title': task.get('title') or '',
                                    'folder': task.get('folder') or '',
                                    'is_forum': bool(task.get('is_forum')),
                                    'topic': task.get('topic') or '',
                                    'topic_id': str(task.get('topic_id') or ''),
                                    'index': sent_so_far + sent_in_batch,
                                    'attempts': 0,
                                }
                            else:
                                entry['delete_status'] = 'no_server_mid'
                                log.info('[群聊发言] [%s] 第 %d 条未取得正式服务器 ID，跳过自动删除并继续后续发言', acc_name, sent_so_far + sent_in_batch)

                        with self._lock:
                            slot = (self._state.get('runs') or {}).get(acc_name)
                            if isinstance(slot, dict) and slot.get('status') in ACTIVE_STATUSES:
                                slot['sent_count'] = sent_so_far + sent_in_batch
                                c_idx_now = int(ctx.get('cur_seg_idx') or 0)
                                s_prog_now = slot.get('segment_progress')
                                if isinstance(s_prog_now, list) and 0 <= c_idx_now < len(s_prog_now) and isinstance(s_prog_now[c_idx_now], dict):
                                    s_prog_now[c_idx_now]['sent'] = int(seg_sent + sent_in_batch)
                                ctx_sp = ctx.get('segment_progress')
                                if isinstance(ctx_sp, list) and 0 <= c_idx_now < len(ctx_sp) and isinstance(ctx_sp[c_idx_now], dict):
                                    ctx_sp[c_idx_now]['sent'] = int(seg_sent + sent_in_batch)
                                self._append_log(entry, account=acc_name)
                                self._sync_primary_state_locked()
                            else:
                                self._state['sent_count'] = sent_so_far + sent_in_batch
                                self._append_log(entry)
                            if pending_item is not None:
                                self._unmark_deleted_pd_sig_locked(pending_item)
                                self._state.setdefault('pending_deletes', []).append(pending_item)
                            self._record_sent_ledger(
                                acc_name,
                                task['chat'],
                                cfg_after,
                                task_id=task.get('id'),
                                quota_date=ctx.get('quota_date'),
                                sent_text=message_text,
                                cursor=deck.cursor,
                            )
                            stop_now = ctx['stop_requested']
                            pause_now = ctx['pause_requested']
                            self._save_state()
                        log.info(
                            '[群聊发言] [%s] -> %s (%d/%d) 发送成功',
                            acc_name, task.get('title') or task['chat'], sent_so_far + sent_in_batch, target_total,
                        )
                        if post_risk:
                            early_result = self._apply_restriction(post_risk, sent_in_batch=sent_in_batch, account=acc_name)
                            break
                        if post_check_failed:
                            log.warning('[群聊发言] [%s] 发后页面连接异常，已完整记账并退出本批以自动重连后续发送', acc_name)
                            early_result = {'sent': sent_in_batch, 'transient_error': '发后页面连接断开，将自动重连继续'}
                            break
                        if stop_now or pause_now:
                            break
                        if (seg_sent + sent_in_batch) < seg_target and (sent_so_far + sent_in_batch) < target_total:
                            if self._is_checkin_busy() or self._buffer_wait(cfg_after, account=acc_name) > 0:
                                break

                if getattr(engine, 'last_draft_warning', None):
                    raise RiskHaltError(f'原草稿恢复需要人工核对，已停止后续发言：{engine.last_draft_warning}')
                if stop_inside_draft:
                    raise asyncio.CancelledError()
                if early_result is not None:
                    return early_result

                async def _wait_short_delete(sec):
                    rem = max(0.0, float(sec))
                    if rem <= 0:
                        return True
                    if self._sleep is not asyncio.sleep:
                        with self._lock:
                            if ctx['stop_requested'] or ctx['pause_requested']:
                                return False
                        if self._is_checkin_busy() or self._buffer_wait(self._safe_cfg(), account=acc_name) > 0:
                            return False
                        await self._sleep_tracked(rem)
                        with self._lock:
                            if ctx['stop_requested'] or ctx['pause_requested']:
                                return False
                        return not (self._is_checkin_busy() or self._buffer_wait(self._safe_cfg(), account=acc_name) > 0)
                    deadline = time.monotonic() + rem
                    while True:
                        with self._lock:
                            if ctx['stop_requested'] or ctx['pause_requested']:
                                return False
                        if self._is_checkin_busy() or self._buffer_wait(self._safe_cfg(), account=acc_name) > 0:
                            return False
                        left = deadline - time.monotonic()
                        if left <= 0:
                            return True
                        await self._sleep(min(left, 0.15))

                if (
                    task.get('delete_after_enabled')
                    and not ctx['stop_requested']
                    and not ctx['pause_requested']
                    and not self._is_checkin_busy()
                    and self._buffer_wait(self._safe_cfg(), account=acc_name) <= 0
                    and hasattr(engine, 'delete_own_message')
                ):
                    for _ in range(max_here + 2):
                        await self._delete_due_in_open_engine(engine, task, due_before=self._wall_ts(), allow_hash_jump=True, respect_stop=True, account=acc_name)
                        upcoming = self._matching_pending_deletes(task)
                        if not upcoming:
                            break
                        wait_soon = float(upcoming[0]['due_ts']) - self._wall_ts()
                        if wait_soon <= 0:
                            continue
                        if wait_soon > 15.0:
                            break
                        earliest_due = float(upcoming[0]['due_ts'])
                        agg_due = max(
                            float(it['due_ts']) for it in upcoming
                            if float(it['due_ts']) <= earliest_due + 2.0
                        )
                        agg_wait = min(15.0, max(wait_soon, agg_due - self._wall_ts()))
                        next_del_at = (local_now(self._safe_cfg()) + timedelta(seconds=agg_wait)).isoformat(timespec='seconds')
                        self._set_phase('running', f'本批已发完并恢复草稿 · 约 {int(round(agg_wait))} 秒后在当前窗口删除消息', next_send_at=next_del_at, account=acc_name)
                        if not await _wait_short_delete(agg_wait):
                            break
                    if not ctx['stop_requested']:
                        await self._delete_due_in_open_engine(engine, task, due_before=self._wall_ts(), allow_hash_jump=True, respect_stop=True, account=acc_name)

                return {'sent': sent_in_batch, 'window_stop_reason': stop_after_batch_reason, 'hard_stop_hit': hard_stop_hit}
            except AccountFrozenError as err:
                draft_warn = _record_draft_warning()
                msg = f'{err}（原草稿告警：{draft_warn}）' if draft_warn else str(err)
                raise RiskHaltError(msg) from err
            except ChatRestrictedError as err:
                draft_warn = _record_draft_warning()
                msg = f'群内发言权限受限（非 Telegram 官方账号风控）：{err}'
                if draft_warn:
                    msg += f'（原草稿告警：{draft_warn}）'
                raise RiskHaltError(msg) from err
            except TopicSelectionError as err:
                draft_warn = _record_draft_warning()
                if draft_warn:
                    raise RiskHaltError(f'原草稿恢复需要人工核对，已停止后续发言：{draft_warn}') from err
                if not in_dispatch_zone and '同名话题' not in str(err):
                    log.warning('[群聊发言] [%s] 话题列表暂未匹配就绪，稍后自动重连再试：%s', acc_name, err)
                    return {'sent': sent_in_batch, 'topic_error': str(err)}
                raise
            except asyncio.CancelledError:
                _record_draft_warning()
                raise
            except ProxyConnectivityError as err:
                draft_warn = _record_draft_warning()
                if draft_warn:
                    raise RiskHaltError(f'{err}（原草稿告警：{draft_warn}）') from err
                if in_dispatch_zone:
                    raise
                log.warning('[群聊发言] [%s] 网络或代理预检暂未通过，将自动退避重试（已保留 %d 条）：%s', acc_name, sent_in_batch, err)
                return {'sent': sent_in_batch, 'network_error': str(err), 'transient_error': str(err)}
            except (ValueError, RiskHaltError, LoginRequiredError, MessagerAuthError) as err:
                draft_warn = _record_draft_warning()
                if draft_warn and draft_warn not in str(err):
                    raise RiskHaltError(f'{err}（原草稿告警：{draft_warn}）') from err
                raise
            except Exception as err:
                draft_warn = _record_draft_warning()
                if draft_warn:
                    raise RiskHaltError(f'原草稿恢复需要人工核对，已停止后续发言：{draft_warn}') from err
                if in_dispatch_zone or getattr(err, 'uncertain', False) or getattr(err, 'sent', False):
                    if in_dispatch_zone and getattr(err, 'sent', None) is not False and not getattr(err, 'uncertain', False):
                        wrapped = RuntimeError(f'已触发发送后出现异常，发送状态待核对；已停止自动续发以防重发（{err}）')
                        wrapped.sent = True if getattr(err, 'sent', None) is True else None
                        wrapped.uncertain = True
                        raise wrapped from err
                    raise
                if '正在被其他进程使用' in str(err):
                    log.warning('[群聊发言] [%s] 检测到其他进程正占用账号锁，暂让出并稍后继续（已保留 %d 条）：%s', acc_name, sent_in_batch, err)
                    return {'sent': sent_in_batch, 'lock_contention': True, 'transient_error': str(err)}
                log.warning('[群聊发言] [%s] 发送前阶段遇瞬时异常（未发出当前条，已保留 %d 条）：%s', acc_name, sent_in_batch, err)
                return {'sent': sent_in_batch, 'transient_error': str(err)}
            finally:
                try:
                    if engine is not None:
                        await _close_engine_safe(engine)
                except Exception:
                    log.exception('[群聊发言] [%s] 关闭发言浏览器会话失败', acc_name)
                finally:
                    with self._lock:
                        ctx['sending_now'] = False
                        slot = (self._state.get('runs') or {}).get(acc_name)
                        if isinstance(slot, dict):
                            slot['sending_now'] = False
                    reset_timezone(zone_token)

    async def _sleep_rest_with_cleanup(self, delay, task, cfg, *, run_id=None, window_end_ts=None, account=None):
        """Sleep during inter-batch cooldown while capping waits at window_end_ts/dynamic hard_stop and interleaving deletes."""
        acc = str(account or (task or {}).get('account') or self._primary_account or '')
        rem_rest = float(delay)
        if window_end_ts is not None:
            rem_rest = min(rem_rest, max(0.0, float(window_end_ts) - local_now(self._safe_cfg()).timestamp()))
        if rem_rest <= 0:
            return
        if not task.get('delete_after_enabled'):
            await self._sleep_cancellable(rem_rest, phase_prefix='本批已发完 · 批间自然休息中', deadline_ts=window_end_ts, account=acc)
            return
        for _ in range(12):
            with self._lock:
                dyn_hs = self._ctx_for(acc).get('hard_stop_ts')
            cands = [float(v) for v in (window_end_ts, dyn_hs) if v is not None]
            eff_bound = min(cands) if cands else None
            if eff_bound is not None:
                rem_rest = min(rem_rest, max(0.0, eff_bound - local_now(self._safe_cfg()).timestamp()))
            if rem_rest <= 0:
                break
            due_candidates = self._matching_pending_deletes(task, run_id=run_id)
            if not due_candidates or rem_rest <= 15.0:
                await self._sleep_cancellable(rem_rest, phase_prefix='本批已发完 · 批间自然休息中', deadline_ts=window_end_ts, account=acc)
                return
            until_due = float(due_candidates[0]['due_ts']) - self._wall_ts()
            if until_due > rem_rest - 10.0:
                await self._sleep_cancellable(rem_rest, phase_prefix='本批已发完 · 批间自然休息中', deadline_ts=window_end_ts, account=acc)
                return
            wait_part = max(0.0, min(rem_rest - 10.0, until_due + 2.0))
            if wait_part > 0:
                await self._sleep_cancellable(wait_part, phase_prefix='批间自然休息中 · 等待到期自动删消息', deadline_ts=window_end_ts, account=acc)
                rem_rest -= wait_part
            with self._lock:
                dyn_hs = self._ctx_for(acc).get('hard_stop_ts')
            cands = [float(v) for v in (window_end_ts, dyn_hs) if v is not None]
            eff_bound = min(cands) if cands else None
            if eff_bound is not None and local_now(self._safe_cfg()).timestamp() >= eff_bound:
                return
            await self._yield_for_checkin(acc)
            cfg_now = self._safe_cfg()
            await self._run_delete_pass(cfg_now, show_browser=task.get('show_browser', False), due_before=self._wall_ts(), run_id=run_id, respect_stop=True, slot_account=acc)
        if rem_rest > 0:
            await self._sleep_cancellable(rem_rest, phase_prefix='本批已发完 · 批间自然休息中', deadline_ts=window_end_ts, account=acc)

    async def _notify_run_event(self, cfg, snapshot):
        if not snapshot:
            return
        try:
            await asyncio.to_thread(notify_messager_event, cfg, snapshot)
        except Exception:
            pass

    def _run_snapshot_locked(self, account, *, scheduled=False):
        slot = (self._state.get('runs') or {}).get(account)
        if not isinstance(slot, dict):
            return None
        t = slot.get('task') or {}
        return {
            'run_id': slot.get('run_id'),
            'account': account,
            'status': slot.get('status'),
            'task_name': t.get('name') or t.get('title') or t.get('chat', ''),
            'target_name': t.get('title') or t.get('chat', ''),
            'chat': t.get('chat', ''),
            'topic': t.get('topic', ''),
            'sent_count': slot.get('sent_count', 0),
            'total_count': slot.get('total_count', 0),
            'risk_error': slot.get('risk_error', ''),
            'stop_reason': slot.get('stop_reason', ''),
            'phase': slot.get('phase', ''),
            'unmet_conditions': list(slot.get('unmet_conditions') or []),
            'scheduled': bool(scheduled),
        }

    async def _run_loop(self, account, run_id, task, bounds, *, initial_sent=0, deck_start_index=0, avoid_recent=None):
        from web_engine import TopicSelectionError
        ctx = self._ctx_for(account)
        was_scheduled = bool(ctx.get('scheduled_run'))
        segments = bounds.get('segments') or [{
            'kind': 'window' if bounds.get('window_end') is not None else 'immediate',
            'count': int(task['total_count']),
            'window_start': bounds.get('window_start'),
            'window_end': bounds.get('window_end'),
        }]
        planned_total = int(initial_sent) + sum(int(seg['count']) for seg in segments)
        cfg = self._safe_cfg()
        try:
            raw_messages = resolve_task_messages(task, base_dir=self._base_dir)
            if not raw_messages:
                raise ValueError('发言语料内容为空，任务无法继续')
            deck = MessageDeck(raw_messages, order=task['order'], rng=self._rng, start_index=deck_start_index, avoid_recent=avoid_recent)
            with self._lock:
                if ctx['stop_requested']:
                    raise asyncio.CancelledError()
                ctx['task_ref'] = task
                ctx['deck_ref'] = deck
                ctx['segments'] = segments
                ctx['sent_total'] = int(initial_sent)
                ctx['planned_total'] = planned_total
                ctx['adjusted_rev'] = int(ctx.get('adjusted_rev') or 0)
            sent = int(initial_sent)
            transient_retries = 0
            topic_retries = 0
            window_stop_notes = []
            unmet_conditions = []
            hard_stop_dt = bounds.get('hard_stop_dt')
            hard_stop_ts = hard_stop_dt.timestamp() if hard_stop_dt is not None else bounds.get('hard_stop_ts')
            hard_stop_time = str(bounds.get('hard_stop_time') or '')
            hit_hard_stop = False
            hit_auth_stop = ''

            def _min_ts(*vals):
                nums = [float(v) for v in vals if v is not None]
                return min(nums) if nums else None

            def _past_hard_stop(offset_sec=0.0):
                return hard_stop_ts is not None and (local_now(self._safe_cfg()).timestamp() + float(offset_sec)) >= float(hard_stop_ts)

            for seg_idx, seg in enumerate(segments):
                seg_total = int(seg['count'])
                if seg_total <= 0:
                    continue
                if _past_hard_stop(0.0):
                    hit_hard_stop = True
                    break
                seg_min = max(0, _safe_int(seg.get('min_count'), 0))
                seg_label = str(seg.get('window_label') or '')
                if not seg_label and isinstance(seg.get('window'), dict):
                    seg_label = f"{seg['window'].get('start_time', '')}–{seg['window'].get('end_time', '')}"
                window_start = seg.get('window_start')
                window_end = seg.get('window_end')
                window_end_ts = window_end.timestamp() if window_end is not None else None
                if seg['kind'] == 'window' and window_start is not None and hard_stop_ts is not None and window_start.timestamp() >= float(hard_stop_ts):
                    hit_hard_stop = True
                    break
                with self._lock:
                    ctx['cur_seg_idx'] = seg_idx
                    ctx['cur_seg_sent'] = 0
                    ctx['window_end_ts'] = window_end_ts
                    ctx['segment_start_sent'] = sent
                    ctx['segment_end_sent'] = sent + seg_total
                    ctx['segment_min_count'] = seg_min
                    ctx['has_more_segments'] = any(int(s.get('count') or 0) > 0 for s in segments[seg_idx + 1:])
                    cur_slot = (self._state.get('runs') or {}).get(account)
                    if isinstance(cur_slot, dict):
                        cur_slot['window_constrained'] = bool(seg['kind'] == 'window')
                        self._sync_primary_state_locked(preferred_account=account)
                        self._save_state()
                if seg['kind'] == 'window' and window_start is not None:
                    cfg = self._safe_cfg()
                    now_ts = local_now(cfg).timestamp()
                    wait_start = window_start.timestamp() - now_ts
                    eff_min = float(max(MIN_INTERVAL_SECONDS, task['interval_min_seconds']))
                    slack = (window_end_ts - window_start.timestamp()) - max(0, seg_total - 1) * eff_min
                    if wait_start > 0:
                        start_jitter = self._rng.uniform(0.0, min(20.0, slack * 0.25)) if slack >= 20.0 else 0.0
                        target_start_wall = window_start.timestamp() + start_jitter
                        await self._sleep_cancellable(
                            wait_start + start_jitter,
                            phase_prefix='等待到达设定开始时间',
                            deadline_ts=None,
                            absolute_wall_ts=target_start_wall,
                            account=account,
                        )
                        with self._lock:
                            if 'hard_stop_ts' in ctx:
                                hard_stop_ts = ctx.get('hard_stop_ts')
                                hard_stop_time = str(ctx.get('hard_stop_time') or '')
                        if _past_hard_stop(0.0):
                            hit_hard_stop = True
                            break

                def _sync_mutable_targets():
                    nonlocal seg_total, seg_min, planned_total, deck, hard_stop_ts, hard_stop_time
                    with self._lock:
                        seg_total = int(segments[seg_idx]['count'])
                        seg_min = max(0, _safe_int(segments[seg_idx].get('min_count'), 0))
                        planned_total = int(ctx.get('planned_total') or planned_total)
                        ctx['segment_end_sent'] = int(ctx.get('segment_start_sent') or 0) + seg_total
                        ctx['segment_min_count'] = seg_min
                        ctx['has_more_segments'] = any(int(s.get('count') or 0) > 0 for s in segments[seg_idx + 1:])
                        t_ref_now = ctx.get('task_ref')
                        if isinstance(t_ref_now, dict) and 'max_per_minute' in t_ref_now:
                            task['max_per_minute'] = t_ref_now.get('max_per_minute', DEFAULT_MAX_PER_MINUTE)
                        if ctx.get('deck_ref') is not None:
                            deck = ctx['deck_ref']
                        if 'hard_stop_ts' in ctx:
                            hard_stop_ts = ctx.get('hard_stop_ts')
                            hard_stop_time = str(ctx.get('hard_stop_time') or '')

                seg_sent = 0
                while seg_sent < seg_total:
                    await self._wait_if_paused(account)
                    _sync_mutable_targets()
                    if seg_sent >= seg_total:
                        break
                    with self._lock:
                        if ctx['stop_requested']:
                            raise asyncio.CancelledError()
                    await self._yield_for_checkin(account)
                    _sync_mutable_targets()
                    if seg_sent >= seg_total:
                        break
                    if _past_hard_stop(0.0):
                        hit_hard_stop = True
                        break
                    if seg_sent == 0 and transient_retries == 0 and topic_retries == 0:
                        cfg = self._safe_cfg()
                        eff_min = float(max(MIN_INTERVAL_SECONDS, task['interval_min_seconds']))
                        need_cd = self._cross_run_cooldown_needed(account, task['chat'], local_now(cfg).timestamp(), min_gap=eff_min)
                        if need_cd > 0:
                            wait_sec = round(need_cd + self._rng.uniform(*CROSS_RUN_JITTER_RANGE), 2)
                            if _past_hard_stop(wait_sec):
                                hit_hard_stop = True
                                break
                            if window_end_ts is not None and local_now(cfg).timestamp() + wait_sec >= window_end_ts:
                                window_stop_notes.append('计入冷却后当前时间段即将结束')
                                break
                            await self._sleep_cancellable(wait_sec, phase_prefix='距上次发言时间较近，执行短冷却等待', deadline_ts=window_end_ts, account=account)
                            _sync_mutable_targets()
                            if seg_sent >= seg_total:
                                break
                            if _past_hard_stop(0.0):
                                hit_hard_stop = True
                                break
                    hit_window_stop = False
                    while True:
                        _sync_mutable_targets()
                        if seg_sent >= seg_total:
                            break
                        cfg_r = self._safe_cfg()
                        eff_mpm = max(0, _safe_int(task.get('max_per_minute'), DEFAULT_MAX_PER_MINUTE))
                        with self._lock:
                            mpm_wait = self._minute_rate_wait_needed(account, task['chat'], eff_mpm, now_ts=self._rate_clock_ts()) if eff_mpm > 0 else 0.0
                        if mpm_wait <= 0:
                            break
                        if _past_hard_stop(mpm_wait):
                            hit_hard_stop = True
                            break
                        if window_end_ts is not None and local_now(cfg_r).timestamp() + mpm_wait >= window_end_ts:
                            window_stop_notes.append('计入每分钟发言上限冷却后当前时间段将结束')
                            hit_window_stop = True
                            break
                        pad = self._rng.uniform(0.5, 1.5) if self._sleep is asyncio.sleep else 0.05
                        target_mpm_wall = local_now(cfg_r).timestamp() + mpm_wait + pad
                        await self._sleep_cancellable(
                            mpm_wait + pad,
                            target_status='waiting',
                            phase_prefix=f'已达每分钟 {eff_mpm} 条发言上限，等待 60 秒窗口释放',
                            deadline_ts=window_end_ts,
                            absolute_wall_ts=target_mpm_wall,
                            account=account,
                        )
                        await self._wait_if_paused(account)
                        await self._yield_for_checkin(account)
                    if hit_hard_stop or hit_window_stop:
                        break
                    if _past_hard_stop(0.0):
                        hit_hard_stop = True
                        break
                    if seg_sent >= seg_total:
                        break
                    if window_end_ts is not None:
                        cfg = self._safe_cfg()
                        if local_now(cfg).timestamp() >= window_end_ts:
                            window_stop_notes.append('已到达设定时间段结束边界')
                            break

                    _sync_mutable_targets()
                    if seg_sent >= seg_total:
                        break
                    batch_res = await self._send_batch(
                        task, deck, sent, window_end_ts,
                        seg_sent=seg_sent, seg_total=seg_total, global_total=planned_total, run_id=run_id,
                        hard_stop_ts=hard_stop_ts, hard_stop_time=hard_stop_time,
                    )
                    batch_sent = int(batch_res.get('sent') or 0)
                    sent += batch_sent
                    seg_sent += batch_sent
                    with self._lock:
                        ctx['sent_total'] = sent
                        ctx['cur_seg_sent'] = seg_sent
                        sp_list = ctx.get('segment_progress')
                        if isinstance(sp_list, list) and 0 <= seg_idx < len(sp_list) and isinstance(sp_list[seg_idx], dict):
                            sp_list[seg_idx]['sent'] = seg_sent
                        cur_slot_sp = (self._state.get('runs') or {}).get(account)
                        if isinstance(cur_slot_sp, dict) and isinstance(cur_slot_sp.get('segment_progress'), list) and 0 <= seg_idx < len(cur_slot_sp['segment_progress']):
                            cur_slot_sp['segment_progress'][seg_idx]['sent'] = seg_sent
                    if batch_sent > 0:
                        transient_retries = 0
                        topic_retries = 0
                        with self._lock:
                            ctx['send_error_hits'] = 0
                            cur_slot = (self._state.get('runs') or {}).get(account)
                            if isinstance(cur_slot, dict) and (
                                cur_slot.get('auto_retry_count') or cur_slot.get('recoverable_failure') or cur_slot.get('next_auto_retry_at')
                            ):
                                cur_slot['auto_retry_count'] = 0
                                cur_slot['recoverable_failure'] = False
                                cur_slot['next_auto_retry_at'] = None
                                self._sync_primary_state_locked(preferred_account=account)
                                self._save_state()
                    cfg_after = self._safe_cfg()
                    with self._lock:
                        stop_now = ctx['stop_requested']
                        pause_now = ctx['pause_requested']
                    if stop_now:
                        with self._lock:
                            self._pending_queues.pop(account, None)
                            self._finish_locked('stopped', f'已手动停止（已安全完成 {sent} / {planned_total} 条）', cfg=cfg_after, account=account)
                        return
                    if batch_res.get('hard_stop_hit'):
                        hit_hard_stop = True
                        window_stop_notes.append(batch_res.get('window_stop_reason') or f'已到达设定的每日最晚停止时间（{hard_stop_time}）')
                        log.info('[群聊发言] [%s] %s（已完成 %d / %d）', account, window_stop_notes[-1], sent, planned_total)
                        break
                    if batch_res.get('auth_expired_stop'):
                        hit_auth_stop = str(batch_res.get('auth_stop_reason') or '自动发言授权已到期或被吊销')
                        window_stop_notes.append(hit_auth_stop)
                        log.warning('[群聊发言] [%s] %s，已停止后续发送（已完成 %d / %d）', account, hit_auth_stop, sent, planned_total)
                        break
                    if batch_res.get('window_stop_reason'):
                        window_stop_notes.append(batch_res['window_stop_reason'])
                        log.info('[群聊发言] [%s] %s（已完成 %d / %d）', account, batch_res['window_stop_reason'], sent, planned_total)
                        break
                    if seg_sent >= seg_total:
                        break
                    if pause_now:
                        await self._wait_if_paused(account)
                        _sync_mutable_targets()
                        if seg_sent >= seg_total:
                            break
                        if _past_hard_stop(0.0):
                            hit_hard_stop = True
                            break
                        if batch_res.get('paused_early'):
                            continue
                    if batch_res.get('rate_limit_wait'):
                        continue
                    eff_deadline_ts = window_end_ts
                    if batch_res.get('cooldown'):
                        cd_sec, cd_phase, _ = batch_res['cooldown']
                        if _past_hard_stop(cd_sec):
                            hit_hard_stop = True
                            break
                        if window_end_ts is not None:
                            rem_win = window_end_ts - local_now(cfg_after).timestamp()
                            eff_min = float(max(MIN_INTERVAL_SECONDS, task['interval_min_seconds']))
                            if rem_win < float(cd_sec) + eff_min:
                                window_stop_notes.append('冷却等待后当前时间段将结束')
                                break
                        await self._sleep_cancellable(cd_sec, target_status='waiting', phase_prefix=cd_phase, deadline_ts=eff_deadline_ts, account=account)
                        _sync_mutable_targets()
                        if _past_hard_stop(0.0):
                            hit_hard_stop = True
                            break
                        if seg_sent >= seg_total:
                            break
                        continue
                    if batch_res.get('topic_error'):
                        topic_retries += 1
                        if topic_retries > MAX_TOPIC_RETRIES:
                            raise TopicSelectionError(batch_res['topic_error'])
                        retry_wait = TOPIC_RETRY_DELAYS[min(topic_retries - 1, len(TOPIC_RETRY_DELAYS) - 1)]
                        if _past_hard_stop(retry_wait):
                            hit_hard_stop = True
                            break
                        log.warning(
                            '[群聊发言] [%s] 话题列表暂未同步就绪，将在 %d 秒后重连继续（第 %d/%d 次）：%s',
                            account, retry_wait, topic_retries, MAX_TOPIC_RETRIES, batch_res['topic_error'],
                        )
                        await self._sleep_cancellable(
                            retry_wait,
                            phase_prefix=f'话题同步暂未就绪，自动重连继续（第 {topic_retries}/{MAX_TOPIC_RETRIES} 次）',
                            deadline_ts=eff_deadline_ts,
                            account=account,
                        )
                        _sync_mutable_targets()
                        if _past_hard_stop(0.0):
                            hit_hard_stop = True
                            break
                        if seg_sent >= seg_total:
                            break
                        continue
                    if batch_res.get('transient_error'):
                        if batch_res.get('lock_contention'):
                            if _past_hard_stop(4.0):
                                hit_hard_stop = True
                                break
                            await self._sleep_cancellable(
                                4.0,
                                phase_prefix='其他任务正在占用账号锁，等待解锁后继续',
                                deadline_ts=eff_deadline_ts,
                                account=account,
                            )
                            _sync_mutable_targets()
                            if _past_hard_stop(0.0):
                                hit_hard_stop = True
                                break
                            if seg_sent >= seg_total:
                                break
                            continue
                        if batch_sent == 0:
                            transient_retries += 1
                        if transient_retries > MAX_TRANSIENT_RETRIES:
                            raise RuntimeError(batch_res['transient_error'])
                        delay_idx = min(max(0, transient_retries - 1), len(TRANSIENT_RETRY_DELAYS) - 1)
                        retry_wait = TRANSIENT_RETRY_DELAYS[delay_idx]
                        if _past_hard_stop(retry_wait):
                            hit_hard_stop = True
                            break
                        shown_attempt = max(1, transient_retries)
                        if batch_res.get('network_error'):
                            retry_phase = f'网络或代理连接波动，自动重连重试（第 {shown_attempt}/{MAX_TRANSIENT_RETRIES} 次）'
                            log.warning(
                                '[群聊发言] [%s] 网络或代理连接未通，将在 %d 秒后自动重连重试（第 %d/%d 次）：%s',
                                account, retry_wait, shown_attempt, MAX_TRANSIENT_RETRIES, batch_res['network_error'],
                            )
                        else:
                            retry_phase = f'页面或会话同步暂未就绪，自动重连继续（第 {shown_attempt}/{MAX_TRANSIENT_RETRIES} 次）'
                            log.warning(
                                '[群聊发言] [%s] 页面连接或话题同步暂未就绪，将在 %d 秒后自动重连继续（第 %d/%d 次）：%s',
                                account, retry_wait, shown_attempt, MAX_TRANSIENT_RETRIES, batch_res['transient_error'],
                            )
                        await self._sleep_cancellable(
                            retry_wait,
                            phase_prefix=retry_phase,
                            deadline_ts=eff_deadline_ts,
                            account=account,
                        )
                        _sync_mutable_targets()
                        if _past_hard_stop(0.0):
                            hit_hard_stop = True
                            break
                        if seg_sent >= seg_total:
                            break
                        continue
                    if seg_sent >= seg_total:
                        break
                    if self._is_checkin_busy() or self._buffer_wait(cfg_after, account=account) > 0:
                        await self._yield_for_checkin(account)
                        _sync_mutable_targets()
                        if _past_hard_stop(0.0):
                            hit_hard_stop = True
                            break
                        if seg_sent >= seg_total:
                            break
                        cfg_after = self._safe_cfg()

                    delay, tag = compute_next_delay(
                        task, seg_sent, local_now(cfg_after).timestamp(), window_end_ts,
                        rng=self._rng, segment_total=seg_total,
                    )
                    if delay is None:
                        if tag != 'completed':
                            window_stop_notes.append(tag)
                            log.info('[群聊发言] [%s] %s（已完成 %d / %d）', account, tag, sent, planned_total)
                        break
                    if _past_hard_stop(delay):
                        hit_hard_stop = True
                        break
                    if tag == 'rest_break':
                        await self._sleep_rest_with_cleanup(delay, task, cfg_after, run_id=run_id, window_end_ts=window_end_ts, account=account)
                    else:
                        await self._sleep_cancellable(delay, phase_prefix='时间段分批均匀等待中' if tag == 'window' else '等待下批安全发送', deadline_ts=window_end_ts, account=account)
                    _sync_mutable_targets()
                    if _past_hard_stop(0.0):
                        hit_hard_stop = True
                        break

                if not hit_hard_stop and not hit_auth_stop and seg_sent < seg_total and seg_idx < len(segments) - 1:
                    # 前一段因到点未发满自然结束时收敛该段与总计划数，防止后续暂停微调把作废配额加到下一段
                    unspent = max(0, seg_total - seg_sent)
                    with self._lock:
                        segments[seg_idx]['count'] = seg_sent
                        sp_end = ctx.get('segment_progress')
                        if isinstance(sp_end, list) and 0 <= seg_idx < len(sp_end) and isinstance(sp_end[seg_idx], dict):
                            sp_end[seg_idx]['count'] = seg_sent
                        slot_end = (self._state.get('runs') or {}).get(account)
                        if isinstance(slot_end, dict):
                            s_sp = slot_end.get('segment_progress')
                            if isinstance(s_sp, list) and 0 <= seg_idx < len(s_sp) and isinstance(s_sp[seg_idx], dict):
                                s_sp[seg_idx]['count'] = seg_sent
                            planned_total = max(sent, int(ctx.get('planned_total') or planned_total) - unspent)
                            ctx['planned_total'] = planned_total
                            slot_end['total_count'] = planned_total
                            self._sync_primary_state_locked(preferred_account=account)
                            self._save_state()
                if seg_min > 0 and seg_sent < seg_min:
                    unmet_msg = f"时段 {seg_label or '当前时段'} 实发 {seg_sent} 条（未达不少于 {seg_min} 条条件）"
                    unmet_conditions.append(unmet_msg)
                    log.warning('[群聊发言] [%s] %s', account, unmet_msg)
                    with self._lock:
                        slot = (self._state.get('runs') or {}).get(account)
                        if isinstance(slot, dict):
                            slot.setdefault('unmet_conditions', []).append(unmet_msg)
                        self._append_log({
                            'time': local_now(self._safe_cfg()).isoformat(timespec='seconds'),
                            'text': unmet_msg,
                            'ok': False,
                        }, account=account)
                        self._sync_primary_state_locked()
                        self._save_state()
                if hit_hard_stop or hit_auth_stop:
                    break

            with self._lock:
                planned_total = int(ctx.get('planned_total') or planned_total)
            if hit_hard_stop:
                cutoff_log = f'已到达设定的每日最晚停止时间（{hard_stop_time}），安全停止（已完成 {sent} / {planned_total} 条）'
                log.info('[群聊发言] [%s] %s', account, cutoff_log)
                with self._lock:
                    self._append_log({
                        'time': local_now(self._safe_cfg()).isoformat(timespec='seconds'),
                        'text': cutoff_log,
                        'ok': True,
                    }, account=account)
                    self._sync_primary_state_locked()
                    self._save_state()

            has_pending_del = bool(self._matching_pending_deletes(task, run_id=run_id))
            if task.get('delete_after_enabled') or has_pending_del:
                with self._lock:
                    ctx['sending_finished'] = True
                    ctx['pause_requested'] = False
                    ctx['window_end_ts'] = None
                    cur_slot_fin = (self._state.get('runs') or {}).get(account)
                    if isinstance(cur_slot_fin, dict):
                        cur_slot_fin['sending_finished'] = True
                        cur_slot_fin['pause_requested'] = False
                    self._sync_primary_state_locked(preferred_account=account)
                    self._save_state()
                consec_no_progress = 0
                while True:
                    with self._lock:
                        if ctx['stop_requested']:
                            self._pending_queues.pop(account, None)
                            self._finish_locked('stopped', f'已手动停止（已安全完成 {sent} / {planned_total} 条）', cfg=self._safe_cfg(), account=account)
                            return
                    rem_items = self._matching_pending_deletes(task, run_id=run_id)
                    if not rem_items:
                        break
                    prev_rem_count = len(rem_items)
                    earliest_due = float(rem_items[0]['due_ts'])
                    wait_sec = max(0.0, earliest_due - self._wall_ts())
                    if wait_sec > 0:
                        agg_wait = wait_sec
                        if len(rem_items) > 1:
                            last_soon = max(float(it['due_ts']) for it in rem_items if float(it['due_ts']) <= earliest_due + 3.0)
                            agg_wait = max(wait_sec, last_soon - self._wall_ts())
                        target_del_wall = self._wall_ts() + agg_wait
                        await self._sleep_cancellable(
                            agg_wait,
                            phase_prefix=f'已发完 {sent}/{planned_total} 条 · 等待到期自动删除剩余 {len(rem_items)} 条消息',
                            use_hard_stop=False,
                            absolute_wall_ts=target_del_wall,
                            account=account,
                        )
                    await self._yield_for_checkin(account, ignore_hard_stop=True)
                    d_done, d_skip = await self._run_delete_pass(
                        self._safe_cfg(),
                        show_browser=task.get('show_browser', False),
                        due_before=self._wall_ts() + (0.05 if self._sleep is not asyncio.sleep else 0.0),
                        run_id=run_id,
                        respect_stop=True,
                        slot_account=account,
                    )
                    after_rem_count = len(self._matching_pending_deletes(task, run_id=run_id))
                    if d_done > 0 or d_skip > 0 or after_rem_count < prev_rem_count:
                        consec_no_progress = 0
                    else:
                        consec_no_progress += 1
                        if consec_no_progress >= 5:
                            log.warning(
                                '[群聊发言] [%s] 自动撤回连续 %d 轮未取得进展，已结束本次运行并保留剩余 %d 条待删记录供稍后重试',
                                account, consec_no_progress, after_rem_count,
                            )
                            break
            with self._lock:
                slot = (self._state.get('runs') or {}).get(account) or {}
                if hit_hard_stop and isinstance(slot, dict):
                    slot['stopped_by_cutoff'] = True
                del_total = int(slot.get('deleted_count') or self._state.get('deleted_count') or 0)
            with self._lock:
                planned_total = int(ctx.get('planned_total') or planned_total)
            if hit_auth_stop:
                done_msg = f'自动发言授权已失效并安全停止：{hit_auth_stop}（已完成 {sent} / {planned_total} 条）'
                with self._lock:
                    self._append_log({
                        'time': local_now(self._safe_cfg()).isoformat(timespec='seconds'),
                        'text': done_msg,
                        'ok': False,
                    }, account=account)
            elif hit_hard_stop:
                cutoff_base = f'已到达每日最晚停止时间（{hard_stop_time}），安全停止（已完成 {sent} / {planned_total} 条）'
                done_msg = f"{cutoff_base} · {'；'.join(unmet_conditions)}" if unmet_conditions else cutoff_base
            elif unmet_conditions:
                done_msg = f"已完成 {sent} / {planned_total} 条消息发送 · {'；'.join(unmet_conditions)}"
            elif sent >= planned_total or not window_stop_notes:
                done_msg = f'已完成全部 {sent} 条消息发送'
            else:
                done_msg = f'已完成 {sent} / {planned_total} 条消息发送（部分时间段已到点结束）'
            if task.get('delete_after_enabled') or del_total > 0:
                done_msg += f'（已安全删除 {del_total} 条）'
            next_loop = self._loop or asyncio.get_running_loop()
            cfg_done = self._safe_cfg()
            snap = None
            finished_consume_markers = []
            with self._lock:
                self._finish_locked('completed', done_msg, cfg=cfg_done, account=account)
                if hit_auth_stop:
                    self._pending_queues.pop(account, None)
                snap = self._run_snapshot_locked(account, scheduled=was_scheduled)
                if hit_auth_stop and isinstance(snap, dict):
                    snap['auth_expired_stop'] = True
                acc_q = self._pending_queues.get(account) or []
                buf_wait_now = self._buffer_wait(cfg_done, account=account)
                can_dequeue = (
                    not ctx['stop_requested']
                    and not hit_auth_stop
                    and not self._is_checkin_busy()
                    and not self._cleanup_active_locked()
                    and not self._is_account_busy(account)
                )
                vis_env_ok = visible_browser_available() and not bool(cfg_done.get('web_headless', False))
                vis_base_ok = visible_browser_available()
                while can_dequeue and acc_q:
                    head_trig = bool(acc_q[0][1])
                    head_kw = acc_q[0][3] if (len(acc_q[0]) > 3 and isinstance(acc_q[0][3], dict)) else {}
                    if buf_wait_now > 0 and not head_trig and not head_kw.get('ignore_checkin_buffer'):
                        break
                    q_item = acc_q.pop(0)
                    next_task, next_trig = q_item[0], q_item[1]
                    next_sched = q_item[2] if len(q_item) > 2 else was_scheduled
                    extra_kw = dict(q_item[3]) if (len(q_item) > 3 and isinstance(q_item[3], dict)) else {}
                    expires_at_ts = extra_kw.pop('_expires_at_ts', None)
                    consume_scheme = extra_kw.pop('_consume_once_scheme', None)
                    consume_win = extra_kw.pop('_consume_once_window', None)
                    now_deq_dt = local_now(cfg_done)
                    if expires_at_ts is not None and now_deq_dt.timestamp() >= float(expires_at_ts):
                        rk_exp = extra_kw.get('scheduled_run_key')
                        anc_exp = extra_kw.get('scheduled_anchor')
                        if rk_exp and anc_exp:
                            self._state.setdefault('daily_runs', {})[rk_exp] = {
                                'last_date': str(anc_exp),
                                'status': 'missed_window',
                                'started_at': now_deq_dt.isoformat(timespec='seconds'),
                            }
                            self._save_state()
                        if consume_scheme:
                            finished_consume_markers.append(('scheme', consume_scheme))
                        if consume_win:
                            finished_consume_markers.append(('window', consume_win))
                        log.warning('[群聊发言] [%s] 排队中的预约/时段任务「%s」已超过启动时间窗，已跳过', account, next_task.get('name') or next_task.get('chat'))
                        continue
                    if 'caller_visible_ok' in extra_kw:
                        vis_flag = bool(extra_kw.pop('caller_visible_ok')) and vis_base_ok
                    elif extra_kw.pop('use_caller_visible_ok', False):
                        vis_flag = vis_env_ok
                    else:
                        vis_flag = bool(next_task.get('show_browser', True)) and vis_env_ok
                    try:
                        self.start(
                            next_task,
                            cfg_done,
                            next_loop,
                            visible_ok=vis_flag,
                            triggered_by_checkin=next_trig,
                            scheduled_run=next_sched,
                            keep_queue=True,
                            use_saved_cursor=True,
                            **_filter_start_kwargs(extra_kw),
                        )
                        if consume_scheme:
                            finished_consume_markers.append(('scheme', consume_scheme))
                        if consume_win:
                            finished_consume_markers.append(('window', consume_win))
                        break
                    except Exception as next_err:
                        log.warning('[群聊发言] [%s] 启动排队任务「%s」失败，跳过：%s', account, next_task.get('name') or next_task.get('chat'), next_err)
                if not acc_q:
                    self._pending_queues.pop(account, None)
            _consume_once_markers(self, finished_consume_markers)
            await self._notify_run_event(cfg_done, snap)
        except asyncio.CancelledError:
            with self._lock:
                self._pending_queues.pop(account, None)
                slot = (self._state.get('runs') or {}).get(account) or {}
                if isinstance(slot, dict):
                    slot['recoverable_failure'] = False
                    slot['next_auto_retry_at'] = None
                    slot['auto_retry_count'] = 0
                sent_now = int(slot.get('sent_count') or 0)
                total = int(slot.get('total_count') or 0)
                self._finish_locked('stopped', f'已手动停止（已完成 {sent_now} / {total} 条）', cfg=self._safe_cfg(), account=account)
            return
        except RiskHaltError as err:
            reason = str(err)
            log.error('[群聊发言] [%s] 触发风控/限制熔断已停止：%s', account, reason)
            cfg_halt = self._safe_cfg()
            snap = None
            with self._lock:
                self._pending_queues.pop(account, None)
                cur_slot = (self._state.get('runs') or {}).get(account)
                if isinstance(cur_slot, dict):
                    cur_slot['recoverable_failure'] = False
                    cur_slot['next_auto_retry_at'] = None
                self._append_log({'time': local_now(cfg_halt).isoformat(timespec='seconds'), 'text': reason, 'ok': False, 'risk': True}, account=account)
                self._finish_locked('halted_risk', f'风控/限制熔断已停止：{reason}', reason, cfg=cfg_halt, account=account)
                snap = self._run_snapshot_locked(account, scheduled=was_scheduled)
            await self._notify_run_event(cfg_halt, snap)
        except Exception as err:
            from web_engine import LoginRequiredError
            reason = str(err)
            log.exception('[群聊发言] [%s] 任务异常终止：%s', account, reason)
            cfg_fail = self._safe_cfg()
            now_fail = local_now(cfg_fail)
            snap = None
            is_uncertain_err = bool(getattr(err, 'uncertain', False))
            is_non_retryable_auth = isinstance(err, MessagerAuthError) and not getattr(err, 'retryable', False)
            is_non_recoverable = (
                isinstance(err, (LoginRequiredError, ValueError, IndexError, RiskHaltError))
                or is_non_retryable_auth
                or is_uncertain_err
                or '未登录' in reason
                or '登录态' in reason
                or '同名话题' in reason
                or '不在当前已保存配置中' in reason
                or '已从配置中移除' in reason
            )
            with self._lock:
                self._pending_queues.pop(account, None)
                cur_slot = (self._state.get('runs') or {}).get(account)
                cur_retry_cnt = int((cur_slot or {}).get('auto_retry_count') or 0)
                cur_sent = int((cur_slot or {}).get('sent_count') or 0)
                cur_total = int((cur_slot or {}).get('total_count') or 0)
                cur_hard_ts = (cur_slot or {}).get('hard_stop_ts')
                if cur_hard_ts is None:
                    cur_hard_ts = ctx.get('hard_stop_ts')
                cur_win_end_ts = ctx.get('window_end_ts')
                can_sched_retry = (
                    not is_non_recoverable
                    and cur_sent < cur_total
                    and not (cur_slot or {}).get('stopped_by_cutoff')
                    and cur_retry_cnt < MAX_AUTO_RESUME_RETRIES
                    and bool((cfg_fail.get('schedule') or {}).get('auto_resume_messager', True))
                )
                retry_note = ''
                if can_sched_retry:
                    backoff_s = AUTO_RETRY_BACKOFFS[min(cur_retry_cnt, len(AUTO_RETRY_BACKOFFS) - 1)]
                    retry_ts = now_fail.timestamp() + backoff_s
                    if (cur_hard_ts is not None and retry_ts >= float(cur_hard_ts) - 5) or (cur_win_end_ts is not None and retry_ts >= float(cur_win_end_ts) - 5):
                        can_sched_retry = False
                    else:
                        next_retry_iso = (now_fail + timedelta(seconds=backoff_s)).isoformat(timespec='seconds')
                        if isinstance(cur_slot, dict):
                            cur_slot['recoverable_failure'] = True
                            cur_slot['next_auto_retry_at'] = next_retry_iso
                        else:
                            self._state['recoverable_failure'] = True
                            self._state['next_auto_retry_at'] = next_retry_iso
                        retry_note = f'（将在约 {backoff_s} 秒后自动重试续发，第 {cur_retry_cnt + 1}/{MAX_AUTO_RESUME_RETRIES} 次）'
                if not can_sched_retry:
                    if isinstance(cur_slot, dict):
                        cur_slot['recoverable_failure'] = False
                        cur_slot['next_auto_retry_at'] = None
                    else:
                        self._state['recoverable_failure'] = False
                        self._state['next_auto_retry_at'] = None
                self._append_log({'time': now_fail.isoformat(timespec='seconds'), 'text': reason + retry_note, 'ok': False}, account=account)
                self._finish_locked('failed', f'执行异常已停止：{reason}{retry_note}', reason, cfg=cfg_fail, account=account)
                snap = self._run_snapshot_locked(account, scheduled=was_scheduled)
            await self._notify_run_event(cfg_fail, snap)
