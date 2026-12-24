"""Tests for group chat messager batch pacing, daily windows, 30-min check-in separation and risk breakers."""
import asyncio
import copy
import io
import json
import random
import re
import tempfile
import threading
import time
import unittest
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import gui
from core import config, history as history_mod, log as log_mod, messager, migration, runner, state
from tests import auth_helpers
from web_engine import AccountFrozenError, ChatRestrictedError, LoginRequiredError, ProxyConnectivityError


CFG_BASE = {
    'schedule': {'enabled': False, 'time': '09:00', 'timezone': 'Asia/Hong_Kong'},
    'accounts': [
        {
            'name': 'TesterA',
            'groups': [
                {'chat': '-100101', 'title': 'Demo Group', 'method': 'text', 'message': '签到'},
                {'chat': '-100102', 'title': 'Demo Forum', 'is_forum': True, 'topic': 'Chat', 'topic_id': '42', 'method': 'text', 'message': '签到'},
            ],
        },
        {
            'name': 'TesterB',
            'groups': [{'chat': '-100201', 'title': 'Another Group', 'method': 'text', 'message': '签到'}],
        },
    ],
}


def _valid_task(**overrides):
    base = {
        'id': 'preset1',
        'name': 'Daily Chat',
        'account': 'TesterA',
        'chat': '-100101',
        'title': 'Demo Group',
        'folder': '',
        'is_forum': False,
        'topic': '',
        'topic_id': '',
        'messages': ['早上好', '大家今天忙吗', '欢迎交流'],
        'order': 'random',
        'mode': 'interval',
        'total_count': 3,
        'interval_min_seconds': 5,
        'interval_max_seconds': 15,
        'batch_size': 10,
        'rest_min_seconds': 300,
        'rest_max_seconds': 600,
        'start_time': '20:00',
        'end_time': '22:00',
        'daily_enabled': False,
        'show_browser': False,
    }
    base.update(overrides)
    return base


class MessagerValidationTests(unittest.TestCase):
    def test_validates_fast_intervals_batches_high_caps_and_no_daily_limit_block(self):
        for bad in (0, 1, 2, -5):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, '3 秒'):
                messager.validate_messager_task(_valid_task(interval_min_seconds=bad, interval_max_seconds=15), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '不能小于最小间隔'):
            messager.validate_messager_task(_valid_task(interval_min_seconds=20, interval_max_seconds=10), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '1 到 500'):
            messager.validate_messager_task(_valid_task(batch_size=501), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '非空发言内容'):
            messager.validate_messager_task(_valid_task(messages='  \n  '), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '500 字'):
            messager.validate_messager_task(_valid_task(messages=['a' * 501]), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '1 到 5000'):
            messager.validate_messager_task(_valid_task(total_count=5001), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '50000 条'):
            messager.validate_messager_task(_valid_task(messages=[f'msg-{i}' for i in range(50001)]), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '话题'):
            messager.validate_messager_task(_valid_task(is_forum=True, topic='', topic_id=''), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '批间休息最短时长'):
            messager.validate_messager_task(_valid_task(rest_min_seconds=5), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '批间休息最长时长'):
            messager.validate_messager_task(_valid_task(rest_min_seconds=300, rest_max_seconds=200), CFG_BASE)

        # Up to 5000 messages, 500 batch_size, 5000 corpus pool, and join_checkin are accepted cleanly.
        task, _ = messager.validate_messager_task(
            _valid_task(
                total_count=5000, batch_size=500, daily_limit=50, join_checkin=True,
                messages=[f'第{i}条交流文案内容' for i in range(2500)],
            ),
            CFG_BASE,
        )
        self.assertEqual(task['total_count'], 5000)
        self.assertEqual(task['batch_size'], 500)
        self.assertTrue(task['join_checkin'])
        self.assertEqual(len(task['messages']), 2500)
        self.assertNotIn('daily_limit', task)

        # Fast 3-second minimum works cleanly and PUA glyphs in topic are stripped
        task_fast, _ = messager.validate_messager_task(
            _valid_task(interval_min_seconds=3, interval_max_seconds=8, is_forum=True, topic='\ue000示例话题\u200b', topic_id='42'),
            CFG_BASE,
        )
        self.assertEqual(task_fast['interval_min_seconds'], 3)
        self.assertEqual(task_fast['topic'], '示例话题')

    def test_30_minute_separation_with_checkin_schedule(self):
        self.assertEqual(messager.window_checkin_gap_minutes('20:00', '22:00', '20:30'), 0)
        self.assertEqual(messager.window_checkin_gap_minutes('20:00', '22:00', '19:30'), 30)
        self.assertEqual(messager.window_checkin_gap_minutes('20:00', '22:00', '19:31'), 29)
        self.assertEqual(messager.window_checkin_gap_minutes('20:00', '22:00', '22:29'), 29)
        self.assertEqual(messager.window_checkin_gap_minutes('20:00', '22:00', '22:30'), 30)
        # Cross-midnight distance check
        self.assertEqual(messager.window_checkin_gap_minutes('23:00', '00:10', '00:39'), 29)
        self.assertEqual(messager.window_checkin_gap_minutes('23:00', '00:10', '00:40'), 30)

        cfg_on = copy.deepcopy(CFG_BASE)
        cfg_on['schedule']['enabled'] = True
        cfg_on['schedule']['time'] = '09:00'

        for start, end in (('08:31', '11:00'), ('07:00', '08:31'), ('08:50', '09:10'), ('09:29', '12:00')):
            with self.subTest(start=start, end=end), self.assertRaisesRegex(ValueError, '至少间隔 30 分钟'):
                messager.validate_messager_task(_valid_task(mode='window', start_time=start, end_time=end), cfg_on)

        # Boundary >= 30 minutes passes
        for start, end in (('06:00', '08:30'), ('09:30', '12:00')):
            task_ok, _ = messager.validate_messager_task(_valid_task(mode='window', start_time=start, end_time=end), cfg_on)
            self.assertEqual(task_ok['start_time'], start)

        # Buffer check blocks interval start within +-30 min of scheduled check-in time
        tz = ZoneInfo('Asia/Hong_Kong')
        self.assertGreater(messager.checkin_buffer_wait_seconds(cfg_on, datetime(2026, 12, 1, 8, 30, 0, tzinfo=tz)), 0)
        self.assertGreater(messager.checkin_buffer_wait_seconds(cfg_on, datetime(2026, 12, 1, 9, 29, 59, tzinfo=tz)), 0)
        self.assertEqual(messager.checkin_buffer_wait_seconds(cfg_on, datetime(2026, 12, 1, 9, 30, 0, tzinfo=tz)), 0.0)
        with self.assertRaisesRegex(ValueError, '30 分钟保护期'):
            messager.validate_messager_task(
                _valid_task(mode='interval'),
                cfg_on,
                now_dt=datetime(2026, 12, 1, 8, 45, 0, tzinfo=tz),
                for_start=True,
            )

    def test_window_capacity_and_cross_midnight_calculation(self):
        # 09:00-09:05 = 300s at 5s min interval => max 61 messages
        task, _ = messager.validate_messager_task(
            _valid_task(mode='window', start_time='09:00', end_time='09:05', total_count=61, interval_min_seconds=5, interval_max_seconds=10),
            CFG_BASE,
        )
        self.assertEqual(task['total_count'], 61)
        with self.assertRaisesRegex(ValueError, '最多可发送 61 条'):
            messager.validate_messager_task(
                _valid_task(mode='window', start_time='09:00', end_time='09:05', total_count=62, interval_min_seconds=5, interval_max_seconds=10),
                CFG_BASE,
            )

        tz = ZoneInfo('Asia/Hong_Kong')
        now_dt = datetime(2026, 12, 1, 9, 4, 0, tzinfo=tz)  # 60s left -> smoothly capped to 13 at 5s
        task_cap, bounds_cap = messager.validate_messager_task(
            _valid_task(mode='window', start_time='09:00', end_time='09:05', total_count=14, interval_min_seconds=5, interval_max_seconds=10),
            CFG_BASE,
            now_dt=now_dt,
            for_start=True,
        )
        self.assertEqual(task_cap['total_count'], 14)
        self.assertEqual([s['count'] for s in bounds_cap['segments']], [13])

        # Fewer than 5s remaining in single active window still rejects cleanly
        with self.assertRaisesRegex(ValueError, '结束|剩余时间'):
            messager.validate_messager_task(
                _valid_task(mode='window', start_time='09:00', end_time='09:05', total_count=14, interval_min_seconds=5, interval_max_seconds=10),
                CFG_BASE,
                now_dt=datetime(2026, 12, 1, 9, 4, 58, tzinfo=tz),
                for_start=True,
            )

        # ignore_windows=True runs full total_count immediately even when all daily windows have ended today
        ended_dt = datetime(2026, 12, 1, 20, 0, 0, tzinfo=tz)
        ended_task = _valid_task(
            total_count=20,
            windows_enabled=True,
            windows=[{'id': 'w_ended', 'start_time': '09:00', 'end_time': '10:00', 'count': 20, 'daily_enabled': True}],
        )
        with self.assertRaisesRegex(ValueError, '已结束'):
            messager.validate_messager_task(ended_task, CFG_BASE, now_dt=ended_dt, for_start=True)
        ok_ignored, bounds_ignored = messager.validate_messager_task(
            ended_task, CFG_BASE, now_dt=ended_dt, for_start=True, ignore_windows=True,
        )
        self.assertEqual(ok_ignored['total_count'], 20)
        self.assertEqual(len(bounds_ignored['segments']), 1)
        self.assertEqual(bounds_ignored['segments'][0]['kind'], 'immediate')
        self.assertEqual(bounds_ignored['segments'][0]['count'], 20)

        # Cross-midnight anchor consistency: 23:30 on Dec 1 and 00:30 on Dec 2 share anchor 2026-12-01
        a1, _, e1 = messager.active_window_for_now('23:00', '01:00', datetime(2026, 12, 1, 23, 30, 0, tzinfo=tz))
        a2, _, e2 = messager.active_window_for_now('23:00', '01:00', datetime(2026, 12, 2, 0, 30, 0, tzinfo=tz))
        self.assertEqual(a1, '2026-12-01')
        self.assertEqual(a2, '2026-12-01')
        self.assertEqual(e1, datetime(2026, 12, 2, 1, 0, 0, tzinfo=tz))
        self.assertEqual(e2, datetime(2026, 12, 2, 1, 0, 0, tzinfo=tz))

    def test_shuffle_bag_never_repeats_adjacent_when_multiple_unique_messages(self):
        deck = messager.MessageDeck(['句一', '句二', '句三'], order='random', rng=random.Random(42))
        history = [deck.next() for _ in range(30)]
        self.assertEqual(set(history), {'句一', '句二', '句三'})
        for a, b in zip(history, history[1:]):
            self.assertNotEqual(a, b)

    def test_compute_next_delay_batch_rest_and_window_spreading(self):
        rng = random.Random(7)
        # Equal interval still produces >= 5s positive jitter
        t_eq = _valid_task(interval_min_seconds=5, interval_max_seconds=5, total_count=5, batch_size=1)
        delay_eq, tag = messager.compute_next_delay(t_eq, 1, 1000.0, rng=rng)
        self.assertEqual(tag, 'interval')
        self.assertGreaterEqual(delay_eq, 5.0)
        self.assertLessEqual(delay_eq, 7.0)

        # Batch of 2 with intra-batch 5-12s and inter-batch rest 300-600s
        t_batch = _valid_task(interval_min_seconds=5, interval_max_seconds=12, total_count=5, batch_size=2, rest_min_seconds=300, rest_max_seconds=600)
        d1, tag1 = messager.compute_next_delay(t_batch, 1, 1000.0, rng=rng)
        d2, tag2 = messager.compute_next_delay(t_batch, 2, 1010.0, rng=rng)
        self.assertEqual(tag1, 'interval')
        self.assertTrue(5.0 <= d1 <= 12.0)
        self.assertEqual(tag2, 'rest_break')
        self.assertTrue(300.0 <= d2 <= 600.0)

        # Window mode stops cleanly if < interval_min left
        t_win = _valid_task(mode='window', total_count=4, interval_min_seconds=10, interval_max_seconds=20, batch_size=1)
        d_ok, w_tag = messager.compute_next_delay(t_win, 1, 1000.0, window_end_ts=1300.0, rng=rng)
        self.assertEqual(w_tag, 'window')
        self.assertGreaterEqual(d_ok, 10.0)
        d_stop, stop_reason = messager.compute_next_delay(t_win, 1, 1295.0, window_end_ts=1300.0, rng=rng)
        self.assertIsNone(d_stop)
        self.assertIn('10 秒', stop_reason)

        # Multi-batch within a time window uses rest_min..rest_max and safely caps near window end
        t_win_batch = _valid_task(
            windows_enabled=True, total_count=6, batch_size=2,
            interval_min_seconds=5, interval_max_seconds=10,
            rest_min_seconds=120, rest_max_seconds=180,
        )
        w_rest, r_tag = messager.compute_next_delay(t_win_batch, 2, 1000.0, window_end_ts=3000.0, rng=rng, segment_total=6)
        self.assertEqual(r_tag, 'rest_break')
        self.assertTrue(120.0 <= w_rest <= 180.0)
        w_tight, tight_tag = messager.compute_next_delay(t_win_batch, 2, 1000.0, window_end_ts=1040.0, rng=rng, segment_total=6)
        self.assertEqual(tight_tag, 'rest_break')
        self.assertTrue(5.0 <= w_tight <= 25.0)

    def test_multi_window_validation_overlap_sum_and_checkin_conflict(self):
        cfg_on = copy.deepcopy(CFG_BASE)
        cfg_on['schedule']['enabled'] = True
        cfg_on['schedule']['time'] = '09:00'

        # Valid multi-window configuration with immediate remainder (5 + 6 = 11 <= 15)
        task_ok, bounds = messager.validate_messager_task(
            _valid_task(
                total_count=15,
                windows_enabled=True,
                windows=[
                    {'id': 'w1', 'start_time': '10:00', 'end_time': '11:00', 'count': 5, 'daily_enabled': True},
                    {'id': 'w2', 'start_time': '22:00', 'end_time': '01:00', 'count': 6, 'daily_enabled': False},
                ],
            ),
            cfg_on,
            now_dt=datetime(2026, 12, 2, 8, 0, 0, tzinfo=ZoneInfo('Asia/Hong_Kong')),
            for_start=True,
        )
        self.assertTrue(task_ok['windows_enabled'])
        self.assertTrue(task_ok['daily_enabled'])
        self.assertEqual([seg['kind'] for seg in bounds['segments']], ['immediate', 'window', 'window'])
        self.assertEqual([seg['count'] for seg in bounds['segments']], [4, 5, 6])

        # Sum of window counts > total_count is rejected
        with self.assertRaisesRegex(ValueError, '不能超过按分批间隔定量发送的计划总条数'):
            messager.validate_messager_task(
                _valid_task(
                    total_count=10,
                    windows_enabled=True,
                    windows=[
                        {'id': 'w1', 'start_time': '10:00', 'end_time': '11:00', 'count': 6, 'daily_enabled': False},
                        {'id': 'w2', 'start_time': '14:00', 'end_time': '15:00', 'count': 6, 'daily_enabled': False},
                    ],
                ),
                cfg_on,
            )

        # Overlapping windows (including cross-midnight) are rejected
        with self.assertRaisesRegex(ValueError, '存在重叠'):
            messager.validate_messager_task(
                _valid_task(
                    total_count=10,
                    windows_enabled=True,
                    windows=[
                        {'id': 'w1', 'start_time': '23:00', 'end_time': '01:30', 'count': 4, 'daily_enabled': False},
                        {'id': 'w2', 'start_time': '01:00', 'end_time': '02:00', 'count': 4, 'daily_enabled': False},
                    ],
                ),
                cfg_on,
            )

        # Second window conflicting with check-in 30-min buffer is rejected
        with self.assertRaisesRegex(ValueError, '至少间隔 30 分钟'):
            messager.validate_messager_task(
                _valid_task(
                    total_count=10,
                    windows_enabled=True,
                    windows=[
                        {'id': 'w1', 'start_time': '10:00', 'end_time': '11:00', 'count': 4, 'daily_enabled': True},
                        {'id': 'w2', 'start_time': '08:15', 'end_time': '08:45', 'count': 4, 'daily_enabled': True},
                    ],
                ),
                cfg_on,
            )

        # Disabled windows_enabled keeps draft safely without blocking check-in schedule
        draft_off, _ = messager.validate_messager_task(
            _valid_task(
                total_count=10,
                windows_enabled=False,
                windows=[{'id': 'w1', 'start_time': '08:45', 'end_time': '09:15', 'count': 5, 'daily_enabled': True}],
            ),
            cfg_on,
        )
        self.assertFalse(draft_off['windows_enabled'])
        self.assertFalse(draft_off['daily_enabled'])
        self.assertEqual(messager.iter_daily_windows(draft_off), [])

    def test_validates_delete_after_settings(self):
        for bad in (0, 1, 4, -3, 86401):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, '发送后删除保留秒数'):
                messager.validate_messager_task(
                    _valid_task(delete_after_enabled=True, delete_after_seconds=bad),
                    CFG_BASE,
                )
        for sec in (5, 60, 86400):
            with self.subTest(sec=sec):
                ok_task, _ = messager.validate_messager_task(
                    _valid_task(delete_after_enabled=True, delete_after_seconds=sec),
                    CFG_BASE,
                )
                self.assertTrue(ok_task['delete_after_enabled'])
                self.assertEqual(ok_task['delete_after_seconds'], sec)
        disabled_task, _ = messager.validate_messager_task(
            _valid_task(delete_after_enabled=False, delete_after_seconds=2),
            CFG_BASE,
        )
        self.assertFalse(disabled_task['delete_after_enabled'])
        self.assertEqual(disabled_task['delete_after_seconds'], 5)


class FakeEngine:
    def __init__(self, script):
        self.script = script
        self.last_sent_mids = set()
        self.last_draft_warning = None
        self._last_send_confirmed_by_reply = False
        self.closed = False

    async def launch(self):
        self.script['events'].append('launch')

    async def is_logged_in(self):
        self.script['events'].append('is_logged_in')
        return self.script.get('logged_in', True)

    async def ensure_login(self):
        self.script['events'].append('ensure_login')

    async def open_chat(self, chat, title=None, topic=None, folder=None, topic_id=None, require_composer=True):
        self.script['calls'].append({'chat': chat, 'topic': topic, 'topic_id': topic_id, 'require_composer': require_composer})
        exc_seq = self.script.get('open_exc_seq')
        if exc_seq:
            exc = exc_seq.pop(0)
            if exc is not None:
                raise exc()
        exc = self.script.get('open_exc')
        if exc:
            raise exc()

    async def assert_destination(self, *, require_composer=True):
        return True

    async def _scroll_chat_bottom(self):
        self.script['events'].append('scroll')
        exc = self.script.get('scroll_exc')
        if exc:
            raise exc()

    async def detect_send_restriction(self, *, since_ts=None, check_popups=False):
        if since_ts is None:
            seq = self.script.get('pre_risk_seq')
            if seq:
                return seq.pop(0)
            return self.script.get('pre_risk')
        seq = self.script.get('post_risk_seq')
        if seq:
            return seq.pop(0)
        return self.script.get('post_risk')

    async def _composer_text(self):
        return str(self.script.get('composer_text', ''))

    async def snapshot_incoming(self, mode='reply_only', scroll=True):
        self.script['events'].append(('snapshot', mode))
        return {'peer': '-100101', 'cutoff': time.time(), 'seen': []}

    @asynccontextmanager
    async def preserve_draft(self):
        self.script['events'].append('draft_enter')
        try:
            yield
        finally:
            if self.script.get('draft_warning'):
                self.last_draft_warning = self.script['draft_warning']
            self.script['events'].append('draft_exit')

    async def send_text(self, text):
        self.script['sent'].append(text)
        err_seq = self.script.get('send_exc_seq')
        if err_seq:
            err = err_seq.pop(0)
            if err is not None:
                raise err()
        err = self.script.get('send_exc')
        if err:
            raise err()
        if self.script.get('temp_mid_only'):
            self.last_sent_mids.add('901.0001')
        else:
            self.last_sent_mids.add(str(900 + len(self.script['sent'])))

    async def delete_own_message(self, mid, expected_text, *, sent_ts=None, allow_hash_jump=True):
        self.script.setdefault('deleted', []).append({
            'mid': str(mid),
            'text': expected_text,
            'allow_hash_jump': bool(allow_hash_jump),
        })
        handler = self.script.get('delete_handler')
        if handler:
            return handler(mid, expected_text, allow_hash_jump)
        return {'ok': True, 'status': 'deleted', 'reason': ''}

    async def close(self):
        self.closed = True
        self.script['events'].append('close')


class MessagerServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='messager-test-')
        self.root = Path(self._tmp.name)
        (self.root / 'data' / 'locks').mkdir(parents=True)
        (self.root / 'history').mkdir()
        (self.root / 'logs').mkdir()
        self.cfg = copy.deepcopy(CFG_BASE)
        self.busy = False
        self.patchers = [
            patch.object(config, 'BASE_DIR', self.root),
            patch.object(config, 'CONFIG_PATH', self.root / 'config.yaml'),
            patch.object(state, 'STATE_PATH', self.root / 'state.json'),
            patch.object(history_mod, 'HISTORY_DIR', self.root / 'history'),
            patch.object(log_mod, 'LOG_PATH', self.root / 'logs' / 'checkin.log'),
            patch.object(runner, 'BASE_DIR', self.root),
            patch.object(messager, 'BASE_DIR', self.root),
            patch.object(messager, 'TASKS_PATH', self.root / 'data' / 'messager.json'),
            patch.object(messager, 'STATE_PATH', self.root / 'data' / 'messager-state.json'),
        ]
        for p in self.patchers:
            p.start()
        pk_patch = auth_helpers.public_key_patcher()
        pk_patch.start()
        self.patchers.append(pk_patch)
        auth_helpers.grant_test_messager_auth(self.root, ['TesterA', 'TesterB'])
        config.save_config(self.cfg)

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self._tmp.cleanup()

    async def test_batch_reuses_single_browser_session_and_rests_between_batches(self):
        # 1) batch_size=3, total_count=3 -> single browser launch & single draft_enter/exit
        script = {'calls': [], 'sent': [], 'events': []}
        delays = []

        async def fast_sleep(sec):
            delays.append(sec)
            await asyncio.sleep(0)

        svc = messager.MessagerService(
            lambda: self.cfg,
            lambda: self.busy,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script),
            sleep_fn=fast_sleep,
            post_send_settle=0.0,
            rng=random.Random(1),
        )
        run_id = svc.start(
            _valid_task(total_count=3, batch_size=3, order='sequential', interval_min_seconds=5, interval_max_seconds=12),
            self.cfg, asyncio.get_running_loop(), visible_ok=False,
        )
        self.assertTrue(run_id)
        for _ in range(100):
            if not svc.active:
                break
            await asyncio.sleep(0.01)
        summary = svc.summary()
        self.assertEqual(summary['status'], 'completed')
        self.assertEqual(summary['sent_count'], 3)
        self.assertEqual(script['sent'], ['早上好', '大家今天忙吗', '欢迎交流'])
        self.assertEqual(len(delays), 2)
        self.assertTrue(all(5.0 <= d <= 12.0 for d in delays))
        self.assertEqual(script['events'].count('launch'), 1)
        self.assertEqual(script['events'].count('draft_enter'), 1)
        self.assertEqual(script['events'].count('draft_exit'), 1)
        self.assertEqual(script['events'].count('close'), 1)
        self.assertEqual(list((self.root / 'history').glob('*.csv')), [])

        # 2) batch_size=2, total_count=3, rest=300..400 -> 2 browser sessions separated by inter-batch rest
        script2 = {'calls': [], 'sent': [], 'events': []}
        delays2 = []

        async def fast_sleep2(sec):
            delays2.append(sec)
            await asyncio.sleep(0)

        svc2 = messager.MessagerService(
            lambda: self.cfg,
            lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script2),
            sleep_fn=fast_sleep2,
            post_send_settle=0.0,
            rng=random.Random(2),
        )
        svc2.start(
            _valid_task(account='TesterB', chat='-100201', total_count=3, batch_size=2, interval_min_seconds=6, interval_max_seconds=10, rest_min_seconds=300, rest_max_seconds=400),
            self.cfg, asyncio.get_running_loop(), visible_ok=False,
        )
        for _ in range(100):
            if not svc2.active:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc2.summary()['status'], 'completed')
        self.assertEqual(svc2.summary()['sent_count'], 3)
        self.assertEqual(script2['events'].count('launch'), 2)
        self.assertEqual(script2['events'].count('draft_exit'), 2)
        self.assertEqual(len(delays2), 2)
        self.assertTrue(6.0 <= delays2[0] <= 10.0)
        self.assertTrue(300.0 <= delays2[1] <= 400.0)

    async def test_circuit_breaker_halts_on_official_risk_restriction_and_draft_warning(self):
        async def fast_sleep(_):
            await asyncio.sleep(0)

        cases = [
            ('frozen', {'open_exc': lambda: AccountFrozenError('您的账号已被冻结')}, 0, '冻结'),
            ('restricted', {'open_exc': lambda: ChatRestrictedError('管理员开启全员禁言')}, 0, '非 Telegram 官方'),
            ('post_flood', {'post_risk': {'kind': 'flood_or_restricted', 'subkind': 'official_flood', 'official_risk': True, 'reason': 'PEER_FLOOD'}}, 1, 'PEER_FLOOD'),
            ('long_flood_wait', {'pre_risk': {'kind': 'flood_or_restricted', 'subkind': 'official_flood', 'official_risk': True, 'wait_seconds': 180, 'reason': 'FLOOD_WAIT_180'}}, 0, 'FLOOD_WAIT_180'),
            ('double_short_flood', {
                'post_risk_seq': [
                    {'kind': 'flood_or_restricted', 'subkind': 'official_flood', 'official_risk': True, 'wait_seconds': 15, 'reason': 'FLOOD_WAIT_15'},
                    {'kind': 'flood_or_restricted', 'subkind': 'official_flood', 'official_risk': True, 'wait_seconds': 15, 'reason': 'FLOOD_WAIT_15'},
                ],
            }, 2, '连续触发 Telegram 官方限流'),
            ('draft_warn', {'draft_warning': '富文本未能恢复'}, 1, '原草稿恢复'),
        ]
        for label, extra, expected_sent, expected_err in cases:
            with self.subTest(label=label):
                script = {'calls': [], 'sent': [], 'events': [], **extra}
                svc = messager.MessagerService(
                    lambda: self.cfg, lambda: False,
                    base_dir=self.root,
                    engine_factory=lambda acc, cfg, s=script: FakeEngine(s),
                    sleep_fn=fast_sleep, post_send_settle=0.0,
                )
                svc.start(_valid_task(total_count=5, batch_size=1), self.cfg, asyncio.get_running_loop(), visible_ok=False)
                for _ in range(150):
                    if not svc.active:
                        break
                    await asyncio.sleep(0.01)
                summary = svc.summary()
                self.assertEqual(summary['status'], 'halted_risk')
                self.assertEqual(len(script['sent']), expected_sent)
                self.assertIn(expected_err, summary['risk_error'])

    async def test_resilience_on_temp_mid_scroll_timeout_slow_mode_and_short_flood_wait(self):
        delays = []

        async def rec_sleep(sec):
            delays.append(sec)
            await asyncio.sleep(0)

        def _uncertain_err():
            err = RuntimeError('未能登记新消息 ID')
            err.sent = err.uncertain = True
            return err

        # 1) temp_mid_only & empty-composer uncertain error & scroll TimeoutError do NOT halt; auto-delete skips cleanly as no_server_mid
        script_tm = {
            'calls': [], 'sent': [], 'events': [],
            'temp_mid_only': True,
            'scroll_exc': lambda: asyncio.TimeoutError('scroll hang'),
            'send_exc_seq': [None, _uncertain_err, None],
            'composer_text': '',
        }
        svc_tm = messager.MessagerService(
            lambda: self.cfg, lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script_tm),
            sleep_fn=rec_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
        )
        svc_tm.start(
            _valid_task(total_count=3, batch_size=3, order='sequential', delete_after_enabled=True, delete_after_seconds=10),
            self.cfg, asyncio.get_running_loop(), visible_ok=False,
        )
        for _ in range(150):
            if not svc_tm.active:
                break
            await asyncio.sleep(0.01)
        sum_tm = svc_tm.summary()
        self.assertEqual(sum_tm['status'], 'completed')
        self.assertEqual(sum_tm['sent_count'], 3)
        self.assertEqual(sum_tm['pending_delete_count'], 0)
        logs_tm = svc_tm.get_payload(self.cfg)['state']['logs']
        self.assertEqual([item.get('delete_status') for item in logs_tm], ['no_server_mid', 'no_server_mid', 'no_server_mid'])

        # 2) slow_mode waits cooldown (wait_seconds + 2) and resumes; single short FLOOD_WAIT <=90s backs off once and resumes
        delays_sm = []

        async def sm_sleep(sec):
            delays_sm.append(sec)
            await asyncio.sleep(0)

        script_sm = {
            'calls': [], 'sent': [], 'events': [],
            'pre_risk_seq': [{'kind': 'slow_mode', 'subkind': 'slow_mode', 'official_risk': False, 'wait_seconds': 25, 'reason': '慢速模式 00:25'}, None],
            'post_risk_seq': [{'kind': 'flood_or_restricted', 'subkind': 'official_flood', 'official_risk': True, 'wait_seconds': 18, 'reason': 'FLOOD_WAIT_18'}, None],
        }
        svc_sm = messager.MessagerService(
            lambda: self.cfg, lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script_sm),
            sleep_fn=sm_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
        )
        svc_sm.start(
            _valid_task(account='TesterB', chat='-100201', total_count=2, batch_size=2, order='sequential'),
            self.cfg, asyncio.get_running_loop(), visible_ok=False,
        )
        for _ in range(150):
            if not svc_sm.active:
                break
            await asyncio.sleep(0.01)
        sum_sm = svc_sm.summary()
        self.assertEqual(sum_sm['status'], 'completed')
        self.assertEqual(sum_sm['sent_count'], 2)
        self.assertIn(27.0, delays_sm)
        self.assertTrue(any(20.0 <= d <= 32.0 for d in delays_sm), delays_sm)

    async def test_service_yields_to_checkin_busy_and_30min_buffer_then_stops_cleanly(self):
        script = {'calls': [], 'sent': [], 'events': []}
        self.busy = True

        async def controlled_sleep(sec):
            if sec >= 5:
                self.busy = True
            await asyncio.sleep(0.01)

        svc = messager.MessagerService(
            lambda: self.cfg,
            lambda: self.busy,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script),
            sleep_fn=controlled_sleep,
            post_send_settle=0.0,
        )
        with self.assertRaisesRegex(RuntimeError, '签到或扫描'):
            svc.start(_valid_task(total_count=2, batch_size=1), self.cfg, asyncio.get_running_loop(), visible_ok=False)

        self.busy = False
        svc.start(_valid_task(total_count=2, batch_size=1), self.cfg, asyncio.get_running_loop(), visible_ok=False)
        for _ in range(100):
            if svc.summary()['status'] == 'waiting_checkin':
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc.summary()['status'], 'waiting_checkin')
        self.assertEqual(len(script['sent']), 1)
        svc.stop()
        for _ in range(100):
            if not svc.active:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc.summary()['status'], 'stopped')

    async def test_daily_window_scheduler_fires_once_per_day_and_respects_checkin_buffer(self):
        script = {'calls': [], 'sent': [], 'events': []}
        tz = ZoneInfo('Asia/Hong_Kong')

        async def fast_sleep(_):
            await asyncio.sleep(0)

        svc = messager.MessagerService(
            lambda: self.cfg, lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script),
            sleep_fn=fast_sleep, post_send_settle=0.0,
        )
        # Save an enabled daily_window preset at 20:00-22:00 with check-in enabled at 09:00
        self.cfg['schedule']['enabled'] = True
        self.cfg['schedule']['time'] = '09:00'
        config.save_config(self.cfg)
        svc.save_tasks([
            _valid_task(id='daily1', mode='window', start_time='20:00', end_time='22:00', total_count=2, batch_size=2, daily_enabled=True, order='sequential'),
        ], self.cfg)

        loop = asyncio.get_running_loop()
        # Outside window -> does not fire
        with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 1, 18, 0, 0, tzinfo=tz)):
            self.assertFalse(svc.scheduler_tick(loop, visible_ok=False))

        # Inside window -> fires once and completes
        with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 1, 20, 5, 0, tzinfo=tz)):
            self.assertTrue(svc.scheduler_tick(loop, visible_ok=False))
            for _ in range(100):
                if not svc.active:
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(svc.summary()['status'], 'completed')
        self.assertEqual(len(script['sent']), 2)

        # Second tick on the same day does NOT re-trigger
        with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 1, 21, 0, 0, tzinfo=tz)):
            self.assertFalse(svc.scheduler_tick(loop, visible_ok=False))

    async def test_multi_window_segmented_run_and_scheduler_resilience(self):
        tz = ZoneInfo('Asia/Hong_Kong')
        script = {'calls': [], 'sent': [], 'events': []}

        async def fast_sleep(_):
            await asyncio.sleep(0)

        svc = messager.MessagerService(
            lambda: self.cfg, lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script),
            sleep_fn=fast_sleep, post_send_settle=0.0,
        )
        # Multi-window task: 2 windows summing to 3 out of total_count=5 -> 2 immediate + 2 in win1 + 1 in win2
        with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 2, 10, 0, 0, tzinfo=tz)):
            svc.start(
                _valid_task(
                    id='multi-run',
                    total_count=5,
                    batch_size=2,
                    order='sequential',
                    windows_enabled=True,
                    windows=[
                        {'id': 'w1', 'start_time': '11:00', 'end_time': '12:00', 'count': 2, 'daily_enabled': False},
                        {'id': 'w2', 'start_time': '15:00', 'end_time': '16:00', 'count': 1, 'daily_enabled': False},
                    ],
                ),
                self.cfg, asyncio.get_running_loop(), visible_ok=False,
            )
            for _ in range(120):
                if not svc.active:
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(svc.summary()['status'], 'completed')
        self.assertEqual(svc.summary()['sent_count'], 5)
        self.assertEqual(len(script['sent']), 5)

        # Scheduler: first task misses remaining time, must NOT block second preset from triggering
        script_sched = {'calls': [], 'sent': [], 'events': []}
        svc2 = messager.MessagerService(
            lambda: self.cfg, lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script_sched),
            sleep_fn=fast_sleep, post_send_settle=0.0,
        )
        svc2.save_tasks([
            _valid_task(
                id='missed-one',
                total_count=20,
                interval_min_seconds=10,
                interval_max_seconds=10,
                windows_enabled=True,
                windows=[{'id': 'wm', 'start_time': '14:00', 'end_time': '14:05', 'count': 20, 'daily_enabled': True}],
            ),
            _valid_task(
                id='valid-two',
                total_count=5,
                batch_size=3,
                order='sequential',
                windows_enabled=True,
                windows=[
                    {'id': 'wa', 'start_time': '14:00', 'end_time': '16:00', 'count': 3, 'daily_enabled': True},
                    {'id': 'wb', 'start_time': '18:00', 'end_time': '20:00', 'count': 3 - 1, 'daily_enabled': True},
                ],
            ),
        ], self.cfg)
        # Pre-seed 3 already sent today for valid-two -> rem_quota = 5 - 3 = 2 (caps wa from 3 down to 2)
        with svc2._lock:
            svc2._state.setdefault('task_daily_counts', {})['2026-12-02'] = {'valid-two': 3}
            svc2._save_state()

        loop = asyncio.get_running_loop()
        with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 2, 14, 4, 0, tzinfo=tz)):
            self.assertTrue(svc2.scheduler_tick(loop, visible_ok=False))
            for _ in range(120):
                if not svc2.active:
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(svc2.summary()['status'], 'completed')
        self.assertEqual(len(script_sched['sent']), 2)
        runs = svc2.get_payload(self.cfg)['daily_runs']
        self.assertEqual(runs.get('missed-one::wm', {}).get('status'), 'missed_window')
        self.assertEqual(runs.get('valid-two::wa', {}).get('status'), 'started')

    async def test_load_runtime_state_converges_stale_running_on_restart(self):
        for stale_status in ('waiting', 'paused'):
            messager._state_file(self.root).write_text(json.dumps({
                'run_id': 'oldrun', 'status': stale_status, 'sent_count': 2, 'total_count': 10,
                'task': _valid_task(), 'logs': [],
            }), encoding='utf-8')
            loaded = messager.load_runtime_state(base_dir=self.root)
            self.assertEqual(loaded['status'], 'interrupted')
            self.assertIsNone(loaded['next_send_at'])

    async def test_cross_run_cooldown_pause_resume_and_probe(self):
        async def fast_sleep(_):
            await asyncio.sleep(0)

        for label, extra, exp_ok, exp_err in [
            ('ok', {}, True, ''),
            ('slow', {'pre_risk': {'kind': 'slow_mode', 'reason': '群聊当前处于慢速模式冷却中（04:30）'}}, False, '慢速模式'),
            ('logout', {'logged_in': False}, False, '未登录'),
        ]:
            script = {'calls': [], 'sent': [], 'events': [], **extra}
            svc_probe = messager.MessagerService(
                lambda: self.cfg, lambda: False, base_dir=self.root,
                engine_factory=lambda acc, cfg, s=script: FakeEngine(s),
                sleep_fn=fast_sleep, post_send_settle=0.0,
            )
            res = await svc_probe.probe_target({'account': 'TesterA', 'chat': '-100101', 'title': 'Demo Group'}, self.cfg)
            self.assertEqual(res['ok'], exp_ok, msg=label)
            self.assertEqual(script['sent'], [])
            if exp_err:
                self.assertIn(exp_err, res['error'])

        # Cross-run short cooldown enforces >= interval_min_seconds across consecutive runs
        delays = []

        async def record_sleep(sec):
            delays.append(sec)
            await asyncio.sleep(0)

        script2 = {'calls': [], 'sent': [], 'events': []}
        svc = messager.MessagerService(
            lambda: self.cfg, lambda: False, base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script2),
            sleep_fn=record_sleep, post_send_settle=0.0, rng=random.Random(3),
        )
        svc.start(_valid_task(total_count=2, batch_size=1, order='sequential', interval_min_seconds=10, interval_max_seconds=15), self.cfg, asyncio.get_running_loop(), visible_ok=False)
        for _ in range(100):
            if not svc.active:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc.summary()['sent_count'], 2)
        delays.clear()
        svc.start(_valid_task(total_count=1, batch_size=1, interval_min_seconds=10, interval_max_seconds=15), self.cfg, asyncio.get_running_loop(), visible_ok=False)
        for _ in range(100):
            if not svc.active:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc.summary()['status'], 'completed')
        self.assertEqual(len(delays), 1)
        self.assertGreaterEqual(delays[0], 9.0)

        # Pause / Resume preserves progress and completes
        pause_gate = asyncio.Event()
        pause_script = {'calls': [], 'sent': [], 'events': []}

        async def gating_sleep(_):
            await asyncio.sleep(0.01)
            await pause_gate.wait()

        svc_pr = messager.MessagerService(
            lambda: self.cfg, lambda: False, base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(pause_script),
            sleep_fn=gating_sleep, post_send_settle=0.0,
        )
        svc_pr.start(_valid_task(account='TesterB', chat='-100201', title='Another Group', total_count=2, batch_size=1, order='sequential'), self.cfg, asyncio.get_running_loop(), visible_ok=False)
        for _ in range(100):
            if svc_pr.summary()['sent_count'] == 1:
                break
            await asyncio.sleep(0.01)
        p_res = svc_pr.pause()
        self.assertTrue(p_res['paused'])
        pause_gate.set()
        for _ in range(100):
            if svc_pr.summary()['status'] == 'paused':
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc_pr.summary()['status'], 'paused')
        self.assertEqual(len(pause_script['sent']), 1)
        r_res = svc_pr.resume(self.cfg)
        self.assertFalse(r_res['paused'])
        for _ in range(100):
            if not svc_pr.active:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc_pr.summary()['status'], 'completed')
        self.assertEqual(len(pause_script['sent']), 2)

    async def test_pause_requested_while_sending_and_corpus_pool_capacity(self):
        self.assertEqual(messager.MAX_MESSAGES_POOL, 50000)
        self.assertEqual(messager.MAX_CORPUS_FILE_LINES, 100000)
        self.assertEqual(messager.MAX_RECENT_TEXTS, 3000)

        deck = messager.MessageDeck(['句一测试内容', '句一测试内容', '句二测试内容'], order='random')
        self.assertEqual(deck.messages, ['句一测试内容', '句二测试内容'])

        send_started = asyncio.Event()
        send_release = asyncio.Event()

        class SlowSendEngine(FakeEngine):
            async def send_text(self, text):
                send_started.set()
                await send_release.wait()
                await super().send_text(text)

        async def zero_sleep(_):
            await asyncio.sleep(0)

        script = {'calls': [], 'sent': [], 'events': []}
        svc = messager.MessagerService(
            lambda: self.cfg, lambda: False, base_dir=self.root,
            engine_factory=lambda acc, cfg: SlowSendEngine(script),
            sleep_fn=zero_sleep, post_send_settle=0.0,
        )
        svc.start(_valid_task(account='TesterB', chat='-100201', title='Another Group', total_count=2, batch_size=2, order='sequential'), self.cfg, asyncio.get_running_loop(), visible_ok=False)
        await asyncio.wait_for(send_started.wait(), timeout=2.0)
        p_res = svc.pause()
        self.assertFalse(p_res['paused'])
        self.assertTrue(p_res['pause_requested'])
        self.assertTrue(svc.summary()['pause_requested'])
        self.assertTrue(svc.get_payload()['state']['pause_requested'])
        send_release.set()
        for _ in range(100):
            if svc.summary()['status'] == 'paused':
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc.summary()['status'], 'paused')
        self.assertFalse(svc.summary()['pause_requested'])
        self.assertEqual(len(script['sent']), 1)
        svc.stop()
        for _ in range(100):
            if not svc.active:
                break
            await asyncio.sleep(0.01)

        corpus_src = (Path(__file__).resolve().parent.parent / 'static' / 'corpus.js').read_text(encoding='utf-8')
        self.assertIn('isLegacySeedCorpus', corpus_src)
        quoted = re.findall(r"^\s*'([^'\r\n]+)',\s*$", corpus_src, re.M)
        self.assertEqual(quoted, [])

        # Verify optional local-corpus.json loader on demand
        lc_dir = self.root / 'local_corpus_probe'
        self.assertEqual(messager.load_local_corpus(lc_dir), {'available': False, 'count': 0, 'categories': {}})
        (lc_dir / 'data').mkdir(parents=True, exist_ok=True)
        (lc_dir / 'data' / messager.LOCAL_CORPUS_FILE).write_text(json.dumps({
            'version': 2,
            'categories': {
                'cold_joke': [['合成匿名冷笑短句一号'], ['合成匿名冷笑短句二号']],
                'meme': [['合成匿名网梗短句三号']],
            },
            'historical_lines': ['历史指纹不应传到前端展示清单'],
        }, ensure_ascii=False), encoding='utf-8')
        loaded_lc = messager.load_local_corpus(lc_dir)
        self.assertTrue(loaded_lc['available'])
        self.assertEqual(loaded_lc['count'], 3)
        self.assertEqual(set(loaded_lc['categories']), {'cold_joke', 'meme'})
        svc_lc = messager.MessagerService(lambda: self.cfg, lambda: False, base_dir=lc_dir)
        self.assertEqual(svc_lc.get_payload(self.cfg)['local_corpus']['count'], 3)

    async def test_scheduled_delete_after_send_and_transient_retry_without_false_halt(self):
        async def fast_sleep(_):
            await asyncio.sleep(0)

        # 1) Auto-delete enabled: all 3 messages verified by official mid + exact text and deleted
        del_script = {'calls': [], 'sent': [], 'events': [], 'deleted': []}
        svc_del = messager.MessagerService(
            lambda: self.cfg, lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(del_script),
            sleep_fn=fast_sleep,
            post_send_settle=0.0,
            pre_send_settle=(0.0, 0.0),
            rng=random.Random(7),
        )
        svc_del.start(
            _valid_task(
                total_count=3, batch_size=2, order='sequential',
                interval_min_seconds=6, interval_max_seconds=8,
                rest_min_seconds=12, rest_max_seconds=15,
                delete_after_enabled=True, delete_after_seconds=5,
            ),
            self.cfg, asyncio.get_running_loop(), visible_ok=False,
        )
        for _ in range(150):
            if not svc_del.active:
                break
            await asyncio.sleep(0.01)
        sum_del = svc_del.summary()
        self.assertEqual(sum_del['status'], 'completed')
        self.assertEqual(sum_del['sent_count'], 3)
        self.assertEqual(sum_del['deleted_count'], 3)
        self.assertEqual(sum_del['pending_delete_count'], 0)
        self.assertEqual([(d['mid'], d['text']) for d in del_script['deleted']], [
            ('901', '早上好'),
            ('902', '大家今天忙吗'),
            ('903', '欢迎交流'),
        ])
        logs_del = svc_del.get_payload(self.cfg)['state']['logs']
        self.assertEqual([item.get('delete_status') for item in logs_del], ['deleted', 'deleted', 'deleted'])

        # 2) Mismatch protection never retries destructively and removes mismatch from pending queue
        mismatch_script = {
            'calls': [], 'sent': [], 'events': [], 'deleted': [],
            'delete_handler': lambda mid, txt, jump: {'ok': False, 'status': 'skipped_mismatch', 'reason': '原文偏差'} if str(mid) == '902' else {'ok': True, 'status': 'deleted', 'reason': ''},
        }
        svc_mm = messager.MessagerService(
            lambda: self.cfg, lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(mismatch_script),
            sleep_fn=fast_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
        )
        svc_mm.start(
            _valid_task(
                account='TesterB', chat='-100201', title='Another Group',
                total_count=2, batch_size=2, order='sequential',
                interval_min_seconds=5, interval_max_seconds=6,
                delete_after_enabled=True, delete_after_seconds=5,
            ),
            self.cfg, asyncio.get_running_loop(), visible_ok=False,
        )
        for _ in range(150):
            if not svc_mm.active:
                break
            await asyncio.sleep(0.01)
        sum_mm = svc_mm.summary()
        self.assertEqual(sum_mm['status'], 'completed')
        self.assertEqual(sum_mm['deleted_count'], 1)
        self.assertEqual(sum_mm['pending_delete_count'], 0)
        logs_mm = svc_mm.get_payload(self.cfg)['state']['logs']
        self.assertEqual([item.get('delete_status') for item in logs_mm], ['deleted', 'skipped_mismatch'])

        # 3) Pre-send transient open_chat errors retry cleanly without losing count or duplicating
        retry_script = {
            'calls': [], 'sent': [], 'events': [],
            'open_exc_seq': [
                lambda: RuntimeError('无法同步到最新消息'),
                lambda: RuntimeError('话题抽屉临时未响应'),
                None,
            ],
        }
        svc_retry = messager.MessagerService(
            lambda: self.cfg, lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(retry_script),
            sleep_fn=fast_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
        )
        svc_retry.start(
            _valid_task(
                account='TesterB', chat='-100201', title='Another Group',
                total_count=2, batch_size=2, order='sequential',
                interval_min_seconds=5, interval_max_seconds=6,
            ),
            self.cfg, asyncio.get_running_loop(), visible_ok=False,
        )
        for _ in range(150):
            if not svc_retry.active:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc_retry.summary()['status'], 'completed')
        self.assertEqual(svc_retry.summary()['sent_count'], 2)
        self.assertEqual(len(retry_script['sent']), 2)

    async def test_batch_boundary_alignment_rewind_and_intra_delete_optimizations(self):
        # 1) MessageDeck rewind & start_index preserve sequential continuity
        deck = messager.MessageDeck(['句1', '句2', '句3'], order='sequential')
        self.assertEqual(deck.next(), '句1')
        deck.rewind('句1')
        self.assertEqual([deck.next(), deck.next(), deck.next()], ['句1', '句2', '句3'])
        deck2 = messager.MessageDeck(['句1', '句2', '句3'], order='sequential', start_index=2)
        self.assertEqual([deck2.next(), deck2.next()], ['句3', '句1'])

        # 2) Pre-send retry after mid-batch interruption realigns batch boundary & never sleeps rest_break inside open browser
        def _transient_send_err():
            err = RuntimeError('临时点击重试')
            setattr(err, 'sent', False)
            return err

        open_browsers = {'active': False}
        sleeps_recorded = []

        class TrackingEngine(FakeEngine):
            async def launch(self):
                open_browsers['active'] = True
                await super().launch()

            async def close(self):
                open_browsers['active'] = False
                await super().close()

        async def track_sleep(sec):
            sleeps_recorded.append((float(sec), open_browsers['active']))
            await asyncio.sleep(0)

        align_script = {
            'calls': [], 'sent': [], 'events': [],
            'send_exc_seq': [None, _transient_send_err],
        }
        auth_helpers.grant_test_messager_auth(self.root / 'align', ['TesterA'])
        svc_align = messager.MessagerService(
            lambda: self.cfg, lambda: False,
            base_dir=self.root / 'align',
            engine_factory=lambda acc, cfg: TrackingEngine(align_script),
            sleep_fn=track_sleep,
            post_send_settle=0.0,
            pre_send_settle=(0.0, 0.0),
            rng=random.Random(11),
        )
        svc_align.start(
            _valid_task(
                total_count=6, batch_size=3, order='sequential',
                interval_min_seconds=5, interval_max_seconds=5,
                rest_min_seconds=300, rest_max_seconds=300,
            ),
            self.cfg, asyncio.get_running_loop(), visible_ok=False,
        )
        for _ in range(200):
            if not svc_align.active:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc_align.summary()['status'], 'completed')
        self.assertEqual(svc_align.summary()['sent_count'], 6)
        logged_texts = [item['text'] for item in svc_align.get_payload(self.cfg)['state']['logs']]
        self.assertEqual(logged_texts, ['早上好', '大家今天忙吗', '欢迎交流', '早上好', '大家今天忙吗', '欢迎交流'])
        # Never sleep a long inter-batch rest (>= 200s) while browser session is still open
        self.assertFalse(any(sec >= 200.0 and is_open for sec, is_open in sleeps_recorded), sleeps_recorded)
        # Inter-batch rest ran cleanly outside browser between batch 1 (3) and batch 2 (6)
        self.assertTrue(any(sec >= 299.0 and not is_open for sec, is_open in sleeps_recorded), sleeps_recorded)

        # 3) Intra-batch not_in_view skips repeated DOM scans + post-batch short wait (<=15s) deletes in-place without extra browser launch
        async def fast_sleep_del(_):
            await asyncio.sleep(0)

        offscreen_calls = []

        def _del_handler(mid, txt, allow_jump):
            if str(mid) == '700':
                offscreen_calls.append(bool(allow_jump))
                if not allow_jump:
                    return {'ok': False, 'status': 'not_in_view', 'reason': 'scrolled off'}
            return {'ok': True, 'status': 'deleted', 'reason': ''}

        del_opt_script = {'calls': [], 'sent': [], 'events': [], 'deleted': [], 'delete_handler': _del_handler}
        auth_helpers.grant_test_messager_auth(self.root / 'delopt', ['TesterA'])
        svc_opt = messager.MessagerService(
            lambda: self.cfg, lambda: False,
            base_dir=self.root / 'delopt',
            engine_factory=lambda acc, cfg: FakeEngine(del_opt_script),
            sleep_fn=fast_sleep_del,
            post_send_settle=0.0,
            pre_send_settle=(0.0, 0.0),
            rng=random.Random(13),
        )
        now_w = svc_opt._wall_ts()
        svc_opt._state['pending_deletes'] = [{
            'id': 'pre-off', 'mid': '700', 'text': '历史待删消息',
            'sent_ts': now_w - 10, 'due_ts': now_w + 2.0,
            'account': 'TesterA', 'chat': '-100101', 'title': 'Demo Group',
            'folder': '', 'is_forum': False, 'topic': '', 'topic_id': '',
            'index': 0, 'attempts': 0,
        }]
        svc_opt._save_state()
        svc_opt.start(
            _valid_task(
                total_count=3, batch_size=3, order='sequential',
                interval_min_seconds=8, interval_max_seconds=8,
                delete_after_enabled=True, delete_after_seconds=5,
            ),
            self.cfg, asyncio.get_running_loop(), visible_ok=False,
        )
        for _ in range(200):
            if not svc_opt.active:
                break
            await asyncio.sleep(0.01)
        sum_opt = svc_opt.summary()
        self.assertEqual(sum_opt['status'], 'completed')
        self.assertEqual(sum_opt['sent_count'], 3)
        self.assertEqual(sum_opt['deleted_count'], 4)
        self.assertEqual(sum_opt['pending_delete_count'], 0)
        # '700' checked at most once with allow_hash_jump=False during intra-batch gaps, then cleaned at batch end with allow_hash_jump=True
        self.assertEqual(offscreen_calls, [False, True])
        # Everything deleted in the single batch browser launch without cold-relaunching Chromium
        self.assertEqual(del_opt_script['events'].count('launch'), 1)


class MessagerApiAndRunnerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='messager-gui-')
        self.root = Path(self._tmp.name)
        (self.root / 'data' / 'locks').mkdir(parents=True)
        (self.root / 'data' / 'web_profiles').mkdir(parents=True)
        (self.root / 'history').mkdir()
        (self.root / 'logs').mkdir()
        self.cfg = copy.deepcopy(CFG_BASE)
        self.loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._loop_thread.start()
        self.svc_script = {'calls': [], 'sent': [], 'events': []}
        self.svc = messager.MessagerService(
            gui.read_cfg,
            lambda: bool(gui.BOT['busy'] or gui.BOT['scanning']),
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(self.svc_script),
            sleep_fn=lambda s: asyncio.sleep(0.05),
            post_send_settle=0.0,
        )
        self.patchers = [
            patch.object(config, 'BASE_DIR', self.root),
            patch.object(config, 'CONFIG_PATH', self.root / 'config.yaml'),
            patch.object(state, 'STATE_PATH', self.root / 'state.json'),
            patch.object(history_mod, 'HISTORY_DIR', self.root / 'history'),
            patch.object(log_mod, 'LOG_PATH', self.root / 'logs' / 'checkin.log'),
            patch.object(gui, 'BASE_DIR', self.root),
            patch.object(gui, 'CONFIG_PATH', self.root / 'config.yaml'),
            patch.object(gui, 'HISTORY_DIR', self.root / 'history'),
            patch.object(gui, 'LOG_PATH', self.root / 'logs' / 'checkin.log'),
            patch.object(gui, 'MESSAGER', self.svc),
            patch.object(runner, 'BASE_DIR', self.root),
            patch('web_engine.PROFILES_DIR', self.root / 'data' / 'web_profiles'),
        ]
        for p in self.patchers:
            p.start()
        pk_patch = auth_helpers.public_key_patcher()
        pk_patch.start()
        self.patchers.append(pk_patch)
        auth_helpers.grant_test_messager_auth(self.root, ['TesterA', 'TesterB'])
        config.save_config(self.cfg)
        self.orig_loop = gui.BOT.get('loop')
        gui.BOT['loop'] = self.loop
        self.client = gui.app.test_client()

    def tearDown(self):
        asyncio.run_coroutine_threadsafe(self.svc.shutdown(timeout=3), self.loop).result(timeout=5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._loop_thread.join(timeout=3)
        self.loop.close()
        gui.BOT['loop'] = self.orig_loop
        for p in reversed(self.patchers):
            p.stop()
        self._tmp.cleanup()

    def test_messager_api_routes_and_account_sync(self):
        res = self.client.get('/api/messager')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['guardrails']['min_interval_seconds'], 3)
        self.assertEqual(res.get_json()['guardrails']['max_total_count'], 5000)
        self.assertEqual(res.get_json()['guardrails']['max_batch_size'], 500)
        self.assertEqual(res.get_json()['guardrails']['max_messages_pool'], 50000)
        self.assertEqual(res.get_json()['guardrails']['max_corpus_file_lines'], 100000)
        self.assertEqual(res.get_json()['guardrails']['max_corpus_files'], 100)
        self.assertEqual(res.get_json()['guardrails']['checkin_buffer_minutes'], 30)

        # Reject < 3s via API
        bad = self.client.post('/api/messager/start', json=_valid_task(interval_min_seconds=1))
        self.assertEqual(bad.status_code, 400)
        self.assertIn('3 秒', bad.get_json()['error'])

        # Reject saving a daily window conflicting (<30 min) with enabled check-in schedule
        cfg_sch = copy.deepcopy(self.cfg)
        cfg_sch['schedule']['enabled'] = True
        cfg_sch['schedule']['time'] = '20:15'
        config.save_config(cfg_sch)
        bad_win = self.client.post('/api/messager/tasks', json={
            'tasks': [_valid_task(mode='window', start_time='20:00', end_time='22:00', daily_enabled=True)],
        })
        self.assertEqual(bad_win.status_code, 400)
        self.assertIn('至少间隔 30 分钟', bad_win.get_json()['error'])
        config.save_config(self.cfg)

        # Probe endpoint works read-only via fake engine; pause/resume reject when idle
        p_ok = self.client.post('/api/messager/probe', json={'account': 'TesterA', 'chat': '-100101', 'title': 'Demo Group'})
        self.assertEqual(p_ok.status_code, 200)
        self.assertTrue(p_ok.get_json()['ok'])
        self.assertEqual(self.svc_script['sent'], [])

        self.svc_script['pre_risk'] = {'kind': 'slow_mode', 'reason': '群聊当前处于慢速模式冷却中（01:15）'}
        p_slow = self.client.post('/api/messager/probe', json={'account': 'TesterA', 'chat': '-100101', 'title': 'Demo Group'})
        self.assertEqual(p_slow.status_code, 200)
        self.assertFalse(p_slow.get_json()['ok'])
        self.assertIn('慢速模式', p_slow.get_json()['error'])
        self.svc_script.pop('pre_risk', None)

        p_idle = self.client.post('/api/messager/pause', json={})
        self.assertGreaterEqual(p_idle.status_code, 400)

        # Save preset & ledger entries, then verify account rename / delete syncs both presets and ledger
        self.svc._record_sent_ledger('TesterA', '-100101', self.cfg)
        saved = self.client.post('/api/messager/tasks', json={'tasks': [_valid_task()]})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(len(saved.get_json()['tasks']), 1)

        cfg_get = self.client.get('/api/config').get_json()
        new_cfg = copy.deepcopy(cfg_get)
        rev = new_cfg.pop('_revision')
        new_cfg['accounts'][0]['name'] = 'TesterRenamed'
        r_save = self.client.post('/api/config', json={'cfg': new_cfg, 'revision': rev, 'renames': {'TesterA': 'TesterRenamed'}})
        self.assertEqual(r_save.status_code, 200)
        after_rename = self.client.get('/api/messager').get_json()
        self.assertEqual(after_rename['tasks'][0]['account'], 'TesterRenamed')
        self.assertIn('TesterRenamed', after_rename['state']['last_sent_by_account'])
        self.assertNotIn('TesterA', after_rename['state']['last_sent_by_account'])

        r_del = self.client.post('/api/delete_account', json={'account': 'TesterRenamed'})
        self.assertEqual(r_del.status_code, 200)
        after_del = self.client.get('/api/messager').get_json()
        self.assertEqual(after_del['tasks'], [])
        self.assertNotIn('TesterRenamed', after_del['state']['last_sent_by_account'])

        # Start with remaining account TesterB, verify HTTP pause -> resume -> stop
        start_res = self.client.post('/api/messager/start', json=_valid_task(account='TesterB', chat='-100201', total_count=20, batch_size=1))
        self.assertEqual(start_res.status_code, 202)
        for _ in range(500):
            if self.svc.summary()['sent_count'] >= 1:
                break
            time.sleep(0.01)
        pause_res = self.client.post('/api/messager/pause', json={})
        self.assertEqual(pause_res.status_code, 200)
        for _ in range(500):
            if self.svc.summary()['status'] == 'paused':
                break
            time.sleep(0.01)
        self.assertEqual(self.svc.summary()['status'], 'paused')
        resume_res = self.client.post('/api/messager/resume', json={})
        self.assertEqual(resume_res.status_code, 200)
        stop_res = self.client.post('/api/messager/stop', json={})
        self.assertEqual(stop_res.status_code, 200)
        for _ in range(500):
            if not self.svc.active:
                break
            time.sleep(0.01)
        self.assertEqual(self.svc.summary()['status'], 'stopped')

    def test_runner_fast_fails_remaining_groups_when_account_frozen(self):
        calls = []

        class FrozenMockEngine:
            def __init__(self, acc, cfg):
                self._expected_peer = None
                self._last_actual_peer = None
                self.last_draft_warning = None

            async def launch(self): pass
            async def ensure_login(self): pass
            async def open_chat(self, chat_ref, *a, **kw):
                calls.append(chat_ref)
                raise AccountFrozenError('目标会话无法发送：账号已被冻结（您的账号已被冻结）；本次未发送')
            async def close(self): pass

        account = {
            'name': 'TesterA',
            'groups': [
                {'chat': '-1001', 'title': 'G1', 'method': 'text', 'message': '签到'},
                {'chat': '-1002', 'title': 'G2', 'method': 'text', 'message': '签到'},
                {'chat': '-1003', 'title': 'G3', 'method': 'text', 'message': '签到'},
            ],
        }
        st = state.load_state()
        with patch('web_engine.WebEngine', FrozenMockEngine):
            retries = asyncio.run(runner._web_account_worker(account, {'accounts': [account]}, st, '2026-12-01', 0, 0, 0, None))
        self.assertEqual(calls, ['-1001'])
        self.assertEqual(set(retries['TesterA']), {'-1001', '-1002', '-1003'})
        for cid in ('-1001', '-1002', '-1003'):
            rec = st['_last']['TesterA'][cid]
            self.assertEqual(rec['confirm'], 'failed')
            self.assertFalse(rec['sent'])
            self.assertIn('冻结', rec['error'])

    def test_cleanup_and_clear_deletes_routes(self):
        bad_del = self.client.post('/api/messager/start', json=_valid_task(delete_after_enabled=True, delete_after_seconds=2))
        self.assertEqual(bad_del.status_code, 400)
        self.assertIn('保留秒数', bad_del.get_json()['error'])

        with self.svc._lock:
            self.svc._state['pending_deletes'] = [
                {
                    'id': 'del-1', 'mid': '881', 'text': '晚上买点水果吃',
                    'sent_ts': time.time() - 30, 'due_ts': time.time() - 5,
                    'account': 'TesterA', 'chat': '-100101', 'title': 'Demo Group',
                    'folder': '', 'is_forum': False, 'topic': '', 'topic_id': '',
                    'index': 1, 'attempts': 0,
                },
                {
                    'id': 'del-2', 'mid': '882', 'text': '准备出门散步',
                    'sent_ts': time.time() - 20, 'due_ts': time.time() - 1,
                    'account': 'TesterA', 'chat': '-100101', 'title': 'Demo Group',
                    'folder': '', 'is_forum': False, 'topic': '', 'topic_id': '',
                    'index': 2, 'attempts': 0,
                },
            ]
            self.svc._save_state()

        before = self.client.get('/api/messager').get_json()
        self.assertEqual(len(before['state']['pending_deletes']), 2)
        self.assertEqual(self.client.get('/api/status').get_json()['messager']['pending_delete_count'], 2)

        cl = self.client.post('/api/messager/cleanup', json={})
        self.assertEqual(cl.status_code, 202)
        for _ in range(100):
            if not self.svc.active:
                break
            time.sleep(0.02)
        after_cl = self.client.get('/api/messager').get_json()
        self.assertEqual(after_cl['state']['pending_deletes'], [])
        self.assertEqual(after_cl['state']['deleted_count'], 2)
        self.assertEqual([d['mid'] for d in self.svc_script['deleted']], ['881', '882'])

        with self.svc._lock:
            self.svc._state['pending_deletes'] = [
                {
                    'id': 'del-3', 'mid': '883', 'text': '测试清空',
                    'sent_ts': time.time(), 'due_ts': time.time() + 60,
                    'account': 'TesterA', 'chat': '-100101', 'title': 'Demo Group',
                    'folder': '', 'is_forum': False, 'topic': '', 'topic_id': '',
                    'index': 3, 'attempts': 0,
                },
            ]
            self.svc._save_state()
        cleared = self.client.post('/api/messager/clear_deletes', json={})
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(cleared.get_json()['state']['pending_deletes'], [])

    def test_audit_regression_guards(self):
        tz = ZoneInfo('Asia/Hong_Kong')

        # 1) save_tasks preserves pending_deletes and does not raise NameError
        self.svc._state['pending_deletes'] = [{
            'id': 'p0', 'mid': '500', 'text': 'keep me',
            'account': 'TesterA', 'chat': '-100101', 'title': 'G',
            'sent_ts': time.time() - 10, 'due_ts': time.time() + 60,
            'index': 1, 'attempts': 0,
        }]
        saved_payload = self.svc.save_tasks([_valid_task(id='keep-task', account='TesterA')], self.cfg)
        self.assertEqual(len(saved_payload['state']['pending_deletes']), 1)

        # 2) cleanup_pending_deletes preserves previous task draft when it contains messages
        self.svc._state['task'] = _valid_task(id='keep-task', account='TesterA', messages=['保留的文案'])
        self.svc._state['pending_deletes'] = [{
            'id': 'p1', 'mid': '501', 'text': '保留的文案',
            'account': 'TesterA', 'chat': '-100101', 'title': 'G',
            'sent_ts': time.time() - 30, 'due_ts': time.time() - 5,
            'index': 1, 'attempts': 0,
        }]
        self.svc._save_state()
        resp = self.client.post('/api/messager/cleanup', json={})
        self.assertEqual(resp.status_code, 202)
        deadline = time.monotonic() + 5.0
        while self.svc.active and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.svc._state['task'].get('messages'), ['保留的文案'])

        # 3) _apply_delete_outcome applies exponential backoff before dropping after 3 errors
        before_wall = self.svc._wall_ts()
        self.svc._state['pending_deletes'] = [{
            'id': 'p2', 'mid': '502', 'text': 'retry me',
            'account': 'TesterA', 'chat': '-100101', 'sent_ts': before_wall,
            'due_ts': before_wall, 'index': 1, 'attempts': 0,
        }]
        self.svc._apply_delete_outcome('p2', '502', {'ok': False, 'status': 'error', 'reason': 'e1'})
        first_retry = self.svc._state['pending_deletes'][0]
        self.assertEqual(first_retry['attempts'], 1)
        self.assertGreaterEqual(first_retry['due_ts'], before_wall + 4.9)

        self.svc._apply_delete_outcome('p2', '502', {'ok': False, 'status': 'error', 'reason': 'e2'})
        second_retry = self.svc._state['pending_deletes'][0]
        self.assertEqual(second_retry['attempts'], 2)
        self.assertGreaterEqual(second_retry['due_ts'], first_retry['due_ts'] + 9.9)

        self.svc._apply_delete_outcome('p2', '502', {'ok': False, 'status': 'error', 'reason': 'e3'})
        self.assertEqual(self.svc._state['pending_deletes'], [])

        # 4) Cross-midnight scheduled window attributes task_daily_counts to anchor_date and probe_target survives close() failure
        class CloseFailFakeEngine(FakeEngine):
            async def close(self):
                await super().close()
                raise RuntimeError('close failed')

        async def fast_sleep(_):
            await asyncio.sleep(0)

        async def _async_checks():
            auth_helpers.grant_test_messager_auth(self.root / 'cross_night', ['TesterA'])
            svc = messager.MessagerService(
                lambda: self.cfg, lambda: False,
                base_dir=self.root / 'cross_night',
                engine_factory=lambda acc, cfg: CloseFailFakeEngine(script),
                sleep_fn=fast_sleep, post_send_settle=0.0,
            )
            svc.save_tasks([
                _valid_task(
                    id='cross-night', account='TesterA', chat='-100101',
                    total_count=2, batch_size=2, order='sequential',
                    windows_enabled=True,
                    windows=[{'id': 'wn', 'start_time': '23:30', 'end_time': '01:00', 'count': 2, 'daily_enabled': True}],
                ),
            ], self.cfg)
            probe_res = await svc.probe_target({'account': 'TesterA', 'chat': '-100101'}, self.cfg)
            self.assertTrue(probe_res['ok'])

            loop = asyncio.get_running_loop()
            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 3, 0, 10, 0, tzinfo=tz)):
                self.assertTrue(svc.scheduler_tick(loop, visible_ok=False))
                for _ in range(120):
                    if not svc.active:
                        break
                    await asyncio.sleep(0.01)
            counts = svc._state.get('task_daily_counts') or {}
            self.assertEqual((counts.get('2026-12-02') or {}).get('cross-night'), 2)
            self.assertNotIn('2026-12-03', counts)

            # Next night at 23:40 has full quota on 2026-12-03
            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 3, 23, 40, 0, tzinfo=tz)):
                self.assertTrue(svc.scheduler_tick(loop, visible_ok=False))
                for _ in range(120):
                    if not svc.active:
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual(((svc._state.get('task_daily_counts') or {}).get('2026-12-03') or {}).get('cross-night'), 2)

        script = {'calls': [], 'sent': [], 'events': []}
        asyncio.run(_async_checks())

        # 5) Checkin-linked messager presets: enqueue serial execution & bypass checkin buffer when triggered by check-in
        tz_hk = ZoneInfo('Asia/Hong_Kong')
        cfg_linked = copy.deepcopy(self.cfg)
        cfg_linked['schedule']['enabled'] = True
        cfg_linked['schedule']['time'] = '20:00'
        script_q = {'calls': [], 'sent': [], 'events': []}

        async def fast_sleep_q(_):
            await asyncio.sleep(0)

        async def _linked_checks():
            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 3, 20, 5, 0, tzinfo=tz_hk)):
                self.assertGreater(messager.checkin_buffer_wait_seconds(cfg_linked, now_dt=datetime(2026, 12, 3, 20, 5, 0, tzinfo=tz_hk), base_dir=self.root / 'linked'), 0)
                self.assertEqual(messager.checkin_buffer_wait_seconds(cfg_linked, now_dt=datetime(2026, 12, 3, 20, 5, 0, tzinfo=tz_hk), triggered_by_checkin=True, base_dir=self.root / 'linked'), 0.0)
                auth_helpers.grant_test_messager_auth(self.root / 'linked', ['TesterA', 'TesterB'])
                svc_q = messager.MessagerService(
                    lambda: cfg_linked, lambda: False,
                    base_dir=self.root / 'linked',
                    engine_factory=lambda acc, cfg: FakeEngine(script_q),
                    sleep_fn=fast_sleep_q, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
                )
                svc_q.save_tasks([
                    _valid_task(id='lnk-1', name='联动一', account='TesterA', chat='-100101', total_count=2, batch_size=2, order='sequential', join_checkin=True),
                    _valid_task(id='lnk-2', name='联动二', account='TesterB', chat='-100201', total_count=1, batch_size=1, order='sequential', join_checkin=True),
                    _valid_task(id='unlnk', name='未联动', account='TesterA', chat='-100101', total_count=1, batch_size=1, join_checkin=False),
                ], cfg_linked)
                enq = svc_q.enqueue_checkin_tasks(cfg_linked, asyncio.get_running_loop(), visible_ok=False, triggered_by_checkin=True)
                self.assertEqual(enq['queued'], 2)
                self.assertEqual(enq['task_ids'], ['lnk-1', 'lnk-2'])
                for _ in range(200):
                    if not svc_q.active and not svc_q._pending_queue:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(svc_q.summary()['status'], 'completed')
                self.assertEqual(len(script_q['sent']), 3)
                st_q = svc_q.get_payload(cfg_linked)
                self.assertEqual(st_q['today_task_counts'].get('lnk-1'), 2)
                self.assertEqual(st_q['today_task_counts'].get('lnk-2'), 1)
                self.assertNotIn('unlnk', st_q['today_task_counts'])

        asyncio.run(_linked_checks())

        # 6) GUI routes: preset_id start and run_checkin_linked HTTP endpoints
        self.svc.save_tasks([
            _valid_task(id='api-lnk-1', name='接口联动预设', account='TesterA', chat='-100101', total_count=1, batch_size=1, join_checkin=True),
        ], self.cfg)
        st_api = self.client.get('/api/status').get_json()
        self.assertTrue(any(t['id'] == 'api-lnk-1' and t['join_checkin'] for t in st_api['messager']['tasks_summary']))
        r_linked = self.client.post('/api/messager/run_checkin_linked', json={'account': 'TesterA', 'show_browser': False})
        self.assertEqual(r_linked.status_code, 202)
        deadline2 = time.monotonic() + 5.0
        while self.svc.active and time.monotonic() < deadline2:
            time.sleep(0.02)
        self.assertEqual(self.svc.summary()['status'], 'completed')
        self.client.post('/api/messager/tasks', json={'tasks': [_valid_task(id='api-preset-run', account='TesterB', chat='-100201', total_count=1, batch_size=1)]})
        r_preset = self.client.post('/api/messager/start', json={'preset_id': 'api-preset-run', 'show_browser': False})
        self.assertEqual(r_preset.status_code, 202)
        deadline3 = time.monotonic() + 5.0
        while self.svc.active and time.monotonic() < deadline3:
            time.sleep(0.02)
        self.assertEqual(self.svc.summary()['status'], 'completed')

    def test_cleanup_accumulates_deleted_count_continue_api_and_no_cache_headers(self):
        # 1) cleanup_pending_deletes preserves and accumulates existing deleted_count
        self.svc_script['deleted'] = []
        with self.svc._lock:
            self.svc._state['deleted_count'] = 5
            self.svc._state['pending_deletes'] = [
                {
                    'id': 'acc-1', 'mid': '891', 'text': '一',
                    'sent_ts': time.time() - 30, 'due_ts': time.time() - 5,
                    'account': 'TesterA', 'chat': '-100101', 'title': 'Demo Group',
                    'folder': '', 'is_forum': False, 'topic': '', 'topic_id': '',
                    'index': 1, 'attempts': 0,
                },
                {
                    'id': 'acc-2', 'mid': '892', 'text': '二',
                    'sent_ts': time.time() - 25, 'due_ts': time.time() - 2,
                    'account': 'TesterA', 'chat': '-100101', 'title': 'Demo Group',
                    'folder': '', 'is_forum': False, 'topic': '', 'topic_id': '',
                    'index': 2, 'attempts': 0,
                },
            ]
            self.svc._save_state()
        r_cl = self.client.post('/api/messager/cleanup', json={})
        self.assertEqual(r_cl.status_code, 202)
        for _ in range(150):
            if not self.svc.active:
                break
            time.sleep(0.02)
        self.assertEqual(self.svc.summary()['status'], 'completed')
        self.assertEqual(self.svc.summary()['deleted_count'], 7)

        # 2) Breakpoint continuation via POST /api/messager/continue resumes stopped/failed task seamlessly
        msgs = ['第一句', '第二句', '第三句', '第四句', '第五句']
        r_start = self.client.post('/api/messager/start', json=_valid_task(
            account='TesterA', chat='-100101', total_count=5, batch_size=1, order='sequential',
            messages=msgs, interval_min_seconds=3, interval_max_seconds=3, rest_min_seconds=10, rest_max_seconds=10,
        ))
        self.assertEqual(r_start.status_code, 202)
        for _ in range(150):
            if self.svc.summary()['sent_count'] >= 2:
                break
            time.sleep(0.02)
        r_stop = self.client.post('/api/messager/stop', json={})
        self.assertEqual(r_stop.status_code, 200)
        for _ in range(150):
            if not self.svc.active:
                break
            time.sleep(0.02)
        mid_sum = self.svc.summary()
        self.assertEqual(mid_sum['status'], 'stopped')
        sent_before = mid_sum['sent_count']
        self.assertGreaterEqual(sent_before, 2)
        self.assertLess(sent_before, 5)
        self.assertTrue(mid_sum['can_continue'])
        self.assertEqual(mid_sum['remaining_count'], 5 - sent_before)

        # Manual cleanup while stopped with remaining messages must preserve stopped & can_continue=True
        with self.svc._lock:
            self.svc._state['pending_deletes'] = [{
                'id': 'stop-cl-1', 'mid': '891', 'text': '一',
                'sent_ts': time.time() - 30, 'due_ts': time.time() - 5,
                'account': 'TesterA', 'chat': '-100101', 'title': 'Demo Group',
                'folder': '', 'is_forum': False, 'topic': '', 'topic_id': '',
                'index': 1, 'attempts': 0,
            }]
            self.svc._save_state()
        r_mid_cl = self.client.post('/api/messager/cleanup', json={})
        self.assertEqual(r_mid_cl.status_code, 202)
        for _ in range(150):
            if not self.svc.active:
                break
            time.sleep(0.02)
        after_cl = self.svc.summary()
        self.assertEqual(after_cl['status'], 'stopped')
        self.assertTrue(after_cl['can_continue'])
        self.assertEqual(after_cl['remaining_count'], 5 - sent_before)

        r_cont = self.client.post('/api/messager/continue', json={'show_browser': False})
        self.assertEqual(r_cont.status_code, 202)
        for _ in range(250):
            if not self.svc.active:
                break
            time.sleep(0.02)
        end_sum = self.svc.summary()
        self.assertEqual(end_sum['status'], 'completed')
        self.assertEqual(end_sum['sent_count'], 5)
        self.assertFalse(end_sum['can_continue'])
        all_logs = self.client.get('/api/messager').get_json()['state']['logs']
        self.assertEqual([item['text'] for item in all_logs[-5:]], msgs)

        # 3) HTML/static no-store headers, versioned assets & /api/status.version
        r_root = self.client.get('/')
        self.assertEqual(r_root.status_code, 200)
        self.assertEqual(r_root.headers.get('Cache-Control'), 'no-store')
        html_body = r_root.get_data(as_text=True)
        self.assertIn('/static/app.js?v=', html_body)
        self.assertIn('/static/app.css?v=', html_body)
        for static_path in ('/static/app.js', '/static/messager.js'):
            r_js = self.client.get(static_path)
            try:
                self.assertEqual(r_js.status_code, 200)
                self.assertEqual(r_js.headers.get('Cache-Control'), 'no-store')
            finally:
                r_js.close()
        st_ver = self.client.get('/api/status').get_json().get('version')
        self.assertEqual(st_ver, gui._app_version())

    def test_v150_reservations_strict_end_antidup_and_run_lock(self):
        tz = ZoneInfo('Asia/Hong_Kong')

        # 1) Reserve & rename preset via HTTP routes, verify /api/automation & upcoming_reservations, trigger once & auto-reset
        corpus = [f'第{i}条测试语句用于验证防重效果' for i in range(1, 13)]
        save_res = self.client.post('/api/messager/tasks', json={
            'tasks': [_valid_task(
                id='res-once',
                name='预约测试初始名',
                messages=corpus,
                total_count=4,
                batch_size=2,
                order='random',
                windows_enabled=True,
                windows=[{'id': 'w1', 'start_time': '14:00', 'end_time': '16:00', 'count': 4, 'daily_enabled': False}],
            )]
        })
        self.assertEqual(save_res.status_code, 200)

        ren_res = self.client.post('/api/messager/presets/rename', json={'id': 'res-once', 'name': '下午定点播报方案'})
        self.assertEqual(ren_res.status_code, 200)
        self.assertEqual(ren_res.get_json()['tasks'][0]['name'], '下午定点播报方案')

        with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 4, 13, 30, 0, tzinfo=tz)):
            r_res = self.client.post('/api/messager/reserve', json={
                'preset_id': 'res-once',
                'start_time': '14:00',
                'end_time': '15:00',
                'count': 3,
                'schedule_mode': 'once',
            })
            self.assertEqual(r_res.status_code, 200)
            payload = r_res.get_json()
            self.assertEqual(len(payload['upcoming_reservations']), 1)
            self.assertEqual(payload['upcoming_reservations'][0]['schedule_mode'], 'once')
            self.assertEqual(payload['upcoming_reservations'][0]['anchor_date'], '2026-12-04')
            auto_res = self.client.get('/api/automation').get_json()
            self.assertTrue(any(w.get('schedule_mode') == 'once' and '下午定点播报方案' in str(w.get('name') or '') for w in auto_res['messager_windows']))

        # Cancel and re-reserve to verify manual reset & clearing
        r_cancel = self.client.post('/api/messager/reserve', json={'preset_id': 'res-once', 'action': 'cancel'})
        self.assertEqual(r_cancel.status_code, 200)
        self.assertEqual(r_cancel.get_json()['upcoming_reservations'], [])

        # Run once-window trigger inside isolated service at 14:10 -> consumes once & stores recent_sent_texts
        async def _once_and_cap_checks():
            root2 = self.root / 'v150'
            root2.mkdir(parents=True, exist_ok=True)
            script2 = {'calls': [], 'sent': [], 'events': []}

            async def fast_sleep(_):
                await asyncio.sleep(0)

            auth_helpers.grant_test_messager_auth(root2, ['TesterA'])
            svc2 = messager.MessagerService(
                lambda: self.cfg, lambda: False,
                base_dir=root2,
                engine_factory=lambda acc, cfg: FakeEngine(script2),
                sleep_fn=fast_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
                rng=random.Random(123),
            )
            svc2.save_tasks([_valid_task(
                id='once-run',
                name='单次自动方案',
                messages=corpus,
                total_count=4,
                batch_size=4,
                order='random',
                windows_enabled=True,
                windows=[{
                    'id': 'w-once',
                    'start_time': '14:00',
                    'end_time': '15:00',
                    'count': 4,
                    'schedule_mode': 'once',
                    'once_enabled': True,
                    'once_anchor_date': '2026-12-04',
                }],
            )], self.cfg)
            loop = asyncio.get_running_loop()
            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 4, 14, 10, 0, tzinfo=tz)):
                self.assertTrue(svc2.scheduler_tick(loop, visible_ok=False))
                for _ in range(150):
                    if not svc2.active:
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual(svc2.summary(self.cfg)['status'], 'completed')
            self.assertEqual(svc2.summary(self.cfg)['sent_count'], 4)
            # Verify once flag was auto-reset to manual so it will never re-fire next day
            saved_after = messager.load_tasks(self.cfg, base_dir=root2)
            self.assertEqual(saved_after[0]['windows'][0]['schedule_mode'], 'manual')
            self.assertFalse(saved_after[0]['once_enabled'])

            # Run again next day with same 12-line pool -> avoid_recent ensures zero overlap on first 8 messages
            svc2.start_preset('once-run', self.cfg, loop, visible_ok=False, ignore_windows=True)
            for _ in range(150):
                if not svc2.active:
                    break
                await asyncio.sleep(0.01)
            first_batch = set(script2['sent'][:4])
            second_batch = set(script2['sent'][4:8])
            self.assertEqual(len(first_batch & second_batch), 0)

            # 2) Strict end_time cutoff during rest/interval sleep
            clock = [datetime(2026, 12, 4, 15, 59, 50, tzinfo=tz)]
            script_cap = {'calls': [], 'sent': [], 'events': []}

            async def clock_sleep(sec):
                clock[0] = clock[0] + messager.timedelta(seconds=max(0.0, float(sec)))
                await asyncio.sleep(0)

            auth_helpers.grant_test_messager_auth(root2 / 'cap', ['TesterA'])
            svc_cap = messager.MessagerService(
                lambda: self.cfg, lambda: False,
                base_dir=root2 / 'cap',
                engine_factory=lambda acc, cfg: FakeEngine(script_cap),
                sleep_fn=clock_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
            )
            with patch.object(messager, 'local_now', side_effect=lambda *_: clock[0]):
                svc_cap.start(_valid_task(
                    id='cap-win',
                    messages=corpus,
                    total_count=3,
                    batch_size=2,
                    interval_min_seconds=3,
                    interval_max_seconds=3,
                    rest_min_seconds=300,
                    rest_max_seconds=300,
                    windows_enabled=True,
                    windows=[{'id': 'wc', 'start_time': '15:00', 'end_time': '16:00', 'count': 3, 'daily_enabled': False}],
                ), self.cfg, loop, visible_ok=False)
                for _ in range(150):
                    if not svc_cap.active:
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual(svc_cap.summary(self.cfg)['status'], 'completed')
            self.assertLessEqual(svc_cap.summary(self.cfg)['sent_count'], 2)
            self.assertLessEqual(clock[0], datetime(2026, 12, 4, 16, 0, 1, tzinfo=tz))

            # 3) messager-run.lock prevents second caller from marking live state interrupted
            run_dir = root2 / 'lockprobe'
            (run_dir / 'data').mkdir(parents=True, exist_ok=True)
            messager.atomic_write(messager._state_file(run_dir), json.dumps({'run_id': 'live1', 'status': 'running'}, ensure_ascii=False))
            lk = messager.FileLock(messager._run_lock_file(run_dir)).acquire()
            try:
                loaded_busy = messager.load_runtime_state(base_dir=run_dir, recover=True)
                self.assertEqual(loaded_busy['status'], 'running')
            finally:
                lk.release()
            loaded_free = messager.load_runtime_state(base_dir=run_dir, recover=True)
            self.assertEqual(loaded_free['status'], 'interrupted')

            # 4) Terminal failed check-in without catch_up must not freeze messager for 30 min
            sch_cfg = copy.deepcopy(self.cfg)
            sch_cfg['schedule'] = {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong', 'catch_up': False}
            sch_dir = root2 / 'schfail'
            (sch_dir / 'data').mkdir(parents=True, exist_ok=True)
            messager.atomic_write(sch_dir / 'data' / 'schedule-state.json', json.dumps({'last_date': '2026-12-04', 'status': 'failed'}))
            wait_sec = messager.checkin_buffer_wait_seconds(sch_cfg, now_dt=datetime(2026, 12, 4, 9, 10, 0, tzinfo=tz), base_dir=sch_dir)
            self.assertEqual(wait_sec, 0.0)

        asyncio.run(_once_and_cap_checks())

    def test_v151_reserve_without_count_preserves_preset_and_manual_gap_cancel(self):
        tz = ZoneInfo('Asia/Hong_Kong')
        corpus = [f'第 {i} 句测试匿名日常发言内容' for i in range(1, 15)]
        # 1) Whole-scheme reservation does NOT turn on windows_enabled or alter total_count / sub-windows
        self.svc.save_tasks([_valid_task(
            id='auto-cnt',
            name='解耦方案预约预设',
            messages=corpus,
            total_count=85,
            windows_enabled=False,
            windows=[{'id': 'win-1', 'start_time': '20:00', 'end_time': '22:00', 'count': 30, 'daily_enabled': False}],
        )], self.cfg)
        with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 5, 19, 0, 0, tzinfo=tz)):
            r1 = self.svc.reserve_preset('auto-cnt', self.cfg, start_time='20:00', end_time='20:05', schedule_mode='once')
        self.assertFalse(r1['reserved_task']['windows_enabled'])
        self.assertEqual(r1['reserved_task']['total_count'], 85)
        self.assertTrue(r1['reserved_task']['reservation']['enabled'])
        self.assertEqual(r1['reserved_task']['reservation']['start_time'], '20:00')
        self.assertEqual(r1['reserved_task']['reservation']['end_time'], '20:05')

        # 2) Multi-window preset reserves weekly/daily scheme start window without touching its sub-windows
        self.svc.save_tasks([_valid_task(
            id='multi-keep',
            name='双时段方案',
            messages=corpus,
            total_count=40,
            windows_enabled=True,
            windows=[
                {'id': 'w1', 'start_time': '12:00', 'end_time': '14:00', 'count': 15, 'min_count': 10, 'schedule_mode': 'daily', 'daily_enabled': True},
                {'id': 'w2', 'start_time': '20:00', 'end_time': '22:00', 'count': 25, 'min_count': 15, 'schedule_mode': 'daily', 'daily_enabled': True},
            ],
        )], self.cfg)
        with self.svc._lock:
            self.svc._state['daily_runs'] = {
                'multi-keep::w1': {'last_date': '2026-12-05', 'status': 'started'},
                'multi-keep::w2': {'last_date': '2026-12-05', 'status': 'started'},
            }
            self.svc._save_state()
        with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 5, 19, 0, 0, tzinfo=tz)):
            r_multi = self.svc.reserve_preset('multi-keep', self.cfg, start_time='20:10', end_time='20:40', schedule_mode='daily')
        self.assertEqual(len(r_multi['reserved_task']['windows']), 2)
        self.assertEqual(r_multi['reserved_task']['windows'][0]['count'], 15)
        self.assertEqual(r_multi['reserved_task']['windows'][1]['count'], 25)
        self.assertEqual(r_multi['reserved_task']['windows'][1]['start_time'], '20:00')
        self.assertIn('multi-keep::w1', r_multi['daily_runs'])
        self.assertIn('multi-keep::w2', r_multi['daily_runs'])

        # 3) Cancelling (switching to manual) succeeds even if checkin schedule later conflicts with that window
        cfg_sched = copy.deepcopy(self.cfg)
        cfg_sched['schedule'] = {'enabled': True, 'time': '20:15', 'timezone': 'Asia/Hong_Kong'}
        r_cancel = self.svc.reserve_preset('multi-keep', cfg_sched, schedule_mode='manual', window_id='w2')
        self.assertEqual(r_cancel['reserved_task']['windows'][1]['schedule_mode'], 'manual')
        ren_ok = self.svc.rename_preset('multi-keep', '改名不被手动时段阻塞', cfg_sched)
        self.assertEqual(ren_ok['tasks'][0]['name'], '改名不被手动时段阻塞')

    def test_v152_decoupled_weekly_reservation_min_count_and_eta(self):
        tz = ZoneInfo('Asia/Hong_Kong')
        corpus = [f'匿名日常消息第 {i} 条用于验证周几预约与最低条数' for i in range(1, 20)]

        # 1) Weekly reservation resolution & cross-midnight anchor + rollover after claimed_date
        res_weekly = messager.normalize_scheme_reservation({
            'enabled': True,
            'schedule_mode': 'weekly',
            'weekdays': [1, 3, 5],
            'start_time': '23:30',
            'end_time': '00:30',
            'random_start': False,
        })
        # 2026-12-07 is Monday (weekday=1)
        a1, _, _, t1, act1, due1, exp1 = messager.resolve_next_scheme_reservation(
            'wk-1', res_weekly, datetime(2026, 12, 7, 23, 45, 0, tzinfo=tz),
        )
        self.assertEqual(a1, '2026-12-07')
        self.assertTrue(act1 and due1 and not exp1)
        # Tuesday 00:15 still hits Monday's active cross-midnight window
        a2, _, _, _, act2, due2, _ = messager.resolve_next_scheme_reservation(
            'wk-1', res_weekly, datetime(2026, 12, 8, 0, 15, 0, tzinfo=tz),
        )
        self.assertEqual(a2, '2026-12-07')
        self.assertTrue(act2 and due2)
        # Once Monday 2026-12-07 is claimed, next match advances to Wednesday 2026-12-09
        a3, _, _, _, act3, _, _ = messager.resolve_next_scheme_reservation(
            'wk-1', res_weekly, datetime(2026, 12, 8, 0, 15, 0, tzinfo=tz), claimed_date='2026-12-07',
        )
        self.assertEqual(a3, '2026-12-09')
        self.assertFalse(act3)

        # Weekly without weekdays must fail validation
        with self.assertRaisesRegex(ValueError, '至少选择一天'):
            messager.normalize_scheme_reservation({'enabled': True, 'schedule_mode': 'weekly', 'weekdays': [], 'start_time': '20:00', 'end_time': '20:30'})

        # 2) Short start window (5 min) triggers long scheme and lets ALL messages finish past end_time without cutting off
        async def _run_weekly_and_min_count():
            root3 = self.root / 'v152'
            root3.mkdir(parents=True, exist_ok=True)
            clock = [datetime(2026, 12, 9, 20, 2, 0, tzinfo=tz)]  # Wednesday 20:02 inside 20:00-20:05 start window
            script3 = {'calls': [], 'sent': [], 'events': []}

            async def clock_sleep(sec):
                clock[0] = clock[0] + messager.timedelta(seconds=max(0.0, float(sec)))
                await asyncio.sleep(0)

            auth_helpers.grant_test_messager_auth(root3, ['TesterA'])
            svc3 = messager.MessagerService(
                lambda: self.cfg, lambda: False,
                base_dir=root3,
                engine_factory=lambda acc, cfg: FakeEngine(script3),
                sleep_fn=clock_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
                rng=random.Random(7),
            )
            svc3.save_tasks([_valid_task(
                id='wk-run',
                name='周三五晚间整套方案',
                messages=corpus,
                total_count=6,
                batch_size=2,
                interval_min_seconds=60,
                interval_max_seconds=60,
                rest_min_seconds=300,
                rest_max_seconds=300,
                windows_enabled=False,
            )], self.cfg)
            with patch.object(messager, 'local_now', side_effect=lambda *_: clock[0]):
                r_res = svc3.reserve_preset(
                    'wk-run', self.cfg,
                    start_time='20:00', end_time='20:05',
                    schedule_mode='weekly', weekdays=[3, 5], random_start=False,
                )
                self.assertFalse(r_res['reserved_task']['windows_enabled'])
                self.assertEqual(r_res['reserved_task']['reservation']['weekdays'], [3, 5])
                self.assertTrue(r_res['upcoming_reservations'][0]['estimated_finish_at'])

                loop = asyncio.get_running_loop()
                self.assertTrue(svc3.scheduler_tick(loop, visible_ok=False))
                for _ in range(200):
                    if not svc3.active:
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual(svc3.summary(self.cfg)['status'], 'completed')
            self.assertEqual(svc3.summary(self.cfg)['sent_count'], 6)
            # Finished well after 20:05 start-window end because start window does not cut off whole scheme
            self.assertGreater(clock[0], datetime(2026, 12, 9, 20, 10, 0, tzinfo=tz))

            # 3) Sub-window min_count validation: count < min_count, late start < min_count, and runtime unmet condition
            with self.assertRaisesRegex(ValueError, '不能少于其数量条件'):
                messager.validate_messager_task(_valid_task(
                    total_count=10, windows_enabled=True,
                    windows=[{'id': 'w1', 'start_time': '20:00', 'end_time': '22:00', 'count': 4, 'min_count': 6}],
                ), self.cfg, for_start=False)

            with self.assertRaisesRegex(ValueError, '无法满足「不少于 5 条」条件'):
                messager.validate_messager_task(
                    _valid_task(
                        total_count=10, interval_min_seconds=10, interval_max_seconds=10,
                        windows_enabled=True,
                        windows=[{'id': 'w1', 'start_time': '20:00', 'end_time': '20:10', 'count': 10, 'min_count': 5}],
                    ),
                    self.cfg,
                    now_dt=datetime(2026, 12, 9, 20, 9, 30, tzinfo=tz),
                    for_start=True,
                )

            # Runtime unmet condition when send_error/cooldown cuts a window short before min_count
            clock_unmet = [datetime(2026, 12, 9, 20, 0, 0, tzinfo=tz)]
            script_unmet = {
                'calls': [], 'sent': [], 'events': [],
                'post_risk_seq': [None, {'kind': 'slow_mode', 'wait_seconds': 500, 'reason': '慢速 500s'}],
            }

            async def clock_sleep2(sec):
                clock_unmet[0] = clock_unmet[0] + messager.timedelta(seconds=max(0.0, float(sec)))
                await asyncio.sleep(0)

            auth_helpers.grant_test_messager_auth(root3 / 'unmet', ['TesterA'])
            svc_unmet = messager.MessagerService(
                lambda: self.cfg, lambda: False,
                base_dir=root3 / 'unmet',
                engine_factory=lambda acc, cfg: FakeEngine(script_unmet),
                sleep_fn=clock_sleep2, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
            )
            with patch.object(messager, 'local_now', side_effect=lambda *_: clock_unmet[0]):
                svc_unmet.start(_valid_task(
                    id='unmet-win',
                    messages=corpus,
                    total_count=5,
                    batch_size=1,
                    interval_min_seconds=5,
                    interval_max_seconds=5,
                    rest_min_seconds=10,
                    rest_max_seconds=10,
                    windows_enabled=True,
                    windows=[{'id': 'w1', 'start_time': '20:00', 'end_time': '20:02', 'count': 5, 'min_count': 4}],
                ), self.cfg, asyncio.get_running_loop(), visible_ok=False)
                for _ in range(150):
                    if not svc_unmet.active:
                        break
                    await asyncio.sleep(0.01)
            sum_unmet = svc_unmet.summary(self.cfg)
            self.assertEqual(sum_unmet['status'], 'completed')
            self.assertEqual(sum_unmet['sent_count'], 2)
            self.assertTrue(any('未达不少于 4 条条件' in msg for msg in sum_unmet['unmet_conditions']), sum_unmet)

        asyncio.run(_run_weekly_and_min_count())

    def test_v151_send_batch_records_post_risk_and_raises_draft_warning(self):
        class PostSlowEngine(FakeEngine):
            def __init__(self, script):
                super().__init__(script)
                self.last_draft_warning = '草稿未恢复'
                self._post_checked = False

            async def send_text(self, text):
                await super().send_text(text)

            async def detect_send_restriction(self, *, since_ts=None, check_popups=False):
                if check_popups and self.script['sent'] and not self._post_checked:
                    self._post_checked = True
                    return {'kind': 'slow_mode', 'official_risk': False, 'subkind': 'slow_mode', 'wait_seconds': 20, 'reason': '慢速 20s'}
                return None

        async def _run():
            script = {'calls': [], 'sent': [], 'events': []}
            eng = PostSlowEngine(script)
            auth_helpers.grant_test_messager_auth(self.root / 'batchfix', ['TesterA'])
            svc = messager.MessagerService(
                lambda: self.cfg, lambda: False, base_dir=self.root / 'batchfix',
                engine_factory=lambda acc, cfg: eng, sleep_fn=asyncio.sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
            )
            task = _valid_task(id='post-risk', messages=[f'语句 {i} 测试防丢账与草稿检查' for i in range(1, 10)], total_count=5, delete_after_enabled=True, delete_after_seconds=60)
            deck = messager.MessageDeck(task['messages'], order='sequential')
            with self.assertRaisesRegex(messager.RiskHaltError, '原草稿恢复需要人工核对'):
                await svc._send_batch(task, deck, 0, None)
            self.assertEqual(svc._state['sent_count'], 1)
            self.assertEqual(len(svc._state['pending_deletes']), 1)

        asyncio.run(_run())

    def test_v160_multi_account_parallel_and_independent_controls(self):
        async def fast_sleep(_):
            await asyncio.sleep(0)

        async def _run():
            gate_a = asyncio.Event()
            gate_b = asyncio.Event()
            both_entered = asyncio.Event()
            sent_first_a = asyncio.Event()
            entered = []

            class ParallelEngine(FakeEngine):
                def __init__(self, acc_name):
                    super().__init__({'calls': [], 'sent': [], 'events': []})
                    self.acc_name = acc_name

                async def open_chat(self, *args, **kwargs):
                    await super().open_chat(*args, **kwargs)
                    entered.append(self.acc_name)
                    if {'TesterA', 'TesterB'}.issubset(set(entered)):
                        both_entered.set()
                    if self.acc_name == 'TesterA':
                        await asyncio.wait_for(gate_a.wait(), timeout=2.0)
                    else:
                        await asyncio.wait_for(gate_b.wait(), timeout=2.0)

                async def send_text(self, text):
                    res = await super().send_text(text)
                    if self.acc_name == 'TesterA':
                        sent_first_a.set()
                    return res

            auth_helpers.grant_test_messager_auth(self.root / 'multi', ['TesterA', 'TesterB'])
            svc = messager.MessagerService(
                lambda: {**CFG_BASE, 'messager_max_concurrency': 3},
                lambda: False,
                base_dir=self.root / 'multi',
                engine_factory=lambda acc, cfg: ParallelEngine(acc['name']),
                sleep_fn=fast_sleep,
                post_send_settle=0.0,
                pre_send_settle=(0.0, 0.0),
            )
            svc.start(_valid_task(id='ta', account='TesterA', chat='-100101', total_count=2, batch_size=1), CFG_BASE, asyncio.get_running_loop(), visible_ok=False)
            svc.start(_valid_task(id='tb', account='TesterB', chat='-100201', total_count=2, batch_size=1), CFG_BASE, asyncio.get_running_loop(), visible_ok=False)

            await asyncio.wait_for(both_entered.wait(), timeout=2.0)
            sum_mid = svc.summary(CFG_BASE)
            self.assertEqual(set(sum_mid['active_accounts']), {'TesterA', 'TesterB'})
            self.assertEqual(sum_mid['active_count'], 2)

            with self.assertRaisesRegex(RuntimeError, 'TesterA'):
                svc.start(_valid_task(id='ta2', account='TesterA', chat='-100102'), CFG_BASE, asyncio.get_running_loop(), visible_ok=False)

            # 放行 TesterA 发出首条后再单独暂停，确保其以 1/2 中途暂停（首条前复查已修复不会误发）
            gate_a.set()
            await asyncio.wait_for(sent_first_a.wait(), timeout=2.0)
            pause_a = svc.pause(account='TesterA')
            self.assertTrue(pause_a['ok'])
            gate_b.set()
            for _ in range(100):
                runs = {r['account']: r for r in svc.summary(CFG_BASE)['runs']}
                if runs.get('TesterB', {}).get('status') == 'completed' and runs.get('TesterA', {}).get('status') == 'paused':
                    break
                await asyncio.sleep(0.01)
            runs = {r['account']: r for r in svc.summary(CFG_BASE)['runs']}
            self.assertEqual(runs['TesterB']['status'], 'completed')
            self.assertEqual(runs['TesterA']['status'], 'paused')

            svc.stop(account='TesterA')
            for _ in range(100):
                if not svc.active:
                    break
                await asyncio.sleep(0.01)
            runs_after = {r['account']: r for r in svc.summary(CFG_BASE)['runs']}
            self.assertEqual(runs_after['TesterA']['status'], 'stopped')
            self.assertTrue(runs_after['TesterA']['can_continue'])

            svc.continue_unfinished(CFG_BASE, asyncio.get_running_loop(), visible_ok=False, account='TesterA')
            await svc.wait_all_done()
            runs_done = {r['account']: r for r in svc.summary(CFG_BASE)['runs']}
            self.assertEqual(runs_done['TesterA']['status'], 'completed')
            self.assertEqual(runs_done['TesterA']['sent_count'], 2)
            self.assertEqual(runs_done['TesterB']['sent_count'], 2)

        asyncio.run(_run())

    def test_v160_halted_risk_triggers_messager_notification(self):
        async def fast_sleep(_):
            await asyncio.sleep(0)

        async def _run():
            class FrozenEngine(FakeEngine):
                async def send_text(self, text):
                    raise AccountFrozenError('您的账号已被冻结')

            sent_alerts = []
            cfg_noti = {
                **CFG_BASE,
                'notifications': {'enabled': True, 'only_on_issues': True, 'messager_alerts': True},
            }
            auth_helpers.grant_test_messager_auth(self.root / 'notify_halt', ['TesterA'])
            svc = messager.MessagerService(
                lambda: cfg_noti, lambda: False,
                base_dir=self.root / 'notify_halt',
                engine_factory=lambda acc, cfg: FrozenEngine({'calls': [], 'sent': [], 'events': []}),
                sleep_fn=fast_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
            )
            with patch('core.notifications.get_key', return_value='SCT' + 'x' * 24), \
                 patch('core.notifications.send', side_effect=lambda title, desp='', **kw: sent_alerts.append((title, desp, kw)) or {'ok': True}):
                svc.start(_valid_task(id='halt1', account='TesterA', chat='-100101', total_count=2), cfg_noti, asyncio.get_running_loop(), visible_ok=False)
                await svc.wait_all_done()
            self.assertEqual(svc.summary(cfg_noti)['status'], 'halted_risk')
            self.assertTrue(any('熔断' in t or '风控' in t for t, _, _ in sent_alerts), sent_alerts)

        asyncio.run(_run())

    def test_v164_checkin_linked_respects_reservation_times_queues_same_account_and_multi_account_cleanup(self):
        tz = ZoneInfo('Asia/Hong_Kong')

        async def fast_sleep(_):
            await asyncio.sleep(0)

        async def _run():
            script_by_acc = {
                'TesterA': {'calls': [], 'sent': [], 'events': []},
                'TesterB': {'calls': [], 'sent': [], 'events': []},
            }
            auth_helpers.grant_test_messager_auth(self.root / 'v164_sched', ['TesterA', 'TesterB'])
            svc = messager.MessagerService(
                lambda: self.cfg, lambda: False,
                base_dir=self.root / 'v164_sched',
                engine_factory=lambda acc, cfg: FakeEngine(script_by_acc[acc['name']]),
                sleep_fn=fast_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
            )
            # Save two join_checkin=True tasks:
            # 1) Whole-scheme weekly reservation on Wed/Fri 20:00-20:20
            # 2) Timed window task at 21:00-22:00 (join_checkin=True, manual window auto-treated as daily scheduled)
            svc.save_tasks([
                _valid_task(
                    id='res-wk', name='周三五晚间方案', account='TesterA', chat='-100101',
                    total_count=2, batch_size=2, join_checkin=True,
                ),
                _valid_task(
                    id='win-lnk', name='每晚九点联动方案', account='TesterB', chat='-100201',
                    total_count=2, batch_size=2, join_checkin=True,
                    windows_enabled=True,
                    windows=[{'id': 'w1', 'start_time': '21:00', 'end_time': '22:00', 'count': 2, 'schedule_mode': 'manual'}],
                ),
            ], self.cfg)
            loop = asyncio.get_running_loop()

            # Monday 2026-12-07 09:05: reserve res-wk for Wed(3) & Fri(5) 20:00-20:20
            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 7, 9, 5, 0, tzinfo=tz)):
                svc.reserve_preset('res-wk', self.cfg, start_time='20:00', end_time='20:20', schedule_mode='weekly', weekdays=[3, 5], random_start=False)
                # Check-in completes on Monday morning -> NEITHER task may fire early!
                enq_mon = svc.enqueue_checkin_tasks(self.cfg, loop, visible_ok=False, triggered_by_checkin=True)
                self.assertEqual(enq_mon['queued'], 0)
                self.assertEqual(enq_mon['deferred'], 2)
                self.assertEqual(script_by_acc['TesterA']['sent'], [])
                self.assertEqual(script_by_acc['TesterB']['sent'], [])

            # Wednesday 2026-12-09 09:05: check-in completes on reservation day morning -> still must wait until 20:00 / 21:00!
            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 9, 9, 5, 0, tzinfo=tz)):
                enq_wed_am = svc.enqueue_checkin_tasks(self.cfg, loop, visible_ok=False, triggered_by_checkin=True)
                self.assertEqual(enq_wed_am['queued'], 0)
                self.assertEqual(enq_wed_am['deferred'], 2)
                self.assertFalse(svc.scheduler_tick(loop, visible_ok=False))
                self.assertEqual(script_by_acc['TesterA']['sent'], [])

            # Wednesday 2026-12-09 20:02: scheduler_tick fires res-wk on time
            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 9, 20, 2, 0, tzinfo=tz)):
                self.assertTrue(svc.scheduler_tick(loop, visible_ok=False))
                await svc.wait_all_done()
                self.assertEqual(len(script_by_acc['TesterA']['sent']), 2)
                self.assertEqual(len(script_by_acc['TesterB']['sent']), 0)

            # Wednesday 2026-12-09 21:05: scheduler_tick fires win-lnk on time even without explicit daily_enabled checkbox
            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 9, 21, 5, 0, tzinfo=tz)):
                self.assertTrue(svc.scheduler_tick(loop, visible_ok=False))
                await svc.wait_all_done()
                self.assertEqual(len(script_by_acc['TesterB']['sent']), 2)

            # Same-account overlapping reservations: second reservation queues instead of missing window,
            # while idle TesterB pending deletes & target probe work concurrently without blocking TesterA!
            hold_a = asyncio.Event()

            class GatedAEngine(FakeEngine):
                async def send_text(self, text):
                    if self.acc == 'TesterA' and not hold_a.is_set():
                        await hold_a.wait()
                    return await super().send_text(text)

            script2 = {
                'TesterA': {'calls': [], 'sent': [], 'events': []},
                'TesterB': {'calls': [], 'sent': [], 'events': []},
            }
            auth_helpers.grant_test_messager_auth(self.root / 'v164_overlap', ['TesterA', 'TesterB'])
            svc2 = messager.MessagerService(
                lambda: self.cfg, lambda: False,
                base_dir=self.root / 'v164_overlap',
                engine_factory=lambda acc, cfg: (lambda e: (setattr(e, 'acc', acc['name']), e)[1])(GatedAEngine(script2[acc['name']])),
                sleep_fn=fast_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
            )
            svc2.save_tasks([
                _valid_task(id='ov-1', name='同号预约1', account='TesterA', chat='-100101', total_count=1, batch_size=1),
                _valid_task(id='ov-2', name='同号预约2', account='TesterA', chat='-100102', total_count=1, batch_size=1),
            ], self.cfg)
            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 10, 19, 0, 0, tzinfo=tz)):
                svc2.reserve_preset('ov-1', self.cfg, start_time='20:00', end_time='20:05', schedule_mode='daily', random_start=False)
                svc2.reserve_preset('ov-2', self.cfg, start_time='20:01', end_time='20:05', schedule_mode='daily', random_start=False)

            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 10, 20, 2, 0, tzinfo=tz)):
                # Tick triggers ov-1 immediately and claims+queues ov-2 for TesterA
                self.assertTrue(svc2.scheduler_tick(loop, visible_ok=False))
                self.assertEqual(len(svc2._pending_queues.get('TesterA') or []), 1)
                # While TesterA is actively running, TesterB probe_target and idle-account delete cleanup succeed without conflict!
                probe_b = await svc2.probe_target({'account': 'TesterB', 'chat': '-100201'}, self.cfg)
                self.assertTrue(probe_b['ok'])
                with svc2._lock:
                    svc2._state['pending_deletes'] = [{
                        'id': 'del-b1', 'mid': '501', 'text': '待删B', 'sent_ts': time.time(),
                        'due_ts': svc2._wall_ts() - 5, 'account': 'TesterB', 'chat': '-100201', 'attempts': 0,
                    }]
                    svc2._save_state()
                svc2.cleanup_pending_deletes(self.cfg, loop, visible_ok=False)
                for _ in range(80):
                    if not svc2._cleanup_active_locked():
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(svc2._state.get('pending_deletes'), [])

            # Even after time advances past 20:05 window end (e.g. 20:20), releasing ov-1 drains and completes queued ov-2!
            with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 10, 20, 20, 0, tzinfo=tz)):
                hold_a.set()
                await svc2.wait_all_done()
            self.assertEqual(len(script2['TesterA']['sent']), 2)

        asyncio.run(_run())

    def test_v166_min_count_bool_corrupt_runtime_state_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = copy.deepcopy(CFG_BASE)
            task_bool = {
                'id': 't-bool', 'name': 'BoolMin', 'account': 'TesterA', 'chat': '-100101',
                'total_count': 2, 'batch_size': 1, 'windows_enabled': True,
                'windows': [{'start_time': '09:00', 'end_time': '09:30', 'count': 2, 'min_count': True}],
                'messages': ['甲', '乙'],
            }
            with self.assertRaisesRegex(ValueError, '整数'):
                messager.validate_messager_task(task_bool, cfg, base_dir=root)

            runtime_file = root / 'data' / 'messager-state.json'
            runtime_file.parent.mkdir(parents=True, exist_ok=True)
            runtime_file.write_text('{corrupt json', encoding='utf-8')
            recovered = messager.load_runtime_state(base_dir=root, recover=True)
            self.assertIsInstance(recovered, dict)
            corrupt_backups = list(runtime_file.parent.glob('messager-state.corrupt-*.bak'))
            self.assertTrue(corrupt_backups)

            svc = messager.MessagerService(lambda: cfg, lambda: False, base_dir=root, recover_on_init=False)
            svc.save_tasks([{
                'id': 'keep-1', 'name': '保留任务', 'account': 'TesterA', 'chat': '-100101',
                'total_count': 2, 'batch_size': 1, 'messages': ['一条测试', '二条测试'],
            }], cfg)
            with svc._lock:
                svc._state['recent_sent_texts'] = {'keep-1': ['x'], 'removed-9': ['y']}
                svc._state['task_cursors'] = {'keep-1': 1, 'removed-9': 2}
                svc._save_state()
            svc.save_tasks([{
                'id': 'keep-1', 'name': '保留任务', 'account': 'TesterA', 'chat': '-100101',
                'total_count': 2, 'batch_size': 1, 'messages': ['一条测试', '二条测试'],
            }], cfg)
            with svc._lock:
                self.assertNotIn('removed-9', svc._state['recent_sent_texts'])
                self.assertNotIn('removed-9', svc._state['task_cursors'])

    def test_v167_auto_resume_date_guard_once_reservation_and_stale_summary(self):
        tz = ZoneInfo('Asia/Hong_Kong')
        cfg = copy.deepcopy(CFG_BASE)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) resolve_next_scheme_reservation respects claimed_date & never falls through to weekly error on once mode
            res_once = {'enabled': True, 'schedule_mode': 'once', 'once_anchor_date': '2026-12-09', 'start_time': '20:00', 'end_time': '21:00'}
            now_d = datetime(2026, 12, 9, 20, 5, tzinfo=tz)
            _, _, _, _, act, due, exp = messager.resolve_next_scheme_reservation('t1', res_once, now_d, claimed_date='2026-12-09')
            self.assertFalse(act)
            self.assertFalse(due)
            self.assertTrue(exp)
            res_once_no_anchor = {'enabled': True, 'schedule_mode': 'once', 'start_time': '20:00', 'end_time': '21:00'}
            _, _, _, _, act2, _, exp2 = messager.resolve_next_scheme_reservation('t1', res_once_no_anchor, now_d, claimed_date='2026-12-10')
            self.assertFalse(act2)
            self.assertTrue(exp2)

            # 2) summary with recover_on_init=False downgrades stale running state when lock is free
            state_path = root / 'data' / 'messager-state.json'
            state_path.parent.mkdir(parents=True, exist_ok=True)
            stale_task = _valid_task(id='stale1', account='TesterA', total_count=5)
            state_path.write_text(json.dumps({
                'run_id': 'oldrun',
                'status': 'running',
                'task': stale_task,
                'sent_count': 1,
                'total_count': 5,
                'runs': {
                    'TesterA': {
                        'run_id': 'oldrun',
                        'account': 'TesterA',
                        'status': 'running',
                        'task': stale_task,
                        'sent_count': 1,
                        'total_count': 5,
                        'started_at': '2026-12-09T10:00:00+08:00',
                        'quota_date': '2026-12-09',
                    }
                },
            }, ensure_ascii=False), encoding='utf-8')
            svc_ro = messager.MessagerService(lambda: cfg, lambda: False, base_dir=root, recover_on_init=False)
            snap = svc_ro.summary(cfg)
            self.assertFalse(snap['active'])
            self.assertEqual(snap['runs'][0]['status'], 'interrupted')

            # 3) auto_resume rejects stale yesterday checkpoint and allows same-day non-window segment resume
            class _NoopEngine:
                last_draft_warning = None
                async def launch(self): pass
                async def ensure_login(self): pass
                async def open_chat(self, *a, **kw): pass
                async def detect_send_restriction(self, **kw): return None
                async def snapshot_incoming(self, *a, **kw): return {'peer': '-100101', 'cutoff': 1.0, 'seen': []}
                async def send_text(self, text): return '101'
                async def close(self): pass
                @asynccontextmanager
                async def preserve_draft(self): yield

            async def _fast_sleep(_s):
                await asyncio.sleep(0)

            async def _check_resume():
                auth_helpers.grant_test_messager_auth(root / 'res_test', ['TesterA'])
                svc_res = messager.MessagerService(
                    lambda: cfg, lambda: False, base_dir=root / 'res_test',
                    engine_factory=lambda *a: _NoopEngine(), sleep_fn=_fast_sleep,
                    post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
                )
                loop = asyncio.get_running_loop()
                win_task = _valid_task(
                    id='mix1', account='TesterA', total_count=4,
                    windows_enabled=True,
                    windows=[{'start_time': '20:00', 'end_time': '21:00', 'count': 2}],
                )
                # Write stale interrupted slot from previous day
                stale_dir = root / 'res_test' / 'data'
                stale_dir.mkdir(parents=True, exist_ok=True)
                with svc_res._lock:
                    svc_res._state['runs']['TesterA'] = {
                        'run_id': 'oldday', 'account': 'TesterA', 'status': 'interrupted',
                        'task': win_task, 'sent_count': 1, 'total_count': 4,
                        'quota_date': '2026-12-08', 'window_constrained': False,
                        'started_at': '2026-12-08T10:00:00+08:00',
                    }
                    svc_res._save_state()
                with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 9, 10, 5, tzinfo=tz)):
                    with self.assertRaisesRegex(ValueError, '跨日'):
                        svc_res.continue_unfinished(cfg, loop, visible_ok=False, account='TesterA', auto_resume=True)

                # Same-day immediate segment of mixed task outside sub-window resumes smoothly!
                with svc_res._lock:
                    svc_res._state['runs']['TesterA']['quota_date'] = '2026-12-09'
                    svc_res._state['runs']['TesterA']['started_at'] = '2026-12-09T10:00:00+08:00'
                    svc_res._save_state()
                with patch.object(messager, 'local_now', return_value=datetime(2026, 12, 9, 10, 5, tzinfo=tz)):
                    rid = svc_res.continue_unfinished(cfg, loop, visible_ok=False, account='TesterA', auto_resume=True)
                    self.assertTrue(rid)
                    await svc_res.wait_all_done()

            asyncio.run(_check_resume())

    def test_v168_scheme_reservation_daily_stop_time_cutoff(self):
        tz = ZoneInfo('Asia/Hong_Kong')
        cfg = copy.deepcopy(CFG_BASE)
        corpus = [f'自动停止测试消息 {i}' for i in range(1, 20)]

        # 1) Validation & overnight stop_time resolution
        with self.assertRaisesRegex(ValueError, '格式'):
            messager.normalize_scheme_reservation({
                'enabled': True, 'schedule_mode': 'daily',
                'start_time': '20:00', 'end_time': '20:30', 'stop_time': '25:99',
            })
        with self.assertRaisesRegex(ValueError, '不能与预约开始时间相同'):
            messager.normalize_scheme_reservation({
                'enabled': True, 'schedule_mode': 'daily',
                'start_time': '20:00', 'end_time': '20:30', 'stop_time': '20:00',
            })
        with self.assertRaisesRegex(ValueError, '不能早于预约启动时间窗结束时间'):
            messager.normalize_scheme_reservation({
                'enabled': True, 'schedule_mode': 'daily',
                'start_time': '20:00', 'end_time': '20:30', 'stop_time': '20:15',
            })

        norm_cross = messager.normalize_scheme_reservation({
            'enabled': True, 'schedule_mode': 'daily',
            'start_time': '23:00', 'end_time': '23:20', 'stop_time': '01:30',
        })
        self.assertEqual(norm_cross['stop_time'], '01:30')
        stop_cross_dt = messager.resolve_reservation_stop_dt(
            norm_cross, datetime(2026, 12, 9, 23, 5, tzinfo=tz), tzinfo=tz
        )
        self.assertEqual(stop_cross_dt, datetime(2026, 12, 10, 1, 30, tzinfo=tz))

        # 2) Runtime cutoff stops safely without compressing intervals and still deletes sent messages
        async def _run_cutoff():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                clock = [datetime(2026, 12, 9, 20, 0, 0, tzinfo=tz)]
                sleep_calls = []
                deleted_mids = []
                sent_counter = [0]

                async def clock_sleep(sec):
                    sec_f = max(0.0, float(sec))
                    sleep_calls.append(sec_f)
                    clock[0] = clock[0] + messager.timedelta(seconds=sec_f)
                    await asyncio.sleep(0)

                class _DeleteFakeEngine:
                    last_draft_warning = None
                    def __init__(self):
                        self.last_sent_mids = set()
                    async def launch(self): pass
                    async def ensure_login(self): pass
                    async def open_chat(self, *a, **kw): pass
                    async def detect_send_restriction(self, **kw): return None
                    async def snapshot_incoming(self, *a, **kw): return {'peer': '-100101', 'cutoff': 1.0, 'seen': []}
                    async def send_text(self, text):
                        sent_counter[0] += 1
                        mid = str(500 + sent_counter[0])
                        self.last_sent_mids.add(mid)
                        return mid
                    async def delete_own_message(self, mid, expected_text, *, sent_ts=None, allow_hash_jump=True):
                        deleted_mids.append(str(mid))
                        return {'ok': True, 'status': 'deleted'}
                    async def close(self): pass
                    @asynccontextmanager
                    async def preserve_draft(self): yield

                auth_helpers.grant_test_messager_auth(root, ['TesterA'])
                svc = messager.MessagerService(
                    lambda: cfg, lambda: False, base_dir=root,
                    engine_factory=lambda *a: _DeleteFakeEngine(),
                    sleep_fn=clock_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
                    rng=random.Random(11),
                )
                svc.save_tasks([_valid_task(
                    id='cut1', name='每日最晚停止测试',
                    messages=corpus,
                    total_count=10,
                    batch_size=10,
                    interval_min_seconds=120,
                    interval_max_seconds=120,
                    rest_min_seconds=60,
                    rest_max_seconds=60,
                    windows_enabled=False,
                    delete_after_enabled=True,
                    delete_after_seconds=30,
                )], cfg)
                with patch.object(messager, 'local_now', side_effect=lambda *_: clock[0]):
                    res_set = svc.reserve_preset(
                        'cut1', cfg,
                        start_time='20:00', end_time='20:05', stop_time='20:06',
                        schedule_mode='daily', random_start=False,
                    )
                    self.assertEqual(res_set['reserved_task']['reservation']['stop_time'], '20:06')
                    self.assertEqual(res_set['upcoming_reservations'][0]['stop_time'], '20:06')
                    self.assertTrue(res_set['upcoming_reservations'][0]['stop_at'])

                    # Cancel preserves previous stop_time; explicit empty stop_time clears it
                    res_cancel = svc.reserve_preset('cut1', cfg, schedule_mode='manual')
                    self.assertEqual(res_cancel['reserved_task']['reservation']['stop_time'], '20:06')
                    res_re = svc.reserve_preset(
                        'cut1', cfg,
                        start_time='20:00', end_time='20:05', stop_time='',
                        schedule_mode='daily', random_start=False,
                    )
                    self.assertEqual(res_re['reserved_task']['reservation']['stop_time'], '')
                    svc.reserve_preset(
                        'cut1', cfg,
                        start_time='20:00', end_time='20:05', stop_time='20:06',
                        schedule_mode='daily', random_start=False,
                    )

                    loop = asyncio.get_running_loop()
                    self.assertTrue(svc.scheduler_tick(loop, visible_ok=False))
                    for _ in range(200):
                        if not svc.active:
                            break
                        await asyncio.sleep(0.01)

                    snap = svc.summary(cfg)
                    self.assertEqual(snap['status'], 'completed')
                    self.assertIn('已到达每日最晚停止时间（20:06）', snap['phase'])
                    self.assertFalse(snap['can_continue'])
                    self.assertLess(snap['sent_count'], 10)
                    self.assertGreaterEqual(snap['sent_count'], 1)
                    self.assertEqual(snap['hard_stop_time'], '20:06')
                    self.assertEqual(snap['deleted_count'], snap['sent_count'])
                    self.assertEqual(snap['pending_delete_count'], 0)
                    self.assertEqual(len(deleted_mids), snap['sent_count'])
                    # Must not compress 120s intra-batch interval when approaching hard_stop_ts
                    # (delete_after=30 splits each ~120s wait into ~30s delete pause + ~90s remainder)
                    self.assertGreaterEqual(len(sleep_calls), 5, sleep_calls)
                    self.assertGreaterEqual(sleep_calls[0] + sleep_calls[1], 115.0, sleep_calls)
                    self.assertGreaterEqual(sleep_calls[2] + sleep_calls[3], 115.0, sleep_calls)
                    self.assertLessEqual(snap['sent_count'], 4)

                    # Stopped by cutoff never triggers auto_resume and skips late scheduler_tick
                    with self.assertRaisesRegex(ValueError, '没有可续发|每日最晚停止时间'):
                        svc.continue_unfinished(cfg, loop, visible_ok=False, account='TesterA', auto_resume=True)
                    clock[0] = datetime(2026, 12, 9, 20, 6, 30, tzinfo=tz)
                    self.assertFalse(svc.scheduler_tick(loop, visible_ok=False))

                    # Also verify stopped_by_cutoff flag explicitly blocks auto_resume even on interrupted status
                    with svc._lock:
                        svc._state['runs']['TesterA']['status'] = 'interrupted'
                        svc._state['runs']['TesterA']['stopped_by_cutoff'] = True
                        svc._save_state()
                    with self.assertRaisesRegex(ValueError, '每日最晚停止时间'):
                        svc.continue_unfinished(cfg, loop, visible_ok=False, account='TesterA', auto_resume=True)

                    # Next day daily reservation starts normally even after previous day's cutoff stop
                    clock[0] = datetime(2026, 12, 10, 20, 1, 0, tzinfo=tz)
                    self.assertTrue(svc.scheduler_tick(loop, visible_ok=False))
                    for _ in range(200):
                        if not svc.active:
                            break
                        await asyncio.sleep(0.01)
                    snap2 = svc.summary(cfg)
                    self.assertEqual(snap2['status'], 'completed')
                    self.assertIn('已到达每日最晚停止时间（20:06）', snap2['phase'])
                    self.assertEqual(snap2['hard_stop_time'], '20:06')

        asyncio.run(_run_cutoff())

    def test_login_required_error_halts_without_transient_retries(self):
        import web_engine

        calls = {'launch': 0, 'ensure_login': 0}

        class LoggedOutEngine(FakeEngine):
            async def launch(self):
                calls['launch'] += 1
                await super().launch()

            async def ensure_login(self):
                calls['ensure_login'] += 1
                raise web_engine.LoginRequiredError('网页版未登录（测试夹具）')

        async def fast_sleep(_):
            await asyncio.sleep(0)

        async def _run():
            script = {'calls': [], 'sent': [], 'events': []}
            auth_helpers.grant_test_messager_auth(self.root / 'login_req', ['TesterA'])
            svc = messager.MessagerService(
                lambda: self.cfg, lambda: False,
                base_dir=self.root / 'login_req',
                engine_factory=lambda acc, cfg: LoggedOutEngine(script),
                sleep_fn=fast_sleep, post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
            )
            task = _valid_task(id='lr-1', account='TesterA', chat='-100101', total_count=2, batch_size=2)
            svc.save_tasks([task], self.cfg)
            loop = asyncio.get_running_loop()
            svc.start(task, self.cfg, loop, visible_ok=False)
            for _ in range(150):
                if not svc.active:
                    break
                await asyncio.sleep(0.01)
            snap = svc.summary(self.cfg)
            self.assertEqual(snap['status'], 'failed')
            self.assertIn('未登录', snap['stop_reason'])
            self.assertEqual(calls['launch'], 1)
            self.assertEqual(calls['ensure_login'], 1)

        asyncio.run(_run())

    def test_elapsed_sec_dst_safe_cfg_cache_and_attach_loop_stop(self):
        import yaml

        # 1) _elapsed_sec measures true elapsed physical seconds across spring-forward DST gap
        ny = ZoneInfo('America/New_York')
        t0 = datetime(2026, 3, 8, 1, 59, 0, tzinfo=ny)
        t1 = datetime(2026, 3, 8, 3, 1, 0, tzinfo=ny)
        self.assertAlmostEqual(messager._elapsed_sec(t1, t0), 120.0, places=3)

        # 2) _safe_cfg uses mtime/size cache when config file is unchanged and reloads on change
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_file = root / 'config.yaml'
            cfg_file.write_text(yaml.safe_dump(CFG_BASE, allow_unicode=True), encoding='utf-8')
            load_calls = []
            orig_yaml_load = config.yaml.safe_load

            def _counting_load(*a, **kw):
                load_calls.append(1)
                return orig_yaml_load(*a, **kw)

            svc = messager.MessagerService(config.read_config, lambda: False, base_dir=root, recover_on_init=False)
            with patch.object(config, 'CONFIG_PATH', cfg_file), patch.object(config.yaml, 'safe_load', side_effect=_counting_load):
                c1 = svc._safe_cfg()
                c2 = svc._safe_cfg()
                self.assertEqual(len(load_calls), 1)
                self.assertEqual(len(c1['accounts']), 2)
                c1['accounts'].append({'name': 'Mutated'})
                self.assertEqual(len(svc._safe_cfg()['accounts']), 2)
                # Touch/modify config triggers cache refresh
                cfg_file.write_text(yaml.safe_dump({**CFG_BASE, 'web_headless': True}, allow_unicode=True), encoding='utf-8')
                c3 = svc._safe_cfg()
                self.assertEqual(len(load_calls), 2)
                self.assertTrue(c3.get('web_headless'))

            # 3) _attach_loop cleans up lock state synchronously when stop_requested was set before attach callback runs
            svc._state['runs']['TesterA'] = {
                'run_id': 'r-stop',
                'status': 'running',
                'account': 'TesterA',
                'chat': '-100101',
                'total_count': 2,
                'sent_count': 0,
            }
            ctx = svc._ctx_for('TesterA')
            ctx['stop_requested'] = True
            created_coros = []
            fake_loop = type('FakeLoop', (), {
                'call_soon_threadsafe': staticmethod(lambda fn: fn()),
                'create_task': staticmethod(lambda c: created_coros.append(c)),
            })()
            svc._loop = fake_loop
            with patch.object(svc, '_finish_locked', wraps=svc._finish_locked) as mock_finish:
                svc._attach_loop('TesterA', 'r-stop', _valid_task(), {'min': 0, 'max': 0}, CFG_BASE)
            self.assertEqual(created_coros, [])
            self.assertEqual(mock_finish.call_count, 1)
            self.assertEqual(mock_finish.call_args.args[0], 'stopped')


class MessagerV180FeaturesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='messager-v180-')
        self.root = Path(self._tmp.name)
        (self.root / 'data' / 'locks').mkdir(parents=True)
        (self.root / 'data' / 'web_profiles').mkdir(parents=True)
        (self.root / 'history').mkdir()
        (self.root / 'logs').mkdir()
        self.cfg = copy.deepcopy(CFG_BASE)
        self.loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._loop_thread.start()
        self.svc_script = {'calls': [], 'sent': [], 'events': []}

        async def fast_sleep(_):
            await asyncio.sleep(0.02)

        self.svc = messager.MessagerService(
            gui.read_cfg,
            lambda: bool(gui.BOT['busy'] or gui.BOT['scanning']),
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(self.svc_script),
            sleep_fn=fast_sleep,
            post_send_settle=0.0,
            pre_send_settle=(0.0, 0.0),
        )
        self.patchers = [
            patch.object(config, 'BASE_DIR', self.root),
            patch.object(config, 'CONFIG_PATH', self.root / 'config.yaml'),
            patch.object(state, 'STATE_PATH', self.root / 'state.json'),
            patch.object(history_mod, 'HISTORY_DIR', self.root / 'history'),
            patch.object(log_mod, 'LOG_PATH', self.root / 'logs' / 'checkin.log'),
            patch.object(gui, 'BASE_DIR', self.root),
            patch.object(gui, 'CONFIG_PATH', self.root / 'config.yaml'),
            patch.object(gui, 'HISTORY_DIR', self.root / 'history'),
            patch.object(gui, 'LOG_PATH', self.root / 'logs' / 'checkin.log'),
            patch.object(gui, 'MESSAGER', self.svc),
            patch.object(runner, 'BASE_DIR', self.root),
            patch('web_engine.PROFILES_DIR', self.root / 'data' / 'web_profiles'),
        ]
        for p in self.patchers:
            p.start()
        pk_patch = auth_helpers.public_key_patcher()
        pk_patch.start()
        self.patchers.append(pk_patch)
        auth_helpers.grant_test_messager_auth(self.root, ['TesterA', 'TesterB'])
        config.save_config(self.cfg)
        self.orig_loop = gui.BOT.get('loop')
        gui.BOT['loop'] = self.loop
        self.client = gui.app.test_client()

    def tearDown(self):
        asyncio.run_coroutine_threadsafe(self.svc.shutdown(timeout=3), self.loop).result(timeout=5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._loop_thread.join(timeout=3)
        self.loop.close()
        gui.BOT['loop'] = self.orig_loop
        for p in reversed(self.patchers):
            p.stop()
        self._tmp.cleanup()

    def test_paused_adjust_count_pacing_corpus_swap_multi_account_and_routes(self):
        # Pre-upload an alternate corpus TXT file for runtime hot-swap test
        res_up = self.client.post(
            '/api/messager/corpus_files/upload',
            data={'files': (io.BytesIO('切换后语料甲\n切换后语料乙\n'.encode('utf-8')), 'swap_pack.txt')},
            content_type='multipart/form-data',
        )
        self.assertEqual(res_up.status_code, 200)
        swap_entry = res_up.get_json()['uploaded'][0]
        swap_fid = swap_entry['id']

        async def _run():
            gate = asyncio.Event()
            sent_by_acc = {'TesterA': [], 'TesterB': []}
            pause_when_sent = [True]

            class _PausableEngine(FakeEngine):
                def __init__(self, acc_name):
                    super().__init__({'calls': [], 'sent': [], 'events': []})
                    self.acc_name = acc_name

                async def send_text(self, text):
                    sent_by_acc[self.acc_name].append(text)
                    await super().send_text(text)
                    if self.acc_name == 'TesterA' and pause_when_sent[0] and len(sent_by_acc['TesterA']) == 1:
                        await asyncio.wait_for(gate.wait(), timeout=3.0)

            async def _zero_sleep(_):
                await asyncio.sleep(0)

            auth_helpers.grant_test_messager_auth(self.root / 'adj_svc', ['TesterA', 'TesterB'])
            svc = messager.MessagerService(
                lambda: {**self.cfg, 'messager_max_concurrency': 3},
                lambda: False,
                base_dir=self.root / 'adj_svc',
                engine_factory=lambda acc, cfg: _PausableEngine(acc['name']),
                sleep_fn=_zero_sleep,
                post_send_settle=0.0,
                pre_send_settle=(0.0, 0.0),
            )
            # Copy uploaded corpus_txt into adj_svc/data/corpus_txt
            src_txt = self.root / 'data' / 'corpus_txt'
            dst_txt = self.root / 'adj_svc' / 'data' / 'corpus_txt'
            dst_txt.parent.mkdir(parents=True, exist_ok=True)
            import shutil
            shutil.copytree(src_txt, dst_txt, dirs_exist_ok=True)

            loop = asyncio.get_running_loop()
            # Reject adjusting while idle
            with self.assertRaisesRegex(RuntimeError, '没有可调整'):
                svc.adjust_paused({'remaining_count': 3}, self.cfg)

            svc.start(
                _valid_task(
                    id='adj-a', account='TesterA', chat='-100101',
                    messages=['初始甲', '初始乙'], order='sequential',
                    total_count=4, batch_size=2,
                    interval_min_seconds=5, interval_max_seconds=10,
                    rest_min_seconds=60, rest_max_seconds=120,
                    delete_after_enabled=False, delete_after_seconds=60,
                ),
                self.cfg, loop, visible_ok=False,
            )
            svc.start(
                _valid_task(
                    id='adj-b', account='TesterB', chat='-100201',
                    messages=['B句1', 'B句2'], total_count=5, batch_size=1,
                ),
                self.cfg, loop, visible_ok=False,
            )

            for _ in range(150):
                if len(sent_by_acc['TesterA']) >= 1 and len(sent_by_acc['TesterB']) >= 1:
                    break
                await asyncio.sleep(0.01)

            # Reject when active & unpaused (either running/sending or pause requested mid-send)
            with self.assertRaisesRegex(RuntimeError, '暂停'):
                svc.adjust_paused({'remaining_count': 3}, self.cfg, account='TesterA')

            svc.pause(account='TesterA')
            svc.pause(account='TesterB')
            gate.set()
            for _ in range(150):
                runs = {r['account']: r for r in svc.summary(self.cfg)['runs']}
                if runs.get('TesterA', {}).get('status') == 'paused' and runs.get('TesterB', {}).get('status') == 'paused':
                    break
                await asyncio.sleep(0.01)

            # Multi-account missing account scope rejects unambiguously
            with self.assertRaisesRegex(ValueError, '指定要调整的账号'):
                svc.adjust_paused({'remaining_count': 5}, self.cfg)

            # Validation rejects invalid remaining_count / inverted intervals / exceeded cap
            with self.assertRaisesRegex(ValueError, '至少为 1'):
                svc.adjust_paused({'remaining_count': 0}, self.cfg, account='TesterA')
            with self.assertRaisesRegex(ValueError, '5000'):
                svc.adjust_paused({'remaining_count': 5000}, self.cfg, account='TesterA')
            with self.assertRaisesRegex(ValueError, '不能小于最短秒数'):
                svc.adjust_paused({'interval_min_seconds': 20, 'interval_max_seconds': 10}, self.cfg, account='TesterA')

            # Adjust TesterA: increase remaining 3 -> 5 (total 6), tune pacing, swap to swap_fid corpus TXT
            adj1 = svc.adjust_paused(
                {
                    'remaining_count': 5,
                    'batch_size': 3,
                    'interval_min_seconds': 3,
                    'interval_max_seconds': 6,
                    'rest_min_seconds': 15,
                    'rest_max_seconds': 30,
                    'delete_after_enabled': True,
                    'delete_after_seconds': 45,
                    'corpus_file': swap_fid,
                },
                self.cfg, account='TesterA', visible_ok=False, resume_after=False,
            )
            self.assertTrue(adj1['ok'])
            self.assertEqual(adj1['run']['total_count'], 6)
            self.assertEqual(adj1['run']['adjustable_remaining'], 5)
            self.assertEqual(adj1['run']['corpus_file'], swap_fid)
            self.assertEqual(adj1['run']['batch_size'], 3)
            self.assertEqual(adj1['run']['interval_min_seconds'], 3)
            self.assertEqual(adj1['run']['rest_max_seconds'], 30)
            self.assertTrue(adj1['run']['delete_after_enabled'])
            self.assertEqual(adj1['run']['delete_after_seconds'], 45)
            # TesterB remains completely isolated
            runs_mid = {r['account']: r for r in svc.summary(self.cfg)['runs']}
            self.assertEqual(runs_mid['TesterB']['total_count'], 5)

            # Decrease remaining 5 -> 2 (total 3) and atomically resume_after=True
            adj2 = svc.adjust_paused(
                {'remaining_count': 2},
                self.cfg, account='TesterA', visible_ok=False, resume_after=True,
            )
            self.assertFalse(adj2['run']['status'] == 'paused')
            svc.stop(account='TesterB')
            await svc.wait_all_done()

            runs_end = {r['account']: r for r in svc.summary(self.cfg)['runs']}
            self.assertEqual(runs_end['TesterA']['status'], 'completed')
            self.assertEqual(runs_end['TesterA']['sent_count'], 3)
            self.assertEqual(runs_end['TesterA']['total_count'], 3)
            # Messages sent after swapping corpus TXT must come from swap_pack.txt!
            self.assertTrue(any(m in {'切换后语料甲', '切换后语料乙'} for m in sent_by_acc['TesterA'][1:]), sent_by_acc['TesterA'])

        asyncio.run(_run())

        # Also exercise HTTP POST /api/messager/adjust route (paused -> adjust & resume=True)
        pause_gate = threading.Event()
        with patch.object(self.svc, '_engine_factory', lambda acc, cfg: FakeEngine(self.svc_script)):
            st = self.client.post('/api/messager/start', json=_valid_task(account='TesterA', total_count=6, batch_size=1))
            self.assertEqual(st.status_code, 202)
            for _ in range(300):
                if self.svc.summary(self.cfg)['sent_count'] >= 1:
                    break
                time.sleep(0.01)
            self.client.post('/api/messager/pause', json={'account': 'TesterA'})
            for _ in range(300):
                if self.svc.summary(self.cfg)['status'] == 'paused':
                    break
                time.sleep(0.01)
            adj_http = self.client.post(
                '/api/messager/adjust',
                json={'account': 'TesterA', 'remaining_count': 2, 'batch_size': 2, 'resume': True},
            )
            self.assertEqual(adj_http.status_code, 200)
            self.assertTrue(adj_http.get_json()['ok'])
            for _ in range(400):
                if not self.svc.active:
                    break
                time.sleep(0.01)
            fin = self.svc.summary(self.cfg)
            self.assertEqual(fin['status'], 'completed')
            self.assertEqual(fin['total_count'], fin['sent_count'])

    def test_slot_pruning_ghost_cleanup_and_dismiss_routes(self):
        # 1) Old completed non-sticky slot is pruned once a new single-account task starts,
        #    while peer completed after earliest_active_started stays visible alongside active run.
        with self.svc._lock:
            self.svc._state['runs'] = {
                'TesterB': {
                    'run_id': 'old-b', 'account': 'TesterB', 'chat': '-100201',
                    'status': 'completed', 'sent_count': 2, 'total_count': 2,
                    'quota_date': messager.local_now(self.cfg).strftime('%Y-%m-%d'),
                    'started_at': '2026-12-01T08:00:00+08:00',
                    'ended_at': '2026-12-01T08:05:00+08:00',
                    'task': _valid_task(account='TesterB', chat='-100201'),
                },
            }
            self.svc._save_state()

        # Starting TesterA should prune old completed TesterB automatically
        with patch.object(self.svc, '_engine_factory', lambda acc, cfg: FakeEngine(self.svc_script)):
            res_start = self.client.post('/api/messager/start', json=_valid_task(account='TesterA', total_count=4, batch_size=1))
            self.assertEqual(res_start.status_code, 202)
            for _ in range(200):
                if self.svc.summary(self.cfg)['sent_count'] >= 1:
                    break
                time.sleep(0.01)
            self.client.post('/api/messager/pause', json={'account': 'TesterA'})
            for _ in range(200):
                if self.svc.summary(self.cfg)['status'] == 'paused':
                    break
                time.sleep(0.01)

        snap = self.svc.summary(self.cfg)
        self.assertEqual([r['account'] for r in snap['runs']], ['TesterA'])

        # Reject dismissing active paused slot
        bad_dis = self.client.post('/api/messager/dismiss', json={'account': 'TesterA'})
        self.assertGreaterEqual(bad_dis.status_code, 400)

        # Inject a same-wave finished peer slot (ended after TesterA started) and verify both appear & peer can be dismissed
        with self.svc._lock:
            ta_start = self.svc._state['runs']['TesterA'].get('started_at') or messager.local_now(self.cfg).isoformat(timespec='seconds')
            self.svc._state['runs']['TesterA']['started_at'] = ta_start
            self.svc._state['runs']['TesterB'] = {
                'run_id': 'peer-b', 'account': 'TesterB', 'chat': '-100201',
                'status': 'completed', 'sent_count': 2, 'total_count': 2,
                'quota_date': messager.local_now(self.cfg).strftime('%Y-%m-%d'),
                'started_at': ta_start,
                'ended_at': '9999-12-31T23:59:59+08:00',
                'task': _valid_task(account='TesterB', chat='-100201'),
            }
            self.svc._save_state()
        snap_both = self.svc.summary(self.cfg)
        self.assertEqual({r['account'] for r in snap_both['runs']}, {'TesterA', 'TesterB'})

        dis_b = self.client.post('/api/messager/dismiss', json={'account': 'TesterB'})
        self.assertEqual(dis_b.status_code, 200)
        self.assertEqual(dis_b.get_json()['dismissed'], 1)
        self.assertEqual([r['account'] for r in self.svc.summary(self.cfg)['runs']], ['TesterA'])

        # Stop TesterA, verify continuing TesterA across a timestamp boundary keeps same-wave completed TesterB,
        # then let TesterA finish and dismiss all finished slots
        self.client.post('/api/messager/stop', json={'account': 'TesterA'})
        for _ in range(200):
            if not self.svc.active:
                break
            time.sleep(0.01)
        now_local = messager.local_now(self.cfg)
        today_str = now_local.strftime('%Y-%m-%d')
        wave_ts = now_local.replace(hour=0, minute=0, second=1, microsecond=0).isoformat(timespec='seconds')
        with self.svc._lock:
            self.svc._state['runs']['TesterA']['started_at'] = wave_ts
            self.svc._state['runs']['TesterB'] = {
                'run_id': 'wave-b', 'account': 'TesterB', 'chat': '-100201',
                'status': 'completed', 'sent_count': 2, 'total_count': 2,
                'quota_date': today_str,
                'started_at': wave_ts,
                'ended_at': wave_ts,
                'task': _valid_task(account='TesterB', chat='-100201'),
            }
            self.svc._save_state()
        with patch.object(self.svc, '_engine_factory', lambda acc, cfg: FakeEngine(self.svc_script)):
            cont_res = self.client.post('/api/messager/continue', json={'account': 'TesterA'})
            self.assertEqual(cont_res.status_code, 202)
            for _ in range(200):
                if not self.svc.active:
                    break
                time.sleep(0.01)
        self.assertEqual({r['account'] for r in self.svc.summary(self.cfg)['runs']}, {'TesterA', 'TesterB'})
        dis_all = self.client.post('/api/messager/dismiss', json={})
        self.assertEqual(dis_all.status_code, 200)
        self.assertEqual(self.svc.summary(self.cfg)['runs'], [])
        self.assertEqual(self.svc.summary(self.cfg)['status'], 'idle')

    def test_corpus_txt_library_upload_large_pool_preview_rename_delete_run_and_migration(self):
        # 1) Batch upload UTF-8 BOM + >5000 line TXT AND GB18030 TXT with >500-char line skipped
        bom_lines = [f'大语料短句编号{i:05d}' for i in range(1, 6006)]
        bom_bytes = ('\ufeff' + '\n'.join(bom_lines) + '\n').encode('utf-8')
        gb_lines = ['你好问候语第一句', '这是中文GB18030编码短句', '超' * 510]
        gb_bytes = '\r\n'.join(gb_lines).encode('gb18030')

        res_up = self.client.post(
            '/api/messager/corpus_files/upload',
            data={
                'files': [
                    (io.BytesIO(bom_bytes), 'big_pack_6000.txt'),
                    (io.BytesIO(gb_bytes), 'gb_pack.txt'),
                ],
            },
            content_type='multipart/form-data',
        )
        self.assertEqual(res_up.status_code, 200)
        up_json = res_up.get_json()
        self.assertEqual(up_json['skipped_too_long'], 1)
        self.assertEqual(len(up_json['uploaded']), 2)
        big_entry = next(e for e in up_json['uploaded'] if 'big_pack' in e['name'])
        gb_entry = next(e for e in up_json['uploaded'] if 'gb_pack' in e['name'])
        self.assertEqual(big_entry['line_count'], 6005)
        self.assertEqual(gb_entry['line_count'], 2)

        # 2) Preview endpoint returns first 50 non-empty lines
        prev_res = self.client.get(f"/api/messager/corpus_files/{big_entry['id']}/preview")
        self.assertEqual(prev_res.status_code, 200)
        self.assertEqual(len(prev_res.get_json()['lines']), 50)
        self.assertEqual(prev_res.get_json()['lines'][0], '大语料短句编号00001')

        # 3) Save preset referencing corpus_file & verify delete protection + rename propagation
        task_cf = _valid_task(
            id='cf-preset',
            name='大语料预设',
            corpus_file=big_entry['id'],
            messages=[],
            total_count=3,
            batch_size=2,
            order='sequential',
        )
        save_res = self.client.post('/api/messager/tasks', json={'tasks': [task_cf]})
        self.assertEqual(save_res.status_code, 200)
        saved_task = save_res.get_json()['tasks'][0]
        self.assertEqual(saved_task['corpus_file'], big_entry['id'])
        self.assertEqual(saved_task['corpus_file_count'], 6005)
        self.assertEqual(saved_task['messages'], [])

        # Delete blocked while referenced by saved preset
        bad_del = self.client.post('/api/messager/corpus_files/delete', json={'id': big_entry['id']})
        self.assertEqual(bad_del.status_code, 400)
        self.assertIn('预设', bad_del.get_json()['error'])

        # Rename propagates to preset and runtime
        ren_res = self.client.post(
            '/api/messager/corpus_files/rename',
            json={'id': big_entry['id'], 'name': '精选六千句语料库'},
        )
        self.assertEqual(ren_res.status_code, 200)
        self.assertEqual(ren_res.get_json()['tasks'][0]['corpus_file_name'], '精选六千句语料库')

        # Unreferenced gb_pack can be deleted cleanly
        ok_del = self.client.post('/api/messager/corpus_files/delete', json={'id': gb_entry['id']})
        self.assertEqual(ok_del.status_code, 200)
        self.assertEqual(len(ok_del.get_json()['corpus_files']), 1)

        # 4) Run preset backed by corpus_file -> stop -> continue_unfinished cleanly
        st_res = self.client.post('/api/messager/start', json={'preset_id': 'cf-preset'})
        self.assertEqual(st_res.status_code, 202)
        for _ in range(300):
            if self.svc.summary(self.cfg)['sent_count'] >= 1:
                break
            time.sleep(0.01)
        self.client.post('/api/messager/stop', json={'account': 'TesterA'})
        for _ in range(300):
            if not self.svc.active:
                break
            time.sleep(0.01)
        stopped_snap = self.svc.summary(self.cfg)
        self.assertEqual(stopped_snap['status'], 'stopped')
        if stopped_snap['sent_count'] < 3:
            self.assertTrue(stopped_snap['can_continue'])
            cont_res = self.client.post('/api/messager/continue', json={'account': 'TesterA'})
            self.assertEqual(cont_res.status_code, 202)
            for _ in range(300):
                if not self.svc.active:
                    break
                time.sleep(0.01)
        self.assertEqual(self.svc.summary(self.cfg)['sent_count'], 3)
        self.assertTrue(any(m.startswith('大语料短句编号') for m in self.svc_script['sent']))

        # 5) Cloud migration bundle export + import round-trips corpus_txt directory
        bundle_zip = self.root / 'bundle.zip'
        with patch.object(migration, 'BASE_DIR', self.root):
            asyncio.run(migration.export_cloud_bundle_async(
                bundle_zip, base_dir=self.root, include_messager=True, include_history=False,
            ))
        with tempfile.TemporaryDirectory() as restore_tmp:
            restore_root = Path(restore_tmp)
            imp_res = migration.import_cloud_bundle(bundle_zip, base_dir=restore_root)
            self.assertTrue(imp_res['ok'])
            restored_files = messager.list_corpus_files(restore_root)
            self.assertEqual(len(restored_files), 1)
            self.assertEqual(restored_files[0]['name'], '精选六千句语料库')
            self.assertEqual(restored_files[0]['line_count'], 6005)
            self.assertEqual(
                messager.read_corpus_txt_lines(restored_files[0]['id'], base_dir=restore_root, limit=2),
                ['大语料短句编号00001', '大语料短句编号00002'],
            )


class MessagerV190ReliabilityAndStopTimeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='messager-v190-')
        self.root = Path(self._tmp.name)
        (self.root / 'data' / 'locks').mkdir(parents=True)
        (self.root / 'data' / 'web_profiles').mkdir(parents=True)
        (self.root / 'history').mkdir()
        (self.root / 'logs').mkdir()
        self.cfg = copy.deepcopy(CFG_BASE)
        self.loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._loop_thread.start()
        self.svc_script = {'calls': [], 'sent': [], 'events': []}

        async def fast_sleep(_):
            await asyncio.sleep(0.01)

        self.svc = messager.MessagerService(
            gui.read_cfg,
            lambda: bool(gui.BOT['busy'] or gui.BOT['scanning']),
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(self.svc_script),
            sleep_fn=fast_sleep,
            post_send_settle=0.0,
            pre_send_settle=(0.0, 0.0),
        )
        self.patchers = [
            patch.object(config, 'BASE_DIR', self.root),
            patch.object(config, 'CONFIG_PATH', self.root / 'config.yaml'),
            patch.object(state, 'STATE_PATH', self.root / 'state.json'),
            patch.object(history_mod, 'HISTORY_DIR', self.root / 'history'),
            patch.object(log_mod, 'LOG_PATH', self.root / 'logs' / 'checkin.log'),
            patch.object(gui, 'BASE_DIR', self.root),
            patch.object(gui, 'CONFIG_PATH', self.root / 'config.yaml'),
            patch.object(gui, 'HISTORY_DIR', self.root / 'history'),
            patch.object(gui, 'LOG_PATH', self.root / 'logs' / 'checkin.log'),
            patch.object(gui, 'MESSAGER', self.svc),
            patch.object(runner, 'BASE_DIR', self.root),
            patch('web_engine.PROFILES_DIR', self.root / 'data' / 'web_profiles'),
        ]
        for p in self.patchers:
            p.start()
        pk_patch = auth_helpers.public_key_patcher()
        pk_patch.start()
        self.patchers.append(pk_patch)
        auth_helpers.grant_test_messager_auth(self.root, ['TesterA', 'TesterB'])
        config.save_config(self.cfg)
        self.orig_loop = gui.BOT.get('loop')
        gui.BOT['loop'] = self.loop

    def tearDown(self):
        asyncio.run_coroutine_threadsafe(self.svc.shutdown(timeout=3), self.loop).result(timeout=5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._loop_thread.join(timeout=3)
        self.loop.close()
        gui.BOT['loop'] = self.orig_loop
        for p in reversed(self.patchers):
            p.stop()
        self._tmp.cleanup()

    def test_top_level_stop_time_migration_clear_and_validation(self):
        legacy = _valid_task(
            reservation={
                'enabled': True,
                'schedule_mode': 'daily',
                'start_time': '20:00',
                'end_time': '20:30',
                'stop_time': '23:15',
            }
        )
        clean, _ = messager.validate_messager_task(legacy, self.cfg, for_start=False, base_dir=self.root)
        self.assertEqual(clean['stop_time'], '23:15')
        self.assertEqual(clean['reservation']['stop_time'], '23:15')

        # Turning off stop_time explicitly clears mirrored reservation.stop_time
        disabled_payload = {**clean, 'stop_time_enabled': False, 'stop_time': ''}
        cleared, _ = messager.validate_messager_task(disabled_payload, self.cfg, for_start=False, base_dir=self.root)
        self.assertEqual(cleared['stop_time'], '')
        self.assertEqual(cleared['reservation']['stop_time'], '')

        # Invalid HH:MM format rejected
        bad = _valid_task(stop_time='25:99')
        with self.assertRaisesRegex(ValueError, '最晚停止时间'):
            messager.validate_messager_task(bad, self.cfg, for_start=False, base_dir=self.root)

    def test_manual_start_and_pause_adjust_enforce_and_modify_stop_time(self):
        tz = ZoneInfo('Asia/Hong_Kong')
        fixed_now = datetime(2026, 12, 15, 22, 55, 0, tzinfo=tz)

        sent1_ev = threading.Event()
        gate_holder = {}

        async def _make_gate():
            gate_holder['ev'] = asyncio.Event()

        asyncio.run_coroutine_threadsafe(_make_gate(), self.loop).result(timeout=2.0)
        gate = gate_holder['ev']

        class _PausableEngine(FakeEngine):
            async def send_text(self, text):
                await super().send_text(text)
                if len(self.script['sent']) == 1:
                    sent1_ev.set()
                    await asyncio.wait_for(gate.wait(), timeout=5.0)

        self.svc._engine_factory = lambda acc, cfg: _PausableEngine(self.svc_script)

        task = _valid_task(total_count=4, batch_size=10, stop_time='23:30')
        with patch.object(messager, 'local_now', return_value=fixed_now):
            try:
                self.svc.start(task, self.cfg, self.loop)
                self.assertTrue(sent1_ev.wait(timeout=5.0))
                snap = self.svc.summary(self.cfg)
                self.assertEqual(snap['hard_stop_time'], '23:30')

                self.svc.pause(account='TesterA')
            finally:
                self.loop.call_soon_threadsafe(gate.set)
            for _ in range(600):
                if self.svc.summary(self.cfg)['status'] == 'paused':
                    break
                time.sleep(0.01)
            self.assertEqual(self.svc.summary(self.cfg)['sent_count'], 1)

            # Update stop_time during pause via adjust_paused
            adj = self.svc.adjust_paused(
                {'remaining_count': 3, 'stop_time': '23:45'},
                cfg=self.cfg,
                account='TesterA',
                resume_after=False,
            )
            self.assertEqual(adj['run']['hard_stop_time'], '23:45')
            self.assertEqual(adj['run']['stop_time'], '23:45')
            persisted_slot = self.svc._state['runs']['TesterA']
            self.assertIsNotNone(persisted_slot['hard_stop_ts'])

            # Clear stop_time during pause and resume to finish remaining
            adj2 = self.svc.adjust_paused(
                {'remaining_count': 3, 'stop_time': ''},
                cfg=self.cfg,
                account='TesterA',
                resume_after=True,
            )
            self.assertEqual(adj2['run']['hard_stop_time'], '')
            for _ in range(600):
                if not self.svc.active:
                    break
                time.sleep(0.01)
        self.assertEqual(self.svc.summary(self.cfg)['status'], 'completed')
        self.assertEqual(len(self.svc_script['sent']), 4)

    def test_proxy_connectivity_error_retries_and_post_send_jitter_preserves_ledger(self):
        # 1) Pre-send ProxyConnectivityError should trigger transient retry and succeed
        self.svc_script['open_exc_seq'] = [lambda: ProxyConnectivityError('proxy tunnel timeout')]
        task = _valid_task(total_count=2, batch_size=2, delete_after_enabled=True, delete_after_seconds=3600)
        with patch.object(messager, 'TRANSIENT_RETRY_DELAYS', (0.01, 0.01, 0.01)):
            self.svc.start(task, self.cfg, self.loop)
            for _ in range(600):
                if not self.svc.active:
                    break
                time.sleep(0.01)
        snap = self.svc.summary(self.cfg)
        self.assertEqual(snap['status'], 'completed')
        self.assertEqual(snap['sent_count'], 2)
        self.assertEqual(len(self.svc_script['sent']), 2)

        # 2) Post-send detect_send_restriction failure must NOT lose sent_count or duplicate send
        class _PostJitterEngine(FakeEngine):
            async def detect_send_restriction(self, *, since_ts=None, check_popups=False):
                if since_ts is not None and not self.script.get('jitter_fired'):
                    self.script['jitter_fired'] = True
                    raise ProxyConnectivityError('transient post-send drop')
                return None

        self.svc_script.clear()
        self.svc_script.update({'calls': [], 'sent': [], 'events': []})
        self.svc._engine_factory = lambda acc, cfg: _PostJitterEngine(self.svc_script)
        task2 = _valid_task(id='p2', total_count=2, batch_size=2, delete_after_enabled=True, delete_after_seconds=3600)
        with patch.object(messager, 'TRANSIENT_RETRY_DELAYS', (0.01, 0.01, 0.01)):
            self.svc.start(task2, self.cfg, self.loop)
            for _ in range(600):
                if not self.svc.active:
                    break
                time.sleep(0.01)
        snap2 = self.svc.summary(self.cfg)
        self.assertEqual(snap2['status'], 'completed')
        self.assertEqual(snap2['sent_count'], 2)
        self.assertEqual(len(self.svc_script['sent']), 2)
        self.assertEqual(snap2['deleted_count'] + snap2['pending_delete_count'], 2)
        self.assertEqual(len(self.svc_script.get('deleted') or []), 2)

    def test_login_required_non_recoverable_and_pass3_auto_retry_sent_zero_and_boot_resume(self):
        # 1) LoginRequiredError stays 0-retry & non-recoverable
        self.svc_script['open_exc'] = lambda: LoginRequiredError('session expired')
        task_login = _valid_task(total_count=2)
        self.svc.start(task_login, self.cfg, self.loop)
        for _ in range(600):
            if not self.svc.active:
                break
            time.sleep(0.01)
        login_snap = self.svc.summary(self.cfg)
        self.assertEqual(login_snap['status'], 'failed')
        self.assertFalse(login_snap['recoverable_failure'])

        # 2) Generic recoverable failure at sent_count == 0 -> can_continue & Pass 3 auto-retries cleanly
        self.svc_script.clear()
        self.svc_script.update({'calls': [], 'sent': [], 'events': []})
        self.svc_script['open_exc'] = lambda: RuntimeError('page crashed before first send')
        task_fail0 = _valid_task(total_count=2, batch_size=2)
        with patch.object(messager, 'TRANSIENT_RETRY_DELAYS', (0.01,)):
            self.svc.start(task_fail0, self.cfg, self.loop)
            for _ in range(600):
                if not self.svc.active:
                    break
                time.sleep(0.01)
        fail0_snap = self.svc.summary(self.cfg)
        self.assertEqual(fail0_snap['status'], 'failed')
        self.assertEqual(fail0_snap['sent_count'], 0)
        self.assertTrue(fail0_snap['recoverable_failure'])
        self.assertTrue(fail0_snap['can_continue'])
        self.assertTrue(fail0_snap['next_auto_retry_at'])

        # Clear error injection and rewind next_auto_retry_at so scheduler_tick Pass 3 triggers auto-resume
        self.svc_script.pop('open_exc', None)
        with self.svc._lock:
            past_iso = (messager.local_now(self.cfg) - messager.timedelta(seconds=5)).isoformat(timespec='seconds')
            self.svc._state['runs']['TesterA']['next_auto_retry_at'] = past_iso
            self.svc._state['next_auto_retry_at'] = past_iso
            self.svc._save_state()
        self.svc.scheduler_tick(self.loop, visible_ok=False)
        for _ in range(600):
            if not self.svc.active and self.svc.summary(self.cfg)['sent_count'] >= 2:
                break
            time.sleep(0.01)
        recovered = self.svc.summary(self.cfg)
        self.assertEqual(recovered['status'], 'completed')
        self.assertEqual(recovered['sent_count'], 2)

        # 3) Interrupted at sent_count == 0 resumes automatically via resume_boot_interrupted()
        self.svc_script['sent'].clear()
        with self.svc._lock:
            slot = self.svc._state['runs']['TesterA']
            slot.update(
                status='interrupted',
                sent_count=0,
                total_count=2,
                recoverable_failure=True,
                auto_retry_count=0,
                stopped_by_cutoff=False,
                task=_valid_task(total_count=2, batch_size=2),
            )
            self.svc._sync_primary_state_locked(preferred_account='TesterA')
            self.svc._save_state()
        resumed = self.svc.resume_boot_interrupted(self.cfg, self.loop)
        self.assertTrue(resumed)
        for _ in range(600):
            if not self.svc.active and self.svc.summary(self.cfg)['status'] == 'completed':
                break
            time.sleep(0.01)
        self.assertEqual(self.svc.summary(self.cfg)['status'], 'completed')
        self.assertEqual(self.svc.summary(self.cfg)['sent_count'], 2)


class MessagerV1100RateLimitAndAuditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='messager-v1100-')
        self.root = Path(self._tmp.name)
        (self.root / 'data' / 'locks').mkdir(parents=True)
        (self.root / 'history').mkdir()
        (self.root / 'logs').mkdir()
        self.cfg = copy.deepcopy(CFG_BASE)
        self.busy = False
        self.patchers = [
            patch.object(config, 'BASE_DIR', self.root),
            patch.object(config, 'CONFIG_PATH', self.root / 'config.yaml'),
            patch.object(state, 'STATE_PATH', self.root / 'state.json'),
            patch.object(history_mod, 'HISTORY_DIR', self.root / 'history'),
            patch.object(log_mod, 'LOG_PATH', self.root / 'logs' / 'checkin.log'),
            patch.object(runner, 'BASE_DIR', self.root),
            patch.object(messager, 'BASE_DIR', self.root),
            patch.object(messager, 'TASKS_PATH', self.root / 'data' / 'messager.json'),
            patch.object(messager, 'STATE_PATH', self.root / 'data' / 'messager-state.json'),
        ]
        for p in self.patchers:
            p.start()
        pk_patch = auth_helpers.public_key_patcher()
        pk_patch.start()
        self.patchers.append(pk_patch)
        auth_helpers.grant_test_messager_auth(self.root, ['TesterA', 'TesterB'])
        config.save_config(self.cfg)

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self._tmp.cleanup()

    def test_validate_and_estimate_max_per_minute(self):
        ok_unlim, _ = messager.validate_messager_task(_valid_task(max_per_minute=0), self.cfg)
        self.assertEqual(ok_unlim['max_per_minute'], 0)
        ok_lim, _ = messager.validate_messager_task(_valid_task(max_per_minute=2), self.cfg)
        self.assertEqual(ok_lim['max_per_minute'], 2)
        for bad in (-1, 61, '2.5', True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                messager.validate_messager_task(_valid_task(max_per_minute=bad), self.cfg)
        est_unlim = messager.estimate_segment_seconds(5, _valid_task(total_count=5, interval_min_seconds=3, interval_max_seconds=3, max_per_minute=0))
        est_lim = messager.estimate_segment_seconds(5, _valid_task(total_count=5, interval_min_seconds=3, interval_max_seconds=3, max_per_minute=2))
        self.assertGreaterEqual(est_lim, 120)
        self.assertGreater(est_lim, est_unlim)

    async def test_max_per_minute_sliding_window_across_pause_and_restart(self):
        tz = ZoneInfo('Asia/Hong_Kong')
        base_dt = datetime(2026, 12, 15, 20, 0, 0, tzinfo=tz)
        script = {'calls': [], 'sent': [], 'events': [], 'timestamps': []}

        class _RateTrackEngine(FakeEngine):
            def __init__(self, scr, svc_ref, cfg_ref):
                super().__init__(scr)
                self._svc_ref = svc_ref
                self._cfg_ref = cfg_ref

            async def send_text(self, text):
                await super().send_text(text)
                self.script['timestamps'].append(self._svc_ref._rate_clock_ts(self._cfg_ref))

        async def _fast_sleep(_):
            await asyncio.sleep(0)

        with patch.object(messager, 'local_now', return_value=base_dt):
            svc = messager.MessagerService(
                lambda: self.cfg,
                lambda: self.busy,
                base_dir=self.root,
                engine_factory=lambda acc, cfg: _RateTrackEngine(script, svc, cfg),
                sleep_fn=_fast_sleep,
                post_send_settle=0.0,
                pre_send_settle=(0.0, 0.0),
                rng=random.Random(42),
            )
            svc.start(
                _valid_task(total_count=4, batch_size=10, interval_min_seconds=3, interval_max_seconds=3, max_per_minute=2, order='sequential'),
                self.cfg,
                asyncio.get_running_loop(),
                visible_ok=False,
            )
            for _ in range(300):
                if not svc.active:
                    break
                await asyncio.sleep(0.01)
            snap = svc.summary(self.cfg)
            self.assertEqual(snap['status'], 'completed')
            self.assertEqual(len(script['timestamps']), 4)
            # Every 3rd message (index i and i+2 for limit=2) must respect >= 60s window
            self.assertGreaterEqual(script['timestamps'][2] - script['timestamps'][0], 60.0)
            self.assertGreaterEqual(script['timestamps'][3] - script['timestamps'][1], 60.0)

            # Simulate process restart loading persisted recent_send_timestamps from disk
            svc_restarted = messager.MessagerService(
                lambda: self.cfg,
                lambda: self.busy,
                base_dir=self.root,
                engine_factory=lambda acc, cfg: _RateTrackEngine(script, svc_restarted, cfg),
                sleep_fn=_fast_sleep,
                post_send_settle=0.0,
                pre_send_settle=(0.0, 0.0),
                rng=random.Random(7),
            )
            # Within the same 60s window (two most recent sends were around t=60+), wait_needed > 0
            wait_sec = svc_restarted._minute_rate_wait_needed(
                'TesterA', '-100101', 2, now_ts=script['timestamps'][3] + 10.0, cfg=self.cfg,
            )
            self.assertGreater(wait_sec, 40.0)
            # Advance clock before restarting task: remaining cooldown enforces deadline seamlessly
            svc_restarted._sim_clock_offset = svc._sim_clock_offset + 5.0
            svc_restarted.start(
                _valid_task(total_count=2, batch_size=10, interval_min_seconds=3, interval_max_seconds=3, max_per_minute=2, order='sequential'),
                self.cfg,
                asyncio.get_running_loop(),
                visible_ok=False,
            )
            for _ in range(300):
                if not svc_restarted.active:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(svc_restarted.summary(self.cfg)['status'], 'completed')
            self.assertEqual(len(script['timestamps']), 6)
            self.assertGreaterEqual(script['timestamps'][4] - script['timestamps'][2], 60.0)
            self.assertGreaterEqual(script['timestamps'][5] - script['timestamps'][3], 60.0)

    def test_adjust_paused_blocks_sending_finished_and_validates_max_per_minute(self):
        svc = messager.MessagerService(lambda: self.cfg, lambda: False, base_dir=self.root)
        with svc._lock:
            svc._state['runs']['TesterA'] = {
                'run_id': 'run-adj-1',
                'account': 'TesterA',
                'chat': '-100101',
                'status': 'paused',
                'paused': True,
                'sent_count': 2,
                'total_count': 5,
                'task': _valid_task(total_count=5, max_per_minute=2),
            }
            svc._state['active'] = True
            svc._state['paused'] = True
            svc._state['status'] = 'paused'
            svc._ctxs['TesterA'] = {
                'sending_finished': True,
                'segments': [{'count': 5, 'start_time': '', 'end_time': ''}],
                'cur_seg_idx': 0,
                'cur_seg_sent': 2,
            }
        with self.assertRaisesRegex(RuntimeError, '已全部发送完毕'):
            svc.adjust_paused({'remaining_count': 2}, cfg=self.cfg, account='TesterA')

        with svc._lock:
            svc._ctxs['TesterA']['sending_finished'] = False
        with self.assertRaises(ValueError):
            svc.adjust_paused({'max_per_minute': 61}, cfg=self.cfg, account='TesterA')
        res = svc.adjust_paused({'remaining_count': 4, 'max_per_minute': 5}, cfg=self.cfg, account='TesterA')
        self.assertTrue(res['ok'])
        self.assertEqual(res['run']['max_per_minute'], 5)
        self.assertEqual(res['run']['total_count'], 6)

    def test_validate_messager_task_rejects_zero_or_empty_when_mpm_enabled(self):
        for bad in (0, '0', '', None):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, '已开启每分钟发言上限'):
                messager.validate_messager_task(
                    _valid_task(max_per_minute_enabled=True, max_per_minute=bad),
                    self.cfg,
                )

    def test_summary_tolerates_corrupted_task_reservation_and_corpus_delete_blocks_recoverable(self):
        messager.save_tasks_file([
            {**_valid_task(id='bad_res_1'), 'reservation': 'corrupted-not-a-dict'},
        ], base_dir=self.root)
        saved_cf = messager.save_corpus_txt_file('broken.txt', '一句测试\n二句测试\n'.encode('utf-8'), base_dir=self.root)
        fid = saved_cf['entry']['id']

        svc = messager.MessagerService(lambda: self.cfg, lambda: False, base_dir=self.root)
        snap = svc.summary(self.cfg)
        self.assertEqual(len(snap['tasks_summary']), 1)
        self.assertFalse(snap['tasks_summary'][0]['reservation']['enabled'])

        with svc._lock:
            svc._state['runs']['TesterA'] = {
                'run_id': 'run-rec-1',
                'account': 'TesterA',
                'chat': '-100101',
                'status': 'failed',
                'recoverable_failure': True,
                'task': {'corpus_file': fid},
            }
        with self.assertRaisesRegex(RuntimeError, '断点发言任务'):
            svc.delete_corpus_file(fid, self.cfg)

    def test_remove_account_guards_active_slot_and_clears_top_level_task(self):
        svc = messager.MessagerService(lambda: self.cfg, lambda: False, base_dir=self.root)
        with svc._lock:
            svc._state['runs']['TesterA'] = {
                'run_id': 'run-rm-1',
                'account': 'TesterA',
                'chat': '-100101',
                'status': 'paused',
                'task': _valid_task(),
            }
            svc._state['task'] = _valid_task()
        with self.assertRaisesRegex(RuntimeError, '正在执行群聊发言任务'):
            svc.remove_account('TesterA')

        with svc._lock:
            svc._state['runs']['TesterA']['status'] = 'stopped'
        svc.remove_account('TesterA')
        self.assertIsNone(svc._state.get('task'))
        self.assertNotIn('TesterA', svc._state.get('runs') or {})

    async def test_mpm_wait_crossing_window_end_exits_without_sending_batch(self):
        tz = ZoneInfo('Asia/Hong_Kong')
        now_dt = datetime(2026, 12, 15, 20, 9, 40, tzinfo=tz)
        script = {'calls': [], 'sent': [], 'events': []}

        async def _fast_sleep(_):
            await asyncio.sleep(0)

        with patch.object(messager, 'local_now', return_value=now_dt):
            svc = messager.MessagerService(
                lambda: self.cfg,
                lambda: False,
                base_dir=self.root,
                engine_factory=lambda acc, cfg: FakeEngine(script),
                sleep_fn=_fast_sleep,
                post_send_settle=0.0,
                pre_send_settle=(0.0, 0.0),
            )
            now_ts = now_dt.timestamp()
            with svc._lock:
                svc._state.setdefault('recent_send_timestamps', {})['TesterA::-100101'] = [now_ts - 4.0, now_ts - 2.0]
                svc._save_state()
            svc.start(
                _valid_task(
                    mode='window',
                    windows_enabled=True,
                    windows=[{'id': 'w1', 'start_time': '20:00', 'end_time': '20:10', 'count': 2, 'schedule_mode': 'manual'}],
                    total_count=2,
                    max_per_minute=2,
                ),
                self.cfg,
                asyncio.get_running_loop(),
                visible_ok=False,
            )
            await svc.wait_all_done()
            snap = svc.summary(self.cfg)
            self.assertEqual(snap['status'], 'completed')
            self.assertEqual(script['sent'], [])
            self.assertEqual(script['calls'], [])
            self.assertEqual(snap['sent_count'], 0)

    def test_resume_and_adjust_paused_enforce_max_per_minute_capacity(self):
        tz = ZoneInfo('Asia/Hong_Kong')
        now_dt = datetime(2026, 12, 15, 20, 8, 25, tzinfo=tz)
        w1_end = datetime(2026, 12, 15, 20, 10, 0, tzinfo=tz)
        w2_start = datetime(2026, 12, 15, 21, 0, 0, tzinfo=tz)
        w2_end = datetime(2026, 12, 15, 21, 10, 0, tzinfo=tz)
        svc = messager.MessagerService(lambda: self.cfg, lambda: False, base_dir=self.root)
        with patch.object(messager, 'local_now', return_value=now_dt):
            with svc._lock:
                svc._state['runs']['TesterA'] = {
                    'run_id': 'run-mpm-res',
                    'account': 'TesterA',
                    'chat': '-100101',
                    'status': 'paused',
                    'paused': True,
                    'sent_count': 0,
                    'total_count': 10,
                    'task': _valid_task(total_count=10, interval_min_seconds=3, interval_max_seconds=3, max_per_minute=2),
                }
                svc._state['active'] = True
                svc._state['paused'] = True
                svc._state['status'] = 'paused'
                svc._ctxs['TesterA'] = {
                    **svc._ctx_for('TesterA'),
                    'window_end_ts': w1_end.timestamp(),
                    'segment_start_sent': 0,
                    'segment_end_sent': 10,
                    'segment_min_count': 10,
                    'has_more_segments': False,
                    'cur_seg_idx': 0,
                    'cur_seg_sent': 0,
                    'segments': [{'kind': 'window', 'count': 10, 'min_count': 10, 'window_start': now_dt, 'window_end': w1_end}],
                }
            with self.assertRaisesRegex(ValueError, '每分钟≤2'):
                svc.resume(cfg=self.cfg, account='TesterA')

            with svc._lock:
                svc._ctxs['TesterA']['segments'] = [
                    {'kind': 'window', 'count': 4, 'min_count': 0, 'window_start': now_dt, 'window_end': w1_end},
                    {'kind': 'window', 'count': 2, 'min_count': 0, 'window_start': w2_start, 'window_end': w2_end},
                ]
                svc._state['runs']['TesterA']['total_count'] = 6
            svc.adjust_paused({'remaining_count': 7, 'max_per_minute': 2, 'interval_min_seconds': 3, 'interval_max_seconds': 3}, cfg=self.cfg, account='TesterA')
            segs = svc._ctxs['TesterA']['segments']
            self.assertEqual(segs[0]['count'], 4)
            self.assertEqual(segs[1]['count'], 3)

    async def test_mid_run_disabling_delete_after_still_cleans_queued_pending_deletes(self):
        script = {'calls': [], 'sent': [], 'events': []}

        class _MidDelEngine(FakeEngine):
            def __init__(self, scr, svc_ref):
                super().__init__(scr)
                self._svc = svc_ref

            async def send_text(self, text):
                await super().send_text(text)
                if len(self.script['sent']) == 1:
                    self._svc._ctxs['TesterA']['pause_requested'] = True
                    slot = self._svc._state['runs']['TesterA']
                    slot['pause_requested'] = True

        async def _fast_sleep(_):
            await asyncio.sleep(0)

        svc = messager.MessagerService(
            lambda: self.cfg,
            lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: _MidDelEngine(script, svc),
            sleep_fn=_fast_sleep,
            post_send_settle=0.0,
            pre_send_settle=(0.0, 0.0),
        )
        svc.start(
            _valid_task(total_count=2, batch_size=1, delete_after_enabled=True, delete_after_seconds=10, rest_min_seconds=10, rest_max_seconds=10, order='sequential'),
            self.cfg,
            asyncio.get_running_loop(),
            visible_ok=False,
        )
        for _ in range(300):
            slot = (svc._state.get('runs') or {}).get('TesterA') or {}
            if slot.get('status') == 'paused' and svc._state.get('pending_deletes'):
                break
            await asyncio.sleep(0.01)
        self.assertEqual((svc._state.get('runs') or {}).get('TesterA', {}).get('status'), 'paused')
        with svc._lock:
            for item in svc._state.get('pending_deletes') or []:
                item['due_ts'] = 0.0
        svc.adjust_paused({'delete_after_enabled': False}, cfg=self.cfg, account='TesterA', resume_after=True)
        await svc.wait_all_done()
        snap = svc.summary(self.cfg)
        self.assertEqual(snap['status'], 'completed')
        self.assertEqual(snap['sent_count'], 2)
        self.assertEqual(snap['pending_delete_count'], 0)
        self.assertEqual([d['mid'] for d in script.get('deleted') or []], ['901'])

    async def test_post_send_error_ignored_when_server_mid_already_confirmed_and_auth_stop_logged(self):
        script = {'calls': [], 'sent': [], 'events': []}

        class _ErrAfterConfirmEngine(FakeEngine):
            async def detect_send_restriction(self, *, since_ts=None, check_popups=False):
                if since_ts is not None:
                    return {'kind': 'send_error', 'official_risk': False, 'subkind': 'send_error', 'reason': 'stale error bubble'}
                return None

        async def _fast_sleep(_):
            await asyncio.sleep(0)

        svc = messager.MessagerService(
            lambda: self.cfg,
            lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: _ErrAfterConfirmEngine(script),
            sleep_fn=_fast_sleep,
            post_send_settle=0.0,
            pre_send_settle=(0.0, 0.0),
        )
        svc.start(_valid_task(total_count=1, order='sequential'), self.cfg, asyncio.get_running_loop(), visible_ok=False)
        await svc.wait_all_done()
        snap = svc.summary(self.cfg)
        self.assertEqual(snap['status'], 'completed')
        self.assertEqual(snap['sent_count'], 1)
        self.assertEqual(len(script['sent']), 1)

        script2 = {'calls': [], 'sent': [], 'events': []}
        svc2 = messager.MessagerService(
            lambda: self.cfg,
            lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script2),
            sleep_fn=_fast_sleep,
            post_send_settle=0.0,
            pre_send_settle=(0.0, 0.0),
        )
        orig_verify = svc2.auth_service.verify_uid

        def _fail_second(uid, **kw):
            if len(script2['sent']) >= 1:
                return {'authorized': False, 'status': 'expired', 'uid': uid, 'jti': 'exp', 'expires_at': 1, 'expires_label': '已过期', 'permanent': False, 'note': '', 'reason': '中途过期'}
            return orig_verify(uid, **kw)

        with patch.object(svc2.auth_service, 'verify_uid', side_effect=_fail_second):
            svc2._pending_queues['TesterA'] = [(_valid_task(id='queued-after-auth'), False, False, {})]
            svc2.start(_valid_task(total_count=2, order='sequential'), self.cfg, asyncio.get_running_loop(), visible_ok=False)
            await svc2.wait_all_done()
        snap2 = svc2.summary(self.cfg)
        self.assertEqual(snap2['status'], 'completed')
        self.assertEqual(len(script2['sent']), 1)
        self.assertFalse(svc2._pending_queues.get('TesterA'))
        run_logs = ((snap2.get('runs') or [{}])[0].get('logs') or [])
        self.assertTrue(any((not it.get('ok')) and '授权已失效' in it.get('text', '') for it in run_logs))

    async def test_v1111_rate_limit_future_clamp_lock_failure_preserves_queue_and_auth_stop_notify(self):
        from core import notifications
        from unittest.mock import MagicMock

        async def _fast_sleep(_):
            await asyncio.sleep(0)

        script = {'calls': [], 'sent': [], 'events': []}
        svc = messager.MessagerService(
            lambda: self.cfg,
            lambda: False,
            base_dir=self.root,
            engine_factory=lambda acc, cfg: FakeEngine(script),
            sleep_fn=_fast_sleep,
            post_send_settle=0.0,
            pre_send_settle=(0.0, 0.0),
        )
        now_v = svc._rate_clock_ts(self.cfg)
        tkey = messager.target_key('TesterA', '-100101')
        # 1) Future timestamps > now+5s are filtered out; active recent timestamps clamp wait <= WINDOW + 1.0
        svc._state.setdefault('recent_send_timestamps', {})[tkey] = [now_v + 86400.0, now_v - 10.0, now_v - 5.0]
        wait_sec = svc._minute_rate_wait_needed('TesterA', '-100101', 2, now_ts=now_v, cfg=self.cfg)
        self.assertGreater(wait_sec, 40.0)
        self.assertLessEqual(wait_sec, messager.RATE_LIMIT_WINDOW_SECONDS + 1.0)

        svc._state['recent_send_timestamps'][tkey] = [now_v + 86400.0, now_v - 5.0]
        self.assertEqual(svc._minute_rate_wait_needed('TesterA', '-100101', 2, now_ts=now_v, cfg=self.cfg), 0.0)

        # 2) Acquiring run lock failure in start() must NOT drop _pending_queues['TesterA']
        queued_item = (_valid_task(id='keep-me'), False, False, {})
        svc._pending_queues['TesterA'] = [queued_item]
        with patch.object(svc, '_acquire_account_lock', side_effect=RuntimeError('lock held by another process')):
            with self.assertRaisesRegex(RuntimeError, 'lock held'):
                svc.start(_valid_task(id='starter'), self.cfg, asyncio.get_running_loop(), visible_ok=False)
        self.assertEqual(svc._pending_queues.get('TesterA'), [queued_item])
        svc._pending_queues.pop('TesterA', None)

        # 3) Auth expired stop notification fires even when only_on_issues=True
        fake_cfg = {'notifications': {'enabled': True, 'only_on_issues': True}}
        send_mock = MagicMock(return_value={'ok': True})
        with patch.object(notifications, 'get_key', return_value='SCT_FAKE_KEY'), \
             patch.object(notifications, 'send', send_mock):
            res = notifications.notify_messager_event(fake_cfg, {
                'run_id': 'r-auth-stop-v1111',
                'account': 'TesterA',
                'chat': '-100101',
                'status': 'completed',
                'auth_expired_stop': True,
                'sent_count': 1,
                'total_count': 2,
                'stop_reason': '授权到期停止',
            })
        self.assertTrue(res.get('ok'))
        send_mock.assert_called_once()
        self.assertIn('授权失效已停止', send_mock.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
