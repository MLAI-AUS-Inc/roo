"""Direct calls to the backend's worker routes: which credential opens which route, before and after revocation."""
import json
import os
import ssl
import sys
import urllib.error
import urllib.request

BASE = os.environ["LAB_ORIGIN"] + "/api/v1/agent-runtime/"
CONTEXT = ssl.create_default_context(cafile=os.environ["LAB_CA"])
KEY = os.environ["LAB_WORKER_KEY"]
PHASE, LEASE_FILE = sys.argv[1], sys.argv[2]


def post(path, token, body):
    request = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30, context=CONTEXT) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()[:120]


rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
chat = {"model": "fixture-model", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 16}
model = "model/v1/chat/completions"
if PHASE == "before":
    status, claimed = post("internal/tasks/claim/", KEY, {"worker_id": "direct-check"})
    task = claimed["task"]
    # Lab-only credentials for a fixture task; the file is removed with the lab directory.
    with open(os.open(LEASE_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        json.dump(task, stream)
    lease = {"lease_token": task["lease_token"], "lease_epoch": task["lease_epoch"]}
    beat = f"internal/tasks/{task['task_id']}/heartbeat/"
    print(json.dumps({
        "claim": status,
        "tools_with_tool_credential": post("mcp/", task["tool_token"], rpc)[0],
        "tools_with_model_credential": post("mcp/", task["model_token"], rpc)[0],
        "tools_with_worker_key": post("mcp/", KEY, rpc)[0],
        "model_with_tool_credential": post(model, task["tool_token"], chat)[0],
        "model_with_worker_key": post(model, KEY, chat)[0],
        "model_other_model_name": post(model, task["model_token"], {**chat, "model": "other"})[0],
        "model_extra_parameter": post(model, task["model_token"], {**chat, "user": "x"})[0],
        "heartbeat_wrong_epoch": post(beat, KEY, {**lease, "lease_epoch": task["lease_epoch"] + 1})[0],
        "heartbeat": post(beat, KEY, lease)[0],
    }))
else:
    with open(LEASE_FILE) as stream:
        task = json.load(stream)
    lease = {"lease_token": task["lease_token"], "lease_epoch": task["lease_epoch"]}
    print(json.dumps({
        "tools": post("mcp/", task["tool_token"], rpc)[0],
        "model": post(model, task["model_token"], chat)[0],
        "heartbeat": post(f"internal/tasks/{task['task_id']}/heartbeat/", KEY, lease)[0],
        "complete": post(f"internal/tasks/{task['task_id']}/complete/", KEY, {**lease, "result": {"text": "late"}})[0],
        "claim": post("internal/tasks/claim/", KEY, {"worker_id": "direct-check"})[1],
    }))
