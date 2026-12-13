# 插件公共契约

严格安装文件名为 `Tiga.zip`、`Dyna.zip`、`Gaia.zip`；没有旧名称导入别名。文件名不是权限凭据，所有插件还必须校验完整 Manifest 与 SHA256。

- Tiga: wire ID `sky / multi / power / glitter`，默认 `multi`。
- Dyna: wire ID `miracle / flash / strong`，默认 `flash`。Strong 质量必须有独立证据且获批，不由模型名称/速度/Token 推断。
- Gaia: V1 / V2 / SV / SSV（融合与共生）；与 Tiga/Dyna 相同的 JSON-only Mode API，不加载私有代码，不提供研究工具。

卸载插件保留 Core Session 与 Gaia 历史账本，已安装包异常时拒绝执行。升级 Gaia 私有代码需先备份并按受控卸载/重装流程，不能对运行中的 Python 模块热替换。用户 UI 不显示插件内部版本号，但 Manifest 必须保留协议校验字段。
