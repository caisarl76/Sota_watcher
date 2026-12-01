"""§7.1 변경 쌍의 코드 계산 차이. 자르기 전 전체본끼리 비교하고, 결과만 자른다."""
import difflib

LIST_CAP = 100
README_CAP = 4096


def _collect(b: dict, kind: str, field: str, key: str | None = None) -> list[str]:
    out: list[str] = []
    for it in b["items"]:
        if it["kind"] == kind:
            v = it["data"].get(field)
            out += v if isinstance(v, list) else [v]
    return out


def _readme(b: dict) -> str:
    return next((it["data"]["text"] for it in b["items"] if it["kind"] == "readme"), "")


def bundle_diff(prev_full: dict, cur_full: dict) -> dict:
    trunc: dict = {}
    out: dict = {}
    for name, kind, field in (("tree", "tree", "paths"), ("releases", "release", "tag"),
                              ("assets", "asset", "name"), ("hf_files", "hf_files", "files")):
        a, b = set(_collect(prev_full, kind, field)), set(_collect(cur_full, kind, field))
        side = {}
        for k, vals in (("added", sorted(b - a)), ("removed", sorted(a - b))):
            if len(vals) > LIST_CAP:
                trunc[f"{name}.{k}"] = len(vals)
            side[k] = vals[:LIST_CAP]
        out[name] = side
    d = "".join(difflib.unified_diff(_readme(prev_full).splitlines(True), _readme(cur_full).splitlines(True),
                                     "prev", "cur", n=1))
    raw = d.encode()
    if len(raw) > README_CAP:
        trunc["readme_diff"] = len(raw)
        d = raw[:README_CAP].decode(errors="ignore")
    out["readme_diff"] = d
    out["truncated"] = trunc
    return out
