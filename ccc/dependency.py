def validate(job_id, parent_id, rows):
    if not parent_id:
        return
    by_id = {row['id']: row for row in rows}
    seen = set()
    current = parent_id
    while current:
        if current == job_id:
            if current == parent_id:
                raise ValueError('任务不能依赖自身')
            raise ValueError('存在循环依赖')
        if current in seen:
            raise ValueError('存在循环依赖')
        seen.add(current)
        parent = by_id.get(current)
        if parent is None:
            raise ValueError(f'找不到前置任务 {current}')
        current = parent['parent_id']


def reason(row, rows):
    parent_id = row['parent_id']
    if not parent_id:
        return ''
    parent = (rows.get(parent_id) if isinstance(rows,dict) else
              next((item for item in rows if item['id'] == parent_id), None))
    if parent is None:
        return f'找不到前置任务 {parent_id}'
    state = parent['state']
    if state == 'done':
        return ''
    status = {
        'wait': '等待执行', 'pause': '已暂停', 'sending': '正在发送',
        'running': '正在运行', 'stop': '已停止', 'cancel': '已取消',
        'check': '需要核对',
    }.get(state, '状态未知')
    return f'前置任务 {parent_id} {status}，尚未完成'
