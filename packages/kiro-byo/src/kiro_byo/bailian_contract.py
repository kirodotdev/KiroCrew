"""Documented Alibaba Model Studio Chat reasoning contracts.

These are syntax/feature limits, not entitlement or live API evidence. Never
apply them based on a provider's display name or to an arbitrary proxy.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit
import re
from typing import Any


@dataclass(frozen=True)
class ChatReasoningContract:
    can_disable: bool
    default_enabled: bool
    levels: tuple[str, ...]
    default_level: str = ""
    allow_budget: bool = False
    off_value: str = "false"


_GLM_FULL = ("minimal", "low", "medium", "high", "xhigh", "max")
_GLM52 = ChatReasoningContract(True, True, _GLM_FULL)
# Only exact documented IDs; a new snapshot must be reviewed explicitly.
_CONTRACTS = {
    "glm-5.3": ChatReasoningContract(False, True, ("low", "high", "max"), "max"),
    "glm-5.2": _GLM52,
    "glm-5.2-fast-preview": _GLM52,
    "glm-5.2-us": _GLM52,
    "glm-5.1": ChatReasoningContract(True, True, _GLM_FULL[:-1]),
    "glm-5": ChatReasoningContract(True, True, _GLM_FULL[:-1]),
    "deepseek-v4-pro": ChatReasoningContract(True, True, ("high", "max"), "high"),
    "deepseek-v4-pro-0813": ChatReasoningContract(True, True, ("low", "high", "max"), "high"),
    "deepseek-v4-flash": ChatReasoningContract(True, True, ("high", "max"), "high"),
    "deepseek-v4-flash-0731": ChatReasoningContract(True, True, ("low", "high", "max"), "high"),
    "deepseek-v4.1-flash": ChatReasoningContract(True, True, ("low", "high", "max"), "high"),
    "qwen3.7-plus": ChatReasoningContract(True, True, ()),
    "qwen3.7-max": ChatReasoningContract(True, True, ()),
    "qwen4-max": ChatReasoningContract(True, True, ("low", "high", "xhigh"), "high", True),
    "qwen3.8-max": ChatReasoningContract(True, True, ("low", "medium", "xhigh"), "xhigh", True),
    "qwen3.8-max-0902": ChatReasoningContract(True, True, ("low", "medium", "xhigh"), "xhigh", True),
    "qwen3.8-flash": ChatReasoningContract(True, True, ("low", "medium", "xhigh"), "xhigh", True),
    "qwen3.8-2.4t-a95b": ChatReasoningContract(True, True, ("low", "medium", "xhigh"), "xhigh", True),
    "qwen3.8-27b": ChatReasoningContract(True, True, ("low", "medium", "xhigh"), "xhigh", True),
    "kimi-k2.7-code": ChatReasoningContract(False, True, ()),
    "kimi/kimi-k2.7-code": ChatReasoningContract(False, True, ()),
    "kimi/kimi-k2.7-code-highspeed": ChatReasoningContract(False, True, ()),
}


# The same model may expose a narrower vocabulary on Responses.
# Official Responses documentation: older hybrid models use enable_thinking,
# not invented reasoning.effort grades. Exact deployments only.
_RESPONSES_TOGGLE = ChatReasoningContract(True, True, (), off_value="false")
_RESPONSES_CONTRACTS = {
    "qwen3.7-plus": _RESPONSES_TOGGLE,
    "qwen3.7-max": _RESPONSES_TOGGLE,
    "deepseek-v4.1-flash": ChatReasoningContract(True, True, ("low", "high", "max"), "high", off_value="none"),
    "glm-5.2": ChatReasoningContract(True, True, ("high", "max"), "high", off_value="none"),
    "glm-5.3": ChatReasoningContract(False, True, ("low", "high", "max"), "max", off_value="none"),
    "qwen4-max": ChatReasoningContract(True, True, ("low", "high", "xhigh"), "high", off_value="none"),
    "qwen3.8-max": ChatReasoningContract(True, True, ("low", "medium", "xhigh"), "xhigh", off_value="none"),
    "qwen3.8-max-0902": ChatReasoningContract(True, True, ("low", "medium", "xhigh"), "xhigh", off_value="none"),
    "qwen3.8-flash": ChatReasoningContract(True, True, ("low", "medium", "xhigh"), "xhigh", off_value="none"),
    "qwen3.8-2.4t-a95b": ChatReasoningContract(True, True, ("low", "medium", "xhigh"), "xhigh", off_value="none"),
    "qwen3.8-27b": ChatReasoningContract(True, True, ("low", "medium", "xhigh"), "xhigh", off_value="none"),
    "deepseek-v4-pro": ChatReasoningContract(True, True, ("high", "max"), "high", off_value="none"),
}


def verified_bailian_chat(base_url: str, chat_path: str = "/chat/completions") -> bool:
    """Check actual request target, not just the configured base URL."""
    if chat_path not in {"/chat/completions", "chat/completions"}:
        return False
    try:
        target = urlsplit(str(base_url or ""))
        if (target.scheme != "https" or target.username or target.password
                or target.port not in (None, 443)
                or target.path.rstrip("/") not in ("/compatible-mode/v1", "/v1")
                or target.query or target.fragment):
            return False
        host = str(target.hostname or "").lower()
    except ValueError:
        return False
    from .provider_catalog import official_endpoint_for_preset
    from .provider_catalog import provider_preset
    if target.path.rstrip("/") == "/v1":
        return host in {"coding.dashscope.aliyuncs.com", "coding-intl.dashscope.aliyuncs.com"} and any(official_endpoint_for_preset(provider_preset(pid), base_url) for pid in ("qwen", "qwen-tokenplan"))
    return (any(official_endpoint_for_preset(provider_preset(pid), base_url)
                for pid in ("qwen", "qwen-tokenplan")) or bool(re.fullmatch(
                    r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.(?:cn-beijing|cn-hongkong|ap-southeast-1|ap-northeast-1|eu-central-1|us-east-1)\.maas\.aliyuncs\.com",
                    host)))


def bailian_chat_model(wire_id: str) -> bool:
    # Model Studio documents this extension across these families, not just Qwen.
    return str(wire_id or "").strip().lower().startswith(("qwen", "glm-", "deepseek-", "kimi-", "kimi/"))


def effective_chat_transport(base_url: str, chat_path: str, provider_type: str,
                             override: str, wire_id: str) -> str:
    if override:
        return override
    if (provider_type in {"openai-compatible", "openai-chat-completions"}
            and bailian_chat_model(wire_id) and verified_bailian_chat(base_url, chat_path)):
        return "qwen-chat-v1"
    return provider_type


def reasoning_contract(base_url: str, chat_path: str, transport: str,
                       wire_id: str) -> ChatReasoningContract | None:
    mid = str(wire_id or "").strip().lower()
    if transport == "qwen-responses" and verified_bailian_chat(base_url):
        return _RESPONSES_CONTRACTS.get(mid)
    if transport == "qwen-chat-v1" and verified_bailian_chat(base_url, chat_path):
        return _CONTRACTS.get(mid)
    return None


def project_reasoning(capabilities: dict[str, Any], contract: ChatReasoningContract | None) -> dict[str, Any]:
    """Project official wire constraints after manual metadata; never edit disk.

    The declaration and its provenance remain stored for review, but a known
    invalid control cannot override the installed encoder's exact contract.
    """
    if contract is None:
        return capabilities
    from .models.model_intelligence import normalize_reasoning_capability
    result = dict(capabilities)
    result["reasoning"] = normalize_reasoning_capability(
        raw_reasoning={
            "mode": "levels" if contract.can_disable and contract.levels else "toggle" if contract.can_disable else "fixed",
            "thinking": {"supported": True, "can_disable": contract.can_disable,
                         "default_enabled": contract.default_enabled, "supports_auto": False,
                         "enable_value": "true" if contract.off_value == "false" else "",
                         "disable_value": contract.off_value if contract.can_disable else ""},
            "effort": {"levels": list(contract.levels), "default": contract.default_level,
                       "requires_thinking": True},
        }, source="official-bailian-wire-contract")
    return result


def restrict_connection_model_transport(base_url: str, model: dict[str, Any]) -> dict[str, Any]:
    """Coding Plan documents Chat only, not the PAYG/Token Plan Responses wire."""
    if base_url.rstrip("/") in {"https://coding.dashscope.aliyuncs.com/v1", "https://coding-intl.dashscope.aliyuncs.com/v1"} and model.get("transport") == "qwen-responses":
        return {**model, "transport": "qwen-chat-v1"}
    return model
