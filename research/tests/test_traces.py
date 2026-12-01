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


def _runs(root):
    """r1/t01@...original 에: open 궤적 3개(옛 것, 새 것, 실패), bundle 궤적 2개(성공, 실패)."""
    d = root / "research/runs/r1/t01@20260302T0000.original"
    d.mkdir(parents=True)
    for name, err, fin in (("T-open-C.aaaa.i1", None, "2026-01-01T00:00:00+00:00"),
                           ("T-open-C.bbbb.i1", None, "2026-01-02T00:00:00+00:00"),
                           ("T-open-C.cccc.i1", "exit 1", "2026-01-03T00:00:00+00:00"),
                           ("T-bundle-C.dddd.i2", None, "2026-01-01T00:00:00+00:00"),
                           ("T-bundle-C.eeee.i2", "timeout", "2026-01-05T00:00:00+00:00")):
        (d / f"{name}.jsonl").write_text("")
        (d / f"{name}.meta.json").write_text(json.dumps({"error": err, "started_at": fin, "finished_at": fin}))
    return d


def test_latest_skips_failures_and_keeps_newest(tmp_path):
    from research.traces import latest
    d = _runs(tmp_path)
    assert [p.name for p in latest(d.glob("*.jsonl"))] == ["T-bundle-C.dddd.i2.jsonl", "T-open-C.bbbb.i1.jsonl"]


def test_compile_inputs_and_gaps_use_latest(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from research import compile_skill, dataset, gaps
    from research.cli import app
    _runs(tmp_path)
    monkeypatch.chdir(tmp_path)
    seen = []
    monkeypatch.setattr(dataset, "load_targets", lambda p: [])
    monkeypatch.setattr(dataset, "load_frozen", lambda p: {})
    monkeypatch.setattr(compile_skill, "select_traces", lambda ts, lab, split: (seen.extend(t.trace_id for t in ts), ([], []))[1])
    compile_skill._inputs("r1")
    assert seen == ["r1/t01@20260302T0000.original/T-bundle-C.dddd.i2"]

    seen.clear()
    b = tmp_path / "research/dataset/bundles"
    b.mkdir(parents=True)
    (b / "t01@20260302T0000.original.json").write_text(json.dumps({"as_of": "2026-03-02T00:00:00Z", "items": []}))
    monkeypatch.setattr(gaps, "classify", lambda o, bt, *a: seen.append((o.trace_id.split("/")[-1], bt.trace_id.split("/")[-1])) or [])
    r = CliRunner().invoke(app, ["gaps", "--run-id", "r1"])
    assert r.exit_code == 0, r.output
    assert seen == [("T-open-C.bbbb.i1", "T-bundle-C.dddd.i2")]
