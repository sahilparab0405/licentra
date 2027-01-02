import ast
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import UniqueViolation
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.errors import PROBLEM_JSON_MEDIA_TYPE, ProblemError
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    hash_token,
)
from app.main import create_app
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.identity.permissions import Role
from app.modules.identity.repository import (
    ActiveSessionRecord,
    OrganizationRecord,
    UserMembershipRecord,
)
from app.modules.identity.service import ActiveOrgContext, AuthenticatedSession
from app.modules.rights import publish as publish_rules
from app.modules.rights import service
from app.modules.rights.repository import (
    CategoryReviewRecord,
    DraftEvidenceRecord,
    DraftRelationRecord,
    DraftTermRecord,
    LatestPublishedRightRow,
    PublishedTermRecord,
    RightsVersionRecord,
    TermEvidenceRecord,
)
from app.modules.rights.schemas import ALL_TERM_CATEGORIES, PublishRightsRequest

_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra"
_PROXY_SECRET = "test-proxy-shared-secret"
_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"
_ORIGIN = "https://licentra-8w3.pages.dev"
_NOW = datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC)


def _make_settings(*, demo: bool = False) -> Settings:
    return Settings(
        database_url=_DB_URL,  # type: ignore[arg-type]
        deployment_profile="demo" if demo else "full",
        app_origin=_ORIGIN,
        demo_enabled=demo,
        uploads_enabled=not demo,
        registration_enabled=not demo,
        ai_provider="fixture" if demo else "disabled",
        proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )


def _fake_engine() -> tuple[MagicMock, MagicMock]:
    engine = MagicMock(spec=Engine)
    conn = MagicMock(spec=Connection)
    tx = MagicMock()
    tx.is_active = True
    conn.begin.return_value = tx

    @contextmanager
    def _cm():  # type: ignore[no-untyped-def]
        yield conn

    engine.begin.side_effect = _cm
    engine.connect.side_effect = _cm
    return engine, conn


def _make_context(
    *,
    role: Role = Role.RIGHTS_REVIEWER,
    is_demo: bool = False,
) -> tuple[str, str, ActiveOrgContext, ActiveSessionRecord, UserMembershipRecord]:
    raw_token = "t" * 43
    tok_hash = hash_token(raw_token)
    csrf = generate_csrf_token(_SECRET_KEY, tok_hash)
    org = OrganizationRecord(
        id=uuid.uuid4(),
        name="Demo Org" if is_demo else "Acme",
        timezone="UTC",
        is_demo=is_demo,
        expires_at=_NOW + timedelta(hours=12) if is_demo else None,
    )
    sess = ActiveSessionRecord(
        session_id=uuid.uuid4(),
        token_hash=tok_hash,
        active_org_id=org.id,
        expires_at=_NOW + timedelta(hours=1),
        user_id=uuid.uuid4(),
        email="reviewer@example.com",
        display_name="Reviewer",
        is_active=True,
    )
    mem = UserMembershipRecord(
        membership_id=uuid.uuid4(),
        org_id=org.id,
        org_name=org.name,
        org_timezone=org.timezone,
        org_is_demo=is_demo,
        org_expires_at=org.expires_at,
        role=role.value,
        created_at=_NOW,
    )
    auth_sess = AuthenticatedSession(
        session_id=sess.session_id,
        token_hash=sess.token_hash,
        user_id=sess.user_id,
        email=sess.email,
        display_name=sess.display_name,
        active_org_id=sess.active_org_id,
        expires_at=sess.expires_at,
        csrf_token=csrf,
    )
    ctx = ActiveOrgContext(session=auth_sess, org=org, membership=mem, role=role)
    return raw_token, csrf, ctx, sess, mem


def _headers(
    *,
    origin: str | None = _ORIGIN,
    csrf: str | None = None,
    req_id: str | None = None,
) -> dict[str, str]:
    headers = {"X-Proxy-Secret": _PROXY_SECRET, "X-Client-IP": "198.51.100.10"}
    if origin is not None:
        headers["Origin"] = origin
    if csrf is not None:
        headers[CSRF_HEADER_NAME] = csrf
    if req_id is not None:
        headers["X-Request-ID"] = req_id
    return headers


def _usage_payload(effect: str = "grant") -> dict[str, Any]:
    return {
        "category": "usage",
        "effect": effect,
        "scope": {
            "usage_types": {"state": "stated", "values": ["organic"]},
            "channels": {"state": "stated", "values": ["instagram"]},
        },
        "territory": {"state": "stated", "mode": "include", "codes": ["IN"]},
        "start": {"kind": "fixed", "on_date": "2027-01-01"},
        "end": {"kind": "perpetual"},
    }


def _ownership_payload() -> dict[str, Any]:
    return {
        "category": "ownership",
        "kind": "unclear",
        "details": {"state": "unstated", "note": None, "value": None},
    }


def _all_absent_reviews() -> list[publish_rules.CategoryReviewSnapshot]:
    return [
        publish_rules.CategoryReviewSnapshot(category=c, state="confirmed_absent")
        for c in ALL_TERM_CATEGORIES
    ]


def _all_absent_review_records(
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    user_id: uuid.UUID,
) -> list[CategoryReviewRecord]:
    return [
        CategoryReviewRecord(
            id=uuid.uuid4(),
            org_id=org_id,
            agreement_id=agreement_id,
            category=c,
            state="confirmed_absent",
            note=None,
            reviewed_by=user_id,
            created_at=_NOW,
            updated_at=_NOW,
            created_by=user_id,
        )
        for c in ALL_TERM_CATEGORIES
    ]


def _verified_evidence(
    doc_id: uuid.UUID, *, exact: bool = True
) -> publish_rules.DraftEvidenceSnapshot:
    return publish_rules.DraftEvidenceSnapshot(
        document_id=doc_id,
        page_no=1,
        block_ids=["p1-b01"],
        quote="Organic Instagram posts permitted",
        quote_verified=True,
        regions=[{"page": 1, "rects": [{"x0": 0.1, "y0": 0.2, "x1": 0.8, "y1": 0.3}]}]
        if exact
        else [],
        location_quality="exact" if exact else "page_only",
        geometry_version="1.0",
    )


def _draft_term_snap(
    doc_id: uuid.UUID,
    *,
    term_key: str = "usage-grant-1",
    category: str = "usage",
    payload: dict[str, Any] | None = None,
    review_status: str = "confirmed",
    flags: list[Any] | None = None,
) -> publish_rules.DraftTermSnapshot:
    return publish_rules.DraftTermSnapshot(
        id=uuid.uuid4(),
        document_id=doc_id,
        term_key=term_key,
        category=category,
        schema_version="1.0",
        payload=payload if payload is not None else _usage_payload(),
        review_status=review_status,
        flags=flags if flags is not None else [],
    )


def _draft_term_rec(
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    doc_id: uuid.UUID,
    *,
    term_key: str = "usage-grant-1",
    category: str = "usage",
    payload: dict[str, Any] | None = None,
    review_status: str = "confirmed",
    row_version: int = 1,
    flags: list[Any] | None = None,
) -> DraftTermRecord:
    return DraftTermRecord(
        id=uuid.uuid4(),
        org_id=org_id,
        agreement_id=agreement_id,
        document_id=doc_id,
        run_id=None,
        term_key=term_key,
        category=category,
        schema_version="1.0",
        payload=payload if payload is not None else _usage_payload(),
        review_status=review_status,
        flags=flags if flags is not None else [],
        reviewed_by=uuid.uuid4(),
        row_version=row_version,
        created_at=_NOW,
        updated_at=_NOW,
        created_by=uuid.uuid4(),
    )


def _draft_ev_rec(
    org_id: uuid.UUID,
    term_id: uuid.UUID,
    doc_id: uuid.UUID,
    *,
    quote_verified: bool = True,
    location_quality: str = "exact",
) -> DraftEvidenceRecord:
    return DraftEvidenceRecord(
        id=uuid.uuid4(),
        org_id=org_id,
        draft_term_id=term_id,
        document_id=doc_id,
        page_no=1,
        block_ids=["p1-b01"],
        quote="Organic Instagram posts permitted",
        quote_verified=quote_verified,
        regions=[{"page": 1, "rects": [{"x0": 0.1, "y0": 0.2, "x1": 0.8, "y1": 0.3}]}]
        if location_quality == "exact"
        else [],
        location_quality=location_quality,
        geometry_version="1.0",
        created_at=_NOW,
        created_by=uuid.uuid4(),
    )


def _error_codes(result: Any) -> set[str]:
    assert not isinstance(result, publish_rules.PublicationPlan)
    return {e.code for e in result}


def test_publish_module_is_pure() -> None:
    path = Path(__file__).resolve().parents[1] / "app" / "modules" / "rights" / "publish.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    forbidden_roots = {
        "sqlalchemy",
        "psycopg",
        "httpx",
        "urllib",
        "socket",
        "os",
        "pathlib",
        "time",
        "subprocess",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_roots
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert node.module.split(".")[0] not in forbidden_roots


def test_publish_all_confirmed_absent_with_zero_terms_succeeds() -> None:
    plan = publish_rules.build_publication_plan(
        draft_terms=[],
        evidence_by_term={},
        draft_relations=[],
        category_reviews=_all_absent_reviews(),
    )
    assert isinstance(plan, publish_rules.PublicationPlan)
    assert plan.terms == ()
    assert plan.relations == ()
    assert plan.reviewed_document_ids == ()
    assert len(plan.category_states) == 7
    assert all(state == "confirmed_absent" for state in plan.category_states.values())


def test_publish_happy_path_excludes_rejected_preserves_unclear_and_hashes_deterministically() -> (
    None
):
    doc1 = uuid.uuid4()
    doc2 = uuid.uuid4()
    t_grant = _draft_term_snap(doc1, term_key="z-grant", review_status="edited")
    t_prohibit = _draft_term_snap(
        doc2,
        term_key="a-prohibit",
        payload=_usage_payload("prohibition"),
        review_status="confirmed",
    )
    t_rejected = _draft_term_snap(
        uuid.uuid4(),
        term_key="r-rejected",
        category="ownership",
        payload=_ownership_payload(),
        review_status="rejected",
    )
    reviews = [
        publish_rules.CategoryReviewSnapshot(
            category=c,
            state="present"
            if c == "usage"
            else ("unclear" if c == "ownership" else "confirmed_absent"),
        )
        for c in ALL_TERM_CATEGORIES
    ]
    plan = publish_rules.build_publication_plan(
        draft_terms=[t_grant, t_prohibit, t_rejected],
        evidence_by_term={
            t_grant.id: [_verified_evidence(doc1, exact=True)],
            t_prohibit.id: [_verified_evidence(doc2, exact=False)],
        },
        draft_relations=[
            publish_rules.DraftRelationSnapshot(
                from_term_key="z-grant",
                to_term_key="a-prohibit",
                relation="contradicts",
                effective_from=None,
            ),
        ],
        category_reviews=reviews,
    )
    assert isinstance(plan, publish_rules.PublicationPlan)
    assert [t.term_key for t in plan.terms] == ["a-prohibit", "z-grant"]
    assert plan.category_states["ownership"] == "unclear"
    assert plan.reviewed_document_ids == tuple(sorted([str(doc1), str(doc2)]))
    # Symmetric contradicts canonicalized lexicographically by term_key.
    assert plan.relations[0].from_term_key == "a-prohibit"
    assert plan.relations[0].to_term_key == "z-grant"
    # Deterministic SHA-256 independent of input dict key insertion order.
    p1 = {"b": 2, "a": {"y": 1, "x": 2}}
    p2 = {"a": {"x": 2, "y": 1}, "b": 2}
    assert publish_rules.compute_payload_hash(p1) == publish_rules.compute_payload_hash(p2)
    assert len(plan.terms[0].payload_hash) == 64


def test_publish_gates_cover_every_blueprint_rule() -> None:
    doc = uuid.uuid4()

    # 1. Proposed term + missing category review + present without terms + absent with terms.
    t_prop = _draft_term_snap(doc, review_status="proposed")
    errs = publish_rules.build_publication_plan(
        draft_terms=[t_prop],
        evidence_by_term={},
        draft_relations=[],
        category_reviews=[
            publish_rules.CategoryReviewSnapshot(category="editing", state="present"),
            publish_rules.CategoryReviewSnapshot(category="usage", state="confirmed_absent"),
        ],
    )
    codes = _error_codes(errs)
    assert "term_not_decided" in codes
    assert "category_review_missing" in codes
    assert "present_category_without_terms" in codes
    assert "absent_category_has_terms" in codes
    assert "missing_verified_evidence" in codes

    # 2. Unverified / needs_manual evidence cannot bypass strict verified gate.
    t_manual = _draft_term_snap(doc)
    manual_ev = publish_rules.DraftEvidenceSnapshot(
        document_id=doc,
        page_no=1,
        block_ids=[],
        quote="Scanned quote",
        quote_verified=False,
        regions=[],
        location_quality="page_only",
        geometry_version=None,
    )
    reviews_usage = [
        publish_rules.CategoryReviewSnapshot(
            category=c,
            state="present" if c == "usage" else "confirmed_absent",
        )
        for c in ALL_TERM_CATEGORIES
    ]
    assert "missing_verified_evidence" in _error_codes(
        publish_rules.build_publication_plan(
            draft_terms=[t_manual],
            evidence_by_term={t_manual.id: [manual_ev]},
            draft_relations=[],
            category_reviews=reviews_usage,
        )
    )

    # 3. Structured possible_contradiction blocks until resolved=True.
    t_flag = _draft_term_snap(
        doc,
        flags=[{"type": "possible_contradiction", "resolved": False}],
    )
    assert "unresolved_contradiction" in _error_codes(
        publish_rules.build_publication_plan(
            draft_terms=[t_flag],
            evidence_by_term={t_flag.id: [_verified_evidence(doc)]},
            draft_relations=[],
            category_reviews=reviews_usage,
        )
    )
    t_flag_ok = _draft_term_snap(
        doc,
        flags=[{"type": "possible_contradiction", "resolved": True}],
    )
    assert isinstance(
        publish_rules.build_publication_plan(
            draft_terms=[t_flag_ok],
            evidence_by_term={t_flag_ok.id: [_verified_evidence(doc)]},
            draft_relations=[],
            category_reviews=reviews_usage,
        ),
        publish_rules.PublicationPlan,
    )
    t_bad_flag = _draft_term_snap(doc, flags=["freeform text"])
    assert "invalid_term_flag" in _error_codes(
        publish_rules.build_publication_plan(
            draft_terms=[t_bad_flag],
            evidence_by_term={t_bad_flag.id: [_verified_evidence(doc)]},
            draft_relations=[],
            category_reviews=reviews_usage,
        )
    )

    # 4. Payload mismatch / invalid schema / invalid exact evidence geometry.
    t_mismatch = _draft_term_snap(doc, category="ownership", payload=_usage_payload())
    assert "category_mismatch" in _error_codes(
        publish_rules.build_publication_plan(
            draft_terms=[t_mismatch],
            evidence_by_term={t_mismatch.id: [_verified_evidence(doc)]},
            draft_relations=[],
            category_reviews=reviews_usage,
        )
    )
    t_bad_payload = _draft_term_snap(doc, payload={"category": "usage", "bad": True})
    assert "invalid_term_payload" in _error_codes(
        publish_rules.build_publication_plan(
            draft_terms=[t_bad_payload],
            evidence_by_term={t_bad_payload.id: [_verified_evidence(doc)]},
            draft_relations=[],
            category_reviews=reviews_usage,
        )
    )
    bad_exact = publish_rules.DraftEvidenceSnapshot(
        document_id=doc,
        page_no=1,
        block_ids=[],
        quote="Exact quote",
        quote_verified=True,
        regions=[{"page": 1, "rects": [{"x0": 0.9, "y0": 0.2, "x1": 0.5, "y1": 0.3}]}],
        location_quality="exact",
        geometry_version="1.0",
    )
    assert "invalid_evidence" in _error_codes(
        publish_rules.build_publication_plan(
            draft_terms=[t_manual],
            evidence_by_term={t_manual.id: [bad_exact]},
            draft_relations=[],
            category_reviews=reviews_usage,
        )
    )


def test_publish_relation_gates_rejected_reversed_dupes_and_cycles() -> None:
    doc = uuid.uuid4()
    t1 = _draft_term_snap(doc, term_key="a", payload=_usage_payload("grant"))
    t2 = _draft_term_snap(doc, term_key="b", payload=_usage_payload("grant"))
    t3 = _draft_term_snap(doc, term_key="c", payload=_usage_payload("prohibition"))
    t_rej = _draft_term_snap(doc, term_key="r", review_status="rejected")
    reviews = [
        publish_rules.CategoryReviewSnapshot(
            category=c,
            state="present" if c == "usage" else "confirmed_absent",
        )
        for c in ALL_TERM_CATEGORIES
    ]
    evs = {t.id: [_verified_evidence(doc)] for t in (t1, t2, t3)}

    codes = _error_codes(
        publish_rules.build_publication_plan(
            draft_terms=[t1, t2, t3, t_rej],
            evidence_by_term=evs,
            draft_relations=[
                publish_rules.DraftRelationSnapshot("a", "r", "replaces", None),
                publish_rules.DraftRelationSnapshot("a", "a", "replaces", None),
                publish_rules.DraftRelationSnapshot("a", "b", "contradicts", date(2027, 2, 1)),
                publish_rules.DraftRelationSnapshot("b", "a", "contradicts", None),
                publish_rules.DraftRelationSnapshot("a", "b", "exception_to", None),
            ],
            category_reviews=reviews,
        )
    )
    assert "invalid_relation_endpoint" in codes
    assert "self_loop_relation" in codes
    assert "invalid_effective_from" in codes
    assert "duplicate_relation" in codes
    assert "invalid_relation_endpoints" in codes

    # Note: invalid_term_payload must NOT be present; payloads are valid.
    assert "invalid_term_payload" not in codes

    # 3-node cycle must be rejected.
    cycle_codes = _error_codes(
        publish_rules.build_publication_plan(
            draft_terms=[t1, t2, t3],
            evidence_by_term=evs,
            draft_relations=[
                publish_rules.DraftRelationSnapshot("a", "b", "replaces", None),
                publish_rules.DraftRelationSnapshot("b", "c", "replaces", None),
                publish_rules.DraftRelationSnapshot("c", "a", "replaces", None),
            ],
            category_reviews=reviews,
        )
    )
    assert cycle_codes == {"relation_cycle"}


def test_publish_service_lock_order_expected_versions_and_audit() -> None:
    engine, conn = _fake_engine()
    _tok, _csrf, ctx, _sess, _mem = _make_context(role=Role.RIGHTS_REVIEWER)
    agr_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    t1 = _draft_term_rec(ctx.org.id, agr_id, doc_id, term_key="grant-1", row_version=2)
    t_rej = _draft_term_rec(
        ctx.org.id,
        agr_id,
        doc_id,
        term_key="rej-1",
        review_status="rejected",
        row_version=3,
    )
    ev1 = _draft_ev_rec(ctx.org.id, t1.id, doc_id)
    reviews = [
        CategoryReviewRecord(
            id=uuid.uuid4(),
            org_id=ctx.org.id,
            agreement_id=agr_id,
            category=c,
            state="present" if c == "usage" else "confirmed_absent",
            note=None,
            reviewed_by=ctx.session.user_id,
            created_at=_NOW,
            updated_at=_NOW,
            created_by=ctx.session.user_id,
        )
        for c in ALL_TERM_CATEGORIES
    ]
    call_order: list[str] = []

    def _lock_org(*_args: Any, **_kwargs: Any) -> tuple[OrganizationRecord, Role]:
        call_order.append("org")
        return ctx.org, Role.RIGHTS_REVIEWER

    def _lock_agr(*_args: Any, **_kwargs: Any) -> None:
        call_order.append("agr")

    def _list_terms(*_args: Any, for_update: bool = False, **_kwargs: Any) -> list[DraftTermRecord]:
        assert for_update is True
        call_order.append("terms")
        return [t1, t_rej]

    def _list_ev(
        *_args: Any, for_update: bool = False, **_kwargs: Any
    ) -> list[DraftEvidenceRecord]:
        assert for_update is True
        call_order.append("evidence")
        return [ev1]

    def _list_rel(
        *_args: Any, for_update: bool = False, **_kwargs: Any
    ) -> list[DraftRelationRecord]:
        assert for_update is False
        call_order.append("relations")
        return []

    def _list_rev(
        *_args: Any, for_update: bool = False, **_kwargs: Any
    ) -> list[CategoryReviewRecord]:
        assert for_update is True
        call_order.append("reviews")
        return reviews

    def _insert_rv(_conn: Any, **kwargs: Any) -> RightsVersionRecord:
        return RightsVersionRecord(
            id=kwargs["rights_version_id"],
            org_id=kwargs["org_id"],
            agreement_id=kwargs["agreement_id"],
            version_no=kwargs["version_no"],
            category_states=kwargs["category_states"],
            reviewed_document_ids=list(kwargs["reviewed_document_ids"]),
            terminated_effective_on=kwargs["terminated_effective_on"],
            published_by=kwargs["published_by"],
            published_at=_NOW,
            created_at=_NOW,
            created_by=kwargs["created_by"],
        )

    def _insert_terms(_conn: Any, *, rows: list[dict[str, Any]]) -> list[PublishedTermRecord]:
        return [
            PublishedTermRecord(
                id=r["id"],
                org_id=r["org_id"],
                rights_version_id=r["rights_version_id"],
                term_key=r["term_key"],
                category=r["category"],
                payload=r["payload"],
                payload_hash=r["payload_hash"],
                schema_version=r["schema_version"],
                source_document_id=r["source_document_id"],
                created_at=_NOW,
                created_by=r["created_by"],
            )
            for r in rows
        ]

    def _insert_ev(_conn: Any, *, rows: list[dict[str, Any]]) -> list[TermEvidenceRecord]:
        return [
            TermEvidenceRecord(
                id=r["id"],
                org_id=r["org_id"],
                term_id=r["term_id"],
                document_id=r["document_id"],
                page_no=r["page_no"],
                block_ids=r["block_ids"],
                quote=r["quote"],
                quote_verified=r["quote_verified"],
                regions=r["regions"],
                location_quality=r["location_quality"],
                geometry_version=r["geometry_version"],
                created_at=_NOW,
                created_by=r["created_by"],
            )
            for r in rows
        ]

    with (
        patch("app.modules.identity.service.lock_org_and_authorize", side_effect=_lock_org),
        patch("app.modules.agreements.service.lock_agreement_for_publish", side_effect=_lock_agr),
        patch("app.modules.agreements.service.ensure_document_in_agreement") as mock_doc,
        patch("app.modules.rights.repository.list_draft_terms", side_effect=_list_terms),
        patch("app.modules.rights.repository.list_draft_evidence_for_terms", side_effect=_list_ev),
        patch("app.modules.rights.repository.list_draft_relations", side_effect=_list_rel),
        patch("app.modules.rights.repository.list_category_reviews", side_effect=_list_rev),
        patch("app.modules.rights.repository.get_next_rights_version_no", return_value=2),
        patch("app.modules.rights.repository.insert_rights_version", side_effect=_insert_rv),
        patch("app.modules.rights.repository.insert_published_terms", side_effect=_insert_terms),
        patch("app.modules.rights.repository.insert_term_evidence_rows", side_effect=_insert_ev),
        patch("app.modules.rights.repository.insert_term_relations", return_value=[]),
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        resp = service.publish_rights_version(
            engine,
            ctx,
            agreement_id=agr_id,
            body=PublishRightsRequest(
                terminated_effective_on=date(2028, 1, 1),
                expected_term_versions={t1.id: 2, t_rej.id: 3},
            ),
            raw_request_id="req-pub-1",
        )

    assert call_order == ["org", "agr", "terms", "evidence", "relations", "reviews"]
    mock_doc.assert_called_once_with(
        conn,
        org_id=ctx.org.id,
        agreement_id=agr_id,
        document_id=doc_id,
    )
    assert resp.version_no == 2
    assert len(resp.terms) == 1
    assert resp.terminated_effective_on == date(2028, 1, 1)
    assert mock_audit.call_args.args == (conn,)
    assert mock_audit.call_args.kwargs["action"] == AuditAction.RIGHTS_VERSION_PUBLISHED
    assert mock_audit.call_args.kwargs["entity_type"] == AuditEntityType.RIGHTS_VERSION
    assert mock_audit.call_args.kwargs["request_id"] == "req-pub-1"


@pytest.mark.parametrize(
    "case",
    [
        "changed_active",
        "changed_rejected",
        "added_term",
        "deleted_term",
        "foreign_term_id",
        "empty_map_with_terms",
    ],
)
def test_expected_term_versions_exact_set_conflicts(case: str) -> None:
    engine, _conn = _fake_engine()
    _tok, _csrf, ctx, _sess, _mem = _make_context(role=Role.OWNER)
    agr_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    t1 = _draft_term_rec(ctx.org.id, agr_id, doc_id, row_version=2)
    t_rej = _draft_term_rec(
        ctx.org.id, agr_id, doc_id, term_key="r", review_status="rejected", row_version=4
    )

    expected_map: dict[uuid.UUID, int]
    if case == "changed_active":
        expected_map = {t1.id: 1, t_rej.id: 4}
    elif case == "changed_rejected":
        expected_map = {t1.id: 2, t_rej.id: 3}
    elif case == "added_term":
        expected_map = {t1.id: 2}
    elif case == "deleted_term":
        expected_map = {t1.id: 2, t_rej.id: 4, uuid.uuid4(): 1}
    elif case == "foreign_term_id":
        expected_map = {t1.id: 2, uuid.uuid4(): 4}
    else:
        expected_map = {}

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch("app.modules.agreements.service.lock_agreement_for_publish"),
        patch("app.modules.rights.repository.list_draft_terms", return_value=[t1, t_rej]),
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        with pytest.raises(ProblemError) as exc_info:
            service.publish_rights_version(
                engine,
                ctx,
                agreement_id=agr_id,
                body=PublishRightsRequest(expected_term_versions=expected_map),
            )
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "row_version_conflict"
    assert exc_info.value.title == "Draft terms changed concurrently; reload and retry"
    mock_audit.assert_not_called()


def test_expected_term_versions_empty_map_allows_zero_terms() -> None:
    engine, _conn = _fake_engine()
    _tok, _csrf, ctx, _sess, _mem = _make_context(role=Role.OWNER)
    agr_id = uuid.uuid4()
    rv = RightsVersionRecord(
        id=uuid.uuid4(),
        org_id=ctx.org.id,
        agreement_id=agr_id,
        version_no=1,
        category_states={c: "confirmed_absent" for c in ALL_TERM_CATEGORIES},
        reviewed_document_ids=[],
        terminated_effective_on=None,
        published_by=ctx.session.user_id,
        published_at=_NOW,
        created_at=_NOW,
        created_by=ctx.session.user_id,
    )
    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch("app.modules.agreements.service.lock_agreement_for_publish"),
        patch("app.modules.rights.repository.list_draft_terms", return_value=[]),
        patch("app.modules.rights.repository.list_draft_evidence_for_terms", return_value=[]),
        patch("app.modules.rights.repository.list_draft_relations", return_value=[]),
        patch(
            "app.modules.rights.repository.list_category_reviews",
            return_value=_all_absent_review_records(ctx.org.id, agr_id, ctx.session.user_id),
        ),
        patch("app.modules.rights.repository.get_next_rights_version_no", return_value=1),
        patch("app.modules.rights.repository.insert_rights_version", return_value=rv),
        patch("app.modules.rights.repository.insert_published_terms", return_value=[]),
        patch("app.modules.rights.repository.insert_term_evidence_rows", return_value=[]),
        patch("app.modules.rights.repository.insert_term_relations", return_value=[]),
        patch("app.modules.audit.service.record_event"),
    ):
        res = service.publish_rights_version(
            engine,
            ctx,
            agreement_id=agr_id,
            body=PublishRightsRequest(expected_term_versions={}),
        )
    assert res.version_no == 1
    assert res.terms == []


def test_duplicate_version_unique_violation_maps_to_409() -> None:
    engine, _conn = _fake_engine()
    _tok, _csrf, ctx, _sess, _mem = _make_context(role=Role.OWNER)
    agr_id = uuid.uuid4()

    class _Diag:
        constraint_name = "uq_rights_versions_org_agreement_version"

    class _FakeUniqueViolation(UniqueViolation):
        @property
        def diag(self) -> Any:
            return _Diag()

    err = IntegrityError("INSERT", {}, _FakeUniqueViolation("duplicate key"))

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch("app.modules.agreements.service.lock_agreement_for_publish"),
        patch("app.modules.rights.repository.list_draft_terms", return_value=[]),
        patch("app.modules.rights.repository.list_draft_evidence_for_terms", return_value=[]),
        patch("app.modules.rights.repository.list_draft_relations", return_value=[]),
        patch(
            "app.modules.rights.repository.list_category_reviews",
            return_value=_all_absent_review_records(ctx.org.id, agr_id, ctx.session.user_id),
        ),
        patch("app.modules.rights.repository.get_next_rights_version_no", return_value=1),
        patch("app.modules.rights.repository.insert_rights_version", side_effect=err),
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        with pytest.raises(ProblemError) as exc_info:
            service.publish_rights_version(
                engine, ctx, agreement_id=agr_id, body=PublishRightsRequest()
            )
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "duplicate_version"
    mock_audit.assert_not_called()


def test_list_published_rights_preserves_unclear_and_rejects_missing_state() -> None:
    engine, _conn = _fake_engine()
    _tok, _csrf, ctx, _sess, _mem = _make_context(role=Role.VIEWER)
    agr_id = uuid.uuid4()
    rv_id = uuid.uuid4()
    term = PublishedTermRecord(
        id=uuid.uuid4(),
        org_id=ctx.org.id,
        rights_version_id=rv_id,
        term_key="own-1",
        category="ownership",
        payload=_ownership_payload(),
        payload_hash="a" * 64,
        schema_version="1.0",
        source_document_id=uuid.uuid4(),
        created_at=_NOW,
        created_by=ctx.session.user_id,
    )
    unclear_row = LatestPublishedRightRow(
        term=term,
        agreement_id=agr_id,
        version_no=1,
        category_states={"ownership": "unclear"},
        terminated_effective_on=None,
        published_at=_NOW,
    )
    with (
        patch(
            "app.modules.rights.repository.list_latest_published_rights", return_value=[unclear_row]
        ),
        patch("app.modules.rights.repository.list_term_evidence_for_terms", return_value=[]),
    ):
        page = service.list_published_rights(engine, ctx)
    assert page.items[0].category_state == "unclear"

    corrupt_row = LatestPublishedRightRow(
        term=term,
        agreement_id=agr_id,
        version_no=1,
        category_states={},
        terminated_effective_on=None,
        published_at=_NOW,
    )
    with (
        patch(
            "app.modules.rights.repository.list_latest_published_rights", return_value=[corrupt_row]
        ),
        patch("app.modules.rights.repository.list_term_evidence_for_terms", return_value=[]),
    ):
        with pytest.raises(ProblemError) as exc_info:
            service.list_published_rights(engine, ctx)
    assert exc_info.value.status_code == 500
    assert exc_info.value.code == "corrupt_rights_version"


@pytest.mark.parametrize(
    ("role", "is_demo", "expected_status"),
    [
        (Role.OWNER, False, 201),
        (Role.RIGHTS_REVIEWER, False, 201),
        (Role.OWNER, True, 201),
        (Role.RIGHTS_REVIEWER, True, 201),
        (Role.ADMIN, False, 403),
        (Role.MANAGER, False, 403),
        (Role.VIEWER, False, 403),
    ],
)
def test_publish_route_rbac_matrix(role: Role, is_demo: bool, expected_status: int) -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, ctx, sess, mem = _make_context(role=role, is_demo=is_demo)
    agr_id = uuid.uuid4()
    rv = RightsVersionRecord(
        id=uuid.uuid4(),
        org_id=ctx.org.id,
        agreement_id=agr_id,
        version_no=1,
        category_states={c: "confirmed_absent" for c in ALL_TERM_CATEGORIES},
        reviewed_document_ids=[],
        terminated_effective_on=None,
        published_by=ctx.session.user_id,
        published_at=_NOW,
        created_at=_NOW,
        created_by=ctx.session.user_id,
    )
    app = create_app(
        settings=_make_settings(demo=is_demo), engine=engine, startup_check=lambda _: None
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash", return_value=sess
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.modules.identity.service.lock_org_and_authorize", return_value=(ctx.org, role)),
        patch("app.modules.agreements.service.lock_agreement_for_publish"),
        patch("app.modules.rights.repository.list_draft_terms", return_value=[]),
        patch("app.modules.rights.repository.list_draft_evidence_for_terms", return_value=[]),
        patch("app.modules.rights.repository.list_draft_relations", return_value=[]),
        patch(
            "app.modules.rights.repository.list_category_reviews",
            return_value=_all_absent_review_records(ctx.org.id, agr_id, ctx.session.user_id),
        ),
        patch("app.modules.rights.repository.get_next_rights_version_no", return_value=1),
        patch("app.modules.rights.repository.insert_rights_version", return_value=rv),
        patch("app.modules.rights.repository.insert_published_terms", return_value=[]),
        patch("app.modules.rights.repository.insert_term_evidence_rows", return_value=[]),
        patch("app.modules.rights.repository.insert_term_relations", return_value=[]),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        resp = client.post(
            f"/api/v1/agreements/{agr_id}/publish",
            json={},
            headers=_headers(csrf=csrf),
        )
    assert resp.status_code == expected_status
    if expected_status == 201:
        assert resp.json()["version_no"] == 1
        assert mock_audit.call_args.kwargs["action"] == AuditAction.RIGHTS_VERSION_PUBLISHED
    else:
        assert resp.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
        assert resp.json()["code"] == "forbidden"
        mock_audit.assert_not_called()


def test_publish_route_validates_strict_versions_csrf_origin_and_no_mutation_routes() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, _ctx, sess, mem = _make_context(role=Role.OWNER)
    app = create_app(settings=_make_settings(), engine=engine, startup_check=lambda _: None)

    rights_paths = {
        path: sorted(methods.keys())
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/v1/rights")
    }
    assert rights_paths == {"/api/v1/rights": ["get"]}

    agr_id = uuid.uuid4()
    term_id = str(uuid.uuid4())
    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash", return_value=sess
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        for bad_val in (0, -1, True, 1.5, "1"):
            r = client.post(
                f"/api/v1/agreements/{agr_id}/publish",
                json={"expected_term_versions": {term_id: bad_val}},
                headers=_headers(csrf=csrf),
            )
            assert r.status_code == 422, f"Expected 422 for {bad_val!r}, got {r.status_code}"

        bad_origin = client.post(
            f"/api/v1/agreements/{agr_id}/publish",
            json={},
            headers=_headers(origin="https://evil.example", csrf=csrf),
        )
        assert bad_origin.status_code == 403 and bad_origin.json()["code"] == "origin_not_allowed"

        bad_csrf = client.post(
            f"/api/v1/agreements/{agr_id}/publish",
            json={},
            headers=_headers(csrf="wrong"),
        )
        assert bad_csrf.status_code == 403 and bad_csrf.json()["code"] == "csrf_invalid"

        # Structured 422 errors[] returned on publish gate failure.
        with (
            patch(
                "app.modules.identity.service.lock_org_and_authorize",
                return_value=(_ctx.org, Role.OWNER),
            ),
            patch("app.modules.agreements.service.lock_agreement_for_publish"),
            patch("app.modules.rights.repository.list_draft_terms", return_value=[]),
            patch("app.modules.rights.repository.list_draft_evidence_for_terms", return_value=[]),
            patch("app.modules.rights.repository.list_draft_relations", return_value=[]),
            patch("app.modules.rights.repository.list_category_reviews", return_value=[]),
        ):
            gate_fail = client.post(
                f"/api/v1/agreements/{agr_id}/publish",
                json={},
                headers=_headers(csrf=csrf),
            )
        assert gate_fail.status_code == 422
        body = gate_fail.json()
        assert body["code"] == "publish_validation_failed"
        assert len(body["errors"]) == 7
        assert all(e["code"] == "category_review_missing" for e in body["errors"])

        # Cross-tenant 404 on versions read.
        with patch(
            "app.modules.agreements.service.ensure_agreement_exists",
            side_effect=ProblemError(
                status_code=404,
                code="agreement_not_found",
                title="Agreement not found",
            ),
        ):
            not_found = client.get(
                f"/api/v1/agreements/{uuid.uuid4()}/versions",
                headers=_headers(),
            )
        assert not_found.status_code == 404
        assert not_found.json()["code"] == "agreement_not_found"
