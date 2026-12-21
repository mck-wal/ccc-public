"""Opt-in, metadata-only stable release check. This module never downloads or installs a package."""
from dataclasses import dataclass
from html.parser import HTMLParser
from http.client import HTTPException, RemoteDisconnected, IncompleteRead
import json
import re
import socket
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

RELEASES = "https://github.com/mck-wal/ccc-public/releases"
LATEST_API = "https://api.github.com/repos/mck-wal/ccc-public/releases/latest"
_LIMIT = 256 * 1024
_LATEST_WEB = RELEASES + "/latest"
_WEB_PATH = "/mck-wal/ccc-public/releases"
_SHA256 = re.compile(r"sha256:([a-fA-F0-9]{64})\Z", re.ASCII)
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
    tag: str = ""
    asset_name: str = ""
    sha256: str = ""  # Integrity metadata only: no digest from either source, even present, authorizes installation.
    asset_size: int = 0  # The public HTML does not supply an exact byte count.


def _parts(value):
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise UpdateUnavailable("无法识别稳定版本号")
    return tuple(map(int, match.groups()))


def _digest(value):
    m = _SHA256.fullmatch(value) if isinstance(value, str) else None
    return m.group(1).lower() if m else ""


def _state(remote, installed):
    return "newer" if remote > installed else "ahead" if remote < installed else "current"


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
    asset = next((a for a in (assets or []) if isinstance(a, dict) and a.get("name") == filename
            and a.get("state") == "uploaded" and type(a.get("size")) is int and a["size"] > 0
            and a.get("browser_download_url") == f"{RELEASES}/download/{tag}/{filename}"), None) if isinstance(assets, list) else None
    if not asset:
        raise UpdateUnavailable("尚无可用的 Windows x64 正式便携包")
    body = data.get("body")
    # Text preview only: do not execute markup or open links from release notes.
    lines = [line.strip() for line in body.splitlines() if line.strip()] if isinstance(body, str) else []
    notes = "\n".join(lines[:5]) + ("…" if len(lines) > 5 else "")
    if len(notes) > 440:
        notes = notes[:439].rstrip() + "…"
    return Release(version, _state(remote, installed), notes, tag, filename, _digest(asset.get("digest")), asset["size"])


def _request(url, accept):
    return Request(url, headers={"Accept": accept, "User-Agent": "CCC-Update-Check"})


def _body(resp, url):
    if resp.geturl() != url:
        raise UpdateUnavailable("发行信息地址不匹配")
    raw = resp.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise UpdateUnavailable("发行信息过大")
    return raw


def _api(current, opener):
    with opener(_request(LATEST_API, "application/vnd.github+json"), timeout=6) as resp:
        raw = _body(resp, LATEST_API)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise UpdateUnavailable("GitHub 接口返回的不是有效发行数据") from exc
    return parse_release(data, current)


class _PublishedAsset(HTMLParser):
    """Read only the exact asset link and GitHub-generated checksum control for that asset."""
    def __init__(self, tag, name):
        super().__init__()
        self.path = f"{_WEB_PATH}/download/{tag}/{name}"
        self.digest_label = f"Copy to clipboard digest for {name}"
        self.found = False
        self.digests = set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href") in (self.path, "https://github.com" + self.path):
            self.found = True
        elif tag == "clipboard-copy" and a.get("aria-label") == self.digest_label:
            self.digests.add(_digest(a.get("value")))


def _web(current, opener):
    try:
        with opener(_request(_LATEST_WEB, "text/html"), timeout=6) as resp:
            target = resp.geturl()
    except HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise
        try:
            target = exc.headers.get("Location", "")
        finally:
            exc.close()
    # Never follow arbitrary redirects. GitHub's own latest stable release pointer
    # supplies the tag; only make a new request at our fixed expanded-assets path.
    if target.startswith(_WEB_PATH + "/tag/"):
        target = "https://github.com" + target
    if not target.startswith(RELEASES + "/tag/"):
        raise UpdateUnavailable("官网未指向 CCC 正式发行版")
    tag = target[len(RELEASES + "/tag/"):]
    remote, installed = _parts(tag), _parts(current)
    version = ".".join(map(str, remote))
    name = f"CCC-{version}-Windows-x64.zip"
    url = f"{RELEASES}/expanded_assets/{tag}"
    with opener(_request(url, "text/html"), timeout=6) as resp:
        raw = _body(resp, url)
    reader = _PublishedAsset(tag, name)
    try:
        reader.feed(raw.decode("utf-8"))
        reader.close()
    except (UnicodeError, ValueError, AssertionError) as exc:
        raise UpdateUnavailable("无法识别官网发行附件列表") from exc
    if not reader.found:
        raise UpdateUnavailable("官网尚无匹配的 Windows x64 正式便携包")
    digest = next(iter(reader.digests)) if len(reader.digests) == 1 else ""
    return Release(version, _state(remote, installed), "", tag, name, digest, 0)


_NETWORK = (OSError, URLError, HTTPException)
_WEB_ERRORS = _NETWORK + (UpdateUnavailable,)
# Respect the API reset/retry time instead of hammering a shared anonymous quota.
_skip_api_until = 0.0


def _reason(exc):
    if isinstance(exc, UpdateUnavailable):
        return str(exc)
    if isinstance(exc, HTTPError):
        if exc.code == 429 or (exc.code == 403 and (exc.headers.get("X-RateLimit-Remaining") == "0"
                or "rate limit" in str(exc.reason).lower())):
            return f"匿名请求次数已用完（HTTP {exc.code}）"
        return f"HTTP {exc.code}"
    cause = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(cause, (TimeoutError, socket.timeout)):
        return "连接超时"
    if isinstance(cause, ssl.SSLCertVerificationError):
        return "HTTPS 证书校验失败"
    if isinstance(cause, ssl.SSLError):
        return "TLS 连接失败"
    if isinstance(cause, socket.gaierror):
        return "域名解析失败"
    return "网络连接失败"


def _cooldown(headers, now):
    for key, relative in (("Retry-After", True), ("X-RateLimit-Reset", False)):
        s = headers.get(key, "")
        if isinstance(s, str) and s.isascii() and s.isdigit() and len(s) < 12:
            delay = int(s) if relative else int(s) - now
            if delay > 0:
                return delay
    return 60


def check_release(current, *, opener=None):
    """Opt-in, bounded official metadata GETs; no accounts, mirrors or package download."""
    global _skip_api_until
    native = opener is None
    if native:
        opener = build_opener(_NoRedirect()).open
    now = time.time()
    api_error = "匿名接口限流中"
    if not native or now >= _skip_api_until:
        try:
            return _api(current, opener)
        except _NETWORK as exc:
            api_error = _reason(exc)
            if isinstance(exc, HTTPError):
                if native and (exc.code == 429 or exc.headers.get("X-RateLimit-Remaining") == "0"):
                    _skip_api_until = now + _cooldown(exc.headers, now)
                exc.close()
    # One fresh connection on transient early disconnect, not for a denial,
    # bad certificate, missing release, rate limit, or untrusted response.
    for attempt in range(2):
        try:
            return _web(current, opener)
        except _WEB_ERRORS as exc:
            cause = exc.reason if isinstance(exc, URLError) else exc
            if not attempt and isinstance(cause, (ssl.SSLEOFError, ConnectionResetError,
                                                  RemoteDisconnected, IncompleteRead)):
                continue
            web_error = _reason(exc)
            if isinstance(exc, HTTPError):
                exc.close()
            raise UpdateUnavailable(f"GitHub 接口：{api_error}；官方发行页：{web_error}。请稍后重试或打开发行页。") from exc
