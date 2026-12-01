"""teacher 궤적 정규화 (§7.2): Claude stream-json 과 Codex exec --json 이벤트를 공통 Trace 로.
이벤트 파싱 원본은 sandbox.parse_events/final_json 이다. CLI 별 형식은 _claude_steps/_codex_steps 에만 있다."""
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

from .sandbox import _text, final_json, parse_events

URL = re.compile(r"https?://[^\s\"'\\)>\]]+")
RESULT_MAX = 500


@dataclass
class Step:
    kind: Literal["tool_call", "tool_result", "reasoning_summary", "message"]
    tool: str | None
    input: dict | str | None
    urls: list[str]
    summary: str


@dataclass
class Trace:
    trace_id: str
    condition: str
    sample_id: str
    steps: list[Step] = field(default_factory=list)
    final: dict | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    est_cost_usd: float = 0.0  # Codex 는 비용을 주지 않아 0.0


def _urls(x) -> list[str]:
    return URL.findall(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False))


def _claude_steps(e: dict) -> list[Step]:
    msg = e.get("message") if isinstance(e.get("message"), dict) else {}
    blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
    out = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if e.get("type") == "assistant" and t == "tool_use":
            out.append(Step("tool_call", b.get("name"), b.get("input"), _urls(b.get("input")), ""))
        elif e.get("type") == "user" and t == "tool_result":
            out.append(Step("tool_result", None, None, [], _text(b.get("content"))[:RESULT_MAX]))
        elif e.get("type") == "assistant" and t == "thinking" and (b.get("thinking") or "").strip():
            out.append(Step("reasoning_summary", None, None, [], b["thinking"]))
        elif e.get("type") == "assistant" and t == "text" and (b.get("text") or "").strip():
            out.append(Step("message", None, None, [], b["text"]))
    return out


def _codex_steps(e: dict) -> list[Step]:
    it = e.get("item")
    if e.get("type") != "item.completed" or not isinstance(it, dict):
        return []
    t = it.get("type")
    if t == "command_execution":
        cmd = _text(it.get("command"))
        return [Step("tool_call", "command_execution", cmd, _urls(cmd), ""),
                Step("tool_result", None, None, [], _text(it.get("aggregated_output"))[:RESULT_MAX])]
    if t == "web_search":
        q = _text(it.get("query"))
        return [Step("tool_call", "web_search", q, _urls(q), "")]
    if t == "reasoning":
        s = _text(it.get("text") or it.get("summary")).strip()
        return [Step("reasoning_summary", None, None, [], s)] if s else []
    if t == "agent_message":
        return [Step("message", None, None, [], _text(it.get("text")))]
    return []


def normalize(path: Path, condition: str) -> Trace:
    path = Path(path)
    sample_form = path.parent.name  # .../{run_id}/{sample_id}.{form}/{key}.jsonl, 오른쪽부터 읽는다
    tr = Trace(f"{path.parent.parent.name}/{sample_form}/{path.stem}", condition, sample_form.rsplit(".", 1)[0])
    events = parse_events(path.read_text(encoding="utf-8"))
    for e in events:
        tr.steps += _claude_steps(e) + _codex_steps(e)
        u = e.get("usage") if isinstance(e.get("usage"), dict) else {}
        if e.get("type") in ("result", "turn.completed"):
            tr.input_tokens += int(u.get("input_tokens") or 0)
            tr.output_tokens += int(u.get("output_tokens") or 0)
        if e.get("type") == "result":
            tr.est_cost_usd += float(e.get("total_cost_usd") or 0.0)
    tr.final = final_json(events)
    return tr


def write_normalized(trace: Trace, out_dir: Path) -> Path:
    p = Path(out_dir) / f"{trace.trace_id}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(asdict(trace), ensure_ascii=False, indent=1), encoding="utf-8")
    return p
