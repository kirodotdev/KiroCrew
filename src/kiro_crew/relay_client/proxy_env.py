"""The proxy rule every outbound relay dial follows, read from the environment only.

Kept apart from :mod:`~kiro_crew.relay_client.connection` so a caller outside
the relay client (the browser relay origin in ``apps/app_web_origin.py``, which
the tool-approval hook's import chain reaches) gets the rule without importing
the connection's ingress and access-token modules, and with them ``cryptography``.
"""

from __future__ import annotations

import urllib.request
from typing import Optional
from urllib.parse import urlsplit

from kiro_crew.relay_client.protocol import is_loopback_host

_PROXY_SCHEME = {"wss": "https", "ws": "http", "https": "https", "http": "http"}


def env_proxy_for(url: str) -> Optional[str]:
    """The proxy the environment names for *url*, or ``None`` to dial directly.

    Reads only the proxy environment variables: ``HTTPS_PROXY`` for the relay's
    ``wss://`` and the lease service's ``https://``, ``HTTP_PROXY`` for a
    ``ws://`` one, ``ALL_PROXY`` when that one is unset, and ``NO_PROXY``. Never netrc, so no stored password can reach the
    relay, and never the operating system's proxy settings: on macOS reading
    those can block on a DNS lookup, and this runs on the event loop. So a proxy
    set only in macOS System Settings is not used. A loopback relay, which only
    a local test runs, is never proxied.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if not host or is_loopback_host(host):
        return None
    # The stdlib's environment-only NO_PROXY check, which typeshed doesn't list.
    if urllib.request.proxy_bypass_environment(host):  # type: ignore[attr-defined]
        return None
    proxies = urllib.request.getproxies_environment()
    proxy = proxies.get(_PROXY_SCHEME.get(parts.scheme, "")) or proxies.get("all")
    return proxy or None
