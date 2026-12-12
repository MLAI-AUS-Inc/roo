#!/bin/sh
# Disposable end-to-end check of the Hermes task worker. See README.md.
# Needs root, Docker with Compose, openssl, setpriv and a Python with Roo's
# requirements. Touches no real backend, model, Slack workspace or member data.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
STANDALONE=$(cd "$HERE/../.." && pwd)
INFRA="$STANDALONE/../infra/docker-compose.hermes-infrastructure.yml"
PYTHON=${PYTHON:-$STANDALONE/.venv/bin/python}
IMAGE_TAG=${LAB_IMAGE_TAG:-roo-hermes-worker:lab}
export LAB_PORT=${LAB_PORT:-8443}
export LAB_DIR=${LAB_DIR:-$(mktemp -d /tmp/roo-hermes-lab.XXXXXX)}
export LAB_WORKER_KEY=lab-only-$(openssl rand -hex 24)
export ROO_HERMES_BACKEND_HOST=backend.test
export LAB_SRC="$HERE"
compose() { docker compose -f "$INFRA" -f "$HERE/compose.lab.yml" "$@"; }
cleanup() {
    compose down --volumes --remove-orphans >/dev/null 2>&1 || true
    [ "${LAB_KEEP:-}" = 1 ] || rm -rf "$LAB_DIR"
}
trap cleanup EXIT

[ "$(id -u)" = 0 ] || { echo "Run as root on a throwaway machine." >&2; exit 2; }
mkdir -p "$LAB_DIR/tls" "$LAB_DIR/journal" "$LAB_DIR/tasks" "$LAB_DIR/home"
chmod 755 "$LAB_DIR" && chmod 777 "$LAB_DIR/journal"
chown 10000:10000 "$LAB_DIR/tasks" "$LAB_DIR/home" && chmod 700 "$LAB_DIR/tasks"

# Throwaway authority: the broker verifies the stand-in backend exactly as it
# would verify the real one, with this CA in place of the public roots.
( cd "$LAB_DIR/tls"
  openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.crt -days 2 -subj "/CN=Roo Hermes lab CA" 2>/dev/null
  openssl req -newkey rsa:2048 -nodes -keyout backend.key -out backend.csr -subj "/CN=backend.test" 2>/dev/null
  printf 'subjectAltName=DNS:backend.test,DNS:localhost\n' > ext.cnf
  openssl x509 -req -in backend.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out backend.crt -days 2 -extfile ext.cnf 2>/dev/null
  chmod 644 backend.key )

echo "== build"
docker build -q -f "$STANDALONE/hermes/Dockerfile" -t "$IMAGE_TAG" "$STANDALONE" >/dev/null
IMAGE="${IMAGE_TAG%%:*}@$(docker image inspect "$IMAGE_TAG" --format '{{.Id}}')"
compose up -d --build >/dev/null 2>&1
for _ in $(seq 30); do
    [ -s "$LAB_DIR/journal/journal.jsonl" ] && break
    sleep 1
done
[ -s "$LAB_DIR/journal/journal.jsonl" ] || { echo "The stand-in backend did not start." >&2; compose logs lab-backend >&2; exit 1; }

echo "== offline image check"
docker run --rm --init --read-only --network none --cap-drop ALL --security-opt no-new-privileges:true \
    --user 10000:10000 --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
    --tmpfs /state:rw,nosuid,nodev,noexec,size=64m,uid=10000,gid=10000,mode=0700 "$IMAGE" --check

echo "== what a task container can reach"
docker run --rm --network roo-hermes-internal --env LAB_WORKER_KEY -v "$HERE/probe.py:/probe.py:ro" \
    python:3.11.14-slim-bookworm@sha256:65a93d69fa75478d554f4ad27c85c1e69fa184956261b4301ebaf6dbb0a3543d \
    python -I /probe.py > "$LAB_DIR/probe.json"
cat "$LAB_DIR/probe.json"

echo "== two fixture tasks through the worker: one that finishes, one whose model calls are refused"
env -i PATH=/usr/bin:/bin HOME="$LAB_DIR/home" PYTHONDONTWRITEBYTECODE=1 LAB_CA="$LAB_DIR/tls/ca.crt" LAB_RUNS=3 \
    ROO_HERMES_ENABLED=true ROO_HERMES_WORKER_ID=roo-hermes-lab ROO_HERMES_WORKER_KEY="$LAB_WORKER_KEY" \
    ROO_HERMES_BACKEND_ORIGIN="https://localhost:$LAB_PORT" ROO_HERMES_ALLOW_PRIVATE_HTTP=true \
    ROO_HERMES_BROKER_ORIGIN=http://hermes-broker:8090 ROO_HERMES_MODEL_ORIGIN=http://hermes-broker:8090 \
    ROO_HERMES_IMAGE="$IMAGE" ROO_HERMES_STATE_ROOT="$LAB_DIR/tasks" ROO_HERMES_TIMEOUT_SECONDS=240 \
    ROO_HERMES_HEARTBEAT_SECONDS=5 \
    setpriv --reuid 10000 --regid 10000 --groups "$(stat -c %g /var/run/docker.sock)" \
    "$PYTHON" "$HERE/run_lab.py" > "$LAB_DIR/worker.json"
cat "$LAB_DIR/worker.json"

echo "== verdict"
LEFT=$(docker ps -a --filter label=au.mlai.hermes.managed=true --format '{{.Names}}' | wc -l)
"$PYTHON" "$HERE/verdict.py" "$LAB_DIR" "$LEFT"
