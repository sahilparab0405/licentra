import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  CSRF_COOKIE_NAME,
  CSRF_HEADER_NAME,
  fetchCurrentSession,
  hasCapability,
} from "./auth";
import {
  createDraftRelation,
  createDraftTerm,
  deleteDraftRelation,
  getAgreement,
  listCategoryReviews,
  listDraftRelations,
  listDraftTerms,
  listPublishedRights,
  listRightsVersions,
  publishRightsVersion,
  updateDraftTerm,
  upsertCategoryReview,
  type AgreementResponse,
  type CategoryReviewResponse,
  type DraftEvidenceResponse,
  type DraftRelationResponse,
  type DraftTermResponse,
  type PublishedRightItemResponse,
  type RightsVersionResponse,
} from "./rights";
import { createEmptyTerm, type DraftEvidenceInput } from "../lib/rightsTerms";
import { buildRightsPath, parseRoute } from "../lib/routes";

const ORG_ID = "11111111-1111-1111-1111-111111111111";
const USER_ID = "22222222-2222-2222-2222-222222222222";
const AGREEMENT_ID = "33333333-3333-3333-3333-333333333333";
const DOCUMENT_ID = "44444444-4444-4444-4444-444444444444";
const TERM_ID = "55555555-5555-5555-5555-555555555555";
const EVIDENCE_ID = "66666666-6666-6666-6666-666666666666";
const RELATION_ID = "77777777-7777-7777-7777-777777777777";
const REVIEW_ID = "88888888-8888-8888-8888-888888888888";
const NOW = "2027-01-01T00:00:00Z";

function jsonRes(body: unknown, status = 200, contentType = "application/json"): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": contentType },
  });
}

function problemRes(code: string, status: number, title = code): Response {
  return jsonRes({ type: "about:blank", title, status, code }, status, "application/problem+json");
}

function sampleAgreement(): AgreementResponse {
  return {
    id: AGREEMENT_ID,
    org_id: ORG_ID,
    brand_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    creator_id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
    campaign_id: null,
    title: "Creator Master Agreement",
    signed_on: "2026-01-15",
    timezone: "UTC",
    status: "draft",
    created_at: NOW,
    updated_at: NOW,
    created_by: USER_ID,
  };
}

function sampleEvidenceResponse(): DraftEvidenceResponse {
  return {
    id: EVIDENCE_ID,
    draft_term_id: TERM_ID,
    document_id: DOCUMENT_ID,
    page_no: 1,
    block_ids: ["p1-b01"],
    quote: "Brand may use content for organic posts.",
    quote_verified: true,
    regions: [{ page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.8, y1: 0.3 }] }],
    location_quality: "exact",
    geometry_version: "1.0",
    created_at: NOW,
    created_by: USER_ID,
  };
}

function sampleTermResponse(overrides: Partial<DraftTermResponse> = {}): DraftTermResponse {
  return {
    id: TERM_ID,
    org_id: ORG_ID,
    agreement_id: AGREEMENT_ID,
    document_id: DOCUMENT_ID,
    run_id: null,
    term_key: "usage-grant-1",
    category: "usage",
    schema_version: "1.0",
    payload: createEmptyTerm("usage") as unknown as Record<string, unknown>,
    review_status: "proposed",
    flags: [],
    reviewed_by: null,
    row_version: 1,
    evidence: [sampleEvidenceResponse()],
    created_at: NOW,
    updated_at: NOW,
    created_by: USER_ID,
    ...overrides,
  };
}

function sampleRelationResponse(): DraftRelationResponse {
  return {
    id: RELATION_ID,
    org_id: ORG_ID,
    agreement_id: AGREEMENT_ID,
    from_term_key: "usage-grant-2",
    to_term_key: "usage-grant-1",
    relation: "replaces",
    effective_from: "2027-02-01",
    created_at: NOW,
    created_by: USER_ID,
  };
}

function sampleCategoryReview(): CategoryReviewResponse {
  return {
    id: REVIEW_ID,
    org_id: ORG_ID,
    agreement_id: AGREEMENT_ID,
    category: "usage",
    state: "present",
    note: "Verified manually",
    reviewed_by: USER_ID,
    created_at: NOW,
    updated_at: NOW,
    created_by: USER_ID,
  };
}

function clearCookies(): void {
  document.cookie = `${CSRF_COOKIE_NAME}=; Max-Age=0; Path=/`;
}

describe("auth session optional fields and hasCapability", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    clearCookies();
  });

  it("accepts legacy AuthSession payloads without optional role/capability fields", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      jsonRes({
        user: { id: USER_ID, email: "a@example.com", display_name: "Alice" },
        active_org_id: ORG_ID,
        expires_at: NOW,
        csrf_token: "csrf-1",
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const res = await fetchCurrentSession();
    expect(res.kind).toBe("ok");
    if (res.kind === "ok") {
      expect(hasCapability(res.data, "confirm_and_publish_rights")).toBe(false);
    }
  });

  it("accepts and exposes valid active_org, active_role, capabilities, and memberships", async () => {
    const org = {
      id: ORG_ID,
      name: "Demo Agency",
      timezone: "UTC",
      is_demo: true,
      expires_at: NOW,
    };
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      jsonRes({
        user: { id: USER_ID, email: "a@example.com", display_name: "Alice" },
        active_org_id: ORG_ID,
        expires_at: NOW,
        csrf_token: "csrf-1",
        active_org: org,
        active_role: "rights_reviewer",
        capabilities: ["confirm_and_publish_rights", "run_checks"],
        memberships: [{ org, role: "rights_reviewer" }],
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const res = await fetchCurrentSession();
    expect(res.kind).toBe("ok");
    if (res.kind === "ok") {
      expect(res.data.active_role).toBe("rights_reviewer");
      expect(hasCapability(res.data, "confirm_and_publish_rights")).toBe(true);
      expect(hasCapability(res.data, "manage_members")).toBe(false);
      expect(hasCapability(null, "confirm_and_publish_rights")).toBe(false);
    }
  });

  it("rejects malformed optional role, capability, active_org, or membership values", async () => {
    const invalidVariants = [
      { active_role: "superadmin" },
      { capabilities: ["confirm_and_publish_rights", "invented_action"] },
      { active_org: { id: ORG_ID, name: "Missing fields" } },
      { memberships: [{ org: { id: ORG_ID, name: "Org", timezone: "UTC", is_demo: false }, role: "bad" }] },
    ];
    for (const extra of invalidVariants) {
      const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
        jsonRes({
          user: { id: USER_ID, email: "a@example.com", display_name: "Alice" },
          active_org_id: ORG_ID,
          expires_at: NOW,
          csrf_token: "csrf-1",
          ...extra,
        }),
      );
      vi.stubGlobal("fetch", fetchMock);
      const res = await fetchCurrentSession();
      expect(res.kind).toBe("unavailable");
    }
  });
});

describe("rights API client", () => {
  beforeEach(() => {
    clearCookies();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    clearCookies();
  });

  it("reads agreement, draft terms, relations, and category reviews with same-origin no-store and AbortSignal", async () => {
    const controller = new AbortController();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonRes(sampleAgreement()))
      .mockResolvedValueOnce(jsonRes({ items: [sampleTermResponse()] }))
      .mockResolvedValueOnce(jsonRes({ items: [sampleRelationResponse()] }))
      .mockResolvedValueOnce(jsonRes({ items: [sampleCategoryReview()] }));
    vi.stubGlobal("fetch", fetchMock);

    const agr = await getAgreement(AGREEMENT_ID, controller.signal);
    const terms = await listDraftTerms(AGREEMENT_ID, controller.signal);
    const rels = await listDraftRelations(AGREEMENT_ID, controller.signal);
    const cats = await listCategoryReviews(AGREEMENT_ID, controller.signal);

    expect(agr).toEqual({ kind: "ok", data: sampleAgreement() });
    expect(terms.kind).toBe("ok");
    expect(rels.kind).toBe("ok");
    expect(cats.kind).toBe("ok");

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      `/api/v1/agreements/${AGREEMENT_ID}`,
      expect.objectContaining({ method: "GET", credentials: "same-origin", cache: "no-store", signal: controller.signal }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      `/api/v1/agreements/${AGREEMENT_ID}/draft-terms`,
      expect.objectContaining({ method: "GET", credentials: "same-origin", cache: "no-store", signal: controller.signal }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      `/api/v1/agreements/${AGREEMENT_ID}/relations`,
      expect.objectContaining({ method: "GET", credentials: "same-origin", cache: "no-store", signal: controller.signal }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      4,
      `/api/v1/agreements/${AGREEMENT_ID}/categories`,
      expect.objectContaining({ method: "GET", credentials: "same-origin", cache: "no-store", signal: controller.signal }),
    );
  });

  it("creates a draft term using CSRF cookie, stripping forbidden client-controlled fields", async () => {
    document.cookie = `${CSRF_COOKIE_NAME}=cookie-csrf-token; Path=/`;
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(jsonRes(sampleTermResponse(), 201));
    vi.stubGlobal("fetch", fetchMock);

    const pollutedEvidence = {
      document_id: DOCUMENT_ID,
      page_no: 1,
      block_ids: ["p1-b01"],
      quote: "Organic posts",
      regions: [{ page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.5, y1: 0.3 }] }],
      geometry_version: "1.0",
      quote_verified: true,
      location_quality: "exact",
    } as DraftEvidenceInput;

    const pollutedBody = {
      document_id: DOCUMENT_ID,
      term_key: "usage-grant-1",
      category: "usage" as const,
      payload: createEmptyTerm("usage"),
      evidence: [pollutedEvidence],
      org_id: ORG_ID,
    };

    const res = await createDraftTerm(AGREEMENT_ID, pollutedBody, {
      csrfTokenFallback: "fallback-ignored",
    });
    expect(res.kind).toBe("ok");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`/api/v1/agreements/${AGREEMENT_ID}/draft-terms`);
    expect(init?.method).toBe("POST");
    expect(init?.credentials).toBe("same-origin");
    expect(init?.cache).toBe("no-store");
    const headers = init?.headers as Headers;
    expect(headers.get(CSRF_HEADER_NAME)).toBe("cookie-csrf-token");

    const sent = JSON.parse(String(init?.body)) as Record<string, unknown>;
    expect(sent).not.toHaveProperty("org_id");
    expect(sent.review_status).toBe("proposed");
    const sentEvidence = (sent.evidence as Record<string, unknown>[])[0];
    expect(sentEvidence).not.toHaveProperty("quote_verified");
    expect(sentEvidence).not.toHaveProperty("location_quality");
  });

  it("handles PATCH evidence omitted vs [] vs populated list and uses CSRF fallback", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonRes(sampleTermResponse({ row_version: 2 })))
      .mockResolvedValueOnce(jsonRes(sampleTermResponse({ row_version: 3, evidence: [] })))
      .mockResolvedValueOnce(jsonRes(sampleTermResponse({ row_version: 4 })));
    vi.stubGlobal("fetch", fetchMock);

    await updateDraftTerm(
      TERM_ID,
      { row_version: 1, review_status: "confirmed" },
      { csrfTokenFallback: "fallback-csrf" },
    );
    await updateDraftTerm(
      TERM_ID,
      { row_version: 2, evidence: [] },
      { csrfTokenFallback: "fallback-csrf" },
    );
    await updateDraftTerm(
      TERM_ID,
      {
        row_version: 3,
        evidence: [
          {
            document_id: DOCUMENT_ID,
            page_no: 2,
            block_ids: [],
            quote: "Manual quote",
            regions: [],
            geometry_version: null,
          },
        ],
      },
      { csrfTokenFallback: "fallback-csrf" },
    );

    const headers0 = fetchMock.mock.calls[0][1]?.headers as Headers;
    expect(headers0.get(CSRF_HEADER_NAME)).toBe("fallback-csrf");

    const bodyOmitted = JSON.parse(String(fetchMock.mock.calls[0][1]?.body)) as Record<string, unknown>;
    const bodyCleared = JSON.parse(String(fetchMock.mock.calls[1][1]?.body)) as Record<string, unknown>;
    const bodyReplaced = JSON.parse(String(fetchMock.mock.calls[2][1]?.body)) as Record<string, unknown>;

    expect(bodyOmitted).not.toHaveProperty("evidence");
    expect(bodyOmitted.row_version).toBe(1);
    expect(bodyCleared.evidence).toEqual([]);
    expect((bodyReplaced.evidence as Record<string, unknown>[]).length).toBe(1);
    expect((bodyReplaced.evidence as Record<string, unknown>[])[0]).not.toHaveProperty("quote_verified");
  });

  it("creates and deletes relations (204) and upserts category reviews with CSRF", async () => {
    document.cookie = `${CSRF_COOKIE_NAME}=rel-csrf; Path=/`;
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonRes(sampleRelationResponse(), 201))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(jsonRes(sampleCategoryReview(), 200));
    vi.stubGlobal("fetch", fetchMock);

    const created = await createDraftRelation(AGREEMENT_ID, {
      from_term_key: "usage-grant-2",
      to_term_key: "usage-grant-1",
      relation: "replaces",
      effective_from: "2027-02-01",
    });
    const deleted = await deleteDraftRelation(RELATION_ID);
    const savedCat = await upsertCategoryReview(AGREEMENT_ID, "usage", {
      state: "present",
      note: "Verified manually",
    });

    expect(created.kind).toBe("ok");
    expect(deleted).toEqual({ kind: "ok", data: null });
    expect(savedCat.kind).toBe("ok");

    expect(fetchMock.mock.calls[0][0]).toBe(`/api/v1/agreements/${AGREEMENT_ID}/relations`);
    expect(fetchMock.mock.calls[0][1]?.method).toBe("POST");
    expect(fetchMock.mock.calls[1][0]).toBe(`/api/v1/relations/${RELATION_ID}`);
    expect(fetchMock.mock.calls[1][1]?.method).toBe("DELETE");
    expect((fetchMock.mock.calls[1][1]?.headers as Headers).get(CSRF_HEADER_NAME)).toBe("rel-csrf");
    expect(fetchMock.mock.calls[2][0]).toBe(`/api/v1/agreements/${AGREEMENT_ID}/categories/usage`);
    expect(fetchMock.mock.calls[2][1]?.method).toBe("PUT");
  });

  it("maps 401, 403, 404, 409 row_version_conflict (no retry), 422, HTML 502/503, and JSON 503", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(problemRes("unauthenticated", 401))
      .mockResolvedValueOnce(problemRes("forbidden", 403))
      .mockResolvedValueOnce(problemRes("document_not_found", 404))
      .mockResolvedValueOnce(problemRes("row_version_conflict", 409))
      .mockResolvedValueOnce(problemRes("invalid_relation_endpoints", 422))
      .mockResolvedValueOnce(new Response("<html>bad gateway</html>", { status: 502, headers: { "content-type": "text/html" } }))
      .mockResolvedValueOnce(new Response("<html>waking</html>", { status: 503, headers: { "content-type": "text/html" } }))
      .mockResolvedValueOnce(problemRes("database_unavailable", 503));
    vi.stubGlobal("fetch", fetchMock);

    expect(await getAgreement(AGREEMENT_ID)).toEqual({ kind: "unauthenticated" });
    expect(await deleteDraftRelation(RELATION_ID)).toMatchObject({ kind: "error", status: 403, code: "forbidden" });
    expect(await getAgreement(AGREEMENT_ID)).toMatchObject({ kind: "error", status: 404, code: "document_not_found" });
    expect(await updateDraftTerm(TERM_ID, { row_version: 1, review_status: "confirmed" })).toMatchObject({
      kind: "error",
      status: 409,
      code: "row_version_conflict",
    });
    expect(await createDraftRelation(AGREEMENT_ID, { from_term_key: "a", to_term_key: "b", relation: "exception_to", effective_from: null })).toMatchObject({
      kind: "error",
      status: 422,
      code: "invalid_relation_endpoints",
    });
    expect(await listDraftTerms(AGREEMENT_ID)).toEqual({ kind: "unavailable" });
    expect(await listDraftTerms(AGREEMENT_ID)).toEqual({ kind: "unavailable" });
    expect(await listDraftTerms(AGREEMENT_ID)).toMatchObject({
      kind: "error",
      status: 503,
      code: "database_unavailable",
    });
    // Ensure 409 triggered zero automatic retries (exact 8 calls for 8 requests).
    expect(fetchMock).toHaveBeenCalledTimes(8);
  });

  it("rejects malformed responses and blank identifiers fail closed without fetching", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonRes({ items: [{ id: TERM_ID, row_version: 0 }] }))
      .mockResolvedValueOnce(jsonRes({ id: RELATION_ID, relation: "invalid_kind" }));
    vi.stubGlobal("fetch", fetchMock);

    expect(await getAgreement("   ")).toMatchObject({ kind: "error", code: "invalid_agreement_id" });
    expect(await updateDraftTerm("", { row_version: 1 })).toMatchObject({ kind: "error", code: "invalid_draft_term_id" });
    expect(await deleteDraftRelation("  ")).toMatchObject({ kind: "error", code: "invalid_relation_id" });
    expect(fetchMock).not.toHaveBeenCalled();

    expect(await listDraftTerms(AGREEMENT_ID)).toMatchObject({ kind: "error", code: "invalid_response" });
    expect(await createDraftRelation(AGREEMENT_ID, { from_term_key: "a", to_term_key: "b", relation: "contradicts", effective_from: null })).toMatchObject({
      kind: "error",
      code: "invalid_response",
    });
  });

  it("rethrows AbortError so callers can cancel cleanly", async () => {
    const abortErr = new DOMException("Aborted", "AbortError");
    vi.stubGlobal("fetch", vi.fn<typeof fetch>().mockRejectedValueOnce(abortErr));
    await expect(listDraftTerms(AGREEMENT_ID)).rejects.toBe(abortErr);
  });

  it("publishes rights version, parses 422 gate errors, and does not retry 409 conflicts", async () => {
    document.cookie = `${CSRF_COOKIE_NAME}=pub-csrf; Path=/`;
    const sampleVersion: RightsVersionResponse = {
      id: "99999999-9999-9999-9999-999999999999",
      org_id: ORG_ID,
      agreement_id: AGREEMENT_ID,
      version_no: 1,
      category_states: {
        usage: "present",
        editing: "confirmed_absent",
        approval: "confirmed_absent",
        exclusivity: "unclear",
        ownership: "confirmed_absent",
        extension_option: "confirmed_absent",
        termination: "confirmed_absent",
      },
      reviewed_document_ids: [DOCUMENT_ID],
      terminated_effective_on: "2027-06-30",
      published_by: USER_ID,
      published_at: NOW,
      created_at: NOW,
      created_by: USER_ID,
      terms: [
        {
          id: TERM_ID,
          rights_version_id: "99999999-9999-9999-9999-999999999999",
          term_key: "usage-1",
          category: "usage",
          schema_version: "1.0",
          payload: { category: "usage", effect: "grant" },
          payload_hash: "a".repeat(64),
          source_document_id: DOCUMENT_ID,
          evidence: [],
          created_at: NOW,
          created_by: USER_ID,
        },
      ],
      relations: [],
    };
    const gateProblem = new Response(
      JSON.stringify({
        type: "about:blank",
        title: "Agreement is not ready to publish",
        status: 422,
        code: "publish_validation_failed",
        errors: [
          {
            code: "missing_verified_evidence",
            message: "Active term requires verified evidence.",
            category: "usage",
            term_key: "usage-1",
          },
          { code: 123, message: "ignored malformed entry" },
        ],
      }),
      { status: 422, headers: { "content-type": "application/problem+json" } },
    );

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonRes(sampleVersion, 201))
      .mockResolvedValueOnce(gateProblem)
      .mockResolvedValueOnce(problemRes("row_version_conflict", 409))
      .mockResolvedValueOnce(problemRes("duplicate_version", 409))
      .mockResolvedValueOnce(problemRes("unauthenticated", 401))
      .mockResolvedValueOnce(
        new Response("<html>waking</html>", { status: 503, headers: { "content-type": "text/html" } }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const okRes = await publishRightsVersion(AGREEMENT_ID, {
      terminated_effective_on: "2027-06-30",
      expected_term_versions: { [TERM_ID]: 2 },
    });
    expect(okRes.kind).toBe("ok");
    expect(fetchMock.mock.calls[0][0]).toBe(`/api/v1/agreements/${AGREEMENT_ID}/publish`);
    expect(fetchMock.mock.calls[0][1]?.method).toBe("POST");
    expect((fetchMock.mock.calls[0][1]?.headers as Headers).get(CSRF_HEADER_NAME)).toBe("pub-csrf");
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      terminated_effective_on: "2027-06-30",
      expected_term_versions: { [TERM_ID]: 2 },
    });

    const gateRes = await publishRightsVersion(AGREEMENT_ID, {});
    expect(gateRes).toMatchObject({
      kind: "error",
      status: 422,
      code: "publish_validation_failed",
      errors: [
        {
          code: "missing_verified_evidence",
          message: "Active term requires verified evidence.",
          category: "usage",
          term_key: "usage-1",
        },
      ],
    });

    expect(await publishRightsVersion(AGREEMENT_ID, {})).toMatchObject({
      kind: "error",
      status: 409,
      code: "row_version_conflict",
    });
    expect(await publishRightsVersion(AGREEMENT_ID, {})).toMatchObject({
      kind: "error",
      status: 409,
      code: "duplicate_version",
    });
    expect(await publishRightsVersion(AGREEMENT_ID, {})).toEqual({ kind: "unauthenticated" });
    expect(await publishRightsVersion(AGREEMENT_ID, {})).toEqual({ kind: "unavailable" });
    expect(fetchMock).toHaveBeenCalledTimes(6);
  });

  it("lists versions and published rights preserving unclear and rejecting invalid category_state", async () => {
    const sampleItem: PublishedRightItemResponse = {
      id: TERM_ID,
      rights_version_id: "99999999-9999-9999-9999-999999999999",
      agreement_id: AGREEMENT_ID,
      version_no: 2,
      term_key: "excl-1",
      category: "exclusivity",
      category_state: "unclear",
      payload: { category: "exclusivity", restricted_party: "unclear" },
      payload_hash: "b".repeat(64),
      schema_version: "1.0",
      source_document_id: DOCUMENT_ID,
      terminated_effective_on: null,
      published_at: NOW,
      evidence: [],
      created_at: NOW,
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonRes({ items: [] }, 200))
      .mockResolvedValueOnce(jsonRes({ items: [{ id: "bad", version_no: 1 }] }, 200))
      .mockResolvedValueOnce(jsonRes({ items: [sampleItem], next_cursor: "cur-2" }, 200))
      .mockResolvedValueOnce(
        jsonRes({ items: [{ ...sampleItem, category_state: "approved" }], next_cursor: null }, 200),
      );
    vi.stubGlobal("fetch", fetchMock);

    expect(await listRightsVersions(AGREEMENT_ID)).toEqual({ kind: "ok", data: { items: [] } });
    expect(await listRightsVersions(AGREEMENT_ID)).toMatchObject({
      kind: "error",
      code: "invalid_response",
    });

    const inv = await listPublishedRights({
      agreementId: AGREEMENT_ID,
      category: "exclusivity",
      cursor: "cur-1",
      limit: 20,
    });
    expect(inv).toEqual({ kind: "ok", data: { items: [sampleItem], next_cursor: "cur-2" } });
    expect(fetchMock.mock.calls[2][0]).toBe(
      `/api/v1/rights?agreement_id=${AGREEMENT_ID}&category=exclusivity&cursor=cur-1&limit=20`,
    );

    expect(await listPublishedRights()).toMatchObject({ kind: "error", code: "invalid_response" });

    // Verify /rights route parsing and building.
    expect(parseRoute("/rights")).toEqual({
      kind: "rights_inventory",
      agreementId: null,
      invalidAgreementId: false,
      category: null,
    });
    expect(parseRoute("/rights", `?agreementId=${AGREEMENT_ID}&category=exclusivity`)).toEqual({
      kind: "rights_inventory",
      agreementId: AGREEMENT_ID,
      invalidAgreementId: false,
      category: "exclusivity",
    });
    expect(parseRoute("/rights", "?agreementId=not-a-uuid&category=bogus")).toEqual({
      kind: "rights_inventory",
      agreementId: null,
      invalidAgreementId: true,
      category: null,
    });
    expect(buildRightsPath({ agreementId: AGREEMENT_ID, category: "usage" })).toBe(
      `/rights?agreementId=${AGREEMENT_ID}&category=usage`,
    );
    expect(buildRightsPath()).toBe("/rights");
    expect(() => buildRightsPath({ agreementId: "bad-id" })).toThrow(RangeError);
  });
});
