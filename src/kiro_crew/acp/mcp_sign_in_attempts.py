"""Which sign-in attempt each MCP server of one session is on, and which one ended connected.

A session's MCP report (:class:`kiro_crew.acp.mcp_session_report.McpSessionReport`)
holds one :class:`SignInAttempts`. Each consent link folded into the report for a
server starts an attempt, unless it repeats the link the server's attempt already
has; the same link is the same attempt. An attempt ends connected (it *settles*)
when its server moves from waiting for a sign-in to connected, or when the host's
own ``mcp_server_initialized`` frame names it. The chat stamps each Authorize card
with the attempt current when its link is drawn, and a completion closes only a
card of that attempt or an older one: a newer card belongs to a sign-in that has
not ended.

Attempt ids come from one counter for the whole process, so a report that replaces
another (``McpSessionReport.hand_over``) never reuses an id a card already carries.
Names are the report's own, sanitized with
:func:`kiro_crew.acp.mcp_session_report.sanitize_sink_text`; :meth:`key` gives the
report's name for a name as a frame sent it.
"""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Collection
from dataclasses import dataclass, field

#: Process-wide, so no two reports hand out the same attempt id.
_ATTEMPT_IDS = itertools.count(1)

#: Set on a consent frame that comes during the session's explicit sign-in of the
#: server (``kas_mcp_lazy_sign_in``). The session handle keeps the link it already
#: shows for that sign-in, so this one starts no attempt; drawn before that link,
#: it is a card of the explicit sign-in's attempt.
KEEPS_SHOWN_LINK = "keepsShownLink"


@dataclass
class SignInAttempts:
    """The sign-in attempts of one session's MCP servers, keyed by the report's names."""

    #: Name -> (attempt id, sha256 of its consent link).
    current: dict[str, tuple[int, str]] = field(default_factory=dict)
    #: Name -> (the attempt that settled last, whether the host's own frame said so).
    settled: dict[str, tuple[int, bool]] = field(default_factory=dict)

    @staticmethod
    def key(server_name: str) -> str:
        """The report's name for *server_name* as a frame or a card carries it."""
        # Here, not at module scope: ``mcp_session_report`` imports this module.
        from kiro_crew.acp.mcp_session_report import NAME_CAP, sanitize_sink_text

        return sanitize_sink_text(str(server_name or ""), NAME_CAP)

    def attempt(self, server_name: str) -> int:
        """The id of *server_name*'s current attempt, 0 when it has none."""
        entry = self.current.get(self.key(server_name))
        return entry[0] if entry is not None else 0

    def settled_attempt(self, server_name: str) -> tuple[int, bool] | None:
        """The attempt of *server_name* that settled last, with whether a host frame said so."""
        return self.settled.get(self.key(server_name))

    def note_link(self, name: str, url: str) -> bool:
        """Record a consent link for *name*. True when it started a new attempt."""
        digest = hashlib.sha256(url.encode("utf-8", "surrogatepass")).hexdigest()
        entry = self.current.get(name)
        if entry is not None and entry[1] == digest:
            return False
        self.current[name] = (next(_ATTEMPT_IDS), digest)
        return True

    def note_connected(self, name: str, *, waited: bool, by_frame: bool) -> bool:
        """Record that *name* connected. True when that settled its current attempt.

        A status snapshot settles only a server that was not connected before it
        (it waited for its sign-in, or its attempt timed out and it failed); the
        host's frame settles the attempt in any case, and a frame after a snapshot
        settled the same attempt says so again.
        """
        entry = self.current.get(name)
        if entry is None or not (waited or by_frame):
            return False
        before = self.settled.get(name)
        if before is not None and before[0] == entry[0] and (before[1] or not by_frame):
            return False
        self.settled[name] = (entry[0], by_frame)
        return True

    def note_frame(
        self,
        action: str,
        name: str,
        waited: bool,
        ready: Collection[str],
        awaiting: Collection[str],
        params: object = None,
    ) -> bool:
        """Record what one folded report action says of *name*'s attempt. True when it moved.

        *action* is the report's action (``mcp_oauth_request`` or
        ``mcp_server_initialized``); *waited* is whether the report did not hold
        *name* as connected before the fold, *ready* and *awaiting* its two
        buckets after it; *params* are a notification's params, None for a status
        snapshot's entry. A snapshot carries no link, so its entry for a server
        that asks for a sign-in records nothing: only a consent link starts an
        attempt.
        """
        by_frame = isinstance(params, dict)
        if action == "mcp_oauth_request" and name in awaiting and isinstance(params, dict):
            if params.get(KEEPS_SHOWN_LINK) is True:
                return False
            link = params.get("oauthUrl")
            return isinstance(link, str) and bool(link) and self.note_link(name, link)
        if action == "mcp_server_initialized" and name in ready:
            return self.note_connected(name, waited=waited, by_frame=by_frame)
        return False

    def keep(self, names: Collection[str]) -> None:
        """Forget every server not in *names*, as the report forgets one."""
        for book in (self.current, self.settled):
            for name in [name for name in book if name not in names]:
                del book[name]

    def clear(self) -> None:
        self.current.clear()
        self.settled.clear()
