"""Create global identity tables (users, sessions) and rate_limits.

Revision ID: 0001_identity_and_rate_limits
Revises:
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001_identity_and_rate_limits"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _require_citext_extension() -> None:
    bind = op.get_bind()
    exists = bind.execute(
        sa.text("SELECT 1 FROM pg_extension WHERE extname = 'citext'")
    ).scalar_one_or_none()
    if exists is None:
        raise RuntimeError(
            "PostgreSQL extension 'citext' is required before running revision "
            "0001_identity_and_rate_limits. Install it once as the database administrator: "
            "CREATE EXTENSION IF NOT EXISTS citext WITH SCHEMA public;"
        )


def upgrade() -> None:
    _require_citext_extension()

    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("email", postgresql.CITEXT(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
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
        sa.UniqueConstraint("email", name="uq_users_email"),
    )

    op.create_table(
        "sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_sessions_user_id_users", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("active_org_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
    )
    op.create_index("ix_sessions_user_id", "sessions", ["user_id"])
    op.create_index("ix_sessions_expires_at", "sessions", ["expires_at"])

    op.create_table(
        "rate_limits",
        sa.Column("key_hash", sa.Text(), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.CheckConstraint("count >= 0", name="ck_rate_limits_count_non_negative"),
        sa.PrimaryKeyConstraint("key_hash", "window_start", name="pk_rate_limits"),
    )

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE users TO licentra_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE sessions TO licentra_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE rate_limits TO licentra_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON TABLE rate_limits FROM licentra_app")
    op.execute("REVOKE ALL ON TABLE sessions FROM licentra_app")
    op.execute("REVOKE ALL ON TABLE users FROM licentra_app")

    op.drop_table("rate_limits")
    op.drop_index("ix_sessions_expires_at", table_name="sessions")
    op.drop_index("ix_sessions_user_id", table_name="sessions")
    op.drop_table("sessions")
    op.drop_table("users")
