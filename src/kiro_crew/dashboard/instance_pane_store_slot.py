"""The app slot the pane-relay capability store lives in.

Its own leaf module so the dashboard can reserve the slot while the application is
built (an AppKey is never written after aiohttp freezes the app) without importing
the relay: the store itself is created on the first mint or relay request, so a
gateway with ``instances.pane_relay`` off loads none of it on boot.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web


class PaneStoreSlot:
    """Holds the store once :func:`instance_pane_relay.get_store` first creates it."""

    __slots__ = ("store",)

    def __init__(self) -> None:
        self.store: Any = None


PANE_STORE_SLOT_KEY: web.AppKey[PaneStoreSlot] = web.AppKey("pane_store_slot", PaneStoreSlot)
