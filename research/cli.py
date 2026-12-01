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
