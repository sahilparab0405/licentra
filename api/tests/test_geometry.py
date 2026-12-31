import math
import os
import sys
import tempfile
from pathlib import Path

import pytest

from app.modules.agreements import geometry
from app.modules.agreements.geometry import (
    GEOMETRY_VERSION,
    CropBox,
    ExtractedPage,
    ExtractedWord,
    PdfGeometryError,
    Rect,
    displayed_crop_box,
    displayed_dimensions,
    extract_document_geometry,
    normalize_rotation,
)
from app.modules.agreements.pdf_validate import _safe_child_env
from app.modules.agreements.segment import segment_page_words
from tests.pdf_fixtures import (
    PageSpec,
    PlacedText,
    build_synthetic_pdf,
    expected_word_rect_canonical,
    make_clauses_fixture_pdf,
    make_encrypted_pdf,
    make_geometry_fixture_pdf,
    make_low_text_pdf,
    make_malformed_pdf,
    make_many_pages_pdf,
    make_many_words_pdf,
    make_truncated_pdf,
)


def _assert_rect_close(actual: Rect, expected: tuple[float, float, float, float]) -> None:
    tol = 0.01  # Blueprint M4-3: within 1% of displayed page size.
    assert abs(actual.x0 - expected[0]) <= tol, f"x0 {actual.x0} vs {expected[0]}"
    assert abs(actual.y0 - expected[1]) <= tol, f"y0 {actual.y0} vs {expected[1]}"
    assert abs(actual.x1 - expected[2]) <= tol, f"x1 {actual.x1} vs {expected[2]}"
    assert abs(actual.y1 - expected[3]) <= tol, f"y1 {actual.y1} vs {expected[3]}"


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_geometry_all_four_rotations_within_one_percent(rotation: int) -> None:
    media_box = (0.0, 0.0, 612.0, 792.0)
    marker = PlacedText(text="ANCHOR", x=144.0, y=500.0, font_size=12.0)
    pdf_bytes = make_geometry_fixture_pdf(
        rotation=rotation,
        media_box=media_box,
        marker_text=marker.text,
        marker_xy=(marker.x, marker.y),
    )

    pages = extract_document_geometry(pdf_bytes)
    assert len(pages) == 1
    page = pages[0]
    assert page.page_no == 1
    assert page.rotation == rotation
    assert page.geometry_version == GEOMETRY_VERSION == "1.0"
    assert page.crop_box == CropBox(*media_box)
    exp_w, exp_h = displayed_dimensions(page.crop_box, rotation)
    assert math.isclose(page.width_pt, exp_w, rel_tol=1e-6)
    assert math.isclose(page.height_pt, exp_h, rel_tol=1e-6)

    anchor_words = [w for w in page.words if w.text == "ANCHOR"]
    assert len(anchor_words) == 1, f"Words were {[w.text for w in page.words]}"
    exp_rect = expected_word_rect_canonical(marker, crop_box=media_box, rotation=rotation)
    _assert_rect_close(anchor_words[0].rect, exp_rect)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_geometry_asymmetric_offset_crop_box_all_rotations(rotation: int) -> None:
    media_box = (0.0, 0.0, 612.0, 792.0)
    crop_box = (50.0, 90.0, 500.0, 720.0)
    marker = PlacedText(text="ANCHOR", x=144.0, y=500.0, font_size=12.0)
    pdf_bytes = make_geometry_fixture_pdf(
        rotation=rotation,
        media_box=media_box,
        crop_box=crop_box,
        marker_text=marker.text,
        marker_xy=(marker.x, marker.y),
    )

    pages = extract_document_geometry(pdf_bytes)
    assert len(pages) == 1
    page = pages[0]
    assert page.rotation == rotation
    assert page.crop_box == CropBox(*crop_box)
    cw, ch = crop_box[2] - crop_box[0], crop_box[3] - crop_box[1]
    if rotation in (90, 270):
        assert math.isclose(page.width_pt, ch, rel_tol=1e-6)
        assert math.isclose(page.height_pt, cw, rel_tol=1e-6)
    else:
        assert math.isclose(page.width_pt, cw, rel_tol=1e-6)
        assert math.isclose(page.height_pt, ch, rel_tol=1e-6)

    anchor_words = [w for w in page.words if w.text == "ANCHOR"]
    assert len(anchor_words) == 1, f"Words were {[w.text for w in page.words]}"
    exp_rect = expected_word_rect_canonical(marker, crop_box=crop_box, rotation=rotation)
    _assert_rect_close(anchor_words[0].rect, exp_rect)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_geometry_nonzero_mediabox_origin_and_crop_box(rotation: int) -> None:
    media_box = (10.0, 20.0, 622.0, 812.0)
    crop_box = (60.0, 110.0, 510.0, 740.0)
    marker = PlacedText(text="ANCHOR", x=154.0, y=520.0, font_size=12.0)
    if rotation == 90:
        dc = displayed_crop_box(CropBox(*crop_box), CropBox(*media_box), 90)
        assert dc == (110.0, 40.0, 740.0, 490.0)

    pdf_bytes = make_geometry_fixture_pdf(
        rotation=rotation,
        media_box=media_box,
        crop_box=crop_box,
        marker_text=marker.text,
        marker_xy=(marker.x, marker.y),
    )
    page = extract_document_geometry(pdf_bytes)[0]
    anchor = next(w for w in page.words if w.text == "ANCHOR")
    exp_rect = expected_word_rect_canonical(marker, crop_box=crop_box, rotation=rotation)
    _assert_rect_close(anchor.rect, exp_rect)


@pytest.mark.parametrize(
    ("raw_rotation", "expected"),
    [(0, 0), (90, 90), (180, 180), (270, 270), (360, 0), (450, 90), (-90, 270), (-360, 0)],
)
def test_normalize_rotation_valid_multiples(raw_rotation: int, expected: int) -> None:
    assert normalize_rotation(raw_rotation) == expected


@pytest.mark.parametrize(
    "bad_rotation",
    [15, 45, -45, 91, 90.5, True, False, "90", float("nan"), float("inf"), None],
)
def test_normalize_rotation_rejects_invalid(bad_rotation: object) -> None:
    with pytest.raises(PdfGeometryError) as exc_info:
        normalize_rotation(bad_rotation)
    assert exc_info.value.error_code == "invalid_rotation"


def test_pdf_with_non_multiple_of_90_rotation_rejected() -> None:
    pdf_bytes = build_synthetic_pdf(
        (PageSpec(rotation=45, items=(PlacedText("Synthetic, not a real contract.", 72, 700),)),)
    )
    with pytest.raises(PdfGeometryError) as exc_info:
        extract_document_geometry(pdf_bytes)
    assert exc_info.value.error_code == "invalid_rotation"


@pytest.mark.parametrize(
    ("bad_kwargs"),
    [
        {"x0": float("nan"), "y0": 0.0, "x1": 1.0, "y1": 1.0},
        {"x0": 0.0, "y0": float("inf"), "x1": 1.0, "y1": 1.0},
        {"x0": -0.01, "y0": 0.0, "x1": 0.5, "y1": 0.5},
        {"x0": 0.0, "y0": 0.0, "x1": 1.01, "y1": 0.5},
        {"x0": 0.5, "y0": 0.0, "x1": 0.5, "y1": 0.5},
        {"x0": 0.0, "y0": 0.6, "x1": 0.5, "y1": 0.4},
    ],
)
def test_rect_rejects_non_finite_and_out_of_bounds(bad_kwargs: dict[str, float]) -> None:
    with pytest.raises(PdfGeometryError) as exc_info:
        Rect(**bad_kwargs)
    assert exc_info.value.error_code == "invalid_geometry"


@pytest.mark.parametrize(
    ("w", "h"),
    [(0.0, 100.0), (100.0, -1.0), (float("nan"), 100.0), (100.0, float("inf"))],
)
def test_extracted_page_rejects_non_finite_or_non_positive_dims(w: float, h: float) -> None:
    with pytest.raises(PdfGeometryError) as exc_info:
        ExtractedPage(
            page_no=1,
            width_pt=w,
            height_pt=h,
            rotation=0,
            crop_box=CropBox(0.0, 0.0, 612.0, 792.0),
            text_source="needs_manual",
            geometry_version="1.0",
            words=(),
            raw_text="",
        )
    assert exc_info.value.error_code == "invalid_geometry"


@pytest.mark.parametrize(
    ("text", "expected_source"),
    [
        ("", "needs_manual"),
        ("A", "needs_manual"),
        ("A" * 19, "needs_manual"),
        ("   " + " ".join("A" * 19) + "   ", "needs_manual"),
        ("A" * 20, "pdf_text"),
    ],
)
def test_low_text_threshold_boundaries(text: str, expected_source: str) -> None:
    pdf_bytes = make_low_text_pdf(text)
    page = extract_document_geometry(pdf_bytes)[0]
    assert page.text_source == expected_source


def test_malformed_truncated_empty_and_encrypted_pdfs_rejected() -> None:
    with pytest.raises(PdfGeometryError) as exc_empty:
        extract_document_geometry(b"")
    assert exc_empty.value.error_code == "malformed_pdf"

    with pytest.raises(PdfGeometryError) as exc_mal:
        extract_document_geometry(make_malformed_pdf())
    assert exc_mal.value.error_code == "malformed_pdf"

    with pytest.raises(PdfGeometryError) as exc_trunc:
        extract_document_geometry(make_truncated_pdf())
    assert exc_trunc.value.error_code == "malformed_pdf"

    with pytest.raises(PdfGeometryError) as exc_enc:
        extract_document_geometry(make_encrypted_pdf())
    assert exc_enc.value.error_code == "encrypted_pdf"


def test_resource_limits_pages_words_and_streaming_stdout() -> None:
    with pytest.raises(PdfGeometryError) as exc_pages:
        extract_document_geometry(make_many_pages_pdf(41), max_pages=40)
    assert exc_pages.value.error_code == "too_many_pages"

    with pytest.raises(PdfGeometryError) as exc_page_words:
        extract_document_geometry(make_many_words_pdf(25, page_count=1), max_words_per_page=20)
    assert exc_page_words.value.error_code == "too_many_words_per_page"

    with pytest.raises(PdfGeometryError) as exc_doc_words:
        extract_document_geometry(
            make_many_words_pdf(30, page_count=2),
            max_words_per_page=20,
            max_words_per_doc=25,
        )
    assert exc_doc_words.value.error_code == "too_many_words"

    # Streaming stdout cap terminates child and fails cleanly.
    with pytest.raises(PdfGeometryError) as exc_out:
        geometry._run_child_bounded(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdout.write('x' * 500000); sys.stdout.flush()",
            ],
            timeout_seconds=5.0,
            max_stdout_bytes=1024,
            env=_safe_child_env(),
        )
    assert exc_out.value.error_code == "output_limit_exceeded"


def test_timeout_kills_child_and_cleans_temp_file(monkeypatch: pytest.MonkeyPatch) -> None:
    created_paths: list[Path] = []
    real_mkstemp = tempfile.mkstemp

    def _track_mkstemp(
        suffix: str | None = None,
        prefix: str | None = None,
    ) -> tuple[int, str]:
        fd, name = real_mkstemp(suffix=suffix, prefix=prefix)
        created_paths.append(Path(name))
        return fd, name

    monkeypatch.setattr(tempfile, "mkstemp", _track_mkstemp)
    monkeypatch.setattr(
        geometry,
        "_CHILD_EXTRACT_SCRIPT",
        "import time; time.sleep(30)",
    )
    pdf_bytes = make_low_text_pdf("Synthetic, not a real contract.")
    with pytest.raises(PdfGeometryError) as exc_info:
        extract_document_geometry(pdf_bytes, timeout_seconds=0.3)
    assert exc_info.value.error_code == "extraction_timeout"
    assert len(created_paths) == 1
    assert not created_paths[0].exists()


def test_safe_child_env_strips_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    secret_keys = (
        "DATABASE_URL",
        "MIGRATION_DATABASE_URL",
        "SECRET_KEY",
        "PROXY_SHARED_SECRET",
        "GEMINI_API_KEY",
        "S3_SECRET_ACCESS_KEY",
        "S3_ACCESS_KEY_ID",
    )
    for key in secret_keys:
        monkeypatch.setenv(key, f"fake-secret-{key}")
    env = _safe_child_env()
    for key in secret_keys:
        assert key not in env
    assert env.get("PYTHONDONTWRITEBYTECODE") == "1"
    assert set(env.keys()).issubset(set(os.environ.keys()) | {"PYTHONDONTWRITEBYTECODE"})


def test_clauses_fixture_extract_and_segment_end_to_end() -> None:
    pages = extract_document_geometry(make_clauses_fixture_pdf())
    assert len(pages) == 2
    p1_blocks = segment_page_words(pages[0].page_no, pages[0].words)
    assert len(p1_blocks) >= 3
    assert p1_blocks[0].block_key == "p1-b01"
    assert any(b.section_label == "ARTICLE I" for b in p1_blocks)
    assert any(b.section_label == "1.1" for b in p1_blocks)
    assert any(b.section_label == "5.2" for b in p1_blocks)
    assert all(b.bbox is not None for b in p1_blocks)
    assert all(isinstance(w, ExtractedWord) for b in p1_blocks for w in b.words)
