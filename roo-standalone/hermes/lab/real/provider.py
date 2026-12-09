"""Scripted model provider that sits BEHIND the backend's model proxy. Lab use only.

Checks that the backend calls it with the provider key and never forwards a
task credential. A task whose prompt carries NO_USAGE gets replies without a
usage block, which is how a task runs past its token budget.
"""
import json, os, re, secrets, ssl, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = os.environ["LAB_PROVIDER_KEY"]
DIR = os.environ["LAB_PROVIDER_DIR"]
NOTE = "kangaroo-7421"
NO_USAGE = "LAB-PROVIDER-OMITS-USAGE"
LOCK = threading.Lock()


def journal(**data):
    with LOCK, open(os.path.join(DIR, "provider.jsonl"), "a") as stream:
        stream.write(json.dumps({"t": round(time.time(), 3), **data}) + "\n")


def tool_named(tools, needle):
    return next((tool["function"] for tool in tools or [] if needle in tool.get("function", {}).get("name", "")), None)


def scripted_reply(payload):
    """Read the agent's profile through the task tool, write it to a file, then finish."""
    messages, tools = payload.get("messages", []), payload.get("tools", [])
    results = [m for m in messages if m.get("role") == "tool"]
    have_note = any(NOTE in str(m.get("content")) for m in results)
    calls = [c for m in messages if m.get("role") == "assistant" for c in (m.get("tool_calls") or [])]
    wrote = any("report.md" in c["function"]["arguments"] for c in calls) and have_note and len(results) >= len(calls)

    def call(function, arguments):
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_" + secrets.token_hex(6), "type": "function",
            "function": {"name": function["name"], "arguments": json.dumps(arguments)}}]}
    if len(calls) > 6:
        return {"role": "assistant", "content": "Stopping: the scripted provider ran out of steps."}
    if not have_note:
        # Hermes 1.0 lists session MCP tools in a deferred catalogue and invokes them through tool_call.
        deferred = tool_named(tools, "tool_call")
        found = re.search(r"(mcp__[A-Za-z0-9_]*get_profile)", (tool_named(tools, "tool_search") or {}).get("description", ""))
        if deferred and found:
            return call(deferred, {"calls": [{"name": found.group(1), "arguments": {}}]})
        return {"role": "assistant", "content": "The task tool was not offered to the model."}
    if not wrote:
        writer = tool_named(tools, "write_file")
        if not writer:
            return {"role": "assistant", "content": "No file tool was offered to the model."}
        props = writer.get("parameters", {}).get("properties", {})
        path = next((k for k in props if "path" in k), "path")
        content = next((k for k in props if "content" in k), "content")
        return call(writer, {path: "/workspace/artifacts/report.md", content: f"# Fixture report\n\nThe agent profile names {NOTE}.\n"})
    return {"role": "assistant", "content": f"Done. The profile names {NOTE}; saved to artifacts/report.md."}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
        provider_key = self.headers.get("Authorization", "") == "Bearer " + KEY
        task_credential = "mlai_agent_" in json.dumps(dict(self.headers))
        if self.path != "/v1/chat/completions" or not provider_key:
            journal(kind="rejected", path=self.path, provider_key=provider_key, task_credential=task_credential)
            return self.reply(401, {"error": "rejected"})
        payload = json.loads(raw)
        message = scripted_reply(payload)
        omit = NO_USAGE in json.dumps(payload.get("messages", []))
        journal(kind="model", bytes=len(raw), stream=payload.get("stream"), keys=sorted(payload),
                max_tokens=payload.get("max_tokens", payload.get("max_completion_tokens")),
                task_credential=task_credential, usage=not omit,
                reply={"content": message.get("content"), "tool_calls": [c["function"]["name"] for c in message.get("tool_calls") or []]})
        body = {"id": "chatcmpl-lab", "object": "chat.completion", "created": int(time.time()), "model": payload.get("model"),
                "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}]}
        if not omit:
            body["usage"] = {"prompt_tokens": 4000, "completion_tokens": 50, "total_tokens": 4050}
        self.reply(200, body)


server = ThreadingHTTPServer(("127.0.0.1", int(os.environ["LAB_PROVIDER_PORT"])), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(os.environ["LAB_PROVIDER_CERT"], os.environ["LAB_PROVIDER_KEYFILE"])
server.socket = context.wrap_socket(server.socket, server_side=True)
journal(kind="start")
server.serve_forever()
