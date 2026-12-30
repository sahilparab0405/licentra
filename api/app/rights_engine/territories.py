"""Pure ISO 3166-1 alpha-2 territory normalization and versioned region expansion.

This module uses Python standard-library functionality only and has no database,
network, clock, filesystem, or external package dependencies.

Country-code source & version:
- ``ISO_3166_1_ALPHA_2_CODES`` pins the 249 two-letter ISO 3166-1 alpha-2 codes
  verified 1:1 in unit tests against IANA ``iso3166.tab`` from ``tzdata 2026.6``
  (which documents currency as of ``ISO/TC 46 N1127``, 2024-02-29). The primary
  ISO 3166-1:2020 publication was not directly queried; ``tzdata`` is used only
  by tests and is not a runtime dependency.
- Rationale: ``rights_engine`` must remain self-contained (stdlib + Pydantic
  only) and deterministic across environments, so the officially assigned set
  is pinned statically here instead of adding a third-party dependency such as
  ``pycountry``.
- Excluded intentionally: user-assigned codes (e.g., ``XK``, ``AA``, ``QM``-``QZ``,
  ``XA``-``XZ``, ``ZZ``) and exceptionally/transitionally/indeterminately
  reserved or deprecated codes (e.g., ``EU``, ``EZ``, ``UK``, ``UN``, ``AN``,
  ``CS``, ``FX``, ``SU``, ``YU``).

Region expansions:
- ``REGION_EXPANSIONS`` is intentionally empty in T09 (version ``0.1.0``). No
  region names or membership definitions are invented. Future region additions
  must be deliberate, version-bumped product decisions.
"""

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Literal

TerritoryMode = Literal["include", "worldwide_except"]

ISO_3166_1_ALPHA_2_VERSION: str = "ISO-3166-1-alpha-2:ISO-TC46-N1127-2024-02-29"
ISO_3166_1_ALPHA_2_CODES: frozenset[str] = frozenset(
    {
        # A (16)
        "AD",
        "AE",
        "AF",
        "AG",
        "AI",
        "AL",
        "AM",
        "AO",
        "AQ",
        "AR",
        "AS",
        "AT",
        "AU",
        "AW",
        "AX",
        "AZ",
        # B (21)
        "BA",
        "BB",
        "BD",
        "BE",
        "BF",
        "BG",
        "BH",
        "BI",
        "BJ",
        "BL",
        "BM",
        "BN",
        "BO",
        "BQ",
        "BR",
        "BS",
        "BT",
        "BV",
        "BW",
        "BY",
        "BZ",
        # C (19)
        "CA",
        "CC",
        "CD",
        "CF",
        "CG",
        "CH",
        "CI",
        "CK",
        "CL",
        "CM",
        "CN",
        "CO",
        "CR",
        "CU",
        "CV",
        "CW",
        "CX",
        "CY",
        "CZ",
        # D (6)
        "DE",
        "DJ",
        "DK",
        "DM",
        "DO",
        "DZ",
        # E (7)
        "EC",
        "EE",
        "EG",
        "EH",
        "ER",
        "ES",
        "ET",
        # F (6)
        "FI",
        "FJ",
        "FK",
        "FM",
        "FO",
        "FR",
        # G (19)
        "GA",
        "GB",
        "GD",
        "GE",
        "GF",
        "GG",
        "GH",
        "GI",
        "GL",
        "GM",
        "GN",
        "GP",
        "GQ",
        "GR",
        "GS",
        "GT",
        "GU",
        "GW",
        "GY",
        # H (6)
        "HK",
        "HM",
        "HN",
        "HR",
        "HT",
        "HU",
        # I (10)
        "ID",
        "IE",
        "IL",
        "IM",
        "IN",
        "IO",
        "IQ",
        "IR",
        "IS",
        "IT",
        # J (4)
        "JE",
        "JM",
        "JO",
        "JP",
        # K (11)
        "KE",
        "KG",
        "KH",
        "KI",
        "KM",
        "KN",
        "KP",
        "KR",
        "KW",
        "KY",
        "KZ",
        # L (11)
        "LA",
        "LB",
        "LC",
        "LI",
        "LK",
        "LR",
        "LS",
        "LT",
        "LU",
        "LV",
        "LY",
        # M (23)
        "MA",
        "MC",
        "MD",
        "ME",
        "MF",
        "MG",
        "MH",
        "MK",
        "ML",
        "MM",
        "MN",
        "MO",
        "MP",
        "MQ",
        "MR",
        "MS",
        "MT",
        "MU",
        "MV",
        "MW",
        "MX",
        "MY",
        "MZ",
        # N (12)
        "NA",
        "NC",
        "NE",
        "NF",
        "NG",
        "NI",
        "NL",
        "NO",
        "NP",
        "NR",
        "NU",
        "NZ",
        # O (1)
        "OM",
        # P (14)
        "PA",
        "PE",
        "PF",
        "PG",
        "PH",
        "PK",
        "PL",
        "PM",
        "PN",
        "PR",
        "PS",
        "PT",
        "PW",
        "PY",
        # Q (1)
        "QA",
        # R (5)
        "RE",
        "RO",
        "RS",
        "RU",
        "RW",
        # S (21)
        "SA",
        "SB",
        "SC",
        "SD",
        "SE",
        "SG",
        "SH",
        "SI",
        "SJ",
        "SK",
        "SL",
        "SM",
        "SN",
        "SO",
        "SR",
        "SS",
        "ST",
        "SV",
        "SX",
        "SY",
        "SZ",
        # T (16)
        "TC",
        "TD",
        "TF",
        "TG",
        "TH",
        "TJ",
        "TK",
        "TL",
        "TM",
        "TN",
        "TO",
        "TR",
        "TT",
        "TV",
        "TW",
        "TZ",
        # U (6)
        "UA",
        "UG",
        "UM",
        "US",
        "UY",
        "UZ",
        # V (7)
        "VA",
        "VC",
        "VE",
        "VG",
        "VI",
        "VN",
        "VU",
        # W (2)
        "WF",
        "WS",
        # Y (2)
        "YE",
        "YT",
        # Z (3)
        "ZA",
        "ZM",
        "ZW",
    }
)

REGION_TABLE_VERSION: str = "0.1.0"
REGION_EXPANSIONS: Mapping[str, frozenset[str]] = MappingProxyType({})


def normalize_territory_code(raw: str) -> str:
    """Validate and normalize one ISO 3166-1 alpha-2 code or known region key.

    Valid lowercase ASCII inputs are normalized to uppercase. Non-string values,
    empty strings, any whitespace, non-ASCII characters, user-assigned/reserved
    codes, and unknown codes/regions are rejected with ``ValueError``.
    """
    if not isinstance(raw, str):
        raise ValueError("Territory code must be a string.")
    if not raw:
        raise ValueError("Territory code must not be empty.")
    if any(ch.isspace() for ch in raw):
        raise ValueError(f"Territory code must not contain whitespace: {raw!r}.")
    if not raw.isascii():
        raise ValueError(f"Territory code must be ASCII: {raw!r}.")

    canonical = raw.upper()
    if canonical in ISO_3166_1_ALPHA_2_CODES or canonical in REGION_EXPANSIONS:
        return canonical
    raise ValueError(f"Unknown or invalid territory code: {raw!r}.")


def normalize_territory_codes(codes: Sequence[str]) -> tuple[str, ...]:
    """Normalize a sequence of territory codes, preserving order and rejecting duplicates."""
    if isinstance(codes, (str, bytes, bytearray)):
        raise ValueError("Territory codes must be a sequence of strings, not a bare string.")

    result: list[str] = []
    seen: set[str] = set()
    for raw in codes:
        canonical = normalize_territory_code(raw)
        if canonical in seen:
            raise ValueError(f"Duplicate territory code: {canonical!r}.")
        seen.add(canonical)
        result.append(canonical)
    return tuple(result)


def expand_territory_codes(codes: Sequence[str]) -> frozenset[str]:
    """Expand normalized country codes and versioned region keys to ISO alpha-2 codes.

    Uses only the module-level immutable ``REGION_EXPANSIONS`` mapping (empty in T09).
    """
    normalized = normalize_territory_codes(codes)
    expanded: set[str] = set()
    for canonical in normalized:
        if canonical in REGION_EXPANSIONS:
            members = REGION_EXPANSIONS[canonical]
            for member in members:
                if member not in ISO_3166_1_ALPHA_2_CODES:
                    raise ValueError(
                        f"Region {canonical!r} contains invalid country code {member!r}."
                    )
            expanded.update(members)
        else:
            expanded.add(canonical)
    return frozenset(expanded)


def resolve_territory_set(mode: TerritoryMode, codes: Sequence[str]) -> frozenset[str]:
    """Resolve an ``include`` or ``worldwide_except`` territory spec to ISO alpha-2 codes.

    - ``include`` requires at least one recognized country or region code.
    - ``worldwide_except`` permits empty exclusions (meaning all 249 assigned
      ISO 3166-1 alpha-2 codes).
    """
    if mode not in ("include", "worldwide_except"):
        raise ValueError(f"Invalid territory mode: {mode!r}.")

    expanded = expand_territory_codes(codes)
    if mode == "include":
        if not expanded:
            raise ValueError(
                "include territory mode requires at least one recognized country or region code."
            )
        return expanded
    return ISO_3166_1_ALPHA_2_CODES - expanded
