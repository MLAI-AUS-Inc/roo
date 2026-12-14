#!/usr/bin/env python3
"""Run the routing eval.

Usage (from roo-standalone/):
    .venv/bin/python ../tests/evals/run_routing_eval.py                      # deterministic, report
    .venv/bin/python ../tests/evals/run_routing_eval.py --verbose            # + unevaluated cases
    .venv/bin/python ../tests/evals/run_routing_eval.py --check              # fail on baseline regression
    .venv/bin/python ../tests/evals/run_routing_eval.py --write-baseline     # record current results
    .venv/bin/python ../tests/evals/run_routing_eval.py --mode v2            # the real router (live LLM)
    .venv/bin/python ../tests/evals/run_routing_eval.py --filter blessed     # only cases with a tag
    .venv/bin/python ../tests/evals/run_routing_eval.py --json out.json      # machine-readable results

Modes:
  deterministic (default)  hermetic; fast-path-only (the regex funnel was
                           deleted in Phase 3 — everything else is the router)
  v2                       fast path + the LLM tool-calling router for every
                           case (needs OPENAI_API_KEY; Slack vars are dummied)
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roo-standalone"))

from tests.evals.routing import runner


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["deterministic", "v2"], default="deterministic")
    parser.add_argument(
        "--concurrency",
        type=int,
        default=8,
        help="parallel LLM calls in v2 mode (default 8)",
    )
    parser.add_argument("--filter", dest="tag_filter", help="only run cases with this tag")
    parser.add_argument("--verbose", action="store_true", help="also list unevaluated cases")
    parser.add_argument("--json", dest="json_path", help="write per-case results to a JSON file")
    baseline_options = parser.add_mutually_exclusive_group()
    baseline_options.add_argument(
        "--write-baseline",
        action="store_true",
        help=f"write results to {runner.BASELINE_PATH.name} (commit this)",
    )
    baseline_options.add_argument(
        "--check",
        action="store_true",
        help="require a comparable baseline and exit non-zero on any per-case regression",
    )
    args = parser.parse_args(argv)
    if args.tag_filter and (args.check or args.write_baseline):
        parser.error("baseline operations require an unfiltered routing eval")
    if args.write_baseline and args.mode != "deterministic":
        parser.error("the committed baseline is deterministic; export live results with --json")
    if args.json_path and Path(args.json_path).resolve() == runner.BASELINE_PATH.resolve():
        parser.error("use --write-baseline to update the committed baseline")

    baseline = None if args.write_baseline or args.tag_filter else runner.load_baseline()
    if args.check and (baseline is None or baseline.get("mode") != args.mode):
        parser.error("--check requires a baseline generated in the requested mode")

    results = runner.run_eval(
        mode=args.mode, tag_filter=args.tag_filter, concurrency=args.concurrency
    )
    print(runner.report(results, verbose=args.verbose))

    if args.json_path:
        Path(args.json_path).write_text(json.dumps(runner.to_baseline(results, args.mode), indent=2))
        print(f"\nwrote {args.json_path}")

    if args.write_baseline:
        runner.BASELINE_PATH.write_text(json.dumps(runner.to_baseline(results, args.mode), indent=2) + "\n")
        print(f"\nwrote baseline: {runner.BASELINE_PATH}")
        return 0

    if baseline is not None and baseline.get("mode") != args.mode:
        print(
            f"\n(baseline is {baseline.get('mode')}-mode; skipping comparison for a "
            f"{args.mode} run — improvements/regressions across modes are not meaningful)"
        )
        baseline = None
    if baseline is not None:
        try:
            regressions, improvements = runner.compare_to_baseline(results, baseline)
        except ValueError as exc:
            parser.error(str(exc))
        if improvements:
            print(f"\nimprovements vs baseline ({len(improvements)}):")
            for line in improvements:
                print(f"  {line}")
        if regressions:
            print(f"\nREGRESSIONS vs baseline ({len(regressions)}):")
            for line in regressions:
                print(f"  {line}")
            if args.check:
                return 1
        elif args.check:
            print("\nno regressions vs baseline")

    return 0


if __name__ == "__main__":
    sys.exit(main())
