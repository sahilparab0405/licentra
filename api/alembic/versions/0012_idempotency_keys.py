"""Create tenant-scoped append-only idempotency_keys table with forced RLS.

Revision ID: 0012_idempotency_keys
Revises: 0011_published_rights_versions
Create Date: 2027-01-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0012_idempotency_keys"
down_revision: str | Sequence[str] | None = "0011_published_rights_versions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"
_TABLE_NAME = "idempotency_keys"
_TABLE_PRIVILEGES = "SELECT, INSERT"
_INDEX_NAME = "ix_idempotency_keys_org_expires_at"

_KEY_FORMAT_CHECK_SQL = "btrim(key) <> '' AND char_length(key) <= 128"
_ROUTE_NON_BLANK_CHECK_SQL = "btrim(route) <> ''"
_BODY_HASH_HEX_CHECK_SQL = "body_hash ~ '^[0-9a-f]{64}$'"
_RESPONSE_STATUS_RANGE_CHECK_SQL = "response_status >= 200 AND response_status < 300"
_RESPONSE_BODY_OBJECT_CHECK_SQL = "jsonb_typeof(response_body) = 'object'"
_EXPIRES_AFTER_CREATED_CHECK_SQL = "expires_at > created_at"


def upgrade() -> None:
    op.create_table(
        _TABLE_NAME,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_idempotency_keys_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("route", sa.Text(), nullable=False),
        sa.Column("body_hash", sa.Text(), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=False),
        sa.Column("response_body", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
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
                name="fk_idempotency_keys_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_idempotency_keys_org_id"),
        sa.UniqueConstraint("org_id", "key", "route", name="uq_idempotency_keys_org_key_route"),
        sa.CheckConstraint(_KEY_FORMAT_CHECK_SQL, name="ck_idempotency_keys_key_format"),
        sa.CheckConstraint(_ROUTE_NON_BLANK_CHECK_SQL, name="ck_idempotency_keys_route_non_blank"),
        sa.CheckConstraint(_BODY_HASH_HEX_CHECK_SQL, name="ck_idempotency_keys_body_hash_hex"),
        sa.CheckConstraint(
            _RESPONSE_STATUS_RANGE_CHECK_SQL,
            name="ck_idempotency_keys_response_status_range",
        ),
        sa.CheckConstraint(
            _RESPONSE_BODY_OBJECT_CHECK_SQL,
            name="ck_idempotency_keys_response_body_object",
        ),
        sa.CheckConstraint(
            _EXPIRES_AFTER_CREATED_CHECK_SQL,
            name="ck_idempotency_keys_expires_after_created",
        ),
    )
    op.create_index(_INDEX_NAME, _TABLE_NAME, ["org_id", "expires_at"])

    op.execute(f"ALTER TABLE public.{_TABLE_NAME} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{_TABLE_NAME} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant ON public.{_TABLE_NAME} "
        "FOR ALL "
        f"USING (org_id = {_APP_ORG_EXPR}) "
        f"WITH CHECK (org_id = {_APP_ORG_EXPR})"
    )
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE_NAME} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE_NAME} FROM licentra_app")
    op.execute(f"GRANT {_TABLE_PRIVILEGES} ON TABLE public.{_TABLE_NAME} TO licentra_app")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE_NAME} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE_NAME} FROM licentra_app")
    op.execute(f"DROP POLICY IF EXISTS tenant ON public.{_TABLE_NAME}")
    op.execute(f"ALTER TABLE public.{_TABLE_NAME} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{_TABLE_NAME} DISABLE ROW LEVEL SECURITY")
    op.drop_index(_INDEX_NAME, table_name=_TABLE_NAME)
    op.drop_table(_TABLE_NAME)
