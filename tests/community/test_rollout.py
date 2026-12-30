"""Scope switches and read-only deployment checks using no database."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml

from roo.community import rollout


def settings(grant="T123:C456", **overrides):
    values = dict(
        ROO_SURFACE="public",
        ROO_NATIVE_GRANTS="",
        ROO_NATIVE_EVENT_KEY=None,
        PROACTIVE_TASKS_ENABLED=False,
        ROO_COMMUNITY_OPENAI_MODEL="",
        ROO_ROOM_MODEL="",
        ROO_ROOM_STATE_DIR="/app/data/community",
        **rollout.room_settings(grant),
    )
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize(
    "bad", ["", "T1:", "T1:C1,C2", "T1:D1", "T1:G1", "T1:*", "t1:C1", "T1:C1\n", "T1:C1;echo", None]
)
def test_bad_grants_fail_closed(bad):
    with pytest.raises(ValueError):
        rollout.room_settings(bad)


def test_meme_mode_requires_a_room_and_an_explicit_choice():
    assert rollout.room_settings("T1:joined")["ROO_MEME_MODE"] == "off"
    assert rollout.room_settings("off", "rewards")["ROO_MEME_MODE"] == "off"
    with pytest.raises(ValueError):
        rollout.room_settings("T1:joined", "unlimited")
    with patch.object(rollout, "existing_stores"):
        for mode in ("ratings", "rewards"):
            s = settings("T1:joined", ROO_MEME_MODE=mode)
            rollout.verify(s, "T1:joined", meme_mode=mode)
            with pytest.raises(RuntimeError, match="ROO_MEME_MODE"):
                rollout.verify(s, "T1:joined")


def test_pilot_promotion_and_rollback_are_exclusive():
    with patch.object(rollout, "existing_stores") as preflight:
        for grant, expected in (
            ("T123:C456", ("T123", "C456", False)),
            ("T123:joined", ("T123", "", True)),
            ("off", ("", "", False)),
        ):
            s = settings(grant)
            rollout.verify(s, grant)
            assert (s.ROO_ROOM_TEAM_ID, s.ROO_ROOM_CHANNEL_IDS, s.ROO_ROOM_ALL_PUBLIC) == expected
            assert all(
                v is (grant != "off")
                for k, v in rollout.room_settings(grant).items()
                if k.endswith("ENABLED")
            )
        assert preflight.call_count == 2


@pytest.mark.parametrize(
    "overrides",
    [
        {"ROO_ROOM_TEAM_ID": "T1"},
        {"ROO_ROOM_CHANNEL_IDS": "C456,C789"},
        {"ROO_ROOM_ALL_PUBLIC": True},
        {"ROO_ROOM_HISTORY_ENABLED": False},
        {"ROO_ROOM_REFERENCES_ENABLED": False},
        {"ROO_ROOM_CONTRIBUTIONS_ENABLED": False},
        {"ROO_COMMUNITY_PERSONALITY_ENABLED": False},
        {"ROO_ROOM_STATE_DIR": "/tmp/data"},
        {"ROO_NATIVE_GRANTS": "[]"},
        {"PROACTIVE_TASKS_ENABLED": True},
        {"ROO_SURFACE": "admin"},
        {"ROO_ROOM_MODEL": "override"},
    ],
)
def test_drift_cannot_activate_a_different_surface(overrides):
    with patch.object(rollout, "existing_stores") as db, pytest.raises(RuntimeError):
        rollout.verify(settings(**overrides), "T123:C456")
    db.assert_not_called()


def test_read_only_preflight_refuses_an_old_store(tmp_path):
    path = tmp_path / "fixture"
    path.touch()
    db = MagicMock()
    db.execute.return_value = [(0, "obsolete")]
    values = SimpleNamespace(**{key: str(path) for key in rollout._LEGACY_COLUMNS})
    with (
        patch.object(rollout.sqlite3, "connect", return_value=db) as open_db,
        pytest.raises(RuntimeError, match="Separate schema review"),
    ):
        rollout.existing_stores(values)
    open_db.assert_called_once_with(path.as_uri() + "?mode=ro", uri=True)
    db.execute.assert_called_once_with("PRAGMA table_info(meeting_room_action_outbox)")
    db.close.assert_called_once()


def test_release_checks_scope_before_and_after_start():
    cfg = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / ".github/workflows/deploy-roo.yml").read_text()
    )
    step = next(s for s in cfg["jobs"]["deploy"]["steps"] if s.get("name") == "Deploy via SSH")
    assert "|| 'off'" in step["env"]["ROO_ROOM_ROLLOUT"]
    assert "ROO_ROOM_ROLLOUT" in step["with"]["envs"].split(",")
    source = (Path(__file__).resolve().parents[2] / step["with"]["script_path"]).read_text()
    assert source.index("A room release cannot also run a migration") < source.index(
        'git checkout --detach "$RELEASE_SHA"'
    )
    check = 'python -m roo.community.rollout verify "$ROO_ROOM_ROLLOUT"'
    assert source.index(check) < source.index("# Restart the app") < source.rindex(check)
    assert "|| 'off'" in step["env"]["ROO_HERMES_ROLLOUT"]
    assert {"ROO_HERMES_ROLLOUT", "PROACTIVE_TASK_API_KEY"} <= set(step["with"]["envs"].split(","))
    assert source.count(check + ' "$ROO_HERMES_ROLLOUT"') == 2
    assert 'upsert_env "PROACTIVE_TASK_API_KEY" "$PROACTIVE_TASK_API_KEY"' in source
    assert "ROO_HERMES_WORKER_KEY" not in source


@pytest.mark.parametrize("room,review", [
    ("off", "T1:C1:UB"), ("T1:C2", "T1:C1:UB"), ("T1:joined", "T2:C1:UB"),
    ("T1:joined", "T1:joined:UB"), ("T1:C1", "T1:C1,C2:UB"), ("T1:joined", "T1:G1:UB"),
    ("T1:joined", "T1:C1,C1:UB"), ("T1:joined", "T1:C1,G2:UB"), ("T1:joined", "T1:C1,:UB"),
    ("T1:joined", "T1:C1, C2:UB"), ("T1:joined", "T1:C1,*:UB"), ("T1:joined", "T2:C1,C2:UB"),
    ("T1:joined", "T1:" + ",".join(f"C{i}" for i in range(101)) + ":UB"),
    ("T1:joined", "T1:C1:UB\n"), ("T1:joined", "T1:C1"), ("T1:joined", ""),
])
def test_task_grant_is_explicit_and_narrower_than_room_access(room, review):
    with pytest.raises(ValueError):
        rollout.task_settings(room, review)


@pytest.mark.parametrize("room", ["T1:C1", "T1:joined"])
def test_verified_task_grant_needs_only_admission_and_fresh_controller(room):
    review = "T1:C1:UB"
    cfg = settings(room, **rollout.task_settings(room, review), PROACTIVE_TASK_API_KEY="a" * 64)
    with patch.object(rollout, "existing_stores"), patch("httpx.Client") as client:
        probe = client.return_value.__enter__.return_value.get
        for status in (403, 503, 302, 200):
            probe.return_value.status_code = status
            probe.return_value.json.return_value = {"ready":False}
            with pytest.raises(RuntimeError, match="not ready"):
                rollout.verify(cfg, room, review)
        probe.return_value.json.return_value = {"ready":True, "mode":"private-review"}
        rollout.verify(cfg, room, review)
        assert probe.call_args.kwargs["params"] == {"team":"T1", "channel":"C1"}
        assert client.call_args.kwargs["follow_redirects"] is False
        assert client.call_args.kwargs["trust_env"] is False
        assert probe.call_args.args[0] == "https://api.mlai.au/api/v1/agent-runtime/internal/tasks/admit-slack/"
        probe.reset_mock()
        cfg.PROACTIVE_EVENT_BACKEND_ORIGIN = "https://other.invalid"
        with pytest.raises(RuntimeError):
            rollout.verify(cfg, room, review)
        with pytest.raises(RuntimeError):
            rollout.verify(settings(room, PROACTIVE_TASK_API_KEY="a" * 64), room)
        probe.assert_not_called()


def test_multi_channel_release_checks_each_exact_workspace_resource():
    import httpx

    room = "T1:joined"
    review = "T1:C1,C2,C3:UB"
    cfg = settings(room, **rollout.task_settings(room, review), PROACTIVE_TASK_API_KEY="a" * 64)
    assert cfg.PROACTIVE_EVENT_CHANNEL_IDS == "C1,C2,C3"
    ready = httpx.Response(200, json={"ready": True, "mode": "private-review"})
    throttled = httpx.Response(429, headers={"Retry-After": "3"})
    with patch.object(rollout, "existing_stores"), patch("httpx.Client") as client, patch("time.sleep") as wait:
        probe = client.return_value.__enter__.return_value.get
        probe.side_effect = [ready, throttled, ready, ready]
        rollout.verify(cfg, room, review)
        wait.assert_called_once_with(3)
        assert [call.kwargs["params"] for call in probe.call_args_list] == [
            {"team": "T1", "channel": ch} for ch in ["C1", "C2", "C2", "C3"]
        ]
        for failure in (httpx.Response(503), httpx.Response(200, json={"ready": False}), throttled):
            probe.side_effect = [ready, failure, failure]
            with pytest.raises(RuntimeError, match="not ready"):
                rollout.verify(cfg, room, review)
        cfg.PROACTIVE_EVENT_CHANNEL_IDS = "C1,C2,C3,C4"
        with pytest.raises(RuntimeError, match="Unexpected task setting"):
            rollout.verify(cfg, room, review)


def test_existing_points_flex_accepts_only_compatible_layouts(tmp_path):
    path = tmp_path / "disposable.db"
    path.touch()
    values = SimpleNamespace(**{key: str(path) for key in rollout._LEGACY_COLUMNS})
    columns = ("request_id slack_user_id channel_id expires_at status locked_by locked_until "
               "message_ts last_error_code created_at updated_at shared_at").split()
    db = MagicMock()
    db.execute.side_effect = lambda sql: list(enumerate(columns)) if "points_flex_shares" in sql else []
    with patch.object(rollout.sqlite3, "connect", return_value=db):
        rollout.existing_stores(values)
        columns.append("thread_ts")
        rollout.existing_stores(values)
        columns.remove("slack_user_id")
        with pytest.raises(RuntimeError, match="points_flex_shares"):
            rollout.existing_stores(values)


def test_agenda_diagnostics_count_only_known_routes():
    from roo.community.diagnostics import counts

    def decision(**fields):
        values = dict(requested_resource="committee_agenda", destination_type="channel",
                      layer="v2-unsupported", in_thread=True, text="example.org/private/… Hey, add this")
        return "ROUTING_DECISION " + json.dumps({**values, **fields})

    assert counts([
        decision(), decision(text="[url] add this"), decision(in_thread=False),
        decision(destination_type="dm"), decision(layer="v2"), decision(requested_resource="general"),
        'ROUTING_DECISION {"requested_resource": "committee_agenda",',
        "ROOM_HEALTH agenda_command", "ROOM_HEALTH agenda_denied", "ROOM_HEALTH agenda_notion",
        "ROOM_HEALTH agenda_clarify", "COMMITTEE_AGENDA_UNAVAILABLE error_type=Private",
    ]) == dict(agenda_draft=3, agenda_link_first_thread_draft=2, agenda_command=1, agenda_denied=1,
               agenda_notion=1, agenda_clarify=1, agenda_unavailable=1)


def test_live_diagnostics_only_publish_known_counters(capsys):
    from roo.community import diagnostics

    error = RuntimeError("private details")
    error.response = {"error": "missing_scope", "messages": ["private details"]}
    diagnostics.failure(error)
    diagnostics.failure(TimeoutError("private details"))
    error.response["error"] = "private details"
    diagnostics.failure(error)
    diagnostics.record("sent")
    diagnostics.record("private details")
    output = capsys.readouterr().out
    assert "private details" not in output
    totals = diagnostics.counts(output.splitlines() + [
        "ROOM_HEALTH sent private details", "ROOM_HEALTH private details",
        "ROOM_HEALTH sent", "ROOM_RECALL_UNAVAILABLE error_type=private",
        "ROOM_ADMISSION_DENIED", "ROOM_VALIDATION_UNAVAILABLE", "ROOM_RECALL_WITHDRAWN",
        "Traceback private details",
    ])
    assert totals == dict(
        sent=2, missing_scope=1, timeout=1, unavailable=1, recall_unavailable=1,
        admission_failed=1, validation_failed=1, withdrawn=1,
    )
    cfg = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / ".github/workflows/deploy-roo.yml").read_text()
    )
    script = cfg["jobs"]["rollout-diagnostics"]["steps"][0]["with"]["script"]
    assert "grep" not in script
    assert "--no-log-prefix" in script and "| python3 roo/community/diagnostics.py" in script
