"""Create draft_terms, draft_relations, draft_evidence, and category_reviews with forced RLS.

Revision ID: 0010_draft_rights_and_checklists
Revises: 0009_document_pages_and_blocks
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0010_draft_rights_and_checklists"
down_revision: str | Sequence[str] | None = "0009_document_pages_and_blocks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"

_CATEGORIES_SQL = (
    "('usage', 'editing', 'approval', 'exclusivity', "
    "'ownership', 'extension_option', 'termination')"
)
_DRAFT_REVIEW_STATUSES_SQL = "('proposed', 'confirmed', 'edited', 'rejected')"
_RELATION_KINDS_SQL = "('replaces', 'exception_to', 'contradicts')"
_LOCATION_QUALITIES_SQL = "('exact', 'page_only')"
_CATEGORY_STATES_SQL = "('present', 'confirmed_absent', 'unclear')"

_DRAFT_TERMS_TABLE = "draft_terms"
_DRAFT_TERMS_PRIVILEGES = "SELECT, INSERT, UPDATE"
_DRAFT_TERM_KEY_CHECK_SQL = "btrim(term_key) <> ''"
_DRAFT_TERM_CATEGORY_CHECK_SQL = f"category IN {_CATEGORIES_SQL}"
_DRAFT_TERM_SCHEMA_VERSION_CHECK_SQL = "btrim(schema_version) <> ''"
_DRAFT_TERM_PAYLOAD_CHECK_SQL = "jsonb_typeof(payload) = 'object'"
_DRAFT_TERM_REVIEW_STATUS_CHECK_SQL = f"review_status IN {_DRAFT_REVIEW_STATUSES_SQL}"
_DRAFT_TERM_FLAGS_CHECK_SQL = "jsonb_typeof(flags) = 'array'"
_DRAFT_TERM_ROW_VERSION_CHECK_SQL = "row_version >= 1"

_DRAFT_RELATIONS_TABLE = "draft_relations"
_DRAFT_RELATIONS_PRIVILEGES = "SELECT, INSERT, DELETE"
_DRAFT_REL_FROM_KEY_CHECK_SQL = "btrim(from_term_key) <> ''"
_DRAFT_REL_TO_KEY_CHECK_SQL = "btrim(to_term_key) <> ''"
_DRAFT_REL_NO_SELF_LOOP_CHECK_SQL = "from_term_key <> to_term_key"
_DRAFT_REL_KIND_CHECK_SQL = f"relation IN {_RELATION_KINDS_SQL}"
_DRAFT_REL_EFFECTIVE_FROM_CHECK_SQL = "effective_from IS NULL OR relation = 'replaces'"

_DRAFT_EVIDENCE_TABLE = "draft_evidence"
_DRAFT_EVIDENCE_PRIVILEGES = "SELECT, INSERT, UPDATE, DELETE"
_DRAFT_EV_PAGE_NO_CHECK_SQL = "page_no >= 1"
_DRAFT_EV_BLOCK_IDS_CHECK_SQL = "jsonb_typeof(block_ids) = 'array'"
_DRAFT_EV_QUOTE_NON_BLANK_CHECK_SQL = "btrim(quote) <> ''"
_DRAFT_EV_QUOTE_LENGTH_CHECK_SQL = "char_length(quote) <= 600"
_DRAFT_EV_REGIONS_CHECK_SQL = "jsonb_typeof(regions) = 'array'"
_DRAFT_EV_LOCATION_QUALITY_CHECK_SQL = f"location_quality IN {_LOCATION_QUALITIES_SQL}"
_DRAFT_EV_GEOMETRY_VERSION_CHECK_SQL = "geometry_version IS NULL OR btrim(geometry_version) <> ''"

_CATEGORY_REVIEWS_TABLE = "category_reviews"
_CATEGORY_REVIEWS_PRIVILEGES = "SELECT, INSERT, UPDATE"
_CAT_REV_CATEGORY_CHECK_SQL = f"category IN {_CATEGORIES_SQL}"
_CAT_REV_STATE_CHECK_SQL = f"state IN {_CATEGORY_STATES_SQL}"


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
    # 1. draft_terms (run_id nullable UUID without FK until T21 adds extraction_runs).
    op.create_table(
        _DRAFT_TERMS_TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_draft_terms_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("agreement_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("term_key", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column(
            "schema_version",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'1.0'"),
        ),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "review_status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'proposed'"),
        ),
        sa.Column(
            "flags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "reviewed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_draft_terms_reviewed_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column(
            "row_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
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
                name="fk_draft_terms_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_draft_terms_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "agreement_id",
            "term_key",
            name="uq_draft_terms_org_agreement_term_key",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_draft_terms_org_agreement",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_draft_terms_org_document",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_DRAFT_TERM_KEY_CHECK_SQL, name="ck_draft_terms_term_key_non_blank"),
        sa.CheckConstraint(_DRAFT_TERM_CATEGORY_CHECK_SQL, name="ck_draft_terms_category"),
        sa.CheckConstraint(
            _DRAFT_TERM_SCHEMA_VERSION_CHECK_SQL,
            name="ck_draft_terms_schema_version_non_blank",
        ),
        sa.CheckConstraint(_DRAFT_TERM_PAYLOAD_CHECK_SQL, name="ck_draft_terms_payload_object"),
        sa.CheckConstraint(
            _DRAFT_TERM_REVIEW_STATUS_CHECK_SQL,
            name="ck_draft_terms_review_status",
        ),
        sa.CheckConstraint(_DRAFT_TERM_FLAGS_CHECK_SQL, name="ck_draft_terms_flags_array"),
        sa.CheckConstraint(
            _DRAFT_TERM_ROW_VERSION_CHECK_SQL,
            name="ck_draft_terms_row_version_positive",
        ),
    )
    op.create_index(
        "ix_draft_terms_org_agreement_category",
        _DRAFT_TERMS_TABLE,
        ["org_id", "agreement_id", "category"],
    )
    _enable_rls_and_grant(_DRAFT_TERMS_TABLE, _DRAFT_TERMS_PRIVILEGES)

    # 2. draft_relations (composite FKs ensure both endpoints exist in the same agreement).
    op.create_table(
        _DRAFT_RELATIONS_TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_draft_relations_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("agreement_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("from_term_key", sa.Text(), nullable=False),
        sa.Column("to_term_key", sa.Text(), nullable=False),
        sa.Column("relation", sa.Text(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=True),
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
                name="fk_draft_relations_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_draft_relations_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "agreement_id",
            "from_term_key",
            "to_term_key",
            "relation",
            name="uq_draft_relations_org_agreement_endpoints_kind",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_draft_relations_org_agreement",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "agreement_id", "from_term_key"],
            ["draft_terms.org_id", "draft_terms.agreement_id", "draft_terms.term_key"],
            name="fk_draft_relations_org_agreement_from_term",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "agreement_id", "to_term_key"],
            ["draft_terms.org_id", "draft_terms.agreement_id", "draft_terms.term_key"],
            name="fk_draft_relations_org_agreement_to_term",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            _DRAFT_REL_FROM_KEY_CHECK_SQL,
            name="ck_draft_relations_from_term_key_non_blank",
        ),
        sa.CheckConstraint(
            _DRAFT_REL_TO_KEY_CHECK_SQL,
            name="ck_draft_relations_to_term_key_non_blank",
        ),
        sa.CheckConstraint(
            _DRAFT_REL_NO_SELF_LOOP_CHECK_SQL,
            name="ck_draft_relations_no_self_loop",
        ),
        sa.CheckConstraint(_DRAFT_REL_KIND_CHECK_SQL, name="ck_draft_relations_relation"),
        sa.CheckConstraint(
            _DRAFT_REL_EFFECTIVE_FROM_CHECK_SQL,
            name="ck_draft_relations_effective_from_replaces_only",
        ),
    )
    op.create_index(
        "ix_draft_relations_org_agreement",
        _DRAFT_RELATIONS_TABLE,
        ["org_id", "agreement_id"],
    )
    _enable_rls_and_grant(_DRAFT_RELATIONS_TABLE, _DRAFT_RELATIONS_PRIVILEGES)

    # 3. draft_evidence.
    op.create_table(
        _DRAFT_EVIDENCE_TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_draft_evidence_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("draft_term_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("page_no", sa.Integer(), nullable=False),
        sa.Column(
            "block_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column(
            "quote_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "regions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "location_quality",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'page_only'"),
        ),
        sa.Column("geometry_version", sa.Text(), nullable=True),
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
                name="fk_draft_evidence_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_draft_evidence_org_id"),
        sa.ForeignKeyConstraint(
            ["org_id", "draft_term_id"],
            ["draft_terms.org_id", "draft_terms.id"],
            name="fk_draft_evidence_org_draft_term",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_draft_evidence_org_document",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_DRAFT_EV_PAGE_NO_CHECK_SQL, name="ck_draft_evidence_page_no_positive"),
        sa.CheckConstraint(_DRAFT_EV_BLOCK_IDS_CHECK_SQL, name="ck_draft_evidence_block_ids_array"),
        sa.CheckConstraint(
            _DRAFT_EV_QUOTE_NON_BLANK_CHECK_SQL,
            name="ck_draft_evidence_quote_non_blank",
        ),
        sa.CheckConstraint(_DRAFT_EV_QUOTE_LENGTH_CHECK_SQL, name="ck_draft_evidence_quote_length"),
        sa.CheckConstraint(_DRAFT_EV_REGIONS_CHECK_SQL, name="ck_draft_evidence_regions_array"),
        sa.CheckConstraint(
            _DRAFT_EV_LOCATION_QUALITY_CHECK_SQL,
            name="ck_draft_evidence_location_quality",
        ),
        sa.CheckConstraint(
            _DRAFT_EV_GEOMETRY_VERSION_CHECK_SQL,
            name="ck_draft_evidence_geometry_version_non_blank",
        ),
    )
    op.create_index(
        "ix_draft_evidence_org_draft_term",
        _DRAFT_EVIDENCE_TABLE,
        ["org_id", "draft_term_id"],
    )
    _enable_rls_and_grant(_DRAFT_EVIDENCE_TABLE, _DRAFT_EVIDENCE_PRIVILEGES)

    # 4. category_reviews (no DELETE grant for licentra_app).
    op.create_table(
        _CATEGORY_REVIEWS_TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_category_reviews_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("agreement_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "reviewed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_category_reviews_reviewed_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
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
                name="fk_category_reviews_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_category_reviews_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "agreement_id",
            "category",
            name="uq_category_reviews_org_agreement_category",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_category_reviews_org_agreement",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(_CAT_REV_CATEGORY_CHECK_SQL, name="ck_category_reviews_category"),
        sa.CheckConstraint(_CAT_REV_STATE_CHECK_SQL, name="ck_category_reviews_state"),
    )
    op.create_index(
        "ix_category_reviews_org_agreement",
        _CATEGORY_REVIEWS_TABLE,
        ["org_id", "agreement_id"],
    )
    _enable_rls_and_grant(_CATEGORY_REVIEWS_TABLE, _CATEGORY_REVIEWS_PRIVILEGES)


def downgrade() -> None:
    _revoke_and_drop_rls(_CATEGORY_REVIEWS_TABLE)
    op.drop_index("ix_category_reviews_org_agreement", table_name=_CATEGORY_REVIEWS_TABLE)
    op.drop_table(_CATEGORY_REVIEWS_TABLE)

    _revoke_and_drop_rls(_DRAFT_EVIDENCE_TABLE)
    op.drop_index("ix_draft_evidence_org_draft_term", table_name=_DRAFT_EVIDENCE_TABLE)
    op.drop_table(_DRAFT_EVIDENCE_TABLE)

    _revoke_and_drop_rls(_DRAFT_RELATIONS_TABLE)
    op.drop_index("ix_draft_relations_org_agreement", table_name=_DRAFT_RELATIONS_TABLE)
    op.drop_table(_DRAFT_RELATIONS_TABLE)

    _revoke_and_drop_rls(_DRAFT_TERMS_TABLE)
    op.drop_index("ix_draft_terms_org_agreement_category", table_name=_DRAFT_TERMS_TABLE)
    op.drop_table(_DRAFT_TERMS_TABLE)
