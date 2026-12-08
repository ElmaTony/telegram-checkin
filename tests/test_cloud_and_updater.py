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
from core import config, migration, updater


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
            win_cloud_cfg = root / 'win_cloud_config.yaml'
            win_cloud_cfg.write_text(yaml.safe_dump(cfg_obj, allow_unicode=True), encoding='utf-8')
            adapts = migration.adapt_config_for_host(
                win_cloud_cfg,
                target_platform='win32',
                headless_env=True,
                memory_total_mb=1500,
            )
            self.assertGreaterEqual(len(adapts), 3)
            adapted = yaml.safe_load(win_cloud_cfg.read_text(encoding='utf-8'))
            self.assertNotIn('web_proxy', adapted)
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
            '--disable-software-rasterizer',
            '--autoplay-policy=user-gesture-required',
            '--disable-renderer-backgrounding',
            '--renderer-process-limit=2',
            '--disk-cache-size=33554432',
        ):
            self.assertIn(flag, lite_args)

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


if __name__ == '__main__':
    unittest.main()
