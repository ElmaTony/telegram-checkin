"""Pure-Python RFC 8032 Ed25519 signature verification and signing using stdlib only."""
import base64
import hashlib
import hmac
import re
import secrets

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493


def _inv(x):
    return pow(x, _P - 2, _P)


_D = (-121665 * _inv(121666)) % _P
_D2 = (2 * _D) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _recover_x(y, sign):
    if y >= _P:
        raise ValueError('无效的 Ed25519 y 坐标')
    y2 = (y * y) % _P
    u = (y2 - 1) % _P
    v = (_D * y2 + 1) % _P
    v3 = (v * v * v) % _P
    v7 = (v3 * v3 * v) % _P
    x = (u * v3 * pow((u * v7) % _P, (_P - 5) // 8, _P)) % _P
    vx2 = (v * x * x) % _P
    if vx2 == u:
        pass
    elif vx2 == (-u) % _P:
        x = (x * _I) % _P
    else:
        raise ValueError('点不在 Edwards25519 曲线上')
    if x == 0 and sign:
        raise ValueError('无效的零点符号位')
    if (x & 1) != sign:
        x = _P - x
    return x


_BY = (4 * _inv(5)) % _P
_BX = _recover_x(_BY, 0)
_BASE_POINT = (_BX, _BY, 1, (_BX * _BY) % _P)
_IDENTITY = (0, 1, 1, 0)


def _point_add(p, q):
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (t1 * _D2 * t2) % _P
    d = (z1 * 2 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _point_double(p):
    x1, y1, z1, _ = p
    a = (x1 * x1) % _P
    b = (y1 * y1) % _P
    c = (2 * z1 * z1) % _P
    d = (-a) % _P
    s = (x1 + y1) % _P
    e = ((s * s) - a - b) % _P
    g = (d + b) % _P
    f = (g - c) % _P
    h = (d - b) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _point_mul(scalar, point):
    if scalar <= 0:
        return _IDENTITY
    acc = _IDENTITY
    cur = point
    k = scalar
    while k:
        if k & 1:
            acc = _point_add(acc, cur)
        k >>= 1
        if k:
            cur = _point_double(cur)
    return acc


def _point_compress(point):
    x, y, z, _ = point
    zinv = _inv(z)
    xp = (x * zinv) % _P
    yp = (y * zinv) % _P
    return (yp | ((xp & 1) << 255)).to_bytes(32, 'little')


def _point_decompress(encoded):
    if not isinstance(encoded, (bytes, bytearray)) or len(encoded) != 32:
        raise ValueError('压缩点长度必须为 32 字节')
    val = int.from_bytes(encoded, 'little')
    sign = (val >> 255) & 1
    y = val & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    return (x, y, 1, (x * y) % _P)


def _secret_expand(seed_32b):
    if not isinstance(seed_32b, (bytes, bytearray)) or len(seed_32b) != 32:
        raise ValueError('Ed25519 私钥种子必须为 32 字节')
    digest = hashlib.sha512(bytes(seed_32b)).digest()
    a = int.from_bytes(digest[:32], 'little')
    a &= (1 << 255) - 8
    a |= 1 << 254
    return a, digest[32:]


_B64U_RE = re.compile(r'^[A-Za-z0-9_-]+={0,2}$')


def b64u_encode(data):
    """Encode raw bytes to unpadded URL-safe Base64 ASCII string."""
    return base64.urlsafe_b64encode(bytes(data)).rstrip(b'=').decode('ascii')


def b64u_decode(text):
    """Decode unpadded or padded URL-safe Base64 string strictly."""
    if not isinstance(text, str) or not text:
        raise ValueError('Base64Url 内容不能为空')
    raw = text.strip()
    if not _B64U_RE.match(raw):
        raise ValueError('非法的 Base64Url 字符')
    unpadded = raw.rstrip('=')
    if not unpadded or len(raw) - len(unpadded) > 2:
        raise ValueError('非法的 Base64Url 填充')
    if '=' in raw:
        if len(raw) % 4 != 0:
            raise ValueError('非法的 Base64Url 填充长度')
    else:
        pad_len = (-len(raw)) % 4
        if pad_len == 3:
            raise ValueError('非法的 Base64Url 长度')
        raw = raw + ('=' * pad_len)
    try:
        return base64.urlsafe_b64decode(raw)
    except Exception as err:
        raise ValueError(f'Base64Url 解码失败：{err}') from err


def public_key_from_seed(seed_32b):
    """Derive 32-byte Ed25519 public key from a 32-byte private seed."""
    scalar, _ = _secret_expand(seed_32b)
    return _point_compress(_point_mul(scalar, _BASE_POINT))


def generate_keypair():
    """Generate a fresh cryptographically random (seed_32b, pub_32b) pair."""
    seed = secrets.token_bytes(32)
    return seed, public_key_from_seed(seed)


def sign(seed_32b, message):
    """Sign message bytes with 32-byte Ed25519 private seed, returning 64-byte signature."""
    if not isinstance(message, (bytes, bytearray)):
        raise TypeError('待签名消息必须是字节串')
    msg = bytes(message)
    scalar, prefix = _secret_expand(seed_32b)
    pub = _point_compress(_point_mul(scalar, _BASE_POINT))
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), 'little') % _L
    r_bytes = _point_compress(_point_mul(r, _BASE_POINT))
    k = int.from_bytes(hashlib.sha512(r_bytes + pub + msg).digest(), 'little') % _L
    s = (r + k * scalar) % _L
    return r_bytes + s.to_bytes(32, 'little')


def verify(pub_32b, message, sig_64b):
    """Verify a 64-byte Ed25519 signature strictly under RFC 8032 (rejecting S >= L)."""
    if not isinstance(pub_32b, (bytes, bytearray)) or len(pub_32b) != 32:
        return False
    if not isinstance(sig_64b, (bytes, bytearray)) or len(sig_64b) != 64:
        return False
    if not isinstance(message, (bytes, bytearray)):
        return False
    try:
        a_point = _point_decompress(bytes(pub_32b))
        r_bytes = bytes(sig_64b[:32])
        r_point = _point_decompress(r_bytes)
    except ValueError:
        return False
    s = int.from_bytes(sig_64b[32:], 'little')
    if s >= _L:
        return False
    k = int.from_bytes(hashlib.sha512(r_bytes + bytes(pub_32b) + bytes(message)).digest(), 'little') % _L
    lhs = _point_compress(_point_mul(s, _BASE_POINT))
    rhs = _point_compress(_point_add(r_point, _point_mul(k, a_point)))
    return hmac.compare_digest(lhs, rhs)
