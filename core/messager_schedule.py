"""群聊发言时间窗、预约、最晚停止、ETA 估算与节奏发牌纯算法模块（由 core.messager 门面导出）。"""
import hashlib
import json
import math
import random
import re
from datetime import date, datetime, time as dt_time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import clean_title
from .timeutil import now as local_now

MIN_INTERVAL_SECONDS = 3
MAX_INTERVAL_SECONDS = 86400
DEFAULT_INTERVAL_MIN = 5
DEFAULT_INTERVAL_MAX = 15
DEFAULT_BATCH_SIZE = 10
MAX_BATCH_SIZE = 500
REST_MIN_FLOOR = 10
DEFAULT_REST_MIN = 300
DEFAULT_REST_MAX = 600
CHECKIN_BUFFER_MINUTES = 30
MAX_MESSAGE_LENGTH = 500
MAX_MESSAGES_POOL = 50000
RATE_LIMIT_WINDOW_SECONDS = 60.0
VALID_SCHEDULE_MODES = {'manual', 'once', 'daily'}
VALID_RESERVATION_MODES = {'manual', 'once', 'daily', 'weekly'}
WEEKDAY_LABELS = {1: '周一', 2: '周二', 3: '周三', 4: '周四', 5: '周五', 6: '周六', 7: '周日'}
MIN_DELETE_AFTER_SECONDS = 5
DEFAULT_DELETE_AFTER_SECONDS = 60
_HHMM_RE = re.compile(r'^(?:[01]\d|2[0-3]):[0-5]\d$')


def _safe_int(value, fallback):
    try:
        if isinstance(value, bool):
            return fallback
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _strict_int(val, label):
    if isinstance(val, bool):
        raise ValueError(f'{label} 必须是整数')
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        s = val.strip()
        if re.fullmatch(r'-?\d+', s):
            return int(s)
    if isinstance(val, float) and val.is_integer():
        return int(val)
    raise ValueError(f'{label} 必须是整数')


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


def iter_scheduled_windows(task, *, include_once=True, include_checkin_linked=False):
    """Yield enabled scheduled (daily or once) window dicts from either multi-window or legacy tasks."""
    if not isinstance(task, dict):
        return []
    win_enabled = task.get('windows_enabled')
    if win_enabled is None:
        win_enabled = (task.get('mode') == 'window')
    if not win_enabled:
        return []
    res_cfg = task.get('reservation')
    has_scheme_res = bool(isinstance(res_cfg, dict) and res_cfg.get('enabled'))
    auto_linked_daily = bool(include_checkin_linked and task.get('join_checkin') and not has_scheme_res)
    allowed = {'daily', 'once'} if include_once else {'daily'}
    raw_windows = task.get('windows')
    if isinstance(raw_windows, list) and raw_windows:
        out = []
        for idx, item in enumerate(raw_windows, 1):
            if not isinstance(item, dict):
                continue
            smode = _win_schedule_mode(item)
            if smode == 'manual' and auto_linked_daily and not item.get('auto_disabled'):
                smode = 'daily'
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
    smode = 'daily' if (task.get('daily_enabled') or auto_linked_daily) else ('once' if (include_once and task.get('once_enabled')) else 'manual')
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
            'stop_time': '',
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
    raw_stop_val = raw_res.get('stop_time')
    if raw_stop_val not in (None, '') and not isinstance(raw_stop_val, str):
        raise ValueError('每日最晚停止时间格式无效（HH:MM）')
    raw_stop = str(raw_stop_val or '').strip()
    if enabled:
        st = _parse_hhmm(raw_s, '预约开始时间')
        et = _parse_hhmm(raw_e, '预约结束时间')
        if st == et:
            raise ValueError('预约开始时间与结束时间不能相同')
        if raw_stop:
            stop_t = _parse_hhmm(raw_stop, '每日最晚停止时间')
            if stop_t == st:
                raise ValueError('每日最晚停止时间不能与预约开始时间相同')
            st_m = _hhmm_to_minutes(st)
            et_m = _hhmm_to_minutes(et)
            stop_m = _hhmm_to_minutes(stop_t)
            win_span = (et_m - st_m) % 1440
            stop_span = (stop_m - st_m) % 1440
            if stop_span < win_span:
                raise ValueError(f'每日最晚停止时间（{stop_t}）不能早于预约启动时间窗结束时间（{et}）')
        else:
            stop_t = ''
    else:
        st = raw_s if _HHMM_RE.fullmatch(raw_s) else '20:00'
        et = raw_e if _HHMM_RE.fullmatch(raw_e) else '20:30'
        if st == et:
            et = _minutes_to_hhmm(_hhmm_to_minutes(st) + 30)
        stop_t = raw_stop if _HHMM_RE.fullmatch(raw_stop) else ''

    weekdays = _parse_weekdays(raw_res.get('weekdays'))
    if enabled and smode == 'weekly' and not weekdays:
        raise ValueError('每周预约请至少选择一天（周一至周日）')
    if smode != 'weekly':
        weekdays = []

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
        'stop_time': stop_t,
        'weekdays': weekdays,
        'random_start': random_start,
    }
    if enabled and smode == 'once' and once_anchor:
        out['once_anchor_date'] = once_anchor
    return out


def resolve_task_stop_dt(stop_hhmm, ref_dt, *, anchor_date=None, anchor_start_hhmm='', tzinfo=None):
    """Resolve daily stop cutoff datetime from task-level stop_time (next occurrence or anchored cross-midnight)."""
    stop_str = str(stop_hhmm or '').strip()
    if not stop_str or not _HHMM_RE.fullmatch(stop_str):
        return None
    stop_h, stop_m = map(int, stop_str.split(':'))
    stop_t = dt_time(stop_h, stop_m)

    eff_tz = tzinfo
    if isinstance(ref_dt, datetime) and ref_dt.tzinfo is not None:
        eff_tz = ref_dt.tzinfo
    elif isinstance(anchor_date, datetime) and anchor_date.tzinfo is not None and eff_tz is None:
        eff_tz = anchor_date.tzinfo

    anchor_d = None
    if anchor_date is not None:
        if isinstance(anchor_date, datetime):
            anchor_d = anchor_date.date()
        elif isinstance(anchor_date, date):
            anchor_d = anchor_date
        else:
            raw_s = str(anchor_date or '').strip()[:10]
            if re.fullmatch(r'\d{4}-\d{2}-\d{2}', raw_s):
                anchor_d = datetime.strptime(raw_s, '%Y-%m-%d').date()

    start_str = str(anchor_start_hhmm or '').strip()
    if anchor_d is not None and start_str and _HHMM_RE.fullmatch(start_str):
        stop_d = anchor_d + timedelta(days=1) if _hhmm_to_minutes(stop_str) < _hhmm_to_minutes(start_str) else anchor_d
        return datetime.combine(stop_d, stop_t, tzinfo=eff_tz)

    if isinstance(ref_dt, datetime):
        base_dt = ref_dt
    elif anchor_d is not None:
        base_dt = datetime.combine(anchor_d, dt_time(0, 0), tzinfo=eff_tz)
    else:
        return None
    cand_dt = datetime.combine(base_dt.date(), stop_t, tzinfo=eff_tz)
    if cand_dt <= base_dt:
        cand_dt = cand_dt + timedelta(days=1)
    return cand_dt


def resolve_reservation_stop_dt(res_cfg, anchor_date_or_dt, tzinfo=None):
    """Resolve scheme reservation daily stop cutoff datetime for the given anchor date/datetime."""
    if not isinstance(res_cfg, dict):
        return None
    stop_hhmm = str(res_cfg.get('stop_time') or '').strip()
    if not stop_hhmm or not _HHMM_RE.fullmatch(stop_hhmm):
        return None
    if isinstance(anchor_date_or_dt, datetime):
        anchor_d = anchor_date_or_dt.date()
        eff_tz = anchor_date_or_dt.tzinfo or tzinfo
    elif isinstance(anchor_date_or_dt, date):
        anchor_d = anchor_date_or_dt
        eff_tz = tzinfo
    else:
        raw_s = str(anchor_date_or_dt or '').strip()[:10]
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', raw_s):
            return None
        anchor_d = datetime.strptime(raw_s, '%Y-%m-%d').date()
        eff_tz = tzinfo
    stop_h, stop_m = map(int, stop_hhmm.split(':'))
    stop_d = anchor_d
    start_hhmm = str(res_cfg.get('start_time') or '').strip()
    if _HHMM_RE.fullmatch(start_hhmm) and _hhmm_to_minutes(stop_hhmm) < _hhmm_to_minutes(start_hhmm):
        stop_d = anchor_d + timedelta(days=1)
    return datetime.combine(stop_d, dt_time(stop_h, stop_m), tzinfo=eff_tz)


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

    claimed = str(claimed_date or '').strip()
    if smode == 'once':
        once_anchor = str(res.get('once_anchor_date') or '').strip()
        if once_anchor:
            try:
                anchor_d = datetime.strptime(once_anchor, '%Y-%m-%d').date()
                a_s, s_dt, e_dt, t_dt, act, due = _build_for_anchor(anchor_d)
                already_done = bool(claimed and claimed >= a_s)
                expired = bool(now_dt >= e_dt or already_done)
                return a_s, s_dt, e_dt, t_dt, (False if already_done else act), (False if already_done else due), expired
            except ValueError:
                pass
        for offset in (-1, 0, 1):
            anchor_d = now_dt.date() + timedelta(days=offset)
            a_s, s_dt, e_dt, t_dt, act, due = _build_for_anchor(anchor_d)
            if claimed and claimed >= a_s:
                continue
            if act:
                return a_s, s_dt, e_dt, t_dt, True, due, False
        for offset in (0, 1):
            anchor_d = now_dt.date() + timedelta(days=offset)
            a_s, s_dt, e_dt, t_dt, act, due = _build_for_anchor(anchor_d)
            if claimed and claimed >= a_s:
                continue
            if s_dt > now_dt:
                return a_s, s_dt, e_dt, t_dt, False, False, False
        a_s, s_dt, e_dt, t_dt, _, _ = _build_for_anchor(now_dt.date())
        return a_s, s_dt, e_dt, t_dt, False, False, True

    allowed_days = set(range(1, 8)) if smode == 'daily' else set(int(d) for d in (res.get('weekdays') or []) if 1 <= int(d) <= 7)
    if not allowed_days:
        raise ValueError('每周预约缺少星期配置')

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


def _max_messages_for_duration(win_sec, min_gap, max_per_minute=0):
    """Compute max feasible messages inside a duration under both min gap and 60s rate limit."""
    eff_sec = max(0.0, float(win_sec))
    eff_gap = max(float(MIN_INTERVAL_SECONDS), float(min_gap))
    max_by_gap = int(eff_sec // eff_gap) + 1
    mpm = _safe_int(max_per_minute, 0)
    if mpm > 0:
        windows_slots = max(1, math.ceil(max(0.0, eff_sec - 0.05) / RATE_LIMIT_WINDOW_SECONDS))
        return min(max_by_gap, windows_slots * mpm)
    return max_by_gap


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
    if batch == 1:
        rest_every = max(0, _safe_int((task or {}).get('rest_every'), 0))
        batches = cnt
        intra_gaps = max(0, cnt - 1)
        inter_breaks = max(0, (cnt - 1) // rest_every) if rest_every > 0 else 0
    else:
        batches = math.ceil(cnt / batch)
        intra_gaps = max(0, cnt - batches)
        inter_breaks = max(0, batches - 1)
    overhead = batches * 6.0 + cnt * 2.5
    base_est = intra_gaps * avg_msg + inter_breaks * avg_rest + overhead
    mpm = _safe_int((task or {}).get('max_per_minute'), 0)
    if mpm > 0 and cnt > mpm:
        full_cycles = (cnt - 1) // mpm
        tail_count = (cnt - 1) % mpm
        rate_floor = full_cycles * RATE_LIMIT_WINDOW_SECONDS + tail_count * avg_msg + overhead
        base_est = max(base_est, rate_floor)
    return round(base_est, 1)


def estimate_scheme_completion(task, start_dt=None, *, cfg=None, next_reservation=None, roll_ended_windows=False, now_fn=local_now):
    """Estimate total duration, send completion time, and final completion time (including auto-delete) for a task."""
    if not isinstance(task, dict):
        return None
    ref_now = now_fn(cfg)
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
            if roll_ended_windows:
                w_start += timedelta(days=1)
                w_end += timedelta(days=1)
            else:
                continue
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


def compute_upcoming_reservations(tasks, runtime_state=None, now_dt=None, cfg=None, *, now_fn=local_now):
    """Build sorted list of active or upcoming whole-scheme reservations and independent scheduled sub-windows."""
    cur_dt = now_dt or now_fn(cfg)
    daily_runs = (runtime_state or {}).get('daily_runs') if isinstance(runtime_state, dict) else {}
    daily_runs = daily_runs if isinstance(daily_runs, dict) else {}
    out = []
    for raw_t in tasks or []:
        if not isinstance(raw_t, dict):
            continue
        tid = str(raw_t.get('id') or '')
        tname = clean_title(raw_t.get('name') or '') or clean_title(raw_t.get('title') or '') or str(raw_t.get('chat') or '')
        target_name = clean_title(raw_t.get('title') or '') or str(raw_t.get('chat') or '')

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
                    now_fn=now_fn,
                )
                sec_until_start = 0 if is_active_now else max(0, int(round((start_dt - cur_dt).total_seconds())))
                sec_until_trigger = max(0, int(round((trigger_dt - cur_dt).total_seconds()))) if trigger_dt > cur_dt else 0
                sec_until_end = max(0, int(round((end_dt - cur_dt).total_seconds())))
                eff_stop_t = str(raw_t.get('stop_time') or res_cfg.get('stop_time') or '').strip()
                stop_dt = resolve_reservation_stop_dt({**res_cfg, 'stop_time': eff_stop_t}, start_dt)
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
                    'stop_time': eff_stop_t,
                    'stop_at': stop_dt.isoformat(timespec='seconds') if stop_dt else '',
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

        sched_wins = iter_scheduled_windows(raw_t, include_once=True, include_checkin_linked=not (isinstance(res_cfg, dict) and res_cfg.get('enabled')))
        for win in sched_wins:
            try:
                anchor_date, start_dt, end_dt, is_active_now = resolve_next_window_anchor(win, cur_dt)
            except ValueError:
                continue
            smode = win.get('schedule_mode') or ('daily' if win.get('daily_enabled') else 'once')
            run_key = f"{tid}::{win['id']}"
            claimed = daily_runs.get(run_key) or (daily_runs.get(tid) if len(sched_wins) == 1 else None) or {}
            claimed_date = str(claimed.get('last_date') or '') if isinstance(claimed, dict) else ''
            expired = bool(smode == 'once' and (cur_dt >= end_dt or claimed_date >= anchor_date))
            if expired:
                is_active_now = False
            if smode == 'daily' and claimed_date >= anchor_date:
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


def checkin_buffer_wait_seconds(cfg, now_dt=None, *, triggered_by_checkin=False, base_dir=None, now_fn=local_now):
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
    cur = (now_dt or now_fn(cfg)).astimezone(tz)
    ch, cm = map(int, info['time'].split(':'))
    buf = float(CHECKIN_BUFFER_MINUTES * 60)
    for offset in (-1, 0, 1):
        target = datetime.combine(cur.date() + timedelta(days=offset), dt_time(ch, cm), tzinfo=tz)
        delta = cur.timestamp() - target.timestamp()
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


def _elapsed_sec(later_dt, earlier_dt):
    """Compute physical elapsed seconds across DST boundaries."""
    if later_dt.tzinfo is not None and earlier_dt.tzinfo is not None:
        return later_dt.timestamp() - earlier_dt.timestamp()
    return (later_dt - earlier_dt).total_seconds()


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
    avg_msg = (lo + hi) / 2.0

    if batch_size > 1 and is_batch_boundary:
        desired = max(lo, float(REST_MIN_FLOOR), _rest_duration())
        if rem_batches > 1:
            avail_for_rests = max(rem_batches * lo, rem_sec - intra_count * avg_msg)
            spread = (avail_for_rests / (rem_batches + 0.25)) * rng.uniform(0.85, 1.15)
            target_rest = desired if spread >= desired else max(lo, spread)
        else:
            target_rest = desired
        return round(max(lo, min(max_this_rest, target_rest)), 2), 'rest_break'

    rest_every = _safe_int(task.get('rest_every'), 0)
    if rest_every > 0 and sent_count > 0 and sent_count % rest_every == 0:
        desired = max(lo, float(REST_MIN_FLOOR), _rest_duration())
        return round(max(lo, min(max_this_rest, desired)), 2), 'rest_break'

    avail_for_rests = max(rem_batches * lo, rem_sec - intra_count * avg_msg)
    base_rest = avail_for_rests / (rem_batches + 0.25)
    jittered = base_rest * rng.uniform(0.75, 1.25)
    delay = max(lo, min(max_this_rest, jittered))
    return round(delay, 2), 'window'
