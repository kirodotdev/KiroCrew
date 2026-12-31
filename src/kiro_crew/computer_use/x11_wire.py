"""A stdlib X11 wire client for the native Linux computer-use driver.

The driver talks to the X server over its local socket itself, with no native
library. So nothing in the gateway can call ``exit()``, install a process-global
error handler or write ``XAUTHORITY``, and every connect, send and receive is
bounded by a deadline.

Layouts follow the X Window System Protocol (X11R7.7: "Connection Setup",
"Requests", "Events", "Errors" and Appendix B "Encoding"), the XTEST 2.2 and
X-Resource 1.2 extension protocols, and libXau's authority file format. Every
request is sent in little-endian client byte order, so every reply, error, event
and property value the server sends back is little-endian too.

One :class:`X11Connection` serves one dispatch. It keeps no atom cache and no
state past :meth:`X11Connection.close`, so a server restart between two
dispatches cannot leave a stale atom or resource id behind. It is not
thread-safe: exactly one caller uses it at a time.

The MIT-MAGIC-COOKIE-1 cookie is read from the authority file, sent in the setup
request and dropped. It never reaches a log line, an error text, a repr or the
environment.
"""

from __future__ import annotations

import os
import socket
import stat
import struct
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Mapping

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read

Clock = Callable[[], float]

#: Seconds one request may take, send and reply together. A dispatch deadline
#: that ends sooner wins.
REQUEST_TIMEOUT_SECS = 2.0
#: The largest reply accepted: a 4096 x 4096 GetImage at 32 bits per pixel. A
#: bigger length field is a broken or hostile server, and reading it would mean
#: allocating whatever it claims.
MAX_REPLY_BYTES = 32 + 4 * 4096 * 4096
#: Where a local X server listens for display ``:N``, as ``X<N>``. The X11
#: protocol fixes this path; ``platform_compat`` owns it with the other POSIX
#: facts.
X11_UNIX_DIR = platform_compat._X11_SOCKET_DIR
COOKIE_NAME = "MIT-MAGIC-COOKIE-1"
COOKIE_LENGTH = 16
FAMILY_LOCAL = 256
FAMILY_WILD = 65535
#: An authority file holds a handful of 50-byte entries; one past a megabyte is
#: not an authority file.
MAX_XAUTHORITY_BYTES = 1 << 20

BYTE_ORDER_LSB = 0x6C
PROTOCOL_MAJOR = 11
PROTOCOL_MINOR = 0

# Core request opcodes.
OP_GET_WINDOW_ATTRIBUTES = 3
OP_CONFIGURE_WINDOW = 12
OP_GET_GEOMETRY = 14
OP_QUERY_TREE = 15
OP_INTERN_ATOM = 16
OP_GET_PROPERTY = 20
OP_SEND_EVENT = 25
OP_GRAB_POINTER = 26
OP_UNGRAB_POINTER = 27
OP_GRAB_KEYBOARD = 31
OP_UNGRAB_KEYBOARD = 32
OP_QUERY_POINTER = 38
OP_TRANSLATE_COORDINATES = 40
OP_SET_INPUT_FOCUS = 42
OP_GET_INPUT_FOCUS = 43
OP_GET_IMAGE = 73
OP_QUERY_EXTENSION = 98
OP_GET_KEYBOARD_MAPPING = 101
OP_GET_MODIFIER_MAPPING = 119

# Extension names and minor opcodes.
#: ConfigureWindow value-mask bits: the window's x and y in its parent.
CONFIGURE_X = 0x1
CONFIGURE_Y = 0x2
_INT16_MIN = -0x8000
_INT16_MAX = 0x7FFF

EXT_XTEST = "XTEST"
EXT_XRES = "X-Resource"
EXT_XWAYLAND = "XWAYLAND"
XTEST_GET_VERSION = 0
XTEST_FAKE_INPUT = 2
XTEST_VERSION = (2, 2)
XRES_QUERY_VERSION = 0
XRES_QUERY_CLIENT_IDS = 4
XRES_VERSION = (1, 2)
XRES_CLIENT_XID_MASK = 1
XRES_LOCAL_CLIENT_PID_MASK = 2

# Window state and class values.
MAP_UNMAPPED = 0
MAP_UNVIEWABLE = 1
MAP_VIEWABLE = 2
CLASS_INPUT_OUTPUT = 1
CLASS_INPUT_ONLY = 2
REVERT_TO_NONE = 0
REVERT_TO_POINTER_ROOT = 1
REVERT_TO_PARENT = 2
ZPIXMAP = 2
GRAB_MODE_ASYNC = 1
#: GrabKeyboard and GrabPointer reply status.
GRAB_SUCCESS = 0
GRAB_ALREADY_GRABBED = 1
GRAB_INVALID_TIME = 2
GRAB_NOT_VIEWABLE = 3
GRAB_FROZEN = 4

# Event codes.
KEY_PRESS = 2
KEY_RELEASE = 3
BUTTON_PRESS = 4
BUTTON_RELEASE = 5
MOTION_NOTIFY = 6
GENERIC_EVENT = 35
SEND_EVENT_BIT = 0x80
FAKE_INPUT_TYPES = frozenset({KEY_PRESS, KEY_RELEASE, BUTTON_PRESS, BUTTON_RELEASE, MOTION_NOTIFY})

# Predefined atoms.
ATOM_ATOM = 4
ATOM_CARDINAL = 6
ATOM_INTEGER = 19
ATOM_STRING = 31
ATOM_WINDOW = 33
ATOM_WM_CLIENT_MACHINE = 36
ATOM_WM_NAME = 39
ATOM_WM_CLASS = 67

ERROR_NAMES: Mapping[int, str] = {
    1: "BadRequest",
    2: "BadValue",
    3: "BadWindow",
    4: "BadPixmap",
    5: "BadAtom",
    6: "BadCursor",
    7: "BadFont",
    8: "BadMatch",
    9: "BadDrawable",
    10: "BadAccess",
    11: "BadAlloc",
    12: "BadColor",
    13: "BadGC",
    14: "BadIDChoice",
    15: "BadName",
    16: "BadLength",
    17: "BadImplementation",
}

# X11DisplayError kinds. str(exc) is the kind.
DISPLAY_TCP = "TCP"
DISPLAY_PATH = "path"
DISPLAY_MALFORMED = "malformed"
DISPLAY_SCREEN = "screen"
DISPLAY_MISSING = "no DISPLAY"

_PACKET_SIZE = 32
_SETUP_STATUS_FAILED = 0
_SETUP_STATUS_SUCCESS = 1
_SETUP_STATUS_AUTHENTICATE = 2
_DIGITS = frozenset("0123456789")
#: A display or screen number longer than this is not one a server listens on.
_MAX_NUMBER_DIGITS = 9
_MAX_REASON_CHARS = 200
_MAX_NAME_BYTES = 0xFFFF
#: Replies carry only the low 16 bits of a sequence number. After this many
#: requests with no reply in between, a round trip resynchronises the count
#: before an error could name an ambiguous request.
_MAX_UNSYNCED_REQUESTS = 0xFF00
#: Small reads take what is already waiting, up to this much, in one call.
_RECV_CHUNK = 4096


class X11Error(Exception):
    """Base of every error this module raises about the X server."""


class X11DisplayError(X11Error):
    """DISPLAY is missing, malformed, TCP, a path form, or names no screen.

    ``kind`` is one of the ``DISPLAY_*`` values, and ``str(exc)`` is the kind.
    """

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class X11ConnectError(X11Error):
    """Nothing could be connected to at the display's local socket."""


class X11ForeignSocket(X11ConnectError):
    """The display's abstract socket belongs to another user, and its path answered nothing.

    Also raised at once when a display has a peer guard (:func:`register_peer_guard`)
    and the listener a candidate reached fails it. ``linux_session`` gives it its own
    refusal, so the operator learns why.
    """


class X11RefusedSocket(X11ConnectError):
    """The display's abstract listener was not used, and its path answered nothing.

    ``reason`` is ``desktop_peer``'s phrase for it: the agent's sandbox started it, or
    where it was started could not be read. ``linux_session`` names it in its refusal.
    """

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class X11AuthError(X11Error):
    """The server answered the setup with Failed or Authenticate.

    ``reason`` is the server's text, cut to printable ASCII and 200 characters.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class X11Timeout(X11Error):
    """A bound passed. The connection is closed and nothing is re-sent."""


class X11ConnectionLost(X11Error):
    """EOF, reset, an oversized or malformed packet, or a sequence mismatch.

    The connection is closed.
    """


class X11RequestError(X11Error):
    """The server answered a request with a protocol error."""

    def __init__(self, *, code: int, major: int, minor: int, resource: int, sequence: int) -> None:
        self.code = code
        self.major = major
        self.minor = minor
        self.resource = resource
        self.sequence = sequence
        self.name = ERROR_NAMES.get(code, f"error {code}")
        super().__init__(f"{self.name} from request {major}.{minor}")


class _Malformed(Exception):
    """A packet whose fields do not fit its length. Never leaves this module."""


# Display and authority.


@dataclass(frozen=True)
class DisplayAddress:
    number: int
    screen: int
    raw: str


def _ascii_number(text: str) -> int | None:
    if not text or len(text) > _MAX_NUMBER_DIGITS or not all(c in _DIGITS for c in text):
        return None
    return int(text)


def parse_display(value: str) -> DisplayAddress:
    """Parse a local DISPLAY: ``:N``, ``:N.S``, ``unix:N`` or ``unix:N.S``.

    Every other host form reaches a server some other way than this computer's
    local socket ("localhost:0" is TCP, "host::0" is DECnet), so it raises with
    kind ``TCP``. A path form (XQuartz's launchd socket) raises with kind
    ``path``; anything else raises with kind ``malformed``.
    """
    if not value:
        raise X11DisplayError(DISPLAY_MALFORMED)
    if value.startswith("/"):
        raise X11DisplayError(DISPLAY_PATH)
    host, sep, rest = value.rpartition(":")
    if not sep:
        raise X11DisplayError(DISPLAY_MALFORMED)
    if host not in ("", "unix"):
        raise X11DisplayError(DISPLAY_TCP)
    number_text, dot, screen_text = rest.partition(".")
    number = _ascii_number(number_text)
    screen = _ascii_number(screen_text) if dot else 0
    if number is None or screen is None:
        raise X11DisplayError(DISPLAY_MALFORMED)
    return DisplayAddress(number=number, screen=screen, raw=value)


@dataclass(frozen=True, repr=False)
class XAuthCookie:
    name: str
    data: bytes

    def __repr__(self) -> str:
        return "XAuthCookie(<redacted>)"

    __str__ = __repr__


def _pwd_home() -> str:
    try:
        import pwd
    except ImportError:
        return ""
    from kiro_crew import platform_compat

    uid = platform_compat.effective_uid()
    if uid is None:
        return ""
    try:
        return pwd.getpwuid(uid).pw_dir
    except (KeyError, OSError):
        return ""


def xauthority_path(env: Mapping[str, str], *, home: str | None = None) -> str | None:
    """The authority file libXau would read: XAUTHORITY, else ``<home>/.Xauthority``."""
    explicit = env.get("XAUTHORITY", "")
    if explicit:
        return explicit
    base = home or env.get("HOME", "") or _pwd_home()
    if not base:
        return None
    return os.path.join(base, ".Xauthority")


def find_cookie(data: bytes, *, hostname: str, display: int) -> XAuthCookie | None:
    """The MIT-MAGIC-COOKIE-1 entry libxcb would send for a local socket.

    One pass in file order, as libXau's GetBestAuthByAddr runs it for
    FamilyLocal with this host's name: the first entry that is FamilyWild or
    FamilyLocal for this hostname, whose display number is empty or this one,
    and that holds a 16-byte MIT-MAGIC-COOKIE-1. A file that ends inside an
    entry before any match gives None.
    """
    host = os.fsencode(hostname)
    number = str(display).encode("ascii")
    name = COOKIE_NAME.encode("ascii")
    size = len(data)
    offset = 0
    while offset < size:
        if offset + 2 > size:
            return None
        (family,) = struct.unpack_from(">H", data, offset)
        offset += 2
        fields: list[bytes] = []
        for _ in range(4):
            if offset + 2 > size:
                return None
            (length,) = struct.unpack_from(">H", data, offset)
            offset += 2
            if offset + length > size:
                return None
            fields.append(bytes(data[offset : offset + length]))
            offset += length
        address, entry_number, entry_name, entry_data = fields
        if not (family == FAMILY_WILD or (family == FAMILY_LOCAL and address == host)):
            continue
        if entry_number and entry_number != number:
            continue
        if entry_name == name and len(entry_data) == COOKIE_LENGTH:
            return XAuthCookie(name=COOKIE_NAME, data=entry_data)
    return None


def _read_regular_file(path: str, limit: int) -> bytes | None:
    """Up to *limit* bytes of *path* when it is a regular file, else None.

    The open never waits: a FIFO or a device at the authority path would block a
    plain open with no deadline, so it is opened non-blocking and judged by
    ``fstat`` before anything is read.
    """
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return bounded_read(handle, limit)
    except OSError:
        return None
    finally:
        os.close(fd)


def read_cookie(
    env: Mapping[str, str],
    *,
    display: int,
    hostname: str | None = None,
    home: str | None = None,
    max_bytes: int = MAX_XAUTHORITY_BYTES,
) -> XAuthCookie | None:
    """Read the cookie for *display*, or None.

    A missing, unreadable or oversized file gives None, and the connection then
    goes ahead with no auth, so a server that admits this user by its local
    uid (``xhost +si:localuser``) still works.
    """
    path = xauthority_path(env, home=home)
    if path is None:
        return None
    data = _read_regular_file(path, max_bytes + 1)
    if data is None:
        return None
    if len(data) > max_bytes:
        return None
    host = socket.gethostname() if hostname is None else hostname
    return find_cookie(data, hostname=host, display=display)


# Setup information and replies.


@dataclass(frozen=True)
class Visual:
    visual_id: int
    klass: int
    bits_per_rgb: int
    colormap_entries: int
    red_mask: int
    green_mask: int
    blue_mask: int


@dataclass(frozen=True)
class Depth:
    depth: int
    visuals: tuple[Visual, ...]


@dataclass(frozen=True)
class Screen:
    root: int
    width: int
    height: int
    root_visual: int
    root_depth: int
    depths: tuple[Depth, ...]


@dataclass(frozen=True)
class PixmapFormat:
    depth: int
    bits_per_pixel: int
    scanline_pad: int


@dataclass(frozen=True)
class SetupInfo:
    release: int
    resource_id_base: int
    resource_id_mask: int
    vendor: str
    max_request_length: int
    image_byte_order: int
    min_keycode: int
    max_keycode: int
    formats: tuple[PixmapFormat, ...]
    screens: tuple[Screen, ...]


@dataclass(frozen=True)
class PropertyReply:
    """A property's value. Format 16 and 32 values are little-endian."""

    type: int
    format: int
    value: bytes
    bytes_after: int


@dataclass(frozen=True)
class TreeReply:
    """``children`` are in stacking order, bottom-most first."""

    root: int
    parent: int
    children: tuple[int, ...]


@dataclass(frozen=True)
class Geometry:
    root: int
    depth: int
    x: int
    y: int
    width: int
    height: int
    border_width: int


@dataclass(frozen=True)
class Translated:
    same_screen: bool
    child: int
    x: int
    y: int


@dataclass(frozen=True)
class WindowAttributes:
    visual: int
    klass: int
    map_state: int
    override_redirect: bool
    all_event_masks: int
    your_event_mask: int
    do_not_propagate_mask: int


@dataclass(frozen=True)
class FocusReply:
    revert_to: int
    focus: int


@dataclass(frozen=True)
class PointerReply:
    same_screen: bool
    root: int
    child: int
    root_x: int
    root_y: int
    win_x: int
    win_y: int
    mask: int


@dataclass(frozen=True, repr=False)
class ImageReply:
    depth: int
    visual: int
    data: bytes

    def __repr__(self) -> str:
        return (
            f"ImageReply(depth={self.depth}, visual={self.visual}, data=<{len(self.data)} bytes>)"
        )


@dataclass(frozen=True)
class ExtensionInfo:
    present: bool
    major_opcode: int
    first_event: int
    first_error: int


@dataclass(frozen=True)
class KeyboardMapping:
    keysyms_per_keycode: int
    keysyms: tuple[int, ...]


@dataclass(frozen=True)
class ModifierMapping:
    """``keycodes`` hold Shift, Lock, Control, Mod1 to Mod5, in that order."""

    keycodes_per_modifier: int
    keycodes: tuple[int, ...]


def _sanitize(raw: bytes) -> str:
    text = raw.decode("latin-1")
    kept = "".join(c if " " <= c <= "~" else " " for c in text)
    return " ".join(kept.split())[:_MAX_REASON_CHARS]


def _pad(data: bytes) -> bytes:
    return data + b"\0" * (-len(data) % 4)


def _words(size: int) -> int:
    return (size + 3) // 4


def _pack(fmt: str, *values: Any) -> bytes:
    try:
        return struct.pack(fmt, *values)
    except struct.error as exc:
        raise ValueError(f"an X request field is out of range ({exc})") from None


def _name_bytes(name: str) -> bytes:
    try:
        raw = name.encode("latin-1")
    except UnicodeEncodeError:
        raise ValueError("an X atom or extension name must be Latin-1") from None
    if not raw or len(raw) > _MAX_NAME_BYTES:
        raise ValueError("an X atom or extension name must be 1 to 65535 bytes")
    return raw


class _Cursor:
    def __init__(self, data: bytes, offset: int = 0) -> None:
        self._data = data
        self.offset = offset

    def take(self, fmt: str) -> tuple[Any, ...]:
        size = struct.calcsize(fmt)
        if self.offset + size > len(self._data):
            raise _Malformed
        values = struct.unpack_from(fmt, self._data, self.offset)
        self.offset += size
        return values

    def raw(self, size: int) -> bytes:
        if self.offset + size > len(self._data):
            raise _Malformed
        out = bytes(self._data[self.offset : self.offset + size])
        self.offset += size
        return out


def _parse_setup(body: bytes) -> SetupInfo:
    """Parse a Success setup reply's additional data (after the 8-byte prefix)."""
    cur = _Cursor(body)
    (
        release,
        rid_base,
        rid_mask,
        _motion_buffer,
        vendor_len,
        max_request_length,
        num_screens,
        num_formats,
        image_byte_order,
        _bitmap_bit_order,
        _scanline_unit,
        _scanline_pad,
        min_keycode,
        max_keycode,
    ) = cur.take("<IIIIHHBBBBBBBB4x")
    vendor = _sanitize(cur.raw(vendor_len))
    cur.raw(-vendor_len % 4)
    formats = []
    for _ in range(num_formats):
        depth, bpp, pad = cur.take("<BBB5x")
        formats.append(PixmapFormat(depth=depth, bits_per_pixel=bpp, scanline_pad=pad))
    screens = []
    for _ in range(num_screens):
        fields = cur.take("<IIIIIHHHHHHIBBBB")
        root, width, height, root_visual, root_depth, num_depths = (
            fields[0],
            fields[5],
            fields[6],
            fields[11],
            fields[14],
            fields[15],
        )
        depths = []
        for _ in range(num_depths):
            depth, num_visuals = cur.take("<BxH4x")
            visuals = []
            for _ in range(num_visuals):
                vid, klass, bits, entries, red, green, blue = cur.take("<IBBHIII4x")
                visuals.append(
                    Visual(
                        visual_id=vid,
                        klass=klass,
                        bits_per_rgb=bits,
                        colormap_entries=entries,
                        red_mask=red,
                        green_mask=green,
                        blue_mask=blue,
                    )
                )
            depths.append(Depth(depth=depth, visuals=tuple(visuals)))
        screens.append(
            Screen(
                root=root,
                width=width,
                height=height,
                root_visual=root_visual,
                root_depth=root_depth,
                depths=tuple(depths),
            )
        )
    return SetupInfo(
        release=release,
        resource_id_base=rid_base,
        resource_id_mask=rid_mask,
        vendor=vendor,
        max_request_length=max_request_length,
        image_byte_order=image_byte_order,
        min_keycode=min_keycode,
        max_keycode=max_keycode,
        formats=tuple(formats),
        screens=tuple(screens),
    )


# Transport.


class _Wire:
    """A socket with a read buffer, where every send and receive has a bound.

    Any failure closes the socket: after a timeout or a drop the caller cannot
    know what the server did with a half-sent request, so nothing more is sent.
    """

    def __init__(self, sock: socket.socket, clock: Clock) -> None:
        self._sock: socket.socket | None = sock
        self._clock = clock
        self._buf = bytearray()

    @property
    def closed(self) -> bool:
        return self._sock is None

    def close(self) -> None:
        sock, self._sock = self._sock, None
        self._buf.clear()
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def lost(self, why: str) -> X11ConnectionLost:
        self.close()
        return X11ConnectionLost(f"the connection to the X server was lost ({why})")

    def _live(self) -> socket.socket:
        if self._sock is None:
            raise X11ConnectionLost("the connection to the X server is closed")
        return self._sock

    def _arm(self, sock: socket.socket, bound: float) -> None:
        remaining = bound - self._clock()
        if remaining <= 0:
            self.close()
            raise X11Timeout("the X server did not answer in time")
        sock.settimeout(remaining)

    def send(self, data: bytes, bound: float) -> None:
        sock = self._live()
        self._arm(sock, bound)
        try:
            sock.sendall(data)
        except TimeoutError:
            self.close()
            raise X11Timeout("the X server did not take the request in time") from None
        except OSError:
            raise self.lost("send failed") from None

    def _recv_into(self, view: memoryview, bound: float) -> int:
        sock = self._live()
        self._arm(sock, bound)
        try:
            got = sock.recv_into(view)
        except TimeoutError:
            self.close()
            raise X11Timeout("the X server did not answer in time") from None
        except OSError:
            raise self.lost("receive failed") from None
        if got == 0:
            raise self.lost("the server closed it")
        return got

    def read(self, size: int, bound: float) -> bytes:
        if size <= len(self._buf):
            out = bytes(self._buf[:size])
            del self._buf[:size]
            return out
        if size <= _RECV_CHUNK:
            chunk = bytearray(_RECV_CHUNK)
            view = memoryview(chunk)
            while len(self._buf) < size:
                got = self._recv_into(view, bound)
                self._buf += view[:got]
            out = bytes(self._buf[:size])
            del self._buf[:size]
            return out
        # A large reply (an image) is read straight into one buffer of its
        # exact size, so it is neither over-read nor copied chunk by chunk.
        whole = bytearray(size)
        whole_view = memoryview(whole)
        have = len(self._buf)
        whole_view[:have] = self._buf
        self._buf.clear()
        while have < size:
            have += self._recv_into(whole_view[have:], bound)
        return bytes(whole)


# Connection.

#: Given a connected socket before any byte is sent; only ``True`` lets it be used.
PeerGuard = Callable[[socket.socket], bool]

_peer_guards: dict[int, PeerGuard] = {}  # process-cache-ok: each entry is removed by its owner
_peer_guards_lock = threading.Lock()


def register_peer_guard(number: int, guard: PeerGuard) -> Callable[[], None]:
    """Make *guard* decide every listener used for display *number*; returns its unregister.

    While it is registered, :func:`connect_socket` hands each socket that connects for
    that display to *guard* before a byte is sent. A guard that answers anything but
    ``True``, or raises, closes the socket and raises :class:`X11ForeignSocket` at
    once, without trying the next candidate; a socket that passes is used without the
    abstract-name checks. A later registration for the same number replaces this one,
    and the returned unregister removes only this guard. Displays with no guard
    connect as before.
    """
    with _peer_guards_lock:
        _peer_guards[number] = guard

    def unregister() -> None:
        with _peer_guards_lock:
            if _peer_guards.get(number) is guard:
                del _peer_guards[number]

    return unregister


def _peer_guard(number: int) -> PeerGuard | None:
    with _peer_guards_lock:
        return _peer_guards.get(number)


def _guard_passes(guard: PeerGuard, sock: socket.socket) -> bool:
    try:
        return guard(sock) is True
    except Exception:  # noqa: BLE001 -- a guard that cannot answer refuses
        return False


def connect_socket(
    display: DisplayAddress,
    *,
    deadline: float,
    clock: Clock = time.monotonic,
    socket_dir: str = X11_UNIX_DIR,
    abstract: bool | None = None,
) -> socket.socket:
    """Connect to the display's local socket, abstract name first on Linux.

    That is libxcb's order: the abstract ``\\0/tmp/.X11-unix/X<n>`` name, then
    the filesystem path. ``abstract`` None means "on Linux only".

    Any local user can bind an abstract name the X server has not, and the setup
    request carries the session's cookie. So the abstract socket is kept only when
    the kernel says its listener runs as this process's uid or as root, and, for this
    uid, ``desktop_peer`` finds nothing against it: a process the agent's sandbox
    started can bind the name too. Any other listener, or one whose uid cannot be
    read, is closed before a byte is sent and the path is tried. The path is not
    checked: it lives in the root-owned sticky socket directory, where no other user
    can replace a running display's socket, and an X server another account runs, or
    one a container's backend cannot read the namespace of, must stay reachable there.
    A display with a peer guard (:func:`register_peer_guard`) is decided by its guard
    alone, on whichever candidate connects first.
    """
    family = getattr(socket, "AF_UNIX", None)
    label = f"display :{display.number}"
    # A spent deadline wins over every other answer, on every platform.
    if deadline - clock() <= 0:
        raise X11Timeout(f"{label} did not accept a connection in time")
    if family is None:
        raise X11ConnectError(f"{label} cannot be reached: this platform has no local sockets")
    if abstract is None:
        abstract = sys.platform.startswith("linux")
    path = f"{socket_dir}/X{display.number}"
    candidates = (["\0" + path] if abstract else []) + [path]
    guard = _peer_guard(display.number)
    foreign = False
    refused = ""
    for address in candidates:
        remaining = deadline - clock()
        if remaining <= 0:
            raise X11Timeout(f"{label} did not accept a connection in time")
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.settimeout(remaining)
            sock.connect(address)
        except TimeoutError:
            sock.close()
            raise X11Timeout(f"{label} did not accept a connection in time") from None
        except OSError:
            sock.close()
            continue
        if guard is not None:
            if _guard_passes(guard, sock):
                return sock
            sock.close()
            raise X11ForeignSocket(f"the listener of {label} is not the X server it belongs to")
        if address.startswith("\0"):
            if not _listener_is_ours(sock):
                sock.close()
                foreign = True
                continue
            refused = _sandbox_refusal(sock)
            if refused:
                sock.close()
                continue
        return sock
    if refused:
        raise X11RefusedSocket(
            f"the abstract socket of {label} was not used, and nothing is listening at its path",
            refused,
        )
    if foreign:
        raise X11ForeignSocket(
            f"the abstract socket of {label} belongs to another user, "
            "and nothing is listening at its path"
        )
    raise X11ConnectError(f"nothing is listening for {label}")


def _listener_is_ours(sock: socket.socket) -> bool:
    """The kernel says the listener on *sock* runs as this process's uid or as root."""
    peer = platform_compat.unix_socket_peer_uid(sock)
    return peer is not None and peer in (platform_compat.effective_uid(), 0)


def _sandbox_refusal(sock: socket.socket) -> str:
    """``desktop_peer``'s reason not to use the abstract listener on *sock*, or ``""``."""
    # Imported here: desktop_peer builds its X probe on this module.
    from kiro_crew.computer_use import desktop_peer

    return desktop_peer.socket_refusal(sock, uid=None)


class X11Connection:
    """One connection to one screen of an X server, for one dispatch.

    Each request method sends one request. One that has a reply waits for it,
    bounded by the earlier of the dispatch deadline and the per-request bound.
    An error of a request with no reply surfaces at the next reply wait, matched
    by sequence number; :meth:`sync` forces that wait. Events that arrive while
    waiting are discarded.
    """

    def __init__(
        self,
        wire: _Wire,
        setup: SetupInfo,
        screen: Screen,
        *,
        deadline: float,
        clock: Clock,
        request_timeout: float,
    ) -> None:
        self._wire = wire
        self.setup = setup
        self.screen = screen
        self.root = screen.root
        self._deadline = deadline
        self._clock = clock
        self._request_timeout = request_timeout
        self._seq = 0
        self._done = 0

    @classmethod
    def handshake(
        cls,
        sock: socket.socket,
        *,
        screen: int,
        cookie: XAuthCookie | None,
        deadline: float,
        clock: Clock = time.monotonic,
        request_timeout: float = REQUEST_TIMEOUT_SECS,
    ) -> X11Connection:
        """Send the setup request on *sock* and parse the reply.

        The connection owns *sock* from here: any failure closes it.
        """
        wire = _Wire(sock, clock)
        try:
            return cls._handshake(
                wire,
                screen=screen,
                cookie=cookie,
                deadline=deadline,
                clock=clock,
                request_timeout=request_timeout,
            )
        except BaseException:
            wire.close()
            raise

    @classmethod
    def _handshake(
        cls,
        wire: _Wire,
        *,
        screen: int,
        cookie: XAuthCookie | None,
        deadline: float,
        clock: Clock,
        request_timeout: float,
    ) -> X11Connection:
        name = cookie.name.encode("ascii") if cookie is not None else b""
        data = cookie.data if cookie is not None else b""
        request = (
            struct.pack(
                "<BxHHHH2x", BYTE_ORDER_LSB, PROTOCOL_MAJOR, PROTOCOL_MINOR, len(name), len(data)
            )
            + _pad(name)
            + _pad(data)
        )
        bound = min(deadline, clock() + request_timeout)
        wire.send(request, bound)
        prefix = wire.read(8, bound)
        status, reason_len, major, _minor, length = struct.unpack("<BBHHH", prefix)
        body = wire.read(4 * length, bound) if length else b""
        if status == _SETUP_STATUS_FAILED:
            raise X11AuthError(_sanitize(body[:reason_len]) or "no reason given")
        if status == _SETUP_STATUS_AUTHENTICATE:
            raise X11AuthError(
                _sanitize(body.rstrip(b"\0")) or "the server asked for more authentication"
            )
        if status != _SETUP_STATUS_SUCCESS:
            raise wire.lost("unknown setup status")
        if major != PROTOCOL_MAJOR:
            raise wire.lost("unexpected protocol version")
        try:
            setup = _parse_setup(body)
        except _Malformed:
            raise wire.lost("malformed setup reply") from None
        if screen >= len(setup.screens):
            raise X11DisplayError(DISPLAY_SCREEN)
        return cls(
            wire,
            setup,
            setup.screens[screen],
            deadline=deadline,
            clock=clock,
            request_timeout=request_timeout,
        )

    @property
    def closed(self) -> bool:
        return self._wire.closed

    def close(self) -> None:
        self._wire.close()

    def __enter__(self) -> X11Connection:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @contextmanager
    def until(self, deadline: float) -> Iterator[None]:
        """Requests made inside also end by *deadline*, when the dispatch's own is later."""
        whole = self._deadline
        self._deadline = min(whole, deadline)
        try:
            yield
        finally:
            self._deadline = whole

    # Request and reply plumbing.

    def _full_seq(self, low: int) -> int:
        return self._seq - ((self._seq - low) & 0xFFFF)

    def _send(self, payload: bytes) -> float:
        if len(payload) % 4 or len(payload) // 4 > self.setup.max_request_length:
            raise ValueError("an X request is longer than the server accepts")
        bound = min(self._deadline, self._clock() + self._request_timeout)
        self._wire.send(payload, bound)
        self._seq += 1
        return bound

    def _void(self, payload: bytes) -> None:
        if self._seq - self._done >= _MAX_UNSYNCED_REQUESTS:
            self.sync()
        self._send(payload)

    def _call(self, payload: bytes) -> tuple[bytes, bytes]:
        bound = self._send(payload)
        return self._await(self._seq, bound)

    def _await(self, seq: int, bound: float) -> tuple[bytes, bytes]:
        pending: X11RequestError | None = None
        while True:
            head = self._wire.read(_PACKET_SIZE, bound)
            kind = head[0]
            if kind == 1:
                low, extra = struct.unpack_from("<HI", head, 2)
                if _PACKET_SIZE + 4 * extra > MAX_REPLY_BYTES:
                    raise self._wire.lost("a reply is larger than any request asks for")
                if self._full_seq(low) != seq:
                    raise self._wire.lost("a reply does not match its request")
                body = self._wire.read(4 * extra, bound) if extra else b""
                self._done = seq
                if pending is not None:
                    raise pending
                return head, body
            if kind == 0:
                code, low, resource, minor, major = struct.unpack_from("<BHIHB", head, 1)
                full = self._full_seq(low)
                error = X11RequestError(
                    code=code, major=major, minor=minor, resource=resource, sequence=full
                )
                if full == seq:
                    self._done = seq
                    raise pending or error
                if self._done < full < seq:
                    pending = pending or error
                    continue
                raise self._wire.lost("an error does not match any request")
            if kind & ~SEND_EVENT_BIT == GENERIC_EVENT:
                (extra,) = struct.unpack_from("<I", head, 4)
                if _PACKET_SIZE + 4 * extra > MAX_REPLY_BYTES:
                    raise self._wire.lost("an event is larger than any event can be")
                if extra:
                    self._wire.read(4 * extra, bound)

    def _malformed(self, what: str) -> X11ConnectionLost:
        return self._wire.lost(f"malformed {what} reply")

    # Core requests.

    def intern_atom(self, name: str) -> int:
        """The atom for *name*, or 0 when the server has none. Never creates one."""
        raw = _name_bytes(name)
        payload = _pack("<BBHH2x", OP_INTERN_ATOM, 1, 2 + _words(len(raw)), len(raw)) + _pad(raw)
        head, _ = self._call(payload)
        (atom,) = struct.unpack_from("<I", head, 8)
        return int(atom)

    def get_property(
        self,
        window: int,
        prop: int,
        *,
        type_: int = 0,
        long_offset: int = 0,
        long_length: int = 1 << 16,
    ) -> PropertyReply | None:
        """Read a property without deleting it. None when the window has none.

        When *type_* is set and the property has another type, the reply names
        the real type with an empty value, so callers check ``reply.type``.
        """
        payload = _pack(
            "<BBHIIIII", OP_GET_PROPERTY, 0, 6, window, prop, type_, long_offset, long_length
        )
        head, body = self._call(payload)
        fmt, ptype, after, count = struct.unpack_from("<xB6xIII", head, 0)
        if ptype == 0:
            return None
        if fmt not in (8, 16, 32):
            raise self._malformed("GetProperty")
        size = count * (fmt // 8)
        if size > len(body):
            raise self._malformed("GetProperty")
        return PropertyReply(type=ptype, format=fmt, value=bytes(body[:size]), bytes_after=after)

    def query_tree(self, window: int) -> TreeReply:
        head, body = self._call(_pack("<BxHI", OP_QUERY_TREE, 2, window))
        root, parent, count = struct.unpack_from("<IIH", head, 8)
        if 4 * count > len(body):
            raise self._malformed("QueryTree")
        children = struct.unpack_from(f"<{count}I", body, 0)
        return TreeReply(root=root, parent=parent, children=tuple(children))

    def get_geometry(self, drawable: int) -> Geometry:
        head, _ = self._call(_pack("<BxHI", OP_GET_GEOMETRY, 2, drawable))
        depth = head[1]
        root, x, y, width, height, border = struct.unpack_from("<IhhHHH", head, 8)
        return Geometry(
            root=root, depth=depth, x=x, y=y, width=width, height=height, border_width=border
        )

    def translate_coordinates(self, src: int, dst: int, x: int, y: int) -> Translated:
        head, _ = self._call(_pack("<BxHIIhh", OP_TRANSLATE_COORDINATES, 4, src, dst, x, y))
        child, dst_x, dst_y = struct.unpack_from("<Ihh", head, 8)
        return Translated(same_screen=bool(head[1]), child=child, x=dst_x, y=dst_y)

    def get_window_attributes(self, window: int) -> WindowAttributes:
        head, body = self._call(_pack("<BxHI", OP_GET_WINDOW_ATTRIBUTES, 2, window))
        if len(body) < 12:
            raise self._malformed("GetWindowAttributes")
        fields = struct.unpack("<BBHIIHBBIIBBBBIIIH2x", head + body[:12])
        return WindowAttributes(
            visual=fields[4],
            klass=fields[5],
            map_state=fields[12],
            override_redirect=bool(fields[13]),
            all_event_masks=fields[15],
            your_event_mask=fields[16],
            do_not_propagate_mask=fields[17],
        )

    def get_input_focus(self) -> FocusReply:
        head, _ = self._call(_pack("<BxH", OP_GET_INPUT_FOCUS, 1))
        (focus,) = struct.unpack_from("<I", head, 8)
        return FocusReply(revert_to=head[1], focus=focus)

    def set_input_focus(
        self, window: int, *, revert_to: int = REVERT_TO_PARENT, time: int = 0
    ) -> None:
        self._void(_pack("<BBHII", OP_SET_INPUT_FOCUS, revert_to, 3, window, time))

    def move_window(self, window: int, x: int, y: int) -> None:
        """ConfigureWindow with x and y only: *window* moves to (*x*, *y*) in its parent.

        No size, border, sibling or stacking change, and nothing about the pointer.
        """
        if not (_INT16_MIN <= x <= _INT16_MAX and _INT16_MIN <= y <= _INT16_MAX):
            raise ValueError("a window position must fit 16 bits")
        mask = CONFIGURE_X | CONFIGURE_Y
        self._void(_pack("<BxHIH2xii", OP_CONFIGURE_WINDOW, 5, window, mask, x, y))

    def grab_keyboard(self, window: int) -> int:
        """GrabKeyboard of *window* with both modes asynchronous; the reply status.

        Status ``GRAB_ALREADY_GRABBED`` means another client holds an active
        keyboard grab right now, which is the only way the protocol tells.
        """
        payload = _pack(
            "<BBHIIBB2x", OP_GRAB_KEYBOARD, 0, 4, window, 0, GRAB_MODE_ASYNC, GRAB_MODE_ASYNC
        )
        head, _ = self._call(payload)
        return head[1]

    def ungrab_keyboard(self) -> None:
        self._void(_pack("<BxHI", OP_UNGRAB_KEYBOARD, 2, 0))

    def grab_pointer(self, window: int) -> int:
        """GrabPointer of *window*, no events, both modes asynchronous; the reply status."""
        payload = _pack(
            "<BBHIHBBIII",
            OP_GRAB_POINTER,
            0,
            6,
            window,
            0,
            GRAB_MODE_ASYNC,
            GRAB_MODE_ASYNC,
            0,
            0,
            0,
        )
        head, _ = self._call(payload)
        return head[1]

    def ungrab_pointer(self) -> None:
        self._void(_pack("<BxHI", OP_UNGRAB_POINTER, 2, 0))

    def sync(self) -> None:
        """A round trip. Raises the first pending error of an earlier request."""
        self.get_input_focus()

    def query_pointer(self, window: int) -> PointerReply:
        head, _ = self._call(_pack("<BxHI", OP_QUERY_POINTER, 2, window))
        root, child, root_x, root_y, win_x, win_y, mask = struct.unpack_from("<IIhhhhH", head, 8)
        return PointerReply(
            same_screen=bool(head[1]),
            root=root,
            child=child,
            root_x=root_x,
            root_y=root_y,
            win_x=win_x,
            win_y=win_y,
            mask=mask,
        )

    def get_image(
        self,
        drawable: int,
        x: int,
        y: int,
        width: int,
        height: int,
        *,
        plane_mask: int = 0xFFFFFFFF,
    ) -> ImageReply:
        """A ZPixmap image. ``data`` includes each scanline's padding."""
        payload = _pack(
            "<BBHIhhHHI", OP_GET_IMAGE, ZPIXMAP, 5, drawable, x, y, width, height, plane_mask
        )
        head, body = self._call(payload)
        (visual,) = struct.unpack_from("<I", head, 8)
        return ImageReply(depth=head[1], visual=visual, data=body)

    def query_extension(self, name: str) -> ExtensionInfo:
        raw = _name_bytes(name)
        payload = _pack("<BxHH2x", OP_QUERY_EXTENSION, 2 + _words(len(raw)), len(raw)) + _pad(raw)
        head, _ = self._call(payload)
        present, major, first_event, first_error = struct.unpack_from("<BBBB", head, 8)
        return ExtensionInfo(
            present=bool(present),
            major_opcode=major,
            first_event=first_event,
            first_error=first_error,
        )

    def send_event(
        self, destination: int, event: bytes, *, event_mask: int, propagate: bool = False
    ) -> None:
        """Send a 32-byte event, encoded little-endian by the caller.

        ``event_mask`` 0 delivers it to the client that created *destination*.
        """
        if len(event) != _PACKET_SIZE:
            raise ValueError("an X event is exactly 32 bytes")
        header = _pack("<BBHII", OP_SEND_EVENT, int(propagate), 11, destination, event_mask)
        self._void(header + bytes(event))

    def get_keyboard_mapping(self, first: int, count: int) -> KeyboardMapping:
        setup = self.setup
        if count < 1 or first < setup.min_keycode or first + count - 1 > setup.max_keycode:
            raise ValueError("the keycode range is outside the server's keycodes")
        head, body = self._call(_pack("<BxHBB2x", OP_GET_KEYBOARD_MAPPING, 2, first, count))
        per = head[1]
        (length,) = struct.unpack_from("<I", head, 4)
        if length != per * count or 4 * length > len(body):
            raise self._malformed("GetKeyboardMapping")
        keysyms = struct.unpack_from(f"<{length}I", body, 0)
        return KeyboardMapping(keysyms_per_keycode=per, keysyms=tuple(keysyms))

    def get_modifier_mapping(self) -> ModifierMapping:
        head, body = self._call(_pack("<BxH", OP_GET_MODIFIER_MAPPING, 1))
        per = head[1]
        if 8 * per > len(body):
            raise self._malformed("GetModifierMapping")
        return ModifierMapping(keycodes_per_modifier=per, keycodes=tuple(body[: 8 * per]))

    # XTEST.

    def xtest_get_version(self, opcode: int) -> tuple[int, int]:
        major, minor = XTEST_VERSION
        head, _ = self._call(_pack("<BBHBxH", opcode, XTEST_GET_VERSION, 2, major, minor))
        (server_minor,) = struct.unpack_from("<H", head, 8)
        return head[1], server_minor

    def xtest_fake_input(
        self,
        opcode: int,
        *,
        type_: int,
        detail: int,
        root: int = 0,
        x: int = 0,
        y: int = 0,
        delay_ms: int = 0,
    ) -> None:
        """One synthetic input event. A MotionNotify with detail 0 is absolute."""
        if type_ not in FAKE_INPUT_TYPES:
            raise ValueError("XTEST fakes only key, button and motion events")
        payload = _pack(
            "<BBHBBHII8xhh7xB",
            opcode,
            XTEST_FAKE_INPUT,
            9,
            type_,
            detail,
            0,
            delay_ms,
            root,
            x,
            y,
            0,
        )
        self._void(payload)

    # X-Resource.

    def xres_query_version(self, opcode: int) -> tuple[int, int]:
        major, minor = XRES_VERSION
        head, _ = self._call(_pack("<BBHBBH", opcode, XRES_QUERY_VERSION, 2, major, minor, 0))
        server_major, server_minor = struct.unpack_from("<HH", head, 8)
        return server_major, server_minor

    def xres_client_pids(self, opcode: int, xid: int) -> tuple[int, ...]:
        """The pids the server records for the client that owns *xid*.

        One QueryClientIds spec with LocalClientPIDMask. An xid of 0 would mean
        every client, so it is refused before anything is sent.
        """
        if xid == 0:
            raise ValueError("xid 0 names every client, not one")
        payload = _pack(
            "<BBHIII",
            opcode,
            XRES_QUERY_CLIENT_IDS,
            4,
            1,
            xid,
            XRES_LOCAL_CLIENT_PID_MASK,
        )
        head, body = self._call(payload)
        (count,) = struct.unpack_from("<I", head, 8)
        cur = _Cursor(body)
        pids: list[int] = []
        try:
            for _ in range(count):
                _client, mask, length = cur.take("<III")
                if length % 4:
                    raise _Malformed
                values = cur.take(f"<{length // 4}I")
                if mask == XRES_LOCAL_CLIENT_PID_MASK:
                    pids.extend(int(v) for v in values)
        except _Malformed:
            raise self._malformed("QueryClientIds") from None
        return tuple(pids)


def open_display(
    env: Mapping[str, str],
    *,
    deadline: float,
    clock: Clock = time.monotonic,
    hostname: str | None = None,
    home: str | None = None,
) -> X11Connection:
    """Connect to ``env["DISPLAY"]`` with the cookie libxcb would pick."""
    raw = env.get("DISPLAY", "")
    if not raw:
        raise X11DisplayError(DISPLAY_MISSING)
    address = parse_display(raw)
    cookie = read_cookie(env, display=address.number, hostname=hostname, home=home)
    sock = connect_socket(address, deadline=deadline, clock=clock)
    return X11Connection.handshake(
        sock, screen=address.screen, cookie=cookie, deadline=deadline, clock=clock
    )


def admits_without_auth(
    display: DisplayAddress,
    *,
    deadline: float,
    clock: Clock = time.monotonic,
    socket_dir: str = X11_UNIX_DIR,
) -> bool:
    """Whether the server for *display* completes a setup that carries no cookie.

    An X server that could not read its authority keeps running and lets every local
    client in, so the private desktop checks this before it publishes a display, and
    a server that admits this setup is not used. The connect goes through
    :func:`connect_socket`, so a registered peer guard holds. Failed and Authenticate
    are ``False``; any other end of the setup raises as :meth:`X11Connection.handshake`
    does.
    """
    sock = connect_socket(display, deadline=deadline, clock=clock, socket_dir=socket_dir)
    try:
        conn = X11Connection.handshake(sock, screen=0, cookie=None, deadline=deadline, clock=clock)
    except X11AuthError:
        return False
    conn.close()
    return True
