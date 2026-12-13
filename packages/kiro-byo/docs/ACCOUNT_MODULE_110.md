# Account · 0.11.5 直接查询

只允许使用当前连接已配置的 API Key，访问已核对的官方域名及同一产品的账户端点。无授权入口、控制台 Cookie、OAuth、AK/SK、额外管理 Key、CLI 或隐藏付费探测。推理接入独立。本地用量来自已保留的记录，不等于官方额度。

## 供应商能力核对（2026-12-11）

下表覆盖当前 18 个官方品牌及自定义接入（21 个预设含两个兼容别名）。支持指存在现有直接查询实现，并非每个商业产品实网验收；社区兼容路径未获厂商公开契约证明，响应异常如实报错，不自动改走其他产品。

| 供应商 | 当前直接查询范围 | 依据 |
|---|---|---|
| DeepSeek | 按量余额 | [官方文档](https://api-docs.deepseek.com/api/get-user-balance/) |
| Moonshot / Kimi | 开放平台余额；Coding 套餐兼容查询 | [接口研究](https://github.com/aka-danielZhang/dsh-provider-balance)，实网待验证 |
| 小米 MiMo | 按量余额及报告；个人 Token Plan，海外区域为兼容候选；团队 ttp- 不支持 | [官方个人套餐](https://mimo.mi.com/docs/zh-CN/api/asset/credits-get)，用户已有中国个人套餐实测 |
| 阿里云百炼 / Qwen | 不支持，包括按量、Coding Plan、Token Plan | [官方权限](https://www.alibabacloud.com/help/en/model-studio/token-plan-permissions-and-usage)，[鉴权](https://docs.agent.bailian.aliyun.com/zh/bailian-cli/getting-started/installation) |
| 智谱 GLM | 现有个人配额兼容；国内明确无套餐响应才允许兼容按量余额，团队额外选择器已移除 | [社区证据](https://www.opendock.net/zh/plugins/opencode-provider-usage) |
| 火山方舟 | 不支持 | [个人 Agent Plan](https://docs.volcengine.com/docs/ark/get-afp-usage-api?lang=zh) 要求 Access Key；不使用不同管理凭据 |
| 腾讯混元 / TokenHub | 不支持 | [官方个人套餐详情 API](https://cloud.tencent.com/document/product/1823/140967) 属签名管理路径 |
| 百度千帆 | 不支持 | [官方量包查询](https://cloud.baidu.com/doc/qianfan-api/s/pmwbqlpc4) 需 AK/SK |
| MiniMax | M Plan / Token Plan 配额；普通按量不支持 | [官方套餐页面](https://platform.minimax.io/subscribe/coding-plan) |
| 阶跃星辰 StepFun | 现有余额兼容查询 | [社区证据](https://www.opendock.net/plugins/opencode-provider-usage) |
| OpenAI | 不支持 | [官方独立 Admin Key](https://developers.openai.com/api/reference/overview) |
| Anthropic | 不支持 | [官方用量及成本](https://platform.claude.com/docs/en/manage-claude/usage-cost-api) 需管理/分析权限 |
| AWS Bedrock | 不支持 | [Cost Explorer](https://docs.aws.amazon.com/cost-management/latest/userguide/ce-api.html) 需独立 IAM 权限 |
| Google Gemini | 不支持 | [Google API Key](https://docs.cloud.google.com/docs/authentication/api-keys)；未确认同一推理 Key 的官方余额接口 |
| xAI Grok | 不支持 | [管理 Key 研究](https://github.com/aka-danielZhang/dsh-provider-balance)，未确认官方同 Key 余额契约 |
| Mistral | 不支持 | 未确认同 Key 官方余额/套餐接口 |
| Cohere | 不支持 | 未确认同 Key 官方余额/套餐接口 |
| Groq | 不支持 | 未确认同 Key 官方余额/套餐接口 |
| 自定义 / 其他兼容接入 | 默认不支持；OpenRouter 同 Key 用量/Key 限额（非钱包）；OpenCode Go 同 Key 额度兼容候选 | [OpenRouter 官方](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-key)，[OpenCode Go 社区](https://github.com/mtrojnar/pi-usage) |

没有确认直接接口不代表供应商不存在管理 API。不得通过访问控制台、猜测域名、借用其他账户凭据或提升权限来填满面板。普通错误与不支持分开；缺少推理 Key 则提示未配置。真实返回 0 保留为 0，未知为 —。

## 账户界面

Account 仅使用已配置的推理 API Key 进行固定官方域名的只读查询；移除独立管理授权、OAuth/CLI/AK-SK 路径及相关表单与接口。无法直接查询的产品不进入账户列表，本地近期用量仍可查看。旧管理凭据和配置不再读取，也不自动删除用户数据。账户页固定于可用窗口内，常规内容无滚动条，确实溢出时仅列表/详情内部滚动，外层不延伸。核心内容最大宽度 760px，三列两行统计、窄屏响应式、短内容居中。22 个共享展示案例（含空列表），不再保留已移除授权功能的展示案例。十一形态、推理协议、缓存及骨架屏不变。

离线 Core 全量 3642 通过、78 跳过、109 子测试（最后精简及新增策略回归前）；Node 232 通过；Chromium 340 项（22 个账户案例 × 深浅主题 × 5 宽度及其他页面）；真实 Windows、商业账户及未公开兼容接口仍待实测。


账户列表仅显示可直接使用当前 API Key 查询的供应商，阿里云等不支持者不进入账户列表（不影响模型调用和配置）；查询失败及零余额仍显示。模型目录/能力抽屉按需读取公开 models.dev 产品目录，匹配官方端点和精确模型 ID；SDK 型官方按量接口可按明确供应商家族匹配。公开参考只填未知展示字段，不能改变运行时能力、手动声明、推理设置或计费；少量带日期的公开资料快照用于离线回退。未匹配或网络失败保留未知。无新增周期请求或依赖。
