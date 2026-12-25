"""Ask an edition to answer the browser's own step at its sign-in service.

When the background signer cannot sign a site, the tab's request goes on to the
edition's sign-in host and the browser signs in there by itself. The sign-in service
often sends it on, by its own server redirect, to a second sign-in host (an identity
provider's authorize step), which the browser can finish only with a session that
host accepts. An edition that can answer that step out of band has the OPTIONAL
provider method :data:`HOP_METHOD`, read with ``getattr``:
``sign_in_hop(hop_url) -> str | None``. It gets the URL of that one step and answers
the URL the step would redirect to (the callback, on the sign-in service or the site), or
``None`` when it cannot. The tab is then sent there, and the browser finishes the
rest itself: the service's own answer, a form it posts to the site, the site's
cookies on whatever domain the site sets them.

What is accepted (:func:`callback`): an ``https`` URL of printable ASCII with no
space and no user name, at most
:data:`CALLBACK_MAX_CHARS` long, whose host is one the guard allows for that tab. For
a step a sign-in host's own redirect named: an edition sign-in host, a host whose own
redirect the tab's current chain came through, the page it showed before or a host
its op asked for. For a step the site sent the tab to itself (its own redirect, or its
page's script), only that site. The caller's URL gate is read on it too. Anything
else, a provider that raises, or one that does not answer within
``budgets.SIGN_IN_PROVIDER_S``, is no answer, and the step goes on as before. The
callback is never logged: it carries a one-time value.

**A page's own request.** A page's script may ask a sign-in host for its result
itself, with a ``fetch`` or XHR ``GET`` that the browser's own session would answer.
An edition with the second OPTIONAL method :data:`FETCH_METHOD`,
``sign_in_fetch(url, origin) -> str | None``, may answer it: it gets that URL and the
page's origin, and returns the body the sign-in host would have answered that page
with, or ``None``. It is asked only for a URL whose one ``redirect_uri`` is ``https``
on that origin's own host (:func:`issued_to`), and it must answer only a result issued
to that host, so a page gets nothing its own session would not have given it. The
request is then answered ``200`` with that body (:func:`body`: printable ASCII, at
most :data:`CALLBACK_MAX_CHARS`), readable only by that origin. Never logged.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

from kiro_crew.browser_harness.budgets import SIGN_IN_PROVIDER_S
from kiro_crew.browser_harness.sign_in_urls import _as_sent, host_of, origin_of

logger = logging.getLogger(__name__)

#: The optional provider method, read with ``getattr``.
HOP_METHOD = "sign_in_hop"
#: ``via`` on the audit row and the op's ``sign_in`` block of a step it answered.
VIA_HOP = "hop"
#: The second optional provider method, read with ``getattr``: the body a sign-in
#: host would answer a page's own ``fetch`` or XHR ``GET`` of a URL with.
FETCH_METHOD = "sign_in_fetch"
#: ``via`` on the audit row of a page's request it answered.
VIA_FETCH = "hop_fetch"
#: The longest callback accepted: a one-time token in a URL, bounded so a provider
#: cannot hand the browser an unbounded string. A longer one is refused whole.
CALLBACK_MAX_CHARS = 16384


def offered(provider: Any) -> bool:
    """Whether *provider* has the optional method."""
    return callable(getattr(provider, HOP_METHOD, None))


def callback(answer: Any, hosts: Sequence[str]) -> str | None:
    """*answer* when it is a callback the browser may be sent to, else ``None``."""
    if not isinstance(answer, str) or not answer or len(answer) > CALLBACK_MAX_CHARS:
        return None
    if any(not "!" <= ch <= "~" for ch in answer):
        return None  # a space, control or non-ASCII character: not a header value as sent
    if not origin_of(answer) or not _as_sent(answer) or host_of(answer) not in hosts:
        return None
    return answer


def fetch_offered(provider: Any) -> bool:
    """Whether *provider* has the optional :data:`FETCH_METHOD`."""
    return callable(getattr(provider, FETCH_METHOD, None))


def issued_to(url: str, origin: str) -> bool:
    """Whether *url* carries exactly one ``redirect_uri``, an ``https`` URL with no
    user name on *origin*'s own host: the page asks for a result issued to itself."""
    try:
        values = parse_qs(urlsplit(url).query).get("redirect_uri", [])
        if len(values) != 1:
            return False
        parts = urlsplit(values[0])
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username or port not in (None, 443):
        return False
    host = (parts.hostname or "").lower()
    return bool(host) and host == host_of(origin)


def body(answer: Any) -> str | None:
    """*answer* when it is a body the page's request may be answered with: printable
    ASCII with no space, at most :data:`CALLBACK_MAX_CHARS` long; else ``None``."""
    if not isinstance(answer, str) or not answer or len(answer) > CALLBACK_MAX_CHARS:
        return None
    return answer if all("!" <= ch <= "~" for ch in answer) else None


async def ask_fetch(provider: Any, url: str, origin: str) -> str | None:
    """The provider's answer to the page at *origin*'s own ``GET`` of *url* on a
    sign-in host, checked by :func:`body`, or ``None``."""
    method = getattr(provider, FETCH_METHOD, None)
    if not callable(method):
        return None
    try:
        answer = await asyncio.wait_for(asyncio.to_thread(method, url, origin), SIGN_IN_PROVIDER_S)
    except asyncio.TimeoutError:
        logger.info("browser sign-in: the page's sign-in request was not answered in time")
        return None
    except Exception as exc:  # noqa: BLE001 - its text could carry a secret; the type only
        logger.warning(
            "browser sign-in: the page's sign-in request failed (%s)", type(exc).__name__
        )
        return None
    return body(answer)


async def ask(provider: Any, hop_url: str, hosts: Sequence[str]) -> str | None:
    """The provider's callback for *hop_url*, checked by :func:`callback`, or ``None``."""
    method = getattr(provider, HOP_METHOD, None)
    if not callable(method):
        return None
    try:
        answer = await asyncio.wait_for(asyncio.to_thread(method, hop_url), SIGN_IN_PROVIDER_S)
    except asyncio.TimeoutError:
        logger.info("browser sign-in: the sign-in step was not answered in time")
        return None
    except Exception as exc:  # noqa: BLE001 - its text could carry a secret; the type only
        logger.warning("browser sign-in: the sign-in step failed (%s)", type(exc).__name__)
        return None
    return callback(answer, hosts)


__all__ = [
    "CALLBACK_MAX_CHARS",
    "FETCH_METHOD",
    "HOP_METHOD",
    "VIA_FETCH",
    "VIA_HOP",
    "ask",
    "ask_fetch",
    "body",
    "callback",
    "fetch_offered",
    "issued_to",
    "offered",
]
