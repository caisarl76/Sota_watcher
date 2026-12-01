"""§6 익명형 변환: names 의 org/repo/title/authors 를 자리표시자로 바꾼다.

전체본(자르기 전)을 넣는다. 치환 뒤에 크기 상한을 적용하므로 이름이 잘린 경계에 남지 않는다.
"""
import json
import re
from pathlib import Path

from .bundle import _apply_caps

KEEP = ("sample_id", "target_id", "as_of", "form", "truncated")  # 식별자는 유지
_URL = re.compile(r"https?://[^\s<>\"')]+")


def _walker(names: dict):
    repl: dict[str, str] = {}
    for key, prefix in (("org", "ORG"), ("repo", "REPO"), ("authors", "AUTHOR")):
        for i, n in enumerate(names.get(key) or [], 1):
            if n:
                repl[n.lower()] = f"{prefix}_{i}"
    if names.get("title"):
        repl[names["title"].lower()] = "TITLE"
    if not repl:
        return lambda o: o
    alt = "|".join(re.escape(n) for n in sorted(repl, key=len, reverse=True))
    pat = re.compile(rf"(?<![A-Za-z0-9])(?:{alt})(?![A-Za-z0-9])", re.I)
    sub = lambda t: pat.sub(lambda m: repl[m.group(0).lower()], t)  # noqa: E731

    def text(s: str) -> str:
        out, pos = [], 0
        for m in _URL.finditer(s):  # URL 의 scheme://host 는 그대로 둔다
            out.append(sub(s[pos:m.start()]))
            u = m.group(0)
            i = u.find("/", u.index("//") + 2)
            out.append(u if i < 0 else u[:i] + sub(u[i:]))
            pos = m.end()
        out.append(sub(s[pos:]))
        return "".join(out)

    def walk(o):
        if isinstance(o, str):
            return text(o)
        if isinstance(o, dict):
            return {k: walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return o

    return walk


def anonymize(bundle: dict, names: dict, out_dir: Path | None = None) -> dict:
    walk = _walker(names)
    out = {k: (v if k in KEEP else walk(v)) for k, v in bundle.items()}
    out["items"], out["truncated"] = _apply_caps(out["items"])
    out["form"] = "anonymized"
    if out_dir is not None:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        (Path(out_dir) / f"{out['sample_id']}.anonymized.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return out


def anonymize_diff(diff: dict, names: dict) -> dict:
    """익명형 변경 프롬프트용: bundle_diff 결과를 같은 규칙으로 치환."""
    return _walker(names)(diff)
