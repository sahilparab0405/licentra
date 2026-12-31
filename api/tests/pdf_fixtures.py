"""Deterministic pure-Python synthetic PDF fixtures for T14-B tests.

Every generated PDF uses standard PDF 1.4 Base-14 ``/Courier`` (exact 0.6 em width
per ASCII character) and contains the marker ``Synthetic, not a real contract``.
"""

import io
from dataclasses import dataclass

from pypdf import PdfReader, PdfWriter

COURIER_CHAR_WIDTH_FACTOR = 0.6


@dataclass(frozen=True, slots=True)
class PlacedText:
    """Text placed at explicit PDF user-space baseline coordinates ``(x, y)``."""

    text: str
    x: float
    y: float
    font_size: float = 12.0


@dataclass(frozen=True, slots=True)
class PageSpec:
    """Synthetic PDF page definition."""

    media_box: tuple[float, float, float, float] = (0.0, 0.0, 612.0, 792.0)
    crop_box: tuple[float, float, float, float] | None = None
    rotation: int = 0
    items: tuple[PlacedText, ...] = ()


def _escape_pdf_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _fmt_num(value: float) -> str:
    if value == int(value):
        return str(int(value))
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _build_content_stream(items: tuple[PlacedText, ...]) -> bytes:
    lines: list[str] = []
    for item in items:
        escaped = _escape_pdf_string(item.text)
        lines.append(
            f"BT /F1 {_fmt_num(item.font_size)} Tf "
            f"{_fmt_num(item.x)} {_fmt_num(item.y)} Td ({escaped}) Tj ET"
        )
    return "\n".join(lines).encode("ascii")


def build_synthetic_pdf(pages: tuple[PageSpec, ...]) -> bytes:
    """Build a valid PDF 1.4 document with exact ``xref`` offsets."""
    if not pages:
        raise ValueError("pages must be non-empty.")

    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add_obj(b"")  # placeholder 1
    pages_id = add_obj(b"")  # placeholder 2
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>")

    page_ids: list[int] = []
    for spec in pages:
        stream_data = _build_content_stream(spec.items)
        content_id = add_obj(
            f"<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"\nendstream"
        )
        mb = " ".join(_fmt_num(v) for v in spec.media_box)
        parts = [
            f"/Type /Page /Parent {pages_id} 0 R",
            f"/MediaBox [{mb}]",
        ]
        if spec.crop_box is not None:
            cb = " ".join(_fmt_num(v) for v in spec.crop_box)
            parts.append(f"/CropBox [{cb}]")
        if spec.rotation != 0:
            parts.append(f"/Rotate {spec.rotation}")
        parts.append(f"/Resources << /Font << /F1 {font_id} 0 R >> >>")
        parts.append(f"/Contents {content_id} 0 R")
        page_ids.append(add_obj(("<< " + " ".join(parts) + " >>").encode("ascii")))

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode(
        "ascii"
    )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj_num, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{obj_num} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))

    out.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def expected_word_rect_canonical(
    item: PlacedText,
    *,
    crop_box: tuple[float, float, float, float],
    rotation: int,
) -> tuple[float, float, float, float]:
    """Analytically compute canonical top-left ``[0, 1]`` rect for a ``/Courier`` item."""
    cx0, cy0, cx1, cy1 = crop_box
    cw = cx1 - cx0
    ch = cy1 - cy0
    px0 = item.x
    px1 = item.x + len(item.text) * item.font_size * COURIER_CHAR_WIDTH_FACTOR
    # Courier glyph box relative to baseline (approximate ascender/descender in em).
    py0 = item.y - 0.16 * item.font_size
    py1 = item.y + 0.62 * item.font_size

    u0 = (px0 - cx0) / cw
    u1 = (px1 - cx0) / cw
    v0 = (cy1 - py1) / ch
    v1 = (cy1 - py0) / ch

    rot = rotation % 360
    if rot == 0:
        return (u0, v0, u1, v1)
    if rot == 90:
        return (1.0 - v1, u0, 1.0 - v0, u1)
    if rot == 180:
        return (1.0 - u1, 1.0 - v1, 1.0 - u0, 1.0 - v0)
    if rot == 270:
        return (v0, 1.0 - u1, v1, 1.0 - u0)
    raise ValueError(f"Unsupported rotation: {rotation}")


def make_geometry_fixture_pdf(
    *,
    rotation: int = 0,
    media_box: tuple[float, float, float, float] = (0.0, 0.0, 612.0, 792.0),
    crop_box: tuple[float, float, float, float] | None = None,
    marker_text: str = "ANCHOR",
    marker_xy: tuple[float, float] = (144.0, 648.0),
) -> bytes:
    """Create a single-page geometry fixture with a known marker and synthetic notice."""
    effective_crop = crop_box if crop_box is not None else media_box
    items = (
        PlacedText(text=marker_text, x=marker_xy[0], y=marker_xy[1], font_size=12.0),
        PlacedText(
            text="Synthetic, not a real contract.",
            x=effective_crop[0] + 36.0,
            y=effective_crop[1] + 48.0,
            font_size=10.0,
        ),
    )
    return build_synthetic_pdf(
        (PageSpec(media_box=media_box, crop_box=crop_box, rotation=rotation, items=items),)
    )


def make_clauses_fixture_pdf() -> bytes:
    """Multi-page fixture with headings, clause numbering, and paragraph gaps."""
    page1 = PageSpec(
        items=(
            PlacedText("Synthetic, not a real contract.", 72, 740, 10),
            PlacedText("ARTICLE I DEFINITIONS", 72, 690, 12),
            PlacedText("1.1 Grant of Rights", 72, 650, 12),
            PlacedText("Creator grants brand paid social usage.", 72, 634, 11),
            PlacedText("Usage runs inside India only.", 72, 618, 11),
            PlacedText("5.2 Territory Restrictions", 72, 560, 12),
            PlacedText("Distribution outside India is prohibited.", 72, 544, 11),
        )
    )
    page2 = PageSpec(
        items=(
            PlacedText("Synthetic, not a real contract.", 72, 740, 10),
            PlacedText("Term lasts twelve months from first", 72, 690, 11),
            PlacedText("publication date confirmed in writing.", 72, 674, 11),
            PlacedText("No AI modification is permitted.", 72, 620, 11),
        )
    )
    return build_synthetic_pdf((page1, page2))


def make_low_text_pdf(text: str) -> bytes:
    """Create a single-page PDF containing exact ``text`` (possibly empty)."""
    items = (PlacedText(text=text, x=72, y=700, font_size=12),) if text else ()
    return build_synthetic_pdf((PageSpec(items=items),))


def make_encrypted_pdf() -> bytes:
    """Return a valid user-password-encrypted synthetic PDF using existing ``pypdf``."""
    base_bytes = make_low_text_pdf("Synthetic, not a real contract.")
    reader = PdfReader(io.BytesIO(base_bytes))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt("synthetic-test-password")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def make_many_pages_pdf(page_count: int) -> bytes:
    """Create a synthetic PDF with ``page_count`` pages."""
    pages = tuple(
        PageSpec(
            items=(
                PlacedText(
                    f"Page {idx} Synthetic, not a real contract.",
                    72,
                    700,
                    11,
                ),
            )
        )
        for idx in range(1, page_count + 1)
    )
    return build_synthetic_pdf(pages)


def make_many_words_pdf(word_count: int, *, page_count: int = 1) -> bytes:
    """Create a synthetic PDF with approximately ``word_count`` words across pages."""
    per_page = max(1, (word_count + page_count - 1) // page_count)
    remaining = word_count
    pages: list[PageSpec] = []
    for _ in range(page_count):
        n = min(per_page, remaining)
        remaining -= n
        items: list[PlacedText] = []
        y = 760.0
        idx = 0
        while idx < n:
            chunk = " ".join("W" for _ in range(min(30, n - idx)))
            items.append(PlacedText(chunk, 36.0, y, 6.0))
            idx += 30
            y -= 7.0
            if y < 20.0:
                y = 760.0
        pages.append(PageSpec(items=tuple(items)))
    return build_synthetic_pdf(tuple(pages))


def make_malformed_pdf() -> bytes:
    return b"%PDF-1.4\nnot-a-real-object\n%%EOF\n"


def make_truncated_pdf() -> bytes:
    full = make_low_text_pdf("Synthetic, not a real contract.")
    return full[: len(full) // 2]
