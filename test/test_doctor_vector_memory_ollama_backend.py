"""Doctor's Vector Memory section judges only the embedding backend that is selected.

With ``memory.embedding_provider: "ollama_http"`` the vendored llama.cpp runtime
and its model file are never used, and the gateway never downloads the model. On
a CPU the runtime refuses (no AVX), doctor still loaded it, printed that it failed,
said the model downloads on gateway start, probed the model CDN and exited 1.
"""

from __future__ import annotations

import types
import urllib.request

import pytest
from cli_helpers import _pin_default_config

from kiro_crew.doctor_checks import features

_UNUSABLE = types.SimpleNamespace(error="file not found", path=None, model_id="", dim=0)
_NOT_USED = "⏹ not used: memory.embedding_provider is ollama_http"


def _host_without_avx(mp, provider: str | None, custom) -> list[str]:
    """A Linux x86_64 host whose CPU the loader refuses, with no model file; the CDN requests."""
    import kiro_crew.cli_doctor as doc
    import kiro_crew.embeddings as emb

    _pin_default_config(mp)
    mp.delenv("LLAMA_CPP_LIB_PATH", raising=False)
    mp.setattr(doc, "_load_llama_class", lambda: None)
    mp.setattr(doc, "_platform_libs_dirname", lambda: "linux_x86_64")
    mp.setattr(doc, "verify_vendored_libs", lambda: {})
    mp.setattr(doc, "model_file_present", lambda path=None: False)
    mp.setattr(doc, "resolve_custom_model", lambda: custom)
    mp.setattr(doc, "_resolve_model_url", lambda: "https://cdn.example/model.gguf")
    memory = {"embedding_provider": provider} if provider else {}
    mp.setattr(emb, "_read_memory_config", lambda: memory)
    requests: list[str] = []

    def _count_urlopen(req, *args, **kwargs):
        requests.append(getattr(req, "full_url", str(req)))
        raise OSError("no network in this test")

    mp.setattr(urllib.request, "urlopen", _count_urlopen)
    return requests


@pytest.mark.parametrize("custom", [None, _UNUSABLE])
def test_the_ollama_backend_judges_neither_runtime_nor_model(_floor_monkeypatch, custom, capsys):
    requests = _host_without_avx(_floor_monkeypatch, "ollama_http", custom)
    _floor_monkeypatch.setenv("LLAMA_CPP_LIB_PATH", "")  # a note the in-process runtime prints

    issues: list[str] = []
    features._doctor_vector_memory(issues)

    out = capsys.readouterr().out
    assert issues == [], out
    assert f"runtime:     {_NOT_USED}" in out and f"model:       {_NOT_USED}" in out
    assert "failed to load" not in out and "downloads in background" not in out, out
    assert "lib path" not in out, out
    assert requests == [], "no CDN probe for a download that never happens"


@pytest.mark.parametrize(
    ("provider", "custom", "expected"),
    [
        (None, None, ["embedding runtime"]),
        ("llama_cpp", _UNUSABLE, ["embedding runtime", "custom embedding model unusable"]),
    ],
)
def test_the_in_process_backend_is_judged_as_before(
    _floor_monkeypatch, provider, custom, expected, capsys
):
    _host_without_avx(_floor_monkeypatch, provider, custom)

    issues: list[str] = []
    features._doctor_vector_memory(issues)

    out = capsys.readouterr().out
    assert issues == expected, out
    assert "runtime:     ❌ vendored runtime failed to load" in out
    assert "not used" not in out
