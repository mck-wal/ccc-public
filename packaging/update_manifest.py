"""Build the public version pointer from an already verified GitHub release."""
import json
import re

_TAG = re.compile(r"v(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})\Z", re.ASCII)
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})\Z", re.ASCII)
ROOT = "https://github.com/mck-wal/ccc-public/releases"
POINTER = "update/stable-win-x64.json"


def build_pointer(release, tag, size, sha256, notes):
    """Use actual uploaded-asset metadata; this pointer is not an install signature."""
    m = _TAG.fullmatch(tag)
    if not m or release.get("tag_name") != tag or release.get("html_url") != f"{ROOT}/tag/{tag}":
        raise ValueError("Wrong official release")
    if release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError("Not a published stable release")
    name = f"CCC-{tag[1:]}-Windows-x64.zip"
    matches = [a for a in release["assets"] if a.get("name") == name]
    if len(matches) != 1:
        raise ValueError("Expected one portable asset")
    a = matches[0]
    digest = _DIGEST.fullmatch(a.get("digest") or "")
    if (a.get("state") != "uploaded" or a.get("browser_download_url") != f"{ROOT}/download/{tag}/{name}"
            or type(a.get("size")) is not int or not 0 < size == a["size"]
            or not digest or digest.group(1) != sha256):
        raise ValueError("Portable asset differs from verified local artifact")
    data = dict(schema=1, channel="stable", platform="windows-x64", tag=tag, asset_name=name,
                asset_size=size, sha256=sha256, notes=notes.strip()[:2000])
    raw = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if len(raw) > 8192:
        raise ValueError("Pointer exceeds size limit")
    return raw
