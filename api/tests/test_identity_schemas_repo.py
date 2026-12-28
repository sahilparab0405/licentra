import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy import Connection
from sqlalchemy.dialects import postgresql

from app.modules.identity import repository
from app.modules.identity.permissions import ALL_ROLES, Action, Role
from app.modules.identity.schemas import (
    AcceptInviteRequest,
    AddMemberRequest,
    AuthSessionResponse,
    AuthUserResponse,
    CreateInviteRequest,
    InviteCreatedResponse,
    MemberResponse,
    MembershipSummaryResponse,
    OrgSummaryResponse,
    RegisterRequest,
    SwitchOrgRequest,
    UpdateMemberRoleRequest,
)


def _compile_pg(stmt: object) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))  # type: ignore[attr-defined,no-untyped-call]


def test_register_request_unchanged_and_auth_session_backward_compatible() -> None:
    reg = RegisterRequest(
        email=" Alice@Example.COM ",
        display_name=" Alice ",
        password="CorrectHorseBatteryStaple!42",
    )
    assert reg.email == "alice@example.com"
    assert reg.display_name == "Alice"

    now = datetime.now(UTC)
    user = AuthUserResponse(id=uuid.uuid4(), email="alice@example.com", display_name="Alice")
    legacy = AuthSessionResponse(
        user=user,
        active_org_id=None,
        expires_at=now,
        csrf_token="csrf-123",
    )
    assert legacy.active_org is None
    assert legacy.active_role is None
    assert legacy.capabilities == []
    assert legacy.memberships == []

    org_id = uuid.uuid4()
    org = OrgSummaryResponse(
        id=org_id,
        name="Alice's workspace",
        timezone="UTC",
        is_demo=False,
    )
    enriched = AuthSessionResponse(
        user=user,
        active_org_id=org_id,
        expires_at=now,
        csrf_token="csrf-123",
        active_org=org,
        active_role=Role.OWNER,
        capabilities=[Action.RUN_CHECKS, Action.MANAGE_MEMBERS],
        memberships=[MembershipSummaryResponse(org=org, role=Role.OWNER)],
    )
    dumped = enriched.model_dump(mode="json")
    for key in ("user", "active_org_id", "expires_at", "csrf_token"):
        assert key in dumped
    assert dumped["active_role"] == "owner"
    assert dumped["capabilities"] == ["run_checks", "manage_members"]


@pytest.mark.parametrize("role", ALL_ROLES)
def test_role_schemas_accept_all_five_blueprint_roles(role: Role) -> None:
    added = AddMemberRequest(email=" Bob@Example.com ", role=role.value)  # type: ignore[arg-type]
    assert added.email == "bob@example.com"
    assert added.role is role
    assert UpdateMemberRoleRequest(role=role.value).role is role  # type: ignore[arg-type]
    assert CreateInviteRequest(role=role.value).role is role  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_role", ["", "OWNER", "superadmin", " owner "])
def test_role_schemas_reject_invalid_roles(bad_role: str) -> None:
    with pytest.raises(ValidationError):
        AddMemberRequest(email="bob@example.com", role=bad_role)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        UpdateMemberRoleRequest(role=bad_role)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        CreateInviteRequest(role=bad_role)  # type: ignore[arg-type]


def test_new_request_schemas_forbid_extra_fields_and_validate_invite_token() -> None:
    org_id = uuid.uuid4()
    assert SwitchOrgRequest(org_id=org_id).org_id == org_id
    with pytest.raises(ValidationError):
        SwitchOrgRequest(org_id=org_id, extra_field="nope")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        AddMemberRequest(email="bob@example.com", role=Role.VIEWER, org_id=org_id)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        UpdateMemberRoleRequest(role=Role.ADMIN, org_id=org_id)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        CreateInviteRequest(role=Role.MANAGER, org_id=org_id)  # type: ignore[call-arg]

    valid_token = "a" * 32
    assert AcceptInviteRequest(token=f"  {valid_token}  ").token == valid_token
    for bad_token in ("short", " " * 20, "bad token with spaces"):
        with pytest.raises(ValidationError):
            AcceptInviteRequest(token=bad_token)
    with pytest.raises(ValidationError):
        AcceptInviteRequest(token=valid_token, role=Role.OWNER)  # type: ignore[call-arg]


def test_response_schemas_exclude_sensitive_hash_fields() -> None:
    now = datetime.now(UTC)
    invite = InviteCreatedResponse(
        id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        role=Role.VIEWER,
        token="raw-once-token",
        expires_at=now + timedelta(days=7),
    )
    assert "token_hash" not in invite.model_dump()
    member = MemberResponse(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        email="bob@example.com",
        display_name="Bob",
        role=Role.MANAGER,
        created_at=now,
    )
    assert "password_hash" not in member.model_dump()


def test_repository_statements_lock_scope_and_atomically_consume() -> None:
    now = datetime.now(UTC)
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    membership_id = uuid.uuid4()
    session_id = uuid.uuid4()
    invite_id = uuid.uuid4()
    conn = MagicMock(spec=Connection)
    captured: list[str] = []

    def capture_none(stmt: object) -> MagicMock:
        captured.append(_compile_pg(stmt))
        result = MagicMock()
        result.one_or_none.return_value = None
        result.all.return_value = []
        result.scalar_one.return_value = 0
        result.rowcount = 0
        return result

    conn.execute.side_effect = capture_none

    assert repository.get_organization_for_update(conn, org_id) is None
    assert "FOR UPDATE" in captured[-1]

    assert (
        repository.get_membership_by_id_in_org(conn, membership_id=membership_id, org_id=org_id)
        is None
    )
    assert "memberships.id =" in captured[-1]
    assert "memberships.org_id =" in captured[-1]

    assert repository.get_user_membership_in_org(conn, user_id=user_id, org_id=org_id) is None
    assert "memberships.user_id =" in captured[-1]
    assert "memberships.org_id =" in captured[-1]

    assert repository.list_user_memberships(conn, user_id) == []
    assert "ORDER BY memberships.created_at ASC, memberships.id ASC" in captured[-1]

    assert repository.list_org_members(conn, org_id) == []
    assert "memberships.org_id =" in captured[-1]
    assert "ORDER BY memberships.created_at ASC, memberships.id ASC" in captured[-1]

    assert repository.count_org_owners(conn, org_id) == 0
    assert "memberships.role =" in captured[-1]

    assert (
        repository.update_membership_role(
            conn, membership_id=membership_id, org_id=org_id, role=Role.ADMIN
        )
        == 0
    )
    assert "memberships.id =" in captured[-1]
    assert "memberships.org_id =" in captured[-1]

    repository.update_session_active_org(conn, session_id=session_id, active_org_id=org_id)
    assert "UPDATE sessions SET active_org_id=" in captured[-1]

    assert repository.consume_invite_atomically(conn, token_hash="sha256-hash", now=now) is None
    consume_sql = captured[-1]
    assert "UPDATE invites SET used_at=" in consume_sql
    assert "invites.used_at IS NULL" in consume_sql
    assert "invites.expires_at >" in consume_sql
    assert "RETURNING invites.id, invites.org_id, invites.role" in consume_sql

    repository.create_invite(
        conn,
        invite_id=invite_id,
        org_id=org_id,
        token_hash="sha256-hash",
        role=Role.VIEWER,
        expires_at=now + timedelta(days=7),
        created_by=user_id,
    )
    assert "INSERT INTO invites" in captured[-1]
    assert conn.commit.call_count == 0
    assert conn.rollback.call_count == 0


def test_repository_record_mappings_for_org_membership_and_invite() -> None:
    now = datetime.now(UTC)
    org_id = uuid.uuid4()
    mem_id = uuid.uuid4()
    user_id = uuid.uuid4()
    inv_id = uuid.uuid4()
    conn = MagicMock(spec=Connection)

    res = MagicMock()
    res.one_or_none.return_value = (org_id, "Acme", "UTC", False, None)
    conn.execute.return_value = res
    org = repository.get_organization_for_update(conn, org_id)
    assert org is not None and org.id == org_id and org.name == "Acme" and org.is_demo is False

    res.one_or_none.return_value = (mem_id, org_id, "Acme", "UTC", False, None, "owner", now)
    um = repository.get_user_membership_in_org(conn, user_id=user_id, org_id=org_id)
    assert um is not None and um.membership_id == mem_id and um.role == "owner"

    res.one_or_none.return_value = (inv_id, org_id, "manager")
    inv = repository.consume_invite_atomically(conn, token_hash="h", now=now)
    assert inv is not None and inv.id == inv_id and inv.org_id == org_id and inv.role == "manager"
    assert conn.commit.call_count == 0
