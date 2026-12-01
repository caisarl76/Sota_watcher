import pytest
from types import SimpleNamespace

from research import compile_skill
from research.compile_skill import check_citations, check_memorization, compiler_files, select_traces
from research.traces import Trace

from .fakes import fake_run_final


def trace(sid, status="released", tid=None):
    final = {"labels": {c: {"status": status} for c in ("model_release", "inference_code", "training_code", "dataset", "demo_space")}}
    return Trace(tid or f"r1/{sid}.anonymized/T-bundle-C.aaaa.bbbb", "T-bundle-C", sid, [], final)


def labels_all_match(*sids):
    return {"states": {s: {c: {"status": "released"} for c in ("model_release", "inference_code", "training_code", "dataset", "demo_space")}
                       for s in sids}}


def target(**names):
    return SimpleNamespace(id="t1", urls={}, names=names)


def test_select_traces_build_only():
    m, c = select_traces([trace("t_build@x"), trace("t_test@y")], labels_all_match("t_build@x", "t_test@y"),
                         lambda t: "build" if t == "t_build" else "test")
    assert [t.sample_id for t in m + c] == ["t_build@x"]


def test_select_traces_mismatch_is_contrast_unclear_ignored():
    lab = labels_all_match("a@1", "b@1")
    lab["states"]["b@1"]["dataset"]["status"] = "unclear"
    m, c = select_traces([trace("a@1", "not_released"), trace("b@1")], lab, lambda t: "build")
    assert [t.sample_id for t in m] == ["b@1"] and [t.sample_id for t in c] == ["a@1"]


def test_compiler_files_have_no_test_material():
    m, c = select_traces([trace("t_build@x"), trace("t_test@y")], labels_all_match("t_build@x", "t_test@y"),
                         lambda t: "build" if t == "t_build" else "test")
    files = compiler_files(m, c, labels_all_match("t_build@x", "t_test@y"))
    blob = b"".join(files.values()).decode()
    assert "t_test" not in blob and "t_build@x" in blob and "compiler.md" in files


def test_citation_check_flags_uncited_line():
    md = "- 릴리스 asset 시각을 본다 [trace: r1/s1/T-bundle-G]\n- README 를 믿지 않는다\n"
    assert check_citations(md, {"r1/s1/T-bundle-G"}) == ["- README 를 믿지 않는다"]
    assert check_citations("1. 가 [trace: nope]\n", {"x"}) == ["1. 가 [trace: nope]"]


def test_memorization_check_case_insensitive():
    assert check_memorization("check OpenOrg/Foo first", [target(org=["openorg"], repo=["foo"])])
    assert check_memorization("see github.com/zzz/qqq", [target(org=["openorg"])]) != []
    assert check_memorization("generic procedure", [target(org=["openorg"], title="Paper Title")]) == []


def test_run_rejects_bad_output(tmp_path, monkeypatch):
    out = {"skill_md": "- 근거 없는 줄\n", "rules_candidates_yaml": "rules: []\n"}
    monkeypatch.setattr(compile_skill, "_inputs", lambda run_id: ([trace("a@1")], [], labels_all_match("a@1"), []))
    with pytest.raises(SystemExit) as e:
        compile_skill.run("r1", runner=fake_run_final(out), out_root=tmp_path)
    assert e.value.code == 1
    assert (tmp_path / "skills/release-state/SKILL.rejected.md").exists()
    assert not (tmp_path / "skills/release-state/SKILL.md").exists()
    assert not (tmp_path / "skills/release-state/SKILL.draft.md").exists()


def test_run_accepts_clean_output(tmp_path, monkeypatch):
    t = trace("a@1")
    out = {"skill_md": f"- 시각을 본다 [trace: {t.trace_id}]\n", "rules_candidates_yaml": "rules: []\n"}
    monkeypatch.setattr(compile_skill, "_inputs", lambda run_id: ([t], [], labels_all_match("a@1"), []))
    p = compile_skill.run("r1", runner=fake_run_final(out), out_root=tmp_path)
    assert p == tmp_path / "skills/release-state/SKILL.draft.md"  # 사람이 검토 후 SKILL.md 로 올린다
    assert p.read_text() == out["skill_md"] and (tmp_path / "out/rules_candidates.yaml").exists()
    assert not (tmp_path / "skills/release-state/SKILL.md").exists()


def test_memorization_catches_name_before_korean_particle():
    assert check_memorization("OpenOrg의 README 를 본다", [target(org=["OpenOrg"])]) == ["OpenOrg"]


def change_trace(pid, changes):
    return Trace(f"r1/{pid}.anonymized/T-bundle-C.aaaa.bbbb", "T-bundle-C", pid, [], {"changes": changes})


def test_select_traces_change_pairs_and_missing_labels():
    cats = ("model_release", "inference_code", "training_code", "dataset", "demo_space")
    lab = {"changes": {"a@1->a@2": {"changes": {c: "unchanged" for c in cats}}}}
    good = change_trace("a@1->a@2", {c: "unchanged" for c in cats})
    bad = change_trace("a@1->a@2", {**{c: "unchanged" for c in cats}, "dataset": "added"})
    nolabel = change_trace("a@2->a@3", {c: "unchanged" for c in cats})
    test_split = change_trace("t_test@1->t_test@2", {c: "unchanged" for c in cats})
    m, c = select_traces([good, bad, nolabel, test_split, trace("zz@1")], lab, lambda t: "test" if t == "t_test" else "build")
    assert m == [good] and c == [bad]


def test_rejection_saves_rules_candidates(tmp_path, monkeypatch):
    out = {"skill_md": "- 근거 없는 줄\n", "rules_candidates_yaml": "rules: []\n"}
    monkeypatch.setattr(compile_skill, "_inputs", lambda run_id: ([trace("a@1")], [], labels_all_match("a@1"), []))
    with pytest.raises(SystemExit):
        compile_skill.run("r1", runner=fake_run_final(out), out_root=tmp_path)
    assert (tmp_path / "skills/release-state/rules_candidates.rejected.yaml").read_text() == "rules: []\n"


def test_cli_compile_requires_frozen_condition(monkeypatch):
    from typer.testing import CliRunner

    from research import sandbox
    from research.cli import app
    called = []
    monkeypatch.setattr(compile_skill, "run", lambda run_id: called.append(run_id))
    monkeypatch.setattr(sandbox, "conditions", lambda: {"C-compile": {"cli": "claude"}})
    r = CliRunner().invoke(app, ["compile", "--run-id", "r1"])
    assert r.exit_code == 1 and "not frozen" in r.output and called == []
    monkeypatch.setattr(sandbox, "conditions", lambda: {"C-compile": {"cli": "claude", "frozen": "2026-12-01"}})
    assert CliRunner().invoke(app, ["compile", "--run-id", "r1"]).exit_code == 0 and called == ["r1"]
