"""The JSON documents ``kirocrew pod``'s read verbs print with ``--json``.

One document per call, so a caller that drives the CLI, such as an app that manages
pods through it, parses a fixed shape instead of reading the pod runtime's internals.
Each builder only names or reads what its verb already shows; none starts, stops or
mints anything. ``ls``, ``status``, ``prune`` and ``scenarios`` already printed JSON,
and their shapes are unchanged but for the fields :func:`identity` adds to ``status``
and to each ``ls`` row, the ones :func:`pin`, :func:`build` and :func:`backend_present`
add to ``status``, :func:`provisioned` on each ``ls`` row and :func:`usage` on each row
of ``ls --json --usage``, and the ``{pods, orphans}`` document ``ls --json --orphans``
prints with :func:`orphans`; each leaves the plain ``ls --json`` array an array. The pin
compares the verbs that act on a pod's checkout make, :func:`pin_refusal` and
:func:`repin_refusal`, read the pin here too.
"""

from __future__ import annotations

import os
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.pod import home_liveness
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

#: The unit properties ``pod ls --json --usage`` reads in one ``systemctl --user show``.
#: ``Id`` pairs each block with its unit, and each accounting switch says whether the
#: counter it gates is a measurement.
_USAGE_PROPS = (
    "Id",
    "MemoryAccounting",
    "MemoryCurrent",
    "MemoryMax",
    "CPUAccounting",
    "CPUUsageNSec",
    "TasksCurrent",
    "InvocationID",
)

#: How long the one usage query may take; a slower answer reads as no readout.
_USAGE_TIMEOUT_SECS = 10

#: The all-ones 64-bit value systemd prints for a counter or limit with no value.
_UNSET_UINT = 0xFFFFFFFFFFFFFFFF


def identity(cfg: PodConfig, name: str) -> dict[str, str]:
    """Where pod *name* lives: names only, no probe.

    ``unit`` is the service manager's name for the pod (the systemd unit on Linux, the
    launchd label on macOS, the scheduled task on Windows, the run record's path for a
    detached pod) and ``home`` its isolated home, so a caller reads the pod's resources
    and disk use without spelling either.
    """
    if rt.IS_MACOS:
        unit = rt.launchd.pod_label(cfg, name)
    elif rt.IS_WINDOWS:
        unit = rt.win_backend.task_name(cfg, name)
    elif rt.detached.selected():
        unit = str(rt.detached.record_path(cfg, name))
    else:
        unit = rt.pod_unit(cfg, name)
    return {"unit": unit, "home": str(rt.pod_home(cfg, name))}


def sign_in(cfg: PodConfig, name: str) -> dict[str, str | None]:
    """``sign_in`` and ``sign_in_problem``: the mode pod *name*'s last boot recorded and
    the reason a ``host_login`` boot left it signed out, each ``None`` when none.

    Read from the boot's record in the pod's home, never from a credential. Never raises.
    """
    from kiro_crew.pod.sign_in import _read_record

    mode, problem = _read_record(rt.pod_home(cfg, name))
    return {"sign_in": mode, "sign_in_problem": problem}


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


def pin_refusal(
    cfg: PodConfig, name: str, expected: str, pinned: dict[str, str | None] | None = None
) -> str | None:
    """Why pod *name* is not pinned to the checkout *expected*, or ``None`` when it is.

    The compare-and-act half of ``pod down --expect-checkout``, called under the pod's
    lock: only a :data:`PIN_PINNED` read of :func:`pin` whose checkout is the same
    directory as *expected* answers ``None``. Sameness is the file system's identity
    (``os.path.samefile``: device and inode, or volume and file index on Windows), so two
    checkouts whose paths differ only in case are two checkouts wherever the directory
    is case-sensitive. Only when one of the two does not exist is it the resolved paths,
    compared exactly and never case-folded. An absent, unset or unreadable pin, another
    checkout, an empty *expected* and a path whose identity cannot be read each answer the
    reason, so the caller refuses before it stops anything. *pinned* is a :func:`pin`
    read the caller already took under the same lock, so the compare judges the read it
    reports instead of a second one.
    """
    if not expected:
        return "no checkout was named to expect"
    return _pin_mismatch(pin(cfg, name) if pinned is None else pinned, expected)


def repin_refusal(cfg: PodConfig, name: str, checkout: str) -> str | None:
    """Why ``pod up --checkout`` must not pin *checkout* for pod *name*, or ``None``.

    Called under the pod's lock, before the pin is written: a pod with no env file, or
    one that pins no checkout, takes *checkout*, and so does one already pinned to the
    same directory (by :func:`pin_refusal`'s identity compare). A pin that names another
    checkout refuses, so an explicit checkout never takes over another clone's pod and
    its home, and so does a pin that cannot be read, since the checkout it names is
    unknown. ``pod down`` clears the pin when the pod is to be booted elsewhere.
    """
    pinned = pin(cfg, name)
    if pinned["pin"] in (PIN_ABSENT, PIN_UNSET):
        return None
    return _pin_mismatch(pinned, checkout)


def _pin_mismatch(pinned: dict[str, str | None], expected: str) -> str | None:
    """Why the *pinned* read of :func:`pin` does not name *expected*, or ``None``."""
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


def backend_present() -> bool:
    """``backend_present`` on ``pod status --json``: whether this host's pod service manager is there.

    The answer of :func:`rt.require_backend`, the gate every service-manager verb runs:
    ``True`` when it passes, ``False`` only for :class:`rt.PodBackendAbsent`, its proof
    that no pod can be started here (no ``systemd --user`` session, or Task Scheduler
    refuses to create this user's task). Any other refusal of the gate, a probe that
    could not run or did not answer, is raised as it is for every other verb, so "could
    not ask" is never read as "absent". On Windows the gate creates and deletes one
    throwaway scheduled task, as ``pod logs`` and ``pod up`` do.
    """
    try:
        rt.require_backend()
    except rt.PodBackendAbsent:
        return False
    return True


def backend_limits() -> dict[str, Any]:
    """``backend`` and ``not_enforced`` on ``pod status --json`` and each ``pod ls --json`` row,
    for a detached pod only.

    The other backends' documents are unchanged: ``{}``.
    """
    if not rt.detached.selected():
        return {}
    return {"backend": "detached", "not_enforced": list(rt.detached.NOT_ENFORCED)}


def process(cfg: PodConfig, name: str) -> dict[str, Any]:
    """``process`` on ``pod status --json``, for a detached pod only (``detached.process_state``).

    ``died`` tells a pod whose process went away without a ``down`` from one that never
    started or was stopped (``none``). The other backends' documents are unchanged: ``{}``.
    """
    if not rt.detached.selected():
        return {}
    return {"process": rt.detached.process_state(cfg, name)}


def running(cfg: PodConfig, name: str) -> bool:
    """Whether pod *name* runs, as ``pod status`` reports it, with the backend absent too.

    An absent backend means no pod can be started, not that none runs: Task Scheduler
    can refuse this user a new task while a pod's supervised process lives on, and the
    Windows liveness read is that process. Only a read that itself needs the absent
    backend raises :class:`rt.PodBackendAbsent` (systemd's user bus), and with no user
    manager to reach, none of its units runs.
    """
    try:
        return rt.is_active(cfg, name)
    except rt.PodBackendAbsent:
        return False


def last_alive(cfg: PodConfig, name: str) -> float:
    """Best-effort "last alive" timestamp for the pod HOME *name* left behind.

    The HOME directory's own mtime freezes once the top-level layout exists (a
    gateway writes into ``logs/``, ``sessions/``, ``workspace/``), so it measures
    creation, not activity, and would age a freshly-crashed pod as its boot date
    (making the crash being debugged the first thing ``--older-than`` reclaims).
    Scan two levels down and take the newest mtime: log appends and db writes land
    on level-1/2 files, so this tracks real activity without an unbounded walk.
    Raises OSError only when the HOME itself cannot be statted; unreadable children
    are skipped.
    """
    home = cfg.pod_root / name
    newest = home.stat().st_mtime
    try:
        for child in home.iterdir():
            try:
                newest = max(newest, child.stat().st_mtime)
                if child.is_dir() and not child.is_symlink():
                    for grand in child.iterdir():
                        try:
                            newest = max(newest, grand.stat().st_mtime)
                        except OSError:
                            continue
            except OSError:
                continue
    except OSError:
        pass
    return newest


def orphans(cfg: PodConfig, live: set[str]) -> list[dict[str, Any]]:
    """``orphans`` in ``pod ls --json --orphans``: every pod home left with no running pod.

    One row per :func:`rt.left_behind_homes` entry, sorted by name, judged against the
    *live* names the same listing printed: ``name``; ``home``, as ``pod status --json``
    names it; ``age``, whole seconds since :func:`last_alive` (never negative), or
    ``None`` when the home cannot be statted; and ``unused``, ``True`` when nothing is
    seen using it (:func:`home_liveness.unused`, one process scan for them all). The
    ``unused`` rows are the homes ``pod ls`` lists and ``pod prune`` reclaims; a ``False``
    one is a home something still uses, such as a gateway started outside its unit,
    which ``pod down`` refuses to delete. A pod root that exists but cannot be listed
    raises :class:`rt.PodError`, so "none" and "could not look" differ.
    """
    try:
        left = rt.left_behind_homes(cfg, live=live, strict=True)
    except OSError as exc:
        raise rt.PodError(
            f"cannot list the pod homes under {cfg.pod_root} ({exc.strerror or exc})"
        ) from exc
    unused = home_liveness.unused(left)
    now = time.time()
    rows: list[dict[str, Any]] = []
    for home in sorted(left, key=lambda p: p.name):
        try:
            age: int | None = max(0, int(now - last_alive(cfg, home.name)))
        except OSError:
            age = None
        rows.append(
            {
                "name": home.name,
                "home": str(rt.pod_home(cfg, home.name)),
                "age": age,
                "unused": home in unused,
            }
        )
    return rows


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


def provisioned(cfg: PodConfig, name: str) -> dict[str, bool] | None:
    """``provisioned`` on each ``pod ls --json`` row: whether the pod's checkout is built.

    ``venv`` and ``dist`` are :func:`prov.has_venv` and :func:`prov.has_dist`, the checks
    ``pod up`` makes before it boots a checkout, on the checkout the pod's env file pins,
    the one a running pod was booted from, read fail-closed by :func:`pin`. ``None`` when
    the pin is not :data:`PIN_PINNED`, when the pinned checkout is not a directory, and
    when a probe raises: no other checkout is guessed for a running pod, so a basename
    shared with another clone never borrows that clone's answer.
    """
    pinned = pin(cfg, name)
    path = pinned["checkout"]
    if pinned["pin"] != PIN_PINNED or not path:
        return None
    try:
        checkout = Path(path)
        if not checkout.is_dir():
            return None
        return {"venv": prov.has_venv(checkout), "dist": prov.has_dist(checkout)}
    except (OSError, RuntimeError, ValueError, rt.PodError):
        return None


def _usage_uint(raw: str | None) -> int | None:
    """A systemd counter or limit as a non-negative int, or ``None`` when it has no value.

    ``[not set]`` and ``infinity`` are not digits, and the all-ones value is systemd's
    own "unset", so none of them is ever printed as a measurement.
    """
    raw = (raw or "").strip()
    if not raw.isdigit():
        return None
    value = int(raw)
    return None if value >= _UNSET_UINT else value


def _usage_blocks(text: str) -> list[dict[str, str]]:
    """The property blocks of a ``systemctl show`` over several units, one dict each."""
    blocks: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = {}
            continue
        key, sep, value = line.partition("=")
        if sep:
            current[key.strip()] = value.strip()
    if current:
        blocks.append(current)
    return blocks


def usage(cfg: PodConfig, names: list[str]) -> dict[str, dict[str, Any]]:
    """``usage`` on each ``pod ls --json --usage`` row, by pod name: what its unit measures.

    Linux only, from ONE ``systemctl --user show`` over every listed pod's unit, each
    block paired with its pod by the ``Id`` systemd echoes, never by position, since a
    unit systemd does not know prints no block. ``memory_current`` is ``MemoryCurrent``
    and ``cpu_usage_nsec`` is ``CPUUsageNSec``, each only while its accounting switch is
    on; ``memory_max`` is ``MemoryMax`` and ``tasks_current`` is ``TasksCurrent``; any
    of the four with no value is ``None``. ``invocation_id`` is ``InvocationID``, which
    changes on every start, so two ``cpu_usage_nsec`` readings of one pod measure one
    process only while it is the same. A pod with no readout is left out, and its row
    reads ``null``: launchd and Task Scheduler offer none this cheap, and a query that
    raises, times out or exits nonzero gives none for any pod. A detached pod has no
    unit, so it has no readout either.
    """
    if not names or not rt.IS_LINUX or not rt.uses_systemd():
        return {}
    units = {rt.pod_unit(cfg, n): n for n in names}
    argv = ["show", *units]
    for prop in _USAGE_PROPS:
        argv += ["-p", prop]
    try:
        cp = rt.systemctl(*argv, timeout=_USAGE_TIMEOUT_SECS)
    except (rt.PodError, OSError, subprocess.SubprocessError):
        return {}
    if cp.returncode != 0:
        return {}
    readouts: dict[str, dict[str, Any]] = {}
    for block in _usage_blocks(cp.stdout or ""):
        name = units.get(block.get("Id", ""))
        if name is None:
            continue
        memory_on = block.get("MemoryAccounting") == "yes"
        cpu_on = block.get("CPUAccounting") == "yes"
        readouts[name] = {
            "memory_current": _usage_uint(block.get("MemoryCurrent")) if memory_on else None,
            "memory_max": _usage_uint(block.get("MemoryMax")),
            "cpu_usage_nsec": _usage_uint(block.get("CPUUsageNSec")) if cpu_on else None,
            "tasks_current": _usage_uint(block.get("TasksCurrent")),
            "invocation_id": block.get("InvocationID") or None,
        }
    return readouts
