/**
 * Same-origin authenticated client for document uploads, metadata, files, page geometry,
 * text blocks, extraction retries, and job status.
 *
 * Follows web/src/api/auth.ts conventions:
 * - credentials: "same-origin", cache: "no-store", explicit AbortSignal.
 * - Distinguishes HTML 502/503 cold-start responses from structured problem+json errors.
 * - Never exposes or passes backend PDF URLs directly to PDF.js.
 */

import { CSRF_HEADER_NAME, readCsrfCookie } from "./auth";

export const MAX_UPLOAD_MB = 10;
export const MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024;
export const MAX_UPLOAD_PAGES = 40;
export const IDEMPOTENCY_HEADER_NAME = "Idempotency-Key";
export const IDEMPOTENT_REPLAY_HEADER_NAME = "Idempotent-Replay";
export const INITIAL_POLL_MS = 2_000;
export const MAX_POLL_MS = 10_000;
export const POLL_BACKOFF_FACTOR = 1.5;
export const MAX_AUTO_POLLS = 30;

/** Compute bounded adaptive polling interval after ``completedPolls`` finished polls. */
export function getNextPollDelayMs(completedPolls: number): number {
  const exponent = Math.max(0, completedPolls - 1);
  return Math.min(MAX_POLL_MS, Math.round(INITIAL_POLL_MS * Math.pow(POLL_BACKOFF_FACTOR, exponent)));
}

export type DocumentKind = "base" | "amendment" | "extension";
export type DocumentProcessingStatus = "uploaded" | "processing" | "ready_for_review" | "failed";
export type JobStatusValue = "queued" | "running" | "succeeded" | "failed" | "cancelled";
export type JobStageValue = "validate" | "text" | "segment" | "extract" | "ground" | "sweep";

export interface DocumentResponse {
  id: string;
  org_id: string;
  agreement_id: string;
  kind: DocumentKind;
  version_no: number;
  sha256: string;
  page_count: number;
  processing_status: DocumentProcessingStatus;
  created_at: string;
  created_by: string | null;
}

export interface DocumentUploadResponse extends DocumentResponse {
  job_id: string;
}

export interface DocumentUploadPayload {
  data: DocumentUploadResponse;
  replayed: boolean;
}

export interface DocumentExtractResponse {
  document_id: string;
  job_id: string;
  created: boolean;
}

export interface JobResponse {
  id: string;
  org_id: string;
  type: string;
  status: JobStatusValue;
  stage: JobStageValue | null;
  attempts: number;
  max_attempts: number;
  run_after: string;
  last_error_code: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface UploadDocumentInput {
  kind: DocumentKind;
  file: File;
  idempotencyKey?: string | null;
}

export interface DocumentMutationOptions {
  csrfTokenFallback?: string | null;
  signal?: AbortSignal;
}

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
  | { kind: "error"; status?: number; code: string; message: string };

export interface FetchDocumentBlocksOptions {
  pageNo?: number;
  cursor?: string;
  limit?: number;
}

const AGREEMENTS_BASE = "/api/v1/agreements";
const DOCUMENTS_BASE = "/api/v1/documents";
const JOBS_BASE = "/api/v1/jobs";

const VALID_DOCUMENT_KINDS: ReadonlySet<string> = new Set<DocumentKind>([
  "base",
  "amendment",
  "extension",
]);
const VALID_PROCESSING_STATUSES: ReadonlySet<string> = new Set<DocumentProcessingStatus>([
  "uploaded",
  "processing",
  "ready_for_review",
  "failed",
]);
const VALID_JOB_STATUSES: ReadonlySet<string> = new Set<JobStatusValue>([
  "queued",
  "running",
  "succeeded",
  "failed",
  "cancelled",
]);
const VALID_JOB_STAGES: ReadonlySet<string> = new Set<JobStageValue>([
  "validate",
  "text",
  "segment",
  "extract",
  "ground",
  "sweep",
]);

/** Generate a printable-ASCII idempotency key (UUIDv4, 36 chars <= 128 limit). */
export function generateIdempotencyKey(): string {
  return crypto.randomUUID();
}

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

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isDocumentResponse(value: unknown): value is DocumentResponse {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const d = value as Record<string, unknown>;
  return (
    typeof d.id === "string" &&
    typeof d.org_id === "string" &&
    typeof d.agreement_id === "string" &&
    typeof d.kind === "string" &&
    VALID_DOCUMENT_KINDS.has(d.kind) &&
    typeof d.version_no === "number" &&
    Number.isInteger(d.version_no) &&
    d.version_no >= 1 &&
    typeof d.sha256 === "string" &&
    typeof d.page_count === "number" &&
    Number.isInteger(d.page_count) &&
    d.page_count >= 1 &&
    typeof d.processing_status === "string" &&
    VALID_PROCESSING_STATUSES.has(d.processing_status) &&
    typeof d.created_at === "string" &&
    isNullableString(d.created_by)
  );
}

function isDocumentUploadResponse(value: unknown): value is DocumentUploadResponse {
  if (!isDocumentResponse(value)) {
    return false;
  }
  const raw = value as unknown as Record<string, unknown>;
  return typeof raw.job_id === "string" && raw.job_id.trim().length > 0;
}

function isDocumentExtractResponse(value: unknown): value is DocumentExtractResponse {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const r = value as Record<string, unknown>;
  return (
    typeof r.document_id === "string" &&
    typeof r.job_id === "string" &&
    typeof r.created === "boolean"
  );
}

function isJobResponse(value: unknown): value is JobResponse {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const j = value as Record<string, unknown>;
  return (
    typeof j.id === "string" &&
    typeof j.org_id === "string" &&
    typeof j.type === "string" &&
    typeof j.status === "string" &&
    VALID_JOB_STATUSES.has(j.status) &&
    (j.stage === null || (typeof j.stage === "string" && VALID_JOB_STAGES.has(j.stage))) &&
    typeof j.attempts === "number" &&
    Number.isInteger(j.attempts) &&
    j.attempts >= 0 &&
    typeof j.max_attempts === "number" &&
    Number.isInteger(j.max_attempts) &&
    j.max_attempts >= 1 &&
    typeof j.run_after === "string" &&
    isNullableString(j.last_error_code) &&
    isNullableString(j.started_at) &&
    isNullableString(j.finished_at) &&
    typeof j.created_at === "string"
  );
}

function messageForProblemCode(code: string, status: number): string {
  switch (code) {
    case "invalid_idempotency_key":
      return "Invalid idempotency key header. Please retry the upload.";
    case "idempotency_key_conflict":
      return "This upload key was already used with a different file or document kind.";
    case "duplicate_document":
      return "This exact PDF has already been uploaded to this agreement.";
    case "document_version_conflict":
      return "Another upload finished concurrently. Please retry the upload.";
    case "uploads_disabled":
      return "Document uploads are disabled in this environment (for example, demo mode).";
    case "file_too_large":
      return `Uploaded file exceeds the maximum allowed size of ${MAX_UPLOAD_MB} MB.`;
    case "invalid_pdf_type":
      return "Only valid PDF files are accepted.";
    case "empty_file":
      return "The selected file is empty.";
    case "encrypted_pdf":
      return "Encrypted or password-protected PDF files are not allowed.";
    case "too_many_pages":
      return `PDF exceeds the maximum allowed limit of ${MAX_UPLOAD_PAGES} pages.`;
    case "malformed_pdf":
      return "The uploaded PDF appears malformed or unreadable.";
    case "pdf_validation_timeout":
      return "PDF validation timed out. Try a smaller or simpler PDF.";
    case "agreement_not_found":
      return "Agreement not found or you do not have access to it.";
    case "job_not_found":
      return "Processing job not found or you do not have access to it.";
    case "document_not_found":
      return "Document not found or you do not have access to it.";
    case "origin_not_allowed":
    case "csrf_invalid":
      return "Security check failed. Please refresh the page and try again.";
    case "storage_unavailable":
      return "Document storage is temporarily unavailable. Please try again.";
    case "database_unavailable":
      return "The database is temporarily unavailable. Please try again shortly.";
    case "rate_limited":
      return "Too many requests. Please wait a moment and try again.";
    default:
      if (status === 404) {
        return "Requested resource was not found or you do not have access to it.";
      }
      if (status === 403) {
        return "You do not have permission to perform this action.";
      }
      if (status === 413) {
        return `Uploaded file exceeds the maximum allowed size of ${MAX_UPLOAD_MB} MB.`;
      }
      if (status === 422) {
        return "The uploaded PDF failed validation.";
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
    status: response.status,
    code: resolvedCode,
    message: messageForProblemCode(resolvedCode, response.status),
  };
}

function buildCsrfHeaders(options: DocumentMutationOptions): Headers {
  const headers = new Headers({ Accept: "application/json" });
  const csrfToken = readCsrfCookie() ?? (options.csrfTokenFallback?.trim() || null);
  if (csrfToken) {
    headers.set(CSRF_HEADER_NAME, csrfToken);
  }
  return headers;
}

export async function uploadDocument(
  agreementId: string,
  input: UploadDocumentInput,
  options: DocumentMutationOptions = {},
): Promise<DocumentResult<DocumentUploadPayload>> {
  if (!isValidDocumentId(agreementId)) {
    return {
      kind: "error",
      status: 400,
      code: "invalid_agreement_id",
      message: "Invalid agreement identifier.",
    };
  }
  const formData = new FormData();
  formData.append("kind", input.kind);
  formData.append("file", input.file);

  // Never set multipart Content-Type manually so the browser emits the correct boundary.
  const headers = buildCsrfHeaders(options);
  const trimmedKey = input.idempotencyKey?.trim() ?? "";
  if (trimmedKey) {
    headers.set(IDEMPOTENCY_HEADER_NAME, trimmedKey);
  }

  let response: Response;
  try {
    response = await fetch(`${AGREEMENTS_BASE}/${encodeURIComponent(agreementId.trim())}/documents`, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers,
      body: formData,
      signal: options.signal,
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

  // Only accept HTTP 202 as a valid queued document upload.
  if (response.status !== 202) {
    return {
      kind: "error",
      status: response.status,
      code: "unexpected_status",
      message: "Upload did not return the expected 202 Accepted status.",
    };
  }

  if (!isJsonContentType(response.headers.get("content-type"))) {
    return { kind: "unavailable" };
  }

  const replayed = response.headers.get(IDEMPOTENT_REPLAY_HEADER_NAME)?.toLowerCase() === "true";
  try {
    const payload: unknown = await response.json();
    if (!isDocumentUploadResponse(payload)) {
      return {
        kind: "error",
        status: response.status,
        code: "invalid_response",
        message: "Received invalid document upload response.",
      };
    }
    return { kind: "ok", data: { data: payload, replayed } };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    return {
      kind: "error",
      status: response.status,
      code: "invalid_response",
      message: "Received invalid document upload response.",
    };
  }
}

export async function getDocument(
  documentId: string,
  signal?: AbortSignal,
): Promise<DocumentResult<DocumentResponse>> {
  if (!isValidDocumentId(documentId)) {
    return {
      kind: "error",
      status: 400,
      code: "invalid_document_id",
      message: "Invalid document identifier.",
    };
  }
  let response: Response;
  try {
    response = await fetch(`${DOCUMENTS_BASE}/${encodeURIComponent(documentId.trim())}`, {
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
  if (!isJsonContentType(response.headers.get("content-type"))) {
    return { kind: "unavailable" };
  }
  try {
    const payload: unknown = await response.json();
    if (!isDocumentResponse(payload)) {
      return {
        kind: "error",
        status: response.status,
        code: "invalid_response",
        message: "Received invalid document metadata.",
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
      message: "Received invalid document metadata.",
    };
  }
}

export async function requestDocumentExtraction(
  documentId: string,
  options: DocumentMutationOptions = {},
): Promise<DocumentResult<DocumentExtractResponse>> {
  if (!isValidDocumentId(documentId)) {
    return {
      kind: "error",
      status: 400,
      code: "invalid_document_id",
      message: "Invalid document identifier.",
    };
  }
  let response: Response;
  try {
    response = await fetch(`${DOCUMENTS_BASE}/${encodeURIComponent(documentId.trim())}/extract`, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: buildCsrfHeaders(options),
      signal: options.signal,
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
    if (!isDocumentExtractResponse(payload)) {
      return {
        kind: "error",
        status: response.status,
        code: "invalid_response",
        message: "Received invalid extraction retry response.",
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
      message: "Received invalid extraction retry response.",
    };
  }
}

export async function getJob(
  jobId: string,
  signal?: AbortSignal,
): Promise<DocumentResult<JobResponse>> {
  if (!isValidDocumentId(jobId)) {
    return {
      kind: "error",
      status: 400,
      code: "invalid_job_id",
      message: "Invalid job identifier.",
    };
  }
  let response: Response;
  try {
    response = await fetch(`${JOBS_BASE}/${encodeURIComponent(jobId.trim())}`, {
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
  if (!isJsonContentType(response.headers.get("content-type"))) {
    return { kind: "unavailable" };
  }
  try {
    const payload: unknown = await response.json();
    if (!isJobResponse(payload)) {
      return {
        kind: "error",
        status: response.status,
        code: "invalid_response",
        message: "Received invalid job status response.",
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
      message: "Received invalid job status response.",
    };
  }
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
