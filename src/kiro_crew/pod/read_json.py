"""The JSON documents ``kirocrew pod``'s read verbs print with ``--json``.

One document per call, so a caller that drives the CLI, such as an app that manages
pods through it, parses a fixed shape instead of reading the pod runtime's internals.
Each builder only names or reads what its verb already shows; none starts, stops or
mints anything. ``ls``, ``status``, ``prune`` and ``scenarios`` already printed JSON,
and their shapes are unchanged but for the fields :func:`identity` adds to ``status``
and to each ``ls`` row, and the ones :func:`pin` and :func:`build` add to ``status``.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.pod import provision as prov
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

#: ``pin`` states. ``absent``: the pod has no env file, so nothing pins it. ``unset``:
#: an env file that pins no checkout. ``pinned``: ``checkout`` names the pinned one.
#: ``unreadable``: an env file is there but could not be read positively, so no
#: checkout is named and a caller must not act as if the pod were unpinned.
PIN_ABSENT = "absent"
PIN_UNSET = "unset"
PIN_PINNED = "pinned"
PIN_UNREADABLE = "unreadable"

#: A pod env file holds a handful of short lines; anything larger is not one.
_PIN_MAX_BYTES = 64 * 1024


def identity(cfg: PodConfig, name: str) -> dict[str, str]:
    """Where pod *name* lives: names only, no probe.

    ``unit`` is the service manager's name for the pod (the systemd unit on Linux, the
    launchd label on macOS, the scheduled task on Windows) and ``home`` its isolated
    home, so a caller reads the pod's resources and disk use without spelling either.
    """
    if rt.IS_MACOS:
        unit = rt.launchd.pod_label(cfg, name)
    elif rt.IS_WINDOWS:
        unit = rt.win_backend.task_name(cfg, name)
    else:
        unit = rt.pod_unit(cfg, name)
    return {"unit": unit, "home": str(rt.pod_home(cfg, name))}


def url(name: str, port: int) -> dict[str, Any]:
    """``pod url --json``: the base URL with the parts it is built from."""
    return {"name": name, "port": port, "base_url": f"http://127.0.0.1:{port}"}


def logs(cfg: PodConfig, name: str, lines: int) -> dict[str, Any]:
    """``pod logs --json``: the pod's last *lines* log lines as one string.

    Read whole on every backend, as ``pod up`` reads the tail of a failed boot, rather
    than streamed as the text form streams the journal.
    """
    return {"name": name, "lines": lines, "log": rt.recent_journal(cfg, name, lines)}


def _read_pin_bytes(path: Path) -> bytes:
    """The env file at *path*, opened at its own name, or :class:`OSError`.

    The open refuses a link or any other reparse point standing for another name at the
    final component in the same operation that opens it
    (:func:`platform_compat.open_file_no_reparse`, ``O_NOFOLLOW`` on POSIX), so a link
    planted at the name is refused wherever it points, inside the pods directory too.
    ``O_NONBLOCK`` keeps a FIFO from hanging the open. The descriptor must then be a
    regular file with one link, so a hardlink to another file's bytes is refused, and at
    most :data:`_PIN_MAX_BYTES` long. A pod name has no separator, so the name is the
    only component below the pods directory. A missing file raises
    :class:`FileNotFoundError`; every other refusal raises another :class:`OSError`.
    """
    fd = platform_compat.open_file_no_reparse(path, nonblocking=True, links_only=True)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"{path} is not a regular file")
        if st.st_nlink != 1:
            raise OSError(f"{path} has {st.st_nlink} links")
        raw = bounded_read_fd(fd, _PIN_MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _PIN_MAX_BYTES:
        raise OSError(f"{path} is over {_PIN_MAX_BYTES} bytes")
    return raw


def pin(cfg: PodConfig, name: str) -> dict[str, str | None]:
    """The checkout pod *name*'s env file pins: ``{"pin": <state>, "checkout": ...}``.

    Fail-closed, unlike :func:`rt.read_env_file`, which answers ``{}`` for any file it
    cannot read: the pods directory is agent-writable, so a caller that acts on a pod
    only when it is pinned to the checkout it means must never read "cannot read" as
    "not pinned". Only a file the open finds missing is :data:`PIN_ABSENT`. A link at
    the name, a hardlinked or non-regular file, a file over the cap, any other open or
    read error and a file that does not decode are :data:`PIN_UNREADABLE`
    (:func:`_read_pin_bytes`), and the checkout is then never named.
    """
    path = cfg.env_file(name)
    try:
        values = rt._decode_env_file(path, _read_pin_bytes(path))
    except FileNotFoundError:
        return {"pin": PIN_ABSENT, "checkout": None}
    except (OSError, ValueError, rt.PodError):
        return {"pin": PIN_UNREADABLE, "checkout": None}
    # Taken as the parser left it, which is what boot and ``resolve_checkout`` read: a
    # quoted path keeps a space it ends in.
    checkout = values.get("CHECKOUT", "")
    if not checkout:
        return {"pin": PIN_UNSET, "checkout": None}
    try:
        # Expanded as boot expands it, the spelling ``pod restart --json`` prints. A
        # ``~user`` naming no account cannot be expanded, so it names no checkout.
        expanded = str(Path(checkout).expanduser())
    except (RuntimeError, ValueError):
        return {"pin": PIN_UNREADABLE, "checkout": None}
    return {"pin": PIN_PINNED, "checkout": expanded}


def pin_refusal(cfg: PodConfig, name: str, expected: str) -> str | None:
    """Why pod *name* is not pinned to the checkout *expected*, or ``None`` when it is.

    The compare-and-act half of ``pod down --expect-checkout``, called under the pod's
    lock: only a :data:`PIN_PINNED` read of :func:`pin` whose checkout is the same
    directory as *expected* answers ``None``. Sameness is the file system's identity
    (``os.path.samefile``: device and inode, or volume and file index on Windows), so two
    checkouts whose paths differ only in case are two checkouts wherever the directory
    is case-sensitive. Only when one of the two does not exist is it the resolved paths,
    compared exactly and never case-folded. An absent, unset or unreadable pin, another
    checkout, an empty *expected* and a path whose identity cannot be read each answer the
    reason, so the caller refuses before it stops anything.
    """
    if not expected:
        return "no checkout was named to expect"
    pinned = pin(cfg, name)
    if pinned["pin"] != PIN_PINNED or not pinned["checkout"]:
        return f"the pod's checkout pin is {pinned['pin']}"
    try:
        same = os.path.samefile(pinned["checkout"], expected)
    except FileNotFoundError:
        try:
            same = os.path.realpath(pinned["checkout"]) == os.path.realpath(expected)
        except (OSError, RuntimeError, ValueError):
            return "the pinned checkout cannot be compared"
    except (OSError, RuntimeError, ValueError):
        return "the pinned checkout cannot be compared"
    return None if same else "the pod is pinned to another checkout"


def build(cfg: PodConfig, name: str, pinned: dict[str, str | None]) -> dict[str, Any] | None:
    """Whether the checkout ``pod up`` would boot for *name* is built, or ``None``.

    The checkout is the one ``rt.resolve_checkout`` picks, from the *pinned* read of
    :func:`pin` rather than its fail-open re-read: the pinned checkout while it is a
    directory, else the worktree git names. ``venv`` is the venv built from the
    checkout's current input and ``dist`` the SPA dist built from its current
    ``website/`` tree, as ``pod up`` requires them; ``venv_present`` is the venv binary
    alone, which is the whole question for a checkout provisioning does not stamp.
    ``None`` when the pin is unreadable (no checkout is guessed past it), when no
    checkout resolves, or when the probe fails.
    """
    if pinned["pin"] == PIN_UNREADABLE:
        return None
    # Every probe is inside the handler: the pin comes from an agent-writable directory,
    # so a path that cannot be searched or stated is a ``None``, never a traceback in
    # place of the document.
    try:
        checkout: Path | None = None
        if pinned["checkout"]:
            candidate = Path(pinned["checkout"])
            if candidate.is_dir():
                checkout = candidate
        if checkout is None:
            checkout = rt.resolve_checkout(cfg, name, cwd=Path.cwd(), use_pin=False)
        return {
            "checkout": str(checkout),
            "venv": prov.has_venv(checkout),
            "venv_present": prov.has_venv(checkout, require_stamp=False),
            "dist": prov.has_dist(checkout),
        }
    except (OSError, RuntimeError, ValueError, rt.PodError):
        return None
