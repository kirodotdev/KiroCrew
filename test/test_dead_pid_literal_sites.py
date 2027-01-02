"""A sandbox sweep test must not name an artifact after a PID a live process can own.

``cleanup_stale_sandbox_profiles`` parses the PID out of each artifact name and keeps
the file while ``platform_compat.pid_exists`` says that PID runs. A test that plants a
"dead gateway's" file under a number that merely looks unused depends on the host: on
a busy Linux runner PID 99999 was a thread of another process, ``os.kill(99999, 0)``
and ``/proc/99999`` both accept a thread id, and the sweep rightly kept the file.

So a planted artifact takes its PID from ``pid_lifecycle_helpers.reaped_pid()`` when
the real probe must read it dead, or from ``UNALLOCATABLE_PID`` when the probe is
stubbed. The rule is unconditional, like ``semgrep/mock-pid-allocatable.yaml``:
whether a given test stubs the probe is not decidable from its own file.

Candidates are narrowed by a NAME, the sweep's function name; within a candidate every
string is read, so a value spelled with escapes or adjacent literals is still parsed.
"""

from __future__ import annotations

import ast
import re
import sys
import textwrap
import unicodedata
from functools import lru_cache
from pathlib import Path

import pytest
import source_corpus
from pid_lifecycle_helpers import reaped_pid

from kiro_crew import platform_compat, sandbox, sandbox_run_dir
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.xdist_group(name="tree_scan_dead_pid_literal_sites")

#: ``PID_MAX_LIMIT`` in the Linux kernel's ``include/linux/threads.h`` (2**22 on 64-bit),
#: the most ``/proc/sys/kernel/pid_max`` accepts. macOS PIDs stay below 100000.
LINUX_PID_MAX_LIMIT = 4_194_304
#: Windows hands out PIDs that are multiples of 4 in a 32-bit DWORD
#: (``kiro_crew.testing.ids.unallocatable_pids`` relies on the same fact).
WINDOWS_PID_LIMIT = 2**32

SWEEP_NAME = sandbox.cleanup_stale_sandbox_profiles.__name__
SWEEP_PREFIXES = tuple(
    sorted({*sandbox_run_dir._RUN_DIR_ARTIFACTS, *sandbox_run_dir._PI_GATE_DIR_ARTIFACTS})
)
THIS_FILE = Path(__file__).name
_ARTIFACT = re.compile(r"(?:^|[/\\])(?:" + "|".join(map(re.escape, SWEEP_PREFIXES)) + r")(\d+)")


def can_be_live(pid: int) -> bool:
    """Whether some supported platform can hand *pid* to a running process."""
    if 1 <= pid <= LINUX_PID_MAX_LIMIT:
        return True
    return 0 < pid < WINDOWS_PID_LIMIT and pid % 4 == 0


def sites_in(source: str, rel: str) -> list[tuple[str, int, int]]:
    """``(rel, line, pid)`` for every sweep artifact name in *source* with a live-able PID."""
    if SWEEP_NAME not in unicodedata.normalize("NFKC", source):
        return []
    found: list[tuple[str, int, int]] = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        for match in _ARTIFACT.finditer(node.value):
            digits = match.group(1)
            # The sweep skips a zero-padded segment, so it never probes one.
            if not digits.startswith("0") and can_be_live(int(digits)):
                found.append((rel, node.lineno, int(digits)))
    return found


def _is_test_module(rel: str) -> bool:
    if rel.startswith("test/"):
        return True
    return rel.startswith("src/kiro_crew/apps/builtins/") and "/tests/" in rel


@lru_cache(maxsize=1)
def tree_sites() -> tuple[tuple[str, int, int], ...]:
    root = source_corpus.repo_root()
    found: list[tuple[str, int, int]] = []
    with source_corpus.untraced():
        for path in source_corpus.repo_files_named(".py"):
            rel = path.relative_to(root).as_posix()
            # This module's planted sources are violations on purpose.
            if not _is_test_module(rel) or path.name == THIS_FILE:
                continue
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            try:
                found.extend(sites_in(source, rel))
            except SyntaxError:
                continue
    return tuple(found)


def test_no_sweep_test_names_an_artifact_after_a_pid_a_live_process_can_own() -> None:
    offenders = [f"{rel}:{line} pid {pid}" for rel, line, pid in tree_sites()]
    assert not offenders, (
        "these sweep tests plant an artifact under a PID some supported platform can hand "
        "to a live process (or a thread). Use pid_lifecycle_helpers.reaped_pid() when the "
        "real probe must read it dead, or UNALLOCATABLE_PID when the probe is stubbed:\n"
        + "\n".join(offenders)
    )


def test_the_scan_reads_the_sweep_tests_of_the_tree() -> None:
    """A scan that matched no file would pass while reading nothing."""
    root = source_corpus.repo_root()
    readers = [
        p
        for p in source_corpus.repo_files_named(".py")
        if _is_test_module(p.relative_to(root).as_posix())
        and SWEEP_NAME in p.read_text(encoding="utf-8")
    ]
    assert len(readers) >= 3


_PLANTED = textwrap.dedent("""\
    from kiro_crew.sandbox import cleanup_stale_sandbox_profiles

    def test_sweep(run_dir):
        (run_dir / "kirocrew_pi_gate_99999_abc.sh").write_text("x")
        (run_dir / "kirocrew_pi_gate_" "424242.ts").write_text("x")
        (run_dir / "kirocrew_sandbox_\\x34242_abc.py").write_text("x")
        stale = "/srv/shared files/run/kirocrew_dsh_gate_2000000000.mjs"
""")


def test_the_scan_flags_each_planted_shape() -> None:
    lines = [(line, pid) for _rel, line, pid in sites_in(_PLANTED, "planted.py")]
    assert sorted(lines) == [(4, 99999), (5, 424242), (6, 4242), (7, 2_000_000_000)]


def test_the_scan_leaves_a_pid_no_live_process_can_own_alone() -> None:
    source = textwrap.dedent(f"""\
        import os
        from kiro_crew.sandbox import cleanup_stale_sandbox_profiles

        def test_ok(run_dir, dead):
            (run_dir / f"kirocrew_pi_gate_{{dead}}_abc.sh").write_text("x")
            (run_dir / f"kirocrew_pi_gate_{{os.getpid()}}.ts").write_text("x")
            (run_dir / "kirocrew_sandbox_{UNALLOCATABLE_PID}_abc.py").write_text("x")
            (run_dir / "kirocrew_sandbox_4194305_abc.py").write_text("x")
            (run_dir / "kirocrew_sandbox_04242_abc.py").write_text("x")
            (run_dir / "not_kirocrew_sandbox_4242_abc.py").write_text("x")
    """)
    assert sites_in(source, "ok.py") == []


def test_an_artifact_name_outside_a_sweep_test_is_not_read() -> None:
    assert sites_in('NAME = "kirocrew_sandbox_4242_abc.py"\n', "other.py") == []


@pytest.mark.parametrize(
    ("pid", "live"),
    [
        (99999, True),
        (LINUX_PID_MAX_LIMIT, True),
        (LINUX_PID_MAX_LIMIT + 1, False),
        (2_000_000_000, True),
        (99_999_999, False),
        (UNALLOCATABLE_PID, False),
        (1, True),
        (0, False),
    ],
)
def test_the_platform_ceilings(pid: int, live: bool) -> None:
    assert can_be_live(pid) is live


@pytest.mark.skipif(sys.platform == "win32", reason="Windows may reuse a freed PID at once")
def test_a_reaped_pid_reads_dead() -> None:
    assert platform_compat.pid_exists(reaped_pid()) is False
