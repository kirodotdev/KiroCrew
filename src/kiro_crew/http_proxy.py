"""Explicit HTTP proxy selection without HTTP-client credential discovery."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

#: The environment keys the HTTP clients read, before stdlib normalization.
_PROXY_ENV_VARS = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "ALL_PROXY",
    "https_proxy",
    "http_proxy",
    "all_proxy",
)
#: The normalized keys returned by ``getproxies_environment``.
HTTP_PROXY_KEYS = ("https", "http", "all")
_USABLE_PROXY_SCHEMES = frozenset({"http", "https"})
#: The current user's Windows proxy settings; ``AutoConfigURL`` names a setup (PAC) script.
_INTERNET_SETTINGS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
#: The macOS configuration-store tool, by absolute path so no ``PATH`` entry answers for it.
_SCUTIL = "/usr/sbin/scutil"
_SCUTIL_TIMEOUT_SECS = 2.0
_PAC_NOTICE_TASK: asyncio.Task[None] | None = None  # process-cache-ok: notice task ref, never read


class ProxyUnavailable(aiohttp.ClientError):
    """A configured proxy cannot be used by the HTTP clients.

    The message names the configured route so an operator can fix it, but keeps
    only its scheme, host and port. The raw value and its userinfo are never
    retained on the exception.
    """

    def __init__(self, proxy: str) -> None:
        redacted = "<unparseable proxy>"
        scheme_sep = proxy.find("://")
        authority_start = scheme_sep + 3 if scheme_sep >= 0 else 0
        last_at = proxy.rfind("@")
        ambiguous_userinfo = last_at >= authority_start and any(
            marker in proxy[authority_start:last_at] for marker in ("#", "?", "/")
        )
        if not ambiguous_userinfo:
            try:
                parsed = urllib.parse.urlsplit(proxy)
                host = parsed.hostname or ""
                port = parsed.port  # validate the lazy port parser
                if parsed.geturl() == proxy and host:
                    netloc = f"[{host}]" if ":" in host else host
                    if port is not None:
                        netloc = f"{netloc}:{port}"
                    redacted = f"{parsed.scheme}://{netloc}" if parsed.scheme else netloc
            except ValueError:
                pass
        super().__init__(
            f"Proxy configured but the HTTP clients cannot use it: {redacted}; "
            "set an HTTP or HTTPS proxy"
        )


def env_or_system_proxy() -> str | None:
    """Return a channel startup proxy with main's first-set precedence.

    Channel clients know each request destination, so they apply its bypass and
    validate the chosen scheme in :func:`proxy_for_url`. Startup only preserves
    main's upper-then-lower environment order, then its HTTPS/HTTP OS fallback.
    """
    configured = _channel_environment_proxy()
    if configured is not None:
        return configured
    return _channel_system_proxy()


def _channel_environment_proxy() -> str | None:
    """First non-empty channel proxy variable, in main's documented order."""
    for name in _PROXY_ENV_VARS:
        value = os.environ.get(name)
        if value:
            return value
    return None


def _channel_system_proxy() -> str | None:
    """Main's HTTPS-then-HTTP channel pick from OS settings only."""
    proxies = _system_proxies()
    return proxies.get("https") or proxies.get("http") or None


def names_proxy(env: dict[str, str]) -> bool:
    """Whether the environment snapshot *env* sets a ``*_proxy`` variable besides ``NO_PROXY``.

    ``NO_PROXY`` (the ``no`` key) lists hosts to reach directly and names no route,
    so an environment holding only it leaves the route to the OS settings, as an
    empty one does and as :func:`env_or_system_proxy` does.
    """
    return any(key != "no" for key in env)


def _pick(env: dict[str, str], *, for_aiohttp: bool = True) -> str | None:
    """Select from an environment snapshot, else the OS settings.

    The OS is read when the environment sets no proxy variable besides
    ``NO_PROXY``, so a lone ``NO_PROXY`` does not hide the OS route
    (``urllib.request.getproxies()`` would return the environment mapping and
    stop there).
    """
    if names_proxy(env):
        return usable_proxy(env, HTTP_PROXY_KEYS, schemeless=True, for_aiohttp=for_aiohttp)
    return usable_proxy(_system_proxies(), configured_keys=("socks",))


def _system_proxies() -> dict[str, str]:
    """Return OS proxy settings alone, or ``{}`` on a platform with none."""
    reader = _os_reader()
    return dict(reader()) if reader else {}


def resolve_proxy(url: str, *, for_aiohttp: bool = True) -> str | None:
    """Resolve a usable proxy for *url*, respecting its environment and OS bypass.

    *for_aiohttp* is ``False`` only for a caller that hands the value to another
    client (httpx, awscrt), which reads a schemeless ``user:pw@host:port`` as an
    HTTP proxy. aiohttp rejects one with an error that repeats it, password
    included, so for aiohttp it is refused with the redacted ``ProxyUnavailable``.

    Nothing configured returns before the bypass list is read. A bypassed
    destination stays direct even when the configured route is unusable.
    """
    env = proxy_environment()
    try:
        proxy = _pick(env, for_aiohttp=for_aiohttp)
    except ProxyUnavailable:
        if is_bypassed(url, env):
            return None
        raise
    if proxy is None or is_bypassed(url, env):
        return None
    return proxy


def usable_proxy(
    proxies: dict[str, str],
    keys: tuple[str, ...] = ("https", "http"),
    *,
    schemeless: bool = False,
    configured_keys: tuple[str, ...] = (),
    for_aiohttp: bool = True,
) -> str | None:
    """Return the first usable entry, direct only when no proxy is configured.

    All entries under *keys* are considered before refusal, so an unsupported
    HTTPS entry does not shadow a usable HTTP entry. *configured_keys* names OS
    settings (notably ``socks``) that also prove the operator configured a
    route. A schemeless ``host:port`` environment value remains accepted as
    before; one carrying userinfo (``user:pw@host:port``) is refused when
    *for_aiohttp*, because aiohttp rejects it with an error that repeats it.
    """
    usable = usable_entry(proxies, keys, schemeless=schemeless, for_aiohttp=for_aiohttp)
    if usable is not None:
        return usable
    configured = next(
        (proxies.get(key) for key in (*keys, *configured_keys) if proxies.get(key)),
        None,
    )
    if configured is not None:
        raise ProxyUnavailable(configured)
    return None


def usable_entry(
    proxies: dict[str, str],
    keys: tuple[str, ...] = ("https", "http"),
    *,
    schemeless: bool = False,
    for_aiohttp: bool = True,
) -> str | None:
    """Return the first HTTP(S) entry under *keys*, without side effects."""
    for proxy in (proxies.get(key) for key in keys):
        if not proxy:
            continue
        url = proxy
        if schemeless and "://" not in proxy:
            # aiohttp raises InvalidURL quoting a schemeless value whole, password
            # included, so for aiohttp one with userinfo is unusable, not passed on.
            if for_aiohttp and "@" in proxy:
                continue
            # aiohttp needs an absolute proxy URL even for a bare host:port.
            url = f"http://{proxy}"
        if _scheme(url) in _USABLE_PROXY_SCHEMES:
            return url if for_aiohttp else proxy
    return None


def proxy_environment() -> dict[str, str]:
    """Return the ``*_proxy`` environment snapshot the loop owns."""
    return urllib.request.getproxies_environment()


def _os_reader() -> Callable[[], dict[str, str]] | None:
    """Return the Windows or macOS system-proxy reader, if this platform has one."""
    return getattr(urllib.request, "getproxies_registry", None) or getattr(
        urllib.request, "getproxies_macosx_sysconf", None
    )


def pac_only_notice(program: str) -> str:
    """Why *program* connects directly and what to set, or ``""`` when it does not apply.

    It applies when the Windows or macOS proxy is set only by a setup (PAC) script:
    the settings readers return only a static proxy and nothing here runs a PAC
    script, so with no proxy variable set such a host connects directly. On macOS
    this runs ``scutil``, so an async caller runs it in a thread.
    """
    if sys.platform not in ("win32", "darwin"):
        return ""
    if names_proxy(proxy_environment()) or _system_proxies():
        return ""
    windows = sys.platform == "win32"
    if not (_pac_script_url() if windows else _macos_pac_script_url()):
        return ""
    return (
        f"{'Windows' if windows else 'macOS'} proxy: only a setup script (PAC) is set, "
        f"which {program} cannot run, so it connects directly; if this network needs a "
        "proxy, set HTTPS_PROXY to the proxy the script returns and NO_PROXY to the "
        "hosts it sends direct"
    )


def warn_pac_only_proxy() -> None:
    """Log :func:`pac_only_notice` for the gateway as one warning, when it applies."""
    notice = pac_only_notice("the gateway")
    if notice:
        logger.warning("%s", notice)


def _pac_script_url() -> str:
    """The current user's ``AutoConfigURL``, or ``""`` when none is set."""
    # Typed ``Any``: mypy runs with ``--platform linux``, where ``winreg``'s
    # attributes are absent (the shape ``browser_harness.discover`` uses).
    import winreg as _winreg

    winreg: Any = _winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS_KEY) as key:
            return str(winreg.QueryValueEx(key, "AutoConfigURL")[0])
    except OSError:
        return ""


def _macos_pac_script_url() -> str:
    """The enabled ``ProxyAutoConfigURLString`` that ``scutil --proxy`` prints, or ``""``.

    Only top-level keys count, the global settings the static reader also reads;
    a nested dictionary (``__SCOPED__``) holds one interface's settings.
    """
    try:
        done = subprocess.run(
            [_SCUTIL, "--proxy"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_SCUTIL_TIMEOUT_SECS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    settings: dict[str, str] = {}
    depth = 0
    for line in done.stdout.splitlines():
        entry = line.strip()
        if entry.startswith("}"):
            depth -= 1
        elif depth == 1:
            key, _, value = entry.partition(" : ")
            settings[key] = value
        if entry.endswith("{"):
            depth += 1
    if settings.get("ProxyAutoConfigEnable") != "1":
        return ""
    return settings.get("ProxyAutoConfigURLString", "")


def start_pac_proxy_notice() -> None:
    """Schedule the notice in the background so it never delays gateway readiness."""
    global _PAC_NOTICE_TASK

    async def _run() -> None:
        try:
            await asyncio.to_thread(warn_pac_only_proxy)
        except Exception:
            logger.debug("PAC proxy notice failed", exc_info=True)

    _PAC_NOTICE_TASK = asyncio.create_task(_run(), name="pac-proxy-notice")


def _scheme(proxy: str) -> str:
    """The proxy URL's scheme, or ``""`` when it names no host or a malformed port."""
    try:
        parsed = urllib.parse.urlsplit(proxy)
        parsed.port  # validate the lazy port parser too
    except ValueError:
        return ""
    return parsed.scheme.lower() if parsed.hostname else ""


def is_bypassed(url: str, env: dict[str, str]) -> bool:
    """Whether the environment or OS bypass names *url*'s host and port.

    *env* is the caller's :func:`proxy_environment` snapshot.
    ``urllib.request.proxy_bypass`` reads the environment's ``NO_PROXY`` when any
    ``*_proxy`` variable is set and the Windows or macOS bypass list otherwise.
    When *env* holds only ``NO_PROXY``, the route is the OS's, so the OS bypass
    list applies beside ``NO_PROXY``.
    """
    checks: list[Callable[[str], bool]] = [urllib.request.proxy_bypass]
    os_bypass = _os_bypass()
    if env and os_bypass is not None and not names_proxy(env):
        checks.append(os_bypass)
    return _host_matches(url, checks)


def _os_bypass() -> Callable[[str], bool] | None:
    """Return the Windows or macOS bypass-list check, if this platform has one."""
    return getattr(urllib.request, "proxy_bypass_registry", None) or getattr(
        urllib.request, "proxy_bypass_macosx_sysconf", None
    )


def _host_matches(url: str, checks: list[Callable[[str], bool]]) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or ""
    except ValueError:
        return False
    if not host:
        return False
    default_port = 443 if parsed.scheme in ("https", "wss") else 80
    try:
        port = parsed.port or default_port
    except ValueError:
        port = default_port
    return any(check(candidate) for check in checks for candidate in (host, f"{host}:{port}"))


def proxy_for_url(proxy: str | None, url: str) -> str | None:
    """Return *proxy* for *url*, or direct when its environment bypass matches."""
    if proxy is None:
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
    if urllib.request.proxy_bypass_environment(f"{host}:{port}"):  # type: ignore[attr-defined]
        return None
    return usable_proxy({"proxy": proxy}, ("proxy",), schemeless=True)
