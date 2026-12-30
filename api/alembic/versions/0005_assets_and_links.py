"""Create assets and asset_agreements tenant tables with forced RLS.

Revision ID: 0005_assets_and_links
Revises: 0004_catalog_agreements_audit
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005_assets_and_links"
down_revision: str | Sequence[str] | None = "0004_catalog_agreements_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"
_ASSET_TYPE_CHECK_SQL = "type IN ('video', 'image', 'audio', 'story', 'carousel', 'other')"
_ASSET_LOCATION_CHECK_SQL = "num_nonnulls(external_url, storage_key) <= 1"
_ASSET_SHA256_CHECK_SQL = "sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'"

_TABLE_GRANTS: tuple[tuple[str, str], ...] = (
    ("assets", "SELECT, INSERT, UPDATE"),
    ("asset_agreements", "SELECT, INSERT, DELETE"),
)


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
    # 1. assets (no hard delete for licentra_app)
    op.create_table(
        "assets",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_assets_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("campaign_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("creator_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("external_url", sa.Text(), nullable=True),
        sa.Column("storage_key", sa.Text(), nullable=True),
        sa.Column("sha256", sa.Text(), nullable=True),
        sa.Column("delivered_on", sa.Date(), nullable=True),
        sa.Column("first_published_on", sa.Date(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_assets_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_assets_org_id"),
        sa.ForeignKeyConstraint(
            ["org_id", "campaign_id"],
            ["campaigns.org_id", "campaigns.id"],
            name="fk_assets_org_campaign",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "creator_id"],
            ["creators.org_id", "creators.id"],
            name="fk_assets_org_creator",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_ASSET_TYPE_CHECK_SQL, name="ck_assets_type"),
        sa.CheckConstraint(_ASSET_LOCATION_CHECK_SQL, name="ck_assets_location_exclusive"),
        sa.CheckConstraint(_ASSET_SHA256_CHECK_SQL, name="ck_assets_sha256_hex"),
    )
    op.create_index(
        "ix_assets_org_created_id",
        "assets",
        ["org_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index("ix_assets_org_campaign", "assets", ["org_id", "campaign_id"])
    op.create_index("ix_assets_org_creator", "assets", ["org_id", "creator_id"])

    # 2. asset_agreements (audited link/unlink)
    op.create_table(
        "asset_agreements",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_asset_agreements_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agreement_id", postgresql.UUID(as_uuid=True), nullable=False),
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
                name="fk_asset_agreements_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_asset_agreements_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "asset_id",
            "agreement_id",
            name="uq_asset_agreements_org_asset_agreement",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "asset_id"],
            ["assets.org_id", "assets.id"],
            name="fk_asset_agreements_org_asset",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_asset_agreements_org_agreement",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_asset_agreements_org_agreement",
        "asset_agreements",
        ["org_id", "agreement_id"],
    )

    for table, privileges in _TABLE_GRANTS:
        _enable_rls_and_grant(table, privileges)


def downgrade() -> None:
    for table, _privileges in reversed(_TABLE_GRANTS):
        _revoke_and_drop_policy(table)

    # Drop tables and indexes in reverse FK-dependency order.
    # Dropping each table removes its RLS metadata without disabling RLS beforehand.
    op.drop_index("ix_asset_agreements_org_agreement", table_name="asset_agreements")
    op.drop_table("asset_agreements")

    op.drop_index("ix_assets_org_creator", table_name="assets")
    op.drop_index("ix_assets_org_campaign", table_name="assets")
    op.drop_index("ix_assets_org_created_id", table_name="assets")
    op.drop_table("assets")
