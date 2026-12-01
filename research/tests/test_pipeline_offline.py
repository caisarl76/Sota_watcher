"""Task 14: 오프라인 연결 검증. 실제 함수(build_bundle → anonymize → freeze → build_jobs/run_jobs →
start_or_resume_test → 중단·재개 → report)를 이어서 돌린다. 가짜는 GitHub/Wayback(respx)과 Genon 뿐."""
import json
import re

import httpx
import pytest
import yaml

from release_watcher.collectors.base import make_client
from research import dataset, evaluate
from research.anonymize import anonymize
from research.budget import Budget
from research.bundle import build_bundle
from research.evaluate import CONDS, build_jobs, pred_path, report, run_jobs, start_or_resume_test
from research.types import CATEGORIES

from .test_bundle_historical import wayback
from .test_evaluate import FakeGenon, _labels, _teacher_run, no_job_succeeded_twice

# split_of: t01·t02 build, t03·t04 test (test_evaluate 와 같은 id). 이름은 다른 글자와 겹치지 않게 고른다.
TARGETS = [
    {"id": "t01", "kind": "live", "urls": {"github": "https://github.com/acmezz/alphaqq"},
     "names": {"org": ["acmezz"], "repo": ["alphaqq"]}, "as_of": ["2026-03-02T00:00:00Z"]},
    {"id": "t02", "kind": "historical", "urls": {"github": "https://github.com/zorbix/quantelo"},
     "names": {"org": ["zorbix"], "repo": ["quantelo"]}, "as_of": ["2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"]},
    {"id": "t03", "kind": "live", "urls": {"github": "https://github.com/covexx/gammaqq"},
     "names": {"org": ["covexx"], "repo": ["gammaqq"]}, "as_of": ["2026-03-02T00:00:00Z"]},
    {"id": "t04", "kind": "historical", "urls": {"github": "https://github.com/dunexx/deltaqq"},
     "names": {"org": ["dunexx"], "repo": ["deltaqq"]}, "as_of": ["2026-03-01T00:00:00Z", "2026-04-01T00:00:00Z"]},
]
MODELS = ("haiku", "sonnet")
GH = re.compile(r"https://api\.github\.com/repos/([^/]+)/([^/?]+)(/[^?]*)?")


def fake_github(request: httpx.Request) -> httpx.Response:
    """모든 레포가 같은 이력: 1/1 생성, 1/15 첫 star(공개), 3/15 릴리스 v1 + asset (과거 쌍에서 '추가')."""
    o, r, rest = GH.match(str(request.url)).groups()
    rest = rest or ""
    asset = {"name": "w.safetensors", "size": 10, "created_at": "2026-03-15T00:00:00Z",
             "browser_download_url": f"https://github.com/{o}/{r}/releases/download/v1/w.safetensors"}
    routes = {
        "": {"created_at": "2026-01-01T00:00:00Z", "default_branch": "main"},
        "/stargazers": [{"starred_at": "2026-01-15T00:00:00Z"}],
        "/forks": [],
        "/releases": [{"tag_name": "v1", "name": "v1", "html_url": f"https://github.com/{o}/{r}/releases/tag/v1",
                       "published_at": "2026-03-15T00:00:00Z", "draft": False, "assets": [asset]}],
        "/tags": [{"name": "v1"}],
        "/git/trees/main": {"tree": [{"path": "infer.py", "type": "blob"}]},
        "/commits": [{"sha": "abc", "html_url": "u",
                      "commit": {"message": f"init {r}", "author": {"date": "2026-01-02T00:00:00Z"}}}],
    }
    if rest == "/readme":
        return httpx.Response(200, text=f"# {r} by {o}")
    if rest in routes:
        return httpx.Response(200, json=routes[rest])
    return httpx.Response(404)


@pytest.fixture
def pipeline(tmp_path, monkeypatch, http):
    """실제 수집 함수로 묶음을 만들고 라벨을 잠근 데이터셋. 반환: (fake genon, out_dir, targets)."""
    d = tmp_path / "ds"
    d.mkdir()
    (d / "targets.yaml").write_text(yaml.safe_dump(TARGETS))
    ts = dataset.load_targets(d / "targets.yaml")
    assert [dataset.split_of(t.id) for t in ts] == ["build", "build", "test", "test"]
    http.route(host="api.github.com").mock(side_effect=fake_github)
    wayback(http)  # 보존 기록 없음 → 과거 트리·README 없음, 공개 근거는 첫 star
    bundles = d / "bundles"
    client = make_client()
    for sid, t, a in dataset.samples(ts):
        build_bundle(t, a, t.kind, out_dir=bundles, client=client)
        if t.kind == "historical":
            anonymize(json.loads((bundles / f"{sid}.full.json").read_text()), t.names, out_dir=bundles)
    (d / "labels_v1.yaml").write_text(yaml.safe_dump(_labels(ts), allow_unicode=True))
    dataset.freeze(d / "labels_v1.yaml", ts)
    sk = d / "skills" / "release-state"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text("---\nname: release-state\n---\n- 공통 절차 [trace: r1/x/T-bundle-C.a.b]\n")
    for m in MODELS:
        (sk / f"{m}.md").write_text(f"- {m} 절차\n")
    for name, val in (("TARGETS", d / "targets.yaml"), ("LABELS", d / "labels_v1.yaml"), ("BUNDLES", bundles),
                      ("SKILLS", sk), ("RUNS", d / "runs"), ("EXEC_MODELS", MODELS)):
        monkeypatch.setattr(evaluate, name, val)
    monkeypatch.setenv("GENON_API_KEY", "test-key")
    for sid, form in dataset.main_keys(ts):
        _teacher_run(sid, form, "T-bundle-C", "not_released")
        _teacher_run(sid, form, "T-bundle-G", "released")
    fake = FakeGenon()
    http.post(evaluate.genon.ENDPOINT).mock(side_effect=lambda req: fake(req))
    out = tmp_path / "out"
    return fake, out, ts


def _run_build(out):
    for cond in CONDS:
        for m in MODELS:
            run_jobs(build_jobs(cond, m), "build", Budget(out / "budget.jsonl"), out)


def _run_test_with_interrupt(fake, out, after=5):
    fake.interrupt_after = fake.calls + after
    with pytest.raises(KeyboardInterrupt):
        run_jobs(start_or_resume_test(out), "test", Budget(out / "budget.jsonl"), out)
    fake.reset_interrupt()
    return run_jobs(start_or_resume_test(out), "test", Budget(out / "budget.jsonl"), out)


def test_pipeline_offline(pipeline):
    fake, out, ts = pipeline
    bundles = evaluate.BUNDLES
    # 묶음: 과거 쌍의 cur 에만 3/15 릴리스가 있고, 익명형에는 실제 이름이 없다
    prev_sid, cur_sid = dataset.pairs(ts)[0]
    assert "w.safetensors" not in (bundles / f"{prev_sid}.anonymized.json").read_text()
    assert "w.safetensors" in (bundles / f"{cur_sid}.anonymized.json").read_text()

    _run_build(out)
    res = _run_test_with_interrupt(fake, out)
    report(out)

    assert (out / "results.md").exists()
    assert no_job_succeeded_twice(fake.log)
    # 결과 파일 경로 = Job.id 이고, 다시 계획해도 같은 job (해시가 디스크 묶음과 일치) → 재개가 거부되지 않는다
    jobs = start_or_resume_test(out)
    assert all(pred_path(j, "test", out).exists() and res[j.id] is not None for j in jobs)
    # 변경 프롬프트는 실제 묶음에서 계산한 diff 를 받는다 (추가된 asset)
    assert any("w.safetensors" in p and "## 이전 상태" in p for p in fake.seen)
    # build 셋 과거 대상(익명형만)의 실제 이름은 어떤 프롬프트에도 없다
    assert not any(re.search("zorbix|quantelo", p, re.I) for p in fake.seen)
    # 결과표 칸 수 = 라벨 칸 수 (정답 unclear 제외), 응답 없음 0
    test_main = [s for s, _ in dataset.main_keys(ts, "test")]
    n_cells = len(test_main) * (len(CATEGORIES) - 1)  # _labels: demo_space 만 unclear
    md = (out / "results.md").read_text()
    rows = [ln for ln in md.splitlines() if ln.startswith(("| card", "| card+shared", "| card+model"))
            and f"{n_cells}/2" in ln]
    assert len(rows) == len(CONDS) * len(MODELS)
    assert all(f"| 0 | {n_cells}/2 |" in r for r in rows)

    p = bundles / f"{test_main[-1]}.anonymized.json"   # 같은 sample_id, 증거 한 줄만 바꾼다
    b = json.loads(p.read_text())
    b["items"][0]["data"]["edited"] = "one line"
    p.write_text(json.dumps(b))
    with pytest.raises(RuntimeError):
        start_or_resume_test(out)


def test_e2e_refuses_changed_prev_prediction(pipeline):
    fake, out, ts = pipeline
    _run_test_with_interrupt(fake, out)
    man = json.loads((out / "test_manifest.json").read_text())
    e2e = next(j for j in man["jobs"] if j["task"] == "change_e2e")
    dep = pred_path(e2e["depends_on"], "test", out)
    rec = json.loads(dep.read_text())
    rec["output"]["labels"]["model_release"]["status"] = "not_released"   # 선행 상태 예측 내용만 바꾼다
    dep.write_text(json.dumps(rec))
    with pytest.raises(RuntimeError, match="prev_state changed"):
        run_jobs(start_or_resume_test(out), "test", Budget(out / "budget.jsonl"), out)
