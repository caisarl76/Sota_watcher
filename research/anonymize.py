"""§6 익명형 변환: names 의 org/repo/title/authors 를 자리표시자로 바꾼다.

전체본(자르기 전)을 넣는다. 치환 뒤에 크기 상한을 적용하므로 이름이 잘린 경계에 남지 않는다.
"""
import json
import re
from pathlib import Path

from .bundle import _apply_caps

KEEP = ("sample_id", "target_id", "as_of", "form", "truncated")  # 식별자는 유지
STRUCTURAL = ("id", "kind", "source", "evidence_type")  # 항목의 구조 필드는 치환하지 않는다
_URL = re.compile(r"https?://[^\s<>\"')]+")
PLATFORM_DOMAINS = {"github.com", "github.io", "githubusercontent.com", "huggingface.co", "hf.co", "arxiv.org",
                    "google.com", "googleusercontent.com", "archive.org", "dropbox.com", "1drv.ms",
                    "onedrive.live.com"}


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

    def host(h: str) -> str:
        """플랫폼 도메인(마지막 두 라벨)은 유지하고 왼쪽 라벨만 치환. 그 밖의 도메인은 TLD 만 유지."""
        labels = h.split(".")
        keep = 2 if ".".join(labels[-2:]).lower() in PLATFORM_DOMAINS else 1
        return ".".join([sub(l) for l in labels[:-keep]] + labels[-keep:]) if len(labels) > keep else h

    def text(s: str) -> str:
        out, pos = [], 0
        for m in _URL.finditer(s):
            out.append(sub(s[pos:m.start()]))
            u = m.group(0)
            h = u.index("//") + 2
            e = re.search(r"[/:?#]", u[h:])
            e = h + e.start() if e else len(u)
            out.append(u[:h] + host(u[h:e]) + sub(u[e:]))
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
    out["items"] = [{**walk({k: v for k, v in it.items() if k not in STRUCTURAL}),
                     **{k: it[k] for k in STRUCTURAL if k in it}} for it in bundle["items"]]
    out["items"], out["truncated"] = _apply_caps(out["items"])
    out["form"] = "anonymized"
    if out_dir is not None:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        (Path(out_dir) / f"{out['sample_id']}.anonymized.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return out


def anonymize_diff(diff: dict, names: dict) -> dict:
    """익명형 변경 프롬프트용: bundle_diff 결과를 같은 규칙으로 치환."""
    return _walker(names)(diff)
