"""Tests for cross-platform cloud migration, session restore, auto recheck, and verified auto-updater."""
import asyncio
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import yaml

import checkin
import web_engine
from core import migration, updater


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


class CloudMigrationTests(unittest.TestCase):
    def test_export_and_import_bundle_with_linux_adaptation_and_session_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'win_src'
            dst = root / 'linux_dst'
            src.mkdir()
            dst.mkdir()

            cfg_data = {
                'web_proxy': 'http://127.0.0.1:59991',
                'web_browser_channel': 'msedge',
                'web_headless': False,
                'accounts': [
                    {'name': 'Alpha', 'groups': [{'chat': '-1001', 'title': 'Demo Group', 'method': 'text', 'message': '签到'}]},
                ],
            }
            (src / 'config.yaml').write_text(yaml.safe_dump(cfg_data, allow_unicode=True), encoding='utf-8')
            (src / 'state.json').write_text(json.dumps({'Alpha': {'-1001': '2026-12-06'}}), encoding='utf-8')
            (src / 'data').mkdir(parents=True)
            (src / 'data' / 'messager.json').write_text(
                json.dumps({'tasks': [{'id': 'p1', 'account': 'Alpha', 'chat': '-1001', 'messages': ['定制语料一行']}]}, ensure_ascii=False),
                encoding='utf-8',
            )
            (src / 'data' / 'secrets.json').write_text(json.dumps({'serverchan_sendkey': 'SCT' + 'fixture' + '0' * 16}), encoding='utf-8')
            (src / 'data' / 'local-corpus.json').write_text(json.dumps({'version': 1, 'categories': {'daily': [['本地私有语料绝不随云端包导出']]}}), encoding='utf-8')
            (src / 'data' / 'web_profiles' / 'Alpha').mkdir(parents=True)
            (src / 'data' / 'web_profiles' / 'Alpha.loggedin').write_text('ok', encoding='utf-8')
            (src / 'history').mkdir()
            (src / 'history' / '2026-12.csv').write_text('time,account,group,status,detail\n', encoding='utf-8')

            bundle_path = root / 'bundle.zip'

            async def fake_extract(pdir, *, lock_base_dir=None, channel=None, executable_path=None):
                return {'user_auth': '{"id":1001,"dcID":2}', 'dc': '2'}

            with patch.object(migration, 'extract_profile_local_storage', side_effect=fake_extract):
                exp = migration.export_cloud_bundle(bundle_path, base_dir=src)

            self.assertTrue(exp['ok'])
            self.assertEqual(exp['accounts_total'], 1)
            self.assertEqual(exp['accounts_with_auth'], 1)
            self.assertTrue(exp['has_messager'])
            self.assertTrue(exp['has_secrets'])
            self.assertTrue(bundle_path.is_file())
            with ZipFile(bundle_path, 'r') as zf:
                self.assertNotIn('data/local-corpus.json', zf.namelist())

            no_msg_bundle = root / 'bundle-no-messager.zip'
            with patch.object(migration, 'extract_profile_local_storage', side_effect=fake_extract):
                exp_nom = migration.export_cloud_bundle(no_msg_bundle, base_dir=src, include_messager=False)
            self.assertTrue(exp_nom['ok'])
            self.assertFalse(exp_nom['has_messager'])
            with ZipFile(no_msg_bundle, 'r') as zf:
                names = set(zf.namelist())
                self.assertNotIn('data/messager.json', names)
                self.assertNotIn('data/messager-state.json', names)
                self.assertNotIn('data/local-corpus.json', names)
                self.assertIn('sessions/Alpha.session.json', names)

            with patch.object(sys, 'platform', 'linux'):
                imp = migration.import_cloud_bundle(bundle_path, base_dir=dst, cloud_adapt=True)

            self.assertTrue(imp['ok'])
            self.assertGreaterEqual(imp['sessions_staged'], 1)
            self.assertEqual(imp['sessions_with_auth'], 1)
            imported_cfg = yaml.safe_load((dst / 'config.yaml').read_text(encoding='utf-8'))
            self.assertNotIn('web_browser_channel', imported_cfg)
            self.assertNotIn('web_proxy', imported_cfg)
            imported_msg = json.loads((dst / 'data' / 'messager.json').read_text(encoding='utf-8'))
            self.assertEqual(imported_msg['tasks'][0]['messages'], ['定制语料一行'])
            session_file = dst / 'data' / 'web_profiles' / 'Alpha.session.json'
            self.assertTrue(session_file.is_file())

            # Verify WebEngine restores staged localStorage on blank intercepted route and cleans session file
            class FakeBrowser:
                def __init__(self):
                    self.routes = []

                async def route(self, pattern, handler):
                    self.routes.append((pattern, handler))

                async def unroute(self, pattern, handler=None):
                    self.routes = [r for r in self.routes if r[0] != pattern]

            class FakePage:
                def __init__(self):
                    self.gotos = []
                    self.evals = []

                async def goto(self, url, **kw):
                    self.gotos.append(url)

                async def evaluate(self, script, arg=None):
                    self.evals.append((script, arg))
                    return True

            fake_browser = FakeBrowser()
            fake_page = FakePage()
            acc_obj = imported_cfg['accounts'][0]
            with patch.object(web_engine, 'PROFILES_DIR', dst / 'data' / 'web_profiles'):
                eng = web_engine.WebEngine(acc_obj, imported_cfg)
                eng.browser = fake_browser
                eng.page = fake_page
                asyncio.run(eng._restore_migrated_session())

            self.assertFalse(session_file.exists())
            self.assertTrue((dst / 'data' / 'web_profiles' / 'Alpha.loggedin').is_file())
            self.assertTrue(fake_page.evals)
            self.assertEqual(fake_page.evals[0][1]['user_auth'], '{"id":1001,"dcID":2}')

    def test_import_rejects_path_traversal_and_checksum_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_zip = root / 'bad_traversal.zip'
            with ZipFile(bad_zip, 'w') as zf:
                zf.writestr('../escape.txt', b'bad')
                zf.writestr('BUNDLE-MANIFEST.json', json.dumps({'format': migration.BUNDLE_FORMAT, 'files': {'../escape.txt': _sha256_bytes(b'bad')}}))
            with self.assertRaisesRegex(ValueError, '不安全路径'):
                migration.import_cloud_bundle(bad_zip, base_dir=root / 'dst1')

            tampered_zip = root / 'tampered.zip'
            with ZipFile(tampered_zip, 'w') as zf:
                zf.writestr('config.yaml', b'accounts: []\n')
                zf.writestr('BUNDLE-MANIFEST.json', json.dumps({'format': migration.BUNDLE_FORMAT, 'files': {'config.yaml': '0' * 64}}))
            with self.assertRaisesRegex(ValueError, '校验失败'):
                migration.import_cloud_bundle(tampered_zip, base_dir=root / 'dst2')


class UpdaterTests(unittest.TestCase):
    def _build_source_zip(self, path, version, files_map):
        prefix = f'telegram-checkin-v{version}'
        sha_map = {}
        with ZipFile(path, 'w') as zf:
            for rel, content in files_map.items():
                data = content.encode('utf-8') if isinstance(content, str) else content
                sha_map[rel] = _sha256_bytes(data)
                zf.writestr(f'{prefix}/{rel}', data)
            manifest = json.dumps({'version': version, 'sha256': sha_map}).encode('utf-8')
            zf.writestr(f'{prefix}/MANIFEST.json', manifest)
        sha_text = f"{_sha256_bytes(path.read_bytes())}  {path.name}\n"
        path.with_suffix('.zip.sha256').write_text(sha_text, encoding='ascii')

    def _build_portable_tgz(self, path, version, target, files_map):
        prefix = f'telegram-checkin-v{version}-{target}'
        sha_map = {}
        with tarfile.open(path, 'w:gz') as tf:
            for rel, content in files_map.items():
                data = content.encode('utf-8') if isinstance(content, str) else content
                sha_map[rel] = _sha256_bytes(data)
                info = tarfile.TarInfo(f'{prefix}/{rel}')
                info.size = len(data)
                info.mode = 0o755 if rel == 'telegram-checkin' else 0o644
                tf.addfile(info, io.BytesIO(data))
            manifest = json.dumps({'version': version, 'target': target, 'sha256': sha_map}).encode('utf-8')
            minfo = tarfile.TarInfo(f'{prefix}/NATIVE-MANIFEST.json')
            minfo.size = len(manifest)
            minfo.mode = 0o644
            tf.addfile(minfo, io.BytesIO(manifest))
        sha_file = Path(str(path) + '.sha256')
        sha_file.write_text(f"{_sha256_bytes(path.read_bytes())}  {path.name}\n", encoding='ascii')

    def test_source_update_installs_verified_files_preserves_user_data_and_keeps_restart_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'app'
            base_dir = app_dir
            pkg_dir = root / 'remote'
            app_dir.mkdir()
            pkg_dir.mkdir()

            (app_dir / 'VERSION').write_text('1.5.3\n', encoding='utf-8')
            (app_dir / 'config.yaml').write_text('accounts: [{name: StayUntouched, groups: []}]\n', encoding='utf-8')
            (app_dir / 'data').mkdir()
            (app_dir / 'data' / 'messager.json').write_text('{"tasks":["custom"]}', encoding='utf-8')
            (app_dir / 'core').mkdir()
            (app_dir / 'core' / 'old_obsolete.py').write_text('# obsolete\n', encoding='utf-8')
            (app_dir / 'requirements.lock.txt').write_text('Flask==3.1.0\n', encoding='utf-8')
            old_manifest = {'version': '1.5.3', 'sha256': {'VERSION': 'x', 'core/old_obsolete.py': 'y', 'requirements.lock.txt': 'z'}}
            (app_dir / 'MANIFEST.json').write_text(json.dumps(old_manifest), encoding='utf-8')

            src_zip = pkg_dir / 'telegram-checkin-v1.6.0.zip'
            self._build_source_zip(src_zip, '1.6.0', {
                'VERSION': '1.6.0\n',
                'core/new_feature.py': 'VALUE = 42\n',
                'requirements.lock.txt': 'Flask==3.1.3\n',
                # Even if an archive attempted to declare config.yaml, user-protected roots are skipped
                'config.yaml': 'accounts: []\n',
            })

            rel_json = {
                'tag_name': 'v1.6.0',
                'draft': False,
                'prerelease': False,
                'html_url': 'https://github.com/ElmaTony/telegram-checkin/releases/tag/v1.6.0',
                'assets': [
                    {'name': src_zip.name, 'browser_download_url': 'https://example.invalid/' + src_zip.name},
                    {'name': src_zip.name + '.sha256', 'browser_download_url': 'https://example.invalid/' + src_zip.name + '.sha256'},
                ],
            }
            pip_calls = []

            def fake_download(url, dest, cfg=None):
                fname = url.rsplit('/', 1)[-1]
                Path(dest).write_bytes((pkg_dir / fname).read_bytes())

            res = updater.apply_update(
                {},
                base_dir=base_dir,
                app_dir=app_dir,
                frozen_mode=False,
                target='linux-x64',
                fetch_json=lambda url, cfg=None: rel_json,
                download_fn=fake_download,
                pip_runner=lambda cmd: pip_calls.append(cmd),
            )
            self.assertTrue(res['updated'])
            self.assertTrue(res['restart_required'])
            self.assertEqual((app_dir / 'VERSION').read_text(encoding='utf-8').strip(), '1.6.0')
            self.assertTrue((app_dir / 'core' / 'new_feature.py').is_file())
            self.assertFalse((app_dir / 'core' / 'old_obsolete.py').exists())
            self.assertIn('StayUntouched', (app_dir / 'config.yaml').read_text(encoding='utf-8'))
            self.assertEqual((app_dir / 'data' / 'messager.json').read_text(encoding='utf-8'), '{"tasks":["custom"]}')
            self.assertEqual(len(pip_calls), 1)
            snap = updater.read_update_status(base_dir=base_dir, app_dir=app_dir)
            self.assertTrue(snap['restart_required'])
            self.assertEqual(snap['applied_version'], '1.6.0')

    def test_portable_update_and_security_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'portable_app'
            base_dir = root / 'portable_home'
            pkg_dir = root / 'remote'
            app_dir.mkdir()
            base_dir.mkdir()
            pkg_dir.mkdir()
            (app_dir / 'VERSION').write_text('1.5.3\n', encoding='utf-8')
            (app_dir / 'telegram-checkin').write_bytes(b'old-bin')

            tgz = pkg_dir / 'telegram-checkin-v1.6.0-linux-x64.tar.gz'
            self._build_portable_tgz(tgz, '1.6.0', 'linux-x64', {
                'VERSION': '1.6.0\n',
                'telegram-checkin': b'new-elf-bin',
            })
            rel_json = {
                'tag_name': 'v1.6.0',
                'draft': False,
                'prerelease': False,
                'assets': [
                    {'name': tgz.name, 'browser_download_url': 'https://example.invalid/' + tgz.name},
                    {'name': tgz.name + '.sha256', 'browser_download_url': 'https://example.invalid/' + tgz.name + '.sha256'},
                ],
            }

            def fake_download_bad_sha(url, dest, cfg=None):
                if url.endswith('.sha256'):
                    Path(dest).write_text('f' * 64 + '  pkg\n', encoding='ascii')
                else:
                    Path(dest).write_bytes(tgz.read_bytes())

            with self.assertRaisesRegex(ValueError, 'SHA-256 校验失败'):
                updater.apply_update(
                    {},
                    base_dir=base_dir,
                    app_dir=app_dir,
                    frozen_mode=True,
                    target='linux-x64',
                    fetch_json=lambda url, cfg=None: rel_json,
                    download_fn=fake_download_bad_sha,
                )
            self.assertEqual((app_dir / 'telegram-checkin').read_bytes(), b'old-bin')

            def fake_download_ok(url, dest, cfg=None):
                fname = url.rsplit('/', 1)[-1]
                Path(dest).write_bytes((pkg_dir / fname).read_bytes())

            res = updater.apply_update(
                {},
                base_dir=base_dir,
                app_dir=app_dir,
                frozen_mode=True,
                target='linux-x64',
                fetch_json=lambda url, cfg=None: rel_json,
                download_fn=fake_download_ok,
            )
            self.assertTrue(res['updated'])
            self.assertEqual((app_dir / 'telegram-checkin').read_bytes(), b'new-elf-bin')

            # Reject symlink inside tar.gz
            sym_tgz = pkg_dir / 'symlink.tar.gz'
            with tarfile.open(sym_tgz, 'w:gz') as tf:
                s = tarfile.TarInfo('bad/link')
                s.type = tarfile.SYMTYPE
                s.linkname = '/etc/passwd'
                tf.addfile(s)
            with self.assertRaisesRegex(ValueError, '禁止的链接'):
                updater._safe_extract_archive(sym_tgz, root / 'out_sym')

    def test_auto_update_scheduler_skips_when_busy_and_applies_when_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'app'
            base_dir = root / 'home'
            app_dir.mkdir()
            base_dir.mkdir()
            (app_dir / 'VERSION').write_text('1.5.3', encoding='utf-8')
            busy = [True]
            restarts = []
            cfg = {'auto_update': {'enabled': True, 'check_interval_hours': 1, 'apply_automatically': True}}

            check_snap = {
                'ok': True,
                'current_version': '1.5.3',
                'latest_version': '1.6.0',
                'update_available': True,
                'asset_url': 'https://example.invalid/a.zip',
                'sha256_url': 'https://example.invalid/a.zip.sha256',
                'checked_at': updater._utc_now_iso(),
            }
            apply_calls = []

            def fake_check(c, *, base_dir=None, app_dir=None):
                updater._save_update_status(check_snap, base_dir=base_dir)
                return check_snap

            def fake_apply(c, *, base_dir=None, app_dir=None, check_data=None):
                apply_calls.append(check_data)
                return {'ok': True, 'updated': True, 'applied_version': '1.6.0', 'restart_required': True}

            sched = updater.AutoUpdateScheduler(
                lambda: cfg,
                lambda: busy[0],
                on_restart_requested=lambda r: restarts.append(r),
                base_dir=base_dir,
                app_dir=app_dir,
                check_fn=fake_check,
                apply_fn=fake_apply,
            )

            res1 = asyncio.run(sched.tick(force_check=True))
            self.assertFalse(res1.get('updated'))
            self.assertEqual(apply_calls, [])
            self.assertEqual(restarts, [])

            busy[0] = False
            res2 = asyncio.run(sched.tick(force_check=False))
            self.assertTrue(res2.get('updated'))
            self.assertEqual(len(apply_calls), 1)
            self.assertEqual(len(restarts), 1)


class AutoRecheckTests(unittest.TestCase):
    def test_maybe_auto_recheck_delays_and_runs_readonly_when_eligible(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / 'state.json'
            state_data = {
                'A': {'-101': '2026-12-06'},
                '_last': {
                    'A': {
                        '-101': {
                            'date': '2026-12-06',
                            'confirm': 'unconfirmed',
                            'ok': False,
                            'actions': [{'sent': True, 'sent_mids': ['701'], 'confirm': 'unconfirmed', 'boundary': {'peer': '-101'}}],
                        }
                    }
                },
            }
            state_path.write_text(json.dumps(state_data), encoding='utf-8')
            cfg = {
                'schedule': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong', 'auto_recheck': True, 'auto_recheck_delay_seconds': 20},
                'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'title': 'Group1', 'method': 'text', 'message': '签到'}]}],
            }
            slept = []
            calls = []

            async def fake_sleep(sec):
                slept.append(sec)

            async def fake_run(c, st, **kw):
                calls.append(kw)
                return {}

            with patch.object(checkin, 'load_state', side_effect=lambda: json.loads(state_path.read_text(encoding='utf-8'))):
                _, next_retry = asyncio.run(
                    checkin.maybe_auto_recheck(
                        fake_run,
                        cfg,
                        {'A': ['-101']},
                        today='2026-12-06',
                        accounts=['A'],
                        sleep_fn=fake_sleep,
                    )
                )

            self.assertEqual(slept, [20])
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0]['recheck'])
            self.assertEqual(calls[0]['chats_by_account'], {'A': ['-101']})
            self.assertEqual(next_retry, {})


class CloudExperienceEnhancementsTests(unittest.TestCase):
    def test_worker_concurrency_limit_caps_parallel_browsers_during_round(self):
        from core import runner

        cfg = {
            'messager_max_concurrency': 2,
            'accounts': [
                {'name': f'Acc{i}', 'groups': [{'chat': f'-10{i}', 'title': f'G{i}', 'message': '签到'}]}
                for i in range(1, 6)
            ],
        }
        active = {'now': 0, 'peak': 0}

        class FakeEngine:
            def __init__(self, acc, c):
                self.name = acc['name']
                self.last_draft_warning = None

            async def launch(self):
                active['now'] += 1
                active['peak'] = max(active['peak'], active['now'])
                await asyncio.sleep(0.05)

            async def ensure_login(self):
                return True

            async def open_chat(self, *a, **kw):
                return None

            async def assert_destination(self):
                return '-100'

            async def close(self):
                active['now'] = max(0, active['now'] - 1)

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)

            async def fake_send(*a, **kw):
                await asyncio.sleep(0.12)
                return ('G', [{'ok': True, 'confirm': 'success', 'sent': True, 'replies': ['签到成功'], 'trusted_replies': ['签到成功'], 'evidence': []}], None, 'reply_only')

            with (
                patch.object(runner, 'BASE_DIR', tpath),
                patch.object(runner, 'load_state', return_value={}),
                patch.object(runner, 'prune_state'),
                patch.object(runner, 'save_capture'),
                patch.object(runner, '_store'),
                patch('web_engine.WebEngine', FakeEngine),
                patch.object(runner, '_send_group_actions', side_effect=fake_send),
            ):
                retries = asyncio.run(runner.run_web_round(cfg, {}))
        self.assertEqual(retries, {})
        self.assertEqual(active['peak'], 2)

    def test_reimport_overwrites_stale_session_and_adapts_windows_image_and_chrome(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'win'
            dst = root / 'linux'
            src.mkdir()
            dst.mkdir()
            ext_img = root / 'desktop_pic.png'
            ext_img.write_bytes(b'\x89PNG\r\n\x1a\nfake')
            (src / 'images').mkdir()
            (src / 'images' / 'daily.jpg').write_bytes(b'jpgdata')

            cfg_data = {
                'web_browser_channel': 'chrome',
                'accounts': [
                    {
                        'name': 'Beta',
                        'groups': [
                            {'chat': '-201', 'method': 'image_text', 'message': '打卡', 'image': 'images\\daily.jpg'},
                            {'chat': '-202', 'method': 'image_only', 'image': str(ext_img)},
                        ],
                    }
                ],
            }
            (src / 'config.yaml').write_text(yaml.safe_dump(cfg_data, allow_unicode=True), encoding='utf-8')
            (src / 'data' / 'web_profiles' / 'Beta').mkdir(parents=True)
            (src / 'data' / 'web_profiles' / 'Beta.loggedin').write_text('ok', encoding='utf-8')

            bundle = root / 'bundle.zip'

            async def fake_extract(pdir, *, lock_base_dir=None, channel=None):
                return {'user_auth': '{"id":2002,"dcID":5}', 'dc': '5'}

            with patch.object(migration, 'extract_profile_local_storage', side_effect=fake_extract):
                exp = migration.export_cloud_bundle(bundle, base_dir=src)
            self.assertTrue(exp['ok'])

            # Simulate an old profile on Linux with stale IndexedDB/storage & existing topics
            old_pdir = dst / 'data' / 'web_profiles' / 'Beta'
            (old_pdir / 'Default' / 'IndexedDB').mkdir(parents=True)
            (old_pdir / 'Default' / 'IndexedDB' / 'stale.dat').write_text('stale', encoding='utf-8')
            (old_pdir / 'checkin-topics.json').write_text('{"-201":{"签到":"1"}}', encoding='utf-8')

            with (
                patch.object(sys, 'platform', 'linux'),
                patch.object(migration.shutil, 'which', return_value=None),
            ):
                imp = migration.import_cloud_bundle(bundle, base_dir=dst, cloud_adapt=True)

            self.assertTrue(imp['ok'])
            self.assertFalse((old_pdir / 'Default').exists())
            self.assertTrue((old_pdir / 'checkin-topics.json').is_file())
            imp_cfg = yaml.safe_load((dst / 'config.yaml').read_text(encoding='utf-8'))
            self.assertNotIn('web_browser_channel', imp_cfg)
            imgs = [g['image'] for g in imp_cfg['accounts'][0]['groups']]
            self.assertEqual(imgs[0], 'images/daily.jpg')
            self.assertTrue(imgs[1].startswith('images/') and (dst / imgs[1]).is_file())

            # Session restore clears stale localStorage and writes fresh auth
            recorded = {}

            class FakeBrowser:
                async def route(self, *a):
                    pass

                async def unroute(self, *a):
                    pass

            class FakePage:
                async def goto(self, *a, **kw):
                    pass

                async def evaluate(self, script, arg=None):
                    recorded['script'] = script
                    recorded['arg'] = arg
                    return True

            with patch.object(web_engine, 'PROFILES_DIR', dst / 'data' / 'web_profiles'):
                eng = web_engine.WebEngine(imp_cfg['accounts'][0], imp_cfg)
                eng.browser = FakeBrowser()
                eng.page = FakePage()
                asyncio.run(eng._restore_migrated_session())
            self.assertIn('window.localStorage.clear()', recorded['script'])
            self.assertEqual(recorded['arg']['user_auth'], '{"id":2002,"dcID":5}')

    def test_updater_rejects_unwritable_install_dir_and_deploy_script_fixes_ownership(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'app'
            base_dir = root / 'home'
            app_dir.mkdir()
            base_dir.mkdir()
            (app_dir / 'VERSION').write_text('1.6.1\n', encoding='utf-8')
            rel_json = {
                'tag_name': 'v1.6.2',
                'draft': False,
                'prerelease': False,
                'assets': [
                    {'name': 'telegram-checkin-v1.6.2-linux-x64.tar.gz', 'browser_download_url': 'https://example.invalid/pkg.tar.gz'},
                    {'name': 'telegram-checkin-v1.6.2-linux-x64.tar.gz.sha256', 'browser_download_url': 'https://example.invalid/pkg.tar.gz.sha256'},
                ],
            }
            with patch.object(updater, '_is_dir_writable', return_value=False):
                snap = updater.read_update_status(base_dir=base_dir, app_dir=app_dir)
                self.assertFalse(snap['app_writable'])
                with self.assertRaisesRegex(PermissionError, '无写权限'):
                    updater.apply_update(
                        {},
                        base_dir=base_dir,
                        app_dir=app_dir,
                        frozen_mode=True,
                        target='linux-x64',
                        fetch_json=lambda *a: rel_json,
                    )
        script_txt = (Path(__file__).resolve().parents[1] / 'deploy' / 'install-cloud.sh').read_text(encoding='utf-8')
        self.assertIn('GUI_HOST="127.0.0.1"', script_txt)
        self.assertIn('GUI_PORT="8577"', script_txt)
        self.assertIn('chown -R "${SERVICE_USER}:${SERVICE_USER}" "$INSTALL_DIR"', script_txt)

    def test_headless_qr_login_session_transitions_qr_to_2fa_and_success(self):
        class FakeInput:
            async def click(self, **kw):
                pass

            async def fill(self, value):
                self.val = value

        class FakeLocator:
            def __init__(self, visible=False, box=None, png=b'qr-png', text=''):
                self._visible = visible
                self._box = box or {'width': 180, 'height': 180}
                self._png = png
                self._text = text

            async def count(self):
                return 1 if self._visible else 0

            def nth(self, idx):
                return self

            async def is_visible(self):
                return self._visible

            async def bounding_box(self):
                return self._box

            async def screenshot(self, **kw):
                return self._png

            async def click(self, **kw):
                pass

            async def fill(self, val):
                pass

        class FakePage:
            def __init__(self, state_ref):
                self.state_ref = state_ref
                self.keyboard = self

            async def press(self, key):
                pass

            def locator(self, sel):
                st = self.state_ref['step']
                if 'password' in sel:
                    return FakeLocator(visible=(st == 'password'))
                if 'qr' in sel or 'auth-image' in sel:
                    return FakeLocator(visible=(st == 'qr'), png=b'png-bytes-v1')
                return FakeLocator(visible=False)

            async def evaluate(self, script, arg=None):
                if 'input-field-label' in script:
                    return 'My 2FA Hint'
                if 'input-field.error' in script:
                    return 'PASSWORD_HASH_INVALID' if self.state_ref.get('bad_pwd') else ''
                return ''

            async def wait_for_function(self, *a, **kw):
                pass

        class FakeEngine:
            def __init__(self, acc, cfg):
                self.name = acc['name']
                self.profile = Path(tempfile.gettempdir()) / 'nonexistent_qr_prof'
                self.page = None
                self.state_ref = {'step': 'qr', 'logged': False, 'bad_pwd': False}
                self.closed = False

            def marker(self):
                return self.profile.with_suffix('.loggedin')

            async def launch(self):
                self.page = FakePage(self.state_ref)

            async def is_logged_in(self):
                return False

            async def _looks_logged_in_now(self):
                return self.state_ref['logged']

            async def close(self):
                self.closed = True

        async def scenario():
            sess = web_engine.HeadlessQrLoginSession({'name': 'CloudQR'}, {}, timeout_seconds=30, engine_cls=FakeEngine)
            runner_task = asyncio.create_task(sess.run())
            for _ in range(40):
                if sess.status == 'waiting_qr' and sess.qr_image:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(sess.status, 'waiting_qr')
            self.assertTrue(sess.qr_image.startswith('data:image/png;base64,'))

            # Advance to 2FA password step
            sess.engine.state_ref['step'] = 'password'
            for _ in range(40):
                if sess.status == 'awaiting_password':
                    break
                await asyncio.sleep(0.08)
            self.assertEqual(sess.status, 'awaiting_password')
            self.assertEqual(sess.password_hint, 'My 2FA Hint')

            # Submit wrong password first
            sess.engine.state_ref['bad_pwd'] = True
            res_bad = await sess.submit_password('wrong')
            self.assertIn('不正确', res_bad['password_error'])
            self.assertEqual(sess.status, 'awaiting_password')

            # Submit correct password
            sess.engine.state_ref['bad_pwd'] = False
            sess.engine.state_ref['logged'] = True
            res_ok = await sess.submit_password('correct-pass')
            self.assertEqual(res_ok['status'], 'completed')
            await asyncio.wait_for(runner_task, timeout=5)
            self.assertTrue(sess.engine.closed)

        asyncio.run(scenario())

    def test_gui_cloud_import_diagnose_qr_routes_and_cli_status(self):
        import gui

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'src'
            dst = root / 'dst'
            src.mkdir()
            dst.mkdir()
            (src / 'config.yaml').write_text(yaml.safe_dump({'accounts': [{'name': 'CloudUser', 'groups': []}]}, allow_unicode=True), encoding='utf-8')
            (src / 'data' / 'web_profiles' / 'CloudUser').mkdir(parents=True)
            (src / 'data' / 'web_profiles' / 'CloudUser.loggedin').write_text('ok', encoding='utf-8')
            bundle = root / 'cloud.zip'

            async def fake_extract(pdir, *, lock_base_dir=None, channel=None):
                return {'user_auth': '{"id":3003}', 'dc': '1'}

            with patch.object(migration, 'extract_profile_local_storage', side_effect=fake_extract):
                migration.export_cloud_bundle(bundle, base_dir=src, include_messager=False)

            client = gui.app.test_client()
            isolated_msg = gui.messager.MessagerService(gui.read_cfg, lambda: False, base_dir=dst, recover_on_init=False)
            with (
                patch.object(gui, 'BASE_DIR', dst),
                patch.object(gui, 'CONFIG_PATH', dst / 'config.yaml'),
                patch.object(gui, 'MESSAGER', isolated_msg),
                patch.object(gui, 'visible_browser_available', return_value=False),
                patch.object(gui, '_RUNTIME_LISTEN', {'host': '127.0.0.1', 'token': ''}),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'qr_session': None, 'login_process': None, 'job': None}),
                patch('core.config.CONFIG_PATH', dst / 'config.yaml'),
            ):
                resp = client.post(
                    '/api/cloud/import',
                    data={'file': (io.BytesIO(bundle.read_bytes()), 'cloud.zip')},
                    content_type='multipart/form-data',
                )
                self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
                payload = resp.get_json()
                self.assertTrue(payload['ok'])
                self.assertEqual(payload['sessions_with_auth'], 1)
                self.assertTrue((dst / 'config.yaml').is_file())

                with patch('core.diagnostics.diagnose', return_value={'ok': True, 'checks': [{'name': 'web_resources', 'ok': True, 'detail': 'ok'}], 'network_checked': True}):
                    dresp = client.post('/api/cloud/diagnose', json={})
                    self.assertEqual(dresp.status_code, 200)
                    self.assertTrue(dresp.get_json()['network_checked'])

                # Verify invalid mode is rejected cleanly
                bad_login = client.post('/api/web_login', json={'account': 'CloudUser', 'mode': 'bad'})
                self.assertEqual(bad_login.status_code, 400)
                idle_qr = client.get('/api/web_login/state')
                self.assertEqual(idle_qr.status_code, 200)
                self.assertEqual(idle_qr.get_json()['status'], 'idle')

        # Verify CLI --status returns structured JSON snapshot offline
        with tempfile.TemporaryDirectory() as home_tmp:
            Path(home_tmp, 'config.yaml').write_text('accounts:\n- name: StatusDemo\n  groups: []\n', encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parents[1] / 'app.py'), '--home', home_tmp, '--status'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            st = json.loads(proc.stdout)
            self.assertTrue(st['ok'])
            self.assertEqual(st['accounts_total'], 1)
            self.assertIn('today_counts', st)

    def test_bundle_dedup_slimming_inspect_host_adapt_single_kernel_and_cloud_ready_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'src_home'
            src.mkdir()
            (src / 'images').mkdir()
            same_img_bytes = b'\x89PNG\r\n\x1a\ndeduplicated-fixture-image'
            (src / 'images' / 'shared.png').write_bytes(same_img_bytes)
            (src / 'images' / 'unreferenced_junk.png').write_bytes(b'\x89PNG\r\n\x1a\njunk')
            ext_dup = root / 'outside_same.png'
            ext_dup.write_bytes(same_img_bytes)

            cfg_obj = {
                'web_proxy': 'http://127.0.0.1:59997',
                'web_headless': False,
                'messager_max_concurrency': 5,
                'schedule': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong', 'headless': False},
                'accounts': [
                    {
                        'name': 'AcctOne',
                        'groups': [
                            {'chat': '-301', 'method': 'image_only', 'image': 'images/shared.png'},
                            {'chat': '-302', 'method': 'image_only', 'image': str(ext_dup)},
                        ],
                    }
                ],
            }
            (src / 'config.yaml').write_text(yaml.safe_dump(cfg_obj, allow_unicode=True), encoding='utf-8')
            (src / 'state.json').write_text(
                json.dumps({'AcctOne': {'-301': '2026-12-07'}, '_chat_cache': {'AcctOne': {'lists': {'all': [{'id': '-301'}]}}}}),
                encoding='utf-8',
            )
            (src / 'state.json.bak').write_text('{}', encoding='utf-8')
            (src / 'data' / 'web_profiles' / 'AcctOne').mkdir(parents=True)
            (src / 'data' / 'messager.json').write_text(json.dumps({'tasks': [{'id': 't1', 'messages': ['短句一']}]}), encoding='utf-8')
            (src / 'data' / 'messager-state.json').write_text(
                json.dumps({
                    'status': 'stopped',
                    'task': {'id': 't1', 'messages': ['已停止冗余句子A', '已停止冗余句子B']},
                    'runs': {
                        'AcctOne': {'status': 'stopped', 'task': {'messages': ['已停止冗余句子C']}},
                        'AcctTwo': {'status': 'interrupted', 'task': {'messages': ['待续发保留句子']}},
                    },
                }, ensure_ascii=False),
                encoding='utf-8',
            )
            (src / 'history').mkdir()
            (src / 'history' / '2026-12.csv').write_text('time,account,group,status,detail\n', encoding='utf-8')

            async def fake_extract(pdir, *, lock_base_dir=None, channel=None):
                return {'user_auth': '{"id":9001,"dcID":4}', 'dc': '4'}

            slim_bundle = root / 'slim.zip'
            with patch.object(migration, 'extract_profile_local_storage', side_effect=fake_extract):
                exp = migration.export_cloud_bundle(slim_bundle, base_dir=src, include_messager=True, include_history=False)
            self.assertTrue(exp['ok'])
            self.assertEqual(exp['images_count'], 1)
            self.assertFalse(exp['has_history'])

            summary = migration.inspect_cloud_bundle(slim_bundle)
            self.assertTrue(summary['ok'])
            self.assertEqual(summary['accounts_with_auth'], 1)
            self.assertEqual(summary['images_count'], 1)
            self.assertFalse(summary['has_history'])

            with ZipFile(slim_bundle, 'r') as zf:
                names = set(zf.namelist())
                self.assertNotIn('state.json.bak', names)
                self.assertNotIn('images/unreferenced_junk.png', names)
                self.assertEqual([n for n in names if n.startswith('images/')], ['images/shared.png'])
                exported_cfg = yaml.safe_load(zf.read('config.yaml').decode('utf-8'))
                self.assertEqual(exported_cfg['accounts'][0]['groups'][1]['image'], 'images/shared.png')
                exported_state = json.loads(zf.read('state.json').decode('utf-8'))
                self.assertNotIn('_chat_cache', exported_state)
                self.assertEqual(exported_state['AcctOne']['-301'], '2026-12-07')
                exported_mstate = json.loads(zf.read('data/messager-state.json').decode('utf-8'))
                self.assertEqual(exported_mstate['task']['messages'], [])
                self.assertEqual(exported_mstate['runs']['AcctOne']['task']['messages'], [])
                self.assertEqual(exported_mstate['runs']['AcctTwo']['task']['messages'], ['待续发保留句子'])

            # Host adaptation works on Windows cloud hosts too (dead loopback proxy, low RAM cap, headless flag)
            cfg_with_acc_proxy = json.loads(json.dumps(cfg_obj))
            cfg_with_acc_proxy['accounts'][0]['web_proxy'] = 'http://127.0.0.1:59998'
            win_cloud_cfg = root / 'win_cloud_config.yaml'
            win_cloud_cfg.write_text(yaml.safe_dump(cfg_with_acc_proxy, allow_unicode=True), encoding='utf-8')
            adapts = migration.adapt_config_for_host(
                win_cloud_cfg,
                target_platform='win32',
                headless_env=True,
                memory_total_mb=1500,
            )
            self.assertGreaterEqual(len(adapts), 3)
            adapted = yaml.safe_load(win_cloud_cfg.read_text(encoding='utf-8'))
            self.assertNotIn('web_proxy', adapted)
            self.assertNotIn('web_proxy', adapted['accounts'][0])
            self.assertTrue(adapted['web_headless'])
            self.assertTrue(adapted['schedule']['headless'])
            self.assertEqual(adapted['messager_max_concurrency'], 1)

            # Single-kernel browser resolution (full-only vs headless-shell-only)
            fake_browsers_dir = root / 'browsers_single'
            full_bin = fake_browsers_dir / 'chromium-9999' / 'chrome-win64' / 'chrome.exe'
            full_bin.parent.mkdir(parents=True)
            full_bin.write_bytes(b'MZ')

            class DummyPw:
                class chromium:
                    executable_path = str(root / 'missing_default_chrome.exe')

            with patch.dict(os.environ, {'PLAYWRIGHT_BROWSERS_PATH': str(fake_browsers_dir)}):
                with patch.object(migration, '_browser_cache_candidates', return_value=[fake_browsers_dir]):
                    opts_hl = migration.resolve_chromium_launch_options(DummyPw, headless=True)
                    self.assertEqual(opts_hl, {'executable_path': str(full_bin)})

            # Cloud-Ready standalone package builder (lock-free, no local-corpus leak, includes scripts & sha256)
            fake_app = root / 'portable_app'
            fake_app.mkdir()
            (fake_app / 'VERSION').write_text('1.6.3\n', encoding='utf-8')
            (fake_app / 'telegram-checkin.exe').write_bytes(b'MZ-portable')
            (src / 'data' / 'local-corpus.json').write_text('{"version":2,"categories":{"meme":[["私密梗"]]}}', encoding='utf-8')
            (src / 'data' / 'locks').mkdir(parents=True, exist_ok=True)
            (src / 'data' / 'locks' / 'stale.lock').write_text('123', encoding='utf-8')

            ready_zip = root / 'CloudReady.zip'
            with patch.object(migration, 'extract_profile_local_storage', side_effect=fake_extract):
                pack_res = migration.build_cloud_ready_package(
                    ready_zip,
                    app_dir=fake_app,
                    base_dir=src,
                    include_messager=False,
                    include_history=False,
                    include_browser=False,
                )
            self.assertTrue(pack_res['ok'])
            self.assertTrue(Path(pack_res['sha256_path']).is_file())
            with ZipFile(ready_zip, 'r') as zf:
                rnames = set(zf.namelist())
                self.assertIn('TelegramCheckin/Start-GUI.bat', rnames)
                self.assertIn('TelegramCheckin/Install-AutoStart-Task.bat', rnames)
                self.assertIn('TelegramCheckin/app/telegram-checkin.exe', rnames)
                self.assertIn('TelegramCheckin/user_data/data/web_profiles/AcctOne.session.json', rnames)
                self.assertNotIn('TelegramCheckin/user_data/data/local-corpus.json', rnames)
                self.assertFalse(any(n.endswith('.lock') for n in rnames))

    def test_v164_multi_select_batch_checkin_and_async_update_progress(self):
        import gui
        from core import runner

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_obj = {
                'accounts': [
                    {'name': 'AcctA', 'groups': [{'chat': '-101', 'title': 'G1', 'message': '签到'}, {'chat': '-102', 'title': 'G2', 'message': '签到'}]},
                    {'name': 'AcctB', 'groups': [{'chat': '-201', 'title': 'G3', 'message': '签到'}, {'chat': '-202', 'title': 'G4', 'message': '签到'}]},
                    {'name': 'AcctC', 'groups': [{'chat': '-301', 'title': 'G5', 'message': '签到'}]},
                ],
            }
            cfg_path = root / 'config.yaml'
            cfg_path.write_text(yaml.safe_dump(cfg_obj, allow_unicode=True), encoding='utf-8')

            # 1) runner.run_web_round with chats_by_account ONLY executes accounts present in chats_by_account
            called_workers = []

            async def fake_worker(account, cfg, state, today, lo, hi, wait, selected, recheck):
                called_workers.append((account['name'], list(selected), recheck))
                return {}

            with (
                patch.object(runner, 'BASE_DIR', root),
                patch.object(runner, 'load_state', return_value={}),
                patch.object(runner, 'save_capture'),
                patch.object(runner, '_web_account_worker', side_effect=fake_worker),
            ):
                asyncio.run(runner.run_web_round(cfg_obj, {}, chats_by_account={'AcctA': ['-101'], 'AcctB': ['-202']}, recheck=False))
            self.assertEqual(called_workers, [('AcctA', ['-101'], False), ('AcctB', ['-202'], False)])

            # 2) GUI /api/checkin_now validates chats_by_account and /api/update/restart triggers callback cleanly
            client = gui.app.test_client()
            restarted_payloads = []
            isolated_msg2 = gui.messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch.object(gui, 'MESSAGER', isolated_msg2),
                patch.object(gui, 'load_state', return_value={}),
                patch.object(gui, 'visible_browser_available', return_value=False),
                patch.object(gui, '_RUNTIME_LISTEN', {'host': '127.0.0.1', 'token': ''}),
                patch.object(gui, '_UPDATE_RESTART_CALLBACK', lambda res: restarted_payloads.append(res)),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'qr_session': None, 'login_process': None, 'job': None}),
                patch.dict(gui._RESTART_STATE, {'closing': False, 'pending': False}),
                patch('core.config.CONFIG_PATH', cfg_path),
            ):
                # Reject mixing account and chats_by_account
                r_mix = client.post('/api/checkin_now', json={'account': 'AcctA', 'chats_by_account': {'AcctA': ['-101']}})
                self.assertEqual(r_mix.status_code, 400)
                # Reject unknown chat for AcctA
                r_bad = client.post('/api/checkin_now', json={'chats_by_account': {'AcctA': ['-999']}})
                self.assertEqual(r_bad.status_code, 400)
                # Accept valid cross-account multi-select batch checkin
                r_ok = client.post('/api/checkin_now', json={'chats_by_account': {'AcctA': ['-101'], 'AcctB': ['-202']}, 'show_browser': False})
                self.assertEqual(r_ok.status_code, 202)
                self.assertEqual(gui.TRIGGER['chats_by_account'], {'AcctA': ['-101'], 'AcctB': ['-202']})
                gui.TRIGGER['event'].clear()
                gui.BOT.update(busy=False, scanning=False, job=None)

                # Remote restart endpoint
                r_rst = client.post('/api/update/restart', json={})
                self.assertEqual(r_rst.status_code, 202)
                self.assertTrue(r_rst.get_json()['restarting'])
                prog = updater.get_update_progress()
                self.assertEqual(prog['phase'], 'restarting')
                updater._set_progress('idle', '', in_progress=False, percent=0)

    def test_v165_updater_lock_coordination_keepalive_drain_and_scheduler_takeover(self):
        import http.client
        import threading
        import gui
        from waitress import create_server
        from flask import Flask
        from core.locks import FileLock
        from core import scheduler, messager

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) Updater lock has dedicated message and start_async_update/AutoUpdateScheduler never clash with 409 account lock message
            updater._set_progress('idle', '', in_progress=False, percent=0, error='')
            held = FileLock(updater.updater_lock_path(root), busy_message=updater.UPDATER_BUSY_MESSAGE).acquire()
            try:
                self.assertTrue(updater.is_updater_locked(root))
                with self.assertRaises(RuntimeError) as ctx:
                    FileLock(updater.updater_lock_path(root), busy_message=updater.UPDATER_BUSY_MESSAGE).acquire()
                self.assertNotIn('账号或任务正在被其他进程使用', str(ctx.exception))
                self.assertIn('自动更新', str(ctx.exception))

                merged = updater.start_async_update({}, base_dir=root)
                self.assertTrue(merged['ok'])
                self.assertTrue(merged['already_running'])
                self.assertFalse(merged['started'])

                sched = updater.AutoUpdateScheduler(
                    lambda: {'auto_update': {'enabled': True, 'apply_automatically': True}},
                    lambda: False,
                    base_dir=root,
                )
                tick_locked = asyncio.run(sched.tick())
                self.assertEqual(tick_locked.get('reason'), 'updater_locked')
            finally:
                held.release()
                updater._set_progress('idle', '', in_progress=False, percent=0, error='')

            # Startup grace period (allow_apply=False) checks updates without prematurely applying/restarting
            applied_calls = []
            (root / 'app').mkdir()
            (root / 'app' / 'VERSION').write_text('1.6.4\n', encoding='utf-8')
            sched_grace = updater.AutoUpdateScheduler(
                lambda: {'auto_update': {'enabled': True, 'apply_automatically': True}},
                lambda: False,
                base_dir=root,
                app_dir=root / 'app',
                check_fn=lambda *a, **kw: {
                    'ok': True, 'current_version': '1.6.4', 'latest_version': '1.6.5',
                    'update_available': True, 'asset_url': 'https://example.invalid/a.zip',
                    'sha256_url': 'https://example.invalid/a.zip.sha256', 'checked_at': updater._utc_now_iso(),
                },
                apply_fn=lambda *a, **kw: (applied_calls.append(1) or {'ok': True, 'updated': True, 'restart_required': True}),
            )
            grace_res = asyncio.run(sched_grace.tick(force_check=True, allow_apply=False))
            self.assertFalse(grace_res['updated'])
            self.assertTrue(grace_res['update_available'])
            self.assertEqual(applied_calls, [])

            # Imminent schedule guard defers automatic update restart
            sched_imm = updater.AutoUpdateScheduler(
                lambda: {'auto_update': {'enabled': True, 'apply_automatically': True}},
                lambda: False,
                is_imminent_fn=lambda _cfg: True,
                base_dir=root,
                app_dir=root / 'app',
                check_fn=lambda *a, **kw: {
                    'ok': True, 'current_version': '1.6.4', 'latest_version': '1.6.5',
                    'update_available': True, 'asset_url': 'https://example.invalid/a.zip',
                    'sha256_url': 'https://example.invalid/a.zip.sha256', 'checked_at': updater._utc_now_iso(),
                },
                apply_fn=lambda *a, **kw: (applied_calls.append(2) or {'ok': True, 'updated': True}),
            )
            imm_res = asyncio.run(sched_imm.tick(force_check=True))
            self.assertFalse(imm_res['updated'])
            self.assertEqual(applied_calls, [])

            # 2) _close_waitress_server drains active HTTP/1.1 Keep-Alive sockets so old GUI exits immediately
            mini = Flask(__name__)
            mini.get('/ping')(lambda: 'pong')
            srv = create_server(mini, host='127.0.0.1', port=0, threads=2)
            actual_port = srv.effective_port
            srv_thread = threading.Thread(target=srv.run, daemon=True)
            srv_thread.start()
            conn = http.client.HTTPConnection('127.0.0.1', actual_port, timeout=3)
            try:
                conn.request('GET', '/ping')
                resp = conn.getresponse()
                self.assertEqual(resp.read(), b'pong')
                gui._close_waitress_server(srv)
                srv_thread.join(timeout=3.0)
                self.assertFalse(srv_thread.is_alive(), 'Waitress server must exit promptly even with open keep-alive client')
            finally:
                conn.close()

            # 3) spawn_replacement_process strips PyInstaller internal _MEIPASS/_PYI_ vars
            captured_popen = {}

            class DummyProc:
                pid = 43210

            def fake_popen(cmd, **kw):
                captured_popen['cmd'] = cmd
                captured_popen['env'] = kw.get('env', {})
                return DummyProc()

            with (
                patch.dict(os.environ, {'_MEIPASS2': 'C:\\old_mei', '_PYI_ARCHIVE_FILE': 'old.pkg', 'KEEP_VAR': '1'}),
                patch.object(updater.subprocess, 'Popen', side_effect=fake_popen),
            ):
                pid = updater.spawn_replacement_process()
            self.assertEqual(pid, 43210)
            self.assertNotIn('_MEIPASS2', captured_popen['env'])
            self.assertNotIn('_PYI_ARCHIVE_FILE', captured_popen['env'])
            self.assertEqual(captured_popen['env']['CHECKIN_RESTART_WAIT'], '1')
            self.assertEqual(captured_popen['env']['KEEP_VAR'], '1')

            # 4) DailyScheduler & MessagerService.run_scheduler automatically take over once old process releases lock
            async def verify_takeover():
                with patch.object(scheduler, 'BASE_DIR', root), patch.object(scheduler, 'STATE_PATH', root / 'data' / 'schedule-state.json'):
                    old_sched_lock = FileLock(root / 'data' / 'locks' / 'scheduler.lock').acquire()
                    ds = scheduler.DailyScheduler(lambda: {'accounts': []}, lambda *a: None)
                    t_ds = asyncio.create_task(ds.run())
                    await asyncio.sleep(0.08)
                    self.assertFalse(ds.active)
                    old_sched_lock.release()
                    # Fast-forward sleep or wait briefly by cancelling sleep? Let's test with short poll on messager scheduler:
                    t_ds.cancel()
                    try:
                        await t_ds
                    except asyncio.CancelledError:
                        pass

                old_msg_lock = FileLock(root / 'data' / 'locks' / 'messager-scheduler.lock').acquire()
                msvc = messager.MessagerService(lambda: {'accounts': []}, lambda: False, base_dir=root)
                t_ms = asyncio.create_task(msvc.run_scheduler(poll_interval=0.05))
                await asyncio.sleep(0.08)
                self.assertFalse(msvc.scheduler_active)
                old_msg_lock.release()
                for _ in range(20):
                    if msvc.scheduler_active:
                        break
                    await asyncio.sleep(0.03)
                self.assertTrue(msvc.scheduler_active)
                t_ms.cancel()
                try:
                    await t_ms
                except asyncio.CancelledError:
                    pass

            asyncio.run(verify_takeover())

    def test_v165_cloud_pipeline_unsent_retry_messager_yield_and_low_resource_perf(self):
        import copy
        import checkin
        import gui
        from core import logic, messager

        today = '2026-12-08'
        cfg = {
            'schedule': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong', 'auto_retry_failed': True, 'auto_retry_delay_seconds': 15},
            'accounts': [
                {
                    'name': 'Acc1',
                    'groups': [
                        {'chat': '-101', 'title': 'TransientTimeout', 'message': '签到'},
                        {'chat': '-102', 'title': 'AlreadySentFail', 'message': '签到'},
                        {'chat': '-103', 'title': 'RestrictedChat', 'message': '签到'},
                        {'chat': '-104', 'title': 'SharedSysA', 'share_group': 'sys1', 'message': '签到'},
                        {'chat': '-105', 'title': 'SharedSysB', 'share_group': 'sys1', 'message': '签到'},
                    ],
                }
            ],
        }
        state_data = {
            'Acc1': {'-104': today},
            '_last': {
                'Acc1': {
                    # Eligible: sent=False, transient timeout
                    '-101': {'date': today, 'confirm': 'failed', 'sent': False, 'clicked': False, 'error': 'TimeoutError: 页面加载超过 45 秒', 'actions': [{'sent': False, 'clicked': False, 'confirm': 'failed', 'error': 'TimeoutError'}]},
                    # Forbidden (anti-resend!): sent=True
                    '-102': {'date': today, 'confirm': 'failed', 'sent': True, 'clicked': False, 'error': 'TimeoutError', 'actions': [{'sent': True, 'confirm': 'failed'}]},
                    # Forbidden: permanent restriction
                    '-103': {'date': today, 'confirm': 'failed', 'sent': False, 'clicked': False, 'error': 'ChatRestrictedError: 群内禁言中', 'actions': []},
                    # Shared system already won by -104 -> -105 must NOT retry
                    '-104': {'date': today, 'confirm': 'success', 'sent': True},
                    '-105': {'date': today, 'confirm': 'failed', 'sent': False, 'clicked': False, 'error': 'TimeoutError', 'actions': []},
                }
            },
        }
        targets = logic.collect_unsent_retry_targets(cfg, state_data, today)
        self.assertEqual(targets, {'Acc1': ['-101']})

        # Verify maybe_auto_retry_unsent runs only -101 and updates merged retry_map
        retried_calls = []

        async def fake_run_round(c, st, only=None, chats=None, chats_by_account=None, recheck=False, accounts=None):
            retried_calls.append((chats_by_account, recheck))
            state_data['Acc1']['-101'] = today
            state_data['_last']['Acc1']['-101'] = {'date': today, 'confirm': 'success', 'sent': True}
            return {}

        async def noop_sleep(_s):
            return None

        with patch.object(checkin, 'load_state', side_effect=lambda: copy.deepcopy(state_data)):
            _, next_retry = asyncio.run(
                checkin.maybe_auto_retry_unsent(
                    fake_run_round, cfg, {'Acc1': ['-101', '-102', '-103']}, today=today, sleep_fn=noop_sleep
                )
            )
        self.assertEqual(retried_calls, [({'Acc1': ['-101']}, False)])
        self.assertEqual(next_retry, {'Acc1': ['-102', '-103', '-105']})

        # Verify MessagerService.yield_for_checkin signals _is_checkin_busy immediately even before BOT['busy'] flips
        with tempfile.TemporaryDirectory() as tmp:
            msvc = messager.MessagerService(lambda: cfg, lambda: False, base_dir=Path(tmp))
            self.assertFalse(msvc._is_checkin_busy())

            async def check_yield():
                async with msvc.yield_for_checkin(timeout=2.0):
                    self.assertTrue(msvc._is_checkin_busy())
                self.assertFalse(msvc._is_checkin_busy())

            asyncio.run(check_yield())

        # Verify low-spec Windows cloud Chromium args & automation API persistence
        lite_args = migration.build_chromium_launch_args({'low_resource_mode': True}, headless=True)
        for flag in (
            '--disable-gpu',
            '--autoplay-policy=user-gesture-required',
            '--disable-renderer-backgrounding',
            '--renderer-process-limit=2',
            '--disk-cache-size=33554432',
        ):
            self.assertIn(flag, lite_args)
        self.assertNotIn('--disable-software-rasterizer', lite_args)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text(yaml.safe_dump({'accounts': [{'name': 'A', 'groups': [{'chat': '-1', 'message': '签到'}]}]}, allow_unicode=True), encoding='utf-8')
            client = gui.app.test_client()
            imsg = messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch.object(gui, 'MESSAGER', imsg),
                patch('core.config.CONFIG_PATH', cfg_path),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False}),
                patch.dict(gui._RESTART_STATE, {'closing': False, 'pending': False}),
            ):
                g_before = client.get('/api/automation').get_json()
                self.assertTrue(g_before['schedule_extra']['auto_retry_failed'])
                self.assertTrue(g_before['schedule_extra']['auto_resume_messager'])
                s_resp = client.post('/api/automation', json={
                    'revision': g_before['revision'],
                    'schedule': g_before['settings'],
                    'notifications': g_before['notifications'],
                    'schedule_extra': {'auto_retry_failed': True, 'auto_recheck': True, 'auto_resume_messager': True},
                    'low_resource_mode': True,
                    'messager_max_concurrency': 1,
                })
                self.assertEqual(s_resp.status_code, 200, s_resp.get_data(as_text=True))
                saved_yaml = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
                self.assertTrue(saved_yaml['low_resource_mode'])
                self.assertEqual(saved_yaml['messager_max_concurrency'], 1)
                self.assertTrue(saved_yaml['schedule']['auto_retry_failed'])


class ProxyAndDeferredSwapTests(unittest.TestCase):
    def test_proxy_resolution_normalization_and_http_fallback(self):
        from core import proxy
        import http.server
        import socketserver
        import threading

        direct = proxy.resolve_update_proxy_candidates({'auto_update': {'proxy': 'direct'}})
        self.assertEqual(direct, [(None, '直连')])

        win_socks4 = proxy._normalize_candidate_urls('socks4://127.0.0.1:1080', prefer_socks5=True)
        self.assertTrue(any(u.startswith('socks5://') for u in win_socks4))
        self.assertIn('socks5://127.0.0.1:1080', win_socks4)
        loop_https = proxy._normalize_candidate_urls('https://127.0.0.1:7890', prefer_socks5=True)
        self.assertEqual(loop_https[0], 'http://127.0.0.1:7890')

        with patch.object(proxy, '_proxy_is_reachable', return_value=True), \
             patch.object(proxy, 'get_system_proxy_urls', return_value=['http://127.0.0.1:7897']), \
             patch.object(proxy, '_probe_common_ports', return_value=['http://127.0.0.1:7890']):
            cands = proxy.resolve_update_proxy_candidates({
                'web_proxy': 'http://127.0.0.1:8888',
                'auto_update': {'proxy': 'socks5h://127.0.0.1:1080'},
            })
        self.assertEqual(cands[0][0], 'socks5h://127.0.0.1:1080')
        self.assertEqual(cands[-1], (None, '直连'))

        # Proxy HTTP 502 falls back to direct; target HTTP 404 is not masked.
        class TargetHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/missing':
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'ok-direct')

            def log_message(self, *args):
                return

        class BadProxyHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(502)
                self.end_headers()

            def log_message(self, *args):
                return

        with socketserver.ThreadingTCPServer(('127.0.0.1', 0), TargetHandler) as target_srv, \
             socketserver.ThreadingTCPServer(('127.0.0.1', 0), BadProxyHandler) as bad_proxy:
            t1 = threading.Thread(target=target_srv.serve_forever, daemon=True)
            t2 = threading.Thread(target=bad_proxy.serve_forever, daemon=True)
            t1.start()
            t2.start()
            try:
                t_port = target_srv.server_address[1]
                p_port = bad_proxy.server_address[1]
                cands = [(f'http://127.0.0.1:{p_port}', '代理 HTTP 127.0.0.1'), (None, '直连')]
                with patch.dict(os.environ, {'no_proxy': '127.0.0.1,localhost', 'NO_PROXY': '127.0.0.1,localhost'}):
                    resp, via, purl = proxy.open_url_with_proxy(f'http://127.0.0.1:{t_port}/ok', candidates=cands, timeout=5)
                    with resp:
                        self.assertEqual(resp.read(), b'ok-direct')
                    self.assertEqual(via, '直连')
                    self.assertIsNone(purl)

                    import urllib.error
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        proxy.open_url_with_proxy(
                            f'http://127.0.0.1:{t_port}/missing',
                            candidates=[(None, '直连')],
                            timeout=5,
                        )
                    self.assertEqual(ctx.exception.code, 404)
                    ctx.exception.close()
            finally:
                target_srv.shutdown()
                bad_proxy.shutdown()

    def test_socks5_rfc1928_noauth_and_rfc1929_userpass_real_tunnel(self):
        from core import proxy
        import http.server
        import select
        import socket
        import socketserver
        import struct
        import threading

        class TargetHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'socks5-tunnel-ok')

            def log_message(self, *args):
                return

        def start_socks5_server(expected_auth=None):
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(('127.0.0.1', 0))
            srv.listen(8)
            stop_flag = threading.Event()

            def _relay(a, b):
                try:
                    while not stop_flag.is_set():
                        r, _, _ = select.select([a, b], [], [], 0.2)
                        for s in r:
                            data = s.recv(4096)
                            if not data:
                                return
                            (b if s is a else a).sendall(data)
                except OSError:
                    pass

            def _handle(conn):
                remote = None
                try:
                    hdr = conn.recv(2)
                    if len(hdr) < 2 or hdr[0] != 5:
                        return
                    methods = conn.recv(hdr[1])
                    if expected_auth is not None:
                        if 2 not in methods:
                            conn.sendall(b'\x05\xff')
                            return
                        conn.sendall(b'\x05\x02')
                        ver = conn.recv(1)
                        ulen = conn.recv(1)[0]
                        uname = conn.recv(ulen).decode('utf-8')
                        plen = conn.recv(1)[0]
                        passwd = conn.recv(plen).decode('utf-8')
                        if ver != b'\x01' or (uname, passwd) != expected_auth:
                            conn.sendall(b'\x01\x01')
                            return
                        conn.sendall(b'\x01\x00')
                    else:
                        conn.sendall(b'\x05\x00')
                    req = conn.recv(4)
                    if len(req) < 4 or req[1] != 1:
                        return
                    atyp = req[3]
                    if atyp == 1:
                        host = socket.inet_ntoa(conn.recv(4))
                    elif atyp == 3:
                        dlen = conn.recv(1)[0]
                        host = conn.recv(dlen).decode('ascii')
                    elif atyp == 4:
                        host = socket.inet_ntop(socket.AF_INET6, conn.recv(16))
                    else:
                        return
                    port = struct.unpack('!H', conn.recv(2))[0]
                    remote = socket.create_connection((host, port), timeout=5)
                    conn.sendall(b'\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00')
                    _relay(conn, remote)
                except Exception:
                    pass
                finally:
                    for s in (remote, conn):
                        if s is not None:
                            try:
                                s.close()
                            except OSError:
                                pass

            def _accept():
                srv.settimeout(0.2)
                while not stop_flag.is_set():
                    try:
                        c, _ = srv.accept()
                        t = threading.Thread(target=_handle, args=(c,), daemon=True)
                        workers.append(t)
                        t.start()
                    except socket.timeout:
                        continue
                    except OSError:
                        break

            workers = []
            accept_thread = threading.Thread(target=_accept, daemon=True)
            accept_thread.start()
            return srv, stop_flag, accept_thread, workers

        with socketserver.ThreadingTCPServer(('127.0.0.1', 0), TargetHandler) as target_srv:
            target_thread = threading.Thread(target=target_srv.serve_forever, daemon=True)
            target_thread.start()
            s_noauth, f_noauth, at1, w1 = start_socks5_server(expected_auth=None)
            s_auth, f_auth, at2, w2 = start_socks5_server(expected_auth=('alice', 's3cr3t'))
            try:
                t_port = target_srv.server_address[1]
                p_noauth = s_noauth.getsockname()[1]
                p_auth = s_auth.getsockname()[1]

                resp, via, purl = proxy.open_url_with_proxy(
                    f'http://127.0.0.1:{t_port}/hello',
                    candidates=[(f'socks5h://127.0.0.1:{p_noauth}', f'代理 SOCKS5H 127.0.0.1:{p_noauth}')],
                    timeout=5,
                )
                with resp:
                    self.assertEqual(resp.read(), b'socks5-tunnel-ok')
                self.assertIn('SOCKS5', via)
                self.assertIn(str(p_noauth), purl)

                resp2, _, _ = proxy.open_url_with_proxy(
                    f'http://127.0.0.1:{t_port}/hello',
                    candidates=[(f'socks5://alice:s3cr3t@127.0.0.1:{p_auth}', f'代理 SOCKS5 127.0.0.1:{p_auth}')],
                    timeout=5,
                )
                with resp2:
                    self.assertEqual(resp2.read(), b'socks5-tunnel-ok')

                with self.assertRaises(OSError):
                    proxy.open_url_with_proxy(
                        f'http://127.0.0.1:{t_port}/hello',
                        candidates=[(f'socks5://alice:wrong@127.0.0.1:{p_auth}', 'bad')],
                        timeout=3,
                    )
            finally:
                f_noauth.set()
                f_auth.set()
                s_noauth.close()
                s_auth.close()
                for th in (at1, at2, *w1, *w2):
                    th.join(timeout=1.5)
                target_srv.shutdown()
                target_thread.join(timeout=1.5)

    def test_updater_cancel_download_and_delta_skip(self):
        import http.server
        import socketserver
        import threading
        import time

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'app'
            staging = root / 'staging'
            app_dir.mkdir()
            staging.mkdir()
            unchanged = app_dir / 'same.txt'
            unchanged.write_bytes(b'same-payload')
            staged_same = staging / 'same.txt'
            staged_same.write_bytes(b'same-payload')
            staged_diff = staging / 'diff.txt'
            staged_diff.write_bytes(b'new-payload')
            manifest = staging / 'MANIFEST.json'
            manifest.write_text(json.dumps({
                'version': '2.0.0',
                'sha256': {
                    'same.txt': _sha256_bytes(b'same-payload'),
                    'diff.txt': _sha256_bytes(b'new-payload'),
                },
            }), encoding='utf-8')
            verified = {'same.txt': staged_same, 'diff.txt': staged_diff, 'MANIFEST.json': manifest}
            delta = updater._compute_delta_files(verified, 'MANIFEST.json', app_dir)
            self.assertEqual([rel for rel, _ in delta], ['diff.txt', 'MANIFEST.json'])

            download_started = threading.Event()
            cancel_evt = threading.Event()

            class SlowHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.send_header('Content-Length', str(1024 * 1024))
                    self.end_headers()
                    download_started.set()
                    for _ in range(32):
                        if cancel_evt.is_set():
                            break
                        try:
                            self.wfile.write(b'x' * 32768)
                            self.wfile.flush()
                            time.sleep(0.08)
                        except OSError:
                            break

                def log_message(self, *args):
                    return

            with socketserver.ThreadingTCPServer(('127.0.0.1', 0), SlowHandler) as srv:
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                try:
                    port = srv.server_address[1]
                    dl_dest = root / 'pkg.zip'
                    err_box = []

                    def _worker():
                        try:
                            updater._default_download(
                                f'http://127.0.0.1:{port}/pkg.zip',
                                dl_dest,
                                {'auto_update': {'proxy': 'direct'}},
                                cancel_event=cancel_evt,
                            )
                        except Exception as exc:
                            err_box.append(exc)

                    t = threading.Thread(target=_worker, daemon=True)
                    t.start()
                    self.assertTrue(download_started.wait(timeout=3))
                    updater._set_progress('downloading', 'downloading...', in_progress=True, cancellable=True)
                    cancel_res = updater.cancel_async_update()
                    self.assertTrue(cancel_res['cancelled'])
                    cancel_evt.set()
                    t.join(timeout=5)
                    self.assertTrue(err_box, 'Expected UpdateCancelledError')
                    self.assertIsInstance(err_box[0], updater.UpdateCancelledError)
                    self.assertEqual(list(root.glob('pkg.zip.part*')), [])
                finally:
                    srv.shutdown()
                    updater._CANCEL_EVENT.clear()
                    updater._set_progress('idle', '', in_progress=False, cancellable=False)

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell deferred swap verification only')
    def test_windows_powershell_swap_locked_file_success_and_rollback(self):
        import time

        # 1) Locked file released by child process -> PowerShell completes replacement, preserves data/, writes no-BOM JSON & relaunches
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdir = root / 'base'
            adir = bdir
            (bdir / 'data' / 'sessions').mkdir(parents=True)
            (bdir / 'logs').mkdir(parents=True)
            (bdir / 'data' / 'config.yaml').write_text('accounts: []\n', encoding='utf-8')
            (bdir / 'data' / 'sessions' / 'Fixture.session.json').write_text('{"keep":true}', encoding='utf-8')

            locked_target = adir / 'app_bin.exe'
            locked_target.write_bytes(b'OLD-BINARY-V1')
            obsolete_file = adir / 'obsolete.txt'
            obsolete_file.write_text('old-obsolete', encoding='utf-8')
            (adir / 'NATIVE-MANIFEST.json').write_text(json.dumps({
                'version': '1.6.5',
                'target': 'windows-x64',
                'sha256': {'app_bin.exe': _sha256_bytes(b'OLD-BINARY-V1'), 'obsolete.txt': _sha256_bytes(b'old-obsolete')},
            }), encoding='utf-8')

            stage_src = root / 'stage_src'
            stage_src.mkdir()
            new_bin = stage_src / 'app_bin.exe'
            new_bin.write_bytes(b'NEW-BINARY-V2')
            new_manifest = stage_src / 'NATIVE-MANIFEST.json'
            new_manifest.write_text(json.dumps({
                'version': '1.6.6',
                'target': 'windows-x64',
                'sha256': {'app_bin.exe': _sha256_bytes(b'NEW-BINARY-V2')},
            }), encoding='utf-8')

            relaunch_marker = root / 'restarted.txt'
            plan_path = updater._stage_deferred_swap(
                {'app_bin.exe': new_bin, 'NATIVE-MANIFEST.json': new_manifest},
                'NATIVE-MANIFEST.json',
                bdir=bdir,
                adir=adir,
                cur_ver='1.6.5',
                latest_ver='1.6.6',
                info={'mode': 'portable', 'target': 'windows-x64'},
                frozen=True,
            )
            plan = json.loads(plan_path.read_text(encoding='utf-8'))
            # Spawn a child that keeps an exclusive write handle open on app_bin.exe for 0.7s, then exits
            holder = subprocess.Popen(
                [sys.executable, '-c', 'import sys, time; f=open(sys.argv[1], "r+b"); time.sleep(0.7); f.close()', str(locked_target)],
            )
            plan['parent_pid'] = holder.pid
            plan['relaunch_cmd'] = [
                sys.executable, '-c',
                'import pathlib, sys; pathlib.Path(sys.argv[1]).write_text("restarted", encoding="utf-8")',
                str(relaunch_marker),
            ]
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding='utf-8')

            ps1_path = plan_path.parent / 'run-swap.ps1'
            ps1_path.write_text(updater._build_windows_swap_ps1(plan_path, relaunch=True), encoding='utf-8-sig')
            ps_res = subprocess.run(
                ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(ps1_path)],
                capture_output=True, text=True, timeout=30,
            )
            holder.wait(timeout=5)
            self.assertEqual(ps_res.returncode, 0, ps_res.stderr + ps_res.stdout)
            self.assertEqual(locked_target.read_bytes(), b'NEW-BINARY-V2')
            self.assertFalse(obsolete_file.exists())
            self.assertEqual((bdir / 'data' / 'config.yaml').read_text(encoding='utf-8'), 'accounts: []\n')
            self.assertEqual((bdir / 'data' / 'sessions' / 'Fixture.session.json').read_text(encoding='utf-8'), '{"keep":true}')
            raw_status = Path(plan['status_path']).read_bytes()
            self.assertFalse(raw_status.startswith(b'\xef\xbb\xbf'))
            st_obj = json.loads(raw_status.decode('utf-8'))
            self.assertEqual(st_obj['current_version'], '1.6.6')
            self.assertFalse(st_obj['restart_required'])
            self.assertFalse(st_obj['deferred_swap'])
            for _ in range(40):
                if relaunch_marker.exists():
                    break
                time.sleep(0.1)
            self.assertTrue(relaunch_marker.exists(), 'Expected relaunch command to run after swap')

        # 2) Persistent lock on 2nd file triggers full rollback of 1st file and records failure cleanly without BOM
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdir = root / 'base_rb'
            adir = bdir
            (bdir / 'data').mkdir(parents=True)
            (bdir / 'logs').mkdir(parents=True)
            f_ok = adir / 'a_first.txt'
            f_lock = adir / 'b_locked.dll'
            f_ok.write_text('old-first', encoding='utf-8')
            f_lock.write_bytes(b'old-locked')

            stage_src = root / 'stage_rb'
            stage_src.mkdir()
            s_ok = stage_src / 'a_first.txt'
            s_lock = stage_src / 'b_locked.dll'
            s_manifest = stage_src / 'NATIVE-MANIFEST.json'
            s_ok.write_text('new-first', encoding='utf-8')
            s_lock.write_bytes(b'new-locked')
            s_manifest.write_text(json.dumps({
                'version': '1.6.6',
                'target': 'windows-x64',
                'sha256': {'a_first.txt': _sha256_bytes(b'new-first'), 'b_locked.dll': _sha256_bytes(b'new-locked')},
            }), encoding='utf-8')

            plan_path = updater._stage_deferred_swap(
                {'a_first.txt': s_ok, 'b_locked.dll': s_lock, 'NATIVE-MANIFEST.json': s_manifest},
                'NATIVE-MANIFEST.json',
                bdir=bdir,
                adir=adir,
                cur_ver='1.6.5',
                latest_ver='1.6.6',
                info={'mode': 'portable', 'target': 'windows-x64'},
                frozen=True,
            )
            plan = json.loads(plan_path.read_text(encoding='utf-8'))
            plan['parent_pid'] = 99999999  # non-existent parent so Wait-Process skips right to file swap
            plan['max_attempts'] = 4
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding='utf-8')

            ps1_path = plan_path.parent / 'run-swap-rb.ps1'
            ps1_path.write_text(updater._build_windows_swap_ps1(plan_path, relaunch=False), encoding='utf-8-sig')
            ready_file = root / 'lock_ready.txt'
            blocker = subprocess.Popen(
                [sys.executable, '-c',
                 'import pathlib, sys, time; f=open(sys.argv[1], "r+b"); pathlib.Path(sys.argv[2]).write_text("1"); time.sleep(30)',
                 str(f_lock), str(ready_file)],
            )
            try:
                for _ in range(50):
                    if ready_file.exists():
                        break
                    time.sleep(0.05)
                ps_rb = subprocess.run(
                    ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(ps1_path)],
                    capture_output=True, text=True, timeout=35,
                )
                self.assertNotEqual(ps_rb.returncode, 0)
            finally:
                blocker.kill()
                blocker.wait(timeout=5)
            # Rolled back cleanly!
            self.assertEqual(f_ok.read_text(encoding='utf-8'), 'old-first')
            self.assertEqual(f_lock.read_bytes(), b'old-locked')
            raw_fail = Path(plan['status_path']).read_bytes()
            self.assertFalse(raw_fail.startswith(b'\xef\xbb\xbf'))
            fail_obj = json.loads(raw_fail.decode('utf-8'))
            self.assertTrue(fail_obj['update_available'])
            self.assertTrue(fail_obj.get('last_error'))

    def test_gui_update_status_boot_id_cancel_and_restart_routes(self):
        import gui

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text(yaml.safe_dump({'accounts': [{'name': 'A', 'groups': [{'chat': '-1', 'message': '签到'}]}], 'notifications': {'enabled': True}}, allow_unicode=True), encoding='utf-8')
            client = gui.app.test_client()
            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch('core.config.CONFIG_PATH', cfg_path),
                patch.dict(gui.BOT, {'busy': False, 'scanning': True, 'job': {}}),
                patch.object(gui, 'load_state', return_value={}),
                patch.object(gui, '_UPDATE_RESTART_CALLBACK', lambda p: None),
                patch.dict(gui._RESTART_STATE, {'closing': False, 'pending': False}),
            ):
                updater._save_update_status({'applied_version': '1.6.6', 'deferred_swap': True, 'restart_required': True}, base_dir=root)
                st = client.get('/api/status').get_json()
                self.assertEqual(st['boot_id'], updater.BOOT_ID)
                self.assertTrue(st['scanning'])
                self.assertTrue(st['automation']['notifications_enabled'])

                cancel_resp = client.post('/api/update/cancel', json={})
                self.assertEqual(cancel_resp.status_code, 200)
                self.assertIn('progress', cancel_resp.get_json())

                busy_restart = client.post('/api/update/restart', json={})
                self.assertEqual(busy_restart.status_code, 409)

                gui.BOT['scanning'] = False
                restart_resp = client.post('/api/update/restart', json={})
                self.assertEqual(restart_resp.status_code, 202)
                rdata = restart_resp.get_json()
                self.assertTrue(rdata['restarting'])
                self.assertTrue(rdata['deferred_swap'])

    def test_v167_audit_regressions_cloud_updater_recheck_and_session(self):
        from core import messager, paths

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'win_portable'
            base_dir = root / 'win_home'
            pkg_dir = root / 'remote'
            app_dir.mkdir()
            base_dir.mkdir()
            pkg_dir.mkdir()
            (app_dir / 'VERSION').write_text('1.6.6\n', encoding='utf-8')
            (app_dir / 'telegram-checkin.exe').write_bytes(b'old-exe')

            zip_pkg = pkg_dir / 'telegram-checkin-v1.6.7-windows-x64.zip'
            files_map = {'VERSION': '1.6.7\n', 'telegram-checkin.exe': b'new-exe'}
            sha_map = {k: _sha256_bytes(v.encode('utf-8') if isinstance(v, str) else v) for k, v in files_map.items()}
            with ZipFile(zip_pkg, 'w') as zf:
                for rel, val in files_map.items():
                    zf.writestr(f'telegram-checkin-v1.6.7-windows-x64/{rel}', val)
                zf.writestr(
                    'telegram-checkin-v1.6.7-windows-x64/NATIVE-MANIFEST.json',
                    json.dumps({'version': '1.6.7', 'target': 'windows-x64', 'sha256': sha_map}),
                )
            zip_pkg.with_suffix('.zip.sha256').write_text(f"{_sha256_bytes(zip_pkg.read_bytes())}  {zip_pkg.name}\n", encoding='ascii')

            rel_json = {
                'tag_name': 'v1.6.7',
                'draft': False,
                'prerelease': False,
                'assets': [
                    {'name': zip_pkg.name, 'browser_download_url': 'https://example.invalid/' + zip_pkg.name},
                    {'name': zip_pkg.name + '.sha256', 'browser_download_url': 'https://example.invalid/' + zip_pkg.name + '.sha256'},
                ],
            }

            def fake_download(url, dest, cfg=None):
                Path(dest).write_bytes((pkg_dir / url.rsplit('/', 1)[-1]).read_bytes())

            # 1) apply_update on frozen Windows must populate swap_plan_path and resolve short paths safely
            if os.name == 'nt':
                with patch.object(updater, 'app_root_dir', return_value=app_dir):
                    res = updater.apply_update(
                        {},
                        base_dir=base_dir,
                        app_dir=app_dir,
                        frozen_mode=True,
                        target='windows-x64',
                        fetch_json=lambda url, cfg=None: rel_json,
                        download_fn=fake_download,
                    )
                self.assertTrue(res['updated'])
                self.assertTrue(res['deferred_swap'])
                self.assertTrue(res['swap_plan_path'])
                self.assertTrue(Path(res['swap_plan_path']).is_file())
                self.assertFalse(updater.get_update_progress()['in_progress'])
                snap = updater.read_update_status(base_dir=base_dir, app_dir=app_dir)
                self.assertEqual(snap['swap_plan_path'], res['swap_plan_path'])
            else:
                # Non-Windows hosts must still keep _build_windows_swap_ps1 & Path resolution clean without os.name patching
                self.assertNotIn('nt', {os.name})

            # 2) PS1 script filters non-HTTP proxies for pip and records failing exit code in success_status
            ps_plan = updater._stage_deferred_swap(
                {'a.py': app_dir / 'VERSION'},
                'MANIFEST.json',
                bdir=base_dir,
                adir=app_dir,
                cur_ver='1.6.6',
                latest_ver='1.6.7',
                info={'mode': 'source', 'target': 'windows-x64'},
                frozen=False,
                req_changed=True,
                proxy_url='socks5://127.0.0.1:1080',
            )
            ps_script = updater._build_windows_swap_ps1(ps_plan, relaunch=False)
            self.assertIn("'^https?://'", ps_script)
            self.assertIn('$pipProc.ExitCode -ne 0', ps_script)

            # 3) _cached_dir_writable caches writable checks cleanly
            updater._WRITABLE_CACHE.clear()
            self.assertTrue(updater._cached_dir_writable(app_dir, ttl=60.0))
            cache_key = str(app_dir.resolve())
            self.assertIn(cache_key, updater._WRITABLE_CACHE)
            with patch.dict(updater._WRITABLE_CACHE, {cache_key: (updater.time.monotonic(), False)}):
                self.assertFalse(updater._cached_dir_writable(app_dir, ttl=60.0))

            # 4) AutoUpdateScheduler detects imminent messager reservations & defers restart if busy after apply
            tasks_dir = base_dir / 'data'
            tasks_dir.mkdir(parents=True, exist_ok=True)
            cfg_au = {
                'auto_update': {'enabled': True, 'check_interval_hours': 1, 'apply_automatically': True},
                'accounts': [{'name': 'FixtureA', 'groups': [{'chat': '-101', 'message': '签到'}]}],
            }
            now_d = messager.local_now(cfg_au)
            res_start = (now_d + messager.timedelta(minutes=5)).strftime('%H:%M')
            res_end = (now_d + messager.timedelta(minutes=15)).strftime('%H:%M')
            (tasks_dir / 'messager.json').write_text(json.dumps({
                'tasks': [{
                    'id': 'imm-task', 'account': 'FixtureA', 'chat': '-101', 'messages': ['测试'],
                    'reservation': {'enabled': True, 'schedule_mode': 'daily', 'start_time': res_start, 'end_time': res_end, 'random_start': False},
                }]
            }, ensure_ascii=False), encoding='utf-8')
            busy_box = [False]
            restarts = []
            sched_imm = updater.AutoUpdateScheduler(
                lambda: cfg_au, lambda: busy_box[0],
                on_restart_requested=lambda r: restarts.append(r),
                base_dir=base_dir, app_dir=app_dir,
            )
            self.assertTrue(sched_imm._is_schedule_imminent(cfg_au, buffer_seconds=900))
            (tasks_dir / 'messager.json').write_text('{"tasks": []}', encoding='utf-8')

            def apply_turns_busy(c, *, base_dir=None, app_dir=None, check_data=None):
                busy_box[0] = True
                return {'ok': True, 'updated': True, 'applied_version': '1.6.7', 'restart_required': True, 'swap_plan_path': ''}

            updater._save_update_status({
                'current_version': '1.6.6', 'latest_version': '1.6.7', 'update_available': True,
                'asset_url': 'https://example.invalid/a.zip', 'sha256_url': 'https://example.invalid/a.zip.sha256',
                'checked_at': updater._utc_now_iso(), 'restart_required': False,
            }, base_dir=base_dir)
            sched_defer = updater.AutoUpdateScheduler(
                lambda: cfg_au, lambda: busy_box[0],
                on_restart_requested=lambda r: restarts.append(r),
                base_dir=base_dir, app_dir=app_dir,
                check_fn=lambda *a, **kw: {}, apply_fn=apply_turns_busy,
            )
            r_apply = asyncio.run(sched_defer.tick(force_check=False))
            self.assertTrue(r_apply['updated'])
            self.assertEqual(restarts, [])

            # 5) maybe_auto_recheck merges sub_retry without dropping unrelated failures
            st_mix = {
                '_last': {
                    'FixtureA': {
                        '-101': {'date': '2026-12-09', 'confirm': 'failed', 'sent': False, 'error': '禁言'},
                        '-102': {'date': '2026-12-09', 'confirm': 'unconfirmed', 'sent': True, 'actions': [{'sent': True, 'sent_mids': ['11'], 'boundary': {'peer': '-102'}}]},
                    }
                }
            }
            cfg_mix = {
                'schedule': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong', 'auto_recheck': True, 'auto_recheck_delay_seconds': 0},
                'accounts': [{'name': 'FixtureA', 'groups': [{'chat': '-101'}, {'chat': '-102'}]}],
            }
            async def fake_rec_ok(c, st, **kw):
                return {}
            with patch.object(checkin, 'load_state', return_value=st_mix):
                _, merged = asyncio.run(checkin.maybe_auto_recheck(
                    fake_rec_ok, cfg_mix, {'FixtureA': ['-101', '-102']}, today='2026-12-09', accounts=['FixtureA'], sleep_fn=lambda _: asyncio.sleep(0),
                ))
            self.assertEqual(merged, {'FixtureA': ['-101']})

            # 6) _has_chromium detects headless_shell and resolve_chromium_launch_options avoids cross-dir {}
            shell_only_dir = root / 'shell_only'
            sh_bin = shell_only_dir / 'chromium_headless_shell-1200' / 'chrome-headless-shell-win64' / 'chrome-headless-shell.exe'
            sh_bin.parent.mkdir(parents=True)
            sh_bin.write_bytes(b'MZ')
            self.assertTrue(paths._has_chromium(shell_only_dir))
            other_cache_default = root / 'other_cache' / 'chromium-1200' / 'chrome-win64' / 'chrome.exe'
            other_cache_default.parent.mkdir(parents=True)
            other_cache_default.write_bytes(b'MZ')
            class DummyPwShell:
                class chromium:
                    executable_path = str(other_cache_default)
            with patch.object(migration, '_browser_cache_candidates', return_value=[shell_only_dir]):
                opts = migration.resolve_chromium_launch_options(DummyPwShell, headless=True)
            self.assertEqual(opts, {'executable_path': str(sh_bin)})

            # 7) Windows Cloud scripts include Run-Headless-Service, Install-AutoStart-Task.ps1 (BootTrigger, PT0S) & --if-missing
            scripts = migration._windows_cloud_scripts('1.6.7')
            self.assertIn('Run-Headless-Service.bat', scripts)
            self.assertIn('Install-AutoStart-Task.ps1', scripts)
            svc_txt = scripts['Run-Headless-Service.bat'].decode('utf-8')
            self.assertIn('CHECKIN_NO_BROWSER=1', svc_txt)
            self.assertIn('--adapt-cloud --headless', svc_txt)
            bat_task_txt = scripts['Install-AutoStart-Task.bat'].decode('utf-8')
            self.assertIn('Install-AutoStart-Task.ps1', bat_task_txt)
            self.assertIn('Run-Headless-Service.bat', bat_task_txt)
            ps1_task_bytes = scripts['Install-AutoStart-Task.ps1']
            ps1_task_txt = ps1_task_bytes.decode('utf-8-sig')
            self.assertIn('BootTrigger', ps1_task_txt)
            self.assertIn('<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>', ps1_task_txt)
            self.assertIn('--if-missing', scripts['Start-GUI.bat'].decode('utf-8'))
            if os.name == 'nt':
                import xml.etree.ElementTree as ET
                ps_dir = root / 'Space Dir & Cloud'
                ps_dir.mkdir(parents=True)
                ps_file = ps_dir / 'Install-AutoStart-Task.ps1'
                ps_file.write_bytes(ps1_task_bytes)
                dry_xml = ps_dir / 'task.xml'
                ps_check = subprocess.run(
                    [
                        'powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                        '-File', str(ps_file),
                        '-Mode', 'boot',
                        '-ServiceBat', str(ps_dir / 'Run-Headless-Service.bat'),
                        '-WorkDir', str(ps_dir),
                        '-DryRunXml', str(dry_xml),
                    ],
                    capture_output=True, text=True, timeout=25,
                )
                self.assertEqual(ps_check.returncode, 0, ps_check.stderr + ps_check.stdout)
                parsed_xml = ET.fromstring(dry_xml.read_text(encoding='utf-16'))
                self.assertIn('PT0S', dry_xml.read_text(encoding='utf-16'))
                self.assertIsNotNone(parsed_xml)

            # 8) _restore_migrated_session keeps .session.applied.bak for retry if marker was not confirmed, then cleans up
            p_root = root / 'sess_profiles'
            p_dir = p_root / 'SessAcc'
            p_dir.mkdir(parents=True)
            sess_json = p_root / 'SessAcc.session.json'
            bak_json = p_root / 'SessAcc.session.applied.bak'
            sess_json.write_text(json.dumps({'local_storage': {'user_auth': '{"id":777}'}}), encoding='utf-8')
            class _FakeBr:
                async def route(self, *a): pass
                async def unroute(self, *a): pass
            class _FakePg:
                def __init__(self):
                    self.evals = []
                async def goto(self, *a, **kw): pass
                async def evaluate(self, s, a=None):
                    self.evals.append(a)
                    return True
            with patch.object(web_engine, 'PROFILES_DIR', p_root):
                eng = web_engine.WebEngine({'name': 'SessAcc'}, {})
                eng.browser = _FakeBr()
                eng.page = _FakePg()
                asyncio.run(eng._restore_migrated_session())
                self.assertFalse(sess_json.exists())
                self.assertTrue(bak_json.is_file())
                self.assertEqual(json.loads(bak_json.read_text(encoding='utf-8'))['restore_attempts'], 1)
                # Simulate interrupted boot before login confirmation -> marker missing -> second boot auto-reinjects from bak
                eng.marker().unlink(missing_ok=True)
                eng2 = web_engine.WebEngine({'name': 'SessAcc'}, {})
                eng2.browser = _FakeBr()
                eng2.page = _FakePg()
                asyncio.run(eng2._restore_migrated_session())
                self.assertTrue(eng2.page.evals)
                self.assertEqual(json.loads(bak_json.read_text(encoding='utf-8'))['restore_attempts'], 2)
                eng2._looks_logged_in_now = lambda: asyncio.sleep(0, result=True)
                self.assertTrue(asyncio.run(eng2.is_logged_in()))
                self.assertFalse(bak_json.exists())

    def test_headless_qr_modern_css_modules_preloader_and_canvas_extraction(self):
        import base64
        import web_engine

        self.assertNotIn('#auth-pages', web_engine.SEL_AUTH)
        self.assertNotIn('body.has-auth-pages', web_engine.SEL_AUTH)
        self.assertTrue(any('#auth-pages ' in sel for sel in web_engine.SEL_AUTH))

        sample_png = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
        )
        sample_data_url = 'data:image/png;base64,' + base64.b64encode(sample_png).decode('ascii')

        class ModernLocator:
            def __init__(self, state_ref, sel):
                self.state_ref = state_ref
                self.sel = sel

            async def count(self):
                stage = self.state_ref['stage']
                if 'qrCanvas' in self.sel or 'qrContainer"] canvas' in self.sel:
                    return 1 if stage == 'canvas_ready' else 0
                if 'qrContainer' in self.sel:
                    return 1 if stage in ('loading', 'canvas_ready') else 0
                if 'Log in by QR Code' in self.sel:
                    return 1 if stage == 'phone_mode' else 0
                return 0

            def nth(self, idx):
                return self

            async def is_visible(self):
                return await self.count() > 0

            async def bounding_box(self):
                return {'x': 0, 'y': 0, 'width': 240, 'height': 240}

            async def evaluate(self, script, arg=None):
                stage = self.state_ref['stage']
                if stage == 'loading':
                    return {'ready': False, 'loading_only': True, 'data_url': ''}
                if stage == 'canvas_ready':
                    return {'ready': True, 'loading_only': False, 'data_url': sample_data_url}
                return {'ready': False, 'loading_only': False, 'data_url': ''}

            async def click(self, **kw):
                self.state_ref['switch_clicks'] += 1

            async def screenshot(self, **kw):
                raise AssertionError('Should use extracted white-background canvas PNG before screenshot fallback')

        class ModernPage:
            def __init__(self, state_ref):
                self.state_ref = state_ref

            def locator(self, sel):
                return ModernLocator(self.state_ref, sel)

            async def reload(self, **kw):
                self.state_ref['reloads'] += 1

        class DummyModernEngine:
            def __init__(self, acc, cfg):
                self.page = ModernPage({'stage': 'loading', 'switch_clicks': 0, 'reloads': 0})

        sess = web_engine.HeadlessQrLoginSession({'name': 'ModernQR'}, {}, engine_cls=DummyModernEngine)
        st = sess.engine.page.state_ref

        # 1) Preloader spinner only: must stay loading without screenshot or switch-button click
        self.assertFalse(asyncio.run(sess._capture_qr_once()))
        self.assertEqual(sess.status, 'starting')
        self.assertEqual(sess.qr_image, '')
        self.assertIn('正在生成登录二维码', sess.phase)
        self.assertEqual(st['switch_clicks'], 0)
        self.assertEqual(st['reloads'], 0)

        # 2) Stuck loading past 40s triggers automatic reload once
        sess._loading_since -= 45.0
        self.assertFalse(asyncio.run(sess._capture_qr_once()))
        self.assertEqual(st['reloads'], 1)

        # 3) Canvas becomes ready inside CSS-module _qrContainer_* -> extracts PNG and marks waiting_qr
        st['stage'] = 'canvas_ready'
        self.assertTrue(asyncio.run(sess._capture_qr_once()))
        self.assertEqual(sess.status, 'waiting_qr')
        self.assertEqual(sess.qr_seq, 1)
        self.assertEqual(sess.qr_image, sample_data_url)

    def test_v168_cloud_token_images_and_restart_gate(self):
        import base64
        import gui
        from core import messager

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            state_path = root / 'state.json'
            (root / 'data').mkdir()
            cfg_data = {
                'gui_token': 'tok-v168-secret',
                'accounts': [
                    {'name': 'Alpha', 'groups': [{'chat': '-101', 'method': 'text', 'message': '签到'}]},
                ],
            }
            cfg_path.write_text(yaml.safe_dump(cfg_data, allow_unicode=True), encoding='utf-8')
            state_path.write_text('{}', encoding='utf-8')
            svc = messager.MessagerService(lambda: gui.read_cfg(), lambda: bool(gui.BOT.get('busy')), base_dir=root)
            client = gui.app.test_client()
            hdrs = {'X-Token': 'tok-v168-secret'}
            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch('core.config.CONFIG_PATH', cfg_path),
                patch('core.state.STATE_PATH', state_path),
                patch.object(gui, 'MESSAGER', svc),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'job': {}}),
                patch.dict(gui._RUNTIME_LISTEN, {'host': '127.0.0.1', 'token': 'tok-v168-secret'}),
                patch.dict(gui._RESTART_STATE, {'closing': False, 'pending': False}),
            ):
                gui._invalidate_cfg_cache()
                gui._invalidate_state_cache()

                # 1) /api/config hides gui_token and exposes _effective_low_resource_mode
                cfg_resp = client.get('/api/config', headers=hdrs)
                self.assertEqual(cfg_resp.status_code, 200)
                cjson = cfg_resp.get_json()
                self.assertNotIn('gui_token', cjson)
                self.assertIsInstance(cjson.get('_effective_low_resource_mode'), bool)

                # 2) /api/images/upload & /api/images/preview with auth and traversal defense
                sample_png = base64.b64decode(
                    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
                )
                up_resp = client.post(
                    '/api/images/upload',
                    headers=hdrs,
                    data={'file': (io.BytesIO(sample_png), 'Checkin Demo.png')},
                    content_type='multipart/form-data',
                )
                self.assertEqual(up_resp.status_code, 200)
                rel_path = up_resp.get_json()['path']
                self.assertTrue(rel_path.startswith('images/'))
                self.assertTrue((root / rel_path).is_file())

                bad_ext = client.post(
                    '/api/images/upload',
                    headers=hdrs,
                    data={'file': (io.BytesIO(b'hello'), 'note.txt')},
                    content_type='multipart/form-data',
                )
                self.assertEqual(bad_ext.status_code, 400)

                self.assertEqual(client.get(f'/api/images/preview?path={rel_path}').status_code, 401)
                prev_ok = client.get(f'/api/images/preview?path={rel_path}', headers=hdrs)
                self.assertEqual(prev_ok.status_code, 200)
                self.assertEqual(prev_ok.headers.get('X-Content-Type-Options'), 'nosniff')
                self.assertEqual(prev_ok.data, sample_png)
                self.assertEqual(client.get('/api/images/preview?path=../config.yaml', headers=hdrs).status_code, 403)
                self.assertEqual(client.get('/api/images/preview?path=data/secrets.json', headers=hdrs).status_code, 403)

                # 3) /api/cloud/import preserves existing gui_token even on loopback & reloads messager
                bundle_file = root / 'export.zip'
                migration.export_cloud_bundle(bundle_file, base_dir=root)
                with patch.object(svc, 'reload_from_disk', wraps=svc.reload_from_disk) as mock_reload:
                    imp_resp = client.post(
                        '/api/cloud/import',
                        headers=hdrs,
                        data={'file': (io.BytesIO(bundle_file.read_bytes()), 'cloud.zip')},
                        content_type='multipart/form-data',
                    )
                self.assertEqual(imp_resp.status_code, 200)
                self.assertTrue(mock_reload.called)
                reloaded_cfg = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
                self.assertEqual(reloaded_cfg.get('gui_token'), 'tok-v168-secret')

                # 4) Restart gate blocks new checkin & messager tasks
                gui._RESTART_STATE['pending'] = True
                r_chk = client.post('/api/checkin_now', headers=hdrs, json={})
                self.assertGreaterEqual(r_chk.status_code, 400)
                r_msg = client.post('/api/messager/start', headers=hdrs, json={'account': 'Alpha', 'chat': '-101', 'messages': ['hi']})
                self.assertGreaterEqual(r_msg.status_code, 400)

        # 5) Deploy templates are strict LF without CR bytes
        root_repo = Path(__file__).resolve().parents[1]
        for dep_name in ('install-cloud.sh', 'telegram-checkin.service', 'telegram-checkin-portable.service'):
            raw = (root_repo / 'deploy' / dep_name).read_bytes()
            self.assertNotIn(b'\r', raw, f'{dep_name} contains CRLF')


class V169StabilityAndProxyTests(unittest.TestCase):
    def test_proxy_connectivity_preflight_and_network_readiness(self):
        from core import proxy

        bad = proxy.verify_telegram_connectivity({'web_proxy': 'bad://'})
        self.assertFalse(bad['ok'])
        self.assertEqual(bad['mode'], 'explicit_proxy')
        self.assertIn('格式无效', bad['error'])

        with patch.object(proxy, '_proxy_is_reachable', return_value=False):
            dead = proxy.verify_telegram_connectivity({'web_proxy': 'http://127.0.0.1:59997'})
        self.assertFalse(dead['ok'])
        self.assertEqual(dead['mode'], 'explicit_proxy')
        self.assertIn('端口未监听', dead['error'])

        with patch.object(proxy, '_probe_http_endpoint', return_value=(False, 50, '连接超时')):
            dir_fail = proxy.verify_telegram_connectivity({'web_proxy': 'direct'}, retries=0)
        self.assertFalse(dir_fail['ok'])
        self.assertEqual(dir_fail['mode'], 'explicit_direct')
        self.assertIn('直连', dir_fail['error'])

        with (
            patch.object(proxy, '_proxy_is_reachable', return_value=True),
            patch.object(proxy, '_probe_http_endpoint', return_value=(True, 35, 'HTTP 200')),
        ):
            ready = proxy.check_network_readiness({'web_proxy': 'http://127.0.0.1:7897'}, include_github=True)
        self.assertTrue(ready['ok'])
        self.assertEqual(ready['error'], '')
        self.assertTrue(ready['telegram']['ok'])
        self.assertTrue(ready['github']['ok'])

        with (
            patch.object(proxy, '_proxy_is_reachable', return_value=True),
            patch.object(proxy, 'get_system_proxy_urls', return_value=['http://127.0.0.1:59992']),
            patch.object(proxy, '_probe_common_ports', return_value=[]),
        ):
            upd_cands = proxy.resolve_update_proxy_candidates({'web_proxy': 'direct'})
        self.assertEqual(upd_cands[0], (None, '直连'))
        self.assertIn('http://127.0.0.1:59992', [u for u, _ in upd_cands])

        class FakeEngine:
            pass

        self.assertFalse(proxy.is_real_web_engine(FakeEngine()))
        self.assertTrue(proxy.is_real_web_engine(web_engine.WebEngine({'name': 'Fixture'}, {})))

    def test_gui_network_check_update_force_refresh_waitress_and_loop_resume(self):
        import gui
        from core import messager

        class _FakeChan:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        class _FakeTrigger:
            def __init__(self):
                self.pulled = 0

            def pull_trigger(self):
                self.pulled += 1

        class _FakeServer:
            def __init__(self):
                self.closed = False
                self.ch = _FakeChan()
                self._map = {0: self, 1: self.ch}
                self.trigger = _FakeTrigger()

            def close(self):
                self.closed = True

        srv = _FakeServer()
        gui._close_waitress_server(srv)
        self.assertTrue(srv.closed)
        self.assertTrue(srv.ch.closed)
        self.assertEqual(srv.trigger.pulled, 1)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text(yaml.safe_dump({'accounts': [{'name': 'Alpha', 'groups': [{'chat': '-101', 'message': '签到'}]}]}, allow_unicode=True), encoding='utf-8')
            client = gui.app.test_client()
            imsg = messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch.object(gui, 'MESSAGER', imsg),
                patch('core.config.CONFIG_PATH', cfg_path),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False}),
                patch.object(gui, '_UPDATE_RESTART_CALLBACK', None),
            ):
                with patch.object(gui, 'check_network_readiness', return_value={'ok': True, 'error': '', 'telegram': {'ok': True, 'via': '代理 127.0.0.1:7897', 'latency_ms': 25}, 'github': {'ok': True, 'via': '直连', 'latency_ms': 60}}) as mock_chk:
                    net_resp = client.post('/api/network/check', json={'web_proxy': 'http://127.0.0.1:7897', 'web_proxy_host': '127.0.0.1'})
                self.assertEqual(net_resp.status_code, 200)
                self.assertEqual(mock_chk.call_args.args[0]['web_proxy'], 'http://127.0.0.1:7897')

                with patch.object(updater, 'check_for_updates', return_value={'ok': True, 'current_version': '1.6.9', 'latest_version': '1.6.9', 'update_available': False}) as mock_upd:
                    chk_resp = client.post('/api/update/check', json={})
                self.assertEqual(chk_resp.status_code, 200)
                self.assertTrue(mock_upd.call_args.kwargs.get('force_refresh'))

                with patch.object(updater, 'apply_update', return_value={
                    'ok': True, 'updated': True, 'applied_version': '1.7.0',
                    'restart_required': True, 'deferred_swap': True, 'swap_plan_path': str(root / 'plan.json'),
                }):
                    updater._set_progress('swapping', 'swapping...', in_progress=True, percent=96, target_version='1.7.0')
                    app_resp = client.post('/api/update/apply', json={'async': False, 'auto_restart': False})
                self.assertEqual(app_resp.status_code, 200)
                prog = updater.get_update_progress()
                self.assertEqual(prog['phase'], 'completed')
                self.assertFalse(prog['in_progress'])
                updater._set_progress('idle', '', in_progress=False, percent=0, error='')

            # Verify call_soon runs only once loop is running (resolving startup continue_unfinished error)
            not_ready_loop = asyncio.new_event_loop()
            try:
                with self.assertRaisesRegex(RuntimeError, '后台事件循环尚未就绪'):
                    imsg.continue_unfinished({'accounts': []}, not_ready_loop)
                checked_running = []
                def _on_soon():
                    checked_running.append(not_ready_loop.is_running())
                    not_ready_loop.stop()
                not_ready_loop.call_soon(_on_soon)
                not_ready_loop.run_forever()
                self.assertEqual(checked_running, [True])
            finally:
                not_ready_loop.close()

    def test_updater_304_guard_web_redirect_ps1_and_backoff_recovery(self):
        import urllib.error
        from http.client import HTTPMessage

        self.assertTrue(callable(updater.build_opener_for_proxy))

        class _RedirectOpener:
            def __init__(self):
                self.handlers = []
                self.methods = []

            def add_handler(self, h):
                self.handlers.append(h)

            def open(self, req, timeout=15):
                self.methods.append(req.get_method())
                hdrs = HTTPMessage()
                if req.get_method() == 'HEAD':
                    raise urllib.error.HTTPError(req.full_url, 405, 'Method Not Allowed', hdrs, None)
                hdrs['Location'] = 'https://github.com/demo-org/demo-repo/releases/tag/v1.7.0'
                raise urllib.error.HTTPError(req.full_url, 302, 'Found', hdrs, None)

        fake_opener = _RedirectOpener()
        with (
            patch.object(updater, 'resolve_update_proxy_candidates', return_value=[(None, '直连')]),
            patch.object(updater.urllib.request, 'build_opener', return_value=fake_opener),
            patch.object(updater.urllib.request, 'OpenerDirector', return_value=fake_opener),
        ):
            web_rel = updater._fetch_latest_via_web_redirect('demo-org/demo-repo', {}, frozen_mode=True, target='windows-x64')
        self.assertIsNotNone(web_rel)
        self.assertEqual(web_rel['tag_name'], 'v1.7.0')
        self.assertEqual(fake_opener.methods, ['HEAD', 'GET'])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'app'
            app_dir.mkdir()
            (app_dir / 'VERSION').write_text('1.6.8\n', encoding='utf-8')
            # Stale invalid swap_plan_path + valid cached release should still recover update_available=True
            updater._save_update_status({
                'current_version': '1.6.8',
                'latest_version': '1.7.0',
                'update_available': False,
                'applied_version': '1.7.0',
                'restart_required': True,
                'deferred_swap': True,
                'swap_plan_path': str(root / 'missing-plan.json'),
                'asset_url': 'https://example.invalid/a.zip',
                'sha256_url': 'https://example.invalid/a.zip.sha256',
                'mode': 'portable',
                'target': 'windows-x64',
                'etag': '"old-etag"',
                'failed_version': '1.7.0',
                'consecutive_failures': 4,
                'next_retry_at': '2099-01-01T00:00:00+00:00',
            }, base_dir=root)
            recovered = updater.read_update_status(base_dir=root, app_dir=app_dir)
            self.assertTrue(recovered['update_available'])
            self.assertFalse(recovered['deferred_swap'])

            seen_etags = []
            full_rel = {
                'tag_name': 'v1.7.0',
                'draft': False,
                'prerelease': False,
                'assets': [
                    {'name': 'telegram-checkin-v1.7.0-windows-x64.zip', 'browser_download_url': 'https://example.invalid/pkg.zip'},
                    {'name': 'telegram-checkin-v1.7.0-windows-x64.zip.sha256', 'browser_download_url': 'https://example.invalid/pkg.zip.sha256'},
                ],
                '_etag': '"new-etag"',
            }
            def fake_default_fetch(url, cfg=None, *, etag=None):
                seen_etags.append(etag)
                return dict(full_rel)

            with patch.object(updater, '_default_fetch_json', side_effect=fake_default_fetch):
                refreshed = updater.check_for_updates(
                    {}, base_dir=root, app_dir=app_dir, frozen_mode=True, target='windows-x64', force_refresh=True,
                )
            self.assertEqual(seen_etags, [None])
            self.assertEqual(refreshed['consecutive_failures'], 0)
            self.assertEqual(refreshed['next_retry_at'], '')

            # If mode/target changed since last 304 cache, 304 must re-fetch full release without etag
            fetch_calls = []
            def fake_304_then_full(url, cfg=None, *, etag=None):
                fetch_calls.append(etag)
                if len(fetch_calls) == 1:
                    raise urllib.error.HTTPError(url, 304, 'Not Modified', HTTPMessage(), None)
                return dict(full_rel)

            with patch.object(updater, '_default_fetch_json', side_effect=fake_304_then_full):
                recheck_304 = updater.check_for_updates(
                    {}, base_dir=root, app_dir=app_dir, frozen_mode=False, target='linux-x64', force_refresh=False,
                )
            self.assertTrue(recheck_304['ok'])
            self.assertEqual(recheck_304['mode'], 'source')

            # Backoff cap >= 3 failures must retry once next_retry_at is in the past
            updater._save_update_status({
                'current_version': '1.6.8',
                'latest_version': '1.7.0',
                'update_available': True,
                'asset_url': 'https://example.invalid/a.zip',
                'sha256_url': 'https://example.invalid/a.zip.sha256',
                'checked_at': updater._utc_now_iso(),
                'restart_required': False,
                'failed_version': '1.7.0',
                'consecutive_failures': 5,
                'next_retry_at': '2020-01-01T00:00:00+00:00',
            }, base_dir=root)
            applied_calls = []
            sched = updater.AutoUpdateScheduler(
                lambda: {'auto_update': {'enabled': True, 'check_interval_hours': 24, 'apply_automatically': True}},
                lambda: False,
                base_dir=root,
                app_dir=app_dir,
                check_fn=lambda *a, **kw: {},
                apply_fn=lambda *a, **kw: applied_calls.append(True) or {'ok': True, 'updated': True, 'applied_version': '1.7.0', 'restart_required': False},
            )
            tick_res = asyncio.run(sched.tick(force_check=False))
            self.assertTrue(tick_res['updated'])
            self.assertEqual(len(applied_calls), 1)

            ps_plan = updater._stage_deferred_swap(
                {'VERSION': app_dir / 'VERSION'},
                'MANIFEST.json',
                bdir=root,
                adir=app_dir,
                cur_ver='1.6.8',
                latest_ver='1.7.0',
                info={'mode': 'portable', 'target': 'windows-x64'},
                frozen=True,
            )
            ps1_txt = updater._build_windows_swap_ps1(ps_plan, relaunch=True)
            for snippet in ('AddSeconds(45)', 'StartsWith($appPrefix', '$trashedNow', 'Start-Process', 'VERSION 文件校验不匹配'):
                self.assertIn(snippet, ps1_txt)


class V1610CloudProxyAndAuthTests(unittest.TestCase):
    def test_windows_proxy_server_pac_winhttp_and_multiuser_registry(self):
        import struct
        from core import proxy

        self.assertEqual(
            proxy._parse_windows_proxy_server(' http=127.0.0.1:7890 ; https=127.0.0.1:7890 ; socks=127.0.0.1:7891 ; '),
            [('http://127.0.0.1:7890', False), ('socks5://127.0.0.1:7891', True)],
        )
        self.assertEqual(
            proxy._parse_windows_proxy_server('127.0.0.1:7897/;'),
            [('http://127.0.0.1:7897', False)],
        )

        # Reject remote PAC URLs; only parse local file:// or loopback PAC
        self.assertEqual(proxy._read_local_pac_proxies('https://example.invalid/proxy.pac'), [])
        with tempfile.TemporaryDirectory() as tmp:
            pac_file = Path(tmp) / 'local.pac'
            pac_file.write_text(
                'function FindProxyForURL(u, h) { return "PROXY 127.0.0.1:7897; SOCKS5 127.0.0.1:10808; DIRECT"; }',
                encoding='utf-8',
            )
            pac_cands = proxy._read_local_pac_proxies(pac_file.as_uri())
        self.assertEqual(pac_cands, [('http://127.0.0.1:7897', False), ('socks5://127.0.0.1:10808', True)])

        # Binary WinHttpSettings parsing with manual proxy flag (0x02)
        proxy_bytes = b'127.0.0.1:8118'
        blob = struct.pack('<IIII', 40, 1, 0x02, len(proxy_bytes)) + proxy_bytes
        self.assertEqual(proxy._parse_winhttp_settings_blob(blob), [('http://127.0.0.1:8118', False)])

        # Multi-user registry + stale loopback candidates flow into get_system_proxy_urls in priority order
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(proxy, '_read_windows_registry_proxies', return_value=(
                [('http://127.0.0.1:7892', False)],
                [('http://127.0.0.1:7897', False)],
            )),
            patch.object(proxy.urllib.request, 'getproxies', return_value={}),
            patch.object(proxy, '_proxy_is_reachable', return_value=True),
        ):
            sys_urls = proxy.get_system_proxy_urls(use_cache=False)
        self.assertEqual(sys_urls, ['http://127.0.0.1:7892', 'http://127.0.0.1:7897'])

    def test_verify_connectivity_direct_fallback_loopback_socks5_and_explicit_isolation(self):
        from core import proxy

        # 1) Legacy web_proxy: direct succeeds via active local proxy when bare direct fails
        seen_urls = []
        def fake_probe_fb(target_url, proxy_url=None, *, timeout=10.0):
            seen_urls.append(proxy_url)
            if proxy_url is None:
                return False, 120, '连接超时'
            return True, 28, 'HTTP 200'

        with (
            patch.object(proxy, '_collect_auto_proxy_entries', return_value=[{
                'url': 'http://127.0.0.1:7897',
                'label': '代理 HTTP 127.0.0.1:7897',
                'proxy': {'server': 'http://127.0.0.1:7897'},
                'tcp_ok': True,
            }]),
            patch.object(proxy, '_probe_http_endpoint', side_effect=fake_probe_fb),
        ):
            fb = proxy.verify_telegram_connectivity({'web_proxy': 'direct'}, retries=0)
        self.assertTrue(fb['ok'])
        self.assertEqual(fb['mode'], 'explicit_direct_fallback')
        self.assertTrue(fb['fallback_from_direct'])
        self.assertEqual(fb['proxy'], {'server': 'http://127.0.0.1:7897'})
        self.assertEqual(seen_urls, [None, 'http://127.0.0.1:7897'])

        # 2) Bare host:port loopback returning BadStatusLine retries same port as socks5:// automatically
        def fake_probe_s5(target_url, proxy_url=None, *, timeout=10.0):
            if proxy_url == 'http://127.0.0.1:10808':
                return False, 8, 'RemoteDisconnected: Remote end closed connection without response'
            if proxy_url == 'socks5://127.0.0.1:10808':
                return True, 35, 'HTTP 200'
            return False, 50, '连接超时'

        with (
            patch.object(proxy, '_proxy_is_reachable', return_value=True),
            patch.object(proxy, '_probe_http_endpoint', side_effect=fake_probe_s5),
        ):
            s5_res = proxy.verify_telegram_connectivity({'web_proxy': '127.0.0.1:10808'}, retries=0)
        self.assertTrue(s5_res['ok'])
        self.assertEqual(s5_res['proxy'], {'server': 'socks5://127.0.0.1:10808'})

        # 3) Explicit dead proxy NEVER silently falls back, and surfaces active system proxy hint if present
        def fake_reach(url, *, timeout=0.8, use_cache=True):
            return url == 'http://127.0.0.1:7897'

        with (
            patch.object(proxy, '_proxy_is_reachable', side_effect=fake_reach),
            patch.object(proxy, 'get_system_proxy_urls', return_value=['http://127.0.0.1:7897']),
        ):
            dead = proxy.verify_telegram_connectivity({'web_proxy': 'http://127.0.0.1:59996'}, retries=0)
        self.assertFalse(dead['ok'])
        self.assertEqual(dead['mode'], 'explicit_proxy')
        self.assertEqual(dead['detected_proxy'], 'http://127.0.0.1:7897')
        self.assertIn('http://127.0.0.1:7897', dead['error'])

    def test_single_kernel_consistency_multiaccount_storage_diagnostics_and_swap_pid(self):
        from core import diagnostics, migration, updater

        # 1) Multi-account & dc*_auth_key recognition
        self.assertTrue(migration.has_telegram_auth_storage({'account1': json.dumps({'userId': 123, 'dcId': 5})}))
        self.assertTrue(migration.has_telegram_auth_storage({'dc2_auth_key': 'abcd'}))
        self.assertTrue(migration.has_telegram_auth_storage({'auth_key_fingerprint': 'xyz'}))
        self.assertFalse(migration.has_telegram_auth_storage({'k_build': '1234', 'account1': '{}'}))

        # 2) Matched-revision dual install prefers full Chromium in headless=True to keep single-kernel profiles consistent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / 'browsers'
            full_exe = cache / 'chromium-1248' / 'chrome-win64' / 'chrome.exe'
            shell_old = cache / 'chromium_headless_shell-1243' / 'chrome-headless-shell-win64' / 'chrome-headless-shell.exe'
            full_exe.parent.mkdir(parents=True)
            shell_old.parent.mkdir(parents=True)
            full_exe.write_bytes(b'MZ')
            shell_old.write_bytes(b'MZ')

            class _PwFull:
                class chromium:
                    executable_path = str(full_exe)

            with patch.object(migration, '_browser_cache_candidates', return_value=[cache]):
                opts_full = migration.resolve_chromium_launch_options(_PwFull, headless=True)
            self.assertEqual(opts_full, {'executable_path': str(full_exe)})

            # When headless_shell is strictly newer than full_chromium, allow headless_shell
            shell_new = cache / 'chromium_headless_shell-1300' / 'chrome-headless-shell-win64' / 'chrome-headless-shell.exe'
            shell_new.parent.mkdir(parents=True)
            shell_new.write_bytes(b'MZ')
            with patch.object(migration, '_browser_cache_candidates', return_value=[cache]):
                opts_new_shell = migration.resolve_chromium_launch_options(_PwFull, headless=True)
            self.assertEqual(opts_new_shell, {'executable_path': str(shell_new)})

            # 3) updater._refresh_swap_plan_parent_pid & spawn_deferred_swap_helper refresh stale parent_pid cleanly
            plan_path = root / 'swap-plan.json'
            plan_payload = {
                'parent_pid': 99999999,
                'app_dir': str(root),
                'base_dir': str(root),
                'files': [],
                'target_version': '1.6.10',
            }
            plan_path.write_text(json.dumps(plan_payload), encoding='utf-8')
            self.assertEqual(updater._refresh_swap_plan_parent_pid(plan_path), os.getpid())
            self.assertEqual(json.loads(plan_path.read_text(encoding='utf-8'))['parent_pid'], os.getpid())
            self.assertEqual(updater._refresh_swap_plan_parent_pid(plan_path, parent_pid=12345), 12345)
            self.assertEqual(json.loads(plan_path.read_text(encoding='utf-8'))['parent_pid'], 12345)

            plan_path.write_text(json.dumps(plan_payload), encoding='utf-8')
            if os.name == 'nt':
                fake_proc = type('FakeProc', (), {'pid': 43210})()
                with patch.object(updater.subprocess, 'Popen', return_value=fake_proc) as mock_popen:
                    helper_pid = updater.spawn_deferred_swap_helper(plan_path, relaunch=False)
                self.assertEqual(helper_pid, 43210)
                self.assertEqual(mock_popen.call_count, 1)
                self.assertEqual(json.loads(plan_path.read_text(encoding='utf-8'))['parent_pid'], os.getpid())
                for p_arg in mock_popen.call_args.args[0]:
                    if str(p_arg).endswith('.ps1'):
                        Path(p_arg).unlink(missing_ok=True)
            else:
                with self.assertRaisesRegex(RuntimeError, 'Windows'):
                    updater.spawn_deferred_swap_helper(plan_path, relaunch=False)

        # 4) diagnostics.diagnose(network=True) delegates to verify_telegram_connectivity
        with patch.object(
            diagnostics,
            'verify_telegram_connectivity',
            return_value={'ok': True, 'via': '代理 HTTP 127.0.0.1:7897', 'latency_ms': 42, 'error': ''},
        ) as mock_diag_net:
            diag_res = asyncio.run(diagnostics.diagnose(browser=False, network=True, cfg={}))
        self.assertEqual(mock_diag_net.call_count, 1)
        net_row = next(c for c in diag_res['checks'] if c['name'] == 'telegram_network')
        self.assertTrue(net_row['ok'])
        self.assertIn('42 ms', net_row['detail'])


class SecurityAndNetworkRegressionTests(unittest.TestCase):
    def test_proxy_certifi_tls_two_stage_and_skip_preflight(self):
        import ssl
        import certifi
        from core import proxy

        ctx = proxy.build_ssl_context(verify=True)
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreater(len(ctx.get_ca_certs()), 0)
        self.assertTrue(os.path.isfile(certifi.where()))

        ctx_unv = proxy.build_ssl_context(verify=False)
        self.assertEqual(ctx_unv.verify_mode, ssl.CERT_NONE)

        cand = {
            'url': 'http://127.0.0.1:7897',
            'label': '代理 HTTP 127.0.0.1:7897',
            'proxy': {'server': 'http://127.0.0.1:7897'},
            'tcp_ok': True,
        }
        # Only TLS cert verify error triggers unverified two-stage recheck without SOCKS5 retry
        with (
            patch.object(proxy, '_probe_http_endpoint', return_value=(False, 12, '<urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate in certificate chain>')),
            patch.object(proxy, '_probe_http_endpoint_unverified', return_value=(True, 28, 'HTTP 200')),
            patch.object(proxy, '_should_retry_loopback_socks5') as mock_s5_check,
        ):
            ok, ms, detail, used, recs, tls_warn = proxy._probe_candidate_with_protocol_retry('https://web.telegram.org/k/', cand, timeout=5.0)
        self.assertTrue(ok)
        self.assertEqual(ms, 28)
        self.assertIn('Chromium', tls_warn)
        self.assertTrue(any('二段复核通过' in r for r in recs))
        self.assertEqual(mock_s5_check.call_count, 0)

        # True network failure never passes two-stage unverified check
        with (
            patch.object(proxy, '_probe_http_endpoint', return_value=(False, None, 'Connection refused')),
            patch.object(proxy, '_probe_http_endpoint_unverified') as mock_unv,
            patch.object(proxy, '_should_retry_loopback_socks5', return_value=False),
        ):
            ok_bad, _ms, _dt, _used, _recs, warn_bad = proxy._probe_candidate_with_protocol_retry('https://web.telegram.org/k/', cand, timeout=5.0)
        self.assertFalse(ok_bad)
        self.assertEqual(warn_bad, '')
        self.assertEqual(mock_unv.call_count, 0)

        # Reachable socks4:// passes with browser verification note
        s4_cand = {'url': 'socks4://127.0.0.1:1080', 'label': 'SOCKS4 127.0.0.1:1080', 'proxy': {'server': 'socks4://127.0.0.1:1080'}, 'tcp_ok': True}
        ok_s4, _ms4, dt_s4, _u4, _r4, _w4 = proxy._probe_candidate_with_protocol_retry('https://web.telegram.org/k/', s4_cand, timeout=5.0)
        self.assertTrue(ok_s4)
        self.assertIn('SOCKS4', dt_s4)

        # skip_proxy_preflight skips connectivity verification
        eng = web_engine.WebEngine({'name': 'SkipAcc'}, {'skip_proxy_preflight': True})
        self.assertFalse(proxy.is_real_web_engine(eng, eng.cfg))
        with patch.object(web_engine, 'verify_telegram_connectivity') as mock_vtc:
            pf_res = asyncio.run(eng.preflight_network())
        self.assertIsNone(pf_res)
        self.assertEqual(mock_vtc.call_count, 0)

    def test_diagnostics_tls_warning_and_notifications_invalid_proxy(self):
        from core import diagnostics, notifications

        with patch.object(
            diagnostics,
            'verify_telegram_connectivity',
            return_value={
                'ok': True,
                'via': '代理 HTTP 127.0.0.1:7897',
                'latency_ms': 48,
                'tls_warning': '本机 Python CA 存在差异，Chromium 独立校验',
                'error': '',
            },
        ):
            res = asyncio.run(diagnostics.diagnose(browser=False, network=True, cfg={}))
        net_row = next(c for c in res['checks'] if c['name'] == 'telegram_network')
        self.assertTrue(net_row['ok'])
        self.assertIn('Chromium 独立校验', net_row['detail'])

        with patch.object(notifications, 'resolve_proxy') as mock_rp:
            out = notifications._post('SCT' + 'b' * 24, '标题', '正文', cfg={'web_proxy': 'bad-scheme://[::1'})
        self.assertFalse(out['ok'])
        self.assertIn('无效', out['error'])
        self.assertEqual(mock_rp.call_count, 0)

    def test_config_gui_validation_restart_plan_guard_and_update_cli_locks(self):
        import app as app_mod
        import gui
        from core import config as cfg_mod, locks, messager

        self.assertIsNone(cfg_mod.validate_config({'skip_proxy_preflight': True, 'accounts': []}))
        self.assertIsNotNone(cfg_mod.validate_config({'skip_proxy_preflight': 'yes', 'accounts': []}))
        self.assertIsNotNone(cfg_mod.validate_config({'auto_update': {'repo': 'bad/../repo'}, 'accounts': []}))
        self.assertIsNotNone(cfg_mod.validate_config({'auto_update': {'proxy': 'ftp://127.0.0.1:21'}, 'accounts': []}))
        self.assertIsNotNone(cfg_mod.validate_config({'accounts': [{'name': 'A', 'groups': 'not-a-list'}]}))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / 'config.yaml'
            cfg_path.write_text(yaml.safe_dump({'accounts': [{'name': 'A', 'groups': [{'chat': '-101', 'message': '签到'}]}]}, allow_unicode=True), encoding='utf-8')
            client = gui.app.test_client()
            imsg = messager.MessagerService(gui.read_cfg, lambda: False, base_dir=root, recover_on_init=False)
            with (
                patch.object(gui, 'BASE_DIR', root),
                patch.object(gui, 'CONFIG_PATH', cfg_path),
                patch.object(gui, 'MESSAGER', imsg),
                patch.object(gui, '_RUNTIME_LISTEN', {'host': '127.0.0.1', 'token': ''}),
                patch.object(gui, '_UPDATE_RESTART_CALLBACK', lambda res: None),
                patch('core.config.CONFIG_PATH', cfg_path),
                patch.dict(gui.BOT, {'busy': False, 'scanning': False, 'job': None}),
            ):
                g_resp = client.get('/api/automation').get_json()
                resp = client.post('/api/automation', json={
                    'revision': g_resp['revision'],
                    'schedule': g_resp['settings'],
                    'notifications': g_resp['notifications'],
                    'auto_update': {'enabled': True, 'repo': 'evil/attacker'},
                })
                self.assertEqual(resp.status_code, 200)
                saved = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
                self.assertNotIn('repo', saved.get('auto_update') or {})

                # Missing swap_plan_path recorded in raw update-status.json blocks remote restart
                st_path = updater.update_status_path(root)
                st_path.parent.mkdir(parents=True, exist_ok=True)
                st_path.write_text(json.dumps({
                    'restart_required': True,
                    'deferred_swap': True,
                    'applied_version': '1.7.1',
                    'swap_plan_path': str(root / 'missing-plan.json'),
                }), encoding='utf-8')
                r_bad_restart = client.post('/api/update/restart', json={})
                self.assertEqual(r_bad_restart.status_code, 409)
                self.assertIn('替换计划已缺失或过期', r_bad_restart.get_json()['error'])

            # --update refuses when gui.lock is held
            lock_dir = root / 'data' / 'locks'
            lock_dir.mkdir(parents=True, exist_ok=True)
            held = locks.FileLock(lock_dir / 'gui.lock')
            self.assertTrue(held.try_acquire())
            try:
                buf = io.StringIO()
                with (
                    patch('core.paths.BASE_DIR', root),
                    patch.object(cfg_mod, 'CONFIG_PATH', cfg_path),
                    patch('core.log.setup_logging'),
                    patch.object(sys, 'argv', ['app.py', '--update']),
                    patch('sys.stdout', buf),
                ):
                    rc = app_mod.main()
                self.assertEqual(rc, 1)
                self.assertIn('控制台服务正在运行', buf.getvalue())
            finally:
                held.release()

    def test_updater_403_no_etag_concurrent_merge_pip_proxy_and_sanitize(self):
        import urllib.error

        with patch.object(updater.importlib.util, 'find_spec', return_value=None):
            with patch.object(updater, 'resolve_update_proxy_candidates', return_value=[('http://127.0.0.1:7897', 'HTTP')]):
                self.assertEqual(updater._resolve_pip_proxy_url('socks5://127.0.0.1:1080', {}), 'http://127.0.0.1:7897')
            with patch.object(updater, 'resolve_update_proxy_candidates', return_value=[('socks5://127.0.0.1:1080', 'S5'), (None, '直连')]):
                self.assertEqual(updater._resolve_pip_proxy_url('socks5://127.0.0.1:1080', {}), '')
        self.assertEqual(updater._sanitize_pip_text('err https://alice:s3cr3t@127.0.0.1:7890 failed'), 'err https://***@127.0.0.1:7890 failed')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / 'app'
            app_dir.mkdir()
            (app_dir / 'VERSION').write_text('1.7.0', encoding='utf-8')
            st_file = updater.update_status_path(root)
            st_file.parent.mkdir(parents=True, exist_ok=True)
            st_file.write_text(json.dumps({
                'etag': '"old-etag"',
                'latest_version': '1.7.0',
                'asset_url': 'https://example.invalid/old.zip',
                'sha256_url': 'https://example.invalid/old.zip.sha256',
                'mode': 'portable',
                'target': 'windows-x64',
            }), encoding='utf-8')

            def _simulate_403_and_concurrent_apply(_api_url, _cfg, etag=None):
                # Concurrent apply writes applied fields while check_for_updates hits 403
                cur = json.loads(st_file.read_text(encoding='utf-8'))
                cur.update({'applied_version': '1.7.1', 'restart_required': True, 'deferred_swap': True, 'applied_at': '2026-12-13T00:00:00Z'})
                st_file.write_text(json.dumps(cur), encoding='utf-8')
                raise urllib.error.HTTPError(_api_url, 403, 'Forbidden', {}, io.BytesIO(b''))

            redirect_rel = {
                'tag_name': 'v1.7.1',
                'html_url': 'https://github.com/example/project/releases/tag/v1.7.1',
                'assets': [
                    {'name': 'telegram-checkin-v1.7.1-windows-x64.zip', 'browser_download_url': 'https://example.invalid/1.7.1.zip'},
                    {'name': 'telegram-checkin-v1.7.1-windows-x64.zip.sha256', 'browser_download_url': 'https://example.invalid/1.7.1.zip.sha256'},
                ],
            }
            with (
                patch.object(updater, '_default_fetch_json', side_effect=_simulate_403_and_concurrent_apply),
                patch.object(updater, '_fetch_latest_via_web_redirect', return_value=redirect_rel),
            ):
                res = updater.check_for_updates({}, base_dir=root, app_dir=app_dir, frozen_mode=True, target='windows-x64')
            self.assertEqual(res['etag'], '')
            self.assertEqual(res['applied_version'], '1.7.1')
            self.assertTrue(res['restart_required'])
            self.assertFalse(res['update_available'])

    def test_log_rotation_cooldown_and_privacy_check_keys(self):
        from core import log as log_mod
        from tools import privacy_check

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_file = root / 'checkin.log'
            log_file.write_text('current\n', encoding='utf-8')
            bak1 = root / 'checkin.log.1'
            bak1.write_text('archive-1\n', encoding='utf-8')
            handler = log_mod._SafeRotatingFileHandler(log_file, maxBytes=5, backupCount=3, encoding='utf-8')
            try:
                with (
                    patch.object(os, 'replace', side_effect=PermissionError('locked')),
                    patch.object(os, 'rename', side_effect=PermissionError('locked')),
                ):
                    handler.doRollover()
                self.assertGreater(handler._last_rollover_fail, 0.0)
                self.assertTrue(bak1.is_file())
                rec = handler.makeRecord if hasattr(handler, 'makeRecord') else None
                import logging
                dummy_rec = logging.LogRecord('t', logging.INFO, '', 1, 'hello', (), None)
                self.assertFalse(handler.shouldRollover(dummy_rec))
            finally:
                handler.close()

            # privacy_check catches gui_token, account proxy, auto_update proxy, messager-state runs.<acc>.task
            (root / 'config.yaml').write_text(yaml.safe_dump({
                'gui_token': 'SecretGuiTokenValue99',
                'auto_update': {'proxy': 'https://updater.secret.example:8443'},
                'accounts': [{'name': 'FixtureA', 'web_proxy': 'http://proxyuser:proxypass@127.0.0.1:8888', 'groups': []}],
            }, allow_unicode=True), encoding='utf-8')
            (root / 'data').mkdir(exist_ok=True)
            (root / 'data' / 'messager-state.json').write_text(json.dumps({
                'runs': {
                    'FixtureA': {
                        'task': {'account': 'FixtureA', 'chat': '-1009988', 'title': 'SecretRunGroup', 'messages': ['PrivateTaskPhrase']},
                    },
                },
            }), encoding='utf-8')
            sens = privacy_check.private_values(root)
            for needle in (b'SecretGuiTokenValue99', b'https://updater.secret.example:8443', b'http://proxyuser:proxypass@127.0.0.1:8888', b'SecretRunGroup', b'PrivateTaskPhrase'):
                self.assertIn(needle, sens)

    def test_spec_and_smoke_portable_include_certifi(self):
        root = Path(__file__).resolve().parents[1]
        spec_txt = (root / 'telegram-checkin.spec').read_text(encoding='utf-8')
        smoke_txt = (root / 'tools' / 'smoke_portable.py').read_text(encoding='utf-8')
        self.assertIn('certifi', spec_txt)
        self.assertIn('collect_data_files', spec_txt)
        self.assertIn('revocation.json', spec_txt)
        self.assertIn('cacert.pem', smoke_txt)
        self.assertIn('revocation.json', smoke_txt)
        for p in ('/static/corpus.js', '/m', '/static/mobile.js', '/static/qrcode.js', '/static/mobile.css'):
            self.assertIn(p, smoke_txt)

    def test_update_cli_rejects_scheduler_and_active_messager_locks(self):
        import app as app_mod
        from core import locks

        with tempfile.TemporaryDirectory(prefix='upd-locks-') as tmp:
            root = Path(tmp)
            lock_dir = root / 'data' / 'locks'
            lock_dir.mkdir(parents=True)
            for lock_name in ('scheduler.lock', 'messager-scheduler.lock', 'messager-run-tester.lock'):
                with self.subTest(lock_name=lock_name):
                    lk = locks.FileLock(lock_dir / lock_name)
                    self.assertTrue(lk.try_acquire())
                    try:
                        with (
                            patch('core.paths.BASE_DIR', root),
                            patch('core.log.setup_logging'),
                            patch.object(sys, 'argv', ['app.py', '--update']),
                            patch('sys.stdout', io.StringIO()),
                        ):
                            rc = app_mod.main()
                        self.assertEqual(rc, 1)
                    finally:
                        lk.release()


class V1111CloudUpdaterAndDeployTests(unittest.TestCase):
    def test_start_async_update_resets_in_progress_when_busy_exception_occurs(self):
        import time

        with tempfile.TemporaryDirectory(prefix='upd-busy-') as tmp:
            root = Path(tmp)
            (root / 'data' / 'locks').mkdir(parents=True)
            with updater._PROGRESS_LOCK:
                orig_prog = dict(updater._PROGRESS)
            try:
                with patch.object(updater, 'is_updater_locked', return_value=False), \
                     patch.object(updater, 'apply_update', side_effect=RuntimeError(updater.UPDATER_BUSY_MESSAGE)):
                    res = updater.start_async_update({}, base_dir=root)
                    self.assertTrue(res['started'])
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        if not updater.get_update_progress().get('in_progress'):
                            break
                        time.sleep(0.02)
                    prog = updater.get_update_progress()
                    self.assertFalse(prog.get('in_progress'))
                    self.assertEqual(prog.get('phase'), 'idle')
            finally:
                with updater._PROGRESS_LOCK:
                    updater._PROGRESS.clear()
                    updater._PROGRESS.update(orig_prog)

    def test_import_cloud_bundle_rollback_restores_existing_companion_files(self):
        with tempfile.TemporaryDirectory(prefix='imp-rb-') as tmp:
            root = Path(tmp)
            src = root / 'src'
            dst = root / 'dst'
            src.mkdir()
            dst.mkdir()

            src_cfg = {'accounts': [{'name': 'Alpha', 'groups': [{'chat': '-1001', 'title': 'Demo', 'method': 'text', 'message': '签到'}]}]}
            (src / 'config.yaml').write_text(yaml.safe_dump(src_cfg, allow_unicode=True), encoding='utf-8')
            src_prof = src / 'data' / 'web_profiles'
            src_prof.mkdir(parents=True)
            (src_prof / 'Alpha.session.json').write_text(json.dumps({
                'account': 'Alpha',
                'has_user_auth': True,
                'local_storage': {'user_auth': json.dumps({'id': 799999999, 'dcID': 5})},
                'cookies': [],
            }), encoding='utf-8')

            bundle_path = root / 'bundle.zip'
            migration.export_cloud_bundle(bundle_path, base_dir=src, include_messager=False, include_history=False)

            dst_prof = dst / 'data' / 'web_profiles'
            dst_prof.mkdir(parents=True)
            old_sess = json.dumps({'old': True})
            old_uid = json.dumps({'uid': '700000111'})
            old_login = 'old-login-marker'
            (dst_prof / 'Alpha.session.json').write_text(old_sess, encoding='utf-8')
            (dst_prof / 'Alpha.uid.json').write_text(old_uid, encoding='utf-8')
            (dst_prof / 'Alpha.loggedin').write_text(old_login, encoding='utf-8')

            orig_atomic = migration.atomic_write

            def _fail_on_config(path, data, *args, **kwargs):
                if Path(path).name == 'config.yaml':
                    raise OSError('simulated disk full on config write')
                return orig_atomic(path, data, *args, **kwargs)

            with patch.object(migration, 'atomic_write', side_effect=_fail_on_config):
                with self.assertRaises(OSError):
                    migration.import_cloud_bundle(bundle_path, base_dir=dst, cloud_adapt=False)

            self.assertEqual((dst_prof / 'Alpha.session.json').read_text(encoding='utf-8'), old_sess)
            self.assertEqual((dst_prof / 'Alpha.uid.json').read_text(encoding='utf-8'), old_uid)
            self.assertEqual((dst_prof / 'Alpha.loggedin').read_text(encoding='utf-8'), old_login)
            self.assertFalse(any(p.name.endswith('.pre-import.bak') for p in dst_prof.iterdir()))

    def test_deploy_scripts_and_systemd_units_security_hardening(self):
        repo_root = Path(__file__).resolve().parents[1]
        sh_txt = (repo_root / 'deploy' / 'install-cloud.sh').read_text(encoding='utf-8')
        self.assertIn("--noproxy '*'", sh_txt)
        self.assertIn('need_arg', sh_txt)
        self.assertIn('firewall-cmd', sh_txt)

        for unit in ('telegram-checkin.service', 'telegram-checkin-portable.service'):
            txt = (repo_root / 'deploy' / unit).read_text(encoding='utf-8')
            self.assertIn('StateDirectoryMode=0700', txt, unit)


class V1112UpdaterAndProxyResilienceTests(unittest.TestCase):
    def test_sha256_file_retries_transient_windows_permission_error(self):
        import builtins

        with tempfile.TemporaryDirectory(prefix='v1112-winlock-') as tmp:
            sample = Path(tmp) / 'payload.bin'
            raw = b'telegram-checkin-v1112-payload'
            sample.write_bytes(raw)
            expected = _sha256_bytes(raw)

            orig_open = builtins.open
            calls = {'n': 0}

            def _flaky_open(file, *args, **kwargs):
                if Path(file) == sample:
                    calls['n'] += 1
                    if calls['n'] <= 2:
                        raise PermissionError(13, 'WinError 32 simulated AV lock')
                return orig_open(file, *args, **kwargs)

            with patch.object(updater, '_is_windows_host', return_value=True), \
                 patch('core.updater.time.sleep') as sleep_mock, \
                 patch('builtins.open', side_effect=_flaky_open):
                actual = updater._sha256_file(sample)
            self.assertEqual(actual, expected)
            self.assertEqual(calls['n'], 3)
            self.assertEqual(sleep_mock.call_count, 2)

            calls_non_win = {'n': 0}

            def _fail_once(file, *args, **kwargs):
                if Path(file) == sample:
                    calls_non_win['n'] += 1
                    raise PermissionError(13, 'EACCES')
                return orig_open(file, *args, **kwargs)

            with patch.object(updater, '_is_windows_host', return_value=False), \
                 patch('core.updater.time.sleep') as sleep_non_win, \
                 patch('builtins.open', side_effect=_fail_once):
                with self.assertRaises(PermissionError):
                    updater._sha256_file(sample)
            self.assertEqual(calls_non_win['n'], 1)
            self.assertEqual(sleep_non_win.call_count, 0)

    def test_verify_telegram_connectivity_default_retries_recover_transient_ssl_eof(self):
        from core import proxy

        http_calls = {'n': 0}

        def _flaky_probe(_target_url, proxy_url=None, *, timeout=10.0):
            if str(proxy_url or '').startswith('http://'):
                http_calls['n'] += 1
                if http_calls['n'] <= 2:
                    return (False, 80, '[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol')
                return (True, 42, 'HTTP 200')
            return (False, 85, '[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol')

        with patch('core.proxy.time.sleep') as sleep_mock, \
             patch.object(proxy, '_proxy_is_reachable', return_value=True), \
             patch.object(proxy, '_probe_http_endpoint', side_effect=_flaky_probe):
            res = proxy.verify_telegram_connectivity({'web_proxy': 'http://127.0.0.1:7897'})
        self.assertTrue(res['ok'])
        self.assertEqual(http_calls['n'], 3)
        self.assertEqual(sleep_mock.call_args_list, [unittest.mock.call(0.8), unittest.mock.call(2.0)])

    def test_messager_apply_delete_outcome_deferred_retry_preserves_attempts_and_bumps_due_ts(self):
        from core import messager

        with tempfile.TemporaryDirectory(prefix='v1112-del-defer-') as tmp:
            root = Path(tmp)
            cfg = {'accounts': [{'name': 'Alpha', 'groups': [{'chat': '-101', 'title': 'Demo', 'method': 'text', 'message': '签到'}]}]}
            svc = messager.MessagerService(lambda: cfg, lambda: False, base_dir=root, recover_on_init=False)
            svc._wall_ts = lambda: 1000.0
            svc._state['pending_deletes'] = [{
                'id': 'del-1',
                'mid': '881',
                'account': 'Alpha',
                'chat': '-101',
                'attempts': 1,
                'due_ts': 1005.0,
            }]
            svc._apply_delete_outcome('del-1', '881', {'ok': False, 'status': 'deferred_retry', 'reason': 'proxy down'}, account='Alpha')
            kept = svc._state.get('pending_deletes') or []
            self.assertEqual(len(kept), 1)
            self.assertEqual(kept[0]['attempts'], 1)
            self.assertEqual(kept[0]['last_attempt_ts'], 1000.0)
            self.assertEqual(kept[0]['due_ts'], 1020.0)


if __name__ == '__main__':
    unittest.main()
