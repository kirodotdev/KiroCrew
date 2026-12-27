"""How ``ctx.hosts.pod*`` talks to a host, through the lane's ``PodTransport``.

The lane supplies two operations (``platform/interfaces_pods.py``): ``run`` a script and
``forward`` a loopback port. Everything else is here and the same on every lane: the script
of a verb (``cloud/host_pod_scripts.py``), reading the one ``KCHP-RESULT`` line of its
output, handing a bundle to the job's receiver over a forward (:func:`send_bundle`) and
taking a pod's token from the job's hand-over over a forward (:func:`fetch_token`).

No script and no answer carries a secret or a byte of the bundle: a lane may keep both
where others can read them (the built-in lane does, in the account's command history).
The one exception is sealed: the ``key`` verb's pack, which only the host can open, once.

Core bounds every call into the lane itself (:func:`bounded`): a ``run`` gets the verb's wait
plus :data:`RUN_GRACE_SECS`, a ``forward`` its ready time plus :data:`FORWARD_GRACE_SECS`. A
call past that raises :class:`TransportTimedOut`; its thread is abandoned, not stopped, and a
forward that comes back late is closed when it does.
"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from typing import Any, Callable, Optional, TypeVar

from kiro_crew.cloud import host_pod_scripts, ssm
from kiro_crew.platform.interfaces_pods import PodForward, PodTransport, PodTransportError

#: The interface a forward's local end is on. Never another.
LOOPBACK = "127.0.0.1"
#: Seconds a forward has to report its local port open.
FORWARD_READY_SECS = 30.0
#: Seconds :func:`send_bundle` keeps trying to hand the bundle over.
SEND_SECS = 240.0
#: Seconds the host has to answer ``ok`` once the last byte is sent.
ACK_SECS = 60.0
#: The receiver ports the gateway picks from on the host.
RECEIVER_PORTS = (47100, 47999)
#: The ports the gateway picks the token handout's from on the host.
HANDOUT_PORTS = (48100, 48999)
#: Seconds :func:`fetch_token` keeps trying to take the token.
FETCH_TOKEN_SECS = 60.0
#: How long a proven token connection waits for its reply: past the host's own bound on
#: the mint (``host_pod_job.TOKEN_MINT_SECS``; a test pins it).
TOKEN_REPLY_SECS = 90.0
#: The most output of a script core reads; an answer past it has no result line.
OUTPUT_KEPT = 24000
#: Seconds core waits for a lane's ``run`` past the timeout it gave it.
RUN_GRACE_SECS = 15.0
#: The attribute :func:`owned_by` sets on a transport: the host record its scripts run for.
OWNER_ATTR = "kchp_owner"


def owned_by(transport: Any, owner: str) -> Any:
    """*transport*, its scripts named for host record *owner* (``host_pod_job.check_owner``).

    Two records on one account of one host (two gateways, two apps) share its pod names;
    the host refuses one record a pod another started. A transport that takes no attribute
    is returned as it is: its scripts name no record, and the host then checks none.
    """
    try:
        setattr(transport, OWNER_ATTR, owner)
    except (AttributeError, TypeError):
        pass
    return transport


#: Seconds core waits for a lane's ``forward`` (or a forward's ``close``) past its ready time.
FORWARD_GRACE_SECS = 5.0
#: The audit row's error for a lane call that did not return in core's time.
TRANSPORT_TIMED_OUT = "transport_timed_out"
#: What a pod token looks like; anything else the handout wrote back is not one.
_TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]{16,4096}\Z")


class HostPodError(Exception):
    """The host ran the verb and refused or failed it; :attr:`code` is the job's code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class TransportFailed(Exception):
    """The verb did not run, or its answer could not be read."""


class LinkNameUnsupported(TransportFailed):
    """The pod serves no link name that is its host's alone, so no forward is opened."""


class TransportTimedOut(TransportFailed):
    """A call into the lane did not return within core's own time for it."""


_T = TypeVar("_T")


def bounded(
    call: Callable[[], _T],
    secs: float,
    what: str,
    *,
    late: Optional[Callable[[_T], None]] = None,
) -> _T:
    """*call*'s result, or :class:`TransportTimedOut` once *secs* pass. Blocking.

    *call* runs on a daemon thread, which is left to finish on its own when it is late; a
    value it returns then is handed to *late* (a forward to close). What it raises is
    raised here as it is.
    """
    box: dict[str, Any] = {}
    lock = threading.Lock()
    done = threading.Event()

    def work() -> None:
        try:
            box["value"] = call()
        except BaseException as exc:  # noqa: BLE001 - handed to the caller as it is
            box["error"] = exc
        with lock:
            done.set()
            abandoned = box.get("abandoned", False)
        if abandoned and late is not None and "value" in box:
            try:
                late(box["value"])
            except Exception:  # noqa: BLE001 - nobody is left to tell
                pass

    threading.Thread(target=work, name="host-pod-transport", daemon=True).start()
    done.wait(secs)
    with lock:
        if not done.is_set():
            box["abandoned"] = True
            raise TransportTimedOut(f"the host's lane did not {what} within {int(secs)} s")
    if "error" in box:
        raise box["error"]
    return box["value"]


def parse_result(stdout: str) -> Optional[dict[str, Any]]:
    """The job's answer: the last ``KCHP-RESULT`` line of *stdout*, or ``None``."""
    for line in reversed((stdout or "").splitlines()):
        if line.startswith(host_pod_scripts.RESULT_MARK):
            try:
                value = json.loads(line[len(host_pod_scripts.RESULT_MARK) :])
            except ValueError:
                return None
            return value if isinstance(value, dict) else None
    return None


def run_verb(
    transport: PodTransport, verb: str, *args: str, total_wait: int = 90, stdin: str = ""
) -> dict[str, Any]:
    """Run *verb* on the host through *transport* and return its answer. Blocking.

    *stdin* is the line a verb of ``host_pod_scripts.STDIN_VERBS`` reads; it travels in
    the script, as the job's standard input. The job's files are the transport's own
    ``job_files`` when it names a set (the attach lane's), else ``JOB_FILES``.

    Raises :class:`HostPodError` when the job answered ``ok: false``,
    :class:`TransportFailed` when there is no answer (only the first :data:`OUTPUT_KEPT`
    characters of output are read, so an answer longer than that has none) or the lane
    could not run the script (:class:`TransportTimedOut` when it did not return in time),
    and whatever else the lane raises.
    """
    files = getattr(transport, "job_files", host_pod_scripts.JOB_FILES)
    text = host_pod_scripts.script(
        verb,
        *args,
        stdin=stdin,
        files=files,
        owner=str(getattr(transport, OWNER_ATTR, "") or ""),
        sent=int(time.time() * 1000),
    )
    try:
        result = bounded(
            lambda: transport.run(text, timeout_secs=total_wait),
            total_wait + RUN_GRACE_SECS,
            "run the command",
        )
    except PodTransportError as exc:
        raise TransportFailed(str(exc) or "the host's lane could not run the command") from None
    stdout = (result.stdout or "")[:OUTPUT_KEPT]
    answer = parse_result(stdout)
    if answer is None:
        if len(result.stdout or "") >= OUTPUT_KEPT:
            raise TransportFailed("the answer is longer than core reads")
        state = "timed out" if result.timed_out else "finished"
        raise TransportFailed(f"the host gave no answer ({state}, exit {result.exit_code})")
    if answer.get("ok") is not True:
        raise HostPodError(
            str(answer.get("code") or "host_failed"), str(answer.get("detail") or "")
        )
    return answer


def free_loopback_port() -> int:
    """A port nothing listens on at ``127.0.0.1`` now."""
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((LOOPBACK, 0))
            port = int(sock.getsockname()[1])
        if ssm.port_is_free(port, LOOPBACK):
            return port
    raise TransportFailed("no free loopback port")


def open_forward(transport: PodTransport, remote_port: int) -> tuple[PodForward, int]:
    """Open a forward from a free ``127.0.0.1`` port to *remote_port* on the host.

    Returns ``(forward, local_port)`` once the lane says the port is its own and the forward
    is alive. The caller closes it with :func:`close_forward`.
    """
    local_port = free_loopback_port()
    # A lane whose forward connects anew (ssh through a slow proxy) may ask for longer.
    ready = float(getattr(transport, "forward_ready_secs", FORWARD_READY_SECS))
    try:
        forward = bounded(
            lambda: transport.forward(remote_port, local_port=local_port, ready_secs=ready),
            ready + FORWARD_GRACE_SECS,
            "open the port forward",
            late=close_forward,
        )
    except PodTransportError as exc:
        raise TransportFailed(str(exc) or "the port forward did not open") from None
    if forward.local_port != local_port or not forward.alive():
        close_forward(forward)
        raise TransportFailed("the port forward did not open")
    return forward, local_port


class BrowserForward:
    """A forward a person's browser opens: the lane's forward behind a link relay.

    The relay (``host_pod_link_relay.LinkRelay``) listens at the pod's own port on
    ``127.0.0.1`` and ``[::1]``, since the browser link's name
    (``dashboard.urls.pod_link_origin``) reaches both loopback families, and passes on to
    the lane's forward, on a free ``127.0.0.1`` port, only the connections whose request
    names that link. *host* is that name, as the pod admits it
    (``host_pod_link_relay.admitted_name``).
    """

    def __init__(self, forward: PodForward, relay: Any, local_port: int, host: str) -> None:
        self.forward = forward
        self.relay = relay
        self.local_port = local_port
        self.host = host

    def link_url(self, token: str) -> str:
        """The URL a browser opens the pod at: a hand-over target the relay redirects to
        the pod's sign-in with *token* (``LinkRelay.hand_over``), never the token itself."""
        return f"http://{self.host}{self.relay.hand_over(f'/?token={token}')}"

    def alive(self) -> bool:
        return not self.relay.closed and self.forward.alive()

    def close(self) -> None:
        try:
            self.relay.close()
        finally:
            self.forward.close()


def _relay_listeners(port: int) -> list:
    """Listening sockets at *port* on ``127.0.0.1`` and, where this host has it, ``[::1]``.

    Raises :class:`TransportFailed` when another program holds either one, or when
    ``[::1]`` fails for any other reason (no descriptor left, a refusal): only a host with
    no IPv6 loopback goes without it.
    """
    from kiro_crew.cloud import host_pod_link_relay as relay

    try:
        listeners = [relay.listen(socket.AF_INET, LOOPBACK, port)]
    except OSError as exc:
        raise TransportFailed(
            f"port {port} is in use on this computer ({exc.strerror or exc}), and the "
            f"pod's link needs it; free that port and open the pod again"
        ) from None
    try:
        listeners.append(relay.listen(socket.AF_INET6, "::1", port))
    except OSError as exc:
        if exc.errno not in ssm._NO_IPV6_ERRNOS:
            listeners[0].close()
            raise TransportFailed(
                f"port {port} on [::1] could not be held on this computer "
                f"({exc.strerror or exc}), so the pod's link could reach another program; "
                f"free that port and open the pod again"
            ) from None
    return listeners


def open_browser_forward(
    transport: PodTransport, remote_port: int, host: str
) -> tuple[BrowserForward, int]:
    """Open the forward a browser opens the pod at *host* (its link's name) on, at local
    port *remote_port*, both families.

    The local port is the pod's own, because the pod accepts its link's name
    (``pod_link_origin``) on its own port alone. ``127.0.0.1:<port>`` and ``[::1]:<port>``
    must be free here; a link relay listens on both for the forward's life
    (:class:`BrowserForward`) and passes on only the connections whose request's ``Host``
    is *host*, so a tab still open on another host's link reaches no pod through it. A pod
    too old to serve a tagged *host* (``host_pod_link_relay.admitted_name``) raises
    :class:`LinkNameUnsupported` before the relay serves anything: a browser shares its
    untagged name between every host's pod on that port, sign-in cookie included.
    """
    from kiro_crew.cloud import host_pod_link_relay as relay

    if not ssm.port_is_free(remote_port, LOOPBACK):
        raise TransportFailed(
            f"port {remote_port} is in use on this computer, and the pod's link needs it; "
            f"free that port and open the pod again"
        )
    listeners = _relay_listeners(remote_port)
    try:
        forward, upstream_port = open_forward(transport, remote_port)
    except BaseException:
        for sock in listeners:
            sock.close()
        raise
    try:
        if relay.admitted_name(upstream_port, host) != host:
            raise LinkNameUnsupported(
                "this pod is from a commit whose link name is the same on every host; up a "
                "newer commit, then open it"
            )
        held = BrowserForward(
            forward, relay.LinkRelay(listeners, upstream_port, host), remote_port, host
        )
    except BaseException:
        for sock in listeners:
            sock.close()
        close_forward(forward)
        raise
    return held, remote_port


def close_forward(forward: Optional[PodForward]) -> None:
    """End a forward. Never raises, and waits at most :data:`FORWARD_GRACE_SECS`."""
    if forward is None:
        return
    try:
        bounded(forward.close, FORWARD_GRACE_SECS, "close the port forward")
    except Exception:  # noqa: BLE001 - a lane's close must not stop core's cleanup
        pass


def _exact(sock: socket.socket, size: int) -> bytes:
    got = b""
    while len(got) < size:
        chunk = sock.recv(size - len(got))
        if not chunk:
            break
        got += chunk
    return got


def send_bundle(transport: PodTransport, remote_port: int, data: bytes) -> None:
    """Hand *data* to the receiver the host's job runs on *remote_port*. Blocking.

    The receiver keeps only a stream of exactly ``len(data)`` bytes with the SHA-256 it
    was started with and answers ``ok``; anything else it drops and goes on listening, so
    a failed try is tried again until :data:`SEND_SECS` pass.
    """
    forward, local_port = open_forward(transport, remote_port)
    try:
        deadline = time.monotonic() + SEND_SECS
        while time.monotonic() < deadline:
            if not forward.alive():
                raise TransportFailed("the port forward closed")
            try:
                with socket.create_connection((LOOPBACK, local_port), timeout=30) as sock:
                    # 30 s to connect; the write may take what is left of the send budget,
                    # so a slow forward that keeps taking bytes is not cut off mid-bundle.
                    sock.settimeout(max(1.0, deadline - time.monotonic()))
                    sock.sendall(data)
                    sock.settimeout(ACK_SECS)
                    if _exact(sock, 3) == b"ok\n":
                        return
            except OSError:
                pass
            time.sleep(2.0)
        raise TransportFailed("the host did not take the bundle")
    finally:
        close_forward(forward)


def _line(sock: socket.socket, limit: int) -> str:
    got = b""
    while b"\n" not in got and len(got) < limit:
        chunk = sock.recv(limit - len(got))
        if not chunk:
            break
        got += chunk
    return got.split(b"\n", 1)[0].decode("ascii", "replace").strip()


#: The longest answer :func:`fetch_answer` reads: what the host job caps a read at,
#: JSON-escaped.
ANSWER_BYTES = 256 * 1024
#: How long an ``answer`` connection waits for its reply: past the host's own bound on the
#: read (``host_pod_job.ANSWER_WORK_SECS``; a test pins it).
ANSWER_REPLY_SECS = 180.0


def fetch_answer(
    transport: PodTransport, remote_port: int, secret: str, request: Optional[dict] = None
) -> dict:
    """Ask the host's ``answer`` (``host_pod_job.serve``) its read and take the answer. Blocking.

    The same exchange as :func:`fetch_token`: the secret crosses the forward, then the
    read's *request* (``{"arg", "path"}``: a line count, an API method and path with its
    query), and the answer, which may hold the pod's own text, comes back on it. Neither
    is in a script or its output. Returns the job's ``{"ok": ...}`` document.
    """
    line = json.dumps(request or {}).encode("utf-8") + b"\n"
    forward, local_port = open_forward(transport, remote_port)
    try:
        deadline = time.monotonic() + FETCH_TOKEN_SECS
        while time.monotonic() < deadline:
            if not forward.alive():
                raise TransportFailed("the port forward closed")
            try:
                with socket.create_connection((LOOPBACK, local_port), timeout=30) as sock:
                    sock.sendall(secret.encode("ascii") + b"\n" + line)
                    # The reply comes once the host's read ends, which may wait on the pod's
                    # name lock: its own deadline, apart from the one for connecting.
                    sock.settimeout(ANSWER_REPLY_SECS)
                    raw = _raw_line(sock, ANSWER_BYTES)
                if raw:
                    value = json.loads(raw)
                    if isinstance(value, dict) and isinstance(value.get("ok"), bool):
                        return value
            except (OSError, ValueError):
                pass
            time.sleep(1.0)
        raise TransportFailed("the host did not hand the answer over")
    finally:
        close_forward(forward)


def _raw_line(sock: socket.socket, limit: int) -> bytes:
    got = b""
    while b"\n" not in got and len(got) < limit:
        chunk = sock.recv(min(65536, limit - len(got)))
        if not chunk:
            break
        got += chunk
    return got.split(b"\n", 1)[0] if b"\n" in got else b""


def _refusal(line: str) -> Optional[HostPodError]:
    """The host's ``{"ok": false, "code": ...}`` reply on a proven connection, else ``None``."""
    try:
        value = json.loads(line) if line.startswith("{") else None
    except ValueError:
        return None
    if not isinstance(value, dict) or value.get("ok") is not False:
        return None
    return HostPodError(str(value.get("code") or "host_failed"))


def fetch_token(transport: PodTransport, remote_port: int, secret: str) -> str:
    """Take the pod token the host's handout (``host_pod_job.serve``) holds. Blocking.

    The handout was started with the SHA-256 of *secret* alone, so the script that
    started it holds no secret. *secret* and the token cross the forward. A connection that
    sends anything else gets nothing, and the handout mints the token only for the one
    that proves it. A mint the host refused comes back as its code on that connection, and
    raises :class:`HostPodError` at once instead of being tried again.
    """
    forward, local_port = open_forward(transport, remote_port)
    try:
        deadline = time.monotonic() + FETCH_TOKEN_SECS
        while time.monotonic() < deadline:
            if not forward.alive():
                raise TransportFailed("the port forward closed")
            try:
                with socket.create_connection((LOOPBACK, local_port), timeout=30) as sock:
                    sock.sendall(secret.encode("ascii") + b"\n")
                    sock.settimeout(TOKEN_REPLY_SECS)
                    token = _line(sock, 8192)
                    if _TOKEN_RE.match(token):
                        return token
                    refused = _refusal(token)
                    if refused is not None:
                        raise refused
            except OSError:
                pass
            time.sleep(1.0)
        raise TransportFailed("the host did not hand the pod's token over")
    finally:
        close_forward(forward)


__all__ = [
    "BrowserForward",
    "ANSWER_BYTES",
    "HANDOUT_PORTS",
    "LOOPBACK",
    "RECEIVER_PORTS",
    "FORWARD_GRACE_SECS",
    "OUTPUT_KEPT",
    "RUN_GRACE_SECS",
    "TRANSPORT_TIMED_OUT",
    "HostPodError",
    "TransportFailed",
    "TransportTimedOut",
    "bounded",
    "close_forward",
    "fetch_answer",
    "fetch_token",
    "free_loopback_port",
    "open_browser_forward",
    "open_forward",
    "owned_by",
    "parse_result",
    "run_verb",
    "send_bundle",
]
