"""Public ingress, handoff and destination checks using local doubles, no startup."""

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

from fastapi import HTTPException
import pytest

from tests.roo import test_community_chat_trial as doubles

offline, trial = doubles.offline, doubles.trial


@pytest.mark.asyncio
@pytest.mark.parametrize("subtype", ["file_share", None])
async def test_public_meme_upload_reaches_astra_once_and_only_replies_in_thread(
    trial, monkeypatch, tmp_path, subtype
):
    from roo import main
    from roo.community import intake, memes

    s = trial.settings
    s.ROO_ROOM_TEAM_ID = memes.TEAM
    s.ROO_ROOM_ALL_PUBLIC = True
    s.ROO_ROOM_STATE_DIR = str(tmp_path)
    s.ROO_ROOM_CONTRIBUTIONS_ENABLED = True
    s.ROO_MEME_MODE = "ratings"
    s.START_HERE_INTRO_ENABLED = False
    s.BOOST_LINK_LOVE_ENABLED = False
    room = intake.Room(memes.TEAM, memes.CHANNEL, "random-and-memes", "UBOT")
    monkeypatch.setattr(intake, "verify", lambda *a, **kw: room)
    monkeypatch.setattr("roo.slack_client.get_channel_id", lambda channel: None)
    monkeypatch.setattr(memes, "read_images", lambda *a: [b"synthetic pixels"])
    other = AsyncMock()
    monkeypatch.setattr(main.room_delivery, "slack_event", other)
    file = dict(id="F1", mimetype="image/png", user="U1", mode="hosted")
    event = dict(type="message", channel=room.channel, user="U1", text="", subtype=subtype,
                 ts=f"{int(time.time()) - 1}.000100", files=[file], channel_type="channel")
    client = MagicMock()
    client.conversations_history.return_value = {"ok": True, "messages": [dict(event, subtype=None)]}
    client.chat_postMessage.return_value = {"ok": True, "ts": "199.2", "channel": room.channel}
    monkeypatch.setattr("roo.slack_client.get_slack_client", lambda: client)
    trial.decision = {"name": "judge_meme", "arguments": json.dumps({"score": 7, "line": "Oh dear."})}
    payload = dict(event_id="Ev1", team_id=room.workspace, event=event)
    state = SimpleNamespace(slack_event_disposition="claimed")
    response = await main.slack_events(SimpleNamespace(json=AsyncMock(return_value=payload), state=state))
    assert response.status_code == 200
    await main.drain_slack_actions()
    (request, body), = trial.calls
    assert request.url.path == "/v1/responses"
    assert body["model"] == "gpt-6.3-astra" and body["store"] is False
    assert body["input"][1]["content"][1]["type"] == "input_image"
    assert [tool["name"] for tool in body["tools"]] == ["judge_meme"]
    other.assert_not_awaited()
    client.chat_postMessage.assert_called_once()
    sent = client.chat_postMessage.call_args.kwargs
    assert sent["channel"] == room.channel and sent["thread_ts"] == event["ts"]
    assert sent["text"] == "<@U1>  7/10  Oh dear.\n\n" + memes._JURY_NOTE
    assert sent["mrkdwn"] is True and sent["parse"] == "none"


@pytest.mark.asyncio
async def test_app_mention_controls_and_hermes_copies_have_one_owner(trial, monkeypatch, tmp_path):
    from roo import main
    from roo.community import intake
    from roo.community.hermes import Admission

    s = trial.settings
    s.ROO_ROOM_STATE_DIR = str(tmp_path)
    s.ROO_ROOM_TEAM_ID = "T1"
    s.ROO_ROOM_CHANNEL_IDS = "C1"
    s.PROACTIVE_TASKS_ENABLED = True
    s.PROACTIVE_EVENT_TEAM_ID = "T1"
    s.PROACTIVE_EVENT_CHANNEL_IDS = "C1"
    s.PROACTIVE_TASK_BOT_USER_ID = "UBOT"
    room = intake.Room("T1", "C1", "builders", "UBOT")
    membership = MagicMock(return_value=room)
    monkeypatch.setattr(intake, "verify", membership)
    event = {
        "type": "app_mention",
        "text": "<@UBOT> run: compare the options",
        "channel": "C1",
        "user": "U1",
        "ts": "200.01",
        "_slack_team_id": "T1",
        "_slack_event_id": "Ev1",
        "_verified_room": room,
    }
    admit = AsyncMock(return_value=Admission("queued", "Queued", new=True))
    post = MagicMock(return_value={"ok": True})
    monkeypatch.setattr(main, "admit_hermes", admit)
    monkeypatch.setattr(main, "post_message", post)
    shared = main._with_slack_delivery_context(
        event, {"event_id": "Ev1", "team_id": "T1", "is_ext_shared_channel": True}
    )
    assert not main._task_channel_enabled(s, shared, "T1")
    await main._handle_public_message_with_room_choice(dict(event, type="message"), slack_team_id="T1")
    await main._handle_app_mention_with_room_choice(event, slack_team_id="T1")
    post.assert_called_once()
    admit.assert_awaited_once()
    membership.assert_called_once_with(s, "T1", "C1", fresh=True)
    assert post.call_args.kwargs["thread_ts"] == "200.01"
    assert post.call_args.kwargs["text"] == "Queued"
    assert not trial.calls

    dispatch = AsyncMock()
    monkeypatch.setattr(main.room_delivery, "slack_event", dispatch)
    await main._handle_app_mention_with_room_choice(dict(event, text="<@UBOT> shush"), slack_team_id="T1")
    dispatch.assert_awaited_once()
    admit.assert_awaited_once()


@pytest.mark.asyncio
async def test_hermes_receipt_is_withheld_if_bot_membership_changes_during_admission(trial, monkeypatch):
    from roo import main
    from roo.community import hermes, intake

    settings = trial.settings
    settings.ROO_ROOM_ALL_PUBLIC = True
    settings.PROACTIVE_TASKS_ENABLED = True
    settings.PROACTIVE_EVENT_TEAM_ID = "T1"
    settings.PROACTIVE_EVENT_CHANNEL_IDS = "C1,C2"
    settings.PROACTIVE_TASK_BOT_USER_ID = "UBOT"
    settings.PROACTIVE_EVENT_BACKEND_ORIGIN = "https://agent.invalid"
    settings.PROACTIVE_TASK_API_KEY = "x" * 64
    room = intake.Room("T1", "C2", "builders", "UBOT")
    event = dict(type="app_mention", text="<@UBOT> run: compare the options", channel="C2",
                 user="U1", ts="200.01", _slack_team_id="T1", _slack_event_id="Ev1", _verified_room=room)
    membership = MagicMock(side_effect=[room, None])
    monkeypatch.setattr(intake, "verify", membership)
    submit = AsyncMock(return_value=hermes.Admission("queued", "Queued", new=True))
    monkeypatch.setattr(hermes, "_submit", submit)
    post = MagicMock()
    monkeypatch.setattr(main, "post_message", post)
    await main._handle_app_mention_with_room_choice(event, slack_team_id="T1")
    submit.assert_awaited_once()
    assert membership.call_count == 2
    membership.assert_called_with(settings, "T1", "C2", fresh=True)
    post.assert_not_called()
    assert not trial.calls


@pytest.mark.asyncio
async def test_native_endpoint_rejects_spoofed_transcripts_and_requires_its_own_secret(
    trial, monkeypatch, tmp_path
):
    from roo import main

    s = trial.settings
    s.ROO_ROOM_STATE_DIR = str(tmp_path)
    grant = dict(
        installation_id=str(UUID(int=7)),
        community_id=str(UUID(int=8)),
        channel_id=str(UUID(int=9)),
        bot_pubkey="a" * 64,
        generation=1,
    )
    s.ROO_NATIVE_GRANTS = json.dumps([grant])
    s.ROO_NATIVE_EVENT_KEY = "event-only" * 5
    callback = AsyncMock(return_value="quiet")
    monkeypatch.setattr(main.room_delivery, "native_event", callback)
    payload = dict(
        installation_id=grant["installation_id"], channel_id=grant["channel_id"], source_event_id="b" * 64
    )

    def req(data, key=s.ROO_NATIVE_EVENT_KEY):
        return SimpleNamespace(
            headers={"Authorization": f"Bearer {key}"},
            body=AsyncMock(return_value=json.dumps(data).encode()),
        )

    with pytest.raises(HTTPException) as e:
        await main.community_event(req(payload, "wrong"), s)
    assert e.value.status_code == 401
    with pytest.raises(HTTPException) as e:
        await main.community_event(req(dict(payload, channel_id="other")), s)
    assert e.value.status_code == 422
    callback.assert_not_awaited()
    assert await main.community_event(req(payload), s) == {"status": "pending"}
    await main.drain_slack_actions()
    callback.assert_awaited_once_with(s, payload)
    monkeypatch.setattr(main.inbox, "enqueue", MagicMock(side_effect=main.inbox.InboxUnavailable()))
    with pytest.raises(HTTPException) as failure:
        await main.community_event(req(payload), s)
    assert failure.value.status_code == 503
    callback.assert_awaited_once()
    assert not trial.calls


@pytest.mark.asyncio
async def test_real_entry_untagged_new_participant_has_no_actions_or_cross_user_session(
    trial, monkeypatch, tmp_path
):
    from roo import main
    from roo.community import intake

    s = trial.settings
    s.ROO_ROOM_TEAM_ID = "T1"
    s.ROO_ROOM_ALL_PUBLIC = True
    s.ROO_ROOM_STATE_DIR = str(tmp_path)
    s.ROO_ROOM_REFERENCES_ENABLED = True
    s.ROO_ROOM_HISTORY_ENABLED = True
    s.ROO_CONTEXTUAL_RESPONSES_ENABLED = False
    s.START_HERE_INTRO_ENABLED = False
    s.BOOST_LINK_LOVE_ENABLED = False
    trial.decision = {
        "name": "room_reply",
        "arguments": json.dumps({"choice": "answer", "text": "Use the east entrance.", "source": 0}),
    }
    now = int(time.time())
    root = f"{now - 40}.000001"
    stamp = f"{now - 3}.000001"
    event = dict(
        type="message",
        user="U3",
        channel_type="channel",
        channel="C1",
        thread_ts=root,
        ts=stamp,
        text="And which entrance?",
    )
    room = intake.Room("T1", "C1", "builders", "UBOT")

    def earlier():
        return [
            dict(ts=root, user="U2", role="member", text="Is the library open?"),
            dict(
                ts=f"{now - 7}.000011",
                user="UBOT",
                role="roo",
                text="It is. The east door is open.",
                thread_ts=root,
            ),
        ]

    intake.remember(
        intake.archive(s), room.key, [dict(r, canonical_id=room.original(r["ts"])) for r in earlier()]
    )
    monkeypatch.setattr(intake, "verify", lambda *args, **kwargs: room)
    monkeypatch.setattr("roo.slack_client.get_channel_id", lambda channel: None)
    monkeypatch.setattr(
        main, "get_contextual_conversation_store", lambda *a: pytest.fail("no session authority")
    )
    monkeypatch.setattr(main, "get_agent", lambda: pytest.fail("no access to skills"))
    monkeypatch.setattr(main, "_handle_points_claim_reply", AsyncMock(return_value=False))
    monkeypatch.setattr(main, "_handle_meeting_room_text_choice", AsyncMock(return_value=False))
    client = MagicMock()
    client.conversations_replies.return_value = dict(ok=True, messages=[*earlier(), event])
    client.conversations_history.return_value = dict(ok=True, messages=earlier()[:1])
    monkeypatch.setattr("roo.slack_client.get_slack_client", lambda: client)
    send = client.chat_postMessage
    send.return_value = {"ok": True, "ts": f"{now}.1"}
    payload = dict(event_id="Ev2", team_id="T1", event=event)
    for _ in range(2):
        state = SimpleNamespace(slack_event_disposition="claimed")
        response = await main.slack_events(
            SimpleNamespace(json=AsyncMock(return_value=payload), state=state)
        )
        assert response.status_code == 200
        await main.drain_slack_actions()
    send.assert_called_once()
    assert send.call_args.kwargs["unfurl_links"] is False
    assert send.call_args.kwargs["unfurl_media"] is False
    assert send.call_args.kwargs["thread_ts"] == root
    assert send.call_args.kwargs["text"] == "Use the east entrance."
    assert len(trial.calls) == 1
    body = trial.calls[0][1]
    assert [tool["name"] for tool in body["tools"]] == ["room_reply"]
    data = json.loads(body["input"][1]["content"])
    assert data["reply_to_roo"] is True and data["author"] == "U3"
    assert [turn["author"] for turn in data["turns"]] == ["U2", "UBOT"]


def test_disabled_room_and_explicit_config_boundaries():
    from roo.config import Settings

    def settings(**kwargs):
        return Settings(
            _env_file=None,
            SLACK_BOT_TOKEN="test",
            SLACK_SIGNING_SECRET="test",
            OPENAI_API_KEY="test",
            **kwargs,
        )

    default = settings()
    assert not (
        default.ROO_ROOM_HISTORY_ENABLED
        or default.ROO_ROOM_ALL_PUBLIC
        or default.ROO_ROOM_CONTRIBUTIONS_ENABLED
        or default.PROACTIVE_TASKS_ENABLED
    )
    for kw in (
        {"ROO_ROOM_ALL_PUBLIC": True},
        {"ROO_ROOM_TEAM_ID": "T1", "ROO_ROOM_CHANNEL_IDS": "C1,D1"},
        {"ROO_SURFACE": "admin", "ROO_ROOM_HISTORY_ENABLED": True},
        {"ROO_ROOM_RETENTION_DAYS": 999},
        {"PROACTIVE_TASKS_ENABLED": True},
        {"ROO_NATIVE_GRANTS": "[]", "ROO_API_KEY": "z" * 40, "ROO_NATIVE_EVENT_KEY": "z" * 40},
    ):
        with pytest.raises(ValueError):
            settings(**kw)


@pytest.mark.asyncio
async def test_pilot_receipt_failure_after_dispatch_does_not_execute_twice(trial, monkeypatch):
    from roo import main

    store = MagicMock()
    store.claim_message.return_value = True
    store.find_session.return_value = None
    store.record_roo_response.side_effect = OSError("simulated storage failure")
    monkeypatch.setattr(main, "get_bot_user_id", lambda: "UBOT")
    monkeypatch.setattr(main, "get_contextual_conversation_store", lambda path: store)
    monkeypatch.setattr(main, "_get_addressing_history", AsyncMock(return_value=[]))
    dispatch = AsyncMock(return_value={"post_response": {"ok": True, "ts": "301.0"}, "result": {}})
    monkeypatch.setattr(main, "_handle_mention", dispatch)
    event = dict(user="U1", channel="C1", ts="300.0", text="<@UBOT|roo> hello",
                 _verified_room=trial.room, _slack_team_id="T1", _slack_event_id="Ev1")
    for kind, source in (("message", "channel_message"), ("app_mention", "app_mention")):
        await main._handle_contextual_slack_message_safely(
            dict(event, type=kind), slack_team_id="T1", trigger_source=source
        )
    store.claim_message.assert_called_once()
    store.record_roo_response.assert_called_once()
    dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_signed_history_only_observation_no_sdk_posts_or_retries(trial, monkeypatch, tmp_path):
    import hashlib
    import hmac
    import httpx
    from roo import main
    from roo.community import intake

    s = trial.settings
    s.ROO_ROOM_TEAM_ID = "T1"
    s.ROO_ROOM_ALL_PUBLIC = True
    s.ROO_ROOM_STATE_DIR = str(tmp_path)
    s.ROO_ROOM_HISTORY_ENABLED = True
    s.ROO_CONTEXTUAL_RESPONSES_ENABLED = False
    s.START_HERE_INTRO_ENABLED = False
    s.BOOST_LINK_LOVE_ENABLED = False
    receipts = MagicMock()
    receipts.claim_event.side_effect = [("claimed", "lease"), ("completed", None)]
    monkeypatch.setattr(main, "get_slack_receipt_store", lambda path: receipts)
    room = intake.Room("T1", "C1", "builders", "UBOT")
    verify = MagicMock(return_value=room)
    monkeypatch.setattr(intake, "verify", verify)
    monkeypatch.setattr("roo.slack_client.get_channel_id", lambda channel: None)
    monkeypatch.setattr(main, "start_slack_action", lambda *a: pytest.fail("observation must be passive"))
    now = int(time.time())
    event = dict(
        type="message",
        user="U3",
        channel_type="channel",
        channel="C1",
        ts=f"{now - 1}.000002",
        text="First test of the projector.",
    )
    body = json.dumps(dict(team_id="T1", event_id="Ev2", event=event)).encode()
    signed = hmac.new(b"test", f"v0:{now}:".encode() + body, hashlib.sha256).hexdigest()

    async def request(signature):
        headers = {"X-Slack-Request-Timestamp": str(now), "X-Slack-Signature": "v0=" + signature}
        req = httpx.Request("POST", "http://test/slack/events", headers=headers, content=body)
        return await httpx.ASGITransport(app=main.app).handle_async_request(req)

    assert (await request("0" * 64)).status_code == 403
    verify.assert_not_called()
    assert (await request(signed)).status_code == 200
    assert (await request(signed)).status_code == 200
    verify.assert_called_once()
    receipts.complete.assert_called_once()
    assert intake.archive(s).lookup(room.key, ts=event["ts"])["text"] == event["text"]
    assert not trial.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "count,withdraw", [(1000, None), (10000, None), (1000, "edited"), (1000, "deleted")]
)
async def test_real_tag_to_answer_with_distant_decision_reversal_and_deleted_source(
    trial, monkeypatch, tmp_path, count, withdraw
):
    from roo import main, slack_client
    from roo.community import intake
    from roo.request_context import ChannelMetadata

    s = trial.settings
    s.ROO_ROOM_HISTORY_ENABLED = True
    s.ROO_ROOM_TEAM_ID = "T1"
    s.ROO_ROOM_ALL_PUBLIC = True
    s.ROO_ROOM_STATE_DIR = str(tmp_path)
    room = intake.Room("T1", "C1", "builders", "UBOT")
    monkeypatch.setattr(intake, "verify", lambda *a, **k: room)
    monkeypatch.setattr(main, "get_agent", lambda: trial.agent)
    monkeypatch.setattr(main, "_maybe_handle_manual_jobs_trigger", AsyncMock(return_value=False))
    monkeypatch.setattr(
        slack_client,
        "get_channel_metadata",
        lambda *a: ChannelMetadata(status="available", name="builders"),
    )
    base = int(time.time()) - count - 50
    stamp = lambda n: f"{base + n}.000002"
    lines = {
        0: "Banksia walk-through venue?",
        1: "We agreed on the library.",
        2: "Correction for Banksia. Confirmed at the hall.",
        3: "The kiosk is the new Banksia venue.",
    }
    records = [
        dict(
            ts=stamp(i),
            user=f"U{i % 53}",
            canonical_id=room.original(stamp(i)),
            text=lines.get(i, f"Other build {i % 151} topic {i}"),
            role="member",
            thread_ts=stamp(0) if i < 4 else stamp(i),
        )
        for i in range(count)
    ]
    store = intake.archive(s)
    intake.remember(store, room.key, records)
    store.delete(room.key, ts=stamp(3))
    records.pop(3)
    cited_link = f"https://example.slack.com/archives/C1/p{stamp(2).replace('.', '')}"
    trial.reply = f"It's at the hall. [Venue update]({cited_link})"
    client = MagicMock()

    def page(ts=None, oldest="0", latest="9999999999", limit=50, inclusive=False, **kw):
        def keep(r):
            return (
                (ts or r["ts"]) == r["thread_ts"]
                and r["ts"] >= oldest
                and (r["ts"] <= latest if inclusive else r["ts"] < latest)
            )

        messages = [r for r in reversed(records) if keep(r)][:limit]
        if withdraw and len(trial.calls) == 2:
            if withdraw == "deleted":
                messages = [r for r in messages if r["ts"] != stamp(count - 1)]
            else:
                messages = [
                    dict(r, edited={"ts": stamp(count + 1)}) if r["ts"] == stamp(count - 1) else r
                    for r in messages
                ]
        return dict(ok=True, messages=messages)

    client.conversations_history.side_effect = page
    client.conversations_replies.side_effect = page
    client.chat_getPermalink.side_effect = lambda channel, message_ts: dict(
        ok=True, permalink=f"https://example.slack.com/archives/C1/p{message_ts.replace('.', '')}"
    )
    client.chat_postMessage.return_value = {"ok": True, "ts": stamp(count + 1)}
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: client)
    event = dict(
        type="app_mention",
        channel="C1",
        user="U99",
        ts=stamp(count),
        _slack_team_id="T1",
        _slack_event_id="Ev3",
        _verified_room=room,
        text="<@UBOT> Which venue for the Banksia walk-through?",
    )
    records.append(dict(event, thread_ts=event["ts"]))
    await main._handle_mention(event)
    if withdraw:
        client.chat_postMessage.assert_not_called()
    else:
        client.chat_postMessage.assert_called_once()
        assert (
            client.chat_postMessage.call_args.kwargs["text"] == f"It's at the hall. <{cited_link}|Source>"
        )
    assert len(trial.calls) == 2
    payload = json.loads(trial.calls[-1][1]["messages"][1]["content"].split("\n", 1)[1])
    assert len(payload["evidence"]) <= 10 and payload["truncated"]
    assert lines[3] not in str(payload)
    (hit,) = [e for e in payload["evidence"] if e["text"] == lines[2]]
    assert hit["speaker_id"] == "U2" and hit["thread"] == stamp(0)
    assert hit["source_url"].endswith(stamp(2).replace(".", ""))
    assert lines[2] in str(trial.calls[0][1]["input"])


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [None, TimeoutError(), "revoked_during_read"])
async def test_cached_room_cannot_grant_tagged_model_access(trial, monkeypatch, result):
    from roo import main
    from roo.community import intake

    trial.settings.ROO_ROOM_HISTORY_ENABLED = True
    event = dict(
        type="app_mention", user="U1", channel="C1", ts="5.0", text="<@UBOT> Hi",
        _slack_team_id="T1", _slack_event_id="Ev1", _verified_room=trial.room,
    )
    delayed = result == "revoked_during_read"
    verify = MagicMock(side_effect=[trial.room, None] if delayed else [result])
    read = MagicMock(return_value=[dict(user="U2", ts="4.0", text="private after change")])
    post = MagicMock()
    monkeypatch.setattr(intake, "verify", verify)
    monkeypatch.setattr(main, "get_recent_channel_messages", read)
    monkeypatch.setattr(main, "get_agent", lambda: trial.agent)
    monkeypatch.setattr(main, "_maybe_handle_manual_jobs_trigger", AsyncMock(return_value=False))
    monkeypatch.setattr(main, "post_message", post)
    assert await main._handle_mention(event) is None
    assert read.call_count == int(delayed)
    assert verify.call_count == 1 + int(delayed)
    assert all(call.kwargs["fresh"] for call in verify.call_args_list)
    post.assert_not_called()
    assert not trial.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("thread", [None, "4.0"])
@pytest.mark.parametrize("change", ["unchanged", "deleted", "edited", "author", "legacy_skill"])
async def test_empty_snapshot_rechecks_tag_before_conversational_post(trial, monkeypatch, thread, change):
    from roo import main
    from roo.community import intake

    event = dict(
        type="app_mention", user="U1", channel="C1", ts="5.0", text="<@UBOT> Hi",
        thread_ts=thread, _slack_team_id="T1", _slack_event_id="Ev1", _verified_room=trial.room,
    )
    current = dict(event)
    if change == "edited":
        current["edited"] = {"ts": "6.0"}
    if change == "author":
        current["user"] = "U2"
    client, post = MagicMock(), MagicMock(return_value={"ok": True, "ts": "7.0"})
    check = client.conversations_replies if thread else client.conversations_history
    check.return_value = dict(ok=True, messages=[] if change == "deleted" else [current])
    skill = change == "legacy_skill"
    agent = SimpleNamespace(handle_mention=AsyncMock(
        return_value={"message": "Done", "skill_used": "existing" if skill else None}
    ))
    monkeypatch.setattr(intake, "verify", lambda *a, **k: trial.room)
    monkeypatch.setattr(main, "get_recent_channel_messages", MagicMock(return_value=[]))
    monkeypatch.setattr(main, "get_thread_messages", MagicMock(return_value=[]))
    monkeypatch.setattr("roo.slack_client.get_slack_client", lambda: client)
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    monkeypatch.setattr(main, "_maybe_handle_manual_jobs_trigger", AsyncMock(return_value=False))
    monkeypatch.setattr(main, "post_message", post)
    await main._handle_mention(event)
    agent.handle_mention.assert_awaited_once()
    assert check.call_count == int(not skill)
    assert post.call_count == int(change in ("unchanged", "legacy_skill"))


@pytest.mark.asyncio
@pytest.mark.parametrize("team,channel,kind,marker", [
    ("T1", "C2", "channel", "different_room"),
    ("T2", "C1", "channel", "different_workspace"),
    ("T1", "C1", "channel", "failed_intake"),
    ("T1", "C1", "channel", "grant_removed"),
    ("T1", "C1", "channel", "missing_event_id"),
    ("T1", "C1", "group", "private"),
    ("T1", "D1", "im", "direct"),
])
async def test_ordinary_tags_and_dms_cannot_inherit_pilot_reads_or_model(
    trial, monkeypatch, team, channel, kind, marker
):
    from roo import main, slack_client
    from roo.community import intake
    from roo.request_context import ChannelMetadata

    if marker == "grant_removed":
        trial.settings.ROO_ROOM_CHANNEL_IDS = ""
    monkeypatch.setattr(main, "get_agent", lambda: trial.agent)
    monkeypatch.setattr(main, "_maybe_handle_manual_jobs_trigger", AsyncMock(return_value=False))
    monkeypatch.setattr(main, "post_message", MagicMock(return_value={"ok": True, "ts": "6.0"}))
    monkeypatch.setattr(slack_client, "get_channel_metadata",
                        lambda *a: ChannelMetadata(status="available", name="ordinary"))
    existing = MagicMock(return_value=[dict(user="U2", ts="4.0", text="ordinary history")])
    monkeypatch.setattr("roo.agent.get_thread_messages", existing)
    read = AsyncMock(side_effect=AssertionError("outside room must not read a room snapshot"))
    monkeypatch.setattr(main, "_get_addressing_history", read)
    event = dict(
        type="message" if kind == "im" else "app_mention", user="U1", channel=channel,
        channel_type=kind, ts="5.0", text="<@UBOT> Hello",
        _slack_team_id=team, _slack_event_id="" if marker == "missing_event_id" else "Ev1",
    )
    if marker != "failed_intake":
        event["_verified_room"] = intake.Room(team, channel, "ordinary", "UBOT")
    await main._handle_mention(event)
    read.assert_not_awaited()
    existing.assert_called_once_with(channel, "5.0")
    assert len(trial.calls) == 2
    chat = trial.calls[-1][1]
    assert chat["model"] == doubles.LUNA
    assert "ordinary history" in chat["messages"][1]["content"]
    prompt = chat["messages"][0]["content"]
    assert "Community Roo" not in prompt
    assert "Use the thread root" not in prompt
    assert "Answer plainly and factually" not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("thread", [None, "4.0"])
async def test_original_contextual_pilot_keeps_its_own_classifier_and_route(trial, monkeypatch, thread):
    from roo import main

    channel = "C09L4DMMU5N"
    store = MagicMock()
    store.claim_message.return_value = True
    store.find_session.return_value = None
    monkeypatch.setattr(main, "get_contextual_conversation_store", lambda path: store)
    monkeypatch.setattr(main, "get_bot_user_id", lambda: "UBOT")
    channel_read, thread_read = MagicMock(return_value=[]), MagicMock(return_value=[])
    monkeypatch.setattr(main, "get_recent_channel_messages", channel_read)
    monkeypatch.setattr(main, "get_thread_messages", thread_read)
    handle = AsyncMock(return_value={"result": {}, "post_response": {"ts": "6.0"}})
    monkeypatch.setattr(main, "_handle_mention", handle)
    event = dict(type="message", channel=channel, user="U1", ts="5.0",
                 _slack_team_id="T1", _slack_event_id="Ev2", text="<@UBOT> hello", thread_ts=thread)
    await main._handle_contextual_slack_message(event, slack_team_id="T1", trigger_source="channel_message")
    if thread:
        thread_read.assert_called_once_with(channel, thread)
        channel_read.assert_not_called()
    else:
        channel_read.assert_called_once_with(channel, before_ts="5.0", limit=8, lookback_hours=1)
        thread_read.assert_not_called()
    handle.assert_awaited_once()
    assert "_conversation_snapshot" not in handle.await_args.args[0]
    assert not handle.await_args.args[0]["implicit_addressing"]


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,team,channel", [
    (False, "T1", "C1"), (True, "T2", "C1"), (True, "T1", "C2"),
])
async def test_disabled_and_out_of_scope_tasks_never_intercept_normal_routing(
    trial, monkeypatch, enabled, team, channel
):
    from roo import main

    trial.settings.PROACTIVE_TASKS_ENABLED = enabled
    trial.settings.PROACTIVE_EVENT_TEAM_ID = "T1"
    trial.settings.PROACTIVE_EVENT_CHANNEL_IDS = "C1"
    trial.settings.ROO_CONTEXTUAL_RESPONSES_ENABLED = False
    admit = AsyncMock(side_effect=AssertionError("task admission outside grant"))
    ordinary = AsyncMock()
    monkeypatch.setattr(main, "admit_hermes", admit)
    monkeypatch.setattr(main, "_handle_mention", ordinary)
    monkeypatch.setattr(main, "_handle_points_claim_reply", AsyncMock(return_value=False))
    monkeypatch.setattr(main, "_handle_meeting_room_text_choice", AsyncMock(return_value=False))
    event = dict(type="app_mention", channel=channel, user="U1", ts="5.0", _slack_team_id=team,
                 _slack_event_id="Ev3", text="<@UBOT> run: compare these")
    await main._handle_app_mention_with_room_choice(event, slack_team_id=team)
    await main._handle_public_message_with_room_choice(dict(event, type="message"), slack_team_id=team)
    ordinary.assert_awaited_once_with(event)
    admit.assert_not_awaited()
