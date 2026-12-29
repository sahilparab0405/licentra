import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from sqlalchemy import delete, func, select

from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.errors import ProblemError
from app.core.tenancy import tenant_begin, tenant_connect
from app.modules.audit.models import AuditEvent
from app.modules.audit.schemas import AuditAction
from app.modules.catalog import repository as catalog_repository
from app.modules.catalog import service as catalog_service
from app.modules.catalog.models import CampaignCreator
from app.modules.catalog.schemas import (
    BrandCreateRequest,
    CampaignCreateRequest,
    CreatorCreateRequest,
)
from app.modules.identity import repository as identity_repository
from app.modules.identity import service as identity_service
from app.modules.identity.models import Organization, User

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-test-proxy-shared-secret"
_SECRET_KEY = "pg-test-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run PostgreSQL campaign-creator tests.")
    return url


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_ADMIN_DATABASE_URL must be set for test cleanup and counts.")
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


def _cleanup_admin(*, org_ids: list[uuid.UUID], user_ids: list[uuid.UUID]) -> None:
    admin_engine = create_db_engine(_admin_url())
    try:
        with admin_engine.begin() as conn:
            if org_ids:
                conn.execute(delete(Organization).where(Organization.id.in_(org_ids)))
            if user_ids:
                conn.execute(delete(User).where(User.id.in_(user_ids)))
    finally:
        admin_engine.dispose()


def test_concurrent_campaign_creator_link_creates_one_row_and_one_audit_event() -> None:
    engine_a = create_db_engine(_app_url())
    engine_b = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        owner = identity_service.register_user(
            engine_a,
            settings,
            email=f"cclink.{uuid.uuid4().hex[:8]}@example.com",
            display_name="Link Owner",
            password=_PW,
        )
        org_id = owner.body.active_org_id
        assert org_id is not None
        org_ids.append(org_id)
        user_ids.append(owner.body.user.id)

        sess = identity_service.get_authenticated_session(
            engine_a, settings, owner.raw_session_token
        )
        ctx = identity_service.resolve_active_org_context(engine_a, sess)
        brand = catalog_service.create_brand(engine_a, ctx, BrandCreateRequest(name="Acme"))
        creator = catalog_service.create_creator(engine_a, ctx, CreatorCreateRequest(name="Maya"))
        campaign = catalog_service.create_campaign(
            engine_a, ctx, CampaignCreateRequest(brand_id=brand.id, name="Q1")
        )

        # Synchronize two independent connections right before the org row lock.
        lock_barrier = threading.Barrier(2)
        real_lock = identity_repository.get_organization_for_update

        def _sync_lock(*args: object, **kwargs: object) -> object:
            lock_barrier.wait(timeout=10.0)
            return real_lock(*args, **kwargs)  # type: ignore[arg-type]

        def _worker(eng: object) -> tuple[uuid.UUID, bool]:
            res, created = catalog_service.link_creator_to_campaign(
                eng,  # type: ignore[arg-type]
                ctx,
                campaign_id=campaign.id,
                creator_id=creator.id,
                raw_request_id=f"req-{uuid.uuid4().hex[:8]}",
            )
            return res.id, created

        with (
            patch(
                "app.modules.identity.repository.get_organization_for_update",
                side_effect=_sync_lock,
            ),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            futures = [pool.submit(_worker, engine_a), pool.submit(_worker, engine_b)]
            results = [f.result(timeout=15.0) for f in futures]

        assert sorted(created for _link_id, created in results) == [False, True]
        assert results[0][0] == results[1][0]

        with tenant_connect(engine_a, org_id=org_id, user_id=owner.body.user.id) as conn:
            link_count = conn.execute(
                select(func.count(CampaignCreator.id)).where(
                    CampaignCreator.org_id == org_id,
                    CampaignCreator.campaign_id == campaign.id,
                    CampaignCreator.creator_id == creator.id,
                )
            ).scalar_one()
            audit_count = conn.execute(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.org_id == org_id,
                    AuditEvent.action == AuditAction.CAMPAIGN_CREATOR_LINKED.value,
                )
            ).scalar_one()
            assert int(link_count) == 1
            assert int(audit_count) == 1

        listed = catalog_service.list_campaign_creators(engine_a, ctx, campaign_id=campaign.id)
        assert [c.id for c in listed] == [creator.id]

        # Direct concurrent repository conflict test (without org lock) proves ON CONFLICT.
        creator2 = catalog_service.create_creator(engine_a, ctx, CreatorCreateRequest(name="Leo"))
        insert_barrier = threading.Barrier(2)

        def _raw_insert(eng: object) -> uuid.UUID | None:
            with tenant_begin(
                eng,  # type: ignore[arg-type]
                org_id=org_id,
                user_id=owner.body.user.id,
            ) as conn:
                insert_barrier.wait(timeout=10.0)
                rec = catalog_repository.insert_campaign_creator_if_absent(
                    conn,
                    link_id=uuid.uuid4(),
                    org_id=org_id,
                    campaign_id=campaign.id,
                    creator_id=creator2.id,
                    created_by=owner.body.user.id,
                )
                return rec.id if rec is not None else None

        with ThreadPoolExecutor(max_workers=2) as pool:
            raw_results = [
                f.result(timeout=15.0)
                for f in (pool.submit(_raw_insert, engine_a), pool.submit(_raw_insert, engine_b))
            ]
        assert sum(1 for item in raw_results if item is not None) == 1
        assert sum(1 for item in raw_results if item is None) == 1

        # Unlink succeeds once and emits one unlinked audit event; repeat unlink returns 404.
        catalog_service.unlink_creator_from_campaign(
            engine_a,
            ctx,
            campaign_id=campaign.id,
            creator_id=creator.id,
            raw_request_id="req-unlink-1",
        )
        with pytest.raises(ProblemError) as exc_repeat:
            catalog_service.unlink_creator_from_campaign(
                engine_a,
                ctx,
                campaign_id=campaign.id,
                creator_id=creator.id,
                raw_request_id="req-unlink-2",
            )
        assert exc_repeat.value.status_code == 404
        assert exc_repeat.value.code == "campaign_creator_not_found"

        with tenant_connect(engine_a, org_id=org_id, user_id=owner.body.user.id) as conn:
            assert (
                conn.execute(
                    select(func.count(CampaignCreator.id)).where(
                        CampaignCreator.org_id == org_id,
                        CampaignCreator.campaign_id == campaign.id,
                        CampaignCreator.creator_id == creator.id,
                    )
                ).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == org_id,
                        AuditEvent.action == AuditAction.CAMPAIGN_CREATOR_UNLINKED.value,
                    )
                ).scalar_one()
                == 1
            )
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        engine_a.dispose()
        engine_b.dispose()


def test_cross_tenant_campaign_creator_link_rejected_404() -> None:
    engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        owner_a = identity_service.register_user(
            engine,
            settings,
            email=f"cca.{uuid.uuid4().hex[:8]}@example.com",
            display_name="Org A",
            password=_PW,
        )
        owner_b = identity_service.register_user(
            engine,
            settings,
            email=f"ccb.{uuid.uuid4().hex[:8]}@example.com",
            display_name="Org B",
            password=_PW,
        )
        assert owner_a.body.active_org_id is not None and owner_b.body.active_org_id is not None
        org_ids.extend([owner_a.body.active_org_id, owner_b.body.active_org_id])
        user_ids.extend([owner_a.body.user.id, owner_b.body.user.id])

        ctx_a = identity_service.resolve_active_org_context(
            engine,
            identity_service.get_authenticated_session(engine, settings, owner_a.raw_session_token),
        )
        ctx_b = identity_service.resolve_active_org_context(
            engine,
            identity_service.get_authenticated_session(engine, settings, owner_b.raw_session_token),
        )
        brand_a = catalog_service.create_brand(engine, ctx_a, BrandCreateRequest(name="Brand A"))
        campaign_a = catalog_service.create_campaign(
            engine, ctx_a, CampaignCreateRequest(brand_id=brand_a.id, name="Camp A")
        )
        creator_b = catalog_service.create_creator(
            engine, ctx_b, CreatorCreateRequest(name="Creator B")
        )

        with pytest.raises(ProblemError) as exc_info:
            catalog_service.link_creator_to_campaign(
                engine,
                ctx_a,
                campaign_id=campaign_a.id,
                creator_id=creator_b.id,
            )
        assert exc_info.value.status_code == 404
        assert exc_info.value.code == "creator_not_found"

        with tenant_connect(
            engine, org_id=owner_a.body.active_org_id, user_id=owner_a.body.user.id
        ) as conn:
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == owner_a.body.active_org_id,
                        AuditEvent.action == AuditAction.CAMPAIGN_CREATOR_LINKED.value,
                    )
                ).scalar_one()
                == 0
            )
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        engine.dispose()
