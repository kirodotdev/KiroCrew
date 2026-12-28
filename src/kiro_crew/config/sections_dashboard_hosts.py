"""Coercers for the hosts and links the dashboard resolves.

``browser_local_origins``, the GitLab, Jira and GitHub host lists, and ``link_patterns``.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

import re as _re
from collections.abc import Iterable
from urllib.parse import urlsplit as _urlsplit

from kiro_crew.config.sections_dashboard import (
    LINK_PATTERN_PATTERN_MAX_LEN,
    LINK_PATTERN_URL_MAX_LEN,
    LINK_PATTERNS_MAX,
    LinkPatternRule,
)

_GITLAB_HOST_NAME_RE = _re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")

_BROWSER_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})

#: Most ``dashboard.browser_local_origins`` entries kept. One dev server is one
#: entry, so this is generous; it bounds the Preview tab's allowlist and the PATCH
#: body that writes it.
BROWSER_LOCAL_ORIGINS_MAX = 32

#: A host name an entry may name besides the loopback spellings: dot-separated
#: lowercase labels whose last one starts with a letter, so no IPv4 in any spelling
#: (``127.0.0.2``, ``0x7f000001``, ``2130706433``) and no ``*.localhost`` name.
_BROWSER_LOCAL_NAME = (
    r"(?!(?:[a-z0-9-]+\.)*localhost:)"
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)

#: One IPv4 octet in canonical decimal: 0-255, no leading zero, so the entry is
#: written exactly as the browser and ``urlsplit`` report the committed host.
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"

#: A private-network IPv4 address an entry may name for the agent's browser only
#: (a home router at ``10.0.0.1``, a NAS at ``192.168.1.20``): the three RFC 1918
#: blocks, dotted-quad, nothing else. Link-local (``169.254.0.0/16``, the cloud
#: metadata service), CGNAT, loopback other than the three spellings, and every
#: alternate IPv4 encoding (``0x0a000001``, ``167772161``, ``010.0.0.1``) stay
#: unlistable, so an entry opens one port on one LAN host and nothing more.
_BROWSER_LOCAL_PRIVATE_IPV4 = (
    rf"(?:10\.{_OCTET}\.{_OCTET}\.{_OCTET}"
    rf"|172\.(?:1[6-9]|2[0-9]|3[01])\.{_OCTET}\.{_OCTET}"
    rf"|192\.168\.{_OCTET}\.{_OCTET})"
)

#: The shape of one entry, as the Settings editor and ``PATCH /api/config/kirocrew``
#: refuse it: a loopback host spelling, a host name the owner typed
#: (``myapp.test``, ``kubernetes.docker.internal``) or a private-network IPv4
#: address (``10.0.0.1``), and a port in 1-65535 (no leading zero), nothing else.
#: The loader's :func:`coerce_browser_local_origins` applies the same rule to a
#: hand-edited file, so a PATCH never reports "saved" for an entry the loader would
#: then drop (``localhost:0``, ``localhost:70000``).
BROWSER_LOCAL_ORIGIN_PATTERN = (
    r"^(localhost|127\.0\.0\.1|\[::1\]|"
    + _BROWSER_LOCAL_PRIVATE_IPV4
    + "|"
    + _BROWSER_LOCAL_NAME
    + r"):"
    r"([1-9][0-9]{0,3}|[1-5][0-9]{4}|6[0-4][0-9]{3}|65[0-4][0-9]{2}|655[0-2][0-9]|6553[0-5])$"
)
_BROWSER_LOCAL_NAME_RE = _re.compile(_BROWSER_LOCAL_NAME + ":")
_BROWSER_LOCAL_PRIVATE_IPV4_RE = _re.compile(_BROWSER_LOCAL_PRIVATE_IPV4)


def is_private_ipv4_origin_host(host: str) -> bool:
    """Whether *host* is a private-network IPv4 address a local-origins entry may name."""
    return _BROWSER_LOCAL_PRIVATE_IPV4_RE.fullmatch(host) is not None


#: Longest entry, ``host:port``: the PATCH route's ``max_item_len`` and the Settings
#: editor use the same bound, so the loader never keeps an entry the editor refuses.
BROWSER_LOCAL_ORIGIN_MAX_LEN = 64


def coerce_browser_local_origins(raw: object) -> list[str]:
    """Coerce ``dashboard.browser_local_origins`` to canonical ``host:port`` entries.

    Fails closed: a non-list yields ``[]`` and an entry is dropped unless it is
    one of the three loopback host spellings in :data:`_BROWSER_LOCAL_HOSTS`, a
    host name (:data:`_BROWSER_LOCAL_NAME`, for a dev name such as ``myapp.test``
    that answers loopback), or a private-network IPv4 address
    (:data:`_BROWSER_LOCAL_PRIVATE_IPV4`, a LAN device such as a router), followed
    by a plain ASCII port in 1-65535. A scheme, path, userinfo, wildcard, any other
    IP address or a missing port is rejected rather than sanitized: a bare host
    would open every port on that host (the gateway included). The port is rebuilt canonically
    (``08080`` -> ``8080``) so it compares equal to what ``urlsplit`` reports for
    the navigated URL.
    """
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for entry in raw:
        if not isinstance(entry, str):
            continue
        text = entry.strip().lower()
        host, sep, port_text = text.rpartition(":")
        if not sep or not (
            host in _BROWSER_LOCAL_HOSTS
            or is_private_ipv4_origin_host(host)
            or (
                len(text) <= BROWSER_LOCAL_ORIGIN_MAX_LEN
                and _BROWSER_LOCAL_NAME_RE.fullmatch(f"{host}:")
            )
        ):
            continue
        # The length cap runs before int(): a port of thousands of digits would
        # otherwise raise past Python's int-string limit and abort config load.
        if not (port_text.isascii() and port_text.isdigit() and len(port_text) <= 5):
            continue
        port = int(port_text)
        if not 0 < port < 65536:
            continue
        canonical = f"{host}:{port}"
        if canonical not in out and len(out) < BROWSER_LOCAL_ORIGINS_MAX:
            out.append(canonical)
    return out


def browser_local_hostnames(origins: Iterable[str]) -> frozenset[str]:
    """The host names among canonical ``dashboard.browser_local_origins`` entries.

    The candidates Kiro's Chromium is launched to resolve to loopback itself, those of
    them that resolve nowhere on this machine (``browser_harness.supervisor``): such a
    name is mapped only in the hosts file of the one the person browses from. The
    loopback spellings need no mapping, and a private-network IPv4 entry is an
    address, never a name to map to loopback.
    """
    return frozenset(
        host
        for host, _sep, _port in (o.rpartition(":") for o in origins)
        if host not in _BROWSER_LOCAL_HOSTS and not is_private_ipv4_origin_host(host)
    )


#: The separator between the segments of a GitLab relative URL root. A URL path
#: is always ``/``-separated whatever the host OS.
_URL_ROOT_SEP = "/"
#: At most this many segments in a GitLab relative URL root (the ``/gitlab`` in
#: ``https://host/gitlab/group/project``).
_GITLAB_URL_ROOT_MAX_SEGMENTS = 8
#: The characters one URL-root segment may use: the same conservative set the
#: Bitbucket Server and Gerrit context paths accept.
_GITLAB_URL_ROOT_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-"
)
_GITLAB_PUBLIC_HOSTS = frozenset({"gitlab.com", "www.gitlab.com"})


def split_gitlab_host_entry(entry: str) -> tuple[str, str]:
    """Split a coerced ``dashboard.gitlab_hosts`` entry into ``(authority, url_root)``.

    ``authority`` is the ``host[:port]`` every allowlist check and every
    ``glab --hostname`` uses; ``url_root`` is ``""`` for an instance served at
    the root, or the instance's relative URL root (``/gitlab``) when the entry
    carries one. The root is never part of a project path.
    """
    authority, sep, rest = entry.partition("/")
    return authority, (f"/{rest}" if sep and rest else "")


def gitlab_host_authorities(entries: Iterable[str]) -> list[str]:
    """The ``host[:port]`` part of each coerced GitLab entry, in order."""
    return [split_gitlab_host_entry(entry)[0] for entry in entries]


def gitlab_url_root_segments(url_root: str) -> tuple[str, ...]:
    """The URL path segments of a coerced relative URL root (``()`` for ``""``).

    A URL path is always ``/``-separated whatever the host OS, so this reads it
    with :class:`~pathlib.PurePosixPath`, as the monitor target URLs do.
    """
    # Imported here, not at module level: every module global of a facade owner is
    # re-exported through kiro_crew.config.sections, whose import inventory is frozen.
    from pathlib import PurePosixPath

    return tuple(part for part in PurePosixPath(url_root).parts if part != "/")


def _coerce_gitlab_url_root(text: str) -> str | None:
    """Validate the path part of a GitLab entry; ``None`` refuses the entry.

    A root is 1-:data:`_GITLAB_URL_ROOT_MAX_SEGMENTS` segments, each 1-64
    characters drawn from :data:`_GITLAB_URL_ROOT_CHARS`, with no ``.`` or ``..``
    segment. An empty segment (``a//b``) fails the length check, so a run of
    separators is refused too.
    """
    root = text.strip(_URL_ROOT_SEP)
    parts = root.split(_URL_ROOT_SEP) if root else []
    if not 1 <= len(parts) <= _GITLAB_URL_ROOT_MAX_SEGMENTS:
        return None
    for part in parts:
        if part in {".", ".."} or not 1 <= len(part) <= 64:
            return None
        if not all(char in _GITLAB_URL_ROOT_CHARS for char in part):
            return None
    return f"/{root}"


def _coerce_gitlab_hosts(raw: object, *, allow_url_root: bool = False) -> list[str]:
    """Coerce the self-hosted GitLab allowlist to clean ``host[:port]`` entries.

    Fails closed: a non-list yields ``[]``, and an entry is dropped unless it is
    a bare lowercase-normalized hostname with an optional numeric port. Anything
    carrying a scheme, userinfo, path, query, or wildcard is rejected rather than
    sanitized, so a hand-edited config cannot smuggle a different target past the
    exact-match check the source-provider handler performs.

    With ``allow_url_root`` (``dashboard.gitlab_hosts`` only) an entry may also
    carry the instance's relative URL root, ``gitlab.example.com/gitlab``; the
    root keeps its case, since URL paths are case-sensitive. One host names one
    instance, as glab keys its per-host config by host, so a later entry for an
    authority already listed is dropped.
    """
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen_authorities: set[str] = set()
    for entry in raw:
        if not isinstance(entry, str):
            continue
        text = entry.strip()
        if not text or len(text) > 255:
            continue
        url_root = ""
        authority_text, slash, root_text = text.partition("/")
        if slash:
            if not allow_url_root:
                continue
            coerced_root = _coerce_gitlab_url_root(root_text)
            if coerced_root is None:
                continue
            url_root = coerced_root
        host = authority_text.lower()
        if not host:
            continue
        # Split the optional port BEFORE stripping trailing dots: an absolute-FQDN
        # entry with a port ("gitlab.example.:8443") keeps its dot in the middle of
        # the string, so stripping the whole entry first would leave it there and
        # the URL API's "gitlab.example:8443" could never match.
        name, sep, port_text = host.rpartition(":")
        if not sep:
            name, port_text = host, ""
        name = name.rstrip(".")
        # Hostname-only pattern here: the permissive one allows a trailing port,
        # so validating `name` with it would let a malformed "host:8443:443"
        # entry (whose last colon is split off as the port) silently authorize
        # "host:8443".
        if not name or not _GITLAB_HOST_NAME_RE.fullmatch(name):
            continue
        if sep:
            # A colon was present, so a port MUST follow and it must be a plain
            # run of ASCII digits. Fail closed on anything else rather than
            # authorize a host the operator never wrote:
            #   * "gitlab.example:"      -> empty port; without this it would
            #     fall through to the portless branch and grant the bare host.
            #   * "gitlab.example:+443"  -> int("+443") == 443 silently coerces.
            #   * "gitlab.example:1_000" -> int("1_000") == 1000 (underscores).
            #   * " 443", fullwidth digits, "0x10" -> also coerce or pass isdigit.
            # str.isdigit() alone accepts non-ASCII digit codepoints, so pair it
            # with isascii(); an empty string returns False for both.
            if not (port_text.isascii() and port_text.isdigit()):
                continue
            port = int(port_text)
            if not 0 < port < 65536:
                continue
            # Rebuild the port canonically: a configured "08443" would otherwise
            # be stored verbatim while both the browser URL API and the backend
            # normalize the URL's port to "8443", so the entry could never match.
            # The default HTTPS port is dropped entirely, matching the URL API.
            host = name if port == 443 else f"{name}:{port}"
        else:
            host = name
        # gitlab.com is always accepted and must not need an allowlist entry.
        if host in _GITLAB_PUBLIC_HOSTS or host in seen_authorities:
            continue
        seen_authorities.add(host)
        out.append(f"{host}{url_root}")
    return out


def _coerce_jira_hosts(raw: object) -> list[str]:
    """Coerce the self-hosted Jira allowlist — identical rules to GitLab hosts."""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for entry in raw:
        if not isinstance(entry, str):
            continue
        host = entry.strip().lower()
        if not host or len(host) > 255:
            continue
        name, sep, port_text = host.rpartition(":")
        if not sep:
            name, port_text = host, ""
        name = name.rstrip(".")
        if not name or not _GITLAB_HOST_NAME_RE.fullmatch(name):
            continue
        if sep:
            if not (port_text.isascii() and port_text.isdigit()):
                continue
            port = int(port_text)
            if not 0 < port < 65536:
                continue
            host = name if port == 443 else f"{name}:{port}"
        else:
            host = name
        if host in out:
            continue
        out.append(host)
    return out


_GITHUB_PUBLIC_HOSTS = frozenset({"github.com", "www.github.com"})


def _coerce_github_hosts(raw: object, *, claimed: Iterable[str] = ()) -> list[str]:
    """Coerce the GitHub Enterprise allowlist to clean hostname entries.

    Entries follow the self-hosted GitLab grammar (see
    :func:`_coerce_gitlab_hosts`), so the same malformed entries are dropped and
    the same canonical form reaches the exact-match check. github.com needs no
    entry and is dropped, as is gitlab.com, which that grammar already refuses.
    An entry with a non-default port is refused with a warning: ``gh`` rejects a
    port in ``--hostname``, so such a host can never be reached, and pinning the
    bare name instead would aim the call at a different port.

    ``claimed`` holds the hosts another provider allowlist already owns
    (``gitlab_hosts``, ``jira_hosts``). Such an entry is refused here with a
    warning rather than kept: one host cannot name two providers, and keeping it
    on the GitLab or Jira side means this list never changes how those resolve.
    """
    # Once per disk read of the config files, since ``load()`` runs this on every call.
    # Imported here, so this owner's module-scope imports stay downward.
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    taken = set(claimed)
    out: list[str] = []
    for host in _coerce_gitlab_hosts(raw):
        if host in _GITHUB_PUBLIC_HOSTS:
            continue
        if ":" in host:
            _warn_agent_field_once(
                "dashboard.github_hosts entry %r names a port; gh cannot reach a "
                "GitHub host on a non-default port, so it is ignored",
                host,
            )
            continue
        if host in taken:
            _warn_agent_field_once(
                "dashboard.github_hosts entry %r is also listed in gitlab_hosts or "
                "jira_hosts; it is ignored as a GitHub Enterprise host",
                host,
            )
            continue
        out.append(host)
    return out


#: Bitbucket Cloud hosts. Cloud has its own API and is never a Server instance.
_BITBUCKET_CLOUD_HOSTS = frozenset({"bitbucket.org", "www.bitbucket.org", "api.bitbucket.org"})


def _coerce_bitbucket_server_hosts(raw: object, *, claimed: Iterable[str] = ()) -> list[str]:
    """Coerce the Bitbucket Server allowlist to clean ``host[:port]`` entries.

    Entries follow the self-hosted GitLab grammar (see :func:`_coerce_gitlab_hosts`),
    ports included, because Server commonly listens on a non-default port. A
    Bitbucket Cloud host is dropped: Cloud speaks a different API. ``claimed``
    holds the hosts another provider allowlist already owns; such an entry is
    refused with a warning so this list never changes how those resolve.
    """
    # Once per disk read of the config files, since ``load()`` runs this on every call.
    # Imported here, so this owner's module-scope imports stay downward.
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    taken = set(claimed)
    out: list[str] = []
    for host in _coerce_gitlab_hosts(raw):
        if host in _BITBUCKET_CLOUD_HOSTS:
            continue
        if host in taken:
            _warn_agent_field_once(
                "dashboard.bitbucket_server_hosts entry %r is also listed in gitlab_hosts, "
                "jira_hosts or github_hosts; it is ignored as a Bitbucket Server host",
                host,
            )
            continue
        out.append(host)
    return out


def _coerce_gerrit_hosts(raw: object, *, claimed: Iterable[str] = ()) -> list[str]:
    """Coerce the Gerrit allowlist to clean ``host[:port]`` entries.

    Entries follow the self-hosted GitLab grammar (see :func:`_coerce_gitlab_hosts`),
    ports included, because a Gerrit instance commonly listens on a non-default
    port. Gerrit has no public default host, so nothing is accepted implicitly.
    ``claimed`` holds the hosts another provider allowlist already owns; such an
    entry is refused with a warning so this list never changes how those resolve.
    """
    # Once per disk read of the config files, since ``load()`` runs this on every call.
    # Imported here, so this owner's module-scope imports stay downward.
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    taken = set(claimed)
    out: list[str] = []
    for host in _coerce_gitlab_hosts(raw):
        if host in taken:
            _warn_agent_field_once(
                "dashboard.gerrit_hosts entry %r is also listed in gitlab_hosts, jira_hosts, "
                "github_hosts or bitbucket_server_hosts; it is ignored as a Gerrit host",
                host,
            )
            continue
        out.append(host)
    return out


def _coerce_link_patterns(raw: object) -> list[LinkPatternRule]:
    """Coerce the transcript link rules, skipping malformed entries.

    Same fail-open-per-entry discipline as the host allowlists: a hand-edited
    bad entry is dropped rather than failing the whole config load. Regex
    VALIDITY is deliberately not checked here -- the pattern is compiled by the
    browser in the JavaScript dialect, and Python's ``re`` accepts/rejects a
    different language; the frontend skips rules that fail to compile.
    """
    if not isinstance(raw, list):
        return []
    out: list[LinkPatternRule] = []
    seen: set[str] = set()
    for entry in raw:
        if len(out) >= LINK_PATTERNS_MAX:
            break
        if not isinstance(entry, dict):
            continue
        pattern = entry.get("pattern")
        url = entry.get("url")
        if not isinstance(pattern, str) or not isinstance(url, str):
            continue
        # Whitespace in a regex is load-bearing (`PROJ-\d+ ` and `PROJ-\d+`
        # match different text), so the pattern is stored EXACTLY as authored;
        # strip() decides only whether it is blank. URLs are the opposite:
        # the validator below refuses whitespace in the authority and the
        # template is expanded, not matched, so edge-trimming cannot change
        # meaning.
        url = url.strip()
        if not pattern.strip() or len(pattern) > LINK_PATTERN_PATTERN_MAX_LEN:
            continue
        if len(url) > LINK_PATTERN_URL_MAX_LEN:
            continue
        # http(s) only: the rewrite mints anchors into every transcript, so a
        # javascript:/file: template must never survive to the renderer even
        # though the frontend re-checks. link_pattern_url_ok also mirrors the
        # renderer's origin-stability rule (no userinfo, no '{match}' in the
        # authority) so what the config stores is what actually renders.
        if not link_pattern_url_ok(url):
            continue
        # First-wins on duplicate patterns. The settings PUT rejects
        # duplicates outright, so this only meets hand-edited config files —
        # where dropping the shadowed twin beats dropping the whole list.
        if pattern in seen:
            continue
        seen.add(pattern)
        out.append(LinkPatternRule(pattern=pattern, url=url))
    return out


def link_pattern_url_ok(url: str) -> bool:
    """True when *url* is a link-pattern template the renderer will accept.

    Mirrors the frontend's ``normaliseHref``: beyond the http(s) + ``{match}``
    floor, the renderer substitutes two DIFFERENT canary tokens and requires
    the same origin both times, which rejects a ``{match}`` sitting in the
    authority (where the token could steer the host) and any userinfo (which
    ``safeHttpUrl`` refuses outright). Enforcing the same rules here keeps the
    save honest: without them a template like ``https://{match}.example/x`` or
    ``https://u:p@host/{match}`` stores fine, renders nothing, and shows no
    warning anywhere.
    """
    # Scheme case-insensitively, like the browser's URL parser the editor
    # validates with: `HTTPS://x/{match}` must not pass the inline check and
    # then die at the PUT with no warning. urlsplit below lowercases the
    # scheme itself, so the origin comparison already agrees.
    if not url.lower().startswith(("https://", "http://")) or "{match}" not in url:
        return False
    try:
        origins = set()
        for canary in ("aaa", "bbb"):
            parts = _urlsplit(url.replace("{match}", canary))
            # Userinfo never survives the renderer's safeHttpUrl, and the
            # browser's URL parser refuses whitespace in the authority that
            # Python's urlsplit tolerates — either way the rule would store
            # fine and silently never linkify.
            if "@" in parts.netloc or not parts.hostname:
                return False
            if any(ch.isspace() for ch in parts.netloc):
                return False
            origins.add((parts.scheme, parts.hostname, parts.port))
        return len(origins) == 1
    except ValueError:
        return False
