import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { DocumentResult } from "../../api/documents";
import { EXACT_LOCATION_UNAVAILABLE_MESSAGE, type EvidenceHighlightInput } from "../../lib/pdfGeometry";
import {
  computeTotalRotation,
  getPdfWorkerSrc,
  isRenderingCancelledError,
  type PdfDocumentHandle,
  type PdfPageHandle,
  type PdfTextItem,
  type PdfViewportHandle,
} from "./pdfLoader";
import { PdfViewer } from "./PdfViewer";

interface FakeDocController {
  doc: PdfDocumentHandle;
  destroySpy: ReturnType<typeof vi.fn>;
  cancelSpies: Array<ReturnType<typeof vi.fn>>;
  getViewportCalls: Array<{ pageNo: number; scale: number; rotation: number }>;
  renderCalls: Array<{ pageNo: number; canvas: HTMLCanvasElement; transform?: number[] }>;
}

function makeFakePdfDocument(options: {
  numPages?: number;
  nativeRotation?: number;
  baseSize?: { width: number; height: number };
  textItemsByPage?: Record<number, readonly PdfTextItem[]>;
  holdRender?: boolean;
  failRender?: boolean;
}): FakeDocController {
  const numPages = options.numPages ?? 2;
  const nativeRotation = options.nativeRotation ?? 0;
  const baseSize = options.baseSize ?? { width: 450, height: 630 };
  const textItemsByPage = options.textItemsByPage ?? {
    1: [{ str: "Usage runs inside India only.", left: 50, top: 100, width: 200, height: 14 }],
    2: [{ str: "No AI modification is permitted.", left: 40, top: 80, width: 220, height: 14 }],
  };

  const destroySpy = vi.fn(async () => undefined);
  const cancelSpies: Array<ReturnType<typeof vi.fn>> = [];
  const getViewportCalls: Array<{ pageNo: number; scale: number; rotation: number }> = [];
  const renderCalls: Array<{ pageNo: number; canvas: HTMLCanvasElement; transform?: number[] }> = [];

  const doc: PdfDocumentHandle = {
    numPages,
    async getPage(pageNumber) {
      const page: PdfPageHandle = {
        pageNumber,
        nativeRotation,
        getViewport({ scale, rotation }) {
          getViewportCalls.push({ pageNo: pageNumber, scale, rotation });
          const swapped = rotation === 90 || rotation === 270;
          const width = (swapped ? baseSize.height : baseSize.width) * scale;
          const height = (swapped ? baseSize.width : baseSize.height) * scale;
          return {
            width,
            height,
            rotation,
            scale,
            raw: { width, height, rotation, scale } as unknown as PdfViewportHandle["raw"],
          };
        },
        render({ canvas, transform }) {
          renderCalls.push({ pageNo: pageNumber, canvas, transform });
          const cancel = vi.fn();
          cancelSpies.push(cancel);
          if (options.failRender) {
            return {
              promise: Promise.reject(new Error("render boom")),
              cancel,
            };
          }
          if (options.holdRender) {
            return {
              promise: new Promise<void>(() => {
                // Intentionally pending to test cancellation on unmount/re-render.
              }),
              cancel,
            };
          }
          return { promise: Promise.resolve(), cancel };
        },
        async getTextItems() {
          return textItemsByPage[pageNumber] ?? [];
        },
        cleanup: vi.fn(),
      };
      return page;
    },
    destroy: destroySpy,
  };

  return { doc, destroySpy, cancelSpies, getViewportCalls, renderCalls };
}

function okBytes(): Promise<DocumentResult<Uint8Array>> {
  return Promise.resolve({ kind: "ok", data: new Uint8Array([37, 80, 68, 70]) });
}

describe("pdfLoader helpers", () => {
  it("configures a self-hosted non-CDN worker URL", () => {
    const src = getPdfWorkerSrc();
    expect(src).toBeTruthy();
    expect(src).not.toMatch(/^https?:\/\/(unpkg|cdnjs|cdn\.jsdelivr)/i);
  });

  it("combines native and extra clockwise rotations exactly once", () => {
    expect(computeTotalRotation(90, 0)).toBe(90);
    expect(computeTotalRotation(90, 90)).toBe(180);
    expect(computeTotalRotation(90, 270)).toBe(0);
    expect(computeTotalRotation(270, 180)).toBe(90);
    expect(computeTotalRotation(-90, 90)).toBe(0);
  });

  it("recognizes RenderingCancelledException by name", () => {
    const err = new Error("cancelled");
    err.name = "RenderingCancelledException";
    expect(isRenderingCancelledError(err)).toBe(true);
    expect(isRenderingCancelledError(new Error("other"))).toBe(false);
  });
});

describe("PdfViewer", () => {
  beforeEach(() => {
    Object.defineProperty(window, "devicePixelRatio", { configurable: true, value: 1 });
  });

  it("renders PDF canvas with HiDPI backing buffer while keeping CSS geometry and highlights in CSS pixels", async () => {
    Object.defineProperty(window, "devicePixelRatio", { configurable: true, value: 2 });
    const fake = makeFakePdfDocument({ nativeRotation: 90, baseSize: { width: 450, height: 630 } });
    const evidence: EvidenceHighlightInput = {
      pageNo: 1,
      quote: "Usage runs inside India only.",
      quoteVerified: true,
      geometryVersion: "1.0",
      regions: [{ page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.35 }] }],
      quoteMatchedToWords: true,
    };

    render(
      <PdfViewer
        documentId="doc-1"
        evidence={evidence}
        pdfBytesLoader={() => okBytes()}
        pdfLoader={async () => fake.doc}
      />,
    );

    await waitFor(() => expect(screen.getByTestId("pdf-canvas")).toBeInTheDocument());
    await waitFor(() => expect(fake.renderCalls).toHaveLength(1));

    // Native 90° + extra 0° -> total 90° applied exactly once.
    expect(fake.getViewportCalls[0]).toEqual({ pageNo: 1, scale: 1, rotation: 90 });

    // Backing buffer is 2x DPR (1260 x 900); CSS dimensions stay 630 x 450.
    const canvas = screen.getByTestId("pdf-canvas") as HTMLCanvasElement;
    expect(canvas.width).toBe(1260);
    expect(canvas.height).toBe(900);
    expect(canvas.style.width).toBe("630px");
    expect(canvas.style.height).toBe("450px");
    expect(fake.renderCalls[0].transform).toEqual([2, 0, 0, 2, 0, 0]);

    // Highlight rect stays in CSS pixels (not multiplied by DPR).
    const rect = screen.getByTestId("highlight-rect");
    expect(Number.parseFloat(rect.style.left)).toBeCloseTo(63, 8);
    expect(Number.parseFloat(rect.style.top)).toBeCloseTo(90, 8);
    expect(Number.parseFloat(rect.style.width)).toBeCloseTo(189, 8);
    expect(Number.parseFloat(rect.style.height)).toBeCloseTo(67.5, 8);
  });

  it("supports page navigation, zoom, extra rotation, and multi-page pendingPageNos notice", async () => {
    const fake = makeFakePdfDocument({ numPages: 2, nativeRotation: 0, baseSize: { width: 450, height: 630 } });
    const evidence: EvidenceHighlightInput = {
      pageNo: 1,
      quote: "Multi-page clause",
      quoteVerified: true,
      geometryVersion: "1.0",
      regions: [
        { page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.5, y1: 0.25 }] },
        { page: 2, rects: [{ x0: 0.1, y0: 0.1, x1: 0.5, y1: 0.15 }] },
      ],
      quoteMatchedToWords: true,
    };

    render(
      <PdfViewer
        documentId="doc-2"
        evidence={evidence}
        pdfBytesLoader={() => okBytes()}
        pdfLoader={async () => fake.doc}
      />,
    );

    await waitFor(() =>
      expect(screen.getByTestId("pending-pages-notice")).toHaveTextContent(
        "Highlights pending viewport for page 2.",
      ),
    );

    fireEvent.click(screen.getByRole("button", { name: "Rotate 90° (0°)" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Rotate 90° (90°)" })).toBeInTheDocument());
    await waitFor(() =>
      expect(fake.getViewportCalls.some((c) => c.rotation === 90)).toBe(true),
    );

    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(screen.getByTestId("pdf-zoom-indicator")).toHaveTextContent("125%");

    fireEvent.click(screen.getByRole("button", { name: "Page 2" }));
    await waitFor(() => expect(screen.getByTestId("pdf-page-indicator")).toHaveTextContent("Page 2 of 2"));
    await waitFor(() =>
      expect(screen.getByTestId("pending-pages-notice")).toHaveTextContent(
        "Highlights pending viewport for page 1.",
      ),
    );
  });

  it("shows exact fallback message, zero rects, independent quoteVerified badge, and non-upgrading text-layer search", async () => {
    const fake = makeFakePdfDocument({
      numPages: 1,
      textItemsByPage: {
        1: [{ str: "Usage runs inside India only.", left: 50, top: 100, width: 200, height: 14 }],
      },
    });
    const evidence: EvidenceHighlightInput = {
      pageNo: 1,
      quote: "Usage runs inside India only.",
      quoteVerified: false,
      geometryVersion: "2.0", // unsupported -> page_only
      regions: [{ page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.5, y1: 0.3 }] }],
      quoteMatchedToWords: true,
    };

    render(
      <PdfViewer
        documentId="doc-3"
        evidence={evidence}
        pdfBytesLoader={() => okBytes()}
        pdfLoader={async () => fake.doc}
      />,
    );

    await waitFor(() => expect(screen.getByTestId("text-layer-search-status")).toBeInTheDocument());
    expect(screen.getByTestId("quote-verified-badge")).toHaveTextContent("Quote unverified");
    expect(screen.getByTestId("location-quality-badge")).toHaveTextContent(
      EXACT_LOCATION_UNAVAILABLE_MESSAGE,
    );
    expect(screen.getByTestId("evidence-quote")).toHaveTextContent("Usage runs inside India only.");
    expect(screen.queryAllByTestId("highlight-rect")).toHaveLength(0);
    // Search aid found the quote but MUST NOT upgrade locationQuality or draw a guessed rect.
    expect(screen.getByTestId("text-layer-search-status")).toHaveTextContent(
      "Text-layer search found this quote on the page (highlight location remains unavailable).",
    );
    expect(screen.getByTestId("highlight-layer")).toHaveAttribute("data-location-quality", "page_only");
  });

  it("handles opt-in manual selection with inverse canonical coordinates and rejects out-of-bounds selections", async () => {
    const fake = makeFakePdfDocument({ numPages: 1, baseSize: { width: 400, height: 500 } });
    const onManualSelection = vi.fn();

    render(
      <PdfViewer
        documentId="doc-4"
        pageGeometryVersion="1.0"
        enableManualSelection
        onManualSelection={onManualSelection}
        pdfBytesLoader={() => okBytes()}
        pdfLoader={async () => fake.doc}
      />,
    );

    await waitFor(() => expect(screen.getByRole("button", { name: "Select evidence" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Select evidence" }));

    const layer = screen.getByTestId("pdf-selection-layer");
    vi.spyOn(layer, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      width: 400,
      height: 500,
      right: 400,
      bottom: 500,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });

    // Valid drag inside bounds -> emits canonical coords without quoteVerified.
    const container = screen.getByTestId("pdf-page-container");
    vi.spyOn(container, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      width: 400,
      height: 500,
      right: 400,
      bottom: 500,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });

    fireEvent.pointerDown(layer, { clientX: 40, clientY: 90 });
    fireEvent.pointerMove(layer, { clientX: 260, clientY: 130 });
    fireEvent.pointerUp(layer, { clientX: 260, clientY: 130 });

    expect(onManualSelection).toHaveBeenCalledTimes(1);
    const payload = onManualSelection.mock.calls[0][0];
    expect(payload.pageNo).toBe(1);
    expect(payload.geometryVersion).toBe("1.0");
    expect(payload.rect.x0).toBeCloseTo(0.1, 8);
    expect(payload.rect.y0).toBeCloseTo(0.18, 8);
    expect(payload.rect.x1).toBeCloseTo(0.65, 8);
    expect(payload.rect.y1).toBeCloseTo(0.26, 8);
    expect(payload.selectedText).toBe("Usage runs inside India only.");
    expect("quoteVerified" in payload).toBe(false);

    // Out-of-bounds drag -> rejected with inline error, no clamping, no callback.
    fireEvent.pointerDown(layer, { clientX: -10, clientY: 10 });
    fireEvent.pointerUp(layer, { clientX: 100, clientY: 50 });

    expect(onManualSelection).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("selection-error")).toHaveTextContent(
      "Selection must stay inside the page bounds and have positive size.",
    );
  });

  it("distinguishes persistent load errors from loading state and retries cleanly", async () => {
    const fake = makeFakePdfDocument({ numPages: 1 });
    let attempt = 0;
    const loader = vi.fn(async (): Promise<DocumentResult<Uint8Array>> => {
      attempt += 1;
      if (attempt === 1) {
        return { kind: "error", code: "document_not_found", message: "Document not found or you do not have access to it." };
      }
      return okBytes();
    });

    render(
      <PdfViewer
        documentId="doc-5"
        pdfBytesLoader={loader}
        pdfLoader={async () => fake.doc}
      />,
    );

    await waitFor(() => expect(screen.getByTestId("pdf-error")).toBeInTheDocument());
    expect(screen.getByTestId("pdf-error")).toHaveTextContent("Document not found");

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("pdf-canvas")).toBeInTheDocument());
    expect(loader).toHaveBeenCalledTimes(2);
  });

  it("cancels in-flight render task and destroys PDF document on unmount", async () => {
    const fake = makeFakePdfDocument({ numPages: 1, holdRender: true });
    const { unmount } = render(
      <PdfViewer
        documentId="doc-6"
        pdfBytesLoader={() => okBytes()}
        pdfLoader={async () => fake.doc}
      />,
    );

    await waitFor(() => expect(fake.cancelSpies).toHaveLength(1));
    unmount();

    expect(fake.cancelSpies[0]).toHaveBeenCalled();
    expect(fake.destroySpy).toHaveBeenCalled();
  });

  it("surfaces persistent render error cleanly", async () => {
    const fake = makeFakePdfDocument({ numPages: 1, failRender: true });
    render(
      <PdfViewer
        documentId="doc-7"
        pdfBytesLoader={() => okBytes()}
        pdfLoader={async () => fake.doc}
      />,
    );

    await waitFor(() => expect(screen.getByTestId("pdf-error")).toBeInTheDocument());
    expect(screen.getByTestId("pdf-error")).toHaveTextContent("Failed to render this PDF page.");
  });
});
