from pathlib import Path

import typer
import yaml

from . import dataset

app = typer.Typer()

TARGETS = Path("research/dataset/targets.yaml")
LABELS = Path("research/dataset/labels_v1.yaml")


@app.command("freeze-labels")
def freeze_labels(labels: Path = LABELS, targets: Path = TARGETS):
    """라벨 v1 을 검증하고 해시를 잠근다."""
    try:
        h = dataset.freeze(labels, dataset.load_targets(targets))
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    typer.echo(f"frozen {h}")


@app.command("check-split")
def check_split(labels: Path = LABELS, targets: Path = TARGETS):
    """test 셋의 주요 카테고리 정답 released 수를 확인한다 (각 8 이상)."""
    rep = dataset.split_report(yaml.safe_load(labels.read_text()), dataset.load_targets(targets))
    typer.echo(str(rep))
    low = [c for c, n in rep.items() if n < dataset.MIN_RELEASED]
    if low:
        typer.echo(f"WARNING: test released < {dataset.MIN_RELEASED}: {', '.join(low)}", err=True)
        raise typer.Exit(1)


BUNDLES = Path("research/dataset/bundles")


@app.command("bundle")
def bundle_cmd(target_id: str, as_of: str = typer.Option(None, "--as-of"), targets: Path = TARGETS):
    """묶음을 만든다. historical 은 as_of 별로(또는 --as-of 하나), live 는 지금 시각으로."""
    import json
    from datetime import datetime, timezone

    from . import anonymize as anon
    from .bundle import build_bundle
    from .timeline import parse_ts

    t = next((x for x in dataset.load_targets(targets) if x.id == target_id), None)
    if t is None:
        typer.echo(f"unknown target {target_id}", err=True)
        raise typer.Exit(1)
    times = ([datetime.now(timezone.utc).replace(second=0, microsecond=0)] if t.kind == "live"
             else [parse_ts(as_of)] if as_of else t.as_of)
    for a in times:
        try:
            b = build_bundle(t, a, t.kind)
        except ValueError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(1)
        if t.kind == "historical":
            full = json.loads((BUNDLES / f"{b['sample_id']}.full.json").read_text())
            anon.anonymize(full, t.names, out_dir=BUNDLES)
        typer.echo(f"{b['sample_id']} items={len(b['items'])} truncated={b['truncated']}")


@app.command("view")
def view_cmd(sample_id: str, bundles: Path = BUNDLES):
    """라벨링용: 전체본 표와 초안 라벨."""
    import json

    from . import view as v

    b = json.loads((bundles / f"{sample_id}.full.json").read_text())
    typer.echo(v.render(b))
    typer.echo(f"draft: {v.draft_labels(b)}")


@app.command("check-isolation")
def check_isolation_cmd(condition: str):
    """격리 검사 (유료: teacher CLI 를 실제로 호출한다). 통과해야 `teach` 가 허용된다."""
    from . import sandbox

    r = sandbox.isolation_check(condition)
    typer.echo("ok" if r.ok else "FAILED: " + "; ".join(r.reasons))
    if not r.ok:
        raise typer.Exit(1)


@app.command("teach")
def teach_cmd(condition: str, run_id: str = typer.Option(..., "--run-id"),
              samples: str = typer.Option("all", help="state | change | all"),
              targets: Path = TARGETS, labels: Path = LABELS):
    """teacher 를 조건 하나로 순차 실행한다. 격리 검사로 확정(`frozen`)된 조건만 허용."""
    import json

    from . import anonymize as anon
    from . import prompts, teacher
    from .bundle_diff import bundle_diff

    c = _frozen(condition)
    ts = dataset.load_targets(targets)
    by_id = {t.id: t for t in ts}
    is_open = c["inputs"] == "open"
    extra = prompts.TEACHER_DIR / f"teacher_{c['inputs']}.md"
    note = extra.read_text(encoding="utf-8")
    tool_note = note.split("# 추가 출력 항목")[0]

    def jb(o) -> bytes:
        return json.dumps(o, ensure_ascii=False, sort_keys=True).encode()

    jobs = []  # (sample_id, form, files, prompt, schema)
    if samples in ("state", "all"):
        keys = ([(sid, "original") for sid, t, _ in dataset.samples(ts) if t.kind == "live"] if is_open
                else dataset.main_keys(ts) + dataset.aux_keys(ts))
        sch = prompts.load_schema("state_teacher")
        for sid, form in keys:
            t = next(t for s, t, _ in dataset.samples(ts) if s == sid)
            files = {"task_card.md": prompts.card_text().encode()}
            if is_open:
                a = next(a for s, _, a in dataset.samples(ts) if s == sid)
                files["targets.json"] = jb({"target_id": t.id, "urls": t.urls, "as_of": a.isoformat()})
            else:
                files["bundle.json"] = (BUNDLES / f"{sid}.{form}.json").read_bytes()
            jobs.append((sid, form, files, f"{prompts._card('상태 판정')}\n\n{note}\n\n{_listing(files)}", sch))
    if samples in ("change", "all") and not is_open:
        sch = prompts.load_schema("change")
        lab = dataset.load_frozen(labels)
        for prev, cur in dataset.pairs(ts):
            names = by_id[prev.split("@")[0]].names
            full = [json.loads((BUNDLES / f"{s}.full.json").read_text()) for s in (prev, cur)]
            files = {"task_card.md": prompts.card_text().encode(),
                     "prev.json": (BUNDLES / f"{prev}.anonymized.json").read_bytes(),
                     "cur.json": (BUNDLES / f"{cur}.anonymized.json").read_bytes(),
                     "diff.json": jb(anon.anonymize_diff(bundle_diff(*full), names)),
                     "prev_state.json": jb({k: v["status"] for k, v in lab["states"][prev].items()})}
            jobs.append((f"{prev}->{cur}", "anonymized", files, f"{prompts._card('변경 분류')}\n\n{tool_note}\n\n{_listing(files)}", sch))
    for sid, form, files, prompt, sch in jobs:
        r = teacher.run_one(condition, sid, form, files, prompt, sch, run_id)
        typer.echo(f"{sid}.{form} {'ok' if r['output'] else 'MISSING: ' + str(r['error'])}")


def _frozen(condition: str) -> dict:
    """격리 검사로 확정(`frozen`)된 조건만 유료 실행에 쓴다."""
    from . import sandbox

    c = sandbox.conditions().get(condition)
    if c is None or not c.get("frozen"):
        typer.echo(f"{condition}: not frozen (run check-isolation, then add `frozen:` to conditions.yaml)", err=True)
        raise typer.Exit(1)
    return c


def _listing(files: dict) -> str:
    return "## 작업 디렉터리 파일\n" + "\n".join(f"- `{n}`" for n in sorted(files)) + "\n- `schema.json`"


@app.command("gaps")
def gaps_cmd(run_id: str = typer.Option(..., "--run-id"), targets: Path = TARGETS):
    """같은 모델·샘플의 open/bundle 궤적 불일치를 분류하고 collector_gaps.md 를 쓴다."""
    import json
    from datetime import datetime

    from release_watcher.collectors.base import make_client

    from . import gaps, traces
    from .sandbox import conditions
    from .timeline import parse_ts

    runs = Path("research/runs") / run_id
    cond = conditions()
    rows = []
    since = gaps.make_evidence_since(make_client())
    for od in sorted(runs.glob("*.original")):
        sid = od.name.rsplit(".", 1)[0]
        if dataset.split_of(sid.split("@")[0]) != "build":
            continue  # §7.2: test 셋은 보이지 않는다
        for op in traces.latest(od.glob("T-open-*.jsonl")):
            ot = traces.normalize(op, op.stem.split(".")[0])
            model = cond[ot.condition]["cli"]
            for bp in traces.latest(runs.glob(f"{sid}.*/T-bundle-*.jsonl")):
                bt = traces.normalize(bp, bp.stem.split(".")[0])
                if cond[bt.condition]["cli"] != model:
                    continue
                bf = BUNDLES / f"{sid}.original.json"  # bundle teacher 가 실제로 읽은 묶음 (live 는 항상 original)
                b = json.loads(bf.read_text(encoding="utf-8"))
                rows += gaps.classify(ot, bt, b, parse_ts(b["as_of"]), since)
    typer.echo(str(gaps.write_report(rows, header="split: build only")))
    typer.echo(f"{len(rows)} disagreements")


@app.command("compile")
def compile_cmd(run_id: str = typer.Option(..., "--run-id")):
    """build 셋 궤적으로 SKILL.draft.md 를 컴파일한다 (유료). 검사 실패 시 종료 코드 1. 사람이 검토 후 SKILL.md 로 올린다."""
    from . import compile_skill

    _frozen("C-compile")
    typer.echo(str(compile_skill.run(run_id)))


@app.command("eval-build")
def eval_build_cmd(cond: str = typer.Option(..., "--cond", help="card | card+shared | card+model"),
                   model: str = typer.Option(..., "--model", help="haiku | sonnet | sol | terra"),
                   patch: int = typer.Option(0, "--round", help="card+model 패치 회차 1-3 (§7.4)")):
    """build 셋 executor 평가 (유료: Genon). 결과는 research/out/preds/build, 요약과 실패 사례는 research/out/build/."""
    import json

    from . import evaluate as ev
    from .budget import BudgetExceeded
    from .genon import GenonUnavailable

    if cond not in ev.CONDS or model not in ev.EXEC_MODELS or (patch and cond != "card+model"):
        typer.echo(f"bad --cond/--model/--round: {cond} {model} {patch}", err=True)
        raise typer.Exit(1)
    try:
        with ev.budget() as b:  # 장부 잠금은 명령이 끝나면 푼다
            if patch:
                s = ev.patch_round(model, patch, budget=b)
            else:
                jobs = ev.build_jobs(cond, model)
                s = ev.build_summary(jobs, ev.run_jobs(jobs, "build", b, ev.OUT))
    except BudgetExceeded as e:
        typer.echo(f"STOPPED: Genon build budget exceeded ({e}). Results so far are in {ev.OUT / 'preds/build'}; "
                   "no summary written.", err=True)
        raise typer.Exit(1)
    except GenonUnavailable as e:
        typer.echo(f"STOPPED: Genon unavailable ({e}). Check the key and service, then rerun the same command.", err=True)
        raise typer.Exit(1)
    p = ev.OUT / "build" / f"{cond}.{model}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(s, ensure_ascii=False, indent=1))
    typer.echo(f"S={ev._f(s['S'])} cells={s['cells']} missing={s['missing']} failures={len(s['failures'])} -> {p}")


@app.command("eval-test")
def eval_test_cmd(allow_no_baseline: bool = typer.Option(False, "--allow-no-baseline",
                                                       help="기준 teacher 없이 시작 (격차 축소율 해당 없음)")):
    """test 실험 전체를 시작하거나 재개한다 (유료: Genon, 1회만). 입력이 바뀌었거나 기준 teacher 가 없으면 거부한다."""
    from . import evaluate as ev
    from .genon import GenonUnavailable

    try:
        jobs = ev.start_or_resume_test(ev.OUT, allow_no_baseline=allow_no_baseline)
    except RuntimeError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    try:
        with ev.budget() as b:
            res = ev.run_jobs(jobs, "test", b, ev.OUT)
    except GenonUnavailable as e:
        typer.echo(f"STOPPED: Genon unavailable ({e}). Check the key and service, then rerun `eval-test` to resume.", err=True)
        raise typer.Exit(1)
    typer.echo(f"{sum(v is not None for v in res.values())}/{len(res)} jobs with output")


@app.command("report")
def report_cmd():
    """research/out/results.md 를 쓴다 (labels_v2.yaml 이 없으면 재판정 시트도 쓴다)."""
    from . import evaluate as ev

    typer.echo(str(ev.report(ev.OUT)))
