import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict, Field


REPO = Path(__file__).resolve().parents[2]
ROOT = REPO / "roo-standalone"


@pytest.fixture
def shim():
    spec = importlib.util.spec_from_file_location("hermes_acp_shim", ROOT / "hermes/acp_entry.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_shim_rejects_image_revision_version_and_build_drift(shim, tmp_path):
    marker, stamp = tmp_path / "image.json", tmp_path / "install-stamp.json"
    good_marker = {"version": "0.0.0", "revision": shim.EXPECTED_REVISION}
    good_stamp = {"commit": shim.EXPECTED_REVISION, "baseVersion": shim.EXPECTED_VERSION, "dirty": False, "distance": 0}

    def check(marker_data=good_marker, **stamp_changes):
        marker.write_text(json.dumps(marker_data))
        stamp.write_text(json.dumps({**good_stamp, **stamp_changes}))
        shim.verify_image(marker, stamp)

    check()
    for changes in ({"commit": "unreviewed"}, {"baseVersion": "1.0.1"}, {"dirty": True}, {"distance": 3}):
        with pytest.raises(RuntimeError):
            check(**changes)
    with pytest.raises(RuntimeError):
        check({"revision": "unreviewed"})


def test_shim_rejects_reviewed_source_drift(shim, tmp_path):
    (tmp_path / "acp_adapter").mkdir()
    source = tmp_path / "acp_adapter/server.py"
    source.write_bytes(b"reviewed source")
    expected = {"acp_adapter/server.py": hashlib.sha256(b"reviewed source").hexdigest()}
    shim.verify_sources(tmp_path, expected)
    source.write_bytes(b"different source")
    with pytest.raises(RuntimeError):
        shim.verify_sources(tmp_path, expected)
    # An unfilled digest must never pass as "nothing to check".
    with pytest.raises(RuntimeError):
        shim.verify_sources(tmp_path, {"acp_adapter/server.py": ""})


def test_shim_pins_every_file_the_task_policy_depends_on(shim):
    assert {"acp_adapter/server.py", "acp_adapter/session.py", "acp_adapter/entry.py", "run_agent.py",
            "agent/agent_init.py", "agent/turn_finalizer.py", "tools/toolsets.py"} <= set(shim.EXPECTED_SOURCES)
    assert all(len(digest) == 64 for digest in shim.EXPECTED_SOURCES.values())
    dockerfile = (ROOT / "hermes/Dockerfile").read_text()
    assert f"hermes-agent:v{shim.EXPECTED_VERSION}@sha256:" in dockerfile
    assert shim.EXPECTED_REVISION in dockerfile


def test_shim_refuses_unknown_arguments_before_importing_the_agent(shim, monkeypatch):
    monkeypatch.setattr(shim, "verify_image", lambda: (_ for _ in ()).throw(RuntimeError("drift")))
    with pytest.raises(RuntimeError):
        shim.main([])


def test_shim_preserves_other_capabilities_and_validates_wire_aliases(shim):
    class Capabilities(BaseModel):
        model_config = ConfigDict(populate_by_name=True, extra="forbid")
        load_session: bool = Field(alias="loadSession")
        mcp_capabilities: dict = Field(default_factory=dict, alias="mcpCapabilities")

    class Response(BaseModel):
        model_config = ConfigDict(populate_by_name=True, extra="forbid")
        protocol_version: int = Field(alias="protocolVersion")
        agent_capabilities: Capabilities = Field(alias="agentCapabilities")

    result = shim.advertise_http(Response(protocolVersion=1, agentCapabilities={"loadSession": True}))
    assert result.model_dump(by_alias=True) == {"protocolVersion": 1, "agentCapabilities": {
        "loadSession": True, "mcpCapabilities": {"http": True, "sse": False}}}


def test_iteration_shim_applies_explicit_cap_without_widening_existing_limit(shim):
    bounded = shim.constrain_agent_kwargs({"platform": "acp", "model": "approved"}, {"agent": {"max_turns": 20}})
    assert bounded == {"platform": "acp", "model": "approved", "max_iterations": 20,
                       "skip_memory": True, "skip_background_review": True}
    assert shim.constrain_agent_kwargs({"platform": "acp", "max_iterations": 3}, {"agent": {"max_turns": 20}})["max_iterations"] == 3
    for config in ({}, {"agent": {"max_turns": 0}}, {"agent": {"max_turns": True}}, {"agent": {"max_turns": 101}}):
        with pytest.raises(RuntimeError):
            shim.constrain_agent_kwargs({"platform": "acp"}, config)


def test_shim_reports_hermes_own_verdict_and_treats_anything_unclear_as_not_completed(shim):
    done = {"completed": True, "failed": False, "interrupted": False, "turn_exit_reason": "text_response(finish_reason=stop)"}
    assert shim.run_verdict(done) == {"completed": True, "reason": "completed"}
    cases = [({**done, "completed": False, "failed": True}, "failed"),
             ({**done, "failed": True}, "failed"),
             ({**done, "completed": False, "interrupted": True}, "interrupted"),
             ({**done, "completed": False, "turn_exit_reason": "max_iterations_reached(20/20)"}, "iteration_limit"),
             ({"final_response": "Error: boom", "messages": []}, "incomplete"),
             ({**done, "completed": "true"}, "incomplete"), (None, "incomplete")]
    for result, reason in cases:
        assert shim.run_verdict(result) == {"completed": False, "reason": reason}


def test_shim_attaches_the_verdict_under_the_key_the_runner_reads(shim):
    from pydantic import BaseModel, ConfigDict, Field
    from roo.hermes import runner

    class Response(BaseModel):
        model_config = ConfigDict(populate_by_name=True)
        stop_reason: str = Field(alias="stopReason")
        field_meta: dict | None = Field(default=None, alias="_meta")

    assert shim.RUN_VERDICT_KEY == runner.RUN_VERDICT_KEY
    sent = shim.attach_verdict(Response(stopReason="end_turn", _meta={"other": 1}), {"completed": True, "reason": "completed"})
    assert sent.model_dump(by_alias=True) == {"stopReason": "end_turn", "_meta": {
        "other": 1, shim.RUN_VERDICT_KEY: {"completed": True, "reason": "completed"}}}
    missing = shim.attach_verdict(Response(stopReason="end_turn"), None)
    assert missing.field_meta[shim.RUN_VERDICT_KEY] == {"completed": False, "reason": "incomplete"}


def test_infrastructure_exposes_only_internal_fixed_routes():
    import yaml
    manifest = yaml.safe_load((REPO / "infra/docker-compose.hermes-infrastructure.yml").read_text())
    assert manifest["networks"]["internal"]["internal"] is True
    assert manifest["networks"]["public-web"]["internal"] is True
    for service in manifest["services"].values():
        assert not service.get("ports")
        assert service["read_only"] is True and service["user"] == "10000:10000"
    assert "internal" not in manifest["services"]["hermes-web-egress"]["networks"]
    template = (ROOT / "hermes/broker/nginx.conf.template").read_text()
    assert "proxy_ssl_verify on;" in template
    assert "proxy_pass_request_headers off;" in template
    assert "location / { return 404; }" in template
    routes = [line.strip() for line in template.splitlines() if "proxy_pass https:" in line]
    assert routes == [
        "proxy_pass https://$approved_backend/api/v1/agent-runtime/mcp/;",
        "proxy_pass https://$approved_backend/api/v1/agent-runtime/model/v1/chat/completions;",
    ]


@pytest.mark.parametrize("hostname", ["", "127.0.0.1", "https://backend.example", "backend.example/path",
                                      "backend.example;env", "backend.example\nother.example", "-bad.example"])
def test_broker_rejects_destination_injection_before_render(hostname):
    import os
    import subprocess
    result = subprocess.run(["/bin/sh", str(ROOT / "hermes/broker/entrypoint.sh")],
                            env={"PATH": "/usr/bin:/bin", "ROO_HERMES_BACKEND_HOST": hostname},
                            capture_output=True, timeout=2)
    assert result.returncode != 0
    assert b"must be an explicit DNS hostname" in result.stderr


def test_text_browser_toolset_excludes_image_and_authority_tools(shim):
    recorded = {}
    class Toolsets:
        @staticmethod
        def create_custom_toolset(name, description, *, tools):
            recorded.update(name=name, tools=tools)
    shim.register_text_browser(Toolsets)
    assert recorded == {"name": "roo_browser_text", "tools": [
        "browser_navigate", "browser_snapshot", "browser_click", "browser_type",
        "browser_scroll", "browser_back", "browser_press", "browser_get_images", "browser_console"]}
    assert {"tools/toolsets.py", "tools/browser_tool.py", "hermes_cli/tools_config.py", "model_tools.py"} <= set(shim.EXPECTED_SOURCES)
