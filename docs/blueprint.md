# Licentra: Implementation Blueprint

**Licentra — Creator Usage-Rights Management Platform**

Single source of truth for development with Google Antigravity · Version 2.0 · 25 December 2026. This version replaces all earlier versions.

# 0. Summary and binding decisions

Licentra connects creator agreements, structured usage rights, campaigns and content assets. A team proposes a use and gets a deterministic decision with the clauses behind it. **AI proposes, a person confirms, tested Python rules decide.**

| **Topic** | **Binding decision** |
|----|----|
| Positive decisions | Only from published, human-confirmed terms. Uncertain or conflicting information never produces one. |
| Silence | Means "no recorded grant", and only after every term category has been reviewed. |
| Term model | Category-specific, discriminated schemas. Unknown values are explicit states. |
| Exclusivity | Extracted and reviewed in the MVP; the conflict check is release 1.1. It is not part of the usage check. |
| Tenancy | Composite foreign keys plus forced row-level security. No runtime role can bypass it. |
| Jobs | PostgreSQL table, one embedded worker. No Redis or Kafka. |
| Public demo | Synthetic sandboxes, recorded extraction results, no uploads, no live model calls. |
| AI frameworks | No LangChain, LangGraph, MCP or agents. The workflow is a fixed pipeline and a state machine. |
| Documents | PDF only. |
| Scope | M0–M7 is the MVP. OCR (M8) and clause search (M9) are future enhancements. |

# 1. Product vision and positioning

**Vision:** before reusing creator content, a team can ask "may we run this, here, like this, on these dates?" and trace the answer to a clause.

**Positioning:** a rights operations workspace for influencer agencies that receive agreements from many sources. It is not a creator marketplace, e-signature tool, payments product, DAM replacement or legal advice.

**Portfolio one-liner:** "AI reads the contract, a person confirms it, tested rules decide, and every answer shows its evidence."

Outcome wording is always "under recorded terms". The product never states that a use is legally safe.

# 2. Target users, personas and workflows

These personas are design assumptions until tested in interviews.

| **Persona** | **Role** | **Job to do** |
|----|----|----|
| Priya, campaign manager | manager | Link assets to agreements and run checks |
| Arjun, rights reviewer | rights_reviewer | Confirm extracted terms, resolve exceptions, record approvals |
| Meera, paid media buyer | viewer | Check a video before spending on it |
| Agency owner | owner | Members, accountability, upcoming expiries |

**Core workflow:** agreement arrives → upload → extraction → review → publish rights → register and link assets → check a proposed use → proceed, request permission or escalate → track expiry.

# 3. Problem definition and differentiation

Permissions sit inside PDFs, assets sit in drives, and the person launching an advertisement may see neither. Use outside a licence risks takedowns, fees and damaged creator relationships.

Public pages reviewed on 25 December 2026 (vendor claims, not product-tested):

| **Product** | **Claim** |
|----|----|
| [UGCBloom](https://ugcbloom.com/) | AI agents for sourcing, negotiation, video review and payouts; usage and advertising rights tracked per video |
| [KinFlux](https://kinflux.co/en/comparatif-logiciels-gestion-campagnes-influence) | Campaign execution with contracts, usage rights and evidence, depending on plan |
| [Sitecore DAM](https://www.sitecore.com/solutions/topics/digital-asset-management/how-to-manage-digital-assets) | Rights and expiry checks before an asset is published |

Rights tracking, expiry handling and pre-publication gating are therefore **not new**.

**Hypothesis (unverified):** agencies holding agreements signed outside any one platform lack a way to test a multi-dimensional proposed use against confirmed clauses and see why.

**Needs customer validation:** how often teams reuse content, who carries the risk, whether they would upload contracts to a third party, and whether anyone would pay. Interview 5–8 agency or creator-manager contacts before M5.

# 4. MVP scope and future enhancements

| **MVP (M0–M7)** | **Future: M8, M9 and release 1.1** | **Outside this project** |
|----|----|----|
| Organisations, five roles, tenant isolation | OCR for scanned PDFs (M8) | LangGraph or agent review flow |
| Brands, creators, campaigns, assets | Clause search (M9) | MCP server |
| PDF upload and text extraction | Exclusivity conflict check | Creator and brand portals |
| AI extraction and manual term entry | Email notifications | E-signature, payments, platform APIs |
| Review, relations, publication, versions | DOCX input | Visual asset matching |
| Usage check with evidence and highlighting | Extension request drafts | Classical ML |
| Approval records, exception queue, tasks, expiry alerts | Platform authorisation tracking |  |
| Isolated synthetic public demo | CSV export |  |

The product must be usable with AI disabled: a reviewer can enter every term by hand.

# 5. End-to-end user journeys

**A. Onboard.** Priya creates a campaign, uploads an agreement and selects brand and creator. A job extracts text and proposes terms. Arjun reviews each beside its highlighted source, confirms, edits, rejects or adds, sets every category to present, confirmed absent or unclear, and publishes rights version 1.

**B. Check a reuse.** Priya requests paid Instagram use in India and the UAE for March. The result is *Not permitted under recorded terms*: India is covered, the UAE is not. The screen shows both, never "partially permitted".

**C. Amendment.** An extension is uploaded. Until it is reviewed, checks on linked assets return *Requires review*. Arjun records what each new term replaces or excepts and publishes version 2. Earlier checks show as out of date.

**D. Ambiguity.** A contract says "digital promotional use". Arjun marks the usage type and channel unclear. Affected checks return *Requires review*. His later decision is recorded beside, not over, the engine outcome.

**E. Approval.** A grant needs written approval for paid use. The check returns *Requires review*. A reviewer records the approval with proof and validity dates; a new check can then pass.

**F. Expiry.** A daily scan creates one alert per grant at 30, 14 and 3 days. The owner assigns a renewal task.

**G. AI unavailable.** Extraction fails after retries. The reviewer selects text in the PDF and enters terms manually. Everything downstream works.

**H. Public visitor.** A recruiter starts a sandbox, processes a bundled synthetic agreement using a recorded extraction, reviews, publishes and runs a check.

# 6. Requirements

## Functional

| **ID** | **Requirement** |
|----|----|
| F1 | Every business record belongs to one organisation |
| F2 | Upload, version and privately retrieve agreement PDFs |
| F3 | Propose category-specific terms with page and quote evidence |
| F4 | Only published, human-confirmed terms affect decisions |
| F5 | Published rights versions are immutable |
| F6 | An asset links to one or more agreements |
| F7 | A check returns outcome, reason codes, per-territory and per-date coverage, evidence and required actions |
| F8 | Every check stores a snapshot that can be replayed |
| F9 | A Requires review result creates one review item |
| F10 | Reviewers record approval and payment preconditions with proof |
| F11 | Expiry alerts are created once per grant and threshold |
| F12 | Sensitive actions are written to an append-only audit log |
| F13 | Job state and failure reason are visible to the user |
| F14 | The public demo provides isolated, expiring synthetic organisations |

## Non-functional targets

- Usage check p95 under 500 ms on a warm server with 100 terms and 50 territories.

- Zero cross-tenant reads or writes in the isolation suite.

- Uploads at most 10 MB and 40 pages.

- Core flows keyboard-accessible; outcomes never shown by colour alone.

- 100% branch coverage for rights_engine; about 80% elsewhere.

- Structured logs with request ID and no contract text or secrets.

- Local development runs on a 16 GB laptop without a GPU or local model.

# 7. Architecture

A modular monolith: one FastAPI codebase, one PostgreSQL database, one storage interface and one React application.

```text
Browser (React + TypeScript)
      |
Cloudflare Pages: static app + /api/* proxy (same origin)
      |
FastAPI service (one Docker image, one process, on Render)
  API routers -> services -> repositories
  identity | catalog | agreements | extraction | rights | checks | workflow
  rights_engine   pure Python: no DB, network, clock or LLM
  embedded worker one job at a time, PostgreSQL-backed
  adapters        LLM: fixture | gemini | disabled
                  storage: local | s3
      |                    |                     |
PostgreSQL (Neon)   Private file storage     LLM API
data, jobs, audit   (full mode: R2; demo:    (never called in
                     bundled seed files)      the public demo)
 
GitHub Actions daily -> POST /api/v1/internal/maintenance
```

**Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (synchronous), Alembic, psycopg 3, uv, pytest, Hypothesis, Ruff, mypy; React, TypeScript, Vite, React Router, TanStack Query, Tailwind, shadcn/ui, react-pdf, Playwright. Pin versions in lockfiles.

# 8. Frontend structure

| **Route** | **Page** | **Key components** |
|----|----|----|
| /login, /demo | Sign in, start sandbox | ServerWakeNotice |
| / | Work queue | QueueList |
| /campaigns, /campaigns/:id, /creators, /brands | Catalog | DataTable, RecordDrawer |
| /agreements, /agreements/:id | Versions and processing | UploadPanel, SamplePicker, JobStatus |
| /agreements/:id/review | **Review workspace** | PdfViewer, HighlightLayer, TermList, CategoryForm, RelationEditor, CategoryChecklist |
| /rights | Inventory | RightsTable, StatusBadge |
| /assets, /assets/:id | Assets and links | AssetCard, AnchorDates, ApprovalRecords |
| /assets/:id/check | **Usage check** | RequestForm, OutcomePanel, CoverageMatrix, EvidenceCard |
| /checks/:id | Saved decision | DecisionTrace, StaleBanner |
| /reviews, /tasks | Exceptions and work | ResolutionForm |
| /settings/members, /audit | Administration | RoleSelect, AuditTable |

```text
web/src/
  app/         router, providers, layout
  features/    auth, catalog, agreements, review, rights, assets, checks, tasks
  components/  shared UI
  api/         client generated from OpenAPI
  lib/         dates, territories, permissions, pdfGeometry
```

TermList renders one form per category from the generated discriminated types. The UI hides actions a role or demo organisation cannot perform, and the server enforces the same rules.

# 9. Backend module boundaries

```text
api/app/
  core/          config, db, tenancy, security, errors, logging, limits
  modules/
    identity/    users, sessions, organisations, memberships, invites
    catalog/     brands, creators, campaigns, assets
    agreements/  uploads, documents, geometry, processing
    extraction/  LLM schemas, prompts, providers, grounding
    rights/      drafts, relations, publication, inventory
    checks/      context building, engine adapter, approvals, resolutions
    workflow/    tasks, notifications, audit
    demo/        sandbox seed, sample ingest, purge
  rights_engine/ types, dates, territories, matching, evaluate, explain
  jobs/          queue, worker, handlers
  storage/       local, s3
```

Routers never query the database. Modules call each other's services, not repositories. rights_engine owns the term types and imports only the standard library and Pydantic; other modules import those types from it.

# 10. Database schema

Every tenant table has org_id uuid not null, id uuid primary key, created_at, created_by and unique (org_id, id). Foreign keys between tenant tables are composite (org_id, x_id), so a row cannot point into another organisation.

| **Table** | **Important columns and constraints** |
|----|----|
| organizations | name, timezone, is_demo, expires_at (its id is the tenant key) |
| users, sessions | Global identity tables. Email unique (citext); password_hash; session token_hash, active_org_id, expires_at |
| memberships | org_id, user_id, role; unique (org_id, user_id) |
| invites | org_id, token_hash, role, expires_at, used_at |
| brands, creators | name, contact, notes; creator handles (jsonb) |
| campaigns | brand_id, name, start_date, end_date |
| campaign_creators | unique (org_id, campaign_id, creator_id) |
| agreements | brand_id, creator_id, campaign_id nullable, title, signed_on, timezone, status |
| documents | agreement_id, kind (base, amendment, extension), version_no, sha256, storage_key, page_count, processing_status; unique (org_id, agreement_id, version_no) and (org_id, agreement_id, sha256) |
| document_pages | document_id, page_no (from 1), width_pt, height_pt, rotation, crop_box, text_source, geometry_version |
| text_blocks | document_id, page_no, ordinal, section_label, text, words (jsonb, canonical boxes), bbox, tsv |
| extraction_runs | document_id, provider, model, prompt_version, schema_version, raw_output, tokens, status, error_code; unique (org_id, document_id, provider, model, prompt_version, schema_version) |
| draft_terms | agreement_id, document_id, run_id nullable, term_key, category, payload, review_status (proposed, confirmed, edited, rejected), flags, reviewed_by, row_version |
| draft_relations | agreement_id, from_term_key, to_term_key, relation, effective_from |
| draft_evidence | draft_term_id, document_id, page_no, block_ids, quote, quote_verified, regions, location_quality |
| category_reviews | agreement_id, category, state (present, confirmed_absent, unclear) |
| rights_versions | agreement_id, version_no, category_states, reviewed_document_ids, terminated_effective_on, published_by, published_at |
| terms | rights_version_id, term_key, category, payload, payload_hash, schema_version, source_document_id |
| term_relations | rights_version_id, from_term_id, to_term_id, relation (replaces, exception_to, contradicts), effective_from |
| term_evidence | term_id, document_id, page_no, block_ids, quote, quote_verified, regions, location_quality |
| assets | campaign_id, creator_id, type, title, external_url or storage_key, sha256, delivered_on, first_published_on |
| asset_agreements | asset_id, agreement_id; unique |
| condition_fulfilments | asset_id, term_key, payload_hash, status (met, revoked), valid_from, valid_to, proof_note; append-only |
| usage_checks | asset_id, request, outcome, reason_codes, snapshot, inputs_hash, trace, engine_version |
| review_items | usage_check_id unique, status, assignee_id, resolution, rationale |
| tasks | type, subject_type, subject_id, assignee_id, due_on, status |
| notifications | user_id, type, dedupe_key; unique (org_id, user_id, dedupe_key) |
| idempotency_keys | key, route, body_hash, response; unique (org_id, key, route) |
| audit_events | actor_id, action, entity_type, entity_id, before, after, request_id |
| jobs | type, payload (IDs only), status, stage, attempts, max_attempts, run_after, lease_token, locked_until, heartbeat_at, dedupe_key, last_error_code, started_at, finished_at |
| rate_limits | Global, no contract data: key hash, window_start, count |
| clause_embeddings | **M9 only:** block_id, model, embedding, content_hash |

```text
organization 1-* brand, creator, campaign
agreement    *-1 brand, creator
agreement    1-* document 1-* page, text_block
agreement    1-* rights_version 1-* term 1-* term_evidence
term         *-* term (term_relations, same rights version)
asset        *-* agreement
asset        1-* condition_fulfilment, usage_check 0-1 review_item
```

**Why \`payload\` is JSONB:** each category has a different shape, and the engine loads whole rights versions into Python. Pydantic validates on every write and read; category and schema_version are real columns. Per-category tables would give stronger SQL constraints at the cost of seven table pairs. Revisit only if SQL must filter deeply inside terms.

**Immutability:** the runtime role has SELECT and INSERT only on rights_versions, terms, term_relations, term_evidence, usage_checks, condition_fulfilments and audit_events. Demo purge is the single controlled exception (section 11). A check is **out of date** when recomputing its input hash (rights versions, links, anchors, approvals) gives a different value.

# 11. Multi-tenancy, authentication, RBAC and security

## Database roles

| **Role** | **Used by** | **Rights** |
|----|----|----|
| licentra_owner | Alembic in CI or by hand | Owns schema objects. Its URL is never present in the running service. |
| licentra_app | API and worker | DML only. NOSUPERUSER, NOBYPASSRLS, owns nothing, member of no privileged role. |
| licentra_dispatch | NOLOGIN; owns narrow functions | Claim a job, look up an invite by token hash, list organisation IDs |
| licentra_purge | NOLOGIN; owns the purge function | Deletes one expired demo organisation |

No runtime login can bypass RLS. Create roles with SQL, because a managed database's default or console-created role may carry BYPASSRLS. At startup the service **refuses to run** if its role is superuser, has BYPASSRLS or owns any table.

## Row-level security

Every table with org_id has both ENABLE and FORCE ROW LEVEL SECURITY, as does organizations.

```sql
ALTER TABLE agreements ENABLE ROW LEVEL SECURITY;
ALTER TABLE agreements FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant ON agreements
  USING (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
  WITH CHECK (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid);
```

- memberships also allows a user to SELECT their own rows (app.user_id), and organizations those they belong to, for organisation switching.

- jobs, invites and organizations have an extra policy for licentra_dispatch only. Its functions are SECURITY DEFINER with a fixed search_path, and return the minimum columns.

- The purge function sets the tenant context itself and verifies is_demo and expires_at \< now() before deleting.

- A CI test reads the system catalog and fails if any table with org_id lacks forced RLS or a policy.

## Transaction-local context

Set context with set_config('app.org_id', :org, true) and set_config('app.user_id', :user, true) in a SQLAlchemy after-begin hook, so every new transaction gets it and it disappears on commit or rollback. Never use session-level SET. A missing context returns no rows and rejects writes. With a transaction-mode pooler, disable psycopg server-side prepared statements unless compatibility is verified.

The organisation comes from the session and a checked membership, never from a client-supplied ID. Registration and sandbox creation generate the organisation ID on the server and set it as context before inserting.

## Required isolation tests

All run as licentra_app. Docker's default postgres user is a superuser and would make them pass falsely.

| **Test** | **Expected** |
|----|----|
| Raw SQL with no context | No tenant rows; inserts fail |
| Raw SQL in org A selecting, updating, deleting org B rows | Zero rows affected |
| Insert referencing org B's parent from org A | Rejected by composite key or policy |
| Pool size 1: org A request, then a query without context | No rows, after commit, rollback and exception |
| Every API route with another tenant's IDs | 404 and no change |
| Job for org A, then job for org B on the same connection | Each sees only its own data |
| Job whose payload names another org's record | Fails with NOT_FOUND, no write |
| Purge of a real or unexpired organisation | Refused |

## Authentication and roles

Argon2id password hashes; opaque session token stored hashed; HttpOnly, Secure, SameSite=Lax cookie; Origin check and CSRF token on writes; login rate limit. No tokens in browser storage. Admins create one-time invite links; password reset is deferred.

| **Action** | **owner** | **admin** | **rights_reviewer** | **manager** | **viewer** |
|----|----|----|----|----|----|
| Manage members | yes | yes, not owners | no | no | no |
| Edit catalog and assets | yes | yes | no | yes | no |
| Upload agreements | yes | yes | yes | yes | no |
| Confirm and publish rights | yes | no | yes | no | no |
| Record approvals, resolve reviews | yes | no | yes | no | no |
| Run checks | yes | yes | yes | yes | yes |
| View audit log | yes | yes | yes | no | no |

A demo organisation additionally forbids uploads, invites, member changes and live AI calls, whatever the role.

## Document security and rate limits

Private storage with server-generated keys; download only through an authorised endpoint; check magic bytes, size and page count; reject encrypted or malformed files; parse in a subprocess with a time limit (also avoids PDF library thread-safety problems); never execute embedded content.

| **Limit**            | **Default**                            |
|----------------------|----------------------------------------|
| File size, pages     | 10 MB, 40                              |
| Login attempts       | 10 per IP per 15 minutes               |
| Demo sandboxes       | 5 per IP per hour; 100 active in total |
| API requests         | 120 per session per minute             |
| AI pages (full mode) | 100 per organisation per day           |

The Pages proxy adds a shared secret and the client IP. The API rejects requests without the secret, except /healthz, and trusts the forwarded IP only with it. Real customer data would also need malware scanning, retention and deletion policy, provider data-processing review and legal review, including India's data protection law.

# 12. Contract ingestion and document processing

```text
job:      queued -> running -> succeeded | failed | cancelled
document: uploaded -> processing -> ready_for_review | failed
stage:    validate -> text -> segment -> extract -> ground -> sweep
```

1.  **Validate:** type, size, pages, encryption, duplicate hash.

2.  **Text:** pdfplumber for words and positions, pypdfium2 for rendering. Check licences before adding another PDF library.

3.  **Segment:** blocks by headings and clause numbers with stable IDs such as p4-b07.

4.  **Extract:** section 13, skipped when AI is disabled.

5.  **Ground:** match each quote to its cited block after normalising whitespace, hyphenation and quotation marks; derive highlight rectangles.

6.  **Sweep:** list uncited blocks containing words such as exclusive, perpetual, territory, paid, whitelist, terminate, renew, approval or edit.

A retry resumes after the last completed stage. A page with little extractable text is marked needs_manual in the MVP: the reviewer types the quote and page, and location quality is page_only. OCR is M8.

## Evidence coordinate convention

| **Item** | **Rule** |
|----|----|
| Page number | 1-based physical page index in database, API and UI. Printed page labels are not used. |
| Canonical space | The page as displayed: crop box applied, then the PDF's own rotation. Origin top-left, x right, y down. |
| Units | Normalised 0 to 1 by displayed width and height; rectangle {x0,y0,x1,y1} with x0 \< x1 and y0 \< y1 |
| Multi-line or multi-page | A list of {page, rects\[\]}, one rectangle per line |
| Stored with page | Width and height in points, rotation (0, 90, 180, 270), crop box, geometry version |

The backend adapter is the only code that converts library coordinates into canonical space. Do not assume how a library treats rotation or crop offsets: prove it with fixtures at each rotation and with a non-zero crop box.

The frontend draws an overlay on the page rendered by PDF.js with its default viewport, which applies the PDF's rotation: left = x0 × viewport.width, top = y0 × viewport.height, and likewise for size, in CSS pixels, not canvas device pixels. If the user rotates the view further clockwise, transform first:

| **Extra rotation** | **New rectangle (x0, y0, x1, y1)** |
|--------------------|------------------------------------|
| 90                 | 1−y1, x0, 1−y0, x1                 |
| 180                | 1−x1, 1−y1, 1−x0, 1−y0             |
| 270                | y0, 1−x1, y1, 1−x0                 |

Manual selections are converted back with the inverse transform, and the server checks the selected text against the page.

**Fallback:** if rectangles are missing, out of range, from a different geometry version or the quote cannot be matched to words, set location_quality = page_only: open the page, show the quote, attempt a text-layer search and say "Exact location unavailable". Never draw a guessed rectangle. Quote verification and highlight quality are separate flags.

# 13. AI extraction and structured schemas

## Term schemas

A value is **stated**, **unstated** (the document is silent) or **unclear** (it says something ambiguous). Missing is never read as granted or unlimited.

```python
class Dim(BaseModel):                       # base for every dimension
    state: Literal["stated", "unstated", "unclear"]
    note: str | None = None                 # value allowed only if stated
 
class UsageTypes(Dim):  values: list[Literal["organic","paid","whitelisted"]] = []
class Channels(Dim):    values: list[Channel | Literal["all"]] = []
class Territory(Dim):
    mode: Literal["include","worldwide_except"] | None = None
    codes: list[str] = []                   # ISO 3166-1 alpha-2
class StartSpec(BaseModel):
    kind: Literal["fixed","anchor","unstated","unclear"]
    on_date: date | None = None
    anchor: Anchor | None = None            # signature, delivery,
    months: int = 0; days: int = 0          # first_publication, campaign_end
class EndSpec(BaseModel):
    kind: Literal["fixed","duration","perpetual","unstated","unclear"]
    on_date: date | None = None
    anchor: Anchor | Literal["licence_start"] | None = None
    months: int = 0; days: int = 0
class Scope(BaseModel): usage_types: UsageTypes; channels: Channels
 
class UsageTerm(BaseModel):
    category: Literal["usage"]
    effect: Literal["grant","prohibition"]
    scope: Scope; territory: Territory; start: StartSpec; end: EndSpec
    preconditions: list[Precondition] = []  # payment or other; blocks until met
    obligations: list[str] = []             # attribution etc.; shown, not blocking
class EditingTerm(BaseModel):
    category: Literal["editing"]
    effect: Literal["allow","prohibit"]
    edits: EditTypes; scope: Scope          # follows the licence dates
class ApprovalTerm(BaseModel):
    category: Literal["approval"]
    scope: Scope; approver: Text; method: Text
class ExclusivityTerm(BaseModel):
    category: Literal["exclusivity"]
    restricted_party: Literal["creator","brand","unclear"]
    competitor_categories: Text; territory: Territory
    start: StartSpec; end: EndSpec
class OwnershipTerm(BaseModel):
    category: Literal["ownership"]
    kind: Literal["creator_retains","assigned_to_brand","joint","unclear"]
    details: Text
class ExtensionOptionTerm(BaseModel):
    category: Literal["extension_option"]
    holder: Text; extension: Text; notice: Text; fee: Text   # grants nothing
class TerminationTerm(BaseModel):
    category: Literal["termination"]
    triggers: Text; notice: Text; post_termination: Text
 
Term = Annotated[Union[UsageTerm, EditingTerm, ApprovalTerm, ExclusivityTerm,
    OwnershipTerm, ExtensionOptionTerm, TerminationTerm],
    Field(discriminator="category")]
```

Text is a Dim with a string value. EditTypes is a Dim listing crop, caption, cutdown, audio or ai_modify. Precondition has a kind and description. Validators: stated dimensions need a value and others must have none; country codes must be valid; fixed dates need on_date; anchors need an anchor; a duration must be positive. Use on_date, not a field named date, which clashes with the type name in Pydantic.

## Shared envelope

The model returns only term content and evidence. The server owns everything else.

```python
class EvidenceRef(BaseModel):
    block_id: str
    quote: str = Field(min_length=1, max_length=600)
 
# DraftTerm (server): term_key, document_id, run_id, term: Term,
#   evidence: list[EvidenceRef], review_status, reviewed_by, flags
```

**LLM adapter:** provider support for discriminated unions can be limited, so the request schema uses one list per category (usage: list\[Extracted\[UsageTerm\]\] and so on), plus categories_not_found and parties. The adapter converts these into the internal union. Each extracted item requires at least one evidence reference.

## Providers and uncertain output

LLMProvider has three implementations: fixture, gemini and disabled. Model names are environment variables. Start with a Flash-Lite class model and compare one larger model. Google lists a [free tier](https://relishapp.com/articles/gemini-api-free-tier), but free-tier content may be used to improve its products and read by reviewers, so send only synthetic documents. Check quotas in AI Studio.

| **Situation** | **Behaviour** |
|----|----|
| Invalid schema | One repair attempt, then the job fails with manual entry offered |
| Quote not found | Flagged; publication blocked until evidence is fixed |
| Vague or silent wording | unclear or unstated |
| Two different values for the same scope | Flagged as possible contradiction; reviewer must classify |
| Missed clause | Sweep plus mandatory category checklist |
| Rate limit or outage | Retry with backoff |

No model confidence score approves anything. Contract text is untrusted: delimit it, give the model no tools, accept only schema output and keep the human gate.

# 14. Retrieval and RAG (future, M9)

Clause search helps a person find wording such as music or takedown clauses. Use PostgreSQL full text first, then add pgvector and reciprocal rank fusion only if the measured recall improves. Filter by organisation and latest document version. An answer mode, if added, must cite block IDs or say nothing was found. Retrieval never creates terms or affects a decision. MVP extraction reads the whole document and needs no RAG.

# 15. Deterministic rights-validation engine

## Contract

```python
evaluate(request: UsageRequest, context: EvaluationContext) -> Decision
```

UsageRequest: advertiser brand (defaults to the campaign's brand), one usage type, one channel, territory codes or WORLDWIDE, inclusive start and end dates, requested edits. EvaluationContext: every linked agreement with its latest rights version, unreviewed-document flag, anchor dates and approval records. The engine reads no clock or database, so equal inputs give equal results.

## Step 1: gates

Any gate returns REQUIRES_REVIEW without a coverage result.

| **Reason code** | **Gate** |
|----|----|
| NO_LINKED_AGREEMENT | The asset has no agreement |
| NO_PUBLISHED_RIGHTS | A linked agreement has no rights version |
| UNREVIEWED_DOCUMENT | A linked agreement has a document not included in its latest version |
| CATEGORY_UNCLEAR | usage, approval or termination is unclear; or editing is unclear and edits are requested (exclusivity and extension options never gate) |

## Step 2: resolve term windows

- Dates are inclusive calendar dates in the agreement's timezone.

- Anchored start = anchor date plus months (clamped to month end), then days.

- Duration end: let t = anchor + months (clamped). The end is t if clamping occurred, otherwise t − 1 day; then add days. With zero months, end = anchor + days − 1.

- Examples: 15 Jan 2027 + 12 months ends 14 Jan 2028; 31 Jan 2027 + 1 month ends 28 Feb 2027; 28 Feb 2027 + 1 month ends 27 Mar 2027.

- A missing anchor makes the window unresolved (ANCHOR_DATE_MISSING). Unstated or unclear dates are unresolved, never perpetual.

- terminated_effective_on is the first day without rights and truncates grants. Prohibitions are not removed by termination.

- replaces truncates the old term from effective_from (default: the new term's start). If that date is unresolved, both terms are uncertain.

These duration rules are a product convention, shown to the reviewer, who can enter a fixed date instead.

## Step 3: atomise

1.  Collect cut points: request start; the day after request end; and each relevant term start, day after end, replacement date, termination date and approval validity boundary.

2.  Keep those inside the request, deduplicate and sort.

3.  Adjacent cut points form date segments in which nothing changes.

4.  A **usage atom** is one territory in one segment. Each requested edit is one separate **edit check**.

## Step 4: match terms

A term **cannot match** an atom if any stated dimension excludes it (usage type, channel, territory or a resolved window). Otherwise, if every dimension is stated and resolved, it is a **clear match**; if not, it is a **possible match**.

- Organic never implies paid; paid never implies whitelisted. Channel groups expand only through a versioned table.

- Grants count only from agreements whose brand equals the advertiser brand. Prohibitions count from every linked agreement.

- Regions expand through a versioned table; worldwide_except subtracts exclusions.

- exception_to (same agreement, opposite effects): where the exception clearly matches, the other term is ignored. Where the exception only possibly matches, both remain and the exception is uncertain.

## Step 5: state per usage atom, first rule that applies

| **Order** | **Condition** | **State** | **Reason code** |
|----|----|----|----|
| 1 | A contradicts pair disagrees here (exactly one can match, or either is only a possible match) | CONFLICT | CONFLICTING_TERMS |
| 2 | Clear grant and clear prohibition | CONFLICT | CONFLICTING_TERMS |
| 3 | Clear prohibition and a possible grant | CONFLICT | CONFLICTING_TERMS |
| 4 | Clear prohibition | DENY | EXPLICIT_PROHIBITION |
| 5 | Clear grant and a possible prohibition or possible approval term | UNKNOWN | UNCLEAR_TERM |
| 6 | Clear grant, but no clear grant has all preconditions met, or a matching approval is not recorded | CONDITIONAL | PRECONDITION_UNMET |
| 7 | Clear grant | ALLOW |  |
| 8 | Possible grant or prohibition | UNKNOWN | UNCLEAR_TERM or ANCHOR_DATE_MISSING |
| 9 | Ownership assigned to the brand, joint or unclear (term or category), with no grant | UNKNOWN | OWNERSHIP_REVIEW |
| 10 | A grant matches all but has ended or was terminated before this segment | EXPIRED | LICENCE_ENDED or AGREEMENT_TERMINATED |
| 11 | Nothing applies | NONE | see below |

For NONE, filter grants in order and report the first filter that leaves nothing: BRAND_NOT_LICENSED, USAGE_TYPE_NOT_GRANTED, CHANNEL_NOT_GRANTED, TERRITORY_NOT_GRANTED, NOT_YET_ACTIVE, otherwise NO_GRANT_FOR_DATES.

**Edit checks** use the same order on editing terms matching usage type and channel (contradiction, conflict, deny, unknown, allow); with no term the state is NONE (EDIT_NOT_GRANTED), or UNKNOWN under rule 9.

## Step 6: aggregate, first match wins

1.  Any DENY → **NOT_PERMITTED**

2.  Any CONFLICT, UNKNOWN or CONDITIONAL → **REQUIRES_REVIEW**

3.  Any NONE → **NOT_PERMITTED**

4.  Any EXPIRED → **EXPIRED**

5.  All ALLOW → **PERMITTED_UNDER_RECORDED_TERMS**

## Conflict and overlap rules

- Overlapping or adjacent grants union. A one-day gap stays a gap.

- Grants are never merged to satisfy each other's preconditions: at least one grant covering the atom must be satisfied on its own.

- Precedence comes only from reviewer-recorded relations, never upload order, recency or specificity.

- Different end dates for the same scope could be two grants or a contradiction. Draft validation flags them, and publication requires the reviewer to mark them independent or contradicts.

- Relations stay within one agreement; cycles are rejected. Across agreements, a clear grant against a clear prohibition is always CONFLICT.

## Partial coverage

Coverage is reported per territory and date segment, but the outcome covers the whole request. There is no "partly permitted". The UI may show covered_until, the end of the unbroken ALLOW run from the start date, and offer a narrower request as a new check.

Example: 1–31 March in IN and AE, with a grant for IN ending 15 March. Segments are 1–15 and 16–31. IN is ALLOW then EXPIRED; AE is NONE in both. Outcome: NOT_PERMITTED. Without AE the outcome is EXPIRED, covered until 15 March.

## Explanation and snapshot

Store the request, outcome, reason codes, atom trace, terms and evidence used, rights version IDs, anchors, approvals, input hash and engine_version. Explanations are templates from reason codes, not LLM prose. Required actions include request extension, obtain approval, record anchor date, review document and resolve conflict. Whitelisted use also shows "confirm platform authorisation"; platform permission does not extend contractual rights and is not tracked in the MVP.

# 16. Human review, approval and exceptions

- **Publication requires:** every draft term confirmed, edited or rejected; every category answered; present categories having terms and absent ones having none; verified quotes on every term; all flagged possible contradictions classified.

- A reviewer expresses doubt by setting specific dimensions to unclear, or the category to unclear. There is no vague "unsure" flag.

- Publishing is one transaction that writes a complete effective term set (carried-forward and new), relations, evidence and audit.

- row_version prevents reviewers overwriting each other. One reviewer may publish; a two-person rule is future work.

- **Approvals:** recorded per asset and term, with proof and validity dates. They apply only while the term's payload_hash is unchanged. Revocation appends a row.

- **Exceptions:** resolving a review item records approved_to_proceed, declined or obtain_permission with a reason. It never changes the engine outcome, and the UI shows both.

- Extension options grant nothing until an extension document is reviewed and published.

# 17. Background jobs, retries and idempotency

One worker thread runs inside the single API process. WORKER_MODE=external can later run the same code separately.

```sql
-- inside licentra_dispatch's claim function
SELECT id FROM jobs
WHERE (status = 'queued' AND run_after <= now())
   OR (status = 'running' AND locked_until < now())
ORDER BY run_after
FOR UPDATE SKIP LOCKED LIMIT 1;
```

- Claiming sets running, a new lease_token, a 2-minute lease and increments attempts, then commits. A heartbeat extends the lease every 30 seconds.

- Completion and stage writes require the current lease token, so a stale worker cannot commit.

- Delivery is at least once. Unique extraction runs, upserted blocks and notification dedupe keys make handlers idempotent.

- At most 4 attempts with exponential backoff and jitter. Permanent errors fail immediately. An expired lease at the limit becomes failed.

- A partial unique index on (org_id, dedupe_key) for queued and running jobs prevents duplicates.

- The API exposes status, stage, attempts, next run and error code; logs carry job ID.

- The worker wakes on enqueue and startup, then sleeps until the next due job, so an idle app lets the database suspend.

- Upload and check requests accept Idempotency-Key; reuse with a different body returns 409.

**Maintenance:** a daily GitHub Actions call through the proxy, with a secret, creates expiry alerts, recovers stuck jobs and purges expired sandboxes. Use long timeouts for cold starts. Scheduled workflows can be delayed or disabled, so expiry is also computed on read.

**Separate the worker only when measured:** for example queue wait p95 above 60 seconds, or check latency missing its target while jobs run.

# 18. API endpoint specification

Prefix /api/v1. Organisation from session. Cursor pagination. Errors as application/problem+json with a stable code. Another tenant's ID returns 404.

| **Method and path** | **Purpose** |
|----|----|
| POST /auth/register, /auth/login, /auth/logout | Accounts (register disabled in demo profile) |
| GET /auth/me, POST /auth/switch-org | Current context and capabilities |
| GET, POST, PATCH /members, POST /invites, POST /invites/accept | Membership |
| POST /demo/sessions | New sandbox |
| POST /demo/sample-documents/{key}/ingest | Run a bundled sample with fixture results |
| GET, POST, GET/{id}, PATCH/{id} on /brands, /creators, /campaigns | Catalog |
| GET, POST /agreements, GET /agreements/{id} | Agreements |
| POST /agreements/{id}/documents | Upload, 202 with job ID |
| GET /documents/{id}, /file, /pages, /blocks under it | Status, source, geometry |
| POST /documents/{id}/extract | Start or retry |
| GET /jobs/{id} | Observable job state |
| GET, POST /agreements/{id}/draft-terms, PATCH /draft-terms/{id} | Review |
| GET, POST /agreements/{id}/relations, DELETE /relations/{id} | Draft relations |
| PUT /agreements/{id}/categories/{category} | Checklist |
| POST /agreements/{id}/publish | New version, including any termination date |
| GET /rights, GET /agreements/{id}/versions | Inventory and history |
| GET, POST /assets, GET, PATCH /assets/{id} | Assets and anchor dates |
| PUT, DELETE /assets/{id}/agreements/{agreement_id} | Linking |
| GET, POST /assets/{id}/approvals | Approval and revocation records |
| POST, GET /assets/{id}/checks, GET /checks/{id} | Checks |
| GET /reviews, PATCH /reviews/{id}, POST /reviews/{id}/resolve | Exceptions |
| GET, POST /tasks, PATCH /tasks/{id} | Tasks |
| GET /notifications, POST /notifications/{id}/read, GET /audit | Activity |
| GET /search/clauses | M9 |
| GET /healthz, GET /readyz, POST /internal/maintenance | Operations; healthz touches no database |

```text
POST /api/v1/assets/{id}/checks
{"usage_type":"paid","channel":"instagram","territories":["IN","AE"],
 "start":"2027-03-01","end":"2027-03-31","edits":["cutdown"]}
 
201
{"outcome":"NOT_PERMITTED",
 "reason_codes":["TERRITORY_NOT_GRANTED"],
 "coverage":[
  {"territory":"IN","from":"2027-03-01","to":"2027-03-31","state":"ALLOW"},
  {"territory":"AE","from":"2027-03-01","to":"2027-03-31","state":"NONE"}],
 "edit_checks":[{"edit":"cutdown","state":"ALLOW"}],
 "evidence":[{"document_id":"...","page":3,"clause":"5.2","quote":"...",
   "location_quality":"exact",
   "regions":[{"page":3,"rects":[{"x0":0.11,"y0":0.42,"x1":0.88,"y1":0.44}]}]}],
 "required_actions":["REQUEST_EXTENSION"],"engine_version":"2.0.0"}
```

# 19. Testing strategy and AI evaluation

| **Layer** | **Coverage** |
|----|----|
| Engine unit | Table-driven cases below, no database or AI |
| Engine property | Hypothesis, invariants below |
| Integration | Real PostgreSQL: migrations, constraints, publish transaction, jobs, idempotency |
| Security | Section 11 isolation tests, role matrix, bad uploads, limits, demo restrictions |
| Geometry | Fixtures at 0, 90, 180, 270, offset crop box, multi-line quote, round-trip conversion |
| Storage | Local adapter and mocked S3 |
| End to end | Playwright with fixture provider: ingest → review → publish → check → highlight |

## Table-driven engine cases

Each row states inputs, expected outcome, atom states and reason codes. Include at least:

| **Group** | **Cases** |
|----|----|
| Territory | full; one missing; worldwide with exclusion; unstated; region expansion |
| Dates | exact boundaries; ends mid-request; starts mid-request; one-day gap; adjacent grants; leap year and month ends; termination; missing anchor |
| Overlap | two grants; grant plus prohibition; exception; uncertain exception; replacement mid-request; contradiction; cross-agreement conflict |
| Uncertainty | unstated and unclear for each dimension; unclear category; ownership review |
| Conditions | approval missing, valid, expiring mid-request, revoked; one of two grants satisfied |
| Edits and brand | allowed, prohibited, silent; wrong brand; other-brand prohibition |

## Property tests

- Reordering agreements, terms or relations never changes the result.

- Equal inputs give an equal serialised decision.

- With no relations, adding a prohibition or an uncertain term never turns a non-permitted result into permitted.

- With no relations, removing a grant never creates a permission.

- With relations included, a permitted result has no atom lacking a clear grant.

- A request is permitted if and only if every single-territory, sub-range split of it is permitted.

- Atoms partition the request with no gap or overlap.

- Coordinate rotation four times by 90 degrees returns the original rectangle within tolerance.

CI runs lint, types, tests and build and never calls a live model.

## AI evaluation

40 synthetic agreements (30 generated from ground-truth specs, 10 hand-written hard cases), split 20 development and 20 held out, plus about 150 hand-verified decision scenarios. Have someone else write some hard cases. Report as synthetic-data results.

| **Metric** | **Target (not yet measured)** |
|----|----|
| Term detection recall | at least 0.90 |
| Precision and recall per category and field | at least 0.90 |
| False permission with reviewed terms | 0 |
| False permission from raw extraction | reported separately |
| Quote verification rate | at least 0.95 |
| Citation points to correct clause | at least 0.90 |
| Ambiguous or silent values marked unclear or unstated | at least 0.80 |
| Exact highlight rate on digital PDFs | at least 0.95 |

Also record latency, tokens and cost per document, model and prompt version. Commit reports.

# 20. Synthetic data and demo scenarios

One fictional agency, three brands, six creators, four campaigns, eight agreements and 20 assets with original placeholder media. Seed contracts express licence periods relative to anchor events (for example, "12 months from first publication"). The seed sets anchor dates relative to sandbox creation, so the bundled PDFs, their recorded extractions and the scenarios never go stale. Scenario requests are computed from the same anchors, and a test runs them all under several simulated creation dates. Every PDF says "Synthetic, not a real contract".

| **\#** | **Scenario** | **Expected** |
|----|----|----|
| 1 | Paid Instagram, India, inside term | Permitted under recorded terms |
| 2 | India plus UAE | Not permitted: UAE not granted |
| 3 | Dates run past the end | Expired, with covered-until date |
| 4 | Scenario 3 after publishing an extension | Permitted |
| 5 | Whitelisted use, only paid granted | Not permitted |
| 6 | "Digital promotional use", paid request | Requires review |
| 7 | Starts at first publication, date missing | Requires review |
| 8 | AI modification expressly prohibited | Not permitted |
| 9 | Written approval needed, none recorded | Requires review |
| 10 | Amendment uploaded but unreviewed | Requires review |
| 11 | Two clauses give different durations | Requires review in the disputed period |
| 12 | Scenario 9 after recording approval | Permitted |

**Three-minute recruiter path:** Try demo → open a video → run scenario 2 → open the highlighted clause → review the bundled extension → publish → re-run scenario 3.

## Demo isolation and cleanup

Each visitor gets a new organisation with its own rows; read-only seed PDFs are shared. Server rules disable arbitrary uploads and live AI. Sessions stop working at 24 hours. Expired sandboxes are purged daily and opportunistically when a new one is created. At 100 active sandboxes, creation returns a clear "try later" response.

# 21. Deployment architecture

| **Profile** | **AI** | **Uploads** | **Registration** | **Files** |
|----|----|----|----|----|
| local | fixture, gemini or disabled | on | on | local disk |
| demo (public) | fixture only | off | off | bundled seed files |
| full (private) | gemini or disabled | on | invite or on | private R2 bucket |

The demo profile refuses to start with a model API key or uploads enabled. The demo therefore needs no R2 account.

| **Part** | **Service** | **Allowance and catch** |
|----|----|----|
| Frontend and proxy | Cloudflare Pages with a Function | Page loads while the API wakes |
| API and worker | Render free web service | 512 MB, 0.1 CPU; [sleeps after 15 idle minutes and takes about a minute to wake](https://render.com/articles/do-render-apps-sleep-or-have-cold-starts); local changes are lost |
| Database | Neon free | [1 GB and 100 CU-hours per project monthly](https://neon.com/faqs/free-plan-limits-and-quotas); suspends when idle |
| Files (full only) | Cloudflare R2 | [10 GB-month free](https://cloudflare.com/product/r2); payment method may be requested; overage billed |
| CI and cron | GitHub Actions | Allowance depends on repository type |

Show "Waking the demo server, about a minute" with retry. Do not rely on keep-alive pings. CI runs migrations with the owner URL before deploying. Restarts can interrupt jobs; leases recover them. Recheck limits before launch.

# 22. Performance, cost and laptop resources

- Local stack: PostgreSQL in Docker, API, Vite and a browser. A 16 GB laptop should handle this comfortably; no GPU, Redis or local model.

- Index (org_id, foreign key), terms(rights_version_id), jobs(status, run_after).

- Cache extraction by document hash, provider, model, prompt and schema version; develop against fixtures.

- Cap territories at the ISO list and date spans at 10 years.

- One job at a time in 512 MB; measure memory on a 40-page file in M6.

**Cost:** the demo can run at no charge within current allowances. Optional paid items: always-on API instance, paid model tier (higher limits and no product-improvement use) and a custom domain.

# 23. Milestones and acceptance criteria

Estimate for one student at 12–15 hours a week with a coding agent: M0–M7 in 16–20 weeks. This is a planning assumption. M5 is the first version worth showing. A milestone is done only when every criterion has recorded evidence.

## M0 Skeleton (about 1 week)

| **ID** | **Acceptance criterion** |
|----|----|
| M0-1 | A fresh clone starts with the documented commands |
| M0-2 | CI runs lint, types, tests and build, all green |
| M0-3 | Deployed page reaches /api/v1/healthz through the proxy and shows the wake notice during a cold start |
| M0-4 | The service refuses to start with a role that is superuser, has BYPASSRLS or owns tables |

## M1 Identity and tenancy (2–3 weeks)

| **ID** | **Acceptance criterion** |
|----|----|
| M1-1 | The permission function has allow and deny tests for every role-matrix row; each later route adds its own |
| M1-2 | A catalog test finds no org_id table without ENABLE, FORCE and a policy |
| M1-3 | All raw SQL and API isolation tests in section 11 pass as licentra_app |
| M1-4 | With pool size 1, no context survives commit, rollback or exception |

## M2 Catalog and assets (2 weeks)

| **ID** | **Acceptance criterion** |
|----|----|
| M2-1 | CRUD works by role, with anchor dates on assets |
| M2-2 | Cross-tenant links are rejected by the database |
| M2-3 | Sensitive changes create audit events that the app role cannot alter |

## M3 Term schemas and rules engine (2–3 weeks)

| **ID** | **Acceptance criterion** |
|----|----|
| M3-1 | Seven category schemas round-trip; invalid combinations are rejected, including a value on an unstated dimension |
| M3-2 | Every table-driven group in section 19 passes, asserting outcome, atom states and reason codes |
| M3-3 | Every property test passes with at least 500 generated examples each in CI |
| M3-4 | No case with a possible-only match, unresolved date or unmet condition returns permitted |
| M3-5 | 100% branch coverage; engine imports no database, web, network or clock code |

## M4 Documents, evidence and manual rights (3–4 weeks)

| **ID** | **Acceptance criterion** |
|----|----|
| M4-1 | Uploads over 10 MB or 40 pages, wrong types and encrypted files are rejected |
| M4-2 | Processing runs as a job with visible state; killing the process mid-job ends in one completed result |
| M4-3 | Geometry fixtures at all four rotations and an offset crop box highlight within 1% of page size |
| M4-4 | Missing or invalid rectangles show page and quote with "Exact location unavailable" |
| M4-5 | Manual term, relation and checklist entry works with AI disabled; publication rules are enforced |
| M4-6 | The app role cannot update or delete published rows |

## M5 Usage check and restricted deploy (2–3 weeks)

| **ID** | **Acceptance criterion** |
|----|----|
| M5-1 | Scenarios 1–12 produce their expected results through the UI |
| M5-2 | Partial coverage shows each territory and date segment and never a positive headline |
| M5-3 | Replaying a snapshot gives an identical decision; changed inputs mark it out of date |
| M5-4 | p95 check time under 500 ms locally at 100 terms and 50 territories |
| M5-5 | Deployed with the demo profile: registration, uploads and live AI are refused by the server |

## M6 AI extraction (2–3 weeks)

| **ID** | **Acceptance criterion** |
|----|----|
| M6-1 | Provider output maps to the discriminated union; invalid output fails safely |
| M6-2 | Unmatched quotes and unclassified contradictions block publication |
| M6-3 | Injected provider failures show correct attempts, backoff, error code and no duplicates; a stale lease cannot write |
| M6-4 | Held-out evaluation report committed with all section 19 metrics, whether or not targets are met |
| M6-5 | A 40-page digital PDF processes within 512 MB |

## M7 Operations and public demo (2–3 weeks)

| **ID** | **Acceptance criterion** |
|----|----|
| M7-1 | Running maintenance twice creates no duplicate alerts |
| M7-2 | Two concurrent sandboxes cannot see each other's data |
| M7-3 | Demo ingest uses fixtures; a test proves no outbound model call |
| M7-4 | Expired sandboxes are rejected at once and purged by maintenance; purge of a non-demo organisation fails |
| M7-5 | Sandbox, login and request limits return 429 |
| M7-6 | The recruiter path completes on the deployed site; README, diagram and short video exist |

## Future enhancements

**M8 OCR:** a 5-page scan processes within memory limits; OCR evidence uses the same coordinate convention; weak pages are flagged. **M9 Clause search:** recall@5 is measured against a full-text baseline; no other tenant's content is returned.

## Where each technical requirement is delivered

| **Requirement**            | **Sections** | **Criteria**       | **Tasks**     |
|----------------------------|--------------|--------------------|---------------|
| Discriminated term schemas | 10, 13       | M3-1, M6-1         | T09, T16, T21 |
| Deterministic validation   | 15, 19       | M3-2 to M3-5, M5-2 | T09–T11, T19  |
| Evidence coordinates       | 12, 18       | M4-3, M4-4         | T14, T15      |
| Tenant security            | 11           | M0-4, M1-2 to M1-4 | T02, T06      |
| Background processing      | 17           | M4-2, M6-3         | T13, T23      |
| Public demo                | 20, 21       | M5-5, M7-2 to M7-5 | T20, T26      |

# 24. Risks and decisions to validate

| **Risk** | **Mitigation or validation** |
|----|----|
| Contract semantics exceed the schema | Unclear states and review; ask someone with contract experience to check 5 cases |
| Conservative rules produce many reviews | Measure the share on the evaluation set; improve data entry, never loosen rules silently |
| Users read a result as legal advice | Exact outcome wording, visible evidence, disclaimer |
| Reviewers rubber-stamp AI output | Source beside each term; no "confirm all" |
| Missed clause | Checklist, sweep, recall metric |
| Highlight errors on unusual PDFs | Fixtures and page-only fallback |
| Scope too large | Hold the MVP line; drop polish before safety tests |
| Free tiers change | Storage and model adapters; fixture demo |
| Real confidential data reaches the demo | No uploads in the demo profile |
| Name conflicts | Check trademarks and domains for "Licentra" before public promotion |

# 25. Architectural decisions and rationale

| **Decision** | **Rationale** | **Trade-off accepted** |
|----|----|----|
| Modular monolith | One developer, one deployment | Parts cannot scale separately yet |
| Discriminated Pydantic terms, JSONB payload | Each category has its own shape | Weaker SQL constraints than per-category tables |
| Per-dimension stated, unstated, unclear | Makes uncertainty computable | More reviewer input |
| Pure engine, no clock | Replayable and testable | Context must be assembled explicitly |
| Uncertainty and conflict go to review | A false permission is the worst failure | More manual work |
| Precedence only by reviewer relations | Upload order is not legal precedence | Reviewer must record relations |
| One outcome for the whole request | "Partly permitted" invites misuse | User must run a narrower check |
| Forced RLS plus composite keys, no runtime bypass | Defence against application mistakes | More setup and definer functions |
| PostgreSQL jobs, embedded worker | No extra service or cost | Shares CPU with the API; sleeps with it |
| Canonical normalised coordinates | One conversion on each side | Backend adapter needs careful fixtures |
| Fixture-only public demo | No abuse, cost or quota risk | Visitors cannot try their own contract |
| RAG deferred | Short contracts can be read whole | Search arrives later |
| No agent frameworks | The workflow is fixed | Agent skills shown in a separate project |

# 26. Antigravity handoff

Start with **T01 only**. Do not ask Antigravity to build the application, a whole milestone or several tasks at once.

## Before the first prompt

1.  Install Git, Python 3.12, uv, Node LTS and Docker.

2.  Create an empty repository. Save this document as docs/blueprint.md (pandoc Licentra_Blueprint.docx -t gfm -o docs/blueprint.md, or export it as Markdown from your editor) and skim the tables after conversion.

3.  Create AGENTS.md below at the repository root. [Antigravity reads it as project rules](https://docs.coingecko.com/docs/ai-agent-hub/antigravity); confirm your installed version loads it.

## Repository structure

```text
licentra/
  AGENTS.md  README.md  docker-compose.yml  .env.example
  docs/      blueprint.md, progress.md, decisions/
  api/       pyproject.toml, uv.lock, Dockerfile, app/, alembic/, tests/
  web/       package.json, src/, functions/api/[[path]].ts, e2e/
  data/      seed specs, synthetic PDFs, extraction fixtures
  evals/     datasets/{dev,heldout}, run.py, reports/
  scripts/   bootstrap_roles.sql
  .github/workflows/  ci.yml, maintenance.yml
```

## Local setup (must work after M0)

```bash
cp .env.example .env
docker compose up -d db          # image pgvector/pgvector:pg17; runs role bootstrap
cd api && uv sync
uv run alembic upgrade head      # uses the owner URL
uv run python -m app.seed
uv run uvicorn app.main:app --reload
# second terminal
cd web && npm ci && npm run dev
```

## Environment variables

| **Variable** | **Purpose** |
|----|----|
| DEPLOYMENT_PROFILE | local, demo or full |
| APP_ORIGIN, SECRET_KEY | Allowed origin and CSRF signing |
| DATABASE_URL | licentra_app only |
| MIGRATION_DATABASE_URL | Owner; developer machine and CI only |
| TEST_DATABASE_URL, TEST_ADMIN_DATABASE_URL | App-role tests and test setup |
| STORAGE_BACKEND, STORAGE_LOCAL_PATH | local or s3 |
| S3_ENDPOINT, S3_BUCKET, S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY | Full mode |
| AI_PROVIDER, GEMINI_API_KEY, LLM_MODEL | fixture, gemini or disabled |
| REGISTRATION_ENABLED, UPLOADS_ENABLED, DEMO_ENABLED | Must agree with the profile |
| WORKER_MODE | embedded, external or off |
| MAX_UPLOAD_MB, MAX_PAGES, AI_DAILY_PAGE_LIMIT | Limits |
| PROXY_SHARED_SECRET, MAINTENANCE_SECRET | Set on the service and on the proxy or cron |
| API_UPSTREAM_URL | Cloudflare proxy target |

## Migrations

scripts/bootstrap_roles.sql creates the roles. One reviewed Alembic revision per schema change, including its RLS policies and grants. Never edit an applied migration. CI upgrades an empty database. A migration that changes tenant data must account for forced RLS explicitly.

## AGENTS.md

```markdown
# Licentra project rules
Spec: docs/blueprint.md (single source of truth). Progress: docs/progress.md.
 
## Before changing anything
- Read the spec sections and acceptance criteria named in the task, and progress.md.
- Inspect existing code, tests, migrations and git status. Reuse what exists.
- Reply with a plan: files, migrations, tests, open questions. Wait for approval.
 
## While changing
- One task only. Keep the diff small (aim under 400 lines, excluding generated files).
- No unrelated refactors, upgrades or new dependencies without approval.
- Never weaken, skip or delete a test to make it pass.
- No destructive commands, pushes or edits to applied migrations without approval.
- No secrets or real personal or contract data in the repo or logs.
 
## Invariants
- rights_engine is pure: no database, network, clock or LLM.
- Only published, human-confirmed terms affect decisions.
- Uncertain or conflicting information never yields a permitted result.
- Runtime database role never bypasses RLS. Tenant context is transaction-local.
- AI output is untrusted and schema-validated.
- If the spec is ambiguous or wrong, stop and ask. Do not invent behaviour.
 
## After changing
- Run ruff, mypy, pytest, and web lint, typecheck, test, build.
- Report commands, pass and fail counts, what was not run and why, and files changed.
- Show evidence for each acceptance criterion addressed. Update progress.md. Stop.
```

## Task sequence

Run one task per conversation. Review the diff, run the tests yourself, commit, then continue. Criteria are those in section 23.

| **Task** | **Scope** | **Criteria** |
|----|----|----|
| T01 | Repository, tooling, AGENTS.md, CI | M0-1, M0-2 |
| T02 | Database, role bootstrap, config, startup role check, health | M0-4 |
| T03 | Deploy skeleton with proxy and wake notice | M0-3 |
| T04 | Users, sessions, CSRF, login limit | part of M1-1 |
| T05 | Organisations, memberships, invites, permissions | M1-1 |
| T06 | Tenant context, forced RLS, definer functions, isolation tests | M1-2 to M1-4 |
| T07 | Brands, creators, campaigns, agreement records, audit | M2-2, M2-3 |
| T08 | Assets, anchor dates, asset-to-agreement linking | M2-1, M2-2 |
| T09 | Term schemas, territory and date functions | M3-1 |
| T10 | Matching, atomisation, states, aggregation | M3-4, M3-5 |
| T11 | Table-driven and property suites | M3-2, M3-3 |
| T12 | Documents, storage adapters, secure upload | M4-1 |
| T13 | Job table, claim function, embedded worker, status | M4-2 |
| T14 | Text extraction, blocks, page geometry, fixtures | M4-3 |
| T15 | PDF viewer, highlights, fallback, manual evidence | M4-3, M4-4 |
| T16 | Draft terms, relations, category checklist | M4-5 |
| T17 | Publication, versions, immutability | M4-5, M4-6 |
| T18 | Evaluation context, check API, snapshots, review items | M5-3, M5-4 |
| T19 | Check UI, coverage matrix, approval records, resolutions, scenarios | M5-1, M5-2 |
| T20 | Demo-profile deployment with one seeded account | M5-5 |
| T21 | LLM request schema, adapter, fixture provider | M6-1 |
| T22 | Gemini provider, grounding, sweep, contradiction flags | M6-2, M6-5 |
| T23 | Retry, lease and idempotency hardening with fault injection | M6-3 |
| T24 | Evaluation dataset and report | M6-4 |
| T25 | Alerts, tasks, maintenance workflow | M7-1 |
| T26 | Sandboxes, sample ingest, limits, purge | M7-2 to M7-5 |
| T27 | Seed polish, README, final deploy | M7-6 |
| F1, F2 | OCR; clause search (after MVP) | M8, M9 |

M3 builds schemas and engine before the screens that depend on them. The job worker (T13) exists before document processing (T14).

## First prompt

```text
Implement only task T01 from docs/blueprint.md (sections 7, 9 and 26).
First inspect the repository and give me your plan. Do not edit until I approve.
Acceptance criteria: M0-1, M0-2.
Out of scope: database models, authentication, any product feature.
When done, run all checks, report results, update docs/progress.md and stop.
```

For later tasks, change the task number, sections, criteria and exclusions. After each milestone, ask for evidence against every criterion, then verify the isolation and engine tests yourself. You should be able to explain both in an interview.

## After M7

Stop expanding the flagship. Build agent, LangGraph and MCP work and classical ML as separate portfolio projects.
