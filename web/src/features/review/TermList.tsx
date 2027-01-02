import { useState } from "react";

import type { DraftEvidenceResponse, DraftTermResponse } from "../../api/rights";
import { EXACT_LOCATION_UNAVAILABLE_MESSAGE } from "../../lib/pdfGeometry";
import { ALL_TERM_CATEGORIES, type TermCategory } from "../../lib/rightsTerms";

export interface TermListProps {
  readonly terms: readonly DraftTermResponse[];
  readonly canMutate: boolean;
  readonly busyTermId: string | null;
  readonly selectedEvidenceId: string | null;
  readonly onSelectEvidence: (term: DraftTermResponse, evidence: DraftEvidenceResponse) => void;
  readonly onCreateNew: (category: TermCategory) => void;
  readonly onEdit: (term: DraftTermResponse) => void;
  readonly onSetStatus: (term: DraftTermResponse, status: "confirmed" | "rejected") => void;
}

function formatCategoryLabel(category: TermCategory): string {
  return category.replace(/_/g, " ");
}

function summarizePayload(term: DraftTermResponse): string {
  const payload = term.payload;
  const parts: string[] = [];
  if (typeof payload.effect === "string") {
    parts.push(`effect: ${payload.effect}`);
  }
  if (typeof payload.kind === "string") {
    parts.push(`kind: ${payload.kind}`);
  }
  if (typeof payload.restricted_party === "string") {
    parts.push(`party: ${payload.restricted_party}`);
  }
  return parts.join(" · ") || "See form for details";
}

function statusBadgeClass(status: DraftTermResponse["review_status"]): string {
  switch (status) {
    case "confirmed":
      return "review-badge review-badge-ok";
    case "edited":
      return "review-badge review-badge-info";
    case "rejected":
      return "review-badge review-badge-danger";
    case "proposed":
      return "review-badge review-badge-warn";
  }
}

/**
 * Displays draft terms with category filtering, independent evidence badges,
 * and per-term Edit/Confirm/Reject actions (explicitly NO "Confirm all").
 */
export function TermList({
  terms,
  canMutate,
  busyTermId,
  selectedEvidenceId,
  onSelectEvidence,
  onCreateNew,
  onEdit,
  onSetStatus,
}: TermListProps) {
  const [filterCategory, setFilterCategory] = useState<"all" | TermCategory>("all");

  const visibleTerms =
    filterCategory === "all"
      ? terms
      : terms.filter((term) => term.category === filterCategory);

  return (
    <section className="review-card" aria-label="Draft terms">
      <div className="review-card-header">
        <h2 className="review-card-title">Draft terms ({terms.length})</h2>
        {canMutate && (
          <button
            type="button"
            className="review-btn review-btn-primary review-btn-sm"
            onClick={() => onCreateNew(filterCategory === "all" ? "usage" : filterCategory)}
          >
            Add term
          </button>
        )}
      </div>

      <div className="review-field">
        <label htmlFor="term-category-filter" className="review-label">
          Filter by category
        </label>
        <select
          id="term-category-filter"
          className="review-select"
          value={filterCategory}
          onChange={(event) => setFilterCategory(event.target.value as "all" | TermCategory)}
        >
          <option value="all">All categories</option>
          {ALL_TERM_CATEGORIES.map((category) => (
            <option key={category} value={category}>
              {formatCategoryLabel(category)}
            </option>
          ))}
        </select>
      </div>

      {visibleTerms.length === 0 ? (
        <p className="review-muted" data-testid="terms-empty">
          {terms.length === 0
            ? "No draft terms recorded yet. Add a manual term from the contract text."
            : "No draft terms match the selected category."}
        </p>
      ) : (
        <ul className="review-list">
          {visibleTerms.map((term) => {
            const busy = busyTermId === term.id;
            return (
              <li key={term.id} className="review-item" data-testid={`term-item-${term.term_key}`}>
                <div className="review-card-header">
                  <div>
                    <strong>{term.term_key}</strong>{" "}
                    <span className="review-badge">{formatCategoryLabel(term.category)}</span>{" "}
                    <span className={statusBadgeClass(term.review_status)}>
                      {term.review_status}
                    </span>
                  </div>
                  <span className="review-meta">v{term.row_version}</span>
                </div>

                <p className="review-muted">{summarizePayload(term)}</p>

                {term.evidence.length === 0 ? (
                  <p className="review-meta">No evidence attached.</p>
                ) : (
                  <div className="review-list" aria-label={`Evidence for ${term.term_key}`}>
                    {term.evidence.map((ev) => {
                      const active = ev.id === selectedEvidenceId;
                      return (
                        <button
                          key={ev.id}
                          type="button"
                          className={`review-evidence-chip${
                            active ? " review-evidence-chip-active" : ""
                          }`}
                          onClick={() => onSelectEvidence(term, ev)}
                        >
                          <span className="review-row">
                            <span className="review-meta">Page {ev.page_no}</span>
                            <span
                              className={`review-badge ${
                                ev.quote_verified ? "review-badge-info" : "review-badge-warn"
                              }`}
                            >
                              {ev.quote_verified ? "Quote verified" : "Quote unverified"}
                            </span>
                            <span
                              className={`review-badge ${
                                ev.location_quality === "exact"
                                  ? "review-badge-ok"
                                  : "review-badge-warn"
                              }`}
                            >
                              {ev.location_quality === "exact"
                                ? "Exact highlight"
                                : EXACT_LOCATION_UNAVAILABLE_MESSAGE}
                            </span>
                          </span>
                          <span>“{ev.quote}”</span>
                        </button>
                      );
                    })}
                  </div>
                )}

                {canMutate && (
                  <div className="review-row">
                    <button
                      type="button"
                      className="review-btn review-btn-sm"
                      disabled={busy}
                      onClick={() => onEdit(term)}
                    >
                      Edit
                    </button>
                    {term.review_status !== "confirmed" && (
                      <button
                        type="button"
                        className="review-btn review-btn-sm"
                        disabled={busy}
                        onClick={() => onSetStatus(term, "confirmed")}
                      >
                        Confirm
                      </button>
                    )}
                    {term.review_status !== "rejected" && (
                      <button
                        type="button"
                        className="review-btn review-btn-danger review-btn-sm"
                        disabled={busy}
                        onClick={() => onSetStatus(term, "rejected")}
                      >
                        Reject
                      </button>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
