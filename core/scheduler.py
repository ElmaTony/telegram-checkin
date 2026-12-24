"""Persistent, once-per-calendar-day scheduling shared by GUI and headless CLI."""
import asyncio
import json
import logging
import threading
from datetime import datetime, time as dt_time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import BASE_DIR
from .config import validate_config
from .locks import FileLock
from .storage import atomic_write
from .timeutil import now

STATE_PATH = BASE_DIR / 'data' / 'schedule-state.json'
DEFAULTS = {'enabled': False, 'time': '09:00', 'timezone': 'Asia/Hong_Kong', 'headless': True, 'catch_up': True, 'accounts': []}
log = logging.getLogger('checkin')
_RUNTIME_CACHE_LOCK = threading.Lock()
_RUNTIME_CACHE = {'sig': None, 'data': None}


def _invalidate_runtime_cache():
    with _RUNTIME_CACHE_LOCK:
        _RUNTIME_CACHE['sig'] = None
        _RUNTIME_CACHE['data'] = None


def read_runtime():
    bak_path = STATE_PATH.with_suffix('.json.bak')
    if not STATE_PATH.exists() and not bak_path.exists():
        return {}
    sig = None
    try:
        if STATE_PATH.exists():
            st = STATE_PATH.stat()
            sig = (str(STATE_PATH), st.st_mtime_ns, st.st_size)
            with _RUNTIME_CACHE_LOCK:
                if _RUNTIME_CACHE['sig'] == sig and isinstance(_RUNTIME_CACHE['data'], dict):
                    return dict(_RUNTIME_CACHE['data'])
    except OSError:
        sig = None
    for path in (STATE_PATH, bak_path):
        if not path.exists():
            continue
        try:
            result = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(result, dict) or (result and (not isinstance(result.get('last_date'), str) or not isinstance(result.get('job_id'), str))):
                raise ValueError()
            if result:
                datetime.strptime(result['last_date'], '%Y-%m-%d')
            if path != STATE_PATH:
                log.warning('定时任务状态文件损坏，已使用最近有效备份')
            elif sig is not None:
                with _RUNTIME_CACHE_LOCK:
                    _RUNTIME_CACHE['sig'] = sig
                    _RUNTIME_CACHE['data'] = dict(result)
            return result
        except (OSError, ValueError):
            continue
    raise RuntimeError('定时任务状态无法读取，已停止自动执行；请保留文件并人工核对')


def write_runtime(value):
    data = json.dumps(value, ensure_ascii=False, indent=2)
    atomic_write(STATE_PATH, data)
    atomic_write(STATE_PATH.with_suffix('.json.bak'), data)
    _invalidate_runtime_cache()


def _schedule_options(cfg):
    raw = cfg.get('schedule') if isinstance(cfg, dict) else None
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def _target_time(current, tz, hhmm):
    hour, minute = map(int, hhmm.split(':'))
    return datetime.combine(current.date(), dt_time(hour, minute), tzinfo=tz)


def describe(cfg, current=None):
    options = _schedule_options(cfg)
    try:
        tz_name = options.get('timezone')
        hhmm = options.get('time')
        if not isinstance(tz_name, str) or not tz_name.strip():
            raise ValueError('timezone 必须是非空字符串')
        if not isinstance(hhmm, str) or not hhmm.strip():
            raise ValueError('time 必须是 HH:MM 字符串')
        runtime = read_runtime()
        tz = ZoneInfo(tz_name)
        current = (current or now(cfg)).astimezone(tz)
        target = _target_time(current, tz, hhmm)
        claimed = runtime.get('last_date', '') >= current.date().isoformat()
        delay_sec = (current.astimezone(timezone.utc) - target.astimezone(timezone.utc)).total_seconds()
        if claimed or (delay_sec >= 0 and not options['catch_up'] and delay_sec >= 60):
            target = datetime.combine(current.date() + timedelta(days=1), target.time(), tzinfo=tz)
        next_run = (current if target.astimezone(timezone.utc) < current.astimezone(timezone.utc) else target).isoformat(timespec='seconds') if options['enabled'] else None
        return {'settings': options, 'next_run': next_run, 'last_run': runtime, 'error': ''}
    except (ValueError, RuntimeError, KeyError, ZoneInfoNotFoundError, OSError, TypeError, AttributeError) as error:
        return {'settings': options, 'next_run': None, 'last_run': {}, 'error': str(error)}


def is_due(cfg, runtime, current):
    options = _schedule_options(cfg)
    if not options['enabled']:
        return False
    tz = ZoneInfo(options['timezone'])
    current = current.astimezone(tz)
    if runtime.get('last_date', '') >= current.date().isoformat():
        return False
    target = _target_time(current, tz, options['time'])
    delay = (current.astimezone(timezone.utc) - target.astimezone(timezone.utc)).total_seconds()
    return delay >= 0 and (options['catch_up'] or delay < 60)


def claim(cfg, job_id, current):
    runtime = read_runtime()
    if not is_due(cfg, runtime, current):
        return False
    options = _schedule_options(cfg)
    write_runtime({'last_date': current.astimezone(ZoneInfo(options['timezone'])).date().isoformat(),
                   'job_id': job_id, 'status': 'queued', 'started': current.isoformat(timespec='seconds'), 'error': ''})
    return True


def complete(job_id, status, error='', cfg=None):
    runtime = read_runtime()
    if runtime.get('job_id') == job_id:
        runtime.update(status=status, error=error)
        if status != 'running':
            runtime['ended'] = now(cfg).isoformat(timespec='seconds')
        write_runtime(runtime)


class DailyScheduler:
    def __init__(self, read_config, submit):
        self.read_config = read_config
        self.submit = submit
        self.active = False
        self.error = ''
        self._consec_errors = 0

    async def tick(self):
        try:
            cfg = self.read_config()
            error = validate_config(cfg)
            if error:
                raise ValueError(error)
            current = now(cfg)
            runtime = read_runtime()
            if is_due(cfg, runtime, current):
                # submit reserves GUI/CLI and durably claims before it can send.
                await self.submit(cfg, current)
            self.error = ''
            self._consec_errors = 0
        except (Exception, SystemExit) as error:
            message = str(error)
            if message != self.error:
                log.warning('定时任务：%s', message)
            self.error = message
            self._consec_errors += 1

    async def run(self):
        lock = FileLock(BASE_DIR / 'data' / 'locks' / 'scheduler.lock', busy_message='其他进程正在管理定时任务')
        try:
            while not lock.try_acquire():
                if self.error != '其他进程正在管理定时任务（等待自动接管）':
                    self.error = '其他进程正在管理定时任务（等待自动接管）'
                    log.info(self.error)
                await asyncio.sleep(5)
            self.active = True
            self.error = ''
            try:
                runtime = read_runtime()
                if runtime.get('status') in ('queued', 'running'):
                    try:
                        startup_cfg = self.read_config()
                    except (Exception, SystemExit):
                        startup_cfg = None
                    complete(runtime['job_id'], 'interrupted', '上次进程退出，今日自动任务不会重发；请核对已发送内容', cfg=startup_cfg)
            except (RuntimeError, OSError) as error:
                self.error = str(error)
            while True:
                await self.tick()
                wait_sec = 10 if self._consec_errors <= 1 else (30 if self._consec_errors == 2 else 60)
                await asyncio.sleep(wait_sec)
        finally:
            self.active = False
            lock.release()
