import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from app.core.db import Base
from app.modules.agreements import models as agreements_models  # noqa: F401
from app.modules.audit import models as audit_models  # noqa: F401
from app.modules.catalog import models as catalog_models  # noqa: F401
from app.modules.identity import models as identity_models  # noqa: F401

_MIGRATION_PATH = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0006_documents.py"
_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"


@dataclass
class _CapturedOps:
    metadata: sa.MetaData = field(default_factory=sa.MetaData)
    tables_created: dict[str, sa.Table] = field(default_factory=dict)
    tables_dropped: list[str] = field(default_factory=list)
    indexes_created: dict[str, tuple[str, list[Any]]] = field(default_factory=dict)
    indexes_dropped: list[tuple[str, str]] = field(default_factory=list)
    sql: list[str] = field(default_factory=list)


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0006", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _capture_upgrade(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, _CapturedOps]:
    mig = _load_migration()
    ops = _CapturedOps()
    sa.Table("organizations", ops.metadata, sa.Column("id", postgresql.UUID(as_uuid=True)))
    sa.Table("users", ops.metadata, sa.Column("id", postgresql.UUID(as_uuid=True)))
    sa.Table(
        "agreements",
        ops.metadata,
        sa.Column("org_id", postgresql.UUID(as_uuid=True)),
        sa.Column("id", postgresql.UUID(as_uuid=True)),
    )

    def _create_table(name: str, *elements: Any) -> None:
        ops.tables_created[name] = sa.Table(name, ops.metadata, *elements)

    def _create_index(name: str, table_name: str, columns: list[Any]) -> None:
        ops.indexes_created[name] = (table_name, columns)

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


def test_migration_0006_revision_metadata() -> None:
    mig = _load_migration()
    assert mig.revision == "0006_documents"
    assert mig.down_revision == "0005_assets_and_links"


def test_migration_0006_matches_orm_columns_constraints_and_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    assert tuple(ops.tables_created.keys()) == ("documents",)
    assert "documents" in Base.metadata.tables

    mig_table = ops.tables_created["documents"]
    orm_table = Base.metadata.tables["documents"]
    expected_cols = {
        "id",
        "org_id",
        "agreement_id",
        "kind",
        "version_no",
        "sha256",
        "storage_key",
        "page_count",
        "processing_status",
        "created_at",
        "created_by",
    }
    assert set(mig_table.columns.keys()) == expected_cols
    assert set(orm_table.columns.keys()) == expected_cols
    for col_name in expected_cols:
        assert type(mig_table.columns[col_name].type) is type(orm_table.columns[col_name].type)
        assert mig_table.columns[col_name].nullable == orm_table.columns[col_name].nullable

    mig_cons = _constraints_by_name(mig_table)
    orm_cons = _constraints_by_name(orm_table)
    assert set(mig_cons.keys()) == set(orm_cons.keys())

    for uq_name in (
        "uq_documents_org_id",
        "uq_documents_org_agreement_version",
        "uq_documents_org_agreement_sha256",
    ):
        assert isinstance(mig_cons[uq_name], sa.UniqueConstraint)

    fk = mig_cons["fk_documents_org_agreement"]
    assert isinstance(fk, sa.ForeignKeyConstraint)
    assert [col.name for col in fk.columns] == ["org_id", "agreement_id"]
    assert [el.target_fullname for el in fk.elements] == ["agreements.org_id", "agreements.id"]
    assert fk.ondelete == "RESTRICT"

    assert _check_sql(mig_cons, "ck_documents_kind") == "kind IN ('base', 'amendment', 'extension')"
    assert _check_sql(mig_cons, "ck_documents_version_no_positive") == "version_no >= 1"
    assert _check_sql(mig_cons, "ck_documents_sha256_hex") == "sha256 ~ '^[0-9a-f]{64}$'"
    assert _check_sql(mig_cons, "ck_documents_page_count_positive") == "page_count >= 1"
    assert _check_sql(mig_cons, "ck_documents_processing_status") == (
        "processing_status IN ('uploaded', 'processing', 'ready_for_review', 'failed')"
    )
    assert _check_sql(mig_cons, "ck_documents_storage_key_non_blank") == "btrim(storage_key) <> ''"

    assert "ix_documents_org_agreement_version" in ops.indexes_created
    idx_table, idx_cols = ops.indexes_created["ix_documents_org_agreement_version"]
    assert idx_table == "documents"
    assert [str(c) for c in idx_cols] == ["org_id", "agreement_id", "version_no DESC"]


def test_migration_0006_rls_grants_and_downgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    _mig, up = _capture_upgrade(monkeypatch)
    assert up.sql == [
        "ALTER TABLE public.documents ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE public.documents FORCE ROW LEVEL SECURITY",
        (
            "CREATE POLICY tenant ON public.documents FOR ALL "
            f"USING (org_id = {_APP_ORG_EXPR}) WITH CHECK (org_id = {_APP_ORG_EXPR})"
        ),
        "REVOKE ALL ON TABLE public.documents FROM PUBLIC",
        "REVOKE ALL ON TABLE public.documents FROM licentra_app",
        "GRANT SELECT, INSERT, UPDATE ON TABLE public.documents TO licentra_app",
    ]
    assert not any("DELETE" in stmt for stmt in up.sql)

    _mig_d, down = _capture_downgrade(monkeypatch)
    assert down.sql == [
        "REVOKE ALL ON TABLE public.documents FROM PUBLIC",
        "REVOKE ALL ON TABLE public.documents FROM licentra_app",
        "DROP POLICY IF EXISTS tenant ON public.documents",
    ]
    assert down.indexes_dropped == [("documents", "ix_documents_org_agreement_version")]
    assert down.tables_dropped == ["documents"]
