"""Narrow Notion writer for the dated MLAI Meeting Notes data source."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
from uuid import UUID

import httpx

from .agenda_format import Entry, unescape
from .agenda_request import WEB_LINK, AgendaRequest
from .community.storage import locked, save

_HEADINGS = {"heading_1", "heading_2", "heading_3"}
_UNCERTAIN = (
    "I couldn't verify the agenda item in Notion. Please check the meeting note "
    "before trying again. I won't repeat an unconfirmed write."
)


class AgendaConflict(Exception):
    """A lookup did not identify a unique, safe target."""


def _text(content: str, url: str | None = None) -> dict:
    value = {"content": content}
    if url:
        value["link"] = {"url": url}
    return {"type": "text", "text": value}


def _bullet(entry: Entry, source: str) -> dict:
    """Notion text spans keep authors, prose and link destinations independent."""
    spans = [_text(f"[{entry.author}] {entry.summary} ")]
    for label, url in entry.references:
        spans.extend([_text(label, url), _text(" · ")])
    spans.append(_text("Slack request", source))
    return {"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": spans}}


def _identifier(obj: dict) -> str:
    return str(UUID(obj["id"]))


def _checked_page(page: dict, data_source: str, title: str) -> str:
    name = "".join(span["plain_text"] for span in page["properties"]["Name"]["title"])
    if (page.get("object") != "page" or page.get("in_trash") is not False or page.get("is_locked")
            or page["parent"].get("type") != "data_source_id"
            or str(UUID(page["parent"]["data_source_id"])) != data_source or name != title):
        raise AgendaConflict
    return _identifier(page)


def _response(result: httpx.Response) -> dict:
    result.raise_for_status()
    data = result.json()
    if not isinstance(data, dict) or data.get("object") == "error":
        raise ValueError("Unexpected Notion response")
    return data


def _results(result: httpx.Response) -> dict:
    data = _response(result)
    if (data.get("object") != "list" or not isinstance(data.get("results"), list)
            or not isinstance(data.get("has_more"), bool)
            or data.get("request_status", {}).get("type") == "incomplete"):
        raise ValueError("Incomplete Notion results")
    return data


def _find_note(client: httpx.Client, data_source: str, request: AgendaRequest) -> str | None:
    # Query by date, then validate the whole title. A near match needs a human
    # check, not a second page. "Created" can be weeks before the actual meeting.
    rows = _results(client.post(f"data_sources/{data_source}/query", json={
        "filter": {"property": "Name", "title": {"contains": request.day.isoformat()}},
        "page_size": 2,
    }))
    if rows["has_more"] or len(rows["results"]) > 1:
        raise AgendaConflict
    if not rows["results"]:
        return None
    return _checked_page(rows["results"][0], data_source, f"{request.day} Meeting Notes")


def _blocks(client: httpx.Client, page: str) -> list[dict]:
    blocks = []
    params = {"page_size": 100}
    for _ in range(10):
        data = _results(client.get(f"blocks/{page}/children", params=params))
        for block in data["results"]:
            if (block.get("object") != "block" or block.get("in_trash") is not False
                    or str(UUID(block["parent"]["page_id"])) != page):
                raise AgendaConflict
            blocks.append(block)
        if not data["has_more"]:
            return blocks
        cursor = data.get("next_cursor")
        if not cursor or cursor == params.get("start_cursor"):
            break
        params["start_cursor"] = cursor
    raise AgendaConflict


def _section(blocks: list[dict]) -> list[dict]:
    """Include the heading and stop before the next section."""
    start = end = None
    for index, block in enumerate(blocks):
        kind = block["type"]
        if kind not in _HEADINGS:
            continue
        title = "".join(span["plain_text"] for span in block[kind]["rich_text"])
        if title.strip().rstrip(":").casefold() == "agenda":
            if start is not None or block[kind].get("is_toggleable"):
                raise AgendaConflict
            start = index
        elif start is not None and end is None:
            end = index
    return blocks[start:end] if start is not None else []


def _signature(block: dict) -> list[tuple[str, str | None]]:
    """Compare text and link targets even when Notion coalesces adjacent spans."""
    result = []
    for span in block.get("bulleted_list_item", {}).get("rich_text", []):
        if span.get("type") != "text":
            return []
        value = span["text"]
        content = value["content"]
        url = (value.get("link") or {}).get("url")
        if result and result[-1][1] == url:
            content = result.pop()[0] + content
        result.append((content, url))
    return result


def _fingerprint(block: dict) -> str:
    return hashlib.sha256(json.dumps(_signature(block)).encode()).hexdigest()


def _same_link_item(block: dict, target: str) -> bool:
    """Recognise a standalone resubmission, including a hand-written Slack mention."""
    spans = block.get("bulleted_list_item", {}).get("rich_text", [])
    if (len(spans) >= 3 and spans[-1].get("plain_text") == "Slack request"
            and spans[-2].get("plain_text") == " · "):
        spans = spans[:-2]
    if len(spans) == 2 and re.match(r"^\[[^]]+\] ", spans[0].get("plain_text", "")):
        spans = spans[1:]
    return len(spans) == 1 and (spans[0].get("text", {}).get("link") or {}).get("url") == target


def _legacy_topic(item: str) -> list[tuple[str, str | None]]:
    """Original Roo bullets ended with a separator and Slack request."""
    spans = []
    start = 0
    for match in WEB_LINK.finditer(item):
        url = unescape(match[1] or match[3])
        if match.start() > start:
            spans.append((unescape(item[start:match.start()]), None))
        spans.append((unescape(match[2]) if match[2] else url, url))
        start = match.end()
    spans.append((unescape(item[start:]) + " · ", None))
    return spans


def _receipt(page: str, blocks: list[dict], bullet: dict, title: str, *, added: bool,
             previous: str = "", standalone: str = "", legacy: tuple = ()) -> str | None:
    """Only a matching bullet and Slack source in the right section prove success."""
    expected = _signature(bullet)
    section = _section(blocks)
    for block in blocks:
        actual = _signature(block)
        # New writes always require exact read-back including author, references and source.
        existing = not added and (
            (previous and _fingerprint(block) == previous)
            or (standalone and _same_link_item(block, standalone))
            or (legacy and actual and tuple(actual[:-1]) == legacy
                and actual[-1][0] == "Slack request" and actual[-1][1])
        )
        if (actual == expected or existing) and block in section:
            url = f"https://www.notion.so/{UUID(page).hex}#{UUID(block['id']).hex}"
            message = "Added to" if added else "Already on"
            return f"{message} the committee agenda in <{url}|{title}>."
        if any(link == expected[-1][1] for _, link in actual):
            raise AgendaConflict
    return None


def _write(client: httpx.Client, data_source: str, title: str, page: str | None,
           section: list[dict], bullet: dict) -> str:
    children = [bullet]
    if not section:
        # Match the committee's Pre Meeting Notes template in a single write.
        children.insert(0, {"object": "block", "type": "heading_1",
                            "heading_1": {"rich_text": [_text("Agenda")]}})
    if page is None:
        created = _response(client.post("pages", json={
            "parent": {"type": "data_source_id", "data_source_id": data_source},
            "properties": {"Name": {"title": [_text(title)]}},
            "children": children,
        }))
        return _checked_page(created, data_source, title)
    body = {"children": children}
    if section:
        body["position"] = {"type": "after_block", "after_block": {"id": _identifier(section[-1])}}
    _response(client.patch(f"blocks/{page}/children", json=body))
    return page


def _save_locked(client: httpx.Client, data_source: str, request: AgendaRequest,
                 entry: Entry, source: str, pending: Path) -> str:
    bullet = _bullet(entry, source)
    title = f"{request.day} Meeting Notes"
    page = _find_note(client, data_source, request)
    blocks = _blocks(client, page) if page else []
    section = _section(blocks)
    if pending.exists():
        # Even a different incoming request can verify a previously lost response.
        reservation = json.loads(pending.read_text())
        if not any(_fingerprint(block) == reservation for block in section):
            return _UNCERTAIN
        pending.unlink()
    # A retry may render differently. Bind the original topic and URLs to the
    # actual bullet digest. Never attest to anything absent from the live section.
    urls = [url for _, url in entry.references]
    key = [entry.topic, urls, entry.file_ids]
    digest = hashlib.sha256(json.dumps(key).encode()).hexdigest()
    index = pending.with_suffix(f".{digest}.topic")
    if page:
        legacy = _legacy_topic(request.item)
        receipt = _receipt(
            page, blocks, bullet, title, added=False,
            previous=json.loads(index.read_text()) if index.exists() else "",
            standalone=urls[0] if not entry.topic and not entry.file_ids and len(urls) == 1 else "",
            legacy=tuple(legacy) if not entry.file_ids else (),
        )
        if receipt:
            return receipt

    # Persist a reservation before sending, including across worker death.
    save(index, _fingerprint(bullet))
    save(pending, _fingerprint(bullet))
    try:
        page = _write(client, data_source, title, page, section, bullet)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in {400, 401, 403, 404, 409, 429}:
            pending.unlink()
            return "Notion declined the agenda change. I haven't saved the item."
        raise

    # A refusal or timeout during verification cannot disprove the write.
    # Allow a short indexing delay, retrying reads only.
    for delay in (0, 0.6):
        if delay:
            time.sleep(delay)
        if _find_note(client, data_source, request) == page:
            receipt = _receipt(page, _blocks(client, page), bullet, title, added=True)
            if receipt:
                pending.unlink()
                return receipt
    return _UNCERTAIN


def notion_client(token: str) -> httpx.Client:
    if not re.fullmatch(r"(?:ntn_|secret_)[A-Za-z0-9_.-]{20,512}", token):
        raise ValueError("Missing dedicated connection")
    return httpx.Client(
        base_url="https://api.notion.com/v1/", timeout=6, trust_env=False,
        headers={"Authorization": f"Bearer {token}", "Notion-Version": "2026-03-11"},
    )


def add_item(settings, request: AgendaRequest, source: str, entry: Entry) -> str:
    """Run off the event loop. Serialize writers sharing Roo's persistent volume."""
    root = Path(settings.COMMITTEE_AGENDA_DIR)
    data_source = str(UUID(settings.COMMITTEE_AGENDA_DATA_SOURCE_ID))
    pending = root / f"{data_source}-{request.day}.pending"
    try:
        token = (root / "notion-token").read_text().strip()
        with locked(pending), notion_client(token) as client:
            return _save_locked(client, data_source, request, entry, source, pending)
    except AgendaConflict:
        if pending.exists():
            return _UNCERTAIN
        return (f"I couldn't identify one editable {request.day} Meeting Notes page and agenda. "
                "Please check the title and headings in Notion. I haven't added anything.")
    except (OSError, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"COMMITTEE_AGENDA_UNAVAILABLE error_type={type(exc).__name__}")
        if pending.exists():
            return _UNCERTAIN
        return "I couldn't access the meeting notes in Notion. I haven't added an agenda item."
