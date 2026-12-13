# Windows RC5 · 构建与实机验收边界

当前面向用户的交付是 KiroCrew v0.14.0-rc.5（语义适配候选，非实机验收） 的 **Core App ZIP + 受控源码补丁**，没有独立 ACP EXE。宿主预检要求 17 处语义接缝、所有者确认、文件备份和事务回滚；实际 ACP 由 Crew Python 执行 `-I -u -m kiro_byo acp`。

## 应用与插件

- 安装 Core ZIP 后执行宿主预检；若是缺失可编辑源码、未知第三方改动或权限不足，按设计拒绝安装。
- 仅用官方 KiroCrew App 安装界面导入 Core ZIP；完整 Source ZIP 用于审查与重建，不是 App 包。
- Tiga/Dyna/Gaia 是另外三个 ZIP，使用 BYO 数据与记录下的插件管理安装；Gaia 默认禁用。
- 旧的 Windows EXE 构建/启动脚本保存在完整 Source 的 `tools/` 目录中作历史兼容与测试，不是 RC5 当前集成的运行依赖。

## 必须在实际 Windows KiroCrew 中完成

1. 宿主源码只读检查、源码补丁安装/更新、完全重启、受保护回滚。
2. 原生文件窗口是否能打开；三种 ZIP 的安装、非法文件拒绝、卸载与保留历史。
3. 长列表模型拖拽的指针跟手、自动滚动、DPI/窗口缩放、松手即时 UI、后端失败回滚、重进页面的排序持久性。
4. ACP 新建/恢复/Stop/Cancel、真实 Provider/多模态、模型选择器跨页面同步。
5. Bot/member saved-spec、Worker Kit、原生工具权限与 Trust Mode 拒绝路径。

Linux Chromium DOM 文件选择测试、Python/Node 回归和 17 接缝静态契约测试不能代替上述验收。完成前 `windows_e2e=not_verified`、`release_approved=false`。

## 同版本 Runtime 指纹

多个 `0.6.0` 修复包不得凭版本号认定运行代码已替换。详见 源码包中的 `RC5_RUNTIME_FINGERPRINT_AND_ACCEPTANCE.md`。该文档的只读摘要不代替宿主 ACP 和真实 API 验收。

## 0.10.1 · Phase 7 基础工具兼容

- `read`（snapshot/stream/文本 auto）与 `edit` 可显式选择 `utf-8`、`utf-8-sig`、`utf-16-le`、`utf-16-be`、`cp932`、`gb18030`、`cp949`、`cp1252`、`ansi`。ANSI 使用当前 Windows ACP，不是固定 GBK；其他系统请选择显式代码页。auto 仍严格 UTF-8 或 Unicode BOM，防止把二进制或未知编码默默改坏。UTF-16 BOM-less 需显式 LE/BE。write 默认为 UTF-8，无 BOM；指定 UTF-8-sig 或 UTF-16 LE/BE 时写入对应 BOM。edit 保留原 BOM、原编码与原有 CRLF 规则；不能无损编码时拒绝。
- 短命令与后台进程的终端输出优先识别 BOM、UTF-8，Windows 再尽力使用活动控制台输出/OEM/ANSI 代码页。混合编码、无 BOM UTF-16、截断的流仍可能显示不完整。stdin 仍沿用原 UTF-8。命令采用原始 UTF-16LE EncodedCommand（过长时原 -Command），避免 Windows 参数引号丢失；未改变 Job Object、环境变量白名单、审批、退出码和取消逻辑。
- 图片 read 明确提示使用视觉附件或授权 analyze_image；独立视觉工具只接受 PNG/JPEG/WebP，8 MiB、最大边 16384。真实模型的 OCR 精度和 Crew 展示未验证。
- Windows 必须实机核验 PowerShell 5.1 与 PowerShell 7.x、cmd.exe 子进程、Unicode/ANSI 日志、中文日文含空格路径、退出码、stderr、取消和 Job Object 子进程清理、实际文件与图像附件和 Crew 权限投影。Linux 回归与模拟 Windows argv 不是 Windows 实机证据。
- Microsoft 官方参考：https://learn.microsoft.com/zh-cn/powershell/module/microsoft.powershell.core/about/about_character_encoding?view=powershell-7.6 及 https://learn.microsoft.com/zh-cn/powershell/module/microsoft.powershell.core/about/about_pwsh?view=powershell-7.6

## 0.10.2 · Tool Layer 执行可靠性

- 保留短命令及持续进程输出流的 BOM 前缀与丢弃字节数，截断后仍可按 UTF-8/16/32 对齐。未知、无 BOM、混合代码页仍为尽力显示，不改变文件编码策略。
- PowerShell 参数按 Windows CreateProcessW 的 UTF-16 长度计算，优先 EncodedCommand；超长请求在启动前明确报错并建议通过已授权 .ps1 文件执行。
- 长进程 stdin UTF-8，每次最多 64 KiB；完整写入或明确报错。阻塞 2 秒时请求终止本会话拥有的进程树，报告可能已经发送部分输入；不修改 Crew 权限、Job Object 隔离、环境白名单。
- 原子写入遇 WinError 32/33（文件共享/锁）最多重试两次，每次重新验证现有路径/版本约束；持续占用时返回明确错误，不强制关闭 Office、不改变目标 ACL/只读属性。
- read_files 可以为批量文本指定统一旧编码；auto 下文档预览不使用文本编码覆盖。
- 仍需要在真实 Windows 11 / PowerShell 5.1 和 7.x / Crew 执行测试；测试环境中的 Windows 参数与文件锁是模拟分支，Linux 进程测试是真实子进程。
