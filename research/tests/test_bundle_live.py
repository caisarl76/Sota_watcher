import json
from types import SimpleNamespace

import httpx
import pytest

from release_watcher.collectors.base import make_client
from research import bundle as B
from research.bundle import build_bundle, live_arxiv, live_github, live_hf, live_page, probe_link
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


def test_live_github_has_assets_tags_commits(http):
    api = "https://api.github.com/repos/o/r"
    http.get(api).mock(return_value=httpx.Response(200, json={"created_at": "2026-01-01T00:00:00Z", "default_branch": "dev"}))
    http.get(f"{api}/releases").mock(return_value=httpx.Response(200, json=[{
        "tag_name": "v1", "name": "v1", "html_url": "https://github.com/o/r/releases/tag/v1",
        "published_at": "2026-01-02T00:00:00Z", "assets": [{
            "name": "w.safetensors", "size": 5, "created_at": "2026-01-02T00:00:00Z", "browser_download_url": "https://x/w"}]}]))
    http.get(f"{api}/tags").mock(return_value=httpx.Response(200, json=[{"name": "v1"}]))
    tree = http.get(f"{api}/git/trees/dev").mock(return_value=httpx.Response(200, json={"tree": [{"path": "a.py", "type": "blob"}]}))
    http.get(f"{api}/readme").mock(return_value=httpx.Response(200, text="hi"))
    http.get(f"{api}/commits").mock(return_value=httpx.Response(200, json=[{
        "sha": "abc", "html_url": "u", "commit": {"message": "m", "author": {"date": "2026-02-01T00:00:00Z"}}}]))
    items = live_github("o", "r", AS_OF, make_client())
    assert [i.kind for i in items] == ["repo", "release", "asset", "tags", "tree", "readme", "commit"]
    assert all(i.evidence_type == "observed" and i.available_since == AS_OF for i in items)
    asset = items[2]
    assert asset.id == "github.releases[0].assets[0]" and asset.data["size"] == 5 and asset.url == "https://x/w"
    assert items[-1].data["message"] == "m" and tree.called


def test_live_github_missing_repo_is_absent(http):
    http.get("https://api.github.com/repos/o/r").mock(return_value=httpx.Response(404))
    items = live_github("o", "r", AS_OF, make_client())
    assert len(items) == 1 and items[0].data["status"] == "absent"


def test_live_hf_gated_space_and_missing():
    from huggingface_hub.errors import RepositoryNotFoundError

    class NotFound(RepositoryNotFoundError):
        def __init__(self):
            Exception.__init__(self, "x")

    seen = {}

    class Api:
        def repo_info(self, name, repo_type):
            seen["t"] = (name, repo_type)
            if name == "gone":
                raise NotFound()
            return SimpleNamespace(gated="auto", sha="r1", created_at=AS_OF)

        def list_repo_files(self, name, repo_type):
            return ["app.py"]

    items = live_hf("spaces/o/demo", AS_OF, Api())
    assert seen["t"] == ("o/demo", "space")
    assert items[0].data["repo_type"] == "space" and items[0].data["gated"] is True
    assert items[1].data == {"revision": "r1", "files": ["app.py"]} and items[1].evidence_type == "observed"
    assert live_hf("gone", AS_OF, Api())[0].data["status"] == "absent"


def test_live_arxiv_latest_version(http):
    page = ('<h1 class="title mathjax"><span class="descriptor">Title:</span>T</h1>'
            '<blockquote class="abstract mathjax">code https://github.com/o/r</blockquote>'
            '<strong>[v1]</strong> Mon, 2 Feb 2026 10:00:00 UTC <strong>[v2]</strong> Tue, 3 Feb 2026 10:00:00 UTC')
    http.get("https://arxiv.org/abs/2601.00001").mock(return_value=httpx.Response(200, text=page))
    it = live_arxiv(make_client(), "2601.00001", AS_OF)[0]
    assert it.data["version"] == "v2" and it.evidence_type == "observed" and it.available_since == AS_OF
    assert it.data["links"] == ["https://github.com/o/r"] and it.data["title"] == "T"


def test_live_page_probes_only_download_links(http):
    html = ('<html><body><article><p>' + "Weights are on Drive now. " * 30 +
            '</p><a href="https://drive.google.com/file/d/ABC_1-x/view?usp=sharing">w</a><a href="https://p.example/about">a</a>'
            '<a href="https://huggingface.co/o/m/resolve/main/w.bin">h</a></article></body></html>')
    http.get("https://p.example/").mock(return_value=httpx.Response(200, text=html))
    # 공유 링크 자체는 HTML 뷰어. 직접 다운로드 주소만 파일을 준다.
    viewer = http.get("https://drive.google.com/file/d/ABC_1-x/view").mock(
        return_value=httpx.Response(200, headers={"Content-Type": "text/html"}, text="<html>viewer</html>"))
    direct = http.get("https://drive.usercontent.google.com/download", params={"id": "ABC_1-x", "export": "download"}).mock(
        return_value=httpx.Response(200, headers={"Content-Length": "9", "Content-Type": "application/octet-stream"}, content=b"x" * 9))
    http.get("https://huggingface.co/o/m/resolve/main/w.bin").mock(return_value=httpx.Response(404))
    about = http.get("https://p.example/about").mock(return_value=httpx.Response(200, text="x"))
    items = live_page(make_client(), "https://p.example/", AS_OF)
    assert [i.kind for i in items] == ["page_text", "link_probe", "link_probe"]
    assert [i.data["avail"] for i in items[1:]] == ["yes", "no"]
    assert direct.called and not viewer.called and not about.called
    assert items[1].data["probed_url"].startswith("https://drive.usercontent.google.com/download?id=ABC_1-x")
    assert all(i.evidence_type == "observed" for i in items)


@pytest.mark.parametrize("host_url,resp", [
    ("https://drive.usercontent.google.com/download?id=Z&export=download",
     httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"}, text="<html>virus scan warning</html>")),
    ("https://huggingface.co/o/gated/resolve/main/w.bin", httpx.Response(401)),
    ("https://drive.google.com/open?id=Z", httpx.Response(403)),
])
def test_drive_html_and_hf_gated_are_unclear(http, host_url, resp):
    http.get("https://p.example/").mock(return_value=httpx.Response(200, text=f'<a href="{host_url}">x</a>'))
    http.get(url__regex=r"https://(drive|huggingface).*").mock(return_value=resp)
    link = live_page(make_client(), "https://p.example/", AS_OF)[1]
    assert link.data["avail"] == "unclear" and link.data["reason"]


def test_live_bundle_uses_every_url_and_rejects_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "live_github", lambda o, r, a, c: [Item("github.repo", "github", "repo", "observed", a, "u", {})])
    monkeypatch.setattr(B, "live_hf", lambda rid, a: [Item("hf.repo", "hf", "repo", "observed", a, "u", {})])
    monkeypatch.setattr(B, "live_arxiv", lambda c, i, a: [Item("arxiv.version", "arxiv", "arxiv_version", "observed", a, "u", {})])
    monkeypatch.setattr(B, "live_page", lambda c, u, a: [Item("page.text", "page", "page_text", "observed", a, "u", {"text": ""})])
    t = Target("t", "live", {"github": "https://github.com/o/r", "hf": ["o/m", "o/n"], "arxiv": "1", "page": "https://p/"}, {}, [])
    b = build_bundle(t, AS_OF, "live", out_dir=tmp_path, client=object())
    assert [i["id"] for i in b["items"]] == ["github.repo", "hf.repo", "hf2.repo", "arxiv.version", "page.text"]
    t.urls["twitter"] = "https://x.com/y"
    with pytest.raises(ValueError):
        build_bundle(t, AS_OF, "live", out_dir=tmp_path, client=object())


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
