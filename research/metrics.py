"""§8 지표. 순수 함수, stdlib 만 쓴다.

빈 분모(예: 정답 released 칸이 없음)는 모두 float("nan") 을 돌려준다. gap_closure 만 §8 규정대로 None("해당 없음").
preds 형식 (None 이나 누락 키 = 응답 없음, 틀린 것으로 센다):
- 상태: {sample_id: {cat: status} | None}
- 변경: {pair_id: {"changes": {cat: value}, "docs_only": ...} | None}
정답 docs_only 쌍에서 응답이 없으면 docs_only 오탐으로 센다.
"""
import random
from typing import Callable

from research.types import CATEGORIES

NAN = float("nan")


def _tid(sample_id: str) -> str:
    return sample_id.split("@", 1)[0]


def _ratio(num: int, den: int) -> float:
    return num / den if den else NAN


def state_cells(labels, preds, sample_ids):
    cells = []
    for sid in sample_ids:
        p = preds.get(sid)
        for cat, cell in labels["states"].get(sid, {}).items():
            if cell["status"] != "unclear":
                cells.append((_tid(sid), cat, cell["status"], None if p is None else p.get(cat)))
    return cells


def excluded_unclear_count(labels, sample_ids) -> int:
    return sum(c["status"] == "unclear" for sid in sample_ids for c in labels["states"].get(sid, {}).values())


def S(cells) -> float:
    return _ratio(sum(c[3] == c[2] for c in cells), len(cells))


def release_recall(cells) -> float:
    g = [c for c in cells if c[2] == "released"]
    return _ratio(sum(c[3] == "released" for c in g), len(g))


def false_positive_rate(cells) -> float:
    g = [c for c in cells if c[2] == "not_released"]
    return _ratio(sum(c[3] == "released" for c in g), len(g))


def unclear_rate(cells) -> float:
    return _ratio(sum(c[3] == "unclear" for c in cells), len(cells))


def missing_count(cells) -> int:
    return sum(c[3] is None for c in cells)


def change_metrics(labels, preds, pair_ids) -> dict:
    """preds[pair_id] = {"changes": {cat: value}, ...} | None. 응답 없음은 칸 오답, docs_only 쌍은 오탐으로 센다."""
    ok = n = upd = upd_hit = do = do_fp = miss = 0
    for pid in pair_ids:
        miss += preds.get(pid) is None
        gold = labels["changes"][pid]
        pc = (preds.get(pid) or {}).get("changes")
        got = {c: (pc or {}).get(c) for c in CATEGORIES}
        for c in CATEGORIES:
            n += 1
            ok += got[c] == gold["changes"][c]
            if gold["changes"][c] == "updated":
                upd += 1
                upd_hit += got[c] == "updated"
        if gold["docs_only"]:
            do += 1
            do_fp += pc is None or any(got[c] != "unchanged" for c in CATEGORIES)
    return {"cell_accuracy": _ratio(ok, n), "docs_only_fp": _ratio(do_fp, do), "updated_recall": _ratio(upd_hit, upd),
            "missing": miss}


def gap_closure(s_card: float, s_x: float, s_teacher: float) -> float | None:
    if s_teacher - s_card < 0.02:
        return None
    return (s_x - s_card) / (s_teacher - s_card)


def cluster_bootstrap(cells_by_cond: dict[str, list], stat: Callable[[dict[str, list]], float],
                      n: int = 2000, seed: int = 0, min_valid: float = 0.95) -> tuple[float, float, float]:
    """대상 id 복원 추출, 모든 조건에 같은 추출 적용(짝지음). (point, lo2.5, hi97.5).
    - point 가 None/nan 이면 (point, nan, nan).
    - stat 이 정의된(None/nan 아닌) 재표집이 min_valid * n 보다 적으면 (point, nan, nan):
      정의되지 않은 재표집을 버리면 구간이 한쪽으로 잘리기 때문이다 (예: gap_closure 의 "해당 없음").
    - 그 밖에는 정의된 재표집들의 백분위수."""
    by_t = {k: {} for k in cells_by_cond}
    for k, cells in cells_by_cond.items():
        for c in cells:
            by_t[k].setdefault(c[0], []).append(c)
    targets = sorted({t for d in by_t.values() for t in d})
    rng = random.Random(seed)
    vals = []
    for _ in range(n):
        pick = [rng.choice(targets) for _ in targets]
        v = stat({k: [c for t in pick for c in d.get(t, [])] for k, d in by_t.items()})
        if v is not None and v == v:
            vals.append(v)
    vals.sort()
    point = stat({k: list(v) for k, v in cells_by_cond.items()})
    if point is None or point != point or len(vals) < min_valid * n:
        return point, NAN, NAN
    m = len(vals) - 1
    return point, vals[round(0.025 * m)], vals[round(0.975 * m)]
