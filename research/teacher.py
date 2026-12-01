"""teacher 실행 (§7.2): 격리 작업 디렉터리 + JSONL 저장. 실패는 예외 대신 output=None 으로 기록한다."""
import hashlib
import json
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import prompts, sandbox


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_one(condition: str, sample_id: str, form: str, files: dict[str, bytes], prompt: str, schema: dict,
            run_id: str, run: Callable = subprocess.run, timeout_s: int = 1800,
            runs_dir: Path = Path("research/runs")) -> dict:
    ph = hashlib.sha256((prompt + prompts._dump(schema)).encode()).hexdigest()[:8]  # R4
    key = f"{condition}.{ph}.{prompts.input_hash(files)}"
    path = Path(runs_dir) / run_id / f"{sample_id}.{form}" / f"{key}.jsonl"
    meta = path.with_suffix(".meta.json")
    if path.exists() and meta.exists():
        m = json.loads(meta.read_text())
        out = sandbox.final_json(sandbox.parse_events(path.read_text(encoding="utf-8")))
        if m.get("error") is None and out is not None:  # 기록된 실패는 다시 실행한다
            return {"output": out, **m}
    res = {"output": None, "error": None, "started_at": _now(), "finished_at": None}
    stdout = ""
    try:
        cli = sandbox._cond(condition)["cli"]
        with tempfile.TemporaryDirectory() as tmp:
            w = sandbox.prepare_workdir(Path(tmp) / "root", {**files, "schema.json": json.dumps(schema, ensure_ascii=False).encode()}, cli)
            p = sandbox.sandbox_run(sandbox.command(condition, w, w / "schema.json"), run, prompt, timeout_s, w, cli)
        stdout = p.stdout or ""
        if p.returncode != 0:
            res["error"] = f"exit {p.returncode}: {(p.stderr or '')[-300:]}"
        else:
            out = sandbox.final_json(sandbox.parse_events(stdout))
            missing = [k for k in schema.get("required", []) if out is not None and k not in out]
            if out is None:
                res["error"] = "no final JSON in output"
            elif missing:
                res["error"] = f"output missing required keys: {missing}"
            else:
                res["output"] = out
    except subprocess.TimeoutExpired:
        res["error"] = f"timeout after {timeout_s}s"
    except (OSError, ValueError) as e:
        res["error"] = f"{type(e).__name__}: {e}"
    res["finished_at"] = _now()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stdout, encoding="utf-8")
    meta.write_text(json.dumps({k: res[k] for k in ("error", "started_at", "finished_at")}))
    return res
