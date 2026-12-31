"""Deterministic pure-Python block segmentation with stable block keys.

No database, network, clock, or LLM access. Full-text ``tsv`` is deferred to M9.
"""

import re
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from app.modules.agreements.geometry import ExtractedWord, Rect

_CLAUSE_NUM_RE = re.compile(r"^(\d+(?:\.\d+)*\.?)\s+\S")
_NAMED_HEADING_RE = re.compile(
    r"^((?:ARTICLE|SECTION|CLAUSE|EXHIBIT|SCHEDULE|APPENDIX)\s+[A-Za-z0-9IVXLC]+(?:\.\d+)*\.?)"
    r"(?:\s|$|:|-)",
    re.IGNORECASE,
)


def format_block_key(page_no: int, ordinal: int) -> str:
    """Format stable block key ``p{page_no}-b{ordinal:02d}`` (supports ordinals >= 100)."""
    if isinstance(page_no, bool) or page_no < 1:
        raise ValueError("page_no must be >= 1.")
    if isinstance(ordinal, bool) or ordinal < 1:
        raise ValueError("ordinal must be >= 1.")
    return f"p{page_no}-b{ordinal:02d}"


def union_rect(rects: Sequence[Rect]) -> Rect | None:
    """Return the tightest normalized union rectangle, or ``None`` if empty."""
    if not rects:
        return None
    return Rect(
        x0=min(r.x0 for r in rects),
        y0=min(r.y0 for r in rects),
        x1=max(r.x1 for r in rects),
        y1=max(r.y1 for r in rects),
    )


@dataclass(frozen=True, slots=True)
class SegmentedBlock:
    """Deterministic logical text block on one physical page."""

    page_no: int
    ordinal: int
    block_key: str
    section_label: str | None
    text: str
    words: tuple[ExtractedWord, ...]
    bbox: Rect | None

    def __post_init__(self) -> None:
        expected_key = format_block_key(self.page_no, self.ordinal)
        if self.block_key != expected_key:
            raise ValueError(f"block_key {self.block_key!r} does not match {expected_key!r}.")
        cleaned_text = self.text.strip()
        if not cleaned_text:
            raise ValueError("SegmentedBlock.text must not be empty or blank.")
        cleaned_label = self.section_label.strip() if self.section_label is not None else None
        if cleaned_label == "":
            cleaned_label = None
        object.__setattr__(self, "text", cleaned_text)
        object.__setattr__(self, "section_label", cleaned_label)


def _detect_heading_label(line_text: str) -> str | None:
    stripped = line_text.strip()
    if not stripped:
        return None
    named = _NAMED_HEADING_RE.match(stripped)
    if named is not None:
        return named.group(1).strip()
    clause = _CLAUSE_NUM_RE.match(stripped)
    if clause is not None:
        return clause.group(1).rstrip(".").strip()
    # Short all-caps heading lines (at least 2 letters, <= 60 chars).
    alpha = [ch for ch in stripped if ch.isalpha()]
    if len(alpha) >= 2 and len(stripped) <= 60 and all(ch.isupper() for ch in alpha):
        return stripped
    return None


def _group_words_into_lines(words: Sequence[ExtractedWord]) -> list[list[ExtractedWord]]:
    if not words:
        return []
    ordered = sorted(
        words,
        key=lambda w: (
            round((w.rect.y0 + w.rect.y1) * 0.5, 4),
            w.rect.x0,
            w.rect.y0,
            w.text,
        ),
    )
    lines: list[list[ExtractedWord]] = []
    for word in ordered:
        mid_y = (word.rect.y0 + word.rect.y1) * 0.5
        word_h = word.rect.y1 - word.rect.y0
        if not lines:
            lines.append([word])
            continue
        cur = lines[-1]
        cur_mid = sum((w.rect.y0 + w.rect.y1) * 0.5 for w in cur) / len(cur)
        cur_h = sum(w.rect.y1 - w.rect.y0 for w in cur) / len(cur)
        tol = max(word_h, cur_h) * 0.6
        if abs(mid_y - cur_mid) <= tol:
            cur.append(word)
        else:
            lines.append([word])

    for line in lines:
        line.sort(key=lambda w: (w.rect.x0, w.rect.y0, w.text))
    lines.sort(key=lambda ln: (min(w.rect.y0 for w in ln), min(w.rect.x0 for w in ln)))
    return lines


def segment_page_words(
    page_no: int,
    words: Sequence[ExtractedWord],
) -> tuple[SegmentedBlock, ...]:
    """Deterministically group page words into heading/clause/paragraph blocks."""
    if isinstance(page_no, bool) or page_no < 1:
        raise ValueError("page_no must be >= 1.")
    if not words:
        return ()

    lines = _group_words_into_lines(words)
    line_heights = [max(w.rect.y1 for w in ln) - min(w.rect.y0 for w in ln) for ln in lines]
    median_h = statistics.median(line_heights) if line_heights else 0.0
    gap_threshold = median_h * 1.5

    groups: list[tuple[str | None, list[list[ExtractedWord]]]] = []
    for line in lines:
        line_text = " ".join(w.text for w in line).strip()
        if not line_text:
            continue
        heading_label = _detect_heading_label(line_text)
        if not groups:
            groups.append((heading_label, [line]))
            continue
        prev_label, prev_lines = groups[-1]
        prev_bottom = max(w.rect.y1 for w in prev_lines[-1])
        cur_top = min(w.rect.y0 for w in line)
        vertical_gap = cur_top - prev_bottom
        if heading_label is not None or vertical_gap >= gap_threshold:
            groups.append((heading_label, [line]))
        else:
            prev_lines.append(line)
            groups[-1] = (prev_label, prev_lines)

    blocks: list[SegmentedBlock] = []
    ordinal = 1
    for label, block_lines in groups:
        block_words = tuple(w for ln in block_lines for w in ln)
        block_text = " ".join(" ".join(w.text for w in ln) for ln in block_lines).strip()
        if not block_text or not block_words:
            continue
        bbox = union_rect([w.rect for w in block_words])
        blocks.append(
            SegmentedBlock(
                page_no=page_no,
                ordinal=ordinal,
                block_key=format_block_key(page_no, ordinal),
                section_label=label,
                text=block_text,
                words=block_words,
                bbox=bbox,
            )
        )
        ordinal += 1
    return tuple(blocks)
