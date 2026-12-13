"""Stable management-status snapshot for the KiroCrew App UI.

The UI should render facts, not re-implement backend health policy.  This module
turns provider, integration, runtime-capability and telemetry data into one
small, versioned status model that can be consumed by the sidebar, overview
page, diagnostics and future host surfaces.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping


def _dict(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def count_enabled_models(providers: Iterable[Any]) -> int:
    """Count configured, non-hidden models of enabled provider instances.

    This is a catalogue visibility count, not a claim of API availability or
    Agent eligibility. Identical model IDs on different connections are distinct.
    """
    return sum(
        1
        for provider in providers
        if _dict(provider).get("enabled") is not False
        for model in _list(_dict(provider).get("models"))
        if not _dict(model).get("hidden")
    )


def build_overview_snapshot(
    *,
    version: str,
    app_home: str,
    credential_backend: str,
    providers: list[dict[str, Any]],
    runtime_capabilities: Mapping[str, Any],
    native_tools: list[str],
    integration: Mapping[str, Any],
    diagnostics: Mapping[str, Any],
) -> dict[str, Any]:
    """Return the management UI's authoritative summary model.

    No secrets or prompt/tool content belong here.  The result intentionally
    contains only facts already safe for the existing status/telemetry APIs.
    """

    integ = _dict(integration)
    diag = _dict(diagnostics)
    session_caps = _list(_dict(runtime_capabilities).get("session_capabilities"))

    providers = [p for p in providers if p.get("enabled") is not False]
    provider_count = len(providers)
    model_count = count_enabled_models(providers)
    supported = bool(integ.get("supported"))
    installed = bool(integ.get("installed"))
    active = bool(integ.get("active", installed))
    restart_required = bool(integ.get("restart_required"))
    repairable = bool(integ.get("repairable"))
    failed_turns = int(diag.get("failed") or 0)

    alerts: list[dict[str, str]] = []
    if integ.get("deployment_mode") == "native-executable-override":
        # A present executable does not prove that Crew spawned it, that BYO
        # could authenticate or that the tool-approval path passed. Never
        # turn a process-env observation into a success badge.
        native = _dict(integ.get("native_engine"))
        if integ.get("legacy_patches_present"):
            state, label, tone = "legacy_restore_required", "待恢复旧补丁", "warning"
            title = "旧源码补丁记录仍在"
            detail = "先从应用内的完整备份恢复原版 Crew（保留数据），再用独立 ACP 启动器启动。"
        elif not native.get("active_candidate"):
            state, label, tone = "native_launch_required", "等待换引擎", "warning"
            title = "还没有检测到 Kiro 家族的 BYO 引擎替换"
            detail = "请完整退出 Crew/Gateway，并使用 BYO 的 Windows 启动器设置 KIROCREW_KIRO_BIN。"
        elif provider_count == 0:
            state, label, tone = "needs_provider", "需要 Provider", "warning"
            title = "BYO 引擎环境已发现，但尚未配置模型供应商"
            detail = "请先配置 BYO Provider，再执行 doctor 和真实会话验收。"
        else:
            state, label, tone = "native_pending_e2e", "换引擎待验证", "warning"
            title = "已检测到 BYO 引擎覆盖，尚未经过会话验证"
            detail = "环境与路径已就绪候选；请分别测试主会话、Bot、Stop、MCP 与审批。"
        alerts.append({"id": state, "tone": tone,
                       "title": title, "detail": detail, "action": "integration"})
    elif not supported:
        state = "incompatible"
        label = "Crew 不兼容"
        tone = "error"
        alerts.append({
            "id": "integration-incompatible",
            "tone": "error",
            "title": "当前 KiroCrew 版本无法安全集成",
            "detail": str(integ.get("error") or "未匹配到受支持的 0.9 semantic integration profile。"),
            "action": "integration",
        })
    elif not installed:
        state = "needs_integration"
        label = "需要集成"
        tone = "warning"
        alerts.append({
            "id": "integration-required",
            "tone": "warning",
            "title": "集成需要安装或更新",
            "detail": "安装或修复 Integration 并重启 KiroCrew 后，Kiro BYO 才能作为 Agent Harness 使用。",
            "action": "integration",
        })
    elif restart_required:
        state = "restart_pending"
        label = "重启 KiroCrew"
        tone = "warning"
        alerts.append({
            "id": "integration-restart",
            "tone": "warning",
            "title": "集成已写入，请重启 KiroCrew",
            "detail": "请正常退出并重开 KiroCrew；重开后还需通过新的 BYO ACP 会话单独验证。",
            "action": "integration",
        })
    elif repairable:
        state = "repairable"
        label = "需要修复"
        tone = "warning"
        alerts.append({
            "id": "integration-repairable",
            "tone": "warning",
            "title": "检测到不完整的 Kiro BYO 集成",
            "detail": "当前 seam 仍可安全识别，可以从设置中的 KiroCrew 集成执行事务修复。",
            "action": "integration",
        })
    elif not (active or bool(integ.get("restart_observed"))):
        # Installation on disk alone is not enough: the current Gateway must
        # have restarted since installation or invoked the BYO adapter. An ACP
        # session handshake is a SEPARATE diagnostic, not app health.
        state = "integration_unverified"
        label = "宿主加载待确认"
        tone = "warning"
        alerts.append({
            "id": "integration-verification",
            "tone": "warning",
            "title": "已安装集成，但尚未确认当前宿主已加载",
            "detail": "请检查当前 KiroCrew Gateway 是否已重新启动并加载 BYO 补丁；无需为了 ACP 诊断反复重装。",
            "action": "integration",
        })
    elif provider_count == 0:
        state = "needs_provider"
        label = "需要 Provider"
        tone = "warning"
        alerts.append({
            "id": "provider-required",
            "tone": "warning",
            "title": "尚未配置模型供应商",
            "detail": "添加 Provider 并发现模型后即可从 KiroCrew 选择具体模型。",
            "action": "providers",
        })
    else:
        state = "ready"
        label = "运行正常"
        tone = "success"

    if state == "ready":
        alerts.append({
            "id": "ready",
            "tone": "success",
            "title": "Kiro BYO 已就绪",
            "detail": "宿主补丁已加载，管理接口和 Provider 已就绪。ACP 会话、Bot 与 Worker 的独立验收结果请在集成诊断中查看。",
            "action": "overview",
        })

    return {
        "schema_version": 1,
        # Runtime/integration facts drive global health. A failed or cancelled
        # turn is a request outcome and must never downgrade the app shell.
        "health": {"state": state, "label": label, "tone": tone},
        "runtime_health": {"state": state, "label": label, "tone": tone},
        "request_outcome": {
            "turns": int(diag.get("turns") or 0),
            "success": int(diag.get("success") or 0),
            "failed": failed_turns,
            "cancelled": int(diag.get("cancelled") or 0),
            "interrupted": int(diag.get("interrupted") or 0),
            "error_categories": dict(_dict(diag.get("error_categories"))),
        },
        "version": version,
        "crew_version": str(integ.get("crew_version") or "unknown"),
        "provider_count": provider_count,
        "model_count": model_count,
        "credential_backend": credential_backend,
        "app_home": app_home,
        "session_capability_count": len(session_caps),
        "native_tools": list(native_tools),
        "native_tool_count": len(native_tools),
        "integration": {
            "installed": installed,
            "active": active,
            "restart_required": restart_required,
            "restart_observed": bool(integ.get("restart_observed")),
            "adapter_invoked": bool(integ.get("adapter_invoked")),
            "host_runtime_ready": bool(installed and supported and not restart_required
                                       and not repairable and
                                       (active or bool(integ.get("restart_observed")))),
            "host_acp_verified": bool(integ.get("host_acp_verified")),
            "host_acp_diagnostic": str(integ.get("host_acp_diagnostic") or ""),
            "verification_pending": bool(integ.get("verification_pending")),
            "supported": supported,
            "repairable": repairable,
            "baseline": str(integ.get("baseline") or ""),
            "strategy": str(integ.get("strategy") or ""),
            "runtime_version": str(integ.get("runtime_version") or ""),
            "app_home_bound": bool(integ.get("app_home_bound")),
            "deployment_mode": str(integ.get("deployment_mode") or ""),
            "legacy_patches_present": bool(integ.get("legacy_patches_present")),
            "native_engine": dict(_dict(integ.get("native_engine"))),
        },
        "diagnostics": {
            "turns": int(diag.get("turns") or 0),
            "success": int(diag.get("success") or 0),
            "failed": failed_turns,
            "median_first_visible_ms": float(diag.get("median_first_visible_ms") or 0),
            "median_total_ms": float(diag.get("median_total_ms") or 0),
            "input_tokens": int(diag.get("input_tokens") or 0),
            "output_tokens": int(diag.get("output_tokens") or 0),
            "cached_tokens": int(diag.get("cached_tokens") or 0),
            "cache_write_tokens": int(diag.get("cache_write_tokens") or 0),
            "reasoning_tokens": int(diag.get("reasoning_tokens") or 0),
            "cache_usage_reported_turns": int(diag.get("cache_usage_reported_turns") or 0),
            "reasoning_usage_reported_turns": int(diag.get("reasoning_usage_reported_turns") or 0),
            "cache_hit_rate": diag.get("cache_hit_rate") if isinstance(diag.get("cache_hit_rate"), (int, float)) else None,
        },
        "alerts": alerts,
        "capability_policy": (
            "Provider preset 只负责连接模板；reasoning、tools、modalities 等能力属于具体模型，"
            "由运行时发现结果决定。"
        ),
    }
