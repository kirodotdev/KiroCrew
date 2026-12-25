"""Name and place the files a spawn writes into the crew home's ``run/`` folder.

The launcher scripts, Seatbelt profiles and mask plans the argv builders write, the gate
artifacts beside them, and the folder they share. ``sandbox_artifact_sweep`` reclaims the
stale ones by the names listed here. One of the owners ``kiro_crew.sandbox`` is carved
into: every name here stays readable and patchable as ``kiro_crew.sandbox.<name>``.
"""

from __future__ import annotations

import logging
import os
import tempfile

from kiro_crew.config.paths import config_dir

# Logged under the sandbox's name, which operator log filters, level settings
# and the tests' caplog scopes key on.
logger = logging.getLogger("kiro_crew.sandbox")


# Launcher scripts and seatbelt profiles are read exactly once at child exec.
# Any file older than this threshold is garbage regardless of PID liveness.
_LAUNCHER_MAX_AGE_SECONDS = 3600

#: Artifact families the sweep reclaims, by filename prefix -> accepted
#: suffixes. Every family tags the writing process's PID after the prefix.
_SANDBOX_ARTIFACT_PREFIX = "kirocrew_sandbox_"
#: The two artifacts written under that prefix, each named once. Three readers depend on
#: these agreeing: the ``mkstemp`` calls that write them, the run-dir sweep's accepted
#: suffixes below, and ``session_pid``'s managed-agent gate, which imports both to tell
#: the Linux launcher apart from the macOS seatbelt profile sitting beside it under the
#: same prefix.
_LAUNCHER_SCRIPT_SUFFIX = ".py"
_SEATBELT_PROFILE_SUFFIX = ".sb"
#: The plan the Windows harness-mask launcher reads once, as it starts
#: (``sandbox_windows.mask_argv``).
_WINDOWS_MASK_PLAN_SUFFIX = ".json"
_PI_GATE_ARTIFACT_PREFIX = "kirocrew_pi_gate_"
# Named ONCE because two sweeps accept this family: the run dir still holds artifacts
# written before they moved, and the gate dir holds the current ones. Two spellings could
# drift and leave one of those directories unswept. ``.tmp`` is the mkstemp stage both pi
# artifacts pass through before publication. ``.json`` is the per-session MCP handoff
# (``kirocrew_pi_gate_<pid>_mcp_<nonce>.json``), removed once its session is established;
# the sweep reclaims one a dead gateway left behind.
_PI_GATE_ARTIFACT_SUFFIXES: tuple[str, ...] = (".sh", ".cmd", ".ts", ".tmp", ".json")
_RUN_DIR_ARTIFACTS: dict[str, tuple[str, ...]] = {
    _SANDBOX_ARTIFACT_PREFIX: (
        _SEATBELT_PROFILE_SUFFIX,
        _LAUNCHER_SCRIPT_SUFFIX,
        _WINDOWS_MASK_PLAN_SUFFIX,
    ),
    # The run sweep accepts pi artifacts as well as sandbox launchers.
    _PI_GATE_ARTIFACT_PREFIX: _PI_GATE_ARTIFACT_SUFFIXES,
}
# The DeepSeek Harness gate shares the pi-gate leaf: the sealed plugin
# (``kirocrew_dsh_gate_<pid>.mjs``), its per-launch patch
# (``kirocrew_dsh_gate_<pid>.patch.yml``) and the mkstemp stages both are
# renamed from (``kirocrew_dsh_gate_<pid>_*.tmp`` / ``kirocrew_dsh_patch_<pid>_*.tmp``).
# Like the pi artifacts they are written once per gateway process and reused, so
# the PID in the name is the owner's own and liveness, not age, decides staleness.
_DSH_GATE_ARTIFACT_PREFIX = "kirocrew_dsh_gate_"
_DSH_PATCH_ARTIFACT_PREFIX = "kirocrew_dsh_patch_"
_DSH_GATE_ARTIFACT_SUFFIXES: tuple[str, ...] = (".mjs", ".patch.yml", ".tmp")
_PI_GATE_DIR_ARTIFACTS: dict[str, tuple[str, ...]] = {
    _PI_GATE_ARTIFACT_PREFIX: _PI_GATE_ARTIFACT_SUFFIXES,
    _DSH_GATE_ARTIFACT_PREFIX: _DSH_GATE_ARTIFACT_SUFFIXES,
    _DSH_PATCH_ARTIFACT_PREFIX: (".tmp",),
}

# Legacy sandbox launcher directory (before migration to <config_dir>/run/).
_LEGACY_LAUNCHER_DIR = "/tmp"


def namespace_launcher_script_dir() -> str:
    """The directory :func:`namespace_argv` writes its launcher script into.

    ``<config_dir>/run``, normalized, and named here because two readers need the one
    answer: :func:`_ensure_run_dir`, which creates it, and ``session_pid``'s
    managed-agent gate, which has to recognise a launcher path it did not build. Normalized
    HERE so both sides of that comparison see one spelling: ``mkstemp`` returns an
    ``abspath`` of its ``dir`` on 3.12+, so an uncollapsed path reaches ``/proc``
    collapsed anyway. The case that needs it is the DEFAULT home under a ``HOME``
    containing ``..``; an explicit ``KIROCREW_HOME`` is already ``.resolve()``d by
    ``config.paths``.

    A function rather than a constant because it reads the live data home, and a NAMED one
    rather than two spellings of ``config_dir() / "run"`` because the writer and the
    recogniser have to agree about it exactly. The launcher's other three shape values are
    plain module constants, so the gate imports those directly instead.

    Deliberately only the PREFERRED spelling. ``_ensure_run_dir`` degrades to the system
    tmpdir when this directory cannot be created or chmod'd, and that directory is shared
    with every other user of the host -- accepting it as a launcher location on a KILL
    path would let a path anyone can write decide which process trees are reclaimable.
    RESIDUAL, stated rather than closed: on a host where the crew ``run/`` directory
    cannot be created, a sandboxed agent root is not recognised and its tracking entry is
    retained instead of reaped, exactly as it was before the gate learned this shape.
    Closing that needs identity the tmpdir path cannot supply.

    This is also the only part of the launcher's shape that touches the filesystem:
    ``config_dir()`` creates the data home if it is missing and can raise, so the gate
    asks for it LAST, after every free test on the command line has already matched.
    """
    return os.path.normpath(os.path.abspath(str(config_dir() / "run")))


def _ensure_run_dir() -> str:
    """Create ``<config_dir>/run/`` with mode 0o700, falling back to tmpdir on failure."""
    run_dir = namespace_launcher_script_dir()
    try:
        os.makedirs(run_dir, mode=0o700, exist_ok=True)
        # exist_ok does not re-apply mode on existing dirs — enforce explicitly.
        # 0o700 (owner-only rwx) is deliberately restrictive: this dir holds
        # per-session sandbox launcher scripts and sockets that must NOT be
        # world-readable. Semgrep's 0o644 suggestion is wrong for a directory
        # (needs the execute/traverse bit) and would loosen, not tighten, access.
        os.chmod(run_dir, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # noqa: E501  # fmt: skip
    except OSError:
        # ``gettempdir()`` probes candidate directories for writability, so it is called
        # HERE and not beside the preferred spelling: on a read-only-root container with
        # no writable tmp it raises, and an eager call would have turned every namespace
        # and seatbelt spawn into a failure instead of a degraded one.
        logger.warning("Cannot create %s; falling back to system tmpdir", run_dir)
        run_dir = tempfile.gettempdir()
    return run_dir
