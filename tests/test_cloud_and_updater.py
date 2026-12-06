"""Tests for cross-platform cloud migration, session restore, auto recheck, and verified auto-updater."""
import asyncio
import hashlib
import io
import json
import os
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


if __name__ == '__main__':
    unittest.main()
