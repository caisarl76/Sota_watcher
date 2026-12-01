import json

import httpx
import pytest

from research.budget import Budget, run_ordered, worst_cost
from research.genon import ENDPOINT, call

SCHEMA = {"type": "object"}


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("GENON_API_KEY", "test-key")


def ok_response(cost=0.01, content='{"labels": {}}'):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": {"cost": cost}})


def ledger_rows(b):
    return [json.loads(line) for line in b.path.read_text().splitlines() if line.strip()]


def last_rows(b):
    return list({r["rid"]: r for r in ledger_rows(b)}.values())


def test_call_settles_usage_cost(http, tmp_path):
    http.post(ENDPOINT).mock(return_value=ok_response(0.0123))
    b = Budget(tmp_path / "l.jsonl")
    r = call("haiku", "p", {"type": "object"}, b, "build")
    assert r.output == {"labels": {}} and b.spent() == pytest.approx(0.0123)
    body = json.loads(http.calls[0].request.content)
    assert body["response_format"]["json_schema"]["strict"] is True
    assert http.calls[0].request.headers["authorization"] == "Bearer test-key"


def test_invalid_json_is_missing(http, tmp_path):
    http.post(ENDPOINT).mock(return_value=ok_response(0.02, content="not json"))
    b = Budget(tmp_path / "l.jsonl")
    r = call("haiku", "p", SCHEMA, b, "build")
    assert r.output is None and r.error == "invalid_json" and b.spent() == pytest.approx(0.02)


def test_timeout_then_retry_two_sends_two_reservations(http, tmp_path):
    route = http.post(ENDPOINT).mock(side_effect=[httpx.ReadTimeout("t"), ok_response(cost=0.01)])
    b = Budget(tmp_path / "l.jsonl")
    run_ordered(["j"], lambda j: call("haiku", "p", SCHEMA, b, "test").output, tmp_path / "s.jsonl")
    rows = last_rows(b)
    assert route.call_count == 2 and len(rows) == 2
    first = rows[0]
    assert first["actual"] is None  # 타임아웃: 미정산 예약이 예약액으로 계산된다
    assert b.spent() == pytest.approx(first["reserved"] + 0.01)
    assert first["reserved"] >= worst_cost("anthropic/claude-haiku-5.5", len(json.dumps(SCHEMA)), 2000)


def test_key_not_in_result(http, tmp_path):
    http.post(ENDPOINT).mock(return_value=httpx.Response(401, json={"error": "bad key test-key"}))
    r = call("haiku", "p", SCHEMA, Budget(tmp_path / "l.jsonl"), "build")
    assert r.output is None and r.error and "test-key" not in repr(r)


@pytest.mark.parametrize("bad", [float("nan"), -0.5, True])
def test_bad_usage_cost_settles_reserved(http, tmp_path, bad):
    raw = {"choices": [{"message": {"content": '{"labels": {}}'}}], "usage": {"cost": bad}}
    http.post(ENDPOINT).mock(return_value=httpx.Response(200, content=json.dumps(raw).encode()))
    b = Budget(tmp_path / "l.jsonl")
    r = call("haiku", "p", SCHEMA, b, "build")
    row = last_rows(b)[0]
    assert r.cost is None and row["actual"] is None and b.spent() == pytest.approx(row["reserved"])


def test_redirect_is_not_followed(http, tmp_path):
    route = http.post(ENDPOINT).mock(return_value=httpx.Response(307, headers={"Location": ENDPOINT + "2"}))
    other = http.post(ENDPOINT + "2").mock(return_value=ok_response())
    r = call("haiku", "p", SCHEMA, Budget(tmp_path / "l.jsonl"), "build")
    assert route.call_count == 1 and other.call_count == 0
    assert r.output is None and r.error == "http_307"
