import hashlib
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import UniqueViolation
from sqlalchemy.exc import IntegrityError

from app.core import idempotency, security
from app.core.config import Settings
from app.core.errors import ProblemError
from app.core.security import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME
from app.jobs import queue as job_queue
from app.main import create_app
from app.modules.agreements import repository as agreements_repo
from app.modules.agreements import service as agreements_service
from app.modules.agreements.pdf_validate import ValidatedPdf
from app.modules.agreements.repository import AgreementRecord, DocumentRecord
from app.modules.agreements.schemas import (
    DocumentKind,
    DocumentProcessingStatus,
    DocumentUploadResponse,
)
from app.modules.audit import service as audit_service
from app.modules.identity import service as identity_service
from app.modules.identity.dependencies import get_active_org_context, get_engine
from app.modules.identity.permissions import Role
from app.modules.identity.repository import OrganizationRecord, UserMembershipRecord
from app.modules.identity.service import ActiveOrgContext, AuthenticatedSession
from app.storage.base import StorageAdapter
from tests.pdf_fixtures import make_clauses_fixture_pdf

_ORIGIN = "https://licentra-8w3.pages.dev"
_PROXY_SECRET = "unit-proxy-shared-secret"
_SECRET_KEY = "unit-signing-secret-key-at-least-32"
_NOW = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)


def _settings() -> Settings:
    return Settings(
        database_url="postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra",  # type: ignore[arg-type]
        deployment_profile="full",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
        proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )


def _ctx(
    *,
    org_id: uuid.UUID | None = None,
    role: Role = Role.OWNER,
    token_hash: str = "h" * 64,
    csrf_token: str = "csrf-token",
) -> ActiveOrgContext:
    oid = org_id or uuid.uuid4()
    uid = uuid.uuid4()
    sess = AuthenticatedSession(
        session_id=uuid.uuid4(),
        token_hash=token_hash,
        user_id=uid,
        email="u@example.com",
        display_name="User",
        active_org_id=oid,
        expires_at=_NOW + timedelta(days=1),
        csrf_token=csrf_token,
    )
    org = OrganizationRecord(id=oid, name="Org", timezone="UTC", is_demo=False, expires_at=None)
    membership = UserMembershipRecord(
        membership_id=uuid.uuid4(),
        org_id=oid,
        org_name="Org",
        org_timezone="UTC",
        org_is_demo=False,
        org_expires_at=None,
        role=role.value,
        created_at=_NOW,
    )
    return ActiveOrgContext(session=sess, org=org, membership=membership, role=role)


def _pdf(data: bytes | None = None, page_count: int = 1) -> ValidatedPdf:
    raw = data if data is not None else make_clauses_fixture_pdf()
    return ValidatedPdf(data=raw, sha256=hashlib.sha256(raw).hexdigest(), page_count=page_count)


class _TrackingStorage(StorageAdapter):
    def __init__(self, *, in_tx_flag: list[bool] | None = None) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts: list[str] = []
        self.deletes: list[tuple[str, bool]] = []
        self._in_tx_flag = in_tx_flag

    def put_bytes(self, key: str, data: bytes, *, content_type: str) -> None:
        assert content_type == "application/pdf"
        self.puts.append(key)
        self.objects[key] = data

    def get_bytes(self, key: str) -> bytes:
        return self.objects[key]

    def delete(self, key: str) -> None:
        in_tx = self._in_tx_flag[0] if self._in_tx_flag is not None else False
        self.deletes.append((key, in_tx))
        self.objects.pop(key, None)

    def exists(self, key: str) -> bool:
        return key in self.objects


def _agreement(org_id: uuid.UUID, agreement_id: uuid.UUID) -> AgreementRecord:
    return AgreementRecord(
        id=agreement_id,
        org_id=org_id,
        brand_id=uuid.uuid4(),
        creator_id=uuid.uuid4(),
        campaign_id=None,
        title="Agreement",
        signed_on=None,
        timezone="UTC",
        status="draft",
        created_at=_NOW,
        updated_at=_NOW,
        created_by=uuid.uuid4(),
    )


def _stored_response_body(
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    *,
    sha256: str,
    kind: str = "base",
) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "org_id": str(org_id),
        "agreement_id": str(agreement_id),
        "kind": kind,
        "version_no": 1,
        "sha256": sha256,
        "page_count": 1,
        "processing_status": DocumentProcessingStatus.UPLOADED.value,
        "created_at": _NOW.isoformat(),
        "created_by": str(uuid.uuid4()),
        "job_id": str(uuid.uuid4()),
    }


def _idem_record(
    org_id: uuid.UUID,
    key: str,
    body_hash: str,
    body: dict[str, Any],
    *,
    expired: bool = False,
) -> idempotency.IdempotencyRecord:
    created = _NOW - timedelta(hours=25) if expired else _NOW
    return idempotency.IdempotencyRecord(
        id=uuid.uuid4(),
        org_id=org_id,
        key=key,
        route="POST /api/v1/agreements/{agreement_id}/documents",
        body_hash=body_hash,
        response_status=202,
        response_body=body,
        expires_at=created + timedelta(hours=24),
        created_at=created,
        created_by=uuid.uuid4(),
    )


def test_parse_idempotency_key_accepts_valid_and_rejects_malformed() -> None:
    assert idempotency.parse_idempotency_key(None) is None
    assert idempotency.parse_idempotency_key("req-123_ABC.v1") == "req-123_ABC.v1"
    assert idempotency.parse_idempotency_key("a" * 128) == "a" * 128

    for bad in ("", "   ", " lead", "trail ", "has space", "a" * 129, "bad\nkey", "caf\u00e9"):
        with pytest.raises(ProblemError) as exc:
            idempotency.parse_idempotency_key(bad)
        assert exc.value.status_code == 400
        assert exc.value.code == "invalid_idempotency_key"


def test_compute_request_body_hash_is_deterministic_and_sensitive() -> None:
    agr_a = str(uuid.uuid4())
    agr_b = str(uuid.uuid4())
    h1 = idempotency.compute_request_body_hash(
        {"agreement_id": agr_a, "kind": "base", "sha256": "a" * 64, "size_bytes": 100}
    )
    h2 = idempotency.compute_request_body_hash(
        {"size_bytes": 100, "sha256": "a" * 64, "kind": "base", "agreement_id": agr_a}
    )
    assert h1 == h2
    assert len(h1) == 64

    assert (
        idempotency.compute_request_body_hash(
            {"agreement_id": agr_b, "kind": "base", "sha256": "a" * 64, "size_bytes": 100}
        )
        != h1
    )
    assert (
        idempotency.compute_request_body_hash(
            {"agreement_id": agr_a, "kind": "amendment", "sha256": "a" * 64, "size_bytes": 100}
        )
        != h1
    )
    assert (
        idempotency.compute_request_body_hash(
            {"agreement_id": agr_a, "kind": "base", "sha256": "b" * 64, "size_bytes": 100}
        )
        != h1
    )
    assert (
        idempotency.compute_request_body_hash(
            {"agreement_id": agr_a, "kind": "base", "sha256": "a" * 64, "size_bytes": 101}
        )
        != h1
    )


def test_router_rejects_bad_idempotency_key_before_pdf_validation_and_sets_replay_header() -> None:
    settings = _settings()
    raw_tok = "tok"
    token_hash = security.hash_token(raw_tok)
    csrf_token = security.generate_csrf_token(_SECRET_KEY, token_hash)
    ctx = _ctx(role=Role.OWNER, token_hash=token_hash, csrf_token=csrf_token)
    agr_id = uuid.uuid4()
    pdf = _pdf()
    storage = _TrackingStorage()
    app = create_app(
        settings=settings,
        engine=object(),  # type: ignore[arg-type]
        startup_check=lambda _: None,
    )
    app.state.storage_adapter = storage
    app.dependency_overrides[get_engine] = lambda: object()
    app.dependency_overrides[get_active_org_context] = lambda: ctx

    headers = {
        "X-Proxy-Secret": _PROXY_SECRET,
        "X-Client-IP": "198.51.100.1",
        "Origin": _ORIGIN,
        CSRF_HEADER_NAME: csrf_token,
    }
    body_json = _stored_response_body(ctx.org.id, agr_id, sha256=pdf.sha256)
    expected_result = agreements_service.UploadDocumentResult(
        body=DocumentUploadResponse.model_validate(body_json),
        replayed=True,
    )

    with (
        TestClient(app, base_url=_ORIGIN) as client,
        patch(
            "app.modules.identity.service.get_authenticated_session",
            return_value=ctx.session,
        ),
        patch(
            "app.modules.identity.service.resolve_active_org_context",
            return_value=ctx,
        ),
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_tok)
        client.cookies.set(CSRF_COOKIE_NAME, csrf_token)

        with patch("app.modules.agreements.router.validate_pdf_upload") as mock_validate:
            bad_resp = client.post(
                f"/api/v1/agreements/{agr_id}/documents",
                data={"kind": "base"},
                files={"file": ("contract.pdf", pdf.data, "application/pdf")},
                headers={**headers, "Idempotency-Key": "invalid key"},
            )
            assert bad_resp.status_code == 400
            assert bad_resp.json()["code"] == "invalid_idempotency_key"
            mock_validate.assert_not_called()

        with (
            patch("app.modules.agreements.router.validate_pdf_upload", return_value=pdf),
            patch(
                "app.modules.agreements.service.upload_document_with_idempotency",
                return_value=expected_result,
            ) as mock_upload,
        ):
            ok_resp = client.post(
                f"/api/v1/agreements/{agr_id}/documents",
                data={"kind": "base"},
                files={"file": ("contract.pdf", pdf.data, "application/pdf")},
                headers={**headers, "Idempotency-Key": "idem-ok-1"},
            )
            assert ok_resp.status_code == 202
            assert ok_resp.headers["Idempotent-Replay"] == "true"
            assert "storage_key" not in ok_resp.json()
            assert mock_upload.call_args.kwargs["idempotency_key"] == "idem-ok-1"


def test_preflight_replay_and_expired_reserved_row_and_conflict() -> None:
    ctx = _ctx()
    agr_id = uuid.uuid4()
    pdf = _pdf()
    body_hash = idempotency.compute_request_body_hash(
        {
            "agreement_id": str(agr_id),
            "kind": "base",
            "sha256": pdf.sha256,
            "size_bytes": len(pdf.data),
        }
    )
    stored_body = _stored_response_body(ctx.org.id, agr_id, sha256=pdf.sha256)
    expired_rec = _idem_record(ctx.org.id, "k-exp", body_hash, stored_body, expired=True)
    storage = _TrackingStorage()

    @contextmanager
    def _fake_connect(*_a: Any, **_kw: Any) -> Any:
        yield object()

    with (
        patch.object(agreements_service, "tenant_connect", _fake_connect),
        patch.object(idempotency, "get_idempotency_record", return_value=expired_rec),
    ):
        replayed = agreements_service.upload_document_with_idempotency(
            object(),  # type: ignore[arg-type]
            ctx,
            storage,
            agreement_id=agr_id,
            kind=DocumentKind.BASE,
            validated_pdf=pdf,
            uploads_enabled=True,
            idempotency_key="k-exp",
        )
        assert replayed.replayed is True
        assert str(replayed.body.id) == stored_body["id"]
        assert storage.puts == []

        with pytest.raises(ProblemError) as exc:
            agreements_service.upload_document_with_idempotency(
                object(),  # type: ignore[arg-type]
                ctx,
                storage,
                agreement_id=agr_id,
                kind=DocumentKind.AMENDMENT,
                validated_pdf=pdf,
                uploads_enabled=True,
                idempotency_key="k-exp",
            )
        assert exc.value.status_code == 409
        assert exc.value.code == "idempotency_key_conflict"
        assert storage.puts == []


def test_race_loser_deletes_only_own_object_after_tx_exit() -> None:
    ctx = _ctx()
    agr_id = uuid.uuid4()
    pdf = _pdf()
    body_hash = idempotency.compute_request_body_hash(
        {
            "agreement_id": str(agr_id),
            "kind": "base",
            "sha256": pdf.sha256,
            "size_bytes": len(pdf.data),
        }
    )
    winner_body = _stored_response_body(ctx.org.id, agr_id, sha256=pdf.sha256)
    winner_rec = _idem_record(ctx.org.id, "k-race", body_hash, winner_body)
    in_tx = [False]
    storage = _TrackingStorage(in_tx_flag=in_tx)
    woke: list[bool] = []

    class _FakeWorker:
        def wake(self) -> None:
            woke.append(True)

    @contextmanager
    def _fake_connect(*_a: Any, **_kw: Any) -> Any:
        yield object()

    @contextmanager
    def _fake_begin(*_a: Any, **_kw: Any) -> Any:
        in_tx[0] = True
        try:
            yield object()
        finally:
            in_tx[0] = False

    with (
        patch.object(agreements_service, "tenant_connect", _fake_connect),
        patch.object(agreements_service, "tenant_begin", _fake_begin),
        patch.object(
            agreements_repo,
            "get_agreement_by_id",
            return_value=_agreement(ctx.org.id, agr_id),
        ),
        patch.object(
            agreements_repo,
            "get_document_by_agreement_sha256",
            return_value=None,
        ),
        patch.object(
            identity_service,
            "lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch.object(
            idempotency,
            "get_idempotency_record",
            side_effect=[None, winner_rec],
        ),
    ):
        result = agreements_service.upload_document_with_idempotency(
            object(),  # type: ignore[arg-type]
            ctx,
            storage,
            agreement_id=agr_id,
            kind=DocumentKind.BASE,
            validated_pdf=pdf,
            uploads_enabled=True,
            job_worker=_FakeWorker(),  # type: ignore[arg-type]
            idempotency_key="k-race",
        )

    assert result.replayed is True
    assert str(result.body.id) == winner_body["id"]
    assert len(storage.puts) == 1
    assert storage.deletes == [(storage.puts[0], False)]
    assert storage.objects == {}
    assert woke == []


def test_race_loser_conflict_and_integrity_error_delete_after_tx_exit() -> None:
    ctx = _ctx()
    agr_id = uuid.uuid4()
    pdf = _pdf()
    wrong_hash = "0" * 64
    winner_body = _stored_response_body(ctx.org.id, agr_id, sha256="f" * 64)
    winner_rec = _idem_record(ctx.org.id, "k-diff", wrong_hash, winner_body)
    in_tx = [False]
    storage = _TrackingStorage(in_tx_flag=in_tx)

    @contextmanager
    def _fake_connect(*_a: Any, **_kw: Any) -> Any:
        yield object()

    @contextmanager
    def _fake_begin(*_a: Any, **_kw: Any) -> Any:
        in_tx[0] = True
        try:
            yield object()
        finally:
            in_tx[0] = False

    with (
        patch.object(agreements_service, "tenant_connect", _fake_connect),
        patch.object(agreements_service, "tenant_begin", _fake_begin),
        patch.object(
            agreements_repo,
            "get_agreement_by_id",
            return_value=_agreement(ctx.org.id, agr_id),
        ),
        patch.object(
            agreements_repo,
            "get_document_by_agreement_sha256",
            return_value=None,
        ),
        patch.object(
            identity_service,
            "lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch.object(idempotency, "get_idempotency_record", side_effect=[None, winner_rec]),
    ):
        with pytest.raises(ProblemError) as exc:
            agreements_service.upload_document_with_idempotency(
                object(),  # type: ignore[arg-type]
                ctx,
                storage,
                agreement_id=agr_id,
                kind=DocumentKind.BASE,
                validated_pdf=pdf,
                uploads_enabled=True,
                idempotency_key="k-diff",
            )
        assert exc.value.status_code == 409
        assert exc.value.code == "idempotency_key_conflict"

    assert len(storage.puts) == 1
    assert storage.deletes == [(storage.puts[0], False)]

    # Defensive UniqueViolation mapping also cleans up strictly after tx exit.
    in_tx2 = [False]
    storage2 = _TrackingStorage(in_tx_flag=in_tx2)

    @contextmanager
    def _fake_begin2(*_a: Any, **_kw: Any) -> Any:
        in_tx2[0] = True
        try:
            yield object()
        finally:
            in_tx2[0] = False

    fake_diag = type("Diag", (), {"constraint_name": idempotency.IDEMPOTENCY_UNIQUE_CONSTRAINT})()
    fake_uv = UniqueViolation("dup")
    fake_uv._diag = fake_diag  # type: ignore[attr-defined]
    fake_ie = IntegrityError("stmt", {}, fake_uv)
    doc = DocumentRecord(
        id=uuid.uuid4(),
        org_id=ctx.org.id,
        agreement_id=agr_id,
        kind="base",
        version_no=1,
        sha256=pdf.sha256,
        storage_key="k",
        page_count=1,
        processing_status="uploaded",
        created_at=_NOW,
        created_by=ctx.session.user_id,
    )
    with (
        patch.object(agreements_service, "tenant_connect", _fake_connect),
        patch.object(agreements_service, "tenant_begin", _fake_begin2),
        patch.object(
            agreements_repo,
            "get_agreement_by_id",
            return_value=_agreement(ctx.org.id, agr_id),
        ),
        patch.object(
            agreements_repo,
            "get_agreement_for_update",
            return_value=_agreement(ctx.org.id, agr_id),
        ),
        patch.object(
            agreements_repo,
            "get_document_by_agreement_sha256",
            return_value=None,
        ),
        patch.object(agreements_repo, "next_document_version", return_value=1),
        patch.object(agreements_repo, "insert_document", return_value=doc),
        patch.object(audit_service, "record_event"),
        patch.object(
            job_queue,
            "enqueue_job",
            return_value=type("Enq", (), {"job_id": uuid.uuid4(), "created": True})(),
        ),
        patch.object(
            identity_service,
            "lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch.object(idempotency, "get_idempotency_record", return_value=None),
        patch.object(idempotency, "insert_idempotency_record", side_effect=fake_ie),
        patch.object(
            agreements_service,
            "_is_unique_violation",
            side_effect=lambda _exc, cname: cname == idempotency.IDEMPOTENCY_UNIQUE_CONSTRAINT,
        ),
    ):
        with pytest.raises(ProblemError) as exc2:
            agreements_service.upload_document_with_idempotency(
                object(),  # type: ignore[arg-type]
                ctx,
                storage2,
                agreement_id=agr_id,
                kind=DocumentKind.BASE,
                validated_pdf=pdf,
                uploads_enabled=True,
                idempotency_key="k-unique",
            )
        assert exc2.value.status_code == 409
        assert exc2.value.code == "idempotency_key_conflict"

    assert len(storage2.puts) == 1
    assert storage2.deletes == [(storage2.puts[0], False)]
