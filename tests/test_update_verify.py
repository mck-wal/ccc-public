from contextlib import contextmanager
from dataclasses import replace
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from ccc import release_update as r
from ccc import update_verify as v


PACKAGE = b"test package data"
ASSET_NAME = "CCC-88.0.2-Windows-x64.zip"
MANIFEST = json.dumps(dict(schema=1, channel="stable", platform="windows-x64", tag="v88.0.2",
                           asset_name=ASSET_NAME, asset_size=len(PACKAGE),
                           sha256=hashlib.sha256(PACKAGE).hexdigest(), notes="new")).encode()
SIG = base64.b64encode(b"f" * 384) + b"\n"
CDN = "https://release-assets.githubusercontent.com/storage/demo?signed=1"
ASSET_URL = f"{r.RELEASES}/download/v88.0.2/{ASSET_NAME}"


def response(body, url, headers=None):
    obj = io.BytesIO(body)
    obj.geturl = lambda: url
    obj.headers = headers or {}
    return obj


def http_error(url, status, headers=None):
    return HTTPError(url, status, "failure", headers or {}, io.BytesIO())


class VerifiedUpdateTests(unittest.TestCase):
    def manifest_release(self):
        return r.check_release("0.52.26", opener=Mock(return_value=response(MANIFEST, r.MANIFEST_URL)))

    @contextmanager
    def mock_verifier(self, valid=True):
        with patch.object(v, "TRUSTED_PUBLIC_KEYS", ("test public key",)), \
             patch.object(v, "_verify_cng", return_value=valid) as verify:
            yield verify

    def test_package_is_downloaded_only_after_signature_and_from_official_hosts(self):
        release = self.manifest_release()
        self.assertEqual(release.manifest, MANIFEST)
        self.assertNotIn("manifest=", repr(release))
        op = Mock(side_effect=[response(SIG, v.SIGNATURE_URL), http_error(ASSET_URL, 302, {"Location": CDN}),
                               response(PACKAGE, CDN, {"Content-Length": str(len(PACKAGE))})])
        progress = Mock()
        with self.mock_verifier() as verify, tempfile.TemporaryDirectory() as directory:
            final = v.download_verified_release(release, directory, opener=op, progress=progress)
            self.assertEqual((final.name, final.read_bytes()), (ASSET_NAME, PACKAGE))
            self.assertEqual(list(final.parent.iterdir()), [final])
            self.assertEqual(final.parent.parent, Path(directory))
        verify.assert_called_once_with(MANIFEST, b"f" * 384, "test public key")
        progress.assert_called_once_with(len(PACKAGE), len(PACKAGE))
        self.assertEqual([c.args[0].full_url for c in op.call_args_list], [v.SIGNATURE_URL, ASSET_URL, CDN])
        self.assertTrue(all(c.args[0].get_method() == "GET" and c.args[0].data is None for c in op.call_args_list))
        self.assertTrue(all(not c.args[0].has_header("Authorization") for c in op.call_args_list))

    def test_without_pinned_key_or_signed_manifest_no_network(self):
        release = self.manifest_release()
        with patch.object(v, "TRUSTED_PUBLIC_KEYS", ()), tempfile.TemporaryDirectory() as directory:
            op = Mock()
            for candidate in (release, replace(release, manifest=b""), replace(release, sha256="00" * 32),
                              replace(release, asset_name="evil.zip"), replace(release, state="current")):
                with self.subTest(candidate=candidate), self.assertRaises(v.UpdateVerificationError):
                    v.download_verified_release(candidate, directory, opener=op)
            op.assert_not_called()
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_bad_detached_signature_never_downloads(self):
        release = self.manifest_release()
        for result in (response(SIG, v.SIGNATURE_URL), response(b"invalid", v.SIGNATURE_URL),
                       response(SIG, "https://example.org"),
                       http_error(v.SIGNATURE_URL, 404), http_error(v.SIGNATURE_URL, 302, {"Location": CDN})):
            op = Mock(side_effect=[result])
            with self.subTest(result=result), self.mock_verifier(False), tempfile.TemporaryDirectory() as directory:
                with self.assertRaises(v.UpdateVerificationError):
                    v.download_verified_release(release, directory, opener=op)
                op.assert_called_once()
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_unsafe_redirect_or_mismatch_never_leaves_an_installable_zip(self):
        release = self.manifest_release()
        cases = [http_error(ASSET_URL, 302, {"Location": u}) for u in (
            "http://release-assets.githubusercontent.com/storage/a?q=1",
            "https://release-assets.githubusercontent.com.evil.test/storage/a?q=1",
            "https://release-assets.githubusercontent.com@evil.test/storage/a?q=1",
            "https://release-assets.githubusercontent.com:444/storage/a?q=1",
            CDN + "#hidden", "https://example.org")]
        cases += [response(body, ASSET_URL, headers) for body, headers in (
            (PACKAGE[:-1], {}), (PACKAGE + b"x", {}), (b"x" + PACKAGE[1:], {}),
            (PACKAGE, {"Content-Length": "1"}))]
        for bad in cases:
            with self.subTest(response=bad), self.mock_verifier(), tempfile.TemporaryDirectory() as directory:
                op = Mock(side_effect=[response(SIG, v.SIGNATURE_URL), bad])
                with self.assertRaises(v.UpdateVerificationError):
                    v.download_verified_release(release, directory, opener=op)
                self.assertEqual(op.call_count, 2)
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_cannot_download_same_or_old_version(self):
        release = self.manifest_release()
        for running in (release.version, "88.0.3"):
            with self.subTest(running=running), patch.object(v, "__version__", running), self.mock_verifier():
                op = Mock()
                with self.assertRaises(v.UpdateVerificationError):
                    v.download_verified_release(release, ".", opener=op)
                op.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows BCrypt interoperability test")
    def test_actual_win32_cng_accepts_dotnet_signature_and_rejects_altered_bytes(self):
        # .NET creates a throwaway in-memory test key only. No key store or user certificate is touched.
        ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = """
$ErrorActionPreference = 'Stop'
$rsa = New-Object System.Security.Cryptography.RSACng(3072)
try {
  $modulus = [BitConverter]::ToString($rsa.ExportParameters($false).Modulus).Replace('-', '').ToLowerInvariant()
  $contents = [Convert]::FromBase64String('%s')
  $sig = $rsa.SignData($contents, [System.Security.Cryptography.HashAlgorithmName]::SHA256,
    [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
  Write-Output $modulus
  Write-Output ([Convert]::ToBase64String($sig))
} finally { $rsa.Dispose() }
""" % base64.b64encode(MANIFEST).decode("ascii")
        result = subprocess.run([str(ps), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, text=True, check=True, timeout=30,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        modulus, encoded = result.stdout.strip().splitlines()
        signature = base64.b64decode(encoded)
        self.assertTrue(v._verify_cng(MANIFEST, signature, modulus))
        self.assertFalse(v._verify_cng(MANIFEST + b" ", signature, modulus))
        self.assertFalse(v._verify_cng(MANIFEST, bytes([signature[0] ^ 1]) + signature[1:], modulus))
