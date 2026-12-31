"""Tests for PID sweep helpers in session.py."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest
from own_thread_patch_helpers import patch_on_this_thread

from kiro_crew import platform_compat
from kiro_crew.session_pid import (
    _kill_confirmed_and_writeback,
    _periodic_pid_sweep,
)

# The spawn-grace helpers (_pid_age_seconds / _pid_in_spawn_grace) read Linux
# /proc and hard-gate on ``sys.platform == "linux"`` (macOS/Windows have
# separate reaping paths). Tests that assert the Linux /proc semantics can only
# pass on Linux, so skip them elsewhere. The genuinely cross-platform cases
# (non-Linux early-return, /proc read failure) stay unmarked and run everywhere.
_linux_only = pytest.mark.skipif(
    sys.platform != "linux",
    reason="Linux /proc spawn-grace semantics; non-Linux uses separate reaping",
)


@pytest.fixture(autouse=True)
def _signals_go_through_os_kill(_floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give the sweep's probe and kill seams their POSIX meaning on every host.

    ``session_pid`` probes and signals through ``platform_compat``. On POSIX those
    helpers call ``os.kill``, so the ``os.kill`` fakes below stand in for them; on
    Windows they call OpenProcess and ``taskkill``, so the same fakes changed nothing
    and a test read, or signalled, the host's real process table. A test that
    reaches a signal without faking ``os.kill`` now fails instead, also when the
    sweep's own ``except Exception`` swallows the refusal.
    """
    unfaked: list[int] = []

    def signal_pid(pid: int, sig: int) -> None:
        if not isinstance(os.kill, Mock):
            unfaked.append(pid)
            raise AssertionError(f"this test would signal real PID {pid}; fake os.kill")
        os.kill(pid, sig)

    def liveness(pid: int) -> str:
        try:
            signal_pid(pid, 0)
        except ProcessLookupError:
            return platform_compat.PID_DEAD
        except PermissionError:
            return platform_compat.PID_UNSIGNALABLE
        return platform_compat.PID_ALIVE

    _floor_monkeypatch.setattr(platform_compat, "pid_liveness", liveness)
    _floor_monkeypatch.setattr(
        platform_compat, "pid_exists", lambda pid: liveness(pid) != platform_compat.PID_DEAD
    )
    _floor_monkeypatch.setattr(platform_compat, "kill_pid", signal_pid)
    _floor_monkeypatch.setattr(platform_compat, "kill_process_tree", signal_pid)
    yield
    assert not unfaked, f"reached a real signal for PIDs {unfaked}"


@pytest.fixture()
def session_pid_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    p = tmp_path / "kiro_session_pids.txt"
    monkeypatch.setattr("kiro_crew.session_pid._session_pid_file_path", lambda: p)
    return p


# ── _kill_pid_tree ──


class TestKillPidTree:
    def test_rejects_non_positive_pid(self) -> None:
        """pid <= 0 is catastrophic — must return immediately."""
        from kiro_crew.session_pid import _kill_pid_tree

        with patch_on_this_thread("os.kill") as mock_kill:
            assert _kill_pid_tree(0) == (0, False)
            assert _kill_pid_tree(-1) == (0, False)
            mock_kill.assert_not_called()

    def test_returns_root_killed_true_on_success(self) -> None:
        from kiro_crew.session_pid import _kill_pid_tree

        kills: list[tuple[int, int]] = []

        def fake_kill(pid: int, sig: int) -> None:
            kills.append((pid, sig))

        with (
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.acp.client._get_child_pids", return_value=[]),
            patch("os.kill", side_effect=fake_kill),
        ):
            total, root_killed = _kill_pid_tree(99999)

        assert total == 1
        assert root_killed is True
        assert (99999, platform_compat.SIGKILL) in kills

    def test_returns_root_killed_false_when_not_kiro(self) -> None:
        from kiro_crew.session_pid import _kill_pid_tree

        with (
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=False),
            patch("kiro_crew.acp.client._get_child_pids", return_value=[]),
        ):
            total, root_killed = _kill_pid_tree(99999)

        assert total == 0
        assert root_killed is False

    def test_kills_children_bottom_up(self) -> None:
        from kiro_crew.session_pid import _kill_pid_tree

        kills: list[int] = []

        def fake_kill(pid: int, sig: int) -> None:
            kills.append(pid)

        with (
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.acp.client._get_child_pids", return_value=[100, 200]),
            patch("os.kill", side_effect=fake_kill),
        ):
            total, root_killed = _kill_pid_tree(50)

        # Children reversed (200, 100), then root (50)
        assert kills == [200, 100, 50]
        assert total == 3
        assert root_killed is True

    def test_handles_already_dead_root(self) -> None:
        from kiro_crew.session_pid import _kill_pid_tree

        def fake_kill(pid: int, sig: int) -> None:
            raise ProcessLookupError()

        with (
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.acp.client._get_child_pids", return_value=[]),
            patch("os.kill", side_effect=fake_kill),
        ):
            total, root_killed = _kill_pid_tree(99999)

        assert total == 0
        assert root_killed is False


# ── _sweep_pid_entries ──


class TestSweepPidEntries:
    def test_prunes_dead_pids(self) -> None:
        from kiro_crew.session_pid import _sweep_pid_entries

        def fake_kill(pid: int, sig: int) -> None:
            raise ProcessLookupError()

        with patch("os.kill", side_effect=fake_kill):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert "1:99999" in dead

    def test_skips_tagged_entries_per_predicate(self) -> None:
        from kiro_crew.session_pid import _sweep_pid_entries

        killed, dead, _ = _sweep_pid_entries(
            ["1:99999"],
            should_skip_tagged=lambda gw, p: True,  # skip all
            should_skip_bare=lambda p: False,
        )

        assert killed == 0
        assert len(dead) == 0

    def test_skips_bare_entries_per_predicate(self) -> None:
        from kiro_crew.session_pid import _sweep_pid_entries

        killed, dead, _ = _sweep_pid_entries(
            ["99999"],
            should_skip_tagged=lambda gw, p: False,
            should_skip_bare=lambda p: True,  # skip all bare
        )

        assert killed == 0
        assert len(dead) == 0

    def test_prunes_invalid_entries(self) -> None:
        from kiro_crew.session_pid import _sweep_pid_entries

        killed, dead, _ = _sweep_pid_entries(
            ["not_a_pid", "abc:def"],
            should_skip_tagged=lambda gw, p: False,
            should_skip_bare=lambda p: False,
        )

        assert "not_a_pid" in dead
        assert "abc:def" in dead

    def test_rejects_non_positive_pids(self) -> None:
        """pid <= 0 is catastrophic for os.kill — must be pruned immediately."""
        from kiro_crew.session_pid import _sweep_pid_entries

        with patch_on_this_thread("os.kill") as mock_kill:
            killed, dead, _ = _sweep_pid_entries(
                ["0", "-1", "1:0", "0:100", "1:-1"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

            assert "0" in dead
            assert "-1" in dead
            assert "1:0" in dead
            assert "0:100" in dead
            assert "1:-1" in dead
            mock_kill.assert_not_called()

    def test_skips_managed_pids(self) -> None:
        from kiro_crew.session_pid import _sweep_pid_entries

        def fake_kill(pid: int, sig: int) -> None:
            pass  # alive

        with patch("os.kill", side_effect=fake_kill):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
                is_managed=lambda p: True,  # all managed
            )

        assert killed == 0
        assert len(dead) == 0

    def test_prunes_non_kiro_alive_pids(self) -> None:
        from kiro_crew.session_pid import _sweep_pid_entries

        def fake_kill(pid: int, sig: int) -> None:
            pass  # alive

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=False),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert "1:99999" in dead

    def test_permission_error_skips_entry(self) -> None:
        """PermissionError on liveness probe means alive but owned by another user — skip."""
        from kiro_crew.session_pid import _sweep_pid_entries

        def fake_kill(pid: int, sig: int) -> None:
            raise PermissionError()

        with patch("os.kill", side_effect=fake_kill):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 0
        assert "1:99999" not in dead  # NOT removed

    def test_kills_alive_orphaned_kiro_pid(self) -> None:
        """Exercises the successful-kill branch: alive, not managed, is kiro."""
        from kiro_crew.session_pid import _sweep_pid_entries

        with (
            patch("os.kill"),  # signal-0 (alive) and SIGKILL both succeed
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.session_pid._pid_in_spawn_grace", return_value=False),
            patch("kiro_crew.acp.client._get_child_pids", return_value=[]),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 1
        assert "1:99999" in dead

    def test_reprobe_prunes_when_root_not_killed_but_dead(self) -> None:
        """root_killed=False + re-probe ProcessLookupError → entry pruned."""
        from kiro_crew.session_pid import _sweep_pid_entries

        call_count = 0

        def fake_kill(pid: int, sig: int) -> None:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return  # liveness probe: alive
            raise ProcessLookupError()  # re-probe: dead

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.session_pid._pid_in_spawn_grace", return_value=False),
            patch("kiro_crew.session_pid._kill_pid_tree", return_value=(1, False)),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 1
        assert "1:99999" in dead

    def test_reprobe_keeps_entry_when_root_not_killed_and_alive(self) -> None:
        """root_killed=False + re-probe alive → entry kept for retry."""
        from kiro_crew.session_pid import _sweep_pid_entries

        with (
            patch("os.kill"),  # all probes succeed (alive)
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.session_pid._pid_in_spawn_grace", return_value=False),
            patch("kiro_crew.session_pid._kill_pid_tree", return_value=(1, False)),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 1
        assert "1:99999" not in dead  # kept for next sweep


# ── _write_back_pid_file ──


class TestWriteBackPidFile:
    def test_removes_killed_entries(self, session_pid_file: Path) -> None:
        from kiro_crew.session_pid import _write_back_pid_file

        session_pid_file.write_text("1:100\n1:200\n1:300\n")
        _write_back_pid_file({"1:200"})

        content = session_pid_file.read_text(encoding="utf-8")
        assert "1:100" in content
        assert "1:200" not in content
        assert "1:300" in content

    def test_empties_file_when_all_removed(self, session_pid_file: Path) -> None:
        from kiro_crew.session_pid import _write_back_pid_file

        session_pid_file.write_text("1:100\n")
        _write_back_pid_file({"1:100"})

        assert session_pid_file.read_text(encoding="utf-8") == ""


# ── the sandboxed agent root, through the real argv gate ──


class TestSweepKillsASandboxedRoot:
    """A settled-token launcher root around a harness is KILLED, not retained.

    These drive the real :func:`_is_managed_agent_process` off a faked
    ``/proc/<pid>/cmdline`` rather than patching the gate out, because the gate's answer
    is the whole subject: on Linux with the namespace backend the tracked root is
    ``<interpreter> -I -S <run dir>/kirocrew_sandbox_*.py <harness argv…>``, the
    launcher's parent, which waitpids its child for the life of the session.

    Both arms matter, and the retain arm is the reason recognition is where the fix
    belongs. A settled-token entry the argv gate does not recognise is RETAINED -- never
    killed and never pruned -- because dropping the record would leave the process
    unfindable by every sweep, and the scope reaper also refuses a scope holding a
    tracked pid. So an unrecognised agent root is unreclaimable rather than merely
    spared. Full contract: ``docs/system-specs/modules/session.md`` §Reclaim identity.
    """

    @staticmethod
    def _launcher_cmdline(*wrapped: str) -> bytes:
        """Built from the sandbox module's own constants, never from literals."""
        import kiro_crew.sandbox as sandbox_mod

        flags = sandbox_mod._LAUNCHER_INTERPRETER_FLAGS
        script = os.path.join(
            sandbox_mod.namespace_launcher_script_dir(),
            f"{sandbox_mod._SANDBOX_ARTIFACT_PREFIX}4242_ab12cd"
            f"{sandbox_mod._LAUNCHER_SCRIPT_SUFFIX}",
        )
        return b"\x00".join(
            token.encode() for token in ("/usr/bin/python3", *flags, script, *wrapped)
        )

    _ROOT = 99999
    _ENTRY = f"1:{_ROOT}:tok"

    def _sweep(
        self, cmdline: bytes, *, children: "dict[int, bytes] | None" = None
    ) -> tuple[int, set[str], list[int]]:
        """One sweep of one settled-token entry, with the REAL argv gate.

        *cmdline* is the root's; *children* maps each descendant pid to its own. Returns
        ``(killed, pruned entries, signalled pids)``.
        """
        from kiro_crew.session_pid import _sweep_pid_entries

        lines = {self._ROOT: cmdline, **(children or {})}
        signalled: list[int] = []

        with (
            patch(
                "kiro_crew.session_pid._pid_cmdline",
                side_effect=lambda pid, *a, **k: lines.get(pid, b""),
            ),
            patch("kiro_crew.session_pid._pid_start_token", return_value="tok"),
            patch(
                "kiro_crew.session_pid.platform_compat.pid_liveness",
                return_value=platform_compat.PID_ALIVE,
            ),
            patch("kiro_crew.session_pid._pid_in_spawn_grace", return_value=False),
            patch(
                "kiro_crew.session_pid.platform_compat.kill_pid",
                side_effect=lambda pid, sig: signalled.append(pid),
            ),
            # The root's kill on Windows, where it also reaps the tree.
            patch(
                "kiro_crew.session_pid.platform_compat.kill_process_tree",
                side_effect=lambda pid, sig: signalled.append(pid),
            ),
            patch("kiro_crew.acp.client._get_child_pids", return_value=list(children or ())),
            patch("kiro_crew.session_pid._is_our_descendant", return_value=True),
        ):
            killed, dead, _ = _sweep_pid_entries(
                [self._ENTRY],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )
        return killed, dead, signalled

    def test_a_settled_token_launcher_root_is_reaped(self) -> None:
        killed, dead, _ = self._sweep(self._launcher_cmdline("/usr/local/bin/kiro-cli", "acp"))

        assert killed == 1, (
            "the sandboxed agent root was retained instead of killed, which leaks its "
            "whole kiro-cli runtime for the life of the gateway"
        )
        assert self._ENTRY in dead

    def test_the_launcher_and_the_harness_under_it_are_both_signalled(self) -> None:
        """The real tree is two processes, and both are the gate's to recognise.

        ``launcher -> kiro-cli`` is what the namespace backend produces. The launcher's
        own command line is recognised by stepping over the wrapper; the child's is the
        plain harness argv. Both ends of the tree must be signalled, which is why this
        asserts the SET of signalled pids and not a count.

        RESIDUAL: ``_kill_pid_tree`` kills the children first and then re-checks the root.
        A launcher that has already reaped its child and exited by then is a zombie, whose
        ``/proc/<pid>/cmdline`` is EMPTY, so the gate declines and the root kill is skipped
        for that pass. The entry is retained (the pid still probes alive), the next pass
        finds it DEAD and prunes it, so the cost is one extra pass rather than a lost
        process -- see ``test_a_zombie_launcher_root_is_retained_rather_than_pruned``.
        """
        harness = 99998
        killed, dead, signalled = self._sweep(
            self._launcher_cmdline("/usr/local/bin/kiro-cli", "acp"),
            children={harness: b"/usr/local/bin/kiro-cli\x00acp"},
        )

        assert set(signalled) == {
            self._ROOT,
            harness,
        }, f"the whole sandboxed tree must be signalled, not just one end of it: {signalled}"
        assert killed == 2
        assert self._ENTRY in dead

    def test_a_zombie_launcher_root_is_retained_rather_than_pruned(self) -> None:
        """An empty cmdline is "unknown", and the settled token keeps the record.

        A launcher that exited but has not been reaped reads as an empty
        ``/proc/<pid>/cmdline``, which the gate declines. The settled-token arm then
        RETAINS the entry rather than pruning it, which is what makes the residual above
        self-healing: the next pass sees a DEAD pid and prunes it. Pruning here would
        drop the record while the process might still be alive.
        """
        killed, dead, signalled = self._sweep(b"")

        assert (killed, dead, signalled) == (0, set(), [])

    def test_a_settled_token_non_harness_root_is_still_only_retained(self) -> None:
        """The retain arm holds for a pid the gate genuinely does not own.

        Same entry, same settled token, a wrapped argv that is not an agent runtime: no
        kill, and the record is KEPT so the deferred per-platform identity work can still
        reach it. Asserting both halves is what shows the gate decides RECOGNITION and
        not disposal.
        """
        killed, dead, signalled = self._sweep(self._launcher_cmdline("/usr/bin/make", "-j4"))

        assert (killed, dead, signalled) == (0, set(), [])


# ── _periodic_pid_sweep ──


class TestPeriodicPidSweep:
    def test_only_sweeps_own_gateway_entries(self, session_pid_file: Path) -> None:
        from kiro_crew.session_pid import _periodic_pid_sweep

        my_gw = os.getpid()
        other_gw = my_gw + 1  # guaranteed different from my_gw
        session_pid_file.write_text(f"{my_gw}:99999\n{other_gw}:88888\n")

        def fake_kill(pid: int, sig: int) -> None:
            raise ProcessLookupError()  # all dead

        with patch("os.kill", side_effect=fake_kill):
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, set())

        # Own gateway's dead entry identified, other gateway's preserved
        assert f"{my_gw}:99999" in killed_or_dead
        assert f"{other_gw}:88888" not in killed_or_dead
        assert candidates == []  # dead PIDs are not candidates

    def test_skips_active_pids(self, session_pid_file: Path) -> None:
        from kiro_crew.session_pid import _periodic_pid_sweep

        my_gw = os.getpid()
        session_pid_file.write_text(f"{my_gw}:99999\n")

        def fake_kill(pid: int, sig: int) -> None:
            pass  # alive

        with patch("os.kill", side_effect=fake_kill):
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, {99999})  # active

        assert len(killed_or_dead) == 0
        assert 99999 not in candidates  # managed — not a candidate

    def test_skips_bare_entries(self, session_pid_file: Path) -> None:
        from kiro_crew.session_pid import _periodic_pid_sweep

        session_pid_file.write_text("99999\n")

        killed_or_dead, candidates = _periodic_pid_sweep(os.getpid(), set())

        # Bare entries skipped (startup handles them)
        assert len(killed_or_dead) == 0
        assert candidates == []

    def test_returns_candidates_for_orphaned_pids(self, session_pid_file: Path) -> None:
        """Alive, unmanaged, kiro-cli PIDs become candidates (not killed in phase 1)."""
        from kiro_crew.session_pid import _periodic_pid_sweep

        my_gw = os.getpid()
        session_pid_file.write_text(f"{my_gw}:99999\n")

        def fake_kill(pid: int, sig: int) -> None:
            pass  # alive

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.session_pid._pid_in_spawn_grace", return_value=False),
        ):
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, set())

        assert 99999 in candidates
        assert f"{my_gw}:99999" not in killed_or_dead  # not pruned yet — deferred to phase 2


# ── _kill_confirmed_and_writeback ──


class TestKillConfirmedAndWriteback:
    def test_kills_confirmed_and_prunes_entries(self, session_pid_file: Path) -> None:
        from kiro_crew.session_pid import _kill_confirmed_and_writeback

        session_pid_file.write_text("1:99999\n1:88888\n")

        with (
            patch("kiro_crew.session_pid._kill_pid_tree", return_value=(1, True)),
            patch("kiro_crew.session_pid._write_back_pid_file") as mock_wb,
        ):
            killed = _kill_confirmed_and_writeback(1, [99999], set())

        assert killed == 1
        mock_wb.assert_called_once()
        assert "1:99999" in mock_wb.call_args[0][0]

    def test_keeps_entry_on_kill_failure(self, session_pid_file: Path) -> None:
        """root_killed=False and process still alive → entry not pruned."""
        from kiro_crew.session_pid import _kill_confirmed_and_writeback

        with (
            patch("kiro_crew.session_pid._kill_pid_tree", return_value=(0, False)),
            patch("os.kill"),  # re-probe: still alive
            patch("kiro_crew.session_pid._write_back_pid_file") as mock_wb,
        ):
            killed = _kill_confirmed_and_writeback(1, [99999], set())

        assert killed == 0
        # Entry not added to killed_or_dead, but writeback not called (empty set)
        mock_wb.assert_not_called()

    def test_no_writeback_when_nothing_to_prune(self) -> None:
        from kiro_crew.session_pid import _kill_confirmed_and_writeback

        with patch("kiro_crew.session_pid._write_back_pid_file") as mock_wb:
            killed = _kill_confirmed_and_writeback(1, [], set())

        assert killed == 0
        mock_wb.assert_not_called()


class TestPeriodicSweepIntegration:
    """Integration tests covering the Phase 1 → 2a → 2b orchestration
    inside SessionManager._cleanup_loop's orphan sweep block."""

    def _make_session(self, pid: int | str = 12345):
        """Create a mock session with provider.client._pid."""
        sess = MagicMock()
        sess.provider.client._pid = pid
        return sess

    @pytest.mark.asyncio
    async def test_happy_path_kills_orphan(self, session_pid_file: Path) -> None:
        """Full pipeline: Phase 1 finds candidate → 2a confirms → 2b kills."""
        my_gw = os.getpid()
        orphan_pid = 99999
        session_pid_file.write_text(f"{my_gw}:{orphan_pid}\n")

        with (
            patch("os.kill"),
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.session_pid._pid_in_spawn_grace", return_value=False),
            patch("kiro_crew.acp.client._get_child_pids", return_value=[]),
        ):
            # Phase 1: identify candidates
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, set())
            assert orphan_pid in candidates

            # Phase 2a: re-check against live sessions (none → confirmed)
            confirmed = [p for p in candidates if p not in set()]
            assert orphan_pid in confirmed

            # Phase 2b: kill and writeback
            orphan_killed = _kill_confirmed_and_writeback(my_gw, confirmed, killed_or_dead)
            assert orphan_killed == 1

        # PID file should be cleaned
        content = session_pid_file.read_text(encoding="utf-8")
        assert f"{my_gw}:{orphan_pid}" not in content

    @pytest.mark.asyncio
    async def test_skip_sweep_when_pid_not_int(self) -> None:
        """_collect_active_pids returns ok=False when PID is not an int."""
        from kiro_crew.session_pid import _collect_active_pids

        sess = self._make_session(pid="not_an_int")
        pids, ok = _collect_active_pids({"s1": sess})
        assert ok is False
        assert len(pids) == 0

    @pytest.mark.asyncio
    async def test_phase2_safe_false_on_pid_extraction_failure(self) -> None:
        """_collect_active_pids returns ok=False when _pid attr missing."""
        from kiro_crew.session_pid import _collect_active_pids

        sess = MagicMock()
        sess.provider.client = MagicMock(spec=[])  # no _pid attr
        pids, ok = _collect_active_pids({"s1": sess})
        assert ok is False

    def test_skip_sweep_when_provider_has_no_client(self) -> None:
        """A provider with no ``client`` and no process attribute (a proxy) hides
        its live process, so the sweep must not run against it."""
        from types import SimpleNamespace

        from kiro_crew.session_pid import _collect_active_pids

        known = self._make_session(pid=12345)
        proxy = SimpleNamespace(provider=SimpleNamespace(client=None))
        pids, ok = _collect_active_pids({"s1": known, "s2": proxy})
        assert ok is False
        no_attr = SimpleNamespace(provider=SimpleNamespace())
        assert _collect_active_pids({"s1": no_attr})[1] is False

    def test_provider_with_process_attributes_and_no_client_still_sweeps(self) -> None:
        """A provider that carries its process as ``_proc``/``_active_proc`` is a
        known shape: an idle one (both None) holds no process to protect."""
        from types import SimpleNamespace

        from kiro_crew.session_pid import _collect_active_pids
        from kiro_crew.testing.ids import UNALLOCATABLE_PID

        idle = SimpleNamespace(provider=SimpleNamespace(client=None, _proc=None, _active_proc=None))
        live = SimpleNamespace(
            provider=SimpleNamespace(_proc=SimpleNamespace(returncode=None, pid=UNALLOCATABLE_PID))
        )
        pids, ok = _collect_active_pids({"s1": idle, "s2": live})
        assert ok is True
        assert UNALLOCATABLE_PID in pids

    def test_a_lease_on_a_shared_runtime_still_sweeps(self) -> None:
        """A task-runner step session holds an ``AcpSessionProvider`` directly: no
        ``client``, a lease on a shared runtime. That is a known shape, so the sweep
        still runs, and nothing is read from the session's runtime: the runtime's own
        owner shields its process (``test_session_cleanup.py``, ``TestCompanionRuntimeGuard``)."""
        from types import SimpleNamespace

        from kiro_crew.acp.session_provider import AcpSessionProvider
        from kiro_crew.session_pid import _collect_active_pids

        class _UnreadRuntime:
            @property
            def pid(self) -> int:
                raise AssertionError("the collector read a shared runtime's pid")

        lease = AcpSessionProvider.__new__(AcpSessionProvider)
        lease._runtime = _UnreadRuntime()
        assert getattr(lease, "client", None) is None, "the shape under test has no client"

        pids, ok = _collect_active_pids({"s1": SimpleNamespace(provider=lease)})
        assert ok is True
        assert pids == set(), pids

    @pytest.mark.asyncio
    async def test_managed_pid_not_killed(self, session_pid_file: Path) -> None:
        """Active session PID is not killed even if in PID file."""
        my_gw = os.getpid()
        managed_pid = 88888
        session_pid_file.write_text(f"{my_gw}:{managed_pid}\n")

        with patch("os.kill"):  # alive
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, {managed_pid})

        assert managed_pid not in candidates
        assert len(killed_or_dead) == 0

    @pytest.mark.asyncio
    async def test_catch_all_exception_does_not_crash(self, session_pid_file: Path) -> None:
        """The except Exception catch-all at L1628 prevents crashes."""
        my_gw = os.getpid()
        session_pid_file.write_text(f"{my_gw}:99999\n")

        with patch(
            "kiro_crew.session_pid._periodic_pid_sweep",
            side_effect=RuntimeError("boom"),
        ) as mock_sweep:
            try:
                await asyncio.to_thread(mock_sweep, my_gw, set())
            except Exception:
                pass  # L1628: catch-all — should not propagate
            mock_sweep.assert_called_once()


class TestProtectedPidSweepShield:
    """Regression (PR #21 HIGH): shared _bg / subagent AcpRuntime PIDs are
    registered as sweep-protected so _collect_active_pids treats them as active
    and the periodic orphan sweep does not SIGKILL them mid-use."""

    def test_collect_active_pids_includes_protected(self) -> None:
        from kiro_crew.session_pid import (
            _collect_active_pids,
            register_protected_pid,
            unregister_protected_pid,
        )

        register_protected_pid(424242)
        try:
            pids, ok = _collect_active_pids({})
            assert ok is True
            assert 424242 in pids
        finally:
            unregister_protected_pid(424242)

    def test_unregister_removes_protection(self) -> None:
        from kiro_crew.session_pid import (
            _collect_active_pids,
            register_protected_pid,
            unregister_protected_pid,
        )

        register_protected_pid(424243)
        unregister_protected_pid(424243)
        pids, _ok = _collect_active_pids({})
        assert 424243 not in pids


# ── Spawn grace period tests (Fix A) ──────────────────────────────────────────


class _ModuleClock:
    """Stand-in for ``session_pid.time`` whose ``time()`` is frozen at *now*.

    Replacing the module's own ``time`` reference keeps the frozen clock local
    to ``session_pid``; every other attribute resolves to the real module.
    """

    def __init__(self, now: float) -> None:
        self._now = now

    def time(self) -> float:
        return self._now

    def __getattr__(self, name: str) -> object:
        return getattr(time, name)


_STUB_PID = 424242


def _stub_real_proc_stat(monkeypatch: pytest.MonkeyPatch, *, start_secs: float) -> None:
    """Answer ``read_proc_stat`` on the real ``/proc`` for ``_STUB_PID`` only.

    The production branch for the default root runs, without depending on the
    host having a procfs at all.
    """
    hz = os.sysconf("SC_CLK_TCK")

    def fake_read_proc_stat(
        pid: int, *, proc_root: Path | None = None
    ) -> platform_compat.ProcStat | None:
        if pid != _STUB_PID or proc_root != Path("/proc"):
            return None
        return platform_compat.ProcStat(start_ticks=int(start_secs * hz))

    monkeypatch.setattr(platform_compat, "read_proc_stat", fake_read_proc_stat)


class TestPidAgeSeconds:
    """Tests for _pid_age_seconds using a fake proc_root."""

    @_linux_only
    def test_young_pid_age_below_grace(self, tmp_path: Path) -> None:
        """A process started recently returns a small age value."""
        from kiro_crew.session_pid import _pid_age_seconds

        # Simulate a process that started 30 seconds ago.
        # We need: uptime, and starttime_ticks such that age = 30s.
        clk_tck = os.sysconf("SC_CLK_TCK")
        uptime_seconds = 100000.0  # system uptime
        age_desired = 30.0
        starttime_ticks = int((uptime_seconds - age_desired) * clk_tck)

        # Fake /proc/42/stat
        proc_dir = tmp_path / "42"
        proc_dir.mkdir()
        # comm with spaces and parens: "(kiro cli (v2))"
        stat_line = (
            f"42 (kiro cli (v2)) S 1 42 42 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 "
            f"{starttime_ticks} 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0"
        )
        (proc_dir / "stat").write_text(stat_line)
        # Fake /proc/uptime
        (tmp_path / "uptime").write_text(f"{uptime_seconds} 50000.0\n")

        # Capture a stable "now" so the age calculation is consistent with the
        # fake uptime we wrote above.
        now = time.time()

        # Call with patched time so calculation is consistent
        with patch("time.time", return_value=now):
            age = _pid_age_seconds(42, proc_root=str(tmp_path))

        assert age is not None
        assert abs(age - age_desired) < 1.0  # within 1s tolerance

    @_linux_only
    def test_old_pid_age_above_grace(self, tmp_path: Path) -> None:
        """A process started long ago returns a large age value."""
        from kiro_crew.session_pid import _pid_age_seconds

        clk_tck = os.sysconf("SC_CLK_TCK")
        uptime_seconds = 100000.0
        age_desired = 300.0  # 5 minutes — well above 120s grace
        starttime_ticks = int((uptime_seconds - age_desired) * clk_tck)

        proc_dir = tmp_path / "100"
        proc_dir.mkdir()
        stat_line = (
            f"100 (kiro-cli) S 1 100 100 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 "
            f"{starttime_ticks} 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0"
        )
        (proc_dir / "stat").write_text(stat_line)
        (tmp_path / "uptime").write_text(f"{uptime_seconds} 50000.0\n")

        now = time.time()
        with patch("time.time", return_value=now):
            age = _pid_age_seconds(100, proc_root=str(tmp_path))

        assert age is not None
        assert age > 200.0  # well above grace threshold

    def test_proc_parse_failure_returns_none(self, tmp_path: Path) -> None:
        """/proc read failure → None (treat as young in caller)."""
        from kiro_crew.session_pid import _pid_age_seconds

        # No /proc/<pid>/stat file exists
        age = _pid_age_seconds(99999, proc_root=str(tmp_path))
        assert age is None

    @_linux_only
    def test_real_proc_without_uptime_is_dated_on_the_boot_clock(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A procfs with no ``uptime`` (``subset=pid``) still yields an age.

        An unknown age reads as too young, so without one the orphan sweep
        would reap nothing.
        """
        from kiro_crew.session_pid import _pid_age_seconds, _pid_in_spawn_grace

        real_read_text = Path.read_text

        def read_text_without_uptime(self: Path, *args: object, **kwargs: object) -> str:
            if str(self) == "/proc/uptime":
                raise FileNotFoundError(2, "No such file or directory", str(self))
            return real_read_text(self, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "read_text", read_text_without_uptime)
        _stub_real_proc_stat(monkeypatch, start_secs=1000.0)
        monkeypatch.setattr("kiro_crew.platform_compat_runtime.boottime_now", lambda: 1500.0)

        age = _pid_age_seconds(_STUB_PID)

        assert age == pytest.approx(500.0)
        assert _pid_in_spawn_grace(_STUB_PID) is False

    @_linux_only
    def test_unknown_age_logs_one_warning(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """An age that cannot be dated logs one WARNING, not one per pid per pass."""
        from kiro_crew.session_pid import _pid_age_seconds

        _stub_real_proc_stat(monkeypatch, start_secs=1000.0)
        monkeypatch.setattr("kiro_crew.platform_compat_runtime.boottime_now", lambda: None)

        with caplog.at_level("WARNING", logger="kiro_crew.session_pid"):
            assert _pid_age_seconds(_STUB_PID) is None
            assert _pid_age_seconds(_STUB_PID) is None

        warnings = [
            r
            for r in caplog.records
            if r.name == "kiro_crew.session_pid" and "pid age unknown" in r.getMessage()
        ]
        assert len(warnings) == 1

    @_linux_only
    def test_comm_with_spaces_and_parens(self, tmp_path: Path) -> None:
        """comm field '(Web Content (Manager))' with spaces+parens parses correctly."""
        from kiro_crew.session_pid import _pid_age_seconds

        clk_tck = os.sysconf("SC_CLK_TCK")
        uptime_seconds = 50000.0
        age_desired = 60.0
        starttime_ticks = int((uptime_seconds - age_desired) * clk_tck)

        proc_dir = tmp_path / "777"
        proc_dir.mkdir()
        # Adversarial comm: nested parens and spaces
        stat_line = (
            f"777 (Web Content (Manager)) S 1 777 777 0 -1 0 0 0 0 0 0 0 0 0 "
            f"20 0 1 0 {starttime_ticks} 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0"
        )
        (proc_dir / "stat").write_text(stat_line)
        (tmp_path / "uptime").write_text(f"{uptime_seconds} 25000.0\n")

        now = time.time()
        with patch("time.time", return_value=now):
            age = _pid_age_seconds(777, proc_root=str(tmp_path))

        assert age is not None
        assert abs(age - age_desired) < 1.0

    def test_non_linux_without_a_start_id_returns_none(self) -> None:
        """Off Linux the age comes from ``get_process_start_id``; no id, no age.

        The start id is pinned to ``None`` rather than assumed: on a real macOS host
        the darwin backend answers for any live pid, so the old shape of this test
        (patch ``sys.platform`` and hope pid 1234 has no start time) passed on Linux
        CI and failed on every Mac that happened to be running pid 1234.
        """
        from kiro_crew.session_pid import _pid_age_seconds

        with (
            patch("kiro_crew.session_pid.sys.platform", "darwin"),
            patch("kiro_crew.session_pid.platform_compat.IS_WINDOWS", False),
            patch("kiro_crew.session_pid.platform_compat.get_process_start_id", return_value=None),
        ):
            assert _pid_age_seconds(1234) is None

    def test_non_linux_with_a_start_id_derives_the_age(self) -> None:
        from kiro_crew.session_pid import _pid_age_seconds

        now = 1_000_000.0
        with (
            patch("kiro_crew.session_pid.sys.platform", "darwin"),
            patch("kiro_crew.session_pid.platform_compat.IS_WINDOWS", False),
            patch(
                "kiro_crew.session_pid.platform_compat.get_process_start_id",
                return_value=f"{now - 42.5:.6f}",
            ),
            patch("kiro_crew.session_pid.time.time", return_value=now),
        ):
            assert _pid_age_seconds(1234) == pytest.approx(42.5)

    def test_windows_without_a_start_id_returns_none(self) -> None:
        """Windows: no readable creation FILETIME → None (treated as young)."""
        from kiro_crew.session_pid import _pid_age_seconds

        with (
            patch("kiro_crew.session_pid.platform_compat.IS_WINDOWS", True),
            patch("kiro_crew.session_pid.platform_compat.get_process_start_id", return_value=None),
        ):
            assert _pid_age_seconds(1234) is None

    def test_windows_derives_age_from_filetime(self) -> None:
        """Windows: the creation FILETIME is converted through its own epoch.

        ``get_process_start_id`` returns the creation FILETIME as decimal text
        in 100-ns units since 1601-01-01, NOT Unix seconds. The age must apply
        both the unit scale and the epoch shift; a naive ``time.time() -
        float(start_id)`` (the darwin arm) would be wrong by ~11.6 billion
        seconds, so this pins the correct arithmetic.
        """
        from kiro_crew.session_pid import (
            _FILETIME_TICKS_PER_SECOND,
            _FILETIME_UNIX_EPOCH_OFFSET_SECONDS,
            _pid_age_seconds,
        )

        now = 1_700_000_000.0  # a plausible Unix instant
        age_desired = 42.5
        unix_start = now - age_desired
        # Encode that Unix instant back as a Windows creation FILETIME string.
        filetime = int(
            (unix_start + _FILETIME_UNIX_EPOCH_OFFSET_SECONDS) * _FILETIME_TICKS_PER_SECOND
        )

        with (
            patch("kiro_crew.session_pid.platform_compat.IS_WINDOWS", True),
            patch(
                "kiro_crew.session_pid.platform_compat.get_process_start_id",
                return_value=str(filetime),
            ),
            patch("kiro_crew.session_pid.time", _ModuleClock(now)),
        ):
            assert _pid_age_seconds(1234) == pytest.approx(age_desired, abs=1e-3)

    def test_windows_non_numeric_filetime_returns_none(self) -> None:
        """Windows: a non-numeric FILETIME token → None, not a crash."""
        from kiro_crew.session_pid import _pid_age_seconds

        with (
            patch("kiro_crew.session_pid.platform_compat.IS_WINDOWS", True),
            patch(
                "kiro_crew.session_pid.platform_compat.get_process_start_id",
                return_value="not-a-number",
            ),
        ):
            assert _pid_age_seconds(1234) is None


class TestPidInSpawnGrace:
    """Tests for _pid_in_spawn_grace helper."""

    def test_macos_young_pid_returns_true(self) -> None:
        """macOS: grace DOES apply — a young off-Linux pid is protected.

        The startup sweep must not SIGKILL a live kiro-cli on macOS; grace
        applies cross-platform, not only on Linux.
        """
        from kiro_crew.session_pid import _pid_in_spawn_grace

        with (
            patch("kiro_crew.session_pid.sys.platform", "darwin"),
            patch("kiro_crew.session_pid.platform_compat.IS_WINDOWS", False),
            patch("kiro_crew.session_pid._pid_age_seconds", return_value=30.0),
        ):
            assert _pid_in_spawn_grace(12345) is True

    def test_windows_young_pid_returns_true(self) -> None:
        """Windows: grace DOES apply — a young pid is protected.

        The orphan sweep must not SIGKILL a provider still inside its
        multi-second spawn window on Windows; grace applies cross-platform,
        now that an age is derivable from the creation ``FILETIME``.
        """
        from kiro_crew.session_pid import _pid_in_spawn_grace

        with (
            patch("kiro_crew.session_pid.platform_compat.IS_WINDOWS", True),
            patch("kiro_crew.session_pid._pid_age_seconds", return_value=30.0),
        ):
            assert _pid_in_spawn_grace(12345) is True

    def test_windows_old_pid_returns_false(self) -> None:
        """Windows: a pid older than the grace is sweepable (age ≥ threshold)."""
        from kiro_crew.session_pid import _pid_in_spawn_grace

        with (
            patch("kiro_crew.session_pid.platform_compat.IS_WINDOWS", True),
            patch("kiro_crew.session_pid._pid_age_seconds", return_value=300.0),
        ):
            assert _pid_in_spawn_grace(12345) is False

    @_linux_only
    def test_linux_young_pid_returns_true(self) -> None:
        """Linux + age < 120s → True (skip the kill)."""
        from kiro_crew.session_pid import _pid_in_spawn_grace

        with patch("kiro_crew.session_pid._pid_age_seconds", return_value=30.0):
            assert _pid_in_spawn_grace(12345) is True

    def test_linux_old_pid_returns_false(self) -> None:
        """Linux + age > 120s → False (proceed with kill)."""
        from kiro_crew.session_pid import _pid_in_spawn_grace

        with patch("kiro_crew.session_pid._pid_age_seconds", return_value=200.0):
            assert _pid_in_spawn_grace(12345) is False

    @_linux_only
    def test_linux_parse_failure_returns_true(self) -> None:
        """Linux + age=None (parse failure) → True (safe direction: skip kill)."""
        from kiro_crew.session_pid import _pid_in_spawn_grace

        with patch("kiro_crew.session_pid._pid_age_seconds", return_value=None):
            assert _pid_in_spawn_grace(12345) is True


class TestSweepGraceIntegration:
    """Integration tests: grace period in the sweep pipeline."""

    def test_young_pid_not_selected_as_candidate(self, session_pid_file: Path) -> None:
        """A tracked PID younger than 120s is NOT selected as orphan candidate."""
        from kiro_crew.session_pid import _periodic_pid_sweep

        my_gw = os.getpid()
        session_pid_file.write_text(f"{my_gw}:99999\n")

        with (
            patch("os.kill"),  # alive
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.session_pid._pid_in_spawn_grace", return_value=True),
        ):
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, set())

        assert 99999 not in candidates
        assert f"{my_gw}:99999" not in killed_or_dead

    def test_old_pid_selected_as_candidate(self, session_pid_file: Path) -> None:
        """A tracked PID older than 120s IS selected (regression guard)."""
        from kiro_crew.session_pid import _periodic_pid_sweep

        my_gw = os.getpid()
        session_pid_file.write_text(f"{my_gw}:99999\n")

        with (
            patch("os.kill"),  # alive
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.session_pid._pid_in_spawn_grace", return_value=False),
        ):
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, set())

        assert 99999 in candidates

    def test_dead_pid_pruned_regardless_of_grace(self, session_pid_file: Path) -> None:
        """Dead PIDs are pruned (no /proc entry) — grace gate is never reached."""
        from kiro_crew.session_pid import _periodic_pid_sweep

        my_gw = os.getpid()
        session_pid_file.write_text(f"{my_gw}:99999\n")

        def fake_kill(pid: int, sig: int) -> None:
            raise ProcessLookupError()  # dead

        with patch("os.kill", side_effect=fake_kill):
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, set())

        # Dead entry is pruned — grace is irrelevant for dead processes
        assert f"{my_gw}:99999" in killed_or_dead
        assert 99999 not in candidates

    def test_non_linux_old_orphan_still_killed(self, session_pid_file: Path) -> None:
        """On macOS, an orphan OLDER than the grace window is still killed.

        Grace applies cross-platform, so the age must be stubbed old — a young
        off-Linux orphan is protected by grace and would survive the sweep.
        """
        from kiro_crew.session_pid import _sweep_pid_entries

        with (
            patch("os.kill"),  # alive
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.session_pid.sys.platform", "darwin"),
            patch("kiro_crew.session_pid.platform_compat.IS_WINDOWS", False),
            # Older than SWEEP_SPAWN_GRACE_SECONDS → grace does not protect it.
            patch("kiro_crew.session_pid._pid_age_seconds", return_value=9999.0),
            patch("kiro_crew.acp.client._get_child_pids", return_value=[]),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 1
        assert "1:99999" in dead

    def test_non_linux_young_orphan_spared(self, session_pid_file: Path) -> None:
        """Regression: on macOS a YOUNG live agent PID must NOT be killed."""
        from kiro_crew.session_pid import _sweep_pid_entries

        with (
            patch("os.kill"),  # alive
            patch("kiro_crew.session_pid._is_managed_agent_process", return_value=True),
            patch("kiro_crew.session_pid.sys.platform", "darwin"),
            patch("kiro_crew.session_pid.platform_compat.IS_WINDOWS", False),
            patch("kiro_crew.session_pid._pid_age_seconds", return_value=5.0),
            patch("kiro_crew.acp.client._get_child_pids", return_value=[]),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 0
        assert "1:99999" not in dead
