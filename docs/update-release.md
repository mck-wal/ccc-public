# CCC Windows 便携版：签名更新发布

这里的签名只给 CCC 更新器使用，与 Windows 的数字签名或 SmartScreen 是两回事。当前版使用 Windows BCrypt 内置验签；发布端用 Windows 当前用户密钥库里的非导出签名私钥。公钥固定在应用里，不从 GitHub 上下载公钥来决定信任谁。

1. 从干净公开文件集构建 Windows x64 便携 ZIP，运行回归和独立桌面验收。不能把开发工作区、本地数据或密钥放进公开包。
2. 在正式 GitHub 发行版上传 ZIP 和 SHA-256 文本，核对精确附件名、字节数、SHA-256 和 GitHub 的上传记录。然后用 `packaging/update_manifest.py` 生成待签的 JSON。
3. 用 `packaging/sign_update_manifest.ps1 -Manifest <清单> -Package <ZIP> -CertificateThumbprint <发布证书指纹> -ExpectedPublicModulus <应用内公钥>` 签署清单。签名文件名是 `stable-win-x64.json.sig`。只发布签名和公钥，不导出私钥，不把证书加入系统根信任。
4. 在同一个公开仓库提交中更新 `update/stable-win-x64.json` 及其 `.sig` 文件。验证原始地址实际返回的内容和附件、版本比较、下载成功与篡改拒绝。CDN 暂时混用两代文件时，验签会失败，不该尝试无签名安装；稍后重新检查。
5. 已有便携版保持原目录就能接收后续更新。源码、非固定磁盘、已修改的安装目录和有不兼容本地数据库代码的发行版支持手动更新，不强行替换。

发布私钥应该仅由发行人保管。不要放到代码仓库、脚本变量、命令输出或聊天里。当前密钥若丢失，不要用网上的新公钥覆盖信任：先停止一键发布，再通过独立核实的手动引导版本换钥。更新回退只换程序目录，不恢复旧的任务数据库，也不会重发任务。
