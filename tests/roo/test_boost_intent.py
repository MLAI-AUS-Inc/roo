from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from roo import boost_intent as intent


@pytest.mark.asyncio
async def test_only_recent_ended_events_enter_model_context_and_feed_is_cached(monkeypatch):
    def event(name, end, host="MLAI", status="CONFIRMED"):
        return (
            f"BEGIN:VEVENT\r\nSUMMARY:{name}\r\nDTEND:{end}\r\nSTATUS:{status}\r\n"
            f'ORGANIZER;CN="{host}":mailto:invite@example.org\r\nEND:VEVENT\r\n'
        )
    body = ("BEGIN:VCALENDAR\r\nX-WR-CALNAME:MLAI\r\n" +
            event("Hacks of Kindness", "20261205T080000Z") +
            event("External event", "20261204T000000Z", "Other Org") +
            event("Future", "20261210T000000Z") +
            event("Old", "20260805T000000Z") +
            event("Cancelled", "20261204T050000Z", status="CANCELLED") +
            "END:VCALENDAR\r\n").encode()
    request = AsyncMock(return_value=httpx.Response(
        200, content=body, request=httpx.Request("GET", "https://api.luma.com/ics/get")
    ))
    monkeypatch.setattr(httpx.AsyncClient, "get", request)
    monkeypatch.setattr(intent, "_cache_until", 0)
    monkeypatch.setattr(intent, "_listings", ())
    at = datetime(2026, 12, 6, tzinfo=timezone.utc)
    events = await intent.recent_events(at)
    assert events == [
        {"title": "Hacks of Kindness", "ended": "2026-12-05", "mlai_host": True},
        {"title": "External event", "ended": "2026-12-04", "mlai_host": False},
    ]
    assert await intent.recent_events(at) == events
    request.assert_awaited_once()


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
