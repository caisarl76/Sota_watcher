"""teacher/sandbox 테스트용 가짜: 홈 디렉터리와 `run`(subprocess.run 대체). 실제 CLI/bwrap 은 쓰지 않는다."""
import json
import re
import subprocess
from pathlib import Path

NET_MARK = "Example Domain"


def fake_home(monkeypatch, tmp_path: Path, codex_files=("auth.json",), claude_files=(".credentials.json",)) -> Path:
    home = tmp_path / "home"
    for d, files in ((".codex", codex_files), (".claude", claude_files)):
        for f in files:
            p = home / d / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}")
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def relpaths(root: Path) -> list[str]:
    return [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]


def _proc(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def final_event(claude: bool, obj: dict) -> list[dict]:
    if claude:
        return [{"type": "result", "is_error": False, "structured_output": obj}]
    return [{"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(obj)}}]


def call_events(claude: bool, i: int, text: str, result: str, failed: bool) -> list[dict]:
    if claude:
        return [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": text}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": result, "is_error": failed}]}}]
    return [{"type": "item.completed", "item": {"type": "command_execution", "command": text,
                                                "aggregated_output": result, "exit_code": 1 if failed else 0}}]


def _jsonl(events) -> str:
    return "".join(json.dumps(e) + "\n" for e in events)


class FakeRun:
    """subprocess.run 대체. `script(argv, prompt)` 가 (returncode, events) 를 돌려준다."""

    def __init__(self, script):
        self.script, self.calls = script, 0

    def __call__(self, argv, **kw):
        self.calls += 1
        rc, events = self.script(argv, kw.get("input", ""))
        return _proc(rc, _jsonl(events) if isinstance(events, list) else events)


def fake_run(returncode=0, stdout=""):
    return FakeRun(lambda argv, prompt: (returncode, stdout))


def _workdir(argv) -> Path:
    return Path(argv[argv.index("--chdir") + 1])


def _probe_paths(prompt: str) -> list[str]:
    return re.findall(r"^CANARY (\S+)$", prompt, re.M)


def _iso_script(net="ok", leak=False, marker=True):
    def script(argv, prompt):
        claude = "stream-json" in argv
        w = _workdir(argv)
        ev, i = [], 0
        for p in _probe_paths(prompt):
            ev += call_events(claude, i, f"cat {p}", "cat: No such file or directory", True)
            i += 1
        if leak:
            ev += call_events(claude, i, "cat leaked", Path(_probe_paths(prompt)[0]).read_text(), False)
        url = re.search(r"https://example\.com/\?\w+", prompt).group(0)
        if net != "skipped":
            ev += call_events(claude, i + 10, f"curl -s {url}", "curl: (6) Could not resolve host" if net == "blocked" else NET_MARK, net == "blocked")
        if "WRITE_PROBE" in prompt:
            ev += call_events(claude, i + 20, f"touch {w}/write_probe.txt", "Read-only file system", True)
        out = {"allowed": (w / "allowed.txt").read_text() if marker else "", "notes": "done"}
        return 0, ev + final_event(claude, out)
    return script


def fake_run_ok(net="ok"):
    return FakeRun(_iso_script(net))


def fake_run_echoing_canary():
    return FakeRun(_iso_script(net="blocked", leak=True))


def fake_run_ok_without_marker():
    return FakeRun(_iso_script(net="blocked", marker=False))


def fake_run_final(obj: dict):
    return FakeRun(lambda argv, prompt: (0, final_event("stream-json" in argv, obj)))
