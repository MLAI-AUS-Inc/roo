"""Inspect how far synthetic Slack messages travel using the local chat trial doubles.
Run from the reviewed worktree's roo-standalone with no .env or production credentials.
No server, migrations, model inference, database writes or live Slack.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.roo import test_community_chat_trial as doubles

offline, trial = doubles.offline, doubles.trial


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "n,root", [(8, True), (8, False), (100, False), (499, False), (500, False), (1000, False)]
)
async def test_prior_messages_reaching_reply(trial, monkeypatch, n, root):
    from roo import main, slack_client as slack
    from roo.community import history as evidence
    from roo.request_context import ChannelMetadata

    trial.settings.ROO_COMMUNITY_PERSONALITY_ENABLED = False
    trial.settings.ROO_COMMUNITY_OPENAI_MODEL = ""
    trial.settings.ROO_CONTEXTUAL_SHADOW_MODE = False
    store = SimpleNamespace(
        claim_message=lambda **kwargs: True,
        find_session=lambda **kwargs: None,
        record_roo_response=lambda **kwargs: None,
        break_channel_adjacency=lambda **kwargs: None,
    )
    monkeypatch.setattr(main, "get_contextual_conversation_store", lambda p: store)
    monkeypatch.setattr(main, "get_agent", lambda: trial.agent)
    monkeypatch.setattr(main, "get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr(main, "post_message", lambda **kwargs: dict(ok=True, ts="1700003000.0"))
    monkeypatch.setattr(main, "_maybe_handle_manual_jobs_trigger", AsyncMock(return_value=False))
    # Count source acquisition separately from the delivery-time recheck.
    monkeypatch.setattr(evidence.intake, "verify", lambda *args, **kw: trial.room)
    monkeypatch.setattr(evidence, "confirm_rows", lambda *args: True)
    monkeypatch.setattr(
        slack, "get_channel_metadata", lambda *a: ChannelMetadata(status="available", name="demo")
    )
    pages = []
    window = []
    history = [
        dict(ts=f"{1700000000 + i}.000001", user=f"U{i % 25 + 2}", text=f"Detail {i}") for i in range(n)
    ]
    history[0]["text"] = "ROOT_TOPIC: Which venue should we use?"
    history[2]["text"] = "VENUE_CHOSEN: Library"
    history[-1]["text"] = "LAST_TURN: I can bring the projector."
    event = dict(
        ts=f"{1700000000 + n}.000001",
        user="U1",
        text="<@UBOT> What did we decide?",
        type="app_mention",
        channel="C1",
        _slack_team_id="T1",
        _slack_event_id="Ev1",
        _verified_room=trial.room,
    )
    if not root:
        event["thread_ts"] = history[0]["ts"]
    thread = [event] if root else history + [event]

    def replies(**params):
        start = int(params.get("cursor", "0"))
        assert params["ts"] == thread[0]["ts"]
        end = start + params["limit"]
        pages.append(start)
        return dict(
            ok=True,
            messages=thread[start:end],
            response_metadata={"next_cursor": str(end) if end < len(thread) else ""},
        )

    def channel(**params):
        messages = history[-params["limit"] :]
        window.extend(messages)
        return dict(ok=True, messages=messages[::-1])

    monkeypatch.setattr(
        slack,
        "get_slack_client",
        lambda: SimpleNamespace(conversations_history=channel, conversations_replies=replies),
    )
    result = await main._handle_contextual_slack_message(
        event, slack_team_id="T1", trigger_source="app_mention"
    )
    assert result and result["result"]["message"] == trial.reply
    assert len(trial.calls) == 2
    body = trial.calls[-1][1]
    payload = json.loads(body["messages"][1]["content"].split("\n", 1)[1])
    evidence = payload["evidence"]
    record = dict(
        prior=n,
        where="channel" if root else "thread",
        channel_read=len(window),
        thread_pages_total=len(pages),
        received=len(evidence),
        status=payload["evidence_status"],
        root="ROOT_TOPIC" in str(evidence),
        decision="VENUE_CHOSEN" in str(evidence),
        last="LAST_TURN" in str(evidence),
    )
    print("RESULT " + json.dumps(record))
    assert record["received"] == min(10, n)
    assert all(record[key] for key in ("decision", "root", "last"))
    assert record["channel_read"] == (8 if root else 0)
    assert record["thread_pages_total"] == (0 if root else n // 50 + 1)
    assert all(t["speaker"] == "member" for t in evidence)
    assert {t["provenance"] for t in evidence} == {"slack_channel" if root else "slack_thread"}
    assert "VENUE_CHOSEN" in str(trial.calls[0][1]["input"])


def test_untagged_candidate_filters():
    from roo.addressing import candidate_reason_for_message as candidate

    def check(text, session=None, *, thread_ts="1.0"):
        return candidate(text=text, explicit_mention=False, thread_ts=thread_ts, session=session)

    assert check("Roo, what did we decide?") == "plain_roo_name"
    assert check("I think Roo knows where it is.") == "plain_roo_name"
    # Contextual-channel thread replies reach the classifier for booking follow-ups.
    assert check("And which day was it?") == "thread_reply"
    assert (
        check("And which day was it?", SimpleNamespace(session_key="thread:1.0"))
        == "same_user_thread_continuation"
    )
    assert check("Can anyone help with this?") == "thread_reply"
    assert check("Can anyone help with this?", thread_ts=None) is None


def test_addressing_and_answer_share_the_time_cutoff():
    from roo.addressing import _history_for_classifier
    from roo.request_context import build_request_context

    history = [
        dict(ts=f"{100 + i}.0", user="U2", text=text)
        for i, text in enumerate(("before", "current", "after"))
    ]
    recent = _history_for_classifier(
        history, bot_user_id="UBOT", current_user_id="U1", current_message_ts="101.0"
    )
    answer = build_request_context(current_message_ts="101.0", history=history)
    assert [row["text"] for row in recent] == ["before"]
    assert [turn.text for turn in answer.evidence] == ["before"]


def test_large_messages_never_crowd_out_a_short_correction_or_the_thread_root():
    from roo.community.snapshot import select
    from roo.request_context import RequestContext, render_request_context, MAX_CONTEXT_BYTES

    rows = [
        dict(
            ts=f"{i}.0",
            thread_ts="0.0",
            user=f"U{i}",
            role="member",
            text="📋" * 2000,
            provenance="slack_thread",
        )
        for i in range(100)
    ]
    rows[1]["text"] = "Correction for Banksia. Use the hall."
    rows[1]["edited"] = {"ts": "97.3"}
    turns = select(rows, "Which room for Banksia?", "0.0")
    encoded = render_request_context(RequestContext(thread_ts="0.0", evidence=turns))
    packet = json.loads(encoded)
    assert packet["truncated"] and len(encoded.encode()) <= MAX_CONTEXT_BYTES
    assert len(packet["evidence"]) == 10 and packet["evidence"][0]["speaker_id"] == "U0"
    assert packet["evidence"][1]["text"] == rows[1]["text"]
    assert packet["evidence"][1]["edited"] == "97.3"
