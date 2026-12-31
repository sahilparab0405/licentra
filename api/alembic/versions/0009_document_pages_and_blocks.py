"""Create document_pages and text_blocks tenant tables with forced RLS.

Revision ID: 0009_document_pages_and_blocks
Revises: 0008_claim_next_job
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009_document_pages_and_blocks"
down_revision: str | Sequence[str] | None = "0008_claim_next_job"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"

_PAGES_TABLE = "document_pages"
_PAGES_PRIVILEGES = "SELECT, INSERT, UPDATE"
_PAGE_NO_CHECK_SQL = "page_no >= 1"
_PAGE_WIDTH_PT_CHECK_SQL = "width_pt > 0"
_PAGE_HEIGHT_PT_CHECK_SQL = "height_pt > 0"
_PAGE_ROTATION_CHECK_SQL = "rotation IN (0, 90, 180, 270)"
_PAGE_CROP_BOX_CHECK_SQL = "jsonb_typeof(crop_box) = 'object'"
_PAGE_TEXT_SOURCE_CHECK_SQL = "text_source IN ('pdf_text', 'needs_manual')"
_PAGE_GEOMETRY_VERSION_CHECK_SQL = "btrim(geometry_version) <> ''"

_BLOCKS_TABLE = "text_blocks"
_BLOCKS_PRIVILEGES = "SELECT, INSERT, UPDATE, DELETE"
_BLOCK_PAGE_NO_CHECK_SQL = "page_no >= 1"
_BLOCK_ORDINAL_CHECK_SQL = "ordinal >= 1"
_BLOCK_KEY_FORMAT_CHECK_SQL = (
    "block_key = ('p' || page_no::text || '-b' || "
    "CASE WHEN ordinal < 10 THEN '0' || ordinal::text ELSE ordinal::text END)"
)
_BLOCK_WORDS_CHECK_SQL = "jsonb_typeof(words) = 'array'"
_BLOCK_BBOX_CHECK_SQL = "bbox IS NULL OR jsonb_typeof(bbox) = 'object'"


def _enable_rls_and_grant(table: str, privileges: str) -> None:
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant ON public.{table} "
        "FOR ALL "
        f"USING (org_id = {_APP_ORG_EXPR}) "
        f"WITH CHECK (org_id = {_APP_ORG_EXPR})"
    )
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM licentra_app")
    op.execute(f"GRANT {privileges} ON TABLE public.{table} TO licentra_app")


def _revoke_and_drop_rls(table: str) -> None:
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM licentra_app")
    op.execute(f"DROP POLICY IF EXISTS tenant ON public.{table}")
    op.execute(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    op.create_table(
        _PAGES_TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_document_pages_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("page_no", sa.Integer(), nullable=False),
        sa.Column("width_pt", sa.Double(), nullable=False),
        sa.Column("height_pt", sa.Double(), nullable=False),
        sa.Column("rotation", sa.Integer(), nullable=False),
        sa.Column("crop_box", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("text_source", sa.Text(), nullable=False),
        sa.Column(
            "geometry_version",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'1.0'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_document_pages_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_document_pages_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "document_id",
            "page_no",
            name="uq_document_pages_org_document_page",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_document_pages_org_document",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(_PAGE_NO_CHECK_SQL, name="ck_document_pages_page_no_positive"),
        sa.CheckConstraint(_PAGE_WIDTH_PT_CHECK_SQL, name="ck_document_pages_width_pt_positive"),
        sa.CheckConstraint(_PAGE_HEIGHT_PT_CHECK_SQL, name="ck_document_pages_height_pt_positive"),
        sa.CheckConstraint(_PAGE_ROTATION_CHECK_SQL, name="ck_document_pages_rotation"),
        sa.CheckConstraint(_PAGE_CROP_BOX_CHECK_SQL, name="ck_document_pages_crop_box_object"),
        sa.CheckConstraint(_PAGE_TEXT_SOURCE_CHECK_SQL, name="ck_document_pages_text_source"),
        sa.CheckConstraint(
            _PAGE_GEOMETRY_VERSION_CHECK_SQL,
            name="ck_document_pages_geometry_version_non_blank",
        ),
    )
    _enable_rls_and_grant(_PAGES_TABLE, _PAGES_PRIVILEGES)

    op.create_table(
        _BLOCKS_TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_text_blocks_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("page_no", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("block_key", sa.Text(), nullable=False),
        sa.Column("section_label", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "words",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("bbox", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_text_blocks_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_text_blocks_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "document_id",
            "block_key",
            name="uq_text_blocks_org_document_block_key",
        ),
        sa.UniqueConstraint(
            "org_id",
            "document_id",
            "page_no",
            "ordinal",
            name="uq_text_blocks_org_document_page_ordinal",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_text_blocks_org_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "document_id", "page_no"],
            [
                "document_pages.org_id",
                "document_pages.document_id",
                "document_pages.page_no",
            ],
            name="fk_text_blocks_org_document_page",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(_BLOCK_PAGE_NO_CHECK_SQL, name="ck_text_blocks_page_no_positive"),
        sa.CheckConstraint(_BLOCK_ORDINAL_CHECK_SQL, name="ck_text_blocks_ordinal_positive"),
        sa.CheckConstraint(_BLOCK_KEY_FORMAT_CHECK_SQL, name="ck_text_blocks_block_key_format"),
        sa.CheckConstraint(_BLOCK_WORDS_CHECK_SQL, name="ck_text_blocks_words_array"),
        sa.CheckConstraint(_BLOCK_BBOX_CHECK_SQL, name="ck_text_blocks_bbox_object"),
    )
    _enable_rls_and_grant(_BLOCKS_TABLE, _BLOCKS_PRIVILEGES)


def downgrade() -> None:
    _revoke_and_drop_rls(_BLOCKS_TABLE)
    op.drop_table(_BLOCKS_TABLE)
    _revoke_and_drop_rls(_PAGES_TABLE)
    op.drop_table(_PAGES_TABLE)
