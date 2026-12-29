"""Conservative cleanup. Preview by default; never traverse profiles or user data."""
import argparse
import json
import os
import re
import shutil
import stat
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.locks import FileLock

EXCLUDED = {'.git', '.venv', '.audit-venv', '.audit-browsers', 'node_modules', 'data', 'history', 'images'}
TEST_TEMP_PREFIXES = ('regression-', 'draft-test-', 'gui-fixture-', 'round-', 'scope-')


def candidates(root=ROOT, current=None):
    root = root.resolve()
    current = current or time.time()
    items = []
    build_dir = root / 'build'
    has_managed_build = (build_dir / '.telegram-checkin-build').is_file() and not build_dir.is_symlink()
    for folder, directories, _ in os.walk(root, followlinks=False):
        folder_path = Path(folder)
        directories[:] = [
            d for d in directories
            if d not in EXCLUDED
            and not (folder_path / d).is_symlink()
            and not (has_managed_build and folder_path == root and d == 'build')
        ]
        if '__pycache__' in directories:
            items.append((folder_path / '__pycache__', 'Python 缓存'))
            directories.remove('__pycache__')
        for cache in ('.pytest_cache', '.ruff_cache'):
            if cache in directories:
                items.append((folder_path / cache, '开发工具缓存'))
                directories.remove(cache)
    for path in (root/'logs').glob('*'):
        if path.is_symlink() or not path.is_file():
            continue
        is_old_log = (
            (path.name.startswith('capture-') and path.suffix == '.json')
            or path.name.startswith(('checkin.log.', 'gui.log.'))
            or path.name == 'gui.log'
        )
        if is_old_log and current - path.stat().st_mtime > 30 * 86400:
            items.append((path, '超过 30 天的诊断日志'))
    for path in (root/'audit').iterdir() if (root/'audit').exists() else []:
        if path.is_symlink() or not path.is_dir():
            continue
        age = current - path.stat().st_mtime
        if path.name.startswith(('live-review-', 'real-run-')):
            if age > 14*86400:
                items.append((path, '超过 14 天的审计临时目录'))
            elif path.name.startswith('live-review-') and not (path/'events.jsonl').exists():
                items.append((path, '未启动任务的重复审计快照'))
        elif path.name.startswith(TEST_TEMP_PREFIXES):
            if age > 14*86400 or (age > 3600 and not any(path.iterdir())):
                items.append((path, '超过 14 天或已废弃的空测试临时目录'))
    # Preserve the running audit entry and reusable visual review helpers.
    for path in (root/'audit').glob('*.py'):
        if path.is_symlink() or not path.is_file():
            continue
        if path.name not in {'live_review_gui.py','review_gui_live.py','refined-ui-capture.py'}:
            items.append((path, '已完成审计的一次性辅助脚本；保留审计结果'))
    if has_managed_build:
        items.append((build_dir, '已识别的独立程序构建中间文件'))
    # Current artifacts are temporary: publishing removes them after remote verification.
    version=(root/'VERSION').read_text(encoding='utf-8-sig').strip() if (root/'VERSION').is_file() else None
    for path in (root/'dist').glob('telegram-checkin-v*'):
        match=re.fullmatch(r'telegram-checkin-v(\d+\.\d+\.\d+)(?:-(?:windows|linux|macos)-(?:x64|arm64))?\.(?:zip|tar\.gz)(?:\.sha256)?',path.name)
        if not path.is_symlink() and path.is_file() and match and version and match[1]!=version:
            items.append((path, '仅保留当前版本的源码和多平台发行包'))
    return items


def checked_target(root, path):
    root, target = root.resolve(), path.resolve()
    if target == root or not target.is_relative_to(root) or path.is_symlink():
        raise ValueError('清理目标不在允许的项目范围内')
    relative = target.relative_to(root)
    if any(part in EXCLUDED for part in relative.parts):
        raise ValueError('禁止清理配置、运行依赖或用户数据目录')
    return target


def _handle_remove_readonly(func, path, exc):
    add_mode = stat.S_IWRITE | stat.S_IREAD | (stat.S_IEXEC if os.path.isdir(path) else 0)
    try:
        os.chmod(path, os.stat(path).st_mode | add_mode)
    except OSError:
        os.chmod(path, add_mode)
    func(path)


def apply(items, root=ROOT):
    for path, _ in items:
        target = checked_target(root, path)
        if target.is_dir():
            if sys.version_info >= (3, 12):
                shutil.rmtree(target, onexc=_handle_remove_readonly)
            else:
                shutil.rmtree(target, onerror=_handle_remove_readonly)
        elif target.exists():
            try:
                target.unlink()
            except PermissionError:
                os.chmod(target, stat.S_IWRITE)
                target.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    locks_dir = ROOT / 'data' / 'locks'
    lock = FileLock(locks_dir / 'round.lock')
    upd_lock = FileLock(locks_dir / 'updater.lock')
    extra_locks = []
    try:
        lock.acquire()
    except RuntimeError:
        lock = None
        if args.apply:
            raise RuntimeError('当前有签到或清理任务正在运行，请等待结束后再执行清理')
    if args.apply and locks_dir.is_dir():
        for lp in sorted(locks_dir.glob('*.lock')):
            if lp.name in ('round.lock', 'updater.lock') or not lp.is_file():
                continue
            el = FileLock(lp)
            try:
                el.acquire()
                extra_locks.append(el)
            except RuntimeError:
                for held in reversed(extra_locks):
                    held.release()
                if lock is not None:
                    lock.release()
                raise RuntimeError(f'当前有服务、账号会话或状态写入任务正在运行（{lp.name}），请等待结束后再执行清理')
    try:
        try:
            upd_lock.acquire()
        except RuntimeError:
            upd_lock = None
            if args.apply:
                raise RuntimeError('当前正在执行自动更新，请等待更新完成后再执行清理')
        items = candidates()
        print(json.dumps({'apply': args.apply, 'items': [{'path':str(p.relative_to(ROOT)), 'reason':reason} for p,reason in items]}, ensure_ascii=False, indent=2))
        if args.apply:
            apply(items)
    finally:
        for held in reversed(extra_locks):
            held.release()
        if upd_lock is not None:
            upd_lock.release()
        if lock is not None:
            lock.release()


if __name__ == '__main__':
    main()
