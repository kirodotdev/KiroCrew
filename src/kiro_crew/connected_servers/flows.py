"""Connects in progress: the PKCE verifier and where the code must come back to.

A connect starts when the dashboard asks (``POST /api/connected-servers/connect``)
and ends when the code comes back: the server sends the person's browser to
this gateway's ``GET /api/connected-servers/callback``, or the person types the
code the server showed (``POST /api/connected-servers/connect/finish``). Between
the two, this gateway alone holds the verifier: the code is worth nothing
without it, which is what makes a pasted code safe. Kept in memory, bounded,
ten minutes each; a finish spends its flow whether it works or not, so a code
is tried once. How a spent flow ended is kept for the same ten minutes
(:meth:`Flows.outcome`), so the dashboard that started it can say so.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

FLOW_TTL_SECONDS = 600.0
MAX_FLOWS = 64


@dataclass(frozen=True)
class Flow:
    state: str = field(repr=False)
    url: str
    name: str
    redirect_uri: str
    verifier: str = field(repr=False)
    expires_at: float

    @property
    def challenge(self) -> str:
        digest = hashlib.sha256(self.verifier.encode("ascii")).digest()
        return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


class Flows:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._flows: OrderedDict[str, Flow] = OrderedDict()
        self._outcomes: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._flows)

    def start(self, url: str, name: str, redirect_uri: str) -> Flow:
        self._drop_expired()
        flow = Flow(
            state=secrets.token_urlsafe(24),
            url=url,
            name=name,
            redirect_uri=redirect_uri,
            verifier=secrets.token_urlsafe(48),
            expires_at=self._clock() + FLOW_TTL_SECONDS,
        )
        self._flows[flow.state] = flow
        while len(self._flows) > MAX_FLOWS:
            self._flows.popitem(last=False)
        return flow

    def spend(self, state: Any) -> Optional[Flow]:
        """The flow *state* names, removed; ``None`` when unknown or expired.

        A spent flow reads ``pending`` until :meth:`settle` says how it ended: the
        code exchange runs between the two, and a status poll landing in that gap
        must not read the flow as expired and give up on a connect that succeeds.
        """
        key = _match(self._flows, state)
        flow = self._flows.pop(key) if key is not None else None
        if flow is None or flow.expires_at <= self._clock():
            return None
        self.settle(flow.state, {"status": "pending"})
        return flow

    def settle(self, state: str, outcome: dict[str, Any]) -> None:
        """Keep how the spent flow *state* ended, for :meth:`outcome`."""
        self._drop_expired()
        self._outcomes[state] = (self._clock() + FLOW_TTL_SECONDS, outcome)
        while len(self._outcomes) > MAX_FLOWS:
            self._outcomes.popitem(last=False)

    def outcome(self, state: Any) -> dict[str, Any]:
        """``{"status": "pending"}`` while *state* waits for its code or its code is
        being exchanged, how it ended once settled (``connected`` or ``failed``),
        else ``{"status": "expired"}``."""
        self._drop_expired()
        if _match(self._flows, state) is not None:
            return {"status": "pending"}
        key = _match(self._outcomes, state)
        if key is None:
            return {"status": "expired"}
        return self._outcomes[key][1]

    def _drop_expired(self) -> None:
        now = self._clock()
        for key in [k for k, f in self._flows.items() if f.expires_at <= now]:
            del self._flows[key]
        for key in [k for k, (until, _) in self._outcomes.items() if until <= now]:
            del self._outcomes[key]


def _match(table: "OrderedDict[str, Any]", state: Any) -> Optional[str]:
    """The key of *table* equal to *state*, compared in constant time: a state is
    the only thing that admits the callback, which no dashboard credential guards."""
    if not isinstance(state, str) or not state or len(state) > 128:
        return None
    wanted = state.encode("utf-8", "replace")
    found = None
    for key in table:
        # Bytes: compare_digest raises on a non-ASCII str.
        if secrets.compare_digest(key.encode("ascii"), wanted):
            found = key
    return found
