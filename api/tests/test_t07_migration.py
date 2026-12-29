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
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0004_catalog_agreements_audit.py"
)

_EXPECTED_TABLES = (
    "brands",
    "creators",
    "campaigns",
    "campaign_creators",
    "agreements",
    "audit_events",
)

_EXPECTED_GRANTS: dict[str, str] = {
    "brands": "SELECT, INSERT, UPDATE",
    "creators": "SELECT, INSERT, UPDATE",
    "campaigns": "SELECT, INSERT, UPDATE",
    "campaign_creators": "SELECT, INSERT, DELETE",
    "agreements": "SELECT, INSERT, UPDATE",
    "audit_events": "SELECT, INSERT",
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
    spec = importlib.util.spec_from_file_location("migration_0004", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _capture_upgrade(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, _CapturedOps]:
    mig = _load_migration()
    ops = _CapturedOps()
    # Stub referenced identity tables so SQLAlchemy can bind FK constraints in-memory.
    sa.Table("organizations", ops.metadata, sa.Column("id", postgresql.UUID(as_uuid=True)))
    sa.Table("users", ops.metadata, sa.Column("id", postgresql.UUID(as_uuid=True)))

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


def test_migration_0004_revision_metadata() -> None:
    mig = _load_migration()
    assert mig.revision == "0004_catalog_agreements_audit"
    assert mig.down_revision == "0003_rls_and_dispatch_functions"


def test_migration_0004_creates_exact_six_tables_and_matches_orm_metadata(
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

        # Named constraints match ORM metadata.
        mig_cons = set(_constraints_by_name(mig_table).keys())
        orm_cons = set(_constraints_by_name(orm_table).keys())
        assert mig_cons == orm_cons, f"{table_name} constraint names differ"

        # Index names match ORM metadata.
        mig_idxs = {
            idx_name for idx_name, (tbl, _cols) in ops.indexes_created.items() if tbl == table_name
        }
        orm_idxs = {str(idx.name) for idx in orm_table.indexes if idx.name is not None}
        assert mig_idxs == orm_idxs, f"{table_name} index names differ"

        # Common tenant baseline columns.
        assert isinstance(mig_table.columns["id"].type, postgresql.UUID)
        assert isinstance(mig_table.columns["org_id"].type, postgresql.UUID)
        assert isinstance(mig_table.columns["created_at"].type, sa.DateTime)
        assert mig_table.columns["created_at"].type.timezone is True
        assert isinstance(mig_table.columns["created_by"].type, postgresql.UUID)
        assert mig_table.columns["created_by"].nullable is True

    assert isinstance(ops.tables_created["brands"].columns["contact"].type, postgresql.JSONB)
    creators_cols = ops.tables_created["creators"].columns
    assert isinstance(creators_cols["handles"].type, postgresql.JSONB)
    assert isinstance(creators_cols["contact"].type, postgresql.JSONB)
    campaigns_cols = ops.tables_created["campaigns"].columns
    assert isinstance(campaigns_cols["start_date"].type, sa.Date)
    assert isinstance(campaigns_cols["end_date"].type, sa.Date)
    agreements_cols = ops.tables_created["agreements"].columns
    assert agreements_cols["campaign_id"].nullable is True
    assert isinstance(agreements_cols["signed_on"].type, sa.Date)
    assert isinstance(agreements_cols["timezone"].type, sa.Text)
    assert isinstance(agreements_cols["status"].type, sa.Text)
    audit_cols = ops.tables_created["audit_events"].columns
    assert isinstance(audit_cols["before"].type, postgresql.JSONB)
    assert isinstance(audit_cols["after"].type, postgresql.JSONB)
    assert audit_cols["actor_id"].nullable is True
    assert audit_cols["request_id"].nullable is True


def test_migration_0004_constraints_composite_fks_and_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)

    for table_name in _EXPECTED_TABLES:
        mig_table = ops.tables_created[table_name]
        constraints = _constraints_by_name(mig_table)
        uq_name = f"uq_{table_name}_org_id"
        assert uq_name in constraints
        uq = constraints[uq_name]
        assert isinstance(uq, sa.UniqueConstraint)
        assert [c.name for c in uq.columns] == ["org_id", "id"]

        org_fks = [
            fk
            for fk in mig_table.columns["org_id"].foreign_keys
            if fk.target_fullname == "organizations.id"
        ]
        assert len(org_fks) == 1
        assert org_fks[0].ondelete == "CASCADE"

        cb_fks = list(mig_table.columns["created_by"].foreign_keys)
        assert len(cb_fks) == 1
        assert cb_fks[0].target_fullname == "users.id"
        assert cb_fks[0].ondelete == "SET NULL"

    expected_composite_fks: dict[str, dict[str, tuple[list[str], list[str], str]]] = {
        "campaigns": {
            "fk_campaigns_org_brand": (
                ["org_id", "brand_id"],
                ["brands.org_id", "brands.id"],
                "RESTRICT",
            ),
        },
        "campaign_creators": {
            "fk_campaign_creators_org_campaign": (
                ["org_id", "campaign_id"],
                ["campaigns.org_id", "campaigns.id"],
                "CASCADE",
            ),
            "fk_campaign_creators_org_creator": (
                ["org_id", "creator_id"],
                ["creators.org_id", "creators.id"],
                "RESTRICT",
            ),
        },
        "agreements": {
            "fk_agreements_org_brand": (
                ["org_id", "brand_id"],
                ["brands.org_id", "brands.id"],
                "RESTRICT",
            ),
            "fk_agreements_org_creator": (
                ["org_id", "creator_id"],
                ["creators.org_id", "creators.id"],
                "RESTRICT",
            ),
            "fk_agreements_org_campaign": (
                ["org_id", "campaign_id"],
                ["campaigns.org_id", "campaigns.id"],
                "RESTRICT",
            ),
        },
    }
    for table_name, fk_map in expected_composite_fks.items():
        constraints = _constraints_by_name(ops.tables_created[table_name])
        for fk_name, (local_cols, ref_cols, ondelete) in fk_map.items():
            assert fk_name in constraints
            fk = constraints[fk_name]
            assert isinstance(fk, sa.ForeignKeyConstraint)
            assert [el.parent.name for el in fk.elements] == local_cols
            assert [el.target_fullname for el in fk.elements] == ref_cols
            assert fk.ondelete == ondelete

    cc_constraints = _constraints_by_name(ops.tables_created["campaign_creators"])
    cc_uq = cc_constraints["uq_campaign_creators_org_campaign_creator"]
    assert isinstance(cc_uq, sa.UniqueConstraint)
    assert [c.name for c in cc_uq.columns] == ["org_id", "campaign_id", "creator_id"]

    assert (
        _check_sql(
            _constraints_by_name(ops.tables_created["brands"]), "ck_brands_contact_is_object"
        )
        == "jsonb_typeof(contact) = 'object'"
    )
    creators_cons = _constraints_by_name(ops.tables_created["creators"])
    assert _check_sql(creators_cons, "ck_creators_handles_is_array") == (
        "jsonb_typeof(handles) = 'array'"
    )
    assert _check_sql(creators_cons, "ck_creators_contact_is_object") == (
        "jsonb_typeof(contact) = 'object'"
    )
    assert (
        _check_sql(_constraints_by_name(ops.tables_created["campaigns"]), "ck_campaigns_date_range")
        == "start_date IS NULL OR end_date IS NULL OR end_date >= start_date"
    )
    assert (
        _check_sql(_constraints_by_name(ops.tables_created["agreements"]), "ck_agreements_status")
        == "status IN ('draft', 'active', 'amended', 'terminated', 'expired')"
    )
    audit_cons = _constraints_by_name(ops.tables_created["audit_events"])
    assert _check_sql(audit_cons, "ck_audit_events_action_nonblank") == (
        "length(btrim(action)) > 0"
    )
    assert _check_sql(audit_cons, "ck_audit_events_entity_type_nonblank") == (
        "length(btrim(entity_type)) > 0"
    )

    actor_fks = list(ops.tables_created["audit_events"].columns["actor_id"].foreign_keys)
    assert len(actor_fks) == 1
    assert actor_fks[0].target_fullname == "users.id"
    assert actor_fks[0].ondelete == "SET NULL"


def test_migration_0004_enforces_rls_revokes_and_least_privilege_grants(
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

        idx_grant = sql.index(grant_stmt)
        assert sql.index(revoke_pub) < idx_grant
        assert sql.index(revoke_app) < idx_grant

    grant_stmts = [s for s in sql if s.startswith("GRANT ")]
    assert len(grant_stmts) == 6
    audit_grants = [s for s in grant_stmts if "audit_events" in s]
    assert audit_grants == ["GRANT SELECT, INSERT ON TABLE public.audit_events TO licentra_app"]
    for forbidden in ("UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
        assert forbidden not in audit_grants[0]


def test_migration_0004_downgrade_revokes_drops_policies_and_tables_without_disabling_rls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_downgrade(monkeypatch)
    sql = ops.sql

    assert ops.tables_dropped == list(reversed(_EXPECTED_TABLES))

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
