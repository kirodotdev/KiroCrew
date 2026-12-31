"""The crew home's POSIX ``kirocrew`` becomes a forwarder only where a link cannot run it.

A launcher that finds its environment from the path it was invoked by reads
``<crew home>/kirocrew-bin/kirocrew`` as that path when run through the link, and
fails. A new link is checked off the start path: where the launcher runs directly
but not through the link, the link becomes a ``/bin/sh`` forwarder. Every other
install keeps the link. The readers that ask which launcher the entry runs read a
forwarder only in the sealed ``kirocrew-bin``, judged by where a path resolves.
"""

from __future__ import annotations

import functools
import os
import shlex
import subprocess
import sys
from concurrent.futures import Future
from pathlib import Path

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.env_own_kirocrew as own_mod
import kiro_crew.env_own_kirocrew_posix as posix_mod
from kiro_crew import version_line
from kiro_crew.env_own_kirocrew import OWN_KIROCREW_DIR
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="the POSIX kirocrew-bin entry"),
    # The link check starts real launchers; one worker runs them one at a time.
    pytest.mark.xdist_group(name="own_kirocrew_link_children"),
]

#: The real check, captured before the per-test guard stubs it.
_LINK_CHECK = posix_mod.replace_link_with_forwarder


def _executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _launcher(root: Path, *, needs_env: bool) -> Path:
    """A launcher printing this install's version line, or echoing its arguments.

    With *needs_env* it exits 3 unless ``../runtime-env`` sits beside the
    directory ``$0`` names, as a launcher that finds its environment from the
    path it was invoked by does.
    """
    check = '[ -d "$(dirname "$0")/../runtime-env" ] || exit 3\n' if needs_env else ""
    if needs_env:
        (root / "runtime-env").mkdir(parents=True, exist_ok=True)
    return _executable(
        root / "bin" / "kirocrew",
        f'#!/bin/sh\n{check}if [ "$1" = --version ]; then echo {shlex.quote(version_line())}; '
        'else echo "$@"; fi\n',
    )


class _Jobs:
    """A stand-in ``subprocess_executor()`` that runs each job at once and counts it."""

    def __init__(self) -> None:
        self.count = 0

    def submit(self, fn, *args, **kwargs) -> Future:
        self.count += 1
        future: Future = Future()
        future.set_result(functools.partial(fn, *args, **kwargs)())
        return future


@pytest.fixture
def crew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """A crew home whose refresh runs the link check inline."""
    crew_home = tmp_path / "crew"
    crew_home.mkdir()
    monkeypatch.setattr(own_mod, "peek_data_home", lambda: crew_home)
    monkeypatch.setattr(posix_mod, "peek_data_home", lambda: crew_home)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: crew_home)
    monkeypatch.setattr(posix_mod, "replace_link_with_forwarder", _LINK_CHECK)
    # Launchers under tmp_path belong to "the running install".
    monkeypatch.setattr(sys, "exec_prefix", str(tmp_path))
    jobs = _Jobs()
    monkeypatch.setattr("kiro_crew.executors.subprocess_executor", lambda: jobs)
    return {"entry": crew_home / OWN_KIROCREW_DIR / "kirocrew", "jobs": jobs, "tmp": tmp_path}


def _runs(monkeypatch: pytest.MonkeyPatch, launcher: Path) -> None:
    monkeypatch.setattr(agent_mod, "_resolve_kirocrew_bin", lambda: str(launcher))


class TestTheLinkCheck:
    def test_a_launcher_that_needs_its_own_path_gets_a_forwarder_that_runs_it(
        self, crew, monkeypatch
    ) -> None:
        launcher = _launcher(crew["tmp"] / "env install's $HOME", needs_env=True)
        _runs(monkeypatch, launcher)
        agent_mod.refresh_own_kirocrew_link()

        run = subprocess.run(
            [str(crew["entry"]), "a b", "$HOME"],
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=default_timeout(),
        )

        assert (run.returncode, run.stdout) == (0, "a b $HOME\n")

    def test_a_launcher_that_runs_through_the_link_keeps_the_link(self, crew, monkeypatch) -> None:
        launcher = _launcher(crew["tmp"] / "install", needs_env=False)
        _runs(monkeypatch, launcher)
        agent_mod.refresh_own_kirocrew_link()

        assert os.readlink(crew["entry"]) == str(launcher)

    def test_a_check_that_fails_keeps_the_link(self, crew, monkeypatch) -> None:
        def _timed_out(_launcher):
            raise subprocess.TimeoutExpired("kirocrew", 60)

        monkeypatch.setattr(posix_mod, "_prints_this_version", _timed_out)
        launcher = _launcher(crew["tmp"] / "install", needs_env=True)
        _runs(monkeypatch, launcher)
        agent_mod.refresh_own_kirocrew_link()

        assert os.readlink(crew["entry"]) == str(launcher)

    def test_a_later_start_keeps_the_forwarder_and_checks_nothing(self, crew, monkeypatch) -> None:
        _runs(monkeypatch, _launcher(crew["tmp"] / "install", needs_env=True))
        agent_mod.refresh_own_kirocrew_link()

        assert agent_mod.refresh_own_kirocrew_link() is None
        assert crew["jobs"].count == 1

    def test_a_link_no_check_has_judged_is_checked_on_the_next_start(
        self, crew, monkeypatch
    ) -> None:
        """An earlier version's link, or one whose check was cut off, at the same launcher."""
        launcher = _launcher(crew["tmp"] / "install", needs_env=True)
        _runs(monkeypatch, launcher)
        crew["entry"].parent.mkdir(mode=0o700)
        crew["entry"].symlink_to(launcher)

        agent_mod.refresh_own_kirocrew_link()

        assert posix_mod.own_entry_target(str(crew["entry"])) == str(launcher)

    def test_a_judged_link_is_not_checked_again(self, crew, monkeypatch) -> None:
        _runs(monkeypatch, _launcher(crew["tmp"] / "install", needs_env=False))
        agent_mod.refresh_own_kirocrew_link()

        assert agent_mod.refresh_own_kirocrew_link() is None
        assert crew["jobs"].count == 1

    def test_a_check_cut_off_by_a_timeout_runs_again_on_the_next_start(
        self, crew, monkeypatch
    ) -> None:
        def _timed_out(_launcher):
            raise subprocess.TimeoutExpired("kirocrew", 60)

        monkeypatch.setattr(posix_mod, "_prints_this_version", _timed_out)
        _runs(monkeypatch, _launcher(crew["tmp"] / "install", needs_env=True))
        agent_mod.refresh_own_kirocrew_link()
        agent_mod.refresh_own_kirocrew_link()

        assert crew["jobs"].count == 2

    def test_a_launcher_outside_the_running_install_is_never_run_to_check_it(
        self, crew, monkeypatch
    ) -> None:
        launcher = _launcher(crew["tmp"] / "install", needs_env=True)
        _runs(monkeypatch, launcher)
        monkeypatch.setattr(sys, "exec_prefix", str(crew["tmp"] / "another-install"))
        ran: list[Path] = []
        monkeypatch.setattr(posix_mod, "_prints_this_version", ran.append)

        agent_mod.refresh_own_kirocrew_link()

        assert (os.readlink(crew["entry"]), ran) == (str(launcher), [])

    def test_a_link_outside_the_install_to_its_launcher_is_never_run(
        self, crew, monkeypatch
    ) -> None:
        """Whoever can write that link could repoint it between the check and the run."""
        launcher = _launcher(crew["tmp"] / "install", needs_env=True)
        shared = crew["tmp"] / "shared" / "kirocrew"
        shared.parent.mkdir()
        shared.symlink_to(launcher)
        monkeypatch.setattr(sys, "exec_prefix", str(crew["tmp"] / "install"))
        _runs(monkeypatch, shared)
        ran: list[Path] = []
        monkeypatch.setattr(posix_mod, "_prints_this_version", ran.append)

        agent_mod.refresh_own_kirocrew_link()

        assert (os.readlink(crew["entry"]), ran) == (str(shared), [])

    def test_the_check_never_runs_the_shared_entry(self, crew, monkeypatch) -> None:
        """Another gateway may repoint the entry at a launcher it chose not to run."""
        real_probe = posix_mod._prints_this_version
        ran: list[Path] = []

        def _probe(path: Path) -> bool:
            ran.append(path)
            return real_probe(path)

        monkeypatch.setattr(posix_mod, "_prints_this_version", _probe)
        _runs(monkeypatch, _launcher(crew["tmp"] / "install", needs_env=True))
        agent_mod.refresh_own_kirocrew_link()

        assert (len(ran), crew["entry"] in ran) == (2, False)

    def test_the_check_leaves_only_the_entry_and_its_marker(self, crew, monkeypatch) -> None:
        _runs(monkeypatch, _launcher(crew["tmp"] / "install", needs_env=False))
        agent_mod.refresh_own_kirocrew_link()

        assert sorted(os.listdir(crew["entry"].parent)) == ["kirocrew", "kirocrew.checked"]

    def test_a_launcher_that_fails_directly_is_checked_again_on_the_next_start(
        self, crew, monkeypatch
    ) -> None:
        broken = _executable(crew["tmp"] / "install" / "bin" / "kirocrew", "#!/bin/sh\nexit 1\n")
        _runs(monkeypatch, broken)
        agent_mod.refresh_own_kirocrew_link()
        agent_mod.refresh_own_kirocrew_link()

        assert crew["jobs"].count == 2

    def test_a_link_an_older_gateway_restored_gets_the_forwarder_back(
        self, crew, monkeypatch
    ) -> None:
        launcher = _launcher(crew["tmp"] / "install", needs_env=True)
        _runs(monkeypatch, launcher)
        agent_mod.refresh_own_kirocrew_link()
        crew["entry"].unlink()
        crew["entry"].symlink_to(launcher)

        agent_mod.refresh_own_kirocrew_link()

        assert posix_mod.own_entry_target(str(crew["entry"])) == str(launcher)

    def test_a_launcher_reinstalled_at_the_same_path_is_checked_again(
        self, crew, monkeypatch
    ) -> None:
        launcher = _launcher(crew["tmp"] / "install", needs_env=False)
        _runs(monkeypatch, launcher)
        agent_mod.refresh_own_kirocrew_link()
        launcher.unlink()
        _launcher(crew["tmp"] / "install", needs_env=False)

        agent_mod.refresh_own_kirocrew_link()

        assert crew["jobs"].count == 2

    def test_a_link_another_gateway_repoints_during_the_check_is_left_to_it(
        self, crew, monkeypatch
    ) -> None:
        launcher = _launcher(crew["tmp"] / "install", needs_env=True)
        newer = _launcher(crew["tmp"] / "install-newer", needs_env=False)
        real_probe = posix_mod._prints_this_version

        def _probe(path: Path) -> bool:
            if path != launcher:
                crew["entry"].unlink()
                crew["entry"].symlink_to(newer)  # a newer gateway's start
                return False
            return real_probe(path)

        monkeypatch.setattr(posix_mod, "_prints_this_version", _probe)
        _runs(monkeypatch, launcher)
        agent_mod.refresh_own_kirocrew_link()

        assert os.readlink(crew["entry"]) == str(newer)

    def test_a_forwarder_that_lost_its_execute_bit_is_rewritten(self, crew, monkeypatch) -> None:
        _runs(monkeypatch, _launcher(crew["tmp"] / "install", needs_env=True))
        agent_mod.refresh_own_kirocrew_link()
        crew["entry"].chmod(0o644)

        agent_mod.refresh_own_kirocrew_link()

        assert os.access(crew["entry"], os.X_OK)

    def test_a_fifo_at_the_entry_is_replaced_without_waiting_for_a_writer(
        self, crew, monkeypatch
    ) -> None:
        launcher = _launcher(crew["tmp"] / "install", needs_env=False)
        _runs(monkeypatch, launcher)
        crew["entry"].parent.mkdir(mode=0o700)
        os.mkfifo(crew["entry"])

        agent_mod.refresh_own_kirocrew_link()

        assert os.readlink(crew["entry"]) == str(launcher)


class TestReadingTheEntryBack:
    """``own_entry_target``: only the sealed entry is read, wherever a path resolves."""

    def test_another_name_for_the_entry_reads_as_its_launcher(self, crew) -> None:
        crew["entry"].parent.mkdir(mode=0o700)
        _executable(crew["entry"], "").write_bytes(
            posix_mod.posix_forwarder("/opt/kc/bin/kirocrew")
        )
        alias = crew["tmp"] / "elsewhere" / "kc"
        alias.parent.mkdir()
        alias.symlink_to(crew["entry"])

        assert posix_mod.own_entry_target(str(alias)) == "/opt/kc/bin/kirocrew"

    def test_a_forwarder_outside_kirocrew_bin_is_not_read(self, crew) -> None:
        planted = _executable(crew["tmp"] / "writable" / "kirocrew", "")
        planted.write_bytes(posix_mod.posix_forwarder("/usr/bin/true"))
        link = crew["tmp"] / "on-path" / "kirocrew"
        link.parent.mkdir()
        link.symlink_to(planted)

        assert posix_mod.own_entry_target(str(link)) is None

    def test_a_long_target_reads_back_whole(self, crew) -> None:
        target = "/" + "/".join(["it's"] * 1500)
        assert len(posix_mod.posix_forwarder(target)) > 4096
        crew["entry"].parent.mkdir(mode=0o700)
        _executable(crew["entry"], "").write_bytes(posix_mod.posix_forwarder(target))

        assert posix_mod.own_entry_target(str(crew["entry"])) == target

    def test_a_directory_at_the_entry_reads_as_nothing_and_closes_what_it_opened(
        self, crew, monkeypatch
    ) -> None:
        crew["entry"].mkdir(parents=True)
        opened: list[int] = []
        closed: list[int] = []
        real_open, real_close = os.open, os.close

        def _open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if os.fspath(path) == str(crew["entry"]):
                opened.append(fd)
            return fd

        def _close(fd):
            closed.append(fd)
            real_close(fd)

        monkeypatch.setattr(posix_mod.os, "open", _open)
        monkeypatch.setattr(posix_mod.os, "close", _close)

        answer = posix_mod.own_entry_target(str(crew["entry"]))

        assert (answer, bool(opened), set(opened) <= set(closed)) == (None, True, True)

    @pytest.mark.parametrize(
        "body",
        [
            b"#!/bin/sh\nexit 0\n",
            b'#!/bin/sh\nexec /a /b "$@"\n',
            b'#!/bin/sh\nexec kirocrew "$@"\n',
        ],
        ids=["a-launcher", "two-words", "relative"],
    )
    def test_any_other_body_reads_as_nothing(self, crew, body: bytes) -> None:
        crew["entry"].parent.mkdir(mode=0o700)
        _executable(crew["entry"], "").write_bytes(body)

        assert posix_mod.own_entry_target(str(crew["entry"])) is None


class TestThePathStepOfTheResolver:
    """With the running package pruned, ``_resolve_kirocrew_bin`` reads the entry on PATH."""

    @pytest.fixture
    def pruned(self, crew, monkeypatch) -> dict:
        gone = crew["tmp"] / "pruned"
        monkeypatch.setattr(sys, "exec_prefix", str(gone))
        monkeypatch.setattr("kiro_crew.__file__", str(gone / "lib" / "kiro_crew" / "__init__.py"))
        monkeypatch.setattr(agent_mod, "_KIROCREW_BIN", None)
        return crew

    def test_the_link_entry_resolves_to_its_launcher(self, pruned, monkeypatch) -> None:
        launcher = _launcher(pruned["tmp"] / "install", needs_env=False)
        pruned["entry"].parent.mkdir(mode=0o700)
        pruned["entry"].symlink_to(launcher)
        monkeypatch.setenv("PATH", str(pruned["entry"].parent))

        assert agent_mod._resolve_kirocrew_bin() == str(launcher)

    def test_the_link_entry_is_followed_one_hop(self, pruned, monkeypatch) -> None:
        """A launcher that is itself a link to a dispatcher keeps the name it is run by."""
        dispatcher = _launcher(pruned["tmp"] / "dispatch", needs_env=False)
        named = pruned["tmp"] / "tools" / "bin" / "kirocrew"
        named.parent.mkdir(parents=True)
        named.symlink_to(dispatcher)
        pruned["entry"].parent.mkdir(mode=0o700)
        pruned["entry"].symlink_to(named)
        monkeypatch.setenv("PATH", str(pruned["entry"].parent))

        assert agent_mod._resolve_kirocrew_bin() == str(named)

    def test_every_entry_to_a_removed_install_is_passed_over(self, pruned, monkeypatch) -> None:
        later = _launcher(pruned["tmp"] / "later", needs_env=False)
        dirs = []
        for crew_name in ("crew-a", "crew-b"):
            entry = pruned["tmp"] / crew_name / OWN_KIROCREW_DIR / "kirocrew"
            entry.parent.mkdir(parents=True)
            gone = str(pruned["tmp"] / crew_name / "removed" / "bin" / "kirocrew")
            _executable(entry, "").write_bytes(posix_mod.posix_forwarder(gone))
            dirs.append(str(entry.parent))
        monkeypatch.setenv("PATH", os.pathsep.join([*dirs, str(later.parent)]))

        assert agent_mod._resolve_kirocrew_bin() == str(later)


def test_doctor_counts_the_forwarder_entry_as_this_install(crew, monkeypatch, capsys) -> None:
    from kiro_crew.doctor_checks import install as doctor_install

    launcher = _launcher(crew["tmp"] / "install", needs_env=False)
    crew["entry"].parent.mkdir(mode=0o700)
    _executable(crew["entry"], "").write_bytes(posix_mod.posix_forwarder(str(launcher)))
    monkeypatch.setattr(doctor_install.shutil, "which", lambda c, **kw: str(crew["entry"]))
    _runs(monkeypatch, launcher)

    doctor_install._doctor_path_launcher()

    assert f"kirocrew CLI: ✅ {os.path.realpath(launcher)}" in capsys.readouterr().out
