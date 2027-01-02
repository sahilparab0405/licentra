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
from app.modules.rights import models as rights_models  # noqa: F401

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0011_published_rights_versions.py"
)
_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"
_CATEGORIES_SQL = (
    "('usage', 'editing', 'approval', 'exclusivity', "
    "'ownership', 'extension_option', 'termination')"
)
_ALL_TABLES = ("rights_versions", "terms", "term_relations", "term_evidence")


@dataclass
class _CapturedOps:
    metadata: sa.MetaData = field(default_factory=sa.MetaData)
    tables_created: dict[str, sa.Table] = field(default_factory=dict)
    indexes_created: dict[str, tuple[str, list[str]]] = field(default_factory=dict)
    indexes_dropped: list[tuple[str, str]] = field(default_factory=list)
    tables_dropped: list[str] = field(default_factory=list)
    sql: list[str] = field(default_factory=list)


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0011", _MIGRATION_PATH)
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
    sa.Table(
        "documents",
        ops.metadata,
        sa.Column("org_id", postgresql.UUID(as_uuid=True)),
        sa.Column("id", postgresql.UUID(as_uuid=True)),
    )

    def _create_table(name: str, *elements: Any) -> None:
        ops.tables_created[name] = sa.Table(name, ops.metadata, *elements)

    def _create_index(index_name: str, table_name: str, columns: list[str]) -> None:
        ops.indexes_created[index_name] = (table_name, list(columns))

    monkeypatch.setattr(mig.op, "create_table", _create_table)
    monkeypatch.setattr(mig.op, "create_index", _create_index)
    monkeypatch.setattr(mig.op, "execute", ops.sql.append)
    mig.upgrade()
    return mig, ops


def _capture_downgrade(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, _CapturedOps]:
    mig = _load_migration()
    ops = _CapturedOps()

    def _drop_index(index_name: str, table_name: str) -> None:
        ops.indexes_dropped.append((index_name, table_name))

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


def _assert_table_matches_orm(
    ops: _CapturedOps,
    table_name: str,
    expected_cols: set[str],
) -> tuple[sa.Table, dict[str, sa.Constraint]]:
    assert table_name in Base.metadata.tables
    mig_table = ops.tables_created[table_name]
    orm_table = Base.metadata.tables[table_name]
    assert set(mig_table.columns.keys()) == expected_cols
    assert set(orm_table.columns.keys()) == expected_cols
    for col_name in expected_cols:
        assert type(mig_table.columns[col_name].type) is type(orm_table.columns[col_name].type)
        assert mig_table.columns[col_name].nullable == orm_table.columns[col_name].nullable

    mig_cons = _constraints_by_name(mig_table)
    orm_cons = _constraints_by_name(orm_table)
    assert set(mig_cons.keys()) == set(orm_cons.keys())

    for con_name, mig_con in mig_cons.items():
        orm_con = orm_cons[con_name]
        assert type(mig_con) is type(orm_con)
        if isinstance(mig_con, sa.CheckConstraint):
            assert isinstance(orm_con, sa.CheckConstraint)
            assert str(mig_con.sqltext) == str(orm_con.sqltext)
        elif isinstance(mig_con, sa.UniqueConstraint):
            assert isinstance(orm_con, sa.UniqueConstraint)
            assert [c.name for c in mig_con.columns] == [c.name for c in orm_con.columns]
        elif isinstance(mig_con, sa.ForeignKeyConstraint):
            assert isinstance(orm_con, sa.ForeignKeyConstraint)
            assert mig_con.column_keys == orm_con.column_keys
            assert [e.target_fullname for e in mig_con.elements] == [
                e.target_fullname for e in orm_con.elements
            ]
            assert mig_con.ondelete == orm_con.ondelete

    orm_indexes = {
        str(idx.name): (table_name, [c.name for c in idx.columns]) for idx in orm_table.indexes
    }
    mig_indexes_for_table = {
        name: meta for name, meta in ops.indexes_created.items() if meta[0] == table_name
    }
    assert mig_indexes_for_table == orm_indexes
    return mig_table, mig_cons


def test_t17_migration_revision_chain_and_upgrade_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mig, ops = _capture_upgrade(monkeypatch)
    assert mig.revision == "0011_published_rights_versions"
    assert mig.down_revision == "0010_draft_rights_and_checklists"
    assert list(ops.tables_created.keys()) == list(_ALL_TABLES)
    assert ops.indexes_created == {
        "ix_rights_versions_org_agreement_version": (
            "rights_versions",
            ["org_id", "agreement_id", "version_no"],
        ),
        "ix_terms_org_version": ("terms", ["org_id", "rights_version_id"]),
        "ix_terms_org_category": ("terms", ["org_id", "category"]),
        "ix_term_relations_org_version": ("term_relations", ["org_id", "rights_version_id"]),
        "ix_term_evidence_org_term": ("term_evidence", ["org_id", "term_id"]),
    }


def test_t17_rights_versions_and_terms_parity_and_constraints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)

    rv_table, rv_cons = _assert_table_matches_orm(
        ops,
        "rights_versions",
        {
            "id",
            "org_id",
            "agreement_id",
            "version_no",
            "category_states",
            "reviewed_document_ids",
            "terminated_effective_on",
            "published_by",
            "published_at",
            "created_at",
            "created_by",
        },
    )
    assert rv_table.columns["terminated_effective_on"].nullable is True
    assert rv_table.columns["category_states"].nullable is False
    assert rv_table.columns["reviewed_document_ids"].nullable is False
    assert _check_sql(rv_cons, "ck_rights_versions_version_no_positive") == "version_no >= 1"
    assert (
        _check_sql(rv_cons, "ck_rights_versions_category_states_object")
        == "jsonb_typeof(category_states) = 'object'"
    )
    assert (
        _check_sql(rv_cons, "ck_rights_versions_reviewed_document_ids_array")
        == "jsonb_typeof(reviewed_document_ids) = 'array'"
    )
    rv_agr_fk = rv_cons["fk_rights_versions_org_agreement"]
    assert isinstance(rv_agr_fk, sa.ForeignKeyConstraint)
    assert rv_agr_fk.column_keys == ["org_id", "agreement_id"]
    assert rv_agr_fk.ondelete == "RESTRICT"

    terms_table, terms_cons = _assert_table_matches_orm(
        ops,
        "terms",
        {
            "id",
            "org_id",
            "rights_version_id",
            "term_key",
            "category",
            "payload",
            "payload_hash",
            "schema_version",
            "source_document_id",
            "created_at",
            "created_by",
        },
    )
    assert terms_table.columns["payload"].nullable is False
    assert terms_table.columns["payload_hash"].nullable is False
    assert _check_sql(terms_cons, "ck_terms_term_key_non_blank") == "btrim(term_key) <> ''"
    assert _check_sql(terms_cons, "ck_terms_category") == f"category IN {_CATEGORIES_SQL}"
    assert _check_sql(terms_cons, "ck_terms_payload_object") == "jsonb_typeof(payload) = 'object'"
    assert _check_sql(terms_cons, "ck_terms_payload_hash_hex") == "payload_hash ~ '^[0-9a-f]{64}$'"
    assert (
        _check_sql(terms_cons, "ck_terms_schema_version_non_blank") == "btrim(schema_version) <> ''"
    )
    terms_ver_uq = terms_cons["uq_terms_org_version_id"]
    assert isinstance(terms_ver_uq, sa.UniqueConstraint)
    assert [c.name for c in terms_ver_uq.columns] == ["org_id", "rights_version_id", "id"]
    assert isinstance(terms_cons["fk_terms_org_rights_version"], sa.ForeignKeyConstraint)
    assert terms_cons["fk_terms_org_rights_version"].ondelete == "RESTRICT"
    assert isinstance(terms_cons["fk_terms_org_source_document"], sa.ForeignKeyConstraint)
    assert terms_cons["fk_terms_org_source_document"].ondelete == "RESTRICT"


def test_t17_term_relations_and_evidence_parity_and_same_version_fks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)

    _rel_table, rel_cons = _assert_table_matches_orm(
        ops,
        "term_relations",
        {
            "id",
            "org_id",
            "rights_version_id",
            "from_term_id",
            "to_term_id",
            "relation",
            "effective_from",
            "created_at",
            "created_by",
        },
    )
    for fk_name, col in (
        ("fk_term_relations_org_version_from_term", "from_term_id"),
        ("fk_term_relations_org_version_to_term", "to_term_id"),
    ):
        fk = rel_cons[fk_name]
        assert isinstance(fk, sa.ForeignKeyConstraint)
        assert fk.column_keys == ["org_id", "rights_version_id", col]
        assert [e.target_fullname for e in fk.elements] == [
            "terms.org_id",
            "terms.rights_version_id",
            "terms.id",
        ]
        assert fk.ondelete == "RESTRICT"
    assert _check_sql(rel_cons, "ck_term_relations_no_self_loop") == "from_term_id <> to_term_id"
    assert (
        _check_sql(rel_cons, "ck_term_relations_relation")
        == "relation IN ('replaces', 'exception_to', 'contradicts')"
    )
    assert (
        _check_sql(rel_cons, "ck_term_relations_effective_from_replaces_only")
        == "effective_from IS NULL OR relation = 'replaces'"
    )

    ev_table, ev_cons = _assert_table_matches_orm(
        ops,
        "term_evidence",
        {
            "id",
            "org_id",
            "term_id",
            "document_id",
            "page_no",
            "block_ids",
            "quote",
            "quote_verified",
            "regions",
            "location_quality",
            "geometry_version",
            "created_at",
            "created_by",
        },
    )
    assert ev_table.columns["block_ids"].nullable is False
    assert ev_table.columns["regions"].nullable is False
    assert ev_table.columns["geometry_version"].nullable is True
    assert _check_sql(ev_cons, "ck_term_evidence_page_no_positive") == "page_no >= 1"
    assert (
        _check_sql(ev_cons, "ck_term_evidence_block_ids_array")
        == "jsonb_typeof(block_ids) = 'array'"
    )
    assert _check_sql(ev_cons, "ck_term_evidence_quote_non_blank") == "btrim(quote) <> ''"
    assert _check_sql(ev_cons, "ck_term_evidence_quote_length") == "char_length(quote) <= 600"
    assert (
        _check_sql(ev_cons, "ck_term_evidence_regions_array") == "jsonb_typeof(regions) = 'array'"
    )
    assert (
        _check_sql(ev_cons, "ck_term_evidence_location_quality")
        == "location_quality IN ('exact', 'page_only')"
    )
    assert (
        _check_sql(ev_cons, "ck_term_evidence_geometry_version_non_blank")
        == "geometry_version IS NULL OR btrim(geometry_version) <> ''"
    )
    assert _check_sql(ev_cons, "ck_term_evidence_exact_location_invariants") == (
        "location_quality = 'page_only' OR "
        "(quote_verified = true AND jsonb_array_length(regions) > 0 "
        "AND geometry_version IS NOT NULL)"
    )
    for fk_name in ("fk_term_evidence_org_term", "fk_term_evidence_org_document"):
        fk = ev_cons[fk_name]
        assert isinstance(fk, sa.ForeignKeyConstraint)
        assert fk.ondelete == "RESTRICT"


def test_t17_forced_rls_and_strict_select_insert_only_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    joined_sql = "\n".join(ops.sql)

    for table in _ALL_TABLES:
        assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY" in ops.sql
        assert f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY" in ops.sql
        assert (
            f"CREATE POLICY tenant ON public.{table} FOR ALL "
            f"USING (org_id = {_APP_ORG_EXPR}) WITH CHECK (org_id = {_APP_ORG_EXPR})"
        ) in ops.sql
        assert f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC" in ops.sql
        assert f"REVOKE ALL ON TABLE public.{table} FROM licentra_app" in ops.sql
        assert f"GRANT SELECT, INSERT ON TABLE public.{table} TO licentra_app" in ops.sql

    assert "UPDATE" not in joined_sql
    assert "DELETE" not in joined_sql
    assert "licentra_dispatch" not in joined_sql
    assert "licentra_purge" not in joined_sql


def test_t17_downgrade_reverses_rls_grants_indexes_and_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_downgrade(monkeypatch)
    assert ops.tables_dropped == [
        "term_evidence",
        "term_relations",
        "terms",
        "rights_versions",
    ]
    assert ops.indexes_dropped == [
        ("ix_term_evidence_org_term", "term_evidence"),
        ("ix_term_relations_org_version", "term_relations"),
        ("ix_terms_org_category", "terms"),
        ("ix_terms_org_version", "terms"),
        ("ix_rights_versions_org_agreement_version", "rights_versions"),
    ]
    for table in _ALL_TABLES:
        assert f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC" in ops.sql
        assert f"REVOKE ALL ON TABLE public.{table} FROM licentra_app" in ops.sql
        assert f"DROP POLICY IF EXISTS tenant ON public.{table}" in ops.sql
        assert f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY" in ops.sql
        assert f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY" in ops.sql
