"""Offline cross-platform session extraction and cloud migration bundle export/import."""
import asyncio
import copy
import hashlib
import json
import logging
import os
import re
import shutil
import socket
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import yaml

from . import BASE_DIR
from .config import normalize_config, safe_name
from .locks import FileLock
from .paths import account_lock_path, configure_browser_path, resolve_image_path
from .storage import atomic_write

log = logging.getLogger('checkin.migration')

BUNDLE_FORMAT = 'telegram-checkin-cloud-bundle-v1'
_LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1', '[::1]', '0.0.0.0'}
_LINUX_HEADLESS_ARGS = (
    '--disable-dev-shm-usage',
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-gpu',
)
_ROOT_DATA_FILES = (
    'config.yaml',
    'state.json',
    'state.json.bak',
)
_DATA_JSON_FILES = (
    'data/messager.json',
    'data/messager-state.json',
    'data/secrets.json',
    'data/schedule-state.json',
    'data/notification-status.json',
)
_MESSAGER_JSON_FILES = frozenset({'data/messager.json', 'data/messager-state.json'})
_DATA_DIRS = ('history', 'images')
_ALLOWED_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.avif'}
_LINUX_CHROME_BINS = ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser')


def _normalize_rel_image_str(raw):
    text = str(raw or '').strip()
    if not text:
        return ''
    is_win_abs = bool(len(text) >= 3 and text[0].isalpha() and text[1] == ':' and text[2] in ('\\', '/'))
    if not is_win_abs and not text.startswith('\\\\') and not text.startswith('/'):
        return text.replace('\\', '/')
    return text


def _prepare_export_config_and_images(root, cfg):
    """Copy cfg for bundle export, normalize relative image separators and pack external referenced images."""
    if not isinstance(cfg, dict) or not cfg:
        return None, []
    cloned = copy.deepcopy(cfg)
    images_root = (root / 'images').resolve()
    extra_images = {}  # arcname -> Path

    def _remap_single(raw_val):
        text = str(raw_val or '').strip()
        if not text:
            return raw_val
        norm = _normalize_rel_image_str(text)
        src = resolve_image_path(text, base_dir=root)
        try:
            resolved = src.resolve()
        except OSError:
            return norm
        if not resolved.is_file() or resolved.is_symlink() or resolved.suffix.lower() not in _ALLOWED_IMAGE_EXTS:
            return norm
        if resolved.is_relative_to(images_root):
            return resolved.relative_to(root.resolve()).as_posix()
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()[:8]
        safe_stem = re.sub(r'[^A-Za-z0-9._-]+', '_', resolved.name).strip('._') or 'image'
        if not safe_stem.lower().endswith(resolved.suffix.lower()):
            safe_stem = f'{safe_stem}{resolved.suffix.lower()}'
        arcname = f'images/{digest}_{safe_stem}'
        extra_images[arcname] = resolved
        return arcname

    for acc in (cloned.get('accounts') or []):
        if not isinstance(acc, dict):
            continue
        for grp in (acc.get('groups') or []):
            if not isinstance(grp, dict):
                continue
            targets = grp.get('actions') if isinstance(grp.get('actions'), list) and grp.get('actions') else [grp]
            for act in targets:
                if not isinstance(act, dict) or 'image' not in act or act['image'] is None:
                    continue
                if isinstance(act['image'], list):
                    act['image'] = [_remap_single(item) for item in act['image']]
                elif isinstance(act['image'], str):
                    act['image'] = _remap_single(act['image'])
    return cloned, sorted(extra_images.items())


def find_chromium_executable(base_dir=None):
    """Best-effort lookup for an installed Chromium executable across local caches."""
    candidates = []
    env_path = os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '').strip()
    if env_path:
        candidates.append(Path(env_path))
    root = Path(base_dir or BASE_DIR).resolve()
    candidates.extend([root / 'data' / 'browsers', root / '.audit-browsers'])
    if sys.platform == 'win32':
        local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local') / 'ms-playwright'
        candidates.append(local)
    elif sys.platform == 'darwin':
        candidates.append(Path.home() / 'Library' / 'Caches' / 'ms-playwright')
    else:
        candidates.append((Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache')) / 'ms-playwright')

    rel_bins = (
        ('chrome-win64', 'chrome.exe'),
        ('chrome-win', 'chrome.exe'),
        ('chrome-linux', 'chrome'),
        ('chrome-linux64', 'chrome'),
        ('chrome-mac', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'),
        ('chrome-mac-arm64', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'),
    )
    for cache_dir in candidates:
        if not cache_dir.is_dir():
            continue
        for sub in sorted(cache_dir.glob('chromium-*'), reverse=True):
            for rel in rel_bins:
                exe = sub.joinpath(*rel)
                if exe.is_file():
                    return str(exe)
    return None


def _launch_attempts(pw, channel=None, base_dir=None):
    """Build ordered browser launch option variants so offline extraction works across environments."""
    attempts = []
    seen = set()

    def _add(ch=None, exe=None):
        key = (ch or '', exe or '')
        if key in seen:
            return
        seen.add(key)
        opts = {}
        if ch:
            opts['channel'] = ch
        if exe:
            opts['executable_path'] = exe
        attempts.append(opts)

    if channel:
        _add(ch=str(channel).strip())
    default_exe = getattr(pw.chromium, 'executable_path', '')
    if default_exe and Path(default_exe).is_file():
        _add()
    found_exe = find_chromium_executable(base_dir=base_dir)
    if found_exe:
        _add(exe=found_exe)
    if not attempts:
        _add()
    if sys.platform == 'win32':
        _add(ch='msedge')
        _add(ch='chrome')
    return attempts


async def extract_profile_local_storage(profile_dir, *, lock_base_dir=None, channel=None):
    """Read localStorage for https://web.telegram.org/k/ completely offline without network access."""
    profile_path = Path(profile_dir).resolve()
    if not profile_path.is_dir():
        return {}
    lock_root = Path(lock_base_dir or profile_path.parent.parent).resolve()
    profile_lock = FileLock(account_lock_path(lock_root, profile_path.name)).acquire()
    configure_browser_path()
    pw = None
    context = None
    try:
        from playwright.async_api import async_playwright
        pw = await async_playwright().start()
        args = ['--disable-blink-features=AutomationControlled']
        if sys.platform == 'linux':
            args.extend(_LINUX_HEADLESS_ARGS)
        last_err = None
        for extra in _launch_attempts(pw, channel=channel, base_dir=lock_root):
            try:
                context = await pw.chromium.launch_persistent_context(
                    str(profile_path),
                    headless=True,
                    viewport={'width': 1280, 'height': 800},
                    args=args,
                    **extra,
                )
                break
            except Exception as err:
                last_err = err
                context = None
        if context is None:
            raise RuntimeError(f'无法离线启动浏览器读取登录会话：{last_err}') from last_err

        async def _offline_route(route):
            url = route.request.url
            if url.startswith('https://web.telegram.org/'):
                await route.fulfill(
                    status=200,
                    content_type='text/html; charset=utf-8',
                    body='<!doctype html><meta charset="utf-8"><title>offline-export</title>',
                )
            else:
                await route.abort()

        await context.route('**/*', _offline_route)
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto('https://web.telegram.org/k/', wait_until='domcontentloaded', timeout=15000)
        storage = await page.evaluate(
            """() => {
                const out = {};
                for (let i = 0; i < window.localStorage.length; i++) {
                    const k = window.localStorage.key(i);
                    if (k !== null) {
                        const v = window.localStorage.getItem(k);
                        if (typeof v === 'string') out[k] = v;
                    }
                }
                return out;
            }"""
        )
        return storage if isinstance(storage, dict) else {}
    finally:
        if context is not None:
            try:
                await asyncio.wait_for(context.close(), timeout=15)
            except Exception:
                pass
        if pw is not None:
            try:
                await asyncio.wait_for(pw.stop(), timeout=10)
            except Exception:
                pass
        profile_lock.release()


def _safe_add_bytes(archive, arcname, data, manifest_files, mode=0o644):
    info = ZipInfo(arcname, date_time=(2024, 1, 1, 0, 0, 0))
    info.compress_type = ZIP_DEFLATED
    info.external_attr = (0o100000 | mode) << 16
    archive.writestr(info, data)
    manifest_files[arcname] = hashlib.sha256(data).hexdigest()


def _collect_profile_dirs(root, cfg):
    profiles_root = root / 'data' / 'web_profiles'
    seen = set()
    ordered = []
    for acc in (cfg.get('accounts') or []):
        if not isinstance(acc, dict) or not isinstance(acc.get('name'), str):
            continue
        try:
            sname = safe_name(acc['name'])
        except ValueError:
            continue
        key = sname.casefold()
        if key not in seen:
            seen.add(key)
            ordered.append(sname)
    if profiles_root.is_dir():
        for entry in sorted(profiles_root.iterdir()):
            if entry.is_dir() and not entry.is_symlink():
                key = entry.name.casefold()
                if key not in seen:
                    seen.add(key)
                    ordered.append(entry.name)
    return ordered


def _collect_dir_files(root, rel_dir):
    base = (root / rel_dir).resolve()
    if not base.is_dir() or (root / rel_dir).is_symlink():
        return []
    out = []
    for path in sorted(base.rglob('*')):
        if path.is_symlink() or not path.is_file():
            continue
        resolved = path.resolve()
        if not resolved.is_relative_to(base):
            continue
        out.append((resolved.relative_to(root.resolve()).as_posix(), resolved))
    return out


async def export_cloud_bundle_async(output_path, *, base_dir=None, include_messager=True):
    """Export persistent config, optional messager tasks, secrets and offline Telegram localStorage sessions."""
    root = Path(base_dir or BASE_DIR).resolve()
    out_path = Path(output_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f'.{out_path.name}.tmp-{os.getpid()}')

    cfg = {}
    cfg_path = root / 'config.yaml'
    if cfg_path.is_file():
        loaded = yaml.safe_load(cfg_path.read_text(encoding='utf-8')) or {}
        if isinstance(loaded, dict):
            cfg = loaded

    channel = cfg.get('web_browser_channel')
    profile_names = _collect_profile_dirs(root, cfg)
    profiles_root = root / 'data' / 'web_profiles'

    sessions = []
    accounts_with_auth = 0
    for sname in profile_names:
        pdir = profiles_root / sname
        marker_file = profiles_root / f'{sname}.loggedin'
        has_marker = marker_file.is_file()
        storage = {}
        if pdir.is_dir() and not pdir.is_symlink():
            storage = await extract_profile_local_storage(pdir, lock_base_dir=root, channel=channel)
        has_auth = bool(storage.get('user_auth'))
        if has_auth:
            accounts_with_auth += 1
        topics_data = None
        topics_path = pdir / 'checkin-topics.json'
        if topics_path.is_file() and not topics_path.is_symlink():
            try:
                topics_data = json.loads(topics_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                topics_data = None
        drafts = {}
        drafts_dir = pdir / 'checkin-drafts'
        if drafts_dir.is_dir() and not drafts_dir.is_symlink():
            for dfile in sorted(drafts_dir.iterdir()):
                if dfile.is_file() and not dfile.is_symlink():
                    try:
                        drafts[dfile.name] = dfile.read_text(encoding='utf-8')
                    except OSError:
                        pass
        if storage or has_marker or topics_data is not None or drafts or pdir.is_dir():
            sessions.append({
                'account_safe_name': sname,
                'local_storage': storage,
                'has_user_auth': has_auth,
                'loggedin_marker': has_marker,
                'topics': topics_data,
                'drafts': drafts,
            })

    manifest_files = {}
    has_messager = bool(include_messager) and (root / 'data' / 'messager.json').is_file()
    has_secrets = (root / 'data' / 'secrets.json').is_file()
    export_cfg, extra_images = _prepare_export_config_and_images(root, cfg)

    try:
        with ZipFile(tmp_path, 'w', compression=ZIP_DEFLATED) as archive:
            for rel in (*_ROOT_DATA_FILES, *_DATA_JSON_FILES):
                if not include_messager and rel in _MESSAGER_JSON_FILES:
                    continue
                fpath = root / rel
                if fpath.is_file() and not fpath.is_symlink():
                    mode = 0o600 if rel in ('data/secrets.json', 'config.yaml') else 0o644
                    if rel == 'config.yaml' and export_cfg is not None:
                        data_bytes = yaml.safe_dump(export_cfg, allow_unicode=True, sort_keys=False).encode('utf-8')
                    else:
                        data_bytes = fpath.read_bytes()
                    _safe_add_bytes(archive, rel, data_bytes, manifest_files, mode=mode)
            for rel_dir in _DATA_DIRS:
                for arcname, fpath in _collect_dir_files(root, rel_dir):
                    if rel_dir == 'history' and fpath.suffix.lower() != '.csv':
                        continue
                    _safe_add_bytes(archive, arcname, fpath.read_bytes(), manifest_files, mode=0o644)
            for arcname, fpath in extra_images:
                if arcname not in manifest_files:
                    _safe_add_bytes(archive, arcname, fpath.read_bytes(), manifest_files, mode=0o644)
            for sess in sessions:
                arcname = f"sessions/{sess['account_safe_name']}.session.json"
                payload = json.dumps(sess, ensure_ascii=False, indent=2).encode('utf-8')
                _safe_add_bytes(archive, arcname, payload, manifest_files, mode=0o600)

            manifest = {
                'format': BUNDLE_FORMAT,
                'exported_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'source_platform': sys.platform,
                'accounts_exported': len(sessions),
                'accounts_with_auth': accounts_with_auth,
                'has_messager_tasks': has_messager,
                'has_secrets': has_secrets,
                'files': manifest_files,
            }
            manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8')
            info = ZipInfo('BUNDLE-MANIFEST.json', date_time=(2024, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = (0o100644) << 16
            archive.writestr(info, manifest_bytes)
        os.replace(tmp_path, out_path)
        if os.name != 'nt':
            os.chmod(out_path, 0o600)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return {
        'ok': True,
        'path': str(out_path),
        'size_bytes': out_path.stat().st_size,
        'accounts_total': len(sessions),
        'accounts_with_auth': accounts_with_auth,
        'files_count': len(manifest_files),
        'has_messager': has_messager,
        'has_secrets': has_secrets,
    }


def export_cloud_bundle(output_path, *, base_dir=None, include_messager=True):
    """Synchronous wrapper for exporting the cloud migration bundle."""
    return asyncio.run(export_cloud_bundle_async(output_path, base_dir=base_dir, include_messager=include_messager))


def _validate_arcname(name):
    if not isinstance(name, str) or not name or '\\' in name or name.startswith('/'):
        raise ValueError(f'压缩包包含非法路径：{name!r}')
    parts = Path(name).parts
    if any(part in ('', '.', '..') for part in parts):
        raise ValueError(f'压缩包包含不安全路径段：{name!r}')
    return '/'.join(parts)


def _is_loopback_proxy(proxy_url):
    raw = str(proxy_url or '').strip()
    if not raw or raw.lower() in ('direct', 'none'):
        return False, None, None
    norm = 'http:' + raw if raw.startswith('//') else (raw if '://' in raw else 'http://' + raw)
    parsed = urllib.parse.urlsplit(norm)
    host = (parsed.hostname or '').strip().lower()
    if host not in _LOOPBACK_HOSTS:
        return False, host, parsed.port
    port = parsed.port
    if port is None:
        port = 1080 if parsed.scheme.startswith('socks') else 8080
    return True, host, port


def _port_listening(host, port):
    probe_host = '127.0.0.1' if host in ('localhost', '0.0.0.0') else ('::1' if host in ('::1', '[::1]') else host)
    try:
        with socket.create_connection((probe_host, int(port)), timeout=0.3):
            return True
    except OSError:
        return False


def _adapt_imported_config_for_cloud(cfg_path):
    """Adjust Windows-only browser channel, dead loopback proxies and relative image paths on Linux cloud hosts."""
    adaptations = []
    if not cfg_path.is_file():
        return adaptations
    raw = yaml.safe_load(cfg_path.read_text(encoding='utf-8')) or {}
    if not isinstance(raw, dict):
        return adaptations
    changed = False
    channel = str(raw.get('web_browser_channel') or '').strip().lower()
    if channel == 'msedge':
        raw.pop('web_browser_channel', None)
        changed = True
        adaptations.append('已移除仅限桌面的 web_browser_channel=msedge，云端将自动使用内置 Playwright Chromium')
    elif channel == 'chrome' and not any(shutil.which(b) for b in _LINUX_CHROME_BINS):
        raw.pop('web_browser_channel', None)
        changed = True
        adaptations.append('服务器未安装系统 Google Chrome，已自动移除 web_browser_channel=chrome 并切换为内置 Chromium')
    proxy = str(raw.get('web_proxy') or '').strip()
    is_loopback, host, port = _is_loopback_proxy(proxy)
    if is_loopback and not _port_listening(host, port):
        raw.pop('web_proxy', None)
        changed = True
        adaptations.append(f'检测到桌面本地回环代理端口 {port} 在本机未监听，已清除旧 web_proxy 以便云端直连或按服务器环境变量代理')
    img_fixed = 0
    for acc in (raw.get('accounts') or []):
        if not isinstance(acc, dict):
            continue
        for grp in (acc.get('groups') or []):
            if not isinstance(grp, dict):
                continue
            targets = grp.get('actions') if isinstance(grp.get('actions'), list) and grp.get('actions') else [grp]
            for act in targets:
                if not isinstance(act, dict) or 'image' not in act or act['image'] is None:
                    continue
                if isinstance(act['image'], list):
                    updated_list = [_normalize_rel_image_str(x) if isinstance(x, str) else x for x in act['image']]
                    if updated_list != act['image']:
                        act['image'] = updated_list
                        img_fixed += 1
                elif isinstance(act['image'], str):
                    norm = _normalize_rel_image_str(act['image'])
                    if norm != act['image']:
                        act['image'] = norm
                        img_fixed += 1
    if img_fixed:
        changed = True
        adaptations.append(f'已将 {img_fixed} 处签到图片相对路径中的反斜杠统一转换为 Linux 兼容格式')
    if changed:
        normalize_config(raw)
        atomic_write(cfg_path, yaml.safe_dump(raw, allow_unicode=True, sort_keys=False))
    return adaptations


def import_cloud_bundle(bundle_path, *, base_dir=None, cloud_adapt=True):
    """Verify and import a cloud migration bundle into base_dir without overwriting with invalid data."""
    root = Path(base_dir or BASE_DIR).resolve()
    src = Path(bundle_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f'找不到迁移数据包：{src}')

    root.mkdir(parents=True, exist_ok=True)
    with ZipFile(src, 'r') as archive:
        if 'BUNDLE-MANIFEST.json' not in archive.namelist():
            raise ValueError('迁移包缺少 BUNDLE-MANIFEST.json 清单')
        manifest = json.loads(archive.read('BUNDLE-MANIFEST.json').decode('utf-8'))
        if not isinstance(manifest, dict) or manifest.get('format') != BUNDLE_FORMAT:
            raise ValueError('不支持的迁移包格式')
        files_sha = manifest.get('files')
        if not isinstance(files_sha, dict):
            raise ValueError('迁移包清单损坏')

        verified_entries = {}
        for info in archive.infolist():
            if info.is_dir():
                continue
            # Reject symlinks stored inside zip external attributes
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                raise ValueError(f'迁移包不允许包含符号链接：{info.filename}')
            clean_name = _validate_arcname(info.filename)
            if clean_name == 'BUNDLE-MANIFEST.json':
                continue
            if clean_name not in files_sha:
                raise ValueError(f'迁移包包含未登记文件：{clean_name}')
            data = archive.read(info.filename)
            if hashlib.sha256(data).hexdigest() != files_sha[clean_name]:
                raise ValueError(f'迁移包文件校验失败（SHA-256 不匹配）：{clean_name}')
            verified_entries[clean_name] = data

        if set(verified_entries) != set(files_sha):
            missing = sorted(set(files_sha) - set(verified_entries))
            raise ValueError(f'迁移包缺少清单登记的文件：{", ".join(missing)}')

    for rel in ('config.yaml', 'state.json', 'data/messager.json', 'data/secrets.json'):
        existing = root / rel
        if existing.is_file():
            backup = existing.with_name(existing.name + '.pre-import.bak')
            shutil.copy2(existing, backup)

    restored_files = 0
    sessions_staged = 0
    sessions_with_auth = 0
    for arcname, data in verified_entries.items():
        if arcname.startswith('sessions/') and arcname.endswith('.session.json'):
            sname = arcname[len('sessions/'):-len('.session.json')]
            if '/' in sname or not sname:
                raise ValueError(f'无效会话名：{arcname}')
            sess = json.loads(data.decode('utf-8'))
            profiles_root = root / 'data' / 'web_profiles'
            profiles_root.mkdir(parents=True, exist_ok=True)
            pdir = (profiles_root / sname).resolve()
            if not pdir.is_relative_to(profiles_root.resolve()):
                raise ValueError(f'非法会话路径：{sname}')
            with FileLock(account_lock_path(root, sname)):
                storage = sess.get('local_storage') or {}
                has_fresh_auth = bool(sess.get('has_user_auth') or (isinstance(storage, dict) and storage.get('user_auth')))
                preserved_topics = None
                preserved_drafts = {}
                if has_fresh_auth and pdir.is_dir() and not pdir.is_symlink():
                    t_path = pdir / 'checkin-topics.json'
                    if t_path.is_file() and not t_path.is_symlink():
                        try:
                            preserved_topics = t_path.read_text(encoding='utf-8')
                        except OSError:
                            preserved_topics = None
                    d_dir = pdir / 'checkin-drafts'
                    if d_dir.is_dir() and not d_dir.is_symlink():
                        for df in sorted(d_dir.iterdir()):
                            if df.is_file() and not df.is_symlink():
                                try:
                                    preserved_drafts[df.name] = df.read_text(encoding='utf-8')
                                except OSError:
                                    pass
                    shutil.rmtree(pdir, ignore_errors=True)
                pdir.mkdir(parents=True, exist_ok=True)
                if preserved_topics is not None and sess.get('topics') is None:
                    atomic_write(pdir / 'checkin-topics.json', preserved_topics)
                if preserved_drafts:
                    ddir = pdir / 'checkin-drafts'
                    ddir.mkdir(parents=True, exist_ok=True)
                    for dname, dval in preserved_drafts.items():
                        atomic_write(ddir / dname, dval)
                if isinstance(storage, dict) and storage:
                    staged_file = profiles_root / f'{sname}.session.json'
                    atomic_write(staged_file, json.dumps({'local_storage': storage}, ensure_ascii=False))
                    if os.name != 'nt':
                        staged_file.chmod(0o600)
                    sessions_staged += 1
                if sess.get('has_user_auth'):
                    sessions_with_auth += 1
                if sess.get('has_user_auth') or sess.get('loggedin_marker'):
                    atomic_write(profiles_root / f'{sname}.loggedin', 'ok')
                if sess.get('topics') is not None:
                    atomic_write(pdir / 'checkin-topics.json', json.dumps(sess['topics'], ensure_ascii=False, indent=2))
                drafts = sess.get('drafts')
                if isinstance(drafts, dict) and drafts:
                    ddir = pdir / 'checkin-drafts'
                    ddir.mkdir(parents=True, exist_ok=True)
                    for dname, dval in drafts.items():
                        clean_dname = Path(str(dname)).name
                        if clean_dname and isinstance(dval, str):
                            atomic_write(ddir / clean_dname, dval)
            continue

        allowed_prefix = (
            arcname in _ROOT_DATA_FILES
            or arcname in _DATA_JSON_FILES
            or arcname.startswith(('history/', 'images/'))
        )
        if not allowed_prefix:
            raise ValueError(f'不允许写入路径：{arcname}')
        dst = (root / arcname).resolve()
        if not dst.is_relative_to(root):
            raise ValueError(f'目标路径越界：{arcname}')
        dst.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(dst, data)
        if os.name != 'nt' and arcname in ('data/secrets.json', 'config.yaml'):
            dst.chmod(0o600)
        restored_files += 1

    adaptations = []
    if cloud_adapt and sys.platform == 'linux':
        adaptations = _adapt_imported_config_for_cloud(root / 'config.yaml')

    return {
        'ok': True,
        'base_dir': str(root),
        'restored_files': restored_files,
        'sessions_staged': sessions_staged,
        'sessions_with_auth': sessions_with_auth,
        'adaptations': adaptations,
    }
