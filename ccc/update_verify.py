"""Authenticate publisher-signed, official CCC release metadata and package bytes."""
import base64
import binascii
import ctypes
import hashlib
from http.client import HTTPException
import os
from pathlib import Path
import re
import struct
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener

from . import __version__, release_update


# RSA-3072 public modulus, lowercase hex, exponent 65537. Install is fail-closed
# until the publisher pins a production public key here. Never source keys
# from the manifest, the repository API, user config, or the package itself.
TRUSTED_PUBLIC_KEYS = ("b7da1c3cb75ff278f552a872898e4e022715ba3c4d7d25314b0696bd6b5db9f6a00d8177676774f854463625587de8b06f6b8e83138c7ce9e61a803b1edd4e93cabbca5a96ff81d049becbb88655e8697643f29672c5611e340a445960ff43bbffd044ac5917f092ee62efcf95d9b664e0b56fc999d083b1d1f3a49e10715c4ce86313f818d8f747acc309193361bf10e99718ee3b8d7ed4dc26c103f87ce6bfb8dab71557aeccba3009be392da6ae138316a905e27ff572da3be125423bb7afaaa96f6f0d8011427e6ba96283020e22011511655d35b160eeca1d3ca7729ef0c2ddf51170db90b29dfecc8aa9fca2889d952b9952a0d13f0d30ccdb8fd4b75ed13f1e1686df39425a0105f5db14a878b936ab19b170c64a41b470f7f0c1887dea5b60227cb4b87720df582cb0706a503f7c15785ae3788bab4b7a0f8cfa08802c01a4ebc41bc3123ed236d3dbf52b1b68e1b400afef60d4385c1a6ee5dbe40b91498e6e088d279355cd553c68983a4532d2bf919f550acf75b71cf64b0f2251",)
SIGNATURE_URL = release_update.MANIFEST_URL + ".sig"
_RSA_BYTES = 384
_MAX_SIZE = 512 * 1024 * 1024
_CHUNK = 128 * 1024
_TIMEOUT = 20
_TOTAL_DOWNLOAD_SECONDS = 300
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
_NETWORK = (OSError, HTTPException)


class UpdateVerificationError(RuntimeError):
    """No installable publisher-verified release was obtained."""


def _verify_cng(data, signature, modulus):
    """Use Windows BCrypt's built-in RSA/SHA-256 signature verification."""
    if os.name != "nt" or not re.fullmatch(r"[89a-f][0-9a-f]{767}", modulus, flags=re.ASCII):
        raise UpdateVerificationError("当前环境无法使用内置的更新签名公钥")
    pub_handle = ctypes.c_void_p()
    alg = ctypes.c_void_p()

    class PaddingInfo(ctypes.Structure):
        _fields_ = [("pszAlgId", ctypes.c_wchar_p)]

    # BCRYPT_RSAPUBLIC_BLOB: BCRYPT_RSAKEY_BLOB header, big-endian e and n.
    pub_key = struct.pack("<6I", 0x31415352, 3072, 3, _RSA_BYTES, 0, 0)
    pub_key += b"\x01\x00\x01" + bytes.fromhex(modulus)
    try:
        dll = ctypes.WinDLL("bcrypt.dll", winmode=0x00000800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    except OSError as exc:
        raise UpdateVerificationError("无法加载 Windows 签名验证组件") from exc
    def method(name, *types):
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = types, ctypes.c_long
        return fn

    p, pp, w, u, blob = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_wchar_p,
                         ctypes.c_ulong, ctypes.c_char_p)
    open_provider = method("BCryptOpenAlgorithmProvider", pp, w, w, u)
    close_provider = method("BCryptCloseAlgorithmProvider", p, u)
    import_key = method("BCryptImportKeyPair", p, p, w, pp, blob, u, u)
    destroy_key = method("BCryptDestroyKey", p)
    verify = method("BCryptVerifySignature", p, ctypes.POINTER(PaddingInfo), blob, u, blob, u, u)
    if open_provider(ctypes.byref(alg), "RSA", None, 0) != 0:
        raise UpdateVerificationError("Windows 无法初始化 RSA 签名验证")
    try:
        if import_key(alg, None, "RSAPUBLICBLOB", ctypes.byref(pub_handle), pub_key, len(pub_key), 0) != 0:
            raise UpdateVerificationError("Windows 无法读取内置更新签名公钥")
        try:
            digest = hashlib.sha256(data).digest()
            return verify(pub_handle, ctypes.byref(PaddingInfo("SHA256")), digest, len(digest),
                          signature, len(signature), 2) == 0  # BCRYPT_PAD_PKCS1
        finally:
            destroy_key(pub_handle)
    finally:
        close_provider(alg, 0)


def _status_error(exc, message):
    if isinstance(exc, HTTPError):
        exc.close()
        return UpdateVerificationError(f"{message}（HTTP {exc.code}）")
    return UpdateVerificationError(message)


def _verify_manifest(release, opener):
    if not isinstance(release, release_update.Release) or not release.manifest:
        raise UpdateVerificationError("当前更新只查到了网页发行信息，未取得可验证的更新清单")
    try:
        parsed = release_update.parse_manifest_bytes(release.manifest, __version__)
    except release_update.UpdateUnavailable as exc:
        raise UpdateVerificationError("更新清单无效，请重新检查更新") from exc
    if parsed.state != "newer" or parsed != release:
        raise UpdateVerificationError("更新清单不匹配，或目标不是比当前版本更新的正式版")
    if parsed.asset_size > _MAX_SIZE:
        raise UpdateVerificationError("更新包大小超过上限")
    if not TRUSTED_PUBLIC_KEYS:
        raise UpdateVerificationError("此版本没有配置发行签名公钥，请从官方发行页手动更新")
    req = release_update._request(SIGNATURE_URL, "text/plain")
    req.add_header("Cache-Control", "no-cache")
    try:
        with opener(req, timeout=_TIMEOUT) as resp:
            encoded = release_update._body(resp, SIGNATURE_URL, 520).rstrip(b"\r\n")
        signature = base64.b64decode(encoded, validate=True)
    except _NETWORK as exc:
        raise _status_error(exc, "无法读取发行签名，不会下载或安装更新包") from exc
    except (binascii.Error, release_update.UpdateUnavailable) as exc:
        raise UpdateVerificationError("发行签名格式无效，不会下载或安装更新包") from exc
    if len(signature) != _RSA_BYTES or base64.b64encode(signature) != encoded:
        raise UpdateVerificationError("发行签名格式无效，不会下载或安装更新包")
    # Use the untouched bytes; no JSON canonicalization, field omissions or unsigned substitutions.
    if not any(_verify_cng(release.manifest, signature, key) for key in TRUSTED_PUBLIC_KEYS):
        raise UpdateVerificationError("无法验证发行者签名，不会下载或安装更新包")
    return parsed


def _official_asset_location(url):
    if (not isinstance(url, str) or len(url) > 4096 or any(ord(c) <= 0x20 or ord(c) >= 0x7f for c in url)
            or "\\" in url or "#" in url):
        return False
    try:
        p = urlsplit(url)
    except ValueError:
        return False
    return (p.scheme == "https" and p.netloc in _ASSET_HOSTS and p.path.startswith("/")
            and p.path != "/" and p.query != "")


def _open_package(opener, update):
    source = f"{release_update.RELEASES}/download/{update.tag}/{update.asset_name}"
    try:
        response = opener(release_update._request(source, "application/octet-stream"), timeout=_TIMEOUT)
        url = source
    except HTTPError as exc:
        if exc.code not in _REDIRECT_CODES:
            raise
        try:
            url = exc.headers.get("Location") if exc.headers else None
        finally:
            exc.close()
        if not _official_asset_location(url):
            raise UpdateVerificationError("安装包跳转到非 GitHub 官方下载地址")
        # At most one explicit, narrowly checked redirect. No alternate domains.
        response = opener(release_update._request(url, "application/octet-stream"), timeout=_TIMEOUT)
    if response.geturl() != url:
        response.close()
        raise UpdateVerificationError("安装包实际下载地址不匹配")
    return response


def download_verified_release(release, directory, *, opener=None, progress=None):
    """Return an authenticated local ZIP in a unique staging folder or fail without installing."""
    if opener is None:
        opener = release_update.with_windows_fallback(build_opener(release_update._NoRedirect()).open)
    signed = _verify_manifest(release, opener)
    folder = None
    part = None
    finished = False
    try:
        folder = Path(tempfile.mkdtemp(dir=directory, prefix="ccc-update-"))
        target = folder / signed.asset_name
        part = folder / "download.partial"
        deadline = time.monotonic() + _TOTAL_DOWNLOAD_SECONDS
        received = 0
        digest = hashlib.sha256()
        with _open_package(opener, signed) as response, part.open("xb") as output:
            stated = response.headers.get("Content-Length")
            if stated is not None and stated != str(signed.asset_size):
                raise UpdateVerificationError("安装包大小与签名清单不一致")
            while received <= signed.asset_size:
                if time.monotonic() >= deadline:
                    raise UpdateVerificationError("安装包下载超时，请重试")
                data = response.read(min(_CHUNK, signed.asset_size + 1 - received))
                if not data:
                    break
                received += len(data)
                if received > signed.asset_size:
                    raise UpdateVerificationError("安装包大小与签名清单不一致")
                output.write(data)
                digest.update(data)
                if progress is not None:
                    progress(received, signed.asset_size)
        if received != signed.asset_size or digest.hexdigest() != signed.sha256:
            raise UpdateVerificationError("安装包完整性校验失败，不会安装")
        part.replace(target)
        finished = True
        return target
    except _NETWORK as exc:
        raise _status_error(exc, "无法下载或保存已签名的安装包，请重试") from exc
    finally:
        if not finished and folder is not None:
            if part is not None:
                part.unlink(missing_ok=True)
            folder.rmdir()
