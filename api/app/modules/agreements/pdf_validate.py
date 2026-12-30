"""Bounded streaming upload reader and subprocess-isolated PDF validation."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Final

from fastapi import UploadFile
from starlette.concurrency import run_in_threadpool

from app.core.errors import ProblemError

ALLOWED_PDF_CONTENT_TYPES: Final[frozenset[str]] = frozenset(
    {"application/pdf", "application/octet-stream"}
)
PDF_MAGIC_BYTES: Final[bytes] = b"%PDF-"
DEFAULT_SUBPROCESS_TIMEOUT_SECONDS: Final[float] = 10.0
STREAM_CHUNK_SIZE: Final[int] = 64 * 1024

_CHILD_VALIDATE_SCRIPT: Final[str] = (
    "import json, sys\n"
    "from pypdf import PdfReader\n"
    "path = sys.argv[1]\n"
    "max_pages = int(sys.argv[2])\n"
    "try:\n"
    "    reader = PdfReader(path, strict=True)\n"
    "    if reader.is_encrypted:\n"
    "        print(json.dumps({'ok': False, 'error_code': 'encrypted_pdf'}))\n"
    "        raise SystemExit(0)\n"
    "    page_count = len(reader.pages)\n"
    "    if page_count < 1:\n"
    "        print(json.dumps({'ok': False, 'error_code': 'malformed_pdf'}))\n"
    "        raise SystemExit(0)\n"
    "    if page_count > max_pages:\n"
    "        print(json.dumps({'ok': False, 'error_code': 'too_many_pages'}))\n"
    "        raise SystemExit(0)\n"
    "    print(json.dumps({'ok': True, 'page_count': page_count}))\n"
    "except Exception:\n"
    "    print(json.dumps({'ok': False, 'error_code': 'malformed_pdf'}))\n"
)


@dataclass(frozen=True, slots=True)
class ValidatedPdf:
    """Validated PDF bytes, lowercase SHA-256 hex digest, and physical page count."""

    data: bytes
    sha256: str
    page_count: int


def _safe_child_env() -> dict[str, str]:
    """Build a minimal environment so the PDF parser never sees runtime secrets."""
    allowed_keys = ("PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR", "PYTHONNOUSERSITE")
    env = {key: os.environ[key] for key in allowed_keys if key in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def validate_declared_content_type(raw_content_type: str | None) -> str:
    """Accept only ``application/pdf`` or ``application/octet-stream``."""
    base = (raw_content_type or "").split(";", 1)[0].strip().lower()
    if base not in ALLOWED_PDF_CONTENT_TYPES:
        raise ProblemError(
            status_code=422,
            code="invalid_pdf_type",
            title="Unsupported file type",
            detail="Only PDF uploads are accepted.",
        )
    return base


def _validate_pdf_magic(data: bytes) -> None:
    if not data.startswith(PDF_MAGIC_BYTES):
        raise ProblemError(
            status_code=422,
            code="invalid_pdf_type",
            title="Uploaded file is not a valid PDF",
        )


async def read_upload_bounded(
    upload: UploadFile,
    *,
    max_bytes: int,
    chunk_size: int = STREAM_CHUNK_SIZE,
) -> tuple[bytes, str]:
    """Stream ``upload`` up to ``max_bytes + 1`` sentinel while computing SHA-256."""
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive.")
    limit_plus_one = max_bytes + 1
    hasher = hashlib.sha256()
    buffer = bytearray()
    total = 0

    while total < limit_plus_one:
        to_read = min(chunk_size, limit_plus_one - total)
        chunk = await upload.read(to_read)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ProblemError(
                status_code=413,
                code="file_too_large",
                title="Uploaded file exceeds the maximum allowed size",
            )
        hasher.update(chunk)
        buffer.extend(chunk)

    if total == 0:
        raise ProblemError(
            status_code=422,
            code="empty_file",
            title="Uploaded file is empty",
        )
    return bytes(buffer), hasher.hexdigest()


def _parse_child_result(stdout: str, *, max_pages: int) -> int:
    try:
        payload = json.loads(stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError, ValueError):
        raise ProblemError(
            status_code=422,
            code="malformed_pdf",
            title="PDF file is malformed",
        ) from None
    if not isinstance(payload, dict):
        raise ProblemError(
            status_code=422,
            code="malformed_pdf",
            title="PDF file is malformed",
        )
    if payload.get("ok") is True:
        page_count = payload.get("page_count")
        if (
            isinstance(page_count, bool)
            or not isinstance(page_count, int)
            or page_count < 1
            or page_count > max_pages
        ):
            raise ProblemError(
                status_code=422,
                code="malformed_pdf",
                title="PDF file is malformed",
            )
        return page_count

    error_code = payload.get("error_code")
    if error_code == "encrypted_pdf":
        raise ProblemError(
            status_code=422,
            code="encrypted_pdf",
            title="Encrypted PDF files are not allowed",
        )
    if error_code == "too_many_pages":
        raise ProblemError(
            status_code=422,
            code="too_many_pages",
            title="PDF exceeds the maximum allowed page count",
        )
    raise ProblemError(
        status_code=422,
        code="malformed_pdf",
        title="PDF file is malformed",
    )


def validate_pdf_in_subprocess(
    data: bytes,
    *,
    max_pages: int,
    timeout_seconds: float = DEFAULT_SUBPROCESS_TIMEOUT_SECONDS,
) -> int:
    """Validate PDF structure, encryption, and page count in an isolated child process."""
    if max_pages < 1:
        raise ValueError("max_pages must be positive.")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive.")

    tmp_path: str | None = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="licentra-pdf-", suffix=".pdf")
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        try:
            proc = subprocess.run(
                [sys.executable, "-c", _CHILD_VALIDATE_SCRIPT, tmp_path, str(max_pages)],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
                env=_safe_child_env(),
            )
        except subprocess.TimeoutExpired:
            raise ProblemError(
                status_code=422,
                code="pdf_validation_timeout",
                title="PDF validation timed out",
            ) from None
        if proc.returncode != 0:
            raise ProblemError(
                status_code=422,
                code="malformed_pdf",
                title="PDF file is malformed",
            )
        return _parse_child_result(proc.stdout, max_pages=max_pages)
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def validate_pdf_bytes(
    data: bytes,
    *,
    content_type: str | None,
    max_upload_mb: int,
    max_pages: int,
    timeout_seconds: float = DEFAULT_SUBPROCESS_TIMEOUT_SECONDS,
) -> ValidatedPdf:
    """Synchronously validate raw PDF bytes (used directly in unit tests)."""
    validate_declared_content_type(content_type)
    max_bytes = max_upload_mb * 1024 * 1024
    if not data:
        raise ProblemError(status_code=422, code="empty_file", title="Uploaded file is empty")
    if len(data) > max_bytes:
        raise ProblemError(
            status_code=413,
            code="file_too_large",
            title="Uploaded file exceeds the maximum allowed size",
        )
    _validate_pdf_magic(data)
    page_count = validate_pdf_in_subprocess(
        data,
        max_pages=max_pages,
        timeout_seconds=timeout_seconds,
    )
    digest = hashlib.sha256(data).hexdigest()
    return ValidatedPdf(data=data, sha256=digest, page_count=page_count)


async def validate_pdf_upload(
    upload: UploadFile,
    *,
    max_upload_mb: int,
    max_pages: int,
    timeout_seconds: float = DEFAULT_SUBPROCESS_TIMEOUT_SECONDS,
) -> ValidatedPdf:
    """Stream and validate a FastAPI ``UploadFile`` outside any database transaction."""
    validate_declared_content_type(upload.content_type)
    max_bytes = max_upload_mb * 1024 * 1024
    data, digest = await read_upload_bounded(upload, max_bytes=max_bytes)
    _validate_pdf_magic(data)
    page_count = await run_in_threadpool(
        validate_pdf_in_subprocess,
        data,
        max_pages=max_pages,
        timeout_seconds=timeout_seconds,
    )
    return ValidatedPdf(data=data, sha256=digest, page_count=page_count)
