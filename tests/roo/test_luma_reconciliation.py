"""Offline checks for the standalone ticket attribution helper."""

import importlib.util
from pathlib import Path

import pytest


script = Path(__file__).resolve().parents[2] / "scripts/Luma-Stripe-Reconcile/luma_stripe_merge.py"
spec = importlib.util.spec_from_file_location("luma_stripe_merge", script)
reconciliation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reconciliation)


def test_managed_luma_guests_are_read_once_with_the_right_calendar(monkeypatch):
    monkeypatch.setenv("LUMA_AUSTRALIAN_AI_API_KEY", "primary")
    monkeypatch.setenv("LUMA_API_KEY", "legacy")
    reads = []

    def get(path, params=None, *, key):
        if path == "/calendars/get":
            return {"id": "cal-6pbDQirawtBYeVZ" if key == "primary" else "cal-gl037DQRq7lOnFs"}
        if path == "/calendars/events/list":
            if key == "primary" and not params.get("pagination_cursor"):
                return {"entries": [
                    {"id": "old", "platform": "luma", "access": "view"},
                    {"id": "other", "platform": "external", "access": "manage"},
                ], "has_more": True, "next_cursor": "p2"}
            assert (key == "legacy" or params["pagination_cursor"] == "p2")
            return {"entries": [
                {"id": "shared", "platform": "luma", "access": "manage"},
                {"id": "new" if key == "primary" else "old", "platform": "luma", "access": "manage"},
            ], "has_more": False}
        reads.append((path, params["event_id"], key))
        if path == "/event/get-guests":
            assert params == {"event_id": params["event_id"], "pagination_limit": 100}
            return {"entries": [{"guest": {
                "id": "gst-1", "user_email": "buyer@example.com", "registered_at": "2026-12-01T02:00:00Z",
            }}], "has_more": False}
        assert path == "/events/guests/get"
        assert params == {"event_id": params["event_id"], "id": "gst-1"}
        return {"id": "gst-1", "event_ticket_orders": [
            {"id": "order-" + params["event_id"], "amount": 15000, "currency": "aud",
             "is_captured": True, "amount_tax": 0, "amount_discount": 0, "amount_refunded": 0},
        ]}

    monkeypatch.setattr(reconciliation, "_luma_get", get)
    sales = reconciliation.fetch_luma_sales(*reconciliation._month_bounds("2026-12"))
    assert reads == [(path, event_id, key) for event_id, key in [
        ("shared", "primary"), ("new", "primary"), ("old", "legacy")
    ] for path in ("/event/get-guests", "/events/guests/get")]
    assert [sale["event_id"] for sale in sales] == ["shared", "new", "old"]
    assert all(sale["gross"] == 150 and sale["buyer_email"] == "buyer@example.com" for sale in sales)


def test_wrong_key_fails_before_guest_reads(monkeypatch):
    monkeypatch.setenv("LUMA_AUSTRALIAN_AI_API_KEY", "misconfigured")

    def get(path, *, key):
        assert path == "/calendars/get"
        return {"id": "cal-gl037DQRq7lOnFs"}

    monkeypatch.setattr(reconciliation, "_luma_get", get)
    with pytest.raises(ValueError, match="Wrong calendar"):
        list(reconciliation._managed_events())


@pytest.mark.parametrize("legacy", [True, False])
def test_single_calendar_remains_supported(monkeypatch, legacy):
    monkeypatch.setenv("LUMA_AUSTRALIAN_AI_API_KEY", "" if legacy else "primary")
    monkeypatch.setenv("LUMA_API_KEY", "legacy" if legacy else "")

    def get(path, params=None, *, key):
        assert key == ("legacy" if legacy else "primary")
        if path == "/calendars/get":
            return {"id": "cal-gl037DQRq7lOnFs" if legacy else "cal-6pbDQirawtBYeVZ"}
        return {"entries": [{"id": "event", "platform": "luma", "access": "manage"}], "has_more": False}

    monkeypatch.setattr(reconciliation, "_luma_get", get)
    assert len(list(reconciliation._managed_events())) == 1


@pytest.mark.parametrize("event_id, description, expected", [
    ("evt-legacy", "", "legacy"),
    ("evt-primary", "", "primary"),
    ("evt-unknown", "", "UNKNOWN (no Luma match)"),
    ("evt-legacy", "order-primary", "UNKNOWN (no Luma match)"),
    (None, "order-legacy", "legacy"),
    (None, "", "UNKNOWN (no Luma match)"),
])
def test_matching_email_and_price_on_both_calendars_needs_event_or_order_evidence(
    event_id, description, expected
):
    sales = [
        dict(event_id="evt-" + name, event_name=name, luma_order_id="order-" + name,
             buyer_email="member@example.com", gross=150, currency="AUD", registered_at="today", ticket_type="GA")
        for name in ("primary", "legacy")
    ]
    charge = dict(luma_event_id=event_id, description=description, charge_id="ch", created="today",
                  email="member@example.com", gross=150, currency="AUD", net=145, stripe_fee=5,
                  payout_id="po", payout_arrival="today")
    row, = reconciliation.merge(sales, [charge])
    assert row["event"] == expected
    assert row["net"] == 145


def test_final_guest_page_captures_paid_orders_once_and_respects_utc_boundaries(monkeypatch):
    monkeypatch.setattr(reconciliation, "_managed_events", lambda: [("primary", {"id": "evt-1"})])
    details = []

    def get(path, params, *, key):
        assert key == "primary"
        assert params["event_id"] == "evt-1"
        if path == "/event/get-guests":
            first = {"guest": {"api_id": "gst-1", "registered_at": "2026-12-01T00:00:00Z"}}
            if "pagination_cursor" not in params:
                return {"entries": [first], "has_more": True, "next_cursor": "page-two"}
            assert params["pagination_cursor"] == "page-two"
            return {"entries": [
                first, {"id": "gst-2", "registered_at": "2027-01-01T10:59:59+11:00"},
                {"id": "gst-3", "registered_at": "2027-01-01T00:00:00Z"},
            ], "has_more": False}
        assert path == "/events/guests/get"
        details.append(params["id"])
        return {"id": params["id"], "event_ticket_orders": [
            {"is_captured": False, "amount": 5000, "currency": "aud"},
            {"is_captured": True, "amount": 0, "currency": "usd"},
            {"id": "order-" + params["id"], "is_captured": True, "amount": 2501, "currency": "aud",
             "coupon_info": {"code": "SPRING"}, "amount_discount": 100, "amount_tax": 2},
        ]}

    monkeypatch.setattr(reconciliation, "_luma_get", get)
    sales = reconciliation.fetch_luma_sales(*reconciliation._month_bounds("2026-12"))
    assert details == ["gst-1", "gst-2", "gst-3"]
    assert [s["luma_order_id"] for s in sales] == ["order-gst-1", "order-gst-2"]
    assert all((s["gross"], s["currency"], s["coupon"]) == (25.01, "AUD", "SPRING") for s in sales)


@pytest.mark.parametrize("page", [
    {"entries": []},
    {"entries": [], "has_more": "false"},
    {"entries": [], "has_more": True},
    {"entries": [], "has_more": True, "next_cursor": "loop"},
    {"entries": [None], "has_more": False},
])
def test_malformed_or_looping_page_cannot_end_a_report(monkeypatch, page):
    monkeypatch.setattr(reconciliation, "_luma_get", lambda *args, **kwargs: page)
    with pytest.raises(ValueError, match="Luma"):
        reconciliation._luma_paginate("/event/get-guests", {"event_id": "evt-1"}, key="primary")


@pytest.mark.parametrize("detail", [
    {"id": "other", "event_ticket_orders": []},
    {"id": "gst", "guest": {"event_ticket_orders": []}},
    {"id": "gst", "event_ticket_orders": [{}]},
    {"id": "gst", "event_ticket_orders": [{"is_captured": True, "amount": True}]},
])
def test_invalid_guest_details_do_not_silently_drop_sales(monkeypatch, detail):
    monkeypatch.setattr(reconciliation, "_managed_events", lambda: [("legacy", {"id": "evt-1"})])
    monkeypatch.setattr(reconciliation, "_luma_paginate", lambda *args, **kwargs: [{"id": "gst"}])
    monkeypatch.setattr(reconciliation, "_luma_get", lambda *args, **kwargs: detail)
    with pytest.raises(ValueError, match="Luma"):
        reconciliation.fetch_luma_sales(*reconciliation._month_bounds("2026-12"))


def test_stripe_pagination_keeps_the_terminal_page(monkeypatch):
    def get(path, params):
        if "starting_after" not in params:
            return {"data": [{"id": "po-1"}], "has_more": True}
        assert params["starting_after"] == "po-1"
        return {"data": [{"id": "po-2"}], "has_more": False}

    monkeypatch.setattr(reconciliation, "_stripe_get", get)
    assert reconciliation._stripe_list("/payouts", {}) == [{"id": "po-1"}, {"id": "po-2"}]


@pytest.mark.parametrize("page", [
    {"data": []},
    {"data": [], "has_more": True},
    {"data": [{"id": "loop"}], "has_more": True},
])
def test_stripe_pagination_never_truncates_or_loops(monkeypatch, page):
    monkeypatch.setattr(reconciliation, "_stripe_get", lambda *args: page)
    with pytest.raises(ValueError, match="Stripe"):
        reconciliation._stripe_list("/payouts", {})
