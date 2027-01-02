import { useMemo, useState } from "react";

import type { CategoryReviewResponse, DraftTermResponse } from "../../api/rights";
import {
  ALL_TERM_CATEGORIES,
  type CategoryReviewState,
  type TermCategory,
} from "../../lib/rightsTerms";

export interface CategoryChecklistProps {
  readonly terms: readonly DraftTermResponse[];
  readonly reviews: readonly CategoryReviewResponse[];
  readonly canMutate: boolean;
  readonly savingCategory: TermCategory | null;
  readonly serverError: string | null;
  readonly onSave: (
    category: TermCategory,
    state: CategoryReviewState,
    note: string | null,
  ) => Promise<void>;
}

const REVIEW_STATES: readonly CategoryReviewState[] = [
  "present",
  "confirmed_absent",
  "unclear",
];

function formatCategoryLabel(category: TermCategory): string {
  return category.replace(/_/g, " ");
}

/** Seven-category mandatory review checklist (`present`, `confirmed_absent`, `unclear`). */
export function CategoryChecklist({
  terms,
  reviews,
  canMutate,
  savingCategory,
  serverError,
  onSave,
}: CategoryChecklistProps) {
  const [draftEdits, setDraftEdits] = useState<
    Partial<Record<TermCategory, { state: CategoryReviewState; note: string }>>
  >({});

  const reviewByCategory = useMemo(() => {
    const map = new Map<TermCategory, CategoryReviewResponse>();
    for (const review of reviews) {
      map.set(review.category, review);
    }
    return map;
  }, [reviews]);

  const countByCategory = useMemo(() => {
    const map = new Map<TermCategory, number>();
    for (const term of terms) {
      map.set(term.category, (map.get(term.category) ?? 0) + 1);
    }
    return map;
  }, [terms]);

  return (
    <section className="review-card" aria-label="Category checklist">
      <div className="review-card-header">
        <h2 className="review-card-title">Category checklist</h2>
        <span className="review-meta">
          {reviews.length} of {ALL_TERM_CATEGORIES.length} answered
        </span>
      </div>

      {serverError && (
        <p className="review-banner review-banner-error" role="alert">
          {serverError}
        </p>
      )}

      <ul className="review-list">
        {ALL_TERM_CATEGORIES.map((category) => {
          const saved = reviewByCategory.get(category);
          const edit = draftEdits[category];
          const selectedState: CategoryReviewState = edit?.state ?? saved?.state ?? "unclear";
          const noteValue = edit?.note ?? saved?.note ?? "";
          const termCount = countByCategory.get(category) ?? 0;
          const busy = savingCategory === category;

          return (
            <li key={category} className="review-item" data-testid={`checklist-${category}`}>
              <div className="review-card-header">
                <div>
                  <strong>{formatCategoryLabel(category)}</strong>{" "}
                  <span className="review-meta">({termCount} terms)</span>
                </div>
                <span
                  className={`review-badge ${
                    saved ? "review-badge-info" : "review-badge-warn"
                  }`}
                >
                  {saved ? saved.state : "Unreviewed"}
                </span>
              </div>

              {canMutate ? (
                <div className="review-field-grid">
                  <div className="review-field">
                    <label htmlFor={`checklist-state-${category}`} className="review-label">
                      State
                    </label>
                    <select
                      id={`checklist-state-${category}`}
                      className="review-select"
                      value={selectedState}
                      disabled={busy}
                      onChange={(event) => {
                        const nextState = event.target.value as CategoryReviewState;
                        setDraftEdits((prev) => ({
                          ...prev,
                          [category]: { state: nextState, note: noteValue },
                        }));
                      }}
                    >
                      {REVIEW_STATES.map((stateOption) => (
                        <option key={stateOption} value={stateOption}>
                          {stateOption}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div className="review-field">
                    <label htmlFor={`checklist-note-${category}`} className="review-label">
                      Note (optional)
                    </label>
                    <input
                      id={`checklist-note-${category}`}
                      type="text"
                      className="review-input"
                      value={noteValue}
                      disabled={busy}
                      onChange={(event) => {
                        const nextNote = event.target.value;
                        setDraftEdits((prev) => ({
                          ...prev,
                          [category]: { state: selectedState, note: nextNote },
                        }));
                      }}
                    />
                  </div>

                  <div className="review-field" style={{ justifyContent: "flex-end" }}>
                    <button
                      type="button"
                      className="review-btn review-btn-primary review-btn-sm"
                      disabled={busy}
                      onClick={() => {
                        const normalizedNote = noteValue.trim() || null;
                        void onSave(category, selectedState, normalizedNote);
                      }}
                    >
                      {busy ? "Saving…" : "Save"}
                    </button>
                  </div>
                </div>
              ) : (
                saved?.note && <p className="review-muted">{saved.note}</p>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
