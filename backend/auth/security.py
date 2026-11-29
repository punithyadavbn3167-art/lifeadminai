"""Password hashing (scrypt) and signed session token helpers."""

import base64
import hashlib
import hmac
import os
from typing import Any

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from auth.config import (
    AUTH_SECRET_KEY,
    SCRYPT_N,
    SCRYPT_P,
    SCRYPT_R,
    SESSION_TTL_SECONDS,
)


_SERIALIZER = URLSafeTimedSerializer(AUTH_SECRET_KEY, salt="lifeadmin-auth-session")


def hash_password(password: str) -> str:
    """Hash a plaintext password using scrypt with a per-user random salt."""
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if len(password.encode("utf-8")) > 256:
        raise ValueError("Password is too long.")

    salt = os.urandom(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=32,
    )
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    hash_b64 = base64.urlsafe_b64encode(derived).decode("ascii")
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_b64}${hash_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against its stored scrypt hash in constant time."""
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False

    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False

    try:
        n_val = int(parts[1])
        r_val = int(parts[2])
        p_val = int(parts[3])
        salt = base64.urlsafe_b64decode(parts[4].encode("ascii"))
        expected = base64.urlsafe_b64decode(parts[5].encode("ascii"))
    except (ValueError, TypeError):
        return False

    candidate = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n_val,
        r=r_val,
        p=p_val,
        dklen=len(expected),
    )
    return hmac.compare_digest(candidate, expected)


def sign_session_token(session_id: str, user_id: str) -> str:
    """Sign a session payload using AUTH_SECRET_KEY."""
    return _SERIALIZER.dumps({"sid": session_id, "uid": user_id})


def unsign_session_token(token: str) -> dict[str, Any] | None:
    """Verify signature and TTL of a session token."""
    if not isinstance(token, str) or not token.strip():
        return None
    try:
        payload = _SERIALIZER.loads(token.strip(), max_age=SESSION_TTL_SECONDS)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(payload, dict):
        return None
    if not payload.get("sid") or not payload.get("uid"):
        return None
    return payload


def hash_session_token(token: str) -> str:
    """Store only a SHA-256 digest of session tokens in SQLite."""
    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()
