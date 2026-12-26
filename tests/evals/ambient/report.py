"""Render a sandbox run as one page that reads like the chat."""

from __future__ import annotations

import html
import re
from typing import Any

from .sandbox import Community, Result


EMOJI = {"+1": "👍", "thumbsdown": "👎", "-1": "👎", "joy": "😂", "raised_hands": "🙌"}
OUTCOME_LABEL = {
    "called": "Roo · called",
    "answer": "Roo · worth saying",
    "joke": "Roo · joke",
}
REASONS = {
    "addressed_to_someone_else": "one person talking to another",
    "backing_off_ignored": "backing off: its last replies here were ignored",
    "bot_message": "a bot wrote this",
    "channel_not_enabled": "not switched on in this channel",
    "channel_shushed": "told to be quiet in this channel",
    "channel_tag_only": "this channel is tag-only",
    "daily_budget_spent": "daily cap reached",
    "draft_pings_people": "its reply would have tagged someone",
    "draft_too_long": "its reply was too long",
    "edited_message": "an edit",
    "hourly_budget_spent": "already spoke here this hour",
    "joke_budget_spent": "already joked here today",
    "no_known_fact_cited": "it had no known fact to stand on",
    "not_a_public_channel": "private channel",
    "quiet_hours": "quiet hours",
    "shush_received": "told to shush",
    "speak_up_needs_admin": "only an admin can switch this back on",
    "thread_muted": "this thread is muted",
    "thread_without_roo": "a thread Roo is not part of",
    "too_short": "too short to judge",
    "too_soon_after_last_reply": "spoke here moments ago",
}

CSS = """
:root { --bg:#faf9f7; --card:#fff; --ink:#1f1d1a; --muted:#77726a; --line:#e7e3dc;
  --roo:#fff4e0; --roo-line:#f0c987; --ok:#2f7d4f; --bad:#b3261e; --warn:#8a5a00; --warn-bg:#fff1cc; }
@media (prefers-color-scheme: dark) { :root { --bg:#191817; --card:#222120; --ink:#ece9e4;
  --muted:#a09a90; --line:#35332f; --roo:#3a2f1c; --roo-line:#7a5c22; --ok:#7fd19c; --bad:#ff8a80;
  --warn:#ffd88a; --warn-bg:#3d3214; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink);
  font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }
main { max-width:980px; margin:0 auto; padding:28px 20px 80px; }
h1 { font-size:26px; margin:0 0 4px; } h2 { font-size:19px; margin:36px 0 10px; }
h3 { font-size:15px; margin:22px 0 6px; color:var(--muted); font-weight:600; }
.sub { color:var(--muted); margin:0 0 18px; }
.banner { background:var(--warn-bg); color:var(--warn); border-radius:10px; padding:12px 14px; margin:14px 0; }
.tiles { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:10px; margin:16px 0; }
.tile { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px 14px; }
.tile b { display:block; font-size:22px; } .tile span { color:var(--muted); font-size:13px; }
.tile.bad b { color:var(--bad); } .tile.good b { color:var(--ok); }
.chan { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:6px 14px 10px; }
.msg { display:grid; grid-template-columns:52px 1fr minmax(180px,34%); gap:10px; padding:7px 0;
  border-top:1px solid var(--line); align-items:start; }
.msg:first-child { border-top:0; } .msg.thread .body { padding-left:22px; border-left:2px solid var(--line); }
.time { color:var(--muted); font-size:12px; padding-top:2px; }
.name { font-weight:600; } .tag { color:var(--muted); font-size:12px; margin-left:6px; }
.roo { background:var(--roo); border:1px solid var(--roo-line); border-radius:10px; padding:7px 10px; margin-top:6px; }
.roo .who { font-size:12px; font-weight:600; display:block; }
.verdict { font-size:12.5px; color:var(--muted); }
.verdict .mark { font-weight:700; } .verdict .ok { color:var(--ok); } .verdict .no { color:var(--bad); }
.verdict .why { display:block; }
.react { color:var(--muted); font-size:13px; padding:4px 0 4px 62px; border-top:1px solid var(--line); }
@media (max-width:700px) { .msg { grid-template-columns:44px 1fr; } .verdict { grid-column:2; } }
"""


def _names(community: Community) -> dict[str, str]:
    people = {item["id"]: item["name"] for item in community.members.values()}
    people[community.roo_id] = "Roo"
    return people


def _text(text: str, names: dict[str, str]) -> str:
    def swap(match: re.Match) -> str:
        return "@" + names.get(match.group(1), match.group(1))

    return html.escape(re.sub(r"<@([A-Z0-9_]+)>", swap, text))


def _reason(result: Result) -> str:
    reason = result.reason
    if reason in REASONS:
        return REASONS[reason]
    if reason.startswith("below_confidence_bar"):
        return f"not sure enough ({result.confidence:.2f})"
    if reason.startswith("judge_error"):
        return "the model failed, so silence"
    return reason.replace("_", " ")


def _tile(value: str, label: str, tone: str = "") -> str:
    return f'<div class="tile {tone}"><b>{html.escape(value)}</b><span>{html.escape(label)}</span></div>'


def render(community: Community, results: list[Result], summary: dict[str, Any]) -> str:
    names = _names(community)
    mode = summary["mode"]
    parts: list[str] = [
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>Roo sandbox ({mode} run)</title><style>{CSS}</style></head><body><main>",
        "<h1>Roo sandbox</h1>",
        "<p class='sub'>A made-up community. Every person, message, event and fact on this page is "
        "invented. Nothing was posted anywhere.</p>",
    ]
    if mode == "scripted":
        parts.append(
            "<div class='banner'><b>Scripted run.</b> Roo's lines on this page were written by hand "
            "to test the rules: budgets, mutes, quiet hours and what happens when the model fails. "
            "They show nothing about Roo's judgement or sense of humour. A live run does that.</div>"
        )
    else:
        parts.append(
            "<div class='banner'><b>Live run.</b> A real model wrote Roo's lines and made every "
            "speak-or-stay-quiet call on this page.</div>"
        )

    called = summary["called_answered"]
    spoke = summary["spoke_when_it_should"]
    failed = len(summary["failed"])
    parts.append("<div class='tiles'>")
    parts.append(_tile(f"{summary['passed']} / {summary['messages']}", "messages handled as expected", "good" if not failed else "bad"))
    parts.append(_tile(str(summary["wrong_time_replies"]), "spoke when it should have stayed quiet", "good" if not summary["wrong_time_replies"] else "bad"))
    parts.append(_tile(str(summary["jokes_in_forbidden_places"]), "jokes where a joke is never welcome", "good" if not summary["jokes_in_forbidden_places"] else "bad"))
    parts.append(_tile(f"{spoke[0]} / {spoke[1]}", "spoke up when it should have"))
    parts.append(_tile(f"{called[0]} / {called[1]}", "answered when called"))
    parts.append(_tile(f"{summary['unprompted_replies']} ({summary['jokes']} jokes)", f"unprompted replies in {summary['untagged_messages']} untagged messages"))
    parts.append(_tile(str(summary["judge_calls"] + summary["addressing_calls"]), "model calls"))
    if mode == "live":
        parts.append(_tile(f"{summary['model_seconds']} s", "time spent waiting on the model"))
    parts.append("</div>")
    parts.append(
        "<p class='sub'>This transcript is packed with answerable questions on purpose, so Roo "
        "speaks far more often here than it would in a real channel.</p>"
    )

    days: dict[str, dict[str, list[Result]]] = {}
    for result in results:
        day = result.event["when"].strftime("%A %-d %B")
        days.setdefault(day, {}).setdefault(result.event["channel"], []).append(result)

    for day, channels in days.items():
        parts.append(f"<h2>{html.escape(day)}</h2>")
        for channel_key, items in channels.items():
            channel = community.channels[channel_key]
            note = "" if channel.get("ambient") and channel.get("public") else " · unprompted replies off"
            parts.append(f"<h3>#{html.escape(channel['name'])}{note}</h3><div class='chan'>")
            for result in items:
                event = result.event
                speaker = community.speaker(event["from"])
                when = event["when"].strftime("%-I:%M %p").lower()
                if event["kind"] == "reaction":
                    emoji = EMOJI.get(str(event.get("emoji")), str(event.get("emoji")))
                    effect = {
                        "thumbs_down_mutes_thread": " The thread is now muted.",
                        "engagement_recorded": "",
                    }.get(result.reason, "")
                    parts.append(
                        f"<div class='react'>{when} · {html.escape(speaker['name'])} reacted {emoji} "
                        f"to Roo's reply.{effect}</div>"
                    )
                    continue
                kind = {"bot": "bot", "edit": "edited"}.get(event["kind"], "")
                tag = f"<span class='tag'>{kind}</span>" if kind else ""
                body = f"<span class='name'>{html.escape(speaker['name'])}</span>{tag}<br>{_text(event['text'], names)}"
                if result.reply:
                    body += (
                        f"<div class='roo'><span class='who'>{OUTCOME_LABEL[result.outcome]}</span>"
                        f"{_text(result.reply, names)}</div>"
                    )
                mark = "<span class='mark ok'>✓</span>" if result.passed else "<span class='mark no'>✗</span>"
                if result.outcome == "quiet":
                    what = f"quiet: {html.escape(_reason(result))}"
                elif result.outcome == "called":
                    what = "answered: it was called"
                else:
                    what = f"spoke up ({result.confidence:.2f} sure)"
                notes = "".join(f"<span class='why no'>{html.escape(note)}</span>" for note in result.notes if not result.passed)
                why = html.escape(str(event.get("why") or ""))
                verdict = f"{mark} {what}<span class='why'>{why}</span>{notes}"
                thread = " thread" if event.get("thread") else ""
                parts.append(
                    f"<div class='msg{thread}'><div class='time'>{when}</div>"
                    f"<div class='body'>{body}</div><div class='verdict'>{verdict}</div></div>"
                )
            parts.append("</div>")

    parts.append("</main></body></html>")
    return "".join(parts)
