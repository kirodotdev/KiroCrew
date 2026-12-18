"""``CuaBackend``: Kiro Crew's ``computer_*`` verbs on the upstream driver.

The model-facing contract does not change: element indexes come from OUR walk,
refusals are prose without the ``Error:`` prefix, results are text. This class
maps each verb onto the closed allowlist the supervisor enforces:

=====================  ===============================================
our verb               upstream call
=====================  ===============================================
list_apps/resolve      ``list_windows`` (on-screen), grouped by pid
list_windows           ``list_windows`` (on-screen), narrowed to one app
snapshot               ``get_window_state`` ``tree_format: "elements"``
click (element)        ``click`` by ``element_token``
click (point)          ``get_window_state`` screenshot read, then ``click`` x/y
drag                   same capture read, then ``drag``
type_text / set_value  ``type_text`` / ``set_value`` by ``element_token``
press_key              ``press_key`` by ``element_token`` with modifiers
scroll                 ``scroll`` by ``element_token``
perform_action         ``click`` (press) or right ``click`` (menu)
launch_app             OUR catalog and launcher, never upstream ``launch_app``
=====================  ===============================================

Element tokens are kept per window for the LATEST walk only (the drift
verification walk the service runs before every mutation is the latest), and are
dropped whenever the driver restarts: a token never crosses a generation.

Delivery is always background. ``click_method: "global"`` is refused for a
click and a drag before any capture: the driver's foreground route injects at a
screen point, and nothing this backend reads proves the target window, not a
window kept on top, owns that point. ``sky_click`` refuses by name. A
``background_unavailable`` refusal reaches the model as a typed refusal, naming
``element_index`` for a coordinate click (a drag and an element action have no
alternative). ``effect: "none"`` is reported as not done. Nothing else in the
driver's ``effect`` reaches the result: this backend takes no readback of its own, so
every ok action carries the default Effect line ``service`` adds, whatever the driver
claimed.
"""

from __future__ import annotations

import base64
import binascii
import io
import itertools
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from kiro_crew.computer_use import desktop_session, enable_state, floors, keymap, policy
from kiro_crew.computer_use.backend import ComputerUseBackend, run_launch
from kiro_crew.computer_use.driver_runtime import install as install_mod
from kiro_crew.computer_use.driver_runtime import session as session_mod
from kiro_crew.computer_use.driver_runtime.pin import OS_LINUX, OS_WINDOWS
from kiro_crew.computer_use.driver_runtime.supervisor import (
    DriverError,
    DriverSupervisor,
    OutcomeUnknown,
    get_supervisor,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    DRAG_PATH_STRAIGHT,
    PERMISSION_UNSUPPORTED,
    PLATFORM_LINUX,
    PLATFORM_WINDOWS,
    REFUSAL_UNSUPPORTED,
    TOOL_LIST_WINDOWS,
    AppRef,
    BackendStatus,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    ElementRec,
    KeyParseError,
    LaunchIdentity,
    PermissionProbe,
    Snapshot,
    SnapshotRequest,
    WindowRef,
)
from kiro_crew.computer_use.window_pin import (
    ERR_WINDOW_NOT_FOUND,
)

logger = logging.getLogger(__name__)

#: Upstream tools this backend needs; checked against ``tools/list`` at start.
REQUIRED_TOOLS: frozenset[str] = frozenset(
    {"list_windows", "get_window_state", "click", "type_text", "press_key", "set_value", "scroll"}
)

_PLATFORM_FOR_OS = {
    OS_LINUX: PLATFORM_LINUX,
    OS_WINDOWS: PLATFORM_WINDOWS,
}

#: Walk deadline handed to the driver (it returns a partial tree, flagged, on expiry).
WALK_TIMEOUT_MS = 5000
#: Per-call deadline for the supervisor: the walk deadline plus capture and slack.
SNAPSHOT_CALL_TIMEOUT_SECS = 20.0
ACTION_CALL_TIMEOUT_SECS = 20.0

ERR_NOT_INSTALLED = (
    "The open-source driver is not installed yet. You can install it in Settings -> "
    "Computer Use."
)
#: A curved drag on the upstream driver, which draws only straight strokes.
ERR_CURVED_DRAG = (
    "the open-source driver draws straight drags only, so a '{path}' path was not sent. "
    'Use path "straight", or draw the stroke as several straight drags'
)
ERR_STALE_TOKEN = (
    "element [{index}] is not in the latest walk of this window; call computer_get_state "
    "and use an index from that result"
)
ERR_SKY_CLICK = (
    "click_method 'sky_click' is a macOS-native method this driver does not have; use "
    "'auto' (element press or a background click)"
)
#: ``global`` here: the driver would inject at a screen point no read proves is the target's.
ERR_GLOBAL_POINT = (
    "click_method 'global' is refused on the open-source driver: it sends the {verb} to a "
    "point on the screen, and a window kept on top there (Kiro Crew's own included) "
    "would receive it instead of {app}"
)
HINT_GLOBAL_CLICK = (
    "; address an element by element_index, or leave click_method at its default (a "
    "background click)"
)
HINT_GLOBAL_DRAG = "; leave click_method at its default (a background drag)"
#: The only delivery this backend sends; see ``ERR_GLOBAL_POINT``.
DELIVERY_MODE = "background"
ERR_ACTION_NONE = "the driver reports the {verb} had no effect; nothing changed"
ERR_BACKGROUND_UNAVAILABLE = "this desktop cannot deliver the {verb} in the background ({detail})"
HINT_ELEMENT = "; address an element by element_index instead"
ERR_UNSUPPORTED_KEY = "the key '{key}' is not supported by this driver"
ERR_UNSUPPORTED_ACTION = (
    "the action '{action}' is not supported by this driver; use press, AXPress, "
    "show_menu or AXShowMenu"
)
ERR_NO_WINDOW = "{app} has no on-screen window"

_PRESS_ACTIONS = frozenset({"press", "axpress", "click", "activate", "invoke", "toggle", "select"})
_MENU_ACTIONS = frozenset({"axshowmenu", "show_menu", "showmenu", "menu", "context_menu"})

#: Our canonical key names (``keymap.parse_spec``) to upstream ``press_key`` names.
_KEY_NAMES: dict[str, str] = {
    "return": "return",
    "tab": "tab",
    "escape": "escape",
    "space": "space",
    "spacebar": "space",
    " ": "space",
    # ``delete`` is forward Delete, as the native Windows driver sends it.
    "delete": "delete",
    "backspace": "backspace",
    "forwarddelete": "delete",
    "insert": "insert",
    "home": "home",
    "end": "end",
    "pageup": "pageup",
    "pagedown": "pagedown",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "apostrophe": "'",
    "backslash": "\\",
    "backtick": "`",
    "comma": ",",
    "equals": "=",
    "leftbracket": "[",
    "rightbracket": "]",
    "minus": "-",
    "period": ".",
    "semicolon": ";",
    "slash": "/",
    "keypadenter": "return",
    **{f"f{n}": f"f{n}" for n in range(1, 13)},
    **{f"keypad{n}": str(n) for n in range(10)},
}

#: Canonical modifiers (``keymap.parse_spec``: cmd/super/meta fold into ctrl, the
#: cross-platform intent) for Linux and Windows.
_MODIFIERS: dict[str, dict[str, str]] = {
    OS_LINUX: {"ctrl": "ctrl", "shift": "shift", "alt": "alt", "win": "super"},
    OS_WINDOWS: {"ctrl": "ctrl", "shift": "shift", "alt": "alt", "win": "win"},
}

#: Control types whose secure-ness the Windows tree cannot prove (it does not
#: expose UIA ``IsPassword``). Treated as secure: their value is not shown, they
#: are not typed into, and their window is not captured.
_WINDOWS_UNPROVEN_SECURE_ROLES = frozenset({"edit"})

#: Linux text-entry roles. The driver marks a field secure only by the AT-SPI
#: role ``password text``; a GTK 4 password entry reports a plain ``text box``
#: (measured: zenity --password on GTK 4), and the tree carries no AT-SPI
#: ``protected`` state. GTK disables the copy and cut actions of a text whose
#: content is hidden, so an entry is treated as NOT secure only when it offers
#: one of them; every other entry is secure (fail closed).
_LINUX_TEXT_ENTRY_ROLES = frozenset({"text box", "entry", "text", "editable text"})
_LINUX_PROOF_OF_VISIBLE_TEXT = ("clipboard.copy", "clipboard.cut", "copy", "cut")


def _native_windows_password_free(app: AppRef) -> bool:
    """True only when Kiro Crew's own UI Automation walk proves *app*'s window holds
    no password field (complete walk, ``IsPassword`` read live). Any doubt is False."""
    from kiro_crew.computer_use import snapshot_windows
    from kiro_crew.computer_use.types import MAX_TREE_DEPTH_LIMIT, MAX_TREE_NODES_LIMIT

    try:
        snap = snapshot_windows.build_snapshot(
            app,
            SnapshotRequest(
                max_nodes=MAX_TREE_NODES_LIMIT, max_depth=MAX_TREE_DEPTH_LIMIT, want_image=False
            ),
        )
    except Exception:  # noqa: BLE001 - no proof
        logger.debug("native password cross-check failed", exc_info=True)
        return False
    return not (snap.has_secure or snap.truncated or snap.depth_truncated)


def is_secure_element(os_id: str, entry: Mapping[str, Any]) -> bool:
    """Whether an upstream element must be treated as a secure (password) field."""
    role = str(entry.get("role") or "").lower()
    subrole = str(entry.get("subrole") or "").lower()
    if "password" in role or "secure" in role or "password" in subrole or "secure" in subrole:
        return True
    if entry.get("is_password") is True or entry.get("protected") is True:
        return True
    if os_id == OS_WINDOWS and role in _WINDOWS_UNPROVEN_SECURE_ROLES:
        return True
    if os_id == OS_LINUX and role in _LINUX_TEXT_ENTRY_ROLES:
        actions = {str(a).lower() for a in entry.get("actions") or () if isinstance(a, str)}
        return not any(proof in actions for proof in _LINUX_PROOF_OF_VISIBLE_TEXT)
    return False


def _names_a_password(entry: Mapping[str, Any]) -> bool:
    """A secure signal the tree itself carries (as opposed to an unproven role)."""
    role = str(entry.get("role") or "").lower()
    subrole = str(entry.get("subrole") or "").lower()
    return (
        any(word in role or word in subrole for word in ("password", "secure"))
        or entry.get("is_password") is True
        or entry.get("protected") is True
    )


def _identity(rec: ElementRec) -> "tuple[str, ...]":
    """What a token was walked for: the element's role, subrole, depth, label and
    secure verdict. A field that turned secure since the cached walk (a GTK entry
    whose text was hidden) does not match, so input is never forwarded to it on
    the strength of the older, non-secure record."""
    return (rec.role, rec.subrole, str(rec.depth), rec.title, "secure" if rec.secure else "")


def _clip(text: Any, limit: int) -> str:
    value = "" if text is None else str(text)
    return value if len(value) <= limit else value[:limit] + "…"


#: Windows whose element tokens and bounds are remembered at once. The least
#: recently stored is dropped first, so a long-lived gateway that sees many windows
#: (dialogs, short-lived processes) holds a fixed amount, not one entry per window
#: it ever saw.
MAX_TRACKED_WINDOWS = 64
#: Longest driver element token kept; a longer one is not stored, so its element
#: reads as needing a fresh snapshot rather than holding unbounded driver text.
MAX_TOKEN_CHARS = 512
#: Longest role or subrole an element record keeps; the secure verdict reads the
#: driver's full strings before they are clipped.
MAX_ROLE_CHARS = 64
#: Most action names an element record keeps, and the longest each one may be: the
#: values of ``snapshot_macos.MAX_ACTIONS_PER_NODE`` and
#: ``macos_ffi_ax.MAX_ACTION_NAME_LEN``, macOS-only modules this backend never imports.
MAX_ACTIONS_PER_ELEMENT = 16
MAX_ACTION_NAME_CHARS = 48


def _action_names(raw: Any) -> "tuple[str, ...]":
    """The element's action names, flattened onto one line and bounded like the native walk's."""
    names = (" ".join(a.split())[:MAX_ACTION_NAME_CHARS] for a in raw or () if isinstance(a, str))
    return tuple(itertools.islice((n for n in names if n), MAX_ACTIONS_PER_ELEMENT))


def _remember(cache: "dict[Any, Any]", key: Any, value: Any) -> None:
    """Store *value* as the most recent entry and keep at most MAX_TRACKED_WINDOWS."""
    cache.pop(key, None)
    cache[key] = value
    while len(cache) > MAX_TRACKED_WINDOWS:
        cache.pop(next(iter(cache)))


def _bounds(raw: Any) -> "tuple[float, float, float, float] | None":
    if not isinstance(raw, Mapping):
        return None
    try:
        width = float(raw.get("width", raw.get("w")))
        height = float(raw.get("height", raw.get("h")))
        return (float(raw["x"]), float(raw["y"]), width, height)
    except (KeyError, TypeError, ValueError):
        return None


def _text_of(result: Mapping[str, Any]) -> str:
    parts = [
        str(c.get("text", ""))
        for c in result.get("content") or []
        if isinstance(c, Mapping) and c.get("type") == "text"
    ]
    return " ".join(p.strip() for p in parts if p.strip())


def image_of(result: Mapping[str, Any]) -> bytes:
    """The PNG of a tool result's first inline image content, or ``b""``."""
    for c in result.get("content") or []:
        if isinstance(c, Mapping) and c.get("type") == "image" and isinstance(c.get("data"), str):
            try:
                return base64.b64decode(c["data"], validate=True)
            except (binascii.Error, ValueError):
                return b""
    return b""


def _png_to_jpeg(png: bytes, *, max_px: int, quality: int) -> "tuple[bytes, int, int]":
    from PIL import Image

    with Image.open(io.BytesIO(png)) as img:
        img.load()
        rgb = img.convert("RGB")
    width, height = rgb.size
    scale = min(1.0, max_px / float(max(width, height) or 1))
    if scale < 1.0:
        rgb = rgb.resize((max(1, int(width * scale)), max(1, int(height * scale))))
    out = io.BytesIO()
    rgb.save(out, format="JPEG", quality=max(1, min(int(quality), 95)))
    return out.getvalue(), rgb.size[0], rgb.size[1]


def detect_session(platform: str) -> desktop_session.SessionInfo:
    """The desktop session on *platform* as the upstream driver claims it.

    Its Linux claims are its own (:mod:`.session`); macOS and Windows read the
    same as for every driver.
    """
    return desktop_session.detect(platform, linux=session_mod.detect_linux)


class CuaBackend(ComputerUseBackend):
    """The upstream driver behind the seam. Never raises; thread-safe."""

    confines_points_natively = False

    def __init__(
        self,
        *,
        supervisor: "DriverSupervisor | None" = None,
        home: "str | os.PathLike[str] | None" = None,
        os_id: "str | None" = None,
        session: "Callable[[], desktop_session.SessionInfo] | None" = None,
        launcher: "Mapping[str, Callable[..., Any]] | None" = None,
        launch_timeout: "float | None" = None,
        password_free: "Callable[[AppRef], bool] | None" = None,
    ) -> None:
        self._os = os_id or install_mod.current_os()
        self._home = Path(home) if home is not None else None
        self._supervisor = supervisor
        self._session = session or (lambda: detect_session(self.platform_id))
        #: An injected supervisor (tests, an embedding host) owns its own binary
        #: resolution; only the shared one is gated on the on-disk install.
        self._supervisor_is_default = supervisor is None
        self._launcher = launcher
        self._launch_timeout = launch_timeout
        #: Windows only: proves a window has no password field, because the upstream
        #: tree does not carry ``IsPassword`` (see ``is_secure_element``).
        self._password_free = password_free or _native_windows_password_free
        self._lock = threading.Lock()
        #: (pid, window_id) -> (generation, {our index: element token})
        self._tokens: dict[tuple[int, int], tuple[int, dict[int, tuple[str, tuple[str, ...]]]]] = {}
        #: (pid, window_id) -> screen bounds from the latest read
        self._bounds: dict[tuple[int, int], tuple[float, float, float, float]] = {}
        self._checked_generation = -1
        self._missing_tools: frozenset[str] = frozenset()

    # ── wiring ──

    @property
    def platform_id(self) -> str:
        return _PLATFORM_FOR_OS.get(self._os, "unsupported")

    def _data_home(self) -> Path:
        if self._home is None:
            from kiro_crew.config.paths import data_home

            self._home = Path(data_home())
        return self._home

    @property
    def supervisor(self) -> DriverSupervisor:
        if self._supervisor is None:
            self._supervisor = get_supervisor(self._data_home())
        return self._supervisor

    def _call(
        self, tool: str, args: Mapping[str, Any], *, timeout: float, idempotent: bool = False
    ) -> dict[str, Any]:
        sup = self.supervisor
        if (
            self._supervisor_is_default
            and not install_mod.install_state(self._data_home()).installed
        ):
            # Not "unsupported": the platform is supported, setup is just not done.
            # The message leads with what is missing, so it does not read as permanent.
            failed = install_mod.PROGRESS.error
            raise ComputerUseError(
                f"{ERR_NOT_INSTALLED} The last install failed: {failed}"
                if failed
                else ERR_NOT_INSTALLED
            )
        refusal = self._session_refused()
        if refusal is not None:
            # Never report an empty desktop where the session cannot be seen at all.
            raise ComputerUseError(refusal)
        sup.ensure()
        self._check_tools(sup)
        if tool in self._missing_tools:
            raise ComputerUseError(
                f"this driver build does not provide '{tool}', which Kiro Crew needs for "
                "this action"
            )
        try:
            result = sup.call(tool, args, timeout=timeout, idempotent=idempotent)
        except OutcomeUnknown:
            self._drop_tokens()
            raise
        self._check_tools(sup)
        return result

    def _check_tools(self, sup: DriverSupervisor) -> None:
        generation = sup.generation
        if generation == self._checked_generation:
            return
        self._checked_generation = generation
        self._drop_tokens()
        listed = sup.available_tools()
        self._missing_tools = frozenset(REQUIRED_TOOLS - listed) if listed else frozenset()
        if self._missing_tools:
            logger.warning(
                "computer-use driver is missing tools: %s", ", ".join(sorted(self._missing_tools))
            )

    def _drop_tokens(self) -> None:
        with self._lock:
            self._tokens.clear()

    def _guard(self, label: str, run: Callable[[], DriverResult]) -> DriverResult:
        try:
            return run()
        except DriverError as exc:
            return DriverResult(ok=False, text=str(exc))
        except (ComputerUseError, KeyParseError) as exc:
            return DriverResult(ok=False, text=str(exc))
        except Exception as exc:  # noqa: BLE001 - nothing crosses the seam
            logger.debug("computer-use driver %s failed", label, exc_info=True)
            return DriverResult(
                ok=False, text=f"the open-source driver failed during {label}: {exc}"
            )

    # ── status ──

    def session_refusal(self) -> "str | None":
        """Why the driver cannot reach this session's desktop: the read :meth:`_call` makes."""
        try:
            return self._session_refused()
        except Exception:  # noqa: BLE001 -- a session that cannot be read refuses in the call
            logger.debug("computer-use driver session read failed", exc_info=True)
            return None

    def _session_refused(self) -> "str | None":
        info = self._session()
        if info.supported:
            return None
        reason = info.limitations[0] if info.limitations else info.detail
        return REFUSAL_UNSUPPORTED.format(platform=self.platform_id, reason=reason)

    def session_refusal_for_call(self) -> "str | None":
        """``None``: each call refuses for itself, after it checked the install."""
        return None

    def status(self) -> BackendStatus:
        """Supported wherever a pinned driver exists for this host.

        A driver that is not installed yet, or a session it cannot use, is a
        SETUP state, reported by ``computer_use.setup`` and fixable from the
        Settings page; ``supported=False`` here would hide that page's setup flow.
        ``reason`` still names what is missing, and every tool call refuses until
        it is fixed.
        """
        try:
            from kiro_crew.computer_use.driver_runtime.pin import asset_for

            if self._os not in _PLATFORM_FOR_OS or asset_for(self._os) is None:
                return BackendStatus(
                    False,
                    self.platform_id,
                    "this operating system and CPU have no open-source driver",
                )
            if not install_mod.install_state(self._data_home()).installed:
                return BackendStatus(True, self.platform_id, ERR_NOT_INSTALLED)
            info = self._session()
            if not info.supported:
                reason = info.limitations[0] if info.limitations else info.detail
                return BackendStatus(True, self.platform_id, reason)
            return BackendStatus(True, self.platform_id, "")
        except Exception as exc:  # noqa: BLE001
            return BackendStatus(False, self.platform_id, f"the driver status is unknown ({exc})")

    def probe_permissions(self) -> PermissionProbe:
        """Linux and Windows grant nothing per app: there is no permission to probe.

        Never starts or calls the driver (this runs in short-lived probe processes).
        """
        return PermissionProbe(PERMISSION_UNSUPPORTED, PERMISSION_UNSUPPORTED)

    # ── windows ──

    def _windows(self) -> "list[AppRef]":
        return [ref for ref, _rect in self._listed()]

    def _listed(self) -> "list[tuple[AppRef, tuple[float, float, float, float] | None]]":
        """Each on-screen window as a ref, with the screen rect this read reported."""
        result = self._call("list_windows", {"on_screen_only": True}, timeout=15.0, idempotent=True)
        if result.get("isError"):
            raise ComputerUseError(_text_of(result) or "the driver could not list windows")
        records = (result.get("structuredContent") or {}).get("windows") or []
        refs: list[tuple[AppRef, tuple[float, float, float, float] | None]] = []
        for rec in records:
            if not isinstance(rec, Mapping):
                continue
            pid = rec.get("pid")
            wid = rec.get("window_id")
            if not isinstance(pid, int) or not isinstance(wid, int) or pid <= 0:
                continue
            name = str(rec.get("app_name") or rec.get("owner") or "").strip()
            bundle = str(rec.get("bundle_id") or "").strip()
            if not name and not bundle:
                continue
            ref = AppRef(
                name=name or bundle,
                pid=pid,
                bundle_id=bundle,
                window_id=wid,
                # Not clipped: the deny floor substring-matches the whole title.
                window_title=str(rec.get("title") or ""),
            )
            bounds = _bounds(rec.get("bounds")) or _bounds(rec)
            if bounds is not None:
                with self._lock:
                    _remember(self._bounds, (pid, wid), bounds)
            refs.append((ref, bounds))
        return refs

    def _per_process(self, windows: "list[AppRef]") -> "list[AppRef]":
        """One target per process on Linux; one per WINDOW on Windows,
        where a process (a browser) owns several top-level windows that the native
        backend lists and addresses by title separately. A name match that hits
        several still goes through ``floors.representative_window`` in ``_find``,
        so a denied window of the same process cannot be dodged."""
        grouped: dict[tuple[int, int], list[AppRef]] = {}
        for ref in windows:
            key = (ref.pid, ref.window_id if self._os == OS_WINDOWS else 0)
            grouped.setdefault(key, []).append(ref)
        out: list[AppRef] = []
        for refs in grouped.values():
            chosen = floors.representative_window(refs)
            if chosen is not None:
                out.append(chosen)
        return out

    def list_apps(self) -> DriverResult:
        return self._guard(
            "list_apps",
            lambda: DriverResult(ok=True, apps=tuple(self._per_process(self._windows()))),
        )

    def _find(self, query: str, windows: "list[AppRef] | None" = None) -> "AppRef | None":
        wanted = query.strip().casefold()
        if not wanted:
            return None
        apps = self._per_process(self._windows() if windows is None else windows)
        for match in (
            lambda a: a.name.casefold() == wanted or a.bundle_id.casefold() == wanted,
            lambda a: a.window_title.casefold() == wanted,
            lambda a: a.name.casefold().startswith(wanted),
        ):
            hits = [a for a in apps if match(a)]
            if len(hits) == 1:
                return hits[0]
            if hits:
                # Several processes answer to the name: prefer a denied title so the
                # self-window refusal cannot be dodged, else the first.
                return floors.representative_window(hits)
        return None

    def _find_launched(self, who: LaunchIdentity) -> "AppRef | None":
        """The on-screen window of the app a launch resolved to, by its OS identity.

        Matches ``who.key`` (Linux: the vetted program's basename, or the wrapped
        app for an ``env`` / Snap / Flatpak entry; Windows: the executable)
        against the window's process name or bundle id, and on Linux against the
        basename of the process's own executable and its Flatpak app id. Never
        the display name: a window of another app whose title or name merely
        equals "Calculator" is not the app that was launched.
        """
        key = who.key.strip().casefold()
        if not key:
            return None
        hits = [
            a
            for a in self._per_process(self._windows())
            if key in (a.name.casefold(), a.bundle_id.casefold())
            or self._exe_name(a.pid) == key
            or self._flatpak_id(a.pid) == key
        ]
        if not hits:
            return None
        return hits[0] if len(hits) == 1 else floors.representative_window(hits)

    def _flatpak_id(self, pid: int) -> str:
        """*pid*'s Flatpak app id (Linux), casefolded, or ``""``."""
        if self._os != OS_LINUX:
            return ""
        from kiro_crew.computer_use import launch_linux

        return launch_linux.flatpak_app_id(pid).casefold()

    def _exe_name(self, pid: int) -> str:
        """Basename of *pid*'s executable (Linux ``/proc``), casefolded, or ``""``."""
        if self._os != OS_LINUX or pid <= 0:
            return ""
        try:
            return os.path.basename(os.readlink(f"/proc/{pid}/exe")).casefold()
        except OSError:
            return ""

    def resolve_app(self, query: str) -> DriverResult:
        def run() -> DriverResult:
            found = self._find(query)
            if found is None:
                return DriverResult(
                    ok=False,
                    text=f"no application named '{query}' has an on-screen window; "
                    "call computer_list_apps to see what is running",
                )
            return DriverResult(ok=True, app=found)

        return self._guard("resolve_app", run)

    def list_windows(self, app: AppRef) -> DriverResult:
        """The on-screen windows of *app*, in the order the driver lists them.

        The windows :meth:`list_apps` would group into *app*: on Linux every window of
        its pid; on Windows, where each window is its own target, the windows of its pid
        that carry the same name and bundle id, so an unrelated app behind one broker
        process is not listed as one of *app*'s windows.
        """

        def run() -> DriverResult:
            windows = tuple(
                WindowRef(window_id=ref.window_id, title=ref.window_title, bounds=rect, app=ref)
                for ref, rect in self._listed()
                if self._same_target(ref, app)
            )
            return DriverResult(ok=True, windows=windows)

        return self._guard("list_windows", run)

    def _same_target(self, ref: AppRef, app: AppRef) -> bool:
        """Whether the listed window *ref* is one :meth:`list_apps` groups into *app*."""
        if ref.pid != app.pid:
            return False
        return self._os != OS_WINDOWS or (ref.name, ref.bundle_id) == (app.name, app.bundle_id)

    def resolve_window(self, app: AppRef, window_id: int) -> DriverResult:
        """*app* narrowed to its window *window_id*, marked ``pinned_window``.

        Only a listed window of the same target qualifies (:meth:`_same_target`):
        window ids are recycled, so the id alone proves nothing. On Linux, where
        :meth:`list_apps` lets a denied title stand for the whole process
        (``floors.representative_window``), a denied window of the process is returned
        unpinned instead, and the target policy refuses it. On Windows each window is
        its own target, as in the built-in driver. A pinned walk the driver answers for
        another window is refused (:meth:`_read_window`).
        """

        def run() -> DriverResult:
            mine = [ref for ref, _rect in self._listed() if self._same_target(ref, app)]
            if self._os != OS_WINDOWS:
                bot_name = enable_state.dashboard_bot_name()
                for ref in mine:
                    if policy.title_is_denied(ref.window_title, bot_name):
                        return DriverResult(
                            ok=True,
                            app=replace(
                                app, window_id=ref.window_id, window_title=ref.window_title
                            ),
                        )
            for ref in mine:
                if ref.window_id == int(window_id):
                    return DriverResult(
                        ok=True,
                        app=replace(
                            app,
                            window_id=ref.window_id,
                            window_title=ref.window_title,
                            pinned_window=True,
                        ),
                    )
            return DriverResult(
                ok=False,
                text=ERR_WINDOW_NOT_FOUND.format(
                    window_id=window_id, app=app.name, tool=TOOL_LIST_WINDOWS
                ),
            )

        return self._guard("resolve_window", run)

    def window_bounds(self, app: AppRef) -> "tuple[float, float, float, float] | None":
        with self._lock:
            return self._bounds.get((app.pid, app.window_id))

    # ── launch ──

    def _launch_functions(self) -> Mapping[str, Callable[..., Any]]:
        if self._launcher is not None:
            return self._launcher
        if self._os == OS_LINUX:
            from kiro_crew.computer_use import launch_linux

            return {
                "resolve": launch_linux.resolve_target,
                "identity": launch_linux.target_identity,
                "spawn": lambda target: launch_linux.spawn_detached(
                    target, launch_linux.spawn_env(os.environ)
                ),
            }
        from kiro_crew.computer_use import launch_windows

        return {
            "resolve": launch_windows.resolve_target,
            "identity": launch_windows.target_identity,
            "spawn": launch_windows.spawn_detached,
        }

    def launch_app(
        self,
        query: str,
        *,
        permit: "Callable[[LaunchIdentity], str | None] | None" = None,
        refuse_launched: "Callable[[AppRef], str | None] | None" = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            # ``service.launch_app`` has refused a path, a flag and a URL. The downloaded
            # driver's own launch accepts a command line (see ``launch_linux``), so a query
            # holding shell syntax is refused here too, although the launch below
            # resolves through the in-tree catalog and never calls the driver's.
            refusal = floors.check_launch_query(query, shell_syntax=True)
            if refusal:
                return DriverResult(ok=False, text=refusal)
            fns = self._launch_functions()
            kwargs: dict[str, Any] = {}
            if self._launch_timeout is not None:
                kwargs["window_timeout"] = self._launch_timeout
            return run_launch(
                query,
                resolve=fns["resolve"],
                find=lambda name: self._find(name),
                find_launched=self._find_launched,
                spawn=fns["spawn"],
                permit=permit,
                identity=fns.get("identity"),
                refuse_launched=refuse_launched,
                **kwargs,
            )

        return self._guard("launch_app", run)

    # ── observation ──

    def _read_window(self, app: AppRef, req: SnapshotRequest) -> Snapshot:
        # No ``max_depth``: the driver reports a depth-capped walk as complete, so
        # ``_to_snapshot`` applies the depth to the report instead.
        args: dict[str, Any] = {
            "pid": app.pid,
            "tree_format": "elements",
            "include_screenshot": bool(req.want_image),
            "max_elements": int(req.max_nodes),
            "timeout_ms": WALK_TIMEOUT_MS,
        }
        if app.window_id:
            args["window_id"] = app.window_id
        if req.want_image:
            # The PNG comes back inline (never ``screenshot_out_file``): a file
            # would exist, readable by the agent's sandbox, before the
            # secure-field floor in ``_to_snapshot`` decides it may be shown.
            args["max_image_dimension"] = 0
        result = self._call(
            "get_window_state", args, timeout=SNAPSHOT_CALL_TIMEOUT_SECS, idempotent=True
        )
        if result.get("isError"):
            raise ComputerUseError(_text_of(result) or "the driver could not read the window")
        sc = result.get("structuredContent") or {}
        answered = sc.get("window_id")
        if app.pinned_window and isinstance(answered, int) and answered != app.window_id:
            # The driver read another window of the process (the pinned one has gone):
            # never shown as the window the caller chose.
            raise ComputerUseError(
                ERR_WINDOW_NOT_FOUND.format(
                    window_id=app.window_id, app=app.name, tool=TOOL_LIST_WINDOWS
                )
            )
        png = image_of(result) if req.want_image else b""
        return self._to_snapshot(app, req, sc, png)

    def _to_snapshot(
        self, app: AppRef, req: SnapshotRequest, sc: Mapping[str, Any], png: bytes
    ) -> Snapshot:
        wid = sc.get("window_id") if isinstance(sc.get("window_id"), int) else app.window_id
        target = AppRef(
            # Not clipped: without a bundle id the name is the snapshot cache key.
            name=str(sc.get("app_name") or app.name),
            pid=app.pid,
            bundle_id=app.bundle_id,
            window_id=int(wid or 0),
            window_title=_clip(sc.get("window_title") or app.window_title, req.text_limit),
        )
        elements: list[ElementRec] = []
        # Each token keeps the identity of the element it was walked for, so a
        # later walk by another session that re-indexes the window cannot hand
        # this session's verified index a different control's token.
        tokens: dict[int, tuple[str, tuple[str, ...]]] = {}
        raw_elements = [e for e in sc.get("elements") or [] if isinstance(e, Mapping)]
        unproven = self._os == OS_WINDOWS and any(
            str(e.get("role") or "").lower() in _WINDOWS_UNPROVEN_SECURE_ROLES for e in raw_elements
        )
        proven_free = unproven and self._password_free(target)
        depth_truncated = unreported_secure = False
        for raw in raw_elements:
            secure = is_secure_element(self._os, raw)
            if secure and proven_free and not _names_a_password(raw):
                secure = False
            depth = int(raw.get("depth") or 0)
            if depth > req.max_depth:
                # Not reported, yet a secure one still withholds the capture.
                depth_truncated = True
                unreported_secure = unreported_secure or secure
                continue
            index = len(elements)
            frame = _bounds(raw.get("frame"))
            traits = tuple(t for t in ("selected",) if raw.get(t) is True)
            token = raw.get("element_token")
            rec = ElementRec(
                index=index,
                role=_clip(raw.get("role") or "", MAX_ROLE_CHARS),
                subrole=_clip(raw.get("subrole") or "", MAX_ROLE_CHARS),
                title=_clip(raw.get("label") or raw.get("title"), req.text_limit),
                value="" if secure else _clip(raw.get("value"), req.text_limit),
                actions=_action_names(raw.get("actions")),
                depth=depth,
                secure=secure,
                enabled=raw.get("enabled") is not False,
                frame=frame,
                traits=traits,
                focused=raw.get("focused") is True,
            )
            if isinstance(token, str) and token and len(token) <= MAX_TOKEN_CHARS:
                if index < req.max_nodes:
                    tokens[index] = (token, _identity(rec))
            elements.append(rec)
        truncated = (
            sc.get("truncated") is True
            or sc.get("elements_complete") is False
            or sc.get("degraded") is True
            or len(elements) > req.max_nodes
        )
        elements = elements[: req.max_nodes]
        bounds = _bounds(sc.get("window_bounds"))
        if bounds is not None:
            with self._lock:
                _remember(self._bounds, (target.pid, target.window_id), bounds)
        generation = self.supervisor.generation
        with self._lock:
            if (app.pid, app.window_id) != (target.pid, target.window_id):
                _remember(self._tokens, (app.pid, app.window_id), (generation, tokens))
            _remember(self._tokens, (target.pid, target.window_id), (generation, tokens))
        snap = Snapshot(
            app=target,
            elements=tuple(elements),
            window_title=target.window_title,
            captured_at=time.monotonic(),
            truncated=truncated,
            depth_truncated=depth_truncated,
            has_secure=unreported_secure or any(e.secure for e in elements),
            window_bounds=bounds,
        )
        if png and floors.screenshot_permitted(snap):
            try:
                jpeg, width, height = _png_to_jpeg(
                    png, max_px=req.image_max_px, quality=req.image_quality
                )
                from dataclasses import replace

                snap = replace(snap, image_jpeg=jpeg, image_width=width, image_height=height)
            except Exception:  # noqa: BLE001 - the tree is the primary channel
                logger.debug("computer-use screenshot conversion failed", exc_info=True)
        return snap

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        return self._guard(
            "snapshot", lambda: DriverResult(ok=True, snapshot=self._read_window(app, req))
        )

    # ── actions ──

    def _token(self, app: AppRef, rec: ElementRec) -> str:
        # The element verbs take the model's walk ``budget`` and leave it unused: an
        # index resolves to the token the shown walk minted, never through a re-walk
        # that a different budget could number differently.
        with self._lock:
            entry = self._tokens.get((app.pid, app.window_id))
        if entry is None or entry[0] != self.supervisor.generation or rec.index not in entry[1]:
            raise ComputerUseError(ERR_STALE_TOKEN.format(index=rec.index))
        token, identity = entry[1][rec.index]
        if identity != _identity(rec):
            # The window was walked again (by any session) and this index now
            # names another element: refuse rather than act on it.
            raise ComputerUseError(ERR_STALE_TOKEN.format(index=rec.index))
        return token

    def _act(self, verb: str, tool: str, args: Mapping[str, Any], *, element: bool) -> DriverResult:
        result = self._call(tool, args, timeout=ACTION_CALL_TIMEOUT_SECS)
        sc = result.get("structuredContent") or {}
        text = _text_of(result)
        if result.get("isError"):
            code = str(sc.get("code") or (sc.get("refusal") or {}).get("code") or "")
            if code == "background_unavailable":
                detail = str(sc.get("detail") or "no focus-free input route")
                # Only a coordinate click has another form; a drag and an element
                # action (``perform_action`` included) have none.
                hint = HINT_ELEMENT if not element and tool == "click" else ""
                return DriverResult(
                    ok=False,
                    text=ERR_BACKGROUND_UNAVAILABLE.format(verb=verb, detail=detail) + hint,
                )
            if code == "stale_element_token":
                self._drop_tokens()
            return DriverResult(ok=False, text=text or f"the driver refused the {verb}")
        effect = str(sc.get("effect") or "")
        if effect == "none":
            return DriverResult(ok=False, text=ERR_ACTION_NONE.format(verb=verb))
        # No ``DriverResult.effect``: the driver's own claim is not a readback this
        # backend took, so the result reads the default Effect line.
        return DriverResult(ok=True, text=str(sc.get("summary") or text or f"{verb} sent"))

    def _capture_frame(
        self, app: AppRef, points: "tuple[tuple[float, float], ...]" = ()
    ) -> "tuple[float, float, float, float, float]":
        """Read the window with a screenshot so x/y can be grounded; return bounds + scale."""
        # Inline, never a file: only the capture's size is used, and the pixels
        # are dropped with the result.
        args = {
            "pid": app.pid,
            "window_id": app.window_id,
            "include_screenshot": True,
            "include_accessibility_tree": False,
            "max_image_dimension": 0,
        }
        result = self._call(
            "get_window_state", args, timeout=SNAPSHOT_CALL_TIMEOUT_SECS, idempotent=True
        )
        if result.get("isError"):
            raise ComputerUseError(_text_of(result) or "the driver could not read the window")
        sc = result.get("structuredContent") or {}
        bounds = _bounds(sc.get("window_bounds")) or self.window_bounds(app)
        if bounds is None:
            raise ComputerUseError(floors.ERR_POINT_UNCONFINED.format(app=app.name))
        # The floor above the seam checked *points* against the last bounds it
        # saw; the window may have moved or shrunk since. Check again against
        # the bounds this gesture is mapped through, so it is never aimed outside
        # the window.
        refusal = floors.check_point_in_window(app, bounds, points)
        if refusal is not None:
            raise ComputerUseError(refusal)
        with self._lock:
            _remember(self._bounds, (app.pid, app.window_id), bounds)
        width = sc.get("screenshot_width")
        scale = (
            float(width) / bounds[2] if isinstance(width, (int, float)) and bounds[2] > 0 else 1.0
        )
        self._drop_tokens()
        return (*bounds, scale)

    @staticmethod
    def _local(
        frame: "tuple[float, float, float, float, float]", point: "tuple[float, float]"
    ) -> dict[str, float]:
        x, y, _w, _h, scale = frame
        return {"x": round((point[0] - x) * scale, 2), "y": round((point[1] - y) * scale, 2)}

    def click(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        req: ClickRequest,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            if req.method == CLICK_METHOD_SKY_CLICK:
                return DriverResult(ok=False, text=ERR_SKY_CLICK)
            args: dict[str, Any] = {"pid": app.pid, "button": req.button, "count": req.count}
            if rec is not None and req.point is None:
                args["element_token"] = self._token(app, rec)
                return self._act("click", "click", args, element=True)
            if req.point is None:
                return DriverResult(ok=False, text="a coordinate click needs x and y")
            if req.method == CLICK_METHOD_GLOBAL:
                refusal = ERR_GLOBAL_POINT.format(verb="click", app=app.name)
                return DriverResult(ok=False, text=refusal + HINT_GLOBAL_CLICK)
            if req.method != CLICK_METHOD_APP_POST:
                return DriverResult(
                    ok=False, text=f"click_method '{req.method}' needs an element_index"
                )
            frame = self._capture_frame(app, (req.point,))
            args.update(self._local(frame, req.point))
            args["window_id"] = app.window_id
            args["delivery_mode"] = DELIVERY_MODE
            return self._act("click", "click", args, element=False)

        return self._guard("click", run)

    def drag(self, app: AppRef, req: DragRequest) -> DriverResult:
        def run() -> DriverResult:
            if req.method == CLICK_METHOD_SKY_CLICK:
                return DriverResult(ok=False, text=ERR_SKY_CLICK)
            if req.method == CLICK_METHOD_ACCESSIBILITY:
                return DriverResult(ok=False, text="a drag has no accessibility form; use x/y")
            if req.method == CLICK_METHOD_GLOBAL:
                refusal = ERR_GLOBAL_POINT.format(verb="drag", app=app.name)
                return DriverResult(ok=False, text=refusal + HINT_GLOBAL_DRAG)
            if req.path != DRAG_PATH_STRAIGHT:
                # The upstream drag takes endpoints and a step count only; a curved
                # stroke would silently become a straight one. Refuse before input.
                return DriverResult(ok=False, text=ERR_CURVED_DRAG.format(path=req.path))
            frame = self._capture_frame(app, (req.start, req.end))
            start = self._local(frame, req.start)
            end = self._local(frame, req.end)
            args = {
                "pid": app.pid,
                "window_id": app.window_id,
                "from_x": start["x"],
                "from_y": start["y"],
                "to_x": end["x"],
                "to_y": end["y"],
                "button": req.button,
                "steps": max(1, int(req.steps)),
                "delivery_mode": DELIVERY_MODE,
            }
            return self._act("drag", "drag", args, element=False)

        return self._guard("drag", run)

    def type_text(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        text: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            # ``tools._ELEMENT_REQUIRED_TOOLS`` refuses an indexless call first.
            assert rec is not None
            args = {"pid": app.pid, "element_token": self._token(app, rec), "text": text}
            return self._act("typing", "type_text", args, element=True)

        return self._guard("type_text", run)

    def _key_args(self, key: str) -> dict[str, Any]:
        spec = keymap.parse_spec(key)
        name = _KEY_NAMES.get(spec.key)
        if name is None and len(spec.key) == 1 and spec.key.isascii() and spec.key.isprintable():
            name = spec.key
        if name is None:
            raise ComputerUseError(ERR_UNSUPPORTED_KEY.format(key=key))
        mods: list[str] = []
        table = _MODIFIERS.get(self._os, _MODIFIERS[OS_LINUX])
        for mod in sorted(spec.modifiers):
            mapped = table.get(mod)
            if mapped is None:
                raise ComputerUseError(ERR_UNSUPPORTED_KEY.format(key=key))
            mods.append(mapped)
        args: dict[str, Any] = {"key": name}
        if mods:
            args["modifiers"] = mods
        return args

    def press_key(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        key: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            assert rec is not None  # refused in ``tools`` first, as for type_text
            args = {"pid": app.pid, "element_token": self._token(app, rec), **self._key_args(key)}
            return self._act("key press", "press_key", args, element=True)

        return self._guard("press_key", run)

    def set_value(
        self,
        app: AppRef,
        rec: ElementRec,
        value: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            args = {"pid": app.pid, "element_token": self._token(app, rec), "value": value}
            return self._act("value change", "set_value", args, element=True)

        return self._guard("set_value", run)

    def scroll(
        self,
        app: AppRef,
        rec: ElementRec,
        direction: str,
        pages: float,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            args = {
                "pid": app.pid,
                "element_token": self._token(app, rec),
                "direction": direction,
                "by": "page",
                "amount": max(1, int(round(pages))),
            }
            return self._act("scroll", "scroll", args, element=True)

        return self._guard("scroll", run)

    def perform_action(
        self,
        app: AppRef,
        rec: ElementRec,
        action: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            name = action.strip().lower()
            if name in _PRESS_ACTIONS:
                button = "left"
            elif name in _MENU_ACTIONS:
                button = "right"
            else:
                return DriverResult(ok=False, text=ERR_UNSUPPORTED_ACTION.format(action=action))
            args = {"pid": app.pid, "element_token": self._token(app, rec), "button": button}
            return self._act(action, "click", args, element=True)

        return self._guard("perform_action", run)

    def close(self) -> None:
        self._drop_tokens()


__all__ = ["CuaBackend", "REQUIRED_TOOLS", "detect_session", "is_secure_element"]
