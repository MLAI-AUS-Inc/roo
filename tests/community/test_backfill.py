"""Synthetic Slack pages only. The client has no posting or inference methods."""

from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from roo.community import intake
from roo.community.backfill import backfill_page, restore_after_rejoin
from roo.community.recall import RoomRecall


KEY = "T1:C1"
SINCE = "90000.000000"
ROOT = "91000.000001"
REPLY = "91001.000001"


def msg(ts=ROOT, **kw):
    return dict(dict(ts=ts, type="message", text="original venue", user="UA"), **kw)


def page(*rows, cursor=""):
    return dict(ok=True, messages=list(rows), response_metadata={"next_cursor": cursor})


def members(*ids, cursor=""):
    return dict(ok=True, members=list(ids), response_metadata={"next_cursor": cursor})


class BackfillTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = SimpleNamespace(
            ROO_SURFACE="public",
            ROO_ROOM_TEAM_ID="T1",
            ROO_ROOM_CHANNEL_IDS="C1,C2",
            ROO_ROOM_ALL_PUBLIC=False,
            ROO_ROOM_HISTORY_ENABLED=True,
            ROO_ROOM_RETENTION_DAYS=1,
            ROO_ROOM_STATE_DIR=tmp.name,
        )
        self.store = intake.archive(self.settings)
        self.now = 100000
        self.store.clock = lambda: self.now
        self.client = Mock(
            spec=[
                "auth_test",
                "conversations_info",
                "conversations_members",
                "conversations_history",
                "conversations_replies",
            ]
        )
        self.client.auth_test.return_value = dict(ok=True, user_id="UROO", bot_id="B1", team_id="T1")
        self.channel = dict(
            id="C1",
            is_channel=True,
            is_private=False,
            is_shared=False,
            is_archived=False,
            is_member=True,
            name="demo",
        )
        self.client.conversations_info.return_value = dict(ok=True, channel=self.channel)
        self.client.conversations_members.return_value = members("UROO", "UA", "UB")
        self.client.conversations_history.return_value = page(msg())
        for name, result in [("get_slack_client", self.client), ("get_bot_user_id", "UROO")]:
            p = patch("roo.slack_client." + name, return_value=result)
            p.start()
            self.addCleanup(p.stop)
        intake._seen.clear()
        self.addCleanup(intake._seen.clear)

    def run_page(self, key=KEY, since=SINCE, restart=False):
        return backfill_page(self.settings, approved_room=key, since_ts=since, restart=restart)

    def rows(self):
        return self.store.recent(KEY, before_ts="110000.0")

    def test_restarts_preserve_both_channel_and_reply_cursors_and_frozen_window(self):
        history, replies = self.client.conversations_history, self.client.conversations_replies
        history.side_effect = [
            page(msg(reply_count=2), cursor="channel-2"),
            page(msg("90900.0", user="UROO", bot_id="B1")),
        ]
        replies.side_effect = [
            page(msg(), msg(REPLY, user="UB", thread_ts=ROOT), cursor="thread-2"),
            page(msg("91003.0", thread_ts=ROOT, edited={"ts": "91004.0"})),
        ]
        for done in [False, False, False, True]:
            self.assertEqual(self.run_page(), {"done": done, "written": 1})
            self.now += 1
            intake._index.cache_clear()
            self.store = intake.archive(self.settings)
            self.store.clock = lambda: self.now
        self.assertEqual(self.run_page(), {"done": True, "written": 0})
        self.assertEqual([c.kwargs["cursor"] for c in history.call_args_list], ["", "channel-2"])
        self.assertEqual([c.kwargs["cursor"] for c in replies.call_args_list], ["", "thread-2"])
        for call in history.call_args_list + replies.call_args_list:
            self.assertEqual(
                (call.kwargs["channel"], call.kwargs["latest"], call.kwargs["oldest"]),
                ("C1", "100000.000000", SINCE),
            )
        rows = self.rows()
        self.assertEqual([r["user"] for r in rows], ["UROO", "UA", "UB", "UA"])
        self.assertEqual(rows[0]["role"], "roo")
        self.assertEqual(rows[-1]["revision"], "91004.0")
        self.assertEqual(rows[-1]["thread_ts"], ROOT)
        self.assertEqual(rows[1]["canonical_id"], f"slack:{KEY}:{ROOT}")
        checkpoint = next(self.store.directory.glob("import-*.json")).read_text()
        self.assertNotIn("original venue", checkpoint)

    def test_current_members_only_excludes_external_bot_content_and_unapproved_times(self):
        self.client.conversations_members.side_effect = [
            members("UROO", cursor="more"),
            members("UA", "UB", "USLACKBOT"),
        ]
        self.client.conversations_history.return_value = page(
            msg(),
            msg("91003.0", user="UFORMER"),
            msg("91004.0", user="UB", app_id="A1"),
            msg("91005.0", user="UB", bot_id="B"),
            msg("91006.0", user="USLACKBOT"),
            msg("91007.0", user="UB", is_bot=True),
            msg("91008.0", user="UB", hidden=True),
            msg("89999.9"),
            msg("100001.0"),
        )
        self.assertEqual(self.run_page()["written"], 1)
        self.assertEqual([r["ts"] for r in self.rows()], [ROOT])
        self.assertEqual(self.client.conversations_members.call_args.kwargs["cursor"], "more")

    def test_scope_and_expired_window_rejected_before_remote_access(self):
        for key in ["T2:C1", "T1:C3", "T1:G1", "T1:D1", "T1:*", "T1:C1:C2", "T1:C1,C2"]:
            with self.assertRaises((PermissionError, ValueError)):
                self.run_page(key)
        for since in ["1.0", "100001.0", "invalid", None]:
            with self.assertRaises((PermissionError, ValueError)):
                self.run_page(since=since)
        self.settings.ROO_ROOM_HISTORY_ENABLED = False
        with self.assertRaises(PermissionError):
            self.run_page()
        self.assertEqual(self.client.mock_calls, [])

    def test_wrong_identity_or_private_channel_is_never_read(self):
        self.client.auth_test.return_value["team_id"] = "T2"
        with self.assertRaises(PermissionError):
            self.run_page()
        self.channel["is_private"] = True
        with self.assertRaises(PermissionError):
            self.run_page()
        self.client.conversations_history.assert_not_called()

    def test_missing_or_repeated_cursors_never_skip_a_page(self):
        history = self.client.conversations_history
        history.side_effect = [
            page(msg(), cursor="next"),
            dict(ok=True, messages=[msg(REPLY)], has_more=True),
            page(msg(REPLY), cursor="next"),
            TimeoutError(),
            page(msg(REPLY)),
        ]
        self.assertFalse(self.run_page()["done"])
        for error in [ValueError, ValueError, TimeoutError]:
            with self.assertRaises(error):
                self.run_page()
            self.assertEqual(len(self.rows()), 1)
        self.assertTrue(self.run_page()["done"])
        self.assertEqual([c.kwargs["cursor"] for c in history.call_args_list], [""] + ["next"] * 4)

    def test_incomplete_membership_or_foreign_channel_fails_closed(self):
        self.client.conversations_members.side_effect = [
            members("UA"),
            dict(ok=True, members=["UROO", "UA"]),
            members("UROO", "UA"),
        ]
        with self.assertRaises(PermissionError):
            self.run_page()
        with self.assertRaises(ValueError):
            self.run_page()
        self.client.conversations_history.return_value = page(msg(channel="C2"))
        with self.assertRaises(ValueError):
            self.run_page()
        self.assertFalse(self.rows())

    def test_midflight_edits_deletions_suppression_and_revocation_win(self):
        other = RoomRecall(self.store.directory, retention_seconds=86400, clock=self.store.clock)

        def race(**kwargs):
            other.upsert(
                KEY,
                ts=ROOT,
                author="UA",
                text="revised venue",
                revision="91030.0",
                canonical_id=f"slack:{KEY}:{ROOT}",
            )
            other.delete(KEY, ts=REPLY)
            other.forget(KEY, author="UB")
            return page(msg(), msg(REPLY), msg("91007.0", user="UB"))

        self.client.conversations_history.side_effect = race
        self.assertEqual(self.run_page()["written"], 0)
        self.assertEqual([r["text"] for r in self.rows()], ["revised venue"])

        def revoke(**kwargs):
            other.revoke(KEY)
            return page(msg())

        self.client.conversations_history.side_effect = revoke
        with self.assertRaises(PermissionError):
            self.run_page(restart=True)
        self.assertFalse(self.rows())
        self.client.reset_mock()
        with self.assertRaises(PermissionError):
            self.run_page()
        self.assertFalse(self.client.mock_calls)

    def test_verified_rejoin_only_reopens_new_messages_and_preserves_opt_out(self):
        self.store.forget(KEY, author="UB")
        self.client.conversations_info.side_effect = [
            dict(ok=True, channel=self.channel),
            dict(ok=True, channel=dict(self.channel, is_member=False)),
        ]
        with self.assertRaises(PermissionError):
            self.run_page()
        self.assertFalse(self.rows())
        self.client.conversations_info.side_effect = None
        self.now += 10
        since = restore_after_rejoin(self.settings, approved_room=KEY)
        self.assertEqual(since, "100010.000000")
        self.now += 10
        with self.assertRaises(PermissionError):
            self.run_page()
        self.client.conversations_history.return_value = page(
            msg(), msg("100012.0", user="UB"), msg("100013.0")
        )
        self.assertEqual(self.run_page(since=since)["written"], 1)
        self.assertEqual([r["ts"] for r in self.rows()], ["100013.0"])
        with self.assertRaises(PermissionError):
            restore_after_rejoin(self.settings, approved_room=KEY)

    def test_failure_between_archive_commit_and_checkpoint_is_replay_safe(self):
        self.client.conversations_history.side_effect = [
            page(msg(), cursor="two"),
            page(msg(REPLY)),
            page(msg(REPLY)),
        ]
        self.run_page()
        with patch("roo.community.backfill.save", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.run_page()
        self.assertEqual(self.run_page(), {"done": True, "written": 0})
        self.assertEqual(len(self.rows()), 2)
        with self.assertRaises(ValueError):
            self.run_page(since="90500.0")
        self.assertEqual(self.client.conversations_history.call_count, 3)

    def test_removed_root_is_not_read_again_between_history_and_replies(self):
        self.client.conversations_history.return_value = page(msg(reply_count=3))
        self.assertFalse(self.run_page()["done"])
        self.store.forget(KEY, author="UA")
        self.assertEqual(self.run_page(), {"done": True, "written": 0})
        self.client.conversations_replies.assert_not_called()
        self.assertFalse(self.rows())

    def test_revocation_during_rejoin_wins(self):
        self.store.revoke(KEY)
        self.now += 1

        def verify(**kwargs):
            self.now += 1
            self.store.revoke(KEY)
            return dict(ok=True, channel=self.channel)

        self.client.conversations_info.side_effect = verify
        with self.assertRaises(PermissionError):
            restore_after_rejoin(self.settings, approved_room=KEY)
        self.assertFalse(self.store.upsert(KEY, ts="100004.0", author="UA", text="still closed"))

    def test_expired_window_rejects_resume_without_fetching_another_page(self):
        self.client.conversations_history.return_value = page(msg(), cursor="more")
        self.assertFalse(self.run_page()["done"])
        self.now += 86400
        with self.assertRaises(PermissionError):
            self.run_page()
        self.client.conversations_history.assert_called_once()
        self.assertFalse(self.rows())
