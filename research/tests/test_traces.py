import json
from pathlib import Path

from research.traces import normalize, write_normalized

FIX = Path(__file__).parent / "fixtures"


def _put(tmp_path, name, text):
    p = tmp_path / "run1" / "t01@20260302T0000.original" / name
    p.parent.mkdir(parents=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_claude_stream_tool_calls_and_cost():
    t = normalize(FIX / "claude_stream.jsonl", "T-open-C")
    assert [s.tool for s in t.steps if s.kind == "tool_call"] == ["WebFetch", "Bash"]
    assert "https://github.com/o/r/releases" in t.steps[0].urls
    assert t.final["labels"]["model_release"]["status"] in ("released", "not_released", "unclear")
    assert t.est_cost_usd > 0
    assert (t.input_tokens, t.output_tokens) == (1200, 340)
    assert not any(s.kind == "reasoning_summary" for s in t.steps)  # 빈 thinking 은 버린다


def test_codex_reasoning_summary_optional():
    t = normalize(FIX / "codex_exec.jsonl", "T-bundle-G")
    assert t.final is not None   # reasoning summary 가 비어도 정규화된다 (§13)
    assert [s.kind for s in t.steps] == ["tool_call", "tool_result", "tool_call", "message"]
    assert t.steps[2].urls == ["https://github.com/o/r"]
    assert t.input_tokens == 900 and t.output_tokens == 120 and t.est_cost_usd == 0.0


def test_unknown_event_ignored_and_trace_id(tmp_path):
    p = _put(tmp_path, "T-open-C.abcd1234.ef567890.jsonl",
             '{"type":"brand_new_event","x":1}\nnot json\n'
             + (FIX / "claude_stream.jsonl").read_text())
    t = normalize(p, "T-open-C")
    assert t.trace_id == "run1/t01@20260302T0000.original/T-open-C.abcd1234.ef567890"
    assert t.sample_id == "t01@20260302T0000"
    assert len(t.steps) == 5 and t.final is not None
    out = write_normalized(t, tmp_path / "out")
    assert out == tmp_path / "out" / f"{t.trace_id}.json"
    assert json.loads(out.read_text())["trace_id"] == t.trace_id
