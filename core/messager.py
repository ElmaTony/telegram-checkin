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
import threading
import time
import uuid
from datetime import datetime, time as dt_time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import BASE_DIR as CORE_BASE_DIR
from .config import clean_title, normalize_config, validate_config
from .locks import FileLock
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
MAX_MESSAGES_POOL = 5000
MAX_TASKS = 50
MAX_LOG_ENTRIES = 50
MAX_RECENT_TEXTS = 3000
VALID_SCHEDULE_MODES = {'manual', 'once', 'daily'}
VALID_RESERVATION_MODES = {'manual', 'once', 'daily', 'weekly'}
WEEKDAY_LABELS = {1: '周一', 2: '周二', 3: '周三', 4: '周四', 5: '周五', 6: '周六', 7: '周日'}
MIN_DELETE_AFTER_SECONDS = 5
MAX_DELETE_AFTER_SECONDS = 86400
DEFAULT_DELETE_AFTER_SECONDS = 60
MAX_TRANSIENT_RETRIES = 8

BASE_DIR = CORE_BASE_DIR
TASKS_PATH = BASE_DIR / 'data' / 'messager.json'
STATE_PATH = BASE_DIR / 'data' / 'messager-state.json'

_CHAT_RE = re.compile(r'^-?\d+$|^@[A-Za-z0-9_]{3,}$')
_HHMM_RE = re.compile(r'^(?:[01]\d|2[0-3]):[0-5]\d$')
_OFFICIAL_FLOOD_MSG_RE = re.compile(
    r'PEER_FLOOD|Too[\s_]*Many[\s_]*Requests|FLOOD[_\s]*WAIT|双向联系人|mutual contacts|发送过于频繁|垃圾信息',
    re.IGNORECASE,
)
ACTIVE_STATUSES = {'running', 'waiting', 'waiting_checkin', 'paused', 'stopping'}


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


def _root_dir(base_dir=None):
    return base_dir if base_dir is not None else BASE_DIR


def _safe_int(value, fallback):
    try:
        if isinstance(value, bool):
            return fallback
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _hhmm_to_minutes(hhmm):
    h, m = map(int, hhmm.split(':'))
    return h * 60 + m


def _minutes_to_hhmm(total_minutes):
    val = int(total_minutes) % 1440
    return f'{val // 60:02d}:{val % 60:02d}'


def _window_segments_24h(start_hhmm, end_hhmm):
    s = _hhmm_to_minutes(start_hhmm)
    e = _hhmm_to_minutes(end_hhmm)
    if s < e:
        return [(s, e)]
    if s > e:
        return [(s, 1440), (0, e)]
    return [(0, 1440)]


def windows_overlap(start1, end1, start2, end2):
    """Return True if two daily HH:MM time windows (supporting cross-midnight) overlap."""
    for a1, b1 in _window_segments_24h(start1, end1):
        for a2, b2 in _window_segments_24h(start2, end2):
            if max(a1, a2) < min(b1, b2):
                return True
    return False


def _win_schedule_mode(item, fallback_daily=False):
    if not isinstance(item, dict):
        return 'manual'
    raw_mode = item.get('schedule_mode')
    if isinstance(raw_mode, str) and raw_mode.strip().lower() in VALID_SCHEDULE_MODES:
        return raw_mode.strip().lower()
    if item.get('daily_enabled') or fallback_daily:
        return 'daily'
    if item.get('once_enabled'):
        return 'once'
    return 'manual'


def suggest_scheme_name(raw):
    """Generate a concise human-readable preset scheme name from target, topic, and main window."""
    if not isinstance(raw, dict):
        return '群聊方案'
    base = clean_title(raw.get('title') or '') or str(raw.get('chat') or '').strip().lstrip('#') or '群聊方案'
    parts = [base[:32]]
    topic = clean_title(raw.get('topic') or '')
    if raw.get('is_forum') and topic:
        parts.append(topic[:20])
    win_enabled = raw.get('windows_enabled')
    if win_enabled is None:
        win_enabled = (raw.get('mode') == 'window')
    wins = raw.get('windows')
    if win_enabled and isinstance(wins, list) and wins and isinstance(wins[0], dict):
        st = str(wins[0].get('start_time') or '').strip()
        et = str(wins[0].get('end_time') or '').strip()
        if _HHMM_RE.fullmatch(st) and _HHMM_RE.fullmatch(et):
            parts.append(f'{st}-{et}')
    elif win_enabled:
        st = str(raw.get('start_time') or '').strip()
        et = str(raw.get('end_time') or '').strip()
        if _HHMM_RE.fullmatch(st) and _HHMM_RE.fullmatch(et):
            parts.append(f'{st}-{et}')
    return ' · '.join(parts)[:80]


def iter_scheduled_windows(task, *, include_once=True):
    """Yield enabled scheduled (daily or once) window dicts from either multi-window or legacy tasks."""
    if not isinstance(task, dict):
        return []
    win_enabled = task.get('windows_enabled')
    if win_enabled is None:
        win_enabled = (task.get('mode') == 'window')
    if not win_enabled:
        return []
    allowed = {'daily', 'once'} if include_once else {'daily'}
    raw_windows = task.get('windows')
    if isinstance(raw_windows, list) and raw_windows:
        out = []
        for idx, item in enumerate(raw_windows, 1):
            if not isinstance(item, dict):
                continue
            smode = _win_schedule_mode(item)
            if smode not in allowed:
                continue
            out.append({
                'id': str(item.get('id') or f'win-{idx}').strip() or f'win-{idx}',
                'start_time': str(item.get('start_time') or '').strip(),
                'end_time': str(item.get('end_time') or '').strip(),
                'count': item.get('count'),
                'min_count': max(0, _safe_int(item.get('min_count'), 0)),
                'schedule_mode': smode,
                'daily_enabled': smode == 'daily',
                'once_enabled': smode == 'once',
                'once_anchor_date': str(item.get('once_anchor_date') or '').strip(),
            })
        return out
    smode = 'daily' if task.get('daily_enabled') else ('once' if (include_once and task.get('once_enabled')) else 'manual')
    if smode in allowed:
        return [{
            'id': 'win-1',
            'start_time': str(task.get('start_time') or '').strip(),
            'end_time': str(task.get('end_time') or '').strip(),
            'count': task.get('total_count'),
            'min_count': max(0, _safe_int(task.get('min_count'), 0)),
            'schedule_mode': smode,
            'daily_enabled': smode == 'daily',
            'once_enabled': smode == 'once',
            'once_anchor_date': str(task.get('once_anchor_date') or '').strip(),
        }]
    return []


def iter_daily_windows(task):
    """Yield enabled daily time window dicts from either multi-window or legacy single-window tasks."""
    return iter_scheduled_windows(task, include_once=False)


def resolve_next_window_anchor(win, now_dt):
    """Resolve active or next (anchor_date_str, start_dt, end_dt, is_active_now) for a scheduled window."""
    st = str((win or {}).get('start_time') or '').strip()
    et = str((win or {}).get('end_time') or '').strip()
    if not (_HHMM_RE.fullmatch(st) and _HHMM_RE.fullmatch(et)):
        raise ValueError('无效时间段格式')
    sh, sm = map(int, st.split(':'))
    eh, em = map(int, et.split(':'))
    start_t = dt_time(sh, sm)
    end_t = dt_time(eh, em)
    if start_t == end_t:
        raise ValueError('时间段的开始时间与结束时间不能相同')
    smode = _win_schedule_mode(win)
    once_anchor = str((win or {}).get('once_anchor_date') or '').strip()
    if smode == 'once' and once_anchor:
        try:
            anchor_d = datetime.strptime(once_anchor, '%Y-%m-%d').date()
            start_dt = datetime.combine(anchor_d, start_t, tzinfo=now_dt.tzinfo)
            end_d = anchor_d if start_t < end_t else (anchor_d + timedelta(days=1))
            end_dt = datetime.combine(end_d, end_t, tzinfo=now_dt.tzinfo)
            return once_anchor, start_dt, end_dt, bool(start_dt <= now_dt < end_dt)
        except ValueError:
            pass
    cur_anchor, cur_start, cur_end = active_window_for_now(st, et, now_dt)
    if cur_anchor:
        return cur_anchor, cur_start, cur_end, True
    today_start = now_dt.replace(hour=sh, minute=sm, second=0, microsecond=0)
    if today_start > now_dt:
        anchor_d = now_dt.date()
        start_dt = today_start
    else:
        anchor_d = now_dt.date() + timedelta(days=1)
        start_dt = datetime.combine(anchor_d, start_t, tzinfo=now_dt.tzinfo)
    end_d = anchor_d if start_t < end_t else (anchor_d + timedelta(days=1))
    end_dt = datetime.combine(end_d, end_t, tzinfo=now_dt.tzinfo)
    return anchor_d.isoformat(), start_dt, end_dt, False


def format_weekdays_label(weekdays):
    """Format ISO weekday integers (1=Mon..7=Sun) into a concise Chinese label."""
    days = sorted({int(d) for d in (weekdays or []) if not isinstance(d, bool) and isinstance(d, (int, float)) and 1 <= int(d) <= 7})
    if not days:
        return ''
    if days == [1, 2, 3, 4, 5, 6, 7]:
        return '每天'
    if days == [1, 2, 3, 4, 5]:
        return '工作日（周一至周五）'
    if days == [6, 7]:
        return '周末（周六、周日）'
    return '每周' + '、'.join(WEEKDAY_LABELS[d].replace('周', '') for d in days)


def _parse_weekdays(raw_days):
    if raw_days is None:
        return []
    if not isinstance(raw_days, list):
        raise ValueError('weekdays 必须是 1–7（周一至周日）的整数数组')
    days = set()
    for val in raw_days:
        if isinstance(val, bool):
            raise ValueError('weekdays 元素必须是 1–7 整数')
        try:
            num = int(val)
        except (TypeError, ValueError) as err:
            raise ValueError('weekdays 元素必须是 1–7 整数') from err
        if not 1 <= num <= 7:
            raise ValueError('weekdays 中的星期值必须在 1（周一）到 7（周日）之间')
        days.add(num)
    return sorted(days)


def _reservation_trigger_offset_seconds(task_id, anchor_date, start_hhmm, end_hhmm, window_sec):
    """Return deterministic pseudo-random start offset in seconds within [start, end)."""
    span = max(0, int(window_sec) - 30)
    if span <= 0:
        return 0
    digest = hashlib.sha256(f'{task_id}:{anchor_date}:{start_hhmm}:{end_hhmm}'.encode('utf-8')).digest()
    val = int.from_bytes(digest[:8], 'big')
    return val % (span + 1)


def normalize_scheme_reservation(raw_res, *, sch_info=None, allow_manual_checkin_gap=False):
    """Validate and normalize whole-scheme start-window reservation config."""
    if not isinstance(raw_res, dict):
        return {
            'enabled': False,
            'schedule_mode': 'manual',
            'start_time': '20:00',
            'end_time': '20:30',
            'weekdays': [],
            'random_start': False,
        }
    raw_mode = raw_res.get('schedule_mode')
    if raw_mode is not None:
        if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in VALID_RESERVATION_MODES:
            raise ValueError('整套方案预约模式无效（支持 manual / once / daily / weekly）')
        smode = raw_mode.strip().lower()
    elif raw_res.get('enabled') is True:
        smode = 'weekly' if raw_res.get('weekdays') else 'once'
    else:
        smode = 'manual'
    enabled = smode in {'once', 'daily', 'weekly'} and (raw_res.get('enabled', True) is not False)
    if not enabled:
        smode = 'manual'

    raw_s = str(raw_res.get('start_time') or '20:00').strip()
    raw_e = str(raw_res.get('end_time') or '20:30').strip()
    if enabled:
        st = _parse_hhmm(raw_s, '预约开始时间')
        et = _parse_hhmm(raw_e, '预约结束时间')
        if st == et:
            raise ValueError('预约开始时间与结束时间不能相同')
    else:
        st = raw_s if _HHMM_RE.fullmatch(raw_s) else '20:00'
        et = raw_e if _HHMM_RE.fullmatch(raw_e) else '20:30'
        if st == et:
            et = _minutes_to_hhmm(_hhmm_to_minutes(st) + 30)

    weekdays = _parse_weekdays(raw_res.get('weekdays'))
    if enabled and smode == 'weekly' and not weekdays:
        raise ValueError('每周预约请至少选择一天（周一至周日）')
    if not enabled or smode != 'weekly':
        weekdays = weekdays if smode == 'weekly' else []

    random_start = bool(raw_res.get('random_start', False))
    once_anchor = str(raw_res.get('once_anchor_date') or '').strip()
    if once_anchor and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', once_anchor):
        once_anchor = ''

    if enabled and sch_info and sch_info.get('enabled') and not allow_manual_checkin_gap:
        gap = window_checkin_gap_minutes(st, et, sch_info['time'])
        if gap < CHECKIN_BUFFER_MINUTES:
            raise ValueError(
                f"当前已启用每日定时签到（{sch_info['time']}），方案预约启动时间窗"
                f"（{st}–{et}）须与签到时间至少间隔 {CHECKIN_BUFFER_MINUTES} 分钟"
                f"（当前相差 {gap} 分钟，请避开 {sch_info['avoid_start']}–{sch_info['avoid_end']}）"
            )

    out = {
        'enabled': enabled,
        'schedule_mode': smode,
        'start_time': st,
        'end_time': et,
        'weekdays': weekdays,
        'random_start': random_start,
    }
    if enabled and smode == 'once' and once_anchor:
        out['once_anchor_date'] = once_anchor
    return out


def resolve_next_scheme_reservation(task_id, res, now_dt, claimed_date=''):
    """Resolve active or next (anchor_date, win_start_dt, win_end_dt, trigger_dt, active_now, trigger_due, expired)."""
    if not isinstance(res, dict) or not res.get('enabled'):
        raise ValueError('方案未开启预约')
    st = str(res.get('start_time') or '').strip()
    et = str(res.get('end_time') or '').strip()
    if not (_HHMM_RE.fullmatch(st) and _HHMM_RE.fullmatch(et)):
        raise ValueError('无效预约时间段格式')
    sh, sm = map(int, st.split(':'))
    eh, em = map(int, et.split(':'))
    start_t = dt_time(sh, sm)
    end_t = dt_time(eh, em)
    if start_t == end_t:
        raise ValueError('预约开始时间与结束时间不能相同')
    smode = str(res.get('schedule_mode') or 'once').strip().lower()
    random_start = bool(res.get('random_start', False))
    total_win_sec, _, _ = compute_window_bounds(st, et, None)

    def _build_for_anchor(anchor_d):
        anchor_s = anchor_d.isoformat()
        start_dt = datetime.combine(anchor_d, start_t, tzinfo=now_dt.tzinfo)
        end_d = anchor_d if start_t < end_t else (anchor_d + timedelta(days=1))
        end_dt = datetime.combine(end_d, end_t, tzinfo=now_dt.tzinfo)
        offset_sec = _reservation_trigger_offset_seconds(task_id, anchor_s, st, et, total_win_sec) if random_start else 0
        trigger_dt = min(end_dt - timedelta(seconds=1), start_dt + timedelta(seconds=offset_sec))
        if trigger_dt < start_dt:
            trigger_dt = start_dt
        active_now = bool(start_dt <= now_dt < end_dt)
        trigger_due = bool(trigger_dt <= now_dt < end_dt)
        return anchor_s, start_dt, end_dt, trigger_dt, active_now, trigger_due

    if smode == 'once':
        once_anchor = str(res.get('once_anchor_date') or '').strip()
        if once_anchor:
            try:
                anchor_d = datetime.strptime(once_anchor, '%Y-%m-%d').date()
                a_s, s_dt, e_dt, t_dt, act, due = _build_for_anchor(anchor_d)
                return a_s, s_dt, e_dt, t_dt, act, due, bool(now_dt >= e_dt)
            except ValueError:
                pass
        for offset in (-1, 0, 1):
            anchor_d = now_dt.date() + timedelta(days=offset)
            a_s, s_dt, e_dt, t_dt, act, due = _build_for_anchor(anchor_d)
            if act:
                return a_s, s_dt, e_dt, t_dt, True, due, False
        for offset in (0, 1):
            anchor_d = now_dt.date() + timedelta(days=offset)
            a_s, s_dt, e_dt, t_dt, act, due = _build_for_anchor(anchor_d)
            if s_dt > now_dt:
                return a_s, s_dt, e_dt, t_dt, False, False, False

    allowed_days = set(range(1, 8)) if smode == 'daily' else set(int(d) for d in (res.get('weekdays') or []) if 1 <= int(d) <= 7)
    if not allowed_days:
        raise ValueError('每周预约缺少星期配置')

    claimed = str(claimed_date or '').strip()
    for offset in range(-1, 9):
        anchor_d = now_dt.date() + timedelta(days=offset)
        if anchor_d.isoweekday() not in allowed_days:
            continue
        a_s, s_dt, e_dt, t_dt, act, due = _build_for_anchor(anchor_d)
        if now_dt >= e_dt:
            continue
        if claimed and claimed >= a_s:
            continue
        return a_s, s_dt, e_dt, t_dt, act, due, False
    raise ValueError('未找到近期匹配的预约日期')


def estimate_segment_seconds(count, task):
    """Estimate execution duration in seconds for sending `count` messages with batch pacing & browser overhead."""
    cnt = max(0, _safe_int(count, 0))
    if cnt <= 0:
        return 0.0
    lo = max(float(MIN_INTERVAL_SECONDS), float(_safe_int((task or {}).get('interval_min_seconds'), DEFAULT_INTERVAL_MIN)))
    hi = max(lo, float(_safe_int((task or {}).get('interval_max_seconds'), DEFAULT_INTERVAL_MAX)))
    batch = max(1, min(MAX_BATCH_SIZE, _safe_int((task or {}).get('batch_size'), DEFAULT_BATCH_SIZE)))
    r_lo = max(float(REST_MIN_FLOOR), float(_safe_int((task or {}).get('rest_min_seconds'), DEFAULT_REST_MIN)))
    r_hi = max(r_lo, float(_safe_int((task or {}).get('rest_max_seconds'), DEFAULT_REST_MAX)))
    avg_msg = (lo + min(max(1.5, lo * 0.2), 5.0) / 2.0) if hi == lo else (lo + hi) / 2.0
    avg_rest = (r_lo + r_hi) / 2.0
    batches = math.ceil(cnt / batch)
    intra_gaps = max(0, cnt - batches)
    inter_breaks = max(0, batches - 1)
    # Include practical browser launch/navigation overhead (~6s/batch) + send settle (~2.5s/msg)
    overhead = batches * 6.0 + cnt * 2.5
    return round(intra_gaps * avg_msg + inter_breaks * avg_rest + overhead, 1)


def estimate_scheme_completion(task, start_dt=None, *, cfg=None, next_reservation=None, roll_ended_windows=False):
    """Estimate total duration, send completion time, and final completion time (including auto-delete) for a task."""
    if not isinstance(task, dict):
        return None
    ref_now = local_now(cfg)
    base_start = start_dt
    if base_start is None and isinstance(next_reservation, dict):
        ts_str = next_reservation.get('trigger_at') or next_reservation.get('start_at')
        if ts_str:
            try:
                base_start = datetime.fromisoformat(str(ts_str))
            except ValueError:
                base_start = None
    if base_start is None:
        base_start = ref_now

    total = max(1, _safe_int(task.get('total_count'), 1))
    win_enabled = bool(task.get('windows_enabled', task.get('mode') == 'window'))
    wins = list(task.get('windows') or []) if win_enabled else []
    del_enabled = bool(task.get('delete_after_enabled'))
    del_sec = max(MIN_DELETE_AFTER_SECONDS, _safe_int(task.get('delete_after_seconds'), DEFAULT_DELETE_AFTER_SECONDS)) if del_enabled else 0

    if not wins:
        send_sec = estimate_segment_seconds(total, task)
        send_finish = base_start + timedelta(seconds=send_sec)
        finish_dt = send_finish + timedelta(seconds=del_sec)
        total_sec = (finish_dt - base_start).total_seconds()
        return {
            'start_at': base_start.isoformat(timespec='seconds'),
            'send_finish_at': send_finish.isoformat(timespec='seconds'),
            'finish_at': finish_dt.isoformat(timespec='seconds'),
            'send_seconds': int(round(send_sec)),
            'total_seconds': int(round(total_sec)),
            'includes_delete': del_enabled,
        }

    win_sum = sum(max(0, _safe_int(w.get('count'), 0)) for w in wins if isinstance(w, dict))
    imm_count = max(0, total - win_sum)
    cursor = base_start
    if imm_count > 0:
        cursor = cursor + timedelta(seconds=estimate_segment_seconds(imm_count, task))

    win_timeline = []
    for w in wins:
        if not isinstance(w, dict):
            continue
        st = str(w.get('start_time') or '').strip()
        et = str(w.get('end_time') or '').strip()
        cnt = max(0, _safe_int(w.get('count'), 0))
        if cnt <= 0 or not (_HHMM_RE.fullmatch(st) and _HHMM_RE.fullmatch(et)) or st == et:
            continue
        sh, sm = map(int, st.split(':'))
        eh, em = map(int, et.split(':'))
        start_t = dt_time(sh, sm)
        end_t = dt_time(eh, em)
        anchor_d = base_start.date()
        w_start = datetime.combine(anchor_d, start_t, tzinfo=base_start.tzinfo)
        end_d = anchor_d if start_t < end_t else (anchor_d + timedelta(days=1))
        w_end = datetime.combine(end_d, end_t, tzinfo=base_start.tzinfo)
        if start_t >= end_t and base_start.time() < end_t:
            w_start = datetime.combine(anchor_d - timedelta(days=1), start_t, tzinfo=base_start.tzinfo)
            w_end = datetime.combine(anchor_d, end_t, tzinfo=base_start.tzinfo)
        elif w_end <= base_start:
            if roll_ended_windows or start_dt is not None:
                w_start += timedelta(days=1)
                w_end += timedelta(days=1)
        win_timeline.append((w_start, w_end, cnt))

    win_timeline.sort(key=lambda item: item[0])
    for w_start, w_end, cnt in win_timeline:
        seg_begin = max(cursor, w_start)
        seg_sec = estimate_segment_seconds(cnt, task)
        seg_end = seg_begin + timedelta(seconds=seg_sec)
        if w_end > seg_begin and seg_end > w_end:
            seg_end = w_end
        cursor = max(cursor, seg_end)

    send_finish = cursor
    finish_dt = send_finish + timedelta(seconds=del_sec)
    total_sec = max(0.0, (finish_dt - base_start).total_seconds())
    send_sec = max(0.0, (send_finish - base_start).total_seconds())
    return {
        'start_at': base_start.isoformat(timespec='seconds'),
        'send_finish_at': send_finish.isoformat(timespec='seconds'),
        'finish_at': finish_dt.isoformat(timespec='seconds'),
        'send_seconds': int(round(send_sec)),
        'total_seconds': int(round(total_sec)),
        'includes_delete': del_enabled,
    }


def compute_upcoming_reservations(tasks, runtime_state=None, now_dt=None, cfg=None):
    """Build sorted list of active or upcoming whole-scheme reservations and independent scheduled sub-windows."""
    cur_dt = now_dt or local_now(cfg)
    daily_runs = (runtime_state or {}).get('daily_runs') if isinstance(runtime_state, dict) else {}
    daily_runs = daily_runs if isinstance(daily_runs, dict) else {}
    out = []
    for raw_t in tasks or []:
        if not isinstance(raw_t, dict):
            continue
        tid = str(raw_t.get('id') or '')
        tname = clean_title(raw_t.get('name') or '') or clean_title(raw_t.get('title') or '') or str(raw_t.get('chat') or '')
        target_name = clean_title(raw_t.get('title') or '') or str(raw_t.get('chat') or '')

        # 1) Whole-scheme reservation (independent of specific sub-windows)
        res_cfg = raw_t.get('reservation')
        if isinstance(res_cfg, dict) and res_cfg.get('enabled'):
            scheme_run_key = f'{tid}::__scheme__'
            claimed = daily_runs.get(scheme_run_key) or {}
            claimed_date = str(claimed.get('last_date') or '') if isinstance(claimed, dict) else ''
            try:
                anchor_date, start_dt, end_dt, trigger_dt, is_active_now, _, expired = resolve_next_scheme_reservation(
                    tid, res_cfg, cur_dt, claimed_date=claimed_date,
                )
            except ValueError:
                anchor_date = None
            if anchor_date is not None:
                smode = str(res_cfg.get('schedule_mode') or 'once').strip().lower()
                weekdays = list(res_cfg.get('weekdays') or [])
                ref_start = cur_dt if (is_active_now and cur_dt >= trigger_dt) else trigger_dt
                eta = estimate_scheme_completion(
                    raw_t,
                    start_dt=ref_start,
                    cfg=cfg,
                    roll_ended_windows=True,
                )
                sec_until_start = 0 if is_active_now else max(0, int(round((start_dt - cur_dt).total_seconds())))
                sec_until_trigger = max(0, int(round((trigger_dt - cur_dt).total_seconds()))) if trigger_dt > cur_dt else 0
                sec_until_end = max(0, int(round((end_dt - cur_dt).total_seconds())))
                out.append({
                    'kind': 'scheme',
                    'task_id': tid,
                    'task_name': tname,
                    'account': str(raw_t.get('account') or ''),
                    'chat': str(raw_t.get('chat') or ''),
                    'target_name': target_name,
                    'window_id': '__scheme__',
                    'schedule_mode': smode,
                    'weekdays': weekdays,
                    'weekday_label': format_weekdays_label(weekdays) if smode == 'weekly' else '',
                    'random_start': bool(res_cfg.get('random_start', False)),
                    'start_time': str(res_cfg.get('start_time') or ''),
                    'end_time': str(res_cfg.get('end_time') or ''),
                    'count': _safe_int(raw_t.get('total_count'), 1),
                    'anchor_date': anchor_date,
                    'start_at': start_dt.isoformat(timespec='seconds'),
                    'trigger_at': trigger_dt.isoformat(timespec='seconds'),
                    'end_at': end_dt.isoformat(timespec='seconds'),
                    'seconds_until_start': sec_until_start,
                    'seconds_until_trigger': sec_until_trigger,
                    'seconds_until_end': sec_until_end,
                    'active_now': bool(is_active_now),
                    'expired': bool(expired),
                    'estimated_send_finish_at': (eta or {}).get('send_finish_at', ''),
                    'estimated_finish_at': (eta or {}).get('finish_at', ''),
                    'estimated_total_seconds': int((eta or {}).get('total_seconds') or 0),
                })

        # 2) Independent scheduled specific sub-windows
        sched_wins = iter_scheduled_windows(raw_t, include_once=True)
        for win in sched_wins:
            try:
                anchor_date, start_dt, end_dt, is_active_now = resolve_next_window_anchor(win, cur_dt)
            except ValueError:
                continue
            smode = win.get('schedule_mode') or ('daily' if win.get('daily_enabled') else 'once')
            run_key = f"{tid}::{win['id']}"
            claimed = daily_runs.get(run_key) or (daily_runs.get(tid) if len(sched_wins) == 1 else None) or {}
            expired = bool(smode == 'once' and cur_dt >= end_dt)
            if smode == 'daily' and isinstance(claimed, dict) and str(claimed.get('last_date') or '') >= anchor_date:
                next_d = datetime.strptime(anchor_date, '%Y-%m-%d').date() + timedelta(days=1)
                sh, sm = map(int, win['start_time'].split(':'))
                eh, em = map(int, win['end_time'].split(':'))
                start_dt = datetime.combine(next_d, dt_time(sh, sm), tzinfo=cur_dt.tzinfo)
                end_d = next_d if (sh, sm) < (eh, em) else (next_d + timedelta(days=1))
                end_dt = datetime.combine(end_d, dt_time(eh, em), tzinfo=cur_dt.tzinfo)
                anchor_date = next_d.isoformat()
                is_active_now = False
            win_cnt = _safe_int(win.get('count'), _safe_int(raw_t.get('total_count'), 1))
            win_sec = estimate_segment_seconds(win_cnt, raw_t)
            del_sec = _safe_int(raw_t.get('delete_after_seconds'), DEFAULT_DELETE_AFTER_SECONDS) if raw_t.get('delete_after_enabled') else 0
            ref_win_start = cur_dt if is_active_now else start_dt
            send_fin = min(end_dt, ref_win_start + timedelta(seconds=win_sec))
            fin_dt = send_fin + timedelta(seconds=del_sec)
            sec_until_start = 0 if is_active_now else max(0, int(round((start_dt - cur_dt).total_seconds())))
            sec_until_end = max(0, int(round((end_dt - cur_dt).total_seconds())))
            out.append({
                'kind': 'window',
                'task_id': tid,
                'task_name': tname,
                'account': str(raw_t.get('account') or ''),
                'chat': str(raw_t.get('chat') or ''),
                'target_name': target_name,
                'window_id': win['id'],
                'schedule_mode': smode,
                'weekdays': [],
                'weekday_label': '',
                'random_start': False,
                'start_time': win['start_time'],
                'end_time': win['end_time'],
                'count': win_cnt,
                'min_count': max(0, _safe_int(win.get('min_count'), 0)),
                'anchor_date': anchor_date,
                'start_at': start_dt.isoformat(timespec='seconds'),
                'trigger_at': start_dt.isoformat(timespec='seconds'),
                'end_at': end_dt.isoformat(timespec='seconds'),
                'seconds_until_start': sec_until_start,
                'seconds_until_trigger': sec_until_start,
                'seconds_until_end': sec_until_end,
                'active_now': bool(is_active_now),
                'expired': expired,
                'estimated_send_finish_at': send_fin.isoformat(timespec='seconds'),
                'estimated_finish_at': fin_dt.isoformat(timespec='seconds'),
                'estimated_total_seconds': int(round((fin_dt - ref_win_start).total_seconds())),
            })
    out.sort(key=lambda item: (0 if item['active_now'] else 1, item['seconds_until_start'], item['task_name']))
    return out


def forbidden_checkin_band(checkin_hhmm, buffer_minutes=CHECKIN_BUFFER_MINUTES):
    """Return inclusive/exclusion boundary (start_hhmm, end_hhmm) around scheduled check-in time."""
    center = _hhmm_to_minutes(checkin_hhmm)
    return _minutes_to_hhmm(center - buffer_minutes), _minutes_to_hhmm(center + buffer_minutes)


def window_checkin_gap_minutes(start_hhmm, end_hhmm, checkin_hhmm):
    """Return minimum 24h circular distance in minutes from checkin_hhmm to [start_hhmm, end_hhmm]."""
    s = _hhmm_to_minutes(start_hhmm)
    e = _hhmm_to_minutes(end_hhmm)
    c = _hhmm_to_minutes(checkin_hhmm)
    if s == e:
        if c == s:
            return 0
        diff = abs(c - s) % 1440
        return min(diff, 1440 - diff)
    inside = (s <= c <= e) if s < e else (c >= s or c <= e)
    if inside:
        return 0

    def _dist(a, b):
        diff = abs(a - b) % 1440
        return min(diff, 1440 - diff)

    return min(_dist(c, s), _dist(c, e))


def checkin_schedule_info(cfg):
    """Return normalized daily check-in schedule info relevant to messager separation guardrails."""
    sch = cfg.get('schedule') if isinstance(cfg, dict) else None
    t = str((sch or {}).get('time') or '09:00').strip()
    tz = str((sch or {}).get('timezone') or 'Asia/Hong_Kong').strip()
    enabled = bool(isinstance(sch, dict) and sch.get('enabled') is True and _HHMM_RE.fullmatch(t))
    if not enabled:
        return {
            'enabled': False,
            'time': t if _HHMM_RE.fullmatch(t) else '09:00',
            'timezone': tz,
            'buffer_minutes': CHECKIN_BUFFER_MINUTES,
            'avoid_start': '',
            'avoid_end': '',
        }
    avoid_start, avoid_end = forbidden_checkin_band(t, CHECKIN_BUFFER_MINUTES)
    return {
        'enabled': True,
        'time': t,
        'timezone': tz,
        'buffer_minutes': CHECKIN_BUFFER_MINUTES,
        'avoid_start': avoid_start,
        'avoid_end': avoid_end,
    }


def _read_schedule_runtime(base_dir=None):
    try:
        if base_dir is not None:
            path = base_dir / 'data' / 'schedule-state.json'
            if not path.exists():
                return {}
            data = json.loads(path.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
        from . import scheduler
        return scheduler.read_runtime()
    except Exception:
        return {}


def checkin_buffer_wait_seconds(cfg, now_dt=None, *, triggered_by_checkin=False, base_dir=None):
    """Return seconds remaining in the +-CHECKIN_BUFFER_MINUTES protection window around daily check-in, or 0.0."""
    if triggered_by_checkin:
        return 0.0
    info = checkin_schedule_info(cfg)
    if not info['enabled']:
        return 0.0
    try:
        tz = ZoneInfo(info['timezone'])
    except ZoneInfoNotFoundError:
        return 0.0
    cur = (now_dt or local_now(cfg)).astimezone(tz)
    ch, cm = map(int, info['time'].split(':'))
    buf = float(CHECKIN_BUFFER_MINUTES * 60)
    for offset in (-1, 0, 1):
        target = datetime.combine(cur.date() + timedelta(days=offset), dt_time(ch, cm), tzinfo=tz)
        delta = (cur - target).total_seconds()
        if -buf <= delta < buf:
            if delta >= 0:
                rt = _read_schedule_runtime(base_dir=base_dir)
                if isinstance(rt, dict) and rt.get('last_date') == target.date().isoformat():
                    sch = (cfg.get('schedule') or {}) if isinstance(cfg, dict) else {}
                    catch_up = bool(sch.get('catch_up', False))
                    st = rt.get('status')
                    if st == 'completed' or (st in {'failed', 'missed', 'cancelled', 'aborted'} and not catch_up):
                        continue
            return max(0.0, buf - delta)
    return 0.0


def parse_messages(raw):
    """Parse multiline string or list into cleaned non-empty message candidates."""
    if isinstance(raw, str):
        items = raw.splitlines()
    elif isinstance(raw, list):
        if any(not isinstance(item, str) for item in raw):
            raise ValueError('发言内容条目必须是字符串')
        items = raw
    else:
        raise ValueError('发言内容必须是字符串数组或按行分隔的文本')
    cleaned = [item.strip() for item in items if item.strip()]
    if not cleaned:
        raise ValueError('请至少填写 1 条非空发言内容')
    if len(cleaned) > MAX_MESSAGES_POOL:
        raise ValueError(f'发言内容候选池最多允许 {MAX_MESSAGES_POOL} 条')
    for idx, text in enumerate(cleaned, 1):
        if len(text) > MAX_MESSAGE_LENGTH:
            raise ValueError(f'第 {idx} 条发言内容超过 {MAX_MESSAGE_LENGTH} 字限制')
    return cleaned


def _parse_int(value, label, lo, hi, default=None):
    if value is None or value == '':
        if default is not None:
            return default
        raise ValueError(f'请填写{label}')
    if isinstance(value, bool):
        raise ValueError(f'{label}必须是整数')
    try:
        parsed = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f'{label}必须是整数') from error
    if not lo <= parsed <= hi:
        raise ValueError(f'{label}必须在 {lo} 到 {hi} 之间')
    return parsed


def _parse_hhmm(value, label):
    if not isinstance(value, str) or not _HHMM_RE.fullmatch(value.strip()):
        raise ValueError(f'{label}必须为 HH:MM 格式（00:00–23:59）')
    return value.strip()


def compute_window_bounds(start_hhmm, end_hhmm, now_dt=None, *, roll_if_ended=False):
    """Return static window seconds and optional timezone-aware active [start, end] datetimes."""
    sh, sm = map(int, start_hhmm.split(':'))
    eh, em = map(int, end_hhmm.split(':'))
    start_t = dt_time(sh, sm)
    end_t = dt_time(eh, em)
    if start_t == end_t:
        raise ValueError('时间段的开始时间与结束时间不能相同')
    start_sec = sh * 3600 + sm * 60
    end_sec = eh * 3600 + em * 60
    same_day = start_t < end_t
    total_window_sec = (end_sec - start_sec) if same_day else (86400 - (start_sec - end_sec))
    if now_dt is None:
        return total_window_sec, None, None
    today_start = now_dt.replace(hour=sh, minute=sm, second=0, microsecond=0)
    today_end = now_dt.replace(hour=eh, minute=em, second=0, microsecond=0)
    if same_day:
        if now_dt >= today_end:
            if roll_if_ended:
                return total_window_sec, today_start + timedelta(days=1), today_end + timedelta(days=1)
            raise ValueError(f'今日设定时间段（{start_hhmm}–{end_hhmm}）已结束，请调整结束时间')
        return total_window_sec, max(now_dt, today_start), today_end
    tomorrow_end = today_end + timedelta(days=1)
    if now_dt.time() < end_t:
        return total_window_sec, now_dt, today_end
    if now_dt.time() >= start_t:
        return total_window_sec, now_dt, tomorrow_end
    return total_window_sec, today_start, tomorrow_end


def active_window_for_now(start_hhmm, end_hhmm, now_dt):
    """If now_dt sits inside [start, end), return (anchor_date_str, win_start_dt, win_end_dt); else (None, None, None)."""
    sh, sm = map(int, start_hhmm.split(':'))
    eh, em = map(int, end_hhmm.split(':'))
    start_t = dt_time(sh, sm)
    end_t = dt_time(eh, em)
    if start_t == end_t:
        raise ValueError('时间段的开始时间与结束时间不能相同')
    today_start = now_dt.replace(hour=sh, minute=sm, second=0, microsecond=0)
    today_end = now_dt.replace(hour=eh, minute=em, second=0, microsecond=0)
    if start_t < end_t:
        if today_start <= now_dt < today_end:
            return now_dt.strftime('%Y-%m-%d'), today_start, today_end
        return None, None, None
    if now_dt.time() >= start_t:
        return now_dt.strftime('%Y-%m-%d'), today_start, today_end + timedelta(days=1)
    if now_dt.time() < end_t:
        yest_start = today_start - timedelta(days=1)
        return yest_start.strftime('%Y-%m-%d'), yest_start, today_end
    return None, None, None


def validate_messager_task(raw, cfg=None, *, now_dt=None, for_start=False, require_id=False, ignore_checkin_buffer=False, allow_manual_checkin_gap=False, ignore_windows=False, roll_ended_windows=False, base_dir=None):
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
    reservation = normalize_scheme_reservation(
        raw.get('reservation'),
        sch_info=sch_info,
        allow_manual_checkin_gap=allow_manual_checkin_gap or eff_ignore_windows or ignore_checkin_buffer,
    )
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
        'daily_enabled': has_daily,
        'once_enabled': has_once,
        'reservation': reservation,
        'has_reservation': bool(reservation['enabled'] or has_daily or has_once),
        'show_browser': show_browser,
        'join_checkin': bool(join_checkin),
        'delete_after_enabled': bool(delete_after_enabled),
        'delete_after_seconds': delete_after_seconds,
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
            max_safe = int(total_window_sec // eff_min_gap) + 1
            if w_min > 1 and (w_min - 1) * eff_min_gap > total_window_sec:
                raise ValueError(
                    f"时间段 {w['start_time']}–{w['end_time']} 在句间 ≥{lo} 秒间隔下最多可发送 {max_safe} 条，"
                    f"无法满足「不少于 {w_min} 条」条件"
                )
            if w['count'] > 1 and (w['count'] - 1) * eff_min_gap > total_window_sec:
                raise ValueError(
                    f"时间段 {w['start_time']}–{w['end_time']} 在句间 ≥{lo} 秒间隔下最多可发送 {max_safe} 条"
                    f"（当前设定 {w['count']} 条），请调短句间间隔或减少该时段条数"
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
        effective_sec = (active_end - active_start).total_seconds()
        if effective_sec < 5:
            msg = f"当前时间段（{win_label}）剩余时间不足以开始发送"
            if w_min > 0:
                raise ValueError(f"时间段（{win_label}）剩余时间不足，无法满足「不少于 {w_min} 条」数量条件")
            if len(windows) == 1 and immediate_count == 0:
                raise ValueError(msg)
            ended_errors.append(msg)
            continue
        seg_count = w['count']
        if seg_count > 1 and (seg_count - 1) * eff_min_gap > effective_sec:
            max_rem = max(1, int(effective_sec // eff_min_gap) + 1)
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


class MessageDeck:
    """Select messages sequentially or from a non-adjacent-duplicate, cross-run-deduped shuffle bag."""

    def __init__(self, messages, order='random', rng=None, start_index=0, avoid_recent=None):
        raw_msgs = list(messages)
        if order != 'sequential':
            deduped = list(dict.fromkeys(raw_msgs))
            self.messages = deduped if deduped else raw_msgs
        else:
            self.messages = raw_msgs
        self.order = order
        self.rng = rng or random
        self._index = max(0, _safe_int(start_index, 0))
        self._avoid_recent = [str(x).strip() for x in (avoid_recent or ()) if str(x).strip()]
        self._used_initial_avoid = False
        self._bag = []
        self._rewind_stack = []
        self._last_text = self._avoid_recent[-1] if self._avoid_recent else None

    @property
    def cursor(self):
        return self._index

    def rewind(self, text):
        if text:
            self._rewind_stack.append(text)

    def next(self):
        if self._rewind_stack:
            text = self._rewind_stack.pop()
            self._last_text = text
            return text
        if self.order == 'sequential':
            text = self.messages[self._index % len(self.messages)]
            self._index += 1
            self._last_text = text
            return text
        if not self._bag:
            if not self._used_initial_avoid and self._avoid_recent:
                self._used_initial_avoid = True
                recent_set = set(self._avoid_recent)
                fresh = [m for m in self.messages if m not in recent_set]
                stale = [m for m in self.messages if m in recent_set]
                self.rng.shuffle(fresh)
                self.rng.shuffle(stale)
                self._bag = fresh + stale
            else:
                self._bag = list(self.messages)
                self.rng.shuffle(self._bag)
            if len(set(self.messages)) >= 2 and self._last_text is not None and self._bag and self._bag[0] == self._last_text:
                swap_idx = next((i for i in range(1, len(self._bag)) if self._bag[i] != self._last_text), None)
                if swap_idx is not None:
                    self._bag[0], self._bag[swap_idx] = self._bag[swap_idx], self._bag[0]
        text = self._bag.pop(0)
        self._last_text = text
        return text


def _intra_delay(lo, hi, rng):
    if hi <= lo:
        jitter = min(max(1.5, lo * 0.2), 5.0)
        return round(max(float(MIN_INTERVAL_SECONDS), lo + rng.uniform(0.0, jitter)), 2)
    return round(max(float(MIN_INTERVAL_SECONDS), rng.uniform(lo, hi)), 2)


def compute_next_delay(task, sent_count, now_ts, window_end_ts=None, *, rng=random, segment_total=None):
    """Return (delay_seconds, mode_tag) or (None, stop_reason) enforcing >=MIN_INTERVAL_SECONDS floor."""
    eff_total = int(segment_total if segment_total is not None else task['total_count'])
    remaining = eff_total - int(sent_count)
    if remaining <= 0:
        return None, 'completed'
    lo = max(float(MIN_INTERVAL_SECONDS), float(_safe_int(task.get('interval_min_seconds'), DEFAULT_INTERVAL_MIN)))
    hi = max(lo, float(_safe_int(task.get('interval_max_seconds'), DEFAULT_INTERVAL_MAX)))
    batch_size = max(1, min(MAX_BATCH_SIZE, _safe_int(task.get('batch_size'), 1)))
    is_batch_boundary = sent_count > 0 and sent_count % batch_size == 0

    def _rest_duration():
        r_lo = max(float(REST_MIN_FLOOR), float(_safe_int(task.get('rest_min_seconds'), DEFAULT_REST_MIN)))
        r_hi = max(r_lo, float(_safe_int(task.get('rest_max_seconds'), DEFAULT_REST_MAX)))
        return _intra_delay(r_lo, r_hi, rng) if r_hi == r_lo else rng.uniform(r_lo, r_hi)

    if window_end_ts is None:
        if batch_size > 1:
            if not is_batch_boundary:
                return _intra_delay(lo, hi, rng), 'interval'
            return round(max(lo, float(REST_MIN_FLOOR), _rest_duration()), 2), 'rest_break'

        # Single-message mode (batch_size == 1): optional periodic rest every N sends.
        delay = _intra_delay(lo, hi, rng)
        rest_every = _safe_int(task.get('rest_every'), 0)
        if rest_every > 0 and sent_count > 0 and sent_count % rest_every == 0:
            return round(max(float(MIN_INTERVAL_SECONDS), delay, _rest_duration()), 2), 'rest_break'
        return delay, 'interval'

    rem_sec = float(window_end_ts) - float(now_ts)
    if rem_sec < lo:
        return None, f'已到达或接近时间段结束，无法满足 ≥{int(lo)} 秒间隔，已自动停止剩余发送'

    if batch_size > 1 and not is_batch_boundary:
        min_future = max(0, remaining - 1) * lo
        max_this = max(lo, rem_sec - min_future)
        return round(max(lo, min(max_this, _intra_delay(lo, hi, rng))), 2), 'interval'

    rem_batches = max(1, math.ceil(remaining / batch_size))
    intra_count = max(0, remaining - rem_batches)
    min_future_intra = intra_count * lo
    min_future_inter = max(0, rem_batches - 1) * lo
    max_this_rest = max(lo, rem_sec - min_future_intra - min_future_inter)

    if batch_size > 1 and is_batch_boundary:
        desired = max(lo, float(REST_MIN_FLOOR), _rest_duration())
        return round(max(lo, min(max_this_rest, desired)), 2), 'rest_break'

    rest_every = _safe_int(task.get('rest_every'), 0)
    if rest_every > 0 and sent_count > 0 and sent_count % rest_every == 0:
        desired = max(lo, float(REST_MIN_FLOOR), _rest_duration())
        return round(max(lo, min(max_this_rest, desired)), 2), 'rest_break'

    avg_msg = (lo + hi) / 2.0
    avail_for_rests = max(rem_batches * lo, rem_sec - intra_count * avg_msg)
    base_rest = avail_for_rests / (rem_batches + 0.25)
    jittered = base_rest * rng.uniform(0.75, 1.25)
    delay = max(lo, min(max_this_rest, jittered))
    return round(delay, 2), 'window'


def load_tasks(cfg=None, base_dir=None):
    path = _tasks_file(base_dir)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    raw_tasks = data.get('tasks') if isinstance(data, dict) else data
    if not isinstance(raw_tasks, list):
        return []
    return [item for item in raw_tasks if isinstance(item, dict)]


def save_tasks_file(tasks, base_dir=None):
    path = _tasks_file(base_dir)
    atomic_write(path, json.dumps({'tasks': tasks}, ensure_ascii=False, indent=2))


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
        'unmet_conditions': [],
        'logs': [],
        'pending_deletes': [],
        'last_sent_by_account': {},
        'last_sent_by_target': {},
        'daily_counts': {},
        'task_daily_counts': {},
        'daily_runs': {},
        'recent_sent_texts': {},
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
    cursor_map = raw.get('task_cursors')
    clean_acc = {str(k): float(v) for k, v in acc_map.items() if isinstance(v, (int, float))} if isinstance(acc_map, dict) else {}
    clean_tgt = {str(k): float(v) for k, v in tgt_map.items() if isinstance(v, (int, float))} if isinstance(tgt_map, dict) else {}
    clean_daily = {}
    clean_task_daily = {}
    clean_runs = {}
    clean_recent = {}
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
        'task_cursors': clean_cursors,
    }


def _is_run_lock_free(base_dir=None):
    lock = FileLock(_run_lock_file(base_dir))
    try:
        lock.acquire()
    except RuntimeError:
        return False
    else:
        lock.release()
        return True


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
        if recover and state.get('status') in ACTIVE_STATUSES and _is_run_lock_free(base_dir=base_dir):
            state['status'] = 'interrupted'
            state['next_send_at'] = None
            state['phase'] = '进程已重启，上次发言任务已中断，请核对后重新发起'
            state['stop_reason'] = state.get('stop_reason') or '服务进程重启，未自动续发'
            atomic_write(path, json.dumps(state, ensure_ascii=False, indent=2))
        if not isinstance(state.get('logs'), list):
            state['logs'] = []
        return state
    except (OSError, ValueError):
        return base


def _default_engine_factory(account, cfg):
    from web_engine import WebEngine
    return WebEngine(account, cfg)


class MessagerService:
    """Background service managing one safe, rate-limited group chat message run at a time."""

    def __init__(
        self,
        read_cfg,
        is_checkin_busy,
        *,
        base_dir=None,
        engine_factory=None,
        sleep_fn=asyncio.sleep,
        post_send_settle=1.2,
        pre_send_settle=None,
        rng=None,
        recover_on_init=True,
    ):
        self._read_cfg = read_cfg
        self._is_checkin_busy = is_checkin_busy
        self._base_dir = base_dir
        self._engine_factory = engine_factory or _default_engine_factory
        self._sleep = sleep_fn
        self._post_send_settle = float(post_send_settle)
        if pre_send_settle is None:
            pre_send_settle = (0.8, 1.8) if (sleep_fn is asyncio.sleep and self._post_send_settle > 0) else (0.0, 0.0)
        self._pre_send_settle = (float(pre_send_settle[0]), float(pre_send_settle[1]))
        self._rng = rng or random
        self._lock = threading.RLock()
        self._task = None
        self._loop = None
        self._window_end_ts = None
        self._segment_end_sent = None
        self._quota_date = None
        self._stop_requested = False
        self._pause_requested = False
        self._sending_now = False
        self._cleanup_mode = False
        self._triggered_by_checkin = False
        self._pending_queue = []
        self._official_flood_hits = 0
        self._send_error_hits = 0
        self._sim_clock_offset = 0.0
        self._run_lock = None
        self._last_bg_cleanup_ts = 0.0
        self._state = load_runtime_state(base_dir=base_dir, recover=recover_on_init)
        self._state_mtime_ns = self._read_state_mtime_ns()
        self.scheduler_active = False
        self.scheduler_error = ''

    def _read_state_mtime_ns(self):
        try:
            return _state_file(self._base_dir).stat().st_mtime_ns
        except OSError:
            return None

    def _acquire_run_lock(self):
        with self._lock:
            if self._run_lock is not None:
                return
            lock = FileLock(_run_lock_file(self._base_dir))
            try:
                lock.acquire()
            except RuntimeError as err:
                raise RuntimeError('已有其他进程正在执行群聊发言或清理任务，请稍后重试') from err
            self._run_lock = lock

    def _release_run_lock(self):
        with self._lock:
            if self._run_lock is not None:
                try:
                    self._run_lock.release()
                finally:
                    self._run_lock = None

    def recover_stale_state(self):
        """Convert stale active runtime state left by an exited process into interrupted."""
        with self._lock:
            if self._state.get('status') in ACTIVE_STATUSES and self._run_lock is None and self._task is None:
                self._state = load_runtime_state(base_dir=self._base_dir, recover=True)
                self._state_mtime_ns = self._read_state_mtime_ns()

    def _sync_external_state(self):
        """Reload messager-state.json when updated by an external scheduler/CLI process."""
        path = _state_file(self._base_dir)
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            return
        with self._lock:
            if mtime_ns == self._state_mtime_ns or self._task is not None or self._run_lock is not None:
                return
            if self._state.get('status') in ACTIVE_STATUSES:
                return
            disk_state = load_runtime_state(base_dir=self._base_dir, recover=True)
            self._state = disk_state
            self._state_mtime_ns = self._read_state_mtime_ns()

    def _wall_ts(self):
        return time.time() + self._sim_clock_offset

    async def _sleep_tracked(self, seconds):
        val = max(0.0, float(seconds))
        if self._sleep is not asyncio.sleep:
            self._sim_clock_offset += val
        await self._sleep(val)

    def _save_state(self):
        atomic_write(_state_file(self._base_dir), json.dumps(self._state, ensure_ascii=False, indent=2))
        self._state_mtime_ns = self._read_state_mtime_ns()

    def _ledger_copy(self, today_str=None):
        with self._lock:
            return copy.deepcopy(_normalize_ledger(self._state, today_str=today_str))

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
        today_str = now_dt.strftime('%Y-%m-%d')
        quota_key = str(quota_date or today_str)
        tkey = target_key(account, chat)
        rkey = str(task_id or '').strip() or tkey
        with self._lock:
            ledger = _normalize_ledger(self._state, today_str=today_str)
            ledger['last_sent_by_account'][account] = now_ts
            ledger['last_sent_by_target'][tkey] = now_ts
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
            return self._state.get('status') in ACTIVE_STATUSES

    @property
    def account(self):
        with self._lock:
            task = self._state.get('task') or {}
            return task.get('account') if self._state.get('status') in ACTIVE_STATUSES else None

    def uses_account(self, name):
        target = str(name or '')
        if not target:
            return False
        with self._lock:
            if self._state.get('status') not in ACTIVE_STATUSES:
                return False
            task = self._state.get('task') or {}
            if task.get('account') == target:
                return True
            if any(isinstance(qt, dict) and qt.get('account') == target for qt, _ in self._pending_queue):
                return True
            if self._cleanup_mode:
                if any(isinstance(it, dict) and it.get('account') == target for it in (self._state.get('pending_deletes') or [])):
                    return True
            return False

    @property
    def sending_now(self):
        with self._lock:
            return self._sending_now

    def summary(self, cfg=None):
        eff_cfg = cfg if cfg is not None else self._safe_cfg()
        self._sync_external_state()
        now_dt = local_now(eff_cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        with self._lock:
            s = self._state
            task = s.get('task') or {}
            tasks = load_tasks(eff_cfg, base_dir=self._base_dir)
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
                has_once = bool(t.get('once_enabled') or (t.get('windows_enabled', t.get('mode') == 'window') and any(isinstance(w, dict) and _win_schedule_mode(w) == 'once' for w in wins)))
                has_daily = bool(t.get('daily_enabled') or (t.get('windows_enabled', t.get('mode') == 'window') and any(isinstance(w, dict) and _win_schedule_mode(w) == 'daily' for w in wins)))
                scheme_res = normalize_scheme_reservation(t.get('reservation'), allow_manual_checkin_gap=True)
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
                    'reservation': scheme_res,
                    'has_reservation': bool(scheme_res.get('enabled') or has_daily or has_once),
                    'next_reservation': next_res,
                    'estimate': eta_res or eta_now,
                    'estimate_if_now': eta_now,
                    'windows_enabled': bool(t.get('windows_enabled', t.get('mode') == 'window')),
                    'batch_size': int(t.get('batch_size') or DEFAULT_BATCH_SIZE),
                    'interval_min_seconds': int(t.get('interval_min_seconds') or DEFAULT_INTERVAL_MIN),
                    'interval_max_seconds': int(t.get('interval_max_seconds') or DEFAULT_INTERVAL_MAX),
                    'delete_after_enabled': bool(t.get('delete_after_enabled')),
                    'delete_after_seconds': int(t.get('delete_after_seconds') or DEFAULT_DELETE_AFTER_SECONDS),
                    'show_browser': bool(t.get('show_browser', True)),
                })
            st_val = s.get('status', 'idle')
            sent_val = int(s.get('sent_count') or 0)
            total_val = int(s.get('total_count') or 0)
            can_continue = bool(
                st_val in {'stopped', 'failed', 'interrupted'}
                and isinstance(task, dict)
                and bool(task.get('messages'))
                and 0 < sent_val < total_val
            )
            est_finish_at = None
            est_rem_seconds = None
            if st_val in ACTIVE_STATUSES and isinstance(task, dict) and total_val > 0 and not self._cleanup_mode:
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
                    pending = [it for it in (s.get('pending_deletes') or []) if isinstance(it, dict)]
                    if pending:
                        max_due_ts = max(float(it.get('due_ts') or 0.0) for it in pending)
                        wait_del = max(0.0, max_due_ts - self._wall_ts())
                        est_rem_seconds = int(round(wait_del))
                        est_finish_at = (now_dt + timedelta(seconds=wait_del)).isoformat(timespec='seconds')
            return {
                'run_id': s.get('run_id'),
                'active': st_val in ACTIVE_STATUSES,
                'paused': st_val == 'paused',
                'pause_requested': bool(self._pause_requested and st_val != 'paused'),
                'cleanup_mode': bool(self._cleanup_mode),
                'status': st_val,
                'phase': s.get('phase', ''),
                'sending_now': self._sending_now,
                'sent_count': sent_val,
                'total_count': total_val,
                'can_continue': can_continue,
                'remaining_count': max(0, total_val - sent_val) if can_continue else 0,
                'deleted_count': int(s.get('deleted_count') or 0),
                'pending_delete_count': len(s.get('pending_deletes') or []),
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
                'triggered_by_checkin': bool(self._triggered_by_checkin),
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
                'unmet_conditions': list(s.get('unmet_conditions') or []),
                'scheduler_active': self.scheduler_active,
            }

    def get_payload(self, cfg=None):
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
            state_copy['pause_requested'] = bool(self._pause_requested and state_copy.get('status') != 'paused')
            return {
                'tasks': tasks,
                'state': state_copy,
                'today': today_str,
                'today_counts': copy.deepcopy(daily_counts),
                'today_task_counts': copy.deepcopy(today_task_counts),
                'daily_runs': copy.deepcopy(daily_runs),
                'upcoming_reservations': upcoming_reservations,
                'checkin_schedule': checkin_schedule_info(eff_cfg),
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
                    'checkin_buffer_minutes': CHECKIN_BUFFER_MINUTES,
                    'max_message_length': MAX_MESSAGE_LENGTH,
                    'max_messages_pool': MAX_MESSAGES_POOL,
                    'min_delete_after_seconds': MIN_DELETE_AFTER_SECONDS,
                    'max_delete_after_seconds': MAX_DELETE_AFTER_SECONDS,
                    'default_delete_after_seconds': DEFAULT_DELETE_AFTER_SECONDS,
                },
            }

    def validate_checkin_schedule(self, cfg):
        """Reject check-in schedules that fall within +-30 min of scheduled (scheme/daily/once) windows or active windows."""
        info = checkin_schedule_info(cfg)
        if not info['enabled']:
            return
        with self._lock:
            tasks = load_tasks(cfg, base_dir=self._base_dir)
            windows_to_check = []
            for t in tasks:
                label = t.get('name') or t.get('title') or t.get('chat') or '群聊发言方案'
                res = t.get('reservation')
                if isinstance(res, dict) and res.get('enabled') and res.get('start_time') and res.get('end_time'):
                    windows_to_check.append((f'{label}（预约启动窗）', res['start_time'], res['end_time']))
                for w in iter_scheduled_windows(t, include_once=True):
                    windows_to_check.append((label, w['start_time'], w['end_time']))
            if self._state.get('status') in ACTIVE_STATUSES:
                rt_task = self._state.get('task') or {}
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
        normalized = []
        seen_ids = set()
        for item in raw_tasks:
            clean, _ = validate_messager_task(item, cfg, for_start=False)
            if clean['id'] in seen_ids:
                clean['id'] = uuid.uuid4().hex[:12]
            seen_ids.add(clean['id'])
            normalized.append(clean)
        with self._lock:
            save_tasks_file(normalized, base_dir=self._base_dir)
            keep_ids = {t['id'] for t in normalized}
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
            clean_updated, _ = validate_messager_task(updated, cfg, for_start=False, allow_manual_checkin_gap=True)
            tasks[idx] = clean_updated
            save_tasks_file(tasks, base_dir=self._base_dir)
        return self.get_payload(cfg)

    def reserve_preset(
        self,
        preset_id,
        cfg,
        *,
        start_time=None,
        end_time=None,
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
                            w.pop('once_anchor_date', None)
                    target['daily_enabled'] = False
                    target['once_enabled'] = False
                else:
                    win_idx = next((i for i, w in enumerate(cur_wins) if isinstance(w, dict) and str(w.get('id') or '') == wid_target), None)
                    if win_idx is not None:
                        cur_wins[win_idx]['schedule_mode'] = 'manual'
                        cur_wins[win_idx]['daily_enabled'] = False
                        cur_wins[win_idx]['once_enabled'] = False
                        cur_wins[win_idx].pop('once_anchor_date', None)
                    else:
                        raise ValueError('找不到指定的发言子时段')
                target['windows'] = cur_wins
                clean_target, _ = validate_messager_task(target, cfg, for_start=False, allow_manual_checkin_gap=True)
                tasks[idx] = clean_target
                save_tasks_file(tasks, base_dir=self._base_dir)
                payload = self.get_payload(cfg)
                return {**payload, 'reserved_task': clean_target}

            prev_res = target.get('reservation') if isinstance(target.get('reservation'), dict) else {}
            if smode == 'manual':
                target['reservation'] = {
                    'enabled': False,
                    'schedule_mode': 'manual',
                    'start_time': str(prev_res.get('start_time') or '20:00'),
                    'end_time': str(prev_res.get('end_time') or '20:30'),
                    'weekdays': list(prev_res.get('weekdays') or []),
                    'random_start': bool(prev_res.get('random_start', False)),
                }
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
                eff_weekdays = _parse_weekdays(weekdays if weekdays is not None else prev_res.get('weekdays'))
                eff_random = bool(prev_res.get('random_start', False)) if random_start is None else bool(random_start)
                cand_res = normalize_scheme_reservation(
                    {
                        'enabled': True,
                        'schedule_mode': smode,
                        'start_time': st,
                        'end_time': et,
                        'weekdays': eff_weekdays,
                        'random_start': eff_random,
                    },
                    sch_info=sch_info,
                    allow_manual_checkin_gap=False,
                )
                if smode == 'once':
                    anchor_date, _, _, _, _, _, _ = resolve_next_scheme_reservation(pid, cand_res, now_dt)
                    cand_res['once_anchor_date'] = anchor_date
                target['reservation'] = cand_res

            clean_target, _ = validate_messager_task(
                target,
                cfg,
                for_start=False,
                allow_manual_checkin_gap=True,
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

    def rename_account(self, old_name, new_name):
        self._sync_external_state()
        with self._lock:
            tasks = load_tasks(base_dir=self._base_dir)
            changed = False
            for task in tasks:
                if task.get('account') == old_name:
                    task['account'] = new_name
                    changed = True
            if changed:
                save_tasks_file(tasks, base_dir=self._base_dir)
            for queued_task, _ in self._pending_queue:
                if isinstance(queued_task, dict) and queued_task.get('account') == old_name:
                    queued_task['account'] = new_name
            state_changed = False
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
            pending = self._state.get('pending_deletes')
            if isinstance(pending, list):
                for item in pending:
                    if isinstance(item, dict) and item.get('account') == old_name:
                        item['account'] = new_name
                        state_changed = True
            if state_changed:
                self._save_state()

    def remove_account(self, name):
        self._sync_external_state()
        with self._lock:
            tasks = load_tasks(base_dir=self._base_dir)
            filtered = [t for t in tasks if t.get('account') != name]
            if len(filtered) != len(tasks):
                save_tasks_file(filtered, base_dir=self._base_dir)
            self._pending_queue = [
                (qt, trig) for qt, trig in self._pending_queue
                if not (isinstance(qt, dict) and qt.get('account') == name)
            ]
            keep_ids = {t.get('id') for t in filtered if isinstance(t, dict) and t.get('id')}
            state_changed = False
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
            pending = self._state.get('pending_deletes')
            if isinstance(pending, list):
                kept_pending = [item for item in pending if isinstance(item, dict) and item.get('account') != name]
                if len(kept_pending) != len(pending):
                    self._state['pending_deletes'] = kept_pending
                    state_changed = True
            if state_changed:
                self._save_state()

    def _append_log(self, entry):
        logs = self._state.setdefault('logs', [])
        logs.append(entry)
        if len(logs) > MAX_LOG_ENTRIES:
            del logs[:-MAX_LOG_ENTRIES]

    def _set_phase(self, status, phase, *, next_send_at=None, error=None, reason=None):
        with self._lock:
            self._state['status'] = status
            self._state['phase'] = phase
            self._state['next_send_at'] = next_send_at
            if error is not None:
                self._state['risk_error'] = error
            if reason is not None:
                self._state['stop_reason'] = reason
            self._save_state()

    def _finish_locked(self, status, reason='', risk_error='', cfg=None):
        now_dt = local_now(cfg)
        with self._lock:
            self._sending_now = False
            self._cleanup_mode = False
            self._stop_requested = False
            self._pause_requested = False
            self._window_end_ts = None
            self._segment_end_sent = None
            self._segment_min_count = 0
            self._quota_date = None
            self._triggered_by_checkin = False
            self._official_flood_hits = 0
            self._send_error_hits = 0
            self._task = None
            self._state.update(
                status=status,
                phase=reason or status,
                next_send_at=None,
                stop_reason=reason,
                risk_error=risk_error,
                ended_at=now_dt.isoformat(timespec='seconds'),
            )
            self._save_state()
            self._release_run_lock()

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

    def _attach_loop(self, run_id, task, bounds, cfg, *, initial_sent=0, deck_start_index=0, avoid_recent=None):
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        def _attach():
            with self._lock:
                if self._state.get('run_id') != run_id:
                    return
                t = self._loop.create_task(
                    self._run_loop(
                        run_id, task, bounds,
                        initial_sent=initial_sent,
                        deck_start_index=deck_start_index,
                        avoid_recent=avoid_recent,
                    )
                )
                self._task = t
                if self._stop_requested:
                    t.cancel()

        try:
            if running_loop is self._loop:
                _attach()
            else:
                self._loop.call_soon_threadsafe(_attach)
        except BaseException as err:
            self._finish_locked('failed', f'启动群聊发言任务失败：{err}', str(err), cfg=cfg)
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
        keep_queue=False,
        ignore_windows=False,
        use_saved_cursor=False,
    ):
        if loop is None or not loop.is_running():
            raise RuntimeError('后台事件循环尚未就绪，请稍后重试')
        self._sync_external_state()
        now_dt = local_now(cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        if scheduled_window is not None:
            task, _ = validate_messager_task(raw_task, cfg, now_dt=now_dt, for_start=False, base_dir=self._base_dir)
            win_count = min(int(scheduled_window['count']), int(task['total_count']))
            win_min = max(0, _safe_int(scheduled_window.get('min_count'), 0))
            if win_min > 0 and win_count < win_min:
                raise ValueError(f"当前时间段条数（{win_count} 条）少于其数量条件（不少于 {win_min} 条）")
            _, active_start, active_end = compute_window_bounds(
                scheduled_window['start_time'], scheduled_window['end_time'], now_dt
            )
            eff_sec = (active_end - active_start).total_seconds()
            eff_min = float(task['interval_min_seconds'])
            if eff_sec < 5 or (win_count > 1 and (win_count - 1) * eff_min > eff_sec):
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
                ignore_checkin_buffer=bool(triggered_by_checkin),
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
            if triggered_by_reservation and scheduled_anchor:
                # Cap total to remaining quota on scheduled_anchor while preserving window min_count constraints
                task_daily_tmp = (self._state.get('task_daily_counts') or {}).get(str(scheduled_anchor)) or {}
                sent_anchor = int(task_daily_tmp.get(str(task.get('id') or '')) or 0)
                if sent_anchor > 0:
                    rem_quota = max(1, int(task['total_count']) - sent_anchor)
                    cur_sum = sum(int(s['count']) for s in segments)
                    if cur_sum > rem_quota:
                        excess = cur_sum - rem_quota
                        for seg in segments:
                            if seg.get('kind') == 'immediate' and excess > 0:
                                cut = min(int(seg['count']), excess)
                                seg['count'] = int(seg['count']) - cut
                                excess -= cut
                        for seg in reversed(segments):
                            if excess <= 0:
                                break
                            s_min = int(seg.get('min_count') or 0)
                            can_cut = max(0, int(seg['count']) - s_min)
                            cut = min(can_cut, excess)
                            seg['count'] = int(seg['count']) - cut
                            excess -= cut
                        segments = [s for s in segments if int(s.get('count') or 0) > 0]
            bounds['segments'] = segments
            planned_total = sum(int(s['count']) for s in segments)
        task['show_browser'] = bool(task['show_browser'] and visible_ok)
        account_obj = next((a for a in cfg.get('accounts', []) if a.get('name') == task['account']), None)
        if account_obj is None:
            raise ValueError('找不到指定的发送账号')
        run_id = uuid.uuid4().hex[:12]
        with self._lock:
            if self._is_checkin_busy():
                raise RuntimeError('当前正在执行签到或扫描任务，请等待完成后再启动群聊发言')
            if self._state.get('status') in ACTIVE_STATUSES:
                raise RuntimeError('已有群聊发言任务正在运行，请先停止当前任务')
            if not keep_queue:
                self._pending_queue.clear()
            ledger = self._ledger_copy(today_str=today_str)
            eff_min = float(task['interval_min_seconds'])
            seg0 = bounds['segments'][0]
            if seg0['kind'] == 'window' and seg0.get('window_end') is not None:
                need_cd = self._cross_run_cooldown_needed(task['account'], task['chat'], now_dt.timestamp(), min_gap=eff_min)
                wait_before_start = max(0.0, (seg0['window_start'] - now_dt).total_seconds())
                rem_cd = max(0.0, need_cd - wait_before_start)
                if rem_cd > 0:
                    eff_after_cd = (seg0['window_end'] - max(now_dt, seg0['window_start'])).total_seconds() - rem_cd
                    if eff_after_cd < 5:
                        raise ValueError(
                            f'距上次发言尚需等待 {int(round(need_cd))} 秒间隔，'
                            '计入冷却后当前时间段即将结束'
                        )
                    if seg0['count'] > 1 and (seg0['count'] - 1) * eff_min > eff_after_cd:
                        max_rem = max(1, int(eff_after_cd // eff_min) + 1)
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
            rkey = str(task.get('id') or '').strip() or target_key(task['account'], task['chat'])
            avoid_recent = list((ledger.get('recent_sent_texts') or {}).get(rkey) or [])
            start_idx = int((ledger.get('task_cursors') or {}).get(str(task.get('id') or ''), 0)) if (use_saved_cursor and task['order'] == 'sequential') else 0
            self._acquire_run_lock()
            self._stop_requested = False
            self._pause_requested = False
            self._sending_now = False
            self._cleanup_mode = False
            self._triggered_by_checkin = bool(triggered_by_checkin)
            self._official_flood_hits = 0
            self._send_error_hits = 0
            self._loop = loop
            self._window_end_ts = seg0['window_end'].timestamp() if seg0.get('window_end') is not None else None
            self._segment_end_sent = int(seg0['count'])
            self._segment_min_count = int(seg0.get('min_count') or 0)
            self._quota_date = str(scheduled_anchor) if scheduled_anchor else None
            start_phase = '准备启动预约发言方案' if triggered_by_reservation else (
                '准备启动定时发言任务' if scheduled_anchor else (
                    '签到完成 · 准备启动关联发言任务' if triggered_by_checkin else '准备启动发言任务'
                )
            )
            self._state = {
                'run_id': run_id,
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
                **ledger,
            }
            self._save_state()
        self._attach_loop(run_id, task, bounds, cfg, deck_start_index=start_idx, avoid_recent=avoid_recent)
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

    def continue_unfinished(self, cfg, loop, *, visible_ok=True, show_browser=None):
        """Resume an interrupted/stopped/failed run from its sent_count breakpoint."""
        if loop is None or not loop.is_running():
            raise RuntimeError('后台事件循环尚未就绪，请稍后重试')
        if show_browser is not None and not isinstance(show_browser, bool):
            raise ValueError('show_browser 必须是布尔值')
        self._sync_external_state()
        now_dt = local_now(cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        with self._lock:
            if self._is_checkin_busy():
                raise RuntimeError('当前正在执行签到或扫描任务，请等待完成后再继续发言')
            if self._state.get('status') in ACTIVE_STATUSES:
                raise RuntimeError('已有群聊发言任务正在运行，请先停止当前任务')
            st_val = self._state.get('status')
            prev_task = self._state.get('task')
            sent_now = int(self._state.get('sent_count') or 0)
            planned_total = int(self._state.get('total_count') or 0)
            if (
                st_val not in {'stopped', 'failed', 'interrupted'}
                or not isinstance(prev_task, dict)
                or not prev_task.get('messages')
                or sent_now <= 0
                or sent_now >= planned_total
            ):
                raise ValueError('当前没有可续发的未完成发言任务')
            rem_count = planned_total - sent_now
            run_task = copy.deepcopy(prev_task)
            if show_browser is not None:
                run_task['show_browser'] = bool(show_browser)
            validated_task, _ = validate_messager_task(
                run_task,
                cfg,
                now_dt=now_dt,
                for_start=True,
                ignore_windows=True,
                ignore_checkin_buffer=False,
                base_dir=self._base_dir,
            )
            validated_task['show_browser'] = bool(validated_task['show_browser'] and visible_ok)
            account_obj = next((a for a in cfg.get('accounts', []) if a.get('name') == validated_task['account']), None)
            if account_obj is None:
                raise ValueError('找不到指定的发送账号')
            run_id = uuid.uuid4().hex[:12]
            self._pending_queue.clear()
            ledger = self._ledger_copy(today_str=today_str)
            rkey = str(validated_task.get('id') or '').strip() or target_key(validated_task['account'], validated_task['chat'])
            avoid_recent = list((ledger.get('recent_sent_texts') or {}).get(rkey) or [])
            existing_logs = list(self._state.get('logs') or [])
            existing_deleted = int(self._state.get('deleted_count') or 0)
            bounds = {
                'window_start': None,
                'window_end': None,
                'segments': [{'kind': 'immediate', 'count': rem_count, 'window_start': None, 'window_end': None}],
            }
            self._acquire_run_lock()
            self._stop_requested = False
            self._pause_requested = False
            self._sending_now = False
            self._cleanup_mode = False
            self._triggered_by_checkin = False
            self._official_flood_hits = 0
            self._send_error_hits = 0
            self._loop = loop
            self._window_end_ts = None
            self._segment_end_sent = planned_total
            self._segment_min_count = 0
            self._quota_date = None
            self._state = {
                'run_id': run_id,
                'status': 'running',
                'phase': f'断点续发（从第 {sent_now + 1} / {planned_total} 条继续，剩余 {rem_count} 条）',
                'task': copy.deepcopy(validated_task),
                'sent_count': sent_now,
                'total_count': planned_total,
                'deleted_count': existing_deleted,
                'started_at': self._state.get('started_at') or now_dt.isoformat(timespec='seconds'),
                'ended_at': None,
                'next_send_at': None,
                'stop_reason': '',
                'risk_error': '',
                'logs': existing_logs[-MAX_LOG_ENTRIES:],
                **ledger,
            }
            cursor_start = (
                int((ledger.get('task_cursors') or {}).get(str(validated_task.get('id') or ''), sent_now))
                if validated_task.get('order') == 'sequential'
                else sent_now
            )
            self._save_state()
        self._attach_loop(run_id, validated_task, bounds, cfg, initial_sent=sent_now, deck_start_index=cursor_start, avoid_recent=avoid_recent)
        return run_id

    def enqueue_checkin_tasks(self, cfg, loop, *, accounts=None, visible_ok=True, show_browser=None, triggered_by_checkin=True):
        if loop is None or not loop.is_running():
            raise RuntimeError('后台事件循环尚未就绪，请稍后重试')
        self._sync_external_state()
        now_dt = local_now(cfg)
        today_str = now_dt.strftime('%Y-%m-%d')
        account_set = {str(a) for a in accounts} if accounts else None
        tasks = load_tasks(cfg, base_dir=self._base_dir)
        with self._lock:
            existing_ids = {
                t.get('id')
                for t, _ in self._pending_queue
                if isinstance(t, dict) and t.get('id')
            }
            if self._state.get('status') in ACTIVE_STATUSES:
                cur_id = (self._state.get('task') or {}).get('id')
                if cur_id:
                    existing_ids.add(cur_id)
            task_daily = (self._state.get('task_daily_counts') or {}).get(today_str) or {}
            daily_runs = self._state.get('daily_runs') or {}
            to_queue = []
            for raw_t in tasks:
                if not isinstance(raw_t, dict) or not raw_t.get('join_checkin'):
                    continue
                if account_set is not None and raw_t.get('account') not in account_set:
                    continue
                try:
                    clean, _ = validate_messager_task(raw_t, cfg, for_start=False, base_dir=self._base_dir)
                except ValueError as err:
                    log.warning('[群聊发言] 跳过无效的签到关联预设「%s」：%s', raw_t.get('name') or raw_t.get('chat'), err)
                    continue
                if clean['id'] in existing_ids:
                    continue
                sent_today = int(task_daily.get(clean['id']) or 0)
                sched_reserved = 0
                scheme_res = clean.get('reservation') if isinstance(clean.get('reservation'), dict) else {}
                scheme_active_today = False
                if scheme_res.get('enabled'):
                    scheme_claimed = daily_runs.get(f"{clean['id']}::__scheme__") or {}
                    scheme_claimed_date = str(scheme_claimed.get('last_date') or '') if isinstance(scheme_claimed, dict) else ''
                    try:
                        s_anchor, _, s_end, _, _, _, s_exp = resolve_next_scheme_reservation(
                            clean['id'], scheme_res, now_dt, claimed_date=scheme_claimed_date,
                        )
                        if not s_exp and s_anchor == today_str and s_end > now_dt and scheme_claimed_date < today_str:
                            scheme_active_today = True
                    except ValueError:
                        scheme_active_today = False
                if scheme_active_today:
                    sched_reserved = max(0, int(clean['total_count']) - sent_today)
                else:
                    for sw in iter_scheduled_windows(clean, include_once=True):
                        rk = f"{clean['id']}::{sw['id']}"
                        claimed = daily_runs.get(rk) or {}
                        if str(claimed.get('last_date') or '') >= today_str:
                            continue
                        try:
                            anchor_d, _, w_end, _ = resolve_next_window_anchor(sw, now_dt)
                        except ValueError:
                            continue
                        if anchor_d == today_str and w_end > now_dt:
                            sched_reserved += _safe_int(sw.get('count'), 0)
                rem = max(0, int(clean['total_count']) - sent_today - sched_reserved)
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
                to_queue.append((run_task, bool(triggered_by_checkin)))
                existing_ids.add(clean['id'])
            if not to_queue:
                return {'started': False, 'queued': 0, 'task_ids': []}
            if self._state.get('status') in ACTIVE_STATUSES:
                self._pending_queue.extend(to_queue)
                return {'started': False, 'queued': len(to_queue), 'task_ids': [t['id'] for t, _ in to_queue]}
            prev_len = len(self._pending_queue)
            first_task, first_trig = to_queue[0]
            self._pending_queue.extend(to_queue[1:])
            try:
                run_id = self.start(
                    first_task,
                    cfg,
                    loop,
                    visible_ok=visible_ok,
                    triggered_by_checkin=first_trig,
                    keep_queue=True,
                    use_saved_cursor=True,
                )
            except BaseException:
                del self._pending_queue[prev_len:]
                raise
            return {'started': True, 'run_id': run_id, 'queued': len(to_queue), 'task_ids': [t['id'] for t, _ in to_queue]}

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
        """Check whole-scheme reservations and independent daily/once sub-windows, trigger due jobs, and clean due orphans."""
        if loop is None or not loop.is_running():
            return False
        self._sync_external_state()
        cfg = self._safe_cfg()
        if validate_config(cfg):
            return False
        now_dt = local_now(cfg)
        if checkin_buffer_wait_seconds(cfg, now_dt=now_dt, base_dir=self._base_dir) > 0:
            return False
        with self._lock:
            if self._is_checkin_busy() or self._state.get('status') in ACTIVE_STATUSES:
                return False
            tasks = load_tasks(cfg, base_dir=self._base_dir)
            daily_runs = dict(self._state.get('daily_runs') or {})
            task_daily_map = copy.deepcopy(self._state.get('task_daily_counts') or {})

        # Pass 1: Whole-scheme reservations (independent start window; never cuts off execution at window end)
        for raw_task in tasks:
            if not isinstance(raw_task, dict):
                continue
            raw_res = raw_task.get('reservation')
            if not (isinstance(raw_res, dict) and raw_res.get('enabled')):
                continue
            try:
                task, _ = validate_messager_task(raw_task, cfg, for_start=False)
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
            try:
                self.start(
                    task, cfg, loop,
                    visible_ok=visible_ok,
                    scheduled_anchor=anchor_date,
                    scheduled_run_key=scheme_run_key,
                    triggered_by_reservation=True,
                    use_saved_cursor=True,
                )
                if smode == 'once':
                    self._mark_once_scheme_consumed(task['id'])
                mode_lbl = '单次方案预约' if smode == 'once' else ('每日方案预约' if smode == 'daily' else f"{format_weekdays_label(res_cfg.get('weekdays'))}方案预约")
                log.info('[群聊预约] 已按启动窗（%s–%s）触发%s「%s」', res_cfg.get('start_time'), res_cfg.get('end_time'), mode_lbl, task['name'])
                return True
            except Exception as err:
                log.warning('[群聊预约] 启动预设「%s」未完成：%s', task['name'], err)
                continue

        # Pass 2: Independent specific sub-windows (daily_enabled or legacy window-level once_enabled)
        for raw_task in tasks:
            if not isinstance(raw_task, dict):
                continue
            scheduled_windows = iter_scheduled_windows(raw_task, include_once=True)
            if not scheduled_windows:
                continue
            try:
                task, _ = validate_messager_task(raw_task, cfg, for_start=False)
            except ValueError as err:
                log.warning('[群聊定时发言] 跳过冲突预设「%s」：%s', raw_task.get('name') or raw_task.get('chat'), err)
                continue
            validated_windows = {w['id']: w for w in iter_scheduled_windows(task, include_once=True)}
            if not validated_windows:
                continue
            for win in validated_windows.values():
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
                eff_sec = (win_end - now_dt).total_seconds()
                eff_min = float(task['interval_min_seconds'])
                if target_here > 1 and (target_here - 1) * eff_min > eff_sec and eff_sec >= max(5.0, eff_min):
                    if smode == 'once' or (now_dt - win_start).total_seconds() <= 90.0:
                        clamped = max(1, int(eff_sec // eff_min) + 1)
                        if win_min <= 0 or clamped >= win_min:
                            target_here = min(target_here, clamped)
                insufficient_min = win_min > 0 and target_here < win_min
                if insufficient_min or eff_sec < 5 or (target_here > 1 and (target_here - 1) * eff_min > eff_sec):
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
                        f'剩余容量或配额不足以满足「不少于 {win_min} 条」条件' if win_min > 0 else f'剩余时间不足以完成 {target_here} 条发送',
                    )
                    continue
                try:
                    win_spec = {**win, 'count': target_here}
                    self.start(
                        task, cfg, loop,
                        visible_ok=visible_ok,
                        scheduled_anchor=anchor_date,
                        scheduled_run_key=run_key,
                        scheduled_window=win_spec,
                        use_saved_cursor=True,
                    )
                    if smode == 'once':
                        self._mark_once_window_consumed(task['id'], win['id'])
                    mode_lbl = '单次预约' if smode == 'once' else '每日定时'
                    log.info('[群聊定时发言] 已触发%s任务「%s」（%s–%s · %d 条）', mode_lbl, task['name'], win['start_time'], win['end_time'], target_here)
                    return True
                except Exception as err:
                    log.warning('[群聊定时发言] 启动预设「%s」时段（%s–%s）未完成：%s', task['name'], win['start_time'], win['end_time'], err)
                    continue

        # 后台静默清理此前中断或中止残留的到期自动删除消息（带退避，防止无限重试）。
        wall_now = self._wall_ts()
        with self._lock:
            if self._is_checkin_busy() or self._state.get('status') in ACTIVE_STATUSES or (wall_now - self._last_bg_cleanup_ts) < 30.0:
                return False
            due_orphans = [
                it for it in (self._state.get('pending_deletes') or [])
                if isinstance(it, dict)
                and float(it.get('due_ts') or 0.0) <= wall_now
                and int(it.get('attempts') or 0) < 3
                and (wall_now - float(it.get('last_attempt_ts') or 0.0)) >= min(300.0, 30.0 * (2 ** min(4, int(it.get('attempts') or 0))))
            ]
        if due_orphans:
            try:
                self._last_bg_cleanup_ts = wall_now
                self.cleanup_pending_deletes(cfg, loop, visible_ok=False, due_only=True)
                log.info('[群聊发言] 后台已拉起清理 %d 条到期遗留待删消息', len(due_orphans))
                return True
            except Exception as err:
                log.debug('[群聊发言] 后台自动清理遗留待删消息跳过：%s', err)
        return False

    async def run_scheduler(self, loop=None, *, poll_interval=10.0, visible_ok_fn=None):
        """Monitor enabled daily messager windows once per day across restarts."""
        lock = FileLock(_root_dir(self._base_dir) / 'data' / 'locks' / 'messager-scheduler.lock')
        try:
            lock.acquire()
        except RuntimeError:
            self.scheduler_error = '其他进程正在管理群聊定时发言'
            log.info(self.scheduler_error)
            return
        self.scheduler_active = True
        self.scheduler_error = ''
        try:
            eff_loop = loop or asyncio.get_running_loop()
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

    def pause(self):
        with self._lock:
            status = self._state.get('status', 'idle')
            if status not in {'running', 'waiting', 'waiting_checkin', 'paused'}:
                raise RuntimeError('当前没有可暂停的活动发言任务')
            if self._cleanup_mode:
                raise RuntimeError('待删消息清理不支持暂停，请等待完成或直接停止')
            self._pause_requested = True
            if status == 'paused':
                return {'ok': True, 'active': True, 'paused': True, 'pause_requested': False, 'status': 'paused'}
            if self._sending_now:
                self._state['phase'] = '正在完成本条发送并安全恢复草稿后进入暂停…'
                self._save_state()
                return {'ok': True, 'active': True, 'paused': False, 'pause_requested': True, 'status': self._state['status']}
            self._state['status'] = 'paused'
            self._state['phase'] = '已暂停发送（保留当前进度与语料队列）'
            self._state['next_send_at'] = None
            self._save_state()
            return {'ok': True, 'active': True, 'paused': True, 'pause_requested': False, 'status': 'paused'}

    def resume(self, cfg=None):
        with self._lock:
            status = self._state.get('status', 'idle')
            if status != 'paused' and not self._pause_requested:
                raise RuntimeError('当前发言任务未处于暂停状态')
            task = self._state.get('task') or {}
            if self._window_end_ts is not None:
                eff_cfg = cfg if cfg is not None else self._safe_cfg()
                now_dt = local_now(eff_cfg)
                sent_now = int(self._state.get('sent_count') or 0)
                seg_end = self._segment_end_sent if self._segment_end_sent is not None else int(self._state.get('total_count') or task.get('total_count') or 0)
                rem_count = max(0, seg_end - sent_now)
                eff_min = float(max(MIN_INTERVAL_SECONDS, _safe_int(task.get('interval_min_seconds'), DEFAULT_INTERVAL_MIN)))
                eff_sec = float(self._window_end_ts) - now_dt.timestamp()
                if eff_sec < 5:
                    raise ValueError('当前设定时间段已结束或即将结束，无法继续；请停止任务后调整')
                seg_min_req = int(getattr(self, '_segment_min_count', 0) or 0)
                if rem_count > 1 and (rem_count - 1) * eff_min > eff_sec:
                    max_rem = int(eff_sec // eff_min) + 1
                    min_hint = f'（本时段数量条件：不少于 {seg_min_req} 条）' if seg_min_req > 0 else ''
                    raise ValueError(
                        f'当前时间段剩余时间仅够按 ≥{int(eff_min)} 秒间隔发送 {max_rem} 条（还剩 {rem_count} 条未发{min_hint}），无法继续；请停止任务后调整'
                    )
            self._pause_requested = False
            if self._state.get('status') == 'paused':
                self._state['status'] = 'waiting'
                self._state['phase'] = '已恢复发言任务，继续准备发送…'
                self._save_state()
            return {'ok': True, 'active': True, 'paused': False, 'status': self._state['status']}

    def stop(self):
        with self._lock:
            self._pending_queue.clear()
            if self._state.get('status') not in ACTIVE_STATUSES:
                return {'ok': True, 'active': False, 'status': self._state.get('status', 'idle')}
            self._stop_requested = True
            self._pause_requested = False
            if self._sending_now:
                self._state['status'] = 'stopping'
                self._state['phase'] = '正在完成本条发送并安全恢复草稿后停止…'
                self._save_state()
            else:
                self._state['status'] = 'stopping'
                self._state['phase'] = '正在停止任务…'
                self._save_state()
                if self._task and not self._task.done() and self._loop:
                    self._loop.call_soon_threadsafe(self._task.cancel)
        return {'ok': True, 'active': True, 'status': 'stopping'}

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
            if (not caller_reserved and self._is_checkin_busy()) or self._sending_now:
                raise RuntimeError('当前有任务正在占用浏览器，请稍后再执行只读检查')
        lock_path = _root_dir(self._base_dir) / 'data' / 'locks' / 'round.lock'
        round_lock = FileLock(lock_path).acquire()
        run_cfg = copy.deepcopy(cfg or {})
        run_cfg['web_headless'] = True
        zone_token = set_timezone(run_cfg)
        engine = self._engine_factory(account, run_cfg)
        started = time.monotonic()
        try:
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
                        'error': risk['reason'],
                        'elapsed': round(time.monotonic() - started, 2),
                    }
            return {
                'ok': True, 'account': account_name, 'chat': chat,
                'name': title or chat, 'topic': topic, 'composer': True,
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
                await engine.close()
            except Exception:
                log.exception('[群聊发言] 关闭探测浏览器会话失败')
            finally:
                round_lock.release()
                reset_timezone(zone_token)

    async def wait_until_idle_slot(self, timeout=90.0):
        """Wait for an in-flight batch to finish, preserve drafts and release locks."""
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            with self._lock:
                sending = self._sending_now
            if not sending:
                return True
            await self._sleep(0.15)
        raise RuntimeError('群聊发言任务正在完成当前发送与草稿恢复，超时未释放锁；请稍后重试')

    async def shutdown(self, timeout=30.0):
        with self._lock:
            self._pending_queue.clear()
            task = self._task
            active = self._state.get('status') in ACTIVE_STATUSES
            if active:
                self._stop_requested = True
                self._pause_requested = False
                if self._sending_now:
                    self._state['status'] = 'stopping'
                    self._state['phase'] = '服务关闭中，正在恢复原草稿并安全停止…'
                    self._save_state()
                elif task and not task.done():
                    task.cancel()
        if not task or task.done():
            self._release_run_lock()
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=float(timeout))
        except asyncio.TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        except BaseException:
            pass
        finally:
            self._release_run_lock()

    async def _wait_if_paused(self):
        announced = False
        while True:
            with self._lock:
                if self._stop_requested:
                    raise asyncio.CancelledError()
                if not self._pause_requested:
                    return announced
                if not announced or self._state.get('status') != 'paused':
                    self._state['status'] = 'paused'
                    self._state['phase'] = '已暂停发送（保留当前进度与语料队列）'
                    self._state['next_send_at'] = None
                    self._save_state()
                    announced = True
            await asyncio.sleep(0.05)

    async def _sleep_cancellable(self, seconds, target_status='waiting', phase_prefix='等待下次安全发送', deadline_ts=None):
        remaining = float(seconds)
        if deadline_ts is not None:
            rem_cap = max(0.0, float(deadline_ts) - local_now(self._safe_cfg()).timestamp())
            remaining = min(remaining, rem_cap)
        if remaining <= 0:
            return
        next_at = (local_now(self._safe_cfg()) + timedelta(seconds=remaining)).isoformat(timespec='seconds')
        self._set_phase(target_status, f'{phase_prefix}（约 {int(round(remaining))} 秒）', next_send_at=next_at)
        if self._sleep is not asyncio.sleep:
            resumed = await self._wait_if_paused()
            if resumed:
                if deadline_ts is not None:
                    remaining = min(remaining, max(0.0, float(deadline_ts) - local_now(self._safe_cfg()).timestamp()))
                next_at = (local_now(self._safe_cfg()) + timedelta(seconds=remaining)).isoformat(timespec='seconds')
                self._set_phase(target_status, f'{phase_prefix}（约 {int(round(remaining))} 秒）', next_send_at=next_at)
            with self._lock:
                if self._stop_requested:
                    raise asyncio.CancelledError()
            if remaining > 0:
                await self._sleep_tracked(remaining)
            await self._wait_if_paused()
            with self._lock:
                if self._stop_requested:
                    raise asyncio.CancelledError()
            return
        deadline = time.monotonic() + remaining
        while True:
            with self._lock:
                if self._stop_requested:
                    raise asyncio.CancelledError()
                pause_now = self._pause_requested
            if pause_now:
                paused_left = max(0.0, deadline - time.monotonic())
                await self._wait_if_paused()
                if deadline_ts is not None:
                    paused_left = min(paused_left, max(0.0, float(deadline_ts) - local_now(self._safe_cfg()).timestamp()))
                deadline = time.monotonic() + paused_left
                resumed_at = (local_now(self._safe_cfg()) + timedelta(seconds=paused_left)).isoformat(timespec='seconds')
                self._set_phase(target_status, f'{phase_prefix}（约 {int(round(paused_left))} 秒）', next_send_at=resumed_at)
            left = deadline - time.monotonic()
            if deadline_ts is not None:
                left = min(left, float(deadline_ts) - local_now(self._safe_cfg()).timestamp())
            if left <= 0:
                break
            await self._sleep(min(left, 0.15))

    async def _wait_intra_batch(self, seconds, window_end_ts, *, sent_now, total_count, engine=None, task=None, skip_delete_ids=None):
        """Sleep inside an open batch while reacting quickly to stop/pause/check-in signals and due deletes."""
        remaining = float(seconds)
        next_at = (local_now(self._safe_cfg()) + timedelta(seconds=remaining)).isoformat(timespec='seconds')
        self._set_phase('running', f'同批发送中（{sent_now}/{total_count}）· 距下句约 {int(round(remaining))} 秒', next_send_at=next_at)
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
                )
                if handled > 0:
                    did_delete_touch = True

        if self._sleep is not asyncio.sleep:
            with self._lock:
                if self._stop_requested or self._pause_requested:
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
                        if self._stop_requested or self._pause_requested:
                            return 'yield'
                    await _maybe_clean_intra()
                if left > 0:
                    await self._sleep_tracked(left)
            else:
                await self._sleep_tracked(remaining)
            with self._lock:
                if self._stop_requested or self._pause_requested:
                    return 'yield'
            await _maybe_clean_intra()
            cfg = self._safe_cfg()
            if self._is_checkin_busy() or self._buffer_wait(cfg) > 0:
                return 'yield'
            if window_end_ts is not None and local_now(cfg).timestamp() >= window_end_ts:
                return 'window_end'
            if did_delete_touch and engine is not None:
                await self._best_effort_align_bottom(engine, timeout=2.5)
            return 'ok'

        deadline = time.monotonic() + remaining
        while True:
            with self._lock:
                if self._stop_requested or self._pause_requested:
                    return 'yield'
            cfg = self._safe_cfg()
            if self._is_checkin_busy() or self._buffer_wait(cfg) > 0:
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

    def _buffer_wait(self, cfg, now_dt=None):
        return checkin_buffer_wait_seconds(
            cfg,
            now_dt=now_dt,
            triggered_by_checkin=self._triggered_by_checkin,
            base_dir=self._base_dir,
        )

    async def _yield_for_checkin(self):
        announced_mode = None
        while True:
            await self._wait_if_paused()
            with self._lock:
                if self._stop_requested:
                    raise asyncio.CancelledError()
            cfg = self._safe_cfg()
            busy = self._is_checkin_busy()
            buf_wait = self._buffer_wait(cfg)
            if not busy and buf_wait <= 0:
                return
            if busy and announced_mode != 'busy':
                self._set_phase('waiting_checkin', '当前正在执行签到或扫描，已暂停发言并让路', next_send_at=None)
                announced_mode = 'busy'
            elif not busy and buf_wait > 0 and announced_mode != 'buffer':
                info = checkin_schedule_info(cfg)
                resume_at = (local_now(cfg) + timedelta(seconds=buf_wait)).isoformat(timespec='seconds')
                self._set_phase(
                    'waiting_checkin',
                    f"避让每日定时签到（{info['time']}）前后 {CHECKIN_BUFFER_MINUTES} 分钟保护窗口",
                    next_send_at=resume_at,
                )
                announced_mode = 'buffer'
            await self._sleep(0.5 if self._sleep is asyncio.sleep else min(max(0.05, buf_wait), 0.5))

    def _safe_cfg(self):
        try:
            cfg = self._read_cfg()
            if isinstance(cfg, dict):
                normalize_config(cfg)
            return cfg
        except (Exception, SystemExit):
            return {'accounts': []}

    async def _acquire_round_lock(self):
        lock_path = _root_dir(self._base_dir) / 'data' / 'locks' / 'round.lock'
        deadline = time.monotonic() + 12.0
        while True:
            with self._lock:
                if self._stop_requested:
                    raise asyncio.CancelledError()
            if self._is_checkin_busy() or self._buffer_wait(self._safe_cfg()) > 0:
                await self._yield_for_checkin()
            try:
                return FileLock(lock_path).acquire()
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('系统执行锁正被其他任务占用，无法开启本批发言')
                await self._sleep(0.25)

    def _matching_pending_deletes(self, target_spec=None, *, due_before=None, run_id=None, exclude_ids=None):
        with self._lock:
            items = list(self._state.get('pending_deletes') or [])
        skip = {str(x) for x in exclude_ids} if exclude_ids else None
        out = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if skip and str(item.get('id') or '') in skip:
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

    def _apply_delete_outcome(self, item_id, mid, res):
        status = str((res or {}).get('status') or 'error')
        reason = str((res or {}).get('reason') or '')
        with self._lock:
            pending = self._state.get('pending_deletes') or []
            kept = []
            for item in pending:
                if item.get('id') != item_id:
                    kept.append(item)
                    continue
                if status in ('deleted', 'already_gone', 'skipped_mismatch'):
                    continue
                if status == 'not_in_view':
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
            self._state['pending_deletes'] = kept
            if status == 'deleted':
                self._state['deleted_count'] = int(self._state.get('deleted_count') or 0) + 1
            if status != 'not_in_view':
                for entry in reversed(self._state.get('logs') or []):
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
    ):
        if not hasattr(engine, 'delete_own_message'):
            return 0, 0
        items = self._matching_pending_deletes(target_spec, due_before=due_before, exclude_ids=exclude_ids)
        if not items:
            return 0, 0
        deleted = 0
        handled = 0
        for idx, item in enumerate(items):
            if respect_stop:
                with self._lock:
                    if self._stop_requested:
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
            status = self._apply_delete_outcome(item['id'], item['mid'], res)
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

    async def _run_delete_pass(self, cfg, *, show_browser=False, due_before=None, force_all=False, run_id=None, respect_stop=True):
        from web_engine import AccountFrozenError, ChatRestrictedError, TopicSelectionError
        items = self._matching_pending_deletes(
            None,
            due_before=None if force_all else (due_before if due_before is not None else self._wall_ts()),
            run_id=run_id,
        )
        if not items:
            return 0, 0
        groups = {}
        for item in items:
            key = (item['account'], item['chat'], item.get('topic_id', ''), item.get('topic', ''))
            groups.setdefault(key, []).append(item)

        round_lock = await self._acquire_round_lock()
        with self._lock:
            self._sending_now = True
        run_cfg = copy.deepcopy(cfg)
        run_cfg['web_headless'] = not show_browser
        zone_token = set_timezone(run_cfg)
        total_deleted = 0
        total_skipped = 0
        try:
            for (acc_name, chat, topic_id, topic), grp_items in groups.items():
                if respect_stop:
                    with self._lock:
                        if self._stop_requested:
                            break
                account = next((a for a in cfg.get('accounts', []) if a.get('name') == acc_name), None)
                if account is None:
                    for it in grp_items:
                        self._apply_delete_outcome(it['id'], it['mid'], {'ok': False, 'status': 'skipped_mismatch', 'reason': '账号已不存在'})
                        total_skipped += 1
                    continue
                engine = self._engine_factory(account, run_cfg)
                try:
                    self._set_phase('running', f'正在核对并安全清理「{grp_items[0].get("title") or chat}」到期消息…', next_send_at=None)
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
                    if not hasattr(engine, 'delete_own_message'):
                        for it in grp_items:
                            self._apply_delete_outcome(it['id'], it['mid'], {'ok': False, 'status': 'skipped_mismatch', 'reason': '引擎不支持消息删除'})
                            total_skipped += 1
                        continue
                    target_spec = {'account': acc_name, 'chat': chat, 'topic': topic, 'topic_id': topic_id}
                    d_cnt, _ = await self._delete_due_in_open_engine(
                        engine,
                        target_spec,
                        due_before=None if force_all else (due_before if due_before is not None else self._wall_ts()),
                        allow_hash_jump=True,
                        respect_stop=respect_stop,
                    )
                    total_deleted += d_cnt
                except (AccountFrozenError, ChatRestrictedError, TopicSelectionError) as err:
                    for it in grp_items:
                        self._apply_delete_outcome(it['id'], it['mid'], {'ok': False, 'status': 'skipped_mismatch', 'reason': str(err)})
                        total_skipped += 1
                except Exception as err:
                    log.warning('[群聊发言] 清理批次打开或执行异常：%s', err)
                    for it in grp_items:
                        self._apply_delete_outcome(it['id'], it['mid'], {'ok': False, 'status': 'error', 'reason': str(err)})
                finally:
                    try:
                        await engine.close()
                    except Exception:
                        log.exception('[群聊发言] 关闭删帖浏览器会话失败')
        finally:
            with self._lock:
                self._sending_now = False
            round_lock.release()
            reset_timezone(zone_token)
        return total_deleted, total_skipped

    def cleanup_pending_deletes(self, cfg, loop, *, visible_ok=True, due_only=False):
        if loop is None or not loop.is_running():
            raise RuntimeError('后台事件循环尚未就绪，请稍后重试')
        self._sync_external_state()
        now_dt = local_now(cfg)
        with self._lock:
            if self._is_checkin_busy():
                raise RuntimeError('当前正在执行签到或扫描任务，请等待完成后再清理待删消息')
            if self._state.get('status') in ACTIVE_STATUSES:
                raise RuntimeError('当前已有群聊发言或清理任务正在运行，请先停止当前任务')
            all_pending = list(self._state.get('pending_deletes') or [])
            pending = [it for it in all_pending if (not due_only or float(it.get('due_ts') or 0.0) <= self._wall_ts())]
            if not pending:
                raise ValueError('当前没有可清理的到期或待删除消息记录')
            run_id = uuid.uuid4().hex[:12]
            first = pending[0]
            prev_task = self._state.get('task')
            if isinstance(prev_task, dict) and prev_task.get('messages'):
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
            self._acquire_run_lock()
            self._stop_requested = False
            self._pause_requested = False
            self._sending_now = False
            self._cleanup_mode = True
            self._loop = loop
            base_deleted = int(self._state.get('deleted_count') or 0)
            prev_status = self._state.get('status')
            prev_sent = int(self._state.get('sent_count') or 0)
            prev_total = int(self._state.get('total_count') or 0)
            prev_risk_error = str(self._state.get('risk_error') or '')
            preserve_unfinished = bool(
                prev_status in {'stopped', 'failed', 'interrupted'}
                and isinstance(prev_task, dict)
                and prev_task.get('messages')
                and 0 < prev_sent < prev_total
            )
            self._state.update(
                run_id=run_id,
                status='running',
                phase=f'准备核对并安全删除{"到期" if due_only else "剩余"} {len(pending)} 条消息…',
                task=cleanup_task,
                deleted_count=base_deleted,
                started_at=now_dt.isoformat(timespec='seconds'),
                ended_at=None,
                next_send_at=None,
                stop_reason='',
                risk_error='',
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
                )
                with self._lock:
                    rem_cnt = len(self._state.get('pending_deletes') or [])
                if self._stop_requested:
                    stop_msg = f'已停止清理（本次已安全删除 {deleted_cnt} 条，剩余 {rem_cnt} 条）'
                    if preserve_unfinished:
                        self._finish_locked(prev_status, f'{stop_msg} · 原发言进度 {prev_sent} / {prev_total} 条可继续', prev_risk_error, cfg=self._safe_cfg())
                    else:
                        self._finish_locked('stopped', stop_msg, cfg=self._safe_cfg())
                else:
                    msg = f'待删消息清理完成：已安全删除 {deleted_cnt} 条'
                    if rem_cnt:
                        msg += f'，尚有 {rem_cnt} 条待重试'
                    if preserve_unfinished:
                        self._finish_locked(prev_status, f'{msg} · 原发言进度 {prev_sent} / {prev_total} 条可继续', prev_risk_error, cfg=self._safe_cfg())
                    else:
                        self._finish_locked('completed', msg, cfg=self._safe_cfg())
            except asyncio.CancelledError:
                if preserve_unfinished:
                    self._finish_locked(prev_status, f'已手动停止清理待删消息 · 原发言进度 {prev_sent} / {prev_total} 条可继续', prev_risk_error, cfg=self._safe_cfg())
                else:
                    self._finish_locked('stopped', '已手动停止清理待删消息', cfg=self._safe_cfg())
            except Exception as err:
                log.exception('[群聊发言] 手动清理待删消息失败：%s', err)
                self._finish_locked('failed', f'清理待删消息异常：{err}', str(err), cfg=self._safe_cfg())

        def _attach():
            with self._lock:
                if self._state.get('run_id') != run_id:
                    return
                t = loop.create_task(_cleanup_job())
                self._task = t
                if self._stop_requested:
                    t.cancel()

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is loop:
            _attach()
        else:
            loop.call_soon_threadsafe(_attach)
        return run_id

    def clear_pending_deletes(self, cfg=None):
        self._sync_external_state()
        with self._lock:
            if self._state.get('status') in ACTIVE_STATUSES:
                raise RuntimeError('任务正在运行中，请先停止后再清空待删记录')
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

    def _apply_restriction(self, risk, *, sent_in_batch=0):
        plan = self._resolve_restriction(risk)
        act = plan['action']
        if act == 'halt':
            raise RiskHaltError(plan['reason'])
        if act == 'official_flood_short':
            self._official_flood_hits += 1
            if self._official_flood_hits > 1:
                raise RiskHaltError(f"连续触发 Telegram 官方限流，已停止保护账号（{plan['reason']}）")
            jitter = self._rng.uniform(6.0, 12.0) if self._sleep is asyncio.sleep else 6.0
            wait_val = round(float(plan['seconds']) + jitter, 1)
            return {
                'sent': sent_in_batch,
                'cooldown': (wait_val, f"触发 Telegram 官方短时限流（{plan['seconds']} 秒），自动退避等待后继续", 'official_flood'),
            }
        if act == 'send_error':
            self._send_error_hits += 1
            if self._send_error_hits > 2:
                raise RiskHaltError(plan['reason'])
            return {
                'sent': sent_in_batch,
                'cooldown': (float(plan['seconds']), f"消息发送暂未成功，等待 {plan['seconds']} 秒后重试（第 {self._send_error_hits}/2 次）", 'send_error'),
            }
        return {'sent': sent_in_batch, 'cooldown': (float(plan['seconds']), plan['phase'], plan['kind'])}

    async def _send_batch(self, task, deck, sent_so_far, window_end_ts, *, seg_sent=0, seg_total=None, global_total=None, run_id=None):
        """Send up to batch_size messages in one browser session while atomically protecting any draft."""
        from web_engine import AccountFrozenError, ChatRestrictedError, TopicSelectionError
        cfg = self._safe_cfg()
        account = next((a for a in cfg.get('accounts', []) if a.get('name') == task['account']), None)
        if account is None:
            raise ValueError(f'账号「{task["account"]}」已从配置中移除，任务停止')
        run_cfg = copy.deepcopy(cfg)
        run_cfg['web_headless'] = not task.get('show_browser', False)

        batch_limit = max(1, min(MAX_BATCH_SIZE, _safe_int(task.get('batch_size'), 1)))
        seg_target = int(seg_total if seg_total is not None else task['total_count'])
        target_total = int(global_total if global_total is not None else task['total_count'])
        rem_in_batch = (batch_limit - (seg_sent % batch_limit)) if batch_limit > 1 else 1
        max_here = min(rem_in_batch, max(0, seg_target - seg_sent))
        if max_here <= 0:
            return {'sent': 0}

        round_lock = await self._acquire_round_lock()
        with self._lock:
            self._sending_now = True
        engine = None
        zone_token = set_timezone(run_cfg)
        sent_in_batch = 0
        stop_after_batch_reason = None
        in_dispatch_zone = False
        intra_not_in_view_ids = set()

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
            self._set_phase('running', f'启动浏览器并进入「{task.get("title") or task["chat"]}」')
            await engine.launch()
            await engine.ensure_login()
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
                    return self._apply_restriction(pre_risk, sent_in_batch=sent_in_batch)
            if task.get('delete_after_enabled'):
                _, handled_pre = await self._delete_due_in_open_engine(engine, task, due_before=self._wall_ts(), allow_hash_jump=True, respect_stop=True)
                if handled_pre > 0:
                    await self._best_effort_align_bottom(engine, timeout=3.0)
                    if hasattr(engine, 'assert_destination'):
                        await engine.assert_destination(require_composer=True)
            pre_lo, pre_hi = self._pre_send_settle
            if pre_hi > 0:
                await self._sleep_tracked(self._rng.uniform(pre_lo, max(pre_lo, pre_hi)))

            early_result = None
            async with engine.preserve_draft():
                for idx_in_batch in range(max_here):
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
                        outcome = await self._wait_intra_batch(
                            delay,
                            window_end_ts,
                            sent_now=sent_so_far + sent_in_batch,
                            total_count=target_total,
                            engine=engine,
                            task=task,
                            skip_delete_ids=intra_not_in_view_ids,
                        )
                        if outcome == 'window_end':
                            stop_after_batch_reason = '已到达设定时间段结束边界，已安全停止剩余发送'
                            break
                        if outcome != 'ok':
                            break
                        if hasattr(engine, 'detect_send_restriction'):
                            step_risk = await engine.detect_send_restriction(check_popups=True)
                            if step_risk:
                                early_result = self._apply_restriction(step_risk, sent_in_batch=sent_in_batch)
                                break
                        if hasattr(engine, 'assert_destination'):
                            try:
                                await engine.assert_destination(require_composer=True)
                            except (AccountFrozenError, ChatRestrictedError, TopicSelectionError):
                                raise
                            except Exception:
                                log.warning('[群聊发言] 批内目标话题发生漂移，尝试自动重新进入「%s」…', task.get('topic') or task.get('title') or task['chat'])
                                await engine.open_chat(
                                    task['chat'],
                                    task.get('title') or None,
                                    task.get('topic') or None,
                                    task.get('folder') or None,
                                    task.get('topic_id') or None,
                                    require_composer=True,
                                )

                    if window_end_ts is not None and local_now(self._safe_cfg()).timestamp() >= window_end_ts:
                        stop_after_batch_reason = '已到达设定时间段结束边界，已安全停止剩余发送'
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
                    self._set_phase('running', f'正在发送第 {cur_num} / {target_total} 条（已保护原会话草稿）', next_send_at=None)
                    send_ts = time.time()
                    in_dispatch_zone = True
                    uncertain_submitted = False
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
                                early_result = self._apply_restriction(post_risk, sent_in_batch=sent_in_batch)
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
                                log.warning('[群聊发言] 输入框尚未完成提交，安全退出本批并重连继续：%s', err)
                                early_result = {'sent': sent_in_batch, 'transient_error': '发送动作未完成提交，将自动重连继续'}
                                break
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
                            log.warning('[群聊发言] 消息已提交但暂未确认正式 ID，继续后续发送（不中断任务）：%s', err)
                        elif getattr(err, 'sent', None) is False or (not isinstance(err, ValueError) and getattr(engine, '_dispatch_attempted', True) is False):
                            in_dispatch_zone = False
                            deck.rewind(message_text)
                            early_result = {'sent': sent_in_batch, 'transient_error': str(err)}
                            break
                        else:
                            raise
                    if not uncertain_submitted and self._post_send_settle > 0:
                        await self._sleep_tracked(self._post_send_settle)
                    post_risk = None
                    if hasattr(engine, 'detect_send_restriction'):
                        post_risk = await engine.detect_send_restriction(since_ts=send_ts, check_popups=True)
                        if post_risk and post_risk.get('kind') == 'send_error':
                            deck.rewind(message_text)
                            early_result = self._apply_restriction(post_risk, sent_in_batch=sent_in_batch)
                            break
                    sent_mids = sorted(set(getattr(engine, 'last_sent_mids', ()) or ()) - before_mids)
                    server_mids = [str(m) for m in sent_mids if str(m).isdigit() and int(str(m)) > 0]
                    if not server_mids and hasattr(engine, 'page') and getattr(engine, 'page', None) and hasattr(engine, '_IN_COLLECT_JS'):
                        try:
                            obs = await engine.page.evaluate(engine._IN_COLLECT_JS, {'peer': str(getattr(engine, '_expected_peer', '') or ''), 'reset': False})
                            for old, new in obs.get('aliases', []):
                                if str(old) not in before_mids and (str(old) in sent_mids or not sent_mids) and str(new).isdigit() and int(str(new)) > 0:
                                    server_mids.append(str(new))
                                    engine.last_sent_mids.add(str(new))
                        except Exception:
                            pass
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
                                'account': task['account'],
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
                            log.info('[群聊发言] 第 %d 条未取得正式服务器 ID，跳过自动删除并继续后续发言', sent_so_far + sent_in_batch)

                    with self._lock:
                        self._state['sent_count'] = sent_so_far + sent_in_batch
                        self._append_log(entry)
                        if pending_item is not None:
                            self._state.setdefault('pending_deletes', []).append(pending_item)
                        self._record_sent_ledger(
                            task['account'],
                            task['chat'],
                            cfg_after,
                            task_id=task.get('id'),
                            quota_date=self._quota_date,
                            sent_text=message_text,
                            cursor=deck.cursor,
                        )
                        stop_now = self._stop_requested
                        pause_now = self._pause_requested
                        self._save_state()
                    log.info(
                        '[群聊发言] [%s] -> %s (%d/%d) 发送成功',
                        task['account'], task.get('title') or task['chat'], sent_so_far + sent_in_batch, target_total,
                    )
                    if post_risk:
                        early_result = self._apply_restriction(post_risk, sent_in_batch=sent_in_batch)
                        break
                    if stop_now or pause_now:
                        break
                    if (seg_sent + sent_in_batch) < seg_target and (sent_so_far + sent_in_batch) < target_total:
                        if self._is_checkin_busy() or self._buffer_wait(cfg_after) > 0:
                            break

            if getattr(engine, 'last_draft_warning', None):
                raise RiskHaltError(f'原草稿恢复需要人工核对，已停止后续发言：{engine.last_draft_warning}')
            if early_result is not None:
                return early_result

            async def _wait_short_delete(sec):
                rem = max(0.0, float(sec))
                if rem <= 0:
                    return True
                if self._sleep is not asyncio.sleep:
                    with self._lock:
                        if self._stop_requested or self._pause_requested:
                            return False
                    if self._is_checkin_busy() or self._buffer_wait(self._safe_cfg()) > 0:
                        return False
                    await self._sleep_tracked(rem)
                    with self._lock:
                        if self._stop_requested or self._pause_requested:
                            return False
                    return not (self._is_checkin_busy() or self._buffer_wait(self._safe_cfg()) > 0)
                deadline = time.monotonic() + rem
                while True:
                    with self._lock:
                        if self._stop_requested or self._pause_requested:
                            return False
                    if self._is_checkin_busy() or self._buffer_wait(self._safe_cfg()) > 0:
                        return False
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return True
                    await self._sleep(min(left, 0.15))

            if (
                task.get('delete_after_enabled')
                and not self._stop_requested
                and not self._pause_requested
                and not self._is_checkin_busy()
                and self._buffer_wait(self._safe_cfg()) <= 0
                and hasattr(engine, 'delete_own_message')
            ):
                for _ in range(max_here + 2):
                    await self._delete_due_in_open_engine(engine, task, due_before=self._wall_ts(), allow_hash_jump=True, respect_stop=True)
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
                    self._set_phase('running', f'本批已发完并恢复草稿 · 约 {int(round(agg_wait))} 秒后在当前窗口删除消息', next_send_at=next_del_at)
                    if not await _wait_short_delete(agg_wait):
                        break
                if not self._stop_requested:
                    await self._delete_due_in_open_engine(engine, task, due_before=self._wall_ts(), allow_hash_jump=True, respect_stop=True)

            return {'sent': sent_in_batch, 'window_stop_reason': stop_after_batch_reason}
        except AccountFrozenError as err:
            raise RiskHaltError(str(err)) from err
        except ChatRestrictedError as err:
            raise RiskHaltError(f'群内发言权限受限（非 Telegram 官方账号风控）：{err}') from err
        except TopicSelectionError as err:
            if not in_dispatch_zone and '同名话题' not in str(err):
                log.warning('[群聊发言] 话题列表暂未匹配就绪，稍后自动重连再试：%s', err)
                return {'sent': sent_in_batch, 'topic_error': str(err)}
            raise
        except (ValueError, RiskHaltError):
            raise
        except Exception as err:
            if in_dispatch_zone or getattr(err, 'uncertain', False) or getattr(err, 'sent', False):
                raise
            if engine is not None and getattr(engine, 'last_draft_warning', None):
                raise RiskHaltError(f'原草稿恢复需要人工核对，已停止后续发言：{engine.last_draft_warning}') from err
            log.warning('[群聊发言] 发送前阶段遇瞬时异常（未发出当前条，已保留 %d 条）：%s', sent_in_batch, err)
            return {'sent': sent_in_batch, 'transient_error': str(err)}
        finally:
            try:
                if engine is not None:
                    await engine.close()
            except Exception:
                log.exception('[群聊发言] 关闭发言浏览器会话失败')
            finally:
                with self._lock:
                    self._sending_now = False
                round_lock.release()
                reset_timezone(zone_token)

    async def _sleep_rest_with_cleanup(self, delay, task, cfg, *, run_id=None, window_end_ts=None):
        """Sleep during inter-batch cooldown while capping waits at window_end_ts and interleaving scheduled deletes."""
        rem_rest = float(delay)
        if window_end_ts is not None:
            rem_rest = min(rem_rest, max(0.0, float(window_end_ts) - local_now(self._safe_cfg()).timestamp()))
        if rem_rest <= 0:
            return
        if not task.get('delete_after_enabled'):
            await self._sleep_cancellable(rem_rest, phase_prefix='本批已发完 · 批间自然休息中', deadline_ts=window_end_ts)
            return
        for _ in range(12):
            if window_end_ts is not None:
                rem_rest = min(rem_rest, max(0.0, float(window_end_ts) - local_now(self._safe_cfg()).timestamp()))
            if rem_rest <= 0:
                break
            due_candidates = self._matching_pending_deletes(task, run_id=run_id)
            if not due_candidates or rem_rest <= 15.0:
                await self._sleep_cancellable(rem_rest, phase_prefix='本批已发完 · 批间自然休息中', deadline_ts=window_end_ts)
                return
            until_due = float(due_candidates[0]['due_ts']) - self._wall_ts()
            if until_due > rem_rest - 10.0:
                await self._sleep_cancellable(rem_rest, phase_prefix='本批已发完 · 批间自然休息中', deadline_ts=window_end_ts)
                return
            wait_part = max(0.0, min(rem_rest - 10.0, until_due + 2.0))
            if wait_part > 0:
                await self._sleep_cancellable(wait_part, phase_prefix='批间自然休息中 · 等待到期自动删消息', deadline_ts=window_end_ts)
                rem_rest -= wait_part
            if window_end_ts is not None and local_now(self._safe_cfg()).timestamp() >= float(window_end_ts):
                return
            await self._yield_for_checkin()
            cfg_now = self._safe_cfg()
            await self._run_delete_pass(cfg_now, show_browser=task.get('show_browser', False), due_before=self._wall_ts(), run_id=run_id, respect_stop=True)
        if rem_rest > 0:
            await self._sleep_cancellable(rem_rest, phase_prefix='本批已发完 · 批间自然休息中', deadline_ts=window_end_ts)

    async def _run_loop(self, run_id, task, bounds, *, initial_sent=0, deck_start_index=0, avoid_recent=None):
        from web_engine import TopicSelectionError
        deck = MessageDeck(task['messages'], order=task['order'], rng=self._rng, start_index=deck_start_index, avoid_recent=avoid_recent)
        segments = bounds.get('segments') or [{
            'kind': 'window' if bounds.get('window_end') is not None else 'immediate',
            'count': int(task['total_count']),
            'window_start': bounds.get('window_start'),
            'window_end': bounds.get('window_end'),
        }]
        planned_total = int(initial_sent) + sum(int(seg['count']) for seg in segments)
        cfg = self._safe_cfg()
        try:
            with self._lock:
                if self._stop_requested:
                    raise asyncio.CancelledError()
            sent = int(initial_sent)
            transient_retries = 0
            topic_retries = 0
            window_stop_notes = []
            unmet_conditions = []
            for seg in segments:
                seg_total = int(seg['count'])
                if seg_total <= 0:
                    continue
                seg_min = max(0, _safe_int(seg.get('min_count'), 0))
                seg_label = str(seg.get('window_label') or '')
                if not seg_label and isinstance(seg.get('window'), dict):
                    seg_label = f"{seg['window'].get('start_time', '')}–{seg['window'].get('end_time', '')}"
                window_start = seg.get('window_start')
                window_end = seg.get('window_end')
                window_end_ts = window_end.timestamp() if window_end is not None else None
                with self._lock:
                    self._window_end_ts = window_end_ts
                    self._segment_end_sent = sent + seg_total
                    self._segment_min_count = seg_min
                if seg['kind'] == 'window' and window_start is not None:
                    cfg = self._safe_cfg()
                    now_ts = local_now(cfg).timestamp()
                    wait_start = window_start.timestamp() - now_ts
                    eff_min = float(max(MIN_INTERVAL_SECONDS, task['interval_min_seconds']))
                    slack = (window_end_ts - window_start.timestamp()) - max(0, seg_total - 1) * eff_min
                    if wait_start > 0:
                        start_jitter = self._rng.uniform(0.0, min(20.0, slack * 0.25)) if slack >= 20.0 else 0.0
                        await self._sleep_cancellable(wait_start + start_jitter, phase_prefix='等待到达设定开始时间')

                seg_sent = 0
                while seg_sent < seg_total:
                    await self._wait_if_paused()
                    with self._lock:
                        if self._stop_requested:
                            raise asyncio.CancelledError()
                    await self._yield_for_checkin()
                    if seg_sent == 0 and transient_retries == 0 and topic_retries == 0:
                        cfg = self._safe_cfg()
                        eff_min = float(max(MIN_INTERVAL_SECONDS, task['interval_min_seconds']))
                        need_cd = self._cross_run_cooldown_needed(task['account'], task['chat'], local_now(cfg).timestamp(), min_gap=eff_min)
                        if need_cd > 0:
                            wait_sec = round(need_cd + self._rng.uniform(*CROSS_RUN_JITTER_RANGE), 2)
                            if window_end_ts is not None and local_now(cfg).timestamp() + wait_sec >= window_end_ts:
                                window_stop_notes.append('计入冷却后当前时间段即将结束')
                                break
                            await self._sleep_cancellable(wait_sec, phase_prefix='距上次发言时间较近，执行短冷却等待')
                    if window_end_ts is not None:
                        cfg = self._safe_cfg()
                        if local_now(cfg).timestamp() >= window_end_ts:
                            window_stop_notes.append('已到达设定时间段结束边界')
                            break

                    batch_res = await self._send_batch(
                        task, deck, sent, window_end_ts,
                        seg_sent=seg_sent, seg_total=seg_total, global_total=planned_total, run_id=run_id,
                    )
                    batch_sent = int(batch_res.get('sent') or 0)
                    sent += batch_sent
                    seg_sent += batch_sent
                    if batch_sent > 0:
                        transient_retries = 0
                        topic_retries = 0
                        self._send_error_hits = 0
                    cfg_after = self._safe_cfg()
                    with self._lock:
                        stop_now = self._stop_requested
                        pause_now = self._pause_requested
                    if stop_now:
                        with self._lock:
                            self._pending_queue.clear()
                        self._finish_locked('stopped', f'已手动停止（已安全完成 {sent} / {planned_total} 条）', cfg=cfg_after)
                        return
                    if batch_res.get('window_stop_reason'):
                        window_stop_notes.append(batch_res['window_stop_reason'])
                        log.info('[群聊发言] %s（已完成 %d / %d）', batch_res['window_stop_reason'], sent, planned_total)
                        break
                    if pause_now:
                        await self._wait_if_paused()
                    if batch_res.get('cooldown'):
                        cd_sec, cd_phase, _ = batch_res['cooldown']
                        if window_end_ts is not None:
                            rem_win = window_end_ts - local_now(cfg_after).timestamp()
                            eff_min = float(max(MIN_INTERVAL_SECONDS, task['interval_min_seconds']))
                            if rem_win < float(cd_sec) + eff_min:
                                window_stop_notes.append('冷却等待后当前时间段将结束')
                                break
                        await self._sleep_cancellable(cd_sec, target_status='waiting', phase_prefix=cd_phase, deadline_ts=window_end_ts)
                        continue
                    if batch_res.get('topic_error'):
                        topic_retries += 1
                        if topic_retries > 2:
                            raise TopicSelectionError(batch_res['topic_error'])
                        retry_wait = 5 * topic_retries
                        log.warning(
                            '[群聊发言] 话题列表暂未同步就绪，将在 %d 秒后重连继续（第 %d/2 次）：%s',
                            retry_wait, topic_retries, batch_res['topic_error'],
                        )
                        await self._sleep_cancellable(
                            retry_wait,
                            phase_prefix=f'话题同步暂未就绪，自动重连继续（第 {topic_retries}/2 次）',
                            deadline_ts=window_end_ts,
                        )
                        continue
                    if batch_res.get('transient_error'):
                        if batch_sent == 0:
                            transient_retries += 1
                        if transient_retries > MAX_TRANSIENT_RETRIES:
                            raise RuntimeError(batch_res['transient_error'])
                        retry_wait = min(30, 5 * max(1, transient_retries))
                        log.warning(
                            '[群聊发言] 页面连接或话题同步暂未就绪，将在 %d 秒后自动重连继续（第 %d/%d 次）：%s',
                            retry_wait, transient_retries, MAX_TRANSIENT_RETRIES, batch_res['transient_error'],
                        )
                        await self._sleep_cancellable(
                            retry_wait,
                            phase_prefix=f'页面或会话同步暂未就绪，自动重连继续（第 {transient_retries}/{MAX_TRANSIENT_RETRIES} 次）',
                            deadline_ts=window_end_ts,
                        )
                        continue
                    if seg_sent >= seg_total:
                        break
                    if self._is_checkin_busy() or self._buffer_wait(cfg_after) > 0:
                        await self._yield_for_checkin()
                        cfg_after = self._safe_cfg()

                    delay, tag = compute_next_delay(
                        task, seg_sent, local_now(cfg_after).timestamp(), window_end_ts,
                        rng=self._rng, segment_total=seg_total,
                    )
                    if delay is None:
                        if tag != 'completed':
                            window_stop_notes.append(tag)
                            log.info('[群聊发言] %s（已完成 %d / %d）', tag, sent, planned_total)
                        break
                    if tag == 'rest_break':
                        await self._sleep_rest_with_cleanup(delay, task, cfg_after, run_id=run_id, window_end_ts=window_end_ts)
                    else:
                        await self._sleep_cancellable(delay, phase_prefix='时间段分批均匀等待中' if tag == 'window' else '等待下批安全发送', deadline_ts=window_end_ts)

                if seg_min > 0 and seg_sent < seg_min:
                    unmet_msg = f"时段 {seg_label or '当前时段'} 实发 {seg_sent} 条（未达不少于 {seg_min} 条条件）"
                    unmet_conditions.append(unmet_msg)
                    log.warning('[群聊发言] %s', unmet_msg)
                    with self._lock:
                        self._state.setdefault('unmet_conditions', []).append(unmet_msg)
                        self._append_log({
                            'time': local_now(self._safe_cfg()).isoformat(timespec='seconds'),
                            'text': unmet_msg,
                            'ok': False,
                        })
                        self._save_state()

            if task.get('delete_after_enabled'):
                while True:
                    with self._lock:
                        if self._stop_requested:
                            self._pending_queue.clear()
                            self._finish_locked('stopped', f'已手动停止（已安全完成 {sent} / {planned_total} 条）', cfg=self._safe_cfg())
                            return
                    rem_items = self._matching_pending_deletes(task, run_id=run_id)
                    if not rem_items:
                        break
                    earliest_due = float(rem_items[0]['due_ts'])
                    wait_sec = max(0.0, earliest_due - self._wall_ts())
                    if wait_sec > 0:
                        # Group items maturing within a 3s window after the earliest one to reduce browser launches.
                        agg_wait = wait_sec
                        if len(rem_items) > 1:
                            last_soon = max(float(it['due_ts']) for it in rem_items if float(it['due_ts']) <= earliest_due + 3.0)
                            agg_wait = max(wait_sec, last_soon - self._wall_ts())
                        await self._sleep_cancellable(
                            agg_wait,
                            phase_prefix=f'已发完 {sent}/{planned_total} 条 · 等待到期自动删除剩余 {len(rem_items)} 条消息',
                        )
                    await self._yield_for_checkin()
                    await self._run_delete_pass(
                        self._safe_cfg(),
                        show_browser=task.get('show_browser', False),
                        due_before=self._wall_ts() + (0.05 if self._sleep is not asyncio.sleep else 0.0),
                        run_id=run_id,
                        respect_stop=True,
                    )
            with self._lock:
                del_total = int(self._state.get('deleted_count') or 0)
            if unmet_conditions:
                done_msg = f"已完成 {sent} / {planned_total} 条消息发送 · {'；'.join(unmet_conditions)}"
            elif sent >= planned_total or not window_stop_notes:
                done_msg = f'已完成全部 {sent} 条消息发送'
            else:
                done_msg = f'已完成 {sent} / {planned_total} 条消息发送（部分时间段已到点结束）'
            if task.get('delete_after_enabled'):
                done_msg += f'（已安全删除 {del_total} 条）'
            next_loop = self._loop or asyncio.get_running_loop()
            with self._lock:
                self._finish_locked('completed', done_msg, cfg=self._safe_cfg())
                while not self._stop_requested and self._pending_queue:
                    next_task, next_trig = self._pending_queue.pop(0)
                    try:
                        self.start(
                            next_task,
                            self._safe_cfg(),
                            next_loop,
                            visible_ok=bool(next_task.get('show_browser', True)),
                            triggered_by_checkin=next_trig,
                            keep_queue=True,
                            use_saved_cursor=True,
                        )
                        break
                    except Exception as next_err:
                        log.warning('[群聊发言] 启动排队任务「%s」失败，跳过：%s', next_task.get('name') or next_task.get('chat'), next_err)
        except asyncio.CancelledError:
            with self._lock:
                self._pending_queue.clear()
                sent_now = int(self._state.get('sent_count') or 0)
                total = int(self._state.get('total_count') or 0)
                self._finish_locked('stopped', f'已手动停止（已完成 {sent_now} / {total} 条）', cfg=self._safe_cfg())
            return
        except RiskHaltError as err:
            reason = str(err)
            log.error('[群聊发言] 触发风控/限制熔断已停止：%s', reason)
            with self._lock:
                self._pending_queue.clear()
                self._append_log({'time': local_now(self._safe_cfg()).isoformat(timespec='seconds'), 'text': reason, 'ok': False, 'risk': True})
                self._finish_locked('halted_risk', f'风控/限制熔断已停止：{reason}', reason, cfg=self._safe_cfg())
        except Exception as err:
            reason = str(err)
            log.exception('[群聊发言] 任务异常终止：%s', reason)
            with self._lock:
                self._pending_queue.clear()
                self._append_log({'time': local_now(self._safe_cfg()).isoformat(timespec='seconds'), 'text': reason, 'ok': False})
                self._finish_locked('failed', f'执行异常已停止：{reason}', reason, cfg=self._safe_cfg())
