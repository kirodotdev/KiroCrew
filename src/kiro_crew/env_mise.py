"""Locate the ``mise`` binary and pin its dirs for :func:`kiro_crew.env.activate_mise`.

:mod:`kiro_crew.env` re-exports :func:`_mise_bin`, so ``env._mise_bin`` stays
the name callers and tests patch.
"""

from __future__ import annotations

import functools
import logging
import os
import shutil
import sys
from collections.abc import Mapping, MutableMapping
from pathlib import Path

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)


@functools.lru_cache(maxsize=1)
def _mise_bin() -> str | None:
    """Locate the ``mise`` binary in a non-login (daemon) context.

    A systemd / launchd gateway does not source the user's shell rc, so
    ``~/.local/bin`` (mise's default install dir) is often absent from the
    inherited ``$PATH``. Try ``$PATH`` first, then the default install dir,
    then macOS Homebrew locations. Discovery must work before mise activation
    adds the user's toolchain directories to the gateway environment.

    A candidate whose probe raises ``OSError`` is skipped like a missing one:
    ``Path.is_file`` swallows only not-found errors, so a ``stat`` refused with
    EACCES (a restricted ``/usr/local/bin`` or a sandboxed gateway) would
    otherwise abort gateway boot from a lookup that is meant to be optional.
    """
    found = shutil.which("mise")
    if found:
        return found
    candidates = [Path.home() / ".local" / "bin" / "mise"]
    if sys.platform == "darwin":
        candidates.extend([Path("/opt/homebrew/bin/mise"), Path("/usr/local/bin/mise")])
    for candidate in candidates:
        try:
            usable = candidate.is_file() and os.access(candidate, os.X_OK)
        except OSError as exc:
            logger.debug("mise candidate %s skipped: %s", candidate, type(exc).__name__)
            continue
        if usable:
            return str(candidate)
    return None


#: Set by the gateway when it runs ``ensure-node.sh`` itself (``cli._ensure_node`` at
#: start, and the update child it starts): the script then runs no mise, whose default
#: install ``~/.local/bin/mise`` is a file an agent writes.
NODE_REPAIR_NO_MISE_ENV = "KIROCREW_NODE_REPAIR_NO_MISE"

#: Variables :func:`kiro_crew.env.activate_mise` never takes from ``mise env``: Kiro
#: Crew's own switches, and the loader, interpreter and git variables that make a
#: program the gateway starts later run other code. mise prints any ``[env]`` entry of
#: the configs it reads, so these would otherwise reach the gateway and every child.
_DENIED_PREFIXES = ("KIROCREW_", "LD_", "DYLD_", "PYTHON", "GIT_")
#: ``NVM_DIR`` too: the gateway's Node repair sources ``$NVM_DIR/nvm.sh`` outside the
#: sandbox (``ensure-node.sh``).
_DENIED_NAMES = frozenset({"NODE_OPTIONS", "BASH_ENV", "ENV", "HOME", "NVM_DIR"})


def mise_env_denied(key: str) -> bool:
    """Whether :func:`kiro_crew.env.activate_mise` drops *key* from mise's output.

    Matched without case: Windows reads variable names that way.
    """
    upper = key.upper()
    return upper in _DENIED_NAMES or upper.startswith(_DENIED_PREFIXES)


def _run_mise(
    mise: str,
    args: list[str],
    env: Mapping[str, str],
    timeout_secs: float,
    *,
    warn: bool = False,
) -> tuple[int, str] | None:
    """Run *mise* with *args* inside the sandbox: ``(exit code, output)``, or ``None``.

    The binary sits where the sandboxed agent writes as the same account
    (``~/.local/bin/mise``, or any agent-writable ``PATH`` folder), and mise runs the
    commands its configs name, so the gateway never runs it outside the sandbox. It
    goes through the kiro-cli probes' runner (``kiro_cli._sandboxed_probe``) at the
    configured tier, without the pinned kiro-cli's first-party carve-out: on a host
    with no sandbox backend (and no ``agent.sandbox_allow_unsandboxed_exec``) the run
    is refused, so mise's tools are not added there. *warn* logs that refusal as a
    warning with the sandbox's own reason and remedy (the gateway's one activation at
    start); otherwise it is a debug line. ``KIROCREW_NO_MISE`` in *env* or the
    gateway's environment skips the run. On Windows, where the runner applies no
    sandbox, mise runs only where ``agent.sandbox_allow_unsandboxed_exec`` (its
    platform default there) permits unconfined execution.
    ``MISE_QUIET`` keeps warnings out of the output, which holds stdout and stderr
    together. ``None`` when it could not run or its answer is not whole.
    """
    # Call-time import: ``kiro_cli`` imports ``kiro_crew.env``, which imports this.
    from kiro_crew.kiro_cli import _probe_ran, _sandboxed_probe  # noqa: PLC0415
    from kiro_crew.kiro_prerequisite import _MAX_CAPTURED_OUTPUT  # noqa: PLC0415
    from kiro_crew.sandbox_unavailable import _allow_unsandboxed_exec  # noqa: PLC0415

    if env.get("KIROCREW_NO_MISE") or os.environ.get("KIROCREW_NO_MISE"):
        return None
    log = logger.warning if warn else logger.debug
    if platform_compat.IS_WINDOWS and not _allow_unsandboxed_exec():
        log(
            "mise is not run: this host runs no sandbox and "
            "agent.sandbox_allow_unsandboxed_exec is off. Set KIROCREW_NO_MISE=1 to stop "
            "this check."
        )
        return None
    result = _sandboxed_probe(
        mise, args, timeout_secs, env={**env, "MISE_QUIET": "1"}, first_party=False
    )
    if result is not None and result.sandbox_failure is not None:
        _kind, detail, remedy = result.sandbox_failure
        log(
            "mise is not run outside a sandbox, so its tools are not added: %s %s "
            "Set KIROCREW_NO_MISE=1 to stop this check.",
            detail,
            remedy,
        )
        return None
    if result is not None and len(result.output) >= _MAX_CAPTURED_OUTPUT:
        # The runner keeps only the tail, so the answer is not whole: say so, rather
        # than read part of it or report that mise did not run.
        logger.warning(
            "mise %s printed %d characters or more, past what is read, so it is not used",
            args[-1] if args else "",
            _MAX_CAPTURED_OUTPUT,
        )
        return None
    if result is None or not _probe_ran(result) or result.returncode is None:
        return None
    return result.returncode, result.output


def _pin_mise_dirs(target: MutableMapping[str, str], home: str) -> list[str]:
    """Set mise's data, config and state dirs in *target* to their *home* values.

    mise derives all three from ``HOME``. A child that runs with another ``HOME``
    (a test pinned to a scratch home) then has a mise that does not see the
    shims dir ``env.augmented_path`` put first on ``PATH`` as its own: mise 2025.x
    finds no install, looks up ``node`` on ``PATH``, finds that same shim and
    execs it again, forever, at full CPU. With ``MISE_DATA_DIR`` set the shim
    resolves its install as before; the config and state dirs keep the user's
    global pins and trusted-config list, so no "not trusted" warning is printed.

    Each variable is set only when *target* does not carry it, from mise's
    ``XDG_*`` fallback (an empty or relative ``XDG_*`` value is ignored, so no
    pin is cwd-relative), and only when the data
    dir's ``shims`` dir exists: without it nothing on ``PATH`` can loop. Not on
    Windows, where mise keeps its data under ``%LOCALAPPDATA%``, not ``HOME``.
    Returns the names it set.
    """
    if platform_compat.IS_WINDOWS:
        return []

    def _xdg(var: str, *default: str) -> str:
        value = target.get(var, "")
        return value if os.path.isabs(value) else os.path.join(home, *default)

    dirs = {
        "MISE_DATA_DIR": os.path.join(_xdg("XDG_DATA_HOME", ".local", "share"), "mise"),
        "MISE_CONFIG_DIR": os.path.join(_xdg("XDG_CONFIG_HOME", ".config"), "mise"),
        "MISE_STATE_DIR": os.path.join(_xdg("XDG_STATE_HOME", ".local", "state"), "mise"),
    }
    data = target.get("MISE_DATA_DIR") or dirs["MISE_DATA_DIR"]
    if not os.path.isdir(os.path.join(data, "shims")):
        return []
    pinned: list[str] = []
    for key, value in dirs.items():
        if not target.get(key):
            target[key] = value
            pinned.append(key)
    return sorted(pinned)
