"""Enqueue a chain of new jobs atomically."""
from pathlib import Path
from math import isfinite


def enqueue(store, steps, *, review=False):
    """Return job IDs in input order; each job depends on its predecessor."""
    if not isinstance(steps, (list, tuple)) or not 2 <= len(steps) <= 30:
        raise ValueError("任务链须包含 2 至 30 个任务")
    if type(review) is not bool:
        raise ValueError("请选择是否逐步确认")

    with store.lock, store.db:
        account = store.get("account")
        if not account:
            raise ValueError("尚未确认账户，请先刷新额度")
        catalog = store.get("catalog")
        if not isinstance(catalog, dict):
            raise ValueError("模型目录无效")

        rows = []
        for index, step in enumerate(steps, 1):
            if not isinstance(step, dict) or not all(
                key in step for key in (
                    "title", "prompt", "cwd", "model", "effort",
                    "group", "priority", "due"
                )
            ):
                raise ValueError(f"第 {index} 项任务字段不完整")
            title, prompt, cwd, model, effort, group, priority, due = (
                step[key] for key in (
                    "title", "prompt", "cwd", "model", "effort",
                    "group", "priority", "due"
                )
            )
            if not all(isinstance(v, str) and v.strip() for v in (
                title, prompt, cwd, model, effort
            )):
                raise ValueError(f"第 {index} 项任务存在空白必填字段")
            if not Path(cwd).is_absolute() or not Path(cwd).is_dir():
                raise ValueError(f"第 {index} 项任务的绝对目录不存在")
            if effort not in catalog.get(model, ()):
                raise ValueError(f"第 {index} 项任务的模型或推理强度无效")
            if not isinstance(group, str) or type(priority) is not int or priority not in (0, 1, 2):
                raise ValueError(f"第 {index} 项任务的分组或优先级无效")
            if type(due) not in (int, float) or due < 0 or not isfinite(due):
                raise ValueError(f"第 {index} 项任务的预约时间无效")
            trigger=step.get("reset_trigger")
            store.validate_reset_trigger(trigger,due,"")
            rows.append((title, prompt, cwd, model, effort, group.strip(), priority, due, trigger))

        ids = []
        for title, prompt, cwd, model, effort, group, priority, due, trigger in rows:
            cur = store.db.execute("""insert into jobs
                (kind,title,prompt,cwd,model,effort,account,thread_id,turn_id,
                 source,state,pos,due,priority,folder)
                values('new',?,?,?,?,?,?,'','',null,'wait',
                       (select coalesce(max(pos),0)+1 from jobs),?,?,?)""",
                (title, prompt, cwd, model, effort, account, due, priority, group))
            job_id = cur.lastrowid
            if trigger is not None:
                store.save_reset_trigger(job_id,trigger)
            if ids:
                store.db.execute("insert into dependencies(child,parent) values(?,?)",
                                 (job_id, ids[-1]))
                if review:
                    store.db.execute("insert into step_review(child,parent) values(?,?)",
                                     (job_id,ids[-1]))
            ids.append(job_id)
        return ids
