"""The environments App Registry subprocesses start with.

``minimal_env`` hands an install, build or lifecycle child only the location hints
it needs, never the gateway's secrets. ``anonymous_git_env`` is the credential-free
variant for a clone whose URL came from content the owner did not type, and
``_detect_probe_env`` narrows that further for a ``detectInstalled`` probe, whose
command text is untrusted. Each allowlist carries the reason for its names.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
from tempfile import mkdtemp

from kiro_crew import platform_compat
from kiro_crew.agent_sdk.drivers.acp import resolve_ssh_auth_sock
from kiro_crew.apps.registry_pipeline import _FACADE
from kiro_crew.mcp_gateway.agent_socket import agent_socket_refusal
from kiro_crew.sandbox import (
    cgroup_scope_argv,
    create_subprocess_limited,
    scrub_env,
    wrap_argv,
    wrap_argv_async,
)

logger = logging.getLogger(_FACADE)

# Minimal environment for install/uninstall scripts.
# Only pass through variables needed for git, build tools, and shell operation.
# This prevents leaking secrets (API keys, tokens, AWS credentials) from the
# gateway process into app install scripts.
#
# The list is deliberately cross-platform. It was POSIX-only, which does not fail
# loudly on Windows — it fails *early and opaquely*: a Windows child without
# ``SystemRoot`` usually dies before ``main()`` (DLL and crypto init resolve
# through it), and one without ``USERPROFILE`` cannot find a per-user config root
# (for a TeX child, ``TEXMFHOME``). ``TMPDIR`` is the POSIX spelling only, so a
# Windows child also had no writable temp dir. Matched through
# ``platform_compat.env_key_allowed`` (see ``_is_safe_env_key``); kept in the
# allowlist shape so the credential-scrubbing property is unchanged — these are
# location hints, not secrets.
_SAFE_ENV_KEYS = frozenset(
    {
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "PATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "TMPDIR",
        # Windows equivalents of the above. `ProgramData` and `ProgramFiles` are
        # spelled both ways because Windows env lookups are case-insensitive while
        # `os.environ` on other platforms is not, and this set is matched literally.
        # `ProgramData` is a path, not a credential: Win32-OpenSSH resolves its
        # system config under `%ProgramData%\ssh` and exits 255 with no output when
        # the variable is unset, so every ssh:// clone needs it. With `HOME` unset,
        # Git for Windows takes its home (global config, `~/.ssh`) from `HOMEDRIVE`
        # plus `HOMEPATH` before `USERPROFILE`, so an owner clone needs both.
        "APPDATA",
        "COMSPEC",
        "HOMEDRIVE",
        "HOMEPATH",
        "LOCALAPPDATA",
        "PATHEXT",
        "ProgramData",
        "PROGRAMDATA",
        "ProgramFiles",
        "PROGRAMFILES",
        "SystemRoot",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "WINDIR",
        "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "SSH_AUTH_SOCK",
        "SSH_AGENT_PID",
        "JAVA_HOME",
        "NODE_PATH",
        "NVM_DIR",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "CONDA_DEFAULT_ENV",
        "CONDA_PREFIX",
        # JVM build tools (optional, for apps that build with gradle/maven)
        "ANT_HOME",
        "GRADLE_USER_HOME",
        "MAVEN_OPTS",
        # Git
        "GIT_SSH",
        "GIT_SSH_COMMAND",
    }
)


#: Proxy and CA-bundle variables git (libcurl / its TLS backend) reads for a
# network fetch. Deliberately NOT in ``_SAFE_ENV_KEYS``: a proxy URL can carry
# ``user:password@``, so app install scripts, builds and backends never receive
# them. Only the trusted ``git`` network spawn gets them, through
# :func:`_git_network_env`, so an owner behind a corporate proxy can still reach the
# remote. Index-originated clones run with ``GIT_CONFIG_GLOBAL=/dev/null``, so the
# environment is the only proxy setting they can see. Both spellings are listed
# because libcurl reads the lower-case ``http_proxy`` only (the upper-case one is
# ignored to defeat httpoxy) while the other names are read in either case.
# ``GIT_SSL_NO_VERIFY`` is deliberately absent: it turns verification off.
_GIT_NETWORK_ENV_KEYS = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "CURL_CA_BUNDLE",
        "GIT_SSL_CAINFO",
        "GIT_SSL_CAPATH",
    }
)


_GIT_PROXY_ENV_KEYS = frozenset(
    {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"}
)


def _uses_http_proxy(git_url: str) -> bool:
    """Whether git reaches *git_url* through the HTTP proxy variables at all.

    Only git's HTTP(S) transport reads them. An SSH or ``git://`` remote, or a
    local path, never does, so its spawns get neither the variables nor the split
    path they would otherwise force (which would also drop its SSH agent socket).
    """
    return git_url.lower().startswith(("http://", "https://"))


def _proxy_env_has_credentials(git_url: str) -> bool:
    """Whether a fetch of *git_url* would carry a proxy ``user[:password]@``.

    A git command that also checks out (``clone``, ``pull``) can run a filter
    driver the repository selects, and that child inherits the command's
    environment. So when the proxy URL holds a credential, callers take the same
    split path as an embedded-URL credential: only the bare ``git fetch`` gets
    :func:`_git_network_env`, and the checkout runs without it.
    """
    if not _uses_http_proxy(git_url):
        return False
    for key, value in os.environ.items():
        if not platform_compat.env_key_allowed(key, _GIT_PROXY_ENV_KEYS):
            continue
        # Any `@` after the scheme counts. A password with an unencoded `/` puts
        # its `@` past the first `/`, and isolating a password-free proxy by
        # mistake costs only a replaced checkout.
        if "@" in (value.partition("://")[2] if "://" in value else value):
            return True
    return False


def _git_network_env(env: dict[str, str], git_url: str) -> dict[str, str]:
    """Return a copy of *env* plus the operator's proxy and CA-bundle variables.

    For the git network spawn of *git_url* alone (clone, fetch, pull); see
    :data:`_GIT_NETWORK_ENV_KEYS` for why no other child gets them. A non-HTTP(S)
    remote gets *env* unchanged (:func:`_uses_http_proxy`). A key already in *env*
    is kept, so a caller's explicit value wins over the process env.
    """
    network_env = dict(env)
    # A registry/app-repo network spawn reads NONE of the user's git config. The
    # clone-host check vets only the URL git is given, so a URL-scoped
    # ``http.<url>.followRedirects``, a ``url.<x>.insteadOf``, an ``includeIf`` or a
    # ``credential.helper`` in the operator's system or global config must not
    # apply. ``GIT_CONFIG_NOSYSTEM`` drops the system file and
    # ``GIT_CONFIG_GLOBAL=/dev/null`` replaces BOTH global files (``~/.gitconfig``
    # and ``$XDG_CONFIG_HOME/git/config``); pair with :func:`isolated_git_home` so
    # the empty HOME/XDG leave nothing for a credential helper to read either.
    # ``GIT_TERMINAL_PROMPT=0`` keeps a private repo failing closed instead of
    # prompting. The gateway's own command-scope ``GIT_CONFIG_*`` transport entries
    # (credentials the code supplies) are set on *env* and left untouched here.
    network_env["GIT_CONFIG_GLOBAL"] = os.devnull
    network_env["GIT_CONFIG_NOSYSTEM"] = "1"
    network_env["GIT_TERMINAL_PROMPT"] = "0"
    if not _uses_http_proxy(git_url):
        return network_env
    for key, value in os.environ.items():
        if platform_compat.env_key_allowed(key, _GIT_NETWORK_ENV_KEYS):
            network_env.setdefault(key, value)
    return network_env


def _found_agent_socket(named: str) -> str:
    """The live agent socket to use in place of *named*, or ``""`` to keep *named*.

    :func:`resolve_ssh_auth_sock` keeps a socket that exists and otherwise names the
    newest agent socket it finds under ``/tmp`` or the user runtime directory. A
    socket found that way is a path the operator never named, and on a shared host
    the newest one can be another user's. It is used only when
    :func:`agent_socket_refusal` accepts it: the socket and its directory belong to
    this user, and nobody else can write the directory. The socket the gateway was
    started with is the operator's own choice and is never judged here.

    Blocking: the resolver stats the socket and, when it is gone, globs ``/tmp``.
    """
    probe = {"SSH_AUTH_SOCK": named} if named else {}
    resolve_ssh_auth_sock(probe)
    found = probe.get("SSH_AUTH_SOCK", "")
    if found == named:
        return ""
    refusal = agent_socket_refusal(found)
    if refusal is not None:
        # shortcut: judges only the scan's one pick, so a newer socket that is refused
        # hides an older one of the operator's own. Rank after judging if a shared
        # host turns out to need that.
        logger.debug("ssh-agent socket scan: not using the socket it found (%s)", refusal)
        return ""
    return found


async def _git_network_step_env(
    env: dict[str, str], git_url: str, *, forward_applied: list[bool]
) -> dict[str, str]:
    """:func:`_git_network_env` for one network step, with the ssh agent only if its wrap keeps it.

    *forward_applied* is the list the caller gave ``wrap_argv_async`` as
    ``forward_ssh_auth_sock_out`` for the same spawn, so its last entry is the
    forward the wrap applied, not the one the step asked for: the wrap re-judges a
    request on the tier it applies, and ``strict`` without the operator's consent
    turns it down. An empty list, from a step that never asked or a wrap that
    reported nothing, reads as turned down.

    Kept: *env* carries the gateway's own ``SSH_AUTH_SOCK``, the path it was started
    with, and an agent socket's path lasts one login session. A gateway that
    outlives that session hands git a socket that is gone, and the server refuses a
    sign-in whose credentials are valid. The agent-session spawn repairs that
    pointer, and this is the same repair for these steps, so a registry clone
    reaches the agent an agent's own ``git`` reaches. A socket the repair finds is
    used only when it is the operator's own (:func:`_found_agent_socket`).

    Not kept: no repair runs, and the step starts with neither ``SSH_AUTH_SOCK`` nor
    ``SSH_AGENT_PID``. The launcher's scrub is not enough to rely on: on macOS the
    Seatbelt ``env -u`` flags name only what the gateway's own environment holds, so
    a socket found for a gateway started without one would survive them, and a host
    with no launcher scrubs nothing.

    Off the event loop: the scan is blocking. One that fails leaves the socket as
    the gateway named it: the step may not need the agent at all.
    """
    network_env = _git_network_env(env, git_url)
    if not (forward_applied and forward_applied[-1]):
        for key in ("SSH_AUTH_SOCK", "SSH_AGENT_PID"):
            network_env.pop(key, None)
        return network_env
    try:
        found = await asyncio.to_thread(_found_agent_socket, network_env.get("SSH_AUTH_SOCK", ""))
    except OSError:
        logger.debug(
            "ssh-agent socket scan failed; keeping the gateway's SSH_AUTH_SOCK", exc_info=True
        )
    else:
        if found:
            network_env["SSH_AUTH_SOCK"] = found
    return network_env


@contextlib.contextmanager
def isolated_git_home():
    """Yield ``HOME``/``XDG_CONFIG_HOME`` pointing at fresh EMPTY temp dirs, removed
    after the ``with`` block.

    git reads the user's ``~/.gitconfig`` from ``HOME`` and
    ``$XDG_CONFIG_HOME/git/config`` as its "global" config, and a credential helper
    reads its own files from ``HOME`` too. An empty directory the gateway just made
    carries none of the user's config, ``insteadOf``, ``includeIf`` or credential
    helper. Overlay the yielded keys onto a registry network-spawn env AFTER
    :func:`_git_network_env` (which disables the system and global config FILES):
    the two together put every user-config source out of scope, while the
    command-scope ``GIT_CONFIG_*`` transport credentials the code supplies still
    apply. Removed in ``finally`` so a failed spawn leaves nothing behind.

    ``mkdtemp`` is bound at import (``from tempfile import mkdtemp``), so a test that
    patches ``tempfile.mkdtemp`` to steer the CLONE's throwaway dir does not also
    steer this isolated HOME onto that same path and then delete it on cleanup.
    """
    home = mkdtemp(prefix="kirocrew-git-home-")
    xdg = mkdtemp(prefix="kirocrew-git-xdg-")
    try:
        yield {"HOME": home, "XDG_CONFIG_HOME": xdg}
    finally:
        # Not ``shutil.rmtree(ignore_errors=True)``: on Windows a read-only entry git
        # wrote makes that swallow the failure and leave the directory behind. These
        # two folders start empty, so the walk is a few entries; no retry sleep runs
        # on the event loop.
        platform_compat.rmtree_force(home)
        platform_compat.rmtree_force(xdg)


#: What a failed ``npm install`` under :func:`isolated_user_config` adds to its log line.
NPMRC_NOT_READ_HINT = (
    ". This install does not read ~/.npmrc: for a private registry, see "
    '"Private package registries" in the Apps guide'
)


@contextlib.contextmanager
def isolated_user_config(app_root: str):
    """Yield env keys that keep a spawn off user-level config and caches a shell can write.

    For a spawn that may write its own app folder *app_root* (``npm install``, a
    lifecycle script, pip provisioning): a sandboxed shell can write ``~/.npmrc``, the
    user ``pip.conf``, ``~/.gitconfig``, a user-site ``.pth``, the npm and pip caches
    and the system temp folder, and that spawn would run what they hold. The real
    ``HOME`` stays, so what a postinstall saves there (a puppeteer browser) is still
    there for the backend. Only the config moves, by env: npm's user config, pip's
    config file and git's global config are empty files, and Python skips the user
    site; the npm and pip caches are fresh empty folders. All sit in one dot-folder
    INSIDE *app_root* (removed after the block): this spawn may write there, while
    every other sandboxed spawn sees the app folder read-only (``sandbox_app_seal``).
    An existing ``PIP_CONFIG_FILE`` skips only the user ``pip.conf``: pip still reads
    ``/etc/pip.conf`` and its other global and site files, and npm its global npmrc.

    Native Windows yields no keys: the app seal is a POSIX sandbox layer, so there
    is no app-folder exemption to protect, and the operator's npm user config (a
    private registry) keeps working there.
    """
    if platform_compat.IS_WINDOWS:
        yield {}
        return
    base = mkdtemp(prefix=".kirocrew-spawn-", dir=app_root)
    try:
        fresh = {"PYTHONNOUSERSITE": "1"}
        for key, leaf in (("npm_config_cache", "npm-cache"), ("PIP_CACHE_DIR", "pip-cache")):
            fresh[key] = os.path.join(base, leaf)
            os.mkdir(fresh[key], 0o700)
        for keys, leaf in (
            (("NPM_CONFIG_USERCONFIG", "npm_config_userconfig"), "npmrc"),
            (("PIP_CONFIG_FILE",), "pip.conf"),
            (("GIT_CONFIG_GLOBAL",), "gitconfig"),
        ):
            path = os.path.join(base, leaf)
            with open(path, "x", encoding="utf-8"):
                pass
            fresh.update(dict.fromkeys(keys, path))
        yield fresh
    finally:
        # shortcut: a gateway killed mid-spawn leaves this dot-folder behind in the app
        # folder; it is empty of secrets and the next update replaces the tree.
        platform_compat.rmtree_force(base)


@contextlib.contextmanager
def transfer_home(owner_designated: bool):
    """The HOME/XDG overlay for a network TRANSFER, by credential posture.

    An INDEX-originated transfer (``owner_designated=False``) runs anonymous, so it
    gets :func:`isolated_git_home`: an empty HOME/XDG that hides the operator's
    ``~/.gitconfig``, ``~/.git-credentials`` (``credential.helper=store``) and
    ``~/.netrc`` alike. An OWNER-designated transfer keeps the real HOME/XDG and
    yields no overlay, so a ``store`` credential helper and ``.netrc`` the owner
    configured still authenticate it. Its ``~/.gitconfig`` and XDG config are still
    out of scope either way, because :func:`_git_network_env` disables the global
    and system config FILES through ``GIT_CONFIG_GLOBAL``/``GIT_CONFIG_NOSYSTEM``
    independent of HOME.
    """
    if owner_designated:
        yield {}
        return
    with isolated_git_home() as env:
        yield env


def _is_safe_env_key(key: str) -> bool:
    """Whether *key* is allowlisted, honoring Windows' case-insensitive env.

    Thin wrapper binding this module's allowlist to the shared matching
    convention — exact on POSIX, case-folded on Windows. The rationale (why a
    literal membership test silently drops ``SystemRoot`` on Windows, and why
    POSIX must stay exact) lives on :func:`platform_compat.env_key_allowed`.
    """
    return platform_compat.env_key_allowed(key, _SAFE_ENV_KEYS)


#: Locale forced onto the INDEX-ORIGINATED clone (:func:`anonymous_git_env`) —
# the only clone whose stderr feeds the credential-posture classifier
# (:func:`_git_output_is_auth_shaped`). ``_SAFE_ENV_KEYS`` passes the operator's
# ``LANG``/``LC_ALL`` through to the child, so git would localize its client-side
# ``fatal: Authentication failed`` message on a non-English host — and the STRICT
# English-only marker allowlist would then miss, silently dropping the
# credential-posture hint for the exact credential-blocked owner it exists to
# help. Pinning ``LC_ALL`` (which wins over ``LANG`` and any narrower ``LC_*``)
# AFTER the ``os.environ`` copy makes that classifier's input deterministic
# English regardless of the operator locale. The value is a platform-appropriate
# UTF-8 locale — always English message text with UTF-8 decoding of any path
# bytes — because there is no single name valid on both libcs: ``C.UTF-8`` is the
# always-present UTF-8 locale on glibc/musl (Linux) but is NOT a valid BSD-libc
# locale on macOS, where an explicitly-set invalid ``LC_ALL`` makes ``setlocale``
# fall to C/ASCII AND suppresses CPython's PEP 538 coercion, so a child reading
# non-ASCII git output raises ``UnicodeDecodeError``. macOS ships ``en_US.UTF-8``
# in its base locale set, so Darwin uses that (mirroring
# :func:`kiro_crew.service.common` for the same reason). This is a
# location/format hint, never a credential, so it does not weaken any
# suppression in :func:`anonymous_git_env`. It is pinned ONLY there, not in
# :func:`minimal_env`, whose subprocesses never reach the classifier.
_GIT_CLONE_LOCALE = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"


def minimal_env(**extra: str) -> dict[str, str]:
    """Build a minimal environment dict from the current process env.

    Only passes through safe keys (PATH, HOME, SSH_AUTH_SOCK, etc.)
    plus any explicit *extra* overrides.  Used by both registry install
    and route-level uninstall handlers.

    The operator's ``LANG``/``LC_ALL`` are passed through unchanged: this env
    is NOT read by the credential-posture classifier (that runs only on the
    index-originated path, which uses :func:`anonymous_git_env`), so pinning a
    locale here would only degrade the many other ``minimal_env`` subprocesses
    (pip installs, app backends, lifecycle scripts, …) for no classifier
    benefit — and ``C.UTF-8`` is invalid on macOS BSD libc.
    """
    env = {k: v for k, v in os.environ.items() if _is_safe_env_key(k)}
    env.update(extra)
    return env


def _gateway_site_dirs() -> list[str]:
    """Existing install-scheme directories available with ``-s`` and no path env."""
    import site
    import sysconfig

    paths = sysconfig.get_paths()
    candidates = [paths.get("purelib"), paths.get("platlib")]
    if sys.prefix != sys.base_prefix:
        include_system_site = False
        config_path = os.path.join(sys.prefix, "pyvenv.cfg")
        with contextlib.suppress(OSError, UnicodeError):
            with open(config_path, encoding="utf-8") as config:
                for line in config:
                    key, separator, value = line.partition("=")
                    if separator and key.strip().casefold() == "include-system-site-packages":
                        include_system_site = value.strip().casefold() == "true"
                        break
        if include_system_site:
            base_paths = sysconfig.get_paths(
                vars={"base": sys.base_prefix, "platbase": sys.base_exec_prefix}
            )
            candidates.extend([base_paths.get("purelib"), base_paths.get("platlib")])
            for system_site in site.getsitepackages([sys.base_prefix, sys.base_exec_prefix]):
                is_prefix = False
                for prefix in (sys.base_prefix, sys.base_exec_prefix):
                    with contextlib.suppress(OSError):
                        if os.path.samefile(system_site, prefix):
                            is_prefix = True
                            break
                if not is_prefix:
                    candidates.append(system_site)
    found: list[str] = []
    for raw in candidates:
        if not raw or not os.path.isdir(raw):
            continue
        duplicate = False
        for existing in found:
            with contextlib.suppress(OSError):
                if os.path.samefile(raw, existing):
                    duplicate = True
                    break
        if not duplicate:
            found.append(raw)
    return found


def without_gateway_site_pythonpath(env: dict[str, str], cwd: str) -> dict[str, str]:
    """Remove redundant interpreter site directories from *env*'s ``PYTHONPATH``.

    An app backend can start a Python program of its own (an MCP server in its
    own virtualenv, for example). Such a child inherits the backend's
    ``PYTHONPATH``, and an entry naming the gateway interpreter's site-packages
    can make it import the gateway's packages ahead of its own. Only install-
    scheme directories that the backend interpreter receives without
    ``PYTHONPATH`` and with its user site disabled are removed. Source-checkout
    roots and user-site directories remain available when they are the backend's
    only route to the SDK. Relative and empty entries are interpreted against
    the backend's *cwd*. Unmatched entries are kept byte-for-byte and in order.
    """
    raw = env.get("PYTHONPATH")
    if not raw:
        # Python ignores an empty PYTHONPATH, so it names no directory to remove.
        return env
    site_dirs = _gateway_site_dirs()
    kept: list[str] = []
    for part in raw.split(os.pathsep):
        candidate = part or os.curdir
        if not os.path.isabs(candidate):
            candidate = os.path.join(cwd, candidate)
        matches_gateway = False
        for site_dir in site_dirs:
            with contextlib.suppress(OSError):
                if os.path.samefile(candidate, site_dir):
                    matches_gateway = True
                    break
        if not matches_gateway:
            kept.append(part)
    if not kept:
        env.pop("PYTHONPATH", None)
    elif kept == [""]:
        env["PYTHONPATH"] = os.curdir
    else:
        env["PYTHONPATH"] = os.pathsep.join(kept)
    return env


# Env keys that let git present the gateway's *ambient* identity to a remote:
# the SSH agent socket, and any GIT_SSH / GIT_SSH_COMMAND override that could
# route auth through the owner's keys. Stripped for index-originated clones.
_GIT_CREDENTIAL_ENV_KEYS = frozenset(
    {"SSH_AUTH_SOCK", "SSH_AGENT_PID", "GIT_SSH", "GIT_SSH_COMMAND"}
)


def anonymous_git_env(**extra: str) -> dict[str, str]:
    """Env for an INDEX-ORIGINATED (automatic, browse/refresh-time) git clone.

    Confused-deputy defense (companion to :func:`is_clone_host_trusted`): the
    clone-host trust gate is deliberately **host-granular**, so a host the owner
    configured for one registry (e.g. their internal forge) is trusted wholesale.
    A configured registry's ``app-registry.json`` is UNTRUSTED content, so it can
    list an app whose ``repo`` points at a *sibling* private repo on that same
    trusted host. The manifest/blob-proxy paths clone such repos **automatically**
    on browse/refresh — with no per-repo owner action — so cloning them with the
    gateway's ambient git/ssh identity would be a confused-deputy read of a
    private sibling repo, surfaced back through the App Store. Such automatic
    clones therefore run **credential-free / anonymous**:

    - drop the SSH agent + ``GIT_SSH``/``GIT_SSH_COMMAND`` passthrough
      (``_GIT_CREDENTIAL_ENV_KEYS``) so no ssh key/agent is ever offered;
    - disable system **and** global git config (``GIT_CONFIG_NOSYSTEM=1`` +
      ``GIT_CONFIG_GLOBAL=os.devnull``) so no HTTPS credential helper fires;
    - never prompt (``GIT_TERMINAL_PROMPT=0``, plus a batch-mode
      ``GIT_SSH_COMMAND`` with no identity/agent) so a private repo simply fails
      to clone (→ graceful fallback) instead of authenticating as the gateway;
    - read no ssh config (``-F /dev/null`` in that ``GIT_SSH_COMMAND``), so no
      user or system ``ssh_config`` entry applies to an index-chosen host.

    Callers must ALSO pass ``mode="strict"`` to :func:`wrap_argv` so the OS
    sandbox hides ``~/.ssh`` — env suppression and the sandbox are belt-and-
    suspenders on the same credential-free property.

    Credential posture by clone origin (all four paths gate on
    :func:`is_clone_host_trusted` first):

    - **Automatic** browse/refresh clones (manifest + blob proxy) — always
      credential-free / anonymous (this function), because no per-repo owner
      action gates them. The one browse-time clone that carries credentials is
      not one of these: ``store_art._prewarm_owner_tier_store_assets`` runs on
      the rows a FRESH fetch of a build-pinned ``owner``-tier index just
      returned, in the same call, which is the authority the install path
      re-fetches that index to obtain. It fills the manifest and blob caches
      these two automatic paths then read; on a miss they still clone
      anonymously.
    - **Index-originated installs** — an app whose registry entry came from an
      owner-configured *external* index (carries ``_registry``): the ``repo``
      URL is index-controlled, so the install clone is ALSO credential-free
      (``anonymous_git_env`` + strict sandbox); the owner designated the index
      URL, not the app's repo. See :func:`_git_clone_or_pull`'s
      ``index_originated`` flag.
    - **Bundled / owner-designated installs** — the curated bundled registry (no
      ``_registry`` marker) and fetching the owner's own configured registry
      index keep full credentials via :func:`minimal_env`; those repos are
      deliberately owner-designated.
    """
    # The credential-suppression set is compared UPPER-CASED for the same reason
    # `_is_safe_env_key` folds: on Windows `os.environ` yields upper-cased keys, and
    # here a missed match would be the dangerous direction — it would PASS a
    # credential-bearing variable (`SSH_AUTH_SOCK`) that this function exists to
    # strip. These four are already upper-case, so the fold is a no-op today and a
    # guard against a future mixed-case entry.
    env = {
        k: v
        for k, v in os.environ.items()
        if _is_safe_env_key(k) and k.upper() not in _GIT_CREDENTIAL_ENV_KEYS
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    # If a trusted-host remote is nonetheless SSH, force batch mode with no
    # identity/agent so it can't silently authenticate as the gateway, and read
    # no ssh config at all (`-F /dev/null`): neither the user's ~/.ssh/config
    # (whose IdentityFile/ProxyCommand would apply to an index-chosen host) nor
    # the system config, which inside the sandbox's user namespace reads as
    # owned by nobody and makes ssh exit with "Bad owner or permissions".
    env["GIT_SSH_COMMAND"] = (
        "ssh -F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none"
    )
    # Pin the locale (over any operator LANG/LC_ALL from os.environ) so git's
    # client-side failure text stays English for the credential-posture
    # classifier — see :data:`_GIT_CLONE_LOCALE`. A benign format hint, not a
    # credential, so it preserves every suppression above.
    env["LC_ALL"] = _GIT_CLONE_LOCALE
    env.update(extra)
    return _with_windows_longpaths(env)


async def _system_tls_backend(git_bin: str) -> str:
    """*git_bin*'s own system ``http.sslBackend``, or ``""`` when it names none.

    The git comes from ``PATH``, so it runs in the strict sandbox with
    :func:`anonymous_git_env`. ``--system`` names the file, so git reads it although
    that environment masks it; a named file's includes count only with ``--includes``.
    Every failure reads as no answer.
    """
    try:
        argv, _cleanup = await wrap_argv_async(
            [git_bin, "config", "--system", "--includes", "--get", "http.sslBackend"],
            mode="strict",
            _prepare=wrap_argv,
        )
        proc = await create_subprocess_limited(
            *cgroup_scope_argv(argv),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=anonymous_git_env(),
            start_new_session=platform_compat.IS_POSIX,
            creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
        )
    except (OSError, RuntimeError):
        return ""
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
    except asyncio.TimeoutError:
        await platform_compat.kill_and_reap(proc)
        return ""
    except asyncio.CancelledError:
        await platform_compat.kill_and_reap(proc)
        raise
    return out.decode(errors="replace").strip() if proc.returncode == 0 else ""


async def _index_tls_config(git_bin: str, git_url: str) -> list[tuple[str, str]]:
    """The TLS config an index or ``gh`` sign-in transfer of *git_url* by *git_bin* gets.

    Git for Windows keeps ``http.sslBackend=schannel`` in the system gitconfig the
    transfer masks. Without it schannel checks certificate revocation strictly, and
    behind a TLS-inspecting CA whose revocation status cannot be checked the fetch
    fails with ``CRYPT_E_NO_REVOCATION_CHECK``. It is put back only for a git whose
    own system config says ``schannel``: a git built with OpenSSL alone refuses the
    value. The key picks a TLS library and names no program or credential.

    With that backend set, git stops handing schannel a CA bundle, so an operator's
    ``GIT_SSL_CAINFO`` also needs ``http.schannelUseSSLCAInfo`` to stay the trust root.
    Schannel does not read a CA directory, so with ``GIT_SSL_CAPATH`` nothing is put back.
    ``SSL_CERT_FILE`` and ``SSL_CERT_DIR`` do not count: the curl of Git for Windows has
    a CA file of its own and does not read them with OpenSSL either.
    """
    if not (platform_compat.IS_WINDOWS and git_bin and _uses_http_proxy(git_url)):
        return []
    if os.environ.get("GIT_SSL_CAPATH"):
        return []
    if await _system_tls_backend(git_bin) != "schannel":
        return []
    pairs = [("http.sslBackend", "schannel")]
    if os.environ.get("GIT_SSL_CAINFO"):
        pairs.append(("http.schannelUseSSLCAInfo", "true"))
    return pairs


def _with_windows_longpaths(env: dict[str, str]) -> dict[str, str]:
    """*env* plus ``core.longpaths=true`` at command scope, on Windows only.

    Disabling system and global git config also drops a user's
    ``core.longpaths=true``, so Git for Windows refuses to check out a path past
    260 characters ("Filename too long"). The key lifts a path length limit and
    names no program, so carrying it does not weaken the masking. It is appended
    after *env*'s existing ``GIT_CONFIG_*`` entries so their indices do not move.
    """
    if not platform_compat.IS_WINDOWS:
        return env
    count = int(env.get("GIT_CONFIG_COUNT") or 0)
    return {
        **env,
        f"GIT_CONFIG_KEY_{count}": "core.longpaths",
        f"GIT_CONFIG_VALUE_{count}": "true",
        "GIT_CONFIG_COUNT": str(count + 1),
    }


#: Env names a ``detectInstalled`` probe may receive. Deliberately an explicit
# KEEP set rather than ``_SAFE_ENV_KEYS`` minus a few names: that allowlist serves
# operator-initiated spawns -- installs, app backends, lifecycle scripts -- so it
# carries toolchain configuration an operator may legitimately have loaded with a
# secret (``MAVEN_OPTS`` with a ``-D`` password, ``GRADLE_USER_HOME`` pointing at a
# credential store, a ``PYTHONPATH``/``NODE_PATH`` tree that lets a probe import
# code). Subtracting each such name as it is noticed leaves the next one in, and a
# probe is the one spawn here whose command text is untrusted, so the axis is
# closed instead: only location hints a ``command -v`` / ``test -x`` style check
# needs to run, plus the Windows names a process needs to start at all (a child
# without ``SystemRoot`` dies before ``main()``). A probe that genuinely needs a
# toolchain variable reads it from the app's own config, not from the operator's
# shell.
_DETECT_PROBE_ENV_KEYS = frozenset(
    {
        "HOME",
        "PATH",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        # Windows equivalents, spelled as in `_SAFE_ENV_KEYS`.
        "COMSPEC",
        "PATHEXT",
        "ProgramFiles",
        "PROGRAMFILES",
        "SystemRoot",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "WINDIR",
        # Set BY `anonymous_git_env`, not copied from the operator: the git
        # suppression that keeps a credential helper from firing must survive the
        # filter below, or dropping it would undo that suppression.
        "GIT_TERMINAL_PROMPT",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_GLOBAL",
        "GIT_SSH_COMMAND",
    }
)


def _detect_probe_env() -> dict[str, str]:
    """Environment for a ``/bin/sh -c <detectInstalled>`` probe.

    A probe's command string is NOT operator-authored: it comes from an
    app-registry manifest, which is untrusted content, and the listing path runs it
    automatically at browse time. So a probe gets the credential-free treatment an
    index-originated clone gets (:func:`anonymous_git_env`), narrowed further to
    :data:`_DETECT_PROBE_ENV_KEYS`.

    What that closes, in the order the layers apply: :func:`anonymous_git_env`
    drops the agent socket and any ``GIT_SSH``/``GIT_SSH_COMMAND`` override, so
    manifest code cannot authenticate through the operator's keys; it disables
    system and global git config, so a configured credential helper -- macOS ships
    ``osxkeychain`` in its system config, and the ``cache`` helper's socket is
    reachable through an allowlisted ``XDG_CACHE_HOME`` -- never fires for a
    manifest-chosen remote; and it turns prompting off, so a probe fails rather
    than asking the operator for a password. :func:`scrub_env` removes the
    credential-bearing prefixes. The keep set then leaves only location hints, so a
    toolchain variable carrying a secret has no route in.

    All of this matters on one host shape: the sandbox launcher strips the socket
    in every mode, so these names only ever survive where no launcher runs --
    Windows, and a POSIX host with no sandbox backend plus
    ``agent.sandbox_allow_unsandboxed_exec``. ``PATH`` and ``HOME`` are kept, so a
    detect command still resolves programs and still reads its own per-user config.
    """
    scrubbed = scrub_env(anonymous_git_env())
    return {k: v for k, v in scrubbed.items() if _is_probe_env_key(k)}


def _is_probe_env_key(key: str) -> bool:
    """Whether *key* may reach a probe, honoring Windows' case-insensitive env.

    Same matching convention as :func:`_is_safe_env_key` -- exact on POSIX,
    case-folded on Windows -- so a literal membership test cannot silently drop
    ``SystemRoot`` there.
    """
    return platform_compat.env_key_allowed(key, _DETECT_PROBE_ENV_KEYS)
