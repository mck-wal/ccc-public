import io
import json
import ssl
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from ccc import release_update as u


TAG = "v0.52.24"
ZIP = "CCC-0.52.24-Windows-x64.zip"
DIGEST = "ab" * 32
LINK = f"{u._WEB_PATH}/download/{TAG}/{ZIP}"
URL = f"{u.RELEASES}/expanded_assets/{TAG}"
MARK = f'<a href="{LINK}">x</a><clipboard-copy aria-label="Copy to clipboard digest for {ZIP}" value="sha256:{DIGEST}">'


def error(url, code, headers):
    return HTTPError(url, code, "error", headers, io.BytesIO())


def missing_manifest():
    return error(u.MANIFEST_URL, 404, {})


def latest(target=None):
    return error(u._LATEST_WEB, 302, {"Location": target or f"{u.RELEASES}/tag/{TAG}"})


def assets(html=MARK, url=URL):
    body = io.BytesIO(html.encode())
    body.geturl = lambda: url
    return body


def manifest(raw, url=u.MANIFEST_URL):
    body = io.BytesIO(raw)
    body.geturl = lambda: url
    return body


class ReleaseFallbackTests(unittest.TestCase):
    def test_missing_manifest_uses_official_latest_and_exact_live_attachment(self):
        op = Mock(side_effect=[missing_manifest(), latest(f"{u._WEB_PATH}/tag/{TAG}"), assets()])
        r = u.check_release("0.52.2", opener=op)
        self.assertEqual((r.version, r.state, r.tag, r.asset_name, r.sha256, r.asset_size),
                         ("0.52.24", "newer", TAG, ZIP, DIGEST, 0))
        reqs = [c.args[0] for c in op.call_args_list]
        self.assertEqual([r.full_url for r in reqs], [u.MANIFEST_URL, u._LATEST_WEB, URL])
        self.assertTrue(all(r.get_method() == "GET" and r.data is None for r in reqs))
        self.assertEqual({n.lower() for n, _ in reqs[0].header_items()}, {"accept", "user-agent", "cache-control"})
        self.assertTrue(all({n.lower() for n, _ in r.header_items()} == {"accept", "user-agent"} for r in reqs[1:]))

    def test_not_trusting_cross_repo_redirects_preview_or_unrelated_asset(self):
        for t in ("https://example.org/releases/tag/v9.0.0",
                  u.RELEASES + "/tag/v1.2.3-rc1", u.RELEASES + "/tag/v1.2.3?q=x",
                  u.RELEASES + "/tag/../../example"):
            op = Mock(side_effect=[missing_manifest(), latest(t)])
            with self.subTest(t=t), self.assertRaises(u.UpdateUnavailable):
                u.check_release("1.1.1", opener=op)
            self.assertEqual(op.call_count, 2)
        for html, url in ((f'<a href="{LINK}.sha256">x</a>', URL),
                          ('<a href="https://example.org/file.zip">x</a>', URL),
                          (MARK, "https://example.org/redirect")):
            with self.subTest(url=url, html=html), self.assertRaises(u.UpdateUnavailable):
                u.check_release("1.1.1", opener=Mock(side_effect=[missing_manifest(), latest(), assets(html, url)]))

    def test_missing_or_ambiguous_digest_allows_metadata_check_not_install_digest(self):
        for html in (MARK.replace(f"digest for {ZIP}", f"digest for {ZIP}.sha256"),
                     MARK + MARK.replace(DIGEST, "cd"*32)):
            r = u.check_release("0.52.24", opener=Mock(side_effect=[missing_manifest(), latest(), assets(html)]))
            self.assertEqual((r.state, r.sha256), ("current", ""))

    def test_malformed_or_redirected_manifest_falls_back_without_trusting_its_url(self):
        valid = json.dumps({"schema": 1, "channel": "stable", "platform": "windows-x64", "tag": TAG,
                            "asset_name": ZIP, "asset_size": 4800, "sha256": DIGEST, "notes": ""})
        duplicate = ('{"schema":2,' + valid[1:]).encode()
        for bad in (manifest(b"{}"), manifest(b"not json"),
                    manifest(duplicate), manifest(b"[" * 2048),
                    manifest(b"x" * (u._MANIFEST_LIMIT + 1)), manifest(b"\xff"),
                    manifest(b"{}", "https://example.org/redirect"),
                    error(u.MANIFEST_URL, 302, {"Location": "https://example.org/redirect"})):
            op = Mock(side_effect=[bad, latest(), assets()])
            self.assertEqual(u.check_release("0.52.24", opener=op).state, "current")
            self.assertEqual([c.args[0].full_url for c in op.call_args_list], [u.MANIFEST_URL, u._LATEST_WEB, URL])

    def test_native_path_builds_no_redirect_opener(self):
        op = Mock(side_effect=[missing_manifest(), latest(), assets()])
        with patch.object(u, "build_opener", return_value=Mock(open=op)) as build:
            self.assertEqual(u.check_release("0.52.24").state, "current")
            handler = build.call_args.args[0]
            self.assertIsInstance(handler, u._NoRedirect)
            self.assertIsNone(handler.redirect_request(None, None, 302, "", {}, "https://example.org/elsewhere"))

    def test_independent_tls_disconnect_once_but_never_retry_invalid_certificate(self):
        op = Mock(side_effect=[missing_manifest(), URLError(ssl.SSLEOFError()), latest(), assets()])
        self.assertEqual(u.check_release("0.52.24", opener=op).state, "current")
        op = Mock(side_effect=[missing_manifest(), URLError(ssl.SSLCertVerificationError())])
        with self.assertRaisesRegex(u.UpdateUnavailable, "404.*证书校验失败"):
            u.check_release("0.52.24", opener=op)
        self.assertEqual(op.call_count, 2)

    def test_if_both_channels_fail_report_both_in_plain_language(self):
        with self.assertRaisesRegex(u.UpdateUnavailable, "暂未发布.*官方发行页：连接超时"):
            u.check_release("0.52.9", opener=Mock(side_effect=[missing_manifest(), TimeoutError()]))
