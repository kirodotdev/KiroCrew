"""Opt-in, payload-free pytest timing records; never changes test selection or outcomes."""

from __future__ import annotations

import ast
import json
import os
import platform
import re
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

_KEY = pytest.StashKey()
_PROPERTY = "kirocrew_ci_progress"
_CONSOLE_INTERVAL = 30.0
_COMPONENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,99}\Z")


def _cpu_times(path="/proc/stat"):
    """The host's stolen and total CPU ticks from Linux's ``/proc/stat``, or None.

    The first line's fields are user, nice, system, idle, iowait, irq, softirq,
    steal, then guest time, which ``user`` already counts, so the total is the
    first eight.
    """
    try:
        with open(path, encoding="ascii") as handle:
            fields = handle.readline().split()
        if len(fields) < 9 or fields[0] != "cpu":
            return None
        ticks = [int(value) for value in fields[1:9]]
    except (OSError, ValueError):
        return None
    return ticks[7], sum(ticks)


_WINDOWS_MEMORY = None


def _windows_memory_reader():
    """``(counters, read)`` for this process's memory on Windows, bound once per process.

    ``read()`` fills ``counters`` (a ``PROCESS_MEMORY_COUNTERS``) and answers whether
    ``K32GetProcessMemoryInfo`` succeeded. Built once, so a worker near its commit limit
    allocates nothing new per test to measure itself.
    """
    global _WINDOWS_MEMORY
    if _WINDOWS_MEMORY is None:
        import ctypes
        from ctypes import wintypes

        class _Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t)
                for name in (
                    "peak_working_set",
                    "working_set",
                    "peak_paged",
                    "paged",
                    "peak_nonpaged",
                    "nonpaged",
                    "commit",
                    "peak_commit",
                )
            ]

        kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        query = kernel32.K32GetProcessMemoryInfo
        query.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD]
        query.restype = wintypes.BOOL
        counters = _Counters(cb=ctypes.sizeof(_Counters))
        process = kernel32.GetCurrentProcess()
        pointer = ctypes.byref(counters)
        _WINDOWS_MEMORY = (counters, lambda: bool(query(process, pointer, counters.cb)))
    return _WINDOWS_MEMORY


def _footprint(statm="/proc/self/statm"):
    """This process's Python threads and resident memory in MiB, for a ``test_end`` record.

    A worker that dies near a shard's end leaves no name for what grew; these say
    which test it grew under. ``py_threads`` counts the threads Python knows of, not
    native ones a C extension starts. Linux reads ``statm``; Windows asks
    ``K32GetProcessMemoryInfo`` for the working set and the commit charge, which a
    thread's stack draws on. Anything unreadable is left out rather than failing.
    """
    fields = {"py_threads": threading.active_count()}
    try:
        if sys.platform == "win32":
            counters, read = _windows_memory_reader()
            if read():
                fields["rss_mb"] = counters.working_set >> 20
                fields["commit_mb"] = counters.commit >> 20
        else:
            with open(statm, encoding="ascii") as handle:
                pages = int(handle.read().split()[1])
            fields["rss_mb"] = (pages * os.sysconf("SC_PAGE_SIZE")) >> 20
    except (OSError, ValueError, IndexError, AttributeError, MemoryError):
        pass
    return fields


def _cpu_model(cpuinfo="/proc/cpuinfo"):
    """The CPU's name, at most 100 printable ASCII characters; never runs a process."""
    name = ""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            ) as key:
                name = str(winreg.QueryValueEx(key, "ProcessorNameString")[0])
        except OSError:
            name = platform.processor()  # PROCESSOR_IDENTIFIER on Windows
    else:
        try:
            with open(cpuinfo, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    key, sep, value = line.partition(":")
                    if sep and key.strip() == "model name":
                        name = value
                        break
        except OSError:
            pass
    name = " ".join("".join(c for c in name if " " <= c <= "~").split())[:100]
    return name or platform.machine() or "unknown"


def _usable_cpus():
    """The cores this process may run on, as ``nproc`` counts them."""
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 0


def pytest_addoption(parser):
    parser.addoption("--ci-progress-dir", default=None, help="Opt in to CI timing JSONL files")


def pytest_configure(config):
    directory = config.getoption("ci_progress_dir")
    if directory:
        recorder = Progress(config, Path(directory))
        config.stash[_KEY] = recorder
        config.pluginmanager.register(recorder, "ci-progress-recorder")


def pytest_unconfigure(config):
    recorder = config.stash.get(_KEY, None)
    if recorder is not None:
        recorder.close()


class Progress:
    def __init__(self, config, directory):
        self.config = config
        self.root = Path(config.rootpath).resolve()
        self.worker = getattr(config, "workerinput", {}).get("workerid", "controller")
        if not re.fullmatch(r"gw[0-9]+|controller", self.worker):
            self.worker = "worker"
        self.controller = not hasattr(config, "workerinput") and bool(
            getattr(config.option, "numprocesses", 0)
        )
        self.sources = {}
        self.identities = {}
        self.started = time.perf_counter()
        # Steal is counted from here, so the controller's share covers the whole run.
        self.cpu_ticks = _cpu_times() if sys.platform == "linux" else None
        self.console_at = self.started - _CONSOLE_INTERVAL
        self.slowest = None
        self.last_completed = None
        self.collection_started = self.started
        self.stream = None
        self.console = config.pluginmanager.getplugin("terminalreporter")
        # A UUID per recorder also separates repeated pytest.main calls in one PID.
        self.run = f"{self.worker}-{os.getpid()}-{uuid.uuid4().hex}"
        if not self.controller:
            try:
                directory.mkdir(parents=True, exist_ok=True)
                self.stream = (directory / f"{self.run}.jsonl").open("x", encoding="utf-8")
            except OSError:
                self.notice({"event": "unavailable"})

    def notice(self, record):
        # TerminalReporter is not registered yet during pytest_configure.
        reporter = self.console or self.config.pluginmanager.getplugin("terminalreporter")
        if reporter is not None:
            try:
                reporter.write_line("CI_PROGRESS " + json.dumps(record, separators=(",", ":")))
                reporter._tw.flush()
            except OSError:
                pass

    def emit(self, event, **fields):
        record = {"event": event, "time": round(time.time(), 6), **fields}
        if self.stream is not None:
            try:
                self.stream.write(json.dumps(record, separators=(",", ":")) + "\n")
                self.stream.flush()  # Survives process cancellation, not a machine/power loss.
            except OSError:
                self.close()
        return record

    def close(self):
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass

    def source_identity(self, item, ordinal):
        """Use source declarations, not nodeid/name/originalname or parameter values."""
        module = item.getparent(pytest.Module)
        identity = {"case": ordinal, "test": "dynamic"}
        if module is None:
            return identity
        path = module.path
        if path not in self.sources:
            declarations = {}
            relative = None
            try:
                resolved = path.resolve()
                parts = resolved.relative_to(self.root).parts
                if len(parts) <= 16 and all(_COMPONENT.fullmatch(p) for p in parts[:-1]):
                    if resolved.suffix == ".py" and _COMPONENT.fullmatch(resolved.stem):
                        relative = "/".join(parts)
                        tree = ast.parse(resolved.read_text(encoding="utf-8-sig"))

                        def visit(body, classes=()):
                            for node in body:
                                if isinstance(node, ast.ClassDef):
                                    visit(node.body, (*classes, node.name))
                                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                                    names = (*classes, node.name)
                                    if all(_COMPONENT.fullmatch(n) for n in names):
                                        line = min(
                                            [node.lineno] + [d.lineno for d in node.decorator_list]
                                        )
                                        declarations[line - 1] = "::".join(names)[:300]

                        visit(tree.body)
            except (OSError, ValueError, SyntaxError, UnicodeError, RecursionError):
                pass
            self.sources[path] = relative, declarations
        relative, declarations = self.sources[path]
        if relative is not None:
            identity["module"] = relative
            # Only the numeric source line is read from pytest's dynamic location.
            line = item.location[1]
            identity["line"] = line + 1
            identity["test"] = declarations.get(line, "dynamic")
        return identity

    def pytest_sessionstart(self, session):
        # Before collection, so a run killed at its time limit still names its machine.
        machine = {"cpu_model": _cpu_model(), "cpus": _usable_cpus()}
        self.emit("machine", **machine)
        if not hasattr(self.config, "workerinput"):
            self.notice({"event": "machine", **machine})

    def pytest_collection(self, session):
        self.collection_started = time.perf_counter()
        self.emit("collection_start", run=self.run)

    def pytest_collection_finish(self, session):
        elapsed = time.perf_counter() - self.collection_started
        for ordinal, item in enumerate(session.items):
            self.identities[item.nodeid] = self.source_identity(item, ordinal)
        self.emit("collection_end", selected=len(session.items), elapsed=elapsed, run=self.run)

    def pytest_runtest_logstart(self, nodeid, location):
        if not self.controller:
            self.emit("test_start", **self.identities.get(nodeid, {"test": "dynamic"}))

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        outcome = yield
        report = outcome.get_result()
        identity = self.identities.get(item.nodeid, {"test": "dynamic"})
        # xdist transports this safe metadata; never forward captured output or longrepr.
        setattr(report, _PROPERTY, {"run": self.run, **identity})

    def pytest_runtest_logreport(self, report):
        if report.when not in ("setup", "call", "teardown"):
            return
        identity = getattr(report, _PROPERTY, None)
        if identity is None:
            return
        record = dict(
            identity,
            phase=report.when,
            elapsed=round(max(0.0, report.duration), 6),
            outcome=(
                report.outcome if report.outcome in ("passed", "failed", "skipped") else "other"
            ),
        )
        if not self.controller:
            self.emit("phase_end", **record)
        if report.when == "teardown":
            self.last_completed = identity
        if self.slowest is None or record["elapsed"] > self.slowest["elapsed"]:
            self.slowest = record
        now = time.perf_counter()
        if not hasattr(self.config, "workerinput") and now - self.console_at >= _CONSOLE_INTERVAL:
            self.notice(
                {
                    "event": "progress",
                    "last_phase": record,
                    "last_completed": self.last_completed,
                    "slowest_phase": self.slowest,
                }
            )
            self.console_at, self.slowest = now, None

    def pytest_runtest_logfinish(self, nodeid, location):
        if not self.controller:
            identity = self.identities.get(nodeid, {"test": "dynamic"})
            self.emit("test_end", **identity, **_footprint())

    @staticmethod
    def worker_label(node):
        value = node.gateway.id
        return value if re.fullmatch(r"gw[0-9]+", value) else "worker"

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodeready(self, node):
        self.notice({"event": "worker_ready", "worker": self.worker_label(node)})

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, node, ids):
        self.notice(
            {"event": "worker_collected", "worker": self.worker_label(node), "selected": len(ids)}
        )

    def channel_fields(self):
        """On an xdist worker, whether its channel had stopped receiving.

        A worker's loop ends cleanly on a shutdown command or on its channel
        closing; this tells the two apart. The flag is private to execnet, which
        pyproject.toml pins beside pytest-xdist; a missing one records nothing
        rather than failing the run.
        """
        for plugin in self.config.pluginmanager.get_plugins():
            if type(plugin).__name__ == "WorkerInteractor":
                closed = getattr(plugin.channel, "_receiveclosed", None)
                return {} if closed is None else {"channel_closed": closed.is_set()}
        return {}

    def steal_fields(self):
        """The stolen part of the host's CPU time since this recorder started, on Linux.

        Stolen time is what the hypervisor gave to another tenant while a vCPU was
        ready to run. Unreadable counters record nothing rather than failing the run.
        """
        end = _cpu_times() if self.cpu_ticks is not None else None
        if end is not None:
            steal, total = (after - before for after, before in zip(end, self.cpu_ticks))
            if total > 0 and steal >= 0:
                return {"steal_share": round(steal / total, 4)}
        return {}

    def pytest_sessionfinish(self, session, exitstatus):
        end = {"exitstatus": int(exitstatus), **self.steal_fields()}
        self.emit("session_end", **end, **self.channel_fields())
        if not hasattr(self.config, "workerinput"):
            self.notice({"event": "session_end", **end})
        self.close()
