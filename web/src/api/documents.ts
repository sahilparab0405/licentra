/**
 * Same-origin authenticated client for document files, page metadata, and text blocks.
 *
 * Follows web/src/api/auth.ts conventions:
 * - credentials: "same-origin", cache: "no-store", explicit AbortSignal.
 * - Distinguishes HTML 502/503 cold-start responses from structured problem+json errors.
 * - Never exposes or passes backend PDF URLs directly to PDF.js.
 */

export interface CropBoxResponse {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface RectResponse {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface WordBoxResponse {
  text: string;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface DocumentPageResponse {
  id: string;
  document_id: string;
  page_no: number;
  width_pt: number;
  height_pt: number;
  rotation: number;
  crop_box: CropBoxResponse;
  text_source: string;
  geometry_version: string;
  created_at: string;
}

export interface DocumentPageListResponse {
  items: DocumentPageResponse[];
}

export interface TextBlockResponse {
  id: string;
  document_id: string;
  page_no: number;
  ordinal: number;
  block_key: string;
  section_label: string | null;
  text: string;
  words: WordBoxResponse[];
  bbox: RectResponse | null;
  created_at: string;
}

export interface TextBlockListResponse {
  items: TextBlockResponse[];
  next_cursor: string | null;
}

export type DocumentResult<T> =
  | { kind: "ok"; data: T }
  | { kind: "unauthenticated" }
  | { kind: "unavailable" }
  | { kind: "error"; code: string; message: string };

export interface FetchDocumentBlocksOptions {
  pageNo?: number;
  cursor?: string;
  limit?: number;
}

const DOCUMENTS_BASE = "/api/v1/documents";

interface ProblemPayload {
  code?: unknown;
}

function isJsonContentType(contentType: string | null): boolean {
  if (!contentType) {
    return false;
  }
  const lower = contentType.toLowerCase();
  return lower.includes("application/problem+json") || lower.includes("application/json");
}

function isValidDocumentId(documentId: string): boolean {
  return documentId.trim().length > 0;
}

function isFiniteRectLike(value: unknown): value is RectResponse {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const r = value as Record<string, unknown>;
  return (
    typeof r.x0 === "number" &&
    Number.isFinite(r.x0) &&
    typeof r.y0 === "number" &&
    Number.isFinite(r.y0) &&
    typeof r.x1 === "number" &&
    Number.isFinite(r.x1) &&
    typeof r.y1 === "number" &&
    Number.isFinite(r.y1)
  );
}

function isWordBox(value: unknown): value is WordBoxResponse {
  if (!isFiniteRectLike(value)) {
    return false;
  }
  return typeof (value as unknown as Record<string, unknown>).text === "string";
}

function isDocumentPage(value: unknown): value is DocumentPageResponse {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const p = value as Record<string, unknown>;
  return (
    typeof p.id === "string" &&
    typeof p.document_id === "string" &&
    typeof p.page_no === "number" &&
    Number.isInteger(p.page_no) &&
    p.page_no >= 1 &&
    typeof p.width_pt === "number" &&
    Number.isFinite(p.width_pt) &&
    typeof p.height_pt === "number" &&
    Number.isFinite(p.height_pt) &&
    typeof p.rotation === "number" &&
    Number.isInteger(p.rotation) &&
    isFiniteRectLike(p.crop_box) &&
    typeof p.text_source === "string" &&
    typeof p.geometry_version === "string" &&
    typeof p.created_at === "string"
  );
}

function isTextBlock(value: unknown): value is TextBlockResponse {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const b = value as Record<string, unknown>;
  return (
    typeof b.id === "string" &&
    typeof b.document_id === "string" &&
    typeof b.page_no === "number" &&
    Number.isInteger(b.page_no) &&
    b.page_no >= 1 &&
    typeof b.ordinal === "number" &&
    Number.isInteger(b.ordinal) &&
    b.ordinal >= 1 &&
    typeof b.block_key === "string" &&
    (b.section_label === null || typeof b.section_label === "string") &&
    typeof b.text === "string" &&
    Array.isArray(b.words) &&
    b.words.every(isWordBox) &&
    (b.bbox === null || isFiniteRectLike(b.bbox)) &&
    typeof b.created_at === "string"
  );
}

function messageForProblemCode(code: string, status: number): string {
  switch (code) {
    case "document_not_found":
      return "Document not found or you do not have access to it.";
    case "storage_unavailable":
      return "Document storage is temporarily unavailable. Please try again.";
    case "database_unavailable":
      return "The database is temporarily unavailable. Please try again shortly.";
    case "rate_limited":
      return "Too many requests. Please wait a moment and try again.";
    default:
      if (status === 404) {
        return "Document not found or you do not have access to it.";
      }
      if (status === 403) {
        return "You do not have permission to access this document.";
      }
      return "Unable to load document right now. Please try again.";
  }
}

async function parseErrorResponse<T>(response: Response): Promise<DocumentResult<T>> {
  const jsonResponse = isJsonContentType(response.headers.get("content-type"));

  if (response.status === 502 || (response.status === 503 && !jsonResponse)) {
    return { kind: "unavailable" };
  }

  let code = "";
  if (jsonResponse) {
    try {
      const payload = (await response.json()) as ProblemPayload;
      if (typeof payload.code === "string") {
        code = payload.code;
      }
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
    code: resolvedCode,
    message: messageForProblemCode(resolvedCode, response.status),
  };
}

export async function fetchDocumentFile(
  documentId: string,
  signal?: AbortSignal,
): Promise<DocumentResult<Uint8Array>> {
  if (!isValidDocumentId(documentId)) {
    return { kind: "error", code: "invalid_document_id", message: "Invalid document identifier." };
  }

  const url = `${DOCUMENTS_BASE}/${encodeURIComponent(documentId.trim())}/file`;
  let response: Response;
  try {
    response = await fetch(url, {
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      headers: { Accept: "application/pdf" },
      signal,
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

  const contentType = response.headers.get("content-type")?.toLowerCase() ?? "";
  if (contentType && !contentType.includes("application/pdf")) {
    return {
      kind: "error",
      code: "invalid_content_type",
      message: "The server did not return a PDF file.",
    };
  }

  try {
    const buffer = await response.arrayBuffer();
    if (buffer.byteLength === 0) {
      return {
        kind: "error",
        code: "empty_pdf",
        message: "The document file is empty.",
      };
    }
    return { kind: "ok", data: new Uint8Array(buffer) };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    return { kind: "unavailable" };
  }
}

export async function fetchDocumentPages(
  documentId: string,
  signal?: AbortSignal,
): Promise<DocumentResult<DocumentPageListResponse>> {
  if (!isValidDocumentId(documentId)) {
    return { kind: "error", code: "invalid_document_id", message: "Invalid document identifier." };
  }

  const url = `${DOCUMENTS_BASE}/${encodeURIComponent(documentId.trim())}/pages`;
  let response: Response;
  try {
    response = await fetch(url, {
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      headers: { Accept: "application/json" },
      signal,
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

  try {
    const payload: unknown = await response.json();
    if (
      typeof payload !== "object" ||
      payload === null ||
      !Array.isArray((payload as { items?: unknown }).items) ||
      !(payload as { items: unknown[] }).items.every(isDocumentPage)
    ) {
      return {
        kind: "error",
        code: "invalid_response",
        message: "Received invalid document page metadata.",
      };
    }
    return { kind: "ok", data: payload as DocumentPageListResponse };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    return {
      kind: "error",
      code: "invalid_response",
      message: "Received invalid document page metadata.",
    };
  }
}

export async function fetchDocumentBlocks(
  documentId: string,
  options: FetchDocumentBlocksOptions = {},
  signal?: AbortSignal,
): Promise<DocumentResult<TextBlockListResponse>> {
  if (!isValidDocumentId(documentId)) {
    return { kind: "error", code: "invalid_document_id", message: "Invalid document identifier." };
  }

  const params = new URLSearchParams();
  if (options.pageNo !== undefined) {
    params.set("page_no", String(options.pageNo));
  }
  if (options.cursor !== undefined) {
    params.set("cursor", options.cursor);
  }
  if (options.limit !== undefined) {
    params.set("limit", String(options.limit));
  }
  const query = params.toString();
  const baseUrl = `${DOCUMENTS_BASE}/${encodeURIComponent(documentId.trim())}/blocks`;
  const url = query ? `${baseUrl}?${query}` : baseUrl;

  let response: Response;
  try {
    response = await fetch(url, {
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      headers: { Accept: "application/json" },
      signal,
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

  try {
    const payload: unknown = await response.json();
    const record = payload as { items?: unknown; next_cursor?: unknown } | null;
    if (
      typeof record !== "object" ||
      record === null ||
      !Array.isArray(record.items) ||
      !record.items.every(isTextBlock) ||
      (record.next_cursor !== null && typeof record.next_cursor !== "string")
    ) {
      return {
        kind: "error",
        code: "invalid_response",
        message: "Received invalid document text blocks.",
      };
    }
    return { kind: "ok", data: payload as TextBlockListResponse };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    return {
      kind: "error",
      code: "invalid_response",
      message: "Received invalid document text blocks.",
    };
  }
}
