"""Read public updater resources via Windows' own verified HTTPS stack after a transient I/O error.

No redirects, cookies, integrated authentication, alternative hosts or certificate exceptions.
An explicitly configured environment proxy/CA policy is not overridden. Redirects and package
authentication remain the responsibility of release_update and update_verify.
"""
import ctypes
from email.message import Message
from http.client import RemoteDisconnected
import io
import os
import socket
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import getproxies_environment


def _transient(exc):
    if isinstance(exc, HTTPError):
        return False
    cause = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(cause, ssl.SSLCertVerificationError):
        return False
    return (isinstance(cause, (TimeoutError, ConnectionError, RemoteDisconnected, socket.gaierror,
                               ssl.SSLEOFError, ssl.SSLZeroReturnError))
            or isinstance(cause, ssl.SSLError) and getattr(cause, "reason", "") == "UNEXPECTED_EOF_WHILE_READING")


def _windows_policy_compatible():
    if os.name != "nt" or os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return False
    configured = getproxies_environment()
    return not any(configured.get(k) for k in ("all", "https", "http", "no"))


def _safe_request(request):
    try:
        url = request.full_url
        if len(url) > 4096 or any(not 32 < ord(c) < 127 or c in "\\#" for c in url):
            return False
        p = urlsplit(url)
        return (request.get_method() == "GET" and request.data is None and p.scheme == "https"
                and p.netloc in ("github.com", "raw.githubusercontent.com",
                                 "release-assets.githubusercontent.com", "objects.githubusercontent.com")
                and all(k.lower() in ("accept", "cache-control", "user-agent") and
                        not any(ord(ch) < 32 or ord(ch) >= 127 for ch in v)
                        for k, v in request.header_items()))
    except (AttributeError, TypeError, ValueError):
        return False


def with_windows_fallback(primary):
    """Keep configured urllib behavior; retry a safe GET only on eligible pre-response failures."""
    def open_request(request, *, timeout):
        deadline = time.monotonic() + 2 * timeout
        try:
            return primary(request, timeout=timeout)
        except OSError as exc:
            if not (_transient(exc) and _windows_policy_compatible() and _safe_request(request)):
                raise
            remaining = deadline - time.monotonic()
            if remaining < 1:
                raise
            try:
                return _native_get(request, min(timeout, remaining))
            except OSError as native_error:
                # If the connection closed quickly on both stacks, make one fresh connection
                # to the SAME signed metadata or asset. Never retry an HTTP or trust decision.
                remaining = deadline - time.monotonic()
                if not _transient(native_error) or remaining < 1:
                    raise
                return primary(request, timeout=min(timeout, remaining))
    return open_request


class _WinHTTP:
    def __init__(self):
        from ctypes import wintypes as wt
        h, d, w, v, b = wt.HANDLE, wt.DWORD, wt.LPCWSTR, ctypes.c_void_p, wt.BOOL
        self.dll = ctypes.WinDLL("winhttp", use_last_error=True, winmode=0x800) # system32 only
        def bind(name, result, *params):
            f = getattr(self.dll, "WinHttp" + name)
            f.restype, f.argtypes = result, params
            return f
        self.open = bind("Open", h, w, d, w, w, d)
        self.timeouts = bind("SetTimeouts", b, h, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
        self.connect = bind("Connect", h, h, w, wt.WORD, d)
        self.request = bind("OpenRequest", h, h, w, w, w, w, v, d)
        self.option = bind("SetOption", b, h, d, v, d)
        self.send = bind("SendRequest", b, h, w, d, v, d, d, ctypes.c_size_t)
        self.receive = bind("ReceiveResponse", b, h, v)
        self.query = bind("QueryHeaders", b, h, d, w, v, ctypes.POINTER(d), v)
        self.read = bind("ReadData", b, h, v, d, ctypes.POINTER(d))
        self.close = bind("CloseHandle", b, h)


def _fail():
    code = ctypes.get_last_error()
    if code == 12002:
        raise TimeoutError("Windows HTTPS timeout")
    if code in {12037, 12038, 12045, 12057, 12170}:
        raise URLError(ssl.SSLCertVerificationError("Windows certificate validation failed"))
    if code == 12175:
        raise URLError(ssl.SSLError("Windows TLS validation/handshake failed"))
    if code in {12029, 12030, 12031}:
        raise ConnectionError(code, "Windows HTTPS connection could not be established or was closed")
    raise OSError(code, "Windows HTTPS connection failed")


def _ok(result):
    if not result:
        _fail()
    return result


def _header(api, handle, key):
    size = ctypes.c_uint32()
    if not api.query(handle, key, None, None, ctypes.byref(size), None):
        err = ctypes.get_last_error()
        if err == 12150:  # ERROR_WINHTTP_HEADER_NOT_FOUND
            return None
        if err != 122:
            _fail()
    if size.value > 16 * 1024:
        raise OSError("Unexpectedly long HTTP header")
    buf = ctypes.create_unicode_buffer(size.value // 2 + 1)
    _ok(api.query(handle, key, None, buf, ctypes.byref(size), None))
    return buf.value


class _Response:
    def __init__(self, url, api, handles, headers, deadline):
        self.url, self.api, self.handles, self.headers, self.deadline = url, api, handles, headers, deadline

    def geturl(self):
        return self.url

    def read(self, size):
        if not 0 <= size <= 1024 * 1024:
            raise ValueError("Updater reads must be bounded")
        result = bytearray()
        while len(result) < size:
            if time.monotonic() >= self.deadline:
                raise TimeoutError("Windows HTTPS response timed out")
            n = min(size - len(result), 64 * 1024)
            block = ctypes.create_string_buffer(n)
            got = ctypes.c_uint32()
            _ok(self.api.read(self.handles[-1], block, n, ctypes.byref(got)))
            if not got.value:
                break
            result.extend(block.raw[:got.value])
        return bytes(result)

    def close(self):
        while self.handles:
            self.api.close(self.handles.pop())

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _native_get(request, timeout):
    """Perform a single GET using automatic Windows system proxy policy and OS TLS defaults."""
    if not _safe_request(request):
        raise ValueError("Not a public updater GET")
    api = _WinHTTP()
    url, handles = request.full_url, []
    p = urlsplit(url)
    try:
        def add(h):
            handles.append(_ok(h))
            return h
        session = add(api.open("CCC-Update-Check", 4, None, None, 0)) # AUTOMATIC_PROXY
        ms = max(1, min(20_000, int(timeout * 1000)))
        _ok(api.timeouts(session, ms, ms, ms, ms))
        conn = add(api.connect(session, p.hostname, 443, 0))
        handle = add(api.request(conn, "GET", (p.path or "/") + ("?" + p.query if p.query else ""),
                                 None, None, None, 0x00800000)) # SECURE
        disabled = ctypes.c_uint32(1 | 2 | 4) # cookies, redirects, auto authentication
        _ok(api.option(handle, 63, ctypes.byref(disabled), ctypes.sizeof(disabled)))
        headers = "".join(f"{k}: {v}\r\n" for k, v in request.header_items() if k.lower() != "user-agent")
        _ok(api.send(handle, headers or None, len(headers), None, 0, 0, 0))
        _ok(api.receive(handle, None))
        status = int(_header(api, handle, 19))
        info = Message()
        for k, index in (("Location", 33), ("Content-Length", 5)):
            val = _header(api, handle, index)
            if val is not None:
                info[k] = val
        if not 200 <= status < 300:
            raise HTTPError(url, status, "Windows HTTP response", info, io.BytesIO())
        # Existing download verifier independently enforces the 5-minute limit and signed size.
        response = _Response(url, api, handles, info, time.monotonic() + (
            300 if request.get_header("Accept") == "application/octet-stream" else timeout))
        handles = []
        return response
    finally:
        while handles:
            api.close(handles.pop())
