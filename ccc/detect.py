"""Read only the last relevant event of recently changed desktop conversations."""
import json
import math
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from .paths import same_path
from . import rollout_identity

_RECENT_OFFICIAL_SECONDS = 30 * 60
_RECOVERY_OFFICIAL_SECONDS = 6 * 60 * 60

def epoch(v):
    return type(v) is int and 946684800<=v<4102444800

def candidate(file, since, network_since=None, details=False, include_window=False, *, scope_marks=None):
    from .sessions import _error_code,failure_kind
    with file.open("rb") as f:
        f.seek(max(0,os.fstat(f.fileno()).st_size-262144))
        if f.tell():
            f.readline()
        block=f.read(262144)
    if not network_since and b"usage_limit_exceeded" not in block and b"usageLimitExceeded" not in block:
        return
    end=None
    buckets={}
    for raw in reversed(block.splitlines()):
        if (b'"event_msg"' not in raw and b'"response_item"' not in raw
                and (scope_marks is None or b'"turn_context"' not in raw)):
            continue
        try:
            evt=json.loads(raw)
        except (ValueError,UnicodeError):
            return
        if not isinstance(evt,dict):
            return
        p=evt.get("payload")
        if not isinstance(p,dict):
            return
        if evt.get("type")=="response_item" and end is None and p.get("role")=="user":
            return
        if (scope_marks is not None and end and evt.get("type")=="turn_context"
                and p.get("turn_id") not in (None,end.get("turn_id"))):
            break
        if evt.get("type")!="event_msg":
            continue
        kind=p.get("type")
        if end is None:
            if kind in ("turn_aborted","task_started","user_message"):
                return
            if kind!="task_complete":
                continue
            error=p.get("error")
            if not isinstance(error,dict):
                return
            reason=failure_kind(_error_code(error))
            network=reason=="network"
            if network and network_since:
                since=max(since,network_since)
            elif reason!="quota":
                return
            if (not isinstance(p.get("turn_id"),str) or not p["turn_id"].strip()
                    or not epoch(p.get("completed_at")) or p["completed_at"]<since):
                return
            end=p
        elif kind in ("task_complete","task_started","turn_aborted"):
            break
        elif kind=="token_count" and (lim:=p.get("rate_limits")):
            if not isinstance(lim,dict):
                continue
            if scope_marks is not None and lim.get("limit_id")=="codex":
                from .usage_scope import fingerprint,MAX_SIGNATURES
                mark=fingerprint(lim)
                if len(scope_marks)<=MAX_SIGNATURES:
                    scope_marks.add(mark)
            key=lim.get("limit_id")
            if isinstance(key,str) and key and (lim.get("primary") or lim.get("secondary")):
                buckets.setdefault(key,lim)
    if end:
        earliest = end["completed_at"] + 60
        due, window = (earliest, None) if network else _quota_schedule(buckets, end["completed_at"])
        result = (end["turn_id"], due)
        if include_window:
            return result + (network, window, earliest)
        return result+(network,) if details else result

class Watch:
    def __init__(self,home=None):
        self.home=Path(home or os.getenv("CODEX_HOME") or Path.home()/".codex").resolve()
        self.seen={}
        self.measured={}
        self.usage_cursors={}
        self.metrics_owner=None
        self.profile_user=""
        self.metrics_cursor=None
        self.follow_cache={}
        self.context_cache={}
        self.official_checked={}
        self.official_retry_at=0
    def session_file(self,raw,tid,*,archived=False):
        """Resolve Windows drive prefixes before enforcing the sessions boundary."""
        if not raw or not tid:
            return None
        def local_path(value):
            text=os.fspath(value)
            if os.name=="nt" and text.startswith("\\\\?\\"):
                tail=text[4:]
                if len(tail)<3 or tail[1:3]!=":\\" or not tail[0].isalpha():
                    raise ValueError("Unsupported device path")
                text=tail
            return Path(text).resolve(strict=True)
        try:
            path=local_path(raw)
            home=local_path(self.home)
            roots=("sessions","archived_sessions") if archived is None else (
                "archived_sessions" if archived else "sessions",
            )
            for name in roots:
                try:
                    root=local_path(home/name)
                except (OSError,ValueError,TypeError,RuntimeError):
                    continue
                if root.parent!=home:
                    continue
                if (path.is_relative_to(root) and rollout_identity.matches(path.name,tid,".jsonl")
                        and path.is_file() and path.samefile(raw) and rollout_identity.verified(self,path,tid)):
                    return path
        except (OSError,ValueError,TypeError,RuntimeError):
            pass
        return None
    def contexts(self,store,owner,now):
        from .context_read import read
        if not owner:
            store.publish_context([])
            return
        with closing(sqlite3.connect((self.home/"state_5.sqlite").as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            rows=db.execute("""select id,name,model,updated_at,rollout_path from threads
                where creator_account_id=? and archived=0 and updated_at>=?
                and (thread_source is null or thread_source in ('subagent','agent_created_thread','user'))
                order by updated_at desc limit 24""",(owner,int(now)-86400)).fetchall()
        latest={}
        budget=4
        for tid,title,model,ts,raw in rows:
            if not raw or not model:
                continue
            try:
                path=self.session_file(raw,tid)
                if path is None:
                    continue
                stamp=path.stat().st_mtime_ns
                cached=self.context_cache.get(tid)
                if cached and stamp==cached[0]:
                    latest[tid]=cached
                elif budget:
                    budget-=1
                    values=read(path)
                    latest[tid]=(stamp,dict(values,thread_id=tid,model=model,ts=ts,
                        title=title or "会话 "+tid[-8:]))
            except (ValueError,OSError):
                continue
        self.context_cache=latest
        store.publish_context([item[1] for item in latest.values()])
    def agents(self,store,owner):
        """Bound reads per pass. Persist only IDs and counters, never prompt content."""
        from .turn_usage import UsageCursor
        since=store.get("metrics_since")
        if not owner or not since:
            return
        if self.metrics_owner!=owner:
            self.metrics_owner=owner
            self.usage_cursors.clear()
            self.measured.clear()
            self.metrics_cursor=None
        users=int(store.get("collect_users"))
        agents=int(store.get("measure_agents"))
        user_since=store.get("users_since") or since
        with closing(sqlite3.connect((self.home/"state_5.sqlite").as_uri()+"?mode=ro",uri=True,timeout=1)) as conn:
            from .metric_scope import scope
            clause,params=scope(conn,store,owner)
            try:
                names={tid:name[:160] for tid,name in conn.execute(
                    f"select id,name from threads where {clause} and name is not null",params)
                    if isinstance(name,str) and name.strip()}
                families=dict(conn.execute("""select e.child_thread_id,e.parent_thread_id
                    from thread_spawn_edges e join threads c on e.child_thread_id=c.id
                    join threads p on e.parent_thread_id=p.id
                    where c.creator_account_id=? and p.creator_account_id=? and c.thread_source='subagent'""",
                    (owner,owner)))
            except sqlite3.OperationalError:
                names,families={},{}
            with store.lock:
                store.titles,store.families=names,families
            columns={row[1] for row in conn.execute("pragma table_info(threads)")}
            archived_expr="archived" if "archived" in columns else "NULL"
            rows=conn.execute(f"""select id,thread_source,updated_at_ms,rollout_path,model,{archived_expr},creator_account_id
                from threads where {clause} and updated_at>=?
                and ((? and thread_source in ('subagent','agent_created_thread'))
                    or (? and (thread_source is null or thread_source='user')))
                order by updated_at desc limit 250""",(*params,min(since,user_since),agents,users)).fetchall()
        # Do not let four continuously active threads starve all other workers.
        first=next((i+1 for i,r in enumerate(rows) if r[0]==self.metrics_cursor),0)
        rows=rows[first:]+rows[:first]
        remaining=4
        for tid,kind,stamp,raw,model,archived,created_in in rows:
            start=user_since if kind in (None,"user") else since
            if not raw or not model or self.measured.get(tid)==(stamp,start):
                continue
            if not remaining:
                break
            remaining-=1
            self.metrics_cursor=tid
            file=self.session_file(raw,tid,archived=None if archived is None else bool(archived))
            if file is None:
                continue
            try:
                entry=self.usage_cursors.get(tid)
                if entry is None or entry[0]!=start:
                    cursor=UsageCursor(include_recorded=True)
                    self.usage_cursors[tid]=(start,cursor)
                else:
                    cursor=entry[1]
                batch,done=cursor.advance(file)
            except OSError:
                continue
            from .backfill import source
            role=source(kind,model)
            with store.lock:
                option="collect_users" if kind in (None,"user") else "measure_agents"
                if not store.get(option) or store.get("metrics_since")!=since:
                    return
                eligible={turn:data for turn,data in batch.items()
                          if data.get("completed_at",-1)>=start}
                if eligible:
                    store.record_batch(tid,model,role,eligible,verified_owner=created_in)
                if done:
                    self.measured[tid]=(stamp,start)
                else:
                    self.measured.pop(tid,None)
    def rollout(self,tid,owner):
        with closing(sqlite3.connect((self.home/"state_5.sqlite").as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            columns={item[1] for item in db.execute("pragma table_info(threads)")}
            archived_expr="archived" if "archived" in columns else "NULL"
            row=db.execute(f"select rollout_path,{archived_expr} from threads where id=? and creator_account_id=?",
                           (tid,owner)).fetchone()
        if row and row[0]:
            archived=None if row[1] is None else bool(row[1])
            return self.session_file(row[0],tid,archived=archived)
    def busy(self,job,owner,now):
        from .conflict import active,same_dir
        if not owner:
            return "账户尚未核实"
        with closing(sqlite3.connect((self.home/"state_5.sqlite").as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            rows=db.execute("""select id,cwd,rollout_path from threads where creator_account_id=?
                and archived=0 and updated_at>=? and id<>? and (thread_source is null or thread_source!='guardian_review')
                order by updated_at desc""",(owner,int(now)-1800,job["thread_id"])).fetchall()
        checked=0
        for tid,cwd,raw in rows:
            if not raw or not same_dir(cwd,job["cwd"]):
                continue
            path=self.session_file(raw,tid)
            if path is None:
                continue
            if active(path,now) is True:
                return "同一目录有活跃会话 "+tid[-8:]
            checked+=1
            if checked>=16:
                break
        return ""
    def permissions(self,tid,owner):
        with closing(sqlite3.connect((self.home/"state_5.sqlite").as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            creator="creator_user_id" if self.profile_user else "NULL"
            row=db.execute(f"select sandbox_policy,approval_mode,{creator} from threads where id=? and creator_account_id=? and archived=0",(tid,owner)).fetchone()
        if self.profile_user and row:
            from .workspaces import user_key
            if user_key(row[2])!=self.profile_user:
                raise PermissionError("无法确认原会话的登录用户")
        row=row[:2] if row else None
        if not row or not all(row):
            raise PermissionError("会话不属于当前账户或缺少权限记录")
        return row
    def scan(self,store,owner,account,rpc_factory=None,now=None,*,recovered_quota=False):
        since=store.get("since")
        network_since=store.get("network_since") if store.get("network") else None
        if not since or not owner or not account or not store.get("recovery"):
            return
        now=int(time.time() if now is None else now)
        from .guard import permission_fingerprint

        def fingerprint(policy, approval):
            try:
                return permission_fingerprint(policy, approval)
            except (ValueError, PermissionError, TypeError):
                return None

        def recovery_allows(tid, model):
            # Engine supplies this only with a fresh, observed blocked-to-
            # available reading on this same account and pool. Ordinary
            # all-thread recovery follows the same filters as live detection.
            from .catalog import model_route
            return (recovered_quota is True and store.get("recovery")
                    and store.get("account")==account and store.get("pool")=="codex"
                    and model_route(model)=="native"
                    and not store.excluded(dict(kind="resume",thread_id=tid,model=model)))

        def official_owner(rpc):
            # Check identity on the connection that supplies the exact turn,
            # not just the distinct polling session used by Engine.probe.
            try:
                info=rpc.call("account/rateLimits/read",{"excludeResetCreditDetails":True})
                return isinstance(info,dict) and info.get("accountId")==owner
            except Exception:
                return False

        db=self.home/"state_5.sqlite"
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=1)) as conn:
            columns={row[1] for row in conn.execute("pragma table_info(threads)")}
            evidence=("sandbox_policy,approval_mode"
                      if {"sandbox_policy","approval_mode"} <= columns else "NULL,NULL")
            creator="creator_user_id" if "creator_user_id" in columns else "NULL"
            rows=conn.execute(f"""select id,rollout_path,cwd,model,reasoning_effort,updated_at_ms,name,updated_at,{evidence},{creator}
            from threads where archived=0 and source='vscode' and model_provider='openai'
            and creator_account_id=? and updated_at>=? and thread_source in ('user','agent_created_thread')
            and model like 'gpt-%' order by updated_at desc""",(owner,int(since))).fetchall()
        active={}
        fallback=[]
        from .workspaces import user_key
        for tid,raw,cwd,model,effort,stamp,title,updated,policy,approval,user in rows:
            if self.profile_user and user_key(user)!=self.profile_user:
                continue
            if not raw or not cwd or not effort:
                continue
            if store.excluded(dict(kind="resume",thread_id=tid,model=model)):
                continue
            file=self.session_file(raw,tid)
            if file is None:
                continue
            try:
                signature=fingerprint(policy,approval)
                key=(stamp,file.stat().st_size,since,network_since,signature)
                retry_due=(rpc_factory and now>=self.official_retry_at
                           and now-self.official_checked.get(tid,0)>=300)
                result=None
                if self.seen.get(tid)!=key or retry_due:
                    dual=bool(rollout_identity.dual(file.name))
                    marks=set() if dual else None
                    result=candidate(file,since,network_since,include_window=True,scope_marks=marks)
                    if result:
                        turn,due,network,window,earliest=result
                        # A multi-session file may outlive the workspace in which it was
                        # created. Keep the native owner checks and never reroute a job
                        # using accounting evidence. An ambiguous/newly parsed turn waits.
                        if dual and not store.scope_permits_observation(tid,turn,account,marks):
                            continue
                        jid=store.add(title or "原会话 "+tid[-8:],"",cwd,model,effort,thread_id=tid,
                                      turn_id=turn,due=due,account=account,network=network,
                                      quota_hint=(window,earliest) if window else None,
                                      permission_fingerprint=signature)
                        if jid:
                            store.log(("已记录网络中断" if network else "已记录额度中断")+f" #{jid}")
                    if not result:
                        quota_ids,local_turn_ids,user_action,local_suspect=_local_fallback_evidence(file)
                        age=(now-updated if isinstance(updated,(int,float)) and since<=updated<=now
                             else None)
                        recent=age is not None and age<=_RECENT_OFFICIAL_SECONDS
                        # An older thin log cannot prove quota or be searched by
                        # account alone. Fresh recovery and one exact local turn
                        # marker are both required, even in all-thread mode.
                        exact_turn=(next(iter(local_turn_ids)) if age is not None
                                    and _RECENT_OFFICIAL_SECONDS<age<=_RECOVERY_OFFICIAL_SECONDS
                                    and len(local_turn_ids)==1 and recovery_allows(tid,model)
                                    else None)
                        if (rpc_factory and (quota_ids or local_suspect or recovered_quota)
                                and (recent or exact_turn is not None)
                                and now>=self.official_retry_at
                                and now-self.official_checked.get(tid,0)>=300):
                            fallback.append((tid,title,cwd,model,effort,updated,file,key,quota_ids,
                                             local_turn_ids,user_action,signature,exact_turn))
                active[tid]=key
            except (OSError,ValueError,TypeError,AttributeError):
                continue
        self.seen=active
        self.official_checked={tid:at for tid,at in self.official_checked.items() if now-at<86400}
        if not fallback or now<self.official_retry_at:
            return
        # Inspect at most two recent, suspicious candidates per scan; all reads are
        # official, read-only, and use the already selected scheduler executable.
        try:
            from .sessions import _read_latest, _error_code, failure_kind, _turn_status
            checked=0
            with rpc_factory() as rpc:
                for tid,title,cwd,model,effort,updated,file,key,quota_ids,local_turn_ids,user_action,signature,exact_turn in fallback:
                    if checked>=2:
                        break
                    checked+=1
                    if exact_turn is not None and not official_owner(rpc):
                        continue
                    if exact_turn is None:
                        self.official_checked[tid]=now
                    thread,latest=_read_latest(rpc,tid)
                    if exact_turn is not None:
                        if not official_owner(rpc):
                            continue
                        self.official_checked[tid]=now
                    if not isinstance(thread,dict) or thread.get("id")!=tid or not isinstance(latest,dict):
                        continue
                    if (thread.get("modelProvider") not in (None,"openai")
                            or thread.get("modelProvider")=="openai" and thread.get("model") not in (None,model)
                            or (thread.get("cwd") not in (None,cwd) and not same_path(thread.get("cwd"),cwd))):
                        continue
                    error=latest.get("error")
                    code=_error_code(error) if isinstance(error,dict) else None
                    turn=latest.get("id")
                    if (failure_kind(code)!="quota" or _turn_status(latest)!="quota"
                            or not isinstance(turn,str)
                            or (turn in quota_ids and (local_turn_ids or user_action))
                            or (user_action and not local_turn_ids)):
                        continue
                    if not turn.strip():
                        continue
                    if (rollout_identity.dual(file.name) and not store.scope_permits_observation(
                            tid,turn,account,_target_marks(file,turn))):
                        continue
                    if exact_turn is not None:
                        if turn!=exact_turn:
                            continue
                        _quota_again,local_again,_user_again,_suspect_again=_local_fallback_evidence(file)
                        if local_again!={exact_turn}:
                            continue
                    # Recheck user filters under the same lock as insertion.
                    # Wake-time account confirmation is not dispatch permission;
                    # Engine still independently verifies the exact failed turn.
                    with store.lock:
                        if exact_turn is not None and not recovery_allows(tid,model):
                            continue
                        jid=store.add(title or "原会话 "+tid[-8:],"",cwd,model,effort,
                                      thread_id=tid,turn_id=turn,due=now+60,account=account,
                                      network=False,permission_fingerprint=signature)
                    if jid:
                        store.log(f"已通过官方最新轮次只读核验额度中断 #{jid}")
        except Exception:
            self.official_retry_at=now+300

def _target_marks(file,turn):
    """Read only this exact terminal/active turn in the bounded latest tail.
    Used as a veto alongside independent native owner, latest-turn and job checks.
    A thin log with neither the matching boundary nor local counters is not proof.
    """
    from .usage_scope import fingerprint,MAX_SIGNATURES
    with file.open("rb") as stream:
        stream.seek(max(0,os.fstat(stream.fileno()).st_size-262144))
        if stream.tell():
            stream.readline()
        lines=stream.read(262144).splitlines()
    marks=set()
    matched=False
    for line in reversed(lines):
        if b'"event_msg"' not in line and b'"turn_context"' not in line:
            continue
        try:
            e=json.loads(line)
        except (ValueError,RecursionError):
            break
        if not isinstance(e,dict) or not isinstance(p:=e.get("payload"),dict):
            continue
        typ=e.get("type")
        k=p.get("type") if typ=="event_msg" else typ
        if k in ("task_complete","turn_aborted","task_started","turn_context"):
            if p.get("turn_id")!=turn:
                break
            matched=True
            if k=="task_started":
                break
        elif k=="token_count":
            lim=p.get("rate_limits")
            if isinstance(lim,dict) and lim.get("limit_id")=="codex":
                marks.add(fingerprint(lim))
                if len(marks)>MAX_SIGNATURES:
                    return set()
    return marks if matched else set()

def _quota_schedule(snapshots, finished):
    """Treat rollout usage as a schedule hint, never as dispatch authorization."""
    def observe(pool, period, raw):
        if not isinstance(raw, dict):
            return None
        percent, deadline = raw.get("used_percent"), raw.get("resets_at")
        if type(percent) not in (int, float) or percent < 0:
            return None
        if isinstance(percent, float) and not math.isfinite(percent):
            return None
        if not epoch(deadline) or deadline < finished:
            return None
        minutes=raw.get("window_minutes",raw.get("window_duration_mins"))
        if minutes is not None:
            period={300:"primary",10080:"secondary"}.get(minutes) if type(minutes) is int else None
        return pool, period, percent, deadline

    observations = [
        observation
        for pool, periods in snapshots.items()
        for period in ("primary", "secondary")
        if (observation := observe(pool, period, periods.get(period))) is not None
    ]
    exhausted = [sample for sample in observations if sample[2] >= 100]
    if exhausted:
        next_check = max(sample[3] for sample in exhausted)
        # A live reading may only replace one unambiguous Codex limit.
        if set(snapshots) == {"codex"} and all(sample[1] for sample in exhausted):
            if {sample[1] for sample in exhausted}=={"primary","secondary"}:
                return next_check, "both"
            return next_check, "five" if exhausted[0][1] == "primary" else "week"
        return next_check, None
    if set(snapshots) == {"codex"}:
        for _, period, percent, deadline in observations:
            if period == "primary" and 90 <= percent < 100:
                return deadline, "five"
    return finished + 60, None


def _local_fallback_evidence(file):
    """Bounded hints for official-only recovery; hints never establish a failure."""
    found=set()
    local_turn_ids=set()
    user_action=False
    suspect=False
    try:
        with file.open("rb") as stream:
            stream.seek(max(0,os.fstat(stream.fileno()).st_size-262144))
            if stream.tell():
                stream.readline()
            block=stream.read(262144)
        lines=block.splitlines()
        if block and not block.endswith((b"\n",b"\r")):
            try:
                json.loads(lines[-1])
            except (ValueError,UnicodeError,IndexError):
                suspect=True
        for raw in lines:
            if b'"event_msg"' not in raw and b'"response_item"' not in raw:
                continue
            try:
                evt=json.loads(raw)
                payload=evt.get("payload") if isinstance(evt,dict) else None
                if not isinstance(payload,dict):
                    continue
                kind=payload.get("type")
                if evt.get("type")=="response_item" and payload.get("role")=="user":
                    user_action=True
                    local_turn_ids.clear()
                    suspect=True
                if kind=="user_message":
                    user_action=True
                    local_turn_ids.clear()
                    suspect=True
                if kind in ("task_started","turn_started"):
                    suspect=True
                    local_turn=payload.get("turn_id",payload.get("turnId"))
                    if isinstance(local_turn,str) and local_turn.strip():
                        local_turn_ids={local_turn}
                if kind=="task_complete":
                    user_action=False
                    local_turn_ids.clear()
                error=payload.get("error")
                if evt.get("type")=="event_msg" and kind=="task_complete" and isinstance(error,dict):
                    from .sessions import _error_code,failure_kind
                    if failure_kind(_error_code(error))=="quota":
                        turn=payload.get("turn_id")
                        if isinstance(turn,str) and turn.strip():
                            found.add(turn)
            except (ValueError,UnicodeError,AttributeError):
                suspect=True
    except OSError:
        return set(),set(),False,False
    return found,local_turn_ids,user_action,suspect
