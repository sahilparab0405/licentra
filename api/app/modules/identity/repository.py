import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, func, insert, select, text, update

from app.modules.identity.models import Invite, Membership, Organization, Session, User
from app.modules.identity.permissions import Role


@dataclass(frozen=True, slots=True)
class UserRecord:
    id: uuid.UUID
    email: str
    display_name: str
    password_hash: str
    is_active: bool


@dataclass(frozen=True, slots=True)
class ActiveSessionRecord:
    session_id: uuid.UUID
    token_hash: str
    active_org_id: uuid.UUID | None
    expires_at: datetime
    user_id: uuid.UUID
    email: str
    display_name: str
    is_active: bool


@dataclass(frozen=True, slots=True)
class OrganizationRecord:
    id: uuid.UUID
    name: str
    timezone: str
    is_demo: bool
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class UserMembershipRecord:
    membership_id: uuid.UUID
    org_id: uuid.UUID
    org_name: str
    org_timezone: str
    org_is_demo: bool
    org_expires_at: datetime | None
    role: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MembershipRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    user_id: uuid.UUID
    role: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MemberDetailRecord:
    id: uuid.UUID
    user_id: uuid.UUID
    email: str
    display_name: str
    role: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ConsumedInviteRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    role: str


def get_user_by_email(conn: Connection, email: str) -> UserRecord | None:
    stmt = select(
        User.id,
        User.email,
        User.display_name,
        User.password_hash,
        User.is_active,
    ).where(User.email == email)
    row = conn.execute(stmt).one_or_none()
    if row is None:
        return None
    return UserRecord(
        id=row[0],
        email=str(row[1]),
        display_name=str(row[2]),
        password_hash=str(row[3]),
        is_active=bool(row[4]),
    )


def create_user(
    conn: Connection,
    *,
    user_id: uuid.UUID,
    email: str,
    display_name: str,
    password_hash: str,
) -> None:
    conn.execute(
        insert(User).values(
            id=user_id,
            email=email,
            display_name=display_name,
            password_hash=password_hash,
        )
    )


def update_user_password_hash(
    conn: Connection,
    *,
    user_id: uuid.UUID,
    password_hash: str,
    updated_at: datetime,
) -> None:
    conn.execute(
        update(User)
        .where(User.id == user_id)
        .values(password_hash=password_hash, updated_at=updated_at)
    )


def create_session(
    conn: Connection,
    *,
    session_id: uuid.UUID,
    user_id: uuid.UUID,
    token_hash: str,
    expires_at: datetime,
) -> None:
    conn.execute(
        insert(Session).values(
            id=session_id,
            user_id=user_id,
            token_hash=token_hash,
            active_org_id=None,
            expires_at=expires_at,
        )
    )


def get_active_session_by_token_hash(
    conn: Connection,
    *,
    token_hash: str,
    now: datetime,
) -> ActiveSessionRecord | None:
    stmt = (
        select(
            Session.id,
            Session.token_hash,
            Session.active_org_id,
            Session.expires_at,
            User.id,
            User.email,
            User.display_name,
            User.is_active,
        )
        .join(User, User.id == Session.user_id)
        .where(
            Session.token_hash == token_hash,
            Session.revoked_at.is_(None),
            Session.expires_at > now,
        )
    )
    row = conn.execute(stmt).one_or_none()
    if row is None:
        return None
    return ActiveSessionRecord(
        session_id=row[0],
        token_hash=str(row[1]),
        active_org_id=row[2],
        expires_at=row[3],
        user_id=row[4],
        email=str(row[5]),
        display_name=str(row[6]),
        is_active=bool(row[7]),
    )


def revoke_session(conn: Connection, *, session_id: uuid.UUID, revoked_at: datetime) -> None:
    conn.execute(
        update(Session)
        .where(Session.id == session_id, Session.revoked_at.is_(None))
        .values(revoked_at=revoked_at)
    )


def create_organization(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    name: str,
    timezone: str = "UTC",
    is_demo: bool = False,
    expires_at: datetime | None = None,
    created_by: uuid.UUID | None = None,
) -> None:
    conn.execute(
        insert(Organization).values(
            id=org_id,
            name=name,
            timezone=timezone,
            is_demo=is_demo,
            expires_at=expires_at,
            created_by=created_by,
        )
    )


def get_organization_for_update(conn: Connection, org_id: uuid.UUID) -> OrganizationRecord | None:
    stmt = (
        select(
            Organization.id,
            Organization.name,
            Organization.timezone,
            Organization.is_demo,
            Organization.expires_at,
        )
        .where(Organization.id == org_id)
        .with_for_update()
    )
    row = conn.execute(stmt).one_or_none()
    if row is None:
        return None
    return OrganizationRecord(
        id=row[0],
        name=str(row[1]),
        timezone=str(row[2]),
        is_demo=bool(row[3]),
        expires_at=row[4],
    )


def create_membership(
    conn: Connection,
    *,
    membership_id: uuid.UUID,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    role: Role | str,
    created_by: uuid.UUID | None = None,
) -> None:
    role_value = role.value if isinstance(role, Role) else role
    conn.execute(
        insert(Membership).values(
            id=membership_id,
            org_id=org_id,
            user_id=user_id,
            role=role_value,
            created_by=created_by,
        )
    )


def list_user_memberships(conn: Connection, user_id: uuid.UUID) -> list[UserMembershipRecord]:
    stmt = (
        select(
            Membership.id,
            Organization.id,
            Organization.name,
            Organization.timezone,
            Organization.is_demo,
            Organization.expires_at,
            Membership.role,
            Membership.created_at,
        )
        .join(Organization, Organization.id == Membership.org_id)
        .where(Membership.user_id == user_id)
        .order_by(Membership.created_at.asc(), Membership.id.asc())
    )
    return [
        UserMembershipRecord(
            membership_id=row[0],
            org_id=row[1],
            org_name=str(row[2]),
            org_timezone=str(row[3]),
            org_is_demo=bool(row[4]),
            org_expires_at=row[5],
            role=str(row[6]),
            created_at=row[7],
        )
        for row in conn.execute(stmt).all()
    ]


def get_user_membership_in_org(
    conn: Connection,
    *,
    user_id: uuid.UUID,
    org_id: uuid.UUID,
) -> UserMembershipRecord | None:
    stmt = (
        select(
            Membership.id,
            Organization.id,
            Organization.name,
            Organization.timezone,
            Organization.is_demo,
            Organization.expires_at,
            Membership.role,
            Membership.created_at,
        )
        .join(Organization, Organization.id == Membership.org_id)
        .where(Membership.user_id == user_id, Membership.org_id == org_id)
    )
    row = conn.execute(stmt).one_or_none()
    if row is None:
        return None
    return UserMembershipRecord(
        membership_id=row[0],
        org_id=row[1],
        org_name=str(row[2]),
        org_timezone=str(row[3]),
        org_is_demo=bool(row[4]),
        org_expires_at=row[5],
        role=str(row[6]),
        created_at=row[7],
    )


def list_org_members(conn: Connection, org_id: uuid.UUID) -> list[MemberDetailRecord]:
    stmt = (
        select(
            Membership.id,
            User.id,
            User.email,
            User.display_name,
            Membership.role,
            Membership.created_at,
        )
        .join(User, User.id == Membership.user_id)
        .where(Membership.org_id == org_id)
        .order_by(Membership.created_at.asc(), Membership.id.asc())
    )
    return [
        MemberDetailRecord(
            id=row[0],
            user_id=row[1],
            email=str(row[2]),
            display_name=str(row[3]),
            role=str(row[4]),
            created_at=row[5],
        )
        for row in conn.execute(stmt).all()
    ]


def get_membership_by_id_in_org(
    conn: Connection,
    *,
    membership_id: uuid.UUID,
    org_id: uuid.UUID,
) -> MembershipRecord | None:
    stmt = select(
        Membership.id,
        Membership.org_id,
        Membership.user_id,
        Membership.role,
        Membership.created_at,
    ).where(Membership.id == membership_id, Membership.org_id == org_id)
    row = conn.execute(stmt).one_or_none()
    if row is None:
        return None
    return MembershipRecord(
        id=row[0],
        org_id=row[1],
        user_id=row[2],
        role=str(row[3]),
        created_at=row[4],
    )


def count_org_owners(conn: Connection, org_id: uuid.UUID) -> int:
    stmt = select(func.count(Membership.id)).where(
        Membership.org_id == org_id,
        Membership.role == Role.OWNER.value,
    )
    return int(conn.execute(stmt).scalar_one())


def update_membership_role(
    conn: Connection,
    *,
    membership_id: uuid.UUID,
    org_id: uuid.UUID,
    role: Role | str,
) -> int:
    role_value = role.value if isinstance(role, Role) else role
    result = conn.execute(
        update(Membership)
        .where(Membership.id == membership_id, Membership.org_id == org_id)
        .values(role=role_value)
    )
    return int(result.rowcount or 0)


def update_session_active_org(
    conn: Connection,
    *,
    session_id: uuid.UUID,
    active_org_id: uuid.UUID | None,
) -> None:
    conn.execute(
        update(Session).where(Session.id == session_id).values(active_org_id=active_org_id)
    )


def create_invite(
    conn: Connection,
    *,
    invite_id: uuid.UUID,
    org_id: uuid.UUID,
    token_hash: str,
    role: Role | str,
    expires_at: datetime,
    created_by: uuid.UUID | None = None,
) -> None:
    role_value = role.value if isinstance(role, Role) else role
    conn.execute(
        insert(Invite).values(
            id=invite_id,
            org_id=org_id,
            token_hash=token_hash,
            role=role_value,
            expires_at=expires_at,
            created_by=created_by,
        )
    )


def lookup_invite_org_id_by_token_hash(
    conn: Connection,
    *,
    token_hash: str,
) -> uuid.UUID | None:
    stmt = text("SELECT org_id FROM public.lookup_invite_by_token_hash(:token_hash)")
    value = conn.execute(stmt, {"token_hash": token_hash}).scalar_one_or_none()
    if value is None:
        return None
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def consume_invite_atomically(
    conn: Connection,
    *,
    token_hash: str,
    now: datetime,
) -> ConsumedInviteRecord | None:
    stmt = (
        update(Invite)
        .where(
            Invite.token_hash == token_hash,
            Invite.used_at.is_(None),
            Invite.expires_at > now,
        )
        .values(used_at=now)
        .returning(Invite.id, Invite.org_id, Invite.role)
    )
    row = conn.execute(stmt).one_or_none()
    if row is None:
        return None
    return ConsumedInviteRecord(id=row[0], org_id=row[1], role=str(row[2]))
