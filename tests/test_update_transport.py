"""Fallback transport contract tests; no network, browser, install, or account access."""
import os
import ssl
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import Mock, patch

from ccc import release_update as u, update_transport as t, update_verify as v


class WindowsTransportTests(unittest.TestCase):
    def setUp(self):
        self.req = u._request(u.MANIFEST_URL, "application/json")

    def test_single_native_get_after_transient_opens_with_no_header_mutation(self):
        for err in (URLError(ssl.SSLEOFError()), TimeoutError(), ConnectionResetError()):
            primary, native = Mock(side_effect=err), Mock(return_value=object())
            with self.subTest(err=type(err).__name__), patch.object(t, "_windows_policy_compatible", return_value=True), patch.object(t, "_native_get", native):
                self.assertIs(t.with_windows_fallback(primary)(self.req, timeout=6), native.return_value)
                primary.assert_called_once_with(self.req, timeout=6)
                native.assert_called_once_with(self.req, 6)

    def test_no_fallback_on_denied_certificate_auth_or_quota(self):
        for err in (URLError(ssl.SSLCertVerificationError("invalid cert")), HTTPError(self.req.full_url, 403, "", {}, None),
                    HTTPError(self.req.full_url, 429, "", {}, None), URLError(ssl.SSLError("unknown failure"))):
            with self.subTest(err=repr(err)), patch.object(t, "_native_get") as native, self.assertRaises(OSError):
                try:
                    t.with_windows_fallback(Mock(side_effect=err))(self.req, timeout=5)
                finally:
                    native.assert_not_called()
                    if isinstance(err, HTTPError):
                        err.close()

    def test_no_fallback_after_success_or_explicit_policy(self):
        with patch.object(t, "_native_get") as native:
            r = t.with_windows_fallback(lambda req, timeout: 42)(self.req, timeout=1)
            self.assertEqual(r, 42)
            with patch.object(t, "_windows_policy_compatible", return_value=False), self.assertRaises(TimeoutError):
                t.with_windows_fallback(Mock(side_effect=TimeoutError()))(self.req, timeout=1)
            native.assert_not_called()

    def test_native_refuses_other_domains_methods_and_sensitive_headers(self):
        for uri in ("http://github.com/path", "https://github.com.attacker.test/path",
                    "https://a@github.com/x", "https://github.com:8443/x", "https://github.com/x#fragment"):
            self.assertFalse(t._safe_request(u._request(uri, "text/plain")))
        self.req.add_header("Cookie", "dummy")
        self.assertFalse(t._safe_request(self.req))
        self.req = u._request(u.MANIFEST_URL, "application/json")
        self.req.data = b""
        self.assertFalse(t._safe_request(self.req))

    def test_policy_preserves_custom_proxy_ca(self):
        with patch.object(t.os, "name", "nt"), patch.dict(os.environ, {}, clear=True):
            self.assertTrue(t._windows_policy_compatible())
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR"):
                with patch.dict(os.environ, {key: "configured"}):
                    self.assertFalse(t._windows_policy_compatible())

    def test_third_transient_attempt_fails_without_looping(self):
        primary = Mock(side_effect=TimeoutError())
        with patch.object(t, "_windows_policy_compatible", return_value=True), patch.object(t, "_native_get", side_effect=TimeoutError()) as native:
            with self.assertRaises(TimeoutError):
                t.with_windows_fallback(primary)(self.req, timeout=2)
            native.assert_called_once()
            self.assertEqual(primary.call_count, 2)

    def test_no_third_attempt_after_native_trust_failure_or_budget_exhausted(self):
        for err, times in [(ssl.SSLCertVerificationError(), [0, 1, 2]), (TimeoutError(), [0, 1, 6])]:
            primary = Mock(side_effect=TimeoutError())
            with patch.object(t, "_windows_policy_compatible", return_value=True), patch.object(t.time, "monotonic", side_effect=times), patch.object(t, "_native_get", side_effect=err):
                with self.assertRaises(OSError):
                    t.with_windows_fallback(primary)(self.req, timeout=3)
                primary.assert_called_once()

    def test_verifier_uses_same_transport_before_signature_checks(self):
        with patch.object(v.release_update, "with_windows_fallback", return_value=object()) as make, patch.object(v, "_verify_manifest", side_effect=v.UpdateVerificationError("stop")) as verify:
            with self.assertRaises(v.UpdateVerificationError):
                v.download_verified_release(None, ".")
            make.assert_called_once()
            verify.assert_called_once_with(None, make.return_value)

    def test_native_contract_disables_redirect_cookies_auth_and_releases_all_handles(self):
        api = Mock()
        api.open.return_value, api.connect.return_value, api.request.return_value = 11, 22, 33
        options = []
        api.option.side_effect = lambda handle, key, arg, size: options.append((handle, key, arg._obj.value)) or 1
        with patch.object(t, "_WinHTTP", return_value=api), patch.object(t, "_header", side_effect=["302", "https://elsewhere.invalid", None]):
            with self.assertRaises(HTTPError) as err:
                t._native_get(self.req, 6)
            self.assertEqual((err.exception.code, err.exception.headers["Location"]), (302, "https://elsewhere.invalid"))
            err.exception.close()
        self.assertEqual(options, [(33, 63, 7)])
        self.assertEqual(api.open.call_args.args[1], 4)
        self.assertEqual(api.request.call_args.args[-1], 0x00800000)
        self.assertEqual([call.args[0] for call in api.close.call_args_list], [33, 22, 11])
        self.assertEqual(api.send.call_count, 1)
