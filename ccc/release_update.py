"""Opt-in, metadata-only stable release check. This module never downloads or installs a package."""
from dataclasses import dataclass
import json
import re
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

RELEASES = "https://github.com/mck-wal/ccc-public/releases"
LATEST_API = "https://api.github.com/repos/mck-wal/ccc-public/releases/latest"
_LIMIT = 256 * 1024
_VERSION = re.compile(r"v?(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})\Z", re.ASCII)


class UpdateUnavailable(ValueError):
    """No trustworthy, compatible public release record currently available."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@dataclass(frozen=True)
class Release:
    version: str
    state: str  # newer, current, ahead
    notes: str


def _parts(value):
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise UpdateUnavailable("无法识别稳定版本号")
    return tuple(map(int, match.groups()))


def parse_release(data, current):
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        raise UpdateUnavailable("未取得正式发行版")
    tag = data.get("tag_name")
    remote, installed = _parts(tag), _parts(current)
    version = ".".join(map(str, remote))
    if data.get("html_url") != f"{RELEASES}/tag/{tag}":
        raise UpdateUnavailable("无法确认版本来自 CCC 官方发行仓库")
    filename = f"CCC-{version}-Windows-x64.zip"
    assets = data.get("assets")
    if not isinstance(assets, list) or not any(isinstance(a, dict) and a.get("name") == filename
            and a.get("state") == "uploaded" and type(a.get("size")) is int and a["size"] > 0
            and a.get("browser_download_url") == f"{RELEASES}/download/{tag}/{filename}" for a in assets):
        raise UpdateUnavailable("尚无可用的 Windows x64 正式便携包")
    body = data.get("body")
    # Text preview only: do not execute markup or open links from release notes.
    lines = [line.strip() for line in body.splitlines() if line.strip()] if isinstance(body, str) else []
    notes = "\n".join(lines[:5]) + ("…" if len(lines) > 5 else "")
    if len(notes) > 440:
        notes = notes[:439].rstrip() + "…"
    return Release(version, "newer" if remote > installed else "ahead" if remote < installed else "current", notes)


def check_release(current, *, opener=None):
    """A single explicit public GET; no account, device identifiers or usage data."""
    if opener is None:
        opener = build_opener(_NoRedirect()).open
    request = Request(LATEST_API, headers={"Accept": "application/vnd.github+json", "User-Agent": "CCC-Update-Check"})
    try:
        with opener(request, timeout=6) as resp:
            if resp.geturl() != LATEST_API:
                raise UpdateUnavailable("发行信息地址不匹配")
            raw = resp.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise UpdateUnavailable("发行信息过大")
        data = json.loads(raw.decode("utf-8"))
    except (OSError, URLError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise UpdateUnavailable("无法读取 GitHub 发行信息，请稍后重试") from exc
    return parse_release(data, current)
