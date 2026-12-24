from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from roo import boost_intent as intent


PRIMARY = "cal-6pbDQirawtBYeVZ"
LEGACY = "cal-gl037DQRq7lOnFs"
AT = datetime(2026, 12, 6, tzinfo=timezone.utc)


def event(uid, name, end="20261205T080000Z", host="MLAI", status="CONFIRMED", visibility="PUBLIC"):
    return (
        f"BEGIN:VEVENT\r\nUID:{uid}@events.lu.ma\r\nSUMMARY:{name}\r\nDTEND:{end}\r\n"
        f"STATUS:{status}\r\nCLASS:{visibility}\r\n"
        f'ORGANIZER;CN="{host}":mailto:invite@example.org\r\nEND:VEVENT\r\n'
    )


def feed(name, *events):
    return (f"BEGIN:VCALENDAR\r\nX-WR-CALNAME:{name}\r\n" + "".join(events) + "END:VCALENDAR\r\n").encode()


def mock_feeds(monkeypatch, feeds):
    async def get(url, *, params):
        assert url == "https://api.luma.com/ics/get"
        assert params["entity"] == "calendar"
        body = feeds[params["id"]]
        return httpx.Response(200 if body else 503, content=body, request=httpx.Request("GET", url))

    request = AsyncMock(side_effect=get)
    monkeypatch.setattr(httpx.AsyncClient, "get", request)
    monkeypatch.setattr(intent, "_cache", {})
    monkeypatch.setattr(intent, "get_settings", lambda: SimpleNamespace(LUMA_LEGACY_SYNC_ENABLED=True))
    return request


@pytest.mark.asyncio
async def test_merge_calendar_events_by_uid_before_filtering_and_caching(monkeypatch):
    request = mock_feeds(monkeypatch, {
        PRIMARY: feed(
            "Australian AI Events Calendar",
            event("evt-a", "Hacks of Kindness"),
            event("evt-b", "External event", "20261204T000000Z", "Other Org"),
            event("evt-c", "Future", "20261210T000000Z"),
            event("evt-d", "Old", "20260805T000000Z"),
            event("evt-e", "Cancelled", status="CANCELLED"),
            event("evt-f", "Internal", visibility="PRIVATE"),
        ),
        LEGACY: feed(
            "MLAI",
            event("evt-a", "Previous title"),
            event("evt-b", "Old MLAI title"),
            event("evt-c", "Moved"),
            event("evt-e", "Cancelled before refresh"),
            event("evt-f", "Stale public listing"),
            event("evt-g", "MLAI social", "20261204T000000Z", "Co-host"),
        ),
    })
    events = await intent.recent_events(AT)
    assert events == [
        {"title": "Hacks of Kindness", "ended": "2026-12-05", "mlai_host": True},
        {"title": "MLAI social", "ended": "2026-12-04", "mlai_host": True},
        {"title": "External event", "ended": "2026-12-04", "mlai_host": False},
    ]
    assert await intent.recent_events(AT) == events
    assert [call.kwargs["params"]["id"] for call in request.await_args_list] == [PRIMARY, LEGACY]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [PRIMARY, LEGACY])
@pytest.mark.parametrize("bad_feed", [b"", feed("Wrong calendar", event("evt-x", "Unverified"))])
async def test_one_unavailable_feed_never_hides_the_other_and_is_retried(monkeypatch, failed, bad_feed):
    feeds = {
        PRIMARY: feed("Australian AI Events Calendar", event("evt-a", "New")),
        LEGACY: feed("MLAI", event("evt-b", "Existing")),
    }
    healthy = feeds[failed]
    feeds[failed] = bad_feed
    request = mock_feeds(monkeypatch, feeds)
    events = await intent.recent_events(AT)
    assert [e["title"] for e in events] == ["Existing" if failed == PRIMARY else "New"]
    feeds[failed] = healthy
    assert len(await intent.recent_events(AT)) == 2
    assert request.await_count == 3
    assert request.await_args.kwargs["params"]["id"] == failed


@pytest.mark.asyncio
async def test_all_day_shared_event_only_eligible_after_its_last_day(monkeypatch):
    all_day = event("evt-hack", "MLAI Hackathon").replace(
        "DTEND:20261205T080000Z", "DTEND;VALUE=DATE:20261206"
    )
    mock_feeds(monkeypatch, {
        PRIMARY: feed("Australian AI Events Calendar", all_day),
        LEGACY: feed("MLAI", all_day),
    })
    assert await intent.recent_events(datetime(2026, 12, 5, 12, tzinfo=timezone.utc)) == []
    assert await intent.recent_events(AT) == [
        {"title": "MLAI Hackathon", "ended": "2026-12-05", "mlai_host": True},
    ]


@pytest.mark.asyncio
async def test_legacy_cutoff_excludes_cached_mlai_and_stops_refreshing_it(monkeypatch):
    request = mock_feeds(monkeypatch, {
        PRIMARY: feed("Australian AI Events Calendar", event("evt-a", "New")),
        LEGACY: feed("MLAI", event("evt-b", "Existing")),
    })
    assert len(await intent.recent_events(AT)) == 2
    monkeypatch.setattr(intent, "get_settings", lambda: SimpleNamespace(LUMA_LEGACY_SYNC_ENABLED=False))
    assert [event["title"] for event in await intent.recent_events(AT)] == ["New"]
    intent._cache.clear()
    assert [event["title"] for event in await intent.recent_events(AT)] == ["New"]
    assert request.await_count == 3
    assert request.await_args.kwargs["params"]["id"] == PRIMARY


@pytest.mark.asyncio
async def test_directory_listings_cannot_displace_recent_mlai_events(monkeypatch):
    mock_feeds(monkeypatch, {
        PRIMARY: feed("Australian AI Events Calendar", *(
            event(f"evt-{i}", "Partner", host="Australian AI Events Calendar") for i in range(45)
        )),
        LEGACY: feed("MLAI", event("evt-old", "Community", "20261201T080000Z")),
    })
    events = await intent.recent_events(AT)
    assert len(events) == 40
    assert [e["title"] for e in events if e["mlai_host"]] == ["Community"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("response", "expected"), [
    ('{"kind":"mlai_recap","quote":"Loved Hacks of Kindness","event":0}', "mlai_recap"),
    ('{"kind":"mlai_recap","quote":"Loved Hacks of Kindness","event":1}', "unclear"),
    ('{"kind":"mlai_recap","quote":"Loved Hacks of Kindness","event":12}', "unclear"),
    ('{"kind":"mlai_recap","quote":"Loved Hacks of Kindness","event":null}', "unclear"),
    ('{"kind":"other_event","quote":"Loved Hacks of Kindness","event":null}', "other_event"),
    ('{"kind":"promotion","quote":"Help promote my app","event":null}', "promotion"),
    ('{"kind":"promotion","quote":"Please buy my tickets","event":null}', "unclear"),
    ('{"kind":"promotion","quote":"","event":null}', "unclear"),
    ('{}', "unclear"), ('garbled', "unclear"), ('[]', "unclear"),
])
async def test_validate_model_decisions_against_caption_and_calendar(monkeypatch, response, expected):
    caption = "Loved Hacks of Kindness yesterday. Help promote my app."
    events = [{"title": "Hacks of Kindness", "mlai_host": True}, {"title": "Independent", "mlai_host": False}]
    monkeypatch.setattr(intent, "recent_events", AsyncMock(return_value=events))
    chat = AsyncMock(return_value=SimpleNamespace(content=response))
    monkeypatch.setattr(intent, "_client", lambda: SimpleNamespace(chat=chat))
    assert await intent.classify(caption, "1796526565.850339") == expected
    assert chat.await_args.kwargs["model"] == "gpt-6-luna"
    assert chat.await_args.kwargs["max_retries"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "preview", "quote", "expected"), [
    ("mlai_recap", "Our first hackathon, organized by MLAI.", "organized by MLAI", "mlai_recap"),
    ("mlai_recap", "Loved Hacks of Kindness!", "Loved Hacks of Kindness", "mlai_recap"),
    ("mlai_recap", "Loved yesterday’s hackathon!", "yesterday’s hackathon", "unclear"),
    ("mlai_recap", "Please buy our app", "MLAI hosted it", "unclear"),
    ("promotion", "Please promote our app", "Please promote our app", "unclear"),
])
async def test_preview_is_evidence_only_for_a_grounded_recap(monkeypatch, kind, preview, quote, expected):
    import json
    monkeypatch.setattr(intent, "recent_events", AsyncMock(return_value=[{"title":"Hacks of Kindness","mlai_host":True}]))
    chat = AsyncMock(return_value=SimpleNamespace(content=json.dumps({"kind":kind,"event":0,"quote":quote})))
    monkeypatch.setattr(intent, "_client", lambda: SimpleNamespace(chat=chat))
    assert await intent.classify("Hi! So happy for that experience", "1796537621.882199", preview=preview) == expected
    assert json.loads(chat.await_args.args[0][1]["content"])["linked_post_preview"] == preview


@pytest.mark.asyncio
@pytest.mark.parametrize(("event", "preview", "expected"), [
    (0, "", "mlai_recap"),
    (None, "", "unclear"),
    (1, "", "unclear"),
    (None, "Photos from the MLAI meetup", "unclear"),
    (1, "Photos from the MLAI meetup", "unclear"),
])
async def test_naming_mlai_needs_an_mlai_hosted_luma_event(monkeypatch, event, preview, expected):
    """Saying MLAI is not enough: the recap must match an MLAI-hosted Luma event."""
    import json
    events = [{"title": "Hacks of Kindness", "mlai_host": True}, {"title": "Other meetup", "mlai_host": False}]
    monkeypatch.setattr(intent, "recent_events", AsyncMock(return_value=events))
    caption = "Photos from the MLAI meetup last night"
    chat = AsyncMock(return_value=SimpleNamespace(content=json.dumps(
        {"kind": "mlai_recap", "event": event, "quote": "Photos from the MLAI meetup"})))
    monkeypatch.setattr(intent, "_client", lambda: SimpleNamespace(chat=chat))
    assert await intent.classify(caption, "1796537621.882199", preview=preview) == expected
