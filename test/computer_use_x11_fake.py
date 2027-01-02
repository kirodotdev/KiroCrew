"""A fake X server over ``socket.socketpair()`` for the X11 computer-use tests.

:class:`FakeXServer` runs one thread on the server end of a socketpair. It reads
the setup request, answers it, then reads requests one at a time and answers
each one from, in order:

* a script of recorded ``(request, reply)`` byte pairs, when one is given; a
  request that differs from the script fails the test at :meth:`FakeXServer.close`;
* a handler registered with :meth:`FakeXServer.on` for the opcode (or the
  extension major opcode and minor opcode);
* a :class:`FakeDisplay` model of windows, properties, focus, pointer, keyboard
  map and the XTEST and X-Resource extensions;
* built-in answers for InternAtom, QueryExtension and GetInputFocus.

``stall_setup`` reads the setup request and never answers it.

A request nobody answers that expects a reply gets a BadImplementation error and
is recorded in ``unhandled``, which also fails the test at close, so a missing
handler shows up by name instead of as a timeout.

Injection: :meth:`FakeXServer.fail_next` answers the next request with an
opcode with an error, :meth:`FakeXServer.stall_on` stops answering (the socket
stays open until close), :meth:`FakeXServer.drop_on` closes the server end, and
:meth:`FakeXServer.events_before_next_reply` sends events ahead of a reply.
``FakeDisplay.other_client`` acts as another program between two requests, such as
moving the pointer in the middle of a gesture.

Every packet is little-endian, matching the client byte order x11_wire sends.
Helper modules like this one are imported by bare name, and only the x11_wire
test owner edits it.
"""

from __future__ import annotations

import os
import socket
import struct
import threading
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

from kiro_crew.computer_use import x11_wire as xw

#: Returned by a handler: stop answering, and keep the socket open until close.
STALL = object()
#: Returned by a handler: close the server end now.
DROP = object()

#: Bound on the fake's own thread at close. Only a hang reaches it.
JOIN_TIMEOUT_SECS = 30.0

DEFAULT_ROOT = 0x43
DEFAULT_RID_BASE = 0x00A00000
DEFAULT_RID_MASK = 0x001FFFFF
DEFAULT_VISUAL = 0x21
DEFAULT_ARGB_VISUAL = 0x41
DEFAULT_XTEST_OPCODE = 132
DEFAULT_XRES_OPCODE = 148

VOID_OPCODES = frozenset(
    {xw.OP_SEND_EVENT, xw.OP_SET_INPUT_FOCUS, xw.OP_UNGRAB_KEYBOARD, xw.OP_UNGRAB_POINTER}
)

#: Atoms the protocol predefines, by name.
PREDEFINED_ATOMS = {
    "PRIMARY": 1,
    "SECONDARY": 2,
    "ARC": 3,
    "ATOM": xw.ATOM_ATOM,
    "BITMAP": 5,
    "CARDINAL": xw.ATOM_CARDINAL,
    "INTEGER": 19,
    "STRING": xw.ATOM_STRING,
    "WINDOW": xw.ATOM_WINDOW,
    "WM_CLIENT_MACHINE": xw.ATOM_WM_CLIENT_MACHINE,
    "WM_NAME": xw.ATOM_WM_NAME,
    "WM_CLASS": xw.ATOM_WM_CLASS,
}

Handler = Callable[["FakeRequest"], object]


# Packet builders.


def reply(seq: int, *, data: int = 0, body: bytes = b"") -> bytes:
    """A reply packet. *body* is everything after the 8-byte header."""
    padded = body + b"\0" * (max(0, 24 - len(body)))
    padded += b"\0" * (-len(padded) % 4)
    return struct.pack("<BBHI", 1, data, seq & 0xFFFF, (len(padded) - 24) // 4) + padded


def error(seq: int, code: int, *, major: int, minor: int = 0, resource: int = 0) -> bytes:
    return struct.pack("<BBHIHB21x", 0, code, seq & 0xFFFF, resource, minor, major)


def event(code: int, *, detail: int = 0, seq: int = 0, body: bytes = b"") -> bytes:
    """A 32-byte core event. *body* fills bytes 4 to 31."""
    return struct.pack("<BBH", code, detail, seq & 0xFFFF) + body.ljust(28, b"\0")[:28]


def generic_event(*, extension: int, evtype: int, seq: int = 0, payload: bytes = b"") -> bytes:
    """A GenericEvent (code 35) with *payload* after the 32-byte header."""
    padded = payload + b"\0" * (-len(payload) % 4)
    head = struct.pack(
        "<BBHIH22x", xw.GENERIC_EVENT, extension, seq & 0xFFFF, len(padded) // 4, evtype
    )
    return head + padded


def _pad(data: bytes) -> bytes:
    return data + b"\0" * (-len(data) % 4)


def default_setup(
    *,
    root: int = DEFAULT_ROOT,
    width: int = 1600,
    height: int = 1000,
    resource_id_base: int = DEFAULT_RID_BASE,
    resource_id_mask: int = DEFAULT_RID_MASK,
    vendor: str = "Fake X Server",
    release: int = 12101013,
    image_byte_order: int = 0,
    min_keycode: int = 8,
    max_keycode: int = 255,
    max_request_length: int = 65535,
    extra_screens: Sequence[xw.Screen] = (),
) -> xw.SetupInfo:
    """A setup shaped like Xvfb's at depth 24, with a depth-32 ARGB visual."""
    truecolor = xw.Visual(DEFAULT_VISUAL, 4, 8, 256, 0xFF0000, 0x00FF00, 0x0000FF)
    directcolor = xw.Visual(0x22, 5, 8, 256, 0xFF0000, 0x00FF00, 0x0000FF)
    argb = xw.Visual(DEFAULT_ARGB_VISUAL, 4, 8, 256, 0xFF0000, 0x00FF00, 0x0000FF)
    screen = xw.Screen(
        root=root,
        width=width,
        height=height,
        root_visual=DEFAULT_VISUAL,
        root_depth=24,
        depths=(
            xw.Depth(24, (truecolor, directcolor)),
            xw.Depth(1, ()),
            xw.Depth(8, ()),
            xw.Depth(32, (argb,)),
        ),
    )
    return xw.SetupInfo(
        release=release,
        resource_id_base=resource_id_base,
        resource_id_mask=resource_id_mask,
        vendor=vendor,
        max_request_length=max_request_length,
        image_byte_order=image_byte_order,
        min_keycode=min_keycode,
        max_keycode=max_keycode,
        formats=(
            xw.PixmapFormat(1, 1, 32),
            xw.PixmapFormat(8, 8, 32),
            xw.PixmapFormat(24, 32, 32),
            xw.PixmapFormat(32, 32, 32),
        ),
        screens=(screen, *extra_screens),
    )


def encode_setup(info: xw.SetupInfo) -> bytes:
    """The whole Success setup reply for *info*, prefix included."""
    vendor = info.vendor.encode("latin-1")
    body = struct.pack(
        "<IIIIHHBBBBBBBB4x",
        info.release,
        info.resource_id_base,
        info.resource_id_mask,
        256,
        len(vendor),
        info.max_request_length,
        len(info.screens),
        len(info.formats),
        info.image_byte_order,
        0,
        32,
        32,
        info.min_keycode,
        info.max_keycode,
    )
    body += _pad(vendor)
    for fmt in info.formats:
        body += struct.pack("<BBB5x", fmt.depth, fmt.bits_per_pixel, fmt.scanline_pad)
    for scr in info.screens:
        body += struct.pack(
            "<IIIIIHHHHHHIBBBB",
            scr.root,
            0x20,
            0xFFFFFF,
            0,
            0,
            scr.width,
            scr.height,
            scr.width // 4,
            scr.height // 4,
            1,
            1,
            scr.root_visual,
            0,
            0,
            scr.root_depth,
            len(scr.depths),
        )
        for depth in scr.depths:
            body += struct.pack("<BxH4x", depth.depth, len(depth.visuals))
            for v in depth.visuals:
                body += struct.pack(
                    "<IBBHIII4x",
                    v.visual_id,
                    v.klass,
                    v.bits_per_rgb,
                    v.colormap_entries,
                    v.red_mask,
                    v.green_mask,
                    v.blue_mask,
                )
    return struct.pack("<BBHHH", 1, 0, 11, 0, len(body) // 4) + body


def fake_setup_reply(**overrides: object) -> bytes:
    """``encode_setup(default_setup(**overrides))``."""
    return encode_setup(default_setup(**overrides))  # type: ignore[arg-type]


def fake_failed_reply(reason: bytes) -> bytes:
    padded = _pad(reason)
    return struct.pack("<BBHHH", 0, len(reason), 11, 0, len(padded) // 4) + padded


def fake_authenticate_reply(reason: bytes) -> bytes:
    padded = _pad(reason)
    return struct.pack("<B5xH", 2, len(padded) // 4) + padded


# Requests as the fake sees them.


@dataclass(frozen=True)
class FakeSetupRequest:
    byte_order: int
    major: int
    minor: int
    auth_name: bytes
    auth_data: bytes


@dataclass(frozen=True)
class FakeRequest:
    """One request. ``data`` is byte 1: the minor opcode of an extension request."""

    opcode: int
    data: int
    raw: bytes
    seq: int

    @property
    def body(self) -> bytes:
        return self.raw[4:]

    def unpack(self, fmt: str, offset: int = 4) -> tuple:
        """Unpack little-endian fields from *offset* (default: after the header)."""
        return struct.unpack_from("<" + fmt.lstrip("<"), self.raw, offset)

    def name(self) -> str:
        """The STRING8 of InternAtom and QueryExtension."""
        (length,) = struct.unpack_from("<H", self.raw, 4)
        return self.raw[8 : 8 + length].decode("latin-1")


# A model of a display.


@dataclass
class FakeWindow:
    xid: int
    parent: int
    x: int = 0
    y: int = 0
    width: int = 100
    height: int = 100
    border_width: int = 0
    depth: int = 24
    visual: int = DEFAULT_VISUAL
    klass: int = xw.CLASS_INPUT_OUTPUT
    map_state: int = xw.MAP_VIEWABLE
    override_redirect: bool = False
    all_event_masks: int = 0
    #: atom -> (type atom, format, value bytes)
    properties: dict[int, tuple[int, int, bytes]] = field(default_factory=dict)
    #: The window's ZPixmap at 32 bits per pixel, row by row. None fills it
    #: with ``fill`` (B, G, R).
    pixels: bytes | None = None
    fill: tuple[int, int, int] = (0x20, 0x40, 0x80)
    #: The input shape, as rects relative to the window's inside. None is the
    #: whole window; a point outside every rect passes to the window beneath,
    #: as the server routes pointer events.
    input_rects: tuple[tuple[int, int, int, int], ...] | None = None


class FakeDisplay:
    """Windows, atoms, focus, pointer, keyboard and extensions of one screen."""

    def __init__(
        self,
        *,
        setup: xw.SetupInfo | None = None,
        own_pid: int | None = None,
        xtest: bool = True,
        xres: bool = True,
        xres_version: tuple[int, int] = xw.XRES_VERSION,
        xtest_version: tuple[int, int] = xw.XTEST_VERSION,
        xwayland: bool = False,
    ) -> None:
        self.setup = setup or default_setup()
        screen = self.setup.screens[0]
        self.root = screen.root
        self.atoms: dict[str, int] = dict(PREDEFINED_ATOMS)
        self._next_atom = 300
        self.windows: dict[int, FakeWindow] = {
            self.root: FakeWindow(xid=self.root, parent=0, width=screen.width, height=screen.height)
        }
        self.children: dict[int, list[int]] = {self.root: []}
        #: client base -> the pids X-Resource reports for that client
        self.pids: dict[int, tuple[int, ...]] = {
            self.setup.resource_id_base: (os.getpid() if own_pid is None else own_pid,)
        }
        self.extensions: dict[str, tuple[int, int, int]] = {}
        if xtest:
            self.extensions[xw.EXT_XTEST] = (DEFAULT_XTEST_OPCODE, 0, 0)
        if xres:
            self.extensions[xw.EXT_XRES] = (DEFAULT_XRES_OPCODE, 0, 0)
        if xwayland:
            self.extensions[xw.EXT_XWAYLAND] = (150, 0, 0)
        self.xres_version = xres_version
        self.xtest_version = xtest_version
        self.focus = xw.REVERT_TO_POINTER_ROOT
        self.revert_to = xw.REVERT_TO_NONE
        self.pointer = (screen.width // 2, screen.height // 2)
        #: Where a motion to (x, y) leaves the pointer, when the server would keep it
        #: elsewhere (past the screen's edge, a gap between monitors). ``None`` puts
        #: it exactly where the motion asks.
        self.confine_pointer: Callable[[int, int], tuple[int, int]] | None = None
        #: Another program on the same display, called with each of our requests just
        #: before the server answers it. It may set ``pointer`` the way another client's
        #: WarpPointer or the user's mouse would, which puts a move between two requests
        #: of one gesture. ``None`` is a display nobody else touches.
        self.other_client: Callable[[FakeRequest], None] | None = None
        #: ``(type, button, (x, y))`` for every XTest button event, with where the
        #: pointer was when the server applied it: where the press or release landed.
        self.button_log: list[tuple[int, int, tuple[int, int]]] = []
        self.buttons = 0
        self.modifiers = 0
        self.held_keys: set[int] = set()
        self.per_keycode = 2
        count = self.setup.max_keycode - self.setup.min_keycode + 1
        self.keysyms: list[int] = [0] * (count * self.per_keycode)
        #: Shift, Lock, Control, Mod1..Mod5, ``keycodes_per_modifier`` each.
        self.modmap: tuple[int, ...] = (50, 62, 66, 0, 37, 105, 64, 108) + (0,) * 8
        self.modmap_per = 2
        self.sent_events: list[tuple[int, int, bool, bytes]] = []
        self.fake_inputs: list[tuple[int, int, int, int, int, int]] = []
        #: GrabKeyboard and GrabPointer status: 0 Success, 1 AlreadyGrabbed (by
        #: another client), 4 Frozen. ``grabs`` logs every grab and ungrab, and
        #: ``on_grab`` is called with the device and the window of each one that is made.
        self.keyboard_grab_status = 0
        self.pointer_grab_status = 0
        self.keyboard_grabbed = False
        self.pointer_grabbed = False
        self.grabs: list[str] = []
        self.on_grab: Callable[[str, int], None] | None = None

    # Building the model.

    def atom(self, name: str) -> int:
        if name not in self.atoms:
            self.atoms[name] = self._next_atom
            self._next_atom += 1
        return self.atoms[name]

    def add_window(
        self,
        xid: int,
        *,
        parent: int | None = None,
        title: str | None = None,
        net_wm_name: str | None = None,
        wm_class: tuple[str, str] | None = None,
        net_wm_pid: int | None = None,
        **attrs: object,
    ) -> FakeWindow:
        """Add a window on top of its siblings. ``attrs`` set FakeWindow fields."""
        parent = self.root if parent is None else parent
        win = FakeWindow(xid=xid, parent=parent, **attrs)  # type: ignore[arg-type]
        self.windows[xid] = win
        self.children.setdefault(xid, [])
        self.children[parent].append(xid)
        if title is not None:
            self.set_property(xid, "WM_NAME", "STRING", 8, title.encode("latin-1"))
        if net_wm_name is not None:
            self.set_property(xid, "_NET_WM_NAME", "UTF8_STRING", 8, net_wm_name.encode("utf-8"))
        if wm_class is not None:
            raw = wm_class[0].encode("latin-1") + b"\0" + wm_class[1].encode("latin-1") + b"\0"
            self.set_property(xid, "WM_CLASS", "STRING", 8, raw)
        if net_wm_pid is not None:
            self.set_property(xid, "_NET_WM_PID", "CARDINAL", 32, [net_wm_pid])
        return win

    def set_property(
        self, xid: int, name: str | int, type_: str | int, fmt: int, value: bytes | Iterable[int]
    ) -> None:
        prop = name if isinstance(name, int) else self.atom(name)
        ptype = type_ if isinstance(type_, int) else self.atom(type_)
        if not isinstance(value, (bytes, bytearray)):
            code = {8: "B", 16: "H", 32: "I"}[fmt]
            items = list(value)
            value = struct.pack(f"<{len(items)}{code}", *items)
        self.windows[xid].properties[prop] = (ptype, fmt, bytes(value))

    def delete_property(self, xid: int, name: str | int) -> None:
        prop = name if isinstance(name, int) else self.atom(name)
        self.windows[xid].properties.pop(prop, None)

    def warp_after_query(self, to: tuple[int, int], *, nth: int) -> list[int]:
        """Have another program warp the pointer to *to* once, in the middle of a gesture.

        It acts just before the server answers the request that follows our *nth*
        QueryPointer. Returns the sequence numbers it acted at, so a test can tell a
        move that never happened from one that was seen.
        """
        seen = [0]
        armed = [False]
        acted: list[int] = []

        def other(req: FakeRequest) -> None:
            if armed[0]:
                armed[0] = False
                self.pointer = to
                acted.append(req.seq)
            if req.opcode == xw.OP_QUERY_POINTER:
                seen[0] += 1
                armed[0] = seen[0] == nth

        self.other_client = other
        return acted

    def raise_window(self, xid: int) -> None:
        siblings = self.children[self.windows[xid].parent]
        siblings.remove(xid)
        siblings.append(xid)

    def remove_window(self, xid: int) -> None:
        win = self.windows.pop(xid)
        self.children[win.parent].remove(xid)
        for child in list(self.children.pop(xid, [])):
            self.remove_window(child)

    def set_client_pids(self, xid: int, *pids: int) -> None:
        self.pids[xid & ~self.setup.resource_id_mask] = tuple(pids)

    def set_keysyms(self, keycode: int, *keysyms: int) -> None:
        start = (keycode - self.setup.min_keycode) * self.per_keycode
        for i in range(self.per_keycode):
            self.keysyms[start + i] = keysyms[i] if i < len(keysyms) else 0

    # Geometry helpers.

    def origin(self, xid: int) -> tuple[int, int]:
        """The root position of the window's inside (past its border)."""
        x = y = 0
        while xid != self.root:
            win = self.windows[xid]
            x += win.x + win.border_width
            y += win.y + win.border_width
            xid = win.parent
        return x, y

    def _child_at(self, xid: int, x: int, y: int) -> int:
        for child in reversed(self.children.get(xid, [])):
            win = self.windows[child]
            if win.map_state != xw.MAP_VIEWABLE:
                continue
            outer_w = win.width + 2 * win.border_width
            outer_h = win.height + 2 * win.border_width
            if not (win.x <= x < win.x + outer_w and win.y <= y < win.y + outer_h):
                continue
            if win.input_rects is not None:
                lx, ly = x - win.x - win.border_width, y - win.y - win.border_width
                if not any(
                    rx <= lx < rx + rw and ry <= ly < ry + rh for rx, ry, rw, rh in win.input_rects
                ):
                    continue
            return child
        return 0

    def _known(self, xid: int) -> bool:
        return xid in self.windows

    # Request handlers.

    def handle(self, req: FakeRequest, opcode_of: dict[str, int]) -> object:
        op = req.opcode
        if op == opcode_of.get(xw.EXT_XTEST):
            return self._xtest(req)
        if op == opcode_of.get(xw.EXT_XRES):
            return self._xres(req)
        method = _MODEL_HANDLERS.get(op)
        if method is None:
            return None
        return method(self, req)

    def _bad(self, req: FakeRequest, code: int, resource: int = 0) -> bytes:
        return error(req.seq, code, major=req.opcode, minor=0, resource=resource)

    def _intern_atom(self, req: FakeRequest) -> bytes:
        name = req.name()
        only_if_exists = req.data
        atom = self.atoms.get(name, 0)
        if not atom and not only_if_exists:
            atom = self.atom(name)
        return reply(req.seq, body=struct.pack("<I", atom))

    def _get_window_attributes(self, req: FakeRequest) -> bytes:
        (xid,) = req.unpack("I")
        if not self._known(xid):
            return self._bad(req, 3, xid)
        w = self.windows[xid]
        body = struct.pack(
            "<IHBBIIBBBBIIIH2x",
            w.visual,
            w.klass,
            0,
            0,
            0xFFFFFFFF,
            0,
            0,
            1,
            w.map_state,
            int(w.override_redirect),
            0x20,
            w.all_event_masks,
            0,
            0,
        )
        return reply(req.seq, body=body)

    def _get_geometry(self, req: FakeRequest) -> bytes:
        (xid,) = req.unpack("I")
        if not self._known(xid):
            return self._bad(req, 9, xid)
        w = self.windows[xid]
        body = struct.pack("<IhhHHH10x", self.root, w.x, w.y, w.width, w.height, w.border_width)
        return reply(req.seq, data=w.depth, body=body)

    def _query_tree(self, req: FakeRequest) -> bytes:
        (xid,) = req.unpack("I")
        if not self._known(xid):
            return self._bad(req, 3, xid)
        kids = self.children.get(xid, [])
        body = struct.pack("<IIH14x", self.root, self.windows[xid].parent, len(kids))
        body += struct.pack(f"<{len(kids)}I", *kids)
        return reply(req.seq, body=body)

    def _get_property(self, req: FakeRequest) -> bytes:
        delete = req.data
        xid, prop, want, offset, length = req.unpack("IIIII")
        if not self._known(xid):
            return self._bad(req, 3, xid)
        found = self.windows[xid].properties.get(prop)
        if found is None:
            return reply(req.seq, body=struct.pack("<III12x", 0, 0, 0))
        ptype, fmt, value = found
        if want and want != ptype:
            return reply(req.seq, data=fmt, body=struct.pack("<III12x", ptype, len(value), 0))
        start = 4 * offset
        if start > len(value):
            return self._bad(req, 2, offset)
        end = min(len(value), start + 4 * length)
        chunk = value[start:end]
        if delete and end == len(value):
            del self.windows[xid].properties[prop]
        body = struct.pack("<III12x", ptype, len(value) - end, len(chunk) // (fmt // 8))
        return reply(req.seq, data=fmt, body=body + _pad(chunk))

    def _translate_coordinates(self, req: FakeRequest) -> bytes:
        src, dst, x, y = req.unpack("IIhh")
        for xid in (src, dst):
            if not self._known(xid):
                return self._bad(req, 3, xid)
        sx, sy = self.origin(src)
        dx, dy = self.origin(dst)
        lx, ly = sx + x - dx, sy + y - dy
        child = self._child_at(dst, lx, ly)
        return reply(req.seq, data=1, body=struct.pack("<Ihh16x", child, lx, ly))

    def _set_input_focus(self, req: FakeRequest) -> bytes | None:
        xid, _time = req.unpack("II")
        if xid not in (0, 1):
            if not self._known(xid):
                return self._bad(req, 3, xid)
            if self.windows[xid].map_state != xw.MAP_VIEWABLE:
                return self._bad(req, 8, xid)
        self.focus = xid
        self.revert_to = req.data
        return None

    def _get_input_focus(self, req: FakeRequest) -> bytes:
        return reply(req.seq, data=self.revert_to, body=struct.pack("<I", self.focus))

    def _query_pointer(self, req: FakeRequest) -> bytes:
        (xid,) = req.unpack("I")
        if not self._known(xid):
            return self._bad(req, 3, xid)
        px, py = self.pointer
        ox, oy = self.origin(xid)
        child = self._child_at(xid, px - ox, py - oy)
        body = struct.pack(
            "<IIhhhhH6x",
            self.root,
            child,
            px,
            py,
            px - ox,
            py - oy,
            self.buttons | self.modifiers,
        )
        return reply(req.seq, data=1, body=body)

    def _send_event(self, req: FakeRequest) -> bytes | None:
        dest, mask = req.unpack("II")
        if dest not in (0, 1) and not self._known(dest):
            return self._bad(req, 3, dest)
        self.sent_events.append((dest, mask, bool(req.data), bytes(req.raw[12:44])))
        return None

    def _get_image(self, req: FakeRequest) -> bytes:
        xid, x, y, w, h, _mask = req.unpack("IhhHHI")
        if not self._known(xid):
            return self._bad(req, 9, xid)
        win = self.windows[xid]
        if win.map_state != xw.MAP_VIEWABLE or x < 0 or y < 0:
            return self._bad(req, 8, xid)
        if x + w > win.width or y + h > win.height:
            return self._bad(req, 8, xid)
        stride = 4 * win.width
        if win.pixels is not None:
            rows = [
                win.pixels[(y + r) * stride + 4 * x : (y + r) * stride + 4 * (x + w)]
                for r in range(h)
            ]
            data = b"".join(rows)
        else:
            b, g, r = win.fill
            data = bytes((b, g, r, 0)) * (w * h)
        visual = win.visual if win.depth in (24, 32) else 0
        return reply(req.seq, data=win.depth, body=struct.pack("<I20x", visual) + data)

    def _grab(self, req: FakeRequest, device: str) -> bytes:
        """A device that someone holds is told before a window that is not viewable."""
        self.grabs.append(f"grab_{device}")
        (xid,) = req.unpack("I")
        if not self._known(xid):
            return self._bad(req, 3, xid)
        status = getattr(self, f"{device}_grab_status")
        viewable = self.windows[xid].map_state == xw.MAP_VIEWABLE
        if status != xw.GRAB_ALREADY_GRABBED and not viewable:
            status = xw.GRAB_NOT_VIEWABLE
        if status == xw.GRAB_SUCCESS:
            setattr(self, f"{device}_grabbed", True)
            if self.on_grab is not None:
                self.on_grab(device, xid)
        return reply(req.seq, data=status)

    def _grab_keyboard(self, req: FakeRequest) -> bytes:
        return self._grab(req, "keyboard")

    def _ungrab_keyboard(self, req: FakeRequest) -> None:
        self.grabs.append("ungrab_keyboard")
        self.keyboard_grabbed = False
        return None

    def _grab_pointer(self, req: FakeRequest) -> bytes:
        return self._grab(req, "pointer")

    def _ungrab_pointer(self, req: FakeRequest) -> None:
        self.grabs.append("ungrab_pointer")
        self.pointer_grabbed = False
        return None

    def _query_extension(self, req: FakeRequest) -> bytes:
        info = self.extensions.get(req.name())
        if info is None:
            return reply(req.seq, body=struct.pack("<BBBB", 0, 0, 0, 0))
        return reply(req.seq, body=struct.pack("<BBBB", 1, *info))

    def _get_keyboard_mapping(self, req: FakeRequest) -> bytes:
        first, count = req.unpack("BB")
        low, high = self.setup.min_keycode, self.setup.max_keycode
        if first < low or first + count - 1 > high or count == 0:
            return self._bad(req, 2, first)
        start = (first - low) * self.per_keycode
        values = self.keysyms[start : start + count * self.per_keycode]
        body = struct.pack("<24x") + struct.pack(f"<{len(values)}I", *values)
        return reply(req.seq, data=self.per_keycode, body=body)

    def _get_modifier_mapping(self, req: FakeRequest) -> bytes:
        body = struct.pack("<24x") + bytes(self.modmap)
        return reply(req.seq, data=self.modmap_per, body=body)

    def _xtest(self, req: FakeRequest) -> object:
        if req.data == xw.XTEST_GET_VERSION:
            major, minor = self.xtest_version
            return reply(req.seq, data=major, body=struct.pack("<H", minor))
        if req.data == xw.XTEST_FAKE_INPUT:
            type_, detail, _pad16, delay, root, x, y = req.unpack("BBHII8xhh")
            self.fake_inputs.append((type_, detail, root, x, y, delay))
            if type_ == xw.MOTION_NOTIFY and detail == 0:
                self.pointer = (
                    (x, y) if self.confine_pointer is None else self.confine_pointer(x, y)
                )
            elif type_ in (xw.BUTTON_PRESS, xw.BUTTON_RELEASE) and 1 <= detail <= 5:
                self.button_log.append((type_, detail, self.pointer))
                bit = 0x100 << (detail - 1)
                self.buttons = (
                    self.buttons | bit if type_ == xw.BUTTON_PRESS else self.buttons & ~bit
                )
            elif type_ == xw.KEY_PRESS:
                self.held_keys.add(detail)
            elif type_ == xw.KEY_RELEASE:
                self.held_keys.discard(detail)
            return None
        return error(req.seq, 1, major=req.opcode, minor=req.data)

    def _xres(self, req: FakeRequest) -> object:
        if req.data == xw.XRES_QUERY_VERSION:
            return reply(req.seq, body=struct.pack("<HH", *self.xres_version))
        if req.data == xw.XRES_QUERY_CLIENT_IDS:
            (count,) = req.unpack("I")
            values = b""
            num = 0
            for i in range(count):
                client, mask = req.unpack("II", 8 + 8 * i)
                base = client & ~self.setup.resource_id_mask
                pids = self.pids.get(base)
                if mask & xw.XRES_LOCAL_CLIENT_PID_MASK and pids:
                    values += struct.pack(
                        "<III", base, xw.XRES_LOCAL_CLIENT_PID_MASK, 4 * len(pids)
                    )
                    values += struct.pack(f"<{len(pids)}I", *pids)
                    num += 1
            return reply(req.seq, body=struct.pack("<I20x", num) + values)
        return error(req.seq, 1, major=req.opcode, minor=req.data)


_MODEL_HANDLERS: dict[int, Callable[[FakeDisplay, FakeRequest], object]] = {
    xw.OP_INTERN_ATOM: FakeDisplay._intern_atom,
    xw.OP_GET_WINDOW_ATTRIBUTES: FakeDisplay._get_window_attributes,
    xw.OP_GET_GEOMETRY: FakeDisplay._get_geometry,
    xw.OP_QUERY_TREE: FakeDisplay._query_tree,
    xw.OP_GET_PROPERTY: FakeDisplay._get_property,
    xw.OP_TRANSLATE_COORDINATES: FakeDisplay._translate_coordinates,
    xw.OP_SET_INPUT_FOCUS: FakeDisplay._set_input_focus,
    xw.OP_GET_INPUT_FOCUS: FakeDisplay._get_input_focus,
    xw.OP_QUERY_POINTER: FakeDisplay._query_pointer,
    xw.OP_SEND_EVENT: FakeDisplay._send_event,
    xw.OP_GET_IMAGE: FakeDisplay._get_image,
    xw.OP_QUERY_EXTENSION: FakeDisplay._query_extension,
    xw.OP_GET_KEYBOARD_MAPPING: FakeDisplay._get_keyboard_mapping,
    xw.OP_GET_MODIFIER_MAPPING: FakeDisplay._get_modifier_mapping,
    xw.OP_GRAB_KEYBOARD: FakeDisplay._grab_keyboard,
    xw.OP_UNGRAB_KEYBOARD: FakeDisplay._ungrab_keyboard,
    xw.OP_GRAB_POINTER: FakeDisplay._grab_pointer,
    xw.OP_UNGRAB_POINTER: FakeDisplay._ungrab_pointer,
}


# The server.


def _recv_exact(sock: socket.socket, size: int) -> bytes | None:
    out = bytearray()
    while len(out) < size:
        try:
            chunk = sock.recv(size - len(out))
        except OSError:
            return None
        if not chunk:
            return None
        out += chunk
    return bytes(out)


class FakeXServer:
    """A scripted X server on one end of a socketpair; hand ``client`` to x11_wire."""

    def __init__(
        self,
        *,
        setup: bytes | None = None,
        display: FakeDisplay | None = None,
        script: Sequence[tuple[bytes, bytes]] | None = None,
        handlers: dict[int | tuple[int, int], Handler] | None = None,
        expect_cookie: bytes | None = None,
        stall_setup: bool = False,
        start: bool = True,
    ) -> None:
        self.display = display
        if setup is None:
            setup = encode_setup(display.setup) if display is not None else fake_setup_reply()
        self.setup_reply = setup
        self.script = list(script) if script is not None else None
        self.handlers: dict[int | tuple[int, int], Handler] = dict(handlers or {})
        self.expect_cookie = expect_cookie
        self.stall_setup = stall_setup
        self.client, self._server = socket.socketpair()
        self.setup_request: FakeSetupRequest | None = None
        self.requests: list[FakeRequest] = []
        self.unhandled: list[FakeRequest] = []
        self.mismatches: list[str] = []
        self.failures: list[BaseException] = []
        self._fail: dict[int, list[tuple[int, int]]] = {}
        self._stall_on: set[int | tuple[int, int]] = set()
        self._drop_on: set[int | tuple[int, int]] = set()
        self._before_reply: list[bytes] = []
        self._released = threading.Event()
        self._thread = threading.Thread(target=self._run, name="fake-x-server", daemon=True)
        self._closed = False
        if start:
            self.start()

    # Test controls.

    def start(self) -> None:
        self._thread.start()

    def on(self, opcode: int, handler: Handler, *, minor: int | None = None) -> None:
        self.handlers[opcode if minor is None else (opcode, minor)] = handler

    def fail_next(self, opcode: int, code: int, *, resource: int = 0) -> None:
        """Answer the next request with *opcode* with error *code*."""
        self._fail.setdefault(opcode, []).append((code, resource))

    def stall_on(self, opcode: int, *, minor: int | None = None) -> None:
        self._stall_on.add(opcode if minor is None else (opcode, minor))

    def drop_on(self, opcode: int, *, minor: int | None = None) -> None:
        self._drop_on.add(opcode if minor is None else (opcode, minor))

    def events_before_next_reply(self, *packets: bytes) -> None:
        self._before_reply.extend(packets)

    def opcodes(self) -> list[int]:
        return [r.opcode for r in self.requests]

    def join(self) -> None:
        """Wait for the server thread to end (the client closed its end)."""
        self._thread.join(JOIN_TIMEOUT_SECS)
        assert not self._thread.is_alive(), "the fake X server thread did not end"

    def close(self) -> None:
        """Stop the thread and fail the test for anything the fake could not answer."""
        if self._closed:
            return
        self._closed = True
        self._released.set()
        for sock in (self.client, self._server):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._thread.join(JOIN_TIMEOUT_SECS)
        self.client.close()
        self._server.close()
        assert not self._thread.is_alive(), "the fake X server thread did not end"
        if self.failures:
            raise AssertionError(f"the fake X server failed: {self.failures[0]!r}")
        assert not self.mismatches, self.mismatches
        assert not self.unhandled, [f"opcode {r.opcode}.{r.data}" for r in self.unhandled]
        if self.script:
            raise AssertionError(f"{len(self.script)} scripted request(s) were never sent")

    def __enter__(self) -> FakeXServer:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # The thread.

    def _run(self) -> None:
        try:
            self._serve()
        except BaseException as exc:  # handed to the test at close
            self.failures.append(exc)

    def _send(self, data: bytes) -> bool:
        try:
            self._server.sendall(data)
        except OSError:
            return False
        return True

    def _serve(self) -> None:
        head = _recv_exact(self._server, 12)
        if head is None:
            return
        order, major, minor, name_len, data_len = struct.unpack("<BxHHHH2x", head)
        rest = _recv_exact(self._server, _words4(name_len) + _words4(data_len))
        if rest is None:
            return
        name = rest[:name_len]
        data = rest[_words4(name_len) : _words4(name_len) + data_len]
        self.setup_request = FakeSetupRequest(order, major, minor, name, data)
        if self.stall_setup:
            self._released.wait()
            return
        if self.expect_cookie is not None and data != self.expect_cookie:
            self._send(
                fake_failed_reply(
                    b"Authorization required, but no authorization protocol specified\n"
                )
            )
            return
        if not self._send(self.setup_reply) or self.setup_reply[0] != 1:
            return
        seq = 0
        while True:
            header = _recv_exact(self._server, 4)
            if header is None:
                return
            opcode, minor_op, length = struct.unpack("<BBH", header)
            if length == 0:
                raise AssertionError("a request used BIG-REQUESTS framing")
            tail = _recv_exact(self._server, 4 * length - 4)
            if tail is None:
                return
            seq += 1
            req = FakeRequest(opcode=opcode, data=minor_op, raw=header + tail, seq=seq)
            self.requests.append(req)
            answer = self._answer(req)
            if answer is STALL:
                self._released.wait()
                return
            if answer is DROP:
                # The write half only: on macOS SHUT_RDWR flushes the read half and then
                # usually fails with ENOTCONN, and a client sending at that moment never
                # reads EOF.
                try:
                    self._server.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                return
            if isinstance(answer, (bytes, bytearray)) and answer:
                packets = b"".join(self._before_reply) + bytes(answer)
                self._before_reply.clear()
                if not self._send(packets):
                    return

    def _answer(self, req: FakeRequest) -> object:
        keys: tuple[int | tuple[int, int], ...] = ((req.opcode, req.data), req.opcode)
        if any(k in self._stall_on for k in keys):
            return STALL
        if any(k in self._drop_on for k in keys):
            return DROP
        if self.display is not None and self.display.other_client is not None:
            self.display.other_client(req)
        if self.script is not None:
            if not self.script:
                self.mismatches.append(f"request {req.seq} ({req.opcode}) is past the script")
                return DROP
            expected, scripted = self.script.pop(0)
            if req.raw != expected:
                self.mismatches.append(
                    f"request {req.seq}: sent {req.raw.hex()}, the script expects {expected.hex()}"
                )
                return DROP
            return scripted
        queued = self._fail.get(req.opcode)
        if queued:
            code, resource = queued.pop(0)
            return error(req.seq, code, major=req.opcode, minor=req.data, resource=resource)
        for key in keys:
            handler = self.handlers.get(key)
            if handler is not None:
                return handler(req)
        if self.display is not None:
            opcode_of = {name: info[0] for name, info in self.display.extensions.items()}
            answer = self.display.handle(req, opcode_of)
            if (
                answer is not None
                or req.opcode in _MODEL_HANDLERS
                or req.opcode in opcode_of.values()
            ):
                return answer
        if req.opcode == xw.OP_INTERN_ATOM:
            atom = PREDEFINED_ATOMS.get(req.name(), 0)
            return reply(req.seq, body=struct.pack("<I", atom))
        if req.opcode == xw.OP_QUERY_EXTENSION:
            return reply(req.seq, body=struct.pack("<BBBB", 0, 0, 0, 0))
        if req.opcode == xw.OP_GET_INPUT_FOCUS:
            return reply(req.seq, data=xw.REVERT_TO_NONE, body=struct.pack("<I", 1))
        if req.opcode in VOID_OPCODES:
            return None
        self.unhandled.append(req)
        return error(req.seq, 17, major=req.opcode, minor=req.data)


def _words4(size: int) -> int:
    return size + (-size % 4)


def connect_fake(
    server: FakeXServer,
    *,
    screen: int = 0,
    cookie: xw.XAuthCookie | None = None,
    deadline: float = 1e9,
    clock: Callable[[], float] = lambda: 0.0,
    request_timeout: float = xw.REQUEST_TIMEOUT_SECS,
) -> xw.X11Connection:
    """Handshake an X11Connection over the fake's client socket.

    The default clock is frozen at 0 with a far deadline, so every bound is the
    per-request one and a test never waits on the real clock unless it stalls
    the fake on purpose.
    """
    return xw.X11Connection.handshake(
        server.client,
        screen=screen,
        cookie=cookie,
        deadline=deadline,
        clock=clock,
        request_timeout=request_timeout,
    )
