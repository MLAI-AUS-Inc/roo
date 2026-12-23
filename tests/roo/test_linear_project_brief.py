"""Offline checks for bounded, same-project Linear context."""

from copy import deepcopy

import pytest

from roo.linear_project_brief import build_project_brief, latest_project_update, valid_project_history
from roo.linear_project_context import ProjectIssueInventory


@pytest.fixture
def project():
    return {
        "id": "p", "description": "Make guest links reliable.",
        "lead": {"email": "not-for-inference"}, "url": "https://linear.app/team/project/p",
    }


@pytest.fixture
def inventory():
    return ProjectIssueInventory("p", complete=True, snapshot_at="2026-12-21T20:00:00Z")


def test_update_page_supplies_purpose_and_history_in_publication_order(project, inventory):
    history = {
        "project": {
            "id": "p", "content": "Transient errors only. Exclude password resets.",
            "targetDate": "2027-01-15", "updatedAt": "2026-12-20T01:00:00Z",
        },
        "nodes": [
            {"createdAt": "2026-12-20T11:00:00+11:00", "body": "Waiting on staging."},
            {"createdAt": "2026-12-18", "updatedAt": "2026-12-21", "body": "Edited old report."},
            {"createdAt": "invalid", "body": "Can’t establish timing."},
            {"createdAt": "2026-12-20T01:30:00Z", "body": "Blocked by testing.", "health": "atRisk",
             "user": {"email": "not-for-inference"}, "url": "https://linear.app/team/project-update/2"},
            {"createdAt": "2026-12-19", "body": "Initial test."},
        ],
        "truncated": False, "snapshotAt": "2026-12-21T20:02:00Z",
    }
    before = deepcopy(history)
    brief = build_project_brief(project, history, inventory, [])
    assert latest_project_update(history) == history["nodes"][3]
    assert before == history
    assert list(brief) == ["project", "update_1", "update_2", "update_3"]
    assert "Make guest links reliable." in brief["project"]["text"]
    assert "Exclude password resets." in brief["project"]["text"]
    assert "2027-01-15" in brief["project"]["text"]
    assert "not-for-inference" not in str(brief)
    assert brief["update_1"]["text"] == "Blocked by testing."
    assert brief["update_1"]["health"] == "atRisk"
    assert brief["update_1"]["link"].endswith("/2")
    assert brief["update_1"]["omitted_count"] == 2
    assert brief["update_2"]["text"] == "Waiting on staging."
    assert brief["update_2"]["status"] == "superseded"
    assert all(row["project_id"] == "p" and row["snapshot_at"].startswith("2026-12-21T20:02") for row in brief.values())


@pytest.mark.parametrize("page", [
    None, {"truncated": True}, {"project": {"id": "elsewhere"}},
    {"nodes": [{"body": "hidden", "project": {"id": "other"}, "createdAt": "2026-12-20"}]},
])
def test_optional_history_fails_closed_without_losing_scoped_summary(project, inventory, page):
    if page:
        page = {
            "truncated": False, "project": {"id": "p", "description": "hidden"},
            "nodes": [{"body": "hidden", "createdAt": "2026-12-20"}], **page,
        }
    result = build_project_brief(project, page, inventory, [])
    assert list(result) == ["project"]
    assert result["project"]["text"] == project["description"]
    assert result["project"]["status"] == "unknown"


def test_no_context_for_unverified_project_or_incomplete_inventory(project, inventory):
    assert not build_project_brief({"id": "wrong"}, None, inventory, [])
    inventory.complete = False
    assert not build_project_brief(project, None, inventory, [])
    inventory.complete = True
    inventory.issues = [{"id": "i", "project": {"id": "other"}, "title": "hidden"}]
    assert not build_project_brief(project, None, inventory, [{"title": "hidden"}])


def test_budgets_and_round_robin_preserve_closed_and_active_matches(project, inventory):
    project["description"] = "D" * 5000
    project["content"] = "Omit invoicing. " + "C" * 5000
    project["url"] = "https://linear.app@untrusted.invalid/p"
    history = {
        "truncated": False, "project": {"id": "p"},
        "nodes": [{"createdAt": "2026-12-18", "body": c * 3000} for c in "abc"],
    }
    inventory.issues = [
        {"id": str(i), "title": f"Fix error {i}", "description": "x" * 800, "state": {"type": "started"}}
        for i in range(12)
    ]
    inventory.issues[0]["completedAt"] = "2026-12-10T08:00:00Z"
    inventory.issues[1]["canceledAt"] = "2026-12-13T08:00:00Z"
    brief = build_project_brief(project, history, inventory, [{}] + [{"title": f"Fix error {i}"} for i in range(3)])
    assert brief["project"]["link"] == ""
    assert "Omit invoicing" in brief["project"]["text"]
    assert brief["update_1"]["status"] == "disputed"
    assert all(row["truncated"] for row in brief.values())
    assert len(brief["project"]["text"]) <= 2500
    assert sum(len(row["text"]) for row in brief.values() if row["kind"] == "update") <= 3000
    issues = [row for row in brief.values() if row["kind"] == "issue"]
    assert len(issues) == 8 and sum(len(row["text"]) for row in issues) <= 5000
    assert issues[0]["omitted_count"] == 4
    assert [row["issue_id"] for row in issues[:3]] == ["0", "1", "2"]
    assert "completed" in issues[0]["text"]
    assert issues[0]["date"].startswith("2026-12-10")
    assert "canceled" in issues[1]["text"]
    assert "started" in issues[2]["text"]


@pytest.mark.parametrize("key", ["projectId", "project_id"])
def test_contradictory_project_scope_invalidates_history(key):
    page = {"project": {"id": "p"}, "nodes": [{key: "other"}], "truncated": False}
    assert not valid_project_history(page, "p")


def test_unknown_dates_are_never_promoted_to_latest_update():
    assert latest_project_update({"nodes": []}) is None
    assert latest_project_update({"nodes": [{"body": "Old", "updatedAt": "2026-12-20"}]}) is None
