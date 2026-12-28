"""A refusal raised in the pod boot body is recorded, and its note is read no-follow.

``boot``'s guard turns a ``PodError`` from ``_boot_unguarded`` into a recorded
terminal exit, and ``pod ls`` reads that note without following a link. The boot
spawns no agent child: no harness runs kiro-cli (``test_pod_refusals`` pins that a
broken kiro-cli on ``PATH`` does not block the boot).
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest

from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import EXIT_REFUSED_UNRECOVERABLE, PodConfig


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    """A pod plane under ``tmp_path``.

    ``PodConfig.load()`` roots ``pods_dir`` at the DEFAULT data home, which the
    data-home pin does not reach; unpinned, refusal notes would land in the
    operator's real ``~/.kiro/crew/pods``.
    """
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "envs"))
    (tmp_path / "envs").mkdir()
    loaded = PodConfig.load()
    assert loaded.pods_dir == tmp_path / "envs", "the pod plane must be this test's own"
    return loaded


def test_a_boot_body_refusal_becomes_a_recorded_terminal_exit(
    cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verified, not assumed: the boot body runs inside ``boot``'s guard.

    A ``PodError`` raised from ``_boot_unguarded`` must come back as
    ``EXIT_REFUSED_UNRECOVERABLE`` with the reason readable through
    ``refusal_reason`` -- otherwise a refusing boot would restart-loop the unit
    every few seconds with the cause buried in a traceback.
    """

    def _raise(_cfg: PodConfig, _name: str) -> int:
        raise rt.PodError("child could not bootstrap (probe)")

    monkeypatch.setattr(rt, "_boot_unguarded", _raise)
    if rt.IS_WINDOWS:
        rt.win_backend.runs.reserve(cfg, "viability-probe-test")  # The boot claims it first.

    code = rt.boot(cfg, "viability-probe-test")

    assert code == EXIT_REFUSED_UNRECOVERABLE
    assert "child could not bootstrap (probe)" in (
        rt.refusal_reason(cfg, "viability-probe-test") or ""
    )


class TestTheRefusalNoteIsReadNoFollow:
    """``pod ls`` prints the refusal note, so reading it must not follow a link.

    The WRITE side of this path was pinned rounds ago; the READ stayed by-name, so
    the same planted ``<pod>.refused`` symlink still worked -- in the disclosure
    direction instead of the truncation one. A note pointed at any file the gateway
    could read printed that file's contents under the note's own label.
    """

    @staticmethod
    def _cfg_at(pods: Path) -> PodConfig:
        """The REAL config with its pods dir moved, not a stub.

        A duck-typed fake would type-check as ``Any`` and let a signature change
        pass silently, which is the drift these pod tests keep catching elsewhere.
        """
        return dataclasses.replace(PodConfig.load(), pods_dir=pods)

    def test_a_regular_note_still_prints(self, tmp_path: Path) -> None:
        from kiro_crew import pinned_fs

        note = tmp_path / "pod-a.refused"
        pinned_fs.write_file_pinned(note, "child could not bootstrap\n", what="note")

        assert pinned_fs.read_file_pinned(note, what="note").strip() == (
            "child could not bootstrap"
        )

    def test_a_planted_symlink_note_is_refused_and_never_read(self, tmp_path: Path) -> None:
        """Red-first: a by-name ``read_text`` returned the SECRET here."""
        from kiro_crew import pinned_fs

        secret = tmp_path / "host-credential"
        secret.write_text("SECRET-MATERIAL\n")
        note = tmp_path / "pod-b.refused"
        note.symlink_to(secret)

        with pytest.raises(OSError) as excinfo:
            pinned_fs.read_file_pinned(note, what="pod refusal note")

        message = str(excinfo.value)
        assert "not a regular file" in message
        assert "SECRET-MATERIAL" not in message

    def test_a_fifo_note_is_refused_rather_than_blocking(self, tmp_path: Path) -> None:
        """A non-regular note that is not a link either -- refused, not opened.

        Opening a FIFO for reading BLOCKS until a writer appears, so following this
        one would hang ``pod ls`` rather than leak. The same lstat gate catches both,
        which is why the check is "is a regular file" and not "is not a symlink".
        """
        from kiro_crew import pinned_fs

        if not hasattr(os, "mkfifo"):  # pragma: no cover - POSIX-only shape
            pytest.skip("mkfifo is POSIX-only; the lstat gate itself is not")
        note = tmp_path / "pod-c.refused"
        os.mkfifo(note)

        with pytest.raises(OSError, match="not a regular file"):
            pinned_fs.read_file_pinned(note, what="pod refusal note")

    def test_pod_status_reports_a_refusal_without_printing_the_target(self, tmp_path: Path) -> None:
        """End to end through ``refusal_reason``: the SIGNAL survives, the bytes do not.

        The file existing still means "this boot refused" -- the contract
        ``refusal_reason`` documents -- so a planted note degrades to a stated reason,
        not to a clean verdict and not to the target's contents.
        """
        secret = tmp_path / "host-credential"
        secret.write_text("SECRET-MATERIAL\n")
        pods = tmp_path / "pods"
        pods.mkdir(parents=True)
        (pods / "planted.refused").symlink_to(secret)

        reason = rt.refusal_reason(self._cfg_at(pods), "planted") or ""

        assert reason, "a planted note must still report a refusal"
        assert "not a regular file" in reason
        assert "SECRET-MATERIAL" not in reason

    def test_a_missing_note_is_still_a_clean_boot(self, tmp_path: Path) -> None:
        """The no-note case must stay None, not become a false refusal."""
        pods = tmp_path / "pods"
        pods.mkdir(parents=True)

        assert rt.refusal_reason(self._cfg_at(pods), "never-refused") is None
