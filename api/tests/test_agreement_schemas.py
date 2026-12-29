import uuid
from datetime import date

import pytest
from pydantic import ValidationError

from app.modules.agreements.schemas import AgreementCreateRequest, AgreementStatus


@pytest.mark.parametrize(
    "status",
    ["draft", "active", "amended", "terminated", "expired"],
)
def test_all_approved_statuses_accepted(status: str) -> None:
    req = AgreementCreateRequest.model_validate(
        {
            "brand_id": str(uuid.uuid4()),
            "creator_id": str(uuid.uuid4()),
            "title": "Master Talent Agreement",
            "status": status,
        }
    )
    assert req.status == AgreementStatus(status)
    assert req.status.value == status


@pytest.mark.parametrize("bad_status", ["pending", "DRAFT", "signed", "", "cancelled"])
def test_unknown_status_rejected(bad_status: str) -> None:
    with pytest.raises(ValidationError):
        AgreementCreateRequest.model_validate(
            {
                "brand_id": str(uuid.uuid4()),
                "creator_id": str(uuid.uuid4()),
                "title": "Agreement",
                "status": bad_status,
            }
        )


def test_title_normalization_and_length_rules() -> None:
    brand_id = uuid.uuid4()
    creator_id = uuid.uuid4()

    req = AgreementCreateRequest(
        brand_id=brand_id,
        creator_id=creator_id,
        title="  Q1 Brand Deal  ",
    )
    assert req.title == "Q1 Brand Deal"
    assert req.timezone == "UTC"
    assert req.status is AgreementStatus.DRAFT
    assert req.campaign_id is None
    assert req.signed_on is None

    max_req = AgreementCreateRequest(
        brand_id=brand_id,
        creator_id=creator_id,
        title="A" * 240,
    )
    assert len(max_req.title) == 240

    for bad_title in ("", "   ", "\t\n", "A" * 241):
        with pytest.raises(ValidationError):
            AgreementCreateRequest(
                brand_id=brand_id,
                creator_id=creator_id,
                title=bad_title,
            )


def test_timezone_validation() -> None:
    brand_id = uuid.uuid4()
    creator_id = uuid.uuid4()

    for valid_tz in ("UTC", " UTC ", "Asia/Kolkata", "America/New_York"):
        req = AgreementCreateRequest(
            brand_id=brand_id,
            creator_id=creator_id,
            title="TZ Deal",
            timezone=valid_tz,
        )
        assert req.timezone == valid_tz.strip()

    for bad_tz in ("", "   ", "Mars/Olympus_Mons", "IST+5:30", "../UTC", "Not/ATimezone"):
        with pytest.raises(ValidationError):
            AgreementCreateRequest(
                brand_id=brand_id,
                creator_id=creator_id,
                title="TZ Deal",
                timezone=bad_tz,
            )


def test_unknown_and_server_controlled_fields_rejected() -> None:
    base = {
        "brand_id": str(uuid.uuid4()),
        "creator_id": str(uuid.uuid4()),
        "title": "Valid",
    }
    for key in ("id", "org_id", "created_at", "created_by", "updated_at", "extra"):
        with pytest.raises(ValidationError):
            AgreementCreateRequest.model_validate({**base, key: str(uuid.uuid4())})


def test_optional_campaign_signed_on_and_uuid_date_validation() -> None:
    brand_id = uuid.uuid4()
    creator_id = uuid.uuid4()
    campaign_id = uuid.uuid4()

    with_campaign = AgreementCreateRequest(
        brand_id=brand_id,
        creator_id=creator_id,
        campaign_id=campaign_id,
        title="Full Deal",
        signed_on=date(2027, 1, 15),
    )
    assert with_campaign.campaign_id == campaign_id
    assert with_campaign.signed_on == date(2027, 1, 15)

    with_null = AgreementCreateRequest.model_validate(
        {
            "brand_id": str(brand_id),
            "creator_id": str(creator_id),
            "campaign_id": None,
            "title": "Standing Deal",
            "signed_on": None,
        }
    )
    assert with_null.campaign_id is None
    assert with_null.signed_on is None

    with pytest.raises(ValidationError):
        AgreementCreateRequest.model_validate(
            {
                "brand_id": "not-a-uuid",
                "creator_id": str(creator_id),
                "title": "Bad UUID",
            }
        )
    with pytest.raises(ValidationError):
        AgreementCreateRequest.model_validate(
            {
                "brand_id": str(brand_id),
                "creator_id": str(creator_id),
                "title": "Bad Date",
                "signed_on": "2027-99-99",
            }
        )
