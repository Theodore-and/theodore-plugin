"""Ed25519 signature verification in pure Python (RFC 8032, section 5.1.7), and one signature of a cloud workspace's own.

Used for the signed manifests and for reading the entitlement token. Verification handles public data only,
so constant-time arithmetic is not needed. `cryptography` is used instead when it is importable.
"""

from __future__ import annotations

import base64
import hashlib

P = 2**255 - 19
L = 2**252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, P - 2, P) % P
SQRT_M1 = pow(2, (P - 1) // 4, P)


def _recover_x(y: int, sign: int) -> int | None:
    if y >= P:
        return None
    x2 = (y * y - 1) * pow(D * y * y + 1, P - 2, P) % P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P != 0:
        x = x * SQRT_M1 % P
    if (x * x - x2) % P != 0:
        return None
    if (x & 1) != sign:
        x = P - x
    return x


_GY = 4 * pow(5, P - 2, P) % P
_GX = _recover_x(_GY, 0)
G = (_GX, _GY, 1, _GX * _GY % P)
ZERO = (0, 1, 1, 0)


def point_add(a, b):
    A = (a[1] - a[0]) * (b[1] - b[0]) % P
    B = (a[1] + a[0]) * (b[1] + b[0]) % P
    C = 2 * a[3] * b[3] * D % P
    Dd = 2 * a[2] * b[2] % P
    E, F, G_, H = B - A, Dd - C, Dd + C, B + A
    return (E * F % P, G_ * H % P, F * G_ % P, E * H % P)


def point_mul(scalar: int, point):
    result = ZERO
    while scalar > 0:
        if scalar & 1:
            result = point_add(result, point)
        point = point_add(point, point)
        scalar >>= 1
    return result


def point_equal(a, b) -> bool:
    return (a[0] * b[2] - b[0] * a[2]) % P == 0 and (a[1] * b[2] - b[1] * a[2]) % P == 0


def point_compress(point) -> bytes:
    zinv = pow(point[2], P - 2, P)
    x, y = point[0] * zinv % P, point[1] * zinv % P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def point_decompress(data: bytes):
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % P)


def small_order(public_key: bytes) -> bool:
    """True for a key that cannot be a real signing key: not a curve point, or a point of small order (the all-zero
    placeholder is one). Such a key "verifies" signatures nobody made, so both verifiers refuse it first."""
    A = point_decompress(public_key) if len(public_key) == 32 else None
    return A is None or point_equal(point_mul(8, A), ZERO)


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """True when `signature` is a valid Ed25519 signature of `message` under `public_key` (32 raw bytes)."""
    if len(public_key) != 32 or len(signature) != 64 or small_order(public_key):
        return False
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except Exception:
        pass
    else:
        try:
            Ed25519PublicKey.from_public_bytes(public_key).verify(signature, message)
            return True
        except (InvalidSignature, ValueError):
            return False
    A = point_decompress(public_key)
    R = point_decompress(signature[:32])
    if A is None or R is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= L:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % L
    return point_equal(point_mul(s, G), point_add(R, point_mul(h, A)))


# --- signing: a cloud workspace's own key (lane chat-reach, the cloud pass v2) -----------------------------------------
# A cloud chat's workspace proves that the pass it redeems was made for its key: it signs one short message, once, with a
# key that never leaves the workspace (account.login_pass). `cryptography` signs when it is importable; the pure Python
# below is RFC 8032 section 5.1.6 and not constant-time, which is acceptable for one signature made inside the
# workspace, by a key used for that signature only.

def _expand(seed: bytes) -> tuple[int, bytes]:
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_key(seed: bytes) -> bytes:
    """The 32-byte public key of a 32-byte private key (its seed)."""
    if len(seed) != 32:
        raise ValueError("an Ed25519 private key is 32 bytes")
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except Exception:
        pass
    else:
        return Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(serialization.Encoding.Raw,
                                                                                    serialization.PublicFormat.Raw)
    a, _ = _expand(seed)
    return point_compress(point_mul(a, G))


def sign(seed: bytes, message: bytes) -> bytes:
    """The 64-byte Ed25519 signature of `message` with the private key `seed` (32 bytes)."""
    if len(seed) != 32:
        raise ValueError("an Ed25519 private key is 32 bytes")
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except Exception:
        pass
    else:
        return Ed25519PrivateKey.from_private_bytes(seed).sign(message)
    a, prefix = _expand(seed)
    pub = point_compress(point_mul(a, G))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % L
    big_r = point_compress(point_mul(r, G))
    h = int.from_bytes(hashlib.sha512(big_r + pub + message).digest(), "little") % L
    return big_r + int.to_bytes((r + h * a) % L, 32, "little")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")
