"""Signed Slack events and an in-memory Notion transport. No live credentials."""

import asyncio
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx
import pytest

from roo import agenda_format, agenda_notion, committee_agenda, main, slack_client
from roo.agenda_request import AgendaRequest, addressed_bot, parse_request
from roo.config import Settings, get_settings
from roo.slack_security import get_slack_receipt_store

DAY = date(2026, 12, 15)
# Melbourne has already rolled over from Monday UTC.
STAMP = f"{int(datetime.fromisoformat('2026-12-14T14:15:00+00:00').timestamp())}.123456"
ZONE = "Australia/Melbourne"
SOURCE = f"https://example.slack.com/archives/CCOMMITTEE/p{STAMP.replace('.', '')}"
THREAD_SOURCE = SOURCE + "?thread_ts=100.123456&cid=CCOMMITTEE"
LINK = "https://claude.ai/artifact/demo?a=1&b=2"
REQUEST = ("Hey <@UBOT>, can we add this to agenda for committe meeting tonight\n"
           "<https://claude.ai/artifact/demo?a=1&amp;b=2|Claude Artifact>")
LEADING_LINK = "<https://claude.ai/artifact/demo?a=1&amp;b=2|claude.ai/artifact/…>"
LINK_FIRST = LEADING_LINK + " Hey <@UBOT|Roo>, can we add this to agenda for committe meeting tonight"
DATA_SOURCE = str(uuid4())
PAGE = str(uuid4())
TOKEN = "ntn_" + "t" * 32


def configured(**options):
    values = dict(
        _env_file=None, SLACK_BOT_TOKEN="test", SLACK_SIGNING_SECRET="synthetic-secret",
        OPENAI_API_KEY="test", COMMITTEE_AGENDA_ENABLED=True, COMMITTEE_AGENDA_SLACK_TEAM_ID="T1",
        COMMITTEE_AGENDA_SLACK_CHANNEL_ID="CCOMMITTEE", COMMITTEE_AGENDA_SLACK_USER_IDS="U1,U2",
        COMMITTEE_AGENDA_DATA_SOURCE_ID=DATA_SOURCE,
    )
    return Settings(**{**values, **options})


def envelope(**overrides):
    return dict(type="event_callback", team_id="T1", event_id="Ev1", event={
        "type": "app_mention", "user": "U1", "channel": "CCOMMITTEE", "ts": STAMP, "text": REQUEST,
        **overrides,
    })


@pytest.mark.parametrize("text,day,item", [
    (REQUEST, DAY, REQUEST.splitlines()[1]),
    (LINK_FIRST, DAY, LEADING_LINK),
    (f"{LINK}\n\n<@UBOT> add this link to tonight’s agenda", DAY, LINK),
    (f"  <{LINK}> <@UBOT> add to the committee agenda tonight", DAY, f"<{LINK}>"),
    (f"{LEADING_LINK}\n<@UBOT> put budget on today’s agenda", DAY, f"budget {LEADING_LINK}"),
    (f"{LINK} <@UBOT> add to tonight’s agenda: discuss venue", DAY, f"discuss venue {LINK}"),
    (f"{LINK} <https://example.org|Second item> <@UBOT> add this to tonight's agenda",
     DAY, f"{LINK} <https://example.org|Second item>"),
    ("<@UBOT> add to tonight’s committee agenda: venue", DAY, "venue"),
    ("<@UBOT> put budget on the agenda for tonight's committee meeting", DAY, "budget"),
    ("<@UBOT> add this to today's agenda " + LINK, DAY, LINK),
    ("<@UBOT> add to next Thursday's committee meeting agenda: discuss a booth", date(2026, 12, 17), "discuss a booth"),
    ("<@UBOT> please add budget to the committee meeting notes for 2026-12-20", date(2026, 12, 20), "budget"),
    ("Hi <@UBOT|roo>, could you put this on tomorrow's agenda?\n" + LINK, date(2026, 12, 16), LINK),
])
def test_current_mention_only(text, day, item):
    assert addressed_bot(text) == "UBOT"
    assert parse_request(text, STAMP, ZONE) == AgendaRequest(day, item)


@pytest.mark.parametrize("text", [
    f"{LINK} <@UBOT> add this to the committee agenda",
    f"{LINK} <@UBOT> add this to tonight's agenda or tomorrow's agenda",
    f"{LINK} <@UBOT> add this to tonight's agenda only if the team agrees",
    f"{LINK} <@UBOT> add this to tonight's agenda: <@UOTHER>",
    f"{LINK} <@UBOT> add this to tonight's agenda: " + "a" * 1799,
    "<@UBOT> add to committee agenda: sponsorship",
    "<@UBOT> add this to tonight's agenda",
    "<@UBOT> add it to the agenda tomorrow or today",
    "<@UBOT> add budget to tomorrow's agenda or to tonight's agenda",
    "<@UBOT> add this to the agenda:\nadd budget to tonight's agenda",
    "<@UBOT> add to the agenda for 2026-12-14: past",
    "<@UBOT> add to the agenda on 01/02/2027: ambiguous",
    "<@UBOT> add to the agenda for 2026-02-30: invalid",
    "<@UBOT> put this on the agenda for a project meeting tonight: venue",
    "<@UBOT> add this to tonight's agenda: <!channel>",
    "<@UBOT> don't add this to tonight's agenda: quote",
    "He said <@UBOT> add this to tonight's agenda: quote",
    "<@UBOT> did you save that to the committee agenda?",
    "<@UBOT> add a ticket for the committee agenda to Linear",
])
def test_no_implicit_topic_date_or_confirmation(text):
    assert "haven't saved" in parse_request(text, STAMP, ZONE)


@pytest.mark.parametrize("override", [
    {"COMMITTEE_AGENDA_SLACK_USER_IDS": ""}, {"COMMITTEE_AGENDA_SLACK_USER_IDS": "U1,*"},
    {"COMMITTEE_AGENDA_SLACK_TEAM_ID": ""}, {"COMMITTEE_AGENDA_SLACK_CHANNEL_ID": "D123"},
    {"COMMITTEE_AGENDA_DATA_SOURCE_ID": "https://example.test/"}, {"TIMEZONE": "nowhere"},
    {"ROO_SURFACE": "admin"},
])
def test_configuration_fails_closed(override):
    with pytest.raises(ValueError, match="Committee agenda"):
        configured(**override)


@pytest.mark.parametrize("change", [
    {"type": "message"}, {"edited": {"ts": STAMP}}, {"bot_id": "B1"}, {"app_id": "A1"},
    {"subtype": "bot_message"}, {"user_team": "T2"}, {"team": "T2"}, {"is_ext_shared_channel": True},
    {"channel": "COTHER"}, {"channel_type": "im"}, {"ts": ""}, {"implicit_addressing": True},
    {"_verified_bridge_context": "untrusted"}, {"text": "Roo add budget to tonight's agenda"},
    {"text": "<@UBOT> Could you summarise the agenda?"},
    {"text": "He said " + LINK_FIRST}, {"text": "> " + LINK_FIRST},
    {"text": LINK + " unless approved, " + LINK_FIRST},
    {"text": "Do not " + LINK_FIRST}, {"text": "<@UOTHER> " + LINK_FIRST},
    {"text": "<https://example.org|<@UBOT> add this to tonight's agenda>"},
    {"text": LINK_FIRST, "type": "message"}, {"text": LINK_FIRST, "edited": {"ts": STAMP}},
])
def test_signed_mention_boundary(change):
    assert not committee_agenda.candidate(configured(), envelope(**change))


def test_deployment_and_slack_envelope_required():
    assert not committee_agenda.candidate(configured(COMMITTEE_AGENDA_ENABLED=False), envelope())
    for change in [{"team_id": ""}, {"team_id": "T2"}, {"event_id": ""}, {"is_ext_shared_channel": True}]:
        assert not committee_agenda.candidate(configured(), {**envelope(), **change})


def block(kind, content):
    return {"object": "block", "type": kind, "id": str(uuid4()), "in_trash": False,
            "parent": {"type": "page_id", "page_id": PAGE}, kind: {"rich_text": [
                {"type": "text", "text": {"content": content}, "plain_text": content},
            ]}}


def page():
    return {"object": "page", "id": PAGE, "in_trash": False,
            "parent": {"type": "data_source_id", "data_source_id": DATA_SOURCE},
            "properties": {"Name": {"title": [{"plain_text": f"{DAY} Meeting Notes"}]}}}


class Notes:
    def __init__(self):
        self.rows = []
        self.blocks = []
        self.writes = []
        self.calls = []
        self.failure = None
        self.paginate = False

    def __call__(self, req):
        assert req.url.host == "api.notion.com" and req.url.scheme == "https"
        assert req.headers["Authorization"] == f"Bearer {TOKEN}"
        assert req.headers["Notion-Version"] == "2026-03-11"
        self.calls.append(req.url.path)
        body = json.loads(req.content) if req.content else None
        path = req.url.path
        if path == f"/v1/data_sources/{DATA_SOURCE}/query":
            assert req.method == "POST"
            assert body["filter"] == {"property": "Name", "title": {"contains": DAY.isoformat()}}
            if self.failure == "read_403" and self.writes:
                return httpx.Response(403)
            return httpx.Response(200, json={"object": "list", "results": self.rows,
                "has_more": self.failure == "more", "request_status": {
                    "type": "incomplete" if self.failure == "incomplete" else "complete"}})
        if req.method == "GET":
            if path != f"/v1/blocks/{PAGE}/children":
                parent = next(b for b in self.blocks if path == f"/v1/blocks/{b['id']}/children")
                assert req.url.params["page_size"] == "1"
                children = deepcopy(parent["bulleted_list_item"]["children"])
                if self.failure == "wrong_parent":
                    children[0]["parent"]["block_id"] = str(uuid4())
                if self.failure == "wrong_link":
                    children[0]["bulleted_list_item"]["rich_text"][0]["text"]["link"]["url"] = "https://other.test"
                return httpx.Response(200, json={"object": "list", "results": children[:1],
                                                 "has_more": len(children) > 1})
            first = self.paginate and "start_cursor" not in req.url.params
            rows = deepcopy((self.blocks[:1] if first else self.blocks[1:]) if self.paginate else self.blocks)
            for row in rows:
                row["has_children"] = bool(row[row["type"]].pop("children", []))
            return httpx.Response(200, json={"object": "list", "results": rows, "has_more": first,
                                             "next_cursor": "page2" if first else None})
        self.writes.append((req.method, body))
        if self.failure == "reject":
            return httpx.Response(403, text="synthetic-private-response")
        if self.failure == "timeout":
            raise httpx.ReadTimeout("synthetic-private-response")
        if req.method == "POST":
            assert path == "/v1/pages" and not self.rows
            assert body["parent"] == page()["parent"]
            assert body["properties"]["Name"]["title"][0]["text"]["content"] == f"{DAY} Meeting Notes"
            self.rows.append(page())
        else:
            assert req.method == "PATCH" and path == f"/v1/blocks/{PAGE}/children"
        insert = len(self.blocks)
        if "position" in body:
            assert body["position"]["type"] == "after_block"
            insert = [b["id"] for b in self.blocks].index(body["position"]["after_block"]["id"]) + 1
        for child in body["children"]:
            kind = child["type"]
            row = block(kind, "")
            spans = child[kind]["rich_text"]
            row[kind]["rich_text"] = [dict(s, plain_text=s["text"]["content"]) for s in spans]
            if child[kind].get("children"):
                reference, = child[kind]["children"]
                assert reference["type"] == kind == "bulleted_list_item"
                links = block(kind, "")
                links["parent"] = {"type": "block_id", "block_id": row["id"]}
                links[kind]["rich_text"] = [dict(s, plain_text=s["text"]["content"])
                                            for s in reference[kind]["rich_text"]]
                row[kind]["children"] = [links]
            if self.failure != "discard":
                self.blocks.insert(insert, row)
                insert += 1
        if self.failure == "lost":
            raise httpx.ReadTimeout("synthetic-private-response")
        return httpx.Response(200, json=page() if req.method == "POST" else {"object": "list"})


@pytest.fixture
def setup(tmp_path, monkeypatch):
    settings = configured(COMMITTEE_AGENDA_DIR=str(tmp_path),
                          SLACK_RECEIPTS_DB_PATH=str(tmp_path / "receipts.db"))
    (tmp_path / "notion-token").write_text(TOKEN)
    notes = Notes()
    original = httpx.Client
    monkeypatch.setattr(agenda_notion.httpx, "Client",
                        lambda **kw: original(transport=httpx.MockTransport(notes), **kw))
    monkeypatch.setattr(slack_client, "get_slack_app_identity", lambda: {"user_id": "UBOT", "team_id": "T1"})
    monkeypatch.setattr(slack_client, "get_display_name", lambda user: {"U1": "Taylor", "U2": "Alex"}[user])
    monkeypatch.setattr(agenda_format.llm, "chat", AsyncMock(return_value=Mock(content="")))
    channel = dict(id="CCOMMITTEE", is_member=True, is_private=True, is_shared=False, is_archived=False)
    slack = Mock()
    slack.conversations_info.return_value = {"ok": True, "channel": channel}
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: slack)
    monkeypatch.setattr(slack_client, "get_message_permalink", lambda channel, ts:
                        f"https://example.slack.com/archives/{channel}/p{ts.replace('.', '')}?thread_ts=123")
    post = Mock(return_value={"ok": True})
    monkeypatch.setattr(slack_client, "post_message", post)
    monkeypatch.setattr(main, "_handle_app_mention_with_room_choice", AsyncMock(side_effect=AssertionError))
    main.app.dependency_overrides[get_settings] = lambda: settings
    get_slack_receipt_store.cache_clear()
    yield settings, notes, channel, post
    main.app.dependency_overrides.pop(get_settings)
    get_slack_receipt_store.cache_clear()


async def send(payload, *, secret="synthetic-secret"):
    raw = json.dumps(payload).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(secret.encode(), b"v0:" + stamp.encode() + b":" + raw, hashlib.sha256).hexdigest()
    headers = {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": "v0=" + sig,
               "Content-Type": "application/json"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        result = await client.post("/slack/events", content=raw, headers=headers)
        await main.drain_slack_actions(timeout_seconds=3)
        return result.status_code


def save_item(settings, request, source):
    return agenda_notion.add_item(settings, request, source, agenda_format.prepare(request.item, "Taylor"))


def references(item):
    child, = item["bulleted_list_item"]["children"]
    return child["bulleted_list_item"]["rich_text"]


def test_signed_screenshot_request_creates_and_verifies_once(setup, capsys):
    _, notes, _, post = setup
    payload = envelope(thread_ts="100.123456")
    assert asyncio.run(send(payload, secret="wrong")) in (401, 403)
    assert not notes.calls
    assert asyncio.run(send(payload)) == 503  # durable receipt held while processing
    assert asyncio.run(send(payload)) == 200
    main._handle_app_mention_with_room_choice.assert_not_awaited()
    assert len(notes.writes) == 1 and notes.writes[0][0] == "POST"
    assert [b["type"] for b in notes.blocks] == ["heading_1", "bulleted_list_item"]
    assert notes.blocks[0]["heading_1"]["rich_text"][0]["plain_text"] == "Agenda"
    sentence, = notes.blocks[1]["bulleted_list_item"]["rich_text"]
    assert sentence["text"] == {"content": "[Taylor] Review the shared Claude artifact."}
    spans = references(notes.blocks[1])
    assert spans[0]["text"] == {"content": "Claude artifact", "link": {"url": LINK}}
    assert spans[-1]["text"]["link"]["url"] == THREAD_SOURCE
    post.assert_called_once()
    reply = post.call_args.kwargs
    assert reply["channel"] == "CCOMMITTEE" and reply["thread_ts"] == "100.123456"
    assert "Added" in reply["text"] and UUID(notes.blocks[1]["id"]).hex in reply["text"]
    assert LINK not in reply["text"] and TOKEN not in capsys.readouterr().out
    asyncio.run(send({**payload, "event_id": "Ev2"}))
    assert len(notes.writes) == 1 and "Already" in post.call_args.kwargs["text"]
    assert post.call_args.kwargs["client_msg_id"] == reply["client_msg_id"]


@pytest.mark.parametrize("existing", [False, True])
def test_signed_link_first_thread_preserves_target_and_deduplicates(setup, existing):
    _, notes, _, post = setup
    if existing:
        notes.rows = [page()]
        notes.blocks = [block("heading_1", "Agenda"), block("heading_1", "Minutes")]
    payload = envelope(text=LINK_FIRST, thread_ts="100.123456")
    asyncio.run(send(payload))
    main._handle_app_mention_with_room_choice.assert_not_awaited()
    assert len(notes.writes) == 1
    assert notes.writes[0][0] == ("PATCH" if existing else "POST")
    sentence, = notes.blocks[1]["bulleted_list_item"]["rich_text"]
    assert sentence["text"] == {"content": "[Taylor] Review the shared Claude artifact."}
    spans = references(notes.blocks[1])
    assert spans[0]["text"] == {"content": "Claude artifact", "link": {"url": LINK}}
    assert spans[-1]["text"]["link"]["url"] == THREAD_SOURCE
    assert post.call_args.kwargs["thread_ts"] == "100.123456"
    assert "Added" in post.call_args.kwargs["text"]
    # A fresh mention with the same item after the command finds the original.
    again = envelope(text=f"<@UBOT> add this to tonight's agenda {LINK}", ts=STAMP[:-1] + "7")
    again["event_id"] = "Ev2"
    asyncio.run(send(again))
    assert len(notes.writes) == 1
    assert "Already" in post.call_args.kwargs["text"]


def test_link_first_finds_manual_entry_with_slack_mention_but_keeps_distinct_topics(setup):
    settings, notes, _, post = setup
    notes.rows = [page()]
    item = block("bulleted_list_item", "Claude artifact")
    spans = item["bulleted_list_item"]["rich_text"]
    spans[0]["text"]["link"] = {"url": LINK}
    spans.extend([{"type": "text", "plain_text": " · ", "text": {"content": " · "}},
                  {"type": "mention", "plain_text": "Slack request"}])
    notes.blocks = [block("heading_1", "Agenda"), item]
    asyncio.run(committee_agenda.handle(settings, envelope(text=LINK_FIRST)))
    assert not notes.writes and "Already" in post.call_args.kwargs["text"]
    assert "Added" in save_item(settings, AgendaRequest(DAY, f"New topic {LINK}"), SOURCE)
    assert len(notes.writes) == 1


def test_append_at_section_end_with_pagination(setup):
    settings, notes, _, post = setup
    notes.rows = [page()]
    notes.paginate = True
    notes.blocks = [block("heading_1", "Attendees"), block("heading_1", "Agenda"),
                    block("bulleted_list_item", "First"), block("heading_1", "Notes")]
    old = list(notes.blocks)
    asyncio.run(committee_agenda.handle(settings, envelope()))
    assert len(notes.writes) == 1 and notes.writes[0][0] == "PATCH"
    assert notes.blocks[:3] + notes.blocks[4:] == old
    assert notes.blocks[3]["type"] == "bulleted_list_item"
    assert "Added" in post.call_args.kwargs["text"]


@pytest.mark.parametrize("case", ["duplicate", "wrong_source", "locked", "title", "headings", "more", "incomplete"])
def test_ambiguous_notes_never_write(setup, case):
    settings, notes, _, post = setup
    notes.rows = [page()]
    if case == "duplicate":
        notes.rows.append(page())
    elif case == "wrong_source":
        notes.rows[0]["parent"]["data_source_id"] = str(uuid4())
    elif case == "locked":
        notes.rows[0]["is_locked"] = True
    elif case == "title":
        notes.rows[0]["properties"]["Name"]["title"][0]["plain_text"] = f"{DAY} other meeting"
    elif case == "headings":
        notes.blocks = [block("heading_1", "Agenda"), block("heading_2", "Agenda:")]
    else:
        notes.failure = case
    asyncio.run(committee_agenda.handle(settings, envelope()))
    assert not notes.writes and "https://" not in post.call_args.kwargs["text"]


@pytest.mark.parametrize("case", ["wrong_bot", "user", "ambiguous", "shared", "public", "membership", "permalink", "token"])
def test_no_notion_access_when_gate_fails(setup, case, monkeypatch, tmp_path):
    settings, notes, channel, post = setup
    data = envelope()
    if case == "wrong_bot":
        data["event"]["text"] = REQUEST.replace("UBOT", "UOTHER")
    elif case == "user":
        data["event"]["user"] = "UOTHER"
    elif case == "ambiguous":
        data["event"]["text"] = "<@UBOT> add this to tonight's committee agenda"
    elif case == "shared":
        channel["is_shared"] = True
    elif case == "public":
        channel["is_private"] = False
    elif case == "membership":
        channel["is_member"] = False
    elif case == "permalink":
        monkeypatch.setattr(slack_client, "get_message_permalink", lambda *args: SOURCE.replace("CCOMMITTEE", "C1"))
    else:
        (tmp_path / "notion-token").unlink()
    asyncio.run(committee_agenda.handle(settings, data))
    assert not notes.calls
    if case in ("user", "ambiguous"):
        assert "haven't saved" in post.call_args.kwargs["text"]


@pytest.mark.parametrize("case", ["timeout", "discard", "lost", "read_403", "reject", "wrong_parent", "wrong_link"])
def test_no_false_success_or_blind_retry(setup, case, tmp_path, capsys):
    settings, notes, _, post = setup
    notes.failure = case
    asyncio.run(committee_agenda.handle(settings, envelope()))
    message = post.call_args.kwargs["text"]
    assert "Added" not in message and "https://" not in message
    assert "synthetic-private-response" not in message + capsys.readouterr().out
    assert bool(list(tmp_path.glob("*.pending"))) == (case != "reject")
    notes.failure = None
    asyncio.run(committee_agenda.handle(settings, envelope()))
    assert len(notes.writes) == (2 if case == "reject" else 1)
    if case in ("lost", "read_403"):
        assert "Already" in post.call_args.kwargs["text"]
        assert not list(tmp_path.glob("*.pending"))


def test_parallel_additions_create_one_page(setup):
    settings, notes, _, _ = setup
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda i: save_item(
            settings, AgendaRequest(DAY, f"item {i}"), SOURCE + str(i)), [1, 2]))
    assert all("Added" in message for message in replies)
    assert [verb for verb, _ in notes.writes] == ["POST", "PATCH"]


def test_other_skill_stays_available_in_the_committee_room():
    payload = envelope(text="<@UBOT> add a ticket for the committee agenda to Linear")
    assert not committee_agenda.candidate(configured(), payload)


def test_resubmission_and_normalised_notion_rich_text(setup):
    settings, notes, _, _ = setup
    notes.rows = [page()]
    notes.blocks = [block("heading_1", "Notes")]
    request = AgendaRequest(DAY, "Venue &amp; catering")
    assert "Added" in save_item(settings, request, SOURCE)
    assert [b["type"] for b in notes.blocks] == ["heading_1", "heading_1", "bulleted_list_item"]
    assert notes.blocks[1]["heading_1"]["rich_text"][0]["plain_text"] == "Agenda"
    spans = notes.blocks[2]["bulleted_list_item"]["rich_text"]
    assert spans[0]["text"]["content"] == "[Taylor] Discuss Venue & catering."
    spans[0]["text"]["content"] = "Discuss Venue & catering."
    spans.insert(0, {"type": "text", "text": {"content": "[Taylor] "}})
    assert "Already" in save_item(settings, request, SOURCE + "1")
    assert len(notes.writes) == 1


def test_slack_notification_failure_releases_receipt_without_duplicate_writes(setup):
    _, notes, _, post = setup
    post.side_effect = [RuntimeError("offline"), {"ok": True}]
    asyncio.run(send(envelope()))
    asyncio.run(send(envelope()))
    assert post.call_count == 2 and len(notes.writes) == 1
    assert "Already" in post.call_args.kwargs["text"]


def test_same_source_changed_content_does_not_attest_success(setup):
    settings, notes, _, _ = setup
    request = AgendaRequest(DAY, "Venue")
    assert "Added" in save_item(settings, request, SOURCE)
    notes.blocks[-1]["bulleted_list_item"]["rich_text"][0]["text"]["content"] = "Changed"
    reply = save_item(settings, request, SOURCE)
    assert "https://" not in reply and len(notes.writes) == 1


def test_web_link_never_selects_a_different_target(setup):
    settings, notes, _, _ = setup
    url = "https://www.notion.so/other-page?a=1&copy=2"
    request = AgendaRequest(DAY, f"Review <{url}|discussion>")
    assert "Added" in save_item(settings, request, SOURCE)
    assert references(notes.blocks[-1])[0]["text"]["link"]["url"] == url
    assert len(notes.writes) == 1 and notes.writes[0][1]["parent"] == page()["parent"]


UPLOAD = "https://example.slack.com/files/U1/F123/venue.png"
IMAGE = {"id": "F123", "title": "Venue floor plan", "mimetype": "image/png",
         "permalink": UPLOAD + "?temporary=private", "url_private": "https://files.slack.com/private"}
ADD = "<@UBOT> add to tonight’s committee agenda: "


@pytest.mark.parametrize("topic,sentence", [
    ("Should we accept the quote?", "Discuss whether to accept the quote."),
    ("Can we review the proposal?", "Review the proposal."),
    ("We would like to discuss the event calendar", "Discuss the event calendar."),
    ("The venue quote", "Discuss the venue quote."),
    ("Is the venue large enough?", "Is the venue large enough?"),
    ("this <https://example.org|Venue options>", "Review “Venue options”."),
    ("https://example.org/a.jpg and https://example.org/b.jpg", "Review the shared materials."),
])
def test_short_topics_do_not_need_a_model(topic, sentence):
    assert agenda_format.prepare(topic, "Taylor").summary == sentence


def test_display_name_is_single_line_and_cannot_add_labels_or_links():
    assert agenda_format.prepare("budget", "Taylor]\n[Other").author == "Taylor Other"
    assert agenda_format.prepare("budget", "unknown@example.test").author == "Slack member"


def test_different_inaccessible_images_cannot_collapse_into_one_entry(setup, monkeypatch):
    settings, notes, _, _ = setup
    monkeypatch.setattr(slack_client, "get_file_info", Mock(return_value={}))
    for suffix in ("1", "2"):
        asyncio.run(committee_agenda.handle(settings, envelope(
            text=ADD + "review the venue", files=[{"id": "F" + suffix}], ts=STAMP[:-1] + suffix)))
    assert len(notes.writes) == 2


def test_signed_upload_and_urls_have_one_summary_followed_by_links(setup):
    _, notes, _, post = setup
    text = ADD + f"review the venue layout <{LINK}|Floor plan> {LINK} <https://example.org/quote|Quote>"
    asyncio.run(send(envelope(text=text, files=[IMAGE], subtype="file_share")))
    assert len(notes.writes) == 1
    assert agenda_notion._signature(notes.blocks[1]) == [
        ("[Taylor] Review the venue layout. ", None), ("Floor plan", LINK),
        (" · ", None), ("Quote", "https://example.org/quote"),
        (" · ", None), ("Venue floor plan", UPLOAD), (" · ", None), ("Slack request", SOURCE),
    ]
    assert "private" not in json.dumps(notes.writes)
    assert "Added" in post.call_args.kwargs["text"]
    agenda_format.llm.chat.assert_not_awaited()


def test_file_only_request_resolves_matching_metadata_and_keeps_first_author(setup, monkeypatch):
    settings, notes, _, post = setup
    lookup = Mock(return_value=IMAGE)
    monkeypatch.setattr(slack_client, "get_file_info", lookup)
    text = "<@UBOT> add this screenshot to tonight's agenda"
    asyncio.run(send(envelope(text=text, subtype="file_share", files=[{"id": "F123"}])))
    lookup.assert_called_once_with("F123")
    assert agenda_notion._signature(notes.blocks[1])[0:2] == [
        ("[Taylor] Review “Venue floor plan”. ", None), ("Venue floor plan", UPLOAD),
    ]
    asyncio.run(committee_agenda.handle(settings, envelope(
        user="U2", text=text, files=[IMAGE], ts=STAMP[:-1] + "8")))
    assert "Already" in post.call_args.kwargs["text"]
    assert len(notes.writes) == 1
    assert "[Alex]" not in json.dumps(notes.writes)


@pytest.mark.parametrize("resolved", [
    dict(IMAGE, id="FOTHER"), dict(IMAGE, permalink=UPLOAD.replace("F123", "FOTHER")),
    dict(IMAGE, permalink=UPLOAD.replace("example.slack.com", "other.slack.com")),
    dict(IMAGE, permalink="https://files.slack.com/private"), RuntimeError("unavailable"),
])
def test_inaccessible_upload_falls_back_to_signed_message_only(setup, monkeypatch, resolved):
    _, notes, _, _ = setup
    monkeypatch.setattr(slack_client, "get_file_info", Mock(side_effect=[resolved]))
    asyncio.run(send(envelope(text=ADD + "review the room options", files=[{"id": "F123"}])))
    assert agenda_notion._signature(notes.blocks[1]) == [
        ("[Taylor] Review the room options. ", None), ("Slack request", SOURCE)]


@pytest.mark.parametrize("change", [
    {"subtype": "file_share", "files": []}, {"subtype": "file_share", "files": [{}]},
    {"subtype": "file_share", "files": [IMAGE], "bot_id": "B1"},
    {"subtype": "message_changed", "files": [IMAGE]}, {"type": "message", "files": [IMAGE]},
])
def test_upload_does_not_bypass_signed_mention_gate(change):
    assert not committee_agenda.candidate(configured(), envelope(**change))


def test_unapproved_user_cannot_trigger_metadata_or_summary(setup, monkeypatch):
    settings, notes, _, _ = setup
    lookup = Mock(side_effect=AssertionError)
    monkeypatch.setattr(slack_client, "get_file_info", lookup)
    monkeypatch.setattr(slack_client, "get_display_name", lookup)
    asyncio.run(committee_agenda.handle(settings, envelope(
        user="UOTHER", text=ADD + "consider the proposal " * 8, files=[{"id": "F1"}])))
    lookup.assert_not_called()
    agenda_format.llm.chat.assert_not_awaited()
    assert not notes.calls


def test_only_a_matching_preview_can_describe_a_link(setup):
    _, notes, _, _ = setup
    previews = [{"original_url": "https://other.test", "title": "Unrelated"},
                {"original_url": LINK, "title": "Annual events ballot", "image_url": "https://other.test"}]
    asyncio.run(send(envelope(text=LINK_FIRST, attachments=previews)))
    assert agenda_notion._signature(notes.blocks[1])[:2] == [
        ("[Taylor] Review “Annual events ballot”. ", None), ("Annual events ballot", LINK)]
    assert "other.test" not in json.dumps(notes.writes)


def test_verbose_topic_is_summarised_without_links_or_identity_and_retry_is_stable(setup, tmp_path):
    settings, notes, _, post = setup
    topic = "The venue can hold 150 people. Can we decide whether to book it before Friday?"
    text = ADD + topic + " " + LINK
    agenda_format.llm.chat.side_effect = [
        Mock(content="Decide whether to book the 150-person venue before Friday."), TimeoutError()]
    asyncio.run(send(envelope(text=text, files=[IMAGE])))
    assert agenda_format.llm.chat.await_args.args[0][-1] == {"role": "user", "content": topic}
    assert agenda_notion._signature(notes.blocks[1])[0] == (
        "[Taylor] Decide whether to book the 150-person venue before Friday. ", None)
    asyncio.run(committee_agenda.handle(settings, envelope(
        text=text, files=[IMAGE], user="U2", ts=STAMP[:-1] + "8")))
    assert "Already" in post.call_args.kwargs["text"] and len(notes.writes) == 1
    assert all(len(json.loads(path.read_text())) == 64 for path in tmp_path.glob("*.topic"))


@pytest.mark.parametrize("reply", [
    TimeoutError(), "Discuss a quote. Also visit https://bad.test", "[Alex] Review this.",
    "Review the $500 quote.", "Discuss @everyone", "Review " + "words " * 40,
])
def test_summary_failure_or_unsafe_output_uses_one_local_sentence(setup, reply):
    _, notes, _, _ = setup
    agenda_format.llm.chat.side_effect = [reply if isinstance(reply, Exception) else Mock(content=reply)]
    text = ADD + "Review the venue quote. We also have a floor plan on file."
    asyncio.run(send(envelope(text=text)))
    assert agenda_notion._signature(notes.blocks[1]) == [
        ("[Taylor] Review the venue quote. ", None), ("Slack request", SOURCE)]


@pytest.mark.parametrize("nested", [False, True])
def test_prior_or_manually_enriched_entries_are_not_duplicated(setup, nested):
    settings, notes, _, post = setup
    notes.rows = [page()]
    item = block("bulleted_list_item", "[Taylor] Discuss the event calendar. ")
    item["bulleted_list_item"]["rich_text"].extend([
        {"type": "text", "text": {"content": "Ballot", "link": {"url": LINK}}, "plain_text": "Ballot"},
        {"type": "text", "text": {"content": " · "}, "plain_text": " · "},
        {"type": "mention", "plain_text": "Slack request"},
    ])
    if nested:
        links = block("bulleted_list_item", "")
        links["parent"] = {"type": "block_id", "block_id": item["id"]}
        links["bulleted_list_item"]["rich_text"] = item["bulleted_list_item"]["rich_text"][1:]
        item["bulleted_list_item"]["rich_text"] = item["bulleted_list_item"]["rich_text"][:1]
        item["bulleted_list_item"]["children"] = [links]
    old = block("bulleted_list_item", "venue quote · ")
    old["bulleted_list_item"]["rich_text"].append({
        "type": "text", "text": {"content": "Slack request", "link": {"url": SOURCE + "9"}}})
    notes.blocks = [block("heading_1", "Agenda"), item, old]
    for text in (LINK_FIRST, ADD + "venue quote"):
        asyncio.run(committee_agenda.handle(settings, envelope(text=text)))
        assert "Already" in post.call_args.kwargs["text"] and not notes.writes


def test_changed_attribution_during_readback_cannot_prove_success(setup, monkeypatch):
    _, notes, _, post = setup
    write = agenda_notion._write

    def changed(*args):
        page_id = write(*args)
        notes.blocks[1]["bulleted_list_item"]["rich_text"][0]["text"]["content"] = "[Other] Review it. "
        return page_id

    monkeypatch.setattr(agenda_notion, "_write", changed)
    asyncio.run(send(envelope()))
    assert "couldn't verify" in post.call_args.kwargs["text"]
    assert len(notes.writes) == 1
