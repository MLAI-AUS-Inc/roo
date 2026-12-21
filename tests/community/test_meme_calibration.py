"""Synthetic ballots only. No jury connection or real imagery."""

import json
import pytest

from scripts.calibrate_meme_jury import calibrate


def snapshot(*rows):
    return {"memes": ["one", "two", "three"], "rows": list(rows)}


def test_sparse_ballots_preserve_skips_and_hide_voter_data():
    result = calibrate(snapshot([1, None, 0], [0, None, None], [9, None, 3]))
    assert result["ratings"] == 3 and result["skips"] == 2
    assert result["scoring_ballots"] == 2
    assert "two" not in result["items"]
    assert result["items"]["one"]["raw"] == 5
    assert result["predictions"] == 2
    assert result["pair_accuracy"] == [None, None]
    assert not result["stronger"] and not result["weaker"]
    assert "rows" not in json.dumps(result, allow_nan=False)


def test_overlap_corrects_for_judge_severity_and_does_not_reward_volume():
    # Tough judges prefer one to the shared reference. Generous judges
    # rate two below the reference despite giving two a higher raw mean.
    ballots = [[5, None, 2], [None, 7, 10]] * 6
    result = calibrate(snapshot(*ballots))
    first, second = (result["items"][k] for k in ("one", "two"))
    assert first["raw"] < second["raw"]
    assert first["estimate"] > second["estimate"]
    assert result["stronger"][0] == "one" and result["weaker"][0] == "two"
    assert result["pairs"] == 12
    assert result["pair_accuracy"][1] > result["pair_accuracy"][0]


def test_flat_ballots_and_one_outlier_do_not_create_stable_examples():
    ballots = [[5, 5, 5]] * 8
    flat = calibrate(snapshot(*ballots))
    assert flat["pairs"] == 0 and flat["rmse"] == [0, 0]
    result = calibrate(snapshot(*ballots, [10, 1, 5]))
    assert not result["stronger"] and not result["weaker"]
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("row", [[10, 1], [10, 1, False], [0, 11, 1], [1, -1, 0], [1, 2.5, 3]])
def test_invalid_ballots_rejected(row):
    with pytest.raises(ValueError):
        calibrate(snapshot([4, 4, 6], [7, 3, 5], row))
