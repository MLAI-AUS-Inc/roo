#!/usr/bin/env bash
# Deploy only the dedicated Company Context project. Existing Roo stays untouched.
set -euo pipefail
root=/srv/roo-company-context
release="$root/releases/${RELEASE_SHA:?Exact release SHA required}"
image='images.hindsight.ai/hindsight-api@sha256:a17b3b74d1daef8f74c09ec6b1e4a99b6b671106d7f296e06946982888972c93'
head=d4f8b2e6a1c9
mkdir -p "$root"
chmod 700 "$root"
export CONTEXT_RELEASE_SHA="$RELEASE_SHA"
env_file="$root/context.env"
if [ ! -f "$env_file" ]; then
  export CONTEXT_BOOTSTRAP_ROOT="$root" CONTEXT_BOOTSTRAP_IMAGE="$image"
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
 'HINDSIGHT_IMAGE':os.environ['CONTEXT_BOOTSTRAP_IMAGE'],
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
 'HINDSIGHT_API_RUN_MIGRATIONS_ON_STARTUP':'false',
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
test "$(sed -n 's/^HINDSIGHT_IMAGE=//p' "$env_file")" = "$image"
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
"${compose[@]}" pull hindsight postgres
# Verify every upstream migration before initializing any schema.
docker run --rm --entrypoint python \
  -v "$release/company-context/hindsight-schema-review.json:/review.json:ro" \
  "$image" -c '
import hashlib,importlib.util,json
from pathlib import Path
review=json.loads(Path("/review.json").read_text())
root=Path(importlib.util.find_spec("hindsight_api").origin).parent
actual={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (root/"alembic"/"versions").glob("*.py") if p.name!="__init__.py"}
expected={Path(r["path"]).name:r["sha256"] for r in review["files"]}
assert actual==expected,"Image schema differs from reviewed inventory"
print("Verified",len(expected),"upstream migration files")'
"${compose[@]}" build company-context
"${compose[@]}" up -d --wait postgres
version_exists=$("${compose[@]}" exec -T postgres psql -U context -d context -Atqc "SELECT to_regclass('public.alembic_version') IS NOT NULL")
if [ "$version_exists" = t ]; then
  actual_head=$("${compose[@]}" exec -T postgres psql -U context -d context -Atqc 'SELECT version_num FROM public.alembic_version')
  test "$actual_head" = "$head" || { echo 'Existing Company Context schema requires a separately reviewed upgrade.' >&2; exit 1; }
else
  count=$("${compose[@]}" exec -T postgres psql -U context -d context -Atqc "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'")
  test "$count" = 0 || { echo 'Refusing to initialize a nonempty, unversioned database.' >&2; exit 1; }
  "${compose[@]}" run --rm --no-deps --entrypoint hindsight-admin hindsight run-db-migration --schema public
  actual_head=$("${compose[@]}" exec -T postgres psql -U context -d context -Atqc 'SELECT version_num FROM public.alembic_version')
  test "$actual_head" = "$head"
fi
printf '%s\n' "$image" > "$root/schema-approved"
"${compose[@]}" up -d --no-build hindsight company-context
# Bank initialization is metadata only, never a document ingestion.
ready=0
for attempt in $(seq 1 24); do
  if "${compose[@]}" exec -T company-context python -c '
import json,urllib.request
base="http://hindsight:8888/v1/default/banks/mlai-public-context"
r=urllib.request.Request(base,data=json.dumps({"name":"MLAI Public Company Context"}).encode(),headers={"Content-Type":"application/json"},method="PUT")
assert urllib.request.urlopen(r,timeout=5).status==200
' >/dev/null 2>&1; then ready=1; break; fi
  sleep 5
done
test "$ready" = 1
curl --fail --silent --show-error --max-time 10 http://127.0.0.1:8090/health/ready \
  | python3 -c 'import json,os,sys; p=json.load(sys.stdin); assert p["status"]=="ok" and p["visibility"]=="public" and p["release"]==os.environ["CONTEXT_RELEASE_SHA"]; print("Company Context ready at release",p["release"])'
ln -sfn "$release" "$root/current"
"${compose[@]}" ps
