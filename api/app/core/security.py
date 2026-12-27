import hashlib
import hmac
import secrets
from urllib.parse import urlsplit

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Response

from app.core.config import DeploymentProfile

SESSION_COOKIE_NAME = "licentra_session"
CSRF_COOKIE_NAME = "licentra_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"

_MIN_TOKEN_BYTES = 32
_password_hasher = PasswordHasher(type=Type.ID)
_DUMMY_PASSWORD_HASH = _password_hasher.hash(secrets.token_urlsafe(32))


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("Password must not be empty.")
    return _password_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash or not password:
        return False
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def dummy_verify_password(password: str) -> None:
    """Perform a constant-cost Argon2id check to reduce unknown-user timing differences."""
    verify_password(_DUMMY_PASSWORD_HASH, password or "invalid")


def needs_rehash(password_hash: str) -> bool:
    try:
        return _password_hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


def generate_opaque_token(nbytes: int = _MIN_TOKEN_BYTES) -> str:
    if nbytes < _MIN_TOKEN_BYTES:
        raise ValueError(f"Opaque token entropy must be at least {_MIN_TOKEN_BYTES} bytes.")
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    if not token:
        raise ValueError("Token must not be empty.")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_rate_limit_key(secret_key: str, namespace: str, identifier: str) -> str:
    if not secret_key:
        raise ValueError("Secret key must not be empty.")
    message = f"{namespace}:{identifier}".encode()
    return hmac.new(secret_key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def generate_csrf_token(secret_key: str, session_token_hash: str) -> str:
    if not secret_key or not session_token_hash:
        raise ValueError("Secret key and session token hash must not be empty.")
    message = f"csrf:{session_token_hash}".encode()
    return hmac.new(secret_key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_csrf_token(
    secret_key: str,
    session_token_hash: str,
    cookie_token: str | None,
    header_token: str | None,
) -> bool:
    if not secret_key or not session_token_hash or not cookie_token or not header_token:
        return False
    expected = generate_csrf_token(secret_key, session_token_hash).encode("utf-8")
    cookie_ok = hmac.compare_digest(cookie_token.encode("utf-8"), expected)
    header_ok = hmac.compare_digest(header_token.encode("utf-8"), expected)
    return cookie_ok and header_ok


def normalize_origin(origin: str) -> str | None:
    candidate = origin.strip()
    if not candidate or candidate.lower() == "null":
        return None
    parts = urlsplit(candidate)
    if parts.scheme not in {"http", "https"}:
        return None
    if not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    return f"{parts.scheme.lower()}://{netloc}"


def is_origin_allowed(origin_header: str | None, allowed_origin: str) -> bool:
    if not origin_header:
        return False
    normalized_incoming = normalize_origin(origin_header)
    normalized_allowed = normalize_origin(allowed_origin)
    if normalized_incoming is None or normalized_allowed is None:
        return False
    return hmac.compare_digest(
        normalized_incoming.encode("utf-8"),
        normalized_allowed.encode("utf-8"),
    )


def cookies_must_be_secure(deployment_profile: DeploymentProfile) -> bool:
    return deployment_profile in {"demo", "full"}


def set_session_cookie(response: Response, token: str, *, max_age: int, secure: bool) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=max_age,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response, *, secure: bool) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


def set_csrf_cookie(response: Response, token: str, *, max_age: int, secure: bool) -> None:
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=token,
        max_age=max_age,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


def clear_csrf_cookie(response: Response, *, secure: bool) -> None:
    response.delete_cookie(
        key=CSRF_COOKIE_NAME,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )
