"""An operator's ``LLAMA_CPP_LIB_PATH`` runtime offloads the embedder's layers.

The override is the documented way to load a GPU build, and the vendored constructor
passes ``n_gpu_layers=0`` unless asked. With the override set the load asks for every
layer on the device, and a load that fails that way is retried on the CPU in the same
place (the embedding child or this process). The bundled runtime keeps the constructor
call it always had.

No test loads a real model or hits the network.
"""

from __future__ import annotations

import pathlib

import pytest

import kiro_crew.embeddings as embeddings_mod
from kiro_crew import embeddings_llama
from kiro_crew.embeddings import LlamaCppEmbedder
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_ENV = "LLAMA_CPP_LIB_PATH"


def _load(tmp_path: pathlib.Path, monkeypatch, *, refuse_offload: bool = False) -> list[dict]:
    """Load a fake model and return the kwargs of every constructor call, in order."""

    class _RecordingLlama:
        calls: list[dict] = []

        def __init__(self, **kwargs):
            type(self).calls.append(dict(kwargs))
            if refuse_offload and "n_gpu_layers" in kwargs:
                raise ValueError("Failed to load model from file")

        def create_embedding(self, texts):
            return {"data": [{"embedding": [0.1] * embeddings_mod._DEFAULT_DIM} for _ in texts]}

    monkeypatch.setattr("kiro_crew.embeddings._load_llama_class", lambda: _RecordingLlama)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"g" * (embeddings_mod._GGUF_MIN_BYTES + 100_000))
    emb = LlamaCppEmbedder(model_path=model)
    try:
        assert emb.wait_ready(timeout=FALLBACK_TIMEOUT_SECS), "fake model failed to load"
    finally:
        emb.close()
    return _RecordingLlama.calls


def test_the_bundled_runtime_passes_no_gpu_argument(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(_ENV, raising=False)
    calls = _load(tmp_path, monkeypatch)
    assert len(calls) == 1
    assert "n_gpu_layers" not in calls[0]


def test_an_override_offloads_every_layer(tmp_path, monkeypatch) -> None:
    override = tmp_path / "gpu-build"
    override.mkdir()
    monkeypatch.setenv(_ENV, str(override))
    calls = _load(tmp_path, monkeypatch)
    assert len(calls) == 1
    assert calls[0]["n_gpu_layers"] == -1


def test_a_load_the_offload_breaks_is_retried_on_the_cpu(tmp_path, monkeypatch, caplog) -> None:
    override = tmp_path / "gpu-build"
    override.mkdir()
    monkeypatch.setenv(_ENV, str(override))
    with caplog.at_level("WARNING", logger=embeddings_llama.logger.name):
        calls = _load(tmp_path, monkeypatch, refuse_offload=True)
    assert [call.get("n_gpu_layers") for call in calls] == [-1, None]
    assert {k: v for k, v in calls[0].items() if k != "n_gpu_layers"} == calls[1]
    assert any("loading it on the CPU instead" in r.getMessage() for r in caplog.records)


def test_an_empty_override_is_no_override(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(_ENV, "")
    assert "n_gpu_layers" not in _load(tmp_path, monkeypatch)[0]


def _child_path(
    tmp_path, monkeypatch, *, refuse_offload: bool, sensitive: bool = False, no_child: bool = False
):
    """``_construct_llama`` with the child switch on and an override set."""
    override = tmp_path / "gpu-build"
    override.mkdir()
    monkeypatch.setenv(_ENV, str(override))
    model = tmp_path / "model.gguf"
    model.write_bytes(b"g" * 1024)
    children: list[dict] = []
    in_process: list[dict] = []

    def child(kwargs, *, stamp):
        children.append(dict(kwargs))
        if no_child or sensitive or (refuse_offload and "n_gpu_layers" in kwargs):
            raise RuntimeError("the child could not load the model")
        return object()

    def llama_cls(**kwargs):
        in_process.append(kwargs)
        return object()

    monkeypatch.setattr(embeddings_mod, "embedding_child_process_enabled", lambda: True)
    monkeypatch.setattr(embeddings_llama, "is_vendored_llama_class", lambda _cls: True)
    monkeypatch.setattr(embeddings_llama, "ChildLlama", child)
    monkeypatch.setattr(embeddings_mod, "_is_sensitive_model_path", lambda _path: sensitive)
    stamp = embeddings_llama._model_file_stamp_unaliased(model)
    return (
        children,
        in_process,
        lambda: embeddings_llama._construct_llama(llama_cls, {"model_path": str(model)}, stamp),
    )


def test_a_child_the_offload_breaks_is_retried_as_a_cpu_child(tmp_path, monkeypatch) -> None:
    children, in_process, construct = _child_path(tmp_path, monkeypatch, refuse_offload=True)
    construct()
    assert [c.get("n_gpu_layers") for c in children] == [-1, None]
    assert in_process == []


def test_a_refused_model_path_is_not_retried(tmp_path, monkeypatch) -> None:
    children, in_process, construct = _child_path(
        tmp_path, monkeypatch, refuse_offload=False, sensitive=True
    )
    with pytest.raises(RuntimeError):
        construct()
    assert len(children) == 1 and in_process == []


def test_after_both_children_fail_the_gateway_loads_with_the_cpu_call(
    tmp_path, monkeypatch
) -> None:
    children, in_process, construct = _child_path(
        tmp_path, monkeypatch, refuse_offload=False, no_child=True
    )
    construct()
    assert [c.get("n_gpu_layers") for c in children] == [-1, None]
    assert len(in_process) == 1 and "n_gpu_layers" not in in_process[0]


def test_a_model_file_changed_under_the_load_is_not_retried(tmp_path, monkeypatch) -> None:
    override = tmp_path / "gpu-build"
    override.mkdir()
    monkeypatch.setenv(_ENV, str(override))
    model = tmp_path / "model.gguf"
    model.write_bytes(b"g" * 1024)
    stale = embeddings_llama._model_file_stamp_unaliased(model)
    model.write_bytes(b"h" * 2048)
    calls: list[dict] = []

    def build(kwargs):
        calls.append(kwargs)
        raise RuntimeError("could not load")

    with pytest.raises(RuntimeError):
        embeddings_llama._offload_or_cpu(build, {"model_path": str(model)}, stale)
    assert len(calls) == 1
