from tests.roo.skill_test_support import patch_skill_dependency
import asyncio
import importlib
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str((Path(__file__).resolve().parents[2] / "roo-standalone")))
sys.modules.setdefault("frontmatter", SimpleNamespace(load=lambda *args, **kwargs: None))
sys.modules.pop("roo.skills.executor", None)

backend_module = importlib.import_module("roo.clients.mlai_backend")
coworking_module = importlib.import_module("roo.coworking_booking_intents")
coworking_schema_module = importlib.import_module("roo.coworking_booking_schema_v3")
main_module = importlib.import_module("roo.main")
approval_module = importlib.import_module("roo.points_request_approval")
slack_client_module = importlib.import_module("roo.slack_client")
executor_module = importlib.import_module("roo.skills.executor")
SkillExecutor = executor_module.SkillExecutor
skill_points_super_admin_slack_id = "UDEVADMIN"


def coworking_intent_store(db_path):
    coworking_schema_module.migrate_coworking_booking_intents_v3(db_path)
    return coworking_module.CoworkingBookingIntentStore(db_path)


def complete_coworking_booking_result(
    booking_date,
    *,
    cost=8,
    discount_applied=None,
    explicitly_linked=False,
):
    if discount_applied is None:
        discount_applied = cost < 8
    return {
        "id": "00000000-0000-4000-8000-000000000001",
        "date": booking_date,
        "status": "booked",
        "points_cost": cost,
        "standard_points_cost": 8,
        "monthly_update_discount_applied": discount_applied,
        "founder_tools_account_linked": explicitly_linked,
        "founder_tools_connection_type": (
            "explicit" if explicitly_linked else None
        ),
        "founder_tools_explicitly_linked": explicitly_linked,
    }


@pytest.fixture(autouse=True)
def clear_points_request_summary_cache():
    approval_module.clear_points_request_summaries()
    yield
    approval_module.clear_points_request_summaries()


class FakePointsClient:
    def __init__(self):
        self.created = None
        self.attached = None

    async def create_points_request(
        self,
        requester_slack_id,
        target_slack_id,
        points,
        reason,
        slack_channel_id=None,
        slack_thread_ts=None,
    ):
        self.created = {
            "requester_slack_id": requester_slack_id,
            "target_slack_id": target_slack_id,
            "points": points,
            "reason": reason,
            "slack_channel_id": slack_channel_id,
            "slack_thread_ts": slack_thread_ts,
        }
        return {"id": 42}

    async def attach_points_request_slack_summary(
        self,
        request_id,
        slack_channel_id,
        slack_thread_ts,
        slack_summary_message_ts,
    ):
        self.attached = {
            "request_id": request_id,
            "slack_channel_id": slack_channel_id,
            "slack_thread_ts": slack_thread_ts,
            "slack_summary_message_ts": slack_summary_message_ts,
        }
        return {"ok": True}


class FakeTopupPurchaseClient:
    def __init__(self, response=None):
        self.created = None
        self.response = response or {
            "id": "purchase-uuid",
            "frontend_checkout_page_url": "https://mlai.au/roo/topup/purchase-uuid",
        }

    async def create_points_purchase(
        self,
        slack_user_id,
        pack_id=None,
        points_amount=None,
        purchase_from=None,
    ):
        self.created = {
            "slack_user_id": slack_user_id,
            "pack_id": pack_id,
            "points_amount": points_amount,
            "purchase_from": purchase_from,
        }
        return self.response


class FakeTopupButtonsClient:
    def __init__(self, response=None):
        self.created = None
        self.response = response or {
            "checkout_request_id": "EvTopup123",
            "options": [
                {
                    "pack_id": "topup_5",
                    "points_amount": 10,
                    "amount_cents": 1999,
                    "currency": "aud",
                    "expires_at": "2026-07-28T10:00:00Z",
                    "checkout_session_url": (
                        "https://checkout.stripe.com/c/pay/cs_test_topup_5#checkout"
                    ),
                },
                {
                    "pack_id": "topup_10",
                    "points_amount": 20,
                    "amount_cents": 3699,
                    "currency": "aud",
                    "expires_at": "2026-07-28T10:00:00Z",
                    "checkout_session_url": (
                        "https://checkout.stripe.com/c/pay/cs_test_topup_10"
                    ),
                },
                {
                    "pack_id": "topup_25",
                    "points_amount": 50,
                    "amount_cents": 6399,
                    "currency": "aud",
                    "expires_at": "2026-07-28T10:00:00Z",
                    "checkout_session_url": (
                        "https://checkout.stripe.com/c/pay/cs_test_topup_25"
                    ),
                },
            ],
            "errors": [],
        }

    async def create_points_checkout_options(
        self,
        slack_user_id,
        *,
        checkout_request_id,
        pack_ids=None,
        purchase_from=None,
    ):
        self.created = {
            "slack_user_id": slack_user_id,
            "checkout_request_id": checkout_request_id,
            "pack_ids": pack_ids,
            "purchase_from": purchase_from,
        }
        if pack_ids is None:
            return self.response
        selected = [
            option
            for option in self.response["options"]
            if option["pack_id"] in pack_ids
        ]
        return {**self.response, "options": selected}


class FakeBalanceClient:
    def __init__(self, response, admin_allowance=None, allowance_error=None):
        self.response = response
        self.admin_allowance = admin_allowance or {"error": "Not a points admin"}
        self.allowance_error = allowance_error
        self.allowance_user_id = None

    async def get_balance(self, slack_user_id):
        return self.response

    async def get_admin_allowance(self, slack_user_id):
        self.allowance_user_id = slack_user_id
        if self.allowance_error:
            raise self.allowance_error
        return self.admin_allowance


class FakeRewardsClient:
    def __init__(self, rewards, balance_response=None, balance_error=None):
        self.rewards = rewards
        self.balance_response = balance_response
        self.balance_error = balance_error
        self.list_rewards_user_id = None
        self.balance_user_id = None

    async def list_rewards(self, slack_user_id=None):
        self.list_rewards_user_id = slack_user_id
        return self.rewards

    async def get_balance(self, slack_user_id):
        self.balance_user_id = slack_user_id
        if self.balance_error:
            raise self.balance_error
        return self.balance_response or {"balance": 12, "lifetime_earned": 42}


class FailingTopupPurchaseClient(FakeTopupPurchaseClient):
    async def create_points_purchase(
        self,
        slack_user_id,
        pack_id=None,
        points_amount=None,
        purchase_from=None,
    ):
        self.created = {
            "slack_user_id": slack_user_id,
            "pack_id": pack_id,
            "points_amount": points_amount,
            "purchase_from": purchase_from,
        }
        request = httpx.Request(
            "POST",
            "https://backend.test/api/v1/points/purchases/",
        )
        response = httpx.Response(
            400,
            request=request,
            json={"error": "Top-up purchases are not available for this account."},
        )
        raise httpx.HTTPStatusError("bad request", request=request, response=response)


class BalanceCapTopupPurchaseClient(FakeTopupPurchaseClient):
    async def create_points_purchase(
        self,
        slack_user_id,
        pack_id=None,
        points_amount=None,
        purchase_from=None,
    ):
        request = httpx.Request(
            "POST",
            "https://backend.test/api/v1/points/purchases/",
        )
        response = httpx.Response(
            400,
            request=request,
            json={"error": "Top-up purchase would exceed the 100-point spendable balance cap"},
        )
        raise httpx.HTTPStatusError("bad request", request=request, response=response)


class FailingCreatePointsClient(FakePointsClient):
    async def create_points_request(
        self,
        requester_slack_id,
        target_slack_id,
        points,
        reason,
        slack_channel_id=None,
        slack_thread_ts=None,
    ):
        request = httpx.Request(
            "POST",
            "https://backend.test/api/v1/points/requests/",
        )
        response = httpx.Response(
            404,
            request=request,
            json={"detail": "Not Found"},
        )
        raise httpx.HTTPStatusError("not found", request=request, response=response)


class FailingAttachPointsClient(FakePointsClient):
    async def attach_points_request_slack_summary(
        self,
        request_id,
        slack_channel_id,
        slack_thread_ts,
        slack_summary_message_ts,
    ):
        self.attached = {
            "request_id": request_id,
            "slack_channel_id": slack_channel_id,
            "slack_thread_ts": slack_thread_ts,
            "slack_summary_message_ts": slack_summary_message_ts,
        }
        request = httpx.Request(
            "PATCH",
            f"https://backend.test/api/v1/points/requests/{request_id}/slack-summary/",
        )
        response = httpx.Response(
            404,
            request=request,
            json={"detail": "Not Found"},
        )
        raise httpx.HTTPStatusError("not found", request=request, response=response)


class FakePointsAdminClient:
    def __init__(self):
        self.promote_args = None
        self.revoke_args = None
        self.allowance_args = None

    def _clean_slack_id(self, user_id):
        return str(user_id).strip("<@>")

    async def get_admin_details(self, slack_user_id):
        return {"slack_user_id": slack_user_id, "role": "admin"}

    async def promote_points_admin(self, requester_slack_id, target_slack_id):
        self.promote_args = (requester_slack_id, target_slack_id)
        return {"target_slack_id": target_slack_id}

    async def set_points_admin_weekly_allowance(
        self,
        requester_slack_id,
        target_slack_id,
        weekly_allowance,
    ):
        self.allowance_args = (requester_slack_id, target_slack_id, weekly_allowance)
        return {
            "target_slack_id": target_slack_id,
            "weekly_allowance": weekly_allowance,
        }

    async def revoke_points_admin(self, requester_slack_id, target_slack_id):
        self.revoke_args = (requester_slack_id, target_slack_id)
        return {"target_slack_id": target_slack_id, "revoked": True}


class FakeAlreadyAdminClient(FakePointsAdminClient):
    async def promote_points_admin(self, requester_slack_id, target_slack_id):
        self.promote_args = (requester_slack_id, target_slack_id)
        return {"target_slack_id": target_slack_id, "already_admin": True}


class FakeMissingPointsAdminClient(FakePointsAdminClient):
    async def set_points_admin_weekly_allowance(
        self,
        requester_slack_id,
        target_slack_id,
        weekly_allowance,
    ):
        self.allowance_args = (requester_slack_id, target_slack_id, weekly_allowance)
        return {"error": "Not a points admin"}


class FakeAlreadyRevokedClient(FakePointsAdminClient):
    async def revoke_points_admin(self, requester_slack_id, target_slack_id):
        self.revoke_args = (requester_slack_id, target_slack_id)
        return {"target_slack_id": target_slack_id, "already_revoked": True}


class FakeAwardGuardClient(FakePointsAdminClient):
    def __init__(self):
        super().__init__()
        self.allowance_lookup_called = False
        self.award_called = False

    async def get_admin_allowance(self, requester_slack_id):
        self.allowance_lookup_called = True
        return {"remaining": 100, "allowance": 100}

    async def award_points(self, requester_slack_id, target_slack_id, points, reason):
        self.award_called = True
        return {"points_awarded": points, "new_balance": 999}


class FakePartnerRestrictedClient(FakeAwardGuardClient):
    def __init__(self):
        super().__init__()
        self.create_called = False
        self.approve_called = False

    async def get_admin_details(self, slack_user_id):
        return {"slack_user_id": slack_user_id, "role": "partner"}

    async def create_task(self, *args, **kwargs):
        self.create_called = True
        return {"id": 1}

    async def approve_task(self, *args, **kwargs):
        self.approve_called = True
        return {"points_awarded": 5}


def test_extract_points_request_reason_supports_requesting_phrase():
    executor = SkillExecutor()

    reason = executor._extract_points_request_reason(
        "I'm requesting 6 points for volunteering at MedHack"
    )

    assert reason == "volunteering at MedHack"


def test_extract_points_request_reason_supports_award_me_phrase():
    executor = SkillExecutor()

    reason = executor._extract_points_request_reason(
        "please award me 6 roo points for volunteering at medhack"
    )

    assert reason == "volunteering at medhack"


@pytest.mark.asyncio
async def test_request_points_creates_request_and_suppresses_auto_post(monkeypatch):
    executor = SkillExecutor()
    client = FakePointsClient()
    posted_messages = []

    patch_skill_dependency(monkeypatch, 'post_message', lambda **kwargs: posted_messages.append(kwargs) or {"ts": "222.333"})
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="request_points",
        params={"points": 5, "reason": "helping at the event"},
        text="request 5 points for helping at the event",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert result["suppress_post"] is True
    assert result["data"]["request_id"] == 42
    assert client.created == {
        "requester_slack_id": "U123",
        "target_slack_id": "U123",
        "points": 5,
        "reason": "helping at the event",
        "slack_channel_id": "C123",
        "slack_thread_ts": "111.222",
    }
    assert client.attached == {
        "request_id": 42,
        "slack_channel_id": "C123",
        "slack_thread_ts": "111.222",
        "slack_summary_message_ts": "222.333",
    }
    assert posted_messages[0]["thread_ts"] == "111.222"
    assert "Points Admins can approve this by reacting with a green tick" in posted_messages[0]["text"]
    assert posted_messages[0]["metadata"] == {
        "event_type": "roo_points_request",
        "event_payload": {
            "request_id": 42,
            "requester_slack_id": "U123",
            "target_slack_id": "U123",
            "points": 5,
            "reason": "helping at the event",
            "slack_thread_ts": "111.222",
        },
    }


@pytest.mark.asyncio
async def test_request_points_handles_im_requesting_phrase(monkeypatch):
    executor = SkillExecutor()
    client = FakePointsClient()
    posted_messages = []

    patch_skill_dependency(monkeypatch, 'post_message', lambda **kwargs: posted_messages.append(kwargs) or {"ts": "222.333"})
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="request_points",
        params={"action": "request", "points": 6, "reason": ""},
        text="I'm requesting 6 points for volunteering at MedHack",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert result["suppress_post"] is True
    assert client.created["points"] == 6
    assert client.created["reason"] == "volunteering at MedHack"
    assert "requested *6 points* for: volunteering at MedHack" in posted_messages[0]["text"]


@pytest.mark.asyncio
async def test_request_points_404_returns_integration_error(monkeypatch):
    executor = SkillExecutor()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=FailingCreatePointsClient(),
        action="request_points",
        params={"points": 12, "reason": "running the 21st x MLAI event"},
        text="I'm requesting 12 points for running the 21st x MLAI event",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert "queue that points request for admin approval" in result
    assert "Double-check the ID or date" not in result


@pytest.mark.asyncio
async def test_request_points_attach_failure_keeps_slack_approval_active(monkeypatch):
    executor = SkillExecutor()
    posted_messages = []

    patch_skill_dependency(monkeypatch, 'post_message', lambda **kwargs: posted_messages.append(kwargs) or {"ts": "222.333"})
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=FailingAttachPointsClient(),
        action="request_points",
        params={"points": 5, "reason": "helping at the event"},
        text="request 5 points for helping at the event",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert result["suppress_post"] is True
    assert result["data"]["request_id"] == 42
    assert posted_messages[0]["thread_ts"] == "111.222"
    assert posted_messages[0]["metadata"]["event_payload"]["request_id"] == 42
    assert (
        approval_module.get_remembered_points_request_summary("C123", "222.333")["id"] == 42
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("from_chat", [False, True])
async def test_award_me_phrase_is_converted_into_points_request(monkeypatch, from_chat):
    from roo.bridge_mentions import VerifiedBridgeContext

    context = VerifiedBridgeContext("a" * 64, "member", "bot", (), ()) if from_chat else None
    executor = SkillExecutor()
    client = FakePointsClient()
    posted_messages = []

    patch_skill_dependency(monkeypatch, 'post_message', lambda **kwargs: posted_messages.append(kwargs) or {"ts": "222.333"})
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="award_points",
        params={"action": "award_points", "points": 6, "reason": ""},
        text="please award me 6 roo points for volunteering at medhack",
        verified_bridge_context=context,
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert result["suppress_post"] is True
    assert client.created["target_slack_id"] == "U123"
    assert client.created["reason"] == "volunteering at medhack"
    assert "requested *6 points* for: volunteering at medhack" in posted_messages[0]["text"]


@pytest.mark.asyncio
async def test_request_points_rejected_in_dm():
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=FakePointsClient(),
        action="request_points",
        params={"points": 5, "reason": "helping at the event"},
        text="request 5 points for helping at the event",
        user_id="U123",
        channel_id="D123",
        thread_ts="111.222",
        skill=None,
    )

    assert "shared channel or thread" in result


@pytest.mark.asyncio
async def test_non_admin_balance_summary_includes_lifetime_purchased_without_allowance():
    executor = SkillExecutor()
    client = FakeBalanceClient(
        {
            "balance": 15,
            "lifetime_earned": 42,
            "lifetime_spent": 27,
            "lifetime_purchased": 10,
        }
    )

    result = await executor._handle_points_action(
        client=client,
        action="balance",
        params={},
        text="points",
        user_id="U123",
        channel_id="D123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    result = result["message"]
    assert "Current Balance:** 15 points" in result
    assert "Lifetime Earned:** 42 points" in result
    assert "Lifetime Spent:** 27 points" in result
    assert "Lifetime Purchased:** 10 points" in result
    assert "Admin Giveaway Allowance" not in result
    assert client.allowance_user_id == "U123"


@pytest.mark.asyncio
async def test_balance_summary_includes_allowance_for_confirmed_points_admin():
    executor = SkillExecutor()
    client = FakeBalanceClient(
        {
            "balance": 131,
            "lifetime_earned": 247,
            "lifetime_spent": 116,
            "lifetime_purchased": 0,
        },
        admin_allowance={"allowance": 100, "used": 28, "remaining": 72},
    )

    result = await executor._handle_points_action(
        client=client,
        action="balance",
        params={},
        text="points",
        user_id="UADMIN",
        channel_id="D123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    message = result["message"]
    assert "Admin Giveaway Allowance:** 72 of 100 points remaining this week" in message
    assert "28 used; resets Monday" in message
    assert client.allowance_user_id == "UADMIN"


@pytest.mark.asyncio
async def test_balance_summary_omits_allowance_when_lookup_fails():
    executor = SkillExecutor()
    client = FakeBalanceClient(
        {"balance": 15, "lifetime_earned": 42, "lifetime_spent": 27},
        allowance_error=RuntimeError("backend unavailable"),
    )

    result = await executor._handle_points_action(
        client=client,
        action="balance",
        params={},
        text="points",
        user_id="U123",
        channel_id="D123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    message = result["message"]
    assert "Current Balance:** 15 points" in message
    assert "Admin Giveaway Allowance" not in message


@pytest.mark.asyncio
async def test_list_rewards_response_includes_catalog_context():
    executor = SkillExecutor()
    client = FakeRewardsClient(
        [
            {
                "code": "WORKSHOP_FREE",
                "name": "Free Workshop Ticket",
                "description": "Events (Limited Stock)",
                "cost_points": 42,
                "fulfillment": "manual",
                "stock_remaining": 5,
                "can_afford": False,
                "user_balance": 12,
            },
            {
                "code": "STICKER",
                "name": "Sticker",
                "description": "Merch",
                "cost_points": 1,
                "fulfillment": "manual",
                "stock_remaining": None,
                "can_afford": True,
                "user_balance": 12,
            },
            {
                "code": "COWORKING_DAY",
                "name": "1 Day Hot-desk",
                "description": "Coworking",
                "cost_points": 4,
                "fulfillment": "auto",
                "stock_remaining": None,
                "can_afford": True,
                "user_balance": 12,
            },
        ]
    )

    result = await executor._handle_points_action(
        client=client,
        action="list_rewards",
        params={},
        text="rewards",
        user_id="U123",
        channel_id="D123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    result = result["message"]
    assert client.list_rewards_user_id == "U123"
    assert client.balance_user_id == "U123"
    assert "Your balance: **12 points**" in result
    assert "Lifetime earned: **42 points**" in result
    assert "**Sticker** (`STICKER`) - 1 point" in result
    assert "Merch; admin approval; you can redeem this now" in result
    assert "**1 Day Hot-desk** (`COWORKING_DAY`) - 4 points" in result
    assert "Coworking; instant redemption; you can redeem this now" in result
    assert "**Free Workshop Ticket** (`WORKSHOP_FREE`) - 42 points" in result
    assert "Events (Limited Stock); 5 left; admin approval; need 30 more points" in result
    assert "SEO article generation costs 4 Roo Points" in result
    assert "variable Roo Points bid" in result
    assert "Bounties and paid work generally go to members with the highest lifetime earned Roo Points" in result
    assert "MLAI committee" in result
    assert "at least 100 lifetime earned Roo Points" in result
    assert "reward request <CODE>" in result


@pytest.mark.asyncio
async def test_list_rewards_still_renders_when_balance_lookup_fails():
    executor = SkillExecutor()
    client = FakeRewardsClient(
        [
            {
                "code": "EVENT_TICKET",
                "name": "Free Community Event Ticket",
                "description": "Events",
                "cost_points": 6,
                "fulfillment": "manual",
                "stock_remaining": None,
                "can_afford": True,
                "user_balance": 10,
            },
        ],
        balance_error=RuntimeError("balance timeout"),
    )

    result = await executor._handle_points_action(
        client=client,
        action="list_rewards",
        params={},
        text="rewards",
        user_id="U123",
        channel_id="D123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    result = result["message"]
    assert client.balance_user_id == "U123"
    assert "Your balance: **10 points**" in result
    assert "Free Community Event Ticket" in result
    assert "SEO article generation costs 4 Roo Points" in result
    assert "Bounties and paid work" in result


@pytest.mark.asyncio
async def test_topup_points_disabled_returns_feature_message(monkeypatch):
    executor = SkillExecutor()
    client = FakeTopupPurchaseClient()

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(ROO_POINTS_TOPUP_ENABLED=False))

    result = await executor._handle_points_action(
        client=client,
        action="topup_points",
        params={"points": 10},
        text="buy 10 roo points",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "not enabled yet" in result
    assert client.created is None


@pytest.mark.asyncio
async def test_topup_points_missing_pack_lists_fixed_packs(monkeypatch):
    executor = SkillExecutor()

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(ROO_POINTS_TOPUP_ENABLED=True))

    result = await executor._handle_points_action(
        client=FakeTopupPurchaseClient(),
        action="topup_points",
        params={},
        text="top up Roo Points",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "Available Top-up Roo Points packs" in result
    assert "10 Top-up Roo Points - A$19.99" in result
    assert "20 Top-up Roo Points - A$36.99" in result
    assert "50 Top-up Roo Points - A$63.99" in result
    assert "price per point" not in result.lower()


@pytest.mark.asyncio
async def test_topup_points_missing_pack_sends_three_stripe_buttons_by_dm(
    monkeypatch,
):
    executor = SkillExecutor()
    client = FakeTopupButtonsClient()
    delivered = {}

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(
            ROO_POINTS_TOPUP_ENABLED=True,
            ROO_POINTS_TOPUP_BUTTONS_ENABLED=True,
            roo_points_stripe_checkout_hosts={"checkout.stripe.com"},
        ))
    patch_skill_dependency(monkeypatch, 'send_dm', lambda user_id, text, **kwargs: (
            delivered.update({"user_id": user_id, "text": text, **kwargs})
            or {"ok": True, "channel": "D123", "ts": "333.444"}
        ))

    result = await executor._handle_points_action(
        client=client,
        action="topup_points",
        params={},
        text="top up Roo Points",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
        request_id="EvTopup123",
    )

    assert result["suppress_post"] is False
    assert result["message"] == (
        "🔒 I’ve sent <@U123> a direct message with private "
        "Stripe Checkout buttons. Check your DMs."
    )
    assert "checkout.stripe.com" not in result["message"]
    assert result["data"]["delivery"] == "direct_message"
    assert result["data"]["pack_ids"] == ["topup_5", "topup_10", "topup_25"]
    assert client.created == {
        "slack_user_id": "U123",
        "checkout_request_id": "EvTopup123",
        "pack_ids": None,
        "purchase_from": {
            "source": "slack",
            "slack_channel_id": "C123",
            "slack_thread_ts": "111.222",
        },
    }
    assert delivered["user_id"] == "U123"
    assert "private Stripe Checkout buttons" in delivered["text"]
    assert "thread_ts" not in delivered
    buttons = delivered["blocks"][1]["elements"]
    assert [button["text"]["text"] for button in buttons] == [
        "10 points · A$19.99",
        "20 points · A$36.99",
        "50 points · A$63.99",
    ]
    assert all(
        button["url"].startswith("https://checkout.stripe.com/")
        for button in buttons
    )
    assert buttons[1]["style"] == "primary"
    assert "checkout.stripe.com" not in delivered["text"]


@pytest.mark.asyncio
async def test_topup_points_dm_failure_posts_safe_public_recovery(monkeypatch):
    executor = SkillExecutor()
    client = FakeTopupButtonsClient()

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(
            ROO_POINTS_TOPUP_ENABLED=True,
            ROO_POINTS_TOPUP_BUTTONS_ENABLED=True,
            roo_points_stripe_checkout_hosts={"checkout.stripe.com"},
        ))
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: None)

    result = await executor._handle_points_action(
        client=client,
        action="topup_points",
        params={},
        text="topup",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
        request_id="EvTopupDmFailure",
    )

    assert result["suppress_post"] is False
    assert result["data"]["delivery"] == "direct_message"
    assert result["data"]["delivery_failed"] is True
    assert result["message"] == (
        "⚠️ I couldn’t open a private Slack DM for <@U123>. "
        "Please DM me `topup` and I’ll create fresh checkout buttons there."
    )
    assert "checkout.stripe.com" not in result["message"]


@pytest.mark.asyncio
async def test_topup_points_explicit_pack_returns_one_button_in_dm(monkeypatch):
    executor = SkillExecutor()
    client = FakeTopupButtonsClient()

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(
            ROO_POINTS_TOPUP_ENABLED=True,
            ROO_POINTS_TOPUP_BUTTONS_ENABLED=True,
            roo_points_stripe_checkout_hosts={"checkout.stripe.com"},
        ))
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: pytest.fail(
            "An existing DM checkout must post to its current channel"
        ))

    result = await executor._handle_points_action(
        client=client,
        action="topup_points",
        params={"points": 20},
        text="topup 20 points",
        user_id="U123",
        channel_id="D123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
        request_id="EvTopup20",
    )

    assert result["data"]["delivery"] == "direct_message"
    assert result["data"]["pack_ids"] == ["topup_10"]
    assert client.created["pack_ids"] == ["topup_10"]
    buttons = result["blocks"][1]["elements"]
    assert len(buttons) == 1
    assert buttons[0]["text"]["text"] == "20 points · A$36.99"
    assert "checkout.stripe.com" not in result["message"]


@pytest.mark.asyncio
async def test_topup_points_rejects_untrusted_checkout_url(monkeypatch):
    executor = SkillExecutor()
    client = FakeTopupButtonsClient(
        response={
            "checkout_request_id": "EvEvil",
            "options": [
                {
                    "pack_id": "topup_5",
                    "points_amount": 10,
                    "amount_cents": 1999,
                    "currency": "aud",
                    "checkout_session_url": "https://evil.example/checkout",
                }
            ],
            "errors": [],
        }
    )

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(
            ROO_POINTS_TOPUP_ENABLED=True,
            ROO_POINTS_TOPUP_BUTTONS_ENABLED=True,
            roo_points_stripe_checkout_hosts={"checkout.stripe.com"},
        ))
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: pytest.fail("Untrusted links must never be posted"))

    result = await executor._handle_points_action(
        client=client,
        action="topup_points",
        params={},
        text="topup",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
        request_id="EvEvil",
    )

    assert "trusted Stripe Checkout links" in result
    assert "evil.example" not in result


@pytest.mark.asyncio
async def test_topup_points_unsupported_pack_is_rejected(monkeypatch):
    executor = SkillExecutor()

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(ROO_POINTS_TOPUP_ENABLED=True))

    result = await executor._handle_points_action(
        client=FakeTopupPurchaseClient(),
        action="topup_points",
        params={"points": 100},
        text="buy 100 roo points",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "10, 20, or 50 Top-up Roo Points" in result


@pytest.mark.asyncio
async def test_topup_points_valid_pack_creates_purchase(monkeypatch):
    executor = SkillExecutor()
    client = FakeTopupPurchaseClient()

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(ROO_POINTS_TOPUP_ENABLED=True))

    result = await executor._handle_points_action(
        client=client,
        action="topup_points",
        params={},
        text="buy 10 roo points",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "https://mlai.au/roo/topup/purchase-uuid" in result
    assert "not money" in result
    assert "no cash value" in result
    assert "do not count toward lifetime earned contribution" in result
    assert client.created == {
        "slack_user_id": "U123",
        "pack_id": "topup_5",
        "points_amount": None,
        "purchase_from": {
            "source": "slack",
            "slack_channel_id": "C123",
            "slack_thread_ts": "111.222",
        },
    }


@pytest.mark.asyncio
async def test_topup_points_backend_error_is_friendly(monkeypatch):
    executor = SkillExecutor()

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(ROO_POINTS_TOPUP_ENABLED=True))

    result = await executor._handle_points_action(
        client=FailingTopupPurchaseClient(),
        action="topup_points",
        params={"points": 10},
        text="buy 10 roo points",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "couldn't create that top-up checkout" in result
    assert "Top-up purchases are not available" in result


@pytest.mark.asyncio
async def test_topup_points_balance_cap_message_is_clear(monkeypatch):
    executor = SkillExecutor()

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(ROO_POINTS_TOPUP_ENABLED=True))

    result = await executor._handle_points_action(
        client=BalanceCapTopupPurchaseClient(),
        action="topup_points",
        params={"points": 10},
        text="topup 10 points",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "heaps of Roo Points" in result
    assert "100-point spendable balance cap" in result
    assert "Use some points first" in result


@pytest.mark.asyncio
async def test_execute_mlai_points_prefers_roo_api_key(monkeypatch):
    executor = SkillExecutor()
    captured = {}

    async def fake_handle_points_action(
        self,
        client,
        action,
        params,
        text,
        user_id,
        channel_id,
        thread_ts,
        skill,
    ):
        captured["client"] = client
        captured["action"] = action
        return {"ok": True}

    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="mlai-api-key",
            ROO_API_KEY="roo-api-key",
            INTERNAL_API_KEY="internal-key",
        ))
    monkeypatch.setattr(backend_module, "MLAIBackendClient", InitCapturingBackendClient)
    monkeypatch.setattr(
        type(executor.owner_of("_handle_points_action")),
        "_handle_points_action",
        fake_handle_points_action,
    )

    result = await executor._execute_mlai_points(
        skill=SimpleNamespace(name="mlai-points"),
        text="request 5 points for helping at the event",
        params={"action": "request_points", "points": 5, "reason": "helping at the event"},
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
    )

    assert result == {"ok": True}
    assert captured["action"] == "request_points"
    assert isinstance(captured["client"], InitCapturingBackendClient)
    assert InitCapturingBackendClient.last_init["kwargs"] == {
        "base_url": "https://backend.test",
        "api_key": "roo-api-key",
        "internal_api_key": "internal-key",
    }


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_promote_points_admin_authorized(monkeypatch):
    executor = SkillExecutor()
    client = FakePointsAdminClient()
    ensured_users = []

    async def fake_ensure_user_exists(user_id):
        ensured_users.append(user_id)

    monkeypatch.setattr(executor.owner_of('_ensure_user_exists'), "_ensure_user_exists", fake_ensure_user_exists)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="promote_points_admin",
        params={},
        text="promote <@UTARGET> to roo points admin",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert ensured_users == ["UTARGET"]
    assert client.promote_args == (
        skill_points_super_admin_slack_id,
        "UTARGET",
    )
    assert "<@UTARGET> is now a Roo Points Admin" in result


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_promote_points_admin_denies_unauthorized_user(monkeypatch):
    executor = SkillExecutor()
    client = FakePointsAdminClient()
    ensured_users = []

    async def fake_ensure_user_exists(user_id):
        ensured_users.append(user_id)

    monkeypatch.setattr(executor.owner_of('_ensure_user_exists'), "_ensure_user_exists", fake_ensure_user_exists)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="promote_points_admin",
        params={},
        text="promote <@UTARGET> to roo points admin",
        user_id="UNAUTHORIZED",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert "only the configured Points Admin manager in the authorized Slack workspace can manage Points Admin access and weekly allowances" in result
    assert client.promote_args is None
    assert ensured_users == []


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_promote_points_admin_requires_exactly_one_tagged_user(monkeypatch):
    executor = SkillExecutor()
    client = FakePointsAdminClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    missing_result = await executor._handle_points_action(
        client=client,
        action="promote_points_admin",
        params={},
        text="promote sam to roo points admin",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )
    multiple_result = await executor._handle_points_action(
        client=client,
        action="promote_points_admin",
        params={},
        text="promote <@UONE> and <@UTWO> to roo points admin",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert "Tag exactly one user to promote them to Roo Points Admin." in missing_result
    assert "I found multiple mentions there" in multiple_result


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_promote_points_admin_handles_already_admin_idempotently(monkeypatch):
    executor = SkillExecutor()
    client = FakeAlreadyAdminClient()

    async def fake_ensure_user_exists(_user_id):
        return None

    monkeypatch.setattr(executor.owner_of('_ensure_user_exists'), "_ensure_user_exists", fake_ensure_user_exists)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="promote_points_admin",
        params={},
        text="make <@UTARGET> a roo points admin",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert client.promote_args == (
        skill_points_super_admin_slack_id,
        "UTARGET",
    )
    assert "<@UTARGET> is already a Roo Points Admin." == result


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_revoke_points_admin_authorized(monkeypatch):
    executor = SkillExecutor()
    client = FakePointsAdminClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="revoke_points_admin",
        params={},
        text="remove <@UTARGET> as roo points admin",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert client.revoke_args == (
        skill_points_super_admin_slack_id,
        "UTARGET",
    )
    assert "✅ Removed Roo Points Admin access from <@UTARGET>." == result


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_revoke_points_admin_denies_unauthorized_user(monkeypatch):
    executor = SkillExecutor()
    client = FakePointsAdminClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="revoke_points_admin",
        params={},
        text="revoke <@UTARGET> as roo points admin",
        user_id="UNAUTHORIZED",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert "only the configured Points Admin manager in the authorized Slack workspace can manage Points Admin access and weekly allowances" in result
    assert client.revoke_args is None


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_revoke_points_admin_handles_already_revoked_idempotently(monkeypatch):
    executor = SkillExecutor()
    client = FakeAlreadyRevokedClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="revoke_points_admin",
        params={},
        text="revoke <@UTARGET> as roo points admin",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert client.revoke_args == (
        skill_points_super_admin_slack_id,
        "UTARGET",
    )
    assert "<@UTARGET> already doesn't have Roo Points Admin access." == result


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_set_points_admin_allowance_authorized(monkeypatch):
    executor = SkillExecutor()
    client = FakePointsAdminClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="set_points_admin_allowance",
        params={},
        text="change <@UTARGET> weekly points allowance to 150",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert client.allowance_args == (
        skill_points_super_admin_slack_id,
        "UTARGET",
        150,
    )
    assert "✅ Set <@UTARGET>'s weekly points allowance to 150 points." == result


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_set_points_admin_allowance_denies_unauthorized_user(monkeypatch):
    executor = SkillExecutor()
    client = FakePointsAdminClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="set_points_admin_allowance",
        params={},
        text="set <@UTARGET> weekly points allowance to 150",
        user_id="UNAUTHORIZED",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert "only the configured Points Admin manager in the authorized Slack workspace can manage Points Admin access and weekly allowances" in result
    assert client.allowance_args is None


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_set_points_admin_allowance_requires_numeric_positive_value(monkeypatch):
    executor = SkillExecutor()
    client = FakePointsAdminClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    missing_result = await executor._handle_points_action(
        client=client,
        action="set_points_admin_allowance",
        params={},
        text="set <@UTARGET> weekly points allowance",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )
    invalid_result = await executor._handle_points_action(
        client=client,
        action="set_points_admin_allowance",
        params={},
        text="set <@UTARGET> weekly points allowance to 0",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert "What weekly allowance should I set?" in missing_result
    assert "Weekly points allowance has to be a positive number." == invalid_result


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_set_points_admin_allowance_surfaces_target_not_admin(monkeypatch):
    executor = SkillExecutor()
    client = FakeMissingPointsAdminClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="set_points_admin_allowance",
        params={},
        text="set <@UTARGET> weekly points allowance to 150",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert client.allowance_args == (
        skill_points_super_admin_slack_id,
        "UTARGET",
        150,
    )
    assert "<@UTARGET> isn't a Points Admin yet, so I can't update their allowance." == result


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_award_flow_reroutes_management_phrase_to_allowance_update(monkeypatch):
    executor = SkillExecutor()
    client = FakeAwardGuardClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="award_points",
        params={"action": "award_points"},
        text="please increase the number of points <@UTARGET> can give out weekly to 48",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert client.allowance_args == (
        skill_points_super_admin_slack_id,
        "UTARGET",
        48,
    )
    assert client.allowance_lookup_called is False
    assert client.award_called is False
    assert "✅ Set <@UTARGET>'s weekly points allowance to 48 points." == result


@pytest.mark.usefixtures("configured_points_manager")
@pytest.mark.asyncio
async def test_award_flow_reroutes_missing_tag_management_phrase_to_clarification(monkeypatch):
    executor = SkillExecutor()
    client = FakeAwardGuardClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="award_points",
        params={"action": "award_points"},
        text="please increase the number of points sam can give out weekly to 48",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert client.allowance_args is None
    assert client.allowance_lookup_called is False
    assert client.award_called is False
    assert "Tag exactly one user to change their weekly points allowance." == result


@pytest.mark.asyncio
async def test_partner_admin_cannot_award_points(monkeypatch):
    executor = SkillExecutor()
    client = FakePartnerRestrictedClient()

    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")

    result = await executor._handle_points_action(
        client=client,
        action="award_points",
        params={"points": 5, "reason": "helping out", "target_user": "UTARGET"},
        text="award <@UTARGET> 5 points for helping out",
        user_id="UPARTNER",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert "partner admins can only generate coworking reports" in result
    assert client.allowance_lookup_called is False
    assert client.award_called is False


@pytest.mark.asyncio
async def test_partner_admin_cannot_create_or_approve_tasks():
    executor = SkillExecutor()
    create_client = FakePartnerRestrictedClient()
    approve_client = FakePartnerRestrictedClient()
    edit_client = FakePartnerRestrictedClient()
    cancel_client = FakePartnerRestrictedClient()

    create_result = await executor._handle_points_action(
        client=create_client,
        action="create_task",
        params={"title": "Partner task", "points": 5, "portfolio": "ops"},
        text="create task Partner task worth 5 points",
        user_id="UPARTNER",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )
    approve_result = await executor._handle_points_action(
        client=approve_client,
        action="approve_task",
        params={"task_id": 42},
        text="approve task 42",
        user_id="UPARTNER",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )
    edit_result = await executor._handle_points_action(
        client=edit_client,
        action="edit_task",
        params={"task_id": 42, "title": "Updated partner task"},
        text="edit task 42 title to Updated partner task",
        user_id="UPARTNER",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )
    cancel_result = await executor._handle_points_action(
        client=cancel_client,
        action="cancel_task",
        params={"task_id": 42},
        text="cancel task 42",
        user_id="UPARTNER",
        channel_id="C123",
        thread_ts="111.222",
        skill=None,
    )

    assert "partner admins can only generate coworking reports" in create_result
    assert "partner admins can only generate coworking reports" in approve_result
    assert "partner admins can only generate coworking reports" in edit_result
    assert "partner admins can only generate coworking reports" in cancel_result
    assert create_client.create_called is False
    assert approve_client.approve_called is False


class FakeApprovalClient:
    last_instance = None

    def __init__(self, *args, **kwargs):
        self.lookup_args = None
        self.approve_args = None
        FakeApprovalClient.last_instance = self

    async def get_points_request_by_slack_message(self, slack_channel_id, slack_message_ts):
        self.lookup_args = (slack_channel_id, slack_message_ts)
        return {
            "id": 7,
            "status": "pending",
            "requester_slack_id": "UREQUESTER",
            "target_slack_id": "UREQUESTER",
            "points": 5,
            "reason": "helping at the event",
            "slack_thread_ts": "111.222",
        }

    async def approve_points_request(self, request_id, admin_slack_id):
        self.approve_args = (request_id, admin_slack_id)
        return {"points_awarded": 5, "new_balance": 17}


class FailingApprovalClient(FakeApprovalClient):
    async def approve_points_request(self, request_id, admin_slack_id):
        request = httpx.Request("POST", "https://example.test")
        response = httpx.Response(403, request=request, json={"error": "Not a points admin"})
        raise httpx.HTTPStatusError("forbidden", request=request, response=response)


class LookupMissApprovalClient(FakeApprovalClient):
    async def get_points_request_by_slack_message(self, slack_channel_id, slack_message_ts):
        self.lookup_args = (slack_channel_id, slack_message_ts)
        return None


class InitCapturingBackendClient:
    last_init = None

    def __init__(self, *args, **kwargs):
        InitCapturingBackendClient.last_init = {
            "args": args,
            "kwargs": kwargs,
        }


class RecordingAsyncClient:
    def __init__(self, *, status_code=200, json_data=None):
        self.status_code = status_code
        self.json_data = {} if json_data is None else json_data
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def _response(self, method, url, *, json=None, params=None, headers=None, timeout=None):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "json": json,
                "params": params,
                "headers": headers,
                "timeout": timeout,
            }
        )
        return httpx.Response(
            self.status_code,
            request=httpx.Request(method, url),
            json=self.json_data,
        )

    async def request(self, method, url, **kwargs):
        return self._response(
            method,
            url,
            json=kwargs.get("json"),
            params=kwargs.get("params"),
            headers=kwargs.get("headers"),
            timeout=kwargs.get("timeout"),
        )

    async def post(self, url, *, json=None, headers=None, timeout=None):
        return self._response("POST", url, json=json, headers=headers, timeout=timeout)

    async def patch(self, url, *, json=None, headers=None, timeout=None):
        return self._response("PATCH", url, json=json, headers=headers, timeout=timeout)

    async def get(self, url, *, params=None, headers=None, timeout=None):
        return self._response("GET", url, params=params, headers=headers, timeout=timeout)


@pytest.mark.asyncio
async def test_reaction_approval_posts_confirmation(monkeypatch):
    posted_messages = []
    direct_messages = []

    monkeypatch.setattr(
        main_module,
        "get_settings",
        lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            INTERNAL_API_KEY="internal-key",
            ROO_API_KEY="roo-api-key",
        ),
    )
    monkeypatch.setattr(backend_module, "MLAIBackendClient", FakeApprovalClient)
    monkeypatch.setattr(
        main_module,
        "post_message",
        lambda **kwargs: posted_messages.append(kwargs) or {"ts": "333.444"},
    )
    monkeypatch.setattr(
        main_module,
        "send_dm",
        lambda user_id, text, **kwargs: direct_messages.append((user_id, text)) or {"ok": True},
    )

    await main_module._handle_reaction_added(
        {
            "user": "UADMIN",
            "reaction": "white_check_mark",
            "item": {"type": "message", "channel": "C123", "ts": "222.333"},
        }
    )

    assert FakeApprovalClient.last_instance.lookup_args == ("C123", "222.333")
    assert FakeApprovalClient.last_instance.approve_args == (7, "UADMIN")
    assert posted_messages[0]["thread_ts"] == "111.222"
    assert "approved by <@UADMIN>" in posted_messages[0]["text"]
    assert "<@UREQUESTER> received 5 points" in posted_messages[0]["text"]
    assert "17" not in posted_messages[0]["text"]
    assert direct_messages == [
        (
            "UREQUESTER",
            "✅ Your points request was approved. You received 5 points.\n"
            "Reason: helping at the event\nYour new balance is 17 points.",
        )
    ]


@pytest.mark.asyncio
async def test_boost_recheck_reaction_short_circuits_points_request_approval(monkeypatch):
    calls = []

    async def fake_boost_recheck(event):
        calls.append(event)
        return {"handled": True, "status": "restored"}

    async def fail_points_lookup(*args, **kwargs):
        raise AssertionError("A handled boost recheck must not enter points approval")

    monkeypatch.setattr(main_module, "handle_boost_recheck_reaction", fake_boost_recheck)
    monkeypatch.setattr(main_module, "_resolve_points_request_for_reaction", fail_points_lookup)

    event = {
        "user": "UFOUNDER",
        "reaction": "white_check_mark",
        "item": {"type": "message", "channel": "CBOOST", "ts": "222.333"},
    }
    await main_module._handle_reaction_added(event)

    assert calls == [event]


@pytest.mark.asyncio
async def test_reaction_approval_failure_dms_reactor(monkeypatch):
    posted_messages = []
    direct_messages = []

    monkeypatch.setattr(
        main_module,
        "get_settings",
        lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            INTERNAL_API_KEY="internal-key",
            ROO_API_KEY="roo-api-key",
        ),
    )
    monkeypatch.setattr(backend_module, "MLAIBackendClient", FailingApprovalClient)
    monkeypatch.setattr(
        main_module,
        "post_message",
        lambda **kwargs: posted_messages.append(kwargs) or {"ts": "333.444"},
    )
    monkeypatch.setattr(
        main_module,
        "send_dm",
        lambda user_id, text, **kwargs: direct_messages.append((user_id, text)),
    )

    await main_module._handle_reaction_added(
        {
            "user": "UNOTADMIN",
            "reaction": "white_check_mark",
            "item": {"type": "message", "channel": "C123", "ts": "222.333"},
        }
    )

    assert posted_messages == []
    assert direct_messages
    assert direct_messages[0][0] == "UNOTADMIN"
    assert "Not a points admin" in direct_messages[0][1]


@pytest.mark.asyncio
async def test_reaction_approval_uses_cached_summary_mapping_when_backend_lookup_misses(monkeypatch):
    posted_messages = []
    direct_messages = []

    approval_module.remember_points_request_summary(
        "C123",
        "222.333",
        {
            "id": 9,
            "status": "pending",
            "requester_slack_id": "UREQUESTER",
            "target_slack_id": "UREQUESTER",
            "points": 18,
            "reason": "helping out at the openclaw event last night",
            "slack_thread_ts": "111.222",
        },
    )

    monkeypatch.setattr(
        main_module,
        "get_settings",
        lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            INTERNAL_API_KEY="internal-key",
            ROO_API_KEY="roo-api-key",
        ),
    )
    monkeypatch.setattr(backend_module, "MLAIBackendClient", LookupMissApprovalClient)
    monkeypatch.setattr(
        main_module,
        "post_message",
        lambda **kwargs: posted_messages.append(kwargs) or {"ts": "333.444"},
    )
    monkeypatch.setattr(
        main_module,
        "send_dm",
        lambda user_id, text, **kwargs: direct_messages.append((user_id, text)) or {"ok": True},
    )

    await main_module._handle_reaction_added(
        {
            "user": "UADMIN",
            "reaction": "white_check_mark",
            "item": {"type": "message", "channel": "C123", "ts": "222.333"},
        }
    )

    assert LookupMissApprovalClient.last_instance.lookup_args == ("C123", "222.333")
    assert LookupMissApprovalClient.last_instance.approve_args == (9, "UADMIN")
    assert posted_messages[0]["thread_ts"] == "111.222"
    assert "<@UREQUESTER> received 5 points" in posted_messages[0]["text"]
    assert "17" not in posted_messages[0]["text"]
    assert approval_module.get_remembered_points_request_summary("C123", "222.333") is None
    assert direct_messages
    assert direct_messages[0][0] == "UREQUESTER"
    assert "Your new balance is 17 points" in direct_messages[0][1]


@pytest.mark.asyncio
async def test_reaction_approval_uses_message_metadata_for_heavy_check_mark(monkeypatch):
    posted_messages = []
    direct_messages = []

    monkeypatch.setattr(
        main_module,
        "get_settings",
        lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            INTERNAL_API_KEY="internal-key",
            ROO_API_KEY="roo-api-key",
        ),
    )
    monkeypatch.setattr(backend_module, "MLAIBackendClient", LookupMissApprovalClient)
    monkeypatch.setattr(
        main_module,
        "get_message",
        lambda channel, message_ts: {
            "metadata": {
                "event_type": "roo_points_request",
                "event_payload": {
                    "request_id": 12,
                    "requester_slack_id": "UREQUESTER",
                    "target_slack_id": "UREQUESTER",
                    "points": 18,
                    "reason": "helping out at the openclaw event last night",
                    "slack_thread_ts": "111.222",
                },
            }
        },
    )
    monkeypatch.setattr(
        main_module,
        "post_message",
        lambda **kwargs: posted_messages.append(kwargs) or {"ts": "333.444"},
    )
    monkeypatch.setattr(
        main_module,
        "send_dm",
        lambda user_id, text, **kwargs: direct_messages.append((user_id, text)) or {"ok": True},
    )

    await main_module._handle_reaction_added(
        {
            "user": "UADMIN",
            "reaction": "heavy_check_mark",
            "item": {"type": "message", "channel": "C123", "ts": "222.333"},
        }
    )

    assert LookupMissApprovalClient.last_instance.lookup_args == ("C123", "222.333")
    assert LookupMissApprovalClient.last_instance.approve_args == (12, "UADMIN")
    assert posted_messages[0]["thread_ts"] == "111.222"
    assert "<@UREQUESTER> received 5 points" in posted_messages[0]["text"]
    assert "17" not in posted_messages[0]["text"]
    assert direct_messages
    assert direct_messages[0][0] == "UREQUESTER"
    assert "Your new balance is 17 points" in direct_messages[0][1]


@pytest.mark.asyncio
async def test_reaction_approval_ignores_other_emoji(monkeypatch):
    posted_messages = []
    direct_messages = []

    monkeypatch.setattr(backend_module, "MLAIBackendClient", FakeApprovalClient)
    monkeypatch.setattr(
        main_module,
        "post_message",
        lambda **kwargs: posted_messages.append(kwargs) or {"ts": "333.444"},
    )
    monkeypatch.setattr(
        main_module,
        "send_dm",
        lambda user_id, text, **kwargs: direct_messages.append((user_id, text)),
    )

    await main_module._handle_reaction_added(
        {
            "user": "UADMIN",
            "reaction": "thumbsup",
            "item": {"type": "message", "channel": "C123", "ts": "222.333"},
        }
    )

    assert posted_messages == []
    assert direct_messages == []


def test_linear_meeting_file_request_helper_allows_short_attached_file_prompt():
    assert main_module._looks_like_linear_meeting_file_request(
        "send this to Linear as tasks",
        has_files=True,
    )
    assert not main_module._looks_like_linear_meeting_file_request(
        "send this to Linear as tasks",
        has_files=False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("subtype", [None, "file_share"])
async def test_slack_events_start_here_message_triggers_intro_handler(monkeypatch, subtype):
    handled_events = []
    scheduled_tasks = []
    real_create_task = asyncio.create_task

    async def fake_handle_start_here_intro(event):
        handled_events.append(event)

    def fake_create_task(coro):
        task = real_create_task(coro)
        scheduled_tasks.append(task)
        return task

    monkeypatch.setattr(slack_client_module, "get_channel_id", lambda name: "CSTART")
    monkeypatch.setattr(main_module, "_handle_start_here_intro", fake_handle_start_here_intro)
    monkeypatch.setattr(main_module.asyncio, "create_task", fake_create_task)

    event = {
        "type": "message",
        "user": "UINTRO",
        "channel": "CSTART",
        "ts": "111.222",
        "text": "I'm Jordan, building tools for tradies.",
    }
    if subtype:
        event["subtype"] = subtype
    payload = {"event": event}

    class FakeRequest:
        async def json(self):
            return payload

    response = await main_module.slack_events(FakeRequest())

    assert response.status_code == 200
    await asyncio.gather(*scheduled_tasks)
    assert handled_events == [payload["event"]]


@pytest.mark.asyncio
async def test_slack_events_ignores_start_here_thread_reply(monkeypatch):
    scheduled = []

    def fake_create_task(coro):
        coro.close()
        scheduled.append("called")
        return None

    monkeypatch.setattr(slack_client_module, "get_channel_id", lambda name: "CSTART")
    monkeypatch.setattr(main_module.asyncio, "create_task", fake_create_task)

    payload = {
        "event": {
            "type": "message",
            "user": "UINTRO",
            "channel": "CSTART",
            "ts": "111.222",
            "thread_ts": "111.222",
        }
    }

    class FakeRequest:
        async def json(self):
            return payload

    response = await main_module.slack_events(FakeRequest())

    assert response.status_code == 200
    assert scheduled == []


@pytest.mark.asyncio
async def test_slack_events_non_start_here_message_does_not_trigger_intro_handler(monkeypatch):
    scheduled = []

    def fake_create_task(coro):
        coro.close()
        scheduled.append("called")
        return None

    monkeypatch.setattr(slack_client_module, "get_channel_id", lambda name: "CSTART")
    monkeypatch.setattr(main_module.asyncio, "create_task", fake_create_task)

    payload = {
        "event": {
            "type": "message",
            "user": "UOTHER",
            "channel": "COTHER",
            "ts": "111.222",
        }
    }

    class FakeRequest:
        async def json(self):
            return payload

    response = await main_module.slack_events(FakeRequest())

    assert response.status_code == 200
    assert scheduled == []


@pytest.mark.asyncio
async def test_slack_events_bot_message_does_not_trigger_intro_handler(monkeypatch):
    scheduled = []

    def fake_create_task(coro):
        coro.close()
        scheduled.append("called")
        return None

    monkeypatch.setattr(slack_client_module, "get_channel_id", lambda name: "CSTART")
    monkeypatch.setattr(main_module.asyncio, "create_task", fake_create_task)

    payload = {
        "event": {
            "type": "message",
            "user": "UBOT",
            "channel": "CSTART",
            "ts": "111.222",
            "bot_id": "B123",
        }
    }

    class FakeRequest:
        async def json(self):
            return payload

    response = await main_module.slack_events(FakeRequest())

    assert response.status_code == 200
    assert scheduled == []


@pytest.mark.asyncio
async def test_slack_events_message_subtype_does_not_trigger_intro_handler(monkeypatch):
    scheduled = []

    def fake_create_task(coro):
        coro.close()
        scheduled.append("called")
        return None

    monkeypatch.setattr(slack_client_module, "get_channel_id", lambda name: "CSTART")
    monkeypatch.setattr(main_module.asyncio, "create_task", fake_create_task)

    payload = {
        "event": {
            "type": "message",
            "user": "UINTRO",
            "channel": "CSTART",
            "ts": "111.222",
            "subtype": "message_changed",
        }
    }

    class FakeRequest:
        async def json(self):
            return payload

    response = await main_module.slack_events(FakeRequest())

    assert response.status_code == 200
    assert scheduled == []


@pytest.mark.asyncio
async def test_slack_events_start_here_message_edit_rechecks_intro(monkeypatch):
    handled_events = []
    scheduled_tasks = []
    real_create_task = asyncio.create_task

    async def fake_handle_start_here_intro(event):
        handled_events.append(event)

    def fake_create_task(coro):
        task = real_create_task(coro)
        scheduled_tasks.append(task)
        return task

    monkeypatch.setattr(slack_client_module, "get_channel_id", lambda name: "CSTART")
    monkeypatch.setattr(main_module, "_handle_start_here_intro", fake_handle_start_here_intro)
    monkeypatch.setattr(main_module.asyncio, "create_task", fake_create_task)

    payload = {
        "event": {
            "type": "message",
            "subtype": "message_changed",
            "channel": "CSTART",
            "message": {
                "type": "message",
                "user": "UINTRO",
                "channel": "CSTART",
                "ts": "111.222",
                "text": "Hi, I'm Sam and my startup helps founders test ideas.",
            },
        }
    }

    class FakeRequest:
        async def json(self):
            return payload

    response = await main_module.slack_events(FakeRequest())

    assert response.status_code == 200
    await asyncio.gather(*scheduled_tasks)
    assert handled_events == [payload["event"]]


@pytest.mark.asyncio
async def test_direct_slack_event_handler_leaves_deduplication_to_middleware(monkeypatch):
    handled_events = []
    scheduled_tasks = []
    real_create_task = asyncio.create_task
    main_module._recent_app_mention_events.clear()

    async def fake_handle_mention(event):
        handled_events.append(event)

    def fake_create_task(coro):
        task = real_create_task(coro)
        scheduled_tasks.append(task)
        return task

    monkeypatch.setattr(main_module, "_handle_mention", fake_handle_mention)
    monkeypatch.setattr(main_module.asyncio, "create_task", fake_create_task)

    payload = {
        "team_id": "T123",
        "event": {
            "type": "app_mention",
            "user": "U123",
            "channel": "C123",
            "ts": "111.222",
            "text": "<@UROO> book me in today",
        },
    }

    class FakeRequest:
        async def json(self):
            return payload

    response_1 = await main_module.slack_events(FakeRequest())
    response_2 = await main_module.slack_events(FakeRequest())

    assert response_1.status_code == 200
    assert response_2.status_code == 200
    await asyncio.gather(*scheduled_tasks)
    assert handled_events == [payload["event"], payload["event"]]
    main_module._recent_app_mention_events.clear()


@pytest.mark.asyncio
async def test_slack_events_allows_new_app_mention_timestamp(monkeypatch):
    handled_events = []
    scheduled_tasks = []
    real_create_task = asyncio.create_task
    main_module._recent_app_mention_events.clear()

    async def fake_handle_mention(event):
        handled_events.append(event)

    def fake_create_task(coro):
        task = real_create_task(coro)
        scheduled_tasks.append(task)
        return task

    monkeypatch.setattr(main_module, "_handle_mention", fake_handle_mention)
    monkeypatch.setattr(main_module.asyncio, "create_task", fake_create_task)

    first_event = {
        "type": "app_mention",
        "user": "U123",
        "channel": "C123",
        "ts": "111.222",
        "text": "<@UROO> book me in today",
    }
    second_event = dict(first_event, ts="111.333")

    class FakeRequest:
        def __init__(self, event):
            self._payload = {"team_id": "T123", "event": event}

        async def json(self):
            return self._payload

    response_1 = await main_module.slack_events(FakeRequest(first_event))
    response_2 = await main_module.slack_events(FakeRequest(second_event))

    assert response_1.status_code == 200
    assert response_2.status_code == 200
    await asyncio.gather(*scheduled_tasks)
    assert handled_events == [first_event, second_event]
    main_module._recent_app_mention_events.clear()


def test_app_mention_dedupe_logs_ttl_expiry(capsys):
    main_module._recent_app_mention_events.clear()
    event = {
        "type": "app_mention",
        "user": "U123",
        "channel": "C123",
        "ts": "111.222",
    }
    payload = {"team_id": "T123", "event": event}

    assert main_module._mark_app_mention_event_seen(payload, event, now=1000.0)
    assert main_module._mark_app_mention_event_seen(payload, dict(event, ts="111.333"), now=2000.0)

    captured = capsys.readouterr()
    assert "Slack app_mention dedupe TTL expired count=1" in captured.out
    main_module._recent_app_mention_events.clear()


@pytest.mark.asyncio
async def test_handle_start_here_intro_delegates_to_skill(monkeypatch):
    handled = []

    async def fake_handle(event):
        handled.append(event)
        return {"status": "awarded"}

    monkeypatch.setattr(main_module, "handle_start_here_intro", fake_handle)
    event = {
        "type": "message",
        "user": "UINTRO",
        "channel": "CSTART",
        "ts": "111.222",
        "text": "Hi, I'm Sam and my startup helps founders test ideas.",
    }

    result = await main_module._handle_start_here_intro(event)

    assert result == {"status": "awarded"}
    assert handled == [event]


@pytest.mark.asyncio
async def test_backend_client_create_points_request_uses_canonical_endpoint(monkeypatch):
    recorder = RecordingAsyncClient(json_data={"id": 42})
    monkeypatch.setattr(backend_module.httpx, "AsyncClient", lambda: recorder)

    client = backend_module.MLAIBackendClient(
        base_url="https://backend.test",
        api_key="api-key",
        internal_api_key="internal-key",
    )

    result = await client.create_points_request(
        requester_slack_id="UREQUESTER",
        target_slack_id="<@UTARGET>",
        points=12,
        reason="running the 21st x MLAI event",
        slack_channel_id="C123",
        slack_thread_ts="111.222",
    )

    assert result == {"id": 42}
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["method"] == "POST"
    assert recorder.calls[0]["url"] == "https://backend.test/api/v1/points/requests/"
    assert recorder.calls[0]["json"] == {
        "requester_slack_id": "UREQUESTER",
        "target_slack_id": "UTARGET",
        "points": 12,
        "reason": "running the 21st x MLAI event",
        "slack_channel_id": "C123",
        "slack_thread_ts": "111.222",
    }
    assert recorder.calls[0]["params"] is None
    assert recorder.calls[0]["headers"]["Content-Type"] == "application/json"
    assert recorder.calls[0]["headers"]["X-API-Key"] == "api-key"
    assert recorder.calls[0]["headers"]["X-Request-ID"].startswith("roo-")
    assert recorder.calls[0]["timeout"] == 10.0


@pytest.mark.asyncio
async def test_backend_client_create_points_purchase_uses_canonical_endpoint(monkeypatch):
    recorder = RecordingAsyncClient(
        json_data={
            "id": "purchase-uuid",
            "frontend_checkout_page_url": "https://mlai.au/roo/topup/purchase-uuid",
        }
    )
    monkeypatch.setattr(backend_module.httpx, "AsyncClient", lambda: recorder)

    client = backend_module.MLAIBackendClient(
        base_url="https://backend.test",
        api_key="api-key",
        internal_api_key="internal-key",
    )

    result = await client.create_points_purchase(
        slack_user_id="<@U123>",
        pack_id="topup_10",
        purchase_from={
            "source": "slack",
            "slack_channel_id": "C123",
            "slack_thread_ts": "111.222",
        },
    )

    assert result == {
        "id": "purchase-uuid",
        "frontend_checkout_page_url": "https://mlai.au/roo/topup/purchase-uuid",
    }
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["method"] == "POST"
    assert recorder.calls[0]["url"] == "https://backend.test/api/v1/points/purchases/"
    assert recorder.calls[0]["json"] == {
        "slack_user_id": "U123",
        "pack_id": "topup_10",
        "purchase_from": {
            "source": "slack",
            "slack_channel_id": "C123",
            "slack_thread_ts": "111.222",
        },
    }
    assert recorder.calls[0]["params"] is None
    assert recorder.calls[0]["headers"]["Content-Type"] == "application/json"
    assert recorder.calls[0]["headers"]["X-API-Key"] == "api-key"
    assert recorder.calls[0]["headers"]["X-Request-ID"].startswith("roo-")
    assert recorder.calls[0]["timeout"] == 10.0


@pytest.mark.asyncio
async def test_backend_client_create_checkout_options_uses_canonical_endpoint(
    monkeypatch,
):
    response_payload = {
        "checkout_request_id": "EvTopup123",
        "options": [
            {
                "pack_id": "topup_10",
                "points_amount": 20,
                "amount_cents": 3699,
                "currency": "aud",
                "checkout_session_url": (
                    "https://checkout.stripe.com/c/pay/cs_test_topup_10"
                ),
            }
        ],
        "errors": [],
    }
    recorder = RecordingAsyncClient(json_data=response_payload)
    monkeypatch.setattr(backend_module.httpx, "AsyncClient", lambda: recorder)

    client = backend_module.MLAIBackendClient(
        base_url="https://backend.test",
        api_key="api-key",
        internal_api_key="internal-key",
    )

    result = await client.create_points_checkout_options(
        slack_user_id="<@U123>",
        checkout_request_id="EvTopup123",
        pack_ids=["topup_10"],
        purchase_from={
            "slack_channel_id": "C123",
            "slack_thread_ts": "111.222",
        },
    )

    assert result == response_payload
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["method"] == "POST"
    assert (
        recorder.calls[0]["url"]
        == "https://backend.test/api/v1/points/purchases/checkout-options/"
    )
    assert recorder.calls[0]["json"] == {
        "slack_user_id": "U123",
        "checkout_request_id": "EvTopup123",
        "pack_ids": ["topup_10"],
        "purchase_from": {
            "source": "slack",
            "slack_channel_id": "C123",
            "slack_thread_ts": "111.222",
        },
    }
    assert recorder.calls[0]["timeout"] == 30.0


@pytest.mark.asyncio
async def test_backend_client_attach_points_request_summary_uses_canonical_endpoint(monkeypatch):
    recorder = RecordingAsyncClient(json_data={"ok": True})
    monkeypatch.setattr(backend_module.httpx, "AsyncClient", lambda: recorder)

    client = backend_module.MLAIBackendClient(
        base_url="https://backend.test",
        api_key="api-key",
        internal_api_key="internal-key",
    )

    result = await client.attach_points_request_slack_summary(
        request_id=42,
        slack_channel_id="C123",
        slack_thread_ts="111.222",
        slack_summary_message_ts="222.333",
    )

    assert result == {"ok": True}
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["method"] == "PATCH"
    assert recorder.calls[0]["url"] == "https://backend.test/api/v1/points/requests/42/slack-summary/"
    assert recorder.calls[0]["json"] == {
        "slack_channel_id": "C123",
        "slack_summary_message_ts": "222.333",
        "slack_thread_ts": "111.222",
    }
    assert recorder.calls[0]["params"] is None
    assert recorder.calls[0]["headers"]["Content-Type"] == "application/json"
    assert recorder.calls[0]["headers"]["X-API-Key"] == "internal-key"
    assert recorder.calls[0]["headers"]["X-Request-ID"].startswith("roo-")
    assert recorder.calls[0]["timeout"] == 10.0


@pytest.mark.asyncio
async def test_backend_client_lookup_points_request_by_slack_message_uses_canonical_endpoint(monkeypatch):
    recorder = RecordingAsyncClient(json_data={"id": 42, "status": "pending"})
    monkeypatch.setattr(backend_module.httpx, "AsyncClient", lambda: recorder)

    client = backend_module.MLAIBackendClient(
        base_url="https://backend.test",
        api_key="api-key",
        internal_api_key="internal-key",
    )

    result = await client.get_points_request_by_slack_message(
        slack_channel_id="C123",
        slack_message_ts="222.333",
    )

    assert result == {"id": 42, "status": "pending"}
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["method"] == "GET"
    assert recorder.calls[0]["url"] == "https://backend.test/api/v1/points/requests/by-slack-message/"
    assert recorder.calls[0]["json"] is None
    assert recorder.calls[0]["params"] == {
        "slack_channel_id": "C123",
        "slack_message_ts": "222.333",
    }
    assert recorder.calls[0]["headers"]["Content-Type"] == "application/json"
    assert recorder.calls[0]["headers"]["X-API-Key"] == "internal-key"
    assert recorder.calls[0]["headers"]["X-Request-ID"].startswith("roo-")
    assert recorder.calls[0]["timeout"] == 10.0


@pytest.mark.asyncio
async def test_backend_client_approve_points_request_uses_canonical_endpoint(monkeypatch):
    recorder = RecordingAsyncClient(json_data={"points_awarded": 12, "new_balance": 17})
    monkeypatch.setattr(backend_module.httpx, "AsyncClient", lambda: recorder)

    client = backend_module.MLAIBackendClient(
        base_url="https://backend.test",
        api_key="api-key",
        internal_api_key="internal-key",
    )

    result = await client.approve_points_request(
        request_id=42,
        admin_slack_id="UADMIN",
    )

    assert result == {"points_awarded": 12, "new_balance": 17}
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["method"] == "POST"
    assert recorder.calls[0]["url"] == "https://backend.test/api/v1/points/requests/42/approve/"
    assert recorder.calls[0]["json"] == {"admin_slack_id": "UADMIN"}
    assert recorder.calls[0]["params"] is None
    assert recorder.calls[0]["headers"]["Content-Type"] == "application/json"
    assert recorder.calls[0]["headers"]["X-API-Key"] == "internal-key"
    assert recorder.calls[0]["headers"]["X-Request-ID"].startswith("roo-")
    assert recorder.calls[0]["timeout"] == 15.0


@pytest.mark.asyncio
async def test_backend_client_award_first_channel_post_uses_canonical_endpoint(monkeypatch):
    recorder = RecordingAsyncClient(json_data={"awarded": True, "new_balance": 4, "points_awarded": 4})
    monkeypatch.setattr(backend_module.httpx, "AsyncClient", lambda: recorder)

    client = backend_module.MLAIBackendClient(
        base_url="https://backend.test",
        api_key="api-key",
        internal_api_key="internal-key",
    )

    result = await client.award_first_channel_post(
        slack_user_id="<@UINTRO>",
        channel_id="CSTART",
    )

    assert result == {"awarded": True, "new_balance": 4, "points_awarded": 4}
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["method"] == "POST"
    assert recorder.calls[0]["url"] == (
        "https://backend.test/api/v1/points/activity/first-post-award/"
    )
    assert recorder.calls[0]["json"] == {
        "slack_user_id": "UINTRO",
        "channel_id": "CSTART",
    }
    assert recorder.calls[0]["params"] is None
    assert recorder.calls[0]["headers"]["Content-Type"] == "application/json"
    assert recorder.calls[0]["headers"]["X-API-Key"] == "internal-key"
    assert recorder.calls[0]["headers"]["X-Request-ID"].startswith("roo-")
    assert recorder.calls[0]["timeout"] == 15.0


@pytest.mark.asyncio
async def test_backend_client_system_award_points_uses_system_endpoint(monkeypatch):
    recorder = RecordingAsyncClient(json_data={"points_awarded": 12, "new_balance": 17})
    monkeypatch.setattr(backend_module.httpx, "AsyncClient", lambda: recorder)

    client = backend_module.MLAIBackendClient(
        base_url="https://backend.test",
        api_key="api-key",
        internal_api_key="internal-key",
    )

    result = await client.system_award_points(
        admin_slack_id="UROOBOT",
        target_slack_id="<@UTARGET>",
        points=12,
        reason="System award",
        idempotency_key="link_love:CBOOST:111.000:UTARGET",
    )

    assert result == {"points_awarded": 12, "new_balance": 17}
    assert len(recorder.calls) == 1
    assert recorder.calls[0]["method"] == "POST"
    assert recorder.calls[0]["url"] == "https://backend.test/api/v1/points/system/award/"
    assert recorder.calls[0]["json"] == {
        "created_by_slack_id": "UROOBOT",
        "target_slack_id": "UTARGET",
        "points": 12,
        "reason": "System award",
        "idempotency_key": "link_love:CBOOST:111.000:UTARGET",
    }
    assert recorder.calls[0]["params"] is None
    assert recorder.calls[0]["headers"]["Content-Type"] == "application/json"
    assert recorder.calls[0]["headers"]["X-API-Key"] == "internal-key"
    assert recorder.calls[0]["timeout"] == 15.0


@pytest.mark.asyncio
async def test_execute_mlai_points_returns_backend_unavailable_message(monkeypatch):
    executor = SkillExecutor()
    skill = SimpleNamespace(name="mlai-points")

    async def fake_handle_points_action(**kwargs):
        raise backend_module.MLAIBackendUnavailableError("backend unavailable")

    monkeypatch.setattr(
        executor.owner_of('_handle_points_action'),
        "_handle_points_action",
        fake_handle_points_action,
    )
    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            ROO_API_KEY="roo-api-key",
            INTERNAL_API_KEY="internal-key",
        ))

    result = await executor._execute_mlai_points(
        skill=skill,
        text="book coworking today",
        params={"action": "book_coworking", "date": "today"},
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
    )

    assert "couldn't confirm whether your coworking booking went through" in result.lower()


@pytest.mark.asyncio
async def test_book_coworking_still_succeeds_when_balance_refresh_times_out(tmp_path):
    monkeypatch = pytest.MonkeyPatch()
    store = coworking_intent_store(tmp_path / "intents.db")

    class FakeCoworkingClient:
        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            return complete_coworking_booking_result(
                booking_date,
                cost=4,
                discount_applied=True,
            )

        async def get_my_bookings(self, slack_user_id, *, booking_id=None):
            return [{"id": booking_id, "status": "booked"}]

        async def get_balance(self, slack_user_id):
            raise backend_module.MLAIBackendUnavailableError("backend unavailable")

    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: __import__("datetime").date(2026, 4, 9))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: {"ok": True})

    try:
        result = await executor._handle_points_action(
            client=FakeCoworkingClient(),
            action="book_coworking",
            params={"date": "2026-04-09"},
            text="book coworking today",
            user_id="U123",
            channel_id="C123",
            thread_ts="111.222",
            skill=SimpleNamespace(name="mlai-points"),
        )
    finally:
        monkeypatch.undo()

    assert "Booked you in for **2026-04-09**" in result["message"]
    assert "Balance remaining" not in result["message"]


@pytest.mark.asyncio
async def test_book_coworking_defaults_missing_date_to_today(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")

    class FakeCoworkingClient:
        def __init__(self):
            self.book_args = None
            self.balance_args = None

        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            self.book_args = (slack_user_id, booking_date, slack_channel_id)
            return complete_coworking_booking_result(booking_date, cost=1)

        async def get_my_bookings(self, slack_user_id, *, booking_id=None):
            return [{"id": booking_id, "status": "booked"}]

        async def get_balance(self, slack_user_id):
            self.balance_args = slack_user_id
            return {"balance": 9}

    client = FakeCoworkingClient()
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: {"ok": True})

    result = await executor._handle_points_action(
        client=client,
        action="book_coworking",
        params={},
        text="book me in",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    intent = store.get_by_key("coworking:U123:2026-05-04")
    assert "Booked you in for **2026-05-04**" in result["message"]
    assert client.book_args == ("U123", "2026-05-04", "C123")
    assert client.balance_args == "U123"
    assert intent["requested_by_slack_id"] == "U123"


class FakeAdminCheckinCoworkingClient:
    def __init__(
        self,
        *,
        role="admin",
        book_exception=None,
        balance=14,
    ):
        self.role = role
        self.book_exception = book_exception
        self.balance = balance
        self.admin_checks = []
        self.book_args = None
        self.balance_args = None

    async def get_admin_details(self, slack_user_id, *, coworking_checkin):
        assert coworking_checkin
        self.admin_checks.append(slack_user_id)
        if not self.role:
            return None
        return {"slack_user_id": slack_user_id, "role": self.role}

    async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None, admin_slack_user_id=None):
        self.book_args = (slack_user_id, booking_date, slack_channel_id)
        if self.book_exception:
            raise self.book_exception
        return complete_coworking_booking_result(booking_date, cost=1)

    async def get_my_bookings(self, slack_user_id, *, booking_id=None):
        return [{"id": booking_id, "status": "booked"}]

    async def get_balance(self, slack_user_id):
        self.balance_args = slack_user_id
        return {"balance": self.balance}


@pytest.mark.asyncio
async def test_coworking_follows_role_changes_without_restarting_roo(monkeypatch):
    from unittest.mock import AsyncMock

    client = backend_module.MLAIBackendClient(base_url="https://backend.test", api_key="test")
    executor = SkillExecutor()
    booking = AsyncMock(return_value="Booked")
    monkeypatch.setattr(executor.owner_of("_book_coworking_with_intent"), "_book_coworking_with_intent", booking)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")
    lookup = AsyncMock()
    monkeypatch.setattr(client, "_request", lookup)
    for index, role in enumerate((None, "committee", None, "admin", "partner", "committee"), 1):
        allowed = role in {"committee", "admin"}
        client._admin_cache["UACTOR"] = not allowed  # Deliberately stale for every transition.
        lookup.return_value = httpx.Response(200 if role else 404, json={
            "slack_user_id": "UACTOR", "role": role, "is_active": True,
        })
        booking.reset_mock()
        result = await executor._handle_points_action(
            client=client, action="admin_checkin_coworking", params={},
            text="check in <@UTARGET>", user_id="UACTOR",
            channel_id="CROOM", thread_ts="1.2", skill=None,
        )
        assert lookup.await_count == index
        assert lookup.await_args.args == ("GET", "/api/v1/points/admins/UACTOR/")
        assert lookup.await_args.kwargs["params"] == {"purpose": "coworking_checkin"}
        assert (result == "Booked") is allowed
        assert booking.await_count == int(allowed)


@pytest.mark.asyncio
async def test_admin_checkin_books_target_for_today(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")
    client = FakeAdminCheckinCoworkingClient(balance=13)
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")
    direct_messages = []
    patch_skill_dependency(monkeypatch, 'send_dm', lambda user_id, text, **kwargs: direct_messages.append((user_id, text)) or {"ok": True})

    result = await executor._handle_points_action(
        client=client,
        action="admin_checkin_coworking",
        params={},
        text="check <@UTARGET> in today",
        user_id="UADMIN",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    intent = store.get_by_key("coworking:UTARGET:2026-05-04")
    assert "Checked <@UTARGET> in for **2026-05-04**" in result["message"]
    assert "balance" not in result["message"].lower()
    assert direct_messages[0][0] == "UTARGET"
    assert "Balance remaining: 13 points" in direct_messages[0][1]
    assert client.book_args == ("UTARGET", "2026-05-04", "C123")
    assert client.balance_args == "UTARGET"
    assert intent["requested_by_slack_id"] == "UADMIN"


@pytest.mark.asyncio
async def test_coworking_admin_checkin_book_mention_phrase_books_target_for_today(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")
    client = FakeAdminCheckinCoworkingClient(balance=13)
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: {"ok": True})

    action = executor._resolve_routed_points_action(
        {"action": "book_coworking", "target_users": ["<@UTARGET>"]},
        "also book <@UTARGET> in today",
    )
    result = await executor._handle_points_action(
        client=client,
        action=action,
        params={"action": "book_coworking", "target_users": ["<@UTARGET>"]},
        text="also book <@UTARGET> in today",
        user_id="UADMIN",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    intent = store.get_by_key("coworking:UTARGET:2026-05-04")
    assert action == "admin_checkin_coworking"
    assert "Checked <@UTARGET> in for **2026-05-04**" in result["message"]
    assert "balance" not in result["message"].lower()
    assert client.book_args == ("UTARGET", "2026-05-04", "C123")
    assert client.balance_args == "UTARGET"
    assert intent["requested_by_slack_id"] == "UADMIN"


@pytest.mark.asyncio
async def test_coworking_admin_checkin_honors_explicit_date(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")
    client = FakeAdminCheckinCoworkingClient()
    executor = SkillExecutor()
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: {"ok": True})

    result = await executor._handle_points_action(
        client=client,
        action="admin_checkin_coworking",
        params={"date": "2026-06-01"},
        text="check <@UTARGET> in 2026-06-01",
        user_id="UADMIN",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "Checked <@UTARGET> in for **2026-06-01**" in result["message"]
    assert "balance" not in result["message"].lower()
    assert client.book_args == ("UTARGET", "2026-06-01", "C123")


@pytest.mark.asyncio
async def test_admin_checkin_denies_partner_without_booking(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")
    client = FakeAdminCheckinCoworkingClient(role="partner")
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")

    result = await executor._handle_points_action(
        client=client,
        action="admin_checkin_coworking",
        params={},
        text="book <@UTARGET> in today",
        user_id="UPARTNER",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "partner admins can only generate coworking reports" in result
    assert client.book_args is None
    assert store.counts_by_status() == {}


@pytest.mark.asyncio
async def test_admin_checkin_requires_at_least_one_target(monkeypatch):
    executor = SkillExecutor()
    client = FakeAdminCheckinCoworkingClient()
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")

    missing_result = await executor._handle_points_action(
        client=client,
        action="admin_checkin_coworking",
        params={},
        text="check in today",
        user_id="UADMIN",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )
    assert "Who should I check in?" in missing_result
    assert "Mention one or more users" in missing_result
    assert client.book_args is None


@pytest.mark.asyncio
async def test_book_coworking_with_target_mention_uses_admin_checkin(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")
    client = FakeAdminCheckinCoworkingClient()
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: {"ok": True})
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")

    result = await executor._handle_points_action(
        client=client,
        action="book_coworking",
        params={"action": "book_coworking", "target_users": ["<@UTARGET>"]},
        text="book <@UTARGET> in today",
        user_id="UADMIN",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "Checked <@UTARGET> in" in result["message"]
    assert client.book_args[0] == "UTARGET"
    assert store.get_by_key("coworking:UTARGET:2026-05-04")["status"] == "confirmed"


@pytest.mark.asyncio
async def test_coworking_admin_checkin_insufficient_balance_message_names_target(tmp_path, monkeypatch):
    request = httpx.Request("POST", "https://backend.test/api/v1/points/coworking/book/")
    response = httpx.Response(
        400,
        request=request,
        json={"detail": "Insufficient balance: need 1 point"},
    )
    store = coworking_intent_store(tmp_path / "intents.db")
    client = FakeAdminCheckinCoworkingClient(
        book_exception=httpx.HTTPStatusError("bad request", request=request, response=response),
        balance=0,
    )
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")

    result = await executor._handle_points_action(
        client=client,
        action="admin_checkin_coworking",
        params={},
        text="check <@UTARGET> in today",
        user_id="UADMIN",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    intent = store.get_by_key("coworking:UTARGET:2026-05-04")
    assert "I couldn't check <@UTARGET> in" in result
    assert "Not enough Roo Points" in result
    assert "need 1 point" not in result
    assert "UADMIN" not in result
    assert client.balance_args is None
    assert intent["status"] == "blocked"


def make_coworking_report(start_date: str, end_date: str, counts: list[int], unique_users: int = 2) -> dict:
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    range_days = (end - start).days + 1
    daily = []
    for offset in range(range_days):
        daily_date = start + timedelta(days=offset)
        daily.append({
            "date": daily_date.isoformat(),
            "booked_users": counts[offset] if offset < len(counts) else 0,
        })

    total = sum(row["booked_users"] for row in daily)
    active_days = sum(1 for row in daily if row["booked_users"] > 0)
    max_count = max((row["booked_users"] for row in daily), default=0)
    busiest_days = [
        {"date": row["date"], "booked_users": row["booked_users"]}
        for row in daily
        if max_count > 0 and row["booked_users"] == max_count
    ]
    weekly = [{
        "week_start": start_date,
        "booked_user_days": total,
        "active_days": active_days,
    }]
    monthly = [{
        "month": start_date[:7],
        "booked_user_days": total,
        "active_days": active_days,
    }]
    return {
        "range": {
            "start_date": start_date,
            "end_date": end_date,
            "source": "active_coworking_bookings",
        },
        "totals": {
            "booked_user_days": total,
            "unique_users": unique_users,
            "active_days": active_days,
            "range_days": range_days,
            "average_per_day": round(total / range_days, 2),
            "busiest_days": busiest_days,
        },
        "monthly": monthly,
        "weekly": weekly,
        "daily": daily,
    }


class FakeCoworkingReportClient:
    def __init__(self, admin_slack_ids=None, admin_roles=None, reports_by_range=None):
        self.calls = []
        self.admin_checks = []
        self.reports_by_range = reports_by_range or {}
        self.admin_roles = {
            slack_id: "admin"
            for slack_id in (admin_slack_ids or [skill_points_super_admin_slack_id])
        }
        self.admin_roles.update(admin_roles or {})

    async def get_admin_details(self, slack_user_id):
        self.admin_checks.append(slack_user_id)
        role = self.admin_roles.get(slack_user_id)
        if not role:
            return None
        return {"slack_user_id": slack_user_id, "role": role}

    async def get_coworking_report(self, slack_user_id, start_date, end_date):
        self.calls.append((slack_user_id, start_date, end_date))
        return self.reports_by_range.get(
            (start_date, end_date),
            make_coworking_report(start_date, end_date, [2, 1], unique_users=2),
        )


@pytest.fixture(autouse=True)
def coworking_chart_uploads(monkeypatch, request):
    """Keep existing report tests offline; real PNG rendering has its own tests."""
    uploads = []
    patch_skill_dependency(monkeypatch, 'render_coworking_chart', lambda *args, **kwargs: b"test-png")
    patch_skill_dependency(monkeypatch, 'upload_file', lambda **kwargs: uploads.append(kwargs) or {"ok": True})
    if request.node.name.startswith("test_coworking_"):
        monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 9, 16))

        async def offline_chat(*args, **kwargs):
            raise RuntimeError("LLM disabled in report tests")

        patch_skill_dependency(monkeypatch, 'get_router_client', lambda: SimpleNamespace(chat=offline_chat))
    return uploads


async def run_chart_report(**overrides):
    kwargs = {
        "client": FakeCoworkingReportClient(),
        "action": "coworking_report",
        "params": {},
        "text": "show a daily coworking chart for the last 3 months",
        "user_id": skill_points_super_admin_slack_id,
        "channel_id": "C123",
        "thread_ts": "111.222",
        "skill": SimpleNamespace(name="mlai-points"),
    }
    kwargs.update(overrides)
    return await SkillExecutor()._handle_points_action(**kwargs)


def shared_report_settings(monkeypatch, **overrides):
    settings = {
        "ROO_SURFACE": "public", "ROUTER_MODEL": "test-model",
        "COWORKING_REPORT_SLACK_TEAM_ID": "TSHARED",
        "COWORKING_REPORT_SLACK_CHANNEL_ID": "CSHARED",
    }
    settings.update(overrides)
    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(**settings))


@pytest.mark.asyncio
@pytest.mark.parametrize("include_chart", [False, True])
async def test_coworking_report_ordinary_member_in_shared_chat(monkeypatch, coworking_chart_uploads, include_chart):
    from roo.backend_identity import BackendActorContext, use_backend_actor_context

    shared_report_settings(monkeypatch)
    client = FakeCoworkingReportClient()
    with use_backend_actor_context(BackendActorContext("TSHARED", "USTAFF", "CSHARED", "111.222", "event-report")):
        result = await run_chart_report(
            client=client, user_id="USTAFF", channel_id="CSHARED",
            text="coworking report last 3 months", params={"include_chart": include_chart},
        )
    assert "Source: Active coworking bookings" in result
    assert client.calls == [("USTAFF", "2026-06-17", "2026-09-16")]
    assert bool(coworking_chart_uploads) is include_chart
    if include_chart:
        assert coworking_chart_uploads[0]["channel"] == "CSHARED"


@pytest.mark.asyncio
async def test_coworking_report_shared_chat_comparison_fetches_both_periods(monkeypatch):
    from roo.backend_identity import BackendActorContext, use_backend_actor_context

    shared_report_settings(monkeypatch)
    client = FakeCoworkingReportClient()
    with use_backend_actor_context(BackendActorContext("TSHARED", "USTAFF", "CSHARED", "111.222", "event-report")):
        result = await run_chart_report(
            client=client, user_id="USTAFF", channel_id="CSHARED",
            text="coworking report from 2026-01-08 to 2026-01-14 compared with the previous period",
            params={"start_date": "2026-01-08", "end_date": "2026-01-14"},
        )
    assert "Source: Active coworking bookings" in result
    assert client.calls == [("USTAFF", "2026-01-08", "2026-01-14"), ("USTAFF", "2026-01-01", "2026-01-07")]


@pytest.mark.asyncio
@pytest.mark.parametrize("team,actor,channel,event,reply_channel", [
    ("TOTHER", "USTAFF", "CSHARED", "event-report", "CSHARED"),
    ("TSHARED", "UOTHER", "CSHARED", "event-report", "CSHARED"),
    ("TSHARED", "USTAFF", "COTHER", "event-report", "COTHER"),
    ("TSHARED", "USTAFF", "DSHARED", "event-report", "DSHARED"),
    ("TSHARED", "USTAFF", "CSHARED", "", "CSHARED"),
    ("TSHARED", "USTAFF", "CSHARED", "event-report", "COTHER"),
])
async def test_coworking_report_shared_chat_rejects_mismatched_context(monkeypatch, team, actor, channel, event, reply_channel):
    from roo.backend_identity import BackendActorContext, use_backend_actor_context

    shared_report_settings(monkeypatch)
    client = FakeCoworkingReportClient()
    with use_backend_actor_context(BackendActorContext(team, actor, channel, "111.222", event)):
        result = await run_chart_report(client=client, user_id="USTAFF", channel_id=reply_channel)
    assert "need to be a Points Admin" in result
    assert client.calls == []


@pytest.mark.asyncio
async def test_coworking_report_params_cannot_invent_shared_chat_context(monkeypatch):
    shared_report_settings(monkeypatch)
    client = FakeCoworkingReportClient()
    result = await run_chart_report(
        client=client, user_id="USTAFF", channel_id="CSHARED",
        params={"slack_team_id": "TSHARED", "slack_channel_id": "CSHARED", "event_id": "pretend-event"},
    )
    assert "need to be a Points Admin" in result
    assert client.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("settings", [
    {"COWORKING_REPORT_SLACK_TEAM_ID": ""},
    {"COWORKING_REPORT_SLACK_TEAM_ID": "TSHARED,TOTHER"},
    {"COWORKING_REPORT_SLACK_CHANNEL_ID": ""},
    {"COWORKING_REPORT_SLACK_CHANNEL_ID": "CSHARED,COTHER"},
    {"ROO_SURFACE": "admin"},
])
async def test_coworking_report_shared_chat_disabled_without_public_configuration(monkeypatch, settings):
    from roo.backend_identity import BackendActorContext, use_backend_actor_context

    shared_report_settings(monkeypatch, **settings)
    client = FakeCoworkingReportClient()
    with use_backend_actor_context(BackendActorContext("TSHARED", "USTAFF", "CSHARED", "111.222", "event-report")):
        result = await run_chart_report(client=client, user_id="USTAFF", channel_id="CSHARED")
    assert "need to be a Points Admin" in result
    assert client.calls == []


@pytest.mark.asyncio
async def test_coworking_report_shared_chat_does_not_grant_task_management(monkeypatch):
    from roo.backend_identity import BackendActorContext, use_backend_actor_context

    shared_report_settings(monkeypatch)
    client = FakeCoworkingReportClient()
    with use_backend_actor_context(BackendActorContext("TSHARED", "USTAFF", "CSHARED", "111.222", "event-report")):
        result = await SkillExecutor()._handle_points_action(
            client=client, action="create_task", params={"title": "Test task", "points": 5},
            text="create task", user_id="USTAFF", channel_id="CSHARED", thread_ts="111.222",
            skill=SimpleNamespace(name="mlai-points"),
        )
    assert "need to be a full Points Admin to create tasks" in result
    assert client.calls == []


@pytest.mark.asyncio
async def test_coworking_daily_chart_uses_report_dates_and_same_thread(monkeypatch, coworking_chart_uploads):
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 9, 16))
    rendered = []
    patch_skill_dependency(monkeypatch, 'render_coworking_chart', lambda report, **kwargs: rendered.append(report) or b"png")
    result = await run_chart_report()
    assert len(rendered[0]["daily"]) == 92
    assert coworking_chart_uploads == [{
        "channel": "C123", "content": b"png",
        "filename": "coworking-usage-2026-06-17-to-2026-09-16.png",
        "title": "Coworking usage · 2026-06-17 to 2026-09-16", "thread_ts": "111.222",
    }]
    assert "chart attached" in result
    assert "not door check-ins" in result
    assert "*Daily*" not in result
    assert "*Weekly*" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"params": {"include_chart": False}},
    {"text": "coworking report last 3 months text only"},
    {"text": "coworking report last 3 months without charts"},
    {"text": "coworking report last 3 months text only", "params": {"include_chart": True}},
    {"channel_id": None},
])
async def test_coworking_text_only_or_no_slack_context_skips_upload(overrides, coworking_chart_uploads):
    result = await run_chart_report(**overrides)
    assert "*Coworking usage*" in result
    assert "chart attached" not in result
    assert coworking_chart_uploads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("months", [3, 6, 12])
async def test_coworking_ordinary_reports_do_not_attach_charts(months, coworking_chart_uploads):
    result = await run_chart_report(text=f"coworking report last {months} months")
    assert "*Coworking usage*" in result
    assert "chart attached" not in result
    assert coworking_chart_uploads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("months,start,days", [
    (3, "2026-06-17", 92), (6, "2026-03-17", 184), (12, "2025-09-17", 365),
])
async def test_coworking_requested_chart_fetches_only_selected_lookback(monkeypatch, coworking_chart_uploads, months, start, days):
    from roo.coworking_charts import render_coworking_chart

    client = FakeCoworkingReportClient()
    rendered = []

    def render(report, **kwargs):
        rendered.append(report)
        return render_coworking_chart(report, **kwargs)

    patch_skill_dependency(monkeypatch, 'render_coworking_chart', render)
    result = await run_chart_report(client=client, text=f"show daily coworking bookings as a chart for the last {months} months")
    assert client.calls == [(skill_points_super_admin_slack_id, start, "2026-09-16")]
    assert len(rendered[0]["daily"]) == days
    assert len(coworking_chart_uploads) == 1
    assert coworking_chart_uploads[0]["filename"] == f"coworking-usage-{start}-to-2026-09-16.png"
    assert coworking_chart_uploads[0]["content"].startswith(b"\x89PNG\r\n\x1a\n")
    assert "chart attached" in result


@pytest.mark.asyncio
async def test_coworking_chart_can_be_requested_by_parameter(coworking_chart_uploads):
    result = await run_chart_report(text="coworking report last 6 months", params={"include_chart": True})
    assert "chart attached" in result
    assert len(coworking_chart_uploads) == 1


@pytest.mark.asyncio
async def test_coworking_report_renders_real_png_before_upload(monkeypatch, coworking_chart_uploads):
    from roo.coworking_charts import render_coworking_chart

    patch_skill_dependency(monkeypatch, 'render_coworking_chart', render_coworking_chart)
    result = await run_chart_report()
    assert "chart attached" in result
    assert coworking_chart_uploads[0]["content"].startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.asyncio
async def test_coworking_comparison_attaches_only_primary_range(coworking_chart_uploads):
    result = await run_chart_report(text="compare coworking last week with the week prior with a chart")
    assert "*Comparison*" in result
    assert len(coworking_chart_uploads) == 1
    assert coworking_chart_uploads[0]["filename"] == "coworking-usage-2026-09-06-to-2026-09-12.png"


@pytest.mark.asyncio
async def test_coworking_chart_permission_denial_never_renders_or_uploads(monkeypatch, coworking_chart_uploads):
    def forbidden(*args, **kwargs):
        pytest.fail("Must not render an unauthorized report")
    patch_skill_dependency(monkeypatch, 'render_coworking_chart', forbidden)
    result = await run_chart_report(user_id="UNOTADMIN")
    assert "need to be a Points Admin" in result
    assert coworking_chart_uploads == []


@pytest.mark.asyncio
async def test_coworking_chart_render_failure_keeps_text(monkeypatch, coworking_chart_uploads):
    def fail_render(*args, **kwargs):
        raise RuntimeError("render failed")
    patch_skill_dependency(monkeypatch, 'render_coworking_chart', fail_render)
    result = await run_chart_report()
    assert "Booked user-days: 3" in result
    assert "couldn't render" in result
    assert "chart attached" not in result
    assert coworking_chart_uploads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("error,as_exception", [("missing_scope", True), ("missing_scope", False), ("channel_not_found", False), ("timeout", True)])
async def test_coworking_chart_upload_failure_keeps_text(monkeypatch, error, as_exception):
    from slack_sdk.errors import SlackApiError

    def fail_upload(**kwargs):
        if as_exception:
            raise SlackApiError("Upload failed", response={"ok": False, "error": error})
        return {"ok": False, "error": error}
    patch_skill_dependency(monkeypatch, 'upload_file', fail_upload)
    result = await run_chart_report()
    assert "Booked user-days: 3" in result
    assert "couldn't attach" in result
    assert "chart attached" not in result
    if error == "missing_scope":
        assert "files:write" in result


@pytest.mark.asyncio
async def test_coworking_chart_transport_failure_keeps_text(monkeypatch):
    def fail_upload(**kwargs):
        raise TimeoutError("Slack unreachable")
    patch_skill_dependency(monkeypatch, 'upload_file', fail_upload)
    result = await run_chart_report()
    assert "Booked user-days: 3" in result
    assert "couldn't attach" in result
    assert "chart attached" not in result


def test_daily_chart_only_expands_raw_table_when_explicitly_requested():
    executor = SkillExecutor()
    assert not executor._coworking_report_flags("daily coworking chart")["raw_requested"]
    assert executor._coworking_report_flags("daily coworking chart with raw table")["raw_requested"]
    assert executor._coworking_report_flags("daily coworking breakdown")["raw_requested"]


@pytest.mark.asyncio
async def test_coworking_report_exact_range_formats_slack_report():
    client = FakeCoworkingReportClient()
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={},
        text="coworking report from 2026-01-01 to 2026-01-31",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert client.calls == [
        (skill_points_super_admin_slack_id, "2026-01-01", "2026-01-31")
    ]
    assert "*Coworking usage*" in result
    assert "Source: Active coworking bookings (not door check-ins)" in result
    assert "Booked user-days: 3" in result
    assert "Unique users: 2" in result
    assert "*Monthly*" in result
    assert "*Weekly*" in result
    assert "*Daily*" not in result
    assert "2026-01" in result
    assert "2026-01-01" in result
    assert "```" in result


@pytest.mark.asyncio
async def test_coworking_report_allows_points_admin():
    client = FakeCoworkingReportClient(admin_slack_ids=["UPOINTSADMIN"])
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={"start_date": "2026-01-01", "end_date": "2026-01-31"},
        text="coworking report 2026-01-01 2026-01-31",
        user_id="UPOINTSADMIN",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert client.admin_checks == ["UPOINTSADMIN"]
    assert client.calls == [("UPOINTSADMIN", "2026-01-01", "2026-01-31")]
    assert "Source: Active coworking bookings" in result


@pytest.mark.asyncio
async def test_coworking_report_allows_partner_admin():
    client = FakeCoworkingReportClient(admin_roles={"UPARTNER": "partner"})
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={"start_date": "2026-01-01", "end_date": "2026-01-31"},
        text="coworking report 2026-01-01 2026-01-31",
        user_id="UPARTNER",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert client.admin_checks == ["UPARTNER"]
    assert client.calls == [("UPARTNER", "2026-01-01", "2026-01-31")]
    assert "Source: Active coworking bookings" in result


@pytest.mark.asyncio
async def test_coworking_report_denies_non_points_admin_without_report_call():
    client = FakeCoworkingReportClient()
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={"start_date": "2026-01-01", "end_date": "2026-01-31"},
        text="coworking report 2026-01-01 2026-01-31",
        user_id="UOTHER",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "need to be a Points Admin to generate coworking reports" in result
    assert client.admin_checks == ["UOTHER"]
    assert client.calls == []


@pytest.mark.asyncio
async def test_coworking_report_last_three_months_uses_current_date(monkeypatch):
    client = FakeCoworkingReportClient()
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 4, 28))

    await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={},
        text="coworking report last 3 months",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert client.calls == [
        (skill_points_super_admin_slack_id, "2026-01-29", "2026-04-28")
    ]


@pytest.mark.asyncio
async def test_coworking_report_this_week_uses_monday_through_today(monkeypatch):
    client = FakeCoworkingReportClient()
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 4, 28))

    await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={},
        text="how many people used the coworking space this week",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert client.calls == [
        (skill_points_super_admin_slack_id, "2026-04-27", "2026-04-28")
    ]


@pytest.mark.asyncio
async def test_coworking_report_last_week_uses_previous_sunday_through_saturday(monkeypatch):
    client = FakeCoworkingReportClient()
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 4, 28))

    await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={},
        text="give me a report for how many people used the coworking space last week",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert client.calls == [
        (skill_points_super_admin_slack_id, "2026-04-19", "2026-04-25")
    ]


@pytest.mark.asyncio
async def test_coworking_report_last_week_compares_week_prior(monkeypatch):
    async def fail_chat(*args, **kwargs):
        raise RuntimeError("no llm in deterministic comparison test")

    patch_skill_dependency(monkeypatch, 'get_router_client', lambda: SimpleNamespace(chat=fail_chat))
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    client = FakeCoworkingReportClient(
        reports_by_range={
            ("2026-04-26", "2026-05-02"): make_coworking_report(
                "2026-04-26",
                "2026-05-02",
                [0, 1, 4, 6, 7, 8, 2],
                unique_users=19,
            ),
            ("2026-04-19", "2026-04-25"): make_coworking_report(
                "2026-04-19",
                "2026-04-25",
                [0, 0, 3, 4, 5, 4, 3],
                unique_users=14,
            ),
        }
    )
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={},
        text="how many people used the coworking space last week and how does that compare to the week prior?",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert client.calls == [
        (skill_points_super_admin_slack_id, "2026-04-26", "2026-05-02"),
        (skill_points_super_admin_slack_id, "2026-04-19", "2026-04-25"),
    ]
    assert "Last week had 28 booked user-days" in result
    assert "up 9 (+47.4%)" in result
    assert "Week prior: 2026-04-19 to 2026-04-25" in result


@pytest.mark.asyncio
async def test_coworking_report_previous_period_uses_same_length_range(monkeypatch):
    async def fail_chat(*args, **kwargs):
        raise RuntimeError("no llm in deterministic comparison test")

    patch_skill_dependency(monkeypatch, 'get_router_client', lambda: SimpleNamespace(chat=fail_chat))
    client = FakeCoworkingReportClient(
        reports_by_range={
            ("2026-01-08", "2026-01-14"): make_coworking_report(
                "2026-01-08",
                "2026-01-14",
                [2, 2, 2, 2, 2, 2, 2],
            ),
            ("2026-01-01", "2026-01-07"): make_coworking_report(
                "2026-01-01",
                "2026-01-07",
                [1, 1, 1, 1, 1, 1, 1],
            ),
        }
    )
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={},
        text="coworking report from 2026-01-08 to 2026-01-14 compared with the previous period",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert client.calls == [
        (skill_points_super_admin_slack_id, "2026-01-08", "2026-01-14"),
        (skill_points_super_admin_slack_id, "2026-01-01", "2026-01-07"),
    ]
    assert "up 7 (+100.0%)" in result


@pytest.mark.asyncio
async def test_coworking_report_busiest_day_last_month(monkeypatch):
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    counts = [0] * 30
    counts[14] = 8
    client = FakeCoworkingReportClient(
        reports_by_range={
            ("2026-04-01", "2026-04-30"): make_coworking_report(
                "2026-04-01",
                "2026-04-30",
                counts,
            ),
        }
    )
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={},
        text="which day was busiest for coworking last month?",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert client.calls == [
        (skill_points_super_admin_slack_id, "2026-04-01", "2026-04-30")
    ]
    assert "Last month's busiest day was 2026-04-15 (8)" in result


@pytest.mark.asyncio
async def test_coworking_report_trends_and_recommendations_use_router_client(monkeypatch):
    captured = {}

    async def fake_chat(messages, **kwargs):
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return SimpleNamespace(
            content=(
                "🏢 *Coworking usage*\n"
                "Range: 2026-01-29 to 2026-04-28\n"
                "Source: Active coworking bookings (not door check-ins)\n\n"
                "*Interpretation*\n"
                "Usage is concentrated mid-week."
            )
        )

    patch_skill_dependency(monkeypatch, 'get_router_client', lambda: SimpleNamespace(chat=fake_chat))
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 4, 28))
    client = FakeCoworkingReportClient(
        reports_by_range={
            ("2026-01-29", "2026-04-28"): make_coworking_report(
                "2026-01-29",
                "2026-04-28",
                [1] * 90,
            ),
        }
    )
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={},
        text="coworking report last 3 months with any trends or recommendations",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert captured["kwargs"]["reasoning_effort"] == "low"
    assert "active coworking bookings" in captured["messages"][1]["content"]
    assert "*Interpretation*" in result
    assert "Usage is concentrated mid-week." in result


@pytest.mark.asyncio
async def test_coworking_report_gpt_failure_falls_back_to_deterministic_summary(monkeypatch):
    async def fail_chat(*args, **kwargs):
        raise RuntimeError("gpt unavailable")

    patch_skill_dependency(monkeypatch, 'get_router_client', lambda: SimpleNamespace(chat=fail_chat))
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 4, 28))
    client = FakeCoworkingReportClient(
        reports_by_range={
            ("2026-01-29", "2026-04-28"): make_coworking_report(
                "2026-01-29",
                "2026-04-28",
                [1] * 90,
            ),
        }
    )
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=client,
        action="coworking_report",
        params={},
        text="coworking report last 3 months with any trends",
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "*Coworking usage*" in result
    assert "Booked user-days: 90" in result
    assert "*Interpretation*" in result


def test_extract_http_error_detail_suppresses_html_500_body():
    executor = SkillExecutor()
    request = httpx.Request("GET", "https://backend.test/api/v1/points/coworking/report/")
    response = httpx.Response(
        500,
        request=request,
        text="<!doctype html><html><body><h1>Server Error (500)</h1></body></html>",
    )
    exc = httpx.HTTPStatusError("server error", request=request, response=response)

    detail = executor._extract_http_error_detail(exc)

    assert "<!doctype html>" not in detail
    assert "temporarily unavailable" in detail


@pytest.mark.asyncio
async def test_execute_mlai_points_html_500_uses_backend_unavailable_message(monkeypatch):
    executor = SkillExecutor()
    skill = SimpleNamespace(name="mlai-points")

    async def fake_handle_points_action(**kwargs):
        request = httpx.Request(
            "GET",
            "https://backend.test/api/v1/points/coworking/report/",
        )
        response = httpx.Response(
            500,
            request=request,
            text="<!doctype html><html><body><h1>Server Error (500)</h1></body></html>",
        )
        raise httpx.HTTPStatusError("server error", request=request, response=response)

    monkeypatch.setattr(executor.owner_of('_handle_points_action'), "_handle_points_action", fake_handle_points_action)
    patch_skill_dependency(monkeypatch, 'get_settings', lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            ROO_API_KEY="roo-api-key",
            INTERNAL_API_KEY="internal-key",
        ))

    result = await executor._execute_mlai_points(
        skill=skill,
        text="how many people used the coworking space this week",
        params={"action": "coworking_report"},
        user_id=skill_points_super_admin_slack_id,
        channel_id="C123",
        thread_ts="111.222",
    )

    assert "<!doctype html>" not in result
    assert "couldn't reach the MLAI points backend" in result


@pytest.mark.asyncio
async def test_book_coworking_persists_intent_and_queues_backend_timeout(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")

    class TimeoutCoworkingClient:
        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            raise backend_module.MLAIBackendUnavailableError("backend unavailable")

    executor = SkillExecutor()
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)

    result = await executor._handle_points_action(
        client=TimeoutCoworkingClient(),
        action="book_coworking",
        params={"date": "2026-04-22"},
        text="book coworking today",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    intent = store.get_by_key("coworking:U123:2026-04-22")
    assert "queued it and will keep retrying automatically" in result
    assert intent["status"] == "pending_retry"
    assert intent["slack_user_id"] == "U123"
    assert intent["booking_date"] == "2026-04-22"
    assert intent["channel_id"] == "C123"
    assert intent["thread_ts"] == "111.222"
    assert intent["last_error"] == "backend_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("stale_outcome", ["success", "retry", "block"])
async def test_immediate_coworking_stale_worker_cannot_overwrite_winner(
    tmp_path,
    monkeypatch,
    stale_outcome,
):
    store = coworking_intent_store(tmp_path / "intents.db")
    original_reserve = store.reserve_for_processing

    def reserve_with_expired_sync_lease(intent_id, *, owner=None, lease_seconds=90):
        if str(owner or "").startswith("roo-sync-"):
            lease_seconds = 0
        return original_reserve(
            intent_id,
            owner=owner,
            lease_seconds=lease_seconds,
        )

    monkeypatch.setattr(store, "reserve_for_processing", reserve_with_expired_sync_lease)
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)

    winner_result = complete_coworking_booking_result(
        "2026-04-22",
        cost=4,
        discount_applied=True,
    )

    class RacingCoworkingClient:
        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            intent = store.get_by_key(f"coworking:{slack_user_id}:{booking_date}")
            replacement = original_reserve(
                intent["id"],
                owner="replacement-worker",
            )
            confirmed = store.mark_confirmed(
                intent["id"],
                owner=replacement["locked_by"],
                backend_result=winner_result,
                notification_required=True,
            )
            assert confirmed is not None
            if stale_outcome == "retry":
                raise backend_module.MLAIBackendUnavailableError("late timeout")
            if stale_outcome == "block":
                request = httpx.Request("POST", "https://backend.test/coworking")
                response = httpx.Response(400, request=request)
                raise httpx.HTTPStatusError(
                    "late rejection",
                    request=request,
                    response=response,
                )
            return complete_coworking_booking_result("2026-04-22", cost=8)

    result = await SkillExecutor()._book_coworking_with_intent(
        client=RacingCoworkingClient(),
        target_user_id="U123",
        requested_by_user_id="U123",
        booking_date="2026-04-22",
        channel_id="C123",
        thread_ts="111.222",
        admin_checkin=False,
    )

    stored = store.get_by_key("coworking:U123:2026-04-22")
    assert "queued, processing, or completed" in result
    assert stored["status"] == "confirmed"
    assert stored["notification_status"] == "pending"
    assert stored["last_error"] is None
    assert stored["backend_result_json"]


@pytest.mark.asyncio
async def test_book_coworking_surfaces_terminal_backend_reason_instead_of_outage(
    tmp_path,
    monkeypatch,
):
    store = coworking_intent_store(tmp_path / "intents.db")
    posted_messages = []

    class UnlinkedCoworkingClient:
        def __init__(self):
            self.calls = 0

        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            self.calls += 1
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

    client = UnlinkedCoworkingClient()
    executor = SkillExecutor()
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    monkeypatch.setattr(
        coworking_module,
        "_safe_post_message",
        lambda **kwargs: posted_messages.append(kwargs) or True,
    )

    result = await executor._handle_points_action(
        client=client,
        action="book_coworking",
        params={"date": "2026-08-25"},
        text="book me in",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    intent = store.get_by_key("coworking:U123:2026-08-25")
    assert result["message"] == ""
    assert result["suppress_post"] is True
    assert posted_messages[0]["text"] == (
        "🛑 I couldn't book you in for *2026-08-25*: "
        "Please link your Slack account first"
    )
    assert "connecting" not in posted_messages[0]["text"]
    assert client.calls == 1
    assert intent["status"] == "blocked"
    assert intent["attempt_count"] == 1
    assert intent["notification_status"] == "delivered"


@pytest.mark.asyncio
async def test_terminal_coworking_rejection_survives_delivery_crash(
    tmp_path,
    monkeypatch,
):
    store = coworking_intent_store(tmp_path / "intents.db")

    class RejectedCoworkingClient:
        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            request = httpx.Request("POST", "https://backend.test/coworking")
            response = httpx.Response(400, request=request, json={"error": "Rejected"})
            raise httpx.HTTPStatusError(
                "bad request",
                request=request,
                response=response,
            )

    def fail_delivery(**kwargs):
        raise RuntimeError("Slack unavailable")

    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    monkeypatch.setattr(coworking_module, "_safe_post_message", fail_delivery)

    result = await SkillExecutor()._handle_points_action(
        client=RejectedCoworkingClient(),
        action="book_coworking",
        params={"date": "2026-08-25"},
        text="book me in",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    intent = store.get_by_key("coworking:U123:2026-08-25")
    assert result["suppress_post"] is True
    assert intent["status"] == "blocked"
    assert intent["notification_status"] == "pending_retry"
    assert intent["notification_delivered_at"] is None

    with store._connect() as conn:
        conn.execute(
            "UPDATE coworking_booking_intents "
            "SET notification_next_attempt_at = 0 WHERE id = ?",
            (intent["id"],),
        )
    due = store.claim_due_notifications(owner="restarted-worker", limit=10)
    assert [row["id"] for row in due] == [intent["id"]]


@pytest.mark.asyncio
async def test_book_coworking_explains_balance_rejection_in_channel(
    tmp_path,
    monkeypatch,
):
    store = coworking_intent_store(tmp_path / "intents.db")
    direct_messages = []
    posted_messages = []

    class InsufficientBalanceCoworkingClient:
        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            request = httpx.Request(
                "POST",
                "https://backend.test/api/v1/points/coworking/book/",
            )
            response = httpx.Response(
                400,
                request=request,
                json={"error": "Insufficient balance: 0 < 8 required"},
            )
            raise httpx.HTTPStatusError(
                "bad request",
                request=request,
                response=response,
            )

        async def get_balance(self, slack_user_id):
            return {"balance": 0}

    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    patch_skill_dependency(monkeypatch, 'send_dm', lambda user_id, text, **kwargs: direct_messages.append((user_id, text))
        or {"ok": True})
    monkeypatch.setattr(
        coworking_module,
        "_safe_post_message",
        lambda **kwargs: posted_messages.append(kwargs) or True,
    )

    result = await SkillExecutor()._handle_points_action(
        client=InsufficientBalanceCoworkingClient(),
        action="book_coworking",
        params={"date": "2026-08-25"},
        text="book",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert result["message"] == ""
    assert result["suppress_post"] is True
    assert posted_messages[0]["text"] == (
        "🛑 I couldn't book you in for *2026-08-25*: "
        "Not enough Roo Points. DM Roo `points` to check your balance privately."
    )
    assert direct_messages == [
        (
            "U123",
            "🛑 I couldn't book you in for *2026-08-25*: "
            "Not enough Roo Points: **0** available, **8** needed. "
            "DM Roo `topup` to add more.\n\n"
            "Your current balance is **0 Roo Points**.",
        )
    ]
    stored = store.get_by_key("coworking:U123:2026-08-25")
    assert stored["status"] == "blocked"
    assert stored["notification_status"] == "delivered"


@pytest.mark.asyncio
async def test_dependency_health_check_reports_degraded_backend(monkeypatch):
    class FakeBackendClient:
        def __init__(self, *args, **kwargs):
            pass

        async def get_backend_readiness(self):
            return {"status": "ok"}

        async def get_points_health(self):
            raise backend_module.MLAIBackendUnavailableError("points probe failed")

    monkeypatch.setattr(
        main_module,
        "get_settings",
        lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            ROO_API_KEY="roo-api-key",
            INTERNAL_API_KEY="internal-key",
            FOUNDER_ACCOUNT_LINK_ENABLED=False,
        ),
    )
    monkeypatch.setattr(backend_module, "MLAIBackendClient", FakeBackendClient)
    main_module.app.state.startup_complete = True

    result = await main_module.dependency_health_check()

    assert result["status"] == "degraded"
    assert result["dependencies"]["mlai_backend"]["status"] == "degraded"
    assert result["dependencies"]["mlai_backend"]["readiness"]["status"] == "ok"
    assert "points_error" in result["dependencies"]["mlai_backend"]


@pytest.mark.asyncio
async def test_dependency_health_requires_founder_link_contract_when_enabled(monkeypatch):
    class FakeBackendClient:
        def __init__(self, *args, **kwargs):
            pass

        async def get_backend_readiness(self):
            return {"status": "ok"}

        async def get_points_health(self):
            return {"status": "ok"}

        async def get_founder_account_link_health(self):
            raise backend_module.MLAIBackendUnavailableError("link contract unavailable")

    monkeypatch.setattr(
        main_module,
        "get_settings",
        lambda: SimpleNamespace(
            MLAI_BACKEND_URL="https://backend.test",
            MLAI_API_KEY="api-key",
            ROO_API_KEY="roo-api-key",
            INTERNAL_API_KEY="internal-key",
            FOUNDER_ACCOUNT_LINK_ENABLED=True,
        ),
    )
    monkeypatch.setattr(backend_module, "MLAIBackendClient", FakeBackendClient)
    main_module.app.state.startup_complete = True

    result = await main_module.dependency_health_check()

    assert result["status"] == "degraded"
    backend = result["dependencies"]["mlai_backend"]
    assert backend["status"] == "degraded"
    assert "founder_account_link_error" in backend


@pytest.mark.asyncio
async def test_check_coworking_passes_slack_user_id_for_per_user_pricing():
    class FakeAvailabilityClient:
        def __init__(self):
            self.call = None

        async def check_coworking(self, check_date=None, days=7, slack_user_id=None):
            self.call = (check_date, days, slack_user_id)
            return [
                {
                    "date": "2026-05-04",
                    "available_slots": 5,
                    "cost_points": 4,
                    "is_bookable": True,
                }
            ]

    client = FakeAvailabilityClient()
    executor = SkillExecutor()

    result = await executor._handle_points_action(
        client=client,
        action="check_coworking",
        params={"date": "2026-05-04", "days": 7},
        text="coworking availability",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    # The user's slack id is forwarded so the backend can quote the discounted price.
    assert client.call == ("2026-05-04", 7, "U123")
    assert "4 pt" in result


@pytest.mark.asyncio
async def test_book_coworking_nudges_founder_when_charged_standard_price(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")

    class FakeCoworkingClient:
        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            result = complete_coworking_booking_result(booking_date)
            result.update(
                {
                    "founder_tools_account_linked": True,
                    "founder_tools_connection_type": "direct",
                }
            )
            return result

        async def get_my_bookings(self, slack_user_id, *, booking_id=None):
            return [{"id": booking_id, "status": "booked"}]

        async def get_balance(self, slack_user_id):
            return {"balance": 12}

    executor = SkillExecutor()
    delivered = {}
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    patch_skill_dependency(monkeypatch, 'send_dm', lambda user_id, text, **kwargs: (
            delivered.update({"user_id": user_id, "text": text}) or {"ok": True}
        ))

    result = await executor._handle_points_action(
        client=FakeCoworkingClient(),
        action="book_coworking",
        params={"date": "2026-05-04"},
        text="book coworking today",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "Booked you in for **2026-05-04**" in result["message"]
    assert "Cost: 8 points" in result["message"]
    assert "Balance remaining:" not in result["message"]
    assert "may qualify for 4-point coworking" in result["message"]
    assert "https://chat.mlai.au/my-startup/updates?view=new" in result["message"]
    assert "@Roo link" not in result["message"]
    assert "\n\nAlready submitted using a different MLAI account?" in delivered["text"]
    assert "`@Roo link`" in delivered["text"]


@pytest.mark.asyncio
async def test_book_coworking_treats_missing_link_state_as_commit_uncertain(
    tmp_path,
    monkeypatch,
):
    store = coworking_intent_store(tmp_path / "intents.db")
    class FakeCoworkingClient:
        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            return {
                "points_cost": 8,
                "monthly_update_discount_applied": False,
            }

        async def get_balance(self, slack_user_id):
            return {"balance": 12}

    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)

    result = await executor._handle_points_action(
        client=FakeCoworkingClient(),
        action="book_coworking",
        params={"date": "2026-05-04"},
        text="book coworking today",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "queued it and will keep retrying automatically" in result
    intent = store.get_by_key("coworking:U123:2026-05-04")
    assert intent["status"] == "pending_retry"
    assert intent["confirmed_at"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('office_manager', [False, True])
async def test_book_coworking_omits_nudge_when_discount_applied(tmp_path, monkeypatch, office_manager):
    store = coworking_intent_store(tmp_path / "intents.db")

    class FakeCoworkingClient:
        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            result = complete_coworking_booking_result(
                booking_date,
                cost=0 if office_manager else 4,
                discount_applied=not office_manager,
            )
            if office_manager:
                result['booking_source'] = 'office_manager'
            result.update(
                {
                    "founder_tools_account_linked": True,
                    "founder_tools_connection_type": "direct",
                }
            )
            return result

        async def get_my_bookings(self, slack_user_id, *, booking_id=None):
            return [{"id": booking_id, "status": "booked"}]

        async def get_balance(self, slack_user_id):
            return {"balance": 12}

    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: {"ok": True})

    result = await executor._handle_points_action(
        client=FakeCoworkingClient(),
        action="book_coworking",
        params={"date": "2026-05-04"},
        text="book coworking today",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "Booked you in for **2026-05-04**" in result["message"]
    assert f"Cost: {0 if office_manager else 4} points" in result["message"]
    assert "Balance remaining:" not in result["message"]
    assert "may qualify for 4-point coworking" not in result["message"]
    assert "@Roo link" not in result["message"]


@pytest.mark.asyncio
async def test_book_coworking_omits_link_nudge_when_accounts_are_linked(
    tmp_path,
    monkeypatch,
):
    store = coworking_intent_store(tmp_path / "intents.db")

    class FakeCoworkingClient:
        async def book_coworking(self, slack_user_id, booking_date, slack_channel_id=None, *, operation_id=None):
            return complete_coworking_booking_result(
                booking_date,
                explicitly_linked=True,
            )

        async def get_my_bookings(self, slack_user_id, *, booking_id=None):
            return [{"id": booking_id, "status": "booked"}]

        async def get_balance(self, slack_user_id):
            return {"balance": 12}

    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 5, 4))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: {"ok": True})

    result = await executor._handle_points_action(
        client=FakeCoworkingClient(),
        action="book_coworking",
        params={"date": "2026-05-04"},
        text="book coworking today",
        user_id="U123",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
    )

    assert "Cost: 8 points" in result["message"]
    assert "may qualify for 4-point coworking" in result["message"]
    assert "https://chat.mlai.au/my-startup/updates?view=new" in result["message"]
    assert "@Roo link" not in result["message"]


class FakeProfileCheckinCoworkingClient(FakeAdminCheckinCoworkingClient):
    def __init__(self, *, profile_exception=None, profile_result=None, **kwargs):
        super().__init__(**kwargs)
        self.profile_exception = profile_exception
        self.profile_result = profile_result
        self.profile_args = []

    async def book_coworking_for_profile(
        self, admin_slack_user_id, target_profile_id, booking_date,
        slack_channel_id=None, *, operation_id=None,
    ):
        self.profile_args.append(
            (admin_slack_user_id, target_profile_id, booking_date, slack_channel_id, operation_id)
        )
        if self.profile_exception:
            raise self.profile_exception
        return self.profile_result or complete_coworking_booking_result(booking_date, cost=5)


def _bridge_context(*recipients):
    from roo.bridge_mentions import BridgeRecipient, VerifiedBridgeContext

    return VerifiedBridgeContext(
        source_event_id="a" * 64,
        actor_profile_id="11111111-1111-1111-1111-111111111111",
        posting_mode="member",
        recipient_targets=tuple(BridgeRecipient(*recipient) for recipient in recipients),
    )


ISAAK_PROFILE = "22222222-2222-2222-2222-222222222222"


@pytest.mark.asyncio
async def test_coworking_bridged_admin_checkin_books_slackless_member_by_profile(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")
    client = FakeProfileCheckinCoworkingClient(
        profile_result={
            **complete_coworking_booking_result("2026-11-17", cost=5),
            "points_balance": 7,
        },
    )
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 11, 17))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")

    result = await executor._handle_points_action(
        client=client,
        action="book_coworking",
        # The model extracted a display name; it must never be used as a Slack ID.
        params={"action": "book_coworking", "target_users": ["Isaak Eriksson"]},
        text="<@UROO> book in @Isaak Eriksson (Ask Avi)",
        user_id="UADMIN",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
        verified_bridge_context=_bridge_context(
            (ISAAK_PROFILE, "Isaak Eriksson", ("Isaak Eriksson (Ask Avi)",), None),
        ),
    )

    assert "Checked Isaak Eriksson in for **2026-11-17**" in result
    assert "balance" not in result.lower()
    assert "Cost:" in result
    assert "<@" not in result
    assert client.book_args is None
    admin, profile, day, channel, operation_id = client.profile_args[0]
    assert (admin, profile, day, channel) == ("UADMIN", ISAAK_PROFILE, "2026-11-17", "C123")
    assert operation_id
    assert store.counts_by_status() == {}


@pytest.mark.asyncio
async def test_coworking_bridged_admin_checkin_prefers_recipient_slack_alias(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")
    client = FakeProfileCheckinCoworkingClient()
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 11, 17))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    patch_skill_dependency(monkeypatch, 'send_dm', lambda *args, **kwargs: {"ok": True})
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")

    result = await executor._handle_points_action(
        client=client,
        action="admin_checkin_coworking",
        params={},
        text="<@UROO> book in @Lee",
        user_id="UADMIN",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
        verified_bridge_context=_bridge_context(
            (ISAAK_PROFILE, "Lee", ("Lee",), "UTARGET"),
        ),
    )

    assert "Checked <@UTARGET> in" in result["message"]
    assert client.book_args[0] == "UTARGET"
    assert client.profile_args == []


@pytest.mark.asyncio
async def test_coworking_bridged_profile_checkin_requires_full_admin(monkeypatch):
    client = FakeProfileCheckinCoworkingClient(role="partner")
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 11, 17))
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")

    result = await executor._handle_points_action(
        client=client,
        action="book_coworking",
        params={},
        text="<@UROO> book in @Isaak",
        user_id="UPARTNER",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
        verified_bridge_context=_bridge_context(
            (ISAAK_PROFILE, "Isaak Eriksson", ("Isaak",), None),
        ),
    )

    assert "partner admins can only generate coworking reports" in result
    assert client.profile_args == []


@pytest.mark.asyncio
async def test_coworking_bridged_profile_checkin_reports_backend_rejection(monkeypatch):
    request = httpx.Request("POST", "https://backend.test/api/v1/points/coworking/book/")
    response = httpx.Response(
        400, request=request, json={"error": "Coworking is fully booked for 2026-11-17"},
    )
    client = FakeProfileCheckinCoworkingClient(
        profile_exception=httpx.HTTPStatusError("bad", request=request, response=response),
    )
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 11, 17))
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")

    result = await executor._handle_points_action(
        client=client,
        action="book_coworking",
        params={},
        text="<@UROO> book in @Isaak",
        user_id="UADMIN",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
        verified_bridge_context=_bridge_context(
            (ISAAK_PROFILE, "Isaak Eriksson", ("Isaak",), None),
        ),
    )

    assert result.startswith("🛑 I couldn't check Isaak Eriksson in for **2026-11-17**")
    assert "fully booked" in result


@pytest.mark.asyncio
async def test_coworking_bridged_self_booking_ignores_model_extracted_names(tmp_path, monkeypatch):
    store = coworking_intent_store(tmp_path / "intents.db")
    client = FakeProfileCheckinCoworkingClient()
    executor = SkillExecutor()
    monkeypatch.setattr("roo.utils.get_current_date", lambda: date(2026, 11, 17))
    patch_skill_dependency(monkeypatch, 'get_coworking_intent_store', lambda: store)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UROO")

    await executor._handle_points_action(
        client=client,
        action="book_coworking",
        params={"action": "book_coworking", "target_users": ["me"]},
        text="<@UROO> book me in",
        user_id="UMEMBER",
        channel_id="C123",
        thread_ts="111.222",
        skill=SimpleNamespace(name="mlai-points"),
        verified_bridge_context=_bridge_context(),
    )

    assert client.admin_checks == []
    assert client.book_args == ("UMEMBER", "2026-11-17", "C123")


def test_coworking_checkin_targets_drop_display_names_from_model_params():
    executor = SkillExecutor()
    targets = executor._extract_coworking_checkin_targets(
        "book Isaak in", {"target_users": ["Isaak Eriksson", "<@ULEE>"]}, bot_id="UROO",
    )
    assert targets == ["ULEE"]


@pytest.fixture
def configured_points_manager(monkeypatch):
    from roo.backend_identity import BackendActorContext, use_backend_actor_context
    from roo.skills.executors import mlai_points

    monkeypatch.setattr(mlai_points, "get_settings", lambda: SimpleNamespace(
        POINTS_SUPER_ADMIN_SLACK_ID=skill_points_super_admin_slack_id,
        POINTS_SUPER_ADMIN_SLACK_TEAM_ID="TDEV",
    ))
    with use_backend_actor_context(BackendActorContext(
        "TDEV", skill_points_super_admin_slack_id, "C123", "111.222", "Ev-test",
    )):
        yield


@pytest.mark.asyncio
@pytest.mark.parametrize("text, expected_claim", [
    ("@Roo points for helping at the Codex event", True),
    ("<@UBOT> points for helping at an event", True),
    ("please award me 6 roo points for volunteering at medhack", True),
    ("request 5 points for <@U999> helping at the event", False),
])
async def test_request_points_uses_the_claim_flow_when_switched_on(monkeypatch, text, expected_claim):
    claims_module = importlib.import_module("roo.points_claims")
    started = []

    async def start_claim(_settings, **kwargs):
        started.append(kwargs)
        return {"message": "", "suppress_post": True, "data": {"action": "points_claim"}}

    monkeypatch.setattr(claims_module, "claims_enabled", lambda _settings: True)
    monkeypatch.setattr(claims_module, "start_claim", start_claim)
    monkeypatch.setattr(slack_client_module, "get_bot_user_id", lambda: "UBOT")
    patch_skill_dependency(monkeypatch, "get_bot_user_id", lambda: "UBOT")
    patch_skill_dependency(monkeypatch, "post_message", lambda **kwargs: {"ts": "222.333"})
    client = FakePointsClient()

    result = await SkillExecutor()._handle_points_action(
        client=client, action="request_points", params={"points": None, "reason": ""}, text=text,
        user_id="U123", channel_id="C123", thread_ts="111.222", skill=None,
    )

    if expected_claim:
        assert result["data"]["action"] == "points_claim"
        assert started == [{"text": text, "user_id": "U123", "channel_id": "C123", "thread_ts": "111.222"}]
        assert getattr(client, "created", None) is None
    else:
        assert started == []
        assert "only for yourself" in result


@pytest.mark.parametrize("routed, text, enabled, expected", [
    ("estimate_points", "<@UBOT> points for helping at an event", True, "request_points"),
    ("view_rate_card", "can I get points for running the door last night", True, "request_points"),
    ("estimate_points", "<@UBOT> points for helping at an event", False, "estimate_points"),
    ("estimate_points", "estimate how many roo points for adding MFA after signup", True, "estimate_points"),
    ("view_rate_card", "show the rate card", True, "view_rate_card"),
])
def test_claim_wording_is_routed_to_the_claim_flow(monkeypatch, routed, text, enabled, expected):
    claims_module = importlib.import_module("roo.points_claims")
    monkeypatch.setattr(claims_module, "claims_enabled", lambda _settings: enabled)
    params = {"action": routed}

    assert SkillExecutor()._resolve_routed_points_action(params, text) == expected
