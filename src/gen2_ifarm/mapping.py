"""iFarm create request -> the registry's "Farmer registration" intake sections
(farmer-registry docs/ifarm-intake.md; the same sections as Pula and ATI Imported Records).

The registry saves the sections as they are: field names are the intake form's, values are the
registry's Master Data codes. A value the registry's form rules refuse leaves the intake as a draft
with the reason in its remarks, so every coded value is checked here first.
"""
import base64
import mimetypes
import re
from datetime import date
from typing import Any

from . import codes
from .registry.master_data import GeoUnit
from .schemas import CreateRequest

IMPORT_SOURCE = "IFARM"
# The registry's form rule for English names: letters, spaces, apostrophes and hyphens.
ENGLISH_NAME = re.compile(r"[A-Za-z][A-Za-z' -]*")
HEAD_RELATIONSHIP = "Head"
ET_LAT, ET_LON = (3.0, 15.5), (32.5, 48.5)


class MappingError(ValueError):
    pass


def _clean(row: dict) -> dict:
    """Leave out what wasn't answered; the registry then keeps its own default."""
    return {k: v for k, v in row.items() if v is not None and v != "" and v != [] and v != {}}


def digits(value: str | None) -> str | None:
    return "".join(str(value or "").split()) or None


def phone_number(value: str | None) -> str | None:
    """As the registry's ODK channel stores it: digits only, no +251 / 251 prefix."""
    phone = re.sub(r"[\s\-()]", "", str(value or ""))
    for prefix in ("+251", "251"):
        if phone.startswith(prefix):
            phone = phone[len(prefix):]
    if phone and not phone.startswith("0") and len(phone) == 9:
        phone = "0" + phone
    return phone or None


def coordinates(value: Any) -> tuple[float | None, float | None]:
    if value is None:
        return None, None
    try:
        if isinstance(value, str):
            parts = value.replace(",", " ").split()
            lat, lon = float(parts[0]), float(parts[1])
        elif "coordinates" in value:
            lon, lat = float(value["coordinates"][0]), float(value["coordinates"][1])
        else:
            lat = float(value.get("latitude", value.get("lat")))
            lon = float(value.get("longitude", value.get("lon", value.get("lng"))))
    except (TypeError, ValueError, IndexError, KeyError):
        raise MappingError('Invalid location. Use {"latitude": .., "longitude": ..}, a GeoJSON Point, or "lat lon".')
    if not (ET_LAT[0] <= lat <= ET_LAT[1] and ET_LON[0] <= lon <= ET_LON[1]):
        raise MappingError(f"Invalid location: latitude {lat} / longitude {lon} is outside Ethiopia")
    return round(lat, 7), round(lon, 7)


def _file(cert) -> dict | None:
    """An inline file the registry stores as a registry document."""
    if cert is None:
        return None
    kind = mimetypes.guess_type(cert.filename)[0] or "application/octet-stream"
    return {"__type": "File", "name": cert.filename, "type": kind, "data": cert.data}


def estimated_birth_date(age: int) -> str:
    today = date.today()
    return date(today.year - age, 9, 1).isoformat()  # as the ODK importer estimates it


def build_record(req: CreateRequest, location: list[GeoUnit], land_kebeles: dict[str, GeoUnit]) -> dict:
    """The reg_record of an IFARM_TO_FARMER_INTAKE message: {"sections": {...}}.

    `location` is the farmer's region..kebele from Master Data; `land_kebeles` the land kebeles by code.
    """
    try:
        gender = codes.code("gender", req.gender)
        marital = codes.code("marital_status", req.marital_status)
        education = codes.code("education_level", req.education_level)
        farming = codes.code("farming_type", req.farming_type)
        language = codes.code("language", req.language)
        head = codes.yes_no("household_head", req.household_head)
        other_farmer = codes.yes_no("other_farmer_in_household", req.other_farmer_in_household)
        psnp = codes.yes_no("is_psnp_user", req.is_psnp_user)
        has_id = codes.yes_no("national_id", req.national_id)
        has_phone = codes.yes_no("phone_number", req.phone_number)
        consent = codes.yes_no("consent_form", req.consent_form)
        incomes = req.income_source if isinstance(req.income_source, list) else (
            [req.income_source] if req.income_source else [])
        incomes = list(dict.fromkeys(codes.code("income_source", value) for value in incomes))
    except codes.CodeError as exc:
        raise MappingError(str(exc)) from exc

    for field in ("first_name_english", "father_name_english", "grandfather_name_english"):
        value = getattr(req, field)
        if value is not None and not ENGLISH_NAME.fullmatch(value):
            raise MappingError(f"Invalid {field} '{value}': use letters only (spaces, apostrophes and hyphens allowed)")

    fan = digits(req.national_fan)
    if fan is not None and not re.fullmatch(r"\d{16}|\d{12}", fan):
        raise MappingError(f"Invalid national_fan '{req.national_fan}': a FAN is 16 digits (a FIN 12)")
    phone = phone_number(req.primary_phone_number)
    if phone is not None and not re.fullmatch(r"0\d{9}", phone):
        raise MappingError(f"Invalid primary_phone_number '{req.primary_phone_number}': expected an Ethiopian number")
    lat, lon = coordinates(req.location)

    identity = {
        "import_source": IMPORT_SOURCE,
        "consent_form": consent,
        "has_national_id": has_id if has_id is not None else (True if fan else None),
        "enumerator_name": req.data_enumerator_name,
        "enumerator_user_id": req.data_enumerator_id,
        "data_collection_date": (req.data_collection_date or date.today()).isoformat(),
    }
    if fan:
        identity["fin" if len(fan) == 12 else "foundational_id"] = fan

    birth_date = req.date_of_birth.isoformat() if req.date_of_birth else None
    personal = {
        "first_name": req.first_name_english,
        "middle_name": req.father_name_english,
        "last_name": req.grandfather_name_english,
        "first_name_amharic": req.first_name_amharic,
        "father_name_amharic": req.father_name_amharic,
        "grandfather_name_amharic": req.grandfather_name_amharic,
        "first_name_local": req.first_name_other,
        "middle_name_local": req.father_name_other,
        "last_name_local": req.grandfather_name_other,
        "gender": gender,
        "birth_date": birth_date or (estimated_birth_date(req.age) if req.age is not None else None),
        "estimated_age": req.age if not birth_date else None,
        "knows_exact_birth_date": bool(birth_date),
        "mother_tongue": language,
        "language_spoken": language,
        "marital_status": marital,
        "education_level": education,
        "has_personal_phone": has_phone if has_phone is not None else (True if phone else None),
    }

    size = req.size_of_family
    if size is None and (req.number_of_males_in_family is not None or req.number_of_females_in_family is not None):
        size = (req.number_of_males_in_family or 0) + (req.number_of_females_in_family or 0)
    socio = {
        "family_size": size,
        "family_male_members": req.number_of_males_in_family,
        "family_female_members": req.number_of_females_in_family,
        "family_children": req.number_of_children_in_family,
        "is_psnp_user": psnp,
        "farming_type": farming,
        "is_farmer": True,
        "income_sources": incomes or None,
        "source_of_income": incomes[0] if len(incomes) == 1 else None,
        "source_of_income_other": req.other_income_source,
    }

    hierarchy = [{"level_mnemonic": unit.level, "level_value_id": unit.code, "level_value_mnemonic": unit.name}
                 for unit in location]
    farmer_location = {
        "geo_lowest_level_value_id": location[-1].code,
        "geo_code_hierarchy_json": {"hierarchy": hierarchy},
        "latitude": lat,
        "longitude": lon,
    }

    lands = []
    for i, land in enumerate(req.lands or []):
        try:
            ownership = codes.code("land_ownership", land.land_ownership)
        except codes.CodeError as exc:
            raise MappingError(f"lands[{i}]: {exc}") from exc
        kebele = None
        if land.land_kebele and land.land_kebele.lower() != "other":
            unit = land_kebeles.get(land.land_kebele)
            if unit is None:
                raise MappingError(f"lands[{i}].land_kebele: kebele '{land.land_kebele}' not found")
            kebele = unit.code
        elif land.land_kebele and not land.other_land_kebele:
            raise MappingError(f"lands[{i}]: land_kebele is 'other', so other_land_kebele is required")
        lands.append(_clean({
            "land_ref": f"land-{i + 1}",
            "land_id": land.land_id,
            "land_ownership_type": ownership,
            "land_size": land.total_land_area,
            "unit": "HECTARE",
            # The kebele from Master Data, else the typed name when the list doesn't have it.
            "land_kebele": kebele or land.other_land_kebele,
            "certificate_storage_id": _file(land.land_certificate),
            "farming_type": farming,
        }))

    sections = {
        "farmer_household_lookup": [_clean({"is_household_head": head})],
        "farmer_identity": [_clean(identity)],
        "farmer_personal_details": [_clean(personal)],
        "farmer_phones": [_clean({"phone_number": phone, "phone_type": "PRIMARY", "country_code": "ET",
                                  "is_primary": True, "is_own_phone": True})] if phone else [],
        "farmer_socio_economic_health": [_clean(socio)],
        "farmer_location": [_clean(farmer_location)],
        "farmer_lands": lands,
    }
    if head:
        member = _clean({
            "first_name": req.first_name_english, "middle_name": req.father_name_english,
            "last_name": req.grandfather_name_english, "first_name_amharic": req.first_name_amharic,
            "father_name_amharic": req.father_name_amharic, "grandfather_name_amharic": req.grandfather_name_amharic,
            "first_name_local": req.first_name_other, "middle_name_local": req.father_name_other,
            "last_name_local": req.grandfather_name_other, "gender": gender,
            "birth_date": personal["birth_date"], "estimated_age": personal["estimated_age"],
            "is_head": True, "relationship_to_the_head": HEAD_RELATIONSHIP,
        })
        sections["hh_members"] = [member]
        household_size = max(size or 0, 1)
        males = max(req.number_of_males_in_family or 0, int(gender == "Male"))
        females = max(req.number_of_females_in_family or 0, int(gender == "Female"))
        children = req.number_of_children_in_family
        sections["household_information"] = [_clean({
            "household_head": " ".join(filter(None, [req.first_name_english, req.father_name_english,
                                                     req.grandfather_name_english])),
            "size_of_group": household_size,
            "number_of_male_members": males,
            "number_of_female_members": females,
            "number_of_children": children if children is not None and 0 <= children <= household_size else None,
            # Required by the household form. iFarm sends one farmer at a time (Pula derives this
            # from the household's other farmers it sends); other_land_owner isn't collected: as Pula.
            "other_farmer_in_household": bool(other_farmer),
            "other_land_owner": False,
        })]
    return {"sections": {name: rows for name, rows in sections.items() if rows and rows != [{}]}}


def full_name(req: CreateRequest) -> str:
    return " ".join(filter(None, [req.first_name_english, req.father_name_english,
                                  req.grandfather_name_english])).upper()
