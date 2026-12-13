# BYO 0.12.0 · KiroCrew 0.15 / 0.16 语义适配候选：安装、更新与回滚

> 0.12.0 针对用户提供的 Crew 0.16.0-rc.1 源码，各接缝及 Dashboard JS 预检通过（当前 `effective_seams` / `dashboard_js_syntax_checked` 以 `integration/kiro_crew/current/compatibility.json` 为准）；隔离安装复验超时，正式 0.16.0 与 Windows 实机未验证。RC6 仅为版本筛选下限，新增接缝要求旧宿主重新预检，不保证通过。



## 安装和更新（保留原数据）

1. **备份**已安装的 BYO Core App、供应商配置、会话历史和 KiroCrew 宿主补丁状态；不要删除 `data/`。
2. 通过 KiroCrew App 安装/更新界面导入由 `Core/scripts/build_release.py` 构建的 `Kiro_BYO_0.12.0-release.zip`。原地更新并保留数据，然后重新应用宿主集成以更新 ACP 运行组件。
3. BYO → 设置 → 宿主集成 → **只读预检**本机 全部基础源码语义接缝及按源码识别的新增定义所有者、权限、写入所有权及备份能力。预检失败必须拒绝安装，不手工覆盖 Crew 源码。
4. 退出活动聊天和 Worker；只有通过预检并得到所有者明确确认，才可执行宿主补丁安装/更新。操作必须备份并在失败时回滚。
5. **完全退出并重启 KiroCrew**，官方代理运行框架选择 `kiro-byo`，以新建会话验证 ACP、Provider 响应和工具审批。旧 Session 不会自动迁移。
6. BYO → 设置 → 数据与记录 → 插件管理，按需导入 `Tiga.zip`、`Dyna.zip`、`Gaia.zip`。Gaia 安装后仍**默认禁用**；文件窗口是否能在本机 Windows 宿主弹出必须实测。

当前启动：`经过语义预检的 KiroCrew 宿主 → 受控源码补丁 → sys.executable -I -u -m kiro_byo acp`。无需安装 `kiro-byo-acp.exe`，不使用 `KIROCREW_KIRO_BIN`，也不强制用户使用终端。

「任务 → 后台模型」须明确选择一个可用模型或形态。旧版的 Auto 视为未指定，先保存具体选择再运行 BYO 后台请求。

## Cardinal 模块化（开发维护）

默认 App 安装仍用 `Kiro_BYO_0.12.0-release.zip`，已经包含 BYOM、Tool Module 与 Format Module；独立 ZIP **不是**现有 Tiga/Dyna/Gaia 插件上传格式。不要把它们上传到原策略插件管理入口。

如需构建不同组合的 App，先完全退出 Crew 和所有 ACP 进程、备份原发行包。进入完整源码的 `GitHub/Core`，使用 Python 3.11+ 执行（下面路径相对于 Core）。正常发行不再重复携带维护模块 ZIP；需要时从匹配的公开源码生成：

```powershell
py -3 scripts/build_cardinal_modules.py --output-dir ../dist/maintenance
py -3 manage_cardinal_modules.py status
py -3 manage_cardinal_modules.py remove tool_layer --crew-stopped
py -3 manage_cardinal_modules.py install tool_layer ../dist/maintenance/Tool_Module.zip --crew-stopped
py -3 manage_cardinal_modules.py remove byom --crew-stopped
py -3 manage_cardinal_modules.py install byom ../dist/maintenance/BYOM.zip --crew-stopped
py -3 manage_cardinal_modules.py install format_module ../dist/maintenance/Format_Module.zip --crew-stopped
py -3 scripts/build_release.py --output-dir ../dist/custom --skip-wheel
```

按需执行 remove/install，而不是机械执行全部命令。管理器只修改当前 BYO App/源码树的三个指定模块目录，拒绝未知/损坏/不同构建内容，不修改凭据和 Crew 源码。`--crew-stopped` 是操作者明确确认，不是系统进程检测；不允许并发执行维护。仅信任你已核验来源的 Core 与配套模块包；文件摘要不是发布签名。构建后使用原 App 导入/宿主预检与更新集成流程，完全重启并新开会话。可用 `python -m kiro_byo cardinal-modules` 在实际 Crew Python 环境检查已复制的运行模块（不是权限或推理证据）。

删除 BYOM 后没有获准的替代模型后端，不能正常推理，也不会调用 KAS 商业服务；直接 HTTP 专业工具可通过下文的独立配置执行；文本、视觉、结构化提取使用 Core 的共享协议实现，且没有主模型就无法在 Crew 内由 Agent 调用。删除 Tool Module 后普通主模型仍可按既有配置运行，宿主原生 MCP 和工具权限不受此维护操作变更。Windows 实机、App 导入 UI、宿主审批、计费待验收。

### 可选：工具层独立连接配置（开发者维护，默认不启用）

完全退出 Crew 和 ACP 后，在 BYO 的持久化目录（`KIRO_BYO_HOME`，可通过原有 `config-path` 命令核对）下建立 `config/tool_layer/providers.json`，而不是 Crew 数据根目录或源码目录。模板为发行包 `config/tool_providers.example.json`。替换示例中的无效 URL、模型标识及环境变量引用，按已有 Provider 配置契约声明模型任务和协议；不要写入明文 API Key、Authorization 等敏感 Header。可使用既有 OS 凭据引用或 `env:` 引用；环境变量需由实际 Crew 进程继承。使用独立且不与主模型连接冲突的连接 ID；若共用上游账号，按既有配额组规则配置。示例仅描述 Embedding，不能作为真实供应商支持证据。

- 文件不存在：专业工具池为空，不再回退到主模型配置。升级后，未独立配置的专业工具不会出现在工具目录。
- 文件存在：替换工具候选池，不合并；`{"credential_schema_version":1,"providers":[]}` 明确禁用该池。错误配置拒绝读取，不偷偷回落到旧池。只读能力预览不读取 OS 凭据；运行时仍要按原安全契约解析凭据。
- 独立配置中的模型强制非 Agent，不能进入主模型目录。工具后端选择优先明确指定的合格模型，未指定时按配置顺序选择合格且未冷却的连接；不继承十一形态选模策略。工具运行仍经原 Crew 授权、预算及副作用保护；未验证真实宿主工具投影。三项 Chat 型工具在 BYOM 缺失时不可用。直接协议按实际已实现的任务绑定发现，而非假定所有模型均可调用。
- 旧配置迁移：退出 Crew 后，在实际 BYO Python 环境并确认 `python -m kiro_byo config-path` 指向正确的持久化目录，运行 `python -m kiro_byo export-legacy-tools`。命令只将元数据识别出的非 Agent 模型复制到新工具配置；旧文件不变，现有工具配置拒绝覆盖，明文凭据拒绝复制。若已有工具配置，请手动合并。导出仅复用原凭据引用，不读取或复制凭据；BYOM 删除主连接或清空主配置时会保留工具层仍引用的凭据；修改或覆盖该共享引用被拒绝，需管理员先配置独立凭据引用。损坏或链接形式的工具配置会阻止潜在破坏性凭据操作。无论工具模块当前是否已安装，均按持久化引用判断。保留通用模型的原生多模态能力；若希望把通用模型作为某个工具后端，需要显式配置。
- 本阶段没有配置 GUI、自动迁移、热更新或自动申请权限；模块拆装不修改此文件。配置变更须由管理员完成并重启。旧版本回滚不会读取此独立配置；请保留备份。禁止将此文件包含在发行包中。

## 回滚

1. 先退出 KiroCrew、备份刚产生的数据和诊断记录。
2. 用升级前的 Core App ZIP 恢复**应用文件**，保留 `providers`、密钥、Session、模型、插件状态及 Gaia 历史证据。App 回滚不会自动回滚已保存的模型新顺序；如确有需要，请从升级前的供应商配置备份恢复。
3. 如果宿主补丁也需回退，使用 BYO 宿主集成页的受保护恢复流程核对所有者标记、原文件摘要和备份后执行；不能直接覆盖被其他程序修改的 Crew 文件。
4. 恢复后重新启动 KiroCrew，通过新会话确认当前实际运行的后端。

## 安全与验收边界

- 安装/已选择、`acp_child_response_observed`、`host_acp_verified` 含义不同；只有宿主关联且版本匹配的 ACP 会话证据才可作运行验证，Bot/Worker 还需要单独验收。
- 所有工具权限由 Crew 决策；BYO 不能把 Plugin 状态当成审批许可。
- 插件安装最终由后端核对精确文件名、Manifest、摘要、成员类型和路径；非法 ZIP 被拒绝且保留原配置。
- 实测项目：Windows 原生文件选择、拖拽长列表和自动滚动、保存回滚、会话 Stop/Cancel、Bot/member、Trust、模型选择器刷新、真实 Provider 多模态及卸载数据边界。

## 历史非当前路线（为兼容旧源码测试保留）

旧 A 阶段曾要求在**没有 Python 的独立 Windows 机器**上运行 EXE 套件，使用 `Build-KiroBYO-Windows-Launcher-Package.ps1` 进行构建，清单包含 `official_signed=false`，并要求 **doctor 通过 + KiroCrew** 宿主会话实证。该项属于历史 EXE 构建验收记录，**不是当前 RC6 源码补丁交付的前置要求或推荐安装方式**。`tools/Setup-KiroBYO.ps1`、`tools/Build-Windows-ACP-Exe.ps1` 仅留在完整 Source 作历史兼容/测试，不随当前 Core App ZIP 交付，也不能以其结果推断 RC3 已验收。

## RC5 运行指纹检查与只读验收

对于历史 KiroCrew v0.13.0-rc.5 的构建身份/验收机制，参见 源码包中的 `RC5_RUNTIME_FINGERPRINT_AND_ACCEPTANCE.md`。同为 `0.6.0` 的不同 Core 修复包需要构建指纹匹配，不能仅凭版本号判断运行端已更新。

## 0.13 正式版候选与 BYO 热界面

参见 源码包中的 `STABLE_HOST_SEMANTIC_AND_HOT_UI_060.md`。基础 17 处源文件及动态识别的定义所有者准入不绑定精确版本；正式版仍须本机逐项预检。BYO 页面缓存仅在用户打开时启用，不能参与 Crew 启动或覆盖安装验收。

## 统一完成门槛与交付回执（0.6.2）

从四目录 Source 根目录构建三插件 ZIP，将其放到源码根目录的上一级（或另一个源码树外的目录并调整路径），然后执行：

```powershell
py -3 Core/scripts/verify_all.py --tiga ..\..\安装版\Tiga.zip --dyna ..\..\安装版\Dyna.zip --gaia ..\..\安装版\Gaia.zip --crew-zip "C:\path\kiro_crew.zip" --report-dir ..\verification-logs
```

命令依次运行 Core+Gaia pytest、所有 `Core/tests/*.mjs` Node 测试、`verify_locales.py`、`verify_055_plugin_integration.py`，并保存每项 stdout/stderr 与退出码。任何失败或依赖/ZIP 缺失都输出 `GATE: FAIL`；缺依赖标注“未能运行”，绝不算 PASS。**`GATE: PASS` 仅为离线验收**，不是 Windows Crew、审批模式、Conductor/Worker 或真实 API E2E 合格认证，也不改变 `release_approved=false`。

每次源码/安装包交付回执必须给出：①修改文件和目的；②执行的命令、原始日志路径及退出码；③失败、跳过、未能运行；④Windows 与 Provider 真机/真 API 验证状态；⑤跨包 CRC/SHA-256、Core/Source 一致性（如打包）；⑥明确 `release_approved=false`。不要把测试摘要冒充原始输出。

Bug 修复必须先添加可失败的复现用例并保存修复前红灯日志，再修源码，用**同一用例**得到绿灯日志；不能用修改断言或跳过用例充数。仅在依赖真实 Windows/Provider 时，可用受控故障注入做离线红绿，并明确 Windows 未验证。

## 0.8.5 知识库升级验证

- 重新应用宿主集成并完全重启 Crew；仅更新 App 不会自动刷新已经打入宿主的补丁。
- 确认知识库提取模型为可用的 BYO 具体模型或 Auto；旧形态 ID 仍可解析为具体模型。
- 使用单个小型文档检查提取结果、上游 Provider 请求及 Kiro 用量变化。未通过前不要启动批量索引。
- 原生 Crew 的 Kiro 额度提示未改写；不要将静态提示或离线回归当作计费实证。
- 0.14+ 缺少已知知识库源码接缝时拒绝集成；不强行补丁。

### 0.8.5 语言验证
重新应用宿主补丁并重启 Crew，先用中文、日文、韩文样本分别验证。知识库正文语言不受普通聊天语言偏好强制翻译。共享知识工作线程仅对明确的中日韩跨文字偏移进行一次受原超时限制的 BYO 重试；仍失败时对应标题或摘要留空，日志记录字段与语言，不记录文档正文。原有条目不会自动重写。Windows 和真实计费待验证。


## 0.9.4 QuotaGroups：可选的共享并发配额

默认不启用账号级限流；未加入组的连接仍沿用既有后台两槽保护，主要任务不受新增限制。此功能不是从供应商探测到的配额。仅当管理员掌握真实账号共享关系和合适上限时，完全退出 Crew 及 BYO 进程后，在 BYO 自己的持久化目录 `data/provider_admission_policy.json` 创建 UTF-8 JSON（不是 Crew 数据根目录，也不是源码安装目录）。示例：

```json
{
  "version": 1,
  "groups": [
    {"id": "account-a", "connections": ["connection-a", "connection-b"], "max_in_flight": 3, "foreground_reserved": 1}
  ]
}
```

替换 `connections` 为实际供应商连接 ID（不是显示名称、模型 ID 或 API Key），ID 不得重叠；组 ID 保持稳定。1–32 个总槽位，预留值为 0 至总槽位减 1。后台最多占用 `min(2, 总槽位-预留值)`，其他任务先尝试预留槽位且可使用所有空闲槽位。只有宿主确认的无工具轻量系统辅助归入后台；未知任务按普通任务处理。该策略只覆盖同一 BYO 持久化目录下的新版本进程及聊天/结构化 Provider 注册调用，未覆盖单独的媒体 API、模型发现、其他应用或其他机器。队列最多等待 15 秒，取消及时退出；不抢占正在执行的请求，也不是严格 FIFO 或 RPM/TPM 限流。

配置错误会拒绝请求并归为本地容量/配置问题；不会静默放行。修改或移除配置（禁用功能）必须在所有相关进程退出后进行，避免不同进程使用不同容量或组映射。勿删除正在使用的锁文件。预留容量可能空闲、后台可能等待或超时；尚未测得实际取消率下降。没有 UI 自动配置、热变更或跨机器协调。

## 0.9.4 HostBoundary 候选构建

BYO 构建标识只用于判断 BYO App 与已集成 Runtime 是否一致，不是 Crew 应用签名或工具授权。MCP 内置目录缓存改用宿主 `kiro_crew.code_fingerprint.code_fingerprint()` 提供的代码版本标识；旧宿主未提供或无法读取时，直接使用实时工具发现，不用弱版本标识代替。缓存仍只是 schema 提示，不能作为授权或实时绑定验证。旧 `data/mcp_catalog_cache_v1.json` 格式不再读取，首次真实发现后可自动写入 schema v2；不必手动删除，不影响已保存的模型能力、凭据、会话及配额组。旧版本若回退，则会忽略新格式并重新发现工具。

本轮无新配置、无新增安全授权入口；更新 Core、重新集成并完整重启 Crew。三个模式插件无需重新安装。

### 0.9.5 optional official provider search (candidate)

Default: disabled. Existing `balanced` / `multi_source` search is unchanged.
Configure a genuine `openai-responses` provider using `https://api.openai.com/v1`
or an `anthropic-messages` provider using `https://api.anthropic.com/v1`,
and a search-capable model in BYO first. The API key stays in the existing
credential store. Set `KIROAPI_NATIVE_SEARCH_MODEL` in the environment inherited
by Crew and its BYO ACP process to the exact internal `provider_id/model_id`
(not its display name), then fully restart Crew. For example in PowerShell:

```powershell
[Environment]::SetEnvironmentVariable('KIROAPI_NATIVE_SEARCH_MODEL', 'my-provider/my-model', 'User')
```

Replace the example with a configured model key. The unified setting takes
precedence over the legacy OpenAI-only `KIROAPI_OPENAI_SEARCH_MODEL`. Remove
both settings and restart Crew to disable. There is no UI setting yet. Crew must actually inherit the
variable. The model will see the optional `provider_native` strategy on the
existing `web_search` tool. This uses a separate paid request after normal Crew
permission, with a one-attempt-per-turn guard and OpenAI `max_tool_calls=1`
or Anthropic basic `web_search_20250305` with `max_uses=1`. No automatic
Anthropic `pause_turn` continuation. Only one configured deployment at a time.
It is not a cost guarantee: upstream billing is authoritative, and native search
usage is returned in the result, not yet integrated into the main usage ledger.
Only explicit queries and language/freshness hints are transmitted; no chat
history, custom endpoint, retry or automatic paid fallback. Returned citations
are provider-reported sources, not verified originals. Use `web_fetch` to verify.
Domain filters are additionally applied locally; summaries are omitted when a
domain restriction is present. Network cancellation is checked before and after
the blocking request, not an immediate interruption of DNS/HTTP. This candidate
has offline protocol tests only; real API, billing and Windows remain unverified.


## 高级可选：声明式媒体协议

`media_json_v1` 是 BYO 的本地映射类型，不是厂商必须实现的网关协议。仅用于已经核实支持同步 JSON POST 的接口。普通旧配置、原有专业协议和 39 个能力字段无需迁移；不使用新增协议时无需任何设置。

退出 Crew，备份实际 BYO home 下的 `config/providers.json`。由操作者在对应 provider 对象中加入以下可选字段（示例路径与字段名不是任何厂商真实接口，必须按实际部署文档填写）。`connection_revision` 必须复制该 provider 当前的 24 位小写十六进制 revision；无有效 revision 的旧连接需先通过原有连接管理建立有效绑定。不能用模型研究 JSON 导入此连接级路由。

```json
"media_json_routes": {
  "connection_revision": "aaaaaaaaaaaaaaaaaaaaaaaa",
  "routes": {
    "music_generation": {
      "resource": "generate/audio",
      "fields": {"model": "engine", "prompt": "text", "output_format": "format"},
      "response": "binary"
    },
    "image_edit": {
      "resource": "edit/image",
      "fields": {"model": "model", "prompt": "prompt", "source_base64": "image", "source_mime": "mime"},
      "response": ["results", 0, "encoded"]
    }
  }
}
```

重启并在对应专业模型的能力抽屉中核实任务、输入/输出模态，选择共享媒体协议 `media_json_v1`。配置项与模型级绑定必须同时存在才进入现有专业工具发现。该协议仅在原有兼容连接类型上启用，并保留 Crew 审批、资源准入和付费防重放。诊断覆盖投影中的 `media_json_route_state` 是 configured/invalid/stale/not_configured 之一，不表示真实 API 验证通过。

约束：每连接最多 5 个任务声明、每任务一个路由；资源只允许相对 API 路径（最多 8 段、160 字符），不允许 URL、转义、查询、跳转。请求字段扁平且必须映射 model、prompt，编辑额外需要 source_base64；可选 output_format、编辑的 source_mime/source_sha256。不支持额外常量、任意 headers 或脚本。response 可为 binary 或最多 6 级、数组下标 0–31 的 JSON 路径，目标必须是严格 base64 字符串。输入与 JSON 解码输出最多 8 MiB；二进制输出沿用各格式原上限。沿用 PNG/WAV/MP4/GLB 格式验证及落盘 SHA-256 复读，不代表媒体内容质量。无远程 URL 下载、multipart 通用映射、异步轮询或自动付费重试。没有新增后台服务、网关和工作流引擎。

连接管理变更 revision 后声明原样留存但停用；无效声明只停用该连接的可选映射，不阻止普通聊天。外部手工修改连接或密钥不一定改变 revision，操作者必须主动复核映射，不可将 revision 当作认证。回滚可移除可选声明并恢复原模型协议；旧版不识别新协议 ID，回滚前请备份并恢复原模型能力配置（不要删除会话或数据）。本轮没有新增声明配置 UI；使用本地受控配置，不自动生成或猜测厂商接口。

## 0.11.5 热界面

一次 Crew/WebView 模块生命周期内先展示内存快照，后台按可见性刷新。完全退出重启仍需一次初始化。更新 App 后务必重新应用宿主集成并重启；若 RC9 预检失败，保留备份，不强行覆盖。账户远程额度以主动刷新和供应商响应为准。

### ACP 启动热修复

原宿主适配器误检查已退役的 `kiro_byo/acp_server.py`；现检查 `kiro_byo/acp/acp_server.py` 及必要入口。遇到 Runtime incomplete，请更新此构建并重新应用集成、重启；无需删除账户或历史。

## 0.12.0 · 三模式、十一形态（安装相关）

本版形态体系为十一形态 = Tiga 四形态（`sky/multi/power/glitter`）+ Dyna 三形态（`miracle/flash/strong`）+ Gaia 四形态（`V1/V2/SV/SSV`），三个插件版本统一 1.0.0。Gaia 1.0.0 是 JSON-only 策略包，不再是研究 / 自我进化 / 治理插件（RSI 私有执行已移除）。完整说明见 [十一形态总结](../../docs/BYO十一形态选择全总结.md) 与 [架构](ARCHITECTURE.md)。

安装要点：安装 Core 0.12.0 后在模式页导入新 Gaia.zip（装后默认禁用）；旧私有 Gaia ZIP 不兼容，新包只含 manifest.json 和 policy.json。升级前通过 Crew 日程界面停用曾配置的旧研究任务（若有）；历史记录中兼容字段保留为空或原有历史值，旧数据不会自动删除。
