"""Coverage for ``kiro_crew.slack.gateway``'s boot-time kiro-cli version probe.

``_warn_if_kiro_cli_outdated``, every arm: the skip where no role runs kiro-cli,
an unspawnable binary, probe timeout (kill + bounded reap), cancellation,
transport error, the outdated-version warning and the unparseable-output
silence. Split from ``test_slack_gateway_more_coverage.py``, whose orchestrator
helper it shares. Everything is driven through mocked collaborators (the process
spawner and the process-tree killer), so no subprocess or signal runs.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_slack_gateway_more_coverage import _make_orchestrator

from kiro_crew import crewmate_harness
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.ids import UNALLOCATABLE_PID


def _probe_proc(communicate: Any, *, returncode: int = 0) -> MagicMock:
    proc = MagicMock()
    proc.pid = UNALLOCATABLE_PID
    proc.returncode = returncode
    proc.communicate = communicate
    proc.kill = MagicMock()
    return proc


#: The predicate the boot probe asks; patched where it is defined (a local import).
_OUTSIDE_INSTALLATION = "kiro_crew.crewmate_harness.kiro_cli_outside_installation"
_real_outside_installation = crewmate_harness.kiro_cli_outside_installation


class TestWarnIfKiroCliOutdated:
    """The boot-time kiro-cli version probe never raises and never hangs."""

    @pytest.fixture(autouse=True)
    def _resolvable_kiro_cli(self):
        """Every arm spawns: kiro-cli resolves and a role runs it (where none does,
        the probe is skipped: the two tests below ask the real predicate)."""
        with (
            patch("kiro_crew.kiro_cli.resolve_kiro_cli", return_value="/opt/pinned/bin/kiro-cli"),
            patch(_OUTSIDE_INSTALLATION, return_value=False) as outside,
        ):
            self._outside = outside
            yield

    @pytest.mark.asyncio
    async def test_unresolvable_binary_never_spawns(self, capsys):
        """An unresolvable kiro-cli is not spawned by bare name.

        This probe runs unattended at gateway boot, so falling back to a bare
        argv0 would let a `PATH`-planted shim execute here — the `--version`
        argument is no protection. Nothing to warn about, so nothing runs.
        """
        orch = _make_orchestrator()
        with patch("kiro_crew.kiro_cli.resolve_kiro_cli", return_value=None):
            with patch("asyncio.create_subprocess_exec") as spawn:
                await orch._warn_if_kiro_cli_outdated()
        spawn.assert_not_called()
        assert "outdated" not in capsys.readouterr().out

    @pytest.mark.asyncio
    @pytest.mark.parametrize("saved_bundle", [False, True], ids=["bundle-off", "bundle-on"])
    async def test_kas_skips_the_probe(self, capsys, saved_bundle):
        """KAS selected: the engine is Crew's own whatever a saved ``agent.kas_bundle``
        says, so the resolved kiro-cli is neither pinned nor spawned
        (``agent_sdk.kas_bundle.kas_bundle_route``, read through ``KiroCrewConfig.load``)."""
        orch = _make_orchestrator()
        base = KiroCrewConfig()
        cfg = replace(base, agent=replace(base.agent, acp_backend="kas", kas_bundle=saved_bundle))
        self._outside.side_effect = _real_outside_installation
        with (
            patch.object(KiroCrewConfig, "load", classmethod(lambda cls: cfg)),
            patch.object(gw, "_pinned_kiro_cli", AsyncMock()) as pinned,
            patch("asyncio.create_subprocess_exec") as spawn,
        ):
            await orch._warn_if_kiro_cli_outdated()
        pinned.assert_not_awaited()
        spawn.assert_not_called()
        assert "outdated" not in capsys.readouterr().out

    @pytest.mark.asyncio
    async def test_a_claude_main_beside_kas_crewmates_skips_the_probe(self, capsys):
        """No role runs kiro-cli (a Claude main, KAS crewmates): the leftover
        kiro-cli is neither pinned nor spawned, whatever the main harness is
        (``crewmate_harness.kiro_cli_outside_installation``)."""
        orch = _make_orchestrator()
        base = KiroCrewConfig()
        cfg = replace(
            base, agent=replace(base.agent, acp_backend="claude", member_acp_backend="kas")
        )
        self._outside.side_effect = _real_outside_installation
        with (
            patch.object(KiroCrewConfig, "load", classmethod(lambda cls: cfg)),
            patch.object(gw, "_pinned_kiro_cli", AsyncMock()) as pinned,
            patch("asyncio.create_subprocess_exec") as spawn,
        ):
            await orch._warn_if_kiro_cli_outdated()
        pinned.assert_not_awaited()
        spawn.assert_not_called()
        assert "outdated" not in capsys.readouterr().out

    @pytest.mark.asyncio
    async def test_probe_execs_resolved_absolute_path(self):
        """The resolved absolute path is argv0, and `PATH` is out of the lookup."""

        async def _communicate() -> tuple[bytes, bytes]:
            return (b"kiro-cli 9.9.9", b"")

        proc = _probe_proc(_communicate)
        orch = _make_orchestrator()
        with patch(
            "kiro_crew.kiro_cli.resolve_kiro_cli", return_value="/opt/pinned/bin/kiro-cli"
        ) as mock_resolve:
            with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)) as spawn:
                await orch._warn_if_kiro_cli_outdated()
        assert spawn.await_args.args[0] == "/opt/pinned/bin/kiro-cli"
        mock_resolve.assert_called_once_with(include_inherited_path=False)

    @pytest.mark.asyncio
    async def test_path_only_install_is_refused_but_reported(self, caplog):
        """A PATH-only install is refused for the spawn AND named in the log.

        Refusing is the point of the pin, but silence about it would leave a
        host that never auto-updates and never warns it is outdated with nothing
        in `gateway.log` to say why. The line has to name the override, which is
        the operator's way out.
        """
        orch = _make_orchestrator()

        def _resolve(**kwargs: Any) -> str | None:
            # Pinned lookup misses; the unpinned one (PATH included) hits.
            return None if kwargs.get("include_inherited_path") is False else "/w/venv/bin/kiro-cli"

        with caplog.at_level("WARNING"):
            with patch("kiro_crew.kiro_cli.resolve_kiro_cli", side_effect=_resolve):
                with patch("asyncio.create_subprocess_exec") as spawn:
                    await orch._warn_if_kiro_cli_outdated()
        spawn.assert_not_called()
        assert "KIROCREW_KIRO_BIN" in caplog.text

    @pytest.mark.asyncio
    async def test_absent_backend_is_refused_quietly(self, caplog):
        """No kiro-cli anywhere is not a problem to report — the backend is optional."""
        orch = _make_orchestrator()
        with caplog.at_level("WARNING"):
            with patch("kiro_crew.kiro_cli.resolve_kiro_cli", return_value=None):
                with patch("asyncio.create_subprocess_exec") as spawn:
                    await orch._warn_if_kiro_cli_outdated()
        spawn.assert_not_called()
        assert "KIROCREW_KIRO_BIN" not in caplog.text

    @pytest.mark.asyncio
    async def test_slow_home_directory_cannot_stall_boot(self, caplog):
        """A wedged path lookup is bounded, and the refusal keeps boot moving.

        `_init_services` awaits this probe BEFORE `_init_dashboard` binds its
        socket, so an unbounded lookup on an unresponsive network-mounted home
        would mean the dashboard never comes up at all.
        """
        orch = _make_orchestrator()
        release = threading.Event()

        def _hang(**kwargs: Any) -> str:
            # Held until the asserts are done, so it outlives the budget pinned below.
            # The loop's teardown joins this worker thread, so it must not outlive the test.
            release.wait(30)
            return "/opt/pinned/bin/kiro-cli"

        try:
            with caplog.at_level("WARNING"):
                with patch.object(gw, "_KIRO_CLI_RESOLVE_TIMEOUT_SECS", 0.01):
                    with patch("kiro_crew.kiro_cli.resolve_kiro_cli", side_effect=_hang):
                        with patch("asyncio.create_subprocess_exec") as spawn:
                            await orch._warn_if_kiro_cli_outdated()
            spawn.assert_not_called()
            assert "exceeded" in caplog.text
        finally:
            release.set()

    @pytest.mark.asyncio
    async def test_unspawnable_binary_is_silent(self, capsys):
        orch = _make_orchestrator()
        with patch("asyncio.create_subprocess_exec", side_effect=FileNotFoundError("kiro-cli")):
            await orch._warn_if_kiro_cli_outdated()
        assert "outdated" not in capsys.readouterr().out

    @pytest.mark.asyncio
    async def test_probe_timeout_kills_and_reaps(self, caplog):
        calls: list[int] = []

        async def _communicate() -> tuple[bytes, bytes]:
            calls.append(1)
            if len(calls) == 1:
                # Never answers: the 1ms budget below ends the wait.
                await asyncio.Event().wait()
            return (b"kiro-cli 9.9.9", b"")

        proc = _probe_proc(_communicate)
        orch = _make_orchestrator()
        orch._KIRO_CLI_VERSION_TIMEOUT_SECS = 0.001
        with caplog.at_level("WARNING"):
            with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
                with patch.object(
                    gw.platform_compat, "kill_process_tree_async", AsyncMock()
                ) as killer:
                    await orch._warn_if_kiro_cli_outdated()
        killer.assert_awaited_once()
        assert killer.await_args.args[0] == UNALLOCATABLE_PID
        # The reap re-entered communicate() rather than leaving a zombie.
        assert len(calls) == 2
        assert "timed out" in caplog.text

    @pytest.mark.asyncio
    async def test_cancellation_kills_child_and_propagates(self):
        async def _communicate() -> tuple[bytes, bytes]:
            raise asyncio.CancelledError

        proc = _probe_proc(_communicate)
        orch = _make_orchestrator()
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            with patch.object(gw.platform_compat, "kill_process_tree_async", AsyncMock()) as killer:
                with pytest.raises(asyncio.CancelledError):
                    await orch._warn_if_kiro_cli_outdated()
        killer.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_transport_error_falls_back_to_plain_kill(self):
        async def _communicate() -> tuple[bytes, bytes]:
            raise BrokenPipeError("pipe gone")

        proc = _probe_proc(_communicate)
        orch = _make_orchestrator()
        # Tree kill refused (already-dead child) -> plain proc.kill() fallback.
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            with patch.object(
                gw.platform_compat,
                "kill_process_tree_async",
                AsyncMock(side_effect=ProcessLookupError),
            ):
                await orch._warn_if_kiro_cli_outdated()  # must not raise
        proc.kill.assert_called_once()

    @pytest.mark.asyncio
    async def test_outdated_version_warns(self, capsys):
        async def _communicate() -> tuple[bytes, bytes]:
            return (b"kiro-cli 1.25.0\n", b"")

        proc = _probe_proc(_communicate)
        orch = _make_orchestrator()
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            await orch._warn_if_kiro_cli_outdated()
        out = capsys.readouterr().out
        assert "1.25 is outdated" in out

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "output",
        [
            pytest.param(b"kiro-cli 1.26.0\n", id="test_current_version_is_quiet"),
            pytest.param(b"some-other-binary\n", id="test_unparseable_output_is_silent"),
        ],
    )
    async def test_probe_output_without_a_warning(self, capsys, output: bytes):
        async def _communicate() -> tuple[bytes, bytes]:
            return (output, b"")

        orch = _make_orchestrator()
        spawn = AsyncMock(return_value=_probe_proc(_communicate))
        with patch("asyncio.create_subprocess_exec", spawn):
            await orch._warn_if_kiro_cli_outdated()
        spawn.assert_awaited_once()
        assert "outdated" not in capsys.readouterr().out
