"""Create documents tenant table with composite FK, checks, and forced RLS.

Revision ID: 0006_documents
Revises: 0005_assets_and_links
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006_documents"
down_revision: str | Sequence[str] | None = "0005_assets_and_links"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"
_DOC_KIND_CHECK_SQL = "kind IN ('base', 'amendment', 'extension')"
_DOC_VERSION_CHECK_SQL = "version_no >= 1"
_DOC_SHA256_CHECK_SQL = "sha256 ~ '^[0-9a-f]{64}$'"
_DOC_PAGE_COUNT_CHECK_SQL = "page_count >= 1"
_DOC_STATUS_CHECK_SQL = (
    "processing_status IN ('uploaded', 'processing', 'ready_for_review', 'failed')"
)
_DOC_STORAGE_KEY_CHECK_SQL = "btrim(storage_key) <> ''"

_TABLE_NAME = "documents"
_TABLE_PRIVILEGES = "SELECT, INSERT, UPDATE"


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


def _revoke_and_drop_policy(table: str) -> None:
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM licentra_app")
    op.execute(f"DROP POLICY IF EXISTS tenant ON public.{table}")


def upgrade() -> None:
    op.create_table(
        _TABLE_NAME,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_documents_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("agreement_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column(
            "processing_status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'uploaded'"),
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
                name="fk_documents_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_documents_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "agreement_id",
            "version_no",
            name="uq_documents_org_agreement_version",
        ),
        sa.UniqueConstraint(
            "org_id",
            "agreement_id",
            "sha256",
            name="uq_documents_org_agreement_sha256",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_documents_org_agreement",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_DOC_KIND_CHECK_SQL, name="ck_documents_kind"),
        sa.CheckConstraint(_DOC_VERSION_CHECK_SQL, name="ck_documents_version_no_positive"),
        sa.CheckConstraint(_DOC_SHA256_CHECK_SQL, name="ck_documents_sha256_hex"),
        sa.CheckConstraint(_DOC_PAGE_COUNT_CHECK_SQL, name="ck_documents_page_count_positive"),
        sa.CheckConstraint(_DOC_STATUS_CHECK_SQL, name="ck_documents_processing_status"),
        sa.CheckConstraint(_DOC_STORAGE_KEY_CHECK_SQL, name="ck_documents_storage_key_non_blank"),
    )
    op.create_index(
        "ix_documents_org_agreement_version",
        _TABLE_NAME,
        ["org_id", "agreement_id", sa.text("version_no DESC")],
    )
    _enable_rls_and_grant(_TABLE_NAME, _TABLE_PRIVILEGES)


def downgrade() -> None:
    _revoke_and_drop_policy(_TABLE_NAME)
    op.drop_index("ix_documents_org_agreement_version", table_name=_TABLE_NAME)
    op.drop_table(_TABLE_NAME)
