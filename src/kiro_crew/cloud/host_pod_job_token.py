"""What a host pod's job hands over a port forward only: the token and the reads' answers.

One of the host job's files (``host_pod_scripts.JOB_FILES``), so it imports only the
standard library. Its functions take the job module (``host_pod_job``) as ``j``, as
``host_pod_job_probe`` does; the job's ``handout``, ``answer`` and ``serve`` verbs call them.

``handout NAME PORT DIGEST`` starts ``serve`` as the job ``kchp-NAME.token``, and ``answer
NAME PORT DIGEST READ`` as ``kchp-NAME.answer-PORT``, and each waits until it listens on
``127.0.0.1:PORT``. ``serve`` hands the pod's token, minted only then, or the answer of the
read, to the one connection that sends a secret whose SHA-256 is ``DIGEST``. Only the digest
is in the script; the secret, the read's arguments, the token and the answer cross the
forward alone, and nothing is printed.

:func:`receive_upstream` is the other direction: the job's receiver takes the gateway's one
stream (a bundle, and an upstream's URL line) over the same kind of forward.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import socket
import sys
import time
from typing import Any


def loopback_socket(j: Any) -> socket.socket:
    """A TCP socket for the job's listeners on the loopback, and for :func:`port_free`.

    A listener this job closed leaves its port in ``TIME_WAIT`` for a minute, and a later
    read or send may draw that port again. On Linux ``SO_REUSEADDR`` lets the bind take such
    a port and binds no socket beside one that listens. Elsewhere (macOS) it would also bind
    ``127.0.0.1`` beside another program's wildcard listener, so it is not set there, and a
    port in ``TIME_WAIT`` reads ``port_busy`` and is drawn again.
    """
    sock = j.socket.socket(j.socket.AF_INET, j.socket.SOCK_STREAM)
    if sys.platform.startswith("linux"):
        sock.setsockopt(j.socket.SOL_SOCKET, j.socket.SO_REUSEADDR, 1)
    return sock


def port_free(j: Any, port: int) -> None:
    """The job's ``port_free``: refuse ``port_busy`` when *port* on the loopback is taken."""
    probe = loopback_socket(j)
    try:
        probe.bind(("127.0.0.1", port))
    except OSError:
        raise j.JobError("port_busy", str(port)) from None
    finally:
        probe.close()


def handout(j: Any, name: str, port: str, digest: str) -> dict:
    """Start ``serve`` holding the pod's token, and wait until it listens."""
    # No ownership read here: the one act on the pod, the mint in `serve`, is guarded.
    return _serve_job(j, j.token_unit(name), name, port, digest, [])


def answer(j: Any, name: str, port: str, digest: str, asked: str) -> dict:
    """Start ``serve`` holding the read *asked*, and wait until it listens.

    The script names the read only: its arguments (a line count, an API method and path
    with its query) come over the forward after the secret, and the answer goes back on
    it, so neither is in a script or its output. This verb's own output is the phase.
    """
    if asked not in j.ANSWERS:
        raise j.JobError("invalid_argument", "asked")
    return _serve_job(j, j.answer_unit(name, port), name, port, digest, [asked])


def read_request(j: Any, conn: socket.socket, got: bytes = b"") -> tuple:
    """The ``(arg, path)`` a proven connection sends after its secret, one JSON line;
    *got* is what already came after the secret's line."""
    while b"\n" not in got and len(got) < 4096:
        chunk = conn.recv(4096 - len(got))
        if not chunk:
            break
        got += chunk
    try:
        value = json.loads(got.split(b"\n", 1)[0].decode("utf-8"))
    except ValueError:
        raise j.JobError("invalid_argument", "request") from None
    if not isinstance(value, dict):
        raise j.JobError("invalid_argument", "request")
    arg, path = value.get("arg", "-"), value.get("path", "-")
    if not isinstance(arg, str) or not isinstance(path, str):
        raise j.JobError("invalid_argument", "request")
    return arg, path


def _marker(j: Any, name: str, asked: str, port: "str | int") -> str:
    """Where the ``serve`` of a token (``handout.json``) or of an answer records its phase."""
    leaf = "answer-%s.json" % port if asked else "handout.json"
    return os.path.join(j.pod_dir(name), leaf)


def _serve_job(j: Any, unit_name: str, name: str, port: str, digest: str, asked: list) -> dict:
    j.check(j.SHA_RE, digest, "digest")
    if not 1024 <= int(port) <= 65535:
        raise j.JobError("invalid_argument", "port")
    j.prepare()
    if asked:
        with j.answers_lock(name, time.monotonic() + j.GRACE_SECS, "handout"):
            return _launched(j, unit_name, name, port, digest, asked)
    return _launched(j, unit_name, name, port, digest, asked)


def _launched(j: Any, unit_name: str, name: str, port: str, digest: str, asked: list) -> dict:
    """Launch ``serve`` as *unit_name* and wait until it listens."""
    if asked:
        # Another read of this pod still holds this port: never stop it, the gateway
        # draws another port. A token handout replaces the one before it.
        systemd = j.runner_of(unit_name, name) == "systemd"
        info = j.unit_info_of(unit_name) if systemd else j.detached_info(unit_name, name)
        if j.job_alive(info):
            raise j.JobError("port_busy", port)
    else:
        j.stop_job(unit_name, name)
    j.reset_job(unit_name, name)
    j.port_free(int(port))
    marker = _marker(j, name, asked[0] if asked else "", port)
    j.write_json(marker, {"phase": "starting"})
    # A read's answer may take its own command's whole budget after the connection.
    secs = j.HANDOUT_SECS + (j.ANSWER_WORK_SECS if asked else j.TOKEN_MINT_SECS) + 30
    j.launch(unit_name, name, secs, ["serve", name, port, digest, *asked])
    for _ in range(60):
        phase = j.read_json(marker).get("phase", "")
        if phase == "listening":
            return {"phase": phase}
        if phase == "failed":
            error = str(j.read_json(marker).get("error", ""))
            if error == "port_busy":
                # Taken between `port_free` and serve's own bind: the gateway draws another.
                raise j.JobError("port_busy", port)
            raise j.JobError("handout_failed", error)
        time.sleep(0.5)
    raise j.JobError("handout_failed", "the handout did not start listening")


def answer_of(j: Any, name: str, asked: str, arg: str, path: str) -> dict:
    """The answer to the read *asked*, ``{"ok": True, ...}`` or the job's refusal."""
    try:
        if asked == "status":
            value = j.status(name)
        elif asked == "logs":
            value = j.logs(name, int(j.check(re.compile(r"[0-9]{1,9}\Z"), arg, "lines")))
        else:
            value = j.api(name, arg, path)
    except j.JobError as exc:
        return {"ok": False, "code": exc.code, "detail": exc.detail[-j.TAIL :]}
    except (ValueError, IndexError) as exc:
        return {"ok": False, "code": "invalid_argument", "detail": type(exc).__name__}
    return {"ok": True, **value}


def _secret_line(conn: socket.socket) -> tuple:
    """``(secret, rest)``: the first line a connection sends, and what came after it."""
    got = b""
    while b"\n" not in got and len(got) < 160:
        chunk = conn.recv(160 - len(got))
        if not chunk:
            break
        got += chunk
    head, _sep, rest = got.partition(b"\n")
    return head.strip(), rest


def _mint(j: Any, name: str) -> str:
    """The pod's token, minted only now, for the caller that proved it, and never printed;
    and only for this job's own pod, never another checkout's of that name."""
    minted = j.own_run(
        j.pod_bin(name), "token", name, "--ttl", j.TOKEN_TTL, timeout=j.TOKEN_MINT_SECS
    )
    if minted.returncode != 0:
        raise j.JobError("token_failed", (minted.stderr or "")[-j.TAIL :], quoted=True)
    out = minted.stdout
    token = out.strip().splitlines()[-1] if out.strip() else ""
    if not j.TOKEN_RE.match(token):
        raise j.JobError("token_failed", "the pod printed no token")
    return token


def serve(j: Any, name: str, port: int, digest: str, *asked: str) -> dict:
    """Hand the pod's token, or the answer to *asked* (:func:`answer`), to the one
    connection that proves it holds the secret."""
    marker = _marker(j, name, asked[0] if asked else "", port)
    deadline = time.monotonic() + j.HANDOUT_SECS
    srv = loopback_socket(j)
    try:
        try:
            srv.bind(("127.0.0.1", port))
            srv.listen(4)
        except OSError:
            raise j.JobError("port_busy", str(port)) from None
        j.write_json(marker, {"phase": "listening"})
        while time.monotonic() < deadline:
            srv.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                break
            with conn:
                conn.settimeout(10)
                try:
                    secret, rest = _secret_line(conn)
                except OSError:
                    continue
                proof = hashlib.sha256(secret).hexdigest()
                if not secret or not hmac.compare_digest(proof, digest):
                    continue
                if asked:
                    try:
                        arg, path = read_request(j, conn, rest)
                        reply = json.dumps(answer_of(j, name, asked[0], arg, path), sort_keys=True)
                    except (j.JobError, OSError) as exc:
                        code = exc.code if isinstance(exc, j.JobError) else "invalid_argument"
                        reply = json.dumps({"ok": False, "code": code, "detail": ""})
                    conn.sendall(reply.encode("utf-8") + b"\n")
                    os.unlink(marker)
                    return {"handed": True}
                try:
                    token = _mint(j, name)
                except j.JobError as exc:
                    # The proven caller is told the refusal at once, by its code alone.
                    reply = json.dumps({"ok": False, "code": exc.code, "detail": ""})
                    try:
                        conn.sendall(reply.encode("utf-8") + b"\n")
                    except OSError:
                        pass  # the caller left; the marker still records the failure
                    raise
                conn.sendall(token.encode("ascii") + b"\n")
                j.write_json(marker, {"phase": "handed"})
                return {"handed": True}
        raise j.JobError("no_taker", "no one took the token within %d seconds" % j.HANDOUT_SECS)
    except j.JobError as exc:
        j.write_json(marker, {"phase": "failed", "error": exc.code})
        raise
    finally:
        srv.close()


def receive_upstream(j: Any, name: str, port: int, size: int, digest: str, ref: str) -> tuple:
    """The job's ``receive``, and with *ref* (``j.REF_RE``) the stream starts with the upstream's
    URL on a line of its own, whose SHA-256 *ref* names, before the bundle (none when *size*
    is 0): ``(path or "", url)``. The URL is never in the script or the job's arguments."""
    target = os.path.join(j.pod_dir(name), "in.bundle")
    deadline = time.monotonic() + j.RECEIVE_SECS
    srv = loopback_socket(j)
    try:
        try:
            srv.bind(("127.0.0.1", port))
            srv.listen(4)
        except OSError as exc:
            raise j.JobError("port_busy", "%d: %s" % (port, exc.strerror or exc)) from None
        j.write_state(name, phase="receiving")
        while time.monotonic() < deadline:
            srv.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                conn, _ = srv.accept()
            except j.socket.timeout:
                break
            with conn:
                conn.settimeout(60)
                url = _upstream_line(j, conn, ref) if ref else ""
                if ref and not url:
                    continue
                if (ref and not size) or take(conn, target, size, digest):
                    conn.sendall(b"ok\n")
                    return (target if size else "", url)
        raise j.JobError("no_bundle", "no bundle arrived within %d seconds" % j.RECEIVE_SECS)
    finally:
        srv.close()


def _upstream_line(j: Any, conn: socket.socket, ref: str) -> str:
    """The URL line a stream starts with when its SHA-256 is *ref*, else ``""``."""
    got = b""
    try:
        while not got.endswith(b"\n") and len(got) <= 301:
            chunk = conn.recv(1)
            if not chunk:
                return ""
            got += chunk
    except OSError:
        return ""
    url = got[:-1].decode("ascii", "replace")
    proof = "sha256:" + hashlib.sha256(got[:-1]).hexdigest()
    return url if hmac.compare_digest(proof, ref) and j.REPO_RE.match(url) else ""


def take(conn: socket.socket, target: str, size: int, digest: str) -> bool:
    hasher = hashlib.sha256()
    got = 0
    part = target + ".part"
    try:
        with open(part, "wb") as fh:
            while got < size:
                chunk = conn.recv(min(1 << 16, size - got))
                if not chunk:
                    return False
                hasher.update(chunk)
                fh.write(chunk)
                got += len(chunk)
    except OSError:
        return False
    if hasher.hexdigest() != digest:
        return False
    os.replace(part, target)  # rename-ok: runs on the Linux host, stdlib only
    return True


__all__ = ["answer", "answer_of", "handout", "read_request", "receive_upstream", "serve"]
