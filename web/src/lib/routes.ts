/**
 * Pure URL route parsing and building for T16/T17 UI (zero dependencies, no browser globals).
 */

import { ALL_TERM_CATEGORIES, type TermCategory } from "./rightsTerms";

export type AppRoute =
  | { readonly kind: "home" }
  | {
      readonly kind: "agreement_review";
      readonly agreementId: string;
      readonly documentId: string | null;
      readonly invalidDocumentId: boolean;
    }
  | {
      readonly kind: "rights_inventory";
      readonly agreementId: string | null;
      readonly invalidAgreementId: boolean;
      readonly category: TermCategory | null;
    }
  | { readonly kind: "not_found"; readonly pathname: string };

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const AGREEMENT_REVIEW_RE = /^\/agreements\/([^/]+)\/review$/;
const VALID_CATEGORIES: ReadonlySet<string> = new Set<TermCategory>(ALL_TERM_CATEGORIES);

/** Return true iff ``value`` matches canonical 8-4-4-4-12 UUID hexadecimal format. */
export function isUuid(value: string): boolean {
  return UUID_RE.test(value);
}

function safeDecodePathSegment(raw: string): string | null {
  try {
    return decodeURIComponent(raw);
  } catch {
    return null;
  }
}

/** Parse a pathname and optional query string into a typed ``AppRoute``. */
export function parseRoute(pathname: string, search = ""): AppRoute {
  if (pathname === "/") {
    return { kind: "home" };
  }

  const reviewMatch = AGREEMENT_REVIEW_RE.exec(pathname);
  if (reviewMatch) {
    const decodedAgreementId = safeDecodePathSegment(reviewMatch[1]);
    if (decodedAgreementId === null || !isUuid(decodedAgreementId)) {
      return { kind: "not_found", pathname };
    }

    const params = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
    if (!params.has("documentId")) {
      return {
        kind: "agreement_review",
        agreementId: decodedAgreementId,
        documentId: null,
        invalidDocumentId: false,
      };
    }

    const rawDocId = params.get("documentId")?.trim() ?? "";
    if (!rawDocId) {
      return {
        kind: "agreement_review",
        agreementId: decodedAgreementId,
        documentId: null,
        invalidDocumentId: false,
      };
    }

    if (!isUuid(rawDocId)) {
      return {
        kind: "agreement_review",
        agreementId: decodedAgreementId,
        documentId: null,
        invalidDocumentId: true,
      };
    }

    return {
      kind: "agreement_review",
      agreementId: decodedAgreementId,
      documentId: rawDocId,
      invalidDocumentId: false,
    };
  }

  if (pathname === "/rights") {
    const params = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
    const rawAgrId = params.get("agreementId")?.trim() ?? "";
    let agreementId: string | null = null;
    let invalidAgreementId = false;
    if (rawAgrId) {
      if (isUuid(rawAgrId)) {
        agreementId = rawAgrId;
      } else {
        invalidAgreementId = true;
      }
    }
    const rawCategory = params.get("category")?.trim() ?? "";
    const category = VALID_CATEGORIES.has(rawCategory) ? (rawCategory as TermCategory) : null;
    return { kind: "rights_inventory", agreementId, invalidAgreementId, category };
  }

  return { kind: "not_found", pathname };
}

/** Return the home route path. */
export function buildHomePath(): string {
  return "/";
}

/**
 * Build the ``/rights`` path with optional ``agreementId`` and ``category`` query parameters.
 * Throws ``RangeError`` if a non-empty ``agreementId`` is not a valid UUID.
 */
export function buildRightsPath(filters?: {
  agreementId?: string | null;
  category?: TermCategory | null;
}): string {
  const params = new URLSearchParams();
  const rawAgrId = filters?.agreementId?.trim() ?? "";
  if (rawAgrId) {
    if (!isUuid(rawAgrId)) {
      throw new RangeError(`Invalid agreementId UUID: ${filters?.agreementId}`);
    }
    params.set("agreementId", rawAgrId);
  }
  if (filters?.category && VALID_CATEGORIES.has(filters.category)) {
    params.set("category", filters.category);
  }
  const query = params.toString();
  return query ? `/rights?${query}` : "/rights";
}

/**
 * Build the ``/agreements/:agreementId/review`` path with optional ``?documentId=<uuid>``.
 * Throws ``RangeError`` if ``agreementId`` or a non-empty ``documentId`` is not a valid UUID.
 */
export function buildAgreementReviewPath(
  agreementId: string,
  documentId?: string | null,
): string {
  const trimmedAgreementId = agreementId.trim();
  if (!isUuid(trimmedAgreementId)) {
    throw new RangeError(`Invalid agreementId UUID: ${agreementId}`);
  }

  const basePath = `/agreements/${encodeURIComponent(trimmedAgreementId)}/review`;
  if (documentId === undefined || documentId === null) {
    return basePath;
  }

  const trimmedDocumentId = documentId.trim();
  if (!trimmedDocumentId) {
    return basePath;
  }
  if (!isUuid(trimmedDocumentId)) {
    throw new RangeError(`Invalid documentId UUID: ${documentId}`);
  }

  return `${basePath}?documentId=${encodeURIComponent(trimmedDocumentId)}`;
}
