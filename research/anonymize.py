"""§6 익명형 변환: names 의 org/repo/title/authors 를 자리표시자로 바꾼다."""
import json
import re
from pathlib import Path

KEEP = ("sample_id", "target_id", "as_of", "form")  # 식별자는 유지


def anonymize(bundle: dict, names: dict, out_dir: Path | None = None) -> dict:
    repl: dict[str, str] = {}
    for key, prefix in (("org", "ORG"), ("repo", "REPO"), ("authors", "AUTHOR")):
        for i, n in enumerate(names.get(key) or [], 1):
            if n:
                repl[n.lower()] = f"{prefix}_{i}"
    if names.get("title"):
        repl[names["title"].lower()] = "TITLE"
    if not repl:
        out = {**bundle, "form": "anonymized"}
    else:
        pat = re.compile("|".join(re.escape(n) for n in sorted(repl, key=len, reverse=True)), re.I)

        def walk(o):
            if isinstance(o, str):
                return pat.sub(lambda m: repl[m.group(0).lower()], o)
            if isinstance(o, dict):
                return {k: walk(v) for k, v in o.items()}
            if isinstance(o, list):
                return [walk(v) for v in o]
            return o

        out = {k: (v if k in KEEP else walk(v)) for k, v in bundle.items()}
        out["form"] = "anonymized"
    if out_dir is not None:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        (Path(out_dir) / f"{out['sample_id']}.anonymized.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return out
