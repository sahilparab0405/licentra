import ast
import random
from pathlib import Path

import pytest

from app.modules.agreements.geometry import ExtractedWord, Rect
from app.modules.agreements.segment import (
    SegmentedBlock,
    format_block_key,
    segment_page_words,
    union_rect,
)

_SEGMENT_PATH = (
    Path(__file__).resolve().parents[1] / "app" / "modules" / "agreements" / "segment.py"
)


def _line_words(
    tokens: list[str],
    *,
    y0: float,
    y1: float,
    x_start: float = 0.1,
) -> list[ExtractedWord]:
    out: list[ExtractedWord] = []
    x = x_start
    for tok in tokens:
        width = max(0.02, len(tok) * 0.012)
        out.append(ExtractedWord(text=tok, rect=Rect(x0=x, y0=y0, x1=min(0.99, x + width), y1=y1)))
        x += width + 0.01
    return out


def test_segment_module_is_pure_python() -> None:
    tree = ast.parse(_SEGMENT_PATH.read_text(encoding="utf-8"))
    allowed_top_level = {"re", "statistics", "collections", "dataclasses", "app"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in allowed_top_level
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert node.module.split(".")[0] in allowed_top_level


def test_format_block_key_supports_ordinals_at_and_above_100() -> None:
    assert format_block_key(1, 1) == "p1-b01"
    assert format_block_key(4, 7) == "p4-b07"
    assert format_block_key(4, 99) == "p4-b99"
    assert format_block_key(4, 100) == "p4-b100"
    assert format_block_key(2, 1000) == "p2-b1000"

    for bad_page, bad_ord in [(0, 1), (-1, 1), (1, 0), (1, -2)]:
        with pytest.raises(ValueError):
            format_block_key(bad_page, bad_ord)


def test_segment_splits_headings_clauses_and_paragraph_gaps() -> None:
    words = [
        *_line_words(["ARTICLE", "I", "DEFINITIONS"], y0=0.05, y1=0.07),
        *_line_words(["1.1", "Grant", "of", "Rights"], y0=0.10, y1=0.12),
        *_line_words(["Creator", "grants", "paid", "use."], y0=0.122, y1=0.142),
        *_line_words(["Second", "paragraph", "after", "gap."], y0=0.20, y1=0.22),
        *_line_words(["5.2", "Territory"], y0=0.23, y1=0.25),
    ]
    blocks = segment_page_words(3, words)
    assert len(blocks) == 4
    assert [b.block_key for b in blocks] == ["p3-b01", "p3-b02", "p3-b03", "p3-b04"]
    assert blocks[0].section_label == "ARTICLE I"
    assert blocks[1].section_label == "1.1"
    assert blocks[1].text == "1.1 Grant of Rights Creator grants paid use."
    assert blocks[2].section_label is None
    assert blocks[2].text == "Second paragraph after gap."
    assert blocks[3].section_label == "5.2"

    # Tight normalized union bbox check.
    expected_b1_bbox = union_rect([w.rect for w in blocks[1].words])
    assert blocks[1].bbox == expected_b1_bbox
    assert blocks[1].bbox is not None
    assert blocks[1].bbox.x0 == min(w.rect.x0 for w in blocks[1].words)
    assert blocks[1].bbox.y1 == max(w.rect.y1 for w in blocks[1].words)


def test_segment_is_deterministic_regardless_of_input_order() -> None:
    words = [
        *_line_words(["1.", "Scope", "of", "license."], y0=0.10, y1=0.12),
        *_line_words(["Applies", "in", "India", "only."], y0=0.122, y1=0.142),
        *_line_words(["2.", "Duration", "of", "license."], y0=0.20, y1=0.22),
    ]
    baseline = segment_page_words(1, words)
    shuffled = list(words)
    random.Random(42).shuffle(shuffled)
    assert segment_page_words(1, shuffled) == baseline
    assert segment_page_words(1, words) == baseline


def test_segment_handles_over_100_blocks_without_truncation() -> None:
    heading_words = [
        ExtractedWord(
            text=f"{i}.",
            rect=Rect(x0=0.1, y0=i * 0.009, x1=0.14, y1=i * 0.009 + 0.002),
        )
        for i in range(1, 106)
    ]
    body_words = [
        ExtractedWord(
            text="Item",
            rect=Rect(x0=0.16, y0=i * 0.009, x1=0.22, y1=i * 0.009 + 0.002),
        )
        for i in range(1, 106)
    ]
    blocks = segment_page_words(2, heading_words + body_words)
    assert len(blocks) == 105
    assert blocks[0].block_key == "p2-b01"
    assert blocks[98].block_key == "p2-b99"
    assert blocks[99].block_key == "p2-b100"
    assert blocks[104].block_key == "p2-b105"


def test_segmented_block_rejects_empty_text_and_bad_keys() -> None:
    sample_rect = Rect(0.1, 0.1, 0.2, 0.2)
    sample_word = ExtractedWord("Hello", sample_rect)

    with pytest.raises(ValueError, match="empty or blank"):
        SegmentedBlock(
            page_no=1,
            ordinal=1,
            block_key="p1-b01",
            section_label=None,
            text="   ",
            words=(sample_word,),
            bbox=sample_rect,
        )

    with pytest.raises(ValueError, match="does not match"):
        SegmentedBlock(
            page_no=1,
            ordinal=1,
            block_key="p1-b02",
            section_label=None,
            text="Hello",
            words=(sample_word,),
            bbox=sample_rect,
        )

    assert segment_page_words(1, ()) == ()


@pytest.mark.parametrize(
    ("second_y0", "expected_blocks"),
    [
        (0.25, 1),  # gap 0.0625 < 1.5 * 0.0625 (0.09375) -> merged
        (0.28125, 2),  # gap 0.09375 == 1.5 * 0.0625 -> splits
        (0.3125, 2),  # gap 0.125 > 1.5 * 0.0625 (0.09375) -> splits
    ],
)
def test_segment_paragraph_gap_threshold_boundary(
    second_y0: float,
    expected_blocks: int,
) -> None:
    # Exact binary floats so gap == 1.5 * median_h has zero rounding error.
    line_h = 0.0625
    words = [
        *_line_words(["First", "line", "text."], y0=0.125, y1=0.125 + line_h),
        *_line_words(["Second", "line", "text."], y0=second_y0, y1=second_y0 + line_h),
    ]
    blocks = segment_page_words(1, words)
    assert len(blocks) == expected_blocks
    assert blocks[0].block_key == "p1-b01"
    if expected_blocks == 2:
        assert blocks[1].block_key == "p1-b02"
