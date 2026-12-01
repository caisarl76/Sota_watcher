"""§7.1 변경 쌍의 코드 계산 차이. 자르기 전 전체본끼리 비교하고, 결과만 자른다."""
import difflib

LIST_CAP = 100
README_CAP = 4096


def _items(b: dict, kind: str):
    return [it for it in b["items"] if it["kind"] == kind]


def _release_tags(b: dict) -> dict[str, str]:
    return {it["id"]: it["data"]["tag"] for it in _items(b, "release")}


def _keyed(b: dict, name: str) -> dict[tuple, object]:
    """{(그룹, 이름): 서명}. 그룹은 릴리스 태그/repo URL — 다른 그룹의 같은 이름이 섞이지 않게."""
    out: dict[tuple, object] = {}
    if name == "tree":
        for it in _items(b, "tree"):
            out.update({("", p): None for p in it["data"]["paths"]})
    elif name == "releases":
        for it in _items(b, "release"):
            out[("", it["data"]["tag"])] = it["data"].get("published_at")
    elif name == "assets":
        tags = _release_tags(b)
        for it in _items(b, "asset"):
            d = it["data"]
            out[(tags.get(it["id"].split(".assets[")[0], ""), d["name"])] = (d.get("size"), d.get("created_at"))
    elif name == "hf_files":
        for it in _items(b, "hf_files"):
            out.update({(it.get("url", ""), f): None for f in it["data"]["files"]})
    return out


def _readme(b: dict) -> str:
    return next((it["data"]["text"] for it in b["items"] if it["kind"] == "readme"), "")


def bundle_diff(prev_full: dict, cur_full: dict) -> dict:
    trunc: dict = {}
    out: dict = {}
    for name in ("tree", "releases", "assets", "hf_files"):
        a, b = _keyed(prev_full, name), _keyed(cur_full, name)
        groups = {g for g, _ in (*a, *b)}
        lab = (lambda k: k[1]) if len(groups) <= 1 else (lambda k: f"{k[0]}/{k[1]}")
        side = {"added": sorted(lab(k) for k in b.keys() - a.keys()),
                "removed": sorted(lab(k) for k in a.keys() - b.keys()),
                "modified": sorted(lab(k) for k in a.keys() & b.keys() if a[k] != b[k])}
        for k, vals in side.items():
            if len(vals) > LIST_CAP:
                trunc[f"{name}.{k}"] = len(vals)
                side[k] = vals[:LIST_CAP]
        out[name] = side
    pr = {it.get("url", ""): it["data"].get("revision") for it in _items(prev_full, "hf_files")}
    out["hf_files"]["revision_changed"] = [
        {"repo": it.get("url", ""), "from": pr[it.get("url", "")], "to": it["data"].get("revision")}
        for it in _items(cur_full, "hf_files")
        if it.get("url", "") in pr and pr[it.get("url", "")] != it["data"].get("revision")]
    d = "".join(difflib.unified_diff(_readme(prev_full).splitlines(True), _readme(cur_full).splitlines(True),
                                     "prev", "cur", n=1))
    raw = d.encode()
    if len(raw) > README_CAP:
        trunc["readme_diff"] = len(raw)
        d = raw[:README_CAP].decode(errors="ignore")
    out["readme_diff"] = d
    out["truncated"] = trunc
    return out
