"""The bundled audit hook's kept allow answers only what a fresh judgement would.

``security.bundled_audit_vet`` keeps the deny gate's allow for the bundled audit hook's
command, the shipped text, instead of judging it on every fire. Three things make that
safe, and each has a test here:

* a refusal is judged on every fire and writes its ``deny_event`` row each time;
* an allow whose judgement wrote an audit row (a granted exception) is judged on every
  fire and writes that row each time, because the gate notes each row it writes
  (``security.deny_audit_rows``);
* judging the shipped text reads nothing the kept allow's key leaves out: no second
  overlay read, clock, file, socket, hosts file, ssh config, tunnel-port list or scratch
  binding, and no environment
  variable but the ones ``os.path.expanduser("~")`` reads. Traced for each shipped form,
  in both platforms' readings, with every shipped rule on.

The first two hold on a gateway with no kept allow at all, so they pass with or without
it; the count that falls is pinned by ``test/scale_budget/test_hook_fire_budget.py``.
"""

from __future__ import annotations

import gc
import importlib
import inspect
import json
import ntpath
import os
import posixpath
import sys
import types
from collections import Counter
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import pytest

import kiro_crew
from kiro_crew import platform_compat, security
from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, ScriptHook
from kiro_crew.platform.context import current_context
from kiro_crew.platform.security_authority import PolicyAuthority
from kiro_crew.security import deny_gate, deny_gate_memory
from kiro_crew.security.denied_rules import PIN_ONLY_DENIED_RULES, EffectiveDenied
from kiro_crew.shell_audit_log import (
    _POSIX_AUDIT_HOOK_PREFIX,
    previous_windows_audit_hook_command,
    windows_audit_hook_command,
)
from kiro_crew.shell_audit_record import _bundled_audit_entries

_EVENT = {"hook_event_name": "postToolUse", "tool_input": {"command": "ls"}}
#: A regex every shipped form of the command meets: each one ends ``os.write(fd,r)``.
_IN_THE_COMMAND = r"os\.write\(fd,r\)"


def _crew_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    crew = tmp_path / "crew"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    return crew


def _bundled_hook() -> ScriptHook:
    """The bundled audit hook of a project spec, which every deny rule judges."""
    ((_key, _index, entry),) = _bundled_audit_entries()
    return ScriptHook(
        id=f"spec:a:{HOOK_EVENT_POST_TOOL_USE}:0",
        name="a spec hook",
        event=HOOK_EVENT_POST_TOOL_USE,
        matcher="execute_bash",
        command=entry["command"],
        spec_origin="project",
        bundled_audit=True,
    )


#: Set in the counting test's own task. Its hook hops run in copies of that context, so
#: a call a hook fire another test left running makes is not counted.
_COUNTING: ContextVar[bool] = ContextVar("bundled_audit_vet_counting", default=False)


def _count(
    monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, command: str, *, method: bool = False
) -> list[int]:
    """A one-item list holding how many calls of ``owner.name`` this test makes on *command*.

    Call it from the async test itself: the mark it sets lives in that test's task.
    """
    calls = [0]
    real = getattr(owner, name)

    def counted(*args: Any, **kwargs: Any) -> Any:
        if _COUNTING.get() and args[1 if method else 0] == command:
            calls[0] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, counted)
    _COUNTING.set(True)
    return calls


def _deny_rows(monkeypatch: pytest.MonkeyPatch, command: str) -> list[str]:
    """The ``deny_event`` rows the deny gate writes for *command* in this test's task.

    Read at the gate's ``sel()``, where a row names the command as submitted. On Windows
    the gate judges the command's script-block reading first (``_reading_script_blocks``),
    so its emitter is called with that reading while the row it writes keeps the command.
    """
    rows: list[str] = []

    class _RecordingLog:
        def log(self, event: Any, **_kwargs: Any) -> None:
            if _COUNTING.get() and event.event_type == "deny_event" and event.operation == command:
                rows.append(event.operation)

    monkeypatch.setattr(deny_gate, "sel", lambda: _RecordingLog())
    _COUNTING.set(True)
    return rows


@pytest.mark.asyncio
@pytest.mark.parametrize("windows", [False, True], ids=["posix-reading", "windows-reading"])
async def test_a_refused_command_is_judged_and_audited_on_every_fire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    from kiro_crew.hooks import run_script_hook

    crew = _crew_home(tmp_path, monkeypatch)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    hook = _bundled_hook()
    # The operator's own rule, which the shipped text meets.
    rule = EffectiveDenied([_IN_THE_COMMAND], [])
    monkeypatch.setattr("kiro_crew.hooks.effective_denied_regexes_from_config", lambda: rule)
    judged = _count(monkeypatch, PolicyAuthority, "is_denied", hook.command, method=True)
    denials = _deny_rows(monkeypatch, hook.command)
    for _ in range(3):
        result = await run_script_hook(hook, "", dict(_EVENT))
        assert result.refused and result.exit_code == 2, result
    assert (judged[0], len(denials)) == (3, 3)
    assert not (crew / "audit.log").exists()


@pytest.mark.asyncio
async def test_an_allow_that_writes_an_audit_row_is_judged_on_every_fire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.hooks import run_script_hook

    crew = _crew_home(tmp_path, monkeypatch)
    hook = _bundled_hook()

    # Stands in for a shipped row whose narrowing the shipped text meets: the gate grants
    # the exception, and writes its ``deny_exception`` row, on each judgement.
    def narrows(pattern: str, raw: str, shipped: frozenset[str], posix_shell_only=False) -> bool:
        return pattern == _IN_THE_COMMAND and pattern in shipped

    monkeypatch.setattr(deny_gate, "_file_body_narrows", narrows)
    rule = EffectiveDenied([_IN_THE_COMMAND], [_IN_THE_COMMAND])
    monkeypatch.setattr("kiro_crew.hooks.effective_denied_regexes_from_config", lambda: rule)
    judged = _count(monkeypatch, PolicyAuthority, "is_denied", hook.command, method=True)
    grants = _count(monkeypatch, deny_gate, "_emit_deny_exception_event", hook.command)
    rows_per_fire = []
    for _ in range(3):
        before = grants[0]
        result = await run_script_hook(hook, "", dict(_EVENT))
        assert result.exit_code == 0 and not result.error, result.error
        rows_per_fire.append(grants[0] - before)
    assert judged[0] == 3
    assert rows_per_fire[0] > 0 and rows_per_fire == rows_per_fire[:1] * 3
    assert len((crew / "audit.log").read_bytes().splitlines()) == 3


def test_the_gate_notes_each_audit_row_it_writes() -> None:
    from kiro_crew.security import deny_audit_rows as rows_module

    every = security.compute_effective_denied(
        list(security.BUILTIN_DENIED_RULES), (), False, (), ()
    )
    cases = {
        "rm -rf /": ["deny_event"],
        "git push origin feature-x": ["push_allowed"],
        "ls -la": [],
    }
    for command, expected in cases.items():
        with rows_module.noting_rows() as rows:
            security.is_denied(command, denied_regexes=every)
        # A read of the machine is noted beside them, and keeps nothing either.
        assert [row for row in rows if not row.startswith("read:")] == expected, command
    # A judgement that writes nothing notes nothing.
    with rows_module.noting_rows() as rows:
        assert deny_gate.would_deny("rm -rf /", denied_regexes=every)
    assert rows == []


def test_each_fire_judges_the_overlay_snapshot_it_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.security.bundled_audit_vet import vet_bundled_audit_command

    class DropsRuleOnSecondRead:
        def __init__(self) -> None:
            self.reads = 0

        def extra_deny_patterns(self) -> tuple[str, ...]:
            self.reads += 1
            return () if self.reads == 2 else ("*os.write(fd,r)*",)

    _crew_home(tmp_path, monkeypatch)
    authority = PolicyAuthority(DropsRuleOnSecondRead())
    command = _bundled_hook().command
    refused = [vet_bundled_audit_command(authority, command, []) is not None for _ in range(3)]
    assert refused == [True, False, True]


# ── the judgement of the shipped text is pure ────────────────────────────────


def _shipped_forms() -> dict[str, str]:
    """Every command a hook marked ``bundled_audit`` can carry, on either platform."""
    defaults = Path(kiro_crew.__file__).resolve().parent / "config" / "defaults.json"
    entries = json.loads(defaults.read_text(encoding="utf-8"))["hooks"]["postToolUse"]
    (posix,) = (e["command"] for e in entries if e["command"].startswith(_POSIX_AUDIT_HOOK_PREFIX))
    return {
        "posix": posix,
        "windows": windows_audit_hook_command(sys.executable),
        "windows-previous": previous_windows_audit_hook_command(sys.executable),
    }


#: The readers whose answer moves with the clock, DNS, a file or a context variable.
_IMPURE_READERS = {
    "kiro_crew.security.argv_floor": ("_own_host_names", "_resolved_host_verdict"),
    "kiro_crew.security.argv_floor_hosts": (
        "_own_host_names",
        "_resolved_host_verdict",
        "_hosts_file_verdict",
        "_resolve_own_host_names",
    ),
    "kiro_crew.security.ssh_config_route": ("_config_snapshot", "route_is_not_self"),
    "kiro_crew.security.ssh_forwarded_ports": ("configured_ports", "lift_floor_hit"),
    "kiro_crew.security.self_kill_scratch_var": ("_trusted_scratch_path",),
    "kiro_crew.security.deny_gate": (
        "_emit_deny_event",
        "_emit_deny_exception_event",
        "_schedule_push_allow_audit",
    ),
}
#: The C calls that read a file, the clock, the network or the password database.
_IMPURE_C_CALLS = {
    *((os.name, n) for n in ("open", "stat", "lstat", "listdir", "scandir", "getcwd", "readlink")),
    ("_io", "open"),
    *(("time", n) for n in ("time", "time_ns", "monotonic", "monotonic_ns", "perf_counter")),
    *(("_socket", n) for n in ("gethostname", "getaddrinfo", "gethostbyname", "gethostbyaddr")),
    *(("pwd", n) for n in ("getpwnam", "getpwuid")),
}
_EXPANDUSER = {posixpath.expanduser.__code__, ntpath.expanduser.__code__}
_ENV_READ = type(os.environ).__getitem__.__code__
#: What ``os.path.expanduser("~")`` reads on POSIX and on Windows.
_HOME_VARIABLES = {"HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH"}


def _impure_codes() -> dict[types.CodeType, str]:
    out = {PolicyAuthority.effective_patterns.__code__: "PolicyAuthority.effective_patterns"}
    for module_name, names in _IMPURE_READERS.items():
        module = importlib.import_module(module_name)
        for name in names:
            reader = getattr(module, name, None)
            assert callable(reader), f"{module_name}.{name} is gone: trace its successor"
            out[inspect.unwrap(reader).__code__] = f"{module_name}.{name}"
    return out


class _Trace:
    """What one judgement calls, from ``sys.setprofile`` events on this thread."""

    def __init__(self, impure: dict[types.CodeType, str]) -> None:
        self.impure = impure
        self.impure_calls: Counter[str] = Counter()
        self.c_calls: Counter[tuple[str, str]] = Counter()
        self.homes: Counter[str] = Counter()
        self.home_reads: Counter[str] = Counter()
        self.other_reads: Counter[str] = Counter()
        self._expanding = 0

    def __call__(self, frame: types.FrameType, event: str, arg: Any) -> None:
        if event == "c_call":
            name = (getattr(arg, "__module__", None), getattr(arg, "__name__", None))
            if name in _IMPURE_C_CALLS:
                self.c_calls[name] += 1
        elif event == "call":
            code = frame.f_code
            if code in self.impure:
                self.impure_calls[self.impure[code]] += 1
            elif code in _EXPANDUSER:
                self.homes[frame.f_locals.get("path")] += 1
                self._expanding += 1
            elif code is _ENV_READ:
                reads = self.home_reads if self._expanding else self.other_reads
                reads[frame.f_locals.get("key")] += 1
        elif event == "return" and frame.f_code in _EXPANDUSER:
            self._expanding -= 1


def _every_rule() -> list[str]:
    """Every shipped rule on, the pin-only rows too: the most the floors ever read."""
    return security.compute_effective_denied(
        list(security.BUILTIN_DENIED_RULES) + security.edition_denied_rules(),
        (),
        False,
        (),
        [rule.id for rule in PIN_ONLY_DENIED_RULES],
    )


def _traced(command: str, denied: list[str]) -> tuple["str | None", _Trace]:
    """One judgement of *command* after a warm one, and what it called."""
    authority = current_context().security
    assert isinstance(authority, PolicyAuthority)
    authority.is_denied(command, denied_regexes=denied)  # first-use imports
    deny_gate_memory._KEPT.clear()  # else the gate's own memory answers, and nothing is judged
    trace = _Trace(_impure_codes())
    # A finalizer the collector ran mid-judgement would be traced as the judgement's.
    gc.collect()
    collecting = gc.isenabled()
    gc.disable()
    profiler = sys.getprofile()  # a profiler the run started is put back after
    sys.setprofile(trace)
    try:
        verdict = authority.is_denied(command, denied_regexes=denied)
    finally:
        sys.setprofile(profiler)
        if collecting:
            gc.enable()
    return verdict, trace


def _pin_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A home in both variables ``~`` reads, so no host falls back to its password file."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


@pytest.mark.parametrize("windows", [False, True], ids=["posix-reading", "windows-reading"])
def test_judging_a_shipped_form_reads_nothing_the_kept_allow_leaves_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    _pin_home(tmp_path, monkeypatch)
    every = _every_rule()
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    for form, command in _shipped_forms().items():
        verdict, trace = _traced(command, every)
        assert verdict is None and deny_gate_memory._KEPT, (form, "judged, and so kept again")
        assert not trace.impure_calls, (form, trace.impure_calls)
        assert not trace.c_calls, (form, trace.c_calls)
        assert set(trace.homes) <= {"~"}, (form, trace.homes)
        assert set(trace.home_reads) <= _HOME_VARIABLES, (form, trace.home_reads)
        assert not trace.other_reads, (form, trace.other_reads)


@pytest.mark.parametrize("command", ["ssh devbox uptime", "rm -rf /", "cat ~bob/x"])
def test_the_trace_sees_a_judgement_that_reads_outside_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """The control: these judgements reach a host reader and the clock, an audit
    emitter, and another user's home, so a trace that saw nothing fails here."""
    _pin_home(tmp_path, monkeypatch)
    _verdict, trace = _traced(command, _every_rule())
    assert trace.impure_calls or trace.c_calls or set(trace.homes) - {"~"}, command
