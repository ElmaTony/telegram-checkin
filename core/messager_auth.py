"""Hybrid Ed25519 offline authorization and async signed revocation verification for group messager."""
import copy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import logging
import re
import threading
import time
import urllib.error
from pathlib import Path

from . import BASE_DIR as CORE_BASE_DIR
from .config import safe_name
from .ed25519 import b64u_decode, verify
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


def uid_cache_path(account, base_dir=None):
    root = Path(base_dir).resolve() if base_dir is not None else CORE_BASE_DIR.resolve()
    sname = safe_name(account)
    return root / 'data' / 'web_profiles' / f'{sname}.uid.json'


def read_account_uid_cache(account, base_dir=None):
    try:
        path = uid_cache_path(account, base_dir=base_dir)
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


def write_account_uid_cache(account, uid, *, source='', base_dir=None):
    clean_uid = normalize_uid(uid)
    path = uid_cache_path(account, base_dir=base_dir)
    clean_source = str(source or '').strip()[:64]
    existing = read_account_uid_cache(account, base_dir=base_dir)
    if existing and existing.get('uid') == clean_uid and (not clean_source or existing.get('source') == clean_source):
        return existing
    payload = {
        'uid': clean_uid,
        'source': clean_source,
        'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }
    atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2))
    return payload


def clear_account_uid_cache(account, base_dir=None):
    try:
        path = uid_cache_path(account, base_dir=base_dir)
        path.unlink(missing_ok=True)
    except (ValueError, OSError):
        pass


def _is_allowed_revocation_url(url):
    text = str(url or '').strip()
    if not text or any(c in text for c in ('\r', '\n', '\t', ' ')):
        return False
    low = text.lower()
    if low.startswith('https://'):
        return True
    if low.startswith(('http://127.0.0.1:', 'http://127.0.0.1/', 'http://localhost:', 'http://localhost/')):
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

    def _load_revocation_locked(self):
        path = self._revocation_cache_file()
        bak = path.with_suffix(path.suffix + '.bak')
        sig = (self._file_sig(path), self._file_sig(bak))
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
            etag = str(raw_doc.get('etag') or '').strip()
            raw_synced = raw_doc.get('synced_at')
            raw_max_seen = raw_doc.get('max_seen_utc')
            synced_at = int(raw_synced) if isinstance(raw_synced, int) and not isinstance(raw_synced, bool) else 0
            max_seen_utc = int(raw_max_seen) if isinstance(raw_max_seen, int) and not isinstance(raw_max_seen, bool) else 0
            last_error = str(raw_doc.get('last_error') or '').strip()[:240]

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
        existing, _ = self._read_json_with_backup(path)
        doc = dict(existing) if isinstance(existing, dict) else {}
        if signed_list is not ...:
            doc['signed_list'] = signed_list
        if etag is not None:
            doc['etag'] = str(etag)
        if synced_at is not None:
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

    def _effective_now_locked(self, now_ts=None):
        if now_ts is not None:
            return int(now_ts), False
        wall = int(self._wall_ts())
        rev = self._load_revocation_locked()
        max_seen = int(rev.get('max_seen_utc') or 0)
        if max_seen > 0 and wall < max_seen - CLOCK_SKEW_TOLERANCE:
            return max_seen - CLOCK_SKEW_TOLERANCE, True
        if wall > max_seen + MAX_CLOCK_PERSIST_INTERVAL:
            self._persist_revocation_state_locked(max_seen_utc=wall)
        return wall, False

    def _get_cached_uid_locked(self, account):
        try:
            path = uid_cache_path(account, base_dir=self._base_dir)
        except ValueError:
            return None
        key = path.name.casefold()
        sig = self._file_sig(path)
        cached = self._uid_caches.get(key)
        if cached is not None and cached['sig'] == sig:
            return cached['data']
        data = read_account_uid_cache(account, base_dir=self._base_dir) if sig is not None else None
        self._uid_caches[key] = {'sig': sig, 'data': data}
        return data

    def invalidate_uid_cache(self, account=None):
        with self._lock:
            if account is None:
                self._uid_caches.clear()
                return
            try:
                key = uid_cache_path(account, base_dir=self._base_dir).name.casefold()
                self._uid_caches.pop(key, None)
            except ValueError:
                self._uid_caches.clear()

    def invalidate_all_caches(self):
        """Reset all in-memory license, revocation, and account UID caches."""
        with self._lock:
            if isinstance(self._lic_cache, dict):
                self._lic_cache['sig'] = None
            if isinstance(self._rev_cache, dict):
                self._rev_cache['sig'] = None
            self._uid_caches.clear()

    def _has_any_active_license_locked(self, eff_now):
        lic = self._load_licenses_locked()
        rev = self._load_revocation_locked()
        rev_jtis = rev['revoked_jti']
        rev_hashes = rev['revoked_uid_hashes']
        for entry in lic['entries']:
            if entry['jti'] in rev_jtis:
                continue
            if entry['nbf'] <= eff_now and (entry['permanent'] or eff_now < entry['exp']):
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
            elif eff_now < entry['nbf']:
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

        with self._lock:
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
        with self._lock:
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
                if not force and rev['synced_at'] > 0 and (now_ts - rev['synced_at']) < SYNC_INTERVAL_SECONDS:
                    return {'ok': True, 'skipped': True, 'seq': rev['seq']}
                prev_seq = rev['seq']
                prev_etag = rev['etag']
            url = self._resolve_revocation_url(cfg)
            low_url = url.lower()
            is_loopback = low_url.startswith(('http://127.0.0.1:', 'http://127.0.0.1/', 'http://localhost:', 'http://localhost/'))
            headers = {'Accept': 'application/json', 'User-Agent': 'telegram-checkin-auth-sync'}
            if prev_etag:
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
        """Trigger a non-blocking daemon sync at most once per SYNC_INTERVAL_SECONDS."""
        if not self._sync_enabled or self._closed:
            return False
        with self._lock:
            if self._closed or self._bg_sync_running:
                return False
            rev = self._load_revocation_locked()
            now_ts = int(self._wall_ts())
            if rev['synced_at'] > 0 and (now_ts - rev['synced_at']) < SYNC_INTERVAL_SECONDS:
                return False
            self._bg_sync_running = True
            cfg_copy = copy.deepcopy(cfg) if isinstance(cfg, dict) else None

            def _worker():
                try:
                    self.sync_revocation(cfg_copy, force=False)
                finally:
                    with self._lock:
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
            for acc in accounts_cfg:
                if not isinstance(acc, dict) or not isinstance(acc.get('name'), str):
                    continue
                name = acc['name']
                cached = self._get_cached_uid_locked(name)
                uid = cached['uid'] if cached else ''
                if uid:
                    known_uid_accounts += 1
                    clean_uid = try_normalize_uid(uid)
                    ver = self._verify_uid_locked(clean_uid, eff_now, rollback) if clean_uid else self.verify_uid(uid, now_ts=eff_now)
                    if ver['authorized']:
                        authorized_accounts += 1
                    acc_map[name] = {
                        'account': name,
                        'uid': uid,
                        'uid_known': True,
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
                    acc_map[name] = {
                        'account': name,
                        'uid': '',
                        'uid_known': False,
                        'uid_source': '',
                        'authorized': False,
                        'status': 'uid_unknown' if has_any else 'no_license',
                        'jti': '',
                        'expires_at': 0,
                        'expires_label': '待识别真实 UID' if has_any else '未导入授权码',
                        'permanent': False,
                        'note': '',
                        'reason': (
                            f'账号「{name}」尚未缓存 UID，请点击「识别 UID」或运行一次只读体检后自动核验'
                            if has_any
                            else f'账号「{name}」尚未授权使用自动发言（签到功能不受限制）'
                        ),
                    }

            licenses_out = []
            for entry in lic['entries']:
                is_revoked_jti = entry['jti'] in rev['revoked_jti']
                is_revoked_uids = bool(entry['uids']) and all(
                    hash_revoked_uid(u) in rev['revoked_uid_hashes'] for u in entry['uids']
                )
                is_expired = (not entry['permanent']) and eff_now >= entry['exp']
                is_future = eff_now < entry['nbf']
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
