"""The link a person's browser opens a pod at: :func:`browser_origin`.

Every pod link that carries a sign-in token goes through here, never through the
pod's API address (``http://127.0.0.1:<port>``, the host the dashboard is served
on). The name ``dashboard.urls.pod_link_origin`` builds reaches both loopback
families, while the address the pod was proven to hold (``mint_token``'s owner
check) is ``127.0.0.1`` alone. So the link goes out only on positive evidence that
the same pod holds ``[::1]:<port>`` too, or that this host has no IPv6 loopback for
another program to hold. The evidence is the one ``run_marker.read_listener_secret``
reads for ``localhost``: one gateway generation writes one fresh secret under every
address it bound. Both listener records in the pod's ``run/`` must equal the
per-port credential the mint then sends (``runtime_client._pod_mint_secret`` reads
it first), so a stale generation's records cannot pass: the attested pod accepts
only its own.
"""

from __future__ import annotations

import errno
import socket
from pathlib import Path

from kiro_crew.pod.config import PodConfig

#: Longest listener record read; a secret is far shorter.
_RECORD_LIMIT = 4096


def _record(home: Path, name: str) -> str:
    """The secret the pod's gateway wrote at ``run/<name>``, or ``""``.

    The pod's home is the pod's to write, so the record is read without blocking on a
    FIFO and only as a regular file, within :data:`_RECORD_LIMIT`.
    """
    from kiro_crew.bounded_read import bounded_read_regular_file
    from kiro_crew.instances import run_marker

    path = home / run_marker.RUN_DIR_NAME / name
    try:
        return bounded_read_regular_file(str(path), _RECORD_LIMIT).decode("utf-8").strip()
    except (OSError, ValueError):
        return ""


def _host_has_ipv6_loopback() -> bool:
    """Whether ``[::1]`` exists here, so another program could listen on it."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError as exc:
        return exc.errno not in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT)
    return True


def browser_origin(cfg: PodConfig, name: str, port: int) -> str:
    """``http://kc-pod-<port>.localhost:<port>`` for pod *name*, or raise ``PodError``.

    Refused unless the pod's gateway holds every loopback family the name reaches.
    """
    from kiro_crew.dashboard.urls import pod_link_origin
    from kiro_crew.instances import run_marker
    from kiro_crew.pod.runtime import PodError

    home = cfg.home_dir(name)
    live = _record(home, run_marker.secret_file_name(port))
    v4 = _record(home, run_marker.listener_secret_file_name(port, "127.0.0.1"))
    v6 = _record(home, run_marker.listener_secret_file_name(port, "::1"))
    if not live or v4 != live or (v6 != live and _host_has_ipv6_loopback()):
        raise PodError(
            f"pod {name!r} does not hold both 127.0.0.1 and [::1] on port {port}, so its "
            f"link could reach another program; free the port and restart the pod"
        )
    return pod_link_origin(port)


def print_forward_hint(port: int) -> None:
    """On an SSH shell, the ``ssh`` line that forwards the ``open :`` link safely."""
    from kiro_crew.dashboard import urls

    if not urls.is_ssh_session():
        return
    host = urls.ssh_server_address() or "<the host you ssh to>"
    print(f"  forward  : ssh -N {urls.ssh_forward_args(port)} {host}")
    for note in urls.SSH_FORWARD_NOTES:
        print(f"             {note}")
