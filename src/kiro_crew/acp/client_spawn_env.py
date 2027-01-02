"""Prepare an ``AcpClient`` spawn before the process exists.

Resolves the kiro-cli and codex-acp binaries, repairs and scrubs the child's environment
(SSH agent, Kerberos, pod HOME remap and bundle swap, session identity), finishes a
suspended Windows spawn, hands the launch tail its tools, and stages the workspace,
``agent.env`` and ``--agent`` argv for the spawn in progress.

Each function here whose first parameter is ``self`` is an ``AcpClient`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_agent``, ``_agent_env_snapshot``, ``_mcp_json_names``,
``_mcp_ref_spec``, ``_mcp_spec_dropped``.

Instance fields read: ``_native_skill_projection``, ``_session_key``,
``_stub_session_token``, ``_work_dir``.
"""

from __future__ import annotations

import asyncio
import contextlib
import glob
import logging
import os
import shutil
import signal
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Mapping, NamedTuple

from kiro_crew import agent_scratch, platform_compat
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.agent_env import agent_env_overlay
from kiro_crew.acp.child_env_defaults import apply_child_env_defaults
from kiro_crew.acp.launch import LaunchTools
from kiro_crew.acp.mcp_prune import spec_dropped_servers
from kiro_crew.acp.node_compile_cache import apply_node_compile_cache
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import (
    ACP_BACKEND_CODEX,
    ACP_BACKENDS_INTERNAL_SANDBOX,
    ACP_BACKENDS_POD_HOME_REMAP,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_NODE_ADAPTER_PACKAGES,
    ACP_BACKEND_PROCESS_NAMES,
    CODEX_ACP_TESTED_INSTALL,
    CODEX_CLI_ADAPTER_MISSING,
    CODEX_CLI_OVERRIDE_UNUSABLE,
    CODEX_CLI_UNRESOLVED,
    NODE_ADAPTER_ENTRY_SEGMENTS,
)
from kiro_crew.agent_sdk.mcp_json_reach import mcp_json_server_names
from kiro_crew.env import augmented_path, describe_search_path, resolve_krb5_ccname
from kiro_crew.identity_stores import IDENTITY_STORE_ROOTS
from kiro_crew.kiro_cli import known_kiro_cli_dirs, resolve_kiro_cli
from kiro_crew.mcp_gateway.agent_socket import agent_socket_refusal
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.owner_only_files import ensure_directory
from kiro_crew.resource_status import inject_xdist_auto_cap
from kiro_crew.sandbox import (
    _forward_ssh_auth_sock,
    apply_windows_resource_ceiling,
    bind_voice_safe_agent_workspace_async,
    cgroup_scope_argv,
    create_subprocess_limited,
    scrub_agent_subprocess_env,
    wrap_argv,
    wrap_argv_async,
    wrapped_by_crew_sandbox,
)

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient

#: The client's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.client")


# Every adapter/harness executable name is READ from the backend registry rather than
# spelled here or in the host adapters under ``acp/harness``. The registry is also what the reclaim sweep projects its
# marker set from (``session_pid._MANAGED_AGENT_MARKERS``), and a name written in both
# places is a name that can drift -- a rename here that missed the table would leave
# the sweep unable to recognise the process this module spawns, which spares an orphan
# and then drops its tracking entry. The import direction is the allowed one: the ACP
# layer may read ``agent_sdk.backends`` (a stdlib-only leaf it already imports for
# ``launch_for``), while ``session_pid`` may not import the ACP layer at all --
# ``scripts/check_agent_sdk_boundary.py`` counts even a type-only import as knowledge.
# The one name NOT read from the table, and the reason is what happens on a miss. An
# index raises at import, so a registry that stopped carrying this key would stop the
# whole module importing -- and this is the DEFAULT backend, so that failure takes the
# path a user reaches with no configuration at all, for a name that has never varied. The
# bespoke Node adapters are indexed because their construction is already
# registry-driven; kiro's is not, and coupling it here would buy one fewer literal at the
# cost of a new import-time failure mode. Equality with the table is asserted by
# ``test_pid_lifecycle``, so the two cannot drift silently.
KIRO_CLI_BIN = "kiro-cli"
KIRO_CLI_SUBCMD = "acp"


# ── codex-acp (ACP_BACKEND_CODEX) ──
# A Node stdio server that boots the Codex app server and translates ACP onto its
# operations.  The ``codex`` CLI does not serve ACP itself -- it reads ``acp`` as a
# prompt -- so the adapter is the transport, not an optimization.  It takes no argv
# beyond its own path: any invocation enters stdio-server mode and blocks on stdin.
CODEX_ACP_BIN = ACP_BACKEND_PROCESS_NAMES[ACP_BACKEND_CODEX]
CODEX_ACP_NPM_PKG = ACP_BACKEND_NODE_ADAPTER_PACKAGES[ACP_BACKEND_CODEX]
_CODEX_ACP_PKG_ENTRY = Path(CODEX_ACP_NPM_PKG, *NODE_ADAPTER_ENTRY_SEGMENTS)
# The hoisted-dependency completeness check every Node adapter shares: codex-acp
# imports @agentclientprotocol/sdk, so a root carrying the entry script without it
# dies at ESM import time -- after the child is spawned.
_CODEX_ACP_DEP_MARKER = launch_mod.ACP_SDK_DEP_MARKER
# Explicit override, spelled the way the adapter's own documentation spells it.
_ENV_CODEX_ACP_BIN = "CODEX_ACP_BIN"
# The ``codex`` binary codex-acp spawns ``app-server`` from: the adapter reads
# CODEX_PATH itself, and otherwise runs this script from its npm dependency.
_ENV_CODEX_PATH = "CODEX_PATH"
_CODEX_CLI_ENTRY = Path("@openai", "codex", "bin", "codex.js")


class _KiroExecutableTrustError(RuntimeError):
    """Resolved Kiro CLI bytes are not approved for credential-bearing ACP."""


# Named by the path callers import it from: an error chain renders each raised class
# as ``module.qualname`` (``subagent._describe_exception``), and that text reaches the
# Subagents panel and tracebacks, so this module's name must not leak into it.
_KiroExecutableTrustError.__module__ = "kiro_crew.acp.client"


def _resolve_kiro_bin(
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> str | None:
    """Resolve the user's installed Kiro CLI, to be launched in place.

    Returns the installed binary's own path. Kiro Crew never copies the CLI and
    executes the copy: Kiro CLI 2.15+ dispatches subcommands by exec'ing a
    sibling executable resolved relative to its own path, which a copy into a
    private directory destroys.

    *environ* and *home* exist so a caller that also needs to REPORT the search
    can pin both to one reading of the environment. ``known_kiro_cli_dirs`` is a
    pure function of ``(platform, home, environ)``, so passing the same mapping
    here and to the diagnostic guarantees the directories named in a "not found"
    message are the directories that were actually searched. Both default to the
    live values, so every other caller is unchanged.
    """

    executable = resolve_kiro_cli(environ=environ, home=home)
    if not executable:
        return executable
    # Deferred to keep the low-level resolver import graph acyclic:
    # kiro_prerequisite imports sandbox helpers that this module also uses.
    from kiro_crew.kiro_prerequisite import snapshot_trusted_acp_executable

    try:
        if platform_compat.IS_WINDOWS:
            snapshot = snapshot_trusted_acp_executable(
                executable,
                platform_name="win32",
                environ=os.environ,
            )
        else:
            snapshot = snapshot_trusted_acp_executable(executable)
    except (OSError, ValueError) as exc:
        raise _KiroExecutableTrustError(str(exc)) from exc
    return snapshot.launch_path


async def _resolve_kiro_bin_for_spawn(
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> str | None:
    """Resolve the Kiro CLI path off the event loop.

    Plain ``to_thread`` — deliberately NOT shielded. The shield existed only to
    reclaim a snapshot descriptor when the caller was cancelled mid-resolve;
    with the CLI launched in place there is no resource to reclaim. Keeping the
    shield would actively harm: ``asyncio.shield`` only marks the inner task's
    result retrieved when the OUTER future is cancelled, but here it is the
    awaiting task that gets cancelled, so a resolve that raises concurrently
    (e.g. mid-self-update, when the binary transiently fails the runnable check)
    leaves an unretrieved exception. That surfaces at GC as "Task exception was
    never retrieved" and the gateway's asyncio handler writes a full false
    ASYNCIO UNHANDLED record to crash.log for an ordinary tab close.
    """

    return await asyncio.to_thread(_resolve_kiro_bin, environ=environ, home=home)


def kiro_cli_not_found_message(
    *,
    environ: Mapping[str, str],
    home: Path,
) -> str:
    """The one message for "the Kiro CLI is not where we looked".

    Every spawn path that resolves the CLI has to answer the same two-way
    question a bare name cannot: is the binary not installed, or is its install
    directory outside the search? :func:`env.describe_search_path` exists for
    that, and this function is where the ACP paths get it, so the client and the
    runtime cannot drift into reporting the same failure differently (the same
    single-source rule ``_resolve_kiro_bin_for_spawn`` and
    ``_drain_oversize_line`` are already shared under).

    Two properties are deliberate:

    * The directories are computed from the *caller's* ``environ`` and ``home``,
      not a fresh read. ``known_kiro_cli_dirs`` is a pure function of
      ``(platform, home, environ)``, so a caller that passes the same mapping it
      resolved against gets a message naming the directories actually searched —
      the same guarantee the Claude adapter carries.
    * The message never says "in PATH". Resolution also walks
      ``%LOCALAPPDATA%\\Kiro-Cli``, ``%ProgramFiles%\\Kiro-Cli`` and the
      ``KIROCREW_KIRO_BIN`` override, so "not found in PATH" sent a reader whose
      install was simply uncovered off to check the one thing that was not the
      question. It can send them further still: ``where kiro-cli`` finds nothing,
      the app bundle DOES contain a ``kirocrew.exe`` — Kiro Crew's OWN console
      script — and the conclusion invited is that the agent CLI has been renamed
      and this lookup left stale. Naming the searched directories and the
      override makes both wrong turns unavailable.

    Off the event loop when called from async code: expanding the inherited PATH
    touches the filesystem.
    """
    # Local import: ``kiro_prerequisite`` pulls in the sandbox plane that this
    # module also feeds, and the sibling ``snapshot_trusted_acp_executable``
    # import above is deferred for the same acyclicity reason.
    from kiro_crew.kiro_prerequisite import OFFICIAL_INSTALL_DOCS_URL

    searched_dirs = known_kiro_cli_dirs(sys.platform, home, environ)
    return (
        f"{KIRO_CLI_BIN} not found "
        f"({describe_search_path(os.pathsep.join(searched_dirs))}). "
        f"Install it from {OFFICIAL_INSTALL_DOCS_URL}, or point KIROCREW_KIRO_BIN "
        f"at the binary."
    )


_codex_acp_argv_cache: tuple[list[str] | None, str] | object = launch_mod._UNRESOLVED


def _resolve_codex_acp_bin() -> tuple[list[str] | None, str]:
    """Find the codex-acp Node entry script and the PATH searched for it.

    The shared ladder with this adapter's parameters; ``CODEX_ACP_BIN`` is the
    override.
    """
    return launch_mod._resolve_node_adapter_argv(
        bin_name=CODEX_ACP_BIN,
        override_env=_ENV_CODEX_ACP_BIN,
        vendored_entry=lambda: launch_mod._vendored_adapter_entry(
            _CODEX_ACP_PKG_ENTRY, _CODEX_ACP_DEP_MARKER
        ),
        package_entry=_CODEX_ACP_PKG_ENTRY,
    )


def codex_acp_not_found_message(search_path: str) -> str:
    """The one wording for "the codex adapter is not installed".

    Both transports that spawn codex-acp raise it, so it is authored once: two
    copies drift, and this text is the operator's only instruction for fixing the
    install. *search_path* is what the resolver actually walked -- passed in
    rather than re-read, so a "searched ..." line can never name a directory the
    search skipped.
    """
    return (
        f"{CODEX_ACP_BIN} not found "
        f"({describe_search_path(search_path)}). Install it with "
        f"'{CODEX_ACP_TESTED_INSTALL}' (or add it as a project "
        f"dependency), or set {_ENV_CODEX_ACP_BIN} to its entry script. "
        f"The 'codex' CLI alone does not serve ACP."
    )


#: Suffixes Node runs as a script; a ``CODEX_PATH`` or adapter entry ending in one
#: is launched as ``[node, script]`` rather than executed directly.
_NODE_SCRIPT_SUFFIXES = frozenset({".js", ".mjs", ".cjs"})

#: :attr:`CodexCliResolution.reason` values (declared in
#: :mod:`kiro_crew.agent_sdk.backends_launch`). Empty means ``argv`` is set.


class CodexCliResolution(NamedTuple):
    """What :func:`resolve_codex_cli` found, and why not when it found nothing.

    ``reason`` separates the three failures a caller words differently: a set but
    unusable ``CODEX_PATH`` (``detail`` says why), no codex-acp adapter at all, and
    an adapter that WAS found but whose ``@openai/codex`` dependency could not be
    located from it (a launcher shim, a native adapter binary, no node).
    """

    argv: list[str] | None
    search_path: str
    reason: str = ""
    detail: str = ""


#: Named by the path callers import it from, like ``_KiroExecutableTrustError``.
CodexCliResolution.__module__ = "kiro_crew.acp.client"


def _node_for_script(script: str, search_path: str) -> str | None:
    """The node the adapter ladder would pick for *script*."""
    return launch_mod._resolve_node_for_script(script) or shutil.which("node", path=search_path)


def _codex_path_override(override: str) -> CodexCliResolution:
    """Resolve a set ``CODEX_PATH`` to an absolute argv, or say why it cannot run.

    Absolute against the gateway's cwd, because the dictation child is spawned
    from an empty temporary directory where a relative path does not resolve. A
    script is realpath'd and run with node; a native binary must be executable.
    """
    search_path = augmented_path(os.environ.get("PATH", ""))
    path = os.path.abspath(override)
    if not os.path.isfile(path):
        return CodexCliResolution(
            None, search_path, CODEX_CLI_OVERRIDE_UNUSABLE, f"CODEX_PATH={path} is not a file."
        )
    if Path(path).suffix.lower() in _NODE_SCRIPT_SUFFIXES:
        script = os.path.realpath(path)
        node = _node_for_script(script, search_path)
        if node is None:
            return CodexCliResolution(
                None,
                search_path,
                CODEX_CLI_OVERRIDE_UNUSABLE,
                f"CODEX_PATH={path} is a Node script, but node was not found.",
            )
        return CodexCliResolution([node, script], search_path)
    if not platform_compat.is_executable_file(path):
        return CodexCliResolution(
            None, search_path, CODEX_CLI_OVERRIDE_UNUSABLE, f"CODEX_PATH={path} is not executable."
        )
    return CodexCliResolution([path], search_path)


def resolve_codex_cli() -> CodexCliResolution:
    """The argv prefix for the ``codex`` CLI the codex-acp adapter would run.

    The adapter's own choice, so a caller that talks to ``codex app-server``
    directly runs the same binary as the Codex model provider: ``CODEX_PATH``
    when it is set, else the ``@openai/codex`` script resolved the way Node
    resolves the adapter's bare import, from the adapter entry's real path. The
    adapter is found by :func:`_resolve_codex_acp_bin`, so there is no second
    search ladder. A set ``CODEX_PATH`` that cannot run is reported, never
    skipped in favour of the adapter: the operator chose it.
    """
    override = os.environ.get(_ENV_CODEX_PATH)
    if override:
        return _codex_path_override(override)
    adapter_argv, search_path = _resolve_codex_acp_bin()
    if not adapter_argv:
        return CodexCliResolution(None, search_path, CODEX_CLI_ADAPTER_MISSING)
    unresolved = CodexCliResolution(None, search_path, CODEX_CLI_UNRESOLVED)
    if len(adapter_argv) > 2:
        return unresolved
    entry = os.path.realpath(adapter_argv[-1])
    shim_target = launch_mod._npm_windows_shim_target(
        adapter_argv[-1], CODEX_ACP_BIN, _CODEX_ACP_PKG_ENTRY
    )
    if len(adapter_argv) == 2:
        node: str | None = adapter_argv[0]
    elif Path(entry).suffix.lower() in _NODE_SCRIPT_SUFFIXES:
        # An executable npm bin link (``npm i -g``): the ladder runs it as-is and its
        # shebang picks node. The same node rungs the ladder uses for a script.
        node = _node_for_script(entry, search_path)
    elif shim_target is not None:
        # An npm Windows shim (``npm i -g`` there writes text shims, not links): the
        # Codex dependency is found from the adapter script the shim launches.
        entry = os.path.realpath(shim_target)
        node = _node_for_script(entry, search_path)
    else:
        # A native adapter or a launcher shim (Volta, asdf): no node_modules tree
        # to find the Codex dependency in.
        node = None
    if node is None:
        return unresolved
    for node_modules in launch_mod._node_module_search_dirs(Path(entry).parent):
        script = node_modules / _CODEX_CLI_ENTRY
        if script.is_file():
            return CodexCliResolution([node, str(script)], search_path)
    return unresolved


#: The data-root override variables the identity store consults, DERIVED from
#: ``identity_stores.IDENTITY_STORE_ROOTS`` so this set cannot drift from the table
#: that actually resolves the store. Today: ``XDG_DATA_HOME`` (POSIX),
#: ``LOCALAPPDATA`` and ``APPDATA`` (Windows). macOS rows carry no env var (fixed
#: anchor), so nothing is scrubbed for them. Consumed by
#: :func:`_apply_pod_home_remap`, which pops each one from a pod child's env.
IDENTITY_STORE_ROOT_ENV_VARS: frozenset[str] = frozenset(
    root.env_var for root in IDENTITY_STORE_ROOTS if root.env_var
)


#: Credential POINTERS: variables whose VALUE is an absolute path or URL the AWS
#: SDK chain dereferences to obtain credentials. Popped from a pod child's env by
#: :func:`_apply_pod_home_remap`.
#:
#: Why this is an explicit list and not a derivation. ``IDENTITY_STORE_ROOT_ENV_VARS``
#: is derived from ``identity_stores.IDENTITY_STORE_ROOTS`` and correctly does NOT
#: cover these: a store ROOT is a directory the product's own layout hangs off, while
#: these name a credential FILE or a credential ENDPOINT directly. No table in this
#: repo enumerates them, so deriving them would mean inventing one whose only
#: consumer is this scrub -- a list with extra steps. They are enumerated here, with
#: the rule for extending it stated rather than implied: a variable belongs here when
#: its value is a LOCATION that yields credentials when followed.
#:
#: Why not ``sandbox._SENSITIVE_ENV_PREFIXES``, which is the repo's one global scrub.
#: That set covers the AWS key variables -- the ones that CARRY a key or a token --
#: and deliberately stops there, because the standard sandbox tier leaves the real
#: ``~/.aws`` visible so the AWS CLI and ``credential_process`` keep working for
#: non-pod agent turns. Adding pointers there would break that supported path
#: everywhere to fix a pod-only exposure. The exposure IS pod-only: outside a pod the
#: pointer and the fence agree about where credentials live, while inside one ``HOME``
#: moves and ``.aws/config`` / ``.aws/credentials`` / ``.aws/cli`` are empty-masked
#: under the new home -- so an inherited ABSOLUTE pointer at the host path walks
#: around the relocation entirely and the agent reads the operator's real credentials
#: by dereferencing it. One philosophy, two scopes: secrets are scrubbed globally,
#: pointers are scrubbed where the thing they point at has been relocated.
#:
#: REMOVED rather than re-anchored, for the same reason as the store roots: deleting
#: the variable lets the SDK's own ``$HOME``-relative default resolve under the pod
#: home (where the masks apply), and a wrong re-anchored value would fail OPEN.
CREDENTIAL_POINTER_ENV_VARS: frozenset[str] = frozenset(
    {
        # Credential/config FILES the SDK reads directly.
        "AWS_CONFIG_FILE",
        "AWS_SHARED_CREDENTIALS_FILE",
        # An OIDC token file exchanged for role credentials (web-identity flow).
        "AWS_WEB_IDENTITY_TOKEN_FILE",
        # The container credential provider: a URL the SDK GETs for credentials,
        # plus the bearer that authorizes that GET. Not a filesystem path, so no
        # mask or HOME remap can reach any of them -- which is exactly why they
        # have to be dropped from the env rather than fenced.
        #
        # The authorization token has TWO spellings and both must go. The ``_FILE``
        # form names a file holding the bearer; the bare form carries the bearer
        # IN THE VALUE, in plain text. Per the SDK reference the bare form is the
        # documented alternative used when ``_FILE`` is unset (and is what Lambda
        # SnapStart sets), so scrubbing only ``_FILE`` leaves the strictly worse
        # variable in the child's environment: a live bearer the agent can read
        # straight out of ``env`` with no file to open and no path to fence.
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        "AWS_CONTAINER_AUTHORIZATION_TOKEN",
        "AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE",
    }
)


def _apply_pod_home_remap(env: dict[str, str], *, pod_home_remap: bool) -> dict[str, str]:
    """Remap *env*'s ``HOME`` to the pod's own OAuth-grant tree, for a
    pod-spawned kiro-cli child ONLY. Mutates *env* in place and returns it.

    Gated on BOTH the pod marker (``KIROCREW_POD``, set by
    ``pod.runtime.build_pod_env`` for the whole pod gateway) and
    *pod_home_remap* (membership in ``ACP_BACKENDS_POD_HOME_REMAP`` --
    harness-parity H6/H7, never a bare backend-name comparison), so this touches
    nothing outside a pod and nothing for a harness whose credentials do not
    follow ``$HOME``. That set is deliberately NOT
    ``ACP_BACKENDS_INTERNAL_SANDBOX``: the two answer different questions --
    "does this harness carry its own OS sandbox?" versus "does relocating this
    harness's HOME move its credential store?" -- so reusing the sandbox set
    would hand a harness added there for sandbox reasons credential-relocation
    semantics it never opted into.

    The marker is compared EXACTLY to ``"1"`` rather than tested for
    truthiness. Every non-empty string is truthy in Python, so an inherited
    ``KIROCREW_POD=false`` or ``KIROCREW_POD=0`` would otherwise remap ``HOME``
    for a child that is not in a pod at all -- the inverse of what the value
    says.

    kiro-cli derives its MCP OAuth artifact directory
    (``mcp_grant.kiro_oauth_cache_dir()``) from the SPAWNED PROCESS's real
    ``$HOME`` -- there is no env var that
    relocates just that one subtree (see ``config.paths.kiro_oauth_cache_home``
    for why ``KIRO_HOME`` does not help either) -- so the only way to make
    kiro-cli's OWN writes land in the pod's tree is to remap the child's
    ``HOME`` at spawn time. ``KIROCREW_OS_HOME`` names the SAME directory
    ``config.paths.kiro_oauth_cache_home()`` resolves for the pod's ``mcp_grant``
    reads, which is what keeps kiro-cli's writer and every ``mcp_grant`` reader
    looking at one tree instead of two independent derivations of "where do
    grants live" (see ``mcp_grant.kiro_oauth_cache_dir``'s docstring for the
    split this closes).

    A remap absent ``KIROCREW_OS_HOME`` (the marker set with no pod-scoped
    directory to point at -- a malformed pod env, or a caller that set the
    marker without the directory) leaves ``env`` untouched: an unset ``HOME``
    on a spawned child would break far more than OAuth grants, so the fail
    mode here is "kiro-cli reads the real host home", the status quo, not a
    broken spawn.

    Three obligations come with moving ``HOME``, each closed here:

    * No host sign-in follows the child. Nothing copies kiro-cli's identity store
      into this tree (``pod.runtime_home._remove_staged_sign_in_copies`` deletes
      a copy an earlier release left), and the host's ``.aws/sso/cache`` is NOT
      copied either, so a pod's ``.aws/sso/cache`` starts empty and holds only
      grants the pod itself mints.
    * ``USERPROFILE`` moves WITH ``HOME`` (Windows spelling of the same
      concept) so a Windows pod does not read one remapped path and the other
      unremapped.
    * **AWS file-based credentials deliberately do NOT follow the child into the
      pod.** ``AWS_CONFIG_FILE`` / ``AWS_SHARED_CREDENTIALS_FILE`` default to
      ``$HOME/.aws/{config,credentials}`` when unset, so a remapped ``HOME``
      sends the credential chain at the pod's own tree. An earlier revision
      pinned both variables back to the REAL home so a pod agent turn could
      still reach the operator's profiles. That pin is REMOVED, because naming
      those files in the child environment is itself the leak: ``security.py``
      matches command TEXT and performs no variable expansion, so the exported
      name is a working alias for a path the sensitive-path fence refuses by
      name -- and the alias is retrievable through an unbounded set of
      spellings (``$VAR``, ``${VAR}``, ``%VAR%``, ``$env:VAR``,
      ``os.environ['VAR']``, ``$(printenv VAR)``, ``eval``, indirect expansion,
      a helper script). Closing one spelling at a time cannot close the class:
      a text matcher cannot see through them.
      which is the only fix that does not depend on out-matching command
      substitution.

      What this costs, stated rather than implied: **an ACP agent turn inside a
      pod has no inherited AWS credentials on any path.** Both legs are closed,
      and an earlier revision of this comment got the second one wrong:

      * FILE credentials: removing the exports means ``~/.aws/{config,credentials}``
        resolves under the remapped (empty) pod home, so a profile that lives only
        in a file -- including a ``credential_process`` profile -- does not resolve.
      * ENVIRONMENT credentials: ``sandbox.scrub_agent_subprocess_env`` scrubs
        ``_SENSITIVE_ENV_PREFIXES``, which holds the whole AWS key set, from
        every Kiro/ACP child. So the key id, the secret key, the session token
        and the older security-token alias never reach the agent turn even when
        the operator has them.

      ``build_pod_env`` keeps ``AWS_*``, which does NOT mean env-credentialed
      turns are unaffected: ``build_pod_env`` shapes the pod GATEWAY's
      environment, and the ACP child is scrubbed AFTER it, so the two statements
      are about different processes. The scrub is the stronger posture, and it is
      the intended one for a throwaway instance whose whole purpose is to not
      hold machine-level credentials.

      An operator who needs AWS from inside a pod therefore cannot get it by
      exporting credentials into their shell; that is a deliberate property of the
      agent-subprocess scrub, not something this function can or should undo.

      An operator who sets either pointer variable in their OWN environment has it
      REMOVED here too, which is the half a later round corrected: whose file the
      variable names does not change what the pod's agent obtains by dereferencing
      it, and an absolute host pointer walks around the ``HOME`` relocation
      entirely. ``CREDENTIAL_POINTER_ENV_VARS`` carries the whole family, so the
      scrub below covers an inherited pointer and a manufactured one alike.
    """
    if not pod_home_remap or env.get("KIROCREW_POD") != "1":
        return env
    os_home = env.get("KIROCREW_OS_HOME")
    if not os_home:
        return env
    env["HOME"] = os_home
    env["USERPROFILE"] = os_home
    # Remapping HOME alone is NOT enough. The identity store's root is
    # ``$HOME``-relative only when no OVERRIDE is set: ``identity_stores``
    # resolves each store from ``StoreRoot.env_var`` first (``XDG_DATA_HOME`` on
    # POSIX, ``LOCALAPPDATA`` / ``APPDATA`` on Windows; macOS anchors are fixed and
    # carry no env var). An inherited override pointing at a host path therefore
    # made the pod's kiro-cli read AND WRITE the HOST identity store, so its
    # sign-in state survived ``pod down`` -- the exact escape this remap exists to
    # prevent, reached around the side.
    #
    # REMOVED rather than re-anchored, deliberately. Deleting the variable lets the
    # product's own ``$HOME``-relative default resolve under ``os_home``, which is
    # the behaviour already tested and already staged into; re-anchoring would
    # invent a second spelling of "where the store lives" that has to stay in sync
    # with ``identity_stores`` forever, and a wrong value fails OPEN (a live store
    # somewhere unintended) instead of closed. The set is DERIVED from the store
    # table rather than restated, so a platform or product added there is scrubbed
    # here without a second edit.
    for var in IDENTITY_STORE_ROOT_ENV_VARS:
        env.pop(var, None)
    # Credential pointers, same removal for a different reason: their value is a
    # LOCATION that yields credentials when followed, and an operator-set absolute
    # one still names the HOST's file after ``HOME`` has moved. See
    # ``CREDENTIAL_POINTER_ENV_VARS`` for why this set is explicit and why it is not
    # folded into the repo's global secret scrub.
    for var in CREDENTIAL_POINTER_ENV_VARS:
        env.pop(var, None)
    return env


#: The executable name inside a toolbox kiro-cli bundle. The installed
#: ``kiro-cli`` is frequently a SHIM that prefers ``exec aim sandbox --client
#: kiro-cli "$@"`` and falls back to ``exec "$KIRO_CLI_PATH"``, which it derives
#: as ``<bundle root>/kiro-cli`` from its own resolved symlink chain. Naming the
#: same executable here keeps :func:`_kiro_cli_bundle_binary` single-sourced with
#: the shim's own fallback instead of hardcoding one install layout.
_KIRO_CLI_BUNDLE_EXECUTABLE = "kiro-cli"


def _kiro_cli_bundle_binary(
    executable: str,
    *,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """The bundle binary the kiro-cli shim's OWN fallback would exec, or ``None``.

    Mirrors the shim's two-step resolution rather than inventing a third one:
    an executable ``KIRO_CLI_PATH`` wins outright (the shim honors a pre-set
    value before it computes anything), otherwise the shim resolves its own
    symlink chain, takes ``<dirname>/..`` as the bundle root and execs
    ``<bundle root>/kiro-cli``.

    Returns ``None`` -- meaning "spawn what was resolved, unchanged" -- for every
    case where the swap is not provably available: *executable* IS already the
    bundle binary (the computed candidate resolves back to it), the candidate
    does not exist, or it is not executable. A caller therefore never has to
    handle a path that cannot be spawned, and a host with no toolbox bundle keeps
    the status quo instead of failing at spawn time.
    """
    env = os.environ if environ is None else environ
    pinned = env.get("KIRO_CLI_PATH")
    if pinned and os.path.isfile(pinned) and os.access(pinned, os.X_OK):
        return pinned
    try:
        real = os.path.realpath(executable)
        candidate = os.path.join(
            os.path.dirname(os.path.dirname(real)), _KIRO_CLI_BUNDLE_EXECUTABLE
        )
    except OSError:  # pragma: no cover - defensive; a spawn must not fail on this
        return None
    if os.path.realpath(candidate) == real:
        return None  # already the bundle binary; the shim is not in the chain
    if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
        return candidate
    return None


#: The path tail a macOS ``.app`` install puts the kiro-cli binary at. A multi-call
#: kiro-cli locates the sibling it execs by searching for this tail in its OWN
#: executable path, so it is the one layout where resolving a symlink is safe.
_MACOS_APP_BUNDLE_SUFFIX = ".app"
_MACOS_APP_BUNDLE_TAIL = ("Contents", "MacOS")


def _kiro_cli_app_bundle_target(executable: str) -> str | None:
    """The macOS ``.app`` kiro-cli binary *executable* symlinks to, or ``None``.

    Verifies the LAYOUT, not just that the link resolves: each condition is one the
    target must satisfy for the child's own sibling search to succeed afterwards.
    Same basename keeps an ``argv[0]``-dispatching multiplexer out; the
    ``<basename>-`` sibling proves this is the multi-call binary.
    """
    try:
        real = os.path.realpath(executable)
        if real == executable:
            return None
        name = os.path.basename(real)
        if name != os.path.basename(executable):
            return None
        macos_dir = os.path.dirname(real)
        contents_dir = os.path.dirname(macos_dir)
        app_dir = os.path.dirname(contents_dir)
        tail = (os.path.basename(contents_dir), os.path.basename(macos_dir))
        if tail != _MACOS_APP_BUNDLE_TAIL:
            return None
        if not os.path.basename(app_dir).endswith(_MACOS_APP_BUNDLE_SUFFIX):
            return None
        if not os.path.isfile(real) or not os.access(real, os.X_OK):
            return None
        siblings = os.listdir(macos_dir)
    except OSError:  # pragma: no cover - defensive; a spawn must not fail on this
        return None
    if not any(entry.startswith(f"{name}-") for entry in siblings):
        return None
    return real


def apply_pod_bundle_spawn(
    argv: list[str],
    *,
    backend: str,
    internal_sandbox: bool | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[list[str], bool]:
    """Resolve a pod child's kiro-cli spawn: which binary, and who sandboxes it.

    Returns ``(argv, delegate_internal_sandbox)``. The second element is what
    callers pass as ``wrap_argv``'s ``is_kiro_cli``, so the binary choice and the
    sandbox-ownership choice cannot drift apart -- they are one decision with one
    cause, made here once for both ACP transports rather than restated in each.

    **Outside a pod this is a no-op by construction**: *argv* is returned
    unchanged and ``delegate_internal_sandbox`` is *internal_sandbox*, the
    launch's own verdict (``spawn_delegates_to_internal_sandbox``, decided from
    the spawn plan because a harness's route decides it). ``None`` reads plain
    membership in ``ACP_BACKENDS_INTERNAL_SANDBOX``, for a caller with no plan.
    The exception is stated POSITIVELY (pod condition true) and gated on exactly
    the conditions that make
    :func:`_apply_pod_home_remap` fire -- the pod marker compared exactly to
    ``"1"``, membership in ``ACP_BACKENDS_POD_HOME_REMAP``, and a
    ``KIROCREW_OS_HOME`` to point at -- never on a backend negation, so a harness
    added to a set for some other reason cannot inherit this behaviour by
    accident (harness-parity H6/H7).

    **Why a pod child must not run the shim.** The remap gives the child a
    pod-owned ``HOME`` so kiro-cli's OAuth grants die with the pod. The installed
    ``kiro-cli`` is a shim that prefers ``aim sandbox``, and toolbox's sandbox
    builds its mount plan around the REAL user home: under a remapped ``HOME`` it
    fails to construct at all, exiting before kiro-cli starts (observed as
    ``Failed to spawn child process: Device or resource busy (os error 16)``, and
    inside a pod as ``toolbox: Unable to run aim: Command "aim" doesn't appear to
    be associated with any tool`` followed by a broken ACP pipe). Staging state
    into the pod home does not help -- an empty os-home, one carrying a
    ``.toolbox`` symlink, and one carrying a real ``.toolbox`` skeleton all fail
    identically -- because the obstacle is toolbox's mount plan, not a file the
    child cannot find. The bundle binary the shim itself falls back to has no
    such dependency: under the same remapped ``HOME`` it starts and reaches its
    normal "not logged in" state.

    **So Kiro Crew's own sandbox takes over for that child.** Skipping the
    seatbelt/delegation is only sound while kiro-cli's internal sandbox actually
    runs; bypassing the shim means it does not, so ``delegate_internal_sandbox``
    goes ``False`` and ``wrap_argv`` wraps the child in Crew's launcher instead.
    The substitution is per-pod-child and never reaches a host session.

    If the bundle binary cannot be located, one further layout resolves: a symlinked
    ``argv[0]`` whose target :func:`_kiro_cli_app_bundle_target` verifies as a macOS
    ``.app`` binary. Its exec'd sibling shares that directory -- which is why the
    fixed-depth candidate above misses it -- so the real name puts the sibling beside
    the child instead of under the remapped ``HOME``.
    ``delegate_internal_sandbox`` goes ``False``, though not for the swap's reason:
    no shim is in this chain, and delegating would instead skip Crew's seatbelt for
    an internal sandbox whose behaviour under the pod's remapped ``HOME`` Crew cannot
    verify -- that remap already broke the other sandbox in this chain. Uncertainty
    resolves toward our own layer, the direction
    :func:`sandbox.kiro_internal_sandbox_enabled` states for itself. Failing both,
    the pair degrades to the status quo (shim, internal sandbox) rather than spawning
    something unlaunchable; a child that cannot bootstrap fails its own spawn with
    its reason, rather than being papered over here.
    """
    delegate = (
        backend in ACP_BACKENDS_INTERNAL_SANDBOX if internal_sandbox is None else internal_sandbox
    )
    env = os.environ if environ is None else environ
    if env.get("KIROCREW_POD") != "1":
        return argv, delegate
    if backend not in ACP_BACKENDS_POD_HOME_REMAP or not env.get("KIROCREW_OS_HOME"):
        return argv, delegate
    if not argv:  # pragma: no cover - defensive; callers always pass argv[0]
        return argv, delegate
    bundle = _kiro_cli_bundle_binary(argv[0], environ=env)
    if bundle is None:
        bundle = _kiro_cli_app_bundle_target(argv[0])
    if bundle is None:
        return argv, delegate
    return [bundle, *argv[1:]], False


def finish_suspended_spawn(
    process: asyncio.subprocess.Process,
    pid: int,
    *,
    label: str,
    background: bool = False,
    before_resume: Callable[[], bool] | None = None,
) -> None:
    """Apply the Windows resource ceiling to a just-spawned child, then resume it.

    **Call this from an executor, never inline on the event loop.** On Windows it
    reads the config file (through ``apply_windows_resource_ceiling``) and walks
    two Toolhelp snapshots — the process table for the ownership check and the
    system-wide THREAD table to resume — so a slow config store or a loaded
    machine would otherwise stall every other session on that loop. Both ACP
    spawn sites wrap it in ``run_in_executor(subprocess_executor(), ...)``. It
    stays synchronous rather than becoming a coroutine because every step is
    blocking ctypes work with no await point to offer.

    Both ACP spawn sites (:meth:`AcpClient._spawn` and ``AcpRuntime._spawn``)
    create the session host with ``creationflags |=
    platform_compat.CREATE_SUSPENDED`` and call this immediately afterwards. On
    POSIX every step is a no-op — ``CREATE_SUSPENDED`` is 0 there, so the child
    was never suspended — which keeps one code path for both platforms.

    Why suspended: ``cgroup_scope_argv`` is a no-op on Windows (no systemd), so
    without this the agent and every MCP server it spawns would run with NO
    fork-bomb and NO memory-DoS ceiling. A Job object cannot be an argv prefix,
    so it must be attached to a live pid — and job membership covers a member's
    FUTURE descendants only. Attaching to an already-running kiro-cli would
    therefore leave a window in which it could spawn an MCP server that escapes
    the ceiling. ``CREATE_SUSPENDED`` closes that window by construction: the
    child has not executed a single instruction, so it provably has no
    descendants. Assign the job, then resume.

    A resume failure is FATAL, but only when the child is actually there: a
    process that exists yet cannot be resumed is alive-but-frozen, and letting it
    masquerade as a running agent would hang the session on the ACP handshake
    with no diagnosis. Kill it and raise instead. If the pid is already gone
    there is nothing frozen to worry about — it exited on its own — so note it
    and let the handshake surface the real error.

    The ceiling itself fails SOFT (``apply_windows_resource_ceiling`` logs a
    SECURITY warning and returns False): a missing ceiling must not break the
    gateway. Only the resume may abort the spawn, which is why it runs from a
    ``finally`` — a raising ceiling must still leave the child resumed or killed,
    never frozen.

    The two DESTRUCTIVE steps are gated on confirmed ownership: the pid's parent
    must be this process. A Job object would impose a process and memory ceiling
    on a stranger, and the unresumable branch KILLS what it is holding, so
    neither may ever act on a pid we did not create. The resume itself is NOT
    gated, because ``ResumeThread`` on a thread that is not suspended is a
    documented no-op (its suspend count is already 0) — and leaving our own child
    frozen would hang the session forever on the handshake with no diagnosis.

    The agent job (``windows_agent_job``) is the exception to failing soft: the
    owner-token check tells an agent's process apart by it, so a runtime that is
    not in it must not run. When the join fails, or ownership cannot be
    confirmed so the join cannot be attempted, the child is killed through
    *process* (the handle this spawn created, which can only reach this child)
    before it is resumed, and an :class:`AcpError` is raised; an unconfirmed
    ownership read is transient, so the next spawn tries again.

    *background* is the runtime's background role, handed to the ceiling so
    ``agent.windows_background_qos`` can mark the tree as background work while
    it is still suspended (``kiro_crew.windows_background_qos``).

    *before_resume* (``launch_child_stop.admitted_until_resume``) is asked right
    before the resume whether the shared scratch directory the child mounts is
    still admitted. When it is not, the child is killed without ever running and
    a transient :class:`AcpError` is raised, so the next spawn checks it again.
    That kill goes through *process*, the handle this spawn created, so it can only
    reach this child and needs no ownership check.
    """
    owned = not platform_compat.IS_WINDOWS or platform_compat.get_ppid(pid) == os.getpid()
    # An unconfirmed pid that names no live process has nothing to contain: the
    # handshake reports why the child is gone, as before.
    from kiro_crew import windows_agent_job

    contained = owned or not windows_agent_job.may_be_running(pid)
    try:
        if owned and platform_compat.IS_WINDOWS:
            # Before the ceiling job, so that job nests inside the agent job.
            from kiro_crew import windows_agent_job

            contained = windows_agent_job.join(pid)
        if owned and background:
            apply_windows_resource_ceiling(pid, background=True)
        elif owned:
            apply_windows_resource_ceiling(pid)
        else:
            logger.debug(
                "PID %d is not a confirmed child of this process; skipping the Windows "
                "resource ceiling rather than bounding a foreign process",
                pid,
            )
    finally:
        if not contained:
            # The owner-token check tells an agent's process apart by this job;
            # a runtime outside it must not run.
            logger.error(
                "Could not add suspended %s (PID %d) to the agent job%s; killing it unresumed",
                label,
                pid,
                "" if owned else " (its parent could not be confirmed)",
            )
            with contextlib.suppress(OSError, ProcessLookupError):
                process.kill()
            raise AcpError(
                f"failed to add {label} (PID {pid}) to the Windows agent job",
                transient=not owned,
            )
        if platform_compat.IS_WINDOWS and before_resume is not None and not before_resume():
            logger.warning(
                "agent-scratch: the shared scratch directory of suspended %s (PID %d) was "
                "refused before its resume; killing it unresumed",
                label,
                pid,
            )
            with contextlib.suppress(OSError, ProcessLookupError):
                process.kill()
            raise AcpError(
                "the shared scratch directory was refused during the spawn; "
                "the next spawn checks it again",
                transient=True,
            )
        if platform_compat.IS_WINDOWS and not platform_compat.resume_process_main_thread(pid):
            if owned and platform_compat.pid_exists(pid):
                logger.error(
                    "Could not resume suspended %s (PID %d); killing it rather than "
                    "leaving a frozen process that looks like a live agent",
                    label,
                    pid,
                )
                try:
                    process.kill()
                except Exception:
                    logger.debug("kill of unresumable child failed", exc_info=True)
                raise AcpError(
                    f"failed to resume {label} (PID {pid}) after applying Windows "
                    f"Job object resource limits"
                )
            logger.debug(
                "Nothing to resume for PID %d — it is gone, or not ours to kill; the "
                "handshake will report the real failure",
                pid,
            )


def _exit_origin(code: int | None, sent: tuple[int, str] | None) -> str:
    """Name the signal behind a negative exit code and whether this client sent it.

    A signal this client did not send is not necessarily an outside one: the
    child raises SIGSEGV or SIGABRT on itself, and another Crew path (the
    orphan sweep) signals it without touching ``sent``. The client cannot tell
    those apart, so it claims only that it did not send the signal.
    """
    if code is None or code >= 0:
        return ""
    try:
        name = signal.Signals(-code).name
    except ValueError:
        name = f"signal {-code}"
    who = f"killed by Crew ({sent[1]})" if sent and sent[0] == -code else "not sent by this client"
    return f", {name}, {who}"


def _launch_tools() -> LaunchTools:
    """The launch tail's collaborators, as THIS module binds them right now.

    Read at each launch, so a test that rebinds one of these names on
    ``kiro_crew.acp.client`` reaches the launch this client starts.
    """
    return LaunchTools(
        logger=logger,
        platform_compat=platform_compat,
        agent_scratch=agent_scratch,
        apply_pod_bundle_spawn=apply_pod_bundle_spawn,
        forward_ssh_auth_sock=_forward_ssh_auth_sock,
        wrap_argv_async=wrap_argv_async,
        wrap_argv=wrap_argv,
        wrapped_by_crew_sandbox=wrapped_by_crew_sandbox,
        cgroup_scope_argv=cgroup_scope_argv,
        augmented_path=augmented_path,
        scrub_agent_subprocess_env=scrub_agent_subprocess_env,
        apply_pod_home_remap=_apply_pod_home_remap,
        inject_xdist_auto_cap=inject_xdist_auto_cap,
        bind_voice_safe_agent_workspace_async=bind_voice_safe_agent_workspace_async,
        create_subprocess_limited=create_subprocess_limited,
        agent_env_overlay=agent_env_overlay,
    )


def _prepare_spawn_workspace(self: AcpClient) -> None:
    """Create the session's work dir, then snapshot its spec for the detector.

    Two blocking reads folded into ONE executor hop, and the fold is the
    point: the mkdir was already awaited here, so carrying the snapshot with
    it means the unresolved-ref detector adds no suspension point to any
    backend's construction path -- kiro-cli's included, which is what
    harness-parity H13 protects. Nothing is deferred or reordered: the mkdir
    still runs first and still raises, because the spawn genuinely cannot
    proceed without the directory.

    The snapshot half is best-effort and comes SECOND for that reason. It
    cannot fail the spawn (see :meth:`_read_mcp_ref_spec`), and it is skipped
    outright when the mkdir raises -- a session with no work dir has no
    diagnostic to report. It carries the names of the ``mcp.json`` servers the
    spec's opt-in mounts, a read that never raises either. On a mirrored host it
    leaves out the ``kirocrew-mate`` the array withholds from this session.
    """
    # First, before anything is made or written in a conversation's folders.
    launch_mod.refuse_moved_workspace(self._session_key)
    ensure_directory(self._work_dir)  # 0700 only when it is in the data home
    # A stored skill-view name is never the agent to launch: it maps back to
    # the agent it was built from, whose current view the spawn prepares.
    # Folded into this hop for the reason above (it may read one sidecar).
    from kiro_crew.acp.skill_projection import RetiredSkillView, source_agent_name

    try:
        self._agent = source_agent_name(self._agent)
    except RetiredSkillView as exc:
        raise AcpError(str(exc)) from exc
    self._mcp_ref_spec = self._read_mcp_ref_spec()
    self._mcp_json_names = mcp_json_server_names(self._mcp_ref_spec, self.backend, self._work_dir)
    # The servers the spec writer dropped for a command not found: the array never
    # carries them, so the report names them (``_begin_session_report``).
    self._mcp_spec_dropped = spec_dropped_servers(self._agent, self._mcp_ref_spec)
    from kiro_crew.providers.mirrors import has_mirror

    if has_mirror(self.backend):
        # A mirrored array leaves kirocrew-mate out of a session no tool of it answers
        # (``_resolve_session_mcp_servers``), and only the array satisfies a ref on
        # this host, so the guard judges the spec that array is built for. Taken after
        # the drop record above, which the spec's own entry still answers.
        from kiro_crew.member_mate_tools import without_idle_mate_server

        self._mcp_ref_spec = without_idle_mate_server(
            self._mcp_ref_spec, self._agent, self._session_key
        )


def _agent_env_for_spawn(self: AcpClient) -> dict[str, str]:
    """``agent.env`` for the spawn in progress, read at most once per spawn.

    A harness's tool-gate read-back and the launch tail both take it from
    here, so a config save between them cannot point the child at a config
    the read-back never checked. Blocking on the first call (reads config);
    callers run it off the loop.
    """
    if self._agent_env_snapshot is None:
        self._agent_env_snapshot = agent_env_overlay()
    return self._agent_env_snapshot


def _apply_session_identity_env(self: AcpClient, env: dict[str, str]) -> None:
    """Put this session's identity on the child's environment.

    The two values are NOT symmetric, and the asymmetry is the point.

    The TOKEN is carried unconditionally, because a warm-pool client is spawned
    with no session key at all — that is what makes it poolable — and a child's
    environment is fixed at spawn. A token withheld there can never be added
    later, so conditioning it on the key would strip it from exactly the children
    that need it most: the pooled ones, whose identity has to survive a
    ``rekey()``. It survives because the token is minted in ``__init__`` and its
    signed mapping is (re)published when the session key becomes known, so a
    child holding a token and no key still resolves — through the mapping — to
    whichever session claimed the process.

    The KEY is conditioned, because it is a value and not a pointer: an inherited
    one names a session this client is not serving, and the resolver would read
    it as identity. The token cannot go stale the same way — its mapping is
    rewritten on every rekey, so the same token names the current owner — which
    is also why the resolver prefers it.

    Overwriting rather than popping is what keeps a reused ``env`` mapping honest:
    whatever token it arrived with, it leaves carrying THIS client's.

    The process environment is the right carrier HERE and only here: one
    ``AcpClient`` drives one child serving one session, so the process names
    exactly one session. On the shared runtime the same env would name whichever
    session claimed the process, which is why identity travels per-element there
    (``AcpRuntime._own_stub_session`` and the mirror projections).

    Mutates *env* in place, matching the surrounding block in :meth:`_spawn`.
    """
    if self._stub_session_token:
        env[STUB_SESSION_TOKEN_ENV] = self._stub_session_token
    else:
        # No token to name this client with (a test double, a build that could
        # not mint one). Carrying an empty value would present a token the
        # mapping can never verify, which the resolver would try FIRST.
        env.pop(STUB_SESSION_TOKEN_ENV, None)
    if self._session_key:
        env["KIROCREW_SESSION_KEY"] = self._session_key
    else:
        env.pop("KIROCREW_SESSION_KEY", None)


def _resolve_spawn_agent_argv(self: AcpClient) -> str:
    """The ``--agent`` value for the launch, converting a refusal to ``AcpError``.

    ``spawn_agent`` resolves a projected name/stem but raises a bare
    ``ValueError`` for an ``errors`` entry (an authored ``@kirocrew-core``
    exclusion, or the "its spec could not be read" refusal row). Raised raw out
    of ``_spawn`` that ``ValueError`` escapes ``ensure_ready``'s transport
    ladder (``AcpToolGateUnroutable``, ``(AcpTimeoutError, AcpError, OSError)``)
    uncaught, skipping ``_cleanup_failed_live_spawn``/``_reset_state`` and
    losing the actionable sentence -- the exact class the sandbox-floor
    boundary above documents as already fixed once. Convert it to ``AcpError``
    so the refusal takes the same cleanup+requeue path, carrying its own
    message.
    """
    assert self._native_skill_projection is not None
    try:
        return self._native_skill_projection.spawn_agent(self._agent)
    except ValueError as exc:
        raise AcpError(str(exc)) from exc


def _resolve_ssh_auth_sock(env: dict[str, str]) -> None:
    """Ensure SSH_AUTH_SOCK points to a live agent socket.

    The gateway's inherited value may be stale after an ssh-agent restart.
    Re-discovers the current agent socket without spawning a login shell.

    - macOS: launchd listener path changes on reboot
    - Linux: ssh-agent sockets live under /tmp/ssh-*/agent.*; a socket is taken
      only when :func:`agent_socket_refusal` accepts it (it and its directory
      belong to this user, and nobody else can write the directory)
    - Windows: no-op — there is no ``SSH_AUTH_SOCK`` (Win32 OpenSSH agent uses a
      named pipe, which needs no repair). Bare ``os.getuid()`` below would also
      ``AttributeError`` on win32, so return early; this function runs in the
      spawn prelude for BOTH ACP backends.
    """
    if platform_compat.IS_WINDOWS:
        return

    current = env.get("SSH_AUTH_SOCK", "")
    if current and os.path.exists(current):
        return  # already valid

    if sys.platform == "darwin":
        vetted = False
        patterns = [
            "/tmp/com.apple.launchd.*/Listeners",
            "/var/run/com.apple.launchd.*/Listeners",
        ]
    else:
        vetted = True
        uid = os.getuid()
        patterns = [
            "/tmp/ssh-*/agent.*",
            f"/run/user/{uid}/ssh-agent.socket",
            f"/run/user/{uid}/keyring/ssh",
        ]

    def _usable_mtime(path: str) -> float | None:
        # A socket gone since the glob is skipped, not raised.
        try:
            st = os.stat(path)
            if not stat.S_ISSOCK(st.st_mode):
                return None
            if vetted and agent_socket_refusal(path) is not None:
                return None
        except OSError:
            return None
        return st.st_mtime

    for pattern in patterns:
        candidates = {p: m for p in glob.glob(pattern) if (m := _usable_mtime(p)) is not None}
        if candidates:
            best = max(candidates, key=candidates.__getitem__)
            env["SSH_AUTH_SOCK"] = best
            logger.debug("Resolved SSH_AUTH_SOCK → %s", best)
            return


def _resolve_spawn_env(env: dict[str, str], *, kiro_api_key: bool = False) -> dict[str, str]:
    """Repair stale credential pointers in *env* before an agent spawn.

    Bundles :func:`_resolve_ssh_auth_sock` (glob + stat over ``/tmp``) and
    :func:`resolve_krb5_ccname` (lstat/stat of ``/tmp/krb5cc_<uid>``) so the
    spawn path pays ONE thread hop for both. Both resolvers issue synchronous
    filesystem syscalls whose latency scales with the ``/tmp`` entry count, so
    they must never run on the event loop — call this via
    ``asyncio.to_thread``. Mutates *env* in place and returns it for
    convenience.

    With ``kiro_api_key=True`` (the kiro-cli backend), also re-injects the
    CLI's own model credential from the data home's ``.env`` when the Docker
    entrypoint scrubbed it out of the parent environ — the child authenticates
    from its environment, so without this an API-key container loses model
    auth. With ``kiro_api_key=False`` (a foreign backend) the credential is
    actively STRIPPED instead: it is kiro-cli's alone, and the deny scrub
    deliberately exempts it, so an inherited copy would otherwise ride into a
    foreign agent process. The file read is IO, which is why both branches
    ride this same off-loop hop.

    A kiro-cli child (``kiro_api_key=True``) also gets
    ``agent.child_env_defaults`` for keys *env* does not already carry -- a
    config read, so it rides this hop too. The ``AcpRuntime`` spawn applies the
    same helper through the kiro-family harness hook instead.
    """
    _resolve_ssh_auth_sock(env)
    resolve_krb5_ccname(env)
    # A direct-spawn client never sets an approve-for-me value, so the engine
    # switch is held off whatever the gateway inherited.
    from kiro_crew.acp import kas_approve_for_me

    kas_approve_for_me.force_off(env)
    from kiro_crew.config.loader import inject_kiro_cli_api_key, strip_kiro_cli_api_key

    if kiro_api_key:
        inject_kiro_cli_api_key(env)
        apply_child_env_defaults(env)
        apply_node_compile_cache(env)
    else:
        strip_kiro_cli_api_key(env)
    return env
