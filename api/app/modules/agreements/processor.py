"""Document processing job handler: validate -> text -> segment."""

import logging
import uuid
from typing import Any

from app.core.tenancy import tenant_begin
from app.jobs import queue
from app.jobs.schemas import (
    JobNotFoundError,
    JobStage,
    LeaseLostError,
    PermanentJobError,
    RetryableJobError,
)
from app.jobs.worker import JobContext, JobHandler, TerminalFailureHandler
from app.modules.agreements import repository
from app.modules.agreements.geometry import (
    DEFAULT_MAX_PAGES,
    PdfGeometryError,
    extract_document_geometry,
)
from app.modules.agreements.schemas import DocumentProcessingStatus
from app.modules.agreements.segment import segment_page_words
from app.storage.base import ObjectNotFoundError, StorageAdapter, StorageError

PROCESS_DOCUMENT_JOB_TYPE = "process_document"
logger = logging.getLogger("licentra.agreements.processor")


def document_job_dedupe_key(document_id: uuid.UUID) -> str:
    """Return the active-job deduplication key for ``document_id``."""
    return f"document:{document_id}"


def _parse_document_id(payload: dict[str, Any]) -> uuid.UUID:
    raw = payload.get("document_id")
    if not isinstance(raw, str) or not raw.strip():
        raise PermanentJobError("invalid_job_payload")
    try:
        return uuid.UUID(raw.strip())
    except ValueError as exc:
        raise PermanentJobError("invalid_job_payload") from exc


def _mark_document_failed_fenced(ctx: JobContext, *, document_id: uuid.UUID) -> None:
    """Best-effort fenced transition to ``failed`` on terminal job error."""
    if ctx.lease_lost.is_set():
        return
    try:
        with tenant_begin(ctx.engine, org_id=ctx.job.org_id) as conn:
            queue.assert_job_lease_held(
                conn,
                org_id=ctx.job.org_id,
                job_id=ctx.job.id,
                lease_token=ctx.job.lease_token,
            )
            repository.update_document_processing_status(
                conn,
                org_id=ctx.job.org_id,
                document_id=document_id,
                processing_status=DocumentProcessingStatus.FAILED.value,
            )
    except LeaseLostError:
        logger.warning(
            "document_fail_status_fenced job_id=%s document_id=%s",
            ctx.job.id,
            document_id,
        )
    except Exception as exc:
        logger.error(
            "document_fail_status_error job_id=%s document_id=%s error_type=%s",
            ctx.job.id,
            document_id,
            type(exc).__name__,
        )


def build_process_document_handler(
    storage: StorageAdapter,
    *,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> JobHandler:
    """Create the lease-fenced ``process_document`` worker handler.

    No database transaction is held open during storage I/O, PDF extraction,
    or block segmentation. All writes are fenced by ``assert_job_lease_held``.
    """

    def _handle(ctx: JobContext) -> None:
        document_id = _parse_document_id(ctx.job.payload)
        try:
            # 1. Stage validate (short fenced transaction).
            if ctx.lease_lost.is_set():
                raise LeaseLostError("Job lease was lost.")
            with tenant_begin(ctx.engine, org_id=ctx.job.org_id) as conn:
                queue.assert_job_lease_held(
                    conn,
                    org_id=ctx.job.org_id,
                    job_id=ctx.job.id,
                    lease_token=ctx.job.lease_token,
                    stage=JobStage.VALIDATE,
                )
                doc = repository.get_document_by_id(
                    conn,
                    org_id=ctx.job.org_id,
                    document_id=document_id,
                )
                if doc is None:
                    raise JobNotFoundError("document_not_found")
                repository.update_document_processing_status(
                    conn,
                    org_id=ctx.job.org_id,
                    document_id=document_id,
                    processing_status=DocumentProcessingStatus.PROCESSING.value,
                )

            # 2. Storage read (OUTSIDE any database transaction).
            if ctx.lease_lost.is_set():
                raise LeaseLostError("Job lease was lost.")
            try:
                pdf_bytes = storage.get_bytes(doc.storage_key)
            except ObjectNotFoundError as exc:
                raise PermanentJobError("document_file_not_found") from exc
            except StorageError as exc:
                raise RetryableJobError("storage_unavailable") from exc

            # 3. Stage text (fenced stage write -> subprocess extraction outside DB tx).
            ctx.advance_stage(JobStage.TEXT)
            try:
                extracted_pages = extract_document_geometry(pdf_bytes, max_pages=max_pages)
            except PdfGeometryError as exc:
                # D6: extraction_timeout and all geometry errors are permanent failures.
                raise PermanentJobError(exc.error_code) from exc

            # 4. Stage segment (fenced stage write -> pure segmentation outside DB tx).
            ctx.advance_stage(JobStage.SEGMENT)
            page_rows: list[dict[str, Any]] = []
            block_rows: list[dict[str, Any]] = []
            for page in extracted_pages:
                page_rows.append(
                    {
                        "page_no": page.page_no,
                        "width_pt": page.width_pt,
                        "height_pt": page.height_pt,
                        "rotation": page.rotation,
                        "crop_box": page.crop_box.as_dict(),
                        "text_source": page.text_source,
                        "geometry_version": page.geometry_version,
                    }
                )
                if page.words:
                    for block in segment_page_words(page.page_no, page.words):
                        block_rows.append(
                            {
                                "page_no": block.page_no,
                                "ordinal": block.ordinal,
                                "block_key": block.block_key,
                                "section_label": block.section_label,
                                "text": block.text,
                                "words": [w.as_dict() for w in block.words],
                                "bbox": block.bbox.as_dict() if block.bbox is not None else None,
                            }
                        )

            # 5. Atomic fenced persistence of pages, blocks, stale cleanup, and status.
            if ctx.lease_lost.is_set():
                raise LeaseLostError("Job lease was lost.")
            with tenant_begin(ctx.engine, org_id=ctx.job.org_id) as conn:
                queue.assert_job_lease_held(
                    conn,
                    org_id=ctx.job.org_id,
                    job_id=ctx.job.id,
                    lease_token=ctx.job.lease_token,
                    stage=JobStage.SEGMENT,
                )
                repository.upsert_document_pages(
                    conn,
                    org_id=ctx.job.org_id,
                    document_id=document_id,
                    pages=page_rows,
                )
                repository.replace_document_text_blocks(
                    conn,
                    org_id=ctx.job.org_id,
                    document_id=document_id,
                    blocks=block_rows,
                )
                repository.update_document_processing_status(
                    conn,
                    org_id=ctx.job.org_id,
                    document_id=document_id,
                    processing_status=DocumentProcessingStatus.READY_FOR_REVIEW.value,
                )
            logger.info(
                "document_processed job_id=%s document_id=%s pages=%d blocks=%d",
                ctx.job.id,
                document_id,
                len(page_rows),
                len(block_rows),
            )
        except LeaseLostError:
            raise
        except JobNotFoundError:
            raise
        except PermanentJobError:
            _mark_document_failed_fenced(ctx, document_id=document_id)
            raise
        except RetryableJobError:
            if ctx.job.attempts >= ctx.job.max_attempts:
                _mark_document_failed_fenced(ctx, document_id=document_id)
            raise

    return _handle


def build_process_document_terminal_failure_handler() -> TerminalFailureHandler:
    """Return a concurrency-safe terminal-failure callback for ``process_document``.

    Serializes with ``request_document_extraction`` on the target ``documents`` row
    (``FOR UPDATE``) and executes a fresh ``READ COMMITTED`` latest-job check strictly
    after acquiring that lock so an older failed job can never overwrite a newer
    re-queued or succeeded extraction.
    """

    def _on_terminal_failure(ctx: JobContext, _error_code: str) -> None:
        try:
            document_id = _parse_document_id(ctx.job.payload)
        except PermanentJobError:
            return
        with tenant_begin(ctx.engine, org_id=ctx.job.org_id) as conn:
            doc = repository.get_document_for_update(
                conn,
                org_id=ctx.job.org_id,
                document_id=document_id,
            )
            if doc is None or doc.processing_status not in (
                DocumentProcessingStatus.UPLOADED.value,
                DocumentProcessingStatus.PROCESSING.value,
            ):
                return
            if not queue.is_latest_failed_job(
                conn,
                org_id=ctx.job.org_id,
                job_id=ctx.job.id,
                job_type=PROCESS_DOCUMENT_JOB_TYPE,
                dedupe_key=document_job_dedupe_key(document_id),
            ):
                return
            repository.mark_document_failed_if_current(
                conn,
                org_id=ctx.job.org_id,
                document_id=document_id,
            )

    return _on_terminal_failure
