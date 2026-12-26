"""Tests for the stdlib X11 wire client (``computer_use/x11_wire.py``).

Two kinds of evidence. Recorded bytes from real Xvfb servers
(``computer_use_x11_recorded``) pin every request encoding to what a real server
accepted and every reply decoder to what a real server sent. The fake server
(``computer_use_x11_fake``) drives the paths a quiet Xvfb never shows:
protocol errors, interleaved events, sequence wrap, stalls and drops.

Every test runs over ``socket.socketpair()`` with an injected clock. A stall
test handshakes under the default bound and leaves only the wait the fake never
answers short (``STALL_WAIT_SECS``), so its outcome does not depend on the
runner's speed.
"""

from __future__ import annotations

import os
import socket
import struct
import sys
from pathlib import Path
from typing import Any, Callable

import pytest
from computer_use_x11_fake import (
    DEFAULT_XRES_OPCODE,
    DEFAULT_XTEST_OPCODE,
    DROP,
    STALL,
    FakeDisplay,
    FakeRequest,
    FakeXServer,
    connect_fake,
    default_setup,
    encode_setup,
    error,
    event,
    fake_authenticate_reply,
    fake_failed_reply,
    fake_setup_reply,
    generic_event,
    reply,
)
from computer_use_x11_recorded import (
    AL2_SETUP_REPLY,
    AL2023_RECORDED_PID,
    AL2023_SETUP_REPLY,
    AL2023_STEPS,
)

from kiro_crew import platform_compat
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

Clock = Callable[[], float]
COOKIE = bytes(range(0xA0, 0xB0))
HOST = "kc-test-host"

needs_unix_path_sockets = pytest.mark.skipif(
    not hasattr(socket, "AF_UNIX") or sys.platform == "win32",
    reason="AF_UNIX path sockets are needed",
)
needs_abstract_sockets = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="abstract sockets are Linux-only"
)


class StepClock:
    """A clock that moves only when the test says so."""

    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def xauth_entry(family: int, address: bytes, number: bytes, name: bytes, data: bytes) -> bytes:
    out = struct.pack(">H", family)
    for part in (address, number, name, data):
        out += struct.pack(">H", len(part)) + part
    return out


def mit(
    family: int = xw.FAMILY_LOCAL,
    *,
    address: bytes = HOST.encode(),
    number: bytes = b"0",
    data: bytes = COOKIE,
) -> bytes:
    return xauth_entry(family, address, number, b"MIT-MAGIC-COOKIE-1", data)


# DISPLAY parsing.


@pytest.mark.parametrize(
    "value, number, screen",
    [(":0", 0, 0), (":97", 97, 0), (":1.2", 1, 2), ("unix:3", 3, 0), ("unix:3.1", 3, 1)],
)
def test_a_local_display_parses(value: str, number: int, screen: int) -> None:
    assert xw.parse_display(value) == xw.DisplayAddress(number=number, screen=screen, raw=value)


@pytest.mark.parametrize(
    "value", ["localhost:0", "127.0.0.1:0", "[::1]:0", "host:10.0", "host::0", "unix/host:0"]
)
def test_a_display_on_another_host_is_refused_as_tcp(value: str) -> None:
    with pytest.raises(xw.X11DisplayError) as info:
        xw.parse_display(value)
    assert info.value.kind == xw.DISPLAY_TCP
    assert str(info.value) == "TCP"


def test_a_path_display_is_refused() -> None:
    with pytest.raises(xw.X11DisplayError) as info:
        xw.parse_display("/private/tmp/com.apple.launchd.abc/org.xquartz:0")
    assert info.value.kind == xw.DISPLAY_PATH


@pytest.mark.parametrize(
    "value", ["", ":", "0", ":x", ":0.", ":0.x", ": 0", ":0 ", ":0\n", ":\u0661", ":1234567890"]
)
def test_a_malformed_display_is_refused(value: str) -> None:
    with pytest.raises(xw.X11DisplayError) as info:
        xw.parse_display(value)
    assert info.value.kind == xw.DISPLAY_MALFORMED


# The authority file.


def test_xauthority_path_prefers_the_variable_then_home() -> None:
    assert xw.xauthority_path({"XAUTHORITY": "/run/a", "HOME": "/h"}) == "/run/a"
    assert xw.xauthority_path({"XAUTHORITY": "", "HOME": "/h"}) == os.path.join("/h", ".Xauthority")
    assert xw.xauthority_path({"HOME": "/h"}, home="/given") == os.path.join(
        "/given", ".Xauthority"
    )


def test_xauthority_path_falls_back_to_the_password_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(xw, "_pwd_home", lambda: "/pw/home")
    assert xw.xauthority_path({}) == os.path.join("/pw/home", ".Xauthority")
    monkeypatch.setattr(xw, "_pwd_home", lambda: "")
    assert xw.xauthority_path({}) is None


def test_the_first_matching_entry_wins_in_file_order() -> None:
    other = bytes(16)
    data = (
        mit(address=b"another-host", data=other)
        + mit(number=b"1", data=other)
        + xauth_entry(xw.FAMILY_LOCAL, HOST.encode(), b"0", b"XDM-AUTHORIZATION-1", other)
        + mit(data=b"short")
        + mit()
        + mit(xw.FAMILY_WILD, address=b"", data=other)
    )
    cookie = xw.find_cookie(data, hostname=HOST, display=0)
    assert cookie is not None and cookie.data == COOKIE and cookie.name == xw.COOKIE_NAME


def test_a_wild_entry_and_an_empty_number_match_any_display() -> None:
    assert xw.find_cookie(mit(xw.FAMILY_WILD, address=b"x", number=b"7"), hostname=HOST, display=7)
    found = xw.find_cookie(mit(number=b""), hostname=HOST, display=42)
    assert found is not None and found.data == COOKIE


def test_no_entry_for_this_host_or_display_gives_none() -> None:
    data = mit(address=b"another-host") + mit(number=b"5") + mit(2, address=b"\x7f\0\0\x01")
    assert xw.find_cookie(data, hostname=HOST, display=0) is None


def test_a_truncated_file_gives_what_it_held_before_the_cut() -> None:
    whole = mit(address=b"another-host") + mit()
    for cut in range(1, len(whole)):
        assert xw.find_cookie(whole[:cut], hostname=HOST, display=0) is None
    tail_cut = whole + mit(xw.FAMILY_WILD)[:5]
    found = xw.find_cookie(tail_cut, hostname=HOST, display=0)
    assert found is not None and found.data == COOKIE


def test_a_cookie_never_shows_its_bytes() -> None:
    cookie = xw.XAuthCookie(name=xw.COOKIE_NAME, data=COOKIE)
    for text in (repr(cookie), str(cookie), f"{cookie}", repr([cookie])):
        assert COOKIE.hex() not in text and "a0a1" not in text
        assert "redacted" in text


def test_read_cookie_reads_the_named_file(tmp_path: Path) -> None:
    path = tmp_path / "auth"
    path.write_bytes(mit(number=b"3"))
    cookie = xw.read_cookie({"XAUTHORITY": str(path)}, display=3, hostname=HOST)
    assert cookie is not None and cookie.data == COOKIE


def test_read_cookie_uses_home_when_the_variable_is_unset(tmp_path: Path) -> None:
    (tmp_path / ".Xauthority").write_bytes(mit())
    cookie = xw.read_cookie({"HOME": str(tmp_path)}, display=0, hostname=HOST)
    assert cookie is not None and cookie.data == COOKIE


def test_a_missing_or_oversized_file_gives_none(tmp_path: Path) -> None:
    assert (
        xw.read_cookie({"XAUTHORITY": str(tmp_path / "absent")}, display=0, hostname=HOST) is None
    )
    big = tmp_path / "big"
    big.write_bytes(mit() + b"\0" * 64)
    assert xw.read_cookie({"XAUTHORITY": str(big)}, display=0, hostname=HOST, max_bytes=32) is None
    assert xw.read_cookie({"XAUTHORITY": str(big)}, display=0, hostname=HOST) is not None


# The connection setup.


def test_the_recorded_al2_setup_parses() -> None:
    with FakeXServer(setup=AL2_SETUP_REPLY) as server:
        conn = connect_fake(server)
        setup = conn.setup
        assert setup.release == 12004000
        assert setup.vendor == "The X.Org Foundation"
        assert (setup.resource_id_base, setup.resource_id_mask) == (0xA00000, 0x1FFFFF)
        assert setup.max_request_length == 65535
        assert setup.image_byte_order == 0
        assert (setup.min_keycode, setup.max_keycode) == (8, 255)
        assert [(f.depth, f.bits_per_pixel, f.scanline_pad) for f in setup.formats] == [
            (1, 1, 32),
            (4, 8, 32),
            (8, 8, 32),
            (16, 16, 32),
            (24, 32, 32),
            (32, 32, 32),
        ]
        assert conn.root == 0x43 == conn.screen.root
        assert (conn.screen.width, conn.screen.height) == (1600, 1000)
        assert (conn.screen.root_visual, conn.screen.root_depth) == (0x21, 24)
        depths = {d.depth: d.visuals for d in conn.screen.depths}
        assert set(depths) == {24, 1, 4, 8, 16, 32}
        assert [v.visual_id for v in depths[24]] == [0x21, 0x22]
        truecolor = depths[24][0]
        assert (truecolor.klass, truecolor.red_mask, truecolor.green_mask, truecolor.blue_mask) == (
            4,
            0xFF0000,
            0x00FF00,
            0x0000FF,
        )
        assert [v.visual_id for v in depths[32]] == [0x41]
        conn.close()
        assert server.setup_request is not None
        assert server.setup_request.byte_order == xw.BYTE_ORDER_LSB
        assert (server.setup_request.major, server.setup_request.minor) == (11, 0)


def test_the_recorded_al2023_setup_parses() -> None:
    with FakeXServer(setup=AL2023_SETUP_REPLY) as server:
        conn = connect_fake(server)
        assert conn.setup.release == 12101013
        assert conn.setup.resource_id_base == 0xC00000
        assert conn.root == 0x21F
        depths = {d.depth: d.visuals for d in conn.screen.depths}
        assert len(depths[24]) == 80 and len(depths[32]) == 20
        assert depths[32][0].visual_id == 0x40
        conn.close()


def test_an_encoded_setup_round_trips() -> None:
    info = default_setup(root=0x99, width=800, height=600, vendor="Some Vendor", image_byte_order=1)
    with FakeXServer(setup=encode_setup(info)) as server:
        conn = connect_fake(server)
        assert conn.setup == info
        conn.close()


def test_the_cookie_goes_in_the_setup_request() -> None:
    cookie = xw.XAuthCookie(name=xw.COOKIE_NAME, data=COOKIE)
    with FakeXServer(expect_cookie=COOKIE) as server:
        conn = connect_fake(server, cookie=cookie)
        conn.close()
        assert server.setup_request is not None
        assert server.setup_request.auth_name == b"MIT-MAGIC-COOKIE-1"
        assert server.setup_request.auth_data == COOKIE


def test_no_cookie_sends_an_empty_authorization() -> None:
    with FakeXServer() as server:
        connect_fake(server).close()
        assert server.setup_request is not None
        assert (server.setup_request.auth_name, server.setup_request.auth_data) == (b"", b"")


def test_a_refused_setup_raises_with_the_reason_and_never_the_cookie() -> None:
    cookie = xw.XAuthCookie(name=xw.COOKIE_NAME, data=COOKIE)
    with FakeXServer(expect_cookie=b"\x01" * 16) as server:
        with pytest.raises(xw.X11AuthError) as info:
            connect_fake(server, cookie=cookie)
    assert info.value.reason == "Authorization required, but no authorization protocol specified"
    for text in (str(info.value), repr(info.value), repr(info.value.args)):
        assert COOKIE.hex() not in text and "\\xa0" not in text


def test_a_failed_reason_is_cut_to_printable_ascii() -> None:
    reason = b"bad\x00\x1b[31m\n\xffcookie " + b"x" * 230
    with FakeXServer(setup=fake_failed_reply(reason)) as server:
        with pytest.raises(xw.X11AuthError) as info:
            connect_fake(server)
    text = str(info.value)
    assert len(text) == 200
    assert text.startswith("bad [31m cookie x")
    assert all(" " <= c <= "~" for c in text)


def test_an_authenticate_answer_is_an_auth_error() -> None:
    with FakeXServer(setup=fake_authenticate_reply(b"more please\0\0")) as server:
        with pytest.raises(xw.X11AuthError) as info:
            connect_fake(server)
    assert info.value.reason == "more please"


def test_a_screen_the_server_does_not_have_is_refused() -> None:
    with FakeXServer() as server:
        with pytest.raises(xw.X11DisplayError) as info:
            connect_fake(server, screen=1)
    assert info.value.kind == xw.DISPLAY_SCREEN


@pytest.mark.parametrize("cut", [8, 40, 60, 100])
def test_a_truncated_setup_body_is_a_lost_connection(cut: int) -> None:
    whole = fake_setup_reply()
    prefix = bytearray(whole[:8])
    struct.pack_into("<H", prefix, 6, (cut - 8 + 3) // 4)
    body = whole[8:cut]
    body += b"\0" * (-len(body) % 4)
    with FakeXServer(setup=bytes(prefix) + body) as server:
        with pytest.raises(xw.X11ConnectionLost):
            connect_fake(server)


def test_an_unknown_setup_status_or_version_is_a_lost_connection() -> None:
    whole = bytearray(fake_setup_reply())
    whole[0] = 7
    with FakeXServer(setup=bytes(whole)) as server:
        with pytest.raises(xw.X11ConnectionLost):
            connect_fake(server)
    whole = bytearray(fake_setup_reply())
    struct.pack_into("<H", whole, 2, 12)
    with FakeXServer(setup=bytes(whole)) as server:
        with pytest.raises(xw.X11ConnectionLost):
            connect_fake(server)


# A recorded session, replayed byte for byte.


def _replay_results() -> list[object]:
    script = [(bytes.fromhex(req), bytes.fromhex(rep)) for *_, req, rep in AL2023_STEPS]
    results: list[object] = []
    with FakeXServer(setup=AL2023_SETUP_REPLY, script=script) as server:
        conn = connect_fake(server)
        for method, args, kwargs, _req, _rep in AL2023_STEPS:
            call_args = tuple(
                bytes.fromhex(a) if method == "send_event" and isinstance(a, str) else a
                for a in args
            )
            try:
                results.append(getattr(conn, method)(*call_args, **kwargs))
            except xw.X11RequestError as exc:
                results.append(exc)
        conn.close()
    return results


def test_every_request_encodes_as_a_real_server_accepted_it() -> None:
    # The fake fails at close when any request differs from the recorded bytes.
    assert len(_replay_results()) == len(AL2023_STEPS)


def test_real_replies_decode() -> None:
    calc = 0x600004
    r = _replay_results()
    xtest, xres, xwayland = r[0], r[1], r[2]
    assert isinstance(xtest, xw.ExtensionInfo) and xtest.present and xtest.major_opcode == 132
    assert isinstance(xres, xw.ExtensionInfo) and xres.present and xres.major_opcode == 148
    assert isinstance(xwayland, xw.ExtensionInfo) and not xwayland.present
    assert r[3] == (2, 2) and r[4] == (1, 2)
    assert r[5] == (AL2023_RECORDED_PID,)
    assert r[6:10] == [243, 228, 244, 0]
    tree = r[10]
    assert isinstance(tree, xw.TreeReply)
    assert (tree.root, tree.parent, len(tree.children), tree.children[-1]) == (0x21F, 0, 10, calc)
    assert r[11] == xw.PropertyReply(
        type=xw.ATOM_STRING, format=8, value=b"Calculator", bytes_after=0
    )
    assert r[12] == (358798,)
    assert r[13] == xw.WindowAttributes(
        visual=0x40,
        klass=xw.CLASS_INPUT_OUTPUT,
        map_state=xw.MAP_VIEWABLE,
        override_redirect=False,
        all_event_masks=4423808,
        your_event_mask=0,
        do_not_propagate_mask=0,
    )
    assert r[14] == xw.Geometry(
        root=0x21F, depth=32, x=0, y=0, width=360, height=635, border_width=0
    )
    assert r[15] == xw.Translated(same_screen=True, child=calc, x=0, y=0)
    assert r[16] == xw.Translated(same_screen=True, child=calc, x=10, y=10)
    assert r[17] == r[11]
    assert r[18] == xw.PropertyReply(type=228, format=8, value=b"Calculator", bytes_after=0)
    assert isinstance(r[19], xw.PropertyReply)
    assert r[19].value == b"gnome-calculator\0gnome-calculator\0"
    assert isinstance(r[20], xw.PropertyReply) and r[20].format == 32
    assert struct.unpack("<I", r[20].value) == (358798,)
    assert r[21] == xw.PropertyReply(type=xw.ATOM_STRING, format=8, value=b"", bytes_after=10)
    assert r[22] is None
    assert r[23] == xw.FocusReply(revert_to=xw.REVERT_TO_PARENT, focus=calc)
    assert r[24] == xw.PointerReply(True, 0x21F, 0, 800, 500, 800, 500, 0)
    km = r[25]
    assert isinstance(km, xw.KeyboardMapping) and km.keysyms_per_keycode == 7
    assert km.keysyms[:2] == (ord("a"), ord("A")) and km.keysyms[7:9] == (ord("s"), ord("S"))
    mm = r[26]
    assert isinstance(mm, xw.ModifierMapping) and mm.keycodes_per_modifier == 4
    assert mm.keycodes[:8] == (50, 62, 0, 0, 66, 0, 0, 0)
    image = r[27]
    assert isinstance(image, xw.ImageReply)
    assert (image.depth, image.visual, len(image.data)) == (32, 0x40, 32)
    bad_drawable = r[28]
    assert isinstance(bad_drawable, xw.X11RequestError)
    assert (bad_drawable.name, bad_drawable.major, bad_drawable.resource) == (
        "BadDrawable",
        14,
        0x7FFFFFFF,
    )
    assert r[29] is None
    surfaced = r[30]
    assert isinstance(surfaced, xw.X11RequestError)
    assert (surfaced.name, surfaced.major, surfaced.code) == ("BadWindow", xw.OP_SET_INPUT_FOCUS, 3)
    assert surfaced.sequence == 30
    assert r[31:34] == [None, None, None]
    assert isinstance(r[34], xw.PointerReply) and (r[34].root_x, r[34].root_y) == (801, 501)
    assert isinstance(r[36], xw.PointerReply) and (r[36].root_x, r[36].root_y) == (800, 500)


# Requests against the model display.


EDITOR = 0x400001
EDITOR_CHILD = 0x400002
HIDDEN = 0x600001


def _display() -> FakeDisplay:
    # Kiro Crew's own client base is 0xa00000; the windows belong to two others.
    d = FakeDisplay(own_pid=4242)
    d.add_window(EDITOR, x=10, y=20, width=300, height=200, title="Editor", wm_class=("ed", "Ed"))
    d.add_window(EDITOR_CHILD, parent=EDITOR, x=5, y=6, width=50, height=40)
    d.add_window(HIDDEN, x=400, y=0, width=100, height=100, map_state=xw.MAP_UNMAPPED)
    d.set_client_pids(EDITOR, 777)
    return d


def test_core_requests_against_the_model() -> None:
    d = _display()
    with FakeXServer(display=d) as server, connect_fake(server) as conn:
        assert conn.query_tree(conn.root).children == (EDITOR, HIDDEN)
        assert conn.query_tree(EDITOR) == xw.TreeReply(conn.root, conn.root, (EDITOR_CHILD,))
        geo = conn.get_geometry(EDITOR_CHILD)
        assert (geo.x, geo.y, geo.width, geo.height, geo.depth) == (5, 6, 50, 40, 24)
        moved = conn.translate_coordinates(EDITOR_CHILD, conn.root, 0, 0)
        assert (moved.x, moved.y, moved.child) == (15, 26, EDITOR)
        inner = conn.translate_coordinates(conn.root, EDITOR, 16, 27)
        assert (inner.x, inner.y, inner.child) == (6, 7, EDITOR_CHILD)
        assert conn.translate_coordinates(conn.root, conn.root, 450, 50).child == 0
        assert conn.get_window_attributes(HIDDEN).map_state == xw.MAP_UNMAPPED
        wm_name = d.atom("_NET_WM_NAME")
        assert conn.intern_atom("_NET_WM_NAME") == wm_name
        assert conn.intern_atom("NOT_THERE") == 0
        name = conn.get_property(EDITOR, xw.ATOM_WM_NAME, type_=xw.ATOM_STRING)
        assert name == xw.PropertyReply(xw.ATOM_STRING, 8, b"Editor", 0)
        part = conn.get_property(EDITOR, xw.ATOM_WM_CLASS, long_length=1)
        assert part == xw.PropertyReply(xw.ATOM_STRING, 8, b"ed\0E", 2)
        assert conn.get_property(EDITOR_CHILD, xw.ATOM_WM_NAME) is None
        assert conn.xres_client_pids(DEFAULT_XRES_OPCODE, EDITOR_CHILD) == (777,)
        assert conn.xres_client_pids(DEFAULT_XRES_OPCODE, conn.setup.resource_id_base) == (4242,)
        assert conn.xres_client_pids(DEFAULT_XRES_OPCODE, HIDDEN) == ()


def test_input_requests_against_the_model() -> None:
    d = _display()
    d.set_keysyms(38, ord("a"), ord("A"))
    with FakeXServer(display=d) as server, connect_fake(server) as conn:
        conn.set_input_focus(EDITOR)
        assert conn.get_input_focus() == xw.FocusReply(xw.REVERT_TO_PARENT, EDITOR)
        conn.set_input_focus(HIDDEN)
        with pytest.raises(xw.X11RequestError) as info:
            conn.sync()
        assert info.value.name == "BadMatch"
        ev = struct.pack(
            "<BBHIIIIhhhhHBx", xw.BUTTON_PRESS, 1, 0, 0, conn.root, EDITOR, 0, 20, 30, 10, 10, 0, 1
        )
        conn.send_event(EDITOR, ev, event_mask=0)
        op = DEFAULT_XTEST_OPCODE
        conn.xtest_fake_input(op, type_=xw.MOTION_NOTIFY, detail=0, root=conn.root, x=11, y=12)
        conn.xtest_fake_input(op, type_=xw.BUTTON_PRESS, detail=1)
        conn.xtest_fake_input(op, type_=xw.KEY_PRESS, detail=38)
        pointer = conn.query_pointer(conn.root)
        assert (pointer.root_x, pointer.root_y, pointer.mask, pointer.child) == (11, 12, 0x100, 0)
        conn.xtest_fake_input(op, type_=xw.KEY_RELEASE, detail=38)
        conn.xtest_fake_input(op, type_=xw.BUTTON_RELEASE, detail=1)
        conn.sync()
        assert d.sent_events == [(EDITOR, 0, False, ev)]
        assert [i[:2] for i in d.fake_inputs] == [(6, 0), (4, 1), (2, 38), (3, 38), (5, 1)]
        assert not d.held_keys and d.buttons == 0
        km = conn.get_keyboard_mapping(38, 1)
        assert km == xw.KeyboardMapping(2, (ord("a"), ord("A")))
        mm = conn.get_modifier_mapping()
        assert mm.keycodes_per_modifier == 2 and mm.keycodes[:2] == (50, 62)
        assert conn.xtest_get_version(op) == (2, 2)
        assert conn.xres_query_version(DEFAULT_XRES_OPCODE) == (1, 2)


def test_a_large_image_reply_is_read_whole() -> None:
    d = _display()
    win = d.windows[EDITOR]
    win.pixels = bytes(i % 251 for i in range(4 * win.width * win.height))
    with FakeXServer(display=d) as server, connect_fake(server) as conn:
        image = conn.get_image(EDITOR, 0, 0, win.width, 100)
        assert image.depth == 24 and image.visual == 0x21
        assert image.data == win.pixels[: 4 * win.width * 100]
        assert conn.get_input_focus().focus == xw.REVERT_TO_POINTER_ROOT


def test_absent_extensions_read_as_absent() -> None:
    with (
        FakeXServer(display=FakeDisplay(xtest=False, xres=False)) as server,
        connect_fake(server) as conn,
    ):
        for name in (xw.EXT_XTEST, xw.EXT_XRES, xw.EXT_XWAYLAND):
            assert conn.query_extension(name) == xw.ExtensionInfo(False, 0, 0, 0)


# Sequence numbers, errors and events.


def test_a_request_error_names_the_request() -> None:
    with FakeXServer(display=_display()) as server, connect_fake(server) as conn:
        with pytest.raises(xw.X11RequestError) as info:
            conn.get_geometry(0x1234)
        err = info.value
        assert (err.code, err.name, err.major, err.minor, err.resource) == (
            9,
            "BadDrawable",
            14,
            0,
            0x1234,
        )
        assert err.sequence == 1
        assert conn.query_tree(conn.root).root == conn.root


def test_an_unknown_error_code_still_has_a_name() -> None:
    with FakeXServer() as server, connect_fake(server) as conn:
        server.fail_next(xw.OP_GET_INPUT_FOCUS, 160)
        with pytest.raises(xw.X11RequestError) as info:
            conn.get_input_focus()
        assert info.value.name == "error 160"


def test_a_void_request_error_surfaces_at_the_next_reply_wait() -> None:
    with FakeXServer(display=_display()) as server, connect_fake(server) as conn:
        conn.send_event(0xDEAD, bytes(32), event_mask=0)
        conn.set_input_focus(EDITOR)
        with pytest.raises(xw.X11RequestError) as info:
            conn.get_input_focus()
        assert (info.value.name, info.value.major, info.value.sequence) == (
            "BadWindow",
            xw.OP_SEND_EVENT,
            1,
        )
        assert conn.get_input_focus().focus == EDITOR


def test_the_first_of_several_void_errors_is_raised() -> None:
    with FakeXServer(display=_display()) as server, connect_fake(server) as conn:
        conn.set_input_focus(0xBAD1)
        conn.set_input_focus(0xBAD2)
        with pytest.raises(xw.X11RequestError) as info:
            conn.sync()
        assert info.value.resource == 0xBAD1
        conn.sync()


def test_events_while_waiting_are_skipped() -> None:
    with FakeXServer() as server, connect_fake(server) as conn:
        server.events_before_next_reply(
            event(xw.MOTION_NOTIFY, seq=0),
            event(xw.BUTTON_PRESS | xw.SEND_EVENT_BIT, detail=1),
            event(11, body=b"\xff" * 28),
            generic_event(extension=131, evtype=17, payload=b"\x01" * 60),
            generic_event(extension=131, evtype=1),
        )
        assert conn.get_input_focus().focus == 1
        assert conn.get_input_focus().focus == 1


def test_a_reply_for_another_request_is_a_lost_connection() -> None:
    with FakeXServer() as server:
        server.on(xw.OP_GET_INPUT_FOCUS, lambda req: reply(req.seq + 1, body=struct.pack("<I", 1)))
        conn = connect_fake(server)
        with pytest.raises(xw.X11ConnectionLost):
            conn.get_input_focus()
        assert conn.closed


def test_an_error_for_a_request_not_sent_is_a_lost_connection() -> None:
    with FakeXServer() as server:
        server.on(xw.OP_GET_INPUT_FOCUS, lambda req: error(req.seq + 5, 3, major=43))
        conn = connect_fake(server)
        with pytest.raises(xw.X11ConnectionLost):
            conn.get_input_focus()


def test_an_oversized_reply_is_refused_before_its_body_is_read() -> None:
    huge = (xw.MAX_REPLY_BYTES - 32) // 4 + 1

    def oversized(req: object) -> bytes:
        seq = getattr(req, "seq")
        return struct.pack("<BBHI24x", 1, 0, seq, huge)

    with FakeXServer() as server:
        server.on(xw.OP_GET_IMAGE, oversized)
        conn = connect_fake(server)
        with pytest.raises(xw.X11ConnectionLost):
            conn.get_image(conn.root, 0, 0, 1, 1)
        assert conn.closed


def test_an_oversized_generic_event_is_refused() -> None:
    with FakeXServer() as server:
        server.events_before_next_reply(
            struct.pack("<BBHI24x", xw.GENERIC_EVENT, 131, 0, (xw.MAX_REPLY_BYTES - 32) // 4 + 1)
        )
        conn = connect_fake(server)
        with pytest.raises(xw.X11ConnectionLost):
            conn.get_input_focus()


def test_a_malformed_reply_body_is_a_lost_connection() -> None:
    def bad_format(req: object) -> bytes:
        return reply(getattr(req, "seq"), data=7, body=struct.pack("<III12x", xw.ATOM_STRING, 0, 1))

    with FakeXServer() as server:
        server.on(xw.OP_GET_PROPERTY, bad_format)
        conn = connect_fake(server)
        with pytest.raises(xw.X11ConnectionLost):
            conn.get_property(conn.root, xw.ATOM_WM_NAME)


def test_sequence_numbers_cross_the_16_bit_wrap() -> None:
    with FakeXServer(display=_display()) as server, connect_fake(server) as conn:
        for _ in range(3):
            conn.get_input_focus()
        # Jump both ends to just under the wrap, as a long dispatch would reach it.
        server_seq = 65533
        conn._seq = conn._done = server_seq
        server.on(
            xw.OP_GET_INPUT_FOCUS,
            lambda req: reply(req.seq + server_seq - 3, body=struct.pack("<I", 1)),
        )
        server.on(
            xw.OP_SET_INPUT_FOCUS,
            lambda req: error(req.seq + server_seq - 3, 3, major=xw.OP_SET_INPUT_FOCUS, resource=7),
        )
        for _ in range(2):
            conn.get_input_focus()
        conn.set_input_focus(7)
        with pytest.raises(xw.X11RequestError) as info:
            conn.sync()
        assert info.value.sequence == 65536
        assert conn.get_input_focus().focus == 1


def test_a_long_run_of_void_requests_is_resynchronised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xw, "_MAX_UNSYNCED_REQUESTS", 4)
    with FakeXServer(display=_display()) as server, connect_fake(server) as conn:
        for _ in range(9):
            conn.set_input_focus(EDITOR)
        conn.sync()
        ops = server.opcodes()
        assert ops.count(xw.OP_SET_INPUT_FOCUS) == 9
        assert ops.count(xw.OP_GET_INPUT_FOCUS) == 3
        assert ops[4] == xw.OP_GET_INPUT_FOCUS


# Deadlines, stalls and drops.

#: How long a wait the fake never answers lasts. It sets only how long the
#: timeout path takes: the handshake and every answered request before it run
#: under the default bound, so no passing run depends on it.
STALL_WAIT_SECS = 0.05


def _connect_near_deadline(
    server: FakeXServer,
    *,
    deadline: float = xw.REQUEST_TIMEOUT_SECS,
    request_timeout: float = xw.REQUEST_TIMEOUT_SECS,
) -> xw.X11Connection:
    """Handshake under the default bound, then leave STALL_WAIT_SECS of the deadline.

    The injected clock stands still through the handshake and then moves to just
    before the deadline, so only the next wait is short.
    """
    clock = StepClock(0.0)
    conn = connect_fake(server, clock=clock, deadline=deadline, request_timeout=request_timeout)
    clock.now = deadline - STALL_WAIT_SECS
    return conn


def test_a_past_deadline_sends_no_setup() -> None:
    clock = StepClock(10.0)
    server = FakeXServer()
    with pytest.raises(xw.X11Timeout):
        xw.X11Connection.handshake(
            server.client, screen=0, cookie=None, deadline=5.0, clock=clock
        )  # flake-ok: injected clock, the deadline is a value already past
    server.join()
    assert server.setup_request is None
    server.close()


def test_a_past_deadline_sends_no_request() -> None:
    clock = StepClock(0.0)
    with FakeXServer() as server:
        conn = connect_fake(
            server, clock=clock, deadline=5.0
        )  # flake-ok: injected clock, never a wait
        clock.now = 5.0
        with pytest.raises(xw.X11Timeout):
            conn.intern_atom("WM_NAME")
        assert conn.closed
        server.join()
        assert server.requests == []


def test_a_stalled_reply_times_out_and_closes() -> None:
    with FakeXServer() as server:
        server.stall_on(xw.OP_QUERY_TREE)
        conn = _connect_near_deadline(server)
        with pytest.raises(xw.X11Timeout):
            conn.query_tree(conn.root)
        assert conn.closed
        with pytest.raises(xw.X11ConnectionLost):
            conn.get_input_focus()
        # No answer came back, so nothing orders the fake's record before this read.
        wait_until(lambda: server.requests, describe=server.opcodes)
        assert server.opcodes() == [xw.OP_QUERY_TREE]


def test_a_stalled_setup_times_out() -> None:
    with FakeXServer(stall_setup=True) as server:
        with pytest.raises(xw.X11Timeout):
            connect_fake(
                server, request_timeout=STALL_WAIT_SECS
            )  # flake-ok: the fake never answers setup, the bound only sets the wait
        wait_until(lambda: server.setup_request is not None)


def test_the_dispatch_deadline_wins_over_the_request_bound() -> None:
    with FakeXServer() as server:
        server.stall_on(xw.OP_GET_INPUT_FOCUS)
        conn = _connect_near_deadline(
            server, request_timeout=60.0
        )  # flake-ok: a request bound past the deadline, which ends the wait first
        with pytest.raises(xw.X11Timeout):
            conn.get_input_focus()


def test_a_scoped_deadline_binds_only_the_requests_inside_it() -> None:
    clock = StepClock(0.0)
    with FakeXServer() as server:
        conn = connect_fake(
            server, clock=clock, deadline=60.0
        )  # flake-ok: injected clock, never a wait
        with conn.until(5.0):
            conn.sync()
        # The dispatch still has its own deadline, which a later bound does not move.
        clock.now = 6.0
        conn.sync()
        with conn.until(5.0), pytest.raises(xw.X11Timeout):
            conn.sync()
    clock = StepClock(0.0)
    with FakeXServer() as server:
        conn = connect_fake(
            server, clock=clock, deadline=60.0
        )  # flake-ok: injected clock, never a wait
        clock.now = 61.0
        with conn.until(100.0), pytest.raises(xw.X11Timeout):
            conn.sync()


def test_the_request_bound_ends_a_wait_a_far_deadline_would_not() -> None:
    clock = StepClock(0.0)

    def late(req: FakeRequest) -> bytes:
        # The request's own bound runs out on the injected clock and an event
        # arrives instead of the reply. The clock moves before the event is sent,
        # so the client reads it no later than its next wait.
        clock.now = xw.REQUEST_TIMEOUT_SECS
        return event(xw.MOTION_NOTIFY)

    with FakeXServer() as server:
        server.on(xw.OP_GET_INPUT_FOCUS, late)
        conn = connect_fake(server, clock=clock)
        with pytest.raises(xw.X11Timeout):
            conn.get_input_focus()
        assert conn.closed


def test_a_dropped_connection_is_lost_and_stays_closed() -> None:
    with FakeXServer() as server:
        server.drop_on(xw.OP_GET_INPUT_FOCUS)
        conn = connect_fake(server)
        with pytest.raises(xw.X11ConnectionLost):
            conn.sync()
        assert conn.closed
        with pytest.raises(xw.X11ConnectionLost):
            conn.query_tree(1)
        conn.close()
        assert server.opcodes() == [xw.OP_GET_INPUT_FOCUS]


def test_a_handler_can_stall_or_drop() -> None:
    with FakeXServer() as server:
        server.on(xw.OP_QUERY_POINTER, lambda req: DROP)
        conn = connect_fake(server)
        with pytest.raises(xw.X11ConnectionLost):
            conn.query_pointer(1)
    with FakeXServer() as server:
        server.on(xw.OP_QUERY_POINTER, lambda req: STALL)
        conn = _connect_near_deadline(server)
        with pytest.raises(xw.X11Timeout):
            conn.query_pointer(1)


def test_close_is_idempotent_and_a_context_closes() -> None:
    with FakeXServer() as server:
        with connect_fake(server) as conn:
            assert not conn.closed
        assert conn.closed
        conn.close()
        with pytest.raises(xw.X11ConnectionLost):
            conn.sync()


# Arguments refused before anything is sent.


def test_bad_arguments_are_refused_before_sending() -> None:
    with FakeXServer(display=_display()) as server, connect_fake(server) as conn:
        with pytest.raises(ValueError):
            conn.intern_atom("")
        with pytest.raises(ValueError):
            conn.intern_atom("\u2603")
        with pytest.raises(ValueError):
            conn.query_extension("x" * 70000)
        with pytest.raises(ValueError):
            conn.send_event(1, bytes(31), event_mask=0)
        with pytest.raises(ValueError):
            conn.xres_client_pids(DEFAULT_XRES_OPCODE, 0)
        with pytest.raises(ValueError):
            conn.get_geometry(-1)
        with pytest.raises(ValueError):
            conn.get_geometry(1 << 32)
        with pytest.raises(ValueError):
            conn.get_keyboard_mapping(7, 1)
        with pytest.raises(ValueError):
            conn.get_keyboard_mapping(250, 10)
        with pytest.raises(ValueError):
            conn.xtest_fake_input(DEFAULT_XTEST_OPCODE, type_=9, detail=0)
        conn.sync()
        assert server.opcodes() == [xw.OP_GET_INPUT_FOCUS]


def test_a_request_longer_than_the_server_takes_is_refused() -> None:
    with (
        FakeXServer(setup=fake_setup_reply(max_request_length=4)) as server,
        connect_fake(server) as conn,
    ):
        with pytest.raises(ValueError):
            conn.intern_atom("A_LONG_ATOM_NAME")
        assert conn.intern_atom("WM_NAME") == xw.ATOM_WM_NAME


# Connecting a socket and opening a display.


def _connect_socket(
    number: int, socket_dir: str, *, deadline: float = 1e9, clock: Clock = lambda: 0.0
) -> socket.socket:
    address = xw.DisplayAddress(number, 0, f":{number}")
    return xw.connect_socket(address, deadline=deadline, clock=clock, socket_dir=socket_dir)


def _open_display(
    env: dict[str, str], *, deadline: float = 1e9, clock: Clock = lambda: 0.0
) -> xw.X11Connection:
    return xw.open_display(env, deadline=deadline, clock=clock, hostname=HOST)


@pytest.fixture
def short_socket_dir(short_sock_dir: Path) -> str:
    # AF_UNIX paths are capped near 104 bytes on macOS; a pytest tmp path is
    # often longer, so the listener lives under the suite's short root.
    return str(short_sock_dir)


@needs_unix_path_sockets
def test_connect_socket_reaches_the_path_listener(short_socket_dir: str) -> None:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(os.path.join(short_socket_dir, "X5"))
    listener.listen(1)
    try:
        sock = _connect_socket(5, short_socket_dir)
        peer, _ = listener.accept()
        sock.sendall(b"ok")
        assert peer.recv(2) == b"ok"
        sock.close()
        peer.close()
    finally:
        listener.close()


@needs_unix_path_sockets
@needs_abstract_sockets
def test_connect_socket_tries_the_abstract_name_first(short_socket_dir: str) -> None:
    path_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    path_listener.bind(os.path.join(short_socket_dir, "X6"))
    path_listener.listen(1)
    abstract_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    abstract_listener.bind("\0" + os.path.join(short_socket_dir, "X6"))
    abstract_listener.listen(1)
    try:
        sock = _connect_socket(6, short_socket_dir)
        assert sock.getpeername() == ("\0" + os.path.join(short_socket_dir, "X6")).encode()
        sock.close()
    finally:
        path_listener.close()
        abstract_listener.close()


@needs_unix_path_sockets
def test_connect_socket_with_nothing_listening_names_only_the_display(
    short_socket_dir: str,
) -> None:
    with pytest.raises(xw.X11ConnectError) as info:
        _connect_socket(8, short_socket_dir)
    assert str(info.value) == "nothing is listening for display :8"


def test_connect_socket_with_a_past_deadline_times_out() -> None:
    with pytest.raises(xw.X11Timeout):
        xw.connect_socket(
            xw.DisplayAddress(0, 0, ":0"), deadline=1.0, clock=lambda: 2.0
        )  # flake-ok: injected clock past the deadline


def test_open_display_refuses_before_any_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_connect(*_a: object, **_k: object) -> socket.socket:
        raise AssertionError("connect_socket must not run")

    monkeypatch.setattr(xw, "connect_socket", no_connect)
    for env, kind in (
        ({}, xw.DISPLAY_MISSING),
        ({"DISPLAY": ""}, xw.DISPLAY_MISSING),
        ({"DISPLAY": "localhost:0"}, xw.DISPLAY_TCP),
    ):
        with pytest.raises(xw.X11DisplayError) as info:
            _open_display(env)
        assert info.value.kind == kind


def test_open_display_sends_the_matching_cookie(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    auth = tmp_path / "xauth"
    auth.write_bytes(mit(address=b"elsewhere", data=bytes(16)) + mit(number=b"4"))
    server = FakeXServer(display=_display(), expect_cookie=COOKIE)
    seen: list[xw.DisplayAddress] = []

    def fake_connect(display: xw.DisplayAddress, **_k: object) -> socket.socket:
        seen.append(display)
        return server.client

    monkeypatch.setattr(xw, "connect_socket", fake_connect)
    env = {"DISPLAY": ":4", "XAUTHORITY": str(auth)}
    with server, _open_display(env) as conn:
        assert conn.query_tree(conn.root).children == (EDITOR, HIDDEN)
    assert seen == [xw.DisplayAddress(4, 0, ":4")]
    assert server.setup_request is not None and server.setup_request.auth_data == COOKIE


# Who listens at the abstract name. Any local user can bind an abstract name the X
# server has not, so its listener must run as this uid or root before the cookie goes.

ABSTRACT_X3 = "\0/fake-x11/X3"
PATH_X3 = "/fake-x11/X3"


class _Dialled:
    """One socket the fake ``socket`` module handed out: where it went, what it sent."""

    def __init__(self, listening: dict[str, socket.socket | None]) -> None:
        self._listening = listening
        self._server_end: socket.socket | None = None
        self.address: str | None = None
        self.sent = bytearray()
        self.closed = False

    def settimeout(self, value: float) -> None:
        if self._server_end is not None:
            self._server_end.settimeout(value)

    def connect(self, address: str) -> None:
        if address not in self._listening:
            raise ConnectionRefusedError(address)
        self.address = address
        self._server_end = self._listening[address]

    def sendall(self, data: bytes) -> None:
        self.sent += data
        if self._server_end is not None:
            self._server_end.sendall(data)

    def recv_into(self, view: memoryview) -> int:
        assert self._server_end is not None, "read from a socket no fake server answers"
        return self._server_end.recv_into(view)

    def close(self) -> None:
        self.closed = True


class _FakeSockets:
    """Stands in for x11_wire's ``socket`` module. A connect succeeds only at a key of
    *listening*; a socket that reached a key with a server end talks to that server."""

    AF_UNIX = 1
    SOCK_STREAM = 1

    def __init__(self, listening: dict[str, socket.socket | None]) -> None:
        self._listening = listening
        self.opened: list[_Dialled] = []
        #: Where each socket ``desktop_peer`` was asked about had connected.
        self.judged: list[str | None] = []

    def socket(self, _family: int, _kind: int) -> _Dialled:
        dialled = _Dialled(self._listening)
        self.opened.append(dialled)
        return dialled

    def at(self, address: str) -> _Dialled:
        (found,) = [s for s in self.opened if s.address == address]
        return found


#: The uid ``_fake_sockets`` gives the process, on every host.
OWN_UID = 1000


def _fake_sockets(
    monkeypatch: pytest.MonkeyPatch,
    listening: dict[str, socket.socket | None],
    abstract_uid: int | None,
    *,
    refusal: str = "",
) -> _FakeSockets:
    """The fake ``socket`` module, the abstract listener's uid, and what
    ``desktop_peer`` says of an abstract listener of this uid (*refusal*)."""
    fake = _FakeSockets(listening)
    monkeypatch.setattr(xw, "socket", fake)
    uids = {ABSTRACT_X3: abstract_uid}
    monkeypatch.setattr(platform_compat, "unix_socket_peer_uid", lambda sock: uids[sock.address])
    # Windows has no uid (``effective_uid`` is None), so the fake host gets one.
    monkeypatch.setattr(platform_compat, "effective_uid", lambda: OWN_UID)

    def sandbox_refusal(sock: _Dialled) -> str:
        fake.judged.append(sock.address)
        return refusal

    monkeypatch.setattr(xw, "_sandbox_refusal", sandbox_refusal)
    return fake


def _dial_x3() -> _Dialled:
    address = xw.DisplayAddress(3, 0, ":3")
    sock = xw.connect_socket(
        address,
        deadline=FALLBACK_TIMEOUT_SECS,
        clock=lambda: 0.0,
        socket_dir="/fake-x11",
        abstract=True,
    )
    assert isinstance(sock, _Dialled)
    return sock


@pytest.mark.parametrize("who", ["another user", "unverifiable"])
def test_an_untrusted_abstract_listener_is_closed_unwritten_and_the_path_is_used(
    monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    uid = OWN_UID + 1 if who == "another user" else None
    fake = _fake_sockets(monkeypatch, {ABSTRACT_X3: None, PATH_X3: None}, uid)
    sock = _dial_x3()
    assert sock.address == PATH_X3
    refused = fake.at(ABSTRACT_X3)
    assert refused.closed and refused.sent == b""
    assert [s.address for s in fake.opened] == [ABSTRACT_X3, PATH_X3]


@pytest.mark.parametrize("who", ["this user", "root"])
def test_an_abstract_listener_of_this_user_or_root_is_used(
    monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    uid = OWN_UID if who == "this user" else 0
    fake = _fake_sockets(monkeypatch, {ABSTRACT_X3: None, PATH_X3: None}, uid)
    sock = _dial_x3()
    assert sock.address == ABSTRACT_X3 and not sock.closed
    assert len(fake.opened) == 1
    # The socket handed back is the one desktop_peer judged.
    assert fake.judged == [ABSTRACT_X3]


def test_an_abstract_listener_the_sandbox_started_is_closed_unwritten_and_the_path_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_sockets(
        monkeypatch,
        {ABSTRACT_X3: None, PATH_X3: None},
        OWN_UID,
        refusal="it was started inside the agent's sandbox",
    )
    sock = _dial_x3()
    assert sock.address == PATH_X3 and not sock.closed
    refused = fake.at(ABSTRACT_X3)
    assert refused.closed and refused.sent == b""
    assert fake.judged == [ABSTRACT_X3]


def test_a_sandboxed_abstract_socket_with_no_path_listener_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    why = "it was started inside the agent's sandbox"
    fake = _fake_sockets(monkeypatch, {ABSTRACT_X3: None}, OWN_UID, refusal=why)
    with pytest.raises(xw.X11RefusedSocket) as info:
        _dial_x3()
    assert info.value.reason == why
    assert str(info.value) == (
        "the abstract socket of display :3 was not used, and nothing is listening at its path"
    )
    refused = fake.at(ABSTRACT_X3)
    assert refused.closed and refused.sent == b""


def test_a_refused_abstract_socket_with_no_path_listener_says_whose_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_sockets(monkeypatch, {ABSTRACT_X3: None}, OWN_UID + 1)
    with pytest.raises(xw.X11ForeignSocket) as info:
        _dial_x3()
    assert str(info.value) == (
        "the abstract socket of display :3 belongs to another user, "
        "and nothing is listening at its path"
    )
    refused = fake.at(ABSTRACT_X3)
    assert refused.closed and refused.sent == b""


@pytest.mark.parametrize("who", ["another user", "the sandbox"])
def test_the_cookie_never_reaches_a_refused_abstract_socket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, who: str
) -> None:
    auth = tmp_path / "xauth"
    auth.write_bytes(mit(number=b"3"))
    server = FakeXServer(display=_display(), expect_cookie=COOKIE)
    fake = _fake_sockets(
        monkeypatch,
        {ABSTRACT_X3: None, PATH_X3: server.client},
        OWN_UID + 1 if who == "another user" else OWN_UID,
        refusal="" if who == "another user" else "it was started inside the agent's sandbox",
    )
    real_connect = xw.connect_socket

    def abstract_first(display: xw.DisplayAddress, **kwargs: Any) -> socket.socket:
        return real_connect(display, socket_dir="/fake-x11", abstract=True, **kwargs)

    monkeypatch.setattr(xw, "connect_socket", abstract_first)
    env = {"DISPLAY": ":3", "XAUTHORITY": str(auth)}
    with server:
        _open_display(env).close()
    assert server.setup_request is not None and server.setup_request.auth_data == COOKIE
    assert COOKIE in fake.at(PATH_X3).sent
    refused = fake.at(ABSTRACT_X3)
    assert refused.closed and refused.sent == b""


@needs_unix_path_sockets
@needs_abstract_sockets
def test_a_real_foreign_abstract_listener_reads_nothing_and_the_path_answers(
    short_socket_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = os.path.join(short_socket_dir, "X7")
    path_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    path_listener.bind(name)
    path_listener.listen(1)
    abstract_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    abstract_listener.bind("\0" + name)
    abstract_listener.listen(1)
    real = platform_compat.unix_socket_peer_uid

    def foreign_abstract(sock: socket.socket) -> int | None:
        uid = real(sock)
        assert uid == os.geteuid()
        return uid + 1 if sock.getpeername() == ("\0" + name).encode() else uid

    monkeypatch.setattr(platform_compat, "unix_socket_peer_uid", foreign_abstract)
    try:
        sock = _connect_socket(7, short_socket_dir)
        assert sock.getpeername() == name
        sock.close()
        abstract_listener.settimeout(FALLBACK_TIMEOUT_SECS)
        refused, _ = abstract_listener.accept()
        refused.settimeout(FALLBACK_TIMEOUT_SECS)
        assert refused.recv(1) == b""
        refused.close()
    finally:
        path_listener.close()
        abstract_listener.close()


@needs_unix_path_sockets
@needs_abstract_sockets
def test_a_real_abstract_listener_the_sandbox_started_reads_nothing_and_the_path_answers(
    short_socket_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session's own connection is the one judged: no second connection."""
    from kiro_crew.computer_use import desktop_peer, unix_listener

    name = os.path.join(short_socket_dir, "X9")
    path_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    path_listener.bind(name)
    path_listener.listen(1)
    abstract_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    abstract_listener.bind("\0" + name)
    abstract_listener.listen(1)
    judged: list[object] = []

    def relation(sock: socket.socket, pid: int) -> platform_compat.UserNamespaceRelation:
        judged.append(sock.getpeername())
        assert pid == os.getpid()
        return platform_compat.UserNamespaceRelation.DESCENDANT

    monkeypatch.setattr(desktop_peer, "_applies", lambda: True)
    monkeypatch.setattr(unix_listener, "namespace_relation", relation)
    try:
        sock = _connect_socket(9, short_socket_dir)
        assert sock.getpeername() == name
        sock.close()
        assert judged == [("\0" + name).encode()]
        abstract_listener.settimeout(FALLBACK_TIMEOUT_SECS)
        refused, _ = abstract_listener.accept()
        refused.settimeout(FALLBACK_TIMEOUT_SECS)
        assert refused.recv(1) == b""
        refused.close()
    finally:
        path_listener.close()
        abstract_listener.close()


# What the module source must not contain.


def test_the_module_has_no_native_code_regex_or_environment_writes() -> None:
    source = Path(xw.__file__).read_text(encoding="utf-8")
    for banned in (
        "ctypes",
        "import re\n",
        "os.environ[",
        "os.putenv",
        "environ.update",
        "\u2014",
        "\u2013",
    ):
        assert banned not in source, banned
