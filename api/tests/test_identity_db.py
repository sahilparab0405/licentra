import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.errors import InsufficientPrivilege
from sqlalchemy import Engine, delete, insert, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from app.core.db import create_db_engine, verify_runtime_role
from app.core.limits import (
    RateLimit,
    cleanup_expired_rate_limits,
    compute_window_start,
    consume_rate_limit,
)
from app.core.security import generate_opaque_token, hash_password, hash_rate_limit_key, hash_token
from app.modules.identity.models import Session, User

pytestmark = pytest.mark.postgres

_TEST_SECRET_KEY = "pg-test-signing-secret-key-at-least-32"


def _app_engine() -> Engine:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run PostgreSQL identity DB tests.")
    return create_db_engine(url)


def test_runtime_role_remains_safe_and_tables_owned_by_owner() -> None:
    engine = _app_engine()
    try:
        verify_runtime_role(engine)
        with engine.connect() as conn:
            ext_schema = conn.execute(
                text(
                    "SELECT extnamespace::regnamespace::text "
                    "FROM pg_extension WHERE extname = 'citext'"
                )
            ).scalar_one()
            assert ext_schema == "public"

            owner_rows = conn.execute(
                text(
                    "SELECT tablename, tableowner FROM pg_tables "
                    "WHERE schemaname = 'public' "
                    "AND tablename IN ('users', 'sessions', 'rate_limits')"
                )
            ).all()
            owners: dict[str, str] = {str(row[0]): str(row[1]) for row in owner_rows}
            assert owners == {
                "users": "licentra_owner",
                "sessions": "licentra_owner",
                "rate_limits": "licentra_owner",
            }

            sequences = (
                conn.execute(
                    text(
                        "SELECT seq.relname FROM pg_class seq "
                        "JOIN pg_namespace seq_ns ON seq_ns.oid = seq.relnamespace "
                        "JOIN pg_depend dep ON dep.objid = seq.oid "
                        "JOIN pg_class tbl ON tbl.oid = dep.refobjid "
                        "JOIN pg_namespace tbl_ns ON tbl_ns.oid = tbl.relnamespace "
                        "WHERE seq.relkind = 'S' "
                        "AND seq_ns.nspname = 'public' "
                        "AND dep.classid = 'pg_class'::regclass "
                        "AND dep.refclassid = 'pg_class'::regclass "
                        "AND dep.deptype IN ('a', 'i') "
                        "AND tbl_ns.nspname = 'public' "
                        "AND tbl.relname IN ('users', 'sessions', 'rate_limits')"
                    )
                )
                .scalars()
                .all()
            )
            assert sequences == []
    finally:
        engine.dispose()


def test_users_citext_email_uniqueness_and_argon2id_storage() -> None:
    engine = _app_engine()
    unique_tag = uuid.uuid4().hex[:8]
    user_id = uuid.uuid4()
    pw_hash = hash_password("StrongTestPass!123")
    try:
        with engine.begin() as conn:
            conn.execute(
                insert(User).values(
                    id=user_id,
                    email=f"User.{unique_tag}@Example.com",
                    display_name="Test User",
                    password_hash=pw_hash,
                )
            )
            stored_hash = conn.execute(
                select(User.password_hash).where(User.id == user_id)
            ).scalar_one()
            assert stored_hash.startswith("$argon2id$")

        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    insert(User).values(
                        id=uuid.uuid4(),
                        email=f"user.{unique_tag}@example.com",
                        display_name="Duplicate",
                        password_hash=pw_hash,
                    )
                )
    finally:
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id == user_id))
        engine.dispose()


def test_sessions_unique_hash_nullable_org_expiry_and_cascade_delete() -> None:
    engine = _app_engine()
    user_id = uuid.uuid4()
    s1_id = uuid.uuid4()
    s2_id = uuid.uuid4()
    raw_token = generate_opaque_token()
    token_hash = hash_token(raw_token)
    now = datetime.now(UTC)
    try:
        with engine.begin() as conn:
            conn.execute(
                insert(User).values(
                    id=user_id,
                    email=f"sess.{uuid.uuid4().hex[:8]}@example.com",
                    display_name="Session User",
                    password_hash=hash_password("StrongTestPass!123"),
                )
            )
            conn.execute(
                insert(Session).values(
                    id=s1_id,
                    user_id=user_id,
                    token_hash=token_hash,
                    active_org_id=None,
                    expires_at=now + timedelta(hours=24),
                )
            )
            stored = conn.execute(
                select(Session.token_hash).where(Session.id == s1_id)
            ).scalar_one()
            assert stored == token_hash
            assert stored != raw_token

        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    insert(Session).values(
                        id=s2_id,
                        user_id=user_id,
                        token_hash=token_hash,
                        expires_at=now + timedelta(hours=24),
                    )
                )

        # User deletion must cascade to sessions.
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id == user_id))
        with engine.connect() as conn:
            remaining = conn.execute(
                select(Session.id).where(Session.id == s1_id)
            ).scalar_one_or_none()
            assert remaining is None
    finally:
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id == user_id))
        engine.dispose()


def test_rate_limits_atomic_concurrent_check_constraint_and_cleanup() -> None:
    engine = _app_engine()
    identifier = f"198.51.100.{uuid.uuid4().int % 250 + 1}"
    namespace = f"login_{uuid.uuid4().hex[:6]}"
    now = datetime(2026, 12, 27, 12, 5, 0, tzinfo=UTC)
    key_hash = hash_rate_limit_key(_TEST_SECRET_KEY, namespace, identifier)
    old_window = compute_window_start(now - timedelta(days=2))
    try:

        def hit() -> int:
            with engine.begin() as conn:
                result = consume_rate_limit(
                    conn,
                    secret_key=_TEST_SECRET_KEY,
                    namespace=namespace,
                    identifier=identifier,
                    limit=10,
                    now=now,
                )
                return result.count

        with ThreadPoolExecutor(max_workers=6) as pool:
            counts = list(pool.map(lambda _i: hit(), range(12)))

        assert sorted(counts) == list(range(1, 13))

        with engine.begin() as conn:
            blocked = consume_rate_limit(
                conn,
                secret_key=_TEST_SECRET_KEY,
                namespace=namespace,
                identifier=identifier,
                limit=10,
                now=now,
            )
            assert blocked.allowed is False
            assert blocked.count == 13
            assert identifier not in key_hash

        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    insert(RateLimit).values(
                        key_hash=f"neg_{uuid.uuid4().hex}",
                        window_start=old_window,
                        count=-1,
                    )
                )

        with engine.begin() as conn:
            conn.execute(
                insert(RateLimit).values(key_hash=key_hash, window_start=old_window, count=3)
            )
            deleted = cleanup_expired_rate_limits(conn, now=now)
            assert deleted >= 1
            kept = conn.execute(
                select(RateLimit.count).where(
                    RateLimit.key_hash == key_hash,
                    RateLimit.window_start == compute_window_start(now),
                )
            ).scalar_one()
            assert kept == 13
    finally:
        with engine.begin() as conn:
            conn.execute(delete(RateLimit).where(RateLimit.key_hash == key_hash))
        engine.dispose()


def test_licentra_app_denied_ddl_and_alembic_version_access() -> None:
    engine = _app_engine()
    try:
        for stmt in (
            "ALTER TABLE users ADD COLUMN should_fail text",
            "DROP TABLE users",
            "SELECT version_num FROM alembic_version",
        ):
            with pytest.raises(ProgrammingError) as exc_info:
                with engine.begin() as conn:
                    conn.execute(text(stmt))
            assert isinstance(exc_info.value.orig, InsufficientPrivilege)
    finally:
        engine.dispose()
