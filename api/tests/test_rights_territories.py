import ast
import importlib.resources
import re
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from app.rights_engine import territories
from app.rights_engine.territories import (
    ISO_3166_1_ALPHA_2_CODES,
    ISO_3166_1_ALPHA_2_VERSION,
    REGION_EXPANSIONS,
    REGION_TABLE_VERSION,
    expand_territory_codes,
    normalize_territory_code,
    normalize_territory_codes,
    resolve_territory_set,
)

_TERRITORIES_PATH = Path(territories.__file__)


def _load_tzdata_iso3166_codes() -> frozenset[str]:
    """Cross-check helper reading IANA iso3166.tab shipped inside test env tzdata."""
    iso_file = importlib.resources.files("tzdata.zoneinfo").joinpath("iso3166.tab")
    codes: set[str] = set()
    for line in iso_file.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        code = line.split("\t", 1)[0]
        codes.add(code)
    return frozenset(codes)


def test_territories_module_uses_stdlib_only() -> None:
    tree = ast.parse(_TERRITORIES_PATH.read_text(encoding="utf-8"))
    allowed_roots = {"collections", "types", "typing"}
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_roots.add(node.module.split(".", 1)[0])
    assert imported_roots <= allowed_roots


def test_iso_3166_1_alpha_2_set_is_complete_official_and_matches_iana_tzdata() -> None:
    assert ISO_3166_1_ALPHA_2_VERSION == "ISO-3166-1-alpha-2:ISO-TC46-N1127-2024-02-29"
    assert isinstance(ISO_3166_1_ALPHA_2_CODES, frozenset)
    assert len(ISO_3166_1_ALPHA_2_CODES) == 249
    for code in ISO_3166_1_ALPHA_2_CODES:
        assert re.fullmatch(r"[A-Z]{2}", code) is not None, f"Invalid format: {code!r}"

    # Every country code published in IANA tzdata iso3166.tab matches our pinned set 1:1.
    tz_codes = _load_tzdata_iso3166_codes()
    assert ISO_3166_1_ALPHA_2_CODES == tz_codes

    # User-assigned, reserved, and deprecated codes are strictly excluded.
    for excluded in (
        "AA",
        "AN",
        "BU",
        "CS",
        "DD",
        "EU",
        "EZ",
        "FX",
        "NT",
        "QM",
        "QZ",
        "SU",
        "TP",
        "UK",
        "UN",
        "XA",
        "XK",
        "XZ",
        "YU",
        "ZR",
        "ZZ",
    ):
        assert excluded not in ISO_3166_1_ALPHA_2_CODES


def test_region_expansions_table_is_immutable_versioned_and_empty_in_t09() -> None:
    assert REGION_TABLE_VERSION == "0.1.0"
    assert isinstance(REGION_EXPANSIONS, MappingProxyType)
    assert dict(REGION_EXPANSIONS) == {}
    with pytest.raises(TypeError):
        REGION_EXPANSIONS["EU"] = frozenset({"DE", "FR"})  # type: ignore[index]


def test_all_249_codes_normalize_uppercase_and_lowercase() -> None:
    for code in sorted(ISO_3166_1_ALPHA_2_CODES):
        assert normalize_territory_code(code) == code
        assert normalize_territory_code(code.lower()) == code
        assert normalize_territory_code(code[0].lower() + code[1]) == code


@pytest.mark.parametrize(
    "bad_code",
    [
        "",
        " ",
        " IN",
        "IN ",
        " in ",
        "I N",
        "IN\n",
        "\tAE",
        "I",
        "IND",
        "12",
        "I1",
        "ZZ",
        "XX",
        "XK",
        "EU",
        "UK",
        "UN",
        "AN",
        "SU",
        "CS",
        "ıN",
        "İN",
        "WORLDWIDE",
    ],
)
def test_normalize_territory_code_rejects_invalid_reserved_whitespace_and_regions(
    bad_code: str,
) -> None:
    with pytest.raises(ValueError):
        normalize_territory_code(bad_code)


@pytest.mark.parametrize("bad_input", [None, 123, ["IN"], b"IN", object()])
def test_normalize_territory_code_rejects_non_string_input(bad_input: Any) -> None:
    with pytest.raises(ValueError):
        normalize_territory_code(bad_input)


def test_normalize_territory_codes_order_duplicates_and_bare_strings() -> None:
    assert normalize_territory_codes(()) == ()
    assert normalize_territory_codes(["us", "IN", "ae", "gb"]) == ("US", "IN", "AE", "GB")
    assert normalize_territory_codes(("jp", "de")) == ("JP", "DE")

    # Duplicates rejected both verbatim and across case differences.
    with pytest.raises(ValueError, match="Duplicate"):
        normalize_territory_codes(["IN", "IN"])
    with pytest.raises(ValueError, match="Duplicate"):
        normalize_territory_codes(["in", "IN"])
    with pytest.raises(ValueError, match="Duplicate"):
        normalize_territory_codes(["ae", "US", "Ae"])

    # Bare strings/bytes rejected instead of iterating characters.
    for bare in ("IN", b"IN", bytearray(b"IN")):
        with pytest.raises(ValueError, match="bare string"):
            normalize_territory_codes(bare)  # type: ignore[arg-type]


def test_expand_territory_codes_is_deterministic_and_uses_module_versioned_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert expand_territory_codes(()) == frozenset()
    assert expand_territory_codes(["in", "ae"]) == frozenset({"IN", "AE"})
    assert expand_territory_codes(["in", "ae"]) == expand_territory_codes(["ae", "in"])

    # Default empty REGION_EXPANSIONS rejects unknown region names.
    with pytest.raises(ValueError, match="Unknown or invalid"):
        expand_territory_codes(["TEST_REGION"])

    # Production signature does not expose a region_expansions override parameter.
    with pytest.raises(TypeError):
        expand_territory_codes(["IN"], region_expansions=MappingProxyType({}))  # type: ignore[call-arg]

    # Patch module-level REGION_EXPANSIONS to verify deterministic expansion without
    # inventing regions in the committed constant.
    sample_regions = MappingProxyType({"SAMPLE_PAIR": frozenset({"IN", "AE"})})
    monkeypatch.setattr(territories, "REGION_EXPANSIONS", sample_regions)
    assert expand_territory_codes(["sample_pair", "us"]) == frozenset({"IN", "AE", "US"})
    assert expand_territory_codes(["sample_pair", "in"]) == frozenset({"IN", "AE"})

    # Duplicate region keys rejected after normalization.
    with pytest.raises(ValueError, match="Duplicate"):
        expand_territory_codes(["sample_pair", "SAMPLE_PAIR"])

    # Corrupted region mapping containing an invalid code fails closed.
    bad_regions = MappingProxyType({"BAD_REG": frozenset({"IN", "ZZ"})})
    monkeypatch.setattr(territories, "REGION_EXPANSIONS", bad_regions)
    with pytest.raises(ValueError, match="invalid country code"):
        expand_territory_codes(["BAD_REG"])

    # Bare strings rejected.
    with pytest.raises(ValueError, match="bare string"):
        expand_territory_codes("IN")


def test_resolve_territory_set_include_and_worldwide_except_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # include requires at least one recognized country or region code.
    with pytest.raises(ValueError, match="at least one"):
        resolve_territory_set("include", ())
    with pytest.raises(ValueError, match="at least one"):
        resolve_territory_set("include", [])

    # include returns exact expanded set.
    assert resolve_territory_set("include", ["in", "ae"]) == frozenset({"IN", "AE"})

    # Production signature does not expose a region_expansions override parameter.
    with pytest.raises(TypeError):
        resolve_territory_set("include", ["IN"], region_expansions=MappingProxyType({}))  # type: ignore[call-arg]

    # worldwide_except allows empty exclusions (pure worldwide = all 249 codes).
    worldwide = resolve_territory_set("worldwide_except", ())
    assert worldwide == ISO_3166_1_ALPHA_2_CODES
    assert len(worldwide) == 249

    # worldwide_except subtracts exclusions deterministically.
    excluded_us_cn = resolve_territory_set("worldwide_except", ["us", "cn"])
    assert len(excluded_us_cn) == 247
    assert "US" not in excluded_us_cn
    assert "CN" not in excluded_us_cn
    assert "IN" in excluded_us_cn

    # Empty region in include is rejected because it expands to zero countries.
    empty_region: MappingProxyType[str, frozenset[str]] = MappingProxyType({"EMPTY": frozenset()})
    monkeypatch.setattr(territories, "REGION_EXPANSIONS", empty_region)
    with pytest.raises(ValueError, match="at least one"):
        resolve_territory_set("include", ["EMPTY"])

    # Invalid mode rejected.
    with pytest.raises(ValueError, match="Invalid territory mode"):
        resolve_territory_set("exclude", ["IN"])  # type: ignore[arg-type]
