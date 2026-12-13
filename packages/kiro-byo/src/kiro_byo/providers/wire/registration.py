"""Reviewed shared transport inventory; registry gates caller scope."""
from ..capabilities import responses_transport_ids

def adapters(make_adapter):
    _OPENAI = make_adapter("openai-compatible", "openai_compatible")
    _ADAPTERS = {
        "openai-compatible": _OPENAI,
        "openai-chat-completions": _OPENAI,
        "anthropic-messages": make_adapter("anthropic-messages", "anthropic_messages"),
        "minimax-messages": make_adapter("minimax-messages", "anthropic_messages"),
        "gemini-generate-content": make_adapter("gemini-generate-content", "gemini_generate_content"),
        "gemini-interactions": make_adapter("gemini-interactions", "gemini_interactions"),
        "bedrock-converse": make_adapter("bedrock-converse", "bedrock_converse"),
        "cohere-v2": make_adapter("cohere-v2", "cohere_v2"),
        "qwen-chat-v1": make_adapter("qwen-chat-v1", "qwen_chat"),
        "zhipu-chat-v4": make_adapter("zhipu-chat-v4", "zhipu_chat"),
        "mistral-chat-v1": make_adapter("mistral-chat-v1", "mistral_chat"),
        "moonshot-chat-v1": make_adapter("moonshot-chat-v1", "moonshot_chat"),
        "xiaomi-mimo-chat": make_adapter("xiaomi-mimo-chat", "xiaomi_mimo"),
    }
    for _transport in responses_transport_ids():
        _ADAPTERS[_transport] = make_adapter(_transport, "responses_api")

    return _ADAPTERS
