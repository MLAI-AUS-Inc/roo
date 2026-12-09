"""Turn the real-backend lab's outputs into pass/fail lines."""
import json
from pathlib import Path
import sys

lab, containers_left = Path(sys.argv[1]), int(sys.argv[2])


def load(name):
    return json.loads((lab / name).read_text().splitlines()[-1])


state, probe, enqueue = load("state.json"), load("probe.json"), load("enqueue.json")
job, crash, budget, revoke = (load(name + ".json") for name in ("job", "crash", "budget", "revoke"))
before, after = load("direct.json"), load("direct-after.json")
provider = [json.loads(line) for line in (lab / "provider/provider.jsonl").read_text().splitlines()]
calls = [event for event in provider if event["kind"] == "model"]
one, two, three, four = (state[name] for name in ("job", "crash", "budget", "revoke"))
events = lambda task: [name for name, _ in task["audit"]]  # noqa: E731
all_revoked = lambda task: bool(task["credentials"]) and all(c["revoked"] for c in task["credentials"])  # noqa: E731
NOTE = "kangaroo-7421"
checks = {
    "queue: the same key twice is one task, and a different request under that key is refused":
        enqueue["same_key_same_task"] is True and enqueue["same_key_other_input"] == "idempotency_conflict",
    "job: completed in the database on the first attempt":
        (one["status"], one["attempts"], one["error"]) == ("completed", 1, "") and job["runs"][0]["status"] == "completed",
    "job: the task tool call was recorded against the task": events(one).count("tool.called") == 1,
    "job: the file the agent wrote is stored and holds what the tool returned":
        [f["name"] for f in one["files"]] == ["report.md"] and NOTE in (one["files"][0]["text"] or ""),
    "job: the result text reached the database": NOTE in one["result_text"],
    "job: both task credentials were revoked at completion and the lease cleared":
        all_revoked(one) and len(one["credentials"]) == 2 and one["lease_cleared"],
    "job: model use was settled against the task (nothing left reserved)":
        one["model_calls"] == 3 and one["tokens_reserved"] == 0 and one["tokens_used"] > 0,
    "provider: called with the provider key, never with a task credential":
        bool(calls) and not any(event.get("task_credential") for event in provider)
        and not any(event["kind"] == "rejected" for event in provider),
    "provider: the backend never asked the provider to stream": all(event["stream"] is False for event in calls),
    "crash: no other worker could take the task while its lease was live": load("crash-claim-while-leased.json") == {"task": None},
    "crash: after the lease lapsed the task was recovered and finished on a second attempt":
        (two["status"], two["attempts"], two["lease_epoch"]) == ("completed", 2, 2)
        and events(two).count("task_recovered") == 1 and crash["runs"][0]["status"] == "completed",
    "crash: the first attempt's credentials were revoked and the finished task reports no stale error":
        all_revoked(two) and len(two["credentials"]) == 4 and two["error"] == "",
    "budget: the call past the task's token budget was refused": three["model_calls"] == 2 and three["tokens_reserved"] > 0,
    "budget: the task is recorded as failed, with no result or file":
        (three["status"], three["error"]) == ("failed", "agent_failed") and not three["files"]
        and not three["result_text"] and budget["runs"][0]["status"] == "failed",
    "revoke: the running task was cancelled and its credentials revoked":
        (four["status"], four["error"]) == ("cancelled", "grant_revoked") and all_revoked(four),
    "revoke: the worker stopped without reporting a result": revoke["runs"][0]["status"] == "failed" and not four["result_text"],
    "routes: tools open only to the task's tool credential":
        [before[k] for k in ("tools_with_tool_credential", "tools_with_model_credential", "tools_with_worker_key")] == [200, 401, 401],
    "routes: the model opens only to the task's model credential, for the approved model and parameters":
        [before[k] for k in ("model_with_tool_credential", "model_with_worker_key", "model_other_model_name",
                             "model_extra_parameter")] == [403, 403, 400, 400],
    "routes: a heartbeat needs the current lease": (before["heartbeat"], before["heartbeat_wrong_epoch"]) == (200, 400),
    "routes: after revocation every credential and the lease stop working and nothing is left to claim":
        after == {"tools": 401, "model": 403, "heartbeat": 400, "complete": 400, "claim": {"task": None}},
    "task network: tools refuse a non-task credential": probe["tools_without_task_credential"] == 401,
    "task network: model refuses a non-task credential": probe["model_without_task_credential"] == 403,
    "task network: worker routes are unreachable even with the worker key": probe["claim_with_worker_key"] == 404,
    "task network: query strings are refused": probe["query_string"] == 400,
    "task network: no direct internet": probe["direct_internet"] == "URLError",
    "cleanup: no task container left": containers_left == 0,
    "cleanup: no task directory left on disk": all(run["task_dirs_left"] == [] for run in (job, crash, budget, revoke)),
}
for name, passed in checks.items():
    print(("PASS  " if passed else "FAIL  ") + name)
print("Stubbed on this machine (must be real on a worker host): " + ", ".join(job["stubbed_host_checks"]))
print("Not exercised: a real model, Slack or channel access, schedules, approvals.")
raise SystemExit(0 if all(checks.values()) else 1)
