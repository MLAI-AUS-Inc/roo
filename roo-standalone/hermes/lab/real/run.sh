#!/bin/sh
# The lab's jobs against the backend's real code and a throwaway database.
# See ../README.md ("Against the real backend code") before running.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
LAB=$(cd "$HERE/.." && pwd)
STANDALONE=$(cd "$LAB/../.." && pwd)
INFRA="$STANDALONE/../infra/docker-compose.hermes-infrastructure.yml"
PYTHON=${PYTHON:-$STANDALONE/.venv/bin/python}
: "${BACKEND_DIR:?Path to an mlai-backend checkout that has agent_runtime/worker_urls.py}"
: "${BACKEND_PYTHON:?Python with that checkout's requirements installed}"
: "${LAB_DATABASE_URL:?URL of a throwaway PostgreSQL database with the backend migrations already applied}"
IMAGE_TAG=${LAB_IMAGE_TAG:-roo-hermes-worker:lab}
export LAB_PORT=${LAB_PORT:-8443}
PROVIDER_PORT=${LAB_PROVIDER_PORT:-9443}
export LAB_DIR=${LAB_DIR:-$(mktemp -d /tmp/roo-hermes-real.XXXXXX)}
export LAB_SRC="$LAB" ROO_HERMES_BACKEND_HOST=backend.test
WORKER_KEY=lab-only-$(openssl rand -hex 24)
PROVIDER_KEY=lab-provider-$(openssl rand -hex 16)
RUN=lab-$(date +%s)-
PIDS=""
compose() { docker compose -f "$INFRA" -f "$HERE/compose.real.yml" "$@"; }
cleanup() {
    [ -s "$LAB_DIR/backend.pid" ] && kill "$(cat "$LAB_DIR/backend.pid")" 2>/dev/null || true
    for pid in $PIDS; do kill "$pid" 2>/dev/null || true; done
    pkill -f "$LAB/run_lab.py" 2>/dev/null || true
    compose down --volumes --remove-orphans >/dev/null 2>&1 || true
    [ "${LAB_KEEP:-}" = 1 ] || rm -rf "$LAB_DIR"
}
trap cleanup EXIT
# The backend sees only these settings: nothing from this shell or a .env file.
backend() {
    ( cd "$BACKEND_DIR" && exec env -i PATH=/usr/bin:/bin HOME="$LAB_DIR/home" PYTHONPATH="$BACKEND_DIR" PYTHONWARNINGS=ignore \
        APP_ENV=test APP_RELEASE=roo-hermes-lab DEBUG=false DJANGO_SETTINGS_MODULE=mlai.settings \
        SECRET_KEY=synthetic-lab-signing-key-not-for-deployment-0123456789 ALLOWED_HOSTS=backend.test,localhost \
        DATABASE_URL="$LAB_DATABASE_URL" CONTENT_FACTORY_URL=http://content-factory.invalid \
        CONTENT_FACTORY_API_KEY=synthetic-lab-content-key \
        AGENT_RUNTIME_ENABLED=true AGENT_RUNTIME_WORKER_ENABLED=true AGENT_RUNTIME_WORKER_KEY="$WORKER_KEY" \
        AGENT_RUNTIME_ISSUER=https://backend.test AGENT_RUNTIME_ARTIFACT_ROOT="$LAB_DIR/artifacts" \
        AGENT_RUNTIME_MODEL_BASE_URL="https://localhost:$PROVIDER_PORT/v1" AGENT_RUNTIME_MODEL_API_KEY="$PROVIDER_KEY" \
        AGENT_RUNTIME_MODEL_NAME=fixture-model AGENT_RUNTIME_MODEL_INPUT_MICROUNITS_PER_MILLION=1000000 \
        AGENT_RUNTIME_MODEL_OUTPUT_MICROUNITS_PER_MILLION=2000000 SSL_CERT_FILE="$LAB_DIR/tls/ca.crt" "$@" )
}
side() { backend "$BACKEND_PYTHON" "$HERE/backend_side.py" "$@" > "$LAB_DIR/side.out" && tail -n 1 "$LAB_DIR/side.out"; }
grant_id() { side grant > "$LAB_DIR/grant.json" && sed 's/.*"grant_id": "\([^"]*\)".*/\1/' "$LAB_DIR/grant.json"; }
worker() {  # $1 worker id, $2 output file
    env -i PATH=/usr/bin:/bin HOME="$LAB_DIR/home" PYTHONDONTWRITEBYTECODE=1 LAB_CA="$LAB_DIR/tls/ca.crt" \
        ROO_HERMES_ENABLED=true ROO_HERMES_WORKER_ID="$1" ROO_HERMES_WORKER_KEY="$WORKER_KEY" \
        ROO_HERMES_BACKEND_ORIGIN="https://localhost:$LAB_PORT" ROO_HERMES_ALLOW_PRIVATE_HTTP=true \
        ROO_HERMES_BROKER_ORIGIN=http://hermes-broker:8090 ROO_HERMES_MODEL_ORIGIN=http://hermes-broker:8090 \
        ROO_HERMES_IMAGE="$IMAGE" ROO_HERMES_STATE_ROOT="$LAB_DIR/tasks" ROO_HERMES_TIMEOUT_SECONDS=240 \
        ROO_HERMES_HEARTBEAT_SECONDS=5 \
        setpriv --reuid 10000 --regid 10000 --groups "$(stat -c %g /var/run/docker.sock)" \
        "$PYTHON" "$LAB/run_lab.py" > "$LAB_DIR/$2"
}
claim() {
    curl -s --cacert "$LAB_DIR/tls/ca.crt" -X POST "https://localhost:$LAB_PORT/api/v1/agent-runtime/internal/tasks/claim/" \
        -H "Authorization: Bearer $WORKER_KEY" -H "Content-Type: application/json" -d "{\"worker_id\":\"$1\"}"
}
task_container() { docker ps --filter label=au.mlai.hermes.managed=true --format '{{.Names}}'; }
wait_for_container() {
    for _ in $(seq 120); do [ -n "$(task_container)" ] && return 0; sleep 0.5; done
    echo "No task container started." >&2; return 1
}

[ "$(id -u)" = 0 ] || { echo "Run as root on a throwaway machine." >&2; exit 2; }
mkdir -p "$LAB_DIR/tls" "$LAB_DIR/tasks" "$LAB_DIR/home" "$LAB_DIR/artifacts" "$LAB_DIR/provider"
chmod 755 "$LAB_DIR" && chown 10000:10000 "$LAB_DIR/tasks" "$LAB_DIR/home" && chmod 700 "$LAB_DIR/tasks"
( cd "$LAB_DIR/tls"
  openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.crt -days 2 -subj "/CN=Roo Hermes lab CA" 2>/dev/null
  openssl req -newkey rsa:2048 -nodes -keyout backend.key -out backend.csr -subj "/CN=backend.test" 2>/dev/null
  printf 'subjectAltName=DNS:backend.test,DNS:localhost\n' > ext.cnf
  openssl x509 -req -in backend.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out backend.crt -days 2 -extfile ext.cnf 2>/dev/null )

echo "== database guard"
side guard
echo "== scripted provider and the backend's own code"
env -i PATH=/usr/bin:/bin LAB_PROVIDER_KEY="$PROVIDER_KEY" LAB_PROVIDER_DIR="$LAB_DIR/provider" LAB_PROVIDER_PORT="$PROVIDER_PORT" \
    LAB_PROVIDER_CERT="$LAB_DIR/tls/backend.crt" LAB_PROVIDER_KEYFILE="$LAB_DIR/tls/backend.key" \
    "$PYTHON" -I "$HERE/provider.py" > "$LAB_DIR/provider.log" 2>&1 &
PIDS="$PIDS $!"
backend "$BACKEND_PYTHON" -m gunicorn mlai.wsgi --bind "0.0.0.0:$LAB_PORT" --workers 2 --threads 4 \
    --certfile "$LAB_DIR/tls/backend.crt" --keyfile "$LAB_DIR/tls/backend.key" \
    --pid "$LAB_DIR/backend.pid" --access-logfile "$LAB_DIR/access.log" --error-logfile "$LAB_DIR/backend.log" \
    > "$LAB_DIR/backend.out" 2>&1 &
for _ in $(seq 60); do [ "$(claim startup 2>/dev/null)" = '{"task":null}' ] && break; sleep 1; done
[ "$(claim startup)" = '{"task":null}' ] || { echo "The backend did not start." >&2; tail -n 20 "$LAB_DIR/backend.log" >&2; exit 1; }
GRANT=$(grant_id)
side task "$GRANT" "${RUN}job" > "$LAB_DIR/enqueue.json"; cat "$LAB_DIR/enqueue.json"

echo "== build, broker, offline image check"
docker build -q -f "$STANDALONE/hermes/Dockerfile" -t "$IMAGE_TAG" "$STANDALONE" >/dev/null
IMAGE="${IMAGE_TAG%%:*}@$(docker image inspect "$IMAGE_TAG" --format '{{.Id}}')"
compose up -d --build >/dev/null 2>&1
docker run --rm --init --read-only --network none --cap-drop ALL --security-opt no-new-privileges:true \
    --user 10000:10000 --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
    --tmpfs /state:rw,nosuid,nodev,noexec,size=64m,uid=10000,gid=10000,mode=0700 "$IMAGE" --check

echo "== what a task container can reach"
docker run --rm --network roo-hermes-internal --env LAB_WORKER_KEY="$WORKER_KEY" -v "$LAB/probe.py:/probe.py:ro" \
    python:3.11.14-slim-bookworm@sha256:65a93d69fa75478d554f4ad27c85c1e69fa184956261b4301ebaf6dbb0a3543d \
    python -I /probe.py > "$LAB_DIR/probe.json"
cat "$LAB_DIR/probe.json"

echo "== 1. one job, start to finish"
worker roo-hermes-lab job.json; cat "$LAB_DIR/job.json"

echo "== 2. the controller dies mid-task; the lease lapses; another run finishes the task"
side task "$GRANT" "${RUN}crash" >/dev/null
worker roo-hermes-crash crash-first.json &
CONTROLLER=$!
wait_for_container
pkill -9 -f "$LAB/run_lab.py"; wait "$CONTROLLER" 2>/dev/null || true
claim second-worker > "$LAB_DIR/crash-claim-while-leased.json"
sleep 63
worker roo-hermes-recover crash.json; cat "$LAB_DIR/crash.json"

echo "== 3. a provider that reports no usage: the task runs out of model budget"
side task "$GRANT" "${RUN}budget" LAB-PROVIDER-OMITS-USAGE >/dev/null
worker roo-hermes-budget budget.json; cat "$LAB_DIR/budget.json"

echo "== 4. the owner revokes the grant mid-task"
side task "$GRANT" "${RUN}revoke" >/dev/null
worker roo-hermes-revoke revoke.json &
CONTROLLER=$!
wait_for_container
side revoke "$GRANT" >/dev/null
wait "$CONTROLLER" || true; cat "$LAB_DIR/revoke.json"

echo "== 5. which credential opens which route, before and after revocation"
GRANT2=$(grant_id)
side task "$GRANT2" "${RUN}direct" >/dev/null
direct() {
    LAB_ORIGIN="https://localhost:$LAB_PORT" LAB_CA="$LAB_DIR/tls/ca.crt" LAB_WORKER_KEY="$WORKER_KEY" \
        "$PYTHON" -I "$HERE/direct.py" "$1" "$LAB_DIR/direct-lease.json"
}
direct before > "$LAB_DIR/direct.json"
side revoke "$GRANT2" >/dev/null
direct after > "$LAB_DIR/direct-after.json"
cat "$LAB_DIR/direct.json" "$LAB_DIR/direct-after.json"

echo "== verdict"
side state "$RUN" > "$LAB_DIR/state.json"
LEFT=$(docker ps -a --filter label=au.mlai.hermes.managed=true --format '{{.Names}}' | wc -l)
"$PYTHON" -I "$HERE/verdict.py" "$LAB_DIR" "$LEFT"
