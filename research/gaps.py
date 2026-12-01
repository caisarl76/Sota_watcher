"""open/bundle 불일치 분류 (§7.2): collector_gap / time_skew / model_variance."""
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Callable

import httpx

from .bundle import GH_API, _first_capture, _gh, _ts
from .timeline import asset_exists_since
from .traces import Trace
from .types import CATEGORIES

REPORT = Path("research/out/collector_gaps.md")


def _decisive(t: Trace, cat: str) -> dict | None:
    cat_out = ((t.final or {}).get("labels") or {}).get(cat) or {}
    return next((c for c in cat_out.get("checks") or [] if c.get("decisive")), None)


def _in_bundle(bundle: dict, url: str, key: str) -> bool:
    """URL 이 같은 Item 의 data 안에 key 가 있어야 '있음'. URL 만 같고 key 가 없으면 없음."""
    return any(i.get("url") == url and key in json.dumps(i.get("data"), ensure_ascii=False)
               for i in bundle.get("items", []))


def classify(open_t: Trace, bundle_t: Trace, bundle: dict, as_of: datetime,
             evidence_since: Callable[[str, str], datetime | None]) -> list[dict]:
    rows = []
    o_lab = (open_t.final or {}).get("labels") or {}
    b_lab = (bundle_t.final or {}).get("labels") or {}
    for cat in CATEGORIES:
        if cat not in o_lab or cat not in b_lab or o_lab[cat].get("status") == b_lab[cat].get("status"):
            continue
        chk = _decisive(open_t, cat)
        url, key = (chk.get("where") or "", chk.get("key") or "") if chk else ("", "")
        if not chk:
            cls = "model_variance"
        elif _in_bundle(bundle, url, key):
            cls = "model_variance"
        else:
            since = evidence_since(url, key)
            cls = "collector_gap" if since is not None and since <= as_of else "time_skew"
        rows.append({"category": cat, "class": cls, "open_trace_id": open_t.trace_id,
                     "bundle_trace_id": bundle_t.trace_id, "evidence_url": url, "key": key})
    return rows


def write_report(rows: list[dict], path: Path = REPORT) -> Path:
    gaps = [r for r in rows if r["class"] == "collector_gap"]
    lines = ["# 수집기 누락", "", "| category | evidence_url | key | open trace | bundle trace |", "|---|---|---|---|---|"]
    lines += [f"| {r['category']} | {r['evidence_url']} | {r['key']} | {r['open_trace_id']} | {r['bundle_trace_id']} |" for r in gaps]
    lines += ["", *(f"- {c}: {sum(r['class'] == c for r in rows)}" for c in ("time_skew", "model_variance"))]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def make_evidence_since(client: httpx.Client) -> Callable[[str, str], datetime | None]:
    """실사용 evidence_since: GitHub 릴리스/asset 은 서버 시각, 그 밖에는 URL 의 첫 Wayback 캡처. 모르면 None."""
    def since(url: str, key: str) -> datetime | None:
        m = re.match(r"https?://github\.com/([^/]+)/([^/]+)/releases", url)
        if m:
            r = _gh(client, f"{GH_API}/repos/{m[1]}/{m[2]}/releases", params={"per_page": 100})
            if r.status_code == 200:
                for rel in r.json():
                    pub = _ts(rel.get("published_at"))
                    for a in rel.get("assets") or []:
                        if key and key in a.get("name", ""):
                            return asset_exists_since(_ts(a["created_at"]), pub)
                    if key and key in (rel.get("tag_name") or "") and pub:
                        return pub
        return _first_capture(client, re.sub(r"^https?://", "", url))
    return since
