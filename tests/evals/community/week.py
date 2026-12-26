"""Offline structural exercise with a fixed clock and an invented week of conversations.

From roo-standalone run python -B ../tests/evals/community/week.py. Every incoming
turn enters RoomRecall. Only selected turns run the participation policy. A
scripted tool response reads the real evidence packet. Delivery and the check
for a later human reply use the temporary archive as a synthetic platform.
This measures neither model quality, production throughput nor live delivery.
"""

import asyncio
from collections import Counter
from contextlib import redirect_stdout
from datetime import datetime
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "roo-standalone"))

from roo.community.delivery import participate
from roo.community.facts import ZONE
from roo.community.history import _retrieve
from roo.community.participation import Conversation
from roo.community.recall import RoomRecall


ROOM = "TTEST:CBUILDERS"
BOT = "UROO"
START = int(datetime(2026, 12, 14, tzinfo=ZONE).timestamp())
MINUTES = 24 * 60


def ts(seconds):
    return f"{seconds:.6f}"


def message(at, author, text, root=None):
    return dict(
        ts=ts(at),
        thread_ts=root or ts(at),
        author=author,
        text=text,
        canonical_id=f"slack:{ROOM}:{ts(at)}",
        role="roo" if author == BOT else "member",
    )


def background(minute):
    """Seed seven separate projects on Monday, then interleave unrelated threads."""
    at = START + minute * 60
    if minute < 14:
        project = f"Banksia{minute // 2}"
        if minute % 2:
            return message(at, "U001", f"Correction for {project}. Use the east door.", ts(at - 60))
        return message(at, "U000", f"{project} may use the west door.")
    topics = ("Sensor readings", "Demo notes", "Circuit layout", "Studio lighting", "Board sizes")
    return message(
        at,
        f"U{minute % 128:03}",
        f"{topics[minute % len(topics)]} for build {minute}",
        ts(at - (minute % 12) * 60),
    )


def scenarios(day):
    """Minute, case, message and optional thread root minute for each decision."""
    name = f"Banksia{day}"
    return (
        (390, "overnight", f"Which door for {name}?", None),
        (480, "tag", f"<@UROO> Which door for {name}?", None),
        (481, "followup", "Even if I bring a trolley?", 480),
        (510, "reference", f"Roo, which door for {name}?", None),
        (530, "aside", "I mentioned the project to Roo yesterday.", None),
        (555, "interrupted", f"Which door for {name}?", None),
        (580, "help", f"Which door for {name}?", None),
        (590, "cooldown", f"Which door for {name}?", None),
        (660, "mute", "Roo, shush", 480),
        (661, "muted_reference", "Roo, which door?", 480),
        (662, "muted_tag", f"<@UROO> Which door for {name}?", 480),
    )


async def run_week():
    with TemporaryDirectory(prefix="roo-synthetic-week-") as directory:
        settings = SimpleNamespace(
            ROO_SURFACE="public",
            ROO_ROOM_STATE_DIR=directory,
            ROO_ROOM_MANAGERS="U001",
            ROO_ROOM_REFERENCES_ENABLED=True,
            ROO_ROOM_CONTRIBUTIONS_ENABLED=True,
            ROO_ROOM_MODEL="scripted",
            ROO_COMMUNITY_PERSONALITY_ENABLED=False,
        )
        now = START
        archive = RoomRecall(Path(directory) / "history", clock=lambda: now)
        speakers, sent = set(), set()
        counts, outcomes = Counter(), Counter()

        def record(rows):
            counts["incoming_turns"] += archive.upsert_many(ROOM, rows)
            speakers.update(row["author"] for row in rows)

        async def judge(messages, tools, **kwargs):
            packet = json.loads(messages[1]["content"])
            counts["scripted_calls"] += 1
            choice, body, source = "silent", "", 0
            if packet["reply_to_roo"]:
                if any(
                    t["speaker"] == "roo" and t["author"] == BOT and t["thread"] == packet["thread"]
                    for t in packet["turns"]
                ):
                    choice, body = "answer", "Yes, even with a trolley."
                    counts["followups_with_prior_roo"] += 1
            elif packet["message"].endswith("?"):
                counts["correction_probes"] += 1
                update = next(
                    (
                        t
                        for t in packet["turns"]
                        if t["ts"] == correction
                        and t["author"] == "U001"
                        and t["speaker"] == "member"
                        and t["text"] == expected
                    ),
                    None,
                )
                if update:
                    counts["corrections_in_packet"] += 1
                    counts["longest_recall_minutes"] = max(
                        counts["longest_recall_minutes"], minute - (day * 2 + 1)
                    )
                    source = update["id"]
                    if packet["tagged"] or packet["message"].startswith("Roo,"):
                        choice, body = "answer", "Use the east door."
                    else:
                        choice = "help"
                else:
                    # Do not invent an answer when the original correction was omitted.
                    # Explicit tags then take the real policy's clarification fallback.
                    outcomes[f"{case}_missing_correction"] += 1
            return SimpleNamespace(
                name=tools[0]["function"]["name"], arguments=dict(choice=choice, text=body, source=source)
            )

        async def wait(seconds):
            nonlocal now
            if case == "interrupted":
                record([message(now + seconds / 2, "U002", "The east door is open.", scene.root)])
            counts["grace_windows"] += 1
            counts["simulated_wait_seconds"] += seconds
            now += seconds

        async def refresh(reply):
            latest = archive.recent(ROOM, before_ts=ts(now + 1), thread_ts=scene.root, limit=1)
            if latest[-1]["canonical_id"] != scene.event_id:
                counts["intervening_human_replies"] += 1
                return False
            return not reply.source or archive.contains(ROOM, ts=reply.source)

        async def deliver(reply):
            if scene.event_id in sent:
                counts["duplicate_posts"] += 1
            sent.add(scene.event_id)
            if scene.tagged and not reply.source:
                counts["tag_fallbacks"] += 1
            if reply.volunteered and expected in reply.text:
                counts["quoted_corrections"] += 1
            row = message(now + 1, BOT, reply.text, scene.root)
            archive.upsert(ROOM, **row)
            return "sent", row["ts"]

        async def process():
            return await participate(
                settings,
                scene,
                bot=BOT,
                tools=judge,
                refresh=refresh,
                deliver=deliver,
                clock=lambda: now,
                sleep=wait,
            )

        for day in range(7):
            base = day * MINUTES
            correction = ts(START + (day * 2 + 1) * 60)
            expected = f"Correction for Banksia{day}. Use the east door."
            start = base
            for offset, case, text, thread in scenarios(day):
                minute = base + offset
                now = START + minute * 60
                root = ts(START + (base + thread) * 60) if thread is not None else ts(now)
                row = message(now, f"U{minute % 128:03}", text, root)
                record([background(i) for i in range(start, minute)] + [row])
                start = minute + 1
                rows = _retrieve(archive, ROOM, text, root, row["ts"])
                scene = Conversation(
                    ROOM,
                    "builders",
                    row["author"],
                    row["canonical_id"],
                    row["ts"],
                    root,
                    text,
                    tuple(sorted(rows, key=lambda r: r["ts"])),
                    tagged=case in ("tag", "muted_tag"),
                    reply_to_roo=case == "followup",
                    truncated=True,
                )
                outcomes[f"{case}_{await process()}"] += 1
                if case == "tag":
                    outcomes[f"duplicate_{await process()}"] += 1
            now = START + (base + MINUTES) * 60
            record([background(i) for i in range(start, base + MINUTES)])

        return {
            "scope": "Synthetic inputs, sampled decisions, scripted judge and local delivery only",
            "days": 7,
            "human_speakers": len(speakers),
            "sampled_turns": 7 * len(scenarios(0)),
            "unique_posts": len(sent),
            "duplicate_posts": counts["duplicate_posts"],
            "tag_fallbacks": counts["tag_fallbacks"],
            **counts,
            "outcomes": dict(outcomes),
            "temporary_bytes_at_end": sum(
                p.stat().st_size for p in Path(directory).rglob("*") if p.is_file()
            ),
        }


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(run_week())
    print(json.dumps(result, indent=2, sort_keys=True))
