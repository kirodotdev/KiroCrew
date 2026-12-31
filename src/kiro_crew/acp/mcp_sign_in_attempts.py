"""Which sign-in attempt each MCP server of one session is on, and which one ended connected.

A session's MCP report (:class:`kiro_crew.acp.mcp_session_report.McpSessionReport`)
holds one :class:`SignInAttempts`. Each consent link folded into the report for a
server starts an attempt, unless it repeats a link the server had; the same link is
the same attempt. An attempt ends connected (it *settles*) when its server connects
without having been connected (it waited for its sign-in, or its attempt timed out
and it failed), or when the host's own ``mcp_server_initialized`` frame names it. A
frame that names the link it settles (:data:`LINK_DIGEST`, as a mid-session
sign-in's end does) settles that link's attempt, not the newest one. The chat stamps
each Authorize card with the attempt current when its link is drawn, and a
completion closes only a card of that attempt or an older one: a newer card belongs
to a sign-in that has not ended.

Attempt ids come from one counter for the whole process, so a report that replaces
another (``McpSessionReport.hand_over``) never reuses an id a card already carries.
Names are the report's own, sanitized with
:func:`kiro_crew.acp.mcp_session_report.sanitize_sink_text`; :meth:`key` gives the
report's name for a name as a frame sent it. Two servers whose names sanitize alike
cannot be told apart, so such a name gets no attempt and its cards are matched as
they were without one.
"""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

#: Process-wide, so no two reports hand out the same attempt id.
_ATTEMPT_IDS = itertools.count(1)

#: Set on a consent frame that comes during the session's explicit sign-in of the
#: server (``kas_mcp_lazy_sign_in``). Its attempt is the explicit sign-in's kind,
#: not a mid-session one, whichever link the session handle ends up showing.
DURING_EXPLICIT_SIGN_IN = "duringExplicitSignIn"

#: Set on a success frame for the link it settles: the sha256 of that consent link.
LINK_DIGEST = "oauthLinkDigest"

#: Links remembered per server, so a success for an older one still finds its attempt.
_LINKS_KEPT = 8
#: Spellings remembered per sanitized name; two mean the name is ambiguous.
_SPELLINGS_KEPT = 2


def link_digest(url: str) -> str:
    """The digest a consent link is known by here and in ``kas_mcp_lazy_sign_in``."""
    # An equality key, never a stored credential. CodeQL's name heuristic reads the
    # ``oauthUrl`` key ("oauth") as a password; its own URL exclusion misses camelCase.
    data = url.encode("utf-8", "surrogatepass")
    return hashlib.sha256(data).hexdigest()  # lgtm[py/weak-sensitive-data-hashing]


@dataclass
class SignInAttempts:
    """The sign-in attempts of one session's MCP servers, keyed by the report's names."""

    #: Name -> (attempt id, digest of its consent link).
    current: dict[str, tuple[int, str]] = field(default_factory=dict)
    #: Name -> (the attempt that settled last, whether the host's own frame said so).
    settled: dict[str, tuple[int, bool]] = field(default_factory=dict)
    #: Attempts that started during the session's explicit sign-in of their server.
    explicit: set[int] = field(default_factory=set)
    #: Name -> link digest -> attempt id, the newest last.
    _links: dict[str, dict[str, int]] = field(default_factory=dict)
    #: Name -> digests of the exact spellings frames and the roster used for it.
    _spellings: dict[str, set[str]] = field(default_factory=dict)
    #: The names the session's array sent, whose spellings outlive the buckets.
    _roster: set[str] = field(default_factory=set)

    @staticmethod
    def key(server_name: str) -> str:
        """The report's name for *server_name* as a frame or a card carries it."""
        # Here, not at module scope: ``mcp_session_report`` imports this module.
        from kiro_crew.acp.mcp_session_report import NAME_CAP, sanitize_sink_text

        return sanitize_sink_text(str(server_name or ""), NAME_CAP)

    def ambiguous(self, name: str) -> bool:
        """Whether two servers seen here share the report's name *name*."""
        return len(self._spellings.get(name, ())) > 1

    def attempt(self, server_name: str) -> int:
        """The id of *server_name*'s current attempt, 0 when it has none."""
        name = self.key(server_name)
        entry = self.current.get(name)
        return entry[0] if entry is not None and not self.ambiguous(name) else 0

    def settled_attempt(self, server_name: str) -> tuple[int, bool] | None:
        """The attempt of *server_name* that settled last, with whether a host frame said so."""
        name = self.key(server_name)
        return None if self.ambiguous(name) else self.settled.get(name)

    def note_spelling(self, name: str, spelling: Any) -> None:
        """Record the exact name a frame or the roster used for the report's *name*."""
        if isinstance(spelling, str) and spelling:
            seen = self._spellings.setdefault(name, set())
            if len(seen) < _SPELLINGS_KEPT:
                seen.add(link_digest(spelling))

    def note_roster(self, servers: Any) -> None:
        """Record the spelling of each server a session's array names."""
        for server in servers if isinstance(servers, list) else ():
            spelling = server.get("name") if isinstance(server, dict) else None
            if isinstance(spelling, str):
                self._roster.add(self.key(spelling))
                self.note_spelling(self.key(spelling), spelling)

    def note_link(self, name: str, url: str, *, explicit: bool = False) -> bool:
        """Record a consent link for *name*. True when it started a new attempt."""
        digest = link_digest(url)
        links = self._links.setdefault(name, {})
        entry = self.current.get(name)
        if entry is not None and entry[1] == digest:
            return False
        attempt = links.pop(digest, None) or next(_ATTEMPT_IDS)
        links[digest] = attempt
        while len(links) > _LINKS_KEPT:
            links.pop(next(iter(links)))
        self.current[name] = (attempt, digest)
        if explicit:
            self.explicit.add(attempt)
        return True

    def note_connected(
        self, name: str, *, waited: bool, by_frame: bool, digest: Any = None
    ) -> bool:
        """Record that *name* connected. True when that settled an attempt.

        A status snapshot settles only a server that was not connected before it;
        the host's frame settles in any case, and a frame after a snapshot settled
        the same attempt says so again. A frame naming a link settles that link's
        attempt, and nothing when the link is unknown.
        """
        entry = self.current.get(name)
        if entry is None or not (waited or by_frame):
            return False
        attempt = entry[0]
        if by_frame and isinstance(digest, str):
            found = self._links.get(name, {}).get(digest)
            if found is None:
                return False
            attempt = found
        before = self.settled.get(name)
        if before is not None and before[0] == attempt and (before[1] or not by_frame):
            return False
        self.settled[name] = (attempt, by_frame)
        return True

    def note_frame(
        self,
        action: str,
        name: str,
        waited: bool,
        ready: Collection[str],
        awaiting: Collection[str],
        tracked: Collection[str],
        params: object = None,
    ) -> bool:
        """Record what one folded report action says of *name*'s attempt. True when it moved.

        *action* is the report's action (``mcp_oauth_request`` or
        ``mcp_server_initialized``); *waited* is whether the report did not hold
        *name* as connected before the fold; *ready*, *awaiting* and *tracked* are
        its two buckets and every name it tracks after it; *params* are a
        notification's params, None for a status snapshot's entry. A snapshot
        carries no link, so its entry for a server that asks for a sign-in records
        nothing: only a consent link starts an attempt. The link is read as the
        session handle reads it (``oauthUrl``, then ``url``).
        """
        moved = False
        if isinstance(params, dict) and name in tracked:
            self.note_spelling(name, params.get("serverName") or params.get("name"))
        if action == "mcp_oauth_request" and name in awaiting and isinstance(params, dict):
            link = params.get("oauthUrl") or params.get("url")
            if isinstance(link, str) and link:
                explicit = params.get(DURING_EXPLICIT_SIGN_IN) is True
                moved = self.note_link(name, link, explicit=explicit)
        elif action == "mcp_server_initialized" and name in ready:
            digest = params.get(LINK_DIGEST) if isinstance(params, dict) else None
            moved = self.note_connected(
                name, waited=waited, by_frame=isinstance(params, dict), digest=digest
            )
        self.keep(tracked)
        return moved

    def keep(self, names: Collection[str]) -> None:
        """Forget every server not in *names*, as the report forgets one."""
        for book in (self.current, self.settled, self._links):
            for name in [name for name in book if name not in names]:
                del book[name]
        for name in [name for name in self._spellings if name not in names]:
            if name not in self._roster:
                del self._spellings[name]
        live = {attempt for links in self._links.values() for attempt in links.values()}
        self.explicit &= live

    def clear(self) -> None:
        self.current.clear()
        self.settled.clear()
        self.explicit.clear()
        self._links.clear()
        self._spellings.clear()
        self._roster.clear()
