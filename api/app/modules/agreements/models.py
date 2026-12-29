import uuid
from datetime import date, datetime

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
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

_AGREEMENT_STATUS_CHECK_SQL = "status IN ('draft', 'active', 'amended', 'terminated', 'expired')"


class Agreement(Base):
    """Tenant-scoped agreement metadata record with same-org composite foreign keys."""

    __tablename__ = "agreements"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_agreements_org_id"),
        ForeignKeyConstraint(
            ["org_id", "brand_id"],
            ["brands.org_id", "brands.id"],
            name="fk_agreements_org_brand",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["org_id", "creator_id"],
            ["creators.org_id", "creators.id"],
            name="fk_agreements_org_creator",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["org_id", "campaign_id"],
            ["campaigns.org_id", "campaigns.id"],
            name="fk_agreements_org_campaign",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_AGREEMENT_STATUS_CHECK_SQL, name="ck_agreements_status"),
        Index("ix_agreements_org_brand", "org_id", "brand_id"),
        Index("ix_agreements_org_creator", "org_id", "creator_id"),
        Index("ix_agreements_org_campaign", "org_id", "campaign_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_agreements_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    brand_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    signed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    timezone: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="UTC",
        server_default=text("'UTC'"),
    )
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="draft",
        server_default=text("'draft'"),
    )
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
        ForeignKey("users.id", name="fk_agreements_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


Index(
    "ix_agreements_org_created_id",
    Agreement.org_id,
    Agreement.created_at.desc(),
    Agreement.id.desc(),
)
