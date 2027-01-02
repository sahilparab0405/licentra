import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AuthSession } from "../../api/auth";
import type { DraftTermResponse } from "../../api/rights";
import { createEmptyTerm } from "../../lib/rightsTerms";
import { CategoryForm } from "./CategoryForm";
import type { PdfViewerProps } from "./PdfViewer";
import { ReviewWorkspace } from "./ReviewWorkspace";

let lastPdfViewerProps: PdfViewerProps | null = null;

vi.mock("./PdfViewer", () => ({
  PdfViewer: (props: PdfViewerProps) => {
    lastPdfViewerProps = props;
    return (
      <div data-testid="mock-pdf-viewer">
        <span>doc:{props.documentId}</span>
        <span>manual:{String(props.enableManualSelection)}</span>
        <span>quality:{props.evidence ? (props.evidence.quoteMatchedToWords ? "exact" : "page_only") : "none"}</span>
        <span>verified:{props.evidence ? String(props.evidence.quoteVerified) : "none"}</span>
        <button
          type="button"
          onClick={() => props.onPageChange?.(2)}
        >
          Mock go page 2
        </button>
        <button
          type="button"
          onClick={() =>
            props.onManualSelection?.({
              pageNo: 1,
              rect: { x0: 0.1, y0: 0.2, x1: 0.7, y1: 0.3 },
              selectedText: "Clause from PDF drag",
              geometryVersion: "1.0",
            })
          }
        >
          Mock select evidence
        </button>
      </div>
    );
  },
}));

const ORG_ID = "11111111-1111-1111-1111-111111111111";
const USER_ID = "22222222-2222-2222-2222-222222222222";
const AGREEMENT_ID = "33333333-3333-3333-3333-333333333333";
const DOCUMENT_ID = "44444444-4444-4444-4444-444444444444";
const TERM_ID_1 = "55555555-5555-5555-5555-555555555555";
const TERM_ID_2 = "66666666-6666-6666-6666-666666666666";
const EV_EXACT = "77777777-7777-7777-7777-777777777777";
const EV_PAGE_ONLY = "88888888-8888-8888-8888-888888888888";
const NOW = "2027-01-01T00:00:00Z";

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function problemRes(code: string, status: number): Response {
  return new Response(JSON.stringify({ type: "about:blank", title: code, status, code }), {
    status,
    headers: { "content-type": "application/problem+json" },
  });
}

function makeSession(canMutate: boolean): AuthSession {
  return {
    user: { id: USER_ID, email: "reviewer@example.com", display_name: "Arjun Reviewer" },
    active_org_id: ORG_ID,
    expires_at: NOW,
    csrf_token: "test-csrf",
    active_role: canMutate ? "rights_reviewer" : "viewer",
    capabilities: canMutate ? ["confirm_and_publish_rights", "run_checks"] : ["run_checks"],
  };
}

function sampleAgreement() {
  return {
    id: AGREEMENT_ID,
    org_id: ORG_ID,
    brand_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    creator_id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
    campaign_id: null,
    title: "Synthetic Creator Deal",
    signed_on: "2026-12-01",
    timezone: "UTC",
    status: "draft",
    created_at: NOW,
    updated_at: NOW,
    created_by: USER_ID,
  };
}

function sampleTerms(): DraftTermResponse[] {
  return [
    {
      id: TERM_ID_1,
      org_id: ORG_ID,
      agreement_id: AGREEMENT_ID,
      document_id: DOCUMENT_ID,
      run_id: null,
      term_key: "grant-1",
      category: "usage",
      schema_version: "1.0",
      payload: { ...createEmptyTerm("usage"), effect: "grant" } as unknown as Record<string, unknown>,
      review_status: "proposed",
      flags: [],
      reviewed_by: null,
      row_version: 1,
      evidence: [
        {
          id: EV_EXACT,
          draft_term_id: TERM_ID_1,
          document_id: DOCUMENT_ID,
          page_no: 1,
          block_ids: ["p1-b01"],
          quote: "Organic posts permitted",
          quote_verified: true,
          regions: [{ page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.8, y1: 0.3 }] }],
          location_quality: "exact",
          geometry_version: "1.0",
          created_at: NOW,
          created_by: USER_ID,
        },
        {
          id: EV_PAGE_ONLY,
          draft_term_id: TERM_ID_1,
          document_id: DOCUMENT_ID,
          page_no: 2,
          block_ids: [],
          quote: "Scanned fallback clause",
          quote_verified: false,
          regions: [],
          location_quality: "page_only",
          geometry_version: "1.0",
          created_at: NOW,
          created_by: USER_ID,
        },
      ],
      created_at: NOW,
      updated_at: NOW,
      created_by: USER_ID,
    },
    {
      id: TERM_ID_2,
      org_id: ORG_ID,
      agreement_id: AGREEMENT_ID,
      document_id: DOCUMENT_ID,
      run_id: null,
      term_key: "prohibit-1",
      category: "usage",
      schema_version: "1.0",
      payload: { ...createEmptyTerm("usage"), effect: "prohibition" } as unknown as Record<string, unknown>,
      review_status: "proposed",
      flags: [],
      reviewed_by: null,
      row_version: 1,
      evidence: [],
      created_at: NOW,
      updated_at: NOW,
      created_by: USER_ID,
    },
  ];
}

function defaultFetchHandler(terms: DraftTermResponse[] = sampleTerms()) {
  return vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";

    if (url === `/api/v1/agreements/${AGREEMENT_ID}` && method === "GET") {
      return jsonRes(sampleAgreement());
    }
    if (url === `/api/v1/agreements/${AGREEMENT_ID}/draft-terms` && method === "GET") {
      return jsonRes({ items: terms });
    }
    if (url === `/api/v1/agreements/${AGREEMENT_ID}/relations` && method === "GET") {
      return jsonRes({ items: [] });
    }
    if (url === `/api/v1/agreements/${AGREEMENT_ID}/categories` && method === "GET") {
      return jsonRes({ items: [] });
    }
    if (url === `/api/v1/documents/${DOCUMENT_ID}/pages` && method === "GET") {
      return jsonRes({
        items: [
          {
            id: "p1",
            document_id: DOCUMENT_ID,
            page_no: 1,
            width_pt: 612,
            height_pt: 792,
            rotation: 0,
            crop_box: { x0: 0, y0: 0, x1: 612, y1: 792 },
            text_source: "pdf_text",
            geometry_version: "1.0",
            created_at: NOW,
          },
          {
            id: "p2",
            document_id: DOCUMENT_ID,
            page_no: 2,
            width_pt: 612,
            height_pt: 792,
            rotation: 0,
            crop_box: { x0: 0, y0: 0, x1: 612, y1: 792 },
            text_source: "needs_manual",
            geometry_version: "1.0",
            created_at: NOW,
          },
        ],
      });
    }
    if (url.startsWith(`/api/v1/documents/${DOCUMENT_ID}/blocks?page_no=1`)) {
      const hasCursor = url.includes("cursor=c2");
      return jsonRes({
        items: [
          {
            id: hasCursor ? "b2" : "b1",
            document_id: DOCUMENT_ID,
            page_no: 1,
            ordinal: hasCursor ? 2 : 1,
            block_key: hasCursor ? "p1-b02" : "p1-b01",
            section_label: null,
            text: hasCursor ? "Second block text" : "First block text",
            words: [],
            bbox: null,
            created_at: NOW,
          },
        ],
        next_cursor: hasCursor ? null : "c2",
      });
    }
    if (url.startsWith(`/api/v1/documents/${DOCUMENT_ID}/blocks?page_no=2`)) {
      return jsonRes({
        items: [],
        next_cursor: null,
      });
    }
    throw new Error(`Unexpected request: ${method} ${url}`);
  });
}

describe("ReviewWorkspace", () => {
  beforeEach(() => {
    lastPdfViewerProps = null;
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("loads agreement, bridges exact vs page_only evidence, paginates blocks, and excludes Confirm all / Publish / AI UI", async () => {
    vi.stubGlobal("fetch", defaultFetchHandler());

    render(
      <ReviewWorkspace
        agreementId={AGREEMENT_ID}
        urlDocumentId={null}
        invalidUrlDocumentId={false}
        session={makeSession(true)}
        onUnauthenticated={vi.fn()}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );

    expect(await screen.findByText("Synthetic Creator Deal")).toBeInTheDocument();
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${DOCUMENT_ID}`);
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent("manual:true");
    expect(await screen.findByText("First block text")).toBeInTheDocument();
    expect(screen.getByTestId("page-text-source")).toHaveTextContent("pdf_text · v1.0");

    // Load more blocks pagination
    fireEvent.click(screen.getByRole("button", { name: "Load more blocks" }));
    expect(await screen.findByText("Second block text")).toBeInTheDocument();

    // Select exact evidence chip -> exact highlight bridge
    fireEvent.click(screen.getByRole("button", { name: /Organic posts permitted/ }));
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent("quality:exact");
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent("verified:true");

    // Select page_only unverified chip -> fallback bridge and needs_manual badge
    fireEvent.click(screen.getByRole("button", { name: /Scanned fallback clause/ }));
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent("quality:page_only");
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent("verified:false");
    expect(await screen.findByTestId("page-text-source")).toHaveTextContent("needs_manual · v1.0");

    // Guard invariants: NO "Confirm all", NO publication UI, NO AI extraction buttons.
    expect(screen.queryByRole("button", { name: /confirm all/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /publish/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /\b(extract|ai|llm)\b/i })).not.toBeInTheDocument();
    expect(lastPdfViewerProps?.pageGeometryVersion).toBe("1.0");
  });

  it("supports manual Document ID entry on empty agreement and warns on invalid URL documentId", async () => {
    const onNavigate = vi.fn();
    vi.stubGlobal("fetch", defaultFetchHandler([]));

    render(
      <ReviewWorkspace
        agreementId={AGREEMENT_ID}
        urlDocumentId={null}
        invalidUrlDocumentId={true}
        session={makeSession(true)}
        onUnauthenticated={vi.fn()}
        onNavigate={onNavigate}
        onBackHome={vi.fn()}
      />,
    );

    expect(await screen.findByText(/documentId parameter in the URL is not a valid UUID/i)).toBeInTheDocument();
    expect(screen.getByTestId("terms-empty")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Document ID"), { target: { value: "not-a-uuid" } });
    fireEvent.click(screen.getByRole("button", { name: "Load document" }));
    expect(screen.getByText(/valid UUID document identifier/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Document ID"), { target: { value: DOCUMENT_ID } });
    fireEvent.click(screen.getByRole("button", { name: "Load document" }));
    expect(onNavigate).toHaveBeenCalledWith(`/agreements/${AGREEMENT_ID}/review?documentId=${DOCUMENT_ID}`);
    expect(await screen.findByText("First block text")).toBeInTheDocument();
  });

  it("handles 409 row_version_conflict non-destructively and reloads latest on user action", async () => {
    const baseHandler = defaultFetchHandler();
    let listTermsCalls = 0;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url === `/api/v1/draft-terms/${TERM_ID_1}` && method === "PATCH") {
        return problemRes("row_version_conflict", 409);
      }
      if (url === `/api/v1/agreements/${AGREEMENT_ID}/draft-terms` && method === "GET") {
        listTermsCalls += 1;
        const items = sampleTerms();
        if (listTermsCalls >= 2) {
          items[0].row_version = 2;
        }
        return jsonRes({ items });
      }
      return baseHandler(input, init);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ReviewWorkspace
        agreementId={AGREEMENT_ID}
        urlDocumentId={DOCUMENT_ID}
        invalidUrlDocumentId={false}
        session={makeSession(true)}
        onUnauthenticated={vi.fn()}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );

    const grantItem = await screen.findByTestId("term-item-grant-1");
    expect(grantItem).toHaveTextContent("v1");
    fireEvent.click(screen.getAllByRole("button", { name: "Confirm" })[0]);

    const banner = await screen.findByTestId("conflict-banner");
    expect(banner).toHaveTextContent(/modified elsewhere/i);

    fireEvent.click(screen.getByRole("button", { name: "Reload latest" }));
    await waitFor(() => expect(screen.getByTestId("term-item-grant-1")).toHaveTextContent("v2"));
    expect(screen.queryByTestId("conflict-banner")).not.toBeInTheDocument();
  });

  it("creates and deletes relations and saves a category checklist entry", async () => {
    const baseHandler = defaultFetchHandler();
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url === `/api/v1/agreements/${AGREEMENT_ID}/relations` && method === "POST") {
        return jsonRes(
          {
            id: "99999999-9999-9999-9999-999999999999",
            org_id: ORG_ID,
            agreement_id: AGREEMENT_ID,
            from_term_key: "prohibit-1",
            to_term_key: "grant-1",
            relation: "exception_to",
            effective_from: null,
            created_at: NOW,
            created_by: USER_ID,
          },
          201,
        );
      }
      if (url === "/api/v1/relations/99999999-9999-9999-9999-999999999999" && method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      if (url === `/api/v1/agreements/${AGREEMENT_ID}/categories/usage` && method === "PUT") {
        return jsonRes({
          id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
          org_id: ORG_ID,
          agreement_id: AGREEMENT_ID,
          category: "usage",
          state: "present",
          note: "Checked",
          reviewed_by: USER_ID,
          created_at: NOW,
          updated_at: NOW,
          created_by: USER_ID,
        });
      }
      return baseHandler(input, init);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ReviewWorkspace
        agreementId={AGREEMENT_ID}
        urlDocumentId={DOCUMENT_ID}
        invalidUrlDocumentId={false}
        session={makeSession(true)}
        onUnauthenticated={vi.fn()}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );

    await screen.findByText("Synthetic Creator Deal");

    // Relations tab
    fireEvent.click(screen.getByRole("button", { name: /Relations/ }));
    expect(screen.getByTestId("relations-empty")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("From term"), { target: { value: "prohibit-1" } });
    fireEvent.change(screen.getByLabelText("Relation"), { target: { value: "exception_to" } });
    fireEvent.change(screen.getByLabelText("To term"), { target: { value: "grant-1" } });
    fireEvent.click(screen.getByRole("button", { name: "Add relation" }));
    expect(await screen.findByRole("button", { name: "Delete" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByTestId("relations-empty")).toBeInTheDocument();

    // Checklist tab
    fireEvent.click(screen.getByRole("button", { name: /Checklist/ }));
    fireEvent.change(screen.getAllByLabelText("State")[0], { target: { value: "present" } });
    fireEvent.change(screen.getAllByLabelText("Note (optional)")[0], { target: { value: "Checked" } });
    fireEvent.click(screen.getAllByRole("button", { name: "Save" })[0]);
    expect(await screen.findByText("1 of 7 answered")).toBeInTheDocument();
  });

  it("hides mutation controls and disables PDF selection for read-only roles", async () => {
    vi.stubGlobal("fetch", defaultFetchHandler());

    render(
      <ReviewWorkspace
        agreementId={AGREEMENT_ID}
        urlDocumentId={DOCUMENT_ID}
        invalidUrlDocumentId={false}
        session={makeSession(false)}
        onUnauthenticated={vi.fn()}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );

    expect(await screen.findByTestId("readonly-badge")).toBeInTheDocument();
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent("manual:false");
    expect(screen.queryByRole("button", { name: "Add term" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Confirm" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reject" })).not.toBeInTheDocument();
  });

  it("calls onUnauthenticated on 401 and displays error state on 503", async () => {
    const onUnauth = vi.fn();
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockResolvedValue(problemRes("unauthenticated", 401)),
    );

    const { unmount } = render(
      <ReviewWorkspace
        agreementId={AGREEMENT_ID}
        urlDocumentId={DOCUMENT_ID}
        invalidUrlDocumentId={false}
        session={makeSession(true)}
        onUnauthenticated={onUnauth}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );

    await waitFor(() => expect(onUnauth).toHaveBeenCalledTimes(1));
    unmount();

    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockResolvedValue(
        new Response("<html>waking</html>", { status: 503, headers: { "content-type": "text/html" } }),
      ),
    );
    render(
      <ReviewWorkspace
        agreementId={AGREEMENT_ID}
        urlDocumentId={DOCUMENT_ID}
        invalidUrlDocumentId={false}
        session={makeSession(true)}
        onUnauthenticated={vi.fn()}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );
    expect(await screen.findByText(/temporarily unavailable/i)).toBeInTheDocument();
  });

  it("clears pending manual evidence selection when switching documents and blocks mismatched attach (F-2)", async () => {
    const doc2 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
    const terms = sampleTerms();
    terms[1] = {
      ...terms[1],
      document_id: doc2,
      evidence: [
        {
          id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
          draft_term_id: TERM_ID_2,
          document_id: doc2,
          page_no: 1,
          block_ids: ["d2-b01"],
          quote: "Doc 2 clause",
          quote_verified: true,
          regions: [],
          location_quality: "page_only",
          geometry_version: "1.0",
          created_at: NOW,
          created_by: USER_ID,
        },
      ],
    };

    const baseHandler = defaultFetchHandler(terms);
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input);
      if (url === `/api/v1/documents/${doc2}/pages`) return jsonRes({ items: [] });
      if (url.startsWith(`/api/v1/documents/${doc2}/blocks`)) {
        return jsonRes({ items: [], next_cursor: null });
      }
      return baseHandler(input, init);
    });
    vi.stubGlobal("fetch", fetchMock);

    const { unmount } = render(
      <ReviewWorkspace
        agreementId={AGREEMENT_ID}
        urlDocumentId={null}
        invalidUrlDocumentId={false}
        session={makeSession(true)}
        onUnauthenticated={vi.fn()}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );

    await screen.findByText("Synthetic Creator Deal");
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${DOCUMENT_ID}`);

    // Select evidence on doc1 -> opens create form with pending selection from doc1.
    fireEvent.click(screen.getByRole("button", { name: "Mock select evidence" }));
    expect(await screen.findByText(/Clause from PDF drag/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Attach selection" })).toBeInTheDocument();

    // Switch to doc2 via evidence chip click -> doc1 pending selection must NOT transfer to doc2.
    fireEvent.click(screen.getByRole("button", { name: /Doc 2 clause/ }));
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${doc2}`);
    expect(screen.queryByRole("button", { name: "Attach selection" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Clause from PDF drag/)).not.toBeInTheDocument();

    // Switch back to doc1, capture another selection, then switch via Active document dropdown.
    fireEvent.change(screen.getByLabelText("Active document"), { target: { value: DOCUMENT_ID } });
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${DOCUMENT_ID}`);
    fireEvent.click(screen.getByRole("button", { name: "Mock select evidence" }));
    expect(await screen.findByRole("button", { name: "Attach selection" })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Active document"), { target: { value: doc2 } });
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${doc2}`);
    expect(screen.queryByRole("button", { name: "Attach selection" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Clause from PDF drag/)).not.toBeInTheDocument();
    unmount();

    // Direct CategoryForm guard: mismatched pendingSelectionDocumentId cannot attach to activeDocumentId.
    const onCreate = vi.fn().mockResolvedValue(true);
    render(
      <CategoryForm
        mode="create"
        initialCategory="usage"
        activeDocumentId={doc2}
        editingTerm={null}
        pendingSelection={{
          pageNo: 1,
          rect: { x0: 0.1, y0: 0.2, x1: 0.5, y1: 0.3 },
          selectedText: "From doc 1",
          geometryVersion: "1.0",
        }}
        pendingSelectionDocumentId={DOCUMENT_ID}
        submitting={false}
        serverError={null}
        onConsumeSelection={vi.fn()}
        onCreate={onCreate}
        onUpdate={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(screen.getByText(/belongs to a different document/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Attach selection" })).not.toBeInTheDocument();
  });

  it("discards stale block-pagination responses after switching pages or documents (F-3)", async () => {
    const doc2 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
    const terms = sampleTerms();
    terms[1] = { ...terms[1], document_id: doc2 };
    const baseHandler = defaultFetchHandler(terms);

    let resolveLatePage1: ((res: Response) => void) | null = null;
    let resolveLateDoc1: ((res: Response) => void) | null = null;
    let page1CursorCalls = 0;

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.startsWith(`/api/v1/documents/${DOCUMENT_ID}/blocks?page_no=1`) && url.includes("cursor=c2")) {
        page1CursorCalls += 1;
        // Intentionally ignore AbortSignal to verify stale-response rejection guard.
        return new Promise<Response>((resolve) => {
          if (page1CursorCalls === 1) {
            resolveLatePage1 = resolve;
          } else {
            resolveLateDoc1 = resolve;
          }
        });
      }
      if (url.startsWith(`/api/v1/documents/${DOCUMENT_ID}/blocks?page_no=2`)) {
        const hasCursor = url.includes("cursor=p2-c2");
        return jsonRes({
          items: [
            {
              id: hasCursor ? "p2-b2" : "p2-b1",
              document_id: DOCUMENT_ID,
              page_no: 2,
              ordinal: hasCursor ? 2 : 1,
              block_key: hasCursor ? "p2-b02" : "p2-b01",
              section_label: null,
              text: hasCursor ? "Page 2 second block" : "Page 2 fresh block",
              words: [],
              bbox: null,
              created_at: NOW,
            },
          ],
          next_cursor: hasCursor ? null : "p2-c2",
        });
      }
      if (url === `/api/v1/documents/${doc2}/pages`) return jsonRes({ items: [] });
      if (url.startsWith(`/api/v1/documents/${doc2}/blocks?page_no=1`)) {
        const hasCursor = url.includes("cursor=d2-c2");
        return jsonRes({
          items: [
            {
              id: hasCursor ? "d2-b2" : "d2-b1",
              document_id: doc2,
              page_no: 1,
              ordinal: hasCursor ? 2 : 1,
              block_key: hasCursor ? "d2-b02" : "d2-b01",
              section_label: null,
              text: hasCursor ? "Doc 2 second block" : "Doc 2 fresh block",
              words: [],
              bbox: null,
              created_at: NOW,
            },
          ],
          next_cursor: hasCursor ? null : "d2-c2",
        });
      }
      return baseHandler(input, init);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ReviewWorkspace
        agreementId={AGREEMENT_ID}
        urlDocumentId={null}
        invalidUrlDocumentId={false}
        session={makeSession(true)}
        onUnauthenticated={vi.fn()}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );

    expect(await screen.findByText("First block text")).toBeInTheDocument();

    // Start Load more on page 1, then immediately switch to page 2.
    fireEvent.click(screen.getByRole("button", { name: "Load more blocks" }));
    fireEvent.click(screen.getByRole("button", { name: "Mock go page 2" }));
    expect(await screen.findByText("Page 2 fresh block")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load more blocks" })).toBeInTheDocument();

    // Late page 1 cursor resolves -> flush continuation inside act() and verify zero corruption.
    expect(resolveLatePage1).not.toBeNull();
    await act(async () => {
      resolveLatePage1!(
        jsonRes({
          items: [
            {
              id: "stale-p1",
              document_id: DOCUMENT_ID,
              page_no: 1,
              ordinal: 2,
              block_key: "p1-b02",
              section_label: null,
              text: "STALE PAGE 1 BLOCK",
              words: [],
              bbox: null,
              created_at: NOW,
            },
          ],
          next_cursor: null,
        }),
      );
    });
    expect(screen.getByText("Page 2 fresh block")).toBeInTheDocument();
    expect(screen.queryByText("STALE PAGE 1 BLOCK")).not.toBeInTheDocument();

    // Clicking Load more on page 2 must send page 2's cursor (p2-c2).
    fireEvent.click(screen.getByRole("button", { name: "Load more blocks" }));
    expect(await screen.findByText("Page 2 second block")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/v1/documents/${DOCUMENT_ID}/blocks?page_no=2&cursor=p2-c2`,
      expect.anything(),
    );

    // Switch to doc2, back to doc1 (page 1), trigger Load more, then switch to doc2 via dropdown.
    fireEvent.change(screen.getByLabelText("Active document"), { target: { value: doc2 } });
    expect(await screen.findByText("Doc 2 fresh block")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Active document"), { target: { value: DOCUMENT_ID } });
    expect(await screen.findByText("First block text")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load more blocks" }));
    fireEvent.change(screen.getByLabelText("Active document"), { target: { value: doc2 } });
    expect(await screen.findByText("Doc 2 fresh block")).toBeInTheDocument();

    // Late doc1 cursor resolves -> flush continuation inside act() and verify zero corruption.
    expect(resolveLateDoc1).not.toBeNull();
    await act(async () => {
      resolveLateDoc1!(
        jsonRes({
          items: [
            {
              id: "stale-d1",
              document_id: DOCUMENT_ID,
              page_no: 1,
              ordinal: 2,
              block_key: "p1-b02",
              section_label: null,
              text: "STALE DOC 1 BLOCK",
              words: [],
              bbox: null,
              created_at: NOW,
            },
          ],
          next_cursor: null,
        }),
      );
    });
    expect(screen.getByText("Doc 2 fresh block")).toBeInTheDocument();
    expect(screen.queryByText("STALE DOC 1 BLOCK")).not.toBeInTheDocument();

    // Clicking Load more on doc2 must send doc2's cursor (d2-c2).
    fireEvent.click(screen.getByRole("button", { name: "Load more blocks" }));
    expect(await screen.findByText("Doc 2 second block")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/v1/documents/${doc2}/blocks?page_no=1&cursor=d2-c2`,
      expect.anything(),
    );
  });

  it("ignores stale pagination 401 and error responses after switching pages (F-3)", async () => {
    const baseHandler = defaultFetchHandler();
    let resolveLateUnauth: ((res: Response) => void) | null = null;
    const onUnauthenticated = vi.fn();

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.startsWith(`/api/v1/documents/${DOCUMENT_ID}/blocks?page_no=1`) && url.includes("cursor=c2")) {
        return new Promise<Response>((resolve) => {
          resolveLateUnauth = resolve;
        });
      }
      if (url.startsWith(`/api/v1/documents/${DOCUMENT_ID}/blocks?page_no=2`)) {
        return jsonRes({
          items: [
            {
              id: "p2-ok",
              document_id: DOCUMENT_ID,
              page_no: 2,
              ordinal: 1,
              block_key: "p2-b01",
              section_label: null,
              text: "Page 2 intact block",
              words: [],
              bbox: null,
              created_at: NOW,
            },
          ],
          next_cursor: null,
        });
      }
      return baseHandler(input, init);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ReviewWorkspace
        agreementId={AGREEMENT_ID}
        urlDocumentId={DOCUMENT_ID}
        invalidUrlDocumentId={false}
        session={makeSession(true)}
        onUnauthenticated={onUnauthenticated}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );

    expect(await screen.findByText("First block text")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load more blocks" }));
    fireEvent.click(screen.getByRole("button", { name: "Mock go page 2" }));
    expect(await screen.findByText("Page 2 intact block")).toBeInTheDocument();

    expect(resolveLateUnauth).not.toBeNull();
    await act(async () => {
      resolveLateUnauth!(problemRes("unauthenticated", 401));
    });
    expect(onUnauthenticated).not.toHaveBeenCalled();
    expect(screen.getByText("Page 2 intact block")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
