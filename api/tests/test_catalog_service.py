import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import Connection, Engine
from sqlalchemy.dialects import postgresql

from app.core.errors import ProblemError
from app.core.pagination import Cursor, decode_cursor
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog import repository, service
from app.modules.catalog.repository import BrandRecord, CampaignRecord, CreatorRecord
from app.modules.catalog.schemas import (
    BrandCreateRequest,
    BrandUpdateRequest,
    CampaignCreateRequest,
    CampaignUpdateRequest,
    ContactInfo,
    CreatorCreateRequest,
    CreatorHandle,
    CreatorUpdateRequest,
)
from app.modules.identity.permissions import Action, Role
from app.modules.identity.repository import OrganizationRecord, UserMembershipRecord
from app.modules.identity.service import ActiveOrgContext, AuthenticatedSession


def _make_engine() -> tuple[MagicMock, MagicMock]:
    engine = MagicMock(spec=Engine)
    conn = MagicMock(spec=Connection)
    tx = MagicMock()
    tx.is_active = True
    conn.begin.return_value = tx

    @contextmanager
    def _cm():  # type: ignore[no-untyped-def]
        yield conn

    engine.begin.side_effect = _cm
    engine.connect.side_effect = _cm
    return engine, conn


def _make_context(*, role: Role = Role.OWNER, is_demo: bool = False) -> ActiveOrgContext:
    now = datetime.now(UTC)
    org = OrganizationRecord(
        id=uuid.uuid4(),
        name="Acme",
        timezone="UTC",
        is_demo=is_demo,
        expires_at=now + timedelta(hours=24) if is_demo else None,
    )
    user_id = uuid.uuid4()
    mem = UserMembershipRecord(
        membership_id=uuid.uuid4(),
        org_id=org.id,
        org_name=org.name,
        org_timezone=org.timezone,
        org_is_demo=org.is_demo,
        org_expires_at=org.expires_at,
        role=role.value,
        created_at=now,
    )
    sess = AuthenticatedSession(
        session_id=uuid.uuid4(),
        token_hash="h" * 64,
        user_id=user_id,
        email="owner@example.com",
        display_name="Owner",
        active_org_id=org.id,
        expires_at=now + timedelta(hours=1),
        csrf_token="csrf",
    )
    return ActiveOrgContext(session=sess, org=org, membership=mem, role=role)


def _brand_rec(org_id: uuid.UUID, **overrides: Any) -> BrandRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "name": "Acme Brand",
        "contact": {"email": "team@acme.example"},
        "notes": "Initial",
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return BrandRecord(**data)


def _creator_rec(org_id: uuid.UUID, **overrides: Any) -> CreatorRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "name": "Maya",
        "handles": [{"platform": "instagram", "handle": "@maya"}],
        "contact": {"email": "maya@example.com"},
        "notes": "VIP",
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return CreatorRecord(**data)


def _campaign_rec(org_id: uuid.UUID, brand_id: uuid.UUID, **overrides: Any) -> CampaignRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "brand_id": brand_id,
        "name": "Spring 2027",
        "start_date": date(2027, 3, 1),
        "end_date": date(2027, 3, 31),
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return CampaignRecord(**data)


def _compile_sql(stmt: Any) -> tuple[str, dict[str, Any]]:
    compiled = stmt.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
    return str(compiled), dict(compiled.params)


def test_repository_queries_always_filter_by_org_id_and_have_no_deletes() -> None:
    conn = MagicMock(spec=Connection)
    result = MagicMock()
    result.all.return_value = []
    result.one_or_none.return_value = None
    conn.execute.return_value = result

    org_id = uuid.uuid4()
    entity_id = uuid.uuid4()
    brand_id = uuid.uuid4()
    cursor = Cursor(created_at=datetime(2026, 12, 29, 10, 0, 0, tzinfo=UTC), id=uuid.uuid4())

    checks: list[tuple[Callable[[], Any], str]] = [
        (lambda: repository.list_brands(conn, org_id=org_id, cursor=cursor, limit=5), "brands"),
        (
            lambda: repository.get_brand_by_id(conn, org_id=org_id, brand_id=entity_id),
            "brands",
        ),
        (
            lambda: repository.get_brand_for_update(conn, org_id=org_id, brand_id=entity_id),
            "brands",
        ),
        (
            lambda: repository.list_creators(conn, org_id=org_id, cursor=cursor, limit=5),
            "creators",
        ),
        (
            lambda: repository.get_creator_by_id(conn, org_id=org_id, creator_id=entity_id),
            "creators",
        ),
        (
            lambda: repository.get_creator_for_update(conn, org_id=org_id, creator_id=entity_id),
            "creators",
        ),
        (
            lambda: repository.list_campaigns(
                conn, org_id=org_id, brand_id=brand_id, cursor=cursor, limit=5
            ),
            "campaigns",
        ),
        (
            lambda: repository.get_campaign_by_id(conn, org_id=org_id, campaign_id=entity_id),
            "campaigns",
        ),
        (
            lambda: repository.get_campaign_for_update(conn, org_id=org_id, campaign_id=entity_id),
            "campaigns",
        ),
        (
            lambda: repository.update_brand(
                conn, org_id=org_id, brand_id=entity_id, values={"name": "New"}
            ),
            "brands",
        ),
        (
            lambda: repository.update_creator(
                conn, org_id=org_id, creator_id=entity_id, values={"name": "New"}
            ),
            "creators",
        ),
        (
            lambda: repository.update_campaign(
                conn, org_id=org_id, campaign_id=entity_id, values={"name": "New"}
            ),
            "campaigns",
        ),
    ]

    for call, tbl in checks:
        conn.execute.reset_mock()
        call()
        sql, params = _compile_sql(conn.execute.call_args.args[0])
        assert f"{tbl}.org_id =" in sql
        assert org_id in params.values()

    # Campaign row lock emits FOR UPDATE.
    conn.execute.reset_mock()
    repository.get_campaign_for_update(conn, org_id=org_id, campaign_id=entity_id)
    lock_sql, _ = _compile_sql(conn.execute.call_args.args[0])
    assert "FOR UPDATE" in lock_sql

    # No hard-delete functions exist for catalog entities (only link removal in repository).
    repo_deletes = [
        n
        for n in dir(repository)
        if not n.startswith("_")
        and callable(getattr(repository, n))
        and getattr(getattr(repository, n), "__module__", None) == repository.__name__
        and any(v in n.lower() for v in ("delete", "remove", "purge"))
    ]
    assert repo_deletes == ["delete_asset_agreement_link", "delete_campaign_creator_link"]
    svc_deletes = [
        n
        for n in dir(service)
        if not n.startswith("_")
        and callable(getattr(service, n))
        and getattr(getattr(service, n), "__module__", None) == service.__name__
        and any(v in n.lower() for v in ("delete", "remove", "purge"))
    ]
    assert svc_deletes == []


def test_create_brand_creator_campaign_authorize_and_audit_atomically() -> None:
    engine, conn = _make_engine()
    ctx = _make_context(role=Role.MANAGER)
    brand = _brand_rec(ctx.org.id)
    creator = _creator_rec(ctx.org.id)
    campaign = _campaign_rec(ctx.org.id, brand.id)

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.MANAGER),
        ) as mock_auth,
        patch("app.modules.catalog.repository.create_brand", return_value=brand),
        patch("app.modules.catalog.repository.create_creator", return_value=creator),
        patch("app.modules.catalog.repository.get_brand_by_id", return_value=brand),
        patch("app.modules.catalog.repository.create_campaign", return_value=campaign),
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        b_res = service.create_brand(
            engine,
            ctx,
            BrandCreateRequest(
                name="Acme Brand",
                contact=ContactInfo(email="TEAM@ACME.EXAMPLE"),
                notes="Initial",
            ),
            raw_request_id="req-brand-1",
        )
        c_res = service.create_creator(
            engine,
            ctx,
            CreatorCreateRequest(
                name="Maya",
                handles=[CreatorHandle(platform="instagram", handle="@maya")],
                contact=ContactInfo(email="maya@example.com"),
                notes="VIP",
            ),
            raw_request_id="invalid\nheader",
        )
        cmp_res = service.create_campaign(
            engine,
            ctx,
            CampaignCreateRequest(
                brand_id=brand.id,
                name="Spring 2027",
                start_date=date(2027, 3, 1),
                end_date=date(2027, 3, 31),
            ),
            raw_request_id=None,
        )

    assert b_res.id == brand.id
    assert c_res.id == creator.id
    assert cmp_res.id == campaign.id
    assert mock_auth.call_count == 3
    for auth_call in mock_auth.call_args_list:
        assert auth_call.args == (conn, ctx, Action.EDIT_CATALOG_AND_ASSETS)

    assert mock_audit.call_count == 3
    calls = mock_audit.call_args_list
    # All audit events share the caller's exact transaction connection and non-None request_id.
    assert calls[0].args == (conn,)
    assert calls[0].kwargs["action"] == AuditAction.BRAND_CREATED
    assert calls[0].kwargs["entity_type"] == AuditEntityType.BRAND
    assert calls[0].kwargs["before"] is None
    assert calls[0].kwargs["request_id"] == "req-brand-1"

    assert calls[1].args == (conn,)
    assert calls[1].kwargs["action"] == AuditAction.CREATOR_CREATED
    assert calls[1].kwargs["entity_type"] == AuditEntityType.CREATOR
    assert uuid.UUID(calls[1].kwargs["request_id"]).version == 4

    assert calls[2].args == (conn,)
    assert calls[2].kwargs["action"] == AuditAction.CAMPAIGN_CREATED
    assert calls[2].kwargs["entity_type"] == AuditEntityType.CAMPAIGN
    assert uuid.UUID(calls[2].kwargs["request_id"]).version == 4


def test_stale_role_denies_mutation_before_db_write_or_audit() -> None:
    engine, _conn = _make_engine()
    ctx = _make_context(role=Role.MANAGER)

    with (
        patch(
            "app.modules.identity.repository.get_organization_for_update",
            return_value=ctx.org,
        ),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=UserMembershipRecord(
                membership_id=ctx.membership.membership_id,
                org_id=ctx.org.id,
                org_name=ctx.org.name,
                org_timezone=ctx.org.timezone,
                org_is_demo=ctx.org.is_demo,
                org_expires_at=ctx.org.expires_at,
                role=Role.VIEWER.value,  # Demoted concurrently
                created_at=ctx.membership.created_at,
            ),
        ),
        patch("app.modules.catalog.repository.create_brand") as mock_create,
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        with pytest.raises(ProblemError) as exc_info:
            service.create_brand(engine, ctx, BrandCreateRequest(name="Blocked"))

    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "forbidden"
    mock_create.assert_not_called()
    mock_audit.assert_not_called()


def test_update_brand_and_creator_emit_before_and_after_snapshots() -> None:
    engine, conn = _make_engine()
    ctx = _make_context(role=Role.ADMIN)
    old_brand = _brand_rec(ctx.org.id, name="Old", notes="Keep me")
    new_brand = _brand_rec(ctx.org.id, id=old_brand.id, name="New", notes="Keep me")
    old_creator = _creator_rec(ctx.org.id, notes="Old note")
    new_creator = _creator_rec(ctx.org.id, id=old_creator.id, notes=None)

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.ADMIN),
        ),
        patch("app.modules.catalog.repository.get_brand_for_update", return_value=old_brand),
        patch("app.modules.catalog.repository.update_brand", return_value=new_brand) as upd_b,
        patch("app.modules.catalog.repository.get_creator_for_update", return_value=old_creator),
        patch("app.modules.catalog.repository.update_creator", return_value=new_creator) as upd_c,
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        service.update_brand(
            engine,
            ctx,
            brand_id=old_brand.id,
            payload=BrandUpdateRequest.model_validate({"name": "New"}),
            raw_request_id="req-upd-1",
        )
        service.update_creator(
            engine,
            ctx,
            creator_id=old_creator.id,
            payload=CreatorUpdateRequest.model_validate({"notes": None}),
            raw_request_id="req-upd-2",
        )

    assert upd_b.call_args.kwargs["values"] == {"name": "New"}
    assert upd_c.call_args.kwargs["values"] == {"notes": None}
    assert mock_audit.call_count == 2
    assert mock_audit.call_args_list[0].args == (conn,)
    assert mock_audit.call_args_list[0].kwargs["action"] == AuditAction.BRAND_UPDATED
    assert mock_audit.call_args_list[0].kwargs["before"]["name"] == "Old"
    assert mock_audit.call_args_list[0].kwargs["after"]["name"] == "New"
    assert mock_audit.call_args_list[1].kwargs["action"] == AuditAction.CREATOR_UPDATED
    assert mock_audit.call_args_list[1].kwargs["before"]["notes"] == "Old note"
    assert mock_audit.call_args_list[1].kwargs["after"]["notes"] is None


def test_update_campaign_validates_merged_dates_and_explicit_null() -> None:
    engine, _conn = _make_engine()
    ctx = _make_context(role=Role.OWNER)
    brand_id = uuid.uuid4()
    existing = _campaign_rec(
        ctx.org.id,
        brand_id,
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 20),
    )

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch("app.modules.catalog.repository.get_campaign_for_update", return_value=existing),
        patch("app.modules.catalog.repository.update_campaign") as mock_update,
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        # Partial PATCH moving end_date before existing start_date -> 422, no write, no audit.
        with pytest.raises(ProblemError) as exc_end:
            service.update_campaign(
                engine,
                ctx,
                campaign_id=existing.id,
                payload=CampaignUpdateRequest.model_validate({"end_date": "2027-03-01"}),
            )
        assert exc_end.value.status_code == 422
        assert exc_end.value.code == "invalid_date_range"

        # Partial PATCH moving start_date after existing end_date -> 422, no write, no audit.
        with pytest.raises(ProblemError) as exc_start:
            service.update_campaign(
                engine,
                ctx,
                campaign_id=existing.id,
                payload=CampaignUpdateRequest.model_validate({"start_date": "2027-03-25"}),
            )
        assert exc_start.value.status_code == 422
        assert exc_start.value.code == "invalid_date_range"
        mock_update.assert_not_called()
        mock_audit.assert_not_called()

        # Explicit null clears start_date cleanly.
        cleared = _campaign_rec(ctx.org.id, brand_id, id=existing.id, start_date=None)
        mock_update.return_value = cleared
        res = service.update_campaign(
            engine,
            ctx,
            campaign_id=existing.id,
            payload=CampaignUpdateRequest.model_validate({"start_date": None}),
            raw_request_id="req-clear-date",
        )
        assert res.start_date is None
        assert mock_update.call_args.kwargs["values"] == {"start_date": None}
        mock_audit.assert_called_once()
        assert mock_audit.call_args.kwargs["action"] == AuditAction.CAMPAIGN_UPDATED


def test_update_campaign_explicit_end_date_none_preserves_start_date_and_shares_conn() -> None:
    engine, conn = _make_engine()
    ctx = _make_context(role=Role.OWNER)
    brand_id = uuid.uuid4()
    existing_start = date(2027, 3, 10)
    existing = _campaign_rec(
        ctx.org.id,
        brand_id,
        start_date=existing_start,
        end_date=date(2027, 3, 20),
    )
    updated_row = _campaign_rec(
        ctx.org.id,
        brand_id,
        id=existing.id,
        start_date=existing_start,
        end_date=None,
    )
    payload = CampaignUpdateRequest.model_validate({"end_date": None})
    assert "end_date" in payload.model_fields_set
    assert "start_date" not in payload.model_fields_set
    assert payload.end_date is None

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ) as mock_auth,
        patch("app.modules.catalog.repository.get_campaign_for_update", return_value=existing),
        patch(
            "app.modules.catalog.repository.update_campaign",
            return_value=updated_row,
        ) as mock_update,
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        res = service.update_campaign(
            engine,
            ctx,
            campaign_id=existing.id,
            payload=payload,
            raw_request_id="req-clear-end-date",
        )

    assert res.start_date == existing_start
    assert res.end_date is None
    assert mock_auth.call_args.args == (conn, ctx, Action.EDIT_CATALOG_AND_ASSETS)
    assert mock_update.call_args.args == (conn,)
    assert mock_update.call_args.kwargs["values"] == {"end_date": None}
    assert mock_audit.call_args.args == (conn,)
    assert mock_audit.call_args.kwargs["action"] == AuditAction.CAMPAIGN_UPDATED
    assert mock_audit.call_args.kwargs["before"]["start_date"] == existing_start
    assert mock_audit.call_args.kwargs["before"]["end_date"] == date(2027, 3, 20)
    assert mock_audit.call_args.kwargs["after"]["start_date"] == existing_start
    assert mock_audit.call_args.kwargs["after"]["end_date"] is None
    assert mock_audit.call_args.kwargs["request_id"] == "req-clear-end-date"


def test_missing_or_cross_tenant_entities_return_404_without_audit() -> None:
    engine, _conn = _make_engine()
    ctx = _make_context(role=Role.OWNER)
    missing_id = uuid.uuid4()

    with (
        patch("app.modules.catalog.repository.get_brand_by_id", return_value=None),
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=None),
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=None),
        patch("app.modules.catalog.repository.get_brand_for_update", return_value=None),
        patch("app.modules.catalog.repository.get_creator_for_update", return_value=None),
        patch("app.modules.catalog.repository.get_campaign_for_update", return_value=None),
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        for fn, code in (
            (lambda: service.get_brand(engine, ctx, brand_id=missing_id), "brand_not_found"),
            (lambda: service.get_creator(engine, ctx, creator_id=missing_id), "creator_not_found"),
            (
                lambda: service.get_campaign(engine, ctx, campaign_id=missing_id),
                "campaign_not_found",
            ),
            (
                lambda: service.create_campaign(
                    engine,
                    ctx,
                    CampaignCreateRequest(brand_id=missing_id, name="Foreign Brand"),
                ),
                "brand_not_found",
            ),
            (
                lambda: service.update_brand(
                    engine,
                    ctx,
                    brand_id=missing_id,
                    payload=BrandUpdateRequest(name="X"),
                ),
                "brand_not_found",
            ),
            (
                lambda: service.update_creator(
                    engine,
                    ctx,
                    creator_id=missing_id,
                    payload=CreatorUpdateRequest(name="X"),
                ),
                "creator_not_found",
            ),
            (
                lambda: service.update_campaign(
                    engine,
                    ctx,
                    campaign_id=missing_id,
                    payload=CampaignUpdateRequest(name="X"),
                ),
                "campaign_not_found",
            ),
        ):
            with pytest.raises(ProblemError) as exc_info:
                fn()
            assert exc_info.value.status_code == 404
            assert exc_info.value.code == code

        mock_audit.assert_not_called()


def test_list_brands_uses_shared_cursor_pagination() -> None:
    engine, _conn = _make_engine()
    ctx = _make_context(role=Role.VIEWER)
    ts = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    b1 = _brand_rec(ctx.org.id, id=uuid.UUID("00000000-0000-0000-0000-000000000002"), created_at=ts)
    b2 = _brand_rec(ctx.org.id, id=uuid.UUID("00000000-0000-0000-0000-000000000001"), created_at=ts)

    with patch("app.modules.catalog.repository.list_brands", return_value=[b1, b2]) as mock_list:
        page = service.list_brands(engine, ctx, limit=1)

    assert len(page.items) == 1
    assert page.items[0].id == b1.id
    assert page.next_cursor is not None
    assert decode_cursor(page.next_cursor) == Cursor(created_at=ts, id=b1.id)
    assert mock_list.call_args.kwargs["org_id"] == ctx.org.id
    assert mock_list.call_args.kwargs["limit"] == 1
