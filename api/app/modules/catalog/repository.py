import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import Connection, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.pagination import DEFAULT_PAGE_LIMIT, Cursor, keyset_desc_filter
from app.modules.catalog.models import (
    Asset,
    AssetAgreement,
    Brand,
    Campaign,
    CampaignCreator,
    Creator,
)


@dataclass(frozen=True, slots=True)
class BrandRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    contact: dict[str, Any]
    notes: str | None
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class CreatorRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    handles: list[dict[str, Any]]
    contact: dict[str, Any]
    notes: str | None
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class CampaignRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    brand_id: uuid.UUID
    name: str
    start_date: date | None
    end_date: date | None
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class CampaignCreatorRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    campaign_id: uuid.UUID
    creator_id: uuid.UUID
    created_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class AssetRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    campaign_id: uuid.UUID
    creator_id: uuid.UUID
    type: str
    title: str
    external_url: str | None
    storage_key: str | None
    sha256: str | None
    delivered_on: date | None
    first_published_on: date | None
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class AssetAgreementRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    asset_id: uuid.UUID
    agreement_id: uuid.UUID
    created_at: datetime
    created_by: uuid.UUID | None


def _brand_from_row(row: Any) -> BrandRecord:
    return BrandRecord(
        id=row[0],
        org_id=row[1],
        name=str(row[2]),
        contact=dict(row[3]) if row[3] is not None else {},
        notes=str(row[4]) if row[4] is not None else None,
        created_at=row[5],
        updated_at=row[6],
        created_by=row[7],
    )


def _creator_from_row(row: Any) -> CreatorRecord:
    return CreatorRecord(
        id=row[0],
        org_id=row[1],
        name=str(row[2]),
        handles=[dict(item) for item in row[3]] if row[3] is not None else [],
        contact=dict(row[4]) if row[4] is not None else {},
        notes=str(row[5]) if row[5] is not None else None,
        created_at=row[6],
        updated_at=row[7],
        created_by=row[8],
    )


def _campaign_from_row(row: Any) -> CampaignRecord:
    return CampaignRecord(
        id=row[0],
        org_id=row[1],
        brand_id=row[2],
        name=str(row[3]),
        start_date=row[4],
        end_date=row[5],
        created_at=row[6],
        updated_at=row[7],
        created_by=row[8],
    )


# ---------------------------------------------------------------------------
# Brands (no hard delete)
# ---------------------------------------------------------------------------


def create_brand(
    conn: Connection,
    *,
    brand_id: uuid.UUID,
    org_id: uuid.UUID,
    name: str,
    contact: dict[str, Any],
    notes: str | None,
    created_by: uuid.UUID | None,
) -> BrandRecord:
    stmt = (
        insert(Brand)
        .values(
            id=brand_id,
            org_id=org_id,
            name=name,
            contact=contact,
            notes=notes,
            created_by=created_by,
        )
        .returning(
            Brand.id,
            Brand.org_id,
            Brand.name,
            Brand.contact,
            Brand.notes,
            Brand.created_at,
            Brand.updated_at,
            Brand.created_by,
        )
    )
    return _brand_from_row(conn.execute(stmt).one())


def get_brand_by_id(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    brand_id: uuid.UUID,
) -> BrandRecord | None:
    stmt = select(
        Brand.id,
        Brand.org_id,
        Brand.name,
        Brand.contact,
        Brand.notes,
        Brand.created_at,
        Brand.updated_at,
        Brand.created_by,
    ).where(Brand.org_id == org_id, Brand.id == brand_id)
    row = conn.execute(stmt).one_or_none()
    return _brand_from_row(row) if row is not None else None


def get_brand_for_update(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    brand_id: uuid.UUID,
) -> BrandRecord | None:
    stmt = (
        select(
            Brand.id,
            Brand.org_id,
            Brand.name,
            Brand.contact,
            Brand.notes,
            Brand.created_at,
            Brand.updated_at,
            Brand.created_by,
        )
        .where(Brand.org_id == org_id, Brand.id == brand_id)
        .with_for_update()
    )
    row = conn.execute(stmt).one_or_none()
    return _brand_from_row(row) if row is not None else None


def list_brands(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    cursor: Cursor | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> list[BrandRecord]:
    stmt = select(
        Brand.id,
        Brand.org_id,
        Brand.name,
        Brand.contact,
        Brand.notes,
        Brand.created_at,
        Brand.updated_at,
        Brand.created_by,
    ).where(Brand.org_id == org_id)
    if cursor is not None:
        stmt = stmt.where(keyset_desc_filter(Brand.created_at, Brand.id, cursor))
    stmt = stmt.order_by(Brand.created_at.desc(), Brand.id.desc()).limit(limit + 1)
    return [_brand_from_row(row) for row in conn.execute(stmt).all()]


def update_brand(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    brand_id: uuid.UUID,
    values: dict[str, Any],
) -> BrandRecord | None:
    update_values = {**values, "updated_at": func.now()}
    stmt = (
        update(Brand)
        .where(Brand.org_id == org_id, Brand.id == brand_id)
        .values(**update_values)
        .returning(
            Brand.id,
            Brand.org_id,
            Brand.name,
            Brand.contact,
            Brand.notes,
            Brand.created_at,
            Brand.updated_at,
            Brand.created_by,
        )
    )
    row = conn.execute(stmt).one_or_none()
    return _brand_from_row(row) if row is not None else None


# ---------------------------------------------------------------------------
# Creators (no hard delete)
# ---------------------------------------------------------------------------


def create_creator(
    conn: Connection,
    *,
    creator_id: uuid.UUID,
    org_id: uuid.UUID,
    name: str,
    handles: list[dict[str, Any]],
    contact: dict[str, Any],
    notes: str | None,
    created_by: uuid.UUID | None,
) -> CreatorRecord:
    stmt = (
        insert(Creator)
        .values(
            id=creator_id,
            org_id=org_id,
            name=name,
            handles=handles,
            contact=contact,
            notes=notes,
            created_by=created_by,
        )
        .returning(
            Creator.id,
            Creator.org_id,
            Creator.name,
            Creator.handles,
            Creator.contact,
            Creator.notes,
            Creator.created_at,
            Creator.updated_at,
            Creator.created_by,
        )
    )
    return _creator_from_row(conn.execute(stmt).one())


def get_creator_by_id(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    creator_id: uuid.UUID,
) -> CreatorRecord | None:
    stmt = select(
        Creator.id,
        Creator.org_id,
        Creator.name,
        Creator.handles,
        Creator.contact,
        Creator.notes,
        Creator.created_at,
        Creator.updated_at,
        Creator.created_by,
    ).where(Creator.org_id == org_id, Creator.id == creator_id)
    row = conn.execute(stmt).one_or_none()
    return _creator_from_row(row) if row is not None else None


def get_creator_for_update(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    creator_id: uuid.UUID,
) -> CreatorRecord | None:
    stmt = (
        select(
            Creator.id,
            Creator.org_id,
            Creator.name,
            Creator.handles,
            Creator.contact,
            Creator.notes,
            Creator.created_at,
            Creator.updated_at,
            Creator.created_by,
        )
        .where(Creator.org_id == org_id, Creator.id == creator_id)
        .with_for_update()
    )
    row = conn.execute(stmt).one_or_none()
    return _creator_from_row(row) if row is not None else None


def list_creators(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    cursor: Cursor | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> list[CreatorRecord]:
    stmt = select(
        Creator.id,
        Creator.org_id,
        Creator.name,
        Creator.handles,
        Creator.contact,
        Creator.notes,
        Creator.created_at,
        Creator.updated_at,
        Creator.created_by,
    ).where(Creator.org_id == org_id)
    if cursor is not None:
        stmt = stmt.where(keyset_desc_filter(Creator.created_at, Creator.id, cursor))
    stmt = stmt.order_by(Creator.created_at.desc(), Creator.id.desc()).limit(limit + 1)
    return [_creator_from_row(row) for row in conn.execute(stmt).all()]


def update_creator(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    creator_id: uuid.UUID,
    values: dict[str, Any],
) -> CreatorRecord | None:
    update_values = {**values, "updated_at": func.now()}
    stmt = (
        update(Creator)
        .where(Creator.org_id == org_id, Creator.id == creator_id)
        .values(**update_values)
        .returning(
            Creator.id,
            Creator.org_id,
            Creator.name,
            Creator.handles,
            Creator.contact,
            Creator.notes,
            Creator.created_at,
            Creator.updated_at,
            Creator.created_by,
        )
    )
    row = conn.execute(stmt).one_or_none()
    return _creator_from_row(row) if row is not None else None


# ---------------------------------------------------------------------------
# Campaigns (no hard delete)
# ---------------------------------------------------------------------------


def create_campaign(
    conn: Connection,
    *,
    campaign_id: uuid.UUID,
    org_id: uuid.UUID,
    brand_id: uuid.UUID,
    name: str,
    start_date: date | None,
    end_date: date | None,
    created_by: uuid.UUID | None,
) -> CampaignRecord:
    stmt = (
        insert(Campaign)
        .values(
            id=campaign_id,
            org_id=org_id,
            brand_id=brand_id,
            name=name,
            start_date=start_date,
            end_date=end_date,
            created_by=created_by,
        )
        .returning(
            Campaign.id,
            Campaign.org_id,
            Campaign.brand_id,
            Campaign.name,
            Campaign.start_date,
            Campaign.end_date,
            Campaign.created_at,
            Campaign.updated_at,
            Campaign.created_by,
        )
    )
    return _campaign_from_row(conn.execute(stmt).one())


def get_campaign_by_id(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    campaign_id: uuid.UUID,
) -> CampaignRecord | None:
    stmt = select(
        Campaign.id,
        Campaign.org_id,
        Campaign.brand_id,
        Campaign.name,
        Campaign.start_date,
        Campaign.end_date,
        Campaign.created_at,
        Campaign.updated_at,
        Campaign.created_by,
    ).where(Campaign.org_id == org_id, Campaign.id == campaign_id)
    row = conn.execute(stmt).one_or_none()
    return _campaign_from_row(row) if row is not None else None


def get_campaign_for_update(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    campaign_id: uuid.UUID,
) -> CampaignRecord | None:
    stmt = (
        select(
            Campaign.id,
            Campaign.org_id,
            Campaign.brand_id,
            Campaign.name,
            Campaign.start_date,
            Campaign.end_date,
            Campaign.created_at,
            Campaign.updated_at,
            Campaign.created_by,
        )
        .where(Campaign.org_id == org_id, Campaign.id == campaign_id)
        .with_for_update()
    )
    row = conn.execute(stmt).one_or_none()
    return _campaign_from_row(row) if row is not None else None


def list_campaigns(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    brand_id: uuid.UUID | None = None,
    cursor: Cursor | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> list[CampaignRecord]:
    stmt = select(
        Campaign.id,
        Campaign.org_id,
        Campaign.brand_id,
        Campaign.name,
        Campaign.start_date,
        Campaign.end_date,
        Campaign.created_at,
        Campaign.updated_at,
        Campaign.created_by,
    ).where(Campaign.org_id == org_id)
    if brand_id is not None:
        stmt = stmt.where(Campaign.brand_id == brand_id)
    if cursor is not None:
        stmt = stmt.where(keyset_desc_filter(Campaign.created_at, Campaign.id, cursor))
    stmt = stmt.order_by(Campaign.created_at.desc(), Campaign.id.desc()).limit(limit + 1)
    return [_campaign_from_row(row) for row in conn.execute(stmt).all()]


def update_campaign(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    campaign_id: uuid.UUID,
    values: dict[str, Any],
) -> CampaignRecord | None:
    update_values = {**values, "updated_at": func.now()}
    stmt = (
        update(Campaign)
        .where(Campaign.org_id == org_id, Campaign.id == campaign_id)
        .values(**update_values)
        .returning(
            Campaign.id,
            Campaign.org_id,
            Campaign.brand_id,
            Campaign.name,
            Campaign.start_date,
            Campaign.end_date,
            Campaign.created_at,
            Campaign.updated_at,
            Campaign.created_by,
        )
    )
    row = conn.execute(stmt).one_or_none()
    return _campaign_from_row(row) if row is not None else None


# ---------------------------------------------------------------------------
# Campaign-creator links (audited link/unlink)
# ---------------------------------------------------------------------------


def _campaign_creator_from_row(row: Any) -> CampaignCreatorRecord:
    return CampaignCreatorRecord(
        id=row[0],
        org_id=row[1],
        campaign_id=row[2],
        creator_id=row[3],
        created_at=row[4],
        created_by=row[5],
    )


def insert_campaign_creator_if_absent(
    conn: Connection,
    *,
    link_id: uuid.UUID,
    org_id: uuid.UUID,
    campaign_id: uuid.UUID,
    creator_id: uuid.UUID,
    created_by: uuid.UUID | None,
) -> CampaignCreatorRecord | None:
    """Insert a campaign-creator link idempotently; return None on unique conflict."""
    stmt = (
        pg_insert(CampaignCreator)
        .values(
            id=link_id,
            org_id=org_id,
            campaign_id=campaign_id,
            creator_id=creator_id,
            created_by=created_by,
        )
        .on_conflict_do_nothing(constraint="uq_campaign_creators_org_campaign_creator")
        .returning(
            CampaignCreator.id,
            CampaignCreator.org_id,
            CampaignCreator.campaign_id,
            CampaignCreator.creator_id,
            CampaignCreator.created_at,
            CampaignCreator.created_by,
        )
    )
    row = conn.execute(stmt).one_or_none()
    return _campaign_creator_from_row(row) if row is not None else None


def get_campaign_creator_link(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    campaign_id: uuid.UUID,
    creator_id: uuid.UUID,
) -> CampaignCreatorRecord | None:
    stmt = select(
        CampaignCreator.id,
        CampaignCreator.org_id,
        CampaignCreator.campaign_id,
        CampaignCreator.creator_id,
        CampaignCreator.created_at,
        CampaignCreator.created_by,
    ).where(
        CampaignCreator.org_id == org_id,
        CampaignCreator.campaign_id == campaign_id,
        CampaignCreator.creator_id == creator_id,
    )
    row = conn.execute(stmt).one_or_none()
    return _campaign_creator_from_row(row) if row is not None else None


def delete_campaign_creator_link(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    campaign_id: uuid.UUID,
    creator_id: uuid.UUID,
) -> CampaignCreatorRecord | None:
    """Delete one org-scoped campaign-creator link and return it, or None if absent."""
    stmt = (
        delete(CampaignCreator)
        .where(
            CampaignCreator.org_id == org_id,
            CampaignCreator.campaign_id == campaign_id,
            CampaignCreator.creator_id == creator_id,
        )
        .returning(
            CampaignCreator.id,
            CampaignCreator.org_id,
            CampaignCreator.campaign_id,
            CampaignCreator.creator_id,
            CampaignCreator.created_at,
            CampaignCreator.created_by,
        )
    )
    row = conn.execute(stmt).one_or_none()
    return _campaign_creator_from_row(row) if row is not None else None


def list_creators_for_campaign(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    campaign_id: uuid.UUID,
) -> list[CreatorRecord]:
    stmt = (
        select(
            Creator.id,
            Creator.org_id,
            Creator.name,
            Creator.handles,
            Creator.contact,
            Creator.notes,
            Creator.created_at,
            Creator.updated_at,
            Creator.created_by,
        )
        .join(
            CampaignCreator,
            (Creator.org_id == CampaignCreator.org_id) & (Creator.id == CampaignCreator.creator_id),
        )
        .where(
            CampaignCreator.org_id == org_id,
            CampaignCreator.campaign_id == campaign_id,
            Creator.org_id == org_id,
        )
        .order_by(CampaignCreator.created_at.desc(), CampaignCreator.id.desc())
    )
    return [_creator_from_row(row) for row in conn.execute(stmt).all()]


# ---------------------------------------------------------------------------
# Assets (no hard delete)
# ---------------------------------------------------------------------------


def _asset_from_row(row: Any) -> AssetRecord:
    return AssetRecord(
        id=row[0],
        org_id=row[1],
        campaign_id=row[2],
        creator_id=row[3],
        type=str(row[4]),
        title=str(row[5]),
        external_url=str(row[6]) if row[6] is not None else None,
        storage_key=str(row[7]) if row[7] is not None else None,
        sha256=str(row[8]) if row[8] is not None else None,
        delivered_on=row[9],
        first_published_on=row[10],
        created_at=row[11],
        updated_at=row[12],
        created_by=row[13],
    )


_ASSET_COLUMNS = (
    Asset.id,
    Asset.org_id,
    Asset.campaign_id,
    Asset.creator_id,
    Asset.type,
    Asset.title,
    Asset.external_url,
    Asset.storage_key,
    Asset.sha256,
    Asset.delivered_on,
    Asset.first_published_on,
    Asset.created_at,
    Asset.updated_at,
    Asset.created_by,
)


def create_asset(
    conn: Connection,
    *,
    asset_id: uuid.UUID,
    org_id: uuid.UUID,
    campaign_id: uuid.UUID,
    creator_id: uuid.UUID,
    asset_type: str,
    title: str,
    external_url: str | None,
    storage_key: str | None,
    sha256: str | None,
    delivered_on: date | None,
    first_published_on: date | None,
    created_by: uuid.UUID | None,
) -> AssetRecord:
    stmt = (
        insert(Asset)
        .values(
            id=asset_id,
            org_id=org_id,
            campaign_id=campaign_id,
            creator_id=creator_id,
            type=asset_type,
            title=title,
            external_url=external_url,
            storage_key=storage_key,
            sha256=sha256,
            delivered_on=delivered_on,
            first_published_on=first_published_on,
            created_by=created_by,
        )
        .returning(*_ASSET_COLUMNS)
    )
    return _asset_from_row(conn.execute(stmt).one())


def get_asset_by_id(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    asset_id: uuid.UUID,
) -> AssetRecord | None:
    stmt = select(*_ASSET_COLUMNS).where(Asset.org_id == org_id, Asset.id == asset_id)
    row = conn.execute(stmt).one_or_none()
    return _asset_from_row(row) if row is not None else None


def get_asset_for_update(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    asset_id: uuid.UUID,
) -> AssetRecord | None:
    stmt = (
        select(*_ASSET_COLUMNS)
        .where(Asset.org_id == org_id, Asset.id == asset_id)
        .with_for_update()
    )
    row = conn.execute(stmt).one_or_none()
    return _asset_from_row(row) if row is not None else None


def list_assets(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    campaign_id: uuid.UUID | None = None,
    creator_id: uuid.UUID | None = None,
    cursor: Cursor | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> list[AssetRecord]:
    stmt = select(*_ASSET_COLUMNS).where(Asset.org_id == org_id)
    if campaign_id is not None:
        stmt = stmt.where(Asset.campaign_id == campaign_id)
    if creator_id is not None:
        stmt = stmt.where(Asset.creator_id == creator_id)
    if cursor is not None:
        stmt = stmt.where(keyset_desc_filter(Asset.created_at, Asset.id, cursor))
    stmt = stmt.order_by(Asset.created_at.desc(), Asset.id.desc()).limit(limit + 1)
    return [_asset_from_row(row) for row in conn.execute(stmt).all()]


def update_asset(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    asset_id: uuid.UUID,
    values: dict[str, Any],
) -> AssetRecord | None:
    update_values = {**values, "updated_at": func.now()}
    stmt = (
        update(Asset)
        .where(Asset.org_id == org_id, Asset.id == asset_id)
        .values(**update_values)
        .returning(*_ASSET_COLUMNS)
    )
    row = conn.execute(stmt).one_or_none()
    return _asset_from_row(row) if row is not None else None


# ---------------------------------------------------------------------------
# Asset-agreement links (audited link/unlink)
# ---------------------------------------------------------------------------


def _asset_agreement_from_row(row: Any) -> AssetAgreementRecord:
    return AssetAgreementRecord(
        id=row[0],
        org_id=row[1],
        asset_id=row[2],
        agreement_id=row[3],
        created_at=row[4],
        created_by=row[5],
    )


_ASSET_AGREEMENT_COLUMNS = (
    AssetAgreement.id,
    AssetAgreement.org_id,
    AssetAgreement.asset_id,
    AssetAgreement.agreement_id,
    AssetAgreement.created_at,
    AssetAgreement.created_by,
)


def insert_asset_agreement_if_absent(
    conn: Connection,
    *,
    link_id: uuid.UUID,
    org_id: uuid.UUID,
    asset_id: uuid.UUID,
    agreement_id: uuid.UUID,
    created_by: uuid.UUID | None,
) -> AssetAgreementRecord | None:
    """Insert an asset-agreement link idempotently; return None on unique conflict."""
    stmt = (
        pg_insert(AssetAgreement)
        .values(
            id=link_id,
            org_id=org_id,
            asset_id=asset_id,
            agreement_id=agreement_id,
            created_by=created_by,
        )
        .on_conflict_do_nothing(constraint="uq_asset_agreements_org_asset_agreement")
        .returning(*_ASSET_AGREEMENT_COLUMNS)
    )
    row = conn.execute(stmt).one_or_none()
    return _asset_agreement_from_row(row) if row is not None else None


def get_asset_agreement_link(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    asset_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> AssetAgreementRecord | None:
    stmt = select(*_ASSET_AGREEMENT_COLUMNS).where(
        AssetAgreement.org_id == org_id,
        AssetAgreement.asset_id == asset_id,
        AssetAgreement.agreement_id == agreement_id,
    )
    row = conn.execute(stmt).one_or_none()
    return _asset_agreement_from_row(row) if row is not None else None


def delete_asset_agreement_link(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    asset_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> AssetAgreementRecord | None:
    """Delete one org-scoped asset-agreement link and return it, or None if absent."""
    stmt = (
        delete(AssetAgreement)
        .where(
            AssetAgreement.org_id == org_id,
            AssetAgreement.asset_id == asset_id,
            AssetAgreement.agreement_id == agreement_id,
        )
        .returning(*_ASSET_AGREEMENT_COLUMNS)
    )
    row = conn.execute(stmt).one_or_none()
    return _asset_agreement_from_row(row) if row is not None else None
