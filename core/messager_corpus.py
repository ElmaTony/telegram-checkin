"""本地私有语料库与多 TXT 语料文件存储管理（由 core.messager 门面导出以保持兼容）。"""
import copy
import json
import re
import threading
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from . import BASE_DIR as CORE_BASE_DIR
from .config import clean_title
from .locks import FileLock
from .storage import atomic_write

LOCAL_CORPUS_FILE = 'local-corpus.json'
CORPUS_TXT_DIR_NAME = 'corpus_txt'
MAX_MESSAGE_LENGTH = 500
MAX_CORPUS_FILE_LINES = 100000
MAX_CORPUS_FILE_BYTES = 16 * 1024 * 1024
MAX_CORPUS_FILES = 100
CORPUS_FILE_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{2,40}$')
_CORPUS_INDEX_LOCK = threading.RLock()

# 轻量只读缓存（基于文件 mtime_ns + size，限制容量避免测试临时目录占用内存）
_CACHE_LOCK = threading.RLock()
_MAX_CACHE_ENTRIES = 8
_LOCAL_CORPUS_CACHE = OrderedDict()
_CORPUS_INDEX_CACHE = OrderedDict()
_CORPUS_STAT_CACHE = OrderedDict()


def _safe_int(value, fallback):
    try:
        if isinstance(value, bool):
            return fallback
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _root_dir(base_dir=None):
    return Path(base_dir) if base_dir is not None else CORE_BASE_DIR


def _cache_get(cache, key, sig):
    with _CACHE_LOCK:
        entry = cache.get(key)
        if entry is not None and entry[0] == sig:
            cache.move_to_end(key)
            return entry[1]
    return None


def _cache_set(cache, key, sig, value):
    with _CACHE_LOCK:
        cache[key] = (sig, value)
        cache.move_to_end(key)
        while len(cache) > _MAX_CACHE_ENTRIES:
            cache.popitem(last=False)


def _cache_invalidate(cache, key):
    with _CACHE_LOCK:
        cache.pop(key, None)


def _file_sig(path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def invalidate_corpus_caches():
    with _CACHE_LOCK:
        _LOCAL_CORPUS_CACHE.clear()
        _CORPUS_INDEX_CACHE.clear()
        _CORPUS_STAT_CACHE.clear()


def _corpus_file_lock(base_dir=None):
    lock_path = _root_dir(base_dir) / 'data' / 'locks' / 'messager-corpus.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    return FileLock(lock_path, busy_message='语料库正在被其他进程写入，请稍后重试')


def load_local_corpus(base_dir=None, *, local_corpus_file=None, max_msg_len=None):
    """Load optional private categorized corpus from local data/local-corpus.json with mtime/size cache."""
    empty = {'available': False, 'count': 0, 'categories': {}}
    eff_file = local_corpus_file or LOCAL_CORPUS_FILE
    eff_max_len = MAX_MESSAGE_LENGTH if max_msg_len is None else int(max_msg_len)
    path = _root_dir(base_dir) / 'data' / eff_file
    if not path.is_file() or path.is_symlink():
        return empty
    sig = _file_sig(path)
    cache_key = (str(path.resolve()), eff_max_len)
    if sig is not None:
        cached = _cache_get(_LOCAL_CORPUS_CACHE, cache_key, sig)
        if cached is not None:
            return copy.deepcopy(cached)
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return empty
    raw_cats = payload.get('categories') if isinstance(payload, dict) else None
    if not isinstance(raw_cats, dict):
        return empty
    clean_cats = {}
    unique_lines = set()
    for cat_key, raw_blocks in raw_cats.items():
        key = str(cat_key or '').strip().lower()
        if not key or not isinstance(raw_blocks, list):
            continue
        blocks = []
        for item in raw_blocks:
            if isinstance(item, list):
                lines = [
                    line.strip()
                    for line in item
                    if isinstance(line, str) and line.strip() and len(line.strip()) <= eff_max_len
                ]
                if lines:
                    blocks.append(lines)
                    unique_lines.update(lines)
            elif isinstance(item, str):
                line = item.strip()
                if line and len(line) <= eff_max_len:
                    blocks.append([line])
                    unique_lines.add(line)
        if blocks:
            clean_cats[key] = blocks
    count = len(unique_lines)
    if count <= 0:
        if sig is not None:
            _cache_set(_LOCAL_CORPUS_CACHE, cache_key, sig, empty)
        return empty
    result = {'available': True, 'count': count, 'categories': clean_cats}
    if sig is not None:
        _cache_set(_LOCAL_CORPUS_CACHE, cache_key, sig, result)
    return copy.deepcopy(result)


def _corpus_txt_dir(base_dir=None):
    return _root_dir(base_dir) / 'data' / CORPUS_TXT_DIR_NAME


def _corpus_index_path(base_dir=None):
    return _corpus_txt_dir(base_dir) / '_index.json'


def _corpus_file_path(file_id, base_dir=None):
    fid = str(file_id or '').strip()
    if not CORPUS_FILE_ID_RE.fullmatch(fid):
        raise ValueError('语料 TXT 文件标识无效')
    cdir = _corpus_txt_dir(base_dir)
    if cdir.is_symlink():
        raise ValueError('语料库目录不能是符号链接')
    target = cdir / f'{fid}.txt'
    if target.is_symlink():
        raise ValueError('语料 TXT 文件不能是符号链接')
    resolved_dir = cdir.resolve()
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(resolved_dir):
        raise ValueError('非法的语料 TXT 路径')
    return target


def _decode_txt_bytes(raw_bytes):
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ValueError('文件内容必须是字节流')
    data = bytes(raw_bytes)
    if data.startswith((b'\xff\xfe\x00\x00', b'\x00\x00\xfe\xff')):
        try:
            return data.decode('utf-32')
        except UnicodeDecodeError:
            pass
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        try:
            return data.decode('utf-16')
        except UnicodeDecodeError:
            pass
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        pass
    try:
        return data.decode('gb18030')
    except UnicodeDecodeError:
        return data.decode('utf-8', errors='replace')


def _load_corpus_index_locked(base_dir=None, *, use_cache=True):
    idx_path = _corpus_index_path(base_dir)
    if not idx_path.is_file() or idx_path.is_symlink():
        return []
    sig = _file_sig(idx_path)
    cache_key = str(idx_path.resolve())
    if use_cache and sig is not None:
        cached = _cache_get(_CORPUS_INDEX_CACHE, cache_key, sig)
        if cached is not None:
            # 确认索引中的文件仍存在（避免外部手动删除 txt 文件时返回过期条目）
            if all(_corpus_file_is_present(it['id'], base_dir=base_dir) for it in cached):
                return cached
    try:
        data = json.loads(idx_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    raw_items = data.get('files') if isinstance(data, dict) else data
    if not isinstance(raw_items, list):
        return []
    valid = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        fid = str(item.get('id') or '').strip()
        if not CORPUS_FILE_ID_RE.fullmatch(fid):
            continue
        try:
            fp = _corpus_file_path(fid, base_dir=base_dir)
        except ValueError:
            continue
        if not fp.is_file() or fp.is_symlink():
            continue
        valid.append({
            'id': fid,
            'name': str(item.get('name') or fid)[:60],
            'filename': str(item.get('filename') or f'{fid}.txt')[:80],
            'line_count': max(0, _safe_int(item.get('line_count'), 0)),
            'unique_count': max(0, _safe_int(item.get('unique_count'), 0)),
            'size': max(0, _safe_int(item.get('size'), 0)),
            'updated_at': str(item.get('updated_at') or ''),
            'preview': [str(p)[:120] for p in (item.get('preview') or []) if isinstance(p, str)][:8],
        })
    valid.sort(key=lambda x: x.get('updated_at') or '', reverse=True)
    if sig is not None:
        _cache_set(_CORPUS_INDEX_CACHE, cache_key, sig, valid)
    return valid


def _corpus_file_is_present(fid, base_dir=None):
    try:
        fp = _corpus_file_path(fid, base_dir=base_dir)
        return fp.is_file() and not fp.is_symlink()
    except ValueError:
        return False


def _save_corpus_index_locked(items, base_dir=None):
    cdir = _corpus_txt_dir(base_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    idx_path = _corpus_index_path(base_dir)
    atomic_write(idx_path, json.dumps({'files': items}, ensure_ascii=False, indent=2))
    _cache_invalidate(_CORPUS_INDEX_CACHE, str(idx_path.resolve()))


def list_corpus_files(base_dir=None):
    """Return sorted metadata entries for locally saved corpus TXT files."""
    with _CORPUS_INDEX_LOCK:
        return copy.deepcopy(_load_corpus_index_locked(base_dir=base_dir))


def save_corpus_txt_file(
    filename,
    raw_bytes,
    *,
    name=None,
    base_dir=None,
    max_bytes=None,
    max_lines=None,
    max_files=None,
    max_msg_len=None,
):
    """Parse, validate (up to 100k lines / 16 MB), and persist a reusable corpus TXT file."""
    eff_max_bytes = MAX_CORPUS_FILE_BYTES if max_bytes is None else int(max_bytes)
    eff_max_lines = MAX_CORPUS_FILE_LINES if max_lines is None else int(max_lines)
    eff_max_files = MAX_CORPUS_FILES if max_files is None else int(max_files)
    eff_max_len = MAX_MESSAGE_LENGTH if max_msg_len is None else int(max_msg_len)
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ValueError('文件内容必须是字节流')
    if len(raw_bytes) > eff_max_bytes:
        raise ValueError('单个语料 TXT 文件大小不能超过 16 MB')
    text = _decode_txt_bytes(raw_bytes)
    if '\x00' in text:
        raise ValueError('所选 TXT 文件包含非法空字节或无法识别的编码，请保存为 UTF-8 或 UTF-16 纯文本后重试')
    cleaned = []
    skipped_too_long = 0
    for raw_line in text.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        if len(s) > eff_max_len:
            skipped_too_long += 1
            continue
        cleaned.append(s)
    if not cleaned:
        if skipped_too_long > 0:
            raise ValueError(f'所选 TXT 文件所有非空行均超过 {eff_max_len} 字限制（共跳过 {skipped_too_long} 条）')
        raise ValueError('所选 TXT 文件没有有效的非空发言行')
    if len(cleaned) > eff_max_lines:
        raise ValueError(f'单份语料 TXT 最多支持 {eff_max_lines} 条有效发言（当前 {len(cleaned)} 条）')

    stem = Path(str(filename or '语料库.txt')).stem
    orig_filename = Path(str(filename or 'corpus.txt')).name[:80] or 'corpus.txt'
    display_name = clean_title(str(name or stem))[:60] or clean_title(stem)[:60] or '未命名语料'
    file_id = 'cf_' + uuid.uuid4().hex[:12]
    encoded = '\n'.join(cleaned).encode('utf-8')
    unique_count = len(dict.fromkeys(cleaned))
    entry = {
        'id': file_id,
        'name': display_name,
        'filename': orig_filename,
        'line_count': len(cleaned),
        'unique_count': unique_count,
        'size': len(encoded),
        'updated_at': datetime.now().isoformat(timespec='seconds'),
        'preview': [line[:120] for line in cleaned[:8]],
    }
    with _CORPUS_INDEX_LOCK:
        flock = _corpus_file_lock(base_dir).acquire(timeout=5.0)
        try:
            items = list(_load_corpus_index_locked(base_dir=base_dir, use_cache=False))
            if len(items) >= eff_max_files:
                raise ValueError(f'本地语料库最多保存 {eff_max_files} 份 TXT，请先删除不再使用的旧语料')
            cdir = _corpus_txt_dir(base_dir)
            cdir.mkdir(parents=True, exist_ok=True)
            fp = _corpus_file_path(file_id, base_dir=base_dir)
            atomic_write(fp, encoded)
            items.insert(0, entry)
            try:
                _save_corpus_index_locked(items, base_dir=base_dir)
            except BaseException:
                try:
                    fp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        finally:
            flock.release()
    return {'entry': copy.deepcopy(entry), 'skipped_too_long': skipped_too_long}


def stat_corpus_txt_file(file_id, base_dir=None, *, max_msg_len=None):
    """Lightweight mtime/size-cached line count check for a stored corpus TXT file without loading all lines."""
    eff_max_len = MAX_MESSAGE_LENGTH if max_msg_len is None else int(max_msg_len)
    fp = _corpus_file_path(file_id, base_dir=base_dir)
    if not fp.is_file() or fp.is_symlink():
        raise ValueError('找不到指定的本地语料 TXT 文件，可能已被删除')
    try:
        st = fp.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError as err:
        raise ValueError('找不到指定的本地语料 TXT 文件，可能已被删除') from err
    cache_key = (str(fp.resolve()), eff_max_len)
    cached = _cache_get(_CORPUS_STAT_CACHE, cache_key, sig)
    if cached is not None:
        return cached
    count = 0
    with fp.open('r', encoding='utf-8', errors='replace') as fh:
        for raw_line in fh:
            s = raw_line.strip()
            if not s or len(s) > eff_max_len:
                continue
            count += 1
    _cache_set(_CORPUS_STAT_CACHE, cache_key, sig, count)
    return count


def read_corpus_txt_lines(file_id, base_dir=None, *, limit=None, max_msg_len=None):
    """Read cleaned non-empty lines from a locally saved corpus TXT file."""
    eff_max_len = MAX_MESSAGE_LENGTH if max_msg_len is None else int(max_msg_len)
    fp = _corpus_file_path(file_id, base_dir=base_dir)
    if not fp.is_file() or fp.is_symlink():
        raise ValueError('找不到指定的本地语料 TXT 文件，可能已被删除')
    lines = []
    cap = max(1, int(limit)) if limit is not None else None
    with fp.open('r', encoding='utf-8', errors='replace') as fh:
        for raw_line in fh:
            s = raw_line.strip()
            if not s or len(s) > eff_max_len:
                continue
            lines.append(s)
            if cap is not None and len(lines) >= cap:
                break
    return lines


def rename_corpus_txt_file(file_id, new_name, base_dir=None):
    """Rename a stored corpus TXT file in the index."""
    clean_name = clean_title(str(new_name or ''))[:60]
    if not clean_name:
        raise ValueError('请输入有效的语料名称')
    _corpus_file_path(file_id, base_dir=base_dir)
    with _CORPUS_INDEX_LOCK:
        flock = _corpus_file_lock(base_dir).acquire(timeout=5.0)
        try:
            items = copy.deepcopy(_load_corpus_index_locked(base_dir=base_dir, use_cache=False))
            target = next((it for it in items if it.get('id') == file_id), None)
            if target is None:
                raise ValueError('找不到指定的本地语料 TXT 文件')
            target['name'] = clean_name
            target['updated_at'] = datetime.now().isoformat(timespec='seconds')
            _save_corpus_index_locked(items, base_dir=base_dir)
            return copy.deepcopy(target)
        finally:
            flock.release()


def delete_corpus_txt_file(file_id, base_dir=None):
    """Delete a stored corpus TXT file and remove it from the index."""
    fp = _corpus_file_path(file_id, base_dir=base_dir)
    with _CORPUS_INDEX_LOCK:
        flock = _corpus_file_lock(base_dir).acquire(timeout=5.0)
        try:
            items = list(_load_corpus_index_locked(base_dir=base_dir, use_cache=False))
            new_items = [it for it in items if it.get('id') != file_id]
            if len(new_items) == len(items) and not fp.exists():
                raise ValueError('找不到指定的本地语料 TXT 文件')
            _save_corpus_index_locked(new_items, base_dir=base_dir)
            if fp.is_file():
                try:
                    fp.unlink()
                except OSError:
                    pass
            resolved_fp = str(fp.resolve())
            with _CACHE_LOCK:
                for ck in [k for k in _CORPUS_STAT_CACHE if isinstance(k, tuple) and k and k[0] == resolved_fp]:
                    _CORPUS_STAT_CACHE.pop(ck, None)
        finally:
            flock.release()


def resolve_task_messages(task, base_dir=None, *, max_msg_len=None):
    """Return message lines either from a linked corpus TXT file or inline task messages."""
    if not isinstance(task, dict):
        return []
    cf_id = str(task.get('corpus_file') or '').strip()
    if cf_id:
        return read_corpus_txt_lines(cf_id, base_dir=base_dir, max_msg_len=max_msg_len)
    msgs = task.get('messages') or []
    return [str(m).strip() for m in msgs if isinstance(m, str) and str(m).strip()]
