import base64
import hashlib
import hmac
import json
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken

from .config import settings

COOKIE_NAME = "session"


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def make_session(username: str) -> str:
    payload = {"sub": username, "exp": int(time.time()) + settings.session_max_age}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    sig = hmac.new(settings.secret_key.encode(), raw, hashlib.sha256).digest()
    return f"{_b64encode(raw)}.{_b64encode(sig)}"


def read_session(token: str | None) -> str | None:
    if not token:
        return None
    try:
        parts = token.split(".")
        if len(parts) != 2:
            return None
        raw = _b64decode(parts[0])
        expected = hmac.new(settings.secret_key.encode(), raw, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64decode(parts[1])):
            return None
        payload = json.loads(raw)
        if int(payload.get("exp", 0)) < time.time():
            return None
        return str(payload.get("sub") or "") or None
    except Exception:
        return None


def verify_admin(username: str, password: str) -> bool:
    return hmac.compare_digest(username, settings.admin_username) and hmac.compare_digest(
        password, settings.admin_password
    )


def _fernet() -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.secret_key.encode()).digest())
    return Fernet(key)


def encrypt_secret(value: str) -> str:
    if not value:
        return ""
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: str) -> str:
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError):
        return ""


def new_state() -> tuple[str, str]:
    """返回 (state, code_verifier)，用于 OAuth2 PKCE。"""
    verifier = secrets.token_urlsafe(64)
    return secrets.token_urlsafe(24), verifier


def code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")
