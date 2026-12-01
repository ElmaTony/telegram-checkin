"""Tests for anti-flood group chat messager core logic, service safety, API and frozen-account fast-fail."""
import asyncio
import copy
import json
import os
import random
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
from core import config, history as history_mod, log as log_mod, messager, runner, state
from web_engine import AccountFrozenError, ChatRestrictedError


CFG_BASE = {
    'schedule': {'timezone': 'Asia/Hong_Kong'},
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
        'interval_min_seconds': 60,
        'interval_max_seconds': 90,
        'batch_size': 1,
        'start_time': '09:00',
        'end_time': '12:00',
        'show_browser': False,
    }
    base.update(overrides)
    return base


class MessagerValidationTests(unittest.TestCase):
    def test_rejects_below_60_second_interval_and_invalid_ranges(self):
        for bad in (0, 1, 30, 59, -5):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, '60 秒'):
                messager.validate_messager_task(_valid_task(interval_min_seconds=bad, interval_max_seconds=90), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '不能小于最小'):
            messager.validate_messager_task(_valid_task(interval_min_seconds=120, interval_max_seconds=90), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '1 到 3'):
            messager.validate_messager_task(_valid_task(batch_size=4), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '非空发言内容'):
            messager.validate_messager_task(_valid_task(messages='  \n  '), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '500 字'):
            messager.validate_messager_task(_valid_task(messages=['a' * 501]), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '1 到 200'):
            messager.validate_messager_task(_valid_task(total_count=201), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '话题'):
            messager.validate_messager_task(_valid_task(is_forum=True, topic='', topic_id=''), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '单日安全上限'):
            messager.validate_messager_task(_valid_task(total_count=5, daily_limit=4), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '阶段休息最短时长'):
            messager.validate_messager_task(_valid_task(rest_every=2, rest_min_seconds=30), CFG_BASE)
        with self.assertRaisesRegex(ValueError, '阶段休息最长时长'):
            messager.validate_messager_task(_valid_task(rest_every=2, rest_min_seconds=300, rest_max_seconds=200), CFG_BASE)

    def test_window_capacity_and_cross_midnight_calculation(self):
        # 09:00-09:05 = 300s => max_safe = 300 // 60 + 1 = 6
        task, _ = messager.validate_messager_task(
            _valid_task(mode='window', start_time='09:00', end_time='09:05', total_count=6),
            CFG_BASE,
        )
        self.assertEqual(task['total_count'], 6)
        with self.assertRaisesRegex(ValueError, '最多可发送 6 条'):
            messager.validate_messager_task(
                _valid_task(mode='window', start_time='09:00', end_time='09:05', total_count=7),
                CFG_BASE,
            )

        # Runtime check when window partially elapsed (only 120s left -> max 3 messages)
        tz = ZoneInfo('Asia/Hong_Kong')
        now_dt = datetime(2026, 12, 1, 9, 3, 0, tzinfo=tz)
        with self.assertRaisesRegex(ValueError, '最多发送 3 条'):
            messager.validate_messager_task(
                _valid_task(mode='window', start_time='09:00', end_time='09:05', total_count=4),
                CFG_BASE,
                now_dt=now_dt,
                for_start=True,
            )

        # Cross-midnight window: 23:00-01:00 (2h = 7200s => max 121)
        now_night = datetime(2026, 12, 1, 23, 30, 0, tzinfo=tz)
        _, bounds = messager.validate_messager_task(
            _valid_task(mode='window', start_time='23:00', end_time='01:00', total_count=10),
            CFG_BASE,
            now_dt=now_night,
            for_start=True,
        )
        self.assertEqual(bounds['window_end'], datetime(2026, 12, 2, 1, 0, 0, tzinfo=tz))

    def test_shuffle_bag_never_repeats_adjacent_when_multiple_unique_messages(self):
        deck = messager.MessageDeck(['句一', '句二', '句三'], order='random', rng=random.Random(42))
        history = [deck.next() for _ in range(30)]
        self.assertEqual(set(history), {'句一', '句二', '句三'})
        for a, b in zip(history, history[1:]):
            self.assertNotEqual(a, b)

    def test_compute_next_delay_guardrails_and_jitter(self):
        rng = random.Random(7)
        # Equal interval still produces >= 60s positive jitter
        t_eq = _valid_task(interval_min_seconds=60, interval_max_seconds=60, total_count=5, batch_size=1)
        delay_eq, tag = messager.compute_next_delay(t_eq, 1, 1000.0, rng=rng)
        self.assertEqual(tag, 'interval')
        self.assertGreaterEqual(delay_eq, 60.0)
        self.assertLessEqual(delay_eq, 75.0)

        # Batch size > 1 still waits 60-90s between intra-batch sends
        t_batch = _valid_task(interval_min_seconds=300, interval_max_seconds=600, total_count=5, batch_size=2)
        d1, tag1 = messager.compute_next_delay(t_batch, 1, 1000.0, rng=rng)
        d2, tag2 = messager.compute_next_delay(t_batch, 2, 1100.0, rng=rng)
        self.assertEqual(tag1, 'batch_cooldown')
        self.assertTrue(60.0 <= d1 <= 90.0)
        self.assertEqual(tag2, 'interval')
        self.assertTrue(300.0 <= d2 <= 600.0)

        # Window mode respects >= 60s floor and stops cleanly if < 60s left
        t_win = _valid_task(mode='window', total_count=4)
        d_ok, w_tag = messager.compute_next_delay(t_win, 1, 1000.0, window_end_ts=1300.0, rng=rng)
        self.assertEqual(w_tag, 'window')
        self.assertGreaterEqual(d_ok, 60.0)
        self.assertLessEqual(d_ok, 180.0)  # must reserve >= (remaining-1)*60 = 120s
        d_stop, stop_reason = messager.compute_next_delay(t_win, 1, 1250.0, window_end_ts=1300.0, rng=rng)
        self.assertIsNone(d_stop)
        self.assertIn('60 秒', stop_reason)

        # Periodic rest break overrides shorter cycle delay every rest_every sends
        t_rest = _valid_task(interval_min_seconds=60, interval_max_seconds=90, total_count=6, rest_every=2, rest_min_seconds=180, rest_max_seconds=240)
        d_reg, tag_reg = messager.compute_next_delay(t_rest, 1, 1000.0, rng=rng)
        d_brk, tag_brk = messager.compute_next_delay(t_rest, 2, 1100.0, rng=rng)
        self.assertEqual(tag_reg, 'interval')
        self.assertTrue(60.0 <= d_reg <= 90.0)
        self.assertEqual(tag_brk, 'rest_break')
        self.assertTrue(180.0 <= d_brk <= 240.0)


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
        exc = self.script.get('open_exc')
        if exc:
            raise exc()

    async def _scroll_chat_bottom(self):
        self.script['events'].append('scroll')

    async def detect_send_restriction(self, *, since_ts=None, check_popups=False):
        if since_ts is None:
            return self.script.get('pre_risk')
        return self.script.get('post_risk')

    async def snapshot_incoming(self, mode='reply_only'):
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
        err = self.script.get('send_exc')
        if err:
            raise err()
        if self.script.get('temp_mid_only'):
            self.last_sent_mids.add('901.0001')
        else:
            self.last_sent_mids.add(str(900 + len(self.script['sent'])))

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
        config.save_config(self.cfg)

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self._tmp.cleanup()

    async def test_service_completes_all_messages_and_wraps_draft_and_locks(self):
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
        run_id = svc.start(_valid_task(total_count=3, order='sequential', interval_min_seconds=60, interval_max_seconds=80), self.cfg, asyncio.get_running_loop(), visible_ok=False)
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
        self.assertTrue(all(60.0 <= d <= 80.0 for d in delays))
        self.assertEqual(script['events'].count('draft_enter'), 3)
        self.assertEqual(script['events'].count('draft_exit'), 3)
        self.assertEqual(script['events'].count('close'), 3)
        # Never writes check-in history CSV files
        self.assertEqual(list((self.root / 'history').glob('*.csv')), [])

    async def test_circuit_breaker_halts_on_restriction_temp_mid_and_draft_warning(self):
        async def fast_sleep(_):
            await asyncio.sleep(0)

        cases = [
            ('frozen', {'open_exc': lambda: AccountFrozenError('您的账号已被冻结')}, 0, '冻结'),
            ('restricted', {'open_exc': lambda: ChatRestrictedError('管理员开启全员禁言')}, 0, '禁言'),
            ('post_flood', {'post_risk': {'kind': 'flood_or_restricted', 'reason': 'TOO_MANY_REQUESTS'}}, 1, 'TOO_MANY_REQUESTS'),
            ('temp_mid', {'temp_mid_only': True}, 1, '临时消息 ID'),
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
                svc.start(_valid_task(total_count=5), self.cfg, asyncio.get_running_loop(), visible_ok=False)
                for _ in range(100):
                    if not svc.active:
                        break
                    await asyncio.sleep(0.01)
                summary = svc.summary()
                self.assertEqual(summary['status'], 'halted_risk')
                self.assertEqual(len(script['sent']), expected_sent)
                self.assertIn(expected_err, summary['risk_error'])

    async def test_service_yields_to_checkin_and_stops_cleanly(self):
        script = {'calls': [], 'sent': [], 'events': []}
        self.busy = True

        async def controlled_sleep(sec):
            if sec >= 10:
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
            svc.start(_valid_task(total_count=2), self.cfg, asyncio.get_running_loop(), visible_ok=False)

        self.busy = False
        svc.start(_valid_task(total_count=2), self.cfg, asyncio.get_running_loop(), visible_ok=False)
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

    async def test_load_runtime_state_converges_stale_running_on_restart(self):
        for stale_status in ('waiting', 'paused'):
            messager._state_file(self.root).write_text(json.dumps({
                'run_id': 'oldrun', 'status': stale_status, 'sent_count': 2, 'total_count': 10,
                'task': _valid_task(), 'logs': [],
            }), encoding='utf-8')
            loaded = messager.load_runtime_state(base_dir=self.root)
            self.assertEqual(loaded['status'], 'interrupted')
            self.assertIsNone(loaded['next_send_at'])

    async def test_cross_run_cooldown_daily_limit_pause_resume_and_probe(self):
        async def fast_sleep(_):
            await asyncio.sleep(0)

        # 1) probe_target passes, detects slow_mode, and blocks unauthenticated session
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

        # 2) Run 1 completes 2 messages (daily_limit=3) -> Run 2 enforces >= 60s cross-run cooldown -> Run 3 hits quota limit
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
        svc.start(_valid_task(total_count=2, daily_limit=3, order='sequential', interval_min_seconds=60, interval_max_seconds=65), self.cfg, asyncio.get_running_loop(), visible_ok=False)
        for _ in range(100):
            if not svc.active:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc.summary()['sent_count'], 2)
        self.assertEqual(len(delays), 1)

        # Exceeding remaining daily quota (already=2, limit=3 -> total=2 rejected)
        with self.assertRaisesRegex(ValueError, '剩余安全配额'):
            svc.start(_valid_task(total_count=2, daily_limit=3), self.cfg, asyncio.get_running_loop(), visible_ok=False)

        # Starting immediately with total=1 stays within quota=3, and triggers cross-run cooldown >= ~59s + jitter
        delays.clear()
        svc.start(_valid_task(total_count=1, daily_limit=3), self.cfg, asyncio.get_running_loop(), visible_ok=False)
        for _ in range(100):
            if not svc.active:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(svc.summary()['status'], 'completed')
        self.assertEqual(len(delays), 1)
        self.assertGreaterEqual(delays[0], 55.0)
        with self.assertRaisesRegex(ValueError, '达到单群单日上限'):
            svc.start(_valid_task(total_count=1, daily_limit=3), self.cfg, asyncio.get_running_loop(), visible_ok=False)

        # 3) Pause / Resume preserves progress and completes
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
        svc_pr.start(_valid_task(account='TesterB', chat='-100201', title='Another Group', total_count=2, order='sequential'), self.cfg, asyncio.get_running_loop(), visible_ok=False)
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

        # 4) Window resume rejects if remaining window can no longer fit >=60s per remaining message
        tz = ZoneInfo('Asia/Hong_Kong')
        t_start = datetime(2026, 12, 1, 10, 0, 0, tzinfo=tz)
        t_expired = datetime(2026, 12, 1, 10, 4, 30, tzinfo=tz)
        with patch.object(messager, 'local_now', return_value=t_start):
            svc_win = messager.MessagerService(
                lambda: self.cfg, lambda: False, base_dir=self.root,
                engine_factory=lambda acc, cfg: FakeEngine({'calls': [], 'sent': [], 'events': []}),
                sleep_fn=lambda _: asyncio.sleep(0.05), post_send_settle=0.0,
            )
            svc_win.start(_valid_task(account='TesterB', chat='-100202', title='Win Group', mode='window', start_time='10:00', end_time='10:05', total_count=4), self.cfg, asyncio.get_running_loop(), visible_ok=False)
            for _ in range(100):
                if svc_win.summary()['sent_count'] == 1:
                    break
                await asyncio.sleep(0.01)
            svc_win.pause()
        with patch.object(messager, 'local_now', return_value=t_expired):
            with self.assertRaisesRegex(ValueError, '无法继续'):
                svc_win.resume(self.cfg)
        svc_win.stop()
        for _ in range(100):
            if not svc_win.active:
                break
            await asyncio.sleep(0.01)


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
        self.assertEqual(res.get_json()['guardrails']['min_interval_seconds'], 60)

        # Reject < 60s via API
        bad = self.client.post('/api/messager/start', json=_valid_task(interval_min_seconds=20))
        self.assertEqual(bad.status_code, 400)
        self.assertIn('60 秒', bad.get_json()['error'])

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
        start_res = self.client.post('/api/messager/start', json=_valid_task(account='TesterB', chat='-100201', total_count=5))
        self.assertEqual(start_res.status_code, 202)
        for _ in range(100):
            if self.svc.summary()['sent_count'] >= 1:
                break
            time.sleep(0.01)
        pause_res = self.client.post('/api/messager/pause', json={})
        self.assertEqual(pause_res.status_code, 200)
        for _ in range(100):
            if self.svc.summary()['status'] == 'paused':
                break
            time.sleep(0.01)
        self.assertEqual(self.svc.summary()['status'], 'paused')
        resume_res = self.client.post('/api/messager/resume', json={})
        self.assertEqual(resume_res.status_code, 200)
        stop_res = self.client.post('/api/messager/stop', json={})
        self.assertEqual(stop_res.status_code, 200)
        for _ in range(100):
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
        # Opened only the first chat; immediately aborted remaining 2 without looping through them
        self.assertEqual(calls, ['-1001'])
        self.assertEqual(set(retries['TesterA']), {'-1001', '-1002', '-1003'})
        for cid in ('-1001', '-1002', '-1003'):
            rec = st['_last']['TesterA'][cid]
            self.assertEqual(rec['confirm'], 'failed')
            self.assertFalse(rec['sent'])
            self.assertIn('冻结', rec['error'])


if __name__ == '__main__':
    unittest.main()
