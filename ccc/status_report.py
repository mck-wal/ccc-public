"""Summarize local scheduler evidence without exposing chat or account data."""
from datetime import datetime
from .clock_ui import format_dt, format_ts
import time

from .overview import opening_wait_caption, summary
from . import __version__


def _stamp(ts):
    try:
        return format_ts(ts,"%m-%d %H:%M:%S") if ts else "暂无记录"
    except (TypeError,ValueError,OverflowError,OSError):
        return "时间无效"


def _window(q,key):
    used=q.get(key+"_used")
    if type(used) not in (int,float) or q.get("state")=="unknown":
        return "暂时无法确认"
    left=max(0,100-used)
    if key=="five" and q.get("state")=="idle":
        return f"剩余 {left:g}%，尚未开始计时"
    return f"剩余 {left:g}%，预计 {_stamp(q.get(key+'_reset'))} 重置"


def _timer(q,anchor,paused,enabled,now,diagnostics):
    if enabled and not paused and not diagnostics.get("quota_unavailable") and q.get("state")=="active":
        reset=q.get("five_reset")
        return ("窗口正在计时，无需再次触发" if type(reset) in (float,int) and reset>now
                else "等待重新核实当前窗口")
    return opening_wait_caption(q,anchor,enabled=enabled,paused=paused,now=now,diagnostics=diagnostics)


def render(store,now=None):
    now=time.time() if now is None else now
    with store.lock:
        get=store.get
        q=get("quota")
        anchor=get("last_anchor")
        paused=get("paused")
        end=get("pause_until")
        owner=get("account")
        last=get("last_probe")
        due=get("next_probe")
        active_jobs,elsewhere=store.workspace_queue()
        queue,_=summary(active_jobs,q,paused)
        evidence=dict(store.diagnostics)
        recovery=get("recovery")
        timer=_timer(q,anchor,paused,get("timer"),now,evidence)
        waiting=store.db.execute("""select count(*) from pending_receipts p
            join jobs j on j.id=p.job where j.account=?""",(owner,)).fetchone()[0]
        retry=get("retry_limit")
        scan=evidence.get("scan")
        rows=[
            f"Codex Control Center · 本机版本 {__version__}",
            "",
            "额度与窗口",
            "当前工作区    "+(store.workspace_label(owner) if owner and q.get("account")==owner else "待核实"),
            "五小时    "+_window(q,"five"),
            "每周       "+_window(q,"week"),
            "上次读数    "+_stamp(last)+"    预计下次    "+(_stamp(due) if due>now else "等待读取"),
             "空闲时自动开启五小时窗口    "+timer,
        ]
        if get("timer") and evidence.get("luna_opening") in ("running","unknown","waiting","pipe_busy"):
            rows.append("LUNA 开窗互斥    "+("LUNA 正在接管，续作及预约不受影响" if evidence["luna_opening"]=="running" else "暂缓开窗，等候本机状态核实"))
        if q.get("reason") or evidence.get("workspace_error"):
            rows.append("暂停提交原因    "+(evidence.get("workspace_error") or q["reason"]))
        if owner and anchor.get("account")==owner:
            rows.append("上次计时提交记录    "+_stamp(anchor.get("at")))
        closed=evidence.get("codex_desktop")=="closed"
        if closed:
            rows.append("Codex 已关闭 · "+("后台暂未读到额度，稍后自动复查。" if evidence.get("quota_unavailable")
                                       else "CCC 后台独立运行。"))
        if evidence.get("probe_errors") and not closed:
            rows.append(f"连续 {evidence['probe_errors']} 次后台检查未完成，正在重试。")
        if evidence.get("monitor_retry"):
            rows.append("轮次跟踪断开，计划只读复核    "+_stamp(evidence["monitor_retry"]))
        if last and now-last>180 and not closed:
            rows.append("读数已超过三分钟，请刷新额度或检查本机连接。")
        rows.extend(["","任务调度",queue])
        if elsewhere:
            rows.append(f"其他工作区有 {elsewhere} 项未结束，切回后核对原任务。")
        if paused and end:
            rows.append("计划恢复调度    "+_stamp(end))
        rows.extend([
            "自动执行已预约的对话    "+("已开启" if get("queue") else "未开启"),
             "额度恢复后继续原会话    "+("已开启" if recovery else "未开启"),
            "续作范围    "+(f"仅允许列表内 {len(get('allow_threads'))} 个会话" if get("only_listed") else "符合条件的本机原生会话"),
            f"续作排除    {len(get('skip_threads'))} 个会话，{len(get('skip_models'))} 个模型",
            "上次成功扫描中断    "+_stamp(scan) if recovery else "中断扫描未启用",
             "网络或服务中断后重试原会话    "+("已开启" if recovery and get("network") else "未开启或等待启用额度恢复续作"),
            "自动重试上限    "+(str(retry)+" 次" if retry else "不限"),
            f"等待提交回执复核    {waiting} 项",
            "同目录避让    "+("已开启" if get("avoid_busy") else "未开启"),
            f"指定跟踪    {len(get('following'))} 个对话",
        ])
        if recovery and evidence.get("scan_failed"):
            rows.append("最近一次扫描中断记录失败，请查看运行记录。")
        rows.extend(["","本次启动    "+_stamp(evidence.get("start")),
                     "调度循环    "+("已退出" if evidence.get("stopped") else "上次检查 "+_stamp(evidence.get("tick"))),
                     "仅列本机读数和工作区短编号，不包含提示词、路径或完整账户标识。"])
        return "\n".join(rows)
