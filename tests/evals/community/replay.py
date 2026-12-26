"""Replay recorded synthetic model outputs. Run from roo-standalone, with no credentials."""

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "roo-standalone"))

from roo.community.judge import ModelJudge
from roo.community.replay import NOW, message
from roo.community.room import History, Turn, decide, recheck


async def replay(case, prompts):
    thread = case["thread"]
    event = message(thread["message"], id="fixture-" + case["id"], age=8, tone="playful")
    turns = tuple(
        Turn(event.room, event.thread, t["text"], "playful", True, t["speaker"]) for t in thread["recent"]
    )
    history = History(event.room, event.thread, NOW, complete=True, recent=turns)
    line = case["line"]
    calls = []

    async def recorded(messages, tools, **kwargs):
        name = tools[0]["function"]["name"]
        system, data = messages
        expected = thread
        args = {"choice": "joke" if line else "silent", "line": line}
        if name == "assess_draft":
            expected = {
                "recent": [t.text for t in turns],
                "message": event.text,
                "proposed": line,
                "kind": "joke",
            }
            args = {"choice": case["editor"]}
        if (
            sha256(system["content"].strip().encode()).hexdigest() != prompts[name]
            or json.loads(data["content"]) != expected
        ):
            raise ValueError("recording does not match the prompt or conversation")
        calls.append(name)
        return SimpleNamespace(name=name, arguments=args)

    judge = ModelJudge(recorded, model="recorded-editor", writer_model="recorded-writer")
    decision = await decide(event, NOW, history=history, judge=judge)
    if decision.draft:
        decision = recheck(event, decision, event, NOW, history=history)
    expected = line if case["editor"] == "joke" else ""
    # Admin and distress contexts must be screened before inference,
    # even though the synthetic adapter deliberately marked the room as playful.
    stages = [] if case["id"] in {"13", "22", "24", "H10"} else ["draft_banter"]
    if line:
        stages.append("assess_draft")
    if calls != stages or decision.draft != expected or decision.reason == "judge unavailable":
        raise ValueError(f"Case {case['id']} diverged at {calls} ({decision.reason})")
    return {"id": case["id"], "calls": calls, "draft": decision.draft, "reason": decision.reason}


async def main():
    filename = "heldout.json" if sys.argv[1:] == ["--held-out"] else "recorded.json"
    pack = json.loads((HERE / filename).read_text(encoding="utf-8"))
    results = [await replay(case, pack["prompts"]) for case in pack["cases"]]
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
