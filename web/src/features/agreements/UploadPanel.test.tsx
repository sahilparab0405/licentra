import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  IDEMPOTENCY_HEADER_NAME,
  IDEMPOTENT_REPLAY_HEADER_NAME,
  MAX_UPLOAD_BYTES,
  type DocumentUploadResponse,
} from "../../api/documents";
import { UploadPanel } from "./UploadPanel";

const ORG_ID = "11111111-1111-1111-1111-111111111111";
const USER_ID = "22222222-2222-2222-2222-222222222222";
const AGREEMENT_ID = "33333333-3333-3333-3333-333333333333";
const DOCUMENT_ID = "44444444-4444-4444-4444-444444444444";
const JOB_ID = "55555555-5555-5555-5555-555555555555";
const NOW = "2027-01-02T00:00:00Z";

function sampleUpload(): DocumentUploadResponse {
  return {
    id: DOCUMENT_ID,
    org_id: ORG_ID,
    agreement_id: AGREEMENT_ID,
    kind: "base",
    version_no: 1,
    sha256: "a".repeat(64),
    page_count: 2,
    processing_status: "uploaded",
    created_at: NOW,
    created_by: USER_ID,
    job_id: JOB_ID,
  };
}

function problemRes(code: string, status: number): Response {
  return new Response(JSON.stringify({ type: "about:blank", title: code, status, code }), {
    status,
    headers: { "content-type": "application/problem+json" },
  });
}

describe("UploadPanel", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders read-only notice when user lacks upload_agreements capability", () => {
    render(
      <UploadPanel
        agreementId={AGREEMENT_ID}
        canUpload={false}
        onUnauthenticated={vi.fn()}
        onUploaded={vi.fn()}
      />,
    );
    expect(screen.getByTestId("upload-readonly-notice")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Upload PDF" })).not.toBeInTheDocument();
  });

  it("shows client size/type hints, preserves Idempotency-Key across retry, and regenerates when file or kind changes", async () => {
    const keys: string[] = [];
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (_input, init) => {
      const headers = init?.headers as Headers;
      keys.push(headers.get(IDEMPOTENCY_HEADER_NAME) ?? "");
      if (keys.length === 1) {
        return new Response("<html>waking</html>", {
          status: 503,
          headers: { "content-type": "text/html" },
        });
      }
      if (keys.length === 2) {
        return new Response(JSON.stringify(sampleUpload()), {
          status: 202,
          headers: {
            "content-type": "application/json",
            [IDEMPOTENT_REPLAY_HEADER_NAME]: "true",
          },
        });
      }
      return new Response(JSON.stringify(sampleUpload()), {
        status: 202,
        headers: { "content-type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const onUploaded = vi.fn();

    render(
      <UploadPanel
        agreementId={AGREEMENT_ID}
        canUpload={true}
        csrfTokenFallback="csrf-1"
        onUnauthenticated={vi.fn()}
        onUploaded={onUploaded}
      />,
    );

    const fileInput = screen.getByLabelText("PDF file") as HTMLInputElement;
    expect(fileInput.getAttribute("accept")).toBe("application/pdf,.pdf");

    // Client hint for oversized non-PDF file.
    const bigTxt = new File([new Uint8Array(MAX_UPLOAD_BYTES + 1)], "huge.txt", {
      type: "text/plain",
    });
    fireEvent.change(fileInput, { target: { files: [bigTxt] } });
    expect(screen.getByTestId("upload-client-hints")).toHaveTextContent("10 MB");
    expect(screen.getByTestId("upload-client-hints")).toHaveTextContent("Only PDF files");

    // Valid file: 503 -> retry keeps exact same Idempotency-Key -> 202 replay.
    const pdf1 = new File(["%PDF-1.4 one"], "one.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [pdf1] } });
    expect(screen.queryByTestId("upload-client-hints")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Upload PDF" }));
    expect(await screen.findByTestId("upload-error")).toHaveTextContent(/temporarily unavailable/i);
    expect(onUploaded).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Upload PDF" }));
    expect(await screen.findByTestId("upload-replay-notice")).toHaveTextContent("Idempotent replay");
    expect(keys[0]).toBeTruthy();
    expect(keys[1]).toBe(keys[0]);
    expect(onUploaded).toHaveBeenCalledWith({ data: sampleUpload(), replayed: true });

    // Select another file and change kind -> must generate a new key.
    const pdf2 = new File(["%PDF-1.4 two"], "two.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [pdf2] } });
    fireEvent.change(screen.getByLabelText("Document kind"), { target: { value: "amendment" } });
    fireEvent.click(screen.getByRole("button", { name: "Upload PDF" }));
    expect(await screen.findByTestId("upload-success-notice")).toHaveTextContent("202");
    expect(keys[2]).not.toBe(keys[0]);
  });

  it("guards against duplicate submits and surfaces 400/403/409/413/422 and 401 errors", async () => {
    let resolveInFlight: ((res: Response) => void) | null = null;
    let calls = 0;
    const onUnauthenticated = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async () => {
        calls += 1;
        if (calls === 1) {
          return new Promise<Response>((resolve) => {
            resolveInFlight = resolve;
          });
        }
        if (calls === 2) return problemRes("invalid_idempotency_key", 400);
        if (calls === 3) return problemRes("uploads_disabled", 403);
        if (calls === 4) return problemRes("duplicate_document", 409);
        if (calls === 5) return problemRes("file_too_large", 413);
        if (calls === 6) return problemRes("encrypted_pdf", 422);
        return problemRes("unauthenticated", 401);
      }),
    );

    render(
      <UploadPanel
        agreementId={AGREEMENT_ID}
        canUpload={true}
        onUnauthenticated={onUnauthenticated}
        onUploaded={vi.fn()}
      />,
    );

    const fileInput = screen.getByLabelText("PDF file");
    const pdf = new File(["%PDF-1.4"], "doc.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [pdf] } });

    const btn = screen.getByRole("button", { name: "Upload PDF" });
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(calls).toBe(1);
    expect(resolveInFlight).not.toBeNull();

    await act(async () => {
      resolveInFlight!(problemRes("idempotency_key_conflict", 409));
    });
    expect(await screen.findByTestId("upload-error")).toHaveTextContent("idempotency_key_conflict");

    const expectedCodes = [
      "invalid_idempotency_key",
      "uploads_disabled",
      "duplicate_document",
      "file_too_large",
      "encrypted_pdf",
    ];
    for (const code of expectedCodes) {
      fireEvent.click(screen.getByRole("button", { name: "Upload PDF" }));
      expect(await screen.findByTestId("upload-error")).toHaveTextContent(code);
    }

    fireEvent.click(screen.getByRole("button", { name: "Upload PDF" }));
    await waitFor(() => expect(onUnauthenticated).toHaveBeenCalledTimes(1));
  });

  it("resets Idempotency-Key on 400 invalid_idempotency_key and 409 idempotency_key_conflict while preserving it on 503 (F-1)", async () => {
    const keys: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async (_input, init) => {
        const headers = init?.headers as Headers;
        keys.push(headers.get(IDEMPOTENCY_HEADER_NAME) ?? "");
        if (keys.length === 1) return problemRes("invalid_idempotency_key", 400);
        if (keys.length === 2) return problemRes("idempotency_key_conflict", 409);
        if (keys.length === 3) {
          return new Response("<html>waking</html>", {
            status: 503,
            headers: { "content-type": "text/html" },
          });
        }
        return new Response(JSON.stringify(sampleUpload()), {
          status: 202,
          headers: { "content-type": "application/json" },
        });
      }),
    );

    render(
      <UploadPanel
        agreementId={AGREEMENT_ID}
        canUpload={true}
        onUnauthenticated={vi.fn()}
        onUploaded={vi.fn()}
      />,
    );

    const fileInput = screen.getByLabelText("PDF file");
    const pdf = new File(["%PDF-1.4 f1"], "f1.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [pdf] } });

    // 1. 400 invalid_idempotency_key -> clears key so attempt 2 sends a new one.
    fireEvent.click(screen.getByRole("button", { name: "Upload PDF" }));
    expect(await screen.findByTestId("upload-error")).toHaveTextContent("invalid_idempotency_key");

    // 2. 409 idempotency_key_conflict -> clears key so attempt 3 sends a new one.
    fireEvent.click(screen.getByRole("button", { name: "Upload PDF" }));
    expect(await screen.findByTestId("upload-error")).toHaveTextContent("idempotency_key_conflict");

    // 3. 503 unavailable -> retains key so attempt 4 reuses attempt 3's key.
    fireEvent.click(screen.getByRole("button", { name: "Upload PDF" }));
    expect(await screen.findByTestId("upload-error")).toHaveTextContent(/temporarily unavailable/i);

    fireEvent.click(screen.getByRole("button", { name: "Upload PDF" }));
    expect(await screen.findByTestId("upload-success-notice")).toHaveTextContent("202");

    expect(keys).toHaveLength(4);
    expect(keys[0]).toBeTruthy();
    expect(keys[1]).toBeTruthy();
    expect(keys[2]).toBeTruthy();
    expect(keys[1]).not.toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[1]);
    expect(keys[3]).toBe(keys[2]);
  });
});
