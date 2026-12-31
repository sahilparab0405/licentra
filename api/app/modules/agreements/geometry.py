"""Subprocess-isolated PDF text and canonical geometry extraction (geometry v1.0)."""

import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Final, Literal

from app.modules.agreements.pdf_validate import _safe_child_env

GEOMETRY_VERSION: Final[str] = "1.0"
LOW_TEXT_MIN_NON_WS_CHARS: Final[int] = 20
DEFAULT_MAX_PAGES: Final[int] = 40
DEFAULT_MAX_WORDS_PER_PAGE: Final[int] = 5_000
DEFAULT_MAX_WORDS_PER_DOC: Final[int] = 50_000
DEFAULT_MAX_STDOUT_BYTES: Final[int] = 10 * 1024 * 1024
DEFAULT_EXTRACTION_TIMEOUT_SECONDS: Final[float] = 30.0
_EPS: Final[float] = 1e-6
_READ_CHUNK_BYTES: Final[int] = 64 * 1024

TextSource = Literal["pdf_text", "needs_manual"]
VALID_ROTATIONS: Final[frozenset[int]] = frozenset({0, 90, 180, 270})

_CHILD_EXTRACT_SCRIPT: Final[str] = r"""
import json, math, sys
import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pypdf import PdfReader

path = sys.argv[1]
max_pages = int(sys.argv[2])
max_words_per_page = int(sys.argv[3])
max_words_per_doc = int(sys.argv[4])
low_text_min = int(sys.argv[5])
geom_version = sys.argv[6]
eps = 1e-6

def emit(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()

def finite_box(raw):
    if raw is None or len(raw) != 4:
        return None
    vals = []
    for v in raw:
        f = float(v)
        if not math.isfinite(f):
            return None
        vals.append(f)
    x0, y0, x1, y1 = vals
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)

def norm_rot(raw):
    if isinstance(raw, bool):
        return None
    try:
        f = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f != int(f):
        return None
    deg = int(f)
    if deg % 90 != 0:
        return None
    return deg % 360

def disp_crop_box(raw_cb, raw_mb, page_bbox, rot):
    mx0, my0, mx1, my1 = raw_mb
    cx0, cy0, cx1, cy1 = raw_cb
    bx0, by0 = float(page_bbox[0]), float(page_bbox[1])
    cw = cx1 - cx0
    ch = cy1 - cy0
    if rot == 0:
        x0, y0 = bx0 + (cx0 - mx0), by0 + (my1 - cy1)
        return (x0, y0, x0 + cw, y0 + ch)
    if rot == 90:
        x0, y0 = bx0 + (cy0 - my0), by0 + (cx0 - mx0)
        return (x0, y0, x0 + ch, y0 + cw)
    if rot == 180:
        x0, y0 = bx0 + (mx1 - cx1), by0 + (cy0 - my0)
        return (x0, y0, x0 + cw, y0 + ch)
    x0, y0 = bx0 + (my1 - cy1), by0 + (mx1 - cx1)
    return (x0, y0, x0 + ch, y0 + cw)

def group_chars_into_words(chars, rot, dc, cw, ch):
    # Group pdfplumber chars along the PDF reading direction so 180/270 text is not reversed.
    words = []
    cur_text = []
    cur_x0 = cur_top = cur_x1 = cur_bot = None
    prev_char = None

    def flush():
        nonlocal cur_text, cur_x0, cur_top, cur_x1, cur_bot
        if not cur_text:
            return
        text = "".join(cur_text).strip()
        cur_text = []
        x0, top, x1, bot = cur_x0, cur_top, cur_x1, cur_bot
        cur_x0 = cur_top = cur_x1 = cur_bot = None
        if not text:
            return
        nx0 = (x0 - dc[0]) / cw
        ny0 = (top - dc[1]) / ch
        nx1 = (x1 - dc[0]) / cw
        ny1 = (bot - dc[1]) / ch
        if nx1 <= 0.0 - eps or nx0 >= 1.0 + eps or ny1 <= 0.0 - eps or ny0 >= 1.0 + eps:
            return
        nx0 = max(0.0, min(1.0, nx0))
        ny0 = max(0.0, min(1.0, ny0))
        nx1 = max(0.0, min(1.0, nx1))
        ny1 = max(0.0, min(1.0, ny1))
        if not all(math.isfinite(v) for v in (nx0, ny0, nx1, ny1)):
            return
        if nx1 <= nx0 or ny1 <= ny0:
            return
        words.append({
            "text": text,
            "x0": round(nx0, 6),
            "y0": round(ny0, 6),
            "x1": round(nx1, 6),
            "y1": round(ny1, 6),
        })

    for ch_obj in chars:
        t = ch_obj.get("text", "")
        if not t or t.isspace():
            flush()
            prev_char = None
            continue
        cx0 = float(ch_obj["x0"])
        ctop = float(ch_obj["top"])
        cx1 = float(ch_obj["x1"])
        cbot = float(ch_obj["bottom"])
        if not all(math.isfinite(v) for v in (cx0, ctop, cx1, cbot)):
            continue
        size = float(ch_obj.get("size") or 0.0)
        if not math.isfinite(size) or size <= 0.0:
            size = max(abs(cbot - ctop), abs(cx1 - cx0), 1.0)
        split = False
        if prev_char is not None:
            px0, ptop, px1, pbot, psize = prev_char
            tol_perp = max(size, psize) * 0.6
            gap_thresh = max(size, psize) * 0.25
            if rot == 0:
                mid_diff = abs(((ctop + cbot) * 0.5) - ((ptop + pbot) * 0.5))
                gap = cx0 - px1
                split = mid_diff > tol_perp or gap > gap_thresh or gap < -max(size, psize) * 0.5
            elif rot == 90:
                mid_diff = abs(((cx0 + cx1) * 0.5) - ((px0 + px1) * 0.5))
                gap = ctop - pbot
                split = mid_diff > tol_perp or gap > gap_thresh or gap < -max(size, psize) * 0.5
            elif rot == 180:
                mid_diff = abs(((ctop + cbot) * 0.5) - ((ptop + pbot) * 0.5))
                gap = px0 - cx1
                split = mid_diff > tol_perp or gap > gap_thresh or gap < -max(size, psize) * 0.5
            else:  # 270
                mid_diff = abs(((cx0 + cx1) * 0.5) - ((px0 + px1) * 0.5))
                gap = ptop - cbot
                split = mid_diff > tol_perp or gap > gap_thresh or gap < -max(size, psize) * 0.5
        if split:
            flush()
        if not cur_text:
            cur_x0, cur_top, cur_x1, cur_bot = cx0, ctop, cx1, cbot
        else:
            cur_x0 = min(cur_x0, cx0)
            cur_top = min(cur_top, ctop)
            cur_x1 = max(cur_x1, cx1)
            cur_bot = max(cur_bot, cbot)
        cur_text.append(t)
        prev_char = (cx0, ctop, cx1, cbot, size)
    flush()
    return words

try:
    reader = PdfReader(path, strict=True)
    if reader.is_encrypted:
        emit({"ok": False, "error_code": "encrypted_pdf"})
        raise SystemExit(0)
    page_count = len(reader.pages)
    if page_count < 1:
        emit({"ok": False, "error_code": "malformed_pdf"})
        raise SystemExit(0)
    if page_count > max_pages:
        emit({"ok": False, "error_code": "too_many_pages"})
        raise SystemExit(0)
except SystemExit:
    raise
except Exception:
    emit({"ok": False, "error_code": "malformed_pdf"})
    raise SystemExit(0)

try:
    total_words = 0
    pages_out = []
    with pdfplumber.open(path) as pdf:
        if len(pdf.pages) != page_count:
            emit({"ok": False, "error_code": "malformed_pdf"})
            raise SystemExit(0)
        for idx, page in enumerate(pdf.pages, start=1):
            raw_mb = finite_box(getattr(page.page_obj, "mediabox", None))
            if raw_mb is None:
                emit({"ok": False, "error_code": "invalid_geometry"})
                raise SystemExit(0)
            raw_cb = finite_box(getattr(page.page_obj, "cropbox", None))
            if raw_cb is None:
                raw_cb = raw_mb
            rot = norm_rot(getattr(page.page_obj, "rotate", 0))
            if rot is None:
                emit({"ok": False, "error_code": "invalid_rotation"})
                raise SystemExit(0)
            dc = disp_crop_box(raw_cb, raw_mb, page.bbox, rot)
            cw = raw_cb[2] - raw_cb[0]
            ch = raw_cb[3] - raw_cb[1]
            disp_w = ch if rot in (90, 270) else cw
            disp_h = cw if rot in (90, 270) else ch
            if not (math.isfinite(disp_w) and math.isfinite(disp_h) and disp_w > 0 and disp_h > 0):
                emit({"ok": False, "error_code": "invalid_geometry"})
                raise SystemExit(0)
            words = group_chars_into_words(page.chars, rot, dc, disp_w, disp_h)
            if len(words) > max_words_per_page:
                emit({"ok": False, "error_code": "too_many_words_per_page"})
                raise SystemExit(0)
            total_words += len(words)
            if total_words > max_words_per_doc:
                emit({"ok": False, "error_code": "too_many_words"})
                raise SystemExit(0)
            raw_text = " ".join(w["text"] for w in words)
            non_ws = sum(1 for c in raw_text if not c.isspace())
            text_source = "needs_manual" if non_ws < low_text_min else "pdf_text"
            pages_out.append({
                "page_no": idx,
                "width_pt": round(disp_w, 6),
                "height_pt": round(disp_h, 6),
                "rotation": rot,
                "crop_box": {
                    "x0": round(raw_cb[0], 6),
                    "y0": round(raw_cb[1], 6),
                    "x1": round(raw_cb[2], 6),
                    "y1": round(raw_cb[3], 6),
                },
                "text_source": text_source,
                "geometry_version": geom_version,
                "words": words,
                "raw_text": raw_text,
            })
            page.flush_cache()
    emit({"ok": True, "pages": pages_out})
except SystemExit:
    raise
except PDFPasswordIncorrect:
    emit({"ok": False, "error_code": "encrypted_pdf"})
except Exception as exc:
    if isinstance(getattr(exc, "__cause__", None), PDFPasswordIncorrect):
        emit({"ok": False, "error_code": "encrypted_pdf"})
    else:
        emit({"ok": False, "error_code": "malformed_pdf"})
"""


class PdfGeometryError(ValueError):
    """Raised when PDF geometry extraction fails validation or resource bounds."""

    def __init__(self, error_code: str, message: str | None = None) -> None:
        self.error_code = error_code
        super().__init__(message or error_code)


def _require_finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PdfGeometryError("invalid_geometry", f"{name} must be a finite number.")
    result = float(value)
    if not math.isfinite(result):
        raise PdfGeometryError("invalid_geometry", f"{name} must be finite.")
    return result


def normalize_rotation(raw_rotation: object) -> int:
    """Normalize multiples of 90 degrees modulo 360; reject all other values."""
    if isinstance(raw_rotation, bool) or not isinstance(raw_rotation, (int, float)):
        raise PdfGeometryError("invalid_rotation", "rotation must be an integer multiple of 90.")
    if isinstance(raw_rotation, float):
        if not math.isfinite(raw_rotation) or raw_rotation != int(raw_rotation):
            raise PdfGeometryError(
                "invalid_rotation", "rotation must be an integer multiple of 90."
            )
    degrees = int(raw_rotation)
    if degrees % 90 != 0:
        raise PdfGeometryError("invalid_rotation", "rotation must be a multiple of 90.")
    return degrees % 360


@dataclass(frozen=True, slots=True)
class CropBox:
    """Original PDF user-space CropBox coordinates in points."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        x0 = _require_finite(self.x0, "crop_box.x0")
        y0 = _require_finite(self.y0, "crop_box.y0")
        x1 = _require_finite(self.x1, "crop_box.x1")
        y1 = _require_finite(self.y1, "crop_box.y1")
        if x1 <= x0 or y1 <= y0:
            raise PdfGeometryError("invalid_geometry", "crop_box must have x0 < x1 and y0 < y1.")
        object.__setattr__(self, "x0", x0)
        object.__setattr__(self, "y0", y0)
        object.__setattr__(self, "x1", x1)
        object.__setattr__(self, "y1", y1)

    def as_dict(self) -> dict[str, float]:
        return {"x0": self.x0, "y0": self.y0, "x1": self.x1, "y1": self.y1}


@dataclass(frozen=True, slots=True)
class Rect:
    """Canonical displayed-page normalized rectangle in ``[0, 1]``."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        x0 = _require_finite(self.x0, "rect.x0")
        y0 = _require_finite(self.y0, "rect.y0")
        x1 = _require_finite(self.x1, "rect.x1")
        y1 = _require_finite(self.y1, "rect.y1")
        if x0 < 0.0 or y0 < 0.0 or x1 > 1.0 or y1 > 1.0:
            raise PdfGeometryError("invalid_geometry", "rect coordinates must be in [0, 1].")
        if x1 <= x0 or y1 <= y0:
            raise PdfGeometryError("invalid_geometry", "rect must have x0 < x1 and y0 < y1.")
        object.__setattr__(self, "x0", x0)
        object.__setattr__(self, "y0", y0)
        object.__setattr__(self, "x1", x1)
        object.__setattr__(self, "y1", y1)

    def as_dict(self) -> dict[str, float]:
        return {"x0": self.x0, "y0": self.y0, "x1": self.x1, "y1": self.y1}


@dataclass(frozen=True, slots=True)
class ExtractedWord:
    """Single word in canonical displayed-page coordinates."""

    text: str
    rect: Rect

    def __post_init__(self) -> None:
        cleaned = self.text.strip()
        if not cleaned:
            raise ValueError("ExtractedWord.text must not be blank.")
        object.__setattr__(self, "text", cleaned)

    def as_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "x0": self.rect.x0,
            "y0": self.rect.y0,
            "x1": self.rect.x1,
            "y1": self.rect.y1,
        }


@dataclass(frozen=True, slots=True)
class ExtractedPage:
    """Geometry and extracted word stream for one physical PDF page."""

    page_no: int
    width_pt: float
    height_pt: float
    rotation: int
    crop_box: CropBox
    text_source: TextSource
    geometry_version: str
    words: tuple[ExtractedWord, ...]
    raw_text: str

    def __post_init__(self) -> None:
        if isinstance(self.page_no, bool) or self.page_no < 1:
            raise PdfGeometryError("invalid_geometry", "page_no must be >= 1.")
        width_pt = _require_finite(self.width_pt, "width_pt")
        height_pt = _require_finite(self.height_pt, "height_pt")
        if width_pt <= 0.0 or height_pt <= 0.0:
            raise PdfGeometryError("invalid_geometry", "page dimensions must be positive.")
        rot = normalize_rotation(self.rotation)
        if self.text_source not in ("pdf_text", "needs_manual"):
            raise PdfGeometryError("invalid_geometry", "invalid text_source.")
        if not self.geometry_version.strip():
            raise PdfGeometryError("invalid_geometry", "geometry_version must not be blank.")
        object.__setattr__(self, "width_pt", width_pt)
        object.__setattr__(self, "height_pt", height_pt)
        object.__setattr__(self, "rotation", rot)


def displayed_crop_box(
    raw_crop: CropBox,
    raw_media: CropBox,
    rotation: int,
    *,
    page_bbox_origin: tuple[float, float] | None = None,
) -> tuple[float, float, float, float]:
    """Map PDF user-space CropBox into pdfplumber displayed MediaBox top-left coordinates."""
    rot = normalize_rotation(rotation)
    mx0, my0, mx1, my1 = raw_media.x0, raw_media.y0, raw_media.x1, raw_media.y1
    cx0, cy0, cx1, cy1 = raw_crop.x0, raw_crop.y0, raw_crop.x1, raw_crop.y1
    if page_bbox_origin is None:
        bx0 = my0 if rot in (90, 270) else mx0
        by0 = -mx0 if rot in (90, 270) else -my0
    else:
        bx0, by0 = page_bbox_origin
    cw = cx1 - cx0
    ch = cy1 - cy0
    if rot == 0:
        x0, y0 = bx0 + (cx0 - mx0), by0 + (my1 - cy1)
        return (x0, y0, x0 + cw, y0 + ch)
    if rot == 90:
        x0, y0 = bx0 + (cy0 - my0), by0 + (cx0 - mx0)
        return (x0, y0, x0 + ch, y0 + cw)
    if rot == 180:
        x0, y0 = bx0 + (mx1 - cx1), by0 + (cy0 - my0)
        return (x0, y0, x0 + cw, y0 + ch)
    x0, y0 = bx0 + (my1 - cy1), by0 + (mx1 - cx1)
    return (x0, y0, x0 + ch, y0 + cw)


def displayed_dimensions(raw_crop: CropBox, rotation: int) -> tuple[float, float]:
    """Return ``(width_pt, height_pt)`` of the cropped page after PDF rotation."""
    rot = normalize_rotation(rotation)
    cw = raw_crop.x1 - raw_crop.x0
    ch = raw_crop.y1 - raw_crop.y0
    if rot in (90, 270):
        return (ch, cw)
    return (cw, ch)


def _run_child_bounded(
    cmd: list[str],
    *,
    timeout_seconds: float,
    max_stdout_bytes: int,
    env: dict[str, str],
) -> tuple[int, bytes]:
    """Run child process while enforcing output byte cap and timeout during streaming read."""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    assert proc.stdout is not None
    buf = bytearray()
    overflow = threading.Event()
    read_error: list[BaseException] = []

    def _drain() -> None:
        assert proc.stdout is not None
        try:
            while True:
                remaining = (max_stdout_bytes + 1) - len(buf)
                if remaining <= 0:
                    overflow.set()
                    proc.kill()
                    return
                chunk = proc.stdout.read(min(_READ_CHUNK_BYTES, remaining))
                if not chunk:
                    return
                buf.extend(chunk)
                if len(buf) > max_stdout_bytes:
                    overflow.set()
                    proc.kill()
                    return
        except BaseException as exc:  # pragma: no cover - defensive pipe cleanup
            read_error.append(exc)

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout_seconds
    try:
        while reader.is_alive():
            left = deadline - time.monotonic()
            if left <= 0:
                proc.kill()
                reader.join(timeout=2.0)
                proc.wait(timeout=2.0)
                raise PdfGeometryError("extraction_timeout", "PDF extraction timed out.")
            reader.join(timeout=min(0.05, left))
            if overflow.is_set():
                proc.kill()
                reader.join(timeout=2.0)
                proc.wait(timeout=2.0)
                raise PdfGeometryError(
                    "output_limit_exceeded",
                    "PDF extraction output exceeded limit.",
                )
        if overflow.is_set():
            proc.kill()
            proc.wait(timeout=2.0)
            raise PdfGeometryError(
                "output_limit_exceeded",
                "PDF extraction output exceeded limit.",
            )
        left = max(0.0, deadline - time.monotonic())
        try:
            returncode = proc.wait(timeout=left)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2.0)
            raise PdfGeometryError("extraction_timeout", "PDF extraction timed out.") from None
        if read_error:
            raise PdfGeometryError("malformed_pdf", "PDF extraction stream failed.")
        return returncode, bytes(buf)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2.0)
        if proc.stdout is not None:
            proc.stdout.close()


def _parse_child_payload(
    raw_stdout: bytes,
    *,
    max_pages: int,
    max_words_per_page: int,
    max_words_per_doc: int,
) -> tuple[ExtractedPage, ...]:
    try:
        text = raw_stdout.decode("utf-8").strip()
        last_line = text.splitlines()[-1]
        payload = json.loads(last_line)
    except (UnicodeDecodeError, IndexError, json.JSONDecodeError, ValueError):
        raise PdfGeometryError("malformed_pdf", "PDF extraction produced invalid output.") from None
    if not isinstance(payload, dict):
        raise PdfGeometryError("malformed_pdf", "PDF extraction produced invalid output.")
    if payload.get("ok") is not True:
        code = payload.get("error_code")
        allowed_codes = {
            "encrypted_pdf",
            "malformed_pdf",
            "too_many_pages",
            "too_many_words_per_page",
            "too_many_words",
            "invalid_geometry",
            "invalid_rotation",
        }
        if isinstance(code, str) and code in allowed_codes:
            raise PdfGeometryError(code)
        raise PdfGeometryError("malformed_pdf")

    raw_pages = payload.get("pages")
    if not isinstance(raw_pages, list) or not raw_pages:
        raise PdfGeometryError("malformed_pdf")
    if len(raw_pages) > max_pages:
        raise PdfGeometryError("too_many_pages")

    pages: list[ExtractedPage] = []
    total_words = 0
    for expected_no, item in enumerate(raw_pages, start=1):
        if not isinstance(item, dict):
            raise PdfGeometryError("invalid_geometry")
        page_no = item.get("page_no")
        if isinstance(page_no, bool) or page_no != expected_no:
            raise PdfGeometryError("invalid_geometry")
        raw_cb = item.get("crop_box")
        if not isinstance(raw_cb, dict):
            raise PdfGeometryError("invalid_geometry")
        crop_box = CropBox(
            x0=raw_cb.get("x0"),  # type: ignore[arg-type]
            y0=raw_cb.get("y0"),  # type: ignore[arg-type]
            x1=raw_cb.get("x1"),  # type: ignore[arg-type]
            y1=raw_cb.get("y1"),  # type: ignore[arg-type]
        )
        raw_words = item.get("words")
        if not isinstance(raw_words, list):
            raise PdfGeometryError("invalid_geometry")
        if len(raw_words) > max_words_per_page:
            raise PdfGeometryError("too_many_words_per_page")
        total_words += len(raw_words)
        if total_words > max_words_per_doc:
            raise PdfGeometryError("too_many_words")
        words: list[ExtractedWord] = []
        for rw in raw_words:
            if not isinstance(rw, dict):
                raise PdfGeometryError("invalid_geometry")
            wtext = rw.get("text")
            if not isinstance(wtext, str) or not wtext.strip():
                raise PdfGeometryError("invalid_geometry")
            rect = Rect(
                x0=rw.get("x0"),  # type: ignore[arg-type]
                y0=rw.get("y0"),  # type: ignore[arg-type]
                x1=rw.get("x1"),  # type: ignore[arg-type]
                y1=rw.get("y1"),  # type: ignore[arg-type]
            )
            words.append(ExtractedWord(text=wtext, rect=rect))

        raw_text = item.get("raw_text")
        if not isinstance(raw_text, str):
            raise PdfGeometryError("invalid_geometry")
        non_ws = sum(1 for ch in raw_text if not ch.isspace())
        expected_source: TextSource = (
            "needs_manual" if non_ws < LOW_TEXT_MIN_NON_WS_CHARS else "pdf_text"
        )
        geom_version = item.get("geometry_version")
        if geom_version != GEOMETRY_VERSION:
            raise PdfGeometryError("invalid_geometry")
        pages.append(
            ExtractedPage(
                page_no=page_no,
                width_pt=item.get("width_pt"),  # type: ignore[arg-type]
                height_pt=item.get("height_pt"),  # type: ignore[arg-type]
                rotation=item.get("rotation"),  # type: ignore[arg-type]
                crop_box=crop_box,
                text_source=expected_source,
                geometry_version=GEOMETRY_VERSION,
                words=tuple(words),
                raw_text=raw_text,
            )
        )
    return tuple(pages)


def extract_document_geometry(
    data: bytes,
    *,
    max_pages: int = DEFAULT_MAX_PAGES,
    max_words_per_page: int = DEFAULT_MAX_WORDS_PER_PAGE,
    max_words_per_doc: int = DEFAULT_MAX_WORDS_PER_DOC,
    max_stdout_bytes: int = DEFAULT_MAX_STDOUT_BYTES,
    timeout_seconds: float = DEFAULT_EXTRACTION_TIMEOUT_SECONDS,
) -> tuple[ExtractedPage, ...]:
    """Extract page geometry and canonical word boxes inside an isolated subprocess."""
    if not data:
        raise PdfGeometryError("malformed_pdf", "PDF bytes must not be empty.")
    if max_pages < 1:
        raise ValueError("max_pages must be positive.")
    if max_words_per_page < 1 or max_words_per_doc < 1:
        raise ValueError("word limits must be positive.")
    if max_stdout_bytes < 1:
        raise ValueError("max_stdout_bytes must be positive.")
    if timeout_seconds <= 0 or not math.isfinite(timeout_seconds):
        raise ValueError("timeout_seconds must be positive and finite.")

    tmp_path: str | None = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="licentra-geom-", suffix=".pdf")
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        returncode, raw_stdout = _run_child_bounded(
            [
                sys.executable,
                "-c",
                _CHILD_EXTRACT_SCRIPT,
                tmp_path,
                str(max_pages),
                str(max_words_per_page),
                str(max_words_per_doc),
                str(LOW_TEXT_MIN_NON_WS_CHARS),
                GEOMETRY_VERSION,
            ],
            timeout_seconds=timeout_seconds,
            max_stdout_bytes=max_stdout_bytes,
            env=_safe_child_env(),
        )
        if returncode != 0:
            raise PdfGeometryError("malformed_pdf")
        return _parse_child_payload(
            raw_stdout,
            max_pages=max_pages,
            max_words_per_page=max_words_per_page,
            max_words_per_doc=max_words_per_doc,
        )
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
