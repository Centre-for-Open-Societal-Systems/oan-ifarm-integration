#!/usr/bin/env bash
# LOCAL STACK ONLY. The registry approves Farmer registration intakes with the AWE policy
# registry.intake_form.farmer.validator-supervisor, whose approvers are Keycloak roles; the local
# stack has no Keycloak (fake IAM), so AWE can't resolve them ("Keycloak base_url not configured")
# and every ingested intake fails at "start approval".
# This points the Farmer registration form at the registry's own registry.intake_form.farmer.default
# policy instead, whose approvers are named users (stage 1: admin, alex.carter; stage 2: admin,
# nina.patel), so intakes reach approvers locally. Deployments keep validator-supervisor.
# Re-run after the registry's db-seed (it resets the configuration).
set -euo pipefail
COMPOSE_FILE="${REGISTRY_COMPOSE_FILE:-$(dirname "$0")/../../farmer-registry/local/docker-compose.yml}"

docker compose -f "$COMPOSE_FILE" exec -T postgres psql -U postgres -d farmer_registry -v ON_ERROR_STOP=1 -c "
UPDATE g2p_registry_awe_policy_configurations
   SET policy_key = 'registry.intake_form.farmer.default'
 WHERE policy_scope = 'INTAKE_FORM'
   AND register_id = 'a1a4d25a-1cd4-4356-abac-985a0b3c6bcd'
   AND intake_form_id = 'a1a4d25a-1cd4-4356-abac-8782382649';"
docker compose -f "$COMPOSE_FILE" exec -T postgres psql -U postgres -d farmer_registry -Atc "
SELECT 'Farmer registration intakes now use: ' || policy_key FROM g2p_registry_awe_policy_configurations
 WHERE intake_form_id = 'a1a4d25a-1cd4-4356-abac-8782382649';"
