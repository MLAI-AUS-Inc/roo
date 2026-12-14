import pytest

from tests.evals import run_routing_eval
from tests.evals.routing import runner


@pytest.mark.parametrize(
    "action,params,mismatch",
    [
        (None, {}, ("action", "date", "room", "duration_hours")),
        (None, {"date": "2026-12-17", "room": "lovelace", "duration_hours": 2}, ("action",)),
        ("cancel_meeting_room", {"date": "2026-12-17", "room": "lovelace", "duration_hours": 2}, ("action",)),
        ("book_meeting_room", {}, ("date", "room", "duration_hours")),
        ("book_meeting_room", {"room": "lovelace", "duration_hours": 2}, ("date",)),
        ("book_meeting_room", {"date": "2026-12-18", "room": "lovelace", "duration_hours": 2}, ("date",)),
        ("book_meeting_room", {"date": "2026-12-17", "room": "turing", "duration_hours": 2}, ("room",)),
        ("book_meeting_room", {"date": "2026-12-17", "room": "lovelace", "duration_hours": "2"}, ("duration_hours",)),
        ("book_meeting_room", {"date": "2026-12-17", "room": "lovelace", "duration_hours": 2.0}, ()),
        ("book_meeting_room", {"date": "2026-12-17", "room": "lovelace", "duration_hours": 2, "extra": 1}, ()),
    ],
)
def test_score_requires_the_full_expected_route(action, params, mismatch):
    case = runner.RoutingCase(
        id="meeting-room", text="Book Lovelace on December 17 for two hours",
        expect_skill="meeting-room-booking", expect_action="book_meeting_room",
        expect_params={"date": "2026-12-17", "room": "lovelace", "duration_hours": 2},
    )
    prediction = runner.Prediction("v2", "meeting-room-booking", action, params)

    result = runner.score(case, prediction)

    assert result.verdict == ("misroute" if mismatch else "correct")
    assert result.mismatches == mismatch


@pytest.mark.parametrize(
    "layer,skill,expect_skill,expected",
    [
        ("v2-pending", None, None, "unevaluated"),
        ("v2-pending", None, "mlai-points", "unevaluated"),
        ("v2-chat", None, None, "correct"),
        ("v2-chat", None, "mlai-points", "misroute"),
        ("v2-clarify", None, None, "clarification"),
        ("v2-clarify", None, "mlai-points", "clarification"),
        ("v2-error", None, None, "router-error"),
        ("v2-error", None, "mlai-points", "router-error"),
        ("v2-error", "mlai-points", "mlai-points", "router-error"),
        ("v2", None, None, "misroute"),
        ("v2", "mlai-points", None, "misroute"),
        ("v2", "mlai-points", "admin-brain", "misroute"),
    ],
)
def test_score_distinguishes_outcomes(layer, skill, expect_skill, expected):
    case = runner.RoutingCase(id="decision", text="Hello", expect_skill=expect_skill)

    assert runner.score(case, runner.Prediction(layer, skill)).verdict == expected


def test_summary_excludes_unevaluated_cases_from_accuracy():
    cases = [runner.RoutingCase(id=layer, text="Hello", expect_skill=None)
             for layer in ("v2-chat", "v2-error", "v2-clarify", "v2-pending")]
    results = [runner.score(case, runner.Prediction(case.id, None)) for case in cases]

    summary = runner.summarize(results)

    assert summary["evaluated"] == 3
    assert summary["unevaluated"] == 1
    assert summary["counts"]["correct"] == 1
    assert "accuracy=1/3" in runner.report(results)
    baseline = runner.to_baseline(results, "v2")
    assert baseline["evaluated"] == 3
    assert baseline["unevaluated"] == 1


def test_report_omits_accuracy_when_no_case_was_evaluated():
    case = runner.RoutingCase(id="pending", text="Hello", expect_skill=None)
    pending = runner.score(case, runner.Prediction("v2-pending", None))

    assert "evaluated=0  unevaluated=1" in runner.report([pending])
    assert "accuracy=" not in runner.report([pending])


def test_baseline_flags_loss_of_fast_path_and_new_deterministic_misroute():
    chat = runner.RoutingCase(id="chat", text="Hello", expect_skill=None)
    action = runner.RoutingCase(id="action", text="points", expect_skill="mlai-points")
    baseline = runner.to_baseline([
        runner.score(chat, runner.Prediction("v2-pending", None)),
        runner.score(action, runner.Prediction("fast", "mlai-points")),
    ], "deterministic")

    regressions, improvements = runner.compare_to_baseline([
        runner.score(chat, runner.Prediction("fast", "mlai-points")),
        runner.score(action, runner.Prediction("v2-pending", None)),
    ], baseline)

    assert [line.split(":")[0] for line in regressions] == ["chat", "action"]
    assert improvements == []



def test_score_does_not_treat_boolean_as_integer():
    case = runner.RoutingCase(id="quantity", text="one hour", expect_skill="meeting-room-booking",
                              expect_params={"duration_hours": 1})
    prediction = runner.Prediction("v2", "meeting-room-booking", params={"duration_hours": True})

    assert runner.score(case, prediction).mismatches == ("duration_hours",)


@pytest.mark.parametrize("expected,actual,verdict", [
    ([True], [1], "misroute"),
    ({"include": [1]}, {"include": [True]}, "misroute"),
    ({"include": [1]}, {"include": [1.0]}, "correct"),
    ({"include": [1]}, {"include": [1], "unexpected": 1}, "misroute"),
    ([1], [1, 1], "misroute"),
    (None, None, "correct"),
])
def test_score_compares_nested_parameter_values(expected, actual, verdict):
    case = runner.RoutingCase("nested", "Example", "mlai-points", expect_params={"payload": expected})
    prediction = runner.Prediction("v2", "mlai-points", params={"payload": actual})

    assert runner.score(case, prediction).verdict == verdict


def test_missing_nullable_parameter_differs_from_explicit_null():
    case = runner.RoutingCase("nullable", "Example", "mlai-points", expect_params={"payload": None})
    result = runner.score(case, runner.Prediction("v2", "mlai-points"))

    assert result.verdict == "misroute"
    assert result.mismatches == ("payload",)


def test_baseline_comparison_flags_removed_cases():
    case = runner.RoutingCase("known", "Example", None)
    result = runner.score(case, runner.Prediction("v2-pending", None))
    baseline = runner.to_baseline([result], "deterministic")

    assert runner.compare_to_baseline([], baseline) == (
        ["known: missing from the current eval cases"], [],
    )


@pytest.mark.parametrize("changes,message", [
    ({"version": 1}, "incompatible scoring contract"),
    ({"cases": {}}, "must contain case results"),
    ({"cases": {"known": {"verdict": "typo"}}}, "invalid verdict"),
    ({"counts": {}}, "counts do not match"),
])
def test_baseline_comparison_rejects_invalid_baselines(changes, message):
    case = runner.RoutingCase("known", "Example", None)
    result = runner.score(case, runner.Prediction("v2-pending", None))
    baseline = runner.to_baseline([result], "deterministic")
    baseline.update(changes)

    with pytest.raises(ValueError, match=message):
        runner.compare_to_baseline([result], baseline)


@pytest.mark.parametrize("args,mode,message", [
    (["--check", "--filter", "blessed"], "deterministic", "unfiltered"),
    (["--write-baseline", "--filter", "blessed"], "deterministic", "unfiltered"),
    (["--write-baseline", "--mode", "v2"], "deterministic", "committed baseline is deterministic"),
    (["--check", "--mode", "v2"], "deterministic", "requested mode"),
    (["--check"], None, "requested mode"),
    (["--check", "--write-baseline"], "deterministic", "not allowed with argument"),
])
def test_cli_rejects_invalid_baseline_operations(monkeypatch, capsys, args, mode, message):
    monkeypatch.setattr(runner, "load_baseline", lambda: {"mode": mode} if mode else None)
    monkeypatch.setattr(runner, "run_eval", lambda **kwargs: pytest.fail("invalid operation ran the eval"))

    with pytest.raises(SystemExit, match="2"):
        run_routing_eval.main(args)
    assert message in capsys.readouterr().err


def test_cli_json_cannot_overwrite_the_committed_baseline(monkeypatch, capsys, tmp_path):
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text("original")
    monkeypatch.setattr(runner, "BASELINE_PATH", baseline_path)
    monkeypatch.setattr(runner, "run_eval", lambda **kwargs: pytest.fail("invalid operation ran the eval"))

    with pytest.raises(SystemExit, match="2"):
        run_routing_eval.main(["--json", str(baseline_path)])
    assert "use --write-baseline" in capsys.readouterr().err
    assert baseline_path.read_text() == "original"


def test_cli_returns_failure_after_a_real_baseline_comparison(monkeypatch, capsys):
    case = runner.RoutingCase("known", "Example", "mlai-points")
    passing = runner.score(case, runner.Prediction("fast", "mlai-points"))
    regression = runner.score(case, runner.Prediction("v2-pending", None))
    baseline = runner.to_baseline([passing], "deterministic")
    monkeypatch.setattr(runner, "load_baseline", lambda: baseline)
    monkeypatch.setattr(runner, "run_eval", lambda **kwargs: [regression])

    assert run_routing_eval.main(["--check"]) == 1
    assert "REGRESSIONS vs baseline" in capsys.readouterr().out

def test_case_loader_preserves_utf8_messages(tmp_path):
    (tmp_path / "example.yaml").write_text(
        "- id: example\n  text: Café\n  expect: {skill: none}\n", encoding="utf-8",
    )

    assert runner.load_cases(tmp_path)[0].text == "Café"
