import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from app.core.pagination import CursorPage


class AuditAction(StrEnum):
    BRAND_CREATED = "brand.created"
    BRAND_UPDATED = "brand.updated"
    CREATOR_CREATED = "creator.created"
    CREATOR_UPDATED = "creator.updated"
    CAMPAIGN_CREATED = "campaign.created"
    CAMPAIGN_UPDATED = "campaign.updated"
    CAMPAIGN_CREATOR_LINKED = "campaign_creator.linked"
    CAMPAIGN_CREATOR_UNLINKED = "campaign_creator.unlinked"
    AGREEMENT_CREATED = "agreement.created"
    DOCUMENT_UPLOADED = "document.uploaded"
    ASSET_CREATED = "asset.created"
    ASSET_UPDATED = "asset.updated"
    ASSET_AGREEMENT_LINKED = "asset_agreement.linked"
    ASSET_AGREEMENT_UNLINKED = "asset_agreement.unlinked"


class AuditEntityType(StrEnum):
    BRAND = "brand"
    CREATOR = "creator"
    CAMPAIGN = "campaign"
    CAMPAIGN_CREATOR = "campaign_creator"
    AGREEMENT = "agreement"
    DOCUMENT = "document"
    ASSET = "asset"
    ASSET_AGREEMENT = "asset_agreement"


class AuditEventResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    actor_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: uuid.UUID
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    request_id: str | None
    created_at: datetime


AuditEventListResponse = CursorPage[AuditEventResponse]
