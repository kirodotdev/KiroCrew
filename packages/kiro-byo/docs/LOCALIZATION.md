# 五语言 UI 本地化契约

当前 Core UI 使用 `zh-CN`（简体中文）、`zh-TW`（繁體中文）、`en`（English）、`ja`（日本語）、`ko`（한국어）。`auto` 尽可能跟随 KiroCrew / 系统的语言设置，并且不属于第六种翻译语言。

- UI 字符串使用 `ui/index.mjs` 的 `tr(key, {v1: ...})`，词条存在于 `src/kiro_byo/locales/{locale}.json`；缺失词条回退英语。
- 宿主注入的文案（如模型显示名、工具显示）同样通过 locale 资源解析（Python 侧 `locale_messages`），不得只硬编码中文或英文。
- 随包的 copy 模块共五个：`ui/capability_field_locale.mjs`、`ui/mode_detail_locale.mjs`、`ui/task_decision_locale.mjs`、`ui/task_source_locale.mjs`、`ui/utility_purpose_locale.mjs`。宿主仍返回旧 locale 字典时，由它们提供随包翻译。
- 内置 fallback 表在 `ui/ux_locale_fallback.mjs`（`UX_LOCALE_FALLBACK`、`RECORD_METRIC_FALLBACK`、`RECORD_FORM_FALLBACK`、`WORKSPACE_COPY` 及 `uiCopy` 的解析顺序）。冷启动骨架文案（导航、加载、重试）内联在 `ui/index.mjs`，因为此时 status/locale 尚未就绪，不能依赖 `tr()`。
- 新增或修改文案必须同时写入五份 locale JSON 和对应内置 fallback；宿主注入的文案也必须走 locale。只改其中一处会导致升级或冷启动时显示旧文案或裸键。
- 后端保持结构化字段、稳定机器错误码，不依赖用户可读消息进行程序分支。`/harness/select` 的拒绝原因通过 `HARNESS_*` 错误码向界面传递，并从 `harness.error.*` 获取五语言说明；拒绝不等于已修改 Crew 配置。
- 统一使用翻译占位符 `{v1}`。具体后端名、ZIP 文件名、操作路径、API 名称保持原样，避免翻译程序识别符。
- 新增切换或插件 UI 时，必须同时更新五份词条与内置 fallback，并运行 `tests/test_055_five_language_switch.py`。
- 该本地化变更不自动重启 KiroCrew、迁移已有 Session、授予工具权限或修改宿主代码。没有 Windows 实机证据时必须标注“未验证”。
