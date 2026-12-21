"""The registry's Master Data code lists iFarm values must use (farmer-registry
import-templates/farmer_intake_code_lists.json, ETH-OAN pack). iFarm already uses these codes;
labels are accepted too, case-insensitively."""
import re

CODE_LISTS: dict[str, dict[str, str]] = {
    "gender": {"Male": "Male", "Female": "Female"},
    "marital_status": {"single": "Single", "married": "Married", "widowed": "Widowed", "divorced": "Divorced"},
    "education_level": {"illiterate": "Illiterate", "read_write": "Can Read and Write", "basic": "Basic(1-8)",
                        "intermediary": "Intermediary(9-12)",
                        "higher_education": "Higher Education(University and College)"},
    "farming_type": {"crop_farming": "Crop Farming", "livestock_farming": "Livestock Farming",
                     "mixed_farming": "Mixed Farming"},
    "language": {"Amharic": "Amharic", "Afaan Oromoo": "Afaan Oromoo", "Tigrinya": "Tigrinya", "Sidamo": "Sidamo",
                 "Afar": "Afar", "Somali": "Somali", "Gurage": "Gurage", "Wolaytta": "Wolaytta",
                 "Hadiyya": "Hadiyya", "Gedeo": "Gedeo", "Gamo": "Gamo", "Silte": "Silte", "Kafa": "Kafa",
                 "Other": "Other Languages"},
    "income_source": {"crop": "Crop Production", "livestock": "Livestock Production",
                      "gov_ngo": "Government/ NGO support", "other": "Others", "shop": "own small shop"},
    "land_ownership": {"owner": "Owner", "tenant": "Tenant", "crop_share": "Crop Sharing",
                       "family_gift": "Family Gift"},
}
YES_NO = {"yes": True, "y": True, "true": True, "1": True, "no": False, "n": False, "false": False, "0": False}


def _key(value: str) -> str:
    return re.sub(r"[\s_]+", " ", value).strip().lower()


class CodeError(ValueError):
    pass


def code(field: str, value) -> str | None:
    """The registry code for an iFarm value (code or label), or CodeError listing the allowed ones."""
    if value is None:
        return None
    options = CODE_LISTS[field]
    wanted = _key(str(value))
    for technical, label in options.items():
        if wanted in (_key(technical), _key(label)):
            return technical
    raise CodeError(f"Invalid {field} '{value}'. Allowed values: {', '.join(options.values())}")


def label(field: str, value) -> str | None:
    if value is None:
        return None
    return CODE_LISTS[field].get(value, value)


def yes_no(field: str, value) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    result = YES_NO.get(str(value).strip().lower())
    if result is None:
        raise CodeError(f"Invalid {field} '{value}'. Allowed values: yes, no")
    return result
