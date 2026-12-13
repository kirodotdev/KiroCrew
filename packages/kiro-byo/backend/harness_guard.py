"""Fail-closed BYO/Kiro selection guard; no host source or permissions changes.

This module only validates a proposed *future-session* Crew configuration.
It cannot switch existing ACP sessions, certify a spawned backend, or restart
KiroCrew.  A configured Kiro CLI may be promoted to KAS by the host resolver.
"""
from __future__ import annotations


class HarnessSelectionError(ValueError):
    """Stable machine error code + diagnostic; UI localizes by code."""

    def __init__(self, message: str, code: str = "HARNESS_SELECTION_REFUSED") -> None:
        super().__init__(message)
        self.code = code


def selected_backend_for(target: str, *, available: set[str],
                         has_byo_executable: bool) -> str:
    if target == "byo":
        if not has_byo_executable:
            raise HarnessSelectionError(
                "当前 KiroCrew 进程没有可用的 BYO ACP 启动程序。"
                "仅安装 BYO App ZIP 不会自动替换宿主执行文件；"
                "请先完成受控 Windows 启动配置，并完全重启 Crew/Gateway。",
                "HARNESS_EXECUTABLE_MISSING",
            )
        if "kiro" not in available:
            raise HarnessSelectionError("宿主未公开可选的 kiro 后端，不能强行注册 BYO。", "HARNESS_KIRO_UNAVAILABLE")
        return "kiro"
    if target == "official_kas":
        if "kas" not in available:
            raise HarnessSelectionError("当前宿主未公开官方 KAS 后端，无法安全切换。", "HARNESS_KAS_UNAVAILABLE")
        return "kas"
    raise HarnessSelectionError("未知引擎选项；只允许 byo 或 official_kas", "HARNESS_INVALID_TARGET")


def check_selection_preconditions(*, expected: str, effective: str,
                                  local_override: bool, desired: str) -> bool:
    """Return True only if a write is needed and can have an effect.

    Never alter config.json when config.local.json shadows that key.  An
    already-effective selection is a no-op; it does not verify active ACP.
    """
    if expected != effective:
        raise HarnessSelectionError("Crew 后端设置已变化，请刷新 BYO 页面后重试。", "HARNESS_STALE_SELECTION")
    if effective == desired:
        return False
    if local_override:
        raise HarnessSelectionError(
            "config.local.json 正在覆盖 agent.acp_backend。为避免修改无效配置，"
            "本次未写入；请先在 KiroCrew 设置中移除该覆盖，再重试。",
            "HARNESS_LOCAL_OVERRIDE",
        )
    return True
