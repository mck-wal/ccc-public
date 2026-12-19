"""Compare local Windows workspace spellings without resolving external paths."""
import ntpath
import os
import re

_DRIVE=re.compile(r"^[A-Za-z]:\\")
_DEVICE=re.compile(r"(?i)^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$")


def key(value):
    try:
        value=os.fspath(value)
    except TypeError:
        return None
    if not isinstance(value,str) or not value.strip() or "\x00" in value:
        return None
    if value.startswith("\\\\?\\"):
        value=value[4:]
        if "/" in value or not _DRIVE.match(value):
            return None
    value=value.replace("/","\\")
    if value.startswith(("\\\\?\\","\\\\.\\","\\??\\")):
        return None
    drive,rest=ntpath.splitdrive(value)
    if not drive or not rest.startswith("\\"):
        return None
    if not (_DRIVE.match(value) or drive.startswith("\\\\")):
        return None
    for part in rest.strip("\\").split("\\"):
        if (part.endswith((" ",".")) or ":" in part or _DEVICE.fullmatch(part)
                or any(c in part for c in '<>"|?*')):
            return None
    return ntpath.normcase(ntpath.normpath(value))


def same_path(left,right):
    a=key(left)
    return a is not None and a==key(right)
