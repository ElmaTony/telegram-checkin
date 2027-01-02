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
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import yaml

from . import BASE_DIR
from .config import normalize_config, safe_name, validate_config
from .diagnostics import _memory_snapshot_mb
from .locks import FileLock
from .messager_auth import extract_uid_from_local_storage, try_normalize_uid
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
    'data/messager-license.json',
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
    ('chrome-linux-arm64', 'chrome'),
    ('chrome-linux', 'chrome'),
    ('chrome-mac-arm64', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'),
    ('chrome-mac-x64', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'),
    ('chrome-mac', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'),
    ('chrome-mac-arm64', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'),
    ('chrome-mac-x64', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'),
    ('chrome-mac', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'),
)
_HEADLESS_SHELL_REL_BINS = (
    ('chrome-headless-shell-win64', 'chrome-headless-shell.exe'),
    ('chrome-headless-shell-win', 'chrome-headless-shell.exe'),
    ('chrome-headless-shell-linux64', 'chrome-headless-shell'),
    ('chrome-headless-shell-linux-arm64', 'chrome-headless-shell'),
    ('chrome-headless-shell-linux', 'chrome-headless-shell'),
    ('chrome-headless-shell-mac-arm64', 'chrome-headless-shell'),
    ('chrome-headless-shell-mac-x64', 'chrome-headless-shell'),
    ('chrome-headless-shell-mac', 'chrome-headless-shell'),
    ('chrome-linux', 'headless_shell'),
)
_MAX_BUNDLE_UNCOMPRESSED_BYTES = 128 * 1024 * 1024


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


def _prepare_export_config_and_images(root, cfg, *, missing_out=None):
    """Copy cfg for bundle export, deduplicate referenced images by SHA-256 and normalize image paths."""
    if not isinstance(cfg, dict) or not cfg:
        return None, []
    cloned = copy.deepcopy(cfg)
    root_resolved = root.resolve()
    images_root = (root_resolved / 'images').resolve()

    has_any_image = False
    for acc in (cloned.get('accounts') or []):
        if not isinstance(acc, dict):
            continue
        for grp in (acc.get('groups') or []):
            if not isinstance(grp, dict):
                continue
            targets = grp.get('actions') if isinstance(grp.get('actions'), list) and grp.get('actions') else [grp]
            for act in targets:
                if isinstance(act, dict) and act.get('image'):
                    has_any_image = True
                    break
            if has_any_image:
                break
        if has_any_image:
            break

    existing_sha_to_arc = {}
    if has_any_image:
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
    missing_seen = set()

    def _record_missing(raw_text):
        if missing_out is not None and raw_text and raw_text not in missing_seen:
            missing_seen.add(raw_text)
            missing_out.append(raw_text)

    def _has_symlink_in_chain(path_obj):
        try:
            cur = path_obj
            checked = 0
            while checked < 64:
                if cur.is_symlink():
                    return True
                if cur == root_resolved or cur.parent == cur:
                    break
                cur = cur.parent
                checked += 1
        except OSError:
            return True
        return False

    def _remap_single(raw_val):
        text = str(raw_val or '').strip()
        if not text:
            return raw_val
        norm = _normalize_rel_image_str(text)
        src = resolve_image_path(text, base_dir=root_resolved)
        try:
            # 逐级检查原路径与所有父目录是否存在符号链接，防止目录级 symlink 逃逸到外部
            if _has_symlink_in_chain(src):
                _record_missing(text)
                return norm
            resolved = src.resolve()
        except OSError:
            _record_missing(text)
            return norm
        if not resolved.is_file() or resolved.suffix.lower() not in _ALLOWED_IMAGE_EXTS:
            _record_missing(text)
            return norm
        try:
            raw_bytes = resolved.read_bytes()
        except OSError:
            _record_missing(text)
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


def _browser_rev_key(path_obj):
    m = re.search(r'-(\d+)$', path_obj.name)
    return (int(m.group(1)) if m else -1, path_obj.name)


def _scan_browser_kind(candidates, glob_pattern, rel_bins):
    for cache_dir in candidates:
        if not cache_dir.is_dir():
            continue
        for sub in sorted(cache_dir.glob(glob_pattern), key=_browser_rev_key, reverse=True):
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


def _extract_browser_root_and_rev(exe_path):
    """Extract (cache_root_path, revision_int_or_None) from a Playwright browser binary path."""
    try:
        p = Path(exe_path).resolve()
    except OSError:
        p = Path(exe_path)
    for anc in p.parents:
        m = re.fullmatch(r'(?:chromium|chromium_headless_shell)-(\d+)', anc.name)
        if m:
            return anc.parent, int(m.group(1))
    return (p.parents[2] if len(p.parents) > 2 else p.parent), None


def has_telegram_auth_storage(storage):
    """Return True when Telegram Web K localStorage holds valid session credentials (legacy or multi-account)."""
    if not isinstance(storage, dict):
        return False
    if str(storage.get('user_auth') or '').strip():
        return True
    for idx in range(1, 5):
        raw_acc = str(storage.get(f'account{idx}') or '').strip()
        if not raw_acc:
            continue
        try:
            parsed = json.loads(raw_acc)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and (
            parsed.get('userId')
            or parsed.get('auth_key')
            or any(parsed.get(f'dc{dc}_auth_key') for dc in range(1, 6))
        ):
            return True
    if any(str(storage.get(f'dc{dc}_auth_key') or '').strip() for dc in range(1, 6)):
        return True
    return bool(str(storage.get('auth_key_fingerprint') or '').strip())


def _prefer_full_chromium_over_shell(info):
    """Prefer full Chromium when present at equal or newer revision to avoid dual-kernel profile corruption."""
    full = info.get('full_chromium')
    shell = info.get('headless_shell')
    if not full:
        return False
    if not shell:
        return True
    _, full_rev = _extract_browser_root_and_rev(full)
    _, shell_rev = _extract_browser_root_and_rev(shell)
    return shell_rev is None or (full_rev is not None and full_rev >= shell_rev)


def resolve_chromium_launch_options(pw, *, headless=True, channel=None, base_dir=None):
    """Resolve Playwright launch kwargs so single-kernel and matched-revision installs stay consistent."""
    if channel:
        return {'channel': str(channel).strip()}
    default_exe = getattr(getattr(pw, 'chromium', None), 'executable_path', '')
    default_exists = bool(isinstance(default_exe, str) and default_exe and Path(default_exe).is_file())
    info = detect_installed_browsers(base_dir=base_dir)
    if headless:
        # 完整 Chromium 已安装且版本不低于 headless_shell 时，无头与有头统一使用同一完整内核，避免双内核交替写 Profile 导致登录态丢失
        if _prefer_full_chromium_over_shell(info):
            return {'executable_path': info['full_chromium']}
        if info['headless_shell']:
            shell_root, shell_rev = _extract_browser_root_and_rev(info['headless_shell'])
            if default_exists:
                def_root, def_rev = _extract_browser_root_and_rev(default_exe)
                if shell_root == def_root:
                    if def_rev is not None and shell_rev is not None:
                        if def_rev == shell_rev:
                            return {}
                        if def_rev > shell_rev:
                            return {'executable_path': default_exe}
                    else:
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
    if _prefer_full_chromium_over_shell(info):
        if info['full_chromium']:
            _add(exe=info['full_chromium'])
        if info['headless_shell']:
            _add(exe=info['headless_shell'])
    else:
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
    lock_root = Path(lock_base_dir).resolve() if lock_base_dir is not None else (profile_path.parents[2] if len(profile_path.parents) > 2 else profile_path.parent)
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

    def _read_staged_storage(*, allow_backup=True):
        cands = (staged_file, backup_file) if allow_backup else (staged_file,)
        for cand in cands:
            if cand.is_file() and not cand.is_symlink():
                try:
                    staged_payload = json.loads(cand.read_text(encoding='utf-8'))
                    if isinstance(staged_payload, dict) and isinstance(staged_payload.get('local_storage'), dict):
                        if staged_payload['local_storage']:
                            return staged_payload['local_storage']
                except (OSError, ValueError):
                    pass
        return {}

    has_staged_hint = any(cand.is_file() and not cand.is_symlink() for cand in (staged_file, backup_file))
    has_browser_data = False
    if pdir.is_dir() and not pdir.is_symlink():
        # Fresh import creates empty pdir (or only checkin-topics.json/checkin-drafts) while holding .session.json.
        has_browser_data = any(
            entry.name not in ('checkin-topics.json', 'checkin-drafts')
            for entry in pdir.iterdir()
        )
    if pdir.is_dir() and not pdir.is_symlink() and (has_browser_data or not has_staged_hint):
        async with sem:
            try:
                storage = await extract_profile_local_storage(pdir, lock_base_dir=root, channel=channel)
            except Exception:
                staged_fallback = _read_staged_storage(allow_backup=not has_browser_data)
                if staged_fallback:
                    storage = staged_fallback
                else:
                    raise
    if not storage or not has_telegram_auth_storage(storage):
        staged_fallback = _read_staged_storage(allow_backup=not has_browser_data)
        if staged_fallback and (not storage or has_telegram_auth_storage(staged_fallback)):
            storage = staged_fallback
    has_auth = has_telegram_auth_storage(storage)
    extracted_uid, _ = extract_uid_from_local_storage(storage)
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
            'uid': extracted_uid,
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
    max_parallel=None,
):
    """Export persistent config, deduplicated images, optional messager/history, secrets and offline sessions."""
    root = Path(base_dir or BASE_DIR).resolve()
    out_path = Path(output_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f'.{out_path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}')

    cfg = {}
    cfg_path = root / 'config.yaml'
    if cfg_path.is_file():
        loaded = yaml.safe_load(cfg_path.read_text(encoding='utf-8')) or {}
        if isinstance(loaded, dict):
            cfg = loaded

    channel = cfg.get('web_browser_channel')
    profile_names = _collect_profile_dirs(root, cfg)
    profiles_root = root / 'data' / 'web_profiles'

    if max_parallel is None:
        mem_mb = _detect_host_memory_mb()
        eff_parallel = 1 if (isinstance(mem_mb, int) and 0 < mem_mb <= 2600) else 3
    else:
        eff_parallel = max(1, min(6, int(max_parallel or 3)))
    sem = asyncio.Semaphore(eff_parallel)
    extracted_list = await asyncio.gather(
        *(_export_single_account_session(sname, profiles_root, root, channel, sem) for sname in profile_names)
    )
    sessions = [item for item in extracted_list if item is not None]
    accounts_with_auth = sum(1 for item in sessions if item.get('has_user_auth'))

    manifest_files = {}
    has_messager = bool(include_messager) and (root / 'data' / 'messager.json').is_file()
    has_secrets = (root / 'data' / 'secrets.json').is_file()
    missing_images = []
    export_cfg, referenced_images = _prepare_export_config_and_images(root, cfg, missing_out=missing_images)
    history_entries = _collect_dir_files(root, 'history') if include_history else []
    history_csvs = [(arc, fp) for arc, fp in history_entries if fp.suffix.lower() == '.csv']
    has_history = bool(history_csvs)
    corpus_txt_entries = []
    if include_messager:
        for arc, fp in _collect_dir_files(root, 'data/corpus_txt'):
            if Path(arc).parent.as_posix() != 'data/corpus_txt':
                continue
            if fp.name == '_index.json' or re.fullmatch(r'[a-z0-9][a-z0-9_-]{2,40}\.txt', fp.name):
                corpus_txt_entries.append((arc, fp))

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
            for arcname, fpath in corpus_txt_entries:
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
                'missing_images': missing_images,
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
        'missing_images': missing_images,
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


def _read_zip_member_capped(archive, info, limit_bytes, label):
    """流式读取 zip 条目并施加硬字节上限，避免伪造 file_size 头引发 Zip Bomb OOM。"""
    total = 0
    chunks = []
    with archive.open(info, 'r') as fp:
        while True:
            chunk = fp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > limit_bytes:
                raise ValueError(f'迁移包内容超过安全上限：{label}')
            chunks.append(chunk)
    return b''.join(chunks)


def _verify_bundle_entries(bundle_path):
    src = Path(bundle_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f'找不到迁移数据包：{src}')
    with ZipFile(src, 'r') as archive:
        manifest_infos = [i for i in archive.infolist() if not i.is_dir() and _validate_arcname(i.filename) == 'BUNDLE-MANIFEST.json']
        if not manifest_infos:
            raise ValueError('迁移包缺少 BUNDLE-MANIFEST.json 清单')
        if len(manifest_infos) > 1:
            raise ValueError('迁移包包含重复的 BUNDLE-MANIFEST.json 清单')
        manifest_bytes = _read_zip_member_capped(archive, manifest_infos[0], 4 * 1024 * 1024, 'BUNDLE-MANIFEST.json')
        manifest = json.loads(manifest_bytes.decode('utf-8'))
        if not isinstance(manifest, dict) or manifest.get('format') != BUNDLE_FORMAT:
            raise ValueError('不支持的迁移包格式')
        files_sha = manifest.get('files')
        if not isinstance(files_sha, dict):
            raise ValueError('迁移包清单损坏')

        verified_entries = {}
        total_uncompressed = 0
        for info in archive.infolist():
            if info.is_dir():
                continue
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                raise ValueError(f'迁移包不允许包含符号链接：{info.filename}')
            clean_name = _validate_arcname(info.filename)
            if clean_name == 'BUNDLE-MANIFEST.json':
                continue
            if clean_name in verified_entries:
                raise ValueError(f'迁移包包含重复条目：{clean_name}')
            if clean_name not in files_sha:
                raise ValueError(f'迁移包包含未登记文件：{clean_name}')
            remaining_budget = _MAX_BUNDLE_UNCOMPRESSED_BYTES - total_uncompressed
            if remaining_budget <= 0:
                raise ValueError('迁移包解压体积超过安全上限（128 MB）')
            data = _read_zip_member_capped(archive, info, remaining_budget, clean_name)
            total_uncompressed += len(data)
            if hashlib.sha256(data).hexdigest() != files_sha[clean_name]:
                raise ValueError(f'迁移包文件校验失败（SHA-256 不匹配）：{clean_name}')
            verified_entries[clean_name] = data

        if set(verified_entries) != set(files_sha):
            missing = sorted(set(files_sha) - set(verified_entries))
            raise ValueError(f'迁移包缺少清单登记的文件：{", ".join(missing)}')
    return src, manifest, verified_entries


def _find_missing_bundle_images(cfg_obj, entry_keys, *, base_dir=None):
    if not isinstance(cfg_obj, dict):
        return []
    missing = []
    seen = set()
    key_set = set(entry_keys)
    for acc in (cfg_obj.get('accounts') or []):
        if not isinstance(acc, dict):
            continue
        for grp in (acc.get('groups') or []):
            if not isinstance(grp, dict):
                continue
            targets = grp.get('actions') if isinstance(grp.get('actions'), list) and grp.get('actions') else [grp]
            for act in targets:
                if not isinstance(act, dict) or act.get('image') is None:
                    continue
                imgs = act['image'] if isinstance(act['image'], list) else [act['image']]
                for item in imgs:
                    txt = str(item or '').strip()
                    if not txt:
                        continue
                    norm = _normalize_rel_image_str(txt)
                    found = norm in key_set
                    if not found and base_dir is not None:
                        try:
                            found = resolve_image_path(norm, base_dir=base_dir).is_file()
                        except OSError:
                            found = False
                    if not found and norm not in seen:
                        seen.add(norm)
                        missing.append(norm)
    return missing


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
                if sess.get('has_user_auth') or has_telegram_auth_storage(sess.get('local_storage')):
                    auth_names.append(sname)
            except ValueError:
                pass
    cfg_valid = True
    cfg_error = ''
    missing_images = list(manifest.get('missing_images') or []) if isinstance(manifest.get('missing_images'), list) else []
    if 'config.yaml' in verified_entries:
        try:
            parsed_cfg = yaml.safe_load(verified_entries['config.yaml'].decode('utf-8')) or {}
            err = validate_config(parsed_cfg)
            if err:
                cfg_valid = False
                cfg_error = err
            elif not missing_images:
                missing_images = _find_missing_bundle_images(parsed_cfg, verified_entries.keys())
        except (UnicodeDecodeError, yaml.YAMLError, ValueError) as err:
            cfg_valid = False
            cfg_error = str(err)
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
        'missing_images': missing_images,
        'config_valid': cfg_valid,
        'config_error': cfg_error,
    }


def _is_loopback_proxy(proxy_url):
    raw = str(proxy_url or '').strip()
    if not raw or raw.lower() in ('direct', 'none'):
        return False, None, None
    norm = 'http:' + raw if raw.startswith('//') else (raw if '://' in raw else 'http://' + raw)
    try:
        parsed = urllib.parse.urlsplit(norm)
        host = (parsed.hostname or '').strip().lower()
        port = parsed.port
    except ValueError:
        return False, None, None
    if host not in _LOOPBACK_HOSTS:
        return False, host, port
    if port is None:
        port = 1080 if parsed.scheme.startswith('socks') else 8080
    return True, host, port


def _port_listening(host, port):
    candidates = ('127.0.0.1', '::1') if host == 'localhost' else (
        ('127.0.0.1',) if host == '0.0.0.0' else (
            ('::1',) if host in ('::1', '[::1]') else (host,)
        )
    )
    for probe_host in candidates:
        try:
            with socket.create_connection((probe_host, int(port)), timeout=0.3):
                return True
        except OSError:
            continue
    return False


def _detect_host_memory_mb():
    total_mb, _ = _memory_snapshot_mb()
    return total_mb


def resolve_max_concurrency(cfg=None, *, memory_total_mb=None):
    """Respect explicit messager_max_concurrency or auto-scale default (1/2/3) by host RAM."""
    if isinstance(cfg, dict):
        raw = cfg.get('messager_max_concurrency')
        if isinstance(raw, int) and not isinstance(raw, bool):
            return max(1, min(10, raw))
        if isinstance(raw, str) and raw.strip().isdigit():
            return max(1, min(10, int(raw.strip())))
    mem_mb = _detect_host_memory_mb() if memory_total_mb is None else memory_total_mb
    if isinstance(mem_mb, int) and mem_mb > 0:
        if mem_mb <= 2600:
            return 1
        if mem_mb <= 4096:
            return 2
    return 3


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
        raw.pop('web_proxy', None)
        changed = True
        adaptations.append(f'检测到旧本地回环代理端口 {port} 在当前主机未监听，已清除固定配置并恢复自动代理探测')

    au_cfg = raw.get('auto_update')
    if isinstance(au_cfg, dict):
        au_proxy = str(au_cfg.get('proxy') or '').strip()
        au_loop, au_host, au_port = _is_loopback_proxy(au_proxy)
        if au_loop and not _port_listening(au_host, au_port):
            au_cfg.pop('proxy', None)
            changed = True
            adaptations.append(f'检测到自动更新配置的本地回环代理端口 {au_port} 在当前主机未监听，已清除固定代理恢复自动探测')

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
        safe_cap = 1 if mem_mb <= 2600 else (2 if mem_mb <= 4096 else None)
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
    acc_proxy_fixed = 0
    for acc in (raw.get('accounts') or []):
        if not isinstance(acc, dict):
            continue
        acc_proxy = str(acc.get('web_proxy') or '').strip()
        acc_loopback, acc_host, acc_port = _is_loopback_proxy(acc_proxy)
        if acc_loopback and not _port_listening(acc_host, acc_port):
            acc.pop('web_proxy', None)
            acc_proxy_fixed += 1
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
    if acc_proxy_fixed:
        changed = True
        adaptations.append(f'已清除 {acc_proxy_fixed} 个账号下未监听的旧本地回环代理配置，恢复自动代理探测')
    if img_fixed:
        changed = True
        adaptations.append(f'已将 {img_fixed} 处签到图片相对路径中的反斜杠统一转换为跨平台兼容格式')
    if changed:
        normalize_config(raw)
        atomic_write(cfg_file, yaml.safe_dump(raw, allow_unicode=True, sort_keys=False))
    return adaptations


def import_cloud_bundle(bundle_path, *, base_dir=None, cloud_adapt=True, force_headless=False):
    """Verify and atomically import a cloud migration bundle into base_dir without leaving half-written state."""
    root = Path(base_dir or BASE_DIR).resolve()
    _, _, verified_entries = _verify_bundle_entries(bundle_path)

    # Phase 1: Validate every entry and configuration before mutating target files or profiles.
    profiles_root = root / 'data' / 'web_profiles'
    parsed_sessions = []
    parsed_cfg = None
    for arcname, data in verified_entries.items():
        if arcname.startswith('sessions/') and arcname.endswith('.session.json'):
            sname = arcname[len('sessions/'):-len('.session.json')]
            if '/' in sname or '\\' in sname or not sname:
                raise ValueError(f'无效会话名：{arcname}')
            try:
                if safe_name(sname) != sname:
                    raise ValueError(f'无效会话名：{arcname}')
            except ValueError as err:
                raise ValueError(f'无效会话名：{arcname}') from err
            sess = json.loads(data.decode('utf-8'))
            if not isinstance(sess, dict):
                raise ValueError(f'会话文件格式无效：{arcname}')
            pdir = (profiles_root / sname).resolve()
            if pdir.parent != profiles_root.resolve():
                raise ValueError(f'非法会话路径：{sname}')
            parsed_sessions.append((sname, pdir, sess))
            continue
        is_corpus_txt_file = (
            arcname.startswith('data/corpus_txt/')
            and Path(arcname).parent.as_posix() == 'data/corpus_txt'
            and (
                Path(arcname).name == '_index.json'
                or bool(re.fullmatch(r'[a-z0-9][a-z0-9_-]{2,40}\.txt', Path(arcname).name))
            )
        )
        is_allowed_image = (
            arcname.startswith('images/')
            and Path(arcname).suffix.lower() in _ALLOWED_IMAGE_EXTS
        )
        is_allowed_history = (
            arcname.startswith('history/')
            and Path(arcname).suffix.lower() in ('.csv', '.json', '.jsonl')
        )
        allowed_prefix = (
            arcname in _ROOT_IMPORT_ALLOWED_FILES
            or arcname in _DATA_JSON_FILES
            or is_allowed_history
            or is_allowed_image
            or is_corpus_txt_file
        )
        if not allowed_prefix:
            raise ValueError(f'不允许写入路径或不支持的文件类型：{arcname}')
        dst = (root / arcname).resolve()
        if not dst.is_relative_to(root):
            raise ValueError(f'目标路径越界：{arcname}')
        if arcname == 'config.yaml':
            loaded_cfg = yaml.safe_load(data.decode('utf-8')) or {}
            if not isinstance(loaded_cfg, dict):
                raise ValueError('迁移包中的 config.yaml 必须是对象')
            cfg_err = validate_config(loaded_cfg)
            if cfg_err:
                raise ValueError(f'迁移包配置校验失败：{cfg_err}')
            parsed_cfg = loaded_cfg
        elif arcname in (*_DATA_JSON_FILES, 'state.json', 'state.json.bak') or arcname == 'data/corpus_txt/_index.json':
            loaded_json = json.loads(data.decode('utf-8'))
            if not isinstance(loaded_json, dict):
                raise ValueError(f'迁移包 JSON 数据格式无效：{arcname}')

    root.mkdir(parents=True, exist_ok=True)
    host_adapt_notes = []

    # Preserve existing target host bindings/tokens and non-empty SendKey against empty placeholders.
    existing_cfg_path = root / 'config.yaml'
    existing_cfg = {}
    if existing_cfg_path.is_file():
        try:
            loaded_old = yaml.safe_load(existing_cfg_path.read_text(encoding='utf-8')) or {}
            if isinstance(loaded_old, dict):
                existing_cfg = loaded_old
        except (OSError, yaml.YAMLError):
            existing_cfg = {}
    if parsed_cfg is not None and existing_cfg:
        env_tok_now = os.environ.get('CHECKIN_GUI_TOKEN', '').strip()
        merged_tok = str(existing_cfg.get('gui_token') or parsed_cfg.get('gui_token') or env_tok_now).strip()
        for host_key in ('gui_token', 'gui_host', 'gui_port', 'gui_public_url'):
            old_val = existing_cfg.get(host_key)
            has_old = (
                (isinstance(old_val, str) and bool(old_val.strip()))
                or (host_key == 'gui_port' and isinstance(old_val, int) and not isinstance(old_val, bool) and 1 <= old_val <= 65535)
            )
            if has_old and parsed_cfg.get(host_key) != old_val:
                if host_key == 'gui_host':
                    old_host_norm = str(old_val).strip().lower().strip('[]')
                    if old_host_norm not in ('127.0.0.1', 'localhost', '::1', '') and not merged_tok:
                        host_adapt_notes.append('当前主机监听非回环地址但未在配置文件或环境变量检测到 gui_token，已跳过合并 gui_host 以防导入后无法启动')
                        continue
                trial_cfg = copy.deepcopy(parsed_cfg)
                trial_cfg[host_key] = old_val
                trial_err = validate_config(trial_cfg)
                if trial_err:
                    host_adapt_notes.append(f'目标主机原有控制台配置 {host_key} 格式无效（{trial_err}），已跳过合并并采用迁移包配置')
                    continue
                parsed_cfg[host_key] = old_val
                if host_key == 'gui_token':
                    host_adapt_notes.append('已保留当前主机的控制台访问令牌以确保远程连接不中断')
                elif host_key in ('gui_host', 'gui_port', 'gui_public_url'):
                    host_adapt_notes.append(f'已保留当前主机的控制台监听配置 ({host_key})')
        recheck_err = validate_config(parsed_cfg)
        if recheck_err:
            raise ValueError(f'合并当前主机控制台配置后校验失败：{recheck_err}')

    skip_empty_secrets = False
    if 'data/secrets.json' in verified_entries and (root / 'data' / 'secrets.json').is_file():
        try:
            new_sec = json.loads(verified_entries['data/secrets.json'].decode('utf-8'))
            old_sec = json.loads((root / 'data' / 'secrets.json').read_text(encoding='utf-8'))
            if isinstance(old_sec, dict) and str(old_sec.get('serverchan_sendkey') or '').strip():
                if not (isinstance(new_sec, dict) and str(new_sec.get('serverchan_sendkey') or '').strip()):
                    skip_empty_secrets = True
                    host_adapt_notes.append('迁移包未携带有效 SendKey，已保留目标主机原有通知密钥')
        except (OSError, ValueError):
            pass

    backup_rels = list(dict.fromkeys([
        *_ROOT_IMPORT_ALLOWED_FILES,
        *_DATA_JSON_FILES,
        'data/messager-license.json.bak',
        'data/schedule-state.json.bak',
        *(
            arc for arc in verified_entries
            if not (arc.startswith('sessions/') and arc.endswith('.session.json'))
        ),
    ]))
    backed_files = []
    created_files = []
    restored_files = 0
    sessions_staged = 0
    sessions_with_auth = 0
    account_names = []
    staged_profile_backups = []
    backed_profile_files = []
    created_profile_artifacts = []
    held_account_locks = []
    try:
        dedup_locks = {}
        for sname, _pdir, _sess in parsed_sessions:
            dedup_locks.setdefault(sname.casefold(), sname)
        lock_names = [dedup_locks[k] for k in sorted(dedup_locks)]
        for sname in lock_names:
            held_account_locks.append(FileLock(account_lock_path(root, sname)).acquire())
        for rel in backup_rels:
            raw_existing = root / rel
            if raw_existing.is_symlink():
                raise ValueError(f'不允许覆盖符号链接目标：{rel}')
            existing = raw_existing.resolve()
            if existing.is_relative_to(root) and existing.is_file():
                backup = existing.with_name('.' + existing.name + '.pre-import.bak')
                shutil.copy2(existing, backup)
                backed_files.append((existing, backup))
        for sname, pdir, sess in parsed_sessions:
            profiles_root.mkdir(parents=True, exist_ok=True)
            account_names.append(sname)
            for comp in (
                profiles_root / f'{sname}.session.json',
                profiles_root / f'{sname}.session.applied.bak',
                profiles_root / f'{sname}.loggedin',
                profiles_root / f'{sname}.uid.json',
            ):
                if comp.is_file() and not comp.is_symlink():
                    comp_bak = profiles_root / f'.{comp.name}.pre-import.bak'
                    shutil.copy2(comp, comp_bak)
                    backed_profile_files.append((comp, comp_bak))
            storage = sess.get('local_storage') or {}
            has_fresh_auth = bool(isinstance(storage, dict) and has_telegram_auth_storage(storage))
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
                bak_dir = profiles_root / f'.{sname}.pre-import.dirbak'
                if bak_dir.exists():
                    shutil.rmtree(bak_dir, ignore_errors=True)
                pdir.rename(bak_dir)
                staged_profile_backups.append((pdir, bak_dir))
            if not pdir.exists():
                created_profile_artifacts.append(pdir)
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
                if not staged_file.exists():
                    created_profile_artifacts.append(staged_file)
                atomic_write(staged_file, json.dumps({'local_storage': storage}, ensure_ascii=False))
                (profiles_root / f'{sname}.session.applied.bak').unlink(missing_ok=True)
                if os.name != 'nt':
                    staged_file.chmod(0o600)
                sessions_staged += 1
            elif has_fresh_auth:
                (profiles_root / f'{sname}.session.applied.bak').unlink(missing_ok=True)
            if has_fresh_auth:
                sessions_with_auth += 1
            if has_fresh_auth or sess.get('loggedin_marker'):
                marker = profiles_root / f'{sname}.loggedin'
                if not marker.exists():
                    created_profile_artifacts.append(marker)
                atomic_write(marker, 'ok')
            uid_val = try_normalize_uid(sess.get('uid')) or extract_uid_from_local_storage(storage)[0]
            uid_cache_file = profiles_root / f'{sname}.uid.json'
            if uid_val:
                if not uid_cache_file.exists():
                    created_profile_artifacts.append(uid_cache_file)
                atomic_write(
                    uid_cache_file,
                    json.dumps({'uid': uid_val, 'source': 'migration_bundle', 'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}, ensure_ascii=False, indent=2),
                )
            elif has_fresh_auth and uid_cache_file.is_file():
                uid_cache_file.unlink(missing_ok=True)
            if sess.get('topics') is not None:
                t_dst = pdir / 'checkin-topics.json'
                if not has_fresh_auth and t_dst.is_file() and not t_dst.is_symlink():
                    t_bak = pdir / '.checkin-topics.json.pre-import.bak'
                    shutil.copy2(t_dst, t_bak)
                    backed_profile_files.append((t_dst, t_bak))
                elif not t_dst.exists():
                    created_profile_artifacts.append(t_dst)
                atomic_write(t_dst, json.dumps(sess['topics'], ensure_ascii=False, indent=2))
            drafts = sess.get('drafts')
            if isinstance(drafts, dict) and drafts:
                ddir = pdir / 'checkin-drafts'
                ddir.mkdir(parents=True, exist_ok=True)
                ddir_res = ddir.resolve()
                for dname, dval in drafts.items():
                    raw_dn = str(dname or '').strip()
                    clean_dname = Path(raw_dn).name
                    if (
                        not clean_dname
                        or clean_dname in ('.', '..')
                        or '/' in clean_dname
                        or '\\' in clean_dname
                        or not isinstance(dval, str)
                    ):
                        continue
                    d_dst = (ddir / clean_dname).resolve()
                    if d_dst.parent != ddir_res:
                        continue
                    if not has_fresh_auth and d_dst.is_file() and not d_dst.is_symlink():
                        d_bak = ddir / f'.{clean_dname}.pre-import.bak'
                        shutil.copy2(d_dst, d_bak)
                        backed_profile_files.append((d_dst, d_bak))
                    elif not d_dst.exists():
                        created_profile_artifacts.append(d_dst)
                    atomic_write(d_dst, dval)

        for arcname, data in verified_entries.items():
            if arcname.startswith('sessions/') and arcname.endswith('.session.json'):
                continue
            if arcname == 'data/secrets.json' and skip_empty_secrets:
                continue
            dst = (root / arcname).resolve()
            existed = dst.exists()
            dst.parent.mkdir(parents=True, exist_ok=True)
            if arcname == 'config.yaml' and parsed_cfg is not None:
                atomic_write(dst, yaml.safe_dump(parsed_cfg, allow_unicode=True, sort_keys=False))
            else:
                atomic_write(dst, data)
            if not existed:
                created_files.append(dst)
            if os.name != 'nt' and arcname in ('data/secrets.json', 'config.yaml'):
                dst.chmod(0o600)
            if arcname in ('state.json', 'data/messager-license.json', 'data/schedule-state.json'):
                stale_bak = dst.with_suffix(dst.suffix + '.bak')
                if stale_bak.is_file() and not stale_bak.is_symlink():
                    try:
                        atomic_write(stale_bak, data)
                    except OSError:
                        pass
            restored_files += 1
    except BaseException:
        for new_p in reversed(created_files):
            try:
                if new_p.is_file():
                    new_p.unlink()
            except OSError:
                pass
        for orig_p, bak_p in reversed(backed_files):
            try:
                if bak_p.is_file():
                    shutil.copy2(bak_p, orig_p)
            except OSError:
                pass
        for art in reversed(created_profile_artifacts):
            try:
                if art.is_dir():
                    shutil.rmtree(art, ignore_errors=True)
                elif art.is_file():
                    art.unlink()
            except OSError:
                pass
        for orig_p, bak_p in reversed(backed_profile_files):
            try:
                if bak_p.is_file():
                    shutil.copy2(bak_p, orig_p)
            except OSError:
                pass
        for pdir, bak_dir in reversed(staged_profile_backups):
            try:
                if pdir.is_dir():
                    shutil.rmtree(pdir, ignore_errors=True)
                if bak_dir.is_dir():
                    bak_dir.rename(pdir)
            except OSError:
                pass
        raise
    else:
        for _pdir, bak_dir in staged_profile_backups:
            if bak_dir.is_dir():
                shutil.rmtree(bak_dir, ignore_errors=True)
    finally:
        for _orig_p, bak_p in backed_files:
            try:
                bak_p.unlink(missing_ok=True)
            except OSError:
                pass
        for _orig_p, bak_p in backed_profile_files:
            try:
                bak_p.unlink(missing_ok=True)
            except OSError:
                pass
        for lk in reversed(held_account_locks):
            try:
                lk.release()
            except Exception:
                pass

    adaptations = list(host_adapt_notes)
    if cloud_adapt:
        adaptations.extend(adapt_config_for_host(root / 'config.yaml', force_headless=force_headless))

    final_cfg = parsed_cfg
    if (root / 'config.yaml').is_file():
        try:
            loaded_final = yaml.safe_load((root / 'config.yaml').read_text(encoding='utf-8')) or {}
            if isinstance(loaded_final, dict):
                final_cfg = loaded_final
        except (OSError, yaml.YAMLError):
            pass

    # 导入包包含 config.yaml 但未包含 data/messager.json 时，按新账号集清理指向已失效账号的旧发言方案
    if parsed_cfg is not None and 'data/messager.json' not in verified_entries:
        msg_path = root / 'data' / 'messager.json'
        if msg_path.is_file() and not msg_path.is_symlink():
            try:
                valid_accs = {
                    str(a.get('name') or '').strip()
                    for a in (final_cfg or {}).get('accounts', [])
                    if isinstance(a, dict) and str(a.get('name') or '').strip()
                }
                msg_doc = json.loads(msg_path.read_text(encoding='utf-8'))
                if isinstance(msg_doc, dict) and isinstance(msg_doc.get('tasks'), list):
                    old_tasks = msg_doc['tasks']
                    kept_tasks = [t for t in old_tasks if isinstance(t, dict) and str(t.get('account') or '').strip() in valid_accs]
                    removed_cnt = len(old_tasks) - len(kept_tasks)
                    if removed_cnt > 0:
                        msg_doc['tasks'] = kept_tasks
                        atomic_write(msg_path, json.dumps(msg_doc, ensure_ascii=False, indent=2))
                        adaptations.append(f'导入包未含发言数据，已清理目标机上 {removed_cnt} 条指向已移除账号的旧发言方案')
            except (OSError, ValueError):
                pass

    missing_images = _find_missing_bundle_images(final_cfg, verified_entries.keys(), base_dir=root)

    return {
        'ok': True,
        'base_dir': str(root),
        'restored_files': restored_files,
        'sessions_staged': sessions_staged,
        'sessions_with_auth': sessions_with_auth,
        'account_names': sorted(account_names),
        'adaptations': adaptations,
        'missing_images': missing_images,
    }


def _windows_cloud_scripts(version, *, browser_install_flag='--no-shell'):
    b_flag = f' {browser_install_flag}' if browser_install_flag else ''
    start_bat = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'set "CHECKIN_HOME=%~dp0user_data"\r\n'
        'set "PLAYWRIGHT_BROWSERS_PATH=%~dp0user_data\\data\\browsers"\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --adapt-cloud >nul 2>nul\r\n'
        f'"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --install-browser{b_flag} --if-missing\r\n'
        'if errorlevel 1 (\r\n'
        '  echo Chromium 浏览器内核安装或校验失败，请检查网络或代理设置。\r\n'
        '  if not "%CHECKIN_NO_BROWSER%"=="1" pause\r\n'
        '  exit /b 1\r\n'
        ')\r\n'
        'echo 正在启动 Telegram Checkin 控制台 (默认 http://127.0.0.1:8577，可在 config.yaml 自定义 gui_host/gui_port) ...\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --gui\r\n'
        'set "EXIT_CODE=%ERRORLEVEL%"\r\n'
        'if not "%EXIT_CODE%"=="0" if not "%EXIT_CODE%"=="75" if not "%CHECKIN_NO_BROWSER%"=="1" pause\r\n'
        'exit /b %EXIT_CODE%\r\n'
    )
    headless_svc_bat = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'set "CHECKIN_HOME=%~dp0user_data"\r\n'
        'set "PLAYWRIGHT_BROWSERS_PATH=%~dp0user_data\\data\\browsers"\r\n'
        'set "CHECKIN_NO_BROWSER=1"\r\n'
        'set "CHECKIN_BACKGROUND_DAEMON=1"\r\n'
        'if not exist "%~dp0user_data\\logs" mkdir "%~dp0user_data\\logs" 2>nul\r\n'
        'set "BOOT_LOG=%~dp0user_data\\logs\\bootstrap.log"\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --adapt-cloud --headless >>"%BOOT_LOG%" 2>&1\r\n'
        f'"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --install-browser{b_flag} --if-missing >>"%BOOT_LOG%" 2>&1\r\n'
        'if errorlevel 1 (\r\n'
        '  echo [%DATE% %TIME%] Chromium 内核安装或校验失败，等待自启服务重试 >>"%BOOT_LOG%"\r\n'
        '  exit /b 1\r\n'
        ')\r\n'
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
    status_bat = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'set "CHECKIN_HOME=%~dp0user_data"\r\n'
        'set "PLAYWRIGHT_BROWSERS_PATH=%~dp0user_data\\data\\browsers"\r\n'
        '"%~dp0app\\telegram-checkin.exe" --home "%~dp0user_data" --status\r\n'
        'echo.\r\n'
        'echo [Windows 计划任务状态]\r\n'
        'schtasks /Query /TN "TelegramCheckinWorkbench" /V /FO LIST 2>nul\r\n'
        'if errorlevel 1 echo 尚未注册开机自启计划任务 TelegramCheckinWorkbench\r\n'
        'echo.\r\n'
        'if not "%CHECKIN_NO_BROWSER%"=="1" pause\r\n'
    )
    logs_bat = (
        '@echo off\r\n'
        'chcp 65001 >nul\r\n'
        'set "LOG_FILE=%~dp0user_data\\logs\\checkin.log"\r\n'
        'set "BOOT_LOG=%~dp0user_data\\logs\\bootstrap.log"\r\n'
        'if exist "%LOG_FILE%" (\r\n'
        '  echo === 最近运行日志：%LOG_FILE% ===\r\n'
        '  powershell -NoProfile -Command "Get-Content -LiteralPath $env:LOG_FILE -Encoding UTF8 -Tail 80"\r\n'
        ') else (\r\n'
        '  echo 尚未生成运行日志：%LOG_FILE%\r\n'
        ')\r\n'
        'if exist "%BOOT_LOG%" (\r\n'
        '  echo.\r\n'
        '  echo === 后台引导日志：%BOOT_LOG% ===\r\n'
        '  powershell -NoProfile -Command "Get-Content -LiteralPath $env:BOOT_LOG -Encoding UTF8 -Tail 30"\r\n'
        ')\r\n'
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
        '$cleanWd = $WorkDir.Trim().Trim([char]34)\r\n'
        '$wd = [System.IO.Path]::GetFullPath($cleanWd).TrimEnd([char]92)\r\n'
        'if ($wd.Length -eq 2 -and $wd[1] -eq [char]58) { $wd += [char]92 }\r\n'
        '$cleanBat = [System.IO.Path]::GetFullPath($ServiceBat.Trim().Trim([char]34))\r\n'
        '$escArgs = [System.Security.SecurityElement]::Escape("/d /c `"`"$cleanBat`"`"")\r\n'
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
        'powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0Install-AutoStart-Task.ps1" -Mode "%TASK_MODE%" -ServiceBat "%~dp0Run-Headless-Service.bat" -WorkDir "%~dp0."\r\n'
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
        '   - 自动清除云端未监听的旧本机回环代理并恢复自动代理探测（兼容系统代理、PAC、TUN 模式及常见本地端口），按云服务器内存自动收敛安全并发数；\r\n'
        '   - 若包内未内置浏览器内核，仅在缺失时按需下载精简版单内核 Chromium（省去约 120 MB 冗余 headless_shell）；\r\n'
        '   - 自动在 http://127.0.0.1:8577 打开控制台并托管每日定时计划。\r\n'
        '3. 后台常驻运行：可运行 Run-Headless-Service.bat 纯无头常驻（自动强制开启无头模式、禁弹窗，引导日志写入 user_data\\logs\\bootstrap.log）。\r\n'
        '4. 可选核验：双击 Check-Doctor.bat 自检环境；Probe-Accounts-ReadOnly.bat 只读核验免扫码登录；Check-Status.bat 查看运行态与计划任务；View-Logs.bat 查看最近日志。\r\n'
        '5. 7x24 无人值守自启：右键以管理员身份运行 Install-AutoStart-Task.bat（搭配 Install-AutoStart-Task.ps1），默认注册系统开机 30 秒后后台无头自启（无需人工 RDP 登录），已解除 Windows 计划任务默认 72 小时强杀限制并开启失败自动重启（如需仅在登录桌面后触发可加参数 /logon）。\r\n'
    )
    return {
        'Start-GUI.bat': start_bat.encode('utf-8'),
        'Run-Headless-Service.bat': headless_svc_bat.encode('utf-8'),
        'Check-Doctor.bat': doctor_bat.encode('utf-8'),
        'Probe-Accounts-ReadOnly.bat': probe_bat.encode('utf-8'),
        'Check-Status.bat': status_bat.encode('utf-8'),
        'View-Logs.bat': logs_bat.encode('utf-8'),
        'Install-AutoStart-Task.ps1': autostart_ps1.encode('utf-8-sig'),
        'Install-AutoStart-Task.bat': autostart_on.encode('utf-8'),
        'Uninstall-AutoStart-Task.bat': autostart_off.encode('utf-8'),
        'README-Windows-Cloud.txt': readme_txt.encode('utf-8-sig'),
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
    if not (portable_dir / 'telegram-checkin.exe').is_file():
        raise ValueError(f'--pack-cloud-ready 需要 Windows 独立程序目录（缺少 telegram-checkin.exe）：{portable_dir}')
    out_path = Path(output_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = out_path.with_name(f'.{out_path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}')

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
        chosen_kernel_dir = None
        browser_install_flag = '--no-shell'
        if include_browser:
            b_info = detect_installed_browsers(base_dir=root)
            win_candidates = [p for p in (b_info['full_chromium'], b_info['headless_shell']) if p and Path(p).name.lower().endswith('.exe')]
            chosen_exe = win_candidates[0] if win_candidates else None
            if (b_info['full_chromium'] or b_info['headless_shell']) and not chosen_exe:
                raise ValueError('--with-browser 内嵌浏览器内核与 Windows 开箱包平台不匹配（需要 Windows .exe 浏览器内核）')
            if not chosen_exe:
                raise FileNotFoundError('当前环境未检测到可内嵌的 Windows Chromium 浏览器内核，请先运行 --install-browser 后再使用 --with-browser')
            exe_path = Path(chosen_exe).resolve()
            # Locate the top chromium-<rev> directory (parent of chrome-win64 / chrome-linux64)
            chosen_kernel_dir = next(
                (anc for anc in exe_path.parents if anc.name.startswith(('chromium-', 'chromium_headless_shell-'))),
                None,
            )
            if not chosen_kernel_dir or not chosen_kernel_dir.is_dir():
                raise FileNotFoundError(f'未能定位浏览器内核目录：{exe_path}')
            browser_included = chosen_kernel_dir.name
            if chosen_kernel_dir.name.startswith('chromium_headless_shell-'):
                browser_install_flag = '--only-shell'

        with ZipFile(tmp_zip, 'w', compression=ZIP_DEFLATED, compresslevel=9) as zf:
            prefix = 'TelegramCheckin'
            for name, content in _windows_cloud_scripts(version, browser_install_flag=browser_install_flag).items():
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

            if chosen_kernel_dir is not None:
                for p in sorted(chosen_kernel_dir.rglob('*')):
                    if p.is_file() and not p.is_symlink():
                        rel = p.relative_to(chosen_kernel_dir.parent).as_posix()
                        zf.write(p, f'{prefix}/user_data/data/browsers/{rel}')

        os.replace(tmp_zip, out_path)
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)
        shutil.rmtree(tmp_stage, ignore_errors=True)

    sha_h = hashlib.sha256()
    with open(out_path, 'rb') as fh:
        while chunk := fh.read(128 * 1024):
            sha_h.update(chunk)
    sha_hex = sha_h.hexdigest()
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
