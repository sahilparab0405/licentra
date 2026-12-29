import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AuditEvent(Base):
    """Append-only tenant audit event record (licentra_app has SELECT, INSERT only)."""

    __tablename__ = "audit_events"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_audit_events_org_id"),
        CheckConstraint("length(btrim(action)) > 0", name="ck_audit_events_action_nonblank"),
        CheckConstraint(
            "length(btrim(entity_type)) > 0",
            name="ck_audit_events_entity_type_nonblank",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_audit_events_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_audit_events_actor_id_users", ondelete="SET NULL"),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB(astext_type=Text()), nullable=True)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB(astext_type=Text()), nullable=True)
    request_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_audit_events_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


Index(
    "ix_audit_events_org_created_id",
    AuditEvent.org_id,
    AuditEvent.created_at.desc(),
    AuditEvent.id.desc(),
)
Index(
    "ix_audit_events_org_entity",
    AuditEvent.org_id,
    AuditEvent.entity_type,
    AuditEvent.entity_id,
    AuditEvent.created_at.desc(),
)
