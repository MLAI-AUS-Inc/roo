from tests.roo.skill_test_support import patch_skill_dependency
import os
from types import SimpleNamespace

import httpx
import pytest

os.environ.setdefault("SLACK_BOT_TOKEN", "xoxb-private-points-test")
os.environ.setdefault("SLACK_SIGNING_SECRET", "private-points-signing-test")

from roo import agent as agent_module
from roo import coworking_booking_intents as coworking_module
from roo.coworking_booking_schema_v3 import migrate_coworking_booking_intents_v3
from roo.agent import RooAgent
from roo.skills import executor as executor_module
from roo.skills.executor import SkillExecutor



@pytest.fixture(params=[
    ("balance", "Current Balance:** 37 points", "I'll DM your Roo Points balance to you."),
    ("history", "Coworking booking", "I'll DM your Roo Points history to you."),
    ("list_rewards", "Your balance: **37 points**", "I'll DM your personalised Roo Rewards list to you."),
], ids=["balance", "history", "rewards"])
def personal_points_case(request):
    return request.param


def coworking_intent_store(db_path):
    migrate_coworking_booking_intents_v3(db_path)
    return coworking_module.CoworkingBookingIntentStore(db_path)


@pytest.mark.parametrize("detail", [
    "Insufficient balance: 4 < 8 required",
    "Insufficient microroo balance: 2500000 < 8000000 required",
    "You have 4 Roo Points but need 8",
])
def test_shared_points_error_omits_amounts(detail):
    executor = SkillExecutor().owner_of("_redact_points_balance_error")
    assert executor._redact_points_balance_error(detail) == (
        "Not enough Roo Points. DM Roo `points` to check your balance privately."
    )


def test_only_private_shortfall_formatting_converts_microroo_to_points():
    from roo.points_shortfall import private_points_error

    detail = "Insufficient microroo balance: 2500000 < 8000000 required"
    assert "**2.5** available, **8** needed" in private_points_error(detail)
    generic = "One or more users have insufficient Roo Points"
    executor = SkillExecutor().owner_of("_redact_points_balance_error")
    assert executor._redact_points_balance_error(generic) == generic


class PersonalPointsClient:
    def __init__(self):
        self.balance_users = []
        self.history_users = []
        self.reward_users = []

    async def get_balance(self, slack_user_id):
        self.balance_users.append(slack_user_id)
        return {
            "balance": 37,
            "lifetime_earned": 140,
            "lifetime_spent": 103,
            "lifetime_purchased": 0,
        }

    async def get_history(self, slack_user_id, limit):
        self.history_users.append((slack_user_id, limit))
        return [{"delta": -4, "description": "Coworking booking"}]

    async def list_rewards(self, slack_user_id):
        self.reward_users.append(slack_user_id)
        return [
            {
                "code": "STICKER",
                "name": "Sticker",
                "cost_points": 1,
                "can_afford": True,
                "user_balance": 37,
            }
        ]


def _capture_private_delivery(
    monkeypatch, *, dm_ok=True, ephemeral_ok=True, thread_messages=None,
    delivery_events=None, thread_ok=True,
):
    direct_messages = []
    ephemeral_messages = []

    def fake_send_dm(user_id, text, **kwargs):
        if delivery_events is not None:
            delivery_events.append("dm")
        direct_messages.append({"user": user_id, "text": text, **kwargs})
        if isinstance(dm_ok, Exception):
            raise dm_ok
        return {"ok": dm_ok}

    def fake_post_ephemeral(**kwargs):
        ephemeral_messages.append(kwargs)
        if isinstance(ephemeral_ok, Exception):
            raise ephemeral_ok
        return {"ok": ephemeral_ok}

    def fake_post_message(**kwargs):
        if delivery_events is not None:
            delivery_events.append("thread")
        if thread_messages is not None:
            thread_messages.append(kwargs)
        if isinstance(thread_ok, Exception):
            raise thread_ok
        return {"ok": thread_ok}

    patch_skill_dependency(monkeypatch, 'send_dm', fake_send_dm)
    patch_skill_dependency(monkeypatch, 'post_ephemeral', fake_post_ephemeral)
    monkeypatch.setattr(
        "roo.skills.executors.mlai_points.post_message", fake_post_message,
    )
    return direct_messages, ephemeral_messages


@pytest.mark.asyncio
@pytest.mark.parametrize("dm_ok", [True, False, None], ids=["delivered", "failed-dm", "failed-lookup"])
async def test_rejected_reward_only_explains_the_shortfall_in_the_requesters_dm(monkeypatch, dm_ok):
    from unittest.mock import AsyncMock

    direct, _ = _capture_private_delivery(monkeypatch, dm_ok=dm_ok)
    settings = SimpleNamespace(MLAI_BACKEND_URL="https://backend.test", MLAI_API_KEY="test",
                               ROO_API_KEY="test", INTERNAL_API_KEY="test")
    monkeypatch.setattr("roo.skills.executors.mlai_points.get_settings", lambda: settings)
    response = httpx.Response(400, request=httpx.Request("POST", "https://backend.test/"),
                              json={"error": "Insufficient balance: 37 < 84 required"})
    client = PersonalPointsClient()
    if dm_ok is None:
        client.get_balance = AsyncMock(side_effect=httpx.ReadTimeout("unavailable"))
    client.request_reward = AsyncMock(side_effect=httpx.HTTPStatusError(
        "rejected", request=response.request, response=response))
    monkeypatch.setattr("roo.clients.mlai_backend.MLAIBackendClient", lambda **kwargs: client)
    result = await SkillExecutor()._execute_mlai_points(
        skill=SimpleNamespace(name="mlai-points"), text="request reward TICKET",
        params={"action": "request_reward", "reward_code": "TICKET"}, user_id="UVERIFIED",
        channel_id="CPOINTS", thread_ts="111.222",
    )
    client.request_reward.assert_awaited_once()
    if dm_ok is None:
        assert not direct
        message = result
    else:
        assert direct[0]["user"] == "UVERIFIED"
        assert "**37** available, **84** needed" in direct[0]["text"]
        message = result["message"]
    assert "Not enough Roo Points" in message
    assert "37" not in message and "84" not in message


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", ["CPOINTS", "GPRIVATE"])
async def test_routed_balance_in_channel_uses_verified_actor_and_private_delivery(
    monkeypatch, channel_id,
):
    thread_messages, delivery_events = [], []
    direct_messages, ephemeral_messages = _capture_private_delivery(
        monkeypatch, thread_messages=thread_messages, delivery_events=delivery_events,
    )
    client = PersonalPointsClient()

    result = await SkillExecutor()._handle_points_action(
        client=client,
        action="balance",
        params={"target_slack_id": "UFORGED"},
        text="show <@UFORGED>'s balance",
        user_id="UVERIFIED",
        channel_id=channel_id,
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert client.balance_users == ["UVERIFIED"]
    assert delivery_events == ["dm", "thread"]
    assert thread_messages == [{
        "channel": channel_id,
        "thread_ts": "111.222",
        "text": "I'll DM your Roo Points balance to you.",
    }]
    assert "37" not in thread_messages[0]["text"]
    assert result["message"] == ""
    assert result["suppress_post"] is True
    assert direct_messages[0]["user"] == "UVERIFIED"
    assert "Current Balance:** 37 points" in direct_messages[0]["text"]
    assert "37" not in ephemeral_messages[0]["text"]
    assert ephemeral_messages == [
        {
            "channel": channel_id,
            "user": "UVERIFIED",
            "text": "I've sent your Roo Points summary privately.",
            "thread_ts": "111.222",
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("thread_ts", [None, "111.222"])
async def test_personal_points_in_roo_dm_replies_without_opening_another_dm(
    monkeypatch, thread_ts, personal_points_case,
):
    action, private_fragment, _ = personal_points_case
    thread_messages = []
    direct_messages, ephemeral_messages = _capture_private_delivery(
        monkeypatch, thread_messages=thread_messages,
    )

    result = await SkillExecutor()._handle_points_action(
        client=PersonalPointsClient(),
        action=action,
        params={},
        text=action,
        user_id="UVERIFIED",
        channel_id="DPRIVATE",
        thread_ts=thread_ts,
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert private_fragment in result["message"]
    assert result.get("suppress_post") is None
    assert result["data"]["delivery"] == "current_direct_message"
    assert direct_messages == []
    assert ephemeral_messages == []
    assert thread_messages == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dm_outcome", "ephemeral_outcome"),
    [
        (False, True),
        (RuntimeError("dm unavailable"), RuntimeError("ephemeral unavailable")),
    ],
)
async def test_personal_points_delivery_failures_never_expose_details(
    monkeypatch,
    dm_outcome,
    ephemeral_outcome,
    personal_points_case,
):
    action, _, _ = personal_points_case
    thread_messages = []
    _, ephemeral_messages = _capture_private_delivery(
        monkeypatch,
        dm_ok=dm_outcome,
        ephemeral_ok=ephemeral_outcome,
        thread_messages=thread_messages,
    )

    result = await SkillExecutor()._handle_points_action(
        client=PersonalPointsClient(),
        action=action,
        params={},
        text=action,
        user_id="UVERIFIED",
        channel_id="CPOINTS",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert result["message"] == ""
    assert result["suppress_post"] is True
    assert result["data"]["delivery_failed"] is True
    assert thread_messages == []
    if ephemeral_messages:
        assert "DM Roo `points`" in ephemeral_messages[0]["text"]
        assert "37" not in ephemeral_messages[0]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("thread_outcome", [False, RuntimeError("thread unavailable")])
async def test_personal_points_thread_ack_failure_still_sends_dm(
    monkeypatch, thread_outcome, personal_points_case,
):
    action, private_fragment, _ = personal_points_case
    direct_messages, _ = _capture_private_delivery(monkeypatch, thread_ok=thread_outcome)

    result = await SkillExecutor()._handle_points_action(
        client=PersonalPointsClient(), action=action, params={}, text=action,
        user_id="UVERIFIED", channel_id="GPRIVATE", thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert direct_messages[0]["user"] == "UVERIFIED"
    assert private_fragment in direct_messages[0]["text"]
    assert result["data"]["dm_delivered"] is True
    assert result["message"] == ""
    assert result["suppress_post"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id,thread_ts", [(None, None), ("CPOINTS", None)])
async def test_personal_points_without_thread_context_does_not_post_channel_ack(
    monkeypatch, channel_id, thread_ts, personal_points_case,
):
    action, _, _ = personal_points_case
    thread_messages = []
    direct_messages, _ = _capture_private_delivery(
        monkeypatch, thread_messages=thread_messages,
    )

    await SkillExecutor()._handle_points_action(
        client=PersonalPointsClient(), action=action, params={}, text=action,
        user_id="UVERIFIED", channel_id=channel_id, thread_ts=thread_ts,
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert thread_messages == []
    assert direct_messages[0]["user"] == "UVERIFIED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "channel_id", ["CPOINTS", "GPRIVATE"],
)
async def test_personal_points_announces_dm_without_exposing_details(
    monkeypatch, channel_id, personal_points_case,
):
    action, private_fragment, notice = personal_points_case
    thread_messages, delivery_events = [], []
    direct_messages, ephemeral_messages = _capture_private_delivery(
        monkeypatch, thread_messages=thread_messages, delivery_events=delivery_events,
    )

    result = await SkillExecutor()._handle_points_action(
        client=PersonalPointsClient(),
        action=action,
        params={"limit": 5},
        text=action,
        user_id="UVERIFIED",
        channel_id=channel_id,
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert result["message"] == ""
    assert result["suppress_post"] is True
    assert private_fragment in direct_messages[0]["text"]
    assert ephemeral_messages[0]["user"] == "UVERIFIED"
    assert delivery_events == ["dm", "thread"]
    assert thread_messages == [{
        "channel": channel_id, "thread_ts": "111.222", "text": notice,
    }]
    assert direct_messages[0]["user"] == "UVERIFIED"
    assert "37" not in thread_messages[0]["text"]
    assert private_fragment not in thread_messages[0]["text"]
    assert "37" not in ephemeral_messages[0]["text"]
    assert private_fragment not in ephemeral_messages[0]["text"]


def test_other_private_points_deliveries_do_not_announce_dm(monkeypatch):
    thread_messages = []
    direct_messages, _ = _capture_private_delivery(
        monkeypatch, thread_messages=thread_messages,
    )

    result = SkillExecutor()._deliver_personal_points_message(
        recipient_user_id="UVERIFIED", requester_user_id="UVERIFIED",
        channel_id="CPOINTS", thread_ts="111.222", private_message="Private details",
        action="other_action",
    )

    assert thread_messages == []
    assert direct_messages[0]["text"] == "Private details"
    assert result["suppress_post"] is True


@pytest.mark.asyncio
async def test_fast_path_forwards_channel_context_and_preserves_private_result(monkeypatch):
    agent = object.__new__(RooAgent)
    calls = []

    async def fake_execute_fast_points(user_id, action, **kwargs):
        calls.append((user_id, action, kwargs))
        return {
            "message": "",
            "skill_used": "mlai-points (fast)",
            "data": {"action": action},
            "suppress_post": True,
        }

    monkeypatch.setattr(agent, "_execute_fast_points", fake_execute_fast_points)

    result = await agent._try_fast_path(
        "points",
        "UVERIFIED",
        channel_id="CPOINTS",
        thread_ts="111.222",
    )

    assert calls == [
        (
            "UVERIFIED",
            "balance",
            {"channel_id": "CPOINTS", "thread_ts": "111.222"},
        )
    ]
    assert result["suppress_post"] is True


@pytest.mark.asyncio
async def test_fast_executor_keeps_private_delivery_metadata(monkeypatch):
    captured = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            captured["client_init"] = kwargs

    class FakeSkill:
        name = "mlai-points"

        @staticmethod
        def get_client_class(name):
            assert name == "MLAIBackendClient"
            return FakeClient

    class FakeExecutor:
        async def _handle_points_action(self, **kwargs):
            captured["handler"] = kwargs
            return {
                "message": "",
                "data": {"delivery": "direct_message"},
                "suppress_post": True,
            }

    agent = object.__new__(RooAgent)
    agent.skills = [FakeSkill()]
    agent.skill_executor = FakeExecutor()
    monkeypatch.setattr(
        agent_module,
        "get_settings",
        lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            ROO_API_KEY="roo-key",
            INTERNAL_API_KEY="internal-key",
        ),
    )

    result = await agent._execute_fast_points(
        "UVERIFIED",
        "balance",
        channel_id="CPOINTS",
        thread_ts="111.222",
    )

    assert captured["handler"]["user_id"] == "UVERIFIED"
    assert captured["handler"]["channel_id"] == "CPOINTS"
    assert captured["handler"]["thread_ts"] == "111.222"
    assert result["message"] == ""
    assert result["suppress_post"] is True
    assert result["data"] == {"delivery": "direct_message", "action": "balance"}


@pytest.mark.asyncio
@pytest.mark.parametrize("action,private_fragment,notice", [
    ("balance", "Current Balance:** 37 points", "I'll DM your Roo Points balance to you."),
    ("list_rewards", "Your balance: **37 points**", "I'll DM your personalised Roo Rewards list to you."),
])
async def test_fast_personal_points_announces_dm_after_private_delivery(
    monkeypatch, action, private_fragment, notice,
):
    thread_messages, delivery_events = [], []
    direct_messages, _ = _capture_private_delivery(
        monkeypatch, thread_messages=thread_messages, delivery_events=delivery_events,
    )

    class FakeClient(PersonalPointsClient):
        def __init__(self, **kwargs):
            super().__init__()

    class FakeSkill:
        name = "mlai-points"

        @staticmethod
        def get_client_class(name):
            return FakeClient

    agent = object.__new__(RooAgent)
    agent.skills = [FakeSkill()]
    agent.skill_executor = SkillExecutor()
    monkeypatch.setattr(agent_module, "get_settings", lambda: SimpleNamespace(
        MLAI_BACKEND_URL="https://backend.test", MLAI_API_KEY="test",
        ROO_API_KEY="test", INTERNAL_API_KEY="test",
    ))

    result = await agent._execute_fast_points(
        "UVERIFIED", action, channel_id="CPOINTS", thread_ts="111.222",
    )

    assert delivery_events == ["dm", "thread"]
    assert thread_messages == [{
        "channel": "CPOINTS", "thread_ts": "111.222",
        "text": notice,
    }]
    assert "37" not in thread_messages[0]["text"]
    assert private_fragment not in thread_messages[0]["text"]
    assert direct_messages[0]["user"] == "UVERIFIED"
    assert private_fragment in direct_messages[0]["text"]
    assert result["message"] == ""
    assert result["suppress_post"] is True


@pytest.mark.asyncio
async def test_balance_backend_failure_returns_no_personal_data(monkeypatch):
    direct_messages, ephemeral_messages = _capture_private_delivery(monkeypatch)

    class FailingClient:
        def __init__(self, *args, **kwargs):
            pass

        async def get_balance(self, slack_user_id):
            raise RuntimeError("balance=37 for UVERIFIED")

    monkeypatch.setattr("roo.clients.mlai_backend.MLAIBackendClient", FailingClient)
    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            ROO_API_KEY="roo-key",
            INTERNAL_API_KEY="internal-key",
        ))

    result = await SkillExecutor()._execute_mlai_points(
        skill=SimpleNamespace(name="mlai-points"),
        text="points",
        params={"action": "balance"},
        user_id="UVERIFIED",
        channel_id="CPOINTS",
        thread_ts="111.222",
    )

    assert "trouble with the points system" in result
    assert "37" not in result
    assert "UVERIFIED" not in result
    assert direct_messages == []
    assert ephemeral_messages == []


@pytest.mark.asyncio
async def test_fast_balance_failure_does_not_return_raw_backend_error(monkeypatch):
    class FailingClient:
        def __init__(self, *args, **kwargs):
            pass

        async def get_balance(self, slack_user_id):
            raise RuntimeError("balance=37 for UVERIFIED")

    class FakeSkill:
        name = "mlai-points"

        @staticmethod
        def get_client_class(name):
            assert name == "MLAIBackendClient"
            return FailingClient

    agent = object.__new__(RooAgent)
    agent.skills = [FakeSkill()]
    agent.skill_executor = SkillExecutor()
    monkeypatch.setattr(
        agent_module,
        "get_settings",
        lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            ROO_API_KEY="roo-key",
            INTERNAL_API_KEY="internal-key",
        ),
    )

    result = await agent._execute_fast_points(
        "UVERIFIED",
        "balance",
        channel_id="CPOINTS",
        thread_ts="111.222",
    )

    assert result["data"] == {"error": "points_backend_unavailable"}
    assert "37" not in result["message"]
    assert "UVERIFIED" not in result["message"]


@pytest.mark.asyncio
async def test_fast_coworking_booking_surfaces_terminal_backend_reason(
    monkeypatch,
    tmp_path,
):
    store = coworking_intent_store(tmp_path / "coworking.db")
    posted_messages = []

    class TerminalCoworkingClient:
        def __init__(self, *args, **kwargs):
            pass

        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            request = httpx.Request(
                "POST",
                "https://backend.test/api/v1/points/coworking/book/",
            )
            response = httpx.Response(
                400,
                request=request,
                json={"error": "Please link your Slack account first"},
            )
            raise httpx.HTTPStatusError(
                "bad request",
                request=request,
                response=response,
            )

    class FakeSkill:
        name = "mlai-points"

        @staticmethod
        def get_client_class(name):
            assert name == "MLAIBackendClient"
            return TerminalCoworkingClient

    agent = object.__new__(RooAgent)
    agent.skills = [FakeSkill()]
    agent.skill_executor = SkillExecutor()
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    monkeypatch.setattr(
        coworking_module,
        "_safe_post_message",
        lambda **kwargs: posted_messages.append(kwargs) or True,
    )
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UROO")
    monkeypatch.setattr(
        agent_module,
        "get_settings",
        lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            ROO_API_KEY="roo-key",
            INTERNAL_API_KEY="internal-key",
        ),
    )

    result = await agent._execute_fast_points(
        "U123",
        "book_coworking",
        date="2026-08-25",
        channel_id="C123",
        thread_ts="111.222",
    )

    assert result["message"] == ""
    assert result["suppress_post"] is True
    assert posted_messages[0]["text"] == (
        "🛑 I couldn't book you in for *2026-08-25*: "
        "Please link your Slack account first"
    )
    assert result["data"] == {
        "action": "book_coworking",
        "booking_blocked": True,
        "notification_status": "delivered",
    }
    assert "connecting" not in posted_messages[0]["text"]


@pytest.mark.asyncio
async def test_fast_coworking_cancel_resolves_current_booking_id(monkeypatch):
    captured = {}

    class CancellationClient:
        def __init__(self, *args, **kwargs):
            pass

        async def get_my_bookings(self, slack_user_id):
            return [
                {
                    "id": "current-booking-id",
                    "date": "2026-08-25",
                    "status": "booked",
                }
            ]

        async def cancel_coworking(self, slack_user_id, **kwargs):
            captured["slack_user_id"] = slack_user_id
            captured.update(kwargs)
            return {"refunded": True, "refund_amount": 8}

    class FakeSkill:
        name = "mlai-points"

        @staticmethod
        def get_client_class(name):
            assert name == "MLAIBackendClient"
            return CancellationClient

    agent = object.__new__(RooAgent)
    agent.skills = [FakeSkill()]
    agent.skill_executor = SkillExecutor()
    monkeypatch.setattr(
        agent_module,
        "get_settings",
        lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            ROO_API_KEY="roo-key",
            INTERNAL_API_KEY="internal-key",
        ),
    )

    result = await agent._execute_fast_points(
        "UVERIFIED",
        "cancel_coworking",
        date="2026-08-25",
        channel_id="CCOWORK",
        thread_ts="111.222",
    )

    assert captured == {
        "slack_user_id": "UVERIFIED",
        "booking_id": "current-booking-id",
    }
    assert "cancelled" in result["message"].lower()
    assert "8 point refunded" in result["message"]


class CoworkingClient:
    def __init__(self, *, balance=9):
        self.balance = balance

    async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None, admin_slack_user_id=None):
        return {
            "id": "00000000-0000-4000-8000-000000000003",
            "date": booking_date,
            "status": "booked",
            "points_cost": 4,
            "standard_points_cost": 8,
            "monthly_update_discount_applied": True,
            "founder_tools_explicitly_linked": False,
            "founder_tools_connection_type": None,
            "founder_tools_account_linked": False,
        }

    async def get_my_bookings(self, slack_user_id, *, booking_id=None):
        return [{"id": booking_id, "status": "booked"}]

    async def get_balance(self, slack_user_id):
        return {"balance": self.balance}


@pytest.mark.asyncio
@pytest.mark.parametrize("dm_ok", [True, False])
async def test_channel_coworking_confirmation_never_shares_remaining_balance(
    monkeypatch,
    tmp_path,
    dm_ok,
):
    direct_messages, ephemeral_messages = _capture_private_delivery(monkeypatch, dm_ok=dm_ok)
    store = coworking_intent_store(tmp_path / "coworking.db")
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)

    result = await SkillExecutor()._book_coworking_with_intent(
        client=CoworkingClient(balance=9),
        target_user_id="UMEMBER",
        requested_by_user_id="UMEMBER",
        booking_date="2026-08-14",
        text="book coworking tomorrow",
        channel_id="CPOINTS",
        thread_ts="111.222",
        admin_checkin=False,
    )

    assert "Booked you in" in result["message"]
    assert "Cost: 4 points" in result["message"]
    assert "balance" not in result["message"].lower()
    assert result["data"]["dm_delivered"] is dm_ok
    assert all("9 points" not in message["text"] for message in ephemeral_messages)
    assert direct_messages[0]["user"] == "UMEMBER"
    assert "Balance remaining: 9 points" in direct_messages[0]["text"]


@pytest.mark.asyncio
async def test_dm_coworking_confirmation_returns_remaining_balance_directly(
    monkeypatch,
    tmp_path,
):
    direct_messages, _ = _capture_private_delivery(monkeypatch)
    current_dm_messages = []

    def post_current_dm(**kwargs):
        current_dm_messages.append(kwargs)
        return {"ok": True, "ts": "333.444"}

    monkeypatch.setattr("roo.slack_client.post_message", post_current_dm)
    store = coworking_intent_store(tmp_path / "coworking.db")
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)

    result = await SkillExecutor()._book_coworking_with_intent(
        client=CoworkingClient(balance=9),
        target_user_id="UMEMBER",
        requested_by_user_id="UMEMBER",
        booking_date="2026-08-14",
        text="book coworking tomorrow",
        channel_id="DPRIVATE",
        thread_ts="111.222",
        admin_checkin=False,
    )

    assert result["message"] == ""
    assert result["suppress_post"] is True
    assert "Balance remaining: 9 points" in current_dm_messages[0]["text"]
    assert current_dm_messages[0]["client_msg_id"]
    assert direct_messages == []


@pytest.mark.asyncio
async def test_admin_coworking_confirmation_only_dms_target_balance(
    monkeypatch,
    tmp_path,
):
    direct_messages, _ = _capture_private_delivery(monkeypatch)
    store = coworking_intent_store(tmp_path / "coworking.db")
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)

    result = await SkillExecutor()._book_coworking_with_intent(
        client=CoworkingClient(balance=13),
        target_user_id="UTARGET",
        requested_by_user_id="UADMIN",
        booking_date="2026-08-14",
        text="check <@UTARGET> in tomorrow",
        channel_id="CADMIN",
        thread_ts="111.222",
        admin_checkin=True,
    )

    assert "Checked <@UTARGET> in" in result["message"]
    assert "Cost: 4 points" in result["message"]
    assert "balance" not in result["message"].lower()
    assert direct_messages[0]["user"] == "UTARGET"
    assert "Balance remaining: 13 points" in direct_messages[0]["text"]


class AwardClient:
    async def get_admin_details(self, slack_user_id):
        return {"slack_user_id": slack_user_id, "role": "admin"}

    async def get_admin_allowance(self, slack_user_id):
        return {"remaining": 100, "allowance": 100}

    async def get_user_by_slack_id(self, slack_user_id):
        return "user-id"

    async def award_points(self, requester_slack_id, target_slack_id, points, reason):
        return {"points_awarded": points, "new_balance": 88}


@pytest.mark.asyncio
async def test_manual_award_keeps_resulting_balance_out_of_public_confirmation(monkeypatch):
    direct_messages, _ = _capture_private_delivery(monkeypatch)
    monkeypatch.setattr("roo.slack_client.get_bot_user_id", lambda: "UROO")

    result = await SkillExecutor()._handle_points_action(
        client=AwardClient(),
        action="award_points",
        params={"points": 5, "reason": "helping at the event"},
        text="award <@UTARGET> 5 points for helping at the event",
        user_id="UADMIN",
        channel_id="CADMIN",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "Awarded 5 points to <@UTARGET>" in result
    assert "88" not in result
    assert "new balance" not in result.lower()
    assert direct_messages[0]["user"] == "UTARGET"
    assert "new balance is 88 points" in direct_messages[0]["text"]
