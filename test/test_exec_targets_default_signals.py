"""A program Kiro Crew execs starts with SIGPIPE and SIGXFSZ at their defaults.

CPython ignores both at startup, and an ignored signal stays ignored across
``exec``, so a Python process that execs its target without undoing it hands
the target ``SIGPIPE`` and ``SIGXFSZ`` ignored. Each case runs a target that
prints the ``SigIgn`` mask the kernel holds for it, because a Python target
would set both ignores again before it could look.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import _process_group_supervisor as supervisor
from kiro_crew import platform_compat
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(
        not platform_compat.IS_LINUX, reason="reads the kernel's ignore mask from /proc"
    ),
    pytest.mark.xdist_group(name="supervised_child_trees"),
]

_REPO_SRC = str(Path(__file__).resolve().parents[1] / "src")
_SUPERVISOR_CODE = Path(supervisor.__file__).read_text(encoding="utf-8")
_PROBE = (
    "#!/bin/sh\n"
    "while read -r key value; do\n"
    '  if [ "$key" = SigIgn: ]; then echo "$key $value"; fi\n'
    "done < /proc/self/status\n"
)
# Starts its command with SIGHUP and SIGINT ignored, as ``nohup`` and a backgrounding
# launcher hand them over.
_IGNORE_HUP_INT = "trap '' HUP INT; exec \"$@\""
_FALLBACK_CHILD = (
    "import argparse, sys\n"
    "from kiro_crew.mcp_gateway import stub_fallback\n"
    "stub_fallback.fallback_exec(argparse.Namespace(target_command=sys.argv[1],\n"
    "    target_args='', target_args_sep='\\x1f', env_file='', server='probe'))\n"
)


def _mask(*argv: str) -> set[int]:
    """Signal numbers the target ignores; runs in its own session, as every launcher does."""
    env = {**os.environ, "PYTHONPATH": _REPO_SRC, "KIROCREW_PROFILE": "standalone"}
    done = subprocess.run(  # noqa: S603 - fixed argv, test-local
        ["/bin/sh", "-c", _IGNORE_HUP_INT, "sh", *argv],
        capture_output=True,
        encoding="utf-8",
        timeout=default_timeout(),
        env=env,
        start_new_session=True,
        check=True,
    )
    bits = int(done.stdout.split()[1], 16)
    return {n for n in range(1, 65) if bits >> (n - 1) & 1}


@pytest.fixture
def probe(tmp_path: Path) -> str:
    path = tmp_path / "probe.sh"
    path.write_text(_PROBE)
    path.chmod(0o700)
    return str(path)


def _assert_defaults(ignored: set[int]) -> None:
    assert signal.SIGPIPE not in ignored
    assert signal.SIGXFSZ not in ignored
    assert {signal.SIGHUP, signal.SIGINT} <= ignored, "a deliberate ignore must survive"


@pytest.mark.parametrize("flags", [[], ["--reap-survivors"]], ids=["plain", "reap"])
def test_the_supervised_program_starts_with_default_sigpipe_and_sigxfsz(
    probe: str, flags: list[str]
) -> None:
    if flags and not supervisor.can_reap():
        pytest.skip("reaping needs Linux pidfd support")
    _assert_defaults(_mask(sys.executable, "-I", "-c", _SUPERVISOR_CODE, *flags, probe))


def test_the_fallback_target_starts_with_default_sigpipe_and_sigxfsz(probe: str) -> None:
    _assert_defaults(_mask(sys.executable, "-c", _FALLBACK_CHILD, probe))


def test_the_helper_sets_both_signals_to_their_defaults(monkeypatch) -> None:
    from kiro_crew import inherited_signal_ignores as module

    seen: list[tuple[int, object]] = []
    monkeypatch.setattr(module.signal, "signal", lambda sig, action: seen.append((sig, action)))
    module.default_interpreter_ignores()
    assert seen == [(signal.SIGPIPE, signal.SIG_DFL), (signal.SIGXFSZ, signal.SIG_DFL)]


def test_the_helper_does_nothing_where_handlers_cannot_be_set(monkeypatch) -> None:
    from kiro_crew import inherited_signal_ignores as module

    seen: list[int] = []
    monkeypatch.setattr(module, "_can_set_handlers", lambda: False)
    monkeypatch.setattr(module.signal, "signal", lambda sig, action: seen.append(sig))
    module.default_interpreter_ignores()
    assert seen == []
