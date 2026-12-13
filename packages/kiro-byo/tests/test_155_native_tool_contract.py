"""Regression cases for the native tools and provider boundary."""
from types import SimpleNamespace

import pytest

from kiro_byo import config
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.native_specs import NATIVE_TOOL_SPECS, advertised_native_tool_names
from kiro_byo.native_tools import NativeToolError, NativeToolRuntime
from kiro_byo.providers import ProviderError
from kiro_byo.providers import registry
from kiro_byo.runtime.turn_runner import TurnRunnerMixin


@pytest.mark.parametrize("name", [
    "semantic_search", "analyze_image", "extract_structured", "transcribe_audio",
])
def test_specialist_is_neither_a_local_read_nor_relay_gathering(name):
    capabilities = {spec.name: spec.capability for spec in NATIVE_TOOL_SPECS}
    native = SimpleNamespace(has_tool=capabilities.__contains__, capability_for=capabilities.get)
    session = SimpleNamespace(native=native)
    assert TurnRunnerMixin._tool_effect_class(session, "read") == "read"
    assert TurnRunnerMixin._tool_effect_class(session, name) == "external_specialist"
    assert not TurnRunnerMixin._relay_gathering_tool(session, name)


def test_text_only_model_receives_compatible_input_and_cannot_return_tool_calls(monkeypatch):
    model = ModelSpec("p", "P", "text", "Text", tool_use=False)
    provider = ProviderSpec("p", "P", "openai-compatible", "http://offline.invalid", "", (model,),
                            extra_body={"tools": [dict(fake=True)], "tool_choice": "auto"})
    messages = [{"role": "user", "content": "read it"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "prev"}]},
                {"role": "tool", "tool_call_id": "prev", "content": "a previously read result"},
                {"role": "user", "content": "summarize"}]
    tools = [NATIVE_TOOL_SPECS[0].to_tool_spec()]
    responses = SimpleNamespace(tool_calls=[])
    seen = []
    def invoke(bound, model_id, history, on_text, **kwargs):
        seen.append((bound, history, kwargs["tools"]))
        return responses
    monkeypatch.setattr(registry, "_adapter_for_scope", lambda _, *, tool_scope: SimpleNamespace(completion_turn=invoke))
    registry.chat_completion_turn(provider, model.model_id, messages, lambda _: None,
                                  model_spec=model, tools=tools)
    bound, history, sent_tools = seen[-1]
    assert not sent_tools
    assert not ({"tools", "tool_choice"} & bound.extra_body.keys())
    assert all(m["role"] != "tool" and "tool_calls" not in m for m in history)
    assert "a previously read result" in str(history)
    assert messages[2]["role"] == "tool"
    responses.tool_calls = [object()]
    with pytest.raises(ProviderError, match="tool calls"):
        registry.chat_completion_turn(provider, model.model_id, messages, lambda _: None,
                                      model_spec=model, tools=tools)


def test_edit_preserves_unchanged_bytes_and_rejects_wrong_new_count(tmp_path):
    target = tmp_path / "sample.txt"
    target.write_bytes(b"first\r\nold\r\nlast")
    runtime = NativeToolRuntime(tmp_path)
    try:
        invoke = lambda patch: runtime.execute(runtime.validate("edit", {"path": target.name, "patch": patch}))
        invoke("@@ -2 +2 @@\n-old\n+new\n")
        assert target.read_bytes() == b"first\r\nnew\r\nlast"
        with pytest.raises(NativeToolError, match="new-count"):
            invoke("@@ -2,1 +2,2 @@\n-new\n+rejected\n")
        assert target.read_bytes() == b"first\r\nnew\r\nlast"
        invoke("@@ -3 +3 @@\n-last\n\\ No newline at end of file\n++++ last\n\\ No newline at end of file\n")
        assert target.read_bytes() == b"first\r\nnew\r\n+++ last"
    finally:
        runtime.close()


def test_tool_catalogue_resolves_config_once_per_snapshot(tmp_path, monkeypatch):
    calls = []
    def load_tool_config(*args, **kwargs):
        calls.append(1)
        return KiroByoConfig(providers=(), tool_only=True)
    monkeypatch.setattr("kiro_byo.cardinal_modules.tool_layer.configuration.load_tool_config", load_tool_config)
    runtime = NativeToolRuntime(tmp_path)
    try:
        assert len(calls) == 1
        assert advertised_native_tool_names() == [spec.name for spec in runtime.specs()]
        assert len(calls) == 2
    finally:
        runtime.close()
