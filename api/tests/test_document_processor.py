import logging
import threading
import uuid
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import Connection, Engine

from app.jobs.schemas import (
    ClaimedJob,
    JobNotFoundError,
    JobStage,
    LeaseLostError,
    PermanentJobError,
    RetryableJobError,
)
from app.jobs.worker import JobContext
from app.modules.agreements.geometry import PdfGeometryError
from app.modules.agreements.processor import (
    PROCESS_DOCUMENT_JOB_TYPE,
    build_process_document_handler,
    build_process_document_terminal_failure_handler,
)
from app.modules.agreements.repository import DocumentRecord
from app.storage.base import ObjectNotFoundError, StorageError
from tests.pdf_fixtures import make_clauses_fixture_pdf, make_low_text_pdf


def _fake_engine() -> tuple[MagicMock, MagicMock]:
    engine = MagicMock(spec=Engine)
    conn = MagicMock(spec=Connection)

    @contextmanager
    def _cm():  # type: ignore[no-untyped-def]
        yield conn

    engine.begin.side_effect = _cm
    engine.connect.side_effect = _cm
    return engine, conn


def _doc_record(org_id: uuid.UUID, doc_id: uuid.UUID) -> DocumentRecord:
    return DocumentRecord(
        id=doc_id,
        org_id=org_id,
        agreement_id=uuid.uuid4(),
        kind="base",
        version_no=1,
        sha256="a" * 64,
        storage_key=f"orgs/{org_id}/agreements/ag/documents/{doc_id}.pdf",
        page_count=2,
        processing_status="uploaded",
        created_at=datetime.now(UTC),
        created_by=uuid.uuid4(),
    )


def _job_ctx(
    engine: MagicMock,
    *,
    org_id: uuid.UUID,
    payload: dict[str, Any],
    attempts: int = 1,
    max_attempts: int = 4,
    lease_lost: threading.Event | None = None,
) -> JobContext:
    job = ClaimedJob(
        id=uuid.uuid4(),
        org_id=org_id,
        type=PROCESS_DOCUMENT_JOB_TYPE,
        payload=payload,
        stage=None,
        attempts=attempts,
        max_attempts=max_attempts,
        lease_token=uuid.uuid4(),
        locked_until=datetime.now(UTC) + timedelta(minutes=2),
    )
    return JobContext(engine=engine, job=job, lease_lost=lease_lost or threading.Event())


def test_processor_happy_path_persists_pages_blocks_and_ready(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine, _conn = _fake_engine()
    org_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    doc = _doc_record(org_id, doc_id)
    pdf_bytes = make_clauses_fixture_pdf()
    storage = MagicMock()
    storage.get_bytes.return_value = pdf_bytes
    handler = build_process_document_handler(storage)
    ctx = _job_ctx(engine, org_id=org_id, payload={"document_id": str(doc_id)})

    with (
        caplog.at_level(logging.INFO, logger="licentra.agreements.processor"),
        patch("app.jobs.queue.assert_job_lease_held") as mock_fence,
        patch("app.modules.agreements.repository.get_document_by_id", return_value=doc),
        patch("app.modules.agreements.repository.update_document_processing_status") as mock_status,
        patch("app.modules.agreements.repository.upsert_document_pages") as mock_pages,
        patch("app.modules.agreements.repository.replace_document_text_blocks") as mock_blocks,
    ):
        handler(ctx)

    # Validate, text, segment advance, and final atomic segment persistence are all fenced.
    stages = [c.kwargs.get("stage") for c in mock_fence.call_args_list]
    assert stages == [JobStage.VALIDATE, JobStage.TEXT, JobStage.SEGMENT, JobStage.SEGMENT]
    statuses = [c.kwargs["processing_status"] for c in mock_status.call_args_list]
    assert statuses == ["processing", "ready_for_review"]
    saved_pages = mock_pages.call_args.kwargs["pages"]
    saved_blocks = mock_blocks.call_args.kwargs["blocks"]
    assert len(saved_pages) == 2
    assert len(saved_blocks) >= 3
    assert all(p["geometry_version"] == "1.0" for p in saved_pages)

    # Logs must never contain extracted contract text or storage_key.
    log_text = caplog.text
    assert "Creator grants" not in log_text
    assert doc.storage_key not in log_text


def test_processor_low_text_page_persists_needs_manual_and_clears_stale_blocks() -> None:
    engine, _conn = _fake_engine()
    org_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    doc = _doc_record(org_id, doc_id)
    storage = MagicMock()
    storage.get_bytes.return_value = make_low_text_pdf("")
    handler = build_process_document_handler(storage)
    ctx = _job_ctx(engine, org_id=org_id, payload={"document_id": str(doc_id)})

    with (
        patch("app.jobs.queue.assert_job_lease_held"),
        patch("app.modules.agreements.repository.get_document_by_id", return_value=doc),
        patch("app.modules.agreements.repository.update_document_processing_status") as mock_status,
        patch("app.modules.agreements.repository.upsert_document_pages") as mock_pages,
        patch("app.modules.agreements.repository.replace_document_text_blocks") as mock_blocks,
    ):
        handler(ctx)

    saved_pages = mock_pages.call_args.kwargs["pages"]
    saved_blocks = mock_blocks.call_args.kwargs["blocks"]
    assert saved_pages[0]["text_source"] == "needs_manual"
    assert saved_blocks == []  # Clears any stale blocks from an earlier run.
    assert mock_status.call_args_list[-1].kwargs["processing_status"] == "ready_for_review"


def test_processor_extraction_timeout_and_geometry_errors_are_permanent_d6() -> None:
    for error_code in ("extraction_timeout", "malformed_pdf", "encrypted_pdf"):
        engine, _conn = _fake_engine()
        org_id = uuid.uuid4()
        doc_id = uuid.uuid4()
        doc = _doc_record(org_id, doc_id)
        storage = MagicMock()
        storage.get_bytes.return_value = b"%PDF-1.4 dummy"
        handler = build_process_document_handler(storage)
        ctx = _job_ctx(engine, org_id=org_id, payload={"document_id": str(doc_id)})

        with (
            patch("app.jobs.queue.assert_job_lease_held"),
            patch("app.modules.agreements.repository.get_document_by_id", return_value=doc),
            patch(
                "app.modules.agreements.repository.update_document_processing_status"
            ) as mock_status,
            patch(
                "app.modules.agreements.processor.extract_document_geometry",
                side_effect=PdfGeometryError(error_code),
            ),
            pytest.raises(PermanentJobError) as exc_info,
        ):
            handler(ctx)

        assert exc_info.value.error_code == error_code
        assert mock_status.call_args_list[-1].kwargs["processing_status"] == "failed"


def test_processor_storage_errors_and_missing_document() -> None:
    engine, _conn = _fake_engine()
    org_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    doc = _doc_record(org_id, doc_id)

    # Missing doc -> JobNotFoundError (permanent).
    storage = MagicMock()
    handler = build_process_document_handler(storage)
    ctx = _job_ctx(engine, org_id=org_id, payload={"document_id": str(doc_id)})
    with (
        patch("app.jobs.queue.assert_job_lease_held"),
        patch("app.modules.agreements.repository.get_document_by_id", return_value=None),
        pytest.raises(JobNotFoundError),
    ):
        handler(ctx)

    # Missing file -> PermanentJobError, marks failed.
    storage.get_bytes.side_effect = ObjectNotFoundError("missing")
    with (
        patch("app.jobs.queue.assert_job_lease_held"),
        patch("app.modules.agreements.repository.get_document_by_id", return_value=doc),
        patch("app.modules.agreements.repository.update_document_processing_status") as mock_status,
        pytest.raises(PermanentJobError) as exc_nf,
    ):
        handler(ctx)
    assert exc_nf.value.error_code == "document_file_not_found"
    assert mock_status.call_args_list[-1].kwargs["processing_status"] == "failed"

    # Transient StorageError before final attempt -> RetryableJobError, stays processing.
    storage.get_bytes.side_effect = StorageError("temp")
    with (
        patch("app.jobs.queue.assert_job_lease_held"),
        patch("app.modules.agreements.repository.get_document_by_id", return_value=doc),
        patch("app.modules.agreements.repository.update_document_processing_status") as mock_status,
        pytest.raises(RetryableJobError) as exc_rt,
    ):
        handler(_job_ctx(engine, org_id=org_id, payload={"document_id": str(doc_id)}, attempts=1))
    assert exc_rt.value.error_code == "storage_unavailable"
    assert [c.kwargs["processing_status"] for c in mock_status.call_args_list] == ["processing"]

    # Transient StorageError on final attempt -> RetryableJobError, marks failed.
    with (
        patch("app.jobs.queue.assert_job_lease_held"),
        patch("app.modules.agreements.repository.get_document_by_id", return_value=doc),
        patch("app.modules.agreements.repository.update_document_processing_status") as mock_status,
        pytest.raises(RetryableJobError),
    ):
        handler(
            _job_ctx(
                engine,
                org_id=org_id,
                payload={"document_id": str(doc_id)},
                attempts=4,
                max_attempts=4,
            )
        )
    assert mock_status.call_args_list[-1].kwargs["processing_status"] == "failed"


def test_processor_invalid_payload_and_lease_loss_refuse_writes() -> None:
    engine, _conn = _fake_engine()
    org_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    doc = _doc_record(org_id, doc_id)
    storage = MagicMock()
    handler = build_process_document_handler(storage)

    # Invalid payload.
    with pytest.raises(PermanentJobError) as exc_bad:
        handler(_job_ctx(engine, org_id=org_id, payload={"document_id": "not-a-uuid"}))
    assert exc_bad.value.error_code == "invalid_job_payload"

    # Lease lost before persistence -> no page/block/status writes, no failed transition.
    storage.get_bytes.return_value = make_low_text_pdf("Synthetic, not a real contract.")
    lost = threading.Event()
    ctx = _job_ctx(engine, org_id=org_id, payload={"document_id": str(doc_id)}, lease_lost=lost)

    def _fence_fail(*_args: Any, **kwargs: Any) -> None:
        if kwargs.get("stage") == JobStage.SEGMENT:
            raise LeaseLostError("lost")

    with (
        patch("app.jobs.queue.assert_job_lease_held", side_effect=_fence_fail),
        patch("app.modules.agreements.repository.get_document_by_id", return_value=doc),
        patch("app.modules.agreements.repository.update_document_processing_status") as mock_status,
        patch("app.modules.agreements.repository.upsert_document_pages") as mock_pages,
        patch("app.modules.agreements.repository.replace_document_text_blocks") as mock_blocks,
        pytest.raises(LeaseLostError),
    ):
        handler(ctx)

    mock_pages.assert_not_called()
    mock_blocks.assert_not_called()
    assert [c.kwargs["processing_status"] for c in mock_status.call_args_list] == ["processing"]


def test_terminal_failure_handler_locks_doc_checks_latest_and_guards_status() -> None:
    engine, _conn = _fake_engine()
    org_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    hook = build_process_document_terminal_failure_handler()
    ctx = _job_ctx(engine, org_id=org_id, payload={"document_id": str(doc_id)}, attempts=4)
    events: list[str] = []

    def _lock_doc(*_a: Any, **_kw: Any) -> DocumentRecord:
        events.append("lock_doc")
        return replace(_doc_record(org_id, doc_id), processing_status="processing")

    def _check_latest(*_a: Any, **_kw: Any) -> bool:
        events.append("check_latest")
        return True

    def _mark_failed(*_a: Any, **_kw: Any) -> bool:
        events.append("mark_failed")
        return True

    # Happy path: locks document FOR UPDATE, then checks latest failed job, then marks failed.
    with (
        patch("app.modules.agreements.repository.get_document_for_update", side_effect=_lock_doc),
        patch("app.jobs.queue.is_latest_failed_job", side_effect=_check_latest),
        patch(
            "app.modules.agreements.repository.mark_document_failed_if_current",
            side_effect=_mark_failed,
        ),
    ):
        hook(ctx, "handler_error")
    assert events == ["lock_doc", "check_latest", "mark_failed"]

    # Newer job exists -> must NOT overwrite document status.
    with (
        patch(
            "app.modules.agreements.repository.get_document_for_update",
            return_value=replace(_doc_record(org_id, doc_id), processing_status="uploaded"),
        ),
        patch("app.jobs.queue.is_latest_failed_job", return_value=False),
        patch("app.modules.agreements.repository.mark_document_failed_if_current") as mock_mark,
    ):
        hook(ctx, "handler_error")
    mock_mark.assert_not_called()

    # Document already ready_for_review -> must NOT query jobs or overwrite status.
    with (
        patch(
            "app.modules.agreements.repository.get_document_for_update",
            return_value=replace(_doc_record(org_id, doc_id), processing_status="ready_for_review"),
        ),
        patch("app.jobs.queue.is_latest_failed_job") as mock_latest,
        patch("app.modules.agreements.repository.mark_document_failed_if_current") as mock_mark,
    ):
        hook(ctx, "handler_error")
    mock_latest.assert_not_called()
    mock_mark.assert_not_called()

    # Invalid payload -> safe no-op without opening DB lock.
    bad_ctx = _job_ctx(engine, org_id=org_id, payload={"document_id": "invalid"})
    with patch("app.modules.agreements.repository.get_document_for_update") as mock_lock:
        hook(bad_ctx, "handler_error")
    mock_lock.assert_not_called()
