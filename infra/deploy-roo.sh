#!/usr/bin/env bash
# Stop if any command fails
set -eu

# Fail before touching the existing environment if forwarding was
# misconfigured. Values are intentionally never printed.
if [ "${#SIM_PATIENT_API_KEY}" -lt 32 ] || [ "${#SIM_PATIENT_SAFETY_SALT}" -lt 32 ] || [ "${#ROO_API_KEY}" -lt 32 ]; then
  echo "Required Roo security secrets were not forwarded" >&2
  exit 1
fi
if [ "$SIM_PATIENT_API_KEY" = "$SIM_PATIENT_SAFETY_SALT" ] || [ "$SIM_PATIENT_API_KEY" = "$ROO_API_KEY" ] || [ "$SIM_PATIENT_SAFETY_SALT" = "$ROO_API_KEY" ]; then
  echo "Roo service credentials must be distinct" >&2
  exit 1
fi
ROO_PRIVATE_COMMAND_API_KEY="${ROO_PRIVATE_COMMAND_API_KEY:-}"
if [ -n "$ROO_PRIVATE_COMMAND_API_KEY" ]; then
  if ! printf '%s' "$ROO_PRIVATE_COMMAND_API_KEY" | grep -Eq '^[A-Za-z0-9_-]{32,128}$' ||
    [ "$ROO_PRIVATE_COMMAND_API_KEY" = "$ROO_API_KEY" ] ||
    [ "$ROO_PRIVATE_COMMAND_API_KEY" = "$SIM_PATIENT_API_KEY" ] ||
    [ "$ROO_PRIVATE_COMMAND_API_KEY" = "$SIM_PATIENT_SAFETY_SALT" ]; then
    echo "The Roo command credential must be a distinct URL-safe token" >&2
    exit 1
  fi
  if [ -z "${ROO_PRIVATE_BASE_URL:-}" ]; then
    echo "The private Roo base URL is required to verify the command route" >&2
    exit 1
  fi
fi
if ! printf '%s' "$RELEASE_SHA" | grep -Eq '^[0-9a-f]{40}$'; then
  echo "RELEASE_SHA must be a full 40-character Git commit SHA" >&2
  exit 1
fi
case "$MEETING_ROOM_BOOKING_ENABLED" in
  true|TRUE|True|1|yes|YES|Yes|on|ON|On) MEETING_ROOM_BOOKING_ENABLED=true ;;
  false|FALSE|False|0|no|NO|No|off|OFF|Off|"") MEETING_ROOM_BOOKING_ENABLED=false ;;
  *)
    echo "MEETING_ROOM_BOOKING_ENABLED must be true or false" >&2
    exit 1
    ;;
esac
project_id_pattern='[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}'
for scope in "${LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS:-}" "${LINEAR_MEETING_CONTEXT_PROJECTS:-}"; do
  if [ -n "$scope" ] && ! python3 -c 'import re,sys; assert re.fullmatch(sys.argv[1],sys.argv[2])' "${project_id_pattern}(,${project_id_pattern})*" "$scope"; then
    echo "Expected comma-separated Linear project UUIDs" >&2
    exit 1
  fi
done
case "$LINEAR_CHANNEL_ISSUE_WRITES_ENABLED" in
  true|TRUE|True|1|yes|YES|Yes|on|ON|On) LINEAR_CHANNEL_ISSUE_WRITES_ENABLED=true ;;
  false|FALSE|False|0|no|NO|No|off|OFF|Off|'') LINEAR_CHANNEL_ISSUE_WRITES_ENABLED=false ;;
  *) echo "LINEAR_CHANNEL_ISSUE_WRITES_ENABLED must be boolean" >&2; exit 1 ;;
esac
case "$FOUNDER_ACCOUNT_LINK_ENABLED" in
  true|TRUE|True|1|yes|YES|Yes|on|ON|On) FOUNDER_ACCOUNT_LINK_ENABLED=true ;;
  false|FALSE|False|0|no|NO|No|off|OFF|Off|'') FOUNDER_ACCOUNT_LINK_ENABLED=false ;;
  *) echo "FOUNDER_ACCOUNT_LINK_ENABLED must be boolean" >&2; exit 1 ;;
esac
# Empty inputs preserve existing Public Roo configuration.
case "${BADGE_SLACK_ACTIONS_ENABLED:-}" in
  true|false|'') ;;
  *) echo "BADGE_SLACK_ACTIONS_ENABLED must be true or false" >&2; exit 1 ;;
esac
case "${ROO_POINTS_CLAIMS_ENABLED:-}" in
  true|false|'') ;;
  *) echo "ROO_POINTS_CLAIMS_ENABLED must be true or false" >&2; exit 1 ;;
esac
case "${BADGE_NOMINATIONS_ENABLED:-}" in
  true|false|'') ;;
  *) echo "BADGE_NOMINATIONS_ENABLED must be true or false" >&2; exit 1 ;;
esac
badge_signing_secret="${BADGE_ACTION_SIGNING_SECRET:-}"
if [ -n "$badge_signing_secret" ]; then
  # Provision a URL-safe token so the value stays literal in Compose.
  case "$badge_signing_secret" in
    *[!A-Za-z0-9_-]*)
      echo "BADGE_ACTION_SIGNING_SECRET must be a URL-safe token" >&2
      exit 1
      ;;
  esac
  if [ "${#badge_signing_secret}" -lt 32 ]; then
    echo "BADGE_ACTION_SIGNING_SECRET must contain at least 32 characters" >&2
    exit 1
  fi
  if [ "$badge_signing_secret" = "$ROO_API_KEY" ] || [ "$badge_signing_secret" = "$SIM_PATIENT_API_KEY" ] || [ "$badge_signing_secret" = "$SIM_PATIENT_SAFETY_SALT" ]; then
    echo "Badge signing requires a distinct credential" >&2
    exit 1
  fi
fi
case "$COWORKING_INTENTS_V3_MIGRATION_APPROVED" in
  true|TRUE|True|1|yes|YES|Yes|on|ON|On) COWORKING_INTENTS_V3_MIGRATION_APPROVED=true ;;
  false|FALSE|False|0|no|NO|No|off|OFF|Off|'') COWORKING_INTENTS_V3_MIGRATION_APPROVED=false ;;
  *) echo "COWORKING_INTENTS_V3_MIGRATION_APPROVED must be boolean" >&2; exit 1 ;;
esac
if [ -n "$COWORKING_REPORT_SLACK_TEAM_ID" ] || [ -n "$COWORKING_REPORT_SLACK_CHANNEL_ID" ]; then
  printf '%s' "$COWORKING_REPORT_SLACK_TEAM_ID" | grep -Eq '^T[A-Z0-9]+$'
  printf '%s' "$COWORKING_REPORT_SLACK_CHANNEL_ID" | grep -Eq '^[CG][A-Z0-9]+$'
fi
if [ -n "${ROO_MANUAL_TIME_SLACK_WORKSPACE_ID:-}" ] || [ -n "${ROO_MANUAL_TIME_SLACK_REVIEW_CHANNEL_ID:-}" ]; then
  printf '%s' "${ROO_MANUAL_TIME_SLACK_WORKSPACE_ID:-}" | grep -Eq '^T[A-Z0-9]+$'
  printf '%s' "${ROO_MANUAL_TIME_SLACK_REVIEW_CHANNEL_ID:-}" | grep -Eq '^[CG][A-Z0-9]+$'
fi

# Require an explicit production grant before deploying this release.
python3 - <<'PYPOINTS'
import os
import re
for name, pattern in (
    ("POINTS_SUPER_ADMIN_SLACK_ID", r"[UW][A-Z0-9]+"),
    ("POINTS_SUPER_ADMIN_SLACK_TEAM_ID", r"T[A-Z0-9]+"),
):
    if not re.fullmatch(pattern, os.environ.get(name, "")):
        raise SystemExit(f"Configure a valid {name} before deployment")
PYPOINTS

case "${LUMA_LEGACY_SYNC_ENABLED:-true}" in
  true|false) ;;
  *) echo "LUMA_LEGACY_SYNC_ENABLED must be true or false" >&2; exit 1 ;;
esac
if [ -n "${EVENT_PHOTO_SLACK_TEAM_ID:-}" ] || [ -n "${EVENT_PHOTO_SLACK_CHANNEL_ID:-}" ]; then
  printf '%s' "${EVENT_PHOTO_SLACK_TEAM_ID:-}" | grep -Eq '^T[A-Z0-9]+$'
  printf '%s' "${EVENT_PHOTO_SLACK_CHANNEL_ID:-}" | grep -Eq '^C[A-Z0-9]+$'
fi

if [ "$ROO_HERMES_ROLLOUT" != off ]; then
  test "$COWORKING_INTENTS_V3_MIGRATION_APPROVED" = false
  printf '%s' "${PROACTIVE_TASK_API_KEY:-}" | grep -Eq '^[a-f0-9]{64}$'
  test "${#PROACTIVE_TASK_API_KEY}" = 64
else
  PROACTIVE_TASK_API_KEY=""
fi
if [ "$ROO_ROOM_ROLLOUT" != off ] && [ "$COWORKING_INTENTS_V3_MIGRATION_APPROVED" != false ]; then
  echo "A room release cannot also run a migration" >&2
  exit 1
fi

# Define deployment directory
DEPLOY_DIR="/root/roo"

# Clone the repository once, then deploy the exact workflow SHA.
if [ ! -d "$DEPLOY_DIR" ]; then
  echo "Cloning repository..."
  git clone https://github.com/MLAI-AUS-Inc/roo.git "$DEPLOY_DIR"
fi
cd "$DEPLOY_DIR"
previous_release_sha="$(git rev-parse HEAD)"
cd "$DEPLOY_DIR/roo-standalone"
previous_env_backup="$(mktemp /root/roo-public-env.XXXXXX)"
previous_env_present=0
if [ -f .env ]; then
  cp .env "$previous_env_backup"
  chmod 600 "$previous_env_backup"
  previous_env_present=1
fi
# The previous release may predate the infra/ directory move.
previous_compose_dir="../infra"
if [ -f docker-compose.yml ]; then
  previous_compose_dir="."
fi
previous_container_id="$(docker compose --env-file .env -f "$previous_compose_dir/docker-compose.yml" ps -q roo 2>/dev/null || true)"
previous_image_id=""
previous_image_ref=""
if [ -n "$previous_container_id" ]; then
  previous_image_id="$(docker inspect --format '{{.Image}}' "$previous_container_id")"
  previous_image_ref="$(docker inspect --format '{{.Config.Image}}' "$previous_container_id")"
fi
previous_bridge_mode="none"
if command -v systemctl >/dev/null 2>&1 \
  && systemctl is-active --quiet slack-bridge.service; then
  previous_bridge_mode="systemd"
elif docker compose --env-file .env -f "$previous_compose_dir/docker-compose.bridge.yml" ps \
  --services --status running | grep -qx slack-bridge; then
  previous_bridge_mode="compose"
fi

restart_bridge_for_checkout() {
  bridge_compose_file="../infra/docker-compose.bridge.yml"
  if [ -f docker-compose.bridge.yml ]; then
    bridge_compose_file="docker-compose.bridge.yml"
  fi
  case "$previous_bridge_mode" in
    systemd)
      systemctl restart slack-bridge.service
      ;;
    compose)
      docker compose --env-file .env -f "$bridge_compose_file" up -d --build \
        --force-recreate
      ;;
    none)
      return 0
      ;;
  esac
  bridge_attempt=0
  until bridge_container_id="$(docker compose --env-file .env \
    -f "$bridge_compose_file" ps -q slack-bridge)" \
    && [ -n "$bridge_container_id" ] \
    && [ "$(docker inspect --format \
      '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' \
      "$bridge_container_id")" = "healthy" ]; do
    bridge_attempt=$((bridge_attempt + 1))
    if [ "$bridge_attempt" -ge 18 ]; then
      echo "Slack bridge readiness check timed out" >&2
      return 1
    fi
    sleep 5
  done
}

service_change_started=0
schema_migration_started=0
rollback_release() {
  status="$?"
  trap - EXIT
  if [ "$status" -ne 0 ]; then
    if [ "$schema_migration_started" = "1" ]; then
      echo "Deployment failed after schema advancement; keeping Roo stopped for forward recovery" >&2
      docker compose --env-file .env -f ../infra/docker-compose.yml stop roo || true
      rm -f "$previous_env_backup"
      exit "$status"
    fi
    echo "Roo rollout failed; restoring the previous release" >&2
    if [ "$previous_env_present" -eq 1 ]; then
      cp "$previous_env_backup" "$DEPLOY_DIR/roo-standalone/.env"
      chmod 600 "$DEPLOY_DIR/roo-standalone/.env"
    else
      rm -f "$DEPLOY_DIR/roo-standalone/.env"
    fi
    cd "$DEPLOY_DIR"
    git checkout --detach "$previous_release_sha" || true
    cd "$DEPLOY_DIR/roo-standalone"
    # A failed preflight can change the built tag, but must leave
    # running services untouched, especially on a schema rejection.
    if [ -n "$previous_image_id" ] && [ -n "$previous_image_ref" ]; then
      docker image tag "$previous_image_id" "$previous_image_ref" || true
      if [ "$service_change_started" = 1 ]; then
        docker compose --env-file .env -f "$previous_compose_dir/docker-compose.yml" --ansi never up -d --no-build --force-recreate --remove-orphans || true
      fi
    fi
    # The bridge is built from the same checkout but supervised
    # separately. Restore and verify it after returning to the
    # previous source revision so a rejected candidate cannot stay
    # live beside a rolled-back Roo service.
    if [ "$service_change_started" = 1 ] && ! restart_bridge_for_checkout; then
      echo "Slack bridge rollback failed" >&2
      status=1
    fi
  fi
  rm -f "$previous_env_backup"
  exit "$status"
}
trap rollback_release EXIT

cd "$DEPLOY_DIR"
git fetch origin main
git cat-file -e "${RELEASE_SHA}^{commit}"
git merge-base --is-ancestor "$RELEASE_SHA" origin/main
git checkout --detach "$RELEASE_SHA"
test "$(git rev-parse HEAD)" = "$RELEASE_SHA"

# Go to the sub-project directory
cd "$DEPLOY_DIR/roo-standalone"

docker network inspect roo-admin-gateway >/dev/null 2>&1 \
  || docker network create roo-admin-gateway

# Update security settings without printing secret values. Rebuild
# the file atomically so duplicate/stale keys cannot win.
umask 077
touch .env
upsert_env() {
  key="$1"
  value="$2"
  tmp_file="$(mktemp .env.tmp.XXXXXX)"
  grep -v "^${key}=" .env > "$tmp_file" || true
  printf '%s=%s\n' "$key" "$value" >> "$tmp_file"
  chmod 600 "$tmp_file"
  mv "$tmp_file" .env
}
if [ "${BADGE_SLACK_ACTIONS_ENABLED:-}" = true ] && [ -z "$badge_signing_secret" ]; then
  if ! docker compose --env-file .env -f ../infra/docker-compose.yml config --format json \
    | python3 -c 'import json, sys; env = json.load(sys.stdin)["services"]["roo"]["environment"]; sys.exit(len((env.get("BADGE_ACTION_SIGNING_SECRET") or "").strip()) < 32)'; then
    echo "Badge actions require a signing secret in GitHub or the existing Public Roo environment" >&2
    exit 1
  fi
fi
upsert_env "EVENT_PHOTO_SLACK_TEAM_ID" "${EVENT_PHOTO_SLACK_TEAM_ID:-}"
upsert_env "EVENT_PHOTO_SLACK_CHANNEL_ID" "${EVENT_PHOTO_SLACK_CHANNEL_ID:-}"
upsert_env "EVENT_PHOTO_NATIVE_ROUTE_ENABLED" "${EVENT_PHOTO_NATIVE_ROUTE_ENABLED:-false}"
upsert_env "LUMA_LEGACY_SYNC_ENABLED" "${LUMA_LEGACY_SYNC_ENABLED:-true}"
upsert_env "BOOST_POST_ENFORCEMENT_REQUIRED" "true"
upsert_env "ROO_ENVIRONMENT" "production"
upsert_env "ROO_RELEASE_SHA" "$RELEASE_SHA"
# Retired features no longer consume these keys. Preserve the shared
# receipt/booking databases; removing configuration is not data deletion.
python3 -m roo.retired_feature_config .env
upsert_env "SIM_PATIENT_API_KEY" "$SIM_PATIENT_API_KEY"
upsert_env "SIM_PATIENT_SAFETY_SALT" "$SIM_PATIENT_SAFETY_SALT"
upsert_env "ROO_API_KEY" "$ROO_API_KEY"
upsert_env "ROO_PRIVATE_COMMAND_API_KEY" "${ROO_PRIVATE_COMMAND_API_KEY:-}"
upsert_env "ROO_POINTS_TOPUP_ENABLED" "true"
upsert_env "ROO_POINTS_TOPUP_BUTTONS_ENABLED" "true"
upsert_env "ROO_POINTS_STRIPE_CHECKOUT_HOSTS" "checkout.stripe.com"
upsert_env "MEETING_ROOM_BOOKING_ENABLED" "$MEETING_ROOM_BOOKING_ENABLED"
upsert_env "FOUNDER_TOOLS_LINK_ORIGINS" "https://mlai.au,https://chat.mlai.au"
upsert_env "FOUNDER_ACCOUNT_LINK_ENABLED" "$FOUNDER_ACCOUNT_LINK_ENABLED"
if [ -n "$badge_signing_secret" ]; then
  upsert_env "BADGE_ACTION_SIGNING_SECRET" "$badge_signing_secret"
fi
if [ -n "${BADGE_SLACK_ACTIONS_ENABLED:-}" ]; then
  upsert_env "BADGE_SLACK_ACTIONS_ENABLED" "$BADGE_SLACK_ACTIONS_ENABLED"
fi
if [ -n "${BADGE_NOMINATIONS_ENABLED:-}" ]; then
  upsert_env "BADGE_NOMINATIONS_ENABLED" "$BADGE_NOMINATIONS_ENABLED"
fi
if [ -n "${ROO_POINTS_CLAIMS_ENABLED:-}" ]; then
  upsert_env "ROO_POINTS_CLAIMS_ENABLED" "$ROO_POINTS_CLAIMS_ENABLED"
fi
upsert_env "ROO_MANUAL_TIME_SLACK_WORKSPACE_ID" "${ROO_MANUAL_TIME_SLACK_WORKSPACE_ID:-}"
upsert_env "ROO_MANUAL_TIME_SLACK_REVIEW_CHANNEL_ID" "${ROO_MANUAL_TIME_SLACK_REVIEW_CHANNEL_ID:-}"
upsert_env "ROO_MANUAL_TIME_CHAT_ORIGIN" "https://chat.mlai.au"
upsert_env "POINTS_SUPER_ADMIN_SLACK_ID" "$POINTS_SUPER_ADMIN_SLACK_ID"
upsert_env "POINTS_SUPER_ADMIN_SLACK_TEAM_ID" "$POINTS_SUPER_ADMIN_SLACK_TEAM_ID"
upsert_env "COWORKING_REPORT_SLACK_TEAM_ID" "$COWORKING_REPORT_SLACK_TEAM_ID"
upsert_env "COWORKING_REPORT_SLACK_CHANNEL_ID" "$COWORKING_REPORT_SLACK_CHANNEL_ID"
upsert_env "COWORKING_COVERAGE_NOTICE_ENABLED" "${COWORKING_COVERAGE_NOTICE_ENABLED:-true}"
implicit_actions="respond_in_chat,mlai-points:balance,mlai-points:topup_points"
if [ "$FOUNDER_ACCOUNT_LINK_ENABLED" = "true" ]; then
  implicit_actions="$implicit_actions,mlai-points:link_founder_account"
fi
upsert_env "ROO_IMPLICIT_ACTION_ALLOWLIST" "$implicit_actions"
upsert_env "LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS" "${LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS:-}"
upsert_env "LINEAR_MEETING_CONTEXT_PROJECTS" "${LINEAR_MEETING_CONTEXT_PROJECTS:-}"
upsert_env "LINEAR_CHANNEL_ISSUE_WRITES_ENABLED" "$LINEAR_CHANNEL_ISSUE_WRITES_ENABLED"

# Only deployment-owned Public Roo flags. No conversation grants on Admin Roo.
room_env="$(python3 roo/community/rollout.py env "$ROO_ROOM_ROLLOUT" "$ROO_HERMES_ROLLOUT" "$ROO_MEME_MODE")"
while IFS='=' read -r key value; do
  upsert_env "$key" "$value"
done <<ROOM_FLAGS
$room_env
ROOM_FLAGS
upsert_env "PROACTIVE_TASK_API_KEY" "$PROACTIVE_TASK_API_KEY"
if [ -n "${ROO_AGENDA_GRANT:-}" ]; then
  test "$COWORKING_INTENTS_V3_MIGRATION_APPROVED" = false
else
  test -z "${ROO_AGENDA_BOOTSTRAP:-}"
fi
agenda_env="$(printf '%s\n' "${ROO_AGENDA_GRANT:-}" | python3 roo/agenda_release.py env)"
while IFS='=' read -r key value; do
  upsert_env "$key" "$value"
done <<AGENDA_FLAGS
$agenda_env
AGENDA_FLAGS

# Build first, then run or validate the explicitly approved schema
# migration before any new application process can report ready.
docker compose --env-file .env -f ../infra/docker-compose.yml build roo
docker compose --env-file .env -f ../infra/docker-compose.yml run -T --rm --no-deps roo python -c \
  'from roo.config import get_settings, validate_runtime_security; settings = get_settings(); assert settings.BOOST_POST_ENFORCEMENT_REQUIRED; validate_runtime_security(settings)' </dev/null

if [ "$COWORKING_INTENTS_V3_MIGRATION_APPROVED" = "true" ]; then
  # Stop every process that can write the shared SQLite volume
  # before crossing the irreversible privacy/outbox boundary.
  service_change_started=1
  docker compose --env-file .env -f ../infra/docker-compose.yml stop roo
  schema_migration_started=1
  docker compose --env-file .env -f ../infra/docker-compose.yml run -T --rm --no-deps roo \
    python scripts/migrate_coworking_booking_intents_v3.py </dev/null
else
  docker compose --env-file .env -f ../infra/docker-compose.yml run -T --rm --no-deps roo python -c \
    'from roo.coworking_booking_intents import get_coworking_intent_store; get_coworking_intent_store().validate_schema()' \
    </dev/null
fi

docker compose --env-file .env -f ../infra/docker-compose.yml run -T --rm --no-deps roo \
  python -m roo.community.rollout verify "$ROO_ROOM_ROLLOUT" "$ROO_HERMES_ROLLOUT" "$ROO_MEME_MODE" </dev/null

# Stream the optional first-install key straight to the public volume.
# Keep it out of command arguments, Compose settings and the checkout.
agenda_check=verify
if [ -n "${ROO_AGENDA_BOOTSTRAP:-}" ]; then
  agenda_check=verify-live
fi
printf '%s\n%s' "${ROO_AGENDA_GRANT:-}" "${ROO_AGENDA_BOOTSTRAP:-}" | \
  docker compose --env-file .env -f ../infra/docker-compose.yml run -T --rm --no-deps roo \
    python -m roo.agenda_release install
unset ROO_AGENDA_BOOTSTRAP

# Count recent routing fallbacks before replacing the old container.
# Only the fixed counters leave the host.
if [ -n "$previous_container_id" ] && [ -n "${ROO_AGENDA_GRANT:-}" ] && \
  ! git -C "$DEPLOY_DIR" diff --quiet "$previous_release_sha" "$RELEASE_SHA" -- \
    roo-standalone/roo/agenda_request.py roo-standalone/roo/committee_agenda.py; then
  docker logs --since=1h --tail=10000 "$previous_container_id" 2>&1 \
    | python3 roo/community/diagnostics.py || echo "Prior routing counts unavailable"
fi

# Restart the app only after schema validation succeeds.
service_change_started=1
docker compose --env-file .env -f ../infra/docker-compose.yml up -d --no-build --remove-orphans
# Git replaces bind-mounted files when the proxy configuration changes.
# Recreate the proxy so its mount and running routes both use the new files.
if ! git -C "$DEPLOY_DIR" diff --quiet "$previous_release_sha" "$RELEASE_SHA" -- infra/nginx; then
  docker compose --env-file .env -f ../infra/docker-compose.yml up -d --no-build --no-deps --force-recreate nginx
fi

# Bounded readiness check. Never wait forever on a broken release.
ready_attempt=0
until curl --silent --show-error --fail --max-time 5 \
  http://127.0.0.1/healthz/ready >/dev/null; do
  ready_attempt=$((ready_attempt + 1))
  if [ "$ready_attempt" -ge 18 ]; then
    echo "Roo readiness check timed out" >&2
    false
  fi
  sleep 5
done

docker compose --env-file .env -f ../infra/docker-compose.yml exec -T -e EXPECTED_RELEASE_SHA="$RELEASE_SHA" -e EXPECTED_FOUNDER_ACCOUNT_LINK_ENABLED="$FOUNDER_ACCOUNT_LINK_ENABLED" roo python -c 'import os; from roo.config import get_settings; settings = get_settings(); actions = settings.implicit_action_allowlist; assert os.environ.get("ROO_RELEASE_SHA") == os.environ["EXPECTED_RELEASE_SHA"]; assert settings.FOUNDER_ACCOUNT_LINK_ENABLED is (os.environ["EXPECTED_FOUNDER_ACCOUNT_LINK_ENABLED"] == "true"); assert ("mlai-points:link_founder_account" in actions) is settings.FOUNDER_ACCOUNT_LINK_ENABLED; assert "mlai-points:link_account" not in actions; print({"release_sha": os.environ["ROO_RELEASE_SHA"], "founder_account_link_enabled": settings.FOUNDER_ACCOUNT_LINK_ENABLED, "link_action_enabled": "mlai-points:link_founder_account" in actions})'

docker compose --env-file .env -f ../infra/docker-compose.yml exec -T \
  roo python -m roo.community.rollout verify "$ROO_ROOM_ROLLOUT" "$ROO_HERMES_ROLLOUT" "$ROO_MEME_MODE"

printf '%s\n' "${ROO_AGENDA_GRANT:-}" | \
  docker compose --env-file .env -f ../infra/docker-compose.yml exec -T \
    roo python -m roo.agenda_release "$agenda_check"

docker compose --env-file .env -f ../infra/docker-compose.yml exec -T \
  -e EXPECTED_PREVIEW="${LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS:-}" \
  -e EXPECTED_ACTIVE="${LINEAR_MEETING_CONTEXT_PROJECTS:-}" \
  roo python -c '
import os
from roo.config import get_settings
from roo.linear_inference import LINEAR_SKILL_MODEL
from roo.linear_meeting_context import context_mode
settings = get_settings()
assert LINEAR_SKILL_MODEL == "gpt-6.3-astra"
assert settings.LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS == os.environ["EXPECTED_PREVIEW"]
assert settings.LINEAR_MEETING_CONTEXT_PROJECTS == os.environ["EXPECTED_ACTIVE"]
scopes = set(filter(None, (os.environ["EXPECTED_PREVIEW"] + "," + os.environ["EXPECTED_ACTIVE"]).split(",")))
print(LINEAR_SKILL_MODEL, {m: sum(context_mode(settings, p) == m for p in scopes) for m in ("preview", "active")})
'

docker compose --env-file .env -f ../infra/docker-compose.yml exec -T \
  -e EXPECTED_BADGE_SLACK_ACTIONS_ENABLED="${BADGE_SLACK_ACTIONS_ENABLED:-}" \
  -e EXPECTED_BADGE_NOMINATIONS_ENABLED="${BADGE_NOMINATIONS_ENABLED:-}" \
  roo python -c '
import os
from roo.config import get_settings

settings = get_settings()
assert settings.ROO_SURFACE == "public"
for name in ("BADGE_SLACK_ACTIONS_ENABLED", "BADGE_NOMINATIONS_ENABLED"):
    expected = os.environ["EXPECTED_" + name]
    if expected:
        assert getattr(settings, name) is (expected == "true"), name
print({"badge_slack_actions_enabled": settings.BADGE_SLACK_ACTIONS_ENABLED,
       "badge_nominations_enabled": settings.BADGE_NOMINATIONS_ENABLED})
'

docker compose --env-file .env -f ../infra/docker-compose.yml exec -T \
  -e EXPECTED_EVENT_PHOTO_SLACK_TEAM_ID="${EVENT_PHOTO_SLACK_TEAM_ID:-}" \
  -e EXPECTED_EVENT_PHOTO_SLACK_CHANNEL_ID="${EVENT_PHOTO_SLACK_CHANNEL_ID:-}" \
  roo python -c '
import os
from roo.config import get_settings

settings = get_settings()
assert settings.ROO_SURFACE == "public"
for name in ("EVENT_PHOTO_SLACK_TEAM_ID", "EVENT_PHOTO_SLACK_CHANNEL_ID"):
    assert getattr(settings, name) == os.environ["EXPECTED_" + name], name
print({"event_photo_slack_team_id": settings.EVENT_PHOTO_SLACK_TEAM_ID,
       "event_photo_slack_channel_id": settings.EVENT_PHOTO_SLACK_CHANNEL_ID,
       "startup_boost_slack_channel_id": settings.BOOST_LINK_LOVE_CHANNEL_ID})
'

if [ "$FOUNDER_ACCOUNT_LINK_ENABLED" = "true" ]; then
  docker compose --env-file .env -f ../infra/docker-compose.yml exec -T roo python -c '
import json
import urllib.request
with urllib.request.urlopen("http://127.0.0.1:8000/healthz/dependencies", timeout=8) as response:
    payload = json.load(response)
dependency = payload.get("dependencies", {}).get("mlai_backend", {})
assert payload.get("status") == "ok", payload
assert dependency.get("founder_account_link") == {
    "status": "ok",
    "contract": "slack-founder-link-v1",
}, payload
'
fi

if [ "$MEETING_ROOM_BOOKING_ENABLED" = "true" ]; then
  echo "Verifying the Meeting Room skill is enabled on Public Roo..."
  docker compose --env-file .env -f ../infra/docker-compose.yml exec -T roo python -c 'from roo.config import get_settings; settings = get_settings(); assert settings.ROO_SURFACE == "public"; assert settings.MEETING_ROOM_BOOKING_ENABLED is True; assert "meeting-room-booking" in settings.enabled_skill_names'
fi

# The cross-workspace Slack bridge is a separate Compose project.
# Rebuild it when it is already deployed, preserving its current
# supervisor instead of silently leaving old mention logic live.
if [ "$previous_bridge_mode" != "none" ]; then
  restart_bridge_for_checkout
else
  echo "Slack bridge is not deployed on this host; skipping restart"
fi

# When configured, traverse the same private-VPC base URL used by
# MLAI Backend. The malformed schema fails before any model call.
# Cross-service integration smoke owns this check when the variable
# is intentionally absent.
if [ -n "${ROO_PRIVATE_BASE_URL:-}" ]; then
  private_status="$(curl --silent --show-error --max-time 8 \
    --output /dev/null --write-out '%{http_code}' \
    --request POST "${ROO_PRIVATE_BASE_URL%/}/api/sim-patient" \
    --header "Authorization: Bearer $SIM_PATIENT_API_KEY" \
    --header 'Content-Type: application/json' \
    --data '{"question":""}')"
  if [ "$private_status" != "422" ]; then
    echo "Private authenticated validation check failed (status $private_status)" >&2
    false
  fi
fi
if [ -n "$ROO_PRIVATE_COMMAND_API_KEY" ]; then
  command_status="$(curl --silent --show-error --max-time 8 \
    --output /dev/null --write-out '%{http_code}' \
    --request POST "${ROO_PRIVATE_BASE_URL%/}/api/chat-command" \
    --header 'Content-Type: application/json' \
    --data '{}')"
  if [ "$command_status" != "401" ]; then
    echo "Private Roo command authentication check failed (status $command_status)" >&2
    false
  fi
  command_status="$(curl --silent --show-error --max-time 8 \
    --output /dev/null --write-out '%{http_code}' \
    --request POST "${ROO_PRIVATE_BASE_URL%/}/api/chat-command" \
    --header "Authorization: Bearer $ROO_PRIVATE_COMMAND_API_KEY" \
    --header 'Content-Type: application/json' \
    --data '{}')"
  if [ "$command_status" != "400" ]; then
    echo "Private Roo authenticated validation failed (status $command_status)" >&2
    false
  fi
fi

# Verify public Roo containment through the deployed public route
# while rollback state and the previous image are still retained.
# Any failure exits through rollback_release.
public_base_url="http://${ROO_PUBLIC_HOST}"
expect_public_status() {
  expected="$1"
  method="$2"
  path="$3"
  actual="$(curl --silent --show-error --max-time 8 \
    --output /dev/null --write-out '%{http_code}' \
    --request "$method" "${public_base_url}${path}")"
  if [ "$actual" != "$expected" ]; then
    echo "Public containment failed for $path (status $actual)" >&2
    exit 1
  fi
}
expect_public_status 200 GET /healthz/ready
expect_public_status 404 GET /healthz/dependencies
expect_public_status 404 GET /docs
expect_public_status 404 POST /api/mention
expect_public_status 403 POST /api/chat-command
expect_public_status 403 POST /api/community-event
expect_public_status 403 POST /api/sim-patient
expect_public_status 403 POST /api/diagnosis-check

# Clean up only after every rollback-capable gate has passed.
docker image prune -f
