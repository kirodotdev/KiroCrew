"""A listener's credentials and user namespace, planted for ``desktop_peer``'s own rule.

``desktop_peer.socket_refusal`` reads ``SO_PEERCRED`` and then the listener's namespace
through the socket (``unix_listener.namespace_relation``). A test hands it a
:class:`PeerSocket` carrying the credentials it plants, and :func:`plant` answers the
namespace per pid, so the rule that decides is the product's on every OS. A real
socket still reads the kernel's credentials.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import pytest

from kiro_crew import platform_compat
from kiro_crew.computer_use import desktop_peer, unix_listener
from kiro_crew.platform_compat import UserNamespaceRelation

Relation = Callable[[int], UserNamespaceRelation | None]


@dataclass(frozen=True)
class PeerSocket:
    """A connected socket whose listener has *credentials* ``(pid, uid)``, or none."""

    credentials: tuple[int, int] | None


def plant(monkeypatch: pytest.MonkeyPatch, relation: Relation) -> None:
    """Read a :class:`PeerSocket`'s credentials, and every listener's namespace by
    *relation* of its pid, with the rule on as on Linux."""
    real = platform_compat.unix_socket_peer_credentials

    def credentials(sock: object) -> tuple[int, int] | None:
        if isinstance(sock, PeerSocket):
            return sock.credentials
        return real(sock)  # type: ignore[arg-type]

    monkeypatch.setattr(desktop_peer, "_applies", lambda: True)
    monkeypatch.setattr(platform_compat, "unix_socket_peer_credentials", credentials)
    monkeypatch.setattr(
        unix_listener, "namespace_relation", lambda _sock, pid, **_kw: relation(pid)
    )


def refusal(credentials: tuple[int, int] | None, *, uid: int | None) -> str:
    """``desktop_peer``'s reason for a listener with *credentials*, as :func:`plant` reads it."""
    return desktop_peer.socket_refusal(PeerSocket(credentials), uid=uid)  # type: ignore[arg-type]
