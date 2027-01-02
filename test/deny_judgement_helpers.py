"""What the tests of the deny gate's answers share: the commands they ask about, the rows a
judgement writes to the security event log, and a trace of what a judgement reads.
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
from collections.abc import Callable
from typing import Any

from deny_gate_generated_commands import CORPUS, CommandGenerator

from kiro_crew.platform.security_authority import PolicyAuthority
from kiro_crew.security import is_denied

SEED = 20_270_101


def gate_commands(generated: int) -> list[str]:
    """The call-sharing corpus and *generated* lines after it."""
    return [*CORPUS["refused"], *CORPUS["allowed"], *CommandGenerator(SEED).lines(generated)]


class AuditRows:
    """Stands in for the security event log and keeps what the gate writes."""

    def __init__(self) -> None:
        self.rows: list[tuple[Any, ...]] = []

    def log(self, event: Any) -> None:
        meta = json.dumps(event.metadata, sort_keys=True, default=repr)
        self.rows.append((event.event_type, event.operation, event.outcome, event.resources, meta))

    def taken(self) -> list[tuple[Any, ...]]:
        rows, self.rows = self.rows, []
        return rows


def outcome(
    audit: AuditRows, command: str, denied: "list[str] | None", **arguments: Any
) -> tuple[Any, ...]:
    """All a caller or a reader of the audit trail can see of one ``is_denied`` call."""
    notes: dict[str, str] = {}
    verdict = is_denied(command, denied_regexes=denied, reason_notes=notes, **arguments)
    return verdict, notes, audit.taken()


#: The readers whose answer moves with the clock, DNS, a file or a context variable.
_IMPURE_READERS = {
    "kiro_crew.security.argv_floor": ("_own_host_names", "_resolved_host_verdict"),
    "kiro_crew.security.argv_floor_hosts": (
        "_own_host_names",
        "_resolved_host_verdict",
        "_hosts_file_verdict",
        "_resolve_own_host_names",
    ),
    "kiro_crew.security.hash_readings": ("hard_keys",),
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
#: What ``~`` stands for is read from these.
_HOME_VARIABLES = {"HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH"}
#: The file name of the import system's own frames.
_IMPORT_SYSTEM = "<frozen importlib._bootstrap"


def _impure_codes() -> dict[types.CodeType, str]:
    out = {PolicyAuthority.effective_patterns.__code__: "PolicyAuthority.effective_patterns"}
    for module_name, names in _IMPURE_READERS.items():
        module = importlib.import_module(module_name)
        for name in names:
            reader = getattr(module, name, None)
            assert callable(reader), f"{module_name}.{name} is gone: trace its successor"
            out[inspect.unwrap(reader).__code__] = f"{module_name}.{name}"
    return out


class OutsideReads:
    """What one judgement reads besides its arguments and the home ``~`` stands for.

    Fed by ``sys.setprofile`` events on this thread; ``seen`` counts each such read. What a module
    reads while it loads is not counted: it is not the judgement's input.
    """

    def __init__(self) -> None:
        self.seen: Counter[str] = Counter()
        self._impure = _impure_codes()
        self._expanding = 0
        self._importing = 0

    def __call__(self, frame: types.FrameType, event: str, arg: Any) -> None:
        if event in ("call", "return") and frame.f_code.co_filename.startswith(_IMPORT_SYSTEM):
            self._importing += 1 if event == "call" else -1
        elif self._importing:
            return
        elif event == "c_call":
            name = (getattr(arg, "__module__", None), getattr(arg, "__name__", None))
            if name in _IMPURE_C_CALLS:
                self.seen[".".join(map(str, name))] += 1
        elif event == "call":
            code = frame.f_code
            if code in self._impure:
                self.seen[self._impure[code]] += 1
            elif code in _EXPANDUSER:
                self._expanding += 1
                path = str(frame.f_locals.get("path")).replace("\\", "/")
                if path.split("/")[0] != "~":  # ``~name`` asks the password database
                    self.seen[f"expanduser({path!r})"] += 1
            elif code is _ENV_READ:
                key = frame.f_locals.get("key")
                if not self._expanding or key not in _HOME_VARIABLES:
                    self.seen[f"environ[{key!r}]"] += 1
        elif event == "return" and frame.f_code in _EXPANDUSER:
            self._expanding -= 1

    def of(self, judge: "Callable[[], str | None]") -> "tuple[str | None, dict[str, int]]":
        """*judge*'s verdict, and what that one call read."""
        self.seen.clear()
        # A finalizer the collector ran mid-judgement would be traced as the judgement's.
        collecting = gc.isenabled()
        gc.disable()
        profiler = sys.getprofile()  # a profiler the run started is put back after
        sys.setprofile(self)
        try:
            verdict = judge()
        finally:
            sys.setprofile(profiler)
            if collecting:
                gc.enable()
        return verdict, dict(self.seen)
