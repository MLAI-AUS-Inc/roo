import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from roo import coworking_booking_intents as intents
from roo.coworking_messages import (
    COMMITTEE_BOOKING_REQUIRED,
    COMMITTEE_BOOKING_REQUIRED_MESSAGE,
    NO_FOOD_REMINDER,
)
from roo.skills.executor import SkillExecutor


DATE = "2026-12-26"
REMINDER = "A committee member will open the space."


def rejection():
    request = httpx.Request("POST", "https://backend.test/coworking/")
    response = httpx.Response(400, request=request, json={
        "code": COMMITTEE_BOOKING_REQUIRED,
        "error": COMMITTEE_BOOKING_REQUIRED_MESSAGE,
    })
    return httpx.HTTPStatusError("rejected", request=request, response=response)


@pytest.mark.asyncio
async def test_immediate_refusal_uses_backend_reason(monkeypatch):
    notify = AsyncMock()
    monkeypatch.setattr("roo.skills.executors.mlai_points.notify_coworking_cover_needed", notify)
    message = await SkillExecutor()._format_coworking_booking_rejection(
        client=Mock(), target_user_id="UMEMBER", requested_by_user_id="UMEMBER",
        booking_date=DATE, channel_id="C123", thread_ts="111.222",
        admin_checkin=False, exc=rejection(),
    )
    assert message == (
        f"🛑 I couldn't book you in for *{DATE}*: {COMMITTEE_BOOKING_REQUIRED_MESSAGE}"
    )
    notify.assert_awaited_once_with(DATE)


@pytest.mark.asyncio
@pytest.mark.parametrize("is_batch", [False, True])
async def test_queued_refusal_saves_terminal_reason_and_delivers_it(monkeypatch, is_batch):
    notify = AsyncMock()
    monkeypatch.setattr(intents, "notify_coworking_cover_needed", notify)
    mutation = {
        "id": 1, "locked_by": "worker", "idempotency_key": "coworking:test",
        "booking_date": DATE, "channel_id": "C123", "thread_ts": "111.222",
        "slack_user_id": "UMEMBER", "requested_by_slack_id": "UMEMBER",
    }
    if is_batch:
        mutation["requested_by_slack_id"] = "UADMIN"
    status = "batch_blocked" if is_batch else "blocked"
    store = Mock(spec=intents.CoworkingBookingIntentStore)
    store.batch_target_user_ids.return_value = ["UMEMBER"]
    store.reserve_notification.return_value = {
        **mutation, "notification_locked_by": "notifier",
        "status": status, "last_error": COMMITTEE_BOOKING_REQUIRED,
    }
    store.mark_notification_delivered.return_value = {"notification_status": "delivered"}
    client = SimpleNamespace(
        book_coworking=AsyncMock(side_effect=rejection()),
        book_coworking_many=AsyncMock(side_effect=rejection()),
    )
    send = Mock(return_value=True)
    alternate_send = Mock()
    monkeypatch.setattr(intents, "_safe_send_dm", send if is_batch else alternate_send)
    monkeypatch.setattr(intents, "_safe_post_message", alternate_send if is_batch else send)

    process = (intents.process_coworking_booking_batch_intent if is_batch
               else intents.process_coworking_booking_intent)
    outcome = await process(mutation, store=store, client=client)

    assert outcome["status"] == status
    assert outcome["notification_status"] == "delivered"
    notify.assert_awaited_once_with(DATE)
    blocked = store.mark_batch_blocked if is_batch else store.mark_blocked
    assert blocked.call_args.kwargs["error"] == COMMITTEE_BOOKING_REQUIRED
    store.mark_retryable_failure.assert_not_called()
    store.mark_batch_retryable_failure.assert_not_called()
    message = send.call_args.kwargs["text"]
    assert "Stone & Chalk requires a committee member on site" in message
    assert "No committee member has booked for that date yet." in message
    if is_batch:
        assert f"No bookings were created for *{DATE}*." in message
    alternate_send.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [None, True])
async def test_recovered_confirmation_renders_optional_reminder(monkeypatch, flag):
    booking = {
        "id": "00000000-0000-4000-8000-000000000001", "date": DATE, "status": "booked",
        "points_cost": 8, "standard_points_cost": 8,
        "monthly_update_discount_applied": False,
        "founder_tools_explicitly_linked": False,
        "founder_tools_connection_type": None, "founder_tools_account_linked": False,
        "operation_replayed": True, "operation_booking_current_status": "booked",
    }
    if flag is not None:
        booking["committee_check_in_required"] = flag
    store = Mock(spec=intents.CoworkingBookingIntentStore)
    store.mark_notification_delivered.return_value = {"notification_status": "delivered"}
    client = SimpleNamespace(
        get_balance=AsyncMock(return_value={"balance": 16}),
        get_my_bookings=AsyncMock(return_value=[{"id": booking["id"], "status": "booked"}]),
    )
    send = Mock(return_value=True)
    monkeypatch.setattr(intents, "_safe_post_message", send)
    outcome = await intents.deliver_coworking_booking_notification({
        "id": 1, "notification_locked_by": "notifier", "booking_date": DATE,
        "slack_user_id": "UMEMBER", "channel_id": "D123", "status": "confirmed",
        "backend_result_json": json.dumps(booking),
    }, store=store, client=client)
    assert outcome["notification_status"] == "delivered"
    message = send.call_args.kwargs["text"]
    assert NO_FOOD_REMINDER in message
    assert (REMINDER in message) is bool(flag)
    if flag:
        assert "drop a message in the coworking channel" in message


@pytest.mark.asyncio
async def test_direct_profile_check_in_uses_the_same_reminder():
    client = SimpleNamespace(book_coworking_for_profile=AsyncMock(return_value={
        "points_cost": 8, "committee_check_in_required": True,
    }))
    message = await SkillExecutor()._book_coworking_for_profile(
        client=client, admin_user_id="UADMIN",
        recipient=SimpleNamespace(profile_id="profile", display_name="Member"),
        booking_date=DATE, channel_id="C123",
    )
    assert f"{NO_FOOD_REMINDER}\n{REMINDER}" in message
    assert "drop a message in this channel to check what time they’ll be there." in message


@pytest.mark.asyncio
async def test_profile_refusal_requests_public_cover(monkeypatch):
    notify = AsyncMock()
    monkeypatch.setattr("roo.skills.executors.mlai_points.notify_coworking_cover_needed", notify)
    message = await SkillExecutor()._book_coworking_for_profile(
        client=SimpleNamespace(book_coworking_for_profile=AsyncMock(side_effect=rejection())),
        admin_user_id="UADMIN", recipient=SimpleNamespace(profile_id="profile", display_name="Member"),
        booking_date=DATE, channel_id="COTHER",
    )
    assert COMMITTEE_BOOKING_REQUIRED_MESSAGE in message
    notify.assert_awaited_once_with(DATE)


@pytest.mark.asyncio
async def test_immediate_batch_refusal_requests_public_cover(monkeypatch):
    notify = AsyncMock()
    monkeypatch.setattr("roo.skills.executors.mlai_points.notify_coworking_cover_needed", notify)
    store = Mock()
    intent = {
        "id": 1, "locked_by": "worker", "idempotency_key": "batch-key",
        "requested_by_slack_id": "UADMIN", "booking_date": DATE,
    }
    store.record_batch_intent.return_value = intent
    store.reserve_batch_for_processing.return_value = intent
    store.batch_target_user_ids.return_value = ["UMEMBER"]
    monkeypatch.setattr("roo.skills.executors.mlai_points.get_coworking_intent_store", lambda: store)
    message = await SkillExecutor()._book_coworking_many_for_admin(
        client=SimpleNamespace(book_coworking_many=AsyncMock(side_effect=rejection())),
        admin_user_id="UADMIN", target_user_ids=["UMEMBER"],
        booking_date=DATE, channel_id="COTHER", thread_ts="111.222",
    )
    assert COMMITTEE_BOOKING_REQUIRED_MESSAGE in message
    notify.assert_awaited_once_with(DATE)


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code,code", [
    (400, "insufficient_balance"), (400, "capacity_full"),
    (403, COMMITTEE_BOOKING_REQUIRED), (500, COMMITTEE_BOOKING_REQUIRED),
    (409, "last_committee_cancellation_blocked"),
])
async def test_unrelated_refusal_does_not_request_cover(monkeypatch, status_code, code):
    notify = AsyncMock()
    monkeypatch.setattr("roo.skills.executors.mlai_points.notify_coworking_cover_needed", notify)
    request = httpx.Request("POST", "https://backend.test/coworking/")
    exc = httpx.HTTPStatusError("rejected", request=request, response=httpx.Response(
        status_code, request=request, json={"code": code, "error": "Booking unavailable."},
    ))
    await SkillExecutor()._format_coworking_booking_rejection(
        client=Mock(), target_user_id="UMEMBER", requested_by_user_id="UMEMBER",
        booking_date=DATE, channel_id="C123", thread_ts=None,
        admin_checkin=False, exc=exc,
    )
    notify.assert_not_awaited()
