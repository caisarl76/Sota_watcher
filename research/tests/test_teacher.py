from research.teacher import run_one

from .fakes import fake_run, fake_run_final, fake_run_ok

OUT = {"labels": {}, "missing_from_bundle": []}


def test_cli_failure_is_missing(tmp_path):
    r = run_one("T-bundle-G", "s1", "anonymized", {}, "p", {}, "r1", run=fake_run(returncode=1, stdout=""), runs_dir=tmp_path)
    assert r["output"] is None and r["error"]


def test_forms_are_separate_runs(tmp_path):
    fr = fake_run_final(OUT)
    run_one("T-bundle-G", "s1", "anonymized", {}, "p", {}, "r1", run=fr, runs_dir=tmp_path)
    run_one("T-bundle-G", "s1", "original", {}, "p", {}, "r1", run=fr, runs_dir=tmp_path)
    r = run_one("T-bundle-G", "s1", "original", {}, "p", {}, "r1", run=fr, runs_dir=tmp_path)   # 같은 키 → 건너뜀
    assert fr.calls == 2 and r["output"] == OUT and r["started_at"]


def test_changed_bundle_is_new_run(tmp_path):
    fr = fake_run_final(OUT)
    run_one("T-bundle-G", "s1", "anonymized", {"bundle.json": b'{"t":"soon"}'}, "p", {}, "r1", run=fr, runs_dir=tmp_path)
    run_one("T-bundle-G", "s1", "anonymized", {"bundle.json": b'{"t":"out"}'}, "p", {}, "r1", run=fr, runs_dir=tmp_path)
    assert fr.calls == 2
    assert len(list((tmp_path / "r1" / "s1.anonymized").glob("*.jsonl"))) == 2


def test_non_json_and_missing_required_are_missing(tmp_path):
    bad = fake_run(stdout='{"type":"item.completed","item":{"type":"agent_message","text":"hello"}}\n')
    assert run_one("T-bundle-G", "s2", "original", {}, "p", {}, "r", run=bad, runs_dir=tmp_path)["output"] is None
    r = run_one("T-bundle-G", "s3", "original", {}, "p", {"required": ["labels"]}, "r", run=fake_run_final({"x": 1}), runs_dir=tmp_path)
    assert r["output"] is None and "labels" in r["error"]


def test_recorded_failure_is_rerun(tmp_path):
    fr = fake_run_final({"x": 1})
    sch = {"required": ["labels"]}
    for _ in range(2):
        r = run_one("T-bundle-G", "s4", "original", {}, "p", sch, "r", run=fr, runs_dir=tmp_path)
        assert r["output"] is None
    assert fr.calls == 2
