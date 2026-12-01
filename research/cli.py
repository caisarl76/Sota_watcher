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
