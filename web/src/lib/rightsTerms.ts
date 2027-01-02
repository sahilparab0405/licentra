/**
 * Pure TypeScript definitions, validation helpers, and T15 PDF highlight bridging
 * for Licentra draft terms, relations, evidence, and category checklists.
 *
 * Mirrors ``api/app/rights_engine/types.py`` and ``api/app/modules/rights/schemas.py``.
 * Territory validation is intentionally format-only (/^[A-Z]{2}$/) with duplicate
 * rejection; the backend remains authoritative for full ISO 3166-1 alpha-2 validity.
 */

import {
  isSupportedGeometryVersion,
  isValidNormalizedRect,
  isValidPageNo,
  type EvidenceHighlightInput,
  type EvidenceRegion,
  type LocationQuality,
} from "./pdfGeometry";

export type TermCategory =
  | "usage"
  | "editing"
  | "approval"
  | "exclusivity"
  | "ownership"
  | "extension_option"
  | "termination";

export const ALL_TERM_CATEGORIES: readonly TermCategory[] = [
  "usage",
  "editing",
  "approval",
  "exclusivity",
  "ownership",
  "extension_option",
  "termination",
];

export type DimState = "stated" | "unstated" | "unclear";
export type UsageType = "organic" | "paid" | "whitelisted";
export type Channel = "instagram" | "facebook" | "tiktok" | "youtube" | "website" | "other";
export type ChannelValue = Channel | "all";
export type EditType = "crop" | "caption" | "cutdown" | "audio" | "ai_modify";
export type Anchor = "signature" | "delivery" | "first_publication" | "campaign_end";
export type EndAnchor = Anchor | "licence_start";
export type PreconditionKind = "payment" | "approval" | "delivery" | "other";
export type TerritoryMode = "include" | "worldwide_except";

export type UsageEffect = "grant" | "prohibition";
export type EditingEffect = "allow" | "prohibit";
export type RestrictedParty = "creator" | "brand" | "unclear";
export type OwnershipKind = "creator_retains" | "assigned_to_brand" | "joint" | "unclear";
export type StartKind = "fixed" | "anchor" | "unstated" | "unclear";
export type EndKind = "fixed" | "duration" | "perpetual" | "unstated" | "unclear";

export type RelationKind = "replaces" | "exception_to" | "contradicts";
export type DraftCreateReviewStatus = "proposed";
export type DraftReviewStatus = "proposed" | "confirmed" | "edited" | "rejected";
export type CategoryReviewState = "present" | "confirmed_absent" | "unclear";

export const MAX_QUOTE_LENGTH = 600;
export const MAX_TERM_KEY_LENGTH = 128;

export interface Dim {
  state: DimState;
  note?: string | null;
}

export interface TextDim extends Dim {
  value: string | null;
}

export interface UsageTypesDim extends Dim {
  values: UsageType[];
}

export interface ChannelsDim extends Dim {
  values: ChannelValue[];
}

export interface EditTypesDim extends Dim {
  values: EditType[];
}

export interface TerritoryDim extends Dim {
  mode: TerritoryMode | null;
  codes: string[];
}

export interface Precondition {
  kind: PreconditionKind;
  description: string;
}

export interface Scope {
  usage_types: UsageTypesDim;
  channels: ChannelsDim;
}

export interface StartSpec {
  kind: StartKind;
  on_date: string | null;
  anchor: Anchor | null;
  months: number;
  days: number;
}

export interface EndSpec {
  kind: EndKind;
  on_date: string | null;
  anchor: EndAnchor | null;
  months: number;
  days: number;
}

export interface UsageTerm {
  category: "usage";
  effect: UsageEffect;
  scope: Scope;
  territory: TerritoryDim;
  start: StartSpec;
  end: EndSpec;
  preconditions: Precondition[];
  obligations: string[];
}

export interface EditingTerm {
  category: "editing";
  effect: EditingEffect;
  edits: EditTypesDim;
  scope: Scope;
}

export interface ApprovalTerm {
  category: "approval";
  scope: Scope;
  approver: TextDim;
  method: TextDim;
}

export interface ExclusivityTerm {
  category: "exclusivity";
  restricted_party: RestrictedParty;
  competitor_categories: TextDim;
  territory: TerritoryDim;
  start: StartSpec;
  end: EndSpec;
}

export interface OwnershipTerm {
  category: "ownership";
  kind: OwnershipKind;
  details: TextDim;
}

export interface ExtensionOptionTerm {
  category: "extension_option";
  holder: TextDim;
  extension: TextDim;
  notice: TextDim;
  fee: TextDim;
}

export interface TerminationTerm {
  category: "termination";
  triggers: TextDim;
  notice: TextDim;
  post_termination: TextDim;
}

export type Term =
  | UsageTerm
  | EditingTerm
  | ApprovalTerm
  | ExclusivityTerm
  | OwnershipTerm
  | ExtensionOptionTerm
  | TerminationTerm;

/** Client evidence payload. Verification flags are server-owned and forbidden here. */
export interface DraftEvidenceInput {
  document_id: string;
  page_no: number;
  block_ids: string[];
  quote: string;
  regions: EvidenceRegion[];
  geometry_version: string | null;
}

export interface DraftEvidenceLike {
  readonly page_no: number;
  readonly quote: string;
  readonly quote_verified: boolean;
  readonly location_quality: LocationQuality;
  readonly geometry_version: string | null | undefined;
  readonly regions: readonly EvidenceRegion[] | null | undefined;
}

export interface RelationInput {
  from_term_key: string;
  to_term_key: string;
  relation: RelationKind;
  effective_from: string | null;
}

export interface RelationEndpointSummary {
  readonly category: TermCategory;
  readonly payload: Readonly<Record<string, unknown>>;
}

export interface ValidationIssue {
  readonly field: string;
  readonly message: string;
}

const ISO_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const TERRITORY_CODE_FORMAT_RE = /^[A-Z]{2}$/;
const VALID_USAGE_TYPES: ReadonlySet<string> = new Set<UsageType>(["organic", "paid", "whitelisted"]);
const VALID_CHANNELS: ReadonlySet<string> = new Set<ChannelValue>([
  "instagram",
  "facebook",
  "tiktok",
  "youtube",
  "website",
  "other",
  "all",
]);
const VALID_EDIT_TYPES: ReadonlySet<string> = new Set<EditType>([
  "crop",
  "caption",
  "cutdown",
  "audio",
  "ai_modify",
]);
const VALID_ANCHORS: ReadonlySet<string> = new Set<Anchor>([
  "signature",
  "delivery",
  "first_publication",
  "campaign_end",
]);
const VALID_END_ANCHORS: ReadonlySet<string> = new Set<EndAnchor>([
  "signature",
  "delivery",
  "first_publication",
  "campaign_end",
  "licence_start",
]);
const VALID_PRECONDITION_KINDS: ReadonlySet<string> = new Set<PreconditionKind>([
  "payment",
  "approval",
  "delivery",
  "other",
]);
const VALID_DIM_STATES: ReadonlySet<string> = new Set<DimState>(["stated", "unstated", "unclear"]);
const VALID_RELATIONS: ReadonlySet<string> = new Set<RelationKind>([
  "replaces",
  "exception_to",
  "contradicts",
]);

function isValidIsoDate(raw: string): boolean {
  const match = ISO_DATE_RE.exec(raw);
  if (!match) {
    return false;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const parsed = new Date(Date.UTC(year, month - 1, day));
  return (
    parsed.getUTCFullYear() === year &&
    parsed.getUTCMonth() === month - 1 &&
    parsed.getUTCDate() === day
  );
}

function isNonNegInt(value: number): boolean {
  return Number.isInteger(value) && value >= 0;
}

function unstatedText(): TextDim {
  return { state: "unstated", note: null, value: null };
}

function unstatedScope(): Scope {
  return {
    usage_types: { state: "unstated", note: null, values: [] },
    channels: { state: "unstated", note: null, values: [] },
  };
}

function unstatedTerritory(): TerritoryDim {
  return { state: "unstated", note: null, mode: null, codes: [] };
}

function unstatedStart(): StartSpec {
  return { kind: "unstated", on_date: null, anchor: null, months: 0, days: 0 };
}

function unstatedEnd(): EndSpec {
  return { kind: "unstated", on_date: null, anchor: null, months: 0, days: 0 };
}

/** Build a conservative, schema-valid blank term defaulting every dimension to ``unstated``. */
export function createEmptyTerm(category: TermCategory): Term {
  switch (category) {
    case "usage":
      return {
        category: "usage",
        effect: "grant",
        scope: unstatedScope(),
        territory: unstatedTerritory(),
        start: unstatedStart(),
        end: unstatedEnd(),
        preconditions: [],
        obligations: [],
      };
    case "editing":
      return {
        category: "editing",
        effect: "allow",
        edits: { state: "unstated", note: null, values: [] },
        scope: unstatedScope(),
      };
    case "approval":
      return {
        category: "approval",
        scope: unstatedScope(),
        approver: unstatedText(),
        method: unstatedText(),
      };
    case "exclusivity":
      return {
        category: "exclusivity",
        restricted_party: "unclear",
        competitor_categories: unstatedText(),
        territory: unstatedTerritory(),
        start: unstatedStart(),
        end: unstatedEnd(),
      };
    case "ownership":
      return {
        category: "ownership",
        kind: "unclear",
        details: unstatedText(),
      };
    case "extension_option":
      return {
        category: "extension_option",
        holder: unstatedText(),
        extension: unstatedText(),
        notice: unstatedText(),
        fee: unstatedText(),
      };
    case "termination":
      return {
        category: "termination",
        triggers: unstatedText(),
        notice: unstatedText(),
        post_termination: unstatedText(),
      };
  }
}

function validateTextDim(dim: TextDim, field: string, issues: ValidationIssue[]): void {
  if (!VALID_DIM_STATES.has(dim.state)) {
    issues.push({ field, message: "Invalid dimension state." });
    return;
  }
  if (dim.state === "stated") {
    if (dim.value === null || dim.value.trim().length === 0) {
      issues.push({ field, message: "Value is required when state is 'stated'." });
    }
  } else if (dim.value !== null) {
    issues.push({ field, message: "Value must be empty when state is not 'stated'." });
  }
}

function validateListDim(
  state: DimState,
  values: readonly string[],
  allowed: ReadonlySet<string>,
  field: string,
  issues: ValidationIssue[],
): void {
  if (!VALID_DIM_STATES.has(state)) {
    issues.push({ field, message: "Invalid dimension state." });
    return;
  }
  if (state === "stated") {
    if (values.length === 0) {
      issues.push({ field, message: "Select at least one value when state is 'stated'." });
    }
  } else if (values.length > 0) {
    issues.push({ field, message: "Values must be empty when state is not 'stated'." });
  }

  const seen = new Set<string>();
  for (const item of values) {
    if (!allowed.has(item)) {
      issues.push({ field, message: `Unsupported value: ${item}.` });
      continue;
    }
    if (seen.has(item)) {
      issues.push({ field, message: `Duplicate value: ${item}.` });
      continue;
    }
    seen.add(item);
  }
}

function validateScope(scope: Scope, fieldPrefix: string, issues: ValidationIssue[]): void {
  validateListDim(
    scope.usage_types.state,
    scope.usage_types.values,
    VALID_USAGE_TYPES,
    `${fieldPrefix}.usage_types`,
    issues,
  );
  validateListDim(
    scope.channels.state,
    scope.channels.values,
    VALID_CHANNELS,
    `${fieldPrefix}.channels`,
    issues,
  );
}

function validateTerritory(dim: TerritoryDim, field: string, issues: ValidationIssue[]): void {
  if (!VALID_DIM_STATES.has(dim.state)) {
    issues.push({ field, message: "Invalid dimension state." });
    return;
  }
  if (dim.state !== "stated") {
    if (dim.mode !== null || dim.codes.length > 0) {
      issues.push({ field, message: "Mode and codes must be empty when state is not 'stated'." });
    }
    return;
  }

  if (dim.mode !== "include" && dim.mode !== "worldwide_except") {
    issues.push({ field, message: "Territory mode is required when state is 'stated'." });
  } else if (dim.mode === "include" && dim.codes.length === 0) {
    issues.push({ field, message: "Include mode requires at least one country code." });
  }

  const seen = new Set<string>();
  for (const rawCode of dim.codes) {
    const normalized = rawCode.trim().toUpperCase();
    if (!TERRITORY_CODE_FORMAT_RE.test(normalized) || rawCode !== rawCode.trim()) {
      issues.push({
        field,
        message: `Territory code must be a two-letter ISO code: ${rawCode}.`,
      });
      continue;
    }
    if (seen.has(normalized)) {
      issues.push({ field, message: `Duplicate territory code: ${normalized}.` });
      continue;
    }
    seen.add(normalized);
  }
}

function validateStartSpec(spec: StartSpec, field: string, issues: ValidationIssue[]): void {
  if (!isNonNegInt(spec.months) || !isNonNegInt(spec.days)) {
    issues.push({ field, message: "Months and days must be non-negative integers." });
    return;
  }
  if (spec.kind === "fixed") {
    if (spec.on_date === null || !isValidIsoDate(spec.on_date)) {
      issues.push({ field, message: "A valid YYYY-MM-DD date is required for a fixed start." });
    }
    if (spec.anchor !== null || spec.months !== 0 || spec.days !== 0) {
      issues.push({
        field,
        message: "Anchor, months, and days must not be set for a fixed start.",
      });
    }
  } else if (spec.kind === "anchor") {
    if (spec.anchor === null || !VALID_ANCHORS.has(spec.anchor)) {
      issues.push({ field, message: "A valid anchor event is required for an anchored start." });
    }
    if (spec.on_date !== null) {
      issues.push({ field, message: "Fixed date must be empty for an anchored start." });
    }
  } else if (spec.kind === "unstated" || spec.kind === "unclear") {
    if (spec.on_date !== null || spec.anchor !== null || spec.months !== 0 || spec.days !== 0) {
      issues.push({
        field,
        message: `Date, anchor, months, and days must be empty when start is '${spec.kind}'.`,
      });
    }
  } else {
    issues.push({ field, message: "Invalid start specification kind." });
  }
}

function validateEndSpec(spec: EndSpec, field: string, issues: ValidationIssue[]): void {
  if (!isNonNegInt(spec.months) || !isNonNegInt(spec.days)) {
    issues.push({ field, message: "Months and days must be non-negative integers." });
    return;
  }
  if (spec.kind === "fixed") {
    if (spec.on_date === null || !isValidIsoDate(spec.on_date)) {
      issues.push({ field, message: "A valid YYYY-MM-DD date is required for a fixed end." });
    }
    if (spec.anchor !== null || spec.months !== 0 || spec.days !== 0) {
      issues.push({
        field,
        message: "Anchor, months, and days must not be set for a fixed end.",
      });
    }
  } else if (spec.kind === "duration") {
    if (spec.anchor === null || !VALID_END_ANCHORS.has(spec.anchor)) {
      issues.push({ field, message: "A valid anchor is required for a duration end." });
    }
    if (spec.on_date !== null) {
      issues.push({ field, message: "Fixed date must be empty for a duration end." });
    }
    if (spec.months === 0 && spec.days === 0) {
      issues.push({ field, message: "Duration must be positive (months > 0 or days > 0)." });
    }
  } else if (spec.kind === "perpetual" || spec.kind === "unstated" || spec.kind === "unclear") {
    if (spec.on_date !== null || spec.anchor !== null || spec.months !== 0 || spec.days !== 0) {
      issues.push({
        field,
        message: `Date, anchor, months, and days must be empty when end is '${spec.kind}'.`,
      });
    }
  } else {
    issues.push({ field, message: "Invalid end specification kind." });
  }
}

/** Validate a discriminated ``Term`` payload against backend ``rights_engine/types.py`` rules. */
export function validateTermPayload(term: Term): ValidationIssue[] {
  const issues: ValidationIssue[] = [];

  switch (term.category) {
    case "usage":
      if (term.effect !== "grant" && term.effect !== "prohibition") {
        issues.push({ field: "effect", message: "Usage effect must be 'grant' or 'prohibition'." });
      }
      validateScope(term.scope, "scope", issues);
      validateTerritory(term.territory, "territory", issues);
      validateStartSpec(term.start, "start", issues);
      validateEndSpec(term.end, "end", issues);
      term.preconditions.forEach((item, index) => {
        if (!VALID_PRECONDITION_KINDS.has(item.kind)) {
          issues.push({
            field: `preconditions[${index}].kind`,
            message: "Invalid precondition kind.",
          });
        }
        if (item.description.trim().length === 0) {
          issues.push({
            field: `preconditions[${index}].description`,
            message: "Precondition description must not be blank.",
          });
        }
      });
      term.obligations.forEach((item, index) => {
        if (item.trim().length === 0) {
          issues.push({
            field: `obligations[${index}]`,
            message: "Obligation text must not be blank.",
          });
        }
      });
      break;
    case "editing":
      if (term.effect !== "allow" && term.effect !== "prohibit") {
        issues.push({
          field: "effect",
          message: "Editing effect must be 'allow' or 'prohibit'.",
        });
      }
      validateListDim(term.edits.state, term.edits.values, VALID_EDIT_TYPES, "edits", issues);
      validateScope(term.scope, "scope", issues);
      break;
    case "approval":
      validateScope(term.scope, "scope", issues);
      validateTextDim(term.approver, "approver", issues);
      validateTextDim(term.method, "method", issues);
      break;
    case "exclusivity":
      if (
        term.restricted_party !== "creator" &&
        term.restricted_party !== "brand" &&
        term.restricted_party !== "unclear"
      ) {
        issues.push({
          field: "restricted_party",
          message: "Restricted party must be 'creator', 'brand', or 'unclear'.",
        });
      }
      validateTextDim(term.competitor_categories, "competitor_categories", issues);
      validateTerritory(term.territory, "territory", issues);
      validateStartSpec(term.start, "start", issues);
      validateEndSpec(term.end, "end", issues);
      break;
    case "ownership":
      if (
        term.kind !== "creator_retains" &&
        term.kind !== "assigned_to_brand" &&
        term.kind !== "joint" &&
        term.kind !== "unclear"
      ) {
        issues.push({ field: "kind", message: "Invalid ownership kind." });
      }
      validateTextDim(term.details, "details", issues);
      break;
    case "extension_option":
      validateTextDim(term.holder, "holder", issues);
      validateTextDim(term.extension, "extension", issues);
      validateTextDim(term.notice, "notice", issues);
      validateTextDim(term.fee, "fee", issues);
      break;
    case "termination":
      validateTextDim(term.triggers, "triggers", issues);
      validateTextDim(term.notice, "notice", issues);
      validateTextDim(term.post_termination, "post_termination", issues);
      break;
  }

  return issues;
}

/** Validate a client-supplied evidence input before sending it for server verification. */
export function validateEvidenceInput(input: DraftEvidenceInput): ValidationIssue[] {
  const issues: ValidationIssue[] = [];
  if (input.document_id.trim().length === 0) {
    issues.push({ field: "document_id", message: "Document ID is required." });
  }
  if (!isValidPageNo(input.page_no)) {
    issues.push({ field: "page_no", message: "Page number must be an integer >= 1." });
  }

  const trimmedQuote = input.quote.trim();
  if (trimmedQuote.length === 0) {
    issues.push({ field: "quote", message: "Quote must not be blank." });
  } else if (trimmedQuote.length > MAX_QUOTE_LENGTH) {
    issues.push({
      field: "quote",
      message: `Quote must be at most ${MAX_QUOTE_LENGTH} characters.`,
    });
  }

  if (
    input.geometry_version !== null &&
    (input.geometry_version.trim().length === 0 ||
      !isSupportedGeometryVersion(input.geometry_version.trim()))
  ) {
    issues.push({
      field: "geometry_version",
      message: "Geometry version must be supported or null.",
    });
  }

  for (const [regionIdx, region] of input.regions.entries()) {
    if (!isValidPageNo(region.page)) {
      issues.push({
        field: `regions[${regionIdx}].page`,
        message: "Region page must be an integer >= 1.",
      });
    }
    if (region.rects.length === 0) {
      issues.push({
        field: `regions[${regionIdx}].rects`,
        message: "Region must contain at least one rectangle.",
      });
    }
    for (const [rectIdx, rect] of region.rects.entries()) {
      if (!isValidNormalizedRect(rect)) {
        issues.push({
          field: `regions[${regionIdx}].rects[${rectIdx}]`,
          message: "Rectangle coordinates must be finite and satisfy 0 <= x0 < x1 <= 1, 0 <= y0 < y1 <= 1.",
        });
      }
    }
  }

  return issues;
}

function readTermEffect(summary: RelationEndpointSummary): string | null {
  const effect = summary.payload.effect;
  if (summary.category === "usage" && (effect === "grant" || effect === "prohibition")) {
    return effect;
  }
  if (summary.category === "editing" && (effect === "allow" || effect === "prohibit")) {
    return effect;
  }
  return null;
}

/** Validate a draft relation against backend self-loop, ``effective_from``, and ``exception_to`` rules. */
export function validateRelationInput(
  input: RelationInput,
  termsByKey: ReadonlyMap<string, RelationEndpointSummary>,
): ValidationIssue[] {
  const issues: ValidationIssue[] = [];
  const fromKey = input.from_term_key.trim();
  const toKey = input.to_term_key.trim();

  if (!fromKey || fromKey.length > MAX_TERM_KEY_LENGTH) {
    issues.push({
      field: "from_term_key",
      message: `Source term key must be between 1 and ${MAX_TERM_KEY_LENGTH} characters.`,
    });
  }
  if (!toKey || toKey.length > MAX_TERM_KEY_LENGTH) {
    issues.push({
      field: "to_term_key",
      message: `Target term key must be between 1 and ${MAX_TERM_KEY_LENGTH} characters.`,
    });
  }
  if (!VALID_RELATIONS.has(input.relation)) {
    issues.push({ field: "relation", message: "Unsupported relation kind." });
    return issues;
  }
  if (fromKey && toKey && fromKey === toKey) {
    issues.push({
      field: "to_term_key",
      message: "A relation cannot reference the same term on both sides.",
    });
  }

  if (input.effective_from !== null) {
    if (input.relation !== "replaces") {
      issues.push({
        field: "effective_from",
        message: "effective_from is only permitted on 'replaces' relations.",
      });
    } else if (!isValidIsoDate(input.effective_from)) {
      issues.push({
        field: "effective_from",
        message: "effective_from must be a valid YYYY-MM-DD date.",
      });
    }
  }

  if (fromKey && toKey && fromKey !== toKey) {
    const fromTerm = termsByKey.get(fromKey);
    const toTerm = termsByKey.get(toKey);
    if (!fromTerm) {
      issues.push({ field: "from_term_key", message: "Source term does not exist in this agreement." });
    }
    if (!toTerm) {
      issues.push({ field: "to_term_key", message: "Target term does not exist in this agreement." });
    }
    if (input.relation === "exception_to" && fromTerm && toTerm) {
      if (fromTerm.category !== toTerm.category) {
        issues.push({
          field: "relation",
          message: "exception_to relation must link terms in the same category.",
        });
      } else {
        const fromEffect = readTermEffect(fromTerm);
        const toEffect = readTermEffect(toTerm);
        if (fromEffect === null || toEffect === null || fromEffect === toEffect) {
          issues.push({
            field: "relation",
            message: "exception_to relation must link terms with opposite effects.",
          });
        }
      }
    }
  }

  return issues;
}

/**
 * Bridge a backend ``DraftEvidenceResponse`` into T15 ``PdfViewer``'s ``EvidenceHighlightInput``.
 *
 * Sets ``quoteMatchedToWords`` to true ONLY when the server returned BOTH
 * ``location_quality === "exact"`` AND ``quote_verified === true``. For ``page_only``
 * or unverified evidence, passes ``regions: []`` so no rectangle is ever invented.
 */
export function mapEvidenceToHighlight(ev: DraftEvidenceLike): EvidenceHighlightInput {
  const isVerifiedExact = ev.location_quality === "exact" && ev.quote_verified === true;
  return {
    pageNo: ev.page_no,
    quote: ev.quote,
    quoteVerified: ev.quote_verified,
    geometryVersion: ev.geometry_version ?? null,
    regions: isVerifiedExact && Array.isArray(ev.regions) ? ev.regions : [],
    quoteMatchedToWords: isVerifiedExact,
  };
}
