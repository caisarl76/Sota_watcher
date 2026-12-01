"""Task 12: executor 평가. 작은 가짜 데이터셋(대상 4개: build live/historical, test live/historical), 모델 2개.
Genon 은 respx 로 가짜 응답을 준다 (실제 genon.call 경로, 예산 장부 포함)."""
import json
from pathlib import Path

import httpx
import pytest
import yaml

from research import dataset, evaluate, genon, prompts
from research.anonymize import anonymize
from research.budget import Budget
from research.evaluate import (adjudication_sheet, build_jobs, patch_round, report, run_jobs,
                               start_or_resume_test)
from research.types import CATEGORIES

from .fakes import final_event

# t01 build live, t02 build historical, t03 test live, t04 test historical (dataset.split_of 로 확인)
TARGETS = [
    {"id": "t01", "kind": "live", "names": {"org": ["acme"], "repo": ["alpha"]}, "as_of": ["2026-03-02T00:00:00Z"]},
    {"id": "t02", "kind": "historical", "names": {"org": ["bolt"], "repo": ["beta"]},
     "as_of": ["2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"]},
    {"id": "t03", "kind": "live", "names": {"org": ["cove"], "repo": ["gamma"]}, "as_of": ["2026-03-02T00:00:00Z"]},
    {"id": "t04", "kind": "historical", "names": {"org": ["dune"], "repo": ["delta"]},
     "as_of": ["2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"]},
]


class FakeGenon:
    """genon ENDPOINT 의 가짜. log 에는 끝까지 돌아온 호출만 (model, prompt, task, ok) 로 남는다."""

    def __init__(self):
        self.log, self.seen, self.fail_first_of, self.interrupt_after, self.calls = [], [], set(), None, 0
        self.fail_status = 500
        self.fail_first_if = lambda model, prompt, task: False
        self._order: list = []

    @property
    def n(self):
        return len(self.log)

    def reset_interrupt(self):
        self.interrupt_after = None

    def __call__(self, request):
        body = json.loads(request.content)
        prompt, model = body["messages"][0]["content"], body["model"]
        task = "state" if "labels" in body["response_format"]["json_schema"]["schema"]["required"] else "change"
        self.calls += 1
        if self.interrupt_after is not None and self.calls > self.interrupt_after:
            raise KeyboardInterrupt
        ident = (model, prompt)
        first = ident not in self._order
        if first:
            self._order.append(ident)
        fail = first and (self._order.index(ident) in self.fail_first_of or self.fail_first_if(model, prompt, task))
        self.seen.append(prompt)
        self.log.append((model, prompt, task, not fail))
        if fail:
            return httpx.Response(self.fail_status, json={"error": "boom"})
        out = ({"labels": {c: {"status": "released", "confidence": 0.9, "evidence": []} for c in CATEGORIES}}
               if task == "state" else
               {"changes": {c: "unchanged" for c in CATEGORIES}, "docs_only": True, "summary": "s"})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(out)}}],
                                         "usage": {"cost": 0.0001}})


_FAKE: FakeGenon


def _item(i, text):
    return {"id": f"github.readme[{i}]", "source": "github", "kind": "readme", "evidence_type": "server",
            "available_since": "2026-02-01T00:00:00+00:00", "url": "https://github.com/x/y", "data": {"text": text}}


def _write_bundles(bdir: Path, targets):
    bdir.mkdir(parents=True, exist_ok=True)
    for sid, t, a in dataset.samples(targets):
        n = t.names
        items = [_item(0, f"{n['org'][0]}/{n['repo'][0]} readme at {a:%m}\nline two"),
                 {**_item(1, ""), "kind": "tree", "id": "github.tree", "data": {"paths": ["a.py", f"x{a:%m}.py"]}}]
        full = {"sample_id": sid, "target_id": t.id, "as_of": a.isoformat(), "form": "original",
                "items": items, "truncated": {}}
        for form in ("full", "original"):
            (bdir / f"{sid}.{form}.json").write_text(json.dumps(full))
        if t.kind == "historical":
            anonymize(full, n, out_dir=bdir)


def _labels(targets):
    states = {}
    for sid, t, _ in dataset.samples(targets):
        cells = {c: {"status": "not_released"} for c in CATEGORIES}
        cells["model_release"] = {"status": "released", "evidence": [{"type": "server", "url": "u", "at": "2026-02-01"}]}
        cells["demo_space"] = {"status": "unclear"}
        states[sid] = cells
    changes = {f"{p}->{c}": {"changes": {k: "unchanged" for k in CATEGORIES}, "docs_only": True, "summary": "s"}
               for p, c in dataset.pairs(targets)}
    return {"states": states, "changes": changes}


@pytest.fixture(autouse=True)
def ds(tmp_path, monkeypatch, http):
    global _FAKE
    d = tmp_path / "ds"
    d.mkdir()
    (d / "targets.yaml").write_text(yaml.safe_dump(TARGETS))
    ts = dataset.load_targets(d / "targets.yaml")
    assert [dataset.split_of(t.id) for t in ts] == ["build", "build", "test", "test"]
    _write_bundles(d / "bundles", ts)
    (d / "labels_v1.yaml").write_text(yaml.safe_dump(_labels(ts), allow_unicode=True))
    dataset.freeze(d / "labels_v1.yaml", ts)
    sk = d / "skills" / "release-state"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text("---\nname: release-state\n---\n- 공통 절차 [trace: r1/x/T-bundle-C.a.b]\n")
    for m in ("haiku", "sonnet"):
        (sk / f"{m}.md").write_text(f"- {m} 절차 v0\n")
    for name, val in (("TARGETS", d / "targets.yaml"), ("LABELS", d / "labels_v1.yaml"), ("BUNDLES", d / "bundles"),
                      ("SKILLS", sk), ("RUNS", d / "runs"), ("EXEC_MODELS", ("haiku", "sonnet"))):
        monkeypatch.setattr(evaluate, name, val)
    monkeypatch.setenv("GENON_API_KEY", "test-key")
    _FAKE = FakeGenon()
    for sid, form in dataset.main_keys(ts):
        _teacher_run(sid, form, "T-bundle-C", "not_released")  # build 셋에서 더 높다 (정답 대부분 not_released)
        _teacher_run(sid, form, "T-bundle-G", "released")
    http.post(genon.ENDPOINT).mock(side_effect=lambda req: _FAKE(req))
    return d


# --- 브리프의 헬퍼 ---

def count_calls(monkeypatch):
    return _FAKE


capture_prompts = count_calls


def fake_client(monkeypatch, fail_first_of=frozenset(), interrupt_after=None):
    _FAKE.fail_first_of, _FAKE.interrupt_after = set(fail_first_of), interrupt_after
    return _FAKE


def budget(tmp_path):
    return Budget(tmp_path / "budget.jsonl")


def write_skill(model, text):
    (evaluate.SKILLS / f"{model}.md").write_text(text)


def _sample(split, kind):
    ts = dataset.load_targets(evaluate.TARGETS)
    return next(s for s, t, _ in dataset.samples(ts) if dataset.split_of(t.id) == split and t.kind == kind)


def test_sample_bundle(form):
    return evaluate.BUNDLES / f"{_sample('test', 'historical')}.{form}.json"


test_sample_bundle.__test__ = False  # pytest 가 테스트로 모으지 않게


def build_sample_bundle(form):
    return evaluate.BUNDLES / f"{_sample('build', 'historical')}.{form}.json"


def edit_one_evidence_line(path: Path) -> str:
    b = json.loads(path.read_text())
    b["items"][0]["data"]["text"] += "\nedited"
    path.write_text(json.dumps(b))
    return b["sample_id"]


def gold_prev_state_json():
    lab = dataset.load_frozen(evaluate.LABELS)
    prev = dataset.pairs(dataset.load_targets(evaluate.TARGETS))[0][0]  # build 쌍이 먼저 (t02)
    return prompts._dump({c: v["status"] for c, v in lab["states"][prev].items()})


def no_job_succeeded_twice(log):
    ok = [(m, p) for m, p, _, good in log if good]
    return len(ok) == len(set(ok))


def _first_flags(log):
    seen, flags = set(), []
    for m, p, _, _ in log:
        flags.append((m, p) not in seen)
        seen.add((m, p))
    return flags


def last_first_attempt_index(log):
    return max(i for i, f in enumerate(_first_flags(log)) if f)


def first_retry_index(log):
    return min(i for i, f in enumerate(_first_flags(log)) if not f)


def models_in(log):
    keys = {v: k for k, v in genon.MODELS.items()}
    return [keys[m] for m, *_ in log]


def tasks_in(log):
    return [t for _, _, t, _ in log]


def labels_two_cells():
    return {"states": {"s1": {"model_release": {"status": "released"}, "inference_code": {"status": "not_released"}}}}


def preds_disagree_on_first():
    return {"s1": {"model_release": "not_released", "inference_code": "not_released"}}


# --- 브리프의 9개 테스트 ---

def test_eval_skips_done(tmp_path, monkeypatch):
    calls = count_calls(monkeypatch)
    run_jobs(build_jobs("card", "haiku"), "build", budget(tmp_path), tmp_path)
    run_jobs(build_jobs("card", "haiku"), "build", budget(tmp_path), tmp_path)
    assert calls.n == len(build_jobs("card", "haiku"))


def test_new_skill_version_is_new_job(tmp_path, monkeypatch):
    calls = count_calls(monkeypatch)
    write_skill("haiku", "v1 절차"); run_jobs(build_jobs("card+model", "haiku"), "build", budget(tmp_path), tmp_path)
    write_skill("haiku", "v2 절차"); run_jobs(build_jobs("card+model", "haiku"), "build", budget(tmp_path), tmp_path)
    assert calls.n == 2 * len(build_jobs("card+model", "haiku"))


def test_test_resume_no_duplicates_first_attempts_first(tmp_path, monkeypatch):
    log = fake_client(monkeypatch, fail_first_of={0, 3}, interrupt_after=5)   # 두 모델, 상태+변경
    with pytest.raises(KeyboardInterrupt):
        run_jobs(start_or_resume_test(tmp_path), "test", budget(tmp_path), tmp_path)
    log.reset_interrupt()
    res = run_jobs(start_or_resume_test(tmp_path), "test", budget(tmp_path), tmp_path)
    log = log.log
    assert no_job_succeeded_twice(log)
    assert last_first_attempt_index(log) < first_retry_index(log)
    assert set(models_in(log)) == {"haiku", "sonnet"} and {"state", "change"} <= set(tasks_in(log))
    assert all(v is not None for v in res.values())  # 재시도까지 끝나면 모든 job 에 결과 (병합 포함)
    assert sum(j.task == "change_e2e" for j in start_or_resume_test(tmp_path)) == 2


def test_changed_inputs_refuse_new_test(tmp_path, monkeypatch):
    start_or_resume_test(tmp_path)
    write_skill("haiku", "바뀐 절차")
    with pytest.raises(RuntimeError):
        start_or_resume_test(tmp_path)


def test_bundle_edit_refuses_test_resume(tmp_path, monkeypatch):
    start_or_resume_test(tmp_path)
    edit_one_evidence_line(test_sample_bundle(form="anonymized"))   # 같은 sample_id, 증거 한 줄만 변경
    with pytest.raises(RuntimeError):
        start_or_resume_test(tmp_path)


def test_bundle_edit_is_new_build_job(tmp_path, monkeypatch):
    calls = count_calls(monkeypatch)
    jobs1 = build_jobs("card", "haiku"); run_jobs(jobs1, "build", budget(tmp_path), tmp_path)
    sid = edit_one_evidence_line(build_sample_bundle(form="anonymized"))
    jobs2 = build_jobs("card", "haiku"); run_jobs(jobs2, "build", budget(tmp_path), tmp_path)
    changed = {j.id for j in jobs2} - {j.id for j in jobs1}
    assert changed and all(sid in i for i in changed)            # 바뀐 샘플의 job 만 새 id
    assert calls.n == len(jobs1) + len(changed)                  # 이전 예측을 재사용하지 않음


def test_change_uses_label_v1_prev_state(tmp_path, monkeypatch):
    seen = capture_prompts(monkeypatch).seen
    run_jobs([j for j in build_jobs("card", "haiku") if j.task == "change"], "build", budget(tmp_path), tmp_path)
    assert gold_prev_state_json() in seen[0]


def test_patch_round_limit():
    with pytest.raises(ValueError):
        patch_round("haiku", 4)


def test_adjudication_sheet_is_blind():
    (evaluate.BUNDLES / "s1.original.json").write_text(json.dumps({"items": [_item(0, "x")]}))
    sheet = adjudication_sheet(labels_two_cells(), [preds_disagree_on_first()], seed=0)
    assert {"status", "pred", "disagree", "gold"}.isdisjoint(set().union(*[r.keys() for r in sheet]))
    assert ("s1", "model_release") in {(r["sample_id"], r["category"]) for r in sheet}


# --- change_e2e, 보고, 패치 회차 ---

def test_e2e_uses_predicted_prev_state_and_refuses_changed_dep(tmp_path, monkeypatch):
    jobs = start_or_resume_test(tmp_path)
    run_jobs(jobs, "test", budget(tmp_path), tmp_path)
    e2e = next(j for j in jobs if j.task == "change_e2e" and j.model == "haiku")
    dep = next(j for j in jobs if j.id == e2e.depends_on)
    assert (dep.task, dep.cond, dep.model, dep.form) == ("state", "card+model", "haiku", "anonymized")
    assert e2e.key.startswith(dep.key + "->")
    rec = json.loads(evaluate.pred_path(e2e, "test", tmp_path).read_text())
    assert rec["prev_state_hash"] == prompts.input_hash({c: "released" for c in CATEGORIES})
    p = evaluate.pred_path(dep, "test", tmp_path)
    d = json.loads(p.read_text())
    d["output"]["labels"]["dataset"]["status"] = "unclear"
    p.write_text(json.dumps(d))
    with pytest.raises(RuntimeError, match="change_e2e prev_state changed"):
        run_jobs(jobs, "test", budget(tmp_path), tmp_path)


def test_build_job_with_bundle_edited_after_planning_is_refused(tmp_path, monkeypatch):
    jobs = build_jobs("card", "haiku")
    edit_one_evidence_line(build_sample_bundle(form="anonymized"))
    with pytest.raises(RuntimeError, match="inputs changed"):
        run_jobs(jobs, "build", budget(tmp_path), tmp_path)


def _teacher_run(sid, form, cond, status, run_id="r1"):
    files = {"task_card.md": prompts.card_text().encode(),
             "bundle.json": (evaluate.BUNDLES / f"{sid}.{form}.json").read_bytes()}
    p = evaluate.RUNS / run_id / f"{sid}.{form}" / f"{cond}.abcd1234.{prompts.input_hash(files)}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    out = {"labels": {c: {"status": status, "confidence": 1, "evidence": []} for c in CATEGORIES},
           "missing_from_bundle": []}
    p.write_text("".join(json.dumps(e) + "\n" for e in final_event(True, out)))
    p.with_suffix(".meta.json").write_text(json.dumps({"error": None, "started_at": "a", "finished_at": "b"}))


def test_report_baseline_teacher_and_tables(tmp_path, monkeypatch):
    ts = dataset.load_targets(evaluate.TARGETS)
    jobs = start_or_resume_test(tmp_path)
    man = json.loads((tmp_path / "test_manifest.json").read_text())
    assert man["baseline_teacher"] == "T-bundle-C"
    assert {"labels_v1_sha256", "skills", "card_sha256", "teacher_test_files"} <= set(man)
    run_jobs(jobs, "test", budget(tmp_path), tmp_path)
    text = report(tmp_path).read_text()
    assert "미실시" in text and "card+model" in text and "T-bundle-C" in text
    assert "익명화" in text and "end-to-end" in text
    assert (tmp_path / "adjudication_sheet.json").exists()
    sid = dataset.main_keys(ts, "test")[0][0]
    (evaluate.LABELS.with_name("labels_v2.yaml")).write_text(
        yaml.safe_dump({"states": {sid: {"model_release": {"status": "not_released"}}}}))
    text = report(tmp_path).read_text()
    assert "미실시" not in text and "라벨 v2" in text


def test_patch_round_runs_card_model_build_and_records(tmp_path, monkeypatch):
    calls = count_calls(monkeypatch)
    s = patch_round("haiku", 1, budget=budget(tmp_path), out_dir=tmp_path)
    assert calls.n == len(build_jobs("card+model", "haiku")) and s["round"] == 1
    rows = [json.loads(x) for x in (tmp_path / "patch_rounds.jsonl").read_text().splitlines()]
    assert rows[-1]["model"] == "haiku" and "S" in rows[-1]


def test_cli_eval_commands_help():
    from typer.testing import CliRunner

    from research.cli import app
    for cmd in ("eval-build", "eval-test", "report"):
        r = CliRunner().invoke(app, [cmd, "--help"])
        assert r.exit_code == 0, r.output


# --- fix round 1 ---

def test_no_baseline_teacher_refuses_new_test(tmp_path, monkeypatch, ds):
    import shutil
    shutil.rmtree(evaluate.RUNS)
    with pytest.raises(RuntimeError, match="baseline teacher"):
        start_or_resume_test(tmp_path)
    assert not (tmp_path / "test_manifest.json").exists()
    assert start_or_resume_test(tmp_path, allow_no_baseline=True)
    assert json.loads((tmp_path / "test_manifest.json").read_text())["baseline_teacher"] is None


def test_report_refuses_changed_teacher_predictions(tmp_path, monkeypatch):
    jobs = start_or_resume_test(tmp_path)
    run_jobs(jobs, "test", budget(tmp_path), tmp_path)
    sid, form = dataset.main_keys(dataset.load_targets(evaluate.TARGETS), "test")[0]
    _teacher_run(sid, form, "T-bundle-C", "released")  # 같은 파일을 다른 판정으로 덮어씀
    with pytest.raises(RuntimeError, match="baseline teacher predictions changed"):
        report(tmp_path)


def test_report_uses_frozen_teacher_files(tmp_path, monkeypatch):
    jobs = start_or_resume_test(tmp_path)
    run_jobs(jobs, "test", budget(tmp_path), tmp_path)
    sid, form = dataset.main_keys(dataset.load_targets(evaluate.TARGETS), "test")[0]
    _teacher_run(sid, form, "T-bundle-C", "released", run_id="r2")  # 나중에 생긴 궤적은 무시
    assert "| teacher | T-bundle-C | 0.750" in report(tmp_path).read_text()


@pytest.mark.parametrize("leftover", ["preds", "state"])
def test_results_without_manifest_refuse_new_test(tmp_path, monkeypatch, leftover):
    if leftover == "preds":
        (tmp_path / "preds" / "test").mkdir(parents=True)
    else:
        (tmp_path / "test_state.jsonl").write_text("")
    with pytest.raises(RuntimeError, match="without test_manifest"):
        start_or_resume_test(tmp_path)


def test_late_e2e_runs_in_same_invocation(tmp_path, monkeypatch):
    jobs = start_or_resume_test(tmp_path)
    dep = next(j for j in jobs if j.task == "change_e2e" and j.model == "haiku").depends_on
    prev = dep.split("/")[-1].split(".")[0]
    _FAKE.fail_first_if = lambda model, prompt, task: (
        task == "state" and "haiku 절차" in prompt and '"form":"anonymized"' in prompt and f'"sample_id":"{prev}"' in prompt)
    res = run_jobs(jobs, "test", budget(tmp_path), tmp_path)
    assert sum(not ok for *_, ok in _FAKE.log) == 1   # 선행 상태 job 이 첫 시도에서 실패
    assert all(v is not None for v in res.values())    # 재시도로 생긴 선행 예측의 e2e 도 같은 실행에서 돈다


def test_build_budget_exceeded_propagates_and_cli_exits_1(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from research.budget import BudgetExceeded
    from research.cli import app
    tiny = lambda: Budget(tmp_path / "b.jsonl", cap_usd=33.0, test_reserve_usd=33.0)  # build 한도 0
    with pytest.raises(BudgetExceeded):
        run_jobs(build_jobs("card", "haiku"), "build", tiny(), tmp_path)
    monkeypatch.setattr(evaluate, "OUT", tmp_path)
    monkeypatch.setattr(evaluate, "budget", tiny)
    r = CliRunner().invoke(app, ["eval-build", "--cond", "card", "--model", "haiku"])
    assert r.exit_code == 1 and "budget exceeded" in r.output
    assert not (tmp_path / "build").exists() and _FAKE.n == 0


def test_genon_unavailable_stops_without_recording_and_resumes(tmp_path, monkeypatch):
    from research.genon import GenonUnavailable
    _FAKE.fail_status, _FAKE.fail_first_if = 401, lambda *a: True   # 키 만료: 모든 첫 호출이 401
    with pytest.raises(GenonUnavailable):
        run_jobs(start_or_resume_test(tmp_path), "test", budget(tmp_path), tmp_path)
    rows = [json.loads(x) for x in (tmp_path / "test_state.jsonl").read_text().splitlines()]
    assert _FAKE.n == 5 and len(rows) == 4 and not any(r["ok"] for r in rows)  # 다섯 번째는 시도로 기록하지 않는다
    _FAKE.fail_first_if = lambda *a: False
    res = run_jobs(start_or_resume_test(tmp_path), "test", budget(tmp_path), tmp_path)  # 나중에 다시 실행하면 이어서 끝난다
    assert all(v is not None for v in res.values())


def test_genon_unavailable_cli_exits_1(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from research.cli import app
    _FAKE.fail_status, _FAKE.fail_first_if = 503, lambda *a: True
    monkeypatch.setattr(evaluate, "OUT", tmp_path)
    monkeypatch.setattr(evaluate, "budget", lambda: budget(tmp_path))
    r = CliRunner().invoke(app, ["eval-test"])
    assert r.exit_code == 1 and "Genon unavailable" in r.output and _FAKE.n == 5
    monkeypatch.setattr(genon, "UNAVAILABLE_AFTER", 3)  # build 셋 job 은 4개뿐
    r = CliRunner().invoke(app, ["eval-build", "--cond", "card", "--model", "haiku"])
    assert r.exit_code == 1 and "Genon unavailable" in r.output and _FAKE.n == 8
    assert not (tmp_path / "build").exists()
