import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import {
  resolveEvidenceHighlight,
  type EvidenceRegion,
  type ExtraRotation,
} from "../../lib/pdfGeometry";
import { HighlightLayer } from "./HighlightLayer";

const SINGLE_LINE_REGIONS: readonly EvidenceRegion[] = [
  {
    page: 1,
    rects: [{ x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.35 }],
  },
];

const MULTI_LINE_MULTI_PAGE_REGIONS: readonly EvidenceRegion[] = [
  {
    page: 1,
    rects: [
      { x0: 0.1, y0: 0.2, x1: 0.9, y1: 0.23 },
      { x0: 0.1, y0: 0.24, x1: 0.65, y1: 0.27 },
    ],
  },
  {
    page: 2,
    rects: [{ x0: 0.12, y0: 0.1, x1: 0.88, y1: 0.13 }],
  },
];

describe("HighlightLayer", () => {
  it("positions CSS-pixel highlight rectangles accurately across all four rotations", () => {
    const expectedByRotation: Record<
      ExtraRotation,
      { left: number; top: number; width: number; height: number; vp: { width: number; height: number } }
    > = {
      0: { left: 45, top: 126, width: 135, height: 94.5, vp: { width: 450, height: 630 } },
      90: { left: 0.65 * 630, top: 0.1 * 450, width: 0.15 * 630, height: 0.3 * 450, vp: { width: 630, height: 450 } },
      180: { left: 0.6 * 450, top: 0.65 * 630, width: 0.3 * 450, height: 0.15 * 630, vp: { width: 450, height: 630 } },
      270: { left: 0.2 * 630, top: 0.6 * 450, width: 0.15 * 630, height: 0.3 * 450, vp: { width: 630, height: 450 } },
    };

    const highlight = resolveEvidenceHighlight({
      pageNo: 1,
      quote: "Creator grants brand paid social usage.",
      quoteVerified: true,
      geometryVersion: "1.0",
      regions: SINGLE_LINE_REGIONS,
      quoteMatchedToWords: true,
    });

    for (const rot of [0, 90, 180, 270] as const) {
      const exp = expectedByRotation[rot];
      const { unmount } = render(
        <HighlightLayer pageNo={1} highlight={highlight} viewport={exp.vp} extraRotation={rot} />,
      );
      const rects = screen.getAllByTestId("highlight-rect");
      expect(rects).toHaveLength(1);
      expect(Number.parseFloat(rects[0].style.left)).toBeCloseTo(exp.left, 8);
      expect(Number.parseFloat(rects[0].style.top)).toBeCloseTo(exp.top, 8);
      expect(Number.parseFloat(rects[0].style.width)).toBeCloseTo(exp.width, 8);
      expect(Number.parseFloat(rects[0].style.height)).toBeCloseTo(exp.height, 8);
      unmount();
    }
  });

  it("ignores window.devicePixelRatio so highlight coords stay strictly in CSS pixels", () => {
    const prevDpr = window.devicePixelRatio;
    Object.defineProperty(window, "devicePixelRatio", { configurable: true, value: 3 });
    try {
      const highlight = resolveEvidenceHighlight({
        pageNo: 1,
        quote: "Paid social.",
        quoteVerified: true,
        geometryVersion: "1.0",
        regions: SINGLE_LINE_REGIONS,
        quoteMatchedToWords: true,
      });
      render(
        <HighlightLayer
          pageNo={1}
          highlight={highlight}
          viewport={{ width: 500, height: 700 }}
          extraRotation={0}
        />,
      );
      const rect = screen.getByTestId("highlight-rect");
      expect(Number.parseFloat(rect.style.left)).toBeCloseTo(50, 8);
      expect(Number.parseFloat(rect.style.top)).toBeCloseTo(140, 8);
      expect(Number.parseFloat(rect.style.width)).toBeCloseTo(150, 8);
      expect(Number.parseFloat(rect.style.height)).toBeCloseTo(105, 8);
    } finally {
      Object.defineProperty(window, "devicePixelRatio", { configurable: true, value: prevDpr });
    }
  });

  it("renders multi-line rects for the active page and reports pendingPageNos for unrendered pages", () => {
    const onPending = vi.fn();
    const highlight = resolveEvidenceHighlight({
      pageNo: 1,
      quote: "Multi-line, multi-page clause.",
      quoteVerified: true,
      geometryVersion: "1.0",
      regions: MULTI_LINE_MULTI_PAGE_REGIONS,
      quoteMatchedToWords: true,
    });

    render(
      <HighlightLayer
        pageNo={1}
        highlight={highlight}
        viewport={{ width: 600, height: 800 }}
        onPendingPagesChange={onPending}
      />,
    );

    expect(screen.getAllByTestId("highlight-rect")).toHaveLength(2);
    expect(screen.getByTestId("highlight-layer")).toHaveAttribute("data-pending-pages", "2");
    expect(onPending).toHaveBeenCalledWith([2]);
  });

  it("reports current page as pending when viewport is null without dropping it", () => {
    const onPending = vi.fn();
    const highlight = resolveEvidenceHighlight({
      pageNo: 1,
      quote: "Clause",
      quoteVerified: true,
      geometryVersion: "1.0",
      regions: MULTI_LINE_MULTI_PAGE_REGIONS,
      quoteMatchedToWords: true,
    });

    render(
      <HighlightLayer
        pageNo={1}
        highlight={highlight}
        viewport={null}
        onPendingPagesChange={onPending}
      />,
    );

    expect(screen.queryAllByTestId("highlight-rect")).toHaveLength(0);
    expect(screen.getByTestId("highlight-layer")).toHaveAttribute("data-pending-pages", "1,2");
    expect(onPending).toHaveBeenCalledWith([1, 2]);
  });

  it("renders zero rectangles for page_only evidence and null highlight", () => {
    const onPending = vi.fn();
    const pageOnly = resolveEvidenceHighlight({
      pageNo: 1,
      quote: "Unmatched clause.",
      quoteVerified: true,
      geometryVersion: "1.0",
      regions: SINGLE_LINE_REGIONS,
      quoteMatchedToWords: false,
    });

    const { rerender } = render(
      <HighlightLayer
        pageNo={1}
        highlight={pageOnly}
        viewport={{ width: 600, height: 800 }}
        onPendingPagesChange={onPending}
      />,
    );

    expect(screen.queryAllByTestId("highlight-rect")).toHaveLength(0);
    expect(screen.getByTestId("highlight-layer")).toHaveAttribute("data-location-quality", "page_only");
    expect(onPending).toHaveBeenCalledWith([]);

    rerender(
      <HighlightLayer
        pageNo={1}
        highlight={null}
        viewport={{ width: 600, height: 800 }}
      />,
    );
    expect(screen.queryAllByTestId("highlight-rect")).toHaveLength(0);
    expect(screen.getByTestId("highlight-layer")).toHaveAttribute("data-location-quality", "none");
  });
});
