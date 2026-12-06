"""Check the deployed classifier or request admin review of one verified Slack root."""

import argparse
import asyncio
import re

from roo import event_photos, slack_client
from roo.config import get_settings


async def check(root_ts: str, submit: bool):
    if not re.fullmatch(r"[0-9]{10}\.[0-9]{6}", root_ts):
        raise ValueError("Expected a Slack message timestamp")
    settings = get_settings()
    team, channel = settings.EVENT_PHOTO_SLACK_TEAM_ID, settings.EVENT_PHOTO_SLACK_CHANNEL_ID
    if not event_photos.in_channel(settings, team, channel):
        raise ValueError("Public Roo event reviews must be enabled")
    root = await asyncio.to_thread(slack_client.get_message, channel, root_ts, raise_on_error=True)
    if not root or root.get("ts") != root_ts or root.get("thread_ts", root_ts) != root_ts or not event_photos.is_member_message(root):
        raise ValueError("Expected a native member's root post in the configured channel")

    if submit:
        # Only the event-review handler is reachable here. Operator verifies any refund first.
        await event_photos.handle_message({**root, "channel": channel}, settings, team)
        receipt = event_photos.rewards_for(settings).threads.read(root_ts.replace(".", "_"))
        if not receipt or not receipt.get("review_ts"):
            raise RuntimeError("No event-recap review was created")
        print("Confirmed event-recap review", receipt["review_ts"])
        print("Pending engagement confirmations:", len(receipt["pending"]))
    else:
        saved = event_photos.rewards_for(settings).routes.read(root_ts.replace(".", "_"))
        print("Stored route:", saved.get("kind") if saved else "none")
        verdict = await event_photos.classify_root(root["text"], root_ts)
        print("Caption:", verdict)
        if verdict in event_photos.PREVIEW_ELIGIBLE_ROUTES:
            preview = await event_photos.linked_preview(root)
            if preview:
                _, excerpt = preview
                preview_verdict = await event_photos.boost_intent.classify(
                    event_photos.caption_text(root["text"]), root_ts, preview=excerpt
                )
                if preview_verdict == "mlai_recap":
                    verdict = preview_verdict
                print("Matched Slack preview: yes")
        print("Observed post:", verdict)
        cases = [
            ("Please promote my startup's new product launch! https://example.org/post", "promotion"),
            ("Here's my recap of an unrelated local tennis club match. https://example.org/post", "other_event"),
            ("https://example.org/post", "unclear"),
        ]
        for text, expected in cases:
            verdict = await event_photos.classify_root(text, root_ts)
            print(f"{expected} example: {verdict}")
            if verdict != expected:
                raise RuntimeError("Unexpected classifier decision")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root_ts")
    parser.add_argument("--request-review", action="store_true")
    args = parser.parse_args()
    asyncio.run(check(args.root_ts, args.request_review))
