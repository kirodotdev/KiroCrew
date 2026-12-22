"""Once started, the front and the sidecar keep their procfs environment from a worker.

The front keeps ``SMC_CONTROL_SECRET`` and the task role, and the sidecar keeps the task
role; the backend's environment, which the model worker inherits, leaves both out. The
worker runs under the same uid with no PID namespace, and an exec sets the dumpable flag
again whatever the supervisor did about its own, so each of the two clears its own flag
at the start of its ``main``, before it reads its settings (``container.common.dumpable``).

The second test starts the REAL front and sidecar through the supervisor's own starters,
with marker values for both, and reads their ``/proc/<pid>/environ`` from a same-uid
process started with the backend's environment.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import signal
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from container import common
from container.front import __main__ as front_main
from container.sidecar import __main__ as sidecar_main
from container.sidecar import generation as generation_mod
from container.supervisor import __main__ as entry
from container.supervisor import backend as backend_mod

from kiro_crew.platform_compat import effective_uid
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

from ._settings_helper import make_settings
from .test_supervisor_fakes import free_port


class _SettingsRead(Exception):
    """Stops an entry point at its settings read, so nothing after it runs."""


@pytest.mark.parametrize("main", [front_main.main, sidecar_main.main], ids=["front", "sidecar"])
def test_each_entry_point_clears_its_dumpable_flag_before_it_reads_its_settings(main, monkeypatch):
    events: list[object] = []

    class _Libc:
        def prctl(self, *args):
            events.append(("prctl", args[:2]))
            return 0

    def _load():
        events.append("load")
        raise _SettingsRead

    # The libc stand-in keeps the real flag of this test process as it is.
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **kw: _Libc())
    monkeypatch.setattr(common, "load", _load)

    with pytest.raises(_SettingsRead):
        main()

    assert events == [("prctl", (4, 0)), "load"]


def test_each_child_is_started_without_the_value_only_the_other_reads(tmp_path, monkeypatch):
    started: dict[str, dict[str, str]] = {}
    monkeypatch.setattr(
        entry,
        "spawn_process_group",
        lambda name, argv, *, env=None: started.setdefault(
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


def _port_answers(port: int, child) -> bool:
    assert child.poll() is None, f"{child.name} exited ({child.returncode()}) before serving"
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _first_aws_call(stub: socket.socket, child):
    assert child.poll() is None, f"{child.name} exited ({child.returncode()}) before its first call"
    try:
        return stub.accept()[0]
    except BlockingIOError:
        return None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the dumpable flag is Linux's")
@pytest.mark.skipif(
    effective_uid() == 0, reason="root reads a non-dumpable process's /proc entries anyway"
)
def test_a_worker_reads_neither_value_from_the_front_or_the_sidecar(tmp_path, monkeypatch):
    marker = uuid.uuid4().hex
    secret = f"EXAMPLE-CONTROL-SECRET-{marker}"
    uri = f"/v2/credentials/EXAMPLE-URI-{marker}"
    settings = make_settings(tmp_path)
    port = free_port()
    # Takes the sidecar's first AWS call and never answers it: the call shows the sidecar
    # is past its start, and nothing leaves this host. Its placeholder keys only let the
    # client sign that call.
    stub = socket.socket()
    stub.bind(("127.0.0.1", 0))
    stub.listen(8)
    stub.setblocking(False)
    for name, value in {
        backend_mod.ENV_CONTROL_SECRET: secret,
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": uri,
        "SMC_DATA_HOME": str(settings.data_home),
        "SMC_CONFIG_DIR": str(settings.config_dir),
        "SMC_BACKEND_RUN_DIR": str(settings.backend_run_dir),
        "SMC_FRONT_PORT": str(port),
        "SMC_FRONT_BIND": "127.0.0.1",
        "SMC_SINGLE_PRINCIPAL": "1",
        "SMC_CREW_NAME": settings.crew_name,
        "SMC_BACKUP_BUCKET": str(settings.backup_bucket),
        "AWS_ENDPOINT_URL": f"http://127.0.0.1:{stub.getsockname()[1]}",
        # The client reads its region from AWS_DEFAULT_REGION; a task carries both.
        "AWS_REGION": "us-east-1",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_EC2_METADATA_DISABLED": "true",
        # The image's import root, which `python -m container.front` needs.
        "PYTHONPATH": str(Path(entry.__file__).resolve().parents[2]),
    }.items():
        monkeypatch.setenv(name, value)

    with contextlib.ExitStack() as stack:
        stack.callback(stub.close)
        front = entry._start_front(settings)
        stack.callback(front.terminate, 0)
        sidecar = entry._start_sidecar(settings)
        assert sidecar is not None
        stack.callback(sidecar.terminate, 0)
        stack.callback(wait_until(lambda: _first_aws_call(stub, sidecar)).close)
        # Held at that call, so its request timeout cannot end it while the reader runs.
        sidecar.leader.send_signal(signal.SIGSTOP)
        wait_until(lambda: _port_answers(port, front))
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
