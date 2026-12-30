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

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0005_assets_and_links.py"
)

_EXPECTED_TABLES = ("assets", "asset_agreements")

_EXPECTED_GRANTS: dict[str, str] = {
    "assets": "SELECT, INSERT, UPDATE",
    "asset_agreements": "SELECT, INSERT, DELETE",
}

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
    spec = importlib.util.spec_from_file_location("migration_0005", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _capture_upgrade(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, _CapturedOps]:
    mig = _load_migration()
    ops = _CapturedOps()
    # Stub referenced parent tables so SQLAlchemy binds composite FKs in-memory.
    sa.Table("organizations", ops.metadata, sa.Column("id", postgresql.UUID(as_uuid=True)))
    sa.Table("users", ops.metadata, sa.Column("id", postgresql.UUID(as_uuid=True)))
    for parent in ("campaigns", "creators", "agreements"):
        sa.Table(
            parent,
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


def test_migration_0005_revision_metadata() -> None:
    mig = _load_migration()
    assert mig.revision == "0005_assets_and_links"
    assert mig.down_revision == "0004_catalog_agreements_audit"


def test_migration_0005_creates_assets_tables_and_matches_orm_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    assert tuple(ops.tables_created.keys()) == _EXPECTED_TABLES

    for table_name in _EXPECTED_TABLES:
        assert table_name in Base.metadata.tables
        orm_table = Base.metadata.tables[table_name]
        mig_table = ops.tables_created[table_name]

        assert set(mig_table.columns.keys()) == set(orm_table.columns.keys())
        for col_name, mig_col in mig_table.columns.items():
            orm_col = orm_table.columns[col_name]
            assert mig_col.nullable == orm_col.nullable, f"{table_name}.{col_name} nullability"
            assert mig_col.primary_key == orm_col.primary_key, f"{table_name}.{col_name} pk"
            assert type(mig_col.type) is type(orm_col.type), f"{table_name}.{col_name} type"

        mig_cons = set(_constraints_by_name(mig_table).keys())
        orm_cons = set(_constraints_by_name(orm_table).keys())
        assert mig_cons == orm_cons, f"{table_name} constraint names differ"

        mig_idxs = {
            idx_name for idx_name, (tbl, _cols) in ops.indexes_created.items() if tbl == table_name
        }
        orm_idxs = {str(idx.name) for idx in orm_table.indexes if idx.name is not None}
        assert mig_idxs == orm_idxs, f"{table_name} index names differ"

    asset_cols = ops.tables_created["assets"].columns
    assert asset_cols["campaign_id"].nullable is False
    assert asset_cols["creator_id"].nullable is False
    assert asset_cols["type"].nullable is False
    assert asset_cols["title"].nullable is False
    assert asset_cols["external_url"].nullable is True
    assert asset_cols["storage_key"].nullable is True
    assert asset_cols["sha256"].nullable is True
    assert asset_cols["delivered_on"].nullable is True
    assert asset_cols["first_published_on"].nullable is True
    assert isinstance(asset_cols["delivered_on"].type, sa.Date)
    assert isinstance(asset_cols["first_published_on"].type, sa.Date)
    assert isinstance(asset_cols["created_at"].type, sa.DateTime)
    assert asset_cols["created_at"].type.timezone is True
    assert asset_cols["created_by"].nullable is True


def test_migration_0005_constraints_composite_fks_and_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)

    for table_name in _EXPECTED_TABLES:
        mig_table = ops.tables_created[table_name]
        constraints = _constraints_by_name(mig_table)

        uq = constraints[f"uq_{table_name}_org_id"]
        assert isinstance(uq, sa.UniqueConstraint)
        assert [c.name for c in uq.columns] == ["org_id", "id"]

        org_fks = [
            fk
            for fk in mig_table.columns["org_id"].foreign_keys
            if fk.target_fullname == "organizations.id"
        ]
        assert len(org_fks) == 1 and org_fks[0].ondelete == "CASCADE"

        cb_fks = list(mig_table.columns["created_by"].foreign_keys)
        assert len(cb_fks) == 1
        assert cb_fks[0].target_fullname == "users.id"
        assert cb_fks[0].ondelete == "SET NULL"

    expected_fks: dict[str, dict[str, tuple[list[str], list[str], str]]] = {
        "assets": {
            "fk_assets_org_campaign": (
                ["org_id", "campaign_id"],
                ["campaigns.org_id", "campaigns.id"],
                "RESTRICT",
            ),
            "fk_assets_org_creator": (
                ["org_id", "creator_id"],
                ["creators.org_id", "creators.id"],
                "RESTRICT",
            ),
        },
        "asset_agreements": {
            "fk_asset_agreements_org_asset": (
                ["org_id", "asset_id"],
                ["assets.org_id", "assets.id"],
                "CASCADE",
            ),
            "fk_asset_agreements_org_agreement": (
                ["org_id", "agreement_id"],
                ["agreements.org_id", "agreements.id"],
                "RESTRICT",
            ),
        },
    }
    for table_name, fk_map in expected_fks.items():
        constraints = _constraints_by_name(ops.tables_created[table_name])
        for fk_name, (local_cols, ref_cols, ondelete) in fk_map.items():
            fk = constraints[fk_name]
            assert isinstance(fk, sa.ForeignKeyConstraint)
            assert [el.parent.name for el in fk.elements] == local_cols
            assert [el.target_fullname for el in fk.elements] == ref_cols
            assert fk.ondelete == ondelete

    aa_uq = _constraints_by_name(ops.tables_created["asset_agreements"])[
        "uq_asset_agreements_org_asset_agreement"
    ]
    assert isinstance(aa_uq, sa.UniqueConstraint)
    assert [c.name for c in aa_uq.columns] == ["org_id", "asset_id", "agreement_id"]

    asset_cons = _constraints_by_name(ops.tables_created["assets"])
    assert _check_sql(asset_cons, "ck_assets_type") == (
        "type IN ('video', 'image', 'audio', 'story', 'carousel', 'other')"
    )
    assert _check_sql(asset_cons, "ck_assets_location_exclusive") == (
        "num_nonnulls(external_url, storage_key) <= 1"
    )
    assert _check_sql(asset_cons, "ck_assets_sha256_hex") == (
        "sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'"
    )
    # Confirm no artificial ordering constraint between delivered_on and first_published_on.
    for con in asset_cons.values():
        if isinstance(con, sa.CheckConstraint):
            assert "delivered_on" not in str(con.sqltext)
            assert "first_published_on" not in str(con.sqltext)


def test_migration_0005_enforces_rls_revokes_and_least_privilege_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    sql = ops.sql

    for stmt in sql:
        upper = stmt.upper()
        assert "CREATE ROLE" not in upper
        assert "SECURITY DEFINER" not in upper
        assert "CREATE FUNCTION" not in upper
        assert "SET LOCAL ROLE" not in upper
        assert "LICENTRA_DISPATCH" not in upper

    for table_name, expected_privs in _EXPECTED_GRANTS.items():
        enable_stmt = f"ALTER TABLE public.{table_name} ENABLE ROW LEVEL SECURITY"
        force_stmt = f"ALTER TABLE public.{table_name} FORCE ROW LEVEL SECURITY"
        policy_stmt = (
            f"CREATE POLICY tenant ON public.{table_name} "
            "FOR ALL "
            f"USING (org_id = {_APP_ORG_EXPR}) "
            f"WITH CHECK (org_id = {_APP_ORG_EXPR})"
        )
        revoke_pub = f"REVOKE ALL ON TABLE public.{table_name} FROM PUBLIC"
        revoke_app = f"REVOKE ALL ON TABLE public.{table_name} FROM licentra_app"
        grant_stmt = f"GRANT {expected_privs} ON TABLE public.{table_name} TO licentra_app"

        assert enable_stmt in sql
        assert force_stmt in sql
        assert policy_stmt in sql
        assert revoke_pub in sql
        assert revoke_app in sql
        assert grant_stmt in sql
        assert sql.index(revoke_pub) < sql.index(grant_stmt)
        assert sql.index(revoke_app) < sql.index(grant_stmt)

    grant_stmts = [s for s in sql if s.startswith("GRANT ")]
    assert len(grant_stmts) == 2
    assert "DELETE" not in [s for s in grant_stmts if "public.assets " in s][0]
    assert "TRUNCATE" not in [s for s in grant_stmts if "public.assets " in s][0]


def test_migration_0005_downgrade_revokes_drops_policies_and_tables_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_downgrade(monkeypatch)
    sql = ops.sql

    assert ops.tables_dropped == ["asset_agreements", "assets"]
    assert ops.indexes_dropped == [
        ("asset_agreements", "ix_asset_agreements_org_agreement"),
        ("assets", "ix_assets_org_creator"),
        ("assets", "ix_assets_org_campaign"),
        ("assets", "ix_assets_org_created_id"),
    ]

    for stmt in sql:
        assert "DISABLE ROW LEVEL SECURITY" not in stmt.upper()
        assert "NO FORCE ROW LEVEL SECURITY" not in stmt.upper()

    for table_name in reversed(_EXPECTED_TABLES):
        revoke_pub = f"REVOKE ALL ON TABLE public.{table_name} FROM PUBLIC"
        revoke_app = f"REVOKE ALL ON TABLE public.{table_name} FROM licentra_app"
        drop_pol = f"DROP POLICY IF EXISTS tenant ON public.{table_name}"
        assert revoke_pub in sql
        assert revoke_app in sql
        assert drop_pol in sql
        assert sql.index(revoke_pub) < sql.index(drop_pol)
        assert sql.index(revoke_app) < sql.index(drop_pol)

    assert len(sql) == len(_EXPECTED_TABLES) * 3
