"""An on gateway's sampler puts back what another process wrote over its slice values.

``kirocrew-agents.slice`` is one slice per user. A process with the runtime fabric
off (a terminal ``kirocrew`` command, an app backend's child) writes main's
``MemoryHigh`` and, on a host under 15 GiB, main's higher ``MemoryMax`` there,
once per process per login session. The pressure sampler of a gateway whose own
answer lifts ``MemoryHigh`` puts ``infinity`` back, and one whose own ``MemoryMax``
is lower puts that back: each only in its own direction, so two gateways never
take turns. A clean stop gives main's pair back. With the fabric off the sampler reads and calls exactly what main's
does.

``systemctl`` is a recorder that writes what systemd would into a temp cgroup
directory; nothing reaches this machine's user manager.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import limits_off, platform_compat, sandbox, sandbox_cgroup, sandbox_slice
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.testing.wait import finished

linux_only = pytest.mark.skipif(
    sys.platform != "linux", reason="the slice and os.sysconf are Linux-only"
)
pytestmark = linux_only

_MIB = 1024 * 1024
_GIB = 1024 * _MIB
_SYSTEMCTL = "/usr/bin/systemctl"
_SET = [_SYSTEMCTL, "--user", "set-property", "--runtime", "kirocrew-agents.slice"]
_TASKS = 32768

#: Module state one gateway process holds, put back by ``monkeypatch`` after each test.
_STATE = (
    "_SLICE_LIMITS_APPLIED",
    "_SLICE_LIMITS_EPOCH",
    "_SLICE_MEMHIGH_APPLIED",
    "_SLICE_MEMHIGH_DISABLED",
    "_SLICE_MEMHIGH_EPOCH",
    "_SLICE_OOM_SEEN",
    "_SLICE_MEMHIGH_RESTORED",
)
_ENV = ("KIROCREW_RUNTIME_FABRIC",)
_REAL_SHARES = limits_off._shares
_REAL_BACKEND_SHARES = limits_off._backend_shares


def _bytes(value: str) -> str:
    return "max" if value == "infinity" else str(int(value.rstrip("M")) * _MIB)


class _Manager:
    """A user manager: records each argv and writes ``set-property`` into the cgroup files."""

    def __init__(self, slice_dir: Path) -> None:
        self.dir = slice_dir
        self.calls: list[list[str]] = []
        self.rc = 0
        self.fails = ""  # a property prefix whose writes fail, as rc 1

    def __call__(self, argv, **_kwargs):
        self.calls.append(list(argv))
        rc = 1 if self.fails and any(a.startswith(self.fails) for a in argv) else self.rc
        if rc == 0 and argv[2] == "set-property":
            for prop in argv[5:]:
                key, _, value = prop.partition("=")
                name = {"MemoryHigh": "memory.high", "MemoryMax": "memory.max"}.get(key)
                if name:
                    (self.dir / name).write_text(_bytes(value) + "\n", encoding="utf-8")
        stdout = self._shown() if argv[2] == "show" else ""
        return SimpleNamespace(returncode=rc, stdout=stdout, stderr="" if rc == 0 else "boom")

    def _shown(self) -> str:
        values = {
            key: (self.dir / name).read_text(encoding="utf-8").strip().replace("max", "infinity")
            for key, name in (("MemoryHigh", "memory.high"), ("MemoryMax", "memory.max"))
        }
        return "".join(f"{key}={value}\n" for key, value in values.items())

    def reads(self) -> tuple[str, str]:
        high, mem_max = (self.dir / n for n in ("memory.high", "memory.max"))
        return high.read_text(encoding="utf-8").strip(), mem_max.read_text(encoding="utf-8").strip()

    def take(self) -> list[list[str]]:
        calls, self.calls = self.calls, []
        return calls


def _host(monkeypatch, tmp_path: Path, *, ram_gib: int = 32) -> _Manager:
    """A delegated host with *ram_gib* of RAM and a fresh process's module state."""
    d = tmp_path / "kirocrew-agents.slice"
    d.mkdir()
    for name, text in (("memory.max", "max"), ("memory.high", "max"), ("memory.current", "0")):
        (d / name).write_text(text + "\n", encoding="utf-8")
    manager = _Manager(d)
    real_sysconf = os.sysconf
    pages = {"SC_PHYS_PAGES": ram_gib * _GIB // 4096, "SC_PAGE_SIZE": 4096}
    monkeypatch.setattr(os, "sysconf", lambda n: pages[n] if n in pages else real_sysconf(n))
    monkeypatch.setattr(sandbox, "_agents_slice_cgroup_dir", lambda: d)
    monkeypatch.setattr(sandbox, "_probe_cgroup_scope", lambda: (True, "ok"))
    monkeypatch.setattr(sandbox_slice, "_default_max_total_tasks", lambda *_a: _TASKS)
    monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda _name: _SYSTEMCTL)
    monkeypatch.setattr(sandbox_slice.subprocess, "run", manager)
    monkeypatch.setattr(sandbox_cgroup, "_CGROUP_SCOPE_EPOCH", 7)
    monkeypatch.delenv("KIROCREW_POD", raising=False)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: True)
    for name in _STATE:
        monkeypatch.setattr(sandbox_slice, name, None, raising=False)
    monkeypatch.setattr(sandbox_slice, "_SLICE_LIMITS_APPLIED", False)
    monkeypatch.setattr(sandbox_slice, "_SLICE_MEMHIGH_DISABLED", False)
    monkeypatch.setattr(sandbox_slice, "_SLICE_MEMHIGH_RESTORED", False, raising=False)
    for name in _ENV:
        monkeypatch.setenv(name, "0")  # recorded, so monkeypatch puts the start value back
    return manager


def _as(monkeypatch, *, fabric: bool, lifted: bool = True) -> None:
    """Run as a process with the fabric *fabric* and, when on, host memory *lifted*."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if fabric else "0")
    # Host memory is in force only where chats do not share.
    monkeypatch.setattr(limits_off, "_shares", _REAL_SHARES if lifted else lambda: False)


def _gwstart(manager: _Manager) -> list[list[str]]:
    """What a gateway start applies (``process_entry``): the hard ceiling only."""
    assert sandbox_slice.ensure_agents_slice_limits() is True
    return manager.take()


def _spawn(manager: _Manager) -> list[list[str]]:
    """The first agent spawn's reconcile worker body, run inline."""
    with sandbox_slice._SLICE_MEMHIGH_MUTEX:
        sandbox_slice._reapply_slice_limits_for_new_session()
        sandbox_slice._ensure_agent_slice_memory_high()
    return manager.take()


def _start(manager: _Manager) -> list[list[str]]:
    """A gateway that started and spawned its first agent."""
    return _gwstart(manager) + _spawn(manager)


def _high_call(high: str) -> list[str]:
    return [*_SET, f"MemoryHigh={high}"]


def _max_call(mem_max: str) -> list[str]:
    """A restore's MemoryMax half: no TasksMax, which a restore never writes."""
    return [*_SET, f"MemoryMax={mem_max}", "MemorySwapMax=0"]


def _pair(high: str, mem_max: str) -> list[list[str]]:
    """A restore of both halves: this gateway's MemoryHigh first, then its MemoryMax set."""
    return [_high_call(high), _max_call(mem_max)]


def _tick(manager: _Manager) -> list[list[str]]:
    assert sandbox_slice.check_agents_slice_pressure() is None
    return manager.take()


def _write(manager: _Manager, name: str, value: str) -> None:
    """Another process's write, through the user manager but not through this process."""
    (manager.dir / name).write_text(_bytes(value) + "\n", encoding="utf-8")


def _main_high(ram_gib: int) -> str:
    return f"{int(ram_gib * _GIB * 0.75) // _MIB}M"


def _main_max(ram_gib: int) -> str:
    return f"{int(ram_gib * _GIB * 0.80) // _MIB}M"


def _said(caplog) -> list[logging.LogRecord]:
    """What the slice code logged; another thread's record is none of it."""
    return [r for r in caplog.records if r.name == sandbox_slice.logger.name]


# -- a. on, lifted --


def test_a_lifted_gateway_puts_infinity_back_once(monkeypatch, tmp_path, caplog):
    manager = _host(monkeypatch, tmp_path)
    _as(monkeypatch, fabric=True)
    assert _start(manager)[-1] == [*_SET, "MemoryHigh=infinity"]
    _write(manager, "memory.high", _main_high(32))
    with caplog.at_level(logging.INFO, logger="kiro_crew.sandbox"):
        assert _tick(manager) == [_high_call("infinity")]
    assert (manager.dir / "memory.high").read_text(encoding="utf-8").strip() == "max"
    assert _tick(manager) == []
    [notice] = [r for r in _said(caplog) if "set elsewhere: re-applying" in r.getMessage()]
    assert notice.levelno == logging.WARNING
    assert str(int(_main_high(32).rstrip("M")) * _MIB) in notice.getMessage()


def test_a_second_restore_logs_at_info(monkeypatch, tmp_path, caplog):
    """A writer every tick leaves one WARNING, then INFO, which gateway.log does not keep."""
    manager = _host(monkeypatch, tmp_path)
    _as(monkeypatch, fabric=True)
    _start(manager)
    with caplog.at_level(logging.INFO, logger="kiro_crew.sandbox"):
        for _ in range(3):
            _write(manager, "memory.high", _main_high(32))
            assert _tick(manager) == [_high_call("infinity")]
    levels = [r.levelno for r in _said(caplog) if "set elsewhere: re-applying" in r.getMessage()]
    assert levels == [logging.WARNING, logging.INFO, logging.INFO]


# -- b. on, the hard ceiling --


def test_b_a_small_host_puts_its_lower_max_back_once(monkeypatch, tmp_path, caplog):
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True)
    own = [*_SET, "MemoryMax=5120M", "MemorySwapMax=0", f"TasksMax={_TASKS}"]
    assert _start(manager)[0] == own
    _write(manager, "memory.max", _main_max(8))
    with caplog.at_level(logging.INFO, logger="kiro_crew.sandbox"):
        assert _tick(manager) == [_max_call("5120M")]
    assert _tick(manager) == []
    [record] = [r for r in _said(caplog) if "aggregate cgroup ceiling on" in r.getMessage()]
    assert record.levelno == logging.WARNING
    assert f"memory.max={int(_main_max(8).rstrip('M')) * _MIB}" in record.getMessage()


def test_b_a_host_of_15_gib_or_more_makes_no_call(monkeypatch, tmp_path):
    manager = _host(monkeypatch, tmp_path, ram_gib=16)
    _as(monkeypatch, fabric=True)
    assert _start(manager)[0][5] == f"MemoryMax={_main_max(16)}"
    _write(manager, "memory.max", _main_max(16))
    assert _tick(manager) == []


def test_b_a_lower_max_another_writer_set_is_kept(monkeypatch, tmp_path):
    """Tighten only: a line below this gateway's own is left as it is."""
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True)
    _start(manager)
    _write(manager, "memory.max", "4096M")
    assert _tick(manager) == []


# -- c. on, not lifted: its own finite line, lower only --


def _high(manager: _Manager) -> int | None:
    text = (manager.dir / "memory.high").read_text(encoding="utf-8").strip()
    return None if text == "max" else int(text)


@pytest.mark.parametrize("found", ["infinity", "1000M"])
@pytest.mark.parametrize("why", ["guards", "unshared"])
def test_c_a_gateway_that_does_not_lift_keeps_a_lift_or_a_lower_line(
    monkeypatch, tmp_path, found, why
):
    """``max`` (a lifting neighbour's) and a line below its own are left as they are."""
    manager = _host(monkeypatch, tmp_path)
    _as(monkeypatch, fabric=True, lifted=why == "unshared")
    if why == "unshared":
        monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: False)
    assert sandbox_slice._desired_slice_memory_high() != "infinity"
    _start(manager)
    _write(manager, "memory.high", found)
    for _ in range(3):
        assert _tick(manager) == []


@pytest.mark.parametrize("why", ["guards", "unshared"])
def test_c_a_gateway_that_does_not_lift_lowers_max_alone_under_a_lift(monkeypatch, tmp_path, why):
    """A lifting neighbour's ``max`` with a raised ``memory.max``: a finite MemoryHigh
    over the lift would cut it; MemoryMax alone under ``max`` cannot invert."""
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True, lifted=why == "unshared")
    if why == "unshared":
        monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: False)
    _start(manager)
    _write(manager, "memory.high", "infinity")
    _write(manager, "memory.max", _main_max(8))
    assert _tick(manager) == [_max_call("5120M")]
    assert _high(manager) is None
    for _ in range(3):
        assert _tick(manager) == []


@pytest.mark.parametrize("why", ["guards", "unshared"])
def test_c_a_gateway_that_does_not_lift_puts_its_own_line_back_over_a_higher_one(
    monkeypatch, tmp_path, why
):
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True, lifted=why == "unshared")
    if why == "unshared":
        monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: False)
    own_high = _start(manager)[-1]
    assert own_high == [*_SET, "MemoryHigh=4800M"]
    _write(manager, "memory.high", _main_high(8))
    assert _tick(manager) == [_high_call("4800M")]
    assert _tick(manager) == []


@pytest.mark.parametrize("ram_gib", [8, 32])
@pytest.mark.parametrize("fabric", [False, True])
@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
def test_c_a_claude_or_codex_gateway_puts_back_its_own_pair(
    monkeypatch, tmp_path, backend, fabric, ram_gib
):
    """Their chats do not share processes (``limits_off._backend_shares``, the real
    answer), so host memory is not lifted. After an off process writes main's pair,
    only an on gateway on a small host has a lower pair, and it puts both halves
    back, so ``memory.high`` never ends above ``memory.max``."""
    manager = _host(monkeypatch, tmp_path, ram_gib=ram_gib)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: backend)
    monkeypatch.setattr(limits_off, "_backend_shares", _REAL_BACKEND_SHARES)
    _as(monkeypatch, fabric=fabric)
    assert not limits_off.lifted(limits_off.HOST_MEMORY)
    own = _start(manager)
    assert all("MemoryHigh=infinity" not in argv for argv in own)
    _write(manager, "memory.max", _main_max(ram_gib))
    _write(manager, "memory.high", _main_high(ram_gib))
    want = _pair("4800M", "5120M") if fabric and ram_gib < 15 else []
    assert _tick(manager) == want
    for _ in range(3):
        assert _tick(manager) == []
    mem_max = int((manager.dir / "memory.max").read_text(encoding="utf-8"))
    assert _high(manager) is not None and _high(manager) <= mem_max


# -- d. off: main's reads and calls --


def _record_reads(monkeypatch, root: Path) -> list[str]:
    reads: list[str] = []
    real = Path.read_text

    def read_text(self, *args, **kwargs):
        if root in self.parents:
            reads.append(self.name)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    return reads


#: (limits applied, memory.max, memory.high, MemoryHigh applied) -> (reads, calls).
#: Each row is what MAIN_BASE's sampler reads and calls for those inputs.
_OFF_ROWS = {
    "ceiling-vanished": (
        (True, "infinity", "1000M", "24576M"),
        ["memory.max", "pids.max", "memory.max", "memory.events", "memory.events.local"],
        [[*_SET, "MemoryMax=6553M", "MemorySwapMax=0", f"TasksMax={_TASKS}"]],
    ),
    "on-lowered-max": (
        (True, "5120M", "infinity", "24576M"),
        ["memory.max", "memory.events", "memory.events.local"],
        [],
    ),
    "main-max-and-high": (
        (True, "6553M", "6144M", "6144M"),
        ["memory.max", "memory.events", "memory.events.local"],
        [],
    ),
    "never-applied": (
        (False, "infinity", "1000M", None),
        ["memory.events", "memory.events.local"],
        [],
    ),
    "lifted-cache-left": (
        (False, "5120M", "1000M", "infinity"),
        ["memory.events", "memory.events.local"],
        [],
    ),
}


@pytest.mark.parametrize("row", sorted(_OFF_ROWS))
def test_d_off_reads_and_calls_what_main_does(monkeypatch, tmp_path, row):
    (applied, mem_max, mem_high, high_applied), want_reads, want_calls = _OFF_ROWS[row]
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=False)
    _write(manager, "memory.max", mem_max)
    _write(manager, "memory.high", mem_high)
    monkeypatch.setattr(sandbox_slice, "_SLICE_LIMITS_APPLIED", applied)
    monkeypatch.setattr(sandbox_slice, "_SLICE_LIMITS_EPOCH", 7)
    monkeypatch.setattr(sandbox_slice, "_SLICE_MEMHIGH_APPLIED", high_applied)
    reads = _record_reads(monkeypatch, tmp_path)
    assert _tick(manager) == want_calls
    assert reads == want_reads


# -- e. two gateways, one lifting and one not --


def _gateway(*, fabric: bool, lifted: bool) -> dict:
    """A gateway process: its switch, and the module state of a process just started."""
    return {
        "fabric": fabric,
        "lifted": lifted,
        "state": {name: getattr(sandbox_slice, name) for name in _STATE},
    }


def _run_as(monkeypatch, gateway: dict, step) -> list[list[str]]:
    """Run *step* with *gateway*'s switch and module state, then keep its state."""
    _as(monkeypatch, fabric=gateway["fabric"], lifted=gateway["lifted"])
    for name, value in gateway["state"].items():
        setattr(sandbox_slice, name, value)
    try:
        return step()
    finally:
        gateway["state"] = {name: getattr(sandbox_slice, name) for name in _STATE}


@pytest.mark.parametrize("other", ["off", "on-guards"])
def test_e_two_gateways_do_not_take_turns(monkeypatch, tmp_path, other):
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    lifting = _gateway(fabric=True, lifted=True)
    plain = _gateway(fabric=other != "off", lifted=False)
    _run_as(monkeypatch, lifting, lambda: _start(manager))
    _run_as(monkeypatch, plain, lambda: _start(manager))
    high = lambda: (manager.dir / "memory.high").read_text(encoding="utf-8").strip()  # noqa: E731
    assert high() != "max"
    calls = _run_as(monkeypatch, lifting, lambda: _tick(manager))
    assert [*_SET, "MemoryHigh=infinity"] in calls
    total = len(calls)
    for _ in range(4):
        total += len(_run_as(monkeypatch, plain, lambda: _tick(manager)))
        total += len(_run_as(monkeypatch, lifting, lambda: _tick(manager)))
        assert high() == "max"
    assert total == len(calls)
    _write(manager, "memory.high", _main_high(8))
    assert _run_as(monkeypatch, lifting, lambda: _tick(manager)) == [_high_call("infinity")]


# -- f. the existing self-heal --


@pytest.mark.parametrize("fabric", [False, True])
def test_f_a_vanished_ceiling_and_a_new_epoch_still_re_apply(monkeypatch, tmp_path, fabric):
    manager = _host(monkeypatch, tmp_path, ram_gib=32)
    _as(monkeypatch, fabric=fabric)
    own = [*_SET, f"MemoryMax={_main_max(32)}", "MemorySwapMax=0", f"TasksMax={_TASKS}"]
    _start(manager)
    _write(manager, "memory.max", "infinity")
    assert _tick(manager) == [own]
    assert _tick(manager) == []
    monkeypatch.setattr(sandbox_cgroup, "_CGROUP_SCOPE_EPOCH", 8)
    assert _tick(manager) == [own]
    assert _tick(manager) == []


# -- g. a failed re-apply --


def test_g_a_failed_memory_high_restore_warns_once_and_disarms(monkeypatch, tmp_path, caplog):
    manager = _host(monkeypatch, tmp_path)
    _as(monkeypatch, fabric=True)
    _start(manager)
    _write(manager, "memory.high", _main_high(32))
    manager.rc = 1
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        assert _tick(manager) == [[*_SET, "MemoryHigh=infinity"]]
        assert _tick(manager) == []
        assert _tick(manager) == []
    security = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.sandbox" and r.getMessage().startswith("SECURITY: could not apply")
    ]
    assert len(security) == 1
    manager.rc = 0
    monkeypatch.setattr(sandbox_cgroup, "_CGROUP_SCOPE_EPOCH", 8)
    sandbox_slice._ensure_agent_slice_memory_high()  # the next epoch's first spawn
    assert manager.take() == [[*_SET, "MemoryHigh=infinity"]]


def test_g_a_failed_max_restore_warns_once_and_is_tried_again(monkeypatch, tmp_path, caplog):
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True)
    _start(manager)
    _write(manager, "memory.max", _main_max(8))
    manager.fails = "MemoryMax="
    with caplog.at_level(logging.INFO, logger="kiro_crew.sandbox"):
        assert _tick(manager) == [_max_call("5120M")]
        assert _tick(manager) == [_max_call("5120M")]
    failed = [r.levelno for r in _said(caplog) if "could not put MemoryMax" in r.getMessage()]
    assert failed == [logging.WARNING, logging.INFO]
    manager.fails = ""
    assert _tick(manager) == [_max_call("5120M")]
    assert _slice_pair(manager)[1] == str(5120 * _MIB)
    assert _tick(manager) == []


@pytest.mark.parametrize("fabric", [False, True])
@pytest.mark.parametrize("ram_gib", [8, 32])
def test_a_pod_gives_the_shared_parent_mains_soft_line(monkeypatch, tmp_path, ram_gib, fabric):
    """The parent is the host gateway's, so a pod's switch changes nothing on it: neither a
    lift nor the lower line of a small host."""
    manager = _host(monkeypatch, tmp_path, ram_gib=ram_gib)
    _as(monkeypatch, fabric=fabric)
    monkeypatch.setenv("KIROCREW_POD", "1")
    sandbox_slice._ensure_agent_slice_memory_high()
    assert manager.take() == [_high_call(_main_high(ram_gib))]


def test_a_pods_restore_writes_its_own_child_only(monkeypatch, tmp_path):
    """The shared parent's TasksMax reads ``infinity`` and its MemoryHigh is the host
    gateway's: a restore of the pod's memory line must change neither for every pod beside
    it."""
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True)
    _start(manager)
    monkeypatch.setenv("KIROCREW_POD", "1")
    child = sandbox_slice._slice_limits_unit()
    (manager.dir / child).mkdir()
    (manager.dir / child / "memory.max").write_text(_bytes(_main_max(8)), encoding="utf-8")
    (manager.dir / "memory.max").write_text(_bytes("5120M"), encoding="utf-8")
    _write(manager, "memory.high", _main_high(8))  # the host gateway's own soft line
    assert _tick(manager) == [[*_SET[:4], child, "MemoryMax=5120M", "MemorySwapMax=0"]]
    assert _high(manager) == int(_main_high(8).rstrip("M")) * _MIB


# -- the restore writes the whole pair or nothing --


def test_a_disarmed_gateway_restores_nothing(monkeypatch, tmp_path, caplog):
    """A failed MemoryHigh apply (or no thread for the reconcile) disarms it: the
    sampler then writes neither half, so the pair it read stays."""
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True, lifted=False)
    _start(manager)
    monkeypatch.setattr(sandbox_slice, "_SLICE_MEMHIGH_DISABLED", True)
    _write(manager, "memory.max", _main_max(8))
    _write(manager, "memory.high", _main_high(8))
    with caplog.at_level(logging.INFO, logger="kiro_crew.sandbox"):
        for _ in range(3):
            assert _tick(manager) == []
    assert not [r for r in _said(caplog) if "set elsewhere" in r.getMessage()]


_KINDS = {  # kind -> (backend, lifted)
    "kas": (ACP_BACKEND_KAS, True),
    "kas-guards": (ACP_BACKEND_KAS, False),
    "claude": (ACP_BACKEND_CLAUDE, False),
    "codex": (ACP_BACKEND_CODEX, False),
}


def _slice_pair(manager: _Manager) -> tuple[str, str]:
    return tuple(  # type: ignore[return-value]
        (manager.dir / name).read_text(encoding="utf-8").strip()
        for name in ("memory.high", "memory.max")
    )


def _inverted(pair: tuple[str, str]) -> bool:
    high, mem_max = pair
    return high != "max" and mem_max != "max" and int(high) > int(mem_max)


@pytest.mark.parametrize("ram_gib", [8, 32])
@pytest.mark.parametrize("phase", ["started", "spawned", "disarmed"])
@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_restore_tick_leaves_the_own_pair_or_the_pair_it_read(
    monkeypatch, tmp_path, kind, phase, ram_gib
):
    """The invariant over every state: after an off write of main's pair, each tick
    leaves this gateway's own pair or the pair it read, MemoryHigh written before
    MemoryMax, and never memory.high above memory.max because of a restore."""
    backend, lifted = _KINDS[kind]
    manager = _host(monkeypatch, tmp_path, ram_gib=ram_gib)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: backend)
    if backend != ACP_BACKEND_KAS:
        monkeypatch.setattr(limits_off, "_backend_shares", _REAL_BACKEND_SHARES)
    _as(monkeypatch, fabric=True, lifted=lifted or backend != ACP_BACKEND_KAS)
    assert limits_off.lifted(limits_off.HOST_MEMORY) is lifted
    _gwstart(manager)
    if phase != "started":
        _spawn(manager)
    if phase == "disarmed":
        monkeypatch.setattr(sandbox_slice, "_SLICE_MEMHIGH_DISABLED", True)
    own_high = sandbox_slice._desired_slice_memory_high()
    own_max = f"{sandbox_slice._slice_limits_from_config()[0]}M"
    own = (_bytes(own_high), _bytes(own_max))
    _write(manager, "memory.max", _main_max(ram_gib))
    _write(manager, "memory.high", _main_high(ram_gib))
    read = _slice_pair(manager)
    calls = _tick(manager)
    after = _slice_pair(manager)
    assert after in (own, read)
    assert not _inverted(after) or _inverted(read)
    pair = _pair(own_high, own_max)
    assert calls in ([], pair, pair[:1], pair[1:])
    acts = phase != "disarmed" and (lifted or ram_gib < 15)
    assert after == (own if acts else read)
    assert _tick(manager) == []


# -- a restore never raises a hard cap --


@pytest.mark.parametrize(("ram_gib", "low"), [(32, 25000), (8, 4000)])
@pytest.mark.parametrize("lowered_by", ["neighbour", "hand"])
def test_a_lifting_gateway_keeps_a_lower_max(monkeypatch, tmp_path, ram_gib, low, lowered_by):
    """A finite memory.high beside a lower MemoryMax (a gateway configured lower, or
    set by hand): the lift goes back, the lower cap stays."""
    manager = _host(monkeypatch, tmp_path, ram_gib=ram_gib)
    _as(monkeypatch, fabric=True)
    _start(manager)
    _write(manager, "memory.max", f"{low}M")
    _write(manager, "memory.high", "4800M" if lowered_by == "neighbour" else _main_high(ram_gib))
    assert _tick(manager) == [_high_call("infinity")]
    assert _slice_pair(manager) == ("max", _bytes(f"{low}M"))
    assert _tick(manager) == []


def test_a_restore_that_would_invert_writes_neither(monkeypatch, tmp_path):
    """memory.max set by hand to 3000M under this gateway's own 4800M MemoryHigh:
    putting the MemoryHigh back would sit above the kill line, so neither half."""
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True, lifted=False)
    _start(manager)
    _write(manager, "memory.max", "3000M")
    _write(manager, "memory.high", _main_high(8))
    read = _slice_pair(manager)
    for _ in range(3):
        assert _tick(manager) == []
    assert _slice_pair(manager) == read


@pytest.mark.parametrize("lifted", [True, False])
def test_the_log_names_the_half_that_was_past(monkeypatch, tmp_path, caplog, lifted):
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True, lifted=lifted)
    _start(manager)
    _write(manager, "memory.max", _main_max(8))
    with caplog.at_level(logging.INFO, logger="kiro_crew.sandbox"):
        _tick(manager)
    [line] = [r.getMessage() for r in _said(caplog) if "set elsewhere" in r.getMessage()]
    assert "memory.max" in line and "memory.high" not in line


def test_a_failed_high_write_writes_no_max(monkeypatch, tmp_path):
    """Both halves past and the MemoryHigh write fails: MemoryMax alone would put
    the lower line under main's MemoryHigh, so the pair it read stays."""
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True, lifted=False)
    _start(manager)
    _write(manager, "memory.max", _main_max(8))
    _write(manager, "memory.high", _main_high(8))
    read = _slice_pair(manager)
    manager.fails = "MemoryHigh="
    assert _tick(manager) == [_high_call("4800M")]
    assert _slice_pair(manager) == read
    assert _tick(manager) == []


# -- a restore writes MemoryMax only, never TasksMax --


@pytest.mark.parametrize("lowered_by", ["hand", "neighbour"])
@pytest.mark.parametrize("kind", ["kas", "claude", "codex"])
def test_a_restore_leaves_a_lower_tasks_max(monkeypatch, tmp_path, kind, lowered_by):
    """A pids.max set lower by hand or by a neighbour's ``max_total_processes``: the
    restore puts MemoryMax back and leaves pids.max as it reads."""
    backend, lifted = _KINDS[kind]
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: backend)
    if backend != ACP_BACKEND_KAS:
        monkeypatch.setattr(limits_off, "_backend_shares", _REAL_BACKEND_SHARES)
    _as(monkeypatch, fabric=True)
    _start(manager)
    (manager.dir / "pids.max").write_text("1000\n", encoding="utf-8")
    if lowered_by == "neighbour":
        _write(manager, "memory.high", "4800M")
    _write(manager, "memory.max", _main_max(8))
    calls = _tick(manager)
    want = [_max_call("5120M")]
    if lifted and lowered_by == "neighbour":
        want = [_high_call("infinity"), *want]
    assert calls == want
    assert all(not a.startswith("TasksMax=") for argv in calls for a in argv)
    assert (manager.dir / "pids.max").read_text(encoding="utf-8").strip() == "1000"
    assert _tick(manager) == []


def test_the_start_and_mains_self_heal_still_write_tasks_max(monkeypatch, tmp_path):
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True)
    full = [*_SET, "MemoryMax=5120M", "MemorySwapMax=0", f"TasksMax={_TASKS}"]
    assert _gwstart(manager) == [full]
    _write(manager, "memory.max", "infinity")
    assert _tick(manager) == [full]


# -- a gateway whose configured total is below its own MemoryHigh --


@pytest.mark.parametrize(("ram_gib", "total"), [(8, 4000), (32, 20000)])
@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
def test_a_config_inverted_gateway_restores_neither_half(
    monkeypatch, tmp_path, backend, ram_gib, total
):
    """Its own pair holds memory.high above memory.max (main's shape for that config),
    so after an off write of another config's pair it writes neither half and the
    off pair stays, as on main, which has no restore."""
    manager = _host(monkeypatch, tmp_path, ram_gib=ram_gib)
    monkeypatch.setattr(limits_off, "_default_backend", lambda: backend)
    monkeypatch.setattr(limits_off, "_backend_shares", _REAL_BACKEND_SHARES)
    monkeypatch.setattr(sandbox, "_slice_limits_from_config", lambda: (total, _TASKS))
    _as(monkeypatch, fabric=True)
    _start(manager)
    own = _slice_pair(manager)
    assert _inverted(own)
    _write(manager, "memory.max", _main_max(ram_gib))
    _write(manager, "memory.high", _main_high(ram_gib))
    read = _slice_pair(manager)
    for _ in range(3):
        assert _tick(manager) == []
    assert _slice_pair(manager) == read


def test_a_restores_ceiling_log_names_only_what_it_wrote(monkeypatch, tmp_path, caplog):
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True)
    _start(manager)
    _write(manager, "memory.max", _main_max(8))
    with caplog.at_level(logging.INFO, logger="kiro_crew.sandbox"):
        assert _tick(manager) == [_max_call("5120M")]
    [line] = [
        r.getMessage() for r in _said(caplog) if "aggregate cgroup ceiling on" in r.getMessage()
    ]
    assert "MemoryMax=5120M MemorySwapMax=0," in line and "TasksMax" not in line


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_a_starts_ceiling_log_is_mains_line_for_what_it_wrote(
    monkeypatch, tmp_path, caplog, fabric
):
    """The line names each property the start's ``set-property`` wrote, from the same
    settings, in main's words; the ``systemctl`` path is not in it."""
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=fabric)
    with caplog.at_level(logging.INFO, logger="kiro_crew.sandbox"):
        [call] = _gwstart(manager)
    assert call[:5] == _SET and call[6:] == ["MemorySwapMax=0", f"TasksMax={_TASKS}"]
    lines = [
        r.getMessage() for r in _said(caplog) if "aggregate cgroup ceiling on" in r.getMessage()
    ]
    assert lines == [
        f"aggregate cgroup ceiling on kirocrew-agents.slice: {call[5]} MemorySwapMax=0 "
        f"TasksMax={_TASKS}, was pids.max=max memory.max=max (per-scope ceilings unchanged)"
    ]
    assert _SYSTEMCTL not in lines[0]


# -- a clean stop --


def _stop(manager: _Manager) -> list[list[str]]:
    """What a clean stop writes (``session_lifecycle_parts.fleet.close_all``)."""
    from kiro_crew.sandbox_slice_fabric import give_back_main_pair

    give_back_main_pair()
    return [call for call in manager.take() if call[2] == "set-property"]


@pytest.mark.parametrize("ram_gib", [8, 32])
def test_rf_row_35_a_clean_stop_leaves_the_slice_as_main_writes_it(monkeypatch, tmp_path, ram_gib):
    manager = _host(monkeypatch, tmp_path, ram_gib=ram_gib)
    _as(monkeypatch, fabric=False)
    _start(manager)
    mains = manager.reads()
    for name in _STATE[:5]:  # another process of the same user, with the fabric on
        monkeypatch.setattr(sandbox_slice, name, None)
    monkeypatch.setattr(sandbox_slice, "_SLICE_LIMITS_APPLIED", False)
    monkeypatch.setattr(sandbox_slice, "_SLICE_MEMHIGH_DISABLED", False)
    _as(monkeypatch, fabric=True)
    _start(manager)
    assert manager.reads() != mains
    props = [f"MemoryHigh={_main_high(ram_gib)}"]
    if ram_gib < 15:
        props.append(f"MemoryMax={_main_max(ram_gib)}")
    assert _stop(manager) == [[*_SET, *props]]
    assert manager.reads() == mains
    # The sampler's last tick puts nothing over it, and a second stop writes nothing.
    assert _tick(manager) == []
    assert _stop(manager) == []


def test_rf_row_35_a_stop_leaves_what_someone_else_set(monkeypatch, tmp_path):
    manager = _host(monkeypatch, tmp_path)
    _as(monkeypatch, fabric=True)
    _start(manager)
    _write(manager, "memory.high", "9000M")
    _write(manager, "memory.max", "9500M")
    assert _stop(manager) == []


@pytest.mark.parametrize("fails", ["MemoryHigh=", "--property=MemoryHigh"], ids=["write", "read"])
def test_rf_row_35_a_stop_before_any_write_is_quiet_and_one_that_fails_says_so(
    monkeypatch, tmp_path, caplog, fails
):
    manager = _host(monkeypatch, tmp_path)
    _as(monkeypatch, fabric=True)
    assert _stop(manager) == []
    _start(manager)
    manager.fails = fails
    with caplog.at_level(logging.WARNING, logger=sandbox_slice.logger.name):
        _stop(manager)
    assert "were not given back" in caplog.text


def test_rf_row_35_a_spawn_after_a_stop_that_did_not_happen_applies_both(monkeypatch, tmp_path):
    manager = _host(monkeypatch, tmp_path, ram_gib=8)
    _as(monkeypatch, fabric=True)
    _start(manager)
    own = manager.reads()
    _stop(manager)
    _spawn(manager)
    assert manager.reads() == own


@pytest.mark.asyncio
async def test_rf_row_35_a_silent_user_manager_does_not_hold_the_stop(monkeypatch):
    from kiro_crew import sandbox_slice_fabric

    release = threading.Event()
    monkeypatch.setattr(sandbox_slice_fabric, "_STOP_WAIT_SECS", 0.0)
    monkeypatch.setattr(sandbox_slice_fabric, "give_back_main_pair", release.wait)
    try:
        await finished(sandbox_slice_fabric.give_back_at_stop(), "the stop went on")
        assert not release.is_set()
    finally:
        release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("fabric", [True, False])
async def test_rf_row_35_only_a_fabric_gateway_gives_back(monkeypatch, tmp_path, fabric):
    """Off, ``close_all`` writes nothing, as on main."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    manager = _host(monkeypatch, tmp_path)
    _as(monkeypatch, fabric=fabric)
    _start(manager)
    sessions = SessionManager(KiroCrewConfig())
    await sessions.close_all()
    assert manager.reads()[0] == _bytes(_main_high(32))
    assert bool([c for c in manager.take() if c[2] == "set-property"]) is fabric
