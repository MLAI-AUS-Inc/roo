from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from roo import coworking_coverage_notice as notices


@pytest.fixture
def notice(monkeypatch, tmp_path):
    settings = SimpleNamespace(
        ROO_SURFACE="public",
        COWORKING_COVERAGE_NOTICE_ENABLED=True,
        COWORKING_REPORT_SLACK_TEAM_ID="T123",
        COWORKING_REPORT_SLACK_CHANNEL_ID="C123",
        COWORKING_INTENTS_DB_PATH=str(tmp_path / "intents.db"),
    )
    identity = Mock(return_value={"team_id": "T123"})
    post = Mock(return_value={"ok": True})
    monkeypatch.setattr(notices, "get_settings", lambda: settings)
    monkeypatch.setattr(notices, "get_slack_app_identity", identity)
    monkeypatch.setattr(notices, "post_message", post)
    return settings, identity, post


@pytest.mark.asyncio
async def test_posts_public_date_only_notice_and_persists_deduplication(notice):
    _, _, post = notice
    assert await notices.notify_coworking_cover_needed("2099-12-26")
    assert not await notices.notify_coworking_cover_needed("2099-12-26")
    post.assert_called_once()
    call = post.call_args.kwargs
    assert call["channel"] == "C123"
    assert call["thread_ts"] is None
    assert "2099-12-26" in call["text"]
    assert "please book that date" in call["text"]
    assert "<@" not in call["text"]
    assert "points" not in call["text"].lower()
    assert await notices.notify_coworking_cover_needed("2099-12-27")
    assert post.call_count == 2


def test_concurrent_refusals_share_one_receipt(notice):
    _, _, post = notice
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(notices._notify, ["2099-12-26"] * 8))
    assert results.count(True) == 1
    post.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [{"ok": False}, RuntimeError("Slack unavailable")])
async def test_failed_notice_can_retry_with_same_slack_message_id(notice, failure):
    _, _, post = notice
    post.side_effect = [failure, {"ok": True}]
    assert not await notices.notify_coworking_cover_needed("2099-12-26")
    assert await notices.notify_coworking_cover_needed("2099-12-26")
    assert post.call_args_list[0].kwargs["client_msg_id"] == post.call_args_list[1].kwargs["client_msg_id"]


@pytest.mark.asyncio
async def test_slack_duplicate_counts_as_delivered(notice):
    _, _, post = notice
    post.return_value = {"ok": False, "error": "duplicate_message"}
    assert await notices.notify_coworking_cover_needed("2099-12-26")
    assert not await notices.notify_coworking_cover_needed("2099-12-26")
    post.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("setting,value", [
    ("ROO_SURFACE", "admin"),
    ("COWORKING_COVERAGE_NOTICE_ENABLED", False),
    ("COWORKING_REPORT_SLACK_TEAM_ID", ""),
    ("COWORKING_REPORT_SLACK_CHANNEL_ID", ""),
    ("COWORKING_REPORT_SLACK_CHANNEL_ID", "D123"),
    ("COWORKING_REPORT_SLACK_CHANNEL_ID", "G123"),
])
async def test_disabled_or_invalid_destination_never_calls_slack(notice, setting, value):
    settings, identity, post = notice
    setattr(settings, setting, value)
    assert not await notices.notify_coworking_cover_needed("2099-12-26")
    identity.assert_not_called()
    post.assert_not_called()


@pytest.mark.asyncio
async def test_wrong_workspace_never_posts(notice):
    _, identity, post = notice
    identity.return_value = {"team_id": "TOTHER"}
    assert not await notices.notify_coworking_cover_needed("2099-12-26")
    post.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("day", ["2000-01-01", "not-a-date", "2099-02-30", "20991226"])
async def test_invalid_or_past_date_never_calls_slack(notice, day):
    _, identity, post = notice
    assert not await notices.notify_coworking_cover_needed(day)
    identity.assert_not_called()
    post.assert_not_called()
