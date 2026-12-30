import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

_CAMPAIGN_DATE_RANGE_CHECK_SQL = "start_date IS NULL OR end_date IS NULL OR end_date >= start_date"


class Brand(Base):
    """Tenant-scoped advertiser brand record."""

    __tablename__ = "brands"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_brands_org_id"),
        CheckConstraint("jsonb_typeof(contact) = 'object'", name="ck_brands_contact_is_object"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", name="fk_brands_org_id_organizations", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    contact: Mapped[dict[str, Any]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_brands_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )

    campaigns: Mapped[list["Campaign"]] = relationship(
        back_populates="brand",
        primaryjoin="and_(Brand.org_id == Campaign.org_id, Brand.id == Campaign.brand_id)",
        foreign_keys="[Campaign.org_id, Campaign.brand_id]",
    )


class Creator(Base):
    """Tenant-scoped creator/talent record with structured JSONB handles and contact info."""

    __tablename__ = "creators"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_creators_org_id"),
        CheckConstraint("jsonb_typeof(handles) = 'array'", name="ck_creators_handles_is_array"),
        CheckConstraint("jsonb_typeof(contact) = 'object'", name="ck_creators_contact_is_object"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", name="fk_creators_org_id_organizations", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    handles: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    contact: Mapped[dict[str, Any]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_creators_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )

    campaign_links: Mapped[list["CampaignCreator"]] = relationship(
        back_populates="creator",
        primaryjoin=(
            "and_(Creator.org_id == CampaignCreator.org_id, "
            "Creator.id == CampaignCreator.creator_id)"
        ),
        foreign_keys="[CampaignCreator.org_id, CampaignCreator.creator_id]",
        overlaps="campaign,creator_links",
    )


class Campaign(Base):
    """Tenant-scoped campaign belonging to a same-org brand."""

    __tablename__ = "campaigns"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_campaigns_org_id"),
        ForeignKeyConstraint(
            ["org_id", "brand_id"],
            ["brands.org_id", "brands.id"],
            name="fk_campaigns_org_brand",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_CAMPAIGN_DATE_RANGE_CHECK_SQL, name="ck_campaigns_date_range"),
        Index("ix_campaigns_org_brand", "org_id", "brand_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id", name="fk_campaigns_org_id_organizations", ondelete="CASCADE"
        ),
        nullable=False,
    )
    brand_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_campaigns_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )

    brand: Mapped[Brand] = relationship(
        back_populates="campaigns",
        primaryjoin="and_(Campaign.org_id == Brand.org_id, Campaign.brand_id == Brand.id)",
        foreign_keys="[Campaign.org_id, Campaign.brand_id]",
    )
    creator_links: Mapped[list["CampaignCreator"]] = relationship(
        back_populates="campaign",
        primaryjoin=(
            "and_(Campaign.org_id == CampaignCreator.org_id, "
            "Campaign.id == CampaignCreator.campaign_id)"
        ),
        foreign_keys="[CampaignCreator.org_id, CampaignCreator.campaign_id]",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="campaign_links,creator",
    )


class CampaignCreator(Base):
    """Tenant-scoped link between a campaign and creator (same-org composite FKs)."""

    __tablename__ = "campaign_creators"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_campaign_creators_org_id"),
        UniqueConstraint(
            "org_id",
            "campaign_id",
            "creator_id",
            name="uq_campaign_creators_org_campaign_creator",
        ),
        ForeignKeyConstraint(
            ["org_id", "campaign_id"],
            ["campaigns.org_id", "campaigns.id"],
            name="fk_campaign_creators_org_campaign",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["org_id", "creator_id"],
            ["creators.org_id", "creators.id"],
            name="fk_campaign_creators_org_creator",
            ondelete="RESTRICT",
        ),
        Index("ix_campaign_creators_org_creator", "org_id", "creator_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_campaign_creators_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    campaign_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_campaign_creators_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )

    campaign: Mapped[Campaign] = relationship(
        back_populates="creator_links",
        primaryjoin=(
            "and_(CampaignCreator.org_id == Campaign.org_id, "
            "CampaignCreator.campaign_id == Campaign.id)"
        ),
        foreign_keys="[CampaignCreator.org_id, CampaignCreator.campaign_id]",
        overlaps="campaign_links,creator",
    )
    creator: Mapped[Creator] = relationship(
        back_populates="campaign_links",
        primaryjoin=(
            "and_(CampaignCreator.org_id == Creator.org_id, "
            "CampaignCreator.creator_id == Creator.id)"
        ),
        foreign_keys="[CampaignCreator.org_id, CampaignCreator.creator_id]",
        overlaps="campaign,creator_links",
    )


Index("ix_brands_org_created_id", Brand.org_id, Brand.created_at.desc(), Brand.id.desc())
Index("ix_creators_org_created_id", Creator.org_id, Creator.created_at.desc(), Creator.id.desc())
Index(
    "ix_campaigns_org_created_id", Campaign.org_id, Campaign.created_at.desc(), Campaign.id.desc()
)

_ASSET_TYPE_CHECK_SQL = "type IN ('video', 'image', 'audio', 'story', 'carousel', 'other')"
_ASSET_LOCATION_CHECK_SQL = "num_nonnulls(external_url, storage_key) <= 1"
_ASSET_SHA256_CHECK_SQL = "sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'"


class Asset(Base):
    """Tenant-scoped content asset with optional anchor dates (no hard delete)."""

    __tablename__ = "assets"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_assets_org_id"),
        ForeignKeyConstraint(
            ["org_id", "campaign_id"],
            ["campaigns.org_id", "campaigns.id"],
            name="fk_assets_org_campaign",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["org_id", "creator_id"],
            ["creators.org_id", "creators.id"],
            name="fk_assets_org_creator",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_ASSET_TYPE_CHECK_SQL, name="ck_assets_type"),
        CheckConstraint(_ASSET_LOCATION_CHECK_SQL, name="ck_assets_location_exclusive"),
        CheckConstraint(_ASSET_SHA256_CHECK_SQL, name="ck_assets_sha256_hex"),
        Index("ix_assets_org_campaign", "org_id", "campaign_id"),
        Index("ix_assets_org_creator", "org_id", "creator_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", name="fk_assets_org_id_organizations", ondelete="CASCADE"),
        nullable=False,
    )
    campaign_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    external_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivered_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    first_published_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_assets_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


class AssetAgreement(Base):
    """Tenant-scoped link between an asset and an agreement (same-org composite FKs)."""

    __tablename__ = "asset_agreements"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_asset_agreements_org_id"),
        UniqueConstraint(
            "org_id",
            "asset_id",
            "agreement_id",
            name="uq_asset_agreements_org_asset_agreement",
        ),
        ForeignKeyConstraint(
            ["org_id", "asset_id"],
            ["assets.org_id", "assets.id"],
            name="fk_asset_agreements_org_asset",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_asset_agreements_org_agreement",
            ondelete="RESTRICT",
        ),
        Index("ix_asset_agreements_org_agreement", "org_id", "agreement_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_asset_agreements_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    agreement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_asset_agreements_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


Index("ix_assets_org_created_id", Asset.org_id, Asset.created_at.desc(), Asset.id.desc())
