"""Comprehensive tests for Ed25519 offline/hybrid messager authorization and anti-bypass guardrails."""
import asyncio
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import app as app_mod
import gui
from core import config, ed25519, history as history_mod, log as log_mod, messager, messager_auth, migration, runner, state
from tests import auth_helpers
from tools import messager_license

ROOT = Path(__file__).resolve().parents[1]


class Ed25519AndTokenTests(unittest.TestCase):
    def test_rfc8032_section7_1_vectors_and_malleability_rejection(self):
        # RFC 8032 Section 7.1 TEST 1, TEST 2, TEST 3
        vectors = [
            (
                '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60',
                'd75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a',
                '',
                'e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155'
                '5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b',
            ),
            (
                '4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb',
                '3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c',
                '72',
                '92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da'
                '085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00',
            ),
            (
                'c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7',
                'fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025',
                'af82',
                '6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac'
                '18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a',
            ),
        ]
        for idx, (sk_hex, pk_hex, msg_hex, sig_hex) in enumerate(vectors, start=1):
            with self.subTest(vector=idx):
                sk = bytes.fromhex(sk_hex)
                pk = bytes.fromhex(pk_hex)
                msg = bytes.fromhex(msg_hex)
                expected_sig = bytes.fromhex(sig_hex)
                self.assertEqual(ed25519.public_key_from_seed(sk), pk)
                actual_sig = ed25519.sign(sk, msg)
                self.assertEqual(actual_sig, expected_sig)
                self.assertTrue(ed25519.verify(pk, msg, expected_sig))
                # Tamper message -> reject
                self.assertFalse(ed25519.verify(pk, msg + b'\x00', expected_sig))
                # Tamper signature R -> reject
                bad_sig = bytes([expected_sig[0] ^ 0x01]) + expected_sig[1:]
                self.assertFalse(ed25519.verify(pk, msg, bad_sig))
                # Malleability test: S + L (< 2^255) satisfies R + S*B but MUST be rejected because S >= L
                s_val = int.from_bytes(expected_sig[32:], 'little') + ed25519._L
                malleable_sig = expected_sig[:32] + s_val.to_bytes(32, 'little')
                self.assertFalse(ed25519.verify(pk, msg, malleable_sig))

        # Generated random keypair roundtrip
        seed, pub = ed25519.generate_keypair()
        sig = ed25519.sign(seed, b'telegram-checkin-keypair-roundtrip')
        self.assertTrue(ed25519.verify(pub, b'telegram-checkin-keypair-roundtrip', sig))
        self.assertFalse(ed25519.verify(pub[:31], b'telegram-checkin-keypair-roundtrip', sig))
        self.assertFalse(ed25519.verify(pub, b'telegram-checkin-keypair-roundtrip', sig[:63]))

    def test_tcml1_parse_verify_key_rotation_and_schema_validation(self):
        with auth_helpers.public_key_patcher():
            t1 = auth_helpers.make_test_token(
                ['711111111', '722222222'],
                kid=auth_helpers.TEST_KID,
                seed=auth_helpers.TEST_SEED,
                jti='lic_01',
                iat=1700000000,
                nbf=1700000000,
                exp=1800000000,
                note='dual-uid',
            )
            p1 = messager_auth.parse_and_verify_token(t1)
            self.assertEqual(p1['jti'], 'lic_01')
            self.assertEqual(p1['uids'], ['711111111', '722222222'])
            self.assertFalse(p1['permanent'])
            self.assertEqual(p1['note'], 'dual-uid')

            # Key rotation key2 (permanent token exp=0)
            t2 = auth_helpers.make_test_token(
                '733333333',
                kid=auth_helpers.TEST_KID_2,
                seed=auth_helpers.TEST_SEED_2,
                jti='lic_02',
                iat=1700000000,
                exp=0,
            )
            p2 = messager_auth.parse_and_verify_token(t2)
            self.assertTrue(p2['permanent'])
            self.assertEqual(p2['kid'], auth_helpers.TEST_KID_2)

            # Tamper payload byte -> signature rejection
            parts = t1.split('.')
            tampered_payload = ed25519.b64u_encode(
                messager_auth.canonical_json_bytes({
                    'v': 1, 'kid': auth_helpers.TEST_KID, 'jti': 'lic_01',
                    'scope': ['messager'], 'uids': ['799999999'], 'iat': 1700000000, 'nbf': 1700000000, 'exp': 1800000000,
                })
            )
            with self.assertRaisesRegex(ValueError, '签名无效'):
                messager_auth.parse_and_verify_token(f'{parts[0]}.{tampered_payload}.{parts[2]}')

            # Bad cases: wrong scope, wrong prefix, exp <= nbf, unknown kid, oversized
            bad_scope = auth_helpers.make_test_token('711111111', scope=('other',), jti='badscope')
            with self.assertRaisesRegex(ValueError, 'scope=messager'):
                messager_auth.parse_and_verify_token(bad_scope)
            bad_exp = auth_helpers.make_test_token('711111111', nbf=2000, exp=2000, iat=1000, jti='badexp')
            with self.assertRaisesRegex(ValueError, '不能早于生效时间'):
                messager_auth.parse_and_verify_token(bad_exp)
            bad_kid = auth_helpers.make_test_token('711111111', kid='unknown-k9', jti='badkid')
            with self.assertRaisesRegex(ValueError, '未知的授权签名公钥'):
                messager_auth.parse_and_verify_token(bad_kid)
            with self.assertRaisesRegex(ValueError, '格式无效'):
                messager_auth.parse_and_verify_token('MIT.abc.def')
            with self.assertRaisesRegex(ValueError, '超出上限'):
                messager_auth.parse_and_verify_token('TCML1.' + ('A' * messager_auth.MAX_TOKEN_LENGTH) + '.B')


class MessagerAuthServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='auth-svc-')
        self.root = Path(self._tmp.name)
        (self.root / 'data' / 'web_profiles').mkdir(parents=True)
        self.pk_patch = auth_helpers.public_key_patcher()
        self.pk_patch.start()
        self.clock = [1_750_000_000]
        self.svc = messager_auth.MessagerAuthService(
            base_dir=self.root,
            wall_ts=lambda: self.clock[0],
            sync_enabled=True,
        )

    def tearDown(self):
        self.pk_patch.stop()
        self._tmp.cleanup()

    def test_o1_file_sig_cache_performance_and_bak_recovery(self):
        tok = auth_helpers.make_test_token(
            ['711111111'],
            jti='perf_01',
            iat=self.clock[0] - 10,
            exp=self.clock[0] + 86400,
        )
        imp = self.svc.import_tokens(tok)
        self.assertEqual(imp['imported_count'], 1)
        messager_auth.write_account_uid_cache('TesterA', '711111111', source='test', base_dir=self.root)

        # Warm once so _lic_cache and _uid_caches hold steady signatures
        self.assertTrue(self.svc.verify_uid('711111111')['authorized'])
        self.assertTrue(self.svc.check_account_prelaunch('TesterA')['authorized'])

        t0 = time.perf_counter()
        with patch.object(messager_auth, 'verify', wraps=messager_auth.verify) as mock_verify:
            for _ in range(1000):
                self.assertTrue(self.svc.verify_uid('711111111')['authorized'])
                self.assertTrue(self.svc.check_account_prelaunch('TesterA')['authorized'])
        elapsed = time.perf_counter() - t0
        self.assertEqual(mock_verify.call_count, 0)
        self.assertLess(elapsed, 5.0, f'1000x cached auth checks took {elapsed:.3f}s')

        # Primary messager-license.json corruption cleanly falls back to .bak
        lic_path = self.root / 'data' / 'messager-license.json'
        lic_path.write_text('{corrupted-json', encoding='utf-8')
        fresh_svc = messager_auth.MessagerAuthService(base_dir=self.root, wall_ts=lambda: self.clock[0])
        self.assertTrue(fresh_svc.verify_uid('711111111')['authorized'])

        # Both primary + .bak corrupted -> fails closed & flags corrupted_license_file without raising
        lic_path.with_suffix('.json.bak').write_text('{still-bad', encoding='utf-8')
        corrupt_svc = messager_auth.MessagerAuthService(base_dir=self.root, wall_ts=lambda: self.clock[0])
        summary = corrupt_svc.get_status_summary({'accounts': [{'name': 'TesterA'}]})
        self.assertTrue(summary['corrupted_license_file'])
        self.assertFalse(summary['accounts']['TesterA']['authorized'])

    def test_clock_rollback_protection_prevents_backdating_expiry(self):
        exp_ts = self.clock[0] + 5000
        tok = auth_helpers.make_test_token(
            ['711111111'],
            jti='roll_01',
            iat=self.clock[0] - 100,
            exp=exp_ts,
        )
        self.svc.import_tokens(tok)
        self.assertTrue(self.svc.verify_uid('711111111')['authorized'])

        # Advance wall clock past expiry + rollback tolerance (persist high-water mark)
        self.clock[0] = exp_ts + 4000
        self.assertFalse(self.svc.verify_uid('711111111')['authorized'])

        # Roll wall clock back far before expiration -> monotonic guard still enforces expiration
        self.clock[0] = exp_ts - 3600
        ver = self.svc.verify_uid('711111111')
        self.assertFalse(ver['authorized'])
        self.assertEqual(ver['status'], 'expired')
        self.assertIn('时间回拨', ver['reason'])
        summary = self.svc.get_status_summary({'accounts': [{'name': 'TesterA'}]})
        self.assertTrue(summary['clock_rollback_detected'])

    def test_hybrid_revocation_http_sync_etag_replay_and_fail_open(self):
        tok_jti = auth_helpers.make_test_token(['711111111'], jti='rev_by_jti', iat=self.clock[0] - 100)
        tok_uid = auth_helpers.make_test_token(['722222222'], jti='rev_by_uid', iat=self.clock[0] - 100)
        self.svc.import_tokens(f'{tok_jti}\n{tok_uid}')
        self.assertTrue(self.svc.verify_uid('711111111')['authorized'])
        self.assertTrue(self.svc.verify_uid('722222222')['authorized'])

        rev_seq2 = auth_helpers.make_test_revocation(
            seq=2,
            revoked_jti=['rev_by_jti'],
            revoked_uids=['722222222'],
            issued_at=self.clock[0],
        )
        rev_seq1 = auth_helpers.make_test_revocation(
            seq=1,
            revoked_jti=[],
            revoked_uids=[],
            issued_at=self.clock[0],
        )
        state_box = {'mode': 'seq2', 'requests': []}

        class _RevHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                state_box['requests'].append(self.headers.get('If-None-Match', ''))
                if state_box['mode'] == '500':
                    self.send_response(500)
                    self.end_headers()
                    return
                if state_box['mode'] == 'etag' and self.headers.get('If-None-Match') == '"etag-seq-2"':
                    self.send_response(304)
                    self.send_header('Date', 'Tue, 15 Dec 2026 12:00:00 GMT')
                    self.end_headers()
                    return
                payload = rev_seq1 if state_box['mode'] == 'seq1_replay' else rev_seq2
                body = json.dumps(payload).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('ETag', '"etag-seq-2"')
                self.send_header('Date', 'Tue, 15 Dec 2026 11:00:00 GMT')
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), _RevHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            cfg = {'messager_auth_revocation_url': f'http://127.0.0.1:{server.server_port}/rev.json'}

            # 1) Sync seq=2 succeeds and revokes both JTI and UID hash
            r1 = self.svc.sync_revocation(cfg, force=True)
            self.assertTrue(r1['ok'])
            self.assertTrue(r1['updated'])
            self.assertEqual(r1['seq'], 2)
            v1 = self.svc.verify_uid('711111111')
            v2 = self.svc.verify_uid('722222222')
            self.assertEqual((v1['authorized'], v1['status']), (False, 'revoked'))
            self.assertEqual((v2['authorized'], v2['status']), (False, 'revoked'))

            # 2) HTTP 304 Not Modified preserves cached revocation state and ETag optimization
            state_box['mode'] = 'etag'
            r2 = self.svc.sync_revocation(cfg, force=True)
            self.assertTrue(r2['ok'])
            self.assertTrue(r2['not_modified'])
            self.assertEqual(state_box['requests'][-1], '"etag-seq-2"')

            # 3) Downgrade / replay seq=1 < prev_seq=2 is rejected
            state_box['mode'] = 'seq1_replay'
            r3 = self.svc.sync_revocation(cfg, force=True)
            self.assertFalse(r3['ok'])
            self.assertIn('回退', r3['error'])
            self.assertEqual(self.svc.verify_uid('711111111')['status'], 'revoked')

            # 4) Transient 500 error fails open while keeping valid tokens working
            tok_ok = auth_helpers.make_test_token(['744444444'], jti='still_valid', iat=self.clock[0])
            self.svc.import_tokens(tok_ok)
            state_box['mode'] = '500'
            r4 = self.svc.sync_revocation(cfg, force=True)
            self.assertFalse(r4['ok'])
            self.assertTrue(self.svc.verify_uid('744444444')['authorized'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_extract_uid_from_local_storage_and_uid_cache_hygiene(self):
        # 1) Direct user_auth extraction
        uid1, src1 = messager_auth.extract_uid_from_local_storage({'user_auth': json.dumps({'id': 712345678, 'dcID': 5})})
        self.assertEqual(uid1, '712345678')
        self.assertEqual(src1, 'localStorage:user_auth')

        # 2) Multiple slots resolved by account_num + user_auth disambiguation
        uid2, src2 = messager_auth.extract_uid_from_local_storage({
            'account1': json.dumps({'userId': 711111111}),
            'account2': json.dumps({'userId': 722222222}),
            'account_num': '2',
        })
        self.assertEqual(uid2, '722222222')
        self.assertEqual(src2, 'localStorage:account_num')

        # 3) Conflicting multi-slot without active selector -> ambiguous
        uid3, src3 = messager_auth.extract_uid_from_local_storage({
            'account1': json.dumps({'userId': 711111111}),
            'account2': json.dumps({'userId': 722222222}),
        })
        self.assertEqual((uid3, src3), ('', 'ambiguous'))

        # 4) Cache roundtrip and clear
        messager_auth.write_account_uid_cache('TesterA', '712345678', source='test', base_dir=self.root)
        self.assertEqual(messager_auth.read_account_uid_cache('TesterA', base_dir=self.root)['uid'], '712345678')
        messager_auth.clear_account_uid_cache('TesterA', base_dir=self.root)
        self.assertIsNone(messager_auth.read_account_uid_cache('TesterA', base_dir=self.root))


class _AuthFakeEngine:
    def __init__(self, script):
        self.script = script
        self.last_sent_mids = set()
        self.last_draft_warning = None

    async def launch(self):
        self.script['events'].append('launch')

    async def ensure_login(self):
        self.script['events'].append('ensure_login')

    async def resolve_self_user_id(self, *, persist=True, retries=3):
        vals = self.script.get('resolve_uid_seq')
        uid = vals.pop(0) if vals else self.script.get('runtime_uid')
        if persist and uid:
            pass
        return uid

    async def open_chat(self, *args, **kwargs):
        self.script['events'].append('open_chat')

    async def snapshot_incoming(self, *args, **kwargs):
        return []

    def preserve_draft(self):
        class _Ctx:
            async def __aenter__(_s): return None
            async def __aexit__(_s, *a): return False
        return _Ctx()

    async def send_text(self, text):
        self.script['sent'].append(text)
        mid = str(900 + len(self.script['sent']))
        self.last_sent_mids.add(mid)
        cb = self.script.get('on_after_send')
        if cb:
            cb(len(self.script['sent']), mid)

    async def delete_own_message(self, mid, expected_text, *, sent_ts=None, allow_hash_jump=True):
        self.script.setdefault('deleted', []).append(str(mid))
        return {'ok': True, 'status': 'deleted', 'reason': ''}

    async def close(self):
        self.script['events'].append('close')


class MessagerAuthEnforcementAndApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='auth-enforce-')
        self.root = Path(self._tmp.name)
        (self.root / 'data' / 'locks').mkdir(parents=True)
        (self.root / 'data' / 'web_profiles').mkdir(parents=True)
        (self.root / 'history').mkdir()
        (self.root / 'logs').mkdir()
        self.cfg = {
            'schedule': {'enabled': False, 'time': '09:00', 'timezone': 'Asia/Hong_Kong'},
            'accounts': [
                {'name': 'AuthAcc', 'groups': [{'chat': '-100101', 'title': '群一', 'method': 'text', 'message': '签到'}]},
                {'name': 'NoAuthAcc', 'groups': [{'chat': '-100201', 'title': '群二', 'method': 'text', 'message': '签到'}]},
            ],
        }
        self.pk_patch = auth_helpers.public_key_patcher()
        self.script = {'sent': [], 'events': [], 'deleted': [], 'runtime_uid': '711111111'}
        self.loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._loop_thread.start()
        self.svc = messager.MessagerService(
            gui.read_cfg,
            lambda: bool(gui.BOT.get('busy')),
            base_dir=self.root,
            engine_factory=lambda acc, cfg: _AuthFakeEngine(self.script),
            sleep_fn=lambda _: asyncio.sleep(0),
            post_send_settle=0.0,
            pre_send_settle=(0.0, 0.0),
        )
        self.patchers = [
            self.pk_patch,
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

    def _task(self, **kw):
        return {
            'id': kw.get('id', 't1'),
            'name': kw.get('name', '测试方案'),
            'account': kw.get('account', 'AuthAcc'),
            'chat': kw.get('chat', '-100101'),
            'messages': kw.get('messages', ['测试一句', '测试二句']),
            'order': 'sequential',
            'total_count': kw.get('total_count', 2),
            'interval_min_seconds': 3,
            'interval_max_seconds': 5,
            'batch_size': kw.get('batch_size', 2),
            'delete_after_enabled': kw.get('delete_after_enabled', False),
            'delete_after_seconds': kw.get('delete_after_seconds', 5),
            'join_checkin': kw.get('join_checkin', False),
        }

    async def test_all_messager_entrypoints_block_unauthorized_while_checkin_stays_free(self):
        # 1) Save manual presets and cancel/manual reservation stay permitted
        self.svc.save_tasks([self._task(id='noauth-t', account='NoAuthAcc', chat='-100201', join_checkin=True)], self.cfg)
        manual_res = self.svc.reserve_preset('noauth-t', self.cfg, schedule_mode='manual')
        self.assertFalse(manual_res['reserved_task']['reservation']['enabled'])

        # 2) Non-manual reservation, direct start, HTTP start/reserve/linked reject with 403 MessagerAuthError
        with self.assertRaises(messager.MessagerAuthError):
            self.svc.reserve_preset('noauth-t', self.cfg, start_time='20:00', end_time='20:15', schedule_mode='daily')
        with self.assertRaises(messager.MessagerAuthError):
            self.svc.start(self._task(account='NoAuthAcc', chat='-100201'), self.cfg, self.loop, visible_ok=False)

        r_start = self.client.post('/api/messager/start', json=self._task(account='NoAuthAcc', chat='-100201'))
        self.assertEqual(r_start.status_code, 403)
        self.assertEqual(r_start.get_json()['auth_code'], 'no_license')
        r_resv = self.client.post('/api/messager/reserve', json={
            'preset_id': 'noauth-t', 'schedule_mode': 'daily', 'start_time': '20:00', 'end_time': '20:15',
        })
        self.assertEqual(r_resv.status_code, 403)
        r_lnk = self.client.post('/api/messager/run_checkin_linked', json={'account': 'NoAuthAcc'})
        self.assertEqual(r_lnk.status_code, 403)

        # 3) Check-in round remains completely unblocked even with corrupted license file & zero licenses
        (self.root / 'data' / 'messager-license.json').write_text('{corrupt', encoding='utf-8')
        called_checkin = []

        async def fake_worker(acc, cfg_obj, st, today, *a, **kw):
            called_checkin.append(acc['name'])
            return {}

        with (
            patch.object(runner, 'load_state', return_value={}),
            patch.object(runner, 'save_capture'),
            patch.object(runner, '_web_account_worker', side_effect=fake_worker),
        ):
            await runner.run_web_round(self.cfg, {})
        self.assertEqual(called_checkin, ['AuthAcc', 'NoAuthAcc'])

        # 4) Authorize AuthAcc only -> with NoAuthAcc UID cached (unauthorized), enqueue_checkin_tasks skips it cleanly
        (self.root / 'data' / 'messager-license.json').unlink()
        auth_helpers.grant_test_messager_auth(self.root, ['AuthAcc'], uid_map={'AuthAcc': '711111111'})
        messager_auth.write_account_uid_cache('NoAuthAcc', '722222222', source='test_fixture', base_dir=self.root)
        self.svc.save_tasks([
            self._task(id='auth-lnk', account='AuthAcc', chat='-100101', join_checkin=True, total_count=1),
            self._task(id='noauth-lnk', account='NoAuthAcc', chat='-100201', join_checkin=True, total_count=1),
        ], self.cfg)
        enq = self.svc.enqueue_checkin_tasks(self.cfg, self.loop, visible_ok=False, triggered_by_checkin=True)
        self.assertEqual(enq['task_ids'], ['auth-lnk'])
        self.assertEqual(enq['auth_skipped'], 1)
        self.assertTrue(any('722222222' in msg or '尚未获得自动发言授权' in msg for msg in enq['auth_skipped_reasons']))
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self.svc.wait_all_done(), self.loop))
        self.assertEqual(self.script['sent'], ['测试一句'])

        # 5) Even when NoAuthAcc has no .uid.json (deferred_to_runtime at Gate A), Gate B blocks with 0 sends & caches real UID
        messager_auth.clear_account_uid_cache('NoAuthAcc', base_dir=self.root)
        self.svc.auth_service.invalidate_uid_cache('NoAuthAcc')
        self.script['sent'].clear()
        self.script['events'].clear()
        self.script['runtime_uid'] = '788888888'
        await asyncio.wrap_future(
            asyncio.run_coroutine_threadsafe(
                self._run_once_on_svc_loop(self._task(account='NoAuthAcc', chat='-100201', total_count=1)),
                self.loop,
            )
        )
        self.assertEqual(self.script['sent'], [])
        self.assertEqual(messager_auth.read_account_uid_cache('NoAuthAcc', base_dir=self.root)['uid'], '788888888')

    def _slot_for(self, account):
        top = self.svc.summary(self.cfg)
        for slot in (top.get('runs') or []):
            if isinstance(slot, dict) and slot.get('account') == account:
                return slot
        return top

    async def test_gate_b_spoofed_uid_cache_and_unreadable_uid_block_before_opening_chat(self):
        # Spoof AuthAcc .uid.json to an authorized UID while runtime engine truthfully reports unauthorized UID
        auth_helpers.grant_test_messager_auth(self.root, ['AuthAcc'], uid_map={'AuthAcc': '711111111'})
        self.script['runtime_uid'] = '799999999'
        fut = asyncio.run_coroutine_threadsafe(
            self._run_once_on_svc_loop(self._task(account='AuthAcc', chat='-100101', total_count=1)),
            self.loop,
        )
        await asyncio.wrap_future(fut)
        snap = self._slot_for('AuthAcc')
        self.assertEqual(snap['status'], 'failed')
        self.assertFalse(snap.get('recoverable_failure'))
        self.assertIn('尚未获得自动发言授权', snap['stop_reason'])
        self.assertEqual(self.script['sent'], [])
        self.assertNotIn('open_chat', self.script['events'])
        # Cache was overwritten with the real runtime UID 799999999 (closing loophole)
        self.assertEqual(messager_auth.read_account_uid_cache('AuthAcc', base_dir=self.root)['uid'], '799999999')

        # Slow DOM returning None must fail closed without sending
        auth_helpers.grant_test_messager_auth(self.root, ['AuthAcc'], uid_map={'AuthAcc': '711111111'})
        self.script['events'].clear()
        self.script['sent'].clear()
        self.script['runtime_uid'] = None
        await asyncio.wrap_future(
            asyncio.run_coroutine_threadsafe(
                self._run_once_on_svc_loop(self._task(account='AuthAcc', chat='-100101', total_count=1)),
                self.loop,
            )
        )
        snap2 = self._slot_for('AuthAcc')
        self.assertEqual(snap2['status'], 'failed')
        self.assertTrue(snap2.get('recoverable_failure'))
        self.assertIn('未能读取到真实 Telegram UID', snap2['stop_reason'])
        self.assertEqual(self.script['sent'], [])
        self.assertNotIn('open_chat', self.script['events'])

    async def _run_once_on_svc_loop(self, task):
        self.svc.start(task, self.cfg, self.loop, visible_ok=False)
        await self.svc.wait_all_done()

    async def test_mid_batch_expiration_stops_before_next_send_but_runs_delete_cleanup(self):
        auth_helpers.grant_test_messager_auth(self.root, ['AuthAcc'], uid_map={'AuthAcc': '711111111'})
        self.script['runtime_uid'] = '711111111'
        expired_flag = {'hit': False}
        orig_verify = self.svc.auth_service.verify_uid
        self.script['on_after_send'] = lambda count, _mid: expired_flag.__setitem__('hit', count >= 1)

        def _expire_after_first_message(uid, **kw):
            if expired_flag['hit']:
                return {
                    'authorized': False, 'status': 'expired', 'uid': uid,
                    'jti': 't_exp', 'expires_at': 1, 'expires_label': '已过期',
                    'permanent': False, 'note': '', 'reason': '模拟运行中途授权到期',
                }
            return orig_verify(uid, **kw)

        with patch.object(self.svc.auth_service, 'verify_uid', side_effect=_expire_after_first_message):
            t = self._task(account='AuthAcc', chat='-100101', total_count=2, batch_size=2, delete_after_enabled=True, delete_after_seconds=5)
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self._run_once_on_svc_loop(t), self.loop))

        self.assertEqual(self.script['sent'], ['测试一句'])
        self.assertEqual(self.script['deleted'], ['901'])
        snap = self._slot_for('AuthAcc')
        self.assertEqual(snap['status'], 'completed')
        self.assertIn('授权已失效并安全停止', snap['stop_reason'])
        self.assertIn('授权到期', snap['stop_reason'])

    async def test_pause_resume_and_adjust_paused_recheck_authorization(self):
        auth_helpers.grant_test_messager_auth(self.root, ['AuthAcc'], uid_map={'AuthAcc': '711111111'})
        self.svc._state['runs']['AuthAcc'] = {
            'run_id': 'run-p1', 'account': 'AuthAcc', 'chat': '-100101',
            'status': 'paused', 'paused': True, 'sent_count': 1, 'total_count': 5,
            'task': self._task(account='AuthAcc', total_count=5),
        }
        self.svc._ctxs['AuthAcc'] = {
            **self.svc._ctx_for('AuthAcc'),
            'sending_finished': False,
            'segments': [{'count': 5, 'start_time': '', 'end_time': ''}],
            'cur_seg_idx': 0,
            'cur_seg_sent': 1,
        }
        # Remove token while paused -> adjust(resume_after=True) & resume() must reject with MessagerAuthError
        jti = self.svc.auth_service.get_status_summary(self.cfg)['licenses'][0]['jti']
        self.svc.auth_service.remove_token(jti)
        with self.assertRaises(messager.MessagerAuthError):
            self.svc.adjust_paused({'remaining_count': 2}, self.cfg, account='AuthAcc', resume_after=True)
        with self.assertRaises(messager.MessagerAuthError):
            self.svc.resume(account='AuthAcc', cfg=self.cfg)

    def test_gui_auth_http_endpoints_and_account_rename_logout_delete_sync(self):
        tok_a = auth_helpers.make_test_token(['711111111'], jti='http_a1')
        tok_b = auth_helpers.make_test_token(['722222222'], jti='http_b1')

        # 1) Reject all-invalid import with HTTP 400
        bad = self.client.post('/api/messager/auth/import', json={'tokens': 'TCML1.invalid.sig'})
        self.assertEqual(bad.status_code, 400)

        # 2) Partial batch import: one valid + one corrupted line succeeds cleanly
        imp = self.client.post('/api/messager/auth/import', json={'tokens': f'{tok_a}\nTCML1.bad.tok\n{tok_b}'})
        self.assertEqual(imp.status_code, 200)
        imp_json = imp.get_json()
        self.assertEqual(imp_json['imported_count'], 2)
        self.assertEqual(len(imp_json['rejected']), 1)

        # 3) detect_uid reads staged .session.json fast without launching browser
        s_path = self.root / 'data' / 'web_profiles' / 'AuthAcc.session.json'
        s_path.write_text(json.dumps({'local_storage': {'user_auth': '{"id": 711111111}'}}), encoding='utf-8')
        det = self.client.post('/api/messager/auth/detect_uid', json={'account': 'AuthAcc'})
        self.assertEqual(det.status_code, 200)
        self.assertEqual(det.get_json()['uid'], '711111111')
        self.assertTrue(det.get_json()['auth']['accounts']['AuthAcc']['authorized'])

        # 4) Account rename atomically moves .uid.json & invalidates cache
        cfg_get = self.client.get('/api/config').get_json()
        rev = cfg_get.pop('_revision')
        cfg_get['accounts'][0]['name'] = 'RenamedAuthAcc'
        r_ren = self.client.post('/api/config', json={'cfg': cfg_get, 'revision': rev, 'renames': {'AuthAcc': 'RenamedAuthAcc'}})
        self.assertEqual(r_ren.status_code, 200)
        self.assertIsNone(messager_auth.read_account_uid_cache('AuthAcc', base_dir=self.root))
        self.assertEqual(messager_auth.read_account_uid_cache('RenamedAuthAcc', base_dir=self.root)['uid'], '711111111')
        self.assertTrue(self.client.get('/api/messager/auth').get_json()['auth']['accounts']['RenamedAuthAcc']['authorized'])

        # 5) delete_session clears .uid.json
        r_out = self.client.post('/api/delete_session', json={'account': 'RenamedAuthAcc'})
        self.assertEqual(r_out.status_code, 200)
        self.assertIsNone(messager_auth.read_account_uid_cache('RenamedAuthAcc', base_dir=self.root))

        # 6) remove token + detect_uid failure on missing profile
        r_det_miss = self.client.post('/api/messager/auth/detect_uid', json={'account': 'NoAuthAcc'})
        self.assertEqual(r_det_miss.status_code, 400)
        r_rem = self.client.post('/api/messager/auth/remove', json={'jti': 'http_a1'})
        self.assertEqual(r_rem.status_code, 200)
        self.assertEqual(r_rem.get_json()['auth']['license_count'], 1)

        # 7) delete_account clears NoAuthAcc UID cache if present
        messager_auth.write_account_uid_cache('NoAuthAcc', '722222222', source='test', base_dir=self.root)
        r_del = self.client.post('/api/delete_account', json={'account': 'NoAuthAcc'})
        self.assertEqual(r_del.status_code, 200)
        self.assertIsNone(messager_auth.read_account_uid_cache('NoAuthAcc', base_dir=self.root))


class AuthConfigMigrationCliAndStatusTests(unittest.TestCase):
    def test_config_validation_revocation_url(self):
        self.assertIsNone(config.validate_config({'accounts': [], 'messager_auth_revocation_url': 'https://example.invalid/rev.json'}))
        self.assertIsNone(config.validate_config({'accounts': [], 'messager_auth_revocation_url': 'http://127.0.0.1:8080/rev.json'}))
        self.assertIsNotNone(config.validate_config({'accounts': [], 'messager_auth_revocation_url': 'http://evil.invalid/rev.json'}))
        self.assertIsNotNone(config.validate_config({'accounts': [], 'messager_auth_revocation_url': 123}))

    def test_cloud_migration_transfers_license_updates_uid_cache_and_excludes_issuer_keys(self):
        with tempfile.TemporaryDirectory() as tmp, auth_helpers.public_key_patcher():
            root = Path(tmp)
            src = root / 'src'
            dst = root / 'dst'
            (src / 'data' / 'web_profiles' / 'AccA').mkdir(parents=True)
            (src / 'data' / 'auth-issuer').mkdir(parents=True)
            (src / 'data' / 'auth-issuer' / 'issuer.key.json').write_text('{"private_seed_b64":"SECRET"}', encoding='utf-8')
            (src / 'config.yaml').write_text('accounts:\n- name: AccA\n  groups: []\n', encoding='utf-8')
            (src / 'data' / 'web_profiles' / 'AccA.loggedin').write_text('1', encoding='utf-8')
            auth_helpers.grant_test_messager_auth(src, ['AccA'], uid_map={'AccA': '755555555'})

            # Pre-seed stale dst UID cache for AccA -> must be overwritten or cleared when importing conflicting session
            (dst / 'data' / 'web_profiles').mkdir(parents=True)
            messager_auth.write_account_uid_cache('AccA', '799999999', source='stale', base_dir=dst)

            bundle = root / 'cloud.zip'
            async def fake_extract(pdir, **kw):
                return {'user_auth': '{"id": 755555555}'}

            with patch.object(migration, 'extract_profile_local_storage', side_effect=fake_extract):
                migration.export_cloud_bundle(bundle, base_dir=src, include_messager=False)

            res = migration.import_cloud_bundle(bundle, base_dir=dst)
            self.assertEqual(res['sessions_with_auth'], 1)
            self.assertFalse((dst / 'data' / 'auth-issuer' / 'issuer.key.json').exists())
            self.assertTrue((dst / 'data' / 'messager-license.json').is_file())
            self.assertEqual(messager_auth.read_account_uid_cache('AccA', base_dir=dst)['uid'], '755555555')
            dst_auth = messager_auth.MessagerAuthService(base_dir=dst)
            self.assertTrue(dst_auth.check_account_prelaunch('AccA')['authorized'])

    def test_issuer_cli_init_issue_verify_revoke_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key_file = root / 'auth-issuer' / 'issuer.key.json'
            ledger_file = root / 'auth-issuer' / 'issued.json'
            rev_db = root / 'auth-issuer' / 'revocations.json'
            rev_out = root / 'auth' / 'revocation.json'

            key_meta = messager_license.init_key(key_file, kid='cli-k1')
            pub_map = {'cli-k1': key_meta['public_key_b64']}

            issued = messager_license.issue_token(
                '711111111,722222222',
                days=30,
                note='cli-test',
                jti='cli_jti_01',
                key_file=key_file,
                ledger_file=ledger_file,
                now_ts=1750000000,
            )
            verified = messager_license.verify_token_offline(issued['token'], public_keys=pub_map)
            self.assertEqual(verified['jti'], 'cli_jti_01')
            self.assertEqual(verified['uids'], ['711111111', '722222222'])
            self.assertEqual(verified['exp'], 1750000000 + 30 * 86400)

            messager_license.add_revocations(jtis=['cli_jti_01'], uids=['722222222'], reason='cli-revoke', revocations_file=rev_db, now_ts=1750000100)
            exported = messager_license.export_revocation_list(rev_out, seq=3, valid_days=14, key_file=key_file, revocations_file=rev_db, now_ts=1750000200)
            self.assertEqual(exported['seq'], 3)
            rev_doc = json.loads(rev_out.read_text(encoding='utf-8'))
            checked = messager_auth.verify_revocation_payload(rev_doc, public_keys=pub_map)
            self.assertEqual(checked['revoked_jti'], ['cli_jti_01'])
            self.assertEqual(checked['revoked_uid_hashes'], [messager_auth.hash_revoked_uid('722222222')])

    def test_app_status_exposes_lightweight_messager_auth_summary_without_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'data' / 'web_profiles').mkdir(parents=True)
            (root / 'config.yaml').write_text('accounts:\n- name: StatusUser\n  groups: []\n', encoding='utf-8')
            with patch.dict(messager_auth.OFFICIAL_PUBLIC_KEYS, auth_helpers.TEST_PUBLIC_KEYS, clear=True), \
                 patch.object(config, 'CONFIG_PATH', root / 'config.yaml'):
                tok_info = auth_helpers.grant_test_messager_auth(root, ['StatusUser'], uid_map={'StatusUser': '766666666'})
                auth_svc = messager_auth.MessagerAuthService(base_dir=root)
                summary = auth_svc.get_status_summary(config.load_config())
                payload_text = json.dumps(summary, ensure_ascii=False)
                self.assertNotIn(tok_info['token'], payload_text)
                self.assertTrue(summary['accounts']['StatusUser']['authorized'])

            # Real subprocess --status check under isolated CHECKIN_HOME
            proc = subprocess.run(
                [sys.executable, 'app.py', '--status'],
                cwd=ROOT,
                env={**os.environ, 'CHECKIN_HOME': str(root)},
                capture_output=True,
                text=True,
                check=True,
            )
            status_json = json.loads(proc.stdout)
            self.assertIn('messager_auth', status_json)
            self.assertTrue(status_json['messager_auth']['enforced'])
            self.assertIn('StatusUser', status_json['messager_auth']['accounts'])
            self.assertFalse(status_json['messager_auth']['accounts']['StatusUser']['authorized'])


class MessagerAuthLifecycleTests(unittest.TestCase):
    def test_shutdown_blocks_post_close_revocation_writes(self):
        rev_doc = auth_helpers.make_test_revocation(seq=2, issued_at=1_750_000_000)
        request_entered = threading.Event()
        release_response = threading.Event()

        class _SlowRevHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                request_entered.set()
                release_response.wait(timeout=2.0)
                body = json.dumps(rev_doc).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), _SlowRevHandler)
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        try:
            with patch.dict(messager_auth.OFFICIAL_PUBLIC_KEYS, auth_helpers.TEST_PUBLIC_KEYS, clear=True):
                with tempfile.TemporaryDirectory(prefix='auth-shutdown-') as tmp:
                    root = Path(tmp)
                    (root / 'data').mkdir(parents=True)
                    auth_svc = messager_auth.MessagerAuthService(
                        base_dir=root,
                        wall_ts=lambda: 1_750_000_000,
                        sync_enabled=True,
                    )
                    cfg = {'messager_auth_revocation_url': f'http://127.0.0.1:{server.server_port}/rev.json'}
                    started = auth_svc.maybe_schedule_background_sync(cfg)
                    self.assertTrue(started)
                    self.assertTrue(request_entered.wait(timeout=2.0))
                    # Release server right as shutdown begins so worker resumes after _closed=True
                    release_response.set()
                    auth_svc.shutdown(timeout=2.0)
                    self.assertFalse((root / 'data' / 'messager-revocation-cache.json').exists())
                    self.assertFalse((root / 'data' / 'messager-revocation-cache.json.bak').exists())
        finally:
            release_response.set()
            server.shutdown()
            server.server_close()
            srv_thread.join(timeout=2)


class MessagerAuthAuditRegressionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='auth-audit-reg-')
        self.root = Path(self._tmp.name)
        (self.root / 'data' / 'web_profiles').mkdir(parents=True)
        self.clock = [1_760_000_000]
        self._pk = patch.dict(messager_auth.OFFICIAL_PUBLIC_KEYS, auth_helpers.TEST_PUBLIC_KEYS, clear=True)
        self._pk.start()
        self.svc = messager_auth.MessagerAuthService(base_dir=self.root, wall_ts=lambda: self.clock[0], sync_enabled=False)

    def tearDown(self):
        self.svc.shutdown(timeout=1.0)
        self._pk.stop()
        self._tmp.cleanup()

    def test_status_summary_marks_license_revoked_when_all_bound_uids_revoked(self):
        tok_both = auth_helpers.make_test_token(['711111111', '722222222'], jti='lic_both_uids', iat=self.clock[0] - 10)
        tok_part = auth_helpers.make_test_token(['733333333', '744444444'], jti='lic_part_uids', iat=self.clock[0] - 10)
        self.svc.import_tokens(f'{tok_both}\n{tok_part}')

        rev_doc = auth_helpers.make_test_revocation(
            seq=2,
            revoked_jti=[],
            revoked_uids=['711111111', '722222222', '733333333'],
            issued_at=self.clock[0],
        )
        self.svc._write_json_with_backup(
            self.svc._revocation_cache_file(),
            {'signed_list': rev_doc, 'etag': '', 'synced_at': self.clock[0], 'max_seen_utc': self.clock[0], 'last_error': ''},
        )
        self.svc.invalidate_all_caches()
        summary = self.svc.get_status_summary({'accounts': []})
        by_jti = {lic['jti']: lic['status'] for lic in summary['licenses']}
        self.assertEqual(by_jti['lic_both_uids'], 'revoked')
        self.assertEqual(by_jti['lic_part_uids'], 'active')

    def test_check_account_prelaunch_and_summary_preserve_clock_rollback_reason(self):
        exp_ts = self.clock[0] + 1000
        tok = auth_helpers.make_test_token(['711111111'], jti='rb_pre', iat=self.clock[0] - 100, exp=exp_ts)
        self.svc.import_tokens(tok)
        messager_auth.write_account_uid_cache('TesterA', '711111111', base_dir=self.root, source='test')

        self.clock[0] = exp_ts + 4000
        self.assertFalse(self.svc.check_account_prelaunch('TesterA')['authorized'])

        self.clock[0] = exp_ts - 500
        pre = self.svc.check_account_prelaunch('TesterA')
        self.assertEqual(pre['status'], 'expired')
        self.assertIn('时间回拨', pre['reason'])
        summary = self.svc.get_status_summary({'accounts': [{'name': 'TesterA'}]})
        self.assertIn('时间回拨', summary['accounts']['TesterA']['reason'])

    def test_b64u_decode_rejects_invalid_characters_and_padding(self):
        for bad in ('abc!def', 'abc+def', 'abc/def', '=abcd', 'ab=d', 'a', 'abcd==='):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ed25519.b64u_decode(bad)
        self.assertEqual(ed25519.b64u_decode(ed25519.b64u_encode(b'hello-ed25519')), b'hello-ed25519')

    def test_invalidate_all_caches_and_bool_metadata_defense(self):
        tok = auth_helpers.make_test_token(['755555555'], jti='cache_jti_1', iat=self.clock[0] - 10)
        self.svc.import_tokens(tok)
        self.assertTrue(self.svc.verify_uid('755555555')['authorized'])
        self.svc._write_json_with_backup(
            self.svc._revocation_cache_file(),
            {'synced_at': True, 'max_seen_utc': True, 'etag': 'x', 'last_error': ''},
        )
        self.svc.invalidate_all_caches()
        with self.svc._lock:
            rev = self.svc._load_revocation_locked()
            self.assertEqual(rev['synced_at'], 0)
            self.assertEqual(rev['max_seen_utc'], 0)

    def test_sync_revocation_rejects_oversized_response(self):
        class _HugeHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{' + (b' ' * (messager_auth.MAX_REVOCATION_BYTES + 128)) + b'}')

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), _HugeHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            res = self.svc.sync_revocation({'messager_auth_revocation_url': f'http://127.0.0.1:{server.server_port}/rev.json'}, force=True)
            self.assertFalse(res['ok'])
            self.assertIn('安全上限', res['error'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def _encode_varint(val):
    out = bytearray()
    v = int(val)
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v & 0x7F)
    return bytes(out)


def _snappy_compress_literals(raw):
    out = bytearray(_encode_varint(len(raw)))
    idx = 0
    while idx < len(raw):
        chunk = raw[idx:idx + 1024]
        n = len(chunk)
        if n <= 60:
            out.append((n - 1) << 2)
        else:
            sz_le = (n - 1).to_bytes((n - 1).bit_length() + 7 >> 3, 'little')
            out.append((59 + len(sz_le)) << 2)
            out.extend(sz_le)
        out.extend(chunk)
        idx += len(chunk)
    return bytes(out)


def _build_leveldb_block(entries):
    # entries: list of (internal_key_bytes, val_bytes)
    buf = bytearray()
    restarts = [0]
    for k, v in entries:
        buf.extend(_encode_varint(0))
        buf.extend(_encode_varint(len(k)))
        buf.extend(_encode_varint(len(v)))
        buf.extend(k)
        buf.extend(v)
    import struct
    for off in restarts:
        buf.extend(struct.pack('<I', off))
    buf.extend(struct.pack('<I', len(restarts)))
    return bytes(buf)


def _build_leveldb_sstable(entries, *, compress=False):
    import struct
    data_blk = _build_leveldb_block(entries)
    stored_data = _snappy_compress_literals(data_blk) if compress else data_blk
    data_off = 0
    data_sz = len(stored_data)
    data_rec = stored_data + bytes([1 if compress else 0]) + b'\x00\x00\x00\x00'

    last_key = entries[-1][0]
    handle_bytes = _encode_varint(data_off) + _encode_varint(data_sz)
    idx_blk = _build_leveldb_block([(last_key, handle_bytes)])
    idx_off = len(data_rec)
    idx_sz = len(idx_blk)
    idx_rec = idx_blk + b'\x00' + b'\x00\x00\x00\x00'

    # Fixed 40-byte LevelDB footer (metaindex handle + index handle padded to 40) + 8-byte magic
    handles = _encode_varint(0) + _encode_varint(0) + _encode_varint(idx_off) + _encode_varint(idx_sz)
    footer = handles.ljust(40, b'\x00') + b'\x57\xfb\x80\x8b\x24\x75\x47\xdb'
    return data_rec + idx_rec + footer


def _build_leveldb_wal_log(seq, ops):
    # ops: list of ('put', user_key, val_bytes) | ('del', user_key)
    import struct
    batch = bytearray(struct.pack('<QI', seq, len(ops)))
    for op in ops:
        if op[0] == 'put':
            batch.append(1)
            batch.extend(_encode_varint(len(op[1])))
            batch.extend(op[1])
            batch.extend(_encode_varint(len(op[2])))
            batch.extend(op[2])
        else:
            batch.append(0)
            batch.extend(_encode_varint(len(op[1])))
            batch.extend(op[1])
    rec = struct.pack('<IHB', 0, len(batch), 1) + bytes(batch)
    return rec


class V1111LevelDbAndAuthAuditTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='auth-v1111-')
        self.root = Path(self._tmp.name)
        (self.root / 'data' / 'web_profiles').mkdir(parents=True)
        (self.root / 'data' / 'locks').mkdir(parents=True)
        self.clock = [1_765_000_000]
        self._pk = patch.dict(messager_auth.OFFICIAL_PUBLIC_KEYS, auth_helpers.TEST_PUBLIC_KEYS, clear=True)
        self._pk.start()
        self.svc = messager_auth.MessagerAuthService(base_dir=self.root, wall_ts=lambda: self.clock[0], sync_enabled=False)

    def tearDown(self):
        self.svc.shutdown(timeout=1.0)
        self._pk.stop()
        self._tmp.cleanup()

    def test_leveldb_extractor_handles_log_snappy_ldb_utf16_and_delete_tombstones(self):
        import struct

        pdir = self.root / 'data' / 'web_profiles' / 'SlotOne'
        ldb_dir = pdir / 'Default' / 'Local Storage' / 'leveldb'
        ldb_dir.mkdir(parents=True)

        prefix = b'_https://web.telegram.org\x00'
        k_user_auth = prefix + b'\x01user_auth'
        k_account1 = prefix + b'\x00' + 'account1'.encode('utf-16-le')
        v_old = b'\x01' + json.dumps({'id': 700000001}).encode('utf-8')
        v_acc1 = b'\x00' + json.dumps({'userId': 700000002, 'dcId': 5}).encode('utf-16-le')

        # Put user_auth in Snappy-compressed .ldb at seq=5, then Put account1 & Delete user_auth in .log at seq=10
        internal_k1 = k_user_auth + struct.pack('<Q', (5 << 8) | 1)
        (ldb_dir / '000005.ldb').write_bytes(_build_leveldb_sstable([(internal_k1, v_old)], compress=True))
        wal_bytes = _build_leveldb_wal_log(10, [('del', k_user_auth), ('put', k_account1, v_acc1)])
        (ldb_dir / '000006.log').write_bytes(wal_bytes)

        storage = messager_auth.extract_local_storage_from_leveldb(pdir)
        self.assertNotIn('user_auth', storage)
        self.assertIn('account1', storage)
        uid, src = messager_auth.extract_uid_from_local_storage(storage)
        self.assertEqual((uid, src), ('700000002', 'localStorage:account_slot'))

        # Conflicting account1 + account2 with no selector returns ambiguous cleanly
        (ldb_dir / '000007.log').write_bytes(_build_leveldb_wal_log(20, [
            ('put', prefix + b'\x01account2', b'\x01' + json.dumps({'userId': 700000003}).encode('utf-8')),
        ]))
        storage2 = messager_auth.extract_local_storage_from_leveldb(pdir)
        uid2, src2 = messager_auth.extract_uid_from_local_storage(storage2)
        self.assertEqual((uid2, src2), ('', 'ambiguous'))

    def test_auto_detect_three_missing_uids_from_leveldb_on_import_and_restart_and_sig_cache(self):
        cfg = {'accounts': [{'name': 'Alpha'}, {'name': 'Beta'}, {'name': 'Gamma'}]}
        uids = {'Alpha': '710000001', 'Beta': '710000002', 'Gamma': '710000003'}
        prefix = b'_https://web.telegram.org\x00'
        for idx, (acc, uid) in enumerate(uids.items(), 1):
            ldb_dir = self.root / 'data' / 'web_profiles' / acc / 'Default' / 'Local Storage' / 'leveldb'
            ldb_dir.mkdir(parents=True)
            k = prefix + b'\x01user_auth'
            v = b'\x01' + json.dumps({'id': int(uid), 'dcID': 5}).encode('utf-8')
            (ldb_dir / '000003.log').write_bytes(_build_leveldb_wal_log(idx * 10, [('put', k, v)]))

        tok = auth_helpers.make_test_token(list(uids.values()), jti='three_accs', iat=self.clock[0] - 10)
        res = self.svc.import_tokens(tok)
        self.assertEqual(res['imported_count'], 1)
        summary = self.svc.get_status_summary(cfg)
        self.assertEqual(summary['known_uid_count'], 3)
        self.assertEqual(summary['authorized_count'], 3)
        for acc, uid in uids.items():
            self.assertTrue(summary['accounts'][acc]['authorized'])
            self.assertEqual(summary['accounts'][acc]['uid'], uid)

        # Remove .uid.json and re-create service (simulating cloud update restart) -> auto-hydrates all 3 UIDs
        for acc in uids:
            messager_auth.clear_account_uid_cache(acc, base_dir=self.root)
        restarted_svc = messager_auth.MessagerAuthService(base_dir=self.root, wall_ts=lambda: self.clock[0], sync_enabled=False)
        try:
            summary2 = restarted_svc.get_status_summary(cfg)
            self.assertEqual(summary2['authorized_count'], 3)
            for acc, uid in uids.items():
                self.assertEqual(messager_auth.read_account_uid_cache(acc, base_dir=self.root)['uid'], uid)

            # Subsequent get_status_summary calls hit _uid_probe_sigs O(1) cache when probe finds no UID
            messager_auth.clear_account_uid_cache('Alpha', base_dir=self.root)
            restarted_svc.invalidate_uid_cache('Alpha')
            restarted_svc._uid_probe_sigs.clear()
            with patch('core.messager_auth.extract_local_storage_from_leveldb', return_value={}) as ext_mock:
                _ = restarted_svc.get_status_summary({'accounts': [{'name': 'Alpha'}]})
                _ = restarted_svc.get_status_summary({'accounts': [{'name': 'Alpha'}]})
                _ = restarted_svc.get_status_summary({'accounts': [{'name': 'Alpha'}]})
                self.assertEqual(ext_mock.call_count, 1)
        finally:
            restarted_svc.shutdown(timeout=1.0)

    def test_nbf_clock_skew_and_cli_defaults_and_revocation_guards(self):
        # 1) nbf == iat tolerates up to CLOCK_SKEW_TOLERANCE (300s), while explicit future nbf > iat stays strict
        tok_default = auth_helpers.make_test_token(
            ['711111111'], jti='nbf_eq_iat', iat=self.clock[0] + 120, nbf=self.clock[0] + 120,
        )
        tok_future = auth_helpers.make_test_token(
            ['722222222'], jti='nbf_strict', iat=self.clock[0], nbf=self.clock[0] + 600,
        )
        self.svc.import_tokens(f'{tok_default}\n{tok_future}')
        self.assertTrue(self.svc.verify_uid('711111111')['authorized'])
        v_future = self.svc.verify_uid('722222222')
        self.assertEqual((v_future['authorized'], v_future['status']), (False, 'not_yet_valid'))

        # 2) messager_license.issue_token defaults nbf=0 when omitted, and export_revocation_list rejects seq <= last_seq
        key_path = self.root / 'issuer.json'
        ledger_path = self.root / 'ledger.json'
        rev_path = self.root / 'revocations.json'
        out_rev = self.root / 'rev.json'
        messager_license.init_key(key_path, kid='k1', force=True)
        issued = messager_license.issue_token(['733333333'], forever=True, key_file=key_path, ledger_file=ledger_path, now_ts=self.clock[0])
        self.assertEqual(issued['payload']['nbf'], 0)
        rev_path.write_text(json.dumps({'last_seq': 5, 'revoked_jti': [], 'revoked_uid_hashes': [], 'records': []}), encoding='utf-8')
        with self.assertRaises(ValueError):
            messager_license.export_revocation_list(out_rev, seq=5, key_file=key_path, revocations_file=rev_path, now_ts=self.clock[0])
        exported = messager_license.export_revocation_list(out_rev, seq=6, key_file=key_path, revocations_file=rev_path, now_ts=self.clock[0])
        self.assertEqual(exported['seq'], 6)

        # 3) Clock rollback future synced_at does not suppress scheduled sync; corrupted cache strips stale ETag
        valid_rev = auth_helpers.make_test_revocation(seq=2, issued_at=self.clock[0])
        self.svc._write_json_with_backup(
            self.svc._revocation_cache_file(),
            {'signed_list': valid_rev, 'etag': '"stale"', 'synced_at': self.clock[0] + 999999, 'max_seen_utc': self.clock[0], 'last_error': ''},
        )
        self.svc.invalidate_all_caches()
        with patch.object(self.svc, 'sync_revocation', return_value={'ok': True, 'seq': 2}) as sync_mock:
            sync_mock_res = self.svc.sync_revocation({'messager_auth_revocation_url': 'http://127.0.0.1:9/r.json'}, force=False)
            self.assertTrue(sync_mock_res['ok'])
        # Directly test non-force early-skip guard returns True (does not skip) when synced_at > now
        with patch.object(self.svc, '_sync_enabled', True), \
             patch('core.messager_auth.open_url_with_proxy', side_effect=OSError('offline')):
            r_rb = self.svc.sync_revocation({'messager_auth_revocation_url': 'http://127.0.0.1:9/r.json'}, force=False)
            self.assertFalse(r_rb['ok'])
            self.assertNotIn('skipped', r_rb)

        # Corrupted cache -> seq==0 -> never sends stale If-None-Match
        self.svc._write_json_with_backup(
            self.svc._revocation_cache_file(),
            {'signed_list': {'payload': {'seq': 99}, 'sig': 'invalid'}, 'etag': '"poison-etag"', 'synced_at': 10, 'max_seen_utc': 10},
        )
        self.svc.invalidate_all_caches()
        seen_headers = []

        class _OkRevHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen_headers.append(self.headers.get('If-None-Match'))
                body = json.dumps(auth_helpers.make_test_revocation(seq=3, issued_at=1_765_000_000)).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(('127.0.0.1', 0), _OkRevHandler)
        thr = threading.Thread(target=srv.serve_forever, daemon=True)
        thr.start()
        try:
            res_heal = self.svc.sync_revocation({'messager_auth_revocation_url': f'http://127.0.0.1:{srv.server_port}/rev.json'}, force=True)
            self.assertTrue(res_heal['ok'])
            self.assertEqual(seen_headers, [None])
        finally:
            srv.shutdown()
            srv.server_close()
            thr.join(timeout=2)

    def test_api_detect_uid_prefers_live_leveldb_over_stale_applied_bak(self):
        with tempfile.TemporaryDirectory(prefix='api-detect-uid-') as tmp:
            root = Path(tmp)
            pdir = root / 'data' / 'web_profiles' / 'AuthAcc'
            ldb_dir = pdir / 'Default' / 'Local Storage' / 'leveldb'
            ldb_dir.mkdir(parents=True)
            (root / 'data' / 'locks').mkdir(parents=True)
            (root / 'data' / 'web_profiles' / 'AuthAcc.session.applied.bak').write_text(
                json.dumps({'local_storage': {'user_auth': json.dumps({'id': 700000999})}}),
                encoding='utf-8',
            )
            prefix = b'_https://web.telegram.org\x00'
            (ldb_dir / '000001.log').write_bytes(_build_leveldb_wal_log(1, [
                ('put', prefix + b'\x01user_auth', b'\x01' + json.dumps({'id': 700000888}).encode('utf-8')),
            ]))
            svc = messager.MessagerService(lambda: {'accounts': [{'name': 'AuthAcc'}]}, lambda: False, base_dir=root, recover_on_init=False)
            with patch.object(config, 'BASE_DIR', root), \
                 patch.object(config, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch.object(gui, 'BASE_DIR', root), \
                 patch.object(gui, 'CONFIG_PATH', root / 'config.yaml'), \
                 patch('web_engine.PROFILES_DIR', root / 'data' / 'web_profiles'), \
                 patch.object(gui, 'MESSAGER', svc), \
                 patch.object(gui, '_RUNTIME_LISTEN', {'host': '127.0.0.1', 'port': 8577, 'token': ''}):
                config.save_config({'accounts': [{'name': 'AuthAcc', 'groups': [{'chat': '-101', 'method': 'text', 'message': '签到'}]}]})
                gui._invalidate_cfg_cache()
                client = gui.app.test_client()
                res = client.post('/api/messager/auth/detect_uid', json={'account': 'AuthAcc'})
                self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
                self.assertEqual(res.get_json()['uid'], '700000888')

    def test_not_logged_in_vs_uid_unknown_and_no_license_and_probe_cache(self):
        cfg = {
            'accounts': [
                {'name': 'Alpha'},
                {'name': 'MarkerOnlyAcc'},
                {'name': 'AuthNoUidAcc'},
                {'name': 'UnloggedAcc'},
            ]
        }
        prefix = b'_https://web.telegram.org\x00'

        # Alpha: logged in with real UID in LevelDB
        alpha_ldb = self.root / 'data' / 'web_profiles' / 'Alpha' / 'Default' / 'Local Storage' / 'leveldb'
        alpha_ldb.mkdir(parents=True)
        (alpha_ldb / '000001.log').write_bytes(_build_leveldb_wal_log(1, [
            ('put', prefix + b'\x01user_auth', b'\x01' + json.dumps({'id': 710000001, 'dcID': 5}).encode('utf-8')),
        ]))

        # MarkerOnlyAcc: has .loggedin marker but no UID cached
        (self.root / 'data' / 'web_profiles' / 'MarkerOnlyAcc.loggedin').write_text('ok', encoding='utf-8')

        # AuthNoUidAcc: LevelDB has dc2_auth_key (authenticated) without UID or .loggedin
        auth_no_uid_ldb = self.root / 'data' / 'web_profiles' / 'AuthNoUidAcc' / 'Default' / 'Local Storage' / 'leveldb'
        auth_no_uid_ldb.mkdir(parents=True)
        (auth_no_uid_ldb / '000001.log').write_bytes(_build_leveldb_wal_log(2, [
            ('put', prefix + b'\x01dc2_auth_key', b'\x01"deadbeef"'),
        ]))

        # UnloggedAcc: non-empty LevelDB profile with bare dcId / build metadata only (no auth, no .loggedin)
        unlogged_ldb = self.root / 'data' / 'web_profiles' / 'UnloggedAcc' / 'Default' / 'Local Storage' / 'leveldb'
        unlogged_ldb.mkdir(parents=True)
        (unlogged_ldb / '000001.log').write_bytes(_build_leveldb_wal_log(3, [
            ('put', prefix + b'\x01account1', b'\x01' + json.dumps({'dcId': 5}).encode('utf-8')),
            ('put', prefix + b'\x01k_build', b'\x011234'),
        ]))

        # 1) Without any active license, unlogged account remains 'no_license'
        summary0 = self.svc.get_status_summary(cfg)
        self.assertFalse(summary0['has_any_active_license'])
        self.assertEqual(summary0['accounts']['UnloggedAcc']['status'], 'no_license')
        self.assertFalse(summary0['accounts']['UnloggedAcc']['logged_in'])

        # 2) Import an active license -> logged-in/unlogged accounts are separated accurately
        tok = auth_helpers.make_test_token(['710000001'], jti='v1112_alpha', iat=self.clock[0] - 10)
        res = self.svc.import_tokens(tok)
        self.assertEqual(res['imported_count'], 1)
        summary1 = self.svc.get_status_summary(cfg)
        self.assertTrue(summary1['has_any_active_license'])
        self.assertEqual(summary1['account_count'], 4)
        self.assertEqual(summary1['logged_in_account_count'], 3)
        self.assertEqual(summary1['authorized_count'], 1)
        self.assertTrue(summary1['accounts']['Alpha']['logged_in'])
        self.assertEqual(summary1['accounts']['Alpha']['status'], 'authorized')
        self.assertTrue(summary1['accounts']['MarkerOnlyAcc']['logged_in'])
        self.assertEqual(summary1['accounts']['MarkerOnlyAcc']['status'], 'uid_unknown')
        self.assertTrue(summary1['accounts']['AuthNoUidAcc']['logged_in'])
        self.assertEqual(summary1['accounts']['AuthNoUidAcc']['status'], 'uid_unknown')
        self.assertFalse(summary1['accounts']['UnloggedAcc']['logged_in'])
        self.assertEqual(summary1['accounts']['UnloggedAcc']['status'], 'not_logged_in')
        self.assertEqual(summary1['accounts']['UnloggedAcc']['expires_label'], '尚未登录')

        # 3) Repeated get_status_summary calls hit _uid_probe_sigs/_uid_probe_has_auth O(1) cache for UnloggedAcc
        self.svc.invalidate_all_caches()
        cfg_unlogged = {'accounts': [{'name': 'UnloggedAcc'}]}
        with patch('core.messager_auth.extract_local_storage_from_leveldb', return_value={'k_build': '1234'}) as ext_mock:
            s_a = self.svc.get_status_summary(cfg_unlogged)
            s_b = self.svc.get_status_summary(cfg_unlogged)
            s_c = self.svc.get_status_summary(cfg_unlogged)
            self.assertEqual(ext_mock.call_count, 1)
            for s in (s_a, s_b, s_c):
                self.assertEqual(s['accounts']['UnloggedAcc']['status'], 'not_logged_in')
                self.assertFalse(s['accounts']['UnloggedAcc']['logged_in'])


if __name__ == '__main__':
    unittest.main()
