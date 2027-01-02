"""Safe update checker, proxy-aware downloader, and atomic/deferred updater."""

import asyncio
import hashlib
import importlib.util
import json
import logging
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zipfile import ZipFile

from core.locks import FileLock
from core.paths import BASE_DIR, RESOURCE_DIR
from core.proxy import build_opener_for_proxy, format_proxy_url, open_url_with_proxy, resolve_proxy, resolve_update_proxy_candidates
from core.storage import atomic_write

log = logging.getLogger("updater")

DEFAULT_REPO_URL = "https://github.com/ElmaTony/telegram-checkin"
GITHUB_API_TIMEOUT = 15
DOWNLOAD_TIMEOUT = 60

# 无论更新包清单如何声明，绝不允许覆盖或清理以下用户数据/环境根目录
USER_PROTECTED_ROOTS = {
    "config.yaml",
    "config.yaml.bak",
    "state.json",
    "state.json.bak",
    "data",
    "history",
    "images",
    "logs",
    "profiles",
    "sessions",
    ".git",
    ".venv",
    ".audit-venv",
    ".playwright",
    ".audit-browsers",
    "audit",
    "dist",
    "build",
    ".upgrade_trash",
    ".upgrade_staging",
    "__pycache__",
}


def is_frozen_install():
    return bool(getattr(sys, "frozen", False))


def app_root_dir():
    if is_frozen_install():
        return Path(sys.executable).resolve().parent
    return Path(RESOURCE_DIR).resolve()


def current_target():
    sys_map = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}
    arch_map = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}
    system = sys_map.get(platform.system())
    arch = arch_map.get(platform.machine().lower())
    if not system or not arch:
        return f"{platform.system().lower()}-{platform.machine().lower()}"
    return f"{system}-{arch}"


def current_version(app_dir=None):
    root = Path(app_dir) if app_dir else app_root_dir()
    ver_file = root / "VERSION"
    try:
        text = ver_file.read_text(encoding="utf-8").strip()
        if text:
            return text.lstrip("vV")
    except OSError:
        pass
    return "0.0.0"


def is_systemd_managed():
    """Distinguish real systemd service units from Linux desktop user-session scopes carrying INVOCATION_ID."""
    explicit = os.environ.get("CHECKIN_MANAGED_BY", "").strip().lower()
    if explicit == "systemd":
        return True
    if explicit in ("foreground", "manual", "0", "false"):
        return False
    if not os.environ.get("INVOCATION_ID", "").strip():
        return False
    if sys.platform == "linux":
        try:
            cg = Path("/proc/self/cgroup").read_text(encoding="utf-8", errors="ignore")
            if (".scope" in cg or "user@" in cg or "session-" in cg) and ".service" not in cg:
                return False
        except OSError:
            pass
        try:
            if sys.stdin is not None and sys.stdin.isatty():
                return False
        except Exception:
            pass
    return True


BOOT_ID = uuid.uuid4().hex[:12]
BOOT_VERSION = current_version()


def _normalized_relaunch_argv():
    argv = list(sys.argv[1:])
    out = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--home" and i + 1 < len(argv):
            out.extend(["--home", str(Path(argv[i + 1]).expanduser().resolve())])
            i += 2
            continue
        if arg.startswith("--home="):
            val = arg.split("=", 1)[1]
            out.append("--home=" + str(Path(val).expanduser().resolve()))
            i += 1
            continue
        out.append(arg)
        i += 1
    return out


BOOT_ARGV = [sys.argv[0] if sys.argv else "", *_normalized_relaunch_argv()]
BOOT_SCRIPT = (
    Path(sys.argv[0]).resolve()
    if (not is_frozen_install() and sys.argv and sys.argv[0] and Path(sys.argv[0]).is_file())
    else (app_root_dir() / "app.py")
)

_PROGRESS_LOCK = threading.RLock()
_CANCEL_EVENT = threading.Event()
_ACTIVE_DOWNLOAD_RESP_LOCK = threading.Lock()
_ACTIVE_DOWNLOAD_RESP = None
_ACTIVE_DOWNLOAD_CANCEL = None
_PROGRESS = {
    "in_progress": False,
    "phase": "idle",
    "phase_text": "",
    "percent": 0,
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "speed_bps": 0,
    "eta_seconds": None,
    "via": "",
    "cancellable": False,
    "cancelling": False,
    "target_version": "",
    "error": "",
    "updated_at": "",
}


class UpdateCancelledError(RuntimeError):
    """Raised when a user cancels an in-flight download/check."""


def get_update_progress():
    with _PROGRESS_LOCK:
        return dict(_PROGRESS)


def _set_progress(
    phase,
    phase_text="",
    *,
    in_progress=None,
    percent=None,
    downloaded_bytes=None,
    total_bytes=None,
    speed_bps=None,
    eta_seconds=...,
    via=None,
    cancellable=None,
    cancelling=None,
    target_version=None,
    error=None,
):
    with _PROGRESS_LOCK:
        if _CANCEL_EVENT.is_set() and str(phase or "") in ("checking", "downloading", "verifying") and in_progress is not False:
            return dict(_PROGRESS)
        _PROGRESS["phase"] = str(phase or "idle")
        _PROGRESS["phase_text"] = str(phase_text or "")
        if in_progress is not None:
            _PROGRESS["in_progress"] = bool(in_progress)
        if percent is not None:
            _PROGRESS["percent"] = max(0, min(100, int(percent)))
        if downloaded_bytes is not None:
            _PROGRESS["downloaded_bytes"] = max(0, int(downloaded_bytes))
        if total_bytes is not None:
            _PROGRESS["total_bytes"] = max(0, int(total_bytes))
        if speed_bps is not None:
            _PROGRESS["speed_bps"] = max(0, int(speed_bps))
        if eta_seconds is not ...:
            _PROGRESS["eta_seconds"] = eta_seconds
        if via is not None:
            _PROGRESS["via"] = str(via or "")
        if cancellable is not None:
            _PROGRESS["cancellable"] = bool(cancellable)
        if cancelling is not None:
            _PROGRESS["cancelling"] = bool(cancelling)
        elif str(phase or "") not in ("checking", "downloading", "verifying"):
            _PROGRESS["cancelling"] = False
        if target_version is not None:
            _PROGRESS["target_version"] = str(target_version or "")
        if error is not None:
            _PROGRESS["error"] = str(error or "")
        _PROGRESS["updated_at"] = _utc_now_iso()
        return dict(_PROGRESS)


def _close_active_download_response():
    with _ACTIVE_DOWNLOAD_RESP_LOCK:
        resp = _ACTIVE_DOWNLOAD_RESP
        evt = _ACTIVE_DOWNLOAD_CANCEL
    if evt is not None:
        evt.set()
    if resp is not None:
        try:
            resp.close()
        except Exception:
            pass


def cancel_async_update():
    """Request cancellation during checking/downloading/verifying phases."""
    with _PROGRESS_LOCK:
        if not _PROGRESS.get("in_progress"):
            return {"ok": True, "cancelled": False, "reason": "not_running", "progress": dict(_PROGRESS)}
        phase = str(_PROGRESS.get("phase") or "")
        if phase in ("installing", "swapping", "restarting", "dependencies"):
            return {
                "ok": False,
                "cancelled": False,
                "reason": "past_cancellable_phase",
                "error": "已进入文件安装或服务重启阶段，当前不可取消",
                "progress": dict(_PROGRESS),
            }
        _CANCEL_EVENT.set()
        _PROGRESS["phase_text"] = "正在取消下载并清理临时文件…"
        _PROGRESS["cancellable"] = False
        _PROGRESS["cancelling"] = True
        _PROGRESS["updated_at"] = _utc_now_iso()
        snap = dict(_PROGRESS)
    _close_active_download_response()
    return {"ok": True, "cancelled": True, "progress": snap}


def parse_semver(value):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", str(value or ""))
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def is_newer_version(candidate, current):
    return parse_semver(candidate) > parse_semver(current)


def update_status_path(base_dir=None):
    return Path(base_dir or BASE_DIR) / "data" / "update-status.json"


def updater_lock_path(base_dir=None):
    return Path(base_dir or BASE_DIR) / "data" / "locks" / "updater.lock"


UPDATER_BUSY_MESSAGE = "自动更新正在后台执行中，请等待当前更新完成"


def is_updater_locked(base_dir=None):
    probe = FileLock(updater_lock_path(base_dir), busy_message=UPDATER_BUSY_MESSAGE)
    if probe.try_acquire():
        probe.release()
        return False
    return True


def _utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _parse_iso(ts_text):
    if not ts_text:
        return None
    try:
        dt = datetime.fromisoformat(str(ts_text).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _is_dir_writable(path):
    try:
        p = Path(path).resolve()
        if not p.is_dir():
            return False
        if not os.access(p, os.W_OK | os.X_OK):
            return False
        probe = p / f".upd_perm_{os.getpid()}_{uuid.uuid4().hex[:6]}"
        try:
            with open(probe, "wb") as fh:
                fh.write(b"")
            probe.unlink(missing_ok=True)
            return True
        except OSError:
            return False
    except OSError:
        return False


_ORIGINAL_IS_DIR_WRITABLE = _is_dir_writable
_WRITABLE_CACHE_LOCK = threading.Lock()
_WRITABLE_CACHE = {}


def _cached_dir_writable(path, ttl=60.0, *, refresh=False):
    if _is_dir_writable is not _ORIGINAL_IS_DIR_WRITABLE:
        return _is_dir_writable(path)
    try:
        key = str(Path(path).resolve())
    except OSError:
        key = str(path)
    now_m = time.monotonic()
    if not refresh:
        with _WRITABLE_CACHE_LOCK:
            hit = _WRITABLE_CACHE.get(key)
            if hit is not None and (now_m - hit[0]) < ttl:
                return hit[1]
    val = bool(_is_dir_writable(path))
    with _WRITABLE_CACHE_LOCK:
        _WRITABLE_CACHE[key] = (time.monotonic(), val)
    return val


def _rmtree_force(path):
    target = Path(path)
    if not target.exists() and not target.is_symlink():
        return

    def _on_err(func, fpath, _exc_info):
        try:
            os.chmod(fpath, stat.S_IWRITE | stat.S_IREAD)
            func(fpath)
        except OSError:
            pass

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=lambda f, p, e: _on_err(f, p, e))
        else:
            shutil.rmtree(target, onerror=_on_err)
    except OSError:
        pass


def _clear_readonly(path):
    if os.name == "nt":
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass


def _is_protected_rel(rel_posix):
    norm = rel_posix.replace("\\", "/").lstrip("/")
    if not norm:
        return True
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    first = parts[0]
    if first in USER_PROTECTED_ROOTS or first.startswith(("state.json", "config.yaml")):
        return True
    if norm.endswith((".lock", ".pre-import.bak")):
        return True
    return False


def _resolve_repo(cfg=None, repo=None):
    if repo and "/" in str(repo):
        return str(repo).strip()
    env_repo = os.environ.get("TELEGRAM_CHECKIN_UPDATE_REPO", "").strip()
    if env_repo and "/" in env_repo:
        return env_repo
    au = (cfg or {}).get("auto_update") if isinstance(cfg, dict) else None
    if isinstance(au, dict) and au.get("repo") and "/" in str(au.get("repo")):
        return str(au.get("repo")).strip()
    return urllib.parse.urlsplit(DEFAULT_REPO_URL).path.strip("/")


_STATUS_FILE_CACHE_LOCK = threading.Lock()
_STATUS_FILE_CACHE = {}


def _read_update_status_file_cached(path):
    key = str(Path(path).resolve())
    try:
        st = path.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    with _STATUS_FILE_CACHE_LOCK:
        cached = _STATUS_FILE_CACHE.get(key)
        if cached is not None and cached[0] == sig:
            return cached[1]
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
        data = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}
    with _STATUS_FILE_CACHE_LOCK:
        if len(_STATUS_FILE_CACHE) >= 8:
            _STATUS_FILE_CACHE.clear()
        _STATUS_FILE_CACHE[key] = (sig, data)
    return data


def _invalidate_update_status_cache(path):
    key = str(Path(path).resolve())
    with _STATUS_FILE_CACHE_LOCK:
        _STATUS_FILE_CACHE.pop(key, None)


def read_update_status(base_dir=None, app_dir=None, *, can_self_restart=None, refresh_writable=False):
    adir = Path(app_dir).resolve() if app_dir else app_root_dir()
    cur_ver = current_version(app_dir=adir)
    path = update_status_path(base_dir)
    data = _read_update_status_file_cached(path) if path.is_file() else {}
    applied_ver = str(data.get("applied_version") or "")
    applied_pid = data.get("applied_pid")
    restart_req = bool(data.get("restart_required"))
    deferred_swap = bool(data.get("deferred_swap"))
    swap_plan_path = str(data.get("swap_plan_path") or "")
    if deferred_swap and swap_plan_path and not Path(swap_plan_path).is_file():
        deferred_swap = False
        swap_plan_path = ""
        if applied_ver != cur_ver:
            restart_req = False
    is_real_install = app_dir is None or Path(app_dir).resolve() == Path(app_root_dir()).resolve()
    if applied_ver:
        if is_real_install:
            if BOOT_VERSION == applied_ver and not deferred_swap:
                restart_req = False
        elif applied_pid != os.getpid() and cur_ver == applied_ver and not deferred_swap:
            restart_req = False
    latest_ver = str(data.get("latest_version") or cur_ver)
    has_assets = bool(data.get("asset_url") and data.get("sha256_url"))
    update_avail = bool(
        is_newer_version(latest_ver, cur_ver)
        and not (deferred_swap and applied_ver == latest_ver)
        and (data.get("update_available") or (not restart_req and has_assets))
    )
    prog = get_update_progress()
    return {
        "current_version": cur_ver,
        "boot_version": BOOT_VERSION,
        "boot_id": BOOT_ID,
        "latest_version": latest_ver,
        "update_available": update_avail,
        "mode": "portable" if is_frozen_install() else "source",
        "target": current_target(),
        "cached_mode": str(data.get("mode") or ""),
        "cached_target": str(data.get("target") or ""),
        "cached_repo": str(data.get("repo") or ""),
        "asset_name": str(data.get("asset_name") or ""),
        "asset_url": str(data.get("asset_url") or ""),
        "sha256_url": str(data.get("sha256_url") or ""),
        "release_url": str(data.get("release_url") or ""),
        "published_at": str(data.get("published_at") or ""),
        "notes": str(data.get("notes") or ""),
        "etag": str(data.get("etag") or ""),
        "checked_at": str(data.get("checked_at") or ""),
        "last_error": str(data.get("last_error") or ""),
        "applied_version": applied_ver,
        "applied_at": str(data.get("applied_at") or ""),
        "applied_pid": applied_pid,
        "restart_required": restart_req,
        "deferred_swap": deferred_swap,
        "swap_plan_path": swap_plan_path,
        "last_swap_result": str(data.get("last_swap_result") or ""),
        "last_swap_from": str(data.get("last_swap_from") or ""),
        "last_swap_to": str(data.get("last_swap_to") or ""),
        "last_swap_at": str(data.get("last_swap_at") or ""),
        "last_swap_error": str(data.get("last_swap_error") or ""),
        "failed_version": str(data.get("failed_version") or ""),
        "consecutive_failures": int(data.get("consecutive_failures") or 0),
        "next_retry_at": str(data.get("next_retry_at") or ""),
        "running_under_systemd": is_systemd_managed(),
        "can_self_restart": True if can_self_restart is None else bool(can_self_restart),
        "app_writable": _cached_dir_writable(adir, refresh=refresh_writable),
        "app_dir": str(adir),
        "progress": prog,
    }


_TRANSIENT_STATUS_KEYS = frozenset({
    "progress",
    "boot_id",
    "boot_version",
    "running_under_systemd",
    "can_self_restart",
    "app_writable",
    "app_dir",
    "cached_mode",
    "cached_target",
    "cached_repo",
})


def _record_update_failure(base_dir, target_version, error_msg, *, clear_deferred=False):
    """持久化升级或替换器拉起失败的退避计数，并按需清除失效的 deferred_swap 标记。"""
    snap_path = update_status_path(base_dir)
    data = {}
    if snap_path.is_file():
        try:
            loaded = json.loads(snap_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    data.update(_failure_backoff_fields(data, target_version))
    data["last_error"] = str(error_msg or "")
    data["last_swap_result"] = "failed"
    if clear_deferred:
        data["deferred_swap"] = False
        data["restart_required"] = False
        data["swap_plan_path"] = ""
        data["applied_version"] = ""
        data["applied_pid"] = None
    _save_update_status(data, base_dir=base_dir)


def _save_update_status(payload, base_dir=None):
    path = update_status_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = {k: v for k, v in (payload or {}).items() if k not in _TRANSIENT_STATUS_KEYS}
    atomic_write(path, json.dumps(clean, ensure_ascii=False, indent=2))
    _invalidate_update_status_cache(path)


def _proxy_url_from_cfg(cfg):
    proxy = resolve_proxy(cfg if isinstance(cfg, dict) else {})
    return format_proxy_url(proxy) if proxy else None


def _http_open(url, cfg=None, *, timeout=GITHUB_API_TIMEOUT, headers=None):
    req_headers = {"User-Agent": f"telegram-checkin/{current_version()}"}
    if headers:
        req_headers.update(headers)
    resp, _via, _proxy_url = open_url_with_proxy(url, cfg=cfg, timeout=timeout, headers=req_headers)
    return resp


def _is_github_api_url(url):
    try:
        return urllib.parse.urlsplit(str(url)).hostname == "api.github.com"
    except ValueError:
        return False


def _default_fetch_json(url, cfg=None, *, etag=None):
    headers = {"Accept": "application/vnd.github+json"}
    if _is_github_api_url(url):
        gh_tok = os.environ.get("GITHUB_TOKEN", "").strip() or os.environ.get("GH_TOKEN", "").strip()
        if gh_tok:
            headers["Authorization"] = f"Bearer {gh_tok}"
        if etag:
            headers["If-None-Match"] = str(etag)
    with _http_open(
        url,
        cfg=cfg,
        timeout=GITHUB_API_TIMEOUT,
        headers=headers,
    ) as resp:
        new_etag = ""
        try:
            new_etag = str((resp.headers.get("ETag") if getattr(resp, "headers", None) else "") or "").strip()
        except Exception:
            pass
        payload = json.loads(resp.read().decode("utf-8"))
        if isinstance(payload, dict) and new_etag:
            payload["_etag"] = new_etag
        return payload


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch_latest_via_web_redirect(repo_slug, cfg=None, *, frozen_mode, target):
    """Fallback without consuming GitHub API quota when api.github.com returns 403/429."""
    web_url = f"https://github.com/{repo_slug}/releases/latest"
    req_headers = {"User-Agent": f"telegram-checkin/{current_version()}"}
    for proxy_url, _lbl in resolve_update_proxy_candidates(cfg):
        try:
            opener = build_opener_for_proxy(proxy_url)
            # Temporarily suppress auto-redirect using custom opener handler order
            handlers = [h for h in opener.handlers if not isinstance(h, urllib.request.HTTPRedirectHandler)]
            handlers.append(_NoRedirectHandler())
            no_redir_opener = urllib.request.OpenerDirector()
            for h in handlers:
                no_redir_opener.add_handler(h)
            cand = ""
            for http_method in ("HEAD", "GET"):
                req = urllib.request.Request(web_url, headers=req_headers, method=http_method)
                try:
                    with no_redir_opener.open(req, timeout=GITHUB_API_TIMEOUT) as r:
                        final_url = str(r.geturl() or "")
                        loc = str(r.headers.get("Location") or "") if getattr(r, "headers", None) else ""
                    cand = loc or final_url
                except urllib.error.HTTPError as he:
                    loc = str(he.headers.get("Location") or "") if getattr(he, "headers", None) else ""
                    code = int(getattr(he, "code", 0) or 0)
                    try:
                        he.close()
                    except Exception:
                        pass
                    if code in (301, 302, 303, 307, 308):
                        cand = loc
                    elif http_method == "HEAD":
                        continue
                    else:
                        cand = ""
                if re.search(r"/releases/tag/(v?\d+\.\d+\.\d+)(?:[/?#]|$)", cand):
                    break
            m = re.search(r"/releases/tag/(v?\d+\.\d+\.\d+)(?:[/?#]|$)", cand)
            if not m:
                continue
            tag = m.group(1)
            ver = tag.lstrip("vV")
            clean_tag = f"v{ver}"
            if frozen_mode:
                ext = ".zip" if str(target).startswith("windows") else ".tar.gz"
                asset_name = f"telegram-checkin-v{ver}-{target}{ext}"
            else:
                asset_name = f"telegram-checkin-v{ver}.zip"
            dl_base = f"https://github.com/{repo_slug}/releases/download/{clean_tag}"
            return {
                "tag_name": clean_tag,
                "draft": False,
                "prerelease": False,
                "html_url": f"https://github.com/{repo_slug}/releases/tag/{clean_tag}",
                "published_at": "",
                "body": "",
                "assets": [
                    {"name": asset_name, "browser_download_url": f"{dl_base}/{asset_name}"},
                    {"name": asset_name + ".sha256", "browser_download_url": f"{dl_base}/{asset_name}.sha256"},
                ],
            }
        except Exception:
            continue
    return None


def _format_speed(speed_bps):
    bps = float(speed_bps or 0)
    if bps <= 0:
        return ""
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.1f} MB/s"
    return f"{max(1, int(round(bps / 1024)))} KB/s"


def _emit_dl_progress(on_progress, done_b, total_b, *, speed_bps=0, via=""):
    if on_progress is None:
        return
    try:
        on_progress(done_b, total_b, speed_bps=speed_bps, via=via)
    except TypeError:
        on_progress(done_b, total_b)


def _default_download(url, dest_path, cfg=None, *, on_progress=None, cancel_event=None, preferred_proxy=None):
    global _ACTIVE_DOWNLOAD_RESP, _ACTIVE_DOWNLOAD_CANCEL
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    candidates = resolve_update_proxy_candidates(cfg)
    if preferred_proxy is not None:
        pref = [c for c in candidates if c[0] == preferred_proxy]
        rest = [c for c in candidates if c[0] != preferred_proxy]
        candidates = [*pref, *rest] if pref else [(preferred_proxy, "已连通通道"), *candidates]
    req_headers = {"User-Agent": f"telegram-checkin/{current_version()}"}
    part_file = dest.with_name(dest.name + f".part-{uuid.uuid4().hex[:6]}")
    last_err = None

    try:
        for idx, cand in enumerate(candidates):
            if cancel_event is not None and cancel_event.is_set():
                raise UpdateCancelledError("用户已取消更新下载")
            try:
                resp, via_label, chosen_proxy = open_url_with_proxy(
                    url,
                    cfg=cfg,
                    candidates=[cand],
                    timeout=DOWNLOAD_TIMEOUT,
                    headers=req_headers,
                )
            except urllib.error.HTTPError as http_err:
                if http_err.code in (502, 503, 504) or (cand[0] is not None and http_err.code == 407):
                    try:
                        http_err.close()
                    except Exception:
                        pass
                    last_err = http_err
                    continue
                try:
                    http_err.close()
                except Exception:
                    pass
                raise
            except Exception as open_err:
                last_err = open_err
                continue

            try:
                with _ACTIVE_DOWNLOAD_RESP_LOCK:
                    _ACTIVE_DOWNLOAD_RESP = resp
                    _ACTIVE_DOWNLOAD_CANCEL = cancel_event
                with resp, open(part_file, "wb") as fh:
                    total = 0
                    try:
                        cl = resp.headers.get("Content-Length") if hasattr(resp, "headers") and resp.headers else None
                        total = int(cl) if cl and str(cl).isdigit() else 0
                    except Exception:
                        total = 0
                    downloaded = 0
                    start_m = time.monotonic()
                    last_report = start_m
                    win_bytes = 0
                    win_start = start_m
                    smooth_bps = 0.0
                    _emit_dl_progress(on_progress, 0, total, speed_bps=0, via=via_label)
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise UpdateCancelledError("用户已取消更新下载")
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        n = len(chunk)
                        downloaded += n
                        win_bytes += n
                        now_m = time.monotonic()
                        dt_win = now_m - win_start
                        if dt_win >= 0.4:
                            inst = win_bytes / dt_win
                            smooth_bps = inst if smooth_bps <= 0 else (smooth_bps * 0.55 + inst * 0.45)
                            win_bytes = 0
                            win_start = now_m
                        elif smooth_bps <= 0 and (now_m - start_m) > 0.05:
                            smooth_bps = downloaded / (now_m - start_m)
                        if on_progress is not None and (now_m - last_report >= 0.25 or (total > 0 and downloaded >= total)):
                            last_report = now_m
                            _emit_dl_progress(
                                on_progress,
                                downloaded,
                                total,
                                speed_bps=int(smooth_bps),
                                via=via_label,
                            )
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateCancelledError("用户已取消更新下载")
                if total > 0 and downloaded != total:
                    raise OSError(f"下载内容被截断（预期 {total} 字节，实际 {downloaded} 字节）")
                _with_win_lock_retry(lambda: os.replace(part_file, dest))
                return chosen_proxy, via_label
            except UpdateCancelledError:
                raise
            except urllib.error.HTTPError as http_err:
                if http_err.code in (502, 503, 504) or (cand[0] is not None and http_err.code == 407):
                    try:
                        http_err.close()
                    except Exception:
                        pass
                    last_err = http_err
                    continue
                try:
                    http_err.close()
                except Exception:
                    pass
                raise
            except Exception as dl_err:
                if cancel_event is not None and cancel_event.is_set():
                    raise UpdateCancelledError("用户已取消更新下载") from dl_err
                last_err = dl_err
                part_file.unlink(missing_ok=True)
                if idx + 1 < len(candidates):
                    log.info("[自动更新] 经 %s 下载中断（%s），尝试切换下一通道…", via_label, dl_err)
                    continue
            finally:
                with _ACTIVE_DOWNLOAD_RESP_LOCK:
                    if _ACTIVE_DOWNLOAD_RESP is resp:
                        _ACTIVE_DOWNLOAD_RESP = None
                        _ACTIVE_DOWNLOAD_CANCEL = None
        if last_err is not None:
            raise last_err
        raise OSError("更新包下载失败")
    finally:
        part_file.unlink(missing_ok=True)


def _match_release_asset(release, version, *, frozen_mode, target):
    assets = release.get("assets") or []
    by_name = {
        str(a.get("name") or ""): str(a.get("browser_download_url") or "")
        for a in assets
        if isinstance(a, dict) and a.get("name") and a.get("browser_download_url")
    }
    if frozen_mode:
        ext = ".zip" if str(target).startswith("windows") else ".tar.gz"
        asset_name = f"telegram-checkin-v{version}-{target}{ext}"
    else:
        zip_name = f"telegram-checkin-v{version}.zip"
        tgz_name = f"telegram-checkin-v{version}.tar.gz"
        asset_name = zip_name if (zip_name in by_name or tgz_name not in by_name) else tgz_name
    sha_name = asset_name + ".sha256"
    return asset_name, by_name.get(asset_name, ""), by_name.get(sha_name, "")


def _merge_runtime_applied_fields(base_status, *, base_dir=None, app_dir=None, latest_ver="", prev=None):
    """Preserve concurrently applied/deferred-swap fields written while check_for_updates was on the network."""
    fresh = read_update_status(base_dir=base_dir, app_dir=app_dir, refresh_writable=False)
    prev_dict = prev or {}
    merged = dict(base_status)
    applied_ver = str(fresh.get("applied_version") or "")
    changed_applied = bool(
        applied_ver
        and (
            applied_ver != str(prev_dict.get("applied_version") or "")
            or fresh.get("applied_at") != prev_dict.get("applied_at")
            or bool(fresh.get("restart_required"))
            or bool(fresh.get("deferred_swap"))
        )
    )
    if changed_applied:
        for k in (
            "applied_version",
            "applied_at",
            "applied_pid",
            "restart_required",
            "deferred_swap",
            "swap_plan_path",
            "last_swap_result",
            "last_swap_from",
            "last_swap_to",
            "last_swap_at",
            "last_swap_error",
        ):
            merged[k] = fresh.get(k)
        if fresh.get("deferred_swap") and applied_ver and applied_ver == latest_ver:
            merged["update_available"] = False
    return merged


def _resolve_pip_proxy_url(chosen_proxy, cfg=None):
    """Avoid passing socks* URLs to pip when PySocks is absent; pick HTTP/HTTPS candidate or direct instead."""
    raw = str(chosen_proxy or "").strip()
    if raw:
        sch = urllib.parse.urlsplit(raw).scheme.lower()
        if sch in ("http", "https"):
            return raw
        if sch.startswith("socks") and importlib.util.find_spec("socks") is not None:
            return raw
    for cand_url, _lbl in resolve_update_proxy_candidates(cfg):
        if cand_url and urllib.parse.urlsplit(cand_url).scheme.lower() in ("http", "https"):
            return cand_url
    return ""


def _sanitize_pip_text(text):
    return re.sub(r"([a-zA-Z0-9]+://)[^@\s]+@", r"\1***@", str(text or ""))


def check_for_updates(cfg=None, *, base_dir=None, app_dir=None, repo=None, frozen_mode=None, target=None, fetch_json=None, refresh_writable=False, force_refresh=False):
    frozen = is_frozen_install() if frozen_mode is None else bool(frozen_mode)
    tgt = target or current_target()
    mode_str = "portable" if frozen else "source"
    cur_ver = current_version(app_dir=app_dir)
    prev = read_update_status(base_dir=base_dir, app_dir=app_dir, refresh_writable=refresh_writable)
    repo_slug = _resolve_repo(cfg, repo=repo)
    api_url = f"https://api.github.com/repos/{repo_slug}/releases/latest"
    try:
        cache_complete = bool(
            prev.get("latest_version")
            and prev.get("asset_url")
            and prev.get("sha256_url")
            and prev.get("cached_mode") == mode_str
            and prev.get("cached_target") == tgt
            and (not prev.get("cached_repo") or prev.get("cached_repo") == repo_slug)
        )
        new_etag = "" if (force_refresh or not cache_complete) else str(prev.get("etag") or "")
        if fetch_json is not None:
            release = fetch_json(api_url, cfg)
        else:
            try:
                release = _default_fetch_json(api_url, cfg, etag=new_etag or None)
                if isinstance(release, dict) and release.get("_etag"):
                    new_etag = str(release.pop("_etag"))
            except urllib.error.HTTPError as http_err:
                if http_err.code == 304:
                    try:
                        http_err.close()
                    except Exception:
                        pass
                    if cache_complete and not force_refresh:
                        same_ver = str(prev.get("latest_version") or cur_ver)
                        up_avail = is_newer_version(same_ver, cur_ver)
                        if prev.get("deferred_swap") and prev.get("applied_version") == same_ver:
                            up_avail = False
                        cached_status = {
                            **prev,
                            "ok": True,
                            "current_version": cur_ver,
                            "update_available": up_avail,
                            "mode": mode_str,
                            "target": tgt,
                            "repo": repo_slug,
                            "checked_at": _utc_now_iso(),
                            "last_error": "",
                        }
                        cached_status = _merge_runtime_applied_fields(
                            cached_status, base_dir=base_dir, app_dir=app_dir, latest_ver=same_ver, prev=prev
                        )
                        _save_update_status(cached_status, base_dir=base_dir)
                        return cached_status
                    new_etag = ""
                    release = _default_fetch_json(api_url, cfg, etag=None)
                    if isinstance(release, dict) and release.get("_etag"):
                        new_etag = str(release.pop("_etag"))
                elif http_err.code in (403, 429):
                    try:
                        http_err.close()
                    except Exception:
                        pass
                    release = _fetch_latest_via_web_redirect(repo_slug, cfg, frozen_mode=frozen, target=tgt)
                    if release is None:
                        raise
                    new_etag = ""
                else:
                    raise
        if not isinstance(release, dict):
            raise ValueError("GitHub Release 响应格式异常")
        if release.get("draft") or release.get("prerelease"):
            raise ValueError("最新 Release 为草稿或预发布版，已跳过")
        tag = str(release.get("tag_name") or "").strip()
        latest_ver = tag.lstrip("vV")
        if not re.fullmatch(r"\d+\.\d+\.\d+", latest_ver):
            raise ValueError(f"无法识别正式版本号：{tag}")
        asset_name, asset_url, sha_url = _match_release_asset(release, latest_ver, frozen_mode=frozen, target=tgt)
        update_avail = is_newer_version(latest_ver, cur_ver)
        if prev.get("deferred_swap") and prev.get("applied_version") == latest_ver:
            update_avail = False
        status = {
            **prev,
            "ok": True,
            "current_version": cur_ver,
            "latest_version": latest_ver,
            "update_available": update_avail,
            "mode": mode_str,
            "target": tgt,
            "repo": repo_slug,
            "asset_name": asset_name,
            "asset_url": asset_url,
            "sha256_url": sha_url,
            "release_url": str(release.get("html_url") or ""),
            "published_at": str(release.get("published_at") or ""),
            "notes": str(release.get("body") or "")[:4000],
            "etag": new_etag,
            "checked_at": _utc_now_iso(),
            "last_error": "",
        }
        if force_refresh:
            status.update({"failed_version": "", "consecutive_failures": 0, "next_retry_at": ""})
        if update_avail and (not asset_url or not sha_url):
            status["last_error"] = f"新版本 v{latest_ver} 尚未上传当前平台/模式的完整校验包（{asset_name}）"
        status = _merge_runtime_applied_fields(
            status, base_dir=base_dir, app_dir=app_dir, latest_ver=latest_ver, prev=prev
        )
        _save_update_status(status, base_dir=base_dir)
        return status
    except Exception as exc:
        log.warning("[自动更新] 检查更新失败：%s", exc)
        err_status = {
            **prev,
            "ok": False,
            "current_version": cur_ver,
            "checked_at": _utc_now_iso(),
            "last_error": str(exc),
        }
        err_status = _merge_runtime_applied_fields(
            err_status, base_dir=base_dir, app_dir=app_dir, latest_ver=str(prev.get("latest_version") or ""), prev=prev
        )
        _save_update_status(err_status, base_dir=base_dir)
        return err_status


def _validate_rel_parts(raw_name):
    norm = str(raw_name or "").replace("\\", "/")
    if not norm or norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        raise ValueError(f"检测到非法绝对路径成员：{raw_name}")
    parts = [p for p in norm.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ValueError(f"检测到非法路径穿越成员：{raw_name}")
    return parts


_WIN_LOCK_RETRY_DELAYS = (0.2, 0.4, 0.8, 1.2, 1.8)


def _is_windows_host():
    return os.name == "nt"


def _with_win_lock_retry(fn):
    """Retry transient Windows file locks (e.g. Defender real-time scan on newly extracted binaries)."""
    is_win = _is_windows_host()
    attempts = (len(_WIN_LOCK_RETRY_DELAYS) + 1) if is_win else 1
    for idx in range(attempts):
        try:
            return fn()
        except PermissionError:
            if not is_win or idx >= len(_WIN_LOCK_RETRY_DELAYS):
                raise
            time.sleep(_WIN_LOCK_RETRY_DELAYS[idx])


def _sha256_file(path):
    def _hash_once():
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1024 * 128)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()

    return _with_win_lock_retry(_hash_once)


def _parse_sha256_text(text):
    tokens = str(text or "").strip().split()
    if not tokens or not re.fullmatch(r"[0-9a-fA-F]{64}", tokens[0]):
        raise ValueError("校验文件不包含合法的 SHA-256 摘要")
    return tokens[0].lower()


def _safe_extract_archive(archive_path, extract_dir):
    arch = Path(archive_path)
    dest = Path(extract_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    name_lower = arch.name.lower()
    if name_lower.endswith(".zip"):
        with ZipFile(arch, "r") as zf:
            for info in zf.infolist():
                parts = _validate_rel_parts(info.filename)
                if not parts:
                    continue
                unix_mode = (info.external_attr >> 16) & 0o170000
                if unix_mode == stat.S_IFLNK:
                    raise ValueError(f"更新包包含禁止的符号链接：{info.filename}")
                target = dest.joinpath(*parts).resolve()
                if target != dest and dest not in target.parents:
                    raise ValueError(f"更新包成员路径越界：{info.filename}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)

                def _write_zip_member():
                    with zf.open(info, "r") as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)

                _with_win_lock_retry(_write_zip_member)
                perm = (info.external_attr >> 16) & 0o777
                if perm and os.name != "nt":
                    os.chmod(target, perm | 0o600)
    elif name_lower.endswith(".tar.gz") or name_lower.endswith(".tgz"):
        with tarfile.open(arch, "r:gz") as tf:
            for member in tf.getmembers():
                parts = _validate_rel_parts(member.name)
                if not parts:
                    continue
                if member.issym() or member.islnk() or not (member.isdir() or member.isfile()):
                    raise ValueError(f"更新包包含禁止的链接或非常规文件：{member.name}")
                target = dest.joinpath(*parts).resolve()
                if target != dest and dest not in target.parents:
                    raise ValueError(f"更新包成员路径越界：{member.name}")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)

                def _write_tar_member():
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        raise ValueError(f"无法读取压缩包文件：{member.name}")
                    with extracted, open(target, "wb") as dst:
                        shutil.copyfileobj(extracted, dst)

                _with_win_lock_retry(_write_tar_member)
                if os.name != "nt" and (member.mode & 0o777):
                    os.chmod(target, (member.mode & 0o777) | 0o600)
    else:
        raise ValueError(f"不支持的更新包格式：{arch.name}")


def _locate_staging_root(extract_dir, expected_version, *, frozen_mode, target):
    manifest_name = "NATIVE-MANIFEST.json" if frozen_mode else "MANIFEST.json"
    candidates = [p for p in Path(extract_dir).rglob(manifest_name) if p.is_file()]
    if len(candidates) != 1:
        raise ValueError(f"更新包应包含且仅包含一个 {manifest_name}（实际 {len(candidates)} 个）")
    manifest_path = candidates[0]
    root = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("更新包清单格式无效")
    if str(manifest.get("version") or "").strip() != str(expected_version).strip():
        raise ValueError(f"更新包版本不匹配：预期 {expected_version}，实际 {manifest.get('version')}")
    if frozen_mode and target and str(manifest.get("target") or "").strip() != str(target).strip():
        raise ValueError(f"更新包平台不匹配：预期 {target}，实际 {manifest.get('target')}")
    sha_map = manifest.get("sha256")
    if not isinstance(sha_map, dict) or not sha_map:
        raise ValueError("更新包清单缺少文件 SHA-256 列表")
    verified_files = {}
    for raw_rel, expected_hash in sha_map.items():
        parts = _validate_rel_parts(raw_rel)
        if not parts:
            raise ValueError(f"更新包清单包含空路径：{raw_rel}")
        rel_posix = "/".join(parts)
        f_path = root.joinpath(*parts).resolve()
        if root.resolve() not in f_path.parents or not f_path.is_file():
            raise ValueError(f"更新包缺失清单文件：{rel_posix}")
        actual_hash = _sha256_file(f_path)
        if actual_hash != str(expected_hash).lower():
            raise ValueError(f"更新包文件校验失败：{rel_posix}")
        verified_files[rel_posix] = f_path
    verified_files[manifest_name] = manifest_path
    return root, verified_files, manifest_name


def _read_existing_manifest_keys(app_dir, manifest_name):
    m_path = Path(app_dir) / manifest_name
    if not m_path.is_file():
        return set()
    try:
        data = json.loads(m_path.read_text(encoding="utf-8"))
        sha_map = data.get("sha256") if isinstance(data, dict) else None
        if isinstance(sha_map, dict):
            return {"/".join(_validate_rel_parts(k)) for k in sha_map.keys()}
    except Exception:
        return set()
    return set()


def _read_manifest_sha_map(manifest_path):
    try:
        data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        sha_map = data.get("sha256") if isinstance(data, dict) else None
        if isinstance(sha_map, dict):
            return {"/".join(_validate_rel_parts(k)): str(v).lower() for k, v in sha_map.items()}
    except Exception:
        pass
    return {}


def _ensure_posix_exec(dest_file, rel_posix):
    if os.name == "nt":
        return
    if (
        rel_posix in ("telegram-checkin", "app.py", "checkin.py")
        or rel_posix.endswith(".sh")
        or rel_posix.endswith("/playwright/driver/node")
    ):
        try:
            os.chmod(dest_file, os.stat(dest_file).st_mode | stat.S_IXUSR)
        except OSError:
            pass


def _compute_delta_files(verified_files, manifest_name, app_dir):
    """Return list of (rel_posix, src_path) that differ from app_dir, keeping manifest_name last."""
    app_root = Path(app_dir).resolve()
    sha_map = _read_manifest_sha_map(verified_files[manifest_name]) if manifest_name in verified_files else {}
    changed = []
    for rel_posix, src_file in sorted(verified_files.items()):
        if rel_posix == manifest_name or _is_protected_rel(rel_posix):
            continue
        dest_file = app_root.joinpath(*rel_posix.split("/")).resolve()
        if dest_file != app_root and app_root not in dest_file.parents:
            raise ValueError(f"安装路径越界：{rel_posix}")
        exp_sha = sha_map.get(rel_posix)
        if exp_sha and dest_file.is_file() and not dest_file.is_symlink():
            try:
                if _sha256_file(dest_file) == exp_sha:
                    _ensure_posix_exec(dest_file, rel_posix)
                    continue
            except OSError:
                pass
        changed.append((rel_posix, src_file))
    if manifest_name in verified_files and not _is_protected_rel(manifest_name):
        changed.append((manifest_name, verified_files[manifest_name]))
    return changed


def _make_staging_work_dir(bdir, prefix):
    work_root = Path(bdir) / "data" / "upgrade_work"
    try:
        work_root.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=prefix, dir=str(work_root)))
    except OSError:
        return Path(tempfile.mkdtemp(prefix=prefix))


def _cleanup_obsolete_artifacts(stale, app_root):
    if stale.suffix == ".py":
        pycache = stale.parent / "__pycache__"
        if pycache.is_dir():
            try:
                for pyc in pycache.glob(f"{stale.stem}.*.pyc"):
                    pyc.unlink(missing_ok=True)
                if not any(pycache.iterdir()):
                    pycache.rmdir()
            except OSError:
                pass
    parent = stale.parent
    while parent != app_root and app_root in parent.parents:
        try:
            if not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
            else:
                break
        except OSError:
            break


def _install_staging_files(staging_root, verified_files, manifest_name, app_dir, *, base_dir=None):
    app_root = Path(app_dir).resolve()
    trash_dir = app_root / ".upgrade_trash" / uuid.uuid4().hex[:8]
    backup_dir = _make_staging_work_dir(base_dir, "tg_upd_bak_") if base_dir else Path(tempfile.mkdtemp(prefix="tg_upd_bak_"))
    old_keys = _read_existing_manifest_keys(app_root, manifest_name)
    delta_items = _compute_delta_files(verified_files, manifest_name, app_root)
    written_targets = []
    backed_up = []

    try:
        for rel_posix, src_file in delta_items:
            dest_file = app_root.joinpath(*rel_posix.split("/")).resolve()
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            if dest_file.is_file():
                _clear_readonly(dest_file)
                bak_file = backup_dir.joinpath(*rel_posix.split("/"))
                bak_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest_file, bak_file)
                backed_up.append((dest_file, bak_file))
            else:
                written_targets.append(dest_file)

            tmp_dest = dest_file.parent / f".upd_{uuid.uuid4().hex[:8]}_{dest_file.name}"
            try:
                shutil.copy2(src_file, tmp_dest)
                replaced = False
                last_perm_err = None
                for attempt in range(3 if os.name == "nt" else 1):
                    try:
                        os.replace(tmp_dest, dest_file)
                        replaced = True
                        break
                    except PermissionError as perm_err:
                        last_perm_err = perm_err
                        if attempt < (2 if os.name == "nt" else 0):
                            time.sleep(0.06)
                if not replaced:
                    trash_dir.mkdir(parents=True, exist_ok=True)
                    trashed = trash_dir / f"{uuid.uuid4().hex[:6]}_{dest_file.name}"
                    moved_to_trash = False
                    try:
                        os.replace(dest_file, trashed)
                        moved_to_trash = True
                        os.replace(tmp_dest, dest_file)
                    except PermissionError:
                        if moved_to_trash and trashed.is_file() and not dest_file.exists():
                            try:
                                os.replace(trashed, dest_file)
                            except OSError:
                                pass
                        if last_perm_err is not None:
                            raise last_perm_err
                        raise
            finally:
                if tmp_dest.is_file():
                    try:
                        tmp_dest.unlink()
                    except OSError:
                        pass
            _ensure_posix_exec(dest_file, rel_posix)

        obsolete = old_keys - set(verified_files.keys()) - {manifest_name}
        for rel_posix in sorted(obsolete):
            if _is_protected_rel(rel_posix):
                continue
            raw_stale = app_root.joinpath(*rel_posix.split("/"))
            if raw_stale.is_symlink():
                continue
            stale = raw_stale.resolve()
            if app_root in stale.parents and stale.is_file():
                _clear_readonly(stale)
                try:
                    stale.unlink()
                    _cleanup_obsolete_artifacts(stale, app_root)
                except PermissionError:
                    try:
                        trash_dir.mkdir(parents=True, exist_ok=True)
                        os.replace(stale, trash_dir / f"stale_{uuid.uuid4().hex[:6]}_{stale.name}")
                        _cleanup_obsolete_artifacts(stale, app_root)
                    except OSError:
                        pass
                except OSError:
                    pass
    except Exception:
        for new_file in reversed(written_targets):
            try:
                if new_file.is_file():
                    _clear_readonly(new_file)
                    new_file.unlink()
            except OSError:
                pass
        for orig_file, bak_file in reversed(backed_up):
            tmp_bak = orig_file.parent / f".rb_{uuid.uuid4().hex[:8]}_{orig_file.name}"
            try:
                shutil.copy2(bak_file, tmp_bak)
                if orig_file.exists():
                    _clear_readonly(orig_file)
                try:
                    _with_win_lock_retry(lambda: os.replace(tmp_bak, orig_file))
                except PermissionError:
                    trash_dir.mkdir(parents=True, exist_ok=True)
                    rb_trashed = trash_dir / f"rb_{uuid.uuid4().hex[:6]}_{orig_file.name}"
                    moved_rb = False
                    if orig_file.exists():
                        os.replace(orig_file, rb_trashed)
                        moved_rb = True
                    try:
                        _with_win_lock_retry(lambda: os.replace(tmp_bak, orig_file))
                    except OSError:
                        if moved_rb and rb_trashed.is_file() and not orig_file.exists():
                            try:
                                os.replace(rb_trashed, orig_file)
                            except OSError:
                                pass
                        raise
            except OSError:
                pass
            finally:
                try:
                    tmp_bak.unlink(missing_ok=True)
                except OSError:
                    pass
        raise
    finally:
        _rmtree_force(backup_dir)


def _failure_backoff_fields(prev, target_ver):
    same_ver = str((prev or {}).get("failed_version") or "") == str(target_ver or "")
    fails = (int((prev or {}).get("consecutive_failures") or 0) + 1) if same_ver else 1
    delay_sec = min(86400, 1800 * (4 ** max(0, fails - 1)))
    next_iso = (datetime.now(timezone.utc) + timedelta(seconds=delay_sec)).replace(microsecond=0).isoformat()
    return {
        "failed_version": str(target_ver or ""),
        "consecutive_failures": fails,
        "next_retry_at": next_iso,
    }


def _stage_deferred_swap(
    verified_files,
    manifest_name,
    *,
    bdir,
    adir,
    cur_ver,
    latest_ver,
    info,
    frozen,
    req_changed=False,
    proxy_url=None,
):
    """Copy verified changed files into data/upgrade_staging and write swap-plan.json for post-exit replacement."""
    staging_root = Path(bdir) / "data" / "upgrade_staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    for old_dir in staging_root.iterdir():
        if old_dir.is_dir():
            _rmtree_force(old_dir)

    stage_dir = staging_root / f"v{latest_ver}_{uuid.uuid4().hex[:6]}"
    files_stage = stage_dir / "files"
    files_stage.mkdir(parents=True, exist_ok=True)

    delta_items = _compute_delta_files(verified_files, manifest_name, adir)
    staged_rels = []
    for rel_posix, src_file in delta_items:
        dst = files_stage.joinpath(*rel_posix.split("/"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst)
        staged_rels.append(rel_posix)

    old_keys = _read_existing_manifest_keys(adir, manifest_name)
    obsolete = [
        rel for rel in sorted(old_keys - set(verified_files.keys()) - {manifest_name})
        if not _is_protected_rel(rel)
    ]

    if frozen:
        relaunch_cmd = [str(Path(sys.executable).resolve()), *BOOT_ARGV[1:]]
    else:
        relaunch_cmd = [sys.executable, str(BOOT_SCRIPT), *BOOT_ARGV[1:]]

    pip_cmd = None
    if not frozen and req_changed:
        pip_cmd = [sys.executable, "-m", "pip", "install", "--no-input", "--disable-pip-version-check", "-r", str(Path(adir) / "requirements.lock.txt")]

    now_iso = _utc_now_iso()
    cur_pid = os.getpid()
    clean_info = {k: v for k, v in (info or {}).items() if k not in _TRANSIENT_STATUS_KEYS}
    success_status = {
        **clean_info,
        "ok": True,
        "current_version": latest_ver,
        "latest_version": latest_ver,
        "update_available": False,
        "applied_version": latest_ver,
        "applied_at": now_iso,
        "applied_pid": cur_pid,
        "restart_required": False,
        "deferred_swap": False,
        "swap_plan_path": "",
        "last_error": "",
        "last_swap_result": "succeeded",
        "last_swap_from": cur_ver,
        "last_swap_to": latest_ver,
        "last_swap_at": now_iso,
        "last_swap_error": "",
        "failed_version": "",
        "consecutive_failures": 0,
        "next_retry_at": "",
    }
    fail_backoff = _failure_backoff_fields(clean_info, latest_ver)
    fail_status_base = {
        **clean_info,
        "ok": True,
        "current_version": cur_ver,
        "latest_version": latest_ver,
        "update_available": True,
        "applied_version": "",
        "applied_at": "",
        "applied_pid": None,
        "restart_required": False,
        "deferred_swap": False,
        "swap_plan_path": "",
        "last_swap_result": "failed",
        "last_swap_from": cur_ver,
        "last_swap_to": latest_ver,
        "last_swap_at": now_iso,
        **fail_backoff,
    }
    plan = {
        "parent_pid": cur_pid,
        "app_dir": str(adir),
        "base_dir": str(bdir),
        "staging_dir": str(stage_dir),
        "files_dir": str(files_stage),
        "manifest_name": manifest_name,
        "target_version": latest_ver,
        "files": staged_rels,
        "obsolete": obsolete,
        "status_path": str(update_status_path(bdir)),
        "log_path": str(Path(bdir) / "logs" / "updater-swap.log"),
        "success_status": success_status,
        "fail_status_base": fail_status_base,
        "relaunch_cmd": relaunch_cmd,
        "relaunch_cwd": str(adir),
        "show_console": _has_visible_windows_console(),
        "pip_cmd": pip_cmd,
        "proxy_url": str(proxy_url or "") if pip_cmd else "",
    }
    plan_path = stage_dir / "swap-plan.json"
    atomic_write(plan_path, json.dumps(plan, ensure_ascii=False, indent=2))
    if os.name != "nt":
        try:
            plan_path.chmod(0o600)
        except OSError:
            pass
    return plan_path


def _build_windows_swap_ps1(plan_path, *, relaunch=True):
    plan_lit = str(Path(plan_path).resolve()).replace("'", "''")
    relaunch_lit = "$true" if relaunch else "$false"
    return f"""$ErrorActionPreference = 'Stop'
$PlanPath = '{plan_lit}'
$ShouldRelaunch = {relaunch_lit}
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$LogLines = New-Object System.Collections.Generic.List[string]

function Add-SwapLog([string]$msg) {{
    $ts = [DateTime]::Now.ToString('yyyy-MM-dd HH:mm:ss')
    $LogLines.Add("$ts [updater-swap] $msg") | Out-Null
}}

function Write-Utf8NoBom([string]$path, [string]$text) {{
    $dir = [System.IO.Path]::GetDirectoryName($path)
    if ($dir -and -not [System.IO.Directory]::Exists($dir)) {{
        [System.IO.Directory]::CreateDirectory($dir) | Out-Null
    }}
    $tmp = Join-Path $dir ('.tmp_' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
    [System.IO.File]::WriteAllText($tmp, $text, $Utf8NoBom)
    for ($i = 0; $i -lt 10; $i++) {{
        try {{
            if ([System.IO.File]::Exists($path)) {{
                [System.IO.File]::SetAttributes($path, [System.IO.FileAttributes]::Normal)
                [System.IO.File]::Replace($tmp, $path, [NullString]::Value)
            }} else {{
                [System.IO.File]::Move($tmp, $path)
            }}
            return
        }} catch {{
            Start-Sleep -Milliseconds 120
        }}
    }}
    if ([System.IO.File]::Exists($tmp)) {{
        [System.IO.File]::Copy($tmp, $path, $true)
        [System.IO.File]::Delete($tmp)
    }}
}}

function Format-WinArg([string]$a) {{
    if ($null -eq $a -or $a -eq '') {{ return '""' }}
    if ($a -notmatch '[\\s"]') {{ return $a }}
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    $bs = 0
    for ($i = 0; $i -lt $a.Length; $i++) {{
        $ch = $a[$i]
        if ($ch -eq '\\') {{
            $bs++
        }} elseif ($ch -eq '"') {{
            if ($bs -gt 0) {{ [void]$sb.Append('\\', $bs * 2); $bs = 0 }}
            [void]$sb.Append('\\"')
        }} else {{
            if ($bs -gt 0) {{ [void]$sb.Append('\\', $bs); $bs = 0 }}
            [void]$sb.Append($ch)
        }}
    }}
    if ($bs -gt 0) {{ [void]$sb.Append('\\', $bs * 2) }}
    [void]$sb.Append('"')
    return $sb.ToString()
}}

function Remove-DirTree([string]$dirPath) {{
    if (-not $dirPath -or -not [System.IO.Directory]::Exists($dirPath)) {{ return }}
    try {{
        foreach ($f in [System.IO.Directory]::GetFiles($dirPath, '*', [System.IO.SearchOption]::AllDirectories)) {{
            try {{ [System.IO.File]::SetAttributes($f, [System.IO.FileAttributes]::Normal) }} catch {{}}
        }}
        [System.IO.Directory]::Delete($dirPath, $true)
    }} catch {{}}
}}

$plan = $null
$backupDir = Join-Path ([System.IO.Path]::GetTempPath()) ('tg_upd_bak_' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
$writtenTargets = New-Object System.Collections.Generic.List[string]
$backedUp = New-Object System.Collections.Generic.List[object]
$swapOk = $false
$swapErr = ''

try {{
    $plan = [System.IO.File]::ReadAllText($PlanPath, $Utf8NoBom) | ConvertFrom-Json
    $parentPid = [int]$plan.parent_pid
    $appDir = [string]$plan.app_dir
    $filesDir = [string]$plan.files_dir
    Add-SwapLog "等待旧进程退出（PID=$parentPid）..."
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    $parentExited = $false
    while ([DateTime]::UtcNow -lt $deadline) {{
        $alive = Get-Process -Id $parentPid -ErrorAction SilentlyContinue
        if (-not $alive) {{ $parentExited = $true; break }}
        Start-Sleep -Milliseconds 200
    }}
    if (-not $parentExited) {{
        throw "等待旧进程（PID=$parentPid）退出超时（超过 45 秒），已中止覆盖并禁止启动重复实例"
    }}
    $appPrefix = $appDir.TrimEnd([char[]]@([char]92, [char]47)) + [char]92
    $waitChildDeadline = [DateTime]::UtcNow.AddSeconds(6)
    while ([DateTime]::UtcNow -lt $waitChildDeadline) {{
        $leftover = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {{
            try {{
                $_.Id -ne $PID -and $_.Id -ne $parentPid -and $_.Path -and $_.Path.StartsWith($appPrefix, [System.StringComparison]::OrdinalIgnoreCase) -and $_.ProcessName -match '^(telegram-checkin|python|pythonw|node|chromium|chrome|msedge|headless_shell)'
            }} catch {{ $false }}
        }})
        if ($leftover.Count -eq 0) {{ break }}
        Start-Sleep -Milliseconds 250
    }}
    $leftover = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {{
        try {{
            $_.Id -ne $PID -and $_.Id -ne $parentPid -and $_.Path -and $_.Path.StartsWith($appPrefix, [System.StringComparison]::OrdinalIgnoreCase) -and $_.ProcessName -match '^(telegram-checkin|python|pythonw|node|chromium|chrome|msedge|headless_shell)'
        }} catch {{ $false }}
    }})
    foreach ($lp in $leftover) {{
        try {{
            Add-SwapLog ("等待超时，清理残留同目录进程：" + $lp.ProcessName + " (PID=" + $lp.Id + ")")
            Stop-Process -Id $lp.Id -Force -ErrorAction SilentlyContinue
        }} catch {{}}
    }}
    if ($leftover.Count -gt 0) {{ Start-Sleep -Milliseconds 350 }} else {{ Start-Sleep -Milliseconds 250 }}

    [System.IO.Directory]::CreateDirectory($backupDir) | Out-Null
    $trashDir = Join-Path $appDir ('.upgrade_trash\\' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
    $files = @($plan.files)
    Add-SwapLog "开始替换 $($files.Count) 个更新文件至 $appDir"
    foreach ($rel in $files) {{
        if (-not $rel) {{ continue }}
        $parts = ([string]$rel) -split '/'
        $src = $filesDir
        $dst = $appDir
        $bak = $backupDir
        foreach ($pt in $parts) {{
            $src = Join-Path $src $pt
            $dst = Join-Path $dst $pt
            $bak = Join-Path $bak $pt
        }}
        $dstDir = [System.IO.Path]::GetDirectoryName($dst)
        if (-not [System.IO.Directory]::Exists($dstDir)) {{
            [System.IO.Directory]::CreateDirectory($dstDir) | Out-Null
        }}
        if ([System.IO.File]::Exists($dst)) {{
            $bakDir = [System.IO.Path]::GetDirectoryName($bak)
            if (-not [System.IO.Directory]::Exists($bakDir)) {{
                [System.IO.Directory]::CreateDirectory($bakDir) | Out-Null
            }}
            try {{ [System.IO.File]::SetAttributes($dst, [System.IO.FileAttributes]::Normal) }} catch {{}}
            [System.IO.File]::Copy($dst, $bak, $true)
            $backedUp.Add(@{{ dst = $dst; bak = $bak }}) | Out-Null
        }} else {{
            $writtenTargets.Add($dst) | Out-Null
        }}

        $tmpDest = Join-Path $dstDir ('.upd_' + [Guid]::NewGuid().ToString('N').Substring(0, 8) + '_' + [System.IO.Path]::GetFileName($dst))
        $replaced = $false
        $lastEx = $null
        $maxAttempts = if ($plan.max_attempts -and [int]$plan.max_attempts -gt 0) {{ [int]$plan.max_attempts }} else {{ 25 }}
        for ($attempt = 0; $attempt -lt $maxAttempts; $attempt++) {{
            try {{
                [System.IO.File]::Copy($src, $tmpDest, $true)
                if ([System.IO.File]::Exists($dst)) {{
                    [System.IO.File]::SetAttributes($dst, [System.IO.FileAttributes]::Normal)
                    [System.IO.File]::Replace($tmpDest, $dst, [NullString]::Value)
                }} else {{
                    [System.IO.File]::Move($tmpDest, $dst)
                }}
                $replaced = $true
                break
            }} catch {{
                $lastEx = $_.Exception
                if ([System.IO.File]::Exists($tmpDest)) {{
                    try {{ [System.IO.File]::Delete($tmpDest) }} catch {{}}
                }}
                if ($attempt -ge 2 -and [System.IO.File]::Exists($dst)) {{
                    $trashedNow = $null
                    try {{
                        [System.IO.Directory]::CreateDirectory($trashDir) | Out-Null
                        $trashedNow = Join-Path $trashDir ([Guid]::NewGuid().ToString('N').Substring(0, 6) + '_' + [System.IO.Path]::GetFileName($dst))
                        [System.IO.File]::Copy($src, $tmpDest, $true)
                        [System.IO.File]::SetAttributes($dst, [System.IO.FileAttributes]::Normal)
                        [System.IO.File]::Move($dst, $trashedNow)
                        [System.IO.File]::Move($tmpDest, $dst)
                        $replaced = $true
                        break
                    }} catch {{
                        $lastEx = $_.Exception
                        if ($trashedNow -and [System.IO.File]::Exists($trashedNow) -and -not [System.IO.File]::Exists($dst)) {{
                            try {{ [System.IO.File]::Move($trashedNow, $dst) }} catch {{}}
                        }}
                        if ([System.IO.File]::Exists($tmpDest)) {{
                            try {{ [System.IO.File]::Delete($tmpDest) }} catch {{}}
                        }}
                    }}
                }}
                Start-Sleep -Milliseconds ([Math]::Min(1000, 150 + $attempt * 60))
            }}
        }}
        if (-not $replaced) {{
            $detail = if ($lastEx) {{ $lastEx.Message }} else {{ '文件正被其他程序占用' }}
            throw "文件 $rel 被占用无法写入（$detail）"
        }}
    }}

    foreach ($obs in @($plan.obsolete)) {{
        if (-not $obs) {{ continue }}
        $stale = $appDir
        $obsBak = $backupDir
        foreach ($pt in (([string]$obs) -split '/')) {{
            $stale = Join-Path $stale $pt
            $obsBak = Join-Path $obsBak $pt
        }}
        if ([System.IO.File]::Exists($stale)) {{
            try {{
                $obsBakDir = [System.IO.Path]::GetDirectoryName($obsBak)
                if (-not [System.IO.Directory]::Exists($obsBakDir)) {{
                    [System.IO.Directory]::CreateDirectory($obsBakDir) | Out-Null
                }}
                [System.IO.File]::Copy($stale, $obsBak, $true)
                $backedUp.Add(@{{ dst = $stale; bak = $obsBak }}) | Out-Null
                [System.IO.File]::SetAttributes($stale, [System.IO.FileAttributes]::Normal)
                [System.IO.File]::Delete($stale)
            }} catch {{
                try {{
                    [System.IO.Directory]::CreateDirectory($trashDir) | Out-Null
                    $obsTrashed = Join-Path $trashDir ([Guid]::NewGuid().ToString('N').Substring(0, 6) + '_' + [System.IO.Path]::GetFileName($stale))
                    [System.IO.File]::Move($stale, $obsTrashed)
                }} catch {{}}
            }}
        }}
    }}

    if ($plan.target_version -and ($files -contains 'VERSION')) {{
        $verFile = Join-Path $appDir 'VERSION'
        if (-not [System.IO.File]::Exists($verFile)) {{
            throw "更新后缺少 VERSION 文件"
        }}
        $actualVer = ([System.IO.File]::ReadAllText($verFile, $Utf8NoBom)).Trim()
        $expectVer = ([string]$plan.target_version).Trim()
        if ($actualVer -ne $expectVer) {{
            throw "VERSION 文件校验不匹配（期望 $expectVer，实际 $actualVer）"
        }}
    }}

    $pipWarn = ''
    if ($plan.pip_cmd -and @($plan.pip_cmd).Count -ge 3) {{
        Add-SwapLog "检测到依赖变化，同步更新 Python 依赖..."
        try {{
            $pCmd = @($plan.pip_cmd)
            $pExe = [string]$pCmd[0]
            $pArgs = ($pCmd[1..($pCmd.Count - 1)] | ForEach-Object {{ Format-WinArg ([string]$_) }}) -join ' '
            $pipPsi = New-Object System.Diagnostics.ProcessStartInfo
            $pipPsi.FileName = $pExe
            $pipPsi.Arguments = $pArgs
            $pipPsi.WorkingDirectory = $appDir
            $pipPsi.UseShellExecute = $false
            $pipPsi.CreateNoWindow = $true
            $pipPsi.RedirectStandardOutput = $true
            $pipPsi.RedirectStandardError = $true
            foreach ($pk in @('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy')) {{
                try {{ $pipPsi.EnvironmentVariables.Remove($pk) }} catch {{}}
            }}
            $rawProxy = if ($plan.proxy_url) {{ ([string]$plan.proxy_url).Trim() }} else {{ '' }}
            if ($rawProxy -match '^https?://') {{
                $pipPsi.EnvironmentVariables['HTTP_PROXY'] = $rawProxy
                $pipPsi.EnvironmentVariables['HTTPS_PROXY'] = $rawProxy
            }} elseif ($rawProxy -match '^socks') {{
                $pipPsi.EnvironmentVariables['ALL_PROXY'] = $rawProxy
                $pipPsi.EnvironmentVariables['HTTPS_PROXY'] = $rawProxy
            }}
            $pipProc = [System.Diagnostics.Process]::Start($pipPsi)
            $outTask = $pipProc.StandardOutput.ReadToEndAsync()
            $errTask = $pipProc.StandardError.ReadToEndAsync()
            if ($pipProc -and -not $pipProc.WaitForExit(300000)) {{
                try {{ $pipProc.Kill() }} catch {{}}
                $pipWarn = "代码已升级，但 pip 依赖同步超时（超过 300 秒），请手动执行 pip install -r requirements.lock.txt"
                Add-SwapLog $pipWarn
            }} elseif ($pipProc -and $pipProc.ExitCode -ne 0) {{
                $errSnippet = ''
                try {{
                    $combined = ($outTask.GetAwaiter().GetResult() + "`n" + $errTask.GetAwaiter().GetResult()) -replace '([a-zA-Z0-9]+://)[^@\\s]+@', '$1***@'
                    $lines = @($combined -split '\\r?\\n' | Where-Object {{ $_.Trim() -ne '' }})
                    if ($lines.Count -gt 0) {{ $errSnippet = ' · ' + $lines[$lines.Count - 1].Substring(0, [Math]::Min(160, $lines[$lines.Count - 1].Length)) }}
                }} catch {{}}
                $pipWarn = "代码已升级，但 pip 依赖同步失败（退出码 $($pipProc.ExitCode)$errSnippet），请手动执行 pip install -r requirements.lock.txt"
                Add-SwapLog $pipWarn
            }}
        }} catch {{
            $pipExMsg = ($_.Exception.Message -replace '([a-zA-Z0-9]+://)[^@\\s]+@', '$1***@')
            $pipWarn = "代码已升级，但 pip 依赖同步启动异常（$pipExMsg），请手动执行 pip install -r requirements.lock.txt"
            Add-SwapLog $pipWarn
        }}
    }}

    $swapOk = $true
    Add-SwapLog "全部更新文件替换完成，写入状态..."
    try {{
        if ($pipWarn -and $plan.success_status) {{
            $plan.success_status | Add-Member -NotePropertyName 'last_error' -NotePropertyValue $pipWarn -Force
            $plan.success_status | Add-Member -NotePropertyName 'last_swap_result' -NotePropertyValue 'succeeded_with_warning' -Force
            $plan.success_status | Add-Member -NotePropertyName 'last_swap_error' -NotePropertyValue $pipWarn -Force
        }}
        $succJson = $plan.success_status | ConvertTo-Json -Depth 10
        Write-Utf8NoBom ([string]$plan.status_path) $succJson
    }} catch {{
        Add-SwapLog ("写入成功状态文件失败（文件替换已完成）：" + $_.Exception.Message)
    }}
    Remove-DirTree ([string]$plan.staging_dir)
    Remove-DirTree (Join-Path $appDir '.upgrade_trash')
}} catch {{
    $swapOk = $false
    $swapErr = $_.Exception.Message
    Add-SwapLog "替换失败，开始完整回滚：$swapErr"
    for ($i = $writtenTargets.Count - 1; $i -ge 0; $i--) {{
        $nf = $writtenTargets[$i]
        if ([System.IO.File]::Exists($nf)) {{
            try {{
                [System.IO.File]::SetAttributes($nf, [System.IO.FileAttributes]::Normal)
                [System.IO.File]::Delete($nf)
            }} catch {{}}
        }}
    }}
    $rbErrors = 0
    for ($i = $backedUp.Count - 1; $i -ge 0; $i--) {{
        $item = $backedUp[$i]
        $rbOk = $false
        for ($r = 0; $r -lt 5; $r++) {{
            try {{
                $rbParent = [System.IO.Path]::GetDirectoryName($item.dst)
                if ($rbParent -and -not [System.IO.Directory]::Exists($rbParent)) {{
                    [System.IO.Directory]::CreateDirectory($rbParent) | Out-Null
                }}
                if ([System.IO.File]::Exists($item.dst)) {{
                    [System.IO.File]::SetAttributes($item.dst, [System.IO.FileAttributes]::Normal)
                }}
                $rbTmp = Join-Path $rbParent (".rb_" + [guid]::NewGuid().ToString("N").Substring(0, 8) + "_" + [System.IO.Path]::GetFileName($item.dst))
                [System.IO.File]::Copy($item.bak, $rbTmp, $true)
                try {{
                    if ([System.IO.File]::Exists($item.dst)) {{
                        try {{
                            [System.IO.File]::Replace($rbTmp, $item.dst, [NullString]::Value)
                        }} catch {{
                            if (-not [System.IO.Directory]::Exists($trashDir)) {{
                                [System.IO.Directory]::CreateDirectory($trashDir) | Out-Null
                            }}
                            $rbTrash = Join-Path $trashDir ("rb_" + [guid]::NewGuid().ToString("N").Substring(0, 6) + "_" + [System.IO.Path]::GetFileName($item.dst))
                            [System.IO.File]::Move($item.dst, $rbTrash)
                            try {{
                                [System.IO.File]::Move($rbTmp, $item.dst)
                            }} catch {{
                                if ([System.IO.File]::Exists($rbTrash) -and -not [System.IO.File]::Exists($item.dst)) {{
                                    try {{ [System.IO.File]::Move($rbTrash, $item.dst) }} catch {{}}
                                }}
                                throw
                            }}
                        }}
                    }} else {{
                        [System.IO.File]::Move($rbTmp, $item.dst)
                    }}
                }} finally {{
                    if ([System.IO.File]::Exists($rbTmp)) {{
                        try {{ [System.IO.File]::Delete($rbTmp) }} catch {{}}
                    }}
                }}
                $rbOk = $true
                break
            }} catch {{
                Start-Sleep -Milliseconds 120
            }}
        }}
        if (-not $rbOk) {{
            $rbErrors++
            Add-SwapLog ("回滚恢复文件失败：" + $item.dst)
        }}
    }}
    if ($plan -and $plan.fail_status_base -and $plan.status_path) {{
        try {{
            $failObj = $plan.fail_status_base
            $rbNote = if ($rbErrors -gt 0) {{ "回滚中有 $rbErrors 个文件恢复异常" }} else {{ "已回滚保留原版本" }}
            $fullFailErr = "退出后替换文件失败（" + $rbNote + "）：" + $swapErr
            $failObj | Add-Member -NotePropertyName 'last_error' -NotePropertyValue $fullFailErr -Force
            $failObj | Add-Member -NotePropertyName 'last_swap_error' -NotePropertyValue $fullFailErr -Force
            $failJson = $failObj | ConvertTo-Json -Depth 10
            Write-Utf8NoBom ([string]$plan.status_path) $failJson
        }} catch {{}}
    }}
    if ($plan -and $plan.staging_dir) {{ Remove-DirTree ([string]$plan.staging_dir) }}
}} finally {{
    Remove-DirTree $backupDir
    if ($parentExited -and $ShouldRelaunch -and $plan -and $plan.relaunch_cmd -and @($plan.relaunch_cmd).Count -ge 1) {{
        try {{
            $cmdArr = @($plan.relaunch_cmd)
            $reExe = [string]$cmdArr[0]
            $reArgList = if ($cmdArr.Count -gt 1) {{ @($cmdArr[1..($cmdArr.Count - 1)] | ForEach-Object {{ [string]$_ }}) }} else {{ @() }}
            $startedProc = $null
            if ([bool]$plan.show_console) {{
                $envKeys = @([Environment]::GetEnvironmentVariables().Keys)
                foreach ($ek in $envKeys) {{
                    if ($ek -like '_MEIPASS*' -or $ek -like '_PYI_*') {{
                        [Environment]::SetEnvironmentVariable($ek, $null, 'Process')
                    }}
                }}
                $env:CHECKIN_RESTART_WAIT = '1'
                $env:CHECKIN_NO_BROWSER = '1'
                if ($reArgList.Count -gt 0) {{
                    $reArgStr = ($reArgList | ForEach-Object {{ Format-WinArg $_ }}) -join ' '
                    $startedProc = Start-Process -FilePath $reExe -ArgumentList $reArgStr -WorkingDirectory ([string]$plan.relaunch_cwd) -PassThru
                }} else {{
                    $startedProc = Start-Process -FilePath $reExe -WorkingDirectory ([string]$plan.relaunch_cwd) -PassThru
                }}
            }} else {{
                $psi = New-Object System.Diagnostics.ProcessStartInfo
                $psi.FileName = $reExe
                if ($reArgList.Count -gt 0) {{
                    $psi.Arguments = ($reArgList | ForEach-Object {{ Format-WinArg $_ }}) -join ' '
                }}
                $psi.WorkingDirectory = [string]$plan.relaunch_cwd
                $psi.UseShellExecute = $false
                $keys = @($psi.EnvironmentVariables.Keys)
                foreach ($k in $keys) {{
                    if ($k -like '_MEIPASS*' -or $k -like '_PYI_*') {{
                        $psi.EnvironmentVariables.Remove($k)
                    }}
                }}
                $psi.EnvironmentVariables['CHECKIN_RESTART_WAIT'] = '1'
                $psi.EnvironmentVariables['CHECKIN_NO_BROWSER'] = '1'
                $psi.CreateNoWindow = $true
                $startedProc = [System.Diagnostics.Process]::Start($psi)
            }}
            if ($startedProc) {{
                Add-SwapLog ("已拉起接替服务进程（PID=" + $startedProc.Id + "）")
                Start-Sleep -Milliseconds 1200
                if ($startedProc.HasExited -and $startedProc.ExitCode -ne 0) {{
                    Add-SwapLog ("警告：接替服务进程启动后迅速退出（退出码 " + $startedProc.ExitCode + "）")
                }}
            }}
        }} catch {{
            Add-SwapLog ("拉起接替服务进程失败：" + $_.Exception.Message)
        }}
    }}
    if ($plan -and $plan.log_path) {{
        try {{
            $logDir = [System.IO.Path]::GetDirectoryName([string]$plan.log_path)
            if ($logDir -and -not [System.IO.Directory]::Exists($logDir)) {{
                [System.IO.Directory]::CreateDirectory($logDir) | Out-Null
            }}
            [System.IO.File]::AppendAllLines([string]$plan.log_path, $LogLines, $Utf8NoBom)
        }} catch {{}}
    }}
    try {{
        if ($PSCommandPath -and [System.IO.File]::Exists($PSCommandPath)) {{
            [System.IO.File]::Delete($PSCommandPath)
        }}
    }} catch {{}}
}}
if (-not $swapOk) {{ exit 1 }}
"""


def _refresh_swap_plan_parent_pid(plan_path, parent_pid=None, *, relaunch=True):
    """Refresh parent_pid (and relaunch command/console settings when relaunching) in swap-plan.json."""
    p_path = Path(plan_path).resolve()
    try:
        plan_obj = json.loads(p_path.read_text(encoding="utf-8"))
        if isinstance(plan_obj, dict):
            target_pid = int(parent_pid) if parent_pid else os.getpid()
            plan_obj["parent_pid"] = target_pid
            if relaunch:
                if is_frozen_install():
                    plan_obj["relaunch_cmd"] = [str(Path(sys.executable).resolve()), *BOOT_ARGV[1:]]
                else:
                    plan_obj["relaunch_cmd"] = [sys.executable, str(BOOT_SCRIPT), *BOOT_ARGV[1:]]
                plan_obj["relaunch_cwd"] = str(app_root_dir())
                plan_obj["show_console"] = _has_visible_windows_console()
            atomic_write(p_path, json.dumps(plan_obj, ensure_ascii=False, indent=2))
            return target_pid
    except (OSError, ValueError, TypeError):
        pass
    return None


def spawn_deferred_swap_helper(plan_path, *, relaunch=True, parent_pid=None):
    """Spawn a detached OS helper outside app_dir that swaps files once this process exits."""
    if os.name != "nt":
        raise RuntimeError("延迟外部替换器仅用于 Windows 环境")
    p_path = Path(plan_path).resolve()
    if not p_path.is_file():
        raise FileNotFoundError(f"找不到更新替换计划：{p_path}")
    # 若更新包暂存后进程曾重启或跨进程接管，写回当前即将退出的真实 PID 与拉起命令，避免跳过 Wait-Process 或误拉起旧 CLI 参数
    _refresh_swap_plan_parent_pid(p_path, parent_pid=parent_pid, relaunch=relaunch)
    ps1_file = Path(tempfile.gettempdir()) / f"tg_upd_helper_{uuid.uuid4().hex[:10]}.ps1"
    ps1_file.write_text(_build_windows_swap_ps1(p_path, relaunch=relaunch), encoding="utf-8-sig")
    ps_candidates = [
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe",
        shutil.which("powershell.exe"),
        "powershell.exe",
    ]
    ps_exe = next((str(p) for p in ps_candidates if p and (str(p) == "powershell.exe" or Path(p).is_file())), "powershell.exe")
    cmd = [
        ps_exe,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(ps1_file),
    ]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_MEIPASS", "_PYI_"))}
    creationflags = (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    )
    proc = subprocess.Popen(
        cmd,
        cwd=tempfile.gettempdir(),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
    )
    return proc.pid


def cleanup_upgrade_trash(app_dir=None, *, base_dir=None, capture_keep_days=14):
    trash = Path(app_dir or app_root_dir()) / ".upgrade_trash"
    if trash.is_dir():
        _rmtree_force(trash)
    if base_dir is not None:
        logs_dir = Path(base_dir) / "logs"
        if logs_dir.is_dir() and not logs_dir.is_symlink() and capture_keep_days > 0:
            cutoff = time.time() - float(capture_keep_days) * 86400.0
            try:
                for item in logs_dir.glob("capture-*.json"):
                    if item.is_file() and not item.is_symlink() and item.stat().st_mtime < cutoff:
                        item.unlink(missing_ok=True)
            except OSError:
                pass


def apply_update(
    cfg=None,
    *,
    base_dir=None,
    app_dir=None,
    frozen_mode=None,
    target=None,
    repo=None,
    check_data=None,
    fetch_json=None,
    download_fn=None,
    pip_runner=None,
    _from_async=False,
):
    frozen = is_frozen_install() if frozen_mode is None else bool(frozen_mode)
    tgt = target or current_target()
    bdir = Path(base_dir or BASE_DIR)
    adir = Path(app_dir or app_root_dir()).resolve()
    downloader = download_fn or _default_download

    with FileLock(updater_lock_path(bdir), busy_message=UPDATER_BUSY_MESSAGE):
        if _from_async:
            if _CANCEL_EVENT.is_set():
                raise UpdateCancelledError("用户已取消更新下载")
        else:
            _CANCEL_EVENT.clear()
        _set_progress(
            "checking",
            "正在连接 GitHub 检查并核验新版本发布信息…",
            in_progress=True,
            percent=8,
            downloaded_bytes=0,
            total_bytes=0,
            speed_bps=0,
            eta_seconds=None,
            via="",
            cancellable=True,
            target_version="",
            error="",
        )
        try:
            if _CANCEL_EVENT.is_set():
                raise UpdateCancelledError("用户已取消检查更新")
            expected_mode = "portable" if frozen else "source"
            expected_repo = _resolve_repo(cfg, repo=repo)
            use_cached_check = isinstance(check_data, dict)
            if use_cached_check:
                c_mode = str(check_data.get("cached_mode") or check_data.get("mode") or "")
                c_tgt = str(check_data.get("cached_target") or check_data.get("target") or "")
                c_repo = str(check_data.get("cached_repo") or check_data.get("repo") or "")
                if (c_mode and c_mode != expected_mode) or (c_tgt and c_tgt != tgt) or (c_repo and c_repo != expected_repo):
                    use_cached_check = False
            info = dict(check_data) if use_cached_check else check_for_updates(
                cfg,
                base_dir=bdir,
                app_dir=adir,
                repo=repo,
                frozen_mode=frozen,
                target=tgt,
                fetch_json=fetch_json,
            )
            if _CANCEL_EVENT.is_set():
                raise UpdateCancelledError("用户已取消更新")
            if info.get("ok") is False:
                raise RuntimeError(info.get("last_error") or "检查更新失败")
        except UpdateCancelledError as c_err:
            _set_progress("cancelled", str(c_err), in_progress=False, cancellable=False, cancelling=False, speed_bps=0, eta_seconds=None, error="")
            return {"ok": True, "updated": False, "cancelled": True, "reason": "cancelled"}
        except Exception as chk_err:
            _set_progress("failed", f"检查新版本失败：{chk_err}", in_progress=False, cancellable=False, cancelling=False, speed_bps=0, eta_seconds=None, error=str(chk_err))
            raise
        cur_ver = current_version(app_dir=adir)
        latest_ver = str(info.get("latest_version") or cur_ver)
        if not info.get("update_available") or not is_newer_version(latest_ver, cur_ver):
            _set_progress("idle", "当前已是最新版本", in_progress=False, percent=100, cancellable=False, speed_bps=0, eta_seconds=None, target_version=cur_ver, error="")
            return {
                "ok": True,
                "updated": False,
                "reason": "up_to_date",
                "current_version": cur_ver,
                "latest_version": latest_ver,
                "restart_required": bool(info.get("restart_required")),
            }
        asset_url = str(info.get("asset_url") or "")
        sha_url = str(info.get("sha256_url") or "")
        default_ext = ".zip" if (not frozen or str(tgt).startswith("windows")) else ".tar.gz"
        asset_name = str(info.get("asset_name") or f"telegram-checkin-v{latest_ver}{default_ext}").strip()
        if (
            not asset_name
            or "/" in asset_name
            or "\\" in asset_name
            or ".." in asset_name
            or Path(asset_name).name != asset_name
            or any(ch in asset_name for ch in ("\r", "\n", "\t", "\x00"))
        ):
            msg_bad_name = f"安装包文件名无效（存在路径穿越风险）：{asset_name}"
            _set_progress("failed", msg_bad_name, in_progress=False, cancellable=False, target_version=latest_ver, error=msg_bad_name)
            raise ValueError(msg_bad_name)
        if not asset_url or not sha_url:
            msg_missing = f"新版本 v{latest_ver} 缺少安装包或 .sha256 校验文件，已拒绝升级"
            _set_progress("failed", msg_missing, in_progress=False, cancellable=False, target_version=latest_ver, error=msg_missing)
            raise RuntimeError(msg_missing)
        if not _is_dir_writable(adir):
            msg = (
                f"程序目录 {adir} 当前运行用户无写权限，无法原地更新；"
                f"请在服务器执行 sudo chown -R <服务用户> {adir} 授权，或使用管理员权限运行 --update"
            )
            prev_snap = read_update_status(base_dir=bdir, app_dir=adir)
            err_status = {**prev_snap, "last_error": msg, **_failure_backoff_fields(prev_snap, latest_ver)}
            _save_update_status(err_status, base_dir=bdir)
            _set_progress("failed", msg, in_progress=False, cancellable=False, target_version=latest_ver, error=msg)
            raise PermissionError(msg)

        req_before = _sha256_file(adir / "requirements.lock.txt") if (not frozen and (adir / "requirements.lock.txt").is_file()) else ""
        tmp_work = _make_staging_work_dir(bdir, "tg_update_")
        warning = ""
        deferred_swap = False
        swap_plan_path = ""
        chosen_proxy = None
        try:
            archive_file = tmp_work / asset_name
            sha_file = tmp_work / (asset_name + ".sha256")
            _set_progress(
                "downloading",
                f"正在探测最快网络通道并下载 v{latest_ver}（{asset_name}）…",
                in_progress=True,
                percent=15,
                downloaded_bytes=0,
                total_bytes=0,
                speed_bps=0,
                eta_seconds=None,
                via="",
                cancellable=True,
                target_version=latest_ver,
            )

            def _on_dl_progress(done_b, total_b, *, speed_bps=0, via=""):
                mb_done = done_b / (1024 * 1024)
                spd_txt = _format_speed(speed_bps)
                eta_sec = None
                if total_b > 0 and speed_bps > 0 and done_b < total_b:
                    eta_sec = max(1, int(round((total_b - done_b) / speed_bps)))
                via_tag = f"经{via}" if via else ""
                if total_b > 0:
                    mb_tot = total_b / (1024 * 1024)
                    ratio = min(1.0, done_b / total_b)
                    pct = 15 + int(round(ratio * 60))
                    spd_part = f" · {spd_txt}" if spd_txt else ""
                    txt = f"正在{via_tag}下载 v{latest_ver}（{mb_done:.1f} / {mb_tot:.1f} MB · {int(round(ratio * 100))}%{spd_part}）…"
                else:
                    pct = min(72, 15 + int(mb_done * 2))
                    spd_part = f" · {spd_txt}" if spd_txt else ""
                    txt = f"正在{via_tag}下载 v{latest_ver}（已下载 {mb_done:.1f} MB{spd_part}）…"
                _set_progress(
                    "downloading",
                    txt,
                    in_progress=True,
                    percent=pct,
                    downloaded_bytes=done_b,
                    total_bytes=total_b,
                    speed_bps=speed_bps,
                    eta_seconds=eta_sec,
                    via=via,
                    cancellable=True,
                    target_version=latest_ver,
                )

            if download_fn is None:
                chosen_proxy, _via_lbl = _default_download(
                    asset_url,
                    archive_file,
                    cfg,
                    on_progress=_on_dl_progress,
                    cancel_event=_CANCEL_EVENT,
                )
                _default_download(
                    sha_url,
                    sha_file,
                    cfg,
                    cancel_event=_CANCEL_EVENT,
                    preferred_proxy=chosen_proxy,
                )
            else:
                downloader(asset_url, archive_file, cfg)
                downloader(sha_url, sha_file, cfg)

            if _CANCEL_EVENT.is_set():
                raise UpdateCancelledError("用户已取消更新")

            _set_progress(
                "verifying",
                f"正在校验 v{latest_ver} SHA-256 签名与包内文件哈希清单…",
                in_progress=True,
                percent=80,
                speed_bps=0,
                eta_seconds=None,
                cancellable=True,
                target_version=latest_ver,
            )
            expected_sha = _parse_sha256_text(sha_file.read_text(encoding="utf-8-sig"))
            actual_sha = _sha256_file(archive_file)
            if actual_sha != expected_sha:
                raise ValueError(f"安装包 SHA-256 校验失败（预期 {expected_sha[:12]}…，实际 {actual_sha[:12]}…）")

            extract_dir = tmp_work / "extracted"
            _safe_extract_archive(archive_file, extract_dir)
            staging_root, verified_files, manifest_name = _locate_staging_root(
                extract_dir, latest_ver, frozen_mode=frozen, target=tgt
            )
            with _PROGRESS_LOCK:
                if _CANCEL_EVENT.is_set():
                    raise UpdateCancelledError("用户已取消更新")
                _set_progress(
                    "installing",
                    f"正在安装 v{latest_ver}（保留全部账号会话与配置）…",
                    in_progress=True,
                    percent=90,
                    cancellable=False,
                    cancelling=False,
                    target_version=latest_ver,
                )

            req_after_file = verified_files.get("requirements.lock.txt") if not frozen else None
            req_changed = bool(req_after_file and _sha256_file(req_after_file) != req_before)
            must_defer = os.name == "nt" and adir == Path(app_root_dir()).resolve() and (frozen or req_changed)
            if not must_defer:
                try:
                    _install_staging_files(staging_root, verified_files, manifest_name, adir, base_dir=bdir)
                except PermissionError as perm_err:
                    if os.name == "nt":
                        log.info("[自动更新] 目标文件当前被占用（%s），自动切换为退出后安全替换模式", perm_err)
                        must_defer = True
                    else:
                        raise

            if must_defer:
                _set_progress(
                    "swapping",
                    f"目标文件正在运行，已备妥 v{latest_ver} 替换包，等待服务退出后自动替换…",
                    in_progress=True,
                    percent=95,
                    cancellable=False,
                    target_version=latest_ver,
                )
                pip_proxy = _resolve_pip_proxy_url(chosen_proxy, cfg=cfg) if req_changed else chosen_proxy
                swap_plan_path = str(
                    _stage_deferred_swap(
                        verified_files,
                        manifest_name,
                        bdir=bdir,
                        adir=adir,
                        cur_ver=cur_ver,
                        latest_ver=latest_ver,
                        info=info,
                        frozen=frozen,
                        req_changed=req_changed,
                        proxy_url=pip_proxy,
                    )
                )
                deferred_swap = True
            elif not frozen and req_changed and (adir / "requirements.lock.txt").is_file():
                _set_progress("dependencies", "正在同步更新 Python 依赖库…", in_progress=True, percent=95, cancellable=False, target_version=latest_ver)
                cmd = [sys.executable, "-m", "pip", "install", "--no-input", "--disable-pip-version-check", "-r", str(adir / "requirements.lock.txt")]
                pip_env = dict(os.environ)
                pip_proxy = _resolve_pip_proxy_url(chosen_proxy, cfg=cfg)
                if pip_proxy:
                    for old_pk in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
                        pip_env.pop(old_pk, None)
                    psch = urllib.parse.urlsplit(pip_proxy).scheme.lower()
                    if psch in ("http", "https"):
                        pip_env["HTTP_PROXY"] = pip_proxy
                        pip_env["HTTPS_PROXY"] = pip_proxy
                        pip_env["http_proxy"] = pip_proxy
                        pip_env["https_proxy"] = pip_proxy
                    elif psch.startswith("socks"):
                        pip_env["ALL_PROXY"] = pip_proxy
                        pip_env["HTTPS_PROXY"] = pip_proxy
                        pip_env["all_proxy"] = pip_proxy
                        pip_env["https_proxy"] = pip_proxy
                try:
                    if pip_runner is not None:
                        pip_runner(cmd)
                    else:
                        subprocess.run(
                            cmd,
                            cwd=str(adir),
                            env=pip_env,
                            check=True,
                            timeout=300,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,
                            text=True,
                        )
                except Exception as pip_exc:
                    out_tail = ""
                    raw_out = getattr(pip_exc, "output", None)
                    if isinstance(raw_out, str) and raw_out.strip():
                        out_tail = " · " + _sanitize_pip_text(raw_out.strip().splitlines()[-1][:160])
                    warning = f"代码已升级，但依赖同步失败（{_sanitize_pip_text(pip_exc)}{out_tail}），请手动执行 pip install -r requirements.lock.txt"
                    log.warning("[自动更新] %s", warning)
        except UpdateCancelledError as c_err:
            _set_progress("cancelled", str(c_err), in_progress=False, cancellable=False, cancelling=False, speed_bps=0, eta_seconds=None, error="")
            return {"ok": True, "updated": False, "cancelled": True, "reason": "cancelled"}
        except Exception as err:
            prev_snap = read_update_status(base_dir=bdir, app_dir=adir)
            err_status = {
                **prev_snap,
                "last_error": str(err),
                **_failure_backoff_fields(prev_snap, latest_ver),
            }
            _save_update_status(err_status, base_dir=bdir)
            _set_progress("failed", f"更新未完成：{err}", in_progress=False, cancellable=False, cancelling=False, speed_bps=0, eta_seconds=None, target_version=latest_ver, error=str(err))
            raise
        finally:
            _rmtree_force(tmp_work)

        now_iso = _utc_now_iso()
        cur_pid = os.getpid()
        prev_for_backoff = read_update_status(base_dir=bdir, app_dir=adir) if deferred_swap else {}
        new_status = {
            **info,
            "ok": True,
            "current_version": cur_ver if deferred_swap else latest_ver,
            "latest_version": latest_ver,
            "update_available": False,
            "applied_version": latest_ver,
            "applied_at": now_iso,
            "applied_pid": cur_pid,
            "restart_required": True,
            "deferred_swap": deferred_swap,
            "swap_plan_path": swap_plan_path,
            "last_error": warning,
            "last_swap_result": "" if deferred_swap else ("succeeded_with_warning" if warning else "succeeded"),
            "last_swap_from": "" if deferred_swap else cur_ver,
            "last_swap_to": "" if deferred_swap else latest_ver,
            "last_swap_at": "" if deferred_swap else now_iso,
            "last_swap_error": "" if deferred_swap else warning,
            "failed_version": str(prev_for_backoff.get("failed_version") or "") if deferred_swap else "",
            "consecutive_failures": int(prev_for_backoff.get("consecutive_failures") or 0) if deferred_swap else 0,
            "next_retry_at": str(prev_for_backoff.get("next_retry_at") or "") if deferred_swap else "",
        }
        _save_update_status(new_status, base_dir=bdir)
        if deferred_swap and _from_async:
            _set_progress(
                "swapping",
                f"已校验 v{latest_ver}，即将退出并由独立更新器完成文件替换…",
                in_progress=True,
                percent=96,
                cancellable=False,
                speed_bps=0,
                eta_seconds=0,
                target_version=latest_ver,
                error="",
            )
        else:
            done_txt = (
                f"已校验 v{latest_ver}，即将退出并自动替换运行文件…"
                if deferred_swap
                else f"已安装 v{latest_ver}，即将重启启用新版本"
            )
            _set_progress(
                "completed",
                done_txt,
                in_progress=False,
                percent=100,
                cancellable=False,
                speed_bps=0,
                eta_seconds=0,
                target_version=latest_ver,
                error="",
            )
        return {
            "ok": True,
            "updated": True,
            "current_version": cur_ver if deferred_swap else latest_ver,
            "applied_version": latest_ver,
            "applied_pid": cur_pid,
            "restart_required": True,
            "deferred_swap": deferred_swap,
            "swap_plan_path": swap_plan_path,
            "warning": warning,
            "running_under_systemd": is_systemd_managed(),
            "can_self_restart": True,
        }


def _has_visible_windows_console():
    if os.name != "nt" or os.environ.get("CHECKIN_BACKGROUND_DAEMON", "").strip() == "1":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32.GetConsoleWindow.restype = wintypes.HWND
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return False
        return bool(user32.IsWindowVisible(hwnd))
    except Exception:
        return False


def spawn_replacement_process(*, extra_env=None):
    """Spawn a clean replacement process after locks/ports release; preserves console visibility on Windows."""
    if is_frozen_install():
        cmd = [str(Path(sys.executable).resolve()), *BOOT_ARGV[1:]]
    else:
        cmd = [sys.executable, str(BOOT_SCRIPT), *BOOT_ARGV[1:]]
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("_MEIPASS", "_PYI_"))
    }
    env["CHECKIN_RESTART_WAIT"] = "1"
    env["CHECKIN_NO_BROWSER"] = "1"
    if extra_env:
        env.update(extra_env)
    popen_kw = {
        "cwd": str(app_root_dir()),
        "env": env,
        "close_fds": True,
    }
    if os.name == "nt":
        if _has_visible_windows_console():
            popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kw["stdin"] = subprocess.DEVNULL
            popen_kw["stdout"] = subprocess.DEVNULL
            popen_kw["stderr"] = subprocess.DEVNULL
            popen_kw["creationflags"] = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            )
    else:
        popen_kw["stdin"] = subprocess.DEVNULL
        popen_kw["stdout"] = subprocess.DEVNULL
        popen_kw["stderr"] = subprocess.DEVNULL
        popen_kw["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kw)
    return proc.pid


def start_async_update(cfg=None, *, base_dir=None, app_dir=None, on_complete=None):
    """Run apply_update in a background worker thread so reverse-proxied cloud Web UIs never hit 504 timeout."""
    bdir = Path(base_dir or BASE_DIR)
    with _PROGRESS_LOCK:
        if _PROGRESS.get("in_progress") or is_updater_locked(bdir):
            snap_prog = dict(_PROGRESS)
            if not snap_prog.get("in_progress"):
                snap_prog.update(
                    in_progress=True,
                    phase="downloading",
                    phase_text="自动更新正在后台执行中，请稍候…",
                    percent=max(15, int(snap_prog.get("percent") or 15)),
                )
            return {"ok": True, "started": False, "already_running": True, "progress": snap_prog}
        _CANCEL_EVENT.clear()
        run_token = uuid.uuid4().hex
        _PROGRESS["_run_token"] = run_token
        _set_progress(
            "checking",
            "正在准备下载并校验新版本…",
            in_progress=True,
            percent=5,
            downloaded_bytes=0,
            total_bytes=0,
            speed_bps=0,
            eta_seconds=None,
            via="",
            cancellable=True,
            error="",
        )

    def _worker():
        try:
            res = apply_update(cfg, base_dir=base_dir, app_dir=app_dir, _from_async=True)
            try:
                if callable(on_complete):
                    on_complete(res)
            except Exception:
                log.exception("[自动更新] 执行升级后回调异常")
            finally:
                with _PROGRESS_LOCK:
                    if _PROGRESS.get("in_progress") and _PROGRESS.get("phase") == "swapping":
                        ver = str(res.get("applied_version") or _PROGRESS.get("target_version") or "")
                        _set_progress(
                            "completed",
                            f"已校验 v{ver}，请重启启用新版本",
                            in_progress=False,
                            percent=100,
                            cancellable=False,
                            speed_bps=0,
                            eta_seconds=0,
                            target_version=ver,
                            error="",
                        )
        except UpdateCancelledError as c_err:
            _set_progress("cancelled", str(c_err), in_progress=False, cancellable=False, cancelling=False, speed_bps=0, eta_seconds=None, error="")
            return
        except Exception as exc:
            if UPDATER_BUSY_MESSAGE in str(exc):
                log.info("[自动更新] 已有另一更新流程正在执行，本次异步请求自动合并等待")
                with _PROGRESS_LOCK:
                    if (
                        _PROGRESS.get("_run_token") == run_token
                        and _PROGRESS.get("in_progress")
                        and _PROGRESS.get("phase") == "checking"
                        and _PROGRESS.get("percent", 0) <= 10
                    ):
                        _PROGRESS["in_progress"] = False
                        _PROGRESS["phase"] = "idle"
                        _PROGRESS["phase_text"] = ""
                        _PROGRESS["cancellable"] = False
                return
            log.warning("[自动更新] 后台升级任务失败：%s", exc)
            _set_progress("failed", f"更新失败：{exc}", in_progress=False, cancellable=False, cancelling=False, speed_bps=0, eta_seconds=None, error=str(exc))

    threading.Thread(target=_worker, name="async-updater", daemon=True).start()
    return {"ok": True, "started": True, "progress": get_update_progress()}


class AutoUpdateScheduler:
    """后台定时检查与安全无人值守应用升级调度器。"""

    def __init__(
        self,
        read_cfg_fn,
        is_busy_fn,
        *,
        is_imminent_fn=None,
        on_restart_requested=None,
        base_dir=None,
        app_dir=None,
        sleep_fn=asyncio.sleep,
        check_fn=None,
        apply_fn=None,
    ):
        self.read_cfg_fn = read_cfg_fn
        self.is_busy_fn = is_busy_fn
        self.is_imminent_fn = is_imminent_fn
        self.on_restart_requested = on_restart_requested
        self.base_dir = base_dir or BASE_DIR
        self.app_dir = app_dir or app_root_dir()
        self.sleep_fn = sleep_fn
        self.check_fn = check_fn or check_for_updates
        self.apply_fn = apply_fn or apply_update
        self._stop = asyncio.Event()
        self._last_maint_ts = 0.0

    def stop(self):
        self._stop.set()

    def _safe_cfg(self):
        try:
            cfg = self.read_cfg_fn()
            return cfg if isinstance(cfg, dict) else {}
        except (Exception, SystemExit):
            return {}

    def _is_schedule_imminent(self, cfg, buffer_seconds=900):
        if callable(self.is_imminent_fn):
            try:
                return bool(self.is_imminent_fn(cfg))
            except Exception:
                return False
        try:
            from core import scheduler
            desc = scheduler.describe(cfg)
            next_iso = desc.get("next_run") if isinstance(desc, dict) else None
            next_dt = _parse_iso(next_iso)
            if next_dt is not None:
                rem = (next_dt.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds()
                if -60 <= rem <= buffer_seconds:
                    return True
        except Exception:
            pass
        try:
            from core import messager
            tasks = messager.load_tasks(cfg, base_dir=self.base_dir)
            if tasks:
                msg_state = {}
                ms_path = Path(self.base_dir) / "data" / "messager-state.json"
                if ms_path.is_file():
                    try:
                        loaded = json.loads(ms_path.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            msg_state = loaded
                    except (OSError, ValueError):
                        msg_state = {}
                now_utc = datetime.now(timezone.utc)
                for r in messager.compute_upcoming_reservations(tasks, msg_state, cfg=cfg):
                    if not isinstance(r, dict) or r.get("expired"):
                        continue
                    if r.get("active_now"):
                        return True
                    for field in ("trigger_at", "start_at"):
                        dt_val = _parse_iso(r.get(field))
                        if dt_val is not None:
                            rem = (dt_val.astimezone(timezone.utc) - now_utc).total_seconds()
                            if -60 <= rem <= buffer_seconds:
                                return True
        except Exception:
            pass
        return False

    async def tick(self, *, force_check=False, allow_apply=True):
        now_m = time.monotonic()
        if self._last_maint_ts <= 0 or (now_m - self._last_maint_ts) >= 43200:
            self._last_maint_ts = now_m
            await asyncio.to_thread(cleanup_upgrade_trash, self.app_dir, base_dir=self.base_dir)

        cfg = self._safe_cfg()
        au = cfg.get("auto_update") if isinstance(cfg.get("auto_update"), dict) else {}
        if not au.get("enabled"):
            return {"skipped": True, "reason": "disabled"}

        with _PROGRESS_LOCK:
            if _PROGRESS.get("in_progress"):
                return {"skipped": True, "reason": "in_progress"}
        if is_updater_locked(self.base_dir):
            return {"skipped": True, "reason": "updater_locked"}

        try:
            raw_hours = int(au.get("check_interval_hours") or 24)
        except (TypeError, ValueError):
            raw_hours = 24
        hours = max(1, min(168, raw_hours))
        snap = read_update_status(base_dir=self.base_dir, app_dir=self.app_dir)
        if (
            allow_apply
            and snap.get("restart_required")
            and bool(au.get("apply_automatically"))
            and not self.is_busy_fn()
            and not self._is_schedule_imminent(cfg)
            and self.on_restart_requested
        ):
            plan_p = str(snap.get("swap_plan_path") or "").strip()
            ready_deferred = bool(snap.get("deferred_swap") and plan_p and Path(plan_p).is_file())
            if snap.get("applied_pid") == os.getpid() or ready_deferred:
                log.info("[自动更新] 当前已空闲且无临近调度，继续完成此前已安装的 v%s 重启生效", snap.get("applied_version", ""))
                pending_res = {
                    "ok": True,
                    "updated": True,
                    "applied_version": snap.get("applied_version", ""),
                    "restart_required": True,
                    "deferred_swap": bool(snap.get("deferred_swap")),
                    "swap_plan_path": plan_p,
                }
                cb_res = self.on_restart_requested(pending_res)
                if asyncio.iscoroutine(cb_res):
                    await cb_res
                return pending_res

        last_dt = _parse_iso(snap.get("checked_at"))
        expected_repo = _resolve_repo(cfg)
        cache_mismatch = bool(
            (snap.get("cached_mode") and snap.get("cached_mode") != snap.get("mode"))
            or (snap.get("cached_target") and snap.get("cached_target") != snap.get("target"))
            or (snap.get("cached_repo") and snap.get("cached_repo") != expected_repo)
            or (snap.get("update_available") and (not snap.get("asset_url") or not snap.get("sha256_url")))
        )
        due = force_check or cache_mismatch or last_dt is None or (datetime.now(timezone.utc) - last_dt).total_seconds() >= hours * 3600
        if due:
            snap = await asyncio.to_thread(self.check_fn, cfg, base_dir=self.base_dir, app_dir=self.app_dir)

        if (
            allow_apply
            and snap.get("ok") is not False
            and snap.get("update_available")
            and not snap.get("restart_required")
            and bool(au.get("apply_automatically"))
            and snap.get("asset_url")
            and snap.get("sha256_url")
            and not self.is_busy_fn()
            and not self._is_schedule_imminent(cfg)
            and not is_updater_locked(self.base_dir)
        ):
            if snap.get("app_writable") is False:
                log.warning("[自动更新] 程序目录 %s 无写权限，自动安装已跳过", snap.get("app_dir", ""))
                return {"ok": True, "updated": False, "skipped": True, "reason": "not_writable"}
            fails = int(snap.get("consecutive_failures") or 0)
            failed_ver = str(snap.get("failed_version") or "")
            target_ver = str(snap.get("latest_version") or "")
            if failed_ver and failed_ver == target_ver and fails > 0:
                retry_dt = _parse_iso(snap.get("next_retry_at"))
                if retry_dt is not None and retry_dt > datetime.now(timezone.utc):
                    return {"ok": True, "updated": False, "skipped": True, "reason": "failure_backoff"}
                if retry_dt is None and fails >= 3:
                    return {"ok": True, "updated": False, "skipped": True, "reason": "failure_backoff"}
            try:
                res = await asyncio.to_thread(
                    self.apply_fn,
                    cfg,
                    base_dir=self.base_dir,
                    app_dir=self.app_dir,
                    check_data=snap,
                )
            except RuntimeError as lock_err:
                if UPDATER_BUSY_MESSAGE in str(lock_err) or "正在被其他进程使用" in str(lock_err):
                    log.info("[自动更新] 更新锁正忙，本轮后台自动安装自动顺延")
                    return {"skipped": True, "reason": "updater_locked"}
                raise
            if res.get("updated") and res.get("restart_required") and self.on_restart_requested:
                cur_cfg = self._safe_cfg() or cfg
                if self.is_busy_fn() or self._is_schedule_imminent(cur_cfg):
                    log.info("[自动更新] 新版本 v%s 已就绪，因当前有任务运行或临近调度，已顺延重启至下次空闲时段", res.get("applied_version", ""))
                else:
                    cb_res = self.on_restart_requested(res)
                    if asyncio.iscoroutine(cb_res):
                        await cb_res
            return res
        return {"ok": True, "updated": False, "update_available": bool(snap.get("update_available"))}

    async def run(self, poll_seconds=300, *, startup_grace_seconds=45):
        cleanup_upgrade_trash(self.app_dir, base_dir=self.base_dir)
        boot_ts = time.monotonic()
        first_pass = True
        while not self._stop.is_set():
            in_grace = startup_grace_seconds > 0 and (time.monotonic() - boot_ts) < startup_grace_seconds
            try:
                await self.tick(allow_apply=not in_grace)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("[自动更新] 后台检查/更新异常：%s", exc)
            wait_sec = min(poll_seconds, max(5.0, startup_grace_seconds - (time.monotonic() - boot_ts) + 1.0)) if (first_pass and in_grace) else poll_seconds
            first_pass = False
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=wait_sec)
            except asyncio.TimeoutError:
                continue
