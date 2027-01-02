"""The helper worker (``browser_harness/helper_worker.py``) run in-process.

The worker normally runs under the venv's interpreter; here its functions are called
directly with a fake ``helpers`` module, a fake ``browser_harness`` package and
in-memory stdin/stdout, so each request path is observed by its reply.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import http.server
import io
import json
import socket
import socketserver
import ssl
import sys
import threading
import types
import urllib.request
from typing import Any

import pytest

from kiro_crew.browser_harness import helper_worker


class _RecordingHelpers:
    """A ``helpers`` stand-in that records every ``cdp`` call it is given."""

    def __init__(self, *, resume_fails: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._resume_fails = resume_fails

    def cdp(self, method: str, **params: Any) -> None:
        self.calls.append((method, params))
        if method == "Debugger.resume" and self._resume_fails:
            raise RuntimeError("Debugger is not paused")

    def methods(self) -> list[str]:
        return [method for method, _params in self.calls]


def test_mouse_move_hovers_the_point_it_was_given() -> None:
    helpers = _RecordingHelpers()
    reply = helper_worker._handle(
        helpers, {"id": 1, "helper": "mouse_move", "kwargs": {"x": 10, "y": 20}}
    )
    assert reply == {"id": 1, "ok": True, "result": {"x": 10, "y": 20}}
    assert helpers.calls == [("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 10, "y": 20})]


def test_a_click_moves_the_pointer_there_before_it_presses() -> None:
    # Word on the web places the caret from its own pointer tracking: a press
    # with no move before it left the caret where it was, and the keys after it
    # landed at the start of the document or nowhere.
    helpers = _RecordingHelpers()
    reply = helper_worker._handle(
        helpers, {"id": 1, "helper": "click", "kwargs": {"x": 10, "y": 20}}
    )
    assert reply["ok"] is True
    assert [p["type"] for _m, p in helpers.calls] == [
        "mouseMoved",
        "mousePressed",
        "mouseReleased",
    ]
    assert all((p["x"], p["y"]) == (10, 20) for _m, p in helpers.calls)
    pressed, released = helpers.calls[1][1], helpers.calls[2][1]
    assert (pressed["button"], pressed["buttons"], pressed["clickCount"]) == ("left", 1, 1)
    assert (released["button"], released["buttons"], released["clickCount"]) == ("left", 0, 1)


def test_a_double_click_presses_twice_with_a_rising_click_count() -> None:
    helpers = _RecordingHelpers()
    helper_worker._handle(
        helpers,
        {"id": 1, "helper": "click", "kwargs": {"x": 5, "y": 6, "button": "left", "clicks": 2}},
    )
    seen = [(p["type"], p.get("clickCount")) for _m, p in helpers.calls]
    assert seen == [
        ("mouseMoved", None),
        ("mousePressed", 1),
        ("mouseReleased", 1),
        ("mousePressed", 2),
        ("mouseReleased", 2),
    ]


def test_a_right_click_sets_the_right_button_bit() -> None:
    helpers = _RecordingHelpers()
    helper_worker._handle(
        helpers, {"id": 1, "helper": "click", "kwargs": {"x": 1, "y": 1, "button": "right"}}
    )
    assert helpers.calls[1][1]["buttons"] == 2


def test_drag_presses_moves_in_steps_and_releases_at_the_target() -> None:
    helpers = _RecordingHelpers()
    reply = helper_worker._handle(
        helpers,
        {"id": 2, "helper": "drag", "kwargs": {"x": 0, "y": 0, "to_x": 80, "to_y": 40}},
    )
    assert reply["ok"] is True
    assert reply["result"] == {"from": [0, 0], "to": [80, 40]}
    types_seen = [params["type"] for _m, params in helpers.calls]
    assert types_seen[0] == "mouseMoved"
    assert types_seen[1] == "mousePressed"
    assert types_seen[-1] == "mouseReleased"
    moves = [p for _m, p in helpers.calls[2:-1]]
    assert len(moves) == 8 and all(p["type"] == "mouseMoved" for p in moves)
    assert (moves[-1]["x"], moves[-1]["y"]) == (80, 40)
    assert (helpers.calls[-1][1]["x"], helpers.calls[-1][1]["y"]) == (80, 40)


def test_page_clock_hold_sets_a_breakpoint_on_every_page_callback() -> None:
    helpers = _RecordingHelpers()
    reply = helper_worker._handle(
        helpers, {"id": 3, "helper": "page_clock", "kwargs": {"state": "hold"}}
    )
    assert reply == {"id": 3, "ok": True, "result": {"state": "hold"}}
    assert helpers.methods()[0] == "Debugger.enable"
    names = [p["eventName"] for m, p in helpers.calls[1:]]
    assert names == list(helper_worker._HELD_CALLBACKS)


def test_page_clock_run_removes_breakpoints_and_tolerates_a_page_not_paused() -> None:
    helpers = _RecordingHelpers(resume_fails=True)
    reply = helper_worker._handle(
        helpers, {"id": 4, "helper": "page_clock", "kwargs": {"state": "run"}}
    )
    assert reply == {"id": 4, "ok": True, "result": {"state": "run"}}
    assert "Debugger.resume" in helpers.methods()
    assert "Debugger.disable" not in helpers.methods(), "run keeps the debugger attached"


def test_page_clock_release_also_detaches_the_debugger() -> None:
    helpers = _RecordingHelpers()
    reply = helper_worker._handle(
        helpers, {"id": 5, "helper": "page_clock", "kwargs": {"state": "release"}}
    )
    assert reply["ok"] is True
    assert helpers.methods()[-1] == "Debugger.disable"


def test_page_clock_refuses_an_unknown_state_as_an_error_reply() -> None:
    helpers = _RecordingHelpers()
    reply = helper_worker._handle(
        helpers, {"id": 6, "helper": "page_clock", "kwargs": {"state": "pause"}}
    )
    assert reply["ok"] is False and "page_clock state must be one of" in reply["error"]
    assert helpers.calls == []


def test_a_helper_the_harness_release_lacks_is_reported_by_name() -> None:
    helpers = types.SimpleNamespace(type_text="not callable")
    reply = helper_worker._handle(helpers, {"id": 7, "helper": "page_info"})
    assert reply["ok"] is False
    assert "helper missing in this Harness release: page_info" in reply["error"]
    reply = helper_worker._handle(
        helpers, {"id": 8, "helper": "type_text", "kwargs": {"text": "x"}}
    )
    assert reply["ok"] is False and "type_text" in reply["error"]


def test_goto_waits_ten_seconds_for_the_navigate_reply_and_other_calls_keep_the_default() -> None:
    # A slow page can answer Page.navigate after Harness's 5 s default; that page
    # must not be reported as a failed navigate while it goes on to render.
    helpers = _RecordingHelpers()
    reply = helper_worker._handle(
        helpers, {"id": 1, "helper": "goto", "kwargs": {"url": "https://slow.test/"}}
    )
    assert reply["ok"] is True
    assert helpers.calls == [
        ("Page.navigate", {"url": "https://slow.test/", "_response_timeout": 10.0})
    ]
    assert helper_worker.NAVIGATE_RESPONSE_TIMEOUT_S == 10.0
    helper_worker._handle(helpers, {"id": 2, "helper": "mouse_move", "kwargs": {"x": 1, "y": 2}})
    assert "_response_timeout" not in helpers.calls[-1][1]


def test_kwargs_that_are_not_an_object_are_refused() -> None:
    helpers = types.SimpleNamespace(page_info=lambda: {"url": "about:blank"})
    reply = helper_worker._handle(helpers, {"id": 9, "helper": "page_info", "kwargs": [1, 2]})
    assert reply == {"id": 9, "ok": False, "error": "ValueError: kwargs must be an object"}
    # A missing kwargs is the same as an empty object.
    assert helper_worker._handle(helpers, {"id": 10, "helper": "page_info"})["ok"] is True
    extra = helper_worker._handle(
        helpers, {"id": 13, "helper": "page_info", "kwargs": {"target": "t"}}
    )
    assert extra["ok"] is False and "unexpected arguments ['target']" in extra["error"]


def test_a_long_error_is_capped() -> None:
    def boom() -> None:
        raise RuntimeError("e" * (helper_worker._ERROR_CAP * 2))

    helpers = types.SimpleNamespace(page_info=boom)
    reply = helper_worker._handle(helpers, {"id": 11, "helper": "page_info"})
    assert reply["ok"] is False and len(reply["error"]) == helper_worker._ERROR_CAP


def test_close_tab_closes_the_target_it_names_through_cdp() -> None:
    helpers = _RecordingHelpers()
    reply = helper_worker._handle(
        helpers, {"id": 13, "helper": "close_tab", "kwargs": {"target": "T1"}}
    )
    assert reply == {"id": 13, "ok": True, "result": None}
    assert helpers.calls == [("Target.closeTarget", {"targetId": "T1"})]


def test_a_helper_that_prints_writes_nothing_on_the_reply_pipe(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def new_tab(url: str) -> str:
        print(f"new_tab: T2 {url}")
        return "T2"

    helpers = types.SimpleNamespace(new_tab=new_tab)
    reply = helper_worker._handle(
        helpers, {"id": 14, "helper": "new_tab", "kwargs": {"url": "about:blank"}}
    )
    assert reply == {"id": 14, "ok": True, "result": "T2"}
    out, err = capsys.readouterr()
    assert out == "" and "new_tab: T2 about:blank" in err


def test_a_result_json_cannot_carry_is_sent_as_its_text() -> None:
    marker = object()
    helpers = types.SimpleNamespace(current_tab=lambda: marker)
    reply = helper_worker._handle(helpers, {"id": 12, "helper": "current_tab"})
    assert reply == {"id": 12, "ok": True, "result": str(marker)}
    assert helper_worker._jsonable({"a": [1, 2]}) == {"a": [1, 2]}
    assert helper_worker._jsonable({1, 2}) == str({1, 2})


# ── main(): the request loop over stdin/stdout ──


def _run_main(
    monkeypatch: pytest.MonkeyPatch, stdin_text: str, helpers: Any | None
) -> tuple[int, list[dict[str, Any]]]:
    """Run ``main()`` with *helpers* importable as ``browser_harness.helpers``."""
    if helpers is None:
        # A package with no ``helpers`` attribute: ``from ... import helpers`` fails.
        package = types.ModuleType("browser_harness")
        package.__path__ = []  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "browser_harness", package)
        monkeypatch.delitem(sys.modules, "browser_harness.helpers", raising=False)
    else:
        package = types.ModuleType("browser_harness")
        package.__path__ = []  # type: ignore[attr-defined]
        package.helpers = helpers  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "browser_harness", package)
        monkeypatch.setitem(sys.modules, "browser_harness.helpers", helpers)
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_text))
    monkeypatch.setattr(sys, "stdout", out)
    code = helper_worker.main()
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    return code, replies


def test_main_answers_each_line_in_order_and_exits_cleanly_at_eof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    helpers = types.ModuleType("browser_harness.helpers")
    helpers.cdp = lambda method, url, _response_timeout: {"url": url}  # type: ignore[attr-defined]
    lines = "\n".join(
        [
            json.dumps({"id": 1, "ping": True}),
            "",
            "   ",
            "{not json",
            json.dumps([1, 2, 3]),
            json.dumps({"id": 2, "helper": "goto", "kwargs": {"url": "https://a.test"}}),
            json.dumps({"id": 3, "helper": "upload_file", "kwargs": {"path": "x"}}),
        ]
    )
    code, replies = _run_main(monkeypatch, lines + "\n", helpers)
    assert code == 0
    assert replies[0] == {"id": 1, "ok": True, "result": {"pong": True}}
    assert replies[1] == {"id": None, "ok": False, "error": "invalid JSON"}
    # A JSON value that is not an object is handled as an empty request.
    assert replies[2]["id"] is None and replies[2]["ok"] is False
    assert "helper not allowed" in replies[2]["error"]
    assert replies[3] == {"id": 2, "ok": True, "result": {"url": "https://a.test"}}
    assert replies[4]["id"] == 3 and "not allowed: upload_file" in replies[4]["error"]
    assert len(replies) == 5, "blank lines get no reply"


def test_main_reports_a_missing_harness_on_the_pipe_and_exits_1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, replies = _run_main(monkeypatch, json.dumps({"id": 1, "ping": True}) + "\n", None)
    assert code == 1
    assert len(replies) == 1
    assert replies[0]["id"] is None and replies[0]["ok"] is False
    assert replies[0]["error"].startswith("import failed:")


# --- screenshot_clip ---------------------------------------------------------------


class _ClipHelpers:
    """Answers the three CDP calls ``screenshot_clip`` makes."""

    def __init__(self, *, ratio: Any = 2, page_x: float = 0, page_y: float = 100, data: Any = None):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._ratio, self._x, self._y = ratio, page_x, page_y
        self._data = base64.b64encode(b"\x89PNG-clip").decode() if data is None else data

    def cdp(self, method: str, **params: Any) -> dict[str, Any]:
        self.calls.append((method, params))
        if method == "Page.getLayoutMetrics":
            return {"cssVisualViewport": {"pageX": self._x, "pageY": self._y}}
        if method == "Runtime.evaluate":
            return {"result": {"value": self._ratio}}
        return {"data": self._data}

    def clip(self) -> dict[str, Any]:
        (params,) = [p for m, p in self.calls if m == "Page.captureScreenshot"]
        return params["clip"]


def _clip_request(tmp_path: Any, **kwargs: Any) -> dict[str, Any]:
    base = {
        "path": str(tmp_path / "c.png"),
        "x": 10,
        "y": 20,
        "width": 200,
        "height": 80,
        "max_dim": 4096,
        "magnify": 1.0,
    }
    return {"id": 9, "helper": "screenshot_clip", "kwargs": {**base, **kwargs}}


def test_screenshot_clip_writes_the_decoded_image_and_shifts_the_box_by_the_scroll(
    tmp_path: Any,
) -> None:
    helpers = _ClipHelpers()
    reply = helper_worker._handle(helpers, _clip_request(tmp_path))
    assert reply["ok"] is True
    assert (tmp_path / "c.png").read_bytes() == b"\x89PNG-clip"
    clip = helpers.clip()
    assert (clip["x"], clip["y"], clip["width"], clip["height"]) == (10, 120, 200, 80)
    assert clip["scale"] == 1.0


def test_screenshot_clip_fits_the_longest_device_pixel_side_to_max_dim(tmp_path: Any) -> None:
    helpers = _ClipHelpers(ratio=2)
    helper_worker._handle(helpers, _clip_request(tmp_path, max_dim=200))
    assert helpers.clip()["scale"] == pytest.approx(200 / (200 * 2))


def test_screenshot_clip_magnifies_a_small_box_but_not_past_the_limit(tmp_path: Any) -> None:
    helpers = _ClipHelpers(ratio=1)
    helper_worker._handle(
        helpers, _clip_request(tmp_path, width=40, height=10, max_dim=1568, magnify=4.0)
    )
    assert helpers.clip()["scale"] == 4.0
    helpers = _ClipHelpers(ratio=1)
    helper_worker._handle(
        helpers, _clip_request(tmp_path, width=400, height=10, max_dim=1000, magnify=4.0)
    )
    assert helpers.clip()["scale"] == pytest.approx(2.5)


def test_screenshot_clip_reads_an_unknown_pixel_ratio_as_one(tmp_path: Any) -> None:
    helpers = _ClipHelpers(ratio=None)
    helper_worker._handle(helpers, _clip_request(tmp_path, max_dim=100))
    assert helpers.clip()["scale"] == pytest.approx(100 / 200)


def test_screenshot_clip_with_no_image_is_an_error_reply_and_writes_nothing(
    tmp_path: Any,
) -> None:
    reply = helper_worker._handle(_ClipHelpers(data=""), _clip_request(tmp_path))
    assert reply["ok"] is False and "no image" in reply["error"]
    assert not (tmp_path / "c.png").exists()


class _DialogHelpers:
    """A ``helpers`` stand-in whose page has at most one JavaScript dialog open."""

    def __init__(self, dialog: dict[str, Any] | None) -> None:
        self.dialog = dialog
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def page_info(self) -> dict[str, Any]:
        if self.dialog:
            return {"dialog": self.dialog}
        return {"url": "https://example.com/", "title": "t", "w": 800, "h": 600}

    def cdp(self, method: str, **params: Any) -> dict[str, Any]:
        self.calls.append((method, params))
        return {}


def _dialog_request(**kwargs: Any) -> dict[str, Any]:
    return {"id": 9, "helper": "dialog", "kwargs": kwargs}


_PROMPT = {"type": "prompt", "message": "Name?", "defaultPrompt": "", "url": "https://x/"}


def test_dialog_with_none_open_answers_none_and_sends_nothing() -> None:
    helpers = _DialogHelpers(None)
    reply = helper_worker._handle(helpers, _dialog_request(action="accept"))
    assert reply == {"id": 9, "ok": True, "result": {"dialog": None}}
    assert helpers.calls == []


def test_dialog_without_an_action_reads_the_open_dialog_and_leaves_it() -> None:
    helpers = _DialogHelpers(_PROMPT)
    reply = helper_worker._handle(helpers, _dialog_request())
    assert reply["ok"] is True and reply["result"] == {"dialog": _PROMPT}
    assert helpers.calls == []


def test_dialog_accept_hands_a_prompt_its_text() -> None:
    helpers = _DialogHelpers(_PROMPT)
    reply = helper_worker._handle(helpers, _dialog_request(action="accept", text="Ada"))
    assert reply["result"] == {"dialog": _PROMPT, "answered": "accept"}
    assert helpers.calls == [("Page.handleJavaScriptDialog", {"accept": True, "promptText": "Ada"})]


def test_dialog_accept_without_text_sends_no_prompt_text() -> None:
    helpers = _DialogHelpers(_PROMPT)
    helper_worker._handle(helpers, _dialog_request(action="accept"))
    assert helpers.calls == [("Page.handleJavaScriptDialog", {"accept": True})]


def test_dialog_dismiss_never_sends_text() -> None:
    helpers = _DialogHelpers(_PROMPT)
    reply = helper_worker._handle(helpers, _dialog_request(action="dismiss", text="Ada"))
    assert reply["result"]["answered"] == "dismiss"
    assert helpers.calls == [("Page.handleJavaScriptDialog", {"accept": False})]


def test_dialog_refuses_an_action_it_does_not_know() -> None:
    helpers = _DialogHelpers(_PROMPT)
    reply = helper_worker._handle(helpers, _dialog_request(action="explode"))
    assert reply["ok"] is False and "action" in reply["error"]
    assert helpers.calls == []


# --- http_get ----------------------------------------------------------------


class _Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - the stdlib's handler name
        if self.path == "/hop":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/private")
            self.end_headers()
        elif self.path == "/big":
            body = gzip.compress(b"x" * (helper_worker.HTTP_BODY_CAP_BYTES + 10))
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/host":
            self.send_response(200)
            self.end_headers()
            self.wfile.write("|".join(self.headers.get_all("Host") or []).encode())
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<title>Example</title>")

    def log_message(self, *_args: Any) -> None:
        pass


class _LoopbackServer(http.server.ThreadingHTTPServer):
    # The plain bind resolves the host name, which can stall on macOS.
    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


@pytest.fixture
def site() -> Any:
    server = _LoopbackServer(("127.0.0.1", 0), _Site)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _http_get(url: str) -> dict[str, Any]:
    request = {"id": 1, "helper": "http_get", "kwargs": {"url": url, "timeout": 5.0}}
    return helper_worker._handle(object(), request)


def test_http_get_answers_a_redirect_instead_of_following_it(site: str) -> None:
    reply = _http_get(f"{site}/hop")
    assert reply == {
        "id": 1,
        "ok": True,
        "result": {"status": 302, "location": "http://127.0.0.1:1/private"},
    }


def test_http_get_returns_the_page_text(site: str) -> None:
    assert _http_get(f"{site}/")["result"] == "<title>Example</title>"


def test_http_get_reads_at_most_its_cap_of_a_gzip_body(site: str) -> None:
    result = _http_get(f"{site}/big")["result"]
    assert result == "x" * helper_worker.HTTP_BODY_CAP_BYTES


def _pinned_get(url: str, addresses: list[str]) -> dict[str, Any]:
    kwargs = {"url": url, "timeout": 5.0, "addresses": addresses}
    return helper_worker._handle(object(), {"id": 1, "helper": "http_get", "kwargs": kwargs})


def test_http_get_dials_only_the_addresses_the_gateway_approved(site: str) -> None:
    """The name is never looked up here: ``.invalid`` cannot resolve, the pin reaches the site."""
    port = site.rsplit(":", 1)[1]
    reply = _pinned_get(f"http://pinned.invalid:{port}/", ["::1", "127.0.0.1"])
    assert reply["ok"] is True and reply["result"] == "<title>Example</title>"


def test_http_get_with_no_approved_address_dials_no_inward_answer_of_its_own(site: str) -> None:
    port = site.rsplit(":", 1)[1]
    reply = _pinned_get(f"http://127.0.0.1:{port}/", [])
    assert reply == {"id": 1, "ok": True, "result": {"inward": True}}


class _Net:
    """*name* answers *answer* (the lookups are counted), and every dial at
    the site's port is recorded, then lands on the test site, so no real address is
    ever reached; any other dial in the process passes through untouched. No proxy
    is read, from the environment or the system, so the dials are the worker's own."""

    def __init__(
        self, monkeypatch: Any, site: str, answer: str, name: str = "probe.example"
    ) -> None:
        self.asked: list[str] = []
        self.dialed: list[tuple[str, int]] = []
        real_lookup, real_dial = socket.getaddrinfo, socket.create_connection
        port = int(site.rsplit(":", 1)[1])

        def lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
            if host != name:
                return real_lookup(host, *args, **kwargs)
            self.asked.append(host)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (answer, 0))]

        def dial(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
            if int(address[1]) != port:
                return real_dial(address, *args, **kwargs)
            self.dialed.append((address[0], int(address[1])))
            return real_dial(("127.0.0.1", port), *args, **kwargs)

        monkeypatch.setattr(urllib.request, "getproxies", dict)
        monkeypatch.setattr(socket, "getaddrinfo", lookup)
        monkeypatch.setattr(socket, "create_connection", dial)


def _op_http_get(monkeypatch: Any, url: str) -> dict[str, Any]:
    """The gateway's ``http_get`` op, its host lookup failing, with this worker in-process."""
    from kiro_crew.browser_harness import host_vet, ops, raw_ops, url_gate

    async def unresolved(_host: str) -> list[str]:
        raise OSError("SERVFAIL")

    async def helper(name: str, **kwargs: Any) -> Any:
        reply = helper_worker._handle(object(), {"id": 1, "helper": name, "kwargs": kwargs})
        assert reply["ok"], reply
        return reply["result"]

    monkeypatch.setattr(host_vet, "resolve", unresolved)
    monkeypatch.setattr(host_vet, "_cache", {})
    monkeypatch.setattr(raw_ops, "_audit", lambda *_a: None)
    ctx = ops.OpContext(
        helper=helper,
        url_allowed=lambda u: url_gate.url_allowed(u, frozenset(), 5476),
        check_host=host_vet.check_url,
    )
    result: dict[str, Any] = asyncio.run(raw_ops.http_get(ctx, {"url": url}))
    return result


@pytest.mark.parametrize("answer", ["127.0.0.1", "169.254.169.254"])
def test_http_get_refuses_an_inward_answer_the_worker_gets_after_the_gateway_lookup_failed(
    site: str, monkeypatch: Any, answer: str
) -> None:
    net = _Net(monkeypatch, site, answer)
    out = _op_http_get(monkeypatch, f"http://probe.example:{site.rsplit(':', 1)[1]}/")
    assert out.get("code") == "url_blocked" and net.dialed == [], out
    assert net.asked == ["probe.example"]


def test_http_get_dials_only_the_answer_the_worker_checked_after_the_gateway_lookup_failed(
    site: str, monkeypatch: Any
) -> None:
    """A fake-ip proxy's benchmark answer is admitted, as the gateway admits it."""
    net = _Net(monkeypatch, site, "198.18.0.7")
    port = int(site.rsplit(":", 1)[1])
    out = _op_http_get(monkeypatch, f"http://probe.example:{port}/")
    assert out == {"ok": True, "result": "<title>Example</title>"}
    assert net.dialed == [("198.18.0.7", port)] and net.asked == ["probe.example"]


@pytest.mark.parametrize(
    ("host", "judged"),
    [("93.184.215.14.", "93.184.215.14"), ("1572395022.", "93.184.216.14")],
)
def test_http_get_dials_only_the_address_the_gate_judged_a_literal_host_as(
    site: str, monkeypatch: Any, host: str, judged: str
) -> None:
    """The OS resolver reads these spellings as names; here the name answers loopback."""
    net = _Net(monkeypatch, site, "127.0.0.1", name=host)
    port = int(site.rsplit(":", 1)[1])
    out = _op_http_get(monkeypatch, f"http://{host}:{port}/")
    assert out == {"ok": True, "result": "<title>Example</title>"}
    assert net.dialed == [(judged, port)] and net.asked == []


@pytest.mark.parametrize("host", ["93.184.215.14..", "1572395022.."])
def test_http_get_looks_up_a_literal_with_two_trailing_dots_as_a_name(
    site: str, monkeypatch: Any, host: str
) -> None:
    """A browser reads these as names, so no address is pinned; here the name answers loopback."""
    net = _Net(monkeypatch, site, "127.0.0.1", name=host)
    out = _op_http_get(monkeypatch, f"http://{host}:{site.rsplit(':', 1)[1]}/")
    assert out.get("code") == "url_blocked" and net.dialed == [], out
    assert net.asked == [host]


@pytest.mark.parametrize(
    "host", ["1_572_395_022", "0b1011101101110001101011100001110", "+1572395022"]
)
def test_http_get_judges_a_host_a_browser_reads_as_a_name_by_its_answers(
    site: str, monkeypatch: Any, host: str
) -> None:
    """Python's ``int(part, 0)`` folds these to public addresses; a browser and the OS
    resolver look them up as names, so they are judged as names: here one answers loopback."""
    net = _Net(monkeypatch, site, "127.0.0.1", name=host)
    out = _op_http_get(monkeypatch, f"http://{host}:{site.rsplit(':', 1)[1]}/")
    assert out.get("code") == "url_blocked" and net.dialed == [], out
    assert net.asked == [host]


def test_http_get_through_a_proxy_is_not_pinned(site: str, monkeypatch: Any) -> None:
    """A proxy reaches the host, so the pin does not redirect the proxy's own socket."""
    for name in ("no_proxy", "NO_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("http_proxy", site)
    monkeypatch.setenv("HTTP_PROXY", site)
    reply = _pinned_get("http://pinned.invalid/", [])
    assert reply["ok"] is True and reply["result"] == "<title>Example</title>"


_PINNED = "93.184.215.14"


def _dials_to_site(monkeypatch: Any, site: str) -> list[tuple[str, int]]:
    """Each dial to :data:`_PINNED`, at any port, is recorded and lands on the test site;
    any other dial passes through. No proxy is read, from the environment or the system,
    so the pin is what dials."""
    monkeypatch.setattr(urllib.request, "getproxies", dict)
    dialed: list[tuple[str, int]] = []
    real_dial = socket.create_connection
    port = int(site.rsplit(":", 1)[1])

    def dial(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
        if address[0] != _PINNED:
            return real_dial(address, *args, **kwargs)
        dialed.append((address[0], int(address[1])))
        return real_dial(("127.0.0.1", port), *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", dial)
    return dialed


@pytest.mark.parametrize(
    ("authority", "host", "port"),
    [
        ("u:p@93.184.215.14", "93.184.215.14", 80),
        ("u:p@93.184.215.14:8080", "93.184.215.14:8080", 8080),
        ("u:p@probe.example", "probe.example", 80),
        ("u:p@probe.example:8080", "probe.example:8080", 8080),
    ],
)
def test_http_get_sends_only_the_host_and_port_of_a_url_with_userinfo_in_host(
    site: str, monkeypatch: Any, authority: str, host: str, port: int
) -> None:
    """The site answers every ``Host`` it got, so a duplicate fails too."""
    dialed = _dials_to_site(monkeypatch, site)
    reply = _pinned_get(f"http://{authority}/host", [_PINNED])
    assert reply == {"id": 1, "ok": True, "result": host}
    assert dialed == [(_PINNED, port)]


@pytest.mark.parametrize(
    ("authority", "server_name"),
    [
        ("u:p@93.184.215.14", "93.184.215.14"),
        ("u:p@93.184.215.14:8443", "93.184.215.14"),
        ("u:p@probe.example", "probe.example"),
        ("u:p@probe.example:8443", "probe.example"),
    ],
)
def test_http_get_names_only_the_host_of_a_url_with_userinfo_in_the_tls_handshake(
    site: str, monkeypatch: Any, authority: str, server_name: str
) -> None:
    """The handshake is refused before it runs, so only its server name is seen."""
    _dials_to_site(monkeypatch, site)
    names: list[str | None] = []

    def wrap(
        _ctx: Any, sock: socket.socket, *_args: Any, server_hostname: str | None = None, **_kw: Any
    ) -> Any:
        names.append(server_hostname)
        sock.close()
        raise ssl.SSLError("no handshake in this test")

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap)
    reply = _pinned_get(f"https://{authority}/", [_PINNED])
    assert names == [server_name] and reply["ok"] is False, reply


def test_http_get_keeps_the_host_header_the_caller_set_on_a_url_with_userinfo(
    site: str, monkeypatch: Any
) -> None:
    """A caller's own ``Host`` is the one sent, and only once."""
    _dials_to_site(monkeypatch, site)
    kwargs = {
        "url": f"http://u:p@{_PINNED}/host",
        "timeout": 5.0,
        "addresses": [_PINNED],
        "headers": {"Host": "own.example"},
    }
    reply = helper_worker._handle(object(), {"id": 1, "helper": "http_get", "kwargs": kwargs})
    assert reply == {"id": 1, "ok": True, "result": "own.example"}
