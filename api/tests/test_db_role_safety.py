import os
import sys
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.core.db import UnsafeDatabaseRoleError, create_db_engine, verify_runtime_role
from app.main import create_app

pytestmark = pytest.mark.postgres


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        pytest.fail(
            f"{name} must be set to run PostgreSQL integration tests (never skip silently)."
        )
    return value


def _role_url(admin_url: str, username: str, password: str) -> str:
    url = make_url(admin_url)
    return url.set(username=username, password=password).render_as_string(hide_password=False)


def _temp_name(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _admin_engine() -> Engine:
    return create_engine(_require_env("TEST_ADMIN_DATABASE_URL"), isolation_level="AUTOCOMMIT")


def _drop_role_safely(admin: Engine, role_name: str) -> None:
    with admin.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :role_name"),
            {"role_name": role_name},
        ).scalar_one_or_none()
        if exists is not None:
            conn.execute(text(f'DROP OWNED BY "{role_name}"'))
            conn.execute(text(f'DROP ROLE "{role_name}"'))


def _assert_role_rejected(role_url: str, expected_fragment: str) -> None:
    settings = Settings(database_url=role_url)  # type: ignore[arg-type]
    app = create_app(settings=settings)
    with pytest.raises(UnsafeDatabaseRoleError) as exc_info:
        with TestClient(app):
            pass
    message = str(exc_info.value)
    assert expected_fragment in message
    assert "test_pw_" not in message


def test_migration_url_absent_in_test_process() -> None:
    assert "MIGRATION_DATABASE_URL" not in os.environ


def test_safe_licentra_app_starts_and_readyz_returns_200() -> None:
    app_url = _require_env("TEST_DATABASE_URL")
    settings = Settings(database_url=app_url)  # type: ignore[arg-type]
    app = create_app(settings=settings)
    with TestClient(app) as client:
        assert client.get("/api/v1/healthz").status_code == 200
        ready = client.get("/api/v1/readyz")
        assert ready.status_code == 200
        assert ready.json() == {"status": "ready"}


@pytest.mark.parametrize(
    ("role_flags", "expected_flag"),
    [
        ("SUPERUSER", "rolsuper"),
        ("NOSUPERUSER BYPASSRLS", "rolbypassrls"),
        ("NOSUPERUSER NOBYPASSRLS CREATEDB", "rolcreatedb"),
        ("NOSUPERUSER NOBYPASSRLS CREATEROLE", "rolcreaterole"),
    ],
)
def test_unsafe_direct_role_attributes_rejected(role_flags: str, expected_flag: str) -> None:
    admin_url = _require_env("TEST_ADMIN_DATABASE_URL")
    admin = _admin_engine()
    role = _temp_name("t02_bad")
    pw = f"test_pw_{uuid.uuid4().hex}"
    try:
        with admin.connect() as conn:
            conn.execute(text(f"CREATE ROLE \"{role}\" LOGIN {role_flags} PASSWORD '{pw}'"))
        _assert_role_rejected(_role_url(admin_url, role, pw), expected_flag)
    finally:
        _drop_role_safely(admin, role)
        admin.dispose()


def test_direct_membership_in_licentra_owner_rejected() -> None:
    admin_url = _require_env("TEST_ADMIN_DATABASE_URL")
    admin = _admin_engine()
    role = _temp_name("t02_direct_owner")
    pw = f"test_pw_{uuid.uuid4().hex}"
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS '
                    f"NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD '{pw}'"
                )
            )
            conn.execute(text(f'GRANT licentra_owner TO "{role}"'))
        _assert_role_rejected(_role_url(admin_url, role, pw), "licentra_owner")
    finally:
        _drop_role_safely(admin, role)
        admin.dispose()


def test_direct_membership_in_bypassrls_role_rejected() -> None:
    admin_url = _require_env("TEST_ADMIN_DATABASE_URL")
    admin = _admin_engine()
    priv_role = _temp_name("t02_priv_bprls")
    role = _temp_name("t02_direct_bprls")
    pw = f"test_pw_{uuid.uuid4().hex}"
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE ROLE "{priv_role}" NOLOGIN NOSUPERUSER BYPASSRLS'))
            conn.execute(
                text(
                    f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS '
                    f"NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD '{pw}'"
                )
            )
            conn.execute(text(f'GRANT "{priv_role}" TO "{role}"'))
        _assert_role_rejected(_role_url(admin_url, role, pw), priv_role)
    finally:
        _drop_role_safely(admin, role)
        _drop_role_safely(admin, priv_role)
        admin.dispose()


def test_transitive_membership_to_licentra_owner_rejected() -> None:
    admin_url = _require_env("TEST_ADMIN_DATABASE_URL")
    admin = _admin_engine()
    mid_role = _temp_name("t02_mid_owner")
    role = _temp_name("t02_trans_owner")
    pw = f"test_pw_{uuid.uuid4().hex}"
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE ROLE "{mid_role}" NOLOGIN NOINHERIT'))
            conn.execute(
                text(
                    f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS '
                    f"NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD '{pw}'"
                )
            )
            conn.execute(text(f'GRANT licentra_owner TO "{mid_role}"'))
            conn.execute(text(f'GRANT "{mid_role}" TO "{role}"'))
        _assert_role_rejected(_role_url(admin_url, role, pw), "licentra_owner")
    finally:
        _drop_role_safely(admin, role)
        _drop_role_safely(admin, mid_role)
        admin.dispose()


def test_transitive_membership_to_bypassrls_role_rejected() -> None:
    admin_url = _require_env("TEST_ADMIN_DATABASE_URL")
    admin = _admin_engine()
    priv_role = _temp_name("t02_priv_trans")
    mid_role = _temp_name("t02_mid_bprls")
    role = _temp_name("t02_trans_bprls")
    pw = f"test_pw_{uuid.uuid4().hex}"
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE ROLE "{priv_role}" NOLOGIN NOSUPERUSER BYPASSRLS'))
            conn.execute(text(f'CREATE ROLE "{mid_role}" NOLOGIN NOINHERIT'))
            conn.execute(
                text(
                    f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS '
                    f"NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD '{pw}'"
                )
            )
            conn.execute(text(f'GRANT "{priv_role}" TO "{mid_role}"'))
            conn.execute(text(f'GRANT "{mid_role}" TO "{role}"'))
        _assert_role_rejected(_role_url(admin_url, role, pw), priv_role)
    finally:
        _drop_role_safely(admin, role)
        _drop_role_safely(admin, mid_role)
        _drop_role_safely(admin, priv_role)
        admin.dispose()


@pytest.mark.parametrize("kind", ["regular", "partitioned"])
def test_regular_and_partitioned_table_ownership_rejected(kind: str) -> None:
    admin_url = _require_env("TEST_ADMIN_DATABASE_URL")
    admin = _admin_engine()
    role = _temp_name(f"t02_own_{kind}")
    tbl = _temp_name(f"t02_tbl_{kind}")
    pw = f"test_pw_{uuid.uuid4().hex}"
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS '
                    f"NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD '{pw}'"
                )
            )
            if kind == "regular":
                conn.execute(text(f'CREATE TABLE public."{tbl}" (id int)'))
            else:
                conn.execute(text(f'CREATE TABLE public."{tbl}" (id int) PARTITION BY RANGE (id)'))
            conn.execute(text(f'ALTER TABLE public."{tbl}" OWNER TO "{role}"'))
        _assert_role_rejected(_role_url(admin_url, role, pw), f"public.{tbl}")
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP TABLE IF EXISTS public."{tbl}"'))
        _drop_role_safely(admin, role)
        admin.dispose()


def test_foreign_table_ownership_rejected_via_test_only_file_fdw() -> None:
    admin_url = _require_env("TEST_ADMIN_DATABASE_URL")
    admin = _admin_engine()
    role = _temp_name("t02_own_fdw")
    srv = _temp_name("t02_srv")
    tbl = _temp_name("t02_ftbl")
    pw = f"test_pw_{uuid.uuid4().hex}"
    try:
        with admin.connect() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS file_fdw"))
            conn.execute(
                text(
                    f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS '
                    f"NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD '{pw}'"
                )
            )
            conn.execute(text(f'CREATE SERVER "{srv}" FOREIGN DATA WRAPPER file_fdw'))
            null_device = "NUL" if sys.platform == "win32" else "/dev/null"
            conn.execute(
                text(
                    f'CREATE FOREIGN TABLE public."{tbl}" (line text) '
                    f"SERVER \"{srv}\" OPTIONS (filename '{null_device}')"
                )
            )
            conn.execute(text(f'ALTER FOREIGN TABLE public."{tbl}" OWNER TO "{role}"'))
        _assert_role_rejected(_role_url(admin_url, role, pw), f"public.{tbl}")
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP FOREIGN TABLE IF EXISTS public."{tbl}"'))
            conn.execute(text(f'DROP SERVER IF EXISTS "{srv}"'))
        _drop_role_safely(admin, role)
        admin.dispose()


def test_switched_role_session_rejected() -> None:
    admin_url = _require_env("TEST_ADMIN_DATABASE_URL")
    engine = create_db_engine(admin_url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET LOCAL ROLE licentra_app"))

            # Verify via a dedicated connection wrapper mimicking a pre-switched role.
            class _SwitchedConn:
                def __enter__(self) -> object:
                    return conn

                def __exit__(self, *args: object) -> None:
                    return None

            class _SwitchedEngine:
                def connect(self) -> _SwitchedConn:
                    return _SwitchedConn()

            with pytest.raises(UnsafeDatabaseRoleError, match="switched role"):
                verify_runtime_role(_SwitchedEngine())  # type: ignore[arg-type]
    finally:
        engine.dispose()


def test_unreachable_database_fails_startup_without_leaking_credentials() -> None:
    secret_pw = f"supersecret_{uuid.uuid4().hex}"
    bad_url = f"postgresql+psycopg://licentra_app:{secret_pw}@127.0.0.1:1/licentra"
    engine = create_db_engine(bad_url)
    try:
        with pytest.raises(UnsafeDatabaseRoleError) as exc_info:
            verify_runtime_role(engine)
        assert secret_pw not in str(exc_info.value)
    finally:
        engine.dispose()
