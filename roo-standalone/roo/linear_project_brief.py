"""Request-local, citable Linear evidence. No model calls, writes or persistent cache."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from itertools import zip_longest

from .linear_project_context import ProjectIssueInventory, shortlist_project_issues


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _date(value: object) -> str:
    """Compare timestamps as UTC instants, including offsets and fractional seconds."""
    try:
        parsed = datetime.fromisoformat(_text(value))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        return ""


def _in_scope(row: dict, project_id: str) -> bool:
    # The project endpoint scopes rows lacking an embedded project. Reject
    # explicit contradictions even when the surrounding page is correct.
    return (
        row.get("projectId", project_id) == project_id
        and row.get("project_id", project_id) == project_id
        and ("project" not in row or (
            isinstance(row["project"], dict) and row["project"].get("id") == project_id
        ))
    )


def valid_project_history(page: object, project_id: str) -> bool:
    """Accept only a fully paged history for the exact resolved project."""
    return (
        bool(project_id)
        and isinstance(page, dict) and page.get("truncated") is False
        and isinstance(page.get("project"), dict) and page["project"].get("id") == project_id
        and isinstance(page.get("nodes"), list)
        and all(isinstance(row, dict) and _in_scope(row, project_id) for row in page["nodes"])
    )


def _dated_updates(rows: list[dict]) -> list[tuple[str, dict]]:
    # An edit to a historical update does not make it the current report.
    dated = []
    for row in rows:
        date = _date(row.get("createdAt"))
        if date and _text(row.get("body")):
            dated.append((date, row))
    dated.sort(key=lambda item: item[0], reverse=True)
    return dated


def latest_project_update(history: dict) -> dict | None:
    """Select the most recent dated report from validated project history."""
    dated = _dated_updates(history["nodes"])
    return dated[0][1] if dated else None


def _excerpt(kind: str, row: dict, project_id: str, snapshot: str, text: str, limit: int) -> dict:
    link = _text(row.get("url"))
    return {
        "kind": kind,
        "project_id": project_id,
        "snapshot_at": _date(snapshot),
        "date": _date(row.get("updatedAt")) or _date(row.get("createdAt")),
        "link": link if re.fullmatch(r"https://linear\.app/[a-zA-Z0-9_./%-]{1,400}", link) else "",
        "text": text[:limit],
        "truncated": len(text) > limit,
        "status": "current",
    }


def _project_text(project: dict) -> tuple[str, bool]:
    description = _text(project.get("description"))
    content = _text(project.get("content"))
    target = _date(project.get("targetDate"))
    # Leave room for the long-form brief even if the summary alone is oversized.
    shortened = bool(content) and len(description) > 900
    if shortened:
        description = description[:899] + "…"
    status = project.get("status")
    phase = _text(status.get("name"))[:80] if isinstance(status, dict) else ""
    fields = [
        f"Target date {target[:10]}" if target else "",
        f"Phase {phase}" if phase else "",
        description,
        content,
    ]
    return "\n".join(dict.fromkeys(field for field in fields if field)), shortened


def _issue_text(row: dict) -> str:
    state = row.get("state") or {}
    state_type = _text(state.get("type")) or "unknown"
    if row.get("canceledAt"):
        state_type = "canceled"
    elif row.get("completedAt"):
        state_type = "completed"
    label = _text(row.get("identifier"))[:48]
    title = _text(row.get("title"))
    return f"{label} [{state_type[:40]}] {title}\n{_text(row.get('description'))}".strip()


def build_project_brief(
    project: dict, updates: dict | None, inventory: ProjectIssueInventory, candidates: list[dict],
) -> dict[str, dict]:
    """Return an allowlisted view of one matched project's evidence, keyed by local source ID."""
    project_id = _text(project.get("id"))
    if not project_id or not inventory.complete or inventory.project_id != project_id:
        return {}
    if any(not _in_scope(issue, project_id) for issue in inventory.issues):
        return {}

    result = {}
    snapshot = inventory.snapshot_at
    history = []
    if updates and valid_project_history(updates, project_id):
        project = {**project, **updates["project"]}
        snapshot = updates.get("snapshotAt") or ""
        history = updates["nodes"]

    text, shortened = _project_text(project)
    if text:
        result["project"] = _excerpt("project", project, project_id, snapshot, text, 2500)
        if not result["project"]["date"]:
            result["project"]["status"] = "unknown"
        if shortened:
            result["project"]["truncated"] = True

    # Older reports are superseded as status snapshots, not as historical evidence.
    dated = _dated_updates(history)
    for index, (date, row) in enumerate(dated[:3], 1):
        entry = _excerpt("update", row, project_id, snapshot, _text(row["body"]), 1000)
        entry["date"] = date
        entry["health"] = _text(row.get("health"))[:30]
        if date != dated[0][0]:
            entry["status"] = "superseded"
        elif len(dated) > 1 and dated[1][0] == date:
            entry["status"] = "disputed"
        if index == 1:
            entry["omitted_count"] = len(history) - min(len(dated), 3)
        result[f"update_{index}"] = entry

    # Round-robin across the candidates so the first action cannot take the
    # entire budget. The complete inventory remains authoritative for matching.
    by_id = {issue["id"]: issue for issue in inventory.issues}
    shortlists = [
        shortlist_project_issues(candidate, inventory, limit=8)
        for candidate in candidates if _in_scope(candidate, project_id)
    ]
    ranked = list(dict.fromkeys(row["id"] for rank in zip_longest(*shortlists) for row in rank if row))
    for index, issue_id in enumerate(ranked[:8], 1):
        issue = by_id[issue_id]
        entry = _excerpt("issue", issue, project_id, inventory.snapshot_at, _issue_text(issue), 625)
        entry["issue_id"] = issue_id
        if not entry["date"]:
            entry["date"] = _date(issue.get("canceledAt")) or _date(issue.get("completedAt"))
        if not entry["date"] and not entry["snapshot_at"]:
            entry["status"] = "unknown"
        if index == 1:
            entry["omitted_count"] = len(by_id) - min(len(ranked), 8)
        result[f"issue_{index}"] = entry
    return result
