"""Turn the lab's journal and outputs into pass/fail lines."""
import base64
import json
from pathlib import Path
import sys

lab, containers_left = Path(sys.argv[1]), int(sys.argv[2])
events = [json.loads(line) for line in (lab / "journal/journal.jsonl").read_text().splitlines()]
worker = json.loads((lab / "worker.json").read_text().splitlines()[-1])
probe = json.loads((lab / "probe.json").read_text().splitlines()[-1])
kinds = [event["kind"] for event in events]
mcp = [event for event in events if event["kind"] == "mcp"]
completed = next((event["payload"] for event in events if event["kind"] == "complete" and event["task"] == "job"), {})
refused = next((event["payload"] for event in events if event["kind"] == "fail" and event["task"] == "refused"), None)
runs = worker["runs"]
artifacts = {item["name"]: base64.b64decode(item["content_base64"]).decode() for item in completed.get("artifacts", [])}
checks = {
    "worker claimed the task with the worker key": "claim" in kinds,
    "Hermes spoke the current MCP protocol through the broker": any(
        event["method"] == "server/discover" for event in mcp) and all(
        event["headers"].get("mcp-protocol-version") == "2026-07-28" for event in mcp if event["method"] != "server/discover"),
    "the task tool was called once": sum(event["method"] == "tools/call" for event in mcp) == 1,
    "the model was reached with the task model credential": "model" in kinds,
    "no request was rejected for a wrong credential or lease during the job": not [
        event for event in events if event["kind"] == "rejected" and event["t"] >= next(e["t"] for e in events if e["kind"] == "claim")],
    "worker reported completion with one file": runs[0] == {
        "status": "completed", "task_id": runs[0].get("task_id"), "artifacts": 1},
    "the file holds what the task tool returned": "kangaroo-7421" in artifacts.get("report.md", ""),
    "the result text reached the backend": "kangaroo-7421" in completed.get("result", {}).get("text", ""),
    "a task whose model calls were refused is reported failed, never completed":
        runs[1].get("status") == "failed" and refused is not None and refused.get("error_code") == "agent_failed"
        and not any(event["kind"] == "complete" and event["task"] == "refused" for event in events),
    "a claim with nothing queued found nothing": runs[2] == {"status": "idle"},
    "no task container left running": containers_left == 0,
    "no task directory left on disk": worker["task_dirs_left"] == [],
    "task network: tools refuse a non-task credential": probe["tools_without_task_credential"] == 401,
    "task network: model refuses a non-task credential": probe["model_without_task_credential"] == 403,
    "task network: worker routes are unreachable even with the worker key": probe["claim_with_worker_key"] == 404,
    "task network: query strings are refused": probe["query_string"] == 400,
    "task network: no direct internet": probe["direct_internet"] == "URLError",
}
for name, passed in checks.items():
    print(("PASS  " if passed else "FAIL  ") + name)
print("Stubbed on this machine (must be real on a worker host): " + ", ".join(worker["stubbed_host_checks"]))
raise SystemExit(0 if all(checks.values()) else 1)
