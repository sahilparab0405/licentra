import { type FormEvent, useState } from "react";

import type {
  DraftTermCreateBody,
  DraftTermResponse,
  DraftTermUpdateBody,
} from "../../api/rights";
import {
  ALL_TERM_CATEGORIES,
  MAX_QUOTE_LENGTH,
  MAX_TERM_KEY_LENGTH,
  createEmptyTerm,
  validateEvidenceInput,
  validateTermPayload,
  type Anchor,
  type ChannelValue,
  type DimState,
  type DraftEvidenceInput,
  type EditType,
  type EditingEffect,
  type EndAnchor,
  type EndKind,
  type EndSpec,
  type OwnershipKind,
  type Precondition,
  type PreconditionKind,
  type RestrictedParty,
  type Scope,
  type StartKind,
  type StartSpec,
  type Term,
  type TermCategory,
  type TerritoryDim,
  type TerritoryMode,
  type TextDim,
  type UsageEffect,
  type UsageType,
  type ValidationIssue,
} from "../../lib/rightsTerms";
import type { ManualEvidenceSelection } from "./PdfViewer";

export interface CategoryFormProps {
  readonly mode: "create" | "edit";
  readonly initialCategory: TermCategory;
  readonly activeDocumentId: string | null;
  readonly editingTerm: DraftTermResponse | null;
  readonly pendingSelection: ManualEvidenceSelection | null;
  readonly pendingSelectionDocumentId?: string | null;
  readonly submitting: boolean;
  readonly serverError: string | null;
  readonly onConsumeSelection: () => void;
  readonly onCreate: (body: DraftTermCreateBody) => Promise<boolean>;
  readonly onUpdate: (termId: string, body: DraftTermUpdateBody) => Promise<boolean>;
  readonly onCancel: () => void;
}

const DIM_STATES: readonly DimState[] = ["stated", "unstated", "unclear"];
const USAGE_TYPES: readonly UsageType[] = ["organic", "paid", "whitelisted"];
const CHANNELS: readonly ChannelValue[] = [
  "instagram",
  "facebook",
  "tiktok",
  "youtube",
  "website",
  "other",
  "all",
];
const EDIT_TYPES: readonly EditType[] = ["crop", "caption", "cutdown", "audio", "ai_modify"];
const ANCHORS: readonly Anchor[] = ["signature", "delivery", "first_publication", "campaign_end"];
const END_ANCHORS: readonly EndAnchor[] = [...ANCHORS, "licence_start"];
const PRECONDITION_KINDS: readonly PreconditionKind[] = [
  "payment",
  "approval",
  "delivery",
  "other",
];
const START_KINDS: readonly StartKind[] = ["fixed", "anchor", "unstated", "unclear"];
const END_KINDS: readonly EndKind[] = ["fixed", "duration", "perpetual", "unstated", "unclear"];
const OWNERSHIP_KINDS: readonly OwnershipKind[] = [
  "creator_retains",
  "assigned_to_brand",
  "joint",
  "unclear",
];
const RESTRICTED_PARTIES: readonly RestrictedParty[] = ["creator", "brand", "unclear"];

function cloneTermFromExisting(term: DraftTermResponse): Term {
  return structuredClone(term.payload) as unknown as Term;
}

function initialEvidenceList(term: DraftTermResponse | null): DraftEvidenceInput[] {
  if (!term) {
    return [];
  }
  return term.evidence.map((ev) => ({
    document_id: ev.document_id,
    page_no: ev.page_no,
    block_ids: [...ev.block_ids],
    quote: ev.quote,
    regions: ev.regions.map((region) => ({
      page: region.page,
      rects: region.rects.map((rect) => ({ ...rect })),
    })),
    geometry_version: ev.geometry_version,
  }));
}

function toggleValue<T extends string>(list: readonly T[], value: T): T[] {
  return list.includes(value) ? list.filter((item) => item !== value) : [...list, value];
}

function normalizeEvidenceForSubmit(item: DraftEvidenceInput): DraftEvidenceInput {
  const trimmedGeo = item.geometry_version === null ? null : item.geometry_version.trim() || null;
  return {
    document_id: item.document_id.trim(),
    page_no: item.page_no,
    block_ids: item.block_ids.map((id) => id.trim()).filter(Boolean),
    quote: item.quote.trim(),
    regions: item.regions.map((region) => ({
      page: region.page,
      rects: region.rects.map((rect) => ({ ...rect })),
    })),
    geometry_version: trimmedGeo,
  };
}

function TextDimField({
  id,
  label,
  dim,
  disabled,
  onChange,
}: {
  id: string;
  label: string;
  dim: TextDim;
  disabled: boolean;
  onChange: (next: TextDim) => void;
}) {
  return (
    <fieldset className="review-fieldset">
      <legend>{label}</legend>
      <div className="review-field-grid">
        <div className="review-field">
          <label htmlFor={`${id}-state`} className="review-label">
            State
          </label>
          <select
            id={`${id}-state`}
            className="review-select"
            value={dim.state}
            disabled={disabled}
            onChange={(event) => {
              const state = event.target.value as DimState;
              onChange({
                state,
                note: dim.note ?? null,
                value: state === "stated" ? (dim.value ?? "") : null,
              });
            }}
          >
            {DIM_STATES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </div>
        {dim.state === "stated" && (
          <div className="review-field">
            <label htmlFor={`${id}-value`} className="review-label">
              Value
            </label>
            <input
              id={`${id}-value`}
              type="text"
              className="review-input"
              value={dim.value ?? ""}
              disabled={disabled}
              onChange={(event) => onChange({ ...dim, value: event.target.value })}
            />
          </div>
        )}
        <div className="review-field">
          <label htmlFor={`${id}-note`} className="review-label">
            Note
          </label>
          <input
            id={`${id}-note`}
            type="text"
            className="review-input"
            value={dim.note ?? ""}
            disabled={disabled}
            onChange={(event) => onChange({ ...dim, note: event.target.value || null })}
          />
        </div>
      </div>
    </fieldset>
  );
}

function ListDimField<T extends string>({
  id,
  label,
  state,
  values,
  options,
  disabled,
  onChange,
}: {
  id: string;
  label: string;
  state: DimState;
  values: readonly T[];
  options: readonly T[];
  disabled: boolean;
  onChange: (nextState: DimState, nextValues: T[]) => void;
}) {
  return (
    <fieldset className="review-fieldset">
      <legend>{label}</legend>
      <div className="review-field">
        <label htmlFor={`${id}-state`} className="review-label">
          State
        </label>
        <select
          id={`${id}-state`}
          className="review-select"
          value={state}
          disabled={disabled}
          onChange={(event) => {
            const nextState = event.target.value as DimState;
            onChange(nextState, nextState === "stated" ? [...values] : []);
          }}
        >
          {DIM_STATES.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
      </div>
      {state === "stated" && (
        <div className="review-checkbox-group">
          {options.map((opt) => (
            <label key={opt} className="review-checkbox-label">
              <input
                type="checkbox"
                checked={values.includes(opt)}
                disabled={disabled}
                onChange={() => onChange(state, toggleValue(values, opt))}
              />
              {opt}
            </label>
          ))}
        </div>
      )}
    </fieldset>
  );
}

function ScopeFields({
  scope,
  disabled,
  onChange,
}: {
  scope: Scope;
  disabled: boolean;
  onChange: (next: Scope) => void;
}) {
  return (
    <>
      <ListDimField
        id="scope-usage-types"
        label="Usage types"
        state={scope.usage_types.state}
        values={scope.usage_types.values}
        options={USAGE_TYPES}
        disabled={disabled}
        onChange={(state, values) =>
          onChange({ ...scope, usage_types: { ...scope.usage_types, state, values } })
        }
      />
      <ListDimField
        id="scope-channels"
        label="Channels"
        state={scope.channels.state}
        values={scope.channels.values}
        options={CHANNELS}
        disabled={disabled}
        onChange={(state, values) =>
          onChange({ ...scope, channels: { ...scope.channels, state, values } })
        }
      />
    </>
  );
}

function TerritoryField({
  dim,
  disabled,
  onChange,
}: {
  dim: TerritoryDim;
  disabled: boolean;
  onChange: (next: TerritoryDim) => void;
}) {
  const [codesText, setCodesText] = useState(dim.codes.join(", "));
  return (
    <fieldset className="review-fieldset">
      <legend>Territory</legend>
      <div className="review-field-grid">
        <div className="review-field">
          <label htmlFor="territory-state" className="review-label">
            State
          </label>
          <select
            id="territory-state"
            className="review-select"
            value={dim.state}
            disabled={disabled}
            onChange={(event) => {
              const state = event.target.value as DimState;
              if (state !== "stated") {
                setCodesText("");
                onChange({ state, note: dim.note ?? null, mode: null, codes: [] });
              } else {
                onChange({
                  state,
                  note: dim.note ?? null,
                  mode: dim.mode ?? "include",
                  codes: dim.codes,
                });
              }
            }}
          >
            {DIM_STATES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </div>

        {dim.state === "stated" && (
          <>
            <div className="review-field">
              <label htmlFor="territory-mode" className="review-label">
                Mode
              </label>
              <select
                id="territory-mode"
                className="review-select"
                value={dim.mode ?? "include"}
                disabled={disabled}
                onChange={(event) =>
                  onChange({ ...dim, mode: event.target.value as TerritoryMode })
                }
              >
                <option value="include">include</option>
                <option value="worldwide_except">worldwide_except</option>
              </select>
            </div>
            <div className="review-field">
              <label htmlFor="territory-codes" className="review-label">
                ISO codes (comma-separated)
              </label>
              <input
                id="territory-codes"
                type="text"
                className="review-input"
                placeholder="IN, US"
                value={codesText}
                disabled={disabled}
                onChange={(event) => {
                  const raw = event.target.value;
                  setCodesText(raw);
                  const parsed = raw
                    .split(",")
                    .map((item) => item.trim().toUpperCase())
                    .filter(Boolean);
                  onChange({ ...dim, codes: parsed });
                }}
              />
            </div>
          </>
        )}
      </div>
    </fieldset>
  );
}

function StartSpecField({
  spec,
  disabled,
  onChange,
}: {
  spec: StartSpec;
  disabled: boolean;
  onChange: (next: StartSpec) => void;
}) {
  return (
    <fieldset className="review-fieldset">
      <legend>Start date / anchor</legend>
      <div className="review-field-grid">
        <div className="review-field">
          <label htmlFor="start-kind" className="review-label">
            Kind
          </label>
          <select
            id="start-kind"
            className="review-select"
            value={spec.kind}
            disabled={disabled}
            onChange={(event) => {
              const kind = event.target.value as StartKind;
              if (kind === "fixed") {
                onChange({ kind, on_date: spec.on_date ?? "", anchor: null, months: 0, days: 0 });
              } else if (kind === "anchor") {
                onChange({
                  kind,
                  on_date: null,
                  anchor: spec.anchor ?? "signature",
                  months: spec.months,
                  days: spec.days,
                });
              } else {
                onChange({ kind, on_date: null, anchor: null, months: 0, days: 0 });
              }
            }}
          >
            {START_KINDS.map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
          </select>
        </div>

        {spec.kind === "fixed" && (
          <div className="review-field">
            <label htmlFor="start-date" className="review-label">
              Date
            </label>
            <input
              id="start-date"
              type="date"
              className="review-input"
              value={spec.on_date ?? ""}
              disabled={disabled}
              onChange={(event) => onChange({ ...spec, on_date: event.target.value || null })}
            />
          </div>
        )}

        {spec.kind === "anchor" && (
          <>
            <div className="review-field">
              <label htmlFor="start-anchor" className="review-label">
                Anchor
              </label>
              <select
                id="start-anchor"
                className="review-select"
                value={spec.anchor ?? "signature"}
                disabled={disabled}
                onChange={(event) =>
                  onChange({ ...spec, anchor: event.target.value as Anchor })
                }
              >
                {ANCHORS.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
              </select>
            </div>
            <div className="review-field">
              <label htmlFor="start-months" className="review-label">
                Offset months
              </label>
              <input
                id="start-months"
                type="number"
                min={0}
                step={1}
                className="review-input"
                value={spec.months}
                disabled={disabled}
                onChange={(event) =>
                  onChange({ ...spec, months: Number.parseInt(event.target.value || "0", 10) || 0 })
                }
              />
            </div>
            <div className="review-field">
              <label htmlFor="start-days" className="review-label">
                Offset days
              </label>
              <input
                id="start-days"
                type="number"
                min={0}
                step={1}
                className="review-input"
                value={spec.days}
                disabled={disabled}
                onChange={(event) =>
                  onChange({ ...spec, days: Number.parseInt(event.target.value || "0", 10) || 0 })
                }
              />
            </div>
          </>
        )}
      </div>
    </fieldset>
  );
}

function EndSpecField({
  spec,
  disabled,
  onChange,
}: {
  spec: EndSpec;
  disabled: boolean;
  onChange: (next: EndSpec) => void;
}) {
  return (
    <fieldset className="review-fieldset">
      <legend>End date / duration</legend>
      <div className="review-field-grid">
        <div className="review-field">
          <label htmlFor="end-kind" className="review-label">
            Kind
          </label>
          <select
            id="end-kind"
            className="review-select"
            value={spec.kind}
            disabled={disabled}
            onChange={(event) => {
              const kind = event.target.value as EndKind;
              if (kind === "fixed") {
                onChange({ kind, on_date: spec.on_date ?? "", anchor: null, months: 0, days: 0 });
              } else if (kind === "duration") {
                onChange({
                  kind,
                  on_date: null,
                  anchor: spec.anchor ?? "licence_start",
                  months: spec.months > 0 || spec.days > 0 ? spec.months : 12,
                  days: spec.days,
                });
              } else {
                onChange({ kind, on_date: null, anchor: null, months: 0, days: 0 });
              }
            }}
          >
            {END_KINDS.map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
          </select>
        </div>

        {spec.kind === "fixed" && (
          <div className="review-field">
            <label htmlFor="end-date" className="review-label">
              Date
            </label>
            <input
              id="end-date"
              type="date"
              className="review-input"
              value={spec.on_date ?? ""}
              disabled={disabled}
              onChange={(event) => onChange({ ...spec, on_date: event.target.value || null })}
            />
          </div>
        )}

        {spec.kind === "duration" && (
          <>
            <div className="review-field">
              <label htmlFor="end-anchor" className="review-label">
                Anchor
              </label>
              <select
                id="end-anchor"
                className="review-select"
                value={spec.anchor ?? "licence_start"}
                disabled={disabled}
                onChange={(event) =>
                  onChange({ ...spec, anchor: event.target.value as EndAnchor })
                }
              >
                {END_ANCHORS.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
              </select>
            </div>
            <div className="review-field">
              <label htmlFor="end-months" className="review-label">
                Months
              </label>
              <input
                id="end-months"
                type="number"
                min={0}
                step={1}
                className="review-input"
                value={spec.months}
                disabled={disabled}
                onChange={(event) =>
                  onChange({ ...spec, months: Number.parseInt(event.target.value || "0", 10) || 0 })
                }
              />
            </div>
            <div className="review-field">
              <label htmlFor="end-days" className="review-label">
                Days
              </label>
              <input
                id="end-days"
                type="number"
                min={0}
                step={1}
                className="review-input"
                value={spec.days}
                disabled={disabled}
                onChange={(event) =>
                  onChange({ ...spec, days: Number.parseInt(event.target.value || "0", 10) || 0 })
                }
              />
            </div>
          </>
        )}
      </div>
    </fieldset>
  );
}

/**
 * Discriminated manual draft-term create/edit form covering all seven categories.
 * Verification flags (`quote_verified`, `location_quality`) are never editable or submitted.
 */
export function CategoryForm({
  mode,
  initialCategory,
  activeDocumentId,
  editingTerm,
  pendingSelection,
  pendingSelectionDocumentId,
  submitting,
  serverError,
  onConsumeSelection,
  onCreate,
  onUpdate,
  onCancel,
}: CategoryFormProps) {
  const [termKey, setTermKey] = useState(editingTerm?.term_key ?? "");
  const [category, setCategory] = useState<TermCategory>(editingTerm?.category ?? initialCategory);
  const [term, setTerm] = useState<Term>(() =>
    editingTerm ? cloneTermFromExisting(editingTerm) : createEmptyTerm(initialCategory),
  );
  const [reviewStatus, setReviewStatus] = useState<"proposed" | "confirmed" | "edited" | "rejected">(
    editingTerm?.review_status ?? "proposed",
  );
  const [evidence, setEvidence] = useState<DraftEvidenceInput[]>(() =>
    initialEvidenceList(editingTerm),
  );
  const [evidenceDirty, setEvidenceDirty] = useState(false);
  const [manualPage, setManualPage] = useState("1");
  const [manualQuote, setManualQuote] = useState("");
  const [manualBlockIds, setManualBlockIds] = useState("");
  const [precondKind, setPrecondKind] = useState<PreconditionKind>("payment");
  const [precondDesc, setPrecondDesc] = useState("");
  const [obligationDraft, setObligationDraft] = useState("");
  const [issues, setIssues] = useState<ValidationIssue[]>([]);

  const handleCategoryChange = (nextCategory: TermCategory) => {
    setCategory(nextCategory);
    setTerm(createEmptyTerm(nextCategory));
    setIssues([]);
  };

  const handleAddManualEvidence = () => {
    const docId = activeDocumentId ?? editingTerm?.document_id ?? "";
    const parsedPage = Number.parseInt(manualPage, 10);
    const candidate: DraftEvidenceInput = {
      document_id: docId,
      page_no: Number.isInteger(parsedPage) ? parsedPage : 0,
      block_ids: manualBlockIds
        .split(",")
        .map((id) => id.trim())
        .filter(Boolean),
      quote: manualQuote.trim(),
      regions: [],
      geometry_version: null,
    };
    const evIssues = validateEvidenceInput(candidate);
    if (evIssues.length > 0) {
      setIssues(evIssues);
      return;
    }
    setIssues([]);
    setEvidence((prev) => [...prev, candidate]);
    setEvidenceDirty(true);
    setManualQuote("");
    setManualBlockIds("");
  };

  const selectionDocumentMismatch =
    pendingSelection !== null &&
    pendingSelectionDocumentId !== undefined &&
    pendingSelectionDocumentId !== activeDocumentId;

  const handleAttachPendingSelection = () => {
    if (!pendingSelection || !activeDocumentId) {
      return;
    }
    if (pendingSelectionDocumentId !== undefined && pendingSelectionDocumentId !== activeDocumentId) {
      setIssues([
        {
          field: "evidence",
          message:
            "This selection belongs to a different document. Switch back to its source document or select text on the active document.",
        },
      ]);
      return;
    }
    const candidate: DraftEvidenceInput = {
      document_id: activeDocumentId,
      page_no: pendingSelection.pageNo,
      block_ids: [],
      quote: pendingSelection.selectedText.trim(),
      regions: [{ page: pendingSelection.pageNo, rects: [pendingSelection.rect] }],
      geometry_version: pendingSelection.geometryVersion,
    };
    setIssues([]);
    setEvidence((prev) => [...prev, candidate]);
    setEvidenceDirty(true);
    onConsumeSelection();
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const collected: ValidationIssue[] = [];
    const trimmedKey = termKey.trim();

    if (mode === "create") {
      if (!activeDocumentId) {
        collected.push({ field: "document_id", message: "Load a document before creating a term." });
      }
      if (!trimmedKey || trimmedKey.length > MAX_TERM_KEY_LENGTH) {
        collected.push({
          field: "term_key",
          message: `Term key must be between 1 and ${MAX_TERM_KEY_LENGTH} characters.`,
        });
      }
    }

    collected.push(...validateTermPayload(term));
    const normalizedEvidence = evidence.map(normalizeEvidenceForSubmit);
    if (mode === "create" || evidenceDirty) {
      normalizedEvidence.forEach((ev, idx) => {
        for (const issue of validateEvidenceInput(ev)) {
          collected.push({ field: `evidence[${idx}].${issue.field}`, message: issue.message });
        }
      });
    }

    if (collected.length > 0) {
      setIssues(collected);
      return;
    }
    setIssues([]);

    if (mode === "create") {
      if (!activeDocumentId) {
        return;
      }
      const ok = await onCreate({
        document_id: activeDocumentId,
        term_key: trimmedKey,
        category,
        payload: term,
        review_status: "proposed",
        evidence: normalizedEvidence,
      });
      if (ok) {
        setTermKey("");
        setEvidence([]);
        setEvidenceDirty(false);
        setTerm(createEmptyTerm(category));
      }
      return;
    }

    if (!editingTerm) {
      return;
    }
    const updateBody: DraftTermUpdateBody = {
      row_version: editingTerm.row_version,
      category,
      payload: term,
      review_status: reviewStatus,
    };
    if (evidenceDirty) {
      updateBody.evidence = normalizedEvidence;
    }
    await onUpdate(editingTerm.id, updateBody);
  };

  return (
    <form className="review-card" onSubmit={(event) => void handleSubmit(event)} aria-label={mode === "create" ? "Create draft term" : "Edit draft term"}>
      <div className="review-card-header">
        <h2 className="review-card-title">
          {mode === "create" ? "Add manual draft term" : `Edit ${editingTerm?.term_key ?? "term"} (v${editingTerm?.row_version ?? 1})`}
        </h2>
        <button type="button" className="review-btn review-btn-sm" onClick={onCancel} disabled={submitting}>
          Cancel
        </button>
      </div>

      {serverError && (
        <p className="review-banner review-banner-error" role="alert">
          {serverError}
        </p>
      )}
      {issues.length > 0 && (
        <ul className="review-issues" role="alert" data-testid="form-issues">
          {issues.map((issue, idx) => (
            <li key={`${issue.field}-${idx}`}>
              <strong>{issue.field}:</strong> {issue.message}
            </li>
          ))}
        </ul>
      )}

      <div className="review-field-grid">
        <div className="review-field">
          <label htmlFor="draft-term-key" className="review-label">
            Term key
          </label>
          <input
            id="draft-term-key"
            type="text"
            className="review-input"
            maxLength={MAX_TERM_KEY_LENGTH}
            value={termKey}
            disabled={submitting || mode === "edit"}
            onChange={(event) => setTermKey(event.target.value)}
            placeholder="usage-grant-1"
          />
        </div>

        <div className="review-field">
          <label htmlFor="draft-term-category" className="review-label">
            Category
          </label>
          <select
            id="draft-term-category"
            className="review-select"
            value={category}
            disabled={submitting}
            onChange={(event) => handleCategoryChange(event.target.value as TermCategory)}
          >
            {ALL_TERM_CATEGORIES.map((cat) => (
              <option key={cat} value={cat}>
                {cat.replace(/_/g, " ")}
              </option>
            ))}
          </select>
        </div>

        {mode === "edit" && (
          <div className="review-field">
            <label htmlFor="draft-term-status" className="review-label">
              Review status
            </label>
            <select
              id="draft-term-status"
              className="review-select"
              value={reviewStatus}
              disabled={submitting}
              onChange={(event) =>
                setReviewStatus(
                  event.target.value as "proposed" | "confirmed" | "edited" | "rejected",
                )
              }
            >
              <option value="proposed">proposed</option>
              <option value="edited">edited</option>
              <option value="confirmed">confirmed</option>
              <option value="rejected">rejected</option>
            </select>
          </div>
        )}
      </div>

      {term.category === "usage" && (
        <>
          <div className="review-field">
            <label htmlFor="usage-effect" className="review-label">
              Effect
            </label>
            <select
              id="usage-effect"
              className="review-select"
              value={term.effect}
              disabled={submitting}
              onChange={(event) =>
                setTerm({ ...term, effect: event.target.value as UsageEffect })
              }
            >
              <option value="grant">grant</option>
              <option value="prohibition">prohibition</option>
            </select>
          </div>
          <ScopeFields
            scope={term.scope}
            disabled={submitting}
            onChange={(scope) => setTerm({ ...term, scope })}
          />
          <TerritoryField
            dim={term.territory}
            disabled={submitting}
            onChange={(territory) => setTerm({ ...term, territory })}
          />
          <StartSpecField
            spec={term.start}
            disabled={submitting}
            onChange={(start) => setTerm({ ...term, start })}
          />
          <EndSpecField
            spec={term.end}
            disabled={submitting}
            onChange={(end) => setTerm({ ...term, end })}
          />
          <fieldset className="review-fieldset">
            <legend>Preconditions</legend>
            {term.preconditions.map((item, idx) => (
              <div key={idx} className="review-row">
                <span className="review-badge">{item.kind}</span>
                <span>{item.description}</span>
                <button
                  type="button"
                  className="review-btn review-btn-danger review-btn-sm"
                  onClick={() =>
                    setTerm({
                      ...term,
                      preconditions: term.preconditions.filter((_, i) => i !== idx),
                    })
                  }
                >
                  Remove
                </button>
              </div>
            ))}
            <div className="review-field-grid">
              <select
                aria-label="Precondition kind"
                className="review-select"
                value={precondKind}
                onChange={(event) => setPrecondKind(event.target.value as PreconditionKind)}
              >
                {PRECONDITION_KINDS.map((k) => (
                  <option key={k} value={k}>
                    {k}
                  </option>
                ))}
              </select>
              <input
                type="text"
                aria-label="Precondition description"
                className="review-input"
                placeholder="Description"
                value={precondDesc}
                onChange={(event) => setPrecondDesc(event.target.value)}
              />
              <button
                type="button"
                className="review-btn review-btn-sm"
                onClick={() => {
                  if (!precondDesc.trim()) return;
                  const next: Precondition = { kind: precondKind, description: precondDesc.trim() };
                  setTerm({ ...term, preconditions: [...term.preconditions, next] });
                  setPrecondDesc("");
                }}
              >
                Add precondition
              </button>
            </div>
          </fieldset>
          <fieldset className="review-fieldset">
            <legend>Obligations</legend>
            {term.obligations.map((item, idx) => (
              <div key={idx} className="review-row">
                <span>{item}</span>
                <button
                  type="button"
                  className="review-btn review-btn-danger review-btn-sm"
                  onClick={() =>
                    setTerm({
                      ...term,
                      obligations: term.obligations.filter((_, i) => i !== idx),
                    })
                  }
                >
                  Remove
                </button>
              </div>
            ))}
            <div className="review-row">
              <input
                type="text"
                aria-label="Obligation text"
                className="review-input"
                placeholder="Credit creator handle"
                value={obligationDraft}
                onChange={(event) => setObligationDraft(event.target.value)}
              />
              <button
                type="button"
                className="review-btn review-btn-sm"
                onClick={() => {
                  if (!obligationDraft.trim()) return;
                  setTerm({ ...term, obligations: [...term.obligations, obligationDraft.trim()] });
                  setObligationDraft("");
                }}
              >
                Add obligation
              </button>
            </div>
          </fieldset>
        </>
      )}

      {term.category === "editing" && (
        <>
          <div className="review-field">
            <label htmlFor="editing-effect" className="review-label">
              Effect
            </label>
            <select
              id="editing-effect"
              className="review-select"
              value={term.effect}
              disabled={submitting}
              onChange={(event) =>
                setTerm({ ...term, effect: event.target.value as EditingEffect })
              }
            >
              <option value="allow">allow</option>
              <option value="prohibit">prohibit</option>
            </select>
          </div>
          <ListDimField
            id="editing-edits"
            label="Edits"
            state={term.edits.state}
            values={term.edits.values}
            options={EDIT_TYPES}
            disabled={submitting}
            onChange={(state, values) =>
              setTerm({ ...term, edits: { ...term.edits, state, values } })
            }
          />
          <ScopeFields
            scope={term.scope}
            disabled={submitting}
            onChange={(scope) => setTerm({ ...term, scope })}
          />
        </>
      )}

      {term.category === "approval" && (
        <>
          <ScopeFields
            scope={term.scope}
            disabled={submitting}
            onChange={(scope) => setTerm({ ...term, scope })}
          />
          <TextDimField
            id="approval-approver"
            label="Approver"
            dim={term.approver}
            disabled={submitting}
            onChange={(approver) => setTerm({ ...term, approver })}
          />
          <TextDimField
            id="approval-method"
            label="Method"
            dim={term.method}
            disabled={submitting}
            onChange={(method) => setTerm({ ...term, method })}
          />
        </>
      )}

      {term.category === "exclusivity" && (
        <>
          <div className="review-field">
            <label htmlFor="exclusivity-party" className="review-label">
              Restricted party
            </label>
            <select
              id="exclusivity-party"
              className="review-select"
              value={term.restricted_party}
              disabled={submitting}
              onChange={(event) =>
                setTerm({ ...term, restricted_party: event.target.value as RestrictedParty })
              }
            >
              {RESTRICTED_PARTIES.map((party) => (
                <option key={party} value={party}>
                  {party}
                </option>
              ))}
            </select>
          </div>
          <TextDimField
            id="exclusivity-competitors"
            label="Competitor categories"
            dim={term.competitor_categories}
            disabled={submitting}
            onChange={(competitor_categories) => setTerm({ ...term, competitor_categories })}
          />
          <TerritoryField
            dim={term.territory}
            disabled={submitting}
            onChange={(territory) => setTerm({ ...term, territory })}
          />
          <StartSpecField
            spec={term.start}
            disabled={submitting}
            onChange={(start) => setTerm({ ...term, start })}
          />
          <EndSpecField
            spec={term.end}
            disabled={submitting}
            onChange={(end) => setTerm({ ...term, end })}
          />
        </>
      )}

      {term.category === "ownership" && (
        <>
          <div className="review-field">
            <label htmlFor="ownership-kind" className="review-label">
              Ownership kind
            </label>
            <select
              id="ownership-kind"
              className="review-select"
              value={term.kind}
              disabled={submitting}
              onChange={(event) => setTerm({ ...term, kind: event.target.value as OwnershipKind })}
            >
              {OWNERSHIP_KINDS.map((kind) => (
                <option key={kind} value={kind}>
                  {kind}
                </option>
              ))}
            </select>
          </div>
          <TextDimField
            id="ownership-details"
            label="Details"
            dim={term.details}
            disabled={submitting}
            onChange={(details) => setTerm({ ...term, details })}
          />
        </>
      )}

      {term.category === "extension_option" && (
        <>
          <TextDimField
            id="ext-holder"
            label="Holder"
            dim={term.holder}
            disabled={submitting}
            onChange={(holder) => setTerm({ ...term, holder })}
          />
          <TextDimField
            id="ext-extension"
            label="Extension"
            dim={term.extension}
            disabled={submitting}
            onChange={(extension) => setTerm({ ...term, extension })}
          />
          <TextDimField
            id="ext-notice"
            label="Notice"
            dim={term.notice}
            disabled={submitting}
            onChange={(notice) => setTerm({ ...term, notice })}
          />
          <TextDimField
            id="ext-fee"
            label="Fee"
            dim={term.fee}
            disabled={submitting}
            onChange={(fee) => setTerm({ ...term, fee })}
          />
        </>
      )}

      {term.category === "termination" && (
        <>
          <TextDimField
            id="term-triggers"
            label="Triggers"
            dim={term.triggers}
            disabled={submitting}
            onChange={(triggers) => setTerm({ ...term, triggers })}
          />
          <TextDimField
            id="term-notice"
            label="Notice"
            dim={term.notice}
            disabled={submitting}
            onChange={(notice) => setTerm({ ...term, notice })}
          />
          <TextDimField
            id="term-post"
            label="Post-termination"
            dim={term.post_termination}
            disabled={submitting}
            onChange={(post_termination) => setTerm({ ...term, post_termination })}
          />
        </>
      )}

      <fieldset className="review-fieldset">
        <legend>Evidence (server-verified on save)</legend>
        {pendingSelection && activeDocumentId && (
          <div className="review-banner review-banner-warning">
            <span>
              {selectionDocumentMismatch
                ? "Selection belongs to a different document and cannot be attached to the active document."
                : `PDF selection on page ${pendingSelection.pageNo}: “${pendingSelection.selectedText || "(no text extracted)"}”`}
            </span>
            {!selectionDocumentMismatch && (
              <button
                type="button"
                className="review-btn review-btn-sm"
                onClick={handleAttachPendingSelection}
              >
                Attach selection
              </button>
            )}
          </div>
        )}

        {evidence.length === 0 ? (
          <p className="review-meta">No evidence attached yet.</p>
        ) : (
          <ul className="review-list">
            {evidence.map((ev, idx) => (
              <li key={idx} className="review-item">
                <div className="review-card-header">
                  <span className="review-meta">
                    Page {ev.page_no} · {ev.regions.length > 0 ? "region attached" : "page-only"}
                  </span>
                  <button
                    type="button"
                    className="review-btn review-btn-danger review-btn-sm"
                    onClick={() => {
                      setEvidence((prev) => prev.filter((_, i) => i !== idx));
                      setEvidenceDirty(true);
                    }}
                  >
                    Remove
                  </button>
                </div>
                <span className="review-muted">“{ev.quote}”</span>
              </li>
            ))}
          </ul>
        )}

        <div className="review-field-grid">
          <div className="review-field">
            <label htmlFor="ev-page-no" className="review-label">
              Page
            </label>
            <input
              id="ev-page-no"
              type="number"
              min={1}
              step={1}
              className="review-input"
              value={manualPage}
              disabled={submitting}
              onChange={(event) => setManualPage(event.target.value)}
            />
          </div>
          <div className="review-field">
            <label htmlFor="ev-block-ids" className="review-label">
              Block keys (optional)
            </label>
            <input
              id="ev-block-ids"
              type="text"
              className="review-input"
              placeholder="p1-b01"
              value={manualBlockIds}
              disabled={submitting}
              onChange={(event) => setManualBlockIds(event.target.value)}
            />
          </div>
        </div>
        <div className="review-field">
          <label htmlFor="ev-quote" className="review-label">
            Quote (max {MAX_QUOTE_LENGTH} chars)
          </label>
          <textarea
            id="ev-quote"
            className="review-textarea"
            maxLength={MAX_QUOTE_LENGTH}
            value={manualQuote}
            disabled={submitting}
            onChange={(event) => setManualQuote(event.target.value)}
          />
        </div>
        <div>
          <button
            type="button"
            className="review-btn review-btn-sm"
            disabled={submitting || (!activeDocumentId && !editingTerm)}
            onClick={handleAddManualEvidence}
          >
            Add evidence
          </button>
        </div>
      </fieldset>

      <div className="review-row">
        <button type="submit" className="review-btn review-btn-primary" disabled={submitting}>
          {submitting ? "Saving…" : mode === "create" ? "Create draft term" : "Save changes"}
        </button>
      </div>
    </form>
  );
}
