/**
 * Pure URL route parsing and building for T16-D (zero dependencies, no browser globals).
 *
 * History API integration is reserved for T16-D2.
 */

export type AppRoute =
  | { readonly kind: "home" }
  | {
      readonly kind: "agreement_review";
      readonly agreementId: string;
      readonly documentId: string | null;
      readonly invalidDocumentId: boolean;
    }
  | { readonly kind: "not_found"; readonly pathname: string };

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const AGREEMENT_REVIEW_RE = /^\/agreements\/([^/]+)\/review$/;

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

  return { kind: "not_found", pathname };
}

/** Return the home route path. */
export function buildHomePath(): string {
  return "/";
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
