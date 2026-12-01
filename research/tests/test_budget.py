import pytest

from research.budget import Budget, BudgetExceeded, run_ordered


def test_build_cannot_touch_test_reserve(tmp_path):
    b = Budget(tmp_path / "l.jsonl", cap_usd=100, test_reserve_usd=33)
    b.reserve(60, "build")
    with pytest.raises(BudgetExceeded):
        b.reserve(8, "build")
    b.reserve(33, "test")


def test_timeout_counts_reserved(tmp_path):
    b = Budget(tmp_path / "l.jsonl")
    rid = b.reserve(0.5, "build"); b.settle(rid, None)
    assert b.spent() == pytest.approx(0.5)


def test_ledger_reload(tmp_path):
    p = tmp_path / "l.jsonl"
    b = Budget(p); rid = b.reserve(1.0, "build"); b.settle(rid, 0.2)
    del b  # 장부 쓰기는 한 객체만 (잠금)
    assert Budget(p).spent() == pytest.approx(0.2)


def test_first_attempts_before_retries(tmp_path):
    order = []
    def call(j):
        order.append(j); return None if (j == "a" and order.count("a") == 1) else j
    out = run_ordered(["a", "b", "c"], call, tmp_path / "s.jsonl")
    assert order[:3] == ["a", "b", "c"] and out == {"a": "a", "b": "b", "c": "c"}


def test_budget_exhaustion_stops_retries(tmp_path):
    def call(j):
        if j == "b": raise BudgetExceeded()
        return None
    out = run_ordered(["a", "b"], call, tmp_path / "s.jsonl")
    assert out == {"a": None, "b": None}


def test_resume_keeps_first_attempts_first(tmp_path):
    seen = []
    def call1(j):
        seen.append(j)
        if j == "c": raise KeyboardInterrupt
        return None if j == "a" else j
    with pytest.raises(KeyboardInterrupt):
        run_ordered(["a", "b", "c", "d"], call1, tmp_path / "s.jsonl")
    seen.clear()
    run_ordered(["a", "b", "c", "d"], lambda j: (seen.append(j), j)[1], tmp_path / "s.jsonl")
    assert "b" not in seen and seen.index("d") < seen.index("a")
    assert seen.index("c") < seen.index("a")   # 남은 첫 시도(c, d)가 재시도(a)보다 먼저


def test_second_budget_on_same_ledger_is_refused(tmp_path):
    p = tmp_path / "l.jsonl"
    b = Budget(p)
    with pytest.raises(RuntimeError, match="another Genon run is active"):
        Budget(p)  # 다른 open file description → flock 충돌
    del b
    Budget(p)  # 앞 객체가 사라지면 잠금이 풀린다
