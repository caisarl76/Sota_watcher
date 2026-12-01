"""§6 증거 묶음 — 과거 샘플 소스별 수집.

과거 소스 함수는 (model_items, labeler_notes) 를 돌려준다. model_items 에는 as_of 에 공개가 입증된
것만 담고, 나머지 복원 근거는 labeler_notes 로만 보낸다 (§5.3).
"""
from __future__ import annotations

import html as _html
import json
import os
import re
from dataclasses import asdict, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urljoin, urlparse

import httpx
import trafilatura
from huggingface_hub import HfApi
from huggingface_hub.errors import RepositoryNotFoundError

from release_watcher.collectors.base import CollectorError, RateLimited, make_client, request

from .dataset import Target, sample_id
from .timeline import (Probe, asset_exists_since, item_available, link_available, parse_ts, public_by,
                       repo_status)
from .types import Item

GH_API = "https://api.github.com"
CDX = "https://web.archive.org/cdx/search/cdx"
STAR_ACCEPT = "application/vnd.github.star+json"
RAW_ACCEPT = "application/vnd.github.raw+json"
MAX_LINKS = 30  # ponytail: 페이지 링크 상한. Wayback 조회가 링크마다 1건이라 제한; 필요하면 빌더 크기 규칙(§8)으로 이동


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _ts(s: str | None) -> datetime | None:
    return parse_ts(s) if s else None


def _before(d: datetime | None, as_of: datetime) -> str | None:
    """as_of 이하인 시각만 ISO 로. 미래이거나 없으면 None."""
    return _iso(d) if d is not None and d <= as_of else None


# --- GitHub 요청 -------------------------------------------------------------

def _gh(client: httpx.Client, url: str, accept: str = "application/vnd.github+json", **kw) -> httpx.Response:
    # GitHubCollector.__init__ 과 같은 헤더 규칙
    headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = request(client, "GET", url, headers=headers, **kw)
    if r.status_code == 429 or (r.status_code == 403 and r.headers.get("x-ratelimit-remaining") == "0"):
        raise RateLimited(f"GitHub rate limit: {url}")
    return r


def _first(r: httpx.Response, key: str) -> datetime | None:
    if r.status_code != 200:
        return None
    rows = r.json()
    return _ts(rows[0].get(key)) if rows else None


# --- Wayback -----------------------------------------------------------------

def _cdx(client: httpx.Client, url: str, **params) -> list[str]:
    """CDX 행의 timestamp 문자열 목록 (헤더 행 제외)."""
    r = request(client, "GET", CDX, params={"url": url, "output": "json", **params})
    _wb_check(r)
    if not r.text.strip():  # 200 + 빈 본문 = 기록 없음
        return []
    rows = r.json()
    return [row[1] for row in rows[1:]]


def _wb_check(r: httpx.Response) -> None:
    """Wayback 실패를 "기록 없음" 으로 오인하지 않는다."""
    if r.status_code == 429:
        raise RateLimited(f"Wayback rate limit: {r.url}")
    if r.status_code != 200:
        raise CollectorError(f"Wayback HTTP {r.status_code}: {r.url}")


def _wb_to(as_of: datetime) -> str:
    return f"{as_of.astimezone(timezone.utc):%Y%m%d%H%M%S}"


def _wb_ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def _first_capture(client: httpx.Client, url: str) -> datetime | None:
    rows = _cdx(client, url, limit=1, filter="statuscode:200")
    return _wb_ts(rows[0]) if rows else None


def gh_repo_times(client: httpx.Client, owner: str, repo: str):
    """(created_at, first_star, first_fork, first_wayback). 각각 첫 항목만 읽는다. 404 → 모두 None."""
    base = f"{GH_API}/repos/{owner}/{repo}"
    r = _gh(client, base)
    if r.status_code == 404:
        return None, None, None, None
    created = _ts(r.json().get("created_at"))
    star = _first(_gh(client, f"{base}/stargazers", STAR_ACCEPT, params={"per_page": 1, "page": 1}),
                  "starred_at")
    fork = _first(_gh(client, f"{base}/forks", params={"sort": "oldest", "per_page": 1}), "created_at")
    return created, star, fork, _first_capture(client, f"github.com/{owner}/{repo}")


def wayback_snapshot(client: httpx.Client, url: str, as_of: datetime) -> tuple[datetime, str] | None:
    rows = _cdx(client, url, to=_wb_to(as_of), limit=-1, filter="statuscode:200")
    if not rows:
        return None
    r = request(client, "GET", f"https://web.archive.org/web/{rows[-1]}id_/{url}")
    _wb_check(r)
    # 요청한 기록이 없으면 Wayback 은 가장 가까운 기록으로 리다이렉트한다. 최종 URL 의 시각이 as_of 뒤면 쓰지 않는다.
    m = re.search(r"/web/(\d{14})id_/", str(r.url))
    if m is None or _wb_ts(m.group(1)) > as_of:
        return None
    return _wb_ts(m.group(1)), r.text


def tag_sha_at(client: httpx.Client, owner: str, repo: str, tag: str, as_of: datetime,
               notes: list | None = None) -> str | None:
    """as_of 이전 Wayback 페이지에 보이는 /commit/<sha>. 현재 태그가 가리키는 SHA 는 쓰지 않는다.

    Wayback 이 거부(403 등)하면 이 태그는 아카이브 증거 없음 → None, URL 은 notes 에 남긴다 (429 는 전파)."""
    pat = re.compile(rf"/{re.escape(owner)}/{re.escape(repo)}/commit/([0-9a-f]{{7,40}})", re.I)
    t = quote(tag)
    for page in (f"releases/tag/{t}", f"tree/{t}"):
        wb_url = f"https://github.com/{owner}/{repo}/{page}"
        try:
            snap = wayback_snapshot(client, wb_url, as_of)
        except RateLimited:
            raise
        except CollectorError as e:
            if notes is not None:
                notes.append({"kind": "wayback_error", "url": wb_url, "error": str(e)})
            return None
        m = pat.search(snap[1]) if snap else None
        if not m:
            continue
        sha = m.group(1).lower()
        if len(sha) == 40:
            return sha
        r = _gh(client, f"{GH_API}/repos/{owner}/{repo}/commits/{sha}")
        return r.json()["sha"] if r.status_code == 200 else None
    return None


# --- 미래 시각 검사 ----------------------------------------------------------

_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?")


def future_timestamps(obj, as_of: datetime) -> list[str]:
    """직렬화될 obj 의 모든 ISO 시각 문자열(날짜만 있는 것 포함, 자정 UTC 로 간주) 중 as_of 보다 늦은 것."""
    out: list[str] = []

    def walk(o):
        if isinstance(o, datetime):
            if (o if o.tzinfo else o.replace(tzinfo=timezone.utc)) > as_of:
                out.append(str(o))
        elif isinstance(o, str):
            for m in _TS_RE.findall(o):
                try:
                    d = datetime.fromisoformat(m.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if (d if d.tzinfo else d.replace(tzinfo=timezone.utc)) > as_of:
                    out.append(m)
        elif isinstance(o, dict):
            for k, v in o.items():
                walk(k)
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)

    walk(obj)
    return out


# --- GitHub 과거 -------------------------------------------------------------

def historical_github(client: httpx.Client, owner: str, repo: str, as_of: datetime):
    base = f"{GH_API}/repos/{owner}/{repo}"
    web = f"https://github.com/{owner}/{repo}"
    created, star, fork, wb = gh_repo_times(client, owner, repo)
    pb = public_by(star, fork, wb)
    status = repo_status(created, pb, as_of)

    data = {"status": status}
    if (c := _before(created, as_of)):
        data["created_at"] = c
    if (p := _before(pb, as_of)):
        data["public_by"] = p
    items = [Item("github.repo", "github", "repo", "server",
                  created if created and created <= as_of else None, web, data)]
    notes = [{"kind": "repo", "created_at": _iso(created), "first_star": _iso(star),
              "first_fork": _iso(fork), "first_wayback": _iso(wb), "public_by": _iso(pb)}]
    if created is None or status == "absent":
        return items, notes

    # 릴리스·asset (§5.3 규칙 2, 3)
    # ponytail: 릴리스 첫 100개만 (per_page 상한). 100개 넘는 레포는 페이지 순회 추가
    r = _gh(client, f"{base}/releases", params={"per_page": 100})
    public_rels: list[tuple[datetime, str, str]] = []
    n_rel = 0  # 모델에 보이는 id 는 유지된 항목만 센다 (숨은 항목 수가 새지 않게)
    for rel in (r.json() if r.status_code == 200 else []):
        pub = _ts(rel.get("published_at"))
        avail = item_available(pub, status, as_of)
        rid = f"github.releases[{n_rel}]"
        n_asset = 0
        if avail == "yes":
            n_rel += 1
            items.append(Item(rid, "github", "release", "server", pub, rel["html_url"],
                              {"tag": rel["tag_name"], "name": rel.get("name"), "published_at": _iso(pub)}))
            public_rels.append((pub, rel["tag_name"], rel["html_url"]))
        else:
            notes.append({"kind": "release", "tag": rel["tag_name"], "published_at": _iso(pub),
                          "reason": avail, "assets": [a["name"] for a in rel.get("assets", [])]})
        for a in rel.get("assets", []):
            created_a = _ts(a["created_at"])
            since = asset_exists_since(created_a, pub)
            a_avail = item_available(since, status, as_of)
            if a_avail == "yes":
                items.append(Item(f"{rid}.assets[{n_asset}]", "github", "asset", "server", since,
                                  a["browser_download_url"],
                                  {"name": a["name"], "size": a.get("size"), "created_at": _iso(created_a)}))
                n_asset += 1
            else:
                notes.append({"kind": "asset", "release": rel["tag_name"], "name": a["name"],
                              "created_at": _iso(created_a),
                              "exists_since": None if since.year > 9000 else _iso(since), "reason": a_avail})

    # 트리·README: 아카이브에서 확인한 태그 SHA 가 있을 때만 API 로. 없으면 Wayback README.
    sha = None
    if public_rels:
        pub, tag, _ = max(public_rels)
        sha = tag_sha_at(client, owner, repo, tag, as_of, notes)
    if sha:
        t = _gh(client, f"{base}/git/trees/{sha}", params={"recursive": 1})
        if t.status_code == 200:
            j = t.json()
            items.append(Item("github.tree", "github", "tree", "server", pub, f"{web}/tree/{sha}",
                              {"sha": sha, "paths": [e["path"] for e in j["tree"] if e["type"] == "blob"],
                               "truncated": bool(j.get("truncated"))}))
        rd = _gh(client, f"{base}/contents/README.md", RAW_ACCEPT, params={"ref": sha})
        if rd.status_code == 200:
            items.append(Item("github.readme", "github", "readme", "server", pub,
                              f"{web}/blob/{sha}/README.md", {"sha": sha, "text": rd.text}))
    elif (snap := wayback_snapshot(client, web, as_of)):
        text = trafilatura.extract(snap[1], favor_recall=True)
        if text:
            items.append(Item("github.readme", "github", "readme", "archive", snap[0], web, {"text": text}))

    # 커밋 메시지는 모델에 주지 않는다 (나중에 공개된 레포의 것일 수 있다)
    c = _gh(client, f"{base}/commits", params={"until": as_of.isoformat(), "per_page": 30})
    for cm in (c.json() if c.status_code == 200 else []):
        notes.append({"kind": "commit", "sha": cm["sha"], "message": cm["commit"]["message"],
                      "date": cm["commit"]["author"]["date"]})
    return items, notes


# --- Hugging Face ------------------------------------------------------------

def historical_hf(client: httpx.Client, repo_id: str, as_of: datetime, api: HfApi | None = None):
    api = api or HfApi()
    prefix, kind = next(((p, k) for p, k in (("datasets/", "dataset"), ("spaces/", "space"))
                         if repo_id.startswith(p)), ("", "model"))
    name = repo_id[len(prefix):]
    try:
        created = api.repo_info(name, repo_type=kind).created_at
    except RepositoryNotFoundError:
        created = None
    wb = _first_capture(client, f"huggingface.co/{repo_id}")  # HF 는 공개 전환 시각이 없다 → 첫 보존 기록
    status = repo_status(created, wb, as_of)
    url = f"https://huggingface.co/{repo_id}"

    data = {"status": status}
    if (c := _before(created, as_of)):
        data["created_at"] = c
    if (p := _before(wb, as_of)):
        data["public_by"] = p
    items = [Item("hf.repo", "hf", "repo", "server", created if created and created <= as_of else None, url, data)]
    notes = [{"kind": "repo", "created_at": _iso(created), "first_wayback": _iso(wb)}]
    if status == "absent" or created is None:
        return items, notes

    past = [c for c in api.list_repo_commits(name, repo_type=kind) if c.created_at <= as_of]
    if not past:
        return items, notes
    last = max(past, key=lambda c: c.created_at)
    files = list(api.list_repo_files(name, revision=last.commit_id, repo_type=kind))
    if status == "public":
        items.append(Item("hf.files", "hf", "hf_files", "server", last.created_at, url,
                          {"revision": last.commit_id, "files": files}))
    else:
        notes.append({"kind": "hf_files", "revision": last.commit_id,
                      "commit_time": _iso(last.created_at), "files": files})
    return items, notes


# --- arXiv -------------------------------------------------------------------

_VERSION_RE = re.compile(r"\[(v\d+)\](?:</a>)?</strong>\s*([A-Za-z]{3}, \d{1,2} [A-Za-z]{3} \d{4} [\d:]{8} \w+)")
_URL_RE = re.compile(r"https?://[^\s<>\"')]+")


def _strip(s: str) -> str:
    s = re.sub(r'<span class="descriptor">.*?</span>', "", s, flags=re.S)
    return " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", s)).split())


def _block(page: str, pattern: str) -> str:
    m = re.search(pattern, page, re.S)
    return m.group(1) if m else ""


def _arxiv_item(page: str, vurl: str, ver: str, when: datetime, seen: list, evidence: str) -> Item:
    abstract_html = _block(page, r'<blockquote class="abstract[^"]*">(.*?)</blockquote>')
    comment_html = _block(page, r'<td class="tablecell comments[^"]*">(.*?)</td>')
    links = list(dict.fromkeys(
        _URL_RE.findall(_html.unescape(abstract_html + " " + comment_html))))
    return Item("arxiv.version", "arxiv", "arxiv_version", evidence, when, vurl, {
        "version": ver, "submitted_at": _iso(when),
        "versions": [{"version": v, "submitted_at": _iso(d)} for v, d in sorted(seen, key=lambda x: x[1])],
        "title": _strip(_block(page, r'<h1 class="title[^"]*">(.*?)</h1>')),
        "abstract": _strip(abstract_html), "comment": _strip(comment_html), "links": links})


def historical_arxiv(client: httpx.Client, arxiv_id: str, as_of: datetime):
    base = f"https://arxiv.org/abs/{arxiv_id}"
    r = request(client, "GET", base)
    r.raise_for_status()
    versions = [(v, parse_ts(parsedate_to_datetime(d))) for v, d in _VERSION_RE.findall(r.text)]
    notes = [{"kind": "arxiv_version", "version": v, "submitted_at": _iso(d)}
             for v, d in versions if d > as_of]
    seen = [(v, d) for v, d in versions if d <= as_of]
    if not seen:
        return [], notes
    ver, when = max(seen, key=lambda x: x[1])
    vurl = f"{base}{ver}"
    page = request(client, "GET", vurl)
    page.raise_for_status()
    item = _arxiv_item(page.text, vurl, ver, when, seen, "server")
    return [item], notes


# --- 프로젝트 페이지 ---------------------------------------------------------

def historical_page(client: httpx.Client, url: str, as_of: datetime):
    snap = wayback_snapshot(client, url, as_of)
    notes: list[dict] = []
    if snap is None:
        return [], notes
    when, body = snap
    text = trafilatura.extract(body, favor_recall=True) or ""
    links = list(dict.fromkeys(
        urljoin(url, h) for h in re.findall(r'href=["\']([^"\']+)["\']', body)
        if h.startswith(("http://", "https://", "/")) or not re.match(r"[a-z]+:", h)))[:MAX_LINKS]
    items = [Item("page.text", "page", "page_text", "archive", when, url, {"text": text, "links": links})]
    for i, link in enumerate(links):
        try:
            rows = _cdx(client, link, to=_wb_to(as_of), limit=-1, filter="statuscode:200")
        except RateLimited:
            raise
        except CollectorError as e:  # R9: 이 링크만 아카이브 증거 없음
            notes.append({"kind": "wayback_error", "url": link, "error": str(e)})
            continue
        if rows:
            at = _wb_ts(rows[-1])
            items.append(Item(f"page.links[{i}]", "link", "link_probe", "archive", at, link,
                              {"url": link, "avail": link_available("historical", as_of, None, at)}))
    return items, notes


# --- 실시간 ------------------------------------------------------------------

def probe_link(client: httpx.Client, url: str) -> Probe:
    """Range 요청 한 번. 본문은 읽지 않는다 (stream 으로 헤더만)."""
    with client.stream("GET", url, headers={"Range": "bytes=0-1023"}, follow_redirects=True) as r:
        cr = r.headers.get("Content-Range", "")
        total = cr.rsplit("/", 1)[-1] if "/" in cr else r.headers.get("Content-Length", "")
        return Probe(r.status_code, r.headers.get("Content-Type", ""),
                     int(total) if total.isdigit() else None, str(r.url))


_SOFT_HOSTS = ("drive.google.com", "docs.google.com", "drive.usercontent.google.com", "huggingface.co")
_DL_HOSTS = _SOFT_HOSTS[:3] + ("dropbox.com", "onedrive.live.com", "1drv.ms", "sharepoint.com")
_DL_EXT = (".zip", ".pt", ".safetensors", ".ckpt")
_DRIVE_ID = re.compile(r"/file/d/([\w-]+)|[?&]id=([\w-]+)")


def _host_in(url: str, hosts) -> bool:
    host = urlparse(url).hostname or ""
    return any(host == h or host.endswith("." + h) for h in hosts)


def _is_download(url: str) -> bool:
    u = urlparse(url)
    return (_host_in(url, _DL_HOSTS) or "onedrive" in (u.hostname or "")
            or (u.hostname == "huggingface.co" and "/resolve/" in u.path)
            or u.path.lower().endswith(_DL_EXT))


def _probe_url(url: str) -> str:
    """Drive 공유 링크는 HTML 뷰어 페이지다 → 직접 다운로드 주소로 바꿔 조회한다."""
    if _host_in(url, ("drive.google.com", "docs.google.com")):
        m = _DRIVE_ID.search(url)
        if m:
            return f"https://drive.usercontent.google.com/download?id={m.group(1) or m.group(2)}&export=download"
    return url


def live_github(owner: str, repo: str, as_of: datetime, client: httpx.Client | None = None) -> list[Item]:
    client = client or make_client()
    base = f"{GH_API}/repos/{owner}/{repo}"
    web = f"https://github.com/{owner}/{repo}"

    def item(id, kind, url, data):
        return Item(id, "github", kind, "observed", as_of, url, data)

    r = _gh(client, base)
    if r.status_code == 404:
        return [item("github.repo", "repo", web, {"status": "absent"})]
    r.raise_for_status()
    meta = r.json()
    items = [item("github.repo", "repo", web, {"status": "public", "created_at": meta.get("created_at"),
                                               "default_branch": meta.get("default_branch")})]
    # ponytail: 릴리스 첫 100개, 태그 첫 100개만. 더 필요하면 페이지 순회
    rels = _gh(client, f"{base}/releases", params={"per_page": 100})
    for i, rel in enumerate(rels.json() if rels.status_code == 200 else []):
        if rel.get("draft"):
            continue
        rid = f"github.releases[{i}]"
        items.append(item(rid, "release", rel["html_url"], {
            "tag": rel["tag_name"], "name": rel.get("name"), "published_at": rel.get("published_at")}))
        for j, a in enumerate(rel.get("assets", [])):
            items.append(item(f"{rid}.assets[{j}]", "asset", a["browser_download_url"], {
                "name": a["name"], "size": a.get("size"), "created_at": a.get("created_at"),
                "release_published_at": rel.get("published_at")}))
    tags = _gh(client, f"{base}/tags", params={"per_page": 100})
    if tags.status_code == 200 and tags.json():
        items.append(item("github.tags", "tags", f"{web}/tags", {"names": [t["name"] for t in tags.json()]}))
    branch = meta.get("default_branch") or "main"
    t = _gh(client, f"{base}/git/trees/{quote(branch)}", params={"recursive": 1})
    if t.status_code == 200:
        j = t.json()
        items.append(item("github.tree", "tree", f"{web}/tree/{branch}", {
            "paths": [e["path"] for e in j["tree"] if e["type"] == "blob"], "truncated": bool(j.get("truncated"))}))
    rd = _gh(client, f"{base}/readme", RAW_ACCEPT)
    if rd.status_code == 200:
        items.append(item("github.readme", "readme", web, {"text": rd.text}))
    cs = _gh(client, f"{base}/commits", params={"per_page": 30})
    for i, c in enumerate(cs.json() if cs.status_code == 200 else []):
        items.append(item(f"github.commits[{i}]", "commit", c.get("html_url") or f"{web}/commit/{c['sha']}", {
            "sha": c["sha"], "message": c["commit"]["message"], "date": c["commit"]["author"]["date"]}))
    return items


def live_hf(repo_id: str, as_of: datetime, api: HfApi | None = None) -> list[Item]:
    api = api or HfApi()
    prefix, kind = next(((p, k) for p, k in (("datasets/", "dataset"), ("spaces/", "space"))
                         if repo_id.startswith(p)), ("", "model"))
    url = f"https://huggingface.co/{repo_id}"
    try:
        info = api.repo_info(repo_id[len(prefix):], repo_type=kind)
    except RepositoryNotFoundError:
        return [Item("hf.repo", "hf", "repo", "observed", as_of, url, {"status": "absent", "repo_type": kind})]
    items = [Item("hf.repo", "hf", "repo", "observed", as_of, url,
                  {"status": "public", "repo_type": kind, "gated": bool(getattr(info, "gated", False)),
                   "created_at": _iso(getattr(info, "created_at", None))})]
    items.append(Item("hf.files", "hf", "hf_files", "observed", as_of, url,
                      {"revision": info.sha, "files": list(api.list_repo_files(repo_id[len(prefix):], repo_type=kind))}))
    return items


def live_arxiv(client: httpx.Client, arxiv_id: str, as_of: datetime) -> list[Item]:
    """현재 /abs/{id} (최신 버전)."""
    base = f"https://arxiv.org/abs/{arxiv_id}"
    r = request(client, "GET", base)
    r.raise_for_status()
    versions = [(v, parse_ts(parsedate_to_datetime(d))) for v, d in _VERSION_RE.findall(r.text)]
    ver, when = max(versions, key=lambda x: x[1]) if versions else ("v1", as_of)
    return [replace(_arxiv_item(r.text, f"{base}{ver}", ver, when, versions, "observed"), available_since=as_of)]


def live_page(client: httpx.Client, url: str, as_of: datetime) -> list[Item]:
    r = request(client, "GET", url)
    r.raise_for_status()
    text = trafilatura.extract(r.text, favor_recall=True) or ""
    links = list(dict.fromkeys(urljoin(url, h) for h in re.findall(r'href=["\']([^"\']+)["\']', r.text)
                               if h.startswith(("http://", "https://", "/"))))
    items = [Item("page.text", "page", "page_text", "observed", as_of, url, {"text": text, "links": links})]
    for i, link in enumerate([l for l in links if _is_download(l)][:MAX_LINKS]):
        target = _probe_url(link)
        try:
            probe = probe_link(client, target)
        except httpx.HTTPError:
            probe = None  # 조회 실패는 "없음" 이 아니라 unclear
        avail = link_available("live", as_of, probe, None)
        data = {"url": link, "avail": avail}
        if target != link:
            data["probed_url"] = target
        if probe and avail == "no" and _host_in(link, _SOFT_HOSTS):
            # Drive 큰 파일 경고 페이지(HTML), HF gated repo(401/403) 는 "없음" 의 증거가 아니다
            if probe.status in (401, 403):
                data["avail"], data["reason"] = "unclear", f"HTTP {probe.status} (login/gated)"
            elif probe.content_type.lower().startswith("text/html"):
                data["avail"], data["reason"] = "unclear", "HTML response (warning/viewer page)"
        items.append(Item(f"page.links[{i}]", "link", "link_probe", "observed", as_of, link, data))
    return items


# --- 묶음 조립 ---------------------------------------------------------------

CAPS = {"tree": 300, "commits": 30, "links": 50, "readme": 8192, "page_text": 8192}


def _clip_text(s: str, n: int) -> str:
    return s.encode()[:n].decode(errors="ignore")


def _apply_caps(items: list[dict]) -> tuple[list[dict], dict]:
    """직렬화된 항목에 크기 상한을 적용한다. 반환: (잘린 항목, {이름: 원래 개수/바이트})."""
    trunc: dict = {}
    out, n_commit = [], 0
    for it in items:
        it = {**it, "data": dict(it.get("data", {}))}
        d = it["data"]
        it.setdefault("kind", "")
        if it["kind"] == "commit":
            n_commit += 1
            if n_commit > CAPS["commits"]:
                trunc["commits"] = n_commit
                continue
        if it["kind"] == "tree" and len(d["paths"]) > CAPS["tree"]:
            trunc["tree"] = len(d["paths"])
            d["paths"] = d["paths"][:CAPS["tree"]]
        for kind, key, cap_key in (("readme", "text", "readme"), ("page_text", "text", "page_text")):
            if it["kind"] == kind and len(d[key].encode()) > CAPS[cap_key]:
                trunc[cap_key] = len(d[key].encode())
                d[key] = _clip_text(d[key], CAPS[cap_key])
        if it["kind"] == "page_text" and len(d.get("links", [])) > CAPS["links"]:
            trunc["links"] = len(d["links"])
            d["links"] = d["links"][:CAPS["links"]]
        out.append(it)
    if "commits" in trunc:
        trunc["commits"] = n_commit
    return out, trunc


def _gh_slug(url: str) -> tuple[str, str]:
    owner, repo = urlparse(url).path.strip("/").split("/")[:2]
    return owner, repo


def build_bundle(target: Target, as_of: datetime, kind: Literal["live", "historical"], *,
                 out_dir: Path = Path("research/dataset/bundles"), client: httpx.Client | None = None) -> dict:
    client = client or make_client()
    urls = target.urls
    items: list[Item] = []
    notes: list = []
    if unknown := set(urls) - {"github", "hf", "arxiv", "page"}:
        raise ValueError(f"{target.id}: 수집기가 없는 소스 {sorted(unknown)}")
    if kind == "live":
        if urls.get("github"):
            items += live_github(*_gh_slug(urls["github"]), as_of, client)
        for k, rid in enumerate(urls.get("hf") or []):
            its = live_hf(rid, as_of)
            items += [replace(i, id=f"hf{k + 1}." + i.id[3:]) for i in its] if k else its
        if urls.get("arxiv"):
            items += live_arxiv(client, urls["arxiv"], as_of)
        if urls.get("page"):
            items += live_page(client, urls["page"], as_of)
    else:
        parts = []
        if urls.get("github"):
            parts.append(historical_github(client, *_gh_slug(urls["github"]), as_of))
        for k, rid in enumerate(urls.get("hf") or []):
            its, ns = historical_hf(client, rid, as_of)
            # 여러 HF repo 의 id 충돌 방지 (첫 repo 는 "hf.")
            parts.append(([replace(i, id=f"hf{k + 1}." + i.id[3:]) for i in its] if k else its, ns))
        if urls.get("arxiv"):
            parts.append(historical_arxiv(client, urls["arxiv"], as_of))
        if urls.get("page"):
            parts.append(historical_page(client, urls["page"], as_of))
        for its, ns in parts:
            items += its
            notes += ns

    sid = sample_id(target.id, as_of)
    ser = json.loads(json.dumps([asdict(i) for i in items], default=lambda d: d.isoformat()))
    if kind == "historical" and (bad := future_timestamps(ser, as_of)):
        raise ValueError(f"{sid}: 모델 입력에 as_of 이후 시각: {bad[:3]}")
    base = {"sample_id": sid, "target_id": target.id, "as_of": as_of.isoformat(), "form": "original"}
    full = {**base, "items": ser, "truncated": {}}
    capped, trunc = _apply_caps(ser)
    bundle = {**base, "items": capped, "truncated": trunc}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{sid}.full.json").write_text(json.dumps(full, ensure_ascii=False, indent=1))
    (out_dir / f"{sid}.original.json").write_text(json.dumps(bundle, ensure_ascii=False, indent=1))
    if kind == "historical":
        (out_dir / f"{sid}.notes.json").write_text(json.dumps(notes, ensure_ascii=False, indent=1))
    return bundle
