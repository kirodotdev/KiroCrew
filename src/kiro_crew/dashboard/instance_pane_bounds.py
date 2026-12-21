"""Per-capability bounds for the pane relay: a request rate and a count of open sockets.

A pane capability is a bearer secret in a URL. A leaked one must not be a free
proxy into a remote crew's dashboard, so each capability carries two bounds on top
of its lifetime and its peer pin (RFC ``rfc-remote-crew-pane-relay`` §4): a request
rate, and a count of WebSockets open at once. Past either the relay answers
``429``. The bytes the relay buffers to scan or rewrite one body, the size of one
WebSocket frame and the idle time of one socket are bounded where the bytes are read
(``instance_pane_relay_route``); a body the relay streams through has no total cap
there.

The bounds live on the capability entry, so they last as long as it does and a
renewal, which extends the entry in place, keeps them. Nothing here is persisted.
Every method runs on the event loop with no ``await``, so no lock is needed.

shortcut: the limits are module constants, not settings, because no real pane has
been seen near them. Make them settings if one is.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

#: Requests a capability may spend at once, and how many it earns back each second.
#: A pane loading the dashboard shell fetches a few hundred assets in a burst and
#: then polls lightly, so 300 at once with 20 a second back is well above any pane
#: in use and still caps a leaked capability at 20 requests a second over time.
REQUEST_BURST = 300
REQUEST_REFILL_PER_SEC = 20.0

#: WebSockets one capability may hold open: the pane's live events, speech input
#: and a few more it opens on demand.
MAX_OPEN_SOCKETS = 8


@dataclass
class CapabilityBounds:
    """The two bounds of one capability. A token bucket for requests, a counter for sockets."""

    tokens: float | None = None
    stamp: float = 0.0
    sockets: int = 0
    refusing: bool = False

    def take_request(self, now: float | None = None) -> bool:
        """Spend one request. ``False`` when the bucket is empty."""
        now = time.monotonic() if now is None else now
        if self.tokens is None:
            self.tokens = float(REQUEST_BURST)
        else:
            earned = max(0.0, now - self.stamp) * REQUEST_REFILL_PER_SEC
            self.tokens = min(float(REQUEST_BURST), self.tokens + earned)
        self.stamp = now
        if self.tokens < 1.0:
            return False
        self.tokens -= 1.0
        self.refusing = False
        return True

    def first_refusal(self) -> bool:
        """Whether this refusal is the first since the bucket last admitted a request.

        The caller audits only the first refusal of a spell, so a flood past the
        bound writes one audit line, not one per request. A held-down bucket that
        admits one request every refill period writes at most one line per admitted
        request, and a request the relay forwards writes its own line anyway."""
        first = not self.refusing
        self.refusing = True
        return first

    def open_socket(self) -> bool:
        """Count one more open socket. ``False`` at the limit, and nothing is counted."""
        if self.sockets >= MAX_OPEN_SOCKETS:
            return False
        self.sockets += 1
        return True

    def close_socket(self) -> None:
        """Release one socket :meth:`open_socket` counted."""
        self.sockets = max(0, self.sockets - 1)
