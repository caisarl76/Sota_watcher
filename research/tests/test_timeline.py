from datetime import datetime

import pytest

from research.timeline import (
    Probe, asset_exists_since, item_available, link_available, parse_ts, public_by, repo_status,
)


def T(s):
    return parse_ts(s)


def test_late_asset_is_no():            # 1. 릴리스(3/1)보다 늦게 붙은 asset(3/10), as_of 3/5
    es = asset_exists_since(T("2026-03-10T00:00:00Z"), T("2026-03-01T00:00:00Z"))
    assert item_available(es, "public", T("2026-03-05T00:00:00Z")) == "no"


def test_draft_asset_is_no():           # 2. draft 에 3/1 업로드, 3/10 게시, as_of 3/5
    es = asset_exists_since(T("2026-03-01T00:00:00Z"), T("2026-03-10T00:00:00Z"))
    assert item_available(es, "public", T("2026-03-05T00:00:00Z")) == "no"


def test_commit_dates_only_is_unclear():  # 3. 커밋 날짜(author)만 있는 트리
    assert item_available(None, "public", T("2026-02-01T00:00:00Z")) == "unclear"


def test_release_while_private_is_unclear():  # 4. 생성 1/1, 릴리스 2/1, 첫 star 4/1, as_of 3/1
    repo = repo_status(T("2026-01-01T00:00:00Z"), T("2026-04-01T00:00:00Z"), T("2026-03-01T00:00:00Z"))
    assert repo == "unclear"
    assert item_available(T("2026-02-01T00:00:00Z"), repo, T("2026-03-01T00:00:00Z")) == "unclear"


def test_drive_working_later_is_unclear():  # 5. 과거, 보존 기록이 as_of 뒤
    assert link_available("historical", T("2026-03-01T00:00:00Z"), None, T("2026-05-01T00:00:00Z")) == "unclear"


def test_late_first_star_is_unclear_not_absent():  # 6. 3월 생성, 6월 첫 star, as_of 4월
    pb = public_by(T("2026-06-01T00:00:00Z"), None, None)
    assert repo_status(T("2026-03-01T00:00:00Z"), pb, T("2026-04-01T00:00:00Z")) == "unclear"


def test_live_observed_drive_is_yes():  # 7. 실시간 직접 관찰, Wayback 없음
    p = Probe(200, "application/octet-stream", 4_000_000_000, "https://drive.usercontent.google.com/x")
    assert link_available("live", T("2026-12-01T00:00:00Z"), p, None) == "yes"


def test_live_login_page_is_no():
    p = Probe(200, "text/html; charset=utf-8", 5000, "https://accounts.google.com/x")
    assert link_available("live", T("2026-12-01T00:00:00Z"), p, None) == "no"


def test_repo_absent_before_creation():
    assert repo_status(T("2026-03-01T00:00:00Z"), None, T("2026-02-01T00:00:00Z")) == "absent"


def test_archive_overrides_unclear_repo():
    assert item_available(None, "unclear", T("2026-03-01T00:00:00Z"), archived_at=T("2026-02-20T00:00:00Z")) == "yes"


def test_parse_rejects_naive():
    with pytest.raises(ValueError):
        parse_ts(datetime(2026, 3, 1))
    assert parse_ts("2026-03-01T00:00:00Z").tzinfo is not None
