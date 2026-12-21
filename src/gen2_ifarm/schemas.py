"""iFarm request and response shapes: the same create payload and pull answer as the earlier iFarm API,
now backed by the Gen2 Farmer Registry."""
import base64
import binascii
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Union

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator


def _blank_to_none(value):
    if isinstance(value, str):
        value = re.sub(r"\s+", " ", value).strip()
        if not value or value.lower() == "string":  # Swagger placeholder
            return None
    return value


# ───────────────────────────── create ─────────────────────────────


class FileIn(BaseModel):
    filename: str = Field(..., min_length=1, description="File name, e.g. certificate.pdf")
    data: str = Field(..., description="File content, base64 (a data: URI prefix is accepted)")

    @field_validator("data")
    @classmethod
    def _base64(cls, value):
        value = value.split(",", 1)[1] if value.startswith("data:") and "," in value else value
        value = re.sub(r"\s+", "", value)
        try:
            raw = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("land_certificate.data must be base64")
        if not raw:
            raise ValueError("land_certificate.data is empty")
        return value


class LandIn(BaseModel):
    land_ownership: str = Field(..., description="owner / tenant / crop_share / family_gift (or the label)")
    land_kebele: Optional[str] = Field(default=None, description="Kebele code (Master Data) where the land is, or 'other'")
    other_land_kebele: Optional[str] = Field(default=None, description="Kebele name when it isn't in the list")
    land_id: Optional[str] = Field(default=None, max_length=50)
    total_land_area: Optional[float] = Field(default=None, ge=0, description="Area in hectares")
    land_certificate: Optional[FileIn] = None

    @field_validator("land_ownership", "land_kebele", "other_land_kebele", "land_id", mode="before")
    @classmethod
    def _normalize(cls, value):
        return _blank_to_none(value)


class CreateRequest(BaseModel):
    """FIELD MAP (iFarm field -> registry intake section.field), docs/ifarm-intake.md in farmer-registry."""

    model_config = ConfigDict(populate_by_name=True)

    check_only: bool = Field(default=False, description="true = only check whether the farmer exists (by "
                             "national_fan and/or farmer_id); nothing is sent to the registry")

    national_fan: Optional[str] = Field(default=None, validation_alias=AliasChoices("national_fan", "FarmerFayidaId"),
                                        description="FAN, 16 digits")
    farmer_id: Optional[str] = Field(default=None, validation_alias=AliasChoices("farmer_id", "FarmerResidentialId"),
                                     description="Farmer ID (FR-...). Only for check_only: the registry issues it on approval")
    primary_phone_number: Optional[str] = Field(default=None,
                                                validation_alias=AliasChoices("primary_phone_number", "ContactPhone1"))
    import_source: Optional[str] = Field(default=None, description="Always IFARM for this channel (optional)")

    household_head: Optional[str] = Field(default=None, description="yes / no")
    other_farmer_in_household: Optional[str] = Field(
        default=None, description="Another farmer in the household has separate land? yes / no (no when not sent)")
    is_psnp_user: Optional[Union[bool, str]] = Field(default=None, description="yes / no")
    consent_form: Optional[Union[bool, str]] = Field(
        default=None, description="The farmer's data consent (yes / no). Must be yes to create: the registry "
                                  "registers no farmer without it")
    national_id: Optional[str] = Field(default=None, description="Has a national ID? yes / no (yes when national_fan is given)")

    region: Optional[str] = Field(default=None, description="Region code (checked against the kebele)")
    zone: Optional[str] = Field(default=None, description="Zone code (checked against the kebele)")
    woreda: Optional[str] = Field(default=None, description="Woreda code (checked against the kebele)")
    kebele: Optional[str] = Field(default=None, validation_alias=AliasChoices("kebele", "KebeleCode"),
                                  description="Kebele Master Data code. Required when creating")
    language: Optional[str] = Field(default=None, description="Primary language (mother tongue), e.g. Amharic")

    first_name_english: Optional[str] = None
    father_name_english: Optional[str] = None
    grandfather_name_english: Optional[str] = None
    first_name_amharic: Optional[str] = None
    father_name_amharic: Optional[str] = None
    grandfather_name_amharic: Optional[str] = None
    first_name_other: Optional[str] = None
    father_name_other: Optional[str] = None
    grandfather_name_other: Optional[str] = None
    gender: Optional[str] = Field(default=None, description="Male / Female")
    date_of_birth: Optional[date] = None
    age: Optional[int] = Field(default=None, ge=0, le=130)
    phone_number: Optional[str] = Field(default=None, description="Has a personal phone? yes / no")
    farming_type: Optional[str] = None

    marital_status: Optional[str] = None
    number_of_males_in_family: Optional[int] = Field(default=None, ge=0)
    number_of_females_in_family: Optional[int] = Field(default=None, ge=0)
    number_of_children_in_family: Optional[int] = Field(default=None, ge=0)
    size_of_family: Optional[int] = Field(default=None, ge=0)
    education_level: Optional[str] = None
    income_source: Optional[Union[List[str], str]] = Field(
        default=None, description="Source(s) of income: crop / livestock / gov_ngo / other / shop (or the labels). "
                                  "Required when creating")
    other_income_source: Optional[str] = Field(default=None, description="When income_source includes other")

    location: Optional[Union[Dict[str, Any], str]] = Field(
        default=None, description='{"latitude": 9.03, "longitude": 38.74}, GeoJSON Point, or ODK "lat lon [alt acc]"')

    lands: Optional[List[LandIn]] = Field(default=None, max_length=20)

    data_enumerator_name: Optional[str] = None
    data_enumerator_id: Optional[str] = Field(default=None, description="Enumerator user ID (e.g. ODK submitter ID)")
    data_collection_date: Optional[date] = None

    @field_validator("*", mode="before")
    @classmethod
    def _normalize(cls, value):
        return _blank_to_none(value)

    @field_validator("date_of_birth")
    @classmethod
    def _dob_not_future(cls, value):
        if value and value > date.today():
            raise ValueError("date_of_birth cannot be in the future")
        return value

    @model_validator(mode="after")
    def _check_required(self):
        if self.check_only:
            if not (self.national_fan or self.farmer_id):
                raise ValueError("check_only requires national_fan and/or farmer_id.")
            return self
        missing = [f for f in ("first_name_english", "father_name_english", "grandfather_name_english", "kebele")
                   if not getattr(self, f)]
        if missing:
            raise ValueError(f"Missing required field(s) for create: {', '.join(missing)}")
        if not (self.date_of_birth or self.age is not None):
            raise ValueError("Missing required field for create: date_of_birth or age")
        if not self.gender:
            raise ValueError("Missing required field for create: gender")
        if not self.income_source:
            raise ValueError("Missing required field for create: income_source")
        if not self.primary_phone_number:
            # The registry's form needs at least one phone number for a farmer.
            raise ValueError("Missing required field for create: primary_phone_number")
        if str(self.consent_form).strip().lower() not in ("true", "yes", "y", "1"):
            raise ValueError("consent_form must be yes: the farmer's data consent is required to register a farmer")
        return self


class ExistingFarmer(BaseModel):
    farmer_id: Optional[str] = None
    full_name: Optional[str] = None
    national_fan: Optional[str] = None
    state: str = Field(description="registered, or pending (sent to the registry, not yet approved)")
    matched_by: List[str]
    submission_id: Optional[int] = None


class CheckResponse(BaseModel):
    exists: bool
    message: str
    matches: List[ExistingFarmer] = []


class CreateResponse(BaseModel):
    message: str
    submission_id: int
    status: str
    correlation_id: Optional[str] = None
    message_id: str
    note: Optional[str] = None


class SubmissionStatus(BaseModel):
    submission_id: int
    status: str = Field(description="sent / send_failed / refused / approved (approved, Farmer ID being "
                                    "allocated) / registered (has its FR- Farmer ID)")
    national_fan: Optional[str] = None
    full_name: Optional[str] = None
    kebele: Optional[str] = None
    correlation_id: Optional[str] = None
    farmer_id: Optional[str] = Field(default=None, description="The registry's Farmer ID once registered")
    error: Optional[str] = None
    created_at: datetime
    updated_at: datetime


# ───────────────────────────── pull ─────────────────────────────


class PullRequest(BaseModel):
    kebele_code: Optional[str] = Field(default=None, description="Kebele Master Data code")
    kebele_name: Optional[str] = Field(default=None, description="Kebele name (case-insensitive)")
    last_sync_datetime: Optional[datetime] = Field(
        default=None, description="Only farmers approved/changed after this (ISO 8601; no timezone = UTC). "
                                  "Use the previous response's sync_datetime.")

    @field_validator("kebele_code", "kebele_name", "last_sync_datetime", mode="before")
    @classmethod
    def _normalize(cls, value):
        return _blank_to_none(value)

    @field_validator("last_sync_datetime")
    @classmethod
    def _utc(cls, value):
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    @model_validator(mode="after")
    def _require_one(self):
        if not (self.kebele_code or self.kebele_name):
            raise ValueError("Provide kebele_code or kebele_name (at least one is required).")
        return self


class Kebele(BaseModel):
    code: str
    name: Optional[str] = None


class LandCertificate(BaseModel):
    document_id: Optional[str] = None
    provided: Optional[bool] = None


class LandOut(BaseModel):
    land_uuid: Optional[str] = None
    land_ownership: Optional[str] = None
    land_kebele: Optional[str] = None
    other_land_kebele: Optional[str] = None
    land_id: Optional[str] = None
    total_land_area: Optional[float] = None
    land_certificate: Optional[LandCertificate] = None


class PulledFarmer(BaseModel):
    id: Optional[str] = Field(default=None, description="The registry's record id")
    farmer_id: Optional[str] = None
    fan: Optional[str] = None
    name: Optional[str] = None
    gender: Optional[str] = None
    marital_status: Optional[str] = None
    family_size: Optional[int] = None
    region: Optional[str] = None
    region_code: Optional[str] = None
    zone: Optional[str] = None
    zone_code: Optional[str] = None
    woreda: Optional[str] = None
    woreda_code: Optional[str] = None
    kebele: Optional[str] = None
    kebele_code: Optional[str] = None
    primary_phone: Optional[str] = None
    secondary_phone: Optional[str] = None
    active: bool
    state: Optional[str] = Field(default=None, description="The registry record status: ACTIVE / INACTIVE")
    state_label: Optional[str] = None
    first_name: Optional[str] = None
    father_name: Optional[str] = None
    grandfather_name: Optional[str] = None
    first_name_amharic: Optional[str] = None
    father_name_amharic: Optional[str] = None
    grandfather_name_amharic: Optional[str] = None
    is_household_head: Optional[bool] = None
    import_source: Optional[str] = None
    approved_at: Optional[str] = None
    lands: List[LandOut] = []


class PullResponse(BaseModel):
    kebeles: List[Kebele]
    last_sync_datetime: Optional[datetime] = None
    sync_datetime: datetime
    total: int
    results: List[PulledFarmer]
