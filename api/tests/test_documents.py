import hashlib
import io
import subprocess
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import UniqueViolation
from pypdf import PdfWriter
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
from app.modules.agreements import pdf_validate
from app.modules.agreements.repository import AgreementRecord, DocumentRecord
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.identity.permissions import Role
from app.modules.identity.repository import (
    ActiveSessionRecord,
    OrganizationRecord,
    UserMembershipRecord,
)
from app.storage.local import LocalStorageAdapter

_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra"
_PROXY_SECRET = "test-proxy-shared-secret"
_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"
_ORIGIN = "https://licentra-8w3.pages.dev"


def _make_pdf_bytes(*, pages: int = 1, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if password is not None:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_settings(*, uploads_enabled: bool = True, is_demo_profile: bool = False) -> Settings:
    if is_demo_profile:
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
        deployment_profile="local",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=uploads_enabled,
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
    role: Role = Role.OWNER,
    is_demo_org: bool = False,
) -> tuple[str, str, ActiveSessionRecord, OrganizationRecord, UserMembershipRecord]:
    raw_token = "t" * 43
    tok_hash = hash_token(raw_token)
    csrf = generate_csrf_token(_SECRET_KEY, tok_hash)
    now = datetime.now(UTC)
    org = OrganizationRecord(
        id=uuid.uuid4(),
        name="Acme",
        timezone="UTC",
        is_demo=is_demo_org,
        expires_at=None,
    )
    sess = ActiveSessionRecord(
        session_id=uuid.uuid4(),
        token_hash=tok_hash,
        active_org_id=org.id,
        expires_at=now + timedelta(hours=1),
        user_id=uuid.uuid4(),
        email="user@example.com",
        display_name="User",
        is_active=True,
    )
    mem = UserMembershipRecord(
        membership_id=uuid.uuid4(),
        org_id=org.id,
        org_name=org.name,
        org_timezone=org.timezone,
        org_is_demo=is_demo_org,
        org_expires_at=None,
        role=role.value,
        created_at=now,
    )
    return raw_token, csrf, sess, org, mem


def _agreement_record(org_id: uuid.UUID, ag_id: uuid.UUID | None = None) -> AgreementRecord:
    now = datetime.now(UTC)
    return AgreementRecord(
        id=ag_id or uuid.uuid4(),
        org_id=org_id,
        brand_id=uuid.uuid4(),
        creator_id=uuid.uuid4(),
        campaign_id=None,
        title="Master Talent Agreement",
        signed_on=None,
        timezone="UTC",
        status="draft",
        created_at=now,
        updated_at=now,
        created_by=uuid.uuid4(),
    )


def _client_with_storage(
    tmp_path: Path,
    *,
    role: Role = Role.OWNER,
    is_demo_org: bool = False,
    uploads_enabled: bool = True,
    is_demo_profile: bool = False,
) -> tuple[
    TestClient,
    LocalStorageAdapter,
    str,
    str,
    ActiveSessionRecord,
    OrganizationRecord,
    UserMembershipRecord,
]:
    engine, _conn = _fake_engine()
    storage = LocalStorageAdapter(tmp_path / "storage")
    app = create_app(
        settings=_make_settings(uploads_enabled=uploads_enabled, is_demo_profile=is_demo_profile),
        engine=engine,
        storage_adapter=storage,
        startup_check=lambda _eng: None,
    )
    client = TestClient(app, base_url=_ORIGIN)
    raw_token, csrf, sess, org, mem = _session_fixtures(role=role, is_demo_org=is_demo_org)
    client.cookies.set(SESSION_COOKIE_NAME, raw_token)
    client.cookies.set(CSRF_COOKIE_NAME, csrf)
    return client, storage, raw_token, csrf, sess, org, mem


# ---------------------------------------------------------------------------
# PDF validation unit & subprocess boundary tests (M4-1)
# ---------------------------------------------------------------------------


def test_pdf_validate_accepts_valid_and_boundary_pdfs() -> None:
    one_page = _make_pdf_bytes(pages=1)
    res_one = pdf_validate.validate_pdf_bytes(
        one_page,
        content_type="application/pdf",
        max_upload_mb=10,
        max_pages=40,
    )
    assert res_one.page_count == 1
    assert res_one.sha256 == hashlib.sha256(one_page).hexdigest()

    # application/octet-stream accepted when magic bytes and PDF contents are valid.
    res_octet = pdf_validate.validate_pdf_bytes(
        one_page,
        content_type="application/octet-stream",
        max_upload_mb=10,
        max_pages=40,
    )
    assert res_octet.page_count == 1

    # Exact 40-page PDF accepted.
    forty_pages = _make_pdf_bytes(pages=40)
    res_forty = pdf_validate.validate_pdf_bytes(
        forty_pages,
        content_type="application/pdf",
        max_upload_mb=10,
        max_pages=40,
    )
    assert res_forty.page_count == 40

    # Exact 10 MB boundary accepted; 10 MB + 1 byte rejected with 413.
    base = one_page
    exact_10mb = base + b"\n%" + b"x" * (10 * 1024 * 1024 - len(base) - 2)
    assert len(exact_10mb) == 10 * 1024 * 1024
    res_10mb = pdf_validate.validate_pdf_bytes(
        exact_10mb,
        content_type="application/pdf",
        max_upload_mb=10,
        max_pages=40,
    )
    assert res_10mb.page_count == 1
    with pytest.raises(ProblemError) as exc_over:
        pdf_validate.validate_pdf_bytes(
            exact_10mb + b"x",
            content_type="application/pdf",
            max_upload_mb=10,
            max_pages=40,
        )
    assert exc_over.value.status_code == 413
    assert exc_over.value.code == "file_too_large"


def test_pdf_validate_rejects_bad_types_empty_encrypted_malformed_and_pages() -> None:
    # Empty
    with pytest.raises(ProblemError) as exc:
        pdf_validate.validate_pdf_bytes(
            b"", content_type="application/pdf", max_upload_mb=10, max_pages=40
        )
    assert exc.value.status_code == 422 and exc.value.code == "empty_file"

    # Unsupported declared content type
    with pytest.raises(ProblemError) as exc:
        pdf_validate.validate_pdf_bytes(
            _make_pdf_bytes(), content_type="text/plain", max_upload_mb=10, max_pages=40
        )
    assert exc.value.status_code == 422 and exc.value.code == "invalid_pdf_type"

    # Disguised non-PDF with application/pdf Content-Type
    with pytest.raises(ProblemError) as exc:
        pdf_validate.validate_pdf_bytes(
            b"MZ\x90\x00not a pdf", content_type="application/pdf", max_upload_mb=10, max_pages=40
        )
    assert exc.value.status_code == 422 and exc.value.code == "invalid_pdf_type"

    # 41 pages rejected
    with pytest.raises(ProblemError) as exc:
        pdf_validate.validate_pdf_bytes(
            _make_pdf_bytes(pages=41),
            content_type="application/pdf",
            max_upload_mb=10,
            max_pages=40,
        )
    assert exc.value.status_code == 422 and exc.value.code == "too_many_pages"

    # Encrypted PDF rejected
    with pytest.raises(ProblemError) as exc:
        pdf_validate.validate_pdf_bytes(
            _make_pdf_bytes(password="secret"),
            content_type="application/pdf",
            max_upload_mb=10,
            max_pages=40,
        )
    assert exc.value.status_code == 422 and exc.value.code == "encrypted_pdf"

    # Zero-page PDF rejected
    with pytest.raises(ProblemError) as exc:
        pdf_validate.validate_pdf_bytes(
            _make_pdf_bytes(pages=0),
            content_type="application/pdf",
            max_upload_mb=10,
            max_pages=40,
        )
    assert exc.value.status_code == 422 and exc.value.code == "malformed_pdf"

    # Malformed truncated PDF with valid magic bytes rejected
    with pytest.raises(ProblemError) as exc:
        pdf_validate.validate_pdf_bytes(
            b"%PDF-1.7\nnot-actually-valid-xref",
            content_type="application/pdf",
            max_upload_mb=10,
            max_pages=40,
        )
    assert exc.value.status_code == 422 and exc.value.code == "malformed_pdf"


def test_pdf_validate_subprocess_timeout_and_secret_env_isolation() -> None:
    sample = _make_pdf_bytes()
    with patch.object(
        subprocess,
        "run",
        side_effect=subprocess.TimeoutExpired(cmd=["python"], timeout=1.0),
    ) as mock_run:
        with pytest.raises(ProblemError) as exc:
            pdf_validate.validate_pdf_in_subprocess(sample, max_pages=40, timeout_seconds=1.0)
        assert exc.value.status_code == 422
        assert exc.value.code == "pdf_validation_timeout"
        env_passed = mock_run.call_args.kwargs["env"]
        assert "DATABASE_URL" not in env_passed
        assert "SECRET_KEY" not in env_passed
        assert "PROXY_SHARED_SECRET" not in env_passed

    # Malformed child stdout / nonzero exit code fail closed as malformed_pdf.
    with patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(["python"], 1, stdout="", stderr="err"),
    ):
        with pytest.raises(ProblemError) as exc:
            pdf_validate.validate_pdf_in_subprocess(sample, max_pages=40)
        assert exc.value.code == "malformed_pdf"

    with patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(["python"], 0, stdout="not-json", stderr=""),
    ):
        with pytest.raises(ProblemError) as exc:
            pdf_validate.validate_pdf_in_subprocess(sample, max_pages=40)
        assert exc.value.code == "malformed_pdf"


# ---------------------------------------------------------------------------
# API, RBAC, demo org, duplicate, cleanup, audit, and private download tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.OWNER, Role.ADMIN, Role.RIGHTS_REVIEWER, Role.MANAGER])
def test_upload_document_allowed_roles_and_audit(tmp_path: Path, role: Role) -> None:
    client, storage, _tok, csrf, sess, org, mem = _client_with_storage(tmp_path, role=role)
    agreement = _agreement_record(org.id)
    pdf_bytes = _make_pdf_bytes(pages=2)
    expected_sha = hashlib.sha256(pdf_bytes).hexdigest()
    captured: dict[str, Any] = {}

    def _insert_doc(_conn: Any, **kwargs: Any) -> DocumentRecord:
        captured.update(kwargs)
        return DocumentRecord(
            id=kwargs["document_id"],
            org_id=kwargs["org_id"],
            agreement_id=kwargs["agreement_id"],
            kind=kwargs["kind"],
            version_no=kwargs["version_no"],
            sha256=kwargs["sha256"],
            storage_key=kwargs["storage_key"],
            page_count=kwargs["page_count"],
            processing_status=kwargs["processing_status"],
            created_at=datetime.now(UTC),
            created_by=kwargs["created_by"],
        )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash", return_value=sess
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=org),
        patch("app.modules.agreements.repository.get_agreement_for_update", return_value=agreement),
        patch(
            "app.modules.agreements.repository.get_document_by_agreement_sha256", return_value=None
        ),
        patch("app.modules.agreements.repository.next_document_version", return_value=1),
        patch("app.modules.agreements.repository.insert_document", side_effect=_insert_doc),
        patch("app.modules.audit.service.record_event") as mock_audit,
        client,
    ):
        resp = client.post(
            f"/api/v1/agreements/{agreement.id}/documents",
            headers=_headers(csrf=csrf, req_id="req-doc-1"),
            data={"kind": "base"},
            files={"file": ("../../evil.exe", pdf_bytes, "application/pdf")},
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["agreement_id"] == str(agreement.id)
    assert body["kind"] == "base"
    assert body["version_no"] == 1
    assert body["sha256"] == expected_sha
    assert body["page_count"] == 2
    assert body["processing_status"] == "uploaded"
    assert "storage_key" not in body
    assert "job_id" not in body
    assert "original_filename" not in body
    assert "byte_size" not in body

    # Storage key is server-generated UUID path, ignoring client filename completely.
    key = captured["storage_key"]
    assert "evil" not in key
    assert ".." not in key
    assert key.startswith(f"orgs/{org.id}/agreements/{agreement.id}/documents/")
    assert storage.get_bytes(key) == pdf_bytes

    mock_audit.assert_called_once()
    audit_kwargs = mock_audit.call_args.kwargs
    assert audit_kwargs["action"] == AuditAction.DOCUMENT_UPLOADED
    assert audit_kwargs["entity_type"] == AuditEntityType.DOCUMENT
    assert audit_kwargs["request_id"] == "req-doc-1"
    assert "storage_key" not in audit_kwargs["after"]


@pytest.mark.parametrize(
    ("role", "is_demo_org", "uploads_enabled", "expected_code"),
    [
        (Role.VIEWER, False, True, "forbidden"),
        (Role.OWNER, True, True, "forbidden"),
        (Role.ADMIN, True, True, "forbidden"),
        (Role.RIGHTS_REVIEWER, True, True, "forbidden"),
        (Role.MANAGER, True, True, "forbidden"),
        (Role.OWNER, False, False, "uploads_disabled"),
    ],
)
def test_upload_document_denies_viewer_demo_and_disabled(
    tmp_path: Path,
    role: Role,
    is_demo_org: bool,
    uploads_enabled: bool,
    expected_code: str,
) -> None:
    client, _storage, _tok, csrf, sess, org, mem = _client_with_storage(
        tmp_path,
        role=role,
        is_demo_org=is_demo_org,
        uploads_enabled=uploads_enabled,
    )
    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash", return_value=sess
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        client,
    ):
        resp = client.post(
            f"/api/v1/agreements/{uuid.uuid4()}/documents",
            headers=_headers(csrf=csrf),
            data={"kind": "base"},
            files={"file": ("doc.pdf", _make_pdf_bytes(), "application/pdf")},
        )
    assert resp.status_code == 403
    assert resp.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert resp.json()["code"] == expected_code


def test_upload_document_enforces_origin_and_csrf(tmp_path: Path) -> None:
    client, _storage, _tok, csrf, sess, _org, mem = _client_with_storage(tmp_path)
    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash", return_value=sess
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        client,
    ):
        bad_origin = client.post(
            f"/api/v1/agreements/{uuid.uuid4()}/documents",
            headers=_headers(origin="https://evil.example", csrf=csrf),
            data={"kind": "base"},
            files={"file": ("doc.pdf", _make_pdf_bytes(), "application/pdf")},
        )
        bad_csrf = client.post(
            f"/api/v1/agreements/{uuid.uuid4()}/documents",
            headers=_headers(csrf="wrong-csrf"),
            data={"kind": "base"},
            files={"file": ("doc.pdf", _make_pdf_bytes(), "application/pdf")},
        )
    assert bad_origin.status_code == 403
    assert bad_origin.json()["code"] == "origin_not_allowed"
    assert bad_csrf.status_code == 403
    assert bad_csrf.json()["code"] == "csrf_invalid"


def test_upload_duplicate_hash_returns_409_and_cleans_up_on_db_failure(tmp_path: Path) -> None:
    client, storage, _tok, csrf, sess, org, mem = _client_with_storage(tmp_path)
    agreement = _agreement_record(org.id)
    pdf_bytes = _make_pdf_bytes()
    existing_doc = DocumentRecord(
        id=uuid.uuid4(),
        org_id=org.id,
        agreement_id=agreement.id,
        kind="base",
        version_no=1,
        sha256=hashlib.sha256(pdf_bytes).hexdigest(),
        storage_key=f"orgs/{org.id}/agreements/{agreement.id}/documents/existing.pdf",
        page_count=1,
        processing_status="uploaded",
        created_at=datetime.now(UTC),
        created_by=sess.user_id,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash", return_value=sess
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=org),
        patch("app.modules.agreements.repository.get_agreement_for_update", return_value=agreement),
        patch(
            "app.modules.agreements.repository.get_document_by_agreement_sha256",
            return_value=existing_doc,
        ),
        client,
    ):
        dup = client.post(
            f"/api/v1/agreements/{agreement.id}/documents",
            headers=_headers(csrf=csrf),
            data={"kind": "amendment"},
            files={"file": ("doc.pdf", pdf_bytes, "application/pdf")},
        )
    assert dup.status_code == 409
    assert dup.json()["code"] == "duplicate_document"
    assert list(storage.root.rglob("*.pdf")) == []

    # Simulate UniqueViolation race during insert: stored object must be deleted.
    orig_exc = UniqueViolation("duplicate key")
    integrity_err = IntegrityError("insert", {}, orig_exc)
    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash", return_value=sess
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=org),
        patch("app.modules.agreements.repository.get_agreement_for_update", return_value=agreement),
        patch(
            "app.modules.agreements.repository.get_document_by_agreement_sha256", return_value=None
        ),
        patch("app.modules.agreements.repository.next_document_version", return_value=1),
        patch(
            "app.modules.agreements.repository.insert_document",
            side_effect=integrity_err,
        ),
        patch.object(storage, "delete", wraps=storage.delete) as spy_delete,
        client,
    ):
        db_fail = client.post(
            f"/api/v1/agreements/{agreement.id}/documents",
            headers=_headers(csrf=csrf),
            data={"kind": "base"},
            files={"file": ("doc.pdf", pdf_bytes, "application/pdf")},
        )
    assert db_fail.status_code == 500
    spy_delete.assert_called_once()
    assert list(storage.root.rglob("*.pdf")) == []


def test_get_document_and_private_file_download_headers_and_cross_tenant_404(
    tmp_path: Path,
) -> None:
    client, storage, _tok, _csrf, sess, org, mem = _client_with_storage(tmp_path)
    pdf_bytes = _make_pdf_bytes(pages=3)
    doc_id = uuid.uuid4()
    ag_id = uuid.uuid4()
    key = f"orgs/{org.id}/agreements/{ag_id}/documents/{doc_id}.pdf"
    storage.put_bytes(key, pdf_bytes, content_type="application/pdf")
    doc_rec = DocumentRecord(
        id=doc_id,
        org_id=org.id,
        agreement_id=ag_id,
        kind="base",
        version_no=1,
        sha256=hashlib.sha256(pdf_bytes).hexdigest(),
        storage_key=key,
        page_count=3,
        processing_status="uploaded",
        created_at=datetime.now(UTC),
        created_by=sess.user_id,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash", return_value=sess
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.modules.agreements.repository.get_document_by_id", return_value=doc_rec),
        client,
    ):
        meta_resp = client.get(f"/api/v1/documents/{doc_id}", headers=_headers())
        file_resp = client.get(f"/api/v1/documents/{doc_id}/file", headers=_headers())

    assert meta_resp.status_code == 200
    assert meta_resp.json()["page_count"] == 3
    assert "storage_key" not in meta_resp.json()

    assert file_resp.status_code == 200
    assert file_resp.content == pdf_bytes
    assert file_resp.headers["content-type"] == "application/pdf"
    assert file_resp.headers["x-content-type-options"] == "nosniff"
    assert file_resp.headers["cache-control"] == "private, no-store"
    assert file_resp.headers["content-disposition"] == 'attachment; filename="document.pdf"'
    assert file_resp.headers["content-security-policy"] == "sandbox"

    # Cross-tenant lookup returns 404 for both metadata and file download.
    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash", return_value=sess
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.modules.agreements.repository.get_document_by_id", return_value=None),
        client,
    ):
        miss_meta = client.get(f"/api/v1/documents/{uuid.uuid4()}", headers=_headers())
        miss_file = client.get(f"/api/v1/documents/{uuid.uuid4()}/file", headers=_headers())

    assert miss_meta.status_code == 404
    assert miss_meta.json()["code"] == "document_not_found"
    assert miss_file.status_code == 404
    assert miss_file.json()["code"] == "document_not_found"
