"""Explicit HTTP proxy selection without HTTP-client credential discovery."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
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


#: What :func:`proxy_label` says of a value it cannot take a host from.
_UNPARSEABLE_PROXY = "<unparseable proxy>"


def proxy_label(proxy: str) -> str:
    """*proxy* as its scheme, host and port alone: what an error text or a log may show."""
    scheme_sep = proxy.find("://")
    authority_start = scheme_sep + 3 if scheme_sep >= 0 else 0
    last_at = proxy.rfind("@")
    if last_at >= authority_start and any(
        marker in proxy[authority_start:last_at] for marker in ("#", "?", "/")
    ):
        return _UNPARSEABLE_PROXY  # where the user name ends is not certain
    try:
        parsed = urllib.parse.urlsplit(proxy)
        host = parsed.hostname or ""
        port = parsed.port  # validate the lazy port parser
    except ValueError:
        return _UNPARSEABLE_PROXY
    if parsed.geturl() != proxy or not host:
        return _UNPARSEABLE_PROXY
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return f"{parsed.scheme}://{netloc}" if parsed.scheme else netloc


class ProxyUnavailable(aiohttp.ClientError):
    """A configured proxy cannot be used by the HTTP clients.

    The message names the configured route so an operator can fix it, but keeps
    only its scheme, host and port. The raw value and its userinfo are never
    retained on the exception. ``proxy`` is that route, ``""`` when it cannot be parsed.
    """

    def __init__(self, proxy: str) -> None:
        redacted = proxy_label(proxy)
        self.proxy = "" if redacted == _UNPARSEABLE_PROXY else redacted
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


@dataclass(frozen=True)
class OsBypassRules:
    """Immutable snapshot of the OS proxy bypass list, matched without I/O or DNS."""

    patterns: tuple[str, ...] = ()
    exclude_simple: bool = False


class _SystemProxy(str):
    """OS-sourced proxy URL carrying the bypass list captured off the event loop."""

    os_bypass: OsBypassRules

    def __new__(cls, value: str, os_bypass: OsBypassRules) -> _SystemProxy:
        obj = super().__new__(cls, value)
        obj.os_bypass = os_bypass
        return obj


def _channel_system_proxy() -> str | None:
    """Main's HTTPS-then-HTTP channel pick from OS settings only.

    Reads the OS bypass list in the same off-loop call and attaches it to the
    returned URL so :func:`proxy_for_url` can match it in pure Python on the
    event loop without registry/SystemConfiguration reads or DNS lookups.
    """
    proxies = _system_proxies()
    proxy = proxies.get("https") or proxies.get("http") or None
    if proxy is None:
        return None
    rules = _read_os_bypass_rules()
    if rules.patterns or rules.exclude_simple:
        return _SystemProxy(proxy, rules)
    return proxy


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


def with_proxy_scheme(env: Mapping[str, str]) -> dict[str, str]:
    """The proxy variables of *env* written ``host:port``, each with ``http://`` in front.

    For a child whose client takes the target's scheme for such a value: it then speaks
    TLS to a plain HTTP proxy and hangs. ``http`` is how :func:`usable_entry` and curl read
    the form. A value that has a scheme, or names no host, is left out, as is ``NO_PROXY``.
    """
    return {
        name: f"http://{value}"
        for name, value in env.items()
        if name.upper() in _PROXY_ENV_VARS and "://" not in value and _scheme(f"http://{value}")
    }


def child_proxy(env: Mapping[str, str]) -> tuple[str, list[dict[str, Any]]] | None:
    """The proxy a child started with *env* should use, and the hosts it reaches directly.

    The choice is :func:`resolve_proxy`'s (the environment, else the OS settings), made
    from the child's own environment, which can differ from this process's. ``None`` when
    no HTTP or HTTPS proxy is configured. Each bypass entry is a :func:`_bypass_rule`, for
    a program that cannot call :func:`is_bypassed`. Blocking (reads the OS settings).
    """
    named: dict[str, str] = {}
    for lower_case in (False, True):  # the lower-case spelling wins, as in the stdlib
        for name, value in env.items():
            if not name.lower().endswith("_proxy") or (lower_case and not name.endswith("_proxy")):
                continue
            key = name.lower()[: -len("_proxy")]
            if value:
                named[key] = value
            elif lower_case:  # an empty lower-case value turns the other spelling off
                named.pop(key, None)
    try:
        proxy = _pick(named)
    except ProxyUnavailable:
        return None
    if proxy is None:
        return None
    rules = [_no_proxy_rule(name) for name in named.get("no", "").split(",") if name.strip()]
    if not names_proxy(named):
        os_rules = _read_os_bypass_rules()
        patterns = [*os_rules.patterns, *(("<local>",) if os_rules.exclude_simple else ())]
        rules += [rule for rule in map(_bypass_rule, patterns) if rule]
    return proxy, rules


def _no_proxy_rule(name: str) -> dict[str, Any]:
    """One ``NO_PROXY`` entry: the host itself and every name under it, as the stdlib reads it.

    An IPv6 address counts without brackets only.
    """
    name = name.strip().lstrip(".").lower()
    if name == "*":
        return {"host": ".*"}
    host, colon, port = name.rpartition(":")
    if colon and port.isdecimal() and ":" not in host:
        return {"host": rf"(.*\.)?{_literal(host)}", "port": int(port)}
    return {"host": rf"(.*\.)?{_literal(name)}"}


def _literal(text: str) -> str:
    """*text* as a regular expression Python and JavaScript read alike; ``*`` and ``?`` escaped."""
    return "".join(c if c.isalnum() or c in "-_:" else f"\\{c}" for c in text if c.isprintable())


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
    for key in (*keys, *configured_keys):
        configured = proxies.get(key)
        if configured:
            if key == "socks":
                # macOS writes every setting as http://, the SOCKS one included.
                configured = re.sub(r"^http://", "socks://", configured)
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


def _parse_windows_proxy_override(raw: str) -> OsBypassRules:
    """Parse Windows Internet Settings ``ProxyOverride`` into pure-Python rules."""
    patterns: list[str] = []
    exclude_simple = False
    for part in raw.split(";"):
        for token in part.split():
            cleaned = token.strip()
            if not cleaned:
                continue
            if cleaned.lower() == "<local>":
                exclude_simple = True
            else:
                patterns.append(cleaned)
    return OsBypassRules(patterns=tuple(patterns), exclude_simple=exclude_simple)


def _windows_bypass_rules() -> OsBypassRules:
    """Read Windows ``ProxyOverride`` when ``ProxyEnable`` is set, without DNS."""
    import winreg as _winreg

    winreg: Any = _winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS_KEY) as key:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
            if not enabled:
                return OsBypassRules()
            raw = str(winreg.QueryValueEx(key, "ProxyOverride")[0])
    except OSError:
        return OsBypassRules()
    return _parse_windows_proxy_override(raw)


def _macos_bypass_rules() -> OsBypassRules:
    """Read macOS SystemConfiguration proxy exceptions without DNS."""
    try:
        import _scproxy  # type: ignore[import-not-found]
    except ImportError:
        return OsBypassRules()
    try:
        settings = _scproxy._get_proxy_settings()
    except OSError:
        return OsBypassRules()
    raw_exceptions = settings.get("exceptions") or ()
    patterns = tuple(str(item).strip() for item in raw_exceptions if str(item).strip())
    return OsBypassRules(
        patterns=patterns,
        exclude_simple=bool(settings.get("exclude_simple", False)),
    )


def _read_os_bypass_rules() -> OsBypassRules:
    """Read the OS proxy bypass list without DNS lookups (call off the loop)."""
    if sys.platform == "win32":
        return _windows_bypass_rules()
    if sys.platform == "darwin":
        return _macos_bypass_rules()
    return OsBypassRules()


def _bypass_rule(raw: str) -> dict[str, Any] | None:
    """One Windows or macOS bypass pattern as data; ``None`` when it names nothing.

    ``host`` is a regular expression for the whole host name, in the syntax Python and
    JavaScript share, or ``net`` is ``[address, prefix]`` for an address range. ``port``
    and ``scheme`` are there when the pattern names one.
    """
    pattern = raw.strip().lower()
    rule: dict[str, Any] = {}
    if pattern == "<local>":
        return {"host": "[^.:]*"}
    if "://" in pattern:
        scheme, _, pattern = pattern.partition("://")
        if scheme != "*":
            rule["scheme"] = scheme
    if not pattern:
        return None
    port_text = ""
    if pattern.startswith("["):
        host, end, rest = pattern[1:].partition("]")
        if not end or (rest and not rest.startswith(":")):
            return None
        port_text, has_port = rest[1:], bool(rest)
    elif pattern.count(":") == 1 and "/" not in pattern:
        host, _, port_text = pattern.partition(":")
        has_port = True
    else:
        host, has_port = pattern, False
    if has_port:
        if not port_text.isdecimal():
            return None
        rule["port"] = int(port_text)
    if "/" in host:
        address, _, prefix = host.partition("/")
        if ":" not in address and address.count(".") < 3:
            octets = address.split(".")
            if all(octet.isdigit() for octet in octets):
                address = ".".join(octets + ["0"] * (4 - len(octets)))
        try:
            network = ipaddress.ip_network(f"{address}/{prefix}", strict=False)
        except ValueError:
            return None
        return {**rule, "net": [str(network.network_address), network.prefixlen]}
    if sys.platform == "darwin" and re.fullmatch(r"\d{1,3}(\.\d{1,3}){0,2}", host):
        # macOS reads ``10.1`` as the network ``10.1.0.0/16``.
        return _bypass_rule(f"{raw.strip()}/{8 * (host.count('.') + 1)}")
    if host.startswith("."):
        return {**rule, "host": rf"(.*\.)?{_literal(host[1:])}"}
    host = _glob(host)
    try:
        re.compile(host)
    except re.error:  # a character class with no meaning, such as ``[z-a]``
        return None
    return {**rule, "host": host}


def _glob(pattern: str) -> str:
    """*pattern* as ``fnmatch`` reads it, as a regular expression."""
    out = []
    for token in re.findall(r"\[!?\]?[^\]]*\]|.", pattern):
        if len(token) > 1:  # a character class, ``[12]`` or ``[!12]``
            negated = token[1] == "!"
            chars = re.sub(r"([\\\[\]^&~|])", r"\\\1", token[1 + negated : -1])
            out.append(f"[{'^' if negated else ''}{chars}]")
        else:
            out.append({"*": ".*", "?": "."}.get(token) or _literal(token))
    return "".join(out)


def _rule_matches(rule: Mapping[str, Any], host: str, port: int, scheme: str) -> bool:
    """Whether one :func:`_bypass_rule` names this destination."""
    if rule.get("port", port) != port or rule.get("scheme", scheme) != scheme:
        return False
    if "net" in rule:
        address, prefix = rule["net"]
        network = ipaddress.ip_network(f"{address}/{prefix}")
        try:
            target = ipaddress.ip_address(host)
        except ValueError:
            return False
        return target.version == network.version and target in network
    return re.fullmatch(rule["host"], host) is not None


def _match_bypass_pattern(host: str, port: int, scheme: str, raw: str) -> bool:
    """Match *host* / *port* against one Windows or macOS bypass pattern in pure Python."""
    rule = _bypass_rule(raw)
    return rule is not None and _rule_matches(rule, host, port, scheme)


def _matches_os_bypass(url: str, rules: OsBypassRules) -> bool:
    """Pure-Python OS bypass match (no registry/sysconf reads and no DNS)."""
    if not rules.patterns and not rules.exclude_simple:
        return False
    try:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    scheme = parsed.scheme.lower()
    default_port = 443 if scheme in ("https", "wss") else 80
    try:
        port = parsed.port or default_port
    except ValueError:
        port = default_port
    if rules.exclude_simple and "." not in host and ":" not in host:
        return True
    return any(_match_bypass_pattern(host, port, scheme, pattern) for pattern in rules.patterns)


def proxy_for_url(proxy: str | None, url: str) -> str | None:
    """Return *proxy* for *url*, or direct when the environment or captured OS bypass matches.

    Runs strictly in pure Python on the event loop: ``NO_PROXY`` is read from
    ``os.environ``, and an OS-sourced proxy returned by :func:`env_or_system_proxy`
    carries the :class:`OsBypassRules` snapshot captured off the loop. An
    explicit plain-string *proxy* argument is checked against ``NO_PROXY`` only.
    """
    if proxy is None:
        return None
    try:
        parsed = urllib.parse.urlparse(url)
        port = parsed.port
    except ValueError:
        return str(proxy)
    host = parsed.hostname
    if not host:
        return str(proxy)
    default_port = 443 if parsed.scheme.lower() in ("https", "wss") else 80
    effective_port = port or default_port
    env = proxy_environment()
    if env:
        env_bypass = getattr(urllib.request, "proxy_bypass_environment", None)
        if env_bypass is not None and bool(env_bypass(f"{host}:{effective_port}")):
            return None
    if not names_proxy(env):
        rules = getattr(proxy, "os_bypass", None)
        if isinstance(rules, OsBypassRules) and _matches_os_bypass(url, rules):
            return None
    chosen = usable_proxy({"proxy": str(proxy)}, ("proxy",), schemeless=True)
    return None if chosen is None else str(chosen)
