"""Allowlisted Crew utility purposes; classification is not authorization."""
from __future__ import annotations

PURPOSES = frozenset({"chat_title", "chat_title_refresh", "dynamic_dashboard_card", "session_summary", "stt_polish", "stt_endpointing", "chat_folders", "chat_nav", "chat_auto_tag", "chat_folder_suggest", "merge_back", "poisoned_canary", "contradiction_check", "tips", "bg_oneliner"})
# Purpose to diagnostic source mapping. This never changes selection or permissions.
MEMORY_PURPOSES = frozenset({"memory_consolidation", "skill_detection", "skill_dedupe", "skill_merge", "memory_kind_label", "memory_lesson_quotes", "member_lessons_export", "contradiction_check"})
KNOWLEDGE_PURPOSES = frozenset({"knowledge_extraction", "knowledge_source_summary"})
PURPOSES |= MEMORY_PURPOSES | KNOWLEDGE_PURPOSES | frozenset({"suggestions", "slack_code_channel_router", "external_auto_title", "wake_judge"})
NATIVE_DECISION_PURPOSES = frozenset({"native_decision_model_route", "native_decision_memory_recall",
    "native_decision_message_steer", "native_decision_skills_select", "native_decision_tool_risk",
    "native_decision_compaction_keep", "native_decision_nudge_wake", "native_decision_browser_step"})
MEMORY_PURPOSES |= frozenset({"memory_dream_merge"})
PURPOSES |= MEMORY_PURPOSES | NATIVE_DECISION_PURPOSES | frozenset({"chat_title_explicit", "chat_title_regenerate"})
# Stable diagnostic sources. Each is a classification contract, never a
# permission: selection and admission stay in their own modules.
CONSOLIDATION_SOURCE = "consolidation"
KNOWLEDGE_SOURCE = "knowledge"
NATIVE_DECISION_SOURCE = "native_decision"


def _purpose_source_table() -> dict[str, str]:
    """One explicit table so every mapped purpose has an auditable source.

    All Crew-native decisions are chat work: memory recall and skill selection
    observe the chat turn, they do not consolidate memory. They previously
    reported as ``consolidation`` while their siblings reported
    ``native_decision``; the sets are disjoint, so order is irrelevant.
    """
    return {
        **dict.fromkeys(MEMORY_PURPOSES, CONSOLIDATION_SOURCE),
        **dict.fromkeys(KNOWLEDGE_PURPOSES, KNOWLEDGE_SOURCE),
        **dict.fromkeys(NATIVE_DECISION_PURPOSES, NATIVE_DECISION_SOURCE),
    }


PURPOSE_SOURCE = _purpose_source_table()
# Only positively identified, short metadata work receives the economy override.
ECONOMY = frozenset({"external_auto_title", "chat_title", "chat_title_refresh", "chat_title_explicit", "chat_title_regenerate", "chat_folders", "chat_nav", "chat_auto_tag", "chat_folder_suggest", "stt_endpointing"})


# Source contracts: one emoji, one folder index/NONE, one endpoint verdict.
# Batch link labels and topic tags can be variable length; leave them alone.
OUTPUT_BUDGETS = {"external_auto_title": 128, "chat_title": 128, "chat_title_refresh": 128,
                  "chat_title_explicit": 128, "chat_title_regenerate": 128, "chat_folders": 32, "chat_folder_suggest": 32, "stt_endpointing": 32}

def admitted_utility_purpose(session, params):
    agent_id = getattr(getattr(session, "agent", None), "agent_id", "")
    if (agent_id not in {"kirocrew-lite", "kirocrew-knowledge"}
            or not getattr(getattr(session, "host_options", None), "confirmed", False)):
        return ""
    meta = params.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    raw = kiro.get("byoUtilitySurface") if isinstance(kiro, dict) else None
    if agent_id == "kirocrew-knowledge":
        return raw if isinstance(raw, str) and raw in KNOWLEDGE_PURPOSES else ""
    return (raw if raw in PURPOSES else "bg_oneliner") if isinstance(raw, str) and raw else ""


def purpose_for_source(value, source):
    """Keep legacy evidence, but never attach a task label to unrelated turns."""
    purpose = record_utility_purpose(value)
    return purpose if source == "background" or PURPOSE_SOURCE.get(purpose) == source else ""


def record_utility_purpose(value):
    return value if isinstance(value, str) and value in PURPOSES else ""


def utility_output_budget(session, provider, model, thinking, effort, *, role, tools):
    """Cap only verified small-output, non-thinking utility calls, on supported wires.

    Do not lower the declared capability in the catalogue or touch explicit
    controls, arbitrary relay fields, summary/card/memory output, or live tools.
    Return a request-scoped copy, never a saved preference.
    """
    from dataclasses import replace
    from ..providers.transport_binding import _effective_provider
    from ..providers.wire_contracts import reasoning_off_contract
    from ..providers.base import ProviderError
    purpose = getattr(session, "active_utility_purpose", "")
    options = getattr(session, "host_options", None)
    agent = getattr(session, "agent", None)
    if (purpose not in OUTPUT_BUDGETS or role != "lead" or tools
            or not getattr(options, "confirmed", False)
            or getattr(options, "attribution_channel", "") == "consolidation"
            or getattr(session, "active_workload", "") != "background"
            or getattr(agent, "agent_id", "") != "kirocrew-lite"
            or not getattr(agent, "explicit_zero_tools", False)
            or getattr(agent, "allowed_tools", ())
            or getattr(session, "thinking_user_set", False) or getattr(session, "effort_user_set", False)
            or getattr(model, "thinking_preference", "auto") != "auto" or effort
            or getattr(model, "reasoning_mode", "") == "fixed"):
        return provider, model, 0
    try:
        transport = _effective_provider(provider, model).type
    except ProviderError:
        return provider, model, 0
    if not (getattr(model, "reasoning_supported", None) is False or
            (thinking == "off" and reasoning_off_contract(transport, model, provider=provider).state == "encodable")):
        return provider, model, 0
    extras = dict(provider.extra_body)
    known_caps = {"max_tokens", "max_completion_tokens", "max_output_tokens", "maxOutputTokens"}
    existing = known_caps.intersection(extras)
    chat = {"qwen-chat-v1", "zhipu-chat-v4", "mistral-chat-v1", "moonshot-chat-v1", "xiaomi-mimo-chat", "openai-chat-completions"}
    if transport in chat or (transport == "openai-compatible" and existing in ({"max_tokens"}, {"max_completion_tokens"})):
        key = "max_completion_tokens" if "max_completion_tokens" in existing or transport in {"openai-chat-completions", "xiaomi-mimo-chat"} else "max_tokens"
    elif transport.endswith("-responses"):
        key = "max_output_tokens"
    elif transport in {"anthropic-messages", "cohere-v2"}:
        key = "max_tokens"
    else:
        return provider, model, 0
    if transport == "xiaomi-mimo-chat" and "max_tokens" in existing:
        legacy = extras["max_tokens"]
        current = extras.get(key, legacy)
        if any(type(v) is not int or v <= 0 for v in (legacy, current)):
            return provider, model, 0
        extras[key] = min(legacy, current)
        extras.pop("max_tokens")
        existing = known_caps.intersection(extras)
    if existing - {key} or (key in extras and (type(extras[key]) is not int or extras[key] <= 0)):
        return provider, model, 0
    budget = OUTPUT_BUDGETS[purpose]
    cap = min(budget, model.max_output_tokens or budget, extras.get(key, budget))
    extras[key] = cap
    return replace(provider, extra_body=extras), replace(model, max_output_tokens=cap), cap
