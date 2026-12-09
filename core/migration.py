"""Offline cross-platform session extraction, cloud migration bundle and cloud-ready package builder."""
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
import tempfile
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import yaml

from . import BASE_DIR
from .config import normalize_config, safe_name
from .diagnostics import _memory_snapshot_mb
from .locks import FileLock
from .paths import RESOURCE_DIR, account_lock_path, configure_browser_path, resolve_image_path, visible_browser_available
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
_COMMON_LITE_ARGS = (
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-extensions',
    '--disable-component-update',
    '--disable-background-networking',
    '--disable-sync',
    '--disable-translate',
    '--mute-audio',
    '--no-pings',
    '--metrics-recording-only',
    '--autoplay-policy=user-gesture-required',
    '--disable-backgrounding-occluded-windows',
    '--disable-renderer-backgrounding',
    '--disable-background-timer-throttling',
    '--disable-features=Translate,BackForwardCache,MediaRouter,OptimizationHints,CalculateNativeWinOcclusion',
    '--disk-cache-size=33554432',
    '--media-cache-size=8388608',
)
_HEADLESS_RENDER_ARGS = (
    '--disable-gpu',
    '--disable-software-rasterizer',
    '--disable-dev-shm-usage',
)


def is_low_resource_mode(cfg=None, *, headless=False, memory_total_mb=None):
    """Determine whether lightweight Chromium flags and reduced-motion optimizations should run."""
    if isinstance(cfg, dict) and isinstance(cfg.get('low_resource_mode'), bool):
        return cfg['low_resource_mode']
    if headless or not visible_browser_available():
        return True
    mem_mb = _detect_host_memory_mb() if memory_total_mb is None else memory_total_mb
    if isinstance(mem_mb, int) and 0 < mem_mb <= 4096:
        return True
    if (os.cpu_count() or 2) <= 2:
        return True
    return False


def build_chromium_launch_args(cfg=None, *, headless=True, low_resource=None):
    """Build cross-platform (especially low-spec Windows/Linux cloud) Chromium args without degrading Telegram K."""
    use_lite = is_low_resource_mode(cfg, headless=headless) if low_resource is None else bool(low_resource)
    args = ['--disable-blink-features=AutomationControlled']
    seen = set(args)

    def _extend(items):
        for item in items:
            if item not in seen:
                seen.add(item)
                args.append(item)

    if headless:
        _extend(_HEADLESS_RENDER_ARGS)
    elif sys.platform == 'linux':
        _extend(_LINUX_HEADLESS_ARGS)
    if use_lite or headless:
        _extend(_COMMON_LITE_ARGS)
    if use_lite:
        _extend(('--renderer-process-limit=2',))
    return args
_ROOT_EXPORT_FILES = (
    'config.yaml',
    'state.json',
)
_ROOT_IMPORT_ALLOWED_FILES = (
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
_MESSAGER_RESUMABLE_STATUSES = frozenset({'running', 'waiting', 'waiting_checkin', 'paused', 'stopping', 'interrupted'})
_ALLOWED_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.avif'}
_LINUX_CHROME_BINS = ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser')

_FULL_CHROMIUM_REL_BINS = (
    ('chrome-win64', 'chrome.exe'),
    ('chrome-win', 'chrome.exe'),
    ('chrome-linux64', 'chrome'),
    ('chrome-linux', 'chrome'),
    ('chrome-mac-arm64', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'),
    ('chrome-mac', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'),
)
_HEADLESS_SHELL_REL_BINS = (
    ('chrome-headless-shell-win64', 'chrome-headless-shell.exe'),
    ('chrome-headless-shell-win', 'chrome-headless-shell.exe'),
    ('chrome-headless-shell-linux64', 'chrome-headless-shell'),
    ('chrome-headless-shell-linux', 'chrome-headless-shell'),
    ('chrome-headless-shell-mac-arm64', 'chrome-headless-shell'),
    ('chrome-headless-shell-mac', 'chrome-headless-shell'),
)


def _normalize_rel_image_str(raw):
    text = str(raw or '').strip()
    if not text:
        return ''
    is_win_abs = bool(len(text) >= 3 and text[0].isalpha() and text[1] == ':' and text[2] in ('\\', '/'))
    if not is_win_abs and not text.startswith('\\\\') and not text.startswith('/'):
        return text.replace('\\', '/')
    return text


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


def _prepare_export_config_and_images(root, cfg):
    """Copy cfg for bundle export, deduplicate referenced images by SHA-256 and normalize image paths."""
    if not isinstance(cfg, dict) or not cfg:
        return None, []
    cloned = copy.deepcopy(cfg)
    root_resolved = root.resolve()
    images_root = (root_resolved / 'images').resolve()

    existing_sha_to_arc = {}
    for arcname, fpath in _collect_dir_files(root_resolved, 'images'):
        if fpath.suffix.lower() not in _ALLOWED_IMAGE_EXTS:
            continue
        try:
            digest_full = hashlib.sha256(fpath.read_bytes()).hexdigest()
        except OSError:
            continue
        existing_sha_to_arc.setdefault(digest_full, (arcname, fpath))

    selected_images = {}  # arcname -> Path
    sha_to_selected_arc = {}  # full_sha -> arcname

    def _remap_single(raw_val):
        text = str(raw_val or '').strip()
        if not text:
            return raw_val
        norm = _normalize_rel_image_str(text)
        src = resolve_image_path(text, base_dir=root_resolved)
        try:
            resolved = src.resolve()
        except OSError:
            return norm
        if not resolved.is_file() or resolved.is_symlink() or resolved.suffix.lower() not in _ALLOWED_IMAGE_EXTS:
            return norm
        try:
            raw_bytes = resolved.read_bytes()
        except OSError:
            return norm
        full_sha = hashlib.sha256(raw_bytes).hexdigest()
        if full_sha in sha_to_selected_arc:
            return sha_to_selected_arc[full_sha]
        if resolved.is_relative_to(images_root):
            arcname = resolved.relative_to(root_resolved).as_posix()
        elif full_sha in existing_sha_to_arc:
            arcname, resolved = existing_sha_to_arc[full_sha]
        else:
            short_sha = full_sha[:8]
            safe_stem = re.sub(r'[^A-Za-z0-9._-]+', '_', resolved.name).strip('._') or 'image'
            if not safe_stem.lower().endswith(resolved.suffix.lower()):
                safe_stem = f'{safe_stem}{resolved.suffix.lower()}'
            arcname = f'images/{short_sha}_{safe_stem}'
        selected_images[arcname] = resolved
        sha_to_selected_arc[full_sha] = arcname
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
    return cloned, sorted(selected_images.items())


def _slim_checkin_state_bytes(raw_bytes):
    """Strip bulky transient dialog lists (_chat_cache) while preserving daily anti-resend ledgers and evidence."""
    try:
        payload = json.loads(raw_bytes.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return raw_bytes
    if not isinstance(payload, dict) or '_chat_cache' not in payload:
        return raw_bytes
    slimmed = {k: v for k, v in payload.items() if k != '_chat_cache'}
    return json.dumps(slimmed, ensure_ascii=False, indent=2).encode('utf-8')


def _slim_messager_state_bytes(raw_bytes):
    """Drop duplicated thousand-line message pools from finished run snapshots while keeping resumable runs intact."""
    try:
        payload = json.loads(raw_bytes.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return raw_bytes
    if not isinstance(payload, dict):
        return raw_bytes
    cloned = copy.deepcopy(payload)
    changed = False
    top_status = str(cloned.get('status') or '').strip().lower()
    if top_status not in _MESSAGER_RESUMABLE_STATUSES:
        top_task = cloned.get('task')
        if isinstance(top_task, dict) and top_task.get('messages'):
            top_task['messages'] = []
            changed = True
    runs = cloned.get('runs')
    if isinstance(runs, dict):
        for r_item in runs.values():
            if not isinstance(r_item, dict):
                continue
            r_status = str(r_item.get('status') or '').strip().lower()
            if r_status not in _MESSAGER_RESUMABLE_STATUSES:
                r_task = r_item.get('task')
                if isinstance(r_task, dict) and r_task.get('messages'):
                    r_task['messages'] = []
                    changed = True
    if not changed:
        return raw_bytes
    return json.dumps(cloned, ensure_ascii=False, indent=2).encode('utf-8')


def _browser_cache_candidates(base_dir=None):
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
    seen = set()
    unique = []
    for c in candidates:
        key = str(c)
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


def _scan_browser_kind(candidates, glob_pattern, rel_bins):
    for cache_dir in candidates:
        if not cache_dir.is_dir():
            continue
        for sub in sorted(cache_dir.glob(glob_pattern), reverse=True):
            for rel in rel_bins:
                exe = sub.joinpath(*rel)
                if exe.is_file():
                    return str(exe)
    return None


def _has_windows_browser(kind):
    if sys.platform != 'win32':
        return False
    prog_roots = [
        os.environ.get('ProgramFiles', r'C:\Program Files'),
        os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'),
        os.environ.get('LOCALAPPDATA', ''),
    ]
    rel = (
        r'Microsoft\Edge\Application\msedge.exe'
        if kind == 'msedge'
        else r'Google\Chrome\Application\chrome.exe'
    )
    return any(root and (Path(root) / rel).is_file() for root in prog_roots)


def detect_installed_browsers(base_dir=None):
    """Inspect available Playwright Chromium (full & headless_shell) and system browsers."""
    candidates = _browser_cache_candidates(base_dir=base_dir)
    full_exe = _scan_browser_kind(candidates, 'chromium-*', _FULL_CHROMIUM_REL_BINS)
    shell_exe = _scan_browser_kind(candidates, 'chromium_headless_shell-*', _HEADLESS_SHELL_REL_BINS)
    if sys.platform == 'win32':
        sys_edge = _has_windows_browser('msedge') or bool(shutil.which('msedge'))
        sys_chrome = _has_windows_browser('chrome') or bool(shutil.which('chrome'))
    elif sys.platform == 'darwin':
        sys_edge = Path('/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge').is_file()
        sys_chrome = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome').is_file()
    else:
        sys_edge = bool(shutil.which('microsoft-edge') or shutil.which('microsoft-edge-stable'))
        sys_chrome = any(bool(shutil.which(b)) for b in _LINUX_CHROME_BINS)
    return {
        'full_chromium': full_exe,
        'headless_shell': shell_exe,
        'system_edge': sys_edge,
        'system_chrome': sys_chrome,
    }


def resolve_chromium_launch_options(pw, *, headless=True, channel=None, base_dir=None):
    """Resolve Playwright launch kwargs so single-kernel installs (only full or only headless-shell) work seamlessly."""
    if channel:
        return {'channel': str(channel).strip()}
    default_exe = getattr(getattr(pw, 'chromium', None), 'executable_path', '')
    default_exists = bool(isinstance(default_exe, str) and default_exe and Path(default_exe).is_file())
    info = detect_installed_browsers(base_dir=base_dir)
    if headless:
        # Playwright 1.49+ defaults headless=True to chromium_headless_shell; if only full chromium is bundled,
        # pass its executable_path explicitly so we never need to bundle both kernels (~120 MB saved).
        if info['headless_shell']:
            shell_p = Path(info['headless_shell']).resolve()
            if default_exists:
                def_p = Path(default_exe).resolve()
                if len(def_p.parents) > 2 and shell_p.is_relative_to(def_p.parents[2]):
                    return {}
            return {'executable_path': info['headless_shell']}
        if info['full_chromium']:
            return {'executable_path': info['full_chromium']}
        if default_exists:
            return {'executable_path': default_exe}
    else:
        if default_exists:
            return {}
        if info['full_chromium']:
            return {'executable_path': info['full_chromium']}
    return {}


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
    info = detect_installed_browsers(base_dir=base_dir)
    if info['headless_shell']:
        _add(exe=info['headless_shell'])
    if info['full_chromium']:
        _add(exe=info['full_chromium'])
    default_exe = getattr(pw.chromium, 'executable_path', '')
    if default_exe and Path(default_exe).is_file():
        _add(exe=default_exe)
        _add()
    if not attempts:
        _add()
    if sys.platform == 'win32':
        _add(ch='msedge')
        _add(ch='chrome')
    elif sys.platform == 'linux' and info['system_chrome']:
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
        args = build_chromium_launch_args(headless=True, low_resource=True)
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
    archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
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
            elif entry.is_file() and not entry.is_symlink() and entry.name.endswith('.session.json'):
                sname = entry.name[:-len('.session.json')]
                key = sname.casefold()
                if sname and key not in seen:
                    seen.add(key)
                    ordered.append(sname)
    return ordered


async def _export_single_account_session(sname, profiles_root, root, channel, sem):
    pdir = profiles_root / sname
    marker_file = profiles_root / f'{sname}.loggedin'
    staged_file = profiles_root / f'{sname}.session.json'
    backup_file = profiles_root / f'{sname}.session.applied.bak'
    has_marker = marker_file.is_file()
    storage = {}
    if pdir.is_dir() and not pdir.is_symlink():
        async with sem:
            storage = await extract_profile_local_storage(pdir, lock_base_dir=root, channel=channel)
    if not storage:
        for cand in (staged_file, backup_file):
            if cand.is_file() and not cand.is_symlink():
                try:
                    staged_payload = json.loads(cand.read_text(encoding='utf-8'))
                    if isinstance(staged_payload, dict) and isinstance(staged_payload.get('local_storage'), dict):
                        storage = staged_payload['local_storage']
                        if storage:
                            break
                except (OSError, ValueError):
                    pass
    has_auth = bool(storage.get('user_auth'))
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
        return {
            'account_safe_name': sname,
            'local_storage': storage,
            'has_user_auth': has_auth,
            'loggedin_marker': has_marker,
            'topics': topics_data,
            'drafts': drafts,
        }
    return None


async def export_cloud_bundle_async(
    output_path,
    *,
    base_dir=None,
    include_messager=True,
    include_history=True,
    max_parallel=3,
):
    """Export persistent config, deduplicated images, optional messager/history, secrets and offline sessions."""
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

    sem = asyncio.Semaphore(max(1, min(6, int(max_parallel or 3))))
    extracted_list = await asyncio.gather(
        *(_export_single_account_session(sname, profiles_root, root, channel, sem) for sname in profile_names)
    )
    sessions = [item for item in extracted_list if item is not None]
    accounts_with_auth = sum(1 for item in sessions if item.get('has_user_auth'))

    manifest_files = {}
    has_messager = bool(include_messager) and (root / 'data' / 'messager.json').is_file()
    has_secrets = (root / 'data' / 'secrets.json').is_file()
    export_cfg, referenced_images = _prepare_export_config_and_images(root, cfg)
    history_entries = _collect_dir_files(root, 'history') if include_history else []
    history_csvs = [(arc, fp) for arc, fp in history_entries if fp.suffix.lower() == '.csv']
    has_history = bool(history_csvs)

    try:
        with ZipFile(tmp_path, 'w', compression=ZIP_DEFLATED, compresslevel=9) as archive:
            for rel in (*_ROOT_EXPORT_FILES, *_DATA_JSON_FILES):
                if not include_messager and rel in _MESSAGER_JSON_FILES:
                    continue
                fpath = root / rel
                if fpath.is_file() and not fpath.is_symlink():
                    mode = 0o600 if rel in ('data/secrets.json', 'config.yaml') else 0o644
                    if rel == 'config.yaml' and export_cfg is not None:
                        data_bytes = yaml.safe_dump(export_cfg, allow_unicode=True, sort_keys=False).encode('utf-8')
                    elif rel == 'state.json':
                        data_bytes = _slim_checkin_state_bytes(fpath.read_bytes())
                    elif rel == 'data/messager-state.json':
                        data_bytes = _slim_messager_state_bytes(fpath.read_bytes())
                    else:
                        data_bytes = fpath.read_bytes()
                    _safe_add_bytes(archive, rel, data_bytes, manifest_files, mode=mode)
            for arcname, fpath in history_csvs:
                _safe_add_bytes(archive, arcname, fpath.read_bytes(), manifest_files, mode=0o644)
            for arcname, fpath in referenced_images:
                if arcname not in manifest_files:
                    _safe_add_bytes(archive, arcname, fpath.read_bytes(), manifest_files, mode=0o644)
            for sess in sessions:
                arcname = f"sessions/{sess['account_safe_name']}.session.json"
                payload = json.dumps(sess, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                _safe_add_bytes(archive, arcname, payload, manifest_files, mode=0o600)

            manifest = {
                'format': BUNDLE_FORMAT,
                'exported_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'source_platform': sys.platform,
                'accounts_exported': len(sessions),
                'accounts_with_auth': accounts_with_auth,
                'account_names': [s['account_safe_name'] for s in sessions],
                'has_messager_tasks': has_messager,
                'has_history': has_history,
                'has_secrets': has_secrets,
                'files': manifest_files,
            }
            manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8')
            info = ZipInfo('BUNDLE-MANIFEST.json', date_time=(2024, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = (0o100644) << 16
            archive.writestr(info, manifest_bytes, compress_type=ZIP_DEFLATED, compresslevel=9)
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
        'images_count': len(referenced_images),
        'has_messager': has_messager,
        'has_history': has_history,
        'has_secrets': has_secrets,
    }


def export_cloud_bundle(output_path, *, base_dir=None, include_messager=True, include_history=True):
    """Synchronous wrapper for exporting the cloud migration bundle."""
    return asyncio.run(
        export_cloud_bundle_async(
            output_path,
            base_dir=base_dir,
            include_messager=include_messager,
            include_history=include_history,
        )
    )


def _validate_arcname(name):
    if not isinstance(name, str) or not name or '\\' in name or name.startswith('/'):
        raise ValueError(f'压缩包包含非法路径：{name!r}')
    parts = Path(name).parts
    if any(part in ('', '.', '..') for part in parts):
        raise ValueError(f'压缩包包含不安全路径段：{name!r}')
    return '/'.join(parts)


def _verify_bundle_entries(bundle_path):
    src = Path(bundle_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f'找不到迁移数据包：{src}')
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
    return src, manifest, verified_entries


def inspect_cloud_bundle(bundle_path):
    """Read-only integrity check and content summary for a cloud migration bundle."""
    src, manifest, verified_entries = _verify_bundle_entries(bundle_path)
    session_names = []
    auth_names = []
    for arcname, data in sorted(verified_entries.items()):
        if arcname.startswith('sessions/') and arcname.endswith('.session.json'):
            sname = arcname[len('sessions/'):-len('.session.json')]
            session_names.append(sname)
            try:
                sess = json.loads(data.decode('utf-8'))
                if sess.get('has_user_auth') or (isinstance(sess.get('local_storage'), dict) and sess['local_storage'].get('user_auth')):
                    auth_names.append(sname)
            except ValueError:
                pass
    return {
        'ok': True,
        'path': str(src),
        'size_bytes': src.stat().st_size,
        'format': manifest.get('format'),
        'exported_at': manifest.get('exported_at', ''),
        'source_platform': manifest.get('source_platform', ''),
        'files_count': len(verified_entries),
        'accounts_exported': len(session_names),
        'accounts_with_auth': len(auth_names),
        'account_names': session_names,
        'authenticated_accounts': auth_names,
        'has_messager': bool('data/messager.json' in verified_entries),
        'has_history': any(k.startswith('history/') for k in verified_entries),
        'has_secrets': bool('data/secrets.json' in verified_entries),
        'images_count': sum(1 for k in verified_entries if k.startswith('images/')),
    }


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


def _detect_host_memory_mb():
    total_mb, _ = _memory_snapshot_mb()
    return total_mb


def adapt_config_for_host(cfg_path, *, target_platform=None, headless_env=None, memory_total_mb=None, force_headless=False):
    """Idempotently adapt browser channel, dead loopback proxies, headless flags, low-RAM limits and image slashes."""
    adaptations = []
    cfg_file = Path(cfg_path)
    if not cfg_file.is_file():
        return adaptations
    raw = yaml.safe_load(cfg_file.read_text(encoding='utf-8')) or {}
    if not isinstance(raw, dict):
        return adaptations
    plat = target_platform or sys.platform
    env_headless = os.environ.get('CHECKIN_CLOUD_HEADLESS', '').strip() == '1'
    is_headless_host = bool(force_headless) or env_headless or ((not visible_browser_available()) if headless_env is None else bool(headless_env))
    mem_mb = _detect_host_memory_mb() if memory_total_mb is None else memory_total_mb

    changed = False
    channel = str(raw.get('web_browser_channel') or '').strip().lower()
    if channel == 'msedge':
        if plat != 'win32':
            raw.pop('web_browser_channel', None)
            changed = True
            adaptations.append('已移除仅限 Windows 的 web_browser_channel=msedge，云端将自动使用内置 Playwright Chromium')
        elif not (_has_windows_browser('msedge') or shutil.which('msedge')):
            raw.pop('web_browser_channel', None)
            changed = True
            adaptations.append('当前 Windows 主机未检测到 Microsoft Edge，已自动切换为内置 Playwright Chromium')
    elif channel == 'chrome':
        has_chrome = (
            (_has_windows_browser('chrome') or bool(shutil.which('chrome')))
            if plat == 'win32'
            else (
                Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome').is_file()
                if plat == 'darwin'
                else any(bool(shutil.which(b)) for b in _LINUX_CHROME_BINS)
            )
        )
        if not has_chrome:
            raw.pop('web_browser_channel', None)
            changed = True
            adaptations.append('服务器未安装系统 Google Chrome，已自动移除 web_browser_channel=chrome 并切换为内置 Chromium')

    proxy = str(raw.get('web_proxy') or '').strip()
    is_loopback, host, port = _is_loopback_proxy(proxy)
    if is_loopback and not _port_listening(host, port):
        raw['web_proxy'] = 'direct'
        changed = True
        adaptations.append(f'检测到旧本地回环代理端口 {port} 在当前主机未监听，已自动将 web_proxy 切换为直连 (direct)')

    if is_headless_host:
        if not raw.get('web_headless'):
            raw['web_headless'] = True
            changed = True
            adaptations.append('检测到无可视桌面服务器环境，已自动启用后台无头浏览器模式 (web_headless=true)')
        sch = raw.get('schedule')
        if isinstance(sch, dict) and sch.get('headless') is False:
            sch['headless'] = True
            changed = True
            adaptations.append('已将每日定时任务切换为后台无头浏览器执行')

    if isinstance(mem_mb, int) and mem_mb > 0:
        safe_cap = 1 if mem_mb <= 1800 else (2 if mem_mb <= 3200 else None)
        cur_conc = raw.get('messager_max_concurrency')
        cur_val = int(cur_conc) if isinstance(cur_conc, int) and not isinstance(cur_conc, bool) else 3
        if safe_cap is not None and cur_val > safe_cap:
            raw['messager_max_concurrency'] = safe_cap
            changed = True
            adaptations.append(f'检测到主机物理内存为 {mem_mb} MB，已将最大并发浏览器上限收敛为 {safe_cap} 以防内存溢出')
        if mem_mb <= 4096 and 'low_resource_mode' not in raw:
            raw['low_resource_mode'] = True
            changed = True
            adaptations.append(f'检测到低配主机（内存 {mem_mb} MB），已自动启用浏览器轻量省资源模式')
    elif is_headless_host and 'low_resource_mode' not in raw:
        raw['low_resource_mode'] = True
        changed = True
        adaptations.append('已自动启用无头云主机浏览器轻量省资源模式')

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
        adaptations.append(f'已将 {img_fixed} 处签到图片相对路径中的反斜杠统一转换为跨平台兼容格式')
    if changed:
        normalize_config(raw)
        atomic_write(cfg_file, yaml.safe_dump(raw, allow_unicode=True, sort_keys=False))
    return adaptations


def import_cloud_bundle(bundle_path, *, base_dir=None, cloud_adapt=True, force_headless=False):
    """Verify and import a cloud migration bundle into base_dir without overwriting with invalid data."""
    root = Path(base_dir or BASE_DIR).resolve()
    _, _, verified_entries = _verify_bundle_entries(bundle_path)
    root.mkdir(parents=True, exist_ok=True)

    for rel in ('config.yaml', 'state.json', 'data/messager.json', 'data/secrets.json'):
        existing = root / rel
        if existing.is_file():
            backup = existing.with_name(existing.name + '.pre-import.bak')
            shutil.copy2(existing, backup)

    restored_files = 0
    sessions_staged = 0
    sessions_with_auth = 0
    account_names = []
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
            account_names.append(sname)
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
                    (profiles_root / f'{sname}.session.applied.bak').unlink(missing_ok=True)
                    if os.name != 'nt':
                        staged_file.chmod(0o600)
                    sessions_staged += 1
                elif has_fresh_auth:
                    (profiles_root / f'{sname}.session.applied.bak').unlink(missing_ok=True)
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
            arcname in _ROOT_IMPORT_ALLOWED_FILES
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

    adaptations = adapt_config_for_host(root / 'config.yaml', force_headless=force_headless) if cloud_adapt else []

    return {
        'ok': True,
        'base_dir': str(root),
        'restored_files': restored_files,
        'sessions_staged': sessions_staged,
        'sessions_with_auth': sessions_with_auth,
        'account_names': sorted(account_names),
        'adaptations': adaptations,
    }


def _windows_cloud_scripts(version):
    start_bat = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'set "CHECKIN_HOME=%~dp0user_data"\r\n'
        'set "PLAYWRIGHT_BROWSERS_PATH=%~dp0user_data\\data\\browsers"\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --adapt-cloud >nul 2>nul\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --install-browser --no-shell --if-missing\r\n'
        'if errorlevel 1 (\r\n'
        '  echo Chromium 浏览器内核安装或校验失败，请检查网络或代理设置。\r\n'
        '  if not "%CHECKIN_NO_BROWSER%"=="1" pause\r\n'
        '  exit /b 1\r\n'
        ')\r\n'
        'echo 正在启动 Telegram Checkin 控制台: http://127.0.0.1:8577 ...\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --gui\r\n'
        'if errorlevel 1 if not "%CHECKIN_NO_BROWSER%"=="1" pause\r\n'
    )
    headless_svc_bat = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'set "CHECKIN_HOME=%~dp0user_data"\r\n'
        'set "PLAYWRIGHT_BROWSERS_PATH=%~dp0user_data\\data\\browsers"\r\n'
        'set "CHECKIN_NO_BROWSER=1"\r\n'
        'set "CHECKIN_BACKGROUND_DAEMON=1"\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --adapt-cloud --headless >nul 2>nul\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --install-browser --no-shell --if-missing >nul 2>nul\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --gui\r\n'
    )
    doctor_bat = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'set "CHECKIN_HOME=%~dp0user_data"\r\n'
        'set "PLAYWRIGHT_BROWSERS_PATH=%~dp0user_data\\data\\browsers"\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --adapt-cloud\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --doctor --browser --network\r\n'
        'echo.\r\n'
        'if not "%CHECKIN_NO_BROWSER%"=="1" pause\r\n'
    )
    probe_bat = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'set "CHECKIN_HOME=%~dp0user_data"\r\n'
        'set "PLAYWRIGHT_BROWSERS_PATH=%~dp0user_data\\data\\browsers"\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --adapt-cloud >nul 2>nul\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --probe\r\n'
        'echo.\r\n'
        'if not "%CHECKIN_NO_BROWSER%"=="1" pause\r\n'
    )
    autostart_ps1 = (
        'param(\r\n'
        '    [ValidateSet("boot", "logon")]\r\n'
        '    [string]$Mode = "boot",\r\n'
        '    [Parameter(Mandatory = $true)]\r\n'
        '    [string]$ServiceBat,\r\n'
        '    [Parameter(Mandatory = $true)]\r\n'
        '    [string]$WorkDir,\r\n'
        '    [string]$DryRunXml = ""\r\n'
        ')\r\n'
        '$ErrorActionPreference = "Stop"\r\n'
        '$wd = $WorkDir.TrimEnd([char]92)\r\n'
        'if ($wd.Length -eq 2 -and $wd[1] -eq [char]58) { $wd += [char]92 }\r\n'
        '$escArgs = [System.Security.SecurityElement]::Escape("/c `"$ServiceBat`"")\r\n'
        '$escWd = [System.Security.SecurityElement]::Escape($wd)\r\n'
        'if ($Mode -eq "boot") {\r\n'
        '    $triggerXml = "<BootTrigger><Enabled>true</Enabled><Delay>PT30S</Delay></BootTrigger>"\r\n'
        '    $principalXml = "<UserId>S-1-5-18</UserId><RunLevel>HighestAvailable</RunLevel>"\r\n'
        '} else {\r\n'
        '    $curUser = [System.Security.SecurityElement]::Escape([System.Security.Principal.WindowsIdentity]::GetCurrent().Name)\r\n'
        '    $triggerXml = "<LogonTrigger><Enabled>true</Enabled></LogonTrigger>"\r\n'
        '    $principalXml = "<UserId>$curUser</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel>"\r\n'
        '}\r\n'
        '$xml = @"\r\n'
        '<?xml version="1.0" encoding="UTF-16"?>\r\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\r\n'
        '  <Triggers>\r\n'
        '    $triggerXml\r\n'
        '  </Triggers>\r\n'
        '  <Principals>\r\n'
        '    <Principal id="Author">\r\n'
        '      $principalXml\r\n'
        '    </Principal>\r\n'
        '  </Principals>\r\n'
        '  <Settings>\r\n'
        '    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\r\n'
        '    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\r\n'
        '    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\r\n'
        '    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\r\n'
        '    <RestartOnFailure>\r\n'
        '      <Interval>PT1M</Interval>\r\n'
        '      <Count>3</Count>\r\n'
        '    </RestartOnFailure>\r\n'
        '  </Settings>\r\n'
        '  <Actions Context="Author">\r\n'
        '    <Exec>\r\n'
        '      <Command>cmd.exe</Command>\r\n'
        '      <Arguments>$escArgs</Arguments>\r\n'
        '      <WorkingDirectory>$escWd</WorkingDirectory>\r\n'
        '    </Exec>\r\n'
        '  </Actions>\r\n'
        '</Task>\r\n'
        '"@\r\n'
        'if ($DryRunXml) {\r\n'
        '    [System.IO.File]::WriteAllText($DryRunXml, $xml, [System.Text.Encoding]::Unicode)\r\n'
        '    exit 0\r\n'
        '}\r\n'
        '$xmlTmp = Join-Path ([System.IO.Path]::GetTempPath()) ("tg_checkin_autostart_" + [Guid]::NewGuid().ToString("N").Substring(0, 8) + ".xml")\r\n'
        'try {\r\n'
        '    [System.IO.File]::WriteAllText($xmlTmp, $xml, [System.Text.Encoding]::Unicode)\r\n'
        '    & schtasks /Create /F /TN "TelegramCheckinWorkbench" /XML $xmlTmp\r\n'
        '    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\r\n'
        '} finally {\r\n'
        '    Remove-Item -LiteralPath $xmlTmp -Force -ErrorAction SilentlyContinue\r\n'
        '}\r\n'
    )
    autostart_on = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'set "TASK_MODE=boot"\r\n'
        'if /I "%~1"=="/logon" set "TASK_MODE=logon"\r\n'
        'powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0Install-AutoStart-Task.ps1" -Mode "%TASK_MODE%" -ServiceBat "%~dp0Run-Headless-Service.bat" -WorkDir "%~dp0"\r\n'
        'if errorlevel 1 (\r\n'
        '  echo 注册开机自启失败，请右键「以管理员身份运行」本脚本。\r\n'
        '  if not "%CHECKIN_NO_BROWSER%"=="1" pause\r\n'
        '  exit /b 1\r\n'
        ')\r\n'
        'echo 已注册无人值守自启任务 TelegramCheckinWorkbench（无 72 小时限杀、失败自动重启）。\r\n'
        'if /I "%TASK_MODE%"=="boot" echo 当前模式：系统开机后无需 RDP 登录即自动后台无头运行（可传参 /logon 改用登录触发）。\r\n'
        'if not "%CHECKIN_NO_BROWSER%"=="1" pause\r\n'
    )
    autostart_off = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'schtasks /Delete /F /TN "TelegramCheckinWorkbench"\r\n'
        'if not "%CHECKIN_NO_BROWSER%"=="1" pause\r\n'
    )
    readme_txt = (
        f'Telegram Checkin Windows 云服务器开箱即用包 (v{version})\r\n'
        '========================================================\r\n\r\n'
        '一、推荐部署位置\r\n'
        '请将本压缩包整体解压至英文路径（例如 C:\\TelegramCheckin），\r\n'
        '保持 app\\、user_data\\ 与根目录启动脚本同级。\r\n\r\n'
        '二、快速上线步骤\r\n'
        '1. 先在旧本机退出 Telegram Checkin 控制台与定时任务，避免双端同时调度同一账号。\r\n'
        '2. 桌面首次启动可双击 Start-GUI.bat：\r\n'
        '   - 自动检测云端未监听的旧本机回环代理并切换为 direct 直连，按云服务器内存自动收敛安全并发数；\r\n'
        '   - 若包内未内置浏览器内核，仅在缺失时按需下载精简版单内核 Chromium（省去约 120 MB 冗余 headless_shell）；\r\n'
        '   - 自动在 http://127.0.0.1:8577 打开控制台并托管每日定时计划。\r\n'
        '3. 后台常驻运行：可运行 Run-Headless-Service.bat 纯无头常驻（自动强制开启无头模式、禁弹窗）。\r\n'
        '4. 可选核验：双击 Check-Doctor.bat 自检环境与网络；双击 Probe-Accounts-ReadOnly.bat 只读核验免扫码登录会话。\r\n'
        '5. 7x24 无人值守自启：右键以管理员身份运行 Install-AutoStart-Task.bat（搭配 Install-AutoStart-Task.ps1），默认注册系统开机 30 秒后后台无头自启（无需人工 RDP 登录），已解除 Windows 计划任务默认 72 小时强杀限制并开启失败自动重启（如需仅在登录桌面后触发可加参数 /logon）。\r\n'
    )
    return {
        'Start-GUI.bat': start_bat.encode('utf-8'),
        'Run-Headless-Service.bat': headless_svc_bat.encode('utf-8'),
        'Check-Doctor.bat': doctor_bat.encode('utf-8'),
        'Probe-Accounts-ReadOnly.bat': probe_bat.encode('utf-8'),
        'Install-AutoStart-Task.ps1': autostart_ps1.encode('utf-8-sig'),
        'Install-AutoStart-Task.bat': autostart_on.encode('utf-8'),
        'Uninstall-AutoStart-Task.bat': autostart_off.encode('utf-8'),
        'README-Windows-Cloud.txt': readme_txt.encode('utf-8'),
    }


def _resolve_portable_app_dir(app_dir=None, base_dir=None):
    if app_dir:
        p = Path(app_dir).resolve()
        if p.is_dir() and ((p / 'telegram-checkin.exe').is_file() or (p / 'telegram-checkin').is_file()):
            return p
        raise FileNotFoundError(f'指定的独立程序目录无效或缺少可执行文件：{p}')
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    root = Path(base_dir or RESOURCE_DIR).resolve()
    candidate = root / 'build' / 'native' / 'dist' / 'telegram-checkin'
    if candidate.is_dir() and ((candidate / 'telegram-checkin.exe').is_file() or (candidate / 'telegram-checkin').is_file()):
        return candidate
    raise FileNotFoundError('未找到已构建的独立程序目录（请先构建独立包或通过 --app-dir 指定）')


async def build_cloud_ready_package_async(
    output_path,
    *,
    app_dir=None,
    base_dir=None,
    include_messager=False,
    include_history=True,
    include_browser=False,
):
    """Build a clean, deduplicated, lock-free Windows/portable Cloud-Ready package with staged offline sessions."""
    root = Path(base_dir or BASE_DIR).resolve()
    portable_dir = _resolve_portable_app_dir(app_dir=app_dir, base_dir=root)
    out_path = Path(output_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = out_path.with_name(f'.{out_path.name}.tmp-{os.getpid()}')

    ver_file = portable_dir / 'VERSION'
    version = ver_file.read_text(encoding='utf-8').strip() if ver_file.is_file() else 'latest'

    tmp_stage = Path(tempfile.mkdtemp(prefix='tg_cloud_ready_'))
    try:
        bundle_tmp = tmp_stage / 'bundle.zip'
        exp_res = await export_cloud_bundle_async(
            bundle_tmp,
            base_dir=root,
            include_messager=include_messager,
            include_history=include_history,
        )
        user_data_stage = tmp_stage / 'user_data'
        # Unpack verified bundle cleanly into user_data_stage without running host-specific port checks yet;
        # Start-GUI.bat runs --adapt-cloud on the actual target cloud server at first boot!
        import_cloud_bundle(bundle_tmp, base_dir=user_data_stage, cloud_adapt=False)
        for bak in user_data_stage.rglob('*.pre-import.bak'):
            bak.unlink(missing_ok=True)
        locks_dir = user_data_stage / 'data' / 'locks'
        if locks_dir.is_dir():
            shutil.rmtree(locks_dir, ignore_errors=True)
        # Normalize image slashes ahead of time without touching loopback proxy on build machine
        cfg_stage = user_data_stage / 'config.yaml'
        if cfg_stage.is_file():
            cfg_obj = yaml.safe_load(cfg_stage.read_text(encoding='utf-8')) or {}
            if isinstance(cfg_obj, dict):
                cfg_obj['web_headless'] = bool(cfg_obj.get('web_headless', False))
                atomic_write(cfg_stage, yaml.safe_dump(cfg_obj, allow_unicode=True, sort_keys=False))

        browser_included = None
        with ZipFile(tmp_zip, 'w', compression=ZIP_DEFLATED, compresslevel=9) as zf:
            prefix = 'TelegramCheckin'
            for name, content in _windows_cloud_scripts(version).items():
                info = ZipInfo(f'{prefix}/{name}', date_time=(2024, 1, 1, 0, 0, 0))
                info.compress_type = ZIP_DEFLATED
                info.external_attr = (0o100755 if name.endswith('.bat') else 0o100644) << 16
                zf.writestr(info, content, compress_type=ZIP_DEFLATED, compresslevel=9)

            for p in sorted(portable_dir.rglob('*')):
                if p.is_file() and not p.is_symlink() and '.upgrade_trash' not in p.parts:
                    rel = p.relative_to(portable_dir).as_posix()
                    zf.write(p, f'{prefix}/app/{rel}')

            for p in sorted(user_data_stage.rglob('*')):
                if p.is_file() and not p.is_symlink():
                    rel = p.relative_to(user_data_stage).as_posix()
                    zf.write(p, f'{prefix}/user_data/{rel}')

            if include_browser:
                b_info = detect_installed_browsers(base_dir=root)
                chosen_exe = b_info['full_chromium'] or b_info['headless_shell']
                if chosen_exe:
                    exe_path = Path(chosen_exe).resolve()
                    # Locate the top chromium-<rev> directory (parent of chrome-win64 / chrome-linux64)
                    kernel_dir = next(
                        (anc for anc in exe_path.parents if anc.name.startswith(('chromium-', 'chromium_headless_shell-'))),
                        None,
                    )
                    if kernel_dir and kernel_dir.is_dir():
                        browser_included = kernel_dir.name
                        for p in sorted(kernel_dir.rglob('*')):
                            if p.is_file() and not p.is_symlink():
                                rel = p.relative_to(kernel_dir.parent).as_posix()
                                zf.write(p, f'{prefix}/user_data/data/browsers/{rel}')

        os.replace(tmp_zip, out_path)
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)
        shutil.rmtree(tmp_stage, ignore_errors=True)

    sha_hex = hashlib.sha256(out_path.read_bytes()).hexdigest()
    sha_path = out_path.with_name(out_path.name + '.sha256')
    sha_path.write_text(f'{sha_hex}  {out_path.name}\n', encoding='ascii')

    return {
        'ok': True,
        'path': str(out_path),
        'sha256_path': str(sha_path),
        'sha256': sha_hex,
        'size_bytes': out_path.stat().st_size,
        'version': version,
        'accounts_total': exp_res['accounts_total'],
        'accounts_with_auth': exp_res['accounts_with_auth'],
        'has_messager': exp_res['has_messager'],
        'has_history': exp_res['has_history'],
        'browser_included': browser_included,
    }


def build_cloud_ready_package(
    output_path,
    *,
    app_dir=None,
    base_dir=None,
    include_messager=False,
    include_history=True,
    include_browser=False,
):
    """Synchronous wrapper for building a standalone Cloud-Ready deployment zip."""
    return asyncio.run(
        build_cloud_ready_package_async(
            output_path,
            app_dir=app_dir,
            base_dir=base_dir,
            include_messager=include_messager,
            include_history=include_history,
            include_browser=include_browser,
        )
    )
