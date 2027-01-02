"""Regression tests for audit fixes across locks, storage, config, notifications, GUI and runner."""
import asyncio
import copy
import http.client
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import checkin
import gui
import web_engine
from core import config, history as history_mod, locks, logic, log as log_mod, notifications, paths, runner, scheduler, state, storage

ROOT = Path(__file__).resolve().parents[1]
KEY = 'SCT' + 'a' * 24


class AuditFixUnitTests(unittest.TestCase):
    def test_file_lock_fails_immediately_when_held(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / 'round.lock'
            first = locks.FileLock(lock_path).acquire()
            try:
                started = time.monotonic()
                with self.assertRaises(RuntimeError):
                    locks.FileLock(lock_path).acquire()
                self.assertLess(time.monotonic() - started, 1.5)
            finally:
                first.release()

    def test_account_lock_path_is_case_insensitive(self):
        p1 = paths.account_lock_path(Path('/tmp/app'), 'MainAcc')
        p2 = paths.account_lock_path(Path('/tmp/app'), 'mainacc')
        self.assertEqual(p1, p2)

    def test_atomic_write_retries_transient_permission_error_on_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'state.json'
            calls = {'n': 0}
            real_replace = os.replace

            def flaky_replace(src, dst):
                calls['n'] += 1
                if calls['n'] < 3:
                    raise PermissionError('busy')
                return real_replace(src, dst)

            with patch.object(storage, '_WINDOWS', True), patch.object(storage.os, 'replace', side_effect=flaky_replace), patch.object(storage.time, 'sleep'):
                storage.atomic_write(target, '{"ok":true}')
            self.assertEqual(calls['n'], 3)
            self.assertEqual(target.read_text(encoding='utf-8'), '{"ok":true}')

    def test_config_validation_catches_audit_edge_cases(self):
        # ZoneInfo directory name should return readable error instead of raising OSError
        err = config.validate_config({'accounts': [], 'schedule': {'timezone': 'Asia'}})
        self.assertIsNotNone(err)
        self.assertIn('时区', err)

        # Empty message list, blank separators, trailing newline, leading space chat bypass
        cases = [
            {'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'method': 'text', 'message': []}]}]},
            {'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'method': 'command_button', 'message': '/sign', 'click_button': ' , '}]}]},
            {'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'method': 'image_text', 'image': 'a.jpg', 'message': '   '}]}]},
            {'accounts': [{'name': 'A', 'groups': [{'chat': '701', 'method': 'button_only', 'click_button': '签到\n'}]}]},
            {'accounts': [{'name': 'A', 'groups': [{'chat': ' -101', 'method': 'button_only', 'click_button': '签到'}]}]},
            {'accounts': [{'name': 'A', 'groups': [{'chat': '701', 'method': 'button_only', 'click_button': '签到', 'button_message': []}]}]},
        ]
        for bad in cases:
            with self.subTest(bad=bad):
                self.assertIsNotNone(config.validate_config(bad))

    def test_button_message_ref_accepts_int_http_and_single_query(self):
        self.assertEqual(logic.button_message_ref(12345), ('12345', None, None))
        self.assertEqual(logic.button_message_ref('http://t.me/c/999/42?single'), ('42', '-999', None))
        self.assertEqual(logic.button_message_ref('https://t.me/demo_group/10/42?thread=10&single'), ('42', '@demo_group', '10'))
        with self.assertRaises(ValueError):
            logic.button_message_ref(True)

    def test_notifications_catches_http_exception_without_leaking_key_and_truncates_utf8(self):
        with patch.object(notifications.urllib.request, 'urlopen', side_effect=http.client.IncompleteRead(b'part')):
            result = notifications._post(KEY, '标题\r\n换行', '中' * 15000)
        self.assertFalse(result['ok'])
        self.assertIn('IncompleteRead', result['error'])
        self.assertNotIn(KEY, result['error'])
        self.assertLessEqual(len(notifications._truncate_utf8('中' * 15000, 28000).encode('utf-8')), 28000)

        import ssl
        import urllib.error

        class DirectOK:
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def read(self, n): return b'{"code":0}'

        class FakeOpener:
            def __init__(self): self.calls = 0
            def open(self, req, timeout=15):
                self.calls += 1
                return DirectOK()

        fake_opener = FakeOpener()
        with patch.object(notifications.urllib.request, 'getproxies', return_value={'https': 'http://127.0.0.1:7897'}), \
             patch.object(notifications.urllib.request, 'urlopen', side_effect=urllib.error.URLError(ssl.SSLError('handshake eof'))), \
             patch.object(notifications.urllib.request, 'build_opener', return_value=fake_opener):
            fallback_res = notifications._post(KEY, '标题', '正文')
        self.assertTrue(fallback_res['ok'])
        self.assertEqual(fake_opener.calls, 1)

        # Direct pre-HTTP TLS handshake timeout retries once; post-connect read timeout does not retry
        with patch.object(notifications.urllib.request, 'getproxies', return_value={}), \
             patch.object(notifications.time, 'sleep'), \
             patch.object(notifications.urllib.request, 'urlopen', side_effect=[
                 urllib.error.URLError(TimeoutError('_ssl.c:993: The handshake operation timed out')),
                 DirectOK(),
             ]) as mock_open:
            retry_res = notifications._post(KEY, '标题', '正文')
        self.assertTrue(retry_res['ok'])
        self.assertEqual(mock_open.call_count, 2)

        with patch.object(notifications.urllib.request, 'getproxies', return_value={}), \
             patch.object(notifications.urllib.request, 'urlopen', side_effect=TimeoutError('read timed out')) as mock_no_retry:
            no_retry_res = notifications._post(KEY, '标题', '正文')
        self.assertFalse(no_retry_res['ok'])
        self.assertEqual(mock_no_retry.call_count, 1)

        # HTTP proxy CONNECT/tunnel timeout falls back to direct once
        with patch.object(notifications.urllib.request, 'getproxies', return_value={'https': 'http://127.0.0.1:7897'}), \
             patch.object(notifications.urllib.request, 'urlopen', side_effect=urllib.error.URLError(TimeoutError('timed out'))), \
             patch.object(notifications.urllib.request, 'build_opener', return_value=fake_opener):
            proxy_timeout_res = notifications._post(KEY, '标题', '正文')
        self.assertTrue(proxy_timeout_res['ok'])
        self.assertEqual(fake_opener.calls, 2)

    def test_resolve_proxy_supports_direct_and_authenticated_url(self):
        self.assertIsNone(web_engine.resolve_proxy({'web_proxy': 'direct'}))
        self.assertIsNone(web_engine.resolve_proxy({'web_proxy': 'NONE'}))
        proxy = web_engine.resolve_proxy({'web_proxy': 'http://alice:p%40ss@127.0.0.1:7890'})
        self.assertEqual(proxy, {'server': 'http://127.0.0.1:7890', 'username': 'alice', 'password': 'p@ss'})

    def test_checkin_cli_rejects_unknown_flags(self):
        with self.assertRaises(SystemExit) as ctx:
            checkin._parse_cli(['--unknown-flag'])
        self.assertNotEqual(ctx.exception.code, 0)

    def test_scheduler_handles_null_schedule_block(self):
        info = scheduler.describe({'accounts': [], 'schedule': None}, datetime(2026, 11, 4, 8, 0, tzinfo=ZoneInfo('Asia/Hong_Kong')))
        self.assertEqual(info['error'], '')
        self.assertIsNone(info['next_run'])

    def test_result_uses_global_keywords_and_record_last_respects_round_date(self):
        cfg = {'success_keywords': ['自定义全局命中']}
        res = runner._result({'chat': '-101', 'title': '示例群'}, [
            {'ok': True, 'clicked': False, 'with_image': False, 'sent': True, 'confirm': 'success', 'error': None,
             'replies': ['无关消息', '自定义全局命中 +10'], 'trusted_replies': ['无关消息', '自定义全局命中 +10'],
             'evidence': [{'source': 'reply_to_sent', 'mid': '1', 't': '自定义全局命中 +10'}]}
        ], cfg=cfg)
        self.assertEqual(res['result_text'], '自定义全局命中 +10')

        st = {'_last': {'A': {'-101': {'date': '2026-11-04', 'confirm': 'success'}}}}
        with patch.object(state, 'save_state'):
            state.record_last(st, 'A', '-102', {'confirm': 'success', 'replies': ['ok']}, mark_date='2026-11-04', today='2026-11-04')
        self.assertIn('-101', st['_last']['A'])
        self.assertIn('-102', st['_last']['A'])

    def test_blocked_systems_skips_siblings_after_unconfirmed_send(self):
        members = [
            {'chat': '-101', 'share_group': 'sys1'},
            {'chat': '-102', 'share_group': 'sys1'},
            {'chat': '-103', 'share_group': 'sys2'},
        ]
        st = {'_last': {'A': {'-101': {'date': '2026-11-04', 'confirm': 'unconfirmed', 'sent': True}}}}
        blocked = runner._blocked_systems(members, st, 'A', '2026-11-04')
        self.assertIn('sys1', blocked)
        self.assertNotIn('sys2', blocked)

    def test_configure_browser_path_discovers_repo_bundle_when_default_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            default_cache = root / 'ms-playwright'
            audit_browsers = root / '.audit-browsers'
            (audit_browsers / 'chromium-1200').mkdir(parents=True)
            with patch.object(paths, 'BASE_DIR', root), \
                 patch.object(paths, '_default_playwright_cache', return_value=default_cache), \
                 patch.object(paths.sys, 'frozen', False, create=True), \
                 patch.dict(os.environ, {'PLAYWRIGHT_BROWSERS_PATH': ''}):
                paths.configure_browser_path()
                self.assertEqual(Path(os.environ['PLAYWRIGHT_BROWSERS_PATH']), audit_browsers)

            # System cache with Chromium takes precedence over local fallback
            (default_cache / 'chromium-1200').mkdir(parents=True)
            with patch.object(paths, 'BASE_DIR', root), \
                 patch.object(paths, '_default_playwright_cache', return_value=default_cache), \
                 patch.object(paths.sys, 'frozen', False, create=True), \
                 patch.dict(os.environ, {'PLAYWRIGHT_BROWSERS_PATH': ''}):
                paths.configure_browser_path()
                self.assertEqual(os.environ.get('PLAYWRIGHT_BROWSERS_PATH'), '')

    def test_default_already_completed_keywords_and_config_whitespace_validation(self):
        self.assertEqual(logic.judge_replies({}, {}, ['签到失败，您今日已完成签到'], ['签到失败，您今日已完成签到']), 'success')
        self.assertEqual(logic.judge_replies({}, {}, ['打卡失败，今天已完成打卡'], ['打卡失败，今天已完成打卡']), 'success')
        self.assertIsNotNone(config.validate_config({'accounts': [{'name': ' Main', 'groups': []}]}))
        self.assertIsNotNone(config.validate_config({'accounts': [{'name': 'Main ', 'groups': []}]}))

        cfg = {
            'accounts': [{
                'name': 'Main',
                'groups': [
                    {'chat': ' #-101 ', 'title': ' 群甲 ', 'folder': ' 签到 ', 'share_group': '   ', 'primary': True, 'message': '签到'},
                    {'chat': '-102', 'title': '群乙', 'share_group': ' SysA ', 'primary': True, 'message': '签到'},
                ],
            }]
        }
        self.assertIsNone(config.validate_config(cfg))
        config.normalize_config(cfg)
        g1, g2 = cfg['accounts'][0]['groups']
        self.assertEqual(g1['chat'], '-101')
        self.assertEqual(g1['title'], '群甲')
        self.assertEqual(g1['folder'], '签到')
        self.assertNotIn('share_group', g1)
        self.assertNotIn('primary', g1)
        self.assertEqual(g2['share_group'], 'SysA')
        self.assertTrue(g2['primary'])

    def test_shared_system_recheck_and_second_pass_preserve_sibling_shared_success(self):
        import core.timeutil as timeutil
        today_s = f'{timeutil.now():%Y-%m-%d}'
        groups = [
            {'chat': '-101', 'title': 'G1', 'share_group': 'SysA', 'message': '签到'},
            {'chat': '-102', 'title': 'G2', 'share_group': 'SysA', 'message': '签到'},
        ]
        prev_base = {
            'date': today_s, 'confirm': 'unconfirmed', 'sent': True,
            'actions': [{'ok': True, 'confirm': 'unconfirmed', 'sent': True, 'sent_mids': ['10'], 'boundary': {'peer': '-101', 'cutoff': 1.0}}],
        }
        st = {
            '_last': {
                'Acc': {
                    '-101': copy.deepcopy(prev_base),
                    '-102': {**copy.deepcopy(prev_base), 'actions': [{'ok': True, 'confirm': 'unconfirmed', 'sent': True, 'sent_mids': ['20'], 'boundary': {'peer': '-102', 'cutoff': 1.0}}]},
                }
            }
        }

        class SharedRecheckEngine:
            def __init__(self, acc, cfg):
                self.last_draft_warning = None
                self._expected_peer = None
                self._last_actual_peer = None
            async def launch(self): pass
            async def ensure_login(self): pass
            async def close(self): pass

        async def fake_recheck(engine, group, result, cfg):
            if str(group['chat']) == '-101':
                return {'chat': '-101', 'name': 'G1', 'ok': True, 'confirm': 'success', 'sent': True, 'error': None, 'actions': [], 'replies': ['签到成功']}
            raise AssertionError('Sibling -102 should have been satisfied by shared propagation')

        with patch.object(web_engine, 'WebEngine', SharedRecheckEngine), \
             patch.object(runner, 'append_history'), \
             patch.object(state, 'save_state'), \
             patch.object(runner, '_recheck', side_effect=fake_recheck):
            retries = asyncio.run(runner._web_account_worker({'name': 'Acc', 'groups': groups}, {}, st, today_s, 0, 0, 1, ['-101', '-102'], recheck=True))
        self.assertEqual(retries, {})
        self.assertEqual(st['Acc']['-102'], today_s)
        self.assertEqual(st['_last']['Acc']['-102']['confirm'], 'success')
        self.assertEqual(st['_last']['Acc']['-102']['source'], 'shared')

        # Second-pass loop also skips targets already marked shared-success in state
        st2 = {}
        calls = {'recheck': 0}

        async def mock_send_unconfirmed(engine, state_obj, acc_name, group, cfg, lo, hi, today=None):
            act = {'method': 'text', 'ok': True, 'clicked': False, 'with_image': False, 'sent': True,
                   'confirm': 'unconfirmed', 'error': None, 'sent_mids': ['11'],
                   'boundary': {'peer': '-101', 'cutoff': 1.0}, 'replies': [], 'trusted_replies': [], 'evidence': []}
            return group['title'], [act], None, 'reply_only'

        async def second_pass_recheck(*args, **kwargs):
            calls['recheck'] += 1
            raise AssertionError('Already shared-success target should not be rechecked in second pass')

        original_store = runner._store

        def store_and_share(state_obj, acc_name, group, result, today, history=True):
            original_store(state_obj, acc_name, group, result, today, history=history)
            if str(group['chat']) == '-101':
                state_obj.setdefault(acc_name, {})['-101'] = today
                state_obj.setdefault('_last', {}).setdefault(acc_name, {})['-101'] = {
                    'date': today, 'confirm': 'success', 'source': 'shared', 'name': 'G1', 'replies': ['共享成功'],
                }

        with patch.object(web_engine, 'WebEngine', SharedRecheckEngine), \
             patch.object(runner, '_send_group_actions', side_effect=mock_send_unconfirmed), \
             patch.object(runner, '_store', side_effect=store_and_share), \
             patch.object(runner, 'append_history'), \
             patch.object(state, 'save_state'), \
             patch.object(runner, '_recheck', side_effect=second_pass_recheck):
            retries2 = asyncio.run(runner._web_account_worker(
                {'name': 'Acc', 'groups': [{'chat': '-101', 'title': 'G1'}]},
                {'reply_second_pass': True}, st2, today_s, 0, 0, 1, ['-101'], recheck=False,
            ))
        self.assertEqual(retries2, {})
        self.assertEqual(calls['recheck'], 0)
        self.assertEqual(st2['_last']['Acc']['-101']['source'], 'shared')


class AuditFixGuiTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'audit').mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix='regression-audit-', dir=ROOT / 'audit')
        self.root = Path(self.directory.name)
        self.profiles = self.root / 'data' / 'web_profiles'
        self.profiles.mkdir(parents=True)
        self.patches = [
            patch.object(config, 'CONFIG_PATH', self.root / 'config.yaml'),
            patch.object(gui, 'CONFIG_PATH', self.root / 'config.yaml'),
            patch.object(gui, 'BASE_DIR', self.root),
            patch.object(runner, 'BASE_DIR', self.root),
            patch.object(scheduler, 'BASE_DIR', self.root),
            patch.object(scheduler, 'STATE_PATH', self.root / 'data' / 'schedule-state.json'),
            patch.object(notifications, 'SECRETS_PATH', self.root / 'data' / 'secrets.json'),
            patch.object(notifications, 'STATUS_PATH', self.root / 'data' / 'notification-status.json'),
            patch.object(state, 'STATE_PATH', self.root / 'state.json'),
            patch.object(gui, 'HISTORY_DIR', self.root / 'history'),
            patch.object(history_mod, 'HISTORY_DIR', self.root / 'history'),
            patch.object(gui, 'LOG_PATH', self.root / 'checkin.log'),
            patch.object(log_mod, 'LOG_PATH', self.root / 'checkin.log'),
            patch.object(web_engine, 'PROFILES_DIR', self.profiles),
            patch.dict(os.environ, {'SERVERCHAN_SENDKEY': '', 'CHECKIN_GUI_TOKEN': ''}),
        ]
        for p in self.patches:
            p.start()
        self.orig_bot = gui.BOT.copy()
        self.orig_listen = gui._RUNTIME_LISTEN.copy()
        gui.BOT.update(busy=False, scanning=False, job=None, login_process=None, task=None, cancel_requested=False)
        gui._RUNTIME_LISTEN.update(host='127.0.0.1', token='')
        self.client = gui.app.test_client()

    def tearDown(self):
        gui.BOT.clear(); gui.BOT.update(self.orig_bot)
        gui._RUNTIME_LISTEN.clear(); gui._RUNTIME_LISTEN.update(self.orig_listen)
        for p in reversed(self.patches):
            p.stop()
        self.directory.cleanup()

    def test_gui_token_hidden_from_api_config_preserved_and_nonlocal_cannot_clear(self):
        cfg = {'gui_token': 'secret-token', 'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'message': '签到'}]}]}
        config.save_config(cfg)
        resp = self.client.get('/api/config', headers={'X-Token': 'secret-token'})
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn('gui_token', resp.json)
        self.assertEqual(resp.headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(resp.headers.get('Cache-Control'), 'no-store')

        # Saving config without gui_token preserves existing gui_token
        payload = {k: v for k, v in resp.json.items() if k != '_revision'}
        save_resp = self.client.post('/api/config', headers={'X-Token': 'secret-token'}, json={'cfg': payload, 'revision': resp.json['_revision']})
        self.assertEqual(save_resp.status_code, 200)
        self.assertEqual(config.load_config().get('gui_token'), 'secret-token')

        # Non-local listen rejects clearing gui_token
        gui._RUNTIME_LISTEN['host'] = '0.0.0.0'
        clear_resp = self.client.post('/api/config', headers={'X-Token': 'secret-token'}, json={'cfg': {**payload, 'gui_token': ''}})
        self.assertEqual(clear_resp.status_code, 400)

    def test_delete_and_swap_rename_scheduled_accounts(self):
        cfg = {
            'accounts': [
                {'name': 'A', 'groups': [{'chat': '-101', 'message': '签到'}]},
                {'name': 'B', 'groups': [{'chat': '-102', 'message': '签到'}]},
            ],
            'schedule': {**scheduler.DEFAULTS, 'enabled': True, 'accounts': ['A', 'B']},
        }
        config.save_config(cfg)
        (self.profiles / 'A').mkdir(); (self.profiles / 'A' / 'tag.txt').write_text('fromA', encoding='utf-8')
        (self.profiles / 'B').mkdir(); (self.profiles / 'B' / 'tag.txt').write_text('fromB', encoding='utf-8')
        state.save_state({'A': {'-101': '2026-11-04'}, 'B': {'-102': '2026-11-04'}})

        # Swap rename A <-> B
        swapped = copy.deepcopy(cfg)
        swapped['accounts'][0]['name'] = 'B'
        swapped['accounts'][1]['name'] = 'A'
        resp = self.client.post('/api/config', json={'cfg': swapped, 'renames': {'A': 'B', 'B': 'A'}})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual((self.profiles / 'B' / 'tag.txt').read_text(encoding='utf-8'), 'fromA')
        self.assertEqual((self.profiles / 'A' / 'tag.txt').read_text(encoding='utf-8'), 'fromB')
        st = state.load_state()
        self.assertIn('-101', st['B'])
        self.assertIn('-102', st['A'])

        # Delete scheduled account B should succeed and clean schedule.accounts
        del_resp = self.client.post('/api/delete_account', json={'account': 'B'})
        self.assertEqual(del_resp.status_code, 200, del_resp.get_data(as_text=True))
        saved_cfg = config.load_config()
        self.assertEqual(saved_cfg['schedule']['accounts'], ['A'])

    def test_corrupted_secrets_json_can_be_repaired_via_automation_api(self):
        config.save_config({'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'message': '签到'}]}]})
        notifications.SECRETS_PATH.parent.mkdir(parents=True, exist_ok=True)
        notifications.SECRETS_PATH.write_text('{corrupted', encoding='utf-8')
        resp = self.client.post('/api/automation', json={'sendkey': KEY, 'notifications': {'enabled': True, 'only_on_issues': False}})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(notifications.get_key(), KEY)

    def test_favicon_and_slim_status_actions_payload(self):
        import core.timeutil as timeutil
        cfg = {'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'message': '签到'}]}]}
        config.save_config(cfg)
        today = f'{timeutil.now(cfg):%Y-%m-%d}'
        state.save_state({
            '_last': {
                'A': {
                    '-101': {
                        'date': today,
                        'confirm': 'unconfirmed',
                        'sent': True,
                        'replies': ['duplicate reply'],
                        'evidence': [{'mid': '1002', 't': 'duplicate evidence', 'source': 'reply_to_sent', 'rm': '1001', 'btns': ['A'], 'out': False, 'peer': '-101'}],
                        'actions': [{
                            'method': 'text',
                            'sent': True,
                            'confirm': 'unconfirmed',
                            'sent_mids': ['1001'],
                            'confirmed_by_reply': True,
                            'boundary': {'peer': '-101', 'cutoff': 1700000000, 'seen': [str(i) for i in range(50)]},
                            'replies': ['duplicate reply'],
                            'evidence': [{'mid': '1002', 't': 'duplicate evidence'}],
                        }],
                    }
                }
            }
        })
        fav = self.client.get('/favicon.ico')
        self.assertIn(fav.status_code, (200, 204))
        resp = self.client.get('/api/status')
        self.assertNotIn(b'\\u', resp.data)
        status = resp.json
        group = status['accounts'][0]['groups'][0]
        self.assertTrue(group['can_recheck'])
        self.assertEqual(group['evidence'], [{'mid': '1002', 't': 'duplicate evidence', 'source': 'reply_to_sent', 'rm': '1001'}])
        action = group['actions'][0]
        self.assertNotIn('boundary', action)
        self.assertNotIn('replies', action)
        self.assertNotIn('evidence', action)
        self.assertTrue(action['confirmed_by_reply'])
        self.assertEqual(action['sent_mids'], ['1001'])

    def test_config_parse_endpoint_and_history_accounts_list(self):
        import core.history as history_mod
        yaml_resp = self.client.post('/api/config/parse', json={'text': 'gui_token: secret\naccounts:\n  - name: Demo\n    groups: []\n'})
        self.assertEqual(yaml_resp.status_code, 200)
        self.assertNotIn('gui_token', yaml_resp.json['cfg'])
        self.assertEqual(yaml_resp.json['cfg']['accounts'][0]['name'], 'Demo')

        json_resp = self.client.post('/api/config/parse', json={'text': '{"accounts":[{"name":"DemoJ","groups":[]}],"gui_token":"secret"}'})
        self.assertEqual(json_resp.status_code, 200)
        self.assertNotIn('gui_token', json_resp.json['cfg'])
        self.assertEqual(json_resp.json['cfg']['accounts'][0]['name'], 'DemoJ')

        self.assertEqual(self.client.post('/api/config/parse', json={'text': '- just a list'}).status_code, 400)
        self.assertEqual(self.client.post('/api/config/parse', json={'text': '   '}).status_code, 400)
        self.assertEqual(self.client.post('/api/config/parse', json={'text': 'accounts:\n  - name: Demo\n    groups:\n      - chat: "-101"\n        method: invalid_method\n'}).status_code, 400)
        self.assertEqual(self.client.post('/api/config/parse', json={'text': 'accounts:\n  - name: Demo\n    groups: []\nschedule:\n  time: 2026-11-28\n'}).status_code, 400)

        log_path = self.root / 'checkin.log'
        filler = '2026-11-28 00:00:00 [INFO] filler ' + ('x' * 600) + '\n'
        log_path.write_text(filler * 600 + '2026-11-28 09:00:00 [INFO] tail-marker\n', encoding='utf-8')
        with patch.object(gui, 'LOG_PATH', log_path):
            log_resp = self.client.get('/api/logs')
        self.assertEqual(log_resp.status_code, 200)
        self.assertIn('tail-marker', log_resp.json['text'])
        self.assertLessEqual(len(log_resp.json['text'].splitlines()), 500)

        hist_dir = self.root / 'history'
        hist_dir.mkdir(exist_ok=True)
        (hist_dir / '2026-11.csv').write_text(
            '\ufeff时间,账号,群聊,状态,详情\n'
            '2026-11-27 09:00:00,旧账号,示例群,成功,签到成功\n'
            '2026-11-27 09:01:00,Audit,Target,失败,超时\n',
            encoding='utf-8',
        )
        with patch.object(gui, 'HISTORY_DIR', hist_dir), patch.object(history_mod, 'HISTORY_DIR', hist_dir):
            resp = self.client.get('/api/history?account=Audit')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json['total'], 1)
        self.assertEqual(resp.json['accounts'], ['Audit', '旧账号'])

    def test_send_group_actions_retries_once_on_open_timeout_before_sending(self):
        from contextlib import asynccontextmanager
        import core.runner as runner

        class FlakyOpenEngine:
            def __init__(self):
                self.opens = 0
                self.sends = 0
                self.last_draft_warning = None
                self.last_sent_mids = set()
                self.last_replied = ['签到成功']
                self.last_evidence = [{'mid': '2', 't': '签到成功', 'source': 'private_chat'}]
                self.last_allowed_mids = ['1']
                self._expected_peer = '701'
                self._last_actual_peer = '701'
                self.send_started_at = 1.0
                self.send_started_monotonic = 1.0
                self.before_send = None
                self._next_send_at = 0

            async def open_chat(self, *args, **kwargs):
                self.opens += 1
                if self.opens == 1:
                    raise RuntimeError('打开 Target 超过 45 秒；未发送，请检查会话是否仍可访问')

            async def assert_destination(self): pass
            async def opened_chat_info(self): return {'pid': '701', 'title': 'Target'}
            @asynccontextmanager
            async def preserve_draft(self): yield
            async def snapshot_incoming(self, mode='after'): return {'peer': '701', 'cutoff': 1.0, 'seen': []}
            async def send_text(self, text):
                self.sends += 1
                self.last_sent_mids.add('1')
            async def watch_new_incoming(self, *args, **kwargs): return ['签到成功']

        eng = FlakyOpenEngine()
        cfg = {'reply_wait_seconds': 1}
        group = {'chat': '701', 'title': 'Target', 'method': 'text', 'message': '签到'}
        with patch.object(runner.asyncio, 'sleep', AsyncMock()):
            title, actions, err, mode = asyncio.run(runner._send_group_actions(eng, {}, 'A', group, cfg, 0, 0, today='2026-11-23'))
        self.assertEqual(eng.opens, 2)
        self.assertEqual(eng.sends, 1)
        self.assertIsNone(err)
        self.assertEqual(actions[0]['confirm'], 'success')

    def test_already_signed_verdict_mention_source_and_button_runner_wiring(self):
        self.assertEqual(logic.judge_replies({}, {}, ['您今天已经签到过了'], ['您今天已经签到过了']), 'success')
        self.assertEqual(logic.judge_replies({}, {}, ['签到失败，您今天已经签到过了'], ['签到失败，您今天已经签到过了']), 'success')
        self.assertEqual(logic.judge_replies({}, {}, ['签到失败，积分不足'], ['签到失败，积分不足']), 'failed')

        mention_res = runner._result({'chat': '-101', 'title': '示例群'}, [{
            'ok': True, 'clicked': False, 'with_image': False, 'sent': True, 'confirm': 'success', 'error': None,
            'replies': ['示例用户 签到成功'], 'trusted_replies': ['示例用户 签到成功'],
            'evidence': [{'source': 'mention_self', 'mid': '88', 't': '示例用户 签到成功'}],
        }])
        self.assertEqual(mention_res['source'], 'mention_self')

        from contextlib import asynccontextmanager

        class ButtonFakeEngine:
            def __init__(self):
                self.earliest_seen = None
                self.watch_kwargs = []
                self.last_draft_warning = None
                self.last_sent_mids = set()
                self.last_replied = ['签到成功 +10']
                self.last_evidence = [{'source': 'button_popup', 'mid': '40', 't': '签到成功 +10'}]
                self.last_allowed_mids = []
                self._expected_peer = '701'
                self._last_actual_peer = '701'
                self.send_started_at = 1.0
                self.send_started_monotonic = 1.0
                self.before_send = None
                self._next_send_at = 0
                self._active_mids = set()
                self._last_button_mid = '40'
                self._last_button_initial_text = '请选择'
                self._last_button_initial_buttons = ['确认签到']

            async def open_chat(self, *args, require_composer=True, **kwargs): pass
            async def assert_destination(self): pass
            async def opened_chat_info(self): return {'pid': '701', 'title': '示例机器人'}
            @asynccontextmanager
            async def preserve_draft(self): yield
            async def snapshot_incoming(self, mode='after'): return {'peer': '701', 'cutoff': 1.0, 'seen': []}
            async def click_existing_button(self, label, reference, earliest=0):
                self.earliest_seen = earliest
                if self.before_send:
                    await self.before_send()
                return '40'
            async def send_text(self, text):
                if self.before_send:
                    await self.before_send()
                self.last_sent_mids.add('10')
            async def click_button(self, label):
                self._active_mids.add('40')
                return True
            async def watch_new_incoming(self, known, seconds, mode='after', idle_after=2.0, sent_mids=None, started_at=None, is_complete=None, *, watch_button_mid=None, button_initial_text=None, button_initial_buttons=None, check_popup=False):
                self.watch_kwargs.append({
                    'sent_mids': list(sent_mids or []),
                    'watch_button_mid': watch_button_mid,
                    'button_initial_buttons': button_initial_buttons,
                    'check_popup': check_popup,
                })
                self.last_allowed_mids = sorted(sent_mids or [])
                return ['签到成功 +10']

        eng = ButtonFakeEngine()
        _, acts_btn, _, _ = asyncio.run(runner._send_group_actions(
            eng, {}, 'A', {'chat': '701', 'method': 'button_only', 'click_button': '点我签到'}, {'reply_wait_seconds': 0.05}, 0, 0, today='2026-11-25'))
        self.assertEqual(eng.earliest_seen, 0)
        self.assertEqual(acts_btn[0]['confirm'], 'success')
        self.assertTrue(eng.watch_kwargs[0]['check_popup'])

        eng2 = ButtonFakeEngine()
        _, acts_cmd, _, _ = asyncio.run(runner._send_group_actions(
            eng2, {}, 'A', {'chat': '701', 'method': 'command_button', 'message': '/checkin', 'click_button': '确认签到'}, {'reply_wait_seconds': 0.05}, 0, 0, today='2026-11-25'))
        self.assertEqual(acts_cmd[0]['confirm'], 'success')
        self.assertTrue(eng2.watch_kwargs[0]['check_popup'])
        self.assertEqual(eng2.watch_kwargs[0]['watch_button_mid'], '40')
        self.assertEqual(acts_cmd[0]['sent_mids'], ['10'])

        # Recheck caps live tail wait to 1.5s after collecting historical messages
        recheck_waits = []
        class RecheckEngine(ButtonFakeEngine):
            async def _scroll_chat_bottom(self): pass
            async def collect_feedback_history(self, boundary): return {'items': [], 'aliases': []}
            async def watch_new_incoming(self, known, seconds, *args, **kwargs):
                recheck_waits.append(seconds)
                self.last_allowed_mids = sorted(kwargs.get('sent_mids') or [])
                return []
        eng3 = RecheckEngine()
        prev = {'actions': [{'ok': True, 'clicked': False, 'with_image': False, 'error': None, 'confirm': 'unconfirmed', 'sent': True, 'sent_mids': ['10'], 'boundary': {'peer': '-101', 'cutoff': 1.0}}]}
        asyncio.run(runner._recheck(eng3, {'chat': '-101'}, prev, {'reply_wait_seconds': 6}))
        self.assertEqual(recheck_waits, [1.5])

        # Temporary-only sent_mids triggers recover_sent_mids during _recheck and missing_message_id hint
        temp_res = {'confirm': 'unconfirmed', 'actions': [{'ok': True, 'clicked': False, 'with_image': False, 'error': None, 'confirm': 'unconfirmed', 'sent': True, 'sent_mids': ['100.0001'], 'boundary': {'peer': '-101', 'cutoff': 1.0}}]}
        self.assertEqual(logic.feedback_hint({}, {}, temp_res)['code'], 'missing_message_id')

        class TempRecoverEngine(RecheckEngine):
            def __init__(self):
                super().__init__()
                self.recover_calls = 0
            async def recover_sent_mids(self, boundary, text=None):
                self.recover_calls += 1
                return {'sent_mids': ['501'], 'evidence': [], 'source': 'own_outgoing_history'}
        eng4 = TempRecoverEngine()
        rechecked = asyncio.run(runner._recheck(eng4, {'chat': '-101', 'message': '签到'}, temp_res, {'reply_wait_seconds': 6}))
        self.assertEqual(eng4.recover_calls, 1)
        self.assertIn('501', rechecked['actions'][0]['sent_mids'])

        # Recovering server mid reconciles stale temporary-ID warning even if reply is still missing
        warn_res = {'confirm': 'unconfirmed', 'actions': [{'ok': True, 'clicked': False, 'with_image': False, 'error': None, 'confirm': 'unconfirmed', 'sent': True, 'sent_mids': ['100.0001'], 'warning': '仅捕获临时消息 ID，尚未确认服务器接收', 'boundary': {'peer': '-101', 'cutoff': 1.0}}]}
        reconciled = asyncio.run(runner._recheck(eng4, {'chat': '-101', 'message': '签到'}, warn_res, {'reply_wait_seconds': 6}))
        self.assertNotIn('warning', reconciled['actions'][0])
        self.assertNotIn('临时消息 ID', reconciled['result_text'])

        # _STATUS_ACTION_KEYS preserves button_only for frontend hint rendering
        self.assertIn('button_only', gui._STATUS_ACTION_KEYS)

        # /api/status caps unrelated evidence items and truncates long spam text
        long_spam = '广' * 500
        slimmed = gui._slim_evidence([
            {'mid': '1', 't': '签到成功', 'source': 'reply_to_sent', 'rm': '10'},
            *[{'mid': str(i + 2), 't': long_spam, 'source': 'unrelated', 'rm': None} for i in range(15)],
        ])
        self.assertEqual(len(slimmed), 13)
        self.assertEqual(slimmed[0]['t'], '签到成功')
        self.assertLessEqual(len(slimmed[-1]['t']), 300)
        self.assertTrue(slimmed[-1]['t'].endswith('…'))

        # Multiline tracebacks stay intact when filtering /api/logs by ERROR
        multiline_log = self.root / 'multiline.log'
        multiline_log.write_text(
            '2026-11-29 00:10:00 [INFO] startup ok\n'
            '2026-11-29 00:11:00 [ERROR] task crashed\n'
            'Traceback (most recent call last):\n'
            '  File "app.py", line 1, in <module>\n'
            'RuntimeError: boom-marker\n'
            '2026-11-29 00:12:00 [INFO] trailing info\n',
            encoding='utf-8',
        )
        with patch.object(gui, 'LOG_PATH', multiline_log):
            err_log = self.client.get('/api/logs?level=ERROR').json['text']
        self.assertIn('task crashed', err_log)
        self.assertIn('Traceback (most recent call last):', err_log)
        self.assertIn('RuntimeError: boom-marker', err_log)
        self.assertNotIn('trailing info', err_log)

        # /api/stats skips out-of-range month CSVs and orders per_acc consistently by config order
        stats_cfg = {
            'accounts': [
                {'name': 'Second', 'groups': [{'chat': '-101', 'message': '签到'}]},
                {'name': 'First', 'groups': [{'chat': '-102', 'message': '签到'}]},
            ]
        }
        config.save_config(stats_cfg)
        import core.timeutil as timeutil
        hist_dir = self.root / 'history'
        hist_dir.mkdir(exist_ok=True)
        now_dt = timeutil.now(stats_cfg)
        cur_ym = f'{now_dt:%Y-%m}'
        today_s = f'{now_dt:%Y-%m-%d}'
        (hist_dir / f'{cur_ym}.csv').write_text(
            '\ufeff时间,账号,群聊,状态,详情\n'
            f'{today_s} 08:00:00,First,G1,成功,ok\n'
            f'{today_s} 08:01:00,Second,G2,成功,ok\n'
            f'{today_s} 08:02:00,First,G1,成功,ok\n',
            encoding='utf-8',
        )
        old_csv = hist_dir / '2000-01.csv'
        old_csv.write_text('\ufeff时间,账号,群聊,状态,详情\n2000-01-01 00:00:00,Old,G0,成功,ok\n', encoding='utf-8')
        real_open = Path.open
        opened_names = []

        def tracked_open(self_path, *a, **kw):
            opened_names.append(self_path.name)
            return real_open(self_path, *a, **kw)

        with patch.object(gui, 'HISTORY_DIR', hist_dir), patch.object(Path, 'open', tracked_open):
            stats_resp = self.client.get('/api/stats?days=7').json
        self.assertNotIn('2000-01.csv', opened_names)
        self.assertEqual([item['account'] for item in stats_resp['per_acc']], ['Second', 'First'])

        # Clearing all groups in an enabled schedule via POST /api/config auto-disables schedule with warning
        sch_cfg = {
            'accounts': [{'name': 'Second', 'groups': [{'chat': '-101', 'message': '签到'}]}],
            'schedule': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong', 'headless': True, 'catch_up': True, 'accounts': ['Second']},
        }
        config.save_config(sch_cfg)
        cleared_cfg = copy.deepcopy(sch_cfg)
        cleared_cfg['accounts'][0]['groups'] = []
        save_resp = self.client.post('/api/config', json={'cfg': cleared_cfg})
        self.assertEqual(save_resp.status_code, 200, save_resp.get_data(as_text=True))
        self.assertTrue(save_resp.json['warnings'])
        self.assertFalse(config.load_config()['schedule']['enabled'])

        # _recheck uses require_composer=False and includes button_mid for command_button
        class RecheckButtonEngine(ButtonFakeEngine):
            def __init__(self):
                super().__init__()
                self.open_require = None
            async def open_chat(self, *args, require_composer=True, **kwargs):
                self.open_require = require_composer
            async def _scroll_chat_bottom(self): pass
            async def collect_feedback_history(self, boundary): return {'items': [], 'aliases': []}
            async def watch_new_incoming(self, known, seconds, *args, **kwargs):
                self.watch_kwargs.append({
                    'sent_mids': list(kwargs.get('sent_mids') or []),
                    'watch_button_mid': kwargs.get('watch_button_mid'),
                })
                self.last_allowed_mids = sorted(kwargs.get('sent_mids') or [])
                self.last_replied = ['签到成功 +5']
                self.last_evidence = [{'source': 'button_popup', 'mid': '40', 't': '签到成功 +5'}]
                return ['签到成功 +5']
        eng5 = RecheckButtonEngine()
        cmd_btn_prev = {'actions': [{'ok': True, 'clicked': True, 'buttons_complete': True, 'button_mid': '40', 'with_image': False, 'error': None, 'confirm': 'unconfirmed', 'sent': True, 'sent_mids': ['10'], 'boundary': {'peer': '-101', 'cutoff': 1.0}}]}
        res5 = asyncio.run(runner._recheck(eng5, {'chat': '-101', 'method': 'command_button', 'message': '/sign', 'click_button': '确认'}, cmd_btn_prev, {'reply_wait_seconds': 6}))
        self.assertFalse(eng5.open_require)
        self.assertEqual(eng5.watch_kwargs[0]['watch_button_mid'], '40')
        self.assertEqual(eng5.watch_kwargs[0]['sent_mids'], ['10', '40'])
        self.assertEqual(res5['actions'][0]['sent_mids'], ['10'])
        self.assertEqual(res5['confirm'], 'success')

        # run_probe_round serializes browser launch + login checks across accounts
        probe_events = []
        class SerialProbeEngine:
            def __init__(self, acc, cfg): self.name = acc['name']
            async def launch(self):
                probe_events.append(('launch_enter', self.name))
                await asyncio.sleep(0.03)
            async def is_logged_in(self):
                probe_events.append(('login_done', self.name))
                return True
            async def probe_chat(self, chat, *args):
                return {'chat': chat, 'name': chat, 'ok': True, 'elapsed': 0}
            async def close(self): pass
        probe_cfg = {'accounts': [{'name': 'P1', 'groups': [{'chat': '-101'}]}, {'name': 'P2', 'groups': [{'chat': '-102'}]}]}
        with patch.object(runner, 'BASE_DIR', self.root), patch.object(web_engine, 'WebEngine', SerialProbeEngine):
            asyncio.run(runner.run_probe_round(probe_cfg))
        self.assertEqual(probe_events[:2], [('launch_enter', 'P1'), ('login_done', 'P1')])
        self.assertEqual(probe_events[2:], [('launch_enter', 'P2'), ('login_done', 'P2')])

    def test_button_only_recheck_and_hint_priority(self):
        self.assertEqual(logic.judge_replies({}, {}, ['签到失败，您今天已经签过了'], ['签到失败，您今天已经签过了']), 'success')
        self.assertEqual(logic.judge_replies({}, {}, ['打卡失败：今日无需重复打卡'], ['打卡失败：今日无需重复打卡']), 'success')

        unclicked = {'date': '2026-11-29', 'confirm': 'unconfirmed', 'actions': [{'button_only': True, 'clicked': False, 'boundary': {'peer': '701', 'cutoff': 1.0}}]}
        self.assertFalse(logic.recheck_eligible(unclicked, '2026-11-29'))

        btn_res = {
            'date': '2026-11-29',
            'confirm': 'unconfirmed',
            'actions': [{
                'button_only': True, 'ok': True, 'clicked': True, 'sent': True,
                'confirm': 'unconfirmed', 'button_mid': '40',
                'boundary': {'peer': '-101', 'cutoff': 1.0},
                'trusted_replies': ['签到成功 +10'],
                'replies': ['签到成功 +10'],
                'evidence': [],
            }],
        }
        self.assertTrue(logic.recheck_eligible(btn_res, '2026-11-29'))
        hint = logic.feedback_hint({'success_keywords': ['专属词']}, {}, btn_res)
        self.assertEqual(hint['code'], 'rule_mismatch')
        self.assertEqual(logic.feedback_hint({}, {}, btn_res)['code'], 'button_feedback')
        self.assertIn('按钮点击状态待核对', notifications._reason({'confirm': 'unconfirmed', 'actions': [{'button_only': True, 'clicked': False}]}, {}))
        self.assertIn('已点击按钮', notifications._reason({'confirm': 'unconfirmed', 'sent': True, 'actions': [{'button_only': True, 'clicked': True}]}, {}))

        # runner._recheck inspects button_only edits using persisted initial snapshot without re-clicking
        watch_calls = []

        class BtnOnlyRecheckEngine:
            def __init__(self):
                self.last_sent_mids = set()
                self.last_replied = []
                self.last_evidence = []
                self.last_allowed_mids = []
                self.click_calls = 0

            async def open_chat(self, *args, require_composer=True, **kwargs): pass
            async def _scroll_chat_bottom(self): pass
            async def collect_feedback_history(self, boundary): return {'items': [], 'aliases': []}
            async def click_existing_button(self, *args):
                self.click_calls += 1
                return '40'

            async def watch_new_incoming(self, known, seconds, *args, **kwargs):
                watch_calls.append(dict(kwargs))
                self.last_replied = ['🎉 今日已签到']
                self.last_evidence = [{'source': 'button_popup', 'mid': '40', 't': '🎉 今日已签到'}]
                self.last_allowed_mids = list(kwargs.get('sent_mids') or [])
                return ['🎉 今日已签到']

        eng = BtnOnlyRecheckEngine()
        prev_btn = {
            'actions': [{
                'button_only': True, 'ok': True, 'clicked': True, 'sent': True, 'confirm': 'unconfirmed',
                'button_mid': '40', 'button_initial_text': '请点击签到', 'button_initial_buttons': ['✅ 签到'],
                'boundary': {'peer': '-101', 'cutoff': 1.0}, 'replies': [], 'trusted_replies': [], 'evidence': [],
            }]
        }
        updated = asyncio.run(runner._recheck(eng, {'chat': '-101', 'method': 'button_only', 'click_button': '✅ 签到'}, prev_btn, {'reply_wait_seconds': 6}))
        self.assertEqual(eng.click_calls, 0)
        self.assertEqual(watch_calls[0]['watch_button_mid'], '40')
        self.assertEqual(watch_calls[0]['button_initial_text'], '请点击签到')
        self.assertEqual(watch_calls[0]['button_initial_buttons'], ['✅ 签到'])
        self.assertEqual(updated['confirm'], 'success')

    def test_probe_multi_action_image_scope_and_zero_group_accounts(self):
        img_file = self.root / 'check.jpg'
        img_file.write_bytes(b'jpg')
        probed_methods = []
        launched_accounts = []

        class MultiProbeEngine:
            def __init__(self, acc, cfg):
                self.name = acc['name']
                launched_accounts.append(self.name)

            async def launch(self): pass
            async def is_logged_in(self): return True
            async def close(self): pass

            async def probe_chat(self, chat, title=None, topic=None, folder=None, method=None, topic_id=None):
                probed_methods.append((self.name, chat, method))
                return {'chat': chat, 'name': title or chat, 'ok': True, 'elapsed': 0.01}

        multi_cfg = {
            'accounts': [
                {'name': 'A1', 'groups': [
                    {'chat': '-101', 'actions': [{'method': 'text', 'message': 'hi'}, {'method': 'image_text', 'message': 'img', 'image': str(img_file)}]},
                    {'chat': '-102', 'actions': [{'method': 'text', 'message': 'hi'}, {'method': 'image_only', 'image': 'missing.png'}]},
                ]},
                {'name': 'A2', 'groups': [{'chat': '-201', 'message': '签到'}]},
                {'name': 'EmptyAcc', 'groups': []},
            ]
        }
        with patch.object(runner, 'BASE_DIR', self.root), patch.object(web_engine, 'WebEngine', MultiProbeEngine):
            res_single = asyncio.run(runner.run_probe_round(multi_cfg, only='A1', chats=['-101']))
        self.assertEqual(launched_accounts, ['A1'])
        self.assertEqual(probed_methods, [('A1', '-101', 'image_text')])
        self.assertTrue(res_single['accounts'][0]['chats'][0]['ok'])

        probed_methods.clear()
        launched_accounts.clear()
        with patch.object(runner, 'BASE_DIR', self.root), patch.object(web_engine, 'WebEngine', MultiProbeEngine):
            res_missing = asyncio.run(runner.run_probe_round(multi_cfg, only='A1', chats=['-102']))
        self.assertFalse(res_missing['accounts'][0]['chats'][0]['ok'])
        self.assertIn('配置的图片不存在', res_missing['accounts'][0]['chats'][0]['error'])

        launched_accounts.clear()
        with patch.object(runner, 'BASE_DIR', self.root), patch.object(web_engine, 'WebEngine', MultiProbeEngine):
            res_empty = asyncio.run(runner.run_probe_round(multi_cfg, only='EmptyAcc'))
        self.assertEqual(launched_accounts, ['EmptyAcc'])
        self.assertTrue(res_empty['accounts'][0]['login'])
        self.assertEqual(res_empty['accounts'][0]['chats'], [])

    def test_gui_batch_recheck_cancel_login_judge_case_rename_and_logs(self):
        import core.timeutil as timeutil
        cfg = {
            'accounts': [
                {'name': 'Main', 'groups': [{'chat': '-101', 'message': '签到'}, {'chat': '-102', 'message': '签到'}]},
                {'name': 'Empty', 'groups': []},
            ]
        }
        config.save_config(cfg)
        today_s = f'{timeutil.now(cfg):%Y-%m-%d}'
        state.save_state({
            '_last': {
                'Main': {
                    '-101': {'date': today_s, 'confirm': 'unconfirmed', 'actions': [{'sent': True, 'sent_mids': ['11'], 'boundary': {'peer': '-101', 'cutoff': 1.0}}]},
                    '-102': {'date': today_s, 'confirm': 'success', 'actions': []},
                }
            }
        })

        batch_resp = self.client.post('/api/recheck', json={})
        self.assertEqual(batch_resp.status_code, 202, batch_resp.get_data(as_text=True))
        self.assertEqual(gui.TRIGGER['mode'], 'recheck')
        self.assertEqual(gui.TRIGGER['chats_by_account'], {'Main': ['-101']})
        self.client.post('/api/cancel', json={})

        probe_empty = self.client.post('/api/probe', json={'account': 'Empty'})
        self.assertEqual(probe_empty.status_code, 202)
        self.client.post('/api/cancel', json={})

        # Cancelling active login_process marks job cancelled instead of failed
        class FakeProc:
            def __init__(self): self.returncode = None
            def poll(self): return self.returncode
            def terminate(self): self.returncode = -15

        proc = FakeProc()
        gui.BOT.update(busy=True, scanning=False, cancel_requested=False, login_process=proc, job={'id': 'login1', 'mode': 'login', 'status': 'running'})
        self.assertEqual(self.client.post('/api/cancel', json={}).status_code, 200)
        with gui._lock:
            gui._refresh_login()
        self.assertEqual(gui.BOT['job']['status'], 'cancelled')
        self.assertEqual(gui.BOT['job']['error'], '')

        # /api/judge ignores generic failure words inside confirmation prompts unless group explicitly overrides
        judge_res = self.client.post('/api/judge', json={'text': '资料校验出现异常，是否确认继续打卡？', 'group': {}}).json
        self.assertEqual(judge_res['confirm'], 'unconfirmed')
        self.assertEqual(judge_res['hits']['fail_keywords'], [])

        # Orphan .loggedin marker blocks conflicting rename; pure-case rename updates profile path
        (self.profiles / 'Main').mkdir(exist_ok=True)
        (self.profiles / 'Main.loggedin').write_text('ok', encoding='utf-8')
        (self.profiles / 'Taken.loggedin').write_text('ok', encoding='utf-8')
        conflict_cfg = copy.deepcopy(cfg)
        conflict_cfg['accounts'][0]['name'] = 'Taken'
        conflict_resp = self.client.post('/api/config', json={'cfg': conflict_cfg, 'renames': {'Main': 'Taken'}})
        self.assertEqual(conflict_resp.status_code, 409)

        case_cfg = copy.deepcopy(cfg)
        case_cfg['accounts'][0]['name'] = 'main'
        case_resp = self.client.post('/api/config', json={'cfg': case_cfg, 'renames': {'Main': 'main'}})
        self.assertEqual(case_resp.status_code, 200)
        self.assertEqual(os.listdir(self.profiles).count('main'), 1)

        # /api/logs fast-path drops leading partial traceback without timestamp header
        big_log = self.root / 'big.log'
        filler = ''.join(f'2026-11-29 00:00:{i % 60:02d} [INFO] line-{i} ' + ('x' * 800) + '\n' for i in range(420))
        content = '2026-11-29 00:00:00 [ERROR] old err\nTraceback-orphan-part\n' + filler + '2026-11-29 00:10:00 [INFO] final-marker\n'
        big_log.write_text(content, encoding='utf-8')
        with patch.object(gui, 'LOG_PATH', big_log):
            log_text = self.client.get('/api/logs').json['text']
        first_line = log_text.splitlines()[0]
        self.assertRegex(first_line, r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}')
        self.assertIn('final-marker', log_text)

    def test_cli_recheck_and_probe_flags_and_dispatch(self):
        import app as app_entry
        args_recheck = checkin._parse_cli(['--recheck', '--account', 'A'])
        self.assertTrue(args_recheck.recheck)
        self.assertEqual(args_recheck.account, 'A')
        args_probe = checkin._parse_cli(['--probe'])
        self.assertTrue(args_probe.probe)
        with self.assertRaises(SystemExit):
            checkin._parse_cli(['--recheck', '--gui'])

        cfg = {'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'message': '签到'}]}]}
        today_s = f'{checkin.local_now(cfg):%Y-%m-%d}'
        config.save_config(cfg)
        state.save_state({'_last': {'A': {'-101': {'date': today_s, 'confirm': 'unconfirmed', 'actions': [{'sent': True, 'sent_mids': ['1'], 'boundary': {'peer': '-101', 'cutoff': 1.0}}]}}}})
        with patch.object(checkin, 'setup_logging'), \
             patch.object(checkin, 'load_config', return_value=cfg), \
             patch.object(checkin, 'load_state', side_effect=state.load_state), \
             patch.object(checkin, 'run_web_round', AsyncMock(return_value={})) as mock_round, \
             patch.object(checkin, 'run_probe_round', AsyncMock(return_value={'summary': {'total': 1, 'ok': 1, 'bad': 0, 'account_errors': 0}})) as mock_probe:
            with patch.object(sys, 'argv', ['app.py', '--recheck', '--account', 'A']):
                self.assertEqual(app_entry.main(), 0)
            mock_round.assert_awaited_once()
            self.assertTrue(mock_round.await_args.kwargs['recheck'])
            self.assertEqual(mock_round.await_args.kwargs['chats_by_account'], {'A': ['-101']})
            with patch.object(sys, 'argv', ['app.py', '--probe', '--account', 'A']):
                self.assertEqual(app_entry.main(), 0)
            mock_probe.assert_awaited_once_with(cfg, only='A')

    def test_shared_system_blocking_and_same_day_sync(self):
        import core.timeutil as timeutil
        cfg = {
            'accounts': [{
                'name': 'Main',
                'groups': [
                    {'chat': '-101', 'title': 'G1', 'share_group': 'SysA', 'message': '签到'},
                    {'chat': '-102', 'title': 'G2', 'share_group': 'SysA', 'message': '签到'},
                ],
            }]
        }
        config.save_config(cfg)
        today_s = f'{timeutil.now(cfg):%Y-%m-%d}'

        # Failed unsent does not block sibling
        state.save_state({'_last': {'Main': {'-101': {'date': today_s, 'confirm': 'failed', 'sent': False}}}})
        groups = self.client.get('/api/status').json['accounts'][0]['groups']
        self.assertFalse(groups[1]['system_blocked'])

        # Unconfirmed send blocks sibling from duplicate execution in UI
        state.save_state({'Main': {'-101': today_s}, '_last': {'Main': {'-101': {'date': today_s, 'confirm': 'unconfirmed', 'sent': True}}}})
        groups = self.client.get('/api/status').json['accounts'][0]['groups']
        self.assertFalse(groups[0]['system_blocked'])
        self.assertTrue(groups[1]['system_blocked'])

        # Same-day completed winner propagates to newly added member without launching browser
        state.save_state({'Main': {'-101': today_s}, '_last': {'Main': {'-101': {'date': today_s, 'confirm': 'success', 'name': 'G1', 'replies': ['签到成功']}}}})
        with patch.object(runner, 'BASE_DIR', self.root), \
             patch.object(runner, 'load_state', side_effect=state.load_state), \
             patch.object(runner, 'save_capture'), \
             patch.object(runner, '_web_account_worker', AsyncMock()) as worker:
            asyncio.run(runner.run_web_round(cfg, {}))
        worker.assert_not_called()
        synced = state.load_state()
        self.assertEqual(synced['Main']['-102'], today_s)
        self.assertEqual(synced['_last']['Main']['-102']['source'], 'shared')

    def test_recheck_preserves_draft_warning_and_rejects_hard_errors(self):
        import core.timeutil as timeutil
        hard_err = {'date': '2026-11-30', 'confirm': 'failed', 'actions': [{'ok': False, 'confirm': 'failed', 'error': '按钮缺失', 'sent': True, 'sent_mids': ['10'], 'boundary': {'peer': '-101', 'cutoff': 1.0}}]}
        self.assertFalse(logic.recheck_eligible(hard_err, '2026-11-30'))
        reviewable = {'date': '2026-11-30', 'confirm': 'failed', 'actions': [{'ok': True, 'confirm': 'failed', 'error': None, 'sent': True, 'sent_mids': ['10'], 'boundary': {'peer': '-101', 'cutoff': 1.0}}]}
        self.assertTrue(logic.recheck_eligible(reviewable, '2026-11-30'))

        today_s = f'{timeutil.now():%Y-%m-%d}'
        prev = {
            'date': today_s, 'confirm': 'unconfirmed', 'sent': True,
            'expected_peer': '-101', 'actual_peer': '-101', 'draft_warning': '草稿备份保留于 /tmp/draft.json',
            'actions': [{'ok': True, 'confirm': 'unconfirmed', 'sent': True, 'sent_mids': ['10'], 'boundary': {'peer': '-101', 'cutoff': 1.0}}],
        }
        st = {'_last': {'Audit': {'-101': copy.deepcopy(prev)}}}

        class RecheckFakeEngine:
            def __init__(self, acc, cfg):
                self.last_draft_warning = None
                self._expected_peer = None
                self._last_actual_peer = None
            async def launch(self): pass
            async def ensure_login(self): pass
            async def close(self): pass

        with patch.object(web_engine, 'WebEngine', RecheckFakeEngine), \
             patch.object(runner, 'append_history'), \
             patch.object(runner, '_recheck', AsyncMock(side_effect=RuntimeError('net timeout'))):
            await_res = asyncio.run(runner._web_account_worker({'name': 'Audit', 'groups': [{'chat': '-101', 'title': 'G1'}]}, {}, st, today_s, 0, 0, 1, ['-101'], recheck=True))
        saved = st['_last']['Audit']['-101']
        self.assertEqual(saved['draft_warning'], '草稿备份保留于 /tmp/draft.json')
        self.assertEqual(saved['expected_peer'], '-101')
        self.assertEqual(saved['confirm'], 'unconfirmed')
        self.assertIn('net timeout', saved['error'])
        self.assertEqual(await_res['Audit'], ['-101'])

        # Successful recheck also preserves draft_warning
        with patch.object(web_engine, 'WebEngine', RecheckFakeEngine), \
             patch.object(runner, 'append_history'), \
             patch.object(runner, '_recheck', AsyncMock(return_value={'chat': '-101', 'name': 'G1', 'ok': True, 'confirm': 'success', 'sent': True, 'error': None, 'actions': [], 'replies': ['ok'], 'draft_warning': ''})):
            asyncio.run(runner._web_account_worker({'name': 'Audit', 'groups': [{'chat': '-101', 'title': 'G1'}]}, {}, st, today_s, 0, 0, 1, ['-101'], recheck=True))
        self.assertEqual(st['_last']['Audit']['-101']['draft_warning'], '草稿备份保留于 /tmp/draft.json')
        self.assertEqual(st['_last']['Audit']['-101']['confirm'], 'success')

    def test_config_normalization_renames_titles_csv_and_scan_cancel(self):
        import concurrent.futures
        import core.history as history_mod
        import core.log as log_mod

        # Control newline validation & chat normalization
        self.assertIsNotNone(config.validate_config({'accounts': [{'name': 'Bad\nName', 'groups': []}]}))
        self.assertIsNotNone(config.validate_config({'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'title': 'Line1\r\nLine2'}]}]}))
        raw_cfg = {'accounts': [{'name': 'A', 'groups': [{'chat': ' #-101 ', 'message': '签到'}]}]}
        config.save_config(raw_cfg)
        self.assertEqual(config.load_config()['accounts'][0]['groups'][0]['chat'], '-101')

        # Duplicate rename target rejected
        dup_cfg = {'accounts': [{'name': 'C', 'groups': []}]}
        config.save_config({'accounts': [{'name': 'A', 'groups': []}, {'name': 'B', 'groups': []}]})
        self.assertEqual(self.client.post('/api/config', json={'cfg': dup_cfg, 'renames': {'A': 'C', 'B': 'C'}}).status_code, 400)

        # Deleting account prunes orphaned _titles while keeping shared group titles
        config.save_config({
            'accounts': [
                {'name': 'Keep', 'groups': [{'chat': '-101', 'message': '签到'}]},
                {'name': 'Drop', 'groups': [{'chat': '-101', 'message': '签到'}, {'chat': '-999', 'message': '签到'}]},
            ]
        })
        state.save_state({'_titles': {'-101': 'SharedTitle', '-999': 'OrphanTitle'}})
        self.assertEqual(self.client.post('/api/delete_account', json={'account': 'Drop'}).status_code, 200)
        titles = state.load_state()['_titles']
        self.assertEqual(titles, {'-101': 'SharedTitle'})

        # Naive ISO timestamp in last notification status does not raise TypeError
        notifications.STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        notifications.STATUS_PATH.write_text(json.dumps({'kind': 'test', 'time': '2026-11-30T10:00:00'}), encoding='utf-8')
        notifications.save_key(KEY)
        with patch.object(notifications, '_post', return_value={'ok': True, 'message': 'accepted', 'error': ''}):
            self.assertEqual(self.client.post('/api/notifications/test', json={}).status_code, 200)

        # NUL bytes in corrupted CSV do not crash /api/history
        hist_dir = self.root / 'history'
        hist_dir.mkdir(exist_ok=True)
        (hist_dir / '2026-11.csv').write_bytes('\ufeff时间,账号,群聊,状态,详情\n2026-11-30 09:00:00,Keep,G1,成功,ok\x00part\n'.encode('utf-8'))
        with patch.object(gui, 'HISTORY_DIR', hist_dir), patch.object(history_mod, 'HISTORY_DIR', hist_dir):
            h_resp = self.client.get('/api/history')
        self.assertEqual(h_resp.status_code, 200)
        self.assertEqual(h_resp.json['total'], 1)

        # Cancelled scan releases job as cancelled and returns 409 JSON
        def cancel_call(coro, **kwargs):
            coro.close()
            raise concurrent.futures.CancelledError()

        with patch.object(gui, 'call', side_effect=cancel_call):
            with patch.object(gui, 'load_state', return_value={}):
                scan_resp = self.client.get('/api/dialogs?account=Keep&refresh=1')
        self.assertEqual(scan_resp.status_code, 409)
        self.assertFalse(gui.BOT['busy'])
        self.assertEqual(gui.BOT['job']['status'], 'cancelled')

        # CHECKIN_NO_FILE_LOG=1 prevents creating RotatingFileHandler on production LOG_PATH
        prod_log = self.root / 'never_created.log'
        root_logger = log_mod.logging.getLogger()
        orig_handlers = list(root_logger.handlers)
        root_logger.handlers.clear()
        try:
            with patch.object(log_mod, 'LOG_PATH', prod_log), patch.dict(os.environ, {'CHECKIN_NO_FILE_LOG': '1'}):
                log_mod.setup_logging()
            self.assertFalse(prod_log.exists())
        finally:
            root_logger.handlers.clear()
            root_logger.handlers.extend(orig_handlers)

    def test_delete_session_clears_chat_cache_and_notification_clock_skew_and_rotated_logs(self):
        cfg = {'accounts': [{'name': 'Keep', 'groups': [{'chat': '-101', 'message': '签到'}]}, {'name': 'Other', 'groups': []}]}
        config.save_config(cfg)
        (self.profiles / 'Keep').mkdir(exist_ok=True)
        (self.profiles / 'Keep.loggedin').write_text('ok', encoding='utf-8')
        state.save_state({'_chat_cache': {'Keep': {'lists': {'': [{'id': '-101'}]}}, 'Other': {'lists': {}}}})

        del_resp = self.client.post('/api/delete_session', json={'account': 'Keep'})
        self.assertEqual(del_resp.status_code, 200)
        st = state.load_state()
        self.assertNotIn('Keep', st.get('_chat_cache', {}))
        self.assertIn('Other', st.get('_chat_cache', {}))

        # Future timestamp in notification status (negative delta) must not lock out preview tests
        notifications.STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        notifications.STATUS_PATH.write_text(json.dumps({'kind': 'test', 'time': '2099-12-31T23:59:59+08:00'}), encoding='utf-8')
        notifications.save_key(KEY)
        with patch.object(notifications, '_post', return_value={'ok': True, 'message': 'accepted', 'error': ''}):
            self.assertEqual(self.client.post('/api/notifications/test', json={}).status_code, 200)

        # /api/logs bridges rotated checkin.log.1 and freshly rotated checkin.log
        cur_log = self.root / 'checkin.log'
        rot_log = self.root / 'checkin.log.1'
        rot_log.write_text('2026-12-01 00:00:01 [ERROR] rotated-err-marker\n2026-12-01 00:00:02 [INFO] rotated-info-marker\n', encoding='utf-8')
        cur_log.write_text('2026-12-01 00:00:03 [INFO] current-info-marker\n', encoding='utf-8')
        all_text = self.client.get('/api/logs').json['text']
        self.assertIn('rotated-err-marker', all_text)
        self.assertIn('current-info-marker', all_text)
        err_text = self.client.get('/api/logs?level=ERROR').json['text']
        self.assertIn('rotated-err-marker', err_text)
        self.assertNotIn('current-info-marker', err_text)

    def test_run_web_round_shared_sync_writes_to_isolated_history_only(self):
        import core.timeutil as timeutil
        cfg = {'accounts': [{'name': 'Main', 'groups': [
            {'chat': '-101', 'title': 'G1', 'share_group': 'SysA', 'message': '签到'},
            {'chat': '-102', 'title': 'G2', 'share_group': 'SysA', 'message': '签到'},
        ]}]}
        config.save_config(cfg)
        today_s = f'{timeutil.now(cfg):%Y-%m-%d}'
        state.save_state({'Main': {'-101': today_s}, '_last': {'Main': {'-101': {'date': today_s, 'confirm': 'success', 'name': 'G1', 'replies': ['签到成功']}}}})
        with patch.object(runner, 'save_capture'):
            asyncio.run(runner.run_web_round(cfg, {}))
        ym = today_s[:7]
        self.assertTrue((self.root / 'history' / f'{ym}.csv').is_file())

    def test_image_methods_apply_eight_second_minimum_reply_wait(self):
        from contextlib import asynccontextmanager

        img = self.root / 'pic.png'
        img.write_bytes(b'\x89PNG\r\n\x1a\n')

        class MediaWatchEngine:
            def __init__(self):
                self.waits = []
                self.last_sent_mids = set()
                self.last_replied = []
                self.last_allowed_mids = []
                self.last_evidence = []
                self.last_draft_warning = None
                self._expected_peer = '-101'
                self._last_actual_peer = '-101'
                self._last_button_mid = None
                self._last_button_initial_text = ''
                self._last_button_initial_buttons = []
                self._active_mids = set()
                self.before_send = None
                self.send_started_at = 1.0
                self.send_started_monotonic = 1.0

            async def open_chat(self, *a, **kw): pass
            async def assert_destination(self, *a, **kw): return True
            async def opened_chat_info(self): return {'pid': '-101', 'title': 'DemoGroup'}
            @asynccontextmanager
            async def preserve_draft(self): yield
            async def snapshot_incoming(self, *a, **kw): return {'peer': '-101', 'cutoff': 1.0, 'seen': []}
            async def _scroll_chat_bottom(self): pass
            async def send_text(self, text):
                if self.before_send:
                    await self.before_send()
                self.last_sent_mids.add('10')
                self.send_started_monotonic = time.monotonic()
            async def send_image(self, path, caption):
                if self.before_send:
                    await self.before_send()
                self.last_sent_mids.add('20')
                self.send_started_monotonic = time.monotonic()
            async def watch_new_incoming(self, boundary, seconds, *a, **kw):
                self.waits.append(seconds)
                self.last_allowed_mids = sorted(kw.get('sent_mids') or [])
                return []

        for group, reply_wait, expected_wait in [
            ({'chat': '-101', 'method': 'image_text', 'message': 'hi', 'image': str(img)}, 6, 8.0),
            ({'chat': '-101', 'method': 'image_only', 'image': str(img)}, 6, 8.0),
            ({'chat': '-101', 'method': 'text', 'message': 'hi'}, 6, 6.0),
            ({'chat': '-101', 'method': 'image_text', 'message': 'hi', 'image': str(img)}, 0, 0.0),
        ]:
            eng = MediaWatchEngine()
            asyncio.run(runner._send_group_actions(eng, {}, 'A', group, {'reply_wait_seconds': reply_wait}, 0, 0, today='2026-12-03'))
            self.assertEqual(eng.waits, [expected_wait])

    def test_v167_history_lock_cache_invalidation_export_guard_corpus_and_notify_proxy(self):
        import concurrent.futures
        from core import messager

        # 1) append_history thread-safe under concurrent calls and retries PermissionError cleanly
        hist_dir = self.root / 'hist_concurrent'
        cfg_ok = {'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'title': 'Demo', 'message': '签到'}]}]}
        with patch.object(history_mod, 'HISTORY_DIR', hist_dir):
            def _write_one(idx):
                history_mod.append_history('A', {'name': f'G{idx}', 'confirm': 'success', 'ok': True, 'sent': True})
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(_write_one, range(12)))
            csv_files = list(hist_dir.glob('*.csv'))
            self.assertEqual(len(csv_files), 1)
            lines = csv_files[0].read_text(encoding='utf-8-sig').splitlines()
            self.assertEqual(sum(1 for ln in lines if ln.startswith('时间,账号,群聊')), 1)
            self.assertEqual(len(lines), 13)

            real_open = open
            calls = {'n': 0}
            def flaky_open(file, mode='r', *args, **kwargs):
                if str(file).endswith('.csv') and 'a' in mode and calls['n'] < 1:
                    calls['n'] += 1
                    raise PermissionError('transient lock')
                return real_open(file, mode, *args, **kwargs)
            with patch('builtins.open', side_effect=flaky_open), patch.object(history_mod.time, 'sleep'):
                history_mod.append_history('A', {'name': 'RetryGroup', 'confirm': 'success', 'ok': True, 'sent': True})
            lines_after = csv_files[0].read_text(encoding='utf-8-sig').splitlines()
            self.assertEqual(len(lines_after), 14)

        # 2) saving config via /api/config invalidates _CFG_CACHE cleanly
        config.save_config(cfg_ok)
        gui._invalidate_cfg_cache()
        first = gui.read_cfg()
        self.assertEqual(first['accounts'][0]['groups'][0]['title'], 'Demo')
        self.assertIsNotNone(gui._CFG_CACHE['sig'])
        upd_cfg = copy.deepcopy(cfg_ok)
        upd_cfg['accounts'][0]['groups'][0]['title'] = 'Next'
        with patch.object(gui, 'MESSAGER', messager.MessagerService(gui.read_cfg, lambda: False, base_dir=self.root, recover_on_init=False)):
            save_r = self.client.post('/api/config', json={'cfg': upd_cfg})
        self.assertEqual(save_r.status_code, 200)
        self.assertIsNone(gui._CFG_CACHE['sig'])
        self.assertEqual(gui.read_cfg()['accounts'][0]['groups'][0]['title'], 'Next')

        # 3) /api/cloud/export reserves BOT lock during async export and releases cleanly after completion
        config.save_config(cfg_ok)
        gui._invalidate_cfg_cache()
        observed_busy = []
        async def fake_export_bundle(out_p, **kw):
            observed_busy.append(bool(gui.BOT['busy']))
            Path(out_p).write_bytes(b'PK-bundle')
        with (
            patch.object(gui.migration, 'export_cloud_bundle_async', side_effect=fake_export_bundle),
            patch.object(gui, 'MESSAGER', messager.MessagerService(gui.read_cfg, lambda: False, base_dir=self.root, recover_on_init=False)),
        ):
            exp_resp = self.client.get('/api/cloud/export')
        self.assertEqual(exp_resp.status_code, 200)
        self.assertEqual(observed_busy, [True])
        self.assertFalse(gui.BOT['busy'])

        # 4) GUI manual messager endpoints respect visible_browser_available even if web_headless=True
        cfg_hl = {**cfg_ok, 'web_headless': True}
        config.save_config(cfg_hl)
        gui._invalidate_cfg_cache()
        cap_vis = []
        fake_msg = messager.MessagerService(gui.read_cfg, lambda: False, base_dir=self.root, recover_on_init=False)
        fake_msg.start = lambda data, cfg, loop, *, visible_ok=True, **kw: (cap_vis.append(visible_ok) or 'rid-1')
        dummy_loop = type('DummyLoop', (), {'is_running': lambda self: True})()
        with (
            patch.object(gui, 'visible_browser_available', return_value=True),
            patch.object(gui, 'MESSAGER', fake_msg),
            patch.dict(gui.BOT, {'loop': dummy_loop, 'busy': False, 'scanning': False}),
        ):
            r_msg = self.client.post('/api/messager/start', json={
                'account': 'A', 'chat': '-101', 'messages': ['测试'], 'show_browser': True,
            })
        self.assertEqual(r_msg.status_code, 202)
        self.assertEqual(cap_vis, [True])

        # 5) corpus.js checks selected category only when deciding multiLineBlocks
        corpus_src = (ROOT / 'static' / 'corpus.js').read_text(encoding='utf-8')
        self.assertIn("categorizedBlocks[category]", corpus_src)

        # 6) notifications._post honors explicit cfg web_proxy and falls back to direct on transport error
        class _RespOk:
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def read(self, n): return b'{"code":0}'

        class _ProxyOpener:
            def __init__(self, fail=False):
                self.calls = 0
                self.fail = fail
            def open(self, req, timeout=10):
                self.calls += 1
                if self.fail:
                    raise TimeoutError('proxy down')
                return _RespOk()

        p_ok = _ProxyOpener(fail=False)
        with (
            patch.object(notifications, 'resolve_proxy', return_value={'server': 'socks5://127.0.0.1:1080'}),
            patch.object(notifications, 'build_opener_for_proxy', return_value=p_ok),
        ):
            n_res = notifications._post(KEY, '标题', '正文', cfg={'web_proxy': 'socks5://127.0.0.1:1080'})
        self.assertTrue(n_res['ok'])
        self.assertEqual(p_ok.calls, 1)

        p_fail = _ProxyOpener(fail=True)
        d_ok = _ProxyOpener(fail=False)
        with (
            patch.object(notifications, 'resolve_proxy', return_value={'server': 'http://127.0.0.1:7890'}),
            patch.object(notifications, 'build_opener_for_proxy', return_value=p_fail),
            patch.object(notifications.urllib.request, 'build_opener', return_value=d_ok),
        ):
            n_fb = notifications._post(KEY, '标题', '正文', cfg={'web_proxy': 'http://127.0.0.1:7890'})
        self.assertTrue(n_fb['ok'])
        self.assertEqual(p_fail.calls, 1)
        self.assertEqual(d_ok.calls, 1)


class AuditFixRegression20261204Tests(unittest.TestCase):
    def test_probe_account_close_exception_does_not_raise_name_error(self):
        class BrokenCloseEngine:
            def __init__(self, account, cfg):
                self.account = account
                self.cfg = cfg

            async def launch(self):
                return None

            async def is_logged_in(self):
                return False

            async def close(self):
                raise RuntimeError('close failed')

        with patch('web_engine.WebEngine', BrokenCloseEngine):
            res = asyncio.run(runner._probe_account({'name': 'FixtureAcc', 'groups': []}, {}))
        self.assertEqual(res['account'], 'FixtureAcc')
        self.assertIs(res['login'], False)
        self.assertIn('未登录', res['error'])

    def test_normalize_config_cleans_topic_pua_glyphs(self):
        normalized = config.normalize_config({
            'accounts': [{
                'name': 'FixtureAcc',
                'groups': [{'chat': '-100101', 'title': 'DemoGroup', 'topic': '\ue000示例话题\u200b'}],
            }]
        })
        self.assertEqual(normalized['accounts'][0]['groups'][0]['topic'], '示例话题')

    def test_collect_log_records_caps_multiline_block_at_100_lines(self):
        lines = ['2026-12-04 00:00:00,000 [INFO] trace start'] + [f'detail line {i}' for i in range(140)]
        records = []
        gui._collect_log_records(lines, records)
        self.assertEqual(len(records), 1)
        self.assertEqual(len(records[0]), 100)
        self.assertEqual(records[0][-1], 'detail line 98')

    def test_probe_existing_gui_handles_http_401_token_error(self):
        import io
        import urllib.error

        err_401 = urllib.error.HTTPError(
            'http://127.0.0.1:8577/api/status', 401, 'Unauthorized', {},
            io.BytesIO(json.dumps({'error': '需要访问令牌'}).encode('utf-8')),
        )
        with patch('urllib.request.urlopen', side_effect=err_401):
            probed = gui._probe_existing_gui('0.0.0.0', 8577, '')
        self.assertEqual(probed, {'is_gui': True, 'version': '', 'auth_required': True})

        other_401 = urllib.error.HTTPError(
            'http://127.0.0.1:8577/api/status', 401, 'Unauthorized', {},
            io.BytesIO(b'{"error":"other service"}'),
        )
        with patch('urllib.request.urlopen', side_effect=other_401):
            probed_other = gui._probe_existing_gui('127.0.0.1', 8577, '')
        self.assertEqual(probed_other, {'is_gui': False, 'version': '', 'auth_required': False})

    def test_v150_config_null_list_validation_read_config_and_recheck_failed(self):
        self.assertIsNotNone(config.validate_config({
            'accounts': [{'name': 'FixtureAcc', 'groups': [{'chat': '-100101', 'method': 'text', 'message': None}]}],
        }))
        self.assertIsNotNone(config.validate_config({
            'accounts': [{'name': 'FixtureAcc', 'groups': [{'chat': '-100101', 'method': 'text', 'message': []}]}],
        }))
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / 'config.yaml'
            bad_path.write_text('accounts:\n  - name: "   "\n', encoding='utf-8')
            with patch.object(config, 'CONFIG_PATH', bad_path):
                with self.assertRaises(ValueError):
                    config.read_config()

        today = f'{gui.local_now():%Y-%m-%d}'
        with patch.object(gui, '_refresh_login'), \
             patch.object(gui, 'load_state', return_value={
                 '_last': {'FixtureAcc': {'-100101': {
                     'date': today, 'confirm': 'failed', 'sent': True, 'sent_mids': ['101'],
                     'actions': [{'ok': True, 'confirm': 'failed', 'error': None, 'sent': True, 'sent_mids': ['101'], 'boundary': {'peer': '-100101', 'cutoff': 1.0}}],
                 }}}
             }), \
             patch.object(gui, 'read_cfg', return_value={
                 'accounts': [{'name': 'FixtureAcc', 'groups': [{'chat': '-100101', 'title': 'Demo', 'method': 'text'}]}]
             }), \
             patch.object(gui, 'BOT', {'busy': False, 'scanning': False, 'job': {}}), \
             patch.object(gui, 'TRIGGER', {'event': gui.threading.Event()}):
            client = gui.app.test_client()
            resp = client.post('/api/recheck', json={})
            self.assertEqual(resp.status_code, 202)

    def test_v151_prune_state_and_pick_result_reply_and_config_whitespace(self):
        from core import state, logic
        st = {'EmptyGroupAcc': {'-1': '2026-12-05'}, 'RemovedAcc': {'-2': '2026-12-05'}}
        state.prune_state({'accounts': [{'name': 'EmptyGroupAcc'}]}, st)
        self.assertNotIn('RemovedAcc', st)
        self.assertIn('EmptyGroupAcc', st)

        best = logic.pick_result_reply({}, {}, ['操作成功，结算中', '🎉 签到成功，获得 10 积分'], 'success')
        self.assertIn('签到成功', best)

        self.assertIsNotNone(config.validate_config({
            'accounts': [{'name': 'FixtureAcc', 'groups': [
                {'chat': '-100101', 'method': 'text', 'message': 'hi', 'share_group': 'SysA', 'primary': True},
                {'chat': '-100102', 'method': 'text', 'message': 'hi', 'share_group': ' SysA ', 'primary': True},
            ]}],
        }))
        self.assertIsNotNone(config.validate_config({
            'accounts': [{'name': 'FixtureAcc', 'groups': [
                {'chat': '-100101', 'is_forum': True, 'topic': '\ue000\u200b', 'topic_id': '3'},
            ]}],
        }))

    def test_v166_tools_hardening_and_frontend_contracts(self):
        import urllib.request
        import yaml
        from tools import fetch_builds, privacy_check

        # ArtifactRedirect tolerates super().redirect_request(...) returning None
        redir = fetch_builds.ArtifactRedirect()
        req = urllib.request.Request('https://api.github.com/repos/a/b/actions/artifacts/1/zip', headers={'Authorization': 'Bearer tok'})
        with patch.object(urllib.request.HTTPRedirectHandler, 'redirect_request', return_value=None):
            self.assertIsNone(redir.redirect_request(req, None, 302, 'Found', {}, 'https://objects.githubusercontent.com/x'))

        # privacy_check tolerates corrupt secrets.json, ignores loopback proxy, extracts topic/folder/share_group
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            (troot / 'data').mkdir()
            (troot / 'data' / 'secrets.json').write_text('{bad json', encoding='utf-8')
            (troot / 'config.yaml').write_text(yaml.safe_dump({
                'web_proxy': 'http://127.0.0.1:7890',
                'accounts': [{'name': 'FixtureAcc', 'groups': [{'chat': '-101', 'title': 'DemoGrp', 'topic': 'SecretTopicXYZ', 'folder': 'SecretFolderXYZ', 'share_group': 'SecretShareXYZ'}]}],
            }, allow_unicode=True), encoding='utf-8')
            vals = privacy_check.private_values(troot)
            self.assertNotIn(b'http://127.0.0.1:7890', vals)
            self.assertIn(b'SecretTopicXYZ', vals)
            self.assertIn(b'SecretFolderXYZ', vals)
            self.assertIn(b'SecretShareXYZ', vals)

        app_js = (ROOT / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertNotIn("action==='retry'", app_js)
        self.assertNotIn('const padTime=', app_js)
        self.assertIn("data.boot_id", app_js)
        self.assertIn("allowSoftFail", (ROOT / 'static' / 'core.js').read_text(encoding='utf-8'))
        tokens_css = (ROOT / 'static' / 'design-tokens.css').read_text(encoding='utf-8')
        app_css = (ROOT / 'static' / 'app.css').read_text(encoding='utf-8')
        mobile_css = (ROOT / 'static' / 'mobile.css').read_text(encoding='utf-8')
        for css_text in (tokens_css, app_css, mobile_css):
            self.assertNotIn('var(--border)', css_text)
            self.assertNotIn('var(--ink)', css_text)
        self.assertIn('--mono:', tokens_css)

    def test_v168_config_messager_runner_security_and_scheduling(self):
        import io
        import urllib.error
        import yaml
        from core import messager, proxy

        # 1) config validation: account enabled/web_proxy, group enabled/reply_wait_seconds, non-loopback token, error context
        ok_cfg = {
            'accounts': [
                {
                    'name': 'AccA',
                    'enabled': False,
                    'web_proxy': 'socks5://127.0.0.1:1080',
                    'groups': [{'chat': '-101', 'title': 'DemoGrp', 'enabled': False, 'reply_wait_seconds': 15, 'method': 'text', 'message': 'hi'}],
                }
            ]
        }
        self.assertIsNone(config.validate_config(ok_cfg))
        norm_target = {'accounts': [{'name': 'AccA', 'web_proxy': '   ', 'groups': [{'chat': ' -101 ', 'title': 'DemoGrp'}]}]}
        config.normalize_config(norm_target)
        self.assertNotIn('web_proxy', norm_target['accounts'][0])

        self.assertIsNotNone(config.validate_config({'accounts': [], 'web_proxy': 'http://'}))
        self.assertIsNotNone(config.validate_config({'accounts': [{'name': 'AccA', 'web_proxy': 'bad://', 'groups': []}]}))
        with patch.dict(os.environ, {'CHECKIN_GUI_TOKEN': ''}):
            self.assertIn('gui_token', config.validate_config({'accounts': [], 'gui_host': '0.0.0.0'}))
        with patch.dict(os.environ, {'CHECKIN_GUI_TOKEN': 'env-tok'}):
            self.assertIsNone(config.validate_config({'accounts': [], 'gui_host': '0.0.0.0'}))
        self.assertIsNotNone(config.validate_config({'accounts': [{'name': 'AccA', 'enabled': False, 'groups': [{'chat': '-101', 'message': 'hi'}]}], 'schedule': {'enabled': True}}))
        ctx_err = config.validate_config({'accounts': [{'name': 'CtxAcc', 'groups': [{'chat': '-101', 'title': 'CtxGroup', 'reply_wait_seconds': -5}]}]})
        self.assertIn('CtxAcc', ctx_err)
        self.assertIn('CtxGroup', ctx_err)

        # 2) Flat /api/config save, batch account swap + removal + rollback, /api/delete_account had_selected
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            state_path = root / 'state.json'
            profiles_dir = root / 'data' / 'web_profiles'
            profiles_dir.mkdir(parents=True)
            base_cfg = {
                'accounts': [
                    {'name': 'A', 'groups': [{'chat': '-101', 'method': 'text', 'message': 'hi'}]},
                    {'name': 'B', 'groups': [{'chat': '-102', 'method': 'text', 'message': 'hi'}]},
                    {'name': 'C', 'groups': [{'chat': '-103', 'method': 'text', 'message': 'hi'}]},
                ],
                'schedule': {'enabled': True, 'time': '09:00', 'accounts': ['C']},
            }
            cfg_path.write_text(yaml.safe_dump(base_cfg, allow_unicode=True), encoding='utf-8')
            state_path.write_text(json.dumps({'A': {'-101': '2026-12-09'}, 'C': {'-103': '2026-12-09'}, '_last': {'C': {'-103': {'confirm': 'success'}}}}), encoding='utf-8')
            svc = messager.MessagerService(lambda: gui.read_cfg(), lambda: bool(gui.BOT.get('busy')), base_dir=root)
            svc.save_tasks([
                {'id': 'tA', 'name': 'TaskA', 'account': 'A', 'chat': '-101', 'messages': ['a'], 'total_count': 5, 'interval_min_seconds': 3, 'interval_max_seconds': 5},
                {'id': 'tB', 'name': 'TaskB', 'account': 'B', 'chat': '-102', 'messages': ['b'], 'total_count': 5, 'interval_min_seconds': 3, 'interval_max_seconds': 5},
                {'id': 'tC', 'name': 'TaskC', 'account': 'C', 'chat': '-103', 'messages': ['c'], 'total_count': 5, 'interval_min_seconds': 3, 'interval_max_seconds': 5},
            ], base_cfg)
            client = gui.app.test_client()
            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch('core.config.CONFIG_PATH', cfg_path),
                patch('core.state.STATE_PATH', state_path),
                patch.object(gui, 'load_state', lambda: state.load_state()),
                patch.object(gui, 'save_state', lambda s: state.save_state(s)),
                patch('web_engine.PROFILES_DIR', profiles_dir),
                patch.object(gui, 'MESSAGER', svc),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'job': {}}),
            ):
                gui._invalidate_cfg_cache()
                gui._invalidate_state_cache()
                rev0 = client.get('/api/config').get_json()['_revision']
                flat_payload = copy.deepcopy(base_cfg)
                flat_payload['revision'] = rev0
                flat_payload['renames'] = {}
                r_flat = client.post('/api/config', json=flat_payload)
                self.assertEqual(r_flat.status_code, 200)
                saved_disk = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
                self.assertNotIn('revision', saved_disk)
                self.assertNotIn('renames', saved_disk)

                # Atomic swap A <-> B and remove C (with rollback on subsequent exception first)
                swapped_cfg = {
                    'accounts': [
                        {'name': 'B', 'groups': [{'chat': '-101', 'method': 'text', 'message': 'hi'}]},
                        {'name': 'A', 'groups': [{'chat': '-102', 'method': 'text', 'message': 'hi'}]},
                    ],
                    'schedule': {'enabled': True, 'time': '09:00', 'accounts': ['A']},
                }
                with patch.object(svc, 'apply_account_changes', side_effect=RuntimeError('boom')):
                    r_fail = client.post('/api/config', json={'cfg': swapped_cfg, 'renames': {'A': 'B', 'B': 'A'}})
                    self.assertEqual(r_fail.status_code, 409)
                self.assertEqual([a['name'] for a in yaml.safe_load(cfg_path.read_text(encoding='utf-8'))['accounts']], ['A', 'B', 'C'])

                r_swap = client.post('/api/config', json={'cfg': swapped_cfg, 'renames': {'A': 'B', 'B': 'A'}})
                self.assertEqual(r_swap.status_code, 200)
                tasks_after = {t['id']: t['account'] for t in svc.get_payload(swapped_cfg)['tasks']}
                self.assertEqual(tasks_after, {'tA': 'B', 'tB': 'A'})
                st_after = json.loads(state_path.read_text(encoding='utf-8'))
                self.assertNotIn('C', st_after)

                # /api/delete_account deletes the only selected schedule account ('B' after rename A->B) while 'A' remains -> auto disables schedule
                r_del = client.post('/api/delete_account', json={'account': 'B'})
                self.assertEqual(r_del.status_code, 200)
                final_cfg = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
                self.assertFalse(final_cfg['schedule']['enabled'])
                self.assertEqual(final_cfg['schedule']['accounts'], [])

        # 3) CSV injection sanitization, custom keyword priority & links, scheduler .bak recovery, notifications direct proxy
        self.assertEqual(history_mod._csv_safe_cell('=CMD()\nnext'), "'=CMD() / next")
        self.assertEqual(history_mod._csv_safe_cell('\t+1'), "'\t+1")
        self.assertEqual(logic.judge_replies({'fail_keywords': ['今日名额已满']}, {'success_keywords': ['成功']}, ['签到成功，今日名额已满']), 'failed')
        self.assertEqual(logic.judge_replies({}, {}, ['是否确认继续签到？若成功会再通知，失败可重试']), 'unconfirmed')
        self.assertEqual(logic.button_message_ref('https://www.telegram.me/c/123456/78'), ('78', '-123456', None))

        with tempfile.TemporaryDirectory() as stmp:
            rt_path = Path(stmp) / 'schedule-state.json'
            with patch.object(scheduler, 'STATE_PATH', rt_path):
                scheduler.write_runtime({'last_date': '2026-12-10', 'job_id': 'job-1'})
                rt_path.write_text('{corrupt', encoding='utf-8')
                self.assertEqual(scheduler.read_runtime(), {'last_date': '2026-12-10', 'job_id': 'job-1'})

        events = []
        class _FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, size=-1):
                return b'{"code":0}'
        class _FakeOpener:
            def __init__(self, tag, fail_code=None):
                self.tag = tag
                self.fail_code = fail_code
            def open(self, req, timeout=10):
                events.append(self.tag)
                if self.fail_code is not None:
                    raise urllib.error.HTTPError(req.full_url, self.fail_code, 'Err', {}, io.BytesIO(b'{}'))
                return _FakeResp()
        with (
            patch.object(notifications, 'resolve_proxy', return_value={'server': 'http://127.0.0.1:7890'}),
            patch.object(notifications, 'build_opener_for_proxy', side_effect=lambda u: _FakeOpener('proxy:' + u, fail_code=400)),
            patch.object(notifications.urllib.request, 'build_opener', side_effect=lambda *a: _FakeOpener('direct')),
        ):
            r_dir = notifications._post('SCT' + 'a' * 24, 't', 'd', cfg={'web_proxy': 'direct'})
            self.assertTrue(r_dir['ok'])
            self.assertEqual(events, ['direct'])
            events.clear()
            r_400 = notifications._post('SCT' + 'a' * 24, 't', 'd', cfg={'web_proxy': 'http://127.0.0.1:7890'})
            self.assertFalse(r_400['ok'])
            self.assertEqual(events, ['proxy:http://127.0.0.1:7890'])
        events.clear()
        with (
            patch.object(notifications, 'resolve_proxy', return_value={'server': 'http://127.0.0.1:7890'}),
            patch.object(notifications, 'build_opener_for_proxy', side_effect=lambda u: _FakeOpener('proxy:' + u, fail_code=502)),
            patch.object(notifications.urllib.request, 'build_opener', side_effect=lambda *a: _FakeOpener('direct')),
        ):
            r_502 = notifications._post('SCT' + 'a' * 24, 't', 'd', cfg={'web_proxy': 'http://127.0.0.1:7890'})
            self.assertTrue(r_502['ok'])
            self.assertEqual(events, ['proxy:http://127.0.0.1:7890', 'direct'])

        # 4) runner skips disabled accounts/groups on full run, but permits explicit single run
        called = []
        async def fake_worker(acc, cfg, st_obj, today, lo, hi, wait_seconds, chats, *a, **kw):
            called.append(acc['name'])
            return {}
        run_cfg = {
            'accounts': [
                {'name': 'DisAcc', 'enabled': False, 'groups': [{'chat': '-101'}]},
                {'name': 'DisGrpAcc', 'groups': [{'chat': '-301', 'enabled': False}]},
                {'name': 'OnAcc', 'groups': [{'chat': '-201', 'enabled': False}, {'chat': '-202'}]},
            ]
        }
        with tempfile.TemporaryDirectory() as rtmp, patch.object(runner, 'BASE_DIR', Path(rtmp)), patch.object(runner, 'load_state', return_value={}), patch.object(runner, 'prune_state'), patch.object(runner, 'save_capture'), patch.object(runner, '_web_account_worker', side_effect=fake_worker):
            asyncio.run(runner.run_web_round(run_cfg, {}))
            self.assertEqual(called, ['OnAcc'])
            called.clear()
            asyncio.run(runner.run_web_round(run_cfg, {}, only='DisAcc'))
            self.assertEqual(called, ['DisAcc'])

        sent_chats = []
        class _DummyWebEngine:
            def __init__(self, *a, **kw): pass
            async def launch(self): pass
            async def ensure_login(self): pass
            async def close(self): pass
        async def _fake_send(engine, st_obj, acc_name, group, cfg_obj, lo, hi, today=''):
            sent_chats.append(str(group['chat']))
            return group, [{'ok': True, 'confirm': 'success'}], None, None
        def _fake_result(group, actions, engine=None, error=None, cfg=None):
            return {'chat': str(group['chat']), 'confirm': 'success' if not error else 'failed', 'sent': True}
        with patch.object(web_engine, 'WebEngine', _DummyWebEngine), patch.object(runner, '_send_group_actions', side_effect=_fake_send), patch.object(runner, '_result', side_effect=_fake_result), patch.object(runner, '_store'):
            asyncio.run(runner._web_account_worker(run_cfg['accounts'][2], run_cfg, {}, '2026-12-10', 0, 0, 0, None))
            self.assertEqual(sent_chats, ['-202'])
            sent_chats.clear()
            asyncio.run(runner._web_account_worker(run_cfg['accounts'][2], run_cfg, {}, '2026-12-10', 0, 0, 0, ['-201']))
            self.assertEqual(sent_chats, ['-201'])

        # 5) Frontend JS contracts for v1.6.8
        core_js = (ROOT / 'static' / 'core.js').read_text(encoding='utf-8')
        msg_js = (ROOT / 'static' / 'messager.js').read_text(encoding='utf-8')
        app_js = (ROOT / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('uploadFile', core_js)
        self.assertIn('hydrateAuthImages', core_js)
        self.assertIn('if(!draft.id)', msg_js)
        self.assertIn('telegram.me', app_js)


class AuditV1100FixesUnitTests(unittest.TestCase):
    def test_security_headers_and_global_500_json_and_proxy_redaction(self):
        from core import proxy as proxy_mod

        # 1) URL credential redaction handles user:pass and special characters
        raw_err = 'connect socks5://alice:p@ssword!@127.0.0.1:1080 failed via http://bob:secret123@proxy.example:8080/tunnel'
        sanitized = proxy_mod._sanitize_err_text(raw_err)
        self.assertNotIn('p@ssword!', sanitized)
        self.assertNotIn('secret123', sanitized)
        self.assertIn('socks5://***@127.0.0.1:1080', sanitized)
        self.assertIn('http://***@proxy.example:8080', sanitized)

        # 2) gui._security_headers forces no-store on static/api while allowing preview cache, and 500 handler returns JSON
        client = gui.app.test_client()
        r_static = client.get('/static/core.js')
        self.assertEqual(r_static.status_code, 200)
        self.assertEqual(r_static.headers.get('Cache-Control'), 'no-store')

        prev_prop = gui.app.config.get('PROPAGATE_EXCEPTIONS')
        gui.app.config['PROPAGATE_EXCEPTIONS'] = False
        try:
            with patch.object(gui.MESSAGER, 'get_payload', side_effect=ZeroDivisionError('unexpected test crash')):
                r_err = client.get('/api/automation')
            self.assertEqual(r_err.status_code, 500)
            body = r_err.get_json()
            self.assertIsInstance(body, dict)
            self.assertFalse(body.get('ok'))
            self.assertIn('服务器内部错误', body.get('error', ''))
        finally:
            gui.app.config['PROPAGATE_EXCEPTIONS'] = prev_prop

    def test_web_engine_login_strictness_and_recheck_grouping(self):
        from core import migration

        # Bare dcId no longer triggers authenticated state in web_engine, while migration helper checks real auth keys
        self.assertNotIn('|| Boolean(ls.dcId)', web_engine._HAS_TELEGRAM_AUTH_JS)
        self.assertFalse(migration.has_telegram_auth_storage({'dcId': '2'}))
        self.assertTrue(migration.has_telegram_auth_storage({'dc1_auth_key': 'auth-key-fixture'}))

        # recheck=True groups only today's unconfirmed & eligible chats
        cfg_recheck = {
            'accounts': [{
                'name': 'TesterR',
                'groups': [
                    {'chat': '-101', 'title': 'SuccessGrp', 'method': 'text', 'message': 'hi'},
                    {'chat': '-102', 'title': 'UnconfGrp', 'method': 'text', 'message': 'hi'},
                    {'chat': '-103', 'title': 'IneligibleGrp', 'method': 'text', 'message': 'hi'},
                ],
            }]
        }
        st_recheck = {
            'TesterR': {'-101': '2026-12-15'},
            '_last': {
                'TesterR': {
                    '-101': {'date': '2026-12-15', 'confirm': 'success', 'sent': True},
                    '-102': {
                        'date': '2026-12-15', 'confirm': 'unconfirmed', 'sent': True,
                        'actions': [{'confirm': 'unconfirmed', 'sent': True, 'boundary': {'peer': '-102', 'cutoff': 1000}}],
                    },
                    '-103': {'date': '2026-12-15', 'confirm': 'unconfirmed', 'sent': False, 'actions': []},
                }
            },
        }
        selected = [
            str(g['chat']) for g in cfg_recheck['accounts'][0]['groups']
            if runner._group_selected_for_web_round(g, 'TesterR', st_recheck, '2026-12-15', set(), None, True)
        ]
        self.assertEqual(selected, ['-102'])


class AuditV1123FixesUnitTests(unittest.TestCase):
    def test_adjust_paused_future_window_uses_window_start_capacity(self):
        import tempfile
        from datetime import datetime, timezone
        from core import messager

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = messager.MessagerService(lambda: {}, lambda: False, base_dir=root)
            now_dt = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
            win_start = datetime(2026, 12, 24, 14, 0, 0, tzinfo=timezone.utc)
            win_end = datetime(2026, 12, 24, 14, 1, 0, tzinfo=timezone.utc)  # 仅 60s 窗口，但距今 4h
            task_obj = {
                'id': 't-future',
                'account': 'Acc1',
                'chat': '-1001',
                'title': '测试群',
                'messages': ['你好'],
                'total_count': 2,
                'batch_size': 2,
                'interval_min_seconds': 30,
                'interval_max_seconds': 30,
                'rest_min_seconds': 60,
                'rest_max_seconds': 60,
                'max_per_minute': 0,
            }
            segs = [
                {'kind': 'window', 'count': 1, 'min_count': 0, 'window_start': now_dt, 'window_end': datetime(2026, 12, 24, 10, 0, 15, tzinfo=timezone.utc)},
                {'kind': 'window', 'count': 1, 'min_count': 0, 'window_start': win_start, 'window_end': win_end},
            ]
            svc._state = {
                'status': 'paused',
                'runs': {
                    'Acc1': {
                        'run_id': 'r1',
                        'account': 'Acc1',
                        'status': 'paused',
                        'sent_count': 0,
                        'total_count': 2,
                        'task': task_obj,
                        'cleanup_mode': False,
                        'sending_now': False,
                        'sending_finished': False,
                        'logs': [],
                    }
                },
                'pending_deletes': [],
            }
            ctx = svc._ctx_for('Acc1')
            ctx.update(
                task_ref=task_obj,
                segments=segs,
                cur_seg_idx=0,
                cur_seg_sent=0,
                window_end_ts=segs[0]['window_end'].timestamp(),
                segment_start_sent=0,
                segment_end_sent=1,
                has_more_segments=True,
                sending_now=False,
                sending_finished=False,
                cleanup_mode=False,
            )
            cfg = {'accounts': [{'name': 'Acc1', 'groups': []}], 'schedule': {'timezone': 'UTC'}}
            with patch.object(messager, 'local_now', return_value=now_dt), \
                 patch.object(svc, '_assert_account_authorized_prelaunch'), \
                 patch.object(svc, '_save_state'):
                # 目标未来窗口仅 60s（间隔 30s），最多发 3 条，调到 10 条必须被拒绝而不是把 4h 等待算进容量
                with self.assertRaises(ValueError) as cm:
                    svc.adjust_paused({'remaining_count': 10}, cfg=cfg, account='Acc1')
                self.assertIn('目标时间段剩余时间按当前间隔最多可发', str(cm.exception))

    def test_frontend_v1123_contracts(self):
        app_js = (ROOT / 'static' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('busyAllowedActions', app_js)
        self.assertIn('isUpdateBusy||serverBusy||wasDisabled', app_js)
        self.assertNotIn("actKey==='restart-update'", app_js)
        self.assertIn('logsBodyHtml', app_js)
        self.assertIn('cancelEditorTopicScan', app_js)
        lg_js = (ROOT / 'static' / 'liquid-glass.js').read_text(encoding='utf-8')
        self.assertIn('export function initLiquidGlass', lg_js)
        self.assertIn('export function syncLiquidGlassLenses', lg_js)
        self.assertNotIn('ResizeObserver', lg_js)
        self.assertNotIn('requestAnimationFrame', lg_js)
        for css_name in ('design-tokens.css', 'app.css', 'mobile.css'):
            css_text = (ROOT / 'static' / css_name).read_text(encoding='utf-8')
            self.assertNotIn('@keyframes', css_text, css_name)
            self.assertNotIn('backdrop-filter:', css_text, css_name)
            self.assertNotRegex(css_text, r'(?:^|[\s;{])(?:transition|animation)\s*:', css_name)


class AuditV1124FixesUnitTests(unittest.TestCase):
    def test_messager_default_base_dir_save_state_and_start_rollback(self):
        from core import messager
        real_ms = ROOT / 'data' / 'messager-state.json'
        before_ms = (real_ms.stat().st_size, real_ms.stat().st_mtime_ns) if real_ms.exists() else None
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(messager, 'BASE_DIR', root), \
                 patch.object(messager, 'STATE_PATH', root / 'data' / 'messager-state.json'), \
                 patch.object(messager, 'TASKS_PATH', root / 'data' / 'messager.json'):
                svc = messager.MessagerService(lambda: {}, lambda: False)
                svc._state = {'status': 'idle', 'runs': {}, 'pending_deletes': []}
                svc._save_state()
                self.assertTrue((root / 'data' / 'locks' / 'messager-state.lock').exists())
                self.assertTrue((root / 'data' / 'messager-state.json').exists())

                cfg = {'accounts': [{'name': 'AccR', 'groups': []}]}
                fake_loop = unittest.mock.MagicMock()
                fake_loop.is_running.return_value = True
                fake_task = {
                    'id': 't1', 'account': 'AccR', 'chat': '-1001', 'title': 'G',
                    'messages': ['hello'], 'total_count': 1, 'batch_size': 1,
                    'interval_min_seconds': 15, 'interval_max_seconds': 20,
                    'rest_min_seconds': 60, 'rest_max_seconds': 90,
                }
                with patch.object(svc, '_assert_account_authorized_prelaunch'), \
                     patch.object(svc, '_save_state', side_effect=OSError('disk full')):
                    with self.assertRaises(OSError):
                        svc.start(fake_task, cfg, fake_loop, visible_ok=False)
                self.assertEqual(svc._state.get('runs'), {})
                self.assertNotIn('AccR', svc._run_locks)
                self.assertFalse(svc.active)
        after_ms = (real_ms.stat().st_size, real_ms.stat().st_mtime_ns) if real_ms.exists() else None
        self.assertEqual(before_ms, after_ms)

    def test_messager_cross_process_tombstones_and_ledger_merge(self):
        from core import messager
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_path = messager._state_file(root)
            state_path.parent.mkdir(parents=True, exist_ok=True)
            disk_state = {
                'status': 'idle',
                'runs': {
                    'AccOld': {'run_id': 'rid-gone', 'account': 'AccOld', 'status': 'stopped', 'sent_count': 1, 'total_count': 5},
                },
                'pending_deletes': [
                    {'id': 'pd-gone', 'mid': '111', 'text': '已删消息', 'account': 'AccOld', 'chat': '-1001', 'due_ts': 100},
                    {'id': 'pd-keep', 'mid': '222', 'text': '待删消息', 'account': 'AccOld', 'chat': '-1001', 'due_ts': 200},
                ],
                'daily_runs': {'t1::__scheme__': {'last_date': '2026-12-24', 'run_id': 'r2'}},
                'task_daily_counts': {'2026-12-24': {'t1': 3}},
                'daily_counts': {'2026-12-24': {'AccOld|-1001': 3}},
                'last_sent_by_account': {'AccOld': 100.0},
                'last_sent_by_target': {'AccOld|-1001': 100.0},
            }
            state_path.write_text(json.dumps(disk_state, ensure_ascii=False), encoding='utf-8')
            svc = messager.MessagerService(lambda: {}, lambda: False, base_dir=root)
            svc._state = {
                'status': 'idle',
                'runs': {},
                'pending_deletes': [],
                'daily_runs': {'t1::__scheme__': {'last_date': '2026-12-23', 'run_id': 'r1'}},
                'task_daily_counts': {'2026-12-24': {'t1': 1}},
                'daily_counts': {'2026-12-24': {'AccOld|-1001': 1}},
                'last_sent_by_account': {'AccOld': 50.0},
                'last_sent_by_target': {'AccOld|-1001': 50.0},
            }
            svc._state_mtime_ns = 1
            with svc._lock:
                svc._mark_dismissed_run_id_locked('rid-gone')
                svc._mark_deleted_pd_sig_locked({'id': 'pd-gone', 'mid': '111'})
            svc._save_state()
            merged = json.loads(state_path.read_text(encoding='utf-8'))
            self.assertNotIn('AccOld', merged.get('runs', {}))
            pd_ids = [it.get('id') for it in merged.get('pending_deletes', [])]
            self.assertNotIn('pd-gone', pd_ids)
            self.assertIn('pd-keep', pd_ids)
            self.assertEqual(merged['daily_runs']['t1::__scheme__']['last_date'], '2026-12-24')
            self.assertEqual(merged['task_daily_counts']['2026-12-24']['t1'], 3)
            self.assertEqual(merged['daily_counts']['2026-12-24']['AccOld|-1001'], 3)
            self.assertEqual(merged['last_sent_by_account']['AccOld'], 100.0)
            self.assertEqual(merged['last_sent_by_target']['AccOld|-1001'], 100.0)

    def test_messager_send_batch_rechecks_stop_and_pause_before_first_send(self):
        from core import messager
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sent_texts = []

            class DummyEngine:
                def __init__(self, acc, cfg):
                    self.last_sent_mids = set()
                    self.last_draft_warning = None

                async def start(self, headless=True):
                    pass

                async def close(self):
                    pass

                async def open_chat(self, *args, **kwargs):
                    pass

                async def send_text(self, text):
                    sent_texts.append(text)
                    return {'ok': True, 'mid': '1'}

                from contextlib import asynccontextmanager

                @asynccontextmanager
                async def preserve_draft(self):
                    yield

            cfg = {'accounts': [{'name': 'A', 'groups': []}]}
            task = {
                'id': 't-pre', 'account': 'A', 'chat': '-1001', 'title': 'G',
                'messages': ['msg1', 'msg2'], 'total_count': 2, 'batch_size': 2,
                'interval_min_seconds': 5, 'interval_max_seconds': 5,
                'rest_min_seconds': 60, 'rest_max_seconds': 60,
            }
            deck = messager.MessageDeck(task['messages'], order='sequential')
            for flag in ('pause_requested', 'stop_requested'):
                sent_texts.clear()
                svc = messager.MessagerService(
                    lambda: cfg, lambda: False, base_dir=root / flag,
                    engine_factory=DummyEngine, sleep_fn=lambda _: asyncio.sleep(0),
                    post_send_settle=0.0, pre_send_settle=(0.0, 0.0),
                )
                svc._state = {'status': 'running', 'runs': {'A': {'status': 'running', 'sent_count': 0, 'total_count': 2}}, 'pending_deletes': []}
                svc._ctx_for('A')[flag] = True
                if flag == 'stop_requested':
                    with self.assertRaises(asyncio.CancelledError):
                        asyncio.run(svc._send_batch(task, deck, 0, None))
                else:
                    res = asyncio.run(svc._send_batch(task, deck, 0, None))
                    self.assertTrue(res.get('paused_early'))
                self.assertEqual(sent_texts, [])

    def test_messager_sleep_cancellable_uses_absolute_wall_ts(self):
        from core import messager
        with tempfile.TemporaryDirectory() as tmp:
            slept = []
            async def fake_sleep(dt):
                slept.append(dt)
                # 模拟挂起 5 秒后唤醒
                fake_clock['t'] += 5.0

            fake_clock = {'t': 1000.0}
            svc = messager.MessagerService(lambda: {}, lambda: False, base_dir=Path(tmp), sleep_fn=fake_sleep)
            svc._state = {'status': 'waiting', 'runs': {'A': {'status': 'waiting', 'sent_count': 0, 'total_count': 1}}, 'pending_deletes': []}
            svc._primary_account = 'A'
            svc._ctx_for('A')['pause_requested'] = True
            async def trigger_resume():
                await asyncio.sleep(0.01)
                fake_clock['t'] = 1002.0
                svc._ctx_for('A')['pause_requested'] = False
            async def _run():
                resumer = asyncio.create_task(trigger_resume())
                await svc._sleep_cancellable(20, absolute_wall_ts=1004.0, use_hard_stop=False, account='A')
                await resumer
            with patch.object(svc, '_rate_clock_ts', side_effect=lambda *a, **k: fake_clock['t']):
                asyncio.run(_run())
            self.assertEqual(len(slept), 1)
            self.assertAlmostEqual(slept[0], 2.0, delta=0.5)

    def test_restore_draft_handles_emoji_img_alt_without_duplication(self):
        from playwright.async_api import async_playwright
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                with patch.object(web_engine, 'PROFILES_DIR', Path(tmp)):
                    eng = web_engine.WebEngine({'name': 'Fixture'}, {})
                eng._expected_peer = '-101'
                eng._expected_topic_id = ''
                eng.assert_destination = AsyncMock()
                eng.opened_chat_info = AsyncMock(return_value={'composer_peer': '-101', 'topic_id': ''})
                async with async_playwright() as p:
                    browser = await p.chromium.launch(
                        **({} if Path(p.chromium.executable_path).is_file() else ({'channel': 'msedge'} if sys.platform == 'win32' else {})),
                        headless=True,
                    )
                    page = await browser.new_page()
                    await page.set_content('''
                        <div contenteditable="true" class="input-message-input"></div>
                        <script>
                        const el = document.querySelector('[contenteditable]');
                        el.addEventListener('paste', ev => {
                            ev.preventDefault();
                            el.innerHTML = ev.clipboardData.getData('text/html');
                        });
                        </script>
                    ''')
                    eng.page = page
                    orig_html = '你好<img alt="🙂" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==">世界'
                    backup = Path(tmp) / 'draft.json'
                    backup.write_text('{}', encoding='utf-8')
                    rec = {'peer': '-101', 'topic_id': '', 'text': '你好🙂世界', 'html': orig_html, 'has_atoms': True}
                    await eng._restore_draft(rec, backup)
                    self.assertIsNone(eng.last_draft_warning)
                    self.assertFalse(backup.exists())
                    self.assertEqual(await page.locator('[contenteditable] img[alt]').count(), 1)
                    await browser.close()
        asyncio.run(_run())

    def test_gui_remote_access_does_not_block_on_round_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text('accounts: []\n', encoding='utf-8')
            locks_dir = root / 'data' / 'locks'
            round_lock = locks.FileLock(locks_dir / 'round.lock').acquire()
            try:
                client = gui.app.test_client()
                with patch.object(gui, 'BASE_DIR', root), \
                     patch.object(gui, 'CONFIG_PATH', cfg_path), \
                     patch.object(config, 'CONFIG_PATH', cfg_path), \
                     patch.object(gui, 'read_cfg', return_value={'accounts': []}), \
                     patch.object(gui, 'save_config'), \
                     patch.object(gui, 'revision', return_value='rev1'):
                    resp = client.post('/api/remote-access', json={'public_url': 'https://example.invalid/m', 'generate_token': False, 'restart': False})
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.get_json()['ok'])
            finally:
                round_lock.release()

    def test_gui_config_save_rename_delete_conflicts_and_cleanup(self):
        real_cfg = ROOT / 'config.yaml'
        before_cfg = (real_cfg.stat().st_size, real_cfg.stat().st_mtime_ns) if real_cfg.exists() else None
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prof_dir = root / 'data' / 'web_profiles'
            prof_dir.mkdir(parents=True)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text('accounts:\n  - name: OldA\n    groups: []\n  - name: OldB\n    groups: []\n', encoding='utf-8')
            (prof_dir / 'OldA.uid.json').write_text('{"uid":"1000001"}', encoding='utf-8')
            (prof_dir / 'OldB.uid.json').write_text('{"uid":"1000002"}', encoding='utf-8')
            client = gui.app.test_client()
            with patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', cfg_path), \
                 patch.object(config, 'CONFIG_PATH', cfg_path), \
                 patch.object(web_engine, 'PROFILES_DIR', prof_dir), \
                 patch.object(gui, 'load_state', return_value={}), \
                 patch.object(gui, 'save_state'):
                # 同批删 OldA + 改名 OldB -> OldA 必须拦截
                bad_rev = gui.revision(gui.read_cfg())
                r_conflict = client.post('/api/config', json={
                    'cfg': {'accounts': [{'name': 'OldA', 'groups': []}]},
                    'revision': bad_rev,
                    'renames': {'OldB': 'OldA'},
                })
                self.assertGreaterEqual(r_conflict.status_code, 400)
                self.assertIn('冲突', r_conflict.get_json().get('error', ''))

                # 正常删除 OldA + 改名 OldB -> NewB：删除暂存 uid 文件并刷新 UID 缓存
                cur_rev = gui.revision(gui.read_cfg())
                with patch.object(gui.MESSAGER, 'apply_account_changes'), \
                     patch.object(gui.MESSAGER.auth_service, 'invalidate_uid_cache') as mock_clear_uid:
                    r_ok = client.post('/api/config', json={
                        'cfg': {'accounts': [{'name': 'NewB', 'groups': []}]},
                        'revision': cur_rev,
                        'renames': {'OldB': 'NewB'},
                    })
                self.assertEqual(r_ok.status_code, 200)
                self.assertFalse((prof_dir / 'OldA.uid.json').exists())
                self.assertEqual(list(prof_dir.glob('rm-*.uid.json')), [])
                called_accs = {c.args[0] for c in mock_clear_uid.call_args_list if c.args}
                self.assertTrue({'OldA', 'OldB', 'NewB'}.issubset(called_accs), called_accs)
        after_cfg = (real_cfg.stat().st_size, real_cfg.stat().st_mtime_ns) if real_cfg.exists() else None
        self.assertEqual(before_cfg, after_cfg)

    def test_gui_status_cfg_error_clears_after_valid_config_save(self):
        client = gui.app.test_client()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(gui, 'BASE_DIR', Path(tmp)), \
                 patch.dict(gui.BOT, {'cfg_error': '旧配置错误', 'busy': False, 'scanning': False}):
                with patch.object(gui, 'read_cfg', side_effect=ValueError('bad yaml')):
                    r_bad = client.get('/api/status')
                self.assertEqual(r_bad.status_code, 200)
                self.assertTrue(r_bad.get_json().get('cfg_error'))

                with patch.object(gui, 'read_cfg', return_value={'accounts': []}), \
                     patch.object(gui, 'validate_config', return_value=None), \
                     patch.object(gui, '_fast_load_state', return_value={}):
                    r_good = client.get('/api/status')
                self.assertEqual(r_good.status_code, 200)
                self.assertIsNone(r_good.get_json().get('cfg_error'))
                self.assertIsNone(gui.BOT['cfg_error'])

    def test_gui_schedule_graceful_restart_resets_updater_progress_when_busy(self):
        from core import updater
        updater._set_progress('restarting', '准备重启', in_progress=True, percent=100)
        with patch.dict(gui._RESTART_STATE, {'pending': False, 'closing': False}), \
             patch.dict(gui.BOT, {'busy': True, 'scanning': False}), \
             patch.object(gui, '_refresh_login'):
            started = gui._schedule_graceful_restart(lambda *a, **k: None, {}, 0.01, '9.9.9', from_update=True, progress_msg='准备重启')
            self.assertTrue(started)
            time.sleep(0.15)
        prog = updater.get_update_progress()
        self.assertFalse(prog.get('in_progress'))
        self.assertEqual(prog.get('phase'), 'restart_deferred')

    def test_notifications_round_message_filters_chats_by_account_incl_disabled(self):
        cfg = {
            'accounts': [{
                'name': 'Acc1',
                'enabled': True,
                'groups': [
                    {'chat': '-101', 'title': '选中停用群', 'enabled': False},
                    {'chat': '-102', 'title': '未选群', 'enabled': True},
                ],
            }],
            'schedule': {'timezone': 'UTC'},
        }
        st = {'_last': {'Acc1': {'-101': {'date': '2026-12-24', 'confirm': 'success', 'sent': True}}}}
        _title, body, _issues = notifications.round_message(cfg, st, chats_by_account={'Acc1': ['-101']}, today='2026-12-24')
        self.assertIn('选中停用群', body)
        self.assertNotIn('未选群', body)

    def test_runner_second_pass_flushes_csv_on_cancel(self):
        import csv
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {'reply_second_pass': True, 'accounts': [{'name': 'AccC', 'groups': [{'chat': '-101', 'title': 'G1', 'message': '签到'}]}]}
            account = cfg['accounts'][0]
            state_obj = {'_last': {}}

            class CancelSecondPassEngine:
                def __init__(self, *a, **k):
                    self.last_draft_warning = None
                async def preflight_network(self):
                    pass
                async def launch(self):
                    pass
                async def ensure_login(self):
                    pass
                async def close(self):
                    pass
                async def open_chat(self, *a, **k):
                    pass

            send_actions = [{'ok': True, 'sent': True, 'confirm': 'unconfirmed', 'sent_mids': ['1'], 'boundary': {'peer': '-101', 'cutoff': 1}}]
            with patch.object(runner, 'BASE_DIR', root), \
                 patch.object(runner, 'record_last'), \
                 patch.object(runner, 'record_title'), \
                 patch.object(runner, 'recheck_eligible', return_value=True), \
                 patch.object(web_engine, 'WebEngine', CancelSecondPassEngine), \
                 patch.object(runner, '_send_group_actions', AsyncMock(return_value=(None, send_actions, False, None))), \
                 patch.object(runner, 'append_history') as mock_hist, \
                 patch.object(runner, '_recheck', AsyncMock(side_effect=asyncio.CancelledError())):
                with self.assertRaises(asyncio.CancelledError):
                    asyncio.run(runner._web_account_worker(account, cfg, state_obj, '2026-12-24', 0, 0, 0, None, recheck=False))
                self.assertTrue(mock_hist.called)

    def test_updater_start_async_cancel_sets_cancelled_and_scheduler_ignores_failed_snap(self):
        from core import updater
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'app'
            app_dir.mkdir()
            updater._CANCEL_EVENT.clear()
            with patch.object(updater, 'apply_update', side_effect=updater.UpdateCancelledError('用户取消')):
                res = updater.start_async_update({}, base_dir=root, app_dir=app_dir)
                self.assertTrue(res.get('started'))
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and updater.get_update_progress().get('in_progress'):
                    time.sleep(0.02)
            prog = updater.get_update_progress()
            self.assertEqual(prog.get('phase'), 'cancelled')
            self.assertNotEqual(prog.get('phase'), 'failed')

            # AutoUpdateScheduler.tick() 必须忽略 ok=False 快照
            called = {'apply': 0}
            sched = updater.AutoUpdateScheduler(
                lambda: {'auto_update': {'enabled': True, 'apply_automatically': True, 'check_interval_hours': 1}},
                lambda: False,
                base_dir=root,
                app_dir=app_dir,
                check_fn=lambda *a, **k: {'ok': False, 'update_available': True, 'latest_version': '9.9.9', 'asset_url': 'https://x', 'sha256_url': 'https://x.sha'},
                apply_fn=lambda *a, **k: called.__setitem__('apply', called['apply'] + 1),
            )
            asyncio.run(sched.tick(force_check=True, allow_apply=True))
            self.assertEqual(called['apply'], 0)

    def test_migration_empty_local_storage_does_not_overwrite_existing_profile(self):
        from core import migration
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / 'data' / 'web_profiles' / 'AccM'
            pdir.mkdir(parents=True)
            (pdir / 'keep.txt').write_text('intact', encoding='utf-8')
            bundle = root / 'bundle.zip'
            import zipfile
            import hashlib
            cfg_bytes = b'accounts:\n  - name: AccM\n    groups: []\n'
            sess_bytes = json.dumps({'account': 'AccM', 'safe_name': 'AccM', 'local_storage': {}}).encode('utf-8')
            manifest = {
                'format': migration.BUNDLE_FORMAT,
                'version': 1,
                'created_at': '2026-12-24T00:00:00Z',
                'files': {
                    'config.yaml': hashlib.sha256(cfg_bytes).hexdigest(),
                    'sessions/AccM.session.json': hashlib.sha256(sess_bytes).hexdigest(),
                },
            }
            with zipfile.ZipFile(bundle, 'w') as zf:
                zf.writestr('BUNDLE-MANIFEST.json', json.dumps(manifest))
                zf.writestr('config.yaml', cfg_bytes)
                zf.writestr('sessions/AccM.session.json', sess_bytes)
            migration.import_cloud_bundle(bundle, base_dir=root, cloud_adapt=False)
            self.assertEqual((pdir / 'keep.txt').read_text(encoding='utf-8'), 'intact')
            self.assertFalse((root / 'data' / 'web_profiles' / 'AccM.session.json').exists())

    def test_app_collect_cli_locks_includes_real_account_locks(self):
        import app
        with tempfile.TemporaryDirectory() as tmp:
            locks_dir = Path(tmp)
            (locks_dir / 'MyAcc.lock').write_text('', encoding='utf-8')
            (locks_dir / 'messager-run-myacc.lock').write_text('', encoding='utf-8')
            (locks_dir / 'config.lock').write_text('', encoding='utf-8')
            fixed, run_locks, acc_locks = app._collect_cli_locks(locks_dir, '--export-data', update_mode=False)
            names = [n for n, _ in [*fixed, *run_locks, *acc_locks]]
            self.assertIn('MyAcc.lock', names)
            self.assertIn('messager-run-myacc.lock', names)
            self.assertNotIn('config.lock', names)

    def test_config_rejects_bracketed_non_ipv6_host(self):
        for bad_host in ('[localhost]', '[example.com]', '[127.0.0.1]'):
            with self.subTest(bad_host=bad_host):
                err = config.validate_config({'accounts': [], 'gui_host': bad_host})
                self.assertIsNotNone(err)
        self.assertIsNone(config.validate_config({'accounts': [], 'gui_host': '[::1]'}))

    def test_checkin_merge_unresolved_retry_map_skips_disabled_items(self):
        cfg = {
            'accounts': [
                {'name': 'EnabledAcc', 'enabled': True, 'groups': [
                    {'chat': '-101', 'enabled': True},
                    {'chat': '-102', 'enabled': False},
                ]},
                {'name': 'DisabledAcc', 'enabled': False, 'groups': [
                    {'chat': '-201', 'enabled': True},
                ]},
            ],
        }
        prev = {'EnabledAcc': ['-101', '-102'], 'DisabledAcc': ['-201']}
        merged = checkin._merge_unresolved_retry_map(cfg, {'_last': {}}, '2026-12-24', prev, {})
        self.assertEqual(merged, {'EnabledAcc': ['-101']})


class AuditV1130FixesAndPerfTests(unittest.TestCase):
    def test_api_messager_resume_and_adjust_accept_run_id_without_account(self):
        cfg = {'accounts': [{'name': 'AccA', 'groups': []}]}
        fake_summary = {'runs': [{'run_id': 'run-123', 'account': 'AccA'}], 'run_id': 'run-123', 'account': 'AccA'}
        with patch.object(gui, 'read_cfg', return_value=cfg), \
             patch.object(gui, '_assert_not_restarting'), \
             patch.object(gui, '_assert_not_updating'), \
             patch.object(gui, '_refresh_login'), \
             patch.dict(gui.BOT, {'busy': True, 'scanning': True, 'job': {'mode': 'scan', 'scan_account': 'AccA'}}), \
             patch.object(gui.MESSAGER, 'summary', return_value=fake_summary):
            c = gui.app.test_client()
            # 命中扫描同账号应返回 409 冲突提示而非 500 TypeError
            r_res = c.post('/api/messager/resume', json={'run_id': 'run-123'})
            self.assertEqual(r_res.status_code, 409)
            self.assertIn('AccA', r_res.get_json()['error'])
            r_adj = c.post('/api/messager/adjust', json={'run_id': 'run-123', 'resume': True})
            self.assertEqual(r_adj.status_code, 409)
            self.assertIn('AccA', r_adj.get_json()['error'])

        # 扫描的是无关账号时应放行调用 resume / adjust_paused
        with patch.object(gui, 'read_cfg', return_value=cfg), \
             patch.object(gui, '_assert_not_restarting'), \
             patch.object(gui, '_assert_not_updating'), \
             patch.object(gui, '_refresh_login'), \
             patch.dict(gui.BOT, {'busy': True, 'scanning': True, 'job': {'mode': 'scan', 'scan_account': 'AccOther'}}), \
             patch.object(gui.MESSAGER, 'summary', return_value=fake_summary), \
             patch.object(gui.MESSAGER, 'resume', return_value={'ok': True, 'resumed': True}) as m_res, \
             patch.object(gui.MESSAGER, 'adjust_paused', return_value={'ok': True, 'adjusted': True}) as m_adj:
            c = gui.app.test_client()
            r1 = c.post('/api/messager/resume', json={'run_id': 'run-123'})
            self.assertEqual(r1.status_code, 200)
            self.assertTrue(m_res.called)
            r2 = c.post('/api/messager/adjust', json={'run_id': 'run-123', 'resume': True})
            self.assertEqual(r2.status_code, 200)
            self.assertTrue(m_adj.called)

    def test_watch_and_history_disarm_mutation_observer(self):
        calls = []

        class FakePage:
            def is_closed(self):
                return False

            async def evaluate(self, script, arg=None):
                calls.append(str(script))
                if 'delete window.__checkinCapture' in str(script):
                    return None
                return {'items': [], 'aliases': []}

        eng = web_engine.WebEngine({'name': 'FixAcc', 'groups': []}, {})
        eng.page = FakePage()
        eng._expected_peer = '-1001'
        eng._mids_chat = '-1001'
        eng.assert_destination = AsyncMock()
        eng._disarm_popup_capture = AsyncMock()
        # 同群监听与补查返回时不误删 __checkinCapture，避免漏捕闪现消息
        asyncio.run(eng.watch_new_incoming({'peer': '-1001', 'seen': [], 'cutoff': time.time()}, seconds=0.01))
        self.assertFalse(any('delete window.__checkinCapture' in s for s in calls))
        asyncio.run(eng.collect_feedback_history({'peer': '-1001', 'cutoff': time.time()}, seconds=0.01))
        self.assertFalse(any('delete window.__checkinCapture' in s for s in calls))

        # 切换群聊或关闭引擎时必须断开 observer 并清理 __checkinCapture
        eng._assert_media_clear = AsyncMock()
        eng._navigate = AsyncMock()
        asyncio.run(eng.open_chat('-1002'))
        self.assertTrue(any('delete window.__checkinCapture' in s for s in calls))

        calls.clear()
        asyncio.run(eng.close())
        self.assertTrue(any('delete window.__checkinCapture' in s for s in calls))

        # SlowPage 超时下 _disarm_in_capture 快速退出不阻塞
        class SlowPage:
            async def evaluate(self, *_a, **_kw):
                await asyncio.sleep(5)

        eng_slow = web_engine.WebEngine({'name': 'SlowAcc', 'groups': []}, {})
        eng_slow.page = SlowPage()
        t0 = time.monotonic()
        asyncio.run(eng_slow._disarm_in_capture())
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_navigate_username_polls_until_result_appears(self):
        class FakeBox:
            async def fill(self, _): pass
            async def type(self, _t, delay=0): pass

        class FakeRow:
            def __init__(self, pid, uname):
                self.pid = pid
                self.uname = uname
                self.clicked = False
            async def is_visible(self): return True
            async def get_attribute(self, name):
                if name == 'data-mid': return None
                if name == 'data-username': return self.uname
                if name == 'data-peer-id': return self.pid
                return None
            async def evaluate(self, _js): return False
            async def inner_text(self): return '@' + self.uname
            async def click(self): self.clicked = True

        row = FakeRow('777888', 'demo_bot')
        polls = {'n': 0}

        class FakeLocator:
            async def count(self):
                polls['n'] += 1
                # 第 1 次为空，第 2 次出现结果
                return 0 if polls['n'] == 1 else 1
            def nth(self, _i):
                return row

        class FakePage:
            def locator(self, _sel):
                return FakeLocator()

        eng = web_engine.WebEngine({'name': 'NavAcc', 'groups': []}, {})
        eng.page = FakePage()
        eng._close_topic_panel = AsyncMock()
        eng._close_search_panel = AsyncMock()
        eng._first = AsyncMock(return_value=FakeBox())
        eng._wait_opened = AsyncMock(return_value=True)
        eng.opened_chat_info = AsyncMock(return_value={'pid': '777888', 'username': 'demo_bot'})
        eng.assert_destination = AsyncMock()
        asyncio.run(eng._navigate('@demo_bot', '', None, ''))
        self.assertTrue(row.clicked)
        self.assertGreaterEqual(polls['n'], 2)

    def test_dismiss_media_preview_skips_warning_when_page_closed(self):
        class ClosedPage:
            def is_closed(self):
                return True

        eng = web_engine.WebEngine({'name': 'PrevAcc', 'groups': []}, {})
        eng.page = ClosedPage()
        eng._media_upload_started = True
        asyncio.run(eng._dismiss_media_preview())
        self.assertFalse(eng.last_draft_warning)
        self.assertFalse(eng._media_upload_started)

    def test_qr_login_session_corrects_drift_to_web_a(self):
        class FakePage:
            url = 'https://web.telegram.org/a/'

        class FakeEngine:
            def __init__(self):
                self.page = FakePage()
                self.profile = Path(tempfile.gettempdir()) / 'tg-checkin-nonexistent-qr-audit'
                self.fixed = 0
                self.closed = False
            def marker(self): return self.profile / '.loggedin'
            async def launch(self): pass
            async def close(self): self.closed = True
            async def is_logged_in(self): return False
            async def ensure_web_k(self):
                self.fixed += 1
                self.page.url = 'https://web.telegram.org/k/'
            async def _looks_logged_in_now(self):
                return self.fixed > 0
            async def resolve_self_user_id(self, **_kw): return '123456789'

        session = web_engine.HeadlessQrLoginSession(
            {'name': 'QrAcc', 'groups': []}, {'accounts': [{'name': 'QrAcc', 'groups': []}]},
            timeout_seconds=30,
            engine_cls=lambda *_a, **_kw: FakeEngine(),
        )
        with patch.object(web_engine, '_call_is_logged_in', AsyncMock(return_value=False)):
            snap = asyncio.run(session.run())
        self.assertEqual(session.engine.fixed, 1)
        self.assertEqual(snap['status'], 'completed')

    def test_probe_account_retries_transient_lock_error(self):
        attempts = {'n': 0}

        class FakeProbeEngine:
            def __init__(self, *_a, **_kw): pass
            async def launch(self):
                attempts['n'] += 1
                if attempts['n'] == 1:
                    raise RuntimeError('已有另一个进程正在使用该账号')
            async def is_logged_in(self): return True
            async def probe_chat(self, chat, *_a): return {'chat': chat, 'name': 'G', 'ok': True}
            async def close(self): pass

        with patch('web_engine.WebEngine', FakeProbeEngine), \
             patch.object(runner.asyncio, 'sleep', AsyncMock()) as m_sleep:
            res = asyncio.run(runner._probe_account({'name': 'RetryProbe', 'groups': [{'chat': '-101'}]}, {}))
        self.assertIsNone(res['error'])
        self.assertEqual(attempts['n'], 2)
        self.assertTrue(m_sleep.called)

    def test_messager_auth_import_and_remove_use_file_lock(self):
        from core import messager_auth
        with tempfile.TemporaryDirectory() as tmp:
            svc = messager_auth.MessagerAuthService(base_dir=Path(tmp))
            with patch.object(svc, '_auth_file_lock', wraps=svc._auth_file_lock) as m_lock:
                res = svc.import_tokens('not-a-valid-token')
                self.assertEqual(res['imported_count'], 0)
                self.assertEqual(m_lock.call_count, 1)
                with self.assertRaises(ValueError):
                    svc.remove_token('missing-jti')
                self.assertEqual(m_lock.call_count, 2)

    def test_messager_module_split_caches_and_no_redundant_save_on_queue(self):
        from core import messager, messager_corpus, messager_schedule
        # 验证门面导出与子模块兼容
        self.assertIs(messager.MessageDeck, messager_schedule.MessageDeck)
        self.assertIs(messager.windows_overlap, messager_schedule.windows_overlap)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) load_tasks 缓存命中与写后失效
            tpath = root / 'data' / 'messager.json'
            messager.save_tasks_file([{'id': 't1', 'name': 'A'}], base_dir=root)
            first = messager.load_tasks(base_dir=root, copy_result=False)
            second = messager.load_tasks(base_dir=root, copy_result=False)
            self.assertIs(first, second)
            messager.save_tasks_file([{'id': 't2', 'name': 'B'}], base_dir=root)
            third = messager.load_tasks(base_dir=root, copy_result=False)
            self.assertEqual(third[0]['id'], 't2')
            # 2) save_corpus_txt_file 遵循 messager.MAX_CORPUS_FILE_BYTES monkeypatch
            with patch.object(messager, 'MAX_CORPUS_FILE_BYTES', 16), patch.object(messager, 'BASE_DIR', root):
                with self.assertRaises(ValueError):
                    messager.save_corpus_txt_file('big.txt', b'a' * 32)
            # 3) local_now monkeypatch 透过门面生效
            fixed = datetime(2026, 12, 25, 10, 0, tzinfo=ZoneInfo('Asia/Hong_Kong'))
            with patch.object(messager, 'local_now', return_value=fixed):
                est = messager.estimate_scheme_completion({'total_count': 2, 'interval_min_seconds': 5, 'interval_max_seconds': 5})
            self.assertTrue(est['start_at'].startswith('2026-12-25T10:00:00'))
            # 4) corpus 索引缓存可用
            saved = messager_corpus.save_corpus_txt_file('ok.txt', 'hello\nworld\n'.encode('utf-8'), base_dir=root)
            self.assertEqual(len(messager.list_corpus_files(base_dir=root)), 1)
            messager_corpus.delete_corpus_txt_file(saved['entry']['id'], base_dir=root)
            self.assertEqual(messager.list_corpus_files(base_dir=root), [])

    def test_scheduler_notifications_updater_caches_and_gui_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # scheduler cache
            sp = root / 'data' / 'schedule-state.json'
            with patch.object(scheduler, 'STATE_PATH', sp):
                scheduler.write_runtime({'last_date': '2026-12-24', 'job_id': 'j1', 'status': 'completed'})
                r1 = scheduler.read_runtime()
                r1['status'] = 'mutated'
                r2 = scheduler.read_runtime()
                self.assertEqual(r2['status'], 'completed')
                scheduler.write_runtime({'last_date': '2026-12-25', 'job_id': 'j2', 'status': 'completed'})
                self.assertEqual(scheduler.read_runtime()['job_id'], 'j2')
            # notifications cache
            np = root / 'data' / 'notification-status.json'
            np.parent.mkdir(parents=True, exist_ok=True)
            with patch.object(notifications, 'STATUS_PATH', np):
                np.write_text(json.dumps({'ok': True, 'message': 'm1'}), encoding='utf-8')
                n1 = notifications.last_status()
                n1['message'] = 'mutated'
                self.assertEqual(notifications.last_status()['message'], 'm1')
                notifications._invalidate_status_cache()
                np.write_text(json.dumps({'ok': False, 'message': 'm2'}), encoding='utf-8')
                self.assertEqual(notifications.last_status()['message'], 'm2')
            # updater cache
            from core import updater
            updater._save_update_status({'latest_version': '9.9.9'}, base_dir=root)
            self.assertEqual(updater.read_update_status(base_dir=root)['latest_version'], '9.9.9')
            updater._save_update_status({'latest_version': '9.9.10'}, base_dir=root)
            self.assertEqual(updater.read_update_status(base_dir=root)['latest_version'], '9.9.10')

        # /static/*.js 和 /api/messager?include_local_corpus=0 行为
        c = gui.app.test_client()
        r_js = c.get('/static/app.js')
        try:
            self.assertEqual(r_js.status_code, 200)
            self.assertEqual(r_js.headers.get('Cache-Control'), 'no-store')
        finally:
            r_js.close()
        with patch.object(gui, 'read_cfg', return_value={'accounts': []}), \
             patch.object(gui.MESSAGER, 'get_payload', return_value={'tasks': [], 'local_corpus': {'available': False, 'count': 0, 'categories': {}}}) as m_gp:
            r_msg = c.get('/api/messager?include_local_corpus=0')
            self.assertEqual(r_msg.status_code, 200)
            m_gp.assert_called_once_with({'accounts': []}, include_local_corpus=False)

    def test_v1140_backend_audit_regressions(self):
        from core import messager, messager_auth, messager_corpus, messager_schedule, proxy as proxy_mod

        # 1) WebEngine 具备 ensure_web_k 实例方法
        self.assertTrue(callable(getattr(web_engine.WebEngine, 'ensure_web_k', None)))

        # 2) Windows file://C:/.../local.pac 本地 PAC 解析
        with tempfile.TemporaryDirectory() as tmp:
            pac_file = Path(tmp) / 'local.pac'
            pac_file.write_text('function FindProxyForURL(u,h){ return "PROXY 127.0.0.1:7890; DIRECT"; }', encoding='utf-8')
            posix_p = pac_file.resolve().as_posix()
            pac_url = f'file://{posix_p}' if posix_p[1:2] == ':' else pac_file.resolve().as_uri()
            cands = proxy_mod._read_local_pac_proxies(pac_url)
            self.assertIn(('http://127.0.0.1:7890', False), cands)

        # 3) _persist_revocation_state_locked 忽略未验签伪造高 seq 旧记录并落盘新表与 etag
        with tempfile.TemporaryDirectory() as tmp:
            auth_svc = messager_auth.MessagerAuthService(base_dir=Path(tmp))
            rev_path = auth_svc._revocation_cache_file()
            rev_path.parent.mkdir(parents=True, exist_ok=True)
            rev_path.write_text(json.dumps({
                'signed_list': {'payload': {'seq': 9999}, 'sig': 'forged'},
                'etag': 'old-etag',
                'synced_at': 100,
            }), encoding='utf-8')
            new_list = {'payload': {'seq': 5}, 'sig': 'valid-fixture'}
            with auth_svc._lock:
                auth_svc._persist_revocation_state_locked(signed_list=new_list, etag='etag-5', synced_at=200)
            saved_rev = json.loads(rev_path.read_text(encoding='utf-8'))
            self.assertEqual(saved_rev['signed_list']['payload']['seq'], 5)
            self.assertEqual(saved_rev['etag'], 'etag-5')
            self.assertEqual(saved_rev['synced_at'], 200)

        # 4) load_runtime_state(recover=True) 对 paused/stopping 置 auto_resume_blocked=True 且重启不自动续发
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            st_path = messager._state_file(root)
            st_path.parent.mkdir(parents=True, exist_ok=True)
            st_path.write_text(json.dumps({
                'status': 'paused',
                'runs': {
                    'AccP': {'run_id': 'rp', 'account': 'AccP', 'status': 'paused', 'sent_count': 1, 'total_count': 5, 'task': {'id': 'tp', 'account': 'AccP', 'chat': '-101', 'messages': ['hi'], 'total_count': 5}},
                    'AccS': {'run_id': 'rs', 'account': 'AccS', 'status': 'stopping', 'sent_count': 2, 'total_count': 5, 'task': {'id': 'ts', 'account': 'AccS', 'chat': '-102', 'messages': ['hi'], 'total_count': 5}},
                },
                'pending_deletes': [],
            }, ensure_ascii=False), encoding='utf-8')
            loaded = messager.load_runtime_state(base_dir=root, recover=True)
            self.assertTrue(loaded['runs']['AccP'].get('auto_resume_blocked'))
            self.assertTrue(loaded['runs']['AccS'].get('auto_resume_blocked'))
            svc = messager.MessagerService(lambda: {}, lambda: False, base_dir=root)
            svc._state = loaded
            fake_loop = unittest.mock.MagicMock()
            fake_loop.is_running.return_value = True
            with patch.object(svc, 'continue_unfinished') as m_cont:
                resumed = svc.resume_boot_interrupted({'accounts': [{'name': 'AccP'}, {'name': 'AccS'}]}, fake_loop)
            self.assertEqual(resumed, [])
            m_cont.assert_not_called()

        # 5) _rebuild_resumable_segments 扣减已发 min_count 并跳过 w_start >= hard_stop_ts 的滚动次日窗
        now_dt = datetime(2026, 12, 26, 18, 0, tzinfo=ZoneInfo('Asia/Hong_Kong'))
        hard_stop_ts = datetime(2026, 12, 26, 23, 0, tzinfo=ZoneInfo('Asia/Hong_Kong')).timestamp()
        slot_seg = {
            'window_constrained': True,
            'segment_progress': [
                {'kind': 'window', 'window': {'start_time': '17:00', 'end_time': '20:00', 'min_count': 10}, 'count': 15, 'sent': 6, 'min_count': 10},
                {'kind': 'window', 'window': {'start_time': '09:00', 'end_time': '10:00', 'min_count': 5}, 'count': 10, 'sent': 0, 'min_count': 5},
            ],
        }
        segs = messager._rebuild_resumable_segments(slot_seg, {'windows_enabled': True}, 19, now_dt, None, has_unexpired_hard_stop=True, hard_stop_ts=hard_stop_ts)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]['count'], 9)
        self.assertEqual(segs[0]['min_count'], 4)

        # 6) save_tasks 放行冲突手动子时段；reserve_preset 取消 join_checkin 衍生子时段写 auto_disabled=True
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {'accounts': [{'name': 'AccJ', 'groups': [{'chat': '-101', 'title': 'Demo'}]}], 'schedule': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong'}}
            svc = messager.MessagerService(lambda: cfg, lambda: False, base_dir=root)
            saved_tasks = svc.save_tasks([{
                'id': 'tj1', 'name': '联签方案', 'account': 'AccJ', 'chat': '-101', 'messages': ['你好呀朋友'],
                'total_count': 10, 'batch_size': 5, 'interval_min_seconds': 5, 'interval_max_seconds': 10,
                'rest_min_seconds': 60, 'rest_max_seconds': 120, 'join_checkin': True,
                'windows_enabled': True,
                'windows': [{'id': 'w1', 'start_time': '09:00', 'end_time': '10:00', 'count': 10, 'schedule_mode': 'manual'}],
            }], cfg)
            self.assertEqual(len(saved_tasks['tasks']), 1)
            svc.reserve_preset('tj1', cfg, schedule_mode='manual', window_id='w1')
            after_tasks = messager.load_tasks(base_dir=root)
            w_after = after_tasks[0]['windows'][0]
            self.assertTrue(w_after.get('auto_disabled'))
            self.assertEqual(list(messager_schedule.iter_scheduled_windows(after_tasks[0], include_checkin_linked=True)), [])

        # 7) dismiss_runs 拒绝关闭含 pending_deletes 的槽位
        with tempfile.TemporaryDirectory() as tmp:
            svc = messager.MessagerService(lambda: {}, lambda: False, base_dir=Path(tmp))
            svc._state = {
                'status': 'stopped',
                'runs': {'AccD': {'run_id': 'rd1', 'account': 'AccD', 'status': 'stopped', 'sent_count': 1, 'total_count': 2, 'pending_deletes': [{'id': 'pd1', 'mid': '1'}]}},
                'pending_deletes': [{'id': 'pd1', 'mid': '1', 'account': 'AccD'}],
            }
            with patch.object(svc, '_sync_external_state'), patch.object(svc, '_save_state'):
                with self.assertRaises(RuntimeError):
                    svc.dismiss_runs(account='AccD')

        # 8) adjust_paused 传入未变更旧 stop_time 且已过停止点时不将 hard_stop_ts 顺延 24 小时
        with tempfile.TemporaryDirectory() as tmp:
            svc = messager.MessagerService(lambda: {}, lambda: False, base_dir=Path(tmp))
            now_dt = datetime(2026, 12, 26, 23, 30, tzinfo=ZoneInfo('Asia/Hong_Kong'))
            old_stop_ts = datetime(2026, 12, 26, 23, 0, tzinfo=ZoneInfo('Asia/Hong_Kong')).timestamp()
            task_adj = {
                'id': 'ta1', 'account': 'AccA', 'chat': '-101', 'messages': ['你好呀'],
                'total_count': 10, 'batch_size': 5, 'interval_min_seconds': 5, 'interval_max_seconds': 5,
                'rest_min_seconds': 60, 'rest_max_seconds': 60, 'stop_time': '23:00',
            }
            svc._state = {
                'status': 'paused',
                'runs': {'AccA': {'run_id': 'ra1', 'account': 'AccA', 'status': 'paused', 'sent_count': 2, 'total_count': 10, 'task': task_adj, 'hard_stop_ts': old_stop_ts, 'stop_time': '23:00', 'logs': []}},
                'pending_deletes': [],
            }
            ctx = svc._ctx_for('AccA')
            ctx.update(task_ref=task_adj, hard_stop_ts=old_stop_ts, stop_time='23:00', sending_now=False, sending_finished=False, cleanup_mode=False)
            cfg_adj = {'accounts': [{'name': 'AccA', 'groups': []}], 'schedule': {'timezone': 'Asia/Hong_Kong'}}
            with patch.object(messager, 'local_now', return_value=now_dt), \
                 patch.object(svc, '_assert_account_authorized_prelaunch'), \
                 patch.object(svc, '_save_state'):
                svc.adjust_paused({'remaining_count': 8, 'stop_time': '23:00'}, cfg=cfg_adj, account='AccA')
            self.assertEqual(ctx['hard_stop_ts'], old_stop_ts)

        # 9) /api/messager/start 非 preset_id 分支透传 ignore_windows=True 至 MESSAGER.start
        c = gui.app.test_client()
        with patch.object(gui, 'read_cfg', return_value={'accounts': [{'name': 'AccG', 'groups': []}]}), \
             patch.object(gui, '_refresh_login'), \
             patch.object(gui, 'visible_browser_available', return_value=False), \
             patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'job': {}, 'loop': unittest.mock.MagicMock()}), \
             patch.object(gui.MESSAGER, 'start', return_value={'ok': True, 'run_id': 'r-ign'}) as m_start:
            r_ign = c.post('/api/messager/start', json={
                'account': 'AccG', 'chat': '-101', 'messages': ['测试消息'],
                'total_count': 2, 'batch_size': 1, 'interval_min_seconds': 5, 'interval_max_seconds': 5,
                'rest_min_seconds': 60, 'rest_max_seconds': 60, 'ignore_windows': True,
            })
            self.assertEqual(r_ign.status_code, 202)
            self.assertTrue(m_start.called)
            self.assertIs(m_start.call_args.kwargs.get('ignore_windows'), True)

        # 10) messager_corpus.stat_corpus_txt_file 缓存计数准确
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved = messager_corpus.save_corpus_txt_file('stat.txt', '第一行\n\n第二行\n第三行\n'.encode('utf-8'), base_dir=root)
            fid = saved['entry']['id']
            st1 = messager_corpus.stat_corpus_txt_file(fid, base_dir=root)
            st2 = messager_corpus.stat_corpus_txt_file(fid, base_dir=root)
            self.assertEqual(st1, 3)
            self.assertEqual(st2, 3)
            messager_corpus.delete_corpus_txt_file(fid, base_dir=root)

    def test_v1141_backend_audit_regressions(self):
        from core import messager

        # 1) _release 结束任务时主动失效 _STATE_CACHE，避免同大小同 tick 覆写读到陈旧状态
        with gui._CACHE_LOCK:
            gui._STATE_CACHE['sig'] = (123456, 42)
            gui._STATE_CACHE['data'] = {'_stale': True}
        with patch.dict(gui.BOT, {'busy': True, 'scanning': False, 'task': None, 'job': {'id': 'j-cache', 'status': 'running'}}):
            gui._release('j-cache', status='completed')
        with gui._CACHE_LOCK:
            self.assertIsNone(gui._STATE_CACHE['sig'])
            self.assertIsNone(gui._STATE_CACHE['data'])

        # 2) api_status 候选回复判定使用群专属 success_keywords（safe_group）
        today = f'{gui.local_now():%Y-%m-%d}'
        cfg_cand = {
            'accounts': [{
                'name': 'FixtureCand',
                'groups': [{
                    'chat': '-100201',
                    'title': '专属词群',
                    'message': '签到',
                    'success_keywords': ['专属徽章已入账'],
                }],
            }]
        }
        st_cand = {
            '_last': {
                'FixtureCand': {
                    '-100201': {
                        'date': today,
                        'confirm': 'unconfirmed',
                        'sent': True,
                        'evidence': [
                            {'source': 'unrelated', 'mid': '88', 't': '签到回执：专属徽章已入账'},
                        ],
                    }
                }
            }
        }
        c = gui.app.test_client()
        with patch.object(gui, '_refresh_login'), \
             patch.object(gui, 'read_cfg', return_value=cfg_cand), \
             patch.object(gui, 'load_state', return_value=st_cand), \
             patch.object(gui, '_fast_load_state', return_value=st_cand):
            r_st = c.get('/api/status')
            self.assertEqual(r_st.status_code, 200)
            grp_row = r_st.get_json()['accounts'][0]['groups'][0]
            self.assertEqual(len(grp_row['candidate_replies']), 1)
            self.assertIn('专属徽章已入账', grp_row['candidate_replies'][0]['t'])

        # 3) /api/messager/start 的 preset_id 分支校验 show_browser 必须为布尔值
        with patch.object(gui, 'read_cfg', return_value={'accounts': [{'name': 'FixtureP', 'groups': []}]}), \
             patch.object(gui, '_refresh_login'), \
             patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'job': {}, 'loop': unittest.mock.MagicMock()}), \
             patch.object(gui.MESSAGER, 'start_preset') as m_start_preset:
            r_bad_bool = c.post('/api/messager/start', json={'preset_id': 'preset-1', 'show_browser': 'false'})
            self.assertEqual(r_bad_bool.status_code, 400)
            self.assertIn('布尔值', r_bad_bool.get_json().get('error', ''))
            m_start_preset.assert_not_called()

        # 4) _is_finished_slot_sticky 对 stopped_by_cutoff=True 的槽位返回 False，与 _slot_can_continue 一致
        base_slot = {
            'status': 'stopped',
            'sent_count': 3,
            'total_count': 10,
            'task': {'id': 't-cut', 'account': 'AccC', 'chat': '-101', 'messages': ['你好']},
        }
        self.assertTrue(messager.MessagerService._is_finished_slot_sticky(base_slot))
        cutoff_slot = {**base_slot, 'stopped_by_cutoff': True}
        self.assertFalse(messager.MessagerService._is_finished_slot_sticky(cutoff_slot))
        self.assertFalse(messager.MessagerService._slot_can_continue('stopped', cutoff_slot, 3, 10, True))

    def test_v1142_backend_audit_regressions(self):
        from core import messager, notifications

        # 1) gui.py 不应重复定义 _invalidate_state_cache
        gui_src = (ROOT / 'gui.py').read_text(encoding='utf-8')
        self.assertEqual(gui_src.count('def _invalidate_state_cache('), 1)

        # 2) notifications.round_message 检测候选反馈应使用群专属判定词规则
        today = f'{gui.local_now():%Y-%m-%d}'
        cfg_n = {
            'accounts': [{
                'name': 'FixtureNoti',
                'groups': [{
                    'chat': '-100301',
                    'title': '专属词通知群',
                    'message': '签到',
                    'success_keywords': ['今日专属积分已入账'],
                }],
            }]
        }
        st_n = {
            '_last': {
                'FixtureNoti': {
                    '-100301': {
                        'date': today,
                        'confirm': 'unconfirmed',
                        'sent': True,
                        'evidence': [
                            {'source': 'unrelated', 'mid': '99', 't': '签到回执：今日专属积分已入账'},
                        ],
                    }
                }
            }
        }
        _title, desc, issues = notifications.round_message(cfg_n, st_n, today=today)
        self.assertTrue(issues)
        self.assertIn('捕获到候选反馈，归属尚未确认', desc)

        # 3) MessagerService._save_state 在本进程尚未落盘(_state_mtime_ns is None)但磁盘已出现外部进程状态时仍会合并
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = messager.MessagerService(lambda: {'accounts': []}, lambda: False, base_dir=root)
            self.assertIsNone(svc._state_mtime_ns)
            state_file = messager._state_file(root)
            state_file.parent.mkdir(parents=True, exist_ok=True)
            ext_state = {
                'runs': {
                    'ExtAcc': {
                        'run_id': 'ext-1',
                        'account': 'ExtAcc',
                        'status': 'completed',
                        'sent_count': 2,
                        'total_count': 2,
                    }
                },
                'pending_deletes': [
                    {'id': 'pd-ext-1', 'mid': '501', 'text': '测试待删消息', 'account': 'ExtAcc', 'chat': '-1001', 'due_ts': 9999999999.0}
                ],
                'daily_counts': {},
            }
            state_file.write_text(json.dumps(ext_state, ensure_ascii=False), encoding='utf-8')
            svc._state.setdefault('runs', {})['LocalAcc'] = {
                'run_id': 'loc-1',
                'account': 'LocalAcc',
                'status': 'completed',
                'sent_count': 1,
                'total_count': 1,
            }
            svc._save_state()
            merged = json.loads(state_file.read_text(encoding='utf-8'))
            self.assertIn('ExtAcc', merged.get('runs') or {})
            self.assertIn('LocalAcc', merged.get('runs') or {})
            self.assertTrue(any(it.get('id') == 'pd-ext-1' for it in (merged.get('pending_deletes') or [])))

    def test_v1143_backend_audit_regressions(self):
        from core import messager, messager_auth, messager_corpus, messager_schedule, updater
        import gui

        # 1) estimate_scheme_completion(..., roll_ended_windows=False) 跳过已结束时段，不叠加其耗时
        tz = ZoneInfo('Asia/Hong_Kong')
        now_dt = datetime(2026, 12, 26, 15, 0, 0, tzinfo=tz)
        task_est = {
            'total_count': 10,
            'batch_size': 10,
            'interval_min_seconds': 5,
            'interval_max_seconds': 5,
            'rest_min_seconds': 60,
            'rest_max_seconds': 60,
            'windows_enabled': True,
            'windows': [{'id': 'w-ended', 'start_time': '09:00', 'end_time': '10:00', 'count': 10}],
        }
        est_no_roll = messager_schedule.estimate_scheme_completion(task_est, start_dt=now_dt, roll_ended_windows=False)
        self.assertEqual(est_no_roll['total_seconds'], 0)

        # 2) compute_upcoming_reservations 对 kind='window' 且 once 已认领子时段标记 expired=True, is_active_now=False
        task_once_win = {
            'id': 't-once-w',
            'name': '单次子时段',
            'account': 'FixtureAcc',
            'chat': '-100101',
            'total_count': 5,
            'batch_size': 5,
            'interval_min_seconds': 5,
            'interval_max_seconds': 5,
            'windows_enabled': True,
            'windows': [{
                'id': 'w1',
                'start_time': '14:00',
                'end_time': '16:00',
                'count': 5,
                'schedule_mode': 'once',
                'once_enabled': True,
                'once_anchor_date': '2026-12-26',
            }],
        }
        up_list = messager_schedule.compute_upcoming_reservations(
            [task_once_win],
            runtime_state={'daily_runs': {'t-once-w::w1': {'last_date': '2026-12-26', 'status': 'started'}}},
            now_dt=now_dt,
        )
        self.assertEqual(len(up_list), 1)
        self.assertTrue(up_list[0]['expired'])
        self.assertFalse(up_list[0]['active_now'])

        # 3) messager_auth 时钟回拨直接返回 max_seen（不回退宽限秒）+ ambiguous 不穿透 LevelDB + logged_in 核验
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth_mgr = messager_auth.MessagerAuthService(base_dir=root, wall_ts=lambda: 1_999_999_000, sync_enabled=False)
            with patch.object(auth_mgr, '_load_revocation_locked', return_value={'max_seen_utc': 2_000_000_000}):
                eff_now, rolled_back = auth_mgr._effective_now_locked()
            self.assertEqual((eff_now, rolled_back), (2_000_000_000, True))

            profiles_root = root / 'data' / 'web_profiles'
            profiles_root.mkdir(parents=True, exist_ok=True)
            (profiles_root / 'AmbAcc.session.json').write_text(json.dumps({
                'local_storage': {'dc2_auth_key': '"abcd1234"', 'account1': '{"userId":111111}', 'account2': '{"userId":222222}'}
            }), encoding='utf-8')
            with patch.object(messager_auth, 'extract_local_storage_from_leveldb', side_effect=AssertionError('should not scan leveldb')):
                uid, src, has_auth = auth_mgr._detect_account_uid_and_auth_offline('AmbAcc', profiles_dir=profiles_root)
            self.assertEqual((uid, src, has_auth), ('', 'ambiguous', True))

            (profiles_root / 'GhostAcc.uid.json').write_text(json.dumps({'uid': '123456', 'source': 'cache', 'updated_at': 100}), encoding='utf-8')
            summary = auth_mgr.get_status_summary({'accounts': [{'name': 'GhostAcc', 'groups': []}]})
            self.assertFalse(summary['accounts']['GhostAcc']['logged_in'])
            self.assertEqual(summary['logged_in_account_count'], 0)

        # 4) messager_corpus.load_local_corpus 返回深拷贝防外部污染缓存
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lc_file = root / 'data' / 'local-corpus.json'
            lc_file.parent.mkdir(parents=True, exist_ok=True)
            lc_file.write_text(json.dumps({'categories': {'demo': ['今天天气真好呀']}}, ensure_ascii=False), encoding='utf-8')
            first = messager_corpus.load_local_corpus(base_dir=root)
            first['categories']['demo'].append('污染数据')
            second = messager_corpus.load_local_corpus(base_dir=root)
            self.assertEqual(second['categories']['demo'], [['今天天气真好呀']])

        # 5) updater.check_for_updates 切换 mode/target 时忽略旧 304 缓存，不返回错误目标附件
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            st_file = root / 'data' / 'update-status.json'
            st_file.parent.mkdir(parents=True, exist_ok=True)
            st_file.write_text(json.dumps({
                'etag': '"etag-old"',
                'mode': 'portable',
                'target': 'linux-x64',
                'latest_version': '9.9.9',
                'asset_name': 'telegram-checkin-v9.9.9-linux-x64.tar.gz',
                'asset_url': 'https://example.invalid/linux.tar.gz',
                'sha256_url': 'https://example.invalid/linux.tar.gz.sha256',
            }), encoding='utf-8')
            seen_etags = []

            def fake_default_fetch(url, cfg_arg, etag=None):
                seen_etags.append(etag)
                return {
                    '_etag': '"etag-new"',
                    'tag_name': 'v9.9.9',
                    'assets': [
                        {'name': 'telegram-checkin-v9.9.9-windows-x64.zip', 'browser_download_url': 'https://example.invalid/win.zip'},
                        {'name': 'telegram-checkin-v9.9.9-windows-x64.zip.sha256', 'browser_download_url': 'https://example.invalid/win.zip.sha256'},
                    ],
                }

            (root / 'VERSION').write_text('1.0.0\n', encoding='utf-8')
            with patch.object(updater, '_default_fetch_json', side_effect=fake_default_fetch):
                res_upd = updater.check_for_updates(
                    base_dir=root,
                    app_dir=root,
                    frozen_mode=True,
                    target='windows-x64',
                )
            self.assertEqual(seen_etags, [None])
            self.assertEqual(res_upd.get('asset_name'), 'telegram-checkin-v9.9.9-windows-x64.zip')

        # 6) MessagerService.pause() 全局暂停过滤 sending_finished 槽位，正常暂停其余账号；reload_from_disk 清理内存队列
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = messager.MessagerService(lambda: {'accounts': []}, lambda: False, base_dir=root)
            ctx_fin = svc._ctx_for('AccFin')
            ctx_fin['sending_finished'] = True
            ctx_act = svc._ctx_for('AccAct')
            ctx_act['sending_finished'] = False
            svc._state['runs'] = {
                'AccFin': {'run_id': 'rf', 'account': 'AccFin', 'status': 'waiting', 'sending_finished': True},
                'AccAct': {'run_id': 'ra', 'account': 'AccAct', 'status': 'waiting', 'sending_finished': False},
            }
            svc._pending_queues['AccAct'] = [({'id': 'q1'}, False, False, {})]
            with patch.object(svc, '_sync_external_state'), patch.object(svc, '_save_state'):
                pause_res = svc.pause()
                self.assertTrue(pause_res['ok'])
                self.assertEqual(svc._state['runs']['AccAct'].get('status'), 'paused')
                self.assertEqual(svc._state['runs']['AccFin'].get('status'), 'waiting')
            svc._state['runs'].clear()
            svc._state['status'] = 'idle'
            self.assertTrue(svc.reload_from_disk())
            self.assertEqual(svc._pending_queues, {})

        # 7) gui /api/status 返回的 automation 补齐 only_on_issues 与 sendkey_configured
        client = gui.app.test_client()
        with patch.object(gui, 'read_cfg', return_value={'accounts': [], 'notifications': {'enabled': True, 'only_on_issues': True}}), \
             patch.object(gui, '_fast_load_state', return_value={'_last': {}}), \
             patch.object(gui.notifications, 'key_status', return_value={'configured': True, 'source': 'env'}), \
             patch.object(gui.MESSAGER, 'summary', return_value={'active': False, 'status': 'idle', 'runs': [], 'tasks_summary': [], 'queued_ids': [], 'upcoming_reservations': []}), \
             patch.object(gui.updater, 'read_update_status', return_value={'current_version': '1.14.3', 'progress': {}}):
            resp = client.get('/api/status')
            self.assertEqual(resp.status_code, 200)
            auto_obj = resp.get_json().get('automation') or {}
            self.assertTrue(auto_obj.get('only_on_issues'))
            self.assertTrue(auto_obj.get('sendkey_configured'))

    def test_v1144_messager_state_merge_schedule_stop_and_status_counts(self):
        from core import messager
        import gui

        # 1) MessagerService._save_state() 跨进程合并外部 recent_sent_texts / task_cursors / recent_send_timestamps / daily_runs 不因 NameError 中断
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_file = root / 'data' / 'messager-state.json'
            state_file.parent.mkdir(parents=True, exist_ok=True)
            svc = messager.MessagerService(lambda: {'accounts': []}, lambda: False, base_dir=root)
            ext_texts = [f'外部语料-{i}' for i in range(10)]
            disk_payload = {
                'version': 2,
                'runs': {},
                'recent_sent_texts': {'ExtAcc::-101': ext_texts},
                'task_cursors': {'ext-task': 42},
                'recent_send_timestamps': {'ExtAcc': [1700000100.0, 1700000120.0]},
                'daily_runs': {'ext-task': {'last_date': '2026-12-26', 'sent': 5, 'status': 'completed'}},
                'pending_deletes': [],
            }
            state_file.write_text(json.dumps(disk_payload, ensure_ascii=False), encoding='utf-8')
            svc._state['recent_sent_texts'] = {'ExtAcc::-101': ['本地语料-1']}
            svc._state['task_cursors'] = {'ext-task': 10, 'local-task': 3}
            svc._state['recent_send_timestamps'] = {'ExtAcc': [1700000150.0]}
            svc._save_state()
            merged = json.loads(state_file.read_text(encoding='utf-8'))
            self.assertIn('外部语料-0', merged['recent_sent_texts']['ExtAcc::-101'])
            self.assertIn('本地语料-1', merged['recent_sent_texts']['ExtAcc::-101'])
            self.assertEqual(merged['task_cursors']['ext-task'], 42)
            self.assertEqual(merged['task_cursors']['local-task'], 3)
            self.assertEqual(merged['recent_send_timestamps']['ExtAcc'], [1700000100.0, 1700000120.0, 1700000150.0])
            self.assertEqual(merged['daily_runs']['ext-task']['last_date'], '2026-12-26')

        # 2) scheduler_tick() Pass 1 预约方案带 stop_time 且忙碌入队时正常计算 _expires_at_ts，不抛 NameError
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {
                'schedule': {'timezone': 'Asia/Hong_Kong'},
                'accounts': [{'name': 'BusyAcc', 'groups': [{'chat': '-101', 'title': 'DemoGrp', 'message': 'hi'}]}],
            }
            svc = messager.MessagerService(lambda: cfg, lambda: True, base_dir=root)
            svc.save_tasks([{
                'id': 'res-stop-q',
                'name': '带停止时间预约方案',
                'account': 'BusyAcc',
                'chat': '-101',
                'messages': ['你好呀'],
                'total_count': 5,
                'batch_size': 5,
                'interval_min_seconds': 5,
                'interval_max_seconds': 10,
                'stop_time': '23:30',
                'reservation': {
                    'enabled': True,
                    'schedule_mode': 'daily',
                    'start_time': '20:00',
                    'end_time': '20:30',
                    'stop_time': '23:30',
                    'random_start': False,
                },
            }], cfg)
            tz = ZoneInfo('Asia/Hong_Kong')
            tick_now = datetime(2026, 12, 26, 20, 5, 0, tzinfo=tz)
            fake_loop = type('FakeLoop', (), {'is_running': lambda self: True})()
            with patch.object(messager, 'local_now', return_value=tick_now), \
                 patch.object(svc._auth, 'check_account_prelaunch', return_value={'authorized': True}):
                triggered = svc.scheduler_tick(fake_loop)
            self.assertTrue(triggered)
            queue = svc._pending_queues.get('BusyAcc') or []
            self.assertEqual(len(queue), 1)
            queued_kw = queue[0][3]
            expected_stop = datetime(2026, 12, 26, 23, 30, 0, tzinfo=tz).timestamp()
            self.assertAlmostEqual(float(queued_kw.get('_expires_at_ts') or 0), expected_stop, delta=1.0)

        # 3) gui /api/status 账号 done / total 仅统计 enabled=True 的活跃群
        client = gui.app.test_client()
        today = f'{gui.local_now():%Y-%m-%d}'
        cfg_disabled = {
            'accounts': [{
                'name': 'AccCount',
                'groups': [
                    {'chat': '-101', 'title': '活跃成功群', 'enabled': True, 'method': 'text', 'message': 'hi'},
                    {'chat': '-102', 'title': '活跃待签群', 'enabled': True, 'method': 'text', 'message': 'hi'},
                    {'chat': '-103', 'title': '已停用旧群', 'enabled': False, 'method': 'text', 'message': 'hi'},
                ],
            }]
        }
        st_disabled = {
            'AccCount': {'-101': today, '-103': today},
            '_last': {
                'AccCount': {
                    '-101': {'date': today, 'confirm': 'success', 'sent': True},
                    '-103': {'date': today, 'confirm': 'success', 'sent': True},
                }
            },
        }
        with patch.object(gui, 'read_cfg', return_value=cfg_disabled), \
             patch.object(gui, '_fast_load_state', return_value=st_disabled), \
             patch.object(gui, '_refresh_login'), \
             patch.object(gui.notifications, 'key_status', return_value={'configured': False, 'source': ''}), \
             patch.object(gui.MESSAGER, 'summary', return_value={'active': False, 'status': 'idle', 'runs': [], 'tasks_summary': [], 'queued_ids': [], 'upcoming_reservations': []}), \
             patch.object(gui.updater, 'read_update_status', return_value={'current_version': '1.14.4', 'progress': {}}):
            resp = client.get('/api/status')
            self.assertEqual(resp.status_code, 200)
            acc_row = resp.get_json()['accounts'][0]
            self.assertEqual(acc_row['total'], 2)
            self.assertEqual(acc_row['done'], 1)

    def test_v1145_messager_rename_hardstop_updater_rollback_and_cli_status(self):
        import subprocess
        import yaml
        from core import messager, timeutil, updater

        # 1) app.py --status 排除已停用账号与已停用群，并汇报 disabled_groups
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            today = f'{timeutil.now():%Y-%m-%d}'
            cli_cfg = {
                'accounts': [
                    {
                        'name': 'AccOn',
                        'enabled': True,
                        'groups': [
                            {'chat': '-101', 'title': '活跃成功群', 'enabled': True, 'message': 'hi'},
                            {'chat': '-102', 'title': '活跃待签群', 'enabled': True, 'message': 'hi'},
                            {'chat': '-103', 'title': '已停用旧群', 'enabled': False, 'message': 'hi'},
                        ],
                    },
                    {
                        'name': 'AccOff',
                        'enabled': False,
                        'groups': [
                            {'chat': '-201', 'title': '停用账号下群', 'enabled': True, 'message': 'hi'},
                        ],
                    },
                ]
            }
            cli_state = {
                'AccOn': {'-101': today, '-103': today},
                'AccOff': {'-201': today},
                '_last': {
                    'AccOn': {
                        '-101': {'date': today, 'confirm': 'success', 'sent': True},
                        '-103': {'date': today, 'confirm': 'success', 'sent': True},
                    },
                    'AccOff': {
                        '-201': {'date': today, 'confirm': 'success', 'sent': True},
                    },
                },
            }
            (root / 'config.yaml').write_text(yaml.safe_dump(cli_cfg, allow_unicode=True), encoding='utf-8')
            (root / 'state.json').write_text(json.dumps(cli_state, ensure_ascii=False), encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(ROOT / 'app.py'), '--home', str(root), '--status'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            cli_out = json.loads(proc.stdout)
            self.assertEqual(cli_out['groups_total'], 2)
            self.assertEqual(cli_out['disabled_groups'], 2)
            self.assertEqual(cli_out['today_counts']['success'], 1)
            self.assertEqual(cli_out['today_counts']['pending'], 1)

        # 2) MessagerService.rename_account 同步主态 account / primary_account
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = messager.MessagerService(lambda: {'accounts': []}, lambda: False, base_dir=root)
            svc._state['runs'] = {
                'OldAcc': {
                    'run_id': 'run-rn-1',
                    'account': 'OldAcc',
                    'status': 'completed',
                    'sent_count': 2,
                    'total_count': 2,
                    'task': {'account': 'OldAcc', 'chat': '-101'},
                }
            }
            svc._primary_account = 'OldAcc'
            svc._state['primary_account'] = 'OldAcc'
            svc._state['task'] = {'account': 'OldAcc', 'chat': '-101'}
            with patch.object(svc, '_sync_external_state'), patch.object(svc, '_save_state'):
                svc.rename_account('OldAcc', 'NewAcc')
            self.assertIn('NewAcc', svc._state['runs'])
            self.assertNotIn('OldAcc', svc._state['runs'])
            self.assertEqual(svc._state.get('primary_account'), 'NewAcc')
            self.assertEqual((svc._state.get('task') or {}).get('account'), 'NewAcc')
            self.assertEqual(svc.summary({'accounts': []}).get('account'), 'NewAcc')

        # 3) _run_loop 非末段命中硬停止时不错误缩减 total_count
        src_messager = (Path(messager.__file__)).read_text(encoding='utf-8')
        self.assertIn(
            'if not hit_hard_stop and not hit_auth_stop and seg_sent < seg_total and seg_idx < len(segments) - 1:',
            src_messager,
        )

        # 4) Windows 延迟替换脚本回滚分支优先原子 File.Replace 并在降级移动前创建 $trashDir
        ps1 = updater._build_windows_swap_ps1(Path('C:/demo/swap-plan.json'), relaunch=True)
        self.assertIn('[System.IO.File]::Replace($rbTmp, $item.dst, [NullString]::Value)', ps1)
        self.assertIn('[System.IO.Directory]::CreateDirectory($trashDir)', ps1)

    def test_v1150_backend_tools_and_api_regressions(self):
        import hashlib
        import yaml
        from core import messager, migration, updater
        from tools import maintenance as maint_mod
        from tools import publish_release as pub_mod

        # 1) gui.py RevisionConflictError 返回 HTTP 409 与稳定 code='revision_conflict'
        cfg = {'accounts': [{'name': 'AccRev', 'groups': [{'chat': '-101', 'title': 'G1', 'message': 'hi'}]}]}
        client = gui.app.test_client()
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / 'config.yaml'
            cfg_file.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding='utf-8')
            with patch.object(gui, 'CONFIG_PATH', cfg_file), \
                 patch.object(config, 'CONFIG_PATH', cfg_file), \
                 patch.object(gui, 'BASE_DIR', Path(tmp)), \
                 patch.object(state, 'STATE_PATH', Path(tmp) / 'state.json'):
                resp_409 = client.post('/api/config', json={'cfg': cfg, 'revision': 'stale-rev-xyz'})
        self.assertEqual(resp_409.status_code, 409)
        body_409 = resp_409.get_json()
        self.assertFalse(body_409.get('ok'))
        self.assertEqual(body_409.get('code'), 'revision_conflict')

        # 2) core/messager.py summary() 补齐 rest_min/max 与 auth_sig / corpus_sig
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mcfg = {'accounts': [{'name': 'AccM', 'groups': [{'chat': '-101', 'title': 'G1', 'message': 'hi'}]}]}
            svc = messager.MessagerService(lambda: mcfg, lambda: False, base_dir=root)
            svc.save_tasks([{
                'id': 't-sum-1', 'name': '汇总测试方案', 'account': 'AccM', 'chat': '-101',
                'messages': ['你好呀测试消息'], 'total_count': 10, 'batch_size': 5,
                'interval_min_seconds': 5, 'interval_max_seconds': 8,
                'rest_min_seconds': 90, 'rest_max_seconds': 150,
            }], mcfg)
            summary = svc.summary(mcfg)
            self.assertIn('auth_sig', summary)
            self.assertIn('corpus_sig', summary)
            ts_item = summary['tasks_summary'][0]
            self.assertEqual(ts_item['rest_min_seconds'], 90)
            self.assertEqual(ts_item['rest_max_seconds'], 150)

        # 3) core/updater.py 瞬态字段清理、304 保留 mode/target、退避复用、PS1 校验前置与非法间隔安全解析
        self.assertIn('cached_mode', updater._TRANSIENT_STATUS_KEYS)
        self.assertIn('cached_target', updater._TRANSIENT_STATUS_KEYS)
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp)
            updater._save_update_status({
                'deferred_swap': True,
                'deferred_plan_path': str(bdir / 'plan.json'),
                'deferred_target_version': '1.15.0',
                'cached_etag': 'W/"abc"',
                'cached_mode': 'portable',
                'cached_target': 'win-x64',
                'latest_version': '1.15.0',
            }, base_dir=bdir)
            updater._record_update_failure(bdir, '1.15.0', '模拟网络错误', clear_deferred=True)
            st_fail = updater.read_update_status(base_dir=bdir)
            self.assertFalse(st_fail.get('deferred_swap'))
            self.assertEqual(st_fail.get('consecutive_failures'), 1)
            self.assertTrue(st_fail.get('next_retry_at'))

            # 304 Not Modified 保留 mode / target，且落盘不写入 cached_mode/cached_target 瞬态键
            import urllib.error
            updater._save_update_status({
                'etag': 'W/"same"',
                'mode': 'portable',
                'target': 'win-x64',
                'cached_mode': 'should-be-stripped',
                'cached_target': 'should-be-stripped',
                'latest_version': '1.15.0',
                'asset_url': 'https://example.invalid/portable.zip',
                'sha256_url': 'https://example.invalid/portable.zip.sha256',
                'update_available': True,
            }, base_dir=bdir)
            raw_saved = json.loads(updater.update_status_path(bdir).read_text(encoding='utf-8'))
            self.assertNotIn('cached_mode', raw_saved)
            self.assertNotIn('cached_target', raw_saved)
            def _raise_304(*a, **k):
                raise urllib.error.HTTPError('https://api.github.com/repos/x/y/releases/latest', 304, 'Not Modified', {}, None)
            with patch.object(updater, '_default_fetch_json', side_effect=_raise_304):
                checked = updater.check_for_updates(
                    {},
                    base_dir=bdir,
                    app_dir=bdir,
                    frozen_mode=True,
                    target='win-x64',
                )
            self.assertTrue(checked.get('ok'))
            self.assertEqual(checked.get('mode'), 'portable')
            self.assertEqual(checked.get('target'), 'win-x64')

            # AutoUpdateScheduler.tick 安全处理非法 check_interval_hours
            sched = updater.AutoUpdateScheduler(
                lambda: {'auto_update': {'enabled': True, 'check_interval_hours': 'invalid-num'}},
                lambda: False,
                base_dir=bdir,
                app_dir=bdir,
            )
            with patch.object(updater, 'check_for_updates', return_value={'ok': True, 'update_available': False}):
                asyncio.run(sched.tick())

        ps1_v115 = updater._build_windows_swap_ps1(Path('C:/demo/swap-plan.json'), relaunch=True)
        self.assertIn('python|pythonw', ps1_v115)
        self.assertLess(ps1_v115.index('VERSION 文件校验不匹配'), ps1_v115.index('pip_cmd'))

        # 4) core/migration.py 并发阈值与 .bak 备份清单 / casefold 锁去重
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'config.yaml'
            cfg_path.write_text(yaml.safe_dump({'messager_max_concurrency': 5, 'accounts': []}, allow_unicode=True), encoding='utf-8')
            migration.adapt_config_for_host(cfg_path, target_platform='linux', headless_env=True, memory_total_mb=2048)
            c1 = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
            self.assertEqual(c1['messager_max_concurrency'], 1)
            cfg_path.write_text(yaml.safe_dump({'messager_max_concurrency': 5, 'accounts': []}, allow_unicode=True), encoding='utf-8')
            migration.adapt_config_for_host(cfg_path, target_platform='linux', headless_env=True, memory_total_mb=4096)
            c2 = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
            self.assertEqual(c2['messager_max_concurrency'], 2)
        mig_src = Path(migration.__file__).read_text(encoding='utf-8')
        self.assertIn('data/messager-license.json.bak', mig_src)
        self.assertIn('data/schedule-state.json.bak', mig_src)
        self.assertIn('.casefold()', mig_src)

        # 5) tools/publish_release.py 兼容 HTTPS / SSH 与流式 SHA-256，maintenance.py 兼容 UTF-8 BOM VERSION
        self.assertEqual(pub_mod._parse_github_repo('https://github.com/example-owner/example-repo.git'), 'example-owner/example-repo')
        self.assertEqual(pub_mod._parse_github_repo('git@github.com:example-owner/example-repo.git'), 'example-owner/example-repo')
        self.assertEqual(pub_mod._parse_github_repo('ssh://git@github.com/example-owner/example-repo.git'), 'example-owner/example-repo')
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / 'blob.bin'
            payload = b'liquid-glass-v1150-' * 10000
            sample.write_bytes(payload)
            self.assertEqual(pub_mod._sha256_file(sample), hashlib.sha256(payload).hexdigest())
            (Path(tmp) / 'VERSION').write_bytes('\ufeff1.15.0\n'.encode('utf-8'))
            self.assertEqual(maint_mod.candidates(root=Path(tmp)), [])


class V1160StabilityAndInteractionTests(unittest.TestCase):
    def test_v1160_navigate_reload_hash_recovery_and_login_required_fast_fail(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        import web_engine

        # 1) 非话题普通群在 reload() 后自动恢复 location.hash = target_ref
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(web_engine, 'PROFILES_DIR', Path(tmp)):
                eng = web_engine.WebEngine({'name': 'ReloadHash'}, {})
                eng._expected_peer = '-100501'
                hashes = []
                reloaded = [False]

                async def _eval(script, arg=None):
                    if 'location.hash' in str(script) and arg is not None:
                        hashes.append(str(arg))
                    return False

                async def _reload(**kw):
                    reloaded[0] = True

                async def _wait_opened(ref, timeout=6):
                    return reloaded[0] and '-100501' in hashes[-1:]

                eng.page = SimpleNamespace(url='https://web.telegram.org/k/', evaluate=AsyncMock(side_effect=_eval), reload=AsyncMock(side_effect=_reload))
                eng._opened_peer = AsyncMock(return_value='-999')
                eng._close_topic_panel = AsyncMock(return_value=None)
                eng._open_visible_chat = AsyncMock(return_value=False)
                eng._scroll_find = AsyncMock(return_value=None)
                eng._wait_opened = AsyncMock(side_effect=_wait_opened)
                eng._first = AsyncMock(return_value=object())
                eng.assert_destination = AsyncMock(return_value='-100501')
                eng._page_auth_state = AsyncMock(return_value={'has_user_auth': True, 'has_chat_ui': True, 'has_real_auth_form': False})

                asyncio.run(eng._navigate('-100501', 'DemoGroup', None, None, require_composer=True))
                self.assertTrue(reloaded[0])
                self.assertEqual(hashes[-1], '-100501')

                # 2) 重载后页面退回真实登录表单且本地无凭证时，立即抛 LoginRequiredError 并清理 .loggedin
                eng2 = web_engine.WebEngine({'name': 'KickedOut'}, {})
                eng2.profile.mkdir(parents=True, exist_ok=True)
                eng2.marker().write_text('ok', encoding='utf-8')
                eng2._expected_peer = '-100502'
                eng2.page = SimpleNamespace(url='https://web.telegram.org/k/', evaluate=AsyncMock(return_value=False), reload=AsyncMock(return_value=None))
                eng2._opened_peer = AsyncMock(return_value=None)
                eng2._close_topic_panel = AsyncMock(return_value=None)
                eng2._open_visible_chat = AsyncMock(return_value=False)
                eng2._scroll_find = AsyncMock(return_value=None)
                eng2._wait_opened = AsyncMock(return_value=False)
                eng2._page_auth_state = AsyncMock(return_value={'has_user_auth': False, 'has_chat_ui': False, 'has_real_auth_form': True})

                with self.assertRaises(web_engine.LoginRequiredError):
                    asyncio.run(eng2._navigate('-100502', 'DemoGroup2', None, None, require_composer=True))
                self.assertFalse(eng2.marker().exists())

    def test_v1160_send_text_verifies_typed_integrity_and_blocks_partial_command(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        import web_engine

        # 模拟打字丢字导致输入框文本两次均不完整 -> 严禁调用 before_send 或发送按钮，且标记 sent=False
        eng = web_engine.WebEngine({'name': 'IntegrityAcc'}, {})
        comp = SimpleNamespace(
            focus=AsyncMock(),
            press=AsyncMock(),
            evaluate=AsyncMock(side_effect=['签', '签']),
        )
        eng.page = SimpleNamespace(keyboard=SimpleNamespace(press=AsyncMock(), type=AsyncMock()), url='https://web.telegram.org/k/')
        eng._assert_media_clear = AsyncMock(return_value=None)
        eng.assert_destination = AsyncMock(return_value='-1001')
        eng._composer_text = AsyncMock(return_value='')
        eng._assert_pre_send_unrestricted = AsyncMock(return_value=None)
        eng._focus_composer = AsyncMock(return_value=comp)
        eng._last_out_mid = AsyncMock(return_value=10)
        eng._dismiss_transient_overlays = AsyncMock(return_value=None)
        eng._clear_unsent_automation_text = AsyncMock(return_value=None)
        before_send_mock = AsyncMock()
        eng.before_send = before_send_mock
        eng._click_send_button = AsyncMock(return_value='clicked')

        with self.assertRaisesRegex(RuntimeError, '内容不完整') as ctx:
            asyncio.run(eng.send_text('每日签到口令'))
        self.assertIs(getattr(ctx.exception, 'sent', None), False)
        self.assertIs(getattr(ctx.exception, 'uncertain', None), False)
        before_send_mock.assert_not_awaited()
        eng._click_send_button.assert_not_awaited()
        eng._clear_unsent_automation_text.assert_awaited_once()

    def test_v1160_runner_slow_mode_wait_browser_crash_rebuild_and_peer_isolation(self):
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock
        import web_engine

        # 1) 短慢速模式冷却 (<=30s) 在 0 发送前自动等待后成功发送；长冷却 (>30s) 快速失败
        class SlowModeEngine:
            def __init__(self, wait_s):
                self.wait_s = wait_s
                self.send_calls = 0
                self.last_sent_mids = set()
                self.last_replied = []
                self.last_evidence = []
                self.last_allowed_mids = []
                self.last_draft_warning = None
                self._expected_peer = '-101'
                self._last_actual_peer = '-101'
                self._next_send_at = 0.0
                self.send_started_monotonic = None
                self.send_started_at = '12:00:00'
                self.before_send = None

            async def opened_chat_info(self): return {'pid': '-101', 'title': 'SlowGroup'}
            async def snapshot_incoming(self, *a, **kw): return {'peer': '-101', 'cutoff': 1.0, 'seen': []}
            async def send_text(self, text):
                self.send_calls += 1
                if self.send_calls == 1:
                    err = web_engine.ChatRestrictedError(f'群聊当前处于慢速模式冷却中（00:{self.wait_s:02d}）')
                    err.sent = False
                    err.uncertain = False
                    err.restriction = {'kind': 'slow_mode', 'wait_seconds': self.wait_s}
                    raise err
                if self.before_send:
                    await self.before_send()
                self.last_sent_mids.add('701')
                self.send_started_monotonic = time.monotonic()

            async def watch_new_incoming(self, *a, **kw):
                self.last_replied = ['签到成功']
                self.last_allowed_mids = ['701']
                return ['签到成功']

        short_eng = SlowModeEngine(wait_s=5)
        with patch.object(runner, '_wait_until', AsyncMock()) as wait_mock, patch.object(runner, 'record_last'), patch.object(runner, 'record_title'):
            _, acts_ok, _, _ = asyncio.run(runner._execute_group_actions(short_eng, {}, 'Acc', {'chat': '-101', 'title': 'SlowGroup', 'message': '签到'}, {}, 0, 0, today='2026-12-29'))
        self.assertEqual(short_eng.send_calls, 2)
        self.assertEqual(acts_ok[0]['confirm'], 'success')
        wait_mock.assert_awaited()

        long_eng = SlowModeEngine(wait_s=120)
        with patch.object(runner, '_wait_until', AsyncMock()) as wait_mock2, patch.object(runner, 'record_last'), patch.object(runner, 'record_title'):
            _, acts_fail, _, _ = asyncio.run(runner._execute_group_actions(long_eng, {}, 'Acc', {'chat': '-101', 'title': 'SlowGroup', 'message': '签到'}, {}, 0, 0, today='2026-12-29'))
        self.assertEqual(long_eng.send_calls, 1)
        self.assertEqual(acts_fail[0]['confirm'], 'failed')
        wait_mock2.assert_not_awaited()

        # 2) 单账号多群批跑：第 2 群 0 发送前遭遇浏览器关闭异常自动重建并完成后续群；同时前一群 peer 绝不污染后续群
        created_instances = []

        class CrashRecoverEngine:
            def __init__(self, account, cfg):
                self.idx = len(created_instances)
                created_instances.append(self)
                self.page = object()
                self.last_sent_mids = set()
                self.last_replied = []
                self.last_evidence = []
                self.last_allowed_mids = []
                self.last_draft_warning = None
                self._expected_peer = None
                self._last_actual_peer = None
                self._dispatch_attempted = False
                self._next_send_at = 0.0
                self.send_started_monotonic = None
                self.send_started_at = '12:00:00'
                self.before_send = None
                self.closed = False

            def is_page_alive(self): return not self.closed
            async def launch(self): pass
            async def ensure_login(self): pass
            async def close(self): self.closed = True
            async def open_chat(self, chat_ref, *a, **kw):
                self._expected_peer = str(chat_ref)
                self._last_actual_peer = str(chat_ref)
                if self.idx == 0 and str(chat_ref) == '-202':
                    self.closed = True
                    raise RuntimeError('Target page, context or browser has been closed')
            async def assert_destination(self, *a, **kw): return self._expected_peer
            async def opened_chat_info(self): return {'pid': self._expected_peer, 'title': f'G{self._expected_peer}'}
            @asynccontextmanager
            async def preserve_draft(self): yield
            async def snapshot_incoming(self, *a, **kw): return {'peer': self._expected_peer, 'cutoff': 1.0, 'seen': []}
            async def send_text(self, text):
                self._dispatch_attempted = True
                if self.before_send:
                    await self.before_send()
                self.last_sent_mids.add(f'mid-{self._expected_peer}')
            async def watch_new_incoming(self, *a, **kw):
                self.last_replied = ['签到成功']
                self.last_allowed_mids = sorted(self.last_sent_mids)
                return ['签到成功']

        st = {}
        acc = {'name': 'CrashAcc', 'groups': [
            {'chat': '-201', 'title': 'G1', 'message': '签到'},
            {'chat': '-202', 'title': 'G2', 'message': '签到'},
            {'chat': '-203', 'title': 'G3', 'message': '签到'},
        ]}
        with patch.object(web_engine, 'WebEngine', CrashRecoverEngine), \
             patch.object(runner, 'record_last', side_effect=lambda s, a, c, r, **kw: s.setdefault('_last', {}).setdefault(a, {}).__setitem__(c, r)), \
             patch.object(runner, 'record_title'), \
             patch.object(runner, 'append_history'):
            retries = asyncio.run(runner._web_account_worker(acc, {}, st, '2026-12-29', 0, 0, 1, None, recheck=False))
        self.assertEqual(retries, {})
        self.assertEqual(len(created_instances), 2)
        for cid in ('-201', '-202', '-203'):
            self.assertEqual(st['_last']['CrashAcc'][cid]['confirm'], 'success')

        # 3) LoginRequiredError 在批跑中及时熔断后续群，且后续未执行群 expected_peer 为 None 不受污染
        class KickMidwayEngine(CrashRecoverEngine):
            async def open_chat(self, chat_ref, *a, **kw):
                if str(chat_ref) == '-301':
                    self._expected_peer = '-301'
                    self._last_actual_peer = '-301'
                    raise web_engine.LoginRequiredError('账号登录已失效，请重新扫码')
                raise AssertionError('熔断后不应再尝试打开后续群')

        st_kick = {}
        acc_kick = {'name': 'KickAcc', 'groups': [
            {'chat': '-301', 'title': 'K1', 'message': '签到'},
            {'chat': '-302', 'title': 'K2', 'message': '签到'},
        ]}
        with patch.object(web_engine, 'WebEngine', KickMidwayEngine), \
             patch.object(runner, 'record_last', side_effect=lambda s, a, c, r, **kw: s.setdefault('_last', {}).setdefault(a, {}).__setitem__(c, r)), \
             patch.object(runner, 'record_title'), \
             patch.object(runner, 'append_history'):
            asyncio.run(runner._web_account_worker(acc_kick, {}, st_kick, '2026-12-29', 0, 0, 1, None, recheck=False))
        self.assertEqual(st_kick['_last']['KickAcc']['-302']['expected_peer'], None)
        self.assertIn('登录已失效', st_kick['_last']['KickAcc']['-302']['error'])

        # 4) notifications._reason 清晰映射冻结与慢速模式
        self.assertIn('冻结', notifications._reason({'confirm': 'failed', 'sent': False, 'error': '账号已被冻结'}, {}))
        self.assertIn('慢速模式', notifications._reason({'confirm': 'failed', 'sent': False, 'error': '群聊处于慢速模式冷却中'}, {}))


class V1170StabilityAndInteractionTests(unittest.TestCase):
    def test_v1170_send_text_uncertain_fallback_and_runner_anti_resend(self):
        # 1) web_engine.send_text 在 _dispatch_attempted=True 后抛出未标注异常（如 TargetClosedError）强制标 uncertain=True
        eng = web_engine.WebEngine({'name': 'CrashSendAcc'}, {})

        class FakeKeyboard:
            async def type(self, *a, **kw): pass
            async def press(self, *a, **kw):
                raise RuntimeError('Target page, context or browser has been closed')

        class FakeClosedPage:
            def __init__(self):
                self.keyboard = FakeKeyboard()
            async def evaluate(self, *a, **kw):
                return None
            def locator(self, *a, **kw):
                raise RuntimeError('Target page, context or browser has been closed')

        eng.page = FakeClosedPage()
        eng._dispatch_attempted = False

        async def _trigger_uncertain():
            comp_vals = iter(['', '签到'])
            with patch.object(eng, '_assert_media_clear', AsyncMock()), \
                 patch.object(eng, 'assert_destination', AsyncMock(return_value='-101')), \
                 patch.object(eng, '_composer_text', AsyncMock(side_effect=lambda: next(comp_vals, '签到'))), \
                 patch.object(eng, '_assert_pre_send_unrestricted', AsyncMock()), \
                 patch.object(eng, '_focus_composer', AsyncMock(return_value=object())), \
                 patch.object(eng, '_last_out_mid', AsyncMock(return_value=100)), \
                 patch.object(eng, '_read_composer_dom_text', AsyncMock(return_value='签到')), \
                 patch.object(eng, '_wait_connection_ready', AsyncMock()), \
                 patch.object(eng, '_arm_popup_capture', AsyncMock()), \
                 patch.object(eng, '_has_new_outgoing_since', AsyncMock(return_value=False)), \
                 patch.object(eng, '_raise_if_unsent_restricted', AsyncMock()), \
                 patch.object(eng, '_click_send_button', AsyncMock(return_value='not_found')):
                await eng.send_text('签到')

        with self.assertRaises(RuntimeError) as cm:
            asyncio.run(_trigger_uncertain())
        self.assertTrue(getattr(cm.exception, 'uncertain', False))

        # 1b) 点击发送按钮触发 on_dispatch 后，后续轮询抛未标注 TargetClosedError 同样由外层兜底包装 uncertain=True
        eng_btn = web_engine.WebEngine({'name': 'CrashBtnAcc'}, {})
        eng_btn.page = FakeClosedPage()

        async def _trigger_btn_uncertain():
            async def _click_and_mark(on_dispatch=None):
                if on_dispatch:
                    on_dispatch()
                return 'clicked'
            with patch.object(eng_btn, '_assert_media_clear', AsyncMock()), \
                 patch.object(eng_btn, 'assert_destination', AsyncMock(return_value='-101')), \
                 patch.object(eng_btn, '_composer_text', AsyncMock(side_effect=['', RuntimeError('Target page, context or browser has been closed')])), \
                 patch.object(eng_btn, '_assert_pre_send_unrestricted', AsyncMock()), \
                 patch.object(eng_btn, '_focus_composer', AsyncMock(return_value=object())), \
                 patch.object(eng_btn, '_last_out_mid', AsyncMock(return_value=100)), \
                 patch.object(eng_btn, '_read_composer_dom_text', AsyncMock(return_value='签到')), \
                 patch.object(eng_btn, '_wait_connection_ready', AsyncMock()), \
                 patch.object(eng_btn, '_arm_popup_capture', AsyncMock()), \
                 patch.object(eng_btn, '_click_send_button', AsyncMock(side_effect=_click_and_mark)):
                await eng_btn.send_text('签到')

        with self.assertRaises(RuntimeError) as cm_btn:
            asyncio.run(_trigger_btn_uncertain())
        self.assertTrue(getattr(cm_btn.exception, 'uncertain', False))

        # 2) runner._execute_group_actions 在 dispatch_prepared=True 后遭遇未标 sent=False 的意外异常，绝不标 failed 或回滚当日防重发标记
        class CrashMidSendEngine:
            def __init__(self):
                self.last_sent_mids = set()
                self.last_replied = []
                self.last_evidence = []
                self.last_allowed_mids = []
                self.last_draft_warning = None
                self._expected_peer = '-101'
                self._last_actual_peer = '-101'
                self._dispatch_attempted = False
                self._next_send_at = 0.0
                self.send_started_monotonic = None
                self.send_started_at = '09:00:00'
                self.before_send = None
            async def opened_chat_info(self): return {'pid': '-101', 'title': 'DemoGroup'}
            async def assert_destination(self, *a, **kw): return '-101'
            async def snapshot_incoming(self, *a, **kw): return {'peer': '-101', 'cutoff': 1.0, 'seen': []}
            async def send_text(self, text):
                if self.before_send:
                    await self.before_send()
                self._dispatch_attempted = True
                raise RuntimeError('unexpected socket reset')
            async def watch_new_incoming(self, *a, **kw):
                raise RuntimeError('browser gone')

        st = {}
        with patch.object(runner, 'record_last', side_effect=lambda s, a, c, r, **kw: s.setdefault('_last', {}).setdefault(a, {}).__setitem__(c, r)), \
             patch.object(runner, 'record_title'):
            _, acts, _, _ = asyncio.run(
                runner._execute_group_actions(CrashMidSendEngine(), st, 'Acc1', {'chat': '-101', 'title': 'DemoGroup', 'message': '签到'}, {}, 0, 0, today='2026-12-30')
            )
        self.assertEqual(acts[0]['confirm'], 'unconfirmed')
        self.assertTrue(acts[0]['ok'])
        self.assertIsNone(acts[0]['sent'])

    def test_v1170_runner_frozen_mid_send_preserves_partial_and_skips_pending_recheck(self):
        from contextlib import asynccontextmanager
        recheck_called = []

        class FrozenMidEngine:
            def __init__(self, account, cfg):
                self.page = object()
                self.last_sent_mids = set()
                self.last_replied = []
                self.last_evidence = []
                self.last_allowed_mids = []
                self.last_draft_warning = None
                self._expected_peer = None
                self._last_actual_peer = None
                self._dispatch_attempted = False
                self._next_send_at = 0.0
                self.send_started_monotonic = None
                self.send_started_at = '09:00:00'
                self.before_send = None
            def is_page_alive(self): return True
            async def launch(self): pass
            async def ensure_login(self): pass
            async def close(self): pass
            async def open_chat(self, chat_ref, *a, **kw):
                self._expected_peer = str(chat_ref)
                self._last_actual_peer = str(chat_ref)
            async def assert_destination(self, *a, **kw): return self._expected_peer
            async def opened_chat_info(self): return {'pid': self._expected_peer, 'title': f'G{self._expected_peer}'}
            @asynccontextmanager
            async def preserve_draft(self): yield
            async def snapshot_incoming(self, *a, **kw): return {'peer': self._expected_peer, 'cutoff': 1.0, 'seen': []}
            async def send_text(self, text):
                if self._expected_peer == '-402':
                    err = web_engine.AccountFrozenError('账号已被冻结')
                    err.sent = False
                    raise err
                if self.before_send:
                    await self.before_send()
                self.last_sent_mids.add('mid-401')
            async def watch_new_incoming(self, *a, **kw):
                self.last_allowed_mids = ['mid-401']
                return []

        async def _fake_recheck(*a, **kw):
            recheck_called.append(True)
            return {}

        st = {}
        hist = []
        acc = {'name': 'FreezeAcc', 'groups': [
            {'chat': '-401', 'title': 'G1', 'message': '签到'},
            {'chat': '-402', 'title': 'G2', 'message': '签到'},
            {'chat': '-403', 'title': 'G3', 'message': '签到'},
        ]}
        with patch.object(web_engine, 'WebEngine', FrozenMidEngine), \
             patch.object(runner, '_recheck', side_effect=_fake_recheck), \
             patch.object(runner, 'record_last', side_effect=lambda s, a, c, r, **kw: s.setdefault('_last', {}).setdefault(a, {}).__setitem__(c, r)), \
             patch.object(runner, 'record_title'), \
             patch.object(runner, 'append_history', side_effect=lambda n, r: hist.append((n, r.get('chat'), r.get('recheck_error')))):
            asyncio.run(runner._web_account_worker(acc, {'reply_second_pass': True}, st, '2026-12-30', 0, 0, 1, None, recheck=False))

        self.assertEqual(recheck_called, [])
        self.assertIn('已跳过二次补查', st['_last']['FreezeAcc']['-401'].get('recheck_error') or '')
        self.assertIn('冻结', st['_last']['FreezeAcc']['-402'].get('error') or '')
        self.assertIn('冻结', st['_last']['FreezeAcc']['-403'].get('error') or '')
        self.assertTrue(any(c == '-401' and err for _, c, err in hist))

    def test_v1170_messager_auth_reentrant_lock_and_messager_hardening(self):
        from core import messager, messager_auth, messager_schedule
        from tests import auth_helpers

        # 1) MessagerAuthService.import_tokens 触发 max_seen_utc 写盘时不发生同进程锁重入死锁
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tok = auth_helpers.make_test_token(['733333333'], jti='reentrant_1')
            svc_auth = messager_auth.MessagerAuthService(
                base_dir=root,
                public_keys=auth_helpers.TEST_PUBLIC_KEYS,
                wall_ts=lambda: 1800000000,
                sync_enabled=False,
            )
            t0 = time.monotonic()
            res = svc_auth.import_tokens(tok)
            elapsed = time.monotonic() - t0
            self.assertEqual(res['imported_count'], 1)
            self.assertLess(elapsed, 1.5, f'import_tokens unexpectedly blocked: {elapsed:.2f}s')

        # 2) MessagerService: deferred_attempts 持久化 + 指数退避 + is_updating 互斥 + apply_account_changes 回滚
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {'accounts': [{'name': 'AccA', 'groups': [{'chat': '-101', 'title': 'G', 'message': 'hi'}]}], 'schedule': {'timezone': 'UTC'}}
            updating = [True]
            svc = messager.MessagerService(
                lambda: cfg, lambda: False,
                base_dir=root,
                is_updating=lambda: updating[0],
            )
            fake_loop = type('FakeLoop', (), {'is_running': lambda self: True})()
            self.assertFalse(svc.scheduler_tick(fake_loop))
            updating[0] = False

            norm = messager._normalize_pending_deletes([{
                'id': 'd1', 'mid': '11', 'text': 'hi', 'account': 'AccA', 'chat': '-101',
                'due_ts': 1000.0, 'attempts': 1, 'deferred_attempts': 3,
            }])
            self.assertEqual(norm[0]['deferred_attempts'], 3)

            clock = [2000.0]
            svc._wall_ts = lambda: clock[0]
            svc._state['pending_deletes'] = [{
                'id': 'd1', 'mid': '11', 'text': 'hi', 'account': 'AccA', 'chat': '-101',
                'due_ts': 1000.0, 'attempts': 1, 'deferred_attempts': 0,
            }]
            svc._apply_delete_outcome('d1', '11', {'status': 'deferred_retry', 'reason': 'not_in_view'}, account='AccA')
            d_cur = svc._state['pending_deletes'][0]
            self.assertEqual(d_cur['due_ts'], 2015.0)
            self.assertEqual(d_cur['deferred_attempts'], 1)
            clock[0] = 2020.0
            svc._apply_delete_outcome('d1', '11', {'status': 'deferred_retry', 'reason': 'not_in_view'}, account='AccA')
            d_cur = svc._state['pending_deletes'][0]
            self.assertEqual(d_cur['due_ts'], 2050.0)
            self.assertEqual(d_cur['deferred_attempts'], 2)
            clock[0] = 2060.0
            svc._apply_delete_outcome('d1', '11', {'status': 'deferred_retry', 'reason': 'not_in_view'}, account='AccA')
            d_cur = svc._state['pending_deletes'][0]
            self.assertEqual(d_cur['due_ts'], 2120.0)
            self.assertEqual(d_cur['deferred_attempts'], 3)

            # apply_account_changes 写状态失败时完整回滚 messager.json 与内存
            svc.save_tasks([{
                'id': 't-rb', 'name': '回滚测试', 'account': 'AccA', 'chat': '-101',
                'messages': ['你好呀测试'], 'total_count': 2, 'batch_size': 2,
                'interval_min_seconds': 5, 'interval_max_seconds': 10,
            }], cfg)
            with patch.object(svc, '_save_state', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    svc.apply_account_changes(renames={'AccA': 'AccB'})
            reloaded = messager.load_tasks(base_dir=root)
            self.assertEqual(reloaded[0]['account'], 'AccA')

        # 3) checkin_buffer_wait_seconds 在当日签到处于 failed / interrupted 终态时解除 30 分钟保护期
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tz = ZoneInfo('Asia/Hong_Kong')
            now_dt = datetime(2026, 12, 30, 9, 10, 0, tzinfo=tz)
            cfg_buf = {'schedule': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong'}}
            for st_val in ('failed', 'interrupted'):
                (root / 'data').mkdir(parents=True, exist_ok=True)
                (root / 'data' / 'schedule-state.json').write_text(
                    json.dumps({'last_date': '2026-12-30', 'status': st_val}),
                    encoding='utf-8',
                )
                self.assertEqual(messager_schedule.checkin_buffer_wait_seconds(cfg_buf, now_dt=now_dt, base_dir=root), 0)

    def test_v1170_gui_history_csv_unescape_filter_and_page_clamp(self):
        from core import history as history_mod
        with tempfile.TemporaryDirectory() as tmp:
            hist_dir = Path(tmp) / 'history'
            with patch.object(history_mod, 'HISTORY_DIR', hist_dir), \
                 patch.object(gui, 'HISTORY_DIR', hist_dir):
                history_mod.append_history('@alice', {
                    'name': '-100999',
                    'confirm': 'success',
                    'replies': ['签到成功'],
                })
                csv_files = list(hist_dir.glob('*.csv'))
                self.assertEqual(len(csv_files), 1)
                raw_csv = csv_files[0].read_text(encoding='utf-8')
                self.assertIn("'@alice", raw_csv)
                self.assertIn("'-100999", raw_csv)
                client = gui.app.test_client()
                resp = client.get('/api/history?account=@alice&group=-100999&page=99')
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertEqual(data['total'], 1)
                self.assertEqual(data['page'], 1)
                self.assertEqual(data['rows'][0]['account'], '@alice')
                self.assertEqual(data['rows'][0]['group'], '-100999')


class V1180StabilityAndInteractionTests(unittest.TestCase):
    def test_v1180_lock_busy_error_and_launch_retry(self):
        # 1) LockBusyError 属于 RuntimeError 且 _launch_with_lock_retry 正确重试
        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / 'acc.lock'
            holder = locks.FileLock(lock_path).acquire()
            try:
                with self.assertRaises(locks.LockBusyError):
                    locks.FileLock(lock_path).acquire()
            finally:
                holder.release()

        attempts = {'n': 0}

        class FakeRetryEngine:
            async def launch(self):
                attempts['n'] += 1
                if attempts['n'] == 1:
                    raise locks.LockBusyError('锁忙')
                if attempts['n'] == 2:
                    raise RuntimeError('当前账号正在被其他进程使用')

        with patch.object(runner.asyncio, 'sleep', AsyncMock()) as m_sleep:
            asyncio.run(runner._launch_with_lock_retry(FakeRetryEngine(), 'AccLock', attempts=3))
        self.assertEqual(attempts['n'], 3)
        self.assertEqual(m_sleep.await_count, 2)

    def test_v1180_web_engine_emoji_supergroup_mid_clock_drift_and_scroll(self):
        # 1) 复合 Emoji 提取脚本包含 img[alt] 与换行处理
        self.assertIn('img[alt]', web_engine.WebEngine._EXTRACT_COMPOSER_TEXT_JS)
        self.assertIn("getAttribute('alt')", web_engine.WebEngine._EXTRACT_COMPOSER_TEXT_JS)

        # 2) 超级群 2^32 偏移归一化与扩展匹配
        shifted = str((1 << 32) + 4567)
        self.assertEqual(web_engine._short_mid_int('-1001234', shifted), 4567)
        expanded = web_engine._expand_peer_mids('-1001234', [shifted])
        self.assertIn(shifted, expanded)
        self.assertIn('4567', expanded)

        # 3) _has_new_outgoing_since 与 watch_new_incoming 在主机时钟偏快时按 mid > max_mid 免疫时钟漂移
        eng = web_engine.WebEngine({'name': 'ClockAcc', 'groups': []}, {})
        eng._expected_peer = '-1001'
        eng._mids_chat = '-1001'

        class DriftPage:
            def __init__(self):
                self.scroll_calls = 0

            def is_closed(self):
                return False

            async def evaluate(self, script, arg=None):
                s = str(script)
                if 'bubbles-go-down' in s:
                    self.scroll_calls += 1
                    return {
                        'ready': True, 'has_jump': False, 'clickable': False, 'has_raw_button': False,
                        'has_inner': True, 'has_loader': False, 'scrolled_down': True, 'empty_preview': False,
                        'at_bottom': False, 'scrolled': True, 'initial_loading': False,
                        'has_unread': False, 'stale_slice': False, 'has_unread_divider': False,
                    }
                return {
                    'items': [
                        {'mid': '105', 'ts': 1000.0, 't': '签到', 'out': True},
                        {'mid': '106', 'ts': 1000.0, 't': '签到成功 +5', 'rm': '105', 'out': False},
                    ],
                    'aliases': [],
                }

        eng.page = DriftPage()
        eng.assert_destination = AsyncMock(return_value='-1001')
        eng._last_out_mid = AsyncMock(return_value='100')
        eng._disarm_popup_capture = AsyncMock()
        eng._capture_by_chat['-1001'] = {'peer': '-1001', 'seen': ['100'], 'cutoff': 2000.0, 'max_mid': 100}
        self.assertTrue(asyncio.run(eng._has_new_outgoing_since('100', 2000.0)))
        snap = {'peer': '-1001', 'seen': ['100'], 'cutoff': 2000.0, 'max_mid': 100}
        got = asyncio.run(eng.watch_new_incoming(snap, seconds=0.02, sent_mids={'105'}))
        self.assertTrue(any('签到成功' in item for item in got), got)

        # 4) _scroll_chat_bottom 在活跃群持续刷屏时按 auto_scroll_hits 上限在 ~2.15s 收敛退出，不拖到 18s 超时
        fake_clock = [100.0]
        async def _advance_sleep(sec):
            fake_clock[0] += float(sec or 0.08)
        with patch.object(web_engine.time, 'monotonic', side_effect=lambda: fake_clock[0]), \
             patch.object(web_engine.asyncio, 'sleep', side_effect=_advance_sleep):
            asyncio.run(eng._scroll_chat_bottom())
        self.assertLess(fake_clock[0] - 100.0, 4.0)
        self.assertLessEqual(eng.page.scroll_calls, 40)

    def test_v1180_runner_pre_send_crash_rebuild_draft_warning_and_recheck(self):
        from contextlib import asynccontextmanager

        # 1) 发前崩溃冒泡触发外层重建浏览器并成功完成，同时保留 draft_warning
        instances = {'n': 0}

        class RebuildCrashEngine:
            def __init__(self, account, cfg):
                instances['n'] += 1
                self.idx = instances['n']
                self.page = object()
                self.last_sent_mids = set()
                self.last_replied = []
                self.last_evidence = []
                self.last_allowed_mids = []
                self.last_draft_warning = None
                self._expected_peer = None
                self._last_actual_peer = None
                self._dispatch_attempted = False
                self._next_send_at = 0.0
                self.send_started_monotonic = None
                self.send_started_at = '09:00:00'
                self.before_send = None

            def is_page_alive(self):
                return True

            async def launch(self): pass
            async def ensure_login(self): pass
            async def close(self): pass
            async def open_chat(self, chat_ref, *a, **kw):
                self._expected_peer = str(chat_ref)
                self._last_actual_peer = str(chat_ref)
            async def assert_destination(self, *a, **kw): return self._expected_peer
            async def opened_chat_info(self): return {'pid': self._expected_peer, 'title': 'G1'}
            @asynccontextmanager
            async def preserve_draft(self):
                yield
                if self.idx == 2:
                    self.last_draft_warning = '草稿待手动核对'
            async def snapshot_incoming(self, *a, **kw): return {'peer': self._expected_peer, 'cutoff': 1.0, 'seen': []}
            async def send_text(self, text):
                if self.idx == 1:
                    err = RuntimeError('Target page, context or browser has been closed')
                    err.sent = False
                    raise err
                if self.before_send:
                    await self.before_send()
                self.last_sent_mids.add('mid-ok-1')
            async def watch_new_incoming(self, *a, **kw):
                self.last_allowed_mids = ['mid-ok-1']
                self.last_replied = ['签到成功']
                self.last_evidence = [{'mid': 'mid-r-1', 't': '签到成功', 'source': 'reply_to_sent'}]
                return ['签到成功']

        st = {'_last': {'RebuildAcc': {'-502': {'draft_warning': '成员原草稿待核对'}}}}
        acc = {'name': 'RebuildAcc', 'groups': [{'chat': '-501', 'title': 'G1', 'message': '签到', 'share_group': 'SG1'}, {'chat': '-502', 'title': 'G2', 'message': '签到', 'share_group': 'SG1'}]}
        with patch.object(web_engine, 'WebEngine', RebuildCrashEngine), \
             patch.object(runner, 'record_last', side_effect=lambda s, a, c, r, **kw: s.setdefault('_last', {}).setdefault(a, {}).__setitem__(c, r)), \
             patch.object(runner, 'record_title'), \
             patch.object(runner, 'append_history'), \
             patch.object(runner.asyncio, 'sleep', AsyncMock()):
            asyncio.run(runner._web_account_worker(acc, {'reply_second_pass': False}, st, '2026-12-31', 0, 0, 1, None, recheck=False))
        self.assertGreaterEqual(instances['n'], 2)
        self.assertEqual(st['_last']['RebuildAcc']['-501']['confirm'], 'success')
        self.assertEqual(st['_last']['RebuildAcc']['-501'].get('draft_warning'), '草稿待手动核对')
        # 同系统共享结果同步保留被共享成员原有的 draft_warning
        self.assertEqual(st['_last']['RebuildAcc']['-502'].get('draft_warning'), '成员原草稿待核对')

        # 2) _recheck 支持 sent=None 且有 sent_mids 补查并回填 sent=True，且外层 worker 补查失败仅写 recheck_error 不覆盖已有 error
        class RecheckOkEngine:
            def __init__(self):
                self.last_sent_mids = set()
                self.last_replied = []
                self.last_evidence = []
                self.last_allowed_mids = []
                self.last_draft_warning = None
                self._expected_peer = '-601'
                self._last_actual_peer = '-601'
            async def open_chat(self, *a, **kw): pass
            async def _scroll_chat_bottom(self): pass
            async def collect_feedback_history(self, *a, **kw):
                return {'aliases': []}
            async def watch_new_incoming(self, *a, **kw):
                self.last_replied = ['签到成功 +10']
                self.last_evidence = [{'mid': '902', 't': '签到成功 +10', 'source': 'reply_to_sent'}]
                self.last_allowed_mids = ['901']
                return ['签到成功 +10']

        prev_rec = {
            'actions': [{
                'method': 'text',
                'sent': None,
                'confirm': 'unconfirmed',
                'sent_mids': ['901'],
                'boundary': {'peer': '-601', 'cutoff': 100.0, 'seen': []},
            }],
        }
        res_ok = asyncio.run(runner._recheck(
            RecheckOkEngine(), {'chat': '-601', 'title': 'R1', 'message': '签到'}, prev_rec, {}
        ))
        self.assertEqual(res_ok['confirm'], 'success')
        self.assertTrue(res_ok['sent'])

        class RecheckFailEngine:
            def __init__(self, *a, **kw):
                self.last_draft_warning = None
                self._expected_peer = None
                self._last_actual_peer = None
            async def launch(self): pass
            async def ensure_login(self): pass
            async def close(self): pass

        rec_st_err = {
            '_last': {
                'AccR': {
                    '-602': {
                        'date': '2026-12-31',
                        'confirm': 'unconfirmed',
                        'sent': True,
                        'error': '原始待核对原因',
                        'actions': [{'ok': True, 'method': 'text', 'sent': True, 'confirm': 'unconfirmed', 'sent_mids': ['905'], 'boundary': {'peer': '-602', 'cutoff': 100.0, 'seen': []}}],
                    }
                }
            }
        }
        with patch.object(web_engine, 'WebEngine', RecheckFailEngine), \
             patch.object(runner, 'append_history'), \
             patch.object(runner, '_recheck', AsyncMock(side_effect=RuntimeError('临时断网'))):
            asyncio.run(runner._web_account_worker(
                {'name': 'AccR', 'groups': [{'chat': '-602', 'title': 'R2', 'message': '签到'}]},
                {}, rec_st_err, '2026-12-31', 0, 0, 1, ['-602'], recheck=True,
            ))
        res_err = rec_st_err['_last']['AccR']['-602']
        self.assertEqual(res_err['error'], '原始待核对原因')
        self.assertIn('临时断网', res_err.get('recheck_error') or '')

        # 3) run_web_round 在 save_capture 抛异常时不覆盖签到结果
        st_round = {}
        with patch.object(runner, 'load_state', return_value={}), \
             patch.object(runner, 'save_capture', side_effect=OSError('audit disk full')):
            out = asyncio.run(runner.run_web_round({'accounts': []}, st_round, recheck=False, today='2026-12-31', lock_held=True))
        self.assertEqual(out, {})

    def test_v1180_notifications_proxy_logic_timeutil_and_gui_guards(self):
        import ssl
        import urllib.error
        from core import messager_auth, proxy, timeutil

        # 1) notifications._is_pre_http_handshake_error 阻断读取超时、IncompleteRead 与非握手 SSLEOFError
        self.assertFalse(notifications._is_pre_http_handshake_error(http.client.IncompleteRead(b'part')))
        self.assertFalse(notifications._is_pre_http_handshake_error(http.client.RemoteDisconnected('closed')))
        self.assertFalse(notifications._is_pre_http_handshake_error(TimeoutError('The read operation timed out')))
        self.assertFalse(notifications._is_pre_http_handshake_error(urllib.error.URLError(TimeoutError('read timed out'))))
        self.assertFalse(notifications._is_pre_http_handshake_error(ssl.SSLEOFError('EOF occurred in violation of protocol')))
        self.assertTrue(notifications._is_pre_http_handshake_error(urllib.error.URLError(ConnectionRefusedError('refused')), has_http_proxy=True))
        self.assertTrue(notifications._is_pre_http_handshake_error(ssl.SSLEOFError('EOF during TLS handshake')))

        # 2) proxy._is_tls_cert_verify_error 拒绝 hostname mismatch
        self.assertFalse(proxy._is_tls_cert_verify_error(ssl.SSLCertVerificationError("Hostname mismatch, certificate is not valid for 'web.telegram.org'")))
        self.assertFalse(proxy._is_tls_cert_verify_error(ssl.SSLCertVerificationError('IP address mismatch')))
        self.assertTrue(proxy._is_tls_cert_verify_error(ssl.SSLCertVerificationError('self-signed certificate in certificate chain')))

        # 3) logic 当日致命错误（冻结/未登录）熔断自动补试与补查
        cfg_l = {'accounts': [{'name': 'FatalAcc', 'enabled': True, 'groups': [
            {'chat': '-101', 'enabled': True},
            {'chat': '-102', 'enabled': True},
        ]}]}
        st_l = {'_last': {'FatalAcc': {
            '-101': {'date': '2026-12-31', 'confirm': 'failed', 'sent': False, 'error': '账号已被冻结，已熔断'},
            '-102': {'date': '2026-12-31', 'confirm': 'unconfirmed', 'sent': True, 'error': ''},
        }}}
        self.assertEqual(logic.collect_unsent_retry_targets(cfg_l, st_l, '2026-12-31'), {})
        self.assertEqual(logic.collect_recheck_targets(cfg_l, st_l, '2026-12-31'), {})

        # 4) timeutil.date_for 跨午夜一致性
        dt_hk = datetime(2026, 12, 31, 23, 59, 59, tzinfo=ZoneInfo('Asia/Hong_Kong'))
        self.assertEqual(timeutil.date_for({'schedule': {'timezone': 'Asia/Hong_Kong'}}, dt_hk), '2026-12-31')

        # 5) config 与 messager_auth 校验非合法端口
        self.assertIsNotNone(config.validate_config({'accounts': [], 'messager_auth_revocation_url': 'https://example.com:99999/rev.json'}))
        self.assertFalse(messager_auth._is_allowed_revocation_url('https://example.com:99999/rev.json'))

        # 6) gui: /api/remote-access revision 冲突返回 409；origin 默认端口归一化；update/apply 拒绝字符串 bool
        c = gui.app.test_client()
        with patch.object(gui, 'read_cfg', return_value={'accounts': [], 'gui_host': '127.0.0.1', 'gui_port': 8577}), \
             patch.object(gui, '_assert_not_restarting'), \
             patch.object(gui, '_assert_not_updating'), \
             patch.object(gui, 'revision', return_value='rev-current'):
            r409 = c.post('/api/remote-access', json={'revision': 'rev-stale', 'gui_public_url': 'https://example.invalid/m'})
            self.assertEqual(r409.status_code, 409)
        self.assertEqual(gui._normalize_origin_netloc('example.com:80', 'http'), 'example.com')
        self.assertEqual(gui._normalize_origin_netloc('example.com:443', 'https'), 'example.com')
        self.assertEqual(gui._normalize_origin_netloc('example.com:8443', 'https'), 'example.com:8443')

        with patch.object(gui, '_assert_not_restarting'):
            r_bad_bool = c.post('/api/update/apply', json={'async': 'false'})
            self.assertEqual(r_bad_bool.status_code, 400)

    def test_v1180_messager_resume_pending_deletes_updater_and_migration(self):
        from core import messager, messager_corpus, messager_schedule, migration, updater

        # 1) 多时段断点续发：已结束早段不滚次日，且多时段有序
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tz = ZoneInfo('Asia/Hong_Kong')
            cfg = {'accounts': [{'name': 'AccM', 'groups': [{'chat': '-101', 'title': 'G', 'message': 'hi'}]}], 'schedule': {'timezone': 'Asia/Hong_Kong'}}
            svc = messager.MessagerService(lambda: cfg, lambda: False, base_dir=root)
            now_dt = datetime(2026, 12, 31, 14, 0, tzinfo=tz)
            prev_task = {
                'id': 't-mw', 'name': '双时段', 'account': 'AccM', 'chat': '-101',
                'messages': ['一', '二'], 'windows_enabled': True, 'total_count': 10, 'batch_size': 5,
                'interval_min_seconds': 5, 'interval_max_seconds': 10,
                'windows': [
                    {'id': 'w2', 'start_time': '16:00', 'end_time': '18:00', 'count': 5},
                    {'id': 'w1', 'start_time': '09:00', 'end_time': '11:00', 'count': 5},
                ],
            }
            slot = {
                'run_id': 'r-res-1',
                'account': 'AccM',
                'started_at': '2026-12-31T08:50:00+08:00',
                'sent_count': 2,
                'total_count': 10,
                'window_constrained': True,
                'task': prev_task,
                'segment_progress': [
                    {'kind': 'window', 'count': 5, 'sent': 2, 'window': {'id': 'w1', 'start_time': '09:00', 'end_time': '11:00', 'count': 5}},
                    {'kind': 'window', 'count': 5, 'sent': 0, 'window': {'id': 'w2', 'start_time': '16:00', 'end_time': '18:00', 'count': 5}},
                ],
            }
            segs = messager._rebuild_resumable_segments(slot, prev_task, 8, now_dt, None)
            # 14:00 时 w1(09:00-11:00) 已结束应被跳过而不是滚向次日，仅保留 w2(16:00-18:00)
            self.assertEqual([s['window']['id'] for s in segs if s.get('kind') == 'window'], ['w2'])

            # 2) _save_state 合并 pending_deletes 保留较高重试进度
            disk_state = {
                'runs': {},
                'pending_deletes': [{
                    'id': 'pd-1', 'mid': '88', 'text': 'hi', 'account': 'AccM', 'chat': '-101',
                    'due_ts': 2000.0, 'attempts': 4, 'deferred_attempts': 2, 'last_attempt_ts': 1900.0,
                }],
            }
            st_file = messager._state_file(root)
            st_file.parent.mkdir(parents=True, exist_ok=True)
            st_file.write_text(json.dumps(disk_state, ensure_ascii=False), encoding='utf-8')
            svc._state['pending_deletes'] = [{
                'id': 'pd-1', 'mid': '88', 'text': 'hi', 'account': 'AccM', 'chat': '-101',
                'due_ts': 1500.0, 'attempts': 1, 'deferred_attempts': 0, 'last_attempt_ts': 1400.0,
            }]
            svc._save_state()
            saved = json.loads(st_file.read_text(encoding='utf-8'))
            self.assertEqual(saved['pending_deletes'][0]['attempts'], 4)
            self.assertEqual(saved['pending_deletes'][0]['deferred_attempts'], 2)
            self.assertEqual(saved['pending_deletes'][0]['due_ts'], 2000.0)

            # 3) 整套方案预约启用时 compute_upcoming_reservations 跳过子时段独立预约
            scheme_task = {
                'id': 't-res', 'name': '整套预约方案', 'account': 'AccM', 'chat': '-101',
                'windows_enabled': True,
                'windows': [{'id': 'w1', 'start_time': '15:00', 'end_time': '16:00', 'count': 3, 'schedule_mode': 'daily', 'daily_enabled': True}],
                'reservation': {'enabled': True, 'schedule_mode': 'daily', 'start_time': '18:00', 'end_time': '19:00', 'random_start': False},
            }
            upcoming = messager_schedule.compute_upcoming_reservations([scheme_task], now_dt=now_dt, cfg=cfg)
            self.assertEqual(len(upcoming), 1)
            self.assertEqual(upcoming[0]['kind'], 'scheme')

            # 4) cleanup_pending_deletes 兼容仅有 corpus_file 的任务
            cf_info = messager_corpus.save_corpus_txt_file('demo.txt', '语料行一\n语料行二\n'.encode('utf-8'), base_dir=root)
            svc.save_tasks([{
                'id': 't-cf', 'name': '纯语料方案', 'account': 'AccM', 'chat': '-101',
                'corpus_file': cf_info['entry']['id'], 'total_count': 2, 'batch_size': 2,
                'interval_min_seconds': 5, 'interval_max_seconds': 10,
            }], cfg)
            svc._state['pending_deletes'] = [{
                'id': 'pd-cf', 'mid': '99', 'text': '语料行一', 'account': 'AccM', 'chat': '-101',
                'task_id': 't-cf', 'due_ts': 100.0, 'attempts': 0,
            }]
            scheduled_coros = []
            class FakeLoop:
                def is_running(self): return True
                def call_soon_threadsafe(self, fn, *args):
                    fn(*args)
                def create_task(self, coro):
                    scheduled_coros.append(coro)
                    coro.close()
                    return object()
            try:
                res_cl = svc.cleanup_pending_deletes(cfg, FakeLoop())
                self.assertTrue(isinstance(res_cl, str) and bool(res_cl))
                self.assertEqual(len(scheduled_coros), 1)
            finally:
                for lk in list(getattr(svc, '_run_locks', {}).values()):
                    try:
                        lk.release()
                    except Exception:
                        pass

        # 5) updater.apply_update 在 cached_repo 不匹配时强制重检
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            updater._save_update_status({
                'latest_version': '9.9.9',
                'update_available': True,
                'mode': 'source',
                'target': updater.current_target(),
                'repo': 'other-owner/other-repo',
                'asset_name': 'demo.zip',
                'asset_url': 'https://example.invalid/demo.zip',
                'sha256_url': 'https://example.invalid/demo.zip.sha256',
            }, base_dir=root)
            rechecked = {'called': False}
            def _fake_check(*a, **kw):
                rechecked['called'] = True
                return {'current_version': '1.0.0', 'latest_version': '1.0.0', 'update_available': False, 'last_error': ''}
            with patch.object(updater, 'check_for_updates', side_effect=_fake_check):
                out = updater.apply_update(base_dir=root, app_dir=root, repo='demo-owner/demo-repo')
            self.assertTrue(rechecked['called'])
            self.assertTrue(out.get('ok'))
            self.assertFalse(out.get('updated'))

        # 6) migration: 父目录链 symlink 检查在 _prepare_export_config_and_images 中生效
        self.assertIn('_has_symlink_in_chain', migration._prepare_export_config_and_images.__code__.co_cellvars + migration._prepare_export_config_and_images.__code__.co_varnames)


class V1200StabilityAndInteractionTests(unittest.TestCase):
    def test_v1200_web_engine_anti_resend_float_mid_responsive_and_draft_conn(self):
        from unittest.mock import MagicMock
        # 1) _short_mid_float 正确折算带 2^32 偏移的超级群临时浮点 mid
        self.assertAlmostEqual(web_engine._short_mid_float('-1001', str(4294967296 + 42.5)), 42.5)
        self.assertAlmostEqual(web_engine._short_mid_float('-1001', '1234.25'), 1234.25)
        self.assertEqual(web_engine._short_mid_float('-1001', 'not-a-mid'), 0.0)

        # 2) _raise_if_unsent_restricted: _dispatch_attempted=True 时仅 send_error 允许 sent=False/uncertain=False
        eng = web_engine.WebEngine({'name': 'AntiResendAcc', 'groups': []}, {})
        eng._has_new_outgoing_since = AsyncMock(return_value=False)
        eng._clear_unsent_automation_text = AsyncMock()
        eng.detect_send_restriction = AsyncMock(return_value={'kind': 'slow_mode', 'reason': 'Slow mode enabled'})
        eng._dispatch_attempted = True
        with self.assertRaises(web_engine.ChatRestrictedError) as cm_slow:
            asyncio.run(eng._raise_if_unsent_restricted(10, 100.0))
        self.assertIsNone(getattr(cm_slow.exception, 'sent', 'missing'))
        self.assertTrue(getattr(cm_slow.exception, 'uncertain', False))

        eng.detect_send_restriction = AsyncMock(return_value={'kind': 'send_error', 'reason': '发送失败'})
        eng._dispatch_attempted = True
        with self.assertRaises(RuntimeError) as cm_err:
            asyncio.run(eng._raise_if_unsent_restricted(10, 100.0))
        self.assertIs(getattr(cm_err.exception, 'sent', 'missing'), False)
        self.assertIs(getattr(cm_err.exception, 'uncertain', 'missing'), False)

        # 3) probe_page_responsive 区分正常响应与假死超时页面
        eng_ok = web_engine.WebEngine({'name': 'RespOk', 'groups': []}, {})
        eng_ok.page = MagicMock()
        eng_ok.page.is_closed.return_value = False
        eng_ok.page.evaluate = AsyncMock(return_value=2)
        self.assertTrue(asyncio.run(eng_ok.probe_page_responsive(timeout=0.5)))

        async def _hang(*_a, **_kw):
            await asyncio.sleep(5)
        eng_hang = web_engine.WebEngine({'name': 'RespHang', 'groups': []}, {})
        eng_hang.page = MagicMock()
        eng_hang.page.is_closed.return_value = False
        eng_hang.page.evaluate = _hang
        self.assertFalse(asyncio.run(eng_hang.probe_page_responsive(timeout=0.1)))

        # 4) _restore_draft 检测到 Telegram 断连时（即使 navigator.onLine=True）保留备份并记录告警
        with tempfile.TemporaryDirectory() as tmp:
            backup = Path(tmp) / 'draft.json'
            backup.write_text('{"text":"保留草稿"}', encoding='utf-8')
            eng_d = web_engine.WebEngine({'name': 'DraftAcc', 'groups': []}, {})
            eng_d._expected_peer = '-1001'
            eng_d._expected_topic_id = ''
            eng_d.assert_destination = AsyncMock()
            eng_d.opened_chat_info = AsyncMock(return_value={'composer_peer': '-1001', 'topic_id': ''})
            fake_box = MagicMock()
            fake_box.evaluate = AsyncMock(return_value=None)
            eng_d._locate_active_composer = AsyncMock(return_value=fake_box)
            eng_d._focus_composer = AsyncMock()
            eng_d._composer_residue_info = AsyncMock(side_effect=[
                ('', '', False, False),
                ('保留草稿', '保留草稿', False, False),
            ])
            eng_d.page = MagicMock()
            eng_d.page.is_closed.return_value = False
            eng_d.page.evaluate = AsyncMock(return_value={'ready': False, 'online': True, 'status': 'connecting'})
            rec = {'peer': '-1001', 'topic_id': '', 'text': '保留草稿', 'html': '保留草稿', 'has_atoms': False}
            asyncio.run(eng_d._restore_draft(rec, backup))
            self.assertTrue(backup.exists())
            self.assertIn('离线或断连', eng_d.last_draft_warning or '')

    def test_v1200_runner_and_logic_preserve_prior_and_uncertain_recheck(self):
        # 1) sent=None 且有合法 boundary(peer + cutoff>0) 的待核对动作可通过 recheck_eligible 并由 _finalize_recheck_action 转正
        act_uncertain = {
            'ok': True,
            'method': 'text',
            'sent': None,
            'confirm': 'unconfirmed',
            'boundary': {'peer': '-1001', 'cutoff': 1000.0, 'seen': []},
        }
        self.assertTrue(logic.recheck_eligible({'date': '2026-12-31', 'confirm': 'unconfirmed', 'sent': None, 'actions': [act_uncertain]}))

        # 2) _account_has_same_day_fatal_error 识别 unconfirmed 动作 warning 中的冻结标记
        cfg_f = {'accounts': [{'name': 'FrozenWarnAcc', 'enabled': True, 'groups': [
            {'chat': '-1001', 'enabled': True},
            {'chat': '-1002', 'enabled': True},
        ]}]}
        st_f = {'_last': {'FrozenWarnAcc': {
            '-1001': {
                'date': '2026-12-31', 'confirm': 'unconfirmed', 'sent': True,
                'actions': [{'confirm': 'unconfirmed', 'sent': True, 'warning': '账号已被冻结，已停止后续发送'}],
            },
            '-1002': {'date': '2026-12-31', 'confirm': 'unconfirmed', 'sent': True, 'actions': [{'confirm': 'unconfirmed', 'sent': True, 'boundary': {'peer': '-1002', 'cutoff': 100.0}}]},
        }}}
        self.assertEqual(logic.collect_recheck_targets(cfg_f, st_f, '2026-12-31'), {})

        # 3) _store(..., preserve_prior_mark=True) 在 0 发送失败时保留当日原本已成功的签到标记（mark_date=today 而非 False）
        st_keep = {'_last': {'AccK': {'-1001': {'date': '2026-12-31', 'confirm': 'success', 'sent': True, 'done': True, 'replies': ['已成功']}}}}
        with patch.object(runner, 'record_last') as m_rec, \
             patch.object(runner, 'append_history'):
            runner._store(
                st_keep, 'AccK', {'chat': '-1001', 'title': 'G1'},
                {'chat': '-1001', 'name': 'G1', 'date': '2026-12-31', 'confirm': 'failed', 'sent': False, 'error': '打开群超时'},
                '2026-12-31',
                preserve_prior_mark=True,
            )
            self.assertTrue(m_rec.called)
            self.assertEqual(m_rec.call_args.kwargs.get('mark_date'), '2026-12-31')
        with patch.object(runner, 'record_last') as m_rec2, \
             patch.object(runner, 'append_history'):
            runner._store(
                st_keep, 'AccK', {'chat': '-1001', 'title': 'G1'},
                {'chat': '-1001', 'name': 'G1', 'date': '2026-12-31', 'confirm': 'failed', 'sent': False, 'error': '打开群超时'},
                '2026-12-31',
                preserve_prior_mark=False,
            )
            self.assertIs(m_rec2.call_args.kwargs.get('mark_date'), False)

    def test_v1200_proxy_locks_and_log_exc_redaction(self):
        import logging
        from unittest.mock import MagicMock
        from core import log as core_log, proxy

        # 1) prefer_socks5=True 将 socks4 升级为 socks5 且不再附带 socks4:// 降级候选
        cands = proxy._normalize_candidate_urls('socks4://127.0.0.1:7890', prefer_socks5=True)
        self.assertEqual(cands, ['socks5://127.0.0.1:7890'])

        # 2) HTTP 探活拒放行 404/403（仅 200 <= code < 400 视作可达）
        import urllib.error
        fake_opener = MagicMock()
        fake_opener.open.side_effect = urllib.error.HTTPError('https://api.github.com/', 404, 'Not Found', {}, None)
        with patch.object(proxy, 'build_opener_for_proxy', return_value=fake_opener):
            ok_404, _ms, detail_404 = proxy._probe_http_endpoint_with_context('https://api.github.com/', proxy_url=None, timeout=1.0, verify_telegram_body=False)
            self.assertFalse(ok_404)
            self.assertIn('404', detail_404)

        # 3) Windows FileLock 在打开阶段遇共享冲突(winerror=32)时重试并在超时后抛 LockBusyError
        if os.name == 'nt':
            with tempfile.TemporaryDirectory() as tmp:
                lk = locks.FileLock(Path(tmp) / 'busy.lock')
                err32 = PermissionError(13, 'sharing violation')
                err32.winerror = 32
                with patch.object(Path, 'open', side_effect=err32):
                    with self.assertRaises(locks.LockBusyError):
                        lk.acquire(timeout=0.05, poll_interval=0.01)

        # 4) _ProxyRedactFormatter / _ProxyRedactFilter 同时脱敏异常堆栈中的代理密码
        fmt = core_log._ProxyRedactFormatter('%(levelname)s %(message)s')
        filt = core_log._ProxyRedactFilter()
        try:
            raise RuntimeError('connect http://alice:supersecret99@127.0.0.1:7890 failed')
        except RuntimeError:
            rec = logging.LogRecord('test', logging.ERROR, __file__, 1, 'fail http://alice:supersecret99@127.0.0.1:7890', (), sys.exc_info())
        filt.filter(rec)
        formatted = fmt.format(rec)
        self.assertNotIn('supersecret99', formatted)
        self.assertIn('***', formatted)

    def test_v1200_messager_corpus_and_schedule_guards(self):
        from unittest.mock import MagicMock
        from core import messager, messager_corpus

        # 1) _rebuild_resumable_segments 不将已过期子时段配额回灌到 immediate 段
        tz = ZoneInfo('Asia/Hong_Kong')
        now_dt = datetime(2026, 12, 31, 14, 0, tzinfo=tz)
        task = {
            'id': 't-exp', 'name': '双段过期', 'account': 'AccM', 'chat': '-101',
            'messages': ['一', '二'], 'windows_enabled': True, 'total_count': 10, 'batch_size': 5,
            'interval_min_seconds': 5, 'interval_max_seconds': 10,
            'windows': [
                {'id': 'w1', 'start_time': '09:00', 'end_time': '11:00', 'count': 5},
                {'id': 'w2', 'start_time': '16:00', 'end_time': '18:00', 'count': 5},
            ],
        }
        slot = {
            'run_id': 'r-exp', 'account': 'AccM', 'started_at': '2026-12-31T08:50:00+08:00',
            'sent_count': 2, 'total_count': 10, 'window_constrained': True, 'task': task,
            'segment_progress': [
                {'kind': 'window', 'count': 5, 'sent': 2, 'window': {'id': 'w1', 'start_time': '09:00', 'end_time': '11:00', 'count': 5}},
                {'kind': 'window', 'count': 5, 'sent': 0, 'window': {'id': 'w2', 'start_time': '16:00', 'end_time': '18:00', 'count': 5}},
            ],
        }
        segs = messager._rebuild_resumable_segments(slot, task, 8, now_dt, None)
        self.assertFalse(any(s.get('kind') == 'immediate' for s in segs), segs)
        self.assertEqual(sum(int(s.get('count') or 0) for s in segs), 5)

        # 2) validate_messager_task 默认校验整套方案预约与每日签到 ±30 分钟冲突，allow_scheme_checkin_gap=True 放行
        cfg = {
            'accounts': [{'name': 'AccM', 'groups': [{'chat': '-101', 'title': 'G', 'message': 'hi'}]}],
            'schedule': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong'},
        }
        conflict_task = {
            'id': 't-gap', 'name': '冲突方案', 'account': 'AccM', 'chat': '-101',
            'messages': ['hello'], 'total_count': 2, 'batch_size': 2,
            'interval_min_seconds': 5, 'interval_max_seconds': 10,
            'reservation': {'enabled': True, 'schedule_mode': 'daily', 'start_time': '09:10', 'end_time': '09:30', 'random_start': False},
        }
        with self.assertRaises(ValueError):
            messager.validate_messager_task(conflict_task, cfg)
        ok_task, _warns = messager.validate_messager_task(conflict_task, cfg, allow_scheme_checkin_gap=True)
        self.assertEqual(ok_task['id'], 't-gap')

        # 3) save_tasks 自动固化 once 单次方案的 once_anchor_date
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = messager.MessagerService(lambda: cfg, lambda: False, base_dir=root)
            once_task = {
                'id': 't-once', 'name': '单次预约', 'account': 'AccM', 'chat': '-101',
                'messages': ['hello'], 'total_count': 2, 'batch_size': 2,
                'interval_min_seconds': 5, 'interval_max_seconds': 10,
                'reservation': {'enabled': True, 'schedule_mode': 'once', 'start_time': '22:00', 'end_time': '22:30', 'random_start': False},
            }
            saved_res = svc.save_tasks([once_task], cfg)
            saved_list = saved_res['tasks'] if isinstance(saved_res, dict) else saved_res
            self.assertRegex(str(saved_list[0]['reservation'].get('once_anchor_date') or ''), r'^\d{4}-\d{2}-\d{2}$')

            # 4) UTF-16 LE BOM 语料正常解码，含 NUL 字节的损坏文本被拒绝
            raw_u16 = '第一句\r\n第二句\r\n'.encode('utf-16')
            self.assertIn('第一句', messager_corpus._decode_txt_bytes(raw_u16))
            with self.assertRaises(ValueError):
                messager_corpus.save_corpus_txt_file('bad.txt', b'abc\x00def', base_dir=root)

            # 5) stop() 兜底清理已结束/僵死 Task 的活跃槽位
            done_future = MagicMock()
            done_future.done.return_value = True
            svc._state.setdefault('runs', {})['AccM'] = {
                'run_id': 'r-stale', 'account': 'AccM', 'status': 'running',
                'sent_count': 0, 'total_count': 2, 'task': once_task, 'logs': [],
            }
            ctx_m = svc._ctx_for('AccM')
            ctx_m['task'] = done_future
            ctx_m['sending_now'] = False
            stop_out = svc.stop(account='AccM')
            self.assertFalse(stop_out['active'])
            self.assertEqual(svc._state['runs']['AccM']['status'], 'stopped')

    def test_v1200_gui_updater_and_migration_fixes(self):
        from core import migration, updater

        c = gui.app.test_client()
        # 1) 畸形 config.yaml（groups 非列表、share_group 非字符串）不致 /api/status 500
        malformed_cfg = {'accounts': [{'name': 'BadAcc', 'groups': 'not-a-list'}, {'name': 'BadAcc2', 'groups': [{'chat': '-101', 'share_group': 12345}]}]}
        with patch.object(gui, 'read_cfg', return_value=malformed_cfg), \
             patch.object(gui, 'validate_config', return_value=None), \
             patch.object(gui, '_fast_load_state', return_value={}):
            r_st = c.get('/api/status')
            self.assertEqual(r_st.status_code, 200)

        # 2) /api/config 剥离 _effective_low_resource_mode 只读派生键
        saved_holder = {}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text('accounts: []\n', encoding='utf-8')
            with patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', cfg_path), \
                 patch.object(config, 'CONFIG_PATH', cfg_path), \
                 patch.object(gui, 'save_config', side_effect=lambda obj: saved_holder.update(copy.deepcopy(obj))):
                rev0 = gui.revision(gui.read_cfg())
                r_save = c.post('/api/config', json={
                    'cfg': {'accounts': [], '_effective_low_resource_mode': True},
                    'revision': rev0,
                })
            self.assertEqual(r_save.status_code, 200)
            self.assertNotIn('_effective_low_resource_mode', saved_holder)

        # 3) _allowed_origins 区分 http/https 协议
        with gui.app.test_request_context('/api/config', base_url='http://127.0.0.1:8577'):
            with patch.object(gui, 'read_cfg', return_value={'accounts': [], 'gui_public_url': 'https://demo.example.invalid/m'}):
                origins = gui._allowed_origins()
            self.assertIn(('http', '127.0.0.1:8577'), origins)
            self.assertIn(('https', 'demo.example.invalid'), origins)
            self.assertNotIn(('http', 'demo.example.invalid'), origins)

        # 4) updater._refresh_swap_plan_parent_pid(..., relaunch=True) 刷新 relaunch_cmd 与 show_console
        with tempfile.TemporaryDirectory() as tmp:
            plan_p = Path(tmp) / 'swap-plan.json'
            plan_p.write_text(json.dumps({'parent_pid': 1, 'relaunch_cmd': ['old.exe', '--update'], 'show_console': True}), encoding='utf-8')
            updater._refresh_swap_plan_parent_pid(plan_p, parent_pid=4321, relaunch=True)
            updated_plan = json.loads(plan_p.read_text(encoding='utf-8'))
            self.assertEqual(updated_plan['parent_pid'], 4321)
            self.assertNotEqual(updated_plan['relaunch_cmd'], ['old.exe', '--update'])
            self.assertIn('show_console', updated_plan)

        # 5) migration.build_cloud_ready_package_async(--with-browser) 无内核抛 FileNotFoundError；仅 headless_shell 时批处理用 --only-shell
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'portable'
            app_dir.mkdir()
            (app_dir / 'telegram-checkin.exe').write_bytes(b'MZ')
            (app_dir / 'VERSION').write_text('1.20.0', encoding='utf-8')
            (root / 'config.yaml').write_text('accounts: []\n', encoding='utf-8')
            with patch.object(migration, 'detect_installed_browsers', return_value={'full_chromium': None, 'headless_shell': None}):
                with self.assertRaises(FileNotFoundError):
                    asyncio.run(migration.build_cloud_ready_package_async(root / 'out.zip', app_dir=app_dir, base_dir=root, include_browser=True))

            hs_exe = root / 'data' / 'browsers' / 'chromium_headless_shell-1234' / 'chrome-win' / 'headless_shell.exe'
            hs_exe.parent.mkdir(parents=True)
            hs_exe.write_bytes(b'MZ')
            with patch.object(migration, 'detect_installed_browsers', return_value={'full_chromium': None, 'headless_shell': str(hs_exe)}):
                res_pkg = asyncio.run(migration.build_cloud_ready_package_async(root / 'out_hs.zip', app_dir=app_dir, base_dir=root, include_browser=True))
            self.assertTrue(res_pkg['ok'])
            import zipfile
            with zipfile.ZipFile(root / 'out_hs.zip') as zf:
                bat_text = zf.read('TelegramCheckin/Start-GUI.bat').decode('utf-8', errors='replace')
            self.assertIn('--only-shell', bat_text)


if __name__ == '__main__':
    unittest.main()
