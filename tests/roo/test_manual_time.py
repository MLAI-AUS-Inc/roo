import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from roo import manual_time
from roo.manual_time_modal import build_view, review_submission

# The application obtains this contract from the backend at runtime.
CATALOGUE = {
    "version": "test",
    "duration_options": [
        {"value": value, "label": label} for value, label in [
            ("30", "30 min"), ("60", "1 hr"), ("90", "1 hr 30 min"),
            ("120", "2 hr"), ("180", "3 hours"), ("240", "4 hours"), ("other", "Other"),
        ]
    ],
    "groups": [{"label": "Events", "actions": [
        {"id": "event.door", "label": "Staffed the door"},
        {"id": "event.pack", "label": "Packed down"},
        {"id": "other", "label": "Something else"},
    ]}],
}

def test_preset_and_other_preview():
    for duration, hours, minutes, expected in (
        ("180", "9", "30", 180), ("240", "", "", 240), ("other", "", "45", 45),
        ("other", "2", "15", 135),
    ):
        state = {"actions": ["event.door", "event.pack"], "duration": duration, "hours": hours, "minutes": minutes}
        view = build_view("member", CATALOGUE, state)
        fields = {block["block_id"] for block in view["blocks"] if block["type"] == "input"}
        assert ("hours" in fields and "minutes" in fields) == (duration == "other")
        assert review_submission("member", state, CATALOGUE)["volunteer_minutes"] == expected


def test_validation_does_not_conflate_other_fields():
    state = {"actions": ["event.pack"], "duration": "other", "minutes": "60"}
    assert "minutes" in review_submission("member", state, CATALOGUE)["errors"]
    state.update(minutes="45")
    assert review_submission("member", state, CATALOGUE)["volunteer_minutes"] == 45
    state.update(actions=["other"])
    assert "note" in review_submission("member", state, CATALOGUE)["errors"]


def test_submit_binds_actor_and_reuses_draft_key():
    settings = SimpleNamespace(SLACK_SIGNING_SECRET="unit-test", ROO_MANUAL_TIME_SLACK_WORKSPACE_ID="TTEST")
    key = "28dbfe4e-0af0-476e-9b54-9a4cec856602"
    draft = key + ".4000000000"
    data = {
        "type": "view_submission", "team": {"id": "TTEST"}, "user": {"id": "USER"},
        "view": {
            "callback_id": manual_time.CALLBACK_PREFIX + "member",
            "private_metadata": draft + "." + manual_time.signature(settings, draft, "USER", "TTEST", "member"),
            "state": {"values": {
                "duration": {"duration": {"selected_option": {"value": "other"}}},
                "minutes": {"minutes": {"value": "45"}},
                "actions": {"actions": {"selected_options": [{"value": "event.door"}, {"value": "event.pack"}]}},
            }},
        },
    }
    with patch.object(manual_time, "backend", AsyncMock(side_effect=[CATALOGUE, {"roo": "4.5", "status": "pending"}])) as backend:
        result = asyncio.run(manual_time.modal_action(settings, data))
        assert result["response_action"] == "update"
        assert "4.5 Roo" in str(result)
        assert backend.await_args.kwargs["submission_key"] == key
        assert backend.await_args.kwargs["volunteer_minutes"] == 45
        data["user"]["id"] = "UOTHER"
        assert asyncio.run(manual_time.modal_action(settings, data))["response_action"] == "errors"
        assert backend.await_count == 2


def test_retry_recovers_existing_private_message():
    settings = SimpleNamespace(
        ROO_MANUAL_TIME_SLACK_REVIEW_CHANNEL_ID="CREVIEW", ROO_MANUAL_TIME_CHAT_ORIGIN="",
    )
    delivery = {
        "id": 1, "stage": "time_slack_review", "attempts": 2, "created": 100,
        "request": {"id": 2, "display_name": "Alex", "roo": "9", "volunteer_minutes": 90, "activity": "Staffed the door"},
    }
    client = MagicMock()
    client.conversations_info.return_value = {"channel": {"is_private": True}}
    client.conversations_history.return_value = {"messages": [{
        "metadata": {"event_type": manual_time.METADATA_EVENT, "event_payload": {
            "delivery_id": 1, "stage": "time_slack_review", "request_id": 2,
        }},
        "ts": "101.1",
    }]}
    with patch.object(manual_time, "get_slack_client", return_value=client):
        assert manual_time.deliver(settings, delivery) == ("CREVIEW", "101.1")
        client.chat_postMessage.assert_not_called()

        delivery["attempts"] = 1
        client.chat_postMessage.return_value = {"ts": "101.1"}
        manual_time.deliver(settings, delivery)
        assert "accessory" not in client.chat_postMessage.call_args.kwargs["blocks"][0]

        settings.ROO_MANUAL_TIME_CHAT_ORIGIN = "https://staging.example.test/"
        manual_time.deliver(settings, delivery)
        accessory = client.chat_postMessage.call_args.kwargs["blocks"][0]["accessory"]
        assert accessory["url"] == "https://staging.example.test/volunteer?rooRequest=2"


def _review_settings():
    return SimpleNamespace(
        ROO_MANUAL_TIME_SLACK_REVIEW_CHANNEL_ID="CREVIEW", ROO_MANUAL_TIME_CHAT_ORIGIN="",
        ROO_MANUAL_TIME_SLACK_WORKSPACE_ID="TTEAM", ROO_SURFACE="public", ROO_API_KEY="test",
        SLACK_SIGNING_SECRET="test", ROO_UNIFIED_ADMIN_ROUTING_ENABLED=False,
    )


def test_slack_reviewer_can_approve_with_a_candidate_from_the_private_message():
    from roo import main

    settings = _review_settings()
    delivery = {
        "id": 1, "stage": manual_time.REVIEW_STAGE, "attempts": 1, "created": 100,
        "request": {"id": 22, "display_name": "Member", "roo": "9", "volunteer_minutes": 90,
                    "activity": "Staffed the event", "badge_candidates": ["event.crew", "event.handoff"],
                    "badge_candidate_labels": {"event.crew": "Folding Chair Union"}},
    }
    client = MagicMock()
    client.conversations_info.return_value = {"channel": {"is_private": True}}
    client.chat_postMessage.return_value = {"ts": "101.1"}
    with patch.object(manual_time, "get_slack_client", return_value=client):
        manual_time.deliver(settings, delivery)
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        picker = blocks[1]["elements"][0]
        assert [(option["text"]["text"], option["value"]) for option in picker["options"]] == [
            ("Folding Chair Union", "event.crew"), ("event.handoff", "event.handoff"),
        ]
        assert picker["confirm"]["confirm"]["text"] == "Approve"
        payload = {
            "type": "block_actions", "user": {"id": "UREVIEWER"}, "team": {"id": "TTEAM"},
            "channel": {"id": "CREVIEW"}, "container": {"type": "message", "message_ts": "101.1"},
            "actions": [{"block_id": blocks[1]["block_id"], "action_id": picker["action_id"],
                         "selected_option": picker["options"][0]}],
        }
        request = SimpleNamespace(
            state=SimpleNamespace(slack_duplicate=False, roo_settings=settings),
            form=AsyncMock(return_value={"payload": json.dumps(payload)}),
        )
        with patch.object(manual_time, "backend", AsyncMock(return_value={"status": "approved"})) as backend:
            response = asyncio.run(main.slack_actions(request, _verified=True))
        backend.assert_awaited_once_with(settings, "approve", actor="UREVIEWER", request_id="22",
                                         channel="CREVIEW", ts="101.1", badge_id="event.crew")
        result = json.loads(response.body)
        assert result["replace_original"] is False and result["response_type"] == "ephemeral"
        assert "request is approved" in result["text"]

        delivery.update(stage="time_slack_receipt", target="URECIPIENT")
        client.conversations_open.return_value = {"channel": {"id": "D123"}}
        manual_time.deliver(settings, delivery)
        assert client.chat_postMessage.call_args.kwargs["blocks"] is None


def test_badge_selection_requires_configured_review_workspace_and_message():
    settings = _review_settings()
    payload = {"team": {"id": "TTEAM"}, "user": {"id": "UREVIEWER"}, "channel": {"id": "CREVIEW"},
               "container": {"message_ts": "101.1"}}
    action = {"block_id": manual_time.BADGE_BLOCK_PREFIX + "22", "selected_option": {"value": "event.crew"}}
    with patch.object(manual_time, "backend", AsyncMock()) as backend:
        for field in ("team", "channel", "user", "container"):
            reply = asyncio.run(manual_time.approve_with_badge(settings, {**payload, field: {}}, action))
            assert "unavailable" in reply["text"]
        for changes in ({"block_id": "another22"}, {"selected_option": {}}):
            reply = asyncio.run(manual_time.approve_with_badge(settings, payload, {**action, **changes}))
            assert "unavailable" in reply["text"]
        backend.assert_not_awaited()


def test_checkmark_on_same_review_still_approves_without_selecting_a_badge():
    settings = _review_settings()
    client = MagicMock()
    client.conversations_history.return_value = {"messages": [{
        "ts": "101.1", "metadata": {"event_type": manual_time.METADATA_EVENT, "event_payload": {
            "delivery_id": 1, "stage": manual_time.REVIEW_STAGE, "request_id": 22,
        }},
    }]}
    event = {"user": "UREVIEWER", "item": {"channel": "CREVIEW", "ts": "101.1"}}
    with patch.object(manual_time, "get_slack_client", return_value=client), patch.object(
        manual_time, "backend", AsyncMock(),
    ) as backend:
        assert asyncio.run(manual_time.approve_reaction(settings, event))
    backend.assert_awaited_once_with(settings, "approve", actor="UREVIEWER", request_id=22,
                                     channel="CREVIEW", ts="101.1")


@pytest.mark.parametrize("status", [400, 403, 404, 409, 500])
def test_rejected_badge_selection_does_not_fall_back_to_points_only(status):
    settings = _review_settings()
    payload = {"team": {"id": "TTEAM"}, "user": {"id": "UREVIEWER"}, "channel": {"id": "CREVIEW"},
               "container": {"message_ts": "101.1"}}
    action = {"block_id": manual_time.BADGE_BLOCK_PREFIX + "22", "selected_option": {"value": "event.crew"}}
    exc = httpx.HTTPStatusError("refused", request=httpx.Request("POST", "https://test.invalid"),
                                 response=httpx.Response(status))
    with patch.object(manual_time, "backend", AsyncMock(side_effect=exc)) as backend:
        reply = asyncio.run(manual_time.approve_with_badge(settings, payload, action))
    assert "request is approved" not in reply["text"]
    assert reply["response_type"] == "ephemeral"
    assert backend.await_count == 1
