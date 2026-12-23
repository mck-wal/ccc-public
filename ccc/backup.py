"""Consistent, read-only SQLite snapshots."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path


def before_upgrade(source):
    """Back up a populated CCC database before introducing new scheduling tables."""
    if str(source)==":memory:":
        return None
    path=Path(source).resolve()
    if not path.is_file() or path.stat().st_size==0:
        return None
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("pragma trusted_schema=off")
        tables={row[0] for row in db.execute("select name from sqlite_master where type='table'")}
        if not tables:
            return None
        if not {"jobs","cfg"}<=tables:
            raise sqlite3.DatabaseError("Unrecognized CCC database")
        columns={r[1] for r in db.execute("pragma table_info(jobs)")}
        previous_schema=({"network","priority","folder"}<=columns and
                {"step_review","series_caps","deadlines","pending_receipts","job_timeline","openings","wrap_receipts"}<=tables)
        opening_schema={r[1] for r in db.execute("pragma table_info(openings)")}
        resume_schema={"submission","permission_fingerprint"}<=columns
        required_opening={"reset","model","total","state","input","cached","output","reasoning","effort",
            "five_before","five_after","week_before","week_after","five_reset_before","five_reset_after",
            "week_reset_before","week_reset_after","confirmed_at","confirmation","turn_status",
            "thread_id","turn_id","after_at"}
        modern=previous_schema and resume_schema and required_opening<=opening_schema
        if (modern and "workspaces" in tables and all(
                {"account","pool","plan"}<={r[1] for r in db.execute(f"pragma table_info({table})")}
                for table in ("samples","openings","restores"))):
            return None
        backup_tag=("v05234-workspaces" if modern else
                    "v049-opening" if previous_schema and resume_schema else
                    "v048-resume" if previous_schema else "v040")
        if not any(db.execute("select 1 from "+name+" limit 1").fetchone()
                   for name in ("jobs","cfg","usage","events","samples","openings","restores") if name in tables):
            return None
    for number in range(1,101):
        suffix="" if number==1 else f"-{number}"
        target=path.with_name(path.name+".before-"+backup_tag+suffix+".sqlite3")
        try:
            return snapshot(path,target)
        except FileExistsError:
            continue
    raise FileExistsError("No free CCC backup filename")


def snapshot(source, destination):
    """Back up an existing database to a new path and verify the result."""
    source_uri = Path(source).resolve(strict=True).as_uri() + "?mode=ro"
    target = Path(destination)
    created = False
    try:
        with closing(sqlite3.connect(source_uri, uri=True)) as src:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created = True
            os.close(fd)
            target_uri = target.absolute().as_uri() + "?mode=rw"
            with closing(sqlite3.connect(target_uri, uri=True)) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise sqlite3.DatabaseError("Backup failed quick_check")
                if dst.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                    ("jobs",),
                ).fetchone() is None:
                    raise sqlite3.DatabaseError("Backup is missing the jobs table")
    except BaseException:
        if created:
            target.unlink(missing_ok=True)
        raise
    return target
