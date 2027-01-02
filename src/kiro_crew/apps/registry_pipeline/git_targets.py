"""Clone targets: how a git URL is read, checked, compared and made credential-free.

One owner for the text rules every clone and every consent decision share: the
target an entry names (``_entry_git_url``), its host and transport
(``_git_url_host``, ``_is_ssh_git_url``, ``_clone_sandbox_mode``), the forms that
cannot serve as one identity (``_git_target_is_unsupported``), userinfo stripping
and normalization (``_strip_git_target_userinfo``, ``_normalize_git_target``,
``_same_git_target``), the one-shot credential environment
(``_git_transport_env``), and the fixed classes git output from a credentialed
transport is reduced to before it is logged.
"""

from __future__ import annotations

import os
import re
from ipaddress import IPv6Address
from typing import Any

# ssh's ``Permission denied (<methods>)`` has one matcher, shared with the remote
# crew token mint. Its helpers stay bound here: ``manifests.py`` reads ssh's whole
# sign-in line with them, and the facade re-exports every name this owner holds.
from kiro_crew.ssh_auth_refusal import (  # noqa: F401
    _SSH_METHOD_CHARS,
    _SSH_REFUSAL_PREFIX,
    _ssh_method_list_closes,
)
from kiro_crew.ssh_auth_refusal import is_ssh_auth_refusal as _is_ssh_auth_refusal


def _entry_git_url(entry: dict[str, Any]) -> str:
    """Resolve the clone URL for a registry entry.

    Prefers an explicit ``gitUrl`` field.  Falls back to the legacy ``repo``
    field (which may itself contain a full URL).  Returns an empty string if
    neither yields something that looks cloneable — including when an
    index-controlled value is not a string at all (an object-valued ``gitUrl``
    from a malformed external index must degrade to "no URL", never crash the
    caller).
    """
    raw = entry.get("gitUrl") or entry.get("repo") or ""
    if not isinstance(raw, str):
        return ""
    return raw.strip()


def _public_registry_name(reg: Any) -> str:
    """Credential-free identity stamped on rows and returned to callers."""
    return _strip_git_target_userinfo(reg.name or reg.repo)


def _redact_url_userinfo(url: str) -> str:
    """Strip any ``user[:password]@`` from *url* before it reaches a log.

    A clone URL is index-supplied and may embed credentials
    (``https://user:token@host/path``). These URLs are written to the SEL audit
    trail and to warnings, both of which persist and the former of which is
    dashboard-readable, so the credential must not travel with them.

    Userinfo is removed rather than the whole URL: a record whose purpose is
    "credentials were offered to clone THIS" is worth little if it cannot say
    which repository, and a bare host cannot distinguish two repos on one forge.
    """
    if not url:
        return url
    scheme, sep, rest = url.partition("://")
    if sep:
        head, slash, tail = rest.partition("/")
        if "@" in head:
            host = head.rsplit("@", 1)[1]
            return f"{scheme}://[redacted]@{host}{slash}{tail}"
        return url
    # scp-style ``user@host:path`` carries no password, but the user is still an
    # identity; normalise it the same way so both forms read alike in a log.
    if "@" in url and ":" in url.split("@", 1)[1]:
        return "[redacted]@" + url.split("@", 1)[1]
    return url


def _looks_like_git_url(url: str) -> bool:
    """Heuristic: does *url* look like a git-cloneable remote?

    Accepts ``https://``/``http://``/``ssh://``/``git://`` URLs and
    ``user@host:path`` scp-style remotes.  A bare token (no scheme, no
    ``@host:``) is treated as a local/name reference, not cloneable.
    """
    if not url or _git_target_is_option_shaped(url):
        return False
    if url.startswith(("https://", "http://", "ssh://", "git://", "git+")):
        return True
    # scp-style: user@host:path
    if re.match(r"^[^/@]+@[^/:]+:.+", url):
        return True
    return False


# Well-known public git forges that legitimately serve repos over SSH. Cloning
# from one of these may need ~/.ssh exposed for key auth (private repos), so the
# sandbox is loosened from "strict" to "standard" ONLY for these hosts plus any
# host the user explicitly configured as an external registry. Everything else
# stays "strict" (~/.ssh hidden) so a typo'd/hostile remote can never be offered
# the owner's SSH keys. https remotes never need ~/.ssh and always stay strict.
_PUBLIC_GIT_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "ssh.github.com",
        "gitlab.com",
        "bitbucket.org",
        "git.sr.ht",
        "codeberg.org",
    }
)


def _git_target_has_ambiguous_scp_prefix(url: str) -> bool:
    """Whether a no-scheme target has Git's host/path colon before ``@``."""
    target = (url or "").strip()
    if "://" in target:
        return False
    at_index = target.find("@")
    colon_index = target.find(":")
    return at_index > 0 and 0 <= colon_index < at_index


def _git_target_has_ambiguous_ssh_userinfo(url: str) -> bool:
    """Whether an SSH URI has colon-bearing routing userinfo.

    Git passes the complete ``user:segment`` spelling to OpenSSH as the remote
    username; the segment is not a password field.  Rewriting it to ``user``
    would therefore make the consent/host identity differ from the transport.
    """
    target = (url or "").strip()
    scheme, sep, rest = target.partition("://")
    if not sep or scheme.lower() not in {"ssh", "git+ssh"}:
        return False
    authority_end = len(rest)
    for delimiter in "/?#":
        found = rest.find(delimiter)
        if found >= 0:
            authority_end = min(authority_end, found)
    authority = rest[:authority_end]
    userinfo, at, _hostport = authority.rpartition("@")
    return bool(at and ":" in userinfo)


def _git_target_is_option_shaped(url: str) -> bool:
    """Whether git would read *url*, or ssh its user/host, as an option.

    A remote never starts with ``-``: in the URL slot git reads such text as a
    clone option (``--upload-pack=...`` names a program to run). An SSH URI
    whose authority starts with ``-`` is the same shape one hop later, and git
    itself refuses it. Only these exact shapes are refused.
    """
    target = (url or "").strip()
    if target.startswith("-"):
        return True
    scheme, sep, rest = target.partition("://")
    return bool(sep) and scheme.lower() in {"ssh", "git+ssh"} and rest.startswith("-")


def _git_target_has_encoded_authority(url: str) -> bool:
    """Whether a non-http URI has a percent escape in its authority.

    Git percent-decodes such a URL before it splits out the user and host, so
    ``ssh://git%40evil%2f@github.com/r`` dials ``evil`` while this file would
    read ``github.com``. curl (http, https, ftp, ftps) does not decode the
    authority, so those keep an escaped username.
    """
    target = (url or "").strip()
    scheme, sep, rest = target.partition("://")
    if not sep or scheme.lower() in {"http", "https", "ftp", "ftps"}:
        return False
    authority_end = len(rest)
    for delimiter in "/?#":
        found = rest.find(delimiter)
        if found >= 0:
            authority_end = min(authority_end, found)
    return "%" in rest[:authority_end]


def _normalized_ipv6_literal(value: str) -> str:
    """Canonical bracket contents, or ``""`` for malformed/non-IPv6 text."""
    if not value or "%" in value:
        return ""
    try:
        return IPv6Address(value).compressed.lower()
    except ValueError:
        return ""


def _valid_git_port(value: str) -> bool:
    """Validate a decimal TCP port without unbounded integer conversion."""
    return 1 <= len(value) <= 5 and value.isascii() and value.isdigit() and 0 < int(value) <= 65535


def _git_url_host(url: str) -> str:
    """Extract an exact lowercase host from a Git URI/SCP target.

    Bracketed IPv6 literals are validated and returned without brackets in
    canonical compressed form. Malformed authorities, unbracketed IPv6, empty
    hosts, and colon-before-``@`` SCP identities fail closed to ``""``.
    """
    target = (url or "").strip()
    if not target or any(ch.isspace() for ch in target):
        return ""
    if (
        "?" in target
        or "#" in target
        or _git_target_has_ambiguous_scp_prefix(target)
        or _git_target_has_ambiguous_ssh_userinfo(target)
        or _git_target_has_encoded_authority(target)
        or _git_target_is_option_shaped(target)
    ):
        return ""

    scheme_end = target.find("://")
    if scheme_end >= 0:
        scheme = target[:scheme_end]
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9+.\-]*", scheme):
            return ""
        rest = target[scheme_end + 3 :]
        authority_end = len(rest)
        for delimiter in "/?#":
            found = rest.find(delimiter)
            if found >= 0:
                authority_end = min(authority_end, found)
        authority = rest[:authority_end]
        if not authority or authority.count("@") > 1:
            return ""
        _userinfo, at, hostport = authority.rpartition("@")
        if not at:
            hostport = authority

        if hostport.startswith("["):
            close = hostport.find("]", 1)
            if close <= 1:
                return ""
            suffix = hostport[close + 1 :]
            if suffix and (not suffix.startswith(":") or not _valid_git_port(suffix[1:])):
                return ""
            return _normalized_ipv6_literal(hostport[1:close])

        if any(ch in "[]/@" for ch in hostport):
            return ""
        if ":" in hostport:
            if hostport.count(":") != 1:
                return ""
            host, port = hostport.rsplit(":", 1)
            if not _valid_git_port(port):
                return ""
        else:
            host = hostport
        return host.lower() if host else ""

    if target.count("@") > 1:
        return ""
    _userinfo, at, host_and_path = target.rpartition("@")
    if not at:
        host_and_path = target
    if host_and_path.startswith("["):
        close = host_and_path.find("]", 1)
        if close <= 1 or close + 1 >= len(host_and_path):
            return ""
        if host_and_path[close + 1] != ":" or not host_and_path[close + 2 :]:
            return ""
        return _normalized_ipv6_literal(host_and_path[1:close])

    colon = host_and_path.find(":")
    if colon <= 0 or not host_and_path[colon + 1 :]:
        return ""
    host = host_and_path[:colon]
    if any(ch in "[]/@" for ch in host):
        return ""
    return host.lower()


def _is_ssh_git_url(url: str) -> bool:
    """True when *url* clones over SSH (and would need ~/.ssh for key auth)."""
    target = (url or "").strip()
    scheme_end = target.find("://")
    if scheme_end >= 0:
        return target[:scheme_end].lower() in {"ssh", "git+ssh"} and bool(_git_url_host(target))
    return "@" in target and bool(_git_url_host(target))


def _clone_sandbox_mode(git_url: str, trusted_hosts: frozenset[str] | None = None) -> str:
    """Pick the sandbox mode for cloning *git_url*.

    Returns ``"standard"`` (exposes ~/.ssh so git can offer the owner's SSH
    keys) ONLY for an SSH/scp remote whose host is trusted — a well-known
    public forge or a host the user explicitly configured as an external
    registry. All other cases return ``"strict"`` (~/.ssh hidden): https/git
    remotes never need SSH keys, and an untrusted SSH host fails closed rather
    than being offered the owner's private keys.
    """
    if _git_target_is_unsupported(git_url) or not _is_ssh_git_url(git_url):
        return "strict"
    host = _git_url_host(git_url)
    if not host:
        return "strict"
    allowed = _PUBLIC_GIT_HOSTS | (trusted_hosts or frozenset())
    return "standard" if host in allowed else "strict"


def _strip_git_target_userinfo(url: str) -> str:
    """Return *url* without embedded secrets, preserving SSH usernames.

    Clone credentials select *who may fetch* a repository; they are not part of
    the repository's identity. Keeping them in the consent identity both made
    credential rotation invalidate an otherwise identical grant and, worse,
    carried secrets through ``trustRepository`` into config and the dashboard.

    HTTP(S) userinfo is an authentication capability, so it is removed in full.
    In SSH and git+ssh URLs the username is transport routing (and is often
    required by the server); retain username-only userinfo. Colon-bearing SSH
    userinfo is also routing text rather than a password field, so executable
    and governance paths reject it as an ambiguous identity. This metadata-only
    sanitizer redacts the suffix rather than returning it through persistence.
    The scp form (``user@host:path``) has no password field, so its username is
    retained; a password-like prefix is reduced to that username. URI query and
    fragment components are also excluded because a free-form source can place a
    token there and no downstream API/log/persistence sink can classify every
    provider-specific secret key safely. Bare/local paths remain untouched.
    """

    target = (url or "").strip()
    scheme, sep, rest = target.partition("://")
    if sep:
        suffix_at = len(rest)
        for delimiter in "/?#":
            found = rest.find(delimiter)
            if found >= 0:
                suffix_at = min(suffix_at, found)
        authority, suffix = rest[:suffix_at], rest[suffix_at:]
        public_suffix_at = len(suffix)
        for delimiter in "?#":
            found = suffix.find(delimiter)
            if found >= 0:
                public_suffix_at = min(public_suffix_at, found)
        public_suffix = suffix[:public_suffix_at]
        userinfo, at, hostport = authority.rpartition("@")
        if not at:
            return f"{scheme}://{authority}{public_suffix}"
        if scheme.lower() in {"ssh", "git+ssh"}:
            username, password_sep, _password = userinfo.partition(":")
            safe_authority = f"{username}@{hostport}" if username else hostport
            # A username-only SSH authority is already safe and must remain
            # byte-for-byte stable; this also keeps callers from classifying it
            # as a credentialed transport merely because it contains ``@``.
            if not password_sep:
                safe_authority = authority
        else:
            safe_authority = hostport
        return f"{scheme}://{safe_authority}{public_suffix}"

    # SCP's standard ``user@host:path`` form carries a routing username, not a
    # password, and must remain byte-for-byte stable. A password-like
    # ``user:password@host:path`` is not a valid SCP credential mechanism: Git
    # treats the first colon as host/path, so executable/governance callers must
    # reject it via ``_git_target_is_unsupported``. This helper still redacts the
    # credential-like segment for metadata-only registration and API projection.
    # Bare/local paths stay untouched unless the suffix is SCP-shaped.
    at_index = target.rfind("@")
    if at_index <= 0:
        return target
    userinfo = target[:at_index]
    username, password_sep, _password = userinfo.partition(":")
    if not password_sep:
        return target

    authority_and_path = target[at_index + 1 :]
    colon = authority_and_path.find(":")
    if not authority_and_path.startswith("[") and colon <= 0:
        # No SCP-shaped ``host:path`` suffix: preserve a local filename that
        # merely contains both ':' and '@'.
        return target
    safe_username = (
        username if username and all(ch.isalnum() or ch in "._-" for ch in username) else ""
    )
    prefix = f"{safe_username}@" if safe_username else ""
    return f"{prefix}{authority_and_path}"


def _git_target_has_query_or_fragment(url: str) -> bool:
    """Whether a clone target has a suffix that cannot be a safe identity."""
    return "?" in (url or "") or "#" in (url or "")


def _git_target_is_unsupported(url: str) -> bool:
    """Whether *url* cannot safely serve as both consent and Git identity.

    A query may select different server-side content, so stripping it from the
    consent identity while still using it for transport would reintroduce a
    repository-rebinding gap. A colon-before-@ SCP target has the same problem:
    Git treats the colon as host/path, not as a password separator. In SSH URI
    userinfo, Git passes the whole colon-bearing string as the OpenSSH username;
    it is likewise not a password that can be removed without changing routing.
    Registry clone and governance paths reject these forms before trust or fetch;
    metadata-only paths may still sanitize them to prevent credential-like text
    from entering persistence and APIs.
    """
    return (
        _git_target_has_query_or_fragment(url)
        or _git_target_has_ambiguous_scp_prefix(url)
        or _git_target_has_ambiguous_ssh_userinfo(url)
        or _git_target_has_encoded_authority(url)
        or _git_target_is_option_shaped(url)
    )


def _loggable_git_transport_output(text: str, *, credentialed: bool) -> str:
    """Return git output that is safe to publish or log.

    A credential-bearing URL is expanded inside git from the one-shot transport
    environment, and git is allowed to echo that expanded URL on failure. In that
    posture we never try to scrub and forward free text: doing so would keep the
    raw credential in the logging dataflow and make correctness depend on an
    exhaustive replacement grammar. Return only fixed classifications instead.

    Non-credentialed transports retain the historical output because there is no
    embedded userinfo capability for git to echo.
    """

    if not credentialed or not text:
        return text
    if _git_output_is_auth_shaped(text):
        return "git authentication failed (credentialed transport details redacted)"
    failure_class = _redacted_git_failure_class(text)
    if failure_class:
        return f"git transport failed: {failure_class} (details redacted)"
    return "git transport output redacted (credentialed remote)"


#: The two config pairs that stop a repository from choosing a program git runs:
#: ``core.hooksPath`` points at ``os.devnull`` (a non-directory device under which
#: git finds no hook and into which no directory can be created) and
#: ``core.fsmonitor=false`` refuses a repo-named filesystem-monitor command. ONE
#: spelling, consumed two ways: :func:`_git_transport_env` appends the pairs to the
#: network step's command-scope config, and ``checkout._HOOKS_NEUTRALIZER_ARGV``
#: derives the ``-c`` argv form spliced after ``git`` on every local spawn.
_GIT_NO_HOOKS_PAIR: tuple[str, str] = ("core.hooksPath", os.devnull)
_GIT_NO_FSMONITOR_PAIR: tuple[str, str] = ("core.fsmonitor", "false")
_GIT_EXEC_NEUTRALIZER_PAIRS: tuple[tuple[str, str], ...] = (
    _GIT_NO_HOOKS_PAIR,
    _GIT_NO_FSMONITOR_PAIR,
)

#: Refuses HTTP redirects on the gateway's registry fetches only
#: (``checkout._HOOKS_NEUTRALIZER_ARGV``): the clone-host check vets only the URL
#: git is given, so git must not follow a redirect to a host that check never saw.
#: The operator's own ``kirocrew app install <url>`` has no such check and keeps
#: git's default, so a renamed repository still installs there.
_GIT_NO_REDIRECTS_PAIR: tuple[str, str] = ("http.followRedirects", "false")


def _lfs_endpoint_pin_argv(git_url: str) -> tuple[str, ...]:
    """``-c lfs.url=<endpoint>`` that pins Git LFS to *git_url*'s own host.

    Git LFS reads ``lfs.url`` and ``remote.<name>.lfsurl`` from a repository's
    committed ``.lfsconfig``, and the checkout's smudge step then sends requests to
    that URL. The clone-host gate (``is_clone_host_trusted``) only vets *git_url*,
    so without this pin a repository on a trusted forge could aim the smudge step at
    a loopback or internal address. Command-line config beats ``.lfsconfig`` and
    Git LFS checks ``lfs.url`` before any ``remote.<name>.lfsurl``, so one pin
    covers both keys.

    The value is the endpoint Git LFS derives from the clone URL when nothing
    overrides it: ``<url>.git/info/lfs`` over HTTP(S), the same over HTTPS for
    ``git://``, and the SSH remote itself for an ssh or scp-like URL (Git LFS then
    authenticates over SSH as it does by default). A hostless target (a local
    path, ``file://``) gets no pin; the clone-host gate refuses it before any
    network clone.
    """
    target = (git_url or "").strip()
    if not _git_url_host(target):
        return ()
    scheme, sep, rest = target.partition("://")
    scheme = scheme.lower() if sep else ""
    if scheme in {"http", "https", "git"}:
        base = target.rstrip("/")
        if scheme == "git":
            base = "https://" + rest.rstrip("/")
        if not base.endswith(".git"):
            base += ".git"
        endpoint = f"{base}/info/lfs"
    elif _is_ssh_git_url(target):
        endpoint = target
    else:
        return ()
    return ("-c", f"lfs.url={endpoint}")


def _git_transport_env(
    credential_target: str, safe_target: str, env: dict[str, str]
) -> dict[str, str]:
    """Return the one-shot environment for an already-sanitized git command.

    Embedded HTTP/SSH userinfo may be needed for the network request, but handing
    that URL directly to ``git clone`` also persists it as ``remote.origin.url``.
    Callers therefore build and sandbox argv with *safe_target* only. This helper
    receives the credential-bearing transport target separately and returns only
    an environment -- never an argv element or repository identity.

    The mapping is passed through ``GIT_CONFIG_*`` instead of ``git -c`` argv.
    Besides keeping process listings credential-free, this is a security boundary:
    sandbox diagnostics retain and log argv, so raw userinfo must never enter that
    generic API. The returned environment is a copy so callers can create it only
    after :func:`wrap_argv` and give it to the exact clone/fetch/pull subprocess;
    local setup and checkout commands keep the credential-free base environment.

    Git may execute repository- or operator-configured hooks, fsmonitor commands,
    and credential helpers inside that same subprocess. Those children inherit
    the command environment, including the one-shot URL rewrite. Append fixed
    neutralizers after every inherited entry so none of those extension points
    can receive the embedded credential while this command is in flight.
    """

    if _git_target_is_unsupported(credential_target):
        raise ValueError(
            "git clone target contains an unsupported query or fragment or an "
            "ambiguous Git transport identity"
        )
    if _strip_git_target_userinfo(credential_target) != safe_target:
        raise ValueError("git credential target does not match the safe clone target")
    if not credential_target or credential_target == safe_target:
        return env
    scheme = credential_target.partition("://")[0].lower()
    if scheme not in {"http", "https"}:
        # Only Git's built-in HTTP transport has a supported embedded-userinfo
        # credential contract here. Arbitrary schemes can dispatch a configured
        # remote helper or proxy; giving those processes the raw rewrite would
        # turn an unclassified extension point into a credential recipient.
        raise ValueError("embedded git credentials require an HTTP(S) target")

    transport_env = dict(env)
    try:
        config_count = int(transport_env.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        # ``git`` would reject a malformed count too. Resetting the command-local
        # sequence is the useful fail-safe here: the caller's input mapping is not
        # mutated, and no inherited entry can displace the credential rewrite.
        config_count = 0
    if config_count < 0:
        config_count = 0
    command_config = (
        (f"url.{credential_target}.insteadOf", safe_target),
        _GIT_NO_FSMONITOR_PAIR,
        ("credential.helper", ""),
        ("core.askPass", ""),
        # Keep hooksPath last: within the command-scope config it must win over
        # a duplicate inherited entry as well as repository/global config.
        _GIT_NO_HOOKS_PAIR,
    )
    for key, value in command_config:
        transport_env[f"GIT_CONFIG_KEY_{config_count}"] = key
        transport_env[f"GIT_CONFIG_VALUE_{config_count}"] = value
        config_count += 1
    transport_env["GIT_CONFIG_COUNT"] = str(config_count)
    return transport_env


def _normalize_git_target(url: str) -> str:
    """Canonical form used whenever a security decision compares clone URLs.

    Cosmetic variance between the separately-authored seed and catalog is a trailing
    ``/``, a trailing ``.git``, and the case of the scheme and host -- those three
    are normalised.

    **The PATH keeps its case.** Repository paths are case-sensitive on plenty of
    forges, so folding them makes two DIFFERENT repositories compare equal, and this
    predicate is what decides whether a catalog row may stand in for a bundled app.
    App trust is keyed by name, so a false "same target" here is the name-rebinding
    that requiring URL equality exists to prevent.
    """

    normalized = _strip_git_target_userinfo(url).rstrip("/")
    if normalized.endswith(".git"):
        normalized = normalized[: -len(".git")]
    scheme, sep, rest = normalized.partition("://")
    if not sep:
        # No scheme to split on (scp-style or a bare path): fold nothing, since
        # the host cannot be told from the path without guessing.
        return normalized

    # Split the authority without parsing/re-serialising the rest of the URL.
    # ``urlsplit`` exposes convenient hostname/port properties, but rebuilding
    # from decoded components changes exact spelling. Only the URI scheme and
    # HOSTNAME are case-insensitive. The port and path remain byte-for-byte;
    # Query/fragment suffixes were removed above (and registry clone paths reject
    # them before transport). HTTP credentials and colon-bearing SSH userinfo were
    # removed; executable paths reject the latter because it changes routing. A
    # username-only SSH authority remains because dropping it changes which
    # endpoint Git actually invokes.
    suffix_at = len(rest)
    for delimiter in "/?#":
        found = rest.find(delimiter)
        if found >= 0:
            suffix_at = min(suffix_at, found)
    authority, suffix = rest[:suffix_at], rest[suffix_at:]

    username = ""
    hostport = authority
    userinfo, at, candidate_hostport = authority.rpartition("@")
    if at:
        username = f"{userinfo}@"
        hostport = candidate_hostport
    if hostport.startswith("["):
        # RFC URI IPv6 literals are bracketed. Preserve brackets and the exact
        # non-default port spelling while folding only the literal hostname.
        close = hostport.find("]")
        if close >= 0:
            hostport = f"[{hostport[1:close].lower()}]{hostport[close + 1:]}"
    elif hostport.count(":") <= 1:
        # Zero/one colon is an ordinary hostname with an optional port. More
        # than one is malformed/unbracketed IPv6; do not guess where its host
        # ends because a false equivalence here rebinds an execution grant.
        hostname, colon, port = hostport.rpartition(":")
        if colon:
            hostport = f"{hostname.lower()}:{port}"
        else:
            hostport = hostport.lower()

    return f"{scheme.lower()}://{username}{hostport}{suffix}"


def _has_git_suffix(url: str) -> bool:
    """Whether *url* names its repository with a trailing ``.git``."""

    return _strip_git_target_userinfo(url).rstrip("/").endswith(".git")


def _grant_repository(url: str) -> str:
    """The form an execution grant records: normalized, but keeping a ``.git`` suffix.

    A server may serve different repositories at ``/repo`` and ``/repo.git``, so the
    spelling the operator reviewed is part of what they consent to.
    """

    normalized = _normalize_git_target(url)
    return normalized + ".git" if normalized and _has_git_suffix(url) else normalized


def _same_git_target(a: str, b: str) -> bool:
    """Whether two clone URLs name the same repository."""

    if _git_target_is_unsupported(a) or _git_target_is_unsupported(b):
        return False
    return bool(a) and _normalize_git_target(a) == _normalize_git_target(b)


def _same_git_url_text(a: str, b: str) -> bool:
    """Whether two clone URLs are the same text apart from credentials.

    Stricter than :func:`_same_git_target`, for the URL git fetches an INSTALLED
    app's code from: a server may serve different repositories at ``/repo.git`` and
    ``/repo``, so that fetch must use exactly the URL the app was installed from.
    Credentials select who fetches, not what, so rotating them is not a change.
    """

    if _git_target_is_unsupported(a) or _git_target_is_unsupported(b):
        return False
    return bool(a) and _strip_git_target_userinfo(a) == _strip_git_target_userinfo(b)


# Auth/permission failure classes on the clone-failure surface. The clone
# subprocess merges stderr into stdout (``stderr=STDOUT``), so this classifier
# sees git's auth-failure text. Kept as a STRICT allowlist of known
# auth-refusal phrasings so the credential-posture remedy ("private app repos
# must live inside the registry repo") only fires when withheld credentials
# are a plausible cause — an owner who hits a typo'd branch or a DNS blip must
# NOT be told to restructure their repositories. Matched case-insensitively.
#
# The SSH credential refusal is matched separately by
# :func:`_is_ssh_auth_refusal`, because its method list varies in content and
# order.
_GIT_AUTH_FAILURE_MARKERS = (
    "authentication failed",
    "could not read username",
    "could not read password",
    "access denied",
    "fatal: authentication",
    "terminal prompts disabled",
    "invalid username or password",
)


# Known NON-auth failure classes, mapped to a fixed derived label. This is an
# allowlist emitting a CONSTANT string per class — never a slice of raw git
# output — so no credential-bearing or path-bearing stderr can reach the
# banner (PR-1418 lesson: free-text stderr passthrough cannot be closed by
# shape enumeration). Matched case-insensitively; first match wins.
#: The fixed label a redacted fetch keeps for GitHub's "Repository not found", so
#: the private-repository check in ``gh_credential`` can still read it.
_GIT_REPOSITORY_NOT_FOUND_LABEL = "the repository was not found"

#: libcurl's line for a redirect git refused to follow ("The requested URL returned
#: error: 301"; ``http.followRedirects`` is off on every registry fetch), and the
#: fixed label a redacted fetch keeps for it. :func:`_git_output_is_redirect` reads both.
_GIT_REDIRECT_MARKERS: tuple[str, ...] = tuple(
    f"returned error: {code}" for code in (301, 302, 303, 307, 308)
)
_GIT_REDIRECT_LABEL = "the server answered with a redirect"

_GIT_FAILURE_CLASS_LABELS: tuple[tuple[str, str], ...] = (
    # libcurl's proxy phrasings ("Could not resolve proxy: …", "Received HTTP code
    # 407 from proxy after CONNECT", "CONNECT tunnel failed, response 407", "Proxy
    # CONNECT aborted"). Each carries a space, so no URL path segment matches.
    # Listed before "could not resolve" so a proxy name failure is named as one.
    ("could not resolve proxy", "the proxy host could not be resolved"),
    ("from proxy", "the proxy refused the connection"),
    ("connect tunnel failed", "the proxy refused the connection"),
    ("proxy connect", "the proxy refused the connection"),
    ("could not resolve", "host could not be resolved"),
    ("connection timed out", "the connection timed out"),
    ("connection refused", "the connection was refused"),
    ("network is unreachable", "the network was unreachable"),
    # After the three above: libcurl prefixes them with "Failed to connect to …",
    # and the specific cause is the more useful label.
    ("failed to connect", "the connection failed"),
    ("remote branch", "the requested branch does not exist"),
    # Anchored on git's own ref-error phrasing ("couldn't find remote ref …",
    # "remote ref … does not exist"), NOT the bare token "does not exist": that
    # substring also appears in unrelated failures (e.g. a path/pathspec error),
    # and matching it would mislabel them "the requested ref does not exist".
    # "remote ref" occurs only in git's missing-ref messages, so it stays a
    # precise ref-error signal.
    ("remote ref", "the requested ref does not exist"),
    # Anchored on git/curl/(open|gnu)tls TLS-error phrasing, NOT the bare token
    # "ssl": that substring also appears in a repo URL (e.g. cloning
    # github.com/openssl/openssl, whose stderr echoes the URL), and matching it
    # would mislabel an ordinary auth/not-found failure "a TLS/SSL error
    # occurred" — the exact false-positive class this table guards against.
    # These phrases occur in genuine TLS handshake/verification errors
    # ("SSL certificate problem …", "SSL routines:…", "gnutls_handshake()
    # failed", "TLS handshake failed", "Unsupported SSL backend 'schannel'")
    # and never in a normal repo URL path segment. Deliberately no bare "ssl_"
    # anchor: a repo path like ".../ssl_utils" would match it. Likewise the
    # gnutls anchor carries git's full symbol "gnutls_handshake" rather than the
    # bare library name, so cloning github.com/gnutls/gnutls (whose stderr
    # echoes the URL) is not mislabeled a TLS error.
    ("ssl certificate", "a TLS/SSL error occurred"),
    ("ssl routines", "a TLS/SSL error occurred"),
    ("ssl backend", "a TLS/SSL error occurred"),
    ("gnutls_handshake", "a TLS/SSL error occurred"),
    ("tls handshake", "a TLS/SSL error occurred"),
    *((marker, _GIT_REDIRECT_LABEL) for marker in _GIT_REDIRECT_MARKERS),
    # GitHub's "remote: Repository not found." phrase contains spaces that no
    # repo URL path can match. Last so it cannot shadow a more specific failure;
    # deliberately not bare "not found" or git's URL-bearing fatal line.
    ("repository not found", _GIT_REPOSITORY_NOT_FOUND_LABEL),
)


def _git_output_is_redirect(text: str) -> bool:
    """Whether git *text* (raw, or reduced to a fixed label) says it refused a redirect."""
    low = text.lower()
    return _GIT_REDIRECT_LABEL in low or any(marker in low for marker in _GIT_REDIRECT_MARKERS)


def _git_output_is_auth_shaped(text: str) -> bool:
    """Whether *text* matches a known auth/permission failure class.

    Strict allowlist — see :data:`_GIT_AUTH_FAILURE_MARKERS` and
    :func:`_is_ssh_auth_refusal`. Never echoes *text*; returns only a boolean.
    """
    low = text.lower()
    if _is_ssh_auth_refusal(low):
        return True
    return any(marker in low for marker in _GIT_AUTH_FAILURE_MARKERS)


def _git_output_is_ssh_name_unresolved(text: str) -> bool:
    """Whether *text* holds ssh's own ``ssh: Could not resolve hostname`` line.

    ssh prints it at the start of a line when it resolved the name itself, which
    is what happens when no ssh config route (``ProxyCommand``, ``ProxyJump``, a
    ``Host`` alias) applies. Anchored to the line start so the phrase echoed in a
    URL or a ``remote:`` line does not match. Never echoes *text*.
    """
    return any(
        line.lstrip().startswith("ssh: could not resolve hostname")
        for line in text.lower().splitlines()
    )


#: The labels above that mean the remote was never reached. A credentialed
# transport's output is already reduced to one of these labels, so matching the
# labels covers both the raw and the redacted text. ``"timed out"`` also catches
# the fetch helper's own timeout, the usual symptom of a proxy-only network.
_GIT_NETWORK_FAILURE_MARKERS: tuple[str, ...] = (
    "could not resolve",
    "could not be resolved",
    "from proxy",
    "connect tunnel failed",
    "proxy connect",
    "proxy refused",
    "failed to connect",
    "connection failed",
    "timed out",
    "connection refused",
    "connection was refused",
    "network is unreachable",
    "network was unreachable",
)

#: Fixed text appended to a fetch, pull or clone error when the remote was not
#: reached. A constant: it names the variables to check, never their values, so a
#: proxy URL's ``user:password@`` cannot reach the banner.
_GIT_NETWORK_FAILURE_HINT = "check your network and proxy settings (HTTPS_PROXY, NO_PROXY)"


def _git_network_failure_hint(text: str) -> str:
    """:data:`_GIT_NETWORK_FAILURE_HINT` when *text* says the remote was not reached, else ``""``.

    Never echoes *text*.
    """
    # A `remote:` line is text the server chose to send, not a client-side result.
    low = "\n".join(
        line for line in text.lower().splitlines() if not line.lstrip().startswith("remote:")
    )
    if any(marker in low for marker in _GIT_NETWORK_FAILURE_MARKERS):
        return _GIT_NETWORK_FAILURE_HINT
    return ""


def _redacted_git_failure_class(text: str) -> str:
    """A fixed, derived label for a known non-auth failure class, or ``""``.

    Returns a CONSTANT allowlisted phrase — never a slice of *text* — so no
    credential-bearing or path-bearing subprocess output reaches the banner.
    """
    low = text.lower()
    for marker, label in _GIT_FAILURE_CLASS_LABELS:
        if marker in low:
            return label
    return ""


# Why a registry index fetch failed, as the store listing, the registries list and
# the registry refresh report it to the dashboard, which names a remedy for each.
# A fixed vocabulary, never git's own text. ``dns``: the host name did not resolve,
# which is what a host behind a VPN looks like off the VPN. ``host_key``: ssh does
# not trust the server's host key. ``auth``: the server refused the sign-in, an
# expired SSH certificate or key included. ``no_access``: the server took the
# sign-in but refused that account read access to the repository. ``network``: the
# host could not be reached, a proxy included. ``timeout``: the clone ran past its
# time limit. ``other``: anything else, a repository with no index included.
_FETCH_CAUSE_DNS = "dns"
_FETCH_CAUSE_HOST_KEY = "host_key"
_FETCH_CAUSE_AUTH = "auth"
_FETCH_CAUSE_NO_ACCESS = "no_access"
_FETCH_CAUSE_NETWORK = "network"
_FETCH_CAUSE_TIMEOUT = "timeout"
_FETCH_CAUSE_OTHER = "other"
# A private ``https://github.com`` source that failed the first attempt and could
# not be read through the host's ``gh`` either (see ``gh_credential.py``):
# ``gh_missing`` no trusted ``gh`` on this computer, ``gh_signed_out`` ``gh`` is not
# signed in to github.com, ``gh_no_access`` the signed-in account cannot read the
# repository, ``gh_strict_mode`` the provider-binary policy refuses the retry.
_FETCH_CAUSE_GH_MISSING = "gh_missing"
_FETCH_CAUSE_GH_SIGNED_OUT = "gh_signed_out"
_FETCH_CAUSE_GH_NO_ACCESS = "gh_no_access"
_FETCH_CAUSE_GH_STRICT = "gh_strict_mode"
_GH_FETCH_CAUSES = frozenset(
    {
        _FETCH_CAUSE_GH_MISSING,
        _FETCH_CAUSE_GH_SIGNED_OUT,
        _FETCH_CAUSE_GH_NO_ACCESS,
        _FETCH_CAUSE_GH_STRICT,
    }
)
_REGISTRY_FETCH_CAUSES = frozenset(
    {
        _FETCH_CAUSE_DNS,
        _FETCH_CAUSE_HOST_KEY,
        _FETCH_CAUSE_AUTH,
        _FETCH_CAUSE_NO_ACCESS,
        _FETCH_CAUSE_NETWORK,
        _FETCH_CAUSE_TIMEOUT,
        _FETCH_CAUSE_OTHER,
        *_GH_FETCH_CAUSES,
    }
)

#: A host key ssh refused: an unknown host under ``StrictHostKeyChecking`` and a
#: changed key both end in ``Host key verification failed``.
_GIT_HOST_KEY_FAILURE_MARKERS: tuple[str, ...] = (
    "host key verification failed",
    "remote host identification has changed",
)

#: A proxy that failed, checked before the name lookups below: the credentialed
#: label "the proxy host could not be resolved" also reads as a host lookup.
_GIT_PROXY_FAILURE_MARKERS: tuple[str, ...] = (
    "could not resolve proxy",
    "proxy host could not be resolved",
    "from proxy",
    "connect tunnel failed",
    "proxy connect",
    "proxy refused",
)

#: A host name that did not resolve: ssh's ``Could not resolve hostname``,
#: libcurl's ``Could not resolve host``, the resolver's own wording on glibc and
#: macOS, and the label a credentialed fetch's output is reduced to.
_GIT_DNS_FAILURE_MARKERS: tuple[str, ...] = (
    "could not resolve host",
    "name or service not known",
    "temporary failure in name resolution",
    "nodename nor servname",
    "host could not be resolved",
)

#: A git host's refusal to let the signed-in account read the repository, which
#: ssh relays without a ``remote:`` prefix ("You (...) do not have sufficient
#: permissions to read from this repository"). Not the "does not exist or you do
#: not have permission" kind, which a mistyped path gets too.
_GIT_NO_ACCESS_FAILURE_MARKERS: tuple[str, ...] = ("do not have sufficient permissions",)


def _git_output_is_no_read_access(text: str) -> bool:
    """Whether *text* holds a :data:`_GIT_NO_ACCESS_FAILURE_MARKERS` refusal on a client line.

    A ``remote:`` line is text the server chose to send, so it does not count.
    Never echoes *text*.
    """
    low = "\n".join(
        line for line in text.lower().splitlines() if not line.lstrip().startswith("remote:")
    )
    return any(marker in low for marker in _GIT_NO_ACCESS_FAILURE_MARKERS)


def _classify_registry_fetch_failure(text: str) -> str:
    """The fixed cause, one of ``_REGISTRY_FETCH_CAUSES``, for failed clone output *text*.

    Never echoes *text*. The sign-in check reads the whole output, as
    :func:`_git_output_is_auth_shaped` does for every other caller; the other
    classes read only the client's own lines, because a ``remote:`` line is text
    the server chose to send.
    """
    if _git_output_is_auth_shaped(text):
        return _FETCH_CAUSE_AUTH
    low = "\n".join(
        line for line in text.lower().splitlines() if not line.lstrip().startswith("remote:")
    )
    if any(marker in low for marker in _GIT_HOST_KEY_FAILURE_MARKERS):
        return _FETCH_CAUSE_HOST_KEY
    if any(marker in low for marker in _GIT_PROXY_FAILURE_MARKERS):
        return _FETCH_CAUSE_NETWORK
    if any(marker in low for marker in _GIT_DNS_FAILURE_MARKERS):
        return _FETCH_CAUSE_DNS
    if "no route to host" in low or any(m in low for m in _GIT_NETWORK_FAILURE_MARKERS):
        return _FETCH_CAUSE_NETWORK
    if _git_output_is_no_read_access(text):
        return _FETCH_CAUSE_NO_ACCESS
    return _FETCH_CAUSE_OTHER


def _names_a_missing_ref(output: str) -> bool:
    """Whether git's fetch *output* says the requested ref does not exist.

    Matches git's own ``couldn't find remote ref`` and the fixed label a redacted
    (credentialed) transport reduces it to.
    """
    low = output.lower()
    return "couldn't find remote ref" in low or "the requested ref does not exist" in low


def _with_network_hint(error: str, output: str, *, named: bool = False) -> str:
    """*error*, plus the fixed network/proxy hint when *output* says the remote was not reached.

    *named* means *error* already names the failure class (``Git clone failed: the
    connection timed out``), so only the remedy is added. *output* is only
    classified, never copied into the result.
    """
    hint = _git_network_failure_hint(output)
    if not hint:
        return error
    if named:
        return f"{error}; {hint}"
    if output.strip() == "timed out":
        # The fetch helper's own deadline: the remote may be reachable but slow,
        # so say what was measured. A proxy-only network looks exactly like this.
        return f"{error}: timed out; {hint}"
    return f"{error}: could not reach the remote; {hint}"


def _with_redirect_hint(error: str, output: str) -> str:
    """*error*, plus what to do when *output* says git refused an HTTP redirect."""
    if not _git_output_is_redirect(output):
        return error
    return (
        f"{error}: the server redirects, and app fetches do not follow redirects; "
        "list the repository's current URL in the registry"
    )


#: The slug and fixed sentence for a credential-free (index-originated) fetch of an
#: ssh remote whose host name ssh could not resolve. That fetch reads no ssh config
#: (:func:`anonymous_git_env`) and the strict sandbox hides ``~/.ssh``, so a host the
#: operator reaches only through an ssh config route falls back to DNS. A constant,
#: so no git output or URL reaches the banner; the proxy hint is left out because
#: ssh never reads those variables.
_STRICT_SSH_ROUTE_CODE = "git_clone_failed_strict_ssh_route"
_STRICT_SSH_ROUTE_ERROR = (
    "The app's git host could not be resolved. This App Store install fetches the "
    "app without credentials in the strict sandbox, which hides ~/.ssh, so "
    "~/.ssh/config (ProxyCommand, ProxyJump, Host aliases) and the ssh-agent are "
    "not used. If this host is reachable only through your ssh config, clone the "
    "repository from your own shell and run `kirocrew app install <dir>`."
)
#: The same refusal for a registry row an operator grant could still lift
#: (:func:`sources._registry_grantable`). ``install_from_registry`` picks it;
#: every clone, pull and fetch in ``checkout`` returns the sentence above.
_STRICT_SSH_ROUTE_REGISTRY_ERROR = (
    f"{_STRICT_SSH_ROUTE_ERROR} Or trust this registry in Settings > Security > "
    "Registry trust: later installs from it then clone with your own git and ssh "
    "setup and run their install scripts."
)


def _strict_ssh_route_failure(git_url: str, output: str, name: str) -> dict[str, Any] | None:
    """The strict-tier refusal when ssh could not resolve *git_url*'s host, else None.

    Only for a fetch that ran credential-free in the strict sandbox; the caller
    decides that. *output* is only classified, never copied into the result.
    """
    if not (_is_ssh_git_url(git_url) and _git_output_is_ssh_name_unresolved(output)):
        return None
    return {
        "ok": False,
        "name": name,
        "code": _STRICT_SSH_ROUTE_CODE,
        "error": _STRICT_SSH_ROUTE_ERROR,
    }
