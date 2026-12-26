"""``python -m kirocrew_channel_slack`` runs the bundled Rust build when asked and shipped."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from kirocrew_channel_slack import __main__ as launcher


def _binary(tmp_path: Path, mode: int = 0o755) -> Path:
    path = tmp_path / "kirocrew-channel-slack"
    path.write_bytes(b"#!/bin/sh\n")
    path.chmod(mode)
    return path


@pytest.mark.skipif(os.name != "posix", reason="the Rust build ships on POSIX wheels only")
class TestBundledBinary:
    def test_an_executable_bundled_build_is_used_when_asked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(launcher, "BUNDLED_BINARY", _binary(tmp_path))
        monkeypatch.setenv("SLACK_RUST_SERVER", "1")
        assert launcher.bundled_binary() == tmp_path / "kirocrew-channel-slack"

    def test_python_is_the_default_even_with_a_bundled_build(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(launcher, "BUNDLED_BINARY", _binary(tmp_path))
        monkeypatch.delenv("SLACK_RUST_SERVER", raising=False)
        assert launcher.bundled_binary() is None

    def test_no_bundled_build_runs_python(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(launcher, "BUNDLED_BINARY", tmp_path / "absent")
        monkeypatch.setenv("SLACK_RUST_SERVER", "1")
        assert launcher.bundled_binary() is None

    def test_a_build_that_is_not_executable_runs_python(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(launcher, "BUNDLED_BINARY", _binary(tmp_path, 0o644))
        monkeypatch.setenv("SLACK_RUST_SERVER", "1")
        assert launcher.bundled_binary() is None


def test_the_parent_watch_starts_before_the_server_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watched: list[int | None] = []
    monkeypatch.setattr(launcher, "bundled_binary", lambda: None)
    monkeypatch.setattr(launcher, "host_secret", lambda: "secret")
    monkeypatch.setattr(launcher, "exit_with_parent", watched.append)
    monkeypatch.setenv("CHANNEL_HOST_PID", "4242")
    monkeypatch.setitem(sys.modules, "kirocrew_channel_slack.server", None)
    with pytest.raises(ModuleNotFoundError, match=r"kirocrew_channel_slack\.server"):
        launcher.main()
    assert watched == [4242]
