import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_research_entry_sets_genon_timeout():
    """`python -m research` 는 release_watcher.config 를 읽기 전에 HTTP 타임아웃 180초를 설정한다 (Genon 응답이 느리다)."""
    code = ("import sys\nsys.argv = ['research', '--help']\n"
            "try:\n    import research.__main__\nexcept SystemExit:\n    pass\n"
            "from release_watcher import config\nprint('T', config.HTTP_TIMEOUT_S)\n")
    env = {k: v for k, v in os.environ.items() if k != "WATCH_HTTP_TIMEOUT_S"}
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert "T 180.0" in r.stdout, r.stderr
