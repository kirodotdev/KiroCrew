"""The flags the running gateway of this data home was started with.

The foreground restart repeats them (:data:`KEPT_FLAGS`). It reads the lock holder's own
argv and parses the part after ``gateway`` with the gateway command's real arguments
(``cli_gateway_arguments``), so an abbreviation such as ``--headl`` counts and
the text ``--headless`` inside another argument's value does not. Whenever a
gateway of this home is alive and its arguments cannot be established, the answer
is ``None``: the restart warns and goes on without the flags, as a restart that
reads no mode does.
"""

from collections.abc import Sequence

from kiro_crew import platform_compat
from kiro_crew.cli_gateway_arguments import NotAGatewayStart, gateway_parser
from kiro_crew.cli_server_peer import _recorded_gateway_pid
from kiro_crew.config.paths import config_dir
from kiro_crew.gateway_lock import LockProbeError, lock_holder
from kiro_crew.port_resolution import _is_kirocrew_process

#: The flags a restart repeats, ``--headless`` last. Each one turns something off, so
#: a restart that lost it would open a browser, a tunnel, the jobs or the dashboard that
#: the person started the gateway without. ``--approval`` is left out on purpose: a
#: launch grant is given at each start by hand.
KEPT_FLAGS = ("--no-open", "--no-tunnel", "--no-crons", "--headless")


def argv_headless(argv: Sequence[str]) -> bool | None:
    """``True`` headless, ``False`` ordinary, ``None`` when it cannot be told."""
    flags = argv_flags(argv)
    return None if flags is None else "--headless" in flags


def argv_flags(argv: Sequence[str]) -> tuple[str, ...] | None:
    """Which of :data:`KEPT_FLAGS` *argv* holds, ``None`` when it cannot be told.

    The first ``gateway`` element is the subcommand: every launch shape puts only
    the program, interpreter options and top-level options before it. An argv with
    no ``gateway`` element is not a gateway start, so it is ``()``: there is no
    flag to keep, and the restart goes on as it does without this read.

    Arguments this build's parser does not know are ignored (``parse_known_args``):
    a gateway started by another build of Kiro Crew may carry a flag this one
    lacks, and no unknown element can stand for a kept flag. An ambiguous
    abbreviation or a help flag is ``None``.
    """
    if "gateway" not in argv:
        return ()
    rest = list(argv[argv.index("gateway") + 1 :])
    try:
        known, _unknown = gateway_parser().parse_known_args(rest)
    except NotAGatewayStart:
        return None
    return tuple(f for f in KEPT_FLAGS if getattr(known, f[2:].replace("-", "_")))


def _our_listener_or_unknown(port: int) -> bool:
    """True when a Kiro Crew process listens on *port*, or that cannot be looked up."""
    if not platform_compat.listening_pid_tool_available():
        return True
    return any(_is_kirocrew_process(pid) for pid in platform_compat.find_listening_pids(port))


def live_gateway_headless(port: int) -> bool | None:
    """Whether :func:`live_gateway_flags` reads ``--headless``, ``None`` when it cannot tell."""
    flags = live_gateway_flags(port)
    return None if flags is None else "--headless" in flags


def live_gateway_flags(port: int) -> tuple[str, ...] | None:
    """Decide what the restart repeats from this home's live gateway, before anything stops.

    The holder is the one ``gateway.lock`` names. Two of the probe's answers do not
    prove which process that is, and for both the gateway's own run record for
    *port* decides (``_recorded_gateway_pid``: ``run/gateway-<port>.pid`` whose
    start token still matches that live pid), because that record is the identity
    the stop acts on when argv names nobody:

    - The probe raises (``LockProbeError``): a fresh record names the gateway.
      With no fresh record the answer is ``None`` when the lock is held, and when
      it cannot be told whether the lock is held, ``None`` if a Kiro Crew process
      listens on *port* (or the listener lookup is unavailable) and ``()``
      otherwise.
    - The probe names the pid stamped in the lock file (``source="recorded_pid"``,
      where the kernel names no owner): the stamp carries no start token, so its
      number can belong to another process by now. A fresh record names the
      gateway instead. With no fresh record, a stamped process whose argv has no
      ``gateway`` element is not shown to be the gateway, and the answer is ``None``.

    ``()``: no live gateway, or one started with none of the flags; the restart
    then does what it does without this read. ``None``: a live gateway whose argv
    cannot be read or parsed. Read once: no retry count exists for this probe.
    """
    stamp_only = False
    try:
        holder = lock_holder(config_dir())
        pid = holder.pid if holder.alive else None
        if pid is not None and holder.source == "recorded_pid":
            recorded = _recorded_gateway_pid(port)
            stamp_only = recorded is None
            pid = pid if recorded is None else recorded
    except LockProbeError as exc:
        pid = _recorded_gateway_pid(port)
        if pid is None:
            return None if exc.held or _our_listener_or_unknown(port) else ()
    if pid is None:
        return ()
    argv = platform_compat.process_argv(pid)
    if argv is None or (stamp_only and "gateway" not in argv):
        return None
    return argv_flags(argv)
