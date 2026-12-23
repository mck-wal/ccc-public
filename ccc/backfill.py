"""On-demand, account-scoped local history. One conversation per engine tick."""
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Lock
from . import rollout_identity


def source(kind, model):
    if kind == "subagent":
        return "原生子代理"
    if kind == "agent_created_thread":
        return "Web 工作对话" if model.startswith("chatgpt-web/") else "代理创建的对话"
    return "普通对话"


def _thread_filename_matches(name, thread_id, suffix):
    return rollout_identity.matches(name,thread_id,suffix)


def _session_file(watch, raw, thread_id, archived):
    """Resolve indexed plain or compressed history inside its account archive root."""
    path = watch.session_file(raw, thread_id, archived=archived)
    if path is not None:
        return path
    if (not isinstance(thread_id, str) or thread_id in ("", ".", "..")
            or any(char in thread_id for char in ("/", "\\", "\0"))):
        return None
    try:
        text = os.fsdecode(os.fspath(raw))
        if os.name == "nt" and text.startswith("\\\\?\\"):
            tail = text[4:]
            if len(tail) < 3 or tail[1:3] != ":\\" or not tail[0].isalpha():
                return None
            text = tail
        indexed = Path(text)
        if _thread_filename_matches(indexed.name, thread_id, ".jsonl"):
            candidate = indexed.with_name(indexed.name + ".zst")
        elif _thread_filename_matches(indexed.name, thread_id, ".jsonl.zst"):
            candidate = indexed
        else:
            return None

        home = Path(watch.home).resolve(strict=True)
        root_name = "archived_sessions" if archived else "sessions"
        root = (home / root_name).resolve(strict=True)
        resolved = candidate.resolve(strict=True)
        if (root.parent != home or not resolved.is_file()
                or not resolved.is_relative_to(root)
                or not _thread_filename_matches(resolved.name, thread_id, ".jsonl.zst")
                or not rollout_identity.verified(watch,resolved,thread_id)):
            return None
        return resolved
    except (OSError, ValueError, TypeError, RuntimeError):
        return None


class Backfill:
    def __init__(self):
        self.lock = Lock()
        self.job = None
        self.message = ""

    def status(self):
        with self.lock:
            return self.job is not None, self.message

    def request(self, account, since):
        if not account or type(since) is not int or since < 0:
            return False
        with self.lock:
            if self.job is not None:
                return False
            self.job = dict(account=account, since=since, added=0, skipped=0, index=0)
            self.message = "等待后台核对当前账户…"
            return True

    def cancel(self):
        with self.lock:
            if self.job:
                self.message = f"已停止补录，已新增 {self.job['added']} 轮。"
                self.job = None

    @staticmethod
    def _rows(watch, owner, since, store):
        uri = (watch.home / "state_5.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            from .metric_scope import scope
            clause,params=scope(db,store,owner)
            return db.execute(f"""select id,thread_source,rollout_path,model,archived,creator_account_id from threads
                where {clause} and updated_at>=? and
                (thread_source is null or thread_source in ('user','agent_created_thread','subagent'))
                order by updated_at desc,id""", (*params, since)).fetchall()

    def step(self, store, watch, owner):
        with self.lock:
            job = self.job
        if not job:
            return False
        try:
            if not owner or job['account'] != store.get('account') or job.get('owner',owner) != owner:
                raise PermissionError
            if 'rows' not in job:
                job['owner'] = owner
                job['rows'] = self._rows(watch, owner, job['since'],store)
            rows = job['rows']
            i = job['index']
            batch = {}
            if i < len(rows):
                tid, kind, raw, model, archived, created_in = rows[i]
                path = _session_file(watch, raw, tid, archived == 1)
                try:
                    if path and isinstance(model, str) and model:
                        from .turn_usage import history
                        batch = history(path, job['since'], include_recorded=True)
                    else:
                        job['skipped'] += 1
                except OSError:
                    job['skipped'] += 1
                i += 1
            with store.lock, self.lock:
                if job is not self.job:
                    return self.job is not None
                if store.get('account') != job['account']:
                    raise PermissionError
                if batch:
                    def count():
                        return store.db.execute('select count(*) from usage').fetchone()[0]
                    before = count()
                    store.record_batch(tid, model, source(kind, model), batch, verified_owner=created_in)
                    job['added'] += count() - before
                job['index'] = i
                more = i < len(rows)
                label = "补录中" if more else "补录结束"
                self.message = (f"{label} · 已检查 {i}/{len(rows)} 个对话，"
                                f"新增 {job['added']} 轮，无法读取 {job['skipped']} 个对话。")
                if not more:
                    self.job = None
                return more
        except Exception as exc:
            with self.lock:
                if self.job is job:
                    self.job = None
                    reason = "账户未确认或已变化" if isinstance(exc, PermissionError) else type(exc).__name__
                    self.message = f"补录中止 · {reason}，已新增 {job['added']} 轮。"
            return False
