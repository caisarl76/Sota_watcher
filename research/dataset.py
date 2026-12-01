"""§5.1/5.2/5.4 데이터셋 파일, 분할, 라벨 v1 잠금."""
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

import yaml

from .timeline import parse_ts
from .types import CATEGORIES

STATUSES = ("released", "not_released", "unclear")
CHANGE_VALUES = ("added", "updated", "removed", "unchanged")
MIN_RELEASED = 8


@dataclass
class Target:
    id: str
    kind: str
    urls: dict = field(default_factory=dict)
    names: dict = field(default_factory=dict)
    as_of: list[datetime] = field(default_factory=list)


def load_targets(path: Path) -> list[Target]:
    rows = yaml.safe_load(Path(path).read_text()) or []
    for r in rows:  # id 는 궤적 ID·파일 이름에 들어간다. 실제 이름이 들어가면 익명화가 새는 길이 된다
        for v in (r.get("names") or {}).values():
            for n in [v] if isinstance(v, str) else v or []:
                if len(n) >= 3 and n.lower() in str(r["id"]).lower():
                    raise ValueError(f"target id {r['id']!r} contains name {n!r}")
    return [Target(r["id"], r["kind"], r.get("urls") or {}, r.get("names") or {},
                   sorted(parse_ts(s) for s in r.get("as_of") or [])) for r in rows]


def sample_id(target_id: str, as_of: datetime) -> str:
    return f"{target_id}@{parse_ts(as_of):%Y%m%dT%H%M}"


def samples(targets: list[Target]) -> list[tuple[str, Target, datetime]]:
    return [(sample_id(t.id, a), t, a) for t in targets for a in t.as_of]


def pairs(targets: list[Target]) -> list[tuple[str, str]]:
    out = []
    for t in targets:
        if t.kind == "historical":
            ids = [sample_id(t.id, a) for a in t.as_of]
            out += list(zip(ids, ids[1:]))
    return out


def split_of(target_id: str, seed: str = "rw-2026") -> Literal["build", "test"]:
    n = int(hashlib.sha256((seed + target_id).encode()).hexdigest()[:8], 16)
    return "build" if n / 0xFFFFFFFF < 0.6 else "test"


def main_keys(targets: list[Target], split: Literal["build", "test"] | None = None) -> list[tuple[str, str]]:
    """주 점수 표본: live 는 original, historical 은 anonymized (§6, §8)."""
    return [(sid, "original" if t.kind == "live" else "anonymized")
            for sid, t, _ in samples(targets) if split is None or split_of(t.id) == split]


def aux_keys(targets: list[Target]) -> list[tuple[str, str]]:
    """test 셋 historical 의 original (보조 비교)."""
    return [(sid, "original") for sid, t, _ in samples(targets)
            if t.kind == "historical" and split_of(t.id) == "test"]


def validate_labels(labels: dict, targets: list[Target]) -> list[str]:
    errs = []
    states, changes = labels.get("states") or {}, labels.get("changes") or {}
    for sid, _, _ in samples(targets):
        st = states.get(sid)
        if st is None:
            errs.append(f"missing sample {sid}")
            continue
        for cat in CATEGORIES:
            c = st.get(cat)
            if c is None:
                errs.append(f"{sid}: missing category {cat}")
                continue
            if c.get("status") not in STATUSES:
                errs.append(f"{sid}/{cat}: unknown status {c.get('status')!r}")
            elif c["status"] == "released":
                ev = c.get("evidence") or []
                if not ev:
                    errs.append(f"{sid}/{cat}: released without evidence")
                elif all(e.get("type") == "author" for e in ev):
                    errs.append(f"{sid}/{cat}: evidence is author only")
        errs += [f"{sid}: unknown category {c}" for c in st if c not in CATEGORIES]
    for prev, cur in pairs(targets):
        pid = f"{prev}->{cur}"
        ch = changes.get(pid)
        if ch is None:
            errs.append(f"missing pair {pid}")
            continue
        cats = ch.get("changes") or {}
        for cat in CATEGORIES:
            if cats.get(cat) not in CHANGE_VALUES:
                errs.append(f"{pid}/{cat}: unknown change {cats.get(cat)!r}")
        errs += [f"{pid}: unknown category {c}" for c in cats if c not in CATEGORIES]
        if not isinstance(ch.get("docs_only"), bool):
            errs.append(f"{pid}: docs_only must be bool")
        if not ch.get("summary"):
            errs.append(f"{pid}: missing summary")
    return errs


def _lock(path: Path) -> Path:
    return Path(path).with_suffix(".lock")


def _digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def freeze(path: Path, targets: list[Target] | None = None) -> str:
    """검증 후 잠근다. targets 가 없으면 옆의 targets.yaml 을 읽는다. 오류가 있으면 ValueError, lock 없음."""
    if targets is None:
        targets = load_targets(Path(path).with_name("targets.yaml"))
    errs = validate_labels(yaml.safe_load(Path(path).read_text()) or {}, targets)
    if errs:
        raise ValueError("\n".join(errs))
    h = _digest(path)
    _lock(path).write_text(h + "\n")
    return h


def load_frozen(path: Path) -> dict:
    if _digest(path) != _lock(path).read_text().strip():
        raise RuntimeError("labels_v1 changed after freeze")
    return yaml.safe_load(Path(path).read_text())


def split_report(labels: dict, targets: list[Target]) -> dict:
    states = labels.get("states") or {}
    rep = {"model_release": 0, "inference_code": 0}
    for sid, t, _ in samples(targets):
        if split_of(t.id) == "test":
            for cat in rep:
                rep[cat] += (states.get(sid, {}).get(cat) or {}).get("status") == "released"
    return rep
