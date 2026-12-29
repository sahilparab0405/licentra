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
from app.modules.agreements import repository, service
from app.modules.agreements.repository import AgreementRecord
from app.modules.agreements.schemas import AgreementCreateRequest, AgreementStatus
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog import service as catalog_service
from app.modules.identity.permissions import Action, Role
from app.modules.identity.repository import OrganizationRecord, UserMembershipRecord
from app.modules.identity.service import ActiveOrgContext, AuthenticatedSession


def _make_engine() -> tuple[MagicMock, MagicMock, MagicMock]:
    engine = MagicMock(spec=Engine)
    conn = MagicMock(spec=Connection)
    tx = MagicMock()
    tx.is_active = True
    conn.begin.return_value = tx

    @contextmanager
    def _begin_cm():  # type: ignore[no-untyped-def]
        try:
            yield conn
        except BaseException:
            tx.rollback()
            raise
        else:
            tx.commit()

    @contextmanager
    def _connect_cm():  # type: ignore[no-untyped-def]
        yield conn

    engine.begin.side_effect = _begin_cm
    engine.connect.side_effect = _connect_cm
    return engine, conn, tx


def _make_context(*, role: Role = Role.OWNER) -> ActiveOrgContext:
    now = datetime.now(UTC)
    org = OrganizationRecord(
        id=uuid.uuid4(),
        name="Acme",
        timezone="UTC",
        is_demo=False,
        expires_at=None,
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
    sess = AuthenticatedSession(
        session_id=uuid.uuid4(),
        token_hash="h" * 64,
        user_id=uuid.uuid4(),
        email="owner@example.com",
        display_name="Owner",
        active_org_id=org.id,
        expires_at=now + timedelta(hours=1),
        csrf_token="csrf",
    )
    return ActiveOrgContext(session=sess, org=org, membership=mem, role=role)


def _agreement_rec(org_id: uuid.UUID, **overrides: Any) -> AgreementRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "brand_id": uuid.uuid4(),
        "creator_id": uuid.uuid4(),
        "campaign_id": uuid.uuid4(),
        "title": "Spring Master Deal",
        "signed_on": date(2027, 1, 15),
        "timezone": "Asia/Kolkata",
        "status": "active",
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return AgreementRecord(**data)


def _compile_sql(stmt: Any) -> tuple[str, dict[str, Any]]:
    compiled = stmt.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
    return str(compiled), dict(compiled.params)


def test_catalog_ensure_helpers_scope_by_org_and_raise_404() -> None:
    conn = MagicMock(spec=Connection)
    org_id = uuid.uuid4()
    entity_id = uuid.uuid4()

    with (
        patch("app.modules.catalog.repository.get_brand_by_id", return_value=None) as gb,
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=None) as gc,
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=None) as gcm,
    ):
        checks: tuple[tuple[Callable[[], None], str], ...] = (
            (
                lambda: catalog_service.ensure_brand_exists(
                    conn, org_id=org_id, brand_id=entity_id
                ),
                "brand_not_found",
            ),
            (
                lambda: catalog_service.ensure_creator_exists(
                    conn, org_id=org_id, creator_id=entity_id
                ),
                "creator_not_found",
            ),
            (
                lambda: catalog_service.ensure_campaign_exists(
                    conn, org_id=org_id, campaign_id=entity_id
                ),
                "campaign_not_found",
            ),
        )
        for fn, code in checks:
            with pytest.raises(ProblemError) as exc_info:
                fn()
            assert exc_info.value.status_code == 404
            assert exc_info.value.code == code

        assert gb.call_args.kwargs == {"org_id": org_id, "brand_id": entity_id}
        assert gc.call_args.kwargs == {"org_id": org_id, "creator_id": entity_id}
        assert gcm.call_args.kwargs == {"org_id": org_id, "campaign_id": entity_id}

    conn.begin.assert_not_called()
    conn.commit.assert_not_called()
    conn.rollback.assert_not_called()
    conn.close.assert_not_called()


def test_repository_queries_explicitly_scope_org_id_and_order_desc() -> None:
    conn = MagicMock(spec=Connection)
    result = MagicMock()
    result.all.return_value = []
    result.one_or_none.return_value = None
    conn.execute.return_value = result

    org_id = uuid.uuid4()
    agreement_id = uuid.uuid4()
    ts = datetime(2026, 12, 29, 10, 0, 0, tzinfo=UTC)

    repository.get_agreement_by_id(conn, org_id=org_id, agreement_id=agreement_id)
    get_sql, get_params = _compile_sql(conn.execute.call_args.args[0])
    assert "agreements.org_id =" in get_sql
    assert "agreements.id =" in get_sql
    assert org_id in get_params.values()

    repository.list_agreements(
        conn,
        org_id=org_id,
        cursor=Cursor(created_at=ts, id=agreement_id),
        limit=10,
    )
    list_sql, list_params = _compile_sql(conn.execute.call_args.args[0])
    assert "agreements.org_id =" in list_sql
    assert "(agreements.created_at, agreements.id) <" in list_sql
    assert "ORDER BY agreements.created_at DESC, agreements.id DESC" in list_sql
    assert org_id in list_params.values()
    assert 11 in list_params.values()


def test_list_and_get_agreement_pagination_and_404() -> None:
    engine, _conn, _tx = _make_engine()
    ctx = _make_context(role=Role.VIEWER)
    ts = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    a1 = _agreement_rec(
        ctx.org.id, id=uuid.UUID("00000000-0000-0000-0000-000000000002"), created_at=ts
    )
    a2 = _agreement_rec(
        ctx.org.id, id=uuid.UUID("00000000-0000-0000-0000-000000000001"), created_at=ts
    )

    with (
        patch("app.modules.agreements.repository.list_agreements", return_value=[a1, a2]) as la,
        patch("app.modules.agreements.repository.get_agreement_by_id", return_value=None) as ga,
    ):
        page = service.list_agreements(engine, ctx, limit=1)
        assert [item.id for item in page.items] == [a1.id]
        assert page.next_cursor is not None
        assert decode_cursor(page.next_cursor) == Cursor(created_at=ts, id=a1.id)
        assert la.call_args.kwargs["org_id"] == ctx.org.id

        with pytest.raises(ProblemError) as exc_info:
            service.get_agreement(engine, ctx, agreement_id=uuid.uuid4())
        assert exc_info.value.status_code == 404
        assert exc_info.value.code == "agreement_not_found"
        assert ga.call_args.kwargs["org_id"] == ctx.org.id


def test_create_agreement_validates_refs_inserts_and_audits_on_same_conn() -> None:
    engine, conn, tx = _make_engine()
    ctx = _make_context(role=Role.MANAGER)
    brand_id = uuid.uuid4()
    creator_id = uuid.uuid4()
    campaign_id = uuid.uuid4()
    created = _agreement_rec(
        ctx.org.id,
        brand_id=brand_id,
        creator_id=creator_id,
        campaign_id=campaign_id,
        title="Spring Master Deal",
        timezone="Asia/Kolkata",
        status="active",
        created_by=ctx.session.user_id,
    )
    order: list[str] = []

    def _auth_side_effect(*_a: Any, **_k: Any) -> tuple[OrganizationRecord, Role]:
        order.append("auth")
        return ctx.org, Role.MANAGER

    def _insert_side_effect(*_a: Any, **_k: Any) -> AgreementRecord:
        order.append("insert")
        return created

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            side_effect=_auth_side_effect,
        ) as mock_auth,
        patch(
            "app.modules.catalog.service.ensure_brand_exists",
            side_effect=lambda *_a, **_k: order.append("brand"),
        ) as mock_brand,
        patch(
            "app.modules.catalog.service.ensure_creator_exists",
            side_effect=lambda *_a, **_k: order.append("creator"),
        ) as mock_creator,
        patch(
            "app.modules.catalog.service.ensure_campaign_exists",
            side_effect=lambda *_a, **_k: order.append("campaign"),
        ) as mock_campaign,
        patch(
            "app.modules.agreements.repository.insert_agreement",
            side_effect=_insert_side_effect,
        ) as mock_insert,
        patch(
            "app.modules.audit.service.record_event",
            side_effect=lambda *_a, **_k: order.append("audit"),
        ) as mock_audit,
    ):
        res = service.create_agreement(
            engine,
            ctx,
            AgreementCreateRequest(
                brand_id=brand_id,
                creator_id=creator_id,
                campaign_id=campaign_id,
                title="  Spring Master Deal  ",
                signed_on=date(2027, 1, 15),
                timezone="Asia/Kolkata",
                status=AgreementStatus.ACTIVE,
            ),
            raw_request_id="req-agr-ok",
        )

    assert order == ["auth", "brand", "creator", "campaign", "insert", "audit"]
    assert res.id == created.id
    assert res.status is AgreementStatus.ACTIVE
    assert mock_auth.call_args.args == (conn, ctx, Action.EDIT_CATALOG_AND_ASSETS)
    assert mock_brand.call_args.kwargs == {"org_id": ctx.org.id, "brand_id": brand_id}
    assert mock_creator.call_args.kwargs == {"org_id": ctx.org.id, "creator_id": creator_id}
    assert mock_campaign.call_args.kwargs == {"org_id": ctx.org.id, "campaign_id": campaign_id}
    assert mock_insert.call_args.args == (conn,)
    assert mock_insert.call_args.kwargs["title"] == "Spring Master Deal"
    assert mock_insert.call_args.kwargs["status"] == "active"
    assert mock_insert.call_args.kwargs["created_by"] == ctx.session.user_id
    assert mock_audit.call_args.args == (conn,)
    assert mock_audit.call_args.kwargs["org_id"] == ctx.org.id
    assert mock_audit.call_args.kwargs["actor_id"] == ctx.session.user_id
    assert mock_audit.call_args.kwargs["action"] == AuditAction.AGREEMENT_CREATED
    assert mock_audit.call_args.kwargs["entity_type"] == AuditEntityType.AGREEMENT
    assert mock_audit.call_args.kwargs["entity_id"] == created.id
    assert mock_audit.call_args.kwargs["before"] is None
    assert mock_audit.call_args.kwargs["after"]["id"] == created.id
    assert mock_audit.call_args.kwargs["request_id"] == "req-agr-ok"
    tx.commit.assert_called_once()
    tx.rollback.assert_not_called()


def test_create_agreement_with_null_campaign_skips_campaign_lookup_and_generates_req_id() -> None:
    engine, _conn, _tx = _make_engine()
    ctx = _make_context(role=Role.OWNER)
    created = _agreement_rec(ctx.org.id, campaign_id=None)

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch("app.modules.catalog.service.ensure_brand_exists"),
        patch("app.modules.catalog.service.ensure_creator_exists"),
        patch("app.modules.catalog.service.ensure_campaign_exists") as mock_campaign,
        patch("app.modules.agreements.repository.insert_agreement", return_value=created),
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        res = service.create_agreement(
            engine,
            ctx,
            AgreementCreateRequest(
                brand_id=created.brand_id,
                creator_id=created.creator_id,
                campaign_id=None,
                title="Standing Agreement",
            ),
            raw_request_id="bad\nheader",
        )

    assert res.campaign_id is None
    mock_campaign.assert_not_called()
    assert uuid.UUID(mock_audit.call_args.kwargs["request_id"]).version == 4


@pytest.mark.parametrize(
    ("failing_helper", "code"),
    [
        ("ensure_brand_exists", "brand_not_found"),
        ("ensure_creator_exists", "creator_not_found"),
        ("ensure_campaign_exists", "campaign_not_found"),
    ],
)
def test_missing_or_cross_tenant_reference_returns_404_without_insert_or_audit(
    failing_helper: str,
    code: str,
) -> None:
    engine, _conn, tx = _make_engine()
    ctx = _make_context(role=Role.OWNER)
    payload = AgreementCreateRequest(
        brand_id=uuid.uuid4(),
        creator_id=uuid.uuid4(),
        campaign_id=uuid.uuid4(),
        title="Ref Check",
    )

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch("app.modules.catalog.service.ensure_brand_exists"),
        patch("app.modules.catalog.service.ensure_creator_exists"),
        patch("app.modules.catalog.service.ensure_campaign_exists"),
        patch(
            f"app.modules.catalog.service.{failing_helper}",
            side_effect=ProblemError(status_code=404, code=code, title="Not found"),
        ),
        patch("app.modules.agreements.repository.insert_agreement") as mock_insert,
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        with pytest.raises(ProblemError) as exc_info:
            service.create_agreement(engine, ctx, payload)

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == code
    mock_insert.assert_not_called()
    mock_audit.assert_not_called()
    tx.rollback.assert_called_once()
    tx.commit.assert_not_called()


def test_audit_failure_rolls_back_agreement_transaction() -> None:
    engine, _conn, tx = _make_engine()
    ctx = _make_context(role=Role.OWNER)
    created = _agreement_rec(ctx.org.id)

    with (
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(ctx.org, Role.OWNER),
        ),
        patch("app.modules.catalog.service.ensure_brand_exists"),
        patch("app.modules.catalog.service.ensure_creator_exists"),
        patch("app.modules.catalog.service.ensure_campaign_exists"),
        patch("app.modules.agreements.repository.insert_agreement", return_value=created),
        patch(
            "app.modules.audit.service.record_event",
            side_effect=RuntimeError("audit write failed"),
        ),
        pytest.raises(RuntimeError, match="audit write failed"),
    ):
        service.create_agreement(
            engine,
            ctx,
            AgreementCreateRequest(
                brand_id=created.brand_id,
                creator_id=created.creator_id,
                campaign_id=created.campaign_id,
                title="Rollback Deal",
            ),
        )

    tx.rollback.assert_called_once()
    tx.commit.assert_not_called()


def test_stale_role_blocks_agreement_creation_before_refs_insert_or_audit() -> None:
    engine, _conn, tx = _make_engine()
    ctx = _make_context(role=Role.MANAGER)
    demoted = UserMembershipRecord(
        membership_id=ctx.membership.membership_id,
        org_id=ctx.org.id,
        org_name=ctx.org.name,
        org_timezone=ctx.org.timezone,
        org_is_demo=False,
        org_expires_at=None,
        role=Role.VIEWER.value,
        created_at=ctx.membership.created_at,
    )

    with (
        patch("app.modules.identity.repository.get_organization_for_update", return_value=ctx.org),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=demoted),
        patch("app.modules.catalog.service.ensure_brand_exists") as mock_brand,
        patch("app.modules.agreements.repository.insert_agreement") as mock_insert,
        patch("app.modules.audit.service.record_event") as mock_audit,
    ):
        with pytest.raises(ProblemError) as exc_info:
            service.create_agreement(
                engine,
                ctx,
                AgreementCreateRequest(
                    brand_id=uuid.uuid4(),
                    creator_id=uuid.uuid4(),
                    title="Blocked",
                ),
            )

    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "forbidden"
    mock_brand.assert_not_called()
    mock_insert.assert_not_called()
    mock_audit.assert_not_called()
    tx.rollback.assert_called_once()
    tx.commit.assert_not_called()
