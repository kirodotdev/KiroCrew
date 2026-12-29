"""Tests for :mod:`kiro_crew.diag.procs` -- the read-only process-tree view.

The whole suite runs against a FAKE process table built under ``tmp_path``, so
nothing here reads the real ``/proc``, spawns ``ps``, or touches a live process.
That is also what makes the negative assertions meaningful: a stranger process
and a non-allowlisted environment key exist in the fixture, and the tests assert
they never reach the output.

``kiro_crew.diag`` has no ``__init__.py`` in this branch -- worker A owns that
file -- so the package resolves as a namespace package. The import below is the
test that this works; no conftest shim is needed.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest import mock

import pytest
from redaction_structured_cases import github_classic

from kiro_crew import platform_compat, platform_compat_proctable, session_pid
from kiro_crew.diag import procs

NUL = b"\x00"


def nul_argv(*tokens: bytes) -> bytes:
    """Argv in the NUL-separated shape ``/proc/<pid>/cmdline`` uses."""
    return NUL.join(tokens) + NUL


# One fixed monotonic reading, shared by both scans of a rate test. Every rate is
# a counter delta over the gap between two rosters' stamps, and a test that ages
# a stored roster by hand is asking for a gap of exactly that length. Taking the
# same reading twice is what delivers it.
SCAN_MONOTONIC = 10_000.0


@contextlib.contextmanager
def pinned_clock(reading: float) -> Iterator[None]:
    """Hold the clock one scan stamps its roster with at *reading*.

    ``procs.scan`` reads ``time.monotonic()`` itself, so the later of two scans
    stamps whatever the wall clock says when it runs. Any real time the runner
    spends between the two scans is then added to the gap the rate divides by,
    which shrinks every rate below what the test set up -- on a slow or shared
    runner by far more than a tight tolerance allows. Pinning the reading makes
    the hand-aged window the whole window, so the arithmetic is the same on
    every runner.
    """
    with mock.patch.object(procs.time, "monotonic", return_value=reading):
        yield


# -- the family under test ---------------------------------------------------

OUTSIDER = 900  # a systemd-like parent that is NOT a family member
GATEWAY = 1000
CHAT = 1001
BROWSER = 1002
ORPHAN = 1003
ORPHAN_CHILD = 1004
RUNNER = 1005
STRANGER = 1006

MARKER = {session_pid.KIROCREW_SPAWNED_ENV: session_pid.KIROCREW_SPAWNED_VALUE}

GATEWAY_ARGV = nul_argv(b"/v/bin/python3", b"-m", b"kiro_crew.cli", b"gateway")
CHAT_ARGV = nul_argv(b"/usr/local/bin/kiro-cli-chat", b"--acp")
BROWSER_ARGV = nul_argv(b"/opt/chrome/chrome", b"--headless=new", b"--remote-debugging-port=0")
RENDERER_ARGV = nul_argv(b"/opt/chrome/chrome-headless", b"--type=renderer")
RUNNER_ARGV = nul_argv(b"/v/bin/pytest", b"-q", b"test/test_diag_procs.py")
STRANGER_ARGV = nul_argv(b"/usr/sbin/sshd", b"-D")


class FakeProcTable:
    """A writable stand-in for ``/proc``, one directory per process.

    Only the files :mod:`kiro_crew.diag.procs` reads are created, and each is
    written in the real kernel's shape -- including a ``comm`` containing a space
    and a ``)``, because surviving that is the ``stat`` parser's whole job.
    """

    def __init__(self, root: Path, uptime: float = 100_000.0) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.uptime = uptime
        self.clk_tck = procs._clock_ticks() or 100
        (root / "uptime").write_text(f"{uptime:.2f} 50000.00\n", encoding="utf-8")

    def add(
        self,
        pid: int,
        ppid: int,
        *,
        comm: str = "proc (x)",
        state: str = "S",
        cmdline: bytes = b"",
        env: dict[str, str] | None = None,
        utime: int = 0,
        stime: int = 0,
        thread_states: tuple[str, ...] = ("S",),
        thread_wchans: tuple[str, ...] | None = None,
        rss_kb: int | None = 2048,
        swap_kb: int | None = 0,
        fds: int = 3,
        cwd: str | None = "/work/project",
        runq_ns: int = 0,
        age_secs: float = 60.0,
    ) -> None:
        pdir = self.root / str(pid)
        (pdir / "fd").mkdir(parents=True, exist_ok=True)

        fields = ["0"] * 20
        fields[0] = state
        fields[1] = str(ppid)
        fields[2] = str(pid)
        fields[11] = str(utime)
        fields[12] = str(stime)
        fields[17] = str(len(thread_states))
        fields[19] = str(int((self.uptime - age_secs) * self.clk_tck))
        (pdir / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n", encoding="utf-8")

        status = [f"Name:\t{comm}", f"State:\t{state}", f"PPid:\t{ppid}"]
        status.append(f"Threads:\t{len(thread_states)}")
        if rss_kb is not None:
            status.append(f"VmRSS:\t{rss_kb} kB")
        if swap_kb is not None:
            status.append(f"VmSwap:\t{swap_kb} kB")
        (pdir / "status").write_text("\n".join(status) + "\n", encoding="utf-8")

        (pdir / "cmdline").write_bytes(cmdline)
        if env is not None:
            blob = NUL.join(f"{k}={v}".encode() for k, v in env.items()) + NUL
            (pdir / "environ").write_bytes(blob)
        (pdir / "schedstat").write_text(f"1000 {runq_ns} 7\n", encoding="utf-8")
        if cwd is not None:
            (pdir / "cwd").write_text(cwd, encoding="utf-8")
        for index in range(fds):
            (pdir / "fd" / str(index)).write_text("", encoding="utf-8")

        wchans = thread_wchans if thread_wchans is not None else ("poll_schedule_timeout",)
        for offset, tstate in enumerate(thread_states):
            tdir = pdir / "task" / str(pid + offset)
            tdir.mkdir(parents=True, exist_ok=True)
            tfields = ["0"] * 20
            tfields[0] = tstate
            tfields[1] = str(ppid)
            (tdir / "stat").write_text(
                f"{pid + offset} ({comm}) " + " ".join(tfields) + "\n", encoding="utf-8"
            )
            wchan = wchans[offset] if offset < len(wchans) else wchans[-1]
            (tdir / "wchan").write_text(wchan, encoding="utf-8")

    def scan(
        self,
        prev: procs.Roster | None = None,
        *,
        monotonic: float | None = None,
        **kwargs: object,
    ) -> procs.Roster:
        """Scan this table with every production seam replaced by a stub.

        ``clk_tck`` is passed explicitly because Windows has no
        ``os.sysconf``: without it every cpu and age figure read ``None`` on a
        Windows runner and the delta tests failed there while passing on Linux.

        Pass *monotonic* to pin the reading this scan stamps its roster with;
        a rate test passes the same one to both of its scans. See
        :func:`pinned_clock`.
        """
        params: dict[str, object] = {
            "proc_root": self.root,
            "platform_name": "linux",
            "gateway_pid": GATEWAY,
            "clk_tck": self.clk_tck,
            "subreaper_pids_fn": lambda: {1},
            "tracked_pids_fn": set,
            "tracked_owners_fn": dict,
            "unreachable_orphan_fn": lambda pid, cmdline, tracked: False,
        }
        params.update(kwargs)
        if monotonic is None:
            return procs.scan(prev, **params)  # type: ignore[arg-type]
        with pinned_clock(monotonic):
            return procs.scan(prev, **params)  # type: ignore[arg-type]

    def scan_rated(
        self,
        baseline: "procs.RateBaseline",
        *,
        monotonic: float | None = None,
        **kwargs: object,
    ) -> procs.Roster:
        """Scan through the read path that keeps the previous roster itself.

        The same stubs as :meth:`scan`, so the only difference under test is who
        holds the counters between two reads. *monotonic* pins the reading as it
        does there.
        """
        params: dict[str, object] = {
            "proc_root": self.root,
            "platform_name": "linux",
            "gateway_pid": GATEWAY,
            "clk_tck": self.clk_tck,
            "subreaper_pids_fn": lambda: {1},
            "tracked_pids_fn": set,
            "tracked_owners_fn": dict,
            "unreachable_orphan_fn": lambda pid, cmdline, tracked: False,
        }
        params.update(kwargs)
        if monotonic is None:
            return procs.scan_with_rates(baseline, **params)
        with pinned_clock(monotonic):
            return procs.scan_with_rates(baseline, **params)


@pytest.fixture
def family(tmp_path: Path) -> FakeProcTable:
    """A table holding one member of every family arm, plus one stranger."""
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, comm="python3", cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, comm="kiro-cli-chat", cmdline=CHAT_ARGV, env=dict(MARKER))
    # A descendant that CLEARED its environment: admitted by descent, and the
    # marker read comes back False rather than None.
    table.add(BROWSER, CHAT, comm="chrome", cmdline=BROWSER_ARGV, env={"PATH": "/usr/bin"})
    # Reparented to init: this is the orphan the reaper hunts.
    table.add(ORPHAN, 1, comm="kiro-cli-chat", cmdline=CHAT_ARGV, env=dict(MARKER))
    # No marker of its own and NOT a gateway descendant: only the ppid chain to
    # a marker bearer can admit it.
    table.add(
        ORPHAN_CHILD, ORPHAN, comm="chrome-headless", cmdline=RENDERER_ARGV, env={"PATH": "/bin"}
    )
    # Outside the gateway tree, no marker: admitted by argv alone.
    table.add(RUNNER, OUTSIDER, comm="pytest", cmdline=RUNNER_ARGV, env={"PATH": "/bin"})
    # Not ours by any arm. Must never appear.
    table.add(STRANGER, OUTSIDER, comm="sshd", cmdline=STRANGER_ARGV, env={"PATH": "/bin"})
    return table


# -- family detection --------------------------------------------------------


def test_family_admits_every_arm_and_excludes_a_stranger(family: FakeProcTable) -> None:
    roster = family.scan()
    assert set(roster.nodes) == {GATEWAY, CHAT, BROWSER, ORPHAN, ORPHAN_CHILD, RUNNER}
    assert STRANGER not in roster.nodes
    assert roster.nodes[GATEWAY].family_reason == "descendant"
    assert roster.nodes[BROWSER].family_reason == "descendant"
    assert roster.nodes[ORPHAN].family_reason == "marker"
    assert roster.nodes[RUNNER].family_reason == "cmdline"


def test_reparented_to_init_is_reported_as_an_orphan(family: FakeProcTable) -> None:
    roster = family.scan()
    orphan = roster.nodes[ORPHAN]
    assert orphan.reparented is True
    assert orphan.orphan is True
    assert orphan.ppid == 1
    # The verdict names the reaper's own function, so a reader can check that
    # the view and the reaper are answering from the same rule.
    assert "_accepted_subreaper_pids" in orphan.orphan_rule
    assert roster.nodes[CHAT].reparented is False
    assert roster.nodes[CHAT].orphan is False
    assert roster.nodes[CHAT].orphan_rule == ""
    assert roster.orphan_count() == 1


def test_a_systemd_launched_service_is_reparented_but_not_an_orphan(
    tmp_path: Path,
) -> None:
    """Regression found against the real host, where a first draft read 11 orphans.

    A service ``systemd --user`` started has the user manager as its parent for
    its whole life, so reparenting alone cannot be the verdict. Ownership is the
    second half of it, and an unreadable marker fails closed.
    """
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    # A systemd-launched gateway: parented to init, family by argv, but it is the
    # SPAWNER and so carries no spawn marker of its own.
    table.add(1040, 1, comm="python3", cmdline=GATEWAY_ARGV, env={"PATH": "/bin"})
    # Marker unreadable at all (another uid, or a masked environ) -- also not a
    # verdict, because ownership is unproven.
    table.add(1041, 1, comm="kiro-cli-chat", cmdline=CHAT_ARGV, env=None)
    # Ours by marker AND reparented: this one is genuinely abandoned.
    table.add(1042, 1, comm="kiro-cli-chat", cmdline=CHAT_ARGV, env=dict(MARKER))

    roster = table.scan()
    for pid in (1040, 1041, 1042):
        assert roster.nodes[pid].reparented is True, pid
    assert roster.nodes[1040].orphan is False, "a systemd-launched gateway is not abandoned"
    assert roster.nodes[1041].orphan is False, "an unreadable marker fails closed"
    assert roster.nodes[1041].marker is None
    assert roster.nodes[1042].orphan is True
    assert roster.orphan_count() == 1


def test_ppid_chain_reaches_a_marker_bearer_without_its_own_marker(
    family: FakeProcTable,
) -> None:
    roster = family.scan()
    child = roster.nodes[ORPHAN_CHILD]
    assert child.marker is False, "the fixture cleared the marker from this process"
    assert child.family_reason == "marker-chain"
    assert child.ppid == ORPHAN


def test_orphan_reachability_comes_from_the_injected_reaper_predicate(
    family: FakeProcTable,
) -> None:
    seen: list[int] = []

    def unreachable(pid: int, cmdline: bytes, tracked: set[int]) -> bool:
        seen.append(pid)
        return True

    roster = family.scan(unreachable_orphan_fn=unreachable)
    # Asked only about orphans -- a process whose parent is alive is by
    # definition still reachable by its own session's teardown.
    assert seen == [ORPHAN]
    assert roster.nodes[ORPHAN].orphan_unreachable is True
    assert roster.nodes[CHAT].orphan_unreachable is False


# -- kind classification -----------------------------------------------------


def test_kind_classification(tmp_path: Path) -> None:
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(
        1010,
        GATEWAY,
        cmdline=nul_argv(b"/v/bin/python3", b"-m", b"kiro_crew.mcp_gateway.gatewayd", b"-s", b"/x"),
        env=dict(MARKER),
    )
    table.add(1011, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER))
    table.add(1012, GATEWAY, cmdline=BROWSER_ARGV, env=dict(MARKER))
    table.add(1013, GATEWAY, cmdline=RUNNER_ARGV, env=dict(MARKER))
    table.add(
        1014, GATEWAY, cmdline=nul_argv(b"npx", b"@playwright/mcp", b"--headless"), env=dict(MARKER)
    )
    table.add(1015, GATEWAY, cmdline=nul_argv(b"/bin/sleep", b"600"), env=dict(MARKER))

    roster = table.scan()
    kinds = {pid: node.kind for pid, node in roster.nodes.items()}
    assert kinds[GATEWAY] == "gateway"
    assert kinds[1010] == "gatewayd"
    assert kinds[1011] == "chat"
    assert kinds[1012] == "browser"
    assert kinds[1013] == "test"
    assert kinds[1014] == "mcp-server"
    assert kinds[1015] == "other"
    assert set(kinds.values()) <= set(procs.KINDS)


def test_the_shipped_gateway_entry_form_is_classified_as_the_gateway(
    tmp_path: Path,
) -> None:
    """Regression: the live gateway on this host runs as ``python -m kiro_crew gateway``.

    Its argv names the PACKAGE, so neither ``kiro_crew.cli`` nor
    ``kiro_crew.__main__`` appears in it and the reaper's module markers do not
    match. A first draft classified a real running gateway as ``other``.
    """
    table = FakeProcTable(tmp_path / "proc")
    shipped = nul_argv(
        b"/rt/python3.12/bin/real/python3.12", b"-m", b"kiro_crew", b"gateway", b"--port", b"8476"
    )
    console = nul_argv(b"/home/u/.local/bin/kirocrew", b"gateway", b"--port", b"9000")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(1030, GATEWAY, cmdline=shipped, env=dict(MARKER))
    table.add(1031, GATEWAY, cmdline=console, env=dict(MARKER))

    roster = table.scan()
    assert roster.nodes[1030].kind == "gateway"
    assert roster.nodes[1031].kind == "gateway"


def test_a_managed_mcp_server_is_not_counted_as_the_gateway(tmp_path: Path) -> None:
    """A managed MCP server runs the gateway's own CLI, so its subcommand names it.

    ``_kirocrew_mcp_invocation`` starts each one as ``<python> [-s] -OO ... -P -m
    kiro_crew <sub>``, as ``<python> [-s] -P -m kiro_crew <sub>`` when no launcher
    resolves, or through the ``kirocrew`` console script. The ``-m`` forms read
    ``gateway`` and the console script ``other``, so ``debug_processes`` and the
    memory snapshot filed every server's memory under the gateway.
    """
    from kiro_crew.mcp_discovery_managed import _MANAGED_SERVER_SUBCOMMANDS

    python = b"/v/bin/python3"
    oo = (python, b"-OO", b"-X", b"no_debug_ranges", b"-X", b"pycache_prefix=/c", b"-P")
    launcher = (python, b"-I", b"-S", b"/r/kirocrew_sandbox_7_a.py")  # sandbox launcher
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    expected: dict[int, str] = {}
    pid = 2000
    for name in sorted(_MANAGED_SERVER_SUBCOMMANDS.values()):
        sub = name.encode()
        kind = "cron" if name == "mcp-cron" else "mcp-server"
        for argv in (
            (*oo, b"-m", b"kiro_crew", sub),
            (python, b"-s", b"-P", b"-m", b"kiro_crew", sub),
            (python, b"/v/bin/kirocrew", sub),
            (b"/v/bin/kirocrew", sub),
            (*launcher, python, b"-s", b"-P", b"-m", b"kiro_crew", sub),
            (*launcher, b"/v/bin/kirocrew", sub),
        ):
            table.add(pid, GATEWAY, cmdline=nul_argv(*argv), env=dict(MARKER))
            expected[pid] = kind
            pid += 1
    # The CLI's other subcommands keep the kinds they had.
    for argv, kind in (
        ((python, b"-m", b"kiro_crew", b"gateway", b"--port", b"8476"), "gateway"),
        ((python, b"/v/bin/kirocrew", b"gateway"), "gateway"),
        ((python, b"-m", b"kiro_crew", b"chat", b"--headless"), "gateway"),
        ((python, b"/v/bin/kirocrew", b"cron", b"list"), "cron"),
        ((python, b"/v/bin/kirocrew", b"chat"), "other"),
        # A kiro_crew outside a launch position is not read as one.
        ((python, b"-m", b"pytest", b"-k", b"x", b"/r/kirocrew", b"mcp-core"), "test"),
        ((b"/opt/chrome/chrome", b"/tmp/kirocrew", b"mcp-core"), "browser"),
        ((b"/v/bin/pytest", b"/tmp/python", b"/opt/kirocrew", b"mcp-core"), "test"),
        ((python, b"-c", b"pass", python, b"-m", b"kiro_crew", b"mcp-core"), "gateway"),
    ):
        table.add(pid, GATEWAY, cmdline=nul_argv(*argv), env=dict(MARKER))
        expected[pid] = kind
        pid += 1

    roster = table.scan()

    assert {p: roster.nodes[p].kind for p in expected} == expected
    gateways = {p for p, node in roster.nodes.items() if node.kind == "gateway"}
    assert gateways == {GATEWAY, *(p for p, kind in expected.items() if kind == "gateway")}


def test_a_server_the_sandbox_starts_as_the_gateways_program_is_an_mcp_server(
    tmp_path: Path,
) -> None:
    """After a runtime swap the sandbox launcher's argv0 is ``/proc/<gateway pid>/exe``."""
    launcher = (f"/proc/{GATEWAY}/exe".encode(), b"-I", b"-S", b"/r/kirocrew_sandbox_7_a.py")
    python = b"/v/bin/python3"
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    cases = {
        2100: ((*launcher, python, b"-s", b"-P", b"-m", b"kiro_crew", b"mcp-core"), "mcp-server"),
        2101: ((*launcher, python, b"-m", b"kiro_crew", b"gateway", b"--port", b"8476"), "gateway"),
    }
    for pid, (argv, _kind) in cases.items():
        table.add(pid, GATEWAY, cmdline=nul_argv(*argv), env=dict(MARKER))

    roster = table.scan()

    assert {pid: roster.nodes[pid].kind for pid in cases} == {
        pid: kind for pid, (_argv, kind) in cases.items()
    }


def test_a_server_the_sandbox_starts_under_a_dynamic_loader_is_an_mcp_server(
    tmp_path: Path,
) -> None:
    """Under a dynamic loader the sandbox launcher starts as the gateway's loader, by
    ``/proc/<pid>/exe``, with its options."""
    launcher = (
        f"/proc/{GATEWAY}/exe".encode(),
        b"--library-path",
        b"/farm/lib",
        b"/cache/bin/python3.12",
        b"-I",
        b"-S",
        b"/r/kirocrew_sandbox_7_a.py",
    )
    python = b"/v/bin/python3"
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    cases = {
        2110: ((*launcher, python, b"-s", b"-P", b"-m", b"kiro_crew", b"mcp-core"), "mcp-server"),
        2111: ((*launcher, b"/v/bin/kirocrew", b"mcp-cron"), "cron"),
    }
    for pid, (argv, _kind) in cases.items():
        table.add(pid, GATEWAY, cmdline=nul_argv(*argv), env=dict(MARKER))

    roster = table.scan()

    assert {pid: roster.nodes[pid].kind for pid in cases} == {
        pid: kind for pid, (_argv, kind) in cases.items()
    }


def test_an_owner_label_promotes_a_harness_to_subagent(tmp_path: Path) -> None:
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(1020, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER))
    table.add(1021, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER))

    roster = table.scan(owner_map={1020: "Subagent runtime (chat-7)", 1021: "chat-7"})
    assert roster.nodes[1020].kind == "subagent"
    assert roster.nodes[1021].kind == "chat"
    assert roster.nodes[1021].owner == "chat-7"


def test_owner_falls_back_to_the_registry_and_then_to_the_tracked_root(
    tmp_path: Path,
) -> None:
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER))
    table.add(BROWSER, CHAT, cmdline=BROWSER_ARGV, env=dict(MARKER))

    roster = table.scan(tracked_owners_fn=lambda: {CHAT: GATEWAY})
    # A tracked runtime reports the gateway that tracks it...
    assert roster.nodes[CHAT].owner == f"gateway:{GATEWAY}"
    # ...and its descendant reports the tracked runtime it hangs off. Neither
    # spelling can be mistaken for a session key.
    assert roster.nodes[BROWSER].owner == f"runtime:{CHAT}"


# -- environment allowlist ---------------------------------------------------


def test_env_reports_only_allowlisted_keys_and_never_leaks_the_others(
    tmp_path: Path,
) -> None:
    secret_value = "s3cret-value-that-must-not-appear"
    table = FakeProcTable(tmp_path / "proc")
    table.add(
        GATEWAY,
        OUTSIDER,
        cmdline=GATEWAY_ARGV,
        env={
            session_pid.KIROCREW_SPAWNED_ENV: session_pid.KIROCREW_SPAWNED_VALUE,
            "KIROCREW_HOME": "/home/u/.kiro/crew",
            "TMPDIR": "/tmp",
            "KIROCREW_SCRATCH": "/scratch/run",
            "AWS_SECRET_ACCESS_KEY": secret_value,
            "KIROCREW_GATEWAY_TOKEN": secret_value,
        },
    )
    roster = table.scan()
    node = roster.nodes[GATEWAY]

    assert set(node.env) <= set(procs.ENV_ALLOWLIST)
    assert node.env["KIROCREW_HOME"] == "/home/u/.kiro/crew"
    assert node.env["TMPDIR"] == "/tmp"
    assert "KIROCREW_POD_ROOT" not in node.env, "an unset allowlisted key is omitted, not empty"

    rendered = json.dumps(procs.tree(roster, "flat", include_env=True))
    assert secret_value not in rendered
    assert "AWS_SECRET_ACCESS_KEY" not in rendered
    assert "KIROCREW_GATEWAY_TOKEN" not in rendered
    # Even the marker the family test depends on is not an output field.
    assert session_pid.KIROCREW_SPAWNED_ENV not in rendered


def test_env_is_omitted_entirely_unless_requested(family: FakeProcTable) -> None:
    roster = family.scan()
    default_view = procs.tree(roster, "flat")
    assert default_view["env_included"] is False
    assert all("env" not in row for row in default_view["nodes"])

    asked = procs.tree(roster, "flat", include_env=True)
    assert asked["env_included"] is True
    assert all("env" in row for row in asked["nodes"])


def test_unreadable_environ_degrades_instead_of_guessing(tmp_path: Path) -> None:
    table = FakeProcTable(tmp_path / "proc")
    # env=None means no environ file at all, which is what a process owned by
    # another uid looks like from here.
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=None)
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER))

    roster = table.scan()
    assert roster.nodes[GATEWAY].env == {}
    assert any("environ unreadable" in note for note in roster.degraded_report())


def test_a_repeated_degradation_is_counted_once_not_narrated_per_process(
    tmp_path: Path,
) -> None:
    """Regression measured on a real host: 927 of 946 processes hit this one case.

    One line per process made the degraded list the largest thing in the output,
    so a route capped at 64 KB would spend the cap on repetition instead of on
    the tree. The count carries strictly more information in one line.
    """
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    for offset in range(12):
        table.add(1100 + offset, GATEWAY, cmdline=CHAT_ARGV, env=None)

    roster = table.scan()
    report = roster.degraded_report()
    unreadable = [note for note in report if "environ unreadable" in note]
    assert len(unreadable) == 1, f"expected one counted line, got {unreadable}"
    assert "12 occurrence(s)" in unreadable[0]
    # And the header carries the aggregated form, not 12 near-identical lines.
    view = procs.tree(roster, "flat")
    assert view["degraded"] == report


# -- redaction ---------------------------------------------------------------


def test_cmdline_credentials_are_redacted(tmp_path: Path) -> None:
    table = FakeProcTable(tmp_path / "proc")
    key = github_classic(seed=7)
    table.add(
        GATEWAY,
        OUTSIDER,
        cmdline=nul_argv(b"/v/bin/python3", b"-m", b"kiro_crew.cli", b"--key=" + key.encode()),
        env=dict(MARKER),
    )
    roster = table.scan()
    rendered = roster.nodes[GATEWAY].cmdline
    assert key not in rendered
    assert "REDACTED" in rendered
    assert "kiro_crew.cli" in rendered, "redaction must not eat the identifying argv"


def test_every_emitted_string_passes_through_the_canonical_redactor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The security property, asserted on the wiring rather than on a regex.

    Patching the shim itself is what proves cmdline, cwd and environment values
    all leave through it; a regex-shaped assertion would only prove that one
    pattern happens to be covered today.
    """
    from kiro_crew.platform import context

    monkeypatch.setattr(context, "redact_via_context", lambda text: f"<scrubbed:{text}>")

    table = FakeProcTable(tmp_path / "proc")
    table.add(
        GATEWAY,
        OUTSIDER,
        cmdline=GATEWAY_ARGV,
        cwd="/home/u/project",
        env={**MARKER, "KIROCREW_HOME": "/home/u/.kiro/crew"},
    )
    roster = table.scan()
    node = roster.nodes[GATEWAY]
    assert node.cmdline.startswith("<scrubbed:")
    assert node.cwd == "<scrubbed:/home/u/project>"
    assert node.env["KIROCREW_HOME"] == "<scrubbed:/home/u/.kiro/crew>"


# -- deltas ------------------------------------------------------------------


def test_cpu_and_runq_are_none_on_a_first_scan(family: FakeProcTable) -> None:
    roster = family.scan()
    assert roster.nodes[CHAT].cpu_pct is None
    assert roster.nodes[CHAT].runq_wait_pct is None


def test_cpu_and_runq_percentages_are_deltas_between_two_scans(tmp_path: Path) -> None:
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=0, runq_ns=0)

    first = table.scan(monotonic=SCAN_MONOTONIC)
    # Move the first scan's clock back so the second scan sees a known 10s gap
    # instead of the microseconds two back-to-back scans really take.
    first.monotonic -= 10.0

    # 5 CPU-seconds of user time and 2 seconds of run-queue wait over 10s wall.
    table.add(
        CHAT,
        GATEWAY,
        cmdline=CHAT_ARGV,
        env=dict(MARKER),
        utime=table.clk_tck * 5,
        runq_ns=2_000_000_000,
    )
    second = table.scan(first, monotonic=SCAN_MONOTONIC)

    assert second.nodes[CHAT].cpu_pct == pytest.approx(50.0, abs=1.0)
    assert second.nodes[CHAT].runq_wait_pct == pytest.approx(20.0, abs=1.0)


def test_a_backwards_counter_reads_as_unknown_not_as_a_negative_rate(
    tmp_path: Path,
) -> None:
    """A recycled pid's counters belong to another process and must not be differenced."""
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=table.clk_tck * 50)

    first = table.scan()
    first.monotonic -= 10.0
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=1)
    second = table.scan(first)

    assert second.nodes[CHAT].cpu_pct is None


# -- the GIL hint ------------------------------------------------------------


def test_gil_hint_fires_on_a_pinned_python_process_with_futex_waiters(
    tmp_path: Path,
) -> None:
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    argv = nul_argv(b"/v/bin/python3", b"worker.py")
    states = ("R", "S", "S")
    wchans = ("0", "futex_wait_queue_me", "futex_wait_queue_me")

    table.add(
        CHAT, GATEWAY, cmdline=argv, env=dict(MARKER), thread_states=states, thread_wchans=wchans
    )
    first = table.scan(monotonic=SCAN_MONOTONIC)
    first.monotonic -= 10.0
    table.add(
        CHAT,
        GATEWAY,
        cmdline=argv,
        env=dict(MARKER),
        thread_states=states,
        thread_wchans=wchans,
        utime=table.clk_tck * 9,
    )
    second = table.scan(first, monotonic=SCAN_MONOTONIC)

    node = second.nodes[CHAT]
    assert node.threads.futex_wait == 2
    assert node.threads.running == 1
    assert node.threads.count == 3
    assert node.gil_saturated_hint is True
    assert node.gil_hint_basis is not None
    assert "not a GIL measurement" in node.gil_hint_basis


def test_gil_hint_stays_off_without_futex_waiters(tmp_path: Path) -> None:
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    argv = nul_argv(b"/v/bin/python3", b"worker.py")
    states = ("R", "S")
    wchans = ("0", "poll_schedule_timeout")

    table.add(
        CHAT, GATEWAY, cmdline=argv, env=dict(MARKER), thread_states=states, thread_wchans=wchans
    )
    first = table.scan(monotonic=SCAN_MONOTONIC)
    first.monotonic -= 10.0
    table.add(
        CHAT,
        GATEWAY,
        cmdline=argv,
        env=dict(MARKER),
        thread_states=states,
        thread_wchans=wchans,
        utime=table.clk_tck * 9,
    )
    second = table.scan(first, monotonic=SCAN_MONOTONIC)

    assert second.nodes[CHAT].cpu_pct == pytest.approx(90.0, abs=1.0)
    assert second.nodes[CHAT].gil_saturated_hint is False
    assert second.nodes[CHAT].gil_hint_basis is None


# -- retention bounds --------------------------------------------------------


def test_a_long_cmdline_is_bounded_where_it_is_stored(tmp_path: Path) -> None:
    """AUTOSDE `a-bound-bounds-every-field-it-retains`: argv is not ours and is not small."""
    table = FakeProcTable(tmp_path / "proc")
    huge = nul_argv(b"/usr/local/bin/kiro-cli-chat", b"--flag=" + b"z" * 200_000)
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=huge, env=dict(MARKER))

    roster = table.scan()
    stored = roster.nodes[CHAT].cmdline
    assert len(stored) <= procs.MAX_CMDLINE_CHARS
    assert stored.startswith("/usr/local/bin/kiro-cli-chat"), "argv0 survives the cut"
    assert roster.nodes[CHAT].kind == "chat", "a bounded cmdline still classifies"
    assert any("cut to" in n or "truncated" in n for n in roster.degraded_report())


def test_a_long_env_value_and_cwd_are_bounded(tmp_path: Path) -> None:
    table = FakeProcTable(tmp_path / "proc")
    table.add(
        GATEWAY,
        OUTSIDER,
        cmdline=GATEWAY_ARGV,
        cwd="/" + "d" * 5000,
        env={**MARKER, "KIROCREW_HOME": "/" + "h" * 5000},
    )
    roster = table.scan()
    node = roster.nodes[GATEWAY]
    assert node.cwd is not None and len(node.cwd) <= procs.MAX_PATH_CHARS
    assert len(node.env["KIROCREW_HOME"]) <= procs.MAX_PATH_CHARS


def test_the_population_cap_keeps_the_gateway_and_every_candidate_orphan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cap that drops the orphans defeats the errand, so admission is prioritised."""
    monkeypatch.setattr(procs, "MAX_NODES", 5)
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    # Two reparented candidates, deliberately given the HIGHEST pids so a plain
    # sort would drop them first.
    for pid in (9001, 9002):
        table.add(pid, 1, comm="kiro-cli-chat", cmdline=CHAT_ARGV, env=dict(MARKER))
    # Plenty of ordinary members with lower pids.
    for offset in range(10):
        table.add(2000 + offset, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER))

    roster = table.scan()
    assert len(roster.nodes) == 5
    assert GATEWAY in roster.nodes, "the gateway is never dropped"
    assert 9001 in roster.nodes and 9002 in roster.nodes, "candidate orphans are never dropped"
    assert any("node cap 5 reached" in n for n in roster.degraded_report())
    assert any("omitted" in n for n in roster.degraded_report())


def test_a_recycled_pid_gets_no_rate_and_reports_a_death_and_a_birth(
    tmp_path: Path,
) -> None:
    """A pid is not an identity, and on a busy host numbers get reused.

    The old guard only caught a recycled pid whose counter went BACKWARDS. When
    the replacement happens to hold a higher cumulative total, differencing the
    two produces a confident wrong rate -- and a diff keyed on pid alone loses
    both the death and the birth.
    """
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=100, age_secs=900.0)
    first = table.scan()
    first.monotonic -= 10.0

    # SAME pid, different process: a later start time and a higher cumulative
    # total, which is exactly the case the backwards-counter guard misses.
    later = FakeProcTable(tmp_path / "proc2")
    later.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    later.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=100_000, age_secs=2.0)
    second = later.scan(first)

    assert second.nodes[CHAT].cpu_pct is None, "no rate across two different processes"
    assert second.nodes[CHAT].runq_wait_pct is None
    assert any("pid recycled" in n for n in second.degraded_report())

    diff = procs.roster_diff(first, second)
    assert [row["pid"] for row in diff["born"]] == [CHAT]
    assert [row["pid"] for row in diff["died"]] == [CHAT]
    assert diff["recycled_pids"] == [CHAT]


def test_an_unchanged_process_still_gets_its_rate(tmp_path: Path) -> None:
    """The identity gate must not suppress the ordinary case it exists to protect."""
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=0, age_secs=500.0)
    first = table.scan(monotonic=SCAN_MONOTONIC)
    first.monotonic -= 10.0
    table.add(
        CHAT,
        GATEWAY,
        cmdline=CHAT_ARGV,
        env=dict(MARKER),
        utime=table.clk_tck * 5,
        age_secs=500.0,
    )
    second = table.scan(first, monotonic=SCAN_MONOTONIC)
    assert second.nodes[CHAT].cpu_pct == pytest.approx(50.0, abs=1.0)
    assert not any("pid recycled" in n for n in second.degraded_report())


def test_a_credential_straddling_the_bound_is_still_redacted(tmp_path: Path) -> None:
    """Order is the security property: redact first, bound second.

    Bounding before redacting would cut the pattern the redactor matches on, so
    the surviving prefix would carry the secret in clear. Cutting afterwards can
    only ever drop text that is already scrubbed.
    """
    table = FakeProcTable(tmp_path / "proc")
    # A GitHub token the redactor removes (an AWS key ID stays visible). Pad so
    # the cut lands 20 characters into the token: cut first and that prefix is
    # not a token the redactor recognises, so it would ship in clear.
    token = github_classic(seed=91)
    head = b"/v/bin/python3 -m kiro_crew.cli "
    pad = b"x" * (procs.MAX_CMDLINE_CHARS - len(head) - len(b" --key=") - 20)
    argv = nul_argv(b"/v/bin/python3", b"-m", b"kiro_crew.cli", pad, b"--key=" + token.encode())
    table.add(GATEWAY, OUTSIDER, cmdline=argv, env=dict(MARKER))

    roster = table.scan()
    stored = roster.nodes[GATEWAY].cmdline
    assert len(stored) <= procs.MAX_CMDLINE_CHARS
    assert token not in stored
    # Neither may a recognisable fragment of it survive the cut.
    for cut in range(8, len(token)):
        assert token[:cut] not in stored


def test_a_credential_straddling_the_env_bound_is_still_redacted(tmp_path: Path) -> None:
    table = FakeProcTable(tmp_path / "proc")
    # The cut lands 20 characters into a GitHub token (an AWS key ID stays visible).
    token = github_classic(seed=92)
    # The pad ends on a "/": a token glued to a letter is no token.
    pad = ("/p" * ((procs.MAX_PATH_CHARS - 20) // 2))[: procs.MAX_PATH_CHARS - 21] + "/"
    table.add(
        GATEWAY,
        OUTSIDER,
        cmdline=GATEWAY_ARGV,
        env={**MARKER, "KIROCREW_HOME": pad + token},
    )
    stored = table.scan().nodes[GATEWAY].env["KIROCREW_HOME"]
    assert len(stored) <= procs.MAX_PATH_CHARS
    for cut in range(8, len(token)):
        assert token[:cut] not in stored


def test_a_chain_deeper_than_the_recursion_limit_still_renders(tmp_path: Path) -> None:
    """The view has to work when the host is unwell, so depth must not crash it.

    A chain longer than CPython's frame limit is what a per-level recursive
    build cannot survive. The nesting is built flat and linked by reference, so
    depth costs no frames.
    """
    depth = sys.getrecursionlimit() + 200
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    parent = GATEWAY
    for offset in range(depth):
        pid = 20_000 + offset
        table.add(pid, parent, cmdline=CHAT_ARGV, env=dict(MARKER), fds=0)
        parent = pid

    roster = table.scan()
    view = procs.tree(roster)  # must not raise RecursionError
    assert len(view["roots"]) == 1
    # Walk down iteratively and confirm the chain really is that deep.
    node = view["roots"][0]
    walked = 1
    while "children" in node:
        node = node["children"][0]
        walked += 1
    assert walked == min(depth + 1, procs.MAX_NODES)


# -- roster_diff -------------------------------------------------------------


def test_roster_diff_reports_born_and_died(family: FakeProcTable, tmp_path: Path) -> None:
    before = family.scan()

    later = FakeProcTable(tmp_path / "proc2")
    later.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    later.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER))
    later.add(1099, CHAT, cmdline=RUNNER_ARGV, env=dict(MARKER), rss_kb=7777)
    after = later.scan()

    diff = procs.roster_diff(before, after)
    assert diff["baseline"] is False
    assert [row["pid"] for row in diff["born"]] == [1099]
    assert [row["pid"] for row in diff["died"]] == [BROWSER, ORPHAN, ORPHAN_CHILD, RUNNER]
    assert diff["born"][0]["rss_kb"] == 7777
    assert diff["born"][0]["kind"] == "test"
    assert diff["died_count"] == 4


def test_roster_diff_first_sample_is_a_baseline_not_a_burst(family: FakeProcTable) -> None:
    roster = family.scan()
    diff = procs.roster_diff(None, roster)
    assert diff["baseline"] is True
    assert diff["born"] == []
    assert diff["born_count"] == 0
    assert diff["total"] == len(roster.nodes)


# -- views -------------------------------------------------------------------


def test_tree_nests_children_under_their_parent(family: FakeProcTable) -> None:
    view = procs.tree(family.scan())
    roots = {row["pid"]: row for row in view["roots"]}
    assert set(roots) == {GATEWAY, ORPHAN, RUNNER}
    chat = roots[GATEWAY]["children"][0]
    assert chat["pid"] == CHAT
    assert chat["children"][0]["pid"] == BROWSER
    assert roots[ORPHAN]["children"][0]["pid"] == ORPHAN_CHILD


def test_a_filter_keeps_the_ancestor_chain_of_a_match(family: FakeProcTable) -> None:
    # Two members classify as browsers: the headless browser under the chat
    # runtime, and the renderer under the orphan. Both sit two levels below a
    # root, so both exercise the ancestor rule.
    view = procs.tree(family.scan(), "tree", kind="browser")
    assert view["matched"] == 2
    roots = {row["pid"]: row for row in view["roots"]}
    assert set(roots) == {GATEWAY, ORPHAN}
    assert roots[GATEWAY]["matched"] is False, "an ancestor is carried, not claimed as a match"

    chat = roots[GATEWAY]["children"][0]
    assert chat["pid"] == CHAT
    assert chat["matched"] is False
    assert chat["children"][0]["pid"] == BROWSER
    assert chat["children"][0]["matched"] is True

    renderer = roots[ORPHAN]["children"][0]
    assert renderer["pid"] == ORPHAN_CHILD
    assert renderer["matched"] is True
    assert "children" not in renderer, "a leaf carries no children key"


def test_orphan_only_and_flat_format(family: FakeProcTable) -> None:
    view = procs.tree(family.scan(), "flat", orphan_only=True)
    assert [row["pid"] for row in view["nodes"]] == [ORPHAN]
    assert view["orphans"] == 1
    assert view["total"] == 6


def test_tree_header_reports_counts_and_the_allowlist(family: FakeProcTable) -> None:
    view = procs.tree(family.scan(), "flat")
    assert view["counts_by_kind"] == {"gateway": 1, "chat": 2, "browser": 2, "test": 1}
    assert view["env_allowlist"] == list(procs.ENV_ALLOWLIST)
    assert view["gateway_pid"] == GATEWAY


# -- platform branches -------------------------------------------------------


def test_darwin_uses_the_sanctioned_ps_snapshot() -> None:
    """macOS has no ``/proc``; the ps snapshot carries parent edges only.

    It reads the snapshot in `platform_compat`, NOT the one in `acp.runtime`:
    the agent-SDK import boundary is a blocking gate and forbids application
    code from reaching the ACP layer, whichever helper looks handier.
    """
    parents = {GATEWAY: OUTSIDER, CHAT: GATEWAY, BROWSER: CHAT, OUTSIDER: 1, 4242: 1}

    # The footprint reader is injected too. These pids are invented, and on a
    # Mac the platform reader would measure whatever real process holds them.
    roster = procs.scan(
        platform_name="darwin",
        gateway_pid=GATEWAY,
        ps_snapshot_fn=lambda: parents,
        footprint_fn=lambda pid: None,
    )

    assert set(roster.nodes) == {GATEWAY, CHAT, BROWSER}
    assert 4242 not in roster.nodes, "a sibling outside the gateway tree is not family"
    assert roster.nodes[GATEWAY].kind == "gateway"
    assert roster.nodes[CHAT].ppid == GATEWAY
    # Everything the snapshot cannot carry is null, and the roster says so.
    # rss_kb is null here only because the injected reader answers None; the
    # footprint tests below fill it.
    assert roster.nodes[CHAT].state is None
    assert roster.nodes[CHAT].cmdline == ""
    assert roster.nodes[CHAT].env == {}
    assert roster.nodes[CHAT].rss_kb is None
    assert roster.nodes[CHAT].cpu_pct is None
    assert roster.nodes[CHAT].threads.count is None
    assert any("carries pid/ppid only" in note for note in roster.degraded_report())
    # orphans: 0 on macOS must read as UNMEASURED, never as a measured zero.
    assert roster.orphan_count() == 0
    assert any("orphan detection did not run" in note for note in roster.degraded_report())
    assert any("UNMEASURED" in note for note in roster.degraded_report())


def test_the_darwin_adapter_reads_the_real_snapshot_row_field(monkeypatch) -> None:
    """Pins the adapter against the REAL row type, not an invented shape.

    The test above injects `ps_snapshot_fn`, which sits ABOVE this adapter, so it
    proves nothing about the field name the adapter reads. This one patches the
    platform snapshot itself with genuine `_PosixProcessSnapshotRow` values, so a
    field rename fails here instead of emptying the family on macOS only.
    """
    row = platform_compat._PosixProcessSnapshotRow
    snapshot = {
        GATEWAY: row(ppid=OUTSIDER, start_time=None),
        CHAT: row(ppid=GATEWAY, start_time=None),
    }
    monkeypatch.setattr(platform_compat, "_posix_process_snapshot", lambda: snapshot, raising=True)

    edges = procs._darwin_parent_edges()

    assert edges == {GATEWAY: OUTSIDER, CHAT: GATEWAY}, "the adapter must read `ppid`"


def _recording(calls: list[str], name: str, result: object = None) -> Callable[..., object]:
    """A stand-in that records it was reached and answers *result*.

    It records rather than raises on purpose. The footprint read sits inside a
    blind ``except``, so a raising tripwire reached from there would be
    swallowed into a null ``rss_kb`` -- the very value these tests expect.
    """

    def stand_in(*_args: object, **_kwargs: object) -> object:
        calls.append(name)
        return result

    return stand_in


def test_darwin_rss_kb_comes_from_the_platform_footprint_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default reader is the platform's ``phys_footprint``, floored to KiB.

    Patched on the facade, so this goes through the production seam rather
    than an injected one. None of the byte counts is a whole KiB and two of
    them round up, so neither rounding nor ceiling reproduces the floor.
    """
    parents = {GATEWAY: OUTSIDER, CHAT: GATEWAY, BROWSER: CHAT, OUTSIDER: 1}
    footprints = {GATEWAY: 5_000_000, CHAT: 1_049_000, BROWSER: 2_047}
    monkeypatch.setattr(
        platform_compat, "proc_phys_footprint_bytes_for_pid", footprints.get, raising=True
    )

    first = procs.scan(platform_name="darwin", gateway_pid=GATEWAY, ps_snapshot_fn=lambda: parents)
    # A second scan against the first gives a rate every chance to appear.
    roster = procs.scan(
        first, platform_name="darwin", gateway_pid=GATEWAY, ps_snapshot_fn=lambda: parents
    )

    rss = {pid: node.rss_kb for pid, node in roster.nodes.items()}
    assert rss == {GATEWAY: 4882, CHAT: 1024, BROWSER: 1}
    assert not any("footprint" in category for category in roster.degraded_counts)
    assert any("not a resident set" in note for note in roster.degraded_report())
    # Memory is the only field this fills; cpu stays null on macOS.
    assert all(node.cpu_pct is None for node in roster.nodes.values())


def test_darwin_footprint_failures_leave_rss_null_and_keep_the_roster(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One unreadable or raising read nulls that node's ``rss_kb`` and nothing else.

    Every other route to a memory figure is a recorder, so a fallback to
    ``ps`` or to the generic RSS reader fails here as a call, whatever number
    it would have produced.
    """
    parents = {GATEWAY: OUTSIDER, CHAT: GATEWAY, BROWSER: CHAT, RUNNER: GATEWAY, OUTSIDER: 1}

    def reader(pid: int) -> int | None:
        if pid == CHAT:
            return None
        if pid == BROWSER:
            raise OSError("proc_pid_rusage failed")
        return {GATEWAY: 8_192, RUNNER: 10_000}[pid]

    monkeypatch.setattr(platform_compat, "proc_phys_footprint_bytes_for_pid", reader, raising=True)
    other_sources: list[str] = []
    monkeypatch.setattr(subprocess, "Popen", _recording(other_sources, "Popen"), raising=True)
    for name, result in (
        ("trusted_system_bin", "/bin/ps"),
        ("proc_rss_bytes_for_pid", 7 * 1024 * 1024),
        ("_posix_process_snapshot", None),
    ):
        monkeypatch.setattr(
            platform_compat, name, _recording(other_sources, name, result), raising=True
        )

    roster = procs.scan(platform_name="darwin", gateway_pid=GATEWAY, ps_snapshot_fn=lambda: parents)

    assert set(roster.nodes) == {GATEWAY, CHAT, BROWSER, RUNNER}
    rss = {pid: node.rss_kb for pid, node in roster.nodes.items()}
    assert rss == {GATEWAY: 8, CHAT: None, BROWSER: None, RUNNER: 9}
    assert roster.degraded_counts["darwin footprint unreadable; rss_kb null"] == 1
    assert roster.degraded_counts["darwin footprint reader raised; rss_kb null"] == 1
    assert other_sources == [], "rss must come from the footprint reader alone"


def test_darwin_footprint_seam_overrides_the_platform_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An injected *footprint_fn* REPLACES the platform reader; it is no fallback.

    Off macOS the platform reader answers None, so a scan that read it first
    and used the injected reader only on None would pass an equality check
    alone. Every binding of the real reader is therefore a recorder answering
    a figure of its own: reaching any of them fails, and so does using its
    answer.
    """
    parents = {GATEWAY: OUTSIDER, CHAT: GATEWAY, OUTSIDER: 1}
    real_reads: list[str] = []
    for module in (platform_compat, platform_compat_proctable):
        for name in ("proc_phys_footprint_bytes_for_pid", "_darwin_process_phys_footprint_bytes"):
            stand_in = _recording(real_reads, f"{module.__name__}.{name}", 900 * 1024 * 1024)
            monkeypatch.setattr(module, name, stand_in, raising=True)
    injected = {GATEWAY: 3_000, CHAT: 70_000}

    roster = procs.scan(
        platform_name="darwin",
        gateway_pid=GATEWAY,
        ps_snapshot_fn=lambda: parents,
        footprint_fn=injected.get,
    )

    assert real_reads == [], "the injected reader must stand in for the real one"
    assert {pid: node.rss_kb for pid, node in roster.nodes.items()} == {GATEWAY: 2, CHAT: 68}


def test_darwin_reports_an_unavailable_ps_rather_than_an_empty_family() -> None:
    roster = procs.scan(platform_name="darwin", gateway_pid=GATEWAY, ps_snapshot_fn=lambda: None)
    assert roster.nodes == {}
    assert any("ps snapshot unavailable" in note for note in roster.degraded_report())


def test_windows_returns_an_empty_roster_with_a_reason() -> None:
    roster = procs.scan(platform_name="win32", gateway_pid=GATEWAY)
    assert roster.nodes == {}
    assert roster.platform == "win32"
    assert any("windows" in note for note in roster.degraded)
    view = procs.tree(roster)
    assert view["total"] == 0
    assert view["roots"] == []


def test_an_unreadable_proc_root_degrades_rather_than_raising(tmp_path: Path) -> None:
    roster = procs.scan(
        proc_root=tmp_path / "absent",
        platform_name="linux",
        gateway_pid=GATEWAY,
    )
    assert roster.nodes == {}
    assert any("no process entries readable" in note for note in roster.degraded)


# -- the session_pid accessor ------------------------------------------------


def test_tracked_agent_pid_owners_reads_both_registry_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_file = tmp_path / "kiro_session_pids.txt"
    child_file = tmp_path / "kiro_pids.txt"
    # <gateway>:<child>[:token]
    session_file.write_text("1000:1001:abc\n1000:1002\n", encoding="utf-8")
    # <child>:<parent>[:token], plus a legacy bare-PID line
    child_file.write_text("2001:1001:tok\n2002:1001\n3003\n", encoding="utf-8")

    monkeypatch.setattr(session_pid, "_session_pid_file_path", lambda: session_file)
    monkeypatch.setattr(session_pid, "_pid_file_path", lambda: child_file)

    owners = session_pid.tracked_agent_pid_owners()
    assert owners == {1001: 1000, 1002: 1000, 2001: 1001, 2002: 1001}
    assert 3003 not in owners, "a bare-PID line records no owner and must not invent one"


def test_tracked_agent_pid_owners_prefers_the_session_entry_on_a_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_file = tmp_path / "kiro_session_pids.txt"
    child_file = tmp_path / "kiro_pids.txt"
    session_file.write_text("1000:5000:abc\n", encoding="utf-8")
    child_file.write_text("5000:4321\n", encoding="utf-8")

    monkeypatch.setattr(session_pid, "_session_pid_file_path", lambda: session_file)
    monkeypatch.setattr(session_pid, "_pid_file_path", lambda: child_file)

    # The session entry is the one that names a gateway, so it wins.
    assert session_pid.tracked_agent_pid_owners() == {5000: 1000}


def test_tracked_agent_pid_owners_is_empty_when_the_registry_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_pid, "_session_pid_file_path", lambda: tmp_path / "nope-a.txt")
    monkeypatch.setattr(session_pid, "_pid_file_path", lambda: tmp_path / "nope-b.txt")
    assert session_pid.tracked_agent_pid_owners() == {}


# -- read-only posture -------------------------------------------------------


def test_the_module_exposes_nothing_that_signals_or_writes() -> None:
    """A ratchet on the contract: reclaim stays with the reaper, not with this view."""
    exported = {name for name in dir(procs) if not name.startswith("__")}
    for forbidden in ("kill", "signal", "terminate", "reap"):
        assert not any(forbidden in name.lower() for name in exported), forbidden
    source = Path(procs.__file__).read_text(encoding="utf-8")
    for banned in ("os.kill", "pidfd_send_signal", "killpg", "SIGKILL", "SIGTERM"):
        assert banned not in source, banned


# -- rates through the read path ---------------------------------------------
# scan() is pure and every test above hands it a previous roster by hand. These
# cover the read path instead, which has to keep that roster itself, because a
# caller that keeps none gets null rates and a gil hint that cannot fire.


#: Slack for a float rate compared against its nominal ceiling. The window under
#: a rate is a difference of monotonic readings that were aged by hand, and two
#: readings of one coarse-clock tick do not cancel exactly once a constant has
#: been subtracted from one of them; the quotient can overshoot by ~1e-12.
_FLOAT_SLACK = 1e-6


def _age_baseline(baseline: "procs.RateBaseline", seconds: float) -> None:
    """Age the stored baseline, as the delta tests age a roster by hand."""
    stored = baseline._prev
    assert stored is not None, "nothing stored to age"
    stored.monotonic -= seconds


def test_a_first_read_declines_rates_and_names_the_reason(family: FakeProcTable) -> None:
    """A cold start reports null, but never a null the reader has to interpret.

    A bare null reads exactly like an idle host, which is the wrong answer the
    rates exist to prevent. The reason travels with it.
    """
    roster = family.scan_rated(procs.RateBaseline())

    assert roster.nodes[CHAT].cpu_pct is None
    assert roster.nodes[CHAT].runq_wait_pct is None
    assert any("two reads" in note for note in roster.degraded_report())


def test_a_second_read_carries_real_cpu_and_runq_rates(tmp_path: Path) -> None:
    """The read path produces the deltas with no caller holding a roster."""
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=0, runq_ns=0)

    baseline = procs.RateBaseline()
    first = table.scan_rated(baseline, monotonic=SCAN_MONOTONIC)
    assert first.nodes[CHAT].cpu_pct is None
    _age_baseline(baseline, 10.0)

    # 5 CPU-seconds of user time and 2 seconds of run-queue wait over 10s wall.
    table.add(
        CHAT,
        GATEWAY,
        cmdline=CHAT_ARGV,
        env=dict(MARKER),
        utime=table.clk_tck * 5,
        runq_ns=2_000_000_000,
    )
    second = table.scan_rated(baseline, monotonic=SCAN_MONOTONIC)

    assert second.nodes[CHAT].cpu_pct == pytest.approx(50.0, abs=1.0)
    assert second.nodes[CHAT].runq_wait_pct == pytest.approx(20.0, abs=1.0)
    assert not any("two reads" in note for note in second.degraded_report())


def test_a_stale_baseline_declines_the_rate_instead_of_averaging_the_gap(
    tmp_path: Path,
) -> None:
    """Past the window the quotient is true and misleading.

    It averages the whole gap, so a process pinned for the last seconds of an
    hour reads near zero -- the same "idle" answer as the null.
    """
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=0, runq_ns=0)

    baseline = procs.RateBaseline()
    table.scan_rated(baseline)
    _age_baseline(baseline, procs.MAX_RATE_GAP_SECS + 60.0)

    table.add(
        CHAT,
        GATEWAY,
        cmdline=CHAT_ARGV,
        env=dict(MARKER),
        utime=table.clk_tck * 30,
        runq_ns=5_000_000_000,
    )
    second = table.scan_rated(baseline)

    assert second.nodes[CHAT].cpu_pct is None
    assert second.nodes[CHAT].runq_wait_pct is None
    assert any("averages the whole gap" in note for note in second.degraded_report())


def test_two_reads_too_close_together_decline_the_rate(tmp_path: Path) -> None:
    """Below the floor, clock-tick granularity dominates the figure."""
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=0, runq_ns=0)

    baseline = procs.RateBaseline()
    # The CLOCK IS PINNED and the gap is set by hand, like the sibling reads above.
    # Two unpinned back-to-back calls are a fraction of a second apart on a fast
    # machine and so below the floor -- but they also write a fake /proc tree to
    # disk between them, so on a slow runner more than MIN_RATE_GAP_SECS of real
    # time elapses, a rate IS computed, and this test fails for being run somewhere
    # slow rather than for the behaviour it names. Pinning makes the gap the
    # subject: 0.5s is below the floor on every machine.
    table.scan_rated(baseline, monotonic=SCAN_MONOTONIC)
    _age_baseline(baseline, 0.5)
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=table.clk_tck * 5)
    second = table.scan_rated(baseline, monotonic=SCAN_MONOTONIC)

    assert second.nodes[CHAT].cpu_pct is None
    assert any("at least" in note for note in second.degraded_report())
    assert any("reads 0.5s apart" in note for note in second.degraded_report())


def test_a_read_refused_as_too_soon_does_not_restart_the_window(tmp_path: Path) -> None:
    """A refused read must leave the baseline alone, or readers starve each other.

    Replacing it would restart the very window the read was too early for, so
    readers arriving faster than the floor -- two sessions calling the tool, or a
    poller beside one -- would reset each other forever and none would ever see a
    rate. That is the starvation these figures exist to end, so it is checked two
    ways: the baseline is untouched, and a later read still recovers a real rate.
    """
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=0, runq_ns=0)

    # Every read is pinned to one clock reading, so the hand-aged windows are
    # the whole window. Unpinned, the second read's gap is 0.8s plus however
    # long the runner takes to finish the first scan and start the second, which
    # on a loaded runner crosses the 1s floor and admits the read under test.
    baseline = procs.RateBaseline()
    table.scan_rated(baseline, monotonic=SCAN_MONOTONIC)
    _age_baseline(baseline, 0.8)
    stored = baseline._prev
    assert stored is not None
    pinned = stored.monotonic

    refused = table.scan_rated(baseline, monotonic=SCAN_MONOTONIC)
    assert refused.nodes[CHAT].cpu_pct is None, "0.8s apart is under the floor"
    assert baseline._prev is not None
    assert baseline._prev.monotonic == pinned, "the refused read replaced the baseline"

    # 0.8s + 0.6s clears the 1s floor. Had the refused read replaced the
    # baseline, only the 0.6s would remain and this read would be refused too.
    # 0.7 CPU-seconds and 0.14s of run-queue wait over exactly that 1.4s window.
    _age_baseline(baseline, 0.6)
    table.add(
        CHAT,
        GATEWAY,
        cmdline=CHAT_ARGV,
        env=dict(MARKER),
        utime=table.clk_tck * 7 // 10,
        runq_ns=140_000_000,
    )
    recovered = table.scan_rated(baseline, monotonic=SCAN_MONOTONIC)

    assert recovered.nodes[CHAT].cpu_pct == pytest.approx(50.0, abs=_FLOAT_SLACK)
    assert recovered.nodes[CHAT].runq_wait_pct == pytest.approx(10.0, abs=_FLOAT_SLACK)


def test_a_read_refused_as_too_old_does_replace_the_baseline(tmp_path: Path) -> None:
    """The stale case is the opposite: keeping it would make recovery impossible."""
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    table.add(CHAT, GATEWAY, cmdline=CHAT_ARGV, env=dict(MARKER), utime=0, runq_ns=0)

    baseline = procs.RateBaseline()
    table.scan_rated(baseline)
    _age_baseline(baseline, procs.MAX_RATE_GAP_SECS + 60.0)
    stale = baseline._prev
    assert stale is not None
    pinned = stale.monotonic

    table.scan_rated(baseline)

    assert baseline._prev is not None
    assert baseline._prev.monotonic > pinned, "a stale baseline must be replaced"


def test_the_gil_hint_can_fire_through_the_read_path(tmp_path: Path) -> None:
    """The hint is gated on cpu_pct, so the read path is what makes it reachable."""
    table = FakeProcTable(tmp_path / "proc")
    table.add(GATEWAY, OUTSIDER, cmdline=GATEWAY_ARGV, env=dict(MARKER))
    argv = nul_argv(b"/v/bin/python3", b"worker.py")
    states = ("R", "S", "S")
    wchans = ("0", "futex_wait_queue_me", "futex_wait_queue_me")

    table.add(
        CHAT, GATEWAY, cmdline=argv, env=dict(MARKER), thread_states=states, thread_wchans=wchans
    )
    baseline = procs.RateBaseline()
    first = table.scan_rated(baseline, monotonic=SCAN_MONOTONIC)
    assert first.nodes[CHAT].gil_saturated_hint is False, "no rate, so no hint"
    _age_baseline(baseline, 10.0)

    table.add(
        CHAT,
        GATEWAY,
        cmdline=argv,
        env=dict(MARKER),
        thread_states=states,
        thread_wchans=wchans,
        utime=table.clk_tck * 9,
    )
    second = table.scan_rated(baseline, monotonic=SCAN_MONOTONIC)

    node = second.nodes[CHAT]
    assert node.cpu_pct == pytest.approx(90.0, abs=1.0)
    assert node.gil_saturated_hint is True
    assert node.gil_hint_basis is not None


def test_the_baseline_keeps_counters_and_not_process_nodes(family: FakeProcTable) -> None:
    """Retaining the nodes would hold argv and environment for every host process."""
    baseline = procs.RateBaseline()
    roster = family.scan_rated(baseline)

    stored = baseline._prev
    assert stored is not None
    assert stored.nodes == {}
    assert stored.cpu_ticks == roster.cpu_ticks
    assert stored.runq_ns == roster.runq_ns
    assert stored.starts == roster.starts


def test_an_older_roster_does_not_replace_a_newer_baseline(family: FakeProcTable) -> None:
    """Concurrent reads finish out of order, and the newer counters must win.

    A baseline younger than the read differencing against it yields a negative
    elapsed time, which declines every rate on the host.
    """
    baseline = procs.RateBaseline()
    newer = family.scan_rated(baseline)

    baseline.remember(procs.Roster(ts=1.0, monotonic=newer.monotonic - 5.0, platform="linux"))

    stored = baseline._prev
    assert stored is not None
    assert stored.monotonic == newer.monotonic


@pytest.mark.parametrize(
    ("platform_name", "extra"),
    [("win32", {}), ("darwin", {"ps_snapshot_fn": lambda: None})],
)
def test_a_platform_without_counters_is_not_told_to_read_again(
    family: FakeProcTable, platform_name: str, extra: dict[str, object]
) -> None:
    """Neither platform reads the counters, so a second read changes nothing there."""
    roster = family.scan_rated(procs.RateBaseline(), platform_name=platform_name, **extra)

    assert roster.platform == platform_name
    assert not any("two reads" in note for note in roster.degraded_report())
