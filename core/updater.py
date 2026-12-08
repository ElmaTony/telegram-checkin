"""Safe update checker and atomic in-place updater for cloud & source deployments."""

import asyncio
import hashlib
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
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

from core.locks import FileLock
from core.paths import BASE_DIR, RESOURCE_DIR
from core.storage import atomic_write

log = logging.getLogger("updater")

DEFAULT_REPO_URL = "https://github.com/ElmaTony/telegram-checkin"
GITHUB_API_TIMEOUT = 15
DOWNLOAD_TIMEOUT = 180

# 无论更新包清单如何声明，绝不允许覆盖或清理以下用户数据/环境根目录
USER_PROTECTED_ROOTS = {
    "config.yaml",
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


BOOT_VERSION = current_version()

_PROGRESS_LOCK = threading.RLock()
_PROGRESS = {
    "in_progress": False,
    "phase": "idle",
    "phase_text": "",
    "percent": 0,
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "target_version": "",
    "error": "",
    "updated_at": "",
}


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
    target_version=None,
    error=None,
):
    with _PROGRESS_LOCK:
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
        if target_version is not None:
            _PROGRESS["target_version"] = str(target_version or "")
        if error is not None:
            _PROGRESS["error"] = str(error or "")
        _PROGRESS["updated_at"] = _utc_now_iso()
        return dict(_PROGRESS)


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


def _is_protected_rel(rel_posix):
    norm = rel_posix.replace("\\", "/").lstrip("/")
    if not norm:
        return True
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    first = parts[0]
    if first in USER_PROTECTED_ROOTS or first.startswith("state.json"):
        return True
    if norm.endswith(".lock"):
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


def read_update_status(base_dir=None, app_dir=None):
    adir = Path(app_dir).resolve() if app_dir else app_root_dir()
    cur_ver = current_version(app_dir=adir)
    path = update_status_path(base_dir)
    data = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    applied_ver = str(data.get("applied_version") or "")
    applied_pid = data.get("applied_pid")
    restart_req = bool(data.get("restart_required"))
    is_real_install = app_dir is None or Path(app_dir).resolve() == app_root_dir()
    if applied_ver:
        if is_real_install:
            if BOOT_VERSION == applied_ver:
                restart_req = False
        elif applied_pid != os.getpid() and cur_ver == applied_ver:
            restart_req = False
    latest_ver = str(data.get("latest_version") or cur_ver)
    update_avail = bool(data.get("update_available") and is_newer_version(latest_ver, cur_ver))
    prog = get_update_progress()
    return {
        "current_version": cur_ver,
        "latest_version": latest_ver,
        "update_available": update_avail,
        "mode": "portable" if is_frozen_install() else "source",
        "target": current_target(),
        "asset_name": str(data.get("asset_name") or ""),
        "asset_url": str(data.get("asset_url") or ""),
        "sha256_url": str(data.get("sha256_url") or ""),
        "release_url": str(data.get("release_url") or ""),
        "published_at": str(data.get("published_at") or ""),
        "notes": str(data.get("notes") or ""),
        "checked_at": str(data.get("checked_at") or ""),
        "last_error": str(data.get("last_error") or ""),
        "applied_version": applied_ver,
        "applied_at": str(data.get("applied_at") or ""),
        "applied_pid": applied_pid,
        "restart_required": restart_req,
        "running_under_systemd": bool(os.environ.get("INVOCATION_ID", "").strip()),
        "can_self_restart": True,
        "app_writable": _is_dir_writable(adir),
        "app_dir": str(adir),
        "progress": prog,
    }


def _save_update_status(payload, base_dir=None):
    path = update_status_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _proxy_url_from_cfg(cfg):
    if not isinstance(cfg, dict):
        return None
    try:
        from web_engine import resolve_proxy

        proxy = resolve_proxy(cfg)
    except Exception:
        proxy = None
    if not isinstance(proxy, dict):
        return None
    server = str(proxy.get("server") or "").strip()
    if not server:
        return None
    if proxy.get("username") or proxy.get("password"):
        parsed = urllib.parse.urlsplit(server)
        user = urllib.parse.quote(str(proxy.get("username") or ""), safe="")
        pwd = urllib.parse.quote(str(proxy.get("password") or ""), safe="")
        netloc = f"{user}:{pwd}@{parsed.hostname}"
        if parsed.port:
            netloc += f":{parsed.port}"
        server = urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
    return server


def _http_open(url, cfg=None, *, timeout=GITHUB_API_TIMEOUT, headers=None):
    req_headers = {"User-Agent": f"telegram-checkin/{current_version()}"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        return direct_opener.open(req, timeout=timeout)
    except (urllib.error.URLError, TimeoutError, OSError) as direct_err:
        proxy_url = _proxy_url_from_cfg(cfg)
        if proxy_url and urllib.parse.urlsplit(proxy_url).scheme in ("http", "https"):
            proxy_opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            )
            return proxy_opener.open(urllib.request.Request(url, headers=req_headers), timeout=timeout)
        raise direct_err


def _default_fetch_json(url, cfg=None):
    with _http_open(
        url,
        cfg=cfg,
        timeout=GITHUB_API_TIMEOUT,
        headers={"Accept": "application/vnd.github+json"},
    ) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _default_download(url, dest_path, cfg=None, *, on_progress=None):
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _http_open(url, cfg=cfg, timeout=DOWNLOAD_TIMEOUT) as resp, open(dest, "wb") as fh:
        total = 0
        try:
            cl = resp.headers.get("Content-Length") if hasattr(resp, "headers") and resp.headers else None
            total = int(cl) if cl and str(cl).isdigit() else 0
        except Exception:
            total = 0
        downloaded = 0
        last_report = 0.0
        if on_progress is not None:
            on_progress(0, total)
        while True:
            chunk = resp.read(1024 * 64)
            if not chunk:
                break
            fh.write(chunk)
            downloaded += len(chunk)
            if on_progress is not None:
                now_m = time.monotonic()
                if now_m - last_report >= 0.2 or (total > 0 and downloaded >= total):
                    last_report = now_m
                    on_progress(downloaded, total)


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


def check_for_updates(cfg=None, *, base_dir=None, app_dir=None, repo=None, frozen_mode=None, target=None, fetch_json=None):
    frozen = is_frozen_install() if frozen_mode is None else bool(frozen_mode)
    tgt = target or current_target()
    cur_ver = current_version(app_dir=app_dir)
    prev = read_update_status(base_dir=base_dir, app_dir=app_dir)
    repo_slug = _resolve_repo(cfg, repo=repo)
    api_url = f"https://api.github.com/repos/{repo_slug}/releases/latest"
    fetcher = fetch_json or _default_fetch_json
    try:
        release = fetcher(api_url, cfg)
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
        status = {
            **prev,
            "ok": True,
            "current_version": cur_ver,
            "latest_version": latest_ver,
            "update_available": update_avail,
            "mode": "portable" if frozen else "source",
            "target": tgt,
            "asset_name": asset_name,
            "asset_url": asset_url,
            "sha256_url": sha_url,
            "release_url": str(release.get("html_url") or ""),
            "published_at": str(release.get("published_at") or ""),
            "notes": str(release.get("body") or "")[:4000],
            "checked_at": _utc_now_iso(),
            "last_error": "",
        }
        if update_avail and (not asset_url or not sha_url):
            status["last_error"] = f"新版本 v{latest_ver} 尚未上传当前平台/模式的完整校验包（{asset_name}）"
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


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 128)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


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
                with zf.open(info, "r") as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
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
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise ValueError(f"无法读取压缩包文件：{member.name}")
                with extracted, open(target, "wb") as dst:
                    shutil.copyfileobj(extracted, dst)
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


def _install_staging_files(staging_root, verified_files, manifest_name, app_dir):
    app_root = Path(app_dir).resolve()
    trash_dir = app_root / ".upgrade_trash" / uuid.uuid4().hex[:8]
    backup_dir = Path(tempfile.mkdtemp(prefix="tg_upd_bak_"))
    old_keys = _read_existing_manifest_keys(app_root, manifest_name)
    written_targets = []
    backed_up = []

    try:
        for rel_posix, src_file in sorted(verified_files.items()):
            if _is_protected_rel(rel_posix):
                continue
            dest_file = app_root.joinpath(*rel_posix.split("/")).resolve()
            if dest_file != app_root and app_root not in dest_file.parents:
                raise ValueError(f"安装路径越界：{rel_posix}")
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            if dest_file.is_file():
                bak_file = backup_dir.joinpath(*rel_posix.split("/"))
                bak_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest_file, bak_file)
                backed_up.append((dest_file, bak_file))
            else:
                written_targets.append(dest_file)

            tmp_dest = dest_file.parent / f".upd_{uuid.uuid4().hex[:8]}_{dest_file.name}"
            shutil.copy2(src_file, tmp_dest)
            replaced = False
            last_perm_err = None
            for attempt in range(5 if os.name == "nt" else 1):
                try:
                    os.replace(tmp_dest, dest_file)
                    replaced = True
                    break
                except PermissionError as perm_err:
                    last_perm_err = perm_err
                    if attempt < (4 if os.name == "nt" else 0):
                        time.sleep(0.15)
            if not replaced:
                trash_dir.mkdir(parents=True, exist_ok=True)
                trashed = trash_dir / f"{uuid.uuid4().hex[:6]}_{dest_file.name}"
                try:
                    os.replace(dest_file, trashed)
                    os.replace(tmp_dest, dest_file)
                except PermissionError:
                    if tmp_dest.is_file():
                        try:
                            tmp_dest.unlink()
                        except OSError:
                            pass
                    if last_perm_err is not None:
                        raise last_perm_err
                    raise
            if os.name != "nt" and rel_posix in ("telegram-checkin", "app.py", "checkin.py", "deploy/install-cloud.sh"):
                try:
                    os.chmod(dest_file, os.stat(dest_file).st_mode | 0o755)
                except OSError:
                    pass

        obsolete = old_keys - set(verified_files.keys()) - {manifest_name}
        for rel_posix in sorted(obsolete):
            if _is_protected_rel(rel_posix):
                continue
            stale = app_root.joinpath(*rel_posix.split("/")).resolve()
            if app_root in stale.parents and stale.is_file():
                try:
                    stale.unlink()
                except OSError:
                    pass
    except Exception:
        for new_file in reversed(written_targets):
            try:
                if new_file.is_file():
                    new_file.unlink()
            except OSError:
                pass
        for orig_file, bak_file in reversed(backed_up):
            try:
                tmp_bak = orig_file.parent / f".rb_{uuid.uuid4().hex[:8]}_{orig_file.name}"
                shutil.copy2(bak_file, tmp_bak)
                try:
                    os.replace(tmp_bak, orig_file)
                except PermissionError:
                    trash_dir.mkdir(parents=True, exist_ok=True)
                    os.replace(orig_file, trash_dir / f"rb_{uuid.uuid4().hex[:6]}_{orig_file.name}")
                    os.replace(tmp_bak, orig_file)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(backup_dir, ignore_errors=True)


def cleanup_upgrade_trash(app_dir=None, *, base_dir=None, capture_keep_days=14):
    trash = Path(app_dir or app_root_dir()) / ".upgrade_trash"
    if trash.is_dir():
        shutil.rmtree(trash, ignore_errors=True)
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
):
    frozen = is_frozen_install() if frozen_mode is None else bool(frozen_mode)
    tgt = target or current_target()
    bdir = Path(base_dir or BASE_DIR)
    adir = Path(app_dir or app_root_dir()).resolve()
    downloader = download_fn or _default_download

    with FileLock(updater_lock_path(bdir), busy_message=UPDATER_BUSY_MESSAGE):
        _set_progress(
            "checking",
            "正在连接 GitHub 检查并核验新版本发布信息…",
            in_progress=True,
            percent=8,
            downloaded_bytes=0,
            total_bytes=0,
            target_version="",
            error="",
        )
        try:
            info = dict(check_data) if isinstance(check_data, dict) else check_for_updates(
                cfg,
                base_dir=bdir,
                app_dir=adir,
                repo=repo,
                frozen_mode=frozen,
                target=tgt,
                fetch_json=fetch_json,
            )
        except Exception as chk_err:
            _set_progress("failed", f"检查新版本失败：{chk_err}", in_progress=False, error=str(chk_err))
            raise
        cur_ver = current_version(app_dir=adir)
        latest_ver = str(info.get("latest_version") or cur_ver)
        if not info.get("update_available") or not is_newer_version(latest_ver, cur_ver):
            _set_progress("idle", "当前已是最新版本", in_progress=False, percent=100, target_version=cur_ver, error="")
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
        asset_name = str(info.get("asset_name") or f"telegram-checkin-v{latest_ver}{default_ext}")
        if not asset_url or not sha_url:
            msg_missing = f"新版本 v{latest_ver} 缺少安装包或 .sha256 校验文件，已拒绝升级"
            _set_progress("failed", msg_missing, in_progress=False, target_version=latest_ver, error=msg_missing)
            raise RuntimeError(msg_missing)
        if not _is_dir_writable(adir):
            msg = (
                f"程序目录 {adir} 当前运行用户无写权限，无法原地更新；"
                f"请在服务器执行 sudo chown -R <服务用户> {adir} 授权，或使用管理员权限运行 --update"
            )
            err_status = {**read_update_status(base_dir=bdir, app_dir=adir), "last_error": msg}
            _save_update_status(err_status, base_dir=bdir)
            _set_progress("failed", msg, in_progress=False, target_version=latest_ver, error=msg)
            raise PermissionError(msg)

        req_before = _sha256_file(adir / "requirements.lock.txt") if (not frozen and (adir / "requirements.lock.txt").is_file()) else ""
        tmp_work = Path(tempfile.mkdtemp(prefix="tg_update_"))
        warning = ""
        try:
            archive_file = tmp_work / asset_name
            sha_file = tmp_work / (asset_name + ".sha256")
            _set_progress(
                "downloading",
                f"正在下载更新包 v{latest_ver}（{asset_name}）…",
                in_progress=True,
                percent=15,
                downloaded_bytes=0,
                total_bytes=0,
                target_version=latest_ver,
            )

            def _on_dl_progress(done_b, total_b):
                mb_done = done_b / (1024 * 1024)
                if total_b > 0:
                    mb_tot = total_b / (1024 * 1024)
                    ratio = min(1.0, done_b / total_b)
                    pct = 15 + int(round(ratio * 60))
                    txt = f"正在下载 v{latest_ver}（{mb_done:.1f} / {mb_tot:.1f} MB · {int(round(ratio * 100))}%）…"
                else:
                    pct = min(72, 15 + int(mb_done * 2))
                    txt = f"正在下载 v{latest_ver}（已下载 {mb_done:.1f} MB）…"
                _set_progress(
                    "downloading",
                    txt,
                    in_progress=True,
                    percent=pct,
                    downloaded_bytes=done_b,
                    total_bytes=total_b,
                    target_version=latest_ver,
                )

            if download_fn is None:
                _default_download(asset_url, archive_file, cfg, on_progress=_on_dl_progress)
                _default_download(sha_url, sha_file, cfg)
            else:
                downloader(asset_url, archive_file, cfg)
                downloader(sha_url, sha_file, cfg)

            _set_progress("verifying", f"正在校验 v{latest_ver} SHA-256 签名与包内文件哈希清单…", in_progress=True, percent=80, target_version=latest_ver)
            expected_sha = _parse_sha256_text(sha_file.read_text(encoding="utf-8"))
            actual_sha = _sha256_file(archive_file)
            if actual_sha != expected_sha:
                raise ValueError(f"安装包 SHA-256 校验失败（预期 {expected_sha[:12]}…，实际 {actual_sha[:12]}…）")
            extract_dir = tmp_work / "extracted"
            _safe_extract_archive(archive_file, extract_dir)
            staging_root, verified_files, manifest_name = _locate_staging_root(
                extract_dir, latest_ver, frozen_mode=frozen, target=tgt
            )
            _set_progress("installing", f"正在原子安装 v{latest_ver}（保留全部账号会话与配置）…", in_progress=True, percent=90, target_version=latest_ver)
            _install_staging_files(staging_root, verified_files, manifest_name, adir)

            if not frozen and (adir / "requirements.lock.txt").is_file():
                req_after = _sha256_file(adir / "requirements.lock.txt")
                if req_after != req_before:
                    _set_progress("dependencies", "正在同步更新 Python 依赖库…", in_progress=True, percent=95, target_version=latest_ver)
                    cmd = [sys.executable, "-m", "pip", "install", "-r", str(adir / "requirements.lock.txt")]
                    try:
                        if pip_runner is not None:
                            pip_runner(cmd)
                        else:
                            subprocess.run(cmd, cwd=str(adir), check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    except Exception as pip_exc:
                        warning = f"代码已升级，但依赖同步失败（{pip_exc}），请手动执行 pip install -r requirements.lock.txt"
                        log.warning("[自动更新] %s", warning)
        except Exception as err:
            err_status = {
                **read_update_status(base_dir=bdir, app_dir=adir),
                "last_error": str(err),
            }
            _save_update_status(err_status, base_dir=bdir)
            _set_progress("failed", f"更新未完成：{err}", in_progress=False, target_version=latest_ver, error=str(err))
            raise
        finally:
            shutil.rmtree(tmp_work, ignore_errors=True)

        now_iso = _utc_now_iso()
        cur_pid = os.getpid()
        new_status = {
            **info,
            "ok": True,
            "current_version": latest_ver,
            "latest_version": latest_ver,
            "update_available": False,
            "applied_version": latest_ver,
            "applied_at": now_iso,
            "applied_pid": cur_pid,
            "restart_required": True,
            "last_error": warning,
        }
        _save_update_status(new_status, base_dir=bdir)
        _set_progress("completed", f"已安装 v{latest_ver}，即将重启启用新版本", in_progress=False, percent=100, target_version=latest_ver, error="")
        return {
            "ok": True,
            "updated": True,
            "current_version": latest_ver,
            "applied_version": latest_ver,
            "applied_pid": cur_pid,
            "restart_required": True,
            "warning": warning,
            "running_under_systemd": bool(os.environ.get("INVOCATION_ID", "").strip()),
            "can_self_restart": True,
        }


def _has_visible_windows_console():
    if os.name != "nt" or os.environ.get("CHECKIN_BACKGROUND_DAEMON", "").strip() == "1":
        return False
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if not hwnd:
            return False
        return bool(ctypes.windll.user32.IsWindowVisible(hwnd))
    except Exception:
        return False


def spawn_replacement_process(*, extra_env=None):
    """Spawn a clean replacement process after locks/ports release; preserves console visibility on Windows."""
    if is_frozen_install():
        cmd = [str(Path(sys.executable).resolve()), *sys.argv[1:]]
    else:
        script = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else (app_root_dir() / "app.py")
        cmd = [sys.executable, str(script), *sys.argv[1:]]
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
        _set_progress(
            "checking",
            "正在准备下载并校验新版本…",
            in_progress=True,
            percent=5,
            downloaded_bytes=0,
            total_bytes=0,
            error="",
        )

    def _worker():
        try:
            res = apply_update(cfg, base_dir=base_dir, app_dir=app_dir)
            if callable(on_complete):
                try:
                    on_complete(res)
                except Exception:
                    log.exception("[自动更新] 执行升级后回调异常")
        except Exception as exc:
            if UPDATER_BUSY_MESSAGE in str(exc):
                log.info("[自动更新] 已有另一更新流程正在执行，本次异步请求自动合并等待")
                return
            log.warning("[自动更新] 后台升级任务失败：%s", exc)
            _set_progress("failed", f"更新失败：{exc}", in_progress=False, error=str(exc))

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

        hours = max(1, min(168, int(au.get("check_interval_hours") or 24)))
        snap = read_update_status(base_dir=self.base_dir, app_dir=self.app_dir)
        last_dt = _parse_iso(snap.get("checked_at"))
        due = force_check or last_dt is None or (datetime.now(timezone.utc) - last_dt).total_seconds() >= hours * 3600
        if due:
            snap = await asyncio.to_thread(self.check_fn, cfg, base_dir=self.base_dir, app_dir=self.app_dir)

        if (
            allow_apply
            and snap.get("update_available")
            and not snap.get("restart_required")
            and bool(au.get("apply_automatically"))
            and snap.get("asset_url")
            and snap.get("sha256_url")
            and not self.is_busy_fn()
            and not self._is_schedule_imminent(cfg)
            and not is_updater_locked(self.base_dir)
        ):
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
