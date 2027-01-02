import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from app.core import idempotency as idempotency_module
from app.core.db import Base

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0012_idempotency_keys.py"
)
_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"
_TABLE_NAME = "idempotency_keys"


@dataclass
class _CapturedOps:
    metadata: sa.MetaData = field(default_factory=sa.MetaData)
    tables_created: dict[str, sa.Table] = field(default_factory=dict)
    indexes_created: dict[str, tuple[str, list[str]]] = field(default_factory=dict)
    indexes_dropped: list[tuple[str, str]] = field(default_factory=list)
    tables_dropped: list[str] = field(default_factory=list)
    sql: list[str] = field(default_factory=list)


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0012", _MIGRATION_PATH)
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

    def _create_index(index_name: str, table_name: str, columns: list[str]) -> None:
        ops.indexes_created[index_name] = (table_name, list(columns))

    monkeypatch.setattr(mig.op, "create_table", _create_table)
    monkeypatch.setattr(mig.op, "create_index", _create_index)
    monkeypatch.setattr(mig.op, "execute", ops.sql.append)
    mig.upgrade()
    return mig, ops


def test_0012_revision_chain_and_upgrade_order(monkeypatch: pytest.MonkeyPatch) -> None:
    mig, ops = _capture_upgrade(monkeypatch)
    assert mig.revision == "0012_idempotency_keys"
    assert mig.down_revision == "0011_published_rights_versions"
    assert list(ops.tables_created.keys()) == [_TABLE_NAME]
    assert ops.indexes_created == {
        "ix_idempotency_keys_org_expires_at": (_TABLE_NAME, ["org_id", "expires_at"])
    }
    assert idempotency_module.IdempotencyKey.__tablename__ in Base.metadata.tables


def test_0012_orm_migration_parity_and_constraints(monkeypatch: pytest.MonkeyPatch) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    mig_table = ops.tables_created[_TABLE_NAME]
    orm_table = Base.metadata.tables[_TABLE_NAME]

    assert list(mig_table.columns.keys()) == list(orm_table.columns.keys())
    for col_name in mig_table.columns.keys():
        m_col = mig_table.columns[col_name]
        o_col = orm_table.columns[col_name]
        assert m_col.nullable == o_col.nullable, col_name
        assert type(m_col.type) is type(o_col.type), col_name
        assert m_col.primary_key == o_col.primary_key, col_name

    mig_uniques = {
        c.name: tuple(col.name for col in c.columns)
        for c in mig_table.constraints
        if isinstance(c, sa.UniqueConstraint)
    }
    orm_uniques = {
        c.name: tuple(col.name for col in c.columns)
        for c in orm_table.constraints
        if isinstance(c, sa.UniqueConstraint)
    }
    assert mig_uniques == orm_uniques
    assert mig_uniques == {
        "uq_idempotency_keys_org_id": ("org_id", "id"),
        "uq_idempotency_keys_org_key_route": ("org_id", "key", "route"),
    }

    mig_checks = {
        c.name: str(c.sqltext) for c in mig_table.constraints if isinstance(c, sa.CheckConstraint)
    }
    orm_checks = {
        c.name: str(c.sqltext) for c in orm_table.constraints if isinstance(c, sa.CheckConstraint)
    }
    assert mig_checks == orm_checks
    assert set(mig_checks.keys()) == {
        "ck_idempotency_keys_key_format",
        "ck_idempotency_keys_route_non_blank",
        "ck_idempotency_keys_body_hash_hex",
        "ck_idempotency_keys_response_status_range",
        "ck_idempotency_keys_response_body_object",
        "ck_idempotency_keys_expires_after_created",
    }

    mig_fks = {
        c.name: (tuple(e.target_fullname for e in c.elements), c.ondelete)
        for c in mig_table.constraints
        if isinstance(c, sa.ForeignKeyConstraint)
    }
    orm_fks = {
        c.name: (tuple(e.target_fullname for e in c.elements), c.ondelete)
        for c in orm_table.constraints
        if isinstance(c, sa.ForeignKeyConstraint)
    }
    assert mig_fks == orm_fks
    assert mig_fks == {
        "fk_idempotency_keys_org_id_organizations": (("organizations.id",), "CASCADE"),
        "fk_idempotency_keys_created_by_users": (("users.id",), "SET NULL"),
    }

    orm_indexes = {idx.name: [col.name for col in idx.columns] for idx in orm_table.indexes}
    assert orm_indexes == {"ix_idempotency_keys_org_expires_at": ["org_id", "expires_at"]}


def test_0012_forced_rls_and_select_insert_only_grants(monkeypatch: pytest.MonkeyPatch) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    assert ops.sql == [
        "ALTER TABLE public.idempotency_keys ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE public.idempotency_keys FORCE ROW LEVEL SECURITY",
        (
            "CREATE POLICY tenant ON public.idempotency_keys FOR ALL "
            f"USING (org_id = {_APP_ORG_EXPR}) "
            f"WITH CHECK (org_id = {_APP_ORG_EXPR})"
        ),
        "REVOKE ALL ON TABLE public.idempotency_keys FROM PUBLIC",
        "REVOKE ALL ON TABLE public.idempotency_keys FROM licentra_app",
        "GRANT SELECT, INSERT ON TABLE public.idempotency_keys TO licentra_app",
    ]
    joined = "\n".join(ops.sql).upper()
    assert "DELETE" not in joined
    assert "UPDATE" not in joined
    assert "LICENTRA_DISPATCH" not in joined
    assert "LICENTRA_PURGE" not in joined


def test_0012_downgrade_reverses_rls_grants_index_and_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mig = _load_migration()
    ops = _CapturedOps()
    monkeypatch.setattr(mig.op, "execute", ops.sql.append)
    monkeypatch.setattr(
        mig.op,
        "drop_index",
        lambda idx, table_name: ops.indexes_dropped.append((idx, table_name)),
    )
    monkeypatch.setattr(mig.op, "drop_table", ops.tables_dropped.append)
    mig.downgrade()

    assert ops.sql == [
        "REVOKE ALL ON TABLE public.idempotency_keys FROM PUBLIC",
        "REVOKE ALL ON TABLE public.idempotency_keys FROM licentra_app",
        "DROP POLICY IF EXISTS tenant ON public.idempotency_keys",
        "ALTER TABLE public.idempotency_keys NO FORCE ROW LEVEL SECURITY",
        "ALTER TABLE public.idempotency_keys DISABLE ROW LEVEL SECURITY",
    ]
    assert ops.indexes_dropped == [("ix_idempotency_keys_org_expires_at", _TABLE_NAME)]
    assert ops.tables_dropped == [_TABLE_NAME]
