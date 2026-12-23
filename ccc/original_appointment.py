"""Book an explicit, one-shot message on an idle existing native Codex thread.

This is a CCC queue producer, not an alternative prompt sender. Booking calls
only read-only native methods; the running CCC scheduler owns all dispatch.
"""
from contextlib import closing, contextmanager
import argparse
import os
from pathlib import Path
import sqlite3
import threading

from . import sessions
from .catalog import model_route
from .detect import Watch
from .guard import permission_fingerprint
from .quota import _account_hash
from .rpc import Rpc
from .store import Store


@contextmanager
def booking_client(path):
    """Append via the running app's schema without replaying its startup recovery."""
    uri=Path(path).resolve().as_uri()+"?mode=rw"
    with closing(sqlite3.connect(uri,uri=True,timeout=5)) as db:
        db.row_factory=sqlite3.Row
        if "followup_due" not in {row[1] for row in db.execute("pragma table_info(jobs)")}:
            raise RuntimeError("请先启动支持原会话预约的 CCC 版本")
        # Only the scheduler opens the ordinary Store and performs recovery.
        # Expose the already-initialized queue writer; no migrations or settings writes.
        store=Store.__new__(Store)
        store.db,store.lock=db,threading.RLock()
        yield store


def book(store,rpc,*,thread_id,expected_turn_id,title,prompt,not_before,watch=None):
    """Verify account, native thread/turn and policy; return job id (None=conflict)."""
    if not isinstance(prompt,str) or not prompt.strip() or not isinstance(title,str) or not title.strip():
        raise ValueError("请指定预约名称和非空正文")
    if type(not_before) is not int or not 0<not_before<4102444800:
        raise ValueError("请指定最早提交时间（Unix 秒）")
    identity=rpc.call("account/read",{"refreshToken":False})
    limits=rpc.call("account/rateLimits/read",{"excludeResetCreditDetails":True})
    owner=limits.get("accountId") if isinstance(limits,dict) else None
    key=_account_hash(identity,owner)
    if not isinstance(owner,str) or not owner or not key or key!=store.get("account") or store.get("pool")!="codex":
        raise PermissionError("当前账户与 CCC 记录不符，或不是 Codex 额度池")
    watch=watch or Watch()
    if store.get("profile_user"):
        from .workspaces import verify_bound_user
        verify_bound_user(store,identity,owner,[limits])
        if isinstance(watch,Watch):
            watch.profile_user=store.get("profile_user")
    current=sessions.inspect_thread(rpc,thread_id)
    if (not expected_turn_id or current.get("thread_id")!=thread_id
            or current.get("turn_id")!=expected_turn_id or current.get("status")!="completed"):
        raise ValueError("必须选择原会话最后一个已完成轮次；当前状态或轮次已变")
    if not current.get("model") or model_route(current["model"])!="native" or not current.get("effort"):
        raise ValueError("原会话的原生模型/推理强度无法核实")
    sessions._require_empty_owner_queue(rpc,thread_id)
    stamp=permission_fingerprint(*watch.permissions(thread_id,owner))
    return store.add(title,prompt,current["cwd"],current["model"],current["effort"],
                     thread_id=thread_id,turn_id=expected_turn_id,due=not_before,account=key,
                     permission_fingerprint=stamp,_followup=True)


def main(argv=None):
    parser=argparse.ArgumentParser(description="仅登记预约；由运行中的 CCC 到时复核并向指定原会话发一条消息。")
    parser.add_argument("--thread",required=True)
    parser.add_argument("--after-turn",required=True,help="已经完成的最后一轮 ID")
    parser.add_argument("--not-before",type=int,required=True,help="最早提交时间，Unix 秒")
    parser.add_argument("--title",required=True)
    parser.add_argument("--prompt-file",type=Path,required=True,help="本机 UTF-8 预约正文")
    args=parser.parse_args(argv)
    text=args.prompt_file.read_text(encoding="utf-8-sig")
    db=Path(os.environ["LOCALAPPDATA"])/"CodexControlCenter"/"ccc.sqlite3"
    with booking_client(db) as store, Rpc(isolated=True) as rpc:
        jid=book(store,rpc,thread_id=args.thread,expected_turn_id=args.after_turn,title=args.title,
                 prompt=text,not_before=args.not_before)
        if jid is None:
            parser.exit(2,"已有同目标预约、待确认提交或重复的原轮次；未创建或再次发送。\n")
        print(f"CCC #{jid} 原会话预约已登记（正文尚未发送）")


if __name__=="__main__":
    main()
