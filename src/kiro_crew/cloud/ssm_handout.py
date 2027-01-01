"""Mint a dashboard token on an SSM host without it reaching Run Command output.

AWS keeps the parameters and the output of every Run Command in the account's command
history, readable by anyone allowed to list command invocations, for as long as the
token lives. So :func:`mint` never runs the token command in a way that prints the
token there. It sends a Run Command that holds a fixed hand-over program, the token
command, a loopback port and the SHA-256 of a one-time secret. On the host the program
listens on ``127.0.0.1:<port>`` and, for the one connection that sends a line whose
SHA-256 is that digest, runs the token command, writes the token back on that
connection, and prints the command's output with the token replaced. Meanwhile the
gateway opens an SSM port forward to that port, sends the secret and reads the token.
The secret exists only in this process; what the history keeps is the program, the
command, the port, the digest and output with no token in it.

The program needs a Python 3.6 or later on the host. The script looks for one in this
order (:func:`find_python`): ``python3`` on ``PATH``; the interpreter of the host's own Kiro
Crew install, read from the ``kirocrew`` launcher the token command runs (its ``#!`` line,
else the ``python3`` beside it, as in a virtual environment); then any ``python3.X`` on
``PATH``. A host where none is found does NOT run the token command: the script prints a
``no_python`` result and :func:`mint` raises :class:`NoPython`, so the token never reaches
the history by a fallback.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import random
import re
import secrets
import shlex
import socket
import threading
import time
import zlib
from typing import Callable, NamedTuple, Optional

from kiro_crew.cloud import aws, ssm
from kiro_crew.cloud.host_python import NO_PYTHON, NO_PYTHON_EXIT, default_launchers, find_python
from kiro_crew.cloud.ssm_forward_stdout import port_opened

#: The ports on the host the hand-over listens on, one picked at random per mint.
HANDOUT_PORTS = (49100, 49999)
#: The default budget, in seconds, for the host's whole hand-over: the wait for the
#: gateway to prove the secret and the token command's run share it.
WAIT_SECS = 60
#: How many ports a mint tries when the host says the one it picked is taken.
PORT_TRIES = 3
#: The line the hand-over program prints its result on.
MARK = "KCHO-HANDOUT "
#: The sentence a caller shows for :data:`NO_PYTHON`.
NO_PYTHON_SENTENCE = "This host has no Python to hand the token over safely."
#: The interface the forward's local end is on.
LOOPBACK = "127.0.0.1"

#: The program the host runs with the Python :func:`find_python` found (``-c``): standard
#: library only, Python 3.6+.
#: Arguments: port, the budget in seconds (the wait for the secret and the token
#: command's run share it), Base64 of the zlib-compressed token command; the digest
#: comes in ``KCHO_DIGEST``, which other users on the host cannot read the way they can
#: read a process's arguments. To each connection it first writes :func:`listener_proof`
#: of that digest, so the gateway sends the secret only to this program.
#: Output it prints has every ``?token=`` value and every bare Kiro Crew token shape
#: (``eyJ…`` with one to four ``.`` segments, as ``instances/token_mint._JWT_RE``)
#: replaced, whether or not the token was handed over.
PROGRAM = r"""
import base64, hashlib, hmac, json, os, re, socket, subprocess, sys, time, zlib
MARK = "KCHO-HANDOUT "
TOKEN = re.compile(r"([?&]token=)([^\s&]+)")
BARE = re.compile(r"eyJ[A-Za-z0-9_-]{4,}(?:\.[A-Za-z0-9_-]+){1,4}")
KEEP = 16000  # the tail of each stream kept, so the result line fits SSM's 24,000 characters
# The token command is a shell snippet, and this program runs on the Linux host only.
SHELL = ["bash", "-c"]
port, budget = int(sys.argv[1]), float(sys.argv[2])
digest = os.environ.pop("KCHO_DIGEST", "")
proof = hashlib.sha256(("kcho-listener:" + digest).encode("ascii")).hexdigest()
command = zlib.decompress(base64.b64decode(sys.argv[3])).decode("utf-8")
deadline = time.time() + budget

def say(**fields):
    sys.stdout.write(MARK + json.dumps(fields, sort_keys=True) + "\n")
    sys.stdout.flush()

def mask(text, token):
    text = text.replace(token, "<handed-over>") if token else text
    text = TOKEN.sub(lambda m: m.group(1) + "<handed-over>", text)
    return BARE.sub("<handed-over>", text)

def line(conn):
    got = b""
    while b"\n" not in got and len(got) < 160:
        chunk = conn.recv(160 - len(got))
        if not chunk:
            break
        got += chunk
    return got.split(b"\n", 1)[0].strip()

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
# An earlier hand-over on this port closed first and left it in TIME_WAIT. On Linux
# SO_REUSEADDR binds over that, never beside a listener; elsewhere it would bind beside
# another program's wildcard listener, so the port reads port_busy and is drawn again.
if sys.platform.startswith("linux"):
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    srv.bind(("127.0.0.1", port))
    srv.listen(4)
except OSError:
    say(handed=False, code="port_busy")
    sys.exit(75)
say(phase="listening", port=srv.getsockname()[1])
while time.time() < deadline:
    srv.settimeout(max(0.1, deadline - time.time()))
    try:
        conn, _ = srv.accept()
    except socket.timeout:
        break
    with conn:
        conn.settimeout(10)
        try:
            conn.sendall(proof.encode("ascii") + b"\n")
            secret = line(conn)
        except OSError:
            continue
        if not secret or not hmac.compare_digest(hashlib.sha256(secret).hexdigest(), digest):
            continue
        try:
            done = subprocess.run(SHELL + [command], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=max(5.0, deadline - time.time()))
        except subprocess.TimeoutExpired:
            conn.sendall(b"\n")
            say(handed=False, code="timed_out")
            sys.exit(124)
        out = done.stdout.decode("utf-8", "replace")
        err = done.stderr.decode("utf-8", "replace")
        found = TOKEN.search(out)
        token = found.group(2) if found else ""
        handed = bool(token) and done.returncode == 0
        try:
            conn.sendall((token if handed else "").encode("utf-8") + b"\n")
        except OSError:
            handed = False
        out = mask(out, token)[-KEEP:]
        err = mask(err, token)[-KEEP:]
        sys.stdout.write(out + ("\n" if out and not out.endswith("\n") else ""))
        sys.stderr.write(err + ("\n" if err and not err.endswith("\n") else ""))
        say(handed=handed, code=done.returncode)
        sys.exit(done.returncode)
say(handed=False, code="no_taker")
sys.exit(75)
"""

_TOKEN_SHAPE = re.compile(r"[A-Za-z0-9._~+/=-]{8,8192}\Z")


class NoPython(RuntimeError):
    """The host has no Python to run the hand-over; the token command did not run."""

    def __init__(self) -> None:
        super().__init__(NO_PYTHON_SENTENCE)


class Handout(NamedTuple):
    """What :func:`mint` got: the token (``""`` for none) and the Run Command's result.

    ``handed_over`` is whether the host's hand-over program answered (its result line is
    in ``result.stdout``). The command's output there never holds the token.
    """

    token: str
    result: ssm.CommandResult
    handed_over: bool


def script(
    command: str,
    port: int,
    digest: str,
    wait: float = WAIT_SECS,
    launchers: Optional[tuple[str, ...]] = None,
    marker_port: Optional[int] = None,
) -> str:
    """The Run Command script: the hand-over around *command*, which runs only through it.

    *wait* is the host's whole budget: the wait for the secret and *command*'s run share
    it. *launchers* are where the host's ``kirocrew`` may be and *marker_port* the port
    whose run marker names it (:func:`find_python`); by default :func:`default_launchers`
    and no marker. With no Python found, *command* does not run.
    """
    # Compressed, so the script stays well inside the 8,191 characters a Windows
    # batch-file AWS CLI (``aws.cmd``) can take on its command line after
    # ``ssm.run_command`` encodes it again.
    program = base64.b64encode(zlib.compress(PROGRAM.encode("utf-8"), 9)).decode("ascii")
    packed = base64.b64encode(zlib.compress(command.encode("utf-8"), 9)).decode("ascii")
    args = " ".join(shlex.quote(a) for a in (str(port), str(wait), packed))
    refusal = MARK + '{"code": "%s", "handed": false}' % NO_PYTHON
    return (
        find_python(launchers if launchers is not None else default_launchers(), marker_port)
        + 'if [ -z "$KCHO_PY" ]; then\n'
        f"  echo {shlex.quote(refusal)}\n"
        f"  exit {NO_PYTHON_EXIT}\n"
        "fi\n"
        f"KCHO_DIGEST={shlex.quote(digest)} "
        f'"$KCHO_PY" -c "import base64,zlib;exec(zlib.decompress(base64.b64decode(\'{program}\')))"'
        f" {args}\n"
    )


def result_line(stdout: str) -> dict:
    """The hand-over's last result line in *stdout*, decoded, or ``{}`` when there is none."""
    import json

    for line in reversed((stdout or "").splitlines()):
        if line.startswith(MARK):
            try:
                value = json.loads(line[len(MARK) :])
            except ValueError:
                return {}
            return value if isinstance(value, dict) else {}
    return {}


def handed_over(stdout: str) -> bool:
    """Whether the host's hand-over program answered in *stdout* (its result line is there)."""
    return any(line.startswith(MARK) for line in (stdout or "").splitlines())


def _free_port() -> int:
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((LOOPBACK, 0))
            port = int(sock.getsockname()[1])
        if ssm.port_is_free(port, LOOPBACK):
            return port
    raise OSError("no free loopback port")


def _reply(sock: socket.socket) -> Optional[str]:
    """The line the hand-over wrote back, or ``None`` when the connection gave none."""
    got = b""
    while b"\n" not in got and len(got) < 8192:
        chunk = sock.recv(8192 - len(got))
        if not chunk:
            break
        got += chunk
    if b"\n" not in got:
        return None
    return got.split(b"\n", 1)[0].decode("ascii", "replace").strip()


def listener_proof(digest: str) -> str:
    """What the host program writes first on a connection: proof that it holds *digest*."""
    return hashlib.sha256(("kcho-listener:" + digest).encode("ascii")).hexdigest()


def take(
    target: str,
    profile: str,
    region: str,
    port: int,
    secret: str,
    *,
    running: Callable[[], bool],
    deadline: float,
) -> str:
    """Send *secret* to the host's hand-over on *port* over a forward; return the token.

    Tries until the hand-over answers, *running* turns false (the Run Command ended) or
    *deadline* (``time.monotonic``) passes. ``""`` when no token came back. The secret
    goes only to a listener whose first line is :func:`listener_proof` of its digest: a
    process that held the port before the hand-over (it then answers ``port_busy``)
    never sees it.
    """
    expected = listener_proof(hashlib.sha256(secret.encode("ascii")).hexdigest())
    local_port = _free_port()
    proc = ssm.open_port_forward(target, port, local_port, profile, region, capture_stdout=True)
    try:
        ready = ssm.wait_for_local_port(
            local_port,
            LOOPBACK,
            timeout=max(1.0, deadline - time.monotonic()),
            proc=proc,
            opened=port_opened(proc),
        )
        if not ready or proc.poll() is not None:
            return ""
        while time.monotonic() < deadline and running():
            if proc.poll() is not None:
                return ""
            try:
                with socket.create_connection((LOOPBACK, local_port), timeout=10) as sock:
                    sock.settimeout(max(1.0, min(10.0, deadline - time.monotonic())))
                    hello = _reply(sock)
                    if hello is None or not hmac.compare_digest(
                        hello.encode("utf-8"), expected.encode("ascii")
                    ):
                        raise OSError("not the hand-over")
                    sock.sendall(secret.encode("ascii") + b"\n")
                    sock.settimeout(max(1.0, deadline - time.monotonic()))
                    answer = _reply(sock)
            except OSError:
                answer = None
            if answer is not None:
                return answer if _TOKEN_SHAPE.match(answer) else ""
            time.sleep(1.0)
        return ""
    finally:
        ssm.kill_port_forward(proc)


def mint(
    target: str,
    command: str,
    profile: str = "",
    region: str = "",
    *,
    run_as: str = "ec2-user",
    total_wait: int = 90,
    launchers: Optional[tuple[str, ...]] = None,
    marker_port: Optional[int] = None,
) -> Handout:
    """Run *command* on *target* through the hand-over and return what came back. Blocking.

    *total_wait* bounds the whole mint as it bounded the Run Command before: the Run
    Command's polling, the host's wait for the secret plus *command*'s run, and the
    gateway's wait for the reply. A host that says the port it was given is taken
    (``port_busy``, before *command* runs) is asked again on another port, up to
    :data:`PORT_TRIES` times. The token counts only when the host's result line says it
    was handed over. Raises :class:`NoPython` when the host has no Python for the
    hand-over (the command did not run), and what ``ssm.run_command`` raises when the
    command could not be sent.
    """
    deadline = time.monotonic() + total_wait
    low, high = HANDOUT_PORTS
    ports = random.SystemRandom().sample(range(low, high + 1), min(PORT_TRIES, high - low + 1))
    token, result = "", None
    for port in ports:
        left = round(deadline - time.monotonic())
        if result is not None and left < 1:
            break
        token, result = _attempt(
            target, command, profile, region, run_as, max(1, left), port, launchers, marker_port
        )
        code = result_line(result.stdout).get("code")
        if code == NO_PYTHON:
            raise NoPython()
        if code != "port_busy":
            break
    if result is None:  # never: the first port is always tried
        raise aws.AWSError("the token command was not sent", action="ssm:SendCommand")
    if not result_line(result.stdout).get("handed"):
        token = ""
    return Handout(token, result, handed_over(result.stdout))


def _attempt(
    target: str,
    command: str,
    profile: str,
    region: str,
    run_as: str,
    total_wait: int,
    port: int,
    launchers: Optional[tuple[str, ...]],
    marker_port: Optional[int],
) -> tuple[str, ssm.CommandResult]:
    """One hand-over on *port* with a fresh secret: the token read back and the result."""
    secret = secrets.token_hex(32)
    digest = hashlib.sha256(secret.encode("ascii")).hexdigest()
    text = script(
        command, port, digest, wait=total_wait, launchers=launchers, marker_port=marker_port
    )
    box: dict = {}

    def _send() -> None:
        try:
            box["result"] = ssm.run_command(
                target, text, profile, region, run_as=run_as, total_wait=total_wait
            )
        except BaseException as exc:  # noqa: BLE001 - handed to the caller below
            box["error"] = exc

    deadline = time.monotonic() + total_wait
    sender = threading.Thread(target=_send, name="ssm-handout", daemon=True)
    sender.start()
    try:
        token = take(
            target,
            profile,
            region,
            port,
            secret,
            running=sender.is_alive,
            deadline=deadline,
        )
    except OSError:
        token = ""
    sender.join(max(0.0, deadline - time.monotonic()) + 15)
    if "error" in box:
        raise box["error"]
    result = box.get("result")
    if result is None:
        raise aws.AWSError("the token command did not finish", action="ssm:SendCommand")
    return token, result


__all__ = [
    "HANDOUT_PORTS",
    "PORT_TRIES",
    "MARK",
    "NO_PYTHON",
    "NO_PYTHON_SENTENCE",
    "PROGRAM",
    "WAIT_SECS",
    "Handout",
    "NoPython",
    "default_launchers",
    "find_python",
    "handed_over",
    "listener_proof",
    "result_line",
    "mint",
    "script",
    "take",
]
