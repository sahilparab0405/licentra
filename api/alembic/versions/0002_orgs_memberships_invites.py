"""Create organizations, memberships, invites, and sessions.active_org_id FK.

Revision ID: 0002_orgs_memberships_invites
Revises: 0001_identity_and_rate_limits
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0002_orgs_memberships_invites"
down_revision: str | Sequence[str] | None = "0001_identity_and_rate_limits"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLE_CHECK_SQL = "role IN ('owner', 'admin', 'rights_reviewer', 'manager', 'viewer')"
_DEMO_EXPIRES_CHECK_SQL = "NOT is_demo OR expires_at IS NOT NULL"


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("timezone", sa.Text(), nullable=False, server_default=sa.text("'UTC'")),
        sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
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
                name="fk_organizations_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.CheckConstraint(_DEMO_EXPIRES_CHECK_SQL, name="ck_organizations_demo_expires_at"),
    )
    op.create_index("ix_organizations_expires_at", "organizations", ["expires_at"])

    op.create_table(
        "memberships",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_memberships_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_memberships_user_id_users",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("role", sa.Text(), nullable=False),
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
                name="fk_memberships_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.CheckConstraint(_ROLE_CHECK_SQL, name="ck_memberships_role"),
        sa.UniqueConstraint("org_id", "user_id", name="uq_memberships_org_user"),
        sa.UniqueConstraint("org_id", "id", name="uq_memberships_org_id"),
    )
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"])

    op.create_table(
        "invites",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_invites_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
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
                name="fk_invites_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.CheckConstraint(_ROLE_CHECK_SQL, name="ck_invites_role"),
        sa.UniqueConstraint("token_hash", name="uq_invites_token_hash"),
        sa.UniqueConstraint("org_id", "id", name="uq_invites_org_id"),
    )
    op.create_index("ix_invites_org_id", "invites", ["org_id"])

    op.create_foreign_key(
        "fk_sessions_active_org_id_organizations",
        "sessions",
        "organizations",
        ["active_org_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE organizations TO licentra_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE memberships TO licentra_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE invites TO licentra_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON TABLE invites FROM licentra_app")
    op.execute("REVOKE ALL ON TABLE memberships FROM licentra_app")
    op.execute("REVOKE ALL ON TABLE organizations FROM licentra_app")

    op.drop_constraint(
        "fk_sessions_active_org_id_organizations",
        "sessions",
        type_="foreignkey",
    )

    op.drop_index("ix_invites_org_id", table_name="invites")
    op.drop_table("invites")
    op.drop_index("ix_memberships_user_id", table_name="memberships")
    op.drop_table("memberships")
    op.drop_index("ix_organizations_expires_at", table_name="organizations")
    op.drop_table("organizations")
