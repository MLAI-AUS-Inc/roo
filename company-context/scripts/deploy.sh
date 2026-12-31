#!/usr/bin/env bash
# Deploy only the dedicated Company Context project. Existing Roo stays untouched.
set -euo pipefail
root=/srv/roo-company-context
release="$root/releases/${RELEASE_SHA:?Exact release SHA required}"
if [[ ! ${CONTEXT_IMAGE:-} =~ ^ghcr\.io/mlai-aus-inc/roo-company-context@sha256:[a-f0-9]{64}$ ]]; then
  echo 'Expected a Company Context image pinned to its published digest.' >&2
  exit 1
fi
export CONTEXT_IMAGE
mkdir -p "$root"
chmod 700 "$root"
export CONTEXT_RELEASE_SHA="$RELEASE_SHA"
env_file="$root/context.env"
if [ ! -f "$env_file" ]; then
  export CONTEXT_BOOTSTRAP_ROOT="$root"
  python3 - <<'PY'
import os,secrets
from pathlib import Path
key=None
for source in [Path('/root/roo/roo-standalone/.env'),Path('/root/roo/src/.env')]:
    if source.is_file():
        for line in source.read_text().splitlines():
            if line.startswith('OPENAI_API_KEY='):
                candidate=line.split('=',1)[1].strip().strip('"\x27')
                if candidate.startswith('sk-') and len(candidate)>20: key=candidate
        if key: break
if not key: raise SystemExit('Provision context.env with a production provider key; no development key will be copied.')
password=secrets.token_hex(32)
values={
 'POSTGRES_IMAGE':'pgvector/pgvector:0.8.2-pg17-bookworm',
 'POSTGRES_PASSWORD':password,
 'HINDSIGHT_API_DATABASE_URL':f'postgresql://context:{password}@postgres:5432/context',
 'HINDSIGHT_API_LLM_API_KEY':key,
 'HINDSIGHT_API_LLM_MODEL':'gpt-6-luna',
 'HINDSIGHT_API_LLM_OUTPUT_LANGUAGE':'English',
 'HINDSIGHT_API_EMBEDDINGS_PROVIDER':'openai',
 'HINDSIGHT_API_EMBEDDINGS_OPENAI_MODEL':'text-embedding-3-small',
 'HINDSIGHT_API_EMBEDDINGS_OPENAI_DIMENSIONS':'384',
 'HINDSIGHT_API_RERANKER_PROVIDER':'rrf',
}
p=Path(os.environ['CONTEXT_BOOTSTRAP_ROOT'])/'context.env'
fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,'w') as out:
    for name,value in values.items(): out.write(f'{name}={value}\n')
print('Created dedicated production configuration; credentials not displayed.')
PY
fi
# Login requires an explicitly provisioned hostname and backend-side client registration.
# Never silently reuse the old static admin credential.
for setting in CONTEXT_AUTH_BACKEND_URL CONTEXT_PUBLIC_URL; do
  if ! sed -n "s/^${setting}=//p" "$env_file" | grep -q .; then
    echo "Configure $setting in context.env and register the exact auth callback in MLAI backend." >&2
    exit 1
  fi
done
read_key=$(sed -n 's/^CONTEXT_READ_API_KEY=//p' "$env_file")
if [ "${#read_key}" -lt 32 ]; then
  echo 'Configure a dedicated CONTEXT_READ_API_KEY (at least 32 characters) and the same COMPANY_CONTEXT_READ_API_KEY in Public Roo before deployment.' >&2
  exit 1
fi
test "$(stat -c %a "$env_file")" = 600
cd "$release"
compose=(docker compose --env-file "$env_file" -f infra/docker-compose.company-context.yml)
"${compose[@]}" config --quiet
# Avoid placing the existing production services under memory pressure.
available_kb=$(awk '/MemAvailable:/ {print $2}' /proc/meminfo)
echo "Available memory before deploy: ${available_kb} KB"
if ! "${compose[@]}" ps -q company-context | grep -q .; then
  test "$available_kb" -ge 786432 || { echo 'At least 768 MiB available RAM is required for the new stack.' >&2; exit 1; }
fi
docker network inspect roo-admin-gateway >/dev/null
(
  export DOCKER_CONFIG
  DOCKER_CONFIG=$(mktemp -d)
  trap 'rm -rf -- "$DOCKER_CONFIG"' EXIT
  printf '%s' "${REGISTRY_TOKEN:?Registry token required}" \
    | docker login ghcr.io --username "${REGISTRY_USER:?Registry username required}" --password-stdin
  docker pull "$CONTEXT_IMAGE"
)
unset REGISTRY_TOKEN REGISTRY_USER
"${compose[@]}" pull postgres
"${compose[@]}" up -d --wait postgres
# Stop the old Hindsight container if this host previously ran the separate service.
# Do not remove volumes or touch other Compose projects.
old_hindsight=$(docker ps -q --filter label=com.docker.compose.project=roo-company-context --filter label=com.docker.compose.service=hindsight)
if [ -n "$old_hindsight" ]; then
  docker stop --time 75 "$old_hindsight"
fi
"${compose[@]}" up -d --no-build --pull never company-context
ready=0
for attempt in $(seq 1 60); do
  if curl --fail --silent --max-time 3 http://127.0.0.1:8090/health/ready >/dev/null; then ready=1; break; fi
  sleep 5
done
test "$ready" = 1
curl --fail --silent --show-error --max-time 10 http://127.0.0.1:8090/health/ready \
  | python3 -c 'import json,os,sys; p=json.load(sys.stdin); assert p["status"]=="ok" and p["visibility"]=="public" and p["release"]==os.environ["CONTEXT_RELEASE_SHA"]; print("Company Context ready at release",p["release"])'
ln -sfn "$release" "$root/current"
"${compose[@]}" ps
