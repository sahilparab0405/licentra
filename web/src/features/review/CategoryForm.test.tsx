import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { DraftTermResponse } from "../../api/rights";
import { ALL_TERM_CATEGORIES, createEmptyTerm } from "../../lib/rightsTerms";
import { CategoryForm } from "./CategoryForm";

const DOC_ID = "11111111-1111-1111-1111-111111111111";
const TERM_ID = "22222222-2222-2222-2222-222222222222";
const ORG_ID = "33333333-3333-3333-3333-333333333333";
const AGR_ID = "44444444-4444-4444-4444-444444444444";
const USER_ID = "55555555-5555-5555-5555-555555555555";
const EV_ID = "66666666-6666-6666-6666-666666666666";
const NOW = "2027-01-01T00:00:00Z";

function sampleEditingTerm(overrides: Partial<DraftTermResponse> = {}): DraftTermResponse {
  return {
    id: TERM_ID,
    org_id: ORG_ID,
    agreement_id: AGR_ID,
    document_id: DOC_ID,
    run_id: null,
    term_key: "usage-1",
    category: "usage",
    schema_version: "1.0",
    payload: createEmptyTerm("usage") as unknown as Record<string, unknown>,
    review_status: "proposed",
    flags: [],
    reviewed_by: null,
    row_version: 3,
    evidence: [
      {
        id: EV_ID,
        draft_term_id: TERM_ID,
        document_id: DOC_ID,
        page_no: 1,
        block_ids: ["p1-b01"],
        quote: "Original verified quote",
        quote_verified: true,
        regions: [{ page: 1, rects: [{ x0: 0.1, y0: 0.2, x1: 0.8, y1: 0.3 }] }],
        location_quality: "exact",
        geometry_version: "1.0",
        created_at: NOW,
        created_by: USER_ID,
      },
    ],
    created_at: NOW,
    updated_at: NOW,
    created_by: USER_ID,
    ...overrides,
  };
}

describe("CategoryForm", () => {
  it("supports switching across all seven categories and submits trimmed proposed create body", async () => {
    const onCreate = vi.fn().mockResolvedValue(true);
    render(
      <CategoryForm
        mode="create"
        initialCategory="usage"
        activeDocumentId={DOC_ID}
        editingTerm={null}
        pendingSelection={null}
        submitting={false}
        serverError={null}
        onConsumeSelection={vi.fn()}
        onCreate={onCreate}
        onUpdate={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    const categorySelect = screen.getByLabelText("Category");
    for (const cat of ALL_TERM_CATEGORIES) {
      fireEvent.change(categorySelect, { target: { value: cat } });
      expect((categorySelect as HTMLSelectElement).value).toBe(cat);
    }

    fireEvent.change(categorySelect, { target: { value: "usage" } });
    fireEvent.change(screen.getByLabelText("Term key"), { target: { value: "  grant-main  " } });
    fireEvent.change(screen.getByLabelText(/Quote/), { target: { value: "  Organic posts in India  " } });
    fireEvent.click(screen.getByRole("button", { name: "Add evidence" }));
    fireEvent.click(screen.getByRole("button", { name: "Create draft term" }));

    await waitFor(() => expect(onCreate).toHaveBeenCalledTimes(1));
    const body = onCreate.mock.calls[0][0];
    expect(body.term_key).toBe("grant-main");
    expect(body.review_status).toBe("proposed");
    expect(body.document_id).toBe(DOC_ID);
    expect(body.evidence).toHaveLength(1);
    expect(body.evidence[0].quote).toBe("Organic posts in India");
    expect(body.evidence[0]).not.toHaveProperty("quote_verified");
    expect(body.evidence[0]).not.toHaveProperty("location_quality");
    expect(body).not.toHaveProperty("org_id");
  });

  it("validates three-state invariants inline before submitting", () => {
    const onCreate = vi.fn().mockResolvedValue(true);
    render(
      <CategoryForm
        mode="create"
        initialCategory="approval"
        activeDocumentId={DOC_ID}
        editingTerm={null}
        pendingSelection={null}
        submitting={false}
        serverError={null}
        onConsumeSelection={vi.fn()}
        onCreate={onCreate}
        onUpdate={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    fireEvent.change(screen.getByLabelText("Term key"), { target: { value: "approval-1" } });
    const stateSelects = screen.getAllByLabelText("State");
    // Approver state is the 3rd State select (after usage_types, channels).
    fireEvent.change(stateSelects[2], { target: { value: "stated" } });
    fireEvent.click(screen.getByRole("button", { name: "Create draft term" }));

    expect(screen.getByTestId("form-issues")).toHaveTextContent("Value is required when state is 'stated'.");
    expect(onCreate).not.toHaveBeenCalled();
  });

  it("omits evidence on PATCH when unchanged and sends row_version", async () => {
    const onUpdate = vi.fn().mockResolvedValue(true);
    const term = sampleEditingTerm();
    render(
      <CategoryForm
        mode="edit"
        initialCategory="usage"
        activeDocumentId={DOC_ID}
        editingTerm={term}
        pendingSelection={null}
        submitting={false}
        serverError={null}
        onConsumeSelection={vi.fn()}
        onCreate={vi.fn()}
        onUpdate={onUpdate}
        onCancel={vi.fn()}
      />,
    );

    fireEvent.change(screen.getByLabelText("Review status"), { target: { value: "confirmed" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(onUpdate).toHaveBeenCalledTimes(1));
    expect(onUpdate.mock.calls[0][0]).toBe(TERM_ID);
    const body = onUpdate.mock.calls[0][1];
    expect(body.row_version).toBe(3);
    expect(body.review_status).toBe("confirmed");
    expect(body).not.toHaveProperty("evidence");
  });

  it("sends evidence: [] on PATCH when reviewer removes all evidence and attaches PDF selection", async () => {
    const onUpdate = vi.fn().mockResolvedValue(true);
    const onConsumeSelection = vi.fn();
    const term = sampleEditingTerm();
    const { rerender } = render(
      <CategoryForm
        mode="edit"
        initialCategory="usage"
        activeDocumentId={DOC_ID}
        editingTerm={term}
        pendingSelection={{
          pageNo: 2,
          rect: { x0: 0.1, y0: 0.2, x1: 0.6, y1: 0.3 },
          selectedText: "Selected clause",
          geometryVersion: "1.0",
        }}
        submitting={false}
        serverError={null}
        onConsumeSelection={onConsumeSelection}
        onCreate={vi.fn()}
        onUpdate={onUpdate}
        onCancel={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Attach selection" }));
    expect(onConsumeSelection).toHaveBeenCalledTimes(1);

    rerender(
      <CategoryForm
        mode="edit"
        initialCategory="usage"
        activeDocumentId={DOC_ID}
        editingTerm={term}
        pendingSelection={null}
        submitting={false}
        serverError={null}
        onConsumeSelection={onConsumeSelection}
        onCreate={vi.fn()}
        onUpdate={onUpdate}
        onCancel={vi.fn()}
      />,
    );

    // Remove both evidence rows -> PATCH sends explicit empty array [].
    fireEvent.click(screen.getAllByRole("button", { name: "Remove" })[0]);
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(onUpdate).toHaveBeenCalledTimes(1));
    expect(onUpdate.mock.calls[0][1].evidence).toEqual([]);
  });
});
