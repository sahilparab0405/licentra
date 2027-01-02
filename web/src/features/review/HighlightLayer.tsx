import { useEffect, useMemo } from "react";

import {
  projectRegionsToViewport,
  type EvidenceHighlightResult,
  type ExtraRotation,
  type ViewportSize,
} from "../../lib/pdfGeometry";

export interface HighlightLayerProps {
  readonly pageNo: number;
  readonly highlight: EvidenceHighlightResult | null;
  readonly viewport: ViewportSize | null;
  readonly extraRotation?: ExtraRotation;
  readonly viewportForPage?: (pageNo: number) => ViewportSize | null;
  readonly onPendingPagesChange?: (pendingPageNos: readonly number[]) => void;
}

/**
 * Pure CSS-pixel evidence highlight overlay using T15-A geometry projection.
 *
 * - Positions rectangles strictly in CSS viewport pixels (never canvas device pixels).
 * - Renders zero rectangles when ``highlight`` is null or ``locationQuality === "page_only"``.
 * - Reports unresolved pages explicitly via ``onPendingPagesChange`` (never silently dropped).
 */
export function HighlightLayer({
  pageNo,
  highlight,
  viewport,
  extraRotation = 0,
  viewportForPage,
  onPendingPagesChange,
}: HighlightLayerProps) {
  const projected = useMemo(() => {
    if (!highlight || highlight.locationQuality !== "exact") {
      return null;
    }
    const resolveViewport =
      viewportForPage ?? ((targetPage: number) => (targetPage === pageNo ? viewport : null));
    return projectRegionsToViewport(highlight.regions, resolveViewport, extraRotation);
  }, [highlight, pageNo, viewport, extraRotation, viewportForPage]);

  const pendingPageNos = projected ? projected.pendingPageNos : [];
  const pendingKey = pendingPageNos.join(",");

  useEffect(() => {
    if (!onPendingPagesChange) {
      return;
    }
    onPendingPagesChange(pendingPageNos);
    // pendingKey captures exact deterministic sorted/deduplicated page list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onPendingPagesChange, pendingKey]);

  if (!projected || projected.locationQuality !== "exact") {
    return (
      <div
        className="pdf-highlight-layer"
        data-testid="highlight-layer"
        data-location-quality={highlight ? "page_only" : "none"}
        aria-hidden="true"
      />
    );
  }

  const pageRects = projected.regions
    .filter((region) => region.page === pageNo)
    .flatMap((region) => region.rects);

  return (
    <div
      className="pdf-highlight-layer"
      data-testid="highlight-layer"
      data-location-quality="exact"
      data-pending-pages={pendingKey}
      aria-hidden="true"
    >
      {pageRects.map((rect, index) => (
        <div
          key={`${pageNo}-${index}-${rect.left}-${rect.top}`}
          className="pdf-highlight-rect"
          data-testid="highlight-rect"
          style={{
            left: `${rect.left}px`,
            top: `${rect.top}px`,
            width: `${rect.width}px`,
            height: `${rect.height}px`,
          }}
        />
      ))}
    </div>
  );
}
