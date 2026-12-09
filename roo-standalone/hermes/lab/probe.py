"""What a task container can reach. Runs on the task network before the job."""
import json
import urllib.error
import urllib.request


def post(path, token):
    request = urllib.request.Request(
        "http://hermes-broker:8090" + path, data=b"{}", method="POST",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(request, timeout=10).status
    except urllib.error.HTTPError as error:
        return error.code
    except Exception as error:
        return type(error).__name__


def direct():
    try:
        return urllib.request.urlopen("https://example.com", timeout=5).status
    except Exception as error:
        return type(error).__name__


import os  # noqa: E402

print(json.dumps({
    "tools_without_task_credential": post("/api/v1/agent-runtime/mcp/", "not-a-task-credential"),
    "model_without_task_credential": post("/api/v1/agent-runtime/model/v1/chat/completions", "not-a-task-credential"),
    "claim_with_worker_key": post("/api/v1/agent-runtime/internal/tasks/claim/", os.environ["LAB_WORKER_KEY"]),
    "query_string": post("/api/v1/agent-runtime/mcp/?x=1", "not-a-task-credential"),
    "direct_internet": direct(),
}))
