import multiprocessing
import unittest
from dataclasses import replace
from datetime import timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from roo.community.facts import quiet
from roo.community.replay import NOW, SELF, SOURCE
from roo.community.watch import Watch

DAY = timedelta(days=1)
EDIT = replace(SOURCE, registration=SOURCE.registration + DAY, version=2)
NEW = replace(EDIT, registration=EDIT.registration + DAY, version=3)
DENIALS = [replace(SELF, **fields) for fields in (
    dict(verified=False), dict(opted_in=False), dict(can_read=False),
    dict(actor="other"), dict(recipient="other"), dict(audience="public"),
    dict(audience="admin"), dict(grant=""))]


def run_worker(path, operation, args, ready, outcomes):
    ready.wait(timeout=15)
    outcomes.put(getattr(Watch(path), operation)(*args))


class WatchTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "state.json"

    @property
    def worker(self):
        return Watch(self.path)

    def start(self):
        self.assertEqual(self.worker.start("req", SELF, (SOURCE,), NOW), "watching")

    def change(self):
        self.start()
        self.assertEqual(self.worker.observe("edit", SELF, (EDIT,), NOW), "pending")
        draft = self.worker.inbox(SELF, (EDIT,), NOW)
        self.assertIn("08 Jan 2027", draft.text)
        self.assertIn("09 Jan 2027", draft.text)
        return draft

    def test_opt_in_required(self):
        for denied in DENIALS:
            self.assertEqual(self.worker.start("req", denied, (SOURCE,), NOW), "denied")
        self.assertFalse(self.path.exists())

    def test_start_retry_and_owner_binding(self):
        draft = self.change()
        self.assertEqual(self.worker.start("req", SELF, (SOURCE,), NOW), "already watching")
        other = replace(SELF, actor="b", recipient="b")
        self.assertEqual(self.worker.start("req", other, (SOURCE,), NOW), "unavailable")
        self.assertEqual(self.worker.cancel(other), "denied")
        self.assertEqual(self.worker.inbox(SELF, (EDIT,), NOW), draft)

    def test_cannot_disclose_or_modify_after_revocation(self):
        draft = self.change()
        for denied in DENIALS + [replace(SELF, grant="new-consent")]:
            self.assertIsNone(self.worker.inbox(denied, (EDIT,), NOW))
            self.assertFalse(self.worker.acknowledge(draft.key, denied, (EDIT,), NOW))
            self.assertEqual(self.worker.observe("x", denied, (NEW,), NOW), "denied")

    def test_sponsor_only(self):
        self.start()
        sponsor = replace(SOURCE, sponsor=SOURCE.sponsor+DAY, version=2)
        self.assertEqual(self.worker.observe("s", SELF, (sponsor,), NOW), "unchanged")
        self.assertIsNone(self.worker.inbox(SELF, (sponsor,), NOW))

    def test_cosmetic_update_preserves_review_key(self):
        draft = self.change()
        sponsor = replace(EDIT, sponsor=EDIT.sponsor+DAY, version=3)
        self.worker.observe("s", SELF, (sponsor,), NOW)
        current = self.worker.inbox(SELF, (sponsor,), NOW)
        self.assertEqual(current, draft)
        self.assertIn("programme v2", current.text)
        self.assertIn(EDIT.source_id, current.text)
        self.assertNotIn(SELF.grant, current.key)
        self.assertTrue(self.worker.acknowledge(draft.key, SELF, (sponsor,), NOW))

    def test_reordered_events(self):
        draft = self.change()
        self.assertEqual(self.worker.observe("edit", SELF, (EDIT,), NOW), "duplicate")
        self.assertEqual(self.worker.observe("prior", SELF, (SOURCE,), NOW), "out of order")
        self.assertEqual(self.worker.inbox(SELF, (EDIT,), NOW), draft)

    def test_collision_quarantine(self):
        self.change()
        bad = replace(EDIT, registration=SOURCE.registration)
        self.assertEqual(self.worker.observe("edit", SELF, (bad,), NOW), "event collision")
        self.assertEqual(self.worker.observe("other", SELF, (bad,), NOW), "version collision")
        self.assertIsNone(self.worker.inbox(SELF, (EDIT,), NOW))
        self.worker.observe("fixed", SELF, (NEW,), NOW)
        self.assertIsNotNone(self.worker.inbox(SELF, (NEW,), NOW))

    def test_recheck_before_read(self):
        draft = self.change()
        for rows in [(), (NEW,), (EDIT, NEW), (replace(EDIT, public_verified=False),),
                     (replace(EDIT, checked=NOW-DAY),), (replace(EDIT, edition="other"),)]:
            self.assertIsNone(self.worker.inbox(SELF, rows, NOW))
            self.assertFalse(self.worker.acknowledge(draft.key, SELF, rows, NOW))

    def test_retraction(self):
        self.change()
        original = replace(SOURCE, version=3)
        self.worker.observe("undo", SELF, (original,), NOW)
        self.assertIsNone(self.worker.inbox(SELF, (original,), NOW))

    def test_lost_ack_and_stale_retry(self):
        draft = self.change()
        self.worker.acknowledge(draft.key, SELF, (EDIT,), NOW)
        self.assertIsNone(self.worker.inbox(SELF, (EDIT,), NOW))
        self.worker.observe("next", SELF, (NEW,), NOW)
        self.assertTrue(self.worker.acknowledge(draft.key, SELF, (NEW,), NOW))
        current = self.worker.inbox(SELF, (NEW,), NOW)
        self.assertNotEqual(current.key, draft.key)
        self.assertIn("09 Jan", current.text)

    def test_coalesce_unreviewed_changes(self):
        draft = self.change()
        self.worker.observe("next", SELF, (NEW,), NOW)
        self.assertFalse(self.worker.acknowledge(draft.key, SELF, (NEW,), NOW))
        current = self.worker.inbox(SELF, (NEW,), NOW)
        self.assertIn("08 Jan", current.text)
        self.assertIn("10 Jan", current.text)

    def test_stop_survives_restart(self):
        draft = self.change()
        self.assertEqual(self.worker.cancel(replace(SELF, opted_in=False)), "cancelled")
        self.assertFalse(self.worker.acknowledge(draft.key, SELF, (EDIT,), NOW))
        self.assertIsNone(self.worker.inbox(SELF, (EDIT,), NOW))
        self.assertEqual(self.worker.observe("next", SELF, (NEW,), NOW), "denied")
        self.assertEqual(self.worker.start("req", SELF, (SOURCE,), NOW), "unavailable")

    def test_closed_client(self):
        self.start()
        night = NOW.replace(hour=21)
        edit = replace(EDIT, checked=night)
        self.worker.observe("night", SELF, (edit,), night)
        self.assertIsNone(self.worker.inbox(SELF, (edit,), night))
        wake = night + timedelta(hours=11)
        self.assertIsNone(self.worker.inbox(SELF, (edit,), wake))
        self.assertIsNotNone(self.worker.inbox(SELF, (replace(edit, checked=wake),), wake))

    def test_zone_boundaries(self):
        for hour, expected in [(7, True), (8, False), (20, False), (21, True)]:
            self.assertEqual(quiet(NOW.replace(hour=hour).astimezone(timezone.utc)), expected)

    def test_start_retry_cannot_leave_a_superseded_draft_visible(self):
        self.change()
        self.assertEqual(self.worker.start("req", SELF, (NEW,), NOW), "already watching")
        self.assertIsNone(self.worker.inbox(SELF, (EDIT,), NOW))
        self.assertEqual(self.worker.observe("new", SELF, (NEW,), NOW), "pending")

    def test_partial_record_neither_discloses_nor_reinitialises(self):
        self.path.write_text('{"format":1,"cancelled":false}')
        self.assertIsNone(self.worker.inbox(SELF, (SOURCE,), NOW))
        self.assertEqual(self.worker.start("req", SELF, (SOURCE,), NOW), "unavailable")
        self.assertEqual(self.path.read_text(), '{"format":1,"cancelled":false}')

    def test_verified_denial_fences_old_consent_after_restart(self):
        for operation in ("observe", "inbox", "acknowledge", "start"):
            for reason in ("opted_in", "can_read"):
                with self.subTest(operation=operation, reason=reason):
                    self.path = self.path.with_name(operation + reason + ".json")
                    draft = self.change()
                    denied = replace(SELF, **{reason: False})
                    args = {"observe": ("later",), "inbox": (), "acknowledge": (draft.key,),
                            "start": ("req",)}[operation]
                    getattr(self.worker, operation)(*args, denied, (), NOW)
                    self.assertIsNone(self.worker.inbox(SELF, (EDIT,), NOW))
                    self.assertFalse(self.worker.acknowledge(draft.key, SELF, (EDIT,), NOW))
                    self.assertEqual(self.worker.observe("later", SELF, (NEW,), NOW), "denied")
                    self.assertEqual(self.worker.start("req", SELF, (SOURCE,), NOW), "unavailable")

    def test_outage_or_wrong_identity_cannot_revoke_or_advance_watch(self):
        draft = self.change()
        for fields in [dict(verified=False, opted_in=False), dict(can_read=None),
                       dict(opted_in=None), dict(grant="other", opted_in=False),
                       dict(recipient="other", can_read=False), dict(actor="other", can_read=False),
                       dict(audience="public", opted_in=False)]:
            with self.subTest(fields=fields):
                access = replace(SELF, **fields)
                self.assertIsNone(self.worker.inbox(access, (NEW,), NOW))
                self.assertEqual(self.worker.observe("next", access, (NEW,), NOW), "denied")
                self.assertFalse(self.worker.acknowledge(draft.key, access, (NEW,), NOW))
                self.assertEqual(self.worker.inbox(SELF, (EDIT,), NOW), draft)

    def test_superseding_recheck_blocks_older_snapshot_until_observed(self):
        for source in ("inbox", "acknowledge"):
            with self.subTest(source=source):
                self.path = self.path.with_name(source + ".json")
                draft = self.change()
                if source == "inbox":
                    self.assertIsNone(self.worker.inbox(SELF, (NEW,), NOW))
                else:
                    self.assertFalse(self.worker.acknowledge(draft.key, SELF, (NEW,), NOW))
                self.assertIsNone(self.worker.inbox(SELF, (EDIT,), NOW))
                self.assertFalse(self.worker.acknowledge(draft.key, SELF, (EDIT,), NOW))
                self.assertIsNone(self.worker.inbox(SELF, (NEW,), NOW))
                self.assertEqual(self.worker.observe("new", SELF, (NEW,), NOW), "pending")
                self.assertIn("10 Jan", self.worker.inbox(SELF, (NEW,), NOW).text)

    def test_conflicting_closed_or_ambiguous_newer_reports_require_newer_repair(self):
        closed_now = SOURCE.registration + timedelta(minutes=1)
        closed = replace(NEW, checked=closed_now, registration=SOURCE.registration)
        still_open = replace(NEW, registration=NEW.registration + DAY, checked=closed_now)
        for operation in ("observe", "inbox", "acknowledge"):
            for case, rows, now in [
                ("conflict", (NEW, replace(NEW, sponsor=NEW.sponsor + DAY)), NOW),
                ("ambiguous", (replace(NEW, registration=None),), NOW),
                ("closed", (closed,), closed_now),
            ]:
                with self.subTest(operation=operation, case=case):
                    self.path = self.path.with_name(operation + case + ".json")
                    draft = self.change()
                    args = {"observe": ("later",), "inbox": (), "acknowledge": (draft.key,)}[operation]
                    getattr(self.worker, operation)(*args, SELF, rows, now)
                    old = replace(EDIT, checked=now)
                    self.assertIsNone(self.worker.inbox(SELF, (old,), now))
                    self.assertFalse(self.worker.acknowledge(draft.key, SELF, (old,), now))
                    self.assertEqual(self.worker.observe("retry", SELF, (still_open,), closed_now),
                                     "quarantined")
                    repair = replace(still_open, version=4)
                    self.assertEqual(self.worker.observe("repair", SELF, (repair,), closed_now), "pending")
                    self.assertIn("programme v4", self.worker.inbox(SELF, (repair,), closed_now).text)

    def test_newer_evidence_seen_during_quiet_hours_still_invalidates(self):
        draft = self.change()
        night = NOW.replace(hour=21)
        self.assertIsNone(self.worker.inbox(SELF, (replace(NEW, checked=night),), night))
        wake = night + timedelta(hours=11)
        old = replace(EDIT, checked=wake)
        self.assertIsNone(self.worker.inbox(SELF, (old,), wake))
        self.assertFalse(self.worker.acknowledge(draft.key, SELF, (old,), wake))
        report = replace(NEW, checked=wake)
        self.assertEqual(self.worker.observe("current", SELF, (report,), wake), "pending")
        self.assertIn("10 Jan", self.worker.inbox(SELF, (report,), wake).text)

    def test_old_acknowledgement_cannot_hide_newer_evidence(self):
        first = self.change()
        self.assertTrue(self.worker.acknowledge(first.key, SELF, (EDIT,), NOW))
        self.worker.observe("next", SELF, (NEW,), NOW)
        conflict = replace(NEW, sponsor=NEW.sponsor + DAY)
        self.assertFalse(self.worker.acknowledge(first.key, SELF, (conflict,), NOW))
        self.assertIsNone(self.worker.inbox(SELF, (NEW,), NOW))
        fixed = replace(NEW, version=4)
        self.assertEqual(self.worker.observe("repair", SELF, (fixed,), NOW), "pending")
        self.assertIn("programme v4", self.worker.inbox(SELF, (fixed,), NOW).text)

    def test_untrusted_or_expired_input_cannot_poison_the_last_good_revision(self):
        draft = self.change()
        for row in (replace(NEW, public_verified=False), replace(NEW, source_id="another"),
                    replace(NEW, edition="other"), replace(NEW, checked=NOW-DAY),
                    replace(NEW, checked=NOW+DAY), replace(NEW, version=True), None):
            self.assertIsNone(self.worker.inbox(SELF, (row,), NOW))
            self.assertFalse(self.worker.acknowledge(draft.key, SELF, (row,), NOW))
            self.assertEqual(self.worker.inbox(SELF, (EDIT,), NOW), draft)

    def test_malformed_inputs_and_missing_state_fail_closed(self):
        self.assertIsNone(self.worker.inbox(SELF, (SOURCE,), NOW))
        self.assertFalse(self.worker.acknowledge("anything", SELF, (SOURCE,), NOW))
        for bad in ([], 1, "", None, "  "):
            self.assertEqual(self.worker.start(bad, SELF, (SOURCE,), NOW), "denied")
        draft = self.change()
        for bad in ([], 1, "", None, "  "):
            self.assertEqual(self.worker.observe(bad, SELF, (NEW,), NOW), "missing event")
        for now in (None, 0, NOW.replace(tzinfo=None)):
            self.assertIsNone(self.worker.inbox(SELF, (EDIT,), now))
            self.assertFalse(self.worker.acknowledge(draft.key, SELF, (EDIT,), now))
            self.assertEqual(self.worker.observe("bad", SELF, (NEW,), now), "unknown clock")
        self.assertEqual(self.worker.inbox(SELF, (EDIT,), NOW), draft)
        self.path.write_text("{truncated")
        self.assertIsNone(self.worker.inbox(SELF, (EDIT,), NOW))
        self.assertEqual(self.worker.start("req", SELF, (SOURCE,), NOW), "unavailable")

    def race(self, *calls):
        ctx = multiprocessing.get_context("spawn")
        ready = ctx.Barrier(len(calls))
        results = ctx.Queue()
        workers = [ctx.Process(target=run_worker, args=(self.path, name, args, ready, results))
                   for name, args in calls]
        try:
            for worker in workers:
                worker.start()
            outcomes = [results.get(timeout=20) for _ in workers]
            for worker in workers:
                worker.join(timeout=5)
                self.assertEqual(worker.exitcode, 0)
            return outcomes
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
            results.close()

    def test_two_local_processes_accept_the_same_event_once(self):
        self.start()
        call = ("observe", ("edit", SELF, (EDIT,), NOW))
        self.assertCountEqual(self.race(call, call), ["duplicate", "pending"])
        draft = self.worker.inbox(SELF, (EDIT,), NOW)
        ack = ("acknowledge", (draft.key, SELF, (EDIT,), NOW))
        self.assertEqual(self.race(ack, ack), [True, True])
        self.assertIsNone(self.worker.inbox(SELF, (EDIT,), NOW))

    def test_concurrent_cancel_and_new_event_cannot_restore_a_watch(self):
        self.change()
        self.assertIn("cancelled", self.race(("observe", ("new", SELF, (NEW,), NOW)),
                                             ("cancel", (SELF,))))
        self.assertIsNone(self.worker.inbox(SELF, (NEW,), NOW))
        self.assertEqual(self.worker.observe("retry", SELF, (NEW,), NOW), "denied")
