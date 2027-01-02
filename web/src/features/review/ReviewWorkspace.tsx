import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { hasCapability, type AuthSession } from "../../api/auth";
import {
  fetchDocumentBlocks,
  fetchDocumentPages,
  type DocumentPageResponse,
  type DocumentUploadPayload,
  type TextBlockResponse,
} from "../../api/documents";
import {
  createDraftRelation,
  createDraftTerm,
  deleteDraftRelation,
  getAgreement,
  listCategoryReviews,
  listDraftRelations,
  listDraftTerms,
  listRightsVersions,
  publishRightsVersion,
  updateDraftTerm,
  upsertCategoryReview,
  type AgreementResponse,
  type CategoryReviewResponse,
  type DraftEvidenceResponse,
  type DraftRelationCreateBody,
  type DraftRelationResponse,
  type DraftTermCreateBody,
  type DraftTermResponse,
  type DraftTermUpdateBody,
  type PublishGateError,
  type RightsVersionResponse,
} from "../../api/rights";
import { mapEvidenceToHighlight, type CategoryReviewState, type TermCategory } from "../../lib/rightsTerms";
import { buildAgreementReviewPath, buildRightsPath, isUuid } from "../../lib/routes";
import { JobStatus } from "../agreements/JobStatus";
import { UploadPanel } from "../agreements/UploadPanel";
import { CategoryChecklist } from "./CategoryChecklist";
import { CategoryForm } from "./CategoryForm";
import { PdfViewer, type ManualEvidenceSelection } from "./PdfViewer";
import { PublishPanel, type PublishOutcome } from "./PublishPanel";
import { RelationEditor } from "./RelationEditor";
import { TermList } from "./TermList";
import { VersionHistory } from "./VersionHistory";
import "./ReviewWorkspace.css";

export interface ReviewWorkspaceProps {
  readonly agreementId: string;
  readonly urlDocumentId: string | null;
  readonly invalidUrlDocumentId: boolean;
  readonly routeVersion?: number;
  readonly session: AuthSession;
  readonly onUnauthenticated: () => void;
  readonly onNavigate: (path: string) => void;
  readonly onBackHome: () => void;
}

type WorkspaceTab = "terms" | "relations" | "checklist" | "documents" | "versions";

interface TrackedUploadJob {
  readonly documentId: string;
  readonly jobId: string | null;
}

interface FormState {
  readonly mode: "create" | "edit";
  readonly category: TermCategory;
  readonly term: DraftTermResponse | null;
  readonly instanceKey: number;
}

interface LocalDocChoice {
  readonly baseRouteVersion: number;
  readonly documentId: string;
}

interface TaggedManualSelection {
  readonly documentId: string;
  readonly selection: ManualEvidenceSelection;
}

interface BlocksState {
  readonly key: string;
  readonly items: TextBlockResponse[];
  readonly cursor: string | null;
  readonly loading: boolean;
  readonly error: string | null;
}

export function ReviewWorkspace({
  agreementId,
  urlDocumentId,
  invalidUrlDocumentId,
  routeVersion = 0,
  session,
  onUnauthenticated,
  onNavigate,
  onBackHome,
}: ReviewWorkspaceProps) {
  const canMutate = hasCapability(session, "confirm_and_publish_rights");
  const canUpload = hasCapability(session, "upload_agreements");

  const [loadStatus, setLoadStatus] = useState<"loading" | "ready" | "error">("loading");
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  const [agreement, setAgreement] = useState<AgreementResponse | null>(null);
  const [terms, setTerms] = useState<DraftTermResponse[]>([]);
  const [relations, setRelations] = useState<DraftRelationResponse[]>([]);
  const [reviews, setReviews] = useState<CategoryReviewResponse[]>([]);

  const [manualDocIdInput, setManualDocIdInput] = useState("");
  const [manualDocError, setManualDocError] = useState<string | null>(null);
  const [localDocChoice, setLocalDocChoice] = useState<LocalDocChoice | null>(null);

  const [activePageState, setActivePageState] = useState<{
    readonly documentId: string;
    readonly pageNo: number;
  } | null>(null);
  const [pagesState, setPagesState] = useState<{
    readonly documentId: string;
    readonly items: DocumentPageResponse[];
  }>({ documentId: "", items: [] });
  const [blocksState, setBlocksState] = useState<BlocksState>({
    key: "",
    items: [],
    cursor: null,
    loading: false,
    error: null,
  });

  const [activeTab, setActiveTab] = useState<WorkspaceTab>("terms");
  const [selectedEvidence, setSelectedEvidence] = useState<DraftEvidenceResponse | null>(null);
  const [pendingSelection, setPendingSelection] = useState<TaggedManualSelection | null>(null);
  const [formState, setFormState] = useState<FormState | null>(null);

  const [termBusyId, setTermBusyId] = useState<string | null>(null);
  const [formSubmitting, setFormSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [conflictBanner, setConflictBanner] = useState<string | null>(null);

  const [relationSubmitting, setRelationSubmitting] = useState(false);
  const [relationDeletingId, setRelationDeletingId] = useState<string | null>(null);
  const [relationError, setRelationError] = useState<string | null>(null);

  const [savingCategory, setSavingCategory] = useState<TermCategory | null>(null);
  const [checklistError, setChecklistError] = useState<string | null>(null);

  const [versions, setVersions] = useState<RightsVersionResponse[]>([]);
  const [versionsLoading, setVersionsLoading] = useState(false);
  const [versionsError, setVersionsError] = useState<string | null>(null);
  const [versionsReloadNonce, setVersionsReloadNonce] = useState(0);
  const [publishing, setPublishing] = useState(false);
  const [publishError, setPublishError] = useState<string | null>(null);
  const [publishGateErrors, setPublishGateErrors] = useState<PublishGateError[]>([]);
  const [lastPublished, setLastPublished] = useState<RightsVersionResponse | null>(null);
  const [trackedJob, setTrackedJob] = useState<TrackedUploadJob | null>(null);

  const unauthNotifiedRef = useRef(false);
  const onUnauthenticatedRef = useRef(onUnauthenticated);
  const blocksRequestSeqRef = useRef(0);
  const loadMoreControllerRef = useRef<AbortController | null>(null);
  const publishingRef = useRef(false);
  const versionsRequestSeqRef = useRef(0);
  const versionsControllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    onUnauthenticatedRef.current = onUnauthenticated;
  }, [onUnauthenticated]);

  const notifyUnauthenticated = useCallback(() => {
    if (!unauthNotifiedRef.current) {
      unauthNotifiedRef.current = true;
      onUnauthenticatedRef.current();
    }
  }, []);

  const termDocumentIds = useMemo(() => {
    const seen = new Set<string>();
    const list: string[] = [];
    for (const term of terms) {
      if (!seen.has(term.document_id)) {
        seen.add(term.document_id);
        list.push(term.document_id);
      }
    }
    return list;
  }, [terms]);

  // Approved Option A document discovery with URL authoritative across History navigation.
  const effectiveLocalDoc =
    localDocChoice !== null && localDocChoice.baseRouteVersion === routeVersion
      ? localDocChoice.documentId
      : null;
  const activeDocumentId = urlDocumentId ?? effectiveLocalDoc ?? termDocumentIds[0] ?? null;

  const activePageNo =
    activeDocumentId && activePageState?.documentId === activeDocumentId
      ? activePageState.pageNo
      : 1;

  const visiblePages = useMemo(
    () => (activeDocumentId && pagesState.documentId === activeDocumentId ? pagesState.items : []),
    [activeDocumentId, pagesState],
  );
  const blocksContextKey = activeDocumentId ? `${activeDocumentId}:${activePageNo}` : "";
  const isCurrentBlocks = blocksContextKey !== "" && blocksState.key === blocksContextKey;
  const visibleBlocks = isCurrentBlocks ? blocksState.items : [];
  const visibleBlocksCursor = isCurrentBlocks ? blocksState.cursor : null;
  const visibleBlocksLoading = activeDocumentId
    ? isCurrentBlocks
      ? blocksState.loading
      : true
    : false;
  const visibleBlocksError = isCurrentBlocks ? blocksState.error : null;

  const activeSelectedEvidence =
    selectedEvidence && activeDocumentId && selectedEvidence.document_id === activeDocumentId
      ? selectedEvidence
      : null;
  const activePendingSelection =
    pendingSelection && activeDocumentId && pendingSelection.documentId === activeDocumentId
      ? pendingSelection
      : null;

  const activePageMeta = useMemo(
    () => visiblePages.find((page) => page.page_no === activePageNo) ?? null,
    [visiblePages, activePageNo],
  );

  const mappedHighlight = useMemo(
    () => (activeSelectedEvidence ? mapEvidenceToHighlight(activeSelectedEvidence) : null),
    [activeSelectedEvidence],
  );

  // Load agreement, draft terms, relations, and category reviews in parallel.
  useEffect(() => {
    const controller = new AbortController();
    let active = true;

    async function loadAll(): Promise<void> {
      setLoadStatus("loading");
      setLoadError(null);
      try {
        const [agrRes, termsRes, relRes, catRes] = await Promise.all([
          getAgreement(agreementId, controller.signal),
          listDraftTerms(agreementId, controller.signal),
          listDraftRelations(agreementId, controller.signal),
          listCategoryReviews(agreementId, controller.signal),
        ]);
        if (!active) return;

        if (
          agrRes.kind === "unauthenticated" ||
          termsRes.kind === "unauthenticated" ||
          relRes.kind === "unauthenticated" ||
          catRes.kind === "unauthenticated"
        ) {
          notifyUnauthenticated();
          return;
        }
        if (
          agrRes.kind === "unavailable" ||
          termsRes.kind === "unavailable" ||
          relRes.kind === "unavailable" ||
          catRes.kind === "unavailable"
        ) {
          setLoadError("The server is temporarily unavailable. Please retry.");
          setLoadStatus("error");
          return;
        }
        if (agrRes.kind === "error") {
          setLoadError(agrRes.message);
          setLoadStatus("error");
          return;
        }
        if (termsRes.kind === "error") {
          setLoadError(termsRes.message);
          setLoadStatus("error");
          return;
        }
        if (relRes.kind === "error") {
          setLoadError(relRes.message);
          setLoadStatus("error");
          return;
        }
        if (catRes.kind === "error") {
          setLoadError(catRes.message);
          setLoadStatus("error");
          return;
        }

        setAgreement(agrRes.data);
        setTerms(termsRes.data.items);
        setRelations(relRes.data.items);
        setReviews(catRes.data.items);
        setLoadStatus("ready");
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        if (active) {
          setLoadError("Unable to load agreement review data.");
          setLoadStatus("error");
        }
      }
    }

    void loadAll();
    return () => {
      active = false;
      controller.abort();
    };
  }, [agreementId, reloadNonce, notifyUnauthenticated]);

  // Load page geometry metadata for the active document.
  useEffect(() => {
    if (!activeDocumentId) {
      return;
    }
    const targetDocumentId = activeDocumentId;
    const controller = new AbortController();
    let active = true;

    async function loadPages(): Promise<void> {
      try {
        const res = await fetchDocumentPages(targetDocumentId, controller.signal);
        if (!active) return;
        if (res.kind === "unauthenticated") {
          notifyUnauthenticated();
          return;
        }
        if (res.kind === "ok") {
          setPagesState({ documentId: targetDocumentId, items: res.data.items });
        } else {
          setPagesState({ documentId: targetDocumentId, items: [] });
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (active) setPagesState({ documentId: targetDocumentId, items: [] });
      }
    }

    void loadPages();
    return () => {
      active = false;
      controller.abort();
    };
  }, [activeDocumentId, notifyUnauthenticated]);

  // Load extracted blocks for the active document and physical page number.
  useEffect(() => {
    if (!activeDocumentId) {
      return;
    }
    loadMoreControllerRef.current?.abort();
    loadMoreControllerRef.current = null;
    const requestSeq = ++blocksRequestSeqRef.current;
    const targetDocumentId = activeDocumentId;
    const targetPageNo = activePageNo;
    const contextKey = `${targetDocumentId}:${targetPageNo}`;
    const controller = new AbortController();
    let active = true;

    async function loadBlocks(): Promise<void> {
      setBlocksState({
        key: contextKey,
        items: [],
        cursor: null,
        loading: true,
        error: null,
      });
      try {
        const res = await fetchDocumentBlocks(
          targetDocumentId,
          { pageNo: targetPageNo },
          controller.signal,
        );
        if (!active || requestSeq !== blocksRequestSeqRef.current) return;
        if (res.kind === "unauthenticated") {
          notifyUnauthenticated();
          return;
        }
        if (res.kind === "unavailable") {
          setBlocksState({
            key: contextKey,
            items: [],
            cursor: null,
            loading: false,
            error: "Document text is temporarily unavailable.",
          });
        } else if (res.kind === "error") {
          setBlocksState({
            key: contextKey,
            items: [],
            cursor: null,
            loading: false,
            error: res.message,
          });
        } else {
          setBlocksState({
            key: contextKey,
            items: res.data.items,
            cursor: res.data.next_cursor,
            loading: false,
            error: null,
          });
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (active && requestSeq === blocksRequestSeqRef.current) {
          setBlocksState({
            key: contextKey,
            items: [],
            cursor: null,
            loading: false,
            error: "Unable to load page text blocks.",
          });
        }
      }
    }

    void loadBlocks();
    return () => {
      active = false;
      controller.abort();
      loadMoreControllerRef.current?.abort();
      loadMoreControllerRef.current = null;
    };
  }, [activeDocumentId, activePageNo, notifyUnauthenticated]);

  const handleLoadMoreBlocks = async () => {
    if (!activeDocumentId || !visibleBlocksCursor || visibleBlocksLoading) return;
    loadMoreControllerRef.current?.abort();
    const controller = new AbortController();
    loadMoreControllerRef.current = controller;
    const requestSeq = ++blocksRequestSeqRef.current;
    const requestKey = blocksContextKey;
    const requestDocumentId = activeDocumentId;
    const requestPageNo = activePageNo;
    const requestCursor = visibleBlocksCursor;

    setBlocksState((prev) =>
      prev.key === requestKey ? { ...prev, loading: true, error: null } : prev,
    );
    try {
      const res = await fetchDocumentBlocks(
        requestDocumentId,
        { pageNo: requestPageNo, cursor: requestCursor },
        controller.signal,
      );
      if (requestSeq !== blocksRequestSeqRef.current) return;
      if (res.kind === "unauthenticated") {
        notifyUnauthenticated();
        return;
      }
      if (res.kind === "ok") {
        setBlocksState((prev) => {
          if (prev.key !== requestKey) return prev;
          return {
            key: requestKey,
            items: [...prev.items, ...res.data.items],
            cursor: res.data.next_cursor,
            loading: false,
            error: null,
          };
        });
      } else if (res.kind === "unavailable") {
        setBlocksState((prev) =>
          prev.key === requestKey
            ? { ...prev, loading: false, error: "Document text is temporarily unavailable." }
            : prev,
        );
      } else {
        setBlocksState((prev) =>
          prev.key === requestKey ? { ...prev, loading: false, error: res.message } : prev,
        );
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      if (requestSeq === blocksRequestSeqRef.current) {
        setBlocksState((prev) =>
          prev.key === requestKey
            ? { ...prev, loading: false, error: "Unable to load more page text blocks." }
            : prev,
        );
      }
    } finally {
      if (loadMoreControllerRef.current === controller) {
        loadMoreControllerRef.current = null;
      }
    }
  };

  // Lazy-load immutable published versions when viewing the Versions & publish tab.
  useEffect(() => {
    if (loadStatus !== "ready" || activeTab !== "versions") {
      return;
    }
    versionsControllerRef.current?.abort();
    const requestSeq = ++versionsRequestSeqRef.current;
    const controller = new AbortController();
    versionsControllerRef.current = controller;
    let active = true;

    async function loadVersions(): Promise<void> {
      setVersionsLoading(true);
      setVersionsError(null);
      try {
        const res = await listRightsVersions(agreementId, controller.signal);
        if (!active || requestSeq !== versionsRequestSeqRef.current) return;
        if (res.kind === "unauthenticated") {
          notifyUnauthenticated();
          return;
        }
        if (res.kind === "unavailable") {
          setVersionsError("The server is temporarily unavailable. Please retry.");
          setVersionsLoading(false);
          return;
        }
        if (res.kind === "error") {
          setVersionsError(res.message);
          setVersionsLoading(false);
          return;
        }
        setVersions(res.data.items);
        setVersionsLoading(false);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (active && requestSeq === versionsRequestSeqRef.current) {
          setVersionsError("Unable to load published versions.");
          setVersionsLoading(false);
        }
      } finally {
        if (versionsControllerRef.current === controller) {
          versionsControllerRef.current = null;
        }
      }
    }

    void loadVersions();
    return () => {
      active = false;
      controller.abort();
      if (versionsControllerRef.current === controller) {
        versionsControllerRef.current = null;
      }
    };
  }, [agreementId, activeTab, loadStatus, versionsReloadNonce, notifyUnauthenticated]);

  const handlePublish = async (terminatedEffectiveOn: string | null): Promise<PublishOutcome> => {
    if (!canMutate || publishingRef.current) {
      return "error";
    }
    publishingRef.current = true;
    setPublishing(true);
    setLastPublished(null);
    setPublishError(null);
    setPublishGateErrors([]);

    // Snapshot every draft term row_version (including rejected terms).
    const expectedTermVersions: Record<string, number> = {};
    for (const term of terms) {
      expectedTermVersions[term.id] = term.row_version;
    }

    try {
      const res = await publishRightsVersion(
        agreementId,
        {
          terminated_effective_on: terminatedEffectiveOn,
          expected_term_versions: expectedTermVersions,
        },
        { csrfTokenFallback: session.csrf_token },
      );
      if (res.kind === "unauthenticated") {
        onUnauthenticated();
        return "error";
      }
      if (res.kind === "unavailable") {
        setPublishError("Server temporarily unavailable. Your draft state was preserved.");
        return "error";
      }
      if (res.kind === "error") {
        if (res.code === "row_version_conflict") {
          setConflictBanner(res.message);
          return "conflict";
        }
        setPublishError(res.message);
        if (res.errors && res.errors.length > 0) {
          setPublishGateErrors(res.errors);
        }
        return "error";
      }
      // Invalidate any in-flight GET /versions so a stale snapshot cannot overwrite this version.
      versionsRequestSeqRef.current += 1;
      versionsControllerRef.current?.abort();
      versionsControllerRef.current = null;
      setVersionsLoading(false);
      setVersionsError(null);
      setLastPublished(res.data);
      setConflictBanner(null);
      setVersions((prev) => [res.data, ...prev.filter((v) => v.id !== res.data.id)]);
      return "published";
    } finally {
      publishingRef.current = false;
      setPublishing(false);
    }
  };

  const handleReloadLatestTerms = useCallback(async () => {
    const res = await listDraftTerms(agreementId);
    if (res.kind === "unauthenticated") {
      onUnauthenticated();
      return;
    }
    if (res.kind === "ok") {
      setTerms(res.data.items);
      setConflictBanner(null);
      setFormError(null);
      setFormState((prev) => {
        if (!prev || prev.mode !== "edit" || !prev.term) return prev;
        const refreshed = res.data.items.find((t) => t.id === prev.term!.id) ?? null;
        return refreshed ? { ...prev, term: refreshed, instanceKey: prev.instanceKey + 1 } : null;
      });
    } else if (res.kind === "unavailable") {
      setConflictBanner("Server unavailable while reloading latest terms. Please try again.");
    } else {
      setConflictBanner(res.message);
    }
  }, [agreementId, onUnauthenticated]);

  const handleOpenDocument = useCallback(
    (docId: string) => {
      setLocalDocChoice({ baseRouteVersion: routeVersion, documentId: docId });
      setActivePageState({ documentId: docId, pageNo: 1 });
      setSelectedEvidence(null);
      setPendingSelection(null);
      onNavigate(buildAgreementReviewPath(agreementId, docId));
    },
    [agreementId, onNavigate, routeVersion],
  );

  const handleUploaded = useCallback((result: DocumentUploadPayload) => {
    setTrackedJob({ documentId: result.data.id, jobId: result.data.job_id });
  }, []);

  const handleManualDocSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = manualDocIdInput.trim();
    if (!isUuid(trimmed)) {
      setManualDocError("Enter a valid UUID document identifier.");
      return;
    }
    setManualDocError(null);
    setLocalDocChoice({ baseRouteVersion: routeVersion, documentId: trimmed });
    setActivePageState({ documentId: trimmed, pageNo: 1 });
    setSelectedEvidence(null);
    setPendingSelection(null);
    onNavigate(buildAgreementReviewPath(agreementId, trimmed));
  };

  const handleCreateTerm = async (body: DraftTermCreateBody): Promise<boolean> => {
    setFormSubmitting(true);
    setFormError(null);
    const res = await createDraftTerm(agreementId, body, { csrfTokenFallback: session.csrf_token });
    setFormSubmitting(false);
    if (res.kind === "unauthenticated") {
      onUnauthenticated();
      return false;
    }
    if (res.kind === "unavailable") {
      setFormError("Server temporarily unavailable. Your entries were kept.");
      return false;
    }
    if (res.kind === "error") {
      setFormError(res.message);
      return false;
    }
    setTerms((prev) => [...prev, res.data]);
    setFormState(null);
    return true;
  };

  const handleUpdateTerm = async (termId: string, body: DraftTermUpdateBody): Promise<boolean> => {
    setFormSubmitting(true);
    setFormError(null);
    const res = await updateDraftTerm(termId, body, { csrfTokenFallback: session.csrf_token });
    setFormSubmitting(false);
    if (res.kind === "unauthenticated") {
      onUnauthenticated();
      return false;
    }
    if (res.kind === "unavailable") {
      setFormError("Server temporarily unavailable. Your entries were kept.");
      return false;
    }
    if (res.kind === "error") {
      if (res.code === "row_version_conflict") {
        setConflictBanner(res.message);
      } else {
        setFormError(res.message);
      }
      return false;
    }
    setTerms((prev) => prev.map((t) => (t.id === res.data.id ? res.data : t)));
    setConflictBanner(null);
    setFormState(null);
    return true;
  };

  const handleSetTermStatus = async (term: DraftTermResponse, status: "confirmed" | "rejected") => {
    setTermBusyId(term.id);
    setFormError(null);
    const res = await updateDraftTerm(
      term.id,
      { row_version: term.row_version, review_status: status },
      { csrfTokenFallback: session.csrf_token },
    );
    setTermBusyId(null);
    if (res.kind === "unauthenticated") {
      onUnauthenticated();
      return;
    }
    if (res.kind === "unavailable") {
      setFormError("Server temporarily unavailable. Please retry.");
      return;
    }
    if (res.kind === "error") {
      if (res.code === "row_version_conflict") {
        setConflictBanner(res.message);
      } else {
        setFormError(res.message);
      }
      return;
    }
    setTerms((prev) => prev.map((t) => (t.id === res.data.id ? res.data : t)));
    setConflictBanner(null);
  };

  const handleCreateRelation = async (body: DraftRelationCreateBody): Promise<boolean> => {
    setRelationSubmitting(true);
    setRelationError(null);
    const res = await createDraftRelation(agreementId, body, {
      csrfTokenFallback: session.csrf_token,
    });
    setRelationSubmitting(false);
    if (res.kind === "unauthenticated") {
      onUnauthenticated();
      return false;
    }
    if (res.kind === "unavailable") {
      setRelationError("Server temporarily unavailable. Please retry.");
      return false;
    }
    if (res.kind === "error") {
      setRelationError(res.message);
      return false;
    }
    setRelations((prev) => [...prev, res.data]);
    return true;
  };

  const handleDeleteRelation = async (relationId: string) => {
    setRelationDeletingId(relationId);
    setRelationError(null);
    const res = await deleteDraftRelation(relationId, { csrfTokenFallback: session.csrf_token });
    setRelationDeletingId(null);
    if (res.kind === "unauthenticated") {
      onUnauthenticated();
      return;
    }
    if (res.kind === "unavailable") {
      setRelationError("Server temporarily unavailable. Please retry.");
      return;
    }
    if (res.kind === "error") {
      setRelationError(res.message);
      return;
    }
    setRelations((prev) => prev.filter((r) => r.id !== relationId));
  };

  const handleSaveCategory = async (
    category: TermCategory,
    state: CategoryReviewState,
    note: string | null,
  ) => {
    setSavingCategory(category);
    setChecklistError(null);
    const res = await upsertCategoryReview(
      agreementId,
      category,
      { state, note },
      { csrfTokenFallback: session.csrf_token },
    );
    setSavingCategory(null);
    if (res.kind === "unauthenticated") {
      onUnauthenticated();
      return;
    }
    if (res.kind === "unavailable") {
      setChecklistError("Server temporarily unavailable. Please retry.");
      return;
    }
    if (res.kind === "error") {
      setChecklistError(res.message);
      return;
    }
    setReviews((prev) => {
      const idx = prev.findIndex((item) => item.category === category);
      if (idx === -1) return [...prev, res.data];
      return prev.map((item, i) => (i === idx ? res.data : item));
    });
  };

  if (loadStatus === "loading") {
    return (
      <section className="review-card" role="status" aria-live="polite">
        <p className="review-muted">Loading review workspace…</p>
      </section>
    );
  }

  if (loadStatus === "error") {
    return (
      <section className="review-card" role="alert">
        <p className="review-banner review-banner-error">{loadError ?? "Unable to load review."}</p>
        <div className="review-row">
          <button
            type="button"
            className="review-btn review-btn-primary"
            onClick={() => setReloadNonce((n) => n + 1)}
          >
            Retry
          </button>
          <button
            type="button"
            className="review-btn"
            onClick={() => onNavigate(buildRightsPath({ agreementId }))}
          >
            Rights inventory
          </button>
          <button type="button" className="review-btn" onClick={onBackHome}>
            Back home
          </button>
        </div>
      </section>
    );
  }

  return (
    <div className="review-workspace">
      <header className="review-header">
        <div className="review-header-main">
          <h2 className="review-title">{agreement?.title ?? "Agreement review"}</h2>
          <p className="review-subtitle">
            Manual draft rights review (AI disabled) · Status:{" "}
            <span className="review-badge">{agreement?.status ?? "draft"}</span>
          </p>
        </div>
        <div className="review-header-actions">
          {!canMutate && (
            <span className="review-badge review-badge-warn" data-testid="readonly-badge">
              Read-only access
            </span>
          )}
          <button
            type="button"
            className="review-btn"
            onClick={() => onNavigate(buildRightsPath({ agreementId }))}
          >
            Rights inventory
          </button>
          <button type="button" className="review-btn" onClick={onBackHome}>
            Back home
          </button>
        </div>
      </header>

      {invalidUrlDocumentId && (
        <p className="review-banner review-banner-warning" role="alert">
          The documentId parameter in the URL is not a valid UUID.
        </p>
      )}

      {conflictBanner && (
        <div className="review-banner review-banner-warning" role="alert" data-testid="conflict-banner">
          <span>{conflictBanner}</span>
          <button
            type="button"
            className="review-btn review-btn-sm"
            onClick={() => void handleReloadLatestTerms()}
          >
            Reload latest
          </button>
        </div>
      )}

      {formError && !formState && (
        <p className="review-banner review-banner-error" role="alert">
          {formError}
        </p>
      )}

      <div className="review-grid">
        <div className="review-pane">
          {termDocumentIds.length > 1 && (
            <div className="review-card">
              <label htmlFor="active-document-select" className="review-label">
                Active document
              </label>
              <select
                id="active-document-select"
                className="review-select"
                value={activeDocumentId ?? ""}
                onChange={(event) => {
                  const nextDocId = event.target.value;
                  setLocalDocChoice({ baseRouteVersion: routeVersion, documentId: nextDocId });
                  setActivePageState({ documentId: nextDocId, pageNo: 1 });
                  setSelectedEvidence(null);
                  setPendingSelection(null);
                  onNavigate(buildAgreementReviewPath(agreementId, nextDocId));
                }}
              >
                {termDocumentIds.map((docId) => (
                  <option key={docId} value={docId}>
                    {docId}
                  </option>
                ))}
              </select>
            </div>
          )}

          {!activeDocumentId ? (
            <form
              className="review-card"
              onSubmit={handleManualDocSubmit}
              data-testid="manual-doc-form"
            >
              <h3 className="review-card-title">Open a document</h3>
              <p className="review-muted">
                No draft terms link to a document yet. Enter a document UUID to open the PDF viewer
                and extracted page text.
              </p>
              {manualDocError && (
                <p className="review-banner review-banner-error" role="alert">
                  {manualDocError}
                </p>
              )}
              <div className="review-field">
                <label htmlFor="manual-document-id" className="review-label">
                  Document ID
                </label>
                <input
                  id="manual-document-id"
                  type="text"
                  className="review-input"
                  placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
                  value={manualDocIdInput}
                  onChange={(event) => setManualDocIdInput(event.target.value)}
                />
              </div>
              <div>
                <button type="submit" className="review-btn review-btn-primary">
                  Load document
                </button>
              </div>
            </form>
          ) : (
            <>
              <PdfViewer
                documentId={activeDocumentId}
                evidence={mappedHighlight}
                pageGeometryVersion={activePageMeta?.geometry_version ?? null}
                enableManualSelection={canMutate}
                onManualSelection={(selection) => {
                  setPendingSelection({ documentId: activeDocumentId, selection });
                  if (!formState && canMutate) {
                    setActiveTab("terms");
                    setFormState({
                      mode: "create",
                      category: "usage",
                      term: null,
                      instanceKey: Date.now(),
                    });
                  }
                }}
                onPageChange={(nextPage) =>
                  setActivePageState({ documentId: activeDocumentId, pageNo: nextPage })
                }
              />

              <section className="review-card" aria-label="Extracted page text">
                <div className="review-card-header">
                  <h3 className="review-card-title">Extracted text (Page {activePageNo})</h3>
                  {activePageMeta && (
                    <span
                      className={`review-badge ${
                        activePageMeta.text_source === "pdf_text"
                          ? "review-badge-info"
                          : "review-badge-warn"
                      }`}
                      data-testid="page-text-source"
                    >
                      {activePageMeta.text_source} · v{activePageMeta.geometry_version}
                    </span>
                  )}
                </div>

                {visibleBlocksError && (
                  <p className="review-banner review-banner-error" role="alert">
                    {visibleBlocksError}
                  </p>
                )}

                {visibleBlocksLoading && visibleBlocks.length === 0 ? (
                  <p className="review-muted" role="status">
                    Loading page text…
                  </p>
                ) : visibleBlocks.length === 0 ? (
                  <p className="review-muted">No extracted text blocks on this page.</p>
                ) : (
                  <ul className="review-block-list">
                    {visibleBlocks.map((block) => (
                      <li key={block.id} className="review-block">
                        <span className="review-meta">{block.block_key}</span>
                        <p className="review-block-text">{block.text}</p>
                      </li>
                    ))}
                  </ul>
                )}

                {visibleBlocksCursor && (
                  <div>
                    <button
                      type="button"
                      className="review-btn review-btn-sm"
                      disabled={visibleBlocksLoading}
                      onClick={() => void handleLoadMoreBlocks()}
                    >
                      {visibleBlocksLoading ? "Loading…" : "Load more blocks"}
                    </button>
                  </div>
                )}
              </section>
            </>
          )}
        </div>

        <div className="review-pane">
          <nav className="review-tabs" aria-label="Review sections">
            <button
              type="button"
              className={`review-tab${activeTab === "terms" ? " review-tab-active" : ""}`}
              onClick={() => setActiveTab("terms")}
            >
              Terms ({terms.length})
            </button>
            <button
              type="button"
              className={`review-tab${activeTab === "relations" ? " review-tab-active" : ""}`}
              onClick={() => setActiveTab("relations")}
            >
              Relations ({relations.length})
            </button>
            <button
              type="button"
              className={`review-tab${activeTab === "checklist" ? " review-tab-active" : ""}`}
              onClick={() => setActiveTab("checklist")}
            >
              Checklist ({reviews.length}/7)
            </button>
            <button
              type="button"
              className={`review-tab${activeTab === "documents" ? " review-tab-active" : ""}`}
              onClick={() => setActiveTab("documents")}
            >
              Documents &amp; upload
            </button>
            <button
              type="button"
              className={`review-tab${activeTab === "versions" ? " review-tab-active" : ""}`}
              onClick={() => setActiveTab("versions")}
            >
              Versions &amp; publish
            </button>
          </nav>

          {activeTab === "terms" && (
            <>
              {formState && canMutate && (
                <CategoryForm
                  key={`${formState.mode}-${formState.term?.id ?? "new"}-${formState.instanceKey}`}
                  mode={formState.mode}
                  initialCategory={formState.category}
                  activeDocumentId={activeDocumentId}
                  editingTerm={formState.term}
                  pendingSelection={activePendingSelection?.selection ?? null}
                  pendingSelectionDocumentId={activePendingSelection?.documentId ?? null}
                  submitting={formSubmitting}
                  serverError={formError}
                  onConsumeSelection={() => setPendingSelection(null)}
                  onCreate={handleCreateTerm}
                  onUpdate={handleUpdateTerm}
                  onCancel={() => {
                    setFormState(null);
                    setFormError(null);
                    setPendingSelection(null);
                  }}
                />
              )}
              <TermList
                terms={terms}
                canMutate={canMutate}
                busyTermId={termBusyId}
                selectedEvidenceId={activeSelectedEvidence?.id ?? null}
                onSelectEvidence={(_term, ev) => {
                  setSelectedEvidence(ev);
                  setActivePageState({ documentId: ev.document_id, pageNo: ev.page_no });
                  if (ev.document_id !== activeDocumentId) {
                    setLocalDocChoice({
                      baseRouteVersion: routeVersion,
                      documentId: ev.document_id,
                    });
                    setPendingSelection(null);
                    onNavigate(buildAgreementReviewPath(agreementId, ev.document_id));
                  }
                }}
                onCreateNew={(category) => {
                  setFormError(null);
                  setFormState((prev) => ({
                    mode: "create",
                    category,
                    term: null,
                    instanceKey: (prev?.instanceKey ?? 0) + 1,
                  }));
                }}
                onEdit={(term) => {
                  setFormError(null);
                  setFormState((prev) => ({
                    mode: "edit",
                    category: term.category,
                    term,
                    instanceKey: (prev?.instanceKey ?? 0) + 1,
                  }));
                }}
                onSetStatus={(term, status) => void handleSetTermStatus(term, status)}
              />
            </>
          )}

          {activeTab === "relations" && (
            <RelationEditor
              terms={terms}
              relations={relations}
              canMutate={canMutate}
              submitting={relationSubmitting}
              deletingId={relationDeletingId}
              serverError={relationError}
              onCreate={handleCreateRelation}
              onDelete={handleDeleteRelation}
            />
          )}

          {activeTab === "checklist" && (
            <CategoryChecklist
              terms={terms}
              reviews={reviews}
              canMutate={canMutate}
              savingCategory={savingCategory}
              serverError={checklistError}
              onSave={handleSaveCategory}
            />
          )}

          {activeTab === "documents" && (
            <div className="review-upload-stack" data-testid="documents-upload-tab">
              <UploadPanel
                agreementId={agreementId}
                canUpload={canUpload}
                csrfTokenFallback={session.csrf_token}
                onUnauthenticated={onUnauthenticated}
                onUploaded={handleUploaded}
              />
              {trackedJob ? (
                <JobStatus
                  documentId={trackedJob.documentId}
                  jobId={trackedJob.jobId}
                  canRetry={canUpload}
                  csrfTokenFallback={session.csrf_token}
                  onUnauthenticated={onUnauthenticated}
                  onOpenDocument={handleOpenDocument}
                  onRetryQueued={(nextJobId) =>
                    setTrackedJob((prev) =>
                      prev ? { documentId: prev.documentId, jobId: nextJobId } : null,
                    )
                  }
                />
              ) : activeDocumentId ? (
                <JobStatus
                  documentId={activeDocumentId}
                  jobId={null}
                  canRetry={canUpload}
                  csrfTokenFallback={session.csrf_token}
                  onUnauthenticated={onUnauthenticated}
                  onOpenDocument={handleOpenDocument}
                  onRetryQueued={(nextJobId) =>
                    setTrackedJob({ documentId: activeDocumentId, jobId: nextJobId })
                  }
                />
              ) : null}
            </div>
          )}

          {activeTab === "versions" && (
            <>
              <PublishPanel
                terms={terms}
                reviews={reviews}
                canMutate={canMutate}
                publishing={publishing}
                publishError={publishError}
                publishGateErrors={publishGateErrors}
                lastPublished={lastPublished}
                onPublish={handlePublish}
              />
              <VersionHistory
                versions={versions}
                loading={versionsLoading}
                error={versionsError}
                onRetry={() => setVersionsReloadNonce((n) => n + 1)}
              />
            </>
          )}
        </div>
      </div>
    </div>
  );
}
