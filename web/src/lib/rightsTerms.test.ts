import { describe, expect, it } from "vitest";

import { resolveEvidenceHighlight } from "./pdfGeometry";
import {
  ALL_TERM_CATEGORIES,
  MAX_QUOTE_LENGTH,
  createEmptyTerm,
  mapEvidenceToHighlight,
  validateEvidenceInput,
  validateRelationInput,
  validateTermPayload,
  type RelationEndpointSummary,
  type UsageTerm,
} from "./rightsTerms";
import { buildAgreementReviewPath, buildHomePath, isUuid, parseRoute } from "./routes";

const AGREEMENT_ID = "11111111-1111-1111-1111-111111111111";
const DOCUMENT_ID = "22222222-2222-2222-2222-222222222222";

describe("rightsTerms", () => {
  it("builds valid conservative defaults for all seven categories", () => {
    expect(ALL_TERM_CATEGORIES).toEqual([
      "usage",
      "editing",
      "approval",
      "exclusivity",
      "ownership",
      "extension_option",
      "termination",
    ]);
    for (const category of ALL_TERM_CATEGORIES) {
      const term = createEmptyTerm(category);
      expect(term.category).toBe(category);
      expect(validateTermPayload(term)).toEqual([]);
    }
  });

  it("enforces stated/unstated/unclear, StartSpec, EndSpec, and territory invariants", () => {
    const validUsage: UsageTerm = {
      category: "usage",
      effect: "grant",
      scope: {
        usage_types: { state: "stated", note: null, values: ["organic", "paid"] },
        channels: { state: "stated", note: null, values: ["instagram"] },
      },
      territory: { state: "stated", note: null, mode: "include", codes: ["IN", "us"] },
      start: { kind: "anchor", on_date: null, anchor: "first_publication", months: 0, days: 0 },
      end: { kind: "duration", on_date: null, anchor: "licence_start", months: 12, days: 0 },
      preconditions: [{ kind: "payment", description: "Invoice paid in full" }],
      obligations: ["Credit @creator"],
    };
    expect(validateTermPayload(validUsage)).toEqual([]);

    const badUsage: UsageTerm = {
      category: "usage",
      effect: "grant",
      scope: {
        usage_types: { state: "stated", note: null, values: [] },
        channels: { state: "unstated", note: null, values: ["instagram"] },
      },
      territory: { state: "stated", note: null, mode: "include", codes: ["IN", "in", "IND"] },
      start: { kind: "fixed", on_date: "2026-02-30", anchor: "signature", months: 1, days: 0 },
      end: { kind: "duration", on_date: "2027-01-01", anchor: "licence_start", months: 0, days: 0 },
      preconditions: [{ kind: "payment", description: "   " }],
      obligations: [""],
    };
    const issues = validateTermPayload(badUsage);
    expect(issues.length).toBeGreaterThanOrEqual(8);
    expect(issues.some((i) => i.message.includes("Duplicate territory code"))).toBe(true);
    expect(issues.some((i) => i.message.includes("Duration must be positive"))).toBe(true);
    expect(issues.some((i) => i.message.includes("2026") || i.message.includes("YYYY-MM-DD"))).toBe(true);

    const approval = createEmptyTerm("approval");
    if (approval.category === "approval") {
      approval.approver = { state: "unstated", note: null, value: "Brand legal" };
      approval.method = { state: "stated", note: null, value: "   " };
      expect(validateTermPayload(approval)).toHaveLength(2);
    }

    const worldwideEmpty = createEmptyTerm("usage");
    if (worldwideEmpty.category === "usage") {
      worldwideEmpty.territory = { state: "stated", note: null, mode: "worldwide_except", codes: [] };
      expect(validateTermPayload(worldwideEmpty)).toEqual([]);
    }
  });

  it("validates DraftEvidenceInput constraints and geometry bounds", () => {
    expect(
      validateEvidenceInput({
        document_id: DOCUMENT_ID,
        page_no: 1,
        block_ids: ["p1-b01"],
        quote: "Exact clause text",
        regions: [{ page: 1, rects: [{ x0: 0.1, y0: 0.1, x1: 0.5, y1: 0.2 }] }],
        geometry_version: "1.0",
      }),
    ).toEqual([]);

    expect(
      validateEvidenceInput({
        document_id: "",
        page_no: 0,
        block_ids: [],
        quote: "x".repeat(MAX_QUOTE_LENGTH + 1),
        regions: [{ page: 1, rects: [{ x0: 0.5, y0: 0.2, x1: 0.5, y1: 0.3 }] }],
        geometry_version: "9.9",
      }).length,
    ).toBeGreaterThanOrEqual(5);
  });

  it("validates relations: self-loops, effective_from, exception_to opposite effect, and contradicts", () => {
    const terms = new Map<string, RelationEndpointSummary>([
      ["grant-1", { category: "usage", payload: { effect: "grant" } }],
      ["grant-2", { category: "usage", payload: { effect: "grant" } }],
      ["prohibit-1", { category: "usage", payload: { effect: "prohibition" } }],
      ["edit-allow", { category: "editing", payload: { effect: "allow" } }],
      ["edit-prohibit", { category: "editing", payload: { effect: "prohibit" } }],
    ]);

    expect(
      validateRelationInput(
        { from_term_key: "prohibit-1", to_term_key: "grant-1", relation: "exception_to", effective_from: null },
        terms,
      ),
    ).toEqual([]);
    expect(
      validateRelationInput(
        { from_term_key: "edit-prohibit", to_term_key: "edit-allow", relation: "exception_to", effective_from: null },
        terms,
      ),
    ).toEqual([]);
    expect(
      validateRelationInput(
        { from_term_key: "grant-2", to_term_key: "grant-1", relation: "replaces", effective_from: "2027-03-01" },
        terms,
      ),
    ).toEqual([]);
    expect(
      validateRelationInput(
        { from_term_key: "grant-1", to_term_key: "prohibit-1", relation: "contradicts", effective_from: null },
        terms,
      ),
    ).toEqual([]);

    expect(
      validateRelationInput(
        { from_term_key: "grant-1", to_term_key: "grant-1", relation: "contradicts", effective_from: null },
        terms,
      ).length,
    ).toBeGreaterThan(0);
    expect(
      validateRelationInput(
        { from_term_key: "grant-1", to_term_key: "prohibit-1", relation: "contradicts", effective_from: "2027-03-01" },
        terms,
      ).some((i) => i.field === "effective_from"),
    ).toBe(true);
    expect(
      validateRelationInput(
        { from_term_key: "grant-1", to_term_key: "grant-2", relation: "exception_to", effective_from: null },
        terms,
      ).some((i) => i.message.includes("opposite effects")),
    ).toBe(true);
    expect(
      validateRelationInput(
        { from_term_key: "grant-1", to_term_key: "edit-prohibit", relation: "exception_to", effective_from: null },
        terms,
      ).some((i) => i.message.includes("same category")),
    ).toBe(true);
  });

  it("bridges DraftEvidenceResponse to T15 PdfViewer highlight input accurately", () => {
    const exactRegion = [{ page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.8, y1: 0.3 }] }];

    const exactInput = mapEvidenceToHighlight({
      page_no: 1,
      quote: "Brand may use content",
      quote_verified: true,
      location_quality: "exact",
      geometry_version: "1.0",
      regions: exactRegion,
    });
    expect(exactInput.quoteMatchedToWords).toBe(true);
    expect(resolveEvidenceHighlight(exactInput).locationQuality).toBe("exact");

    // Independent flags: quote_verified=true with page_only keeps verified flag but yields zero rects.
    const pageOnlyVerified = mapEvidenceToHighlight({
      page_no: 1,
      quote: "Brand may use content",
      quote_verified: true,
      location_quality: "page_only",
      geometry_version: "1.0",
      regions: exactRegion,
    });
    expect(pageOnlyVerified.quoteMatchedToWords).toBe(false);
    expect(pageOnlyVerified.regions).toEqual([]);
    const resolvedFallback = resolveEvidenceHighlight(pageOnlyVerified);
    expect(resolvedFallback.quoteVerified).toBe(true);
    expect(resolvedFallback.locationQuality).toBe("page_only");
    expect(resolvedFallback.regions).toEqual([]);

    // Unverified evidence never produces exact highlights even if regions are present.
    const unverified = mapEvidenceToHighlight({
      page_no: 2,
      quote: "Scanned manual clause",
      quote_verified: false,
      location_quality: "exact",
      geometry_version: "1.0",
      regions: exactRegion,
    });
    expect(unverified.quoteMatchedToWords).toBe(false);
    expect(unverified.regions).toEqual([]);
    const resolvedUnverified = resolveEvidenceHighlight(unverified);
    expect(resolvedUnverified.quoteVerified).toBe(false);
    expect(resolvedUnverified.locationQuality).toBe("page_only");
  });
});

describe("routes", () => {
  it("parses and builds home and agreement review paths with optional documentId", () => {
    expect(isUuid(AGREEMENT_ID)).toBe(true);
    expect(isUuid("not-a-uuid")).toBe(false);
    expect(buildHomePath()).toBe("/");
    expect(parseRoute("/")).toEqual({ kind: "home" });

    expect(buildAgreementReviewPath(AGREEMENT_ID)).toBe(`/agreements/${AGREEMENT_ID}/review`);
    expect(buildAgreementReviewPath(AGREEMENT_ID, DOCUMENT_ID)).toBe(
      `/agreements/${AGREEMENT_ID}/review?documentId=${DOCUMENT_ID}`,
    );

    expect(parseRoute(`/agreements/${AGREEMENT_ID}/review`)).toEqual({
      kind: "agreement_review",
      agreementId: AGREEMENT_ID,
      documentId: null,
      invalidDocumentId: false,
    });
    expect(parseRoute(`/agreements/${AGREEMENT_ID}/review`, `?documentId=${DOCUMENT_ID}&foo=bar`)).toEqual({
      kind: "agreement_review",
      agreementId: AGREEMENT_ID,
      documentId: DOCUMENT_ID,
      invalidDocumentId: false,
    });
    expect(parseRoute(`/agreements/${AGREEMENT_ID}/review`, "?documentId=invalid")).toEqual({
      kind: "agreement_review",
      agreementId: AGREEMENT_ID,
      documentId: null,
      invalidDocumentId: true,
    });
    expect(parseRoute(`/agreements/${AGREEMENT_ID}/review`, "?documentId=")).toEqual({
      kind: "agreement_review",
      agreementId: AGREEMENT_ID,
      documentId: null,
      invalidDocumentId: false,
    });
  });

  it("returns not_found for malformed agreement IDs and unknown paths, and throws on invalid builder args", () => {
    expect(parseRoute("/agreements/bad-id/review")).toEqual({
      kind: "not_found",
      pathname: "/agreements/bad-id/review",
    });
    expect(parseRoute(`/agreements/${AGREEMENT_ID}/review/extra`)).toEqual({
      kind: "not_found",
      pathname: `/agreements/${AGREEMENT_ID}/review/extra`,
    });
    expect(parseRoute("/unknown")).toEqual({ kind: "not_found", pathname: "/unknown" });
    expect(() => buildAgreementReviewPath("bad")).toThrow(RangeError);
    expect(() => buildAgreementReviewPath(AGREEMENT_ID, "bad")).toThrow(RangeError);
  });
});
