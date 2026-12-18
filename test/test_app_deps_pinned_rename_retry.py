"""Windows ``_PinnedDir`` renames (no descriptor; walk off on Linux): retried, pin re-checked."""

from __future__ import annotations

import os
import types
from collections.abc import Iterator
from pathlib import Path

import pytest

import kiro_crew.atomic_write as aw
from kiro_crew import platform_compat
from kiro_crew.apps.backend_runtime import provisioning


@pytest.fixture
def events() -> list[str]:
    return []


@pytest.fixture
def pin(tmp_path: Path, monkeypatch, events: list[str]) -> Iterator[provisioning._PinnedDir]:
    monkeypatch.setattr(provisioning.pinned_fs, "supports_pinned_walk", lambda: False)
    data = tmp_path / "data"
    data.mkdir()
    (data / ".deps-staging").mkdir()
    (data / ".deps-staging" / "ext.pyd").write_bytes(b"x")
    pinned = provisioning._PinnedDir(data)
    assert pinned.fd is None
    real_verify = pinned.verify

    def _verify() -> None:
        events.append("verify")
        real_verify()

    monkeypatch.setattr(pinned, "verify", _verify)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(
        aw, "time", types.SimpleNamespace(**{**vars(aw.time), "sleep": lambda _s: None})
    )
    yield pinned
    pinned.close()


def _held(monkeypatch, root: Path, events: list[str], refusals: int, on_refusal=None) -> None:
    """Refuse the first *refusals* renames under *root*, recording each attempt in *events*."""
    real_rename = os.rename

    def _rename(src, dst) -> None:
        if not os.fspath(src).startswith(str(root)):
            real_rename(src, dst)
            return
        events.append("rename")
        if events.count("rename") <= refusals:
            if on_refusal is not None:
                on_refusal()
            raise PermissionError(13, "Access is denied", os.fspath(src))
        real_rename(src, dst)

    monkeypatch.setattr(os, "rename", _rename)


@pytest.mark.parametrize("move", ["rename", "rename_out"])
def test_a_short_hold_is_retried_with_the_pin_rechecked_before_each_attempt(
    pin: provisioning._PinnedDir, monkeypatch, events: list[str], move: str
) -> None:
    _held(monkeypatch, pin.path.parent, events, 1)
    if move == "rename":
        pin.rename(".deps-staging", "deps")
        published = pin.path / "deps"
    else:
        published = pin.path.parent / "out"
        pin.rename_out(".deps-staging", published)

    assert events == ["verify", "rename", "verify", "rename"]
    assert (published / "ext.pyd").read_bytes() == b"x"
    assert not (pin.path / ".deps-staging").exists()


def test_a_hold_past_the_retry_fails_with_the_same_error(
    pin: provisioning._PinnedDir, monkeypatch, events: list[str]
) -> None:
    _held(monkeypatch, pin.path.parent, events, aw._REPLACE_MAX_ATTEMPTS)

    with pytest.raises(PermissionError, match="Access is denied"):
        pin.rename(".deps-staging", "deps")

    assert events == ["verify", "rename"] * aw._REPLACE_MAX_ATTEMPTS
    assert (pin.path / ".deps-staging" / "ext.pyd").is_file()
    assert not (pin.path / "deps").exists()


def test_a_directory_swapped_during_the_retry_is_refused_before_the_next_rename(
    pin: provisioning._PinnedDir, monkeypatch, events: list[str]
) -> None:
    data = pin.path

    def _swap() -> None:
        os.replace(data, data.with_name("moved-away"))  # rename-ok: the test swap
        data.mkdir()
        (data / ".deps-staging").mkdir()

    _held(monkeypatch, data.parent, events, 1, on_refusal=_swap)

    with pytest.raises(OSError, match="replaced mid-provisioning"):
        pin.rename(".deps-staging", "deps")

    assert events == ["verify", "rename", "verify"]
    assert (data / ".deps-staging").is_dir() and not (data / "deps").exists()


def test_a_staging_tree_swapped_during_the_publish_retry_is_never_published(
    pin: provisioning._PinnedDir, tmp_path: Path, monkeypatch
) -> None:
    (root := tmp_path / "app").mkdir()
    (root / "requirements.txt").write_text("pkg==1.0\n", encoding="utf-8")
    deps = provisioning.app_deps_dir(root)

    def _swap() -> None:
        staging = next(deps.parent.glob(provisioning._DEPS_STAGING_NAME + "-*"))
        os.replace(staging, tmp_path / "pip-tree")  # rename-ok: the test swap
        staging.mkdir()
        (staging / "planted.py").write_text("")

    monkeypatch.setattr(
        provisioning, "run_limited", lambda *_a, **_k: types.SimpleNamespace(returncode=0)
    )
    monkeypatch.setattr(provisioning, "wrap_argv", lambda argv, **_kw: (list(argv), None))
    monkeypatch.setattr(provisioning, "cgroup_scope_argv", list)
    _held(monkeypatch, deps.parent, [], 1, on_refusal=_swap)

    assert "replaced mid-provisioning" in provisioning.provision_app_deps("app", root)
    assert not deps.exists()
