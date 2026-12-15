"""Deterministic Ed25519 test authorization helpers (no production bypass)."""
from contextlib import contextmanager
import json
import time
from pathlib import Path
from unittest.mock import patch

from core import ed25519, messager_auth
from core.storage import atomic_write

# 仅用于单元测试的确定性 32 字节 Ed25519 种子，与任何生产私钥无关
TEST_KID = 'test-k1'
TEST_SEED = b'tc-unit-test-ed25519-seed-key01!'
assert len(TEST_SEED) == 32
TEST_PUBLIC_KEY_B64 = ed25519.b64u_encode(ed25519.public_key_from_seed(TEST_SEED))

TEST_KID_2 = 'test-k2'
TEST_SEED_2 = b'tc-unit-test-ed25519-seed-key02!'
assert len(TEST_SEED_2) == 32
TEST_PUBLIC_KEY_2_B64 = ed25519.b64u_encode(ed25519.public_key_from_seed(TEST_SEED_2))

TEST_PUBLIC_KEYS = {
    TEST_KID: TEST_PUBLIC_KEY_B64,
    TEST_KID_2: TEST_PUBLIC_KEY_2_B64,
}


def deterministic_test_uid(account, index=0):
    """Return a deterministic numeric Telegram-like UID for anonymous test account names."""
    acc = str(account or f'acc{index}')
    digest = sum((i + 1) * ord(ch) for i, ch in enumerate(acc)) + index * 997
    return str(700000000 + (digest % 199999999))


def make_test_token(
    uids,
    *,
    kid=TEST_KID,
    seed=TEST_SEED,
    jti='',
    scope=('messager',),
    iat=None,
    nbf=0,
    exp=0,
    note='unit-test',
):
    """Generate a validly signed TCML1 token using deterministic test Ed25519 keys."""
    now = int(time.time()) if iat is None else int(iat)
    if isinstance(uids, (str, int)):
        uid_list = [messager_auth.normalize_uid(uids)]
    else:
        uid_list = [messager_auth.normalize_uid(u) for u in uids]
    tok_jti = str(jti or f'test_{now}_{uid_list[0]}')
    payload = {
        'v': 1,
        'kid': str(kid),
        'jti': tok_jti,
        'scope': list(scope),
        'uids': uid_list,
        'iat': now,
        'nbf': int(nbf),
        'exp': int(exp),
        'note': str(note or '')[:80],
    }
    payload_b64 = ed25519.b64u_encode(messager_auth.canonical_json_bytes(payload))
    signing_input = f'{messager_auth.TOKEN_PREFIX}.{payload_b64}'.encode('ascii')
    sig_b64 = ed25519.b64u_encode(ed25519.sign(seed, signing_input))
    return f'{messager_auth.TOKEN_PREFIX}.{payload_b64}.{sig_b64}'


def make_test_revocation(
    *,
    seq=1,
    revoked_jti=(),
    revoked_uids=(),
    revoked_uid_hashes=(),
    issued_at=None,
    valid_until=None,
    kid=TEST_KID,
    seed=TEST_SEED,
):
    """Generate a validly signed revocation list payload using deterministic test Ed25519 keys."""
    now = int(time.time()) if issued_at is None else int(issued_at)
    hashes = {str(h).strip().lower() for h in revoked_uid_hashes if h}
    for uid in revoked_uids:
        hashes.add(messager_auth.hash_revoked_uid(uid))
    body = {
        'v': 1,
        'kid': str(kid),
        'seq': int(seq),
        'issued_at': now,
        'valid_until': (now + 30 * 86400) if valid_until is None else int(valid_until),
        'revoked_jti': sorted({str(j).strip() for j in revoked_jti if j}),
        'revoked_uid_hashes': sorted(hashes),
    }
    sig_b64 = ed25519.b64u_encode(ed25519.sign(seed, messager_auth.canonical_json_bytes(body)))
    return {**body, 'sig': sig_b64}


def grant_test_messager_auth(
    base_dir,
    accounts,
    *,
    uid_map=None,
    exp=0,
    nbf=0,
    iat=None,
    jti='',
    kid=TEST_KID,
    seed=TEST_SEED,
    note='unit-test',
    append=False,
):
    """Write real signed TCML1 license and .uid.json files for test accounts under base_dir."""
    root = Path(base_dir).resolve()
    resolved_uids = {}
    uid_list = []
    for idx, acc in enumerate(accounts):
        acc_name = str(acc).strip()
        if not acc_name:
            continue
        uid = str((uid_map or {}).get(acc_name) or deterministic_test_uid(acc_name, idx))
        resolved_uids[acc_name] = uid
        uid_list.append(uid)
        messager_auth.write_account_uid_cache(acc_name, uid, source='test_fixture', base_dir=root)

    if not uid_list:
        uid_list = [deterministic_test_uid('DefaultTester', 0)]

    token = make_test_token(
        uid_list,
        kid=kid,
        seed=seed,
        jti=jti or f't_{uid_list[0]}_{len(uid_list)}',
        iat=iat,
        nbf=nbf,
        exp=exp,
        note=note,
    )
    lic_path = root / 'data' / 'messager-license.json'
    tokens_list = []
    if append and lic_path.is_file():
        try:
            existing = json.loads(lic_path.read_text(encoding='utf-8'))
            if isinstance(existing, dict) and isinstance(existing.get('tokens'), list):
                tokens_list = list(existing['tokens'])
        except (OSError, ValueError):
            tokens_list = []
    tokens_list.append({'token': token, 'added_at': '2026-12-15T00:00:00Z'})
    lic_doc = {'version': 1, 'tokens': tokens_list}
    text = json.dumps(lic_doc, ensure_ascii=False, indent=2)
    atomic_write(lic_path, text)
    atomic_write(lic_path.with_suffix('.json.bak'), text)
    return {'token': token, 'uids': resolved_uids}


class _CompositePatcher:
    """Apply public test key override plus background-sync suppression uniformly."""

    def __init__(self):
        self._patchers = [
            patch.dict(messager_auth.OFFICIAL_PUBLIC_KEYS, TEST_PUBLIC_KEYS, clear=True),
            patch.object(messager_auth.MessagerAuthService, 'maybe_schedule_background_sync', return_value=False),
        ]

    def start(self):
        for p in self._patchers:
            p.start()
        return self

    def stop(self):
        for p in reversed(self._patchers):
            p.stop()

    def __enter__(self):
        return self.start()

    def __exit__(self, *args):
        self.stop()


def public_key_patcher():
    """Return an unstarted patcher overriding OFFICIAL_PUBLIC_KEYS and suppressing wild test network syncs."""
    return _CompositePatcher()


@contextmanager
def patched_test_auth(base_dir, accounts, **kwargs):
    """Context manager granting real signed test licenses and overriding OFFICIAL_PUBLIC_KEYS."""
    with public_key_patcher():
        info = grant_test_messager_auth(base_dir, accounts, **kwargs)
        yield info
