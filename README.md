# CCC · Codex Control Center

CCC 是用于 Windows 的非官方 Codex 辅助工具，把本机用量、额度提醒和任务安排放在一个窗口里。它独立开发，与 OpenAI 无隶属、赞助或背书关系。

**当前公开版本：0.52.7（源码版）。** 这里没有预编译安装包。源码可见，不是开源软件；请先看[使用许可](LICENSE.txt)。

## 能做什么

- **看用量：** 按时间、模型等维度查看本机记录。API 参考费用是折算值，不是实际账单。
- **看重置雷达：** 用月历区分预告、历史记录和第三方预测。预测不是官方承诺，也不代表你的账号已经到账。
- **安排任务：** 支持预约和原会话续作。调度需主动启用，执行时可能向已登录的 Codex 提交真实请求。

## 在 Windows 启动

1. 安装带 Tkinter 和 SQLite 的 **Python 3.14**，并在 **Codex Desktop（Microsoft Store 版）** 中登录。
2. 在本仓库选择 **Code → Download ZIP**，解压到普通文件夹。
3. 双击「启动 CCC.cmd」。也可以在该目录运行 Python 命令：python -B CCC.pyw。

CCC 本身不需要额外安装第三方 Python 包。兼容性以现有 Windows 验收为准，不承诺所有 Codex 版本都能正常使用。

## 本机数据与测试

CCC 会读取本机 Codex 会话与用量记录，并在本机保存预约、设置和用量数据。重置雷达联网读取公开来源，详见[雷达说明](docs/reset-radar.md)。请勿在 Issues 中贴真实提示词、原始会话、账号信息、密钥或未脱敏截图。

这个快照在 Windows 隔离桌面通过了 801 项测试。真实订阅额度耗尽后自然恢复、并成功自动续作的完整路径仍未验收。运行图形相关测试请使用 python -B tests/run_windows_isolated.py，不要在正在使用的桌面跑整套图形测试。

普通问题可在 Issues 提交，附 CCC 与 Codex 版本、复现步骤和脱敏错误。安全问题请参照[安全反馈说明](SECURITY.md)。
