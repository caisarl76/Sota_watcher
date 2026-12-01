import math

import pytest

from research.metrics import (S, change_metrics, cluster_bootstrap, excluded_unclear_count, false_positive_rate,
                              gap_closure, missing_count, release_recall, state_cells, unclear_rate)


def test_unclear_pred_is_miss_not_fp():
    cells = [("t1", "model_release", "released", "unclear"), ("t1", "dataset", "not_released", "unclear")]
    assert release_recall(cells) == 0.0 and false_positive_rate(cells) == 0.0 and unclear_rate(cells) == 1.0


def test_missing_counts_wrong():
    assert S([("t1", "model_release", "released", None)]) == 0.0


def test_gap_closure_na_when_no_lead():
    assert gap_closure(0.80, 0.85, 0.81) is None
    assert gap_closure(0.60, 0.70, 0.80) == pytest.approx(0.5)


def test_bootstrap_resamples_targets_not_cells():
    cells = {"x": [("t1", "c", "released", "released")] * 100 + [("t2", "c", "released", "not_released")]}
    pt, lo, hi = cluster_bootstrap(cells, lambda d: S(d["x"]), n=500)
    assert lo < 0.05 and hi == 1.0
    assert cluster_bootstrap(cells, lambda d: S(d["x"]), n=50, seed=3) == cluster_bootstrap(cells, lambda d: S(d["x"]), n=50, seed=3)


def test_docs_only_fp():
    unch = {c: "unchanged" for c in ("model_release", "inference_code", "training_code", "dataset", "demo_space")}
    labels = {"states": {}, "changes": {
        "p1": {"changes": unch, "docs_only": True, "summary": ""},
        "p2": {"changes": unch, "docs_only": True, "summary": ""},
        "p3": {"changes": {**unch, "model_release": "updated"}, "docs_only": False, "summary": ""}}}
    preds = {"p1": {"changes": {**unch, "dataset": "added"}},   # false positive
             "p2": {"changes": unch},                           # correct
             "p3": {"changes": {**unch, "model_release": "updated"}}}
    m = change_metrics(labels, preds, ["p1", "p2", "p3"])
    assert m["docs_only_fp"] == 0.5
    assert m["updated_recall"] == 1.0
    assert m["missing"] == 0
    assert change_metrics(labels, {"p1": None}, ["p1", "p2"])["missing"] == 2
    assert m["cell_accuracy"] == pytest.approx(14 / 15)
    assert math.isnan(change_metrics(labels, preds, ["p3"])["docs_only_fp"])  # empty denominator -> nan


def test_state_cells_and_empty_denominators():
    labels = {"states": {"t1@20260101T0000": {"model_release": {"status": "released"},
                                              "dataset": {"status": "unclear"}}}, "changes": {}}
    sid = "t1@20260101T0000"
    cells = state_cells(labels, {sid: {"model_release": "released", "dataset": "released"}}, [sid])
    assert cells == [("t1", "model_release", "released", "released")]
    assert excluded_unclear_count(labels, [sid]) == 1
    assert state_cells(labels, {sid: None}, [sid]) == [("t1", "model_release", "released", None)]
    assert missing_count(state_cells(labels, {}, [sid])) == 1
    assert math.isnan(false_positive_rate(cells))


def test_bootstrap_point_na_gives_nan_bounds():
    cells = {"x": [("t1", "c", "released", "released")]}
    pt, lo, hi = cluster_bootstrap(cells, lambda d: None, n=20)
    assert pt is None and math.isnan(lo) and math.isnan(hi)


def test_bootstrap_mostly_undefined_gives_nan_bounds():
    cells = {"x": [("t1", "c", "released", "released")] * 3 + [("t2", "c", "released", "not_released")]}
    # undefined whenever t2 is not drawn (prob 1/4 of resamples with 2 targets -> 25% undefined > 5%)
    stat = lambda d: S(d["x"]) if any(c[0] == "t2" for c in d["x"]) else None
    pt, lo, hi = cluster_bootstrap(cells, stat, n=200)
    assert pt == 0.75 and math.isnan(lo) and math.isnan(hi)


def test_bootstrap_is_paired():
    cells = {"a": [("t1", "c", "released", "released"), ("t2", "c", "released", "not_released")],
             "b": [("t1", "c", "released", "released"), ("t2", "c", "released", "not_released")]}
    assert cluster_bootstrap(cells, lambda d: S(d["a"]) - S(d["b"]), n=100) == (0.0, 0.0, 0.0)
