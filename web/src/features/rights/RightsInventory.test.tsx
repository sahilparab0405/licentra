import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PublishedRightItemResponse } from "../../api/rights";
import { RightsInventory, StatusBadge } from "./RightsInventory";

const AGR_A = "33333333-3333-3333-3333-333333333333";
const AGR_B = "44444444-4444-4444-4444-444444444444";
const DOC_1 = "55555555-5555-5555-5555-555555555555";
const RV_1 = "66666666-6666-6666-6666-666666666666";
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

function makeItem(overrides: Partial<PublishedRightItemResponse> = {}): PublishedRightItemResponse {
  return {
    id: overrides.id ?? "77777777-7777-7777-7777-777777777777",
    rights_version_id: RV_1,
    agreement_id: AGR_A,
    version_no: 1,
    term_key: "usage-1",
    category: "usage",
    category_state: "present",
    payload: { category: "usage", effect: "prohibition" },
    payload_hash: "e".repeat(64),
    schema_version: "1.0",
    source_document_id: DOC_1,
    terminated_effective_on: null,
    published_at: NOW,
    evidence: [],
    created_at: NOW,
    ...overrides,
  };
}

describe("RightsInventory", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders distinct StatusBadge semantics and never displays unclear as permitted", () => {
    render(
      <div>
        <StatusBadge state="unclear" />
        <StatusBadge state="confirmed_absent" />
        <StatusBadge state="present" />
      </div>,
    );

    const unclearBadge = screen.getByTestId("status-badge-unclear");
    expect(unclearBadge).toHaveTextContent("Unclear — review required");
    expect(unclearBadge.textContent?.toLowerCase()).not.toContain("permitted");
    expect(unclearBadge.className).toContain("review-badge-unclear");

    expect(screen.getByTestId("status-badge-confirmed-absent")).toHaveTextContent("Confirmed absent");
    const presentBadge = screen.getByTestId("status-badge-present");
    expect(presentBadge).toHaveTextContent("Present (stated)");
    expect(presentBadge.textContent?.toLowerCase()).not.toContain("permitted");
  });

  it("loads rights table with unclear state preserved, navigates to review, and validates filters", async () => {
    const onNavigate = vi.fn();
    const onBackHome = vi.fn();
    const unclearItem = makeItem({
      id: "88888888-8888-8888-8888-888888888888",
      term_key: "excl-unclear",
      category: "exclusivity",
      category_state: "unclear",
      payload: { category: "exclusivity", effect: "grant" },
      terminated_effective_on: "2027-12-31",
    });
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      jsonRes({ items: [makeItem(), unclearItem], next_cursor: null }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(
      <RightsInventory
        initialAgreementId={null}
        invalidAgreementId={true}
        initialCategory={null}
        onUnauthenticated={vi.fn()}
        onNavigate={onNavigate}
        onBackHome={onBackHome}
      />,
    );

    expect(screen.getByText(/agreementId parameter in the URL is not a valid UUID/i)).toBeInTheDocument();
    expect(await screen.findByText("excl-unclear")).toBeInTheDocument();
    expect(screen.getByText("Unclear — review required")).toBeInTheDocument();
    expect(screen.getByText("Effect: prohibition")).toBeInTheDocument();
    expect(screen.getByText("Effect: grant")).toBeInTheDocument();
    expect(screen.getByText("Terminated 2027-12-31")).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("button", { name: "Open review" })[0]);
    expect(onNavigate).toHaveBeenCalledWith(`/agreements/${AGR_A}/review?documentId=${DOC_1}`);

    // Invalid UUID rejected client-side without navigating.
    onNavigate.mockClear();
    fireEvent.change(screen.getByLabelText("Agreement ID"), { target: { value: "bad-uuid" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    expect(screen.getByText(/Enter a valid UUID agreement identifier/i)).toBeInTheDocument();
    expect(onNavigate).not.toHaveBeenCalled();

    // Valid filter updates URL.
    fireEvent.change(screen.getByLabelText("Agreement ID"), { target: { value: AGR_B } });
    fireEvent.change(screen.getByLabelText("Category"), { target: { value: "exclusivity" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    expect(onNavigate).toHaveBeenCalledWith(`/rights?agreementId=${AGR_B}&category=exclusivity`);

    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(onNavigate).toHaveBeenCalledWith("/rights");

    fireEvent.click(screen.getByRole("button", { name: "Back home" }));
    expect(onBackHome).toHaveBeenCalledTimes(1);
  });

  it("supports cursor pagination and discards stale pagination responses after filter changes", async () => {
    let resolveStalePage: ((res: Response) => void) | null = null;
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input);
      if (url === "/api/v1/rights") {
        return jsonRes({ items: [makeItem({ id: "10000000-0000-0000-0000-000000000001", term_key: "first-page" })], next_cursor: "cur-1" });
      }
      if (url === "/api/v1/rights?cursor=cur-1") {
        return new Promise<Response>((resolve) => {
          resolveStalePage = resolve;
        });
      }
      if (url === `/api/v1/rights?agreement_id=${AGR_B}`) {
        return jsonRes({
          items: [makeItem({ id: "20000000-0000-0000-0000-000000000002", agreement_id: AGR_B, term_key: "filtered-only" })],
          next_cursor: null,
        });
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const onUnauthenticated = vi.fn();

    const { rerender } = render(
      <RightsInventory
        initialAgreementId={null}
        invalidAgreementId={false}
        initialCategory={null}
        routeVersion={0}
        onUnauthenticated={onUnauthenticated}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );

    expect(await screen.findByText("first-page")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => expect(resolveStalePage).not.toBeNull());

    // Switch filter before cursor response settles.
    rerender(
      <RightsInventory
        initialAgreementId={AGR_B}
        invalidAgreementId={false}
        initialCategory={null}
        routeVersion={1}
        onUnauthenticated={onUnauthenticated}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );

    expect(await screen.findByText("filtered-only")).toBeInTheDocument();
    expect(screen.queryByText("first-page")).not.toBeInTheDocument();

    await act(async () => {
      resolveStalePage!(problemRes("unauthenticated", 401));
    });

    expect(onUnauthenticated).not.toHaveBeenCalled();
    expect(screen.getByText("filtered-only")).toBeInTheDocument();
  });

  it("handles empty, 503 retry, and 401 unauthenticated states", async () => {
    const onUnauthenticated = vi.fn();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonRes({ items: [], next_cursor: null }))
      .mockResolvedValueOnce(
        new Response("<html>waking</html>", { status: 503, headers: { "content-type": "text/html" } }),
      )
      .mockResolvedValueOnce(problemRes("unauthenticated", 401));
    vi.stubGlobal("fetch", fetchMock);

    const { rerender } = render(
      <RightsInventory
        initialAgreementId={null}
        invalidAgreementId={false}
        initialCategory={null}
        onUnauthenticated={onUnauthenticated}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );
    expect(await screen.findByText("No published rights match the current filters.")).toBeInTheDocument();

    rerender(
      <RightsInventory
        initialAgreementId={AGR_A}
        invalidAgreementId={false}
        initialCategory={null}
        onUnauthenticated={onUnauthenticated}
        onNavigate={vi.fn()}
        onBackHome={vi.fn()}
      />,
    );
    expect(await screen.findByText(/server is temporarily unavailable/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(onUnauthenticated).toHaveBeenCalledTimes(1));
  });
});
