from __future__ import annotations

import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from own_thread_patch_helpers import patch_on_this_thread

import kiro_crew.session_pid as sp
from kiro_crew import _process_group_supervisor, session_pid_orphan_kill
from kiro_crew.platform_compat import SIGKILL, ProcStat

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sweep: killpg and SIGKILL")

_PYTEST_CMDLINE = b"/usr/bin/python3\x00-m\x00pytest\x00test/\x00-x\x00-q"


def _path_reading(cmdline: bytes) -> type[Path]:
    class _ProcPath(type(Path())):
        def read_bytes(self) -> bytes:
            return cmdline

    return _ProcPath


def _gatewayd_cmdline(sock: Path) -> bytes:
    return b"\x00".join(
        [b"/usr/bin/python3", b"-m", b"kiro_crew.mcp_gateway.gatewayd", b"--socket", bytes(sock)]
    )


def _tokens(reads: dict[int, list[str | None]]) -> Callable[[int], str | None]:
    def read(pid: int) -> str | None:
        answers = reads[pid]
        return answers.pop(0) if len(answers) > 1 else answers[0]

    return read


def _pinned(
    record: Callable[[int, int], None],
    refused: frozenset[int] = frozenset(),
    no_pidfd: frozenset[int] = frozenset(),
) -> Callable[[int, str, int], bool | None]:
    def signal_pid_pinned(pid: int, token: str, sig: int) -> bool | None:
        if pid in no_pidfd:
            return False
        if pid in refused or sp._pid_start_token(pid) != token:
            return None
        record(pid, sig)
        return True

    return signal_pid_pinned


def _sweep_work_orphan(
    root: int,
    tokens: dict[int, list[str | None]],
    edges: dict[int, tuple[int | None, str | None]],
    descendants: list[int],
    during_edge_reads: Callable[[], None] = lambda: None,
    refused: frozenset[int] = frozenset(),
    no_pidfd: frozenset[int] = frozenset(),
) -> tuple[int, list[int]]:
    pinned: list[tuple[int, int]] = []
    unpinned: list[int] = []

    def edge(pid: int) -> tuple[int | None, str | None]:
        during_edge_reads()
        return edges[pid]

    with (
        patch_on_this_thread("os.getpgrp", return_value=1000),
        patch_on_this_thread("os.getpid", return_value=1),
        patch("kiro_crew.session_pid.sys") as mock_sys,
        patch("kiro_crew.session_pid.Path", _path_reading(_PYTEST_CMDLINE)),
        patch("kiro_crew.session_pid._linux_pid_age", return_value=700.0),
        patch("kiro_crew.session_pid._env_has_kirocrew_marker", return_value=True),
        patch("kiro_crew.session_pid._work_orphan_session_leader_alive", return_value=False),
        patch_on_this_thread("kiro_crew.acp.client._get_child_pids", return_value=descendants),
        patch("kiro_crew.session_pid._pid_start_token", side_effect=_tokens(tokens)),
        patch("kiro_crew.session_pid._pid_parent_and_token", side_effect=edge),
        patch_on_this_thread(
            "kiro_crew.platform_compat.signal_pid_pinned",
            side_effect=_pinned(lambda p, sig: pinned.append((p, sig)), refused, no_pidfd),
        ),
        patch_on_this_thread(
            "kiro_crew.platform_compat.kill_pid",
            side_effect=lambda p, _sig: unpinned.append(p),
        ),
    ):
        mock_sys.platform = "linux"
        killed = sp.kill_orphan_mcps([root])
    assert unpinned == []
    assert {sig for _pid, sig in pinned} <= {SIGKILL}
    return killed, [pid for pid, _sig in pinned]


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

    def test_a_child_of_a_parent_recycled_after_it_was_accepted_is_spared(self) -> None:
        tokens: dict[int, list[str | None]] = {910: ["r"], 911: ["a"], 912: ["b"]}
        edge_reads: list[None] = []

        def recycle_the_parent_before_the_child_edge_read() -> None:
            edge_reads.append(None)
            if len(edge_reads) == 2:
                tokens[911] = ["recycled"]

        killed, signalled = _sweep_work_orphan(
            910,
            tokens,
            {911: (910, "a"), 912: (911, "b")},
            [911, 912],
            during_edge_reads=recycle_the_parent_before_the_child_edge_read,
        )
        assert len(edge_reads) == 2
        assert (killed, signalled) == (1, [910])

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
            {910: ["r", "r", "r", "recycled"], 911: ["a"]},
            {911: (910, "a")},
            [911],
        )
        assert (killed, signalled) == (1, [911])

    def test_a_member_the_pinned_signal_does_not_reach_is_not_counted(self) -> None:
        killed, signalled = _sweep_work_orphan(
            910,
            {910: ["r"], 911: ["a"], 912: ["b"]},
            {911: (910, "a"), 912: (911, "b")},
            [911, 912],
            refused=frozenset({911}),
        )
        assert (killed, signalled) == (2, [912, 910])

    def test_a_member_the_pidfd_cannot_reach_is_logged_and_not_counted(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level("WARNING", logger="kiro_crew.session_pid"):
            killed, signalled = _sweep_work_orphan(
                910,
                {910: ["r"], 911: ["a"], 912: ["b"]},
                {911: (910, "a"), 912: (910, "b")},
                [911, 912],
                no_pidfd=frozenset({911}),
            )
        assert (killed, signalled) == (2, [912, 910])
        assert "pid=911 could not be signalled through a pidfd" in caplog.text


def _group(members: list[int]) -> Callable[[int], list[tuple[int, str | None]]]:
    def read(_pgid: int) -> list[tuple[int, str | None]]:
        return [(member, sp._pid_start_token(member)) for member in members]

    return read


class TestGatewaydArm:
    @pytest.fixture
    def recorded(self) -> Iterator[list[tuple[str, int, int]]]:
        sent: list[tuple[str, int, int]] = []
        with (
            patch_on_this_thread(
                "kiro_crew.platform_compat.signal_pid_pinned",
                side_effect=_pinned(lambda p, sig: sent.append(("pinned", p, sig))),
            ),
            patch_on_this_thread(
                "kiro_crew.platform_compat.kill_pid",
                side_effect=lambda p, sig: sent.append(("kill_pid", p, sig)),
            ),
            patch_on_this_thread(
                "os.killpg",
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
            patch("kiro_crew.session_pid.Path", _path_reading(cmdline)),
            patch_on_this_thread("os.getpgrp", return_value=1234),
            patch_on_this_thread("os.getpid", return_value=1),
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
            patch("kiro_crew.session_pid.Path", _path_reading(cmdline)),
            patch_on_this_thread("os.getpgrp", return_value=1234),
            patch_on_this_thread("os.getpid", return_value=1),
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
            patch_on_this_thread("kiro_crew.platform_compat.pid_exists", return_value=True),
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch("kiro_crew.session_pid.Path", _path_reading(cmdline)),
            patch_on_this_thread("os.getpgid", return_value=901),
            patch_on_this_thread("os.getpgrp", return_value=1234),
            patch_on_this_thread("os.getpid", return_value=1),
            patch("kiro_crew.session_pid._linux_pid_age", return_value=300.0),
            patch(
                "kiro_crew.session_pid._pid_start_token",
                side_effect=_tokens({901: ["r", "r", "recycled"]}),
            ),
            patch("kiro_crew.session_pid._gatewayd_group_targets", side_effect=_group([901])),
        ):
            mock_sys.platform = "linux"
            assert sp.kill_orphan_mcps([901]) == 1
        assert recorded == [("pinned", 901, signal.SIGTERM)]

    def test_no_group_sigkill_when_the_token_changes_while_the_group_is_read(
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
            patch_on_this_thread("kiro_crew.platform_compat.pid_exists", return_value=True),
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch("kiro_crew.session_pid.Path", _path_reading(cmdline)),
            patch_on_this_thread("os.getpgid", side_effect=getpgid),
            patch_on_this_thread("os.getpgrp", return_value=1234),
            patch("kiro_crew.session_pid._pid_start_token", side_effect=lambda _p: token["now"]),
            patch("kiro_crew.session_pid._gatewayd_group_targets", side_effect=_group([901])),
        ):
            mock_sys.platform = "linux"
            assert sp._kill_orphan_gatewayd(901, cmdline, "r") == 1
        assert token["now"] == "recycled"
        assert recorded == [("pinned", 901, signal.SIGTERM)]

    def test_a_wedged_gatewayd_that_kept_its_token_is_escalated(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        cmdline = _gatewayd_cmdline(tmp_path / "vanished.sock")
        monkeypatch.setattr(sp, "_GATEWAYD_TERM_GRACE_SECONDS", 0)
        with (
            patch_on_this_thread("kiro_crew.platform_compat.pid_exists", return_value=True),
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch("kiro_crew.session_pid.Path", _path_reading(cmdline)),
            patch_on_this_thread("os.getpgid", return_value=901),
            patch_on_this_thread("os.getpgrp", return_value=1234),
            patch("kiro_crew.session_pid._pid_start_token", return_value="r"),
            patch("kiro_crew.session_pid._gatewayd_group_targets", side_effect=_group([901])),
        ):
            mock_sys.platform = "linux"
            assert sp._kill_orphan_gatewayd(901, cmdline, "r") == 1
        assert recorded == [
            ("pinned", 901, signal.SIGTERM),
            ("pinned", 901, SIGKILL),
        ]

    def _escalate(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        tokens: dict[int, str],
        group: Callable[[int], list[tuple[int, str | None]]],
        root_token: str = "r",
        leader_stat: Callable[[int], ProcStat | None] = lambda _pid: None,
        getpgid: Callable[[int], int] = lambda _pid: 901,
    ) -> int:
        cmdline = _gatewayd_cmdline(tmp_path / "vanished.sock")
        monkeypatch.setattr(sp, "_GATEWAYD_TERM_GRACE_SECONDS", 0)
        with (
            patch_on_this_thread("kiro_crew.platform_compat.pid_exists", return_value=True),
            patch_on_this_thread(
                "kiro_crew.platform_compat.read_proc_stat", side_effect=leader_stat
            ),
            patch("kiro_crew.session_pid.sys") as mock_sys,
            patch("kiro_crew.session_pid.Path", _path_reading(cmdline)),
            patch_on_this_thread("os.getpgid", side_effect=getpgid),
            patch_on_this_thread("os.getpgrp", return_value=1234),
            patch("kiro_crew.session_pid._pid_start_token", side_effect=tokens.get),
            patch("kiro_crew.session_pid._gatewayd_group_targets", side_effect=group),
        ):
            mock_sys.platform = "linux"
            return session_pid_orphan_kill._kill_orphan_gatewayd(901, cmdline, root_token)

    def test_a_group_escalation_signals_each_pinned_member_and_never_the_group(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        tokens = {901: "r", 905: "m5", 906: "m6"}
        assert self._escalate(tmp_path, monkeypatch, tokens, _group([901, 905, 906])) == 1
        assert recorded == [
            ("pinned", 901, signal.SIGTERM),
            ("pinned", 901, SIGKILL),
            ("pinned", 905, SIGKILL),
            ("pinned", 906, SIGKILL),
        ]

    def test_a_member_recycled_after_the_group_read_gets_no_signal(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        tokens = {901: "r", 905: "recycled", 906: "m6"}
        read_with_the_group = [(901, "r"), (905, "m5"), (906, "m6")]
        assert self._escalate(tmp_path, monkeypatch, tokens, lambda _pgid: read_with_the_group) == 1
        assert recorded == [
            ("pinned", 901, signal.SIGTERM),
            ("pinned", 901, SIGKILL),
            ("pinned", 906, SIGKILL),
        ]

    def test_a_leader_recycled_after_the_group_read_licenses_no_sigkill(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        tokens = {901: "r", 905: "m5"}

        def group(_pgid: int) -> list[tuple[int, str | None]]:
            tokens[901] = "recycled"
            return [(901, "r"), (905, "m5")]

        assert self._escalate(tmp_path, monkeypatch, tokens, group) == 1
        assert recorded == [("pinned", 901, signal.SIGTERM)]

    def test_a_leader_that_left_its_group_during_the_read_licenses_no_sigkill(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        groups = iter([901, 700])
        tokens = {901: "r", 905: "m5"}
        killed = self._escalate(
            tmp_path,
            monkeypatch,
            tokens,
            _group([901, 905]),
            getpgid=lambda _pid: next(groups),
        )
        assert killed == 1
        assert recorded == [("pinned", 901, signal.SIGTERM)]

    def test_a_group_read_without_the_leader_sends_no_sigkill(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        tokens = {901: "r", 905: "m5"}
        assert self._escalate(tmp_path, monkeypatch, tokens, lambda _pgid: [(905, "m5")]) == 1
        assert recorded == [("pinned", 901, signal.SIGTERM)]

    @pytest.mark.parametrize(
        ("leader", "expected", "method"),
        [
            (
                ProcStat(state="Z", pgrp=901, start_ticks=50),
                [("pinned", 905, SIGKILL)],
                "sigterm+sigkill",
            ),
            (ProcStat(state="Z", pgrp=901, start_ticks=51), [], "sigterm"),
            (ProcStat(state="S", pgrp=901, start_ticks=50), [], "sigterm"),
            (ProcStat(state="Z", pgrp=700, start_ticks=50), [], "sigterm"),
            (None, [], "sigterm"),
        ],
    )
    def test_a_zombie_leader_that_kept_its_token_still_takes_its_group(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
        leader: ProcStat | None,
        expected: list[tuple[str, int, int]],
        method: str,
    ) -> None:
        methods: list[str] = []
        with patch(
            "kiro_crew.session_pid._sel_orphan_kill",
            side_effect=lambda _p, _g, _c, m: methods.append(m),
        ):
            killed = self._escalate(
                tmp_path,
                monkeypatch,
                {901: "50", 905: "m5"},
                lambda _pgid: [(905, "m5")],
                root_token="50",
                leader_stat=lambda pid: leader if pid == 901 else None,
            )
        assert killed == 1
        assert recorded == [("pinned", 901, signal.SIGTERM), *expected]
        assert methods == [method]

    def test_the_zombie_leader_is_read_after_its_group(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        leader = {"stat": ProcStat(state="Z", pgrp=901, start_ticks=50)}

        def group(_pgid: int) -> list[tuple[int, str | None]]:
            leader["stat"] = ProcStat(state="Z", pgrp=901, start_ticks=51)
            return [(905, "m5")]

        killed = self._escalate(
            tmp_path,
            monkeypatch,
            {901: "50", 905: "m5"},
            group,
            root_token="50",
            leader_stat=lambda pid: leader["stat"] if pid == 901 else None,
        )
        assert killed == 1
        assert recorded == [("pinned", 901, signal.SIGTERM)]

    @pytest.mark.parametrize(
        ("group_read", "recycled", "refused", "method"),
        [
            ([(901, "r"), (905, "m5")], (), (), "sigterm+sigkill"),
            ([(901, "r"), (905, "m5")], (901,), (), "sigterm"),
            ([(901, "r"), (905, "m5")], (905,), (), "sigterm+sigkill"),
            ([(901, "r")], (901,), (), "sigterm"),
            ([(901, "r")], (), (901,), "sigterm"),
        ],
    )
    def test_the_audit_claims_a_sigkill_only_when_one_was_delivered(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        group_read: list[tuple[int, str]],
        recycled: tuple[int, ...],
        refused: tuple[int, ...],
        method: str,
    ) -> None:
        methods: list[str] = []
        sent: list[tuple[int, int]] = []
        tokens = {901: "r", 905: "m5"}

        def group(_pgid: int) -> list[tuple[int, str | None]]:
            tokens.update({pid: "recycled" for pid in recycled})
            return list(group_read)

        def pinned(pid: int, token: str, sig: int) -> bool | None:
            if sig == SIGKILL and pid in refused:
                return False
            if tokens[pid] != token:
                return None
            sent.append((pid, sig))
            return True

        with (
            patch_on_this_thread("kiro_crew.platform_compat.signal_pid_pinned", side_effect=pinned),
            patch(
                "kiro_crew.session_pid._sel_orphan_kill",
                side_effect=lambda _p, _g, _c, m: methods.append(m),
            ),
        ):
            assert self._escalate(tmp_path, monkeypatch, tokens, group) == 1
        assert sent[0] == (901, signal.SIGTERM)
        assert methods == [method]

    def test_a_group_lookup_that_finds_the_daemon_gone_audits_only_the_term(
        self,
        tmp_path: Path,
        recorded: list[tuple[str, int, int]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        methods: list[str] = []

        def gone(_pid: int) -> int:
            raise ProcessLookupError

        with patch(
            "kiro_crew.session_pid._sel_orphan_kill",
            side_effect=lambda _p, _g, _c, m: methods.append(m),
        ):
            killed = self._escalate(
                tmp_path, monkeypatch, {901: "r"}, lambda _pgid: [], getpgid=gone
            )
        assert killed == 1
        assert recorded == [("pinned", 901, signal.SIGTERM)]
        assert methods == ["sigterm"]

    def test_a_term_the_pidfd_refuses_is_logged_and_sends_nothing_else(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        cmdline = _gatewayd_cmdline(tmp_path / "vanished.sock")
        sent: list[tuple[int, int]] = []

        def refuse(pid: int, _token: str, sig: int) -> bool:
            sent.append((pid, sig))
            return False

        with (
            patch_on_this_thread("kiro_crew.platform_compat.signal_pid_pinned", side_effect=refuse),
            patch_on_this_thread("os.killpg", side_effect=AssertionError("killpg")),
            caplog.at_level("WARNING", logger="kiro_crew.session_pid"),
        ):
            assert sp._kill_orphan_gatewayd(901, cmdline, "r") == 0
        assert sent == [(901, signal.SIGTERM)]
        assert "could not be signalled through a pidfd" in caplog.text


class TestGatewaydGroupTargets:
    def test_live_members_of_the_group_come_back_with_their_start_tokens(
        self, tmp_path: Path
    ) -> None:
        table: dict[int, ProcStat | None] = {
            901: ProcStat(state="S", pgrp=901, start_ticks=50),
            905: ProcStat(state="R", pgrp=901, start_ticks=77),
            906: ProcStat(state="Z", pgrp=901, start_ticks=80),
            907: ProcStat(state="S", pgrp=700, start_ticks=90),
            908: None,
            909: ProcStat(state="S", pgrp=901, start_ticks=None),
        }
        for name in [*map(str, table), "self", "stat"]:
            (tmp_path / name).mkdir()
        real_path = Path

        def path(*parts: str) -> Path:
            return tmp_path if parts == ("/proc",) else real_path(*parts)

        with (
            patch("kiro_crew.session_pid.Path", side_effect=path),
            patch_on_this_thread("kiro_crew.platform_compat.read_proc_stat", side_effect=table.get),
        ):
            targets = sp._gatewayd_group_targets(901)
        assert sorted(targets) == [(901, "50"), (905, "77")]


def _can_signal_through_a_pidfd() -> bool:
    if not _process_group_supervisor.can_reap():
        return False
    try:
        fd = _process_group_supervisor._pidfd_open(os.getpid())
    except (AttributeError, OSError):
        return False
    try:
        _process_group_supervisor._pidfd_send_signal(fd, 0)
    except (AttributeError, OSError):
        return False
    finally:
        os.close(fd)
    return True


@pytest.mark.skipif(not _can_signal_through_a_pidfd(), reason="needs Linux pidfds this host allows")
def test_the_sweep_token_the_group_read_and_the_pinned_signal_agree_on_a_live_process() -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
    )
    try:
        token = sp._pid_start_token(child.pid)
        assert token is not None
        assert (child.pid, token) in sp._gatewayd_group_targets(child.pid)
        assert sp.platform_compat.signal_pid_pinned(child.pid, token, 0) is True
    finally:
        try:
            os.killpg(child.pid, SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        child.wait(timeout=30)
