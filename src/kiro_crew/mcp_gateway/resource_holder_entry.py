"""A session's remote (``url``) MCP entry as the remote resource holder sees it,
and the sign-in key it is held under (resource subscriptions RFC §4.11).

Split out of :mod:`kiro_crew.mcp_gateway.resource_holder_http`, which re-exports
every name here; import them from there.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class RemoteEntry:
    """A session's ``url`` entry for one server, as its agent spec declares it."""

    url: str
    #: Empty when the holder can serve it; else why not (``transport_unsupported``).
    unsupported: str = ""
    #: The agent and work directory the entry was resolved for, so a restore can
    #: check that the session still has it before dialing out.
    agent: str = ""
    work_dir: str = ""
    #: The entry's ``headersHelper`` argv, ``()`` when it names none.
    helper: tuple[str, ...] = ()
    #: The entry declares a ``headersHelper``, runnable here or not (a string one
    #: is not on Windows), so a refusal can say why it was not run.
    helper_declared: bool = False
    #: Some of the server's tools are switched off for the session, so its
    #: subscriptions are refused ``denied`` whichever sign-in serves it (RFC §7).
    tools_denied: bool = False
    #: The session engine the entry was resolved for (it picks the spec read).
    backend: str = ""


def _is_loopback_ip(host: str) -> bool:
    """Whether *host* is an IP literal on loopback (``127.0.0.0/8``, ``::1`` in any spelling)."""
    import ipaddress

    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def classify_entry(spec: Any) -> Optional[RemoteEntry]:
    """The :class:`RemoteEntry` for an ``mcpServers`` value, ``None`` when it is not a url entry."""
    if not isinstance(spec, dict):
        return None
    url = spec.get("url")
    if not isinstance(url, str) or not url:
        return None
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:  # e.g. an IPv6 host with no closing bracket
        return RemoteEntry(url=url, unsupported="its url cannot be parsed")
    loopback = host == "localhost" or _is_loopback_ip(host)
    if spec.get("type") == "sse":
        why = "it is an SSE server; only Streamable HTTP servers can be subscribed"
    elif parts.scheme not in ("http", "https") or not host:
        why = "its url is not an http(s) url"
    elif parts.scheme == "http" and not loopback:
        why = "its url is plain http to a host that is not loopback"
    elif spec.get("headers"):
        why = "its entry sets headers, which the holder never sends"
    elif not url.isascii():
        why = "its url is not ASCII"
    else:
        why = ""
    from kiro_crew.mcp_gateway.remote_sign_in import helper_argv

    declared = spec.get("headersHelper")
    helper = helper_argv(declared) or ()
    return RemoteEntry(url=url, unsupported=why, helper=helper, helper_declared=bool(declared))


#: The prefix of a sign-in key for an edition provider's bearer.
EDITION_SIGN_IN_PREFIX = "edition:"
#: The prefix of a sign-in key for an entry's own ``headersHelper``.
HELPER_SIGN_IN_PREFIX = "helper:"


def sign_in_key(url: str, agent: str = "", work_dir: str = "", helper: tuple[str, ...] = ()) -> str:
    """What identifies the sign-in a holder presents on *url*: links, readers and
    pins are keyed by it, so two sign-ins never share a link.

    ``edition:<name>`` when an edition provider serves *url*. Else, for an entry with a
    ``headersHelper``, a digest of the helper's argv with the agent and checkout it
    runs for (``helper:<digest>``): entries with different helpers, or one helper
    for different owners, never share. Empty when neither: nothing to present.
    """
    from kiro_crew.mcp_gateway.remote_sign_in import provider_for

    # A lookup that fails raises: the caller retries, never falls back to the helper.
    provider = provider_for(url)
    if provider is not None:
        # Tagged by source: no provider name can make the helper mint instead.
        return EDITION_SIGN_IN_PREFIX + provider.name
    if not helper:
        return ""
    parts = "\x00".join((agent, work_dir, *helper))
    # surrogateescape: a checkout or argument that is not UTF-8 (a POSIX byte path)
    # still names one sign-in; a UTF-8 one digests as before.
    digest = hashlib.sha256(parts.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    return HELPER_SIGN_IN_PREFIX + digest


def entry_sign_in(entry: RemoteEntry) -> str:
    """:func:`sign_in_key` for a session's resolved url *entry*."""
    return sign_in_key(entry.url, entry.agent, entry.work_dir, entry.helper)
