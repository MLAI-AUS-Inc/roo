"""Exercise rating gates, image handling and replies with synthetic uploads."""

from dataclasses import replace
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from PIL import Image
import pytest

from roo.community import intake, meme_images, memes
from roo.community.controls import Controls


NOW = 1797343329.0
ROOM = intake.Room(memes.TEAM, memes.CHANNEL, "random-and-memes", "UBOT")
ROOT = "1797343327.100100"
UPLOAD = {
    "id": "F123", "user": "U1", "mimetype": "image/png", "mode": "hosted",
    "url_private": "https://files.slack.com/files-pri/T123-F123/sample.png",
}
POST = dict(type="message", subtype="file_share", channel=ROOM.channel, channel_type="channel",
            user="U1", ts=ROOT, text="", files=[UPLOAD])
EVENT = dict(POST, _slack_team_id=ROOM.workspace, _slack_event_id="Ev1")
LINE = "The toaster just asked for a second reference."
NOTE = "this community gave hundreds of meme ratings to teach me what’s funny"
pytestmark = pytest.mark.asyncio


def vote(score, line=LINE):
    return SimpleNamespace(name="judge_meme", arguments={"score": score, "line": line})


def image_bytes():
    data = BytesIO()
    Image.new("RGB", (128, 64), "orange").save(data, format="PNG")
    return data.getvalue()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    settings = SimpleNamespace(
        ROO_SURFACE="public", ROO_ROOM_TEAM_ID=ROOM.workspace, ROO_ROOM_ALL_PUBLIC=True,
        ROO_ROOM_STATE_DIR=str(tmp_path), ROO_ROOM_CONTRIBUTIONS_ENABLED=True,
        ROO_COMMUNITY_PERSONALITY_ENABLED=True, SLACK_BOT_TOKEN="test", default_llm_provider="openai",
        ROO_MEME_MODE="ratings",
        ROO_API_KEY="test", MLAI_BACKEND_URL="https://backend.invalid",
    )
    client = MagicMock()
    client.conversations_history.return_value = {"ok": True, "messages": [POST]}
    monkeypatch.setattr("roo.slack_client.get_slack_client", lambda: client)
    verify = MagicMock(return_value=ROOM)
    monkeypatch.setattr(intake, "verify", verify)
    send = MagicMock(return_value={"ok": True, "ts": "1797343329.200100", "channel": ROOM.channel})
    monkeypatch.setattr("roo.slack_client.post_message", send)
    read = MagicMock(return_value=[b"fake"])
    monkeypatch.setattr(memes, "read_images", read)
    tools = AsyncMock(return_value=vote(4))

    async def run(event=EVENT):
        await memes.rate(settings, ROOM, event, tools=tools, clock=lambda: NOW)

    return SimpleNamespace(s=settings, run=run, client=client, verify=verify,
                           send=send, read=read, tools=tools, control=Controls(settings, ROOM.key))


async def test_file_only_and_duplicate_delivery(rig, capsys):
    import asyncio
    await asyncio.gather(rig.run(), rig.run(dict(EVENT, _slack_event_id="Ev2", subtype=None)))
    rig.tools.assert_awaited_once()
    rig.send.assert_called_once()
    sent = rig.send.call_args.kwargs
    assert (sent["channel"], sent["thread_ts"]) == (ROOM.channel, ROOT)
    assert sent["text"] == f"<@U1>  4/10  {LINE}\n\n{NOTE}"
    assert sent["mrkdwn"] is True and sent["parse"] == "none"
    assert rig.control.feedback("1797343329.200100", NOW)
    logs = capsys.readouterr().out
    assert "ROOM_HEALTH meme_score_4" in logs and "ROOM_HEALTH sent_meme" in logs
    assert LINE not in logs and "U1" not in logs and "F123" not in logs
    assert LINE not in rig.control.path.read_text()


async def test_one_model_call_receives_only_caption_and_rendered_pixels(rig):
    caption = "The sourdough has entered witness protection"
    rig.client.conversations_history.return_value = {"ok": True, "messages": [dict(POST, text=caption)]}
    await rig.run(dict(EVENT, text=caption))
    messages, tools = rig.tools.await_args.args
    assert rig.tools.await_args.kwargs["model"] == "gpt-6.3-astra"
    assert rig.tools.await_args.kwargs["max_retries"] == 0
    assert [t["function"]["name"] for t in tools] == ["judge_meme"]
    assert caption not in messages[0]["content"]
    assert memes._JURY_GUIDE in messages[0]["content"]
    assert NOTE not in messages[0]["content"]
    assert "No admin jokes" in messages[0]["content"]
    assert json.loads(messages[1]["content"][0]["text"]) == {"caption": caption}
    assert messages[1]["content"][1]["image_url"].startswith("data:image/jpeg;base64,")
    assert "files.slack.com" not in str(messages) and ROOM.channel not in str(messages)
    assert "<@U1>" not in str(messages)


async def test_verified_author_only_and_no_model_markup(rig):
    rig.tools.return_value = vote(6, "Research & development tried &lt;!channel&gt;.")
    await rig.run()
    posted = rig.send.call_args.kwargs["text"]
    assert posted.count("<@") == 1 and posted.startswith("<@U1>")
    assert "Research &amp; development tried &amp;lt;!channel&amp;gt;." in posted
    assert "earned" not in posted


@pytest.mark.parametrize("changes", [
    {"user": "UBOT"}, {"bot_id": "B1"}, {"subtype": "message_changed"}, {"app_id": "A1"},
    {"thread_ts": "1.2"}, {"edited": {"ts": "1.3"}}, {"type": "app_mention"},
    {"channel": "C2"}, {"_slack_team_id": "T2"}, {"is_ext_shared_channel": True},
    {"_slack_event_id": ""}, {"text": "<@UBOT> hello"}, {"text": "Roo shush"},
    {"files": []}, {"files": [dict(UPLOAD, mimetype="application/pdf")]},
    {"user": "U2> <@U9"}, {"user": "<!channel>"},
    {"text": "No jokes"}, {"text": "Admin approvals"}, {"ts": "1.0"},
])
async def test_rejects_before_download(rig, changes):
    await rig.run(dict(EVENT, **changes))
    rig.read.assert_not_called()
    rig.tools.assert_not_awaited()
    rig.send.assert_not_called()


async def test_verified_room_binding_and_mutes(rig):
    for room in (replace(ROOM, name="other"), replace(ROOM, workspace="T1"), replace(ROOM, channel="C2")):
        assert not memes.candidate(rig.s, room, EVENT)
    rig.s.ROO_SURFACE = "admin"
    await rig.run()
    rig.s.ROO_SURFACE = "public"
    rig.control.apply("tags", ROOT, False, True, NOW)
    await rig.run()
    rig.tools.assert_not_awaited()


@pytest.mark.parametrize("changes", [
    {"text": "new caption"}, {"edited": {"ts": "1.3"}}, {"user": "U2"},
    {"files": [dict(UPLOAD, id="F2")]}, {"files": [dict(UPLOAD, user="U2")]},
    {"files": [dict(UPLOAD, is_external=True)]}, {"files": []},
])
async def test_edit_or_disappearance_during_inference(rig, changes):
    rig.client.conversations_history.side_effect = [
        {"ok": True, "messages": [POST]}, {"ok": True, "messages": [dict(POST, **changes)]},
    ]
    await rig.run()
    rig.tools.assert_awaited_once()
    rig.send.assert_not_called()


@pytest.mark.parametrize("result", [
    vote(0, ""), vote(11), vote(True), vote(9.2), vote(9, "Admin review pending"),
    vote(8, "<@U2> won"), vote(10, "I awarded 5 points"), vote(8, "My rating is 10/10"),
    vote(6, "I will notify the printer"), vote(9, "First\nSecond"), vote(9, "x" * 141),
    SimpleNamespace(name="award_points", arguments={"score": 10, "line": LINE}),
    SimpleNamespace(name="judge_meme", arguments={"score": 10, "line": LINE, "recipient": "U2"}),
])
async def test_skip_unsafe_output_or_forged_action(rig, result):
    rig.tools.return_value = result
    await rig.run()
    rig.send.assert_not_called()


async def test_withdrawn_access_and_timeout(rig):
    rig.verify.side_effect = [ROOM, None]
    await rig.run()
    rig.send.assert_not_called()
    rig.verify.side_effect = None
    other = dict(EVENT, ts="1797343328.200000")
    rig.client.conversations_history.return_value = {"ok": True, "messages": [other]}
    rig.tools.side_effect = TimeoutError()
    await rig.run(other)
    assert rig.tools.await_count == 2
    rig.send.assert_not_called()


async def test_file_origin_size_and_animated_gif():
    png = image_bytes()
    item = dict(UPLOAD, size=len(png))
    with patch("httpx.Client.stream") as stream:
        for url in ("https://files.slack.com.example.org/files-pri/T123-F123/a",
                    "http://files.slack.com/files-pri/T123-F123/a",
                    "https://files.slack.com/files-pri/T123-F456/a"):
            with pytest.raises(ValueError):
                meme_images.read_images("test", [dict(item, url_private=url)])
        stream.assert_not_called()
        stream.return_value.__enter__.return_value = httpx.Response(
            200, request=httpx.Request("GET", item["url_private"]), content=png
        )
        frames = meme_images.read_images("test", [item])
        assert len(frames) == 1 and frames[0].startswith(b"\xff\xd8")
        with pytest.raises(ValueError):
            meme_images.read_images("test", [dict(item, size=len(png) + 1)])
    gif = BytesIO()
    pictures = [Image.new("RGB", (32, 32), colour) for colour in ("red", "green", "blue")]
    pictures[0].save(gif, format="GIF", save_all=True, append_images=pictures[1:])
    frames = meme_images.frames(gif.getvalue(), "image/gif")
    assert len(set(frames)) == 3


@pytest.mark.parametrize("score,mode,expected", [
    (1, "rewards", 0), (5, "rewards", 0), (10, "ratings", 0),
    (6, "rewards", 1), (7, "rewards", 2), (8, "rewards", 3),
    (9, "rewards", 4), (10, "rewards", 10),
])
async def test_threshold_and_ledger_confirmation(rig, score, mode, expected):
    rig.s.ROO_MEME_MODE = mode
    rig.tools.return_value = vote(score)
    receipt = {"success": True, "points_awarded": expected, "ledger_id": 11}
    with patch("roo.clients.mlai_backend.MLAIBackendClient.system_award_points") as award:
        award.return_value = receipt
        await rig.run()
        assert award.await_count == int(expected > 0)
        assert rig.client.chat_update.call_count == int(expected > 0)
        assert rig.send.call_args.kwargs["text"] == f"<@U1>  {score}/10  {LINE}\n\n{NOTE}"
        if expected:
            fields = award.await_args.kwargs
            assert fields["target_slack_id"] == POST["user"] and fields["admin_slack_id"] == ROOM.bot
            assert fields["idempotency_key"].startswith("meme:") and fields["points"] == expected
            update = rig.client.chat_update.call_args.kwargs
            unit = "point" if expected == 1 else "points"
            assert update["text"] == (
                f"<@U1>  {score}/10  {LINE}\n"
                f"🏆 You earned {expected} Roo {unit} for a funny meme!\n\n{NOTE}"
            )
            assert update["mrkdwn"] is True and update["parse"] == "none"
            assert update["ts"] == "1797343329.200100"


async def test_reward_timeout_reuses_key_and_missing_receipt_never_announced(rig):
    rig.s.ROO_MEME_MODE = "rewards"
    rig.tools.return_value = vote(10)
    with patch("roo.clients.mlai_backend.MLAIBackendClient.system_award_points") as award:
        award.side_effect = [TimeoutError(), {"success": True, "points_awarded": 10}]
        await rig.run()
        assert award.await_count == 2 and award.await_args_list[0] == award.await_args_list[1]
        rig.client.chat_update.assert_not_called()
        assert rig.send.call_args.kwargs["text"] == f"<@U1>  10/10  {LINE}\n\n{NOTE}"


async def test_rating_must_be_delivered_before_award(rig):
    rig.s.ROO_MEME_MODE = "rewards"
    rig.tools.return_value = vote(10)
    rig.send.return_value = {"ok": False}
    with patch("roo.clients.mlai_backend.MLAIBackendClient.system_award_points") as award:
        await rig.run()
        award.assert_not_awaited()


async def test_repeat_posts_and_images_are_deduplicated_but_distinct_memes_can_win(rig):
    import asyncio

    scene = SimpleNamespace(event_id=ROOM.original(ROOT), author="U1")
    attempts = await asyncio.gather(*(
        asyncio.to_thread(rig.control.reserve_meme_reward, scene, [str(i)], NOW) for i in range(6)
    ))
    winner, = [i for i, key in enumerate(attempts) if key]
    control = Controls(rig.s, ROOM.key)
    scene.event_id = ROOM.original("1797343328.000001")
    assert control.reserve_meme_reward(scene, ["fresh"], NOW + 1)
    scene.author = "U2"
    scene.event_id = ROOM.original("1797343329.000001")
    assert not control.reserve_meme_reward(scene, [str(winner)], NOW + 2)
