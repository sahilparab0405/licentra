import { type ChangeEvent, type FormEvent, useRef, useState } from "react";

import {
  generateIdempotencyKey,
  MAX_UPLOAD_BYTES,
  MAX_UPLOAD_MB,
  MAX_UPLOAD_PAGES,
  uploadDocument,
  type DocumentKind,
  type DocumentUploadPayload,
} from "../../api/documents";
import "../review/ReviewWorkspace.css";

export interface UploadPanelProps {
  readonly agreementId: string;
  readonly canUpload: boolean;
  readonly csrfTokenFallback?: string | null;
  readonly onUnauthenticated: () => void;
  readonly onUploaded: (result: DocumentUploadPayload) => void;
}

function getClientHints(file: File | null): string[] {
  if (!file) {
    return [];
  }
  const hints: string[] = [];
  if (file.size === 0) {
    hints.push("This file is empty (0 bytes).");
  } else if (file.size > MAX_UPLOAD_BYTES) {
    hints.push(
      `This file exceeds the ${MAX_UPLOAD_MB} MB limit (${(file.size / (1024 * 1024)).toFixed(1)} MB). The server will reject oversized files.`,
    );
  }
  const lowerName = file.name.toLowerCase();
  const mime = file.type.toLowerCase();
  const looksLikePdf =
    mime === "application/pdf" ||
    mime === "application/octet-stream" ||
    (mime === "" && lowerName.endsWith(".pdf")) ||
    lowerName.endsWith(".pdf");
  if (!looksLikePdf) {
    hints.push("Only PDF files are accepted. The server will validate file type and contents.");
  }
  return hints;
}

export function UploadPanel({
  agreementId,
  canUpload,
  csrfTokenFallback,
  onUnauthenticated,
  onUploaded,
}: UploadPanelProps) {
  const [kind, setKind] = useState<DocumentKind>("base");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);
  const [replayedNotice, setReplayedNotice] = useState(false);

  const submittingRef = useRef(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  // Preserved across retries of the exact same (file, kind); reset whenever either changes.
  const idempotencyKeyRef = useRef<string | null>(null);

  const clientHints = getClientHints(selectedFile);

  const resetIdempotencyKey = () => {
    idempotencyKeyRef.current = null;
  };

  const handleKindChange = (event: ChangeEvent<HTMLSelectElement>) => {
    setKind(event.target.value as DocumentKind);
    resetIdempotencyKey();
    setErrorMessage(null);
    setErrorCode(null);
    setUploadNotice(null);
    setReplayedNotice(false);
  };

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    setSelectedFile(file);
    resetIdempotencyKey();
    setErrorMessage(null);
    setErrorCode(null);
    setUploadNotice(null);
    setReplayedNotice(false);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canUpload || !selectedFile || submittingRef.current) {
      return;
    }

    if (idempotencyKeyRef.current === null) {
      idempotencyKeyRef.current = generateIdempotencyKey();
    }
    const requestKey = idempotencyKeyRef.current;

    submittingRef.current = true;
    setSubmitting(true);
    setErrorMessage(null);
    setErrorCode(null);
    setUploadNotice(null);
    setReplayedNotice(false);

    try {
      const res = await uploadDocument(
        agreementId,
        {
          kind,
          file: selectedFile,
          idempotencyKey: requestKey,
        },
        { csrfTokenFallback },
      );

      if (res.kind === "unauthenticated") {
        onUnauthenticated();
        return;
      }
      if (res.kind === "unavailable") {
        // Keep the same Idempotency-Key so retrying this exact selection replays safely.
        setErrorCode("unavailable");
        setErrorMessage(
          "The server is temporarily unavailable. Retry to safely reuse the same upload key.",
        );
        return;
      }
      if (res.kind === "error") {
        // Clear explicitly rejected/conflicting keys so a retry does not loop forever.
        if (res.code === "invalid_idempotency_key" || res.code === "idempotency_key_conflict") {
          resetIdempotencyKey();
        }
        setErrorCode(res.code);
        setErrorMessage(res.message);
        return;
      }

      // Only HTTP 202 Accepted reaches this branch.
      resetIdempotencyKey();
      setReplayedNotice(res.data.replayed);
      setUploadNotice(
        res.data.replayed
          ? `Idempotent replay: returned existing document v${res.data.data.version_no} (${res.data.data.id}).`
          : `Upload accepted (202): document v${res.data.data.version_no} queued for processing.`,
      );
      setSelectedFile(null);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      onUploaded(res.data);
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  if (!canUpload) {
    return (
      <section
        className="review-card"
        aria-label="Upload agreement document"
        data-testid="upload-readonly-notice"
      >
        <h3 className="review-card-title">Upload agreement PDF</h3>
        <p className="review-muted">
          Uploads are disabled for your role or in demo mode. You can still inspect existing
          documents using a document ID.
        </p>
      </section>
    );
  }

  return (
    <form
      className="review-card"
      onSubmit={(e) => void handleSubmit(e)}
      data-testid="upload-panel"
    >
      <div className="review-card-header">
        <h3 className="review-card-title">Upload agreement PDF</h3>
        <span className="review-badge">
          Max {MAX_UPLOAD_MB} MB · {MAX_UPLOAD_PAGES} pages
        </span>
      </div>

      <p className="review-muted">
        Select a document kind and PDF file. Encrypted PDFs, unsupported types, oversized files,
        and files over {MAX_UPLOAD_PAGES} pages are rejected by the server.
      </p>

      {uploadNotice && (
        <p
          className={`review-banner ${replayedNotice ? "review-banner-warning" : "review-banner-ok"}`}
          role="status"
          data-testid={replayedNotice ? "upload-replay-notice" : "upload-success-notice"}
        >
          {uploadNotice}
        </p>
      )}

      {errorMessage && (
        <div
          className="review-banner review-banner-error"
          role="alert"
          data-testid="upload-error"
        >
          <span>
            {errorCode && errorCode !== "unavailable" ? (
              <>
                <strong>{errorCode}</strong>: {errorMessage}
              </>
            ) : (
              errorMessage
            )}
          </span>
        </div>
      )}

      {clientHints.length > 0 && (
        <ul className="review-issues" role="status" data-testid="upload-client-hints">
          {clientHints.map((hint, idx) => (
            <li key={idx}>{hint}</li>
          ))}
        </ul>
      )}

      <div className="review-field-grid">
        <div className="review-field">
          <label htmlFor="upload-document-kind" className="review-label">
            Document kind
          </label>
          <select
            id="upload-document-kind"
            className="review-select"
            value={kind}
            disabled={submitting}
            onChange={handleKindChange}
          >
            <option value="base">base</option>
            <option value="amendment">amendment</option>
            <option value="extension">extension</option>
          </select>
        </div>

        <div className="review-field">
          <label htmlFor="upload-pdf-file" className="review-label">
            PDF file
          </label>
          <input
            ref={fileInputRef}
            id="upload-pdf-file"
            type="file"
            className="review-input"
            accept="application/pdf,.pdf"
            disabled={submitting}
            onChange={handleFileChange}
          />
        </div>
      </div>

      <div className="review-row">
        <button
          type="submit"
          className="review-btn review-btn-primary"
          disabled={!selectedFile || submitting}
        >
          {submitting ? "Uploading…" : "Upload PDF"}
        </button>
        {selectedFile && (
          <span className="review-meta">
            Selected: {selectedFile.name} ({selectedFile.size.toLocaleString()} bytes)
          </span>
        )}
      </div>
    </form>
  );
}
