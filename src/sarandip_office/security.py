# SPDX-License-Identifier: AGPL-3.0-only
"""Token, code and signature helpers."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time

CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # no I, L, O, U
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def new_token() -> str:
    return secrets.token_urlsafe(32)


def new_turn_id() -> str:
    return "t_" + secrets.token_hex(8)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def new_pairing_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def normalize_code(code: str) -> str:
    return re.sub(r"[\s-]", "", code or "").upper()


def claim_verifier(device_id: str, code: str, salt: bytes) -> str:
    """PBKDF2-SHA256, 100,000 iterations, over `device_id:code` (the on-device claim contract)."""
    return hashlib.pbkdf2_hmac("sha256", f"{device_id}:{normalize_code(code)}".encode(), salt, 100_000).hex()


def reply_token(secret: str, turn_id: str, device_id: str, expires: int) -> str:
    mac = hmac.new(secret.encode(), f"reply|{turn_id}|{device_id}|{expires}".encode(), hashlib.sha256)
    return f"{turn_id}.{expires}.{mac.hexdigest()[:32]}"


def check_reply_token(secret: str, token: str, device_id: str, now: float | None = None) -> str | None:
    """Return the turn_id when the token is valid for that device and not expired."""
    try:
        turn_id, exp_s, _sig = token.split(".", 2)
        expires = int(exp_s)
    except ValueError:
        return None
    if expires < (time.time() if now is None else now):
        return None
    if not equal(token, reply_token(secret, turn_id, device_id, expires)):
        return None
    return turn_id


def sign_body(secret: str, body: bytes, timestamp: int | None = None) -> dict[str, str]:
    ts = int(time.time()) if timestamp is None else int(timestamp)
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256)
    return {"X-Sarandip-Timestamp": str(ts), "X-Sarandip-Signature": "v1=" + mac.hexdigest()}


def verify_body(secret: str, body: bytes, timestamp: str, signature: str, tolerance_s: int = 300) -> bool:
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs(int(time.time()) - ts) > tolerance_s:
        return False
    return hmac.compare_digest(sign_body(secret, body, ts)["X-Sarandip-Signature"], signature.strip())
