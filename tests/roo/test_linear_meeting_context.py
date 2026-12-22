"""Offline end-to-end meeting replays through the real project and approval gates."""
import json
from types import SimpleNamespace

import pytest

from roo import linear_inference
from roo.linear_meeting_context import context_mode
from roo.skills.executors import linear_meeting_actions as workflow


@pytest.fixture
def replay(monkeypatch):
    team = {"id": "eng", "key": "ENG"}
    projects = {
        pid: {"id": pid, "name": name, "teams": {"nodes": [team]}, "slackChannelId": "C1"}
        for pid, name in (("a", "Invitations"), ("b", "Billing"), ("c", "Analytics"))
    }
    quotes = {"a": "Priya will finish the retry bit by Friday.",
              "b": "Priya will test the refund button by Thursday.",
              "c": "Priya will verify the click count by Tuesday."}
    settings = SimpleNamespace(LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS="a,b,c")
    state = SimpleNamespace(history=[], calls=[], approvals=[], created=[], settings=settings,
                            fact_hint="", history_error=False, incomplete=False, closed=False, scope=["a"])

    class Linear:
        async def list_teams(self):
            return [team]

        async def list_users(self):
            return [{"id": "priya", "name": "Priya"}]

        async def list_active_projects(self):
            return list(projects.values())

        async def list_issue_labels(self):
            return []

        async def list_recent_open_issues(self):
            return []

        async def list_project_issues(self, pid):
            issues = [{"id": "old", "title": "Retry", "identifier": "ENG-9",
                       "state": {"type": "completed"}, "url": "https://linear.app/example/issue/ENG-9"}]
            return {"project": projects[pid], "nodes": issues if state.closed else [],
                    "truncated": state.incomplete, "snapshotAt": "2026-12-22T02:00:00Z"}

        async def list_project_updates(self, pid):
            state.history.append(pid)
            if state.history_error:
                raise TimeoutError()
            return {"project": {**projects[pid], "content": f"Purpose of {pid}."},
                    "nodes": [{"body": f"Blocker in {pid}.", "createdAt": "2026-12-21T00:00:00Z",
                               "url": f"https://linear.app/example/project/{pid}/updates/1"},
                              {"body": "Earlier.", "createdAt": "2026-12-01T00:00:00Z"}],
                    "truncated": False}

        async def create_issue(self, **payload):
            state.created.append(payload)
            return {"id": "created", "identifier": "ENG-10"}

        async def create_action_batch(self, **payload):
            state.approvals.append(payload)
            return {"id": "batch", "items": [{"position": i, "id": str(i + 1)}
                                              for i in range(len(payload["items"]))]}

        async def create_project_update(self, **payload):
            pytest.fail("Preview must not publish")

    class Provider:
        async def responses_parse(self, messages, response_format, **kwargs):
            assert kwargs["model"] == "gpt-6.3-astra"
            if response_format is linear_inference.LinearMeetingActionBatch:
                return {"action_items": [
                    {"title": quotes[pid], "owner_hint": "Priya", "evidence": quotes[pid],
                     "project_hint": projects[pid]["name"], "explicit_commitment": True,
                     "confidence": 0.99} for pid in state.scope
                ], "project_facts": [{"kind": "health", "text": "On track.", "health": "onTrack",
                                        "evidence": "We are on track.", "project_hint": state.fact_hint}]}
            data = json.loads(messages[-1]["content"])
            state.calls.append(data)
            pid = data["project"]["id"]
            [item] = data["candidates"]
            ref = item["evidence_id"]
            brief = data.get("project_brief", {})
            return {
                "actions": [{"candidate_index": 0, "evidence_ids": [ref], "duplicate_of_index": None,
                             "disposition": "tracked" if state.closed else "new",
                             "semantic_issue_id": "old" if state.closed else None,
                             "semantic_relation": "same_outcome" if state.closed else None,
                             "context_ids": ["project", "update_1"] if brief else [],
                             "context_note": f"Purpose of {pid}." if brief else None}],
                "changes": [{"kind": "next_step", "text": quotes[pid], "evidence_ids": [ref]}],
                "decisions": [], "health": "onTrack" if data["claims"] else None,
                "health_evidence_ids": [data["claims"][0]["evidence_id"]] if data["claims"] else [],
            }

    monkeypatch.setattr(linear_inference, "get_llm_client", lambda provider: Provider())
    monkeypatch.setattr(workflow, "get_settings", lambda: settings)

    async def run(*, publish=False, channel="C1"):
        text = "Create the agreed tasks in Linear."
        if publish:
            text = "Publish a project update in Linear and create the agreed tasks in Linear."
        params = {"transcript": " ".join(quotes[p] for p in state.scope) + " We are on track."}
        if len(state.scope) == 1:
            params["project_hint"] = projects[state.scope[0]]["name"]
        return await workflow.LinearMeetingActionsExecutor()._execute_linear_meeting_actions(
            skill=SimpleNamespace(get_client_class=lambda name: Linear), text=text, params=params,
            user_id="U1", channel_id=channel, thread_ts="1.1", current_message_ts="1.1",
            thread_history=[], slack_context={"workspace_id": "T1"},
        )

    state.run = run
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("publish", [True, False])
async def test_preview_enriches_tasks_without_writing(replay, publish):
    result = await replay.run(publish=publish)
    assert replay.history == ["a"] and not replay.created
    assert result["data"]["review_count"] == 1
    assert ("Draft project update" in result["message"]) == publish
    assert replay.calls[0]["previous_update"]["body"] == "Blocker in a."
    assert replay.calls[0]["project_brief"]["update_2"]["text"] == "Earlier."
    [batch] = replay.approvals
    assert batch["requested_by_slack_user_id"] == "U1"
    payload = batch["items"][0]["issue_input"]
    assert payload["recheck_project_work"] and payload["project_work_snapshot_at"]
    assert "Purpose of a." in payload["description"]
    blocks = json.dumps(result["blocks"])
    assert "Purpose of a." in blocks and "updates/1" in blocks and "retry bit" in blocks


@pytest.mark.asyncio
async def test_context_is_partitioned_even_with_three_projects_on_one_team(replay):
    replay.scope = ["a", "b", "c"]
    result = await replay.run()
    assert result["data"]["review_count"] == 3
    assert sorted(replay.history) == ["a", "b", "c"]
    for data in replay.calls:
        pid = data["project"]["id"]
        assert len(data["quotes"]) == 1 and not data["claims"]
        assert list(data["quotes"].values()) == list(data["quote_context"].values())
        assert data["project_brief"]["project"]["text"] == f"Purpose of {pid}."
    for item in replay.approvals[0]["items"]:
        payload = item["issue_input"]
        assert f"Purpose of {payload['project_id']}." in payload["description"]


@pytest.mark.asyncio
async def test_preview_hides_linear_text_in_other_channels(replay):
    result = await replay.run(channel="C2")
    assert result["data"]["review_count"] == 1
    assert "Purpose of a." not in json.dumps(result)


@pytest.mark.asyncio
async def test_incomplete_inventory_blocks_writes(replay):
    replay.incomplete = True
    result = await replay.run()
    assert result["data"]["skipped_count"] == 1
    assert not replay.approvals and not replay.created and not replay.calls


@pytest.mark.asyncio
async def test_old_notes_cannot_reopen_completed_work(replay):
    replay.closed = True
    result = await replay.run()
    assert "Already closed" in result["message"] and "ENG-9" in result["message"]
    assert not replay.approvals and not replay.created


@pytest.mark.asyncio
async def test_active_project_degrades_to_review_on_missing_optional_history(replay):
    replay.settings.LINEAR_MEETING_CONTEXT_PROJECTS = "a"
    assert context_mode(replay.settings, "a") == "preview"
    replay.settings.LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS = ""
    replay.history_error = True
    result = await replay.run()
    assert result["data"]["review_count"] == 1
    assert not replay.created
    result = await replay.run(publish=True)
    assert "No Linear changes" in result["message"]
    assert not replay.created and len(replay.approvals) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
async def test_active_and_rollback_modes_preserve_authorized_writes_and_astra(replay, active):
    replay.settings.LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS = ""
    replay.settings.LINEAR_MEETING_CONTEXT_PROJECTS = "a" if active else ""
    result = await replay.run()
    assert result["data"]["created_count"] == 1
    assert replay.history == (["a"] if active else [])
    assert ("Purpose of a." in replay.created[0]["description"]) == active

@pytest.mark.asyncio
async def test_other_project_fact_excluded_even_with_just_one_action(replay):
    replay.fact_hint = "Billing"
    result = await replay.run()
    assert result["data"]["review_count"] == 1
    assert "We are on track." not in json.dumps(replay.calls)
    assert replay.history == ["a"]
    result = await replay.run(publish=True)
    assert "separate the notes" in result["message"]
    assert len(replay.approvals) == 1
