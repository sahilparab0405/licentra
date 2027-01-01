"""Focused unit tests for pure server-side draft evidence verification."""

import math
from typing import Any

import pytest

from app.modules.rights.evidence import (
    SUPPORTED_GEOMETRY_VERSION,
    is_valid_normalized_rect,
    normalize_for_match,
    verify_draft_evidence,
)


def _valid_region(
    page: int = 1,
    *,
    x0: float = 0.1,
    y0: float = 0.2,
    x1: float = 0.8,
    y1: float = 0.3,
) -> list[dict[str, Any]]:
    return [{"page": page, "rects": [{"x0": x0, "y0": y0, "x1": x1, "y1": y1}]}]


def test_normalize_for_match_handles_whitespace_quotes_soft_and_linebreak_hyphens() -> None:
    raw = "Brand may\u00ad \u201cuse\u201d the creator\u2019s\n  con-\n  tent   globally."
    assert normalize_for_match(raw) == 'brand may "use" the creator\'s content globally.'


def test_verify_exact_match_with_valid_geometry() -> None:
    result = verify_draft_evidence(
        quote="Brand may use the creator\u2019s content globally.",
        regions=_valid_region(1),
        geometry_version=SUPPORTED_GEOMETRY_VERSION,
        page_text_source="pdf_text",
        page_geometry_version=SUPPORTED_GEOMETRY_VERSION,
        page_block_texts=("Brand may use the creator's con-\ntent   globally.",),
    )
    assert result.quote_verified is True
    assert result.location_quality == "exact"
    assert result.geometry_version == SUPPORTED_GEOMETRY_VERSION
    assert result.regions == ({"page": 1, "rects": [{"x0": 0.1, "y0": 0.2, "x1": 0.8, "y1": 0.3}]},)


def test_verify_quote_spanning_adjacent_blocks_and_normalizes_soft_hyphen() -> None:
    result = verify_draft_evidence(
        quote="paid media across India",
        regions=_valid_region(2),
        geometry_version="1.0",
        page_text_source="pdf_text",
        page_geometry_version="1.0",
        page_block_texts=("Grant covers paid\u00ad media", "across  India for 12 months."),
    )
    assert result.quote_verified is True
    assert result.location_quality == "exact"
    assert len(result.regions) == 1


@pytest.mark.parametrize("text_source", [None, "needs_manual", "ocr"])
def test_non_pdf_text_or_missing_page_never_verifies_quote_or_exact_location(
    text_source: str | None,
) -> None:
    result = verify_draft_evidence(
        quote="Brand may use",
        regions=_valid_region(1),
        geometry_version="1.0",
        page_text_source=text_source,
        page_geometry_version="1.0" if text_source is not None else None,
        page_block_texts=("Brand may use",),
    )
    assert result.quote_verified is False
    assert result.location_quality == "page_only"
    assert result.regions == ()
    assert result.geometry_version is None


def test_unmatched_quote_returns_unverified_page_only_and_clears_regions() -> None:
    result = verify_draft_evidence(
        quote="exclusive perpetuity worldwide",
        regions=_valid_region(1),
        geometry_version="1.0",
        page_text_source="pdf_text",
        page_geometry_version="1.0",
        page_block_texts=("Non-exclusive 30-day organic post in India.",),
    )
    assert result.quote_verified is False
    assert result.location_quality == "page_only"
    assert result.regions == ()
    assert result.geometry_version == "1.0"


@pytest.mark.parametrize(
    "regions,geometry_version",
    [
        ([], "1.0"),
        (None, "1.0"),
        (_valid_region(1), None),
        (_valid_region(1), "2.0"),
        (_valid_region(1, x0=-0.01), "1.0"),
        (_valid_region(1, x1=1.01), "1.0"),
        (_valid_region(1, x0=0.5, x1=0.5), "1.0"),
        (_valid_region(1, y0=0.6, y1=0.4), "1.0"),
        (_valid_region(1, x0=math.nan), "1.0"),
        (_valid_region(1, x1=math.inf), "1.0"),
        ([{"page": 1, "rects": [{"x0": False, "y0": 0.1, "x1": 0.5, "y1": 0.5}]}], "1.0"),
        ([{"page": 0, "rects": [{"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.5}]}], "1.0"),
        ([{"page": True, "rects": [{"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.5}]}], "1.0"),
        ([{"page": 1, "rects": []}], "1.0"),
    ],
)
def test_invalid_geometry_falls_back_to_page_only_while_preserving_quote_verified(
    regions: list[dict[str, Any]] | None,
    geometry_version: str | None,
) -> None:
    result = verify_draft_evidence(
        quote="Organic post",
        regions=regions,
        geometry_version=geometry_version,
        page_text_source="pdf_text",
        page_geometry_version="1.0",
        page_block_texts=("Organic post permitted for 30 days.",),
    )
    assert result.quote_verified is True
    assert result.location_quality == "page_only"
    assert result.regions == ()
    assert result.geometry_version == "1.0"


def test_is_valid_normalized_rect_enforces_exact_keys_and_strict_bounds() -> None:
    assert is_valid_normalized_rect({"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}) is True
    assert is_valid_normalized_rect({"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0, "z": 0.0}) is False
    assert is_valid_normalized_rect({"x0": 0.0, "y0": 0.0, "x1": 1.0}) is False
    assert is_valid_normalized_rect({"x0": True, "y0": 0.0, "x1": 1.0, "y1": 1.0}) is False
    assert is_valid_normalized_rect({"x0": -1e-9, "y0": 0.0, "x1": 1.0, "y1": 1.0}) is False
