"""스킬 컴파일 (§7.3): build 셋 궤적만 모아 Fable 5.2 로 SKILL.draft.md (SKILL.md 초안)를 만든다. 이 파일에서만 컴파일 LLM 을 호출한다."""
import json
import re
import subprocess
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Callable

import yaml

from . import dataset, prompts, sandbox
from .traces import Trace, latest, normalize
from .types import CATEGORIES

OUT = Path("research")
RUNS = Path("research/runs")
TRACE_RE = re.compile(r"\[trace:\s*([^\]\s]+)\s*\]")
ITEM_RE = re.compile(r"^\s*([-*]|\d+\.)\s")


def _target_id(sample_id: str) -> str:
    return sample_id.split("->")[0].split("@")[0]


def select_traces(traces: list[Trace], labels: dict, split_of: Callable[[str], str]) -> tuple[list[Trace], list[Trace]]:
    """build 셋만. 상태 궤적: 라벨의 모든 비-unclear 칸이 같으면 matched. 변경 쌍 궤적(`->`): changes 가 모두 같으면 matched.
    라벨이 없는 샘플/쌍은 건너뛴다."""
    matched, contrast = [], []
    for t in traces:
        if split_of(_target_id(t.sample_id)) != "build":
            continue
        if "->" in t.sample_id:
            lab = ((labels.get("changes") or {}).get(t.sample_id) or {}).get("changes")
            if not lab:
                continue
            got = (t.final or {}).get("changes") or {}
            ok = t.final is not None and all(got.get(c) == lab.get(c) for c in CATEGORIES)
        else:
            lab = (labels.get("states") or {}).get(t.sample_id)
            if not lab:
                continue
            got = ((t.final or {}).get("labels") or {})
            ok = t.final is not None and all(
                (lab.get(c) or {}).get("status") == (got.get(c) or {}).get("status")
                for c in CATEGORIES if (lab.get(c) or {}).get("status") not in (None, "unclear"))
        (matched if ok else contrast).append(t)
    return matched, contrast


def compiler_files(matched: list[Trace], contrast: list[Trace], labels: dict) -> dict[str, bytes]:
    """격리 작업 디렉터리에 넣을 파일. 입력 trace 는 이미 build 셋이다 (select_traces 결과)."""
    def j(o) -> bytes:
        return json.dumps(o, ensure_ascii=False, indent=1).encode()
    files = {}
    for kind, ts in (("matched", matched), ("contrast", contrast)):
        for t in ts:
            files[f"traces/{kind}/{t.trace_id}.json"] = j(asdict(t))
    sids = {t.sample_id for t in matched + contrast}
    files["labels.json"] = j({s: ((labels.get("changes") if "->" in s else labels.get("states")) or {}).get(s) for s in sorted(sids)})
    files["compiler.md"] = (prompts.TEACHER_DIR / "compiler.md").read_bytes()
    return files


def check_citations(skill_md: str, trace_ids: set[str]) -> list[str]:
    bad = []
    for line in skill_md.splitlines():
        if ITEM_RE.match(line):
            ids = TRACE_RE.findall(line)
            if not ids or any(i not in trace_ids for i in ids):
                bad.append(line.rstrip())
    return bad


def _names(t) -> set[str]:
    out = set()
    for k in ("org", "repo", "title", "author", "authors"):
        v = (t.names or {}).get(k) or []
        out |= {v} if isinstance(v, str) else set(v)
    u = t.urls or {}
    for v in ([u.get("github"), u.get("arxiv")] + list(u.get("hf") or [])):
        if v:
            out.add(re.sub(r"^https?://(www\.)?", "", v))
    # ponytail: 3자 미만 이름은 일반 단어와 구분이 안 돼 검사에서 뺀다. 필요하면 경로 패턴으로만 잡는다.
    return {n for n in out if len(n) >= 3}


def check_memorization(text: str, targets) -> list[str]:
    found = [m.group(0) for m in re.finditer(r"(?:github\.com|huggingface\.co)/[\w.-]+(?:/[\w.-]+)?", text, re.I)]
    for t in targets:
        for n in _names(t):
            found += [m.group(0) for m in re.finditer(rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])", text, re.I)]
    return found


def _inputs(run_id: str, targets: Path = Path("research/dataset/targets.yaml"),
            labels: Path = Path("research/dataset/labels_v1.yaml")):
    """(matched, contrast, labels, targets). 정규화 대상은 run 의 bundle 조건 궤적 중 traces.latest 가 고른 것."""
    ts = dataset.load_targets(targets)
    lab = dataset.load_frozen(labels)
    traces = [normalize(p, p.stem.split(".")[0]) for p in latest((RUNS / run_id).glob("*/*-bundle-*.jsonl"))]
    m, c = select_traces(traces, lab, dataset.split_of)
    return m, c, lab, ts


def run(run_id: str, runner: Callable = subprocess.run, out_root: Path = OUT) -> Path:
    matched, contrast, labels, targets = _inputs(run_id)
    files = compiler_files(matched, contrast, labels)
    schema = prompts.load_schema("compiler")
    prompt = files["compiler.md"].decode() + "\n\n작업 디렉터리의 파일: " + ", ".join(sorted(files)) + "\n"
    with tempfile.TemporaryDirectory() as tmp:
        w = sandbox.prepare_workdir(Path(tmp) / "root", {**files, "schema.json": json.dumps(schema, ensure_ascii=False).encode()}, "claude")
        p = sandbox.sandbox_run(sandbox.command("C-compile", w, w / "schema.json"), runner, prompt, 1800, w, "claude")
    out = sandbox.final_json(sandbox.parse_events(p.stdout or "")) if p.returncode == 0 else None
    if out is None or not all(isinstance(out.get(k), str) for k in schema["required"]):
        raise SystemExit(f"compile failed: exit {p.returncode}, no valid output")
    md, rules = out["skill_md"], out["rules_candidates_yaml"]
    errs = [f"uncited: {x}" for x in check_citations(md, {t.trace_id for t in matched + contrast})]
    errs += [f"memorized: {x}" for x in check_memorization(md + "\n" + rules, targets)]
    try:
        yaml.safe_load(rules)
    except yaml.YAMLError as e:
        errs.append(f"rules yaml invalid: {e}")
    d = Path(out_root) / "skills/release-state"
    d.mkdir(parents=True, exist_ok=True)
    if errs:
        rej = d / "SKILL.rejected.md"
        rej.write_text(md + "\n\n<!-- rejected:\n" + "\n".join(errs) + "\n-->\n", encoding="utf-8")
        (d / "rules_candidates.rejected.yaml").write_text(rules, encoding="utf-8")
        raise SystemExit(1)
    draft = d / "SKILL.draft.md"  # 사람이 읽고 승인한 뒤 SKILL.md 로 옮긴다 (executor 는 SKILL.md 만 읽는다)
    draft.write_text(md, encoding="utf-8")
    o = Path(out_root) / "out/rules_candidates.yaml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text(rules, encoding="utf-8")
    return draft
