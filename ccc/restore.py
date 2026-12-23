"""Recover standalone appointment drafts into an existing, unchanged queue."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from .catalog import model_route
from .native_sections import valid_id

FIELDS=("title","prompt","cwd","model","effort","account","due","priority","folder")

def _key(row):
    return tuple(row[k] for k in FIELDS[:7])+(row.get("section_id",""),)

def _valid(row,owner):
    if (not owner or row["account"]!=owner or type(row["id"]) is not int
            or row["id"]<=0 or type(row["priority"]) is not int or row["priority"] not in (0,1,2)
            or type(row["due"]) not in (int,float) or not 0<=row["due"]<4102444800):
        return False
    for name,limit in (("title",500),("prompt",100000),("cwd",4096),
                       ("model",200),("effort",64),("folder",300)):
        value=row[name]
        if (not isinstance(value,str) or "\0" in value or len(value)>limit
                or (name in ("prompt", "cwd") and not value.strip())):
            return False
    section_id=row.get("section_id","")
    if section_id!="" and not valid_id(section_id):
        return False
    return (((not row["model"] and not row["effort"]) or model_route(row["model"]) is not None)
            and Path(row["cwd"]).is_absolute()
            and not row["cwd"].startswith(("\\\\","//")))

def preview(store,filename):
    owner=store.get("account")
    if not owner:
        raise ValueError("请先刷新并确认当前账户。")
    path=Path(filename).resolve(strict=True)
    if path.samefile(store.path):
        raise ValueError("不能将当前任务库作为备份导入。")
    if path.stat().st_size>128*1024*1024:
        raise ValueError("请选择不超过 128 MB 的本地备份。")
    seen={_key(j) for j in store.jobs()}
    rows=[]
    size=0
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        db.execute("pragma trusted_schema=off")
        db.execute("pragma query_only=on")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,2*1024*1024)
        if db.execute("pragma quick_check").fetchone()!=("ok",):
            raise ValueError("备份校验未通过。")
        tables={r[0] for r in db.execute("select name from pragma_table_list where type='table' and schema='main'")}
        if not {"jobs","cfg","schedules","dependencies"}<=tables:
            raise ValueError("请选择含预约与依赖关系的 CCC 任务库备份。")
        account=db.execute("select v from cfg where k='account'").fetchone()
        if not account:
            raise ValueError("备份与当前账户不符。")
        if json.loads(account[0])!=owner:
            # A backup taken in Business can contain this user's Plus drafts.
            # Only these drafts are eligible, even after the active login moves.
            principal=db.execute("select v from cfg where k='profile_user'").fetchone()
            if (not store.get("profile_user") or not principal
                    or json.loads(principal[0])!=store.get("profile_user") or "workspaces" not in tables
                    or not db.execute("select 1 from workspaces where account=? and pool=?",
                                      (owner,store.get("pool"))).fetchone()):
                raise ValueError("备份与当前账户不符。")
        total=db.execute("select count(*) from jobs").fetchone()[0]
        if total>20000:
            raise ValueError("任务库过大，无法在界面内预览。")
        db.row_factory=sqlite3.Row
        deadlines=dict(db.execute("select job,expires from deadlines")) if "deadlines" in tables else {}
        sections=dict(db.execute("select job,section_id from appointment_sections limit 20001")) if "appointment_sections" in tables else {}
        if len(sections)>20000:
            raise ValueError("备份分区记录过多。")
        for row in db.execute("""select id,title,prompt,cwd,model,effort,account,due,priority,folder
            from jobs where kind='new' and state in ('wait','pause') and thread_id='' and turn_id=''
            and sent='' and network=0 and source is null
            and id not in (select job from schedules)
            and id not in (select child from dependencies where parent>0
                union select parent from dependencies where parent>0)
            order by pos,id"""):
            row=dict(row,section_id=sections.get(row["id"],""))
            if not _valid(row,owner) or _key(row) in seen:
                continue
            size+=len(row["prompt"])
            if size>4000000 or len(rows)>=1000:
                raise ValueError("一次最多导入 1000 项，提示词共 400 万字以内。")
            seen.add(_key(row))
            deadline=deadlines.get(row["id"],0)
            store.validate_deadline(deadline,0,"")
            rows.append(dict(row,deadline=deadline))
    return rows,total-len(rows)

def apply(store,rows):
    count=0
    with store.lock,store.db:
        owner=store.get("account")
        seen={_key(j) for j in store.jobs()}
        for row in rows:
            if not _valid(row,owner):
                raise ValueError("账户或预约内容已变化，请重新预览。")
            if _key(row) in seen:
                continue
            deadline=row.get("deadline",0)
            store.validate_deadline(deadline,0,"")
            cur=store.db.execute("""insert into jobs(kind,state,pos,title,prompt,cwd,model,effort,
                account,due,priority,folder,note) values('new','pause',
                (select coalesce(max(pos),0)+1 from jobs),?,?,?,?,?,?,?,?,?,'来自备份，请检查内容和目录后再排队')""",
                tuple(row[k] for k in FIELDS))
            if deadline:
                store.db.execute("insert into deadlines values(?,?)",(cur.lastrowid,deadline))
            if row.get("section_id"):
                store.db.execute("insert into appointment_sections values(?,?)",(cur.lastrowid,row["section_id"]))
            seen.add(_key(row))
            count+=1
    return count
