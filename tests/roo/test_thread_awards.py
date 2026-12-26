"""Offline tests from a Slack mention through thread reads, ledger receipts and delivery."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from roo import main, slack_client
from roo.agent import RooAgent
from roo.skills.executor import SkillExecutor
from roo.thread_awards import EXAMPLE, is_thread_award_request, parse_thread_award

ROOT = "1800000000.000000"
COMMAND = "1800000010.000001"
TEXT = "<@UROO> Hey, please give everybody in this that's commented in this thread two Roo points."


def reply(user, ts, **extra):
    return {"type": "message", "user": user, "ts": ts, "thread_ts": ROOT, **extra}


def page(*rows, cursor="", **kwargs):
    return {"ok": True, "messages": list(rows), "response_metadata": {"next_cursor": cursor}, **kwargs}


def receipt(user, replay=False):
    return {"success": True, "ledger_id": 17, "recipient": {"slack_user_id": user},
            "replayed": replay, "created": not replay, "new_balance": 234}


def confirmed(actor, user, amount, reason, **kwargs):
    return receipt(user)


@pytest.fixture
def runtime(monkeypatch):
    backend = SimpleNamespace(
        get_admin_details=AsyncMock(return_value={"role": "admin"}),
        get_user_by_slack_id=AsyncMock(return_value="linked"),
        award_points=AsyncMock(side_effect=confirmed),
        resolve_chat_bridge_actor=AsyncMock(return_value=httpx.Response(404, json={"error": "unknown_bridge_sender"})),
    )
    slack = SimpleNamespace(conversations_replies=Mock())
    channel_post = Mock(return_value={"ok": True})
    dm = Mock()
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: slack)
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {"user_id": "UROO", "team_id": "TTEAM"})
    monkeypatch.setattr("roo.skills.executors.mlai_points.send_dm", dm)
    monkeypatch.setattr(main, "post_message", channel_post)
    monkeypatch.setattr(main, "_maybe_handle_manual_jobs_trigger", AsyncMock(return_value=False))
    monkeypatch.setattr(main, "_handle_meeting_room_text_choice", AsyncMock(return_value=False))
    agent = object.__new__(RooAgent)
    agent._surface = "public"
    agent.skills = [SimpleNamespace(name="mlai-points", get_client_class=lambda _: lambda **kwargs: backend)]
    agent.skill_executor = SkillExecutor()
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    monkeypatch.setattr(agent, "_route_v2", AsyncMock(side_effect=AssertionError("model must not select recipients")))
    event = {"type": "app_mention", "text": TEXT, "user": "UADMIN", "channel": "CANY",
             "thread_ts": ROOT, "ts": COMMAND, "_slack_team_id": "TTEAM", "_slack_event_id": "EONE"}
    return SimpleNamespace(backend=backend, slack=slack, dm=dm, post=channel_post, event=event, agent=agent)


async def run(rt, **event_changes):
    event = {**rt.event, **event_changes}
    await main._handle_app_mention_with_room_choice(event, slack_team_id=event["_slack_team_id"])
    return rt.post.call_args.kwargs["text"] if rt.post.called else None


@pytest.mark.parametrize(("command", "expected"), [
    (TEXT, (2, "Commented in this thread")),
    ("Hey <@UROO>, could you give 3 points each to everyone who replied?", (3, "Commented in this thread")),
    ("<@UROO|Roo> award everyone in this thread 4 points each for reviewing", (4, "reviewing")),
    ("<@UROO> give all commenters one Roo point", (1, "Commented in this thread")),
    ("<@UROO> give each person who replied in this thread eight points", (8, "Commented in this thread")),
    ("<@UROO> award 2 points to every commenter in this thread", (2, "Commented in this thread")),
    ("<@UROO> give each thread participant 0.5 points", None),
    ("<@UROO> give all commenters in this thread -2 points", None),
    ("<@UROO> give everyone who replied zero points", None),
    ("<@UROO> give everyone who replied 9999999999 points", None),
    ("<@UROO> give everyone in this thread 2 or 3 points", None),
    ("<@UROO> give everyone in this thread 2 points except <@USAM>", None),
    ("<@UROO> give everyone in this thread 2 points for replying if <@USAM> agrees", None),
    ("<@UROO> give everyone who replied 2 points for helping and 3 points to Sam", None),
    ("Don't give everyone in this thread 2 points <@UROO>", None),
    ("<@UROO> what would happen if I give all commenters 2 points?", None),
    ("<@UROO> `give everyone in this thread 2 points`", None),
    ("give everyone in this thread 2 points", None),
])
def test_read_only_the_explicit_command(command, expected):
    assert parse_thread_award(command, "UROO") == expected
    if expected:
        assert is_thread_award_request(command)


def test_named_award_with_thread_in_reason_stays_on_existing_route():
    assert not is_thread_award_request("<@UROO> give <@USAM> 3 points for helping everyone in this thread")


@pytest.mark.asyncio
async def test_mention_reads_all_pages_and_uses_only_prior_reply_authors(runtime):
    rt = runtime
    rt.slack.conversations_replies.side_effect = [
        page(reply("UROOT", ROOT),
             reply("UONE", "1800000000.000001", text="give <@UNAMED> 99 points"),
             reply("UONE", "1800000000.000002", subtype="file_share"),
             reply("UADMIN", "1800000001.000001"),
             reply("UBOT", "1800000002.000001", bot_id="BBOT"),
             reply("UAPP", "1800000002.000002", app_id="AAPP"),
             reply("UROO", "1800000002.000003"),
             reply("USLACKBOT", "1800000002.000004"),
             reply("USYSTEM", "1800000002.000005", subtype="channel_join"), cursor="second"),
        page(reply("WTWO", "1800000009.000001", subtype="thread_broadcast"),
             reply("UADMIN", COMMAND), reply("ULATE", "1800000010.000002")),
    ]
    result = await run(rt, param_overrides={"points": 500, "target_users": ["UNAMED"]})
    assert "Awarded 2 points" in result and "<@UONE>" in result and "<@WTWO>" in result
    assert "234" not in result
    assert [call.args for call in rt.backend.award_points.await_args_list] == [
        ("UADMIN", user, 2, "Commented in this thread") for user in ("UONE", "WTWO")
    ]
    reads = [call.kwargs for call in rt.slack.conversations_replies.call_args_list]
    assert all(call["latest"] == COMMAND and call["ts"] == ROOT and call["channel"] == "CANY" for call in reads)
    assert reads[1]["cursor"] == "second"
    assert rt.post.call_args.kwargs["thread_ts"] == ROOT
    assert {call.args[0] for call in rt.dm.call_args_list} == {"UONE", "WTWO"}


@pytest.mark.asyncio
@pytest.mark.parametrize("pages", [
    [page(reply("UROOT", ROOT), reply("UONE", "1800000001.000001"), cursor="again"),
     page(cursor="again")],
    [page(reply("UROOT", ROOT), has_more=True)],
    [page(reply("UROOT", ROOT), cursor="next"), {"ok": False}, {"ok": False}],
    [{"ok": True, "messages": None}],
    [page(reply("UROOT", ROOT), reply("UONE", "invalid"))],
    [page(reply("UONE", "1800000001.000001"))],
    [page(reply("UROOT", ROOT), reply("UONE", "1800000001.000001", thread_ts="1800000000.999999"))],
])
async def test_partial_or_unverified_history_never_awards(runtime, pages):
    runtime.slack.conversations_replies.side_effect = pages
    assert "No points were awarded" in await run(runtime)
    runtime.backend.award_points.assert_not_awaited()
    runtime.dm.assert_not_called()


@pytest.mark.asyncio
async def test_no_other_commenters(runtime):
    runtime.slack.conversations_replies.return_value = page(reply("UROOT", ROOT), reply("UADMIN", "1800000004.000001"))
    assert "no eligible commenters" in await run(runtime)
    runtime.backend.award_points.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [None, {"role": "partner"}])
async def test_permissions_checked_before_read(runtime, role):
    runtime.backend.get_admin_details.return_value = role
    assert "full Points Admin" in await run(runtime)
    runtime.slack.conversations_replies.assert_not_called()
    runtime.backend.award_points.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("changes", "response"), [
    ({"thread_ts": None}, EXAMPLE),
    ({"implicit_addressing": True}, None),
    ({"_slack_team_id": "TOTHER"}, "verify the Slack workspace"),
    ({"_slack_team_id": ""}, "verify the Slack workspace"),
    ({"text": "<@UOTHER> give everybody in this thread two Roo points"}, EXAMPLE),
    ({"text": "<@UROO> give everyone in this thread two points except <@UX>"}, EXAMPLE),
])
async def test_no_awards_outside_tagged_source(runtime, changes, response):
    result = await run(runtime, **changes)
    if response:
        assert response in result
    else:
        assert result is None
    runtime.backend.get_admin_details.assert_not_awaited()
    runtime.slack.conversations_replies.assert_not_called()
    runtime.backend.award_points.assert_not_awaited()


@pytest.mark.asyncio
async def test_lost_public_reply_replays_same_awards_and_post(runtime):
    rt = runtime
    rt.slack.conversations_replies.return_value = page(reply("UROOT", ROOT), reply("UROOT", "1800000001.000001"))
    rt.post.side_effect = [RuntimeError("Slack unavailable"), {"ok": True}]
    with pytest.raises(RuntimeError, match="Slack unavailable"):
        await run(rt)
    rt.backend.award_points.side_effect = [receipt("UROOT", replay=True)]
    result = await run(rt, _slack_event_id="EDUPLICATE")
    assert "Awarded 2 points to <@UROOT>" in result
    calls = rt.backend.award_points.await_args_list
    assert len(calls) == 2 and calls[0] == calls[1] and calls[0].kwargs["idempotency_key"]
    assert rt.post.call_args_list[0] == rt.post.call_args_list[1]
    assert rt.post.call_args.kwargs["client_msg_id"]
    rt.dm.assert_called_once()


@pytest.mark.asyncio
async def test_rejections_and_bad_receipts_report_individually(runtime):
    rt = runtime
    rt.slack.conversations_replies.return_value = page(reply("UROOT", ROOT), *[
        reply(user, f"1800000001.00000{i}") for i, user in enumerate(("UA", "UB", "UC"), 1)
    ])
    response = httpx.Response(400, request=httpx.Request("POST", "https://backend.invalid"),
                              json={"error": "Award exceeds the administrator's remaining weekly allowance"})
    rt.backend.award_points.side_effect = [receipt("UA"), httpx.HTTPStatusError("rejected", request=response.request,
                                           response=response), receipt("UWRONG")]
    result = await run(rt)
    assert "1 of 3" in result and "remaining weekly allowance" in result
    assert "⚠️ <@UC>" in result and "234" not in result
    assert [call.args[0] for call in rt.dm.call_args_list] == ["UA"]

CHAT = "00000000-0000-4000-8000-000000000001"
LINKED = "00000000-0000-4000-8000-000000000002"
ADMIN = "00000000-0000-4000-8000-000000000003"


def member_response(context, profile, name, alias=""):
    return httpx.Response(200, json={**context, "actor_profile_id": profile,
                                     "display_name": name, "actor_slack_user_id": alias})


@pytest.mark.asyncio
async def test_tag_from_chat_awards_mixed_thread_once_per_account(runtime, monkeypatch, tmp_path):
    monkeypatch.setattr(main.get_settings(), "SLACK_RECEIPTS_DB_PATH", str(tmp_path / "receipts.db"))
    rt = runtime
    rt.slack.conversations_replies.return_value = page(
        reply("UROOT", ROOT), reply("UBRIDGE", "1800000001.000001", bot_id="BBRIDGE"),
        reply("UBRIDGE", "1800000001.000002", bot_id="BBRIDGE"),
        reply("ULINKED", "1800000001.000003", app_id="ABRIDGE"),
        reply("ULINKED", "1800000001.000004"), reply("UNATIVE", "1800000001.000005"),
        reply("UBRIDGE", "1800000001.000006", bot_id="BBRIDGE"),
    )
    def resolve(context):
        if "purpose" not in context:
            return httpx.Response(200, json={**context, "version": 2, "posting_mode": "bot",
                "source_event_id": "ab" * 32, "user_id": "UADMIN", "actor_profile_id": ADMIN,
                "text": TEXT, "recipient_targets": [], "source_labels": []})
        assert context["purpose"] == "thread_award_recipient"
        if context["message_id"].endswith("6"):
            return member_response(context, ADMIN, "Admin")
        if context["bridge_user_id"] == "ULINKED":
            return member_response(context, LINKED, "Linked person", "ULINKED")
        return member_response(context, CHAT, "Chat <only>")
    rt.backend.resolve_chat_bridge_actor.side_effect = resolve
    monkeypatch.setattr(main, "_make_mlai_backend_client", lambda: rt.backend)

    def credit(actor, slack_id, amount, reason, *, idempotency_key, target_profile_id=None):
        assert actor == "UADMIN" and amount == 2
        if target_profile_id:
            assert slack_id is None
            alias = "ULINKED" if target_profile_id == LINKED else None
            return {**receipt(alias), "recipient": {"kind": "mlai_profile", "profile_id": target_profile_id,
                                                    "slack_user_id": alias}}
        return receipt(slack_id)
    rt.backend.award_points.side_effect = credit
    result = await run(rt, bot_id="BBRIDGE", user="UBRIDGE", text="untrusted transport text")
    assert "Chat &lt;only&gt;" in result and "Linked person" in result and "<@UNATIVE>" in result
    rt.post.reset_mock()
    assert await run(rt, bot_id="BBRIDGE", user="UBRIDGE", _slack_event_id="ETWO") is None
    calls = rt.backend.award_points.await_args_list
    assert len(calls) == 3
    assert {c.kwargs.get("target_profile_id") or c.args[1] for c in calls} == {CHAT, LINKED, "UNATIVE"}
    assert len({c.kwargs["idempotency_key"] for c in calls}) == 1
    assert {c.args[0] for c in rt.dm.call_args_list} == {"ULINKED", "UNATIVE"}
    rt.backend.get_user_by_slack_id.assert_awaited_once_with("UNATIVE")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["pending", "consent", "wrong_thread", "invalid_profile", "old_backend"])
async def test_unverified_chat_reply_stops_before_any_slack_or_chat_awards(runtime, failure):
    rt = runtime
    rt.slack.conversations_replies.return_value = page(
        reply("UROOT", ROOT), reply("UNATIVE", "1800000001.000001"),
        reply("UBRIDGE", "1800000002.000001", subtype="bot_message", bot_id="BBRIDGE"),
    )
    def resolve(context):
        if failure == "pending":
            return httpx.Response(409, json={"error": "bridge_delivery_pending"})
        if failure == "consent":
            return httpx.Response(403, json={"error": "bridge_actor_consent_required"})
        if failure == "old_backend":
            return httpx.Response(400, json={"error": "invalid_bridge_context"})
        if failure == "wrong_thread":
            context = {**context, "thread_ts": "1800000000.123456"}
        return member_response(context, CHAT if failure != "invalid_profile" else "bad", "Chat only")
    rt.backend.resolve_chat_bridge_actor.side_effect = resolve
    assert "No points were awarded on this attempt" in await run(rt)
    rt.backend.award_points.assert_not_awaited()


@pytest.mark.asyncio
async def test_reads_past_general_chat_history_limit(runtime):
    rt = runtime
    rt.slack.conversations_replies.side_effect = [
        page(reply("UROOT", ROOT), cursor="p1"),
        *(page(reply("UEARLY", f"1800000001.{i:06d}"), cursor=f"p{i+1}") for i in range(1, 11)),
        page(reply("ULAST", "1800000009.000001")),
    ]
    result = await run(rt)
    assert "2 commenters" in result and "<@UEARLY>" in result and "<@ULAST>" in result
    assert rt.slack.conversations_replies.call_count == 12


@pytest.mark.asyncio
async def test_thread_award_has_priority_over_open_volunteer_claim(runtime, monkeypatch):
    from roo import points_claims

    rt = runtime
    pending_claim = AsyncMock(return_value=True)
    monkeypatch.setattr(points_claims, "handle_thread_reply", pending_claim)
    rt.slack.conversations_replies.return_value = page(
        reply("UROOT", ROOT), reply("UOTHER", "1800000001.000001"),
    )
    assert "Awarded 2 points to <@UOTHER>" in await run(rt)
    pending_claim.assert_not_awaited()
