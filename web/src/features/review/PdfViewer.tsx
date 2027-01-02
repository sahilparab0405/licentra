import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent } from "react";

import { fetchDocumentFile, type DocumentResult } from "../../api/documents";
import {
  EXACT_LOCATION_UNAVAILABLE_MESSAGE,
  normalizeExtraRotation,
  resolveEvidenceHighlight,
  viewportRectToCanonical,
  type EvidenceHighlightInput,
  type ExtraRotation,
  type NormalizedRect,
  type ViewportRect,
  type ViewportSize,
} from "../../lib/pdfGeometry";
import { HighlightLayer } from "./HighlightLayer";
import {
  computeTotalRotation,
  isRenderingCancelledError,
  loadPdfDocument,
  type PdfDocumentHandle,
  type PdfDocumentLoader,
  type PdfRenderTask,
  type PdfTextItem,
} from "./pdfLoader";
import "./PdfViewer.css";

const MIN_SCALE = 0.5;
const MAX_SCALE = 3.0;
const SCALE_STEP = 0.25;

export interface ManualEvidenceSelection {
  readonly pageNo: number;
  readonly rect: NormalizedRect;
  readonly selectedText: string;
  readonly geometryVersion: string | null;
}

export interface PdfViewerProps {
  readonly documentId: string;
  readonly evidence?: EvidenceHighlightInput | null;
  readonly pageGeometryVersion?: string | null;
  readonly initialPage?: number;
  readonly initialScale?: number;
  readonly initialExtraRotation?: ExtraRotation;
  readonly enableManualSelection?: boolean;
  readonly onManualSelection?: (selection: ManualEvidenceSelection) => void;
  readonly onPageChange?: (pageNo: number) => void;
  readonly pdfBytesLoader?: (
    documentId: string,
    signal: AbortSignal,
  ) => Promise<DocumentResult<Uint8Array>>;
  readonly pdfLoader?: PdfDocumentLoader;
}

type ViewerStatus = "loading" | "ready" | "error";
type SearchAidStatus = "idle" | "matched" | "not_found";

interface DragState {
  readonly startX: number;
  readonly startY: number;
  readonly currentX: number;
  readonly currentY: number;
}

interface LoadState {
  readonly key: string;
  readonly status: ViewerStatus;
  readonly errorMessage: string | null;
  readonly doc: PdfDocumentHandle | null;
  readonly numPages: number;
}

interface RenderState {
  readonly key: string;
  readonly viewport: ViewportSize | null;
  readonly textItems: readonly PdfTextItem[];
  readonly errorMessage: string | null;
}

function normalizeSearchText(raw: string): string {
  return raw
    .replace(/[\u2018\u2019]/g, "'")
    .replace(/[\u201C\u201D]/g, '"')
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
}

function buildSelectionRect(drag: DragState): ViewportRect {
  const left = Math.min(drag.startX, drag.currentX);
  const top = Math.min(drag.startY, drag.currentY);
  const width = Math.abs(drag.currentX - drag.startX);
  const height = Math.abs(drag.currentY - drag.startY);
  return { left, top, width, height };
}

function extractTextInRect(items: readonly PdfTextItem[], pxRect: ViewportRect): string {
  const rx1 = pxRect.left + pxRect.width;
  const ry1 = pxRect.top + pxRect.height;
  const matches: string[] = [];
  for (const item of items) {
    const ix1 = item.left + item.width;
    const iy1 = item.top + item.height;
    const overlapsX =
      item.width > 0
        ? item.left < rx1 && ix1 > pxRect.left
        : item.left >= pxRect.left && item.left <= rx1;
    const overlapsY =
      item.height > 0
        ? item.top < ry1 && iy1 > pxRect.top
        : item.top >= pxRect.top && item.top <= ry1;
    if (overlapsX && overlapsY && item.str.trim()) {
      matches.push(item.str.trim());
    }
  }
  return matches.join(" ").replace(/\s+/g, " ").trim();
}

function clampScale(raw: number): number {
  if (!Number.isFinite(raw)) {
    return 1;
  }
  return Math.min(MAX_SCALE, Math.max(MIN_SCALE, raw));
}

function clampPageNo(raw: number, numPages: number): number {
  if (!Number.isInteger(raw) || raw < 1) {
    return 1;
  }
  return numPages > 0 ? Math.min(raw, numPages) : raw;
}

/**
 * PDF.js document viewer with CSS-pixel evidence highlighting, M4-4 fallback,
 * best-effort text-layer search, and opt-in manual evidence selection.
 *
 * Security & correctness:
 * - Never passes backend URLs to PDF.js; loads bytes via same-origin fetch.
 * - Never draws guessed rectangles or sets quoteVerified = true on the client.
 * - Distinguishes loading viewports from persistent fetch/parse/render errors.
 */
export function PdfViewer({
  documentId,
  evidence = null,
  pageGeometryVersion = null,
  initialPage = 1,
  initialScale = 1,
  initialExtraRotation = 0,
  enableManualSelection = false,
  onManualSelection,
  onPageChange,
  pdfBytesLoader = fetchDocumentFile,
  pdfLoader = loadPdfDocument,
}: PdfViewerProps) {
  const [retryCount, setRetryCount] = useState(0);
  const loadKey = `${documentId}:${retryCount}`;

  const [loadState, setLoadState] = useState<LoadState>({
    key: "",
    status: "loading",
    errorMessage: null,
    doc: null,
    numPages: 0,
  });

  const [pageOverride, setPageOverride] = useState<{
    readonly evidencePage: number | undefined;
    readonly pageNo: number;
  }>({
    evidencePage: evidence?.pageNo,
    pageNo: Number.isInteger(initialPage) && initialPage >= 1 ? initialPage : 1,
  });

  // Reset user page override synchronously when evidence.pageNo prop changes.
  const evidencePage = evidence?.pageNo;
  let requestedPage = pageOverride.pageNo;
  if (evidencePage !== pageOverride.evidencePage) {
    requestedPage =
      evidencePage !== undefined && Number.isInteger(evidencePage) && evidencePage >= 1
        ? evidencePage
        : pageOverride.pageNo;
  }

  const [scale, setScale] = useState(() => clampScale(initialScale));
  const [extraRotation, setExtraRotation] = useState<ExtraRotation>(
    () => normalizeExtraRotation(initialExtraRotation) ?? 0,
  );
  const [renderState, setRenderState] = useState<RenderState>({
    key: "",
    viewport: null,
    textItems: [],
    errorMessage: null,
  });
  const [pendingPageNos, setPendingPageNos] = useState<readonly number[]>([]);
  const [selectionMode, setSelectionMode] = useState(false);
  const [dragState, setDragState] = useState<DragState | null>(null);
  const [selectionError, setSelectionError] = useState<string | null>(null);

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const overlayRef = useRef<HTMLDivElement | null>(null);
  const renderTaskRef = useRef<PdfRenderTask | null>(null);
  const loadSeqRef = useRef(0);
  const renderSeqRef = useRef(0);

  const isCurrentLoad = loadState.key === loadKey;
  const pdfDoc = isCurrentLoad ? loadState.doc : null;
  const numPages = isCurrentLoad ? loadState.numPages : 0;
  const pageNo = clampPageNo(requestedPage, numPages);
  const renderKey = `${loadKey}:${pageNo}:${scale}:${extraRotation}`;
  const isCurrentRender = renderState.key === renderKey;
  const renderError = isCurrentRender ? renderState.errorMessage : null;
  const status: ViewerStatus = !isCurrentLoad
    ? "loading"
    : renderError
      ? "error"
      : loadState.status;
  const errorMessage = !isCurrentLoad
    ? null
    : renderError ?? loadState.errorMessage;
  const displayedViewport =
    status === "ready" && isCurrentRender ? renderState.viewport : null;
  const activeTextItems = useMemo(
    () => (isCurrentRender ? renderState.textItems : []),
    [isCurrentRender, renderState.textItems],
  );

  const highlight = useMemo(
    () => (evidence ? resolveEvidenceHighlight(evidence) : null),
    [evidence],
  );

  // Derive best-effort text-layer search aid for page_only evidence (never alters locationQuality).
  const searchAidStatus: SearchAidStatus = useMemo(() => {
    if (
      status !== "ready" ||
      !displayedViewport ||
      !highlight ||
      highlight.locationQuality !== "page_only" ||
      !highlight.shouldSearchTextLayer
    ) {
      return "idle";
    }
    const needle = normalizeSearchText(highlight.quote);
    const haystack = normalizeSearchText(activeTextItems.map((item) => item.str).join(" "));
    return needle && haystack.includes(needle) ? "matched" : "not_found";
  }, [status, displayedViewport, highlight, activeTextItems]);

  // Load PDF bytes and parse document via self-hosted PDF.js worker.
  useEffect(() => {
    const seq = ++loadSeqRef.current;
    const controller = new AbortController();
    let loadedDoc: PdfDocumentHandle | null = null;
    let active = true;

    async function load(): Promise<void> {
      let bytesResult: DocumentResult<Uint8Array>;
      try {
        bytesResult = await pdfBytesLoader(documentId, controller.signal);
      } catch (err) {
        if (
          !active ||
          seq !== loadSeqRef.current ||
          (err instanceof DOMException && err.name === "AbortError")
        ) {
          return;
        }
        setLoadState({
          key: loadKey,
          status: "error",
          errorMessage: "Unable to load document file. Please try again.",
          doc: null,
          numPages: 0,
        });
        return;
      }

      if (!active || seq !== loadSeqRef.current) {
        return;
      }

      if (bytesResult.kind === "unauthenticated") {
        setLoadState({
          key: loadKey,
          status: "error",
          errorMessage: "Please sign in to view this document.",
          doc: null,
          numPages: 0,
        });
        return;
      }
      if (bytesResult.kind === "unavailable") {
        setLoadState({
          key: loadKey,
          status: "error",
          errorMessage: "Document service is temporarily unavailable. Please try again.",
          doc: null,
          numPages: 0,
        });
        return;
      }
      if (bytesResult.kind === "error") {
        setLoadState({
          key: loadKey,
          status: "error",
          errorMessage: bytesResult.message,
          doc: null,
          numPages: 0,
        });
        return;
      }

      try {
        const doc = await pdfLoader(bytesResult.data, { signal: controller.signal });
        if (!active || seq !== loadSeqRef.current) {
          await doc.destroy();
          return;
        }
        loadedDoc = doc;
        setLoadState({
          key: loadKey,
          status: "ready",
          errorMessage: null,
          doc,
          numPages: doc.numPages,
        });
      } catch (err) {
        if (
          !active ||
          seq !== loadSeqRef.current ||
          (err instanceof DOMException && err.name === "AbortError")
        ) {
          return;
        }
        setLoadState({
          key: loadKey,
          status: "error",
          errorMessage: "This PDF could not be parsed or rendered.",
          doc: null,
          numPages: 0,
        });
      }
    }

    void load();

    return () => {
      active = false;
      controller.abort();
      if (renderTaskRef.current) {
        renderTaskRef.current.cancel();
        renderTaskRef.current = null;
      }
      if (loadedDoc) {
        void loadedDoc.destroy();
      }
    };
  }, [documentId, loadKey, pdfBytesLoader, pdfLoader]);

  // Render active page to canvas (HiDPI backing buffer, CSS-pixel viewport) and load text layer.
  useEffect(() => {
    if (!pdfDoc || !isCurrentLoad || loadState.status !== "ready") {
      return;
    }

    const seq = ++renderSeqRef.current;
    let active = true;
    const targetPage = clampPageNo(pageNo, pdfDoc.numPages);

    if (renderTaskRef.current) {
      renderTaskRef.current.cancel();
      renderTaskRef.current = null;
    }

    async function render(): Promise<void> {
      try {
        const page = await pdfDoc!.getPage(targetPage);
        if (!active || seq !== renderSeqRef.current) {
          page.cleanup?.();
          return;
        }

        // Apply native PDF rotation + user extra clockwise rotation exactly once.
        const totalRotation = computeTotalRotation(page.nativeRotation, extraRotation);
        const viewport = page.getViewport({ scale, rotation: totalRotation });
        const cssViewport: ViewportSize = { width: viewport.width, height: viewport.height };
        setRenderState({
          key: renderKey,
          viewport: cssViewport,
          textItems: [],
          errorMessage: null,
        });

        const canvas = canvasRef.current;
        if (canvas) {
          const dpr =
            typeof window !== "undefined" &&
            Number.isFinite(window.devicePixelRatio) &&
            window.devicePixelRatio > 0
              ? window.devicePixelRatio
              : 1;
          canvas.width = Math.max(1, Math.round(viewport.width * dpr));
          canvas.height = Math.max(1, Math.round(viewport.height * dpr));
          canvas.style.width = `${viewport.width}px`;
          canvas.style.height = `${viewport.height}px`;

          const task = page.render({
            canvas,
            viewport,
            transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined,
          });
          renderTaskRef.current = task;
          await task.promise;
          if (renderTaskRef.current === task) {
            renderTaskRef.current = null;
          }
        }

        if (!active || seq !== renderSeqRef.current) {
          page.cleanup?.();
          return;
        }

        const items = await page.getTextItems(viewport);
        if (!active || seq !== renderSeqRef.current) {
          page.cleanup?.();
          return;
        }
        setRenderState({
          key: renderKey,
          viewport: cssViewport,
          textItems: items,
          errorMessage: null,
        });
      } catch (err) {
        if (!active || seq !== renderSeqRef.current || isRenderingCancelledError(err)) {
          return;
        }
        setRenderState({
          key: renderKey,
          viewport: null,
          textItems: [],
          errorMessage: "Failed to render this PDF page.",
        });
      }
    }

    void render();

    return () => {
      active = false;
      if (renderTaskRef.current) {
        renderTaskRef.current.cancel();
        renderTaskRef.current = null;
      }
    };
  }, [pdfDoc, isCurrentLoad, loadState.status, pageNo, scale, extraRotation, renderKey]);

  const handlePendingPagesChange = useCallback((pages: readonly number[]) => {
    setPendingPageNos(pages);
  }, []);

  const goToPage = useCallback(
    (next: number) => {
      const clamped = clampPageNo(next, numPages);
      setPageOverride({ evidencePage, pageNo: clamped });
      setSelectionError(null);
      setDragState(null);
      onPageChange?.(clamped);
    },
    [evidencePage, numPages, onPageChange],
  );

  const rotateClockwise = useCallback(() => {
    setExtraRotation((prev) => ((prev + 90) % 360) as ExtraRotation);
    setSelectionError(null);
    setDragState(null);
  }, []);

  const resetView = useCallback(() => {
    setScale(1);
    setExtraRotation(0);
    setSelectionError(null);
    setDragState(null);
  }, []);

  const handleRetry = useCallback(() => {
    setSelectionError(null);
    setDragState(null);
    setRetryCount((prev) => prev + 1);
  }, []);

  const getLocalCoords = (event: PointerEvent<HTMLDivElement>): { x: number; y: number } => {
    const bounds = overlayRef.current?.getBoundingClientRect();
    if (!bounds) {
      return { x: event.clientX, y: event.clientY };
    }
    return {
      x: event.clientX - bounds.left,
      y: event.clientY - bounds.top,
    };
  };

  const handlePointerDown = (event: PointerEvent<HTMLDivElement>): void => {
    if (!selectionMode || !displayedViewport) {
      return;
    }
    event.preventDefault();
    const { x, y } = getLocalCoords(event);
    setSelectionError(null);
    setDragState({ startX: x, startY: y, currentX: x, currentY: y });
  };

  const handlePointerMove = (event: PointerEvent<HTMLDivElement>): void => {
    if (!dragState) {
      return;
    }
    const { x, y } = getLocalCoords(event);
    setDragState({ ...dragState, currentX: x, currentY: y });
  };

  const handlePointerUp = (event: PointerEvent<HTMLDivElement>): void => {
    if (!dragState || !displayedViewport) {
      return;
    }
    const { x, y } = getLocalCoords(event);
    const pxRect = buildSelectionRect({ ...dragState, currentX: x, currentY: y });
    setDragState(null);

    const canonical = viewportRectToCanonical(pxRect, displayedViewport, extraRotation);
    if (canonical === null) {
      setSelectionError("Selection must stay inside the page bounds and have positive size.");
      return;
    }

    const selectedText = extractTextInRect(activeTextItems, pxRect);
    setSelectionError(null);
    onManualSelection?.({
      pageNo,
      rect: canonical,
      selectedText,
      geometryVersion: pageGeometryVersion ?? null,
    });
  };

  const evidencePages = useMemo(() => {
    if (!highlight || highlight.locationQuality !== "exact") {
      return [];
    }
    return Array.from(new Set(highlight.regions.map((region) => region.page))).sort((a, b) => a - b);
  }, [highlight]);

  const previewRect = dragState ? buildSelectionRect(dragState) : null;

  return (
    <section className="pdf-viewer" aria-label="PDF document viewer">
      <div className="pdf-viewer-toolbar">
        <div className="pdf-viewer-controls">
          <button
            type="button"
            className="pdf-viewer-btn"
            disabled={status !== "ready" || pageNo <= 1}
            onClick={() => goToPage(pageNo - 1)}
          >
            Previous
          </button>
          <span className="pdf-viewer-meta" data-testid="pdf-page-indicator">
            Page {pageNo}
            {numPages > 0 ? ` of ${numPages}` : ""}
          </span>
          <button
            type="button"
            className="pdf-viewer-btn"
            disabled={status !== "ready" || numPages === 0 || pageNo >= numPages}
            onClick={() => goToPage(pageNo + 1)}
          >
            Next
          </button>
        </div>

        <div className="pdf-viewer-controls">
          <button
            type="button"
            className="pdf-viewer-btn"
            disabled={status !== "ready" || scale <= MIN_SCALE}
            onClick={() => setScale((prev) => clampScale(prev - SCALE_STEP))}
          >
            Zoom out
          </button>
          <span className="pdf-viewer-meta" data-testid="pdf-zoom-indicator">
            {Math.round(scale * 100)}%
          </span>
          <button
            type="button"
            className="pdf-viewer-btn"
            disabled={status !== "ready" || scale >= MAX_SCALE}
            onClick={() => setScale((prev) => clampScale(prev + SCALE_STEP))}
          >
            Zoom in
          </button>
          <button
            type="button"
            className="pdf-viewer-btn"
            disabled={status !== "ready"}
            onClick={rotateClockwise}
          >
            Rotate 90° ({extraRotation}°)
          </button>
          <button
            type="button"
            className="pdf-viewer-btn"
            disabled={status !== "ready"}
            onClick={resetView}
          >
            Reset view
          </button>
          {enableManualSelection && (
            <button
              type="button"
              className={`pdf-viewer-btn${selectionMode ? " pdf-viewer-btn-active" : ""}`}
              disabled={status !== "ready" || !displayedViewport}
              aria-pressed={selectionMode}
              onClick={() => {
                setSelectionMode((prev) => !prev);
                setSelectionError(null);
                setDragState(null);
              }}
            >
              {selectionMode ? "Cancel selection" : "Select evidence"}
            </button>
          )}
        </div>
      </div>

      {highlight && (
        <div className="pdf-viewer-evidence" data-testid="evidence-panel">
          <div className="pdf-viewer-badges">
            <span className="pdf-viewer-meta">Evidence page {highlight.pageNo}</span>
            <span
              className={`pdf-badge ${
                highlight.quoteVerified ? "pdf-badge-verified" : "pdf-badge-unverified"
              }`}
              data-testid="quote-verified-badge"
            >
              {highlight.quoteVerified ? "Quote verified" : "Quote unverified"}
            </span>
            <span
              className={`pdf-badge ${
                highlight.locationQuality === "exact" ? "pdf-badge-exact" : "pdf-badge-fallback"
              }`}
              data-testid="location-quality-badge"
            >
              {highlight.locationQuality === "exact"
                ? "Exact highlight"
                : EXACT_LOCATION_UNAVAILABLE_MESSAGE}
            </span>
          </div>

          <blockquote className="pdf-viewer-quote" data-testid="evidence-quote">
            {highlight.quote}
          </blockquote>

          {highlight.locationQuality === "page_only" && (
            <>
              <p className="pdf-viewer-fallback-msg" role="status">
                {EXACT_LOCATION_UNAVAILABLE_MESSAGE}
              </p>
              {status === "ready" && displayedViewport && searchAidStatus !== "idle" && (
                <p className="pdf-viewer-search-aid" data-testid="text-layer-search-status">
                  {searchAidStatus === "matched"
                    ? "Text-layer search found this quote on the page (highlight location remains unavailable)."
                    : "Text-layer search did not find this quote on the page."}
                </p>
              )}
            </>
          )}

          {evidencePages.length > 1 && (
            <div className="pdf-viewer-controls" aria-label="Evidence pages">
              <span className="pdf-viewer-meta">Evidence pages:</span>
              {evidencePages.map((target) => (
                <button
                  key={target}
                  type="button"
                  className={`pdf-viewer-btn${target === pageNo ? " pdf-viewer-btn-active" : ""}`}
                  onClick={() => goToPage(target)}
                >
                  Page {target}
                </button>
              ))}
            </div>
          )}

          {status === "ready" && pendingPageNos.length > 0 && (
            <p className="pdf-viewer-pending" data-testid="pending-pages-notice">
              Highlights pending viewport for {pendingPageNos.length === 1 ? "page" : "pages"}{" "}
              {pendingPageNos.join(", ")}.
            </p>
          )}
        </div>
      )}

      {selectionError && (
        <p className="pdf-viewer-selection-error" role="alert" data-testid="selection-error">
          {selectionError}
        </p>
      )}

      {status === "loading" && (
        <div className="pdf-viewer-status" role="status" data-testid="pdf-loading">
          Loading document…
        </div>
      )}

      {status === "error" && (
        <div className="pdf-viewer-status pdf-viewer-error" role="alert" data-testid="pdf-error">
          <p>{errorMessage ?? "Unable to display document."}</p>
          <button type="button" className="pdf-viewer-btn" onClick={handleRetry}>
            Retry
          </button>
        </div>
      )}

      {status === "ready" && (
        <div className="pdf-viewer-stage">
          <div
            ref={overlayRef}
            className="pdf-viewer-page-container"
            data-testid="pdf-page-container"
            style={
              displayedViewport
                ? {
                    width: `${displayedViewport.width}px`,
                    height: `${displayedViewport.height}px`,
                  }
                : undefined
            }
          >
            <canvas ref={canvasRef} className="pdf-viewer-canvas" data-testid="pdf-canvas" />

            <HighlightLayer
              pageNo={pageNo}
              highlight={highlight}
              viewport={displayedViewport}
              extraRotation={extraRotation}
              onPendingPagesChange={handlePendingPagesChange}
            />

            {selectionMode && displayedViewport && (
              <div
                className="pdf-selection-layer"
                data-testid="pdf-selection-layer"
                onPointerDown={handlePointerDown}
                onPointerMove={handlePointerMove}
                onPointerUp={handlePointerUp}
              >
                {previewRect && (
                  <div
                    className="pdf-selection-preview"
                    style={{
                      left: `${previewRect.left}px`,
                      top: `${previewRect.top}px`,
                      width: `${previewRect.width}px`,
                      height: `${previewRect.height}px`,
                    }}
                  />
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
