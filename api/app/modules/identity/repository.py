import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, insert, select, update

from app.modules.identity.models import Session, User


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
