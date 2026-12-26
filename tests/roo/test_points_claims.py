import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from roo import points_claims
from roo.points_claims import ClaimReading

CATALOGUE = {
    "version": "test",
    "quick_actions": ["event.crew", "event.setup", "event.door", "event.pack"],
    "duration_options": [
        {"value": value, "label": label} for value, label in [
            ("30", "30 min"), ("60", "1 hr"), ("90", "1 hr 30 min"),
            ("120", "2 hr"), ("180", "3 hours"), ("240", "4 hours"), ("other", "Other"),
        ]
    ],
    "groups": [
        {"id": "events", "actions": [
            {"id": "event.crew", "label": "Helped at an event (general crew)"},
            {"id": "event.setup", "label": "Set up the venue"},
            {"id": "event.door", "label": "Staffed the door"},
            {"id": "event.pack", "label": "Packed down"},
            {"id": "event.judge", "label": "Judged entries"},
        ]},
        {"id": "content", "actions": [{"id": "content.photo", "label": "Photographed an event"}]},
        {"id": "unlisted", "actions": [{"id": "other", "label": "Something else"}]},
    ],
}


@pytest.fixture
def env(tmp_path):
    points_claims._catalogue_cache.update(value=None, at=0.0)
    points_claims.get_store.cache_clear()
    settings = SimpleNamespace(
        ROO_POINTS_CLAIMS_ENABLED=True, ROO_POINTS_CLAIM_MODEL="", ROUTER_MODEL="router",
        ROO_POINTS_CLAIM_TIMEOUT_SECONDS=4.0, ROO_MANUAL_TIME_SLACK_WORKSPACE_ID="TTEST",
        ROO_MANUAL_TIME_SLACK_REVIEW_CHANNEL_ID="GREVIEW", ROO_SURFACE="public", ROO_API_KEY="key",
        SLACK_SIGNING_SECRET="secret", SLACK_RECEIPTS_DB_PATH=str(tmp_path / "receipts.sqlite3"),
    )
    calls = []
    posts = []

    async def backend(_settings, operation="", **data):
        calls.append((operation, data))
        if operation == "":
            return CATALOGUE
        if operation == "request":
            return {"id": 41 + len([c for c in calls if c[0] == "request"]), "status": "pending",
                    "roo": points_claims.roo_text(data["volunteer_minutes"])}
        if operation == "withdraw":
            return {"id": data["request_id"], "status": "cancelled"}
        if operation == "check-admin":
            return {"ok": True}
        raise AssertionError(operation)

    def post(channel, thread_ts, prompt_ts, text, blocks):
        posts.append({"channel": channel, "thread_ts": thread_ts, "prompt_ts": prompt_ts, "text": text, "blocks": blocks})
        return prompt_ts or f"9.{len(posts)}"

    with patch.object(points_claims.manual_time, "backend", side_effect=backend), \
            patch.object(points_claims, "_post_or_update", side_effect=post):
        yield SimpleNamespace(settings=settings, calls=calls, posts=posts)


def reading(**values):
    return ClaimReading(**{"kind": "volunteer_time", **values})


def buttons(blocks, block_id):
    block = next((b for b in blocks if b.get("block_id") == block_id), None)
    return [] if block is None else block["elements"]


def tap(env, post, block_id, label, user="UMEMBER"):
    button = next(b for b in buttons(post["blocks"], block_id) if b["text"]["text"] == label)
    return points_claims.handle_action(env.settings, {
        "type": "block_actions", "team": {"id": "TTEST"}, "user": {"id": user}, "actions": [button],
    })


async def start(env, text, read):
    with patch.object(points_claims, "read_claim", AsyncMock(return_value=read)):
        return await points_claims.start_claim(
            env.settings, text=text, user_id="UMEMBER", channel_id="CGEN", thread_ts="1.1",
        )


def requests(env):
    return [data for op, data in env.calls if op == "request"]


@pytest.mark.asyncio
async def test_clear_message_is_filed_in_the_first_reply(env):
    result = await start(env, "<@UROO> I staffed the door at Codex Dev Day for 90 minutes",
                         reading(event="Codex Dev Day", action_ids=["event.door"], minutes=90,
                                 activity_quote="staffed the door", time_quote="90 minutes"))
    assert result["suppress_post"] is True
    [sent] = requests(env)
    assert sent["action_ids"] == ["event.door"] and sent["volunteer_minutes"] == 90
    assert sent["event"] == "Codex Dev Day" and sent["source"] == "mention" and sent["actor"] == "UMEMBER"
    [post] = env.posts
    assert "*9 Roo*" in post["text"] and "Staffed the door at Codex Dev Day, 1 hr 30 min" in post["text"]
    assert not any(b["type"] == "actions" for b in post["blocks"])


@pytest.mark.asyncio
async def test_event_without_role_asks_both_with_crew_first_then_files_after_two_taps(env):
    await start(env, "points for helping at the Codex event", reading(event="Codex event"))
    assert requests(env) == []
    first = env.posts[-1]
    assert first["text"].startswith("Thanks! Codex event, got it. What did you do there, and for how long?")
    labels = [b["text"]["text"] for b in buttons(first["blocks"], "points_claim_activity")]
    assert labels[0] == "Helped at an event (general crew)" and labels[-1] == "Something else"
    assert len({b["action_id"] for b in buttons(first["blocks"], "points_claim_activity")}) == len(labels)
    assert await tap(env, first, "points_claim_activity", "Staffed the door") == {}
    second = env.posts[-1]
    assert second["prompt_ts"] == "9.1"  # The same message is updated in place.
    assert buttons(second["blocks"], "points_claim_activity") == []
    assert await tap(env, second, "points_claim_time", "3 hours") == {}
    [sent] = requests(env)
    assert (sent["action_ids"], sent["volunteer_minutes"]) == (["event.door"], 180)
    assert "*18 Roo*" in env.posts[-1]["text"]


@pytest.mark.asyncio
async def test_only_the_missing_time_is_asked(env):
    await start(env, "I judged the hackathon", reading(action_ids=["event.judge"], activity_quote="judged"))
    post = env.posts[-1]
    assert "Judged entries. How long were you on it?" in post["text"]
    assert buttons(post["blocks"], "points_claim_activity") == []
    assert [b["text"]["text"] for b in buttons(post["blocks"], "points_claim_time")][-1] == "Other"


@pytest.mark.asyncio
async def test_model_failure_still_asks_with_default_choices(env):
    await start(env, "points please", None)
    post = env.posts[-1]
    assert post["text"].startswith("Thanks! What did you do, and for how long?")
    assert len(buttons(post["blocks"], "points_claim_activity")) == 5


@pytest.mark.asyncio
async def test_refunds_and_non_volunteering_return_to_the_older_request_flow(env):
    for kind in ("refund_or_correction", "not_volunteering"):
        assert await start(env, "refund my coworking overcharge", ClaimReading(kind=kind)) is None
    assert env.posts == [] and requests(env) == []


@pytest.mark.asyncio
async def test_someone_else_cannot_answer_and_old_buttons_stop_working(env):
    await start(env, "points for the Codex event", reading(event="Codex event"))
    post = env.posts[-1]
    denied = await tap(env, post, "points_claim_activity", "Packed down", user="UOTHER")
    assert denied["response_type"] == "ephemeral"
    await tap(env, post, "points_claim_activity", "Packed down")
    await tap(env, env.posts[-1], "points_claim_time", "1 hr")
    late = await tap(env, post, "points_claim_time", "2 hr")
    assert late["response_type"] == "ephemeral" and len(requests(env)) == 1


def reply(env, text, ts, user="UMEMBER"):
    return points_claims.handle_thread_reply(
        env.settings, {"channel": "CGEN", "thread_ts": "1.1", "ts": ts, "user": user, "text": text}, team_id="TTEST",
    )


@pytest.mark.asyncio
async def test_other_time_takes_a_typed_duration_without_the_model(env):
    await start(env, "I staffed the door", reading(action_ids=["event.door"], activity_quote="staffed the door"))
    await tap(env, env.posts[-1], "points_claim_time", "Other")
    assert "Reply here with @Roo and the time" in env.posts[-1]["text"]
    read = AsyncMock()
    with patch.object(points_claims, "read_claim", read):
        assert await reply(env, "<@UROO> 2h 30m", "2.1") is True
        assert await reply(env, "<@UROO> 2h 30m", "2.1") is True  # Mention and message copies.
    read.assert_not_awaited()
    [sent] = requests(env)
    assert sent["volunteer_minutes"] == 150


@pytest.mark.asyncio
async def test_something_else_takes_a_description(env):
    await start(env, "points for the Codex event, 1 hour",
                reading(event="Codex event", minutes=60, time_quote="1 hour"))
    await tap(env, env.posts[-1], "points_claim_activity", "Something else")
    assert await reply(env, "<@UROO> fixed the projector", "2.2") is True
    [sent] = requests(env)
    assert (sent["action_ids"], sent["note"], sent["volunteer_minutes"]) == (["other"], "fixed the projector", 60)


@pytest.mark.asyncio
async def test_correction_after_filing_withdraws_and_refiles(env):
    await start(env, "door at Codex for 90 minutes", reading(event="Codex", action_ids=["event.door"], minutes=90,
                                                 activity_quote="door", time_quote="90 minutes"))
    with patch.object(points_claims, "read_claim",
                      AsyncMock(return_value=reading(event="Codex", action_ids=["event.door"], minutes=120,
                                                     time_quote="2 hours"))):
        assert await reply(env, "<@UROO> actually it was 2 hours", "3.1") is True
    assert [op for op, _ in env.calls if op in {"request", "withdraw"}] == ["request", "withdraw", "request"]
    assert requests(env)[-1]["volunteer_minutes"] == 120
    assert requests(env)[0]["submission_key"] != requests(env)[1]["submission_key"]
    assert env.posts[-1]["text"].startswith("Updated!")


@pytest.mark.asyncio
async def test_unrelated_reply_after_filing_goes_to_normal_routing(env):
    await start(env, "door at Codex for 90 minutes", reading(event="Codex", action_ids=["event.door"], minutes=90,
                                                 activity_quote="door", time_quote="90 minutes"))
    with patch.object(points_claims, "read_claim",
                      AsyncMock(return_value=reading(event="Codex", action_ids=["event.door"], minutes=90))):
        assert await reply(env, "<@UROO> thanks!", "3.2") is False
    assert await reply(env, "<@UROO> 2 hours", "3.3", user="UOTHER") is False


@pytest.mark.asyncio
async def test_cancel_withdraws_a_filed_request(env):
    await start(env, "door at Codex for 90 minutes", reading(event="Codex", action_ids=["event.door"], minutes=90,
                                                 activity_quote="door", time_quote="90 minutes"))
    assert await reply(env, "<@UROO> cancel that", "4.1") is True
    assert env.calls[-1] == ("withdraw", {"actor": "UMEMBER", "request_id": 42})
    assert env.posts[-1]["text"].startswith("No worries")


@pytest.mark.asyncio
async def test_backend_refusal_is_shown_and_can_be_retried(env):
    async def refuse(_settings, operation="", **data):
        if operation == "":
            return CATALOGUE
        if operation == "check-admin":
            return {"ok": True}
        raise httpx.HTTPStatusError("x", request=httpx.Request("POST", "http://b"),
                                    response=httpx.Response(400, json={"error": "That activity is unavailable."}))

    with patch.object(points_claims.manual_time, "backend", side_effect=refuse):
        await start(env, "door for 90 minutes", reading(action_ids=["event.door"], minutes=90,
                                                         activity_quote="door", time_quote="90 minutes"))
    assert env.posts[-1]["text"] == "I couldn't send that: That activity is unavailable."


@pytest.mark.asyncio
async def test_members_without_a_linked_account_use_the_older_request_flow(env):
    # Live, 8 Dec: "requesting 12 points for volunteering at hackathon for kindness" was refused.
    async def unlinked(_settings, operation="", **data):
        env.calls.append((operation, data))
        if operation == "":
            return CATALOGUE
        if operation == "check-admin":
            raise httpx.HTTPStatusError("x", request=httpx.Request("POST", "http://b"), response=httpx.Response(
                403, json={"error": "Link an active MLAI account to Slack first."}))
        raise AssertionError(operation)

    with patch.object(points_claims.manual_time, "backend", side_effect=unlinked):
        assert await start(env, "requesting 12 points for volunteering at hackathon for kindness",
                           reading(event="hackathon for kindness")) is None
    assert env.posts == [] and requests(env) == []


def test_a_points_number_is_not_a_time():
    text = "requesting 12 points for judging at the hackathon"
    state = points_claims.merge({}, reading(action_ids=["event.judge"], activity_quote="judging", minutes=12,
                                            time_quote="12 points"), CATALOGUE, text=text)
    assert state == {"action_ids": ["event.judge"]}


def test_merge_keeps_only_catalogue_values():
    state = points_claims.merge({}, reading(
        action_ids=["event.door", "made.up"], likely_action_ids=["other", "event.pack"], minutes=5000, event=" Codex  Day ",
    ), CATALOGUE)
    assert state == {"action_ids": ["event.door"], "event": "Codex Day", "likely": ["event.pack"]}
    assert points_claims.merge({}, reading(action_ids=["other"]), CATALOGUE) == {}


@pytest.mark.parametrize("text, minutes", [
    ("3h", 180), ("1.5 hours", 90), ("2h 30m", 150), ("45 min", 45), ("2 hrs", 120), ("tomorrow", None), ("0h", None),
])
def test_parse_duration(text, minutes):
    assert points_claims.parse_duration(text) == minutes


def test_button_ids_match_the_chat_allowlists():
    import re

    from roo import chat_actions  # noqa: F401  (the allowlist lives inline in handle_chat_action)

    source = open(chat_actions.__file__).read()
    assert r"points_claim_(?:activity|time)_\d" in source
    for action_id in ("points_claim_activity_4", "points_claim_time_6"):
        assert points_claims.ACTION_ID_PATTERN.fullmatch(action_id)
    assert not points_claims.ACTION_ID_PATTERN.fullmatch("points_claim_activity_10")
    assert re.fullmatch(points_claims.ACTION_ID_PATTERN, "points_claim_time_0")


def test_disabled_without_the_switch():
    settings = SimpleNamespace(ROO_POINTS_CLAIMS_ENABLED=False)
    assert points_claims.claims_enabled(settings) is False
    assert json.loads(points_claims._button("a", "b", 1, "c")["value"]) == {"c": 1, "v": "c"}


@pytest.mark.asyncio
async def test_read_claim_uses_one_bounded_structured_call(env):
    import asyncio

    client = SimpleNamespace(responses_parse=AsyncMock(return_value=reading(event="Codex")))
    with patch("roo.llm.get_llm_client", return_value=client):
        result = await points_claims.read_claim(env.settings, "points for Codex", CATALOGUE)
    assert result.event == "Codex"
    messages, schema = client.responses_parse.await_args.args
    kwargs = client.responses_parse.await_args.kwargs
    assert schema is ClaimReading and kwargs["model"] == "router" and kwargs["max_retries"] == 0
    assert "event.crew: Helped at an event (general crew)" in messages[0]["content"]

    async def slow(*_args, **_kwargs):
        await asyncio.sleep(1)

    env.settings.ROO_POINTS_CLAIM_TIMEOUT_SECONDS = 0.01
    with patch("roo.llm.get_llm_client", return_value=SimpleNamespace(responses_parse=slow)):
        assert await points_claims.read_claim(env.settings, "points", CATALOGUE) is None


@pytest.mark.asyncio
async def test_guessed_activity_and_time_are_asked_not_filed(env):
    # Live pilot, 7 Dec: "helping out at an event" was filed as venue setup, 4 hours.
    await start(env, "<@UROO> points for helping out at an event", reading(
        action_ids=["event.setup"], minutes=240, activity_quote="helping out at an event", time_quote="4 hours",
    ))
    assert requests(env) == []
    assert env.posts[-1]["text"].startswith("Thanks! What did you do, and for how long?")


def test_merge_drops_values_the_member_did_not_say():
    text = "i did the door at codex"
    said = points_claims.merge({}, reading(action_ids=["event.door"], minutes=90, activity_quote="did the door",
                                           time_quote="90 minutes"), CATALOGUE, text=text)
    assert said == {"action_ids": ["event.door"]}
    assert points_claims.merge({}, reading(action_ids=["event.crew"], activity_quote="helped out"), CATALOGUE,
                               text="i helped out") == {}


async def filed(env):
    await start(env, "door at Codex for 90 minutes", reading(
        event="Codex", action_ids=["event.door"], minutes=90, activity_quote="door", time_quote="90 minutes"))
    assert "approve it with a ✅" in env.posts[-1]["text"]
    return env.posts[-1]


def tick(env, ts, user="UADMIN"):
    return points_claims.approve_reaction(env.settings, {
        "user": user, "reaction": "white_check_mark", "item": {"type": "message", "channel": "CGEN", "ts": ts},
    })


@pytest.mark.asyncio
async def test_points_admin_tick_on_the_done_message_approves_and_says_who(env):
    await filed(env)
    sent = []

    async def backend(_settings, operation="", **data):
        env.calls.append((operation, data))
        return {"id": data["request_id"], "status": "approved", "roo": "9"}

    slack = SimpleNamespace(chat_postMessage=lambda **kwargs: sent.append(kwargs) or {"ts": "5.1"})
    with patch.object(points_claims.manual_time, "backend", side_effect=backend), \
            patch("roo.slack_client.get_slack_client", return_value=slack):
        assert await tick(env, "9.1") is True
        assert await tick(env, "9.1") is True  # A second tick does nothing more.
    assert env.calls[-1] == ("approve", {"actor": "UADMIN", "request_id": 42, "claim_message": True})
    assert [c for c, _ in env.calls].count("approve") == 1
    [message] = sent
    assert message["thread_ts"] == "1.1"
    assert message["text"].startswith("Approved by <@UADMIN> ✅ *9 Roo* is in your balance, <@UMEMBER>.")


@pytest.mark.asyncio
async def test_tick_from_a_non_admin_or_on_another_message_stays_quiet(env):
    await filed(env)

    async def refuse(_settings, operation="", **data):
        raise httpx.HTTPStatusError("x", request=httpx.Request("POST", "http://b"), response=httpx.Response(403))

    slack = SimpleNamespace(chat_postMessage=AsyncMock())
    with patch.object(points_claims.manual_time, "backend", side_effect=refuse), \
            patch("roo.slack_client.get_slack_client", return_value=slack):
        assert await tick(env, "9.1", user="UMEMBER") is True
        assert await tick(env, "7.7") is False
    slack.chat_postMessage.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider, router_model, claim_model, expected_model",
    [
        ("openai", "gpt-router", "", "gpt-router"),
        ("gemini", "gemini-2.5-flash", "", "gpt-6.2-sol"),
        ("gemini", "gemini-2.5-flash", "gpt-custom", "gpt-custom"),
    ],
)
async def test_claim_reader_keeps_an_openai_model(provider, router_model, claim_model, expected_model):
    settings = SimpleNamespace(
        ROUTER_PROVIDER=provider, ROUTER_MODEL=router_model, ROO_POINTS_CLAIM_MODEL=claim_model,
    )
    parse = AsyncMock(return_value=reading())
    with patch("roo.llm.get_llm_client", return_value=SimpleNamespace(responses_parse=parse)) as factory:
        assert await points_claims.read_claim(settings, "I staffed the door", CATALOGUE) is not None

    factory.assert_called_once_with("openai")
    assert parse.await_args.kwargs["model"] == expected_model
