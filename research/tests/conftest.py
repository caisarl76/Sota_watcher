import pytest
import respx

from release_watcher import config


@pytest.fixture(autouse=True)
def http(monkeypatch):
    """네트워크 차단: 모킹되지 않은 요청은 respx 가 실패시킨다."""
    monkeypatch.setattr(config, "RETRY_BASE_S", 0)
    with respx.mock(assert_all_called=False) as router:
        yield router
