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
            ]}
        reads.append((path, params["event_api_id"], key))
        if path == "/event/get-guests":
            return {"entries": [{"guest": {"api_id": "gst-1", "user_email": "buyer@example.com"}}]}
        assert path == "/event/get-guest"
        assert params["guest_api_id"] == "gst-1"
        return {"guest": {"event_ticket_orders": [
            {"id": "order-" + params["event_api_id"], "amount": 15000, "currency": "aud",
             "created_at": "2026-12-01T02:00:00Z"},
        ]}}

    monkeypatch.setattr(reconciliation, "_luma_get", get)
    sales = reconciliation.fetch_luma_sales(*reconciliation._month_bounds("2026-12"))
    assert reads == [(path, event_id, key) for event_id, key in [
        ("shared", "primary"), ("new", "primary"), ("old", "legacy")
    ] for path in ("/event/get-guests", "/event/get-guest")]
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
        return {"entries": [{"id": "event", "platform": "luma", "access": "manage"}]}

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
