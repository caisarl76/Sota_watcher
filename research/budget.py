"""예산 장부 (§10): 호출 전 예약, test 예비금, 첫 시도 우선 재시도 순서. HTTP 없음."""
from __future__ import annotations

import fcntl
import json
import random
from pathlib import Path
from typing import Callable, Literal, TypeVar

T = TypeVar("T")

# USD/토큰 (입력, 출력). Genon /v1/models, 2026-11-30.
PRICES: dict[str, tuple[float, float]] = {
    "anthropic/claude-haiku-5.5": (1e-7, 5e-7),
    "anthropic/claude-sonnet-5.5": (2e-6, 1e-5),
    "openai/gpt-6.1-sol": (2e-6, 1e-5),
    "openai/gpt-6.1-terra": (1e-6, 5e-6),
}


class BudgetExceeded(Exception):
    pass


def worst_cost(model: str, input_tokens: int, max_tokens: int) -> float:
    pin, pout = PRICES[model]
    return input_tokens * pin + max_tokens * pout


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _append(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(rec) + "\n")
        f.flush()


class Budget:
    def __init__(self, path: Path, cap_usd: float = 100.0, test_reserve_usd: float = 33.0):
        self.path, self.cap, self.reserve_usd = Path(path), cap_usd, test_reserve_usd
        # 장부를 쓰는 객체는 하나뿐 (rid 충돌·예산 이중 사용 방지). 잠금은 객체가 사는 동안 유지된다.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = open(self.path.with_name(self.path.name + ".lock"), "a")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._lock.close()
            raise RuntimeError(f"another Genon run is active ({self.path})") from None
        self.rows: dict[str, dict] = {}  # 같은 rid 는 마지막 줄이 이긴다
        for r in _read_jsonl(self.path):
            self.rows[r["rid"]] = r

    def close(self) -> None:
        self._lock.close()  # 잠금 해제

    def __enter__(self) -> "Budget":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def spent(self, phase: str | None = None) -> float:
        # 정산 전(또는 actual=None) 예약은 예약액으로 센다
        return sum(r["reserved"] if r["actual"] is None else r["actual"]
                   for r in self.rows.values() if phase is None or r["phase"] == phase)

    def reserve(self, worst_usd: float, phase: Literal["build", "test"]) -> str:
        limit = self.cap - (self.reserve_usd if phase == "build" else 0.0)
        if self.spent() + worst_usd > limit + 1e-9:
            raise BudgetExceeded(f"{phase}: {self.spent():.4f}+{worst_usd:.4f} > {limit:.2f}")
        rid = f"r{len(self.rows)}"
        self.rows[rid] = {"rid": rid, "phase": phase, "reserved": worst_usd, "actual": None}
        _append(self.path, self.rows[rid])
        return rid

    def settle(self, rid: str, actual_usd: float | None) -> None:
        self.rows[rid]["actual"] = actual_usd
        _append(self.path, self.rows[rid])


def run_ordered(jobs: list[str], call: Callable[[str], T | None], state_path: Path,
                seed: int = 0, max_retries: int = 2) -> dict[str, T | None]:
    """시도는 call 이 돌아온 뒤에만 기록한다(ok true/false). 호출 도중 죽으면 기록이 없어
    그 job 은 첫 시도로 남고 재시도 칸도 쓰지 않는다. 돈은 Budget 장부의 미정산 예약이
    예약액으로 이미 센다. BudgetExceeded 는 시도로 기록하지 않고 전체를 멈춘다. 다른 예외
    (genon.GenonUnavailable, KeyboardInterrupt 등)도 시도로 기록하지 않고 그대로 올린다.
    이전 실행에서 성공한 job 은 호출하지 않고 반환 dict 에도 넣지 않는다
    (호출자가 자기 파일에서 읽는다)."""
    attempts = {j: 0 for j in jobs}
    done: set[str] = set()
    for r in _read_jsonl(state_path):
        j = r["job"]
        if j not in attempts:
            continue
        if r["ok"]:
            done.add(j)
        else:
            attempts[j] += 1
    out: dict[str, T | None] = {j: None for j in jobs if j not in done}

    def attempt(j: str) -> bool:
        """False 면 예산 초과로 전체 중단."""
        try:
            res = call(j)
        except BudgetExceeded:
            return False
        attempts[j] += 1
        if res is not None:
            out[j] = res
            done.add(j)
        _append(state_path, {"job": j, "attempt": attempts[j], "ok": res is not None})
        return True

    for j in jobs:
        if j not in done and attempts[j] == 0 and not attempt(j):
            return out
    rng = random.Random(seed)
    while True:
        todo = [j for j in jobs if j not in done and 1 <= attempts[j] <= max_retries]
        if not todo:
            return out
        rng.shuffle(todo)
        for j in todo:
            if not attempt(j):
                return out
