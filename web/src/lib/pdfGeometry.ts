/**
 * Pure frontend PDF evidence geometry and fallback classification (geometry v1.0).
 *
 * No React, DOM, PDF.js, network, database, or backend dependencies.
 *
 * Coordinate convention (Blueprint Section 12):
 * - Page numbers are 1-based physical page indices.
 * - Canonical coordinates are normalized to [0, 1] on the page as displayed
 *   (crop box applied, then PDF native rotation), origin top-left, x right, y down.
 * - Viewport dimensions passed to projection/inverse helpers must correspond to
 *   the displayed PDF.js viewport using native PDF rotation plus extra clockwise rotation.
 * - Viewport rectangles are expressed in CSS pixels, never canvas device pixels.
 */

export const SUPPORTED_GEOMETRY_VERSION = "1.0" as const;
export const EXACT_LOCATION_UNAVAILABLE_MESSAGE = "Exact location unavailable" as const;

export type ExtraRotation = 0 | 90 | 180 | 270;
export type LocationQuality = "exact" | "page_only";

export interface NormalizedRect {
  readonly x0: number;
  readonly y0: number;
  readonly x1: number;
  readonly y1: number;
}

export interface EvidenceRegion {
  readonly page: number;
  readonly rects: readonly NormalizedRect[];
}

export interface ViewportSize {
  readonly width: number;
  readonly height: number;
}

export interface ViewportRect {
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
}

export interface ResolvedEvidenceRegion {
  readonly page: number;
  readonly rects: readonly ViewportRect[];
}

export interface EvidenceHighlightInput {
  readonly pageNo: number;
  readonly quote: string;
  readonly quoteVerified: boolean;
  readonly geometryVersion: string | null | undefined;
  readonly regions: readonly EvidenceRegion[] | null | undefined;
  readonly quoteMatchedToWords?: boolean;
}

export interface EvidenceHighlightResult {
  readonly pageNo: number;
  readonly quote: string;
  readonly quoteVerified: boolean;
  readonly locationQuality: LocationQuality;
  readonly fallbackMessage: typeof EXACT_LOCATION_UNAVAILABLE_MESSAGE | null;
  readonly regions: readonly EvidenceRegion[];
  readonly shouldSearchTextLayer: boolean;
}

export interface ProjectedRegionsResult {
  readonly locationQuality: LocationQuality;
  readonly fallbackMessage: typeof EXACT_LOCATION_UNAVAILABLE_MESSAGE | null;
  readonly regions: readonly ResolvedEvidenceRegion[];
  readonly pendingPageNos: readonly number[];
}

function normalizeZero(value: number): number {
  return value === 0 ? 0 : value;
}

function cloneNormalizedRect(rect: NormalizedRect): NormalizedRect {
  return {
    x0: normalizeZero(rect.x0),
    y0: normalizeZero(rect.y0),
    x1: normalizeZero(rect.x1),
    y1: normalizeZero(rect.y1),
  };
}

function isValidViewport(viewport: ViewportSize): boolean {
  return (
    Number.isFinite(viewport.width) &&
    Number.isFinite(viewport.height) &&
    viewport.width > 0 &&
    viewport.height > 0
  );
}

/** Return true iff ``pageNo`` is a finite integer >= 1 (1-based physical page index). */
export function isValidPageNo(pageNo: number): boolean {
  return Number.isInteger(pageNo) && pageNo >= 1;
}

/** Return true iff ``version`` matches the expected geometry version exactly (default "1.0"). */
export function isSupportedGeometryVersion(
  version: string | null | undefined,
  expected: string = SUPPORTED_GEOMETRY_VERSION,
): boolean {
  return typeof version === "string" && version === expected;
}

/** Normalize a finite multiple of 90 degrees into {0, 90, 180, 270}, or return null. */
export function normalizeExtraRotation(raw: number): ExtraRotation | null {
  if (!Number.isFinite(raw) || !Number.isInteger(raw) || raw % 90 !== 0) {
    return null;
  }
  const normalized = ((raw % 360) + 360) % 360;
  if (normalized === 0 || normalized === 90 || normalized === 180 || normalized === 270) {
    return normalized;
  }
  return null;
}

/**
 * Validate strict [0, 1] normalized rectangle bounds with zero epsilon and no clamping.
 * Requires all four coordinates finite, 0 <= x0 < x1 <= 1, and 0 <= y0 < y1 <= 1.
 */
export function isValidNormalizedRect(rect: NormalizedRect): boolean {
  const { x0, y0, x1, y1 } = rect;
  if (
    !Number.isFinite(x0) ||
    !Number.isFinite(y0) ||
    !Number.isFinite(x1) ||
    !Number.isFinite(y1)
  ) {
    return false;
  }
  return x0 >= 0 && y0 >= 0 && x1 <= 1 && y1 <= 1 && x0 < x1 && y0 < y1;
}

/** Apply extra clockwise rotation to a normalized top-left [0, 1] rectangle (Blueprint Sec. 12). */
export function rotateRect(rect: NormalizedRect, extraRotation: ExtraRotation): NormalizedRect {
  const angle = normalizeExtraRotation(extraRotation);
  if (angle === null) {
    throw new RangeError(`Unsupported extra rotation: ${String(extraRotation)}`);
  }
  const { x0, y0, x1, y1 } = rect;
  switch (angle) {
    case 0:
      return cloneNormalizedRect(rect);
    case 90:
      return {
        x0: normalizeZero(1 - y1),
        y0: normalizeZero(x0),
        x1: normalizeZero(1 - y0),
        y1: normalizeZero(x1),
      };
    case 180:
      return {
        x0: normalizeZero(1 - x1),
        y0: normalizeZero(1 - y1),
        x1: normalizeZero(1 - x0),
        y1: normalizeZero(1 - y0),
      };
    case 270:
      return {
        x0: normalizeZero(y0),
        y0: normalizeZero(1 - x1),
        x1: normalizeZero(y1),
        y1: normalizeZero(1 - x0),
      };
  }
}

/** Invert ``rotateRect`` for the given extra clockwise rotation (manual selection round-trip). */
export function unrotateRect(rect: NormalizedRect, extraRotation: ExtraRotation): NormalizedRect {
  const angle = normalizeExtraRotation(extraRotation);
  if (angle === null) {
    throw new RangeError(`Unsupported extra rotation: ${String(extraRotation)}`);
  }
  const inverse = ((360 - angle) % 360) as ExtraRotation;
  return rotateRect(rect, inverse);
}

/**
 * Project a canonical [0, 1] rectangle into CSS pixels on the displayed PDF.js viewport
 * (rendered with native PDF rotation + ``extraRotation``). Returns null on invalid inputs.
 */
export function canonicalRectToViewport(
  rect: NormalizedRect,
  viewport: ViewportSize,
  extraRotation: ExtraRotation = 0,
): ViewportRect | null {
  if (!isValidNormalizedRect(rect) || !isValidViewport(viewport)) {
    return null;
  }
  if (normalizeExtraRotation(extraRotation) === null) {
    return null;
  }
  const rotated = rotateRect(rect, extraRotation);
  if (!isValidNormalizedRect(rotated)) {
    return null;
  }
  const left = normalizeZero(rotated.x0 * viewport.width);
  const top = normalizeZero(rotated.y0 * viewport.height);
  const width = normalizeZero((rotated.x1 - rotated.x0) * viewport.width);
  const height = normalizeZero((rotated.y1 - rotated.y0) * viewport.height);
  if (
    !Number.isFinite(left) ||
    !Number.isFinite(top) ||
    !Number.isFinite(width) ||
    !Number.isFinite(height) ||
    width <= 0 ||
    height <= 0
  ) {
    return null;
  }
  return { left, top, width, height };
}

/**
 * Convert a manual CSS-pixel selection rectangle on the displayed PDF.js viewport
 * back into canonical [0, 1] coordinates. Returns null on invalid or out-of-bounds input
 * without silent clamping.
 */
export function viewportRectToCanonical(
  pxRect: ViewportRect,
  viewport: ViewportSize,
  extraRotation: ExtraRotation = 0,
): NormalizedRect | null {
  if (!isValidViewport(viewport)) {
    return null;
  }
  if (normalizeExtraRotation(extraRotation) === null) {
    return null;
  }
  const { left, top, width, height } = pxRect;
  if (
    !Number.isFinite(left) ||
    !Number.isFinite(top) ||
    !Number.isFinite(width) ||
    !Number.isFinite(height) ||
    width <= 0 ||
    height <= 0
  ) {
    return null;
  }
  const right = left + width;
  const bottom = top + height;
  if (
    !Number.isFinite(right) ||
    !Number.isFinite(bottom) ||
    left < 0 ||
    top < 0 ||
    right > viewport.width ||
    bottom > viewport.height
  ) {
    return null;
  }
  const displayNorm: NormalizedRect = {
    x0: normalizeZero(left / viewport.width),
    y0: normalizeZero(top / viewport.height),
    x1: normalizeZero(right / viewport.width),
    y1: normalizeZero(bottom / viewport.height),
  };
  if (!isValidNormalizedRect(displayNorm)) {
    return null;
  }
  const canonical = unrotateRect(displayNorm, extraRotation);
  return isValidNormalizedRect(canonical) ? canonical : null;
}

function areRegionsValid(regions: readonly EvidenceRegion[] | null | undefined): regions is readonly EvidenceRegion[] {
  if (!Array.isArray(regions) || regions.length === 0) {
    return false;
  }
  for (const region of regions) {
    if (!isValidPageNo(region.page)) {
      return false;
    }
    if (!Array.isArray(region.rects) || region.rects.length === 0) {
      return false;
    }
    for (const rect of region.rects) {
      if (!isValidNormalizedRect(rect)) {
        return false;
      }
    }
  }
  return true;
}

/**
 * Classify evidence highlight quality.
 *
 * Rules (M4-4, Blueprint Sec. 12):
 * - Exact location requires valid pageNo, supported geometry version, quoteMatchedToWords === true,
 *   and strictly valid non-empty regions/rects (all-or-nothing).
 * - Any failure produces ``locationQuality: "page_only"`` with empty regions and the exact
 *   fallback message ``"Exact location unavailable"`` — never a guessed rectangle.
 * - ``quoteVerified`` is passed through untouched and remains independent of ``locationQuality``.
 */
export function resolveEvidenceHighlight(input: EvidenceHighlightInput): EvidenceHighlightResult {
  const canHighlightExact =
    isValidPageNo(input.pageNo) &&
    isSupportedGeometryVersion(input.geometryVersion) &&
    input.quoteMatchedToWords === true &&
    areRegionsValid(input.regions);

  if (!canHighlightExact) {
    return {
      pageNo: input.pageNo,
      quote: input.quote,
      quoteVerified: input.quoteVerified,
      locationQuality: "page_only",
      fallbackMessage: EXACT_LOCATION_UNAVAILABLE_MESSAGE,
      regions: [],
      shouldSearchTextLayer: true,
    };
  }

  return {
    pageNo: input.pageNo,
    quote: input.quote,
    quoteVerified: input.quoteVerified,
    locationQuality: "exact",
    fallbackMessage: null,
    regions: input.regions.map((region) => ({
      page: region.page,
      rects: region.rects.map(cloneNormalizedRect),
    })),
    shouldSearchTextLayer: false,
  };
}

/**
 * Project canonical multi-page evidence regions into CSS-pixel viewport rectangles.
 *
 * - Invalid geometry anywhere causes an all-or-nothing ``page_only`` fallback.
 * - Pages whose viewport is not yet available (``viewportForPage`` returns null) are
 *   NOT silently discarded: they are reported explicitly in ``pendingPageNos`` (sorted, unique).
 */
export function projectRegionsToViewport(
  regions: readonly EvidenceRegion[],
  viewportForPage: (pageNo: number) => ViewportSize | null,
  extraRotation: ExtraRotation = 0,
): ProjectedRegionsResult {
  if (normalizeExtraRotation(extraRotation) === null || !areRegionsValid(regions)) {
    return {
      locationQuality: "page_only",
      fallbackMessage: EXACT_LOCATION_UNAVAILABLE_MESSAGE,
      regions: [],
      pendingPageNos: [],
    };
  }

  const projected: ResolvedEvidenceRegion[] = [];
  const pendingSet = new Set<number>();

  for (const region of regions) {
    const viewport = viewportForPage(region.page);
    if (viewport === null || !isValidViewport(viewport)) {
      pendingSet.add(region.page);
      continue;
    }
    const pxRects: ViewportRect[] = [];
    for (const rect of region.rects) {
      const px = canonicalRectToViewport(rect, viewport, extraRotation);
      if (px === null) {
        return {
          locationQuality: "page_only",
          fallbackMessage: EXACT_LOCATION_UNAVAILABLE_MESSAGE,
          regions: [],
          pendingPageNos: [],
        };
      }
      pxRects.push(px);
    }
    projected.push({
      page: region.page,
      rects: pxRects,
    });
  }

  return {
    locationQuality: "exact",
    fallbackMessage: null,
    regions: projected,
    pendingPageNos: Array.from(pendingSet).sort((a, b) => a - b),
  };
}
