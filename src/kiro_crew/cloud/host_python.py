"""The shell that finds a Python on a remote host, for every script core sends one.

Core runs two programs on hosts it reaches through a lane: the dashboard-token hand-over
(``cloud/ssm_handout.py``) and the host pod job (``cloud/host_pod_scripts.py``). Neither may
assume ``python3`` is on ``PATH``: a host can carry Kiro Crew in its own virtual
environment with no system Python 3, or only a ``python3.X``. :func:`find_python` is the one
search both use, and neither runs anything when it finds nothing (``no_python``, exit
:data:`NO_PYTHON_EXIT`).

The order: ``python3`` on ``PATH``; the launcher a running gateway recorded in its run
marker, when the caller names its port; for each launcher, the interpreter its ``#!`` line
names, then a ``python3`` or ``python`` beside it (links followed); then ``python3.X`` on
``PATH``, newest first. Each candidate is run once to check its version.
"""

from __future__ import annotations

import re
from typing import Optional

#: The result code a host with no usable Python answers, and its exit status.
NO_PYTHON = "no_python"
NO_PYTHON_EXIT = 78
#: A launcher the search may read the interpreter from: a bare command name or a path,
#: optionally under ``$HOME/``, in a charset that is safe inside double quotes. It takes
#: every ``remote_bin`` the Instances layer accepts (``instances/validation.py``).
LAUNCHER_RE = re.compile(r"(?:\$HOME/)?[A-Za-z0-9_./~+ -]{1,512}\Z")
#: The ``python3.X`` names tried last, newest first.
MINOR_VERSIONS = tuple(range(20, 5, -1))


def default_launchers() -> tuple[str, ...]:
    """``kirocrew`` on ``PATH``, then the install locations the remote mint searches."""
    from kiro_crew.instances.token_mint import REMOTE_BIN_CANDIDATES

    return ("kirocrew", *REMOTE_BIN_CANDIDATES)


def find_python(
    launchers: tuple[str, ...],
    marker_port: Optional[int] = None,
    *,
    minimum: tuple[int, int] = (3, 6),
) -> str:
    """Shell that sets ``KCHO_PY`` to a Python of at least *minimum*, or leaves it empty.

    The order is ``python3`` on ``PATH``; the launcher the running gateway on
    *marker_port* recorded in its run marker, as the token command itself finds it
    (``instances/token_mint.run_marker_words``); each of *launchers*; then ``python3.X``
    on ``PATH``, newest first. For a launcher it tries the interpreter its ``#!`` line
    names, then a ``python3`` or ``python`` beside it (links followed). Every candidate
    is run once to check it is at least *minimum*. Raises ``ValueError`` for a launcher
    off :data:`LAUNCHER_RE`.
    """
    for launcher in launchers:
        if not LAUNCHER_RE.match(launcher):
            raise ValueError("a launcher is not a plain command name or path")
    major, minor = int(minimum[0]), int(minimum[1])
    quoted = " ".join(f'"{launcher}"' for launcher in launchers)
    minors = " ".join(str(v) for v in MINOR_VERSIONS if v >= minor)
    recorded = ""
    if marker_port is not None:
        from kiro_crew.instances.token_mint import run_marker_words

        pointer, markers = run_marker_words(int(marker_port))
        bin_name = f"run/gateway-{int(marker_port)}.bin"
        # The pointer counts only as the token command's own prelude counts it: no
        # KIROCREW_HOME override, a readable pointer, an executable launcher and the
        # pointed home's marker for this port.
        recorded = (
            'if [ -z "$KCHO_PY" ] && [ -z "${KIROCREW_HOME:-}" ] && [ -f '
            + pointer
            + " ] && [ -r "
            + pointer
            + " ]; then\n"
            "  kcho_h= kcho_l=; { IFS= read -r kcho_h; IFS= read -r kcho_l; } 2>/dev/null < "
            + pointer
            + "\n"
            '  if [ -n "$kcho_l" ] && [ -x "$kcho_l" ] && [ -f "$kcho_h/'
            + bin_name
            + '" ]; then kcho_from "$kcho_l"; fi\n'
            "fi\n"
            f"for kcho_m in {' '.join(markers)}; do\n"
            '  [ -z "$KCHO_PY" ] && [ -n "$kcho_m" ] && [ -f "$kcho_m" ] || continue\n'
            '  kcho_from "$(head -n 1 "$kcho_m" 2>/dev/null)"\n'
            "done\n"
        )
    return (
        "KCHO_PY=\n"
        'kcho_ok() { [ -n "$1" ] && [ -f "$1" ] && [ -x "$1" ] && "$1" -c '
        f"'import sys; sys.exit(0 if sys.version_info >= ({major}, {minor}) else 1)' "
        ">/dev/null 2>&1; }\n"
        "kcho_from() {\n"
        '  [ -n "$1" ] || return 1\n'
        '  kcho_p="$(command -v "$1" 2>/dev/null)" || return 1\n'
        '  kcho_r="$(readlink -f "$kcho_p" 2>/dev/null || printf %s "$kcho_p")"\n'
        '  kcho_s="$(head -n 1 "$kcho_r" 2>/dev/null)"\n'
        "  kcho_i=\n"
        '  case "$kcho_s" in "#!"*) kcho_i="${kcho_s#??}"; kcho_i="${kcho_i# }";; esac\n'
        '  case "$kcho_i" in */env\\ *) kcho_i="${kcho_i#* }"; '
        'kcho_i="$(command -v "${kcho_i%% *}" 2>/dev/null)";; esac\n'
        '  kcho_i="${kcho_i%% *}"\n'
        '  kcho_d="$(dirname "$kcho_r")"\n'
        '  for kcho_c in "$kcho_i" "$kcho_d/python3" "$kcho_d/python"; do\n'
        '    if kcho_ok "$kcho_c"; then KCHO_PY="$kcho_c"; return 0; fi\n'
        "  done\n"
        "  return 1\n"
        "}\n"
        'kcho_c="$(command -v python3 2>/dev/null)"\n'
        'if kcho_ok "$kcho_c"; then KCHO_PY="$kcho_c"; fi\n'
        + recorded
        + f"for kcho_l in {quoted}; do\n"
        '  [ -z "$KCHO_PY" ] || break\n'
        '  kcho_from "$kcho_l"\n'
        "done\n"
        'if [ -z "$KCHO_PY" ]; then\n'
        f"  for kcho_v in {minors}; do\n"
        '    kcho_c="$(command -v "python3.$kcho_v" 2>/dev/null)" || continue\n'
        '    if kcho_ok "$kcho_c"; then KCHO_PY="$kcho_c"; break; fi\n'
        "  done\n"
        "fi\n"
    )


__all__ = [
    "LAUNCHER_RE",
    "MINOR_VERSIONS",
    "NO_PYTHON",
    "NO_PYTHON_EXIT",
    "default_launchers",
    "find_python",
]
