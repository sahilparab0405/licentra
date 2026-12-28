import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from psycopg.errors import UniqueViolation
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.errors import ProblemError
from app.core.limits import (
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
    LOGIN_RATE_LIMIT_WINDOW_SECONDS,
    consume_rate_limit,
)
from app.core.security import (
    dummy_verify_password,
    generate_csrf_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    needs_rehash,
    verify_csrf_token,
    verify_password,
)
from app.modules.identity import repository
from app.modules.identity.schemas import AuthSessionResponse, AuthUserResponse

# Bound concurrent Argon2id operations (64 MiB each) to protect Render Free 512 MB RAM.
_MAX_CONCURRENT_ARGON2 = 2
_ARGON2_ACQUIRE_TIMEOUT_SECONDS = 5.0
_argon2_semaphore = threading.BoundedSemaphore(value=_MAX_CONCURRENT_ARGON2)


@dataclass(frozen=True, slots=True)
class AuthenticatedSession:
    session_id: uuid.UUID
    token_hash: str
    user_id: uuid.UUID
    email: str
    display_name: str
    active_org_id: uuid.UUID | None
    expires_at: datetime
    csrf_token: str

    def to_response(self) -> AuthSessionResponse:
        return AuthSessionResponse(
            user=AuthUserResponse(
                id=self.user_id,
                email=self.email,
                display_name=self.display_name,
            ),
            active_org_id=self.active_org_id,
            expires_at=self.expires_at,
            csrf_token=self.csrf_token,
        )


@dataclass(frozen=True, slots=True)
class IssuedSession:
    raw_session_token: str
    csrf_token: str
    max_age_seconds: int
    body: AuthSessionResponse


def _require_secret_key(settings: Settings) -> str:
    if settings.secret_key is None:
        raise ProblemError(
            status_code=503,
            code="auth_not_configured",
            title="Authentication is not configured",
        )
    value = settings.secret_key.get_secret_value().strip()
    if not value:
        raise ProblemError(
            status_code=503,
            code="auth_not_configured",
            title="Authentication is not configured",
        )
    return value


def _run_with_argon2_slot[T](fn: Callable[[], T]) -> T:
    acquired = _argon2_semaphore.acquire(timeout=_ARGON2_ACQUIRE_TIMEOUT_SECONDS)
    if not acquired:
        raise ProblemError(
            status_code=503,
            code="service_busy",
            title="Authentication service is busy",
            detail="Please try again shortly.",
        )
    try:
        return fn()
    finally:
        _argon2_semaphore.release()


def _utc_now(now: datetime | None) -> datetime:
    current = datetime.now(UTC) if now is None else now
    if current.tzinfo is None:
        raise ValueError("Timestamps must be timezone-aware.")
    return current.astimezone(UTC)


def _is_email_unique_violation(exc: IntegrityError) -> bool:
    orig = exc.orig
    if not isinstance(orig, UniqueViolation):
        return False
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None) == "uq_users_email"


def _issue_session_record(
    *,
    settings: Settings,
    secret_key: str,
    now: datetime,
) -> tuple[uuid.UUID, str, str, int, datetime]:
    session_id = uuid.uuid4()
    raw_token = generate_opaque_token()
    token_hash = hash_token(raw_token)
    csrf_token = generate_csrf_token(secret_key, token_hash)
    max_age = settings.effective_session_ttl_seconds
    expires_at = now + timedelta(seconds=max_age)
    return session_id, raw_token, csrf_token, max_age, expires_at


def register_user(
    engine: Engine,
    settings: Settings,
    *,
    email: str,
    display_name: str,
    password: str,
    now: datetime | None = None,
) -> IssuedSession:
    if not settings.registration_enabled:
        raise ProblemError(
            status_code=403,
            code="registration_disabled",
            title="Registration is disabled",
        )

    secret_key = _require_secret_key(settings)
    current = _utc_now(now)
    # Hash outside any database transaction to avoid holding pooled connections idle.
    password_hash = _run_with_argon2_slot(lambda: hash_password(password))

    user_id = uuid.uuid4()
    session_id, raw_token, csrf_token, max_age, expires_at = _issue_session_record(
        settings=settings,
        secret_key=secret_key,
        now=current,
    )
    token_hash = hash_token(raw_token)

    try:
        with engine.begin() as conn:
            repository.create_user(
                conn,
                user_id=user_id,
                email=email,
                display_name=display_name,
                password_hash=password_hash,
            )
            repository.create_session(
                conn,
                session_id=session_id,
                user_id=user_id,
                token_hash=token_hash,
                expires_at=expires_at,
            )
    except IntegrityError as exc:
        if _is_email_unique_violation(exc):
            raise ProblemError(
                status_code=409,
                code="email_already_exists",
                title="An account with this email already exists",
            ) from None
        raise ProblemError(
            status_code=500,
            code="internal_error",
            title="Account could not be created",
        ) from None

    return IssuedSession(
        raw_session_token=raw_token,
        csrf_token=csrf_token,
        max_age_seconds=max_age,
        body=AuthSessionResponse(
            user=AuthUserResponse(id=user_id, email=email, display_name=display_name),
            active_org_id=None,
            expires_at=expires_at,
            csrf_token=csrf_token,
        ),
    )


def login_user(
    engine: Engine,
    settings: Settings,
    *,
    email: str,
    password: str,
    client_ip: str,
    now: datetime | None = None,
) -> IssuedSession:
    secret_key = _require_secret_key(settings)
    current = _utc_now(now)

    # Commit the rate-limit increment independently so failed logins still count.
    with engine.begin() as conn:
        limit_result = consume_rate_limit(
            conn,
            secret_key=secret_key,
            namespace="login",
            identifier=client_ip,
            limit=LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
            window_seconds=LOGIN_RATE_LIMIT_WINDOW_SECONDS,
            now=current,
        )

    if not limit_result.allowed:
        raise ProblemError(
            status_code=429,
            code="rate_limited",
            title="Too many login attempts",
            detail="Please try again later.",
            headers={"Retry-After": str(limit_result.retry_after_seconds)},
        )

    with engine.connect() as conn:
        user = repository.get_user_by_email(conn, email)

    # Run Argon2id outside DB transactions (with bounded concurrency) and equalize unknown users.
    if user is None or not user.is_active:
        _run_with_argon2_slot(lambda: dummy_verify_password(password))
        raise ProblemError(
            status_code=401,
            code="invalid_credentials",
            title="Invalid email or password",
        )

    stored_hash = user.password_hash
    password_ok = _run_with_argon2_slot(lambda: verify_password(stored_hash, password))
    if not password_ok:
        raise ProblemError(
            status_code=401,
            code="invalid_credentials",
            title="Invalid email or password",
        )

    new_hash: str | None = None
    if needs_rehash(stored_hash):
        new_hash = _run_with_argon2_slot(lambda: hash_password(password))

    session_id, raw_token, csrf_token, max_age, expires_at = _issue_session_record(
        settings=settings,
        secret_key=secret_key,
        now=current,
    )
    token_hash = hash_token(raw_token)

    with engine.begin() as conn:
        if new_hash is not None:
            repository.update_user_password_hash(
                conn,
                user_id=user.id,
                password_hash=new_hash,
                updated_at=current,
            )
        repository.create_session(
            conn,
            session_id=session_id,
            user_id=user.id,
            token_hash=token_hash,
            expires_at=expires_at,
        )

    return IssuedSession(
        raw_session_token=raw_token,
        csrf_token=csrf_token,
        max_age_seconds=max_age,
        body=AuthSessionResponse(
            user=AuthUserResponse(
                id=user.id,
                email=str(user.email),
                display_name=user.display_name,
            ),
            active_org_id=None,
            expires_at=expires_at,
            csrf_token=csrf_token,
        ),
    )


def get_authenticated_session(
    engine: Engine,
    settings: Settings,
    raw_session_token: str | None,
    *,
    now: datetime | None = None,
) -> AuthenticatedSession:
    if not raw_session_token:
        raise ProblemError(
            status_code=401,
            code="unauthenticated",
            title="Authentication required",
        )

    secret_key = _require_secret_key(settings)
    current = _utc_now(now)
    token_hash = hash_token(raw_session_token)

    with engine.connect() as conn:
        record = repository.get_active_session_by_token_hash(
            conn,
            token_hash=token_hash,
            now=current,
        )

    if record is None or not record.is_active:
        raise ProblemError(
            status_code=401,
            code="unauthenticated",
            title="Authentication required",
        )

    csrf_token = generate_csrf_token(secret_key, record.token_hash)
    return AuthenticatedSession(
        session_id=record.session_id,
        token_hash=record.token_hash,
        user_id=record.user_id,
        email=record.email,
        display_name=record.display_name,
        active_org_id=record.active_org_id,
        expires_at=record.expires_at,
        csrf_token=csrf_token,
    )


def verify_session_csrf(
    settings: Settings,
    *,
    session_token_hash: str,
    cookie_token: str | None,
    header_token: str | None,
) -> None:
    secret_key = _require_secret_key(settings)
    if not verify_csrf_token(secret_key, session_token_hash, cookie_token, header_token):
        raise ProblemError(
            status_code=403,
            code="csrf_invalid",
            title="CSRF verification failed",
        )


def logout_session(
    engine: Engine,
    *,
    session_id: uuid.UUID,
    now: datetime | None = None,
) -> None:
    current = _utc_now(now)
    with engine.begin() as conn:
        repository.revoke_session(conn, session_id=session_id, revoked_at=current)
