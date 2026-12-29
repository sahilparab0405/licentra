import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import Connection, insert, select

from app.core.pagination import DEFAULT_PAGE_LIMIT, Cursor, keyset_desc_filter
from app.modules.agreements.models import Agreement


@dataclass(frozen=True, slots=True)
class AgreementRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    brand_id: uuid.UUID
    creator_id: uuid.UUID
    campaign_id: uuid.UUID | None
    title: str
    signed_on: date | None
    timezone: str
    status: str
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


def _agreement_from_row(row: Any) -> AgreementRecord:
    return AgreementRecord(
        id=row[0],
        org_id=row[1],
        brand_id=row[2],
        creator_id=row[3],
        campaign_id=row[4],
        title=str(row[5]),
        signed_on=row[6],
        timezone=str(row[7]),
        status=str(row[8]),
        created_at=row[9],
        updated_at=row[10],
        created_by=row[11],
    )


def insert_agreement(
    conn: Connection,
    *,
    agreement_id: uuid.UUID,
    org_id: uuid.UUID,
    brand_id: uuid.UUID,
    creator_id: uuid.UUID,
    campaign_id: uuid.UUID | None,
    title: str,
    signed_on: date | None,
    timezone: str,
    status: str,
    created_by: uuid.UUID | None,
) -> AgreementRecord:
    """Insert one agreement record on the caller's open connection."""
    stmt = (
        insert(Agreement)
        .values(
            id=agreement_id,
            org_id=org_id,
            brand_id=brand_id,
            creator_id=creator_id,
            campaign_id=campaign_id,
            title=title,
            signed_on=signed_on,
            timezone=timezone,
            status=status,
            created_by=created_by,
        )
        .returning(
            Agreement.id,
            Agreement.org_id,
            Agreement.brand_id,
            Agreement.creator_id,
            Agreement.campaign_id,
            Agreement.title,
            Agreement.signed_on,
            Agreement.timezone,
            Agreement.status,
            Agreement.created_at,
            Agreement.updated_at,
            Agreement.created_by,
        )
    )
    return _agreement_from_row(conn.execute(stmt).one())


def get_agreement_by_id(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> AgreementRecord | None:
    """Fetch one agreement record explicitly scoped to ``org_id``."""
    stmt = select(
        Agreement.id,
        Agreement.org_id,
        Agreement.brand_id,
        Agreement.creator_id,
        Agreement.campaign_id,
        Agreement.title,
        Agreement.signed_on,
        Agreement.timezone,
        Agreement.status,
        Agreement.created_at,
        Agreement.updated_at,
        Agreement.created_by,
    ).where(Agreement.org_id == org_id, Agreement.id == agreement_id)
    row = conn.execute(stmt).one_or_none()
    return _agreement_from_row(row) if row is not None else None


def list_agreements(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    cursor: Cursor | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> list[AgreementRecord]:
    """List up to ``limit + 1`` agreements strictly scoped to ``org_id``."""
    stmt = select(
        Agreement.id,
        Agreement.org_id,
        Agreement.brand_id,
        Agreement.creator_id,
        Agreement.campaign_id,
        Agreement.title,
        Agreement.signed_on,
        Agreement.timezone,
        Agreement.status,
        Agreement.created_at,
        Agreement.updated_at,
        Agreement.created_by,
    ).where(Agreement.org_id == org_id)
    if cursor is not None:
        stmt = stmt.where(keyset_desc_filter(Agreement.created_at, Agreement.id, cursor))
    stmt = stmt.order_by(Agreement.created_at.desc(), Agreement.id.desc()).limit(limit + 1)
    return [_agreement_from_row(row) for row in conn.execute(stmt).all()]
