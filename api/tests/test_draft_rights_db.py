"""Real PostgreSQL 17 integration & tenant-security tests for T16 draft rights.

Covers migration 0010 catalog/privileges/constraints/forced RLS, tenant isolation,
composite foreign keys, server-side evidence verification with AI disabled,
optimistic row_version concurrency, explicit updated_at progression, atomic audit
rollback, and pool-size-1 tenant-context cleanup.

Note: named ``test_draft_rights_db.py`` (not ``test_rights_*.py``) so CI's
``tests/test_rights_*.py`` coverage step (which runs without database env vars)
does not collect this PostgreSQL-only suite.
"""

import hashlib
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from psycopg.errors import (
    CheckViolation,
    ForeignKeyViolation,
    InsufficientPrivilege,
)
from sqlalchemy import (
    Engine,
    QueuePool,
    create_engine,
    delete,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError, ProgrammingError

from app.core.config import Settings
from app.core.db import create_db_engine, verify_runtime_role
from app.core.errors import ProblemError
from app.core.tenancy import tenant_begin, tenant_connect
from app.jobs.models import Job
from app.modules.agreements import service as agreements_service
from app.modules.agreements.models import Agreement, Document, DocumentPage, TextBlock
from app.modules.agreements.schemas import (
    AgreementCreateRequest,
    AgreementStatus,
    DocumentKind,
    DocumentProcessingStatus,
)
from app.modules.audit.models import AuditEvent
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog import service as catalog_service
from app.modules.catalog.models import Brand, Campaign, Creator
from app.modules.catalog.schemas import (
    BrandCreateRequest,
    CampaignCreateRequest,
    CreatorCreateRequest,
)
from app.modules.identity import service as identity_service
from app.modules.identity.models import Organization, User
from app.modules.rights import service as rights_service
from app.modules.rights.models import CategoryReview, DraftEvidence, DraftRelation, DraftTerm
from app.modules.rights.schemas import (
    CategoryReviewUpsertRequest,
    DraftEvidenceInput,
    DraftRelationCreateRequest,
    DraftTermCreateRequest,
    DraftTermUpdateRequest,
    EvidenceRectInput,
    EvidenceRegionInput,
)
from app.rights_engine.types import TERM_ADAPTER, Term

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-test-proxy-shared-secret"
_SECRET_KEY = "pg-test-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"

_T16_TABLES = ("draft_terms", "draft_relations", "draft_evidence", "category_reviews")
_EXPECTED_APP_PRIVS: dict[str, tuple[bool, bool, bool, bool, bool, bool, bool]] = {
    "draft_terms": (True, True, True, False, False, False, False),
    "draft_relations": (True, True, False, True, False, False, False),
    "draft_evidence": (True, True, True, True, False, False, False),
    "category_reviews": (True, True, True, False, False, False, False),
}


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run T16 PostgreSQL tests.")
    return url


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_ADMIN_DATABASE_URL must be set for catalog/FK/cleanup assertions.")
    return url


def _make_settings() -> Settings:
    return Settings(
        database_url=_app_url(),  # type: ignore[arg-type]
        deployment_profile="full",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
        proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )


def _cleanup_admin(*, org_ids: list[uuid.UUID], user_ids: list[uuid.UUID]) -> None:
    """Delete child rows before parents, respecting RESTRICT FKs from draft_terms/evidence."""
    admin_engine = create_db_engine(_admin_url())
    try:
        with admin_engine.begin() as conn:
            if org_ids:
                for model in (
                    DraftEvidence,
                    DraftRelation,
                    DraftTerm,
                    CategoryReview,
                    TextBlock,
                    DocumentPage,
                    Job,
                    Document,
                    Agreement,
                    Campaign,
                    Creator,
                    Brand,
                    AuditEvent,
                ):
                    conn.execute(delete(model).where(model.org_id.in_(org_ids)))
                conn.execute(delete(Organization).where(Organization.id.in_(org_ids)))
            if user_ids:
                conn.execute(delete(User).where(User.id.in_(user_ids)))
    finally:
        admin_engine.dispose()


def _register_owner(
    engine: Engine,
    settings: Settings,
    label: str,
) -> tuple[uuid.UUID, uuid.UUID, identity_service.ActiveOrgContext]:
    issued = identity_service.register_user(
        engine,
        settings,
        email=f"t16.{label}.{uuid.uuid4().hex[:10]}@example.com",
        display_name=f"T16 {label}",
        password=_PW,
    )
    assert issued.body.active_org_id is not None
    sess = identity_service.get_authenticated_session(engine, settings, issued.raw_session_token)
    ctx = identity_service.resolve_active_org_context(engine, sess)
    return issued.body.active_org_id, issued.body.user.id, ctx


def _seed_agreement(
    engine: Engine,
    ctx: identity_service.ActiveOrgContext,
    *,
    label: str,
) -> uuid.UUID:
    brand = catalog_service.create_brand(engine, ctx, BrandCreateRequest(name=f"Brand {label}"))
    creator = catalog_service.create_creator(
        engine, ctx, CreatorCreateRequest(name=f"Creator {label}")
    )
    campaign = catalog_service.create_campaign(
        engine, ctx, CampaignCreateRequest(brand_id=brand.id, name=f"Campaign {label}")
    )
    agreement = agreements_service.create_agreement(
        engine,
        ctx,
        AgreementCreateRequest(
            brand_id=brand.id,
            creator_id=creator.id,
            campaign_id=campaign.id,
            title=f"Agreement {label}",
            status=AgreementStatus.ACTIVE,
        ),
    )
    return agreement.id


def _seed_document_with_pages(
    admin_engine: Engine,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    user_id: uuid.UUID,
    label: str,
) -> uuid.UUID:
    doc_id = uuid.uuid4()
    sha = hashlib.sha256(f"t16-{label}-{doc_id}".encode()).hexdigest()
    with admin_engine.begin() as conn:
        conn.execute(
            insert(Document).values(
                id=doc_id,
                org_id=org_id,
                agreement_id=agreement_id,
                kind=DocumentKind.BASE.value,
                version_no=1,
                sha256=sha,
                storage_key=f"org/{org_id}/agreements/{agreement_id}/docs/{doc_id}.pdf",
                page_count=2,
                processing_status=DocumentProcessingStatus.READY_FOR_REVIEW.value,
                created_by=user_id,
            )
        )
        conn.execute(
            insert(DocumentPage).values(
                [
                    {
                        "id": uuid.uuid4(),
                        "org_id": org_id,
                        "document_id": doc_id,
                        "page_no": 1,
                        "width_pt": 612.0,
                        "height_pt": 792.0,
                        "rotation": 0,
                        "crop_box": {"x0": 0.0, "y0": 0.0, "x1": 612.0, "y1": 792.0},
                        "text_source": "pdf_text",
                        "geometry_version": "1.0",
                        "created_by": user_id,
                    },
                    {
                        "id": uuid.uuid4(),
                        "org_id": org_id,
                        "document_id": doc_id,
                        "page_no": 2,
                        "width_pt": 612.0,
                        "height_pt": 792.0,
                        "rotation": 0,
                        "crop_box": {"x0": 0.0, "y0": 0.0, "x1": 612.0, "y1": 792.0},
                        "text_source": "needs_manual",
                        "geometry_version": "1.0",
                        "created_by": user_id,
                    },
                ]
            )
        )
        conn.execute(
            insert(TextBlock).values(
                [
                    {
                        "id": uuid.uuid4(),
                        "org_id": org_id,
                        "document_id": doc_id,
                        "page_no": 1,
                        "ordinal": 1,
                        "block_key": "p1-b01",
                        "section_label": "Usage",
                        "text": "Brand may use creator's con-\ntent for organic posts in India.",
                        "words": [],
                        "bbox": {"x0": 0.1, "y0": 0.2, "x1": 0.8, "y1": 0.3},
                        "created_by": user_id,
                    },
                    {
                        "id": uuid.uuid4(),
                        "org_id": org_id,
                        "document_id": doc_id,
                        "page_no": 2,
                        "ordinal": 1,
                        "block_key": "p2-b01",
                        "section_label": "Manual",
                        "text": "Scanned clause requiring manual entry.",
                        "words": [],
                        "bbox": None,
                        "created_by": user_id,
                    },
                ]
            )
        )
    return doc_id


def _usage_term(*, effect: str = "grant", channel: str = "instagram") -> Term:
    return TERM_ADAPTER.validate_python(
        {
            "category": "usage",
            "effect": effect,
            "scope": {
                "usage_types": {"state": "stated", "values": ["organic"]},
                "channels": {"state": "stated", "values": [channel]},
            },
            "territory": {"state": "stated", "mode": "include", "codes": ["IN"]},
            "start": {"kind": "fixed", "on_date": "2026-01-01"},
            "end": {"kind": "perpetual"},
        }
    )


def _editing_term(*, effect: str = "allow") -> Term:
    return TERM_ADAPTER.validate_python(
        {
            "category": "editing",
            "effect": effect,
            "edits": {"state": "stated", "values": ["crop"]},
            "scope": {
                "usage_types": {"state": "stated", "values": ["organic"]},
                "channels": {"state": "stated", "values": ["instagram"]},
            },
        }
    )


def _assert_pg_constraint(
    exc_info: pytest.ExceptionInfo[IntegrityError],
    expected_type: type[BaseException],
    constraint: str,
) -> None:
    orig = exc_info.value.orig
    assert isinstance(orig, expected_type), f"Expected {expected_type.__name__}, got {orig!r}"
    diag = getattr(orig, "diag", None)
    assert getattr(diag, "constraint_name", None) == constraint


def _assert_check_rejected(
    admin_engine: Engine,
    stmt: Any,
    constraint_name: str,
) -> None:
    with pytest.raises(IntegrityError) as exc_info:
        with admin_engine.begin() as conn:
            conn.execute(stmt)
    _assert_pg_constraint(exc_info, CheckViolation, constraint_name)


def _assert_fk_rejected(
    admin_engine: Engine,
    stmt: Any,
    constraint_name: str,
) -> None:
    with pytest.raises(IntegrityError) as exc_info:
        with admin_engine.begin() as conn:
            conn.execute(stmt)
    _assert_pg_constraint(exc_info, ForeignKeyViolation, constraint_name)


def test_t16_catalog_owners_privileges_constraints_and_forced_rls() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        verify_runtime_role(app_engine)
        with admin_engine.connect() as conn:
            for tbl in _T16_TABLES:
                owner = conn.execute(
                    text(
                        "SELECT tableowner FROM pg_tables "
                        "WHERE schemaname = 'public' AND tablename = :tbl"
                    ),
                    {"tbl": tbl},
                ).scalar_one()
                assert str(owner) == "licentra_owner"

                seqs = (
                    conn.execute(
                        text(
                            "SELECT seq.relname FROM pg_class seq "
                            "JOIN pg_namespace seq_ns ON seq_ns.oid = seq.relnamespace "
                            "JOIN pg_depend dep ON dep.objid = seq.oid "
                            "JOIN pg_class tbl ON tbl.oid = dep.refobjid "
                            "JOIN pg_namespace tbl_ns ON tbl_ns.oid = tbl.relnamespace "
                            "WHERE seq.relkind = 'S' AND seq_ns.nspname = 'public' "
                            "AND dep.classid = 'pg_class'::regclass "
                            "AND dep.refclassid = 'pg_class'::regclass "
                            "AND dep.deptype IN ('a', 'i') "
                            "AND tbl_ns.nspname = 'public' AND tbl.relname = :tbl"
                        ),
                        {"tbl": tbl},
                    )
                    .scalars()
                    .all()
                )
                assert seqs == []

                privs = conn.execute(
                    text(
                        "SELECT "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'SELECT'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'INSERT'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'UPDATE'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'DELETE'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'TRUNCATE'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'REFERENCES'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'TRIGGER')"
                    ),
                    {"tbl": tbl},
                ).one()
                assert tuple(privs) == _EXPECTED_APP_PRIVS[tbl]

                for role_name in ("licentra_dispatch", "licentra_purge"):
                    has_any = conn.execute(
                        text(
                            "SELECT "
                            "has_table_privilege(:r, 'public.' || :tbl, 'SELECT') OR "
                            "has_table_privilege(:r, 'public.' || :tbl, 'INSERT') OR "
                            "has_table_privilege(:r, 'public.' || :tbl, 'UPDATE') OR "
                            "has_table_privilege(:r, 'public.' || :tbl, 'DELETE')"
                        ),
                        {"r": role_name, "tbl": tbl},
                    ).scalar_one()
                    assert has_any is False

                public_privs = conn.execute(
                    text(
                        "SELECT acl.privilege_type "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "CROSS JOIN LATERAL aclexplode("
                        "COALESCE(c.relacl, acldefault('r', c.relowner))) AS acl "
                        "LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee "
                        "WHERE n.nspname = 'public' AND c.relname = :tbl "
                        "AND grantee.rolname IS NULL"
                    ),
                    {"tbl": tbl},
                ).all()
                assert public_privs == []

                enabled, forced = conn.execute(
                    text(
                        "SELECT c.relrowsecurity, c.relforcerowsecurity "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relname = :tbl"
                    ),
                    {"tbl": tbl},
                ).one()
                assert enabled is True and forced is True

                policy_defs = (
                    conn.execute(
                        text(
                            "SELECT policyname, qual, with_check FROM pg_policies "
                            "WHERE schemaname = 'public' AND tablename = :tbl"
                        ),
                        {"tbl": tbl},
                    )
                    .mappings()
                    .all()
                )
                assert len(policy_defs) == 1
                assert policy_defs[0]["policyname"] == "tenant"
                assert "app.org_id" in str(policy_defs[0]["qual"])
                assert "app.org_id" in str(policy_defs[0]["with_check"])

            # draft_terms.run_id must stay a nullable UUID without an FK until T21.
            run_id_nullable = conn.execute(
                text(
                    "SELECT is_nullable, udt_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'draft_terms' "
                    "AND column_name = 'run_id'"
                )
            ).one()
            assert tuple(run_id_nullable) == ("YES", "uuid")
            run_id_fks = (
                conn.execute(
                    text(
                        "SELECT con.conname FROM pg_constraint con "
                        "JOIN pg_class rel ON rel.oid = con.conrelid "
                        "JOIN pg_namespace ns ON ns.oid = rel.relnamespace "
                        "JOIN pg_attribute att ON att.attrelid = rel.oid "
                        "AND att.attnum = ANY(con.conkey) "
                        "WHERE ns.nspname = 'public' AND rel.relname = 'draft_terms' "
                        "AND con.contype = 'f' AND att.attname = 'run_id'"
                    )
                )
                .scalars()
                .all()
            )
            assert run_id_fks == []

        org_id, user_id, ctx = _register_owner(app_engine, settings, "cat")
        org_ids.append(org_id)
        user_ids.append(user_id)
        agreement_id = _seed_agreement(app_engine, ctx, label="cat")
        doc_id = _seed_document_with_pages(
            admin_engine, org_id=org_id, agreement_id=agreement_id, user_id=user_id, label="cat"
        )

        # Runtime DELETE denied on draft_terms & category_reviews; UPDATE denied on draft_relations.
        with pytest.raises(ProgrammingError) as del_term_exc:
            with tenant_begin(app_engine, org_id=org_id, user_id=user_id) as conn:
                conn.execute(delete(DraftTerm).where(DraftTerm.org_id == org_id))
        assert isinstance(del_term_exc.value.orig, InsufficientPrivilege)

        with pytest.raises(ProgrammingError) as del_cat_exc:
            with tenant_begin(app_engine, org_id=org_id, user_id=user_id) as conn:
                conn.execute(delete(CategoryReview).where(CategoryReview.org_id == org_id))
        assert isinstance(del_cat_exc.value.orig, InsufficientPrivilege)

        with pytest.raises(ProgrammingError) as upd_rel_exc:
            with tenant_begin(app_engine, org_id=org_id, user_id=user_id) as conn:
                conn.execute(
                    update(DraftRelation)
                    .where(DraftRelation.org_id == org_id)
                    .values(relation="replaces")
                )
        assert isinstance(upd_rel_exc.value.orig, InsufficientPrivilege)

        # Seed valid terms via service to exercise allowed DELETE and DB CHECK constraints.
        term_a = rights_service.create_draft_term(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftTermCreateRequest(
                document_id=doc_id,
                term_key="t-a",
                category="usage",
                payload=_usage_term(effect="grant"),
                evidence=[
                    DraftEvidenceInput(
                        document_id=doc_id,
                        page_no=1,
                        quote="Brand may use",
                    )
                ],
            ),
        )
        term_b = rights_service.create_draft_term(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftTermCreateRequest(
                document_id=doc_id,
                term_key="t-b",
                category="usage",
                payload=_usage_term(effect="prohibition"),
            ),
        )
        rel = rights_service.create_draft_relation(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftRelationCreateRequest(
                from_term_key="t-b",
                to_term_key="t-a",
                relation="exception_to",
            ),
        )

        # Allowed DELETE on draft_relations and draft_evidence as licentra_app.
        with tenant_begin(app_engine, org_id=org_id, user_id=user_id) as conn:
            rel_del = conn.execute(
                delete(DraftRelation).where(
                    DraftRelation.org_id == org_id,
                    DraftRelation.id == rel.id,
                )
            )
            ev_del = conn.execute(
                delete(DraftEvidence).where(
                    DraftEvidence.org_id == org_id,
                    DraftEvidence.draft_term_id == term_a.id,
                )
            )
        assert rel_del.rowcount == 1
        assert ev_del.rowcount == 1

        # Verify CHECK constraints via admin connection (bypasses RLS masking).
        valid_term: dict[str, Any] = {
            "id": uuid.uuid4(),
            "org_id": org_id,
            "agreement_id": agreement_id,
            "document_id": doc_id,
            "term_key": "t-chk",
            "category": "usage",
            "schema_version": "1.0",
            "payload": {"category": "usage"},
            "review_status": "proposed",
            "flags": [],
            "row_version": 1,
        }
        for overrides, cname in (
            ({"term_key": "   "}, "ck_draft_terms_term_key_non_blank"),
            ({"category": "bogus"}, "ck_draft_terms_category"),
            ({"schema_version": "  "}, "ck_draft_terms_schema_version_non_blank"),
            ({"payload": ["not-an-object"]}, "ck_draft_terms_payload_object"),
            ({"review_status": "published"}, "ck_draft_terms_review_status"),
            ({"flags": {"not": "array"}}, "ck_draft_terms_flags_array"),
            ({"row_version": 0}, "ck_draft_terms_row_version_positive"),
        ):
            _assert_check_rejected(
                admin_engine,
                insert(DraftTerm).values({**valid_term, "id": uuid.uuid4(), **overrides}),
                cname,
            )

        valid_rel: dict[str, Any] = {
            "id": uuid.uuid4(),
            "org_id": org_id,
            "agreement_id": agreement_id,
            "from_term_key": term_a.term_key,
            "to_term_key": term_b.term_key,
            "relation": "replaces",
            "effective_from": None,
        }
        for rel_overrides, cname in (
            ({"from_term_key": " "}, "ck_draft_relations_from_term_key_non_blank"),
            ({"to_term_key": " "}, "ck_draft_relations_to_term_key_non_blank"),
            ({"to_term_key": term_a.term_key}, "ck_draft_relations_no_self_loop"),
            ({"relation": "overrides"}, "ck_draft_relations_relation"),
            (
                {"relation": "contradicts", "effective_from": date(2026, 2, 1)},
                "ck_draft_relations_effective_from_replaces_only",
            ),
        ):
            _assert_check_rejected(
                admin_engine,
                insert(DraftRelation).values({**valid_rel, "id": uuid.uuid4(), **rel_overrides}),
                cname,
            )

        valid_ev: dict[str, Any] = {
            "id": uuid.uuid4(),
            "org_id": org_id,
            "draft_term_id": term_a.id,
            "document_id": doc_id,
            "page_no": 1,
            "block_ids": [],
            "quote": "Valid quote",
            "quote_verified": False,
            "regions": [],
            "location_quality": "page_only",
            "geometry_version": "1.0",
        }
        for ev_overrides, cname in (
            ({"page_no": 0}, "ck_draft_evidence_page_no_positive"),
            ({"block_ids": {"bad": True}}, "ck_draft_evidence_block_ids_array"),
            ({"quote": "   "}, "ck_draft_evidence_quote_non_blank"),
            ({"quote": "x" * 601}, "ck_draft_evidence_quote_length"),
            ({"regions": {"bad": True}}, "ck_draft_evidence_regions_array"),
            ({"location_quality": "fuzzy"}, "ck_draft_evidence_location_quality"),
            ({"geometry_version": "  "}, "ck_draft_evidence_geometry_version_non_blank"),
        ):
            _assert_check_rejected(
                admin_engine,
                insert(DraftEvidence).values({**valid_ev, "id": uuid.uuid4(), **ev_overrides}),
                cname,
            )

        valid_cat: dict[str, Any] = {
            "id": uuid.uuid4(),
            "org_id": org_id,
            "agreement_id": agreement_id,
            "category": "usage",
            "state": "present",
        }
        for cat_overrides, cname in (
            ({"category": "unknown"}, "ck_category_reviews_category"),
            ({"state": "maybe"}, "ck_category_reviews_state"),
        ):
            _assert_check_rejected(
                admin_engine,
                insert(CategoryReview).values({**valid_cat, "id": uuid.uuid4(), **cat_overrides}),
                cname,
            )
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t16_tenant_isolation_missing_context_and_composite_fks() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "iso-a")
        org_b, user_b, ctx_b = _register_owner(app_engine, settings, "iso-b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])

        agr_a1 = _seed_agreement(app_engine, ctx_a, label="iso-a1")
        agr_a2 = _seed_agreement(app_engine, ctx_a, label="iso-a2")
        agr_b1 = _seed_agreement(app_engine, ctx_b, label="iso-b1")
        doc_a1 = _seed_document_with_pages(
            admin_engine, org_id=org_a, agreement_id=agr_a1, user_id=user_a, label="iso-a1"
        )
        doc_a2 = _seed_document_with_pages(
            admin_engine, org_id=org_a, agreement_id=agr_a2, user_id=user_a, label="iso-a2"
        )
        doc_b1 = _seed_document_with_pages(
            admin_engine, org_id=org_b, agreement_id=agr_b1, user_id=user_b, label="iso-b1"
        )

        term_a1 = rights_service.create_draft_term(
            app_engine,
            ctx_a,
            agreement_id=agr_a1,
            body=DraftTermCreateRequest(
                document_id=doc_a1,
                term_key="a1-t1",
                category="usage",
                payload=_usage_term(effect="grant"),
                evidence=[DraftEvidenceInput(document_id=doc_a1, page_no=1, quote="Brand may use")],
            ),
        )
        rights_service.create_draft_term(
            app_engine,
            ctx_a,
            agreement_id=agr_a2,
            body=DraftTermCreateRequest(
                document_id=doc_a2,
                term_key="a2-only",
                category="usage",
                payload=_usage_term(effect="prohibition"),
            ),
        )
        term_b1 = rights_service.create_draft_term(
            app_engine,
            ctx_b,
            agreement_id=agr_b1,
            body=DraftTermCreateRequest(
                document_id=doc_b1,
                term_key="b1-t1",
                category="usage",
                payload=_usage_term(effect="grant"),
                evidence=[DraftEvidenceInput(document_id=doc_b1, page_no=1, quote="Brand may use")],
            ),
        )
        term_b2 = rights_service.create_draft_term(
            app_engine,
            ctx_b,
            agreement_id=agr_b1,
            body=DraftTermCreateRequest(
                document_id=doc_b1,
                term_key="b1-t2",
                category="usage",
                payload=_usage_term(effect="prohibition"),
            ),
        )
        rel_b = rights_service.create_draft_relation(
            app_engine,
            ctx_b,
            agreement_id=agr_b1,
            body=DraftRelationCreateRequest(
                from_term_key=term_b2.term_key,
                to_term_key=term_b1.term_key,
                relation="exception_to",
            ),
        )
        rights_service.upsert_category_review(
            app_engine,
            ctx_a,
            agreement_id=agr_a1,
            category="usage",
            body=CategoryReviewUpsertRequest(state="present"),
        )
        rights_service.upsert_category_review(
            app_engine,
            ctx_b,
            agreement_id=agr_b1,
            category="usage",
            body=CategoryReviewUpsertRequest(state="present"),
        )

        # Missing tenant context hides every row across all 4 tables.
        with app_engine.connect() as conn:
            with conn.begin():
                for tbl in _T16_TABLES:
                    count = conn.execute(text(f"SELECT COUNT(*) FROM public.{tbl}")).scalar_one()
                    assert count == 0

        # Cross-tenant INSERT under Org A context is blocked by RLS WITH CHECK.
        with pytest.raises(ProgrammingError) as rls_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    insert(CategoryReview).values(
                        id=uuid.uuid4(),
                        org_id=org_b,
                        agreement_id=agr_b1,
                        category="editing",
                        state="unclear",
                    )
                )
        assert isinstance(rls_exc.value.orig, InsufficientPrivilege)

        # Composite FK enforcement (verified via admin connection).
        _assert_fk_rejected(
            admin_engine,
            insert(DraftTerm).values(
                id=uuid.uuid4(),
                org_id=org_a,
                agreement_id=agr_b1,
                document_id=doc_a1,
                term_key="x-agr",
                category="usage",
                schema_version="1.0",
                payload={"category": "usage"},
                review_status="proposed",
                flags=[],
                row_version=1,
            ),
            "fk_draft_terms_org_agreement",
        )
        _assert_fk_rejected(
            admin_engine,
            insert(DraftTerm).values(
                id=uuid.uuid4(),
                org_id=org_a,
                agreement_id=agr_a1,
                document_id=doc_b1,
                term_key="x-doc",
                category="usage",
                schema_version="1.0",
                payload={"category": "usage"},
                review_status="proposed",
                flags=[],
                row_version=1,
            ),
            "fk_draft_terms_org_document",
        )
        _assert_fk_rejected(
            admin_engine,
            insert(DraftEvidence).values(
                id=uuid.uuid4(),
                org_id=org_a,
                draft_term_id=term_b1.id,
                document_id=doc_a1,
                page_no=1,
                block_ids=[],
                quote="cross term",
                quote_verified=False,
                regions=[],
                location_quality="page_only",
            ),
            "fk_draft_evidence_org_draft_term",
        )
        _assert_fk_rejected(
            admin_engine,
            insert(DraftEvidence).values(
                id=uuid.uuid4(),
                org_id=org_a,
                draft_term_id=term_a1.id,
                document_id=doc_b1,
                page_no=1,
                block_ids=[],
                quote="cross doc",
                quote_verified=False,
                regions=[],
                location_quality="page_only",
            ),
            "fk_draft_evidence_org_document",
        )
        _assert_fk_rejected(
            admin_engine,
            insert(DraftRelation).values(
                id=uuid.uuid4(),
                org_id=org_a,
                agreement_id=agr_a1,
                from_term_key="a2-only",
                to_term_key=term_a1.term_key,
                relation="replaces",
            ),
            "fk_draft_relations_org_agreement_from_term",
        )
        _assert_fk_rejected(
            admin_engine,
            insert(DraftRelation).values(
                id=uuid.uuid4(),
                org_id=org_a,
                agreement_id=agr_a1,
                from_term_key=term_a1.term_key,
                to_term_key="a2-only",
                relation="replaces",
            ),
            "fk_draft_relations_org_agreement_to_term",
        )
        _assert_fk_rejected(
            admin_engine,
            insert(CategoryReview).values(
                id=uuid.uuid4(),
                org_id=org_a,
                agreement_id=agr_b1,
                category="approval",
                state="unclear",
            ),
            "fk_category_reviews_org_agreement",
        )

        # Service-level same-agreement & cross-tenant 404 boundaries.
        for bad_doc in (doc_a2, doc_b1):
            with pytest.raises(ProblemError) as doc_err:
                rights_service.create_draft_term(
                    app_engine,
                    ctx_a,
                    agreement_id=agr_a1,
                    body=DraftTermCreateRequest(
                        document_id=bad_doc,
                        term_key=f"bad-{uuid.uuid4().hex[:6]}",
                        category="usage",
                        payload=_usage_term(effect="grant"),
                    ),
                )
            assert doc_err.value.status_code == 404
            assert doc_err.value.code == "document_not_found"

        with pytest.raises(ProblemError) as ev_doc_err:
            rights_service.update_draft_term(
                app_engine,
                ctx_a,
                draft_term_id=term_a1.id,
                body=DraftTermUpdateRequest(
                    row_version=term_a1.row_version,
                    evidence=[DraftEvidenceInput(document_id=doc_a2, page_no=1, quote="Brand")],
                ),
            )
        assert ev_doc_err.value.status_code == 404
        assert ev_doc_err.value.code == "document_not_found"

        for fn in (
            lambda: rights_service.list_draft_terms(app_engine, ctx_a, agreement_id=agr_b1),
            lambda: rights_service.list_draft_relations(app_engine, ctx_a, agreement_id=agr_b1),
            lambda: rights_service.list_category_reviews(app_engine, ctx_a, agreement_id=agr_b1),
        ):
            with pytest.raises(ProblemError) as read_err:
                fn()
            assert read_err.value.status_code == 404
            assert read_err.value.code == "agreement_not_found"

        with pytest.raises(ProblemError) as patch_err:
            rights_service.update_draft_term(
                app_engine,
                ctx_a,
                draft_term_id=term_b1.id,
                body=DraftTermUpdateRequest(row_version=1, review_status="confirmed"),
            )
        assert patch_err.value.status_code == 404
        assert patch_err.value.code == "draft_term_not_found"

        # NB-7: Cross-tenant DELETE relation returns 404 and leaves Org B's row intact.
        with pytest.raises(ProblemError) as del_err:
            rights_service.delete_draft_relation(app_engine, ctx_a, relation_id=rel_b.id)
        assert del_err.value.status_code == 404
        assert del_err.value.code == "draft_relation_not_found"
        remaining_b = rights_service.list_draft_relations(app_engine, ctx_b, agreement_id=agr_b1)
        assert [r.id for r in remaining_b.items] == [rel_b.id]
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t16_service_evidence_verification_and_lifecycle_with_ai_disabled() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    assert settings.ai_provider == "disabled"
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_id, user_id, ctx = _register_owner(app_engine, settings, "life")
        org_ids.append(org_id)
        user_ids.append(user_id)
        agreement_id = _seed_agreement(app_engine, ctx, label="life")
        doc_id = _seed_document_with_pages(
            admin_engine, org_id=org_id, agreement_id=agreement_id, user_id=user_id, label="life"
        )

        grant_term = rights_service.create_draft_term(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftTermCreateRequest(
                document_id=doc_id,
                term_key="grant-1",
                category="usage",
                payload=_usage_term(effect="grant"),
                evidence=[
                    DraftEvidenceInput(
                        document_id=doc_id,
                        page_no=1,
                        block_ids=["p1-b01"],
                        quote="Brand may use creator\u2019s content   for organic posts.",
                        regions=[
                            EvidenceRegionInput(
                                page=1,
                                rects=[EvidenceRectInput(x0=0.1, y0=0.2, x1=0.8, y1=0.3)],
                            )
                        ],
                        geometry_version="1.0",
                    ),
                    DraftEvidenceInput(
                        document_id=doc_id,
                        page_no=1,
                        quote="organic posts in India",
                        regions=[
                            EvidenceRegionInput(
                                page=1,
                                rects=[EvidenceRectInput(x0=0.1, y0=0.2, x1=1.2, y1=0.3)],
                            )
                        ],
                        geometry_version="1.0",
                    ),
                    DraftEvidenceInput(
                        document_id=doc_id,
                        page_no=2,
                        quote="Scanned clause requiring manual entry.",
                    ),
                    DraftEvidenceInput(
                        document_id=doc_id,
                        page_no=99,
                        quote="Nonexistent page quote",
                    ),
                ],
            ),
        )
        by_page = [
            (ev.page_no, ev.quote_verified, ev.location_quality, ev.regions)
            for ev in grant_term.evidence
        ]
        # Exact match on pdf_text page with valid geometry.
        assert by_page[0][1] is True
        assert by_page[0][2] == "exact"
        assert len(by_page[0][3]) == 1
        # Invalid geometry falls back to page_only while keeping quote_verified=True.
        assert by_page[1] == (1, True, "page_only", [])
        # needs_manual page and missing page are never auto-verified.
        assert by_page[2] == (2, False, "page_only", [])
        assert by_page[3] == (99, False, "page_only", [])

        # Duplicate term_key hits real psycopg UniqueViolation -> 409 duplicate_term_key.
        with pytest.raises(ProblemError) as dup_term_exc:
            rights_service.create_draft_term(
                app_engine,
                ctx,
                agreement_id=agreement_id,
                body=DraftTermCreateRequest(
                    document_id=doc_id,
                    term_key="grant-1",
                    category="usage",
                    payload=_usage_term(effect="grant"),
                ),
            )
        assert dup_term_exc.value.status_code == 409
        assert dup_term_exc.value.code == "duplicate_term_key"

        prohibit_term = rights_service.create_draft_term(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftTermCreateRequest(
                document_id=doc_id,
                term_key="prohibit-1",
                category="usage",
                payload=_usage_term(effect="prohibition"),
            ),
        )
        grant_term_2 = rights_service.create_draft_term(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftTermCreateRequest(
                document_id=doc_id,
                term_key="grant-2",
                category="usage",
                payload=_usage_term(effect="grant", channel="youtube"),
            ),
        )
        editing_term = rights_service.create_draft_term(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftTermCreateRequest(
                document_id=doc_id,
                term_key="edit-1",
                category="editing",
                payload=_editing_term(effect="allow"),
            ),
        )

        # NB-7: Positive and negative exception_to validation.
        ex_rel = rights_service.create_draft_relation(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftRelationCreateRequest(
                from_term_key=prohibit_term.term_key,
                to_term_key=grant_term.term_key,
                relation="exception_to",
            ),
        )
        assert ex_rel.relation == "exception_to"

        for bad_to in (grant_term_2.term_key, editing_term.term_key):
            with pytest.raises(ProblemError) as bad_ex:
                rights_service.create_draft_relation(
                    app_engine,
                    ctx,
                    agreement_id=agreement_id,
                    body=DraftRelationCreateRequest(
                        from_term_key=grant_term.term_key,
                        to_term_key=bad_to,
                        relation="exception_to",
                    ),
                )
            assert bad_ex.value.status_code == 422
            assert bad_ex.value.code == "invalid_relation_endpoints"

        # contradicts canonicalizes reversed endpoints and rejects duplicates with 409.
        c_rel = rights_service.create_draft_relation(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftRelationCreateRequest(
                from_term_key="prohibit-1",
                to_term_key="grant-1",
                relation="contradicts",
            ),
        )
        assert (c_rel.from_term_key, c_rel.to_term_key) == ("grant-1", "prohibit-1")
        with pytest.raises(ProblemError) as dup_rel_exc:
            rights_service.create_draft_relation(
                app_engine,
                ctx,
                agreement_id=agreement_id,
                body=DraftRelationCreateRequest(
                    from_term_key="grant-1",
                    to_term_key="prohibit-1",
                    relation="contradicts",
                ),
            )
        assert dup_rel_exc.value.status_code == 409
        assert dup_rel_exc.value.code == "duplicate_relation"

        # replaces relation accepts effective_from.
        rep_rel = rights_service.create_draft_relation(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftRelationCreateRequest(
                from_term_key=grant_term_2.term_key,
                to_term_key=grant_term.term_key,
                relation="replaces",
                effective_from=date(2026, 4, 1),
            ),
        )
        assert rep_rel.effective_from == date(2026, 4, 1)

        rights_service.delete_draft_relation(app_engine, ctx, relation_id=ex_rel.id)

        # Category checklist upsert preserves id and advances DB updated_at.
        cat1 = rights_service.upsert_category_review(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            category="usage",
            body=CategoryReviewUpsertRequest(state="present", note="Initial"),
        )
        older_ts = datetime.now(UTC) - timedelta(minutes=2)
        with admin_engine.begin() as conn:
            conn.execute(
                update(CategoryReview)
                .where(CategoryReview.id == cat1.id)
                .values(updated_at=older_ts)
            )
        cat2 = rights_service.upsert_category_review(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            category="usage",
            body=CategoryReviewUpsertRequest(state="confirmed_absent", note="Updated"),
        )
        assert cat2.id == cat1.id
        assert cat2.state == "confirmed_absent"
        assert cat2.updated_at > older_ts
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t16_optimistic_locking_updated_at_and_concurrent_updates() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_id, user_id, ctx = _register_owner(app_engine, settings, "cas")
        org_ids.append(org_id)
        user_ids.append(user_id)
        agreement_id = _seed_agreement(app_engine, ctx, label="cas")
        doc_id = _seed_document_with_pages(
            admin_engine, org_id=org_id, agreement_id=agreement_id, user_id=user_id, label="cas"
        )

        created = rights_service.create_draft_term(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftTermCreateRequest(
                document_id=doc_id,
                term_key="cas-term",
                category="usage",
                payload=_usage_term(effect="grant"),
                evidence=[DraftEvidenceInput(document_id=doc_id, page_no=1, quote="Brand may use")],
            ),
        )
        older_ts = datetime.now(UTC) - timedelta(minutes=2)
        with admin_engine.begin() as conn:
            conn.execute(
                update(DraftTerm).where(DraftTerm.id == created.id).values(updated_at=older_ts)
            )

        # Omitting evidence preserves existing row; updated_at advances past backdated value.
        updated_v2 = rights_service.update_draft_term(
            app_engine,
            ctx,
            draft_term_id=created.id,
            body=DraftTermUpdateRequest(row_version=1, review_status="confirmed"),
        )
        assert updated_v2.row_version == 2
        assert updated_v2.updated_at > older_ts
        assert len(updated_v2.evidence) == 1
        assert updated_v2.evidence[0].id == created.evidence[0].id

        # Stale row_version raises 409 without deleting or replacing evidence.
        with pytest.raises(ProblemError) as stale_exc:
            rights_service.update_draft_term(
                app_engine,
                ctx,
                draft_term_id=created.id,
                body=DraftTermUpdateRequest(
                    row_version=1,
                    review_status="rejected",
                    evidence=[],
                ),
            )
        assert stale_exc.value.status_code == 409
        assert stale_exc.value.code == "row_version_conflict"
        listed = rights_service.list_draft_terms(app_engine, ctx, agreement_id=agreement_id)
        assert len(listed.items[0].evidence) == 1

        # Deterministic concurrent CAS updates using threading.Barrier(2).
        barrier = threading.Barrier(2)

        def _worker(status_value: str) -> str:
            barrier.wait(timeout=5.0)
            try:
                rights_service.update_draft_term(
                    app_engine,
                    ctx,
                    draft_term_id=created.id,
                    body=DraftTermUpdateRequest(
                        row_version=2,
                        review_status=status_value,  # type: ignore[arg-type]
                    ),
                )
                return "ok"
            except ProblemError as exc:
                if exc.status_code == 409 and exc.code == "row_version_conflict":
                    return "conflict"
                raise

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_worker, "edited")
            f2 = pool.submit(_worker, "rejected")
            outcomes = sorted([f1.result(timeout=10.0), f2.result(timeout=10.0)])

        assert outcomes == ["conflict", "ok"]
        final_list = rights_service.list_draft_terms(app_engine, ctx, agreement_id=agreement_id)
        assert final_list.items[0].row_version == 3
        with tenant_connect(app_engine, org_id=org_id, user_id=user_id) as conn:
            upd_events = (
                conn.execute(
                    select(AuditEvent.action).where(
                        AuditEvent.org_id == org_id,
                        AuditEvent.entity_id == created.id,
                        AuditEvent.action == AuditAction.DRAFT_TERM_UPDATED.value,
                    )
                )
                .scalars()
                .all()
            )
        # 1 from v1->v2 + 1 winning concurrent v2->v3.
        assert len(upd_events) == 2

        # Providing evidence replaces existing rows atomically.
        updated_v4 = rights_service.update_draft_term(
            app_engine,
            ctx,
            draft_term_id=created.id,
            body=DraftTermUpdateRequest(
                row_version=3,
                evidence=[
                    DraftEvidenceInput(
                        document_id=doc_id,
                        page_no=2,
                        quote="Scanned clause requiring manual entry.",
                    )
                ],
            ),
        )
        assert updated_v4.row_version == 4
        assert len(updated_v4.evidence) == 1
        assert updated_v4.evidence[0].page_no == 2
        assert updated_v4.evidence[0].quote_verified is False
        assert updated_v4.evidence[0].location_quality == "page_only"
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t16_audit_atomicity_rollback_and_pool_context_reset() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    pool_engine = create_engine(
        _app_url(),
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
    )
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_id, user_id, ctx = _register_owner(app_engine, settings, "aud")
        org_ids.append(org_id)
        user_ids.append(user_id)
        agreement_id = _seed_agreement(app_engine, ctx, label="aud")
        doc_id = _seed_document_with_pages(
            admin_engine, org_id=org_id, agreement_id=agreement_id, user_id=user_id, label="aud"
        )

        # Baseline valid records across all 5 audited actions.
        t1 = rights_service.create_draft_term(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftTermCreateRequest(
                document_id=doc_id,
                term_key="aud-t1",
                category="usage",
                payload=_usage_term(effect="grant"),
                evidence=[DraftEvidenceInput(document_id=doc_id, page_no=1, quote="Brand may use")],
            ),
        )
        t2 = rights_service.create_draft_term(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftTermCreateRequest(
                document_id=doc_id,
                term_key="aud-t2",
                category="usage",
                payload=_usage_term(effect="prohibition"),
            ),
        )
        rights_service.update_draft_term(
            app_engine,
            ctx,
            draft_term_id=t1.id,
            body=DraftTermUpdateRequest(row_version=1, review_status="confirmed"),
        )
        rel = rights_service.create_draft_relation(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftRelationCreateRequest(
                from_term_key=t2.term_key,
                to_term_key=t1.term_key,
                relation="exception_to",
            ),
        )
        rights_service.delete_draft_relation(app_engine, ctx, relation_id=rel.id)
        rights_service.upsert_category_review(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            category="usage",
            body=CategoryReviewUpsertRequest(state="present"),
        )

        with tenant_connect(app_engine, org_id=org_id, user_id=user_id) as conn:
            rows = conn.execute(
                select(AuditEvent.action, AuditEvent.entity_type).where(
                    AuditEvent.org_id == org_id,
                    AuditEvent.entity_type.in_(
                        [
                            AuditEntityType.DRAFT_TERM.value,
                            AuditEntityType.DRAFT_RELATION.value,
                            AuditEntityType.CATEGORY_REVIEW.value,
                        ]
                    ),
                )
            ).all()
        actions = {str(r[0]) for r in rows}
        assert actions == {
            AuditAction.DRAFT_TERM_CREATED.value,
            AuditAction.DRAFT_TERM_UPDATED.value,
            AuditAction.DRAFT_RELATION_CREATED.value,
            AuditAction.DRAFT_RELATION_DELETED.value,
            AuditAction.CATEGORY_REVIEW_UPDATED.value,
        }

        # Atomic rollback when audit write fails on each mutating service method.
        rel_keep = rights_service.create_draft_relation(
            app_engine,
            ctx,
            agreement_id=agreement_id,
            body=DraftRelationCreateRequest(
                from_term_key=t1.term_key,
                to_term_key=t2.term_key,
                relation="contradicts",
            ),
        )
        with patch("app.modules.audit.service.record_event", side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError, match="boom"):
                rights_service.create_draft_term(
                    app_engine,
                    ctx,
                    agreement_id=agreement_id,
                    body=DraftTermCreateRequest(
                        document_id=doc_id,
                        term_key="aud-rolled-back",
                        category="usage",
                        payload=_usage_term(effect="grant"),
                        evidence=[
                            DraftEvidenceInput(
                                document_id=doc_id,
                                page_no=1,
                                quote="Brand may use",
                            )
                        ],
                    ),
                )
            with pytest.raises(RuntimeError, match="boom"):
                rights_service.update_draft_term(
                    app_engine,
                    ctx,
                    draft_term_id=t1.id,
                    body=DraftTermUpdateRequest(row_version=2, review_status="rejected"),
                )
            with pytest.raises(RuntimeError, match="boom"):
                rights_service.create_draft_relation(
                    app_engine,
                    ctx,
                    agreement_id=agreement_id,
                    body=DraftRelationCreateRequest(
                        from_term_key=t2.term_key,
                        to_term_key=t1.term_key,
                        relation="replaces",
                    ),
                )
            with pytest.raises(RuntimeError, match="boom"):
                rights_service.delete_draft_relation(app_engine, ctx, relation_id=rel_keep.id)
            with pytest.raises(RuntimeError, match="boom"):
                rights_service.upsert_category_review(
                    app_engine,
                    ctx,
                    agreement_id=agreement_id,
                    category="editing",
                    body=CategoryReviewUpsertRequest(state="confirmed_absent"),
                )

        terms_after = rights_service.list_draft_terms(app_engine, ctx, agreement_id=agreement_id)
        assert sorted(t.term_key for t in terms_after.items) == ["aud-t1", "aud-t2"]
        t1_after = next(t for t in terms_after.items if t.id == t1.id)
        assert t1_after.row_version == 2
        assert t1_after.review_status == "confirmed"
        assert sum(len(t.evidence) for t in terms_after.items) == 1
        rels_after = rights_service.list_draft_relations(app_engine, ctx, agreement_id=agreement_id)
        assert [r.id for r in rels_after.items] == [rel_keep.id]
        cats_after = rights_service.list_category_reviews(
            app_engine, ctx, agreement_id=agreement_id
        )
        assert [c.category for c in cats_after.items] == ["usage"]

        # Pool-size-1 transaction-local tenant-context reset after commit, rollback, and exception.
        def _assert_reset(expected_pid: int) -> None:
            with pool_engine.connect() as conn:
                with conn.begin():
                    pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
                    assert pid == expected_pid
                    org_val = conn.execute(
                        text("SELECT current_setting('app.org_id', true)")
                    ).scalar_one()
                    user_val = conn.execute(
                        text("SELECT current_setting('app.user_id', true)")
                    ).scalar_one()
                    assert org_val in (None, "")
                    assert user_val in (None, "")
                    for tbl in _T16_TABLES:
                        visible = conn.execute(
                            text(f"SELECT COUNT(*) FROM public.{tbl}")
                        ).scalar_one()
                        assert visible == 0

        with tenant_begin(pool_engine, org_id=org_id, user_id=user_id) as conn:
            backend_pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
            assert conn.execute(select(DraftTerm.id)).all() != []
        _assert_reset(backend_pid)

        with pytest.raises(RuntimeError, match="rollback"):
            with tenant_begin(pool_engine, org_id=org_id, user_id=user_id) as conn:
                assert (
                    int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == backend_pid
                )
                raise RuntimeError("rollback")
        _assert_reset(backend_pid)

        with pytest.raises(RuntimeError, match="read-exc"):
            with tenant_connect(pool_engine, org_id=org_id, user_id=user_id) as conn:
                assert (
                    int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == backend_pid
                )
                raise RuntimeError("read-exc")
        _assert_reset(backend_pid)
    finally:
        pool_engine.dispose()
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()
