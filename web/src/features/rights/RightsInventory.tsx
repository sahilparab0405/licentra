import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";

import { listPublishedRights, type PublishedRightItemResponse } from "../../api/rights";
import { ALL_TERM_CATEGORIES, type CategoryReviewState, type TermCategory } from "../../lib/rightsTerms";
import { buildAgreementReviewPath, buildRightsPath, isUuid } from "../../lib/routes";
import "../review/ReviewWorkspace.css";

export interface StatusBadgeProps {
  readonly state: CategoryReviewState;
}

/**
 * Distinct category-state badge for published inventory rows.
 * ``unclear`` is never displayed or styled as permitted.
 */
export function StatusBadge({ state }: StatusBadgeProps) {
  if (state === "unclear") {
    return (
      <span className="review-badge review-badge-unclear" data-testid="status-badge-unclear">
        Unclear — review required
      </span>
    );
  }
  if (state === "confirmed_absent") {
    return (
      <span className="review-badge" data-testid="status-badge-confirmed-absent">
        Confirmed absent
      </span>
    );
  }
  return (
    <span className="review-badge review-badge-info" data-testid="status-badge-present">
      Present (stated)
    </span>
  );
}

export interface RightsTableProps {
  readonly items: readonly PublishedRightItemResponse[];
  readonly onOpenReview: (agreementId: string, documentId: string) => void;
}

function readEffectLabel(payload: Record<string, unknown>): string | null {
  const effect = payload.effect;
  return typeof effect === "string" && effect.trim() ? effect.trim() : null;
}

export function RightsTable({ items, onOpenReview }: RightsTableProps) {
  return (
    <div className="review-table-wrap">
      <table className="review-table" aria-label="Published rights inventory">
        <thead>
          <tr>
            <th scope="col">Category</th>
            <th scope="col">Term key</th>
            <th scope="col">Category state</th>
            <th scope="col">Version</th>
            <th scope="col">Published</th>
            <th scope="col">Evidence</th>
            <th scope="col">Action</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => {
            const effect = readEffectLabel(item.payload);
            return (
              <tr key={item.id}>
                <td>{item.category}</td>
                <td>
                  <strong>{item.term_key}</strong>
                  <div className="review-meta" title={`Agreement ID: ${item.agreement_id}`}>
                    {item.agreement_id.slice(0, 8)}…
                  </div>
                </td>
                <td>
                  <div className="review-row">
                    <StatusBadge state={item.category_state} />
                    {effect && <span className="review-badge">Effect: {effect}</span>}
                  </div>
                </td>
                <td>
                  <span>v{item.version_no}</span>
                  {item.terminated_effective_on && (
                    <div className="review-meta">Terminated {item.terminated_effective_on}</div>
                  )}
                </td>
                <td className="review-meta">{item.published_at}</td>
                <td className="review-meta">{item.evidence.length}</td>
                <td>
                  <button
                    type="button"
                    className="review-btn review-btn-sm"
                    onClick={() => onOpenReview(item.agreement_id, item.source_document_id)}
                  >
                    Open review
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export interface RightsInventoryProps {
  readonly initialAgreementId: string | null;
  readonly invalidAgreementId: boolean;
  readonly initialCategory: TermCategory | null;
  readonly routeVersion?: number;
  readonly onUnauthenticated: () => void;
  readonly onNavigate: (path: string) => void;
  readonly onBackHome: () => void;
}

export function RightsInventory({
  initialAgreementId,
  invalidAgreementId,
  initialCategory,
  routeVersion = 0,
  onUnauthenticated,
  onNavigate,
  onBackHome,
}: RightsInventoryProps) {
  const [agreementInput, setAgreementInput] = useState(initialAgreementId ?? "");
  const [categoryFilter, setCategoryFilter] = useState<TermCategory | "">(initialCategory ?? "");
  const [filterError, setFilterError] = useState<string | null>(null);

  const [items, setItems] = useState<PublishedRightItemResponse[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  const requestSeqRef = useRef(0);
  const loadMoreControllerRef = useRef<AbortController | null>(null);
  const unauthNotifiedRef = useRef(false);
  const onUnauthenticatedRef = useRef(onUnauthenticated);

  useEffect(() => {
    onUnauthenticatedRef.current = onUnauthenticated;
  }, [onUnauthenticated]);

  const notifyUnauthenticated = useCallback(() => {
    if (!unauthNotifiedRef.current) {
      unauthNotifiedRef.current = true;
      onUnauthenticatedRef.current();
    }
  }, []);

  const syncKey = `${initialAgreementId ?? ""}|${initialCategory ?? ""}|${routeVersion}`;
  const [prevSyncKey, setPrevSyncKey] = useState(syncKey);
  if (syncKey !== prevSyncKey) {
    setPrevSyncKey(syncKey);
    setAgreementInput(initialAgreementId ?? "");
    setCategoryFilter(initialCategory ?? "");
    setFilterError(null);
  }

  useEffect(() => {
    loadMoreControllerRef.current?.abort();
    loadMoreControllerRef.current = null;
    const seq = ++requestSeqRef.current;
    const controller = new AbortController();
    let active = true;

    async function load(): Promise<void> {
      setLoading(true);
      setLoadingMore(false);
      setError(null);
      try {
        const res = await listPublishedRights(
          {
            agreementId: initialAgreementId,
            category: initialCategory,
          },
          controller.signal,
        );
        if (!active || seq !== requestSeqRef.current) {
          return;
        }
        if (res.kind === "unauthenticated") {
          notifyUnauthenticated();
          return;
        }
        if (res.kind === "unavailable") {
          setItems([]);
          setNextCursor(null);
          setError("The server is temporarily unavailable. Please retry.");
          setLoading(false);
          return;
        }
        if (res.kind === "error") {
          setItems([]);
          setNextCursor(null);
          setError(res.message);
          setLoading(false);
          return;
        }
        setItems(res.data.items);
        setNextCursor(res.data.next_cursor);
        setLoading(false);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        if (active && seq === requestSeqRef.current) {
          setItems([]);
          setNextCursor(null);
          setError("Unable to load published rights inventory.");
          setLoading(false);
        }
      }
    }

    void load();
    return () => {
      active = false;
      controller.abort();
      loadMoreControllerRef.current?.abort();
      loadMoreControllerRef.current = null;
    };
  }, [initialAgreementId, initialCategory, reloadNonce, notifyUnauthenticated]);

  const handleApplyFilters = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = agreementInput.trim();
    if (trimmed && !isUuid(trimmed)) {
      setFilterError("Enter a valid UUID agreement identifier.");
      return;
    }
    setFilterError(null);
    onNavigate(
      buildRightsPath({
        agreementId: trimmed || null,
        category: categoryFilter || null,
      }),
    );
  };

  const handleClearFilters = () => {
    setAgreementInput("");
    setCategoryFilter("");
    setFilterError(null);
    onNavigate(buildRightsPath());
  };

  const handleLoadMore = async () => {
    if (!nextCursor || loading || loadingMore) {
      return;
    }
    loadMoreControllerRef.current?.abort();
    const controller = new AbortController();
    loadMoreControllerRef.current = controller;
    const seq = ++requestSeqRef.current;
    const cursorToLoad = nextCursor;

    setLoadingMore(true);
    setError(null);
    try {
      const res = await listPublishedRights(
        {
          agreementId: initialAgreementId,
          category: initialCategory,
          cursor: cursorToLoad,
        },
        controller.signal,
      );
      if (seq !== requestSeqRef.current) {
        return;
      }
      if (res.kind === "unauthenticated") {
        notifyUnauthenticated();
        return;
      }
      if (res.kind === "unavailable") {
        setError("The server is temporarily unavailable. Please retry.");
        setLoadingMore(false);
        return;
      }
      if (res.kind === "error") {
        setError(res.message);
        setLoadingMore(false);
        return;
      }
      setItems((prev) => [...prev, ...res.data.items]);
      setNextCursor(res.data.next_cursor);
      setLoadingMore(false);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      if (seq === requestSeqRef.current) {
        setError("Unable to load more published rights.");
        setLoadingMore(false);
      }
    } finally {
      if (loadMoreControllerRef.current === controller) {
        loadMoreControllerRef.current = null;
      }
    }
  };

  return (
    <div className="review-workspace" data-testid="rights-inventory">
      <header className="review-header">
        <div className="review-header-main">
          <h2 className="review-title">Rights inventory</h2>
          <p className="review-subtitle">
            Latest published immutable terms per agreement. Unclear states require review and are
            never treated as permitted.
          </p>
        </div>
        <div className="review-header-actions">
          <button type="button" className="review-btn" onClick={onBackHome}>
            Back home
          </button>
        </div>
      </header>

      {invalidAgreementId && (
        <p className="review-banner review-banner-warning" role="alert">
          The agreementId parameter in the URL is not a valid UUID.
        </p>
      )}

      <form className="review-card review-filter-bar" onSubmit={handleApplyFilters}>
        <div className="review-field">
          <label htmlFor="rights-filter-agreement" className="review-label">
            Agreement ID
          </label>
          <input
            id="rights-filter-agreement"
            type="text"
            className="review-input"
            placeholder="All agreements (or paste UUID)"
            value={agreementInput}
            onChange={(event) => setAgreementInput(event.target.value)}
          />
        </div>
        <div className="review-field">
          <label htmlFor="rights-filter-category" className="review-label">
            Category
          </label>
          <select
            id="rights-filter-category"
            className="review-select"
            value={categoryFilter}
            onChange={(event) => setCategoryFilter(event.target.value as TermCategory | "")}
          >
            <option value="">All categories</option>
            {ALL_TERM_CATEGORIES.map((category) => (
              <option key={category} value={category}>
                {category}
              </option>
            ))}
          </select>
        </div>
        <div className="review-row">
          <button type="submit" className="review-btn review-btn-primary">
            Apply filters
          </button>
          <button type="button" className="review-btn" onClick={handleClearFilters}>
            Clear
          </button>
        </div>
      </form>

      {filterError && (
        <p className="review-banner review-banner-error" role="alert">
          {filterError}
        </p>
      )}

      {error && (
        <div className="review-banner review-banner-error" role="alert">
          <span>{error}</span>
          <button
            type="button"
            className="review-btn review-btn-sm"
            onClick={() => setReloadNonce((n) => n + 1)}
          >
            Retry
          </button>
        </div>
      )}

      <section className="review-card">
        {loading ? (
          <p className="review-muted" role="status" aria-live="polite">
            Loading published rights…
          </p>
        ) : items.length === 0 && !error ? (
          <p className="review-muted">No published rights match the current filters.</p>
        ) : items.length > 0 ? (
          <RightsTable
            items={items}
            onOpenReview={(agreementId, documentId) =>
              onNavigate(buildAgreementReviewPath(agreementId, documentId))
            }
          />
        ) : null}

        {nextCursor && !loading && (
          <div className="review-row">
            <button
              type="button"
              className="review-btn"
              disabled={loadingMore}
              onClick={() => void handleLoadMore()}
            >
              {loadingMore ? "Loading…" : "Load more"}
            </button>
          </div>
        )}
      </section>
    </div>
  );
}
