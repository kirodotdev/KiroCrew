"""What the gateway's own listener and its request barriers are set to.

The addresses, limits and waits of the listener, the size limits of a request, and the
values the deny-audit, CSRF and audit layers read. Pure data:
``kiro_crew.dashboard.server`` and ``kiro_crew.dashboard.first_stage`` import every name
here and are the only modules that do, so each one's binding is the one its copy of the
listener and barrier owners reads and the one a test rebinds.
"""

from __future__ import annotations

# 60 MB: covers a 50 MB BUFFERED upload + multipart overhead. NOT a ceiling on every
# upload: aiohttp enforces this in Request.read()/.post(), not on the streaming
# multipart() reader, so the video path in handlers/files.py streams past it under its own
# _MAX_VIDEO_UPLOAD_BYTES (pinned by test_streaming_bypasses_the_app_client_max_size).
# Reading this number as a global request cap is the false invariant to avoid.
# Both applications of a staged start have it: a connection keeps the limit it opened with.
_CLIENT_MAX_SIZE = 60 * 1024 * 1024

# Max size of a single incoming HTTP header field, raised from aiohttp's
# 8190-byte default. Browser cookies are not port-isolated (RFC 6265), so on
# 127.0.0.1 the per-port mc_token_<port>/mc_refresh_<port> cookies of every
# gateway instance pile up in one shared Cookie header. At the 8190 default
# that header crosses the limit after ~16 ports and aiohttp's C parser rejects
# the request with 400 LineTooLong BEFORE any handler runs — so the request
# that would prune the jar can never execute. This headroom lets an oversized
# request reach the handler, which then expires the other-port cookies (see
# refresh_tokens.foreign_port_cookies) so the jar self-trims. 32 KiB stays well
# under a DoS-relevant size while covering ~60 accumulated ports plus other
# request headers.
_MAX_HEADER_FIELD_SIZE = 32 * 1024


# Windows TcpTimedWaitDelay default: remnant connections from the previous
# generation pin the port for up to 4 minutes, during which an exclusive
# (SO_EXCLUSIVEADDRUSE) bind is refused. The reservation ladder stretches to
# this budget ONLY on Windows and ONLY when the reclaim probe found no live
# holder — see _reserve_dashboard_port.
_TIME_WAIT_BUDGET_SECS = 240

# Winsock's WSAEACCES, the ``winerror`` of a bind Windows refuses: an excluded
# port range, or a holder whose bind bars ours. See _is_windows_port_refusal.
_WSAEACCES = 10013


SECONDARY_LOOPBACK_FOR = {
    "127.0.0.1": "::1",
    "::1": "127.0.0.1",
    "0.0.0.0": "::1",
    "::": "127.0.0.1",
}

#: Hostnames that name a SET of loopback listeners rather than one, so reaching
#: them can land on either family. The client side keeps the same list
#: (``AMBIGUOUS_LOOPBACK_NAMES`` in ``website/electron/local-token.js``), because
#: both sides answer the same question: may a credential be sent to this host?
AMBIGUOUS_LOOPBACK_HOSTS = frozenset({"localhost", "kirocrew.localhost"})


#: Statuses the deny-audit boundary treats as a permission decision. Deliberately
#: not "any 4xx": a 404 from routing and a 302 from host canonicalization are
#: outcomes, not refusals. Nothing raises 401 today (``token_auth_middleware``
#: RETURNS its 401/403 and audits each itself), but a barrier that raises one is
#: the same class of event as a raised 403, so it is covered by position too.
_PRE_AUDIT_DENY_STATUSES = frozenset({401, 403})


#: Suffix appended to an audited identity that reached the gateway THROUGH a
#: proxy rather than from the client itself. ``<name>_via_proxy`` means a
#: forwarder presented it.
#:
#: Read provenance from ``metadata["forwarded"]`` (``True`` / ``False``), not
#: from this suffix. Every ``api_access`` row written while a request is being
#: served records it: the auth and audit layers pass it explicitly, and a
#: handler's own row takes the verdict the deny-audit boundary binds for the
#: request (``kiro_crew.sel_request_provenance``). It means the same thing
#: whichever of them wrote the row. A row with no ``forwarded`` key has no
#: provenance recorded (one written outside any request, or by a background task
#: after its request ended), which is never "made directly". The suffix is kept,
#: unchanged, so existing readers and queries keyed on it keep matching.
_VIA_PROXY_SUFFIX = "_via_proxy"


#: Methods the CSRF barrier skips. A safe method does not mutate state, and
#: GET-based exfiltration is covered by the Host barrier above, which runs on
#: every method.
_CSRF_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
