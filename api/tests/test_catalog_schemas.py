import uuid
from datetime import date

import pytest
from pydantic import ValidationError

from app.modules.catalog.schemas import (
    BrandCreateRequest,
    BrandUpdateRequest,
    CampaignCreateRequest,
    CampaignUpdateRequest,
    ContactInfo,
    CreatorCreateRequest,
    CreatorHandle,
    CreatorUpdateRequest,
)


def test_contact_info_validation_and_email_normalization() -> None:
    info = ContactInfo(
        email="  Alice@Example.COM ",
        phone=" +91-98765-43210 ",
        company=" Acme Studio ",
        notes=" Primary contact ",
    )
    assert info.email == "alice@example.com"
    assert info.phone == "+91-98765-43210"
    assert info.company == "Acme Studio"
    assert info.notes == "Primary contact"
    assert info.to_storage_dict() == {
        "email": "alice@example.com",
        "phone": "+91-98765-43210",
        "company": "Acme Studio",
        "notes": "Primary contact",
    }

    # Blank optional values normalize to None and are excluded from storage dict.
    blank = ContactInfo(email="   ", phone="", company="  ", notes="")
    assert blank.to_storage_dict() == {}

    with pytest.raises(ValidationError):
        ContactInfo(email="not-an-email")
    with pytest.raises(ValidationError):
        ContactInfo(phone="1" * 41)
    with pytest.raises(ValidationError):
        ContactInfo(company="c" * 161)
    with pytest.raises(ValidationError):
        ContactInfo(notes="n" * 501)
    with pytest.raises(ValidationError):
        ContactInfo(unexpected="nope")  # type: ignore[call-arg]


def test_creator_handle_constraints_and_url_validation() -> None:
    h = CreatorHandle(
        platform=" instagram ",
        handle=" @maya.creates ",
        url=" https://instagram.com/maya.creates ",
    )
    assert h.platform == "instagram"
    assert h.handle == "@maya.creates"
    assert h.url == "https://instagram.com/maya.creates"

    h_http = CreatorHandle(platform="web", handle="maya", url="http://example.com")
    assert h_http.url == "http://example.com"

    h_port = CreatorHandle(platform="web", handle="maya", url="https://example.com:8443/profile")
    assert h_port.url == "https://example.com:8443/profile"

    h_blank_url = CreatorHandle(platform="yt", handle="@maya", url="   ")
    assert h_blank_url.url is None

    for bad_url in (
        "javascript:alert(1)",
        "ftp://example.com/file",
        "instagram.com/maya",
        "https://",
        "https://:443/path",
        "https://example.com:99999",
        "https://example.com:0",
        "https://example.com:abc",
        "https://user:pass@example.com",
        "https://user@example.com",
        "https://[invalid",
        "https://example.com/has space",
        "https://example.com/" + "a" * 490,
    ):
        with pytest.raises(ValidationError):
            CreatorHandle(platform="ig", handle="@maya", url=bad_url)

    with pytest.raises(ValidationError):
        CreatorHandle(platform="   ", handle="@maya")
    with pytest.raises(ValidationError):
        CreatorHandle(platform="p" * 41, handle="@maya")
    with pytest.raises(ValidationError):
        CreatorHandle(platform="ig", handle="h" * 121)
    with pytest.raises(ValidationError):
        CreatorHandle(platform="ig", handle="@maya", extra_key="x")  # type: ignore[call-arg]

    too_many = [CreatorHandle(platform="ig", handle=f"@h{i}") for i in range(26)]
    with pytest.raises(ValidationError):
        CreatorCreateRequest(name="Maya", handles=too_many)


def test_create_schemas_forbid_server_controlled_and_extra_fields() -> None:
    brand_id = uuid.uuid4()
    for forbidden_key in ("id", "org_id", "created_by", "created_at", "updated_at", "extra"):
        with pytest.raises(ValidationError):
            BrandCreateRequest.model_validate({"name": "Acme", forbidden_key: str(uuid.uuid4())})
        with pytest.raises(ValidationError):
            CreatorCreateRequest.model_validate({"name": "Maya", forbidden_key: str(uuid.uuid4())})
        with pytest.raises(ValidationError):
            CampaignCreateRequest.model_validate(
                {"brand_id": str(brand_id), "name": "Q1", forbidden_key: str(uuid.uuid4())}
            )

    with pytest.raises(ValidationError):
        BrandCreateRequest(name="   ")
    with pytest.raises(ValidationError):
        BrandCreateRequest(name="Acme", notes="x" * 501)


def test_patch_schemas_reject_empty_and_respect_null_vs_omitted() -> None:
    for cls in (BrandUpdateRequest, CreatorUpdateRequest, CampaignUpdateRequest):
        with pytest.raises(ValidationError):
            cls.model_validate({})

    # Non-nullable fields reject explicit null.
    with pytest.raises(ValidationError):
        BrandUpdateRequest.model_validate({"name": None})
    with pytest.raises(ValidationError):
        BrandUpdateRequest.model_validate({"contact": None})
    with pytest.raises(ValidationError):
        CreatorUpdateRequest.model_validate({"handles": None})
    with pytest.raises(ValidationError):
        CampaignUpdateRequest.model_validate({"brand_id": None})
    with pytest.raises(ValidationError):
        CampaignUpdateRequest.model_validate({"name": None})

    # Nullable fields accept explicit null and distinguish it from omitted fields.
    b_clear = BrandUpdateRequest.model_validate({"notes": None})
    assert "notes" in b_clear.model_fields_set
    assert "name" not in b_clear.model_fields_set
    assert b_clear.notes is None

    c_clear = CampaignUpdateRequest.model_validate({"end_date": None})
    assert "end_date" in c_clear.model_fields_set
    assert "start_date" not in c_clear.model_fields_set
    assert c_clear.end_date is None

    # Extra/server-controlled keys forbidden on PATCH too.
    with pytest.raises(ValidationError):
        BrandUpdateRequest.model_validate({"name": "New", "org_id": str(uuid.uuid4())})


def test_campaign_create_and_patch_date_validation() -> None:
    brand_id = uuid.uuid4()
    same_day = CampaignCreateRequest(
        brand_id=brand_id,
        name="Launch",
        start_date=date(2027, 3, 1),
        end_date=date(2027, 3, 1),
    )
    assert same_day.start_date == same_day.end_date

    with pytest.raises(ValidationError):
        CampaignCreateRequest(
            brand_id=brand_id,
            name="Bad",
            start_date=date(2027, 3, 10),
            end_date=date(2027, 3, 1),
        )

    with pytest.raises(ValidationError):
        CampaignUpdateRequest(
            start_date=date(2027, 3, 10),
            end_date=date(2027, 3, 1),
        )

    # Single-field date PATCH passes schema validation; service checks merged dates.
    partial = CampaignUpdateRequest(end_date=date(2027, 2, 1))
    assert partial.end_date == date(2027, 2, 1)
