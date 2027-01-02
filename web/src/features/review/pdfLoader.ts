/**
 * Self-hosted PDF.js adapter isolating library internals from React components.
 *
 * Security & bundling:
 * - Uses Vite ?url import for pdf.worker.min.mjs (zero CDN, self-hosted under dist/assets).
 * - Always passes binary bytes (never backend URLs) and isEvalSupported: false.
 */

import {
  GlobalWorkerOptions,
  RenderingCancelledException,
  getDocument,
  type PDFDocumentProxy,
  type PDFPageProxy,
  type PageViewport,
} from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";

import { normalizeExtraRotation, type ExtraRotation, type ViewportSize } from "../../lib/pdfGeometry";

export interface PdfTextItem {
  readonly str: string;
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
}

export interface PdfViewportHandle extends ViewportSize {
  readonly rotation: number;
  readonly scale: number;
  readonly raw: PageViewport;
}

export interface PdfRenderTask {
  readonly promise: Promise<void>;
  cancel(): void;
}

export interface PdfPageHandle {
  readonly pageNumber: number;
  readonly nativeRotation: number;
  getViewport(options: { scale: number; rotation: number }): PdfViewportHandle;
  render(params: {
    canvas: HTMLCanvasElement;
    viewport: PdfViewportHandle;
    transform?: number[];
  }): PdfRenderTask;
  getTextItems(viewport: PdfViewportHandle): Promise<readonly PdfTextItem[]>;
  cleanup?(): void;
}

export interface PdfDocumentHandle {
  readonly numPages: number;
  getPage(pageNumber: number): Promise<PdfPageHandle>;
  destroy(): Promise<void>;
}

export type PdfDocumentLoader = (
  bytes: Uint8Array,
  options?: { signal?: AbortSignal },
) => Promise<PdfDocumentHandle>;

let workerConfigured = false;

/** Configure PDF.js to use the self-hosted Vite-bundled worker (zero CDN). */
export function configurePdfWorker(): string {
  if (!workerConfigured) {
    GlobalWorkerOptions.workerSrc = workerUrl;
    workerConfigured = true;
  }
  return GlobalWorkerOptions.workerSrc;
}

export function getPdfWorkerSrc(): string {
  return configurePdfWorker();
}

/**
 * Combine PDF native rotation with user extra clockwise rotation exactly once.
 * Returns a normalized angle in {0, 90, 180, 270}.
 */
export function computeTotalRotation(nativeRotation: number, extraRotation: ExtraRotation): number {
  const safeExtra = normalizeExtraRotation(extraRotation) ?? 0;
  const safeNative = Number.isFinite(nativeRotation) ? nativeRotation : 0;
  return (((safeNative + safeExtra) % 360) + 360) % 360;
}

export function isRenderingCancelledError(error: unknown): boolean {
  if (error instanceof RenderingCancelledException) {
    return true;
  }
  return (
    typeof error === "object" &&
    error !== null &&
    (error as { name?: unknown }).name === "RenderingCancelledException"
  );
}

function wrapPage(page: PDFPageProxy): PdfPageHandle {
  const nativeRotation = Number.isFinite(page.rotate) ? page.rotate : 0;
  return {
    pageNumber: page.pageNumber,
    nativeRotation,
    getViewport({ scale, rotation }) {
      const vp = page.getViewport({ scale, rotation });
      return {
        width: vp.width,
        height: vp.height,
        rotation: vp.rotation,
        scale: vp.scale,
        raw: vp,
      };
    },
    render({ canvas, viewport, transform }) {
      const task = page.render({
        canvas,
        viewport: viewport.raw,
        transform,
      });
      return {
        promise: task.promise,
        cancel: () => task.cancel(),
      };
    },
    async getTextItems(viewport) {
      const content = await page.getTextContent();
      const [va, vb, vc, vd, ve, vf] = viewport.raw.transform;
      const items: PdfTextItem[] = [];
      for (const rawItem of content.items) {
        if (!("str" in rawItem) || !rawItem.str) {
          continue;
        }
        const tx = rawItem.transform;
        // Multiply viewport transform matrix by text item matrix to obtain CSS-pixel origin.
        const x = va * tx[4] + vc * tx[5] + ve;
        const y = vb * tx[4] + vd * tx[5] + vf;
        const rawHeight = Math.hypot(tx[2], tx[3]) * viewport.scale;
        const rawWidth = rawItem.width * viewport.scale;
        const height = Number.isFinite(rawHeight) && rawHeight > 0 ? rawHeight : 0;
        const width = Number.isFinite(rawWidth) && rawWidth > 0 ? rawWidth : 0;
        const top = Math.max(0, y - height);
        const left = Math.max(0, x);
        if (
          Number.isFinite(left) &&
          Number.isFinite(top) &&
          Number.isFinite(width) &&
          Number.isFinite(height)
        ) {
          items.push({ str: rawItem.str, left, top, width, height });
        }
      }
      return items;
    },
    cleanup() {
      page.cleanup();
    },
  };
}

function wrapDocument(
  doc: PDFDocumentProxy,
  loadingTask: { destroy(): Promise<void> },
): PdfDocumentHandle {
  return {
    numPages: doc.numPages,
    async getPage(pageNumber) {
      const page = await doc.getPage(pageNumber);
      return wrapPage(page);
    },
    async destroy() {
      await loadingTask.destroy();
    },
  };
}

/**
 * Load a PDF from in-memory bytes via PDF.js using the self-hosted worker.
 * Clones ``bytes`` so worker buffer transfer never detaches the caller's Uint8Array.
 *
 * Note: pdfjs-dist 6.5.438 removed ``isEvalSupported`` along with dynamic ``new Function``
 * eval from ``build/pdf.mjs``; XFA forms remain explicitly disabled.
 */
export const loadPdfDocument: PdfDocumentLoader = async (bytes, options) => {
  configurePdfWorker();
  const signal = options?.signal;
  if (signal?.aborted) {
    throw new DOMException("Aborted", "AbortError");
  }

  const loadingTask = getDocument({
    data: bytes.slice(),
    useSystemFonts: false,
    enableXfa: false,
  });

  const onAbort = (): void => {
    void loadingTask.destroy();
  };
  signal?.addEventListener("abort", onAbort, { once: true });

  try {
    const doc = await loadingTask.promise;
    if (signal?.aborted) {
      await loadingTask.destroy();
      throw new DOMException("Aborted", "AbortError");
    }
    return wrapDocument(doc, loadingTask);
  } finally {
    signal?.removeEventListener("abort", onAbort);
  }
};
