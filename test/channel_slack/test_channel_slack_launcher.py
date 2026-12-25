"""``python -m kirocrew_channel_slack`` runs the bundled Rust build when asked and shipped."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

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

    def test_the_rust_build_starts_without_a_word_a_python_run_left(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The Rust build writes no status.json: an "unreachable" an earlier Python run
        # wrote would otherwise stay on the Bots page row for the whole Rust run.
        state = tmp_path / "state"
        state.mkdir()
        (state / "status.json").write_text('{"state": "unreachable", "at": 1.0}', encoding="utf-8")
        monkeypatch.setattr(launcher, "BUNDLED_BINARY", _binary(tmp_path))
        monkeypatch.setenv("SLACK_RUST_SERVER", "1")
        monkeypatch.setenv("CHANNEL_STATE_DIR", str(state))
        monkeypatch.setattr(launcher, "close_proof_fd", lambda: None)
        ran: list[str] = []

        class Execd(Exception):
            pass

        def execv(path: object, argv: list[str]) -> None:
            ran.append(str(path))
            raise Execd

        # The launcher's own name for os only: the module every other caller uses keeps
        # its real execv.
        monkeypatch.setattr(launcher, "os", SimpleNamespace(**{**vars(os), "execv": execv}))
        with pytest.raises(Execd):
            launcher.main()
        assert ran == [str(tmp_path / "kirocrew-channel-slack")]
        assert not (state / "status.json").exists()
        # With no file left the hand-over still runs.
        with pytest.raises(Execd):
            launcher.main()
        assert ran == [str(tmp_path / "kirocrew-channel-slack")] * 2
        # A server that still holds the folder keeps its own word: no delete, no hand-over.
        (state / "status.json").write_text('{"state": "unreachable", "at": 2.0}', encoding="utf-8")
        held = launcher.hold_state_dir(state)
        try:
            with pytest.raises(SystemExit):
                launcher.main()
        finally:
            held.close()
        assert ran == [str(tmp_path / "kirocrew-channel-slack")] * 2
        assert (
            json.loads((state / "status.json").read_text(encoding="utf-8"))["state"]
            == "unreachable"
        )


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
