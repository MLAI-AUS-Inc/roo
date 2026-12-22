"""Offline event-photo claims, queued ledger delivery, and signed Slack routing."""

import asyncio
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from roo import event_photos as photos
from roo import link_love, main
from roo.config import Settings, get_settings

TEAM, CHANNEL = "TMLAI", "CSOCIALS"
ROOT_TS = "1796000000.000001"
REVIEW_TS = "1796000005.000001"
CAPTION = "A few photos from last night’s MLAI meetup!"
URL = "https://www.instagram.com/p/abc123/?igsh=abc"


def settings_for(tmp_path, **kwargs):
    return Settings(
        _env_file=None,
        **{
            "SLACK_BOT_TOKEN": "test",
            "SLACK_SIGNING_SECRET": "test",
            "OPENAI_API_KEY": "test",
            "START_HERE_INTRO_ENABLED": False,
            "BOOST_LINK_LOVE_ENABLED": False,
            "EVENT_PHOTO_SLACK_TEAM_ID": TEAM,
            "EVENT_PHOTO_SLACK_CHANNEL_ID": CHANNEL,
            "MLAI_BACKEND_URL": "http://127.0.0.1:8001",
            "ROO_API_KEY": "test",
            "SLACK_RECEIPTS_DB_PATH": str(tmp_path / "receipts.db"),
            "EVENT_PHOTO_DATA_DIR": str(tmp_path / "photos"),
            **kwargs,
        },
    )


@pytest.fixture
def flow(tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "PREVIEW_GRACE_SECONDS", 0)
    settings = settings_for(tmp_path)
    root = {"type": "message", "channel": CHANNEL, "user": "UAUTHOR", "ts": ROOT_TS, "text": URL}
    posted = Mock(
        side_effect=lambda *args, **kwargs: {
            "ok": True,
            "channel": CHANNEL,
            "ts": REVIEW_TS if kwargs.get("thread_ts") == ROOT_TS else "1796000005.000002",
        }
    )
    monkeypatch.setattr(photos.slack_client, "get_message", lambda *args, **kw: root)
    monkeypatch.setattr(photos.slack_client, "post_message", posted)
    monkeypatch.setattr(
        link_love,
        "classify_link_love_reply",
        AsyncMock(
            side_effect=lambda *, root_text, reply_text: SimpleNamespace(
                engaged=reply_text == "Liked"
            )
        ),
    )
    classifier = AsyncMock(side_effect=lambda caption, ts: (
        "promotion" if "Please boost" in caption else
        "mlai_recap" if "MLAI" in caption else "unclear"
    ))
    monkeypatch.setattr(photos.boost_intent, "classify", classifier)
    rewards = photos.rewards_for(settings)

    def reply(user, text, ts="1796000010.000002"):
        return photos.handle_message(
            {**root, "user": user, "thread_ts": root["ts"], "ts": ts, "text": text}, settings, TEAM
        )

    backend = SimpleNamespace(
        get_admin_details=AsyncMock(
            side_effect=lambda actor, **kwargs: {
                "slack_user_id": actor,
                "is_active": actor != "UINACTIVE",
                "role": "partner"
                if actor == "UPARTNER"
                else "committee"
                if actor in {"UADMIN", "UINACTIVE"}
                else "member",
            }
        )
    )

    def request():
        root["text"] = f"{CAPTION} {URL}"
        return photos.handle_message(root, settings, TEAM)

    def approve(actor="UADMIN", review_ts=REVIEW_TS, reaction="white_check_mark"):
        return photos.handle_approval(
            {
                "type": "reaction_added",
                "user": actor,
                "reaction": reaction,
                "item": {"type": "message", "channel": CHANNEL, "ts": review_ts},
            },
            settings,
            TEAM,
            client=backend,
        )

    return SimpleNamespace(
        root=root,
        settings=settings,
        rewards=rewards,
        reply=reply,
        posted=posted,
        request=request,
        approve=approve,
        classifier=classifier,
        backend=backend,
    )


@pytest.mark.parametrize(
    ("url", "post"),
    [
        (
            "<https://linkedin.com/posts/jane_big-day-activity-123-ABC?utm_id=1|Photos>",
            "linkedin:123",
        ),
        ("https://www.linkedin.com/feed/update/urn:li:activity:123/", "linkedin:123"),
        (URL, "instagram:abc123"),
        ("https://www.instagram.com/jane/p/abc123", "instagram:abc123"),
        ("https://x.com/jane/status/123/photo/1", "x:123"),
        ("https://twitter.com/i/web/status/123?s=20", "x:123"),
        ("https://threads.net/@jane/post/abc", "threads:abc"),
        ("https://www.threads.com/@jane/post/abc", "threads:abc"),
        ("https://m.facebook.com/photo/?fbid=123&amp;type=3", "facebook:123"),
        ("https://www.facebook.com/jane/posts/123", "facebook:123"),
        ("https://bsky.app/profile/jane.bsky.social/post/abc123", "bsky:jane.bsky.social:abc123"),
        ("https://www.tiktok.com/@jane/photo/123", "tiktok:123"),
        ("https://example.com/photo.jpg", None),
        ("https://instagram.com.example.org/p/abc", None),
        ("https://jane@instagram.com/p/abc", None),
        ("https://linkedin.com/in/jane", None),
        ("<https://example.com|https://instagram.com/p/abc>", None),
        ("https://instagram.com/p/abc https://instagram.com/p/def", None),
    ],
)
@pytest.mark.asyncio
async def test_single_direct_social_post(url, post):
    assert await photos._photo_id(url) == post


@pytest.mark.parametrize(
    "caption", ["Photos from an MLAI event", "Recap from MLAI Health Hack 2026", "from MLAI"]
)
def test_plain_language_claim(caption):
    assert photos.is_recap_caption(f"{caption} {URL}")


RECAP = (
    "Hi team, new update, if you post a post-event recap for an MLAI event in this channel "
    "it doesn’t cost points, and in fact you’ll get some more points instead. "
    "Hacks of Kindness event yesterday went awesome, thanks to everybody that attended and hacked!"
)
SHORT_URL = "https://lnkd.in/p/example-code"
LONG_URL = "https://www.linkedin.com/posts/member_community-update-1234567890123456789-Ab1c/"


@pytest.fixture
def linkedin_redirect(monkeypatch):
    client_class = httpx.AsyncClient

    def install(status, target):
        def respond(request):
            assert request.method == "HEAD"
            assert str(request.url) == SHORT_URL
            return httpx.Response(status, headers={"Location": target})

        transport = httpx.MockTransport(respond)
        monkeypatch.setattr(
            photos.httpx, "AsyncClient", lambda **kwargs: client_class(transport=transport, **kwargs)
        )

    return install


@pytest.mark.asyncio
async def test_hacks_of_kindness_short_link_uses_one_reviewed_linkedin_identity(
    flow, monkeypatch, linkedin_redirect
):
    linkedin_redirect(301, LONG_URL + "?utm_source=share")
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    paid = AsyncMock()
    monkeypatch.setattr(main, "handle_boost_root_post", paid)
    flow.root["text"] = f"{RECAP} <{SHORT_URL}|lnkd.in/p/example-code>"
    await main._handle_shared_boost_message(flow.root, flow.settings, TEAM)
    flow.posted.assert_called_once_with(channel=CHANNEL, text=photos.REVIEW_PROMPT, thread_ts=ROOT_TS)
    paid.assert_not_awaited()
    assert not flow.rewards.awards.claim_due_awards(limit=10, owner="before")
    await flow.reply("UOTHER", "liked")
    await flow.approve()
    awards = flow.rewards.awards.claim_due_awards(limit=10, owner="after")
    assert {row["slack_user_id"] for row in awards} == {"UAUTHOR", "UOTHER"}
    duplicate = {**flow.root, "ts": "1796000040.000001", "text": f"{RECAP} {LONG_URL}"}
    await main._handle_shared_boost_message(duplicate, flow.settings, TEAM)
    flow.posted.assert_called_once()
    paid.assert_not_awaited()
    assert await photos._photo_id(f"{LONG_URL} {SHORT_URL}") == "linkedin:1234567890123456789"


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["https://example.com/post", "https://linkedin.com/in/member"])
async def test_unrecognised_recap_destination_never_falls_through_to_paid_boost(
    flow, monkeypatch, linkedin_redirect, target
):
    linkedin_redirect(302, target)
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    paid = AsyncMock()
    monkeypatch.setattr(main, "handle_boost_root_post", paid)
    for url in (SHORT_URL, target, f"{URL} https://x.com/example/status/123"):
        flow.root["text"] = f"{RECAP} {url}"
        await main._handle_shared_boost_message(flow.root, flow.settings, TEAM)
    paid.assert_not_awaited()
    flow.posted.assert_not_called()


@pytest.mark.asyncio
async def test_linkedin_short_link_outage_retries_without_admitting_a_paid_post(
    flow, monkeypatch, linkedin_redirect
):
    linkedin_redirect(503, "")
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    paid = AsyncMock()
    monkeypatch.setattr(main, "handle_boost_root_post", paid)
    flow.root["text"] = f"{RECAP} {SHORT_URL}"
    with pytest.raises(httpx.HTTPStatusError):
        await main._handle_shared_boost_message(flow.root, flow.settings, TEAM)
    paid.assert_not_awaited()
    flow.posted.assert_not_called()


@pytest.mark.asyncio
async def test_admin_approval_releases_early_engagement_and_survives_restart(flow):
    await photos.handle_message({**flow.root, "ts": "1795900000.000001"}, flow.settings, TEAM)
    flow.posted.assert_not_called()
    await flow.request()
    flow.posted.assert_called_once_with(
        channel=CHANNEL, text=photos.REVIEW_PROMPT, thread_ts=ROOT_TS
    )
    await flow.reply("UEARLY", "Liked")
    await flow.reply("UAUTHOR", "Liked")
    await flow.approve(review_ts=ROOT_TS)
    await flow.approve(reaction="thumbsup")
    flow.backend.get_admin_details.assert_not_awaited()
    for actor in ("UOTHER", "UPARTNER", "UINACTIVE"):
        await flow.approve(actor)
    assert not flow.rewards.awards.claim_due_awards(limit=10, owner="before")

    photos._rewards.cache_clear()
    await asyncio.gather(flow.approve(), flow.reply("ULATER", "Liked"))
    await flow.approve(reaction="heavy_check_mark")
    await flow.reply("UEARLY", "Liked", "1796000040.000001")
    await flow.reply("UPRAISE", "Nice photo")
    await flow.reply("UEXPIRED", "Liked", "1797000000.000001")
    await flow.request()
    flow.posted.assert_called_once()

    saved = photos.rewards_for(flow.settings)
    awards = saved.awards.claim_due_awards(limit=10, owner="restarted")
    backend = SimpleNamespace(
        system_award_points=AsyncMock(
            side_effect=lambda **k: {"points_awarded": k["points"], "new_balance": 12}
        )
    )
    for award in awards:
        result = await saved.deliver(
            award, store=saved.awards, client=backend, notification_delay_seconds=0
        )
        assert result["status"] == "awarded"
    credits = [
        (call.kwargs["target_slack_id"], call.kwargs["points"], call.kwargs["admin_slack_id"])
        for call in backend.system_award_points.await_args_list
    ]
    assert sorted(credits) == [
        ("UAUTHOR", 6, "UADMIN"),
        ("UEARLY", 2, "UADMIN"),
        ("ULATER", 2, "UADMIN"),
    ]
    assert (
        link_love.post_due_link_love_notifications(
            store=saved.awards, notification_text=photos.notification_text
        )
        == 1
    )
    notice = flow.posted.call_args.kwargs
    assert notice["channel"] == CHANNEL and notice["thread_ts"] == ROOT_TS
    assert "<@UAUTHOR> earned 6" in notice["text"] and "<@UEARLY> earned 2" in notice["text"]


@pytest.mark.asyncio
async def test_duplicate_canonical_url_and_concurrent_approvals(flow, monkeypatch):
    await asyncio.gather(flow.request(), flow.request())
    flow.posted.assert_called_once()
    other = {
        **flow.root,
        "user": "UOTHER",
        "ts": "1796000002.000001",
        "text": "MLAI event photo https://instagram.com/p/abc123",
    }
    await photos.handle_message(other, flow.settings, TEAM)
    monkeypatch.setattr(
        photos.slack_client,
        "get_message",
        lambda _, ts, **kw: flow.root if ts == ROOT_TS else other,
    )
    await asyncio.gather(flow.approve(), flow.approve(review_ts="1796000005.000002"))
    assert len(flow.rewards.awards.claim_due_awards(limit=10, owner="once")) == 1


@pytest.mark.asyncio
async def test_bare_unsupported_or_replaced_link_does_not_earn(flow):
    for index, text in enumerate([
        URL,
        f"Love this post {URL}",
        "Photos from MLAI event https://linkedin.com/in/jane",
        "<https://www.instagram.com/p/abc123|MLAI event photo>",
    ]):
        await photos.handle_message({**flow.root, "text": text, "ts": f"179590000{index}.000001"}, flow.settings, TEAM)
    flow.posted.assert_not_called()
    await flow.request()
    flow.root.update(edited={"user": "UAUTHOR"}, text=f"{CAPTION} https://x.com/jane/status/123")
    await flow.approve()
    await flow.reply("USUPPORT", "Liked")
    await flow.request()
    flow.posted.assert_called_once()
    await flow.approve()
    (award,) = flow.rewards.awards.claim_due_awards(limit=10, owner="once")
    assert award["slack_user_id"] == "UAUTHOR"


@pytest.mark.asyncio
async def test_retry_repairs_review_binding_without_posting_again(flow, monkeypatch):
    reviews = flow.rewards.reviews
    write = reviews.write
    monkeypatch.setattr(reviews, "write", Mock(side_effect=OSError("temporarily unavailable")))
    with pytest.raises(OSError):
        await flow.request()
    await flow.approve()
    assert not flow.rewards.awards.claim_due_awards(limit=10, owner="before")

    monkeypatch.setattr(reviews, "write", write)
    await flow.request()
    await flow.approve()
    flow.posted.assert_called_once()
    assert len(flow.rewards.awards.claim_due_awards(limit=10, owner="after")) == 1


@pytest.mark.asyncio
async def test_admin_lookup_outage_preserves_pending_approval(flow):
    await flow.request()
    flow.backend.get_admin_details.side_effect = [
        httpx.ReadTimeout("unavailable"),
        {"slack_user_id": "UADMIN", "is_active": True, "role": "admin"},
    ]
    with pytest.raises(httpx.ReadTimeout):
        await flow.approve()
    assert not flow.rewards.awards.claim_due_awards(limit=10, owner="before")
    await flow.approve()
    assert len(flow.rewards.awards.claim_due_awards(limit=10, owner="after")) == 1


@pytest.mark.asyncio
async def test_transient_ledger_failure_reuses_post_key(flow, monkeypatch):
    await flow.request()
    await flow.approve()
    (award,) = flow.rewards.awards.claim_due_awards(limit=10, owner="first")
    client = SimpleNamespace(
        system_award_points=AsyncMock(
            side_effect=[httpx.ReadTimeout("uncertain"), {"points_awarded": 6, "new_balance": 12}]
        )
    )

    async def deliver(row):
        return await flow.rewards.deliver(
            row,
            store=flow.rewards.awards,
            client=client,
            notification_delay_seconds=0,
        )

    first = await deliver(award)
    assert first["status"] == "pending_retry"
    assert not flow.rewards.awards.get_due_notification_groups()
    monkeypatch.setattr(link_love, "_now", lambda: first["award"]["next_attempt_at"] + 1)
    (retry,) = flow.rewards.awards.claim_due_awards(limit=10, owner="next")
    assert (await deliver(retry))["status"] == "awarded"
    calls = client.system_award_points.await_args_list
    assert calls[0] == calls[1] and calls[0].kwargs["idempotency_key"].endswith(":poster")


@pytest.mark.parametrize(
    "overrides",
    [
        {"EVENT_PHOTO_SLACK_TEAM_ID": ""},
        {"EVENT_PHOTO_SLACK_CHANNEL_ID": "D123"},
        {"ROO_SURFACE": "admin"},
        {"ROO_API_KEY": ""},
    ],
)
def test_invalid_reward_scope_fails_configuration(tmp_path, overrides):
    with pytest.raises(ValidationError):
        settings_for(tmp_path, **overrides)


def test_signed_ingress_routes_only_configured_human_messages(flow, monkeypatch):
    settings = flow.settings
    # Inject the validated synthetic deployment at both the HTTP and handler boundaries.
    main.app.dependency_overrides[get_settings] = lambda: settings
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    queued = []
    monkeypatch.setattr(main, "start_slack_action", queued.append)
    changed = AsyncMock()
    monkeypatch.setattr(photos, "handle_preview_change", changed)
    handler = AsyncMock(return_value=True)
    monkeypatch.setattr(photos, "handle_message", handler)
    client = TestClient(main.app)
    approval = AsyncMock(return_value=True)
    monkeypatch.setattr(photos, "handle_approval", approval)
    monkeypatch.setattr(main, "_make_mlai_backend_client", lambda: flow.backend)

    def send(event, *, team=TEAM, event_id="Ev1", valid=True):
        body = json.dumps(
            {"type": "event_callback", "team_id": team, "event_id": event_id, "event": event}
        ).encode()
        stamp = str(int(time.time()))
        sig = (
            "v0="
            + hmac.new(b"test", b"v0:" + stamp.encode() + b":" + body, hashlib.sha256).hexdigest()
        )
        return client.post(
            "/slack/events",
            content=body,
            headers={
                "X-Slack-Request-Timestamp": stamp,
                "X-Slack-Signature": sig if valid else "invalid",
                "Content-Type": "application/json",
            },
        )

    try:
        assert send(flow.root, valid=False).status_code in {401, 403}
        assert send(flow.root, team="TOTHER", event_id="EvTeam").status_code == 200
        assert send({**flow.root, "channel": "COTHER"}, event_id="EvChannel").status_code == 200
        for i, extra in enumerate(
            [
                {"bot_id": "BBOT"},
                {"app_id": "ABOT"},
                {"subtype": "message_changed"},
                {"subtype": "message_deleted"},
            ]
        ):
            assert send({**flow.root, **extra}, event_id=f"EvIgnore{i}").status_code == 200
        settings.BOOST_LINK_LOVE_ENABLED = True
        settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
        app_claim = {
            **flow.root,
            "app_id": "ACHATGPT",
            "text": f"{CAPTION} {URL}",
        }
        assert send(app_claim, event_id="EvAppClaim").status_code == 200
        assert not queued
        change = {"type": "message", "subtype": "message_changed", "channel": CHANNEL,
                  "message": {**flow.root, "attachments": [{"text": "social preview"}]}}
        assert send(change, event_id="EvPreview", valid=False).status_code == 403
        assert send(change, event_id="EvPreview").status_code == 503
        asyncio.run(queued.pop())
        changed.assert_awaited_once_with(change, settings, TEAM)
        assert send(change, event_id="EvPreview").status_code == 200 and not queued
        assert send(flow.root).status_code == 503
        asyncio.run(queued.pop())
        handler.assert_awaited_once_with(flow.root, settings, TEAM)
        assert send(flow.root).status_code == 200 and not queued
        reaction = {
            "type": "reaction_added",
            "reaction": "white_check_mark",
            "user": "UADMIN",
            "item": {"type": "message", "channel": CHANNEL, "ts": REVIEW_TS},
        }
        assert send(reaction, valid=False).status_code == 403
        approval.side_effect = httpx.ReadTimeout("unavailable")
        assert send(reaction, event_id="EvApprove").status_code == 503
        with pytest.raises(httpx.ReadTimeout):
            asyncio.run(queued.pop())
        approval.side_effect = None
        assert send(reaction, event_id="EvApprove").status_code == 503
        asyncio.run(queued.pop())
        assert approval.await_count == 2
        approval.assert_awaited_with(reaction, settings, TEAM, client=flow.backend)
        assert send(reaction, event_id="EvApprove").status_code == 200 and not queued
    finally:
        main.app.dependency_overrides.pop(get_settings)
        for coro in queued:
            coro.close()


@pytest.mark.asyncio
async def test_shared_channel_keeps_startup_posts_and_reactions_on_existing_routes(
    flow, monkeypatch
):
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    startup_post = AsyncMock()
    startup_engagement = AsyncMock()
    startup_reaction = AsyncMock()
    monkeypatch.setattr(main, "handle_boost_root_post", startup_post)
    monkeypatch.setattr(main, "handle_link_love_reply", startup_engagement)
    monkeypatch.setattr(main, "_handle_reaction_added", startup_reaction)
    monkeypatch.setattr(main, "_make_mlai_backend_client", lambda: flow.backend)

    promo = {**flow.root, "ts": "1795900000.000001", "text": f"MLAI is hosting a meetup next week. Please boost the announcement. {URL}"}
    await main._handle_shared_boost_message(promo, flow.settings, TEAM)
    startup_post.assert_awaited_once_with(promo, workspace_id=TEAM)
    await main._handle_shared_boost_message(
        {
            **flow.root,
            "user": "UOTHER",
            "text": "Liked",
            "ts": "1796000010.000002",
            "thread_ts": promo["ts"],
        },
        flow.settings,
        TEAM,
    )
    startup_engagement.assert_awaited_once()
    flow.posted.assert_not_called()

    flow.root["text"] = f"{CAPTION} {URL}"
    await main._handle_shared_boost_message(flow.root, flow.settings, TEAM)
    flow.posted.assert_called_once()
    await main._handle_shared_boost_message(
        {
            **flow.root,
            "user": "UOTHER",
            "text": "Liked",
            "ts": "1796000010.000002",
            "thread_ts": ROOT_TS,
        },
        flow.settings,
        TEAM,
    )
    startup_post.assert_awaited_once()
    startup_engagement.assert_awaited_once()

    check = {
        "type": "reaction_added",
        "reaction": "white_check_mark",
        "user": "UADMIN",
        "item": {"type": "message", "channel": CHANNEL, "ts": ROOT_TS},
    }
    await main._handle_event_photo_reaction(check, flow.settings, TEAM)
    startup_reaction.assert_awaited_once_with(check)
    check["item"]["ts"] = REVIEW_TS
    await main._handle_event_photo_reaction(check, flow.settings, TEAM)
    assert startup_reaction.await_count == 1
    assert len(flow.rewards.awards.claim_due_awards(limit=10, owner="both")) == 2


@pytest.mark.asyncio
async def test_worker_delivers_and_reports_confirmed_amount_only(flow, monkeypatch):
    await flow.request()
    await flow.approve()
    await flow.reply("UHELPER", "done")
    client = SimpleNamespace(
        system_award_points=AsyncMock(
            side_effect=[{"points_awarded": 6, "new_balance": 20}, {"success": False}]
        )
    )
    flow.settings.BOOST_LINK_LOVE_NOTIFICATION_DELAY_SECONDS = 0
    monkeypatch.setattr(link_love, "get_settings", lambda: flow.settings)
    monkeypatch.setattr(link_love, "_build_backend_client", lambda: client)
    monkeypatch.setattr(link_love.asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await photos.reward_loop(flow.settings)
    assert client.system_award_points.await_count == 2
    notice = flow.posted.call_args.kwargs["text"]
    assert "<@UAUTHOR> earned 6" in notice and "UHELPER" not in notice


def test_engagement_classifier_requires_json_true():
    assert not link_love.parse_link_love_classification(
        '{"engaged":"false","confidence":1}'
    ).engaged


@pytest.mark.asyncio
@pytest.mark.parametrize(("decision", "caption", "reviews", "charges"), [
    ("mlai_recap", "Hacks of Kindness yesterday was great", 1, 0),
    ("other_event", "Some pictures from another community's expo", 0, 1),
    ("unclear", "What do you reckon?", 0, 1),
    ("unclear", "we are trying to get guillermo rauch attention, i need a like and comment!!", 0, 1),
    ("promotion", "Please share our new startup launch", 0, 1),
    # Naming MLAI is not enough: without an MLAI-hosted Luma match the post is a paid boost.
    ("promotion", RECAP, 0, 1),
])
async def test_shared_channel_sends_every_root_down_exactly_one_path(flow, monkeypatch, decision, caption, reviews, charges):
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    paid = AsyncMock()
    monkeypatch.setattr(main, "handle_boost_root_post", paid)
    flow.classifier.side_effect = None
    flow.classifier.return_value = decision
    flow.root["text"] = f"{caption} {URL}"
    await main._handle_shared_boost_message(flow.root, flow.settings, TEAM)
    assert flow.posted.call_count == reviews
    assert paid.await_count == charges
    route = flow.rewards.routes.read(ROOT_TS.replace(".", "_"))
    assert route["kind"] == ("mlai_recap" if reviews else "promotion")
    await flow.reply("UOTHER", "Liked")
    await flow.approve()
    assert flow.classifier.await_count <= 1
    if reviews:
        assert len(flow.rewards.awards.claim_due_awards(limit=4, owner="reviewed")) == 2


@pytest.mark.asyncio
async def test_model_failure_and_bare_links_still_charge_the_boost(flow, monkeypatch):
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    paid = AsyncMock()
    monkeypatch.setattr(main, "handle_boost_root_post", paid)
    await main._handle_shared_boost_message(flow.root, flow.settings, TEAM)
    flow.classifier.assert_not_awaited()
    flow.classifier.side_effect = TimeoutError()
    failed = {**flow.root, "ts": "1796000020.000001", "text": f"Please promote my app {URL}"}
    await main._handle_shared_boost_message(failed, flow.settings, TEAM)
    no_link = {**flow.root, "ts": "1796000030.000001", "text": "Every like and share means a lot"}
    await main._handle_shared_boost_message(no_link, flow.settings, TEAM)
    assert [c.args[0]["ts"] for c in paid.await_args_list] == [ROOT_TS, failed["ts"], no_link["ts"]]
    flow.posted.assert_not_called()


PREVIEW_TEXT = "Yesterday we took part in our first hackathon in Sydney, organized by MLAI."
PREVIEW_CAPTION = "Hi! So happy for that experience"


@pytest.mark.asyncio
@pytest.mark.parametrize("arrival", ["initial", "readback", "legacy"])
async def test_short_caption_and_bound_preview_request_one_review(flow, monkeypatch, linkedin_redirect, arrival):
    linkedin_redirect(301, LONG_URL)
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    paid = AsyncMock()
    monkeypatch.setattr(main, "handle_boost_root_post", paid)
    flow.classifier.side_effect = lambda caption, ts, *, preview="": (
        "mlai_recap" if PREVIEW_TEXT in preview else "unclear"
    )
    flow.root["text"] = f"Hi! <{SHORT_URL}|{SHORT_URL}> So happy for that experience"
    card = {"title": "Member | LinkedIn", "original_url": SHORT_URL,
            "from_url": SHORT_URL, "title_link": SHORT_URL, "text": PREVIEW_TEXT}
    current = {**flow.root, "attachments": [card]}
    root_key = ROOT_TS.replace(".", "_")
    early = {"user": "USAM", "thread_ts": ROOT_TS, "ts": "1796000002.000001",
             "text": "liked, commented and reposted"}
    history = photos.slack_client.ThreadMessages([flow.root, early, early,
        {**early, "user": "UBOT", "app_id": "AAPP"}, {**early, "user": "UAUTHOR"}])
    read_history = Mock(return_value=history)
    monkeypatch.setattr(photos.slack_client, "get_thread_messages", read_history)
    if arrival == "legacy":
        # Prior releases stored only the caption hash for an unclear post.
        flow.rewards.save_route(root_key, {"kind": "unclear", "caption": photos._caption_digest(flow.root["text"])})
    if arrival == "readback":
        monkeypatch.setattr(photos.slack_client, "get_message", lambda *a, **k: current)
    if arrival == "changed":
        await main._handle_shared_boost_message(flow.root, flow.settings, TEAM)
        assert flow.rewards.routes.read(root_key)["kind"] == "unclear"
        flow.posted.assert_not_called()
        change = {"subtype": "message_changed", "channel": CHANNEL, "message": current}
        await asyncio.gather(*(photos.handle_preview_change(change, flow.settings, TEAM) for _ in range(2)))
    else:
        await main._handle_shared_boost_message(
            flow.root if arrival == "readback" else current, flow.settings, TEAM
        )
    await main._handle_shared_boost_message(current, flow.settings, TEAM)
    paid.assert_not_awaited()
    flow.posted.assert_called_once_with(channel=CHANNEL, text=photos.REVIEW_PROMPT, thread_ts=ROOT_TS)
    thread = flow.rewards.threads.read(root_key)
    assert thread["early_replies_checked"] and thread["pending"] == {"USAM": early["ts"]}
    assert not flow.rewards.awards.claim_due_awards(limit=4, owner="before")
    await flow.approve()
    await flow.approve()
    assert {a["slack_user_id"] for a in flow.rewards.awards.claim_due_awards(limit=4, owner="after")} == {"UAUTHOR", "USAM"}


@pytest.mark.asyncio
async def test_preview_source_must_match_one_social_post():
    for url in ("https://example.net/blog", "https://instagram.com/p/different", ""):
        root = {"text": f"{URL} https://example.net/blog", "attachments": [
            {"original_url": url, "text": PREVIEW_TEXT}
        ]}
        assert not await photos.linked_preview(root)
    matched = {"original_url": URL, "text": PREVIEW_TEXT}
    assert not await photos.linked_preview({"text": f"{URL} https://x.com/member/status/22", "attachments": [matched]})
    assert not await photos.linked_preview({"text": URL, "attachments": [{**matched, "is_msg_unfurl": True}]})


@pytest.mark.asyncio
async def test_updated_link_cannot_take_over_an_unclear_root(flow, monkeypatch):
    flow.root["text"] = f"{PREVIEW_CAPTION} {URL}"
    await photos.handle_message(flow.root, flow.settings, TEAM)
    verified = "https://x.com/member/status/1234"
    altered = {**flow.root, "text": f"{PREVIEW_CAPTION} {verified}",
               "attachments": [{"from_url": verified, "text": PREVIEW_TEXT}]}
    await photos.handle_preview_change({"message": altered, "channel": CHANNEL}, flow.settings, TEAM)
    flow.classifier.assert_awaited_once()
    flow.posted.assert_not_called()


@pytest.mark.asyncio
async def test_link_only_root_without_a_recap_preview_is_charged(flow, monkeypatch):
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    paid = AsyncMock()
    monkeypatch.setattr(main, "handle_boost_root_post", paid)
    root = {**flow.root, "text": URL, "attachments": [{"original_url": URL, "text": "Promote my app."}]}
    flow.classifier.side_effect = ["promotion"]
    await main._handle_shared_boost_message(root, flow.settings, TEAM)
    assert flow.classifier.await_count == 1
    paid.assert_awaited_once_with(root, workspace_id=TEAM)
    flow.posted.assert_not_called()


@pytest.mark.asyncio
async def test_preview_arriving_after_the_charge_cannot_add_a_review(flow, monkeypatch, linkedin_redirect):
    """A late Slack card cannot move a charged post onto the reward path as well."""
    linkedin_redirect(301, LONG_URL)
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    paid = AsyncMock()
    monkeypatch.setattr(main, "handle_boost_root_post", paid)
    flow.classifier.side_effect = lambda caption, ts, *, preview="": (
        "mlai_recap" if PREVIEW_TEXT in preview else "unclear"
    )
    flow.root["text"] = f"Hi! <{SHORT_URL}|{SHORT_URL}> So happy for that experience"
    await main._handle_shared_boost_message(flow.root, flow.settings, TEAM)
    paid.assert_awaited_once()
    card = {"original_url": SHORT_URL, "text": PREVIEW_TEXT}
    change = {"subtype": "message_changed", "channel": CHANNEL,
              "message": {**flow.root, "attachments": [card]}}
    await photos.handle_preview_change(change, flow.settings, TEAM)
    assert flow.rewards.routes.read(ROOT_TS.replace(".", "_"))["kind"] == "promotion"
    paid.assert_awaited_once()
    flow.posted.assert_not_called()


@pytest.mark.asyncio
async def test_preview_change_before_settling_does_not_charge(flow, monkeypatch):
    """Only the original delivery charges, so an early card edit never bills twice."""
    flow.root["text"] = f"{PREVIEW_CAPTION} {URL}"
    flow.rewards.save_route(ROOT_TS.replace(".", "_"), {
        "kind": "unclear", "caption": photos._caption_digest(flow.root["text"]),
        "root_digest": photos._root_digest(flow.root),
    })
    change = {"message": {**flow.root, "attachments": [{"original_url": URL, "text": "Launch day"}]},
              "channel": CHANNEL}
    owned = await photos.handle_message({**change["message"], "channel": CHANNEL},
                                        flow.settings, TEAM, preview_update=True)
    assert owned is True
    assert flow.rewards.routes.read(ROOT_TS.replace(".", "_"))["kind"] == "unclear"


@pytest.mark.asyncio
async def test_incomplete_early_history_retries_existing_review(flow, monkeypatch):
    flow.root.update(text=f"Our hackathon photos {URL}",
                     attachments=[{"title_link": URL, "text": PREVIEW_TEXT}])
    flow.classifier.side_effect = ["other_event", "mlai_recap"]
    history = Mock(side_effect=[photos.slack_client.ThreadMessages(complete=False),
                                photos.slack_client.ThreadMessages()])
    monkeypatch.setattr(photos.slack_client, "get_thread_messages", history)
    with pytest.raises(RuntimeError, match="pre-review thread history"):
        await photos.handle_message(flow.root, flow.settings, TEAM)
    await photos.handle_preview_change({"message": flow.root, "channel": CHANNEL}, flow.settings, TEAM)
    assert flow.rewards.threads.read(ROOT_TS.replace(".", "_"))["early_replies_checked"]
    flow.posted.assert_called_once()
    assert flow.classifier.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["recap", "paid", "pending"])
async def test_native_route_precedes_slack_classification(flow, monkeypatch, route):
    from roo.clients.mlai_backend import MLAIBackendNativeMirrorPendingError

    flow.settings.EVENT_PHOTO_NATIVE_ROUTE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    lookup = AsyncMock(return_value=route)
    paid = AsyncMock()
    monkeypatch.setattr(main, "_make_mlai_backend_client", lambda: SimpleNamespace(get_native_boost_route=lookup))
    monkeypatch.setattr(main, "handle_boost_root_post", paid)
    if route == "pending":
        lookup.side_effect = MLAIBackendNativeMirrorPendingError("awaiting bridge link")
        with pytest.raises(MLAIBackendNativeMirrorPendingError):
            await main._handle_shared_boost_message(flow.root, flow.settings, TEAM)
    else:
        await main._handle_shared_boost_message(flow.root, flow.settings, TEAM)
    lookup.assert_awaited_once_with(
        workspace_id=TEAM, channel_id=CHANNEL, root_message_ts=ROOT_TS, poster_slack_id=flow.root["user"],
    )
    flow.classifier.assert_not_awaited()
    flow.posted.assert_not_called()
    assert paid.await_count == (1 if route == "paid" else 0)


@pytest.mark.asyncio
async def test_chat_support_of_slack_recap_waits_for_approval_and_cannot_self_award(flow, monkeypatch):
    profile = "00000000-0000-4000-8000-000000000001"
    flow.settings.BOOST_LINK_LOVE_ENABLED = True
    flow.settings.BOOST_LINK_LOVE_CHANNEL_ID = CHANNEL
    await flow.request()
    backend = AsyncMock()
    monkeypatch.setattr(main, "_make_mlai_backend_client", lambda: backend)
    monkeypatch.setattr(main, "get_settings", lambda: flow.settings)
    regular = AsyncMock()
    monkeypatch.setattr(main, "handle_link_love_reply", regular)
    event = dict(type="message", user="UBRIDGE", channel=CHANNEL, _slack_team_id=TEAM,
                 bot_id="BBRIDGE", ts="1796000010.000002", thread_ts=ROOT_TS, text="untrusted")
    actor = dict(purpose="link_love", workspace_id=TEAM, channel_id=CHANNEL, message_id=event["ts"],
                 thread_ts=ROOT_TS, bridge_user_id="UBRIDGE", actor_profile_id=profile, text="done",
                 source_event_id="ab" * 32, actor_slack_user_id="UAUTHOR", is_root_author=False)
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json=actor)
    await main._handle_chat_link_love(event)
    assert not flow.rewards.threads.read(ROOT_TS.replace(".", "_"))["pending"]
    backend.resolve_chat_bridge_actor.return_value = httpx.Response(200, json={**actor, "actor_slack_user_id": ""})
    await main._handle_chat_link_love(event)
    await main._handle_chat_link_love(event)
    regular.assert_not_called()
    assert not flow.rewards.awards.claim_due_awards(limit=10, owner="before")
    await flow.approve()
    awards = flow.rewards.awards.claim_due_awards(limit=10, owner="after")
    assert sorted(r["slack_user_id"] for r in awards) == ["UAUTHOR", "profile:" + profile]
    support = next(r for r in awards if r["slack_user_id"].startswith("profile:"))
    backend.system_award_points.return_value = {
        "success": True, "points_awarded": 2, "display_name": "<!channel>", "target_profile_id": profile,
    }
    result = await flow.rewards.deliver(support, store=flow.rewards.awards, client=backend, notification_delay_seconds=0)
    assert result["status"] == "awarded"
    assert backend.system_award_points.call_args.kwargs["target_profile_id"] == profile
    assert backend.system_award_points.call_args.kwargs["reason"] == "MLAI event photo engagement"
    assert "&lt;!channel&gt; (MLAI Chat)" in photos.notification_text([result["award"]])
