from typing import Any

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Shared SQLAlchemy declarative base for Licentra ORM models."""


_ROLE_IDENTITY_SQL = text("SELECT current_user AS current_user, session_user AS session_user")

_ROLE_FLAGS_SQL = text(
    """
    SELECT rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole
    FROM pg_roles
    WHERE rolname IN (current_user, session_user)
    ORDER BY rolname
    """
)

_PRIVILEGED_MEMBERSHIPS_SQL = text(
    """
    WITH RECURSIVE role_tree AS (
        SELECT oid, rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole
        FROM pg_roles
        WHERE rolname IN (current_user, session_user)
        UNION
        SELECT r.oid, r.rolname, r.rolsuper, r.rolbypassrls, r.rolcreatedb, r.rolcreaterole
        FROM role_tree rt
        JOIN pg_auth_members m ON m.member = rt.oid
        JOIN pg_roles r ON r.oid = m.roleid
    )
    SELECT rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole
    FROM role_tree
    WHERE rolname NOT IN (current_user, session_user)
      AND (
          rolname = 'licentra_owner'
          OR rolsuper
          OR rolbypassrls
          OR rolcreatedb
          OR rolcreaterole
      )
    ORDER BY rolname
    """
)

_OWNED_TABLES_SQL = text(
    """
    SELECT n.nspname AS schema_name, c.relname AS table_name, c.relkind AS table_kind
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_roles r ON r.oid = c.relowner
    WHERE r.rolname IN (current_user, session_user)
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
      AND n.nspname NOT LIKE 'pg_toast%'
      AND c.relkind IN ('r', 'p', 'f')
    ORDER BY n.nspname, c.relname
    """
)


class UnsafeDatabaseRoleError(RuntimeError):
    """Raised when the runtime database role violates least-privilege invariants."""


def create_db_engine(database_url: str, *, disable_prepared_statements: bool = False) -> Engine:
    connect_args: dict[str, Any] = {}
    if disable_prepared_statements:
        connect_args["prepare_threshold"] = None
    return create_engine(database_url, pool_pre_ping=True, connect_args=connect_args)


def verify_runtime_role(engine: Engine) -> None:
    try:
        with engine.connect() as conn:
            identity = conn.execute(_ROLE_IDENTITY_SQL).mappings().one()
            current_user = str(identity["current_user"])
            session_user = str(identity["session_user"])
            if current_user != session_user:
                raise UnsafeDatabaseRoleError(
                    "Runtime database session has switched role "
                    f"(session_user={session_user!r}, current_user={current_user!r})."
                )

            role_rows = conn.execute(_ROLE_FLAGS_SQL).mappings().all()
            if not role_rows:
                raise UnsafeDatabaseRoleError("Could not inspect runtime database role attributes.")
            for row in role_rows:
                bad_flags = [
                    flag
                    for flag in ("rolsuper", "rolbypassrls", "rolcreatedb", "rolcreaterole")
                    if bool(row[flag])
                ]
                if bad_flags:
                    raise UnsafeDatabaseRoleError(
                        f"Runtime role {row['rolname']!r} has disallowed attributes: "
                        + ", ".join(bad_flags)
                    )

            membership_rows = conn.execute(_PRIVILEGED_MEMBERSHIPS_SQL).mappings().all()
            if membership_rows:
                names = ", ".join(str(row["rolname"]) for row in membership_rows)
                raise UnsafeDatabaseRoleError(
                    f"Runtime role {current_user!r} can reach disallowed role(s): {names}"
                )

            owned_tables = conn.execute(_OWNED_TABLES_SQL).mappings().all()
            if owned_tables:
                names = ", ".join(
                    f"{row['schema_name']}.{row['table_name']}" for row in owned_tables
                )
                raise UnsafeDatabaseRoleError(
                    f"Runtime role {current_user!r} owns table(s): {names}"
                )
    except SQLAlchemyError as exc:
        raise UnsafeDatabaseRoleError(
            f"Unable to verify runtime database role ({type(exc).__name__})."
        ) from None


def check_db_ready(engine: Engine) -> bool:
    try:
        with engine.connect() as conn:
            return bool(conn.execute(text("SELECT 1")).scalar_one() == 1)
    except SQLAlchemyError:
        return False
