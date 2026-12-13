"""Provider-neutral inference API."""
from .base import ChatTurn, ProviderAdapter, ProviderError, ProviderInterrupted, ProviderTransportError, ToolCall, UsageInfo
from .registry import adapter_for, chat_completion, chat_completion_turn

__all__ = [
    "ChatTurn",
    "ProviderAdapter",
    "ProviderError",
    "ProviderInterrupted",
    "ProviderTransportError",
    "ToolCall",
    "UsageInfo",
    "OpenAICompatibleError",
    "OpenAICompatibleInterrupted",
    "adapter_for",
    "chat_completion",
    "chat_completion_turn",
]


def __getattr__(name: str):
    # Preserve legacy exception identity without loading the Chat codec for
    # every ACP child, metadata-only caller or other transport.
    if name in {"OpenAICompatibleError", "OpenAICompatibleInterrupted"}:
        from . import openai_compatible
        return getattr(openai_compatible, name)
    raise AttributeError(name)


def __dir__():
    return sorted(set(globals()) | set(__all__))
