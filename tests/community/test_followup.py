"""Offline reminder lifecycle with a simulated scheduler restart."""
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from roo.community.facts import ZONE
from roo.community.followup import FollowUp, ThreadCheck, acknowledge, assess, cancel, request
from roo.community.reminder import Reminder
from roo.community.watch import Access


NOW = datetime(2026, 12, 14, 11, tzinfo=ZONE)
MORNING = NOW.replace(day=15, hour=8)
OWNER = Access("member-a", "member-a", "epoch-1", True, True, True, "private")
CHECK = ThreadCheck("fixture/help", "root-1", "post-3", 2, "dm-a", NOW,
                    complete=True, answered=False, deleted=False)
FRESH = replace(CHECK, checked=MORNING)


def reopen(state):
    return FollowUp(**json.loads(json.dumps(asdict(state))))


class FollowUpTests(unittest.TestCase):
    def setUp(self):
        self.state = request("request-1", OWNER, CHECK, NOW)
        self.assertIsNotNone(self.state)

    def test_reopen_and_lost_review_ack(self):
        state = reopen(self.state)
        self.assertEqual(state.due_day, "2026-12-15")
        self.assertIsNone(assess(state, OWNER, CHECK, NOW).draft)
        first = assess(state, OWNER, FRESH, MORNING)
        self.assertIn("help thread", first.draft.text)
        retry = MORNING + timedelta(minutes=10)
        fresh = replace(FRESH, checked=retry)
        again = assess(reopen(first.state), OWNER, fresh, retry)
        self.assertEqual(first.draft, again.draft)
        self.assertNotIn(first.draft.text, json.dumps(asdict(again.state)))
        self.assertEqual(acknowledge(state, "wrong", OWNER, fresh, retry), state)
        reviewed = acknowledge(state, first.draft.key, OWNER, fresh, retry)
        self.assertEqual(reviewed.status, "reviewed")
        self.assertEqual(acknowledge(reopen(reviewed), first.draft.key, OWNER, fresh, retry), reviewed)
        self.assertIsNone(assess(reviewed, OWNER, fresh, retry).draft)

    def test_access_checks_before_scheduling_and_before_review(self):
        for change in (dict(actor="other"), dict(recipient="other"), dict(grant=""),
                       dict(verified=False), dict(opted_in=False), dict(can_read=False),
                       dict(audience="admin"), dict(audience="public")):
            with self.subTest(change=change):
                denied = replace(OWNER, **change)
                self.assertIsNone(request("req", denied, CHECK, NOW))
                self.assertIsNone(assess(self.state, denied, FRESH, MORNING).draft)
                self.assertNotEqual(acknowledge(self.state, self.state.key, denied,
                                                FRESH, MORNING).status, "reviewed")

    def test_missing_assertions_fail_closed(self):
        self.assertIsNone(request("req", None, CHECK, NOW))
        self.assertIsNone(request("req", OWNER, None, NOW))
        self.assertIsNone(assess(self.state, None, FRESH, MORNING).draft)
        self.assertEqual(cancel(self.state, None), self.state)
        self.assertEqual(acknowledge(self.state, self.state.key, None, FRESH, MORNING), self.state)

    def test_scope_is_bound_to_occurrence(self):
        self.assertEqual(request("request-1", OWNER, CHECK, NOW).key, self.state.key)
        for field in ("room", "thread", "post", "destination"):
            other = replace(CHECK, **{field: "other"})
            self.assertNotEqual(request("request-1", OWNER, other, NOW).key, self.state.key)
            self.assertIsNone(assess(self.state, OWNER, replace(other, checked=MORNING), MORNING).draft)
        for change in (dict(grant="epoch-2"), dict(actor="b", recipient="b")):
            other = replace(OWNER, **change)
            self.assertNotEqual(request("request-1", other, CHECK, NOW).key, self.state.key)
            self.assertIsNone(assess(self.state, other, FRESH, MORNING).draft)

    def test_reject_invalid_metadata_and_unsafe_baseline(self):
        self.assertIsNone(request("copy this member text", OWNER, CHECK, NOW))
        for change in (dict(room=""), dict(thread=""), dict(post=""), dict(destination=""),
                       dict(revision=True), dict(revision=0), dict(complete=False),
                       dict(deleted=True), dict(deleted=None), dict(answered=True),
                       dict(answered=None), dict(checked=NOW.replace(tzinfo=None))):
            self.assertIsNone(request("req", OWNER, replace(CHECK, **change), NOW))

    def test_unknown_state_suppresses_draft_until_refreshed(self):
        for check in (None, CHECK, replace(FRESH, complete=False), replace(FRESH, answered=None),
                      replace(FRESH, deleted=None), replace(FRESH, checked=MORNING.replace(tzinfo=None)),
                      replace(FRESH, checked=MORNING + timedelta(seconds=1)),
                      replace(FRESH, checked=MORNING - timedelta(seconds=60))):
            self.assertIsNone(assess(self.state, OWNER, check, MORNING).draft)
        self.assertIsNone(assess(self.state, OWNER, FRESH, MORNING.replace(tzinfo=None)).draft)
        self.assertIsNotNone(assess(self.state, OWNER, FRESH, MORNING).draft)

    def test_withdrawal_survives_reopen_even_if_an_old_snapshot_returns(self):
        draft = assess(self.state, OWNER, FRESH, MORNING).draft
        for reason, change in [("answered", dict(answered=True)), ("edited", dict(revision=3)),
                               ("deleted", dict(deleted=True, complete=False))]:
            current = replace(FRESH, **change)
            withdrawn = acknowledge(self.state, draft.key, OWNER, current, MORNING)
            self.assertEqual(withdrawn.status, reason)
            self.assertIsNone(assess(reopen(withdrawn), OWNER, FRESH, MORNING).draft)

    def test_answer_before_due_and_revocation_are_final(self):
        answered = assess(self.state, OWNER, replace(CHECK, answered=True), NOW)
        self.assertEqual(answered.state.status, "answered")
        self.assertIsNone(assess(reopen(answered.state), OWNER, FRESH, MORNING).draft)
        for change in (dict(grant="new"), dict(opted_in=False), dict(can_read=False)):
            revoked = assess(self.state, replace(OWNER, **change), None, NOW)
            self.assertEqual(revoked.state.status, "revoked")
            self.assertIsNone(assess(reopen(revoked.state), OWNER, FRESH, MORNING).draft)

    def test_unavailable_authority_is_not_an_explicit_revocation(self):
        for change in (dict(grant=""), dict(can_read=None), dict(opted_in=None)):
            result = assess(self.state, replace(OWNER, **change), FRESH, MORNING)
            self.assertIsNone(result.draft)
            self.assertEqual(result.state, self.state)
            self.assertIsNotNone(assess(result.state, OWNER, FRESH, MORNING).draft)

    def test_owner_only_cancellation_persists(self):
        for change in (dict(actor="b", recipient="b"), dict(grant="wrong"), dict(verified=False),
                       dict(audience="public")):
            self.assertEqual(cancel(self.state, replace(OWNER, **change)), self.state)
        stopped = cancel(self.state, replace(OWNER, can_read=False))
        self.assertEqual(stopped.status, "cancelled")
        self.assertEqual(cancel(reopen(stopped), OWNER), stopped)
        self.assertIsNone(assess(reopen(stopped), OWNER, FRESH, MORNING).draft)

    def test_window_uses_melbourne_calendar_across_daylight_saving(self):
        for day in (datetime(2026, 10, 3, 23, tzinfo=ZONE), datetime(2027, 4, 3, 23, tzinfo=ZONE)):
            at = day.astimezone(timezone.utc)
            state = request("req", OWNER, replace(CHECK, checked=at), at)
            for hour, minute, visible in [(7, 59, False), (8, 0, True), (20, 59, True), (21, 0, False)]:
                local = (day + timedelta(days=1)).replace(hour=hour, minute=minute)
                now = local.astimezone(timezone.utc)
                result = assess(state, OWNER, replace(FRESH, checked=now), now)
                self.assertEqual(bool(result.draft), visible)
            self.assertEqual(result.state.status, "expired")
            self.assertIsNone(assess(reopen(result.state), OWNER, FRESH, MORNING).draft)

    def test_missed_window_is_never_delivered_the_next_day(self):
        later = MORNING + timedelta(days=1)
        result = assess(self.state, OWNER, replace(FRESH, checked=later), later)
        self.assertEqual(result.state.status, "expired")
        self.assertIsNone(result.draft)


class ReminderTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "help.json"
        self.assertTrue(Reminder(self.path).start("req", OWNER, CHECK, NOW))

    def test_retry_reopens_same_occurrence_without_replacing_it(self):
        self.assertTrue(Reminder(self.path).start("req", OWNER, CHECK, NOW))
        self.assertFalse(Reminder(self.path).start("other", OWNER, CHECK, NOW))
        self.assertFalse(Reminder(self.path).start("req", OWNER, FRESH, MORNING))
        draft = Reminder(self.path).inbox(OWNER, FRESH, MORNING)
        self.assertEqual(Reminder(self.path).inbox(OWNER, FRESH, MORNING), draft)
        self.assertNotIn(draft.text, self.path.read_text())
        self.assertFalse(Reminder(self.path).acknowledge("old", OWNER, FRESH, MORNING))
        for _ in range(2):
            self.assertTrue(Reminder(self.path).acknowledge(draft.key, OWNER, FRESH, MORNING))
        self.assertFalse(Reminder(self.path).start("req", OWNER, CHECK, NOW))
        self.assertIsNone(Reminder(self.path).inbox(OWNER, FRESH, MORNING))

    def test_late_answer_at_review_withdraws_the_draft_on_disk(self):
        draft = Reminder(self.path).inbox(OWNER, FRESH, MORNING)
        answered = replace(FRESH, answered=True)
        self.assertFalse(Reminder(self.path).acknowledge(draft.key, OWNER, answered, MORNING))
        self.assertIsNone(Reminder(self.path).inbox(OWNER, FRESH, MORNING))

    def test_restart_after_cancellation_or_consent_loss(self):
        for name in ("cancel", "revoke"):
            path = self.path.with_name(name + ".json")
            self.assertTrue(Reminder(path).start("req", OWNER, CHECK, NOW))
            self.assertFalse(Reminder(path).cancel(replace(OWNER, actor="other")))
            self.assertIsNotNone(Reminder(path).inbox(OWNER, FRESH, MORNING))
            if name == "cancel":
                self.assertTrue(Reminder(path).cancel(OWNER))
            else:
                self.assertIsNone(Reminder(path).inbox(replace(OWNER, can_read=False), None, MORNING))
            self.assertIsNone(Reminder(path).inbox(OWNER, FRESH, MORNING))

    def test_damaged_fixture_does_not_reopen(self):
        self.path.write_text("{")
        self.assertFalse(Reminder(self.path).start("req", OWNER, CHECK, NOW))
        self.assertIsNone(Reminder(self.path).inbox(OWNER, FRESH, MORNING))
        self.assertFalse(Reminder(self.path).cancel(OWNER))
