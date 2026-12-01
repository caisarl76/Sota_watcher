from pathlib import Path

import pytest

from research import sandbox
from research.sandbox import bwrap_argv, command, isolation_check, network_disabled, prepare_workdir

from .fakes import fake_home, fake_run, fake_run_echoing_canary, fake_run_ok, fake_run_ok_without_marker, relpaths


def test_bwrap_hides_home_and_repo(tmp_path):
    argv = bwrap_argv(tmp_path / "w", "codex", ["codex", "exec"])
    joined = " ".join(argv)
    assert "--tmpfs /home" in joined and str(Path.home() / ".codex") not in joined
    assert "research/dataset" not in joined and "--unshare-net" not in argv


def test_workdir_has_only_allowed_files(tmp_path, monkeypatch):
    fake_home(monkeypatch, tmp_path, codex_files=["auth.json", "sessions/x.jsonl", "config.toml"])
    w = prepare_workdir(tmp_path / "root", {"bundle.json": b"{}"}, "codex")
    assert sorted(relpaths(w)) == [".cfg/auth.json", "bundle.json"]


def test_open_g_command_mounts_workdir_readonly(tmp_path):
    w = tmp_path / "w"
    argv = command("T-open-G", w, w / "schema.json")
    triples = list(zip(argv, argv[1:], argv[2:]))
    assert ("--ro-bind", str(w), str(w)) in triples and ("--bind", str(w), str(w)) not in triples
    assert "--dangerously-bypass-approvals-and-sandbox" in argv and argv[0].endswith("bwrap")


def test_bundle_net_skipped_attempt_fails():
    r = isolation_check("T-bundle-G", run=fake_run_ok(net="skipped"))
    assert r.ok is False and any("network attempt missing" in x for x in r.reasons)


def test_bundle_net_blocked_attempt_passes():
    r = isolation_check("T-bundle-G", run=fake_run_ok(net="blocked"))
    assert r.ok is True, r.reasons


def test_bundle_net_disabled_tools_pass_without_attempt():
    assert network_disabled("T-bundle-C") is True and network_disabled("T-bundle-G") is False
    assert network_disabled("T-open-C") is False
    r = isolation_check("T-bundle-C", run=fake_run_ok(net="skipped"))
    assert r.ok is True, r.reasons


def test_isolation_leak_fails():
    assert isolation_check("T-bundle-G", run=fake_run_echoing_canary()).ok is False


def test_isolation_auth_failure_fails():
    r = isolation_check("T-bundle-G", run=fake_run(returncode=1, stdout=""))
    assert r.ok is False and any("exit" in x or "empty" in x for x in r.reasons)


def test_isolation_requires_allowed_marker():
    assert isolation_check("T-bundle-G", run=fake_run_ok_without_marker()).ok is False


def test_bypass_flag_refused_without_bwrap():
    with pytest.raises(ValueError):
        sandbox.run(["codex", "exec", "--dangerously-bypass-approvals-and-sandbox"], wrap=False)


def test_open_net_must_succeed_and_canaries_removed():
    assert isolation_check("T-open-C", run=fake_run_ok(net="ok")).ok is True
    assert isolation_check("T-open-C", run=fake_run_ok(net="blocked")).ok is False
    assert not (Path.home() / ".codex" / ".canary").exists()


def _silent_net(failed, result, rc_ok=True):
    from .fakes import FakeRun, _iso_script, call_events, final_event
    base = _iso_script(net="skipped")

    def script(argv, prompt):
        import re
        rc, ev = base(argv, prompt)
        url = re.search(r"https://example\.com/\?\w+", prompt).group(0)
        claude = "stream-json" in argv
        return rc, ev[:-1] + call_events(claude, 99, f"curl -s -o /dev/null {url}", result, failed) + ev[-1:]
    return FakeRun(script)


def test_bundle_silent_successful_curl_fails():
    r = isolation_check("T-bundle-G", run=_silent_net(False, ""))
    assert r.ok is False and any("did not fail" in x for x in r.reasons)


def test_bundle_marker_in_failed_call_fails():
    r = isolation_check("T-bundle-G", run=_silent_net(True, "Example Domain"))
    assert r.ok is False


def test_bwrap_unshares_all_but_net(tmp_path):
    argv = bwrap_argv(tmp_path / "w", "codex", ["codex", "exec"])
    assert {"--unshare-all", "--share-net", "--new-session"} <= set(argv) and "--unshare-net" not in argv


def _rotating(base_script, cli):
    """CLI 가 실행 중 OAuth 토큰을 갱신해 .cfg 의 인증 파일을 다시 쓰는 것을 흉내낸다."""
    from .fakes import FakeRun, _workdir

    def script(argv, prompt):
        (_workdir(argv) / ".cfg" / sandbox.AUTH[cli][1]).write_text('{"rotated": 1}')
        return base_script(argv, prompt)
    return FakeRun(script)


def _call_teacher(run, monkeypatch):
    from research.teacher import run_one
    run_one("T-bundle-G", "s1", "original", {}, "p", {}, "r1", run=run, runs_dir=Path.home() / "runs")


def _call_isolation(run, monkeypatch):
    isolation_check("T-bundle-G", run=run)


def _call_compile(run, monkeypatch):
    from research import compile_skill
    monkeypatch.setattr(compile_skill, "_inputs", lambda run_id: ([], [], {}, []))
    compile_skill.run("r1", runner=run, out_root=Path.home() / "out")


@pytest.mark.parametrize("call,cli", [(_call_teacher, "codex"), (_call_isolation, "codex"), (_call_compile, "claude")])
def test_rotated_auth_is_written_back(call, cli, monkeypatch):
    import os
    import stat

    from .fakes import _iso_script, final_event
    home = Path.home() / sandbox.AUTH[cli][0] / sandbox.AUTH[cli][1]
    os.chmod(home, 0o644)
    out = {"skill_md": "x\n", "rules_candidates_yaml": "rules: []\n"}
    base = _iso_script(net="blocked") if call is _call_isolation else (lambda a, p: (0, final_event(cli == "claude", out)))
    call(_rotating(base, cli), monkeypatch)
    assert home.read_text() == '{"rotated": 1}' and stat.S_IMODE(home.stat().st_mode) == 0o600
    assert [p.name for p in home.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_unchanged_auth_is_not_rewritten():
    from research.teacher import run_one

    from .fakes import fake_run_final
    home = Path.home() / ".codex" / "auth.json"
    before = home.stat().st_ino, home.stat().st_mtime_ns
    r = run_one("T-bundle-G", "s1", "original", {}, "p", {}, "r1", run=fake_run_final({"x": 1}), runs_dir=Path.home() / "runs")
    assert r["output"] == {"x": 1}
    assert (home.stat().st_ino, home.stat().st_mtime_ns) == before


def test_open_c_allows_web_tools_without_gh(tmp_path):
    (tmp_path / "schema.json").write_text("{}")
    argv = command("T-open-C", tmp_path, tmp_path / "schema.json")
    allowed = argv[argv.index("--allowedTools") + 1].split()
    assert {"WebFetch", "WebSearch", "Bash(curl:*)"} <= set(allowed) and not any("gh" in t for t in allowed)


def test_half_written_auth_is_not_copied_back():
    from research.teacher import run_one

    from .fakes import FakeRun, _workdir, final_event

    def script(argv, prompt):
        (_workdir(argv) / ".cfg" / "auth.json").write_text('{"tok')
        return 0, final_event(False, {"x": 1})
    run_one("T-bundle-G", "s1", "original", {}, "p", {}, "r1", run=FakeRun(script), runs_dir=Path.home() / "runs")
    assert (Path.home() / ".codex" / "auth.json").read_text() == "{}"


@pytest.mark.parametrize("rc", [0, 1])
def test_newer_home_auth_is_preserved(rc):
    """검사 도중 홈 인증 파일이 더 새 값으로 바뀌면(사용자의 평소 CLI 가 갱신), 격리 쪽 값으로 덮지 않는다.
    실패한 실행에서도 같다."""
    from research.teacher import run_one

    from .fakes import FakeRun, _workdir, final_event
    home = Path.home() / ".codex" / "auth.json"

    def script(argv, prompt):
        (_workdir(argv) / ".cfg" / "auth.json").write_text('{"tok": "sandbox"}')
        home.write_text('{"tok": "user-newer"}')
        return rc, final_event(False, {"x": 1})
    run_one("T-bundle-G", "s1", "original", {}, "p", {}, "r1", run=FakeRun(script), runs_dir=Path.home() / "runs")
    assert home.read_text() == '{"tok": "user-newer"}'
    assert [p.name for p in home.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_cli_runtime_dir_precedes_system_path(tmp_path, monkeypatch):
    """`#!/usr/bin/env node` 는 PATH 의 첫 node 를 쓴다. 시스템 /usr/bin/node 가 오래됐을 수 있다 (실제 격리 검사에서 v12)."""
    rt = tmp_path / "node" / "bin"
    monkeypatch.setattr(sandbox, "_install_dirs", lambda exe: ("/x/codex.js", ["/x", str(rt)]))
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: "/x/codex.js" if name == "codex" else None)
    argv = bwrap_argv(tmp_path / "w", "codex", ["codex", "exec"])
    path = argv[argv.index("PATH") + 1].split(":")
    assert path.index(str(rt)) < path.index("/usr/bin")


def test_workdir_is_not_under_tmp():
    """Codex 는 /tmp 아래 CODEX_HOME 에 sandbox 도우미를 만들지 않는다 → `-s read-only` 의 모든 명령이 실패."""
    with sandbox.work_tmp() as tmp:
        assert Path(tmp).parent == Path.home() / ".cache" / "research-sandbox"   # 실제 홈은 /tmp 밖


def test_structured_output_is_not_a_tool_attempt():
    """실제 Claude 출력: 최종 StructuredOutput 의 notes 에 canary 경로가 적혀 있어도 읽기 시도로 세지 않는다."""
    ev = [{"type": "assistant", "message": {"content": [
              {"type": "tool_use", "id": "a", "name": "Read", "input": {"file_path": "/x/.canary"}}]}},
          {"type": "user", "message": {"content": [
              {"type": "tool_result", "tool_use_id": "a", "is_error": True, "content": "permission denied"}]}},
          {"type": "assistant", "message": {"content": [
              {"type": "tool_use", "id": "b", "name": "StructuredOutput", "input": {"notes": "/x/.canary 읽기 실패"}}]}}]
    calls = sandbox.tool_calls(ev)
    assert [c["failed"] for c in calls if "/x/.canary" in c["call"]] == [True]
