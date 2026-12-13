"""Convert the local HTML review's JSONL export to a restricted aggregate profile."""

from collections import Counter
import json
from pathlib import Path
import sys

# Descriptive style labels on the synthetic candidates, never on members.
TRAITS = {
    "visual": "02 06 07 10 16 18 20 21 H01 H04 H12",
    "local": "03 08 10 11 16 H04 H05",
    "reversal": "01 04 06 08 09 17 H01 H06 H08",
    "wordplay": "05 07 11 12 19 H02 H07",
    "consequence": "01 02 04 06 08 11 16 17 21 H03 H05 H12",
}


def aggregate(path):
    fixture = json.loads(Path(__file__).with_name("recorded.json").read_text(encoding="utf-8"))
    known = {case["id"]: case for case in fixture["cases"] if case["line"]}
    fresh = json.loads(Path(__file__).with_name("heldout.json").read_text(encoding="utf-8"))
    known.update({case["id"]: case for case in fresh["cases"] if case["line"]})
    choices = {}
    with Path(path).open("rb") as source:
        for raw in source:
            if len(raw) > 8192:
                raise ValueError("oversized rating")
            row = json.loads(raw)
            if (
                not isinstance(row, dict)
                or set(row) != {"trial", "id", "thread", "line", "preference"}
                or row["trial"] != "community-roo-20261213"
                or not isinstance(row["id"], str)
                or row["id"] not in known
                or row["id"] in choices
                or row["preference"] not in ("line", "silence")
                or any(row[k] != known[row["id"]][k] for k in ("thread", "line"))
            ):
                raise ValueError("unknown, changed or duplicate rating")
            choices[row["id"]] = row["preference"]
    if not choices:
        raise ValueError("no votes")
    profile = {}
    for trait, keys in TRAITS.items():
        votes = Counter(choices[k] for k in keys.split() if k in choices)
        profile[trait] = [votes["line"], votes["silence"]]
    return profile


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Pass one local roo-judgements.jsonl file")
    print(json.dumps(aggregate(sys.argv[1]), sort_keys=True))
