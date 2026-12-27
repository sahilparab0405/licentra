from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import (
    CheckConstraint,
    Connection,
    DateTime,
    Integer,
    PrimaryKeyConstraint,
    Text,
    delete,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.security import hash_rate_limit_key

LOGIN_RATE_LIMIT_MAX_ATTEMPTS = 10
LOGIN_RATE_LIMIT_WINDOW_SECONDS = 15 * 60


class RateLimit(Base):
    """Global fixed-window rate-limit counter storing only HMAC-hashed keys."""

    __tablename__ = "rate_limits"
    __table_args__ = (
        PrimaryKeyConstraint("key_hash", "window_start", name="pk_rate_limits"),
        CheckConstraint("count >= 0", name="ck_rate_limits_count_non_negative"),
    )

    key_hash: Mapped[str] = mapped_column(Text, nullable=False)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False)


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    count: int
    limit: int
    window_start: datetime
    retry_after_seconds: int


def _require_utc(now: datetime | None) -> datetime:
    current = datetime.now(UTC) if now is None else now
    if current.tzinfo is None:
        raise ValueError("Rate-limit timestamps must be timezone-aware.")
    return current.astimezone(UTC)


def compute_window_start(
    now: datetime,
    window_seconds: int = LOGIN_RATE_LIMIT_WINDOW_SECONDS,
) -> datetime:
    if window_seconds <= 0:
        raise ValueError("window_seconds must be positive.")
    utc_now = _require_utc(now)
    bucket_epoch = (int(utc_now.timestamp()) // window_seconds) * window_seconds
    return datetime.fromtimestamp(bucket_epoch, tz=UTC)


def seconds_until_window_reset(
    now: datetime,
    window_seconds: int = LOGIN_RATE_LIMIT_WINDOW_SECONDS,
) -> int:
    utc_now = _require_utc(now)
    window_start = compute_window_start(utc_now, window_seconds)
    window_end = window_start + timedelta(seconds=window_seconds)
    remaining = int((window_end - utc_now).total_seconds())
    return max(1, remaining)


def consume_rate_limit(
    conn: Connection,
    *,
    secret_key: str,
    namespace: str,
    identifier: str,
    limit: int = LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
    window_seconds: int = LOGIN_RATE_LIMIT_WINDOW_SECONDS,
    now: datetime | None = None,
) -> RateLimitResult:
    """Atomically increment a fixed-window counter and evaluate whether the request is allowed."""
    if limit <= 0:
        raise ValueError("limit must be positive.")
    if window_seconds <= 0:
        raise ValueError("window_seconds must be positive.")

    utc_now = _require_utc(now)
    window_start = compute_window_start(utc_now, window_seconds)
    key_hash = hash_rate_limit_key(secret_key, namespace, identifier)

    stmt = (
        pg_insert(RateLimit)
        .values(key_hash=key_hash, window_start=window_start, count=1)
        .on_conflict_do_update(
            index_elements=[RateLimit.key_hash, RateLimit.window_start],
            set_={"count": RateLimit.count + 1},
        )
        .returning(RateLimit.count)
    )
    current_count = int(conn.execute(stmt).scalar_one())
    retry_after = seconds_until_window_reset(utc_now, window_seconds)
    return RateLimitResult(
        allowed=current_count <= limit,
        count=current_count,
        limit=limit,
        window_start=window_start,
        retry_after_seconds=retry_after,
    )


def cleanup_expired_rate_limits(
    conn: Connection,
    *,
    older_than_seconds: int = 24 * 3600,
    now: datetime | None = None,
) -> int:
    """Delete expired rate-limit buckets (designed for T25 maintenance invocation)."""
    if older_than_seconds < LOGIN_RATE_LIMIT_WINDOW_SECONDS:
        raise ValueError(f"older_than_seconds must be at least {LOGIN_RATE_LIMIT_WINDOW_SECONDS}.")
    cutoff = _require_utc(now) - timedelta(seconds=older_than_seconds)
    result = conn.execute(delete(RateLimit).where(RateLimit.window_start < cutoff))
    return int(result.rowcount or 0)
