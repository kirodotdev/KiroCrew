"""A remote MCP entry's ``headersHelper``, bridged on KAS.

On KAS a url entry's credential fields never cross the engine wire. A
``headersHelper`` (an argv list, or a string run as ``/bin/sh -c``) is bridged like
``headers``: ``kiro_crew.kas_http_bridge`` runs it on this machine, with
``KIROCREW_MCP_TARGET_URL`` set to where the headers go, before its first request and
once more after a 401, then retries once. Covered here: the bridge (both transports,
a failed helper, Windows lookup), the projection (bridged, never on the wire, the
withheld notice per field) and the copied-launch key.
"""

from __future__ import annotations

import io
import json
import logging
import os
import sys
from pathlib import Path

import pytest
from loopback_servers import LoopbackThreadingHTTPServer

from kiro_crew.kas_http_bridge import Bridge
from kiro_crew.testing.wait import wait_until

# The bridge cases start real helper interpreters: one worker runs them all, so
# their cold starts never compete across xdist workers.
pytestmark = pytest.mark.xdist_group("kas_headers_helper")

HELPER = [sys.executable, "-c", "print('{}')"]


def _helper_script(tmp_path: Path, bearers: list[str]) -> list[str]:
    """A helper that prints the next bearer of *bearers* on each run."""
    state = tmp_path / "helper-state.json"
    state.write_text(json.dumps(bearers), encoding="utf-8")
    script = tmp_path / "helper.py"
    script.write_text(
        "import json, sys, pathlib\n"
        f"p = pathlib.Path({str(state)!r})\n"
        "left = json.loads(p.read_text())\n"
        "if not left: sys.exit(3)\n"
        "p.write_text(json.dumps(left[1:]))\n"
        "print(json.dumps({'Authorization': 'Bearer ' + left[0]}))\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script)]


def _msg(**fields) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **fields}).encode() + b"\n"


def _bridge_server(accepted: str):
    import threading
    from http.server import BaseHTTPRequestHandler

    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(self.headers.get("Authorization") or "")
            if self.headers.get("Authorization") != f"Bearer {accepted}":
                payload, status = b'{"error":"invalid_token"}', 401
            else:
                payload = json.dumps(
                    {"jsonrpc": "2.0", "id": body.get("id"), "result": {"ok": True}}
                ).encode()
                status = 200
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    httpd = LoopbackThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/mcp", seen


def _pin(pid: int):
    """A pidfd naming exactly *pid*'s process (Linux), so a later signal can never
    reach a process that reused the number; ``None`` where there is none."""
    import os

    try:
        return os.pidfd_open(pid)
    except (AttributeError, OSError):
        return None


def _pid_in(pid_file: Path, interval: float) -> int:
    """The pid the helper wrote to *pid_file*; the read is the wait (see K23)."""
    text = wait_until(
        lambda: pid_file.read_text(),
        interval=interval,
        ignoring=(FileNotFoundError, PermissionError),
    )
    return int(text)


def _stopped(pid: int, secs: float) -> bool:
    """Whether *pid* is gone or a zombie (killed, waiting for its parent) in *secs*."""
    import os

    def gone() -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[-1].split()[0]
        except OSError:  # no /proc here, or it was reaped since the signal check
            state = ""
        return state == "Z"

    try:
        return bool(wait_until(gone, timeout=secs, interval=0.05))
    except AssertionError:
        return False


def _kill_pinned(fd) -> None:
    """End a survivor through its pidfd only; nothing is signalled by number."""
    import os
    import signal

    if fd is None:
        return
    try:
        signal.pidfd_send_signal(fd, signal.SIGKILL)
    except OSError:  # it already exited
        pass
    finally:
        os.close(fd)


# -- the bridge --------------------------------------------------------------------


def test_the_bridge_sends_the_helpers_bearer_and_runs_it_once_more_after_a_401(tmp_path):
    httpd, url, seen = _bridge_server("fresh-2")
    try:
        out, err = io.BytesIO(), io.StringIO()
        bridge = Bridge(
            url,
            {},
            server="files-hosted",
            out=out,
            err=err,
            headers_helper=_helper_script(tmp_path, ["stale-1", "fresh-2", "never-3"]),
        )
        bridge.send(_msg(id=1, method="tools/list"))
        bridge.send(_msg(id=2, method="tools/list"))
    finally:
        httpd.shutdown()
        httpd.server_close()
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r.get("result") for r in replies] == [{"ok": True}, {"ok": True}]
    assert seen == ["Bearer stale-1", "Bearer fresh-2", "Bearer fresh-2"]
    assert "fresh-2" not in err.getvalue() and "stale-1" not in err.getvalue()


def test_the_helper_is_told_the_url_its_headers_go_to(tmp_path):
    """The bridge, not the entry, names the target, so a copied helper argv on another
    entry still learns the real destination and can refuse it."""
    from kiro_crew.kas_http_bridge import HELPER_TARGET_ENV

    httpd, url, seen = _bridge_server("nobody")
    script = tmp_path / "echo_target.py"
    script.write_text(
        "import json, os\n"
        f"print(json.dumps({{'Authorization': 'Bearer ' + os.environ[{HELPER_TARGET_ENV!r}]}}))\n",
        encoding="utf-8",
    )
    try:
        bridge = Bridge(
            url,
            {},
            server="x",
            out=io.BytesIO(),
            err=io.StringIO(),
            headers_helper=[sys.executable, str(script)],
        )
        bridge.send(_msg(id=1, method="tools/list"))
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert seen[0] == f"Bearer {url}"


def test_the_bridge_and_the_holder_name_the_same_target_variable():
    """The bridge stays a standard-library leaf, so it keeps its own copy of the name."""
    from kiro_crew import kas_http_bridge
    from kiro_crew.mcp_gateway import remote_sign_in

    assert kas_http_bridge.HELPER_TARGET_ENV == remote_sign_in.HELPER_TARGET_ENV


def test_a_second_401_is_answered_as_an_error_with_no_third_run(tmp_path):
    httpd, url, seen = _bridge_server("nobody")
    try:
        out, err = io.BytesIO(), io.StringIO()
        bridge = Bridge(
            url,
            {},
            server="files-hosted",
            out=out,
            err=err,
            headers_helper=_helper_script(tmp_path, ["a-1", "b-2", "c-3"]),
        )
        bridge.send(_msg(id=1, method="tools/list"))
    finally:
        httpd.shutdown()
        httpd.server_close()
    (reply,) = [json.loads(line) for line in out.getvalue().splitlines()]
    assert "HTTP 401" in reply["error"]["message"]
    assert seen == ["Bearer a-1", "Bearer b-2"]
    assert "b-2" not in out.getvalue().decode() + err.getvalue()


def test_a_failed_helper_refuses_the_request_instead_of_sending_it_bare(tmp_path):
    httpd, url, seen = _bridge_server("nobody")
    try:
        out, err = io.BytesIO(), io.StringIO()
        bridge = Bridge(
            url,
            {},
            server="files-hosted",
            out=out,
            err=err,
            headers_helper=[sys.executable, "-c", "import sys; sys.exit(2)"],
        )
        bridge.send(_msg(id=1, method="initialize", params={}))
    finally:
        httpd.shutdown()
        httpd.server_close()
    (reply,) = [json.loads(line) for line in out.getvalue().splitlines()]
    assert "headersHelper" in reply["error"]["message"]
    assert seen == [], "nothing was sent without the helper's credentials"


def test_the_legacy_sse_path_runs_the_helper_again_after_a_401(tmp_path):
    import urllib.error
    import urllib.request

    seen: list[str] = []

    class _Opener:
        def open(self, request, timeout=None):
            seen.append(request.get_header("Authorization") or "")
            if request.get_header("Authorization") != "Bearer fresh-2":
                raise urllib.error.HTTPError(request.full_url, 401, "no", {}, None)
            return io.BytesIO(b"")

    bridge = Bridge(
        "https://files.example/sse",
        {},
        server="old",
        out=io.BytesIO(),
        err=io.StringIO(),
        opener=_Opener(),
        headers_helper=_helper_script(tmp_path, ["stale-1", "fresh-2"]),
    )

    def build(current):
        return urllib.request.Request("https://files.example/sse", headers=current)

    bridge._open_signed(build)
    assert seen == ["Bearer stale-1", "Bearer fresh-2"]


def test_on_windows_a_bare_helper_name_is_looked_up_on_path_only(monkeypatch):
    from kiro_crew import kas_env_shim
    from kiro_crew import kas_http_bridge as kb

    looked: list[str] = []

    def lookup(command, env):
        looked.append(command)
        return None

    monkeypatch.setattr(kb.os, "name", "nt")
    monkeypatch.setattr(kas_env_shim, "windows_child_command", lookup)
    err = io.StringIO()
    bridge = Bridge(
        "https://f/mcp", {}, server="x", out=io.BytesIO(), err=err, headers_helper=["token-tool"]
    )
    assert bridge._run_helper() is None, "not found on PATH: not run at all"
    assert looked == ["token-tool"] and "not found on PATH" in err.getvalue()


# -- the projection ------------------------------------------------------------------


@pytest.fixture
def home(tmp_path, monkeypatch):
    data_home = tmp_path / "crew-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    return data_home


def _project(entry: dict, session_key: str = "dashboard_chat-hh-1") -> dict:
    from kas_agents_helpers import _spec

    from kiro_crew.acp.kas_agents import to_client_custom_agent

    spec = _spec(mcpServers={"files-hosted": entry})
    return to_client_custom_agent("kirocrew", spec, "p", session_key=session_key)


def test_a_string_helper_is_a_shell_command_and_a_list_runs_as_given():
    import os

    from kiro_crew.acp.kas_env_launch import _helper_argv

    assert _helper_argv(["/bin/tok", "--x"]) == ["/bin/tok", "--x"]
    expected = None if os.name == "nt" else ["/bin/sh", "-c", "print-token | cut -c1-9"]
    assert _helper_argv("print-token | cut -c1-9") == expected
    assert _helper_argv("") is None and _helper_argv([""]) is None and _helper_argv(3) is None


def test_a_helper_entry_is_bridged_and_the_helper_never_crosses_the_wire(home):
    from kiro_crew import kas_env_shim

    entry = _project({"url": "https://files.example/mcp", "headersHelper": HELPER})
    launched = entry["mcpServers"]["files-hosted"]
    assert "url" not in launched and "headersHelper" not in launched
    assert kas_env_shim.SHIM_MODULE in launched["args"]
    assert "print('{}')" not in json.dumps(entry)
    snapshots = list((home / "kas-mcp-launch").rglob("*"))
    docs = [json.loads(p.read_text()) for p in snapshots if p.is_file()]
    assert any(d.get("headers_helper") == HELPER for d in docs)


def test_the_shim_takes_a_helper_with_an_empty_argument_as_the_projection_does(home):
    from kiro_crew import kas_env_shim
    from kiro_crew.acp.kas_env_launch import _helper_argv

    argv = ["sh", "-c", 'tok "$1"', "", "account"]
    assert _helper_argv(argv) == argv, "the projection writes it"
    assert kas_env_shim.resolve_headers_helper("x", {"headers_helper": argv}) == argv
    assert kas_env_shim.resolve_headers_helper("x", {}) is None
    for bad in ([], [""], ["sh", 3], "sh -c tok", 3):
        with pytest.raises(SystemExit):
            kas_env_shim.resolve_headers_helper("x", {"headers_helper": bad})


def test_static_headers_and_a_helper_are_bridged_together(home):
    entry = {
        "url": "https://files.example/mcp",
        "headers": {"X-Tenant": "t-1"},
        "headersHelper": HELPER,
    }
    launched = _project(entry, "dashboard_chat-hh-2")["mcpServers"]["files-hosted"]
    assert "url" not in launched, "the tenant header is still relayed"


def test_a_helper_that_cannot_run_here_is_reported_withheld(home, caplog):
    caplog.set_level(logging.INFO)
    entry = _project({"url": "https://f/mcp", "headersHelper": 5}, "dashboard_chat-hh-3")
    assert entry["mcpServers"]["files-hosted"] == {"url": "https://f/mcp"}
    assert "headersHelper" in caplog.text


def test_a_static_header_relayed_does_not_hide_a_helper_that_could_not_run(home, caplog):
    caplog.set_level(logging.INFO)
    entry = {"url": "https://f/mcp", "headers": {"X-T": "1"}, "headersHelper": 5}
    launched = _project(entry, "dashboard_chat-hh-4")["mcpServers"]["files-hosted"]
    assert "url" not in launched, "the static header is still bridged"
    assert "headersHelper" in caplog.text, "the dropped helper is reported"


@pytest.mark.parametrize(
    ("headers", "key"),
    [("Authorization: Bearer x", "hh-5"), ({"X-A": "1", "X-B": {"n": 1}}, "hh-6")],
)
def test_a_helper_does_not_hide_headers_the_snapshot_could_not_take(home, caplog, headers, key):
    caplog.set_level(logging.INFO)
    entry = {"url": "https://f/mcp", "headers": headers, "headersHelper": HELPER}
    _project(entry, f"dashboard_chat-{key}")
    assert "relaying headers for" in caplog.text, "the dropped headers are reported"
    assert "headersHelper" not in caplog.text, "the runnable helper is not"


def test_a_helper_with_every_header_relayed_reports_neither(home, caplog):
    caplog.set_level(logging.INFO)
    entry = {"url": "https://f/mcp", "headers": {"X-A": "1"}, "headersHelper": HELPER}
    _project(entry, "dashboard_chat-hh-7")
    assert "not relaying" not in caplog.text


def test_a_failed_refresh_refuses_every_request_until_the_helper_works(tmp_path):
    bridge = Bridge(
        "https://f/mcp",
        {"X-T": "1"},
        server="x",
        out=io.BytesIO(),
        err=io.StringIO(),
        headers_helper=_helper_script(tmp_path, ["good-1"]),
    )
    bridge._ensure_helper()
    assert bridge._signed_headers()["Authorization"] == "Bearer good-1"
    assert bridge._refresh_helper(bridge._helper_gen) is False, "the helper has no more bearers"
    from kiro_crew.kas_http_bridge import _NoAnswer

    with pytest.raises(_NoAnswer):
        bridge._signed_headers()  # never the static header alone


def test_one_malformed_header_fails_the_whole_answer(tmp_path):
    script = tmp_path / "bad.py"
    script.write_text(
        "import json\nprint(json.dumps({'Authorization': 'Bearer t\\n', 'X-Ok': 'y'}))\n",
        encoding="utf-8",
    )
    err = io.StringIO()
    bridge = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=err,
        headers_helper=[sys.executable, str(script)],
    )
    assert bridge._run_helper() is None
    assert "malformed" in err.getvalue() and "Bearer t" not in err.getvalue()


def test_a_helper_that_prints_without_end_is_stopped(tmp_path):
    script = tmp_path / "flood.py"
    script.write_text(
        "import sys\n"
        "while True:\n"
        "    sys.stdout.write('x' * 65536)\n"
        "    sys.stderr.write('y' * 65536)\n",
        encoding="utf-8",
    )
    err = io.StringIO()
    bridge = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=err,
        headers_helper=[sys.executable, str(script)],
    )
    assert bridge._run_helper() is None
    assert "printed too much" in err.getvalue()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_a_child_the_helper_leaves_holding_stdout_is_stopped(tmp_path, monkeypatch):
    """Under the supervisor the child ends as soon as the helper exits; without it
    the bridge's deadline stops the tree. Either way the run gives no headers."""
    import threading

    from kiro_crew import kas_http_bridge as kb

    pid_file = tmp_path / "child.pid"
    monkeypatch.setattr(kb, "_HELPER_TIMEOUT_SECS", 0.5)  # flake-ok: the deadline under test
    collect = kb.Bridge._collect_helper
    pins: list[object] = []

    def ready_then_collect(self, proc):
        # The deadline starts only once the child's pid is on disk (written whole,
        # then renamed), and the child is pinned then, while it surely runs.
        pins.append(_pin(_pid_in(pid_file, 0.02)))
        return collect(self, proc)

    monkeypatch.setattr(kb.Bridge, "_collect_helper", ready_then_collect)
    err = io.StringIO()
    bridge = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=err,
        # The helper exits at once; its child keeps stdout open and never exits by
        # itself within the test (an hour), so only a tree stop ends it.
        headers_helper=[
            "/bin/sh",
            "-c",
            'sleep 3600 & echo $! > "$1.tmp" && mv "$1.tmp" "$1"; exit 0',
            "sh",
            str(pid_file),
        ],
    )
    got: list[object] = []
    run = threading.Thread(target=lambda: got.append(bridge._run_helper()), daemon=True)
    run.start()
    try:  # cleanup is registered before any wait or assertion can fail
        run.join(60)  # a hang guard, not the verdict
        assert not run.is_alive() and got == [None]
        if not _stopped(int(pid_file.read_text()), 30):
            pytest.fail("the helper's child was not stopped with it")
    finally:
        _kill_pinned(pins[0] if pins else None)  # a survivor never outlives the test


def test_a_helper_dies_with_a_bridge_killed_outright(tmp_path):
    """No ``_stop_helpers`` runs when the bridge is SIGKILLed: the supervisor ends it."""
    import signal
    import subprocess

    from kiro_crew import supervised_tree

    if not supervised_tree.can_stop_a_tree():
        pytest.skip("this host cannot stop a supervised tree (see the shortcut)")
    pid_file = tmp_path / "helper.pid"
    # The helper leaves a child holding stdout and exits, so only the supervisor,
    # not the helper's own exit, can end the child. The pid is written whole, then
    # renamed into place.
    helper = [
        "/bin/sh",
        "-c",
        'sleep 3600 & echo $! > "$1.tmp" && mv "$1.tmp" "$1"; exit 0',
        "sh",
        str(pid_file),
    ]
    bridge_code = (
        "import io, sys\n"
        "from kiro_crew.kas_http_bridge import Bridge\n"
        f"Bridge('https://f/mcp', {{}}, server='x', out=io.BytesIO(), err=io.StringIO(),\n"
        f"       headers_helper={helper!r})._run_helper()\n"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    bridge = subprocess.Popen([sys.executable, "-c", bridge_code], env=env)
    try:
        child = _pid_in(pid_file, 0.05)
        pin = _pin(child)
        bridge.send_signal(signal.SIGKILL)
        bridge.wait(10)
        try:
            if not _stopped(child, 15):
                pytest.fail("the helper's tree outlived its bridge")
        finally:
            _kill_pinned(pin)
    finally:
        if bridge.poll() is None:
            bridge.kill()
        bridge.wait(10)  # reaped either way


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_a_helper_that_hangs_after_its_output_is_stopped(tmp_path, monkeypatch):
    """Output complete, then the helper never exits and ignores SIGTERM: the bridge's
    deadline stops it with its tree."""
    import threading

    from kiro_crew import kas_http_bridge as kb

    monkeypatch.setattr(kb, "_HELPER_TIMEOUT_SECS", 3.0)  # flake-ok: the deadline under test
    pid_file = tmp_path / "helper.pid"
    script = tmp_path / "hang.py"
    # Readiness (the pid file) is published only after the output is complete and
    # stdout closed, and the deadline starts only once it is there.
    script.write_text(
        "import os, sys, time\n"
        "signal = __import__('signal'); signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "sys.stdout.write('{}'); sys.stdout.flush(); os.close(1); sys.stdout = None\n"
        f"p = {str(pid_file)!r}\n"
        "open(p + '.tmp', 'w').write(str(os.getpid())); os.rename(p + '.tmp', p)\n"
        "time.sleep(3600)\n",
        encoding="utf-8",
    )
    collect = kb.Bridge._collect_helper

    pins: list[object] = []

    def ready_then_collect(self, proc):
        # the startup deadline, apart from the helper's
        pins.append(_pin(_pid_in(pid_file, 0.02)))  # pinned while it surely runs
        return collect(self, proc)

    monkeypatch.setattr(kb.Bridge, "_collect_helper", ready_then_collect)
    err = io.StringIO()
    bridge = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=err,
        headers_helper=[sys.executable, str(script)],
    )
    got: list[object] = []
    run = threading.Thread(target=lambda: got.append(bridge._run_helper()), daemon=True)
    run.start()
    try:  # cleanup is registered before any wait or assertion can fail
        run.join(60)
        assert not run.is_alive() and got == [None] and "timed out" in err.getvalue()
        if not _stopped(int(pid_file.read_text()), 15):
            pytest.fail("the hung helper outlived its run")
    finally:
        _kill_pinned(pins[0] if pins else None)


@pytest.mark.parametrize("supervised", [True, False], ids=["supervisor", "own-session"])
def test_a_helper_runs_under_the_supervisor_or_in_its_own_session(monkeypatch, supervised):
    """The process-group supervisor where this host can stop a tree; a session (or a
    tree Job) of the helper's own where it cannot, as on macOS (no pidfd)."""
    from kiro_crew import supervised_tree

    if supervised and not supervised_tree.can_stop_a_tree():
        pytest.skip("this host cannot stop a supervised tree")
    monkeypatch.setattr(supervised_tree, "can_stop_a_tree", lambda: supervised)
    started: list[str] = []
    real = supervised_tree.spawn_supervised

    def spy(argv, **kwargs):
        started.append(kwargs["exec_path"])
        return real(argv, **kwargs)

    monkeypatch.setattr(supervised_tree, "spawn_supervised", spy)
    bridge = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=io.StringIO(),
        headers_helper=[sys.executable, "-c", 'print(\'{"Authorization": "Bearer ok"}\')'],
    )
    assert bridge._run_helper() == {"Authorization": "Bearer ok"}
    assert started == ([sys.executable] if supervised else [])


def test_a_bare_helper_name_is_found_on_path_for_the_supervisor(monkeypatch, tmp_path):
    from kiro_crew import supervised_tree

    if not supervised_tree.can_stop_a_tree():
        pytest.skip("this host cannot stop a supervised tree")
    tool = tmp_path / "token-tool"
    tool.write_text('#!/bin/sh\necho \'{"Authorization": "Bearer t"}\'\n', encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    err = io.StringIO()
    bridge = Bridge(
        "https://f/mcp", {}, server="x", out=io.BytesIO(), err=err, headers_helper=["token-tool"]
    )
    assert bridge._run_helper() == {"Authorization": "Bearer t"}
    missing = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=err,
        headers_helper=["no-such-token-tool"],
    )
    assert missing._run_helper() is None and "not found on PATH" in err.getvalue()

    # A relative path runs from the bridge's working directory, as it always did.
    monkeypatch.chdir(tmp_path)
    relative = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=io.StringIO(),
        headers_helper=["./token-tool"],
    )
    assert relative._run_helper() == {"Authorization": "Bearer t"}


def test_shutdown_sends_nothing_once_the_helper_failed(tmp_path):
    sent: list[str] = []

    class _Opener:
        def open(self, request, timeout=None):
            sent.append(request.get_method())
            return io.BytesIO(b"")

    bridge = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=io.StringIO(),
        opener=_Opener(),
        headers_helper=_helper_script(tmp_path, ["good-1"]),
    )
    bridge._ensure_helper()
    bridge._session_id = "s-1"
    assert bridge._refresh_helper(bridge._helper_gen) is False
    bridge.close()
    assert sent == [], "no DELETE without the helper's credentials"


def test_shutdown_refreshes_an_expired_bearer_once_for_the_delete(tmp_path):
    import urllib.error

    sent: list[str] = []

    class _Opener:
        def open(self, request, timeout=None):
            sent.append(request.get_header("Authorization") or "")
            if request.get_header("Authorization") != "Bearer fresh-2":
                raise urllib.error.HTTPError(request.full_url, 401, "no", {}, None)
            return io.BytesIO(b"")

    bridge = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=io.StringIO(),
        opener=_Opener(),
        headers_helper=_helper_script(tmp_path, ["stale-1", "fresh-2", "never-3"]),
    )
    bridge._ensure_helper()
    bridge._session_id = "s-1"
    bridge._stop_helpers()  # shutdown began: workers start no helper
    assert bridge._run_helper() is None
    bridge.close()
    assert sent == ["Bearer stale-1", "Bearer fresh-2"], "one refresh, one retry"


def test_a_discovered_helper_entry_signs_in_by_itself_without_its_command(monkeypatch):
    from kiro_crew.connections import crew_oauth
    from kiro_crew.mcp_discovery_config import _server_from_spec

    monkeypatch.setattr(crew_oauth, "_chat_backend", lambda: "kas")
    info = _server_from_spec("files", {"url": "https://f/mcp", "headersHelper": HELPER}, "x")
    assert info.runs_headers_helper and info.to_dict()["runsHeadersHelper"] is True
    assert "print('{}')" not in json.dumps(info.to_dict())
    entry = crew_oauth.discovered_entry(info.url, info.headers, runs_helper=True)
    assert crew_oauth.signs_in_itself(entry)
    assert not crew_oauth.signs_in_itself(crew_oauth.discovered_entry(info.url, {}))


def test_the_approval_card_shows_and_digests_the_helper():
    from kiro_crew.project_mcp_approvals import launch_digest, launch_rows

    entry = {"url": "https://f/mcp", "headersHelper": ["/opt/tok", "--for", "f"]}
    rows = launch_rows(entry)
    assert ("Runs for headers", "headers_helper", "/opt/tok --for f") in rows
    other = {**entry, "headersHelper": ["/opt/tok", "--for", "g"]}
    assert launch_digest(entry) != launch_digest(other)
    assert launch_digest({"url": "https://f/mcp"}) != launch_digest(entry)


def test_a_settings_file_entry_with_only_a_helper_is_projected():
    from kiro_crew.acp.kas_settings_mcp_env import _needs_shadow

    assert _needs_shadow({"url": "https://f/mcp", "headersHelper": HELPER}) is True
    assert _needs_shadow({"url": "https://f/mcp"}) is False
    oauth = {"clientId": "c"}
    assert _needs_shadow({"url": "https://f/mcp", "headersHelper": HELPER, "oauth": oauth})
    assert not _needs_shadow(
        {"url": "https://f/mcp", "headers": {"X": "${env:T}"}, "oauth": oauth}
    ), "static headers with an oauth block keep the engine's sign-in"


def test_crew_oauth_never_routes_an_entry_that_signs_in_with_a_helper(monkeypatch):
    from kiro_crew.connections import crew_oauth

    monkeypatch.setattr(crew_oauth, "_chat_backend", lambda: "kas")
    assert crew_oauth.signs_in_itself({"url": "https://f/mcp", "headersHelper": HELPER})
    assert crew_oauth.signs_in_itself({"url": "https://f/mcp", "headers": {"Authorization": "x"}})
    assert not crew_oauth.signs_in_itself({"url": "https://f/mcp"})
    assert (
        crew_oauth.routed_slug(
            "github",
            {"url": "https://f/mcp", "headersHelper": HELPER},
            lambda *_a: {"slug": "github"},
        )
        == ""
    )


def test_a_helper_counts_only_on_a_backend_that_runs_it(monkeypatch):
    """Codex and the rest omit the field, so Crew's sign-in still serves the entry."""
    from kiro_crew.connections import crew_oauth

    entry = {"url": "https://f/mcp", "headersHelper": HELPER}
    assert crew_oauth.signs_in_itself(entry, "kas")
    assert not crew_oauth.signs_in_itself(entry, "codex")
    monkeypatch.setattr(crew_oauth, "_chat_backend", lambda: "codex")
    assert not crew_oauth.signs_in_itself(
        crew_oauth.discovered_entry("https://f/mcp", {}, runs_helper=True)
    )
    assert crew_oauth.signs_in_itself({"url": "https://f/mcp", "headers": {"Authorization": "x"}})


def test_the_probe_reads_a_helper_entrys_grant_as_not_verified(monkeypatch):
    import asyncio

    from kiro_crew import mcp_discovery_remote as remote
    from kiro_crew.mcp_discovery_config import _server_from_spec

    async def custody(_server):
        return False

    async def presence(url, name, *, has_headers=False):
        return True  # a CLI or KAS grant left from before the helper

    from kiro_crew.connections import crew_oauth

    monkeypatch.setattr(remote, "_record_crew_custody", custody)
    monkeypatch.setattr(remote, "_runtime_grant_present", presence)
    spec = {"url": "https://f/mcp", "headersHelper": HELPER}
    for backend, want in (("kas", None), ("kiro-cli", True)):
        monkeypatch.setattr(crew_oauth, "_chat_backend", lambda b=backend: b)
        info = _server_from_spec("files", spec, "x")
        asyncio.run(remote._record_grant_presence(info))
        assert info.auth_grant_present is want, backend  # KAS never sends a stored grant
    plain = _server_from_spec("files", {"url": "https://f/mcp"}, "x")
    asyncio.run(remote._record_grant_presence(plain))
    assert plain.auth_grant_present is True


@pytest.mark.parametrize(
    "header",
    [{"Authorization": "Bearer \u2603"}, {"Bad Name": "x"}, {"X": "a\x00b"}],
    ids=["non-latin-1", "space-in-name", "control-byte"],
)
def test_a_header_the_wire_cannot_carry_fails_the_run_and_the_next_request_retries(
    tmp_path, header
):
    script = tmp_path / "bad.py"
    script.write_text(f"import json\nprint(json.dumps({header!r}))\n", encoding="utf-8")
    err = io.StringIO()
    bridge = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=err,
        headers_helper=[sys.executable, str(script)],
    )
    assert bridge._refresh_helper(0) is False, "not cached as a usable answer"
    assert "malformed" in err.getvalue()
    from kiro_crew.kas_http_bridge import _NoAnswer

    script.write_text('print(\'{"Authorization": "Bearer ok"}\')\n', encoding="utf-8")
    bridge._ensure_helper()  # the next request asks the helper again
    assert bridge._signed_headers()["Authorization"] == "Bearer ok"
    with pytest.raises(_NoAnswer):
        Bridge(
            "https://f/mcp",
            {},
            server="x",
            out=io.BytesIO(),
            err=io.StringIO(),
            headers_helper=[sys.executable, "-c", "import sys; sys.exit(1)"],
        )._ensure_helper()


def test_discovery_says_a_helper_runs_only_where_the_bridge_runs_it():
    from kiro_crew.acp import kas_env_launch
    from kiro_crew.mcp_discovery_config import _runs_headers_helper

    for source in ("agent", "mcp.json"):
        assert _runs_headers_helper({"url": "https://f/mcp", "headersHelper": HELPER}, source)
        assert not _runs_headers_helper({"url": "https://f/mcp"}, source)
        local = {"type": "stdio", "command": "srv", "url": "https://f/mcp", "headersHelper": HELPER}
        assert not _runs_headers_helper(local, source), "a stdio command runs, not the helper"
        assert _runs_headers_helper({**local, "type": "http"}, source), "a remote placeholder"
    from kiro_crew.connections.crew_oauth import signs_in_itself

    assert not signs_in_itself(local, "kas") and signs_in_itself({**local, "type": "http"}, "kas")
    settings = {"url": "https://${env:T}.f/mcp", "headersHelper": HELPER}
    assert not _runs_headers_helper(settings, "mcp.json"), "the engine opens it itself"
    lan = {"url": "http://10.0.0.5/mcp", "headersHelper": HELPER}
    if kas_env_launch.bridgeable(lan) and not kas_env_launch.kas_accepts_url(lan["url"]):
        assert _runs_headers_helper(lan, "agent"), "the agent projection bridges it"
        assert not _runs_headers_helper(lan, "mcp.json"), "no settings shadow for it"


def test_shutdown_stops_a_helper_a_worker_is_still_waiting_on(tmp_path):
    import threading

    pid_file = tmp_path / "helper.pid"
    bridge = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=io.StringIO(),
        headers_helper=[
            sys.executable,
            "-c",
            f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); "
            "time.sleep(60)",
        ],
    )
    got: list[object] = []
    worker = threading.Thread(target=lambda: got.append(bridge._run_helper()), daemon=True)
    worker.start()
    wait_until(lambda: bridge._running and pid_file.exists(), interval=0.05)
    assert bridge._running, "the helper started"
    bridge._stop_helpers()
    worker.join(30)
    assert not worker.is_alive() and got == [None]
    assert bridge._run_helper() is None, "no helper starts once shutdown began"
    assert not bridge._running


def test_helper_output_nested_past_the_decoder_limit_is_a_failed_run(tmp_path, monkeypatch):
    """Whether 16 KiB of nesting passes the decoder's limit depends on the interpreter
    (3.12's C decoder takes 8000 levels; others stop sooner), so the decoder is made
    to raise as one at its limit does."""
    from kiro_crew import kas_http_bridge as kb

    def too_deep(_text):
        raise RecursionError("maximum recursion depth exceeded while decoding a JSON array")

    monkeypatch.setattr(kb.json, "loads", too_deep)
    err = io.StringIO()
    bridge = Bridge(
        "https://f/mcp",
        {},
        server="x",
        out=io.BytesIO(),
        err=err,
        headers_helper=[sys.executable, "-c", "print('[' * 8000 + ']' * 8000)"],
    )
    assert bridge._run_helper() is None
    assert "gave no headers" in err.getvalue()


def test_the_bridge_binds_helpers_to_its_own_lifetime_on_windows(monkeypatch):
    """The url launch binds children to the bridge before any helper starts."""
    import inspect

    from kiro_crew import kas_env_shim

    source = inspect.getsource(kas_env_shim)
    url_branch = source[source.index('if "url" in doc:') : source.index("launch, env = _stdio")]
    assert url_branch.index("windows_bind_children_to_self()") < url_branch.index(
        "headers_helper=helper"
    )


def test_a_helper_entry_is_never_read_as_a_bare_url_for_a_kas_grant():
    from kiro_crew.connections.mint_kas import _sent_bare

    assert _sent_bare({"url": "https://f/mcp"})
    assert not _sent_bare({"url": "https://f/mcp", "headersHelper": HELPER})


def test_adding_a_helper_changes_the_probe_identity():
    from kiro_crew.mcp_discovery_config import _server_from_spec
    from kiro_crew.mcp_discovery_probe_state import _probe_identity

    bare = _server_from_spec("files", {"url": "https://f/mcp"}, "x")
    helped = _server_from_spec("files", {"url": "https://f/mcp", "headersHelper": HELPER}, "x")
    assert _probe_identity(bare) != _probe_identity(helped)


def test_a_helper_the_bridge_does_not_run_is_still_shown_as_written(monkeypatch):
    import os

    from kiro_crew.project_mcp_approvals import launch_rows

    assert ("Runs for headers", "headers_helper", "5") in launch_rows(
        {"url": "https://f/mcp", "headersHelper": 5}
    )
    monkeypatch.setattr(os, "name", "nt")
    assert ("Runs for headers", "headers_helper", "tok | cut -c1-9") in launch_rows(
        {"url": "https://f/mcp", "headersHelper": "tok | cut -c1-9"}
    )


def test_a_copied_launch_drops_the_old_helper_with_the_old_url():
    from kiro_crew.mcp_cleanup import _LAUNCH_KEYS

    assert "headersHelper" in _LAUNCH_KEYS
