"""§5.3 시점 판정 순수 함수. 모든 datetime 은 aware UTC."""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from .types import Avail, RepoStatus

_MAX = datetime.max.replace(tzinfo=timezone.utc)


def parse_ts(s: str | datetime) -> datetime:
    d = datetime.fromisoformat(s) if isinstance(s, str) else s
    if d.tzinfo is None or d.utcoffset() is None:
        raise ValueError(f"naive datetime: {s!r}")
    return d.astimezone(timezone.utc)


def public_by(first_star: datetime | None, first_fork: datetime | None,
              first_wayback: datetime | None) -> datetime | None:
    vals = [v for v in (first_star, first_fork, first_wayback) if v is not None]
    return min(vals) if vals else None


def repo_status(created_at: datetime | None, public_by: datetime | None, as_of: datetime) -> RepoStatus:
    if created_at is None:
        return "unclear"
    if as_of < created_at:
        return "absent"
    if public_by is None or as_of < public_by:
        return "unclear"
    return "public"


def item_available(exists_since: datetime | None, repo: RepoStatus, as_of: datetime,
                   archived_at: datetime | None = None) -> Avail:
    if archived_at is not None and archived_at <= as_of:
        return "yes"
    if exists_since is None:
        return "unclear"
    if exists_since > as_of:
        return "no"
    if repo == "public":
        return "yes"
    if repo == "absent":
        return "no"
    return "unclear"


def asset_exists_since(asset_created_at: datetime, release_published_at: datetime | None) -> datetime | None:
    if release_published_at is None:
        return _MAX
    return max(asset_created_at, release_published_at)


@dataclass
class Probe:
    status: int
    content_type: str
    size: int | None
    final_url: str


def probe_ok(p: Probe) -> bool:
    return (p.status in (200, 206)
            and not p.content_type.lower().startswith("text/html")
            and p.size is not None and p.size > 0)


def link_available(sample_kind: Literal["live", "historical"], as_of: datetime,
                   probe: Probe | None, archived_ok_at: datetime | None) -> Avail:
    if sample_kind == "live":
        if probe is None:
            return "unclear"
        return "yes" if probe_ok(probe) else "no"
    return "yes" if archived_ok_at is not None and archived_ok_at <= as_of else "unclear"
