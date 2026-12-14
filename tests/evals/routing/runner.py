"""Score labelled routing cases against Roo's fast path or live v2 router.

Deterministic mode is hermetic and evaluates the exact-match fast path. Cases
that need the v2 router are unevaluated. Live v2 mode checks both paths and
requires explicitly configured model credentials.
"""
from __future__ import annotations

import asyncio
import importlib
import io
import json
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3] / "roo-standalone"
CASES_DIR = Path(__file__).resolve().parent / "cases"
BASELINE_PATH = Path(__file__).resolve().parent / "baseline.json"

BASELINE_VERSION = 2
VERDICT_RANK = {"misroute": 0, "clarification": 0, "router-error": 0, "unevaluated": 1, "correct": 2}


def _ensure_repo_on_path() -> None:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))


def _ensure_real_frontmatter():
    """Undo the lightweight `frontmatter` stub some unit tests install.

    ../tests/roo/test_agent_routing.py does sys.modules.setdefault("frontmatter",
    SimpleNamespace(...)) so it can import the agent without the dependency.
    When the eval runs in the same pytest session we need the real library to
    load SKILL.md files.
    """
    stub = sys.modules.get("frontmatter")
    if stub is not None and not getattr(stub, "__file__", None):
        sys.modules.pop("frontmatter")
    real = importlib.import_module("frontmatter")
    loader_mod = sys.modules.get("roo.skills.loader")
    if loader_mod is not None:
        loader_mod.frontmatter = real
    return real


@dataclass
class RoutingCase:
    id: str
    text: str
    expect_skill: Optional[str]  # None means "no skill / general chat"
    expect_action: Optional[str] = None
    expect_params: Dict[str, Any] = field(default_factory=dict)
    channel: Optional[str] = None
    thread: Dict[str, Any] = field(default_factory=dict)
    files: bool = False
    tags: List[str] = field(default_factory=list)


@dataclass
class Prediction:
    layer: str
    skill: Optional[str]
    action: Optional[str] = None
    params: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CaseResult:
    case: RoutingCase
    prediction: Prediction
    verdict: str
    action_verdict: Optional[str] = None  # "correct" | "wrong" | None (unchecked)
    mismatches: Tuple[str, ...] = ()


def load_cases(cases_dir: Path = CASES_DIR) -> List[RoutingCase]:
    cases: List[RoutingCase] = []
    seen_ids = set()
    for path in sorted(cases_dir.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        if not isinstance(raw, list):
            raise ValueError(f"{path.name}: top level must be a list of cases")
        for entry in raw:
            case_id = entry.get("id")
            if not case_id:
                raise ValueError(f"{path.name}: case missing 'id': {entry}")
            if case_id in seen_ids:
                raise ValueError(f"duplicate case id: {case_id}")
            seen_ids.add(case_id)
            expect = entry.get("expect") or {}
            if "skill" not in expect:
                raise ValueError(f"{case_id}: expect.skill is required (use 'none')")
            expected_skill = expect["skill"]
            if expected_skill in (None, "none", "null"):
                expected_skill = None
            cases.append(
                RoutingCase(
                    id=case_id,
                    text=str(entry.get("text") or ""),
                    expect_skill=expected_skill,
                    expect_action=expect.get("action"),
                    expect_params=dict(expect.get("params_subset") or {}),
                    channel=entry.get("channel"),
                    thread=dict(entry.get("thread") or {}),
                    files=bool(entry.get("files")),
                    tags=list(entry.get("tags") or []),
                )
            )
    if not cases:
        raise ValueError(f"no cases found in {cases_dir}")
    return cases


def build_agent():
    """Build a RooAgent with the real skill catalog but no Slack/executor wiring."""
    _ensure_repo_on_path()
    _ensure_real_frontmatter()
    from roo.agent import RooAgent
    from roo.skills.loader import load_skills

    agent = object.__new__(RooAgent)
    with redirect_stdout(io.StringIO()):
        agent.skills = load_skills(REPO_ROOT / "skills")
    agent.skill_executor = None
    agent._thread_skill_context = {}
    if not agent.skills:
        raise RuntimeError(f"no skills loaded from {REPO_ROOT / 'skills'}")
    return agent


def validate_cases(cases: List[RoutingCase], agent) -> None:
    known = {skill.name for skill in agent.skills}
    for case in cases:
        if case.expect_skill is not None and case.expect_skill not in known:
            raise ValueError(
                f"{case.id}: expected skill '{case.expect_skill}' is not a loaded skill "
                f"(known: {sorted(known)})"
            )


def _clean(text: str) -> str:
    """Mirror RooAgent._clean_mention minus the bot-mention strip."""
    from roo.content_intent import normalize_slack_text

    return " ".join(normalize_slack_text(text).split()).strip()


def _thread_context(case: RoutingCase) -> Optional[Dict[str, Any]]:
    if not case.thread:
        return None
    return {
        "skill_name": case.thread.get("last_skill"),
        "domain": case.thread.get("domain"),
        "workflow": case.thread.get("workflow"),
        "active_job_id": case.thread.get("job_id"),
        "updated_at": datetime.now(timezone.utc),
    }


def predict_deterministic(agent, case: RoutingCase) -> Prediction:
    """Replay the only deterministic layer left: the exact-match fast path."""
    clean = _clean(case.text)
    fast_action = agent._match_fast_path(clean)
    if fast_action:
        return Prediction(layer="fast", skill="mlai-points", action=fast_action)
    return Prediction(layer="v2-pending", skill=None)


async def _predict_v2_async(agent, case: RoutingCase) -> Prediction:
    """Router v2: fast path stays in front; everything else is one tool call."""
    from roo import router as router_v2

    clean = _clean(case.text)
    fast_action = agent._match_fast_path(clean)
    if fast_action:
        return Prediction(layer="fast", skill="mlai-points", action=fast_action)

    decision = await router_v2.route(
        clean,
        skills=agent.skills,
        channel_name=case.channel,
        thread_history=[],
        thread_hint=_thread_context(case),
        file_names=["attached-file"] if case.files else None,
    )
    if decision.source == "error":
        return Prediction(layer="v2-error", skill=None)
    if decision.is_clarification:
        return Prediction(layer="v2-clarify", skill=None)
    if decision.skill:
        return Prediction(
            layer="v2", skill=decision.skill, action=decision.action, params=decision.params
        )
    return Prediction(layer="v2-chat", skill=None)


def _same_parameter_value(actual: Any, expected: Any) -> bool:
    """Compare JSON values recursively without treating booleans as numbers."""
    if isinstance(expected, dict):
        return (
            isinstance(actual, dict) and actual.keys() == expected.keys()
            and all(_same_parameter_value(actual[key], value) for key, value in expected.items())
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list) and len(actual) == len(expected)
            and all(_same_parameter_value(item, value) for item, value in zip(actual, expected))
        )
    return actual == expected and isinstance(actual, bool) == isinstance(expected, bool)


def score(case: RoutingCase, prediction: Prediction) -> CaseResult:
    if prediction.layer == "v2-pending":
        return CaseResult(case, prediction, "unevaluated")
    if prediction.layer == "v2-error":
        return CaseResult(case, prediction, "router-error")
    if prediction.layer == "v2-clarify":
        return CaseResult(case, prediction, "clarification")
    if case.expect_skill != prediction.skill:
        return CaseResult(case, prediction, "misroute", mismatches=("skill",))
    if prediction.skill is None:
        verdict = "correct" if prediction.layer == "v2-chat" else "misroute"
        return CaseResult(case, prediction, verdict)

    mismatches = []
    if case.expect_action is not None and prediction.action != case.expect_action:
        mismatches.append("action")
    params = prediction.params or {}
    for key, expected in case.expect_params.items():
        if key not in params or not _same_parameter_value(params[key], expected):
            mismatches.append(key)

    action_verdict = None
    if case.expect_action is not None or case.expect_params:
        action_verdict = "wrong" if mismatches else "correct"
    return CaseResult(
        case, prediction, "misroute" if mismatches else "correct", action_verdict, tuple(mismatches),
    )


def run_eval(
    mode: str = "deterministic",
    tag_filter: Optional[str] = None,
    concurrency: int = 8,
) -> List[CaseResult]:
    agent = build_agent()
    cases = load_cases()
    validate_cases(cases, agent)
    if tag_filter:
        cases = [case for case in cases if tag_filter in case.tags]
        if not cases:
            raise ValueError(f"no cases match tag '{tag_filter}'")

    results: List[CaseResult] = []
    if mode == "deterministic":
        for case in cases:
            results.append(score(case, predict_deterministic(agent, case)))
        return results

    if mode == "v2":
        import os

        os.environ.setdefault("SLACK_BOT_TOKEN", "xoxb-routing-eval-dummy")
        os.environ.setdefault("SLACK_SIGNING_SECRET", "routing-eval-dummy")

        total = len(cases)
        progress = {"done": 0}
        semaphore = asyncio.Semaphore(max(1, concurrency))

        async def _run_case(case: RoutingCase) -> CaseResult:
            async with semaphore:
                prediction = await _predict_v2_async(agent, case)
            result = score(case, prediction)
            progress["done"] += 1
            print(
                f"  [{progress['done']:>3}/{total}] {result.verdict:<15} "
                f"{result.prediction.layer:<12} {case.id}",
                flush=True,
            )
            return result

        async def _run() -> List[CaseResult]:
            return list(await asyncio.gather(*(_run_case(case) for case in cases)))

        return asyncio.run(_run())

    raise ValueError(f"unknown mode: {mode}")


def summarize(results: List[CaseResult]) -> Dict[str, Any]:
    counts: Dict[str, int] = {key: 0 for key in VERDICT_RANK}
    by_skill: Dict[str, Dict[str, int]] = {}
    action_checked = 0
    action_correct = 0
    for result in results:
        counts[result.verdict] += 1
        expected = result.case.expect_skill or "none"
        bucket = by_skill.setdefault(expected, {key: 0 for key in VERDICT_RANK})
        bucket[result.verdict] += 1
        if result.action_verdict is not None:
            action_checked += 1
            if result.action_verdict == "correct":
                action_correct += 1
    return {
        "total": len(results),
        "evaluated": len(results) - counts["unevaluated"],
        "unevaluated": counts["unevaluated"],
        "counts": counts,
        "by_expected_skill": by_skill,
        "action": {"checked": action_checked, "correct": action_correct},
    }


def report(results: List[CaseResult], *, verbose: bool = False) -> str:
    summary = summarize(results)
    lines: List[str] = []
    counts = summary["counts"]
    evaluated = summary["evaluated"]
    lines.append(
        f"cases={summary['total']}  evaluated={evaluated}  unevaluated={summary['unevaluated']}  "
        f"correct={counts['correct']}  misroute={counts['misroute']}  "
        f"clarification={counts['clarification']}  router-error={counts['router-error']}"
    )
    if evaluated:
        lines.append(f"accuracy={counts['correct']}/{evaluated} ({100.0 * counts['correct'] / evaluated:.1f}%)")
    action = summary["action"]
    if action["checked"]:
        lines.append(f"action-and-params={action['correct']}/{action['checked']} among matching skills")

    failures = [result for result in results if VERDICT_RANK[result.verdict] == 0]
    if failures:
        lines.append("\nEVALUATED FAILURES:")
        for result in failures:
            case, prediction = result.case, result.prediction
            fields = f" mismatches={', '.join(result.mismatches)}" if result.mismatches else ""
            lines.append(
                f"  {case.id} [{result.verdict}] got {prediction.layer}: "
                f"{prediction.skill or 'none'} {prediction.action or ''} {prediction.params!r}. "
                f"Expected {case.expect_skill or 'chat'} {case.expect_action or ''} {case.expect_params!r}.{fields}"
            )

    if verbose and summary["unevaluated"]:
        lines.append("\nUNEVALUATED (require the v2 router):")
        for result in results:
            if result.verdict == "unevaluated":
                lines.append(f"  {result.case.id}: {result.case.text[:60]!r}")

    lines.append("\nPer expected skill (correct/misroute/clarification/router-error/unevaluated):")
    for skill_name, bucket in sorted(summary["by_expected_skill"].items()):
        lines.append(
            f"  {skill_name:<24} {bucket['correct']:>3} / {bucket['misroute']:>3} "
            f"/ {bucket['clarification']:>3} / {bucket['router-error']:>3} / {bucket['unevaluated']:>3}"
        )
    return "\n".join(lines)


def to_baseline(results: List[CaseResult], mode: str) -> Dict[str, Any]:
    summary = summarize(results)
    return {
        "version": BASELINE_VERSION,
        "mode": mode,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "evaluated": summary["evaluated"],
        "unevaluated": summary["unevaluated"],
        "counts": summary["counts"],
        "action": summary["action"],
        "cases": {
            result.case.id: {
                "verdict": result.verdict,
                "layer": result.prediction.layer,
                "skill": result.prediction.skill,
                "action": result.prediction.action,
                **({"mismatches": list(result.mismatches)} if result.mismatches else {}),
            }
            for result in results
        },
    }


def load_baseline(path: Path = BASELINE_PATH) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def compare_to_baseline(
    results: List[CaseResult], baseline: Dict[str, Any]
) -> Tuple[List[str], List[str]]:
    """Return (regressions, improvements) as human-readable strings."""
    if baseline.get("version") != BASELINE_VERSION:
        raise ValueError("Routing baseline uses an incompatible scoring contract. Review and regenerate it.")
    baseline_cases = baseline.get("cases")
    if not isinstance(baseline_cases, dict) or not baseline_cases:
        raise ValueError("Routing baseline must contain case results")
    counts = dict.fromkeys(VERDICT_RANK, 0)
    for case_id, entry in baseline_cases.items():
        verdict = entry.get("verdict") if isinstance(entry, dict) else None
        if not isinstance(verdict, str) or verdict not in VERDICT_RANK:
            raise ValueError(f"Routing baseline case {case_id!r} has an invalid verdict")
        counts[verdict] += 1
    if counts != baseline.get("counts"):
        raise ValueError("Routing baseline counts do not match its case results")

    current_ids = {result.case.id for result in results}
    regressions = [f"{case_id}: missing from the current eval cases"
                   for case_id in sorted(baseline_cases.keys() - current_ids)]
    improvements: List[str] = []
    for result in results:
        previous = baseline_cases.get(result.case.id)
        if not previous:
            continue  # new case — no baseline yet
        old_rank = VERDICT_RANK[previous["verdict"]]
        new_rank = VERDICT_RANK[result.verdict]
        if new_rank < old_rank:
            regressions.append(
                f"{result.case.id}: {previous.get('verdict')} -> {result.verdict} "
                f"(now {result.prediction.layer} -> {result.prediction.skill})"
            )
        elif new_rank > old_rank:
            improvements.append(f"{result.case.id}: {previous.get('verdict')} -> {result.verdict}")
    return regressions, improvements
