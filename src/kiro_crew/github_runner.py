"""Shared hardened runner for the GitHub CLI (``gh``).

Single source of the gh TRUST POLICY — binary validation, resolution order,
and the child-environment key set — for every ``gh``-spawning surface: the
dashboard's PR sidebar (``dashboard/handlers/source_providers.py``), the app
registry's private-source fetch (``apps/registry_pipeline/gh_credential.py``), and
the ``gh`` an app runs through its context (``apps/github_cli_sdk.py``,
``ctx.github_cli``). Without one home each carries its own copy of the
hardened-runner pattern, so a hardening fix has to land in three places and a
missed copy silently keeps the weaker guard.

Spawning is shared for the sync callers only: the registry fetch and the app
``gh`` seam route every spawn through :func:`run_gh` below, while the sidebar keeps its
own async, sandbox-routed, output-bounded spawn (``_run_json``) and consumes
only this module's validation/candidates/env-key policy. A spawn-level
hardening change must therefore land in ``run_gh`` AND ``_run_json`` — two
places, down from four, with the policy itself in one.

The shared pieces:

* **Trusted-binary resolution** — :func:`validate_provider_executable` and
  :func:`provider_executable_candidates` (the policy that refuses a binary
  owned by another user, a world-writable one, or one inside the
  agent-writable project/workspace tree), plus :func:`resolve_gh`, the
  caller-facing resolver with override-env and caching semantics.
* **Minimal child environment** — :func:`gh_env`, the one canonical
  passthrough list of gh-scoped auth/network/TLS variables on top of the
  platform's safe-key base. Ambient SSH-agent/git-ssh identity is stripped:
  ``gh api`` authenticates with its own token/config over HTTPS and has no
  business presenting the gateway's ssh identity.
* **The sync spawn chokepoint** — :func:`run_gh`, which enforces a validated
  absolute binary, the minimal env, a bounded timeout, and a SEL audit event
  on success, failure, and timeout for every sync app-side caller.
* **URL parsing** — :func:`parse_github_repo_url` and :class:`RepoUrlError`.

This module MUST NOT import ``kiro_crew.dashboard.*`` (at module scope or
lazily): it exists to dissolve that cross-layer dependency. Heavy runtime deps
(``kiro_crew.sel``, ``kiro_crew.apps.registry``, ``kiro_crew.config.loader``)
are imported lazily inside functions, so a caller that only parses a repository
URL or validates a binary does not load the runtime.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlparse

from kiro_crew import platform_compat, windows_acl

logger = logging.getLogger(__name__)


class SetupError(RuntimeError):
    """``gh`` is missing or unusable on this host — a setup problem the user
    must fix (install / sign in / fix an override path), distinct from a
    transient API failure. Callers wrap this into their own error taxonomy
    (``SourceProviderError``, for one) so route-level handlers and UI treatment are
    untouched.

    ``reason`` is an optional fixed, credential-free word (for example
    ``executable_not_found`` or ``executable_untrusted``) an audit row can
    record without copying the message, which may name a path.
    """

    def __init__(self, *args: object, reason: str = "") -> None:
        super().__init__(*args)
        self.reason = reason


class RepoUrlError(ValueError):
    """Raised when a repo URL is not a well-formed, supported provider URL.

    Callers map this to HTTP 400 (bad client input), as distinct from an
    upstream provider failure (502).
    """


# Opt-in hardening for shared/multi-tenant hosts: restore the historical rule
# that a provider CLI must be root-owned and unwritable by the gateway user.
# Off by default — see validate_provider_executable for the current policy.
STRICT_PROVIDER_BIN_ENV = "KIROCREW_PROVIDER_BIN_STRICT"
TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
# Well-known POSIX install dirs searched (in order) before the ambient PATH. Shared
# by every gh/glab-spawning surface so all panels accept exactly the same set
# of CLI locations and never drift.
PROVIDER_EXECUTABLE_DIRS = (
    "/usr/local/libexec/kirocrew",
    "/usr/libexec/kirocrew",
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/usr/bin",
    "/home/linuxbrew/.linuxbrew/bin",
)
PROVIDER_EXECUTABLE_CANDIDATES = {
    executable: tuple(f"{directory}/{executable}" for directory in PROVIDER_EXECUTABLE_DIRS)
    for executable in ("gh", "glab", "az")
}


def gitlab_ambient_token_allowed(host: str) -> bool:
    """Whether the unscoped ambient GitLab token may reach *host*.

    ``GITLAB_TOKEN`` has no host binding. Self-managed instances authenticate
    through glab's per-host config instead, so a gitlab.com token cannot be
    presented to a different server.
    """
    return host.casefold() == "gitlab.com"


# Windows equivalents of the well-known dirs above, as the *subdirectory* each
# installer creates under a Program Files root. Expanded at call time rather
# than at import, because the roots come from the environment. These lead the
# ambient PATH for the same reason the POSIX list does: a machine-wide install
# is SYSTEM/Administrators-owned, so it should win over a user-writable shim
# that happens to sit earlier on PATH.
WINDOWS_PROVIDER_EXECUTABLE_SUBDIRS = {
    "gh": ("GitHub CLI",),
    "glab": ("GitLab CLI", "glab"),
    "az": (os.path.join("Microsoft SDKs", "Azure", "CLI2", "wbin"),),
}
# winget package ids for the Windows arm of the provider setup guidance; the
# POSIX text says ``brew install <exe>`` where none of brew/apt runs.
PROVIDER_WINGET_ID = {
    "gh": "GitHub.cli",
    "glab": "GLab.GLab",
}
WINDOWS_PROGRAM_ROOT_VARS = ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)")

# Generic operator override for the gh binary, honored by every caller after
# any caller-specific override of its own.
GH_BIN_ENV = "KIROCREW_GH_BIN"
PROVIDER_CLI_OVERRIDE_ENV = {
    "gh": GH_BIN_ENV,
    "glab": "KIROCREW_GLAB_BIN",
    "az": "KIROCREW_AZ_BIN",
}

# Parent-prevalidated gh channel for sandboxed children. A Linux script-cron
# sandbox maps only the gateway's own uid into its user namespace, so every
# root-owned path component (`/`, `/usr`, `/home`) stats as the overflow uid
# 65534 and the ownership walk in validate_provider_executable refuses ANY gh
# on the host -- the uid signal is destroyed, not merely inconvenient. The
# gateway therefore runs the FULL validation outside the sandbox (real uids)
# and hands the child `<launch path>|<st_dev>:<st_ino>`: the path gh is
# launched by, which is its resolved path or a multicall link the validation
# keeps, and the identity of the file that path reaches. The child re-checks
# everything the namespace leaves intact (regular file, executable, not
# world-writable, outside the agent-writable tree) plus the device:inode
# identity pin, which closes the swap-between-validate-and-exec window the
# skipped ownership walk would otherwise reopen, a repointed link included.
# Private (underscore) because only the script-cron spawn path may set it; a
# set-but-malformed value fails loudly like the operator overrides above.
GH_PREVALIDATED_ENV = "_KIROCREW_GH_PREVALIDATED"

# gh's own auth + network/TLS vars, forwarded (when present) on top of the
# platform's minimal safe-key base; everything else in the parent env is
# dropped. This is the canonical union for every gh spawn path — each key is
# gh-scoped auth/network/TLS config, so the union adds no new secret class to
# the child.
GH_ENV_PASSTHROUGH = (
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "GH_HOST",
    "GH_CONFIG_DIR",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "all_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
)

# A session-bus address no D-Bus client library can open: ``disabled`` is not a
# transport libdbus, godbus or GDBus registers, so each rejects the entry at
# parse or dispatch time ("Unknown address type", "invalid or unsupported
# transport", "Unknown or unsupported transport") without a connect and without
# spawning anything. It is the value :func:`session_bus_address` hands a provider
# CLI child when the user bus does not exist, and the spelling Chromium uses for
# the same purpose. It must stay non-empty: every one of those libraries, and
# ``sandbox.cgroup_scope_bus_env``, reads an EMPTY value as unset.
INERT_SESSION_BUS_ADDRESS = "disabled:"

#: The user bus's conventional location. GDBus looks at ``$XDG_RUNTIME_DIR/bus``;
#: godbus hard-codes ``/run/user/<uid>/bus`` whatever the variable says; both
#: coincide on an ordinary login, and the resolver checks both so a provider child
#: keeps whichever socket its own library would have found.
_USER_BUS_SOCKET_NAME = "bus"


def _user_bus_socket_candidates() -> tuple[str, ...]:
    """The paths the D-Bus client libraries look at for the user bus, most specific first.

    ``$XDG_RUNTIME_DIR/bus`` when the gateway has the variable (what GDBus and
    sd-bus derive), then ``/run/user/<uid>/bus`` (what godbus derives from the uid
    alone). Empty where there is no uid to derive a path from (Windows).
    """
    candidates: list[str] = []
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir:
        candidates.append(os.path.join(runtime_dir, _USER_BUS_SOCKET_NAME))
    uid = platform_compat.effective_uid()
    if uid is not None:
        candidates.append(f"/run/user/{uid}/{_USER_BUS_SOCKET_NAME}")
    return tuple(dict.fromkeys(candidates))


def session_bus_address() -> str | None:
    """The explicit ``DBUS_SESSION_BUS_ADDRESS`` an allowlist-built provider CLI child gets.

    Applied by the builders that assemble a provider-CLI environment from an
    allowlist (:func:`gh_env`, ``monitoring.provider_cli.provider_cli_env`` and the
    dashboard source-provider runner). A spawn
    that inherits the scrubbed gateway environment instead keeps the gateway's own
    bus locators and is not in this class.

    gh and glab ask the Secret Service for a stored token through go-keyring over
    godbus, and az (with ``core.encrypt_token_cache``) through MSAL's libsecret
    over GDBus. Every one of those libraries, handed an unset or EMPTY
    ``DBUS_SESSION_BUS_ADDRESS``, first looks for the user bus at its standard
    path and, failing that, execs ``dbus-launch``: a private ``dbus-daemon`` that
    activates ``gnome-keyring-daemon``, neither of which exits with the CLI, so a
    timer-driven poller leaks one pair per probe until the user's D-Bus and
    process limits run out. The strict allowlists never carry the variable, and
    the cgroup scope's ``env -u`` shim drops the one it forwards to the wrapper,
    so without this pin every child starts that search from nothing.

    This resolves the search ONCE, in the parent, to an explicit answer the child
    cannot widen: the first :func:`_user_bus_socket_candidates` path that is a
    socket, else :data:`INERT_SESSION_BUS_ADDRESS`. An explicit ``unix:path=``
    entry that cannot connect is a failed connect in all three libraries, never a
    fallback to autolaunch (autolaunch is its own address method, taken only when
    the address names it, or, in godbus and GDBus, only when discovery returned
    nothing, which an explicit value pre-empts). The parent's own
    ``DBUS_SESSION_BUS_ADDRESS`` value is deliberately not consulted: nothing
    ambient is forwarded, only the standard paths for this uid, which the child
    would have reached by itself. The result is a fixed value placed on the
    child environment the way ``NO_COLOR`` and ``PATH`` already are, not an
    allowlist key. ``None`` only where there is no uid to derive a path from
    (Windows), and the caller leaves the variable unset there. A stat per
    candidate on a runtime directory is the only filesystem work, the same
    stat-only budget the cgroup-scope probe already spends on the loop.
    """
    candidates = _user_bus_socket_candidates()
    if not candidates:
        return None
    for path in candidates:
        try:
            if stat.S_ISSOCK(os.stat(path).st_mode):
                return f"unix:path={_escape_bus_address_value(path)}"
        except OSError:
            continue
    return INERT_SESSION_BUS_ADDRESS


def _escape_bus_address_value(value: str) -> str:
    """Percent-escape *value* as the D-Bus address spec requires.

    The spec's optionally-escaped set (``[A-Za-z0-9_/.\\-]``) passes unchanged;
    every other byte becomes ``%XX``. The bytes are the path's own
    (``os.fsencode``, so a surrogate-escaped undecodable name round-trips rather
    than raising), and every library unescapes before use, so a runtime directory
    with a space or a comma in it still names the right socket.
    """
    out: list[str] = []
    for byte in os.fsencode(value):
        char = chr(byte)
        if char.isascii() and (char.isalnum() or char in "_/.-"):
            out.append(char)
        else:
            out.append(f"%{byte:02X}")
    return "".join(out)


def apply_session_bus_address(env: dict[str, str]) -> dict[str, str]:
    """Pin :func:`session_bus_address` on *env* in place and return it.

    Applied by every provider-CLI environment builder before the spawn, and
    unconditionally rather than with ``setdefault``: the allowlists never admit
    the key, so any value already there could only be an inherited ambient one.
    """
    address = session_bus_address()
    if address is None:
        env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    else:
        env["DBUS_SESSION_BUS_ADDRESS"] = address
    return env


# Ambient identity a gh child must never inherit: `gh api` authenticates with
# its own token/config over HTTPS, so the gateway's ssh agent socket and git
# ssh overrides are pure surplus credential surface. Compared upper-cased for
# the same reason registry.anonymous_git_env folds: on Windows os.environ
# yields upper-cased keys, and a missed match here would PASS a credential.
_AMBIENT_CREDENTIAL_ENV_KEYS = frozenset(
    {"SSH_AUTH_SOCK", "SSH_AGENT_PID", "GIT_SSH", "GIT_SSH_COMMAND"}
)


def path_parents(path: Path) -> list[Path]:
    """Return every parent through the filesystem root, LEXICALLY.

    Names each ancestor spelling and never a symlink hop, so it serves the
    Windows ACL chain in :func:`validate_provider_executable` only, where
    :func:`windows_link_hop_dirs` adds the hops; the POSIX provenance walk there
    enumerates with :func:`kiro_crew.platform_compat.traversed_components`,
    which visits every directory the walk actually reads.
    """
    parents: list[Path] = []
    current = path.parent
    while True:
        parents.append(current)
        if current.parent == current:
            return parents
        current = current.parent


# Windows' own limit on reparse points expanded in one path resolution.
_MAX_WINDOWS_LINK_HOPS = 63
# Windows' extended-length ("verbatim") path prefix, ``\\?\``.
_VERBATIM_PREFIX = "\\\\?\\"


def windows_link_hop_dirs(path: Path) -> list[Path]:
    r"""Each directory a link chain from *path* reads after its first hop.

    The Windows ACL chain is the lexical parents of the original and the
    resolved spellings, which never name the middle of a chain: for
    ``C:\bin\gh.exe -> D:\mid\gh.exe -> C:\real\gh.exe`` the walk reads
    ``D:\mid``, and whoever can write ``D:\mid`` can retarget the launch. This
    follows the chain the way the OS expands it: the first link (symlink or
    junction) in the current spelling is replaced by its target, and from the
    second link on, the directory holding it and that directory's ancestors are
    returned. The first link's directories are the original spelling's own
    parents, which the caller already asks.

    It only ADDS directories to the two chains the callers ask, so a chain it
    cannot follow (an unreadable link, more hops than Windows allows) ends the
    walk with what it found and leaves the two chains as they were. A relative
    target is joined onto the directory holding its link, as the OS does.

    An extended-length target (``\\?\D:\mid.\gh.exe``) is kept verbatim, never
    folded to its plain spelling: the plain spelling drops a trailing dot or
    space and so names a different directory, and the directory returned must
    be the one the link really reads. ``..`` in a verbatim spelling is a name,
    not a step up, so the walk stops there.
    shortcut: a verbatim target that names no drive or UNC share (a volume
    mount point's ``\\?\Volume{...}``) ends the walk too; follow it if mount
    points in a provider chain come up.
    """
    found: list[Path] = []
    spelling = os.path.normpath(str(path))
    for hop in range(_MAX_WINDOWS_LINK_HOPS):
        parts = Path(spelling).parts
        if not parts:
            return found
        current = parts[0]
        verbatim = current.startswith(_VERBATIM_PREFIX)
        for index, name in enumerate(parts[1:], start=1):
            if name == os.pardir:
                if verbatim:
                    return found
                current = os.path.dirname(current)
                continue
            candidate = os.path.join(current, name)
            if os.path.islink(candidate) or os.path.isjunction(candidate):
                break
            current = candidate
        else:
            return found
        if hop:
            found += [p for p in path_parents(Path(candidate)) if p not in found]
        try:
            target = os.readlink(candidate)
        except OSError:
            return found
        if target.startswith(_VERBATIM_PREFIX):
            rest = target[len(_VERBATIM_PREFIX) :]
            if rest[1:2] != ":" and not rest.upper().startswith("UNC\\"):
                return found
        spelling = os.path.join(current, target, *parts[index + 1 :])
        if not os.path.isabs(spelling):
            # A drive-relative target (``D:x``) names a directory through the
            # process's per-drive cwd, which this walk cannot model.
            return found
    return found


def strict_provider_bins() -> bool:
    """True when the operator opted into the root-owned-only provider policy."""
    return os.environ.get(STRICT_PROVIDER_BIN_ENV, "").strip().lower() in TRUTHY_ENV_VALUES


def agent_writable_roots() -> tuple[Path, ...]:
    """Trees the agent itself writes: the active project checkout and the LLM
    workspace root (worktrees, venvs, scratch files, downloaded repos).

    A provider CLI resolved inside one of these is refused — a repo-planted
    ``gh`` shim is the substitution vector the model itself controls, and it is
    the same check codex applies to its own sandbox helper (reject a binary
    found inside the workspace, accept anything else).
    """
    raw_roots = [os.environ.get("KIROCREW_PROJECT_DIR")]
    try:
        from kiro_crew.config.loader import workspace_root

        raw_roots.append(str(workspace_root()))
    except Exception:  # pragma: no cover - config unavailable in isolation
        logger.debug("workspace root unavailable for provider CLI validation", exc_info=True)
    roots: list[Path] = []
    for raw in raw_roots:
        if not raw:
            continue
        try:
            # Spelled without Windows' ``\\?\`` prefix; callers fold their side
            # the same way, so the two spellings of one path compare equal.
            roots.append(platform_compat.strip_extended_length_prefix(Path(raw).resolve()))
        except OSError:
            continue
    return tuple(roots)


def _single_id_userns_overflow_uid() -> int | None:
    """The overflow uid when uid 0 is a user-namespace alias for one outside uid.

    ``/proc/self/uid_map`` holds one line, ``0 <outside> 1`` with ``outside``
    not 0. The gateway and the agent's sandboxed shell both run as that uid 0,
    so a file the namespace root owns is a file the agent can rewrite, and every
    other account, the host's root included, shows as the overflow uid.
    ``None`` for the identity map, a multi-id map, or a map or overflow uid that
    cannot be read or parsed.
    """
    uid_map = platform_compat._read_uid_map("self")
    if uid_map is None or uid_map.count(b"\n") != 1 or not uid_map.endswith(b"\n"):
        return None
    fields = uid_map.split()
    if len(fields) != 3 or not all(field.isdigit() for field in fields):
        return None
    inside, outside, count = (int(field) for field in fields)
    if (inside, count) != (0, 1) or outside == 0:
        return None
    overflow = platform_compat._linux_overflow_uid()
    return None if overflow in (None, 0) else overflow


def _root_gateway_userns_policy(geteuid, *, strict: bool) -> int | None:
    """Decide once, at a validator's entry, how a gateway running as uid 0 is checked.

    Returns the overflow uid for a single-id namespace root in relaxed mode,
    ``None`` for an ordinary gateway, and raises the root-gateway refusal for
    every other uid 0, strict mode included: no owner a single-id namespace can
    show passes the strict rule. The walk uses the returned value for every
    component and never reads the map again.
    """
    if geteuid() != 0:
        return None
    overflow = None if strict else _single_id_userns_overflow_uid()
    if overflow is None:
        raise ValueError("provider execution is disabled for a root gateway")
    return overflow


# Where a distribution installs its own programs. In a single-id namespace the
# host's root and every other unmapped account show as one overflow uid, so a
# component owned by that uid is admitted only as ``/``, ``/usr``, or inside one
# of these trees. ``/usr/local``, ``/opt`` and homes are never among them.
#
# Residual risk: nothing inside the namespace tells the host's root from another
# host account. A file another host account owns and can rewrite, placed or
# mounted at one of these paths (for example ``/usr/bin/gh``) by whoever set up
# the mounts, is admitted. The rule rests on those paths holding only files the
# host's root installed.
_USERNS_SYSTEM_TREES = tuple(
    Path(os.sep, *parts)
    for parts in (
        ("bin",),
        ("sbin",),
        ("lib",),
        ("lib32",),
        ("lib64",),
        ("libx32",),
        ("usr", "bin"),
        ("usr", "sbin"),
        ("usr", "lib"),
        ("usr", "lib32"),
        ("usr", "lib64"),
        ("usr", "libx32"),
        ("usr", "libexec"),
    )
)
_USERNS_SYSTEM_DIRS = frozenset({Path(os.sep), Path(os.sep, "usr")})


def _in_userns_system_tree(path: Path) -> bool:
    """True for ``/``, ``/usr`` and anything inside :data:`_USERNS_SYSTEM_TREES`."""
    if path in _USERNS_SYSTEM_DIRS:
        return True
    return any(path == tree or tree in path.parents for tree in _USERNS_SYSTEM_TREES)


def _check_single_id_userns_component(
    path: Path, path_stat: os.stat_result, *, label: str, strict: bool, overflow: int
) -> None:
    """Ownership policy for one component when uid 0 is a single-id namespace root.

    A world-writable file or non-sticky directory keeps the ordinary
    "world-writable" refusal. A namespace-root-owned component is agent-writable
    and refused. A component owned by the *overflow* uid is admitted only in
    relaxed mode, only when the gateway cannot write it, and only at ``/``,
    ``/usr`` or inside a system tree (see the residual risk above). Every other
    refusal ends in "in a user namespace", which the AWS refusal classifier reads
    as the root-gateway case.
    """
    mode = path_stat.st_mode
    if mode & stat.S_IWOTH and not (stat.S_ISDIR(mode) and mode & stat.S_ISVTX):
        raise ValueError(f"{label} is world-writable")
    if path_stat.st_uid == 0:
        raise ValueError(f"{label} is writable by the agent in a user namespace")
    if path_stat.st_uid != overflow:
        raise ValueError(
            f"{label} owner uid {path_stat.st_uid} is unverifiable in a user namespace"
        )
    if strict:
        raise ValueError(f"{label} owner is unverifiable in a user namespace")
    if path_stat.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or os.access(path, os.W_OK):
        raise ValueError(f"{label} is writable by the gateway user in a user namespace")
    if not _in_userns_system_tree(path):
        raise ValueError(f"{label} is outside the system directories in a user namespace")


def _check_component(
    path: Path, *, label: str, uid: int, strict: bool, userns_overflow: int | None
) -> None:
    """One POSIX component check, under the policy the validator chose at entry.

    *userns_overflow* is what :func:`_root_gateway_userns_policy` returned; when
    set, the single-id namespace rule applies, otherwise
    :func:`check_provider_path_component`.
    """
    if userns_overflow is None:
        check_provider_path_component(path, label=label, uid=uid, strict=strict)
        return
    try:
        path_stat = path.stat()
    except OSError as exc:
        raise ValueError("executable hierarchy is not accessible") from exc
    _check_single_id_userns_component(
        path, path_stat, label=label, strict=strict, overflow=userns_overflow
    )


def check_provider_path_component(path: Path, *, label: str, uid: int, strict: bool) -> None:
    """Apply the POSIX ownership/permission policy to one path component."""
    try:
        path_stat = path.stat()
    except OSError as exc:
        raise ValueError("executable hierarchy is not accessible") from exc
    if strict:
        if path_stat.st_uid != 0:
            raise ValueError(f"{label} is not root-owned")
        if path_stat.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or os.access(path, os.W_OK):
            raise ValueError(f"{label} is writable by the gateway user")
        return
    # Relaxed policy: the gateway user's own installs are fine; a binary owned
    # by a third account or writable by the whole host is not.
    if path_stat.st_uid not in (0, uid):
        raise ValueError(f"{label} is owned by another user (uid {path_stat.st_uid})")
    if path_stat.st_mode & stat.S_IWOTH:
        # A world-writable DIRECTORY is tolerated when it is sticky (`/tmp`,
        # 1777): only the owner may replace an entry, so the uid check above
        # still decides. Without the sticky bit any local account can swap the
        # entry out, and a world-writable FILE can be rewritten in place.
        if not (stat.S_ISDIR(path_stat.st_mode) and path_stat.st_mode & stat.S_ISVTX):
            raise ValueError(f"{label} is world-writable")


def check_provider_path_component_windows(
    path: Path,
    *,
    label: str,
    me_sid: str,
    strict: bool,
    trust_owner_rights: bool = False,
    volume_root: bool = False,
) -> None:
    """Apply the same policy to one path component, read from its Windows ACL.

    Same two questions as the POSIX walk — is this owned by a third account,
    and can anything outside the trusted set replace it — answered from the
    security descriptor because ``st_uid`` and the mode bits carry no
    information on Windows (see :mod:`kiro_crew.windows_acl`).

    *me_sid* is the gateway user's SID, the analog of ``uid``. Note that an
    administrator's own SID is covered by ``S-1-5-32-544`` regardless, exactly
    as POSIX trusts ``uid 0``.

    *trust_owner_rights* adds Owner Rights (``S-1-3-4``) to the trusted set, on
    top of the well-known machine SIDs and (in relaxed mode) *me_sid*. The
    staging-ancestor walk sets it: its chain runs over the data home, which
    ``ensure_data_home`` locks down with an inheritable owner-only DACL whose
    grants are ``(S-1-3-4, me)`` — so Owner Rights on that chain is this account's
    own lockdown, not a foreign writer. The provider-executable walk leaves it
    off and keeps its stricter set.

    *volume_root* marks a component that is a VOLUME ROOT (``C:\\``, ``D:\\``). A
    volume root is not an entry in any directory on this host, so it cannot be
    renamed or deleted and a plain ``DELETE`` right on it swaps nothing. On such a
    node a writer whose only substitution right is ``DELETE`` is dropped; every
    other right (``FILE_DELETE_CHILD``, ``WRITE_DAC``, ``WRITE_OWNER``,
    ``GENERIC_ALL``) still refuses, since those do give a child-swap vector. Every
    walk sets it for the one node that is its own anchor (``node == Path(node.anchor)``).

    The component must also sit on a **local volume**, which arrives on the
    descriptor as ``volume_is_local`` rather than as a second platform call from
    here. ``WELL_KNOWN_TRUSTED_SIDS`` holds machine-local alias SIDs --
    ``S-1-5-18`` and ``S-1-5-32-544`` are the same string on every machine and
    denote a different principal on each -- so the descriptor of a file on a
    remote share names the FILE SERVER's SYSTEM and Administrators, and trusting
    them would mean "whoever administers that server may replace the binary this
    gateway executes". Both remote shapes are covered, including the mapped
    network drive (``Z:\\gh.exe``) that path inspection alone cannot tell from a
    local disk.

    Keeping that read inside :func:`windows_acl.describe` is what leaves this
    function a pure decision over one dataclass, so the policy stays testable on
    a non-Windows runner.
    """
    try:
        security = windows_acl.describe(path)
    except windows_acl.AclUnavailable as exc:
        # An unreadable ACL is a refusal: a trust check that cannot see the
        # descriptor has not cleared anything.
        raise ValueError(f"{label} security descriptor is unreadable: {exc}") from exc

    if not security.volume_is_local:
        raise ValueError(
            f"{label} is not on a local volume; the trust policy's well-known SIDs "
            "are machine-local and carry no meaning off this host"
        )

    if security.null_dacl:
        raise ValueError(f"{label} has a NULL DACL, which grants everyone full control")
    if security.unparsable_ace_types:
        types = ",".join(str(t) for t in security.unparsable_ace_types)
        raise ValueError(f"{label} carries ACE types this policy cannot evaluate (type {types})")

    trusted = set(windows_acl.WELL_KNOWN_TRUSTED_SIDS)
    if trust_owner_rights:
        # Owner Rights (S-1-3-4) is read from the one constant ensure_data_home
        # builds the lockdown DACL from, so the walk trusts exactly what the
        # lockdown writes rather than a second spelling of the literal.
        trusted.add(platform_compat._OWNER_RIGHTS_SID)
    if strict:
        # Strict mode is the analog of "root-owned and unwritable by the
        # gateway user": the machine, not the user, must own and control it.
        if security.owner_sid not in trusted:
            raise ValueError(
                f"{label} is not owned by the system "
                f"(owner {security.owner_name}, {security.owner_sid})"
            )
    else:
        trusted.add(me_sid)
        if security.owner_sid not in trusted:
            raise ValueError(
                f"{label} is owned by another account "
                f"({security.owner_name}, {security.owner_sid})"
            )

    offenders = [writer for writer in security.writers if writer.sid not in trusted]
    if volume_root:
        # A volume root is not an entry in any directory on this host, so it
        # cannot itself be renamed or deleted: ``DELETE`` on the root grants its
        # holder no way to swap anything. Replacing a CHILD of the root needs
        # ``FILE_DELETE_CHILD`` on the root (or ``DELETE``/``WRITE_DAC``/
        # ``WRITE_OWNER`` on the child, which the child's own node check sees),
        # so a writer whose ONLY substitution right on the root is ``DELETE``
        # offers no vector and is dropped here. Every other right --
        # ``FILE_DELETE_CHILD``, ``WRITE_DAC``, ``WRITE_OWNER``, ``GENERIC_ALL`` --
        # still refuses. This matters because a secondary NTFS volume's stock ACL
        # grants ``Authenticated Users`` Modify (which includes ``DELETE`` but not
        # ``FILE_DELETE_CHILD``) on the drive root, and a data home relocated
        # directly under that root is safe yet was refused there.
        offenders = [writer for writer in offenders if writer.rights != ("DELETE",)]
    if offenders:
        joined = "; ".join(writer.describe() for writer in offenders)
        raise ValueError(f"{label} can be replaced by {joined}")


def _root_alone_can_change(path: Path, *, uid: int, userns_overflow: int | None = None) -> bool:
    """Whether *path* passes the strict component policy: owned by root and not
    writable by the gateway user, so nothing short of root can replace it.

    An unreadable component raises like the rest of the walk instead of
    answering either way.
    """
    try:
        path.stat()
    except OSError as exc:
        raise ValueError("executable hierarchy is not accessible") from exc
    try:
        # In a single-id namespace the relaxed namespace rule is the one that
        # names root's alone: an unwritable, overflow-owned system tree.
        _check_component(
            path,
            label="component",
            uid=uid,
            strict=userns_overflow is None,
            userns_overflow=userns_overflow,
        )
    except ValueError:
        return False
    return True


def _who_can_change(path: Path, *, uid: int) -> tuple[bool, bool]:
    """Who besides root can change *path*: ``(gateway_user, anyone_else)``.

    The gateway user can when it owns the component or may write to it. Write
    access to a sticky directory someone else owns does not count, because only
    an entry's owner may replace that entry there. Anyone else can when a third
    account owns the component, its mode lets everyone write to it, or it carries
    a group write bit that
    :func:`kiro_crew.platform_compat.group_write_admits_another_account` finds
    admitting another account: a group holding anyone besides the gateway user,
    an ACL entry granting another account write, or anything that question cannot
    read. A group bit counts even for a group the gateway user belongs to, since
    that group may have other members; on a host with user-private groups, where
    a per-user install's directories are group-writable to a group holding that
    user alone, the bit is the gateway user's own.

    An unreadable component raises like the rest of the walk instead of
    answering either way.
    """
    try:
        path_stat = path.stat()
    except OSError as exc:
        raise ValueError("executable hierarchy is not accessible") from exc
    mode = path_stat.st_mode
    sticky_directory = stat.S_ISDIR(mode) and bool(mode & stat.S_ISVTX)
    gateway_user = path_stat.st_uid == uid or (not sticky_directory and os.access(path, os.W_OK))
    anyone_else = (
        path_stat.st_uid not in (0, uid)
        or bool(mode & stat.S_IWOTH)
        or (
            bool(mode & stat.S_IWGRP)
            and platform_compat.group_write_admits_another_account(path, path_stat.st_gid)
            is not None
        )
    )
    return gateway_user, anyone_else


def _group_write_note(path: Path, *, uid: int) -> str:
    """Whom the group write bit on *path* admits, as a suffix for a warning that
    names *path*, or ``""`` when that bit is not why another account can change it.

    The uid and mode the warning prints already show ownership and a write bit
    for everyone. A group bit does not say whose it is, so this names that, and
    the ``chmod`` that removes the bit when the gateway user owns *path*. With an
    ACL the group bits are its mask, so that ``chmod`` also takes the write from
    every named entry.
    """
    try:
        info = path.stat()
    except OSError:
        return ""
    mode = stat.S_IMODE(info.st_mode)
    if info.st_uid not in (0, uid) or mode & stat.S_IWOTH or not mode & stat.S_IWGRP:
        return ""
    admits = platform_compat.group_write_admits_another_account(path, info.st_gid)
    if admits is None:
        return ""
    note = f": its group write bit admits {admits}"
    if info.st_uid == uid:
        note += f" (chmod g-w {shlex.quote(str(path))} removes it)"
    return note


def _symlink_owner(link: Path) -> int:
    """The uid owning the symlink *link* itself, not whatever it points at.

    An unreadable link raises like the rest of the walk instead of answering
    either way.
    """
    try:
        return link.lstat().st_uid
    except OSError as exc:
        raise ValueError("executable hierarchy is not accessible") from exc


def _ownership_note(path: Path) -> str:
    """``uid N, mode 0NNN`` of *path* for an operator-facing message, or
    ``unreadable`` when it cannot be read."""
    try:
        info = path.stat()
    except OSError:
        return "unreadable"
    return f"uid {info.st_uid}, mode {stat.S_IMODE(info.st_mode):04o}"


def _acl_writes_show_in_mode_bits() -> bool:
    """Whether this platform's own ACLs show every write they grant in the mode bits.

    On Linux a POSIX ACL entry's write lands in the group bits through the ACL
    mask, so every check that reads the mode bits sees it. Elsewhere, macOS
    included, an ACL entry can grant write without touching the mode bits, and
    the standard library reads none, so no ownership check here can rule such a
    writer out.
    """
    return platform_compat.IS_LINUX


# Why a differently named link is launched by its resolved path where
# :func:`_acl_writes_show_in_mode_bits` is false. It names no component.
_UNSEEN_ACL_REASON = (
    "on this platform an ACL can let another account retarget the link without "
    "the mode bits showing it"
)


def _link_launch_risk(
    original: Path,
    resolved: Path,
    walked: list[Path],
    links: list[Path],
    *,
    uid: int,
    userns_overflow: int | None = None,
) -> str | None:
    """What rules out launching a multicall link by its own spelling, or ``None``.

    A multicall binary installed behind one symlink per command (busybox-style)
    picks its command from the name in ``argv[0]``. Launched by its resolved path
    it sees its own name and cannot run, so a relaxed-mode POSIX executable found
    as a link named differently from its target is worth launching by that link.
    The caller asks only about such a link, and only where
    :func:`_acl_writes_show_in_mode_bits` holds, since every answer below is read
    from the mode bits.

    Launching by the link makes the kernel follow it again at exec time, so
    whoever can replace an entry the link's side of the walk reads can retarget
    the launch after this walk. That grants nothing in two cases, and only those
    keep the link:

    * the gateway user can already change the target side, by rewriting the
      target or replacing an entry above it, and nobody but the gateway user and
      root can change what only the link's side reads: whoever can retarget the
      link could already have changed the target;
    * every walked directory and the target are root's alone to change, so
      neither spelling moves without root.

    A group write bit that admits nobody else -- a group the account database
    shows holding the gateway user alone, with no ACL entry granting another
    account write -- counts as the gateway user's own (see
    :func:`_who_can_change`): on a host with user-private groups, every directory
    a per-user install creates carries one.

    What only the link's side reads is each directory the target's side does not
    read, and each symlink the walk follows. A symlink's directory decides who
    may replace it, except in a sticky directory, where an account that may write
    the directory replaces only its own entries. There the symlink's owner
    decides, so a symlink another account owns rules the link out even in a
    directory both sides read. The second case needs no such check: a directory
    only root can write lets nobody else replace an entry in it, sticky or not.

    Every other layout has someone who can retarget the link but cannot change
    the target: a target only root or another group can change, reached through
    a link the gateway user can retarget; a link in a directory another account
    or group can write; or a symlink another account owns. The same holds for a
    link whose walk passes through an agent-writable root, which the agent
    writes to whatever the ownership says. For each of these the returned text
    names the component that rules the link out.

    *walked* is every directory the walk read on either side and *links* every
    symlink it followed: the two lists
    :func:`kiro_crew.platform_compat.traversed_components_and_links` returns,
    the first without its final entry, the target.
    """
    roots = agent_writable_roots()
    for directory in walked:
        for root in roots:
            if directory == root or root in directory.parents:
                return f"{str(directory)!r} is in the agent-writable tree {str(root)!r}"
    # ``resolved`` is canonical, so its lexical parents are exactly the
    # directories its own side of the walk reads.
    target_side = [resolved, *resolved.parents]
    if any(_who_can_change(path, uid=uid)[0] for path in target_side):
        # A component the gateway user can change is never root's alone, so
        # only the first case can keep the link from here.
        for directory in walked:
            if directory not in target_side and _who_can_change(directory, uid=uid)[1]:
                return (
                    f"{str(directory)!r} ({_ownership_note(directory)}) can be changed "
                    "by an account other than the gateway user and root"
                    f"{_group_write_note(directory, uid=uid)}"
                )
        for link in links:
            owner = _symlink_owner(link)
            if owner not in (0, uid):
                return f"the symlink {str(link)!r} belongs to another account (uid {owner})"
        return None
    for path in [resolved, *walked]:
        if not _root_alone_can_change(path, uid=uid, userns_overflow=userns_overflow):
            return (
                f"the gateway user cannot change the target or a directory above it, and "
                f"{str(path)!r} ({_ownership_note(path)}) is not root's alone to change"
            )
    return None


# Every (link, reason) :func:`_report_resolved_launch` has warned about. The
# resolution runs again on every cache miss, and the layout that rules a link
# out rarely changes in between.
_REPORTED_RESOLVED_LAUNCHES: set[tuple[str, str]] = set()


def _report_resolved_launch(
    original: Path, resolved: Path, reason: str, *, names_a_component: bool = True
) -> None:
    """Warn, once per link and reason, that a differently named link is launched
    by its resolved path.

    A multicall CLI launched that way fails with an error of its own that names
    neither the cause nor a remedy, so this warning names both. Changing the
    component a reason names is one remedy; for a reason that names none
    (*names_a_component* false), the override is the only one offered.
    """
    key = (str(original), reason)
    if key in _REPORTED_RESOLVED_LAUNCHES:
        return
    _REPORTED_RESOLVED_LAUNCHES.add(key)
    override = PROVIDER_CLI_OVERRIDE_ENV.get(original.name)
    remedy = (
        f"{override} (or the calling feature's own path override)"
        if override
        else "the calling feature's path override"
    )
    change = "change what that names or " if names_a_component else ""
    logger.warning(
        "%r is launched as %r, not by its own name, because %s. A CLI that picks its "
        "command from the name it runs by fails this way; for one that does, %sset %s "
        "to the tool's own binary.",
        str(original),
        str(resolved),
        reason,
        change,
        remedy,
    )


def validate_provider_directory(candidate: str) -> str:
    """Return a fallback directory after applying the provider path policy.

    The directory and every component in its resolution path must satisfy the same
    ownership, write-access, agent-tree, strict-mode, and Windows ACL checks as
    a provider executable. Strict mode follows :func:`strict_provider_bins`. The
    returned path is canonical; callers may retain the original spelling only as
    the PATH entry whose chain was checked.
    """
    if not os.path.isabs(candidate):
        raise ValueError("path must be absolute")

    windows = sys.platform == "win32"
    uid = -1
    me_sid = ""
    userns_overflow: int | None = None
    if windows:
        me_sid = platform_compat.current_user_sid() or ""
        if not me_sid:
            raise ValueError(
                "provider execution is disabled: the gateway user's SID is unverifiable"
            )
    else:
        getuid = getattr(os, "getuid", None)
        geteuid = getattr(os, "geteuid", getuid)
        if getuid is None or geteuid is None:
            raise ValueError("filesystem ownership checks are unavailable")
        userns_overflow = _root_gateway_userns_policy(geteuid, strict=strict_provider_bins())
        uid = geteuid()
    strict = strict_provider_bins()

    def _check(target: Path, *, label: str) -> None:
        if windows:
            volume_root = target == Path(target.anchor)
            check_provider_path_component_windows(
                target, label=label, me_sid=me_sid, strict=strict, volume_root=volume_root
            )
        else:
            _check_component(
                target, label=label, uid=uid, strict=strict, userns_overflow=userns_overflow
            )

    original = Path(candidate)
    try:
        resolved = original.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        loop = isinstance(exc, RuntimeError) or platform_compat.is_symlink_loop_error(exc)
        message = "path does not resolve" if loop else "path does not exist"
        raise ValueError(message) from exc
    same_path = (
        original.as_posix().casefold() == resolved.as_posix().casefold()
        if windows
        else original == resolved
    )
    if strict and not same_path:
        raise ValueError("path must be canonical and contain no symlinks")
    try:
        if not stat.S_ISDIR(resolved.stat().st_mode):
            raise ValueError("path is not a directory")
    except OSError as exc:
        raise ValueError("directory hierarchy is not accessible") from exc

    if not strict:
        folded = platform_compat.strip_extended_length_prefix(resolved)
        for root in agent_writable_roots():
            if folded == root or root in folded.parents:
                raise ValueError(f"directory is inside the agent-writable tree {root}")

    if windows:
        components = [resolved, *path_parents(resolved)]
        if not strict and not same_path:
            components += [p for p in [original, *path_parents(original)] if p not in components]
            components += [p for p in windows_link_hop_dirs(original) if p not in components]
    else:
        walk = platform_compat.traversed_components_and_links(original)
        if walk is None:
            raise ValueError("directory hierarchy is not accessible")
        components, _links = walk
        if components[-1] != resolved:
            raise ValueError("directory path did not resolve consistently")
    for component in components:
        try:
            component_stat = component.stat()
            if not stat.S_ISDIR(component_stat.st_mode):
                raise ValueError("directory hierarchy contains a non-directory component")
        except OSError as exc:
            raise ValueError("directory hierarchy is not accessible") from exc
        _check(component, label="directory")
        if windows or strict:
            continue
        mode = component_stat.st_mode
        # The PATH entry itself must keep every other account from ADDING a file:
        # the child looks a helper up by name, and a sticky bit only stops another
        # account replacing an entry, not creating a name the child has not found
        # yet. Above the entry a sticky bit is enough, because nobody but an
        # entry's owner can swap the next directory down.
        path_entry = component == resolved
        if path_entry and mode & stat.S_IWOTH:
            raise ValueError("directory is writable by every account")
        if mode & stat.S_IWGRP and (path_entry or not mode & stat.S_ISVTX):
            # Root and the accounts that can become root by default (on macOS the
            # admin group, the group Homebrew's bin belongs to) are not another
            # account here.
            admitted = platform_compat.group_write_admits_another_account(
                component, component_stat.st_gid, trust_root=True
            )
            if admitted is not None:
                raise ValueError(f"directory is writable by {admitted}")
    return str(resolved)


def validate_provider_executable(candidate: str, *, require_protected: bool = False) -> str:
    """Return the path a provider CLI is launched by, or raise.

    Default policy — *if `gh` works in your terminal, it works here*. Any
    executable the gateway user could run interactively is accepted, including
    the ordinary user-owned Homebrew/Linuxbrew/asdf installs: requiring a
    root-owned copy made every stock ``brew install gh`` fail and pushed users
    into a ``sudo cp`` ritual for a CLI they had already installed and
    authenticated. What stays refused is provenance the user did not choose:

    * a binary (or parent dir) owned by another unprivileged account,
    * anything world-writable, e.g. a ``/tmp`` shim (a world-writable *directory*
      is tolerated only when sticky, where the owner check still decides),
    * anything inside the agent's project checkout or workspace root, the one
      substitution vector the model itself controls (``agent_writable_roots``).

    Provider children still receive only a minimal, provider-scoped env (no
    AWS/Slack/gateway secrets), and every spawn is SEL-audited — containment
    and audit carry the trust boundary instead of binary provenance.

    A gateway running as **root** on POSIX is refused outright, in both modes.
    The reason is the sandbox boundary, not root itself: the agent's children
    run under :mod:`kiro_crew.sandbox`, which bind-masks the credential homes
    (``~/.config/gh`` among them) but leaves the rest of the filesystem
    writable, while a provider child runs UNSANDBOXED with those credentials.
    A root agent can therefore overwrite a root-owned ``/usr/bin/gh`` and have
    the next provider call execute it with the credentials the sandbox hid
    from it — and this walk cannot tell that write from the operator's install,
    because both are root. Refusing the root gateway is what keeps the mask a
    boundary. Where there is no such boundary the refusal protects nothing:

    On **Windows** the same two questions are answered from the object's ACL
    rather than from ``st_uid`` and the mode bits, which carry no information
    there (see :mod:`kiro_crew.windows_acl`). An **elevated** token (the
    built-in ``Administrator`` account, which is always elevated, or any "Run as
    administrator" launch) is NOT a refusal reason: Windows has no OS sandbox in
    this codebase, so the agent's shell already holds the gateway's full token
    and the provider's credentials with it — refusing the gateway there would
    remove the feature without removing any exposure. Which account runs the
    gateway is Windows' decision; the ACL walk runs unchanged, keyed on the
    gateway user's SID, which an elevated token still carries.

    Set ``KIROCREW_PROVIDER_BIN_STRICT=1`` on shared or multi-tenant hosts to
    restore the previous rule: canonical, symlink-free, root-owned and
    unwritable by the gateway user through every parent. Callers that expose
    provider credentials to the child set ``require_protected`` to apply that
    rule regardless of the operator's global mode.

    The path returned is the resolved one, save for a multicall link on Linux in
    relaxed mode: when the link's name differs from its target's and launching
    by the link lets nobody retarget the launch who could not already change the
    target, the link's own spelling is returned, so the binary still sees the
    name it dispatches on (see :func:`_link_launch_risk`). Elsewhere an ACL can
    grant write the mode bits do not show, so no link is kept there (see
    :func:`_acl_writes_show_in_mode_bits`). A differently named link that is
    launched by its resolved path instead is reported once, in a warning naming
    what rules it out. Strict mode refuses links, so it always returns the
    resolved path.
    """
    if not os.path.isabs(candidate):
        raise ValueError("path must be absolute")

    windows = sys.platform == "win32"
    uid = -1
    me_sid = ""
    userns_overflow: int | None = None
    if windows:
        # Lives in platform_compat because it already owns "read this process's
        # own access token" for the codebase. Tri-state, and the non-True
        # answer refuses: an unverifiable SID is not a trusted one.
        me_sid = platform_compat.current_user_sid() or ""
        if not me_sid:
            raise ValueError(
                "provider execution is disabled: the gateway user's SID is unverifiable"
            )
    else:
        getuid = getattr(os, "getuid", None)
        geteuid = getattr(os, "geteuid", getuid)
        if getuid is None or geteuid is None:
            raise ValueError("filesystem ownership checks are unavailable")
        userns_overflow = _root_gateway_userns_policy(
            geteuid, strict=require_protected or strict_provider_bins()
        )
        uid = geteuid()
    strict = require_protected or strict_provider_bins()

    def _check(target: Path, *, label: str) -> None:
        """Dispatch one component to the platform's ownership policy."""
        if windows:
            volume_root = target == Path(target.anchor)
            check_provider_path_component_windows(
                target, label=label, me_sid=me_sid, strict=strict, volume_root=volume_root
            )
        else:
            _check_component(
                target, label=label, uid=uid, strict=strict, userns_overflow=userns_overflow
            )

    original = Path(candidate)
    try:
        resolved = original.resolve(strict=True)
    except OSError as exc:
        raise ValueError("path does not exist") from exc
    # Windows paths are case-insensitive and ``resolve()`` rewrites a component
    # to its on-disk casing, so a candidate spelled `gh.exe` against a file
    # named `gh.EXE` differs from its resolution without any symlink being
    # involved. Comparing case-sensitively there would refuse a plain install
    # in strict mode and pointlessly re-walk the same parents in relaxed mode.
    same_path = (
        original.as_posix().casefold() == resolved.as_posix().casefold()
        if windows
        else original == resolved
    )
    if strict and not same_path:
        raise ValueError("path must be canonical and contain no symlinks")

    try:
        if not stat.S_ISREG(resolved.stat().st_mode):
            raise ValueError("path is not a regular file")
    except OSError as exc:
        raise ValueError("executable hierarchy is not accessible") from exc
    # On Windows this is close to an existence test (the OS has no execute
    # bit), so it is a coherence check there rather than part of the trust policy.
    if not os.access(resolved, os.X_OK):
        raise ValueError("file is not executable")

    if not strict:
        folded = platform_compat.strip_extended_length_prefix(resolved)
        for root in agent_writable_roots():
            if folded == root or root in folded.parents:
                raise ValueError(f"executable is inside the agent-writable tree {root}")

    _check(resolved, label="executable")
    links: list[Path] = []
    if windows:
        # The ACL walk asks its question of lexical spellings, and the
        # component-by-component walker below is POSIX-shaped (``os.sep``-rooted),
        # so Windows keeps the two chains: the resolved path's parents plus, in
        # relaxed mode, the original spelling's and the directory of every later
        # link hop, which neither chain names.
        parents = list(path_parents(resolved))
        if not strict and not same_path:
            parents += [p for p in path_parents(original) if p not in parents]
            parents += [p for p in windows_link_hop_dirs(original) if p not in parents]
    else:
        # Every directory the walk to the target actually reads: the original
        # spelling's side, each symlink hop's side and the target's side. Two
        # lexical chains over the endpoints never name a hop in the middle
        # (``gh -> /tmp/link -> /usr/bin/gh`` visits ``/usr/bin`` and the entry's
        # own directory, never ``/tmp``), which is why the enumeration is the
        # walker's and not ``Path.parents``. The set is a superset of both chains:
        # every lexical ancestor of ``resolved`` is walked, and a symlinked
        # directory component's lexical spelling stats the same inode as the
        # target-side directory the walk records in its place. The same walk
        # names every symlink it follows, for the multicall-link rule.
        walk = platform_compat.traversed_components_and_links(original)
        if walk is None:
            raise ValueError("executable hierarchy is not accessible")
        components, links = walk
        if components[-1] != resolved:
            raise ValueError("executable path did not resolve consistently")
        parents = components[:-1]
    for parent in parents:
        try:
            if not stat.S_ISDIR(parent.stat().st_mode):
                raise ValueError("executable parent is not a directory")
        except OSError as exc:
            raise ValueError("executable hierarchy is not accessible") from exc
        _check(parent, label="executable parent")
    if not windows and not strict and original.name != resolved.name:
        if not _acl_writes_show_in_mode_bits():
            _report_resolved_launch(original, resolved, _UNSEEN_ACL_REASON, names_a_component=False)
            return str(resolved)
        reason = _link_launch_risk(
            original, resolved, parents, links, uid=uid, userns_overflow=userns_overflow
        )
        if reason is None:
            return str(original)
        _report_resolved_launch(original, resolved, reason)
    return str(resolved)


def _wellknown_windows_dirs(executable: str) -> tuple[str, ...]:
    """Directories a machine-wide Windows install of *executable* lives in.

    Expanded at call time rather than at import, because the Program Files
    roots come from the environment.
    """
    if sys.platform != "win32":
        return ()
    dirs: list[str] = []
    for variable in WINDOWS_PROGRAM_ROOT_VARS:
        root = os.environ.get(variable)
        if not root:
            continue
        for subdir in WINDOWS_PROVIDER_EXECUTABLE_SUBDIRS.get(executable, ()):
            dirs.append(os.path.join(root, subdir))
            dirs.append(os.path.join(root, subdir, "bin"))
    return tuple(dict.fromkeys(dirs))


def provider_executable_candidates(executable: str) -> tuple[str, ...]:
    """Absolute paths to try for *executable*, in resolution order.

    The well-known install dirs come first (a managed root-owned copy still
    wins when one exists), then every ``PATH`` hit — so the install the user
    already runs from their terminal is found even when it lives somewhere this
    module has never heard of (asdf, mise, ``~/.local/bin``). ``PATH`` is not
    consulted in strict mode, which by definition only trusts system dirs.

    On Windows the drive-less POSIX dirs are left out: there ``/usr/bin/gh``
    resolves against the current drive, to a folder any local account can create.
    On macOS Linuxbrew's ``/home`` prefix is left out: ``/home`` is the automount
    point there, so each probe of it is a directory-service lookup.

    Resolution inside a directory is delegated to :func:`shutil.which`, which
    applies whatever the platform defines as "runnable there": ``PATHEXT`` on
    Windows, so a bare ``gh`` matches ``gh.exe``, and ``X_OK`` on POSIX. Joining
    the bare name by hand is why this scan must not do so: on Windows it would
    find nothing at all.

    A hit is then required to actually LIE INSIDE the directory that was asked
    for, because on Windows ``which`` does not only search ``path``::

        if sys.platform == "win32":
            # The current directory takes precedence on Windows.
            ...
            path.insert(0, curdir)

    -- so `which(name, path=directory)` searches the process CWD *first*, and a
    checkout that happens to contain a `gh.exe` would win over every well-known
    install dir. Verified: with an attacker copy in the CWD, that call returns
    `.\\gh.exe`. Since the gateway's CWD is not something this module controls,
    the containment check is what makes delegating to ``which`` safe.

    The containment test uses ``abspath``, deliberately not ``resolve``: the
    question here is only "did this come from the directory I asked for", while
    where a symlink ultimately points is the trust walk's job -- and that walk
    resolves and re-checks every component with its own policy.
    """

    def _inside(candidate: str, directory: str) -> bool:
        """True when *candidate* resolves to a file directly in *directory*."""
        base = os.path.normcase(os.path.abspath(directory)).rstrip(os.sep)
        target = os.path.normcase(os.path.abspath(candidate))
        return os.path.dirname(target) == base

    wellknown = PROVIDER_EXECUTABLE_CANDIDATES.get(executable, ())
    if sys.platform == "win32":
        wellknown = tuple(c for c in wellknown if not c.startswith("/"))
    elif sys.platform == "darwin":
        wellknown = tuple(c for c in wellknown if not c.startswith("/home/"))
    ordered: dict[str, None] = dict.fromkeys(wellknown)
    searched = list(_wellknown_windows_dirs(executable))
    if not strict_provider_bins():
        searched += [e for e in (os.environ.get("PATH") or "").split(os.pathsep) if e]
    for directory in searched:
        found = shutil.which(executable, path=directory)
        if found and _inside(found, directory):
            ordered.setdefault(os.path.abspath(found), None)
    return tuple(ordered)


# Resolution results keyed by (override env NAME, its value, the generic
# KIROCREW_GH_BIN value) so a changed override never serves a stale binary
# while repeat calls skip the stat-heavy validation walk.
_RESOLVE_CACHE: dict[tuple[str, str | None, str | None, str | None], str] = {}


def reset_cache() -> None:
    """Forget every cached gh resolution (test hook and operator-facing reset)."""
    _RESOLVE_CACHE.clear()


def _consume_prevalidated(value: str) -> str:
    """Validate a parent-prevalidated gh handoff inside a sandboxed child.

    ``value`` is ``<launch path>|<st_dev>:<st_ino>`` written by
    :func:`prevalidated_gh_env` in the gateway, where the full ownership walk
    already ran with real uids. The launch path is what
    :func:`validate_provider_executable` returned there: the resolved path, or
    a multicall link it keeps. Inside the child's user namespace that walk is
    unavailable (root maps to the overflow uid), so this re-checks every
    property the namespace leaves intact on the file the path reaches, and pins
    that file's identity to the device:inode the parent validated -- a binary
    swapped in after the parent's check, or a link repointed at another file,
    has a different inode and is refused. The agent-writable check reads the
    path as handed over; the parent keeps a link only when no directory its
    walk read, on either side, lies in that tree. Any failure raises loudly: a
    set-but-wrong handoff is a defect to surface, never to silently skip.
    """
    try:
        path_part, _, identity = value.rpartition("|")
        dev_s, _, ino_s = identity.partition(":")
        expected = (int(dev_s), int(ino_s))
    except ValueError as exc:
        raise SetupError(f"{GH_PREVALIDATED_ENV} is malformed: {value!r}") from exc
    if not path_part:
        raise SetupError(f"{GH_PREVALIDATED_ENV} is malformed: {value!r}")
    resolved = Path(path_part)
    try:
        st = resolved.stat()
    except OSError as exc:
        raise SetupError(f"{GH_PREVALIDATED_ENV} target is not accessible: {exc}") from exc
    if (st.st_dev, st.st_ino) != expected:
        raise SetupError(
            f"{GH_PREVALIDATED_ENV} identity mismatch: the binary at {path_part} "
            "is not the file the gateway validated"
        )
    if not stat.S_ISREG(st.st_mode):
        raise SetupError(f"{GH_PREVALIDATED_ENV} target is not a regular file")
    if st.st_mode & stat.S_IWOTH:
        raise SetupError(f"{GH_PREVALIDATED_ENV} target is world-writable")
    if not os.access(resolved, os.X_OK):
        raise SetupError(f"{GH_PREVALIDATED_ENV} target is not executable")
    folded = platform_compat.strip_extended_length_prefix(resolved)
    for root in agent_writable_roots():
        if folded == root or root in folded.parents:
            raise SetupError(
                f"{GH_PREVALIDATED_ENV} target is inside the agent-writable tree {root}"
            )
    return str(resolved)


def prevalidated_gh_env() -> dict[str, str]:
    """Env entry handing a fully-validated gh to a sandboxed child, or ``{}``.

    Gateway-side producer for :data:`GH_PREVALIDATED_ENV`: runs the normal
    :func:`resolve_gh` (full ownership walk, real uids) and pins the result's
    device:inode. A host without a usable gh returns ``{}`` -- the child's own
    resolution then fails with the ordinary setup message, so scripts that
    never call gh are unaffected.
    """
    try:
        resolved = resolve_gh()
        st = os.stat(resolved)
    except (SetupError, OSError):
        return {}
    return {GH_PREVALIDATED_ENV: f"{resolved}|{st.st_dev}:{st.st_ino}"}


def resolve_gh(*, override_env: str = "", cache: bool = True) -> str:
    """Absolute path to an acceptable ``gh``, or raise :class:`SetupError`.

    Resolution order: the caller-specific *override_env* variable, then the
    generic ``KIROCREW_GH_BIN``, then :func:`provider_executable_candidates`
    (well-known install dirs, then the ambient ``PATH``). An override variable
    that is SET — even to the empty string — is validated and fails loudly: a
    set-but-wrong override is an operator mistake to surface, not to silently
    skip (silently ignoring it would fall through to a binary the operator was
    explicitly trying to avoid).
    """
    key = (
        override_env,
        os.environ.get(override_env) if override_env else None,
        os.environ.get(GH_BIN_ENV),
        os.environ.get(GH_PREVALIDATED_ENV),
    )
    if cache and key in _RESOLVE_CACHE:
        return _RESOLVE_CACHE[key]

    # Parent-prevalidated handoff (sandboxed children) wins first: inside the
    # child's user namespace the ownership walk below cannot succeed for ANY
    # binary under a root-owned hierarchy, so the gateway validated outside
    # and pinned the identity -- see GH_PREVALIDATED_ENV.
    prevalidated = os.environ.get(GH_PREVALIDATED_ENV)
    if prevalidated is not None:
        resolved = _consume_prevalidated(prevalidated)
        if cache:
            _RESOLVE_CACHE[key] = resolved
        return resolved

    override_names = ([override_env] if override_env else []) + [GH_BIN_ENV]
    for name in override_names:
        value = os.environ.get(name)
        if value is None:
            continue
        try:
            resolved = validate_provider_executable(value)
        except ValueError as exc:
            raise SetupError(
                f"{name}={value!r} failed validation: {exc}",
                reason="executable_untrusted",
            ) from exc
        if cache:
            _RESOLVE_CACHE[key] = resolved
        return resolved

    last_error = ""
    for candidate in provider_executable_candidates("gh"):
        try:
            resolved = validate_provider_executable(candidate)
        except ValueError as exc:
            message = str(exc)
            # "does not exist" is noise on a host that simply lacks that dir;
            # keep the most informative rejection for the setup message.
            if message != "path does not exist":
                last_error = message
            continue
        if cache:
            _RESOLVE_CACHE[key] = resolved
        return resolved

    hint = override_env or GH_BIN_ENV
    detail = f" (last check: {last_error})" if last_error else ""
    if sys.platform == "win32":
        install = f"(`winget install --id {PROVIDER_WINGET_ID['gh']}`)"
    else:
        install = "(`brew install gh` or your distro's package manager)"
    raise SetupError(
        f"no usable `gh` CLI found on this host{detail} — install it "
        f"{install} and run "
        f"`gh auth login`, or set {hint} to an absolute gh path",
        reason="executable_untrusted" if last_error else "executable_not_found",
    )


def gh_env(pin_host: str = "") -> dict[str, str]:
    """A minimal environment for ``gh``: the platform's safe-key base
    (PATH/HOME/XDG/…) plus gh's own auth + network/TLS vars when set — never
    the gateway's full environment, so unrelated secrets (AWS/Slack/…) can
    never reach the child. Ambient ssh-agent/git-ssh identity is stripped too:
    ``gh`` authenticates with its own token/config over HTTPS.

    ``pin_host`` sets ``GH_HOST`` so bare API paths that do not pass
    ``--hostname`` cannot drift to a configured enterprise default. Callers
    that always pin per-call via ``--hostname`` leave it empty.
    """
    # Lazy: keeps this module importable without pulling the app registry in,
    # and lets Sage's standalone path guard the import of this module alone.
    from kiro_crew.apps.registry import minimal_env

    env = minimal_env(**{k: os.environ[k] for k in GH_ENV_PASSTHROUGH if k in os.environ})
    for env_key in [k for k in env if k.upper() in _AMBIENT_CREDENTIAL_ENV_KEYS]:
        del env[env_key]
    env["GH_PAGER"] = "cat"
    env["NO_COLOR"] = "1"
    apply_session_bus_address(env)
    if pin_host:
        env["GH_HOST"] = pin_host
    return env


def _audit_run(
    caller: str,
    target: str,
    outcome: str,
    *,
    error: str = "",
    critical: bool = False,
    source: str = "builtin-app",
) -> None:
    """SEL event for a gh spawn (reads and writes).

    ``critical=True`` is the audit-or-deny half of the contract: the failure
    propagates so the caller can refuse the spawn (used for the pre-spawn
    ``invoked`` event — a gh call must never run unaudited). Outcome events
    are best-effort — the spawn already happened and its ``invoked`` record
    landed, so a failed outcome write is logged at warning, never silently.

    The operation name is namespaced from *caller* (``core:app-registry`` →
    ``app_registry.gh_run``) so each surface keeps its historical SEL operation
    identity while the emission point is shared. *source* is the row's source:
    ``builtin-app`` for a packaged caller, ``app_context`` for an app's
    ``ctx.github_cli`` (``apps/github_cli_sdk.py``).
    """
    namespace = caller.split(":", 1)[-1].replace("-", "_") or "github_runner"
    try:
        from kiro_crew.sel import sel  # lazy: heavy runtime dep, see module docstring

        sel().log_api_access(
            caller=caller,
            operation=f"{namespace}.gh_run",
            outcome=outcome,
            source=source,
            resources=target[:200],
            error=error[:200] if error else "",
            critical=critical,
        )
    except Exception:
        if critical:
            raise
        # Best-effort, but never silent: an unaudited outcome is an audit-trail
        # gap an operator should be able to notice in the logs.
        logger.warning("SEL gh spawn audit failed for %s", caller, exc_info=True)


def run_gh(
    argv: Sequence[str],
    *,
    timeout: float,
    input_text: str | None = None,
    audit_caller: str,
    pin_host: str = "",
    audit_source: str = "builtin-app",
    audit_target: str = "",
) -> subprocess.CompletedProcess[str]:
    """Single spawn chokepoint for the sync app-side ``gh`` callers.

    ``argv[0]`` must be the validated absolute path produced by
    :func:`resolve_gh` (or a caller wrapper over it) — a relative or bare name
    is refused so no call site can quietly regress to a PATH lookup. The child
    receives exactly :func:`gh_env` (minimal, gh-scoped — this is what keeps
    unrelated gateway secrets away from a substituted or compromised gh), a
    bounded *timeout*, and SEL audit events tagged with *audit_caller*
    (``core:app-registry``, ``app:<name>``, …): a fail-closed
    ``invoked`` event before the spawn (audit unavailable ⇒ the call is
    refused with :class:`SetupError`), then a best-effort outcome event on
    success, non-zero exit, timeout, and spawn ``OSError``. ``pin_host`` is forwarded to :func:`gh_env`
    for callers whose bare API paths never pass ``--hostname`` and must not
    drift to an ambient ``GH_HOST``. ``audit_source`` and ``audit_target`` are
    each row's source and resource, the resource ``gh <first two arguments>``
    when no target is given; an app's ``ctx.github_cli`` names the command it
    matched instead, so no argument of the call is recorded.

    Error mapping is deliberately transparent: ``subprocess.TimeoutExpired``
    and ``FileNotFoundError`` are re-raised (after auditing) so each caller
    keeps its own error taxonomy, and a non-zero exit is returned as-is for
    the caller to classify.

    NOT sandbox-routed today: these sync callers spawn bare.
    Strict-mode sandboxing would hide
    ``~/.config/gh`` + the keychain and break auth, though the sidebar's async
    path shows standard-mode routing is compatible — adopting it here is a
    follow-up, not a constraint. The trusted-binary requirement, minimal env,
    and SEL audit above are the defense-in-depth in the meantime.
    """
    if not argv or not os.path.isabs(argv[0]):
        raise SetupError(
            "run_gh requires a validated absolute gh path as argv[0] — resolve it "
            "with resolve_gh()"
        )
    operation = audit_target or f"gh {' '.join(argv[1:3])}"  # e.g. "gh api repos/…" (bounded)
    # Audit-or-deny, matching the sidebar's _run_json: the invoked event is
    # written synchronously and critically BEFORE the spawn, so unwritable or
    # full SEL storage refuses the gh call instead of running it unaudited.
    try:
        _audit_run(audit_caller, operation, "invoked", critical=True, source=audit_source)
    except Exception as exc:
        raise SetupError("gh spawn audit unavailable — refusing to run gh unaudited") from exc
    try:
        # Deliberately BYTES here (no `text=True`), then decoded below.
        #
        # `text=True` alone decodes with the LOCALE encoding, which is the ANSI
        # codepage on Windows -- so a non-ASCII issue title crashed this call.
        # Verified on a cp936 host: `UnicodeDecodeError: 'gbk' codec can't decode
        # byte 0xac`, raised inside subprocess's own reader THREAD, so `run`
        # returns with `stdout=None` and the caller dies on the None rather than
        # on a decode error it could attribute. Not Windows-only in principle --
        # any non-UTF-8 locale does it.
        #
        # `encoding="utf-8"` would fix the codec but not the attribution: a
        # strict failure still dies in that reader thread, and `errors="replace"`
        # instead lets U+FFFD through into a JSON *string value*, where the JSON
        # stays syntactically valid, `json.loads` succeeds, and the replacement
        # character reaches stored issue records. Decoding here keeps both
        # properties: strict, so nothing is silently corrupted, and in our own
        # frame, so a failure is attributable and carries no payload bytes.
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            timeout=timeout,
            check=False,
            input=input_text.encode("utf-8") if input_text is not None else None,
            env=gh_env(pin_host=pin_host),
        )
    except FileNotFoundError:
        _audit_run(audit_caller, operation, "failure", error="gh not found", source=audit_source)
        raise
    except subprocess.TimeoutExpired:
        _audit_run(
            audit_caller,
            operation,
            "failure",
            error=f"timeout after {timeout}s",
            source=audit_source,
        )
        raise
    except OSError as exc:
        # A cached binary can go bad between resolution and spawn (deleted is
        # FileNotFoundError above; chmod'd or replaced with a non-executable
        # lands here as PermissionError / "Exec format error"). Audit with the
        # coarse exception class only — no path or errno text — then let the
        # caller's own error taxonomy handle it.
        _audit_run(
            audit_caller, operation, "failure", error=type(exc).__name__, source=audit_source
        )
        raise
    try:
        decoded = subprocess.CompletedProcess(
            proc.args,
            proc.returncode,
            stdout=proc.stdout.decode("utf-8") if proc.stdout is not None else None,
            stderr=proc.stderr.decode("utf-8") if proc.stderr is not None else None,
        )
    except UnicodeDecodeError as exc:
        # gh emits UTF-8, so this is a genuine anomaly rather than a locale
        # mismatch. Audit and raise with the stream and offset only -- never the
        # offending bytes, which are provider payload.
        _audit_run(
            audit_caller, operation, "failure", error="undecodable output", source=audit_source
        )
        raise SetupError(
            f"gh returned output that is not valid UTF-8 (at byte {exc.start})"
        ) from exc
    if decoded.returncode != 0:
        _audit_run(
            audit_caller,
            operation,
            "failure",
            error=f"exit {decoded.returncode}",
            source=audit_source,
        )
    else:
        _audit_run(audit_caller, operation, "ok", source=audit_source)
    return decoded


#: GitHub's own maximum widths for the two path segments a repository URL carries,
#: used as the length bound on each: an account login -- user or organization -- is
#: 1-39 characters, and a repository name is at most 100. A charset with no
#: quantifier is satisfied by a segment of ANY width, so bounding only the charset
#: leaves the size half of the guard below unenforced on values that reach a
#: subprocess argv. These are the public shape of a GitHub owner/repository
#: segment for this package: the monitoring adapters bind the same two patterns
#: rather than each redeclaring one, which is how three copies drift apart.
GITHUB_MAX_OWNER_CHARS = 39
GITHUB_MAX_REPO_CHARS = 100
#: ``\Z`` and not ``$``, so the quantifier above is a bound on the segment's width:
#: ``$`` also matches immediately before a final newline, which admits one
#: character past the maximum and makes the two anchors disagree with each other
#: depending on whether a caller uses ``match`` or ``fullmatch``.
GITHUB_OWNER_SEGMENT_RE = re.compile(rf"^[A-Za-z0-9._-]{{1,{GITHUB_MAX_OWNER_CHARS}}}\Z")
GITHUB_REPO_SEGMENT_RE = re.compile(rf"^[A-Za-z0-9._-]{{1,{GITHUB_MAX_REPO_CHARS}}}\Z")


def parse_github_repo_url(link: str) -> tuple[str, str]:
    """Parse ``(owner, repo)`` from a full ``https://github.com/<owner>/<repo>`` URL.

    Deliberately strict (full URL only, per product decision — no bare
    ``owner/repo`` shorthand): rejects non-github.com hosts (SSRF guard) and
    constrains owner/repo to a safe charset AND to GitHub's own maximum width
    for each (:data:`GITHUB_MAX_OWNER_CHARS`, :data:`GITHUB_MAX_REPO_CHARS`)
    before either value is ever interpolated into a subprocess argv.
    """
    if not link or not isinstance(link, str):
        raise RepoUrlError("repo link is empty")
    parsed = urlparse(link.strip())
    host = (parsed.hostname or "").lower()
    if host not in {"github.com", "www.github.com"}:
        raise RepoUrlError(
            f"not a github.com URL: {link!r} (expected https://github.com/<owner>/<repo>)"
        )
    parts = [p for p in (parsed.path or "").split("/") if p]
    if len(parts) < 2:
        raise RepoUrlError(f"not a full repo URL: {link!r} (expected .../<owner>/<repo>)")
    owner, repo = parts[0], re.sub(r"\.git$", "", parts[1])
    if (
        owner in (".", "..")
        or repo in (".", "..")
        or not GITHUB_OWNER_SEGMENT_RE.match(owner)
        or not GITHUB_REPO_SEGMENT_RE.match(repo)
    ):
        raise RepoUrlError(f"invalid owner/repo segment in {link!r}")
    return owner, repo
