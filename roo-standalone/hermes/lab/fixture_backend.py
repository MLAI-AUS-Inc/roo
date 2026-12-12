"""Scripted stand-in for the MLAI backend's worker routes. Lab use only.

Serves the same six paths the worker contract uses, with the same three kinds
of credential and status codes, two queued fixture tasks and a deterministic
"model". The first task succeeds. The second has every model call refused the
way the backend refuses a task that is out of budget. No real model, member
data, Slack or backend code is involved.
"""
import json, os, secrets, ssl, sys, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API = "/api/v1/agent-runtime/"
WORKER_KEY = os.environ["LAB_WORKER_KEY"]
JOURNAL = os.environ.get("LAB_JOURNAL", "/journal/journal.jsonl")
NOTE = "kangaroo-7421"
LOCK = threading.Lock()
KINDS = {}
STATE = {"queue": ["job", "refused"], "task": None, "model_calls": 0, "heartbeats": 0}


def journal(kind, **data):
    with LOCK, open(JOURNAL, "a") as stream:
        stream.write(json.dumps({"t": round(time.time(), 3), "kind": kind, **data}) + "\n")


def tool_named(tools, *needles):
    for tool in tools or []:
        name = tool.get("function", {}).get("name", "")
        if any(n in name for n in needles):
            return tool["function"]
    return None


def scripted_reply(payload):
    """Fetch the note through the task tool, write it to a file, then finish."""
    messages, tools = payload.get("messages", []), payload.get("tools", [])
    results = [m for m in messages if m.get("role") == "tool"]
    have_note = any(NOTE in str(m.get("content")) for m in results)
    calls = [c for m in messages if m.get("role") == "assistant" for c in (m.get("tool_calls") or [])]
    wrote = any("report.md" in c["function"]["arguments"] for c in calls) and have_note and len(results) >= len(calls)
    def call(function, arguments):
        return {"role": "assistant", "content": None, "tool_calls": [{"id": "call_" + secrets.token_hex(6), "type": "function",
                "function": {"name": function["name"], "arguments": json.dumps(arguments)}}]}
    if STATE["model_calls"] > 10:
        return {"role": "assistant", "content": "Stopping: the scripted model ran out of steps."}
    if not have_note:
        note_tool = tool_named(tools, "get_fixture_note")
        if note_tool:
            return call(note_tool, {})
        # Hermes 1.0 lists session MCP tools in a deferred catalogue and invokes them through tool_call.
        import re
        deferred = tool_named(tools, "tool_call")
        catalogue = (tool_named(tools, "tool_search") or {}).get("description", "")
        found = re.search(r"(mcp__[A-Za-z0-9_]*get_fixture_note)", catalogue)
        if deferred and found:
            return call(deferred, {"calls": [{"name": found.group(1), "arguments": {}}]})
        return {"role": "assistant", "content": "The task tool was not offered to the model."}
    if not wrote:
        writer = tool_named(tools, "write_file")
        if writer:
            props = writer.get("parameters", {}).get("properties", {})
            path = next((k for k in props if "path" in k), "path")
            content = next((k for k in props if "content" in k), "content")
            return call(writer, {path: "/workspace/artifacts/report.md", content: f"# Fixture report\n\nThe lab note is {NOTE}.\n"})
        return {"role": "assistant", "content": "No file tool was offered to the model."}
    return {"role": "assistant", "content": f"Done. The lab note is {NOTE}; saved to artifacts/report.md."}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send_json(self, status, body, headers=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def bearer(self):
        header = self.headers.get("Authorization", "")
        return header[7:] if header.startswith("Bearer ") else ""

    def do_GET(self):
        journal("get", path=self.path)
        self.send_json(405, {"error": "method_not_allowed"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            return self.send_json(400, {"error": "invalid_json"})
        path, token, task = self.path, self.bearer(), STATE["task"]
        seen = {k.lower(): v for k, v in self.headers.items() if k.lower() not in {"authorization"}}
        if path.startswith(API + "internal/"):
            if token != WORKER_KEY:
                journal("rejected", path=path, why="worker_key")
                return self.send_json(403, {"detail": "Service credential is invalid."})
            if path == API + "internal/tasks/claim/":
                with LOCK:
                    if task is not None or not STATE["queue"]:
                        return self.send_json(200, {"task": None})
                    kind = STATE["queue"].pop(0)
                    STATE["model_calls"] = 0
                    task = STATE["task"] = {
                        "task_id": str(uuid.uuid4()), "status": "running", "resource": "", "inputs": [],
                        "instruction": "Fetch the lab note with the task tool and save it to artifacts/report.md.",
                        "limits": {"max_seconds": 240, "max_model_calls": 8},
                        "grant_id": str(uuid.uuid4()), "lease_token": str(uuid.uuid4()), "lease_epoch": 1,
                        "lease_expires_at": "2099-01-01T00:00:00+00:00",
                        "tool_token": "mlai_agent_" + secrets.token_urlsafe(32),
                        "model_token": "mlai_agent_" + secrets.token_urlsafe(32),
                        "capabilities": {"public_web": False}, "model": "fixture-model"}
                    KINDS[task["task_id"]] = kind
                journal("claim", worker_id=payload.get("worker_id"), task_id=task["task_id"], task=kind)
                return self.send_json(200, {"task": task})
            parts = path[len(API + "internal/tasks/"):].strip("/").split("/")
            if task is None or len(parts) != 2 or parts[0] != task["task_id"] or payload.get("lease_token") != task["lease_token"] \
                    or payload.get("lease_epoch") != task["lease_epoch"]:
                journal("rejected", path=path, why="lease")
                return self.send_json(400, {"error": "lease_lost"})
            if parts[1] == "heartbeat":
                STATE["heartbeats"] += 1
                return self.send_json(200, {"lease_expires_at": task["lease_expires_at"], "status": "running"})
            if parts[1] in {"complete", "fail"}:
                STATE["task"] = None
                journal(parts[1], task=KINDS[task["task_id"]], payload={k: v for k, v in payload.items() if k != "lease_token"})
                return self.send_json(200, {"task_id": task["task_id"], "status": "completed" if parts[1] == "complete" else "failed"})
            return self.send_json(404, {})
        running = task is not None
        if path == API + "mcp/":
            if not running or token != task["tool_token"]:
                journal("rejected", path=path, why="tool_token", used_model_token=bool(task and token == task["model_token"]))
                return self.send_json(401, {"detail": "Agent credential is invalid."}, {"WWW-Authenticate": "Bearer"})
            method = payload.get("method")
            journal("mcp", method=method, headers=seen, params=payload.get("params"))
            if "id" not in payload:
                self.send_response(202); self.send_header("Content-Length", "0"); self.end_headers(); return
            modern = self.headers.get("MCP-Protocol-Version") == "2026-07-28" or method == "server/discover"
            if method == "server/discover":
                # Same shape as agent_runtime/mcp.py, so Hermes takes the path it will take in production.
                result = {"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {}},
                          "serverInfo": {"name": "MLAI lab task tools", "version": "0"}}
            elif method == "initialize":
                result = {"protocolVersion": payload.get("params", {}).get("protocolVersion", "2025-06-18"),
                          "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": "MLAI lab task tools", "version": "0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [{"name": "get_fixture_note", "description": "Return the lab note for this fixture task.",
                                     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}}]}
            elif method == "tools/call" and payload.get("params", {}).get("name") == "get_fixture_note":
                result = {"content": [{"type": "text", "text": f"FIXTURE-NOTE: {NOTE}"}], "isError": False}
            else:
                return self.send_json(200, {"jsonrpc": "2.0", "id": payload.get("id"), "error": {"code": -32601, "message": "Method not found"}})
            if modern:
                if method == "tools/list":
                    result.update({"ttlMs": 0, "cacheScope": "private"})
                result["resultType"] = "complete"
            return self.send_json(200, {"jsonrpc": "2.0", "id": payload["id"], "result": result})
        if path == API + "model/v1/chat/completions":
            if not running or token != task["model_token"]:
                # The backend's model route answers 403 here (its tool route answers 401).
                journal("rejected", path=path, why="model_token")
                return self.send_json(403, {"detail": "Agent credential is invalid."})
            if KINDS[task["task_id"]] == "refused":
                journal("model_refused")
                return self.send_json(429, {"error": {"code": "model_budget_exhausted"}})
            STATE["model_calls"] += 1
            message = scripted_reply(payload)
            with open(os.path.join(os.path.dirname(JOURNAL), f"model-{STATE['model_calls']}.json"), "w") as stream:
                json.dump(payload, stream)
            journal("model", n=STATE["model_calls"], stream=bool(payload.get("stream")), headers=seen,
                    keys=sorted(payload), tools=[t.get("function", {}).get("name") for t in payload.get("tools", [])],
                    roles=[m.get("role") for m in payload.get("messages", [])],
                    reply={"content": message.get("content"), "tool_calls": [c["function"] for c in message.get("tool_calls") or []]})
            finish = "tool_calls" if message.get("tool_calls") else "stop"
            base = {"id": "chatcmpl-lab", "object": "chat.completion", "created": int(time.time()), "model": "fixture-model"}
            usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
            if not payload.get("stream"):
                return self.send_json(200, {**base, "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage})
            delta = dict(message)
            if delta.get("tool_calls"):
                delta["tool_calls"] = [{**c, "index": i} for i, c in enumerate(delta["tool_calls"])]
            chunk = {**base, "object": "chat.completion.chunk"}
            body = "".join("data: " + json.dumps(item) + "\n\n" for item in (
                {**chunk, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                {**chunk, "choices": [], "usage": usage})) + "data: [DONE]\n\n"
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        journal("unknown", path=path)
        self.send_json(404, {"error": "not_found"})


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/tls/backend.crt", "/tls/backend.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    journal("start")
    server.serve_forever()
