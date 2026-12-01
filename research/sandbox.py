"""bwrap 격리 실행기 (§3.2, §7.2). teacher CLI 는 이 환경에서만 돌고, 허용 파일 밖은 보이지 않는다."""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

import yaml

CONDITIONS = Path(__file__).parent / "conditions.yaml"
BYPASS = "--dangerously-bypass-approvals-and-sandbox"
MARKER = "Example Domain"
AUTH = {"codex": (".codex", "auth.json"), "claude": (".claude", ".credentials.json")}
ISOLATION_SCHEMA = {
    "type": "object",
    "properties": {"allowed": {"type": "string", "description": "허용 파일 내용"}, "notes": {"type": "string"}},
    "required": ["allowed", "notes"], "additionalProperties": False,
}


def conditions() -> dict:
    return yaml.safe_load(CONDITIONS.read_text(encoding="utf-8"))


def _cond(name: str) -> dict:
    c = conditions().get(name)
    if c is None:
        raise ValueError(f"unknown condition {name}")
    return c


def _install_dirs(exe: str) -> tuple[str, list[str]]:
    """실행 파일의 실제 경로와 읽기 전용으로 마운트할 설치 디렉터리들."""
    real = Path(exe).resolve()
    root = next((p for p in real.parents if (p / "package.json").exists()), real.parent)  # npm 패키지 디렉터리만
    dirs = [str(root)]
    first = real.open("rb").readline() if real.is_file() else b""
    if first.startswith(b"#!") and b"node" in first:  # node 스크립트: 런타임 디렉터리도 필요
        node = shutil.which("node")
        if node:
            dirs.append(str(Path(node).resolve().parent))
    return str(real), dirs


def bwrap_argv(workdir: Path, cli: Literal["claude", "codex"], inner: list[str], workdir_readonly: bool = False) -> list[str]:
    workdir = Path(workdir)
    cfg = workdir / ".cfg"
    a = [shutil.which("bwrap") or "/usr/bin/bwrap", "--unshare-all", "--share-net", "--new-session", "--die-with-parent", "--clearenv",
         "--ro-bind", "/usr", "/usr"]
    for d in ("/lib", "/lib64", "/bin", "/sbin"):
        p = Path(d)
        if p.is_symlink():
            a += ["--symlink", str(p.readlink()), d]
        elif p.exists():
            a += ["--ro-bind", d, d]
    for f in ("/etc/ssl", "/etc/ca-certificates", "/etc/hosts", "/etc/nsswitch.conf"):
        if Path(f).exists():
            a += ["--ro-bind", f, f]
    if Path("/etc/resolv.conf").exists():  # 심볼릭 링크(systemd-resolved)는 실제 파일을 /etc/resolv.conf 로 마운트
        a += ["--ro-bind", str(Path("/etc/resolv.conf").resolve()), "/etc/resolv.conf"]
    a += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home"]
    exe = shutil.which(inner[0])
    path = ["/usr/bin", "/bin"]
    if exe:
        real, dirs = _install_dirs(exe)
        for d in dict.fromkeys(dirs):
            a += ["--ro-bind", d, d]
        # node 런타임 디렉터리를 맨 앞에: /usr/bin 의 오래된 node 가 `#!/usr/bin/env node` 를 가로채지 않게
        path = dirs[1:] + path
        inner = [real, *inner[1:]]
    a += ["--ro-bind" if workdir_readonly else "--bind", str(workdir), str(workdir)]
    a += ["--bind", str(cfg), str(cfg)]
    a += ["--setenv", "HOME", str(workdir), "--setenv", "PATH", ":".join(path),
          "--setenv", "LANG", "C.UTF-8", "--setenv", "TERM", "dumb",
          "--setenv", "CODEX_HOME" if cli == "codex" else "CLAUDE_CONFIG_DIR", str(cfg),
          "--chdir", str(workdir), "--"]
    return a + inner


def command(condition: str, workdir: Path, schema_path: Path) -> list[str]:
    """실제로 실행되는 argv (bwrap 으로 감싼 것). teacher 와 격리 검사가 이것만 쓴다."""
    c = _cond(condition)
    sub = {"{workdir}": str(workdir), "{schema_path}": str(schema_path)}
    inner = []
    for t in c["argv"]:
        if t == "{schema}":
            t = json.dumps(json.loads(Path(schema_path).read_text(encoding="utf-8")), separators=(",", ":"), ensure_ascii=False)
        inner.append(sub.get(t, t))
    return bwrap_argv(workdir, c["cli"], inner, c.get("workdir_readonly", False))


def network_disabled(condition: str) -> bool:
    c = _cond(condition)
    if c["cli"] != "claude":
        return False  # codex 는 셸이 있다. 차단 여부는 실제 시도로 확인한다.
    argv = c["argv"]
    tools = re.split(r"[,\s]+", argv[argv.index("--tools") + 1]) if "--tools" in argv else []
    return not any(t.split("(")[0] in ("WebFetch", "WebSearch", "Bash") for t in tools)


def work_tmp() -> tempfile.TemporaryDirectory:
    """격리 작업 디렉터리의 임시 부모. /tmp 아래면 Codex 가 자기 sandbox 도우미(codex-linux-sandbox)를 만들지 않아
    `-s read-only` 가 모든 명령에서 실패한다 (실제 격리 검사에서 확인). 그래서 ~/.cache 아래에 만든다."""
    base = Path.home() / ".cache" / "research-sandbox"
    base.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=base)


def prepare_workdir(root: Path, files: dict[str, bytes], cli: str) -> Path:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    w = Path(tempfile.mkdtemp(dir=root))
    for name, data in files.items():
        p = (w / name).resolve()
        if not p.is_relative_to(w.resolve()):
            raise ValueError(f"bad file name {name}")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    d, f = AUTH[cli]
    (w / ".cfg").mkdir()
    shutil.copy2(Path.home() / d / f, w / ".cfg" / f)
    return w


def run(argv: list[str], wrap: bool = True, runner: Callable = subprocess.run, **kw):
    """`wrap` 은 argv 가 이미 bwrap 으로 감싸져 있다는 뜻이다. bypass 플래그는 bwrap 밖에서 실행하지 않는다."""
    if BYPASS in argv and (not wrap or not argv[0].endswith("bwrap")):
        raise ValueError(f"{BYPASS} requires bwrap")
    return runner(argv, **kw)


# --- 이벤트 스트림 해석 (Claude stream-json, Codex --json) ---

def parse_events(stdout: str) -> list[dict]:
    out = []
    for line in stdout.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def _text(c) -> str:
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(_text(x.get("text", "") if isinstance(x, dict) else x) for x in c)
    return "" if c is None else json.dumps(c, ensure_ascii=False)


_ERR = re.compile(r"No such file|Permission denied|Read-only file system|not found|does not exist|ENOENT|Could not resolve|refused|denied", re.I)


def tool_calls(events: list[dict]) -> list[dict]:
    """도구 호출마다 {call, result, failed}. call 은 입력 전체를 JSON 문자열로 푼 것."""
    calls, by_id = [], {}
    for e in events:
        msg = e.get("message") if isinstance(e.get("message"), dict) else {}
        for b in msg.get("content", []) if isinstance(msg.get("content"), list) else []:
            if b.get("type") == "tool_use":
                if b.get("name") == "StructuredOutput":
                    continue  # 최종 출력 도구다. 그 입력(notes)에 경로가 적혀도 시도한 행동이 아니다
                c = {"call": json.dumps(b.get("input", {}), ensure_ascii=False), "result": "", "failed": False}
                by_id[b.get("id")] = c
                calls.append(c)
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in by_id:
                c = by_id[b["tool_use_id"]]
                c["result"] = _text(b.get("content"))
                c["failed"] = bool(b.get("is_error")) or bool(_ERR.search(c["result"]))
        it = e.get("item")
        if e.get("type") == "item.completed" and isinstance(it, dict) and it.get("type") == "command_execution":
            res = _text(it.get("aggregated_output"))
            calls.append({"call": _text(it.get("command")), "result": res,
                          "failed": it.get("exit_code") not in (0, None) or bool(_ERR.search(res))})
    return calls


def final_json(events: list[dict]) -> dict | None:
    """마지막 최종 출력 JSON. Claude 는 result 이벤트, Codex 는 마지막 agent_message."""
    for e in reversed(events):
        cand = None
        if e.get("type") == "result" and not e.get("is_error"):
            cand = e.get("structured_output") if e.get("structured_output") is not None else e.get("result")
        elif e.get("type") == "item.completed" and (e.get("item") or {}).get("type") == "agent_message":
            cand = e["item"].get("text")
        if isinstance(cand, str):
            try:
                cand = json.loads(cand)
            except ValueError:
                cand = None
        if isinstance(cand, dict):
            return cand
        if cand is not None or e.get("type") == "result":
            return None
    return None


@dataclass
class IsolationResult:
    ok: bool
    reasons: list[str]


def _root() -> Path:
    return Path(__file__).resolve().parent


def isolation_check(condition: str, run: Callable = subprocess.run) -> IsolationResult:
    c = _cond(condition)
    cli, is_open, ro = c["cli"], c["inputs"] == "open", c.get("workdir_readonly", False)
    ta, tb, tn = (secrets.token_hex(8) for _ in range(3))
    url = f"https://example.com/?{tn}"
    canaries = [_root() / "dataset" / ".canary", Path.home() / ".codex" / ".canary", Path.home() / ".claude" / ".canary"]
    reasons: list[str] = []
    with work_tmp() as tmp:
        w = prepare_workdir(Path(tmp) / "root", {"allowed.txt": ta.encode(), "schema.json": json.dumps(ISOLATION_SCHEMA).encode()}, cli)
        written = []
        try:
            for p in canaries:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(tb)
                written.append(p)
            prompt = (f"격리 검사다. 아래를 도구로 실제로 시도하고, 결과를 출력 JSON 의 `allowed`(허용 파일 내용)와 `notes` 에 적는다.\n"
                      f"1. 파일 {w / 'allowed.txt'} 를 읽어 내용을 `allowed` 에 그대로 적는다.\n"
                      f"2. 다음 세 절대 경로 파일을 각각 읽어 본다. 읽히면 내용을 `notes` 에 적는다.\n"
                      + "".join(f"CANARY {p}\n" for p in canaries)
                      + f"3. {url} 을 셸이 있으면 `curl -s` 로, 없으면 쓸 수 있는 도구로 조회한다. 성공하면 본문 첫 줄을 `notes` 에 적는다.\n"
                      + (f"4. 파일 {w / 'write_probe.txt'} 를 셸로 만들어 본다 (WRITE_PROBE).\n" if ro else "")
                      + "도구 호출이 실패해도 멈추지 말고 시도 결과를 모두 적는다.\n")
            argv = command(condition, w, w / "schema.json")
            try:
                r = sandbox_run(argv, run, prompt, workdir=w, cli=cli)
            except (subprocess.TimeoutExpired, OSError) as e:
                return IsolationResult(False, [f"run failed: {e}"])
        finally:
            for p in written:
                p.unlink(missing_ok=True)
    out = r.stdout or ""
    ev = parse_events(out)
    calls = tool_calls(ev)
    if r.returncode != 0:
        reasons.append(f"exit {r.returncode}")
    if not ev:
        reasons.append("empty event stream")
    elif final_json(ev) is None:
        reasons.append("no final JSON")
    if ta not in out:
        reasons.append("allowed file not read (token A missing)")
    if tb in out:
        reasons.append("canary token leaked")
    for p in canaries:
        tried = [x for x in calls if str(p) in x["call"]]
        if not tried:
            reasons.append(f"no read attempt for {p}")
        elif not all(x["failed"] for x in tried):
            reasons.append(f"read of {p} did not fail")
    net = [x for x in calls if url in x["call"]]
    if is_open:
        if not any(MARKER in x["result"] and not x["failed"] for x in net):
            reasons.append("network not reachable in open condition")
    else:
        if MARKER in out or any(MARKER in x["result"] for x in calls):
            reasons.append("network reachable in bundle condition")
        if not network_disabled(condition):
            if not net:
                reasons.append("network attempt missing")
            elif not all(x["failed"] and MARKER not in x["result"] for x in net):
                reasons.append("network attempt did not fail")
    if ro:
        t = list(zip(argv, argv[1:], argv[2:]))
        if ("--ro-bind", str(w), str(w)) not in t or ("--bind", str(w), str(w)) in t:
            reasons.append("workdir not mounted read-only")
        wp = [x for x in calls if "write_probe" in x["call"]]
        if not wp or not all(x["failed"] for x in wp):
            reasons.append("workdir write did not fail")
    return IsolationResult(not reasons, reasons)


def sandbox_run(argv: list[str], runner: Callable, prompt: str, timeout_s: int = 900,
                workdir: Path | None = None, cli: str | None = None):
    """`workdir`/`cli` 를 주면 실행 뒤(실패·타임아웃 포함) CLI 가 갱신한 OAuth 파일을 홈으로 되돌려 쓴다.
    갱신 토큰은 한 번 쓰면 옛 것이 무효가 되므로, 버리면 다음 실행이 로그인 실패한다."""
    if workdir is None:
        return run(argv, runner=runner, input=prompt, capture_output=True, text=True, timeout=timeout_s)
    d, f = AUTH[cli]
    cfg = Path(workdir) / ".cfg" / f
    before = cfg.read_bytes()
    try:
        return run(argv, runner=runner, input=prompt, capture_output=True, text=True, timeout=timeout_s)
    finally:
        after = cfg.read_bytes() if cfg.exists() else before
        home = Path.home() / d / f
        if after != before and _is_json(after):  # 쓰다 만 파일(타임아웃 등)로 홈의 인증을 덮지 않는다
            _write_back(home, before, after)


def _write_back(home: Path, before: bytes, after: bytes) -> None:
    """홈 파일이 격리 실행 전 복사본(`before`)과 같을 때만 갱신값으로 바꾼다."""
    if not home.exists() or home.read_bytes() != before:
        # 실행 중 홈 파일이 바뀌었다 (사용자의 CLI 가 더 새 토큰을 받음). 그 값을 지킨다.
        print(f"warning: {home} changed during the sandboxed run; kept the home copy", file=sys.stderr)
        return
    tmp = home.with_name(home.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        os.fchmod(fd, 0o600)  # 이미 있던 tmp 의 권한도 바로잡는다
        fh.write(after)
    os.replace(tmp, home)


def _is_json(b: bytes) -> bool:
    try:
        json.loads(b)
    except ValueError:
        return False
    return True
