"""Local maintainer CLI to initialize Ed25519 keys, issue TCML1 tokens, and manage signed revocation lists."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.ed25519 import b64u_decode, b64u_encode, generate_keypair, public_key_from_seed, sign, verify
from core.storage import atomic_write

DEFAULT_ISSUER_DIR = ROOT / 'data' / 'auth-issuer'
DEFAULT_KEY_FILE = DEFAULT_ISSUER_DIR / 'issuer.key.json'
DEFAULT_LEDGER_FILE = DEFAULT_ISSUER_DIR / 'issued-ledger.json'
DEFAULT_REVOCATIONS_FILE = DEFAULT_ISSUER_DIR / 'revocations.json'
TOKEN_PREFIX = 'TCML1'
REVOCATION_UID_SALT = 'tcml-revoke-v1:'
_UID_RE = re.compile(r'^[1-9]\d{4,19}$')


def normalize_uid(raw):
    text = str(raw or '').strip()
    if not _UID_RE.fullmatch(text):
        raise ValueError(f'无效 Telegram 数字 UID「{raw}」（需为 5–20 位纯正整数）')
    return text


def hash_revoked_uid(uid):
    return hashlib.sha256((REVOCATION_UID_SALT + normalize_uid(uid)).encode('utf-8')).hexdigest()


def canonical_json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')


def _parse_utc_timestamp(raw):
    text = str(raw or '').strip()
    if not text:
        raise ValueError('时间不能为空')
    if re.fullmatch(r'\d+', text):
        return int(text)
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
        dt = datetime.strptime(text, '%Y-%m-%d').replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _load_json(path, default):
    p = Path(path)
    if not p.is_file():
        return default
    data = json.loads(p.read_text(encoding='utf-8'))
    return data if isinstance(data, type(default)) else default


def _chmod_owner_only(path):
    if os.name == 'posix':
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def init_key(key_file=DEFAULT_KEY_FILE, *, kid='k1', force=False):
    path = Path(key_file)
    clean_kid = str(kid or '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,16}', clean_kid):
        raise ValueError('kid 仅允许 1–16 位字母、数字、下划线或短横线')
    if path.exists() and not force:
        raise RuntimeError(f'私钥文件已存在（{path}），为防覆盖导致已发授权全部失效，如需重建请显式传入 --force')
    seed, pub = generate_keypair()
    pub_b64 = b64u_encode(pub)
    payload = {
        'format': 'TCML_PRIVATE_KEY',
        'kid': clean_kid,
        'private_seed_b64': b64u_encode(seed),
        'public_key_b64': pub_b64,
        'created_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2))
    _chmod_owner_only(path)
    return {'kid': clean_kid, 'public_key_b64': pub_b64, 'key_file': str(path)}


def load_key(key_file=DEFAULT_KEY_FILE):
    path = Path(key_file)
    if not path.is_file():
        raise FileNotFoundError(f'找不到签发私钥文件：{path}；请先执行 init-key')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('format') != 'TCML_PRIVATE_KEY':
        raise ValueError('私钥文件格式无效')
    seed = b64u_decode(str(data.get('private_seed_b64') or ''))
    if len(seed) != 32:
        raise ValueError('私钥种子长度无效')
    pub = public_key_from_seed(seed)
    pub_b64 = b64u_encode(pub)
    if data.get('public_key_b64') and data['public_key_b64'] != pub_b64:
        raise ValueError('私钥文件中的公钥与私钥种子不匹配')
    return {
        'kid': str(data.get('kid') or 'k1'),
        'seed': seed,
        'public_key': pub,
        'public_key_b64': pub_b64,
    }


def issue_token(
    uids_raw,
    *,
    days=None,
    forever=False,
    note='',
    nbf=None,
    jti=None,
    key_file=DEFAULT_KEY_FILE,
    ledger_file=DEFAULT_LEDGER_FILE,
    now_ts=None,
):
    if bool(forever) == (days is not None):
        raise ValueError('必须且只能二选一指定 --days 或 --forever')
    if days is not None and (isinstance(days, bool) or int(days) < 1):
        raise ValueError('--days 必须是大于等于 1 的整数')
    items = uids_raw if isinstance(uids_raw, (list, tuple)) else re.split(r'[\s,;]+', str(uids_raw or '').strip())
    uids = list(dict.fromkeys(normalize_uid(item) for item in items if str(item or '').strip()))
    if not uids:
        raise ValueError('请提供至少一个有效的 Telegram 数字 UID')
    key = load_key(key_file)
    iat = int(now_ts if now_ts is not None else time.time())
    nbf_ts = _parse_utc_timestamp(nbf) if nbf is not None else iat
    exp_ts = 0 if forever else (max(iat, nbf_ts) + int(days) * 86400)
    token_jti = str(jti or f'lic_{secrets.token_hex(6)}').strip()
    if not re.fullmatch(r'[A-Za-z0-9_.-]{4,64}', token_jti):
        raise ValueError('jti 格式无效')
    payload = {
        'v': 1,
        'kid': key['kid'],
        'jti': token_jti,
        'uids': uids,
        'scope': ['messager'],
        'iat': iat,
        'nbf': nbf_ts,
        'exp': exp_ts,
    }
    clean_note = str(note or '').strip()[:80]
    if clean_note:
        payload['note'] = clean_note
    payload_b64 = b64u_encode(canonical_json_bytes(payload))
    signing_input = f'{TOKEN_PREFIX}.{payload_b64}'.encode('ascii')
    sig_b64 = b64u_encode(sign(key['seed'], signing_input))
    token = f'{TOKEN_PREFIX}.{payload_b64}.{sig_b64}'

    ledger = _load_json(ledger_file, {'issued': []})
    issued = ledger.setdefault('issued', [])
    if not isinstance(issued, list):
        issued = []
        ledger['issued'] = issued
    issued.append({
        'jti': token_jti,
        'kid': key['kid'],
        'uids': uids,
        'iat': iat,
        'nbf': nbf_ts,
        'exp': exp_ts,
        'note': clean_note,
        'issued_at': datetime.fromtimestamp(iat, timezone.utc).isoformat(timespec='seconds'),
    })
    Path(ledger_file).parent.mkdir(parents=True, exist_ok=True)
    atomic_write(Path(ledger_file), json.dumps(ledger, ensure_ascii=False, indent=2))
    return {'token': token, 'payload': payload}


def verify_token_offline(token, *, public_keys=None):
    parts = str(token or '').strip().split('.')
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        raise ValueError('授权码前缀或格式无效（应为 TCML1.<payload>.<sig>）')
    payload_bytes = b64u_decode(parts[1])
    sig_bytes = b64u_decode(parts[2])
    payload = json.loads(payload_bytes.decode('utf-8'))
    if not isinstance(payload, dict) or payload.get('v') != 1:
        raise ValueError('不支持的授权码版本')
    kid = str(payload.get('kid') or '')
    keys_map = dict(public_keys or {})
    if kid not in keys_map:
        raise ValueError(f'未知签名公钥 kid「{kid}」')
    pub = b64u_decode(keys_map[kid])
    signing_input = f'{TOKEN_PREFIX}.{parts[1]}'.encode('ascii')
    if not verify(pub, signing_input, sig_bytes):
        raise ValueError('授权码数字签名无效')
    return payload


def add_revocations(
    *,
    jtis=(),
    uids=(),
    reason='',
    revocations_file=DEFAULT_REVOCATIONS_FILE,
    now_ts=None,
):
    store = _load_json(revocations_file, {'last_seq': 0, 'revoked_jti': [], 'revoked_uid_hashes': [], 'records': []})
    revoked_jti = set(str(x).strip() for x in (store.get('revoked_jti') or []) if str(x).strip())
    revoked_hashes = set(str(x).strip() for x in (store.get('revoked_uid_hashes') or []) if str(x).strip())
    records = list(store.get('records') or [])
    ts = int(now_ts if now_ts is not None else time.time())
    clean_reason = str(reason or '').strip()[:120]

    added_jti = []
    for raw_jti in jtis or ():
        item = str(raw_jti or '').strip()
        if not item:
            continue
        if item not in revoked_jti:
            revoked_jti.add(item)
            added_jti.append(item)
            records.append({'type': 'jti', 'value': item, 'reason': clean_reason, 'at': ts})

    added_hashes = []
    for raw_uid in uids or ():
        text = str(raw_uid or '').strip()
        if not text:
            continue
        uhash = hash_revoked_uid(text)
        if uhash not in revoked_hashes:
            revoked_hashes.add(uhash)
            added_hashes.append(uhash)
            records.append({'type': 'uid_hash', 'value': uhash, 'reason': clean_reason, 'at': ts})

    if not added_jti and not added_hashes and (jtis or uids):
        pass
    elif not jtis and not uids:
        raise ValueError('请至少提供一个 --jti 或 --uid')

    store['revoked_jti'] = sorted(revoked_jti)
    store['revoked_uid_hashes'] = sorted(revoked_hashes)
    store['records'] = records
    Path(revocations_file).parent.mkdir(parents=True, exist_ok=True)
    atomic_write(Path(revocations_file), json.dumps(store, ensure_ascii=False, indent=2))
    return {
        'added_jti': added_jti,
        'added_uid_hashes': added_hashes,
        'total_revoked_jti': len(store['revoked_jti']),
        'total_revoked_uid_hashes': len(store['revoked_uid_hashes']),
    }


def export_revocation_list(
    out_path,
    *,
    seq=None,
    valid_days=30,
    key_file=DEFAULT_KEY_FILE,
    revocations_file=DEFAULT_REVOCATIONS_FILE,
    now_ts=None,
):
    key = load_key(key_file)
    store = _load_json(revocations_file, {'last_seq': 0, 'revoked_jti': [], 'revoked_uid_hashes': [], 'records': []})
    existing_out_seq = 0
    out_file = Path(out_path)
    if out_file.is_file():
        try:
            old = json.loads(out_file.read_text(encoding='utf-8'))
            if isinstance(old, dict) and isinstance(old.get('seq'), int):
                existing_out_seq = old['seq']
        except (OSError, ValueError):
            pass
    prev_seq = max(int(store.get('last_seq') or 0), existing_out_seq)
    next_seq = int(seq) if seq is not None else (prev_seq + 1)
    if next_seq < 1 or next_seq <= existing_out_seq:
        raise ValueError(f'吊销列表版本号 seq 必须严格递增（当前已有 seq={existing_out_seq}，传入={next_seq}）')
    ts = int(now_ts if now_ts is not None else time.time())
    body = {
        'v': 1,
        'kid': key['kid'],
        'seq': next_seq,
        'issued_at': ts,
        'valid_until': (ts + int(valid_days) * 86400) if int(valid_days) > 0 else 0,
        'revoked_jti': sorted({str(x).strip() for x in (store.get('revoked_jti') or []) if str(x).strip()}),
        'revoked_uid_hashes': sorted({str(x).strip() for x in (store.get('revoked_uid_hashes') or []) if str(x).strip()}),
    }
    sig_b64 = b64u_encode(sign(key['seed'], canonical_json_bytes(body)))
    signed_doc = {**body, 'sig': sig_b64}
    out_file.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(out_file, json.dumps(signed_doc, ensure_ascii=False, indent=2))
    store['last_seq'] = next_seq
    Path(revocations_file).parent.mkdir(parents=True, exist_ok=True)
    atomic_write(Path(revocations_file), json.dumps(store, ensure_ascii=False, indent=2))
    return {'out': str(out_file), 'seq': next_seq, 'revoked_jti': len(body['revoked_jti']), 'revoked_uid_hashes': len(body['revoked_uid_hashes'])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_init = sub.add_parser('init-key', help='初始化本地 Ed25519 签发密钥对')
    p_init.add_argument('--kid', default='k1')
    p_init.add_argument('--key-file', default=str(DEFAULT_KEY_FILE))
    p_init.add_argument('--force', action='store_true')

    p_issue = sub.add_parser('issue', help='按真实 Telegram 数字 UID 签发自动发言授权码')
    p_issue.add_argument('--uids', required=True, help='逗号分隔的数字 UID 列表')
    dur = p_issue.add_mutually_exclusive_group(required=True)
    dur.add_argument('--days', type=int, help='有效天数')
    dur.add_argument('--forever', action='store_true', help='永久有效')
    p_issue.add_argument('--note', default='')
    p_issue.add_argument('--nbf', default=None)
    p_issue.add_argument('--jti', default=None)
    p_issue.add_argument('--key-file', default=str(DEFAULT_KEY_FILE))
    p_issue.add_argument('--ledger', default=str(DEFAULT_LEDGER_FILE))

    p_verify = sub.add_parser('verify', help='离线校验授权码与签名')
    p_verify.add_argument('token')
    p_verify.add_argument('--pub', default=None)
    p_verify.add_argument('--key-file', default=str(DEFAULT_KEY_FILE))

    p_revoke = sub.add_parser('revoke', help='登记待吊销的 jti 或 UID（UID 仅保存隐私哈希）')
    p_revoke.add_argument('--jti', action='append', default=[])
    p_revoke.add_argument('--uid', action='append', default=[])
    p_revoke.add_argument('--reason', default='')
    p_revoke.add_argument('--revocations', default=str(DEFAULT_REVOCATIONS_FILE))

    p_exp = sub.add_parser('export-revocation', help='导出已签名的公开吊销列表 JSON')
    p_exp.add_argument('--out', default=str(ROOT / 'auth' / 'revocation.json'))
    p_exp.add_argument('--seq', type=int, default=None)
    p_exp.add_argument('--valid-days', type=int, default=30)
    p_exp.add_argument('--key-file', default=str(DEFAULT_KEY_FILE))
    p_exp.add_argument('--revocations', default=str(DEFAULT_REVOCATIONS_FILE))

    args = parser.parse_args()
    if args.cmd == 'init-key':
        res = init_key(args.key_file, kid=args.kid, force=args.force)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == 'issue':
        res = issue_token(
            args.uids,
            days=args.days,
            forever=args.forever,
            note=args.note,
            nbf=args.nbf,
            jti=args.jti,
            key_file=args.key_file,
            ledger_file=args.ledger,
        )
        print(res['token'])
        print(json.dumps(res['payload'], ensure_ascii=False, indent=2))
    elif args.cmd == 'verify':
        keys = {}
        if args.pub:
            keys['k1'] = args.pub
            try:
                parts = args.token.strip().split('.')
                raw = json.loads(b64u_decode(parts[1]).decode('utf-8'))
                if isinstance(raw, dict) and raw.get('kid'):
                    keys[str(raw['kid'])] = args.pub
            except Exception:
                pass
        elif Path(args.key_file).is_file():
            k = load_key(args.key_file)
            keys[k['kid']] = k['public_key_b64']
        else:
            from core.messager_auth import OFFICIAL_PUBLIC_KEYS
            keys.update(OFFICIAL_PUBLIC_KEYS)
        print(json.dumps(verify_token_offline(args.token, public_keys=keys), ensure_ascii=False, indent=2))
    elif args.cmd == 'revoke':
        res = add_revocations(jtis=args.jti, uids=args.uid, reason=args.reason, revocations_file=args.revocations)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == 'export-revocation':
        res = export_revocation_list(
            args.out,
            seq=args.seq,
            valid_days=args.valid_days,
            key_file=args.key_file,
            revocations_file=args.revocations,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
