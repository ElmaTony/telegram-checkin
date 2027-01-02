"""Hybrid Ed25519 offline authorization and async signed revocation verification for group messager."""
from contextlib import contextmanager
import copy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import logging
import re
import struct
import threading
import time
import urllib.error
import urllib.parse
from pathlib import Path

from . import BASE_DIR as CORE_BASE_DIR
from .paths import RESOURCE_DIR
from .config import safe_name
from .ed25519 import b64u_decode, verify
from .locks import FileLock
from .proxy import open_url_with_proxy
from .storage import atomic_write

log = logging.getLogger('checkin.messager.auth')

TOKEN_PREFIX = 'TCML1'
REVOCATION_UID_SALT = 'tcml-revoke-v1:'
DEFAULT_REVOCATION_URL = 'https://raw.githubusercontent.com/ElmaTony/telegram-checkin/main/auth/revocation.json'
OFFICIAL_PUBLIC_KEYS = {
    'k1': 'CNuL3oHOg0M-VDD5_3J_aiDkBneMfjXmugUdgbfaKOA',
}
SYNC_INTERVAL_SECONDS = 6 * 3600
SYNC_HTTP_TIMEOUT = 8.0
CLOCK_SKEW_TOLERANCE = 300
MAX_CLOCK_PERSIST_INTERVAL = 3600
MAX_TOKEN_LENGTH = 8192
MAX_LICENSE_TOKENS = 200
MAX_REVOCATION_BYTES = 2 * 1024 * 1024

_UID_RE = re.compile(r'^[1-9]\d{4,19}$')
_JTI_RE = re.compile(r'^[A-Za-z0-9_.-]{4,64}$')
_SHA256_HEX_RE = re.compile(r'^[0-9a-f]{64}$')
_ACTIVE_SLOT_KEYS = (
    'account_num',
    'currentAccount',
    'current_account',
    'activeAccount',
    'active_account',
    'accountNum',
)
_LEVELDB_ORIGIN_PREFIX = b'_https://web.telegram.org\x00'
_LEVELDB_AUTH_KEYS = frozenset({
    'user_auth',
    'account1',
    'account2',
    'account3',
    'account4',
    *_ACTIVE_SLOT_KEYS,
    'dc1_auth_key',
    'dc2_auth_key',
    'dc3_auth_key',
    'dc4_auth_key',
    'dc5_auth_key',
    'auth_key_fingerprint',
})
_MAX_SNAPPY_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
_LEVELDB_SST_MAGIC = b'\x57\xfb\x80\x8b\x24\x75\x47\xdb'


class MessagerAuthError(RuntimeError):
    """Raised when an account is unauthorized, expired, revoked, or its UID cannot be verified."""

    def __init__(self, message, *, code='unauthorized', uid='', account='', jti='', retryable=False):
        super().__init__(message)
        self.code = str(code or 'unauthorized')
        self.uid = str(uid or '')
        self.account = str(account or '')
        self.jti = str(jti or '')
        self.retryable = bool(retryable)


def try_normalize_uid(raw):
    """Return normalized Telegram numeric user ID string (5-20 digits) or empty string if invalid."""
    if isinstance(raw, bool) or raw is None:
        return ''
    text = str(raw).strip()
    if _UID_RE.fullmatch(text):
        return text
    return ''


def normalize_uid(raw):
    """Validate and return Telegram numeric user ID string, raising ValueError if invalid."""
    uid = try_normalize_uid(raw)
    if not uid:
        raise ValueError(f'无效的 Telegram 数字 UID「{raw}」（需为 5–20 位纯正整数）')
    return uid


def hash_revoked_uid(uid):
    """Compute salted SHA-256 hash of a Telegram UID for privacy-preserving revocation lists."""
    return hashlib.sha256((REVOCATION_UID_SALT + normalize_uid(uid)).encode('utf-8')).hexdigest()


def canonical_json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')


def _format_utc(ts):
    if not ts or int(ts) <= 0:
        return ''
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime('%Y-%m-%d %H:%M UTC')


def _format_utc_date(ts):
    if not ts or int(ts) <= 0:
        return ''
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime('%Y-%m-%d')


def _parse_and_check_keys(public_keys):
    src = OFFICIAL_PUBLIC_KEYS if public_keys is None else public_keys
    out = {}
    if isinstance(src, dict):
        for kid, b64_pub in src.items():
            if not isinstance(kid, str) or not kid.strip() or not isinstance(b64_pub, str):
                continue
            try:
                raw_pub = b64u_decode(b64_pub)
            except ValueError:
                continue
            if len(raw_pub) == 32:
                out[kid.strip()] = raw_pub
    return out


def parse_and_verify_token(token, *, public_keys=None):
    """Parse a TCML1 token and verify its Ed25519 signature and schema."""
    if not isinstance(token, str):
        raise ValueError('授权码必须是字符串')
    raw = token.strip()
    if not raw or len(raw) > MAX_TOKEN_LENGTH:
        raise ValueError('授权码为空或长度超出上限')
    parts = raw.split('.')
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX or not parts[1] or not parts[2]:
        raise ValueError('授权码格式无效（应为 TCML1.<payload>.<sig>）')

    try:
        payload_bytes = b64u_decode(parts[1])
        sig_bytes = b64u_decode(parts[2])
    except ValueError as err:
        raise ValueError(f'授权码编码损坏：{err}') from err
    if len(sig_bytes) != 64:
        raise ValueError('授权码签名长度无效')

    try:
        payload = json.loads(payload_bytes.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as err:
        raise ValueError(f'授权码载荷解析失败：{err}') from err
    if not isinstance(payload, dict):
        raise ValueError('授权码载荷必须是对象')
    if payload.get('v') != 1:
        raise ValueError(f'不支持的授权码版本：{payload.get("v")}')

    kid = str(payload.get('kid') or '').strip()
    keys_map = _parse_and_keys_cache(public_keys)
    pub_bytes = keys_map.get(kid)
    if pub_bytes is None:
        raise ValueError(f'未知的授权签名公钥「{kid}」')

    signing_input = f'{TOKEN_PREFIX}.{parts[1]}'.encode('ascii')
    if not verify(pub_bytes, signing_input, sig_bytes):
        raise ValueError('授权码数字签名无效或已被篡改')

    jti = str(payload.get('jti') or '').strip()
    if not _JTI_RE.fullmatch(jti):
        raise ValueError('授权码缺少有效编号 jti')

    scope = payload.get('scope')
    if not isinstance(scope, list) or 'messager' not in scope:
        raise ValueError('授权码未包含自动发言权限（scope=messager）')

    raw_uids = payload.get('uids')
    if not isinstance(raw_uids, list) or not raw_uids:
        raise ValueError('授权码未绑定有效的 Telegram 数字 UID')
    uids = []
    seen = set()
    for item in raw_uids:
        uid = normalize_uid(item)
        if uid not in seen:
            seen.add(uid)
            uids.append(uid)

    iat = payload.get('iat')
    nbf = payload.get('nbf', 0)
    exp = payload.get('exp', 0)
    for field_name, val in (('iat', iat), ('nbf', nbf), ('exp', exp)):
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ValueError(f'授权码时间戳 {field_name} 无效')
    if iat <= 0:
        raise ValueError('授权码缺少有效的签发时间 iat')
    if exp > 0 and exp <= nbf:
        raise ValueError('授权码过期时间不能早于生效时间')

    note = str(payload.get('note') or '').strip()[:80]
    return {
        'token': raw,
        'v': 1,
        'kid': kid,
        'jti': jti,
        'uids': uids,
        'scope': list(scope),
        'iat': iat,
        'nbf': nbf,
        'exp': exp,
        'permanent': exp == 0,
        'note': note,
    }


_OFFICIAL_KEYS_PARSED = _parse_and_check_keys(OFFICIAL_PUBLIC_KEYS)


def _parse_and_keys_cache(public_keys):
    if public_keys is None:
        if OFFICIAL_PUBLIC_KEYS == {'k1': 'CNuL3oHOg0M-VDD5_3J_aiDkBneMfjXmugUdgbfaKOA'}:
            return _OFFICIAL_KEYS_PARSED
        return _parse_and_check_keys(OFFICIAL_PUBLIC_KEYS)
    return _parse_and_check_keys(public_keys)


def verify_revocation_payload(payload, *, public_keys=None):
    """Verify Ed25519 signature and schema of a signed revocation document."""
    if not isinstance(payload, dict):
        raise ValueError('吊销列表必须是 JSON 对象')
    if payload.get('v') != 1:
        raise ValueError('不支持的吊销列表版本')
    kid = str(payload.get('kid') or '').strip()
    keys_map = _parse_and_keys_cache(public_keys)
    pub_bytes = keys_map.get(kid)
    if pub_bytes is None:
        raise ValueError(f'未知的吊销列表签名公钥「{kid}」')
    sig_str = payload.get('sig')
    if not isinstance(sig_str, str) or not sig_str.strip():
        raise ValueError('吊销列表缺少签名')
    sig_bytes = b64u_decode(sig_str)
    if len(sig_bytes) != 64:
        raise ValueError('吊销列表签名长度无效')

    seq = payload.get('seq')
    issued_at = payload.get('issued_at')
    valid_until = payload.get('valid_until', 0)
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        raise ValueError('吊销列表 seq 必须是正整数')
    for fname, fval in (('issued_at', issued_at), ('valid_until', valid_until)):
        if isinstance(fval, bool) or not isinstance(fval, int) or fval < 0:
            raise ValueError(f'吊销列表 {fname} 无效')

    revoked_jti = payload.get('revoked_jti')
    revoked_uid_hashes = payload.get('revoked_uid_hashes')
    if not isinstance(revoked_jti, list) or any(not isinstance(x, str) or not x.strip() for x in revoked_jti):
        raise ValueError('吊销列表 revoked_jti 格式无效')
    if not isinstance(revoked_uid_hashes, list) or any(
        not isinstance(x, str) or not _SHA256_HEX_RE.fullmatch(x.strip().lower()) for x in revoked_uid_hashes
    ):
        raise ValueError('吊销列表 revoked_uid_hashes 格式无效')

    unsigned_body = {k: v for k, v in payload.items() if k != 'sig'}
    if not verify(pub_bytes, canonical_json_bytes(unsigned_body), sig_bytes):
        raise ValueError('吊销列表数字签名无效')
    return {
        'v': 1,
        'kid': kid,
        'seq': seq,
        'issued_at': issued_at,
        'valid_until': valid_until,
        'revoked_jti': sorted({x.strip() for x in revoked_jti}),
        'revoked_uid_hashes': sorted({x.strip().lower() for x in revoked_uid_hashes}),
    }


def _extract_uid_from_obj(obj):
    if isinstance(obj, dict):
        for key in ('userId', 'user_id', 'id', 'peerId'):
            uid = try_normalize_uid(obj.get(key))
            if uid:
                return uid
        return ''
    if isinstance(obj, (int, str)) and not isinstance(obj, bool):
        return try_normalize_uid(obj)
    return ''


def extract_uid_from_local_storage(storage):
    """Extract Telegram numeric UID from Web K localStorage cleanly without guessing across multi-account slots.

    Returns (uid, source_or_status). When multiple account slots hold different UIDs and the active slot
    cannot be determined unambiguously, returns ('', 'ambiguous') so the DOM avatar check can arbitrate.
    """
    if not isinstance(storage, dict):
        return '', 'missing'

    slot_uids = {}
    for idx in range(1, 5):
        raw_acc = storage.get(f'account{idx}')
        if not isinstance(raw_acc, str) or not raw_acc.strip():
            continue
        try:
            parsed = json.loads(raw_acc)
        except ValueError:
            continue
        uid = _extract_uid_from_obj(parsed)
        if uid:
            slot_uids[idx] = uid

    user_auth_uid = ''
    raw_ua = storage.get('user_auth')
    if isinstance(raw_ua, str) and raw_ua.strip():
        try:
            user_auth_uid = _extract_uid_from_obj(json.loads(raw_ua))
        except ValueError:
            user_auth_uid = try_normalize_uid(raw_ua)

    if slot_uids:
        for slot_key in _ACTIVE_SLOT_KEYS:
            raw_slot = storage.get(slot_key)
            if raw_slot is None:
                continue
            slot_str = str(raw_slot).strip().strip('"').strip("'")
            if slot_str in {'1', '2', '3', '4'}:
                picked = slot_uids.get(int(slot_str))
                if picked:
                    return picked, f'localStorage:{slot_key}'

        distinct = set(slot_uids.values())
        if len(distinct) == 1:
            only_uid = next(iter(distinct))
            if user_auth_uid and user_auth_uid != only_uid:
                return '', 'ambiguous'
            return only_uid, 'localStorage:account_slot'
        if user_auth_uid and user_auth_uid in distinct:
            return user_auth_uid, 'localStorage:user_auth_disambiguated'
        return '', 'ambiguous'

    if user_auth_uid:
        return user_auth_uid, 'localStorage:user_auth'
    return '', 'missing'


def _decode_varint(buf, pos):
    val = 0
    shift = 0
    limit = len(buf)
    while pos < limit:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
        if shift > 63:
            raise ValueError('varint 溢出')
    raise ValueError('varint 数据截断')


def _snappy_decompress(data):
    """Decompress a Snappy-compressed LevelDB data/index block using pure Python."""
    n = len(data)
    if n == 0:
        return b''
    uncomp_len, i = _decode_varint(data, 0)
    if uncomp_len > _MAX_SNAPPY_UNCOMPRESSED_BYTES:
        raise ValueError('Snappy 解压长度超出安全上限')
    out = bytearray()
    while i < n:
        tag = data[i]
        i += 1
        ttype = tag & 0x03
        if ttype == 0:
            length = tag >> 2
            if length < 60:
                length += 1
            else:
                extra = length - 59
                if i + extra > n:
                    raise ValueError('Snappy literal 头部截断')
                length = int.from_bytes(data[i:i + extra], 'little') + 1
                i += extra
            if i + length > n:
                raise ValueError('Snappy literal 数据截断')
            out.extend(data[i:i + length])
            i += length
        else:
            if ttype == 1:
                if i >= n:
                    raise ValueError('Snappy copy-1 截断')
                length = ((tag >> 2) & 0x07) + 4
                offset = ((tag & 0xE0) << 3) | data[i]
                i += 1
            elif ttype == 2:
                if i + 2 > n:
                    raise ValueError('Snappy copy-2 截断')
                length = (tag >> 2) + 1
                offset = int.from_bytes(data[i:i + 2], 'little')
                i += 2
            else:
                if i + 4 > n:
                    raise ValueError('Snappy copy-4 截断')
                length = (tag >> 2) + 1
                offset = int.from_bytes(data[i:i + 4], 'little')
                i += 4
            if offset <= 0 or offset > len(out):
                raise ValueError('Snappy copy 偏移无效')
            if len(out) + length > _MAX_SNAPPY_UNCOMPRESSED_BYTES:
                raise ValueError('Snappy 解压输出超出安全上限')
            if offset >= length:
                start = len(out) - offset
                out.extend(out[start:start + length])
            else:
                for _ in range(length):
                    out.append(out[-offset])
    return bytes(out)


def _decode_leveldb_ls_text(raw):
    if not raw:
        return ''
    enc = raw[0]
    body = raw[1:]
    if enc == 0:
        if len(body) % 2:
            body = body[:-1]
        return body.decode('utf-16-le', errors='replace')
    if enc == 1:
        try:
            return body.decode('utf-8')
        except UnicodeDecodeError:
            return body.decode('latin-1', errors='replace')
    return raw.decode('utf-8', errors='replace')


def _locate_leveldb_dir(profile_dir):
    if not profile_dir:
        return None
    pdir = Path(profile_dir)
    if not pdir.is_dir() or pdir.is_symlink():
        return None
    for candidate in (pdir / 'Default' / 'Local Storage' / 'leveldb', pdir / 'Local Storage' / 'leveldb'):
        if candidate.is_dir() and not candidate.is_symlink():
            return candidate
    return None


def _profile_has_leveldb_data(profile_dir):
    ls_dir = _locate_leveldb_dir(profile_dir)
    if ls_dir is None:
        return False
    try:
        return any(
            entry.is_file() and not entry.is_symlink() and entry.suffix.lower() in ('.ldb', '.sst', '.log')
            for entry in ls_dir.iterdir()
        )
    except OSError:
        return False


def _has_telegram_auth_in_storage(storage):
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


def extract_local_storage_from_leveldb(profile_dir):
    """Read auth-relevant https://web.telegram.org localStorage keys directly from Chromium LevelDB files."""
    ls_dir = _locate_leveldb_dir(profile_dir)
    if ls_dir is None:
        return {}

    records = {}  # key_name -> (seq, is_put, value_str)

    def _record_entry(kbytes, seq, vtype, vbytes):
        if not kbytes.startswith(_LEVELDB_ORIGIN_PREFIX):
            return
        kname = _decode_leveldb_ls_text(kbytes[len(_LEVELDB_ORIGIN_PREFIX):])
        if kname not in _LEVELDB_AUTH_KEYS:
            return
        prev = records.get(kname)
        if prev is None or seq >= prev[0]:
            if vtype == 1:
                records[kname] = (seq, True, _decode_leveldb_ls_text(vbytes))
            elif vtype == 0:
                records[kname] = (seq, False, None)

    def _parse_block(block_bytes):
        if len(block_bytes) < 4:
            return
        num_restarts = struct.unpack_from('<I', block_bytes, len(block_bytes) - 4)[0]
        if num_restarts * 4 + 4 > len(block_bytes):
            return
        limit = len(block_bytes) - 4 - num_restarts * 4
        pos = 0
        prev_key = b''
        while pos < limit:
            try:
                shared, pos = _decode_varint(block_bytes, pos)
                non_shared, pos = _decode_varint(block_bytes, pos)
                val_len, pos = _decode_varint(block_bytes, pos)
            except ValueError:
                break
            if shared > len(prev_key) or pos + non_shared + val_len > limit:
                break
            key = prev_key[:shared] + block_bytes[pos:pos + non_shared]
            pos += non_shared
            val = block_bytes[pos:pos + val_len]
            pos += val_len
            prev_key = key
            if len(key) >= 8:
                trailer = struct.unpack_from('<Q', key, len(key) - 8)[0]
                vtype = trailer & 0xFF
                seq = trailer >> 8
                _record_entry(key[:-8], seq, vtype, val)

    def _read_sstable(path):
        try:
            data = path.read_bytes()
        except OSError:
            return
        if len(data) < 48 or data[-8:] != _LEVELDB_SST_MAGIC:
            return
        footer = data[-48:-8]
        try:
            pos = 0
            _, pos = _decode_varint(footer, pos)
            _, pos = _decode_varint(footer, pos)
            idx_off, pos = _decode_varint(footer, pos)
            idx_sz, pos = _decode_varint(footer, pos)
        except ValueError:
            return

        def _read_block(off, sz):
            if off < 0 or sz < 0 or off + sz + 1 > len(data):
                return b''
            raw = data[off:off + sz]
            ctype = data[off + sz]
            if ctype == 0:
                return raw
            if ctype == 1:
                try:
                    return _snappy_decompress(raw)
                except ValueError:
                    return b''
            return b''

        idx_blk = _read_block(idx_off, idx_sz)
        if len(idx_blk) < 4:
            return
        nr = struct.unpack_from('<I', idx_blk, len(idx_blk) - 4)[0]
        if nr * 4 + 4 > len(idx_blk):
            return
        lim = len(idx_blk) - 4 - nr * 4
        ip = 0
        pk = b''
        while ip < lim:
            try:
                sh, ip = _decode_varint(idx_blk, ip)
                nsh, ip = _decode_varint(idx_blk, ip)
                vl, ip = _decode_varint(idx_blk, ip)
            except ValueError:
                break
            if sh > len(pk) or ip + nsh + vl > lim:
                break
            pk = pk[:sh] + idx_blk[ip:ip + nsh]
            ip += nsh
            hbytes = idx_blk[ip:ip + vl]
            ip += vl
            try:
                hp = 0
                boff, hp = _decode_varint(hbytes, hp)
                bsz, hp = _decode_varint(hbytes, hp)
            except ValueError:
                continue
            _parse_block(_read_block(boff, bsz))

    def _read_wal_log(path):
        try:
            data = path.read_bytes()
        except OSError:
            return
        blk_sz = 32768
        batches = []
        cur = None
        for blk_start in range(0, len(data), blk_sz):
            blk = data[blk_start:blk_start + blk_sz]
            off = 0
            while off + 7 <= len(blk):
                _crc, length, rtype = struct.unpack_from('<IHB', blk, off)
                off += 7
                if rtype == 0:
                    break
                if off + length > len(blk):
                    break
                payload = blk[off:off + length]
                off += length
                if rtype == 1:
                    batches.append(payload)
                    cur = None
                elif rtype == 2:
                    cur = bytearray(payload)
                elif rtype == 3:
                    if cur is not None:
                        cur.extend(payload)
                elif rtype == 4:
                    if cur is not None:
                        cur.extend(payload)
                        batches.append(bytes(cur))
                        cur = None
        for batch in batches:
            if len(batch) < 12:
                continue
            seq, count = struct.unpack_from('<QI', batch, 0)
            pos = 12
            for idx in range(count):
                if pos >= len(batch):
                    break
                vtype = batch[pos]
                pos += 1
                if vtype not in (0, 1):
                    break
                try:
                    klen, pos = _decode_varint(batch, pos)
                except ValueError:
                    break
                if pos + klen > len(batch):
                    break
                kbytes = batch[pos:pos + klen]
                pos += klen
                if vtype == 1:
                    try:
                        vlen, pos = _decode_varint(batch, pos)
                    except ValueError:
                        break
                    if pos + vlen > len(batch):
                        break
                    vbytes = batch[pos:pos + vlen]
                    pos += vlen
                else:
                    vbytes = b''
                _record_entry(kbytes, seq + idx, vtype, vbytes)

    try:
        entries = sorted(ls_dir.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return {}
    sst_files = [p for p in entries if p.is_file() and not p.is_symlink() and p.suffix.lower() in ('.ldb', '.sst')]
    log_files = [p for p in entries if p.is_file() and not p.is_symlink() and p.suffix.lower() == '.log']
    for sst_file in sst_files:
        _read_sstable(sst_file)
    for log_file in log_files:
        _read_wal_log(log_file)

    return {k: v for k, (_seq, is_put, v) in records.items() if is_put and v is not None}


def uid_cache_path(account, base_dir=None, *, profiles_dir=None):
    sname = safe_name(account)
    if profiles_dir is not None:
        return Path(profiles_dir).resolve() / f'{sname}.uid.json'
    root = Path(base_dir).resolve() if base_dir is not None else CORE_BASE_DIR.resolve()
    return root / 'data' / 'web_profiles' / f'{sname}.uid.json'


def read_account_uid_cache(account, base_dir=None, *, profiles_dir=None):
    try:
        path = uid_cache_path(account, base_dir=base_dir, profiles_dir=profiles_dir)
    except ValueError:
        return None
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    uid = try_normalize_uid(data.get('uid'))
    if not uid:
        return None
    return {
        'uid': uid,
        'source': str(data.get('source') or '').strip()[:64],
        'updated_at': str(data.get('updated_at') or '').strip()[:40],
    }


def write_account_uid_cache(account, uid, *, source='', base_dir=None, profiles_dir=None):
    clean_uid = normalize_uid(uid)
    path = uid_cache_path(account, base_dir=base_dir, profiles_dir=profiles_dir)
    clean_source = str(source or '').strip()[:64]
    existing = read_account_uid_cache(account, base_dir=base_dir, profiles_dir=profiles_dir)
    if existing and existing.get('uid') == clean_uid and (not clean_source or existing.get('source') == clean_source):
        return existing
    payload = {
        'uid': clean_uid,
        'source': clean_source,
        'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }
    atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2))
    return payload


def clear_account_uid_cache(account, base_dir=None, *, profiles_dir=None):
    try:
        path = uid_cache_path(account, base_dir=base_dir, profiles_dir=profiles_dir)
        path.unlink(missing_ok=True)
    except (ValueError, OSError):
        pass


def _is_not_yet_valid(entry, eff_now):
    nbf = int(entry.get('nbf') or 0)
    if nbf <= 0:
        return False
    iat = int(entry.get('iat') or 0)
    if nbf == iat:
        return (eff_now + CLOCK_SKEW_TOLERANCE) < nbf
    return eff_now < nbf


def _is_allowed_revocation_url(url):
    text = str(url or '').strip()
    if not text or any(c in text for c in ('\r', '\n', '\t', ' ')):
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
        port = parsed.port
    except ValueError:
        return False
    if port is not None and not 1 <= port <= 65535:
        return False
    scheme = (parsed.scheme or '').lower()
    host = (parsed.hostname or '').lower()
    if not parsed.netloc or not host or parsed.username is not None or parsed.password is not None:
        return False
    if scheme == 'https':
        return True
    if scheme == 'http' and host in ('127.0.0.1', 'localhost', '::1'):
        return True
    return False


class MessagerAuthService:
    """High-performance cached hybrid authorization manager for automatic group messaging."""

    def __init__(self, base_dir=None, *, public_keys=None, wall_ts=None, sync_enabled=True):
        self._base_dir = Path(base_dir).resolve() if base_dir is not None else CORE_BASE_DIR.resolve()
        self._public_keys = copy.deepcopy(public_keys) if public_keys is not None else None
        self._wall_ts = wall_ts if callable(wall_ts) else (lambda: int(time.time()))
        self._sync_enabled = bool(sync_enabled)
        self._lock = threading.RLock()
        self._auth_lock_depth = 0
        self._sync_lock = threading.Lock()
        self._bg_sync_running = False
        self._bg_thread = None
        self._closed = False
        self._lic_cache = {
            'sig': None,
            'entries': [],
            'uid_index': {},
            'corrupted': False,
        }
        self._rev_cache = {
            'sig': None,
            'seq': 0,
            'revoked_jti': frozenset(),
            'revoked_uid_hashes': frozenset(),
            'etag': '',
            'synced_at': 0,
            'max_seen_utc': 0,
            'valid_until': 0,
            'last_error': '',
        }
        self._uid_caches = {}
        self._uid_probe_sigs = {}
        self._uid_probe_has_auth = {}

    def _data_dir(self):
        return self._base_dir / 'data'

    def _license_file(self):
        return self._data_dir() / 'messager-license.json'

    def _revocation_cache_file(self):
        return self._data_dir() / 'messager-revocation-cache.json'

    def _file_sig(self, path):
        try:
            st = path.stat()
            return (str(path), st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _read_json_with_backup(self, path, validator=None):
        bak = path.with_suffix(path.suffix + '.bak')
        any_exists = path.is_file() or bak.is_file()
        for candidate in (path, bak):
            if not candidate.is_file() or candidate.is_symlink():
                continue
            try:
                data = json.loads(candidate.read_text(encoding='utf-8'))
                if isinstance(data, dict) and (validator is None or validator(data)):
                    return data, candidate != path
            except (OSError, ValueError):
                continue
        return None, any_exists

    def _write_json_with_backup(self, path, payload):
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, text)
        try:
            atomic_write(path.with_suffix(path.suffix + '.bak'), text)
        except OSError:
            pass

    def _load_licenses_locked(self):
        path = self._license_file()
        bak = path.with_suffix(path.suffix + '.bak')
        sig = (self._file_sig(path), self._file_sig(bak))
        if self._lic_cache['sig'] == sig:
            return self._lic_cache

        raw_doc, had_issue = self._read_json_with_backup(
            path, validator=lambda doc: isinstance(doc.get('tokens'), list)
        )
        entries = []
        uid_index = {}
        seen_jti = set()
        corrupted = bool(had_issue and raw_doc is None)
        if isinstance(raw_doc, dict):
            raw_tokens = raw_doc.get('tokens')
            if isinstance(raw_tokens, list):
                for item in raw_tokens[:MAX_LICENSE_TOKENS]:
                    tok_str = item.get('token') if isinstance(item, dict) else item
                    if not isinstance(tok_str, str) or not tok_str.strip():
                        continue
                    try:
                        parsed = parse_and_verify_token(tok_str, public_keys=self._public_keys)
                    except ValueError as err:
                        log.warning('[发言授权] 忽略无效或签名不匹配的本地授权条目：%s', err)
                        continue
                    if parsed['jti'] in seen_jti:
                        continue
                    seen_jti.add(parsed['jti'])
                    entries.append(parsed)
                    for uid in parsed['uids']:
                        uid_index.setdefault(uid, []).append(parsed)
            else:
                corrupted = True
        if corrupted:
            log.warning('[发言授权] 本地授权文件格式损坏，已安全降级处理（不影响每日签到）')

        self._lic_cache = {
            'sig': sig,
            'entries': entries,
            'uid_index': uid_index,
            'corrupted': corrupted,
        }
        return self._lic_cache

    def _bundled_revocation_file(self):
        return RESOURCE_DIR / 'auth' / 'revocation.json'

    def _load_revocation_locked(self):
        path = self._revocation_cache_file()
        bak = path.with_suffix(path.suffix + '.bak')
        bundled = self._bundled_revocation_file()
        sig = (self._file_sig(path), self._file_sig(bak), self._file_sig(bundled))
        if self._rev_cache['sig'] == sig:
            return self._rev_cache

        raw_doc, _ = self._read_json_with_backup(path)
        seq = 0
        revoked_jti = frozenset()
        revoked_uid_hashes = frozenset()
        etag = ''
        synced_at = 0
        max_seen_utc = 0
        valid_until = 0
        last_error = ''
        if isinstance(raw_doc, dict):
            signed = raw_doc.get('signed_list')
            if isinstance(signed, dict):
                try:
                    verified = verify_revocation_payload(signed, public_keys=self._public_keys)
                    seq = verified['seq']
                    revoked_jti = frozenset(verified['revoked_jti'])
                    revoked_uid_hashes = frozenset(verified['revoked_uid_hashes'])
                    valid_until = verified['valid_until']
                except ValueError as err:
                    log.warning('[发言授权] 本地吊销列表缓存验签失败，已忽略：%s', err)
            etag = str(raw_doc.get('etag') or '').strip() if seq > 0 else ''
            raw_synced = raw_doc.get('synced_at')
            raw_max_seen = raw_doc.get('max_seen_utc')
            synced_at = int(raw_synced) if isinstance(raw_synced, int) and not isinstance(raw_synced, bool) else 0
            max_seen_utc = int(raw_max_seen) if isinstance(raw_max_seen, int) and not isinstance(raw_max_seen, bool) else 0
            last_error = str(raw_doc.get('last_error') or '').strip()[:240]

        if bundled.is_file() and not bundled.is_symlink():
            try:
                bundled_doc = json.loads(bundled.read_text(encoding='utf-8'))
                b_ver = verify_revocation_payload(bundled_doc, public_keys=self._public_keys)
                if b_ver['seq'] > seq:
                    seq = b_ver['seq']
                    revoked_jti = frozenset(b_ver['revoked_jti'])
                    revoked_uid_hashes = frozenset(b_ver['revoked_uid_hashes'])
                    valid_until = b_ver['valid_until']
                    etag = ''
            except (OSError, ValueError):
                pass

        self._rev_cache = {
            'sig': sig,
            'seq': seq,
            'revoked_jti': revoked_jti,
            'revoked_uid_hashes': revoked_uid_hashes,
            'etag': etag,
            'synced_at': synced_at,
            'max_seen_utc': max_seen_utc,
            'valid_until': valid_until,
            'last_error': last_error,
        }
        return self._rev_cache

    def _persist_revocation_state_locked(self, *, signed_list=..., etag=None, synced_at=None, max_seen_utc=None, last_error=None):
        if self._closed or not self._base_dir.is_dir():
            return
        path = self._revocation_cache_file()
        def _do_write():
            existing, _ = self._read_json_with_backup(path)
            doc = dict(existing) if isinstance(existing, dict) else {}
            signed_updated = False
            if signed_list is not ...:
                cand_seq = 0
                if isinstance(signed_list, dict):
                    try:
                        cand_seq = int((signed_list.get('payload') or signed_list).get('seq') or 0)
                    except (TypeError, ValueError):
                        cand_seq = 0
                prev_signed = doc.get('signed_list')
                prev_seq = 0
                if isinstance(prev_signed, dict):
                    try:
                        prev_ver = verify_revocation_payload(prev_signed, public_keys=self._public_keys)
                        prev_seq = int(prev_ver.get('seq') or 0)
                    except Exception:
                        prev_seq = 0
                if prev_seq <= 0 or cand_seq >= prev_seq:
                    doc['signed_list'] = signed_list
                    signed_updated = True
            if etag is not None and (signed_list is ... or signed_updated):
                doc['etag'] = str(etag)
            if synced_at is not None and (signed_list is ... or signed_updated):
                doc['synced_at'] = int(synced_at)
            if max_seen_utc is not None:
                raw_prev = doc.get('max_seen_utc')
                prev_seen = int(raw_prev) if isinstance(raw_prev, int) and not isinstance(raw_prev, bool) else 0
                doc['max_seen_utc'] = max(prev_seen, int(max_seen_utc))
            if last_error is not None:
                doc['last_error'] = str(last_error)[:240]
            try:
                self._write_json_with_backup(path, doc)
            except OSError as err:
                log.debug('[发言授权] 写入吊销状态缓存失败：%s', err)
            self._rev_cache['sig'] = None

        if self._auth_lock_depth > 0:
            _do_write()
        else:
            with self._auth_file_lock(timeout=5.0):
                _do_write()

    def _effective_now_locked(self, now_ts=None):
        if now_ts is not None:
            return int(now_ts), False
        wall = int(self._wall_ts())
        rev = self._load_revocation_locked()
        max_seen = int(rev.get('max_seen_utc') or 0)
        if max_seen > 0 and wall < max_seen - CLOCK_SKEW_TOLERANCE:
            return max_seen, True
        if wall > max_seen + MAX_CLOCK_PERSIST_INTERVAL:
            self._persist_revocation_state_locked(max_seen_utc=wall)
        return wall, False

    def _collect_probe_sig_locked(self, sname, profiles_root):
        profile_dir = (profiles_root / sname).resolve()
        if profile_dir.parent != profiles_root:
            return None
        ls_dir = _locate_leveldb_dir(profile_dir)
        ldb_sig = ()
        if ls_dir is not None:
            try:
                items = []
                for entry in sorted(ls_dir.iterdir(), key=lambda p: p.name.casefold()):
                    if entry.is_file() and not entry.is_symlink() and entry.suffix.lower() in ('.ldb', '.sst', '.log'):
                        try:
                            st = entry.stat()
                            items.append((entry.name, st.st_mtime_ns, st.st_size))
                        except OSError:
                            continue
                ldb_sig = tuple(items)
            except OSError:
                ldb_sig = ()
        sess_sig = self._file_sig(profiles_root / f'{sname}.session.json')
        bak_sig = self._file_sig(profiles_root / f'{sname}.session.applied.bak')
        if not ldb_sig and sess_sig is None and bak_sig is None:
            return None
        return (ldb_sig, sess_sig, bak_sig)

    @staticmethod
    def _read_staged_session_uid_and_auth(path):
        if not path.is_file() or path.is_symlink():
            return '', 'missing', False
        try:
            staged = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return '', 'missing', False
        if not isinstance(staged, dict) or not isinstance(staged.get('local_storage'), dict):
            return '', 'missing', False
        storage = staged['local_storage']
        if not _has_telegram_auth_in_storage(storage):
            return '', 'missing', False
        uid, src = extract_uid_from_local_storage(storage)
        return uid, src, True

    @classmethod
    def _read_staged_session_uid(cls, path):
        uid, src, _has_auth = cls._read_staged_session_uid_and_auth(path)
        return uid, src

    def _detect_account_uid_and_auth_offline(self, account, *, profiles_dir=None):
        """Extract Telegram UID and login-auth presence offline without launching Chromium."""
        try:
            sname = safe_name(account)
        except ValueError:
            return '', 'invalid_account', False
        profiles_root = Path(profiles_dir).resolve() if profiles_dir is not None else (self._data_dir() / 'web_profiles').resolve()
        profile_dir = (profiles_root / sname).resolve()
        if profile_dir.parent != profiles_root:
            return '', 'invalid_account', False
        session_file = profiles_root / f'{sname}.session.json'
        backup_file = profiles_root / f'{sname}.session.applied.bak'

        has_auth = False
        # Pending un-applied migration session takes precedence if valid
        if session_file.is_file() and not session_file.is_symlink():
            uid, src, sess_auth = self._read_staged_session_uid_and_auth(session_file)
            has_auth = has_auth or sess_auth
            if uid:
                return uid, src, True
            if src == 'ambiguous':
                return '', 'ambiguous', True

        has_ldb = _profile_has_leveldb_data(profile_dir)
        if has_ldb:
            storage = extract_local_storage_from_leveldb(profile_dir)
            ldb_auth = _has_telegram_auth_in_storage(storage)
            has_auth = has_auth or ldb_auth
            if ldb_auth:
                uid, src = extract_uid_from_local_storage(storage)
                if uid:
                    return uid, f'leveldb:{src}', True
                if src == 'ambiguous':
                    return '', 'ambiguous', True
        else:
            uid, src, bak_auth = self._read_staged_session_uid_and_auth(backup_file)
            has_auth = has_auth or bak_auth
            if uid:
                return uid, src, True
        return '', 'missing', has_auth

    def detect_account_uid_offline(self, account, *, profiles_dir=None):
        """Extract Telegram UID offline without launching Chromium: pending .session.json -> LevelDB -> backup."""
        uid, src, _has_auth = self._detect_account_uid_and_auth_offline(account, profiles_dir=profiles_dir)
        return uid, src

    def _try_auto_cache_uid_locked(self, account):
        if self._closed or not self._base_dir.is_dir():
            return None
        try:
            sname = safe_name(account)
        except ValueError:
            return None
        profiles_root = (self._data_dir() / 'web_profiles').resolve()
        key = f'{sname}.uid.json'.casefold()
        probe_sig = self._collect_probe_sig_locked(sname, profiles_root)
        if probe_sig is None:
            self._uid_probe_sigs.pop(key, None)
            self._uid_probe_has_auth.pop(key, None)
            return None
        if self._uid_probe_sigs.get(key) == probe_sig:
            return None
        uid, src, has_auth = self._detect_account_uid_and_auth_offline(account, profiles_dir=profiles_root)
        self._uid_probe_sigs[key] = probe_sig
        self._uid_probe_has_auth[key] = (probe_sig, bool(has_auth))
        if not uid:
            return None
        clean_src = src if str(src).startswith('offline:') else f'offline:{src}'
        try:
            cached = write_account_uid_cache(
                account,
                uid,
                source=clean_src,
                base_dir=self._base_dir,
                profiles_dir=profiles_root,
            )
        except (OSError, ValueError) as err:
            log.debug('[发言授权] 自动写入账号「%s」UID 缓存失败：%s', account, err)
            return None
        uid_path = uid_cache_path(account, base_dir=self._base_dir, profiles_dir=profiles_root)
        self._uid_caches[key] = {'sig': self._file_sig(uid_path), 'data': cached}
        return cached

    def _account_has_login_evidence_locked(self, account):
        """Return True when the account has a .loggedin marker or valid local/staged Telegram auth."""
        if self._closed or not self._base_dir.is_dir():
            return False
        try:
            sname = safe_name(account)
        except ValueError:
            return False
        profiles_root = (self._data_dir() / 'web_profiles').resolve()
        profile_dir = (profiles_root / sname).resolve()
        if profile_dir.parent != profiles_root:
            return False
        marker = profiles_root / f'{sname}.loggedin'
        if marker.is_file() and not marker.is_symlink():
            return True
        key = f'{sname}.uid.json'.casefold()
        probe_sig = self._collect_probe_sig_locked(sname, profiles_root)
        if probe_sig is None:
            self._uid_probe_has_auth.pop(key, None)
            return False
        cached_auth = self._uid_probe_has_auth.get(key)
        if cached_auth is not None and cached_auth[0] == probe_sig:
            return bool(cached_auth[1])
        uid, src, has_auth = self._detect_account_uid_and_auth_offline(account, profiles_dir=profiles_root)
        self._uid_probe_has_auth[key] = (probe_sig, bool(has_auth))
        if uid:
            self._uid_probe_sigs[key] = probe_sig
            clean_src = src if str(src).startswith('offline:') else f'offline:{src}'
            try:
                cached = write_account_uid_cache(
                    account,
                    uid,
                    source=clean_src,
                    base_dir=self._base_dir,
                    profiles_dir=profiles_root,
                )
                uid_path = uid_cache_path(account, base_dir=self._base_dir, profiles_dir=profiles_root)
                self._uid_caches[key] = {'sig': self._file_sig(uid_path), 'data': cached}
            except (OSError, ValueError) as err:
                log.debug('[发言授权] 自动写入账号「%s」UID 缓存失败：%s', account, err)
        return bool(has_auth)

    def auto_detect_missing_uids(self, cfg=None):
        """Auto-detect and cache UIDs offline for configured accounts that lack .uid.json."""
        accounts_cfg = (cfg or {}).get('accounts') or []
        detected = []
        with self._lock:
            for acc in accounts_cfg:
                if not isinstance(acc, dict) or not isinstance(acc.get('name'), str):
                    continue
                name = acc['name']
                try:
                    key = uid_cache_path(name, base_dir=self._base_dir).name.casefold()
                except ValueError:
                    continue
                if read_account_uid_cache(name, base_dir=self._base_dir) is not None:
                    continue
                self._uid_probe_sigs.pop(key, None)
                cached = self._get_cached_uid_locked(name)
                if cached and cached.get('uid'):
                    detected.append({'account': name, 'uid': cached['uid'], 'source': cached.get('source', '')})
        return detected

    def _get_cached_uid_locked(self, account):
        try:
            path = uid_cache_path(account, base_dir=self._base_dir)
        except ValueError:
            return None
        key = path.name.casefold()
        sig = self._file_sig(path)
        cached = self._uid_caches.get(key)
        if cached is not None and cached['sig'] == sig:
            if cached['data'] is not None:
                return cached['data']
            return self._try_auto_cache_uid_locked(account)
        data = read_account_uid_cache(account, base_dir=self._base_dir) if sig is not None else None
        self._uid_caches[key] = {'sig': sig, 'data': data}
        if data is None:
            return self._try_auto_cache_uid_locked(account)
        return data

    def invalidate_uid_cache(self, account=None):
        with self._lock:
            if account is None:
                self._uid_caches.clear()
                self._uid_probe_sigs.clear()
                self._uid_probe_has_auth.clear()
                return
            try:
                key = uid_cache_path(account, base_dir=self._base_dir).name.casefold()
                self._uid_caches.pop(key, None)
                self._uid_probe_sigs.pop(key, None)
                self._uid_probe_has_auth.pop(key, None)
            except ValueError:
                self._uid_caches.clear()
                self._uid_probe_sigs.clear()
                self._uid_probe_has_auth.clear()

    def invalidate_all_caches(self):
        """Reset all in-memory license, revocation, and account UID caches."""
        with self._lock:
            if isinstance(self._lic_cache, dict):
                self._lic_cache['sig'] = None
            if isinstance(self._rev_cache, dict):
                self._rev_cache['sig'] = None
            self._uid_caches.clear()
            self._uid_probe_sigs.clear()
            self._uid_probe_has_auth.clear()

    def _has_any_active_license_locked(self, eff_now):
        lic = self._load_licenses_locked()
        rev = self._load_revocation_locked()
        rev_jtis = rev['revoked_jti']
        rev_hashes = rev['revoked_uid_hashes']
        for entry in lic['entries']:
            if entry['jti'] in rev_jtis:
                continue
            if not _is_not_yet_valid(entry, eff_now) and (entry['permanent'] or eff_now < entry['exp']):
                if any(hash_revoked_uid(uid) not in rev_hashes for uid in entry['uids']):
                    return True
        return False

    def _verify_uid_locked(self, clean_uid, eff_now, rollback):
        lic = self._load_licenses_locked()
        rev = self._load_revocation_locked()
        uid_hash = hashlib.sha256((REVOCATION_UID_SALT + clean_uid).encode('utf-8')).hexdigest()
        if uid_hash in rev['revoked_uid_hashes']:
            return {
                'authorized': False,
                'status': 'revoked',
                'uid': clean_uid,
                'jti': '',
                'expires_at': 0,
                'expires_label': '',
                'permanent': False,
                'note': '',
                'reason': f'Telegram 账号（UID {clean_uid}）的自动发言授权已被吊销',
            }
        candidates = lic['uid_index'].get(clean_uid) or ()
        if not candidates:
            return {
                'authorized': False,
                'status': 'unauthorized',
                'uid': clean_uid,
                'jti': '',
                'expires_at': 0,
                'expires_label': '',
                'permanent': False,
                'note': '',
                'reason': f'账号 UID {clean_uid} 尚未获得自动发言授权，请复制 UID 联系作者签发并导入授权码',
            }

        active = []
        expired = []
        future = []
        revoked_entries = []
        for entry in candidates:
            if entry['jti'] in rev['revoked_jti']:
                revoked_entries.append(entry)
            elif _is_not_yet_valid(entry, eff_now):
                future.append(entry)
            elif not entry['permanent'] and eff_now >= entry['exp']:
                expired.append(entry)
            else:
                active.append(entry)

        if active:
            best = max(active, key=lambda e: (1 if e['permanent'] else 0, e['exp'], e['iat']))
            return {
                'authorized': True,
                'status': 'authorized',
                'uid': clean_uid,
                'jti': best['jti'],
                'expires_at': best['exp'],
                'expires_label': '永久有效' if best['permanent'] else f'至 {_format_utc_date(best["exp"])}',
                'permanent': best['permanent'],
                'note': best['note'],
                'reason': '',
            }
        if expired:
            latest = max(expired, key=lambda e: e['exp'])
            extra = '（检测到系统时间回拨）' if rollback else ''
            return {
                'authorized': False,
                'status': 'expired',
                'uid': clean_uid,
                'jti': latest['jti'],
                'expires_at': latest['exp'],
                'expires_label': f'已于 {_format_utc_date(latest["exp"])} 过期',
                'permanent': False,
                'note': latest['note'],
                'reason': f'账号 UID {clean_uid} 的发言授权已于 {_format_utc(latest["exp"])} 过期{extra}，请联系作者续期',
            }
        if future:
            earliest = min(future, key=lambda e: e['nbf'])
            return {
                'authorized': False,
                'status': 'not_yet_valid',
                'uid': clean_uid,
                'jti': earliest['jti'],
                'expires_at': earliest['exp'],
                'expires_label': f'将于 {_format_utc_date(earliest["nbf"])} 生效',
                'permanent': earliest['permanent'],
                'note': earliest['note'],
                'reason': f'账号 UID {clean_uid} 的发言授权尚未到生效时间（{_format_utc(earliest["nbf"])}）',
            }
        rev_item = revoked_entries[0]
        return {
            'authorized': False,
            'status': 'revoked',
            'uid': clean_uid,
            'jti': rev_item['jti'],
            'expires_at': rev_item['exp'],
            'expires_label': '已吊销',
            'permanent': False,
            'note': rev_item['note'],
            'reason': f'账号 UID {clean_uid} 关联的授权码（{rev_item["jti"]}）已被吊销',
        }

    def verify_uid(self, uid, *, now_ts=None):
        """Perform O(1) verification of a Telegram numeric UID against verified offline tokens and revocations."""
        clean_uid = try_normalize_uid(uid)
        if not clean_uid:
            return {
                'authorized': False,
                'status': 'invalid_uid',
                'uid': '',
                'jti': '',
                'expires_at': 0,
                'expires_label': '',
                'permanent': False,
                'note': '',
                'reason': 'Telegram UID 格式无效，无法校验发言授权',
            }
        with self._lock:
            eff_now, rollback = self._effective_now_locked(now_ts)
            return self._verify_uid_locked(clean_uid, eff_now, rollback)

    def check_account_prelaunch(self, account, *, cfg=None, now_ts=None):
        """Gate A: Fast cached pre-launch check; defers to Gate B only if UID is uncached and valid licenses exist."""
        acc_name = str(account or '').strip()
        if not acc_name:
            return {
                'authorized': False,
                'status': 'unauthorized',
                'account': '',
                'uid': '',
                'needs_runtime_uid': False,
                'reason': '未指定发送账号',
            }
        with self._lock:
            eff_now, rollback = self._effective_now_locked(now_ts)
            cached = self._get_cached_uid_locked(acc_name)
            if cached and cached.get('uid'):
                clean_uid = try_normalize_uid(cached['uid'])
                res = self._verify_uid_locked(clean_uid, eff_now, rollback) if clean_uid else self.verify_uid(cached['uid'], now_ts=eff_now)
                return {
                    **res,
                    'account': acc_name,
                    'uid_source': cached.get('source', ''),
                    'needs_runtime_uid': False,
                }
            if not self._has_any_active_license_locked(eff_now):
                return {
                    'authorized': False,
                    'status': 'no_license',
                    'account': acc_name,
                    'uid': '',
                    'jti': '',
                    'expires_at': 0,
                    'expires_label': '',
                    'permanent': False,
                    'note': '',
                    'needs_runtime_uid': False,
                    'reason': f'账号「{acc_name}」尚未授权使用自动发言（请先点击「识别 UID」或登录账号后向作者申请并导入授权码；每日签到功能不受限制）',
                }
            return {
                'authorized': True,
                'status': 'deferred_to_runtime',
                'account': acc_name,
                'uid': '',
                'jti': '',
                'expires_at': 0,
                'expires_label': '待运行时核验 UID',
                'permanent': False,
                'note': '',
                'needs_runtime_uid': True,
                'reason': '',
            }

    def assert_prelaunch(self, account, *, cfg=None, now_ts=None):
        """Raise MessagerAuthError when Gate A blocks the account; trigger low-frequency background sync otherwise."""
        res = self.check_account_prelaunch(account, cfg=cfg, now_ts=now_ts)
        if not res.get('authorized'):
            raise MessagerAuthError(
                res.get('reason') or f'账号「{account}」未获得自动发言授权',
                code=res.get('status') or 'unauthorized',
                uid=res.get('uid') or '',
                account=account,
                jti=res.get('jti') or '',
                retryable=False,
            )
        if cfg is not None:
            self.maybe_schedule_background_sync(cfg)
        return res

    def check_runtime_uid(self, account, real_uid, *, source='runtime', now_ts=None):
        """Gate B: Enforce authoritative real Telegram UID match after login and before sending any message."""
        acc_name = str(account or '').strip()
        clean_uid = try_normalize_uid(real_uid)
        if not clean_uid:
            raise MessagerAuthError(
                f'账号「{acc_name}」已登录但未能读取到真实 Telegram UID，为防误发已安全中止（可稍后重试）',
                code='uid_unreadable',
                uid='',
                account=acc_name,
                retryable=True,
            )
        try:
            write_account_uid_cache(acc_name, clean_uid, source=source, base_dir=self._base_dir)
            self.invalidate_uid_cache(acc_name)
        except Exception as err:
            log.debug('[发言授权] 写入账号「%s」UID 缓存失败：%s', acc_name, err)

        res = self.verify_uid(clean_uid, now_ts=now_ts)
        if not res.get('authorized'):
            raise MessagerAuthError(
                f'账号「{acc_name}」{res.get("reason") or "未获自动发言授权"}',
                code=res.get('status') or 'unauthorized',
                uid=clean_uid,
                account=acc_name,
                jti=res.get('jti') or '',
                retryable=False,
            )
        return {**res, 'account': acc_name}

    @contextmanager
    def _auth_file_lock(self, timeout=5.0):
        # 需在 self._lock 保护下调用；同进程重入直接复用外层跨进程文件锁，避免自锁 5 秒
        if self._auth_lock_depth > 0:
            self._auth_lock_depth += 1
            try:
                yield None
            finally:
                self._auth_lock_depth -= 1
            return
        lock_path = self._base_dir / 'data' / 'locks' / 'messager-auth.lock'
        lock = None
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock = FileLock(lock_path).acquire(timeout=timeout) if hasattr(FileLock, 'acquire') else None
        except Exception as err:
            log.debug('[发言授权] 获取跨进程文件锁未完成，继续降级执行：%s', err)
            lock = None
        self._auth_lock_depth += 1
        try:
            yield lock
        finally:
            self._auth_lock_depth -= 1
            if lock is not None:
                try:
                    lock.release()
                except Exception:
                    pass

    def import_tokens(self, raw_tokens, *, now_ts=None):
        """Verify and merge one or multiple TCML1 tokens atomically without harming existing valid licenses."""
        if isinstance(raw_tokens, str):
            items = [part.strip() for part in re.split(r'[\s,;]+', raw_tokens) if part.strip()]
        elif isinstance(raw_tokens, list):
            items = [str(item).strip() for item in raw_tokens if isinstance(item, str) and item.strip()]
        else:
            raise ValueError('tokens 必须是授权码文本或字符串数组')
        if not items:
            raise ValueError('请粘贴至少一条 TCML1 授权码')
        if len(items) > MAX_LICENSE_TOKENS:
            raise ValueError(f'单次最多导入 {MAX_LICENSE_TOKENS} 条授权码')

        with self._lock, self._auth_file_lock():
            self._lic_cache['sig'] = None
            eff_now, _ = self._effective_now_locked(now_ts)
            lic = self._load_licenses_locked()
            rev = self._load_revocation_locked()
            existing_by_jti = {e['jti']: e for e in lic['entries']}
            imported = []
            duplicates = []
            rejected = []

            for tok in items:
                try:
                    parsed = parse_and_verify_token(tok, public_keys=self._public_keys)
                except ValueError as err:
                    rejected.append({'token_preview': tok[:24] + ('…' if len(tok) > 24 else ''), 'reason': str(err)})
                    continue
                if parsed['jti'] in rev['revoked_jti']:
                    rejected.append({'jti': parsed['jti'], 'reason': f'授权码 {parsed["jti"]} 已被吊销'})
                    continue
                if all(hash_revoked_uid(uid) in rev['revoked_uid_hashes'] for uid in parsed['uids']):
                    rejected.append({'jti': parsed['jti'], 'reason': '该授权码绑定的账号已被吊销授权'})
                    continue
                if not parsed['permanent'] and eff_now >= parsed['exp']:
                    rejected.append({'jti': parsed['jti'], 'reason': f'授权码已于 {_format_utc_date(parsed["exp"])} 过期'})
                    continue
                if parsed['jti'] in existing_by_jti:
                    duplicates.append(parsed['jti'])
                    continue
                existing_by_jti[parsed['jti']] = parsed
                imported.append({
                    'jti': parsed['jti'],
                    'uids': parsed['uids'],
                    'permanent': parsed['permanent'],
                    'expires_at': parsed['exp'],
                    'expires_label': '永久有效' if parsed['permanent'] else _format_utc_date(parsed['exp']),
                    'note': parsed['note'],
                })

            if imported:
                if len(existing_by_jti) > MAX_LICENSE_TOKENS:
                    raise ValueError(f'本地最多保留 {MAX_LICENSE_TOKENS} 条授权码，请先移除旧授权')
                stored = {
                    'v': 1,
                    'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                    'tokens': [{'token': e['token'], 'jti': e['jti']} for e in existing_by_jti.values()],
                }
                self._write_json_with_backup(self._license_file(), stored)
                self._lic_cache['sig'] = None

        return {
            'imported': imported,
            'imported_count': len(imported),
            'skipped_duplicates': duplicates,
            'rejected': rejected,
        }

    def remove_token(self, jti):
        target = str(jti or '').strip()
        if not target:
            raise ValueError('请指定要移除的授权编号 jti')
        with self._lock, self._auth_file_lock():
            self._lic_cache['sig'] = None
            lic = self._load_licenses_locked()
            kept = [e for e in lic['entries'] if e['jti'] != target]
            if len(kept) == len(lic['entries']):
                raise ValueError(f'找不到编号为「{target}」的授权码')
            stored = {
                'v': 1,
                'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'tokens': [{'token': e['token'], 'jti': e['jti']} for e in kept],
            }
            self._write_json_with_backup(self._license_file(), stored)
            self._lic_cache['sig'] = None
        return {'removed_jti': target, 'remaining': len(kept)}

    def _resolve_revocation_url(self, cfg=None):
        custom = str((cfg or {}).get('messager_auth_revocation_url') or '').strip()
        if custom:
            if not _is_allowed_revocation_url(custom):
                raise ValueError('messager_auth_revocation_url 必须是 https:// 或本机回环 URL')
            return custom
        return DEFAULT_REVOCATION_URL

    def sync_revocation(self, cfg=None, *, force=False, timeout=SYNC_HTTP_TIMEOUT):
        """Fetch signed revocation list with proxy fallback and ETag; fail-open on transient network issues."""
        if self._closed:
            return {'ok': True, 'skipped': True, 'reason': 'closed'}
        if not self._sync_enabled and not force:
            return {'ok': True, 'skipped': True, 'reason': 'sync_disabled'}
        if not self._sync_lock.acquire(blocking=force):
            return {'ok': True, 'skipped': True, 'reason': 'already_syncing'}
        try:
            with self._lock:
                if self._closed:
                    return {'ok': True, 'skipped': True, 'reason': 'closed'}
                rev = self._load_revocation_locked()
                now_ts = int(self._wall_ts())
                if not force and rev['synced_at'] > 0 and 0 <= (now_ts - rev['synced_at']) < SYNC_INTERVAL_SECONDS:
                    return {'ok': True, 'skipped': True, 'seq': rev['seq']}
                prev_seq = rev['seq']
                prev_etag = rev['etag']
            url = self._resolve_revocation_url(cfg)
            parsed_url = urllib.parse.urlsplit(url)
            is_loopback = (parsed_url.scheme or '').lower() == 'http' and (parsed_url.hostname or '').lower() in ('127.0.0.1', 'localhost', '::1')
            headers = {'Accept': 'application/json', 'User-Agent': 'telegram-checkin-auth-sync'}
            if prev_etag and prev_seq > 0:
                headers['If-None-Match'] = prev_etag

            def _parse_server_date(hdrs):
                date_hdr = hdrs.get('Date') if hdrs else None
                if not date_hdr:
                    return 0
                try:
                    return int(parsedate_to_datetime(date_hdr).timestamp())
                except Exception:
                    return 0

            last_err = ''
            try:
                resp, _via, _proxy = open_url_with_proxy(
                    url,
                    cfg=None if is_loopback else cfg,
                    candidates=[(None, '直连')] if is_loopback else None,
                    headers=headers,
                    timeout=timeout,
                )
                with resp:
                    status = getattr(resp, 'status', 200)
                    server_ts = _parse_server_date(getattr(resp, 'headers', None))
                    new_etag = str(resp.headers.get('ETag') or '').strip() if getattr(resp, 'headers', None) else ''
                    if status == 304:
                        with self._lock:
                            self._persist_revocation_state_locked(
                                synced_at=now_ts,
                                max_seen_utc=max(now_ts, server_ts),
                                last_error='',
                            )
                        return {'ok': True, 'not_modified': True, 'seq': prev_seq}
                    raw_bytes = resp.read(MAX_REVOCATION_BYTES + 1)
                    if len(raw_bytes) > MAX_REVOCATION_BYTES:
                        raise ValueError('远端吊销列表体积超出安全上限（>2 MiB）')
                    doc = json.loads(raw_bytes.decode('utf-8'))
                    verified = verify_revocation_payload(doc, public_keys=self._public_keys)
                    if verified['seq'] < prev_seq:
                        raise ValueError(f'远端吊销列表版本号回退（{verified["seq"]} < {prev_seq}），已拒绝')
                    with self._lock:
                        self._persist_revocation_state_locked(
                            signed_list=doc,
                            etag=new_etag,
                            synced_at=now_ts,
                            max_seen_utc=max(now_ts, server_ts),
                            last_error='',
                        )
                    return {
                        'ok': True,
                        'updated': True,
                        'seq': verified['seq'],
                        'revoked_jti_count': len(verified['revoked_jti']),
                        'revoked_uid_count': len(verified['revoked_uid_hashes']),
                    }
            except urllib.error.HTTPError as err:
                try:
                    if err.code == 304:
                        server_ts = _parse_server_date(getattr(err, 'headers', None))
                        with self._lock:
                            self._persist_revocation_state_locked(
                                synced_at=now_ts,
                                max_seen_utc=max(now_ts, server_ts),
                                last_error='',
                            )
                        return {'ok': True, 'not_modified': True, 'seq': prev_seq}
                    last_err = f'HTTP {err.code}'
                finally:
                    try:
                        err.close()
                    except Exception:
                        pass
            except Exception as err:
                last_err = str(err)
            with self._lock:
                self._persist_revocation_state_locked(last_error=last_err or '同步失败')
            return {'ok': False, 'seq': prev_seq, 'error': last_err or '无法连接吊销清单接口'}
        except Exception as err:
            with self._lock:
                self._persist_revocation_state_locked(last_error=str(err))
            return {'ok': False, 'seq': self._rev_cache.get('seq', 0), 'error': str(err)}
        finally:
            self._sync_lock.release()

    def maybe_schedule_background_sync(self, cfg=None):
        """Trigger a non-blocking daemon sync at most once per SYNC_INTERVAL_SECONDS (with backoff on failures)."""
        if not self._sync_enabled or self._closed:
            return False
        with self._lock:
            if self._closed or self._bg_sync_running:
                return False
            rev = self._load_revocation_locked()
            now_ts = int(self._wall_ts())
            if rev['synced_at'] > 0 and 0 <= (now_ts - rev['synced_at']) < SYNC_INTERVAL_SECONDS:
                return False
            fail_until = int(getattr(self, '_next_bg_retry_ts', 0) or 0)
            if fail_until > now_ts:
                return False
            self._bg_sync_running = True
            cfg_copy = copy.deepcopy(cfg) if isinstance(cfg, dict) else None

            def _worker():
                res = None
                try:
                    res = self.sync_revocation(cfg_copy, force=False)
                finally:
                    with self._lock:
                        if isinstance(res, dict) and not res.get('ok'):
                            fails = int(getattr(self, '_bg_sync_fails', 0) or 0) + 1
                            self._bg_sync_fails = fails
                            backoff = min(3600, 60 * (2 ** min(fails - 1, 6)))
                            self._next_bg_retry_ts = int(self._wall_ts()) + backoff
                        elif isinstance(res, dict) and res.get('ok') and not res.get('skipped'):
                            self._bg_sync_fails = 0
                            self._next_bg_retry_ts = 0
                        self._bg_sync_running = False
                        if self._bg_thread is threading.current_thread():
                            self._bg_thread = None

            t = threading.Thread(target=_worker, name='messager-auth-sync', daemon=True)
            self._bg_thread = t
            t.start()
        return True

    def shutdown(self, timeout=2.0):
        """Disable further background syncs and wait cleanly for any in-flight sync thread."""
        with self._lock:
            self._closed = True
            self._sync_enabled = False
            t = self._bg_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=max(0.0, float(timeout)))

    def get_status_summary(self, cfg=None, *, now_ts=None):
        """Return O(1) authorization summary for UI, mobile console, and CLI --status."""
        with self._lock:
            eff_now, rollback = self._effective_now_locked(now_ts)
            lic = self._load_licenses_locked()
            rev = self._load_revocation_locked()
            accounts_cfg = (cfg or {}).get('accounts') or []
            acc_map = {}
            authorized_accounts = 0
            known_uid_accounts = 0
            logged_in_accounts = 0
            for acc in accounts_cfg:
                if not isinstance(acc, dict) or not isinstance(acc.get('name'), str):
                    continue
                name = acc['name']
                cached = self._get_cached_uid_locked(name)
                uid = cached['uid'] if cached else ''
                if uid:
                    known_uid_accounts += 1
                    has_login_ev = self._account_has_login_evidence_locked(name)
                    if has_login_ev:
                        logged_in_accounts += 1
                    clean_uid = try_normalize_uid(uid)
                    ver = self._verify_uid_locked(clean_uid, eff_now, rollback) if clean_uid else self.verify_uid(uid, now_ts=eff_now)
                    if ver['authorized']:
                        authorized_accounts += 1
                    acc_map[name] = {
                        'account': name,
                        'uid': uid,
                        'uid_known': True,
                        'logged_in': has_login_ev,
                        'uid_source': cached.get('source', ''),
                        'authorized': ver['authorized'],
                        'status': ver['status'],
                        'jti': ver['jti'],
                        'expires_at': ver['expires_at'],
                        'expires_label': ver['expires_label'],
                        'permanent': ver['permanent'],
                        'note': ver['note'],
                        'reason': ver['reason'],
                    }
                else:
                    has_any = self._has_any_active_license_locked(eff_now)
                    has_login_ev = self._account_has_login_evidence_locked(name)
                    if has_login_ev:
                        logged_in_accounts += 1
                    if has_any and not has_login_ev:
                        status_val = 'not_logged_in'
                        expires_val = '尚未登录'
                        reason_val = f'账号「{name}」尚未扫码登录 Telegram，请先在「账号与规则」完成登录后再识别 UID 与授权'
                    elif has_any:
                        status_val = 'uid_unknown'
                        expires_val = '待识别真实 UID'
                        reason_val = f'账号「{name}」尚未缓存 UID，请点击「识别 UID」或运行一次只读体检后自动核验'
                    else:
                        status_val = 'no_license'
                        expires_val = '未导入授权码'
                        reason_val = f'账号「{name}」尚未授权使用自动发言（签到功能不受限制）'
                    acc_map[name] = {
                        'account': name,
                        'uid': '',
                        'uid_known': False,
                        'logged_in': bool(has_login_ev),
                        'uid_source': '',
                        'authorized': False,
                        'status': status_val,
                        'jti': '',
                        'expires_at': 0,
                        'expires_label': expires_val,
                        'permanent': False,
                        'note': '',
                        'reason': reason_val,
                    }

            licenses_out = []
            for entry in lic['entries']:
                is_revoked_jti = entry['jti'] in rev['revoked_jti']
                is_revoked_uids = bool(entry['uids']) and all(
                    hash_revoked_uid(u) in rev['revoked_uid_hashes'] for u in entry['uids']
                )
                is_expired = (not entry['permanent']) and eff_now >= entry['exp']
                is_future = _is_not_yet_valid(entry, eff_now)
                if is_revoked_jti or is_revoked_uids:
                    st = 'revoked'
                elif is_expired:
                    st = 'expired'
                elif is_future:
                    st = 'not_yet_valid'
                else:
                    st = 'active'
                licenses_out.append({
                    'jti': entry['jti'],
                    'kid': entry['kid'],
                    'uids': list(entry['uids']),
                    'iat': entry['iat'],
                    'nbf': entry['nbf'],
                    'exp': entry['exp'],
                    'permanent': entry['permanent'],
                    'expires_label': '永久有效' if entry['permanent'] else _format_utc_date(entry['exp']),
                    'note': entry['note'],
                    'status': st,
                })

            return {
                'enforced': True,
                'accounts': acc_map,
                'account_count': len(acc_map),
                'logged_in_account_count': logged_in_accounts,
                'authorized_count': authorized_accounts,
                'known_uid_count': known_uid_accounts,
                'has_any_active_license': self._has_any_active_license_locked(eff_now),
                'license_count': len(licenses_out),
                'licenses': licenses_out,
                'corrupted_license_file': lic['corrupted'],
                'clock_rollback_detected': rollback,
                'revocation': {
                    'seq': rev['seq'],
                    'synced_at': rev['synced_at'],
                    'synced_label': _format_utc(rev['synced_at']) if rev['synced_at'] else '尚未同步（默认离线验签）',
                    'revoked_jti_count': len(rev['revoked_jti']),
                    'revoked_uid_count': len(rev['revoked_uid_hashes']),
                    'last_error': rev['last_error'],
                },
            }
