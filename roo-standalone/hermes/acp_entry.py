"""Pinned Hermes ACP start-up shim; never widens execution/tool policy.

Reviewed against Hermes 1.0.0 only. Three gaps in that release are closed here:

* ``hermes acp`` now attaches to a profile gateway daemon. A task container
  runs no daemon, so this starts the in-process ACP agent the release still
  ships (``HermesACPAgent(session_manager=...)``) and nothing else.
* ``initialize`` omits the HTTP MCP capability although ``session/new``
  registers HTTP servers. The capability is advertised.
* The ACP adapter builds ``AIAgent`` with no iteration limit. The controller's
  task limit is forwarded, and persistent memory and background self-review
  are switched off.
* The ACP adapter answers ``end_turn`` whether or not the turn succeeded: a
  model provider that refused every attempt and a turn cut off at the
  iteration limit look the same as a finished one. Hermes' own verdict on the
  turn is attached to the prompt response so the controller can tell.

Fail closed on any drift: upgrades require re-reading the listed sources,
repinning and repeating the protocol tests.
"""

import hashlib
import json
import os
from pathlib import Path
import sys

EXPECTED_VERSION = "1.0.0"
EXPECTED_REVISION = "2e0157dd930767521e3f9ed1a7f61a7b59a0576d"
HERMES_ROOT = Path("/opt/hermes")
# Every upstream file whose behaviour this shim or the task policy relies on.
EXPECTED_SOURCES = {
    "acp_adapter/server.py": "90a3617832ffc34e871a0b339ae5b55a2052051e4db6d27a29ab5eada514e76a",
    "acp_adapter/session.py": "4fc52e5a799d898585e44804491ab687054e9697ba38f9a02588f041a71a626b",
    "acp_adapter/entry.py": "867719e0f4b7aa2f0cdce2995c7b458a55e05ed2b749837998a14d4a71571967",
    "run_agent.py": "87c33a54904bc99460d9c2be6e85a30b4b44f353b728333eda0be5ae49d34b38",
    "agent/agent_init.py": "0440166c51a2692eae3f5d32daf7698a5aa1c773c4fd29661d52f89336d6b821",
    "tools/toolsets.py": "b7b494b5f7dc760a9d3d72055a13298091de8612fcad715b2dba8ba28569b825",
    "tools/browser_tool.py": "cd1c6cd70fa7c61d13b57900f0621e87e06f8f728dbb5a24d6b81931484ff38d",
    "hermes_cli/tools_config.py": "51ad9282311511234701bc7a2df8eaa2cb6f18ffc465ff72c83c7cfbf8327422",
    "model_tools.py": "b1ee5502a4b82163f2586ea0f1167542be8310adcced9582600f657709707f27",
    "agent/turn_finalizer.py": "003a200c6d047dd832b590d1e828f74bf6b16db3e48e0d1413a9683b85b5c07e",
}
# Key under the prompt response's ``_meta``; roo.hermes.runner reads the same one.
RUN_VERDICT_KEY = "au.mlai.roo/run"


TEXT_BROWSER_TOOLS = (
    "browser_navigate", "browser_snapshot", "browser_click", "browser_type",
    "browser_scroll", "browser_back", "browser_press", "browser_get_images",
    "browser_console",
)


def register_text_browser(toolsets):
    # The broker's model contract is text-only. Navigate returns an accessibility
    # snapshot; browser_vision would inject images or call an auxiliary provider.
    # Explicit selection also excludes vault, arbitrary CDP and browser_exec.
    toolsets.create_custom_toolset("roo_browser_text", "Roo browser with text/DOM results only",
                                  tools=list(TEXT_BROWSER_TOOLS))


def verify_image(provenance: Path = Path("/etc/hermes/image-provenance.json"),
                 stamp: Path = HERMES_ROOT / "install-stamp.json") -> None:
    """The image marker carries the revision; the install stamp carries the version."""
    marker = json.loads(provenance.read_text())
    installed = json.loads(stamp.read_text())
    if (marker.get("revision") != EXPECTED_REVISION or installed.get("commit") != EXPECTED_REVISION
            or installed.get("baseVersion") != EXPECTED_VERSION or installed.get("dirty") is not False
            or installed.get("distance") != 0):
        raise RuntimeError("Hermes image differs from the reviewed release")


def verify_sources(root: Path = HERMES_ROOT, expected: dict | None = None) -> None:
    for relative, digest in (EXPECTED_SOURCES if expected is None else expected).items():
        if not digest or hashlib.sha256((root / relative).read_bytes()).hexdigest() != digest:
            raise RuntimeError("Hermes reviewed task contract changed")


def advertise_http(response):
    # Validate through the installed SDK so wire aliases remain SDK-owned.
    data = response.model_dump(by_alias=True)
    data["agentCapabilities"]["mcpCapabilities"] = {"http": True, "sse": False}
    return type(response).model_validate(data)


def constrain_agent_kwargs(kwargs: dict, config: dict) -> dict:
    """The pinned ACP adapter does not forward agent.max_turns to AIAgent."""
    if kwargs.get("platform") != "acp":
        return kwargs
    cap = config.get("agent", {}).get("max_turns")
    if type(cap) is not int or not 0 < cap <= 100:
        raise RuntimeError("Missing bounded Hermes task iteration limit")
    result = dict(kwargs)
    result["max_iterations"] = min(result.get("max_iterations", cap), cap)
    result["skip_memory"] = True
    result["skip_background_review"] = True
    return result


def run_verdict(result) -> dict:
    """Reduce a Hermes turn result to a fixed vocabulary; anything unclear is not completed."""
    if not isinstance(result, dict):
        return {"completed": False, "reason": "incomplete"}
    interrupted, failed = bool(result.get("interrupted")), bool(result.get("failed"))
    if result.get("completed") is True and not failed and not interrupted:
        return {"completed": True, "reason": "completed"}
    if str(result.get("turn_exit_reason") or "").startswith("max_iterations_reached"):
        return {"completed": False, "reason": "iteration_limit"}
    return {"completed": False, "reason": "interrupted" if interrupted else "failed" if failed else "incomplete"}


def attach_verdict(response, verdict):
    # A prompt that never ran a turn (an adapter short-circuit) has no verdict
    # and must not read as completed.
    data = response.model_dump(by_alias=True)
    data["_meta"] = {**(data.get("_meta") or {}),
                     RUN_VERDICT_KEY: verdict or {"completed": False, "reason": "incomplete"}}
    return type(response).model_validate(data)


def task_config() -> dict:
    # Read the controller's immutable task config, not generated files.
    data = (Path(os.environ["HERMES_HOME"]) / "config.yaml").read_bytes()
    if len(data) > 65536:
        raise RuntimeError("Task configuration too large")
    return json.loads(data)


def main(argv: list[str]) -> None:
    verify_image()
    verify_sources()
    if str(HERMES_ROOT) not in sys.path:
        sys.path.insert(0, str(HERMES_ROOT))
    import asyncio

    import acp
    from acp_adapter import entry
    from acp_adapter.server import HermesACPAgent
    from acp_adapter.session import SessionManager
    from hermes_cli.version_info import get_version_info
    from run_agent import AIAgent
    from tools import toolsets

    if get_version_info().base_version != EXPECTED_VERSION:
        raise RuntimeError("Unexpected Hermes runtime version")
    register_text_browser(toolsets)
    if argv == ["--check"]:
        # Offline import/provenance check: no provider, session or task runs.
        print("Roo Hermes check OK")
        return
    if argv:
        raise RuntimeError("Unsupported arguments")

    original = HermesACPAgent.initialize

    async def initialize(self, *args, **kwargs):
        return advertise_http(await original(self, *args, **kwargs))

    HermesACPAgent.initialize = initialize
    original_init = AIAgent.__init__

    def bounded_init(self, *args, **kwargs):
        if kwargs.get("platform") == "acp":
            kwargs = constrain_agent_kwargs(kwargs, task_config())
        original_init(self, *args, **kwargs)

    AIAgent.__init__ = bounded_init
    verdicts = {}
    original_run = AIAgent.run_conversation

    def recorded_run(self, *args, **kwargs):
        # The adapter passes the ACP session id as task_id.
        result = original_run(self, *args, **kwargs)
        verdicts[kwargs.get("task_id")] = run_verdict(result)
        return result

    AIAgent.run_conversation = recorded_run
    original_prompt = HermesACPAgent.prompt

    async def prompt(self, prompt, session_id, **kwargs):
        verdicts.pop(session_id, None)
        response = await original_prompt(self, prompt, session_id, **kwargs)
        return attach_verdict(response, verdicts.pop(session_id, None))

    HermesACPAgent.prompt = prompt

    # Same start-up steps as the reviewed entry point, minus the gateway
    # client: logging to stderr (stdout is ACP), then the OS trust store.
    entry._setup_logging()
    from agent.ssl_verify import install_truststore

    install_truststore()
    agent = HermesACPAgent(session_manager=SessionManager())
    asyncio.run(acp.run_agent(agent, use_unstable_protocol=True))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:
        # Dependency/import failures can include environment data; operator gets
        # a stable failure and can inspect the pinned image independently.
        print("Roo Hermes runtime verification/startup failed", file=sys.stderr)
        raise SystemExit(1)
