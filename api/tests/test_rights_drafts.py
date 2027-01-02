"""Unit and route tests for T16-B draft rights, relations, checklists, RBAC, and audit."""

import ast
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from psycopg.errors import UniqueViolation
from sqlalchemy import Connection, Engine
from sqlalchemy.dialects import postgresql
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
from app.modules.agreements.service import PageEvidenceContext
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.identity.permissions import Role
from app.modules.identity.repository import (
    ActiveSessionRecord,
    OrganizationRecord,
    UserMembershipRecord,
)
from app.modules.rights import repository as rights_repo
from app.modules.rights.repository import (
    CategoryReviewRecord,
    DraftEvidenceRecord,
    DraftRelationRecord,
    DraftTermRecord,
)
from app.modules.rights.schemas import ALL_TERM_CATEGORIES, TermCategory
from app.rights_engine.types import TERM_ADAPTER

_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra"
_PROXY_SECRET = "test-proxy-shared-secret"
_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"
_ORIGIN = "https://licentra-8w3.pages.dev"


def _make_settings(*, is_demo: bool = False) -> Settings:
    if is_demo:
        return Settings(
            database_url=_DB_URL,  # type: ignore[arg-type]
            deployment_profile="demo",
            app_origin=_ORIGIN,
            demo_enabled=True,
            uploads_enabled=False,
            registration_enabled=False,
            ai_provider="fixture",
            proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
            secret_key=_SECRET_KEY,  # type: ignore[arg-type]
        )
    return Settings(
        database_url=_DB_URL,  # type: ignore[arg-type]
        deployment_profile="full",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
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


def _session_fixtures(
    *,
    role: Role = Role.RIGHTS_REVIEWER,
    is_demo: bool = False,
) -> tuple[str, str, ActiveSessionRecord, OrganizationRecord, UserMembershipRecord]:
    raw_token = "t" * 43
    tok_hash = hash_token(raw_token)
    csrf = generate_csrf_token(_SECRET_KEY, tok_hash)
    now = datetime.now(UTC)
    org = OrganizationRecord(
        id=uuid.uuid4(),
        name="Acme",
        timezone="UTC",
        is_demo=is_demo,
        expires_at=None,
    )
    sess = ActiveSessionRecord(
        session_id=uuid.uuid4(),
        token_hash=tok_hash,
        active_org_id=org.id,
        expires_at=now + timedelta(hours=1),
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
        org_is_demo=org.is_demo,
        org_expires_at=org.expires_at,
        role=role.value,
        created_at=now,
    )
    return raw_token, csrf, sess, org, mem


def _client_for(
    engine: Engine,
    raw_token: str,
    csrf: str,
    *,
    is_demo: bool = False,
) -> TestClient:
    app = create_app(
        settings=_make_settings(is_demo=is_demo),
        engine=engine,
        startup_check=lambda _eng: None,
    )
    app.state.engine = engine
    client = TestClient(app, base_url=_ORIGIN)
    client.cookies.set(SESSION_COOKIE_NAME, raw_token)
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    return client


def _sample_payload(category: TermCategory, *, effect: str | None = None) -> dict[str, Any]:
    if category == "usage":
        return {
            "category": "usage",
            "effect": effect or "grant",
            "scope": {
                "usage_types": {"state": "stated", "values": ["organic"]},
                "channels": {"state": "stated", "values": ["instagram"]},
            },
            "territory": {"state": "stated", "mode": "include", "codes": ["IN"]},
            "start": {"kind": "fixed", "on_date": "2026-01-01"},
            "end": {"kind": "perpetual"},
        }
    if category == "editing":
        return {
            "category": "editing",
            "effect": effect or "allow",
            "edits": {"state": "stated", "values": ["crop"]},
            "scope": {
                "usage_types": {"state": "stated", "values": ["organic"]},
                "channels": {"state": "stated", "values": ["instagram"]},
            },
        }
    if category == "approval":
        return {
            "category": "approval",
            "scope": {
                "usage_types": {"state": "stated", "values": ["paid"]},
                "channels": {"state": "stated", "values": ["instagram"]},
            },
            "approver": {"state": "stated", "value": "Creator"},
            "method": {"state": "stated", "value": "Email"},
        }
    if category == "exclusivity":
        return {
            "category": "exclusivity",
            "restricted_party": "creator",
            "competitor_categories": {"state": "stated", "value": "Beverages"},
            "territory": {"state": "stated", "mode": "include", "codes": ["IN"]},
            "start": {"kind": "fixed", "on_date": "2026-01-01"},
            "end": {"kind": "fixed", "on_date": "2026-06-30"},
        }
    if category == "ownership":
        return {
            "category": "ownership",
            "kind": "creator_retains",
            "details": {"state": "unstated"},
        }
    if category == "extension_option":
        return {
            "category": "extension_option",
            "holder": {"state": "stated", "value": "Brand"},
            "extension": {"state": "stated", "value": "6 months"},
            "notice": {"state": "stated", "value": "30 days"},
            "fee": {"state": "unstated"},
        }
    return {
        "category": "termination",
        "triggers": {"state": "stated", "value": "Material breach"},
        "notice": {"state": "stated", "value": "15 days"},
        "post_termination": {"state": "unstated"},
    }


def _term_record(
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    document_id: uuid.UUID,
    term_key: str = "t-usage-1",
    category: TermCategory = "usage",
    payload: dict[str, Any] | None = None,
    review_status: str = "proposed",
    row_version: int = 1,
    reviewed_by: uuid.UUID | None = None,
    created_by: uuid.UUID | None = None,
    term_id: uuid.UUID | None = None,
) -> DraftTermRecord:
    now = datetime.now(UTC)
    return DraftTermRecord(
        id=term_id or uuid.uuid4(),
        org_id=org_id,
        agreement_id=agreement_id,
        document_id=document_id,
        run_id=None,
        term_key=term_key,
        category=category,
        schema_version="1.0",
        payload=payload or _sample_payload(category),
        review_status=review_status,
        flags=[],
        reviewed_by=reviewed_by,
        row_version=row_version,
        created_at=now,
        updated_at=now,
        created_by=created_by,
    )


def _evidence_record(
    *,
    org_id: uuid.UUID,
    draft_term_id: uuid.UUID,
    document_id: uuid.UUID,
    quote: str = "Organic post permitted",
    quote_verified: bool = True,
    location_quality: str = "exact",
    regions: list[dict[str, Any]] | None = None,
    geometry_version: str | None = "1.0",
) -> DraftEvidenceRecord:
    return DraftEvidenceRecord(
        id=uuid.uuid4(),
        org_id=org_id,
        draft_term_id=draft_term_id,
        document_id=document_id,
        page_no=1,
        block_ids=["p1-b01"],
        quote=quote,
        quote_verified=quote_verified,
        regions=(
            regions
            if regions is not None
            else [{"page": 1, "rects": [{"x0": 0.1, "y0": 0.2, "x1": 0.8, "y1": 0.3}]}]
        ),
        location_quality=location_quality,
        geometry_version=geometry_version,
        created_at=datetime.now(UTC),
        created_by=None,
    )


def _unique_violation(constraint_name: str) -> IntegrityError:
    class _FakeDiag:
        def __init__(self, name: str) -> None:
            self.constraint_name = name

    class _FakeUniqueViolation(UniqueViolation):
        @property
        def diag(self) -> Any:
            return _FakeDiag(constraint_name)

    return IntegrityError(
        "INSERT ...",
        {},
        _FakeUniqueViolation("duplicate key value violates unique constraint"),
    )


def _patch_auth(
    sess: ActiveSessionRecord,
    org: OrganizationRecord,
    mem: UserMembershipRecord,
) -> tuple[Any, Any, Any, Any]:
    return (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=org),
    )


def test_all_seven_categories_round_trip_through_term_adapter_and_create_api() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.RIGHTS_REVIEWER)
    agreement_id = uuid.uuid4()
    document_id = uuid.uuid4()
    client = _client_for(engine, raw_token, csrf)

    for category in ALL_TERM_CATEGORIES:
        raw_payload = _sample_payload(category)
        validated = TERM_ADAPTER.validate_python(raw_payload)
        assert validated.category == category
        dumped = validated.model_dump(mode="json")

        created_term = _term_record(
            org_id=org.id,
            agreement_id=agreement_id,
            document_id=document_id,
            term_key=f"term-{category}",
            category=category,
            payload=dumped,
            created_by=sess.user_id,
        )
        ev = _evidence_record(
            org_id=org.id,
            draft_term_id=created_term.id,
            document_id=document_id,
        )
        p1, p2, p3, p4 = _patch_auth(sess, org, mem)
        with (
            p1,
            p2,
            p3,
            p4,
            patch("app.modules.agreements.service.ensure_agreement_exists"),
            patch("app.modules.agreements.service.ensure_document_in_agreement"),
            patch(
                "app.modules.agreements.service.get_page_evidence_context",
                return_value=PageEvidenceContext(
                    page_no=1,
                    text_source="pdf_text",
                    geometry_version="1.0",
                    block_texts=("Organic post permitted for 30 days.",),
                ),
            ),
            patch(
                "app.modules.rights.repository.insert_draft_term",
                return_value=created_term,
            ),
            patch(
                "app.modules.rights.repository.insert_draft_evidence_rows",
                return_value=[ev],
            ),
            patch("app.modules.audit.service.record_event") as audit_mock,
        ):
            resp = client.post(
                f"/api/v1/agreements/{agreement_id}/draft-terms",
                headers=_headers(csrf=csrf, req_id=f"req-{category}"),
                json={
                    "document_id": str(document_id),
                    "term_key": f"term-{category}",
                    "category": category,
                    "payload": raw_payload,
                    "evidence": [
                        {
                            "document_id": str(document_id),
                            "page_no": 1,
                            "block_ids": ["p1-b01"],
                            "quote": "Organic post permitted",
                            "regions": [
                                {
                                    "page": 1,
                                    "rects": [{"x0": 0.1, "y0": 0.2, "x1": 0.8, "y1": 0.3}],
                                }
                            ],
                            "geometry_version": "1.0",
                        }
                    ],
                },
            )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["category"] == category
        assert data["review_status"] == "proposed"
        assert data["evidence"][0]["quote_verified"] is True
        assert data["evidence"][0]["location_quality"] == "exact"
        assert audit_mock.call_args.kwargs["action"] == AuditAction.DRAFT_TERM_CREATED
        assert audit_mock.call_args.kwargs["entity_type"] == AuditEntityType.DRAFT_TERM


def test_create_draft_term_allows_empty_evidence_and_rejects_non_proposed_status() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.OWNER)
    agreement_id = uuid.uuid4()
    document_id = uuid.uuid4()
    client = _client_for(engine, raw_token, csrf)

    created_term = _term_record(
        org_id=org.id,
        agreement_id=agreement_id,
        document_id=document_id,
        created_by=sess.user_id,
    )
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.agreements.service.ensure_agreement_exists"),
        patch("app.modules.agreements.service.ensure_document_in_agreement"),
        patch("app.modules.rights.repository.insert_draft_term", return_value=created_term),
        patch("app.modules.rights.repository.insert_draft_evidence_rows", return_value=[]),
        patch("app.modules.audit.service.record_event"),
    ):
        ok_resp = client.post(
            f"/api/v1/agreements/{agreement_id}/draft-terms",
            headers=_headers(csrf=csrf),
            json={
                "document_id": str(document_id),
                "term_key": "t-empty-ev",
                "category": "usage",
                "payload": _sample_payload("usage"),
                "evidence": [],
            },
        )
    assert ok_resp.status_code == 201
    assert ok_resp.json()["evidence"] == []

    for bad_status in ("confirmed", "edited", "rejected"):
        p1, p2, p3, p4 = _patch_auth(sess, org, mem)
        with p1, p2, p3, p4:
            bad_resp = client.post(
                f"/api/v1/agreements/{agreement_id}/draft-terms",
                headers=_headers(csrf=csrf),
                json={
                    "document_id": str(document_id),
                    "term_key": "t-bad-status",
                    "category": "usage",
                    "payload": _sample_payload("usage"),
                    "review_status": bad_status,
                },
            )
        assert bad_resp.status_code == 422


def test_create_draft_term_rejects_category_mismatch_and_client_verification_fields() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures()
    agreement_id = uuid.uuid4()
    document_id = uuid.uuid4()
    client = _client_for(engine, raw_token, csrf)

    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with p1, p2, p3, p4:
        mismatch = client.post(
            f"/api/v1/agreements/{agreement_id}/draft-terms",
            headers=_headers(csrf=csrf),
            json={
                "document_id": str(document_id),
                "term_key": "t-mismatch",
                "category": "editing",
                "payload": _sample_payload("usage"),
            },
        )
    assert mismatch.status_code == 422
    assert mismatch.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert mismatch.json()["code"] == "category_mismatch"

    for forbidden_field, value in (("quote_verified", True), ("location_quality", "exact")):
        p1, p2, p3, p4 = _patch_auth(sess, org, mem)
        with p1, p2, p3, p4:
            resp = client.post(
                f"/api/v1/agreements/{agreement_id}/draft-terms",
                headers=_headers(csrf=csrf),
                json={
                    "document_id": str(document_id),
                    "term_key": "t-forbid",
                    "category": "usage",
                    "payload": _sample_payload("usage"),
                    "evidence": [
                        {
                            "document_id": str(document_id),
                            "page_no": 1,
                            "quote": "Organic post permitted",
                            forbidden_field: value,
                        }
                    ],
                },
            )
        assert resp.status_code == 422


def test_create_draft_term_rejects_cross_agreement_documents_and_duplicate_key() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures()
    agreement_id = uuid.uuid4()
    term_doc = uuid.uuid4()
    foreign_doc = uuid.uuid4()
    client = _client_for(engine, raw_token, csrf)

    def _deny_foreign(
        _conn: Connection,
        *,
        org_id: uuid.UUID,
        agreement_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> None:
        if document_id == foreign_doc:
            raise ProblemError(
                status_code=404,
                code="document_not_found",
                title="Document not found",
            )

    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.agreements.service.ensure_agreement_exists"),
        patch(
            "app.modules.agreements.service.ensure_document_in_agreement",
            side_effect=_deny_foreign,
        ),
    ):
        resp_doc = client.post(
            f"/api/v1/agreements/{agreement_id}/draft-terms",
            headers=_headers(csrf=csrf),
            json={
                "document_id": str(foreign_doc),
                "term_key": "t-foreign-doc",
                "category": "usage",
                "payload": _sample_payload("usage"),
            },
        )
    assert resp_doc.status_code == 404
    assert resp_doc.json()["code"] == "document_not_found"

    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.agreements.service.ensure_agreement_exists"),
        patch(
            "app.modules.agreements.service.ensure_document_in_agreement",
            side_effect=_deny_foreign,
        ),
    ):
        resp_ev = client.post(
            f"/api/v1/agreements/{agreement_id}/draft-terms",
            headers=_headers(csrf=csrf),
            json={
                "document_id": str(term_doc),
                "term_key": "t-foreign-ev",
                "category": "usage",
                "payload": _sample_payload("usage"),
                "evidence": [
                    {
                        "document_id": str(foreign_doc),
                        "page_no": 1,
                        "quote": "Organic post permitted",
                    }
                ],
            },
        )
    assert resp_ev.status_code == 404
    assert resp_ev.json()["code"] == "document_not_found"

    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.agreements.service.ensure_agreement_exists"),
        patch("app.modules.agreements.service.ensure_document_in_agreement"),
        patch(
            "app.modules.rights.repository.insert_draft_term",
            side_effect=_unique_violation("uq_draft_terms_org_agreement_term_key"),
        ),
    ):
        dup = client.post(
            f"/api/v1/agreements/{agreement_id}/draft-terms",
            headers=_headers(csrf=csrf),
            json={
                "document_id": str(term_doc),
                "term_key": "t-dup",
                "category": "usage",
                "payload": _sample_payload("usage"),
            },
        )
    assert dup.status_code == 409
    assert dup.json()["code"] == "duplicate_term_key"


def test_patch_draft_term_optimistic_locking_missing_404_and_evidence_preservation() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures()
    agreement_id = uuid.uuid4()
    document_id = uuid.uuid4()
    existing = _term_record(
        org_id=org.id,
        agreement_id=agreement_id,
        document_id=document_id,
        row_version=2,
    )
    updated = _term_record(
        term_id=existing.id,
        org_id=org.id,
        agreement_id=agreement_id,
        document_id=document_id,
        review_status="confirmed",
        row_version=3,
        reviewed_by=sess.user_id,
    )
    existing_ev = _evidence_record(
        org_id=org.id,
        draft_term_id=existing.id,
        document_id=document_id,
    )
    client = _client_for(engine, raw_token, csrf)

    # Missing or cross-tenant term -> 404.
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.rights.repository.get_draft_term_by_id", return_value=None),
    ):
        not_found = client.patch(
            f"/api/v1/draft-terms/{uuid.uuid4()}",
            headers=_headers(csrf=csrf),
            json={"row_version": 1, "review_status": "confirmed"},
        )
    assert not_found.status_code == 404
    assert not_found.json()["code"] == "draft_term_not_found"

    # Stale row_version -> 409 without touching evidence.
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.rights.repository.get_draft_term_by_id", return_value=existing),
        patch(
            "app.modules.rights.repository.list_draft_evidence_for_terms",
            return_value=[existing_ev],
        ),
        patch("app.modules.rights.repository.update_draft_term_cas", return_value=None),
        patch("app.modules.rights.repository.delete_draft_evidence_for_term") as del_mock,
    ):
        conflict = client.patch(
            f"/api/v1/draft-terms/{existing.id}",
            headers=_headers(csrf=csrf),
            json={"row_version": 1, "review_status": "confirmed"},
        )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "row_version_conflict"
    del_mock.assert_not_called()

    # Omitting evidence preserves existing rows.
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.rights.repository.get_draft_term_by_id", return_value=existing),
        patch(
            "app.modules.rights.repository.list_draft_evidence_for_terms",
            return_value=[existing_ev],
        ),
        patch("app.modules.rights.repository.update_draft_term_cas", return_value=updated),
        patch("app.modules.rights.repository.delete_draft_evidence_for_term") as del_mock,
        patch("app.modules.audit.service.record_event") as audit_mock,
    ):
        ok_resp = client.patch(
            f"/api/v1/draft-terms/{existing.id}",
            headers=_headers(csrf=csrf),
            json={"row_version": 2, "review_status": "confirmed"},
        )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["row_version"] == 3
    assert len(ok_resp.json()["evidence"]) == 1
    del_mock.assert_not_called()
    assert audit_mock.call_args.kwargs["action"] == AuditAction.DRAFT_TERM_UPDATED

    # Providing evidence replaces existing rows atomically after server verification.
    new_ev = _evidence_record(
        org_id=org.id,
        draft_term_id=existing.id,
        document_id=document_id,
        quote="Manual page quote",
        quote_verified=False,
        location_quality="page_only",
        regions=[],
        geometry_version=None,
    )
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.rights.repository.get_draft_term_by_id", return_value=existing),
        patch(
            "app.modules.rights.repository.list_draft_evidence_for_terms",
            return_value=[existing_ev],
        ),
        patch("app.modules.agreements.service.ensure_document_in_agreement"),
        patch(
            "app.modules.agreements.service.get_page_evidence_context",
            return_value=PageEvidenceContext(
                page_no=1,
                text_source="needs_manual",
                geometry_version="1.0",
                block_texts=("Manual page quote",),
            ),
        ),
        patch("app.modules.rights.repository.update_draft_term_cas", return_value=updated),
        patch("app.modules.rights.repository.delete_draft_evidence_for_term") as del_mock,
        patch(
            "app.modules.rights.repository.insert_draft_evidence_rows",
            return_value=[new_ev],
        ) as ins_mock,
        patch("app.modules.audit.service.record_event"),
    ):
        rep_resp = client.patch(
            f"/api/v1/draft-terms/{existing.id}",
            headers=_headers(csrf=csrf),
            json={
                "row_version": 2,
                "evidence": [
                    {
                        "document_id": str(document_id),
                        "page_no": 1,
                        "quote": "Manual page quote",
                    }
                ],
            },
        )
    assert rep_resp.status_code == 200
    del_mock.assert_called_once()
    inserted_rows = ins_mock.call_args.kwargs["rows"]
    assert inserted_rows[0]["quote_verified"] is False
    assert inserted_rows[0]["location_quality"] == "page_only"
    assert inserted_rows[0]["regions"] == []


def test_patch_draft_term_rejects_category_mismatch_against_existing_row() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures()
    existing = _term_record(
        org_id=org.id,
        agreement_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        category="usage",
    )
    client = _client_for(engine, raw_token, csrf)

    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.rights.repository.get_draft_term_by_id", return_value=existing),
    ):
        resp_cat = client.patch(
            f"/api/v1/draft-terms/{existing.id}",
            headers=_headers(csrf=csrf),
            json={"row_version": 1, "category": "editing"},
        )
    assert resp_cat.status_code == 422
    assert resp_cat.json()["code"] == "category_mismatch"

    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.rights.repository.get_draft_term_by_id", return_value=existing),
    ):
        resp_payload = client.patch(
            f"/api/v1/draft-terms/{existing.id}",
            headers=_headers(csrf=csrf),
            json={"row_version": 1, "payload": _sample_payload("editing")},
        )
    assert resp_payload.status_code == 422
    assert resp_payload.json()["code"] == "category_mismatch"


def test_relations_validation_canonicalization_duplicate_and_delete() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures()
    agreement_id = uuid.uuid4()
    document_id = uuid.uuid4()
    t_grant = _term_record(
        org_id=org.id,
        agreement_id=agreement_id,
        document_id=document_id,
        term_key="a-grant",
        category="usage",
        payload=_sample_payload("usage", effect="grant"),
    )
    t_prohibit = _term_record(
        org_id=org.id,
        agreement_id=agreement_id,
        document_id=document_id,
        term_key="b-prohibit",
        category="usage",
        payload=_sample_payload("usage", effect="prohibition"),
    )
    t_grant_2 = _term_record(
        org_id=org.id,
        agreement_id=agreement_id,
        document_id=document_id,
        term_key="c-grant",
        category="usage",
        payload=_sample_payload("usage", effect="grant"),
    )
    t_edit = _term_record(
        org_id=org.id,
        agreement_id=agreement_id,
        document_id=document_id,
        term_key="d-edit",
        category="editing",
        payload=_sample_payload("editing", effect="prohibit"),
    )
    terms_by_key = {t.term_key: t for t in (t_grant, t_prohibit, t_grant_2, t_edit)}
    client = _client_for(engine, raw_token, csrf)

    def _lookup_key(
        _conn: Connection,
        *,
        org_id: uuid.UUID,
        agreement_id: uuid.UUID,
        term_key: str,
    ) -> DraftTermRecord | None:
        return terms_by_key.get(term_key)

    # Self-loop rejected.
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with p1, p2, p3, p4:
        r_self = client.post(
            f"/api/v1/agreements/{agreement_id}/relations",
            headers=_headers(csrf=csrf),
            json={"from_term_key": "a-grant", "to_term_key": "a-grant", "relation": "replaces"},
        )
    assert r_self.status_code == 422
    assert r_self.json()["code"] == "self_loop_relation"

    # effective_from rejected unless replaces.
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with p1, p2, p3, p4:
        r_eff = client.post(
            f"/api/v1/agreements/{agreement_id}/relations",
            headers=_headers(csrf=csrf),
            json={
                "from_term_key": "a-grant",
                "to_term_key": "b-prohibit",
                "relation": "contradicts",
                "effective_from": "2026-03-01",
            },
        )
    assert r_eff.status_code == 422
    assert r_eff.json()["code"] == "invalid_effective_from"

    # Missing endpoint -> 404.
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.agreements.service.ensure_agreement_exists"),
        patch("app.modules.rights.repository.get_draft_term_by_key", side_effect=_lookup_key),
    ):
        r_miss = client.post(
            f"/api/v1/agreements/{agreement_id}/relations",
            headers=_headers(csrf=csrf),
            json={"from_term_key": "a-grant", "to_term_key": "missing", "relation": "replaces"},
        )
    assert r_miss.status_code == 404

    # exception_to rejects same effect and cross-category.
    for to_key in ("c-grant", "d-edit"):
        p1, p2, p3, p4 = _patch_auth(sess, org, mem)
        with (
            p1,
            p2,
            p3,
            p4,
            patch("app.modules.agreements.service.ensure_agreement_exists"),
            patch("app.modules.rights.repository.get_draft_term_by_key", side_effect=_lookup_key),
        ):
            r_bad_ex = client.post(
                f"/api/v1/agreements/{agreement_id}/relations",
                headers=_headers(csrf=csrf),
                json={
                    "from_term_key": "a-grant",
                    "to_term_key": to_key,
                    "relation": "exception_to",
                },
            )
        assert r_bad_ex.status_code == 422
        assert r_bad_ex.json()["code"] == "invalid_relation_endpoints"

    # contradicts canonicalizes reversed endpoints and maps unique conflict to 409.
    canon_rel = DraftRelationRecord(
        id=uuid.uuid4(),
        org_id=org.id,
        agreement_id=agreement_id,
        from_term_key="a-grant",
        to_term_key="b-prohibit",
        relation="contradicts",
        effective_from=None,
        created_at=datetime.now(UTC),
        created_by=sess.user_id,
    )
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.agreements.service.ensure_agreement_exists"),
        patch("app.modules.rights.repository.get_draft_term_by_key", side_effect=_lookup_key),
        patch(
            "app.modules.rights.repository.insert_draft_relation",
            return_value=canon_rel,
        ) as ins_rel,
        patch("app.modules.audit.service.record_event") as audit_mock,
    ):
        r_ok = client.post(
            f"/api/v1/agreements/{agreement_id}/relations",
            headers=_headers(csrf=csrf),
            json={
                "from_term_key": "b-prohibit",
                "to_term_key": "a-grant",
                "relation": "contradicts",
            },
        )
    assert r_ok.status_code == 201
    assert ins_rel.call_args.kwargs["from_term_key"] == "a-grant"
    assert ins_rel.call_args.kwargs["to_term_key"] == "b-prohibit"
    assert audit_mock.call_args.kwargs["action"] == AuditAction.DRAFT_RELATION_CREATED

    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.agreements.service.ensure_agreement_exists"),
        patch("app.modules.rights.repository.get_draft_term_by_key", side_effect=_lookup_key),
        patch(
            "app.modules.rights.repository.insert_draft_relation",
            side_effect=_unique_violation("uq_draft_relations_org_agreement_endpoints_kind"),
        ),
    ):
        r_dup = client.post(
            f"/api/v1/agreements/{agreement_id}/relations",
            headers=_headers(csrf=csrf),
            json={
                "from_term_key": "b-prohibit",
                "to_term_key": "a-grant",
                "relation": "contradicts",
            },
        )
    assert r_dup.status_code == 409
    assert r_dup.json()["code"] == "duplicate_relation"

    # Valid replaces relation with effective_from succeeds.
    replaces_rel = DraftRelationRecord(
        id=uuid.uuid4(),
        org_id=org.id,
        agreement_id=agreement_id,
        from_term_key="c-grant",
        to_term_key="a-grant",
        relation="replaces",
        effective_from=date(2026, 4, 1),
        created_at=datetime.now(UTC),
        created_by=sess.user_id,
    )
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.agreements.service.ensure_agreement_exists"),
        patch("app.modules.rights.repository.get_draft_term_by_key", side_effect=_lookup_key),
        patch("app.modules.rights.repository.insert_draft_relation", return_value=replaces_rel),
        patch("app.modules.audit.service.record_event"),
    ):
        r_rep = client.post(
            f"/api/v1/agreements/{agreement_id}/relations",
            headers=_headers(csrf=csrf),
            json={
                "from_term_key": "c-grant",
                "to_term_key": "a-grant",
                "relation": "replaces",
                "effective_from": "2026-04-01",
            },
        )
    assert r_rep.status_code == 201
    assert r_rep.json()["effective_from"] == "2026-04-01"

    # Delete relation emits 204 and audit event.
    p1, p2, p3, p4 = _patch_auth(sess, org, mem)
    with (
        p1,
        p2,
        p3,
        p4,
        patch("app.modules.rights.repository.get_draft_relation_by_id", return_value=canon_rel),
        patch("app.modules.rights.repository.delete_draft_relation", return_value=True),
        patch("app.modules.audit.service.record_event") as audit_del,
    ):
        r_del = client.delete(
            f"/api/v1/relations/{canon_rel.id}",
            headers=_headers(csrf=csrf),
        )
    assert r_del.status_code == 204
    assert audit_del.call_args.kwargs["action"] == AuditAction.DRAFT_RELATION_DELETED
    assert audit_del.call_args.kwargs["entity_type"] == AuditEntityType.DRAFT_RELATION


def test_rbac_matrix_reads_and_demo_org_for_draft_rights_and_checklists() -> None:
    agreement_id = uuid.uuid4()
    document_id = uuid.uuid4()

    for role in (Role.OWNER, Role.ADMIN, Role.RIGHTS_REVIEWER, Role.MANAGER, Role.VIEWER):
        engine, _conn = _fake_engine()
        is_demo = role in (Role.OWNER, Role.RIGHTS_REVIEWER)
        raw_token, csrf, sess, org, mem = _session_fixtures(role=role, is_demo=is_demo)
        client = _client_for(engine, raw_token, csrf, is_demo=is_demo)

        # Every active org member can read draft terms, relations, and checklist.
        p1, p2, p3, p4 = _patch_auth(sess, org, mem)
        with (
            p1,
            p2,
            p3,
            p4,
            patch("app.modules.agreements.service.ensure_agreement_exists"),
            patch("app.modules.rights.repository.list_draft_terms", return_value=[]),
            patch("app.modules.rights.repository.list_draft_evidence_for_terms", return_value=[]),
            patch("app.modules.rights.repository.list_draft_relations", return_value=[]),
            patch("app.modules.rights.repository.list_category_reviews", return_value=[]),
        ):
            assert (
                client.get(
                    f"/api/v1/agreements/{agreement_id}/draft-terms", headers=_headers()
                ).status_code
                == 200
            )
            assert (
                client.get(
                    f"/api/v1/agreements/{agreement_id}/relations", headers=_headers()
                ).status_code
                == 200
            )
            assert (
                client.get(
                    f"/api/v1/agreements/{agreement_id}/categories", headers=_headers()
                ).status_code
                == 200
            )

        saved_cat = CategoryReviewRecord(
            id=uuid.uuid4(),
            org_id=org.id,
            agreement_id=agreement_id,
            category="usage",
            state="confirmed_absent",
            note="Checked",
            reviewed_by=sess.user_id,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            created_by=sess.user_id,
        )
        p1, p2, p3, p4 = _patch_auth(sess, org, mem)
        with (
            p1,
            p2,
            p3,
            p4,
            patch("app.modules.agreements.service.ensure_agreement_exists"),
            patch("app.modules.rights.repository.get_category_review", return_value=None),
            patch("app.modules.rights.repository.upsert_category_review", return_value=saved_cat),
            patch("app.modules.audit.service.record_event") as audit_cat,
        ):
            put_cat = client.put(
                f"/api/v1/agreements/{agreement_id}/categories/usage",
                headers=_headers(csrf=csrf),
                json={"state": "confirmed_absent", "note": "  Checked  "},
            )

        if role in (Role.OWNER, Role.RIGHTS_REVIEWER):
            assert put_cat.status_code == 200
            assert audit_cat.call_args.kwargs["action"] == AuditAction.CATEGORY_REVIEW_UPDATED
        else:
            assert put_cat.status_code == 403

        # Unauthorized roles cannot create draft terms or delete relations.
        if role not in (Role.OWNER, Role.RIGHTS_REVIEWER):
            p1, p2, p3, p4 = _patch_auth(sess, org, mem)
            with p1, p2, p3, p4:
                denied = client.post(
                    f"/api/v1/agreements/{agreement_id}/draft-terms",
                    headers=_headers(csrf=csrf),
                    json={
                        "document_id": str(document_id),
                        "term_key": "t-denied",
                        "category": "usage",
                        "payload": _sample_payload("usage"),
                    },
                )
            assert denied.status_code == 403


def test_repository_updates_explicitly_set_updated_at() -> None:
    captured_sql: list[str] = []
    conn = MagicMock(spec=Connection)
    now = datetime.now(UTC)
    term_row: tuple[Any, ...] = (
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        None,
        "t1",
        "usage",
        "1.0",
        _sample_payload("usage"),
        "confirmed",
        [],
        uuid.uuid4(),
        2,
        now,
        now,
        uuid.uuid4(),
    )
    cat_row = (
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        "usage",
        "present",
        None,
        uuid.uuid4(),
        now,
        now,
        uuid.uuid4(),
    )

    pg_dialect = postgresql.dialect()  # type: ignore[no-untyped-call]

    def _capture(stmt: Any) -> MagicMock:
        compiled = stmt.compile(dialect=pg_dialect)
        captured_sql.append(str(compiled))
        res = MagicMock()
        res.one_or_none.return_value = term_row
        res.one.return_value = cat_row
        return res

    conn.execute.side_effect = _capture
    rights_repo.update_draft_term_cas(
        conn,
        org_id=uuid.uuid4(),
        draft_term_id=uuid.uuid4(),
        expected_row_version=1,
        category="usage",
        payload=_sample_payload("usage"),
        review_status="confirmed",
        reviewed_by=uuid.uuid4(),
    )
    rights_repo.upsert_category_review(
        conn,
        review_id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        agreement_id=uuid.uuid4(),
        category="usage",
        state="present",
        note=None,
        reviewed_by=uuid.uuid4(),
        created_by=uuid.uuid4(),
    )
    assert "updated_at=now()" in captured_sql[0]
    assert "row_version=(draft_terms.row_version + " in captured_sql[0]
    assert "updated_at = now()" in captured_sql[1]


def _collect_routes(routes: list[Any], prefix: str = "") -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for route in routes:
        nested = getattr(route, "routes", None)
        path = getattr(route, "path", "") or ""
        if nested is not None:
            pairs.extend(_collect_routes(list(nested), prefix + path))
            continue
        methods = getattr(route, "methods", None)
        if not methods:
            continue
        full_path = prefix + path
        for method in sorted(methods):
            if method not in {"HEAD", "OPTIONS"}:
                pairs.append((method.lower(), full_path))
    return pairs


def test_rights_routes_unique_without_delete_draft_terms_or_publish_routes() -> None:
    app = create_app(settings=_make_settings(), startup_check=lambda _eng: None)
    markers = ("/draft-terms", "/relations", "/categories", "/publish", "/versions", "/rights")
    route_pairs = [
        (method, path)
        for method, path in _collect_routes(list(app.routes))
        if any(marker in path for marker in markers)
    ]
    assert len(route_pairs) == len(set(route_pairs)), f"Duplicate routes: {route_pairs}"

    openapi_paths = {
        path: sorted(methods.keys())
        for path, methods in app.openapi()["paths"].items()
        if any(marker in path for marker in markers)
    }
    assert openapi_paths == {
        "/api/v1/agreements/{agreement_id}/draft-terms": ["get", "post"],
        "/api/v1/draft-terms/{draft_term_id}": ["patch"],
        "/api/v1/agreements/{agreement_id}/relations": ["get", "post"],
        "/api/v1/relations/{relation_id}": ["delete"],
        "/api/v1/agreements/{agreement_id}/categories": ["get"],
        "/api/v1/agreements/{agreement_id}/categories/{category}": ["put"],
        "/api/v1/agreements/{agreement_id}/publish": ["post"],
        "/api/v1/agreements/{agreement_id}/versions": ["get"],
        "/api/v1/rights": ["get"],
    }


def test_rights_module_never_imports_agreements_repository() -> None:
    rights_dir = Path(__file__).resolve().parents[1] / "app" / "modules" / "rights"
    for py_file in sorted(rights_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module is not None:
                assert not node.module.startswith("app.modules.agreements.repository"), py_file.name
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("app.modules.agreements.repository"), (
                        py_file.name
                    )
