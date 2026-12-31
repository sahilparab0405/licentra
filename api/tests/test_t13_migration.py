import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from app.core.db import Base
from app.jobs import models as jobs_models  # noqa: F401
from app.modules.identity import models as identity_models  # noqa: F401

_MIGRATION_PATH = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0007_jobs.py"
_ALEMBIC_ENV_PATH = Path(__file__).resolve().parents[1] / "alembic" / "env.py"
_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"


@dataclass
class _CapturedOps:
    metadata: sa.MetaData = field(default_factory=sa.MetaData)
    tables_created: dict[str, sa.Table] = field(default_factory=dict)
    tables_dropped: list[str] = field(default_factory=list)
    indexes_created: dict[str, tuple[str, list[Any], dict[str, Any]]] = field(default_factory=dict)
    indexes_dropped: list[tuple[str, str]] = field(default_factory=list)
    sql: list[str] = field(default_factory=list)


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0007", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _capture_upgrade(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, _CapturedOps]:
    mig = _load_migration()
    ops = _CapturedOps()
    sa.Table("organizations", ops.metadata, sa.Column("id", postgresql.UUID(as_uuid=True)))
    sa.Table("users", ops.metadata, sa.Column("id", postgresql.UUID(as_uuid=True)))

    def _create_table(name: str, *elements: Any) -> None:
        ops.tables_created[name] = sa.Table(name, ops.metadata, *elements)

    def _create_index(name: str, table_name: str, columns: list[Any], **kwargs: Any) -> None:
        ops.indexes_created[name] = (table_name, columns, kwargs)

    monkeypatch.setattr(mig.op, "create_table", _create_table)
    monkeypatch.setattr(mig.op, "create_index", _create_index)
    monkeypatch.setattr(mig.op, "execute", ops.sql.append)
    mig.upgrade()
    return mig, ops


def _capture_downgrade(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, _CapturedOps]:
    mig = _load_migration()
    ops = _CapturedOps()

    def _drop_index(name: str, *, table_name: str) -> None:
        ops.indexes_dropped.append((table_name, name))

    monkeypatch.setattr(mig.op, "drop_index", _drop_index)
    monkeypatch.setattr(mig.op, "drop_table", ops.tables_dropped.append)
    monkeypatch.setattr(mig.op, "execute", ops.sql.append)
    mig.downgrade()
    return mig, ops


def _constraints_by_name(table: sa.Table) -> dict[str, sa.Constraint]:
    return {str(c.name): c for c in table.constraints if c.name is not None}


def _check_sql(constraints: dict[str, sa.Constraint], name: str) -> str:
    con = constraints[name]
    assert isinstance(con, sa.CheckConstraint)
    return str(con.sqltext)


def test_migration_0007_revision_metadata_and_env_registration() -> None:
    mig = _load_migration()
    assert mig.revision == "0007_jobs"
    assert mig.down_revision == "0006_documents"

    env_source = _ALEMBIC_ENV_PATH.read_text(encoding="utf-8")
    assert "from app.jobs import models as _jobs_models" in env_source


def test_migration_0007_matches_orm_columns_constraints_and_indexes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    assert tuple(ops.tables_created.keys()) == ("jobs",)
    assert "jobs" in Base.metadata.tables

    mig_table = ops.tables_created["jobs"]
    orm_table = Base.metadata.tables["jobs"]
    expected_cols = {
        "id",
        "org_id",
        "type",
        "payload",
        "status",
        "stage",
        "attempts",
        "max_attempts",
        "run_after",
        "lease_token",
        "locked_until",
        "heartbeat_at",
        "dedupe_key",
        "last_error_code",
        "started_at",
        "finished_at",
        "created_at",
        "created_by",
    }
    assert set(mig_table.columns.keys()) == expected_cols
    assert set(orm_table.columns.keys()) == expected_cols
    for col_name in expected_cols:
        assert type(mig_table.columns[col_name].type) is type(orm_table.columns[col_name].type)
        assert mig_table.columns[col_name].nullable == orm_table.columns[col_name].nullable

    assert orm_table.columns["stage"].nullable is True
    assert orm_table.columns["payload"].server_default is not None
    assert str(orm_table.columns["status"].server_default.arg) == "'queued'"  # type: ignore[union-attr]
    assert str(orm_table.columns["attempts"].server_default.arg) == "0"  # type: ignore[union-attr]
    assert str(orm_table.columns["max_attempts"].server_default.arg) == "4"  # type: ignore[union-attr]

    mig_cons = _constraints_by_name(mig_table)
    orm_cons = _constraints_by_name(orm_table)
    assert set(mig_cons.keys()) == set(orm_cons.keys())
    assert isinstance(mig_cons["uq_jobs_org_id"], sa.UniqueConstraint)

    assert _check_sql(mig_cons, "ck_jobs_type_non_blank") == "btrim(type) <> ''"
    assert _check_sql(mig_cons, "ck_jobs_payload_object") == "jsonb_typeof(payload) = 'object'"
    assert _check_sql(mig_cons, "ck_jobs_status") == (
        "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')"
    )
    assert _check_sql(mig_cons, "ck_jobs_stage") == (
        "stage IS NULL OR stage IN ('validate', 'text', 'segment', 'extract', 'ground', 'sweep')"
    )
    assert _check_sql(mig_cons, "ck_jobs_attempts_non_negative") == "attempts >= 0"
    assert _check_sql(mig_cons, "ck_jobs_max_attempts_positive") == "max_attempts >= 1"
    assert _check_sql(mig_cons, "ck_jobs_attempts_within_max") == "attempts <= max_attempts"
    assert _check_sql(mig_cons, "ck_jobs_dedupe_key_non_blank") == (
        "dedupe_key IS NULL OR btrim(dedupe_key) <> ''"
    )
    assert _check_sql(mig_cons, "ck_jobs_last_error_code_non_blank") == (
        "last_error_code IS NULL OR btrim(last_error_code) <> ''"
    )
    assert _check_sql(mig_cons, "ck_jobs_running_lease") == (
        "status <> 'running' OR (lease_token IS NOT NULL AND locked_until IS NOT NULL)"
    )

    assert set(ops.indexes_created.keys()) == {
        "ix_jobs_status_run_after",
        "uq_jobs_org_dedupe_active",
        "ix_jobs_running_locked_until",
    }
    queue_tbl, queue_cols, queue_kw = ops.indexes_created["ix_jobs_status_run_after"]
    assert queue_tbl == "jobs"
    assert queue_cols == ["status", "run_after"]
    assert queue_kw == {}

    dedupe_tbl, dedupe_cols, dedupe_kw = ops.indexes_created["uq_jobs_org_dedupe_active"]
    assert dedupe_tbl == "jobs"
    assert dedupe_cols == ["org_id", "dedupe_key"]
    assert dedupe_kw["unique"] is True
    assert str(dedupe_kw["postgresql_where"]) == (
        "dedupe_key IS NOT NULL AND status IN ('queued', 'running')"
    )

    lease_tbl, lease_cols, lease_kw = ops.indexes_created["ix_jobs_running_locked_until"]
    assert lease_tbl == "jobs"
    assert lease_cols == ["locked_until"]
    assert str(lease_kw["postgresql_where"]) == "status = 'running'"


def test_migration_0007_rls_dispatch_policies_grants_and_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, up = _capture_upgrade(monkeypatch)
    assert up.sql == [
        "ALTER TABLE public.jobs ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE public.jobs FORCE ROW LEVEL SECURITY",
        (
            "CREATE POLICY tenant ON public.jobs FOR ALL "
            f"USING (org_id = {_APP_ORG_EXPR}) WITH CHECK (org_id = {_APP_ORG_EXPR})"
        ),
        (
            "CREATE POLICY dispatch_select ON public.jobs "
            "FOR SELECT TO licentra_dispatch "
            "USING ("
            "status IN ('queued', 'running') "
            "OR ("
            "status = 'failed' "
            "AND attempts >= max_attempts "
            "AND last_error_code IN ('lease_expired_max_attempts', 'max_attempts_exceeded')"
            ")"
            ")"
        ),
        (
            "CREATE POLICY dispatch_update ON public.jobs "
            "FOR UPDATE TO licentra_dispatch "
            "USING (status IN ('queued', 'running')) "
            "WITH CHECK (status IN ('running', 'failed'))"
        ),
        "REVOKE ALL ON TABLE public.jobs FROM PUBLIC",
        "REVOKE ALL ON TABLE public.jobs FROM licentra_app",
        "REVOKE ALL ON TABLE public.jobs FROM licentra_dispatch",
        "GRANT SELECT, INSERT, UPDATE ON TABLE public.jobs TO licentra_app",
        "GRANT SELECT ON TABLE public.jobs TO licentra_dispatch",
        (
            "GRANT UPDATE (status, attempts, lease_token, locked_until, "
            "last_error_code, started_at, finished_at) ON TABLE public.jobs TO licentra_dispatch"
        ),
    ]
    assert not any("DELETE" in stmt for stmt in up.sql)
    assert "GRANT SELECT, UPDATE ON TABLE public.jobs TO licentra_dispatch" not in up.sql

    _mig_d, down = _capture_downgrade(monkeypatch)
    assert down.sql == [
        "REVOKE ALL ON TABLE public.jobs FROM PUBLIC",
        "REVOKE ALL ON TABLE public.jobs FROM licentra_app",
        (
            "REVOKE UPDATE (status, attempts, lease_token, locked_until, "
            "last_error_code, started_at, finished_at) ON TABLE public.jobs FROM licentra_dispatch"
        ),
        "REVOKE ALL ON TABLE public.jobs FROM licentra_dispatch",
        "DROP POLICY IF EXISTS dispatch_update ON public.jobs",
        "DROP POLICY IF EXISTS dispatch_select ON public.jobs",
        "DROP POLICY IF EXISTS tenant ON public.jobs",
        "ALTER TABLE public.jobs NO FORCE ROW LEVEL SECURITY",
        "ALTER TABLE public.jobs DISABLE ROW LEVEL SECURITY",
    ]
    assert down.indexes_dropped == [
        ("jobs", "ix_jobs_running_locked_until"),
        ("jobs", "uq_jobs_org_dedupe_active"),
        ("jobs", "ix_jobs_status_run_after"),
    ]
    assert down.tables_dropped == ["jobs"]
