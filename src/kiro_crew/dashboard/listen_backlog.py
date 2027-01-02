"""The dashboard listeners' accept queue depth.

aiohttp's default of 128 filled while a loaded gateway's loop was busy: clients
opening 1000-2000 chats got EAGAIN on the unix socket (Linux) and ``Connection
refused`` (macOS) instead of waiting. The kernel clamps it to
``net.core.somaxconn`` / ``kern.ipc.somaxconn``. A module of its own, not the
listener: a server owner module keeps no module state.

The deeper queue is Runtime Fabric behaviour: with the fabric off a listener keeps
main's 128 (:func:`dashboard_listen_backlog`), and an aiohttp site is built exactly
as main built it, with no ``backlog`` argument (:func:`site_backlog_kwargs`).
"""

from typing import TypedDict

DASHBOARD_LISTEN_BACKLOG = 2048
#: aiohttp's site default, which main's listeners use.
MAIN_LISTEN_BACKLOG = 128


def dashboard_listen_backlog() -> int:
    """The accept queue depth a dashboard listener binds with, asked at the bind."""
    from kiro_crew.edition_locks import runtime_fabric_on

    return DASHBOARD_LISTEN_BACKLOG if runtime_fabric_on() else MAIN_LISTEN_BACKLOG


class SiteBacklog(TypedDict, total=False):
    """What :func:`site_backlog_kwargs` may pass: only ``backlog``."""

    backlog: int


def site_backlog_kwargs() -> SiteBacklog:
    """The keyword arguments a dashboard ``SockSite`` / ``UnixSite`` takes for its
    backlog, asked at the bind: the fabric's depth on, none at all off (main's call;
    aiohttp's own default is :data:`MAIN_LISTEN_BACKLOG`)."""
    backlog = dashboard_listen_backlog()
    return SiteBacklog() if backlog == MAIN_LISTEN_BACKLOG else SiteBacklog(backlog=backlog)
