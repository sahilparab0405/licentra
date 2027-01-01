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
    / "0010_draft_rights_and_checklists.py"
)
_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"
_CATEGORIES_SQL = (
    "('usage', 'editing', 'approval', 'exclusivity', "
    "'ownership', 'extension_option', 'termination')"
)
_ALL_TABLES = ("draft_terms", "draft_relations", "draft_evidence", "category_reviews")


@dataclass
class _CapturedOps:
    metadata: sa.MetaData = field(default_factory=sa.MetaData)
    tables_created: dict[str, sa.Table] = field(default_factory=dict)
    indexes_created: dict[str, tuple[str, list[str]]] = field(default_factory=dict)
    indexes_dropped: list[tuple[str, str]] = field(default_factory=list)
    tables_dropped: list[str] = field(default_factory=list)
    sql: list[str] = field(default_factory=list)


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0010", _MIGRATION_PATH)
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
    return mig_table, mig_cons


def test_migration_0010_revision_metadata() -> None:
    mig = _load_migration()
    assert mig.revision == "0010_draft_rights_and_checklists"
    assert mig.down_revision == "0009_document_pages_and_blocks"


def test_migration_0010_draft_terms_matches_orm(monkeypatch: pytest.MonkeyPatch) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    assert tuple(ops.tables_created.keys()) == _ALL_TABLES

    mig_table, cons = _assert_table_matches_orm(
        ops,
        "draft_terms",
        {
            "id",
            "org_id",
            "agreement_id",
            "document_id",
            "run_id",
            "term_key",
            "category",
            "schema_version",
            "payload",
            "review_status",
            "flags",
            "reviewed_by",
            "row_version",
            "created_at",
            "updated_at",
            "created_by",
        },
    )

    # Decision 1: run_id is nullable UUID with NO FK until T21 adds extraction_runs.
    assert mig_table.columns["run_id"].nullable is True
    assert list(mig_table.columns["run_id"].foreign_keys) == []
    assert list(Base.metadata.tables["draft_terms"].columns["run_id"].foreign_keys) == []

    # Server defaults verified.
    schema_default = mig_table.columns["schema_version"].server_default
    assert isinstance(schema_default, sa.DefaultClause) and str(schema_default.arg) == "'1.0'"
    status_default = mig_table.columns["review_status"].server_default
    assert isinstance(status_default, sa.DefaultClause) and str(status_default.arg) == "'proposed'"
    flags_default = mig_table.columns["flags"].server_default
    assert isinstance(flags_default, sa.DefaultClause) and str(flags_default.arg) == "'[]'::jsonb"
    rv_default = mig_table.columns["row_version"].server_default
    assert isinstance(rv_default, sa.DefaultClause) and str(rv_default.arg) == "1"

    assert isinstance(cons["uq_draft_terms_org_id"], sa.UniqueConstraint)
    assert isinstance(cons["uq_draft_terms_org_agreement_term_key"], sa.UniqueConstraint)

    fk_ag = cons["fk_draft_terms_org_agreement"]
    assert isinstance(fk_ag, sa.ForeignKeyConstraint)
    assert [el.target_fullname for el in fk_ag.elements] == ["agreements.org_id", "agreements.id"]
    assert fk_ag.ondelete == "CASCADE"

    fk_doc = cons["fk_draft_terms_org_document"]
    assert isinstance(fk_doc, sa.ForeignKeyConstraint)
    assert [el.target_fullname for el in fk_doc.elements] == ["documents.org_id", "documents.id"]
    assert fk_doc.ondelete == "RESTRICT"

    assert _check_sql(cons, "ck_draft_terms_term_key_non_blank") == "btrim(term_key) <> ''"
    assert _check_sql(cons, "ck_draft_terms_category") == f"category IN {_CATEGORIES_SQL}"
    assert (
        _check_sql(cons, "ck_draft_terms_schema_version_non_blank") == "btrim(schema_version) <> ''"
    )
    assert _check_sql(cons, "ck_draft_terms_payload_object") == "jsonb_typeof(payload) = 'object'"
    assert (
        _check_sql(cons, "ck_draft_terms_review_status")
        == "review_status IN ('proposed', 'confirmed', 'edited', 'rejected')"
    )
    assert _check_sql(cons, "ck_draft_terms_flags_array") == "jsonb_typeof(flags) = 'array'"
    assert _check_sql(cons, "ck_draft_terms_row_version_positive") == "row_version >= 1"

    assert ops.indexes_created["ix_draft_terms_org_agreement_category"] == (
        "draft_terms",
        ["org_id", "agreement_id", "category"],
    )
    orm_idx_names = {idx.name for idx in Base.metadata.tables["draft_terms"].indexes}
    assert "ix_draft_terms_org_agreement_category" in orm_idx_names


def test_migration_0010_draft_relations_matches_orm(monkeypatch: pytest.MonkeyPatch) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    _mig_table, cons = _assert_table_matches_orm(
        ops,
        "draft_relations",
        {
            "id",
            "org_id",
            "agreement_id",
            "from_term_key",
            "to_term_key",
            "relation",
            "effective_from",
            "created_at",
            "created_by",
        },
    )

    assert isinstance(cons["uq_draft_relations_org_id"], sa.UniqueConstraint)
    assert isinstance(
        cons["uq_draft_relations_org_agreement_endpoints_kind"],
        sa.UniqueConstraint,
    )

    fk_from = cons["fk_draft_relations_org_agreement_from_term"]
    assert isinstance(fk_from, sa.ForeignKeyConstraint)
    assert [el.target_fullname for el in fk_from.elements] == [
        "draft_terms.org_id",
        "draft_terms.agreement_id",
        "draft_terms.term_key",
    ]
    assert fk_from.ondelete == "CASCADE"

    fk_to = cons["fk_draft_relations_org_agreement_to_term"]
    assert isinstance(fk_to, sa.ForeignKeyConstraint)
    assert [el.target_fullname for el in fk_to.elements] == [
        "draft_terms.org_id",
        "draft_terms.agreement_id",
        "draft_terms.term_key",
    ]
    assert fk_to.ondelete == "CASCADE"

    assert _check_sql(cons, "ck_draft_relations_no_self_loop") == "from_term_key <> to_term_key"
    assert (
        _check_sql(cons, "ck_draft_relations_relation")
        == "relation IN ('replaces', 'exception_to', 'contradicts')"
    )
    assert (
        _check_sql(cons, "ck_draft_relations_effective_from_replaces_only")
        == "effective_from IS NULL OR relation = 'replaces'"
    )
    assert ops.indexes_created["ix_draft_relations_org_agreement"] == (
        "draft_relations",
        ["org_id", "agreement_id"],
    )


def test_migration_0010_draft_evidence_and_category_reviews_match_orm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)

    ev_table, ev_cons = _assert_table_matches_orm(
        ops,
        "draft_evidence",
        {
            "id",
            "org_id",
            "draft_term_id",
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
    assert ev_table.columns["geometry_version"].nullable is True
    qv_default = ev_table.columns["quote_verified"].server_default
    assert isinstance(qv_default, sa.DefaultClause) and str(qv_default.arg) == "false"
    lq_default = ev_table.columns["location_quality"].server_default
    assert isinstance(lq_default, sa.DefaultClause) and str(lq_default.arg) == "'page_only'"

    fk_ev_term = ev_cons["fk_draft_evidence_org_draft_term"]
    assert isinstance(fk_ev_term, sa.ForeignKeyConstraint)
    assert [el.target_fullname for el in fk_ev_term.elements] == [
        "draft_terms.org_id",
        "draft_terms.id",
    ]
    assert fk_ev_term.ondelete == "CASCADE"

    fk_ev_doc = ev_cons["fk_draft_evidence_org_document"]
    assert isinstance(fk_ev_doc, sa.ForeignKeyConstraint)
    assert [el.target_fullname for el in fk_ev_doc.elements] == ["documents.org_id", "documents.id"]
    assert fk_ev_doc.ondelete == "RESTRICT"

    assert _check_sql(ev_cons, "ck_draft_evidence_page_no_positive") == "page_no >= 1"
    assert _check_sql(ev_cons, "ck_draft_evidence_block_ids_array") == (
        "jsonb_typeof(block_ids) = 'array'"
    )
    assert _check_sql(ev_cons, "ck_draft_evidence_quote_non_blank") == "btrim(quote) <> ''"
    assert _check_sql(ev_cons, "ck_draft_evidence_quote_length") == "char_length(quote) <= 600"
    assert _check_sql(ev_cons, "ck_draft_evidence_regions_array") == (
        "jsonb_typeof(regions) = 'array'"
    )
    assert _check_sql(ev_cons, "ck_draft_evidence_location_quality") == (
        "location_quality IN ('exact', 'page_only')"
    )
    assert _check_sql(ev_cons, "ck_draft_evidence_geometry_version_non_blank") == (
        "geometry_version IS NULL OR btrim(geometry_version) <> ''"
    )
    assert ops.indexes_created["ix_draft_evidence_org_draft_term"] == (
        "draft_evidence",
        ["org_id", "draft_term_id"],
    )

    _cat_table, cat_cons = _assert_table_matches_orm(
        ops,
        "category_reviews",
        {
            "id",
            "org_id",
            "agreement_id",
            "category",
            "state",
            "note",
            "reviewed_by",
            "created_at",
            "updated_at",
            "created_by",
        },
    )
    assert isinstance(cat_cons["uq_category_reviews_org_id"], sa.UniqueConstraint)
    assert isinstance(
        cat_cons["uq_category_reviews_org_agreement_category"],
        sa.UniqueConstraint,
    )
    assert _check_sql(cat_cons, "ck_category_reviews_category") == f"category IN {_CATEGORIES_SQL}"
    assert _check_sql(cat_cons, "ck_category_reviews_state") == (
        "state IN ('present', 'confirmed_absent', 'unclear')"
    )
    assert ops.indexes_created["ix_category_reviews_org_agreement"] == (
        "category_reviews",
        ["org_id", "agreement_id"],
    )


def test_migration_0010_rls_grants_and_downgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    _mig, up = _capture_upgrade(monkeypatch)
    expected_grants = [
        ("draft_terms", "SELECT, INSERT, UPDATE"),
        ("draft_relations", "SELECT, INSERT, DELETE"),
        ("draft_evidence", "SELECT, INSERT, UPDATE, DELETE"),
        ("category_reviews", "SELECT, INSERT, UPDATE"),
    ]
    expected_sql: list[str] = []
    for table, privs in expected_grants:
        expected_sql.extend(
            [
                f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY",
                f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY",
                (
                    f"CREATE POLICY tenant ON public.{table} FOR ALL "
                    f"USING (org_id = {_APP_ORG_EXPR}) WITH CHECK (org_id = {_APP_ORG_EXPR})"
                ),
                f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC",
                f"REVOKE ALL ON TABLE public.{table} FROM licentra_app",
                f"GRANT {privs} ON TABLE public.{table} TO licentra_app",
            ]
        )
    assert up.sql == expected_sql

    # Decision 4: no DELETE grant on draft_terms or category_reviews.
    assert not any("draft_terms" in stmt and "DELETE" in stmt for stmt in up.sql)
    assert not any("category_reviews" in stmt and "DELETE" in stmt for stmt in up.sql)
    assert not any("GRANT" in stmt and "PUBLIC" in stmt for stmt in up.sql)
    assert not any("licentra_dispatch" in stmt for stmt in up.sql)
    assert not any("licentra_purge" in stmt for stmt in up.sql)

    _mig_d, down = _capture_downgrade(monkeypatch)
    assert down.tables_dropped == [
        "category_reviews",
        "draft_evidence",
        "draft_relations",
        "draft_terms",
    ]
    assert down.indexes_dropped == [
        ("ix_category_reviews_org_agreement", "category_reviews"),
        ("ix_draft_evidence_org_draft_term", "draft_evidence"),
        ("ix_draft_relations_org_agreement", "draft_relations"),
        ("ix_draft_terms_org_agreement_category", "draft_terms"),
    ]
    expected_down_sql: list[str] = []
    for table in down.tables_dropped:
        expected_down_sql.extend(
            [
                f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC",
                f"REVOKE ALL ON TABLE public.{table} FROM licentra_app",
                f"DROP POLICY IF EXISTS tenant ON public.{table}",
                f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY",
                f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY",
            ]
        )
    assert down.sql == expected_down_sql
