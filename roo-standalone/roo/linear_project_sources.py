"""Optional, request-scoped public evidence for one approved Linear destination."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

logger = logging.getLogger(__name__)


class _Document(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{10,160}$")
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class _Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: str = Field(pattern=r"^T[A-Z0-9]+$")
    channel_id: str = Field(pattern=r"^C[A-Z0-9]+$")
    requester_slack_id: str = Field(pattern=r"^[UW][A-Z0-9]+$")
    team_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    project_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    drive: _Document | None = None
    notion: _Document | None = None
    github_repos: list[str] = Field(default_factory=list, max_length=10)


_BINDINGS = TypeAdapter(list[_Binding])
_GITHUB = re.compile(
    r"(?<![\w/:])https://github\.com/([\w-]+/[\w-][\w.-]*)/(pull|issues)/([1-9][0-9]{0,9})"
    r"(?=$|[\s|>#?)]|[.,;!](?:\s|$))", re.ASCII,
)


async def _get(client: httpx.AsyncClient, url: str, *, headers=None, plain=False):
    async with client.stream("GET", url, headers=headers) as response:
        expected = "text/plain" if plain else "application/json"
        if response.status_code != 200 or response.headers.get("content-type", "").split(";")[0] != expected:
            raise ValueError("Unavailable evidence")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > 256_000:
                raise ValueError("Evidence exceeds byte limit")
            body.extend(chunk)
        return body.decode("utf-8-sig") if plain else json.loads(body)


def _reviewed(doc: _Document, text: str) -> str:
    normalized = " ".join(text.split())
    if not normalized or hashlib.sha256(normalized.encode()).hexdigest() != doc.sha256:
        raise ValueError("Document needs review")
    return normalized


async def _drive(client, doc: _Document) -> dict:
    url = f"https://docs.google.com/document/d/{doc.id}"
    text = await _get(client, f"{url}/export?format=txt", plain=True)
    return {"kind": "drive", "link": url, "text": _reviewed(doc, text), "date": None}


async def _notion(client, doc: _Document, token: str) -> dict:
    page_id = str(UUID(doc.id))
    headers = {"Authorization": f"Bearer {token}", "Notion-Version": "2026-03-11"}
    page = await _get(client, f"https://api.notion.com/v1/pages/{page_id}", headers=headers)
    if (page["id"] != page_id or not page.get("public_url")
            or page.get("archived") or page.get("in_trash")):
        raise ValueError("Page is unavailable")
    blocks = await _get(client, f"https://api.notion.com/v1/blocks/{page_id}/children?page_size=50", headers=headers)
    if blocks["has_more"] is not False:
        raise ValueError("Document too long")
    lines = []
    for block in blocks["results"]:
        if block["type"] in {"paragraph", "heading_1", "heading_2", "heading_3",
                              "bulleted_list_item", "numbered_list_item"}:
            lines.append("".join(run["plain_text"] for run in block[block["type"]]["rich_text"]))
    return {"kind": "notion", "link": "https://www.notion.so/" + page_id.replace("-", ""),
            "text": _reviewed(doc, " ".join(lines)), "date": page.get("last_edited_time")}


async def _github(client, repo: str, kind: str, number: str) -> dict:
    path = "pulls" if kind == "pull" else "issues"
    url = f"https://github.com/{repo}/{kind}/{number}"
    row = await _get(client, f"https://api.github.com/repos/{repo}/{path}/{number}")
    if row["html_url"].lower() != url.lower() or row["state"] not in {"open", "closed"}:
        raise ValueError("Unexpected GitHub item")
    title = " ".join(row["title"].split())
    status = row["state"]
    if kind == "pull" and row.get("merged_at"):
        status = f"merged {row['merged_at']} (deployment unknown)"
    return {"kind": "github", "link": url, "date": row.get("updated_at"),
            "text": f"{repo} {kind} #{number} ({status}) {title}"}


async def read_project_sources(*, settings, source: dict, project_id: str, team_id: str,
                               meeting_text: str) -> dict[str, dict]:
    """Require a unique binding for the exact signed request and resolved destination."""
    if getattr(settings, "ROO_SURFACE", None) != "public":
        return {}
    try:
        bindings = _BINDINGS.validate_json(getattr(settings, "LINEAR_PROJECT_SOURCES_JSON", "[]"))
    except ValueError:
        logger.warning("Invalid Linear project source bindings")
        return {}
    matches = [
        b for b in bindings
        if b.project_id == project_id and b.team_id == team_id
        and b.workspace_id == source.get("workspace_id") and b.channel_id == source.get("channel_id")
        and b.requester_slack_id == source.get("requester_slack_id")
    ]
    if len(matches) != 1:
        return {}
    binding = matches[0]
    token = getattr(settings, "LINEAR_PROJECT_NOTION_READ_TOKEN", None)
    evidence = {}
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=3) as client:
        async def collect(key, reader, *args):
            try:
                async with asyncio.timeout(4):
                    row = await reader(client, *args)
                limit = 300 if reader is _github else 1200
                date = datetime.fromisoformat(row["date"]).isoformat() if row["date"] else ""
                evidence[key] = {
                    **row, "project_id": project_id, "snapshot_at": datetime.now(timezone.utc).isoformat(),
                    "date": date, "status": "current" if date else "unknown",
                    "text": row["text"][:limit], "truncated": len(row["text"]) > limit,
                }
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError, TimeoutError, httpx.HTTPError) as exc:
                logger.info("Linear optional source skipped kind=%s reason=%s", key, type(exc).__name__)

        jobs = []
        if binding.drive:
            jobs.append(collect("drive", _drive, binding.drive))
        if binding.notion and token:
            jobs.append(collect("notion", _notion, binding.notion, token))
        approved = {repo.lower() for repo in binding.github_repos}
        seen = set()
        for match in _GITHUB.finditer(meeting_text):
            repo, kind, number = match.groups()
            key = (repo.lower(), kind, number)
            if key[0] in approved and key not in seen:
                seen.add(key)
                jobs.append(collect(f"github{len(seen)}", _github, repo, kind, number))
                if len(seen) == 2:
                    break
        await asyncio.gather(*jobs)
    logger.info("Linear optional sources loaded=%d attempted=%d", len(evidence), len(jobs))
    return {key: evidence[key] for key in sorted(evidence)}
