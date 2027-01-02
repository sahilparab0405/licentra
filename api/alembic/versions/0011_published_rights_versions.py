"""Create immutable rights_versions, terms, term_relations, and term_evidence with forced RLS.

Revision ID: 0011_published_rights_versions
Revises: 0010_draft_rights_and_checklists
Create Date: 2027-01-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0011_published_rights_versions"
down_revision: str | Sequence[str] | None = "0010_draft_rights_and_checklists"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"
_IMMUTABLE_PRIVILEGES = "SELECT, INSERT"

_CATEGORIES_SQL = (
    "('usage', 'editing', 'approval', 'exclusivity', "
    "'ownership', 'extension_option', 'termination')"
)
_RELATION_KINDS_SQL = "('replaces', 'exception_to', 'contradicts')"
_LOCATION_QUALITIES_SQL = "('exact', 'page_only')"

_RIGHTS_VERSIONS_TABLE = "rights_versions"
_RV_VERSION_NO_CHECK_SQL = "version_no >= 1"
_RV_CATEGORY_STATES_CHECK_SQL = "jsonb_typeof(category_states) = 'object'"
_RV_REVIEWED_DOC_IDS_CHECK_SQL = "jsonb_typeof(reviewed_document_ids) = 'array'"

_TERMS_TABLE = "terms"
_TERM_KEY_CHECK_SQL = "btrim(term_key) <> ''"
_TERM_CATEGORY_CHECK_SQL = f"category IN {_CATEGORIES_SQL}"
_TERM_PAYLOAD_CHECK_SQL = "jsonb_typeof(payload) = 'object'"
_TERM_PAYLOAD_HASH_CHECK_SQL = "payload_hash ~ '^[0-9a-f]{64}$'"
_TERM_SCHEMA_VERSION_CHECK_SQL = "btrim(schema_version) <> ''"

_TERM_RELATIONS_TABLE = "term_relations"
_TERM_REL_NO_SELF_LOOP_CHECK_SQL = "from_term_id <> to_term_id"
_TERM_REL_KIND_CHECK_SQL = f"relation IN {_RELATION_KINDS_SQL}"
_TERM_REL_EFFECTIVE_FROM_CHECK_SQL = "effective_from IS NULL OR relation = 'replaces'"

_TERM_EVIDENCE_TABLE = "term_evidence"
_TERM_EV_PAGE_NO_CHECK_SQL = "page_no >= 1"
_TERM_EV_BLOCK_IDS_CHECK_SQL = "jsonb_typeof(block_ids) = 'array'"
_TERM_EV_QUOTE_NON_BLANK_CHECK_SQL = "btrim(quote) <> ''"
_TERM_EV_QUOTE_LENGTH_CHECK_SQL = "char_length(quote) <= 600"
_TERM_EV_REGIONS_CHECK_SQL = "jsonb_typeof(regions) = 'array'"
_TERM_EV_LOCATION_QUALITY_CHECK_SQL = f"location_quality IN {_LOCATION_QUALITIES_SQL}"
_TERM_EV_GEOMETRY_VERSION_CHECK_SQL = "geometry_version IS NULL OR btrim(geometry_version) <> ''"
_TERM_EV_EXACT_LOCATION_CHECK_SQL = (
    "location_quality = 'page_only' OR "
    "(quote_verified = true AND jsonb_array_length(regions) > 0 AND geometry_version IS NOT NULL)"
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


def _revoke_and_drop_rls(table: str) -> None:
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM licentra_app")
    op.execute(f"DROP POLICY IF EXISTS tenant ON public.{table}")
    op.execute(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    # 1. rights_versions (immutable: SELECT, INSERT only for licentra_app).
    op.create_table(
        _RIGHTS_VERSIONS_TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_rights_versions_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("agreement_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column(
            "category_states",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "reviewed_document_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("terminated_effective_on", sa.Date(), nullable=True),
        sa.Column(
            "published_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_rights_versions_published_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column(
            "published_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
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
                name="fk_rights_versions_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_rights_versions_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "agreement_id",
            "version_no",
            name="uq_rights_versions_org_agreement_version",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_rights_versions_org_agreement",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_RV_VERSION_NO_CHECK_SQL, name="ck_rights_versions_version_no_positive"),
        sa.CheckConstraint(
            _RV_CATEGORY_STATES_CHECK_SQL,
            name="ck_rights_versions_category_states_object",
        ),
        sa.CheckConstraint(
            _RV_REVIEWED_DOC_IDS_CHECK_SQL,
            name="ck_rights_versions_reviewed_document_ids_array",
        ),
    )
    op.create_index(
        "ix_rights_versions_org_agreement_version",
        _RIGHTS_VERSIONS_TABLE,
        ["org_id", "agreement_id", "version_no"],
    )
    _enable_rls_and_grant(_RIGHTS_VERSIONS_TABLE, _IMMUTABLE_PRIVILEGES)

    # 2. terms (immutable snapshot rows scoped to one rights_version).
    op.create_table(
        _TERMS_TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_terms_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("rights_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("term_key", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("payload_hash", sa.Text(), nullable=False),
        sa.Column(
            "schema_version",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'1.0'"),
        ),
        sa.Column("source_document_id", postgresql.UUID(as_uuid=True), nullable=False),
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
                name="fk_terms_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_terms_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "rights_version_id",
            "id",
            name="uq_terms_org_version_id",
        ),
        sa.UniqueConstraint(
            "org_id",
            "rights_version_id",
            "term_key",
            name="uq_terms_org_version_term_key",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "rights_version_id"],
            ["rights_versions.org_id", "rights_versions.id"],
            name="fk_terms_org_rights_version",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "source_document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_terms_org_source_document",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_TERM_KEY_CHECK_SQL, name="ck_terms_term_key_non_blank"),
        sa.CheckConstraint(_TERM_CATEGORY_CHECK_SQL, name="ck_terms_category"),
        sa.CheckConstraint(_TERM_PAYLOAD_CHECK_SQL, name="ck_terms_payload_object"),
        sa.CheckConstraint(_TERM_PAYLOAD_HASH_CHECK_SQL, name="ck_terms_payload_hash_hex"),
        sa.CheckConstraint(
            _TERM_SCHEMA_VERSION_CHECK_SQL,
            name="ck_terms_schema_version_non_blank",
        ),
    )
    op.create_index("ix_terms_org_version", _TERMS_TABLE, ["org_id", "rights_version_id"])
    op.create_index("ix_terms_org_category", _TERMS_TABLE, ["org_id", "category"])
    _enable_rls_and_grant(_TERMS_TABLE, _IMMUTABLE_PRIVILEGES)

    # 3. term_relations (immutable; composite FKs enforce same org and same rights_version).
    op.create_table(
        _TERM_RELATIONS_TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_term_relations_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("rights_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("from_term_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("to_term_id", postgresql.UUID(as_uuid=True), nullable=False),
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
                name="fk_term_relations_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_term_relations_org_id"),
        sa.UniqueConstraint(
            "org_id",
            "rights_version_id",
            "from_term_id",
            "to_term_id",
            "relation",
            name="uq_term_relations_org_version_endpoints_kind",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "rights_version_id"],
            ["rights_versions.org_id", "rights_versions.id"],
            name="fk_term_relations_org_rights_version",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "rights_version_id", "from_term_id"],
            ["terms.org_id", "terms.rights_version_id", "terms.id"],
            name="fk_term_relations_org_version_from_term",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "rights_version_id", "to_term_id"],
            ["terms.org_id", "terms.rights_version_id", "terms.id"],
            name="fk_term_relations_org_version_to_term",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            _TERM_REL_NO_SELF_LOOP_CHECK_SQL,
            name="ck_term_relations_no_self_loop",
        ),
        sa.CheckConstraint(_TERM_REL_KIND_CHECK_SQL, name="ck_term_relations_relation"),
        sa.CheckConstraint(
            _TERM_REL_EFFECTIVE_FROM_CHECK_SQL,
            name="ck_term_relations_effective_from_replaces_only",
        ),
    )
    op.create_index(
        "ix_term_relations_org_version",
        _TERM_RELATIONS_TABLE,
        ["org_id", "rights_version_id"],
    )
    _enable_rls_and_grant(_TERM_RELATIONS_TABLE, _IMMUTABLE_PRIVILEGES)

    # 4. term_evidence (immutable provenance rows attached to published terms).
    op.create_table(
        _TERM_EVIDENCE_TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_term_evidence_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("term_id", postgresql.UUID(as_uuid=True), nullable=False),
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
                name="fk_term_evidence_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_term_evidence_org_id"),
        sa.ForeignKeyConstraint(
            ["org_id", "term_id"],
            ["terms.org_id", "terms.id"],
            name="fk_term_evidence_org_term",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_term_evidence_org_document",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(_TERM_EV_PAGE_NO_CHECK_SQL, name="ck_term_evidence_page_no_positive"),
        sa.CheckConstraint(_TERM_EV_BLOCK_IDS_CHECK_SQL, name="ck_term_evidence_block_ids_array"),
        sa.CheckConstraint(
            _TERM_EV_QUOTE_NON_BLANK_CHECK_SQL,
            name="ck_term_evidence_quote_non_blank",
        ),
        sa.CheckConstraint(_TERM_EV_QUOTE_LENGTH_CHECK_SQL, name="ck_term_evidence_quote_length"),
        sa.CheckConstraint(_TERM_EV_REGIONS_CHECK_SQL, name="ck_term_evidence_regions_array"),
        sa.CheckConstraint(
            _TERM_EV_LOCATION_QUALITY_CHECK_SQL,
            name="ck_term_evidence_location_quality",
        ),
        sa.CheckConstraint(
            _TERM_EV_GEOMETRY_VERSION_CHECK_SQL,
            name="ck_term_evidence_geometry_version_non_blank",
        ),
        sa.CheckConstraint(
            _TERM_EV_EXACT_LOCATION_CHECK_SQL,
            name="ck_term_evidence_exact_location_invariants",
        ),
    )
    op.create_index("ix_term_evidence_org_term", _TERM_EVIDENCE_TABLE, ["org_id", "term_id"])
    _enable_rls_and_grant(_TERM_EVIDENCE_TABLE, _IMMUTABLE_PRIVILEGES)


def downgrade() -> None:
    _revoke_and_drop_rls(_TERM_EVIDENCE_TABLE)
    op.drop_index("ix_term_evidence_org_term", table_name=_TERM_EVIDENCE_TABLE)
    op.drop_table(_TERM_EVIDENCE_TABLE)

    _revoke_and_drop_rls(_TERM_RELATIONS_TABLE)
    op.drop_index("ix_term_relations_org_version", table_name=_TERM_RELATIONS_TABLE)
    op.drop_table(_TERM_RELATIONS_TABLE)

    _revoke_and_drop_rls(_TERMS_TABLE)
    op.drop_index("ix_terms_org_category", table_name=_TERMS_TABLE)
    op.drop_index("ix_terms_org_version", table_name=_TERMS_TABLE)
    op.drop_table(_TERMS_TABLE)

    _revoke_and_drop_rls(_RIGHTS_VERSIONS_TABLE)
    op.drop_index("ix_rights_versions_org_agreement_version", table_name=_RIGHTS_VERSIONS_TABLE)
    op.drop_table(_RIGHTS_VERSIONS_TABLE)
