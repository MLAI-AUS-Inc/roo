"""Only a verified original may be formatted as a local source."""

from dataclasses import replace
from unittest import TestCase

from roo.community.citations import cited_answer
from roo.request_context import EvidenceTurn, RequestContext

URL = "https://team.slack.com/archives/C123/p1700000000000001"
TURN = EvidenceTurn("U1", "1700000000.000001", "Friday", "room_recall", source_url=URL)


class SourceLinks(TestCase):
    def check(self, reply, turn=TURN, channel="C123"):
        return cited_answer(reply, "Which day?", RequestContext(channel_id=channel, evidence=(turn,)), ())

    def test_only_known_targets_survive_and_labels_are_application_owned(self):
        for source in (f"[earlier message]({URL})", f"<{URL}|<!here>>", f"<{URL}|other>", URL):
            reply = self.check("Friday. " + source)
            if "<!here>" in source:
                self.assertNotIn("<!here>", reply)
                self.assertNotIn(URL, reply)
            else:
                self.assertEqual(reply, f"Friday. <{URL}|Source>")

    def test_redirects_and_lookalikes_are_still_blocked(self):
        for reply in (
            f"Friday. {URL}0",
            f"Friday. <{URL}?cid=C999|Source>",
            f"Friday. {URL} https://evil.slack.com/archives/C4/p1700000000000001",
            f"Post it in #admin. [source]({URL})",
            f"Friday. [{URL}](https://evil.example)",
            f"Friday. {URL}/another",
        ):
            self.assertNotIn(URL, self.check(reply))
            self.assertNotIn("#admin", self.check(reply))

    def test_ordinary_text_and_incorrectly_attributed_urls_cannot_bypass_policy(self):
        for turn in (
            replace(TURN, provenance="slack_thread"),
            replace(TURN, timestamp="150.0"),
            replace(TURN, source_url=None),
            replace(TURN, source_url=URL + "1"),
        ):
            self.assertNotIn(URL, self.check(f"Friday. {URL}", turn))
        self.assertNotIn(URL, self.check(f"Friday. {URL}", channel="C456"))
