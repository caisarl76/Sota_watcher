import json
import re
from datetime import datetime, timedelta, timezone
from dataclasses import asdict
from types import SimpleNamespace

import httpx
import pytest

from release_watcher.collectors.base import CollectorError, RateLimited, make_client
from research.bundle import (future_timestamps, gh_repo_times, historical_arxiv, historical_github, historical_page,
                             historical_hf, tag_sha_at, wayback_snapshot)
from research.timeline import parse_ts

CDX = "https://web.archive.org/cdx/search/cdx"
WB_BODY = re.compile(r"https://web\.archive\.org/web/(\d+)id_/(.+)")
API = "https://api.github.com/repos/o/r"


def _norm(u):
    return re.sub(r"^https?://", "", u).rstrip("/")


def wayback(http, captures=None, pages=None):
    """captures: {url: [ts...]}, pages: {(url, ts): html}. 등록 안 된 URL 은 기록 없음."""
    caps = {_norm(k): v for k, v in (captures or {}).items()}
    pgs = {(_norm(u), ts): body for (u, ts), body in (pages or {}).items()}

    def cdx(request):
        q = request.url.params
        tss = sorted(caps.get(_norm(q["url"]), []))
        if "to" in q:
            tss = [t for t in tss if t <= q["to"]]
        if not tss:
            return httpx.Response(200, text="")
        pick = tss[:1] if q["limit"] == "1" else tss[-1:]
        rows = [["urlkey", "timestamp", "original", "mimetype", "statuscode", "digest", "length"]]
        rows += [["k", t, q["url"], "text/html", "200", "d", "1"] for t in pick]
        return httpx.Response(200, json=rows)

    def body(request):
        ts, url = WB_BODY.match(str(request.url)).groups()
        html = pgs.get((_norm(url), ts))
        return httpx.Response(200, text=html) if html is not None else httpx.Response(404)

    http.get(CDX).mock(side_effect=cdx)
    http.get(url__regex=WB_BODY.pattern).mock(side_effect=body)


def cdx_first_capture(http, url, ts):
    wayback(http, {url: [ts]})


def gh(http, created="2026-01-01T00:00:00Z", star=None, fork=None, releases=(), commits=(), trees=None):
    http.get(API).mock(return_value=httpx.Response(200, json={"created_at": created}))
    http.get(f"{API}/stargazers").mock(
        return_value=httpx.Response(200, json=[{"starred_at": star}] if star else []))
    http.get(f"{API}/forks").mock(
        return_value=httpx.Response(200, json=[{"created_at": fork}] if fork else []))
    http.get(f"{API}/releases").mock(return_value=httpx.Response(200, json=list(releases)))
    http.get(f"{API}/commits").mock(return_value=httpx.Response(200, json=list(commits)))
    return (http.get(url__regex=r".*/git/trees/.*").mock(
                return_value=httpx.Response(200, json={"tree": [{"path": "run.py", "type": "blob"}]})),
            http.get(url__regex=r".*/contents/README\.md.*").mock(
                return_value=httpx.Response(200, text="# hello")))


def rel(tag, published, assets=()):
    return {"tag_name": tag, "name": tag, "html_url": f"https://github.com/o/r/releases/tag/{tag}",
            "published_at": published, "assets": [
                {"name": n, "created_at": c, "size": 10, "browser_download_url": f"https://x/{n}"}
                for n, c in assets]}


def dump(items):
    return json.dumps([asdict(i) for i in items], default=str)


def test_first_star_uses_first_page_only(http):
    star = http.get(url__regex=r".*/stargazers.*").mock(
        return_value=httpx.Response(200, json=[{"starred_at": "2026-06-01T00:00:00Z"}]))
    http.get(API).mock(return_value=httpx.Response(200, json={"created_at": "2026-01-01T00:00:00Z"}))
    http.get(f"{API}/forks").mock(return_value=httpx.Response(200, json=[{"created_at": "2026-07-01T00:00:00Z"}]))
    wayback(http, {"github.com/o/r": ["20260801000000"]})
    created, s, fork, wb = gh_repo_times(make_client(), "o", "r")
    assert s == parse_ts("2026-06-01T00:00:00Z")
    assert (created, fork, wb) == (parse_ts("2026-01-01T00:00:00Z"), parse_ts("2026-07-01T00:00:00Z"),
                                   parse_ts("2026-08-01T00:00:00Z"))
    assert star.call_count == 1
    p = star.calls[0].request.url.params
    assert p["page"] == "1" and p["per_page"] == "1"
    assert "star+json" in star.calls[0].request.headers["accept"]


def test_draft_asset_excluded_from_bundle(http):
    gh(http, star="2026-02-01T00:00:00Z",
       releases=[rel("v1", "2026-03-10T00:00:00Z", [("w.bin", "2026-03-01T00:00:00Z")])])
    wayback(http)
    items, notes = historical_github(make_client(), "o", "r", parse_ts("2026-03-05T00:00:00Z"))
    assert not [i for i in items if i.kind in ("release", "asset")]
    assert any(n["kind"] == "release" for n in notes)


def test_late_asset_excluded_but_release_kept(http):
    gh(http, star="2026-02-01T00:00:00Z",
       releases=[rel("v1", "2026-03-01T00:00:00Z", [("w.bin", "2026-03-10T00:00:00Z")])])
    wayback(http)
    items, notes = historical_github(make_client(), "o", "r", parse_ts("2026-03-05T00:00:00Z"))
    assert [i.kind for i in items if i.kind in ("release", "asset")] == ["release"]
    assert any(n["kind"] == "asset" for n in notes)


def test_model_json_has_no_future_clues(http):
    gh(http, created="2026-01-01T00:00:00Z", star="2026-04-01T00:00:00Z",
       releases=[rel("v1", "2026-02-01T00:00:00Z", [("w.bin", "2026-02-01T00:00:00Z")])],
       commits=[{"sha": "c" * 40, "commit": {"message": "add weights", "author": {"date": "2026-02-01T00:00:00Z"}}}])
    wayback(http)
    as_of = parse_ts("2026-03-01T00:00:00Z")
    items, notes = historical_github(make_client(), "o", "r", as_of)
    s = dump(items)
    assert "2026-04-01" not in s and "9999" not in s
    assert not [i for i in items if i.kind in ("release", "commit")]
    assert future_timestamps([asdict(i) for i in items], as_of) == []
    assert any(n.get("kind") == "release" for n in notes)
    assert any(n.get("kind") == "commit" for n in notes)
    assert next(i for i in items if i.kind == "repo").data["status"] == "unclear"


def test_moved_tag_uses_archived_sha(http):
    old, new = "a" * 40, "b" * 40
    trees, _ = gh(http, star="2026-01-15T00:00:00Z", releases=[rel("v1", "2026-02-01T00:00:00Z")])
    page = f'<a href="/o/r/commit/{old}">x</a>'
    late = f'<a href="/o/r/commit/{new}">x</a>'  # as_of 이후 캡처: 태그가 옮겨진 뒤
    wayback(http, {"github.com/o/r/releases/tag/v1": ["20260210000000", "20260410000000"]},
            {("https://github.com/o/r/releases/tag/v1", "20260210000000"): page,
             ("https://github.com/o/r/releases/tag/v1", "20260410000000"): late})
    items, _ = historical_github(make_client(), "o", "r", parse_ts("2026-03-01T00:00:00Z"))
    called = [str(c.request.url) for c in trees.calls]
    assert any(old in u for u in called) and not any(new in u for u in called)
    assert any(i.kind == "tree" for i in items)


def test_no_archived_sha_means_no_tree(http):
    trees, readme = gh(http, star="2026-01-15T00:00:00Z", releases=[rel("v1", "2026-02-01T00:00:00Z")])
    text = " ".join(f"This project provides the inference code number {n} for the model." for n in range(30))
    wayback(http, {"github.com/o/r": ["20260210000000"]},
            {("https://github.com/o/r", "20260210000000"): f"<html><body><article><p>{text}</p></article></body></html>"})
    items, _ = historical_github(make_client(), "o", "r", parse_ts("2026-03-01T00:00:00Z"))
    assert not trees.called and not readme.called
    assert not [i for i in items if i.kind == "tree"]
    r = [i for i in items if i.kind == "readme"]
    assert len(r) == 1 and r[0].evidence_type == "archive"


class FakeHf:
    def __init__(self, created, commits, files):
        self.created, self.commits_, self.files = parse_ts(created), commits, files

    def repo_info(self, repo_id, repo_type="model"):
        self.seen = getattr(self, "seen", []) + [(repo_id, repo_type)]
        return SimpleNamespace(created_at=self.created)

    def list_repo_commits(self, repo_id, repo_type="model"):
        self.seen.append((repo_id, repo_type))
        return [SimpleNamespace(commit_id=c, created_at=parse_ts(t)) for c, t in self.commits_]

    def list_repo_files(self, repo_id, revision=None, repo_type="model"):
        self.seen.append((repo_id, repo_type))
        return self.files[revision]


def test_hf_files_at_revision_before_as_of(http):
    cdx_first_capture(http, "huggingface.co/o/m", "20260115000000")
    api = FakeHf(created="2026-01-10T00:00:00Z",
                 commits=[("c2", "2026-04-01T00:00:00Z"), ("c1", "2026-02-01T00:00:00Z")],
                 files={"c1": ["config.json"], "c2": ["config.json", "model.safetensors"]})
    items, _ = historical_hf(make_client(), "o/m", parse_ts("2026-03-01T00:00:00Z"), api=api)
    assert next(i for i in items if i.kind == "hf_files").data["files"] == ["config.json"]


def test_hf_repo_published_later_gives_no_files(http):
    cdx_first_capture(http, "huggingface.co/o/m", "20260401000000")
    api = FakeHf(created="2026-01-10T00:00:00Z", commits=[("c1", "2026-02-01T00:00:00Z")],
                 files={"c1": ["model.safetensors"]})
    items, notes = historical_hf(make_client(), "o/m", parse_ts("2026-03-01T00:00:00Z"), api=api)
    s = dump(items)
    assert "model.safetensors" not in s and "2026-04-01" not in s
    assert next(i for i in items if i.kind == "repo").data["status"] == "unclear"
    assert any("model.safetensors" in json.dumps(n) for n in notes)


def abs_page(versions, comment):
    # 실제 arXiv 처럼 최신 버전은 링크 없이 <strong>[vN]</strong>
    hist = "".join((f'<strong>[{v}]</strong>' if k == len(versions) - 1
                    else f'<strong><a href="/abs/2601.00001{v}">[{v}]</a></strong>') + f" {d} (10 KB)<br/>"
                   for k, (v, d) in enumerate(versions))
    return httpx.Response(200, text=f"""<html><body>
<h1 class="title mathjax"><span class="descriptor">Title:</span>A Model</h1>
<blockquote class="abstract mathjax"><span class="descriptor">Abstract:</span> We study things.</blockquote>
<table><tr><td class="tablecell label">Comments:</td><td class="tablecell comments mathjax">{comment}</td></tr></table>
<div class="submission-history"><h2>Submission history</h2>From: A [view email]<br/>{hist}</div>
</body></html>""")


def test_arxiv_link_added_in_v2_is_excluded(http):
    vs = [("v1", "Sun, 1 Feb 2026 12:00:00 UTC"), ("v2", "Wed, 1 Apr 2026 12:00:00 UTC")]
    http.get("https://arxiv.org/abs/2601.00001").mock(
        return_value=abs_page(vs, 'code: <a href="https://github.com/x/y">https://github.com/x/y</a>'))
    v1 = http.get("https://arxiv.org/abs/2601.00001v1").mock(return_value=abs_page(vs, "code coming soon"))
    items, notes = historical_arxiv(make_client(), "2601.00001", parse_ts("2026-03-01T00:00:00Z"))
    s = dump(items)
    assert v1.called and "github.com/x/y" not in s and "v2" not in s and "2026-04-01" not in s
    assert "code coming soon" in s
    assert future_timestamps([asdict(i) for i in items], parse_ts("2026-03-01T00:00:00Z")) == []
    assert any("v2" in json.dumps(n) for n in notes)


def test_page_links_probe_only_when_archived(http):
    as_of = parse_ts("2026-03-01T00:00:00Z")
    html = ('<html><body><article><p>' + "Weights are on Drive now. " * 30 +
            '</p><a href="https://drive.example/f1">w</a><a href="https://drive.example/f2">x</a></article></body></html>')
    wayback(http, {"https://p.example/": ["20260210000000"], "https://drive.example/f1": ["20260211000000"]},
            {("https://p.example/", "20260210000000"): html})
    items, _ = historical_page(make_client(), "https://p.example/", as_of)
    assert [i.kind for i in items] == ["page_text", "link_probe"]
    assert items[1].data == {"url": "https://drive.example/f1", "avail": "yes"}
    assert future_timestamps([asdict(i) for i in items], as_of) == []


def test_release_ids_do_not_leak_hidden_releases(http):
    gh(http, star="2026-02-01T00:00:00Z", releases=[
        rel("v3", "2026-05-01T00:00:00Z", [("c.bin", "2026-05-01T00:00:00Z")]),
        rel("v2", "2026-04-01T00:00:00Z"),
        rel("v1", "2026-02-15T00:00:00Z", [("late.bin", "2026-04-01T00:00:00Z"), ("a.bin", "2026-02-15T00:00:00Z")])])
    wayback(http)
    items, _ = historical_github(make_client(), "o", "r", parse_ts("2026-03-01T00:00:00Z"))
    assert [i.id for i in items if i.kind in ("release", "asset")] == \
        ["github.releases[0]", "github.releases[0].assets[0]"]


def test_arxiv_single_version_current_unlinked(http):
    vs = [("v1", "Sun, 1 Feb 2026 12:00:00 UTC")]
    http.get("https://arxiv.org/abs/2601.00001").mock(return_value=abs_page(vs, "hi"))
    http.get("https://arxiv.org/abs/2601.00001v1").mock(return_value=abs_page(vs, "hi"))
    items, _ = historical_arxiv(make_client(), "2601.00001", parse_ts("2026-03-01T00:00:00Z"))
    assert items[0].data["version"] == "v1" and items[0].data["comment"] == "hi"
    # as_of 이전 버전이 없으면 최신(링크 없는) 버전도 notes 에 남는다
    _, notes = historical_arxiv(make_client(), "2601.00001", parse_ts("2026-01-01T00:00:00Z"))
    assert [n["version"] for n in notes] == ["v1"]


def test_wayback_429_raises_not_empty(http):
    http.get(CDX).mock(return_value=httpx.Response(429))
    with pytest.raises(RateLimited):
        wayback_snapshot(make_client(), "https://p.example/", parse_ts("2026-03-01T00:00:00Z"))


def test_wayback_403_raises_collector_error(http):
    http.get(CDX).mock(return_value=httpx.Response(403))
    with pytest.raises(CollectorError):
        wayback_snapshot(make_client(), "https://p.example/", parse_ts("2026-03-01T00:00:00Z"))


def test_wayback_snapshot_body_failure_raises(http):
    http.get(CDX).mock(return_value=httpx.Response(
        200, json=[["urlkey", "timestamp"], ["k", "20260210000000"]]))
    http.get(url__regex=WB_BODY.pattern).mock(return_value=httpx.Response(429))
    with pytest.raises(RateLimited):
        wayback_snapshot(make_client(), "https://p.example/", parse_ts("2026-03-01T00:00:00Z"))


def test_cdx_to_uses_utc(http):
    r = http.get(CDX).mock(return_value=httpx.Response(200, text=""))
    kst = timezone(timedelta(hours=9))
    assert wayback_snapshot(make_client(), "https://p.example/", datetime(2026, 3, 1, 9, 0, tzinfo=kst)) is None
    assert r.calls[0].request.url.params["to"] == "20260301000000"


def test_page_link_captured_only_after_as_of_is_not_probed(http):
    as_of = parse_ts("2026-03-01T00:00:00Z")
    html = ('<html><body><article><p>' + "Weights soon on Drive. " * 30 +
            '</p><a href="https://drive.example/late">w</a></article></body></html>')
    wayback(http, {"https://p.example/": ["20260210000000"], "https://drive.example/late": ["20260410000000"]},
            {("https://p.example/", "20260210000000"): html})
    items, _ = historical_page(make_client(), "https://p.example/", as_of)
    assert [i.kind for i in items] == ["page_text"]


def test_hf_dataset_prefix(http):
    cdx_first_capture(http, "huggingface.co/datasets/o/d", "20260115000000")
    api = FakeHf(created="2026-01-10T00:00:00Z", commits=[("c1", "2026-02-01T00:00:00Z")],
                 files={"c1": ["data.parquet"]})
    items, _ = historical_hf(make_client(), "datasets/o/d", parse_ts("2026-03-01T00:00:00Z"), api=api)
    assert next(i for i in items if i.kind == "hf_files").data["files"] == ["data.parquet"]
    assert set(api.seen) == {("o/d", "dataset")}


def test_wayback_403_skips_link_and_tag_but_429_raises(http):
    as_of = parse_ts("2026-03-01T00:00:00Z")
    html = ('<html><body><article><p>' + "Weights are on Drive now. " * 30 +
            '</p><a href="https://drive.example/f1">w</a></article></body></html>')
    wayback(http, {"https://p.example/": ["20260210000000"]}, {("https://p.example/", "20260210000000"): html})
    inner = http.routes[0]  # 페이지용 CDX 모의를 403 으로 덮되 페이지 URL 만 통과
    real = inner._side_effect

    def cdx(request):
        return httpx.Response(403) if "drive.example" in request.url.params["url"] else real(request)

    inner.mock(side_effect=cdx)
    items, notes = historical_page(make_client(), "https://p.example/", as_of)
    assert [i.kind for i in items] == ["page_text"]
    assert any("drive.example/f1" in json.dumps(n) for n in notes)
    # tag_sha_at: 403 → None, 노트 기록
    http.get(CDX).mock(return_value=httpx.Response(403))
    n2: list = []
    assert tag_sha_at(make_client(), "o", "r", "v1", as_of, notes=n2) is None and n2
    http.get(CDX).mock(return_value=httpx.Response(429))
    with pytest.raises(RateLimited):
        tag_sha_at(make_client(), "o", "r", "v1", as_of, notes=[])


@pytest.mark.parametrize("final,expect", [("20260410000000", None), ("20260205000000", "20260205000000")])
def test_wayback_snapshot_redirect_must_stay_before_as_of(http, final, expect):
    """Wayback 은 요청한 시각에 기록이 없으면 가장 가까운 기록으로 302 를 준다. 그 기록이 as_of 뒤면 쓰지 않는다."""
    url = "https://p.example/"
    http.get(CDX).mock(return_value=httpx.Response(200, json=[["urlkey", "timestamp"], ["k", "20260210000000"]]))
    http.get(f"https://web.archive.org/web/20260210000000id_/{url}").mock(
        return_value=httpx.Response(302, headers={"Location": f"https://web.archive.org/web/{final}id_/{url}"}))
    http.get(f"https://web.archive.org/web/{final}id_/{url}").mock(return_value=httpx.Response(200, text="<p>x</p>"))
    snap = wayback_snapshot(make_client(), url, parse_ts("2026-03-01T00:00:00Z"))
    assert (snap and f"{snap[0]:%Y%m%d%H%M%S}") == expect
