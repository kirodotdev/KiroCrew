"""The front and the sidecar keep their procfs environment from a worker.

The front keeps ``SMC_CONTROL_SECRET`` and the task role, and the sidecar keeps the task
role; the backend's environment, which the model worker inherits, leaves both out. The
worker runs under the same uid with no PID namespace, and an exec sets the dumpable flag
again whatever the supervisor did about its own, so each of the two clears its own flag
at the start of its ``main``, then waits for the supervisor's go, sent once the backend
is ready, before it reads its settings (``container.common.dumpable``).

The last test starts the REAL front and sidecar through the supervisor's own starters,
with marker values for both, waits as the supervisor does before it starts the backend,
and reads their ``/proc/<pid>/environ`` from a same-uid process started with the
backend's environment.
"""

from __future__ import annotations

import contextlib
import ctypes
import io
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from container import common
from container.common import dumpable
from container.front import __main__ as front_main
from container.sidecar import __main__ as sidecar_main
from container.sidecar import generation as generation_mod
from container.supervisor import __main__ as entry
from container.supervisor import backend as backend_mod

from kiro_crew.platform_compat import effective_uid
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

from ._settings_helper import make_settings


class _SettingsRead(Exception):
    """Stops an entry point at its settings read, so nothing after it runs."""


class _Libc:
    """A libc whose ``prctl`` succeeds without touching this test process's flag."""

    def prctl(self, *args):
        return 0


_ENTRY_POINTS = pytest.mark.parametrize(
    "module", [front_main, sidecar_main], ids=["front", "sidecar"]
)


@_ENTRY_POINTS
def test_each_entry_point_clears_its_flag_then_holds_before_it_reads_its_settings(
    module, monkeypatch
):
    events: list[object] = []

    class _RecordingLibc:
        def prctl(self, *args):
            events.append(("prctl", args[:2]))
            return 0

    def _hold():
        events.append("hold")
        return True

    def _load():
        events.append("load")
        raise _SettingsRead

    # The libc stand-in keeps the real flag of this test process as it is.
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **kw: _RecordingLibc())
    monkeypatch.setattr(module, "hold_until_started", _hold)
    monkeypatch.setattr(common, "load", _load)

    with pytest.raises(_SettingsRead):
        module.main()

    assert events == [("prctl", (4, 0)), "hold", "load"]


@_ENTRY_POINTS
def test_each_entry_point_ends_without_reading_its_settings_when_no_go_comes(module, monkeypatch):
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **kw: _Libc())
    monkeypatch.setattr(module, "hold_until_started", lambda: False)
    monkeypatch.setattr(common, "load", lambda: pytest.fail("read its settings with no go"))

    assert module.main() in (None, 0)


def test_the_hold_reads_the_start_byte_then_ends_on_the_go_or_on_end_of_file():
    assert dumpable.hold_until_started(io.BytesIO(b"\n\n")) is True
    assert dumpable.hold_until_started(io.BytesIO(b"\n")) is False
    assert dumpable.hold_until_started(io.BytesIO(b"")) is False


class _PipedChild:
    """A started child on a real stdin pipe. Each ``poll`` plays one step of the child:
    it reads the first byte if *reads*, and otherwise reports it exited with code 3."""

    name = "front"

    def __init__(self, stack: contextlib.ExitStack, *, reads: bool) -> None:
        read_fd, write_fd = os.pipe()
        self._read = stack.enter_context(os.fdopen(read_fd, "rb", buffering=0))
        self.leader = SimpleNamespace(stdin=stack.enter_context(os.fdopen(write_fd, "wb")))
        self._reads = reads
        self.read: list[bytes] = []

    def poll(self) -> int | None:
        if not self._reads:
            return 3
        self.read.append(self._read.read(1))
        return None

    def returncode(self) -> int | None:
        return None if self._reads else 3


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the image runs on Linux")
def test_the_backend_waits_until_each_child_has_read_its_first_byte():
    with contextlib.ExitStack() as stack:
        child = _PipedChild(stack, reads=True)

        entry._wait_until_non_dumpable([child])

        assert child.read == [b"\n"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the image runs on Linux")
def test_a_child_that_exits_before_it_reads_its_first_byte_fails_the_start():
    with contextlib.ExitStack() as stack:
        with pytest.raises(RuntimeError, match="exited \\(code 3\\) before it cleared"):
            entry._wait_until_non_dumpable([_PipedChild(stack, reads=False)])


def test_the_go_is_one_byte_and_then_end_of_file():
    with contextlib.ExitStack() as stack:
        child = _PipedChild(stack, reads=True)

        entry._let_start(child)

        assert child._read.read() == b"\n"


def test_a_go_to_a_child_that_is_gone_raises_for_the_abort_path():
    with contextlib.ExitStack() as stack:
        child = _PipedChild(stack, reads=True)
        child._read.close()

        with pytest.raises(BrokenPipeError):
            entry._let_start(child)


def test_each_child_is_started_without_the_value_only_the_other_reads(tmp_path, monkeypatch):
    started: dict[str, dict[str, str]] = {}
    monkeypatch.setattr(
        entry,
        "spawn_process_group",
        lambda name, argv, *, env=None, **_kw: started.setdefault(
            name, dict(os.environ) if env is None else env
        ),
    )
    for name, value in {
        backend_mod.ENV_CONTROL_SECRET: "EXAMPLE-CONTROL-SECRET",
        generation_mod.ENV_CLAIMED_INCARNATION: "EXAMPLE-INCARNATION",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": "/v2/credentials/EXAMPLE-URI",
    }.items():
        monkeypatch.setenv(name, value)

    entry._start_front(make_settings(tmp_path))
    entry._start_sidecar(make_settings(tmp_path))

    front, sidecar = started["front"], started["sidecar"]
    assert front[backend_mod.ENV_CONTROL_SECRET] == "EXAMPLE-CONTROL-SECRET"
    # Compared as key sets, so a failure prints names and never this process's values.
    assert generation_mod.ENV_CLAIMED_INCARNATION not in set(front)
    assert backend_mod.ENV_CONTROL_SECRET not in set(sidecar)
    assert sidecar[generation_mod.ENV_CLAIMED_INCARNATION] == "EXAMPLE-INCARNATION"
    for env in (front, sidecar):
        assert env["AWS_CONTAINER_CREDENTIALS_RELATIVE_URI"] == "/v2/credentials/EXAMPLE-URI"


# Run with the backend's environment. For each pid it names: "EACCES", or the marker
# values it read from that process's environ.
_READER = r"""
import json, sys
markers = sys.argv[1:3]
seen = {}
for pid in sys.argv[3:]:
    try:
        with open(f"/proc/{pid}/environ", "rb") as fh:
            data = fh.read()
    except PermissionError:
        seen[pid] = "EACCES"
        continue
    seen[pid] = [m for m in markers if m.encode() in data]
print(json.dumps(seen))
"""


def _stop_on_exit(stack, child):
    pipe = child.leader.stdin
    assert pipe is not None
    # Run last-first: close the pipe, then stop the child and wait for it.
    stack.callback(child.terminate, 0)
    stack.callback(pipe.close)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the dumpable flag is Linux's")
@pytest.mark.skipif(
    effective_uid() == 0, reason="root reads a non-dumpable process's /proc entries anyway"
)
def test_a_worker_started_with_the_backend_reads_neither_value_from_either_child(
    tmp_path, monkeypatch
):
    marker = uuid.uuid4().hex
    secret = f"EXAMPLE-CONTROL-SECRET-{marker}"
    uri = f"/v2/credentials/EXAMPLE-URI-{marker}"
    settings = make_settings(tmp_path)
    for name, value in {
        backend_mod.ENV_CONTROL_SECRET: secret,
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": uri,
        # The image's import root, which `python -m container.front` needs.
        "PYTHONPATH": str(Path(entry.__file__).resolve().parents[2]),
    }.items():
        monkeypatch.setenv(name, value)

    with contextlib.ExitStack() as stack:
        front = entry._start_front(settings)
        _stop_on_exit(stack, front)
        sidecar = entry._start_sidecar(settings)
        assert sidecar is not None
        _stop_on_exit(stack, sidecar)
        # The point at which the supervisor starts the backend. Both children are still
        # holding for their go, so neither has read its settings or touched the network.
        entry._wait_until_non_dumpable([front, sidecar])
        reader = subprocess.run(
            [sys.executable, "-c", _READER, secret, uri, str(front.pid), str(sidecar.pid)],
            env=backend_mod.build_backend_env(settings),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    assert json.loads(reader.stdout) == {str(front.pid): "EACCES", str(sidecar.pid): "EACCES"}
