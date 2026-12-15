"""Provision a Public Roo agenda grant without passing the Notion key to Compose."""

import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from uuid import UUID


def deployment_settings(grant):
    if not grant:
        team = channel = members = source = ""
    else:
        if not re.fullmatch(r"T[A-Z0-9]+:C[A-Z0-9]+:[UW][A-Z0-9]+(?:,[UW][A-Z0-9]+){0,99}:[0-9a-f-]{36}", grant):
            raise ValueError("Invalid committee deployment grant")
        team, channel, members, source = grant.split(":")
        if str(UUID(source)) != source or len(set(members.split(","))) != len(members.split(",")):
            raise ValueError("Invalid committee deployment grant")
    return {
        "COMMITTEE_AGENDA_ENABLED": bool(grant),
        "COMMITTEE_AGENDA_SLACK_TEAM_ID": team,
        "COMMITTEE_AGENDA_SLACK_CHANNEL_ID": channel,
        "COMMITTEE_AGENDA_SLACK_USER_IDS": members,
        "COMMITTEE_AGENDA_DATA_SOURCE_ID": source,
        "COMMITTEE_AGENDA_DIR": "/app/data/committee-agenda",
    }


def check_access(settings, token):
    """Production readiness uses read operations only. Never log provider replies."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from . import agenda_notion, committee_agenda, slack_client
    from .agenda_request import AgendaRequest

    team = settings.COMMITTEE_AGENDA_SLACK_TEAM_ID
    channel = settings.COMMITTEE_AGENDA_SLACK_CHANNEL_ID
    actor = slack_client.get_slack_app_identity()
    if (actor["team_id"] != team or actor["user_id"] in settings.committee_agenda_users
            or not committee_agenda._channel_ok(team, channel, actor["user_id"])):
        raise ValueError("Slack scope mismatch")
    print("Committee agenda private Slack channel verified", flush=True)
    source = settings.COMMITTEE_AGENDA_DATA_SOURCE_ID
    with agenda_notion.notion_client(token) as client:
        metadata = agenda_notion._response(client.get("data_sources/" + source))
        if (metadata.get("object") != "data_source" or str(UUID(metadata["id"])) != source
                or metadata.get("in_trash") or metadata["properties"]["Name"]["type"] != "title"):
            raise ValueError("Unexpected data source")
        print("Committee agenda Notion data source verified", flush=True)
        today = datetime.now(ZoneInfo(settings.TIMEZONE)).date()
        note = agenda_notion._find_note(client, source, AgendaRequest(today, ""))
        if note:
            agenda_notion._section(agenda_notion._blocks(client, note))
        print("Committee agenda dated lookup verified", flush=True)


def provision(settings, grant, bootstrap, *, live=False):
    if settings.ROO_SURFACE != "public" or any(
            getattr(settings, name) != value for name, value in deployment_settings(grant).items()):
        raise ValueError("Unexpected committee configuration")
    if not grant:
        if bootstrap:
            raise ValueError("A token requires an explicit grant")
        return
    root = Path(settings.COMMITTEE_AGENDA_DIR)
    target = root / "notion-token"
    if root.resolve() != root or target.is_symlink():
        raise ValueError("Unexpected agenda storage")
    if bootstrap:
        check_access(settings, bootstrap)
        root.mkdir(mode=0o700, exist_ok=True)
        if root.stat().st_mode & 0o077:
            raise ValueError("Expected private agenda storage")
        if target.exists() and target.read_text().strip() != bootstrap:
            raise ValueError("An existing credential requires a separate rotation")
        if not target.exists():
            with NamedTemporaryFile(mode="w", dir=root, delete=False) as stream:
                temp = Path(stream.name)
                try:
                    stream.write(bootstrap)
                    stream.flush()
                    os.fsync(stream.fileno())
                    os.link(temp, target)
                finally:
                    temp.unlink(missing_ok=True)
    if not target.is_file() or (root.stat().st_mode | target.stat().st_mode) & 0o077:
        raise ValueError("Missing private agenda storage")
    if live:
        check_access(settings, target.read_text().strip())
    print("Committee agenda enabled with private storage, approved accounts", len(settings.committee_agenda_users))


def main(mode):
    grant = sys.stdin.readline(8192).removesuffix("\n")
    if mode == "env":
        for key, value in deployment_settings(grant).items():
            print(key + "=" + (str(value).lower() if isinstance(value, bool) else value))
        return
    from .config import get_settings

    if mode not in {"install", "verify", "verify-live"}:
        raise ValueError("Unknown operation")
    bootstrap = sys.stdin.read(1024).strip() if mode == "install" else ""
    provision(get_settings(), grant, bootstrap, live=mode == "verify-live")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as exc:
        # Avoid printing URLs, raw responses, validation inputs or credentials.
        status = getattr(getattr(exc, "response", None), "status_code", None)
        print(f"Committee agenda preflight failed ({type(exc).__name__}, status={status})", file=sys.stderr)
        sys.exit(1)
