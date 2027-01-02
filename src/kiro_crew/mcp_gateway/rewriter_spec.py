"""Rewriting one agent spec's MCP servers into broker stubs.

Owner module of :mod:`kiro_crew.mcp_gateway.rewriter`, which re-exports every name
here; read and patch them there. This module owns:

* the per-spec pass (:func:`_rewrite_single_spec`) and the servers a settings file
  injects (:func:`_injectable_settings_servers`);
* the stub entry that replaces a routed server (:func:`_build_stub_entry`), with its
  Windows command-line budget, and the launch-approval check it runs first
  (:func:`_admit_launch`), and the refusing stub entry that starts nothing
  (:func:`_refusing_stub_entry`);
* :data:`UNPOOLABLE_SERVERS`, the servers left unwrapped by name.

It logs under the rewriter's logger and never imports the facade.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Collection, Mapping

from kiro_crew import mcp_server_policy, platform_compat
from kiro_crew.agent_sdk.mcp_refs import parse_tools_refs, per_tool_grants
from kiro_crew.mcp_cleanup import (
    KIROCREW_BIN_MCP_SERVERS,
    include_mcp_json,
    mcp_entry_is_muted,
    mcp_entry_is_registry_governed,
    mcp_entry_is_remote,
)
from kiro_crew.mcp_gateway.folder_use import roots_observed
from kiro_crew.mcp_gateway.hashing import STUB_FLAGS_FLAG, encode_target_args
from kiro_crew.mcp_gateway.launch_approval import (
    _MAX_SERVER_LAUNCHES,
    REFUSED_TOO_MANY,
    LaunchApprovals,
    env_fingerprint,
    launch_fingerprint,
    target_stem,
)
from kiro_crew.mcp_gateway.launch_approval_heal import prefold_digests
from kiro_crew.mcp_gateway.rewriter_env import (
    _expand_env_map,
    _must_stay_wrapped,
    _needs_private_backend,
    _normalized_env,
    _SidecarLedger,
    _withheld_env_count,
)
from kiro_crew.mcp_gateway.rewriter_launch import (
    _CMD_UNSAFE,
    _STUB_MODULE,
    _TARGET_ARGS_FLAG,
    _WRAPPER_MARKER,
    _WRAPPER_MARKER_LEGACY,
    _cmd_safe_command,
    _cmd_unsafe_warn_lock,
    _cmd_unsafe_warned_elements,
    _is_managed_launch,
    _repair_control_plane_entry,
    _resolve_target_command,
    _spec_args,
    _unwrapped_from_prewrapped,
)
from kiro_crew.mcp_gateway.rewriter_overlay import env_sidecar_dir_for_stubs, env_sidecar_name
from kiro_crew.mcp_gateway.secret_uri import routed_for_secret_reference, secret_reference_keys
from kiro_crew.mcp_provenance import WITHHELD_KEY, is_withheld_mute
from kiro_crew.mcp_utils import mcp_server_alias

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.rewriter_launch import _RewritePassNotes

logger = logging.getLogger("kiro_crew.mcp_gateway.rewriter")


# cmd.exe's ceiling is smaller than CreateProcessW's; warn without rejecting
# launchers that do not pass through cmd.exe.
_WINDOWS_CMD_LINE_LIMIT = 8191


# Reserved for MCP servers that explicitly opt out of the broker even
# when they could support it (e.g. dev/diagnostic servers that want the
# operator to see one process per session).
#
# It holds only the credential vendors below. The intended signalling path
# — a backend that does not advertise ``kirocrew.caller-identity`` in its
# initialize response being refused for pooling — is NOT implemented: gatewayd
# parses that capability only to decide whether to inject caller identity, and
# no code path declines to pool a backend for lacking it. So this set is the
# only mechanism of its kind that exists, and it is the one to reach for while
# that is true, not a fallback for servers that cannot adopt the extension.
#
# Credential vendors are listed here. Each chat's own copy runs inside that
# chat's sandbox, which hides the credential directories and the ``~/.aws``
# profile files (``sandbox_tiers``); a shared backend runs in ``gatewayd`` outside every
# sandbox (``docs/architecture/mcp.md``). Sharing one would hand every chat a
# vendor that can read what its own sandbox withholds, so it is never wrapped,
# by the single-server toggle or by a bulk action.
UNPOOLABLE_SERVERS: frozenset[str] = frozenset({"creds-agent", "local-creds-agent-mcp"})


def _report_withheld_env(notes: _RewritePassNotes | None, name: str) -> bool:
    """Whether this pass has yet to report *name*'s withheld env; marks it reported.

    Keyed by the exact name: an alias is lossy (``foo/bar`` and ``foo-bar`` share
    one), and two servers must not share one line. Without *notes* (a caller
    outside a pass) every call reports.
    """
    if notes is None:
        return True
    if name in notes.withheld_env_logged:
        return False
    notes.withheld_env_logged.add(name)
    return True


def is_unpoolable(name: str) -> bool:
    """Whether *name*, or the alias it is injected under, is never pooled.

    The one denylist test every path that hands a session a stub, or lets
    ``gatewayd`` spawn a shared backend, asks. The rewriter applies it while it
    writes an overlay; the readers apply it again so an overlay, sidecar or
    approval written before a name was listed cannot still pool it.
    """
    return name in UNPOOLABLE_SERVERS or mcp_server_alias(name) in UNPOOLABLE_SERVERS


def _build_stub_entry(
    *,
    stubs_dir: Path,
    server_name: str,
    agent_name: str,
    original: dict[str, Any],
    env_pairs: dict[str, Any],
    target_command: str,
    socket_path: Path,
    work_dir: Path,
    sandbox_mode: str,
    approval_mode: str,
    sidecars_written: _SidecarLedger | None = None,
    poolable: bool = False,
    identity_keys: Collection[str] = (),
    notes: _RewritePassNotes | None = None,
    read_buffer_limit: int = 0,
    spec_tools: Any = None,
) -> dict[str, Any]:
    """Return the rewritten ``mcpServers[name]`` entry.

    ``target_command`` is the ALREADY-RESOLVED absolute backend command, and
    ``env_pairs`` the ALREADY-NORMALIZED declared env — callers run
    :func:`_resolve_target_command` / :func:`_normalized_env` first and skip
    the stub entirely when the command is unresolvable or (for a poolable
    entry) any declared key would be withheld from the shared backend. This
    function therefore never emits a stub whose pooled spawn is a guaranteed
    ENOENT or whose declared env is silently dropped. The one exception is a
    server :func:`_must_stay_wrapped` keeps wrapped, which must fail to start.

    Preserves ``autoApprove`` on the wrapped entry, so it still states the agent's
    own list. kiro-cli has no such field: a verb governance keeps runs unprompted as
    an ``allowedTools`` entry of the agent's skill view (``acp.kas_auto_approve``).
    ``env`` is cleared on the wrapper: the stub passes
    env separately through its flags so the gateway can hash the
    post-substitution env into the PoolKey.

    ``spec_tools`` is the agent spec's ``tools``. When it grants this server one
    tool at a time (``@<server_name>/<tool>``, read by
    :func:`~kiro_crew.agent_sdk.mcp_refs.per_tool_grants`), the stub is told
    those names (``--granted-tools``) and lists only them, as kiro-cli does for
    a server the spec declares itself. Read under the name kiro-cli sees, the
    stub's own. Crew's own servers keep their whole list: they read per-tool
    refs themselves, under the managed tool policy. A mirrored host and pi,
    which mount such a server whole, and KAS, which narrows each agent of a chat
    sharing the stub itself, are handed the stub without the flag
    (:func:`~kiro_crew.mcp_gateway.session_servers.whole_server_stubs`).
    """
    target_args: list[str] = _spec_args(original)
    auto_approve: list[str] = list(original.get("autoApprove", []) or [])

    # fmt: off
    stub_args: list[str] = [
        "--server", server_name,
        "--agent", agent_name,
        "--target-command", target_command,
        # Keep both argument boundaries and shell metacharacters inside the payload.
        f"{_TARGET_ARGS_FLAG}={encode_target_args(target_args)}",
        "--sandbox-mode", sandbox_mode,
        "--work-dir", str(work_dir),
        "--approval-mode", approval_mode,
        "--socket", str(socket_path),
        # The per-stream read ceiling. A stub that reads it off argv never
        # imports the config package, which is roughly 140 modules in a process
        # that exists once per session per MCP server. Carried like the other
        # config-derived values above (socket, approval mode, sandbox mode).
        #
        # Resolved ONCE per rewrite by the caller and passed in, not read here:
        # this value is baked into the overlay, so it is an input to
        # ``_rewrite_inputs_fingerprint`` as well, and the two must be the same
        # number. Reading config per entry would also let one pass write two
        # ceilings if the file changed under it, and the daemon sizes its own
        # reader from a single answer.
        "--read-limit", str(read_buffer_limit),
    ]
    # fmt: on
    if poolable:
        stub_args.append("--poolable")
    # Names only, never values — so this is safe on argv, which is
    # world-readable via /proc/<pid>/cmdline (the reason the env itself goes to a
    # 0600 sidecar instead). Only the names the ENTRY actually declares are
    # passed: the flag exists solely so the stub reproduces gatewayd's hash for
    # THIS server, and a fleet-wide list on every stub's argv would be noise that
    # also leaks which variables other servers care about. Sorted for a stable
    # argv, which keeps the overlay byte-identical across passes and so keeps the
    # rewrite fingerprint's skip path effective.
    entry_identity_keys = sorted(k for k in frozenset(identity_keys) if k in env_pairs)
    if entry_identity_keys:
        # A names-only list still needs encoding: its delimiter can be a pipe.
        stub_args.extend(["--pool-identity-env-b64", encode_target_args(entry_identity_keys)])
    if env_pairs:
        # JSON-encode env so values containing ',' or '=' round-trip
        # intact. A prior CSV serialisation ``K=V,K2=V2`` silently
        # truncated any value with a ',' in it — e.g. JAVA_OPTS='-Xmx1g,-Xms512m'
        # — which is a real risk since ``~/.kiro/agents/*.json`` is
        # user-editable. Stub's parser mirrors this (see ``_parse_env_json``).
        # Write env to a 0600 sidecar rather than onto argv: env blocks in
        # ~/.kiro/agents/*.json routinely hold tokens/API keys, and argv is
        # world-readable via /proc/<pid>/cmdline. The stub reads --env-file to
        # fold the declared env into the PoolKey hash, so two agents that differ
        # solely by a server's env get separate backends; when
        # ``mcp_gateway.forward_declared_env`` is enabled gatewayd ALSO reads
        # this sidecar at spawn and applies its non-secret keys to the backend.
        env_dir = env_sidecar_dir_for_stubs(stubs_dir)
        # make_owner_only_dir, not mkdir + chmod(0o700): the mode argument is
        # inert on Windows, where the DACL is the only carrier of access, so a
        # bare chmod left the directory holding credential sidecars readable by
        # every local principal. Also tightens a directory created before this
        # guarantee existed.
        platform_compat.make_owner_only_dir(env_dir)
        # env_sidecar_name() and not a sanitize-each-component-then-join rule:
        # joining sanitized components with a single '.' does fix the
        # ('agent-a', 'server-b.c') vs ('agent-a.b', 'server-c') ambiguity, but
        # sanitization is itself lossy, so an agent declaring both 'foo.bar' and
        # 'foo_bar' still collides. The shared helper appends a digest of the RAW
        # components, which is injective, and gatewayd's reader recomputes that
        # same helper — so writer and reader can never disagree on the name.
        #
        # ONE FILE PER (agent, server) DECLARATION, which is what makes the
        # file safe to hand to a connection-private backend: this file holds the
        # declaration's full env, rotating secrets included, and two agents
        # declaring one server with different secrets must never land on one
        # name. Naming it after a hash that EXCLUDES those secrets would do
        # exactly that, because ``effective_env_hash`` drops every
        # ``AWS_SECRET``/``AWS_SESSION``/``OAUTH`` key: both agents would write
        # one file, the second write would win, and the first agent's private
        # backend would be spawned with the second agent's credentials.
        env_file = env_dir / env_sidecar_name(agent_name, server_name)
        # One publish path: always staged, and whoever owns the ledger commits.
        # A caller that passed none is not deferring, so a local ledger is
        # committed before this returns.
        ledger = sidecars_written if sidecars_written is not None else _SidecarLedger()
        ledger.add(env_file.name)
        sidecar_ready = False
        try:
            # Protection BEFORE content, not after. The previous order wrote the
            # credentials with atomic_write(mode=0o600) -- inert on Windows --
            # and only then applied the DACL, so an icacls failure left a
            # readable file full of API keys on disk while the except clause
            # merely warned and the stub was still pointed at it. Applying the
            # descriptor to the temp file first means the secret never exists in
            # a readable file at all, and a failure happens before any secret
            # byte is written. os.replace preserves an explicit
            # (non-inherited) descriptor across the rename, which the ledger
            # performs once the referencing overlay is published.
            fd, tmp = tempfile.mkstemp(
                prefix=f".{env_file.stem}-", suffix=".json", dir=str(env_dir)
            )
            fd_owned = True
            try:
                platform_compat.fchmod_safe(fd, 0o600)
                if not platform_compat.IS_POSIX:
                    platform_compat.restrict_to_owner(tmp)
                with os.fdopen(fd, "w") as fh:
                    # fdopen took ownership of the descriptor; its context
                    # manager closes it. Tracked so the finally below does not
                    # double-close (and does close it when an earlier step
                    # raised).
                    fd_owned = False
                    # Resolve placeholders here (see _expand_env_map): the backend
                    # is spawned from this sidecar, not by kiro-cli.
                    fh.write(
                        json.dumps(
                            _expand_env_map(
                                env_pairs,
                                notes=notes,
                                server=server_name,
                                logged=None if notes is None else notes.placeholder_misses_logged,
                            ),
                            sort_keys=True,
                        )
                    )
                # Staged, not published: the rewrite pass commits after this
                # agent's overlay write succeeds. The temp is already written and
                # already owner-only -- protection precedes content either way.
                ledger.stage(tmp, env_file)
                sidecar_ready = True
            finally:
                if fd_owned:
                    with contextlib.suppress(OSError):
                        os.close(fd)
                if not sidecar_ready:
                    # Neither staged nor published: this temp is ours to remove.
                    with contextlib.suppress(OSError):
                        os.unlink(tmp)
        except OSError:
            logger.warning("rewriter: failed to write env sidecar %s", env_file)
        if sidecar_ready and sidecars_written is None:
            # Local ledger: nobody else will publish it.
            sidecar_ready = ledger.commit()
        if sidecar_ready:
            stub_args.extend(["--env-file", str(env_file)])
        else:
            # Transient fault: the overlay written this pass omits --env-file,
            # and an old sidecar may still exist at this name — so an
            # existence check cannot detect the degradation. Mark the pass
            # uncacheable so the next boot retries the write.
            if notes is not None:
                notes.sidecar_write_failed = True
            # No protected sidecar, so nothing to point the stub at. In the
            # pooled path this only changes the PoolKey hash (the declared env
            # is never applied to a shared backend anyway -- see the warning
            # above), so the server simply gets its own partition. Passing a
            # path we failed to protect, or one that does not exist, would be
            # worse.
            logger.warning(
                "rewriter: pooling %r for agent %r without an env sidecar",
                server_name,
                agent_name,
            )
    else:
        # Nothing is written: this only tells the stub where the env goes if the
        # server gets one while the chat is open (``stub_register.current_launch``).
        later = env_sidecar_dir_for_stubs(stubs_dir) / env_sidecar_name(agent_name, server_name)
        stub_args.extend(["--later-env-file", str(later)])
    if auto_approve:
        # JSON (not CSV): a tool identifier containing a ',' would split into
        # two names under CSV, changing the permission surface hashed into
        # autoapprove_set_hash. Same bug class already fixed for env. The stub's
        # _parse_auto_approve reads JSON (with a CSV back-compat fallback).
        stub_args.extend(["--auto-approve", json.dumps(sorted(auto_approve))])
    granted_tools = (
        None
        if server_name in KIROCREW_BIN_MCP_SERVERS
        else per_tool_grants(spec_tools, server_name)
    )
    if granted_tools is not None:
        # Stub-local, like the read ceiling: never sent to the daemon, so the
        # shared backend and its PoolKey are the same for every grant.
        stub_args.extend(["--granted-tools", json.dumps(sorted(granted_tools))])

    # Preserve operator-set passthrough fields (timeout, type,
    # initializationOptions, disabledTools, vendor keys, ...) that kiro-cli
    # honours; a fixed-shape return silently dropped them, so e.g. a declared
    # `timeout` was lost and a slow pooled backend timed out where the
    # un-pooled config did not. Override only the pooling-relevant keys below.
    wrapped: dict[str, Any] = {
        k: v
        for k, v in original.items()
        if k
        not in (
            "command",
            "args",
            "env",
            "poolable",
            "autoApprove",
            _WRAPPER_MARKER,
            _WRAPPER_MARKER_LEGACY,
        )
    }
    # ``-P`` (``PYTHONSAFEPATH``) keeps the launch cwd off ``sys.path``:
    # kiro-cli starts the stub in the agent's SESSION cwd, a project checkout
    # Kiro Crew does not control, and a stdlib-named file there (``json.py``,
    # ``socket.py``) would otherwise be imported in place of the standard
    # library. The rewrite fingerprint's ``python_isolation_flags`` records the
    # same option prefix, so an overlay written without it is regenerated on
    # upgrade instead of served from cache.
    stub_argv = platform_compat.isolated_python_argv(
        "-P",
        "-m",
        _STUB_MODULE,
        f"{STUB_FLAGS_FLAG}={encode_target_args(stub_args)}",
    )
    wrapped.update(
        {
            _WRAPPER_MARKER: True,
            # _cmd_safe_command: the interpreter path is the ONE launch-line
            # element outside the stub-flags envelope, and under a
            # ``Program Files`` install it carries the space that makes cmd.exe
            # quote-stripping reachable (see the helper's docstring).
            "command": _cmd_safe_command(stub_argv[0]),
            # The helper's optional ``-s`` and ``-P`` precede
            # ``-m kiro_crew.mcp_gateway.stub``;
            # the stub's own flags follow as ONE encoded envelope.
            # Every value above is raw operator or
            # filesystem text -- the executable path, the work dir, the socket, the
            # sidecar path, the server and agent names, the autoApprove
            # identifiers -- and a CLI that launches this entry through cmd.exe
            # expands ``%NAME%`` inside any plain token, quoted or not, with no
            # escape available on that command line. Only ``--target-args-b64``
            # was encoded before, so ``python%X%.exe`` reached the stub as
            # ``pythonexpanded.exe`` and a tool name ``read%X%`` as ``readexpanded``
            # -- a different executable and a different approval set than the
            # operator wrote, and a different hash than the daemon registered. The
            # base64url alphabet has no ``%`` and no other cmd.exe metacharacter, so
            # the tokens inside arrive byte-for-byte; ``stub._parse_args`` and
            # ``_collect_target_env`` both splice them back through
            # ``expand_stub_flags`` before reading, and an older plain-flag overlay
            # still parses through the same path.
            # channel_id is NOT here: the overlay is written once at startup and is
            # session-agnostic, so it is appended per session by
            # ``session_servers.pooled_session_servers`` at ACP injection time,
            # where the value is in scope.
            "args": stub_argv[1:],
            # autoApprove stays on the wrapper as the agent wrote it, so each
            # agent's own list survives pooling. kiro-cli has no such field (a
            # kept verb is an allowedTools entry of the skill view), and the
            # backend never reads it.
            "autoApprove": auto_approve,
            # env cleared — the backend receives env via the gateway's spawn,
            # not via kiro-cli's subprocess environment.
            "env": {},
        }
    )
    if platform_compat.IS_WINDOWS:
        # Diagnosable, not silent: 8.3 short-name generation can be disabled
        # per volume, in which case _cmd_safe_command had nothing safe to
        # return and the hazard is still on the line. Name the element and the
        # remedy so an operator reading the log can connect it to the
        # "connection closed: initialize response" the session will show.
        # Once per distinct element per process (the latch in rewriter_launch): the
        # hazardous element is the process-constant interpreter path, and a
        # repeat per wrapped server would bury the diagnosis.
        for element in (wrapped["command"], *wrapped["args"]):
            residual = _CMD_UNSAFE.intersection(element)
            if not residual:
                continue
            with _cmd_unsafe_warn_lock:
                first = element not in _cmd_unsafe_warned_elements
                _cmd_unsafe_warned_elements.add(element)
            log = logger.warning if first else logger.debug
            log(
                "rewriter: server %r launch argv element %r carries cmd.exe "
                "metacharacter(s) %s after normalisation; a CLI that spawns "
                "MCP servers through cmd.exe may fail to launch this stub. "
                "No usable 8.3 short form was available -- enable 8.3 name "
                "generation on the volume, or install to a path free of "
                "spaces and cmd.exe metacharacters.",
                server_name,
                element,
                "".join(sorted(residual)),
            )
        command_line = subprocess.list2cmdline([wrapped["command"], *wrapped["args"]])
        command_units = len(command_line.encode("utf-16-le")) // 2
        if command_units >= _WINDOWS_CMD_LINE_LIMIT:
            logger.warning(
                "rewriter: server %r generated command is %d UTF-16 units; "
                "cmd.exe limit is %d. Shorten server arguments if initialization fails.",
                server_name,
                command_units,
                _WINDOWS_CMD_LINE_LIMIT,
            )
    return wrapped


def _refusing_stub_entry(*, server_name: str, agent_name: str, work_dir: Path) -> dict[str, Any]:
    """The overlay entry for a settings server this agent neither reaches nor starts.

    Marked like every stub, so it is sent at ``session/new`` and outranks the
    same-named entry the host's own ``mcp.json`` merge would start. Its stub runs
    with ``--refuse`` (``stub_link._serve_refusal``): it starts nothing, never
    reaches the gateway, and answers as a server with no tools. It names no
    target (an empty ``--target-command``), so nothing reads one back out of it
    (``rewriter_launch._wrapped_target``): the gateway is handed no target for
    it, and no launch of it waits on an approval. It carries no env, so no
    sidecar is written for it.
    """
    # fmt: off
    stub_args: list[str] = [
        "--server", server_name,
        "--agent", agent_name,
        "--target-command", "",
        "--work-dir", str(work_dir),
        "--refuse",
    ]
    # fmt: on
    stub_argv = platform_compat.isolated_python_argv(
        "-P",
        "-m",
        _STUB_MODULE,
        f"{STUB_FLAGS_FLAG}={encode_target_args(stub_args)}",
    )
    return {
        _WRAPPER_MARKER: True,
        "command": _cmd_safe_command(stub_argv[0]),
        "args": stub_argv[1:],
        "env": {},
    }


def _hashable_args(args_val: Any) -> tuple[str, ...]:
    """Coerce an agent-JSON ``args`` list into a hashable tuple of strings for
    the target-dedup key. A malformed ``args: [{...}]`` (list of objects) would
    otherwise leave unhashable dicts in ``tuple(args)`` and raise TypeError out
    of ``_rewrite_single_spec``, aborting the whole rewrite pass for every other
    agent. Stringifying non-string elements keeps one bad spec from breaking
    the rest."""
    if not isinstance(args_val, list):
        return ()
    return tuple(
        a if isinstance(a, str) else json.dumps(a, sort_keys=True, default=str) for a in args_val
    )


def _named_in_tools(servers: Mapping[str, Any], tools: Any) -> dict[str, Any]:
    """The entries of *servers* an agent's ``tools`` names, by raw key or alias.

    ``*``, as the whole value or as an entry, names every server. ``@server`` and
    ``@server/tool`` name ``server``, read through
    :func:`~kiro_crew.agent_sdk.mcp_refs.parse_tools_refs` like the mirrors'
    ``ToolsAllowlist``. A missing or malformed ``tools`` names none.
    """
    grant_all, refs = parse_tools_refs(tools)
    if grant_all or tools == "*":
        return dict(servers)
    named = frozenset(refs)
    return {
        name: entry
        for name, entry in servers.items()
        if name in named or mcp_server_alias(name) in named
    }


def _note_declared(approvals: LaunchApprovals | None, servers: Any) -> None:
    """Census a raw server map before filtering; unknown shapes retire no trust."""
    if approvals is None:
        return
    if not isinstance(servers, dict):
        approvals.declared_incomplete = True
        return
    for name, entry in servers.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            approvals.declared_incomplete = True
            continue
        approvals.note_declared(name)


def _kept_per_chat(name: str, roots_excluded: frozenset[str], decided: frozenset[str]) -> bool:
    """A name the folder rule decided keeps its own answer; any other spelling reads its alias's."""
    return name in roots_excluded if name in decided else roots_observed(name, roots_excluded)


def _absolute_command_fault(command: str) -> str:
    """Why an absolute *command* did not resolve; ``""`` for a bare one.

    :func:`_resolve_target_command` takes an absolute command only when it is an
    executable file and searches no directory for it, so the bare command's
    warning text (the search path, the advice to use an absolute path) is wrong for it.
    """
    if not os.path.isabs(command):
        return ""
    try:
        os.stat(command)
    except FileNotFoundError:
        return "does not exist"
    except (OSError, ValueError) as exc:
        return f"cannot be checked ({getattr(exc, 'strerror', None) or exc})"
    return "is not an executable file"


def _rewrite_single_spec(
    spec: dict[str, Any],
    *,
    stubs_dir: Path,
    socket_path: Path,
    work_dir: Path,
    sandbox_mode: str,
    approval_mode: str,
    stub_servers: frozenset[str],
    roots_excluded: frozenset[str] = frozenset(),
    pooling_enabled: bool = True,
    forward_env: bool = False,
    identity_keys: Collection[str] = (),
    read_buffer_limit: int = 0,
    inject_servers: dict[str, Any] | None = None,
    target_env: dict[str, str] | None = None,
    sidecars_written: _SidecarLedger | None = None,
    notes: _RewritePassNotes | None = None,
    approvals: LaunchApprovals | None = None,
    scope_muted: frozenset[str] = frozenset(),
    spec_path: Path | None = None,
) -> tuple[dict[str, Any], int]:
    """Return ``(new_spec, wrapped_count)``. Idempotent.

    ``spec_path`` is the file *spec* was read from; the warning for an absolute
    command that does not resolve names it.

    ``scope_muted`` holds the canonical aliases a config scope mutes
    (:func:`kiro_crew.mcp_cleanup.mcp_scope_muted_aliases`); such a server is
    never wrapped, like one whose own entry is muted.

    ``approvals`` enforces content approval (see
    :mod:`kiro_crew.mcp_gateway.launch_approval`): a stubbed entry is wrapped
    only when its resolved launch is approved for its name, and an entry that
    arrives already wrapped is re-derived rather than trusted.

    ``inject_servers`` is a mapping of ``{name: raw_entry}`` of poolable
    servers sourced from the global ``settings/mcp.json`` that must be made
    available to *this* agent. Each is wrapped with **this agent's** name (so
    the stub carries the correct ``--agent`` identity) and added to the
    overlay unless the agent already declares a server of that name (the
    agent's own declaration always wins). This is how empty-``mcpServers``
    agents get pooled coverage WITHOUT relying on kiro-cli merging the global
    settings — which is what produced the duplicate, empty-``--agent`` stub.

    An agent whose spec sets ``includeMcpJson: false``, or its deprecated alias
    ``useLegacyMcpJson: false``, gets none of them: kiro-cli does not merge the
    global file into that agent, so there is no raw entry for a stub to take
    precedence over, and every wrapped overlay entry is sent at
    ``session/new``. Injecting there would mount servers the agent excluded, and
    a tool name one of them shares with the agent's own server leaves one of the
    two with no tools. Only a stated ``false`` opts out, because kiro-cli reads
    an absent flag as true. The flag is read by
    :func:`kiro_crew.mcp_cleanup.include_mcp_json`, the reader the KAS projection
    uses too, so the two hand the agent the same servers.

    Any other agent gets a stub only for the ones its ``tools`` names
    (:func:`_named_in_tools`). The session mounts a wrapped entry it is sent at
    ``session/new`` without asking ``tools``, so a stub for a server the author
    left out of ``tools`` would be offered and callable anyway. Leaving one out
    costs nothing ``tools`` could reach: for an agent with ``includeMcpJson: true``
    the host's own ``mcp.json`` merge still starts the server, unpooled. The
    exception is a server whose env holds a ``secret://`` reference
    (:func:`_must_stay_wrapped`), which that merge would start with the literal
    reference: it gets a stub that starts nothing and offers no tools
    (:func:`_refusing_stub_entry`), which outranks the merge.

    A server the agent declares itself is wrapped only when its ``tools`` names
    it, for the same reason. One ``tools`` leaves out whose env holds a
    ``secret://`` reference gets the refusing stub, since its own entry would
    start it with the literal reference. A withheld secret-reference server this
    pass routes is the exception; the stub-decoupling design note says why.
    """
    agent_name = spec.get("name") or ""
    _note_declared(approvals, spec.get("mcpServers", {}))
    _note_declared(approvals, inject_servers if inject_servers is not None else {})
    servers = spec.get("mcpServers") or {}
    if not isinstance(servers, dict):
        servers = {}
    inject = inject_servers or {}
    # The settings servers ``tools`` leaves out that still need an entry here, so
    # the host's own merge cannot start them (see the docstring).
    refused: dict[str, Any] = {}
    if include_mcp_json(spec) is False:
        inject = {}
    elif inject:
        named = _named_in_tools(inject, spec.get("tools"))
        refused = {
            name: entry
            for name, entry in inject.items()
            if name not in named
            and isinstance(entry, dict)
            and _must_stay_wrapped(_normalized_env(entry))
        }
        inject = named
    if not servers and not inject and not refused:
        return spec, 0

    new_servers: dict[str, Any] = {}
    # Launch signatures (command + args) of every server already wired into this
    # overlay. Consulted to skip injecting a poolable settings server whose resolved
    # target is identical to one already present under a different name — which
    # would otherwise spawn a duplicate backend (e.g. a slash-named server and
    # its slash-free alias both pointing at the same proxy command).
    seen_targets: set[tuple[str, tuple[str, ...]]] = set()
    granted = _named_in_tools(servers, spec.get("tools"))
    policy_refused = mcp_server_policy.refusals(servers)
    wrapped = 0
    for name, entry in servers.items():
        if not isinstance(entry, dict):
            new_servers[name] = entry
            continue
        declared_cmd = entry.get("command")
        if declared_cmd:
            seen_targets.add((declared_cmd, _hashable_args(entry.get("args"))))
        if name in UNPOOLABLE_SERVERS:
            # Leave unchanged — these bind to KIROCREW_SESSION_KEY.
            new_servers[name] = entry
            continue
        if approvals is not None and (
            entry.get(_WRAPPER_MARKER) is True or entry.get(_WRAPPER_MARKER_LEGACY) is True
        ):
            # The marker is spec text, so it cannot vouch for the target it
            # names. Re-derive the plain entry and let the checks below decide.
            entry = _unwrapped_from_prewrapped(entry)
        if entry.get(_WRAPPER_MARKER) is True or entry.get(_WRAPPER_MARKER_LEGACY) is True:
            # Already wrapped (idempotency). Upgrade to new marker on re-emit.
            upgraded = dict(entry)
            upgraded.pop(_WRAPPER_MARKER_LEGACY, None)
            upgraded[_WRAPPER_MARKER] = True
            new_servers[name] = upgraded
            wrapped += 1
            continue
        if "command" not in entry or mcp_entry_is_remote(entry):
            # HTTP/SSE MCP entries — already shareable by nature, skip. A remote
            # entry may still carry a placeholder ``command`` the schema requires;
            # wrapping it would resolve a launch for a process that does not exist.
            new_servers[name] = entry
            continue
        withheld_now_routed = (
            is_withheld_mute(entry)
            and mcp_entry_is_muted(entry)
            and routed_for_secret_reference(name, stub_servers)
        )
        if mcp_entry_is_registry_governed(entry):
            # A registry-governed entry defers its launch to the administrator's
            # catalog, so there is nothing here to pool. Wrapping it produced a
            # stub the catalog overrides anyway (in registry mode it resolves the
            # entry by map key and supplies its own command) or that the client
            # drops outright (outside registry mode the marked entry is the one
            # dropped) -- while making the name a "stubbed name" the session
            # projections subtract, so the server reached a session as a live
            # local process with the marker governing nothing. Pass it through so
            # the client's own filter decides, like the mute below.
            new_servers[name] = {k: v for k, v in entry.items() if k != "poolable"}
            continue
        if withheld_now_routed:
            # The rebuild muted this entry only because it was not routed, and
            # this pass routes it (the launch probe asks before the routing is
            # saved). A wrapped server is started by the gateway, which resolves
            # the reference, so the mute is lifted here rather than read as the
            # user's: otherwise the launch the routing switch must approve is
            # never captured.
            entry = {k: v for k, v in entry.items() if k not in (WITHHELD_KEY, "disabled")}
        if mcp_entry_is_muted(entry):
            # Honour the user's mute: a server disabled in the agent spec must
            # never be wrapped into a live pooling stub. Read fail-closed, so a
            # non-boolean ``disabled`` mutes too -- reading only a literal ``True``
            # wrapped such an entry, and a wrapped name is subtracted from the
            # session projections as a broker stub before their own mute check
            # runs, which mounted the server the spec had silenced.
            # _build_stub_entry returns a fixed shape and would DROP ``disabled``,
            # silently re-enabling the muted server in the overlay. Pass the
            # entry through unchanged (minus the internal ``poolable`` hint) so
            # kiro-cli still sees it disabled. Mirrors the settings-inject guard
            # in _injectable_settings_servers.
            new_servers[name] = {k: v for k, v in entry.items() if k != "poolable"}
            continue
        if name in policy_refused or mcp_server_alias(name) in scope_muted:
            # Or the organization's policy refuses the server this spec declares.
            # The user's mute lives in a config scope, not in this spec: MCP
            # Management never writes into an agent file it does not own. A
            # wrapped name is subtracted from the KAS projection before that
            # projection's own scope check runs, so wrapping here started
            # the server the user switched off. Passed through unchanged, so the
            # projection reads the scope and withholds it.
            new_servers[name] = {k: v for k, v in entry.items() if k != "poolable"}
            continue
        # The stub is opt-in per server, and ``mcp_gateway.stub_servers`` is the
        # ONLY thing that opts one in. An unstubbed server passes through
        # untouched, so the session launches it directly — the same process
        # topology as running with no broker at all, and no stub process to pay
        # for. Strip only the internal ``poolable`` hint, which is ours and not
        # kiro-cli's.
        #
        # A spec-level ``poolable: true`` deliberately does NOT opt a server
        # in. It cannot: the broker and the session's overlay are both
        # gated on the config list, and teaching those gates to read agent specs
        # would put filesystem IO behind every ``KiroCrewConfig.load()`` (244
        # call sites, uncached). Honouring it only in this function would produce
        # a stub nothing points at, and a dashboard row that reads "stub" for a
        # server that has none. One source of truth instead.
        # The name-wide decision already includes every declaration's vault facts.
        if _kept_per_chat(name, roots_excluded, stub_servers):
            new_servers[name] = {k: v for k, v in entry.items() if k != "poolable"}
            continue
        if name not in stub_servers and not (
            secret_reference_keys(entry.get("env"))
            and routed_for_secret_reference(name, stub_servers)
        ):
            # A spec key is the slash-free alias, while the routing list may hold
            # the raw name. A server carrying a vault reference is routed under
            # either form, by the same helper the agent-spec rebuild asks before
            # it lets the server through; every other server keeps the
            # exact-name rule.
            new_servers[name] = {k: v for k, v in entry.items() if k != "poolable"}
            continue
        if name not in granted and not withheld_now_routed:
            # Not in ``tools``: a stub would mount it anyway (see the docstring).
            # Its own entry would start a ``secret://`` server with the literal
            # reference, so that one gets a stub that starts nothing.
            if secret_reference_keys(entry.get("env")):
                new_servers[name] = _refusing_stub_entry(
                    server_name=name, agent_name=agent_name, work_dir=work_dir
                )
                wrapped += 1
            else:
                new_servers[name] = {k: v for k, v in entry.items() if k != "poolable"}
            continue
        # A reserved kirocrew-* name launches the managed invocation, whatever
        # the spec spelled -- before resolution, so the target the stub hashes,
        # the target env the daemon spawns and the gate's expectation are one
        # value. See ``_repair_control_plane_entry``.
        entry = _repair_control_plane_entry(name, entry, agent_name)
        entry_env = _normalized_env(entry, context=f"server {name!r} for agent {agent_name!r}")
        resolved_cmd = _resolve_target_command(str(entry.get("command", "")), entry_env, notes)
        # See :func:`_must_stay_wrapped`: such a server is wrapped even when the
        # checks below would leave it unwrapped, so it fails closed instead.
        stay_wrapped = _must_stay_wrapped(entry_env)
        # Set only when a check below would have left the server unwrapped and
        # it is wrapped anyway; such a stub is not pooled.
        forced_wrap = False
        if not resolved_cmd and stay_wrapped:
            forced_wrap = True
            fault = _absolute_command_fault(str(entry.get("command", "")))
            if fault:
                logger.warning(
                    "rewriter: MCP command %r for opted-in server %r (agent %r, spec "
                    "file %r) %s, and its env holds a secret:// reference; wrapping it "
                    "anyway so it fails to start rather than start with the reference "
                    "unresolved.",
                    entry.get("command", ""),
                    name,
                    agent_name,
                    str(spec_path) if spec_path else "unknown",
                    fault,
                )
            else:
                logger.warning(
                    "rewriter: cannot resolve MCP command %r for opted-in server "
                    "%r (agent %r) on the gateway search path, and its env holds a "
                    "secret:// reference; wrapping it anyway so it fails to start "
                    "rather than start with the reference unresolved.",
                    entry.get("command", ""),
                    name,
                    agent_name,
                )
            resolved_cmd = str(entry.get("command", ""))
        if not resolved_cmd:
            # An unresolvable bare command means gatewayd's spawn is a
            # guaranteed ENOENT (it runs under the systemd --user PATH), and
            # emitting a stub anyway degrades EVERY session through a
            # spawn-fail → fallback-exec cycle. Leave the
            # entry unwrapped instead: kiro-cli's own spawn environment may
            # still resolve the name, and if it cannot, the failure surfaces
            # in the session where the operator can see it.
            fault = _absolute_command_fault(str(entry.get("command", "")))
            if fault:
                logger.warning(
                    "rewriter: MCP command %r for opted-in server %r (agent %r, spec "
                    "file %r) %s; leaving it unwrapped so the session launches it directly.",
                    entry.get("command", ""),
                    name,
                    agent_name,
                    str(spec_path) if spec_path else "unknown",
                    fault,
                )
            else:
                logger.warning(
                    "rewriter: cannot resolve MCP command %r for opted-in server "
                    "%r (agent %r) on the gateway search path; leaving it "
                    "unwrapped so the session launches it directly. Use an "
                    "absolute path in the spec to pool it.",
                    entry.get("command", ""),
                    name,
                    agent_name,
                )
            new_servers[name] = {k: v for k, v in entry.items() if k != "poolable"}
            continue
        withheld = (
            _withheld_env_count(entry_env, forward_env, identity_keys) if pooling_enabled else 0
        )
        # A server whose env names a vault secret is the one case where leaving it
        # unwrapped cannot work; see :func:`_needs_private_backend`.
        private = _needs_private_backend(withheld, entry_env)
        if withheld and not private:
            # A pooled backend is spawned WITHOUT
            # part (or, with forwarding off, all) of the env this spec
            # declares. A server that needs a withheld key dies at prime on
            # every session — breaker trips, stub falls back, and the crash
            # loop re-discovers the same policy fact forever. Pre-classify
            # instead: leave the entry unwrapped (the session applies the
            # declared env itself), and say exactly which knob — or which key
            # class — blocks pooling.
            # Log NO value derived from applying the secret predicate to the
            # env block (CodeQL taints such expressions as clear-text logging
            # of sensitive information) — only the total declared count.
            if _report_withheld_env(notes, name):
                logger.warning(
                    "rewriter: opted-in server %r (agent %r) declares env "
                    "(%d keys) of which some would be withheld from a shared "
                    "backend (%s); leaving it unwrapped so the session launches "
                    "it with its declared env. Logged once per rewrite pass "
                    "for this server.",
                    name,
                    agent_name,
                    len(entry_env),
                    (
                        "mcp_gateway.forward_declared_env is off — enable it to pool"
                        if not forward_env
                        else "rotating-secret/credential keys are never forwarded — "
                        "the backend must read them from disk to pool"
                    ),
                )
            new_servers[name] = {k: v for k, v in entry.items() if k != "poolable"}
            continue
        if not _admit_launch(
            approvals,
            name=name,
            agent_name=agent_name,
            entry=entry,
            resolved_cmd=resolved_cmd,
            entry_env=entry_env,
            notes=notes,
        ):
            if not stay_wrapped:
                new_servers[name] = {k: v for k, v in entry.items() if k != "poolable"}
                continue
            # A refused launch that stays wrapped is still never exec'd by the
            # gateway: ``filter_target_env`` drops its target, so it is refused.
            forced_wrap = True
        private = private or forced_wrap
        new_servers[name] = _build_stub_entry(
            stubs_dir=stubs_dir,
            server_name=name,
            agent_name=agent_name,
            original=entry,
            env_pairs=entry_env,
            target_command=resolved_cmd,
            socket_path=socket_path,
            work_dir=work_dir,
            sandbox_mode=sandbox_mode,
            approval_mode=approval_mode,
            sidecars_written=sidecars_written,
            # Sharing is global over the stub set: being stubbed is the only
            # per-server decision -- except a server that could not be shared
            # with its env intact and names a vault secret (``private`` above).
            poolable=pooling_enabled and not private,
            identity_keys=identity_keys,
            read_buffer_limit=read_buffer_limit,
            notes=notes,
            spec_tools=spec.get("tools"),
        )
        wrapped += 1

    # Inject poolable servers sourced from the global settings, wrapped with
    # THIS agent's identity. The agent's own declaration wins on name clash —
    # so a server already wrapped above is never duplicated here.
    #
    # Match the per-agent copy under EITHER its raw key or the slash-free alias
    # kiro requires: _sync_mcp_to_agent stores synced servers under
    # mcp_server_alias(name) (e.g. "npm:@playwright/mcp" -> "playwright-mcp")
    # while settings keeps the raw key. Normalising both sides prevents
    # injecting a redundant second wrapped entry for slash-named servers, and
    # injecting under the alias keeps the entry @-referenceable in tools/
    # allowedTools, mirroring how _sync_mcp_to_agent writes it.
    for name, entry in inject.items():
        alias = mcp_server_alias(name)
        if name in UNPOOLABLE_SERVERS or alias in UNPOOLABLE_SERVERS:
            # UNPOOLABLE is checked by raw name in the per-agent loop and in
            # _injectable_settings_servers, but injection keys the wrapped
            # entry under `alias`. A slash-named server denylisted under one
            # form (raw vs alias) while the config supplies the other would
            # otherwise slip through here — check both forms.
            continue
        if name in new_servers or alias in new_servers:
            continue
        if not isinstance(entry, dict) or "command" not in entry or mcp_entry_is_remote(entry):
            continue
        # The stub is opt-in here too, from the same single source. A settings
        # level server nobody listed is left for the session to launch itself, so
        # this path cannot reintroduce the stub-per-server default through the
        # back door — and a spec-level ``poolable: true`` cannot either.
        if not (name in stub_servers or alias in stub_servers):
            continue
        inject_sig = (entry["command"], _hashable_args(entry.get("args")))
        if inject_sig in seen_targets:
            # Same resolved target already wired under another name — pooling it
            # again would launch a duplicate backend. Skip.
            continue
        # Guard against target-command divergence. gatewayd resolves a backend
        # command from KIROCREW_MCP_TARGET_<SERVER>, keyed only by server name with
        # first-wins (alphabetical filename) resolution. If an earlier agent
        # already populated the target env for this server with a DIFFERENT
        # absolute command, injecting here would create a stub whose PoolKey
        # hashes this command but which gatewayd would spawn under the other —
        # a hash that lies about the running binary. Skip + warn instead.
        # (Only compared for absolute-path commands to avoid false positives
        # from bare-name vs resolved-path mismatches.)
        if target_env is not None:
            env_key = "KIROCREW_MCP_TARGET_" + alias.replace("-", "_").upper()
            existing = target_env.get(env_key)
            if existing:
                existing_cmd = shlex.split(existing)[0] if existing else ""
                inject_cmd = str(entry.get("command", ""))
                if (
                    existing_cmd.startswith("/")
                    and inject_cmd.startswith("/")
                    and existing_cmd != inject_cmd
                ):
                    logger.warning(
                        "rewriter: skipping injection of %r into agent %r — "
                        "target command %r diverges from already-resolved %r "
                        "(same server name, different binary)",
                        alias,
                        agent_name,
                        inject_cmd,
                        existing_cmd,
                    )
                    continue
        entry_env = _normalized_env(
            entry, context=f"settings server {alias!r} for agent {agent_name!r}"
        )
        resolved_cmd = _resolve_target_command(str(entry.get("command", "")), entry_env, notes)
        inject_stay_wrapped = _must_stay_wrapped(entry_env)
        inject_forced = False
        if not resolved_cmd and inject_stay_wrapped:
            # Wrapped anyway, for the reason in :func:`_must_stay_wrapped`.
            resolved_cmd = str(entry.get("command", ""))
            inject_forced = True
        if not resolved_cmd:
            # Membership in ``inject`` was vetted by
            # _injectable_settings_servers (same resolver, same pass), so this
            # only fires on a filesystem race between the two probes. What
            # matters is NOT publishing a wrapped stub whose pooled spawn is a
            # guaranteed ENOENT. The RAW (unwrapped) copy written instead is
            # inert at ``session/new`` — only marker-carrying stub entries are
            # lifted (see ``session_servers.pooled_session_servers``) — so the
            # session's access to this server comes from kiro-cli's own merge
            # of the real settings file, exactly as if the server had never
            # been vetted; the raw copy only keeps the overlay mirroring the
            # injection set this pass decided on.
            logger.warning(
                "rewriter: settings server %r became unresolvable between "
                "vetting and injection; injecting it unwrapped into agent %r",
                alias,
                agent_name,
            )
            new_servers[alias] = {k: v for k, v in entry.items() if k != "poolable"}
            seen_targets.add(inject_sig)
            continue
        if not _admit_launch(
            approvals,
            name=alias,
            agent_name=agent_name,
            entry=entry,
            resolved_cmd=resolved_cmd,
            entry_env=entry_env,
            notes=notes,
        ):
            if not inject_stay_wrapped:
                # Not injected at all: kiro-cli's own merge of the real settings
                # file still gives the session this server, launched in-sandbox.
                continue
            inject_forced = True
        # The vetting pass let a withheld-env server through only for this reason.
        inject_private = inject_forced or (
            pooling_enabled
            and _needs_private_backend(
                _withheld_env_count(entry_env, forward_env, identity_keys), entry_env
            )
        )
        new_servers[alias] = _build_stub_entry(
            stubs_dir=stubs_dir,
            server_name=alias,
            agent_name=agent_name,
            original=entry,
            env_pairs=entry_env,
            target_command=resolved_cmd,
            socket_path=socket_path,
            work_dir=work_dir,
            sandbox_mode=sandbox_mode,
            approval_mode=approval_mode,
            sidecars_written=sidecars_written,
            poolable=pooling_enabled and not inject_private,
            identity_keys=identity_keys,
            read_buffer_limit=read_buffer_limit,
            notes=notes,
            spec_tools=spec.get("tools"),
        )
        wrapped += 1
        seen_targets.add(inject_sig)

    # A server ``tools`` leaves out whose env holds a ``secret://`` reference gets a
    # stub that starts nothing (:func:`_refusing_stub_entry`), so the host's own
    # merge of the real settings file, which would start it with the literal
    # reference, is outranked. Decided by this agent's entry alone: the gateway's
    # target for the server is keyed by name, and another agent naming it keeps
    # that target approved. None of the launch checks above apply, since nothing
    # here would launch it.
    for name in refused:
        alias = mcp_server_alias(name)
        if is_unpoolable(name) or name in new_servers or alias in new_servers:
            continue
        new_servers[alias] = _refusing_stub_entry(
            server_name=alias, agent_name=agent_name, work_dir=work_dir
        )
        wrapped += 1

    new_spec = dict(spec)
    new_spec["mcpServers"] = new_servers
    return new_spec, wrapped


def _injectable_settings_servers(
    settings_spec: dict[str, Any],
    stub_servers: frozenset[str],
    *,
    roots_excluded: frozenset[str] = frozenset(),
    pooling_enabled: bool = True,
    forward_env: bool = False,
    identity_keys: Collection[str] = (),
    notes: _RewritePassNotes | None = None,
    scope_muted: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Return ``{raw_name: raw_entry}`` of stdio servers in the global
    ``settings/mcp.json`` that may be INJECTED into a per-agent overlay. Each
    agent gets a stub for the ones its ``tools`` names, and a refusing stub for
    each other one whose env holds a ``secret://`` reference; an
    ``includeMcpJson: false`` or ``useLegacyMcpJson: false`` agent gets none (see
    :func:`_rewrite_single_spec`).

    Each returned server is wrapped with the receiving agent's own name, so the
    stub carries a correct ``--agent`` identity, and injected at ACP
    ``session/new`` — where a session-injected server takes precedence over the
    raw same-named entry kiro-cli merges from the real settings file (see
    ``session_servers.py``). That precedence is what prevents the duplicate /
    empty-``--agent`` collision; the settings file itself is never modified and
    no settings overlay is written.

    Servers NOT returned are left entirely to kiro-cli's own settings merge:
    HTTP/SSE servers need no stub, and an unstubbed, unresolvable, or
    env-withholding server keeps its pre-pooling behaviour (launched
    per-session with its own environment) rather than being pooled into a
    stub whose spawn would fail or run credential-less.

    Keys are the RAW settings names. Stub membership is tested under both the
    raw name and the slash-free alias, since the config may carry either
    spelling.
    """
    servers = settings_spec.get("mcpServers") or {}
    out: dict[str, Any] = {}
    if not isinstance(servers, dict):
        return out
    for name, entry in servers.items():
        if not isinstance(entry, dict):
            continue
        if mcp_entry_is_registry_governed(entry):
            # Never inject a catalog-governed server as a live stub, for the
            # reason the wrap guard states -- and here it would enter EVERY
            # agent's overlay at once.
            continue
        if mcp_entry_is_muted(entry):
            # Honour the user's mute: a server disabled in settings/mcp.json must
            # never be injected as a live stub (which would silently re-enable it
            # in every agent overlay). Fail-closed like the wrap guard above: the
            # two decide the same thing about the same field.
            continue
        if mcp_server_alias(name) in scope_muted:
            # Muted in another scope (the crew store): the same mute, read the
            # same way the per-agent wrap guard reads it (``scope_muted``).
            continue
        if name in UNPOOLABLE_SERVERS:
            continue
        if entry.get(_WRAPPER_MARKER) is True:
            # Source settings should be raw; ignore an already-wrapped entry.
            continue
        if "command" not in entry or mcp_entry_is_remote(entry):
            # HTTP/SSE — no stub needed; kiro-cli merges it from the real
            # settings file. A placeholder ``command`` does not make it stdio.
            continue
        # Injected under its alias key, it would take the name of a twin kept per chat.
        if (
            _kept_per_chat(name, roots_excluded, stub_servers)
            or mcp_server_alias(name) in roots_excluded
        ):
            continue
        if not (name in stub_servers or mcp_server_alias(name) in stub_servers):
            # Not stubbed: leave it to kiro-cli's own merge of the real
            # settings file, so the session launches it directly.
            continue
        # Same repair as the per-agent site: a reserved kirocrew-* name declared
        # here launches the managed invocation too, so the settings source and
        # the agent-spec source of one control plane cannot diverge (the ACP
        # projection already repairs both).
        entry = _repair_control_plane_entry(name, entry, "settings/mcp.json")
        entry_env = _normalized_env(entry, context=f"settings server {name!r}")
        if not _resolve_target_command(
            str(entry.get("command", "")), entry_env, notes
        ) and not _must_stay_wrapped(entry_env):
            # Settings edition of the unresolvable-command guard: an
            # unresolvable bare command must not be pooled into a stub whose
            # spawn is a guaranteed ENOENT. Leaving it out of the injection
            # set keeps the unpooled behaviour (kiro-cli merges the real
            # settings file and launches it with its own environment).
            fault = _absolute_command_fault(str(entry.get("command", "")))
            if fault:
                logger.warning(
                    "rewriter: MCP command %r for opted-in settings server %r %s; "
                    "leaving it to kiro-cli's own settings merge.",
                    entry.get("command", ""),
                    name,
                    fault,
                )
            else:
                logger.warning(
                    "rewriter: cannot resolve MCP command %r for opted-in "
                    "settings server %r on the gateway search path; leaving it "
                    "to kiro-cli's own settings merge. Use an absolute path to "
                    "pool it.",
                    entry.get("command", ""),
                    name,
                )
            continue
        withheld = (
            _withheld_env_count(entry_env, forward_env, identity_keys) if pooling_enabled else 0
        )
        if withheld and not _needs_private_backend(withheld, entry_env):
            # Settings edition of the withheld-env guard: pooling would
            # withhold part or all of this server's declared env and
            # crash-loop it.
            # Leave it raw.
            # Same CodeQL constraint as the per-agent site: log only the
            # total declared count, never the secret-predicate-derived one.
            if _report_withheld_env(notes, name):
                logger.warning(
                    "rewriter: opted-in settings server %r declares env "
                    "(%d keys) of which some would be withheld from a shared "
                    "backend (%s); leaving it to kiro-cli's own settings merge. "
                    "Logged once per rewrite pass for this server.",
                    name,
                    len(entry_env),
                    (
                        "mcp_gateway.forward_declared_env is off — enable it to pool"
                        if not forward_env
                        else "rotating-secret/credential keys are never forwarded — "
                        "the backend must read them from disk to pool"
                    ),
                )
            continue
        out[name] = entry
    return out


def _admit_launch(
    approvals: LaunchApprovals | None,
    *,
    name: str,
    agent_name: str,
    entry: Mapping[str, Any],
    resolved_cmd: str,
    entry_env: dict[str, Any],
    notes: _RewritePassNotes | None = None,
) -> bool:
    """Whether a stubbed entry may be wrapped, i.e. launched by gatewayd outside the sandbox.

    ``approvals`` of ``None`` is a caller that enforces nothing (tests and
    tools that only render overlays). Otherwise the launch's content must be
    approved for this server name; a refusal leaves the entry unwrapped, so the
    session launches it inside its own sandbox.
    """
    if approvals is None:
        return True
    target_args = _spec_args(entry)
    fingerprint = launch_fingerprint(resolved_cmd, target_args, entry_env)
    # Only the pass's logged misses, not ``notes=``: a refused launch left unwrapped
    # writes no sidecar, so its placeholder must not make the pass uncacheable.
    expanded_env = _expand_env_map(
        entry_env, server=name, logged=None if notes is None else notes.placeholder_misses_logged
    )
    derived_env_hash = env_fingerprint(expanded_env)
    if not approvals.admit(
        name,
        fingerprint,
        managed=_is_managed_launch(name, entry),
        launch=(resolved_cmd, target_args),
        # The declared text, not the expansion: placeholders stay unexpanded so a
        # host secret behind ``${VAR}`` is never rendered on the dashboard.
        env=entry_env,
        derived_env_hash=derived_env_hash,
        prefold=prefold_digests(entry_env, expanded_env),
    ):
        # Names only: the args and env may carry tokens.
        if approvals.refused.get(target_stem(name)) == REFUSED_TOO_MANY:
            # ``admit`` records the stem's reason on each refusal that reaches the
            # cap or the approval test, so this is the cap refusing this launch,
            # not a missing approval.
            logger.warning(
                "mcp launch approvals: stubbed server %r (agent %r) resolves to more "
                "distinct launches this pass than the per-server launch cap "
                "_MAX_SERVER_LAUNCHES=%d; leaving this one unwrapped so the session "
                "launches it inside its sandbox.",
                name,
                agent_name,
                _MAX_SERVER_LAUNCHES,
            )
            return False
        logger.warning(
            "mcp launch approvals: stubbed server %r (agent %r) resolves to a launch "
            "the operator has not approved; leaving it unwrapped so the session "
            "launches it inside its sandbox. Re-approve it from the MCP page.",
            name,
            agent_name,
        )
        return False
    return True


#: The overlay key that holds the broker stubs of the servers Crew adds to a
#: custom agent at spawn (``acp.default_crew_servers``). Kept apart from
#: ``mcpServers``, whose stubs every host is sent: a stub mounts its server
#: whatever ``tools`` says, and only a host whose session spec gets these servers
#: may mount them (``session_servers.pooled_session_servers``).
CREW_ADDED_KEY = "crewAddedMcpServers"


def crew_added_stubs(spec: dict[str, Any], wrap_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Broker stubs for the servers Crew adds to custom agent *spec* at spawn.

    Wrapped by :func:`_rewrite_single_spec` with *wrap_kwargs* (the pass's own
    settings), under the agent's own ``--agent`` identity, so the stub set, the
    approvals and the target env follow every rule a declared server does. Empty
    for any agent Crew adds nothing to; a server the file declares in a shape of
    its own is not one Crew adds.
    """
    from kiro_crew.agent_sdk import crew_added_server_entries

    agent_name = str(spec.get("name") or "")
    entries, tools = crew_added_server_entries(agent_name, spec)
    # Only a server the pass stubs gets one; the rest are left to the spec as before.
    entries = {name: e for name, e in entries.items() if name in wrap_kwargs["stub_servers"]}
    if not entries:
        return {}
    wrapped, _count = _rewrite_single_spec(
        {"name": agent_name, "mcpServers": entries, "tools": tools},
        **wrap_kwargs,
        inject_servers={},
    )
    return {
        name: entry
        for name, entry in (wrapped.get("mcpServers") or {}).items()
        if isinstance(entry, dict) and entry.get(_WRAPPER_MARKER) is True
    }
