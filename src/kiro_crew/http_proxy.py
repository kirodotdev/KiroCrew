"""Explicit HTTP proxy selection without HTTP-client credential discovery."""

from __future__ import annotations

import os
import urllib.parse
import urllib.request

_PROXY_ENV_VARS = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "ALL_PROXY",
    "https_proxy",
    "http_proxy",
    "all_proxy",
)


def env_or_system_proxy() -> str | None:
    """Return a channel client's outbound proxy, or ``None`` to connect directly.

    The first set proxy variable wins; with none set, fall back to the OS proxy
    settings (the Windows registry, macOS System Settings) that ``urllib`` reads.
    Per-request ``NO_PROXY`` bypass stays with :func:`proxy_for_url`.
    """
    for var in _PROXY_ENV_VARS:
        val = os.environ.get(var)
        if val:
            return val
    proxies = _system_proxies()
    return proxies.get("https") or proxies.get("http") or None


def _system_proxies() -> dict[str, str]:
    """The OS proxy settings alone, ``{}`` on a platform that has none.

    Not ``getproxies()``: it returns the environment mapping whenever that is
    non-empty, so a lone ``NO_PROXY`` would hide the OS proxy.
    """
    reader = getattr(urllib.request, "getproxies_registry", None) or getattr(
        urllib.request, "getproxies_macosx_sysconf", None
    )
    return dict(reader()) if reader else {}


def resolve_proxy(url: str) -> str | None:
    """Select HTTPS then HTTP proxy, respecting the destination host's bypass list.

    Read environment and OS settings on each call. Passing the result explicitly
    lets HTTP clients keep their environment-driven netrc credential lookup off.
    """
    proxies = urllib.request.getproxies()
    proxy = proxies.get("https") or proxies.get("http")
    if not proxy:
        return None
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    # A bypass entry may name the bare host or ``host:port``, as Socket Mode checks.
    if urllib.request.proxy_bypass(host) or urllib.request.proxy_bypass(f"{host}:{port}"):
        return None
    return proxy


def proxy_for_url(proxy: str | None, url: str) -> str | None:
    """Return *proxy* for *url*, or ``None`` when ``NO_PROXY`` lists its host.

    Reads only the environment's bypass list, never OS proxy settings, so it is
    cheap enough to call per request on the event loop.
    """
    if not proxy:
        return None
    try:
        parsed = urllib.parse.urlparse(url)
        port = parsed.port
    except ValueError:
        return proxy
    host = parsed.hostname or ""
    if not host:
        return proxy
    if port is None:
        port = 443 if parsed.scheme in ("https", "wss") else 80
    # ``host:port`` matches an entry naming the bare host or that exact port.
    if urllib.request.proxy_bypass_environment(f"{host}:{port}"):  # type: ignore[attr-defined]
        return None
    return proxy
