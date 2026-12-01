import os

# 연구 실행은 HTTP 타임아웃 180초 (Genon 응답이 느리다). release_watcher.config 를 읽기 전에 설정해야 한다.
os.environ.setdefault("WATCH_HTTP_TIMEOUT_S", "180")

from .cli import app  # noqa: E402

app()
