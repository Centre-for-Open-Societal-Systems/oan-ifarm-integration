# gen2-ifarm

The iFarm farmer API on the **OpenG2P Gen2 Farmer Registry**, through the registry's **Partner API** —
the same way the Pula integration ([oan-pula-integration](../oan-pula-integration)) works. It replaces
the iFarm endpoints of the earlier Odoo-based API, **except update** (no `/farmer/update`).

| iFarm call | Registry, through the Partner API |
|---|---|
| `POST /farmer/create` | A **signed intake** message: `POST /partner/ingest_data?data_model=IFARM_TO_FARMER_INTAKE`. The registry makes a *Farmer registration* intake; officers approve it (AWE); the farmer then gets its `FR-` Farmer ID. |
| `POST /farmer/create` with `check_only: true` | **DCI search** (`POST /dci/sync/search`) by FAN / Farmer ID for registered farmers, plus this service's ledger for farmers sent and not yet approved. |
| `GET /farmer/submissions/{id}` | Where a sent farmer is: `sent` → `approved` → `registered` (with its `FR-` id), or `send_failed` / `refused`. |
| `POST /farmer/pull` | **DCI search** by the kebele's Master Data code (`geo_lowest_level_value_id`), optionally changed since `last_sync_datetime` (`last_approved_at`). No limit: every page is read. |

The partner proves who it is by **signing** each intake (RS256 JWT with the body hash, 5 minutes) with the
key registered for `ifarm-partner` in **Partner Management**; the registry checks it there. There is no
bearer token to the registry. iFarm clients call this service with the same iFarm bearer tokens as
before (HS256, issuer `ati-api-ifarm`, audience `ifarm-search`).

## The create payload

The same fields as the earlier iFarm API (36 per farmer + 6 per land), plus what the registry's
*Farmer registration* form requires:

* **`consent_form`** — must be `yes`. The registry registers no farmer without the farmer's data consent;
  this service never sends consent on the farmer's behalf.
* **`income_source`** — one or more of `crop`, `livestock`, `gov_ngo`, `other`, `shop` (or their labels);
  `other_income_source` for "other".
* `other_farmer_in_household` — optional yes / no (no when not sent).

Required to create: `first_name_english`, `father_name_english`, `grandfather_name_english`, `kebele`
(Master Data code), `gender`, `date_of_birth` or `age`, `income_source`, `consent_form: yes`.
`farmer_id` is issued by the registry on approval (it is only used by `check_only`). Codes are the
registry's Master Data codes, which iFarm already uses; labels are accepted too. The full field mapping
is in [farmer-registry/docs/ifarm-intake.md](../farmer-registry/docs/ifarm-intake.md) and
[src/gen2_ifarm/mapping.py](src/gen2_ifarm/mapping.py).

Answers: `202` sent (with the registry's correlation id and a `submission_id`), `409` the farmer exists
(registered, or sent and pending), `400` / `404` a value the registry would refuse, `401` no or a bad
token, `502` the registry is unavailable. If the registry is down the farmer is kept and resent
automatically (the same `message_id`: the registry accepts it once).

## The pull answer

Per farmer: `id, farmer_id, fan, name, gender, marital_status, family_size, region(+_code), zone(+_code),
woreda(+_code), kebele(+_code), primary_phone, secondary_phone, active, state, state_label, first_name,
father_name, grandfather_name, *_amharic, is_household_head, import_source, approved_at` and `lands[]`
(`land_ownership, land_kebele, other_land_kebele, land_id, total_land_area, land_certificate{document_id,
provided}`). Send the answer's `sync_datetime` as the next `last_sync_datetime`. The Partner API returns
**registered** farmers (ACTIVE / INACTIVE); intakes waiting for approval are not in a pull.

## Registry side (farmer-registry)

iFarm is a connector of the registry, like Pula and ATI Imported Records:
`CONNECTORS["IFARM"]`, `IFARM_DATA_MODEL` in `SIGNED_DATA_MODELS`, the `ifarm_to_farmer_intake*` seed
rows and template, `geo_lowest_level_value_id` / `last_approved_at` in the Partner API's DCI search
allowlist, and the extra `farmer_reference` fields in `templates/farmer_dci_search_response.j2`.
Contract: `docs/ifarm-intake.md`; tests: `farmer-extension/tests/test_ifarm_intake.py`.

## Run it locally

1. The registry stack, from the farmer-registry checkout (`local/`, project `fr-ifarm`; real Partner
   Management from `../partner-management` instead of the stub):
   ```bash
   cd ../farmer-registry/local
   docker compose -f docker-compose.yml -f docker-compose.build-host.yml build
   docker compose up -d
   ```
2. This service:
   ```bash
   ./scripts/local_setup.sh      # signing key, ifarm-partner in Partner Management, .env
   ./scripts/local_approver.sh   # LOCAL ONLY: intakes use the registry's user-based approval policy
   docker compose up -d --build  # http://localhost:8400/docs
   ```
3. End to end (creates farmers, approves them as the officer "admin", pulls them back):
   ```bash
   python3 tests/e2e_local.py
   ```
   Unit tests (a fake registry): `pip install '.[test]' && pytest`.

Local ports: gen2-ifarm 8400 · registry Partner API 8302 · staff API 8300 · staff UI 3300 · AWE 8310 /
AWE UI 8311 · Master Data 8306 · Partner Management 8350 (keys) / 8351 (admin) · Postgres 5438.

## Deploying

* **Partner Management:** onboard `ifarm-partner` with the public key of the key this service signs with
  (`POST /partners/requests/onboarding`, then approve), as `scripts/local_setup.sh` does.
* **Registry:** the farmer-registry changes above, deployed and seeded (`db-seed`).
* **This service:** `IFARM_*` settings (`.env.example`): the Partner API URL, `ifarm-partner`, the key id and
  private key, Master Data URL with a client-credentials client, the iFarm JWT secret, and a Postgres for
  its ledger.
