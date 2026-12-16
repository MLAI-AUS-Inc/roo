"""Offline calibration for one private jury snapshot. Never contacts Slack or a model."""

from itertools import combinations
import json
from math import sqrt
from pathlib import Path
from statistics import mean
import sys


def _fit(rows, width):
    """Estimate shared taste with partial pooling for judge bias, spread and meme effect."""
    columns = [[] for _ in range(width)]
    for j, row in enumerate(rows):
        for i, value in row.items():
            columns[i].append((j, value))

    centre = mean(x for row in rows for x in row.values())
    effects = [0.0] * width
    # Alternate a regularised judge offset, a shrunk scale and a meme effect.
    # Use one neutral vote for severity, six for spread and five for meme
    # appeal. This keeps a two-vote judge’s ordering informative and bounds
    # the influence of a flat or very short ballot on scale.
    for _ in range(40):
        offsets = [
            sum(x - centre - effects[i] for i, x in row.items()) / (len(row) + 1)
            for row in rows
        ]
        scales = [
            sqrt((sum((x - centre - offsets[j]) ** 2 for x in row.values())
                  + 6 * 2.3**2) / (len(row) + 6)) / 2.3
            for j, row in enumerate(rows)
        ]
        effects = [
            sum((x - centre - offsets[j]) / scales[j] for j, x in col) / (len(col) + 5)
            for col in columns
        ]
        centre = mean(
            x - offsets[j] - effects[i] * scales[j]
            for j, row in enumerate(rows) for i, x in row.items()
        )
    return centre, effects


def calibrate(snapshot):
    names, ballots = snapshot["memes"], snapshot["rows"]
    if (not isinstance(names, list) or not names or not all(type(x) is str and x for x in names)
            or len(set(names)) != len(names) or not isinstance(ballots, list)):
        raise ValueError("Expected unique meme labels and ballots")
    width = len(names)
    rows = []
    for ballot in ballots:
        if not isinstance(ballot, list) or len(ballot) != width or any(
            x is not None and (type(x) is not int or not 0 <= x <= 10) for x in ballot
        ):
            raise ValueError("Invalid ballot")
        # Null means unseen. Zero is an explicit skip. Neither is a score.
        row = {i: value for i, value in enumerate(ballot) if value}
        if row:
            rows.append(row)
    if len(rows) < 2:
        raise ValueError("At least two scoring ballots required")

    centre, effects = _fit(rows, width)
    lows, highs = effects.copy(), effects.copy()
    wins = [0.0, 0.0]
    squared = [0.0, 0.0]
    pairs = predictions = 0
    for j, held in enumerate(rows):
        train = rows[:j] + rows[j+1:]
        base, fold = _fit(train, width)
        lows = list(map(min, lows, fold))
        highs = list(map(max, highs, fold))
        # Compare both methods on the same memes seen by other judges.
        seen = {i for row in train for i in row}
        overlap = sorted(held.keys() & seen)
        raw = {i: mean(r[i] for r in train if i in r) for i in overlap}
        adjusted = {i: base + fold[i] for i in overlap}
        predictions += len(overlap)
        for k, scores in enumerate((raw, adjusted)):
            squared[k] += sum((scores[i] - held[i]) ** 2 for i in overlap)
        for a, b in combinations(overlap, 2):
            if held[a] == held[b]:
                continue
            pairs += 1
            for k, scores in enumerate((raw, adjusted)):
                gap = (held[a] - held[b]) * (scores[a] - scores[b])
                wins[k] += 0.5 if abs(gap) < 1e-9 else float(gap > 0)

    items = {}
    for i, name in enumerate(names):
        values = [r[i] for r in rows if i in r]
        if values:
            items[name] = dict(n=len(values), raw=mean(values), estimate=centre + effects[i],
                               low_effect=lows[i], high_effect=highs[i])
    # Require support from at least six ballots and a stable direction even
    # when the single most influential ballot is left out.
    supported = [k for k, x in items.items() if x["n"] >= 6]
    stronger = sorted((k for k in supported if items[k]["low_effect"] > 0),
                      key=lambda k: -items[k]["low_effect"])[:4]
    weaker = sorted((k for k in supported if items[k]["high_effect"] < 0),
                    key=lambda k: items[k]["high_effect"])[:4]
    return dict(
        ratings=sum(map(len, rows)), scoring_ballots=len(rows), skips=sum(b.count(0) for b in ballots),
        centre=centre, items=items, stronger=stronger, weaker=weaker,
        pairs=pairs, predictions=predictions,
        pair_accuracy=[w / pairs if pairs else None for w in wins],
        rmse=[sqrt(s / predictions) if predictions else None for s in squared],
    )


if __name__ == "__main__":
    print(json.dumps(calibrate(json.loads(Path(sys.argv[1]).read_text())), indent=2, allow_nan=False))
