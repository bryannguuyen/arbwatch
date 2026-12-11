"""Request signing for venue API keys, standard library only.

Ed25519 (RFC 8032) for Novig, Polymarket US and Kalshi Ed25519 keys,
RSA-PSS/SHA-256 for Kalshi RSA keys, HMAC-SHA384 for Gemini. Signing runs
a few times a minute on the user's own machine, so plain-Python speed is fine.
Private key bytes never appear in repr() or error messages.
"""
import base64
import hashlib
import hmac
import os
import re

# ---------- Ed25519 (RFC 8032 section 5.1) ----------
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _recover_x(y, sign):
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _I % _P
    if x & 1 != sign:
        x = _P - x
    return x


_BY = 4 * pow(5, _P - 2, _P) % _P
_B = (_recover_x(_BY, 0), _BY, 1, _recover_x(_BY, 0) * _BY % _P)


def _add(a, b):
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    A = (y1 - x1) * (y2 - x2) % _P
    B = (y1 + x1) * (y2 + x2) % _P
    C = 2 * t1 * t2 * _D % _P
    D = 2 * z1 * z2 % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return E * F % _P, G * H % _P, F * G % _P, E * H % _P


def _mul(s, pt):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _encode(pt):
    x, y, z, _ = pt
    zi = pow(z, _P - 2, _P)
    x, y = x * zi % _P, y * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, 'little')


def _expand(seed):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], 'little')
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def ed25519_public(seed: bytes) -> bytes:
    if len(seed) != 32:
        raise ValueError('Ed25519 private key must be 32 bytes')
    return _encode(_mul(_expand(seed)[0], _B))


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _expand(seed)
    public = _encode(_mul(a, _B))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), 'little') % _L
    big_r = _encode(_mul(r, _B))
    k = int.from_bytes(hashlib.sha512(big_r + public + message).digest(), 'little') % _L
    return big_r + ((r + k * a) % _L).to_bytes(32, 'little')


# ---------- DER / PEM ----------
_ED25519_OID = bytes.fromhex('06032b6570')
_RSA_OID = bytes.fromhex('06092a864886f70d010101')


def _der(data, pos=0):
    """One TLV: returns (tag, value, next position)."""
    tag = data[pos]
    length = data[pos + 1]
    pos += 2
    if length & 0x80:
        n = length & 0x7f
        length = int.from_bytes(data[pos:pos + n], 'big')
        pos += n
    if pos + length > len(data):
        raise ValueError('Malformed key')
    return tag, data[pos:pos + length], pos + length


def _children(value):
    out, pos = [], 0
    while pos < len(value):
        tag, inner, pos = _der(value, pos)
        out.append((tag, inner))
    return out


def pem_body(text: str) -> bytes:
    m = re.search(r'-----BEGIN ([A-Z ]+)-----(.+?)-----END \1-----', text, re.S)
    if not m:
        raise ValueError('Not a PEM key')
    return base64.b64decode(''.join(m.group(2).split()))


def load_private_key(text: str):
    """PEM text -> ('ed25519', seed) or ('rsa', (n, d)). Raises ValueError."""
    der = pem_body(text)
    tag, seq, _ = _der(der)
    if tag != 0x30:
        raise ValueError('Malformed key')
    parts = _children(seq)
    if len(parts) >= 3 and parts[1][0] == 0x30:  # PKCS#8
        algo = parts[1][1]
        if algo.startswith(_ED25519_OID):
            _, seed, _ = _der(parts[2][1])
            return 'ed25519', seed
        if algo.startswith(_RSA_OID):
            parts = _children(_der(parts[2][1])[1])
        else:
            raise ValueError('Unsupported key type (use Ed25519 or RSA)')
    ints = [int.from_bytes(v, 'big') for t, v in parts if t == 0x02]
    if len(ints) < 4:
        raise ValueError('Malformed RSA key')
    return 'rsa', (ints[1], ints[3])


def ed25519_pem(seed: bytes) -> tuple[str, str]:
    """PKCS#8 private and SPKI public PEM for a raw Ed25519 seed."""
    private = bytes.fromhex('302e020100300506032b657004220420') + seed
    public = bytes.fromhex('302a300506032b6570032100') + ed25519_public(seed)

    def wrap(kind, raw):
        b = base64.b64encode(raw).decode()
        return f'-----BEGIN {kind}-----\n' + '\n'.join(b[i:i + 64] for i in range(0, len(b), 64)) \
            + f'\n-----END {kind}-----\n'
    return wrap('PRIVATE KEY', private), wrap('PUBLIC KEY', public)


def new_ed25519() -> tuple[str, str]:
    return ed25519_pem(os.urandom(32))


# ---------- RSA-PSS (RFC 8017, SHA-256, MGF1-SHA-256, salt = 32) ----------
def _mgf1(seed, length):
    out = b''
    counter = 0
    while len(out) < length:
        out += hashlib.sha256(seed + counter.to_bytes(4, 'big')).digest()
        counter += 1
    return out[:length]


def rsa_pss_sign(key, message: bytes, salt: bytes | None = None) -> bytes:
    n, d = key
    bits = n.bit_length() - 1
    em_len = (bits + 7) // 8
    m_hash = hashlib.sha256(message).digest()
    salt = os.urandom(32) if salt is None else salt
    h = hashlib.sha256(b'\0' * 8 + m_hash + salt).digest()
    db = b'\0' * (em_len - len(salt) - 34) + b'\x01' + salt
    masked = bytes(x ^ y for x, y in zip(db, _mgf1(h, len(db))))
    masked = bytes([masked[0] & (0xff >> (8 * em_len - bits))]) + masked[1:]
    em = int.from_bytes(masked + h + b'\xbc', 'big')
    return pow(em, d, n).to_bytes((n.bit_length() + 7) // 8, 'big')


def sign(key, message: bytes) -> bytes:
    kind, material = key
    return ed25519_sign(material, message) if kind == 'ed25519' else rsa_pss_sign(material, message)


def hmac_sha384_hex(secret: str, payload: bytes) -> str:
    return hmac.new(secret.encode(), payload, hashlib.sha384).hexdigest()
