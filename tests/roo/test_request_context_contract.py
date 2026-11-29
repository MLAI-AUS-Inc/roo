"""Schema-free RequestContext contract tests."""
import importlib.util
import json
from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest


def context_module():
    assert importlib.util.find_spec("roo.request_context") is not None, "RequestContext contract is missing"
    from roo import request_context
    return request_context


def test_context_copies_evidence_and_filters_before_limiting():
    mod = context_module()
    history = [{"user": "U1", "ts": f"100.{n:06}", "text": f"turn {n}"} for n in range(1, 30)]
    ctx = mod.build_request_context(requester_id="U1", channel_id="C1", thread_ts="100.000001",
                                    current_message_ts="100.000009", history=history)
    assert [turn.timestamp for turn in ctx.evidence] == [f"100.{n:06}" for n in range(1, 9)]
    history[0]["text"] = "mutated"
    assert ctx.evidence[0].text == "turn 1"
    with pytest.raises(FrozenInstanceError):
        ctx.channel_id = "OTHER"


def test_current_absent_preserves_prior_turn_and_exact_source_identity():
    mod = context_module()
    ctx = mod.build_request_context(workspace_id="T1", requester_id="U1", channel_id="C1",
                                    thread_ts="100.000001", current_message_ts="100.000003",
                                    history=[{"user": "U1", "text": "original goal", "ts": "100.000002"}])
    assert len(ctx.evidence) == 1
    assert ctx.current_message_ts == "100.000003"
    assert ctx.thread_ts == "100.000001"
    assert "original goal" not in repr(ctx)


def test_incomplete_history_is_distinct_from_empty_and_unanchored():
    mod = context_module()
    history = [{"user": "U1", "text": "goal", "ts": "100.000001"}]
    partial = mod.build_request_context(history=history, history_complete=False)
    unanchored = mod.build_request_context(history=history)
    empty = mod.build_request_context(history=[])
    assert partial.evidence == () and partial.evidence_status == "unavailable"
    assert unanchored.evidence_status == "unanchored" and len(unanchored.evidence) == 1
    assert empty.evidence_status == "empty"


def test_identity_conflict_does_not_expose_ids():
    mod = context_module()
    actor = SimpleNamespace(slack_team_id="T1", acting_slack_user_id="U1",
                            slack_channel_id="PRIVATE", slack_thread_ts="100.1")
    with pytest.raises(mod.RequestContextConflict) as exc:
        mod.validate_identity(requester_id="U1", workspace_id="T1", channel_id="OTHER", actor_context=actor)
    assert "PRIVATE" not in str(exc.value) and "OTHER" not in str(exc.value)
    mod.validate_identity(requester_id="U1", channel_id="PRIVATE", actor_context=actor)


def test_completing_source_time_filters_evidence_without_rewriting_provenance():
    mod = context_module()
    earlier = mod.EvidenceTurn("U1", "100.000001", "Original evidence", "retrieved_document")
    current = mod.EvidenceTurn("U1", "100.000003", "Current request", "slack_thread")
    later = mod.EvidenceTurn("U2", "100.000004", "Later evidence", "retrieved_document")
    ctx = mod.RequestContext(requester_id="U1", evidence=(earlier, current, later),
                             evidence_status="unanchored", evidence_truncated=True)
    completed = mod.complete_request_context(ctx, current_message_ts="100.000003")
    assert completed.evidence == (earlier,)
    assert completed.evidence[0] is earlier
    assert completed.evidence_status == "available" and completed.evidence_truncated
    assert ctx.evidence == (earlier, current, later)


def test_source_date_uses_original_timestamp_and_valid_timezone():
    mod = context_module()
    ctx = mod.build_request_context(current_message_ts="1730557800.123456", timezone_name="Australia/Sydney")
    packet = json.loads(mod.render_request_context(ctx))
    assert packet["source_time"]["status"] == "available"
    assert packet["source_time"]["local_datetime"].startswith("2024-11-03")
    assert packet["identity"]["current_message_ts"] == "1730557800.123456"


@pytest.mark.parametrize("timestamp,timezone", [(None, "Australia/Sydney"), ("NaN", "Australia/Sydney"),
                                                ("100.1", "Not/AZone"), ("999999999999.123456", "UTC")])
def test_unknown_source_date_is_not_replaced_with_now(timestamp, timezone):
    mod = context_module()
    ctx = mod.build_request_context(thread_ts="100.1", current_message_ts=timestamp, timezone_name=timezone)
    packet = json.loads(mod.render_request_context(ctx))
    assert packet["source_time"]["status"] == "unavailable"
    assert packet["source_time"]["local_datetime"] is None


def test_rendered_payload_is_valid_json_and_bounded_utf8():
    mod = context_module()
    meta = mod.ChannelMetadata(status="available", name="committee", topic="😀" * 10000)
    ctx = mod.build_request_context(channel_id="C1", current_message_ts="100.000020", channel_metadata=meta,
                                    history=[{"user": "U1", "ts": f"100.{n:06}", "text": "😀" * 20000} for n in range(1, 20)])
    encoded = mod.render_request_context(ctx)
    packet = json.loads(encoded)
    assert len(encoded.encode("utf-8")) <= 16384
    assert packet["truncated"] is True
    assert packet["identity"]["channel_id"] == "C1"


def test_direct_evidence_constructor_rejects_mutable_text():
    mod = context_module()
    with pytest.raises(TypeError):
        mod.EvidenceTurn("U1", "100.1", [])


@pytest.mark.parametrize("error,status", [("missing_scope", "denied"), ("not_in_channel", "denied"),
                                        ("channel_not_found", "unavailable"), ("ratelimited", "unavailable")])
def test_metadata_status_does_not_invent_user_authority(monkeypatch, error, status):
    mod = context_module()
    import roo.slack_client as slack
    assert hasattr(slack, "get_channel_metadata"), "Typed lookup adapter is missing"
    monkeypatch.setattr(slack, "get_slack_client", lambda: SimpleNamespace(
        conversations_info=lambda **kw: {"ok": False, "error": error}))
    monkeypatch.setattr(slack, "_channel_context_cache", {})
    result = slack.get_channel_metadata("C1")
    assert isinstance(result, mod.ChannelMetadata) and result.status == status
    assert result.name is None

