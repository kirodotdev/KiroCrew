"""No ``select.select`` on a descriptor past 1023 in a long-lived process.

``select.select`` raises ``ValueError`` from descriptor 1024 on, and a gateway
serving a thousand sessions holds more than that, so every pipe it opens late is
numbered past the bound. Each case runs in a CHILD interpreter that holds 1100 extra
descriptors before the code under test opens its pipe: the pytest worker never opens
them or changes a limit (testing-conventions: host state).

The waits themselves are ``platform_compat_fdwait.wait_readable``; its own cases are
at the bottom.
"""

from __future__ import annotations

import errno
import json
import os
import pathlib
import socket
import subprocess
import sys
import textwrap

import pytest

import kiro_crew
from kiro_crew.platform_compat_fdwait import wait_readable
from kiro_crew.testing.wait import default_timeout

_SRC = str(pathlib.Path(kiro_crew.__file__).resolve().parents[1])
_EXTRA = 1100

try:
    import resource

    _HARD = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    _UNLIMITED = _HARD == resource.RLIM_INFINITY
except ImportError:  # Windows
    _HARD, _UNLIMITED = 0, False

pytestmark = pytest.mark.xdist_group("fd_wait_past_1023_child")

past_1023 = pytest.mark.skipif(
    os.name == "nt" or (not _UNLIMITED and _HARD < _EXTRA + 256),
    reason="POSIX only (Windows has no poll and selects no pipe), and the hard "
    "descriptor limit must allow 1100 more",
)

#: Opens the extra descriptors, then runs the case body; prints one JSON line.
_PRELUDE = textwrap.dedent(f"""
    import json, os, resource, sys
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = {_EXTRA} + 256
    if soft < want:
        resource.setrlimit(resource.RLIMIT_NOFILE, (want if hard == resource.RLIM_INFINITY else min(want, hard), hard))
    held = [os.open(os.devnull, os.O_RDONLY) for _ in range({_EXTRA})]
    assert held[-1] > 1023, held[-1]
    """)


#: Each case's body, run in order in the module's one child (``fd_verdicts``). The
#: descriptor-1024 case dups onto 1024, so it runs last.
_CASES = {
    "path_judgment": """
        import threading
        home = os.environ["HOME"]
        os.makedirs(os.path.join(home, ".aws"))
        cred = os.path.join(home, ".aws", "credentials")
        open(cred, "w").close()
        work = os.path.join(home, "work")
        os.makedirs(work)
        plain = os.path.join(work, "plain.txt")
        open(plain, "w").close()
        link = os.path.join(work, "notes.txt")
        os.symlink(cred, link)
        from kiro_crew import executors
        from kiro_crew.security import paths_resolver
        from kiro_crew.security.paths import sensitive_path_refusal
        # The answer is the case; this process's own deadline bounds a resolver that hangs.
        paths_resolver._PATH_RESOLVE_TIMEOUT_SECS = 3600.0
        paths_resolver._PATH_RESOLVE_REBUILD_TIMEOUT_SECS = 3600.0
        paths_resolver._PATH_RESOLVE_WAIT_CAP_SECS = 3600.0

        answers = {}

        def judge():
            # Off the loop, inside one judgment: the tool gate's own shape.
            with paths_resolver.bounded_judgment():
                answers["plain"] = sensitive_path_refusal(plain)
                answers["link"] = sensitive_path_refusal(link)

        worker = threading.Thread(target=judge)
        worker.start()
        worker.join()
        pipes = [c.proc.stdout.fileno() for c in executors.path_resolve_executor()._children if c.proc]
        print(json.dumps({"answers": answers, "pipes": pipes}))
        """,
    "footprint_read_line": """
        import time
        from kiro_crew.mcp_gateway import footprint_probe
        r, w = os.pipe()
        assert r > 1023
        os.write(w, b'{"a":1}\\nrest')
        buf = bytearray()
        line = footprint_probe._read_line(r, time.monotonic() + 30, buf)
        started = time.monotonic()
        timed_out = footprint_probe._read_line(r, time.monotonic() + 0.2, bytearray())
        waited = time.monotonic() - started
        os.close(w)
        closed = footprint_probe._read_line(r, time.monotonic() + 30, bytearray())
        print(json.dumps({"line": line.decode(), "rest": bytes(buf).decode(),
                          "timed_out": timed_out, "waited": waited, "closed": closed}))
        """,
    "shared_server_frame": """
        import io
        from kiro_crew import mcp_shared_wire
        r, w = os.pipe()
        assert r > 1023
        stdin = io.TextIOWrapper(io.BufferedReader(io.FileIO(r, "rb")), encoding="utf-8")
        os.write(w, b'{"jsonrpc":"2.0","id":1,"method":"ping"}\\n')
        frame = mcp_shared_wire._frame_within(stdin, None, 30.0)
        none = mcp_shared_wire._frame_within(stdin, None, 0.2)
        print(json.dumps({"frame": frame, "no_frame": none is mcp_shared_wire.NO_FRAME}))
        """,
    "below_1024": """
        from kiro_crew.platform_compat_fdwait import wait_readable
        r, w = os.pipe()
        low = held.pop(0)  # a low number: the prelude's first held descriptor
        os.dup2(r, low)
        os.close(r)
        try:
            negative = wait_readable([low], -1.0)
        except ValueError:
            negative = "ValueError"
        os.write(w, b"x")
        print(json.dumps({"low": low, "negative": negative, "ready": wait_readable([low], 30.0)}))
        """,
    "descriptor_1024": """
        from kiro_crew.platform_compat_fdwait import wait_readable
        low_r, low_w = os.pipe()
        low = held.pop(0)  # a low number: the prelude's first held descriptor
        os.dup2(low_r, low)
        os.close(low_r)
        low_r = low
        high_r, high_w = os.pipe()
        os.dup2(high_r, 1024)
        os.close(high_r)
        os.write(high_w, b"x")
        exact = wait_readable([1024], 30.0)
        os.write(low_w, b"y")
        both = wait_readable([low_r, 1024], 30.0)
        os.read(1024, 1)
        low_only = wait_readable([low_r, 1024], 30.0)
        print(json.dumps({"low": low_r, "exact": exact, "both": both, "low_only": low_only}))
        """,
}

#: Runs every case in one interpreter, each in a function of its own, and prints one
#: JSON line: the case's own last JSON line, or the traceback it raised.
_DRIVER = textwrap.dedent("""
    import contextlib, io, traceback
    verdicts = {}
    for name, source in CASES.items():
        out = io.StringIO()
        scope = dict(globals())
        try:
            with contextlib.redirect_stdout(out):
                exec(compile(source, name, "exec"), scope)
            lines = [line for line in out.getvalue().splitlines() if line.startswith("{")]
            verdicts[name] = {"ok": json.loads(lines[-1])}
        except BaseException:
            verdicts[name] = {"error": traceback.format_exc()}
    print(json.dumps(verdicts))
    """)


@pytest.fixture(scope="module")
def fd_verdicts(tmp_path_factory) -> dict:
    """One child for the module (testing-conventions: a real interpreter child is started
    once per module): it holds the extra descriptors, runs every case, and prints one
    verdict each."""
    if os.name == "nt" or (not _UNLIMITED and _HARD < _EXTRA + 256):
        pytest.skip("POSIX only, and the hard descriptor limit must allow 1100 more")
    tmp_path = tmp_path_factory.mktemp("fd_wait")
    home = tmp_path / "home"
    home.mkdir()
    env = dict(os.environ)
    env.update(
        HOME=str(home),
        KIROCREW_HOME=str(home / "crew"),
        PYTHONPATH=_SRC,
        PYTHONDONTWRITEBYTECODE="1",
        # The poll wait past descriptor 1023 is the runtime fabric's: off, a long-lived
        # process waits with main's ``select.select``, so the child runs with it on.
        KIROCREW_RUNTIME_FABRIC="1",
    )
    cases = {name: textwrap.dedent(body) for name, body in _CASES.items()}
    proc = subprocess.run(
        [sys.executable, "-c", _PRELUDE + f"CASES = {cases!r}\n" + _DRIVER],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),  # flake-ok: bounds the module's one child, half the test's timeout
    )
    lines = [line for line in proc.stdout.splitlines() if line.startswith("{")]
    assert proc.returncode == 0 and lines, (
        proc.returncode,
        proc.stdout[-2000:],
        proc.stderr[-4000:],
    )
    return json.loads(lines[-1])


def _verdict(verdicts: dict, case: str) -> dict:
    got = verdicts[case]
    assert "error" not in got, got.get("error")
    return got["ok"]


@past_1023
def test_path_judgment_past_descriptor_1023_matches_a_few_descriptors(fd_verdicts):
    """A plain file is allowed and a link into a credential home is refused as sensitive."""
    out = _verdict(fd_verdicts, "path_judgment")
    assert out["pipes"] and min(out["pipes"]) > 1023, out
    assert out["answers"]["plain"] is None, out
    assert "access to sensitive path" in (out["answers"]["link"] or ""), out


@past_1023
def test_footprint_read_line_past_descriptor_1023(fd_verdicts):
    """A line, ``None`` on a timeout and ``None`` on a closed pipe, as below 1024."""
    out = _verdict(fd_verdicts, "footprint_read_line")
    assert out["line"] == '{"a":1}' and out["rest"] == "rest", out
    assert out["timed_out"] is None and out["waited"] >= 0.2, out
    assert out["closed"] is None, out


@past_1023
def test_shared_server_frame_wait_past_descriptor_1023(fd_verdicts):
    """The shared MCP server's stdin wait answers a frame, then NO_FRAME on a timeout."""
    out = _verdict(fd_verdicts, "shared_server_frame")
    assert out["frame"]["method"] == "ping", out
    assert out["no_frame"] is True, out


@past_1023
def test_descriptor_1024_and_a_list_mixing_it_with_a_low_one_are_waited_on(fd_verdicts):
    """Descriptor 1024 exactly, and a low descriptor beside one past 1023 (the shared
    server's shape: stdin low, its wake pipe opened late): each answers what is readable."""
    out = _verdict(fd_verdicts, "descriptor_1024")
    assert out["low"] < 1024, out
    assert out["exact"] == [1024], out
    assert out["both"] == [out["low"], 1024], out
    assert out["low_only"] == [out["low"]], out


# ── the helper itself ──


def test_wait_readable_answers_what_select_answers():
    a, b = socket.socketpair()
    c, d = socket.socketpair()
    try:
        assert wait_readable([a, c], 0) == []
        b.sendall(b"x")
        assert wait_readable([a, c], 5.0) == [a]
        assert wait_readable([a.fileno(), c], 5.0) == [a.fileno()]
        d.close()  # end of stream reads as readable, as select reports it
        assert wait_readable([a, c], 5.0) == [a, c]
    finally:
        for s in (a, b, c):
            s.close()


@pytest.mark.skipif(os.name == "nt", reason="Windows has no poll")
def test_a_descriptor_that_is_not_open_raises_ebadf_past_1023():
    """Past 1023 the wait is ``poll``; a descriptor that is not open answers ``POLLNVAL``
    and raises as ``select`` would. No descriptor that high is open in a test process."""
    with pytest.raises(OSError) as raised:
        wait_readable([1_000_000], 0)
    assert raised.value.errno == errno.EBADF


@past_1023
def test_descriptors_below_1024_are_waited_on_by_select_as_before(fd_verdicts):
    """Below 1024 nothing differs from ``select.select``: a negative timeout raises there."""
    out = _verdict(fd_verdicts, "below_1024")
    assert out["low"] < 1024 and out["negative"] == "ValueError", out
    assert out["ready"] == [out["low"]], out
