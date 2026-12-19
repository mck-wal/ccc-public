# Exact-match messages from the resume permission checks. Unknown exception text is never shown.
_RESUME_PERMISSION_REASONS = {
    "Saved sandbox policy is invalid": "保存的沙箱权限记录无效",
    "Saved sandbox policy cannot be restored exactly": "原沙箱权限无法按原样恢复",
    "Saved filesystem scope cannot be represented": "原文件系统范围无法用当前协议完整表达",
    "Saved filesystem denies cannot be represented": "原权限有明确禁止项，当前恢复方式无法保留",
    "Unknown or ambiguous filesystem path": "原权限目录路径无法唯一确认",
    "Unsupported special filesystem location": "原权限包含当前不支持的特殊目录",
    "Saved filesystem read restrictions cannot be represented": "原只读保护范围无法按原样保留",
    "Resumed custom permission profile cannot be verified": "无法确认恢复后的自定义权限档案与原会话一致",
    "Resumed read access does not match the saved policy": "读取权限范围与原记录不同",
    "Runtime workspace roots do not match the saved policy": "运行时工作区目录超出原记录可写范围",
    "原会话权限指纹缺失，不能确认中断时权限": "缺少入队时的权限基准，请人工核对原会话",
    "原会话权限自入队后已变化": "原会话权限在入队后发生变化，需要人工复核",
    "Permission state is incomplete": "权限状态信息不完整",
    "Original permission fingerprint is missing": "缺少中断轮次的原权限记录，无法安全续作",
    "Original permission fingerprint changed": "原会话权限自入队后已变化，未覆盖权限",
    "Current original-thread permissions cannot be verified": "无法核实原会话当前授权，未发送正文",
    "Managed file-system policy is unknown": "文件系统权限策略无法识别",
    "Unknown filesystem entry": "文件系统权限条目无法识别",
    "Managed write permissions cannot be confirmed": "可写目录范围无法确认",
    "Saved sandbox policy is unknown": "原沙箱权限策略无法识别",
    "Resumed sandbox permissions do not match the saved policy": "恢复后的沙箱权限与原记录不同",
    "Network policy changed or could not be confirmed": "网络权限与原记录不同或无法确认",
    "Missing write location": "原可写目录记录缺失",
    "Unknown write location": "可写目录类型无法识别",
    "Unsupported special write location": "临时目录授权类型不受支持",
    "Temporary write scope changed": "临时目录授权范围发生变化",
    "Missing write permissions": "可写目录权限记录缺失",
    "Working directory was not writable": "当前工作目录超出原可写范围",
    "Write locations changed": "可写目录范围发生变化",
    "Saved approval policy is invalid": "保存的审批策略记录无效",
    "Resumed approval policy does not match the saved policy": "审批策略与原记录不同",
    "Codex did not confirm the resumed thread identity": "返回的会话标识与目标不一致",
    "Codex omitted part of the thread permission/configuration snapshot": "权限或配置快照缺少必要字段",
    "Codex returned an unknown or incomplete sandbox policy": "沙箱权限快照缺失或无法识别",
    "Codex returned an unknown approval policy": "审批策略快照无法识别",
    "Codex returned an incomplete granular approval policy": "细粒度审批策略快照缺少字段",
    "Codex did not confirm the approval policy": "未能确认审批策略",
    "Codex returned an unknown approval reviewer": "审批人信息无法识别",
    "Codex did not report the active permission profile": "活动权限配置档案缺失",
    "Codex returned an invalid active permission profile": "活动权限配置档案无效",
    "会话不属于当前账户或缺少权限记录": "会话账户与当前账户不符，或原权限记录缺失",
    "采样期间账户已变更": "核验期间账户发生变化",
    "账户已变更": "当前账户与任务记录不符",
    "任务账户不符": "任务绑定账户与当前账户不一致",
}


def describe(phase, exc):
    if phase == "resuming":
        if isinstance(exc, PermissionError):
            reason = _RESUME_PERMISSION_REASONS.get(
                str(exc), "权限原因无法安全识别，请核对当前账户与审批状态"
            )
        elif isinstance(exc, ValueError):
            reason = "会话状态、模型或目录校验未通过"
        elif isinstance(exc, (ConnectionError, TimeoutError)):
            reason = "读取会话时连接异常，请复核网络和会话状态"
        else:
            reason = "原因无法安全识别，请核对当前会话状态"
        # Keep new notes outside task_display's legacy-note prefix.
        return f"原会话校验失败（{reason}），正文未发送。"

    if isinstance(exc, PermissionError):
        reason = _RESUME_PERMISSION_REASONS.get(str(exc))
        reason = reason + "。" if reason else "请核对账户或审批权限。"
    elif isinstance(exc, ValueError):
        reason = {
            "Codex did not create an appointment with the expected model and workspace":
                "无法确认 Codex 默认模型属于受支持的原生模型，或工作目录不匹配；请核对设置。",
            "Codex could not verify the appointment model, identity or workspace":
                "Codex 未确认预约会话的模型或目录；请在详情核对。",
            "Codex could not prove the brand-new appointment was still empty":
                "无法确认这仍是原来空白的预约会话；不会重新创建或补发。",
            "reasoningEffort must be a non-empty string":
                "Codex 没有返回有效的推理强度；如需执行，请在高级选项中明确设置。",
        }.get(str(exc),"请检查模型、目录或轮次状态。")
    elif isinstance(exc, (ConnectionError, TimeoutError)):
        reason = "连接异常，请检查网络后复核。"
    else:
        reason = "请核对当前状态后再继续。"

    messages = {
        "preflight": "提交前检查失败，正文未发送。",
        "creating": "新建会话结果不明，正文未发送，请检查会话。",
        "configuring": "已记录新会话，配置未确认，正文未发送。请在详情中核对会话。",
        "sending": "提交结果未确认。请先打开详情核对回执，避免重复提交。",
    }
    return messages.get(phase, "操作状态未知，请复核后再继续。") + reason
