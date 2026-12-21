"""Author-only Slack snapshots through the offline help reminder planner."""
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from roo.community.facts import ZONE
from roo.community.followup import assess, request
from roo.community.reminder import Reminder
from roo.community.thread_history import SlackThreadBinding, thread_check
from roo.community.watch import Access
from roo.slack_client import ThreadMessages


NOW = datetime(2026, 12, 14, 11, tzinfo=ZONE)
DUE = NOW + timedelta(days=1)
OWNER = Access("UOWNER", "UOWNER", "grant-1", True, True, True, "private")
ROOT = "1797200000.000001"
SCOPE = SlackThreadBinding(
    workspace="TLOCAL", channel="CHELP", thread_ts=ROOT, root_author="UOWNER",
    revision=1, deleted=False, destination="DLOCAL", dm_owner="UOWNER",
    checked=NOW, public=True, verified=True,
    known_bots=frozenset({("UROO", "BROO", "AROO")}),
)
POST = dict(user="UOWNER", ts=ROOT, thread_ts=None, subtype=None,
            bot_id=None, app_id=None, is_bot=False)
REPLY = dict(POST, user="WOTHER", ts="1797200000.000002", thread_ts=ROOT)
BOT = dict(REPLY, user="UROO", is_bot=True, bot_id="BROO", app_id="AROO", subtype="bot_message")


def test_paginated_author_history_through_persisted_reminder(tmp_path, monkeypatch):
    from roo import slack_client

    class SlackDouble:
        replies = []
        fail_page = False

        def conversations_replies(self, **args):
            assert args["channel"] == SCOPE.channel and args["ts"] == ROOT
            if args.get("cursor") == "next":
                if self.fail_page:
                    raise TimeoutError()
                return {"ok": True, "messages": self.replies}
            return {"ok": True, "messages": [dict(POST, text="private fixture sentinel")],
                    "response_metadata": {"next_cursor": "next"}}

    client = SlackDouble()
    monkeypatch.setattr(slack_client, "get_slack_client", lambda: client)
    path = tmp_path / "review.json"

    def check(now):
        rows = slack_client.get_thread_messages(SCOPE.channel, ROOT, authors_only=True)
        assert all("text" not in row for row in rows)
        return thread_check(rows, OWNER, replace(SCOPE, checked=now))

    assert Reminder(path).start("req", OWNER, check(NOW), NOW)
    client.fail_page = True
    assert Reminder(path).inbox(OWNER, check(DUE), DUE) is None
    client.fail_page = False
    client.replies = [BOT]
    draft = Reminder(path).inbox(OWNER, check(DUE), DUE)
    assert draft and "private fixture sentinel" not in path.read_text()
    client.replies = [REPLY]
    assert not Reminder(path).acknowledge(draft.key, OWNER, check(DUE), DUE)
    client.replies = []
    assert Reminder(path).inbox(OWNER, check(DUE), DUE) is None


def test_owner_only_and_verified_bot_keep_private_draft_then_human_withdraws():
    initial = thread_check(ThreadMessages([POST]), OWNER, SCOPE)
    assert (initial.room, initial.thread, initial.post, initial.destination) == (
        "TLOCAL/CHELP", ROOT, ROOT, "TLOCAL/DLOCAL")
    state = request("req-1", OWNER, initial, NOW)
    later = replace(SCOPE, checked=DUE)
    history = ThreadMessages([dict(POST, thread_ts=ROOT), BOT,
                              dict(REPLY, user="UOWNER", ts="1797200000.000003")])
    check = thread_check(history, OWNER, later)
    assert assess(state, OWNER, check, DUE).draft.key == state.key
    history.append(dict(REPLY, ts="1797200000.000004", subtype="thread_broadcast"))
    result = assess(state, OWNER, thread_check(history, OWNER, later), DUE)
    assert result.draft is None and result.state.status == "answered"


def test_authoritative_edit_and_deletion_stop_an_existing_request():
    state = request("req-1", OWNER, thread_check(ThreadMessages([POST]), OWNER, SCOPE), NOW)
    edited = thread_check(ThreadMessages([POST]), OWNER, replace(SCOPE, revision=2, checked=DUE))
    gone = thread_check(ThreadMessages(), OWNER, replace(SCOPE, deleted=True, checked=DUE))
    assert assess(state, OWNER, edited, DUE).state.status == "edited"
    assert assess(state, OWNER, gone, DUE).state.status == "deleted"
    assert request("req-2", OWNER, gone, DUE) is None


@pytest.mark.parametrize("history", [
    None, [POST], ThreadMessages(), ThreadMessages([POST], complete=False),
    ThreadMessages([POST], complete=1), ThreadMessages([REPLY]),
    ThreadMessages([POST, POST]), ThreadMessages([POST, REPLY, REPLY]),
    ThreadMessages([POST, REPLY, None]), ThreadMessages([dict(POST, text="member text")]),
    ThreadMessages([dict(POST, user="UOTHER")]), ThreadMessages([dict(POST, app_id="AMIRROR")]),
    ThreadMessages([dict(POST, thread_ts="1797200001.0")]),
])
def test_requires_complete_authors_only_history_and_exact_root(history):
    assert thread_check(history, OWNER, SCOPE) is None


@pytest.mark.parametrize("change", [
    dict(known_bots=None), dict(known_bots=frozenset({()})),
    dict(known_bots=frozenset({("UOWNER", "BOWNER", "AOWNER")})),
    dict(public=False), dict(verified=False), dict(channel="GPRIVATE"), dict(workspace=""),
    dict(destination="CPUBLIC"), dict(dm_owner="UOTHER"), dict(root_author="UOTHER"),
    dict(thread_ts="1797200001.0"), dict(thread_ts="NaN"), dict(revision=None),
    dict(revision=True), dict(revision=0), dict(deleted=None), dict(deleted=True),
    dict(checked=NOW.replace(tzinfo=None)), dict(checked=NOW.replace(year=2025)),
])
def test_invalid_or_unknown_binding(change):
    assert thread_check(ThreadMessages([POST]), OWNER, replace(SCOPE, **change)) is None


@pytest.mark.parametrize("change", [
    dict(verified=False), dict(recipient="UOTHER"), dict(actor="UOTHER", recipient="UOTHER"),
    dict(grant=""), dict(can_read=None), dict(opted_in=False), dict(audience="public"),
])
def test_current_owner_access_required(change):
    assert thread_check(ThreadMessages([POST]), replace(OWNER, **change), SCOPE) is None


@pytest.mark.parametrize("reply", [
    dict(REPLY, thread_ts=None), dict(REPLY, thread_ts="1797200001.0"),
    dict(REPLY, user=""), dict(REPLY, user="display-name"), dict(REPLY, user="USLACKBOT"),
    dict(REPLY, user="UROO"), dict(REPLY, app_id="AMIRROR"), dict(REPLY, bot_id="BMIRROR"),
    dict(REPLY, subtype="message_deleted"), dict(REPLY, subtype="message_changed"),
    dict(REPLY, subtype="bot_message"), dict(REPLY, subtype="unknown"),
    dict(BOT, user="UBRIDGE"), dict(BOT, app_id="AMIRROR"), dict(BOT, bot_id=None),
    dict(BOT, subtype="message_changed"), dict(REPLY, is_bot=None),
    {k: v for k, v in REPLY.items() if k != "is_bot"},
])
def test_unclear_identity_and_noncanonical_replies_fail_closed(reply):
    assert thread_check(ThreadMessages([POST, reply]), OWNER, SCOPE) is None


@pytest.mark.parametrize("ts", [None, "", -1, "NaN", "1e9", "1797200000.0000001",
                                "1797200000.000000", ROOT, "9999999999.0"])
def test_bad_timestamps_cannot_be_used_as_reply_evidence(ts):
    assert thread_check(ThreadMessages([POST, dict(REPLY, ts=ts)]), OWNER, SCOPE) is None
