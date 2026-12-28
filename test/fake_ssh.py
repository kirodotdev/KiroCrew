"""A fake ``ssh`` program for the attach lane's tests: argv capture, a local "host", a relay.

:func:`install` writes an executable ``ssh`` into a folder for ``PATH``. It records every
argv as one JSON line in ``FAKE_SSH_LOG`` and behaves by its options:

* ``-V`` alone: prints ``FAKE_SSH_V`` (an OpenSSH 9.9 line when unset) on stderr, unlogged;
* ``-G``: prints ``FAKE_SSH_G`` (a plain default when unset) and exits 0;
* ``-O <cmd>``: exits ``FAKE_SSH_O_EXIT`` (0);
* ``FAKE_SSH_FAIL`` set: prints it on stderr and exits 255, and so does
  ``FAKE_SSH_FAIL_SHARED`` when the call asks to start a shared connection;
* ``-L 127.0.0.1:L:127.0.0.1:R``: relays each connection to ``L`` to ``R`` until killed.
  As ssh does, it keeps the first value of each ``-o``; a port it cannot bind ends it
  only under ``ExitOnForwardFailure=yes`` (else it warns and stays up), and under
  ``LogLevel=DEBUG1`` it writes ssh's debug lines around the bind (the listening line
  before it, the session line once bound);
* otherwise runs the remote command with the local ``sh``, stdin passed through, in
  ``FAKE_SSH_HOME`` when that is set (the "host").

It never connects anywhere.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_PROGRAM = r"""
import json, os, socket, sys, threading
args = sys.argv[1:]
if args == ["-V"]:
    sys.stderr.write(os.environ.get("FAKE_SSH_V", "OpenSSH_9.9p1, OpenSSL 3.0.0") + "\n")
    sys.exit(0)
log = os.environ.get("FAKE_SSH_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps(args) + "\n")
i = 0
opts, flags = [], set()
forward = mode = None
while i < len(args):
    a = args[i]
    if a == "--":
        i += 1
        break
    if a in ("-o", "-p", "-L", "-O"):
        value = args[i + 1]
        if a == "-o":
            opts.append(value)
        elif a == "-L":
            forward = value
        elif a == "-O":
            mode = value
        i += 2
        continue
    flags.add(a)
    i += 1
rest = args[i:]
dest = rest[0] if rest else ""
command = rest[1:]
if "-G" in flags:
    default = (
        "user fakeuser\nhostname %s\nport 22\nstricthostkeychecking ask\n"
        "userknownhostsfile ~/.ssh/known_hosts\nproxycommand none\nrequesttty yes\n"
        % dest.rpartition("@")[2]
    )
    sys.stdout.write(os.environ.get("FAKE_SSH_G", default))
    sys.exit(0)
if mode:
    sys.exit(int(os.environ.get("FAKE_SSH_O_EXIT", "0")))
if os.environ.get("FAKE_SSH_FAIL"):
    sys.stderr.write(os.environ["FAKE_SSH_FAIL"])
    sys.exit(255)
if os.environ.get("FAKE_SSH_FAIL_SHARED") and "ControlMaster=auto" in opts:  # wokeignore:rule=master
    sys.stderr.write(os.environ["FAKE_SSH_FAIL_SHARED"])
    sys.exit(255)
def first(key):
    for value in opts:
        name, _, rest = value.partition("=")
        if name.lower() == key.lower():
            return rest
    return ""


if forward:
    _host, lport, _rhost, rport = forward.split(":")
    srv = socket.socket()
    debug = first("LogLevel").upper().startswith("DEBUG")
    # ``FAKE_SSH_CONFIG_FORWARD``: a ``LocalForward`` the alias's config adds, on a port
    # the test holds, so ssh can only warn about it.
    extra = os.environ.get("FAKE_SSH_CONFIG_FORWARD")
    if extra:
        if debug:
            sys.stderr.write("debug1: Local forwarding listening on 127.0.0.1 port %s.\n" % extra)
        sys.stderr.write("bind [127.0.0.1]:%s: Address already in use\n" % extra)
        sys.stderr.flush()
        if first("ExitOnForwardFailure").lower() == "yes":
            sys.stderr.write("Could not request local forwarding.\n")
            sys.exit(255)
    if debug:
        sys.stderr.write("debug1: Local forwarding listening on 127.0.0.1 port %s.\n" % lport)
        sys.stderr.flush()
    try:
        srv.bind(("127.0.0.1", int(lport)))
    except OSError:
        sys.stderr.write("bind [127.0.0.1]:%s: Address already in use\n" % lport)
        sys.stderr.flush()
        if first("ExitOnForwardFailure").lower() == "yes":
            sys.stderr.write("Could not request local forwarding.\n")
            sys.exit(255)
        if debug:
            sys.stderr.write("debug1: Entering interactive session.\n")
            sys.stderr.flush()
        threading.Event().wait()
    srv.listen(8)
    if debug:
        sys.stderr.write("debug1: Entering interactive session.\n")
        sys.stderr.flush()

    def pipe(a, b):
        try:
            while True:
                data = a.recv(65536)
                if not data:
                    break
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    while True:
        conn, _ = srv.accept()
        try:
            up = socket.create_connection(("127.0.0.1", int(rport)))
        except OSError:
            conn.close()
            continue
        threading.Thread(target=pipe, args=(conn, up), daemon=True).start()
        threading.Thread(target=pipe, args=(up, conn), daemon=True).start()
home = os.environ.get("FAKE_SSH_HOME")
env = dict(os.environ)
if home:
    env["HOME"] = home
    os.chdir(home)
os.execvpe("sh", ["sh", "-c", " ".join(command)], env)
"""


def install(folder: Path) -> Path:
    """Write the fake ``ssh`` into *folder* and return its path."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "ssh"
    path.write_text(f"#!{sys.executable}\n{_PROGRAM}", encoding="utf-8")
    path.chmod(0o755)
    return path


def calls(log: Path) -> list[list[str]]:
    """Every argv the fake recorded, oldest first."""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]


__all__ = ["calls", "install"]
