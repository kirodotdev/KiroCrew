"""Split a test runner's argv into batches that fit the platform's command-line limits.

``scripts/run_scoped_tests.py`` hands every selected test file to its runner as an
explicit argument, and ``scripts/local-gate.py`` runs the same batches; this module
says where one batch ends. It uses the standard library only and imports nothing
from the runner, which imports it at load time, for the reason
``run_scoped_tests_facades.py`` gives.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

# Windows caps a CreateProcess command line at 32,767 characters; a related set
# for a widely-referenced module (1,045 files for `session.py`, ~36K chars of
# argv) blows through it and the gate dies with WinError 206 before pytest
# starts. POSIX ARG_MAX is ~2MB and never hits this, but the gate has to work on
# a Windows checkout too, so every runner invocation is split into batches whose
# joined argv stays under this bound. The margin below 32,767 covers the
# per-argument quoting Windows adds that a plain `" ".join` does not see.
ARGV_CHAR_LIMIT = 24_000

# 32,767 is the CreateProcess ceiling, and the backend runner (`sys.executable
# -m pytest`) is launched that way -- but a Node launcher can resolve to a
# batch-file shim on a Windows checkout (`npm.cmd`, or a version manager's
# `node.cmd`). A `.cmd`/`.bat` shim is run THROUGH cmd.exe, whose command line is
# capped at ~8,191 chars, far below CreateProcess's. A batch sized by
# ARGV_CHAR_LIMIT (24,000) sails under CreateProcess but blows through cmd.exe,
# so the whole selected set lands in one argv and the gate dies with "The
# command line is too long." before Vitest even starts (#22727). When the
# resolved launcher is such a shim the batch budget drops to this cmd-safe bound
# -- the complete selected set and its order are kept, just split into more,
# smaller batches. The margin below 8,191 covers the per-argument quoting cmd.exe
# adds that a plain `" ".join` does not see, same reasoning as ARGV_CHAR_LIMIT.
CMD_ARGV_CHAR_LIMIT = 7_000

# Launcher suffixes that route a command line through cmd.exe rather than being
# executed directly by CreateProcess. Lower-cased for a case-insensitive match,
# because Windows paths are case-insensitive (`NPX.CMD` is the same shim).
_CMD_SHIM_SUFFIXES = (".cmd", ".bat")


def _launcher_through_cmd(launcher: str) -> bool:
    """True when ``launcher`` is a cmd.exe batch shim (``*.cmd`` / ``*.bat``)."""
    return Path(launcher).suffix.lower() in _CMD_SHIM_SUFFIXES


def argv_batches(
    build: Callable[[list[str] | None], list[str]],
    targets: list[str],
    limit: int = ARGV_CHAR_LIMIT,
) -> list[list[str]]:
    """Split ``targets`` into runner argvs whose joined length stays under ``limit``.

    Order is preserved and every target lands in exactly one batch. Each batch
    goes through ``build`` (and so through ``validated_targets``) once; the
    fixed cost of the argv is measured from one real build rather than guessed,
    so a change to the runner's flags cannot silently push a batch over the
    limit.

    The ``limit`` is further clamped to :data:`CMD_ARGV_CHAR_LIMIT` when the
    resolved launcher is a cmd.exe batch shim (a Windows ``npx.cmd`` / ``npm.cmd``),
    because that launcher's command line is bounded by cmd.exe's ~8,191, not by
    CreateProcess's 32,767. The clamp is driven by the launcher the ``build``
    callable actually resolved, so a POSIX checkout (bare ``npx``) and the
    backend runner (``sys.executable``) are untouched (#22727).
    """
    if not targets:
        return []
    probe = build([targets[0]])
    if probe and _launcher_through_cmd(probe[0]):
        limit = min(limit, CMD_ARGV_CHAR_LIMIT)
    fixed = len(" ".join(probe)) - len(targets[0])
    batches: list[list[str]] = []
    current: list[str] = []
    length = fixed
    for target in targets:
        cost = len(target) + 1
        if current and length + cost > limit:
            batches.append(current)
            current = []
            length = fixed
        current.append(target)
        length += cost
    if current:
        batches.append(current)
    return [build(batch) for batch in batches]
