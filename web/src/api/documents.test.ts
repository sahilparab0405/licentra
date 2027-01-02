import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CSRF_COOKIE_NAME, CSRF_HEADER_NAME } from "./auth";
import {
  generateIdempotencyKey,
  getDocument,
  getJob,
  IDEMPOTENCY_HEADER_NAME,
  IDEMPOTENT_REPLAY_HEADER_NAME,
  requestDocumentExtraction,
  uploadDocument,
  type DocumentResponse,
  type DocumentUploadResponse,
  type JobResponse,
} from "./documents";

const ORG_ID = "11111111-1111-1111-1111-111111111111";
const USER_ID = "22222222-2222-2222-2222-222222222222";
const AGREEMENT_ID = "33333333-3333-3333-3333-333333333333";
const DOCUMENT_ID = "44444444-4444-4444-4444-444444444444";
const JOB_ID = "55555555-5555-5555-5555-555555555555";
const NOW = "2027-01-02T00:00:00Z";

function jsonRes(body: unknown, status = 200, extraHeaders?: Record<string, string>): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...extraHeaders },
  });
}

function problemRes(code: string, status: number): Response {
  return new Response(JSON.stringify({ type: "about:blank", title: code, status, code }), {
    status,
    headers: { "content-type": "application/problem+json" },
  });
}

function sampleDoc(): DocumentResponse {
  return {
    id: DOCUMENT_ID,
    org_id: ORG_ID,
    agreement_id: AGREEMENT_ID,
    kind: "base",
    version_no: 1,
    sha256: "a".repeat(64),
    page_count: 3,
    processing_status: "uploaded",
    created_at: NOW,
    created_by: USER_ID,
  };
}

function sampleUpload(): DocumentUploadResponse {
  return { ...sampleDoc(), job_id: JOB_ID };
}

function sampleJob(overrides: Partial<JobResponse> = {}): JobResponse {
  return {
    id: JOB_ID,
    org_id: ORG_ID,
    type: "process_document",
    status: "queued",
    stage: null,
    attempts: 0,
    max_attempts: 4,
    run_after: NOW,
    last_error_code: null,
    started_at: null,
    finished_at: null,
    created_at: NOW,
    ...overrides,
  };
}

describe("documents API client (M4-1/M4-2)", () => {
  beforeEach(() => {
    document.cookie = `${CSRF_COOKIE_NAME}=; Max-Age=0; Path=/`;
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("generates printable UUID idempotency keys within the 128-char limit", () => {
    const k1 = generateIdempotencyKey();
    const k2 = generateIdempotencyKey();
    expect(k1).not.toBe(k2);
    expect(k1.length).toBeGreaterThanOrEqual(1);
    expect(k1.length).toBeLessThanOrEqual(128);
    expect(/^[\x21-\x7e]+$/.test(k1)).toBe(true);
  });

  it("uploads FormData without manual multipart Content-Type, sends CSRF & Idempotency-Key, and parses replay header", async () => {
    document.cookie = `${CSRF_COOKIE_NAME}=doc-csrf; Path=/`;
    const file = new File(["%PDF-1.4 sample"], "contract.pdf", { type: "application/pdf" });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonRes(sampleUpload(), 202))
      .mockResolvedValueOnce(jsonRes(sampleUpload(), 202, { [IDEMPOTENT_REPLAY_HEADER_NAME]: "true" }))
      .mockResolvedValueOnce(jsonRes(sampleUpload(), 200));
    vi.stubGlobal("fetch", fetchMock);

    const first = await uploadDocument(AGREEMENT_ID, {
      kind: "amendment",
      file,
      idempotencyKey: "idem-key-1",
    });
    expect(first).toEqual({ kind: "ok", data: { data: sampleUpload(), replayed: false } });

    const call0 = fetchMock.mock.calls[0];
    expect(call0[0]).toBe(`/api/v1/agreements/${AGREEMENT_ID}/documents`);
    expect(call0[1]?.method).toBe("POST");
    expect(call0[1]?.credentials).toBe("same-origin");
    expect(call0[1]?.cache).toBe("no-store");
    const headers0 = call0[1]?.headers as Headers;
    expect(headers0.get(CSRF_HEADER_NAME)).toBe("doc-csrf");
    expect(headers0.get(IDEMPOTENCY_HEADER_NAME)).toBe("idem-key-1");
    expect(headers0.get("content-type")).toBeNull();
    const formData = call0[1]?.body as FormData;
    expect(formData).toBeInstanceOf(FormData);
    expect(formData.get("kind")).toBe("amendment");
    expect(formData.get("file")).toBe(file);

    const replay = await uploadDocument(AGREEMENT_ID, {
      kind: "amendment",
      file,
      idempotencyKey: "idem-key-1",
    });
    expect(replay).toEqual({ kind: "ok", data: { data: sampleUpload(), replayed: true } });

    // Only 202 Accepted is treated as upload success.
    const wrongStatus = await uploadDocument(AGREEMENT_ID, { kind: "base", file });
    expect(wrongStatus).toMatchObject({ kind: "error", status: 200, code: "unexpected_status" });
  });

  it("maps upload validation, idempotency, permission, and cold-start error codes cleanly", async () => {
    const file = new File(["%PDF-1.4"], "c.pdf", { type: "application/pdf" });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(problemRes("invalid_idempotency_key", 400))
      .mockResolvedValueOnce(problemRes("unauthenticated", 401))
      .mockResolvedValueOnce(problemRes("uploads_disabled", 403))
      .mockResolvedValueOnce(problemRes("idempotency_key_conflict", 409))
      .mockResolvedValueOnce(problemRes("duplicate_document", 409))
      .mockResolvedValueOnce(problemRes("file_too_large", 413))
      .mockResolvedValueOnce(problemRes("encrypted_pdf", 422))
      .mockResolvedValueOnce(problemRes("too_many_pages", 422))
      .mockResolvedValueOnce(
        new Response("<html>loading</html>", { status: 503, headers: { "content-type": "text/html" } }),
      );
    vi.stubGlobal("fetch", fetchMock);

    expect(await uploadDocument(AGREEMENT_ID, { kind: "base", file })).toMatchObject({
      kind: "error",
      status: 400,
      code: "invalid_idempotency_key",
    });
    expect(await uploadDocument(AGREEMENT_ID, { kind: "base", file })).toEqual({
      kind: "unauthenticated",
    });
    expect(await uploadDocument(AGREEMENT_ID, { kind: "base", file })).toMatchObject({
      kind: "error",
      status: 403,
      code: "uploads_disabled",
    });
    expect(await uploadDocument(AGREEMENT_ID, { kind: "base", file })).toMatchObject({
      kind: "error",
      status: 409,
      code: "idempotency_key_conflict",
    });
    expect(await uploadDocument(AGREEMENT_ID, { kind: "base", file })).toMatchObject({
      kind: "error",
      status: 409,
      code: "duplicate_document",
    });
    expect(await uploadDocument(AGREEMENT_ID, { kind: "base", file })).toMatchObject({
      kind: "error",
      status: 413,
      code: "file_too_large",
    });
    expect(await uploadDocument(AGREEMENT_ID, { kind: "base", file })).toMatchObject({
      kind: "error",
      status: 422,
      code: "encrypted_pdf",
    });
    expect(await uploadDocument(AGREEMENT_ID, { kind: "base", file })).toMatchObject({
      kind: "error",
      status: 422,
      code: "too_many_pages",
    });
    expect(await uploadDocument(AGREEMENT_ID, { kind: "base", file })).toEqual({
      kind: "unavailable",
    });
  });

  it("loads document metadata, requests extraction with CSRF, and loads job status with strict validation", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonRes(sampleDoc(), 200))
      .mockResolvedValueOnce(jsonRes({ document_id: DOCUMENT_ID, job_id: JOB_ID, created: true }, 202))
      .mockResolvedValueOnce(jsonRes(sampleJob({ status: "running", stage: "text", attempts: 1 }), 200))
      .mockResolvedValueOnce(jsonRes({ id: JOB_ID, status: "bogus" }, 200))
      .mockResolvedValueOnce(problemRes("job_not_found", 404));
    vi.stubGlobal("fetch", fetchMock);

    expect(await getDocument(DOCUMENT_ID)).toEqual({ kind: "ok", data: sampleDoc() });

    const retryRes = await requestDocumentExtraction(DOCUMENT_ID, { csrfTokenFallback: "fb-csrf" });
    expect(retryRes).toEqual({
      kind: "ok",
      data: { document_id: DOCUMENT_ID, job_id: JOB_ID, created: true },
    });
    expect(fetchMock.mock.calls[1][0]).toBe(`/api/v1/documents/${DOCUMENT_ID}/extract`);
    expect(fetchMock.mock.calls[1][1]?.method).toBe("POST");
    expect((fetchMock.mock.calls[1][1]?.headers as Headers).get(CSRF_HEADER_NAME)).toBe("fb-csrf");

    expect(await getJob(JOB_ID)).toEqual({
      kind: "ok",
      data: sampleJob({ status: "running", stage: "text", attempts: 1 }),
    });
    expect(await getJob(JOB_ID)).toMatchObject({ kind: "error", code: "invalid_response" });
    expect(await getJob(JOB_ID)).toMatchObject({
      kind: "error",
      status: 404,
      code: "job_not_found",
    });

    // Blank identifiers fail closed without fetching.
    expect(await getJob("  ")).toMatchObject({ kind: "error", code: "invalid_job_id" });
    expect(await getDocument("  ")).toMatchObject({ kind: "error", code: "invalid_document_id" });
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });
});
