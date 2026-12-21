from unittest.mock import AsyncMock, Mock, patch
import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from roo.internal_mentions import handle_internal_mention

PAYLOAD = {
    "text": "Please book me in on 2026-09-08.",
    "user_id": "UMEMBER", "channel_id": "CCOWORK", "thread_ts": "1788838200.000001",
    "post_reply": True, "request_id": "49ef0a0b-bdf4-4aa4-a184-20644cd4e758",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "failed", "cancelled"])
async def test_caller_card_delivery_wakes_waiters_and_cleans_up(outcome, monkeypatch):
    agent = AsyncMock()
    agent.establish_delivered_confirmation = Mock()
    agent._pending_content_factory_card_deliveries = {}
    binding = SimpleNamespace(prerequisite_card_id="card-1")
    agent.handle_mention.return_value = {
        "message": "Scan required", "blocks": [], "confirmation_binding": binding,
    }
    started, release = asyncio.Event(), asyncio.Event()

    async def controlled_post(func, **kwargs):
        started.set()
        await release.wait()
        return {"ok": outcome == "success"}

    monkeypatch.setattr("roo.internal_mentions.asyncio.to_thread", controlled_post)
    task = asyncio.create_task(handle_internal_mention(PAYLOAD, agent))
    await asyncio.wait_for(started.wait(), timeout=2)
    delivery = agent._pending_content_factory_card_deliveries["card-1"]
    assert not delivery.is_set()
    agent.establish_delivered_confirmation.assert_not_called()
    if outcome == "cancelled":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        release.set()
        if outcome == "failed":
            with pytest.raises(HTTPException):
                await task
        else:
            assert (await task)["reply_delivered"] is True
    assert delivery.is_set()
    assert agent._pending_content_factory_card_deliveries == {}
    assert agent.establish_delivered_confirmation.call_count == (outcome == "success")


@pytest.mark.asyncio
async def test_booking_uses_normal_agent_and_posts_its_reply_with_stable_identity():
    agent = AsyncMock()
    agent.handle_mention.return_value = {"message": "Your desk is confirmed", "skill_used": "coworking"}
    with patch("roo.internal_mentions.post_message", return_value={"ok": True}) as post:
        result = await handle_internal_mention(PAYLOAD, agent)
    assert result["reply_delivered"] is True
    agent.handle_mention.assert_awaited_once_with(
        text=PAYLOAD["text"], user_id="UMEMBER", channel_id="CCOWORK",
        thread_ts=PAYLOAD["thread_ts"], confirmation_delivery_mode="caller")
    assert post.call_args.kwargs["client_msg_id"] == PAYLOAD["request_id"]
    assert post.call_args.kwargs["thread_ts"] == PAYLOAD["thread_ts"]


@pytest.mark.asyncio
async def test_replies_are_opt_in_and_suppressed_private_responses_stay_private():
    agent = AsyncMock()
    agent.handle_mention.return_value = {"message": "Private reply handled", "suppress_post": True}
    with patch("roo.internal_mentions.post_message") as post:
        await handle_internal_mention(PAYLOAD, agent)
        await handle_internal_mention({**PAYLOAD, "post_reply": False}, agent)
    post.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("key,value", [("request_id", "bad"), ("channel_id", ""), ("thread_ts", ""), ("user_id", "")])
async def test_invalid_destination_never_runs_booking(key, value):
    agent = AsyncMock()
    with pytest.raises(HTTPException) as error:
        await handle_internal_mention({**PAYLOAD, key: value}, agent)
    assert error.value.status_code == 400
    agent.handle_mention.assert_not_called()


@pytest.mark.asyncio
async def test_failed_reply_is_not_reported_as_delivered():
    agent = AsyncMock()
    agent.handle_mention.return_value = {"message": "Done"}
    with patch("roo.internal_mentions.post_message", return_value={"ok": False}):
        with pytest.raises(HTTPException) as error:
            await handle_internal_mention(PAYLOAD, agent)
    assert error.value.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [False, True])
async def test_chat_confirmation_binds_only_after_confirmed_slack_reply(delivered):
    agent = AsyncMock()
    agent.establish_delivered_confirmation = Mock()
    binding = object()
    agent.handle_mention.return_value = {
        "message": "Choose an article direction", "blocks": [{"type": "actions"}],
        "confirmation_binding": binding,
    }
    with patch("roo.internal_mentions.post_message", return_value={"ok": delivered}):
        if delivered:
            result = await handle_internal_mention(PAYLOAD, agent)
            assert result["reply_delivered"] is True
            assert "content_factory_workflow_generation" not in result
            assert "confirmation_binding" not in result
            agent.establish_delivered_confirmation.assert_called_once_with(binding)
        else:
            with pytest.raises(HTTPException) as error:
                await handle_internal_mention(PAYLOAD, agent)
            assert error.value.status_code == 503
            agent.establish_delivered_confirmation.assert_not_called()


@pytest.mark.asyncio
async def test_slow_chat_confirmation_delivery_does_not_block_loop_and_binds_after_success():
    from roo.agent import RooAgent
    from roo.content_factory_identity import resolve_content_factory_action_identity
    from roo.skills.contracts import ContentFactoryConfirmationBinding

    agent = object.__new__(RooAgent)
    agent._thread_skill_context = {}
    agent.remember_thread_context(
        "content-factory", PAYLOAD["channel_id"], PAYLOAD["thread_ts"],
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )
    expected_revision = agent.get_thread_context(
        PAYLOAD["channel_id"], PAYLOAD["thread_ts"]
    )["identity_revision"]
    binding = ContentFactoryConfirmationBinding(
        channel_id=PAYLOAD["channel_id"], thread_ts=PAYLOAD["thread_ts"],
        requested_by_slack_user_id="UNEW", effective_slack_user_id="UTARGET",
        expected_identity_revision=expected_revision,
    )
    agent.handle_mention = AsyncMock()
    agent.handle_mention.return_value = {
        "message": "Choose an article direction", "blocks": [{"type": "actions"}],
        "confirmation_binding": binding,
    }
    posting = threading.Event()
    delivered = threading.Event()
    loop_progress = []
    real_establish = agent.establish_delivered_confirmation

    def establish_after_delivery(binding_value):
        assert delivered.is_set()
        return real_establish(binding_value)

    agent.establish_delivered_confirmation = Mock(side_effect=establish_after_delivery)

    def slow_post_message(**kwargs):
        posting.set()
        time.sleep(0.12)
        delivered.set()
        return {"ok": True}

    async def unrelated_loop_work():
        await asyncio.sleep(0.02)
        loop_progress.append(posting.is_set() and not delivered.is_set())

    with patch("roo.internal_mentions.post_message", side_effect=slow_post_message):
        result, _ = await asyncio.gather(
            handle_internal_mention(PAYLOAD, agent), unrelated_loop_work()
        )

    assert result["reply_delivered"] is True
    assert loop_progress == [True]
    agent.establish_delivered_confirmation.assert_called_once_with(binding)
    saved = agent.get_thread_context(PAYLOAD["channel_id"], PAYLOAD["thread_ts"])
    assert saved["requested_by_slack_user_id"] == "UNEW"
    assert saved["effective_slack_user_id"] == "UTARGET"

    # The returned reply's button can be clicked immediately: saved workflow
    # identity is visible before this request returns to its caller.
    identity = resolve_content_factory_action_identity(
        value_data={
            "requested_by_slack_user_id": "UNEW",
            "effective_slack_user_id": "UTARGET",
        },
        thread_context=saved,
    )
    assert identity.source == "thread_context"
    assert identity.requested_by_slack_user_id == "UNEW"
    assert identity.effective_slack_user_id == "UTARGET"


@pytest.mark.asyncio
async def test_failed_chat_confirmation_delivery_preserves_previous_owner():
    from roo.agent import RooAgent
    from roo.skills.contracts import ContentFactoryConfirmationBinding

    agent = object.__new__(RooAgent)
    agent._thread_skill_context = {}
    agent.remember_thread_context(
        "content-factory", PAYLOAD["channel_id"], PAYLOAD["thread_ts"],
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )
    saved_before = agent.get_thread_context(PAYLOAD["channel_id"], PAYLOAD["thread_ts"])
    binding = ContentFactoryConfirmationBinding(
        channel_id=PAYLOAD["channel_id"], thread_ts=PAYLOAD["thread_ts"],
        requested_by_slack_user_id="UNEW", effective_slack_user_id="UNEW",
        expected_identity_revision=saved_before["identity_revision"],
    )
    agent.handle_mention = AsyncMock(return_value={
        "message": "Choose an article direction", "confirmation_binding": binding,
    })
    agent.establish_delivered_confirmation = Mock(
        wraps=agent.establish_delivered_confirmation
    )

    with patch("roo.internal_mentions.post_message", return_value={"ok": False}):
        with pytest.raises(HTTPException) as error:
            await handle_internal_mention(PAYLOAD, agent)

    assert error.value.status_code == 503
    agent.establish_delivered_confirmation.assert_not_called()
    saved_after = agent.get_thread_context(PAYLOAD["channel_id"], PAYLOAD["thread_ts"])
    assert saved_after["requested_by_slack_user_id"] == "UOLD"
    assert saved_after["effective_slack_user_id"] == "UOLD"


@pytest.mark.asyncio
async def test_late_chat_confirmation_delivery_cannot_replace_newer_owner():
    from roo.agent import RooAgent
    from roo.skills.contracts import ContentFactoryConfirmationBinding

    agent = object.__new__(RooAgent)
    agent._thread_skill_context = {}
    agent.remember_thread_context(
        "content-factory", PAYLOAD["channel_id"], PAYLOAD["thread_ts"],
        requested_by_slack_user_id="UOLD", effective_slack_user_id="UOLD",
    )
    original = agent.get_thread_context(PAYLOAD["channel_id"], PAYLOAD["thread_ts"])
    binding = ContentFactoryConfirmationBinding(
        channel_id=PAYLOAD["channel_id"], thread_ts=PAYLOAD["thread_ts"],
        requested_by_slack_user_id="UNEW", effective_slack_user_id="UNEW",
        expected_identity_revision=original["identity_revision"],
    )
    agent.handle_mention = AsyncMock(return_value={
        "message": "Choose an article direction", "confirmation_binding": binding,
    })
    agent.establish_delivered_confirmation = Mock(
        wraps=agent.establish_delivered_confirmation
    )

    posting = threading.Event()
    delivered = threading.Event()
    release_post = threading.Event()
    updated_during_delivery = []
    fallback_release = threading.Timer(0.5, release_post.set)

    def slow_post_message(**kwargs):
        posting.set()
        release_post.wait(timeout=1)
        delivered.set()
        return {"ok": True}

    async def establish_new_owner_during_delivery():
        await asyncio.sleep(0.02)
        updated_during_delivery.append(posting.is_set() and not delivered.is_set())
        agent.remember_thread_context(
            "mlai-points", PAYLOAD["channel_id"], PAYLOAD["thread_ts"],
            requested_by_slack_user_id="UNEWER", effective_slack_user_id="UNEWER",
        )
        release_post.set()

    fallback_release.start()
    try:
        with patch("roo.internal_mentions.post_message", side_effect=slow_post_message):
            result, _ = await asyncio.gather(
                handle_internal_mention(PAYLOAD, agent),
                establish_new_owner_during_delivery(),
            )
    finally:
        fallback_release.cancel()

    assert result["reply_delivered"] is True
    assert updated_during_delivery == [True]
    agent.establish_delivered_confirmation.assert_called_once_with(binding)
    saved = agent.get_thread_context(PAYLOAD["channel_id"], PAYLOAD["thread_ts"])
    assert saved["requested_by_slack_user_id"] == "UNEWER"
    assert saved["effective_slack_user_id"] == "UNEWER"


@pytest.mark.asyncio
async def test_chat_without_slack_delivery_does_not_expose_confirmation_binding():
    agent = AsyncMock()
    agent.handle_mention.return_value = {
        "message": "Choose an article direction", "confirmation_binding": object(),
        "content_factory_workflow_generation": {"identity_revision": 2},
    }
    result = await handle_internal_mention({**PAYLOAD, "post_reply": False}, agent)
    assert "content_factory_workflow_generation" not in result
    assert "confirmation_binding" not in result
    agent.establish_delivered_confirmation.assert_not_called()
    assert agent.handle_mention.await_args.kwargs["confirmation_delivery_mode"] == "none"


@pytest.mark.asyncio
async def test_empty_reply_is_not_reported_as_delivered():
    agent = AsyncMock()
    agent.handle_mention.return_value = {"message": ""}
    with pytest.raises(HTTPException) as error:
        await handle_internal_mention(PAYLOAD, agent)
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_chat_command_uses_existing_coworking_shortcut_with_frozen_date():
    from roo.agent import RooAgent

    agent = object.__new__(RooAgent)
    agent._execute_fast_points = AsyncMock(return_value={"message": "Booking request received"})
    result = await agent._try_fast_path(
        PAYLOAD["text"], PAYLOAD["user_id"], PAYLOAD["channel_id"], PAYLOAD["thread_ts"])
    assert result["message"] == "Booking request received"
    agent._execute_fast_points.assert_awaited_once_with(
        "UMEMBER", "book_coworking", date="2026-09-08",
        channel_id="CCOWORK", thread_ts=PAYLOAD["thread_ts"])


@pytest.mark.asyncio
async def test_private_command_passes_no_conversation_and_blocks_second_execution():
    from unittest.mock import Mock
    from roo.internal_mentions import handle_private_command
    data = dict(
        workspace_id="TTEAM",
        user_id="UADMIN",
        source_event_id="a" * 64,
        text="<@UROO> give <@UANDREW> 4 points for helping",
        version=2,
        actor_profile_id="00000000-0000-4000-8000-000000000001",
        posting_mode="member",
        recipient_targets=[
            dict(
                kind="mlai_profile",
                profile_id="00000000-0000-4000-8000-000000000002",
                display_name="Andrew",
                source_labels=["Andrew"],
                slack_user_id="UANDREW",
            )
        ],
        source_labels=["Andrew"],
    )
    agent = AsyncMock()
    agent.handle_mention.return_value = {
        "message": "Award confirmed",
        "data": {"internal": "private"},
    }
    receipts = Mock()
    receipts.claim.side_effect = [True, False]
    for field in ("channel_id", "thread_ts", "history", "post_reply", "files"):
        with pytest.raises(HTTPException):
            await handle_private_command({**data, field: "unexpected"}, agent, receipts)
    receipts.claim.assert_not_called()
    assert await handle_private_command(data, agent, receipts) == {"message": "Award confirmed"}
    kwargs = agent.handle_mention.await_args.kwargs
    assert not {"channel_id", "thread_ts", "thread_history", "event_files"} & kwargs.keys()
    assert kwargs["verified_bridge_context"].recipient_targets[0].slack_user_id == "UANDREW"
    with pytest.raises(HTTPException) as duplicate:
        await handle_private_command(data, agent, receipts)
    assert duplicate.value.status_code == 409
    agent.handle_mention.assert_awaited_once()


@pytest.mark.parametrize(
    ("surface", "key", "authorization", "status"),
    [
        ("public", "", "", 404),
        ("admin", "test-private-command-key", "Bearer test-private-command-key", 404),
        ("public", "test-private-command-key", "Bearer legacy-mention-key", 401),
        ("public", "test-private-command-key", "Bearer test-private-command-key", 400),
    ],
)
def test_private_command_requires_public_surface_and_service_identity(
    monkeypatch, surface, key, authorization, status
):
    from fastapi.testclient import TestClient
    from roo.main import app, get_settings

    settings = get_settings().model_copy(
        update={
            "ROO_SURFACE": surface,
            "INTERNAL_MENTION_API_KEY": "legacy-mention-key",
            "ROO_PRIVATE_COMMAND_API_KEY": key,
        }
    )
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    with patch("roo.main.get_agent") as agent, patch("roo.main.get_slack_receipt_store"):
        result = TestClient(app).post(
            "/api/chat-command", headers={"Authorization": authorization}, json={}
        )
        assert result.status_code == status
        if status in (401, 404):
            agent.assert_not_called()
        agent.return_value.handle_mention.assert_not_called()
