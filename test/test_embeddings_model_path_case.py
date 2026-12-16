"""The GGUF load gate judges a model under ``models`` whatever case its path is spelled in.

Windows paths ignore letter case, so a configured ``memory.embed_model_path`` spelled
with a lower-case drive letter names the same file as the models folder. The gate must
still take the checked branch for it, where a second hard link refuses the load.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew import embeddings_model


def _fold_case(path):
    return os.fspath(path).lower()


@pytest.fixture
def linked_model(tmp_path):
    root = tmp_path / "models"
    root.mkdir()
    model = root / "custom.gguf"
    model.write_bytes(b"GGUF" + b"\0" * 1024)
    try:
        os.link(model, tmp_path / "second_link.gguf")
    except OSError:
        pytest.skip("hard links are not available here")
    if os.stat(model).st_nlink < 2:
        pytest.skip("this file system does not count hard links")
    return model


def test_a_hard_linked_model_spelled_in_another_case_is_refused(linked_model, monkeypatch):
    # Simulate a case-insensitive platform on any host: the models folder is reported
    # in upper case, the file keeps the spelling that exists on disk.
    monkeypatch.setattr(os.path, "normcase", _fold_case)
    monkeypatch.setattr(
        embeddings_model, "models_dir", lambda: Path(str(linked_model.parent).upper())
    )

    assert embeddings_model._model_file_stamp_unaliased(linked_model) is None


def test_a_model_outside_the_models_folder_keeps_the_plain_stamp(tmp_path, monkeypatch):
    monkeypatch.setattr(os.path, "normcase", _fold_case)
    monkeypatch.setattr(embeddings_model, "models_dir", lambda: tmp_path / "models")
    outside = tmp_path / "elsewhere.gguf"
    outside.write_bytes(b"GGUF" + b"\0" * 1024)
    try:
        os.link(outside, tmp_path / "other_name.gguf")
    except OSError:
        pytest.skip("hard links are not available here")

    assert embeddings_model._model_file_stamp_unaliased(outside) == (
        embeddings_model._model_file_stamp(outside)
    )
