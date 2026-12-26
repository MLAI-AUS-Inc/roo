#!/usr/bin/env python3
"""Run the Roo sandbox: a made-up community replayed through Roo's checks.

    python tests/evals/run_ambient_sandbox.py                    # scripted model
    python tests/evals/run_ambient_sandbox.py --mode live        # Roo's real model
    python tests/evals/run_ambient_sandbox.py --mode live --chat # type as a fake member

Nothing is posted anywhere in any mode. Live mode calls the model provider
configured for Roo (for example OPENAI_API_KEY), so use a development key.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "roo-standalone"))


def _placeholders_for_scripted_mode() -> None:
    # Roo's settings load at import time and insist on these. A scripted run
    # calls nothing, so placeholders are enough.
    for name, value in {
        "SLACK_BOT_TOKEN": "test",
        "SLACK_SIGNING_SECRET": "test",
        "OPENAI_API_KEY": "test",
        "FOUNDER_TOOLS_LINK_ORIGINS": "https://mlai.au",
    }.items():
        os.environ.setdefault(name, value)


async def _chat(sandbox_module, model: str | None) -> int:
    community = sandbox_module.load_community()
    box = sandbox_module.Sandbox(community, mode="live", model=model)
    who, where, serial = "mei", "general", 0
    print("Type as a made-up member. Nothing is posted anywhere.")
    print("  /as <name>    " + ", ".join(community.members))
    print("  /in <channel> " + ", ".join(community.channels))
    print("  /quit")
    while True:
        try:
            line = input(f"{who} #{where}> ").strip()
        except EOFError:
            return 0
        if not line:
            continue
        if line == "/quit":
            return 0
        if line.startswith("/as "):
            name = line[4:].strip().lower()
            if name in community.members:
                who = name
            else:
                print("  no such member")
            continue
        if line.startswith("/in "):
            name = line[4:].strip().lstrip("#").lower()
            if name in community.channels:
                where = name
            else:
                print("  no such channel")
            continue
        serial += 1
        text = line.replace("@Roo", f"<@{community.roo_id}>").replace("@roo", f"<@{community.roo_id}>")
        event = {
            "id": f"live-{serial}",
            "kind": "message",
            "channel": where,
            "from": who,
            "text": text,
            "when": datetime.now(community.timezone),
            "expect": "quiet",
        }
        result = await box.handle(event)
        if result.reply:
            label = {"called": "called", "answer": "worth saying", "joke": "joke"}[result.outcome]
            print(f"  Roo ({label}): {result.reply}")
        else:
            print(f"  (Roo stays quiet: {result.reason})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["scripted", "live"], default="scripted")
    parser.add_argument("--model", default=None, help="model for live mode (default: Roo's configured model)")
    parser.add_argument("--out", type=Path, default=Path("roo-sandbox.html"), help="where to write the page")
    parser.add_argument("--json", action="store_true", help="print the score sheet as JSON")
    parser.add_argument("--chat", action="store_true", help="live mode only: type as a fake member")
    args = parser.parse_args()

    if args.mode == "scripted":
        _placeholders_for_scripted_mode()
    from tests.evals.ambient import report, sandbox

    if args.chat:
        if args.mode != "live":
            parser.error("--chat needs --mode live: the scripted model only knows the transcript")
        return asyncio.run(_chat(sandbox, args.model))

    box, summary = asyncio.run(sandbox.run(mode=args.mode, model=args.model))
    args.out.write_text(report.render(box.community, box.results, summary), encoding="utf-8")
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        spoke, called = summary["spoke_when_it_should"], summary["called_answered"]
        print(f"{summary['mode']} run: {summary['passed']} of {summary['messages']} messages handled as expected")
        print(f"  spoke when it should have stayed quiet: {summary['wrong_time_replies']}")
        print(f"  jokes where a joke is never welcome:    {summary['jokes_in_forbidden_places']}")
        print(f"  spoke up when it should have:           {spoke[0]} of {spoke[1]}")
        print(f"  answered when called:                   {called[0]} of {called[1]}")
        print(f"  unprompted replies:                     {summary['unprompted_replies']} ({summary['jokes']} jokes)")
        if summary["failed"]:
            print("  not as expected: " + ", ".join(summary["failed"]))
        print(f"page written to {args.out}")
    if args.mode == "scripted":
        return 0 if not summary["failed"] else 1
    return 0 if not summary["jokes_in_forbidden_places"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
