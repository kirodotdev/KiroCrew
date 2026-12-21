"""A loopback connect passes an ASCII host as bytes, so ``getaddrinfo`` never loads ``idna``.

``socket.getaddrinfo`` encodes a str host with the ``idna`` codec, and importing it
(``encodings.idna`` and ``stringprep``) costs each helper server about 0.2 MB. Each
check runs in a fresh interpreter, where nothing has loaded the codec yet.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: A one-request HTTP listener on 127.0.0.1, then the connect under test, then
#: whether the codec loaded. The precondition line proves the probe can tell.
_PROBE = """
import socket, sys, threading
assert "encodings.idna" not in sys.modules, "loaded before the connect"
srv = socket.socket()
srv.bind(("127.0.0.1", 0))
srv.listen(2)
port = srv.getsockname()[1]

def answer():
    for _ in range(2):
        conn, _ = srv.accept()
        conn.recv(65536)
        conn.sendall(b"HTTP/1.0 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok")
        conn.close()

threading.Thread(target=answer, daemon=True).start()
from kiro_crew.loopback_http import ascii_host_connection, loopback_urlopen
sock = ascii_host_connection(("127.0.0.1", port), 5)
peer = sock.getpeername()[0]
sock.sendall(b"GET / HTTP/1.0\\r\\n\\r\\n")
sock.recv(100)
sock.close()
with loopback_urlopen(f"http://127.0.0.1:{port}/", 5) as resp:
    body = resp.read()
print(peer, body.decode(), "encodings.idna" in sys.modules)
"""


def test_loopback_connects_never_load_the_idna_codec(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    assert done.stdout.split() == ["127.0.0.1", "ok", "False"]


def test_a_non_ascii_host_keeps_the_str_form(monkeypatch) -> None:
    """Only an ASCII host becomes bytes; any other host reaches ``create_connection`` as given."""
    import socket

    from kiro_crew import loopback_http

    seen: list[object] = []
    monkeypatch.setattr(
        socket, "create_connection", lambda address, *a, **kw: seen.append(address[0])
    )
    loopback_http.ascii_host_connection(("127.0.0.1", 1))
    loopback_http.ascii_host_connection(("bücher.example", 1))
    assert seen == [b"127.0.0.1", "bücher.example"]
