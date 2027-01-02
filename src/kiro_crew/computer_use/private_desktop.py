"""The private desktop's owner: one per gateway process, one thread, one start at a time.

A Linux gateway with no desktop session runs Xvfb, a session bus and the accessibility
bus for Computer Use while the keystone asks for it (:func:`wanted`). :func:`get_shared`
is the one :class:`Owner` of this process. Its own thread is the only code that starts,
stops or changes the desktop; every other thread posts a request
(:meth:`Owner.request_start`, :meth:`Owner.request_reconcile`) or waits for an answer
(:meth:`Owner.ensure`, :meth:`Owner.spawn_app`). Nothing of it runs at the gateway's
startup: the owner opens its folder and starts its thread on its first use, and only in
the gateway (:func:`lifecycle_hooks.in_gateway`).

* **Who starts it.** An owner action, a dispatch or the desktop check (:data:`STARTERS`).
  A status read, a save and the monitor never start it; any of them may stop it.
  Requests made while one start is pending are that one start.
* **Each start** gets its own directory under the hidden leaf
  (:class:`~kiro_crew.computer_use.private_desktop_spawn.Generation`), created new and
  removed through a descriptor of the leaf only after every program in it has exited.
  The owner holds its lock while it keeps it (:func:`private_desktop_host.lock_folder`),
  and a start removes only an earlier folder whose lock it can take, so a gateway
  sharing the data home never removes this one's while it runs. The leaf itself is
  never removed or renamed: a running sandbox's mask is bound to it.
* **Each program** runs under its own process-group supervisor tied to this process
  (:func:`kiro_crew.supervised_tree.spawn_supervised` with ``parent_death``). The owner
  holds every control pipe's write end and a pidfd for each supervisor and each helper's
  main process, opened the way the host check opens one (the raw call where the
  interpreter has no wrapper), and polls them: a helper or its supervisor ending fails
  the desktop and a full stop runs. This process exiting for any reason closes the pipes in the kernel,
  and each supervisor then ends its group. The owner never signals a process itself.
* **Its display** is held by a peer guard (:func:`x11_wire.register_peer_guard`): a
  connection is used only when its listener is the pinned Xvfb and that Xvfb has not
  ended. A start publishes the display only after a setup with no cookie was refused.
* **Running predicate.** Each start, each save of the keystone and each monitor tick
  reads :func:`wanted` and :func:`private_desktop_host.availability` again; when either
  fails, the desktop stops.
* **Latch.** After :data:`LATCH_STARTS` starts in :data:`LATCH_WINDOW_SECS` that no owner
  action began, only the owner's Start starts it again.
* **Stuck.** A stop that still sees a supervisor after its grace and
  :data:`STOP_EXTRA_SECS` marks the desktop stuck, and no start runs while a session this
  owner recorded still has members.

Each start, stop, crash and stuck state writes one SEL record naming its trigger.

**What the drivers ask of it.** While the key is on, the native Linux driver's whole
session is :meth:`Owner.session_env` (nothing is discovered), a tool call starts the
desktop (:func:`dispatch_refusal`), a launch on it goes through :meth:`Owner.spawn_app`
and its status never says "no desktop" (:func:`status_answer`). While the key is off on a
gateway with no desktop session the native driver can use, a tool call under that driver
gets the offer to start one (:func:`offer_refusal`, :class:`Offer`); any other backend
is offered nothing.
"""

from __future__ import annotations

import collections
import dataclasses
import errno
import logging
import math
import os
import queue
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from kiro_crew import _process_group_supervisor, platform_compat, supervised_tree
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import lifecycle_hooks
from kiro_crew.computer_use import private_desktop_host as host
from kiro_crew.computer_use import private_desktop_spawn as spawn
from kiro_crew.computer_use.types import PLATFORM_LINUX, ComputerUseError
from kiro_crew.supervised_tree import spawn_supervised

logger = logging.getLogger(__name__)

#: The block's state while the key is off (``private_desktop_setup.view``); never the owner's.
STATE_OFF = "off"
STATE_UNAVAILABLE = "unavailable"
STATE_IDLE = "idle"
STATE_STARTING = "starting"
STATE_RUNNING = "running"
STATE_FAILED = "failed"
STATE_LATCHED = "latched"
STATE_STUCK = "stuck"

TRIGGER_OWNER = "owner_action"
TRIGGER_DISPATCH = "dispatch"
TRIGGER_VERIFY = "verify"
TRIGGER_SAVE = "save_listener"
TRIGGER_CONFIG = "config_applier"
TRIGGER_MONITOR = "monitor"
TRIGGER_SHUTDOWN = "shutdown"
#: The only triggers that may start the desktop.
STARTERS = frozenset({TRIGGER_OWNER, TRIGGER_DISPATCH, TRIGGER_VERIFY})

OUTCOME_START = "start"
OUTCOME_STOP = "stop"
OUTCOME_CRASH = "crash"
OUTCOME_STUCK = "stuck"

MAX_APPS = 12
#: The screen is four cells; each app's first window goes to the emptiest one.
CELLS: tuple[tuple[int, int], ...] = ((0, 0), (1600, 0), (0, 1000), (1600, 1000))
LATCH_STARTS = 3
LATCH_WINDOW_SECS = 600.0
#: The longest a caller waits for a start, whatever its own deadline.
MAX_ENSURE_SECS = 10.0
#: Past a supervisor's own grace, before a stop calls the desktop stuck.
STOP_EXTRA_SECS = 3.0
#: How often the owner thread checks the running predicate and the groups.
TICK_SECS = 5.0
XVFB_ANSWER_SECS = 10.0
BUS_ANSWER_SECS = 5.0
A11Y_READY_SECS = 10.0
A11Y_POLL_SECS = 0.05
REGISTRY_START_SECS = 3.0
PROBE_SECS = 2.0
SPAWN_APP_SECS = 10.0
#: How long the owner thread is given to end when the gateway stops.
JOIN_SECS = 30.0
#: How long one look for a desktop session (:func:`_last_look`) is reused.
OFFER_CACHE_SECS = 30.0
SEL_OPERATION = "computer_use.private_desktop"
REGISTRY_NAME = "org.a11y.atspi.Registry"
#: The X visual class the screen's root visual must have.
TRUE_COLOR = 4
_GENERATION_ATTEMPTS = 3
#: How the owner opens a folder and creates a file: never through a link, never inherited.
_DIR_FLAGS = host.FOLDER_FLAGS
_NEW_FILE_FLAGS = (
    os.O_WRONLY
    | os.O_CREAT
    | os.O_EXCL
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)

TEXT_STARTING = "The private desktop is still starting. Call again in a moment."
TEXT_STOPPED = (
    "The private desktop stopped and every app on it closed. It starts again with your "
    "next Computer Use call."
)
TEXT_LATCHED = (
    "The private desktop stopped three times in ten minutes, so it does not start again "
    "by itself. The owner can start it in Settings > Computer Use."
)
TEXT_STUCK = (
    "The private desktop could not stop every program it started. Restart Kiro Crew "
    "before starting it again."
)
TEXT_TOO_MANY_APPS = "The private desktop already runs 12 apps. Close one before opening another."
TEXT_NOT_RUNNING = "The private desktop is not running."
ERR_GATEWAY_ONLY = "The private desktop belongs to the gateway; run this call through the gateway."
TEXT_NOT_STARTED = "The private desktop starts when the agent next uses Computer Use."
TEXT_COMPUTER_USE_OFF = "Computer Use is off."
TEXT_OFFER = (
    "No screen is attached to this computer. The owner can start a private desktop in "
    "Settings > Computer Use."
)
TEXT_OFFER_MISSING = (
    "No screen is attached to this computer, and its private desktop needs programs this "
    "computer does not have; the owner can install them and start it in Settings > "
    "Computer Use."
)
ERR_OWN_SANDBOX = (
    "The private desktop does not open Flatpak or Snap apps. Open an app installed from "
    "the system's own packages."
)
TEXT_STOPPING = "Kiro Crew is stopping, so the private desktop does not start."
ERR_STALE = "This call was made for an earlier start of the private desktop."
ERR_PROBE = "The private desktop's display no longer answers as its own X server."
ERR_STRAYS = "A program on the private desktop left its supervisor's process group."
ERR_HELPER_ENDED = "A program of the private desktop ended."
ERR_PINNED = "A program of the private desktop ended before it was pinned."


class Refused(ComputerUseError):
    """The owner refused a call; ``str(exc)`` is the text for the model or the owner."""


@dataclasses.dataclass(frozen=True)
class Snapshot:
    """What the private desktop is doing now, read without starting anything."""

    state: str
    reason: str = ""
    display: "int | None" = None
    apps: int = 0
    generation: int = 0
    #: It did not start for want of a program, which the person has to install.
    missing: bool = False


@dataclasses.dataclass(frozen=True)
class Offer:
    """Whether a private desktop would serve this gateway, read without starting anything.

    Open when no desktop session is found here and the host is not refused for good;
    a host missing programs is still offered, with the text that says so.
    """

    no_desktop: bool
    availability: host.Availability

    @property
    def open(self) -> bool:
        return self.no_desktop and not self.availability.permanent

    @property
    def text(self) -> str:
        """What a tool call gets while the offer is open; empty otherwise."""
        if not self.open:
            return ""
        if self.availability.refusal == host.REFUSED_MISSING:
            return TEXT_OFFER_MISSING
        return TEXT_OFFER


@dataclasses.dataclass(eq=False)
class _Tree:
    """One supervised program: its supervisor, control pipe and pidfds."""

    name: str
    proc: Any
    control: int
    pidfd: int = -1
    main_pidfd: int = -1
    cell: int = -1


@dataclasses.dataclass
class _Running:
    gen: spawn.Generation
    display: int
    a11y: str
    helpers: list[_Tree]
    apps: list[_Tree]
    unregister_guard: Callable[[], None]


class _AppRequest:
    """One app start asked of the owner thread; the caller may withdraw it until it is taken."""

    def __init__(self, target: str, env: Mapping[str, str]) -> None:
        self.target = target
        self.env = dict(env)
        self.reply: "queue.SimpleQueue[object]" = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._state = "asked"

    def _move(self, to: str) -> bool:
        with self._lock:
            if self._state != "asked":
                return False
            self._state = to
            return True

    def take(self) -> bool:
        """Whether the owner thread may start the app: the caller has not withdrawn it."""
        return self._move("taken")

    def withdraw(self) -> bool:
        """Whether the request was withdrawn before the owner thread took it."""
        return self._move("withdrawn")


def wanted(state: "dict | None" = None) -> bool:
    """Whether the keystone asks for the private desktop: Computer Use on and the key on."""
    from kiro_crew.computer_use import enable_state

    try:
        data = enable_state.load_state() if state is None else state
        return enable_state.is_enabled(data) and enable_state.virtual_desktop(data)
    except Exception:  # noqa: BLE001 -- a keystone that cannot be read asks for nothing
        return False


def computer_use_on() -> bool:
    """Whether Computer Use itself is on, whatever the private desktop's key says."""
    from kiro_crew.computer_use import enable_state

    try:
        return enable_state.is_enabled()
    except Exception:  # noqa: BLE001 -- a keystone that cannot be read turns nothing on
        return False


def _readable(fd: int) -> bool:
    """Whether *fd* polls readable now; for a pidfd, whether its process has ended."""
    poller = spawn.input_poller((fd,)) if fd >= 0 else None
    return poller is None or bool(poller.poll(0))


def _close(fd: int) -> None:
    if fd >= 0:
        try:
            os.close(fd)
        except OSError:
            pass


def _spawn_tree(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    pass_fds: Sequence[int],
    exec_path: "str | None",
    cwd: str,
) -> "tuple[subprocess.Popen[bytes], int]":
    """One supervised tree of the private desktop: tied to this process, output discarded."""
    return spawn_supervised(
        argv,
        env=env,
        pass_fds=pass_fds,
        log=subprocess.DEVNULL,
        exec_path=exec_path,
        parent_death=True,
        cwd=cwd,
    )


def _child_of(parent: int, *, proc_root: "Path | None") -> "int | None":
    """The one process whose parent is *parent*, or ``None`` for none or several."""
    root = proc_root if proc_root is not None else Path("/proc")
    found = []
    try:
        entries = os.scandir(root)
    except OSError:
        return None
    with entries:
        for entry in entries:
            if entry.name.isascii() and entry.name.isdecimal():
                stat = platform_compat.read_proc_stat(int(entry.name), proc_root=proc_root)
                if stat is not None and stat.ppid == parent:
                    found.append(int(entry.name))
    return found[0] if len(found) == 1 else None


def _pin(pid: int, parent: int, *, proc_root: "Path | None", opener: Callable[[int], int]) -> int:
    """A pidfd for *pid*, checked after the open to still be the child of *parent* it was.

    Raises :class:`spawn.StartFailed` when it cannot be pinned.
    """
    before = platform_compat.read_proc_stat(pid, proc_root=proc_root)
    try:
        fd = opener(pid)
    except OSError:
        raise spawn.StartFailed(ERR_PINNED) from None
    after = platform_compat.read_proc_stat(pid, proc_root=proc_root)
    if (
        before is None
        or after is None
        or before.ppid != parent
        or after.ppid != parent
        or before.start_ticks is None
        or before.start_ticks != after.start_ticks
    ):
        _close(fd)
        raise spawn.StartFailed(ERR_PINNED)
    return fd


def _open_leaf(leaf: Path) -> "tuple[int, tuple[int, int] | None]":
    """A descriptor of the leaf and its identity, or ``(-1, None)`` when it is not ours."""
    try:
        leaf.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(leaf, _DIR_FLAGS)
    except OSError:
        logger.debug("private desktop folder could not be opened", exc_info=True)
        return -1, None
    identity = host.read_leaf_identity(leaf)
    st = os.fstat(fd)
    if identity is None or identity != (st.st_dev, st.st_ino):
        os.close(fd)
        return -1, None
    return fd, identity


def _remove_folder(leaf_fd: int, name: str) -> None:
    """Remove the start folder *name* through the leaf's descriptor, as far as it can.

    Apps write their own trees in it, and some leave folders without the owner's write
    bit (a Go module cache is 0555). A removal refused for that adds the bit to the
    parent, reached from the leaf's descriptor without following a link, and tries once
    more (:func:`platform_compat._clear_readonly_and_retry`); any other refusal is left
    as it is. What still stays is logged and left in place: it never stops a start.
    """
    failed: list[str] = []

    def _onexc(func: Any, target: str, exc: BaseException) -> None:
        if isinstance(exc, FileNotFoundError):
            return
        if getattr(exc, "errno", None) not in (errno.EACCES, errno.EPERM):
            failed.append(target)
            return
        platform_compat._clear_readonly_and_retry(
            func, target, exc, root=os.curdir, root_fd=leaf_fd, failed=failed
        )

    try:
        shutil.rmtree(name, dir_fd=leaf_fd, onexc=_onexc)
    except OSError:
        failed.append(name)
    if failed:
        logger.warning(
            "private desktop folder %s kept %d entries it could not remove", name, len(failed)
        )


def _live_agent_pids() -> list[int]:
    """The agent runtimes this gateway recorded that still run; raises ``OSError``."""
    from kiro_crew.session_pid_tracking import recorded_session_pids

    live = []
    for pid in sorted(recorded_session_pids(os.getpid())):
        stat = platform_compat.read_proc_stat(pid)
        if stat is not None and stat.state not in ("Z", "X", "x"):
            live.append(pid)
    return live


def _check_display(gen: spawn.Generation, display: int, deadline: float) -> None:
    """The start check: no setup without the cookie, then the cookie's setup is ours.

    Raises :class:`spawn.StartFailed` for a server that admits a setup with no cookie,
    a screen that is not 24-bit TrueColor, no XTEST, or an owner channel that cannot
    be proved.
    """
    from kiro_crew.computer_use import x11_wire
    from kiro_crew.computer_use.x11_windows import OwnerUnprovable, prove_owner_channel

    address = x11_wire.DisplayAddress(display, 0, f":{display}")
    try:
        if x11_wire.admits_without_auth(address, deadline=deadline):
            raise spawn.StartFailed(
                "The private desktop's X server lets clients in with no cookie."
            )
        env = {"DISPLAY": f":{display}", "XAUTHORITY": gen.xauthority}
        with x11_wire.open_display(env, deadline=deadline) as conn:
            screen = conn.screen
            classes = [
                v.klass
                for d in screen.depths
                if d.depth == spawn.SCREEN_DEPTH
                for v in d.visuals
                if v.visual_id == screen.root_visual
            ]
            if screen.root_depth != spawn.SCREEN_DEPTH or classes != [TRUE_COLOR]:
                raise spawn.StartFailed("The private desktop's screen is not 24-bit TrueColor.")
            if not conn.query_extension(x11_wire.EXT_XTEST).present:
                raise spawn.StartFailed("The private desktop's X server has no XTEST.")
            prove_owner_channel(conn)
    except OwnerUnprovable:
        raise spawn.StartFailed("The private desktop's X server cannot name its clients.") from None
    except x11_wire.X11Error as exc:
        raise spawn.StartFailed(f"The private desktop's X server did not answer ({exc}).") from None


def _a11y_ready(gen: spawn.Generation, bus: str, deadline: float) -> str:
    """The accessibility bus address once the launcher owns its name, checked."""
    from kiro_crew import dbus_client
    from kiro_crew.computer_use import atspi_bus

    try:
        conn = dbus_client.connect(bus, uid=platform_compat.effective_uid(), deadline=deadline)
    except dbus_client.DBusError:
        raise spawn.StartFailed("The private desktop's session bus did not answer.") from None
    try:
        while True:
            address = ""
            if atspi_bus._name_has_owner(conn, atspi_bus.ATSPI_BUS_NAME, deadline=deadline):
                address = atspi_bus._owner_address(conn, deadline=deadline)
            if address:
                return spawn.a11y_address(address, gen)
            if time.monotonic() >= deadline:
                raise spawn.StartFailed("The accessibility bus did not start in time.")
            time.sleep(A11Y_POLL_SECS)
    except dbus_client.DBusError:
        raise spawn.StartFailed("The private desktop's session bus did not answer.") from None
    finally:
        conn.close()


def _start_registry(bus: str, deadline: float) -> None:
    """Start the accessibility registry on accessibility bus *bus* once, bounded.

    Only that bus has the registry's service folder; an app starts it itself otherwise.
    """
    from kiro_crew import dbus_client

    try:
        conn = dbus_client.connect(bus, uid=platform_compat.effective_uid(), deadline=deadline)
        try:
            conn.call(
                dbus_client.BUS_NAME,
                dbus_client.BUS_PATH,
                dbus_client.BUS_INTERFACE,
                "StartServiceByName",
                "su",
                (REGISTRY_NAME, 0),
                deadline=deadline,
            )
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 -- the registry is not required for a start
        logger.debug("the accessibility registry did not start", exc_info=True)


def _a11y_config_in_use(leader: int, *, proc_root: "Path | None") -> str:
    """The ``--config-file`` of the bus daemon in supervisor *leader*'s tree, or ``""``."""
    root = proc_root if proc_root is not None else Path("/proc")
    found = spawn.census(leader, proc_root=proc_root)
    for pid in found.members if found is not None else ():
        try:
            raw = (root / str(pid) / "cmdline").read_bytes()
        except OSError:
            continue
        for arg in raw.split(b"\0"):
            if arg.startswith(b"--config-file="):
                return os.fsdecode(arg[len(b"--config-file=") :])
    return ""


def _sel_record(outcome: str, trigger: str, detail: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="computer_use",
            operation=SEL_OPERATION,
            outcome=outcome,
            source="gateway",
            resources=f"trigger={trigger}" + (f" {detail}" if detail else ""),
        )
    except Exception:  # noqa: BLE001 -- an audit that fails must not stop the desktop
        logger.debug("private desktop audit failed", exc_info=True)


def _reset_index() -> None:
    from kiro_crew.computer_use import index

    index.reset_shared_index()


def _environ() -> Mapping[str, str]:
    return os.environ


def _forwarded_display(env: Mapping[str, str]) -> bool:
    """Whether *env* names a display forwarded over the network (``localhost:10.0``)."""
    from kiro_crew.computer_use import x11_wire

    try:
        x11_wire.parse_display(env.get("DISPLAY", ""))
    except x11_wire.X11DisplayError as exc:
        return exc.kind == x11_wire.DISPLAY_TCP
    return False


def _no_desktop_found() -> bool:
    """Whether the native driver finds no desktop session, in the environment or by discovery.

    A display forwarded over the network (``localhost:10.0``) names no desktop that driver
    can use on this computer, so discovery then runs as if the environment named none.
    """
    from kiro_crew.computer_use import desktop_session, linux_session, x11_discovery

    base: Mapping[str, str] = os.environ
    if _forwarded_display(base):
        base = spawn.without_session(base)
    clock = time.monotonic
    deadline = clock() + linux_session.CLASSIFY_DEADLINE_SECS
    found = x11_discovery.session_env(base, deadline=deadline, clock=clock)
    verdict = linux_session.classify(found, deadline=deadline, clock=clock)
    return not verdict.supported and verdict.kind == desktop_session.KIND_NONE


@dataclasses.dataclass
class Ports:
    """What the owner reaches outside itself; tests replace any of them."""

    spawn_tree: Callable[..., "tuple[Any, int]"] = _spawn_tree
    #: The supervisor's own opener, the one the host check tries (``can_stop_a_tree``).
    pidfd_open: Callable[[int], int] = _process_group_supervisor._pidfd_open
    availability: Callable[..., host.Availability] = host.availability
    wanted: Callable[[], bool] = wanted
    computer_use_on: Callable[[], bool] = computer_use_on
    live_pids: Callable[[], Iterable[int]] = _live_agent_pids
    check_display: Callable[[spawn.Generation, int, float], None] = _check_display
    a11y_ready: Callable[[spawn.Generation, str, float], str] = _a11y_ready
    start_registry: Callable[[str, float], None] = _start_registry
    a11y_config_in_use: Callable[..., str] = _a11y_config_in_use
    census: Callable[..., "spawn.Census | None"] = spawn.census
    child_of: Callable[..., "int | None"] = _child_of
    readable: Callable[[int], bool] = _readable
    audit: Callable[[str, str, str], None] = _sel_record
    reset_index: Callable[[], None] = _reset_index
    environ: Callable[[], Mapping[str, str]] = _environ
    no_desktop: Callable[[], bool] = _no_desktop_found
    clock: Callable[[], float] = time.monotonic
    proc_root: "Path | None" = None
    leaf: Callable[[], Path] = host.leaf_path
    gateway: Callable[[], bool] = lifecycle_hooks.in_gateway


class Owner:
    """The private desktop of this gateway process. Thread-safe; a read never raises."""

    def __init__(self, ports: "Ports | None" = None) -> None:
        self._ports = ports or Ports()
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._events: "queue.SimpleQueue[tuple[Any, ...]]" = queue.SimpleQueue()
        self._wake_r, self._wake_w = -1, -1
        #: Held to write to or close the wake pipe, so a write never reaches a reused number.
        self._wake_lock = threading.Lock()
        self._thread: "threading.Thread | None" = None
        self._fenced = False
        self._pending_start: "str | None" = None
        self._answers = 0
        self._leaf_fd = -1
        self._leaf_identity: "tuple[int, int] | None" = None
        #: The descriptor holding the lock of each start folder this owner keeps, by name.
        self._held: dict[str, int] = {}
        #: The launcher file a start found keeping its bus outside the folder, if any.
        self._refused_launcher = ""
        self._snapshot = Snapshot(STATE_IDLE)
        self._running: "_Running | None" = None
        self._starts: "collections.deque[float]" = collections.deque()
        self._latched = False
        self._stuck_sessions: set[int] = set()
        self._generation = 0
        self._last_tick = 0.0
        #: The last offer and the look (:func:`_last_look`) it was built on.
        self._offer: "tuple[tuple[float, bool], Offer] | None" = None
        #: A call ran on the current start; its stop is then told to the next call once.
        self._used = False
        self._unheard_stop = False

    # Lifecycle.

    def arm(self) -> None:
        """Open the leaf and start the owner thread. Idempotent; blocking.

        Raises ``OSError`` or ``RuntimeError`` when the thread cannot start, and then
        leaves nothing open, so a later call tries again.
        """
        with self._lock:
            if self._thread is not None or self._fenced:
                return
            leaf_fd, identity = _open_leaf(self._ports.leaf())
            opened = [leaf_fd]
            try:
                wake_r, wake_w = os.pipe()
                opened += [wake_r, wake_w]
                os.set_blocking(wake_r, False)
                os.set_blocking(wake_w, False)
                with self._wake_lock:
                    self._wake_r, self._wake_w = wake_r, wake_w
                self._leaf_fd, self._leaf_identity = leaf_fd, identity
                self._last_tick = self._ports.clock()
                thread = threading.Thread(
                    target=self._run, name="computer-use-private-desktop", daemon=True
                )
                thread.start()
            except BaseException:
                with self._wake_lock:
                    self._wake_r = self._wake_w = -1
                self._leaf_fd, self._leaf_identity = -1, None
                for fd in opened:
                    _close(fd)
                raise
            self._thread = thread

    def _ready(self) -> bool:
        """Whether the owner thread runs, started here on a gateway's first use.

        Only a gateway's owner starts it (:attr:`Ports.gateway`); in any other process,
        and once the gateway stops, nothing starts. Never raises.
        """
        try:
            if not self.armed() and self._ports.gateway():
                self.arm()
        except Exception:  # noqa: BLE001 -- an owner that cannot run refuses each start
            logger.warning("private desktop owner could not start", exc_info=True)
        return self._alive()

    def shutdown(self) -> None:
        """Refuse every later start, stop the desktop and end the owner thread. Blocking."""
        with self._lock:
            self._fenced = True
            thread = self._thread
        if thread is None:
            return
        self._post(("shutdown",))
        thread.join(JOIN_SECS)

    def _alive(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive() and not self._fenced

    def armed(self) -> bool:
        """Whether the owner thread was started; a gateway's owner starts it on first use."""
        with self._lock:
            return self._thread is not None

    # Requests from other threads.

    def _post(self, event: "tuple[Any, ...]") -> None:
        self._events.put(event)
        with self._wake_lock:
            if self._wake_w < 0:
                return
            try:
                os.write(self._wake_w, b"\0")
            except OSError:
                pass

    def request_start(self, trigger: str) -> None:
        """Ask for one start; a request made while one is pending joins it.

        In the gateway, the first one starts the owner thread (:meth:`_ready`).
        """
        if trigger not in STARTERS:
            return
        self._ready()
        with self._lock:
            if self._pending_start is None or trigger == TRIGGER_OWNER:
                self._pending_start = trigger
        self._post(("start",))

    def request_reconcile(self, trigger: str) -> None:
        self._post(("reconcile", trigger))

    def status(self) -> Snapshot:
        """The current state; never starts anything and never raises.

        A start asked for and not yet taken by the owner thread is starting already, so
        a read made just after :meth:`request_start` never says it waits for a call.
        Never off, which is the saved key's alone: while the keystone does not ask for
        it, idle, and with Computer Use off its cause says so. That cause is read here
        each time, never kept, so it ends when Computer Use is turned on.
        """
        asked = self._ports.wanted()
        alive = self._alive()
        with self._lock:
            snapshot = self._snapshot
            running = self._running is not None
            pending = self._pending_start is not None
        if not running and not asked:
            cause = "" if self._ports.computer_use_on() else TEXT_COMPUTER_USE_OFF
            return Snapshot(STATE_IDLE, cause, generation=snapshot.generation)
        if pending and alive and not running:
            return Snapshot(STATE_STARTING, TEXT_STARTING, generation=snapshot.generation)
        return snapshot

    def ensure(self, deadline: float, trigger: str) -> Snapshot:
        """Start the desktop when it is wanted; wait at most ``min(deadline, 10 s)``.

        Returns the state then: running, still starting, or why it is not running. The
        first dispatch after a stop of a start a dispatch ran on is told so
        (:data:`TEXT_STOPPED`) and starts nothing; the next one starts it.
        """
        limit = min(deadline, self._ports.clock() + MAX_ENSURE_SECS)
        if not self._ready():
            # A process that is not the gateway, such as ``kirocrew computer``, has none.
            mine = self.armed() or self._ports.gateway()
            return Snapshot(STATE_UNAVAILABLE, TEXT_NOT_RUNNING if mine else ERR_GATEWAY_ONLY)
        dispatch = trigger == TRIGGER_DISPATCH
        with self._lock:
            if dispatch and self._unheard_stop:
                self._unheard_stop = False
                return Snapshot(STATE_IDLE, TEXT_STOPPED, generation=self._snapshot.generation)
            if self._snapshot.state == STATE_RUNNING:
                self._used = self._used or dispatch
                return self._snapshot
            asked = self._answers
        self.request_start(trigger)
        with self._changed:
            while self._snapshot.state != STATE_RUNNING and self._answers == asked:
                remaining = limit - self._ports.clock()
                if remaining <= 0:
                    return Snapshot(STATE_STARTING, TEXT_STARTING, generation=self._generation)
                self._changed.wait(remaining)
            if self._snapshot.state == STATE_RUNNING:
                self._used = self._used or dispatch
            return self._snapshot

    def start_number(self) -> int:
        """Which start the published state belongs to; it changes when a start ends."""
        with self._lock:
            return self._snapshot.generation

    def offer(self, *, fresh: bool = False) -> Offer:
        """Whether the private desktop is offered here. Never raises.

        One read serves as long as the look for a desktop it was built on (:func:`_last_look`).
        Beside a desktop session nothing is offered, so the host is read only without one.

        *fresh* reads the host again whatever the last read was, as the owner's Settings
        do. Blocking: it may look for a desktop session. The read is the native driver's,
        the only one the private desktop is offered under.
        """
        look = _last_look(self._ports.no_desktop, self._ports.clock, fresh=fresh)
        if not look[1]:
            return Offer(False, host.Availability(False))
        with self._lock:
            cached = self._offer
        if cached is not None and cached[0] is look:
            return cached[1]
        try:
            self._ready()  # The host check needs the registered leaf.
            found = Offer(True, self._available())
        except Exception:  # noqa: BLE001 -- an offer that cannot be read is not open
            logger.debug("private desktop offer could not be read", exc_info=True)
            found = Offer(False, host.Availability(False))
        with self._lock:
            self._offer = (look, found)
        return found

    def availability(self) -> host.Availability:
        """What the host allows now, read again; never looks for a desktop and never raises."""
        self._ready()
        try:
            return self._available()
        except Exception:  # noqa: BLE001 -- a check that cannot run refuses
            logger.debug("private desktop host check failed", exc_info=True)
            return host.Availability(False)

    def session_env(self, base: Mapping[str, str]) -> dict[str, str]:
        """*base* without its own session, plus the private desktop's while it runs."""
        env = spawn.without_session(base)
        with self._lock:
            running = self._running
        if running is not None:
            try:
                env.update(spawn.overlay(running.gen, display=running.display, a11y=running.a11y))
            except spawn.StartFailed:
                logger.debug("private desktop overlay refused", exc_info=True)
        return env

    def owns(self, env: Mapping[str, str]) -> bool:
        """Whether *env* names the private desktop's current start."""
        with self._lock:
            running = self._running
        return running is not None and _names(env, running)

    def spawn_app(self, target: str, env: Mapping[str, str]) -> tuple[int, int]:
        """Start launch *target* on the private desktop; the cell ``(x, y)`` for its window.

        *target* is a launch target (``program`` then its arguments, NUL-separated).
        Raises :class:`Refused` when the desktop is not running, *env* was built for
        another start, the display does not answer as its own server, or 12 apps
        already run.
        """
        if not self._alive():
            raise Refused(TEXT_NOT_RUNNING)
        request = _AppRequest(target, env)
        self._post(("spawn_app", request))
        try:
            answer = request.reply.get(timeout=SPAWN_APP_SECS)
        except queue.Empty:
            if request.withdraw():
                # The owner thread never took it, and now never will: nothing started.
                raise Refused(TEXT_STARTING) from None
            # Taken: the owner thread's own work is bounded, so its answer comes.
            try:
                answer = request.reply.get(timeout=SPAWN_APP_SECS)
            except queue.Empty:
                raise Refused(f"The app did not start ({TimeoutError.__name__}).") from None
        if isinstance(answer, Refused):
            raise answer
        assert isinstance(answer, tuple)
        return answer

    # The owner thread.

    def _set(self, snapshot: Snapshot) -> None:
        with self._changed:
            self._snapshot = snapshot
            self._changed.notify_all()

    def _set_running(self, running: "_Running | None") -> None:
        with self._lock:
            self._running = running

    def _run(self) -> None:
        if spawn.input_poller(()) is None:
            return
        while True:
            watched: dict[int, _Tree] = {}
            running = self._running
            for tree in (running.helpers + running.apps) if running is not None else ():
                for fd in (tree.pidfd, tree.main_pidfd):
                    if fd >= 0:
                        watched[fd] = tree
            poller = spawn.input_poller((self._wake_r, *watched))
            try:
                ready = poller.poll(int(TICK_SECS * 1000))
            except OSError:
                ready = []
            try:
                while os.read(self._wake_r, 4096):
                    pass
            except OSError:
                pass
            ended = list(
                {id(watched[fd]): watched[fd] for fd, _ in ready if fd in watched}.values()
            )
            try:
                if ended:
                    self._ended(ended)
                while True:
                    try:
                        event = self._events.get_nowait()
                    except queue.Empty:
                        break
                    if event[0] == "shutdown":
                        self._shutdown()
                        return
                    self._handle(event)
                if self._ports.clock() - self._last_tick >= TICK_SECS:
                    self._last_tick = self._ports.clock()
                    self._reconcile(TRIGGER_MONITOR)
            except Exception:  # noqa: BLE001 -- the owner thread outlives one bad event
                logger.warning("private desktop owner event failed", exc_info=True)

    def _shutdown(self) -> None:
        try:
            self._stop(TRIGGER_SHUTDOWN, "")
        finally:
            while True:
                try:
                    event = self._events.get_nowait()
                except queue.Empty:
                    break
                if event[0] == "spawn_app" and event[1].take():
                    event[1].reply.put(Refused(TEXT_STOPPING))
            with self._wake_lock:
                for fd in (self._wake_r, self._wake_w):
                    _close(fd)
                self._wake_r = self._wake_w = -1
            for fd in (self._leaf_fd, *self._held.values()):
                _close(fd)
            self._leaf_fd, self._held = -1, {}
            with self._changed:
                self._answers += 1
                self._changed.notify_all()

    def _handle(self, event: "tuple[Any, ...]") -> None:
        kind = event[0]
        if kind == "start":
            with self._changed:
                trigger, self._pending_start = self._pending_start, None
                if trigger is not None and self._running is None:
                    # Starting from the moment it is taken, as :meth:`status` said it was.
                    self._snapshot = Snapshot(
                        STATE_STARTING, TEXT_STARTING, generation=self._generation
                    )
                    self._changed.notify_all()
            if trigger is not None:
                self._start(trigger)
        elif kind == "reconcile":
            self._reconcile(event[1])
        elif kind == "spawn_app":
            request: _AppRequest = event[1]
            if not request.take():
                return
            try:
                request.reply.put(self._spawn_app(request.target, request.env))
            except Refused as exc:
                request.reply.put(exc)
            except Exception as exc:  # noqa: BLE001 -- the caller gets a refusal
                logger.warning("private desktop app start failed", exc_info=True)
                request.reply.put(Refused(f"The app did not start ({type(exc).__name__})."))

    def _check_fence(self) -> None:
        if self._fenced:
            raise spawn.StartFailed(TEXT_STOPPING)

    def _available(self) -> host.Availability:
        try:
            live = list(self._ports.live_pids())
        except OSError:
            return host.Availability(
                False, host.REFUSED_UNCONFINED_SESSION, host.ERR_UNCONFINED_SESSION
            )
        return self._ports.availability(
            leaf_identity=self._leaf_identity,
            live_pids=live,
            refused_launcher=self._refused_launcher,
        )

    def _refuse_launcher(self, launcher: str) -> str:
        """Refuse *launcher* for good from now on, and say why."""
        identity = host.file_identity(launcher)
        with self._lock:
            self._refused_launcher = identity
            self._offer = None
        return host.ERR_A11Y_BUS_OUTSIDE.format(path=launcher)

    def _reconcile(self, trigger: str) -> None:
        running = self._running
        if running is None:
            if self._snapshot.state == STATE_STUCK and self._clear_stuck():
                self._set(Snapshot(STATE_IDLE, generation=self._generation))
            return
        if not self._ports.wanted():
            self._stop(trigger, "")
            return
        found = self._available()
        if not found.ok:
            self._stop(trigger, found.reason)
            return
        for tree in running.helpers:
            census = self._ports.census(tree.proc.pid, proc_root=self._ports.proc_root)
            if census is None or census.strays:
                self._stop(trigger, ERR_STRAYS, OUTCOME_CRASH)
                return

    def _ended(self, trees: list[_Tree]) -> None:
        running = self._running
        if running is None:
            return
        if any(tree in running.helpers for tree in trees):
            self._stop(TRIGGER_MONITOR, ERR_HELPER_ENDED, OUTCOME_CRASH)
            return
        for tree in trees:
            code = tree.proc.poll()
            if code is None or tree not in running.apps:
                continue
            running.apps.remove(tree)
            self._release(tree)
            # Parent death ends the app's command alone: what it started can outlive it.
            if not self._session_ended(tree.proc.pid):
                self._stuck_sessions.add(tree.proc.pid)
            if code < 0:
                self._stop(TRIGGER_MONITOR, ERR_HELPER_ENDED, OUTCOME_CRASH)
                return
        self._publish(running)

    # Start.

    def _session_ended(self, sid: int) -> bool:
        """Whether no process of supervisor *sid*'s group or session runs; unread is not."""
        census = self._ports.census(sid, proc_root=self._ports.proc_root)
        return census is not None and not census.members

    def _clear_stuck(self) -> bool:
        """Whether no session this owner recorded as stuck still has members."""
        for sid in sorted(self._stuck_sessions):
            if not self._session_ended(sid):
                return False
            self._stuck_sessions.discard(sid)
        return True

    def _start(self, trigger: str) -> None:
        try:
            self._start_once(trigger)
        except Exception as exc:
            # Shown as starting since it was taken: a start that raised has failed.
            if self._running is None and self._snapshot.state == STATE_STARTING:
                self._refuse(STATE_FAILED, type(exc).__name__)
            raise
        finally:
            with self._changed:
                self._answers += 1
                self._changed.notify_all()

    def _refuse(self, state: str, reason: str = "", *, missing: bool = False) -> None:
        self._set(Snapshot(state, reason, generation=self._generation, missing=missing))

    def _start_once(self, trigger: str) -> None:
        if self._running is not None:
            return
        if self._fenced:
            return self._refuse(STATE_IDLE, TEXT_STOPPING)
        if not self._ports.wanted():
            # Idle with no cause: :meth:`status` says why while it lasts.
            return self._refuse(STATE_IDLE)
        if not self._clear_stuck():
            return self._refuse(STATE_STUCK, TEXT_STUCK)
        now = self._ports.clock()
        while self._starts and now - self._starts[0] >= LATCH_WINDOW_SECS:
            self._starts.popleft()
        if trigger == TRIGGER_OWNER:
            self._starts.clear()
            self._latched = False
        elif self._latched or len(self._starts) >= LATCH_STARTS:
            self._latched = True
            return self._refuse(STATE_LATCHED, TEXT_LATCHED)
        found = self._available()
        programs = found.programs
        if not found.ok or programs is None:
            return self._refuse(
                STATE_UNAVAILABLE if found.permanent else STATE_FAILED,
                found.reason,
                missing=found.refusal == host.REFUSED_MISSING,
            )
        if trigger != TRIGGER_OWNER:
            self._starts.append(now)
        trees: list[_Tree] = []
        holder: dict[str, Any] = {}
        try:
            running = self._launch(programs, trees, holder)
        except Exception as exc:  # noqa: BLE001 -- any failure ends what started
            if not isinstance(exc, spawn.StartFailed):
                logger.warning("private desktop start failed", exc_info=True)
            reason = str(exc) if isinstance(exc, spawn.StartFailed) else type(exc).__name__
            # The launcher, not this start, chose that bus: refuse it before the teardown.
            for_good = ""
            if isinstance(exc, spawn.A11yBusOutside):
                for_good = self._refuse_launcher(programs.launcher)
            stuck = self._teardown(trees, holder.get("gen"), holder.get("unregister"))
            self._generation += 1
            token = f"token={holder['gen'].token} " if "gen" in holder else ""
            if stuck:
                self._ports.audit(OUTCOME_STUCK, trigger, token + f"reason={reason}")
                return self._refuse(STATE_STUCK, TEXT_STUCK)
            self._ports.audit(OUTCOME_CRASH, trigger, token + f"reason={reason}")
            if for_good:
                return self._refuse(STATE_UNAVAILABLE, for_good)
            return self._refuse(STATE_FAILED, reason)
        self._set_running(running)
        if self._fenced or not self._ports.wanted():
            self._stop(trigger, "")
            return
        self._ports.audit(
            OUTCOME_START, trigger, f"token={running.gen.token} display=:{running.display}"
        )
        self._publish(running)

    def _publish(self, running: _Running) -> None:
        self._set(
            Snapshot(
                STATE_RUNNING,
                display=running.display,
                apps=len(running.apps),
                generation=self._generation,
            )
        )

    def _new_generation(self) -> spawn.Generation:
        leaf = self._ports.leaf()
        if self._leaf_fd < 0 or host.read_leaf_identity(leaf) != self._leaf_identity:
            raise spawn.StartFailed(host.ERR_FOLDER_CHANGED.format(path=leaf))
        with os.scandir(self._leaf_fd) as entries:
            leftovers = [e.name for e in entries if e.name.startswith(spawn.GENERATION_PREFIX)]
        # A folder this owner kept, or one whose owner is gone; another live owner's stays.
        kept, self._held = self._held, {}
        for name in leftovers:
            fd = kept.pop(name, -1)
            fd = fd if fd >= 0 else host.lock_folder(self._leaf_fd, name)
            if fd >= 0:
                _remove_folder(self._leaf_fd, name)
            _close(fd)
        for fd in kept.values():
            _close(fd)
        for _attempt in range(_GENERATION_ATTEMPTS):
            gen = spawn.Generation(leaf=str(leaf), token=spawn.new_token())
            name = spawn.GENERATION_PREFIX + gen.token
            try:
                os.mkdir(name, 0o700, dir_fd=self._leaf_fd)
            except FileExistsError:
                continue
            # Held from here until the folder is removed; a start sweeping it first wins.
            fd = host.lock_folder(self._leaf_fd, name)
            if fd < 0:
                continue
            try:
                for sub in ("run", "home", "tmp"):
                    os.mkdir(sub, 0o700, dir_fd=fd)
                conf = os.open(spawn.SESSION_CONF, _NEW_FILE_FLAGS, 0o600, dir_fd=fd)
                try:
                    os.write(conf, spawn.session_conf(gen).encode("ascii"))
                finally:
                    os.close(conf)
            except BaseException:
                os.close(fd)
                raise
            self._held[name] = fd
            return gen
        raise spawn.StartFailed("The private desktop's folder could not be created.")

    def _supervise(
        self,
        into: list[_Tree],
        name: str,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: str,
        pass_fds: Sequence[int] = (),
        exec_path: "str | None" = None,
    ) -> _Tree:
        """Start *argv* under a supervisor and add it to *into*; raises ``StartFailed``."""
        proc, control = self._ports.spawn_tree(
            argv, env=env, pass_fds=tuple(pass_fds), exec_path=exec_path, cwd=cwd
        )
        tree = _Tree(name=name, proc=proc, control=control)
        into.append(tree)
        try:
            tree.pidfd = self._ports.pidfd_open(proc.pid)
        except OSError:
            into.remove(tree)
            self._end([tree])
            raise spawn.StartFailed(ERR_PINNED) from None
        return tree

    def _pin_main(self, tree: _Tree) -> int:
        child = self._ports.child_of(tree.proc.pid, proc_root=self._ports.proc_root)
        if child is None:
            raise spawn.StartFailed(ERR_PINNED)
        tree.main_pidfd = _pin(
            child, tree.proc.pid, proc_root=self._ports.proc_root, opener=self._ports.pidfd_open
        )
        return child

    def _launch(
        self, programs: host.Programs, trees: list[_Tree], holder: dict[str, Any]
    ) -> _Running:
        from kiro_crew.computer_use import x11_wire

        clock = self._ports.clock
        base = self._ports.environ()
        gen = self._new_generation()
        holder["gen"] = gen
        cookie = spawn.new_cookie()
        memfd = read_end = write_end = -1
        try:
            memfd = spawn.sealed_cookie_fd(cookie)
            read_end, write_end = os.pipe()
            xvfb = self._supervise(
                trees,
                "xvfb",
                spawn.xvfb_argv(programs.xvfb, displayfd=write_end, auth_fd=memfd),
                env=spawn.helper_env(gen, base),
                cwd="/",
                pass_fds=(write_end, memfd),
            )
            for fd in (write_end, memfd):
                _close(fd)
            write_end = memfd = -1
            display = spawn.read_display_number(
                read_end, deadline=clock() + XVFB_ANSWER_SECS, clock=clock, watch=(xvfb.pidfd,)
            )
        finally:
            for fd in (read_end, write_end, memfd):
                _close(fd)
        xvfb_pid = self._pin_main(xvfb)
        xvfb_pidfd, readable = xvfb.main_pidfd, self._ports.readable

        def guard(sock: socket.socket) -> bool:
            peer = platform_compat.unix_socket_peer_credentials(sock)
            return peer is not None and peer[0] == xvfb_pid and not readable(xvfb_pidfd)

        holder["unregister"] = x11_wire.register_peer_guard(display, guard)
        spawn.write_apps_cookie(gen, cookie, display=display)
        self._check_fence()
        self._ports.check_display(gen, display, clock() + PROBE_SECS)
        self._check_fence()
        read_end = write_end = -1
        try:
            read_end, write_end = os.pipe()
            bus = self._supervise(
                trees,
                "dbus",
                spawn.dbus_argv(programs.dbus_daemon, gen, print_fd=write_end),
                env=spawn.helper_env(gen, base),
                cwd="/",
                pass_fds=(write_end,),
            )
            _close(write_end)
            write_end = -1
            address = spawn.read_bus_address(
                read_end, gen, deadline=clock() + BUS_ANSWER_SECS, clock=clock, watch=(bus.pidfd,)
            )
        finally:
            _close(read_end)
            _close(write_end)
        self._pin_main(bus)
        self._check_fence()
        launcher = self._supervise(
            trees,
            "a11y",
            spawn.launcher_argv(programs.launcher),
            env=spawn.launcher_env(gen, base, display=display),
            cwd="/",
        )
        a11y = self._ports.a11y_ready(gen, address, clock() + A11Y_READY_SECS)
        self._pin_main(launcher)
        in_use = self._ports.a11y_config_in_use(launcher.proc.pid, proc_root=self._ports.proc_root)
        if not in_use or os.path.realpath(in_use) != os.path.realpath(programs.a11y_config):
            raise spawn.StartFailed("The accessibility bus reads a config the host check did not.")
        self._ports.start_registry(a11y, clock() + REGISTRY_START_SECS)
        for tree in trees:
            census = self._ports.census(tree.proc.pid, proc_root=self._ports.proc_root)
            if census is None or census.strays:
                raise spawn.StartFailed(ERR_STRAYS)
        self._check_fence()
        return _Running(
            gen=gen,
            display=display,
            a11y=a11y,
            helpers=list(trees),
            apps=[],
            unregister_guard=holder["unregister"],
        )

    # Apps.

    def _spawn_app(self, target: str, env: Mapping[str, str]) -> tuple[int, int]:
        from kiro_crew.computer_use import launch_linux, x11_wire

        running = self._running
        if running is None:
            raise Refused(TEXT_NOT_RUNNING)
        if not _names(env, running):
            raise Refused(ERR_STALE)
        if launch_linux.runs_own_sandbox(target):
            raise Refused(ERR_OWN_SANDBOX)
        if len(running.apps) >= MAX_APPS:
            raise Refused(TEXT_TOO_MANY_APPS)
        address = x11_wire.DisplayAddress(running.display, 0, f":{running.display}")
        try:
            x11_wire.connect_socket(address, deadline=self._ports.clock() + PROBE_SECS).close()
        except x11_wire.X11Error:
            self._stop(TRIGGER_DISPATCH, ERR_PROBE, OUTCOME_CRASH)
            raise Refused(ERR_PROBE) from None
        program, *argv = target.split("\0")
        cell = min(
            range(len(CELLS)), key=lambda i: (sum(1 for a in running.apps if a.cell == i), i)
        )
        try:
            tree = self._supervise(
                running.apps,
                "app",
                argv or [program],
                env=spawn.app_env(
                    running.gen,
                    self._ports.environ(),
                    target,
                    display=running.display,
                    a11y=running.a11y,
                ),
                cwd=running.gen.home,
                exec_path=program,
            )
        except (spawn.StartFailed, OSError, ValueError) as exc:
            raise Refused(f"The app did not start ({type(exc).__name__}).") from None
        tree.cell = cell
        self._publish(running)
        return CELLS[cell]

    # Stop.

    def _release(self, tree: _Tree) -> None:
        for fd in (tree.control, tree.pidfd, tree.main_pidfd):
            _close(fd)
        tree.control = tree.pidfd = tree.main_pidfd = -1

    def _end(self, trees: list[_Tree]) -> None:
        """Close every control pipe, wait for each supervisor, and record what is left.

        A tree is left when its supervisor outlives the bound, or when it exited but its
        group or session still has a process, or cannot be read: a supervisor that was
        killed takes only its own command. Each left tree's session is recorded as stuck.
        """
        for tree in trees:
            _close(tree.control)
            tree.control = -1
        bound = supervised_tree.STOP_GRACE_SECS + STOP_EXTRA_SECS
        left = []
        for tree in trees:
            try:
                tree.proc.wait(timeout=bound)
            except subprocess.TimeoutExpired:
                left.append(tree)
            self._release(tree)
        left += [t for t in trees if t not in left and not self._session_ended(t.proc.pid)]
        self._stuck_sessions.update(tree.proc.pid for tree in left)

    def _teardown(
        self,
        trees: list[_Tree],
        gen: "spawn.Generation | None",
        unregister: "Callable[[], None] | None",
    ) -> bool:
        """End *trees* and remove *gen*'s folder once no recorded session has a process.

        Whether a session is stuck: its folder is then kept, and its lock held, since a
        process may use it. Otherwise the lock is let go once the folder is removed.
        """
        if unregister is not None:
            unregister()
        self._end(trees)
        stuck = not self._clear_stuck()
        if not stuck and gen is not None:
            name = spawn.GENERATION_PREFIX + gen.token
            if self._leaf_fd >= 0:
                _remove_folder(self._leaf_fd, name)
            _close(self._held.pop(name, -1))
        return stuck

    def _stop(self, trigger: str, reason: str, outcome: str = OUTCOME_STOP) -> None:
        global _presence
        running = self._running
        if running is None:
            return
        self._generation += 1
        if outcome == OUTCOME_CRASH:
            after = Snapshot(STATE_FAILED, reason, generation=self._generation)
        else:
            after = Snapshot(STATE_IDLE, reason or TEXT_STOPPED, generation=self._generation)
        # Published before the teardown, so nothing reads it as running while it ends.
        with self._changed:
            self._running = None
            self._snapshot = after
            self._unheard_stop, self._used = self._unheard_stop or self._used, False
            self._changed.notify_all()
        stuck = self._teardown(
            running.apps + running.helpers, running.gen, running.unregister_guard
        )
        self._ports.reset_index()
        _presence = None  # A window read until now may have been one of this desktop.
        detail = f"token={running.gen.token}" + (f" reason={reason}" if reason else "")
        if stuck:
            with self._lock:
                self._unheard_stop = False
            self._ports.audit(OUTCOME_STUCK, trigger, detail)
            return self._refuse(STATE_STUCK, TEXT_STUCK)
        self._ports.audit(outcome, trigger, detail)


def _names(env: Mapping[str, str], running: _Running) -> bool:
    return (
        env.get("DISPLAY") == f":{running.display}"
        and env.get("XAUTHORITY") == running.gen.xauthority
    )


_shared: "Owner | None" = None
_shared_lock = threading.Lock()


def get_shared() -> Owner:
    """The private desktop owner of this process, made on first use."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = Owner()
        return _shared


def peek_shared() -> "Owner | None":
    """The owner when one was made, without making one."""
    with _shared_lock:
        return _shared


def _clear_shared(owner: Owner) -> None:
    global _shared
    with _shared_lock:
        if _shared is owner:
            _shared = None


def gateway_owner() -> "Owner | None":
    """The gateway's owner, made on first use; ``None`` in any other process, as the CLI."""
    if not lifecycle_hooks.in_gateway():
        return None
    return get_shared()


def on_keystone_save() -> None:
    """Read the running predicate again after a save of the keystone, if an owner was made."""
    owner = peek_shared()
    if owner is not None:
        owner.request_reconcile(TRIGGER_SAVE)


def on_sandbox_change() -> None:
    """Read the running predicate again after a change of the sandbox config, if an owner was made."""
    owner = peek_shared()
    if owner is not None:
        owner.request_reconcile(TRIGGER_CONFIG)


def shutdown_shared(*, forget: bool) -> None:
    """Stop this process's owner, if one was made, and with *forget* drop it. Blocking.

    The gateway calls it before an in-place restart and at its cleanup
    (:mod:`.lifecycle_hooks`), which first ends its claim, so no owner starts after.
    """
    with _shared_lock:
        owner = _shared
    if owner is None:
        return
    owner.shutdown()
    if forget:
        _clear_shared(owner)


def current_start() -> int:
    """Which start of the private desktop this process is on; -1 when it has no owner."""
    owner = peek_shared()
    return -1 if owner is None else owner.start_number()


def dispatch_refusal() -> "str | None":
    """Start the private desktop for a tool call while the keystone asks for it.

    ``None`` when the key is off or the desktop runs; otherwise the text the call gets
    (still starting, stopped, latched, stuck, or why it cannot start). A process that
    is not the gateway, such as ``kirocrew computer call``, gets :data:`ERR_GATEWAY_ONLY`:
    the gateway's desktop is not this process's to drive. Waits at most
    :data:`MAX_ENSURE_SECS`. Never raises.
    """
    try:
        if not wanted():
            return None
        snapshot = get_shared().ensure(math.inf, TRIGGER_DISPATCH)
    except Exception:  # noqa: BLE001 -- a start that cannot be asked for refuses the call
        logger.debug("private desktop start for a call failed", exc_info=True)
        return TEXT_NOT_RUNNING
    if snapshot.state == STATE_RUNNING:
        return None
    return snapshot.reason or TEXT_NOT_RUNNING


def status_answer() -> "tuple[bool, str] | None":
    """The native Linux driver's status once its session check found no desktop.

    ``(True, text)`` while the key is on, in any state, or while the offer is open;
    ``(False, reason)`` on a host with no desktop that is refused for good; ``None``
    otherwise. Never starts anything and never raises.
    """
    if backend_mod.platform_id_for_current_os() != PLATFORM_LINUX:
        return None
    try:
        owner = get_shared()
        if wanted():
            snapshot = owner.status()
            if snapshot.state == STATE_RUNNING:
                return True, ""
            return True, snapshot.reason or TEXT_NOT_STARTED
        offer = owner.offer()
    except Exception:  # noqa: BLE001 -- status never raises; the session verdict stands
        logger.debug("private desktop status failed", exc_info=True)
        return None
    if offer.open:
        return True, offer.text
    if offer.no_desktop:
        # A host with no desktop whose offer is closed is refused for good.
        return False, offer.availability.reason
    return None


def offer_refusal(state: "dict | None", backend: Any) -> "str | None":
    """The offer a tool call gets on a Linux gateway with no desktop session, or ``None``.

    Only under the native Linux driver (*backend*), only while the keystone *state*
    (read here when ``None``) leaves the private desktop off, and only while
    :meth:`Owner.offer` is open. A call under any other backend keeps that backend's
    own answer. Never raises.
    """
    if backend_mod.platform_id_for_current_os() != PLATFORM_LINUX:
        return None
    try:
        from kiro_crew.computer_use import enable_state
        from kiro_crew.computer_use.linux_driver import LinuxBackend

        data = enable_state.load_state() if state is None else state
        if enable_state.virtual_desktop(data) or not isinstance(backend, LinuxBackend):
            return None
        return get_shared().offer().text or None
    except Exception:  # noqa: BLE001 -- no offer; the backend's own refusal stands
        logger.debug("private desktop offer failed", exc_info=True)
        return None


#: The states no tool call ends: the person has to act. Each other one ends by itself or
#: with the agent's next call.
_NEEDS_THE_PERSON = frozenset({STATE_LATCHED, STATE_STUCK, STATE_UNAVAILABLE})
#: The last look for a desktop (:func:`_last_look`), and when it was made.
_presence: "tuple[float, bool] | None" = None


def _last_look(
    find: Callable[[], bool], clock: Callable[[], float], *, fresh: bool = False
) -> "tuple[float, bool]":
    """When a desktop was last looked for, and whether *find* found none. Never raises.

    The one copy of that answer: it serves 30 s, and a window that was read counts as a look
    that found one (:func:`window_seen`). *fresh* looks again. A look that fails does not say
    there is none.
    """
    global _presence
    now, seen = clock(), _presence
    if not fresh and seen is not None and now - seen[0] < OFFER_CACHE_SECS:
        return seen
    try:
        none_found = find()
    except Exception:  # noqa: BLE001 -- a desktop that cannot be looked for is not denied
        logger.debug("a desktop session could not be looked for", exc_info=True)
        none_found = False
    newer = _presence
    # Kept unless a window was seen, or a later look began, while this one ran.
    if newer is None or newer is seen or newer[0] < now:
        _presence = newer = (now, none_found)
    return newer


def no_desktop_here(backend: Any) -> "bool | None":
    """Whether the native Linux driver has no desktop until the person acts; else ``None``.

    What the live view says when no call can reach a window. With the private desktop on,
    that is a state no call ends, or a program it needs is missing. With it off, it is a display forwarded over the network,
    which the driver keeps to and cannot use, or no desktop session found
    (:func:`_last_look`). It makes no owner and starts nothing. ``None`` under every other driver,
    which answers for itself. Never raises.
    """
    if backend_mod.platform_id_for_current_os() != PLATFORM_LINUX:
        return None
    try:
        from kiro_crew.computer_use import enable_state
        from kiro_crew.computer_use.linux_driver import LinuxBackend

        if not isinstance(backend, LinuxBackend):
            return None
        if enable_state.virtual_desktop(enable_state.load_state()):
            owner = peek_shared()
            if owner is None:
                return False
            snapshot = owner.status()
            return snapshot.missing or snapshot.state in _NEEDS_THE_PERSON
        if _forwarded_display(os.environ):
            return True
        return _last_look(_no_desktop_found, time.monotonic)[1]
    except Exception:  # noqa: BLE001 -- a desktop that cannot be looked for is not denied
        logger.debug("desktop presence could not be read", exc_info=True)
        return False


def window_seen() -> None:
    """The native driver read a window, so there is a desktop, whatever an earlier look found."""
    global _presence
    _presence = (time.monotonic(), False)


def _program_identity(name: str) -> str:
    try:
        present, _missing = host.find_programs()
        path = present[name]
    except Exception:  # noqa: BLE001 -- an unknown program file matches no earlier check
        return ""
    return host.file_identity(path)


def check_identity(uid: "int | None") -> tuple[tuple[str, str], ...]:
    """What a passed desktop check on the private desktop holds for.

    Nothing only a running desktop can say, so setup names it while it waits too: no
    display number, which may change with each start, and no vendor, which the Xvfb
    program file fixes. The screen, that file and the uid. A check stays valid across
    starts and lapses when Xvfb is replaced.
    """
    return (
        ("private", "1"),
        ("screen", f"{spawn.SCREEN_WIDTH}x{spawn.SCREEN_HEIGHT}x{spawn.SCREEN_DEPTH}"),
        ("xvfb", _program_identity("Xvfb")),
        ("uid", "" if uid is None else str(uid)),
    )
