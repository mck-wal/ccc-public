"""Local one-click update coordination; never authorizes a Codex request."""
import time
import tempfile
from pathlib import Path

from . import __version__, release_update, update_install, update_verify

QUIET_SECONDS = 180
WAIT_SECONDS = 20 * 60


def _update_blocker(engine, db, now):
    """Call while holding the same lock used to admit a Codex request."""
    if (getattr(engine, "_job_workers", None) or getattr(engine, "_submitting", None)
            or getattr(engine, "_opening_thread", None) is not None or engine.pulse_in_flight):
        return "还有任务正在执行"
    if (db.db.execute("select 1 from pending_receipts limit 1").fetchone()
            or db.db.execute("select 1 from jobs where state in ('running','sending') or "
                             "(submission='unknown' and state in ('wait','pause','check')) limit 1").fetchone()
            or db.pending_opening_snapshot(now)):
        return "还有任务回执待核对"
    if db.get("paused"):
        resume_at = db.get("pause_until")
        if resume_at and resume_at <= now + QUIET_SECONDS:
            return "暂停即将结束"
        return ""
    for job in db.jobs(display=True):
        if job["state"] != "wait":
            continue
        flag = "recovery" if job["kind"] == "resume" and not job.get("followup_due") else "queue"
        if db.get(flag):
            due = job.get("due") or 0
            if job.get("quota_due") or job.get("reset_anchor") or due <= now + QUIET_SECONDS:
                return "有已到期、等额度或即将启动的任务"
    if db.get("timer") or (db.get("wrap_enabled") and db.get("account")):
        q = db.get("quota") or {}
        reset = q.get("five_reset") or 0
        if (q.get("state") not in ("active", "blocked") or not db.get("last_probe")
                or not 0 <= now - db.get("last_probe") <= 180 or reset <= now + QUIET_SECONDS):
            return "五小时窗口即将刷新或状态尚未核实"
    return ""


class Controller:
    def __init__(self, install_root, root, engine, db, close_for_update):
        self.install_root = Path(install_root)
        self.root, self.engine, self.db = root, engine, db
        self.close_for_update = close_for_update

    def eligible(self, release):
        return bool(release.state == "newer" and getattr(release, "manifest", b"")
                    and update_verify.TRUSTED_PUBLIC_KEYS)

    def prepare(self, release, progress):
        if not self.eligible(release):
            raise release_update.UpdateUnavailable("没有可安装的签名版本，请打开官方发行页。")
        with tempfile.TemporaryDirectory(prefix="ccc-download-") as folder:
            try:
                archive = update_verify.download_verified_release(release, Path(folder), progress=progress)
            except update_verify.UpdateVerificationError as exc:
                raise release_update.UpdateUnavailable(str(exc)) from exc
            return update_install.prepare_update(
                self.install_root, archive, current_version=__version__, version=release.version,
                sha256=release.sha256, asset_size=release.asset_size)

    def apply(self, plan, notify):
        deadline = time.monotonic() + WAIT_SECONDS
        def attempt():
            try:
                with self.db.lock:
                    why = _update_blocker(self.engine, self.db, self.engine.now())
                    if not why:
                        helper = update_install.start_installer(plan)
                        if self.engine.request_shutdown():
                            self.close_for_update(plan, helper)
                            return
                        update_install.cancel_install(plan)
                        notify("任务刚刚开始，未安装更新。请稍后再试。", True)
                        return
                if time.monotonic() < deadline:
                    notify("已验证，等待任务空闲 · " + why, False)
                    self.root.after(3000, attempt)
                else:
                    update_install.cancel_install(plan)
                    notify("任务尚未空闲，未安装更新。请稍后再试。", True)
            except (OSError, ValueError, RuntimeError):
                try:
                    update_install.cancel_install(plan)
                except (OSError, ValueError, RuntimeError):
                    pass
                notify("没能开始安装，旧版仍在运行。请重试或使用官方发行页。", True)
        attempt()
