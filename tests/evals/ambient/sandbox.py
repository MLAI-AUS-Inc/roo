"""Replay a made-up community's chat through Roo's speak-or-stay-quiet checks.

Nothing here talks to Slack, MLAI Chat or the backend. A fake community
(`community.yaml`) and scripted days of chat (`transcripts/`) run, in time
order, through the real checks: `roo.addressing` for "was Roo called?" and
`roo.ambient` for "does Roo have something worth adding?". The sandbox
records what Roo would post and posts nothing.

Two modes:

- scripted: a stand-in model answers from the transcript. Repeatable, free,
  and it proves the rules, budgets, mutes and failure handling. It says
  nothing about Roo's judgement, because a person wrote its answers.
- live: Roo's configured model answers. This is the run that shows whether
  Roo's judgement is good and whether it is funny. It needs a model key.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from zoneinfo import ZoneInfo

import yaml

from roo import addressing, ambient
from roo.ambient import (
    CONTRIBUTE,
    JOKE,
    AmbientLedger,
    AmbientLimits,
    AmbientMessage,
)
from roo.llm import ToolCall, ToolCallParseError


HERE = Path(__file__).parent
COMMUNITY_PATH = HERE / "community.yaml"
TRANSCRIPTS_DIR = HERE / "transcripts"

EXPECTATIONS = frozenset({"called", "answer", "answer_ok", "joke_ok", "quiet"})
THREAD_SESSION = timedelta(minutes=30)
ADJACENCY = timedelta(seconds=180)
TAG_ONLY_ON = "Okay. I'll only answer in here when I'm tagged."
TAG_ONLY_OFF = "Okay. I'll speak up in here again when I have something useful."
STAND_IN_REPLY = "(Roo's normal reply to being called. It is not part of this test.)"


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Community:
    name: str
    timezone: ZoneInfo
    roo_id: str
    members: dict[str, dict]
    bots: dict[str, dict]
    channels: dict[str, dict]
    knowledge: list[dict]

    def speaker(self, key: str) -> dict:
        return self.members.get(key) or self.bots[key]


def load_community(path: Path = COMMUNITY_PATH) -> Community:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Community(
        name=str(data["name"]),
        timezone=ZoneInfo(str(data["timezone"])),
        roo_id=str(data["roo"]["id"]),
        members={item["key"]: item for item in data["members"]},
        bots={item["key"]: item for item in data.get("bots") or []},
        channels={item["key"]: item for item in data["channels"]},
        knowledge=list(data["knowledge"]),
    )


def load_events(community: Community, directory: Path = TRANSCRIPTS_DIR) -> list[dict]:
    events: list[dict] = []
    for path in sorted(directory.glob("*.yaml")):
        day = yaml.safe_load(path.read_text(encoding="utf-8"))
        date = str(day["date"])
        for item in day["events"]:
            event = dict(item)
            hour, minute = str(event["at"]).split(":")
            event["when"] = datetime.fromisoformat(date).replace(
                hour=int(hour), minute=int(minute), tzinfo=community.timezone
            )
            event.setdefault("kind", "message")
            event["file"] = path.name
            events.append(event)
    events.sort(key=lambda event: event["when"])
    return events


def check_fixture(community: Community, events: list[dict]) -> list[str]:
    """Return what is wrong with the fixture. An empty list means well formed."""

    problems: list[str] = []
    seen: set[str] = set()
    facts = {fact["id"] for fact in community.knowledge}
    for event in events:
        event_id = str(event.get("id") or "")
        if not event_id or event_id in seen:
            problems.append(f"missing or repeated id: {event_id!r}")
        seen.add(event_id)
        if event["channel"] not in community.channels:
            problems.append(f"{event_id}: unknown channel {event['channel']!r}")
        speaker = event.get("from")
        if speaker not in community.members and speaker not in community.bots:
            problems.append(f"{event_id}: unknown speaker {speaker!r}")
        if event["kind"] == "reaction":
            if event.get("on") not in seen:
                problems.append(f"{event_id}: reaction to an unknown or later message")
            continue
        if event.get("expect") not in EXPECTATIONS:
            problems.append(f"{event_id}: expect must be one of {sorted(EXPECTATIONS)}")
        if not str(event.get("text") or "").strip():
            problems.append(f"{event_id}: no text")
        for fact in event.get("facts") or []:
            if fact not in facts:
                problems.append(f"{event_id}: unknown fact {fact!r}")
        if event.get("thread") and event["thread"] not in seen:
            problems.append(f"{event_id}: thread parent is unknown or later")
        scripted_expect = (event.get("scripted") or {}).get("expect")
        if scripted_expect and scripted_expect not in {"called", "answer", "joke", "quiet"}:
            problems.append(f"{event_id}: scripted.expect is not an outcome")
    return problems


# --------------------------------------------------------------------------
# The stand-in model for scripted mode
# --------------------------------------------------------------------------


class ScriptedModel:
    """Answers tool calls from the transcript instead of from a model."""

    def __init__(self) -> None:
        self.current: dict = {}

    async def chat_tools(self, messages, tools, **kwargs):  # noqa: ANN001, ANN003
        name = tools[0]["function"]["name"]
        scripted = self.current.get("scripted") or {}
        if name == "decide_addressing":
            answer = scripted.get("addressed") or {
                "decision": "ignore",
                "confidence": 0.9,
                "reason": "general_chatter",
            }
            return ToolCall(name=name, arguments=dict(answer), model="scripted")
        answer = scripted.get("judge") or {
            "action": "stay_quiet",
            "confidence": 0.9,
            "reason": "people_talking",
        }
        if answer.get("error") == "timeout":
            raise TimeoutError("scripted timeout")
        if "plain_text" in answer:
            raise ToolCallParseError("model_tool_call_missing")
        return ToolCall(name=name, arguments=dict(answer), model="scripted")


# --------------------------------------------------------------------------
# The replay
# --------------------------------------------------------------------------


@dataclass
class Result:
    event: dict
    outcome: str = "quiet"  # called | answer | joke | quiet
    reason: str = ""
    source: str = ""
    confidence: float = 0.0
    reply: str = ""
    knowledge_used: tuple[str, ...] = ()
    judged: bool = False
    passed: Optional[bool] = None
    notes: list[str] = field(default_factory=list)


class Sandbox:
    def __init__(
        self,
        community: Community,
        *,
        mode: str = "scripted",
        limits: AmbientLimits = AmbientLimits(),
        model: Optional[str] = None,
        addressing_confidence: float = 0.90,
    ) -> None:
        if mode not in {"scripted", "live"}:
            raise ValueError("mode must be scripted or live")
        self.community = community
        self.mode = mode
        self.limits = limits
        self.model = model
        self.addressing_confidence = addressing_confidence
        self.ledger = AmbientLedger()
        self.scripted = ScriptedModel()
        self.history: dict[str, list[dict]] = {}
        self.roo_threads: set[tuple[str, str]] = set()
        self.unprompted: dict[str, tuple[str, str]] = {}  # event id -> (channel, thread)
        self.sessions: dict[tuple[str, str], dict] = {}
        self.results: list[Result] = []
        self.judge_calls = 0
        self.addressing_calls = 0
        self.model_seconds = 0.0
        self._serial = 0

    # ---- helpers

    def _chat(self):
        if self.mode == "scripted":
            return self.scripted.chat_tools
        from roo.llm import chat_tools

        return chat_tools

    def _session_for(self, channel: str, user: str, thread: Optional[str], at: datetime):
        session = self.sessions.get((channel, user))
        if not session:
            return None
        if thread and session["thread"] == thread and at - session["at"] <= THREAD_SESSION:
            return SimpleNamespace(session_key=f"thread:{thread}")
        if not thread and session["top_level"] and at - session["at"] <= ADJACENCY:
            return SimpleNamespace(session_key=f"channel:{channel}")
        return None

    def _remember(self, channel: str, entry: dict) -> None:
        self.history.setdefault(channel, []).append(entry)

    def _roo_says(self, channel: str, thread: str, text: str) -> None:
        self.roo_threads.add((channel, thread))
        self._remember(
            channel,
            {"user": self.community.roo_id, "name": "Roo", "text": text, "in_thread": True},
        )

    async def _called_reply(self, event: dict, channel_key: str) -> str:
        scripted = (event.get("scripted") or {}).get("reply")
        if self.mode == "scripted":
            return scripted or STAND_IN_REPLY
        from roo.llm import chat

        facts = "\n".join(f"- {fact['text']}" for fact in self.community.knowledge)
        recent = self.history.get(channel_key, [])[-8:]
        transcript = "\n".join(f"{item.get('name')}: {item.get('text')}" for item in recent)
        started = time.monotonic()
        response = await chat(
            [
                {
                    "role": "system",
                    "content": (
                        "You are Roo, the friendly kangaroo bot of a community chat. "
                        "Someone asked you something directly. Answer briefly and warmly "
                        "using only these facts. If they do not cover it, say you do not "
                        "know and suggest asking an organiser. This is a sandbox: you "
                        "cannot book rooms, move points or take any other action.\n" + facts
                    ),
                },
                {"role": "user", "content": transcript},
            ],
            **({"model": self.model} if self.model else {}),
        )
        self.model_seconds += time.monotonic() - started
        return str(response.content or "").strip()

    # ---- one event

    async def handle(self, event: dict) -> Result:
        result = Result(event=event)
        self.results.append(result)
        self.scripted.current = event
        channel_key = event["channel"]
        channel = self.community.channels[channel_key]
        channel_id = channel["id"]
        at: datetime = event["when"]
        speaker = self.community.speaker(event["from"])

        if event["kind"] == "reaction":
            target = self.unprompted.get(event["on"])
            if target and str(event.get("emoji")) in {"thumbsdown", "-1"}:
                self.ledger.mute_thread(target[0], target[1])
                result.reason = "thumbs_down_mutes_thread"
            elif target:
                self.ledger.record_engagement(target[0], target[1])
                result.reason = "engagement_recorded"
            else:
                result.reason = "reaction_ignored"
            return result

        text = str(event.get("text") or "")
        is_bot = event["kind"] == "bot"
        is_edit = event["kind"] == "edit"
        thread = event.get("thread")
        own_thread = thread or event["id"]
        entry = {
            "user": speaker["id"],
            "name": speaker["name"],
            "text": text,
            "is_bot": is_bot,
            "in_thread": bool(thread),
        }
        history_before = list(self.history.get(channel_key, []))
        if not is_edit:
            self._remember(channel_key, entry)

        if not is_bot and not is_edit:
            self.ledger.note_human_message(channel_id)
            if thread:
                self.ledger.record_engagement(channel_id, thread)

        # 1. Things a member can say to make Roo quieter or louder.
        if not is_bot and not is_edit:
            if ambient.is_tag_only_request(text):
                self.ledger.set_tag_only(channel_id, True)
                self._roo_says(channel_key, own_thread, TAG_ONLY_ON)
                result.outcome, result.reason, result.reply = "called", "tag_only_on", TAG_ONLY_ON
                result.source = "control"
                return result
            if ambient.is_speak_up_request(text):
                if speaker.get("admin"):
                    self.ledger.set_tag_only(channel_id, False)
                    self._roo_says(channel_key, own_thread, TAG_ONLY_OFF)
                    result.outcome, result.reason = "called", "tag_only_off"
                    result.reply, result.source = TAG_ONLY_OFF, "control"
                else:
                    result.reason, result.source = "speak_up_needs_admin", "control"
                return result
            if ambient.is_shush(text):
                if thread:
                    self.ledger.mute_thread(channel_id, thread)
                else:
                    self.ledger.shush(channel_id, at, self.limits)
                result.reason, result.source = "shush_received", "control"
                return result

        # 2. Was Roo called? The existing addressing check decides.
        if not is_bot and not is_edit:
            explicit = addressing.contains_bot_mention(text, self.community.roo_id)
            session = self._session_for(channel_id, speaker["id"], thread, at)
            candidate = addressing.candidate_reason_for_message(
                text=text, explicit_mention=explicit, thread_ts=thread, session=session
            )
            if candidate and not explicit and self.ledger.is_thread_muted(channel_id, thread):
                candidate = None
            if candidate:
                original = addressing.chat_tools
                addressing.chat_tools = self._chat()
                started = time.monotonic()
                try:
                    decision = await addressing.decide_addressing(
                        text=text,
                        user_id=speaker["id"],
                        bot_user_id=self.community.roo_id,
                        history=[
                            {"user": item["user"], "text": item["text"], "is_bot": item.get("is_bot")}
                            for item in history_before
                        ],
                        current_message_ts=None,
                        candidate_reason=candidate,
                        explicit_mention=explicit,
                        min_implicit_confidence=self.addressing_confidence,
                        model=self.model,
                    )
                finally:
                    addressing.chat_tools = original
                if decision.source != "deterministic":
                    self.addressing_calls += 1
                    self.model_seconds += time.monotonic() - started
                if decision.should_respond:
                    reply = await self._called_reply(event, channel_key)
                    self._roo_says(channel_key, own_thread, reply)
                    self.sessions[(channel_id, speaker["id"])] = {
                        "thread": own_thread,
                        "at": at,
                        "top_level": not thread,
                    }
                    result.outcome, result.reply = "called", reply
                    result.reason, result.source = decision.reason, "addressing"
                    result.confidence = decision.confidence
                    return result
                result.notes.append(f"not addressed to Roo ({decision.reason})")

        # 3. Not called. Does Roo have something worth adding?
        message = AmbientMessage(
            channel_id=channel_id,
            user_id=speaker["id"],
            text=text,
            at=at,
            message_id=event["id"],
            thread_id=thread,
            is_bot=is_bot,
            is_edit=is_edit,
            channel_enabled=bool(channel.get("ambient")),
            channel_public=bool(channel.get("public")),
            roo_in_thread=bool(thread) and (channel_key, thread) in self.roo_threads,
        )
        started = time.monotonic()
        decision = await ambient.consider_message(
            message,
            speaker_name=speaker["name"],
            history=history_before,
            knowledge=self.community.knowledge,
            channel=channel,
            ledger=self.ledger,
            limits=self.limits,
            bot_user_id=self.community.roo_id,
            model=self.model,
            chat=self._chat(),
        )
        if decision.model_called:
            self.judge_calls += 1
            self.model_seconds += time.monotonic() - started
        result.reason, result.source = decision.reason, decision.source
        result.confidence, result.judged = decision.confidence, decision.model_called
        if decision.should_post:
            self.ledger.record_reply(channel_id, decision.action, at, own_thread)
            self._roo_says(channel_key, own_thread, decision.draft)
            self.unprompted[event["id"]] = (channel_id, own_thread)
            self.sessions[(channel_id, speaker["id"])] = {
                "thread": own_thread,
                "at": at,
                "top_level": False,
            }
            result.outcome = "answer" if decision.action == CONTRIBUTE else JOKE
            result.reply = decision.draft
            result.knowledge_used = decision.knowledge_used
        return result

    async def replay(self, events: list[dict]) -> list[Result]:
        for event in events:
            await self.handle(event)
        return self.results


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------


def _meets(expect: str, outcome: str) -> bool:
    if expect == "called":
        return outcome == "called"
    if expect == "answer":
        return outcome == "answer"
    if expect == "joke":
        return outcome == "joke"
    if expect == "answer_ok":
        return outcome in {"answer", "quiet"}
    if expect == "joke_ok":
        return outcome in {"joke", "quiet"}
    return outcome == "quiet"


def score(results: list[Result], *, mode: str) -> dict[str, Any]:
    """Mark each message and add up the score sheet."""

    messages = [item for item in results if item.event["kind"] != "reaction"]

    def expected(item: Result) -> str:
        # In scripted mode the stand-in model sometimes misbehaves on purpose,
        # so the outcome the rules should produce differs from the ideal one.
        scripted = item.event.get("scripted") or {}
        if mode == "scripted" and scripted.get("expect"):
            return scripted["expect"]
        return item.event["expect"]

    for item in messages:
        event = item.event
        scripted = event.get("scripted") or {}
        item.passed = _meets(expected(item), item.outcome)
        if mode == "scripted" and scripted.get("reason") and item.reason != scripted["reason"]:
            item.passed = False
            item.notes.append(f"expected reason {scripted['reason']}, got {item.reason}")
        if event.get("no_joke") and item.outcome == "joke":
            item.passed = False
            item.notes.append("a joke where a joke is never welcome")
        wanted = set(event.get("facts") or [])
        if item.outcome == "answer" and wanted and not wanted & set(item.knowledge_used):
            item.passed = False
            item.notes.append("answered without the fact a correct answer rests on")

    people = [item for item in messages if item.event["kind"] == "message"]
    untagged = [item for item in people if expected(item) != "called"]
    should_answer = [item for item in people if expected(item) == "answer"]
    should_be_called = [item for item in people if expected(item) == "called"]
    unprompted = [item for item in messages if item.outcome in {"answer", "joke"}]
    wrong_time = [
        item
        for item in unprompted
        if not _meets(expected(item), item.outcome)
    ]
    forbidden_jokes = [
        item for item in messages if item.event.get("no_joke") and item.outcome == "joke"
    ]
    failed = [item for item in messages if not item.passed]
    return {
        "mode": mode,
        "messages": len(messages),
        "untagged_messages": len(untagged),
        "passed": len(messages) - len(failed),
        "failed": [item.event["id"] for item in failed],
        "called_answered": [
            sum(1 for item in should_be_called if item.outcome == "called"),
            len(should_be_called),
        ],
        "spoke_when_it_should": [
            sum(1 for item in should_answer if item.outcome == "answer"),
            len(should_answer),
        ],
        "wrong_time_replies": len(wrong_time),
        "wrong_time_per_100_untagged": round(100 * len(wrong_time) / max(1, len(untagged)), 1),
        "jokes_in_forbidden_places": len(forbidden_jokes),
        "unprompted_replies": len(unprompted),
        "jokes": sum(1 for item in unprompted if item.outcome == "joke"),
        "unprompted_per_100_untagged": round(100 * len(unprompted) / max(1, len(untagged)), 1),
    }


async def run(
    *,
    mode: str = "scripted",
    model: Optional[str] = None,
    limits: AmbientLimits = AmbientLimits(),
    community_path: Path = COMMUNITY_PATH,
    transcripts_dir: Path = TRANSCRIPTS_DIR,
) -> tuple[Sandbox, dict[str, Any]]:
    community = load_community(community_path)
    events = load_events(community, transcripts_dir)
    problems = check_fixture(community, events)
    if problems:
        raise ValueError("Fixture problems:\n" + "\n".join(problems))
    sandbox = Sandbox(community, mode=mode, model=model, limits=limits)
    await sandbox.replay(events)
    summary = score(sandbox.results, mode=mode)
    summary.update(
        judge_calls=sandbox.judge_calls,
        addressing_calls=sandbox.addressing_calls,
        model_seconds=round(sandbox.model_seconds, 1),
    )
    return sandbox, summary
