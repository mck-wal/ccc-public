"""Opt-in, metadata-only stable release check. This module never downloads or installs a package."""
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from http.client import HTTPException, RemoteDisconnected, IncompleteRead
import json
import re
import socket
import ssl
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from .update_transport import with_windows_fallback

RELEASES = "https://github.com/mck-wal/ccc-public/releases"
MANIFEST_URL = "https://raw.githubusercontent.com/mck-wal/ccc-public/main/update/stable-win-x64.json"
_MANIFEST_LIMIT = 16 * 1024
_LIMIT = 256 * 1024
_LATEST_WEB = RELEASES + "/latest"
_WEB_PATH = "/mck-wal/ccc-public/releases"
_SHA256 = re.compile(r"sha256:([a-fA-F0-9]{64})\Z", re.ASCII)
_MANIFEST_SHA256 = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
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
    manifest: bytes = field(default=b"", repr=False, compare=False)  # Only the raw official pointer; not yet trusted for install.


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


def _release_tag(tag):
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise UpdateUnavailable("无法识别正式发行标签")
    parts = _parts(tag)
    version = ".".join(map(str, parts))
    return parts, version, f"CCC-{version}-Windows-x64.zip"


def _notes(value):
    # Plain text only, including for a malformed escape or hidden control character.
    lines = ("".join(c for c in line if c.isprintable()).strip() for line in value.splitlines())
    lines = [line for line in lines if line]
    notes = "\n".join(lines[:5]) + ("…" if len(lines) > 5 else "")
    return notes[:439].rstrip() + "…" if len(notes) > 440 else notes


def parse_manifest(data, current):
    if (not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1
            or data.get("channel") != "stable" or data.get("platform") != "windows-x64"):
        raise UpdateUnavailable("更新清单的格式、渠道或平台不匹配")
    tag = data.get("tag")
    remote, version, name = _release_tag(tag)
    size, digest, notes = data.get("asset_size"), data.get("sha256"), data.get("notes")
    if (data.get("asset_name") != name or type(size) is not int or size < 1
            or not isinstance(digest, str) or not _MANIFEST_SHA256.fullmatch(digest)
            or not isinstance(notes, str)):
        raise UpdateUnavailable("更新清单没有有效的 Windows x64 发行附件")
    return Release(version, _state(remote, _parts(current)), _notes(notes), tag, name, digest, size)


def _request(url, accept):
    return Request(url, headers={"Accept": accept, "User-Agent": "CCC-Update-Check"})


def _body(resp, url, limit=_LIMIT):
    if resp.geturl() != url:
        raise UpdateUnavailable("发行信息地址不匹配")
    raw = resp.read(limit + 1)
    if len(raw) > limit:
        raise UpdateUnavailable("发行信息过大")
    return raw


def _no_duplicates(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate JSON key")
        values[key] = value
    return values


def parse_manifest_bytes(raw, current):
    if not isinstance(raw, bytes) or len(raw) > _MANIFEST_LIMIT:
        raise UpdateUnavailable("发行信息过大或格式无效")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (ValueError, RecursionError) as exc:
        raise UpdateUnavailable("更新清单不是有效的发行数据") from exc
    return parse_manifest(data, current)


def _manifest(current, opener):
    request = _request(MANIFEST_URL, "application/json")
    # This is a manual check. Ask intermediaries to revalidate without changing the URL.
    request.add_header("Cache-Control", "no-cache")
    with opener(request, timeout=6) as resp:
        raw = _body(resp, MANIFEST_URL, _MANIFEST_LIMIT)
    return replace(parse_manifest_bytes(raw, current), manifest=raw)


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
            target = exc.headers.get("Location", "") if exc.headers else ""
        finally:
            exc.close()
    # Never follow arbitrary redirects. GitHub's own latest stable release pointer
    # supplies the tag; only make a new request at our fixed expanded-assets path.
    if target.startswith(_WEB_PATH + "/tag/"):
        target = "https://github.com" + target
    if not target.startswith(RELEASES + "/tag/"):
        raise UpdateUnavailable("官网未指向 CCC 正式发行版")
    tag = target[len(RELEASES + "/tag/"):]
    remote, version, name = _release_tag(tag)
    installed = _parts(current)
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
_CHECK_ERRORS = _NETWORK + (UpdateUnavailable,)


def _reason(exc):
    if isinstance(exc, UpdateUnavailable):
        return str(exc)
    if isinstance(exc, HTTPError):
        if exc.code == 429:
            return "访问过于频繁（HTTP 429）"
        if exc.code == 404:
            return "暂未发布（HTTP 404）"
        return f"HTTP {exc.code}"
    cause = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(cause, (TimeoutError, socket.timeout)):
        return "连接超时"
    if isinstance(cause, ssl.SSLCertVerificationError):
        return "HTTPS 证书校验失败"
    if isinstance(cause, (ssl.SSLEOFError, ssl.SSLZeroReturnError, RemoteDisconnected, ConnectionResetError)) or (
            isinstance(cause, ssl.SSLError) and getattr(cause, "reason", "") == "UNEXPECTED_EOF_WHILE_READING"):
        return "HTTPS 连接被提前关闭，未取得版本信息"
    if isinstance(cause, ssl.SSLError):
        return "TLS 连接失败"
    if isinstance(cause, socket.gaierror):
        return "域名解析失败"
    return "网络连接失败"


def check_release(current, *, opener=None):
    """Opt-in, bounded official metadata GETs; no accounts, mirrors or package download."""
    _parts(current)
    if opener is None:
        opener = with_windows_fallback(build_opener(_NoRedirect()).open)
    try:
        return _manifest(current, opener)
    except _CHECK_ERRORS as exc:
        manifest_error = _reason(exc)
        if isinstance(exc, HTTPError):
            exc.close()
    # One fresh connection on transient early disconnect, not for a denial,
    # bad certificate, missing release, rate limit, or untrusted response.
    for attempt in range(2):
        try:
            return _web(current, opener)
        except _CHECK_ERRORS as exc:
            cause = exc.reason if isinstance(exc, URLError) else exc
            if not attempt and isinstance(cause, (ssl.SSLEOFError, ConnectionResetError,
                                                  RemoteDisconnected, IncompleteRead)):
                continue
            web_error = _reason(exc)
            if isinstance(exc, HTTPError):
                exc.close()
            raise UpdateUnavailable(f"更新清单：{manifest_error}；官方发行页：{web_error}。本次未确认最新版本；请稍后重试或打开发行页。") from exc
