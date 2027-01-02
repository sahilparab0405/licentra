/**
 * Same-origin authenticated client for agreements and T16 draft rights endpoints.
 *
 * Conventions (matching web/src/api/auth.ts and web/src/api/documents.ts):
 * - credentials: "same-origin", cache: "no-store", explicit AbortSignal.
 * - Mutations send X-CSRF-Token via readCsrfCookie() with session fallback.
 * - Request bodies are constructed explicitly and never include org_id,
 *   quote_verified, or location_quality.
 * - No automatic retry/overwrite on 409 row_version_conflict.
 */

import { CSRF_HEADER_NAME, readCsrfCookie } from "./auth";
import type { EvidenceRegion, LocationQuality } from "../lib/pdfGeometry";
import {
  ALL_TERM_CATEGORIES,
  type CategoryReviewState,
  type DraftCreateReviewStatus,
  type DraftEvidenceInput,
  type DraftReviewStatus,
  type RelationKind,
  type Term,
  type TermCategory,
} from "../lib/rightsTerms";

export interface AgreementResponse {
  id: string;
  org_id: string;
  brand_id: string;
  creator_id: string;
  campaign_id: string | null;
  title: string;
  signed_on: string | null;
  timezone: string;
  status: "draft" | "active" | "amended" | "terminated" | "expired";
  created_at: string;
  updated_at: string;
  created_by: string | null;
}

export interface DraftEvidenceResponse {
  id: string;
  draft_term_id: string;
  document_id: string;
  page_no: number;
  block_ids: string[];
  quote: string;
  quote_verified: boolean;
  regions: EvidenceRegion[];
  location_quality: LocationQuality;
  geometry_version: string | null;
  created_at: string;
  created_by: string | null;
}

export interface DraftTermResponse {
  id: string;
  org_id: string;
  agreement_id: string;
  document_id: string;
  run_id: string | null;
  term_key: string;
  category: TermCategory;
  schema_version: string;
  payload: Record<string, unknown>;
  review_status: DraftReviewStatus;
  flags: unknown[];
  reviewed_by: string | null;
  row_version: number;
  evidence: DraftEvidenceResponse[];
  created_at: string;
  updated_at: string;
  created_by: string | null;
}

export interface DraftTermListResponse {
  items: DraftTermResponse[];
}

export interface DraftRelationResponse {
  id: string;
  org_id: string;
  agreement_id: string;
  from_term_key: string;
  to_term_key: string;
  relation: RelationKind;
  effective_from: string | null;
  created_at: string;
  created_by: string | null;
}

export interface DraftRelationListResponse {
  items: DraftRelationResponse[];
}

export interface CategoryReviewResponse {
  id: string;
  org_id: string;
  agreement_id: string;
  category: TermCategory;
  state: CategoryReviewState;
  note: string | null;
  reviewed_by: string | null;
  created_at: string;
  updated_at: string;
  created_by: string | null;
}

export interface CategoryReviewListResponse {
  items: CategoryReviewResponse[];
}

export interface DraftTermCreateBody {
  document_id: string;
  term_key: string;
  category: TermCategory;
  payload: Term;
  review_status?: DraftCreateReviewStatus;
  evidence: DraftEvidenceInput[];
}

export interface DraftTermUpdateBody {
  row_version: number;
  category?: TermCategory;
  payload?: Term;
  review_status?: DraftReviewStatus;
  evidence?: DraftEvidenceInput[];
}

export interface DraftRelationCreateBody {
  from_term_key: string;
  to_term_key: string;
  relation: RelationKind;
  effective_from: string | null;
}

export interface CategoryReviewUpsertBody {
  state: CategoryReviewState;
  note: string | null;
}

export interface PublishGateError {
  readonly code: string;
  readonly message: string;
  readonly category?: string;
  readonly term_key?: string;
}

export interface PublishRightsBody {
  terminated_effective_on?: string | null;
  expected_term_versions?: Record<string, number> | null;
}

export interface TermEvidenceResponse {
  id: string;
  term_id: string;
  document_id: string;
  page_no: number;
  block_ids: string[];
  quote: string;
  quote_verified: boolean;
  regions: EvidenceRegion[];
  location_quality: LocationQuality;
  geometry_version: string | null;
  created_at: string;
  created_by: string | null;
}

export interface PublishedTermResponse {
  id: string;
  rights_version_id: string;
  term_key: string;
  category: TermCategory;
  schema_version: string;
  payload: Record<string, unknown>;
  payload_hash: string;
  source_document_id: string;
  evidence: TermEvidenceResponse[];
  created_at: string;
  created_by: string | null;
}

export interface TermRelationResponse {
  id: string;
  rights_version_id: string;
  from_term_id: string;
  to_term_id: string;
  relation: RelationKind;
  effective_from: string | null;
  created_at: string;
  created_by: string | null;
}

export interface RightsVersionResponse {
  id: string;
  org_id: string;
  agreement_id: string;
  version_no: number;
  category_states: Record<TermCategory, CategoryReviewState>;
  reviewed_document_ids: string[];
  terminated_effective_on: string | null;
  published_by: string | null;
  published_at: string;
  created_at: string;
  created_by: string | null;
  terms: PublishedTermResponse[];
  relations: TermRelationResponse[];
}

export interface RightsVersionListResponse {
  items: RightsVersionResponse[];
}

export interface PublishedRightItemResponse {
  id: string;
  rights_version_id: string;
  agreement_id: string;
  version_no: number;
  term_key: string;
  category: TermCategory;
  category_state: CategoryReviewState;
  payload: Record<string, unknown>;
  payload_hash: string;
  schema_version: string;
  source_document_id: string;
  terminated_effective_on: string | null;
  published_at: string;
  evidence: TermEvidenceResponse[];
  created_at: string;
}

export interface PublishedRightsListResponse {
  items: PublishedRightItemResponse[];
  next_cursor: string | null;
}

export interface ListPublishedRightsOptions {
  agreementId?: string | null;
  category?: TermCategory | null;
  cursor?: string | null;
  limit?: number;
}

export interface MutationOptions {
  csrfTokenFallback?: string | null;
  signal?: AbortSignal;
}

export type RightsResult<T> =
  | { kind: "ok"; data: T }
  | { kind: "unauthenticated" }
  | { kind: "unavailable" }
  | { kind: "error"; status: number; code: string; message: string; errors?: PublishGateError[] };

const AGREEMENTS_BASE = "/api/v1/agreements";
const DRAFT_TERMS_BASE = "/api/v1/draft-terms";
const RELATIONS_BASE = "/api/v1/relations";
const RIGHTS_BASE = "/api/v1/rights";

const VALID_TERM_CATEGORIES: ReadonlySet<string> = new Set<TermCategory>(ALL_TERM_CATEGORIES);
const VALID_AGREEMENT_STATUSES: ReadonlySet<string> = new Set<AgreementResponse["status"]>([
  "draft",
  "active",
  "amended",
  "terminated",
  "expired",
]);
const VALID_REVIEW_STATUSES: ReadonlySet<string> = new Set<DraftReviewStatus>([
  "proposed",
  "confirmed",
  "edited",
  "rejected",
]);
const VALID_LOCATION_QUALITIES: ReadonlySet<string> = new Set<LocationQuality>([
  "exact",
  "page_only",
]);
const VALID_RELATION_KINDS: ReadonlySet<string> = new Set<RelationKind>([
  "replaces",
  "exception_to",
  "contradicts",
]);
const VALID_CATEGORY_STATES: ReadonlySet<string> = new Set<CategoryReviewState>([
  "present",
  "confirmed_absent",
  "unclear",
]);

interface ProblemPayload {
  code?: unknown;
  title?: unknown;
  errors?: unknown;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isJsonContentType(contentType: string | null): boolean {
  if (!contentType) {
    return false;
  }
  const lower = contentType.toLowerCase();
  return lower.includes("application/problem+json") || lower.includes("application/json");
}

function isValidId(raw: string): boolean {
  return raw.trim().length > 0;
}

function invalidIdResult<T>(code: string, message: string): RightsResult<T> {
  return { kind: "error", status: 400, code, message };
}

function isRegion(value: unknown): value is EvidenceRegion {
  if (!isRecord(value)) {
    return false;
  }
  if (typeof value.page !== "number" || !Number.isInteger(value.page) || value.page < 1) {
    return false;
  }
  if (!Array.isArray(value.rects)) {
    return false;
  }
  return value.rects.every((rect) => {
    if (!isRecord(rect)) {
      return false;
    }
    return (
      typeof rect.x0 === "number" &&
      Number.isFinite(rect.x0) &&
      typeof rect.y0 === "number" &&
      Number.isFinite(rect.y0) &&
      typeof rect.x1 === "number" &&
      Number.isFinite(rect.x1) &&
      typeof rect.y1 === "number" &&
      Number.isFinite(rect.y1)
    );
  });
}

function isAgreementResponse(value: unknown): value is AgreementResponse {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.org_id === "string" &&
    typeof value.brand_id === "string" &&
    typeof value.creator_id === "string" &&
    isNullableString(value.campaign_id) &&
    typeof value.title === "string" &&
    isNullableString(value.signed_on) &&
    typeof value.timezone === "string" &&
    typeof value.status === "string" &&
    VALID_AGREEMENT_STATUSES.has(value.status) &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string" &&
    isNullableString(value.created_by)
  );
}

function isDraftEvidenceResponse(value: unknown): value is DraftEvidenceResponse {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.draft_term_id === "string" &&
    typeof value.document_id === "string" &&
    typeof value.page_no === "number" &&
    Number.isInteger(value.page_no) &&
    value.page_no >= 1 &&
    Array.isArray(value.block_ids) &&
    value.block_ids.every((item) => typeof item === "string") &&
    typeof value.quote === "string" &&
    typeof value.quote_verified === "boolean" &&
    Array.isArray(value.regions) &&
    value.regions.every(isRegion) &&
    typeof value.location_quality === "string" &&
    VALID_LOCATION_QUALITIES.has(value.location_quality) &&
    isNullableString(value.geometry_version) &&
    typeof value.created_at === "string" &&
    isNullableString(value.created_by)
  );
}

function isDraftTermResponse(value: unknown): value is DraftTermResponse {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.org_id === "string" &&
    typeof value.agreement_id === "string" &&
    typeof value.document_id === "string" &&
    isNullableString(value.run_id) &&
    typeof value.term_key === "string" &&
    typeof value.category === "string" &&
    VALID_TERM_CATEGORIES.has(value.category) &&
    typeof value.schema_version === "string" &&
    isRecord(value.payload) &&
    typeof value.review_status === "string" &&
    VALID_REVIEW_STATUSES.has(value.review_status) &&
    Array.isArray(value.flags) &&
    isNullableString(value.reviewed_by) &&
    typeof value.row_version === "number" &&
    Number.isInteger(value.row_version) &&
    value.row_version >= 1 &&
    Array.isArray(value.evidence) &&
    value.evidence.every(isDraftEvidenceResponse) &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string" &&
    isNullableString(value.created_by)
  );
}

function isDraftRelationResponse(value: unknown): value is DraftRelationResponse {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.org_id === "string" &&
    typeof value.agreement_id === "string" &&
    typeof value.from_term_key === "string" &&
    typeof value.to_term_key === "string" &&
    typeof value.relation === "string" &&
    VALID_RELATION_KINDS.has(value.relation) &&
    isNullableString(value.effective_from) &&
    typeof value.created_at === "string" &&
    isNullableString(value.created_by)
  );
}

function isCategoryReviewResponse(value: unknown): value is CategoryReviewResponse {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.org_id === "string" &&
    typeof value.agreement_id === "string" &&
    typeof value.category === "string" &&
    VALID_TERM_CATEGORIES.has(value.category) &&
    typeof value.state === "string" &&
    VALID_CATEGORY_STATES.has(value.state) &&
    isNullableString(value.note) &&
    isNullableString(value.reviewed_by) &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string" &&
    isNullableString(value.created_by)
  );
}

function isTermEvidenceResponse(value: unknown): value is TermEvidenceResponse {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.term_id === "string" &&
    typeof value.document_id === "string" &&
    typeof value.page_no === "number" &&
    Number.isInteger(value.page_no) &&
    value.page_no >= 1 &&
    Array.isArray(value.block_ids) &&
    value.block_ids.every((item) => typeof item === "string") &&
    typeof value.quote === "string" &&
    typeof value.quote_verified === "boolean" &&
    Array.isArray(value.regions) &&
    value.regions.every(isRegion) &&
    typeof value.location_quality === "string" &&
    VALID_LOCATION_QUALITIES.has(value.location_quality) &&
    isNullableString(value.geometry_version) &&
    typeof value.created_at === "string" &&
    isNullableString(value.created_by)
  );
}

function isPublishedTermResponse(value: unknown): value is PublishedTermResponse {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.rights_version_id === "string" &&
    typeof value.term_key === "string" &&
    typeof value.category === "string" &&
    VALID_TERM_CATEGORIES.has(value.category) &&
    typeof value.schema_version === "string" &&
    isRecord(value.payload) &&
    typeof value.payload_hash === "string" &&
    typeof value.source_document_id === "string" &&
    Array.isArray(value.evidence) &&
    value.evidence.every(isTermEvidenceResponse) &&
    typeof value.created_at === "string" &&
    isNullableString(value.created_by)
  );
}

function isTermRelationResponse(value: unknown): value is TermRelationResponse {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.rights_version_id === "string" &&
    typeof value.from_term_id === "string" &&
    typeof value.to_term_id === "string" &&
    typeof value.relation === "string" &&
    VALID_RELATION_KINDS.has(value.relation) &&
    isNullableString(value.effective_from) &&
    typeof value.created_at === "string" &&
    isNullableString(value.created_by)
  );
}

function isCategoryStatesMap(value: unknown): value is Record<TermCategory, CategoryReviewState> {
  if (!isRecord(value)) {
    return false;
  }
  return ALL_TERM_CATEGORIES.every((cat) => {
    const state = value[cat];
    return typeof state === "string" && VALID_CATEGORY_STATES.has(state);
  });
}

function isRightsVersionResponse(value: unknown): value is RightsVersionResponse {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.org_id === "string" &&
    typeof value.agreement_id === "string" &&
    typeof value.version_no === "number" &&
    Number.isInteger(value.version_no) &&
    value.version_no >= 1 &&
    isCategoryStatesMap(value.category_states) &&
    Array.isArray(value.reviewed_document_ids) &&
    value.reviewed_document_ids.every((item) => typeof item === "string") &&
    isNullableString(value.terminated_effective_on) &&
    isNullableString(value.published_by) &&
    typeof value.published_at === "string" &&
    typeof value.created_at === "string" &&
    isNullableString(value.created_by) &&
    Array.isArray(value.terms) &&
    value.terms.every(isPublishedTermResponse) &&
    Array.isArray(value.relations) &&
    value.relations.every(isTermRelationResponse)
  );
}

function isPublishedRightItemResponse(value: unknown): value is PublishedRightItemResponse {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.rights_version_id === "string" &&
    typeof value.agreement_id === "string" &&
    typeof value.version_no === "number" &&
    Number.isInteger(value.version_no) &&
    value.version_no >= 1 &&
    typeof value.term_key === "string" &&
    typeof value.category === "string" &&
    VALID_TERM_CATEGORIES.has(value.category) &&
    typeof value.category_state === "string" &&
    VALID_CATEGORY_STATES.has(value.category_state) &&
    isRecord(value.payload) &&
    typeof value.payload_hash === "string" &&
    typeof value.schema_version === "string" &&
    typeof value.source_document_id === "string" &&
    isNullableString(value.terminated_effective_on) &&
    typeof value.published_at === "string" &&
    Array.isArray(value.evidence) &&
    value.evidence.every(isTermEvidenceResponse) &&
    typeof value.created_at === "string"
  );
}

function parsePublishGateErrors(raw: unknown): PublishGateError[] | undefined {
  if (!Array.isArray(raw)) {
    return undefined;
  }
  const parsed: PublishGateError[] = [];
  for (const item of raw) {
    if (!isRecord(item) || typeof item.code !== "string" || typeof item.message !== "string") {
      continue;
    }
    const entry: { code: string; message: string; category?: string; term_key?: string } = {
      code: item.code,
      message: item.message,
    };
    if (typeof item.category === "string") {
      entry.category = item.category;
    }
    if (typeof item.term_key === "string") {
      entry.term_key = item.term_key;
    }
    parsed.push(entry);
  }
  return parsed.length > 0 ? parsed : undefined;
}

function messageForProblemCode(code: string, status: number): string {
  switch (code) {
    case "agreement_not_found":
      return "Agreement not found or you do not have access to it.";
    case "document_not_found":
      return "Document not found in this agreement.";
    case "draft_term_not_found":
      return "Draft term not found or you do not have access to it.";
    case "draft_relation_not_found":
      return "Relation not found or you do not have access to it.";
    case "duplicate_term_key":
      return "A draft term with this term key already exists for this agreement.";
    case "duplicate_relation":
      return "This relation already exists for this agreement.";
    case "row_version_conflict":
      return "Draft data was modified elsewhere. Reload the latest version before retrying.";
    case "duplicate_version":
      return "A rights version with this version number already exists. Reload version history before retrying.";
    case "publish_validation_failed":
      return "This agreement is not ready to publish. Resolve all listed publication gate checks.";
    case "corrupt_rights_version":
      return "A published rights version has invalid or missing category state data.";
    case "category_mismatch":
      return "The term category must match the payload category.";
    case "self_loop_relation":
      return "A relation cannot reference the same term on both sides.";
    case "invalid_effective_from":
      return "effective_from is only allowed on replaces relations.";
    case "invalid_relation_endpoints":
      return "exception_to relations must link same-category terms with opposite effects.";
    case "origin_not_allowed":
    case "csrf_invalid":
      return "Security check failed. Please refresh the page and try again.";
    case "database_unavailable":
      return "The database is temporarily unavailable. Please try again shortly.";
    case "rate_limited":
      return "Too many requests. Please wait a moment and try again.";
    case "validation_error":
      return "One or more submitted fields are invalid. Please review and try again.";
    default:
      if (status === 403) {
        return "You do not have permission to perform this action.";
      }
      if (status === 404) {
        return "Requested resource was not found.";
      }
      if (status === 409) {
        return "The request conflicted with the current server state.";
      }
      if (status === 422) {
        return "One or more submitted fields are invalid. Please review and try again.";
      }
      return "Unable to complete your request right now. Please try again.";
  }
}

async function parseErrorResponse<T>(response: Response): Promise<RightsResult<T>> {
  const jsonResponse = isJsonContentType(response.headers.get("content-type"));

  // HTML 502/503 responses (e.g., Render cold-start wake page or gateway errors) map to unavailable.
  if (response.status === 502 || (response.status === 503 && !jsonResponse)) {
    return { kind: "unavailable" };
  }

  let code = "";
  let gateErrors: PublishGateError[] | undefined;
  if (jsonResponse) {
    try {
      const payload = (await response.json()) as ProblemPayload;
      if (typeof payload.code === "string") {
        code = payload.code;
      }
      gateErrors = parsePublishGateErrors(payload.errors);
    } catch {
      if (response.status === 503) {
        return { kind: "unavailable" };
      }
    }
  }

  if (response.status === 503 && !code) {
    return { kind: "unavailable" };
  }

  if (response.status === 401) {
    return { kind: "unauthenticated" };
  }

  const resolvedCode = code || `http_${response.status}`;
  return {
    kind: "error",
    status: response.status,
    code: resolvedCode,
    message: messageForProblemCode(resolvedCode, response.status),
    ...(gateErrors ? { errors: gateErrors } : {}),
  };
}

function buildMutationHeaders(options: MutationOptions, includeJsonContentType: boolean): Headers {
  const headers = new Headers({ Accept: "application/json" });
  if (includeJsonContentType) {
    headers.set("content-type", "application/json");
  }
  const csrfToken = readCsrfCookie() ?? (options.csrfTokenFallback?.trim() || null);
  if (csrfToken) {
    headers.set(CSRF_HEADER_NAME, csrfToken);
  }
  return headers;
}

/** Explicitly copy allowed client evidence fields; never forward verification flags. */
function serializeEvidenceInput(item: DraftEvidenceInput): DraftEvidenceInput {
  return {
    document_id: item.document_id,
    page_no: item.page_no,
    block_ids: [...item.block_ids],
    quote: item.quote,
    regions: item.regions.map((region) => ({
      page: region.page,
      rects: region.rects.map((rect) => ({
        x0: rect.x0,
        y0: rect.y0,
        x1: rect.x1,
        y1: rect.y1,
      })),
    })),
    geometry_version: item.geometry_version,
  };
}

async function requestJson<T>(
  url: string,
  init: RequestInit,
  validator: (value: unknown) => value is T,
  invalidMessage: string,
): Promise<RightsResult<T>> {
  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    return { kind: "unavailable" };
  }

  if (!response.ok) {
    return parseErrorResponse(response);
  }

  if (!isJsonContentType(response.headers.get("content-type"))) {
    return { kind: "unavailable" };
  }

  try {
    const payload: unknown = await response.json();
    if (!validator(payload)) {
      return {
        kind: "error",
        status: response.status,
        code: "invalid_response",
        message: invalidMessage,
      };
    }
    return { kind: "ok", data: payload };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    return {
      kind: "error",
      status: response.status,
      code: "invalid_response",
      message: invalidMessage,
    };
  }
}

export async function getAgreement(
  agreementId: string,
  signal?: AbortSignal,
): Promise<RightsResult<AgreementResponse>> {
  if (!isValidId(agreementId)) {
    return invalidIdResult("invalid_agreement_id", "Invalid agreement identifier.");
  }
  return requestJson(
    `${AGREEMENTS_BASE}/${encodeURIComponent(agreementId.trim())}`,
    { method: "GET", headers: { Accept: "application/json" }, signal },
    isAgreementResponse,
    "Received invalid agreement details.",
  );
}

export async function listDraftTerms(
  agreementId: string,
  signal?: AbortSignal,
): Promise<RightsResult<DraftTermListResponse>> {
  if (!isValidId(agreementId)) {
    return invalidIdResult("invalid_agreement_id", "Invalid agreement identifier.");
  }
  return requestJson(
    `${AGREEMENTS_BASE}/${encodeURIComponent(agreementId.trim())}/draft-terms`,
    { method: "GET", headers: { Accept: "application/json" }, signal },
    (value): value is DraftTermListResponse =>
      isRecord(value) && Array.isArray(value.items) && value.items.every(isDraftTermResponse),
    "Received invalid draft terms list.",
  );
}

export async function createDraftTerm(
  agreementId: string,
  body: DraftTermCreateBody,
  options: MutationOptions = {},
): Promise<RightsResult<DraftTermResponse>> {
  if (!isValidId(agreementId)) {
    return invalidIdResult("invalid_agreement_id", "Invalid agreement identifier.");
  }
  const serializedBody = {
    document_id: body.document_id,
    term_key: body.term_key,
    category: body.category,
    payload: body.payload,
    review_status: body.review_status ?? "proposed",
    evidence: body.evidence.map(serializeEvidenceInput),
  };
  return requestJson(
    `${AGREEMENTS_BASE}/${encodeURIComponent(agreementId.trim())}/draft-terms`,
    {
      method: "POST",
      headers: buildMutationHeaders(options, true),
      body: JSON.stringify(serializedBody),
      signal: options.signal,
    },
    isDraftTermResponse,
    "Received invalid created draft term.",
  );
}

export async function updateDraftTerm(
  draftTermId: string,
  body: DraftTermUpdateBody,
  options: MutationOptions = {},
): Promise<RightsResult<DraftTermResponse>> {
  if (!isValidId(draftTermId)) {
    return invalidIdResult("invalid_draft_term_id", "Invalid draft term identifier.");
  }
  const serializedBody: Record<string, unknown> = {
    row_version: body.row_version,
  };
  if (body.category !== undefined) {
    serializedBody.category = body.category;
  }
  if (body.payload !== undefined) {
    serializedBody.payload = body.payload;
  }
  if (body.review_status !== undefined) {
    serializedBody.review_status = body.review_status;
  }
  if (body.evidence !== undefined) {
    serializedBody.evidence = body.evidence.map(serializeEvidenceInput);
  }
  return requestJson(
    `${DRAFT_TERMS_BASE}/${encodeURIComponent(draftTermId.trim())}`,
    {
      method: "PATCH",
      headers: buildMutationHeaders(options, true),
      body: JSON.stringify(serializedBody),
      signal: options.signal,
    },
    isDraftTermResponse,
    "Received invalid updated draft term.",
  );
}

export async function listDraftRelations(
  agreementId: string,
  signal?: AbortSignal,
): Promise<RightsResult<DraftRelationListResponse>> {
  if (!isValidId(agreementId)) {
    return invalidIdResult("invalid_agreement_id", "Invalid agreement identifier.");
  }
  return requestJson(
    `${AGREEMENTS_BASE}/${encodeURIComponent(agreementId.trim())}/relations`,
    { method: "GET", headers: { Accept: "application/json" }, signal },
    (value): value is DraftRelationListResponse =>
      isRecord(value) && Array.isArray(value.items) && value.items.every(isDraftRelationResponse),
    "Received invalid relations list.",
  );
}

export async function createDraftRelation(
  agreementId: string,
  body: DraftRelationCreateBody,
  options: MutationOptions = {},
): Promise<RightsResult<DraftRelationResponse>> {
  if (!isValidId(agreementId)) {
    return invalidIdResult("invalid_agreement_id", "Invalid agreement identifier.");
  }
  const serializedBody = {
    from_term_key: body.from_term_key,
    to_term_key: body.to_term_key,
    relation: body.relation,
    effective_from: body.effective_from ?? null,
  };
  return requestJson(
    `${AGREEMENTS_BASE}/${encodeURIComponent(agreementId.trim())}/relations`,
    {
      method: "POST",
      headers: buildMutationHeaders(options, true),
      body: JSON.stringify(serializedBody),
      signal: options.signal,
    },
    isDraftRelationResponse,
    "Received invalid created relation.",
  );
}

export async function deleteDraftRelation(
  relationId: string,
  options: MutationOptions = {},
): Promise<RightsResult<null>> {
  if (!isValidId(relationId)) {
    return invalidIdResult("invalid_relation_id", "Invalid relation identifier.");
  }
  let response: Response;
  try {
    response = await fetch(`${RELATIONS_BASE}/${encodeURIComponent(relationId.trim())}`, {
      method: "DELETE",
      credentials: "same-origin",
      cache: "no-store",
      headers: buildMutationHeaders(options, false),
      signal: options.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    return { kind: "unavailable" };
  }

  if (response.status === 204 || response.ok) {
    return { kind: "ok", data: null };
  }

  return parseErrorResponse(response);
}

export async function listCategoryReviews(
  agreementId: string,
  signal?: AbortSignal,
): Promise<RightsResult<CategoryReviewListResponse>> {
  if (!isValidId(agreementId)) {
    return invalidIdResult("invalid_agreement_id", "Invalid agreement identifier.");
  }
  return requestJson(
    `${AGREEMENTS_BASE}/${encodeURIComponent(agreementId.trim())}/categories`,
    { method: "GET", headers: { Accept: "application/json" }, signal },
    (value): value is CategoryReviewListResponse =>
      isRecord(value) && Array.isArray(value.items) && value.items.every(isCategoryReviewResponse),
    "Received invalid category reviews list.",
  );
}

export async function upsertCategoryReview(
  agreementId: string,
  category: TermCategory,
  body: CategoryReviewUpsertBody,
  options: MutationOptions = {},
): Promise<RightsResult<CategoryReviewResponse>> {
  if (!isValidId(agreementId)) {
    return invalidIdResult("invalid_agreement_id", "Invalid agreement identifier.");
  }
  const serializedBody = {
    state: body.state,
    note: body.note ?? null,
  };
  return requestJson(
    `${AGREEMENTS_BASE}/${encodeURIComponent(agreementId.trim())}/categories/${encodeURIComponent(category)}`,
    {
      method: "PUT",
      headers: buildMutationHeaders(options, true),
      body: JSON.stringify(serializedBody),
      signal: options.signal,
    },
    isCategoryReviewResponse,
    "Received invalid category review response.",
  );
}

export async function publishRightsVersion(
  agreementId: string,
  body: PublishRightsBody,
  options: MutationOptions = {},
): Promise<RightsResult<RightsVersionResponse>> {
  if (!isValidId(agreementId)) {
    return invalidIdResult("invalid_agreement_id", "Invalid agreement identifier.");
  }
  const serializedBody: Record<string, unknown> = {
    terminated_effective_on: body.terminated_effective_on ?? null,
    expected_term_versions:
      body.expected_term_versions !== undefined && body.expected_term_versions !== null
        ? { ...body.expected_term_versions }
        : null,
  };
  return requestJson(
    `${AGREEMENTS_BASE}/${encodeURIComponent(agreementId.trim())}/publish`,
    {
      method: "POST",
      headers: buildMutationHeaders(options, true),
      body: JSON.stringify(serializedBody),
      signal: options.signal,
    },
    isRightsVersionResponse,
    "Received invalid published rights version response.",
  );
}

export async function listRightsVersions(
  agreementId: string,
  signal?: AbortSignal,
): Promise<RightsResult<RightsVersionListResponse>> {
  if (!isValidId(agreementId)) {
    return invalidIdResult("invalid_agreement_id", "Invalid agreement identifier.");
  }
  return requestJson(
    `${AGREEMENTS_BASE}/${encodeURIComponent(agreementId.trim())}/versions`,
    { method: "GET", headers: { Accept: "application/json" }, signal },
    (value): value is RightsVersionListResponse =>
      isRecord(value) && Array.isArray(value.items) && value.items.every(isRightsVersionResponse),
    "Received invalid rights versions list.",
  );
}

export async function listPublishedRights(
  options: ListPublishedRightsOptions = {},
  signal?: AbortSignal,
): Promise<RightsResult<PublishedRightsListResponse>> {
  const params = new URLSearchParams();
  const trimmedAgrId = options.agreementId?.trim() ?? "";
  if (trimmedAgrId) {
    params.set("agreement_id", trimmedAgrId);
  }
  if (options.category) {
    params.set("category", options.category);
  }
  if (options.cursor) {
    params.set("cursor", options.cursor);
  }
  if (options.limit !== undefined) {
    params.set("limit", String(options.limit));
  }
  const query = params.toString();
  const url = query ? `${RIGHTS_BASE}?${query}` : RIGHTS_BASE;
  return requestJson(
    url,
    { method: "GET", headers: { Accept: "application/json" }, signal },
    (value): value is PublishedRightsListResponse =>
      isRecord(value) &&
      Array.isArray(value.items) &&
      value.items.every(isPublishedRightItemResponse) &&
      isNullableString(value.next_cursor),
    "Received invalid published rights inventory.",
  );
}
