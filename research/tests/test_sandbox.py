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
