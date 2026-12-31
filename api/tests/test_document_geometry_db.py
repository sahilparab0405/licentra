"""Real PostgreSQL 17 integration & tenant-security tests for T14 (pages, blocks, worker)."""

import hashlib
import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from psycopg.errors import (
    CheckViolation,
    ForeignKeyViolation,
    InsufficientPrivilege,
    UniqueViolation,
)
from sqlalchemy import (
    Engine,
    QueuePool,
    create_engine,
    delete,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError, ProgrammingError

from app.core.config import Settings
from app.core.db import create_db_engine, verify_runtime_role
from app.core.errors import ProblemError
from app.core.tenancy import tenant_begin, tenant_connect
from app.jobs import queue
from app.jobs.models import Job
from app.jobs.schemas import JobStage, JobStatus, LeaseLostError
from app.jobs.worker import EmbeddedJobWorker, JobContext
from app.modules.agreements import service as agreements_service
from app.modules.agreements.geometry import PdfGeometryError
from app.modules.agreements.models import Agreement, Document, DocumentPage, TextBlock
from app.modules.agreements.pdf_validate import ValidatedPdf
from app.modules.agreements.processor import (
    PROCESS_DOCUMENT_JOB_TYPE,
    build_process_document_handler,
)
from app.modules.agreements.schemas import (
    AgreementCreateRequest,
    AgreementStatus,
    DocumentKind,
    DocumentProcessingStatus,
)
from app.modules.catalog import service as catalog_service
from app.modules.catalog.models import Brand, Campaign, Creator
from app.modules.catalog.schemas import (
    BrandCreateRequest,
    CampaignCreateRequest,
    CreatorCreateRequest,
)
from app.modules.identity import service as identity_service
from app.modules.identity.models import Organization, User
from app.storage.local import LocalStorageAdapter
from tests.pdf_fixtures import (
    PlacedText,
    expected_word_rect_canonical,
    make_clauses_fixture_pdf,
    make_geometry_fixture_pdf,
    make_low_text_pdf,
    make_malformed_pdf,
)

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-test-proxy-shared-secret"
_SECRET_KEY = "pg-test-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"

_PAGES_APP_PRIVS = (True, True, True, False, False, False, False)
_BLOCKS_APP_PRIVS = (True, True, True, True, False, False, False)


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run T14 PostgreSQL tests.")
    return url


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_ADMIN_DATABASE_URL must be set for catalog/FK/cleanup assertions.")
    return url


def _make_settings() -> Settings:
    return Settings(
        database_url=_app_url(),  # type: ignore[arg-type]
        deployment_profile="full",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
        proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )


def _wrap_pdf(data: bytes, *, page_count: int = 1) -> ValidatedPdf:
    return ValidatedPdf(
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
        page_count=page_count,
    )


def _cleanup_admin(*, org_ids: list[uuid.UUID], user_ids: list[uuid.UUID]) -> None:
    admin_engine = create_db_engine(_admin_url())
    try:
        with admin_engine.begin() as conn:
            if org_ids:
                for model in (
                    TextBlock,
                    DocumentPage,
                    Job,
                    Document,
                    Agreement,
                    Campaign,
                    Creator,
                    Brand,
                ):
                    conn.execute(delete(model).where(model.org_id.in_(org_ids)))
                conn.execute(delete(Organization).where(Organization.id.in_(org_ids)))
            if user_ids:
                conn.execute(delete(User).where(User.id.in_(user_ids)))
    finally:
        admin_engine.dispose()


def _register_owner(
    engine: Engine,
    settings: Settings,
    label: str,
) -> tuple[uuid.UUID, uuid.UUID, identity_service.ActiveOrgContext]:
    issued = identity_service.register_user(
        engine,
        settings,
        email=f"t14.{label}.{uuid.uuid4().hex[:10]}@example.com",
        display_name=f"T14 {label}",
        password=_PW,
    )
    assert issued.body.active_org_id is not None
    sess = identity_service.get_authenticated_session(engine, settings, issued.raw_session_token)
    ctx = identity_service.resolve_active_org_context(engine, sess)
    return issued.body.active_org_id, issued.body.user.id, ctx


def _seed_agreement(
    engine: Engine,
    ctx: identity_service.ActiveOrgContext,
    *,
    label: str,
) -> uuid.UUID:
    brand = catalog_service.create_brand(engine, ctx, BrandCreateRequest(name=f"Brand {label}"))
    creator = catalog_service.create_creator(
        engine, ctx, CreatorCreateRequest(name=f"Creator {label}")
    )
    campaign = catalog_service.create_campaign(
        engine, ctx, CampaignCreateRequest(brand_id=brand.id, name=f"Campaign {label}")
    )
    agreement = agreements_service.create_agreement(
        engine,
        ctx,
        AgreementCreateRequest(
            brand_id=brand.id,
            creator_id=creator.id,
            campaign_id=campaign.id,
            title=f"Agreement {label}",
            status=AgreementStatus.ACTIVE,
        ),
    )
    return agreement.id


def _assert_pg_constraint(
    exc_info: pytest.ExceptionInfo[IntegrityError],
    expected_type: type[BaseException],
    constraint: str,
) -> None:
    orig = exc_info.value.orig
    assert isinstance(orig, expected_type), f"Expected {expected_type.__name__}, got {orig!r}"
    diag = getattr(orig, "diag", None)
    assert getattr(diag, "constraint_name", None) == constraint


def _make_worker(app_engine: Engine, storage: LocalStorageAdapter) -> EmbeddedJobWorker:
    return EmbeddedJobWorker(
        app_engine,
        {PROCESS_DOCUMENT_JOB_TYPE: build_process_document_handler(storage)},
        worker_mode="embedded",
    )


def test_t14_catalog_owners_privileges_constraints_and_forced_rls(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        verify_runtime_role(app_engine)
        with admin_engine.connect() as conn:
            for tbl, expected_privs in (
                ("document_pages", _PAGES_APP_PRIVS),
                ("text_blocks", _BLOCKS_APP_PRIVS),
            ):
                owner = conn.execute(
                    text(
                        "SELECT tableowner FROM pg_tables "
                        "WHERE schemaname = 'public' AND tablename = :tbl"
                    ),
                    {"tbl": tbl},
                ).scalar_one()
                assert str(owner) == "licentra_owner"

                seqs = (
                    conn.execute(
                        text(
                            "SELECT seq.relname FROM pg_class seq "
                            "JOIN pg_namespace seq_ns ON seq_ns.oid = seq.relnamespace "
                            "JOIN pg_depend dep ON dep.objid = seq.oid "
                            "JOIN pg_class tbl ON tbl.oid = dep.refobjid "
                            "JOIN pg_namespace tbl_ns ON tbl_ns.oid = tbl.relnamespace "
                            "WHERE seq.relkind = 'S' AND seq_ns.nspname = 'public' "
                            "AND dep.classid = 'pg_class'::regclass "
                            "AND dep.refclassid = 'pg_class'::regclass "
                            "AND dep.deptype IN ('a', 'i') "
                            "AND tbl_ns.nspname = 'public' AND tbl.relname = :tbl"
                        ),
                        {"tbl": tbl},
                    )
                    .scalars()
                    .all()
                )
                assert seqs == []

                privs = conn.execute(
                    text(
                        "SELECT "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'SELECT'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'INSERT'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'UPDATE'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'DELETE'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'TRUNCATE'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'REFERENCES'), "
                        "has_table_privilege('licentra_app', 'public.' || :tbl, 'TRIGGER')"
                    ),
                    {"tbl": tbl},
                ).one()
                assert tuple(privs) == expected_privs

                for role_name in ("licentra_dispatch", "licentra_purge"):
                    has_any = conn.execute(
                        text(
                            "SELECT "
                            "has_table_privilege(:r, 'public.' || :tbl, 'SELECT') OR "
                            "has_table_privilege(:r, 'public.' || :tbl, 'INSERT') OR "
                            "has_table_privilege(:r, 'public.' || :tbl, 'UPDATE') OR "
                            "has_table_privilege(:r, 'public.' || :tbl, 'DELETE')"
                        ),
                        {"r": role_name, "tbl": tbl},
                    ).scalar_one()
                    assert has_any is False

                public_privs = conn.execute(
                    text(
                        "SELECT acl.privilege_type "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "CROSS JOIN LATERAL aclexplode("
                        "COALESCE(c.relacl, acldefault('r', c.relowner))) AS acl "
                        "LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee "
                        "WHERE n.nspname = 'public' AND c.relname = :tbl "
                        "AND grantee.rolname IS NULL"
                    ),
                    {"tbl": tbl},
                ).all()
                assert public_privs == []

                enabled, forced = conn.execute(
                    text(
                        "SELECT c.relrowsecurity, c.relforcerowsecurity "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relname = :tbl"
                    ),
                    {"tbl": tbl},
                ).one()
                assert enabled is True and forced is True

            # tsv column explicitly deferred to M9.
            cols = (
                conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = 'text_blocks'"
                    )
                )
                .scalars()
                .all()
            )
            assert "tsv" not in set(cols)

        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "cat-a")
        org_b, user_b, ctx_b = _register_owner(app_engine, settings, "cat-b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])
        ag_a = _seed_agreement(app_engine, ctx_a, label="cat-a")
        ag_b = _seed_agreement(app_engine, ctx_b, label="cat-b")
        doc_a = agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.BASE,
            validated_pdf=_wrap_pdf(make_low_text_pdf("Synthetic, not a real contract.")),
            uploads_enabled=True,
        )
        doc_b = agreements_service.upload_document(
            app_engine,
            ctx_b,
            storage,
            agreement_id=ag_b,
            kind=DocumentKind.BASE,
            validated_pdf=_wrap_pdf(make_low_text_pdf("Synthetic, not a real contract.")),
            uploads_enabled=True,
        )

        # Seed valid page 1 on doc_a with default geometry_version = '1.0'.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            conn.execute(
                insert(DocumentPage).values(
                    id=uuid.uuid4(),
                    org_id=org_a,
                    document_id=doc_a.id,
                    page_no=1,
                    width_pt=612.0,
                    height_pt=792.0,
                    rotation=0,
                    crop_box={"x0": 0.0, "y0": 0.0, "x1": 612.0, "y1": 792.0},
                    text_source="pdf_text",
                )
            )
            gv = conn.execute(
                select(DocumentPage.geometry_version).where(
                    DocumentPage.org_id == org_a,
                    DocumentPage.document_id == doc_a.id,
                    DocumentPage.page_no == 1,
                )
            ).scalar_one()
            assert gv == "1.0"

        # document_pages denies runtime DELETE.
        with pytest.raises(ProgrammingError) as del_page_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(delete(DocumentPage).where(DocumentPage.document_id == doc_a.id))
        assert isinstance(del_page_exc.value.orig, InsufficientPrivilege)

        # text_blocks block_key format check works for ordinals 1, 9, 10, and 100 (no lpad bug).
        # Python bbox=None persists as SQL NULL (not JSONB 'null'), and valid objects are accepted.
        sample_bbox = {"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.2}
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            for ord_val, key_val in (
                (1, "p1-b01"),
                (9, "p1-b09"),
                (10, "p1-b10"),
                (100, "p1-b100"),
            ):
                conn.execute(
                    insert(TextBlock).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        document_id=doc_a.id,
                        page_no=1,
                        ordinal=ord_val,
                        block_key=key_val,
                        text=f"Block {ord_val}",
                        bbox=sample_bbox if ord_val == 1 else None,
                    )
                )
            assert (
                conn.execute(
                    select(TextBlock.bbox).where(
                        TextBlock.org_id == org_a,
                        TextBlock.document_id == doc_a.id,
                        TextBlock.block_key == "p1-b01",
                    )
                ).scalar_one()
                == sample_bbox
            )
            assert (
                conn.execute(
                    select(TextBlock.id).where(
                        TextBlock.org_id == org_a,
                        TextBlock.document_id == doc_a.id,
                        TextBlock.block_key == "p1-b09",
                        TextBlock.bbox.is_(None),
                    )
                ).scalar_one_or_none()
                is not None
            )
            # Runtime DELETE on text_blocks is permitted.
            deleted = conn.execute(
                delete(TextBlock).where(
                    TextBlock.org_id == org_a,
                    TextBlock.document_id == doc_a.id,
                    TextBlock.block_key == "p1-b100",
                )
            ).rowcount
            assert deleted == 1

        # Composite FKs reject cross-tenant refs (admin bypasses RLS).
        with pytest.raises(IntegrityError) as fk_page_doc:
            with admin_engine.begin() as conn:
                conn.execute(
                    insert(DocumentPage).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        document_id=doc_b.id,
                        page_no=1,
                        width_pt=612.0,
                        height_pt=792.0,
                        rotation=0,
                        crop_box={"x0": 0.0, "y0": 0.0, "x1": 612.0, "y1": 792.0},
                        text_source="pdf_text",
                    )
                )
        _assert_pg_constraint(fk_page_doc, ForeignKeyViolation, "fk_document_pages_org_document")

        with pytest.raises(IntegrityError) as fk_blk_page:
            with admin_engine.begin() as conn:
                conn.execute(
                    insert(TextBlock).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        document_id=doc_a.id,
                        page_no=999,
                        ordinal=1,
                        block_key="p999-b01",
                        text="Missing page",
                    )
                )
        _assert_pg_constraint(fk_blk_page, ForeignKeyViolation, "fk_text_blocks_org_document_page")

        # Key CHECK and UNIQUE constraints enforced (including JSON 'null'::jsonb).
        base_page = {
            "org_id": org_a,
            "document_id": doc_a.id,
            "page_no": 2,
            "width_pt": 612.0,
            "height_pt": 792.0,
            "rotation": 0,
            "crop_box": {"x0": 0.0, "y0": 0.0, "x1": 612.0, "y1": 792.0},
            "text_source": "pdf_text",
            "geometry_version": "1.0",
        }
        for overrides, exc_cls, cname in (
            ({"page_no": 0}, CheckViolation, "ck_document_pages_page_no_positive"),
            ({"width_pt": 0.0}, CheckViolation, "ck_document_pages_width_pt_positive"),
            ({"height_pt": -1.0}, CheckViolation, "ck_document_pages_height_pt_positive"),
            ({"rotation": 45}, CheckViolation, "ck_document_pages_rotation"),
            ({"text_source": "ocr"}, CheckViolation, "ck_document_pages_text_source"),
            (
                {"geometry_version": "   "},
                CheckViolation,
                "ck_document_pages_geometry_version_non_blank",
            ),
            ({"page_no": 1}, UniqueViolation, "uq_document_pages_org_document_page"),
        ):
            with pytest.raises(IntegrityError) as e:
                with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                    conn.execute(
                        insert(DocumentPage).values(id=uuid.uuid4(), **{**base_page, **overrides})
                    )
            _assert_pg_constraint(e, exc_cls, cname)

        with pytest.raises(IntegrityError) as crop_null_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    text(
                        "INSERT INTO public.document_pages "
                        "(id, org_id, document_id, page_no, width_pt, height_pt, rotation, "
                        "crop_box, text_source) "
                        "VALUES (:id, :org_id, :doc_id, 3, 612, 792, 0, 'null'::jsonb, 'pdf_text')"
                    ),
                    {"id": uuid.uuid4(), "org_id": org_a, "doc_id": doc_a.id},
                )
        _assert_pg_constraint(crop_null_exc, CheckViolation, "ck_document_pages_crop_box_object")

        with pytest.raises(IntegrityError) as bad_key_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    insert(TextBlock).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        document_id=doc_a.id,
                        page_no=1,
                        ordinal=100,
                        block_key="p1-b10",  # lpad-truncated key must be rejected!
                        text="Bad key",
                    )
                )
        _assert_pg_constraint(bad_key_exc, CheckViolation, "ck_text_blocks_block_key_format")

        with pytest.raises(IntegrityError) as bbox_null_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    text(
                        "INSERT INTO public.text_blocks "
                        "(id, org_id, document_id, page_no, ordinal, block_key, text, words, bbox) "
                        "VALUES (:id, :org_id, :doc_id, 1, 50, 'p1-b50', 'x', '[]'::jsonb, "
                        "'null'::jsonb)"
                    ),
                    {"id": uuid.uuid4(), "org_id": org_a, "doc_id": doc_a.id},
                )
        _assert_pg_constraint(bbox_null_exc, CheckViolation, "ck_text_blocks_bbox_object")
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t14_rls_tenant_isolation_and_api_404s(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "rls-a")
        org_b, user_b, ctx_b = _register_owner(app_engine, settings, "rls-b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])
        ag_b = _seed_agreement(app_engine, ctx_b, label="rls-b")
        doc_b = agreements_service.upload_document(
            app_engine,
            ctx_b,
            storage,
            agreement_id=ag_b,
            kind=DocumentKind.BASE,
            validated_pdf=_wrap_pdf(make_clauses_fixture_pdf(), page_count=2),
            uploads_enabled=True,
        )
        worker = _make_worker(app_engine, storage)
        assert worker.run_once() is True

        # Missing tenant context yields zero rows.
        with tenant_connect(app_engine, org_id=None, user_id=None) as conn:
            assert conn.execute(select(func.count(DocumentPage.id))).scalar_one() == 0
            assert conn.execute(select(func.count(TextBlock.id))).scalar_one() == 0

        # Cross-tenant INSERT blocked by RLS WITH CHECK.
        with pytest.raises(ProgrammingError) as ins_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    insert(DocumentPage).values(
                        id=uuid.uuid4(),
                        org_id=org_b,
                        document_id=doc_b.id,
                        page_no=9,
                        width_pt=612.0,
                        height_pt=792.0,
                        rotation=0,
                        crop_box={"x0": 0.0, "y0": 0.0, "x1": 612.0, "y1": 792.0},
                        text_source="pdf_text",
                    )
                )
        assert isinstance(ins_exc.value.orig, InsufficientPrivilege)
        assert "row-level security policy" in str(ins_exc.value.orig).lower()

        # Cross-tenant service calls return 404 document_not_found.
        for fn in (
            lambda: agreements_service.list_document_pages(app_engine, ctx_a, document_id=doc_b.id),
            lambda: agreements_service.list_document_blocks(
                app_engine, ctx_a, document_id=doc_b.id
            ),
            lambda: agreements_service.request_document_extraction(
                app_engine, ctx_a, document_id=doc_b.id
            ),
        ):
            with pytest.raises(ProblemError) as exc:
                fn()
            assert exc.value.status_code == 404 and exc.value.code == "document_not_found"
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t14_end_to_end_upload_worker_pages_blocks_and_geometry(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "e2e")
        org_ids.append(org_a)
        user_ids.append(user_a)
        ag_a = _seed_agreement(app_engine, ctx_a, label="e2e")

        crop_box = (50.0, 90.0, 500.0, 720.0)
        marker = PlacedText(text="ANCHOR", x=144.0, y=500.0, font_size=12.0)
        rot_pdf = make_geometry_fixture_pdf(
            rotation=90,
            crop_box=crop_box,
            marker_text=marker.text,
            marker_xy=(marker.x, marker.y),
        )
        uploaded_rot = agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.BASE,
            validated_pdf=_wrap_pdf(rot_pdf, page_count=1),
            uploads_enabled=True,
        )
        blank_pdf = make_low_text_pdf("")
        uploaded_blank = agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.AMENDMENT,
            validated_pdf=_wrap_pdf(blank_pdf, page_count=1),
            uploads_enabled=True,
        )

        worker = _make_worker(app_engine, storage)
        assert worker.run_once() is True
        assert worker.run_once() is True
        assert worker.run_once() is False

        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            j_status, j_stage = conn.execute(
                select(Job.status, Job.stage).where(Job.id == uploaded_rot.job_id)
            ).one()
            assert j_status == JobStatus.SUCCEEDED.value
            assert j_stage == JobStage.SEGMENT.value

        rot_doc = agreements_service.get_document(app_engine, ctx_a, document_id=uploaded_rot.id)
        assert rot_doc.processing_status == DocumentProcessingStatus.READY_FOR_REVIEW

        pages = agreements_service.list_document_pages(
            app_engine, ctx_a, document_id=uploaded_rot.id
        ).items
        assert len(pages) == 1
        assert pages[0].rotation == 90
        assert pages[0].width_pt == 630.0 and pages[0].height_pt == 450.0
        assert pages[0].geometry_version == "1.0"

        blocks_p1 = agreements_service.list_document_blocks(
            app_engine, ctx_a, document_id=uploaded_rot.id, page_no=1, limit=1
        )
        assert len(blocks_p1.items) == 1
        all_words = [w for b in blocks_p1.items for w in b.words]
        if blocks_p1.next_cursor is not None:
            blocks_p2 = agreements_service.list_document_blocks(
                app_engine,
                ctx_a,
                document_id=uploaded_rot.id,
                page_no=1,
                cursor=blocks_p1.next_cursor,
                limit=10,
            )
            all_words.extend(w for b in blocks_p2.items for w in b.words)
        anchor = next(w for w in all_words if w.text == "ANCHOR")
        exp = expected_word_rect_canonical(marker, crop_box=crop_box, rotation=90)
        assert abs(anchor.x0 - exp[0]) <= 0.01
        assert abs(anchor.y0 - exp[1]) <= 0.01
        assert abs(anchor.x1 - exp[2]) <= 0.01
        assert abs(anchor.y1 - exp[3]) <= 0.01

        blank_pages = agreements_service.list_document_pages(
            app_engine, ctx_a, document_id=uploaded_blank.id
        ).items
        assert blank_pages[0].text_source == "needs_manual"
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t14_reextract_idempotency_stale_block_cleanup_and_dedupe(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "reext")
        org_ids.append(org_a)
        user_ids.append(user_a)
        ag_a = _seed_agreement(app_engine, ctx_a, label="reext")

        uploaded = agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.BASE,
            validated_pdf=_wrap_pdf(make_clauses_fixture_pdf(), page_count=2),
            uploads_enabled=True,
        )
        worker = _make_worker(app_engine, storage)
        assert worker.run_once() is True

        # Seed a stale block key on page 1.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            conn.execute(
                insert(TextBlock).values(
                    id=uuid.uuid4(),
                    org_id=org_a,
                    document_id=uploaded.id,
                    page_no=1,
                    ordinal=99,
                    block_key="p1-b99",
                    text="Stale block",
                )
            )

        # Re-extract allowed on ready_for_review; second call deduplicates active job.
        e1 = agreements_service.request_document_extraction(
            app_engine, ctx_a, document_id=uploaded.id
        )
        e2 = agreements_service.request_document_extraction(
            app_engine, ctx_a, document_id=uploaded.id
        )
        assert e1.created is True
        assert e2.created is False and e2.job_id == e1.job_id

        assert worker.run_once() is True
        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            keys = set(
                conn.execute(
                    select(TextBlock.block_key).where(TextBlock.document_id == uploaded.id)
                )
                .scalars()
                .all()
            )
            page_cnt = int(
                conn.execute(
                    select(func.count(DocumentPage.id)).where(
                        DocumentPage.document_id == uploaded.id
                    )
                ).scalar_one()
            )
        assert "p1-b99" not in keys
        assert page_cnt == 2
        doc = agreements_service.get_document(app_engine, ctx_a, document_id=uploaded.id)
        assert doc.processing_status == DocumentProcessingStatus.READY_FOR_REVIEW
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t14_stale_lease_fencing_and_terminal_failure_status(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "fence")
        org_ids.append(org_a)
        user_ids.append(user_a)
        ag_a = _seed_agreement(app_engine, ctx_a, label="fence")

        # 1. Stale lease fencing on real PG17 via the actual process_document handler.
        uploaded = agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.BASE,
            validated_pdf=_wrap_pdf(make_low_text_pdf("Synthetic, not a real contract.")),
            uploads_enabled=True,
        )
        claim_a = queue.claim_next_job(app_engine, lease_seconds=120)
        assert claim_a is not None
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            conn.execute(
                update(Job)
                .where(Job.id == claim_a.id)
                .values(locked_until=datetime.now(UTC) - timedelta(seconds=10))
            )
        claim_b = queue.claim_next_job(app_engine, lease_seconds=120)
        assert claim_b is not None and claim_b.lease_token != claim_a.lease_token

        handler = build_process_document_handler(storage)
        stale_ctx = JobContext(engine=app_engine, job=claim_a, lease_lost=threading.Event())
        with pytest.raises(LeaseLostError):
            handler(stale_ctx)

        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            stale_page_cnt = int(
                conn.execute(
                    select(func.count(DocumentPage.id)).where(
                        DocumentPage.document_id == uploaded.id
                    )
                ).scalar_one()
            )
            stale_block_cnt = int(
                conn.execute(
                    select(func.count(TextBlock.id)).where(TextBlock.document_id == uploaded.id)
                ).scalar_one()
            )
        assert stale_page_cnt == 0
        assert stale_block_cnt == 0
        assert (
            agreements_service.get_document(
                app_engine, ctx_a, document_id=uploaded.id
            ).processing_status
            == DocumentProcessingStatus.UPLOADED
        )

        # Verify claim_b still owns a valid lease and completes the job normally.
        queue.complete_job(
            app_engine,
            org_id=org_a,
            job_id=claim_b.id,
            lease_token=claim_b.lease_token,
        )
        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            b_status, b_token, b_locked = conn.execute(
                select(Job.status, Job.lease_token, Job.locked_until).where(Job.id == claim_b.id)
            ).one()
            assert b_status == JobStatus.SUCCEEDED.value
            assert b_token is None
            assert b_locked is None

        # 2. Malformed PDF -> job failed & document failed.
        bad_doc = agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.AMENDMENT,
            validated_pdf=_wrap_pdf(make_malformed_pdf()),
            uploads_enabled=True,
        )
        worker = _make_worker(app_engine, storage)
        assert worker.run_once() is True
        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            j_status, j_err = conn.execute(
                select(Job.status, Job.last_error_code).where(Job.id == bad_doc.job_id)
            ).one()
            assert j_status == JobStatus.FAILED.value
            assert j_err == "malformed_pdf"
        assert (
            agreements_service.get_document(
                app_engine, ctx_a, document_id=bad_doc.id
            ).processing_status
            == DocumentProcessingStatus.FAILED
        )

        # 3. extraction_timeout (D6 permanent) -> job failed & document failed.
        to_doc = agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.EXTENSION,
            validated_pdf=_wrap_pdf(make_low_text_pdf("Synthetic timeout doc.")),
            uploads_enabled=True,
        )
        with patch(
            "app.modules.agreements.processor.extract_document_geometry",
            side_effect=PdfGeometryError("extraction_timeout"),
        ):
            assert worker.run_once() is True
        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            t_status, t_err = conn.execute(
                select(Job.status, Job.last_error_code).where(Job.id == to_doc.job_id)
            ).one()
            assert t_status == JobStatus.FAILED.value
            assert t_err == "extraction_timeout"
        assert (
            agreements_service.get_document(
                app_engine, ctx_a, document_id=to_doc.id
            ).processing_status
            == DocumentProcessingStatus.FAILED
        )
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t14_pool_size_one_context_reset(tmp_path: Path) -> None:
    pooled = create_engine(
        _app_url(),
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        pool_pre_ping=True,
    )
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(pooled, settings, "pool")
        org_ids.append(org_a)
        user_ids.append(user_a)
        ag_a = _seed_agreement(pooled, ctx_a, label="pool")
        agreements_service.upload_document(
            pooled,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.BASE,
            validated_pdf=_wrap_pdf(make_clauses_fixture_pdf(), page_count=2),
            uploads_enabled=True,
        )
        worker = _make_worker(pooled, storage)
        assert worker.run_once() is True

        def _assert_reset(expected_pid: int) -> None:
            with pooled.connect() as conn:
                with conn.begin():
                    pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
                    org_val = conn.execute(
                        text("SELECT current_setting('app.org_id', true)")
                    ).scalar_one()
                    page_cnt = int(conn.execute(select(func.count(DocumentPage.id))).scalar_one())
                    blk_cnt = int(conn.execute(select(func.count(TextBlock.id))).scalar_one())
            assert pid == expected_pid
            assert org_val in ("", None)
            assert page_cnt == 0 and blk_cnt == 0

        with tenant_begin(pooled, org_id=org_a, user_id=user_a) as conn:
            pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
        _assert_reset(pid)

        with tenant_begin(pooled, org_id=org_a, user_id=user_a) as conn:
            assert int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == pid
            conn.rollback()
        _assert_reset(pid)

        with pytest.raises(RuntimeError, match="boom"):
            with tenant_begin(pooled, org_id=org_a, user_id=user_a) as conn:
                assert int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == pid
                raise RuntimeError("boom")
        _assert_reset(pid)
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        pooled.dispose()
