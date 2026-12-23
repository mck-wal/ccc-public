"""Validate newer dual-ID filenames against the native index and header."""
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

_UUID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
_DUAL = re.compile(rf"rollout-\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}-\d{{2}}-\d{{2}}(?:\.\d+)?Z?-({_UUID})_({_UUID})\.jsonl(?:\.zst)?", re.I)

def dual(name):
    return _DUAL.fullmatch(name)

def matches(name, tid, suffix):
    if not isinstance(tid, str) or not tid or not name.endswith(suffix):
        return False
    m = dual(name)
    if m:
        return m[1].lower() == tid.lower()
    stem = name[:-len(suffix)]
    return stem == tid or stem.endswith("-" + tid)

def verified(watch, path, tid):
    """Never select a new-style file using either UUID suffix alone."""
    m = dual(path.name)
    if not m:
        return True
    if m[1].lower() != tid.lower():
        return False
    try:
        if path.name.endswith(".zst"):
            from compression import zstd
            try:
                with zstd.ZstdFile(path,"rb") as stream:
                    line=stream.readline(512*1024+1)
            except zstd.ZstdError:
                return False
        else:
            with path.open("rb") as stream:
                line=stream.readline(512*1024+1)
        if len(line) > 512 * 1024:
            return False
        event = json.loads(line)
        if not isinstance(event, dict) or event.get("type") != "session_meta":
            return False
        meta = event.get("payload")
        if not isinstance(meta, dict) or meta.get("id") != tid:
            return False
        with closing(sqlite3.connect((watch.home / "state_5.sqlite").as_uri() + "?mode=ro", uri=True, timeout=.25)) as db:
            row = db.execute("select creator_account_id, creator_user_id, rollout_path from threads where id=?", (tid,)).fetchone()
        if not row or not all(isinstance(v, str) and v for v in row):
            return False
        if (meta.get("creator_account_id"), meta.get("creator_user_id")) != row[:2]:
            return False
        user = getattr(watch, "profile_user", "")
        if user:
            from .workspaces import user_key
            if user_key(row[1]) != user:
                return False
        raw = Path(row[2])
        if path.name.endswith(".zst") and not raw.name.endswith(".zst"):
            raw = raw.with_name(raw.name + ".zst")
        return os.path.samefile(raw, path)
    except (sqlite3.Error, OSError, ValueError, RuntimeError, EOFError, ImportError, RecursionError):
        return False
