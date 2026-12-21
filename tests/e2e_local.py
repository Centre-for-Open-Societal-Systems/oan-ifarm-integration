"""End-to-end test of gen2-ifarm against the LOCAL Farmer Registry stack (not run by pytest).

    python3 tests/e2e_local.py

Needs: farmer-registry/local (project fr-ifarm) up, ./scripts/local_setup.sh and
./scripts/local_approver.sh run, and gen2-ifarm up (docker compose up -d). Approves intakes the way
a registry officer does (AWE decisions as "admin"), and reads the registry database only to show
where each farmer is. Every run uses new FANs.
"""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REGISTRY_COMPOSE = os.path.join(ROOT, "..", "farmer-registry", "local", "docker-compose.yml")
API = os.environ.get("IFARM_API", "http://localhost:8400")
PARTNER_API = os.environ.get("REGISTRY_PARTNER_API", "http://localhost:8302")
AWE = os.environ.get("AWE_URL", "http://localhost:8310")
KEBELE, KEBELE_NAME, OTHER_KEBELE = "20106101001", "Chifra 01", "20106101002"
RUN = datetime.now().strftime("%m%d%H%M%S")  # 10 digits: FANs of this run are 66<RUN><nnnn>
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"

results = []


def check(name, ok, detail=""):
    ok = bool(ok)
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  -- {str(detail)[:400]}" if detail and not ok else ""), flush=True)
    return ok


def env(name):
    for line in open(os.path.join(ROOT, ".env")):
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip()


def ifarm_token():
    import hmac, hashlib  # HS256 without dependencies

    def b64(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
    header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    now = int(time.time())
    claims = b64(json.dumps({"sub": "e2e-local", "iss": "ati-api-ifarm", "aud": "ifarm-search",
                             "iat": now, "exp": now + 3600}).encode())
    sig = hmac.new(env("IFARM_AUTH_JWT_SECRET_KEY").encode(), f"{header}.{claims}".encode(), hashlib.sha256).digest()
    return f"{header}.{claims}.{b64(sig)}"


TOKEN = ifarm_token()


def call(method, url, body=None, token=TOKEN, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except ValueError:
            return e.code, {}


def api(path, body=None, token=TOKEN, method="POST"):
    return call(method, API + path, body, token)


def err(b):
    return " | ".join(e.get("message", "") for e in b.get("errors", [])) if isinstance(b, dict) else str(b)


def sql(db, query):
    out = subprocess.check_output(["docker", "compose", "-f", REGISTRY_COMPOSE, "exec", "-T", "postgres", "psql",
                                   "-U", "postgres", "-d", db, "-AtF", "\t", "-c", query], text=True).strip("\n")
    return [line.split("\t") for line in out.splitlines()] if out else []


def wait(what, fn, timeout=240, every=5):
    end = time.time() + timeout
    while time.time() < end:
        value = fn()
        if value:
            return value
        time.sleep(every)
    print(f"      (timed out waiting for {what})", flush=True)
    return None


def awe_admin_token():
    container = subprocess.check_output(["docker", "compose", "-f", REGISTRY_COMPOSE, "ps", "-q", "fake-iam"], text=True).strip()
    return subprocess.check_output(["docker", "exec", container, "python3", "-c",
                                    "import importlib.util as u; s=u.spec_from_file_location('f','/app/fake_iam.py');"
                                    "m=u.module_from_spec(s); s.loader.exec_module(m); print(m.make_token('admin'))"],
                                   text=True).strip().splitlines()[-1]


def approve(request_id, token):
    """Both stages of registry.intake_form.farmer.default, as the officer "admin"."""
    for _ in range(2):
        def open_task():
            status, body = call("GET", f"{AWE}/v1/awe/tasks?assignee=admin&status=open&request_id={request_id}", token=token)
            return (body.get("items") or [None])[0] if status == 200 else None
        task = wait("an open AWE task", open_task, timeout=60, every=2)
        if not task:
            return False
        status, _ = call("POST", f"{AWE}/v1/awe/tasks/{task['id']}/decision",
                         {"action": "approve", "comment": "gen2-ifarm e2e"}, token=token)
        if status != 201:
            return False
    return True


def farmer(n, **extra):
    base = {
        "national_fan": f"66{RUN}{n:04d}",  # 16 digits, new every run
        "primary_phone_number": f"+2519{RUN[-8:]}",
        "household_head": "yes", "is_psnp_user": "no", "consent_form": "yes", "kebele": KEBELE,
        "language": "Amharic", "first_name_english": f"Efarmer{'AB'[n - 1] if n < 3 else 'Z'}", "father_name_english": "Test",
        "grandfather_name_english": "Gentwo", "first_name_amharic": "ገበሬ", "father_name_amharic": "ሙከራ",
        "grandfather_name_amharic": "ሁለት", "gender": "Male" if n % 2 else "Female", "date_of_birth": "1984-05-06",
        "farming_type": "Mixed Farming", "marital_status": "Married", "number_of_males_in_family": 3,
        "number_of_females_in_family": 2, "number_of_children_in_family": 2, "education_level": "basic",
        "income_source": ["crop", "livestock"], "location": {"latitude": 12.05, "longitude": 40.6},
        "data_enumerator_name": "Selam Tesfaye", "data_enumerator_id": "enum-0457", "data_collection_date": "2026-12-17",
    }
    base.update(extra)
    return base


print(f"run {RUN}: gen2-ifarm {API}, registry partner API {PARTNER_API}\n", flush=True)

# ───────────── auth and validation (nothing reaches the registry) ─────────────
check("A1 no token -> 401", api("/farmer/pull", {"kebele_code": KEBELE}, token=None)[0] == 401)
check("A2 bad token -> 401", api("/farmer/pull", {"kebele_code": KEBELE}, token="x.y.z")[0] == 401)
for name, change, code, text in [
    ("V1 no consent -> 400", {"consent_form": "no"}, 400, "consent_form must be yes"),
    ("V2 no income source -> 400", {"income_source": None}, 400, "income_source"),
    ("V3 bad gender -> 400", {"gender": "X"}, 400, "Invalid gender"),
    ("V4 unknown kebele -> 404", {"kebele": "999"}, 404, "not found"),
    ("V5 woreda not the kebele's -> 400", {"woreda": "ET999999"}, 400, "does not match"),
    ("V6 bad FAN -> 400", {"national_fan": "123"}, 400, "16 digits"),
    ("V7 location outside Ethiopia -> 400", {"location": {"latitude": 1, "longitude": 1}}, 400, "outside Ethiopia"),
    ("V8 bad land ownership -> 400", {"lands": [{"land_ownership": "borrowed"}]}, 400, "land_ownership"),
    ("V9 missing names -> 400", {"first_name_english": None}, 400, "Missing required"),
    ("V10 digits in an English name -> 400", {"first_name_english": "Abebe2"}, 400, "letters only"),
    ("V11 no phone -> 400", {"primary_phone_number": None}, 400, "primary_phone_number"),
]:
    status, body = api("/farmer/create", farmer(9, **change))
    check(name, status == code and text in err(body), f"{status} {err(body)}")

# ───────────── create farmer A: intake through the Partner API ─────────────
A = farmer(1, lands=[
    {"land_ownership": "owner", "land_kebele": KEBELE, "land_id": f"L-{RUN}-1", "total_land_area": 1.25,
     "land_certificate": {"filename": "certificate_A.pdf", "data": base64.b64encode(PDF).decode()}},
    {"land_ownership": "crop_share", "land_kebele": "other", "other_land_kebele": "Gende Gara", "land_id": f"L-{RUN}-2",
     "total_land_area": 0.5}])
fan_a = A["national_fan"]
status, body = api("/farmer/create", {"check_only": True, "national_fan": fan_a})
check("C1 check_only before create: does not exist", status == 200 and body["exists"] is False, body)
status, created = api("/farmer/create", A)
check("C2 create -> 202 sent, with the registry's correlation id", status == 202 and created.get("status") == "sent"
      and created.get("correlation_id"), f"{status} {created}")
sub_a = created.get("submission_id")
status, body = api("/farmer/create", A)
check("C3 same farmer again -> 409 (pending)", status == 409 and "pending" in err(body), f"{status} {err(body)}")
status, body = api("/farmer/create", {"check_only": True, "national_fan": fan_a})
check("C4 check_only after create: exists, pending", body.get("exists") and body["matches"][0]["state"] == "pending", body)

# a message signed with a key Partner Management doesn't hold is refused by the registry
from cryptography.hazmat.primitives import serialization  # noqa: E402  (only for this check)
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
import hashlib, jwt as pyjwt  # noqa: E401,E402
other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
message = {"search_response": [{"data": {"reg_type": "Farmer", "reg_record_type": "Farmer", "reg_records": [{"sections": {}}]}}]}
now = int(time.time())
forged = pyjwt.encode({"iss": "ifarm-partner", "iat": now, "exp": now + 300, "message_id": f"forged:{RUN}",
                       "body_sha256": hashlib.sha256(json.dumps(message, sort_keys=True, separators=(",", ":")).encode()).hexdigest()},
                      other_key, algorithm="RS256", headers={"kid": env("IFARM_SIGNING_KID")})
status, body = call("POST", f"{PARTNER_API}/partner/ingest_data?data_model=IFARM_TO_FARMER_INTAKE",
                    {"signature": forged, "header": {"message_id": f"forged:{RUN}", "sender_id": "ifarm-partner",
                                                     "signature_algorithm": "RS256"}, "message": message}, token=None)
# The registry raises "401: Invalid Farmer partner message signature" but answers it as an error
# body (SYS-ERR-001); what matters is that it isn't acknowledged and nothing is stored.
stored = sql("farmer_registry", f"select count(*) from incoming_raw_data where ingest_message_id = 'forged:{RUN}'")
check("S1 registry refuses a message not signed with ifarm-partner's key (Partner Management): no ACK, not stored",
      '"ACK"' not in json.dumps(body) and stored == [["0"]], f"{status} {body} stored={stored}")

# ───────────── in the registry: intake, approval, FR- id ─────────────
message_id = created.get("message_id", "")
intake = wait("the intake", lambda: sql("farmer_registry",
    f"select s.submission_id, s.draft_status, s.approval_status, coalesce(s.awe_request_id::text,''), s.created_by, "
    f"s.partner_id, coalesce(s.remarks,'') from incoming_raw_data r join incoming_classified_data c using (ingest_id) "
    f"join g2p_intake_form_submissions s on s.submission_id::text = c.intake_form_submission_id::text "
    f"where r.ingest_message_id = '{message_id}' and coalesce(s.awe_request_id::text,'') <> ''"))
row = intake[0] if intake else [None] * 7
check("R1 registry made a Farmer registration intake, by 'iFarm Integration' from ifarm-partner",
      intake and row[4] == "iFarm Integration" and row[5] == "ifarm-partner", row)
check("R2 intake submitted (FINAL, no remarks) and sent to approval (AWE request)",
      intake and row[1] == "FINAL" and row[3] and not row[6], row)
awe_token = awe_admin_token()
check("R3 officer approves both stages in AWE", intake and approve(row[3], awe_token))
fr = wait("the FR- Farmer ID", lambda: next((r[0] for r in sql("farmer_registry",
          f"select functional_record_id from g2p_register_farmers where foundational_id = '{fan_a}'") if r[0].startswith("FR-")), None))
check("R4 farmer registered with an FR- Farmer ID", fr, fr)
status, sub = api(f"/farmer/submissions/{sub_a}", method="GET")
check("R5 gen2-ifarm submission status: registered, with the Farmer ID", sub.get("status") == "registered"
      and sub.get("farmer_id") == fr, sub)

# ───────────── existence check through the Partner API ─────────────
for name, body_in in [("E1 check_only by FAN -> registered", {"check_only": True, "national_fan": fan_a}),
                      ("E2 check_only by Farmer ID -> registered", {"check_only": True, "farmer_id": fr})]:
    status, body = api("/farmer/create", body_in)
    m = (body.get("matches") or [{}])[0]
    check(name, status == 200 and body.get("exists") and m.get("state") == "registered" and m.get("farmer_id") == fr
          and m.get("full_name") == "EFARMERA TEST GENTWO", body)
status, body = api("/farmer/create", {"check_only": True, "farmer_id": "FR-0000000000"})
check("E3 unknown Farmer ID -> does not exist", status == 200 and body.get("exists") is False, body)

# ───────────── pull through the Partner API ─────────────
status, pulled = api("/farmer/pull", {"kebele_code": KEBELE})
mine = next((r for r in pulled.get("results", []) if r["farmer_id"] == fr), None)
check("P1 pull by kebele code returns the farmer", status == 200 and mine, f"{status} {pulled}")
if mine:
    want = {"fan": fan_a, "name": "EFARMERA TEST GENTWO", "gender": "Male", "marital_status": "married",
            "family_size": 5, "region": "Afar", "woreda": "Chifra", "kebele": KEBELE_NAME, "kebele_code": KEBELE,
            "primary_phone": f"09{RUN[-8:]}", "state": "ACTIVE", "active": True, "first_name": "EfarmerA",
            "father_name": "Test", "grandfather_name": "Gentwo", "first_name_amharic": "ገበሬ",
            "is_household_head": True, "import_source": "IFARM"}
    bad = {k: (mine.get(k), v) for k, v in want.items() if mine.get(k) != v}
    check("P2 pulled fields match what was sent", not bad, bad)
    lands = {l["land_id"]: l for l in mine.get("lands", [])}
    l1, l2 = lands.get(f"L-{RUN}-1", {}), lands.get(f"L-{RUN}-2", {})
    check("P3 lands: ownership, kebele, other kebele, id, area, certificate",
          len(lands) == 2 and l1.get("land_ownership") == "owner" and l1.get("land_kebele") == KEBELE_NAME
          and l1.get("total_land_area") == 1.25 and (l1.get("land_certificate") or {}).get("provided") is True
          and (l1.get("land_certificate") or {}).get("document_id")
          and l2.get("land_ownership") == "crop_share" and l2.get("land_kebele") is None
          and l2.get("other_land_kebele") == "Gende Gara"
          and l2.get("total_land_area") == 0.5, mine.get("lands"))
sync1 = pulled.get("sync_datetime")
status, body = api("/farmer/pull", {"kebele_name": KEBELE_NAME.lower()})
check("P4 pull by kebele name (case-insensitive) -> same farmer", status == 200 and any(r["farmer_id"] == fr for r in body["results"]), body)
status, body = api("/farmer/pull", {"kebele_code": KEBELE, "kebele_name": KEBELE_NAME})
check("P5 pull by code and name -> same farmer", status == 200 and any(r["farmer_id"] == fr for r in body["results"]), body)
check("P6 pull: code and name of different kebeles -> 404", api("/farmer/pull", {"kebele_code": KEBELE, "kebele_name": "Nowhere"})[0] == 404)
check("P7 pull: unknown kebele -> 404", api("/farmer/pull", {"kebele_code": "999"})[0] == 404)
check("P8 pull: no kebele -> 400", api("/farmer/pull", {})[0] == 400)
status, body = api("/farmer/pull", {"kebele_code": KEBELE, "last_sync_datetime": sync1})
check("P9 pull since the last sync, nothing new -> 0", status == 200 and body["total"] == 0, body)

# a second farmer, approved after that sync, is the only one pulled since it
B = farmer(2, primary_phone_number=f"+2519{RUN[-7:]}2")
status, created_b = api("/farmer/create", B)
intake_b = wait("farmer B's intake", lambda: sql("farmer_registry",
    f"select coalesce(s.awe_request_id::text,'') from incoming_raw_data r join incoming_classified_data c using (ingest_id) "
    f"join g2p_intake_form_submissions s on s.submission_id::text = c.intake_form_submission_id::text "
    f"where r.ingest_message_id = '{created_b.get('message_id')}' and coalesce(s.awe_request_id::text,'') <> ''"))
ok_b = intake_b and approve(intake_b[0][0], awe_token)
fr_b = ok_b and wait("farmer B's FR- id", lambda: next((r[0] for r in sql("farmer_registry",
       f"select functional_record_id from g2p_register_farmers where foundational_id = '{B['national_fan']}'") if r[0].startswith("FR-")), None))
status, body = api("/farmer/pull", {"kebele_code": KEBELE, "last_sync_datetime": sync1})
check("P10 after farmer B is approved, pull since the last sync -> only B",
      fr_b and status == 200 and [r["farmer_id"] for r in body["results"]] == [fr_b], f"{fr_b} {body.get('results') and [r['farmer_id'] for r in body['results']]}")
status, body = api("/farmer/pull", {"kebele_code": KEBELE})
ids = [r["farmer_id"] for r in body.get("results", [])]
check("P11 full pull (no last_sync) -> A and B, with all of the kebele's farmers", fr in ids and fr_b in ids, ids)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
