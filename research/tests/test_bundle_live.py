import json
from datetime import datetime, timezone

import httpx
import pytest

from release_watcher.collectors.base import make_client
from release_watcher.models import Snapshot
from research import bundle as B
from research.bundle import build_bundle, live_github, live_page, probe_link
from research.dataset import Target, sample_id
from research.timeline import parse_ts, probe_ok
from research.types import Item

AS_OF = parse_ts("2026-03-01T00:00:00Z")


def test_probe_does_not_download_body(http):
    route = http.get("https://drive.usercontent.google.com/x").mock(
        return_value=httpx.Response(206, headers={"Content-Range": "bytes 0-1023/4000000000",
                                                  "Content-Type": "application/octet-stream"}, content=b"0" * 1024))
    p = probe_link(make_client(), "https://drive.usercontent.google.com/x")
    assert route.calls[0].request.headers["Range"] == "bytes=0-1023"
    assert p.size == 4_000_000_000 and probe_ok(p) is True


def test_probe_uses_content_length_and_follows_redirect(http):
    http.get("https://a.example/f.zip").mock(return_value=httpx.Response(302, headers={"Location": "https://b.example/f.zip"}))
    http.get("https://b.example/f.zip").mock(return_value=httpx.Response(
        200, headers={"Content-Length": "55", "Content-Type": "application/zip"}, content=b"x" * 55))
    p = probe_link(make_client(), "https://a.example/f.zip")
    assert p.size == 55 and p.final_url == "https://b.example/f.zip"


class FakeCollector:
    def __init__(self, data):
        self.data = data

    def fetch(self, source, prev):
        assert prev is None and source.meta == {"owner": "o", "repo": "r"}
        return Snapshot(0, "repo", self.data, datetime.now(timezone.utc))


def test_live_github_items_are_observed():
    data = {"exists": True, "url": "https://github.com/o/r", "tree": ["a.py"], "readme": "hi",
            "releases": [{"tag": "v1", "name": "v1", "url": "https://github.com/o/r/releases/tag/v1",
                          "published_at": "2026-01-01T00:00:00Z"}], "new_commits": []}
    items = live_github("o", "r", AS_OF, FakeCollector(data))
    assert {i.kind for i in items} == {"repo", "release", "tree", "readme"}
    assert all(i.evidence_type == "observed" and i.available_since == AS_OF for i in items)
    assert [i.id for i in items if i.kind == "release"] == ["github.releases[0]"]


def test_live_github_missing_repo_is_absent():
    items = live_github("o", "r", AS_OF, FakeCollector({"exists": False, "url": "https://github.com/o/r"}))
    assert len(items) == 1 and items[0].data["status"] == "absent"


def test_live_page_probes_only_download_links(http):
    html = ('<html><body><article><p>' + "Weights are on Drive now. " * 30 +
            '</p><a href="https://drive.google.com/file/d/1">w</a><a href="https://p.example/about">a</a>'
            '<a href="https://huggingface.co/o/m/resolve/main/w.bin">h</a></article></body></html>')
    http.get("https://p.example/").mock(return_value=httpx.Response(200, html=html) if False else httpx.Response(200, text=html))
    http.get("https://drive.google.com/file/d/1").mock(return_value=httpx.Response(
        200, headers={"Content-Length": "9", "Content-Type": "application/octet-stream"}, content=b"x" * 9))
    http.get("https://huggingface.co/o/m/resolve/main/w.bin").mock(return_value=httpx.Response(404))
    about = http.get("https://p.example/about").mock(return_value=httpx.Response(200, text="x"))
    items = live_page(make_client(), "https://p.example/", AS_OF)
    assert [i.kind for i in items] == ["page_text", "link_probe", "link_probe"]
    assert [i.data["avail"] for i in items[1:]] == ["yes", "no"]
    assert not about.called and all(i.evidence_type == "observed" for i in items)


def _target():
    return Target("t", "historical", {"github": "https://github.com/o/r"}, {"org": ["o"], "repo": ["r"]}, [AS_OF])


def test_bundle_truncates_and_records(tmp_path, monkeypatch):
    big = Item("github.tree", "github", "tree", "server", AS_OF, "u", {"paths": [f"f{i}.py" for i in range(500)]})
    rd = Item("github.readme", "github", "readme", "server", AS_OF, "u", {"text": "x" * 20000})
    monkeypatch.setattr(B, "historical_github", lambda c, o, r, a: ([big, rd], [{"kind": "repo", "secret": "late"}]))
    b = build_bundle(_target(), AS_OF, "historical", out_dir=tmp_path, client=object())
    sid = sample_id("t", AS_OF)
    assert b["truncated"] == {"tree": 500, "readme": 20000}
    tree = next(i for i in b["items"] if i["kind"] == "tree")
    assert len(tree["data"]["paths"]) == 300
    full = json.loads((tmp_path / f"{sid}.full.json").read_text())
    assert len(full["items"][0]["data"]["paths"]) == 500 and full["truncated"] == {}
    assert json.loads((tmp_path / f"{sid}.original.json").read_text())["truncated"]["tree"] == 500
    assert json.loads((tmp_path / f"{sid}.notes.json").read_text()) == [{"kind": "repo", "secret": "late"}]
    assert b["form"] == "original" and b["sample_id"] == sid


def test_bundle_page_text_links_commits_capped(tmp_path, monkeypatch):
    pg = Item("page.text", "page", "page_text", "archive", AS_OF, "u",
              {"text": "y" * 9000, "links": [f"https://x/{i}" for i in range(80)]})
    cms = [Item(f"c{i}", "github", "commit", "server", AS_OF, "u", {}) for i in range(40)]
    monkeypatch.setattr(B, "historical_github", lambda c, o, r, a: (cms, []))
    monkeypatch.setattr(B, "historical_page", lambda c, u, a: ([pg], []))
    t = _target()
    t.urls["page"] = "https://p.example/"
    b = build_bundle(t, AS_OF, "historical", out_dir=tmp_path, client=object())
    assert b["truncated"] == {"commits": 40, "page_text": 9000, "links": 80}
    assert len(b["items"]) == 31


def test_bundle_with_future_timestamp_raises_and_writes_nothing(tmp_path, monkeypatch):
    leak = Item("github.readme", "github", "readme", "server", AS_OF, "u", {"text": "released 2026-05-01"})
    monkeypatch.setattr(B, "historical_github", lambda c, o, r, a: ([leak], []))
    with pytest.raises(ValueError):
        build_bundle(_target(), AS_OF, "historical", out_dir=tmp_path, client=object())
    assert list(tmp_path.iterdir()) == []
