"""Polling is read-only. Only a confirmed idle window or a claimed job can send."""
import time
import sqlite3
import threading
from contextlib import ExitStack, contextmanager
from pathlib import Path
from .catalog import model_route
from . import native_sections, owner_queue, desktop_presence, luna_presence
from .detect import Watch
from .workspaces import WorkspaceError, reconcile_login, verify_bound_user, restriction
from .quota import QuotaAccountChanged
from .store import DEFAULT, TRACKING_CONFLICT, TRACKING_NOTES
from .sessions import _turn_status
from .window_change import describe
from .retry_policy import decision
from .rpc import ActiveWriterError, Rpc, RpcError, TransportError
from .sessions import LoadInterrupted, ResumeQueueUnavailable

ACTIVE_WRITER_RETRY_DELAYS=(5,10,20,40,80)
ACTIVE_WRITER_RETRY_INTERVAL=180
MAX_RESUMES_IN_FLIGHT=3
# A submitted task may start its own 5h window before the quota endpoint
# reports it. This is a grace interval, NOT evidence the window has opened.
WORK_QUOTA_READBACK_GRACE=90


def _new_lane():
    return dict(opened=ExitStack(),client=None,check_at=0,missing_turn=None,
                missing_count=0,monitor_failures=0,reconnect_at=0,retry_turn=None)


def _admission(jobs):
    """Account-wide backpressure plus target-local at-most-once protection."""
    sending=set()
    active={"resume":0,"new":0}
    claimed=set()
    for j in jobs:
        kind=j["kind"]
        if j["state"]=="sending":
            sending.add(kind)
        pending=j.get("submission")=="unknown"
        if j["state"] in ("sending","running") or pending:
            if j["thread_id"]:
                claimed.add(j["thread_id"])
            # Preserve appointment behavior; ambiguous resumes may already be
            # generating. Do not turn multiple missing receipts into a burst.
            if kind=="resume" or not pending or j["state"] in ("sending","running"):
                active[kind]+=1
    blocked=set(sending)
    if active["resume"]>=MAX_RESUMES_IN_FLIGHT:
        blocked.add("resume")
    if active["new"]:
        blocked.add("new")
    return blocked,claimed

class _LaneField:
    """Route a connection or per-turn tracking value to the selected job lane."""
    def __set_name__(self, owner, name):
        self.name=name
    def __get__(self, obj, owner=None):
        return self if obj is None else obj._lanes[obj._lane].get(self.name)
    def __set__(self, obj, value):
        obj._lanes[obj._lane][self.name]=value


class DeadlineReached(Exception):
    """The timer elapsed before any turn request was made."""

class SubmissionPaused(Exception):
    """The operator disabled dispatch before the receipt reservation."""

class OpeningDeferred(Exception):
    """A verified before-send deferral, never an ambiguous write."""
    def __init__(self,message,phase="retry",delay=5):
        super().__init__(message)
        self.phase,self.delay=phase,delay

def probe_delay(attempt,exc):
    if attempt==1 and isinstance(exc,(RuntimeError,OSError)) and not isinstance(exc,PermissionError):
        return 5
    return min(600,15*2**min(max(1,attempt),6))

class UnverifiedQuota(RuntimeError):
    """Only fixed, user-facing descriptions are allowed here."""

class InterruptedRead(UnverifiedQuota):
    """Account/limit read was interrupted before a usable server response."""


def expired(job,now):
    return bool(job.get("deadline") and now>=job["deadline"])

def observed_window(sample):
    # A fully consumed primary window can be the first valid sample after
    # startup. Weekly-only or unclassified restrictions prove nothing here.
    used=sample.get("five_used")
    return (sample.get("state")=="active" or
            (sample.get("state")=="blocked" and type(used) in (int,float) and used>=100))

def _quota_percent(value):
    return value if type(value) in (int,float) and 0<=value<=100 else None

def _quota_reset(value):
    return int(value) if type(value) in (int,float) and 0<value<4102444800 else None


def _new_idle_cycle(seen,q,now):
    """An ambiguous OLD turn stays ambiguous; never replay it in its window."""
    at=_quota_reset(seen.get("at"))
    start=_quota_reset(q.get("idle_observed_from"))
    end=_quota_reset(q.get("idle_observed_to"))
    reset=_quota_reset(q.get("five_reset"))
    week=_quota_percent(q.get("week_used"))
    return (at is not None and start is not None and end is not None and reset is not None
            and q.get("state")=="idle" and seen.get("account")==q.get("account")
            and bool(q.get("pool")) and seen.get("pool")==q["pool"]
            and _quota_percent(q.get("five_used"))==0 and week is not None and week<100
            and at+18000+120 < start <= end <= now and 20<=end-start<=120
            and now-end<=60 and abs(reset-end-18000)<120)


def opening_can_reserve(seen, quota_state, now):
    """A confirmed old window must have actually reached its boundary."""
    if quota_state.get("state")!="idle" or not quota_state.get("account") or not quota_state.get("pool"):
        return False
    if not seen or seen.get("account")!=quota_state["account"]:
        return True
    prior=_quota_reset(seen.get("confirmed_reset"))
    next_reset=_quota_reset(quota_state.get("five_reset"))
    if prior is None:
        return _new_idle_cycle(seen,quota_state,now)
    return (seen.get("pool")==quota_state["pool"]
            and next_reset is not None and now>=prior and next_reset>prior+5)

class Engine:
    client=_LaneField()
    opened=_LaneField()
    check_at=_LaneField()
    missing_turn=_LaneField()
    missing_count=_LaneField()
    monitor_failures=_LaneField()
    reconnect_at=_LaneField()
    retry_turn=_LaneField()

    def _job_lane(self,job):
        # Never reuse a live writer (including an empty appointment thread)
        # after moving from a personal workspace to a business workspace.
        if job["kind"]=="resume":
            return f"resume:{job['id']}"
        return "new:"+job["account"] if self.s.get("profile_user") else "new"

    @property
    def _lane(self):
        return getattr(self._lane_local,"kind","new")
    @_lane.setter
    def _lane(self,kind):
        self._lane_local.kind=kind

    @contextmanager
    def use_lane(self, kind):
        if kind not in self._lanes:
            with self.s.lock:
                if kind not in self._lanes:
                    self._lanes[kind]=_new_lane()
        previous=self._lane
        self._lane=kind
        try:
            yield
        finally:
            self._lane=previous

    @property
    def next_read(self):
        return self.s.next_probe
    @next_read.setter
    def next_read(self,value):
        self.s.next_probe=value
    def __init__(self,store,api,limits,sessions,clock=time.time):
        self.s,self.api,self.limits,self.sessions,self.now=store,api,limits,sessions,clock
        self.watch=Watch()
        self.owner=None
        self.snap={}
        self._lane_local=threading.local()
        self._job_workers={}
        self._submitting=set()
        self._maintenance_threads={}
        self._turn_monitors={}
        self._async_jobs=False
        self._lanes={"new":_new_lane()}
        self._opening_work=None
        self._opening_thread=None
        self._receipt_threads={}
        self._async_receipts=getattr(api,"Rpc",None) is Rpc
        self.next_opening=0
        self._opening_retry_count=0
        self._opening_retry_due=None
        self._opening_status("", "")
        self.business_admitted_until=0
        self.next_read=0
        self.next_scan=0
        self.external_cursor=0
        self.tracking_cursor=0
        self.retry=0
        production=getattr(api,"Rpc",None) is Rpc
        self._presence_reader=desktop_presence.read if production else None
        self._luna_gate=luna_presence.Gate() if production else None
        self._luna_pipe=luna_presence.reserve_pipe
        self._luna_state="unknown"
        self._luna_due=0
        self._luna_logged=None
        self._luna_log_at=0
        self._opening_lease=None
        self._opening_lease_at=None
        self._opening_lease_until=0
        self._desktop="unknown"
        self._last_known_desktop=None
        self._presence_due=0
        self._last_probe_notice=None
        self._notice_times={}
        self.s.report_status(codex_desktop="unknown",quota_unavailable=False)
        self.anchor=None
        self.pulse_in_flight=False
        self.missing_turn=None
        self.missing_count=0
        self.monitor_failures=0
        self.reconnect_at=0
        self.retry_turn=None
        self.stop=threading.Event()
        self.woken=threading.Event()
        self.refresh=threading.Event()
        self.active=False
        self.last_scan_error=0
        self.pending_usage={}
        self.next_metrics=0
        self.next_catalog=0
        self.next_sections=0
        self.sections_owner=None
        self.next_context=0
        self.next_follow=0
        self.following={}
        self.startup_sample=(store.get("quota"),store.get("last_probe"))
        # Prepare-to-send is already uncertain on disk. Preserve it across a restart.
        seen=store.get("last_anchor")
        if seen.get("at") and not seen.get("confirmed_reset"):
            for row in store.openings(max(0,seen["at"]-1)):
                if (row.get("ts")==seen["at"] and row.get("state")!="confirmed"
                        and row.get("turn_status") in ("sending","accepted","uncertain")):
                    store.mark_opening_uncertain(seen["at"], preserve_status=row.get("turn_status")=="accepted")
                    break
    def _check_desktop(self,now):
        if self._presence_reader is None or now<self._presence_due:
            return
        self._presence_due=now+15
        state=self._presence_reader()
        self._desktop=state if state in ("open","closed") else "unknown"
        self.s.report_status(codex_desktop=self._desktop,codex_shared_host=state=="host")
        if self._desktop=="unknown" and state!="host":
            return
        last=self._last_known_desktop
        self._last_known_desktop=state
        if state==last:
            return
        if self._desktop=="closed":
            self.s.log("Codex 已关闭 · CCC 仍在后台")
        elif last=="closed":
            self.s.log(("桌面宿主已启动" if state=="host" else "Codex 已打开")+" · 正在重新核对额度")
            self._last_probe_notice=None
            self.next_read=0

    def _probe_notice(self,exc):
        # The GUI and our separate app-server are not the same process. Closing
        # one is not an authentication failure, and cannot suspend pending jobs.
        transport=isinstance(exc,(TransportError,InterruptedRead))
        if self._desktop=="closed" and transport:
            return
        reason=(str(exc) if isinstance(exc,WorkspaceError) else
                "账户或权限不匹配，已阻止提交" if isinstance(exc,PermissionError) else
                str(exc) if isinstance(exc,UnverifiedQuota) else
                "本机 Codex 连接异常" if isinstance(exc,RpcError) else
                "后台检查失败 · "+type(exc).__name__)
        now=self.now()
        last=self._notice_times.get(reason)
        if (self._last_probe_notice!=reason and
                (last is None or now<last or now-last>=900 or isinstance(exc,PermissionError))):
            self._notice_times[reason]=now
            self.s.log(f"{reason}，将自动重试")
            self._last_probe_notice=reason

    def wake(self,force=False):
        if force:
            self.refresh.set()
        self.woken.set()
    def request_shutdown(self):
        # Share the job claim lock. A send is either already visible here or
        # the worker sees stop before reserving a turn.
        with self.s.lock:
            if self._opening_thread is not None or self.pulse_in_flight or any(j["state"] in ("sending","running") for j in self.s.queue_status()):
                return False
            self.stop.set()
            self.wake()
            return True
    def enabled(self,kind):
        return not self.s.get("paused") and self.s.get("recovery" if kind=="resume" else "queue")
    def probe(self,rpc):
        # Capture the account from the very same rate response. Never persist raw identifiers.
        # A read already in progress when another lane reserves a turn cannot
        # certify that later request. Carry forward only completed, newer reads.
        anchor_at_start=self.s.get("last_anchor").get("at")
        outer=self
        observations=[]
        identities=[]
        replies=[]
        unavailable=[]
        transports=[]
        class Capture:
            wait_for_shutdown=outer.stop.wait
            def call(self,method,*a,**kw):
                try:
                    result=rpc.call(method,*a,**kw)
                except Exception as exc:
                    transports.append(isinstance(exc,(TransportError,OSError)) and not isinstance(exc,PermissionError))
                    unavailable.append("账户读取失败" if method=="account/read" else "额度读取失败")
                    raise
                if method=="account/read":
                    identities.append(result)
                if method=="account/rateLimits/read":
                    replies.append(result)
                    observations.append(result.get("accountId") if isinstance(result,dict) else None)
                return result
        self.owner=None
        q=self.limits.read(Capture(),self.s.get("pool"))
        read_problem=InterruptedRead if transports and all(transports) else UnverifiedQuota
        acct=q.get("account")
        owner=observations[0] if observations else None
        if any(value!=owner for value in observations):
            self.invalidate_account()
            raise PermissionError("采样期间账户已变更")
        if not acct or not isinstance(owner,str) or not owner.strip() or q.get("pool")!=self.s.get("pool"):
            self.invalidate_account()
            raise read_problem(unavailable[0] if unavailable else "账户或额度池未确认")
        if q.get("state")=="unknown" and unavailable and not self.stop.is_set():
            self.invalidate_account()
            raise read_problem(unavailable[0])
        previous=self.s.get("account")
        cached,observed={},0
        if identities or self.s.get("profile_user"):
            try:
                switched,plan,cached,observed=reconcile_login(self.s,getattr(self.watch,"home",None),
                    identities[-1] if identities else None,owner,replies,q)
            except WorkspaceError as exc:
                self.invalidate_account()
                self.s.report_status(workspace_error=str(exc))
                raise
            q["plan"]=plan
            if reason:=restriction(q,replies[-1]):
                q["reason"]=reason
            if switched:
                self._workspace_changed()
                anchor_at_start=self.s.get("last_anchor").get("at")
                self.s.log(("已切换到 " if previous else "已确认 ")+self.s.workspace_label()+
                           " · 仅调度当前工作区")
        elif not previous:
            self.s.set(account=acct)
        elif acct!=previous:
            self.invalidate_account()
            raise PermissionError("账户已变更")
        self.owner=owner
        if isinstance(self.watch,Watch):
            self.watch.profile_user=self.s.get("profile_user")
        old=self.s.get("quota")
        previous_at=self.s.get("last_probe")
        if not old and self.startup_sample:
            old,previous_at=self.startup_sample
        if old.get("account")!=acct or old.get("pool")!=q["pool"] or old.get("state")=="unknown":
            old,previous_at=cached,observed
        self.startup_sample=None
        self.snap=q
        now=self.now()
        seen=self.s.get("last_anchor")
        changes=dict(quota=q,last_probe=now)
        # A confirmed exhausted->available transition warrants a bounded native
        # reread of recent eligible threads even when local rollout evidence is thin.
        if (isinstance(self.watch,Watch) and self.s.get("recovery")
                and acct==old.get("account") and q["pool"]==old.get("pool")
                and old.get("state")=="blocked" and q.get("state") in ("active","idle")
                and isinstance(previous_at,(int,float)) and 0<=now-previous_at<=43200
                and (old.get("workspace_cap_blocked") is True
                     or any(_quota_percent(old.get(k))==100 and _quota_percent(q.get(k)) is not None
                            and q[k]<100 for k in ("five_used","week_used")))):
            changes["resume_probe"]={"account":acct,"pool":q["pool"],"until":now+300}
            self.watch.official_checked.clear()
            self.watch.official_retry_at=0
            self.next_scan=0
        same_anchor=seen.get("account")==acct and seen.get("pool") in (None,q["pool"])
        if same_anchor and seen.get("at") and self.s.pending_opening_snapshot(now)==seen["at"]:
            self.s.opening(seen["at"],
                five_after=_quota_percent(q.get("five_used")),week_after=_quota_percent(q.get("week_used")),
                five_reset_after=_quota_reset(q.get("five_reset")),week_reset_after=_quota_reset(q.get("week_reset")),
                after_at=now)
        # Window observation is separate from a turn receipt or causal attribution.
        # Never re-arm from an idle/moving reset estimate, stale sample, or weekly-only block.
        observed_now=False
        if same_anchor and seen.get("at") and not seen.get("confirmed_reset"):
            for sample,at,valid_start in (
                    (q,now,anchor_at_start==seen["at"]),
                    (old,previous_at,(old.get("opening_anchor_at_read")==seen["at"]
                                      if "opening_anchor_at_read" in old
                                      else isinstance(previous_at,(int,float)) and previous_at>seen["at"]))):
                end=_quota_reset(sample.get("five_reset"))
                if (sample.get("account")==acct and sample.get("pool")==q["pool"] and observed_window(sample)
                        and valid_start and isinstance(at,(int,float)) and seen["at"]<=at<=now
                        and end is not None and at<end<=seen["at"]+18120 and end>seen["at"]):
                    current={**seen,"confirmed_reset":end,"window_confirmed_at":now,
                             "uncertain":False,"pool":q["pool"]}
                    observed_now=self.s.confirm_opening(seen,current,reset=end,confirmed_at=now)
                    break
        q["opening_anchor_at_read"]=anchor_at_start
        self.s.set(**changes)
        message=describe(old,q,now)
        if message:
            self.s.log(message)
        if self.s.refresh_waits(q,now,previous=old):
            self.s.log("额度窗口已恢复，提前核对符合条件的预约和续作")
        try:
            self.s.sample(q,self.now())
        except Exception:
            self.s.log("本次额度历史保存失败")
        if observer := getattr(self,"radar_observer",None):
            try:
                observer(q,now)
            except Exception:
                self.s.log("重置雷达本机记录暂未更新")
        now=self.now()
        state=q["state"]
        upcoming=[v for key in ("five_reset","week_reset") if (v:=_quota_reset(q.get(key))) is not None and v>now]
        until=q.get("retry_at") if state=="blocked" else min(upcoming,default=None)
        interval=45 if state=="blocked" else 60
        if (self.active and state=="active" and self.s.get("wrap_enabled") and
                (q.get("five_used") or 0)>=90-self.s.get("wrap_at")):
            interval=15
        self.next_read=now+(min(interval,until-now+1) if until and until>now else interval)
        if state in ("idle","unknown"):
            self.next_read=now+60
        if observed_now:
            self._opening_status("confirmed","已从额度读数确认计时")
        elif self._opening_phase=="work_wait":
            if state in ("active","blocked"):
                self._clear_opening_retry()
                self._opening_status("","已确认窗口在用；未另发开窗请求" if observed_window(q)
                                     else "额度受限；未另发开窗请求")
            elif self._opening_retry_due is not None:
                self.next_read=min(self.next_read,self._opening_retry_due)
        elif self._opening_phase=="retry":
            if state in ("active","blocked") or self.s.get("paused") or not self.s.get("timer"):
                self._clear_opening_retry()
                self._opening_status("","")
            elif state=="unknown":
                self._opening_status("retry","仍未确认空闲；等待下一次额度复查",self.next_read)
        elif self._opening_phase=="confirmed" and not observed_window(q):
            self._opening_status("","")
        if self.anchor:
            if observed_now:
                self.s.log("已观察到五小时窗口开启；用量单独核对")
                self.anchor=None
            elif now-self.anchor>150:
                self.s.log("尚未确认窗口开启，本次请求不重复提交")
                self.anchor=None
            else:
                self.next_read=now+25
        self.retry=0
        self._last_probe_notice=None
        self.s.report_status(quota_unavailable=False,workspace_error="")
        return q
    def _workspace_changed(self):
        self.snap={}
        self.startup_sample=None
        self.anchor=None
        self.sections_owner=None
        self.external_cursor=self.tracking_cursor=0
        self.next_follow=self.next_scan=self.next_context=self.next_metrics=0
        self.next_opening=self.next_sections=self.next_catalog=0
        self.business_admitted_until=0
        self._clear_opening_retry()
        self._opening_status("","")
        if isinstance(self.watch,Watch):
            # A slow scan may still have references to the old Watch object.
            # Its writes are checked against the workspace inside Store.add.
            self.watch=Watch(self.watch.home)
        self.s.backfill.cancel()
    def invalidate_account(self):
        self._clear_opening_retry()
        self._opening_status("","")
        self.owner=None
        self.sections_owner=None
        self.s.publish_native_sections('',None)
        self.snap={}
        self.s.publish_context([])
        with self.s.lock:
            self.s.activity.clear()
            self.s.titles.clear()
            self.s.families.clear()
        self.next_catalog=0
        self.s.set(quota={"state":"unknown"},last_probe=self.now(),
                   catalog={},catalog_web={},catalog_labels={},catalog_default="",catalog_configured={},catalog_account="",catalog_at=0)
    def _save_catalog(self, models, account=None):
        with self.s.lock:
            if account and account!=self.s.get("account"):
                return False
            self.s.set(catalog=dict(models), catalog_web=getattr(models,"web",{}),
                       catalog_labels=getattr(models,"labels",{}), catalog_default=getattr(models,"default",""),
                       catalog_account=self.s.get("account"),catalog_at=int(self.now()))
            return True
    def allowed(self,j,rows=None):
        return (self.enabled("new" if j.get("followup_due") else j["kind"]) and not self.s.excluded(j) and
                (not j.get("network") or self.s.get("network")) and not self.s.hold_reason(j,rows))
    def eligible(self,j,rows=None):
        return (j["state"]=="wait" and j.get("submission")!="unknown" and not expired(j,self.now()) and max(j["due"],j.get("followup_due",0))<=self.now() and self.allowed(j,rows)
                and j["account"]==self.s.get("account"))
    def schedule(self,probe):
        if not self.stop.is_set():
            self._schedule(probe)
    def external_resume(self,rpc,job,current):
        target=current.get("thread_id")
        observed=current.get("turn_id")
        if target not in (None,job["thread_id"]) or not observed or observed==job["turn_id"]:
            return False
        try:
            moved=owner_queue.confirmed_successor(rpc,job["thread_id"],job["turn_id"],observed)
        except (ValueError,OSError,RuntimeError):
            return False
        if not moved:
            return False
        with self.s.lock:
            stopped=self.s.external_resume(job,observed,current.get("status"))
            if stopped and current.get("status") in ("running","completed"):
                self._record_opening_work(job["account"],self.s.get("pool"))
            return stopped

    def check_external_resumes(self,probe,q):
        """Read only a bounded set of already queued original sessions."""
        if not self.owner or q.get("account")!=self.s.get("account"):
            return
        jobs=sorted((j for j in self.s.jobs() if j["kind"]=="resume"
                     and j["state"] in ("wait","pause") and j.get("submission")=="not_sent"
                     and j["account"]==q["account"] and j["thread_id"] and j["turn_id"]),
                    key=lambda j:(j["id"]<=self.external_cursor,j["id"]))
        for job in jobs[:3]:
            self.external_cursor=job["id"]
            try:
                current=self.sessions.inspect_thread(probe,job["thread_id"])
                if current.get("thread_id")==job["thread_id"]:
                    self.external_resume(probe,job,current)
            except (ValueError,OSError,RuntimeError):
                continue

    def _refresh_metadata(self,probe,q):
        if isinstance(probe,Rpc):
            self.review_tracking(probe,q)
            self.check_external_resumes(probe,q)
        from .closing import check
        try:
            check(self,q)
        except Exception as exc:
            self.s.log("收尾检查未完成 · "+type(exc).__name__)
        if self.stop.is_set():
            return
        fetch=getattr(self.api,"fetch_catalog",None)
        if fetch and self.now()>=self.next_catalog:
            try:
                catalog=fetch(probe)
                if not self._save_catalog(catalog,q.get("account")):
                    return
                if isinstance(probe,Rpc):
                    from .appointment import preferred_directory, directory
                    from .catalog import configured_appointment_model
                    configured={}
                    try:
                        cwd=directory(preferred_directory(configured=self.s.get("appointment_default_cwd")))
                        model=configured_appointment_model(probe,cwd,catalog)
                        if model in catalog:
                            configured={"cwd":cwd,"model":model}
                    except (OSError,ValueError,RpcError):
                        pass
                    with self.s.lock:
                        if q.get("account")!=self.s.get("account"):
                            return
                        self.s.set(catalog_configured=configured)
                if q.get("account")==self.s.get("account"):
                    self.next_catalog=self.now()+1800
            except Exception:
                self.s.log("模型目录刷新失败，暂用本机缓存，提交前会重新确认")
                self.next_catalog=self.now()+180
        section_owner=q.get("account")
        if (isinstance(probe,Rpc) and section_owner and section_owner==self.s.get("account")
                and (section_owner!=self.sections_owner or self.now()>=self.next_sections)):
            self.sections_owner=section_owner
            self.next_sections=self.now()+300
            try:
                self.s.publish_native_sections(section_owner,native_sections.fetch(probe))
            except Exception:
                self.s.publish_native_sections(section_owner,None)
    def _start_maintenance(self,name,work,*args):
        with self.s.lock:
            if self.stop.is_set() or name in self._maintenance_threads:
                return False
            thread=threading.Thread(target=self._maintenance_worker,args=(name,work,args),
                                    name=f"CCC {name}",daemon=True)
            self._maintenance_threads[name]=thread
            try:
                thread.start()
            except BaseException:
                self._maintenance_threads.pop(name,None)
                raise
            return True

    def _maintenance_worker(self,name,work,args):
        try:
            work(*args)
        except Exception as exc:
            self.s.log(f"{name} 暂不可用 · {type(exc).__name__}")
        finally:
            with self.s.lock:
                self._maintenance_threads.pop(name,None)

    def _refresh_metadata_isolated(self,q,owner):
        if self.stop.is_set() or self.owner!=owner or self.s.get("account")!=q.get("account"):
            return
        with self.connection(isolated=True) as rpc:
            found=rpc.call("account/rateLimits/read",{},timeout=8).get("accountId")
            if found!=owner:
                self.wake(force=True)
                return
            self._refresh_metadata(rpc,q)

    def _schedule(self,probe):
        q=self.probe(probe)
        self.s.expire_waits(self.now())
        if isinstance(probe,Rpc) and self._async_jobs:
            if self.owner:
                self._start_maintenance("会话和目录复核",self._refresh_metadata_isolated,dict(q),self.owner)
        else:
            self._refresh_metadata(probe,q)
        if q.get("state") not in ("active","idle") or self.stop.is_set():
            return
        jobs=self.s.current_jobs()
        index={j["id"]:j for j in jobs}
        busy,claimed=_admission(jobs)
        with self.s.lock:
            busy.update(self._submitting)
        candidates={}
        for job in jobs:
            kind=job["kind"]
            if (kind in busy or self._job_lane(job) in self._job_workers or job["thread_id"] in claimed
                    or not self.eligible(job,index)):
                continue
            order=(job["priority"],bool(job.get("writer_retries")),job["pos"])
            if kind not in candidates or order<candidates[kind][0]:
                candidates[kind]=(order,job)
        selected=[j for _,j in sorted(candidates.values(),key=lambda row:
                  (row[0][0],row[0][1],row[1]["kind"]!="resume",row[0][2]))]

        def run_jobs(retries):
            for job in selected:
                if self.stop.is_set():
                    break
                if bool(job.get("writer_retries"))==retries:
                    if self._async_jobs:
                        self._start_submission(job,self.owner)
                    else:
                        self.dispatch(job)
                    self.next_read=min(self.next_read,self.now()+15)
        # Let healthy due work open the account's window without an extra
        # pulse. A failed preflight does not acquire even the brief hold.
        run_jobs(False)
        self._maybe_open(probe,self.snap or q)
        run_jobs(True)

    def _start_submission(self,job,owner):
        kind=job["kind"]
        with self.s.lock:
            if kind in self._submitting:
                return False
            self._submitting.add(kind)
            try:
                if self._start_job_worker(self._job_lane(job),self._submit_one,job,owner):
                    return True
            except BaseException:
                self._submitting.discard(kind)
                raise
            self._submitting.discard(kind)
            return False

    def _submit_one(self,job,owner):
        try:
            self._dispatch(job,owner)
        finally:
            with self.s.lock:
                self._submitting.discard(job["kind"])

    def _start_job_worker(self,kind,work,*args):
        with self.s.lock:
            if kind in self._job_workers or self.stop.is_set():
                return False
            worker=threading.Thread(target=self._job_worker,args=(kind,work,args),
                                    name=f"CCC {kind}",daemon=True)
            self._job_workers[kind]=worker
            try:
                worker.start()
            except BaseException:
                self._job_workers.pop(kind,None)
                raise
            return True

    def _job_worker(self,kind,work,args):
        try:
            with self.use_lane(kind):
                work(*args)
        except Exception as exc:
            self.s.log(f"{kind} 通道本次未完成 · {type(exc).__name__}")
        finally:
            with self.s.lock:
                self._job_workers.pop(kind,None)
            self.wake()

    def _watch_lane(self,running):
        fields=("check_at","missing_turn","missing_count","monitor_failures","reconnect_at","retry_turn")
        for job in running:
            if self.stop.is_set() or job["account"]!=self.s.get("account"):
                break
            key=(job["id"],job["turn_id"])
            saved={f:getattr(self,f) for f in fields}
            try:
                if key in self._turn_monitors:
                    for f,v in self._turn_monitors[key].items():
                        setattr(self,f,v)
                elif len(running)>1:
                    for f,v in zip(fields,(0,None,0,0,0,None)):
                        setattr(self,f,v)
                self.track(job)
            finally:
                self._turn_monitors[key]={f:getattr(self,f) for f in fields}
                for f,v in saved.items():
                    setattr(self,f,v)

    def _opening_status(self,phase,detail,when=None):
        self._opening_phase=phase
        self.s.report_status(opening_phase=phase,opening_detail=detail,opening_retry_at=when)

    def _clear_opening_retry(self):
        self._opening_retry_count=0
        self._opening_retry_due=None

    def _retry_unsent_opening(self,detail,delay):
        # No turn was submitted. Retry promptly once, then back off under
        # persistent incompatible/unstable server reads, never a send loop.
        delay=max(delay,min(60,2**min(self._opening_retry_count,6)))
        self._opening_retry_count=min(self._opening_retry_count+1,6)
        self.next_opening=max(self.now()+delay,self.business_admitted_until)
        self._opening_retry_due=self.next_opening
        self.next_read=min(self.next_read,self.next_opening)
        self._opening_status("retry",detail,self.next_opening)

    def _record_opening_work(self,account,pool):
        # Only mark actual send boundaries/receipts, not selecting, scanning,
        # retries that never sent, or merely seeing the same pending job.
        with self.s.lock:
            at=self.s.opening_work_at(account,pool,admit_at=self.now())
            if at is not None:
                self.business_admitted_until=at+3

    def _work_readback_deadline(self,q,at):
        mark=self.s.opening_work_at(q.get("account"),q.get("pool"))
        return mark+WORK_QUOTA_READBACK_GRACE if type(mark) in (int,float) and 0<mark<=at else 0

    def _wait_for_work_readback(self,detail,delay):
        self.next_opening=self.now()+max(1,min(15,delay))
        self._opening_retry_due=self.next_opening
        self.next_read=min(self.next_read,self.next_opening)
        self._opening_status("work_wait",detail,self.next_opening)

    def _check_luna(self,force=False):
        if self._luna_gate is None:
            return "clear"
        now=self.now()
        if not force and now<self._luna_due:
            return self._luna_state
        state=self._luna_gate.sample()
        with self.s.lock:
            old=self._luna_state
            self._luna_state=state
            self._luna_due=now+10
            self.s.report_status(luna_opening=state)
            blocked=state!="clear"
            if (self.s.get("timer") and state in ("running","clear","unknown")
                    and state!=self._luna_logged and (state=="running" or state=="clear" or now-self._luna_log_at>=300)):
                # Unknown/read failures can be noisy; never log on each polling tick.
                if state=="running":
                    self.s.log("LUNA 正在接管开窗；CCC 仅让位开窗功能，续作与预约照常")
                elif state=="clear" and self._luna_logged is not None:
                    self.s.log("已确认 LUNA 未运行；CCC 恢复自动开窗条件核验")
                elif state=="unknown":
                    self.s.log("LUNA 运行状态未核实；CCC 保守暂缓自动开窗")
                self._luna_logged=state
                self._luna_log_at=now
            if not blocked and old!="clear" and self._opening_phase=="luna" and self._opening_thread is None:
                self.next_opening=0
                self._clear_opening_retry()
                self.next_read=0
                self._opening_status("","LUNA 未运行；重新核实开窗条件")
        return state

    @staticmethod
    def _luna_reason(state):
        return ("LUNA 正在接管自动开窗；未提交" if state=="running" else
                "等待确认 LUNA 未运行；未提交" if state=="waiting" else
                "LUNA 运行状态未核实；保守暂缓开窗")

    def _require_luna_absent(self):
        state=self._check_luna(force=True)
        if state!="clear":
            raise OpeningDeferred(self._luna_reason(state),"luna",15)

    def _close_luna_lease(self):
        lease,self._opening_lease=self._opening_lease,None
        self._opening_lease_at=None
        self._opening_lease_until=0
        if lease is not None:
            lease.close()

    def _review_luna_lease(self):
        if (self._opening_lease is None or self._opening_work is not None
                or self._opening_thread is not None and self._opening_thread is not threading.current_thread()):
            return
        seen=self.s.get("last_anchor")
        if (self.stop.is_set() or self._opening_lease_at is None
                or time.monotonic()>=self._opening_lease_until
                or (seen.get("at")==self._opening_lease_at and seen.get("confirmed_reset"))):
            self._close_luna_lease()

    def _maybe_open(self,probe,q):
        self._review_luna_lease()
        if (self._opening_thread is not None or self._opening_work is not None or self._opening_lease is not None
                or self.now()<self.next_opening
                or self.s.get("paused") or not self.s.get("timer")
                or self.stop.is_set() or not opening_can_reserve(self.s.get("last_anchor"),q,self.now())):
            return
        state=self._check_luna(force=True)
        if state!="clear":
            self.next_opening=self.now()+15
            self._opening_status("luna",self._luna_reason(state),self.next_opening)
            return
        at=self.now()
        until=self._work_readback_deadline(q,at)
        if at<until:
            self._wait_for_work_readback("业务任务正在提交或已进入原会话；等待额度回读，未另发开窗请求",until-at)
            return
        if self.now()<self.business_admitted_until:
            self.next_read=min(self.next_read,self.business_admitted_until)
            return
        dedicated=getattr(self.api,"opening_connection",None)
        if not callable(dedicated):  # In-process deterministic test adapter.
            self._opening_retry_due=None
            self._opening_status("preflight","正在核对开窗条件；尚未提交")
            work=self._opening_submit(probe,q)
            if work is not None:
                self._opening_work=work
                self._poll_opening()
            else:
                self.pulse_in_flight=False
            return
        with self.s.lock:
            if self.stop.is_set() or self._opening_thread is not None or not self.owner:
                return
            worker=threading.Thread(target=self._opening_worker,args=(dedicated,dict(q),self.owner),
                                    name="CCC opening",daemon=True)
            self._opening_thread=worker
            self._opening_retry_due=None
            self._opening_status("preflight","正在核对开窗条件；尚未提交")
            try:
                worker.start()
            except BaseException:
                self._opening_thread=None
                raise

    def _opening_quota(self,rpc,expected_owner,pool):
        """Fresh opening admission, without updating the job lanes' probe state."""
        observations=[]
        identities=[]
        replies=[]
        outer=self
        class Capture:
            wait_for_shutdown=outer.stop.wait
            def call(self,method,*a,**kw):
                result=rpc.call(method,*a,**kw)
                if method=="account/read":
                    identities.append(result)
                if method=="account/rateLimits/read":
                    replies.append(result)
                    observations.append(result.get("accountId") if isinstance(result,dict) else None)
                return result
        quota=self.limits.read(Capture(),pool)
        if not observations or any(owner!=expected_owner for owner in observations):
            raise PermissionError("Opening account changed while sampling")
        if self.s.get("profile_user"):
            verify_bound_user(self.s,identities[-1] if identities else None,expected_owner,replies)
            if quota.get("state")=="idle":
                self._confirm_current_login(expected_owner)
        return quota

    def _opening_worker(self,dedicated,q,owner):
        anchor_before=self.s.get("last_anchor")
        try:
            with dedicated() as rpc:
                reader=lambda sender:self._opening_quota(sender,owner,q["pool"])
                work=self._opening_submit(rpc,q,reader=reader)
                if work is None:
                    return
                self._opening_work=work
                while self._opening_work is not None:
                    self._poll_opening()
                    if self._opening_work is not None:
                        self.stop.wait(.15)
        except Exception as exc:
            if q["account"]!=self.s.get("account"):
                self.wake(force=True)
                return
            self.s.log("开窗专用服务无法确认 · "+type(exc).__name__)
            if self.s.get("last_anchor")==anchor_before and not self.pulse_in_flight:
                self._retry_unsent_opening("开窗专用连接未就绪",120)
            elif self._opening_phase!="confirmed":
                self._opening_status("pending","计时请求结果待核对；不会重复发送")
        finally:
            if self._opening_work is not None:
                _,_,at,_=self._opening_work
                self.s.mark_opening_uncertain(at,preserve_status=True)
                self._close_opening()
            with self.s.lock:
                self.pulse_in_flight=False
                self._opening_thread=None
            self.wake(force=q["account"]!=self.s.get("account"))

    def _opening_submit(self,probe,q,*,reader=None):
        attempted_at=None
        def before_send():
            nonlocal attempted_at
            self._require_luna_absent()
            read=reader or self.probe
            read_started=self.now()
            latest=read(probe)
            # The scheduler already established idle. A contradictory, zero-use
            # final sample is not a receipt. Take at most ONE more independent
            # read on this same dedicated connection before discarding setup.
            if (latest.get("state")=="unknown" and latest.get("five_used")==0
                    and latest.get("account")==q["account"] and latest.get("pool")==q["pool"]
                    and not self.stop.is_set() and self.s.get("timer") and not self.s.get("paused")
                    and self.s.get("account")==q["account"] and self.s.get("pool")==q["pool"]
                    and opening_can_reserve(self.s.get("last_anchor"),q,self.now())):
                self._opening_status("preflight","末次读数未能确认空闲；正在复读，尚未提交")
                latest=read(probe)
            if latest.get("account")!=q["account"] or latest.get("pool")!=q["pool"]:
                raise RuntimeError("Account or quota pool changed before opening")
            with self.s.lock:
                if (self.s.get("paused") or not self.s.get("timer") or self.stop.is_set()
                        or self.s.get("account")!=q["account"] or self.s.get("pool")!=q["pool"]):
                    raise OpeningDeferred("自动开窗已暂停或设置已变化；未提交","")
                at=self.now()
                seen=self.s.get("last_anchor")
                if latest.get("state")=="active":
                    raise OpeningDeferred("额度回读显示窗口正在计时；未另发开窗请求","")
                # The scheduler may just have published a newer, positive read
                # while our dedicated RPC was sampling. Do not let stale idle win.
                peer=self.s.get("quota")
                if (peer.get("account")==q["account"] and peer.get("pool")==q["pool"]
                        and self.s.get("last_probe")>=read_started and peer.get("state") in ("active","blocked")):
                    raise OpeningDeferred("最新额度回读显示窗口在用或额度受限；未另发开窗请求","",15)
                if latest.get("state")=="idle":
                    until=self._work_readback_deadline(q,at)
                    first=latest.get("idle_observed_from",read_started)
                    if until and (at<until or type(first) not in (int,float) or first<until):
                        raise OpeningDeferred("业务任务正在提交或已进入原会话；等待重新核实空闲，未另发开窗请求",
                                              "work_wait",max(1,until-at))
                if at<self.business_admitted_until:
                    raise OpeningDeferred("刚有任务提交；未另发开窗请求，到时复查","retry",1)
                if latest.get("state")=="blocked":
                    raise OpeningDeferred("额度暂不可用；本次没有提交开窗请求","",30)
                if latest.get("state")!="idle":
                    raise OpeningDeferred("未确认五小时窗口空闲；本次没有提交，将自动复查")
                if not opening_can_reserve(seen,latest,at):
                    if seen and not seen.get("confirmed_reset"):
                        raise OpeningDeferred("已有未核实的开窗请求；只复查，不重复提交","pending",20)
                    raise OpeningDeferred("上次开窗边界尚未核实跨过；未提交，将自动复查")
                if self._luna_gate is not None:
                    self._require_luna_absent()
                    lease=self._luna_pipe()
                    if lease is None:
                        self.s.report_status(luna_opening="pipe_busy")
                        raise OpeningDeferred("LUNA 检查通道正在使用或未核实；未提交","luna",30)
                    self._opening_lease=lease
                    self._opening_lease_until=time.monotonic()+150
                    # Handle GUI startup while acquiring the shared pipe, before durable send intent.
                    self._require_luna_absent()
                if not self.s.reserve_opening(at,{"account":latest["account"],"pool":latest["pool"],
                        "at":at,"uncertain":True},expected_anchor=seen,
                        model=getattr(probe,"pulse_model",None),effort=getattr(probe,"pulse_effort",None),
                        state="pending",turn_status="sending",
                        five_before=_quota_percent(latest.get("five_used")),
                        week_before=_quota_percent(latest.get("week_used")),
                        five_reset_before=_quota_reset(latest.get("five_reset")),
                        week_reset_before=_quota_reset(latest.get("week_reset"))):
                    raise OpeningDeferred("开窗记录在提交前发生变化；只复查，不重复提交","pending",5)
                attempted_at=at  # the durable fence exists, even if a later operation fails
                if self._opening_lease is not None:
                    self._opening_lease_at=at
                if seen and not seen.get("confirmed_reset") and _new_idle_cycle(seen,latest,at):
                    self.s.log("上次开窗请求已跨过完整五小时，仍记为未确认；已实测新窗口空闲，单独申请本轮计时")
                self.pulse_in_flight=True
                self._clear_opening_retry()
                self._opening_status("pending","已保留本次发送记录；尚未取得受理回执")
        try:
            ref=self.api.trigger(probe,before_send=before_send)
            if attempted_at is None or not isinstance(ref,dict) or not all(
                    isinstance(ref.get(k),str) and ref[k] for k in ("thread_id","turn_id")):
                raise RuntimeError("Opening receipt is incomplete")
        except Exception as exc:
            if attempted_at is None:
                self._close_luna_lease()
            if q["account"]!=self.s.get("account"):
                if attempted_at is not None:
                    self.s.mark_opening_uncertain(attempted_at)
                self.wake(force=True)
                return None
            if attempted_at is None and isinstance(exc,OpeningDeferred):
                if exc.phase!="luna" or self.now()-self._notice_times.get("luna_opening_defer",0)>=180:
                    self.s.log(str(exc))
                    if exc.phase=="luna":self._notice_times["luna_opening_defer"]=self.now()
                if exc.phase=="work_wait":
                    self._wait_for_work_readback(str(exc),exc.delay)
                elif exc.phase=="retry":
                    self._retry_unsent_opening(str(exc),exc.delay)
                else:
                    self._clear_opening_retry()
                    self.next_opening=self.now()+exc.delay
                    self.next_read=min(self.next_read,self.next_opening)
                    self._opening_status(exc.phase,str(exc))
                return None
            if attempted_at is not None:
                self.s.mark_opening_uncertain(attempted_at)
            reason={
                "WorkspaceError":"工作区已变化或待核实",
                "OpeningConfigError":"官方服务未确认有效隔离配置",
                "OpeningWorkspaceError":"未确认唯一空目录",
                "OpeningThreadError":"未确认临时会话或原选模型",
                "OpeningPermissionError":"未确认只读、禁用工具联网与审批策略",
                "OpeningContextError":"未确认无额外的执行环境、工具或指令来源",
                "OpeningAdmissionError":"开窗条件变化或已有发送记录",
                "OpeningAccountError":"账号或额度池未核实",
                "OpeningInventoryError":"未确认 MCP 工具已完全隔离",
            }.get(type(exc).__name__,type(exc).__name__)
            self.s.log(("开窗提交结果需核对，不重发 · " if attempted_at is not None
                        else "开窗尚未提交 · ")+reason)
            if attempted_at is None:
                self._retry_unsent_opening("尚未提交："+reason,120)
            else:
                self.next_opening=self.now()+45
                self._opening_status("pending","计时请求是否受理尚不确定；只复查，不重复提交")
                self.anchor=attempted_at
                self.next_read=min(self.next_read,self.now()+20)
            return None
        with self.s.lock:
            self.s.opening(attempted_at,thread_id=ref["thread_id"],turn_id=ref["turn_id"],turn_status="accepted")
            if q["account"]!=self.s.get("account"):
                self.wake(force=True)
                return (probe,ref,attempted_at,time.monotonic()+95)
            seen=self.s.get("last_anchor")
            if seen.get("at")==attempted_at and seen.get("confirmed_reset"):
                # The general probe can finish while turn/start is returning.
                self.anchor=None
                self._opening_status("confirmed","已从额度读数确认计时")
                self.s.log("计时请求已受理；额度回读已确认窗口开启")
            else:
                self.anchor=attempted_at
                self._opening_status("accepted","计时请求已受理；尚未确认窗口开始计时")
                self.s.log("计时请求已受理，等待额度回读")
                self.next_read=min(self.next_read,self.now()+20)
        return (probe,ref,attempted_at,time.monotonic()+95)

    def _close_opening(self):
        self._opening_work=None
        self.pulse_in_flight=False
        self._review_luna_lease()

    def _poll_opening(self):
        if self._opening_work is None:
            self._review_luna_lease()
            return
        probe,ref,at,deadline=self._opening_work
        close=False
        try:
            for _ in range(20):
                evt=probe.next_event(timeout=.01)
                if not evt:
                    break
                p=evt.get("params") or {}
                turn=p.get("turn") or {}
                if (evt.get("method")!="turn/completed" or p.get("threadId")!=ref["thread_id"]
                        or turn.get("id")!=ref["turn_id"]):
                    continue
                status=turn.get("status")
                if status not in ("completed","failed","stopped","interrupted"):
                    status="uncertain"
                self.s.opening(at,turn_status=status)
                if status!="completed":
                    self.s.mark_opening_uncertain(at,preserve_status=True)
                    self.s.log("开窗轮次未正常结束，保留防重记录，只读复核")
                counts=self._opening_counts(probe,ref["thread_id"],ref["turn_id"])
                if counts:
                    self.s.opening(at,**counts)
                close=True
                return
            if time.monotonic()>=deadline or self.stop.is_set():
                self.s.mark_opening_uncertain(at,preserve_status=True)
                close=True
        except Exception as exc:
            self.s.mark_opening_uncertain(at,preserve_status=True)
            self.s.log("开窗已受理，读取结果失败，不重发 · "+type(exc).__name__)
            close=True
        finally:
            if close:
                self._close_opening()

    def _opening_counts(self,probe,thread,turn):
        detailed=getattr(probe,"wait_token_usage",None)
        if callable(detailed):
            usage=detailed(thread,turn,timeout=5)
            if isinstance(usage,dict):
                result={k:usage.get(k) for k in ("total","input","cached","output","reasoning")
                        if type(usage.get(k)) is int and 0<=usage[k]<2**63}
                if result:
                    return result
        waiter=getattr(probe,"wait_token_total",None)
        counter=getattr(probe,"token_total",None)
        total=waiter(thread,turn,timeout=5) if callable(waiter) else counter(thread,turn) if callable(counter) else None
        return {"total":total} if type(total) is int and 0<=total<2**63 else {}
    def connection(self,isolated=False):
        client=self.api.Rpc(isolated=True) if isolated else self.api.Rpc()
        select=getattr(client,"for_scheduler",None)
        return select() if callable(select) else client
    def connect(self):
        if self.client is None:
            self.client=self.opened.enter_context(self.connection())
        return self.client
    def _retire_idle_lane(self,kind):
        # Check the *current* durable claim and detach the exact old stack
        # under the same lock as worker startup. The turn may still be alive
        # if an acknowledgement was lost: closing a healthy owning app-server
        # can interrupt the generation we are trying to verify.
        with self.s.lock:
            lane=self._lanes.get(kind)
            if lane is None or kind in self._job_workers:
                return
            rpc=lane["client"]
            if not rpc and kind=="new":
                return
            failed=bool(getattr(rpc,"_failure",None))
            rows=[j for j in self.s.jobs() if self._job_lane(j)==kind]
            if any(j["state"] in ("sending","running") or
                   (rpc is not None and not failed and
                    j["state"]=="check" and j["submission"]=="unknown") for j in rows):
                return
            fresh=getattr(rpc,"_ccc_appointment_threads",{})
            waiting={j["thread_id"] for j in rows if j["state"] in ("wait","pause")}
            for obsolete in set(fresh)-waiting:
                fresh.pop(obsolete,None)
            if fresh and not failed:
                return
            if kind=="new":
                self._lanes[kind]=_new_lane()
            else:
                self._lanes.pop(kind)
        # Process exit may take seconds. A new owner must not wait for or
        # inherit the retired process, and shutdown still joins its cleanup.
        close=lane["opened"].close
        if not (self._async_jobs and self._start_maintenance("通道回收 "+kind,close)):
            close()

    def _release_lane(self):
        self.client=None
        self.opened.close()
    def release(self):
        if self.stop.is_set():
            with self.s.lock:
                workers=(list(self._receipt_threads.values())+list(self._job_workers.values())
                         +list(self._maintenance_threads.values()))
                if self._opening_thread is not None:
                    workers.append(self._opening_thread)
            for worker in workers:
                if worker is not threading.current_thread():
                    worker.join()
        for kind in tuple(self._lanes):
            if kind not in self._job_workers:
                with self.use_lane(kind):
                    self._release_lane()
        if self._opening_thread is None and self._opening_work is not None:
            _,_,at,_=self._opening_work
            self.s.mark_opening_uncertain(at,preserve_status=True)
            self._close_opening()
        if self.stop.is_set():
            self._close_luna_lease()
    def client_for(self,kind):
        return self._lanes.get(kind,{}).get("client")
    def client_for_job(self,j):
        return self.client_for(self._job_lane(j))
    def dispatch(self,j):
        with self.use_lane(self._job_lane(j)):
            return self._dispatch(j)
    def _dispatch(self,j,expected_owner=None):
        s=self.s
        jid=j['id']
        dispatch_owner=expected_owner or self.owner
        text=j["prompt"].strip() or s.get("template").strip() or DEFAULT
        with s.lock:
            rows=s.current_jobs()
            fresh=next((r for r in rows if r["id"]==jid),None)
            if fresh!=j or not self.eligible(j) or self.stop.is_set():
                return
            busy,claimed=_admission(rows)
            if j["kind"] in busy or j["thread_id"] in claimed:
                return
            if not s.change(jid,"wait",state="sending",note="准备提交"):
                return
        tid=j['thread_id']
        safe=True
        phase="preflight"
        new_appointment=(j["kind"]=="new" and callable(getattr(self.sessions,"create_appointment",None)))
        native_defaults=(new_appointment and (not j["model"] or not j["effort"]))
        dispatch_job=j
        wanted_section=j.get("section_id","") if j["kind"]=="new" else ""
        try:
            if not Path(j["cwd"]).is_dir():
                if j["kind"]=="new":
                    s.change(jid,"sending",state="pause",note="工作目录已不可用，正文未发送，请检查预约目录")
                    return
                raise ValueError("模型、目录或强度不可用")
            route=model_route(j["model"])
            if route=="web":
                s.change(jid,"sending",state="pause",note="Web 模型已预约，但发送通道和额度未核实，正文未发送")
                return
            if (new_appointment and j["model"] and route!="native" or
                    not native_defaults and (not j["effort"] or not j["model"] or
                         not new_appointment and not j["model"].startswith("gpt-"))):
                raise ValueError("模型、目录或强度不可用")
            if s.get("avoid_busy"):
                busy=self.watch.busy(j,dispatch_owner,self.now())
                if busy:
                    s.change(jid,"sending",state="wait",due=self.now()+90,note=busy)
                    return
            rpc=self.connect()
            if s.get("profile_user"):
                self._verify_writer(rpc,j,dispatch_owner)
            fetch=getattr(self.api,"fetch_catalog",None)
            models=None
            if fetch and j["kind"]=="new":
                try:
                    models=fetch(rpc)
                except Exception as exc:
                    raise ConnectionError("模型目录不可用") from exc
                if not self._save_catalog(models,j["account"]):
                    raise SubmissionPaused
                if not j["model"] and new_appointment:
                    resolve_model=getattr(self.api,"configured_appointment_model",None)
                    if resolve_model:
                        effective_default=resolve_model(rpc,j["cwd"],models)
                        if model_route(effective_default)!="native" or effective_default not in models:
                            s.change(jid,"sending",state="pause",
                                     note="Codex 默认模型不是可核实的原生模型，正文未发送；请明确选择模型")
                            return
                if j["model"] and (j["model"] not in models or
                        j["effort"] and j["effort"] not in models[j["model"]]):
                    s.change(jid,"sending",state="pause",note="模型或强度不可用，未切换模型，请编辑或稍后重新排队")
                    s.log(f"#{jid} 暂停，无法确认所选模型与强度")
                    return
            opts=(j["model"],j["effort"],j["cwd"])
            if tid and not new_appointment:
                original=self.sessions.inspect_thread(rpc,tid)
                if j["kind"]=="resume":
                    expected="completed" if j.get("followup_due") else "network" if j["network"] else "quota"
                    if original["turn_id"]!=j["turn_id"] or original["status"]!=expected:
                        if original["status"]=="unknown":
                            raise ValueError("无法核实当前状态")
                        if not self.external_resume(rpc,dict(j,state="sending"),original):
                            s.change(jid,"sending",state="stop",note="原会话已变化，取消自动续接")
                        return
                elif original["status"]!="empty":
                    raise ValueError("新会话已被使用")
            if self._async_jobs and isinstance(rpc,Rpc):
                owner=dispatch_owner
                if not owner:
                    raise SubmissionPaused
                from .quota import read_for_dispatch
                q=read_for_dispatch(rpc,s.get("pool"),owner)
                if q.get("account")!=j["account"] or q.get("pool")!=s.get("pool"):
                    raise WorkspaceError("提交前 Codex 账户或额度池已变更")
            else:
                q=self.probe(rpc)
                dispatch_owner=self.owner
            if expired(j,self.now()):
                raise DeadlineReached
            if self.stop.is_set() or not self.allowed(j) or q["state"] not in ("idle","active","ready"):
                s.change(jid,"sending",state="wait",due=self.now()+60,note="等待可执行条件")
                return
            if wanted_section:
                if not new_appointment or not native_sections.valid_id(wanted_section):
                    raise native_sections.SectionUnavailable("当前版本不能为这条预约设置指定分区")
                try:
                    sections=native_sections.fetch(rpc)
                except Exception as exc:
                    raise native_sections.SectionUnavailable("暂时无法获取 Codex 分区") from exc
                if wanted_section not in sections:
                    raise native_sections.SectionUnavailable("所选 Codex 分区已不存在")
            if not tid:
                if j["account"]!=s.get("account"):
                    raise SubmissionPaused
                if s.get("profile_user"):
                    # thread/start itself creates persistent state. Check the present
                    # desktop login before creating, not merely before the first turn.
                    self._confirm_current_login(dispatch_owner)
                safe=False
                phase="creating"
                def created(new_id):
                    nonlocal tid,phase
                    s.attach_created(jid,new_id)
                    tid=new_id
                    phase="configuring"
                rpc.on_created=created
                try:
                    create=self.sessions.create_appointment if new_appointment else self.sessions.create
                    returned=create(rpc,j["title"],j["cwd"],j["model"],j["effort"])
                finally:
                    rpc.on_created=None
                if not tid:
                    created(returned)
                if returned!=tid:
                    raise ValueError("会话标识异常")
            if new_appointment:
                # Read the actual settings chosen by Codex; never use a guessed
                # model for quota admission or overwrite the native defaults.
                phase="configuring"
                effective=self.sessions.appointment_settings(rpc,tid,j["model"],j["effort"],j["cwd"])
                actual_model,actual_effort=effective["model"],effective["effort"]
                if models is not None and actual_effort not in models.get(actual_model,[]):
                    s.change(jid,"sending",state="pause",note="无法确认 Codex 模型或强度，正文未发送，请检查预约会话")
                    return
                opts=(actual_model,actual_effort,j["cwd"])
                dispatch_job=dict(j,model=actual_model,effort=actual_effort)
                hold=s.hold_reason(dispatch_job,q=q)
                if hold:
                    s.change(jid,"sending",state="wait",due=self.now()+60,note=hold)
                    return
                if wanted_section:
                    try:
                        native_sections.assign(rpc,tid,wanted_section)
                    except native_sections.SectionUnavailable:
                        raise
                    except Exception as exc:
                        raise native_sections.SectionUnavailable("暂时无法完成 Codex 分区指派") from exc
            if not self.allowed(dispatch_job) or self.stop.is_set():
                s.change(jid,"sending",state="wait",note="已暂停提交")
                return
            saved_permissions=None
            current_policy_stamp=None
            if j["kind"]=="resume" and isinstance(self.watch,Watch):
                from .guard import permission_fingerprint
                baseline=j.get("permission_fingerprint")  # Audit only; never restore an old grant.
                saved_permissions=self.watch.permissions(tid,dispatch_owner)
                try:
                    current_policy_stamp=permission_fingerprint(*saved_permissions)
                except (ValueError, TypeError, PermissionError) as exc:
                    phase="resuming"
                    raise PermissionError("Current original-thread permissions cannot be verified") from exc
                if baseline and current_policy_stamp!=baseline:
                    s.log(f"#{jid} 原会话授权已更新，按当前授权核对续作")
            safe=False
            phase="configuring" if new_appointment else "resuming"
            native_queue_attempt=False
            def before_turn():
                nonlocal phase
                if s.get("profile_user"):
                    self._verify_writer(rpc,j,dispatch_owner)
                    self._confirm_current_login(dispatch_owner)
                if current_policy_stamp is not None:
                    # Never race a grant change that happens during the app-server
                    # resume/readback. Retry from the beginning without reserving
                    # or sending, then apply only the newly approved grant.
                    try:
                        fresh_stamp=permission_fingerprint(*self.watch.permissions(tid,dispatch_owner))
                    except PermissionError:
                        raise
                    except (OSError, sqlite3.Error) as exc:
                        raise LoadInterrupted("Current permission read unavailable before send") from exc
                    if fresh_stamp!=current_policy_stamp:
                        raise LoadInterrupted("Current permission changed during resume")
                if new_appointment:
                    if not isinstance(rpc,Rpc):
                        account=rpc.call("account/rateLimits/read",{}).get("accountId")
                        if not dispatch_owner or account!=dispatch_owner:
                            raise PermissionError("账户已变更")
                    if wanted_section:
                        try:
                            native_sections.confirm_membership(rpc,tid,wanted_section)
                        except native_sections.SectionUnavailable:
                            raise
                        except Exception as exc:
                            raise native_sections.SectionUnavailable("提交前无法复核 Codex 分区") from exc
                if isinstance(rpc,Rpc) or j.get("followup_due") or s.get("profile_user"):
                    from .quota import dispatch_available
                    live=rpc.call("account/rateLimits/read",{"excludeResetCreditDetails":True})
                    if not dispatch_owner or not isinstance(live,dict) or live.get("accountId")!=dispatch_owner:
                        raise WorkspaceError("提交前 Codex 账户已变更或未确认")
                    if not dispatch_available(live,s.get("pool"),dispatch_owner):
                        raise SubmissionPaused
                with s.lock:
                    if expired(j,self.now()):
                        raise DeadlineReached
                    if (self.stop.is_set() or not self.allowed(dispatch_job)
                            or j.get("followup_due") and (self.now()<j["followup_due"] or s.get("pool")!="codex")
                            or j["account"]!=s.get("account")):
                        raise SubmissionPaused
                    if native_defaults:
                        nonce=s.prepare_receipt(jid,tid,j["turn_id"],text,actual_appointment=opts[:2])
                    else:
                        nonce=(s.prepare_receipt(jid,tid,j["turn_id"],text,native_queue=True)
                               if native_queue_attempt else s.prepare_receipt(jid,tid,j["turn_id"],text))
                    phase="sending"
                    self._record_opening_work(j["account"],q["pool"])
                    return nonce
            rpc.before_turn=before_turn
            if j["kind"]=="resume":
                if isinstance(self.watch,Watch):
                    rpc.saved_permissions=saved_permissions
                rpc.network_turn=j["turn_id"] if j["network"] else None
                try:
                    send=self.sessions.send_followup if j.get("followup_due") else self.sessions.resume
                    ref=send(rpc,tid,j["turn_id"],text,*opts)
                except ActiveWriterError as busy:
                    capable=getattr(rpc,"supports_owner_queue",None)
                    enqueue=getattr(self.sessions,"enqueue_resume",None)
                    # This is strictly for an exact server-side writer refusal
                    # before sending a quota-resume, not a transport timeout.
                    if (phase!="resuming" or j["network"] or j.get("followup_due")
                            or not callable(capable) or not capable() or not callable(enqueue)):
                        raise
                    native_queue_attempt=True
                    try:
                        queue_id=enqueue(rpc,tid,j["turn_id"],text,*opts)
                    except ResumeQueueUnavailable:
                        if phase=="resuming":
                            raise busy from None
                        raise
                    except ValueError:
                        if phase=="resuming":
                            latest=self.sessions.inspect_thread(rpc,tid)
                            if (latest.get("thread_id")==tid
                                    and self.external_resume(rpc,dict(j,state="sending"),latest)):
                                return
                        raise
                    if not s.confirm_native_resume_queue(jid,tid,j["turn_id"],queue_id):
                        raise RuntimeError("native queue receipt could not be recorded")
                    self._record_opening_work(j["account"],q["pool"])
                    s.log(f"#{jid} 续作提示词已交给 Codex 原会话队列，等待新轮次回执")
                    self.check_at=0
                    return
            elif new_appointment:
                ref=self.sessions.send_appointment(rpc,tid,text,*opts,inherit_model=not j["model"],inherit_effort=not j["effort"])
            else:
                ref=self.sessions.send_new(rpc,tid,text,*opts)
            phase="sending"
            if ref["thread_id"]!=tid or not ref["turn_id"] or ref["turn_id"]==j["turn_id"]:
                raise ValueError("回执不匹配")
            self._record_opening_work(j["account"],q["pool"])
            s.change(jid,"sending",state="running",turn_id=ref["turn_id"],sent=text,note="已收到运行回执")
            s.log(f"#{jid} 已收到新轮次标识")
            if new_appointment and j["title"]:
                try:
                    self.sessions.name_appointment(rpc,tid,j["title"])
                except Exception:
                    s.log(f"#{jid} 已提交正文，未能同步手填名称；不会因此重发")
            if s.get("wrap_enabled") and (self.snap.get("five_used") or 0)>=100-s.get("wrap_at"):
                try:
                    from .closing import check
                    check(self,self.snap)
                except Exception as exc:
                    s.log("收尾检查未完成 · "+type(exc).__name__)
            self.active=True
            self.check_at=self.now()+15
        except native_sections.SectionUnavailable as exc:
            s.change(jid,"sending",state="pause",note=f"{exc}，正文未发送")
            s.log(f"#{jid} 分区未确认，暂停预约")
        except DeadlineReached:
            s.change(jid,"sending",state="pause",note="已过最迟提交时间，请编辑后重新排队")
            s.log(f"#{jid} 超时暂停，未提交新轮次")
        except (WorkspaceError,QuotaAccountChanged):
            self.wake(force=True)
            if phase=="sending" or s.receipt_status(jid):
                s.change(jid,"sending",state="check",note="提交期间工作区变化，等待原工作区核对回执，不重发")
            else:
                s.change(jid,"sending",state="wait",note="工作区变化，切回后重新核对，正文未发送")
        except SubmissionPaused:
            s.change(jid,"sending",state="wait",note="提交前调度条件发生变化，未发送正文")
        except Exception as exc:
            name=type(exc).__name__
            if phase=="resuming" and j["kind"]=="resume" and isinstance(exc,ActiveWriterError):
                build=(rpc.unverified_owner_queue_build()
                       if isinstance(rpc,Rpc) and not j.get("network") else "")
                deferred=s.defer_active_writer(
                    j,self.now(),ACTIVE_WRITER_RETRY_DELAYS,ACTIVE_WRITER_RETRY_INTERVAL,
                    unverified_build=build)
                if deferred:
                    s.log(f"#{jid} {deferred['note']}")
                    return
            # While loading an existing ID the production adapter cannot send a
            # prompt until before_turn has durably reserved a receipt and moved
            # to "sending". Never infer safety from a timeout after that point.
            before_prompt=phase=="resuming" and isinstance(exc,LoadInterrupted)
            if (safe or before_prompt) and not isinstance(exc,(ValueError,PermissionError)):
                n=j["attempts"]+1
                pause,delay=decision(n,s.get("retry_limit"),False)
                note="提交前重试已达上限，已暂停" if pause else f"提交前失败，第 {n} 次重试将在 {delay} 秒后复核"
                s.change(jid,"sending",state="pause" if pause else "wait",attempts=n,due=self.now()+delay,note=note)
                s.log(f"#{jid} {note} · {name}")
                return
            from .send_note import describe
            note=describe(phase,exc)
            s.change(jid,"sending",state="check",note=note)
            s.log(f"#{jid} {note}")
        finally:
            if self.client is not None and hasattr(self.client,"before_turn"):
                self.client.before_turn=None
                self.client.saved_permissions=None
                self.client.network_turn=None
    def _verify_writer(self,rpc,job,owner):
        if job["account"]!=self.s.get("account") or not owner:
            raise WorkspaceError("工作区已切换，已暂停提交")
        identity=rpc.call("account/read",{"refreshToken":False})
        verify_bound_user(self.s,identity,owner)

    def _confirm_current_login(self,owner):
        # A long-lived writer may still have the old login in memory. A fresh
        # isolated process must agree before the durable send reservation.
        try:
            with self.connection(isolated=True) as check:
                identity=check.call("account/read",{"refreshToken":False})
                route=identity.get("workspaceRouting") if isinstance(identity,dict) else None
                replies=[]
                if not isinstance(route,dict) or not route.get("chatgptAccountId"):
                    replies.append(check.call("account/rateLimits/read",{"excludeResetCreditDetails":True}))
                verify_bound_user(self.s,identity,owner,replies)
        except WorkspaceError:
            raise
        except (OSError,RpcError) as exc:
            raise LoadInterrupted("Current login could not be checked before send") from exc

    def collect_usage(self):
        from .turn_usage import delta
        for key,(job,due,attempts) in list(self.pending_usage.items()):
            if self.now()<due or job.get("account",self.s.get("account"))!=self.s.get("account"):
                continue
            try:
                owner=self.owner
                path=self.watch.rollout(job["thread_id"],owner)
                data=delta(path,key) if path else None
                if data:
                    self.s.record_usage(job,data,verified_owner=owner)
                    del self.pending_usage[key]
                    continue
            except Exception:
                pass
            if attempts>=3:
                del self.pending_usage[key]
                self.s.log(f"#{job['id']} 缺少完整轮次用量，已跳过")
            else:
                self.pending_usage[key]=(job,self.now()+10,attempts+1)
    def runtime_failed(self,j):
        from .outcome import recorded_failure
        tid,turn=j["thread_id"],j["turn_id"]
        evidence=getattr(self.client,"command_state",None)
        if callable(evidence):
            value=evidence(tid,turn)
            if type(value) is bool:
                return value
        if not self.owner or not isinstance(self.watch,Watch):
            return False
        try:
            path=self.watch.rollout(tid,self.owner)
            return bool(path and recorded_failure(path,tid,turn))
        except (OSError,ValueError,RuntimeError,sqlite3.Error):
            return False
    def interrupted_permission(self,j):
        """Capture a newly enrolled CCC-owned turn; never overwrite a prior fingerprint."""
        if (j.get("permission_fingerprint") or j["kind"]!="new"
                or not self.owner or not isinstance(self.watch,Watch)):
            return {}
        from .guard import permission_fingerprint
        try:
            fingerprint=permission_fingerprint(*self.watch.permissions(j["thread_id"],self.owner))
        except (OSError,sqlite3.Error,PermissionError,ValueError,TypeError):
            return {}
        return {"permission_fingerprint":fingerprint} if fingerprint else {}

    def finish(self,j,status,turn):
        if turn and turn==j["turn_id"] and status in ("completed","runtime","failed","quota","network","stopped"):
            self.pending_usage[turn]=(j,self.now(),0)
        if turn!=j["turn_id"]:
            state,note="stop","原会话已产生其他轮次"
        elif j.get("followup_due") and status in ("network","quota"):
            state,note="stop","预约已发送一次；新轮次中断，预约正文不会重发"
        elif status=="network" and self.s.get("network"):
            count=j["attempts"]+1
            pause,delay=decision(count,self.s.get("retry_limit"),True)
            note="网络重试已达上限，已暂停" if pause else f"网络中断，第 {count} 次重试将在 {delay} 秒后复核"
            self.s.change(j["id"],"running",state="pause" if pause else "wait",kind="resume",source=j["thread_id"]+"/"+turn,
                prompt=j["prompt"] if j["kind"]=="resume" else "",network=1,attempts=count,
                due=self.now()+delay,note=note,**self.interrupted_permission(j))
            self.s.log(f"#{j['id']} {note}")
            self.next_read=0
            return
        elif status=="quota":
            if self.s.change(j["id"],"running",state="wait",kind="resume",source=j["thread_id"]+"/"+turn,
                   prompt=j["prompt"] if j["kind"]=="resume" else "",network=0,attempts=0,due=self.now()+65,note="额度中断，等待复核",
                   **self.interrupted_permission(j)):
                self.s.log(f"#{j['id']} 再次等待额度")
            self.next_read=0
            return
        elif status=="runtime" or (status=="completed" and self.runtime_failed(j)):
            state,note="check","轮次已结束，但命令环境未能启动。请在原会话核对结果，不会自动重发。"
        elif status=="completed":
            state,note="done","轮次已结束，成果请在原会话核对"
        elif status=="stopped":
            state,note="stop","任务已停止"
        elif status=="running":
            return
        else:
            state="check"
            note={"context":"上下文已满，需交接","auth":"请检查登录状态","model":"模型不可用",
                  "budget":"会话或项目预算受限","permission":"权限或审批受限",
                  "network":"网络或服务中断，未开启重试"}.get(status,"需核对最新轮次")
        self.s.change(j["id"],"running",state=state,note=note)
        self.s.log(f"#{j['id']} "+note)
        self.next_read=0
    def track(self,j):
        marker=(j["id"],j["turn_id"])
        if marker!=self.retry_turn:
            self.monitor_failures=0
            self.reconnect_at=0
            self.retry_turn=marker
        if self.now()<self.reconnect_at:
            return
        try:
            self.monitor(j)
        except (RpcError,OSError) as exc:
            self.monitor_failures+=1
            delay=(5,15,30,60,120)[min(self.monitor_failures-1,4)]
            self.reconnect_at=self.now()+delay
            self.check_at=self.reconnect_at
            if getattr(self.client,"_failure",None):
                self._release_lane()
            if self.monitor_failures in (1,3,5):
                note=f"暂时无法读取轮次，{delay} 秒后只读复核，不会重发"
                self.s.change(j["id"],"running",note=note)
                self.s.log(f"#{j['id']} {note} · {type(exc).__name__}")
            self.s.report_status(monitor_retry=self.reconnect_at)
            return
        if self.monitor_failures:
            self.s.report_status(monitor_retry=0)
            if not self.missing_count:
                self.s.change(j["id"],"running",note="已恢复轮次跟踪，未重发")
            self.monitor_failures=0
            self.reconnect_at=0
    def turn_still_open(self,j):
        from .outcome import turn_activity
        if not isinstance(self.watch,Watch):
            return False
        if not self.owner:
            return None
        try:
            path=self.watch.rollout(j["thread_id"],self.owner)
            if not path:
                return None
            ongoing,at=turn_activity(path,j["turn_id"],j["thread_id"])
            if ongoing is not True:
                return ongoing
            # Older rollouts sometimes lack event timestamps. File time is a
            # fallback only, never an override for a newer exact-turn event.
            if at is None:
                at=path.stat().st_mtime
            return True if -30<=self.now()-at<=300 else None
        except (OSError,ValueError,RuntimeError,sqlite3.Error):
            return None

    def review_tracking(self,probe,q):
        """Recheck previously accepted, conflicting receipts on the read-only connection."""
        owner=self.owner
        if (not owner or self.s.get("paused") or self.stop.is_set()
                or q.get("account")!=self.s.get("account") or q.get("pool")!=self.s.get("pool")):
            return
        jobs=sorted((j for j in self.s.jobs() if j["state"]=="check"
                    and j.get("submission")=="accepted" and j["note"] in TRACKING_NOTES
                    and j["account"]==q["account"] and j["thread_id"] and j["turn_id"] and j["sent"]),
                    key=lambda j:(j["id"]<=self.tracking_cursor,j["id"]))
        for job in jobs[:3]:
            self.tracking_cursor=job["id"]
            try:
                current=self.sessions.inspect_thread(probe,job["thread_id"])
                if (current.get("thread_id")!=job["thread_id"] or current.get("turn_id")!=job["turn_id"]
                        or current.get("status") not in ("running","completed","runtime","failed","stopped")):
                    continue
                if current["status"]=="stopped" and self.turn_still_open(job) is None:
                    continue
                with self.s.lock:
                    if (self.stop.is_set() or self.owner!=owner or q["pool"]!=self.s.get("pool")
                            or not self.s.restore_tracking(job)):
                        continue
                    lane=self._lanes.get(self._job_lane(job))
                    if lane is not None:
                        lane["check_at"]=0
                self.wake()
            except (ValueError,OSError,RuntimeError):
                continue

    def monitor(self,j):
        rpc=self.connect()
        for _ in range(100):
            evt=rpc.next_event(timeout=0.01)
            if not evt:
                break
            p=evt.get("params") or {}
            turn=p.get("turn") or {}
            if evt.get("method")=="account/rateLimits/updated":
                self.next_read=min(self.next_read,self.s.get("last_probe")+10)
            elif evt.get("method")=="ccc/recheck":
                self.check_at=0
            if evt.get("method")!="turn/completed" or p.get("threadId")!=j["thread_id"] or turn.get("id")!=j["turn_id"]:
                continue
            self.finish(j,_turn_status(turn),turn["id"])
            return
        if getattr(rpc,"_failure",None):
            raise RpcError("Local thread stream ended")
        if self.now()>=getattr(self,"check_at",0):
            self.check_at=self.now()+45
            r=self.sessions.inspect_thread(rpc,j["thread_id"])
            if r["turn_id"]==j["turn_id"] and r["status"]=="stopped":
                still_open=self.turn_still_open(j)
                if still_open:
                    note="重连后仍有未结束的轮次记录，继续跟踪，不会重发"
                    if j["note"]!=note:
                        self.s.change(j["id"],"running",note=note)
                    return
                if still_open is None:
                    self.s.change(j["id"],"running",state="check",note=TRACKING_CONFLICT)
                    self.next_read=min(self.next_read,self.now()+30)
                    return
            if not r["turn_id"] or r["status"] in ("unknown","empty"):
                marker=(j["id"],j["turn_id"])
                self.missing_count=self.missing_count+1 if self.missing_turn==marker else 1
                self.missing_turn=marker
                if self.missing_count<3:
                    self.check_at=self.now()+15
                    self.s.change(j["id"],"running",note="暂未读到已提交的轮次，正在复核，不会重发")
                else:
                    self.s.change(j["id"],"running",state="check",note="连续三次未确认已提交的轮次，请核对原会话")
                    self.s.log(f"#{j['id']} 多次未确认轮次，停止自动跟踪，未重发")
                    self.next_read=0
                return
            if self.missing_turn==(j["id"],j["turn_id"]) and r["status"]=="running":
                self.s.change(j["id"],"running",note="已重新确认执行中")
            self.missing_turn=None
            self.missing_count=0
            self.finish(j,r["status"],r["turn_id"])
    def recover_receipt(self,now,*,exclude_kinds=(),record=None,expected_owner=None):
        from .receipt import find, find_native_queue, Unavailable
        owner=expected_owner or self.owner
        if not owner or self.s.get("paused") or self.stop.is_set():
            return False
        record=record or self.s.pending(now,exclude_kinds=exclude_kinds)
        if not record or record["account"]!=self.s.get("account"):
            return False
        native=bool(record.get("native_queue_intent") or record.get("native_queue_id"))
        interleaved=False
        try:
            with self.connection(isolated=True) as rpc:
                live=rpc.call("account/rateLimits/read",{})
                account=live.get("accountId")
                if self.s.get("profile_user"):
                    verify_bound_user(self.s,rpc.call("account/read",{"refreshToken":False}),owner,[live])
                if account!=owner:
                    if expected_owner is None:
                        self.invalidate_account()
                    else:
                        self.wake(force=True)
                    raise PermissionError("账户已变更")
                if native:
                    try:
                        match=find_native_queue(rpc,record["thread"],record["nonce"],record["previous"],strict=True)
                    except Unavailable:
                        match=None
                    if not match:
                        self.review_native_queue(rpc,record,now,owner=owner)
                        return False
                    turn,interleaved=match.turn_id,match.interleaved
                else:
                    turn=find(rpc,record["thread"],record["nonce"],record["previous"],strict=True)
        except Exception:
            if native:
                self.s.record_native_queue_observation(record,"unavailable",now)
            else:
                self.s.defer_receipt(record,now)
            return False
        with self.s.lock:
            if (self.stop.is_set() or self.s.get("account")!=record["account"]
                    or self.owner!=owner):
                return False
            recovered=(self.s.reconcile(record,turn,now,interleaved=True) if interleaved
                       else self.s.reconcile(record,turn,now))
            if recovered:
                self._record_opening_work(record["account"],self.s.get("pool"))
        if recovered:
            note=("原会话先出现其他轮次；已核对随后出现的 CCC 回执，未重发" if interleaved
                  else "已找回提交回执，未重发")
            self.s.log(f"#{record['job']} "+note)
            lane=self._lanes.get(self._job_lane({**record,"id":record["job"]}))
            if lane is not None:
                lane["check_at"]=0
            return True
        return False

    def _begin_receipt_checks(self,now,running):
        if not self.owner or self.stop.is_set() or self.s.get("paused"):
            return
        with self.s.lock:
            for _ in range(2):
                excluded=set(self._receipt_threads)
                record=self.s.pending(now,exclude_kinds=excluded)
                if not record:
                    return
                kind=record["kind"]
                worker=threading.Thread(target=self._receipt_worker,args=(kind,record,now,self.owner),
                                        name=f"CCC {kind} receipt",daemon=True)
                self._receipt_threads[kind]=worker
                try:
                    worker.start()
                except BaseException:
                    self._receipt_threads.pop(kind,None)
                    raise

    def _receipt_worker(self,kind,record,now,owner):
        try:
            self.recover_receipt(now,record=record,expected_owner=owner)
        except Exception:
            self.s.defer_receipt(record,now)
        finally:
            with self.s.lock:
                self._receipt_threads.pop(kind,None)
            self.wake()

    def review_native_queue(self,rpc,record,now,*,owner=None):
        owner=owner or self.owner
        status,queue_id=owner_queue.locate(rpc,record)
        if status=="queued":
            observed=self.sessions.inspect_thread(rpc,record["thread"])
            if (observed.get("thread_id")==record["thread"]
                    and observed.get("status") in ("running","completed","runtime","stopped","failed","quota",
                                                   "network","budget","auth","permission","model","context")
                    and owner_queue.confirmed_successor(rpc,record["thread"],record["previous"],observed.get("turn_id"))
                    and self.owner==owner and record["account"]==self.s.get("account")
                    and not self.s.get("paused") and not self.stop.is_set()):
                # Now a different turn is confirmed ahead of the old quota turn,
                # and our exact nonce is still in the queue. Never delete other items.
                try:
                    if owner_queue.withdraw(rpc,record,queue_id,owner):
                        self.s.retire_withdrawn_native_queue(record,now)
                        return
                except (ValueError,OSError,RuntimeError):
                    pass
                status="withdrawal_uncertain"
        self.s.record_native_queue_observation(record,status,now)
    def _scan_due(self,owner,account,now):
        if self.stop.is_set() or self.owner!=owner or self.s.get("account")!=account:
            return
        try:
            hint=self.s.get("resume_probe")
            recovered=(isinstance(hint,dict) and hint.get("account")==account
                       and hint.get("pool")==self.s.get("pool") and isinstance(hint.get("until"),(int,float))
                       and now<hint["until"]<=now+300)
            self.watch.scan(self.s,owner,account,rpc_factory=lambda:self.connection(isolated=True),
                            now=int(now),recovered_quota=recovered)
            self.s.report_status(scan=self.now(),scan_failed=False)
        except Exception as exc:
            self.s.report_status(scan_failed=True)
            if now-self.last_scan_error>600:
                self.s.log("本机会话索引不可用 · "+type(exc).__name__)
                self.last_scan_error=now

    def step(self):
        if self.stop.is_set():
            return 0
        now=self.now()
        self._check_desktop(now)
        if self.s.get("timer"):
            self._check_luna()
        if self.s.resume_if_due(now):
            self.next_read=0
        self.s.expire_waits(now)
        if self.owner and isinstance(self.watch,Watch):
            selected=self.s.get("following")
            if selected!=self.following or (selected and now>=self.next_follow):
                self.following=selected
                self.next_follow=now+30
                try:
                    from .follow import collect
                    collect(self.s,self.watch,self.owner,now)
                except Exception as exc:
                    self.next_follow=now+120
                    self.s.log("跟踪暂时不可用 · "+type(exc).__name__)
        if self.owner and now>=self.next_context and isinstance(self.watch,Watch):
            self.next_context=now+45
            try:
                self.watch.contexts(self.s,self.owner,now)
            except Exception as exc:
                self.next_context=now+600
                self.s.log("上下文状态暂不可用 · "+type(exc).__name__)
        if self.owner and now>=self.next_metrics and (self.s.get("measure_agents") or self.s.get("collect_users")) and isinstance(self.watch,Watch):
            self.next_metrics=now+90
            try:
                self.watch.agents(self.s,self.owner)
            except Exception as exc:
                self.s.log("用量同步暂不可用 · "+type(exc).__name__)
        if self.pending_usage:
            self.collect_usage()
        if self.owner and self.s.get("recovery") and now>=self.next_scan:
            self.next_scan=now+25
            if self._async_jobs:
                self._start_maintenance("中断会话发现",self._scan_due,self.owner,self.s.get("account"),now)
            else:
                self._scan_due(self.owner,self.s.get("account"),now)
        jobs=self.s.current_jobs()
        running=[j for j in jobs if j["state"]=="running"]
        self.active=bool(running)
        if self._opening_thread is None:
            self._poll_opening()
        if not self.owner and (running or self.s.pending(now)):
            if self.retry and now<self.next_read and not self.refresh.is_set():
                return min(15,max(.25,self.next_read-now))
            with self.connection(isolated=True) as rpc:
                self.probe(rpc)
            jobs=self.s.current_jobs()
            running=[j for j in jobs if j["state"]=="running"]
        if self._async_receipts:
            self._begin_receipt_checks(now,running)
        elif self.recover_receipt(now):
            jobs=self.s.current_jobs()
        tracked=False
        active_turns={(j["id"],j["turn_id"]) for j in jobs if j["state"]=="running"}
        for key in set(self._turn_monitors)-active_turns:
            self._turn_monitors.pop(key,None)
        live={}
        for j in jobs:
            if j["state"]=="running":
                live.setdefault(self._job_lane(j),[]).append(j)
        with self.s.lock:
            lanes=tuple(dict.fromkeys((*live,*self._lanes)))
        for kind in lanes:
            if kind in self._job_workers:
                continue
            with self.use_lane(kind):
                current=live.get(kind)
                if current:
                    if self._async_jobs:
                        if now>=self._lanes[kind].get("poll_at",0):
                            self._lanes[kind]["poll_at"]=now+2
                            self._start_job_worker(kind,self._watch_lane,current)
                    else:
                        tracked=True
                        self._watch_lane(current)
                else:
                    self._retire_idle_lane(kind)
        if tracked:
            jobs=self.s.current_jobs()
        self.active=any(j["state"] in ("running","sending") for j in jobs)
        if self.refresh.is_set():
            self.refresh.clear()
            self.next_catalog=0
            self.next_sections=0
            self.next_read=0
        index={j["id"]:j for j in jobs}
        busy,claimed=_admission(jobs)
        with self.s.lock:
            busy.update(self._submitting)
        due=any(j["kind"] not in busy and j["thread_id"] not in claimed
                and self._job_lane(j) not in self._job_workers and self.eligible(j,index) for j in jobs)
        # A concurrent main probe may have overwritten next_read after the
        # dedicated preflight deferred. Consume its wake deadline once; keep
        # other lanes independent and do not force immediate re-polls forever.
        with self.s.lock:
            retry_due=self._opening_retry_due
            if retry_due is not None and self._opening_thread is None:
                if not self.stop.is_set() and self.s.get("timer") and not self.s.get("paused"):
                    self.next_read=min(self.next_read,retry_due)
                if now>=retry_due:
                    self._opening_retry_due=None
        if now>=self.next_read or (due and not self.retry and self.snap.get("state") in ("active","idle")):
            with self.connection(isolated=True) as rpc:
                self.schedule(rpc)
        delay=max(1,min(30,self.next_read-self.now()))
        if self.owner and isinstance(self.watch,Watch) and self.s.get("recovery") and self.next_scan==0:
            delay=min(delay,.25)
        future=[j['due'] for j in jobs if j['state']=='wait' and j['due']>self.now() and self.allowed(j,index)]
        future.extend(j["deadline"] for j in jobs if j["state"]=="wait" and j["deadline"]>self.now())
        end=self.s.get("pause_until")
        if end and self.s.get("paused"):
            future.append(end)
        if future:
            delay=min(delay,max(.25,min(future)-self.now()))
        if self.s.backfill.status()[0]:
            owner=self.owner if self.snap.get("account")==self.s.get("account") else None
            if self.s.backfill.step(self.s,self.watch,owner):
                delay=min(.35,delay)
        if self._luna_gate is not None and self.s.get("timer"):
            delay=min(delay,10)
        return min(2,delay) if (self.active or self._opening_work is not None) else delay
    def run(self):
        self._async_jobs=True
        try:
            while not self.stop.is_set():
                self.woken.clear()
                try:
                    delay=self.step()
                    self.s.report_status(tick=self.now(),probe_errors=self.retry)
                except Exception as exc:
                    self.retry+=1
                    self.s.report_status(tick=self.now(),probe_errors=self.retry)
                    delay=probe_delay(self.retry,exc)
                    self.next_read=self.now()+delay
                    self.snap={}
                    self.s.report_status(quota_unavailable=True)
                    self._probe_notice(exc)
                    for kind in tuple(self._lanes):
                        if kind in self._job_workers:
                            continue
                        with self.use_lane(kind):
                            if getattr(self.client,"_failure",None):
                                if self._desktop!="closed":
                                    self.s.log("后台连接已断开，将重新读取原会话状态，不重复提交")
                                self._release_lane()
                                self.check_at=0
                    self.s.set(quota={"state":"unknown"})
                    if self.active:
                        # Keep the current turn observable when an unrelated poll fails.
                        delay=min(delay,2 if self.owner and not isinstance(exc,PermissionError) else 45)
                        if not self.owner:
                            self.next_read=self.now()+delay
                if not self.stop.is_set():
                    if self._presence_reader is not None:
                        # Observe reopen promptly even during long RPC backoff;
                        # next_read still controls the actual authenticated request.
                        delay=min(delay,max(.25,self._presence_due-self.now()))
                    self.woken.wait(delay)
        finally:
            self.s.report_status(stopped=True)
            self.release()
