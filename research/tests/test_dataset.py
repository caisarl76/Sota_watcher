import pytest
import yaml

from research.dataset import (aux_keys, freeze, load_frozen, load_targets, main_keys, pairs,
                              split_of, split_report, validate_labels)
from research.types import CATEGORIES

TS = "2026-01-01T00:00:00Z"


def write_targets(tmp_path, rows):
    p = tmp_path / "targets.yaml"
    p.write_text(yaml.safe_dump(rows))
    return p


def one_target():
    return [load_targets_rows([{"id": "t1", "kind": "live", "as_of": ["2026-03-02T00:00:00Z"]}])][0]


def load_targets_rows(rows):
    import tempfile, pathlib
    d = pathlib.Path(tempfile.mkdtemp())
    return load_targets(write_targets(d, rows))


def _state(status="not_released", evidence=()):
    return {c: {"status": status, "evidence": list(evidence)} for c in CATEGORIES}


def labels_with(status, evidence):
    return {"states": {"t1@20260302T0000": _state(status, evidence)}, "changes": {}}


def write_valid_labels(tmp_path):
    write_targets(tmp_path, [{"id": "t1", "kind": "live", "as_of": ["2026-03-02T00:00:00Z"]}])
    p = tmp_path / "labels_v1.yaml"
    p.write_text(yaml.safe_dump(labels_with("not_released", [])))
    return p


def test_pairs_consecutive_historical_only(tmp_path):
    ts = load_targets(write_targets(tmp_path, [
        {"id": "h1", "kind": "historical", "as_of": ["2026-01-02T00:00:00Z", "2026-02-02T00:00:00Z", "2026-03-02T00:00:00Z"]},
        {"id": "l1", "kind": "live", "as_of": ["2026-12-01T09:00:00Z"]}]))
    assert pairs(ts) == [("h1@20260102T0000", "h1@20260202T0000"), ("h1@20260202T0000", "h1@20260302T0000")]


def test_split_is_deterministic_and_by_target():
    assert split_of("t01") == split_of("t01")
    got = {split_of(f"t{i:02d}") for i in range(40)}
    assert got == {"build", "test"}


def test_validate_rejects_author_only_evidence():
    errs = validate_labels(labels_with(status="released", evidence=[{"url": "u", "type": "author", "at": TS}]), one_target())
    assert any("author" in e for e in errs)


def test_validate_other_errors():
    t = one_target()
    assert validate_labels(labels_with("released", []), t)  # no evidence
    assert validate_labels({"states": {}, "changes": {}}, t)  # missing sample
    assert validate_labels(labels_with("maybe", []), t)  # unknown value
    ok = [{"url": "u", "type": "server", "at": TS}]
    assert validate_labels(labels_with("released", ok), t) == []


def test_main_keys_one_form_per_sample(tmp_path):
    ts = load_targets(write_targets(tmp_path, [
        {"id": "h1", "kind": "historical", "as_of": ["2026-01-02T00:00:00Z"]},
        {"id": "l1", "kind": "live", "as_of": ["2026-12-01T09:00:00Z"]}]))
    assert sorted(main_keys(ts)) == [("h1@20260102T0000", "anonymized"), ("l1@20261201T0900", "original")]
    assert [k for k in aux_keys(ts) if k[1] != "original"] == []


def test_frozen_labels_detect_edit(tmp_path):
    p = write_valid_labels(tmp_path)
    freeze(p)
    assert load_frozen(p)["changes"] == {}
    p.write_text(p.read_text() + "\n# edit\n")
    with pytest.raises(RuntimeError):
        load_frozen(p)


def test_freeze_rejects_invalid_labels(tmp_path):
    p = write_valid_labels(tmp_path)
    p.write_text(yaml.safe_dump(labels_with("released", [])))
    with pytest.raises(ValueError):
        freeze(p)
    assert not (tmp_path / "labels_v1.lock").exists()


def test_split_report_counts_test_released():
    rows = [{"id": f"t{i:02d}", "kind": "live", "as_of": [TS]} for i in range(20)]
    ts = load_targets_rows(rows)
    ev = [{"url": "u", "type": "server", "at": TS}]
    labels = {"states": {f"t{i:02d}@20260101T0000": _state("released", ev) for i in range(20)}, "changes": {}}
    rep = split_report(labels, ts)
    assert rep["model_release"] == rep["inference_code"] == sum(split_of(t.id) == "test" for t in ts)


def test_target_id_must_not_contain_names(tmp_path):
    rows = [{"id": "t01-Qwen", "kind": "live", "names": {"org": ["qwen", ""], "repo": "r"}, "as_of": [TS]}]
    with pytest.raises(ValueError, match="t01-Qwen"):
        load_targets(write_targets(tmp_path, rows))
    rows[0]["id"] = "t01r"  # 3자 미만 이름("r")은 검사하지 않는다
    assert load_targets(write_targets(tmp_path, rows))[0].id == "t01r"
