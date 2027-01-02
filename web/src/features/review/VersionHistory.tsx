import type { RightsVersionResponse } from "../../api/rights";
import { ALL_TERM_CATEGORIES, type CategoryReviewState } from "../../lib/rightsTerms";

export interface VersionHistoryProps {
  readonly versions: readonly RightsVersionResponse[];
  readonly loading: boolean;
  readonly error: string | null;
  readonly onRetry: () => void;
}

function categoryStateBadgeClass(state: CategoryReviewState): string {
  switch (state) {
    case "present":
      return "review-badge review-badge-info";
    case "confirmed_absent":
      return "review-badge";
    case "unclear":
      return "review-badge review-badge-unclear";
  }
}

function categoryStateLabel(state: CategoryReviewState): string {
  switch (state) {
    case "present":
      return "present";
    case "confirmed_absent":
      return "confirmed absent";
    case "unclear":
      return "unclear — review required";
  }
}

export function VersionHistory({ versions, loading, error, onRetry }: VersionHistoryProps) {
  return (
    <section className="review-card" aria-label="Published version history" data-testid="version-history">
      <div className="review-card-header">
        <h3 className="review-card-title">Published versions (immutable)</h3>
        <button
          type="button"
          className="review-btn review-btn-sm"
          disabled={loading}
          onClick={onRetry}
        >
          {loading ? "Loading…" : "Refresh"}
        </button>
      </div>

      {error && (
        <div className="review-banner review-banner-error" role="alert">
          <span>{error}</span>
          <button type="button" className="review-btn review-btn-sm" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}

      {loading && versions.length === 0 ? (
        <p className="review-muted" role="status" aria-live="polite">
          Loading published versions…
        </p>
      ) : versions.length === 0 && !error ? (
        <p className="review-muted">No published versions yet.</p>
      ) : (
        <ul className="review-list">
          {versions.map((version) => {
            const termKeyById = new Map<string, string>();
            for (const term of version.terms) {
              termKeyById.set(term.id, term.term_key);
            }
            return (
              <li
                key={version.id}
                className="review-item"
                data-testid={`rights-version-v${version.version_no}`}
              >
                <div className="review-card-header">
                  <strong>Version v{version.version_no}</strong>
                  <div className="review-row">
                    <span className="review-badge">Immutable snapshot</span>
                    {version.terminated_effective_on && (
                      <span className="review-badge review-badge-danger">
                        Terminated {version.terminated_effective_on}
                      </span>
                    )}
                  </div>
                </div>

                <div className="review-version-meta">
                  <span>Published: {version.published_at}</span>
                  <span>
                    Reviewed documents:{" "}
                    {version.reviewed_document_ids.length > 0
                      ? version.reviewed_document_ids.join(", ")
                      : "none"}
                  </span>
                </div>

                <div className="review-row" aria-label={`Category states for v${version.version_no}`}>
                  {ALL_TERM_CATEGORIES.map((category) => {
                    const state = version.category_states[category];
                    return (
                      <span key={category} className={categoryStateBadgeClass(state)}>
                        {category}: {categoryStateLabel(state)}
                      </span>
                    );
                  })}
                </div>

                <div>
                  <span className="review-label">Terms ({version.terms.length})</span>
                  {version.terms.length === 0 ? (
                    <p className="review-muted">No active terms in this version.</p>
                  ) : (
                    <ul className="review-list">
                      {version.terms.map((term) => (
                        <li key={term.id} className="review-block">
                          <div className="review-card-header">
                            <span>
                              <strong>{term.term_key}</strong> · {term.category} (v
                              {term.schema_version})
                            </span>
                            <span
                              className="review-meta"
                              title={`Payload SHA-256: ${term.payload_hash}`}
                            >
                              hash {term.payload_hash.slice(0, 10)}…
                            </span>
                          </div>
                          <span className="review-meta">
                            Source document: {term.source_document_id}
                          </span>
                          {term.evidence.length > 0 && (
                            <ul className="review-list">
                              {term.evidence.map((ev) => (
                                <li key={ev.id} className="review-meta">
                                  p.{ev.page_no} · “{ev.quote}” · {ev.location_quality} ·{" "}
                                  {ev.quote_verified ? "verified" : "unverified"}
                                </li>
                              ))}
                            </ul>
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                {version.relations.length > 0 && (
                  <div>
                    <span className="review-label">Relations ({version.relations.length})</span>
                    <ul className="review-list">
                      {version.relations.map((rel) => {
                        const fromLabel = termKeyById.get(rel.from_term_id) ?? rel.from_term_id;
                        const toLabel = termKeyById.get(rel.to_term_id) ?? rel.to_term_id;
                        return (
                          <li key={rel.id} className="review-meta">
                            {fromLabel} <strong>{rel.relation}</strong> {toLabel}
                            {rel.effective_from ? ` (from ${rel.effective_from})` : ""}
                          </li>
                        );
                      })}
                    </ul>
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
