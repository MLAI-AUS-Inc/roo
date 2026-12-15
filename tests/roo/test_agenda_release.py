"""Offline checks of the agenda deployment gate and private credential handoff."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from roo import agenda_notion, agenda_release, slack_client
from roo.config import Settings

SOURCE = str(uuid4())
GRANT = f"T1:C1:U1,U2:{SOURCE}"
TOKEN = "ntn_" + "a" * 30


@pytest.mark.parametrize("value", [
    f"T1:C1::{SOURCE}", f"T1:C1:U1,U1:{SOURCE}", f"T1:C1:B1:{SOURCE}",
    f"T1:D1:U1:{SOURCE}", "T1:C1:U1:" + "-" * 36, GRANT + "\nDEBUG=true",
])
def test_grant_rejected(value):
    with pytest.raises(ValueError):
        agenda_release.deployment_settings(value)


def test_disable_and_surface_isolation():
    settings = Settings(_env_file=None, **agenda_release.deployment_settings(""))
    agenda_release.provision(settings, "", "")
    with pytest.raises(ValueError):
        agenda_release.provision(settings, "", TOKEN)
    with pytest.raises(ValueError):
        agenda_release.provision(settings, GRANT, TOKEN)
    with pytest.raises(ValueError):
        agenda_release.provision(SimpleNamespace(ROO_SURFACE="admin"), GRANT, TOKEN)


@pytest.fixture
def release(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "private"
    env = agenda_release.deployment_settings(GRANT)
    env["COMMITTEE_AGENDA_DIR"] = str(root)
    monkeypatch.setattr(agenda_release, "deployment_settings", lambda grant: env)
    return Settings(_env_file=None, **env), root / "notion-token"


def test_install_then_verify_without_secret(release, monkeypatch, capsys):
    settings, target = release
    check = Mock()
    monkeypatch.setattr(agenda_release, "check_access", check)
    with pytest.raises(ValueError):
        agenda_release.provision(settings, GRANT, "")
    agenda_release.provision(settings, GRANT, TOKEN)
    assert target.read_text() == TOKEN
    assert not (target.stat().st_mode | target.parent.stat().st_mode) & 0o077
    agenda_release.provision(settings, GRANT, "", live=True)
    assert check.call_count == 2
    check.assert_called_with(settings, TOKEN)
    agenda_release.provision(settings, GRANT, "")
    assert check.call_count == 2
    with pytest.raises(ValueError):
        agenda_release.provision(settings, GRANT, TOKEN + "b")
    assert target.read_text() == TOKEN
    assert TOKEN not in capsys.readouterr().out
    target.chmod(0o644)
    with pytest.raises(ValueError):
        agenda_release.provision(settings, GRANT, "")


@pytest.mark.parametrize("bot_in_channel", [False, True])
def test_read_only_preflight(release, monkeypatch, bot_in_channel):
    settings, target = release
    client = Mock()
    client.conversations_info.return_value = {
        "ok": True, "channel": {"id": "C1", "is_shared": False, "is_archived": False, "is_private": True},
    }
    client.conversations_members.return_value = {"ok": True, "members": ["UBOT"] if bot_in_channel else []}
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: client)
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {"team_id": "T1", "user_id": "UBOT"})
    requests = []

    def respond(request):
        requests.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={
                "object": "data_source", "id": SOURCE, "properties": {"Name": {"type": "title"}},
            })
        return httpx.Response(200, json={"object": "list", "results": [], "has_more": False})

    monkeypatch.setattr(agenda_notion, "notion_client", lambda token: httpx.Client(
        base_url="https://example.invalid/v1/", transport=httpx.MockTransport(respond),
    ))
    if bot_in_channel:
        agenda_release.provision(settings, GRANT, TOKEN)
        assert requests == [("GET", f"/v1/data_sources/{SOURCE}"), ("POST", f"/v1/data_sources/{SOURCE}/query")]
    else:
        with pytest.raises(ValueError):
            agenda_release.provision(settings, GRANT, TOKEN)
        assert not target.exists()
        assert not requests
