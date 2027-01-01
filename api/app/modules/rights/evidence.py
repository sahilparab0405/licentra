"""Pure server-side evidence quote verification and highlight-quality resolution.

No database, network, clock, filesystem, or LLM access.
"""

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

SUPPORTED_GEOMETRY_VERSION: Final[str] = "1.0"
LocationQuality = Literal["exact", "page_only"]

_LINE_BREAK_HYPHEN_RE = re.compile(r"([A-Za-z0-9])-\s*[\r\n]+\s*([A-Za-z0-9])")
_WHITESPACE_RE = re.compile(r"\s+")
_RECT_KEYS: Final[frozenset[str]] = frozenset({"x0", "y0", "x1", "y1"})


@dataclass(frozen=True, slots=True)
class VerifiedEvidence:
    """Server-computed evidence verification outcome (never client-controlled)."""

    quote_verified: bool
    location_quality: LocationQuality
    regions: tuple[dict[str, Any], ...]
    geometry_version: str | None


def normalize_for_match(raw: str) -> str:
    """Normalize Unicode, curly quotes, line-break hyphens, and whitespace for matching."""
    text = unicodedata.normalize("NFKC", raw)
    text = text.replace("\u00ad", "")
    text = text.replace("\u2018", "'").replace("\u2019", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = _LINE_BREAK_HYPHEN_RE.sub(r"\1\2", text)
    text = _WHITESPACE_RE.sub(" ", text).strip().lower()
    return text


def _is_real_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_valid_normalized_rect(rect: object) -> bool:
    """Validate strict [0, 1] finite rectangle bounds with zero epsilon."""
    if not isinstance(rect, Mapping) or set(rect.keys()) != _RECT_KEYS:
        return False
    x0 = rect["x0"]
    y0 = rect["y0"]
    x1 = rect["x1"]
    y1 = rect["y1"]
    if not (
        _is_real_number(x0) and _is_real_number(y0) and _is_real_number(x1) and _is_real_number(y1)
    ):
        return False
    fx0 = float(x0)
    fy0 = float(y0)
    fx1 = float(x1)
    fy1 = float(y1)
    return 0.0 <= fx0 < fx1 <= 1.0 and 0.0 <= fy0 < fy1 <= 1.0


def _clone_valid_regions(
    regions: Sequence[Mapping[str, Any]] | None,
) -> tuple[dict[str, Any], ...] | None:
    if not regions:
        return None
    cloned: list[dict[str, Any]] = []
    for region in regions:
        if not isinstance(region, Mapping):
            return None
        page = region.get("page")
        rects = region.get("rects")
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            return None
        if not isinstance(rects, Sequence) or isinstance(rects, (str, bytes)) or not rects:
            return None
        cloned_rects: list[dict[str, float]] = []
        for rect in rects:
            if not is_valid_normalized_rect(rect):
                return None
            cloned_rects.append(
                {
                    "x0": float(rect["x0"]),
                    "y0": float(rect["y0"]),
                    "x1": float(rect["x1"]),
                    "y1": float(rect["y1"]),
                }
            )
        cloned.append({"page": page, "rects": cloned_rects})
    return tuple(cloned)


def verify_draft_evidence(
    *,
    quote: str,
    regions: Sequence[Mapping[str, Any]] | None,
    geometry_version: str | None,
    page_text_source: str | None,
    page_geometry_version: str | None,
    page_block_texts: Sequence[str],
) -> VerifiedEvidence:
    """Independently compute ``quote_verified`` and ``location_quality`` from stored page text.

    Rules:
    - Missing page or non-``pdf_text`` (e.g. ``needs_manual``) always yields
      ``quote_verified=False``, ``location_quality="page_only"``, ``regions=()``.
    - ``location_quality="exact"`` requires a verified quote, supported matching geometry
      version, and strictly valid non-empty ``regions``.
    - Invalid geometry falls back to ``page_only`` with ``regions=()`` while preserving
      ``quote_verified=True`` independently when the quote matched.
    """
    if page_text_source is None or page_text_source != "pdf_text":
        return VerifiedEvidence(
            quote_verified=False,
            location_quality="page_only",
            regions=(),
            geometry_version=None,
        )

    needle = normalize_for_match(quote)
    haystack = normalize_for_match(" ".join(page_block_texts))
    quote_verified = bool(needle) and needle in haystack

    if not quote_verified:
        return VerifiedEvidence(
            quote_verified=False,
            location_quality="page_only",
            regions=(),
            geometry_version=page_geometry_version,
        )

    version_ok = (
        geometry_version is not None
        and page_geometry_version is not None
        and geometry_version == SUPPORTED_GEOMETRY_VERSION
        and page_geometry_version == geometry_version
    )
    cloned_regions = _clone_valid_regions(regions) if version_ok else None
    if cloned_regions is None:
        return VerifiedEvidence(
            quote_verified=True,
            location_quality="page_only",
            regions=(),
            geometry_version=page_geometry_version,
        )

    return VerifiedEvidence(
        quote_verified=True,
        location_quality="exact",
        regions=cloned_regions,
        geometry_version=geometry_version,
    )
