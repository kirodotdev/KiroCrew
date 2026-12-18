"""An OOM kill inside an agent scope takes one process, not the whole scope.

The user manager's ``DefaultOOMPolicy`` is ``stop``: once the kernel kills a process
for breaching the scope's ``MemoryMax``, systemd stops every other process in that
scope too. One agent runtime serves several sessions from one scope, so a test that
an agent started and that grew without bound took the runtime and all its sessions
with it. ``cgroup_scope_argv`` therefore passes ``OOMPolicy=continue``, but only once
``probe_scope_oom_policy`` has shown systemd takes it: a systemd that predates the
property for scopes refuses it and the spawn would never start.

The last test drives a real user manager. It is opt-in (``KIROCREW_SCOPE_OOM_REAL=1``):
it starts one scope from the shared builder with a 32 MiB ceiling, in which a shell
runs a child that allocates until the kernel kills it, then checks that the shell
outlived the kill. Running this module as a script runs that exercise alone.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from unittest.mock import MagicMock, patch

import pytest
import sandbox_argv_helpers

from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.usefixtures("systemd_run_resolvable")

systemd_run_resolvable = sandbox_argv_helpers.systemd_run_resolvable

REAL_SCOPE_ENV = "KIROCREW_SCOPE_OOM_REAL"


def _wrap(argv: list[str], *, cpu: bool = True) -> list[str]:
    import kiro_crew.sandbox as sb

    sb._CGROUP_SCOPE_PROBE = None
    sb._CGROUP_WARNED = False
    with (
        patch("kiro_crew.sandbox._probe_cgroup_scope", return_value=(True, "ok")),
        patch("kiro_crew.sandbox._cgroup_limits_from_config", return_value=(512, 4096, 50, 150)),
        patch("kiro_crew.sandbox._cpu_controller_delegated", return_value=cpu),
        patch("kiro_crew.sandbox._reconcile_slice_memory_high_off_thread"),
    ):
        return sb.cgroup_scope_argv(argv)


def _properties(argv: list[str]) -> list[str]:
    """Every ``-p`` value before the ``--`` that ends systemd-run's own options."""
    options = argv[1 : argv.index("--")]
    return [options[i + 1] for i, opt in enumerate(options) if opt == "-p"]


def _oom(argv: list[str]) -> list[str]:
    return [p for p in _properties(argv) if p.startswith("OOMPolicy=")]


@pytest.mark.parametrize("cpu", [True, False])
def test_a_scope_continues_after_an_oom_kill_where_systemd_takes_it(monkeypatch, cpu) -> None:
    import kiro_crew.sandbox as sb

    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", True)
    out = _wrap(["kiro-cli", "acp"], cpu=cpu)
    assert _oom(out) == ["OOMPolicy=continue"]
    assert out[out.index("--") + 1 :] == ["kiro-cli", "acp"]
    assert _oom(sb.name_scope_unit(out, "abc123")) == ["OOMPolicy=continue"]


def test_a_systemd_without_the_property_gets_none(monkeypatch) -> None:
    import kiro_crew.sandbox as sb

    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", False)
    thread = MagicMock()
    with patch("kiro_crew.sandbox.threading.Thread", thread):
        assert _oom(_wrap(["kiro-cli", "acp"])) == []
    thread.assert_not_called()


def test_an_unanswered_probe_leaves_it_out_and_asks_once_per_window(monkeypatch) -> None:
    import kiro_crew.sandbox as sb

    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", None)
    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_PROBED_AT", None)
    thread = MagicMock()
    with patch("kiro_crew.sandbox.threading.Thread", thread):
        assert _oom(_wrap(["kiro-cli", "acp"])) == []
        assert _oom(_wrap(["kiro-cli", "acp"])) == []
    assert thread.call_count == 1
    assert thread.call_args.kwargs["target"] is sb.probe_scope_oom_policy
    thread.return_value.start.assert_called_once_with()


def _probe(monkeypatch, *, rc: int = 0, stderr: str = "", raises: Exception | None = None):
    import kiro_crew.sandbox as sb

    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", None)
    run = MagicMock(
        side_effect=raises,
        return_value=subprocess.CompletedProcess([], rc, stdout="", stderr=stderr),
    )
    with (
        patch(
            "kiro_crew.platform_compat.trusted_system_bin", side_effect=lambda n: f"/usr/bin/{n}"
        ),
        patch("kiro_crew.sandbox.subprocess.run", run),
    ):
        return sb.probe_scope_oom_policy(), run


@pytest.mark.parametrize(
    ("rc", "stderr", "raises", "want"),
    [
        (0, "", None, True),
        (1, "Unknown assignment: OOMPolicy=continue", None, False),
        (1, "Cannot set property OOMPolicy, or unknown property.", None, False),
        (1, "Failed to connect to bus: No such file or directory", None, None),
        (0, "", subprocess.TimeoutExpired("systemd-run", 10), None),
    ],
)
def test_the_probe_tells_a_refusal_from_a_failure(monkeypatch, rc, stderr, raises, want) -> None:
    import kiro_crew.sandbox as sb

    got, run = _probe(monkeypatch, rc=rc, stderr=stderr, raises=raises)
    assert got is want
    assert sb._SCOPE_OOM_POLICY_OK is want
    argv = run.call_args.args[0]
    assert argv[:3] == ["/usr/bin/systemd-run", "--user", "--scope"]
    assert "OOMPolicy=continue" in argv and argv[-1] == "/usr/bin/true"


def test_an_answered_probe_does_not_run_again(monkeypatch) -> None:
    import kiro_crew.sandbox as sb

    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", True)
    with patch("kiro_crew.sandbox.subprocess.run") as run:
        assert sb.probe_scope_oom_policy() is True
    run.assert_not_called()


def _real_skip_reason(*, opted_in: bool = False) -> str | None:
    if not opted_in and os.environ.get(REAL_SCOPE_ENV) != "1":
        return f"opt-in real-manager exercise; set {REAL_SCOPE_ENV}=1"
    if sys.platform != "linux":
        return "not Linux"
    if shutil.which("systemctl") is None:
        return "systemctl not found"
    probe = subprocess.run(
        ["systemctl", "--user", "is-system-running"],
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        **UTF8_TEXT,
    )
    if probe.stdout.strip() in {"", "offline", "unknown"}:
        return f"user manager unreachable: {probe.stderr.strip()[:200] or probe.stdout.strip()}"
    return None


def run_real_oom_exercise(cwd: str) -> str:
    """Run a shell in a real 32 MiB scope whose child the kernel OOM-kills; return its output.

    The per-test floor pins the probe's answer to False, so this asks the real manager
    first. The argv is the shared builder's own, with its ``--slice`` dropped (so the
    scope lands in the manager's default slice) and a 32 MiB ``MemoryMax`` appended. The
    shell waits for the child and then prints the child's exit status and the scope's
    ``oom_kill`` count, so the output is empty when systemd stopped the shell along with
    the child.
    """
    import kiro_crew.sandbox as sb

    sb._CGROUP_SCOPE_PROBE = None
    sb._SCOPE_OOM_POLICY_OK = None
    assert sb.probe_scope_oom_policy() is True, "systemd here does not take OOMPolicy= on a scope"
    hog = "a = []\nwhile True: a.append(bytearray(1 << 20))\n"
    script = (
        'cg=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup); "$0" -c "$1"; rc=$?; '
        'echo "survived rc=$rc $(grep ^oom_kill "$cg/memory.events")"'
    )
    with patch("kiro_crew.sandbox._reconcile_slice_memory_high_off_thread"):
        wrapped = sb.cgroup_scope_argv(["sh", "-c", script, sys.executable, hog])
    argv = sb.name_scope_unit(wrapped, f"oomtest{uuid.uuid4().hex[:10]}")
    assert "--" in argv, "the host did not wrap: no scope to observe"
    assert "OOMPolicy=continue" in _properties(argv)
    at = argv.index("--")
    options = [a for a in argv[:at] if not a.startswith("--slice=")]
    argv = [*options, "-p", "MemoryMax=32M", "-p", "MemoryHigh=infinity", *argv[at:]]
    return subprocess.run(
        argv, cwd=cwd, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS, **UTF8_TEXT
    ).stdout.strip()


_REAL_SKIP = _real_skip_reason()


@pytest.mark.skipif(_REAL_SKIP is not None, reason=f"real manager test skipped: {_REAL_SKIP}")
@pytest.mark.usefixtures("real_user_session")
def test_real_oom_kill_leaves_the_rest_of_the_scope_running(tmp_path, monkeypatch) -> None:
    import kiro_crew.sandbox as sb

    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", None)
    out = run_real_oom_exercise(str(tmp_path))
    assert out.startswith("survived rc=137 oom_kill "), out
    assert int(out.rsplit(" ", 1)[1]) >= 1, out


if __name__ == "__main__":
    reason = _real_skip_reason(opted_in=True)
    if reason is not None:
        sys.exit(f"cannot run: {reason}")
    result = run_real_oom_exercise(tempfile.gettempdir())
    print(result)
    sys.exit(0 if result.startswith("survived rc=137") else 1)
