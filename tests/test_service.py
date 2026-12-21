"""gen2-ifarm against a fake Farmer Registry: the Partner API (signature checked as the registry
checks it), the DCI search and Master Data, with a SQLite ledger."""
import base64
import hashlib
import json

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from gen2_ifarm.config import Settings
from gen2_ifarm.ledger import Ledger
from gen2_ifarm.registry.master_data import MasterData
from gen2_ifarm.registry.partner_api import PartnerApi, canonical

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                        serialization.NoEncryption()).decode()
PUBLIC = KEY.public_key()
SECRET = "test-secret-key-at-least-32-characters!!"
GEO = {"REGION": [("ET14", "Addis Ababa", None)], "ZONE": [("ET1401", "Gulele", "ET14")],
       "WOREDA": [("ET140101", "Wereda 01", "ET1401")],
       "KEBELE": [("ET14010101", "Kebele 01", "ET140101"), ("ET14010102", "Kebele 02", "ET140101")]}


class FakeRegistry:
    def __init__(self):
        self.ingested: dict[str, dict] = {}
        self.farmers: list[dict] = []  # farmer_reference blocks
        self.down = False
        self.searches: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/token":
            return httpx.Response(200, json={"access_token": "t", "expires_in": 300})
        body = json.loads(request.content or b"{}")
        if path == "/geo/get_all_geo_levels":
            levels = [{"level_mnemonic": m, "level_id": i} for i, m in enumerate(GEO)]
            return httpx.Response(200, json={"response_body": {"response_payload": levels}})
        if path == "/geo/get_geo_level_values":
            level = list(GEO)[body["request_body"]["request_payload"]["level_id"]]
            values = [{"level_value_id": c, "level_value_name": n, "parent_level_value_id": p} for c, n, p in GEO[level]]
            return httpx.Response(200, json={"response_body": {"response_payload": values}})
        if path == "/partner/ingest_data":
            if self.down:
                return httpx.Response(503, text="down")
            assert request.url.params["data_model"] == "IFARM_TO_FARMER_INTAKE"
            header = jwt.get_unverified_header(body["signature"])
            claims = jwt.decode(body["signature"], PUBLIC, algorithms=["RS256"])
            assert header["kid"] == "k1" and claims["iss"] == body["header"]["sender_id"] == "ifarm-partner"
            assert claims["exp"] - claims["iat"] <= 300
            assert claims["body_sha256"] == hashlib.sha256(canonical(body["message"])).hexdigest()
            message_id = body["header"]["message_id"]
            self.ingested.setdefault(message_id, body["message"])
            return httpx.Response(200, json={"message": {"ack_status": "ACK", "correlation_id": f"corr-{message_id}"}})
        if path == "/dci/sync/search":
            criteria = body["message"]["search_request"][0]["search_criteria"]
            self.searches.append(criteria)
            query = criteria["query"]
            if criteria["query_type"] == "idtype-value":
                key = {"FAN": "fan", "FARMER_ID": "farmer_id"}[query["type"]]
                hits = [f for f in self.farmers if f.get(key) == query["value"]]
            else:
                conds = query["value"]["expression"]["query"]["$and"]
                kebeles = conds[0]["geo_lowest_level_value_id"]["$in"]
                hits = [f for f in self.farmers if f["geo_lowest_level_value_id"] in kebeles]
            return httpx.Response(200, json={"header": {"status": "succ"}, "message": {"search_response": [
                {"status": "succ", "data": {"reg_records": [{"farmer_reference": f} for f in hits]},
                 "pagination": {"total_count": len(hits)}}]}})
        return httpx.Response(404)


@pytest.fixture
def setup(tmp_path):
    from gen2_ifarm import main
    from gen2_ifarm.service import IFarmService

    fake = FakeRegistry()
    transport = httpx.MockTransport(fake.handler)
    settings = Settings(auth_jwt_secret_key=SECRET, signing_kid="k1", signing_private_key_pem=PEM,
                        partner_api_url="http://registry", master_data_url="http://registry",
                        master_data_token_url="http://registry/token", master_data_client_id="c",
                        database_url=f"sqlite+aiosqlite:///{tmp_path}/ledger.db", retry_interval_seconds=3600)
    main.app.state.service = IFarmService(settings, PartnerApi(settings, transport), MasterData(settings, transport),
                                          Ledger(settings.database_url))
    main.get_settings.cache_clear()
    main.app.dependency_overrides[main.get_settings] = lambda: settings
    token = jwt.encode({"sub": "tester", "iss": "ati-api-ifarm", "aud": "ifarm-search"}, SECRET, algorithm="HS256")
    with TestClient(main.app) as client:
        client.headers["Authorization"] = f"Bearer {token}"
        yield client, fake
    main.app.dependency_overrides.clear()
    del main.app.state.service


FARMER = {
    "national_fan": "7700 0000 0000 0001", "primary_phone_number": "+251911000001", "household_head": "yes",
    "is_psnp_user": "no", "kebele": "ET14010101", "language": "Amharic",
    "first_name_english": "Abebe", "father_name_english": "Kebede", "grandfather_name_english": "Tessema",
    "first_name_amharic": "አበበ", "gender": "Male", "date_of_birth": "1978-03-12", "farming_type": "Mixed Farming",
    "marital_status": "Married", "number_of_males_in_family": 3, "number_of_females_in_family": 3,
    "number_of_children_in_family": 4, "education_level": "basic", "location": {"latitude": 9.06, "longitude": 38.73},
    "consent_form": "yes", "income_source": ["crop", "Livestock Production"],
    "data_enumerator_name": "Selam", "data_enumerator_id": "enum-1", "data_collection_date": "2026-12-01",
    "lands": [{"land_ownership": "owner", "land_kebele": "ET14010101", "land_id": "L-1", "total_land_area": 1.5,
               "land_certificate": {"filename": "c.pdf", "data": base64.b64encode(b"%PDF-1.4").decode()}},
              {"land_ownership": "Crop Sharing", "land_kebele": "other", "other_land_kebele": "Gende Gara",
               "total_land_area": 0.5}],
}


def sections(fake):
    message = next(iter(fake.ingested.values()))
    return message["search_response"][0]["data"]["reg_records"][0]["sections"]


def test_create_sends_a_signed_intake_with_every_section(setup):
    client, fake = setup
    r = client.post("/farmer/create", json=FARMER)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "sent" and r.json()["correlation_id"].startswith("corr-ifarm:")
    s = sections(fake)
    identity = s["farmer_identity"][0]
    assert identity["import_source"] == "IFARM" and identity["foundational_id"] == "7700000000000001"
    assert identity["enumerator_name"] == "Selam" and identity["data_collection_date"] == "2026-12-01"
    personal = s["farmer_personal_details"][0]
    assert (personal["first_name"], personal["middle_name"], personal["last_name"]) == ("Abebe", "Kebede", "Tessema")
    assert personal["gender"] == "Male" and personal["marital_status"] == "married" and personal["mother_tongue"] == "Amharic"
    assert s["farmer_phones"][0]["phone_number"] == "0911000001"
    location = s["farmer_location"][0]
    assert location["geo_lowest_level_value_id"] == "ET14010101"
    assert [h["level_value_id"] for h in location["geo_code_hierarchy_json"]["hierarchy"]] == [
        "ET14", "ET1401", "ET140101", "ET14010101"]
    lands = s["farmer_lands"]
    assert lands[0]["land_kebele"] == "ET14010101" and lands[0]["certificate_storage_id"]["__type"] == "File"
    assert lands[1]["land_kebele"] == "Gende Gara" and lands[1]["land_ownership_type"] == "crop_share"
    assert s["household_information"][0]["size_of_group"] == 6 and s["hh_members"][0]["is_head"] is True


def test_validation_and_duplicates(setup):
    client, fake = setup
    for change, text in [({"gender": "X"}, "Invalid gender"), ({"kebele": "ET99"}, "not found"),
                         ({"woreda": "ET999999"}, "does not match"), ({"national_fan": "123"}, "16 digits"),
                         ({"location": {"latitude": 1, "longitude": 1}}, "outside Ethiopia"),
                         ({"lands": [{"land_ownership": "borrowed"}]}, "Invalid land_ownership"),
                         ({"first_name_english": "Abebe2"}, "letters only"),
                         ({"primary_phone_number": None}, "primary_phone_number")]:
        r = client.post("/farmer/create", json={**FARMER, **change})
        assert r.status_code in (400, 404), (change, r.text)
        assert text in r.text, (change, r.text)
    assert fake.ingested == {}
    assert client.post("/farmer/create", json=FARMER).status_code == 202
    r = client.post("/farmer/create", json=FARMER)
    assert r.status_code == 409 and "pending" in r.text


def test_check_only_sees_pending_then_registered(setup):
    client, fake = setup
    check = {"check_only": True, "national_fan": "7700000000000001"}
    assert client.post("/farmer/create", json=check).json()["exists"] is False
    submission = client.post("/farmer/create", json=FARMER).json()["submission_id"]
    r = client.post("/farmer/create", json=check).json()
    assert r["exists"] and r["matches"][0]["state"] == "pending"
    # approved in the registry: the partner search now finds it
    fake.farmers.append({"farmer_id": "FR-0000000001", "fan": "7700000000000001", "first_name": "Abebe",
                         "middle_name": "Kebede", "last_name": "Tessema", "geo_lowest_level_value_id": "ET14010101",
                         "record_status": "ACTIVE"})
    status = client.get(f"/farmer/submissions/{submission}").json()
    assert status["status"] == "registered" and status["farmer_id"] == "FR-0000000001"
    r = client.post("/farmer/create", json={"check_only": True, "farmer_id": "FR-0000000001"}).json()
    assert r["exists"] and r["matches"][0]["state"] == "registered" and r["matches"][0]["full_name"] == "ABEBE KEBEDE TESSEMA"


def test_registry_down_keeps_the_farmer_for_retry(setup):
    client, fake = setup
    fake.down = True
    r = client.post("/farmer/create", json=FARMER)
    assert r.status_code == 202 and r.json()["status"] == "send_failed"
    fake.down = False
    from gen2_ifarm import main
    client.portal.call(main.app.state.service.background_pass)
    assert client.get(f"/farmer/submissions/{r.json()['submission_id']}").json()["status"] == "sent"


def test_pull_by_code_and_name(setup):
    client, fake = setup
    fake.farmers += [
        {"source_record_id": "u1", "farmer_id": "FR-1", "fan": "7700000000000001", "first_name": "Abebe",
         "middle_name": "Kebede", "last_name": "Tessema", "gender": "Male", "marital_status": "married",
         "family_size": 6, "record_status": "ACTIVE", "geo_lowest_level_value_id": "ET14010101",
         "region_id": "ET14", "region_name": "Addis Ababa", "kebele_id": "ET14010101", "kebele_name": "Kebele 01",
         "phones": [{"phone_number": "0911000001", "is_primary": True}],
         "lands": [{"land_uuid": "l1", "land_id": "L-1", "ownership_type": "owner", "land_size": 1.5,
                    "area_in_hectare": 1.5, "land_kebele": "ET14010101", "certificate_provided": True,
                    "certificate_storage_id": "doc-1"}]},
        {"source_record_id": "u2", "farmer_id": "FR-2", "record_status": "ACTIVE", "geo_lowest_level_value_id": "ET14010102"},
    ]
    r = client.post("/farmer/pull", json={"kebele_code": "ET14010101"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1 and body["kebeles"] == [{"code": "ET14010101", "name": "Kebele 01"}]
    f = body["results"][0]
    assert (f["farmer_id"], f["fan"], f["name"], f["family_size"], f["state"], f["active"]) == (
        "FR-1", "7700000000000001", "ABEBE KEBEDE TESSEMA", 6, "ACTIVE", True)
    assert f["lands"][0]["land_certificate"] == {"document_id": "doc-1", "provided": True}
    assert client.post("/farmer/pull", json={"kebele_name": "  kebele 02 "}).json()["total"] == 1
    since = client.post("/farmer/pull", json={"kebele_code": "ET14010101", "last_sync_datetime": "2026-12-01T00:00:00+03:00"})
    cond = fake.searches[-1]["query"]["value"]["expression"]["query"]["$and"]
    assert since.status_code == 200 and cond[-1] == {"last_approved_at": {"$gt": "2026-11-30T21:00:00"}}
    assert client.post("/farmer/pull", json={"kebele_code": "NOPE"}).status_code == 404
    assert client.post("/farmer/pull", json={}).status_code == 400


def test_auth_required(setup):
    client, _ = setup
    assert client.post("/farmer/pull", json={"kebele_code": "ET14010101"}, headers={"Authorization": ""}).status_code == 401
    assert client.post("/farmer/pull", json={"kebele_code": "ET14010101"},
                       headers={"Authorization": "Bearer bad"}).status_code == 401
