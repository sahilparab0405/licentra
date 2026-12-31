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
    / "0009_document_pages_and_blocks.py"
)
_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"


@dataclass
class _CapturedOps:
    metadata: sa.MetaData = field(default_factory=sa.MetaData)
    tables_created: dict[str, sa.Table] = field(default_factory=dict)
    tables_dropped: list[str] = field(default_factory=list)
    sql: list[str] = field(default_factory=list)


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0009", _MIGRATION_PATH)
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
        "documents",
        ops.metadata,
        sa.Column("org_id", postgresql.UUID(as_uuid=True)),
        sa.Column("id", postgresql.UUID(as_uuid=True)),
    )

    def _create_table(name: str, *elements: Any) -> None:
        ops.tables_created[name] = sa.Table(name, ops.metadata, *elements)

    monkeypatch.setattr(mig.op, "create_table", _create_table)
    monkeypatch.setattr(mig.op, "execute", ops.sql.append)
    mig.upgrade()
    return mig, ops


def _capture_downgrade(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, _CapturedOps]:
    mig = _load_migration()
    ops = _CapturedOps()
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


def test_migration_0009_revision_metadata() -> None:
    mig = _load_migration()
    assert mig.revision == "0009_document_pages_and_blocks"
    assert mig.down_revision == "0008_claim_next_job"


def test_migration_0009_document_pages_matches_orm(monkeypatch: pytest.MonkeyPatch) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    assert tuple(ops.tables_created.keys()) == ("document_pages", "text_blocks")
    assert "document_pages" in Base.metadata.tables

    mig_table = ops.tables_created["document_pages"]
    orm_table = Base.metadata.tables["document_pages"]
    expected_cols = {
        "id",
        "org_id",
        "document_id",
        "page_no",
        "width_pt",
        "height_pt",
        "rotation",
        "crop_box",
        "text_source",
        "geometry_version",
        "created_at",
        "created_by",
    }
    assert set(mig_table.columns.keys()) == expected_cols
    assert set(orm_table.columns.keys()) == expected_cols
    for col_name in expected_cols:
        assert type(mig_table.columns[col_name].type) is type(orm_table.columns[col_name].type)
        assert mig_table.columns[col_name].nullable == orm_table.columns[col_name].nullable

    geom_default = mig_table.columns["geometry_version"].server_default
    assert isinstance(geom_default, sa.DefaultClause)
    assert str(geom_default.arg) == "'1.0'"

    mig_cons = _constraints_by_name(mig_table)
    orm_cons = _constraints_by_name(orm_table)
    assert set(mig_cons.keys()) == set(orm_cons.keys())

    for uq_name in ("uq_document_pages_org_id", "uq_document_pages_org_document_page"):
        assert isinstance(mig_cons[uq_name], sa.UniqueConstraint)

    fk = mig_cons["fk_document_pages_org_document"]
    assert isinstance(fk, sa.ForeignKeyConstraint)
    assert [col.name for col in fk.columns] == ["org_id", "document_id"]
    assert [el.target_fullname for el in fk.elements] == ["documents.org_id", "documents.id"]
    assert fk.ondelete == "CASCADE"

    assert _check_sql(mig_cons, "ck_document_pages_page_no_positive") == "page_no >= 1"
    assert _check_sql(mig_cons, "ck_document_pages_width_pt_positive") == "width_pt > 0"
    assert _check_sql(mig_cons, "ck_document_pages_height_pt_positive") == "height_pt > 0"
    assert _check_sql(mig_cons, "ck_document_pages_rotation") == "rotation IN (0, 90, 180, 270)"
    assert (
        _check_sql(mig_cons, "ck_document_pages_crop_box_object")
        == "jsonb_typeof(crop_box) = 'object'"
    )
    assert (
        _check_sql(mig_cons, "ck_document_pages_text_source")
        == "text_source IN ('pdf_text', 'needs_manual')"
    )
    assert (
        _check_sql(mig_cons, "ck_document_pages_geometry_version_non_blank")
        == "btrim(geometry_version) <> ''"
    )


def test_migration_0009_text_blocks_matches_orm_without_tsv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mig, ops = _capture_upgrade(monkeypatch)
    assert "text_blocks" in Base.metadata.tables

    mig_table = ops.tables_created["text_blocks"]
    orm_table = Base.metadata.tables["text_blocks"]
    expected_cols = {
        "id",
        "org_id",
        "document_id",
        "page_no",
        "ordinal",
        "block_key",
        "section_label",
        "text",
        "words",
        "bbox",
        "created_at",
        "created_by",
    }
    assert "tsv" not in mig_table.columns
    assert "tsv" not in orm_table.columns
    assert set(mig_table.columns.keys()) == expected_cols
    assert set(orm_table.columns.keys()) == expected_cols
    for col_name in expected_cols:
        assert type(mig_table.columns[col_name].type) is type(orm_table.columns[col_name].type)
        assert mig_table.columns[col_name].nullable == orm_table.columns[col_name].nullable

    assert mig_table.columns["section_label"].nullable is True
    assert mig_table.columns["bbox"].nullable is True
    assert mig_table.columns["block_key"].nullable is False

    orm_bbox_type = orm_table.columns["bbox"].type
    assert isinstance(orm_bbox_type, postgresql.JSONB)
    assert orm_bbox_type.none_as_null is True
    psycopg_dialect = postgresql.psycopg.dialect()  # type: ignore[no-untyped-call]
    pg_bind = orm_bbox_type.dialect_impl(psycopg_dialect).bind_processor(psycopg_dialect)
    assert pg_bind is not None
    assert pg_bind(None) is None
    sample_bbox = {"x0": 0.1, "y0": 0.2, "x1": 0.3, "y1": 0.4}
    bound_obj = pg_bind(sample_bbox)
    assert bound_obj.obj == sample_bbox

    mig_cons = _constraints_by_name(mig_table)
    orm_cons = _constraints_by_name(orm_table)
    assert set(mig_cons.keys()) == set(orm_cons.keys())

    for uq_name in (
        "uq_text_blocks_org_id",
        "uq_text_blocks_org_document_block_key",
        "uq_text_blocks_org_document_page_ordinal",
    ):
        assert isinstance(mig_cons[uq_name], sa.UniqueConstraint)

    fk_doc = mig_cons["fk_text_blocks_org_document"]
    assert isinstance(fk_doc, sa.ForeignKeyConstraint)
    assert [col.name for col in fk_doc.columns] == ["org_id", "document_id"]
    assert [el.target_fullname for el in fk_doc.elements] == ["documents.org_id", "documents.id"]
    assert fk_doc.ondelete == "CASCADE"

    fk_page = mig_cons["fk_text_blocks_org_document_page"]
    assert isinstance(fk_page, sa.ForeignKeyConstraint)
    assert [col.name for col in fk_page.columns] == ["org_id", "document_id", "page_no"]
    assert [el.target_fullname for el in fk_page.elements] == [
        "document_pages.org_id",
        "document_pages.document_id",
        "document_pages.page_no",
    ]
    assert fk_page.ondelete == "CASCADE"

    assert _check_sql(mig_cons, "ck_text_blocks_page_no_positive") == "page_no >= 1"
    assert _check_sql(mig_cons, "ck_text_blocks_ordinal_positive") == "ordinal >= 1"
    block_key_sql = _check_sql(mig_cons, "ck_text_blocks_block_key_format")
    assert block_key_sql == (
        "block_key = ('p' || page_no::text || '-b' || "
        "CASE WHEN ordinal < 10 THEN '0' || ordinal::text ELSE ordinal::text END)"
    )
    assert "lpad" not in block_key_sql.lower()
    assert _check_sql(mig_cons, "ck_text_blocks_words_array") == "jsonb_typeof(words) = 'array'"
    assert (
        _check_sql(mig_cons, "ck_text_blocks_bbox_object")
        == "bbox IS NULL OR jsonb_typeof(bbox) = 'object'"
    )


def test_migration_0009_rls_grants_and_downgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    _mig, up = _capture_upgrade(monkeypatch)
    assert up.sql == [
        "ALTER TABLE public.document_pages ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE public.document_pages FORCE ROW LEVEL SECURITY",
        (
            "CREATE POLICY tenant ON public.document_pages FOR ALL "
            f"USING (org_id = {_APP_ORG_EXPR}) WITH CHECK (org_id = {_APP_ORG_EXPR})"
        ),
        "REVOKE ALL ON TABLE public.document_pages FROM PUBLIC",
        "REVOKE ALL ON TABLE public.document_pages FROM licentra_app",
        "GRANT SELECT, INSERT, UPDATE ON TABLE public.document_pages TO licentra_app",
        "ALTER TABLE public.text_blocks ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE public.text_blocks FORCE ROW LEVEL SECURITY",
        (
            "CREATE POLICY tenant ON public.text_blocks FOR ALL "
            f"USING (org_id = {_APP_ORG_EXPR}) WITH CHECK (org_id = {_APP_ORG_EXPR})"
        ),
        "REVOKE ALL ON TABLE public.text_blocks FROM PUBLIC",
        "REVOKE ALL ON TABLE public.text_blocks FROM licentra_app",
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.text_blocks TO licentra_app",
    ]
    assert not any("document_pages" in stmt and "DELETE" in stmt for stmt in up.sql)
    assert not any("GRANT" in stmt and "PUBLIC" in stmt for stmt in up.sql)
    assert not any("licentra_dispatch" in stmt for stmt in up.sql)
    assert not any("licentra_purge" in stmt for stmt in up.sql)

    _mig_d, down = _capture_downgrade(monkeypatch)
    assert down.sql == [
        "REVOKE ALL ON TABLE public.text_blocks FROM PUBLIC",
        "REVOKE ALL ON TABLE public.text_blocks FROM licentra_app",
        "DROP POLICY IF EXISTS tenant ON public.text_blocks",
        "ALTER TABLE public.text_blocks NO FORCE ROW LEVEL SECURITY",
        "ALTER TABLE public.text_blocks DISABLE ROW LEVEL SECURITY",
        "REVOKE ALL ON TABLE public.document_pages FROM PUBLIC",
        "REVOKE ALL ON TABLE public.document_pages FROM licentra_app",
        "DROP POLICY IF EXISTS tenant ON public.document_pages",
        "ALTER TABLE public.document_pages NO FORCE ROW LEVEL SECURITY",
        "ALTER TABLE public.document_pages DISABLE ROW LEVEL SECURITY",
    ]
    assert down.tables_dropped == ["text_blocks", "document_pages"]
