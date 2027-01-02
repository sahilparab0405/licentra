"""Pure T17-B publication validation gates, hashing, and relation remapping.

No database, network, filesystem, clock, or LLM access.
"""

import hashlib
import json
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from pydantic import ValidationError

from app.modules.rights import evidence as evidence_verifier
from app.modules.rights.schemas import ALL_TERM_CATEGORIES, MAX_QUOTE_LENGTH
from app.rights_engine.types import TERM_ADAPTER, EditingTerm, UsageTerm

_VALID_DECISION_STATUSES = frozenset({"confirmed", "edited", "rejected"})
_VALID_CATEGORY_STATES = frozenset({"present", "confirmed_absent", "unclear"})
_VALID_RELATIONS = frozenset({"replaces", "exception_to", "contradicts"})
_VALID_LOCATION_QUALITIES = frozenset({"exact", "page_only"})
_POSSIBLE_CONTRADICTION_TYPE = "possible_contradiction"


@dataclass(frozen=True, slots=True)
class PublishGateError:
    """One deterministic publication-gate failure returned in 422 problem+json."""

    code: str
    message: str
    category: str | None = None
    term_key: str | None = None

    def as_dict(self) -> dict[str, str]:
        data: dict[str, str] = {"code": self.code, "message": self.message}
        if self.category is not None:
            data["category"] = self.category
        if self.term_key is not None:
            data["term_key"] = self.term_key
        return data


@dataclass(frozen=True, slots=True)
class DraftTermSnapshot:
    id: uuid.UUID
    document_id: uuid.UUID
    term_key: str
    category: str
    schema_version: str
    payload: Mapping[str, Any]
    review_status: str
    flags: Sequence[Any]


@dataclass(frozen=True, slots=True)
class DraftEvidenceSnapshot:
    document_id: uuid.UUID
    page_no: int
    block_ids: Sequence[str]
    quote: str
    quote_verified: bool
    regions: Sequence[Mapping[str, Any]]
    location_quality: str
    geometry_version: str | None


@dataclass(frozen=True, slots=True)
class DraftRelationSnapshot:
    from_term_key: str
    to_term_key: str
    relation: str
    effective_from: date | None


@dataclass(frozen=True, slots=True)
class CategoryReviewSnapshot:
    category: str
    state: str


@dataclass(frozen=True, slots=True)
class PlannedEvidence:
    document_id: uuid.UUID
    page_no: int
    block_ids: tuple[str, ...]
    quote: str
    quote_verified: bool
    regions: tuple[dict[str, Any], ...]
    location_quality: str
    geometry_version: str | None


@dataclass(frozen=True, slots=True)
class PlannedTerm:
    term_key: str
    category: str
    schema_version: str
    payload: dict[str, Any]
    payload_hash: str
    source_document_id: uuid.UUID
    evidence: tuple[PlannedEvidence, ...]


@dataclass(frozen=True, slots=True)
class PlannedRelation:
    from_term_key: str
    to_term_key: str
    relation: str
    effective_from: date | None


@dataclass(frozen=True, slots=True)
class PublicationPlan:
    category_states: dict[str, str]
    reviewed_document_ids: tuple[str, ...]
    terms: tuple[PlannedTerm, ...]
    relations: tuple[PlannedRelation, ...]


def compute_payload_hash(payload: Mapping[str, Any]) -> str:
    """Compute the deterministic lowercase SHA-256 hex digest of a canonical JSON payload."""
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _clone_valid_evidence(
    ev: DraftEvidenceSnapshot,
) -> tuple[PlannedEvidence | None, str | None]:
    if ev.page_no < 1:
        return None, "Evidence page_no must be >= 1."
    if not isinstance(ev.quote, str) or not ev.quote.strip():
        return None, "Evidence quote must not be blank."
    if len(ev.quote) > MAX_QUOTE_LENGTH:
        return None, f"Evidence quote exceeds {MAX_QUOTE_LENGTH} characters."
    if ev.location_quality not in _VALID_LOCATION_QUALITIES:
        return None, "Evidence location_quality is invalid."
    if not isinstance(ev.block_ids, Sequence) or isinstance(ev.block_ids, (str, bytes)):
        return None, "Evidence block_ids must be an array of strings."
    if not all(isinstance(bid, str) for bid in ev.block_ids):
        return None, "Evidence block_ids must contain only strings."

    if ev.geometry_version is not None and not ev.geometry_version.strip():
        return None, "Evidence geometry_version must not be blank."

    cloned_regions: list[dict[str, Any]] = []
    if ev.location_quality == "exact":
        if not ev.quote_verified:
            return None, "Exact-location evidence requires quote_verified=true."
        if ev.geometry_version != evidence_verifier.SUPPORTED_GEOMETRY_VERSION:
            return None, "Exact-location evidence requires supported geometry_version."
        if not ev.regions:
            return None, "Exact-location evidence requires non-empty regions."
        for region in ev.regions:
            if not isinstance(region, Mapping):
                return None, "Evidence region must be an object."
            page = region.get("page")
            rects = region.get("rects")
            if isinstance(page, bool) or not isinstance(page, int) or page < 1:
                return None, "Evidence region page must be an integer >= 1."
            if not isinstance(rects, Sequence) or isinstance(rects, (str, bytes)) or not rects:
                return None, "Evidence region rects must be a non-empty array."
            cloned_rects: list[dict[str, float]] = []
            for rect in rects:
                if not evidence_verifier.is_valid_normalized_rect(rect):
                    return None, "Evidence region contains invalid normalized rectangle bounds."
                cloned_rects.append(
                    {
                        "x0": float(rect["x0"]),
                        "y0": float(rect["y0"]),
                        "x1": float(rect["x1"]),
                        "y1": float(rect["y1"]),
                    }
                )
            cloned_regions.append({"page": page, "rects": cloned_rects})
    else:
        for region in ev.regions:
            if not isinstance(region, Mapping):
                return None, "Evidence region must be an object."
            page = region.get("page")
            rects = region.get("rects")
            if isinstance(page, bool) or not isinstance(page, int) or page < 1:
                return None, "Evidence region page must be an integer >= 1."
            if not isinstance(rects, Sequence) or isinstance(rects, (str, bytes)):
                return None, "Evidence region rects must be an array."
            cloned_rects = []
            for rect in rects:
                if not evidence_verifier.is_valid_normalized_rect(rect):
                    return None, "Evidence region contains invalid normalized rectangle bounds."
                cloned_rects.append(
                    {
                        "x0": float(rect["x0"]),
                        "y0": float(rect["y0"]),
                        "x1": float(rect["x1"]),
                        "y1": float(rect["y1"]),
                    }
                )
            cloned_regions.append({"page": page, "rects": cloned_rects})

    return (
        PlannedEvidence(
            document_id=ev.document_id,
            page_no=ev.page_no,
            block_ids=tuple(ev.block_ids),
            quote=ev.quote,
            quote_verified=ev.quote_verified,
            regions=tuple(cloned_regions),
            location_quality=ev.location_quality,
            geometry_version=ev.geometry_version,
        ),
        None,
    )


def _detect_cycle(relations: Sequence[PlannedRelation]) -> str | None:
    """Detect any directed cycle across relations via deterministic 3-color DFS."""
    adjacency: dict[str, list[str]] = {}
    for rel in relations:
        adjacency.setdefault(rel.from_term_key, []).append(rel.to_term_key)
    for key in adjacency:
        adjacency[key].sort()

    state: dict[str, int] = {}
    for start in sorted(adjacency):
        if state.get(start, 0) != 0:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        state[start] = 1
        while stack:
            node, idx = stack[-1]
            neighbors = adjacency.get(node, [])
            if idx >= len(neighbors):
                state[node] = 2
                stack.pop()
                continue
            stack[-1] = (node, idx + 1)
            nxt = neighbors[idx]
            nxt_state = state.get(nxt, 0)
            if nxt_state == 1:
                return nxt
            if nxt_state == 0:
                state[nxt] = 1
                stack.append((nxt, 0))
    return None


def _term_effect_from_validated(term: object) -> str | None:
    if isinstance(term, (UsageTerm, EditingTerm)):
        return term.effect
    return None


def build_publication_plan(
    *,
    draft_terms: Sequence[DraftTermSnapshot],
    evidence_by_term: Mapping[uuid.UUID, Sequence[DraftEvidenceSnapshot]],
    draft_relations: Sequence[DraftRelationSnapshot],
    category_reviews: Sequence[CategoryReviewSnapshot],
) -> PublicationPlan | tuple[PublishGateError, ...]:
    """Validate every Blueprint Section 16 publication gate and return an immutable plan."""
    errors: list[PublishGateError] = []

    ordered_drafts = sorted(draft_terms, key=lambda t: (t.category, t.term_key, str(t.id)))

    # 1. Every draft term must be explicitly decided (no proposed or unknown statuses).
    for term in ordered_drafts:
        if term.review_status not in _VALID_DECISION_STATUSES:
            errors.append(
                PublishGateError(
                    code="term_not_decided",
                    message=(
                        f"Draft term '{term.term_key}' has status '{term.review_status}' "
                        "and must be confirmed, edited, or rejected before publishing."
                    ),
                    category=term.category,
                    term_key=term.term_key,
                )
            )

    active_drafts = [t for t in ordered_drafts if t.review_status != "rejected"]
    active_by_key: dict[str, DraftTermSnapshot] = {t.term_key: t for t in active_drafts}
    active_by_category: dict[str, list[DraftTermSnapshot]] = defaultdict(list)
    for term in active_drafts:
        active_by_category[term.category].append(term)

    # 2. All seven categories must have a valid review-checklist answer.
    review_map: dict[str, str] = {r.category: r.state for r in category_reviews}
    category_states: dict[str, str] = {}
    for category in ALL_TERM_CATEGORIES:
        state = review_map.get(category)
        if state is None:
            errors.append(
                PublishGateError(
                    code="category_review_missing",
                    message=f"Category '{category}' must be answered before publishing.",
                    category=category,
                )
            )
            continue
        if state not in _VALID_CATEGORY_STATES:
            errors.append(
                PublishGateError(
                    code="invalid_category_state",
                    message=f"Category '{category}' has unsupported state '{state}'.",
                    category=category,
                )
            )
            continue
        # Preserve exact state (including 'unclear') without ever collapsing to permission.
        category_states[category] = state

        count = len(active_by_category.get(category, ()))
        if state == "present" and count == 0:
            errors.append(
                PublishGateError(
                    code="present_category_without_terms",
                    message=f"Category '{category}' is marked present but has no active terms.",
                    category=category,
                )
            )
        elif state == "confirmed_absent" and count > 0:
            errors.append(
                PublishGateError(
                    code="absent_category_has_terms",
                    message=(
                        f"Category '{category}' is marked confirmed_absent but has active terms."
                    ),
                    category=category,
                )
            )

    # 3. Validate active terms: structured contradiction flags, payload schema, verified evidence.
    validated_by_key: dict[str, object] = {}
    planned_terms: list[PlannedTerm] = []
    reviewed_doc_ids: set[str] = set()

    for term in active_drafts:
        for flag in term.flags:
            if not isinstance(flag, Mapping):
                errors.append(
                    PublishGateError(
                        code="invalid_term_flag",
                        message=f"Draft term '{term.term_key}' contains a non-object flag entry.",
                        category=term.category,
                        term_key=term.term_key,
                    )
                )
                continue
            flag_type = flag.get("type")
            if not isinstance(flag_type, str) or not flag_type.strip():
                errors.append(
                    PublishGateError(
                        code="invalid_term_flag",
                        message=f"Draft term '{term.term_key}' contains a flag without a type.",
                        category=term.category,
                        term_key=term.term_key,
                    )
                )
                continue
            if flag_type == _POSSIBLE_CONTRADICTION_TYPE and flag.get("resolved") is not True:
                errors.append(
                    PublishGateError(
                        code="unresolved_contradiction",
                        message=(
                            f"Draft term '{term.term_key}' has an unresolved "
                            "possible_contradiction flag."
                        ),
                        category=term.category,
                        term_key=term.term_key,
                    )
                )

        if not term.schema_version.strip():
            errors.append(
                PublishGateError(
                    code="invalid_schema_version",
                    message=f"Draft term '{term.term_key}' has a blank schema_version.",
                    category=term.category,
                    term_key=term.term_key,
                )
            )

        payload_dict: dict[str, Any] | None = None
        payload_hash: str | None = None
        try:
            validated_term = TERM_ADAPTER.validate_python(dict(term.payload))
        except ValidationError:
            errors.append(
                PublishGateError(
                    code="invalid_term_payload",
                    message=f"Draft term '{term.term_key}' payload failed schema validation.",
                    category=term.category,
                    term_key=term.term_key,
                )
            )
        else:
            if validated_term.category != term.category:
                errors.append(
                    PublishGateError(
                        code="category_mismatch",
                        message=(
                            f"Draft term '{term.term_key}' category '{term.category}' "
                            f"does not match payload.category '{validated_term.category}'."
                        ),
                        category=term.category,
                        term_key=term.term_key,
                    )
                )
            else:
                validated_by_key[term.term_key] = validated_term
                payload_dict = validated_term.model_dump(mode="json")
                payload_hash = compute_payload_hash(payload_dict)

        raw_evidence = list(evidence_by_term.get(term.id, ()))
        planned_evidence: list[PlannedEvidence] = []
        has_verified = False
        for ev in raw_evidence:
            cleaned_ev, ev_err = _clone_valid_evidence(ev)
            if ev_err is not None or cleaned_ev is None:
                errors.append(
                    PublishGateError(
                        code="invalid_evidence",
                        message=f"Draft term '{term.term_key}': {ev_err}",
                        category=term.category,
                        term_key=term.term_key,
                    )
                )
                continue
            if cleaned_ev.quote_verified:
                has_verified = True
            planned_evidence.append(cleaned_ev)
            reviewed_doc_ids.add(str(cleaned_ev.document_id))

        if not has_verified:
            errors.append(
                PublishGateError(
                    code="missing_verified_evidence",
                    message=(
                        f"Active term '{term.term_key}' requires at least one "
                        "quote_verified=true evidence record."
                    ),
                    category=term.category,
                    term_key=term.term_key,
                )
            )

        reviewed_doc_ids.add(str(term.document_id))
        if payload_dict is not None and payload_hash is not None:
            planned_terms.append(
                PlannedTerm(
                    term_key=term.term_key,
                    category=term.category,
                    schema_version=term.schema_version,
                    payload=payload_dict,
                    payload_hash=payload_hash,
                    source_document_id=term.document_id,
                    evidence=tuple(planned_evidence),
                )
            )

    # 4. Validate, canonicalize, and cycle-check relations (never silently drop invalid edges).
    planned_relations: list[PlannedRelation] = []
    seen_relations: set[tuple[str, str, str]] = set()
    for rel in draft_relations:
        if rel.relation not in _VALID_RELATIONS:
            errors.append(
                PublishGateError(
                    code="invalid_relation_kind",
                    message=f"Unsupported relation kind '{rel.relation}'.",
                )
            )
            continue

        from_key = rel.from_term_key
        to_key = rel.to_term_key
        if rel.relation == "contradicts" and from_key > to_key:
            from_key, to_key = to_key, from_key

        if from_key == to_key:
            errors.append(
                PublishGateError(
                    code="self_loop_relation",
                    message=f"Relation '{rel.relation}' cannot reference '{from_key}' twice.",
                    term_key=from_key,
                )
            )
            continue

        if rel.effective_from is not None and rel.relation != "replaces":
            errors.append(
                PublishGateError(
                    code="invalid_effective_from",
                    message="effective_from is only permitted on 'replaces' relations.",
                    term_key=from_key,
                )
            )

        from_draft = active_by_key.get(from_key)
        to_draft = active_by_key.get(to_key)
        if from_draft is None or to_draft is None:
            missing = from_key if from_draft is None else to_key
            errors.append(
                PublishGateError(
                    code="invalid_relation_endpoint",
                    message=(
                        f"Relation '{rel.relation}' references term '{missing}' which is "
                        "missing or rejected."
                    ),
                    term_key=missing,
                )
            )
            continue

        edge_key = (from_key, to_key, rel.relation)
        if edge_key in seen_relations:
            errors.append(
                PublishGateError(
                    code="duplicate_relation",
                    message=(
                        f"Duplicate '{rel.relation}' relation between '{from_key}' and '{to_key}'."
                    ),
                    term_key=from_key,
                )
            )
            continue
        seen_relations.add(edge_key)

        if rel.relation == "exception_to":
            if from_draft.category != to_draft.category:
                errors.append(
                    PublishGateError(
                        code="invalid_relation_endpoints",
                        message=(
                            f"exception_to relation between '{from_key}' and '{to_key}' "
                            "must link terms in the same category."
                        ),
                        category=from_draft.category,
                        term_key=from_key,
                    )
                )
            else:
                from_val = validated_by_key.get(from_key)
                to_val = validated_by_key.get(to_key)
                if from_val is not None and to_val is not None:
                    from_eff = _term_effect_from_validated(from_val)
                    to_eff = _term_effect_from_validated(to_val)
                    if from_eff is None or to_eff is None or from_eff == to_eff:
                        errors.append(
                            PublishGateError(
                                code="invalid_relation_endpoints",
                                message=(
                                    f"exception_to relation between '{from_key}' and '{to_key}' "
                                    "must link terms with opposite effects."
                                ),
                                category=from_draft.category,
                                term_key=from_key,
                            )
                        )

        planned_relations.append(
            PlannedRelation(
                from_term_key=from_key,
                to_term_key=to_key,
                relation=rel.relation,
                effective_from=rel.effective_from,
            )
        )

    planned_relations.sort(key=lambda r: (r.relation, r.from_term_key, r.to_term_key))
    cycle_node = _detect_cycle(planned_relations)
    if cycle_node is not None:
        errors.append(
            PublishGateError(
                code="relation_cycle",
                message=f"Cycle detected in published relations involving '{cycle_node}'.",
                term_key=cycle_node,
            )
        )

    if errors:
        return tuple(errors)

    return PublicationPlan(
        category_states=category_states,
        reviewed_document_ids=tuple(sorted(reviewed_doc_ids)),
        terms=tuple(planned_terms),
        relations=tuple(planned_relations),
    )
