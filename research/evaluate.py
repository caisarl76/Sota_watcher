"""§7.4 executor 평가, §8 보고, §5.4 재판정 시트.

실행 키: Job.id 에 과제·조건·모델·prompt_hash·샘플(쌍)·형태·input_hash 가 모두 들어간다. 결과 파일은
`{out}/preds/{phase}/{Job.id}.json` 이고 성공한 호출만 쓴다. 같은 id 의 파일이 있을 때만 호출을 건너뛴다.
경로는 모듈 상수다 (테스트는 monkeypatch 로 바꾼다). 함수 안에서 호출 시점에 읽는다.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml

from . import dataset, genon, prompts
from . import metrics as M
from .anonymize import anonymize_diff
from .budget import Budget, run_ordered
from .bundle_diff import bundle_diff
from .sandbox import final_json, parse_events
from .types import CATEGORIES

TARGETS = Path("research/dataset/targets.yaml")
LABELS = Path("research/dataset/labels_v1.yaml")
BUNDLES = Path("research/dataset/bundles")
SKILLS = Path("research/skills/release-state")
RUNS = Path("research/runs")
OUT = Path("research/out")
EXEC_MODELS = tuple(genon.MODELS)
CONDS = ("card", "card+shared", "card+model")
TEACHERS = ("T-bundle-C", "T-bundle-G")  # 동점이면 앞쪽
MAX_PATCH_ROUNDS = 3
BOOT_N = 2000
_CITE = re.compile(r"[ \t]*\[trace:[^\]]*\]")
_FRONT = re.compile(r"\A---\n.*?\n---\n", re.S)


def _tid(sid_or_pair: str) -> str:
    return sid_or_pair.split("@", 1)[0]


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def budget() -> Budget:
    return Budget(OUT / "genon_budget.jsonl")


def procedure_for(cond: str, model_key: str) -> str | None:
    """스킬 파일의 절차 본문. YAML 앞머리와 `[trace: …]` 근거 표시는 뺀다 (사람 검토용이고 executor 는 궤적을 못 본다)."""
    if cond == "card":
        return None
    if cond == "card+shared":
        path = SKILLS / "SKILL.md"
    elif cond == "card+model":
        path = SKILLS / f"{model_key}.md"
    else:
        raise ValueError(f"unknown condition {cond!r}")
    return _CITE.sub("", _FRONT.sub("", path.read_text(encoding="utf-8"))).strip()


@dataclass(frozen=True)
class Job:
    task: Literal["state", "change", "change_e2e"]
    cond: str
    model: str
    key: str  # sample_id 또는 "prev->cur"
    form: str
    prompt_hash: str
    input_hash: str
    depends_on: str | None = None  # change_e2e: prev_state 를 주는 상태 job 의 id

    @property
    def id(self) -> str:
        return f"{self.task}/{self.cond}/{self.model}/{self.prompt_hash}/{self.key}.{self.form}.{self.input_hash}"


class _Ctx:
    def __init__(self):
        self.targets = dataset.load_targets(TARGETS)
        self.by_id = {t.id: t for t in self.targets}
        self.labels = dataset.load_frozen(LABELS)
        self._proc: dict = {}
        self.genon_fails = 0  # 연속 서비스 실패 수 (회로 차단기)

    def bundle(self, sid: str, form: str) -> dict:
        return json.loads((BUNDLES / f"{sid}.{form}.json").read_text(encoding="utf-8"))

    def proc(self, cond: str, model: str) -> str | None:
        if (cond, model) not in self._proc:
            self._proc[cond, model] = procedure_for(cond, model)
        return self._proc[cond, model]

    def inputs(self, task: str, key: str, form: str) -> dict:
        """모델에 실제로 전달하는 입력 (input_hash 의 대상). change_e2e 의 prev_state 는 실행 때 정해져 여기 없다."""
        if task == "state":
            return {"bundle": self.bundle(key, form)}
        prev, cur = key.split("->")
        diff = bundle_diff(self.bundle(prev, "full"), self.bundle(cur, "full"))
        if form == "anonymized":
            diff = anonymize_diff(diff, self.by_id[_tid(prev)].names)
        out = {"prev": self.bundle(prev, form), "cur": self.bundle(cur, form), "diff": diff}
        if task == "change":
            out["prev_state"] = {c: v["status"] for c, v in self.labels["states"][prev].items()}
        return out

    def prompt_hash(self, task: str, cond: str, model: str) -> str:
        return prompts.prompt_hash(prompts.card_text(), self.proc(cond, model), _schema(task))

    def job(self, task, cond, model, key, form, depends_on=None) -> Job:
        return Job(task, cond, model, key, form, self.prompt_hash(task, cond, model),
                   prompts.input_hash(self.inputs(task, key, form)), depends_on)


def _schema(task: str) -> dict:
    return prompts.load_schema("state" if task == "state" else "change")


def _pred_state(output: dict | None) -> dict | None:
    if output is None:
        return None
    labels = output.get("labels") or {}
    return {c: (labels.get(c) or {}).get("status") for c in CATEGORIES}


def _pairs(ctx: _Ctx, split: str) -> list[str]:
    return [f"{p}->{c}" for p, c in dataset.pairs(ctx.targets) if dataset.split_of(_tid(p)) == split]


def build_jobs(cond: str, model: str) -> list[Job]:
    ctx = _Ctx()
    return ([ctx.job("state", cond, model, sid, form) for sid, form in dataset.main_keys(ctx.targets, "build")]
            + [ctx.job("change", cond, model, pid, "anonymized") for pid in _pairs(ctx, "build")])


def _test_jobs(ctx: _Ctx) -> list[Job]:
    keys = dataset.main_keys(ctx.targets, "test") + dataset.aux_keys(ctx.targets)
    jobs = [ctx.job("state", cond, m, sid, form) for m in EXEC_MODELS for cond in CONDS for sid, form in keys]
    jobs += [ctx.job("change", cond, m, pid, "anonymized") for m in EXEC_MODELS for cond in CONDS
             for pid in _pairs(ctx, "test")]
    state = {(j.cond, j.model, j.key, j.form): j.id for j in jobs if j.task == "state"}
    jobs += [ctx.job("change_e2e", "card+model", m, pid, "anonymized",
                     depends_on=state["card+model", m, pid.split("->")[0], "anonymized"])
             for m in EXEC_MODELS for pid in _pairs(ctx, "test")]
    return jobs


# --- 결과 파일 ---

def pred_path(job: Job | str, phase: str, out_dir: Path) -> Path:
    return Path(out_dir) / "preds" / phase / f"{job.id if isinstance(job, Job) else job}.json"


def _read(job_id: str, phase: str, out_dir: Path) -> dict | None:
    p = pred_path(job_id, phase, out_dir)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _load(job: Job, phase: str, out_dir: Path) -> dict | None:
    """저장된 출력. change_e2e 는 지금 선행 예측에서 계산한 prev_state 해시가 기록과 같아야 재사용한다."""
    rec = _read(job.id, phase, out_dir)
    if rec is None:
        return None
    if job.task == "change_e2e":
        dep = _read(job.depends_on, phase, out_dir)
        ps = _pred_state(dep["output"]) if dep else None
        if ps is None or prompts.input_hash(ps) != rec.get("prev_state_hash"):
            raise RuntimeError("change_e2e prev_state changed")
    return rec["output"]


def _write(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)  # 반쯤 쓴 결과 파일이 남지 않게


def _run_one(job: Job, phase: str, budget: Budget, out_dir: Path, ctx: _Ctx) -> dict | None:
    done = _load(job, phase, out_dir)
    if done is not None:
        return done  # 파일은 썼는데 test_state 기록 전에 죽은 경우 등: 다시 호출하지 않는다
    inputs = ctx.inputs(job.task, job.key, job.form)
    if prompts.input_hash(inputs) != job.input_hash or ctx.prompt_hash(job.task, job.cond, job.model) != job.prompt_hash:
        raise RuntimeError(f"inputs changed since jobs were planned: {job.id}")
    proc, schema, extra = ctx.proc(job.cond, job.model), _schema(job.task), {}
    if job.task == "state":
        prompt = prompts.build_state_prompt(inputs["bundle"], proc)
    else:
        if job.task == "change":
            ps = inputs["prev_state"]
        else:
            dep = _read(job.depends_on, phase, out_dir)
            if dep is None:
                return None  # 선행 상태 예측 없음 = 응답 없음
            ps = _pred_state(dep["output"])
            extra["prev_state_hash"] = prompts.input_hash(ps)
        prompt = prompts.build_change_prompt(inputs["prev"], inputs["cur"], inputs["diff"], ps, proc)
    res = genon.call(job.model, prompt, schema, budget, phase)  # BudgetExceeded 는 전파
    ctx.genon_fails = ctx.genon_fails + 1 if genon.unavailable(res.error) else 0
    if ctx.genon_fails >= genon.UNAVAILABLE_AFTER:  # run_ordered 가 이 시도를 기록하기 전에 멈춘다
        raise genon.GenonUnavailable(f"{ctx.genon_fails} consecutive failures, last: {res.error}")
    out = res.output
    if out is None or any(k not in out for k in schema["required"]):
        err = res.error or "output missing required keys"
        p = Path(out_dir) / "preds" / phase / "errors.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a") as f:
            f.write(json.dumps({"job": job.id, "error": err}) + "\n")
        return None
    _write(pred_path(job, phase, out_dir), {"job": asdict(job), "output": out, "cost": res.cost, **extra})
    return out


def run_jobs(jobs: list[Job], phase: str, budget: Budget, out_dir: Path) -> dict[str, dict | None]:
    """build: 순서대로 한 번씩 (결과 파일이 있으면 건너뜀). 예산 초과면 BudgetExceeded 를 그대로 올린다.
    Genon 서비스 실패가 연속 5회면 (두 phase 모두) GenonUnavailable 을 올린다. 마지막 시도는 기록되지 않는다.
    test: 상태·변경의 첫 시도 → 선행 상태가 있는 change_e2e 의 첫 시도 → 무작위 재시도 (run_ordered)
    → 재시도로 선행 상태가 생긴 change_e2e. 예산 초과는 run_ordered 가 멈추고 남은 칸은 응답 없음.
    반환값은 디스크의 결과 파일에서 다시 읽는다 (이전 실행의 성공 포함)."""
    out_dir, ctx = Path(out_dir), _Ctx()
    by_id = {j.id: j for j in jobs}

    def one(jid: str) -> dict | None:
        return _run_one(by_id[jid], phase, budget, out_dir, ctx)

    if phase == "build":
        for j in jobs:
            one(j.id)  # BudgetExceeded 는 전파 (호출자가 중단을 알린다)
    elif phase == "test":
        state = out_dir / "test_state.jsonl"
        main = [j.id for j in jobs if j.task != "change_e2e"]
        e2e = [j for j in jobs if j.task == "change_e2e"]
        ran: list[str] = []

        def ready() -> list[str]:
            return [j.id for j in e2e if j.id not in ran and _read(j.depends_on, phase, out_dir) is not None]

        run_ordered(main, one, state, max_retries=0)
        ran += ready()
        run_ordered(main + ran, one, state)
        # R29: 재시도로 선행 예측이 생긴 e2e 는 같은 실행에서 첫 시도(+재시도). 새로 준비되는 job 이 없을 때까지.
        while new := ready():
            ran += new
            run_ordered(new, one, state)
    else:
        raise ValueError(f"unknown phase {phase!r}")
    return {j.id: _load(j, phase, out_dir) for j in jobs}


# --- test 실험 고정 ---

def _teacher_output(p: Path) -> dict | None:
    meta = p.with_suffix(".meta.json")
    m = json.loads(meta.read_text()) if meta.exists() else {"error": "no meta"}
    return final_json(parse_events(p.read_text(encoding="utf-8"))) if m.get("error") is None else None


def teacher_files(cond: str, keys: list[tuple[str, str]]) -> dict[str, Path | None]:
    """같은 묶음을 본 teacher 궤적 파일 (실패 기록 제외, 여러 개면 마지막에 끝난 것)."""
    card = prompts.card_text().encode()
    out: dict[str, Path | None] = {}
    for sid, form in keys:
        ih = prompts.input_hash({"task_card.md": card, "bundle.json": (BUNDLES / f"{sid}.{form}.json").read_bytes()})
        best = None
        for p in sorted(Path(RUNS).glob(f"*/{sid}.{form}/{cond}.*.{ih}.jsonl")):
            if _teacher_output(p) is None:
                continue
            fin = json.loads(p.with_suffix(".meta.json").read_text()).get("finished_at") or ""
            if best is None or fin >= best[0]:
                best = (fin, p)
        out[sid] = best[1] if best else None
    return out


def teacher_preds(cond: str, keys: list[tuple[str, str]]) -> dict[str, dict | None]:
    return {sid: _pred_state(_teacher_output(p)) if p else None for sid, p in teacher_files(cond, keys).items()}


def _teacher_sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes() + p.with_suffix(".meta.json").read_bytes()).hexdigest()


def _frozen_teacher_preds(man: dict) -> dict[str, dict | None]:
    """R27: manifest 에 고정한 기준 teacher 의 test 예측 파일만 쓴다. 바뀌었거나 없어졌으면 거부."""
    out = {}
    for sid, rec in man["teacher_test_files"].items():
        if rec is None:
            out[sid] = None
            continue
        p = Path(RUNS) / rec["file"]
        if not p.exists() or not p.with_suffix(".meta.json").exists() or _teacher_sha(p) != rec["sha256"]:
            raise RuntimeError(f"baseline teacher predictions changed: {rec['file']}")
        out[sid] = _pred_state(_teacher_output(p))
    return out


def _nan_none(v):
    return None if v is None or v != v else v


def _baseline_teacher(ctx: _Ctx) -> tuple[str | None, dict]:
    """§8: build 셋 주 표본에서 S 가 높은 T-bundle-*. 응답 없음은 틀린 칸이지만,
    유효한 궤적이 하나도 없는 teacher 는 후보가 아니다 (S=0 으로 뽑히지 않게). 후보가 없으면 None."""
    keys = dataset.main_keys(ctx.targets, "build")
    sids = [s for s, _ in keys]
    preds = {c: teacher_preds(c, keys) for c in TEACHERS}
    scores = {c: _nan_none(M.S(M.state_cells(ctx.labels, p, sids))) if any(p.values()) else None
              for c, p in preds.items()}
    valid = {c: s for c, s in scores.items() if s is not None}
    return (max(valid, key=valid.get) if valid else None), scores


def _fixed(ctx: _Ctx, jobs: list[Job]) -> dict:
    skills = [SKILLS / "SKILL.md"] + [SKILLS / f"{m}.md" for m in EXEC_MODELS]
    return {"jobs": [asdict(j) for j in jobs], "labels_v1_sha256": _sha(LABELS),
            "card_sha256": hashlib.sha256(prompts.card_text().encode()).hexdigest(),
            "skills": {p.name: _sha(p) for p in skills}}


def start_or_resume_test(out_dir: Path, allow_no_baseline: bool = False) -> list[Job]:
    out_dir, ctx = Path(out_dir), _Ctx()
    man_p = out_dir / "test_manifest.json"
    fixed = _fixed(ctx, _test_jobs(ctx))
    if man_p.exists():
        man = json.loads(man_p.read_text(encoding="utf-8"))
        if any(man.get(k) != v for k, v in fixed.items()):
            raise RuntimeError("test experiment already started with different inputs")
        return [Job(**d) for d in man["jobs"]]
    if (out_dir / "preds" / "test").exists() or (out_dir / "test_state.jsonl").exists():
        raise RuntimeError("test results exist without test_manifest.json; refusing to start a new test experiment")
    teacher, scores = _baseline_teacher(ctx)
    if teacher is None and not allow_no_baseline:
        raise RuntimeError("baseline teacher cannot be determined (no valid T-bundle-* build traces); "
                           "pass allow_no_baseline=True to run without gap closure")
    files = teacher_files(teacher, dataset.main_keys(ctx.targets, "test")) if teacher else {}
    _write(man_p, {**fixed, "baseline_teacher": teacher, "teacher_build_S": scores,
                   "teacher_test_files": {s: p and {"file": p.relative_to(RUNS).as_posix(), "sha256": _teacher_sha(p)}
                                          for s, p in files.items()},
                   "created_at": datetime.now(timezone.utc).isoformat()})
    return [Job(**d) for d in fixed["jobs"]]


# --- build 요약과 패치 회차 ---

def build_summary(jobs: list[Job], results: dict[str, dict | None]) -> dict:
    """build 점수와 실패 사례 (패치 루프의 입력)."""
    labels = dataset.load_frozen(LABELS)
    sp = {j.key: _pred_state(results.get(j.id)) for j in jobs if j.task == "state"}
    cp = {j.key: results.get(j.id) for j in jobs if j.task == "change"}
    cells = M.state_cells(labels, sp, list(sp))
    fails = [{"key": sid, "category": c, "gold": v["status"], "pred": (sp[sid] or {}).get(c)}
             for sid in sp for c, v in labels["states"][sid].items()
             if v["status"] != "unclear" and (sp[sid] or {}).get(c) != v["status"]]
    for pid, out in cp.items():
        got = (out or {}).get("changes") or {}
        fails += [{"key": pid, "category": c, "gold": g, "pred": got.get(c)}
                  for c, g in labels["changes"][pid]["changes"].items() if got.get(c) != g]
    return {"S": M.S(cells), "release_recall": M.release_recall(cells),
            "false_positive_rate": M.false_positive_rate(cells), "unclear_rate": M.unclear_rate(cells),
            "missing": M.missing_count(cells), "cells": len(cells),
            "change": M.change_metrics(labels, cp, list(cp)), "failures": fails}


def patch_round(model_key: str, round: int, *, budget: Budget | None = None, out_dir: Path | None = None) -> dict:
    """§7.4 패치 한 회: 사람이 받아 둔 `{model}.md` 로 card+model build 를 재평가하고 기록한다.
    Fable 호출(스킬 수정)은 사람이 한다. round 는 1..3, 한 회차는 스킬 한 판만 쓴다."""
    if not 1 <= round <= MAX_PATCH_ROUNDS:
        raise ValueError(f"patch round must be 1..{MAX_PATCH_ROUNDS}, got {round}")
    out_dir = Path(out_dir or OUT)
    log = out_dir / "patch_rounds.jsonl"
    rows = [json.loads(x) for x in log.read_text().splitlines() if x.strip()] if log.exists() else []
    jobs = build_jobs("card+model", model_key)
    ph = jobs[0].prompt_hash
    if any(r["model"] == model_key and r["round"] == round and r["prompt_hash"] != ph for r in rows):
        raise ValueError(f"{model_key} round {round} already used by another skill version")
    used = {r["prompt_hash"] for r in rows if r["model"] == model_key}
    if ph not in used and len(used) >= MAX_PATCH_ROUNDS:
        raise ValueError(f"{model_key}: {MAX_PATCH_ROUNDS} patch rounds already used")
    s = build_summary(jobs, run_jobs(jobs, "build", budget or Budget(out_dir / "genon_budget.jsonl"), out_dir))
    row = {"model": model_key, "round": round, "prompt_hash": ph,
           **{k: _nan_none(s[k]) for k in ("S", "release_recall", "false_positive_rate", "missing", "cells")},
           "at": datetime.now(timezone.utc).isoformat()}
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as f:
        f.write(json.dumps(row) + "\n")
    return {**row, "failures": s["failures"]}


# --- 재판정 시트 (§5.4) ---

def adjudication_sheet(labels_v1: dict, all_preds: list[dict], seed: int = 0) -> list[dict]:
    """어느 모델이든 v1 과 다르게 답한 칸 전부 + 일치 칸 무작위 20%(올림), 섞어서.
    모델 답·불일치 여부·v1 값은 넣지 않는다. 증거는 원본형 묶음의 시각 있는 항목."""
    states = labels_v1["states"]
    cells = [(s, c) for s in sorted({s for p in all_preds for s in p} & set(states)) for c in states[s]]

    def differs(s, c):
        return any((p.get(s) or {}).get(c) not in (None, states[s][c]["status"]) for p in all_preds)

    dis = [x for x in cells if differs(*x)]
    agree = [x for x in cells if not differs(*x)]
    rng = random.Random(seed)
    pick = dis + rng.sample(agree, math.ceil(0.2 * len(agree)))
    rng.shuffle(pick)
    items: dict[str, list] = {}
    for s, _ in pick:
        if s not in items:
            b = json.loads((BUNDLES / f"{s}.original.json").read_text(encoding="utf-8"))
            items[s] = [it for it in b["items"] if it.get("available_since")]
    return [{"sample_id": s, "category": c, "evidence_items": items[s]} for s, c in pick]


# --- 보고 (§8) ---

def _f(v) -> str:
    return "n/a" if v is None or v != v else f"{v:.3f}"


def _ci(t) -> str:
    return f"{_f(t[0])} [{_f(t[1])}, {_f(t[2])}]"


def _boot(cells: dict, stat):
    return M.cluster_bootstrap(cells, stat, n=BOOT_N)


def _labels_v2(v1: dict) -> dict | None:
    """labels_v2.yaml: {"states": {sid: {cat: {"status": …}}}} 재판정 칸만. 나머지는 v1."""
    p = Path(LABELS).with_name("labels_v2.yaml")
    if not p.exists():
        return None
    v2 = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    states = {s: dict(cs) for s, cs in v1["states"].items()}
    for s, cs in (v2.get("states") or {}).items():
        states.setdefault(s, {}).update(cs)
    return {**v1, "states": states}


def report(out_dir: Path) -> Path:
    out_dir, ctx = Path(out_dir), _Ctx()
    man = json.loads((out_dir / "test_manifest.json").read_text(encoding="utf-8"))
    jobs = [Job(**d) for d in man["jobs"]]
    res = {j.id: _load(j, "test", out_dir) for j in jobs}
    models = list(dict.fromkeys(j.model for j in jobs))
    main = dataset.main_keys(ctx.targets, "test")
    main_sids = [s for s, _ in main]
    hist = [s for s, _ in dataset.aux_keys(ctx.targets)]
    teacher = man.get("baseline_teacher")
    tpreds = _frozen_teacher_preds(man) if teacher else None

    def spreds(cond, model, keys):
        ks = set(keys)
        return {j.key: _pred_state(res[j.id]) for j in jobs
                if j.task == "state" and j.cond == cond and j.model == model and (j.key, j.form) in ks}

    L = [f"# 결과 (test 셋, 1회)\n",
         f"- 기준 teacher: {teacher or '없음 (격차 축소율 해당 없음)'} (build 셋 S: {man.get('teacher_build_S')})",
         f"- 라벨 v1 sha256: `{man['labels_v1_sha256'][:12]}`, 구간: 대상 단위 클러스터 bootstrap {BOOT_N}회 95%",
         f"- 정답 unclear 로 뺀 칸 (주 표본): {M.excluded_unclear_count(ctx.labels, main_sids)}"]
    v2 = _labels_v2(ctx.labels)
    for name, lab in (("v1", ctx.labels), ("v2", v2)):
        L.append(f"\n## 상태 판정 — 라벨 {name}\n")
        if lab is None:
            L.append("미실시 (`labels_v2.yaml` 없음)")
            continue
        L += ["| 조건 | 모델 | S | 공개 재현율 | 오탐률 | unclear 비율 | 응답 없음 | 칸/대상 | 개선 폭 S(X)−S(card) | 격차 축소율 |",
              "|---|---|---|---|---|---|---|---|---|---|"]
        tc = M.state_cells(lab, tpreds, main_sids) if tpreds is not None else None
        if tc is not None:
            L.append(f"| teacher | {teacher} | {_ci(_boot({'x': tc}, lambda d: M.S(d['x'])))} | "
                     f"{_f(M.release_recall(tc))} | {_f(M.false_positive_rate(tc))} | {_f(M.unclear_rate(tc))} | "
                     f"{M.missing_count(tc)} | {len(tc)}/{len({c[0] for c in tc})} | — | — |")
        for m in models:
            card = M.state_cells(lab, spreds("card", m, main), main_sids)
            for cond in CONDS:
                c = M.state_cells(lab, spreds(cond, m, main), main_sids)
                row = [cond, m, _ci(_boot({"x": c}, lambda d: M.S(d["x"]))),
                       _ci(_boot({"x": c}, lambda d: M.release_recall(d["x"]))),
                       _ci(_boot({"x": c}, lambda d: M.false_positive_rate(d["x"]))),
                       _f(M.unclear_rate(c)), str(M.missing_count(c)), f"{len(c)}/{len({x[0] for x in c})}"]
                if cond == "card":
                    row += ["—", "—"]
                else:
                    row.append(_ci(_boot({"card": card, "x": c}, lambda d: M.S(d["x"]) - M.S(d["card"]))))
                    if tc is None:
                        row.append("해당 없음 (기준 teacher 없음)")
                    else:
                        g = _boot({"card": card, "x": c, "t": tc},
                                  lambda d: M.gap_closure(M.S(d["card"]), M.S(d["x"]), M.S(d["t"])))
                        row.append("해당 없음" if g[0] is None else _ci(g))
                L.append("| " + " | ".join(row) + " |")
        L += [f"\n### 익명화 전후 차이 — 라벨 {name} (test 과거 샘플, S(원본형) − S(익명형), 같은 샘플끼리)\n",
              "| 조건 | 모델 | 차이 | 칸/대상 |", "|---|---|---|---|"]
        for m in models:
            for cond in CONDS:
                a = M.state_cells(lab, spreds(cond, m, [(s, "anonymized") for s in hist]), hist)
                o = M.state_cells(lab, spreds(cond, m, [(s, "original") for s in hist]), hist)
                d = _boot({"a": a, "o": o}, lambda d: M.S(d["o"]) - M.S(d["a"]))
                L.append(f"| {cond} | {m} | {_ci(d)} | {len(a)}/{len({x[0] for x in a})} |")
    pids = _pairs(ctx, "test")
    pc = [(_tid(p), p) for p in pids]  # R26: (대상, 쌍) 칸으로 대상 단위 bootstrap
    L += ["\n## 변경 분류 — 라벨 v1 (v2 재판정은 상태 칸만)\n",
          "| 조건 | 모델 | 칸 정확도 | docs_only 오탐률 | updated 재현율 | 응답 없음 | 쌍/대상 |",
          "|---|---|---|---|---|---|---|"]
    for m in models:
        for task, cond in [("change", c) for c in CONDS] + [("change_e2e", "card+model")]:
            pr = {j.key: res[j.id] for j in jobs if j.task == task and j.cond == cond and j.model == m}
            cm = M.change_metrics(ctx.labels, pr, pids)
            cis = [_ci(_boot({"x": pc}, lambda d, k=k: M.change_metrics(ctx.labels, pr, [c[1] for c in d["x"]])[k]))
                   for k in ("cell_accuracy", "docs_only_fp", "updated_recall")]
            label = cond + (" (end-to-end)" if task == "change_e2e" else "")
            L.append(f"| {label} | {m} | " + " | ".join(cis) + f" | {cm['missing']} | {len(pids)}/{len({t for t, _ in pc})} |")
    if v2 is None:
        allp = [spreds(cond, m, keys) for m in models for cond in CONDS for keys in (main, dataset.aux_keys(ctx.targets))]
        for c in TEACHERS:
            allp += [teacher_preds(c, dataset.main_keys(ctx.targets)), teacher_preds(c, dataset.aux_keys(ctx.targets))]
        sheet = adjudication_sheet(ctx.labels, [{s: v for s, v in p.items() if v} for p in allp])
        (out_dir / "adjudication_sheet.json").write_text(json.dumps(sheet, ensure_ascii=False, indent=1))
        L.append(f"\n재판정 시트: `adjudication_sheet.json` ({len(sheet)}칸). 사람이 채운 결과를 `labels_v2.yaml` 로 저장한다.")
    path = out_dir / "results.md"
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    return path
