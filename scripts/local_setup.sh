#!/usr/bin/env bash
# One-time local setup for gen2-ifarm against the local Farmer Registry stack
# (farmer-registry/local/docker-compose.yml, project fr-ifarm):
#   1. an RSA-2048 signing key for the partner (keys/, git-ignored)
#   2. the partner "ifarm-partner" with that key in Partner Management: onboarding request + approval
#      (the local staff-portal-api has admin auth off; in a deployment use a staff token with partner_manager)
#   3. .env for docker compose
# Re-running keeps the key and the JWT secret; a partner that already exists gets a key update instead.
set -euo pipefail
cd "$(dirname "$0")/.."

PARTNER_ID="${IFARM_SENDER_ID:-ifarm-partner}"
KID="${IFARM_SIGNING_KID:-ifarm-local-1}"
PM_ADMIN="${PM_ADMIN_URL:-http://localhost:8351}"     # Partner Management staff-portal-api
PM_KEYS="${PM_KEYS_URL:-http://localhost:8350}"       # Partner Management partner-api

mkdir -p keys
if [ ! -f "keys/$PARTNER_ID.pem" ]; then
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "keys/$PARTNER_ID.pem" 2>/dev/null
  echo "Generated keys/$PARTNER_ID.pem"
fi
openssl pkey -in "keys/$PARTNER_ID.pem" -pubout -out "keys/$PARTNER_ID.pub.pem"

python3 - "$PM_ADMIN" "$PARTNER_ID" "$KID" "keys/$PARTNER_ID.pub.pem" <<'PY'
import json, sys, urllib.request, urllib.error
admin, partner, kid, pub = sys.argv[1:]
public_key = open(pub).read()

def call(method, path, body=None):
    req = urllib.request.Request(admin + path, method=method, headers={"Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")

status, existing = call("GET", f"/partners/{partner}")
keys = [{"kid": kid, "algorithm": "RS256", "public_key": public_key}]
if status == 200:
    status, keylist = call("GET", f"/partners/{partner}/keys")
    have = [k for k in (keylist if isinstance(keylist, list) else keylist.get("keys", []))
            if k.get("kid") == kid and k.get("status") == "active"]
    if have:
        print(f"Partner {partner} already active with key {kid}")
        sys.exit(0)
    status, request = call("POST", "/partners/requests/key-update",
                           {"partner_id": partner, "description": "gen2-ifarm local key", "keys": keys, "revoke_kids": []})
else:
    status, request = call("POST", "/partners/requests/onboarding",
                           {"partner_id": partner, "name": "iFarm", "org_name": "ATI",
                            "description": "iFarm integration (gen2-ifarm)", "keys": keys})
if status not in (200, 201):
    sys.exit(f"Partner Management refused the request: {status} {request}")
request_id = request.get("id") or request.get("request_id")
status, approved = call("POST", f"/partners/requests/{request_id}/approve", {"notes": "gen2-ifarm local setup"})
if status not in (200, 201):
    sys.exit(f"Approval failed: {status} {approved}")
print(f"Partner {partner} onboarded and approved with key {kid}")
PY

curl -fsS "$PM_KEYS/keys/$PARTNER_ID/$KID" >/dev/null && echo "Partner Management serves $PARTNER_ID/$KID"

SECRET=$(grep -s '^IFARM_AUTH_JWT_SECRET_KEY=' .env | cut -d= -f2- || true)
SECRET="${SECRET:-$(openssl rand -hex 32)}"
PEM=$(awk 'BEGIN{ORS="\\n"} {print}' "keys/$PARTNER_ID.pem")
cat > .env <<EOF
IFARM_AUTH_JWT_SECRET_KEY=$SECRET
IFARM_AUTH_JWT_ISSUER=ati-api-ifarm
IFARM_AUTH_JWT_AUDIENCE=ifarm-search
IFARM_PARTNER_API_URL=http://partner-api:8000
IFARM_SENDER_ID=$PARTNER_ID
IFARM_SIGNING_KID=$KID
IFARM_SIGNING_PRIVATE_KEY_PEM=$PEM
IFARM_INTAKE_DATA_MODEL=IFARM_TO_FARMER_INTAKE
IFARM_MASTER_DATA_URL=http://master-data-api:8000
IFARM_MASTER_DATA_TOKEN_URL=http://fake-iam:8000/token
IFARM_MASTER_DATA_CLIENT_ID=farmer-registry-service
IFARM_MASTER_DATA_CLIENT_SECRET=local-dev
EOF
echo "Wrote .env"
