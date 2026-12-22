"""Request-local project evidence. No conversation cache or additional write authority."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any

from .linear_inference import normalize_meeting_quote
from .linear_meeting_sources import ParsedSource
from .linear_project_brief import build_project_brief, latest_project_update, valid_project_history
from .linear_project_context import ProjectIssueInventory, load_project_issue_inventory
from .linear_project_sources import read_project_sources

logger = logging.getLogger(__name__)


def context_mode(settings: Any, project_id: str) -> str:
    if project_id:
        for mode, name in (("preview", "LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS"),
                           ("active", "LINEAR_MEETING_CONTEXT_PROJECTS")):
            if project_id in {part.strip() for part in str(getattr(settings, name, "")).split(",")}:
                return mode
    return "off"


def scoped_sources(sources: list[ParsedSource], rows: list[dict]) -> list[ParsedSource]:
    """For mixed projects expose only the original, verified quotes in source order."""
    scoped = []
    for source in sources:
        text = normalize_meeting_quote(source.text)
        quotes = set()
        for row in rows:
            label = row.get("_source_label") or row.get("source_label")
            if label and label != source.label:
                continue
            quote = normalize_meeting_quote(row.get("_source_quote") or row.get("evidence") or "")
            if quote and quote in text:
                quotes.add(quote)
        if quotes:
            scoped.append(ParsedSource(label=source.label, kind=source.kind,
                                       text="\n".join(sorted(quotes, key=lambda q: (text.index(q), q)))))
    return scoped


@dataclass
class MeetingContext:
    project: dict
    inventory: ProjectIssueInventory
    brief: dict[str, dict]
    mode: str
    history_missing: bool

    @property
    def review_only(self) -> bool:
        return self.mode == "preview" or self.history_missing


async def _history(client: Any, project_id: str, required: bool) -> dict | None:
    try:
        request = client.list_project_updates(project_id)
        page = await request if required else await asyncio.wait_for(request, timeout=15)
        if not valid_project_history(page, project_id):
            raise ValueError("Invalid project history")
        return page
    except Exception as exc:
        logger.warning("Linear project history unavailable (%s)", type(exc).__name__)
        if required:
            raise ValueError("Incomplete project updates") from exc
        return None


async def load_meeting_context(
    *, client: Any, settings: Any, project: dict, team_id: str, source: dict,
    candidates: list[dict], meeting_text: str, update_requested: bool,
) -> MeetingContext:
    project_id = project["id"]
    mode = context_mode(settings, project_id)
    history = None
    if mode != "off" or update_requested:
        inventory, history = await asyncio.gather(
            load_project_issue_inventory(client, project_id),
            _history(client, project_id, update_requested),
        )
    else:
        inventory = await load_project_issue_inventory(client, project_id)
    brief = {}
    if mode != "off" and inventory.complete:
        brief = build_project_brief(project, history, inventory, candidates)
        external = await read_project_sources(
            settings=settings, source=source, project_id=project_id, team_id=team_id,
            meeting_text=meeting_text,
        )
        brief.update(external)
        logger.info("Linear meeting context mode=%s sources=%d external=%d updates=%d",
                    mode, len(brief), len(external), len(history["nodes"]) if history else 0)
    if history:
        project = {**project, **history["project"], "lastUpdate": latest_project_update(history)}
    return MeetingContext(project, inventory, brief, mode, mode != "off" and history is None)


def action_context(action: Any, context: MeetingContext) -> dict:
    """Render only cited excerpts and trusted links, never model-generated URLs."""
    citations = []
    for ref in action.context_ids:
        entry = context.brief[ref]
        label = str(entry["kind"]).replace("_", " ").title()
        date = str(entry.get("date") or "")[:10]
        if re.fullmatch(r"\d{4}-\d\d-\d\d", date):
            label += " " + date
        link = str(entry.get("link") or "")
        if not re.fullmatch(r"https://(?:linear\.app|github\.com|docs\.google\.com|(?:www\.)?notion\.so)/[^\s<>|()]+", link):
            link = ""
        citations.append({"label": label, "link": link})
    note = action.context_note or ""
    if re.search(r"(?i)@|[<>]|(?:https?://|www\.)", note):
        note = ""
    return {"note": note, "citations": citations}
