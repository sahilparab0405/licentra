import { describe, expect, it } from "vitest";

import {
  EXACT_LOCATION_UNAVAILABLE_MESSAGE,
  SUPPORTED_GEOMETRY_VERSION,
  canonicalRectToViewport,
  isSupportedGeometryVersion,
  isValidNormalizedRect,
  isValidPageNo,
  normalizeExtraRotation,
  projectRegionsToViewport,
  resolveEvidenceHighlight,
  rotateRect,
  unrotateRect,
  viewportRectToCanonical,
  type EvidenceRegion,
  type ExtraRotation,
  type NormalizedRect,
} from "./pdfGeometry";

const ALL_ROTATIONS: readonly ExtraRotation[] = [0, 90, 180, 270];

function expectRectClose(actual: NormalizedRect, expected: NormalizedRect, digits = 12): void {
  expect(actual.x0).toBeCloseTo(expected.x0, digits);
  expect(actual.y0).toBeCloseTo(expected.y0, digits);
  expect(actual.x1).toBeCloseTo(expected.x1, digits);
  expect(actual.y1).toBeCloseTo(expected.y1, digits);
}

describe("pdfGeometry validation helpers", () => {
  it("validates 1-based physical page numbers", () => {
    expect(isValidPageNo(1)).toBe(true);
    expect(isValidPageNo(40)).toBe(true);

    for (const bad of [0, -1, -100, 1.5, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
      expect(isValidPageNo(bad)).toBe(false);
    }
  });

  it("validates geometry versions strictly", () => {
    expect(SUPPORTED_GEOMETRY_VERSION).toBe("1.0");
    expect(isSupportedGeometryVersion("1.0")).toBe(true);
    expect(isSupportedGeometryVersion("2.0", "2.0")).toBe(true);

    for (const bad of [null, undefined, "", " ", " 1.0", "1.0 ", "2.0", "1.0.0"]) {
      expect(isSupportedGeometryVersion(bad)).toBe(false);
    }
  });

  it("normalizes extra rotations and rejects invalid angles", () => {
    expect(normalizeExtraRotation(0)).toBe(0);
    expect(normalizeExtraRotation(-0)).toBe(0);
    expect(Object.is(normalizeExtraRotation(-0), 0)).toBe(true);
    expect(normalizeExtraRotation(90)).toBe(90);
    expect(normalizeExtraRotation(180)).toBe(180);
    expect(normalizeExtraRotation(270)).toBe(270);
    expect(normalizeExtraRotation(360)).toBe(0);
    expect(normalizeExtraRotation(-90)).toBe(270);
    expect(normalizeExtraRotation(450)).toBe(90);
    expect(normalizeExtraRotation(-180)).toBe(180);

    for (const bad of [45, -45, 90.5, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
      expect(normalizeExtraRotation(bad)).toBeNull();
    }
  });

  it("enforces strict [0, 1] normalized rectangle bounds with no epsilon", () => {
    expect(isValidNormalizedRect({ x0: 0, y0: 0, x1: 1, y1: 1 })).toBe(true);
    expect(isValidNormalizedRect({ x0: -0, y0: -0, x1: 0.5, y1: 0.25 })).toBe(true);

    const invalidRects: NormalizedRect[] = [
      { x0: -1e-9, y0: 0, x1: 0.5, y1: 0.5 },
      { x0: 0, y0: -1e-9, x1: 0.5, y1: 0.5 },
      { x0: 0, y0: 0, x1: 1 + 1e-9, y1: 0.5 },
      { x0: 0, y0: 0, x1: 0.5, y1: 1 + 1e-9 },
      { x0: 0.5, y0: 0.1, x1: 0.5, y1: 0.5 },
      { x0: 0.6, y0: 0.1, x1: 0.5, y1: 0.5 },
      { x0: 0.1, y0: 0.5, x1: 0.5, y1: 0.5 },
      { x0: 0.1, y0: 0.6, x1: 0.5, y1: 0.5 },
      { x0: Number.NaN, y0: 0, x1: 0.5, y1: 0.5 },
      { x0: 0, y0: Number.POSITIVE_INFINITY, x1: 0.5, y1: 0.5 },
      { x0: 0, y0: 0, x1: Number.NEGATIVE_INFINITY, y1: 0.5 },
      { x0: 0, y0: 0, x1: 0.5, y1: Number.NaN },
    ];
    for (const rect of invalidRects) {
      expect(isValidNormalizedRect(rect)).toBe(false);
    }
  });
});

describe("pdfGeometry rotation and inverse transforms", () => {
  const sample: NormalizedRect = { x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.35 };

  it("matches Blueprint Section 12 forward clockwise rotation table exactly", () => {
    expectRectClose(rotateRect(sample, 0), { x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.35 });
    expectRectClose(rotateRect(sample, 90), { x0: 0.65, y0: 0.1, x1: 0.8, y1: 0.4 });
    expectRectClose(rotateRect(sample, 180), { x0: 0.6, y0: 0.65, x1: 0.9, y1: 0.8 });
    expectRectClose(rotateRect(sample, 270), { x0: 0.2, y0: 0.6, x1: 0.35, y1: 0.9 });
  });

  it("round-trips forward and inverse rotations for all four angles", () => {
    for (const rotation of ALL_ROTATIONS) {
      const rotated = rotateRect(sample, rotation);
      expect(isValidNormalizedRect(rotated)).toBe(true);
      const restored = unrotateRect(rotated, rotation);
      expectRectClose(restored, sample);
    }
  });

  it("normalizes negative zero in rotateRect and unrotateRect", () => {
    const edge: NormalizedRect = { x0: -0, y0: -0, x1: 1, y1: 1 };
    for (const rotation of ALL_ROTATIONS) {
      const r = rotateRect(edge, rotation);
      expect(Object.is(r.x0, -0)).toBe(false);
      expect(Object.is(r.y0, -0)).toBe(false);
      expect(Object.is(r.x1, -0)).toBe(false);
      expect(Object.is(r.y1, -0)).toBe(false);

      const u = unrotateRect(r, rotation);
      expect(Object.is(u.x0, -0)).toBe(false);
      expect(Object.is(u.y0, -0)).toBe(false);
    }
  });

  it("throws RangeError when untyped callers pass invalid extra rotations", () => {
    expect(() => rotateRect(sample, 45 as ExtraRotation)).toThrow(RangeError);
    expect(() => unrotateRect(sample, 45 as ExtraRotation)).toThrow(RangeError);
  });
});

describe("pdfGeometry CSS-pixel viewport projection and inverse", () => {
  const sample: NormalizedRect = { x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.35 };
  const displayedViewport = { width: 630, height: 450 };

  it("scales canonical rects into CSS pixels and round-trips manual selections at all rotations", () => {
    for (const rotation of ALL_ROTATIONS) {
      const px = canonicalRectToViewport(sample, displayedViewport, rotation);
      expect(px).not.toBeNull();
      const restored = viewportRectToCanonical(px!, displayedViewport, rotation);
      expect(restored).not.toBeNull();
      expectRectClose(restored!, sample);
    }
  });

  it("matches explicit CSS-pixel values on rotated displayed viewport", () => {
    const px0 = canonicalRectToViewport(sample, { width: 450, height: 630 }, 0);
    expect(px0).not.toBeNull();
    expect(px0!.left).toBeCloseTo(45, 10);
    expect(px0!.top).toBeCloseTo(126, 10);
    expect(px0!.width).toBeCloseTo(135, 10);
    expect(px0!.height).toBeCloseTo(94.5, 10);

    const px90 = canonicalRectToViewport(sample, displayedViewport, 90);
    expect(px90).not.toBeNull();
    expect(px90!.left).toBeCloseTo(0.65 * 630, 10);
    expect(px90!.top).toBeCloseTo(0.1 * 450, 10);
    expect(px90!.width).toBeCloseTo(0.15 * 630, 10);
    expect(px90!.height).toBeCloseTo(0.3 * 450, 10);
  });

  it("normalizes negative zero in viewport conversion outputs", () => {
    const px = canonicalRectToViewport({ x0: -0, y0: -0, x1: 1, y1: 1 }, displayedViewport, 0);
    expect(px).not.toBeNull();
    expect(Object.is(px!.left, -0)).toBe(false);
    expect(Object.is(px!.top, -0)).toBe(false);

    const canon = viewportRectToCanonical(
      { left: -0, top: -0, width: 630, height: 450 },
      displayedViewport,
      0,
    );
    expect(canon).not.toBeNull();
    expect(Object.is(canon!.x0, -0)).toBe(false);
    expect(Object.is(canon!.y0, -0)).toBe(false);
  });

  it("returns null on invalid rects, viewports, rotations, or out-of-bounds manual selections", () => {
    expect(canonicalRectToViewport({ x0: 0, y0: 0, x1: 1.01, y1: 0.5 }, displayedViewport)).toBeNull();
    expect(canonicalRectToViewport(sample, { width: 0, height: 450 })).toBeNull();
    expect(canonicalRectToViewport(sample, { width: 630, height: -10 })).toBeNull();
    expect(canonicalRectToViewport(sample, { width: Number.NaN, height: 450 })).toBeNull();
    expect(canonicalRectToViewport(sample, displayedViewport, 45 as ExtraRotation)).toBeNull();

    // Out-of-bounds manual selections return null with no silent clamping.
    expect(
      viewportRectToCanonical({ left: -0.5, top: 10, width: 50, height: 20 }, displayedViewport),
    ).toBeNull();
    expect(
      viewportRectToCanonical({ left: 600, top: 10, width: 31, height: 20 }, displayedViewport),
    ).toBeNull();
    expect(
      viewportRectToCanonical({ left: 10, top: 440, width: 50, height: 11 }, displayedViewport),
    ).toBeNull();
    expect(
      viewportRectToCanonical({ left: 10, top: 10, width: 0, height: 20 }, displayedViewport),
    ).toBeNull();
    expect(
      viewportRectToCanonical({ left: 10, top: 10, width: 20, height: -5 }, displayedViewport),
    ).toBeNull();
    expect(
      viewportRectToCanonical({ left: Number.NaN, top: 10, width: 20, height: 20 }, displayedViewport),
    ).toBeNull();
    expect(
      viewportRectToCanonical({ left: 10, top: 10, width: 20, height: 20 }, { width: 0, height: 450 }),
    ).toBeNull();
    expect(
      viewportRectToCanonical(
        { left: 10, top: 10, width: 20, height: 20 },
        displayedViewport,
        135 as ExtraRotation,
      ),
    ).toBeNull();
  });
});

describe("resolveEvidenceHighlight", () => {
  const multiPageRegions: readonly EvidenceRegion[] = [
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

  it("returns exact location for valid multi-page evidence with quoteMatchedToWords === true", () => {
    const res = resolveEvidenceHighlight({
      pageNo: 1,
      quote: "Creator grants brand paid social usage.",
      quoteVerified: true,
      geometryVersion: "1.0",
      regions: multiPageRegions,
      quoteMatchedToWords: true,
    });

    expect(res.locationQuality).toBe("exact");
    expect(res.fallbackMessage).toBeNull();
    expect(res.shouldSearchTextLayer).toBe(false);
    expect(res.quoteVerified).toBe(true);
    expect(res.regions).toEqual(multiPageRegions);
    // Cloned defensively so caller mutation cannot affect the resolved result.
    expect(res.regions).not.toBe(multiPageRegions);
    expect(res.regions[0]).not.toBe(multiPageRegions[0]);
  });

  it("falls back to page_only when quoteMatchedToWords is false or undefined", () => {
    for (const matched of [false, undefined]) {
      const res = resolveEvidenceHighlight({
        pageNo: 1,
        quote: "Usage runs inside India only.",
        quoteVerified: true,
        geometryVersion: "1.0",
        regions: multiPageRegions,
        quoteMatchedToWords: matched,
      });
      expect(res.locationQuality).toBe("page_only");
      expect(res.fallbackMessage).toBe(EXACT_LOCATION_UNAVAILABLE_MESSAGE);
      expect(res.shouldSearchTextLayer).toBe(true);
      expect(res.regions).toEqual([]);
      expect(res.quoteVerified).toBe(true);
    }
  });

  it("falls back all-or-nothing on missing, invalid, partial-bad, or version-mismatched geometry", () => {
    const badCases: Array<{
      name: string;
      pageNo?: number;
      geometryVersion?: string | null;
      regions?: readonly EvidenceRegion[] | null;
    }> = [
      { name: "invalid pageNo", pageNo: 0, regions: multiPageRegions },
      { name: "missing version", geometryVersion: null, regions: multiPageRegions },
      { name: "mismatched version", geometryVersion: "2.0", regions: multiPageRegions },
      { name: "null regions", regions: null },
      { name: "undefined regions", regions: undefined },
      { name: "empty regions", regions: [] },
      { name: "invalid region page", regions: [{ page: 0, rects: [{ x0: 0.1, y0: 0.1, x1: 0.2, y1: 0.2 }] }] },
      { name: "empty rects in region", regions: [{ page: 1, rects: [] }] },
      {
        name: "partial invalid multi-rect list",
        regions: [
          {
            page: 1,
            rects: [
              { x0: 0.1, y0: 0.2, x1: 0.5, y1: 0.25 },
              { x0: 0.1, y0: 0.26, x1: 1.0001, y1: 0.3 },
            ],
          },
        ],
      },
      {
        name: "valid page 1 paired with invalid page 2",
        regions: [
          { page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.5, y1: 0.25 }] },
          { page: 2, rects: [{ x0: 0.4, y0: 0.2, x1: 0.4, y1: 0.3 }] },
        ],
      },
      {
        name: "NaN coordinate",
        regions: [{ page: 1, rects: [{ x0: Number.NaN, y0: 0.1, x1: 0.5, y1: 0.2 }] }],
      },
    ];

    for (const tc of badCases) {
      const res = resolveEvidenceHighlight({
        pageNo: tc.pageNo ?? 1,
        quote: "Clause quote",
        quoteVerified: true,
        geometryVersion: tc.geometryVersion === undefined ? "1.0" : tc.geometryVersion,
        regions: tc.regions,
        quoteMatchedToWords: true,
      });
      expect(res.locationQuality, tc.name).toBe("page_only");
      expect(res.fallbackMessage, tc.name).toBe(EXACT_LOCATION_UNAVAILABLE_MESSAGE);
      expect(res.shouldSearchTextLayer, tc.name).toBe(true);
      expect(res.regions, tc.name).toEqual([]);
    }
  });

  it("keeps quoteVerified and locationQuality completely independent (2x2 matrix)", () => {
    const cases = [
      { quoteVerified: true, matched: true, regions: multiPageRegions, expectedQuality: "exact" },
      { quoteVerified: true, matched: false, regions: multiPageRegions, expectedQuality: "page_only" },
      { quoteVerified: false, matched: true, regions: multiPageRegions, expectedQuality: "exact" },
      { quoteVerified: false, matched: false, regions: null, expectedQuality: "page_only" },
    ] as const;

    for (const tc of cases) {
      const res = resolveEvidenceHighlight({
        pageNo: 1,
        quote: "Test quote",
        quoteVerified: tc.quoteVerified,
        geometryVersion: "1.0",
        regions: tc.regions,
        quoteMatchedToWords: tc.matched,
      });
      expect(res.quoteVerified).toBe(tc.quoteVerified);
      expect(res.locationQuality).toBe(tc.expectedQuality);
      expect(res.fallbackMessage).toBe(
        tc.expectedQuality === "exact" ? null : EXACT_LOCATION_UNAVAILABLE_MESSAGE,
      );
    }
  });
});

describe("projectRegionsToViewport", () => {
  const multiPageRegions: readonly EvidenceRegion[] = [
    { page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.5, y1: 0.3 }] },
    { page: 3, rects: [{ x0: 0.2, y0: 0.4, x1: 0.6, y1: 0.5 }] },
    { page: 2, rects: [{ x0: 0.1, y0: 0.1, x1: 0.4, y1: 0.2 }] },
    { page: 3, rects: [{ x0: 0.2, y0: 0.6, x1: 0.6, y1: 0.7 }] },
  ];

  it("projects available pages and reports missing viewports explicitly in pendingPageNos", () => {
    const res = projectRegionsToViewport(
      multiPageRegions,
      (pageNo) => (pageNo === 1 ? { width: 600, height: 800 } : null),
      0,
    );

    expect(res.locationQuality).toBe("exact");
    expect(res.fallbackMessage).toBeNull();
    expect(res.regions).toHaveLength(1);
    expect(res.regions[0].page).toBe(1);
    expect(res.regions[0].rects).toHaveLength(1);
    expect(res.regions[0].rects[0].left).toBeCloseTo(60, 10);
    expect(res.regions[0].rects[0].top).toBeCloseTo(160, 10);
    expect(res.regions[0].rects[0].width).toBeCloseTo(240, 10);
    expect(res.regions[0].rects[0].height).toBeCloseTo(80, 10);
    // Sorted and deduplicated; pages 2 and 3 are NOT silently discarded.
    expect(res.pendingPageNos).toEqual([2, 3]);
  });

  it("treats non-positive or non-finite viewport dimensions as pending rather than dropping silently", () => {
    const res = projectRegionsToViewport(
      [{ page: 2, rects: [{ x0: 0.1, y0: 0.1, x1: 0.5, y1: 0.2 }] }],
      () => ({ width: Number.NaN, height: 800 }),
      0,
    );
    expect(res.locationQuality).toBe("exact");
    expect(res.regions).toEqual([]);
    expect(res.pendingPageNos).toEqual([2]);
  });

  it("falls back all-or-nothing on invalid geometry or invalid rotation", () => {
    const badRegions: readonly EvidenceRegion[] = [
      { page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.5, y1: 0.3 }] },
      { page: 2, rects: [{ x0: 0.1, y0: 0.2, x1: 1.5, y1: 0.3 }] },
    ];
    const res = projectRegionsToViewport(badRegions, () => ({ width: 600, height: 800 }), 0);
    expect(res).toEqual({
      locationQuality: "page_only",
      fallbackMessage: EXACT_LOCATION_UNAVAILABLE_MESSAGE,
      regions: [],
      pendingPageNos: [],
    });

    const badRot = projectRegionsToViewport(
      multiPageRegions,
      () => ({ width: 600, height: 800 }),
      45 as ExtraRotation,
    );
    expect(badRot.locationQuality).toBe("page_only");
    expect(badRot.regions).toEqual([]);
    expect(badRot.pendingPageNos).toEqual([]);
  });
});
