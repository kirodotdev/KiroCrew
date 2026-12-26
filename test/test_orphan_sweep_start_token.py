from __future__ import annotations

import signal
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew.session_pid as sp

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sweep: killpg and SIGKILL")

_PYTEST_CMDLINE = b"/usr/bin/python3\x00-m\x00pytest\x00test/\x00-x\x00-q"


def _gatewayd_cmdline(sock: Path) -> bytes:
    return b"\x00".join(
        [b"/usr/bin/python3", b"-m", b"kiro_crew.mcp_gateway.gatewayd", b"--socket", bytes(sock)]
    )


def _tokens(reads: dict[int, list[str | None]]) -> Callable[[int], str | None]:
    def read(pid: int) -> str | None:
        answers = reads[pid]
        return answers.pop(0) if len(answers) > 1 else answers[0]

    return read


def _sweep_work_orphan(
    root: int,
    tokens: dict[int, list[str | None]],
    edges: dict[int, tuple[int | None, str | None]],
    descendants: list[int],
    during_edge_reads: Callable[[], None] = lambda: None,
) -> tuple[int, list[int]]:
    signalled: list[int] = []

    def edge(pid: int) -> tuple[int | None, str | None]:
        during_edge_reads()
        return edges[pid]

    with (
        patch("os.getpgrp", return_value=1000),
        patch("os.getpid", return_value=1),
        patch("kiro_crew.session_pid.sys") as mock_sys,
        patch.object(Path, "read_bytes", return_value=_PYTEST_CMDLINE),
        patch("kiro_crew.session_pid._linux_pid_age", return_value=700.0),
        patch("kiro_crew.session_pid._env_has_kirocrew_marker", return_value=True),
        patch("kiro_crew.session_pid._work_orphan_session_leader_alive", return_value=False),
        patch("kiro_crew.acp.client._get_child_pids", return_value=descendants),
        patch("kiro_crew.session_pid._pid_start_token", side_effect=_tokens(tokens)),
        patch("kiro_crew.session_pid._pid_parent_and_token", side_effect=edge),
        patch(
            "kiro_crew.session_pid.platform_compat.kill_pid",
            side_effect=lambda p, _sig: signalled.append(p),
        ),
    ):
        mock_sys.platform = "linux"
        killed = sp.kill_orphan_mcps([root])
    return killed, signalled


class TestWorkOrphanArm:
    def test_a_stable_tree_is_killed_leaf_first(self) -> None:
        killed, signalled = _sweep_work_orphan(
            910,
            {910: ["r"], 911: ["a"], 912: ["b"]},
            {911: (910, "a"), 912: (911, "b")},
            [911, 912],
        )
        assert (killed, signalled) == (3, [912, 911, 910])

    def test_a_root_whose_token_changed_licenses_no_kill(self) -> None:
        killed, signalled = _sweep_work_orphan(
            910,
            {910: ["r", "recycled"], 911: ["a"]},
            {911: (910, "a")},
            [911],
        )
        assert (killed, signalled) == (0, [])

    def test_a_root_recycled_while_its_tree_is_read_licenses_no_kill(self) -> None:
        tokens: dict[int, list[str | None]] = {910: ["r"], 911: ["a"], 912: ["b"]}
        edge_reads: list[None] = []

        def recycle_on_the_last_edge_read() -> None:
            edge_reads.append(None)
            if len(edge_reads) == 2:
                tokens[910] = ["recycled"]

        killed, signalled = _sweep_work_orphan(
            910,
            tokens,
            {911: (910, "a"), 912: (910, "b")},
            [911, 912],
            during_edge_reads=recycle_on_the_last_edge_read,
        )
        assert len(edge_reads) == 2
        assert (killed, signalled) == (0, [])

    def test_a_root_whose_token_cannot_be_read_gets_no_signal(self) -> None:
        killed, signalled = _sweep_work_orphan(
            910, {910: [None], 911: ["a"]}, {911: (910, "a")}, [911]
        )
        assert (killed, signalled) == (0, [])

    def test_a_descendant_recycled_since_its_edge_was_read_is_spared(self) -> None:
        killed, signalled = _sweep_work_orphan(
            910,
            {910: ["r"], 911: ["recycled"], 912: ["b"]},
            {911: (910, "a"), 912: (910, "b")},
            [911, 912],
        )
        assert (killed, signalled) == (2, [912, 910])

    def test_a_descendant_whose_token_cannot_be_read_is_spared_with_its_children(self) -> None:
        killed, signalled = _sweep_work_orphan(
            910,
            {910: ["r"], 911: ["a"], 912: ["b"], 913: ["c"]},
            {911: (910, None), 912: (911, "b"), 913: (910, "c")},
            [911, 912, 913],
        )
        assert (killed, signalled) == (2, [913, 910])

    def test_a_descendant_off_the_tree_is_spared_with_its_children(self) -> None:
        killed, signalled = _sweep_work_orphan(
            910,
            {910: ["r"], 911: ["a"], 912: ["b"], 913: ["c"]},
            {911: (1, "a"), 912: (911, "b"), 913: (910, "c")},
            [911, 912, 913],
        )
        assert (killed, signalled) == (2, [913, 910])

    def test_the_root_is_rechecked_before_its_own_kill(self) -> None:
        killed, signalled = _sweep_work_orphan(
            910,
            {910: ["r", "r", "recycled"], 911: ["a"]},
            {911: (910, "a")},
            [911],
        )
        assert (killed, signalled) == (1, [911])


class TestGatewaydArm:
    @pytest.fixture
    def recorded(self) -> Iterator[list[tuple[str, int, int]]]:
        sent: list[tuple[str, int, int]] = []
        with (
            patch(
                "kiro_crew.session_pid.platform_compat.kill_pid",
                side_effect=lambda p, sig: sent.append(("kill_pid", p, sig)),
            ),
            patch(
                "kiro_crew.session_pid.os.killpg",
                side_effect=lambda g, sig: sent.append(("killpg", g, sig)),
            ),
        ):
            yield sent

    def test_the_sweep_sends_no_term_to_a_recycled_gatewayd(
        self, tmp_path: Path, recorded: list[tuple[str, int, int]]
    ) -> None:
        cmdline = _gatewayd_cmdline(tmp_path / "vanished.sock")
        with (
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(Path, "read_bytes", return_value=cmdline),
            patch("kiro_crew.session_pid.os.getpgrp", return_value=1234),
            patch("kiro_crew.session_pid.os.getpid", return_value=1),
            patch("kiro_crew.session_pid._linux_pid_age", return_value=300.0),
            patch(
                "kiro_crew.session_pid._pid_start_token",
                side_effect=_tokens({903: ["r", "recycled"]}),
            ),
        ):
            mock_sys.platform = "linux"
            assert sp.kill_orphan_mcps([903]) == 0
        assert recorded == []

    def test_no_signal_when_the_sweep_could_not_read_the_root_token(
        self, tmp_path: Path, recorded: list[tuple[str, int, int]]
    ) -> None:
        cmdline = _gatewayd_cmdline(tmp_path / "vanished.sock")
        with (
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(Path, "read_bytes", return_value=cmdline),
            patch("kiro_crew.session_pid.os.getpgrp", return_value=1234),
            patch("kiro_crew.session_pid.os.getpid", return_value=1),
            patch("kiro_crew.session_pid._linux_pid_age", return_value=300.0),
            patch("kiro_crew.session_pid._pid_start_token", return_value=None),
        ):
            mock_sys.platform = "linux"
            assert sp.kill_orphan_mcps([901]) == 0
        assert recorded == []

    def test_no_sigkill_when_the_token_changes_during_the_grace(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        cmdline = _gatewayd_cmdline(tmp_path / "vanished.sock")
        monkeypatch.setattr(sp, "_GATEWAYD_TERM_GRACE_SECONDS", 0)
        with (
            patch("kiro_crew.session_pid.platform_compat.pid_exists", return_value=True),
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(Path, "read_bytes", return_value=cmdline),
            patch("kiro_crew.session_pid.os.getpgid", return_value=901),
            patch("kiro_crew.session_pid.os.getpgrp", return_value=1234),
            patch("kiro_crew.session_pid.os.getpid", return_value=1),
            patch("kiro_crew.session_pid._linux_pid_age", return_value=300.0),
            patch(
                "kiro_crew.session_pid._pid_start_token",
                side_effect=_tokens({901: ["r", "r", "recycled"]}),
            ),
        ):
            mock_sys.platform = "linux"
            assert sp.kill_orphan_mcps([901]) == 1
        assert recorded == [("kill_pid", 901, signal.SIGTERM)]

    def test_no_killpg_when_the_token_changes_while_the_group_is_read(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        cmdline = _gatewayd_cmdline(tmp_path / "vanished.sock")
        monkeypatch.setattr(sp, "_GATEWAYD_TERM_GRACE_SECONDS", 0)
        token = {"now": "r"}

        def getpgid(_pid: int) -> int:
            token["now"] = "recycled"
            return 901

        with (
            patch("kiro_crew.session_pid.platform_compat.pid_exists", return_value=True),
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(Path, "read_bytes", return_value=cmdline),
            patch("kiro_crew.session_pid.os.getpgid", side_effect=getpgid),
            patch("kiro_crew.session_pid.os.getpgrp", return_value=1234),
            patch("kiro_crew.session_pid._pid_start_token", side_effect=lambda _p: token["now"]),
        ):
            mock_sys.platform = "linux"
            assert sp._kill_orphan_gatewayd(901, cmdline, "r") == 1
        assert token["now"] == "recycled"
        assert recorded == [("kill_pid", 901, signal.SIGTERM)]

    def test_a_wedged_gatewayd_that_kept_its_token_is_escalated(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        cmdline = _gatewayd_cmdline(tmp_path / "vanished.sock")
        monkeypatch.setattr(sp, "_GATEWAYD_TERM_GRACE_SECONDS", 0)
        with (
            patch("kiro_crew.session_pid.platform_compat.pid_exists", return_value=True),
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch.object(Path, "read_bytes", return_value=cmdline),
            patch("kiro_crew.session_pid.os.getpgid", return_value=901),
            patch("kiro_crew.session_pid.os.getpgrp", return_value=1234),
            patch("kiro_crew.session_pid._pid_start_token", return_value="r"),
        ):
            mock_sys.platform = "linux"
            assert sp._kill_orphan_gatewayd(901, cmdline, "r") == 1
        assert recorded == [
            ("kill_pid", 901, signal.SIGTERM),
            ("killpg", 901, signal.SIGKILL),
        ]
