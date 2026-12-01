"""The backend SDK's atomic write through a pinned parent (seam level 27).

A former built-in that keeps an order file in a folder anything of the same user can
swap wrote it with the gateway's ``atomic_write(parent_dir_fd=)`` by private name, after
asking ``pinned_parent_replace_supported``. What is pinned: both are the gateway's own,
looked up at call time and published at level 27 (the keyword in ``_KEYWORD_LEVELS``);
a write through a pinned parent lands in the folder the descriptor holds even after
the name is moved to another folder; and the private write's refusals hold through the
SDK, so a platform without the descriptor calls and a combination with
``restrict_to_owner`` raise instead of writing unpinned.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import atomic_write as gateway_atomic_write
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import files as sdk_files

_PINNABLE = gateway_atomic_write.pinned_parent_replace_supported()


def test_both_are_published_at_seam_level_twenty_seven() -> None:
    assert sdk._LAZY_EXPORTS["pinned_parent_replace_supported"] == "files"
    assert sdk._EXPORT_LEVELS["pinned_parent_replace_supported"] == 27 <= sdk.SDK_LEVEL
    assert sdk._KEYWORD_LEVELS["parent_dir_fd"] == 27 <= sdk.SDK_LEVEL
    assert sdk.pinned_parent_replace_supported is sdk_files.pinned_parent_replace_supported


@pytest.mark.parametrize("answer", [True, False])
def test_the_capability_is_the_gateways_answer_at_call_time(monkeypatch, answer: bool) -> None:
    monkeypatch.setattr(gateway_atomic_write, "pinned_parent_replace_supported", lambda: answer)
    assert sdk.pinned_parent_replace_supported() is answer


def test_the_descriptor_reaches_the_gateways_write(monkeypatch, tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []

    def _write(path: Any, content: Any, **kwargs: Any) -> None:
        calls.append({"path": path, "content": content, **kwargs})

    monkeypatch.setattr(gateway_atomic_write, "atomic_write", _write)
    sdk.atomic_write(tmp_path / "order", "a\n", fsync=True, newline="", parent_dir_fd=7)
    sdk.atomic_write(tmp_path / "plain", "b\n")

    assert calls[0]["parent_dir_fd"] == 7 and calls[0]["fsync"] is True
    assert calls[1]["parent_dir_fd"] is None


@pytest.mark.skipif(not _PINNABLE, reason="no descriptor-relative open and rename here")
def test_a_pinned_write_lands_in_the_folder_the_descriptor_holds(tmp_path: Path) -> None:
    held = tmp_path / "store"
    held.mkdir()
    fd = os.open(held, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # The name moves to another folder after the caller pinned it.
        moved = tmp_path / "moved-away"
        held.rename(moved)
        held.mkdir()
        sdk.atomic_write(held / "order", "unit-1\n", newline="", parent_dir_fd=fd)
    finally:
        os.close(fd)

    assert (moved / "order").read_text(encoding="utf-8") == "unit-1\n"
    assert not (held / "order").exists()
    assert sorted(p.name for p in moved.iterdir()) == ["order"]


def test_a_platform_without_the_descriptor_calls_refuses_rather_than_write_unpinned(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(gateway_atomic_write, "pinned_parent_replace_supported", lambda: False)
    with pytest.raises(ValueError, match="parent_dir_fd"):
        sdk.atomic_write(tmp_path / "order", "x\n", parent_dir_fd=3)
    assert not (tmp_path / "order").exists()


def test_an_owner_only_lockdown_cannot_ride_a_pinned_parent(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="restrict_to_owner"):
        sdk.atomic_write(tmp_path / "secret", "x\n", restrict_to_owner=True, parent_dir_fd=3)
    assert not (tmp_path / "secret").exists()
