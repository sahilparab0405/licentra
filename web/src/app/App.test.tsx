import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PdfViewerProps } from "../features/review/PdfViewer";
import { App } from "./App";

vi.mock("../features/review/PdfViewer", () => ({
  PdfViewer: (props: PdfViewerProps) => (
    <div data-testid="mock-pdf-viewer">
      <span>doc:{props.documentId}</span>
    </div>
  ),
}));

describe("App", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.history.replaceState(null, "", "/");
  });

  it("renders the Licentra header, wake notice integration, and sign-in form", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      if (input === "/api/v1/healthz") {
        return new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (input === "/api/v1/auth/me") {
        return new Response(JSON.stringify({ code: "unauthenticated" }), {
          status: 401,
          headers: { "content-type": "application/problem+json" },
        });
      }
      throw new Error(`Unexpected fetch URL: ${String(input)}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    expect(screen.getByRole("heading", { name: "Licentra" })).toBeInTheDocument();
    expect(screen.getByText("Creator usage-rights management platform.")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith("/api/v1/healthz", expect.anything());
      expect(fetchMock).toHaveBeenCalledWith("/api/v1/auth/me", expect.anything());
    });
  });

  it("triggers one-shot server readiness retry when /me initially hits a cold-start 503", async () => {
    let meCalls = 0;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      if (input === "/api/v1/healthz") {
        return new Response(JSON.stringify({ status: "ok" }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (input === "/api/v1/auth/me") {
        meCalls += 1;
        if (meCalls === 1) {
          return new Response("<html>Application loading</html>", {
            status: 503,
            headers: { "content-type": "text/html" },
          });
        }
        return new Response(JSON.stringify({ code: "unauthenticated" }), {
          status: 401,
          headers: { "content-type": "application/problem+json" },
        });
      }
      throw new Error(`Unexpected fetch URL: ${String(input)}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(meCalls).toBe(2);
  });

  it("syncs active document across Browser Back and Forward after dropdown switch (F-1)", async () => {
    const agrA = "33333333-3333-3333-3333-333333333333";
    const doc1 = "44444444-4444-4444-4444-444444444444";
    const doc2 = "55555555-5555-5555-5555-555555555555";
    const orgId = "11111111-1111-1111-1111-111111111111";
    const userId = "22222222-2222-2222-2222-222222222222";
    const now = "2027-01-01T00:00:00Z";

    const okJson = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "content-type": "application/json" },
      });

    window.history.replaceState(null, "", `/agreements/${agrA}/review?documentId=${doc1}`);
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async (input) => {
        const url = String(input);
        if (url === "/api/v1/healthz") return okJson({ status: "ok" });
        if (url === "/api/v1/auth/me") {
          return okJson({
            user: { id: userId, email: "r@example.com", display_name: "Reviewer" },
            active_org_id: orgId,
            expires_at: now,
            csrf_token: "csrf-1",
            active_role: "rights_reviewer",
            capabilities: ["confirm_and_publish_rights"],
          });
        }
        if (url === `/api/v1/agreements/${agrA}`) {
          return okJson({
            id: agrA,
            org_id: orgId,
            brand_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            creator_id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            campaign_id: null,
            title: "Agreement Alpha",
            signed_on: null,
            timezone: "UTC",
            status: "draft",
            created_at: now,
            updated_at: now,
            created_by: userId,
          });
        }
        if (url === `/api/v1/agreements/${agrA}/draft-terms`) {
          return okJson({
            items: [
              {
                id: "66666666-6666-6666-6666-666666666666",
                org_id: orgId,
                agreement_id: agrA,
                document_id: doc1,
                run_id: null,
                term_key: "t1",
                category: "ownership",
                schema_version: "1.0",
                payload: { category: "ownership", kind: "unclear", details: { state: "unstated", note: null, value: null } },
                review_status: "proposed",
                flags: [],
                reviewed_by: null,
                row_version: 1,
                evidence: [],
                created_at: now,
                updated_at: now,
                created_by: userId,
              },
              {
                id: "77777777-7777-7777-7777-777777777777",
                org_id: orgId,
                agreement_id: agrA,
                document_id: doc2,
                run_id: null,
                term_key: "t2",
                category: "ownership",
                schema_version: "1.0",
                payload: { category: "ownership", kind: "unclear", details: { state: "unstated", note: null, value: null } },
                review_status: "proposed",
                flags: [],
                reviewed_by: null,
                row_version: 1,
                evidence: [],
                created_at: now,
                updated_at: now,
                created_by: userId,
              },
            ],
          });
        }
        if (url === `/api/v1/agreements/${agrA}/relations` || url === `/api/v1/agreements/${agrA}/categories`) {
          return okJson({ items: [] });
        }
        if (url.endsWith("/pages")) return okJson({ items: [] });
        if (url.includes("/blocks")) return okJson({ items: [], next_cursor: null });
        throw new Error(`Unexpected fetch URL: ${url}`);
      }),
    );

    render(<App />);
    expect(await screen.findByText("Agreement Alpha")).toBeInTheDocument();
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${doc1}`);

    // Switch document via dropdown -> URL updates to doc2
    fireEvent.change(screen.getByLabelText("Active document"), { target: { value: doc2 } });
    expect(window.location.search).toBe(`?documentId=${doc2}`);
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${doc2}`);

    // Simulate Browser Back to doc1
    act(() => {
      window.history.replaceState(null, "", `/agreements/${agrA}/review?documentId=${doc1}`);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(await screen.findByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${doc1}`);

    // Simulate Browser Forward to doc2
    act(() => {
      window.history.replaceState(null, "", `/agreements/${agrA}/review?documentId=${doc2}`);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(await screen.findByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${doc2}`);

    // Simulate Browser Back to URL without documentId -> falls back to doc1 from loaded terms
    act(() => {
      window.history.replaceState(null, "", `/agreements/${agrA}/review`);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(await screen.findByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${doc1}`);
  });

  it("resets workspace state and ignores stale responses when switching agreements via popstate (F-1)", async () => {
    const agrA = "33333333-3333-3333-3333-333333333333";
    const agrB = "88888888-8888-8888-8888-888888888888";
    const docA = "44444444-4444-4444-4444-444444444444";
    const docB = "99999999-9999-9999-9999-999999999999";
    const orgId = "11111111-1111-1111-1111-111111111111";
    const userId = "22222222-2222-2222-2222-222222222222";
    const now = "2027-01-01T00:00:00Z";

    const okJson = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "content-type": "application/json" },
      });

    let resolveLateAgrA: ((res: Response) => void) | null = null;
    let resolveLateDocABlocks: ((res: Response) => void) | null = null;
    let holdAgrA = false;

    window.history.replaceState(null, "", `/agreements/${agrA}/review?documentId=${docA}`);
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(async (input) => {
        const url = String(input);
        if (url === "/api/v1/healthz") return okJson({ status: "ok" });
        if (url === "/api/v1/auth/me") {
          return okJson({
            user: { id: userId, email: "r@example.com", display_name: "Reviewer" },
            active_org_id: orgId,
            expires_at: now,
            csrf_token: "csrf-1",
            active_role: "rights_reviewer",
            capabilities: ["confirm_and_publish_rights"],
          });
        }
        if (url === `/api/v1/agreements/${agrA}`) {
          if (holdAgrA) {
            return new Promise<Response>((resolve) => {
              resolveLateAgrA = resolve;
            });
          }
          return okJson({
            id: agrA,
            org_id: orgId,
            brand_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            creator_id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            campaign_id: null,
            title: "Agreement Alpha",
            signed_on: null,
            timezone: "UTC",
            status: "draft",
            created_at: now,
            updated_at: now,
            created_by: userId,
          });
        }
        if (url === `/api/v1/agreements/${agrB}`) {
          return okJson({
            id: agrB,
            org_id: orgId,
            brand_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            creator_id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            campaign_id: null,
            title: "Agreement Beta",
            signed_on: null,
            timezone: "UTC",
            status: "active",
            created_at: now,
            updated_at: now,
            created_by: userId,
          });
        }
        if (url.includes(`/api/v1/documents/${docA}/blocks`)) {
          return new Promise<Response>((resolve) => {
            resolveLateDocABlocks = resolve;
          });
        }
        if (url.endsWith("/draft-terms") || url.endsWith("/relations") || url.endsWith("/categories") || url.endsWith("/pages")) {
          return okJson({ items: [] });
        }
        if (url.includes("/blocks")) return okJson({ items: [], next_cursor: null });
        throw new Error(`Unexpected fetch URL: ${url}`);
      }),
    );

    render(<App />);
    expect(await screen.findByText("Agreement Alpha")).toBeInTheDocument();
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${docA}`);
    expect(resolveLateDocABlocks).not.toBeNull();

    // Open create form on Agreement A so there is agreement-local UI state to verify resets.
    fireEvent.click(screen.getByRole("button", { name: "Add term" }));
    expect(screen.getByRole("heading", { name: "Add manual draft term" })).toBeInTheDocument();

    // Switch to Agreement B via popstate while Agreement A's blocks request is in flight.
    act(() => {
      window.history.replaceState(null, "", `/agreements/${agrB}/review?documentId=${docB}`);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });

    expect(await screen.findByText("Agreement Beta")).toBeInTheDocument();
    expect(screen.getByTestId("mock-pdf-viewer")).toHaveTextContent(`doc:${docB}`);
    expect(screen.queryByRole("heading", { name: "Add manual draft term" })).not.toBeInTheDocument();
    expect(screen.queryByText("Agreement Alpha")).not.toBeInTheDocument();

    // Resolve the late Agreement A blocks response -> must not contaminate Agreement B.
    await act(async () => {
      resolveLateDocABlocks!(
        okJson({
          items: [
            {
              id: "stale-a-b1",
              document_id: docA,
              page_no: 1,
              ordinal: 1,
              block_key: "a-b01",
              section_label: null,
              text: "STALE ALPHA BLOCK",
              words: [],
              bbox: null,
              created_at: now,
            },
          ],
          next_cursor: null,
        }),
      );
    });
    expect(screen.getByText("Agreement Beta")).toBeInTheDocument();
    expect(screen.queryByText("STALE ALPHA BLOCK")).not.toBeInTheDocument();

    // Also prove an in-flight GET /agreements/{agrA} resolving after switching to B cannot overwrite B.
    holdAgrA = true;
    act(() => {
      window.history.replaceState(null, "", `/agreements/${agrA}/review?documentId=${docA}`);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    await waitFor(() => expect(resolveLateAgrA).not.toBeNull());

    act(() => {
      window.history.replaceState(null, "", `/agreements/${agrB}/review?documentId=${docB}`);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(await screen.findByText("Agreement Beta")).toBeInTheDocument();

    await act(async () => {
      resolveLateAgrA!(
        okJson({
          id: agrA,
          org_id: orgId,
          brand_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
          creator_id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
          campaign_id: null,
          title: "Stale Alpha",
          signed_on: null,
          timezone: "UTC",
          status: "draft",
          created_at: now,
          updated_at: now,
          created_by: userId,
        }),
      );
    });
    expect(screen.getByText("Agreement Beta")).toBeInTheDocument();
    expect(screen.queryByText("Stale Alpha")).not.toBeInTheDocument();
  });
});
