#!/bin/sh
set -eu

SERVICE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$SERVICE_DIR"

export CONTEXT_AUTH_BACKEND_URL="${CONTEXT_AUTH_BACKEND_URL:-http://127.0.0.1:8000}"
export CONTEXT_AUTH_BROWSER_URL="${CONTEXT_AUTH_BROWSER_URL:-$CONTEXT_AUTH_BACKEND_URL}"
export CONTEXT_PUBLIC_URL="${CONTEXT_PUBLIC_URL:-http://127.0.0.1:5173}"
export CONTEXT_AUTH_CLIENT_ID="${CONTEXT_AUTH_CLIENT_ID:-company-context}"
export CONTEXT_AUTH_AUDIENCE="${CONTEXT_AUTH_AUDIENCE:-company-context}"
export CONTEXT_DATA_DIR="${CONTEXT_DATA_DIR:-$SERVICE_DIR/data}"
if [ -z "${CONTEXT_READ_API_KEY:-}" ] && [ -r "$SERVICE_DIR/data/read-api-key" ]; then
    CONTEXT_READ_API_KEY=$(cat "$SERVICE_DIR/data/read-api-key")
    export CONTEXT_READ_API_KEY
fi
export HINDSIGHT_URL="${HINDSIGHT_URL:-http://127.0.0.1:8888}"
export HINDSIGHT_BANK_ID="${HINDSIGHT_BANK_ID:-mlai-public-context}"
if [ -z "${HINDSIGHT_API_KEY:-}" ] && [ -r "$SERVICE_DIR/data/hindsight-local-key" ]; then
    HINDSIGHT_API_KEY=$(cat "$SERVICE_DIR/data/hindsight-local-key")
    export HINDSIGHT_API_KEY
fi

if [ -x "$SERVICE_DIR/.venv/bin/python" ]; then
    PYTHON="$SERVICE_DIR/.venv/bin/python"
elif [ -n "${VIRTUAL_ENV:-}" ]; then
    PYTHON="$VIRTUAL_ENV/bin/python"
else
    printf '%s\n' 'Create the Company Context environment first:' \
        "  python3.11 -m venv $SERVICE_DIR/.venv" \
        "  $SERVICE_DIR/.venv/bin/pip install -r $SERVICE_DIR/requirements.txt" >&2
    exit 1
fi

if ! "$PYTHON" -c 'import sys; assert sys.version_info >= (3, 11); import fastapi, httpx, uvicorn' >/dev/null 2>&1; then
    printf '%s\n' "Python 3.11+ and Company Context dependencies are required in $PYTHON." \
        "Install them with: $PYTHON -m pip install -r $SERVICE_DIR/requirements.txt" >&2
    exit 1
fi

exec "$PYTHON" -m uvicorn context_service.api.app:app --host 127.0.0.1 --port 8010 --reload "$@"
