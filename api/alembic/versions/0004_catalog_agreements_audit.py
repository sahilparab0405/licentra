"""Create catalog, agreements, and audit_events tenant tables with forced RLS.

Revision ID: 0004_catalog_agreements_audit
Revises: 0003_rls_and_dispatch_functions
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004_catalog_agreements_audit"
down_revision: str | Sequence[str] | None = "0003_rls_and_dispatch_functions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"
_AGREEMENT_STATUS_CHECK_SQL = "status IN ('draft', 'active', 'amended', 'terminated', 'expired')"
_CAMPAIGN_DATE_RANGE_CHECK_SQL = "start_date IS NULL OR end_date IS NULL OR end_date >= start_date"

_TABLE_GRANTS: tuple[tuple[str, str], ...] = (
    ("brands", "SELECT, INSERT, UPDATE"),
    ("creators", "SELECT, INSERT, UPDATE"),
    ("campaigns", "SELECT, INSERT, UPDATE"),
    ("campaign_creators", "SELECT, INSERT, DELETE"),
    ("agreements", "SELECT, INSERT, UPDATE"),
    ("audit_events", "SELECT, INSERT"),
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
    # 1. brands
    op.create_table(
        "brands",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_brands_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column(
            "contact",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("notes", sa.Text(), nullable=True),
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
                name="fk_brands_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_brands_org_id"),
        sa.CheckConstraint(
            "jsonb_typeof(contact) = 'object'",
            name="ck_brands_contact_is_object",
        ),
    )
    op.create_index(
        "ix_brands_org_created_id",
        "brands",
        ["org_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )

    # 2. creators
    op.create_table(
        "creators",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_creators_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column(
            "handles",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "contact",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("notes", sa.Text(), nullable=True),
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
                name="fk_creators_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_creators_org_id"),
        sa.CheckConstraint(
            "jsonb_typeof(handles) = 'array'",
            name="ck_creators_handles_is_array",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(contact) = 'object'",
            name="ck_creators_contact_is_object",
        ),
    )
    op.create_index(
        "ix_creators_org_created_id",
        "creators",
        ["org_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )

    # 3. campaigns
    op.create_table(
        "campaigns",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_campaigns_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("brand_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=True),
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
                name="fk_campaigns_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_campaigns_org_id"),
        sa.ForeignKeyConstraint(
            ["org_id", "brand_id"],
            ["brands.org_id", "brands.id"],
            name="fk_campaigns_org_brand",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_CAMPAIGN_DATE_RANGE_CHECK_SQL, name="ck_campaigns_date_range"),
    )
    op.create_index(
        "ix_campaigns_org_created_id",
        "campaigns",
        ["org_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index("ix_campaigns_org_brand", "campaigns", ["org_id", "brand_id"])

    # 4. campaign_creators
    op.create_table(
        "campaign_creators",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_campaign_creators_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("campaign_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("creator_id", postgresql.UUID(as_uuid=True), nullable=False),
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
                name="fk_campaign_creators_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_campaign_creators_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "campaign_id",
            "creator_id",
            name="uq_campaign_creators_org_campaign_creator",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "campaign_id"],
            ["campaigns.org_id", "campaigns.id"],
            name="fk_campaign_creators_org_campaign",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "creator_id"],
            ["creators.org_id", "creators.id"],
            name="fk_campaign_creators_org_creator",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_campaign_creators_org_creator",
        "campaign_creators",
        ["org_id", "creator_id"],
    )

    # 5. agreements (metadata records only)
    op.create_table(
        "agreements",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_agreements_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("brand_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("creator_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("campaign_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("signed_on", sa.Date(), nullable=True),
        sa.Column("timezone", sa.Text(), nullable=False, server_default=sa.text("'UTC'")),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'draft'")),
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
                name="fk_agreements_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_agreements_org_id"),
        sa.ForeignKeyConstraint(
            ["org_id", "brand_id"],
            ["brands.org_id", "brands.id"],
            name="fk_agreements_org_brand",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "creator_id"],
            ["creators.org_id", "creators.id"],
            name="fk_agreements_org_creator",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "campaign_id"],
            ["campaigns.org_id", "campaigns.id"],
            name="fk_agreements_org_campaign",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_AGREEMENT_STATUS_CHECK_SQL, name="ck_agreements_status"),
    )
    op.create_index(
        "ix_agreements_org_created_id",
        "agreements",
        ["org_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index("ix_agreements_org_brand", "agreements", ["org_id", "brand_id"])
    op.create_index("ix_agreements_org_creator", "agreements", ["org_id", "creator_id"])
    op.create_index("ix_agreements_org_campaign", "agreements", ["org_id", "campaign_id"])

    # 6. audit_events (append-only; SELECT and INSERT only for licentra_app)
    op.create_table(
        "audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_audit_events_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "actor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_audit_events_actor_id_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("before", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("after", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("request_id", sa.Text(), nullable=True),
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
                name="fk_audit_events_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_audit_events_org_id"),
        sa.CheckConstraint(
            "length(btrim(action)) > 0",
            name="ck_audit_events_action_nonblank",
        ),
        sa.CheckConstraint(
            "length(btrim(entity_type)) > 0",
            name="ck_audit_events_entity_type_nonblank",
        ),
    )
    op.create_index(
        "ix_audit_events_org_created_id",
        "audit_events",
        ["org_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "ix_audit_events_org_entity",
        "audit_events",
        ["org_id", "entity_type", "entity_id", sa.text("created_at DESC")],
    )

    for table, privileges in _TABLE_GRANTS:
        _enable_rls_and_grant(table, privileges)


def downgrade() -> None:
    for table, _privileges in reversed(_TABLE_GRANTS):
        _revoke_and_drop_policy(table)

    # Drop tables and indexes in reverse FK-dependency order.
    # Dropping each table removes its RLS metadata without disabling RLS beforehand.
    op.drop_index("ix_audit_events_org_entity", table_name="audit_events")
    op.drop_index("ix_audit_events_org_created_id", table_name="audit_events")
    op.drop_table("audit_events")

    op.drop_index("ix_agreements_org_campaign", table_name="agreements")
    op.drop_index("ix_agreements_org_creator", table_name="agreements")
    op.drop_index("ix_agreements_org_brand", table_name="agreements")
    op.drop_index("ix_agreements_org_created_id", table_name="agreements")
    op.drop_table("agreements")

    op.drop_index("ix_campaign_creators_org_creator", table_name="campaign_creators")
    op.drop_table("campaign_creators")

    op.drop_index("ix_campaigns_org_brand", table_name="campaigns")
    op.drop_index("ix_campaigns_org_created_id", table_name="campaigns")
    op.drop_table("campaigns")

    op.drop_index("ix_creators_org_created_id", table_name="creators")
    op.drop_table("creators")

    op.drop_index("ix_brands_org_created_id", table_name="brands")
    op.drop_table("brands")
