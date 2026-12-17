"""Read-only application resources and persistent user data have separate roots."""
import os
import sys
from pathlib import Path


RESOURCE_DIR = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1])).resolve()


def data_home():
    configured = os.environ.get('CHECKIN_HOME', '').strip()
    if configured:
        return Path(configured).expanduser().resolve()
    if not getattr(sys, 'frozen', False):
        return Path(__file__).resolve().parents[1]
    if sys.platform == 'win32':
        return Path(os.environ.get('LOCALAPPDATA') or Path.home()/'AppData'/'Local')/'TelegramCheckin'
    if sys.platform == 'darwin':
        return Path.home()/'Library'/'Application Support'/'TelegramCheckin'
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local'/'share')/'telegram-checkin'


BASE_DIR = data_home().resolve()


def visible_browser_available():
    if os.environ.get('CHECKIN_BACKGROUND_DAEMON', '').strip() == '1' or os.environ.get('CHECKIN_CLOUD_HEADLESS', '').strip() == '1':
        return False
    if sys.platform == 'linux':
        return bool(os.environ.get('DISPLAY', '').strip() or os.environ.get('WAYLAND_DISPLAY', '').strip())
    if sys.platform == 'win32':
        try:
            import ctypes
            pid = ctypes.windll.kernel32.GetCurrentProcessId()
            session_id = ctypes.c_ulong()
            if ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(session_id)):
                if session_id.value == 0:
                    return False
        except Exception:
            pass
    return True


def account_lock_path(base_dir, safe_account_name):
    return Path(base_dir) / 'data' / 'locks' / (str(safe_account_name).casefold() + '.lock')


def login_command(account):
    if getattr(sys, 'frozen', False):
        return [sys.executable, f'--login={account}']
    return [sys.executable, str(RESOURCE_DIR/'web_engine.py'), 'login', account]


def _has_chromium(directory):
    try:
        path = Path(directory)
        return path.is_dir() and (any(path.glob('chromium-*')) or any(path.glob('chromium_headless_shell-*')))
    except OSError:
        return False


def _default_playwright_cache():
    if sys.platform == 'win32':
        return Path(os.environ.get('LOCALAPPDATA') or Path.home()/'AppData'/'Local')/'ms-playwright'
    if sys.platform == 'darwin':
        return Path.home()/'Library'/'Caches'/'ms-playwright'
    return Path(os.environ.get('XDG_CACHE_HOME') or Path.home()/'.cache')/'ms-playwright'


def configure_browser_path():
    # Source installations keep the existing Playwright cache unless only a local
    # repository bundle is present. Frozen apps use persistent data storage.
    if os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '').strip():
        return
    if getattr(sys, 'frozen', False):
        os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH', str(BASE_DIR/'data'/'browsers'))
        return
    if _has_chromium(_default_playwright_cache()):
        return
    for candidate in (BASE_DIR / 'data' / 'browsers', BASE_DIR / '.audit-browsers'):
        if _has_chromium(candidate):
            os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(candidate)
            return


def resolve_image_path(raw_path, base_dir=None):
    """Resolve image path across platforms; normalize Windows backslashes in relative paths."""
    raw = str(raw_path or '').strip()
    if not raw:
        return Path(base_dir or BASE_DIR)
    is_win_abs = bool(len(raw) >= 3 and raw[0].isalpha() and raw[1] == ':' and raw[2] in ('\\', '/'))
    is_unc = raw.startswith('\\\\')
    if not is_win_abs and not is_unc and not raw.startswith('/'):
        raw = raw.replace('\\', '/')
    p = Path(raw)
    return p if p.is_absolute() else (Path(base_dir or BASE_DIR) / p)
