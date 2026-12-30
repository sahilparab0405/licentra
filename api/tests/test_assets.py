import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Connection, Engine
from sqlalchemy.dialects import postgresql

from app.core.config import Settings
from app.core.errors import PROBLEM_JSON_MEDIA_TYPE, ProblemError
from app.core.pagination import Cursor, decode_cursor, encode_cursor
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    hash_token,
)
from app.core.tenancy import tenant_begin, tenant_connect
from app.main import create_app
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog import repository, service
from app.modules.catalog.repository import AssetRecord, CampaignRecord, CreatorRecord
from app.modules.catalog.schemas import (
    MAX_ASSET_TITLE_LENGTH,
    MAX_ASSET_URL_LENGTH,
    MAX_STORAGE_KEY_LENGTH,
    AssetCreateRequest,
    AssetType,
    AssetUpdateRequest,
)
from app.modules.identity.permissions import Action, Role
from app.modules.identity.repository import (
    ActiveSessionRecord,
    OrganizationRecord,
    UserMembershipRecord,
)
from app.modules.identity.service import ActiveOrgContext, AuthenticatedSession

_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra"
_PROXY_SECRET = "test-proxy-shared-secret"
_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"
_ORIGIN = "https://licentra-8w3.pages.dev"
_VALID_SHA256 = "a" * 64


def _make_settings() -> Settings:
    return Settings(
        database_url=_DB_URL,  # type: ignore[arg-type]
        deployment_profile="full",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
        proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )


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


def _headers(
    *,
    origin: str | None = _ORIGIN,
    csrf: str | None = None,
    req_id: str | None = None,
) -> dict[str, str]:
    headers = {"X-Proxy-Secret": _PROXY_SECRET, "X-Client-IP": "198.51.100.10"}
    if origin is not None:
        headers["Origin"] = origin
    if csrf is not None:
        headers[CSRF_HEADER_NAME] = csrf
    if req_id is not None:
        headers["X-Request-ID"] = req_id
    return headers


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


def _session_fixtures(
    *,
    role: Role = Role.OWNER,
) -> tuple[str, str, ActiveSessionRecord, OrganizationRecord, UserMembershipRecord]:
    raw_token = "t" * 43
    tok_hash = hash_token(raw_token)
    csrf = generate_csrf_token(_SECRET_KEY, tok_hash)
    now = datetime.now(UTC)
    org = OrganizationRecord(
        id=uuid.uuid4(),
        name="Acme",
        timezone="UTC",
        is_demo=False,
        expires_at=None,
    )
    sess = ActiveSessionRecord(
        session_id=uuid.uuid4(),
        token_hash=tok_hash,
        active_org_id=org.id,
        expires_at=now + timedelta(hours=1),
        user_id=uuid.uuid4(),
        email="owner@example.com",
        display_name="Owner",
        is_active=True,
    )
    mem = UserMembershipRecord(
        membership_id=uuid.uuid4(),
        org_id=org.id,
        org_name=org.name,
        org_timezone=org.timezone,
        org_is_demo=False,
        org_expires_at=None,
        role=role.value,
        created_at=now,
    )
    return raw_token, csrf, sess, org, mem


def _campaign_rec(org_id: uuid.UUID, **overrides: Any) -> CampaignRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "brand_id": uuid.uuid4(),
        "name": "Spring 2027",
        "start_date": date(2027, 3, 1),
        "end_date": date(2027, 3, 31),
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return CampaignRecord(**data)


def _creator_rec(org_id: uuid.UUID, **overrides: Any) -> CreatorRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "name": "Maya",
        "handles": [{"platform": "instagram", "handle": "@maya"}],
        "contact": {},
        "notes": None,
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return CreatorRecord(**data)


def _asset_rec(
    org_id: uuid.UUID,
    campaign_id: uuid.UUID,
    creator_id: uuid.UUID,
    **overrides: Any,
) -> AssetRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "campaign_id": campaign_id,
        "creator_id": creator_id,
        "type": "video",
        "title": "Hero Reel 30s",
        "external_url": "https://cdn.example.com/reel.mp4",
        "storage_key": None,
        "sha256": _VALID_SHA256,
        "delivered_on": date(2027, 2, 15),
        "first_published_on": date(2027, 3, 1),
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return AssetRecord(**data)


def _compile_sql(stmt: Any) -> tuple[str, dict[str, Any]]:
    compiled = stmt.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
    return str(compiled), dict(compiled.params)


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("asset_type", [t.value for t in AssetType])
def test_asset_create_accepts_all_valid_types_and_no_location(asset_type: str) -> None:
    req = AssetCreateRequest(
        campaign_id=uuid.uuid4(),
        creator_id=uuid.uuid4(),
        type=AssetType(asset_type),
        title="  Launch Asset  ",
    )
    assert req.type.value == asset_type
    assert req.title == "Launch Asset"
    assert req.external_url is None
    assert req.storage_key is None
    assert req.sha256 is None
    assert req.delivered_on is None
    assert req.first_published_on is None


def test_asset_schemas_validate_url_storage_key_sha256_and_exclusivity() -> None:
    campaign_id = uuid.uuid4()
    creator_id = uuid.uuid4()

    with_url = AssetCreateRequest(
        campaign_id=campaign_id,
        creator_id=creator_id,
        type=AssetType.VIDEO,
        title="Reel",
        external_url=" https://cdn.example.com/reel.mp4 ",
        storage_key="   ",
        sha256=_VALID_SHA256,
    )
    assert with_url.external_url == "https://cdn.example.com/reel.mp4"
    assert with_url.storage_key is None
    assert with_url.sha256 == _VALID_SHA256

    with_key = AssetCreateRequest(
        campaign_id=campaign_id,
        creator_id=creator_id,
        type=AssetType.IMAGE,
        title="Still",
        external_url="  ",
        storage_key=" org/assets/still-01.png ",
        sha256="   ",
    )
    assert with_key.external_url is None
    assert with_key.storage_key == "org/assets/still-01.png"
    assert with_key.sha256 is None

    # No ordering constraint between delivered_on and first_published_on.
    reversed_dates = AssetCreateRequest(
        campaign_id=campaign_id,
        creator_id=creator_id,
        type=AssetType.STORY,
        title="Retroactive Delivery",
        delivered_on=date(2027, 4, 10),
        first_published_on=date(2027, 3, 1),
    )
    assert reversed_dates.delivered_on == date(2027, 4, 10)
    assert reversed_dates.first_published_on == date(2027, 3, 1)

    # Mutual exclusivity on create and PATCH.
    with pytest.raises(ValidationError):
        AssetCreateRequest(
            campaign_id=campaign_id,
            creator_id=creator_id,
            type=AssetType.VIDEO,
            title="Both",
            external_url="https://cdn.example.com/a.mp4",
            storage_key="org/a.mp4",
        )
    with pytest.raises(ValidationError):
        AssetUpdateRequest(
            external_url="https://cdn.example.com/a.mp4",
            storage_key="org/a.mp4",
        )

    # Invalid asset type, blank/overlong title.
    with pytest.raises(ValidationError):
        AssetCreateRequest.model_validate(
            {
                "campaign_id": str(campaign_id),
                "creator_id": str(creator_id),
                "type": "podcast",
                "title": "Bad",
            }
        )
    with pytest.raises(ValidationError):
        AssetCreateRequest(
            campaign_id=campaign_id,
            creator_id=creator_id,
            type=AssetType.VIDEO,
            title="   ",
        )
    with pytest.raises(ValidationError):
        AssetCreateRequest(
            campaign_id=campaign_id,
            creator_id=creator_id,
            type=AssetType.VIDEO,
            title="t" * (MAX_ASSET_TITLE_LENGTH + 1),
        )

    # Bad URLs, storage keys, and sha256 values.
    for bad_url in (
        "javascript:alert(1)",
        "ftp://example.com/a.mp4",
        "https://user:pass@example.com/a.mp4",
        "https://example.com/has space",
        "https://example.com/" + "a" * MAX_ASSET_URL_LENGTH,
    ):
        with pytest.raises(ValidationError):
            AssetCreateRequest(
                campaign_id=campaign_id,
                creator_id=creator_id,
                type=AssetType.VIDEO,
                title="Bad URL",
                external_url=bad_url,
            )

    for bad_key in (
        "/leading-slash.mp4",
        "dir\\file.mp4",
        "org/../secret.mp4",
        "has space.mp4",
        "ctrl\nchar.mp4",
        "k" * (MAX_STORAGE_KEY_LENGTH + 1),
    ):
        with pytest.raises(ValidationError):
            AssetCreateRequest(
                campaign_id=campaign_id,
                creator_id=creator_id,
                type=AssetType.VIDEO,
                title="Bad Key",
                storage_key=bad_key,
            )

    for bad_sha in ("A" * 64, "a" * 63, "a" * 65, "z" * 64, "not-a-hash"):
        with pytest.raises(ValidationError):
            AssetCreateRequest(
                campaign_id=campaign_id,
                creator_id=creator_id,
                type=AssetType.VIDEO,
                title="Bad Hash",
                sha256=bad_sha,
            )


def test_asset_schemas_forbid_extra_and_distinguish_null_vs_omitted() -> None:
    campaign_id = uuid.uuid4()
    creator_id = uuid.uuid4()
    for forbidden in ("id", "org_id", "created_by", "created_at", "updated_at", "extra"):
        with pytest.raises(ValidationError):
            AssetCreateRequest.model_validate(
                {
                    "campaign_id": str(campaign_id),
                    "creator_id": str(creator_id),
                    "type": "video",
                    "title": "X",
                    forbidden: str(uuid.uuid4()),
                }
            )
        with pytest.raises(ValidationError):
            AssetUpdateRequest.model_validate({"title": "Y", forbidden: str(uuid.uuid4())})

    with pytest.raises(ValidationError):
        AssetUpdateRequest.model_validate({})

    for non_null_field in ("campaign_id", "creator_id", "type", "title"):
        with pytest.raises(ValidationError):
            AssetUpdateRequest.model_validate({non_null_field: None})

    cleared = AssetUpdateRequest.model_validate(
        {
            "external_url": None,
            "storage_key": None,
            "sha256": None,
            "delivered_on": None,
            "first_published_on": None,
        }
    )
    assert cleared.model_fields_set == {
        "external_url",
        "storage_key",
        "sha256",
        "delivered_on",
        "first_published_on",
    }
    assert cleared.external_url is None
    assert cleared.delivered_on is None


# ---------------------------------------------------------------------------
# Repository scoping & no hard delete
# ---------------------------------------------------------------------------


def test_asset_repository_queries_scope_by_org_filter_and_for_update() -> None:
    conn = MagicMock(spec=Connection)
    result = MagicMock()
    result.all.return_value = []
    result.one_or_none.return_value = None
    conn.execute.return_value = result

    org_id = uuid.uuid4()
    asset_id = uuid.uuid4()
    campaign_id = uuid.uuid4()
    creator_id = uuid.uuid4()
    cursor = Cursor(created_at=datetime(2026, 12, 29, 10, 0, 0, tzinfo=UTC), id=uuid.uuid4())

    checks: list[Callable[[], Any]] = [
        lambda: repository.list_assets(conn, org_id=org_id, limit=5),
        lambda: repository.list_assets(
            conn,
            org_id=org_id,
            campaign_id=campaign_id,
            creator_id=creator_id,
            cursor=cursor,
            limit=5,
        ),
        lambda: repository.get_asset_by_id(conn, org_id=org_id, asset_id=asset_id),
        lambda: repository.get_asset_for_update(conn, org_id=org_id, asset_id=asset_id),
        lambda: repository.update_asset(
            conn, org_id=org_id, asset_id=asset_id, values={"title": "Updated"}
        ),
    ]
    for call in checks:
        conn.execute.reset_mock()
        call()
        sql, params = _compile_sql(conn.execute.call_args.args[0])
        assert "assets.org_id =" in sql
        assert org_id in params.values()

    conn.execute.reset_mock()
    repository.list_assets(
        conn,
        org_id=org_id,
        campaign_id=campaign_id,
        creator_id=creator_id,
        cursor=cursor,
        limit=7,
    )
    list_sql, list_params = _compile_sql(conn.execute.call_args.args[0])
    assert "assets.campaign_id =" in list_sql
    assert "assets.creator_id =" in list_sql
    assert "ORDER BY assets.created_at DESC, assets.id DESC" in list_sql
    assert campaign_id in list_params.values()
    assert creator_id in list_params.values()
    assert 8 in list_params.values()  # limit + 1

    conn.execute.reset_mock()
    repository.get_asset_for_update(conn, org_id=org_id, asset_id=asset_id)
    lock_sql, _ = _compile_sql(conn.execute.call_args.args[0])
    assert "FOR UPDATE" in lock_sql

    repo_deletes = [
        n
        for n in dir(repository)
        if not n.startswith("_")
        and callable(getattr(repository, n))
        and getattr(getattr(repository, n), "__module__", None) == repository.__name__
        and any(v in n.lower() for v in ("delete", "remove", "purge"))
    ]
    assert repo_deletes == ["delete_asset_agreement_link", "delete_campaign_creator_link"]


# ---------------------------------------------------------------------------
# Service business logic, tenancy, RBAC & atomic audit
# ---------------------------------------------------------------------------


def test_create_and_update_asset_authorize_and_audit_atomically() -> None:
    engine, conn = _make_engine()
    ctx = _make_context(role=Role.MANAGER)
    campaign = _campaign_rec(ctx.org.id)
    creator = _creator_rec(ctx.org.id)
    created = _asset_rec(ctx.org.id, campaign.id, creator.id)
    updated = _asset_rec(
        ctx.org.id,
        campaign.id,
        creator.id,
        id=created.id,
        title="Hero Reel Final",
        external_url=None,
        storage_key="org/reels/hero-final.mp4",
        delivered_on=date(2027, 3, 15),
        first_published_on=date(2027, 3, 1),
    )

    with (
        patch("app.modules.catalog.service.tenant_begin", wraps=tenant_begin) as mock_begin,
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.MANAGER),
        ) as mock_auth,
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=campaign),
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=creator),
        patch("app.modules.catalog.repository.create_asset", return_value=created) as mock_create,
        patch("app.modules.catalog.repository.get_asset_for_update", return_value=created),
        patch("app.modules.catalog.repository.update_asset", return_value=updated) as mock_update,
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        res_create = service.create_asset(
            engine,
            ctx,
            AssetCreateRequest(
                campaign_id=campaign.id,
                creator_id=creator.id,
                type=AssetType.VIDEO,
                title="Hero Reel 30s",
                external_url="https://cdn.example.com/reel.mp4",
                sha256=_VALID_SHA256,
                delivered_on=date(2027, 2, 15),
                first_published_on=date(2027, 3, 1),
            ),
            raw_request_id="req-asset-create",
        )
        res_update = service.update_asset(
            engine,
            ctx,
            asset_id=created.id,
            payload=AssetUpdateRequest.model_validate(
                {
                    "title": "Hero Reel Final",
                    "external_url": None,
                    "storage_key": "org/reels/hero-final.mp4",
                    "delivered_on": "2027-03-15",
                }
            ),
            raw_request_id="req-asset-update",
        )

    assert res_create.id == created.id
    assert res_update.storage_key == "org/reels/hero-final.mp4"
    assert res_update.external_url is None
    assert res_update.delivered_on == date(2027, 3, 15)
    assert res_update.first_published_on == date(2027, 3, 1)
    assert mock_begin.call_count == 2
    for call in mock_begin.call_args_list:
        assert call.args == (engine,)
        assert call.kwargs == {"org_id": ctx.org.id, "user_id": ctx.session.user_id}
    # Both tenant_begin transactions executed transaction-local set_config calls.
    set_config_calls = [
        (str(c.args[0]), c.args[1]) for c in conn.execute.call_args_list if len(c.args) >= 2
    ]
    assert set_config_calls == [
        ("SELECT set_config('app.org_id', :value, true)", {"value": str(ctx.org.id)}),
        ("SELECT set_config('app.user_id', :value, true)", {"value": str(ctx.session.user_id)}),
        ("SELECT set_config('app.org_id', :value, true)", {"value": str(ctx.org.id)}),
        ("SELECT set_config('app.user_id', :value, true)", {"value": str(ctx.session.user_id)}),
    ]

    assert mock_auth.call_count == 2
    for call in mock_auth.call_args_list:
        assert call.args == (conn, ctx, Action.EDIT_CATALOG_AND_ASSETS)

    assert mock_create.call_args.args == (conn,)
    assert mock_update.call_args.args == (conn,)
    assert mock_update.call_args.kwargs["values"] == {
        "title": "Hero Reel Final",
        "external_url": None,
        "storage_key": "org/reels/hero-final.mp4",
        "delivered_on": date(2027, 3, 15),
    }

    assert mock_audit.call_count == 2
    c0, c1 = mock_audit.call_args_list
    assert c0.args == (conn,)
    assert c0.kwargs["action"] == AuditAction.ASSET_CREATED
    assert c0.kwargs["entity_type"] == AuditEntityType.ASSET
    assert c0.kwargs["before"] is None
    assert c0.kwargs["after"]["title"] == "Hero Reel 30s"
    assert c0.kwargs["request_id"] == "req-asset-create"

    assert c1.args == (conn,)
    assert c1.kwargs["action"] == AuditAction.ASSET_UPDATED
    assert c1.kwargs["entity_type"] == AuditEntityType.ASSET
    assert c1.kwargs["before"]["external_url"] == "https://cdn.example.com/reel.mp4"
    assert c1.kwargs["after"]["storage_key"] == "org/reels/hero-final.mp4"
    assert c1.kwargs["request_id"] == "req-asset-update"


def test_asset_stale_role_denies_mutation_before_write_or_audit() -> None:
    engine, _conn = _make_engine()
    ctx = _make_context(role=Role.MANAGER)
    demoted = UserMembershipRecord(
        membership_id=ctx.membership.membership_id,
        org_id=ctx.org.id,
        org_name=ctx.org.name,
        org_timezone=ctx.org.timezone,
        org_is_demo=ctx.org.is_demo,
        org_expires_at=ctx.org.expires_at,
        role=Role.VIEWER.value,
        created_at=ctx.membership.created_at,
    )

    with (
        patch(
            "app.modules.identity.repository.get_organization_for_update",
            return_value=ctx.org,
        ),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=demoted,
        ),
        patch("app.modules.catalog.repository.create_asset") as mock_create,
        patch("app.modules.catalog.repository.update_asset") as mock_update,
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        with pytest.raises(ProblemError) as exc_create:
            service.create_asset(
                engine,
                ctx,
                AssetCreateRequest(
                    campaign_id=uuid.uuid4(),
                    creator_id=uuid.uuid4(),
                    type=AssetType.VIDEO,
                    title="Blocked",
                ),
            )
        with pytest.raises(ProblemError) as exc_update:
            service.update_asset(
                engine,
                ctx,
                asset_id=uuid.uuid4(),
                payload=AssetUpdateRequest(title="Blocked"),
            )

    assert exc_create.value.status_code == 403 and exc_create.value.code == "forbidden"
    assert exc_update.value.status_code == 403 and exc_update.value.code == "forbidden"
    mock_create.assert_not_called()
    mock_update.assert_not_called()
    mock_audit.assert_not_called()


def test_update_asset_rejects_merged_location_conflict_without_write_or_audit() -> None:
    engine, _conn = _make_engine()
    ctx = _make_context(role=Role.OWNER)
    with_url = _asset_rec(
        ctx.org.id,
        uuid.uuid4(),
        uuid.uuid4(),
        external_url="https://cdn.example.com/reel.mp4",
        storage_key=None,
    )
    with_key = _asset_rec(
        ctx.org.id,
        with_url.campaign_id,
        with_url.creator_id,
        external_url=None,
        storage_key="org/reel.mp4",
    )

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch(
            "app.modules.catalog.repository.get_asset_for_update",
            side_effect=[with_url, with_key],
        ),
        patch("app.modules.catalog.repository.update_asset") as mock_update,
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        with pytest.raises(ProblemError) as exc1:
            service.update_asset(
                engine,
                ctx,
                asset_id=with_url.id,
                payload=AssetUpdateRequest(storage_key="org/conflict.mp4"),
            )
        with pytest.raises(ProblemError) as exc2:
            service.update_asset(
                engine,
                ctx,
                asset_id=with_key.id,
                payload=AssetUpdateRequest(external_url="https://cdn.example.com/conflict.mp4"),
            )

    assert exc1.value.status_code == 422 and exc1.value.code == "invalid_asset_location"
    assert exc2.value.status_code == 422 and exc2.value.code == "invalid_asset_location"
    mock_update.assert_not_called()
    mock_audit.assert_not_called()


def test_asset_missing_or_cross_tenant_entities_return_404_without_audit() -> None:
    engine, _conn = _make_engine()
    ctx = _make_context(role=Role.OWNER)
    missing_id = uuid.uuid4()
    valid_campaign = _campaign_rec(ctx.org.id)
    existing_asset = _asset_rec(ctx.org.id, valid_campaign.id, uuid.uuid4())

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch("app.modules.catalog.repository.get_asset_by_id", return_value=None),
        patch("app.modules.catalog.repository.get_asset_for_update", return_value=None),
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=None),
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=None),
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        missing_checks: list[tuple[Callable[[], Any], str]] = [
            (lambda: service.get_asset(engine, ctx, asset_id=missing_id), "asset_not_found"),
            (
                lambda: service.update_asset(
                    engine,
                    ctx,
                    asset_id=missing_id,
                    payload=AssetUpdateRequest(title="X"),
                ),
                "asset_not_found",
            ),
            (
                lambda: service.create_asset(
                    engine,
                    ctx,
                    AssetCreateRequest(
                        campaign_id=missing_id,
                        creator_id=uuid.uuid4(),
                        type=AssetType.VIDEO,
                        title="Foreign Campaign",
                    ),
                ),
                "campaign_not_found",
            ),
        ]
        for check_fn, code in missing_checks:
            with pytest.raises(ProblemError) as exc_info:
                check_fn()
            assert exc_info.value.status_code == 404
            assert exc_info.value.code == code

        mock_audit.assert_not_called()

    # Cross-tenant creator on create and update returns 404 creator_not_found.
    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=valid_campaign),
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=None),
        patch("app.modules.catalog.repository.get_asset_for_update", return_value=existing_asset),
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        creator_checks: list[Callable[[], Any]] = [
            lambda: service.create_asset(
                engine,
                ctx,
                AssetCreateRequest(
                    campaign_id=valid_campaign.id,
                    creator_id=missing_id,
                    type=AssetType.VIDEO,
                    title="Foreign Creator",
                ),
            ),
            lambda: service.update_asset(
                engine,
                ctx,
                asset_id=existing_asset.id,
                payload=AssetUpdateRequest(creator_id=missing_id),
            ),
        ]
        for creator_fn in creator_checks:
            with pytest.raises(ProblemError) as exc_info:
                creator_fn()
            assert exc_info.value.status_code == 404
            assert exc_info.value.code == "creator_not_found"

        mock_audit.assert_not_called()


def test_list_assets_uses_tenant_connect_filters_and_cursor_pagination() -> None:
    engine, conn = _make_engine()
    ctx = _make_context(role=Role.VIEWER)
    campaign_id = uuid.uuid4()
    creator_id = uuid.uuid4()
    ts = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    a1 = _asset_rec(
        ctx.org.id,
        campaign_id,
        creator_id,
        id=uuid.UUID("00000000-0000-0000-0000-000000000002"),
        created_at=ts,
    )
    a2 = _asset_rec(
        ctx.org.id,
        campaign_id,
        creator_id,
        id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        created_at=ts,
    )

    with (
        patch("app.modules.catalog.service.tenant_connect", wraps=tenant_connect) as mock_connect,
        patch("app.modules.catalog.repository.list_assets", return_value=[a1, a2]) as mock_list,
    ):
        page = service.list_assets(
            engine,
            ctx,
            campaign_id=campaign_id,
            creator_id=creator_id,
            limit=1,
        )

    assert [item.id for item in page.items] == [a1.id]
    assert page.next_cursor is not None
    assert decode_cursor(page.next_cursor) == Cursor(created_at=ts, id=a1.id)
    assert mock_connect.call_args.args == (engine,)
    assert mock_connect.call_args.kwargs == {"org_id": ctx.org.id, "user_id": ctx.session.user_id}
    assert [(str(c.args[0]), c.args[1]) for c in conn.execute.call_args_list] == [
        ("SELECT set_config('app.org_id', :value, true)", {"value": str(ctx.org.id)}),
        ("SELECT set_config('app.user_id', :value, true)", {"value": str(ctx.session.user_id)}),
    ]
    assert mock_list.call_args.kwargs["org_id"] == ctx.org.id
    assert mock_list.call_args.kwargs["campaign_id"] == campaign_id
    assert mock_list.call_args.kwargs["creator_id"] == creator_id
    assert mock_list.call_args.kwargs["limit"] == 1


# ---------------------------------------------------------------------------
# HTTP router integration
# ---------------------------------------------------------------------------


def test_asset_routes_registered_once_without_delete_or_link_routes() -> None:
    app = create_app(
        settings=_make_settings(),
        engine=_make_engine()[0],
        startup_check=lambda _eng: None,
    )
    route_pairs: list[tuple[str, str]] = []
    for route in app.routes:
        path = getattr(route, "path", "")
        methods: set[str] = getattr(route, "methods", set())
        if path.startswith("/api/v1/assets"):
            for method in sorted(methods):
                route_pairs.append((method, path))

    assert len(route_pairs) == len(set(route_pairs)), f"Duplicate routes: {route_pairs}"
    paths = {
        path: sorted(methods.keys())
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/v1/assets")
    }
    assert paths == {
        "/api/v1/assets": ["get", "post"],
        "/api/v1/assets/{asset_id}": ["get", "patch"],
        "/api/v1/assets/{asset_id}/agreements/{agreement_id}": ["delete", "put"],
    }


def test_asset_reads_require_auth_filter_paginate_and_return_404() -> None:
    engine, _conn = _make_engine()
    raw_token, _csrf, sess, org, mem = _session_fixtures(role=Role.VIEWER)
    campaign_id = uuid.uuid4()
    creator_id = uuid.uuid4()
    ts = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    a1 = _asset_rec(
        org.id,
        campaign_id,
        creator_id,
        id=uuid.UUID("00000000-0000-0000-0000-000000000002"),
        created_at=ts,
    )
    a2 = _asset_rec(
        org.id,
        campaign_id,
        creator_id,
        id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        created_at=ts,
    )
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with TestClient(app, base_url=_ORIGIN) as client:
        for path in ("/api/v1/assets", f"/api/v1/assets/{a1.id}"):
            unauth = client.get(path, headers=_headers())
            assert unauth.status_code == 401
            assert unauth.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)

        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        cursor_in = encode_cursor(ts + timedelta(seconds=1), uuid.uuid4())
        foreign_org_id = uuid.uuid4()

        with (
            patch(
                "app.modules.identity.repository.get_active_session_by_token_hash",
                return_value=sess,
            ),
            patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
            patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
            patch("app.modules.catalog.repository.list_assets", return_value=[a1, a2]) as mock_list,
            patch("app.modules.catalog.repository.get_asset_by_id", side_effect=[a1, None]),
        ):
            r_list = client.get(
                f"/api/v1/assets?campaign_id={campaign_id}&creator_id={creator_id}"
                f"&limit=1&cursor={cursor_in}&org_id={foreign_org_id}",
                headers=_headers(),
            )
            assert r_list.status_code == 200
            assert [item["id"] for item in r_list.json()["items"]] == [str(a1.id)]
            assert decode_cursor(r_list.json()["next_cursor"]) == Cursor(created_at=ts, id=a1.id)
            assert mock_list.call_args.kwargs["org_id"] == org.id
            assert mock_list.call_args.kwargs["campaign_id"] == campaign_id
            assert mock_list.call_args.kwargs["creator_id"] == creator_id
            assert mock_list.call_args.kwargs["limit"] == 1

            for bad_lim_path in ("/api/v1/assets?limit=0", "/api/v1/assets?limit=101"):
                bad_lim = client.get(bad_lim_path, headers=_headers())
                assert bad_lim.status_code == 422
                assert bad_lim.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)

            bad_cur = client.get("/api/v1/assets?cursor=not-valid", headers=_headers())
            assert bad_cur.status_code == 400
            assert bad_cur.json()["code"] == "invalid_cursor"

            assert client.get(f"/api/v1/assets/{a1.id}", headers=_headers()).status_code == 200
            r404 = client.get(f"/api/v1/assets/{uuid.uuid4()}", headers=_headers())
            assert r404.status_code == 404
            assert r404.json()["code"] == "asset_not_found"


@pytest.mark.parametrize("role", [Role.OWNER, Role.ADMIN, Role.MANAGER])
def test_asset_post_and_patch_succeed_for_permitted_roles_and_audit(role: Role) -> None:
    engine, conn = _make_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=role)
    campaign = _campaign_rec(org.id)
    creator = _creator_rec(org.id)
    asset = _asset_rec(org.id, campaign.id, creator.id)
    asset_upd = _asset_rec(
        org.id,
        campaign.id,
        creator.id,
        id=asset.id,
        title="Updated Reel",
        delivered_on=None,
    )
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(org, role),
        ),
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=campaign),
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=creator),
        patch("app.modules.catalog.repository.create_asset", return_value=asset),
        patch("app.modules.catalog.repository.get_asset_for_update", return_value=asset),
        patch("app.modules.catalog.repository.update_asset", return_value=asset_upd),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        r_post = client.post(
            "/api/v1/assets",
            json={
                "campaign_id": str(campaign.id),
                "creator_id": str(creator.id),
                "type": "video",
                "title": "Hero Reel 30s",
                "external_url": "https://cdn.example.com/reel.mp4",
                "sha256": _VALID_SHA256,
            },
            headers=_headers(csrf=csrf, req_id="req-ac"),
        )
        assert r_post.status_code == 201
        assert r_post.json()["id"] == str(asset.id)

        r_patch = client.patch(
            f"/api/v1/assets/{asset.id}",
            json={"title": "Updated Reel", "delivered_on": None},
            headers=_headers(csrf=csrf, req_id="req-au"),
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["title"] == "Updated Reel"
        assert r_patch.json()["delivered_on"] is None

    assert mock_audit.call_count == 2
    assert mock_audit.call_args_list[0].args == (conn,)
    assert mock_audit.call_args_list[0].kwargs["action"] == AuditAction.ASSET_CREATED
    assert mock_audit.call_args_list[0].kwargs["request_id"] == "req-ac"
    assert mock_audit.call_args_list[1].args == (conn,)
    assert mock_audit.call_args_list[1].kwargs["action"] == AuditAction.ASSET_UPDATED
    assert mock_audit.call_args_list[1].kwargs["request_id"] == "req-au"


@pytest.mark.parametrize("role", [Role.RIGHTS_REVIEWER, Role.VIEWER])
def test_asset_writes_forbid_unauthorized_roles(role: Role) -> None:
    engine, _conn = _make_engine()
    raw_token, csrf, sess, _org, mem = _session_fixtures(role=role)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )
    some_id = uuid.uuid4()

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        for method, path, body in (
            (
                "POST",
                "/api/v1/assets",
                {
                    "campaign_id": str(some_id),
                    "creator_id": str(some_id),
                    "type": "video",
                    "title": "Blocked",
                },
            ),
            ("PATCH", f"/api/v1/assets/{some_id}", {"title": "Blocked"}),
        ):
            resp = client.request(method, path, json=body, headers=_headers(csrf=csrf))
            assert resp.status_code == 403
            assert resp.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
            assert resp.json()["code"] == "forbidden"
        mock_audit.assert_not_called()


def test_asset_writes_enforce_csrf_origin_and_validation() -> None:
    engine, _conn = _make_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.OWNER)
    existing = _asset_rec(
        org.id,
        uuid.uuid4(),
        uuid.uuid4(),
        external_url="https://cdn.example.com/reel.mp4",
        storage_key=None,
    )
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(org, Role.OWNER),
        ),
        patch("app.modules.catalog.repository.get_asset_for_update", return_value=existing),
        patch("app.modules.catalog.repository.update_asset") as mock_update,
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        # Unauthenticated writes -> 401.
        assert (
            client.post(
                "/api/v1/assets",
                json={
                    "campaign_id": str(uuid.uuid4()),
                    "creator_id": str(uuid.uuid4()),
                    "type": "video",
                    "title": "X",
                },
                headers=_headers(),
            ).status_code
            == 401
        )
        assert (
            client.patch(
                f"/api/v1/assets/{existing.id}",
                json={"title": "Y"},
                headers=_headers(),
            ).status_code
            == 401
        )

        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        bad_origin = client.post(
            "/api/v1/assets",
            json={
                "campaign_id": str(uuid.uuid4()),
                "creator_id": str(uuid.uuid4()),
                "type": "video",
                "title": "X",
            },
            headers=_headers(origin="https://evil.example", csrf=csrf),
        )
        assert bad_origin.status_code == 403 and bad_origin.json()["code"] == "origin_not_allowed"

        bad_csrf = client.patch(
            f"/api/v1/assets/{existing.id}",
            json={"title": "Y"},
            headers=_headers(csrf="wrong-csrf"),
        )
        assert bad_csrf.status_code == 403 and bad_csrf.json()["code"] == "csrf_invalid"

        bad_org = client.post(
            "/api/v1/assets",
            json={
                "campaign_id": str(uuid.uuid4()),
                "creator_id": str(uuid.uuid4()),
                "type": "video",
                "title": "X",
                "org_id": str(uuid.uuid4()),
            },
            headers=_headers(csrf=csrf),
        )
        assert bad_org.status_code == 422

        bad_empty = client.patch(
            f"/api/v1/assets/{existing.id}",
            json={},
            headers=_headers(csrf=csrf),
        )
        assert bad_empty.status_code == 422

        bad_sha = client.post(
            "/api/v1/assets",
            json={
                "campaign_id": str(uuid.uuid4()),
                "creator_id": str(uuid.uuid4()),
                "type": "video",
                "title": "X",
                "sha256": "A" * 64,
            },
            headers=_headers(csrf=csrf),
        )
        assert bad_sha.status_code == 422

        bad_merged_loc = client.patch(
            f"/api/v1/assets/{existing.id}",
            json={"storage_key": "org/conflict.mp4"},
            headers=_headers(csrf=csrf),
        )
        assert bad_merged_loc.status_code == 422
        assert bad_merged_loc.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
        assert bad_merged_loc.json()["code"] == "invalid_asset_location"

        mock_update.assert_not_called()
        mock_audit.assert_not_called()
