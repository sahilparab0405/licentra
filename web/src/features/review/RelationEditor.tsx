import { type FormEvent, useMemo, useState } from "react";

import type {
  DraftRelationCreateBody,
  DraftRelationResponse,
  DraftTermResponse,
} from "../../api/rights";
import {
  validateRelationInput,
  type RelationEndpointSummary,
  type RelationKind,
  type ValidationIssue,
} from "../../lib/rightsTerms";

export interface RelationEditorProps {
  readonly terms: readonly DraftTermResponse[];
  readonly relations: readonly DraftRelationResponse[];
  readonly canMutate: boolean;
  readonly submitting: boolean;
  readonly deletingId: string | null;
  readonly serverError: string | null;
  readonly onCreate: (body: DraftRelationCreateBody) => Promise<boolean>;
  readonly onDelete: (relationId: string) => Promise<void>;
}

const RELATION_KINDS: readonly RelationKind[] = ["replaces", "exception_to", "contradicts"];

/** Manages same-agreement draft relations (`replaces`, `exception_to`, `contradicts`). */
export function RelationEditor({
  terms,
  relations,
  canMutate,
  submitting,
  deletingId,
  serverError,
  onCreate,
  onDelete,
}: RelationEditorProps) {
  const [fromKey, setFromKey] = useState("");
  const [toKey, setToKey] = useState("");
  const [relation, setRelation] = useState<RelationKind>("replaces");
  const [effectiveFrom, setEffectiveFrom] = useState("");
  const [issues, setIssues] = useState<ValidationIssue[]>([]);

  const termsByKey = useMemo(() => {
    const map = new Map<string, RelationEndpointSummary>();
    for (const term of terms) {
      map.set(term.term_key, { category: term.category, payload: term.payload });
    }
    return map;
  }, [terms]);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const candidate: DraftRelationCreateBody = {
      from_term_key: fromKey.trim(),
      to_term_key: toKey.trim(),
      relation,
      effective_from: relation === "replaces" && effectiveFrom.trim() ? effectiveFrom.trim() : null,
    };
    const nextIssues = validateRelationInput(candidate, termsByKey);
    if (nextIssues.length > 0) {
      setIssues(nextIssues);
      return;
    }
    setIssues([]);
    const ok = await onCreate(candidate);
    if (ok) {
      setFromKey("");
      setToKey("");
      setEffectiveFrom("");
    }
  };

  return (
    <section className="review-card" aria-label="Draft relations">
      <div className="review-card-header">
        <h2 className="review-card-title">Relations ({relations.length})</h2>
      </div>

      {relations.length === 0 ? (
        <p className="review-muted" data-testid="relations-empty">
          No draft relations recorded yet.
        </p>
      ) : (
        <ul className="review-list">
          {relations.map((rel) => (
            <li key={rel.id} className="review-item">
              <div className="review-card-header">
                <div>
                  <strong>{rel.from_term_key}</strong>{" "}
                  <span className="review-badge">{rel.relation}</span>{" "}
                  <strong>{rel.to_term_key}</strong>
                  {rel.effective_from && (
                    <span className="review-meta"> (from {rel.effective_from})</span>
                  )}
                </div>
                {canMutate && (
                  <button
                    type="button"
                    className="review-btn review-btn-danger review-btn-sm"
                    disabled={deletingId === rel.id}
                    onClick={() => void onDelete(rel.id)}
                  >
                    {deletingId === rel.id ? "Deleting…" : "Delete"}
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      {canMutate && (
        <form className="review-card" onSubmit={(event) => void handleSubmit(event)}>
          <h3 className="review-card-title">Add relation</h3>
          {terms.length < 2 ? (
            <p className="review-muted">Add at least two draft terms before linking relations.</p>
          ) : (
            <>
              {serverError && (
                <p className="review-banner review-banner-error" role="alert">
                  {serverError}
                </p>
              )}
              {issues.length > 0 && (
                <ul className="review-issues" role="alert">
                  {issues.map((issue, idx) => (
                    <li key={`${issue.field}-${idx}`}>{issue.message}</li>
                  ))}
                </ul>
              )}

              <div className="review-field-grid">
                <div className="review-field">
                  <label htmlFor="relation-from" className="review-label">
                    From term
                  </label>
                  <select
                    id="relation-from"
                    className="review-select"
                    value={fromKey}
                    onChange={(event) => setFromKey(event.target.value)}
                    disabled={submitting}
                  >
                    <option value="">Select source term</option>
                    {terms.map((term) => (
                      <option key={term.id} value={term.term_key}>
                        {term.term_key} ({term.category})
                      </option>
                    ))}
                  </select>
                </div>

                <div className="review-field">
                  <label htmlFor="relation-kind" className="review-label">
                    Relation
                  </label>
                  <select
                    id="relation-kind"
                    className="review-select"
                    value={relation}
                    onChange={(event) => {
                      const next = event.target.value as RelationKind;
                      setRelation(next);
                      if (next !== "replaces") {
                        setEffectiveFrom("");
                      }
                    }}
                    disabled={submitting}
                  >
                    {RELATION_KINDS.map((kind) => (
                      <option key={kind} value={kind}>
                        {kind}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="review-field">
                  <label htmlFor="relation-to" className="review-label">
                    To term
                  </label>
                  <select
                    id="relation-to"
                    className="review-select"
                    value={toKey}
                    onChange={(event) => setToKey(event.target.value)}
                    disabled={submitting}
                  >
                    <option value="">Select target term</option>
                    {terms.map((term) => (
                      <option key={term.id} value={term.term_key}>
                        {term.term_key} ({term.category})
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              {relation === "replaces" && (
                <div className="review-field">
                  <label htmlFor="relation-effective-from" className="review-label">
                    Effective from (optional)
                  </label>
                  <input
                    id="relation-effective-from"
                    type="date"
                    className="review-input"
                    value={effectiveFrom}
                    onChange={(event) => setEffectiveFrom(event.target.value)}
                    disabled={submitting}
                  />
                </div>
              )}

              <div>
                <button
                  type="submit"
                  className="review-btn review-btn-primary"
                  disabled={submitting}
                >
                  {submitting ? "Adding…" : "Add relation"}
                </button>
              </div>
            </>
          )}
        </form>
      )}
    </section>
  );
}
