import { type FormEvent, useState } from "react";

import type {
  CategoryReviewResponse,
  DraftTermResponse,
  PublishGateError,
  RightsVersionResponse,
} from "../../api/rights";
import { ALL_TERM_CATEGORIES } from "../../lib/rightsTerms";

export type PublishOutcome = "published" | "conflict" | "error";

export interface PublishPanelProps {
  readonly terms: readonly DraftTermResponse[];
  readonly reviews: readonly CategoryReviewResponse[];
  readonly canMutate: boolean;
  readonly publishing: boolean;
  readonly publishError: string | null;
  readonly publishGateErrors: readonly PublishGateError[];
  readonly lastPublished: RightsVersionResponse | null;
  readonly onPublish: (terminatedEffectiveOn: string | null) => Promise<PublishOutcome>;
}

export function PublishPanel({
  terms,
  reviews,
  canMutate,
  publishing,
  publishError,
  publishGateErrors,
  lastPublished,
  onPublish,
}: PublishPanelProps) {
  const [terminatedEffectiveOn, setTerminatedEffectiveOn] = useState("");
  const [confirmed, setConfirmed] = useState(false);

  const activeCount = terms.filter((t) => t.review_status !== "rejected").length;
  const rejectedCount = terms.length - activeCount;
  const unclearCount = reviews.filter((r) => r.state === "unclear").length;
  const totalCategories = ALL_TERM_CATEGORIES.length;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canMutate || !confirmed || publishing) {
      return;
    }
    const trimmedDate = terminatedEffectiveOn.trim();
    const outcome = await onPublish(trimmedDate || null);
    if (outcome === "published") {
      setConfirmed(false);
      setTerminatedEffectiveOn("");
    } else if (outcome === "conflict") {
      // Force fresh explicit confirmation against the reloaded snapshot while preserving date input.
      setConfirmed(false);
    }
  };

  if (!canMutate) {
    return (
      <section
        className="review-card"
        aria-label="Publish rights version"
        data-testid="publish-readonly-notice"
      >
        <h3 className="review-card-title">Publish immutable version</h3>
        <p className="review-muted">
          Read-only access: only an organization owner or rights reviewer can publish a new
          immutable rights version.
        </p>
      </section>
    );
  }

  return (
    <form className="review-card" onSubmit={(e) => void handleSubmit(e)} data-testid="publish-panel">
      <div className="review-card-header">
        <h3 className="review-card-title">Publish immutable version</h3>
        <span className="review-badge">
          {reviews.length}/{totalCategories} categories
        </span>
      </div>

      <p className="review-muted">
        Publishing atomically snapshots all active draft terms ({activeCount} active, {rejectedCount}{" "}
        rejected excluded), relations, verified evidence, and category states into a new immutable
        version.
      </p>

      {unclearCount > 0 && (
        <p className="review-banner review-banner-warning" role="status">
          {unclearCount} {unclearCount === 1 ? "category is" : "categories are"} marked{" "}
          <strong>unclear</strong>. Published unclear states are preserved and never treated as
          permitted.
        </p>
      )}

      {lastPublished && (
        <p className="review-banner review-banner-ok" role="status" data-testid="publish-success">
          Published immutable version v{lastPublished.version_no} ({lastPublished.published_at}).
        </p>
      )}

      {publishError && (
        <div className="review-banner review-banner-error" role="alert" data-testid="publish-error">
          <span>{publishError}</span>
        </div>
      )}

      {publishGateErrors.length > 0 && (
        <ul className="review-issues" role="alert" data-testid="publish-gate-errors">
          {publishGateErrors.map((err, index) => (
            <li key={`${err.code}-${err.category ?? ""}-${err.term_key ?? ""}-${index}`}>
              <strong>{err.code}</strong>
              {err.category ? ` [${err.category}]` : ""}
              {err.term_key ? ` (${err.term_key})` : ""}: {err.message}
            </li>
          ))}
        </ul>
      )}

      <div className="review-field">
        <label htmlFor="publish-terminated-on" className="review-label">
          Terminated effective on (optional)
        </label>
        <input
          id="publish-terminated-on"
          type="date"
          className="review-input"
          value={terminatedEffectiveOn}
          disabled={publishing}
          onChange={(event) => setTerminatedEffectiveOn(event.target.value)}
        />
      </div>

      <label className="review-checkbox-label" htmlFor="publish-confirm-checkbox">
        <input
          id="publish-confirm-checkbox"
          type="checkbox"
          checked={confirmed}
          disabled={publishing}
          onChange={(event) => setConfirmed(event.target.checked)}
        />
        <span>I confirm this snapshot should be published as an immutable version.</span>
      </label>

      <div className="review-row">
        <button
          type="submit"
          className="review-btn review-btn-primary"
          disabled={!confirmed || publishing}
        >
          {publishing ? "Publishing…" : "Publish version"}
        </button>
      </div>
    </form>
  );
}
