"""Small transactional queue. One instance owns dispatch, UI shares this store."""
import json
from math import isfinite
from collections import deque
from hashlib import sha256
import re
import sqlite3
import threading
import uuid
import time
from pathlib import Path

DEFAULT = "主人暂离。请按原有要求和原有授权从中断处继续，避免重复，完成并验证后汇报。已完成则直接汇报，不可避免需本人介入时保留进度并说明原因。"
_USAGE_KEYS=("input_tokens","cached_input_tokens","output_tokens","reasoning_output_tokens","total_tokens")
_ACCOUNT_KEY=re.compile(r"[0-9a-fA-F]{16}")
MAX_ACTIVE_WRITER_RETRIES=2_147_483_647
TRACKING_CONFLICT = "已收到轮次回执，暂未确认结束状态，将只读复查，不会重发"
TRACKING_NOTES = (TRACKING_CONFLICT, "本机记录与会话状态不一致，请核对原会话")
STATES = dict(wait="等待", pause="已暂停", sending="正在提交", running="执行中",
              check="需核对", done="本轮已结束", cancel="已取消", stop="已停止")
from .closing import PROMPT
DEFAULTS = dict(wrap_enabled=True, wrap_at=5, wrap_prompt=PROMPT, collect_users=True, users_since=0, timer=False, recovery=False, queue=False, paused=False, pause_until=0, template=DEFAULT,
                since=0, account="", profile_user="", last_anchor={}, pool="codex", quota={}, last_probe=0,
                resume_probe={},
                measure_agents=True,metrics_since=0,reserves={},catalog={},catalog_at=0,
                catalog_web={},catalog_labels={},catalog_default="",catalog_configured={},catalog_account="",presets={},handoffs={},avoid_busy=False,
                skip_threads=[],skip_models=[],network=False,network_since=0,notifications=False,following={},retry_limit=0,
                only_listed=False,allow_threads=[],appointment_default_cwd="")
class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.alerts=deque(maxlen=24)
        self.path=path
        self.titles={}
        self.families={}
        self.context_data=[]
        self._native_sections=("",None)
        self.activity={}
        from .backfill import Backfill
        self.backfill=Backfill()
        self.diagnostics={"start":int(time.time())}
        self.next_probe=0
        from .backup import before_upgrade
        self.upgrade_copy=before_upgrade(path)
        try:
            self._init_db(path)
        except BaseException:
            if hasattr(self,"db"):
                self.db.close()
            raise
    def context_rows(self):
        with self.lock:
            return [dict(row) for row in self.context_data]
    def publish_native_sections(self,owner,rows):
        with self.lock:
            self._native_sections=(owner,None if rows is None else dict(rows))
    def native_section_rows(self):
        with self.lock:
            owner,rows=self._native_sections
            return dict(rows) if owner and owner==self.get("account") and rows is not None else None
    def report_status(self,**values):
        with self.lock:
            self.diagnostics.update(values)
    def publish_context(self,rows):
        with self.lock:
            self.context_data=list(rows)
    def _init_db(self,path):
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS cfg(k TEXT PRIMARY KEY,v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs(
          id INTEGER PRIMARY KEY, kind TEXT, title TEXT, prompt TEXT, cwd TEXT, model TEXT,
          effort TEXT, account TEXT, thread_id TEXT DEFAULT '', turn_id TEXT DEFAULT '',
          source TEXT UNIQUE, state TEXT, pos INTEGER, due REAL, note TEXT DEFAULT '', hidden_at INTEGER NOT NULL DEFAULT 0,
          sent TEXT DEFAULT '', attempts INTEGER DEFAULT 0, writer_retries INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS events(ts INTEGER, msg TEXT);
        CREATE INDEX IF NOT EXISTS schedule ON jobs(state,due);
        """)
        with self.db:
            columns={r[1] for r in self.db.execute('pragma table_info(jobs)')}
            if not {'network','priority','folder','writer_retries'} <= columns:
                for field,spec in [('network','integer not null default 0'),('priority','integer not null default 1'),('folder',"text not null default ''"),('writer_retries','integer not null default 0')]:
                    if field not in columns:
                        self.db.execute(f"alter table jobs add column {field} {spec}")
            if 'followup_due' not in columns:
                self.db.execute("alter table jobs add column followup_due integer not null default 0")
            if 'submission' not in columns:
                self.db.execute("alter table jobs add column submission TEXT NOT NULL DEFAULT 'legacy'")
            if 'permission_fingerprint' not in columns:
                self.db.execute("alter table jobs add column permission_fingerprint TEXT")
            if 'hidden_at' not in columns:
                self.db.execute('alter table jobs add column hidden_at integer not null default 0')
            self.db.execute("""create table if not exists usage(turn text primary key,title text,model text,
              ts integer,input integer,cached integer,output integer,reasoning integer,total integer)""")
            self.db.execute("create table if not exists attribution(turn text primary key,thread_id text,role text)")
            self.db.execute("create index if not exists usage_attribution_thread on attribution(thread_id)")
            self.db.execute("""create table if not exists usage_owners(
                thread_id text primary key, account_key text not null check(length(account_key) in (0,16)))""")
            self.db.execute("create table if not exists turn_quota_marks(turn text primary key, marks text not null)")
            self.db.execute("create table if not exists turn_timing(turn text primary key,duration_ms integer,first_ms integer)")
            self.db.execute("create table if not exists usage_status(turn text primary key,outcome text not null)")
            self.db.execute("""create table if not exists wrap_receipts(
                account text,pool text,thread text,reset integer,turn text,ts integer,state text,
                primary key(account,pool,thread,reset))""")
            migrate_windows=not self.db.execute("select 1 from sqlite_master where type='table' and name='openings'").fetchone()
            self.db.execute("""create table if not exists openings(
                ts real primary key,reset integer,model text,total integer,state text,
                input integer,cached integer,output integer,reasoning integer,effort text,
                five_before real,five_after real,week_before real,week_after real,
                five_reset_before integer,five_reset_after integer,
                week_reset_before integer,week_reset_after integer,
                confirmed_at real,confirmation text,turn_status text,
                thread_id text,turn_id text,after_at real)""")
            opening_columns={r[1] for r in self.db.execute("pragma table_info(openings)")}
            opening_migrations=(
                ("reset","integer"),("model","text"),("total","integer"),("state","text"),
                ("input","integer"),("cached","integer"),("output","integer"),
                ("reasoning","integer"),("effort","text"),
                ("five_before","real"),("five_after","real"),
                ("week_before","real"),("week_after","real"),
                ("five_reset_before","integer"),("five_reset_after","integer"),
                ("week_reset_before","integer"),("week_reset_after","integer"),
                ("confirmed_at","real"),("confirmation","text"),
                ("turn_status","text"),("thread_id","text"),("turn_id","text"),
                ("after_at","real"),
            )
            for field,spec in opening_migrations:
                if field not in opening_columns:
                    self.db.execute(f"alter table openings add column {field} {spec}")
            self.db.execute("create table if not exists restores(ts integer,turn text unique,outcome text)")
            self._workspace_schema()
            self.db.execute("""create table if not exists pending_receipts(
                job integer primary key,nonce text unique,thread text,previous text,prompt text,
                retry_at real,tries integer default 0,restore_row integer)""")
            receipt_columns={r[1] for r in self.db.execute("pragma table_info(pending_receipts)")}
            if "native_queue_id" not in receipt_columns:
                self.db.execute("alter table pending_receipts add column native_queue_id text not null default ''")
            if "native_queue_intent" not in receipt_columns:
                self.db.execute("alter table pending_receipts add column native_queue_intent integer not null default 0")
                self.db.execute("update pending_receipts set native_queue_intent=1 where native_queue_id<>''")
            self.db.execute("create table if not exists dependencies(child integer primary key,parent integer not null)")
            self.db.execute("create table if not exists step_review(child integer primary key,parent integer not null)")
            self.db.execute("create table if not exists deadlines(job integer primary key,expires integer not null)")
            self.db.execute("""create table if not exists series_caps(job integer primary key,
                remaining integer not null check(remaining between 1 and 9999))""")
            self.db.execute("""create table if not exists quota_waits(
                job integer primary key,window text,original real,earliest real)""")
            self.db.execute("""create table if not exists reset_appointments(
                job integer primary key,window text not null,anchor real not null,
                observed real not null,occurred integer not null default 0)""")
            self.db.execute("""create table if not exists appointment_defaults(
                job integer primary key,model integer not null,effort integer not null)""")
            self.db.execute("""create table if not exists appointment_sections(
                job integer primary key,section_id text not null)""")
            self.db.execute("""create table if not exists schedules(job integer primary key,pattern text not null,
                anchor real not null,original text not null)""")
            self.db.execute("insert or ignore into cfg values('metrics_since',?)",(str(int(time.time())),))
            self.db.execute("""create table if not exists job_timeline(
                seq integer primary key,job integer not null,ts integer not null,state text,note text)""")
            self.db.execute("create index if not exists job_history on job_timeline(job,seq)")
            for name,event in (("created","after insert on jobs"),
                               ("transition","after update of state,note on jobs when old.state is not new.state or old.note is not new.note")):
                self.db.execute(f"""create trigger if not exists job_history_{name} {event}
                    begin
                        insert into job_timeline(job,ts,state,note) values(
                            new.id,cast(strftime('%s','now') as integer),new.state,substr(coalesce(new.note,''),1,260));
                        delete from job_timeline where job=new.id and seq<=(
                            select seq from job_timeline where job=new.id order by seq desc limit 1 offset 100);
                    end""")
            self.db.execute("update jobs set submission='unknown' where submission='legacy' and id in (select job from pending_receipts)")
            # The desktop singleton is already acquired. Resume has no prompt
            # side effect until prepare_receipt atomically creates a nonce and
            # sets submission=unknown. Retry only that proven-unsent path; the
            # worker must recheck quota, account, permissions and the latest
            # official turn. An appointment could have created a new thread
            # before reserving its receipt and must keep the existing behavior.
            self.db.execute("""update jobs set state='wait',note='上次在提交前退出，正文未发送；将重新核对原会话'
                where state='sending' and kind='resume' and submission='not_sent'
                and hidden_at=0 and account=? and account<>''
                and typeof(thread_id)='text' and length(trim(thread_id))>0 and trim(thread_id)=thread_id
                and typeof(turn_id)='text' and length(trim(turn_id))>0 and trim(turn_id)=turn_id
                and instr(thread_id,'/')=0 and instr(turn_id,'/')=0
                and source=thread_id||'/'||turn_id
                and not exists (select 1 from pending_receipts p where p.job=jobs.id or p.thread=jobs.thread_id)""",
                (self.get("account"),))
            self.db.execute("""update jobs set state='check',note=case submission
                when 'unknown' then '提交期间退出，是否送达未知，只读复核，不会重发'
                when 'not_sent' then '提交前退出，正文未发送，请核对后再排队'
                else '旧任务提交状态未知，请先核对原会话'
                end where state='sending'""")
            if migrate_windows or (not self.get("profile_user") and self.upgrade_copy):
                self.db.executemany("""insert or ignore into openings(ts,reset,state,account,pool)
                    values(:ts,:reset,:state,:account,:pool)""",
                    [dict(row,account=self.get("account"),pool=self.get("pool")) for row in self.openings()])
            if self.upgrade_copy:
                self.db.execute("insert into events values(?,?)",
                                (int(time.time()),"已创建并校验升级前备份 · "+self.upgrade_copy.name))
    def _workspace_schema(self):
        # Pre-upgrade CCC only accepted its pinned workspace. Never assign its
        # historical samples to the (possibly different) login at first launch.
        account,pool=self.get("account"),self.get("pool")
        self.db.execute("""create table if not exists workspaces(
            account text not null,pool text not null,plan text not null default '',
            quota text not null default '{}',observed real not null default 0,
            anchor text not null default '{}',resume_probe text not null default '{}',
            primary key(account,pool))""")
        if account:
            self.db.execute("insert or ignore into workspaces(account,pool) values(?,?)",(account,pool))
        columns={r[1] for r in self.db.execute("pragma table_info(samples)")}
        migrate=bool(columns and "account" not in columns)
        if migrate:
            self.db.execute("alter table samples rename to samples_single_workspace")
        self.db.execute("""create table if not exists samples(
            ts integer not null,five real,week real,five_reset integer,week_reset integer,
            account text not null default '',pool text not null default 'codex',
            plan text not null default '',primary key(account,pool,ts))""")
        if migrate:
            self.db.execute("""insert into samples(ts,five,week,five_reset,week_reset,account,pool)
                select ts,five,week,five_reset,week_reset,?,? from samples_single_workspace""",(account,pool))
            self.db.execute("drop table samples_single_workspace")
        self.db.execute("create index if not exists samples_reset_pair on samples(pool,five_reset,week_reset,account,ts)")
        for table in ("openings","restores"):
            fields={r[1] for r in self.db.execute(f"pragma table_info({table})")}
            for field,default in (("account",""),("pool","codex"),("plan","")):
                if field not in fields:
                    self.db.execute(f"alter table {table} add column {field} text not null default '{default}'")
            if "account" not in fields:
                self.db.execute(f"update {table} set account=?,pool=?",(account,pool))
            self.db.execute(f"create index if not exists {table}_workspace on {table}(account,pool,ts)")

    def workspace_plans(self):
        with self.lock:
            return dict(self.db.execute("select account,plan from workspaces where pool=? order by observed desc",
                                        (self.get("pool"),)))

    def workspace_label(self,account=None):
        from .workspaces import label
        with self.lock:
            key=self.get("account") if account is None else account
            plans=self.workspace_plans()
            return label(key,plans.get(key),plans)

    def other_workspace_readings(self):
        """Read only the bound person's other observed workspaces in this quota pool.

        The verified login path owns these rows. Never discover credentials, infer
        an identity from the plan, or fall back to unscoped pre-migration history.
        """
        from .workspaces import label
        with self.lock:
            active,pool=self.get("account"),self.get("pool")
            current=self.get("quota")
            if (not self.get("profile_user") or not _ACCOUNT_KEY.fullmatch(active or "")
                    or not isinstance(current,dict) or current.get("account")!=active
                    or current.get("pool")!=pool or self.diagnostics.get("workspace_error")):
                return ()
            history=self.db.execute("""select account,plan,observed,quota from workspaces
                where pool=? and account<>? and observed>0 order by observed desc,account""",
                (pool,active)).fetchall()
        verified=[]
        for key,plan,observed,raw in history:
            if not _ACCOUNT_KEY.fullmatch(key or ""):
                continue
            try:
                q=json.loads(raw)
            except (ValueError,TypeError):
                continue
            if (not isinstance(q,dict) or q.get("account")!=key or q.get("pool")!=pool
                    or q.get("state") not in ("active","idle","blocked")):
                continue
            verified.append((key,q.get("plan") or plan,observed,q))
        keys=[active,*(item[0] for item in verified)]
        return tuple((key,label(key,plan,keys),at,q["state"],q.get("five_used"),q.get("five_reset"))
                     for key,plan,at,q in verified)

    def activate_workspace(self,account,pool,user,plan,previous):
        """Swap the durable per-workspace fences and invalidate all live metadata atomically."""
        from .workspaces import WorkspaceError
        with self.lock,self.db:
            self.db.execute("begin immediate")
            if (not user or self.get("profile_user") not in ("",user) or previous!=self.get("account")
                    or not account or pool!=self.get("pool")):
                raise WorkspaceError("核验期间登录已变化，等待重新读取")
            switched=previous!=account
            if switched and previous:
                self.db.execute("""insert into workspaces(account,pool,anchor,resume_probe) values(?,?,?,?)
                    on conflict(account,pool) do update set anchor=excluded.anchor,resume_probe=excluded.resume_probe""",
                    (previous,pool,json.dumps(self.get("last_anchor")),json.dumps(self.get("resume_probe"))))
            self.db.execute("""insert into workspaces(account,pool,plan) values(?,?,?)
                on conflict(account,pool) do update set plan=excluded.plan
                where excluded.plan<>'' and plan<>excluded.plan""",(account,pool,plan))
            row=self.db.execute("select * from workspaces where account=? and pool=?",(account,pool)).fetchone()
            updates={}
            if not self.get("profile_user"):
                updates["profile_user"]=user
            if switched:
                anchor=json.loads(row["anchor"])
                if anchor and (anchor.get("account")!=account or anchor.get("pool",pool)!=pool):
                    raise WorkspaceError("开窗记录归属不符，已暂停提交")
                updates.update(account=account,quota={},last_probe=0,last_anchor=anchor,
                    resume_probe=json.loads(row["resume_probe"]),catalog={},catalog_web={},catalog_labels={},
                    catalog_default="",catalog_configured={},catalog_account="",catalog_at=0)
                self._native_sections=("",None)
                self.context_data=[]
                self.activity.clear()
                self.titles.clear()
                self.families.clear()
            self.db.executemany("insert or replace into cfg values(?,?)",
                                [(k,json.dumps(v,ensure_ascii=False)) for k,v in updates.items()])
            return switched, row["plan"], json.loads(row["quota"]), row["observed"]

    def get(self,k):
        if k=="next_probe":
            return self.next_probe
        with self.lock:
            row=self.db.execute("select v from cfg where k=?",(k,)).fetchone()
            return json.loads(row[0]) if row else DEFAULTS[k]
    def opening_work_at(self,account,pool,*,admit_at=None):
        """Durable evidence of a business send *attempt*, never a quota receipt.
        Keep one timestamp per verified workspace + pool, not one per queued job.
        """
        key="opening_work_v1:"+json.dumps([account,pool],separators=(",",":"))
        with self.lock,self.db:
            if not account or not pool or (account,pool)!=(self.get("account"),self.get("pool")):
                return None
            if admit_at is not None:
                self.db.execute("insert or replace into cfg values(?,?)",(key,json.dumps(admit_at)))
                return admit_at
            row=self.db.execute("select v from cfg where k=?",(key,)).fetchone()
            if row:
                return json.loads(row[0])
            # Also protect a native-queue handoff that predates this upgrade.
            # Its original acceptance time is immutable; retry_at is NOT.
            return self.db.execute("""select max(r.ts) from pending_receipts p
                join restores r on r.rowid=p.restore_row
                join jobs j on j.id=p.job
                where j.state='check' and j.account=? and r.account=? and r.pool=?
                and p.native_queue_id<>''""",(account,account,pool)).fetchone()[0]

    def set(self,**values):
        with self.lock,self.db:
            if "paused" in values and (not values["paused"] or "pause_until" not in values):
                values["pause_until"]=0
            if values.get('network') and not self.get('network'):
                values['network_since']=time.time()
            if values.get("recovery") and not self.get("recovery"):
                values["since"]=time.time()
            self.db.executemany("insert or replace into cfg values(?,?)",
                                [(k,json.dumps(v,ensure_ascii=False)) for k,v in values.items()])
            if values.get("retry_limit"):
                self.db.execute("""update jobs set state='pause',note='已超过新的重试上限，已暂停'
                    where state='wait' and attempts>? and account=?""",
                    (values["retry_limit"],self.get("account")))
    def pause_until(self,until):
        if type(until) not in (int,float) or not 0<until<4102444800:
            raise ValueError("暂停结束时间无效")
        with self.lock:
            self.set(paused=True,pause_until=until)
            self.log("暂停调度至 "+time.strftime("%Y-%m-%d %H:%M:%S",time.localtime(until)))
    def resume_if_due(self,now):
        with self.lock:
            end=self.get("pause_until")
            if not end or now<end or not self.get("paused"):
                return False
            self.set(paused=False)
            self.log("定时暂停已结束，正在重新核对额度")
            return True
    def excluded(self,j):
        if j["kind"]!="resume":
            return False
        with self.lock:
            tid=j["thread_id"].lower()
            return (tid in {v.lower() for v in self.get("skip_threads")}
                    or j["model"] in self.get("skip_models")
                    or (self.get("only_listed") and tid not in self.get("allow_threads")))
    def log(self,msg):
        with self.lock,self.db:
            self.db.execute("insert into events values(?,?)",(int(time.time()),msg[:260]))
            self.db.execute("delete from events where rowid <= (select max(rowid)-500 from events)")
    def events(self):
        with self.lock:
            return [tuple(r) for r in self.db.execute("select ts,msg from events order by rowid desc limit 100")]
    def timeline(self,jid):
        with self.lock:
            return [dict(ts=r["ts"],state=STATES.get(r["state"],"未知"),note=r["note"])
                    for r in self.db.execute("""select ts,state,note from job_timeline
                        where job=? order by seq desc limit 100""",(jid,))]
    def queue_status(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("""select state,kind from jobs
                where hidden_at=0 and state in ('wait','pause','check','sending','running')""")]
    def workspace_queue(self):
        with self.lock:
            key=self.get("account")
            rows=self.db.execute("""select state,kind,account from jobs where hidden_at=0
                and state in ('wait','pause','check','sending','running')""").fetchall()
            current=[dict(r) for r in rows if r["account"]==key]
            return current,len(rows)-len(current)
    def current_jobs(self, *, display=False):
        with self.lock:
            key=self.get("account")
            rows=self.jobs(display=True) if display else self.jobs()
            return [j for j in rows if j.get("account",key)==key]
    def jobs(self, *, display=False):
        # Presentation metadata is opt-in: dispatch never depends on UI estimates.
        extra = (""", w.original quota_due, w.earliest quota_earliest,
              case when jobs.state in ('running','done') and jobs.submission='accepted' then
                (select h.ts from job_timeline h where h.job=jobs.id and h.state='running'
                 and h.seq>coalesce((select max(b.seq) from job_timeline b where b.job=jobs.id
                                     and b.state in ('wait','sending')),0)
                 order by h.seq limit 1) end accepted_at""" if display else "")
        join = " left join quota_waits w on w.job=jobs.id " if display else ""
        with self.lock:
            return [dict(r) for r in self.db.execute(f"""select jobs.*,coalesce(d.parent,0) parent_id,
                coalesce(s.pattern,'') pattern,coalesce(s.anchor,0) anchor,coalesce(t.expires,0) deadline,
                coalesce(c.remaining,0) remaining,coalesce(g.parent,0) review_parent,
                coalesce(a.section_id,'') section_id,
                r.window reset_window,r.anchor reset_anchor,r.observed reset_observed {extra}
                from jobs left join dependencies d on jobs.id=d.child left join schedules s on jobs.id=s.job
                left join deadlines t on t.job=jobs.id
                left join series_caps c on c.job=s.job
                left join step_review g on g.child=jobs.id
                left join appointment_sections a on a.job=jobs.id
                left join reset_appointments r on r.job=jobs.id {join}
                where jobs.hidden_at=0
                order by priority,pos,id""")]
    def hold_reason(self,j,rows=None,q=None):
        from . import reserve,dependency
        if j.get("attempts"):
            maximum=self.get("retry_limit")
            if maximum and j["attempts"]>maximum:
                return "已超过重试上限，请暂停后重新排队"
        if j.get('parent_id'):
            reason=dependency.reason(j,self.jobs() if rows is None else rows)
            if reason:
                return reason
        if j.get("review_parent"):
            return f"等待确认前置任务 #{j['review_parent']} 的成果，双击查看"
        rules=self.get("reserves")
        if rules and (j["model"] or j["kind"]!="new"):
            return reserve.reason(j["model"],rules,self.get("quota") if q is None else q)
        return ""
    def approve_step(self,child,parent):
        with self.lock,self.db:
            owner=self.get("account")
            if not owner:
                return False
            removed=self.db.execute("""delete from step_review where child=? and parent=? and
                exists (select 1 from jobs j join dependencies d on d.child=j.id
                        join jobs p on p.id=d.parent where j.id=step_review.child
                        and p.id=step_review.parent and j.state in ('wait','pause')
                        and j.account=? and p.account=j.account and p.state='done')""",
                (child,parent,owner))
            if not removed.rowcount:
                return False
            self.db.execute("update jobs set note=? where id=?",(f"已确认前置任务 #{parent} 的成果",child))
            self.db.execute("insert into events values(?,?)",
                            (int(time.time()),f"已确认任务 #{parent}，允许继续任务 #{child}"))
            return True
    @staticmethod
    def _validated_opening(ts,fields):
        keys={"reset","model","total","state","input","cached","output","reasoning","effort",
              "five_before","five_after","week_before","week_after",
              "five_reset_before","five_reset_after","week_reset_before","week_reset_after",
              "confirmed_at","confirmation","turn_status","thread_id","turn_id","after_at"}
        if not fields or not fields.keys()<=keys:
            raise ValueError("Invalid opening data")
        if type(ts) not in (int,float) or not 0<ts<4102444800:
            raise ValueError("Invalid opening timestamp")
        counts={"total","input","cached","output","reasoning"}
        percentages={"five_before","five_after","week_before","week_after"}
        timestamps={"reset","five_reset_before","five_reset_after","week_reset_before",
                    "week_reset_after","confirmed_at","after_at"}
        for field,value in fields.items():
            if value is None:
                continue
            if field in counts and (type(value) is not int or not 0<=value<2**63):
                raise ValueError(f"Invalid opening {field}")
            if field in percentages and (type(value) not in (int,float) or not 0<=value<=100):
                raise ValueError(f"Invalid opening {field}")
            if field in timestamps and (type(value) not in (int,float) or not 0<value<4102444800):
                raise ValueError(f"Invalid opening {field}")
            if field in {"model","effort","confirmation","turn_status","thread_id","turn_id"} and not isinstance(value,str):
                raise ValueError(f"Invalid opening {field}")
        return keys

    def opening(self,ts,**fields):
        self._validated_opening(ts,fields)
        with self.lock,self.db:
            self._new_opening(ts)
            self.db.execute("update openings set "+",".join(k+"=?" for k in fields)+" where ts=?",
                            (*fields.values(),ts))

    def _new_opening(self,ts):
        account=self.get("account")
        self.db.execute("""insert or ignore into openings(ts,state,account,pool,plan)
            values(?,'pending',?,?,?)""",(ts,account,self.get("pool"),self.workspace_plans().get(account,"")))

    def reserve_opening(self,ts,anchor,*,expected_anchor,**fields):
        """Claim an observed idle cycle atomically; never overwrite another reservation."""
        self._validated_opening(ts,fields)
        if (not isinstance(anchor,dict) or anchor.get("at")!=ts or anchor.get("uncertain") is not True
                or not isinstance(anchor.get("account"),str) or not anchor["account"]
                or not isinstance(anchor.get("pool"),str) or not anchor["pool"]):
            raise ValueError("Invalid opening anchor")
        with self.lock,self.db:
            self.db.execute("begin immediate")
            if (self.get("last_anchor")!=expected_anchor or self.get("account")!=anchor["account"]
                    or self.get("pool")!=anchor["pool"]
                    or self.get("paused") or not self.get("timer")):
                return False
            if self.db.execute("select 1 from openings where ts=?",(ts,)).fetchone():
                return False
            self._new_opening(ts)
            self.db.execute("update openings set "+",".join(k+"=?" for k in fields)+" where ts=?",
                            (*fields.values(),ts))
            self.db.execute("insert or replace into cfg(k,v) values('last_anchor',?)",
                            (json.dumps(anchor,ensure_ascii=False),))
            return True

    def confirm_opening(self,expected,anchor,*,reset,confirmed_at):
        """Persist a measured window transition without marking the turn completed."""
        ts=expected.get("at")
        fields={"state":"confirmed","reset":reset,"confirmed_at":confirmed_at,"confirmation":"reset_boundary"}
        self._validated_opening(ts,fields)
        with self.lock,self.db:
            self.db.execute("begin immediate")
            if self.get("last_anchor")!=expected or self.get("account")!=anchor["account"]:
                return False
            self._new_opening(ts)
            if not self.db.execute("select 1 from openings where ts=? and account=? and pool=?",
                                   (ts,anchor["account"],self.get("pool"))).fetchone():
                return False
            self.db.execute("""update openings set state='confirmed',reset=?,confirmed_at=?,
                confirmation='reset_boundary' where ts=?""",(reset,confirmed_at,ts))
            self.db.execute("insert or replace into cfg(k,v) values('last_anchor',?)",
                            (json.dumps(anchor,ensure_ascii=False),))
            return True

    def mark_opening_uncertain(self,ts,*,preserve_status=False):
        """Persist an ambiguous outcome without releasing the token or fabricating a failure."""
        with self.lock,self.db:
            self.db.execute("""update openings set
                state=case when state='confirmed' then state else 'unknown' end,
                turn_status=case when ? then turn_status else 'uncertain' end where ts=?""",(bool(preserve_status),ts))
            anchor=self.get("last_anchor")
            if isinstance(anchor,dict) and anchor.get("at")==ts and not anchor.get("confirmed_reset"):
                self.db.execute("insert or replace into cfg(k,v) values('last_anchor',?)",
                                (json.dumps({**anchor,"uncertain":True},ensure_ascii=False),))
    def pending_opening_snapshot(self,now,max_age=600):
        """Return a recent opening awaiting its first post-request quota sample."""
        with self.lock:
            row=self.db.execute("""select ts from openings where account=? and pool=? and after_at is null
                and ts<=? and ts>=? and turn_status in
                ('sending','accepted','completed','failed','uncertain','stopped')
                order by ts desc limit 1""",(self.get("account"),self.get("pool"),now,now-max_age)).fetchone()
            return row[0] if row else None
    def openings(self,since=0,*,account=None):
        with self.lock:
            key=self.get("account") if account is None else account
            pool=self.get("pool")
            rows=[dict(r) for r in self.db.execute(
                "select * from openings where account=? and pool=? and ts>=? order by ts desc",(key,pool,since))]
            # Older releases logged confirmation but did not retain ephemeral usage.
            if self.get("profile_user"):
                return rows
            for (at,) in self.db.execute("""select ts from events where ts>=?
                    and ts < coalesce((select min(ts) from openings),4102444800)
                    and msg in ('已回读确认五小时窗口开启','已确认五小时窗口开启且额度已用尽')""",(since,)):
                if any(abs(at-r['ts'])<=180 for r in rows):
                    continue
                match=self.db.execute("""select five_reset from samples where ts between ? and ?
                    and five_reset between ? and ? order by abs(ts-?) limit 1""",
                    (at-3,at+5,at+17520,at+18120,at)).fetchone()
                request=self.db.execute("""select max(ts) from events where ts between ? and ?
                    and msg='计时请求已受理，等待额度回读'""",(at-180,at)).fetchone()[0]
                if request or match:
                    rows.append(dict(ts=request or at,reset=match[0] if match else None,
                                     model=None,total=None,state="confirmed"))
            return sorted(rows,key=lambda r:r["ts"],reverse=True)
    def parents(self):
        with self.lock:
            return self.families.copy()
    def usage_rows(self,since=0):
        with self.lock:
            from .usage_scope import resolve
            cache={}
            scoped_threads={r[0] for r in self.db.execute("""select distinct a.thread_id
                from turn_quota_marks q join attribution a on a.turn=q.turn""")}
            result=[]
            for r in self.db.execute("""select u.*,m.thread_id,t.duration_ms,t.first_ms,q.marks,
                coalesce(m.role,'旧记录') role,coalesce(o.outcome,'unknown') usage_status
                from usage u left join attribution m on u.turn=m.turn
                left join usage_status o on u.turn=o.turn
                left join turn_quota_marks q on u.turn=q.turn
                left join turn_timing t on u.turn=t.turn where u.ts>=? order by ts desc""",(since,)):
                row=dict(r,title=self.titles.get(r["thread_id"]) or r["title"])
                marks=row.pop("marks")
                if marks is not None:
                    row["turn_account_key"]=resolve(self.db,marks,cache)
                elif row["thread_id"] in scoped_threads:
                    # An unreplayed legacy sibling in a workspace-aware thread
                    # cannot inherit the thread creator as its billing workspace.
                    row["turn_account_key"]=""
                result.append(row)
            return result
    def scope_permits_observation(self,tid,turn,account,marks):
        """A statistical veto for ambiguous dual-ID logs; never permission to send."""
        from .usage_scope import resolve,encode
        with self.lock:
            row=self.db.execute("""select q.marks from turn_quota_marks q join attribution a
                on a.turn=q.turn where q.turn=? and a.thread_id=?""",(turn,tid)).fetchone()
            if not account:
                return False
            if row:
                return resolve(self.db,row[0],{})==account
            # The scheduler still works when optional token collection is off.
            observed=tuple(marks or ())
            return bool(observed) and resolve(self.db,encode(observed),{})==account
    def workspace_usage(self,since=0,*,account=None):
        """Only positively attributed rows can be paired with a workspace's quota."""
        from .account_stats import _thread_identity
        with self.lock:
            key=self.get("account") if account is None else account
            rows=self.usage_rows(since)
            if not self.get("profile_user") and not self.workspace_plans() and not self.db.execute(
                    "select 1 from usage_owners limit 1").fetchone():
                return rows
            owners={r[0] for r in self.db.execute(
                "select thread_id from usage_owners where account_key=? and account_key<>''",(key,))}
            return [r for r in rows if (bool(key) and r["turn_account_key"]==key
                    if "turn_account_key" in r else _thread_identity(r.get("thread_id")) in owners)]
    def _remember_owner_keys(self,rows):
        # A verified disagreement is sticky for offline attribution. A live
        # positive owner still wins in the current index view.
        if rows:
            self.db.executemany("""insert into usage_owners(thread_id,account_key) values(?,?)
                on conflict(thread_id) do update set account_key=''
                where usage_owners.account_key<>'' and usage_owners.account_key<>excluded.account_key""",rows)
    def remember_usage_owners(self,confirmed):
        """Save only verified account hashes for threads with stored usage."""
        from .account_stats import _thread_identity
        live={}
        for tid,key in confirmed.items():
            identity=_thread_identity(tid)
            if identity and isinstance(key,str) and _ACCOUNT_KEY.fullmatch(key):
                key=key.lower()
                if live.setdefault(identity,key)!=key:
                    live[identity]=""
        with self.lock,self.db:
            if live:
                stored_ids={_thread_identity(r[0]) for r in self.db.execute(
                    """select distinct a.thread_id from attribution a where a.thread_id<>''
                       and exists(select 1 from usage u where u.turn=a.turn)""")}
                self._remember_owner_keys([(tid,key) for tid,key in live.items() if tid in stored_ids])
            result={tid:key for tid,key in self.db.execute(
                "select thread_id,account_key from usage_owners where account_key<>''")}
        for tid,key in live.items():
            if key:
                result[tid]=key
            else:
                result.pop(tid,None)
        return result
    def _remember_verified_usage_owner(self,tid,owner):
        # The collector supplies the owner from the very same Codex index
        # lookup that selected this thread, never from the active UI account.
        from .account_stats import _thread_identity
        identity=_thread_identity(tid)
        if (identity and isinstance(owner,str) and owner.strip() and self.db.execute(
                """select 1 from attribution a join usage u on a.turn=u.turn
                   where a.thread_id=? limit 1""",(tid,)).fetchone()):
            self._remember_owner_keys([(identity,sha256(owner.encode("utf-8")).hexdigest()[:16])])
    def sample(self,q,now):
        values=[q.get(k) for k in ("five_used","week_used")]
        if any(type(v) not in (int,float) or not 0<=v<=100 for v in values):
            return
        with self.lock,self.db:
            account,pool=self.get("account"),self.get("pool")
            if q.get("account",account)!=account or q.get("pool",pool)!=pool:
                return
            self.db.execute("""insert or replace into samples
                (ts,five,week,five_reset,week_reset,account,pool,plan) values(?,?,?,?,?,?,?,?)""",
                (int(now),*values,q.get("five_reset"),q.get("week_reset"),account,pool,q.get("plan","")))
            if q.get("state") in ("active","idle","blocked"):
                self.db.execute("update workspaces set quota=?,observed=? where account=? and pool=?",
                                (json.dumps(q),now,account,pool))
            # The all-time quota chart includes prior windows beyond 90 days.
    def history(self,since,*,account=None):
        with self.lock:
            key=self.get("account") if account is None else account
            return [dict(r) for r in self.db.execute("""select ts,five,week,five_reset,week_reset,plan
                from samples where account=? and pool=? and ts>=? order by ts""",(key,self.get("pool"),since))]
    def last_sample(self,account):
        with self.lock:
            row=self.db.execute("""select ts,five,week from samples where account=? and pool=?
                order by ts desc limit 1""",(account,self.get("pool"))).fetchone()
            return dict(row) if row else None
    def recoveries(self,since,*,account=None):
        with self.lock:
            key=self.get("account") if account is None else account
            return dict(self.db.execute("""select outcome,count(*) from restores
                where account=? and pool=? and ts>=? group by outcome""",(key,self.get("pool"),since)).fetchall())

    def _new_restore(self,account,ts,turn,outcome):
        return self.db.execute("""insert into restores(ts,turn,outcome,account,pool,plan)
            values(?,?,?,?,?,?) on conflict(turn) do nothing""",
            (int(ts),turn,outcome,account,self.get("pool"),self.workspace_plans().get(account,"")))
    def record_usage(self,j,data,*,verified_owner=None):
        with self.lock,self.db:
            self._usage(j,data)
            if verified_owner:
                self._remember_verified_usage_owner(j["thread_id"],verified_owner)
    def record_batch(self,tid,model,role,batch,*,verified_owner=None):
        if not batch:
            return
        with self.lock,self.db:
            pending=[]
            for turn,data in batch.items():
                saved=self.db.execute("""select m.thread_id,u.ts,u.input,u.cached,u.output,u.reasoning,u.total
                    from usage u left join attribution m on m.turn=u.turn where u.turn=?""",(turn,)).fetchone()
                if not saved:
                    pending.append((turn,data))
                    continue
                values=tuple(data[k] for k in _USAGE_KEYS)
                same_identity=(saved[0]==tid and saved[1]==data["completed_at"])
                verified=same_identity and tuple(saved[2:])==values
                if tuple(saved[2:])!=values:
                    # A recovered prefix can split a previously cumulative row.
                    # Require the same identity, completion time and all five sums.
                    combined=tuple(data[k]+sum(row[k] for _,row in pending) for k in _USAGE_KEYS)
                    if (pending and saved[0]==tid and saved[1]==data["completed_at"]
                            and combined==tuple(saved[2:])):
                        verified=True
                        self.db.execute("update usage set input=?,cached=?,output=?,reasoning=?,total=? where turn=?",
                                        (*values,turn))
                    else:
                        pending.clear()
                if verified:
                    self._usage_status(turn,data)
                    self._quota_marks(turn,data)
                self._insert_batch(tid,model,role,pending)
                pending.clear()
            self._insert_batch(tid,model,role,pending)
            if verified_owner:
                self._remember_verified_usage_owner(tid,verified_owner)
    def _insert_batch(self,tid,model,role,rows):
        for turn,data in rows:
            self._usage(dict(thread_id=tid,turn_id=turn,model=model,
                            title=role+" "+tid[-8:],role=role),data)
    def _quota_marks(self,turn,data):
        if "quota_marks" in data:
            from .usage_scope import encode
            value=encode(data["quota_marks"])
            self.db.execute("""insert into turn_quota_marks values(?,?)
                on conflict(turn) do update set marks='[]'
                where turn_quota_marks.marks<>excluded.marks and turn_quota_marks.marks<>'[]'""",
                (turn,value))
    def _usage_status(self,turn,data):
        outcome=data.get("usage_status")
        if outcome in ("completed","failed","aborted"):
            self.db.execute("insert or ignore into usage_status values(?,?)",(turn,outcome))
    def _usage(self,j,data):
        values=[data.get(k) for k in _USAGE_KEYS]
        if not all(type(x) is int and 0<=x<2**63 for x in values):
            return
        if self.db.execute("select 1 from usage where turn=?",(j["turn_id"],)).fetchone():
            return
        with self.lock:
            self.db.execute("""insert or ignore into usage values(?,?,?,?,?,?,?,?,?)""",
                (j["turn_id"],j["title"],data.get("model") or j["model"],int(data.get("completed_at") or j.get("ts") or time.time()),*values))
            self._usage_status(j["turn_id"],data)
            self._quota_marks(j["turn_id"],data)
            timing=[v if type(v) is int and 0<=v<2**63 else None
                    for v in (data.get("duration_ms"),data.get("first_ms"))]
            if any(v is not None for v in timing):
                self.db.execute("insert or ignore into turn_timing values(?,?,?)",(j["turn_id"],*timing))
            self.db.execute("insert or ignore into attribution values(?,?,?)",
                (j['turn_id'],j['thread_id'],j.get('role','CCC 托管')))
    @staticmethod
    def validate_deadline(value,due,pattern):
        if type(value) is not int or (value!=0 and not 946684800<=value<4102444800):
            raise ValueError("最迟提交时间无效")
        if value and pattern:
            raise ValueError("周期预约不能设置单次截止时间，请清空最迟提交时间。")
        if value and due and value<=due:
            raise ValueError("最迟提交时间必须晚于预约时间。")
    def expire_waits(self,now):
        with self.lock,self.db:
            rows=self.db.execute("""select j.id from jobs j join deadlines d on j.id=d.job
                where j.state='wait' and d.expires<=? and j.account=?""",(now,self.get("account"))).fetchall()
            for row in rows:
                self.db.execute("""update jobs set state='pause',note='已过最迟提交时间，请编辑后重新排队'
                    where id=? and state='wait'""",(row[0],))
            if rows:
                msg=f"{len(rows)} 个任务超时暂停，未提交"
                self.db.execute("insert into events values(?,?)",(int(now),msg))
                if self.get("notifications"):
                    self.alerts.append(msg)
            return len(rows)
    @staticmethod
    def validate_count(remaining,pattern):
        if type(remaining) is not int or not 0<=remaining<=9999:
            raise ValueError("期数必须是 0 到 9999 的整数")
        if remaining and not pattern:
            raise ValueError("请先选择每天、工作日或每周")
    def add(self,title,prompt,cwd,model,effort,*,thread_id="",turn_id="",due=0,account=None,network=False,priority=1,group="",parent_id=0,pattern="",quota_hint=None,deadline=0,remaining=0,
            permission_fingerprint=None,section_id="",reset_trigger=None,_followup=False):
        from .native_sections import valid_id
        if section_id!="" and (thread_id or not valid_id(section_id)):
            raise ValueError("新预约的 Codex 分区无效")
        if permission_fingerprint is not None and (not thread_id or
                not isinstance(permission_fingerprint,str) or len(permission_fingerprint)!=64 or
                any(c not in "0123456789abcdef" for c in permission_fingerprint)):
            raise ValueError("原会话权限指纹无效")
        if _followup and (not thread_id or not account or not permission_fingerprint or
                          not prompt.strip() or type(due) is not int or not 0<due<4102444800
                          or network or quota_hint or parent_id or pattern or reset_trigger):
            raise ValueError("原会话预约需要绑定账户、完成轮次、权限、具体时间和正文")
        self.validate_reset_trigger(reset_trigger,due,thread_id)
        self.validate_count(remaining,pattern)
        self.validate_deadline(deadline,0 if thread_id else due,pattern)
        if pattern:
            if thread_id:
                raise ValueError("只能为新对话设置周期")
            due=self._anchor(due,pattern)
        if priority not in (0,1,2):
            raise ValueError("优先级无效")
        if not cwd or not Path(cwd).is_absolute():
            raise ValueError("工作目录必须是绝对路径")
        if thread_id and (not title.strip() or not model.strip() or not effort):
            raise ValueError("原会话缺少名称、模型或推理强度")
        if not thread_id and not model.strip() and effort:
            raise ValueError("指定推理强度前请先选择模型")
        if not thread_id and not prompt.strip():
            raise ValueError("请填写任务内容")
        if bool(thread_id)!=bool(turn_id):
            raise ValueError("缺少会话或轮次标识")
        with self.lock,self.db:
            if _followup and not self.db.in_transaction:
                self.db.execute("begin immediate")  # serialize a sidecar producer with the app scheduler.
            owner=account or self.get("account")
            if self.get("profile_user") and owner!=self.get("account"):
                raise ValueError("工作区已切换，请在原工作区重新核对任务")
            if parent_id:
                from .dependency import validate
                validate(0,parent_id,self.current_jobs())
            if not owner:
                raise ValueError("尚未确认账户，请先刷新额度")
            if _followup and (owner!=self.get("account") or self.get("pool")!="codex"):
                raise ValueError("预约账户或额度池已改变")
            source=f"{thread_id}/{turn_id}" if thread_id else None
            if source and self.db.execute("select 1 from pending_receipts where thread=?",(thread_id,)).fetchone():
                return None
            if _followup and self.db.execute("""select 1 from jobs where thread_id=? and
                    (source=? or submission='unknown' or state in ('wait','pause','sending','running','check'))""",
                    (thread_id,source)).fetchone():
                return None
            if not _followup and source and self.db.execute("""select 1 from jobs where thread_id=? and
                    (state in ('sending','running') or (turn_id=? and not
                     (followup_due>0 and state='stop' and submission='accepted' and source<>?)))""",
                    (thread_id,turn_id,source)).fetchone():
                return None
            cur=self.db.execute("""insert or ignore into jobs
            (kind,title,prompt,cwd,model,effort,account,thread_id,turn_id,source,state,pos,due,permission_fingerprint,submission)
            values(?,?,?,?,?,?,?,?,?,?,'wait',(select coalesce(max(pos),0)+1 from jobs),?,?,'not_sent')""",
            ("resume" if source else "new",title,prompt,cwd,model,effort,owner,thread_id,turn_id,source,due,permission_fingerprint))
            if cur.rowcount and _followup:
                self.db.execute("update jobs set followup_due=?,note='原会话预约已登记；到时间并确认双额度可用后只发一次' where id=?",(due,cur.lastrowid))
            if cur.rowcount:
                if deadline:
                    self.db.execute("insert into deadlines values(?,?)",(cur.lastrowid,deadline))
                if reset_trigger and due==self._reset_due(reset_trigger[1]):
                    self.save_reset_trigger(cur.lastrowid,reset_trigger)
                if section_id:
                    self.db.execute("insert into appointment_sections values(?,?)",(cur.lastrowid,section_id))
                if pattern:
                    self.db.execute("insert into schedules values(?,?,?,?)",(cur.lastrowid,pattern,due,prompt))
                    if remaining:
                        self.db.execute("insert into series_caps values(?,?)",(cur.lastrowid,remaining))
                self.db.execute("update jobs set priority=?,folder=? where id=?",(priority,group.strip(),cur.lastrowid))
                if parent_id:
                    self.db.execute("insert into dependencies values(?,?)",(cur.lastrowid,parent_id))
            if cur.rowcount and quota_hint and thread_id and not network:
                self.db.execute("insert into quota_waits values(?,?,?,?)",
                                (cur.lastrowid,quota_hint[0],due,quota_hint[1]))
            if cur.rowcount and network:
                self.db.execute("update jobs set note='网络中断，等待重试',attempts=1,network=1 where id=?",(cur.lastrowid,))
            return cur.lastrowid if cur.rowcount else None
    @staticmethod
    def _reset_due(anchor):
        return ((anchor+59)//60)*60

    @staticmethod
    def quota_usage(value):
        return type(value) in (int,float) and 0<=value<=100 and isfinite(value)

    def validate_reset_trigger(self,trigger,due,thread_id):
        if trigger is None:
            return
        if (thread_id or not isinstance(trigger,(tuple,list)) or len(trigger)!=3
                or trigger[0] not in ("five","week") or type(trigger[1]) is not int
                or not 0<trigger[1]<4_102_444_800 or not self.quota_usage(trigger[2])
                or self._reset_due(trigger[1])!=due):
            raise ValueError("额度预约必须对应一个有效的重置窗口和时间")

    def save_reset_trigger(self,job,trigger):
        self.db.execute("delete from reset_appointments where job=?",(job,))
        if trigger is not None:
            self.db.execute("insert into reset_appointments(job,window,anchor,observed) values(?,?,?,?)",
                            (job,*trigger))

    def refresh_waits(self,q,now,previous=None):
        """Advance verified quota waits; fixed appointments and retry backoff stay put."""
        pool=q.get("pool")
        state=q.get("state")
        if pool!="codex" or pool!=self.get("pool") or state not in ("active","idle","blocked"):
            return 0
        with self.lock,self.db:
            if not q.get("account") or q["account"]!=self.get("account"):
                return 0
            both=list(q.get(k+"_used") for k in ("five","week"))
            can_run=(state in ("active","idle") and all(self.quota_usage(v) and v<100 for v in both))
            count=0
            pending=self.db.execute("""select r.*,j.due from reset_appointments r join jobs j on j.id=r.job
                where j.account=? and j.kind='new' and j.state='wait' and j.submission='not_sent'
                and j.due>?""",(q["account"],now)).fetchall()
            for row in pending:
                key=row["window"]
                anchor=int(row["anchor"])
                if row["due"]!=self._reset_due(anchor):
                    continue
                used=q.get(key+"_used")
                reset=q.get(key+"_reset")
                if not self.quota_usage(used) or type(reset) is not int or reset<=now:
                    continue
                delta=abs(reset-anchor)
                occurred=bool(row["occurred"]) or now>=anchor
                if not occurred:
                    if delta<=5:
                        if used>row["observed"]:
                            self.db.execute("update reset_appointments set observed=? where job=?",(used,row["job"]))
                    elif used<row["observed"] and used<100:
                        # At zero usage Codex can return a moving idle estimate;
                        # a new clock alone is never evidence of an early reset.
                        occurred=True
                        self.db.execute("update reset_appointments set occurred=1 where job=?",(row["job"],))
                if occurred and can_run:
                    self.db.execute("update jobs set due=?,note='额度重置已确认，等待预约提交复核' where id=?",
                                    (now,row["job"]))
                    self.save_reset_trigger(row["job"],None)
                    count+=1
            if not can_run or pool!="codex":
                return count
            rows=self.db.execute("""select w.* from quota_waits w join jobs j on w.job=j.id
                where j.account=? and j.kind='resume' and j.state='wait' and j.network=0
                and j.submission='not_sent'
                and j.due=w.original and j.due>? and w.earliest<=?""",(q["account"],now,now)).fetchall()
            for row in rows:
                key=row["window"]
                if key=="both":
                    if any(type(q.get(k+"_reset")) is not int or q[k+"_reset"]<=now for k in ("five","week")):
                        continue
                elif key in ("five","week"):
                    reset=q.get(key+"_reset")
                    used=q.get(key+"_used")
                    if (type(reset) is not int or reset<=now or abs(reset-row["original"])<=5
                            or used>=90 and not (isinstance(previous,dict)
                                and previous.get("account")==q["account"] and previous.get("pool")==pool
                                and previous.get(key+"_used")==100)):
                        continue
                else:
                    continue
                self.db.execute("update jobs set due=?,note='额度已提前恢复，等待复核原会话' where id=?",
                                (now,row["job"]))
                self.db.execute("delete from quota_waits where job=?",(row["job"],))
                count+=1
            return count
    def _anchor(self,due,pattern):
        from datetime import datetime
        from .repeat import next_time
        anchor=due or int(time.time())
        if pattern not in ("daily","weekdays","weekly") or anchor<=0:
            raise ValueError("请选择有效周期和时间")
        if pattern=="weekdays" and datetime.fromtimestamp(anchor).weekday()>=5:
            return next_time(anchor,pattern,anchor)
        return anchor
    def _advance(self,job_id):
        from .repeat import next_time
        job=self.db.execute("""select j.*,s.pattern,s.anchor,s.original from jobs j
            join schedules s on s.job=j.id where j.id=?""",(job_id,)).fetchone()
        if not job:
            return
        cap=self.db.execute("select remaining from series_caps where job=?",(job_id,)).fetchone()
        if cap and cap[0]==1:
            self.db.execute("delete from schedules where job=?",(job_id,))
            self.db.execute("delete from series_caps where job=?",(job_id,))
            self.db.execute("update jobs set note='已到最后一期，不再创建下期预约' where id=?",(job_id,))
            self.db.execute("insert into events values(?,?)",(int(time.time()),f"任务 #{job_id} 已到最后一期"))
            return
        due=next_time(job["anchor"],job["pattern"],time.time())
        defaults=self.db.execute("select model,effort from appointment_defaults where job=?",(job_id,)).fetchone()
        cursor=self.db.execute("""insert into jobs(kind,title,prompt,cwd,model,effort,account,state,
            pos,due,priority,folder) values('new',?,?,?,?,?,?,'wait',
            (select coalesce(max(pos),0)+1 from jobs),?,?,?)""",
            (job["title"],job["original"],job["cwd"],
             "" if defaults and defaults["model"] else job["model"],
             "" if defaults and defaults["effort"] else job["effort"],
             job["account"],due,job["priority"],job["folder"]))
        self.db.execute("""insert into appointment_sections(job,section_id)
            select ?,section_id from appointment_sections where job=?""",(cursor.lastrowid,job_id))
        self.db.execute("update schedules set job=?,anchor=? where job=?",(cursor.lastrowid,due,job_id))
        if cap:
            self.db.execute("update series_caps set job=?,remaining=remaining-1 where job=?",
                            (cursor.lastrowid,job_id))
        self.db.execute("insert into events values(?,?)",(int(time.time()),f"任务 #{job_id} 已生成下期预约 #{cursor.lastrowid}"))
    def attach_created(self,jid,tid):
        """Commit the new ID before configuration or any turn request."""
        if not isinstance(tid,str) or not tid.strip():
            raise ValueError("缺少新会话编号")
        with self.lock,self.db:
            changed=self.db.execute("""update jobs set thread_id=?,note='已记录新会话，正在核对配置'
                where id=? and account=? and kind='new' and state='sending'
                and coalesce(thread_id,'')='' and coalesce(turn_id,'')=''
                and not exists (select 1 from jobs other where other.thread_id=?)""",
                (tid,jid,self.get("account"),tid))
            if not changed.rowcount:
                raise ValueError("新会话或预约状态已变化")
    def defer_active_writer(self,job,now,delays,interval=180,*,unverified_build=""):
        """Persist retries for an exact pre-receipt active-writer conflict until it clears."""
        if not delays or any(type(delay) is not int or delay<=0 for delay in delays):
            raise ValueError("active-writer retry delays must be positive integers")
        if type(interval) is not int or not 120<=interval<=300:
            raise ValueError("active-writer retry interval must be 120 to 300 seconds")
        jid=job["id"]
        with self.lock,self.db:
            row=self.db.execute("""select kind,state,account,thread_id,turn_id,writer_retries
                from jobs where id=?""",(jid,)).fetchone()
            if (not row or row["state"]!="sending" or row["kind"]!="resume" or
                    row["account"]!=job.get("account") or row["account"]!=self.get("account") or
                    row["thread_id"]!=job.get("thread_id") or row["turn_id"]!=job.get("turn_id") or
                    not row["thread_id"] or not row["turn_id"]):
                return None
            if self.db.execute("select 1 from pending_receipts where job=?",(jid,)).fetchone():
                return None
            previous=max(0,int(row["writer_retries"] or 0))
            count=min(MAX_ACTIVE_WRITER_RETRIES,previous+1)
            if count<=len(delays):
                delay=delays[count-1]
                cadence=f"第 {count}/{len(delays)} 次自动复核将在 {delay} 秒后重试"
            else:
                delay=interval
                cadence=f"已持续占用 {count} 次，将每约 {delay//60} 分钟自动复核并重试"
            recovery="网络状态已恢复" if job.get("network") else "额度已恢复"
            note=f"{recovery}，原对话仍被 Codex 占用，正文未发送。{cadence}。可随时暂停或取消。"
            if unverified_build:
                note+=f" Codex {unverified_build} 的原生队列尚未通过兼容验收；仅重试原会话直连。"
            cur=self.db.execute("""update jobs set state='wait',due=?,note=?,writer_retries=?
                where id=? and state='sending' and kind='resume' and account=? and thread_id=? and turn_id=?
                and not exists (select 1 from pending_receipts where job=?)""",
                (now+delay,note,count,jid,job["account"],job["thread_id"],job["turn_id"],jid))
            if not cur.rowcount:
                return None
            if self.get("notifications"):
                self.alerts.append(f"任务 #{jid} · "+note)
            return {"state":"wait","count":count,"delay":delay,"note":note}
    def prepare_receipt(self,jid,tid,previous,text,*,actual_appointment=None,native_queue=False):
        nonce=str(uuid.uuid4())
        with self.lock,self.db:
            row=self.db.execute("select state,thread_id,turn_id,submission,account from jobs where id=?",(jid,)).fetchone()
            if not tid or not row or tuple(row)!=("sending",tid,previous,"not_sent",self.get("account")):
                raise RuntimeError("提交前任务标识已变化")
            if native_queue:
                kind=self.db.execute("select kind,network,followup_due from jobs where id=?",(jid,)).fetchone()
                if actual_appointment is not None or not previous or tuple(kind)!=("resume",0,0):
                    raise ValueError("仅额度恢复任务可保留原生队列回执")
            if actual_appointment is not None:
                model,effort=actual_appointment
                saved=self.db.execute("select kind,model,effort from jobs where id=?",(jid,)).fetchone()
                if (saved["kind"]!="new" or not model or not effort
                        or saved["model"] not in ("",model) or saved["effort"] not in ("",effort)):
                    raise ValueError("新预约解析后的模型或推理强度未通过安全核验")
                self.db.execute("insert into appointment_defaults values(?,?,?)",
                                (jid,not saved["model"],not saved["effort"]))
                self.db.execute("update jobs set model=?,effort=? where id=?",(model,effort,jid))
            self.db.execute("""insert into pending_receipts
                (job,nonce,thread,previous,prompt,retry_at,native_queue_intent) values(?,?,?,?,?,0,?)""",
                (jid,nonce,tid,previous,text,int(bool(native_queue))))
            self.db.execute("update jobs set submission='unknown' where id=?",(jid,))
        return nonce
    def external_resume(self,job, observed, status):
        """An unsubmitted resume is obsolete once the same thread advances."""
        prior=job.get("turn_id")
        if (not isinstance(observed,str) or not observed or observed==prior
                or status not in ("running","completed","runtime","stopped","failed","quota",
                                  "network","budget","auth","permission","model","context")):
            return False
        progress={"running":"新轮次正在运行","completed":"新轮次已完成","stopped":"新轮次已停止"}
        note=f"原会话已由外部接手，{progress.get(status,'已有其他轮次')}；CCC 未发送，不再自动重复。这不计作自动续作成功。"
        with self.lock,self.db:
            cur=self.db.execute("""update jobs set state='stop',note=?
                where id=? and state=? and kind='resume' and submission='not_sent' and hidden_at=0
                and account=? and thread_id=? and turn_id=?
                and not exists(select 1 from pending_receipts where job=?)""",
                (note,job["id"],job["state"],self.get("account"),job["thread_id"],prior,job["id"]))
            if not cur.rowcount:
                return False
            self.db.execute("delete from quota_waits where job=?",(job["id"],))
            self.db.execute("insert into events values(?,?)",(int(time.time()),f"#{job['id']} "+note))
            if self.get("notifications"):
                self.alerts.append(f"任务 #{job['id']} · "+note)
            return True
    def confirm_native_resume_queue(self,jid,tid,previous,queue_id):
        """Persist native queue admission without treating it as a started turn."""
        if not isinstance(queue_id,str) or not queue_id or len(queue_id)>128:
            return False
        with self.lock,self.db:
            cur=self.db.execute("""update jobs set state='check',
                note='续作提示词已交给 Codex 原会话队列，等待新轮次回执；不会重发'
                where id=? and kind='resume' and state='sending' and submission='unknown'
                and account=? and thread_id=? and turn_id=?
                and exists (select 1 from pending_receipts where job=? and thread=? and previous=?
                            and native_queue_intent=1 and native_queue_id='')""",
                (jid,self.get("account"),tid,previous,jid,tid,previous))
            if not cur.rowcount:
                return False
            restore=self._new_restore(self.get("account"),time.time(),None,"已交给原会话队列")
            self.db.execute("""update pending_receipts set native_queue_id=?,restore_row=?
                where job=?""",(queue_id,restore.lastrowid,jid))
            return True
    def receipt_status(self,jid):
        with self.lock:
            row=self.db.execute("""select p.nonce,p.tries,p.retry_at from pending_receipts p
                join jobs j on j.id=p.job where p.job=? and j.state='check'""",(jid,)).fetchone()
            return dict(row) if row else None
    def request_receipt(self,jid,nonce):
        with self.lock,self.db:
            return bool(self.db.execute("""update pending_receipts set retry_at=0
                where job=? and nonce=? and exists (select 1 from jobs j where j.id=job
                and j.state='check' and j.account=?)""",(jid,nonce,self.get("account"))).rowcount)
    def pending(self,now,*,exclude_kinds=()):
        excluded=frozenset(exclude_kinds)
        with self.lock:
            row=self.db.execute("""select p.*,j.account,j.kind from pending_receipts p join jobs j on j.id=p.job
                where j.state='check' and p.retry_at<=? and p.thread=j.thread_id and p.previous=j.turn_id
                and j.account=? and not (? and j.kind='resume') and not (? and j.kind='new')
                order by p.retry_at,p.job limit 1""",
                (now,self.get("account"),"resume" in excluded,"new" in excluded)).fetchone()
            return dict(row) if row else None
    def defer_receipt(self,record,now):
        with self.lock,self.db:
            if record.get("account",self.get("account"))!=self.get("account"):
                return False
            changed=self.db.execute("""update pending_receipts set retry_at=?
                where job=? and nonce=?""",(now+60,record["job"],record["nonce"]))
            if changed.rowcount:
                self.db.execute("""update jobs set note='回执读取不完整，稍后只读复核，未重发'
                    where id=? and state='check'""",(record["job"],))
    def _checked_native_receipt(self,record):
        return self.db.execute("""select p.tries,p.restore_row from pending_receipts p
            join jobs j on j.id=p.job where p.job=? and p.nonce=? and p.thread=? and p.previous=?
            and p.native_queue_intent=1 and j.account=? and j.kind='resume' and j.state='check'
            and j.submission='unknown' and j.thread_id=p.thread and j.turn_id=p.previous""",
            (record["job"],record["nonce"],record["thread"],record["previous"],self.get("account"))).fetchone()
    def record_native_queue_observation(self,record,status,now):
        """Record readback, never treating a missing queue row as non-delivery."""
        note={
            "queued":"原生队列仍存有这条续作，尚未确认新轮次；不会重发",
            "absent":"原生队列中未见该条，尚不能确认启动或撤回；只核对回执，不会重发",
            "unavailable":"暂无法读取该条原生队列；只核对回执，不会重发",
            "withdrawal_uncertain":"原生队列撤回结果未知；继续核对，不会重发",
        }.get(status)
        if note is None:
            raise ValueError("未知原生队列观察状态")
        with self.lock,self.db:
            row=self._checked_native_receipt(record)
            if row is None:
                return False
            delay=(30,120,600,1800)[min(row["tries"],3)]
            self.db.execute("update pending_receipts set retry_at=?,tries=tries+1 where job=? and nonce=?",
                            (now+delay,record["job"],record["nonce"]))
            self.db.execute("update jobs set note=? where id=?",(note,record["job"]))
            return True
    def retire_withdrawn_native_queue(self,record,now):
        """Finalize only after the caller has confirmed exact native queue deletion."""
        note="原会话已由外部接手；已撤回 CCC 原生队列中尚未执行的提示词，不再发送。"
        outcome="已撤回原生队列"
        with self.lock,self.db:
            row=self._checked_native_receipt(record)
            if row is None:
                return False
            jid=record["job"]
            self.db.execute("update jobs set state='stop',submission='not_sent',note=? where id=?",(note,jid))
            changed=self.db.execute("update restores set outcome=? where rowid=? and turn is null",
                                    (outcome,row["restore_row"]))
            if not changed.rowcount:
                self._new_restore(self.get("account"),now,None,outcome)
            self.db.execute("delete from pending_receipts where job=? and nonce=?",(jid,record["nonce"]))
            self.db.execute("insert into events values(?,?)",(int(now),f"#{jid} "+note))
            if self.get("notifications"):
                self.alerts.append(f"任务 #{jid} · "+note)
            return True
    def reconcile(self,record,turn,now,*,interleaved=False):
        with self.lock,self.db:
            jid=record["job"]
            saved=self.db.execute("""select p.*,j.kind,j.followup_due from pending_receipts p join jobs j on j.id=p.job
                where p.job=? and p.nonce=? and j.state='check' and j.account=? and j.submission='unknown'
                and j.thread_id=p.thread and j.turn_id=p.previous""",
                (jid,record["nonce"],self.get("account"))).fetchone()
            if saved is None or (interleaved and (not saved["native_queue_intent"] or saved["kind"]!="resume")):
                return False
            if not turn or turn==saved["previous"]:
                delay=(30,120,600,1800)[min(saved["tries"],3)]
                self.db.execute("update pending_receipts set retry_at=?,tries=tries+1 where job=?",(now+delay,jid))
                note=("Codex 已接收续作排队，尚未确认新轮次；不会重发" if saved["native_queue_id"]
                      else "未匹配到回执，只读复核中，未重发")
                self.db.execute("update jobs set note=? where id=? and state='check'",(note,jid))
                return False
            state="stop" if interleaved else "running"
            note=("原会话已由外部接手；其他轮次先启动，CCC 的排队提示词随后也启动了。"
                  "不计作自动续作成功，不会重发。" if interleaved else "已找回回执，继续跟踪")
            cur=self.db.execute("""update jobs set state=?,submission='accepted',turn_id=?,sent=?,note=?
                where id=? and state='check' and thread_id=? and turn_id=? and submission='unknown' and account=?""",
                (state,turn,saved["prompt"],note,jid,saved["thread"],saved["previous"],self.get("account")))
            if not cur.rowcount:
                return False
            if saved["kind"]=="resume" and not saved["followup_due"]:
                outcome="外部先接手，队列后启动" if interleaved else "已启动"
                changed=self.db.execute("update restores set turn=?,outcome=? where rowid=? and turn is null",
                    (turn,outcome,saved["restore_row"]))
                if not changed.rowcount:
                    self._new_restore(self.get("account"),now,turn,outcome)
            self.db.execute("delete from pending_receipts where job=? and nonce=?",(jid,record["nonce"]))
            if interleaved:
                self.db.execute("insert into events values(?,?)",(int(now),f"#{jid} "+note))
                if self.get("notifications"):
                    self.alerts.append(f"任务 #{jid} · "+note)
            return True
    def restore_tracking(self,job):
        """Restore observation only. Never return an accepted job to the send queue."""
        if (job.get("note") not in TRACKING_NOTES or not job.get("turn_id")
                or not job.get("thread_id") or not job.get("sent")):
            return False
        with self.lock,self.db:
            if self.get("paused") or self.get("account")!=job["account"]:
                return False
            cur=self.db.execute("""update jobs set state='running',
                note='已核对原轮次，恢复跟踪，未重发'
                where id=? and state='check' and submission='accepted' and hidden_at=0
                and account=? and thread_id=? and turn_id=? and kind=? and note=? and sent=?
                and not exists(select 1 from pending_receipts where job=? or thread=?)
                and not exists(select 1 from jobs other where other.id!=? and other.thread_id=?
                    and (other.state in ('sending','running') or other.submission='unknown'))""",
                (job["id"],job["account"],job["thread_id"],job["turn_id"],job["kind"],job["note"],
                 job["sent"],job["id"],job["thread_id"],job["id"],job["thread_id"]))
            if not cur.rowcount:
                return False
            if job["kind"]=="resume":
                self.db.execute("update restores set outcome='已启动' where turn=? and outcome='需核对'",
                                (job["turn_id"],))
            self.db.execute("insert into events values(?,?)",
                            (int(time.time()),f"#{job['id']} 已核对原轮次，恢复跟踪，未重发"))
            return True

    def change(self,job_id,expected,**fields):
        if "state" in fields and fields["state"] not in STATES:
            raise ValueError("未知任务状态")
        if not fields or set(fields)-set("state title prompt cwd model effort thread_id turn_id due note sent attempts kind source network folder priority permission_fingerprint".split()):
            raise ValueError("任务字段不正确")
        with self.lock,self.db:
            state=fields.get("state")
            current=self.db.execute("select submission,permission_fingerprint,kind from jobs where id=? and state=?",
                                    (job_id,expected)).fetchone()
            if not current:
                return False
            submission=current["submission"]
            if "permission_fingerprint" in fields:
                fingerprint=fields["permission_fingerprint"]
                if (expected!="running" or current["kind"]!="new" or fields.get("kind")!="resume"
                        or state not in ("wait","pause") or current["permission_fingerprint"] is not None
                        or not isinstance(fingerprint,str) or len(fingerprint)!=64
                        or any(c not in "0123456789abcdef" for c in fingerprint)):
                    return False
            pending=self.db.execute("select 1 from pending_receipts where job=?",(job_id,)).fetchone()
            if (pending or submission=="unknown") and state not in (None,"check","running"):
                return False
            if state=="sending" or (expected=="running" and state in ("wait","pause")):
                fields["submission"]="not_sent"
            elif state=="running":
                fields["submission"]="accepted"
            assignments=",".join(k+"=?" for k in fields)
            cur=self.db.execute("update jobs set "+assignments+" where id=? and state=?",
                                (*fields.values(),job_id,expected))
            if cur.rowcount and (state in ("sending","cancel","stop") or "due" in fields):
                self.db.execute("delete from quota_waits where job=?",(job_id,))
                self.save_reset_trigger(job_id,None)
            if cur.rowcount and state and state!='check':
                self.db.execute("delete from pending_receipts where job=?",(job_id,))
            if cur.rowcount and (state=="running" or (expected=="pause" and state=="wait")):
                self.db.execute("update jobs set writer_retries=0 where id=?",(job_id,))
            if cur.rowcount and expected=="running" and state=="done":
                self._advance(job_id)
            if cur.rowcount and state in ("stop","cancel"):
                self.db.execute("delete from step_review where child=?",(job_id,))
                self.db.execute("delete from schedules where job=?",(job_id,))
                self.db.execute("delete from series_caps where job=?",(job_id,))
            if cur.rowcount and state and expected in ("sending","running"):
                row=self.db.execute("select kind,turn_id,followup_due,account from jobs where id=?",(job_id,)).fetchone()
                if expected=="sending" and row["kind"]=="resume" and not row["followup_due"] and state in ("running","check"):
                    result=self._new_restore(row["account"],time.time(),row["turn_id"] if state=="running" else None,
                         "已启动" if state=="running" else
                         ("提交未确认" if pending or submission=="unknown" else "发送前阻断"))
                    if state=="check":
                        self.db.execute("update pending_receipts set restore_row=? where job=?",(result.lastrowid,job_id))
                elif expected=="running":
                    self.db.execute("update restores set outcome=? where turn=? and outcome='已启动'",
                        ({"done":"轮次结束","wait":"再次中断","pause":"重试暂停","stop":"停止","check":"需核对"}.get(state,"需核对"),row["turn_id"]))
            if cur.rowcount and self.get("notifications") and (state in ("check","done","stop") or
                    (state in ("wait","pause") and expected in ("sending","running"))):
                self.alerts.append(f"任务 #{job_id} · "+(fields.get("note") or STATES[state]))
            return bool(cur.rowcount)
    def edit(self,job_id,**fields):
        with self.lock:
            row=next(j for j in self.jobs() if j["id"]==job_id)
            if row["account"]!=self.get("account"):
                raise ValueError("工作区已切换，请回原工作区操作")
            if row.get("followup_due") and "prompt" in fields and not fields["prompt"].strip():
                raise ValueError("原会话预约的正文不能为空")
            trigger_supplied="reset_trigger" in fields or "due" in fields
            trigger=fields.pop("reset_trigger",None)
            self.validate_reset_trigger(trigger,fields.get("due",row["due"]),row["thread_id"])
            parent=fields.pop("parent_id",row["parent_id"])
            if row["review_parent"] and parent!=row["parent_id"]:
                raise ValueError("需确认前一步的任务不可更换前置任务。")
            from .native_sections import valid_id
            section_id=fields.pop("section_id",row["section_id"])
            if section_id!=row["section_id"] and (
                    row["thread_id"] or section_id!="" and not valid_id(section_id)):
                raise ValueError("已关联会话不可更换分区，或所选 Codex 分区无效")
            pattern=fields.pop("pattern",None)
            effective=row["pattern"] if pattern is None else pattern
            remaining=fields.pop("remaining",row["remaining"] if effective else 0)
            self.validate_count(remaining,effective)
            deadline=fields.pop("deadline",row["deadline"])
            self.validate_deadline(deadline,0 if row["thread_id"] else fields.get("due",row["due"]),
                                   row["pattern"] if pattern is None else pattern)
            if pattern is not None and row["thread_id"]:
                raise ValueError("已关联的会话不可变更周期")
            if pattern:
                fields["due"]=self._anchor(fields.get("due",row["due"]),pattern)
            if parent:
                from .dependency import validate
                validate(job_id,parent,self.current_jobs())
            if "group" in fields:
                fields["folder"]=fields.pop("group").strip()
            if row["state"] not in ("wait","pause") or (row["thread_id"] and set(fields)-{"prompt","priority","folder"}):
                raise ValueError("当前仅允许编辑等待中的内容，原会话只可改续接词")
            if set(fields)-{"title","prompt","cwd","model","effort","priority","folder","due"}:
                raise ValueError("不可编辑此字段")
            if not row["thread_id"]:
                if any(not v.strip() for k,v in fields.items() if k in {"prompt","cwd"}):
                    raise ValueError("任务内容和工作目录不能为空")
                if not fields.get("model",row["model"]).strip() and fields.get("effort",row["effort"]):
                    raise ValueError("指定推理强度前请先选择模型")
            with self.db:
                if trigger_supplied:
                    anchor_due=fields.get("due",row["due"])
                    if trigger and anchor_due!=self._reset_due(trigger[1]):
                        trigger=None  # Keep workdays' explicit calendar restriction.
                    if not (trigger and (trigger[0],trigger[1])==(row["reset_window"],row["reset_anchor"])
                            and anchor_due==row["due"]):
                        self.save_reset_trigger(job_id,trigger)
                if section_id!=row["section_id"]:
                    self.db.execute("delete from appointment_sections where job=?",(job_id,))
                    if section_id:
                        self.db.execute("insert into appointment_sections values(?,?)",(job_id,section_id))
                if deadline!=row["deadline"]:
                    self.db.execute("delete from deadlines where job=?",(job_id,))
                    if deadline:
                        self.db.execute("insert into deadlines values(?,?)",(job_id,deadline))
                    self.db.execute("update jobs set note='' where id=? and state='pause' and note like '已过最迟提交%'",(job_id,))
                if remaining!=row["remaining"]:
                    self.db.execute("delete from series_caps where job=?",(job_id,))
                    if remaining:
                        self.db.execute("insert into series_caps values(?,?)",(job_id,remaining))
                if fields:
                    sql=",".join(k+"=?" for k in fields)
                    self.db.execute("update jobs set "+sql+" where id=?",(*fields.values(),job_id))
                    self.db.execute("update jobs set writer_retries=0 where id=?",(job_id,))
                self.db.execute("insert or replace into dependencies values(?,?)",(job_id,parent))
                if pattern is not None:
                    self.db.execute("delete from schedules where job=?",(job_id,))
                    if pattern:
                        self.db.execute("insert into schedules values(?,?,?,?)",
                                        (job_id,pattern,fields["due"],fields.get("prompt",row["prompt"])))
                elif row["pattern"] and not row["thread_id"] and "prompt" in fields:
                    self.db.execute("update schedules set original=? where job=?",(fields["prompt"],job_id))
            return True
    def action(self,job_id,op,*,confirmed_nonce=None):
        with self.lock,self.db:
            rows=self.current_jobs()
            row=next((j for j in rows if j["id"]==job_id),None)
            if not row:
                return False
            state=row["state"]
            if op in ("up","down") and state in ("wait","pause"):
                group=[r for r in rows if r["state"] in ("wait","pause") and r["kind"]==row["kind"] and r["priority"]==row["priority"]]
                i=group.index(row)+(1 if op=="down" else -1)
                if 0<=i<len(group):
                    other=group[i]
                    self.db.executemany("update jobs set pos=? where id=?",[(row["pos"],other["id"]),(other["pos"],job_id)])
                    return True
                return False
            choices={"pause":{"wait"},"wait":{"pause","check"},"cancel":{"wait","pause","check"}}
            if state not in choices.get(op,set()):
                return False
            if op=="cancel":
                if row["account"]!=self.get("account"):
                    return False
                has_receipt=self.db.execute("select 1 from pending_receipts where job=?",(job_id,)).fetchone()
                if has_receipt or (state=="check" and (row["attempts"] or row["sent"])):
                    return False
            if op=="wait":
                if (confirmed_nonce or self.receipt_status(job_id) or row["submission"]=="unknown"
                        or (state=="check" and row["submission"]!="not_sent")
                        or row["account"]!=self.get("account")):
                    return False
                if state=="pause" and row["attempts"]:
                    return self.change(job_id,state,state="wait",note="",attempts=0)
            return self.change(job_id,state,state=op,note="")
    def remove_task(self,job_id):
        """Soft-hide a safe task without losing its history or deduplication key."""
        with self.lock,self.db:
            row=next((j for j in self.jobs() if j["id"]==job_id),None)
            if not row or row["account"]!=self.get("account") or row["state"] not in ("wait","pause","check","cancel"):
                return False
            has_receipt=self.db.execute("select 1 from pending_receipts where job=?",(job_id,)).fetchone()
            if (has_receipt or row["submission"]=="unknown" or
                    (row["state"] in ("check","cancel") and (row["attempts"] or row["sent"]))):
                return False
            linked=self.db.execute("""select 1 from dependencies where child=? or parent=?
                union all select 1 from step_review where child=? or parent=? limit 1""",
                (job_id,job_id,job_id,job_id)).fetchone()
            if linked:
                return False
            if row["state"]=="cancel":
                cur=self.db.execute("update jobs set hidden_at=? where id=? and state='cancel' and hidden_at=0",
                                    (int(time.time()),job_id))
            else:
                cur=self.db.execute("update jobs set state='cancel',note='',hidden_at=? where id=? and state=? and hidden_at=0",
                                    (int(time.time()),job_id,row["state"]))
            if not cur.rowcount:
                return False
            return True
    def close(self):
        with self.lock:
            self.db.close()
