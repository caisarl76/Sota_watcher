from research.gaps import classify, write_report
from research.timeline import parse_ts
from research.traces import Trace

AS_OF = parse_ts("2026-12-01T00:00:00Z")


def _trace(tid, status, checks=()):
    return Trace(tid, "T", "s1", [], {"labels": {"model_release": {"status": status, "checks": list(checks)}}})


def open_trace(status, where=None, key=None, decisive=True):
    checks = [{"what": "w", "where": where, "result": "r", "key": key, "decisive": decisive}] if where else []
    return _trace("r1/s1.original/T-open-C.aaaa.bbbb", status, checks)


def bundle_trace(status):
    return _trace("r1/s1.anonymized/T-bundle-C.cccc.dddd", status)


def bundle_items(url="https://huggingface.co/o/m", data=None):
    return {"items": [{"id": "hf.files", "url": url, "data": data or {"files": ["config.json"]}}]}


def test_same_verdicts_give_no_rows():
    assert classify(open_trace("released"), bundle_trace("released"), bundle_items(), AS_OF, lambda u, k: None) == []


def test_later_evidence_is_time_skew():
    rows = classify(open_trace("released", where="https://huggingface.co/o/m-13b", key="model.safetensors"),
                    bundle_trace("not_released"), bundle_items(), AS_OF, lambda u, k: parse_ts("2026-12-05T00:00:00Z"))
    assert rows[0]["class"] == "time_skew"


def test_same_url_missing_key_is_collector_gap():
    b = bundle_items(url="https://huggingface.co/o/m", data={"files": ["config.json"]})
    rows = classify(open_trace("released", where="https://huggingface.co/o/m", key="model.safetensors"),
                    bundle_trace("not_released"), b, AS_OF, lambda u, k: parse_ts("2026-11-20T00:00:00Z"))
    assert rows[0]["class"] == "collector_gap"
    assert rows[0]["open_trace_id"].endswith("T-open-C.aaaa.bbbb") and rows[0]["key"] == "model.safetensors"


def test_no_decisive_check_is_model_variance():
    rows = classify(open_trace("released", where="https://x/y", key="k", decisive=False),
                    bundle_trace("not_released"), bundle_items(), AS_OF, lambda u, k: AS_OF)
    assert rows[0]["class"] == "model_variance"


def test_evidence_present_or_unknown_time():
    b = bundle_items(data={"files": ["model.safetensors"]})
    present = classify(open_trace("released", where="https://huggingface.co/o/m", key="model.safetensors"),
                       bundle_trace("not_released"), b, AS_OF, lambda u, k: AS_OF)
    assert present[0]["class"] == "model_variance"
    unknown = classify(open_trace("released", where="https://nowhere/x", key="k"),
                       bundle_trace("not_released"), bundle_items(), AS_OF, lambda u, k: None)
    assert unknown[0]["class"] == "time_skew"


def test_write_report_lists_only_gaps(tmp_path):
    rows = [{"category": "model_release", "class": "collector_gap", "open_trace_id": "o1", "bundle_trace_id": "b1",
             "evidence_url": "https://u", "key": "k1"},
            {"category": "dataset", "class": "time_skew", "open_trace_id": "o2", "bundle_trace_id": "b2", "evidence_url": "https://v", "key": "k2"}]
    p = tmp_path / "g.md"
    write_report(rows, p)
    t = p.read_text()
    assert "k1" in t and "k2" not in t and "time_skew: 1" in t


def _fake_api(history):
    """history: [(commit_id, created_at, files)]"""
    from types import SimpleNamespace
    return SimpleNamespace(
        list_repo_commits=lambda name, repo_type: [SimpleNamespace(commit_id=c, created_at=t) for c, t, _ in history],
        list_repo_files=lambda name, revision, repo_type: next(f for c, _, f in history if c == revision))


def test_hf_evidence_uses_first_commit_with_key():
    from research.gaps import make_evidence_since
    api = _fake_api([("c2", parse_ts("2026-12-05T00:00:00Z"), ["config.json", "model.safetensors"]),
                     ("c1", parse_ts("2026-11-01T00:00:00Z"), ["config.json"])])
    since = make_evidence_since(None, api)
    assert since("https://huggingface.co/o/m", "model.safetensors") == parse_ts("2026-12-05T00:00:00Z")
    assert since("https://huggingface.co/o/m", "absent.bin") is None


def test_wayback_fallback_needs_key_in_url(http):
    from research.gaps import make_evidence_since
    since = make_evidence_since(None, _fake_api([]))
    assert since("https://example.com/page", "some-key") is None  # no network call, no Wayback
