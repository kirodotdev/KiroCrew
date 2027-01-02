"""OpenCode, launched one process per session by ``AcpClient``.

OpenCode serves ACP from its OWN binary: ``opencode acp``. There is no npm adapter to
resolve and no Node floor to satisfy -- the published package ships an executable --
so its binary comes off the shared self-served ladder
(:func:`kiro_crew.acp.launch.resolve_self_served_launch`), from its
``ACP_BACKEND_LAUNCH`` row.

What makes the launch this host's own is the permission routing. Crew's tool gate
ENFORCES opencode, so the launch carries the OS credential mask, seeds the asking
posture into the child's environment (``OPENCODE_CONFIG_CONTENT``), and then reads the
harness's OWN resolved configuration back from a short-lived child wrapped in the same
sandbox with the same mask -- a session that cannot establish the asking posture is
refused before its process starts.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
import subprocess as subprocess_mod
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Collection, Sequence

import kiro_crew.agent_sdk.project_config_gate as project_config_gate
from kiro_crew import acp_tool_gate, platform_compat
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.harness.base import ProcessAdapter, ProcessSession, SpawnContext, SpawnPlan
from kiro_crew.acp.harness.version_check import version_check_outcome
from kiro_crew.acp.harness_tool_names import (
    MAX_HARNESS_CONFIG_MCP_SERVERS,
    MAX_HARNESS_TOOL_NAME_LEN,
    opencode_rewrites_name,
)
from kiro_crew.acp.transport_errors import AcpSideConfinementRefused, AcpToolGateUnroutable
from kiro_crew.agent_sdk.backends import ACP_BACKEND_OPENCODE, launch_for
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT
from kiro_crew.sandbox import scrub_agent_subprocess_env, wrap_argv, wrap_argv_async
from kiro_crew.security import sensitive_path_refusal
from kiro_crew.terminal_safe import safe_terminal_line
from kiro_crew.user_json import loads_user_jsonc

# The client's logger name: these lines have always been filed under it.
logger = logging.getLogger("kiro_crew.acp.client")

__all__ = ["OPENCODE_BIN", "OPENCODE_INSTALL_COMMAND", "OpencodeLaunch"]

# The launch facts live in this harness's ``ACP_BACKEND_LAUNCH`` row, and every shared
# path reads them from there: the resolver, the spawn, the install probe and the
# driver seams. Only the two names a reader in THIS module still needs are bound here,
# for ``_opencode_readback_remedy`` below -- the routing remedy names the binary and its
# installer in prose.
_OPENCODE_LAUNCH = launch_for(ACP_BACKEND_OPENCODE)
OPENCODE_BIN = _OPENCODE_LAUNCH.binary
# The channel Crew's permission routing travels down: inline config JSON in the
# child's environment. It is what makes the routing seed session-scoped -- nothing
# is written into a checked-out repository -- and it resolves ABOVE the project's
# own config file, verified on this harness by resolving a project that declares
# ``permission: "allow"`` and reading ``ask`` back out. The read-back is still what
# establishes the guarantee; this is only how the value gets there.
_ENV_OPENCODE_CONFIG_CONTENT = "OPENCODE_CONFIG_CONTENT"
OPENCODE_INSTALL_COMMAND = _OPENCODE_LAUNCH.install_command
# The subcommand that prints the RESOLVED configuration -- every source merged, the
# way the ACP server itself resolves it. Reading it back is what separates this
# harness's routing from a declared-but-unverified seed.
_OPENCODE_CONFIG_READBACK_ARGS = ("debug", "config")
# The flag that prints the resolved binary's own version. Every launch reads it
# back fresh and refuses a major outside ``_OPENCODE_TESTED_MAJOR`` BEFORE the
# read-back runs: the read-back's parser and the session spawn are measured only
# against that major, and a PATH refresh onto another line must refuse rather
# than let an unmeasured binary decide how the permission gate reads.
_OPENCODE_VERSION_ARGS = ("--version",)
# The major line the whole launch has been measured against: the real-adapter
# lane installs opencode-ai from a manifest pinned inside this major and drives
# the spawn, the permission read-back and the MCP mount against it. The 2.x line
# reworks the plugin API, the server API and the config file layout, and none of
# that has been measured here -- so until those measurements are re-run against
# a 2.x binary, the launch refuses one. Widen it only after re-measuring. It
# lives beside the probe's argv -- the only code that reads it -- the way the pi
# harness keeps its minimum version in its own module.
_OPENCODE_TESTED_MAJOR = 1
# The version child is bounded like the read-back: a binary that hangs on the
# flag must refuse the launch, not stall the gateway loop that awaited it.
_OPENCODE_VERSION_TIMEOUT_S = 15.0
# Bounded so a wedged harness cannot hold the spawn open: the read-back is a
# short-lived child, measured at ~2.3s on a loaded dev desktop.
_OPENCODE_READBACK_TIMEOUT_S = 30.0
# What ``debug config`` prints in place of a STRING value whose key looks sensitive
# (``secret``, ``token``, ``password``, ``key``, ``credential`` ...), from opencode
# 1.18.33 on. The real value is unreadable, so the read-back never counts it as a
# verified deny and always counts it as a possible one: either way it can only
# refuse or withhold more. A map value is printed as is, which is why the seed
# writes each deny rule as ``{"*": "deny"}``.
_OPENCODE_MASKED_VALUE = "***"

# opencode's own sub-agent tool, which the seed always denies. opencode 1.x never
# forwards a CHILD session's permission requests over ACP, so while every tool asks,
# a sub-agent's first tool call waits forever and the chat hangs. A deny
# removes the tool from the model's tool list (measured on 1.18.18, 1.19.1 and
# 1.19.5). v2 forwards the child's requests, so the v2 move drops this deny.
_OPENCODE_TASK_TOOL = "task"


def _opencode_readback_remedy() -> str:
    """What an operator does when the harness's config cannot be read back at all.

    The gateway's read-back is not the command a terminal runs: it carries Crew's
    seeded permission in ``OPENCODE_CONFIG_CONTENT``, a scrubbed environment and the
    sandbox wrap, so a plain run can pass while this one failed. The remedy says so,
    and offers a retry in place before the plain run that only catches a broken install.
    """
    return (
        "Kiro Crew runs this check with its own permission settings in "
        f"{_ENV_OPENCODE_CONFIG_CONTENT}, a cleaned environment and, when one is on, "
        "its sandbox, so a plain run in a terminal can pass where this one failed. "
        "Send the message again to retry. If it keeps failing, run "
        f"'{OPENCODE_BIN} {' '.join(_OPENCODE_CONFIG_READBACK_ARGS)}' in the session's "
        f"working directory and reinstall with '{OPENCODE_INSTALL_COMMAND}' if that "
        "command fails too."
    )


def _opencode_version_remedy() -> str:
    """What an operator does when the resolved binary is not the tested major."""
    return (
        f"Install a tested release with '{OPENCODE_INSTALL_COMMAND}', or set "
        f"{_OPENCODE_LAUNCH.bin_env_var} to a binary of major "
        f"{_OPENCODE_TESTED_MAJOR}."
    )


def _opencode_version_check_remedy() -> str:
    """What an operator does when the version check itself did not finish."""
    return (
        "Kiro Crew runs this check with a time limit and, when one is on, its sandbox, "
        "so it can fail on a busy computer even when a tested release is installed. "
        "Send the message again to retry. If it keeps failing, run "
        f"'{OPENCODE_BIN} {' '.join(_OPENCODE_VERSION_ARGS)}' and reinstall "
        f"with '{OPENCODE_INSTALL_COMMAND}' if that command fails too."
    )


#: The first dotted version pair in a harness banner. The banner's exact wording is
#: the binary's to choose, so the scan looks for the number rather than anchoring the
#: line: "1.19.0", "opencode 2.0.27" and a build-prefixed string all carry the major
#: this gate reads.
_VERSION_SHAPE = re.compile(r"(?:^|\D)(\d+)\.\d+")


def _parse_opencode_major(version_output: str) -> int | None:
    """The major version *version_output* carries, or ``None`` when none is readable.

    An empty output, a banner with no dotted pair, and any other unreadable shape
    answer ``None`` -- the caller treats unreadable as outside the tested range, so
    the gate's failure direction is closed.
    """
    match = _VERSION_SHAPE.search(version_output or "")
    return int(match.group(1)) if match else None


#: The npm package ``OPENCODE_INSTALL_COMMAND`` installs, whose manifest names the release.
_OPENCODE_NPM_PACKAGE = "opencode-ai"
#: The release the install row names as missing beside a wrong-major one.
OPENCODE_TESTED_RELEASE = f"{_OPENCODE_TESTED_MAJOR}.x"


def opencode_wrong_major_version(opencode_bin: str) -> str | None:
    """The release an npm install *opencode_bin* runs when its major is not the tested one.

    ``""`` when it is the tested major, ``None`` when its release cannot be read. Read
    from ``opencode-ai``'s own ``package.json``, never by running the binary: the
    install row is polled by the dashboard. A build with no manifest (the
    opencode.ai/install script's binary) answers ``None``, and the launch's version
    gate still decides. Blocking (small file reads).
    """
    version = launch_mod._node_adapter_manifest_version([opencode_bin], _OPENCODE_NPM_PACKAGE)
    major = _parse_opencode_major(version)
    if major is None:
        return None
    return version if major != _OPENCODE_TESTED_MAJOR else ""


#: Deliberately NO cache on this answer. The binary resolution next door caches per
#: gateway life, and a verdict cached the same way -- keyed on the resolved path --
#: would keep reporting the OLD major after an in-place upgrade put a new binary
#: behind the same path: the gate would then wave through the very launch this
#: check exists to refuse. The read-back below already starts one short-lived child
#: per session; the probe is the same order of cost, paid for an answer that is
#: always current.


def _opencode_reported_major(session: ProcessSession, argv: list[str]) -> int | None:
    """Run the sandbox-wrapped version child and answer the major it reports.

    Blocking -- it spawns a short-lived child -- so callers run it off the loop,
    like the routing read-back. The environment is built the same way the
    read-back's is (the session's overlay and credential repair, then the scrub,
    then the PATH augmentation), because this is the same foreign binary at the
    same trust level; it carries no config seed, since the version has nothing to
    do with any session's routing.

    ``None`` when the child exited 0 with no readable version. A child that would
    not run, ran out of time or exited non-zero raises ``OSError`` or
    ``SubprocessError``: the check did not finish, which says nothing about the
    installed version. The caller refuses both, closing the gate on an answer it
    could not read rather than opening it.
    """
    # The session's own credential repair and PATH augmentation, owned by the client
    # and read there at call time, so the probe's environment is built by the same
    # bindings as the read-back's and the spawn's.
    from kiro_crew.acp.client import _resolve_spawn_env, augmented_path

    env = scrub_agent_subprocess_env(
        _resolve_spawn_env(
            {**os.environ, **session._agent_env_for_spawn(), **session._extra_env},
            kiro_api_key=False,
        )
    )
    env["PATH"] = augmented_path(env.get("PATH", ""))
    # In its own process group, so a timeout ends everything the probe started.
    completed = platform_compat.run_killing_tree_on_timeout(
        argv,
        cwd=session._spawn_work_dir,
        env=env,
        start_new_session=platform_compat.IS_POSIX,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_OPENCODE_VERSION_TIMEOUT_S,
    )
    if completed.returncode != 0:
        raise subprocess_mod.CalledProcessError(completed.returncode, argv, stderr=completed.stderr)
    return _parse_opencode_major(completed.stdout)


async def _opencode_version_refusal(
    session: ProcessSession,
    command: Sequence[str],
    *,
    sandbox_mode: str,
    hidden: tuple[str, ...],
    expose: tuple[str, ...],
) -> tuple[str, str]:
    """Refuse a resolved binary whose major is not the one this launch was measured
    against.

    Everything the launch does below this check -- the read-back that establishes
    the asking posture, and the session spawn that trusts it -- is measured only
    against ``_OPENCODE_TESTED_MAJOR``. A PATH refresh onto another line would
    otherwise move the session onto it silently: the read-back may parse shapes it
    was never tested against or refuse a session that is fine, and neither failure
    names the upgrade that caused it.

    Returns ``("", "")`` when the binary is in range, else the reason and the
    remedy. Every launch probes fresh -- see the no-cache note at
    ``_opencode_reported_major`` -- and the probe child is wrapped in the same
    sandbox with the same mask as the read-back -- same binary, same trust level --
    and runs off the loop like it.
    """
    tested = _OPENCODE_TESTED_MAJOR
    version_argv, cleanup = await launch_mod.wrap_harness_child(
        wrap_argv_async,
        ACP_BACKEND_OPENCODE,
        [*command, *_OPENCODE_VERSION_ARGS],
        mode=sandbox_mode,
        strip_python_env=True,
        extra_hidden_dirs=hidden,
        extra_expose_files=expose,
        _prepare=wrap_argv,
    )
    started = time.monotonic()
    try:
        major = await asyncio.to_thread(_opencode_reported_major, session, version_argv)
    except (OSError, subprocess_mod.SubprocessError) as exc:
        outcome = await asyncio.to_thread(
            version_check_outcome,
            "opencode",
            exc,
            time.monotonic() - started,
            cwd=session._spawn_work_dir,
            record_stderr=session.memory_mode == "persistent",
        )
        return (
            f"the version check of the resolved binary did not finish ({outcome}), so the "
            f"launch cannot establish it is the tested major {tested}",
            _opencode_version_check_remedy(),
        )
    finally:
        # The same contract as the read-back's artifact: wrap_argv leaves a
        # launcher file the child consumes at exec, reclaimed as soon as the
        # child has exited -- refusal paths included.
        if cleanup:
            await asyncio.to_thread(launch_mod._unlink_readback_launcher, cleanup)
    if major == tested:
        return "", ""
    # Not kept for the next start: the release that the remedy installs can lie in another
    # folder, beside this file, which OpenCode's own installer put here. A check that did
    # not finish says nothing about this file, so above it stays. A folder is never a file,
    # so ``resolution_gone`` holds: each start looks again until it finds a program, and a
    # miss between an uninstall and an install is not cached. With no entry it would be.
    launch_mod.bump_resolution_generation(ACP_BACKEND_OPENCODE)
    launch_mod._self_served_bin_caches[ACP_BACKEND_OPENCODE] = (os.sep, "")
    if major is None:
        return (
            "the resolved binary did not report a readable version, so the launch "
            f"cannot establish it is the tested major {tested}",
            _opencode_version_remedy(),
        )
    return (
        f"the resolved binary reports major {major}, and this launch has only been "
        f"tested against major {tested}: the permission read-back and the ACP spawn "
        "have never run against that line",
        _opencode_version_remedy(),
    )


def _opencode_uniform_permission(raw: object) -> object:
    """Collapse this harness's resolved permission to ONE value when it is uniform.

    The harness normalizes a bare ``"ask"`` into a rule map (``{"*": "ask"}``), so
    the read-back has to compare shapes rather than strings. A map whose every rule
    carries the same value IS that value.

    The harness also checks its rules in order and lets the LAST match win, and a
    ``"*"`` key matches every tool and every pattern. So a map whose last entry is
    ``"*": "ask"`` asks for every call, whatever the entries before it say. That is
    the shape the seed produces over a lower source's per-tool rule: the sources are
    merged key by key, so ``"bash": "allow"`` from the operator's global config keeps
    its place and the seed's ``"*"`` is appended after it -- measured on opencode
    1.18.30 and 1.18.32, where such a session asks before running ``bash``. It is
    accepted ONLY when no entry before it denies anything: a ``deny`` the trailing
    ``"*"`` outranks is a rule the operator wrote that would silently stop holding,
    so that map stays refused.

    Any other MIXED map is not reduced and not accepted: one tool left permissive is
    one tool whose calls never reach the host gate, so it is returned as its own JSON
    spelling for the refusal to name.

    ``None`` for anything else, which the gate reads as "the setting is not there".
    """
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict) and raw:
        values = {value for value in raw.values() if isinstance(value, str)}
        if len(values) == 1 and len(raw) == len(
            [value for value in raw.values() if isinstance(value, str)]
        ):
            return values.pop()
        last_key, last_value = list(raw.items())[-1]
        if last_key == "*" and last_value == "ask" and not _opencode_rules_deny(raw):
            return "ask"
        return json.dumps(raw, sort_keys=True)
    return None


def _opencode_rules_deny(raw: dict) -> bool:
    """True when any rule in *raw* -- top level or one tool's pattern map -- may deny.

    A masked value may be a deny, so it counts as one.
    """
    may_deny = {"deny", _OPENCODE_MASKED_VALUE}
    for value in raw.values():
        if isinstance(value, str) and value in may_deny:
            return True
        if isinstance(value, dict) and may_deny & {v for v in value.values() if isinstance(v, str)}:
            return True
    return False


def _opencode_config_mcp_server_names(resolved: dict) -> tuple[tuple[str, ...], str]:
    """The MCP server names the harness's resolved config mounts, and any issue.

    opencode mounts these from its own user and project config, beside the
    servers Crew places on the session, and names their tools only by a fused
    ``<server>_<tool>`` title in which a character such as ``.`` became ``_``.
    Knowing the exact names lets that title be split back to the spelling a
    spec hook's ``mcp__server__tool`` matcher is written in. Only a name opencode
    rewrites is kept: any other one the every-``_`` split already reproduces.

    Bounded rather than truncated: a name over :data:`MAX_HARNESS_TOOL_NAME_LEN`,
    or more than :data:`MAX_HARNESS_CONFIG_MCP_SERVERS` rewritten names, is an
    issue the caller refuses the session on, because a name left out would let
    a deny hook written with its exact spelling miss the call.
    """
    servers = resolved.get("mcp")
    if not isinstance(servers, dict):
        return (), ""
    names = [name for name in servers if isinstance(name, str) and name]
    if any(len(name) > MAX_HARNESS_TOOL_NAME_LEN for name in names):
        return (), (
            f"its config mounts an MCP server whose name is over "
            f"{MAX_HARNESS_TOOL_NAME_LEN} characters"
        )
    rewritten = [name for name in names if opencode_rewrites_name(name)]
    if len(rewritten) > MAX_HARNESS_CONFIG_MCP_SERVERS:
        return (), (
            f"its config mounts {len(rewritten)} MCP servers whose names it rewrites, "
            f"more than the {MAX_HARNESS_CONFIG_MCP_SERVERS} Crew can match hooks against"
        )
    return tuple(rewritten), ""


def _opencode_config_mcp_servers_remedy() -> str:
    """What an operator does when opencode's config mounts too many MCP servers."""
    return (
        "Remove MCP servers from opencode's own config, or rename them to letters, "
        "digits, '_' and '-' only, then start a new session."
    )


def _opencode_agent_permissions(resolved: dict, setting_key: str) -> list[tuple[str, object]]:
    """Every per-agent permission the harness's resolved config carries, reduced.

    This harness lets a config source set ``agent.<name>.<setting_key>``, and that
    value applies to the named agent IN PLACE of the top-level one -- the seed does
    not reach it, because the seed writes only the top-level key. A session whose
    top-level value reads ``ask`` while ``agent.build`` reads ``allow`` therefore
    passes the top-level check and runs its build tools past the host gate. So
    every agent entry is walked, not just the top-level key. Legacy ``mode``
    entries are folded into ``agent`` by the harness's own resolution before the
    document is printed, so walking ``agent`` covers both spellings.

    Each entry is returned as ``(agent_name, reduced_value)`` in the same shape
    :func:`_opencode_uniform_permission` gives the top-level key, so the SAME gate
    decides both. Agents that carry no permission of their own are skipped: they
    inherit the top-level value, which the caller has already checked.
    """
    agents = resolved.get("agent")
    if not isinstance(agents, dict):
        return []
    found: list[tuple[str, object]] = []
    for name, entry in sorted(agents.items()):
        if not isinstance(entry, dict) or setting_key not in entry:
            continue
        found.append((str(name), _opencode_uniform_permission(entry.get(setting_key))))
    return found


def _glob_fullmatch(value: str, pattern: str) -> bool:
    """Whether *pattern* matches all of *value*: ``*`` any run, ``?`` one character.

    Every other character is literal. The classic two-pointer walk with one saved
    ``*`` position: it never backtracks past the last ``*``, so it runs in at most
    ``len(value) * len(pattern)`` steps, however many ``*`` and ``?`` the pattern
    holds. A regex built from the same pattern can take exponential time.
    """
    v = p = 0
    star = -1
    mark = 0
    while v < len(value):
        if p < len(pattern) and pattern[p] == "*":
            star, mark = p, v
            p += 1
        elif p < len(pattern) and pattern[p] in ("?", value[v]):
            v += 1
            p += 1
        elif star >= 0:
            mark += 1
            v = mark
            p = star + 1
        else:
            return False
    while p < len(pattern) and pattern[p] == "*":
        p += 1
    return p == len(pattern)


def _opencode_wildcard_match(value: str, pattern: str) -> bool:
    """The harness's own wildcard test, transcribed from opencode 1.18.30.

    The pin the Real Adapter Contract lane runs is in ``test/real_adapters/package.json``.

    Both sides have ``\\`` turned into ``/``; in the pattern, ``*`` matches any run
    and ``?`` any one character, everything else is literal, and a trailing `` *``
    also matches nothing after the space. Anchored at both ends.

    The harness compiles this to a regex. Here it is a backtrack-free glob walk
    (:func:`_glob_fullmatch`), because the pattern comes from the operator's opencode
    config: a regex built from ``*?*?*?...`` would take seconds per call while holding
    the GIL, which stalls the whole gateway.
    """
    value = value.replace("\\", "/")
    pattern = pattern.replace("\\", "/")
    if _glob_fullmatch(value, pattern):
        return True
    # The trailing " *" also matches the bare prefix, with no space after it.
    return pattern.endswith(" *") and _glob_fullmatch(value, pattern[:-2])


def _opencode_rules(raw: object) -> list[tuple[str, str, str]]:
    """One resolved ``permission`` value as the harness's ordered rule list.

    ``(permission, pattern, action)`` per rule, in the order the harness reads them:
    a string value is one rule for every pattern, a map value is one rule per pattern
    it lists. A bare string for the whole setting is the same as ``{"*": value}``.
    """
    if isinstance(raw, str):
        return [("*", "*", raw)]
    rules: list[tuple[str, str, str]] = []
    if not isinstance(raw, dict):
        return rules
    for key, value in raw.items():
        if isinstance(value, str):
            rules.append((str(key), "*", value))
        elif isinstance(value, dict):
            rules.extend(
                (str(key), str(pattern), action)
                for pattern, action in value.items()
                if isinstance(action, str)
            )
    return rules


def _opencode_denied_in(tool_id: str, rules: list[tuple[str, str, str]]) -> bool:
    """Whether the harness hides *tool_id* under *rules*.

    The harness's own test: the LAST rule whose permission key matches the tool
    decides, and it hides the tool only when that rule denies every pattern.
    """
    last = None
    for rule in rules:
        if _opencode_wildcard_match(tool_id, rule[0]):
            last = rule
    return last is not None and last[1] == "*" and last[2] == "deny"


def _opencode_unenforced_denies(
    resolved: dict, setting_key: str, deny_rules: Collection[str]
) -> frozenset[str]:
    """The seeded deny rules the harness's RESOLVED config does not put in force.

    Evaluated for the top-level setting and again for every agent that carries its
    own, because an agent's rules are appended after the top-level ones and so can
    outrank them. A rule that loses in either place is not in force for a session
    that may run as that agent.
    """
    if not deny_rules:
        return frozenset()
    top = _opencode_rules(resolved.get(setting_key))
    contexts = [top]
    agents = resolved.get("agent")
    if isinstance(agents, dict):
        for entry in agents.values():
            if isinstance(entry, dict) and setting_key in entry:
                contexts.append(top + _opencode_rules(entry.get(setting_key)))
    return frozenset(
        tool_id
        for tool_id in deny_rules
        if not all(_opencode_denied_in(tool_id, rules) for rules in contexts)
    )


def _opencode_native_servers_holding(resolved: dict, rules: Collection[str]) -> list[str]:
    """Servers opencode mounts from its OWN config whose tool ids *rules* could name.

    *resolved* is the harness's resolved config; its ``mcp`` map is every server
    opencode mounts itself, apart from Crew's ``session/new`` array. A rule id is
    ``sanitize(server) + "_" + sanitize(tool)``, so a server whose sanitized name plus
    ``_`` starts a rule id is reported. Prefix matching can over-report a server
    whose name is a prefix of another's; that only refuses more, never less.
    """
    from kiro_crew.providers.mirrors.opencode import opencode_tool_id

    mounts = resolved.get("mcp")
    if not rules or not isinstance(mounts, dict):
        return []
    found = []
    for name in sorted(str(n) for n in mounts):
        prefix = opencode_tool_id(name, "")
        if any(rule.startswith(prefix) for rule in rules):
            found.append(name)
    return found


def _opencode_seeded_deny_rules(config_content: str, setting_key: str) -> tuple[str, ...]:
    """The deny rules Crew wrote into *config_content*, in seed order.

    Read back out of the seed itself rather than handed in separately, so the
    read-back judges exactly what the harness was given. The builtin
    :data:`_OPENCODE_TASK_TOOL` deny is among them, last.
    """
    try:
        seed = json.loads(config_content)
    except ValueError:
        return ()
    value = seed.get(setting_key) if isinstance(seed, dict) else None
    if not isinstance(value, dict):
        return ()
    return tuple(
        str(key)
        for key, action in value.items()
        if key != "*" and action in ("deny", {"*": "deny"})
    )


def _opencode_parse_inline_config(raw: Any) -> tuple[dict[str, Any] | None, str]:
    """Parse inline ``OPENCODE_CONFIG_CONTENT`` the way the launch seed does.

    Returns ``(config, "")`` for a strict JSON object, ``(None, "")`` for an
    empty value, and ``(None, why)`` for a value the seed drops. The seed and
    the side shadow preflight both call this, so the preflight cannot refuse a
    plugin the child's seed never carries.
    """
    if not isinstance(raw, str) or raw == "":
        return None, ""
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError):
        return None, "is not valid JSON"
    if not isinstance(parsed, dict):
        return None, "is not a JSON object"
    return parsed, ""


def _opencode_routing_config(backend: str, deny_rules: Collection[str] = ()) -> str:
    """The inline harness config that makes this session ask, as one env value.

    *deny_rules* are the tool ids the session's projection asks the harness itself to
    deny (``SessionProjection.harness_deny_rules``). The asking value is always
    written as a rule map, ``{"*": "ask", <each rule>: {"*": "deny"}, "task": {"*":
    "deny"}}``: opencode's own ``task`` tool is denied on every session
    (:data:`_OPENCODE_TASK_TOOL`).

    MERGED over an ambient value rather than replacing it: an operator who set
    the variable themselves keeps every key they chose, and only the permission
    setting the host gate depends on is Crew's. A value that is not a JSON
    object is left out of the merge and said so in the log -- silently dropping
    an operator's config would be worse, and honouring an unparseable one is not
    possible.
    """
    setting_key, value = acp_tool_gate.permission_setting_for(backend)
    merged: dict[str, Any] = {}
    ambient = os.environ.get(_ENV_OPENCODE_CONFIG_CONTENT) or ""
    parsed, why = _opencode_parse_inline_config(ambient)
    if parsed is not None:
        merged.update(parsed)
    elif why:
        logger.warning(
            "%s %s, so this session's harness config carries only Crew's permission routing.",
            _ENV_OPENCODE_CONFIG_CONTENT,
            why,
        )
    rules = tuple(deny_rules)
    if value == "ask":
        # Each switched-off tool AFTER the "*", because the harness lets the last
        # matching rule win; the read-back checks that order survived the merge.
        # The map form, not the bare string the harness reads the same way, because
        # ``debug config`` masks a string under a sensitive-looking key and the
        # read-back could then never see the deny in force.
        merged[setting_key] = {
            "*": value,
            **{rule: {"*": "deny"} for rule in rules},
            _OPENCODE_TASK_TOOL: {"*": "deny"},
        }
    else:
        merged[setting_key] = value
    return json.dumps(merged)


def _seed_with_held_instructions(config_content: str, work_dir: str) -> str:
    """Add the held repo's ``AGENTS.md`` / ``CLAUDE.md`` to the seed's ``instructions``.

    When the project-config layer is held, the flag also stops opencode discovering the
    project's own ``AGENTS.md`` (and its ``CLAUDE.md`` fallback), so a held session would
    lose the repo's guidance. Re-supply those files as ABSOLUTE ``instructions`` entries:
    opencode loads an absolute instruction path even with ``OPENCODE_DISABLE_PROJECT_CONFIG``
    set, and an instruction file is markdown the model reads, never code, so this restores
    the guidance without re-enabling the plugins or MCP servers the hold removed. Merged
    after any the operator's own config carries, de-duplicated.
    """
    files = project_config_gate.project_instruction_files(work_dir, ACP_BACKEND_OPENCODE)
    if not files:
        return config_content
    try:
        parsed = json.loads(config_content)
    except ValueError:
        return config_content
    if not isinstance(parsed, dict):
        return config_content
    existing = parsed.get("instructions")
    merged: list[str] = list(existing) if isinstance(existing, list) else []
    for path in files:
        if path not in merged:
            merged.append(path)
    parsed["instructions"] = merged
    return json.dumps(parsed)


def _verify_opencode_routing(
    session: ProcessSession,
    backend: str,
    argv: list[str],
    config_content: str,
    disable_project_config: bool = True,
) -> tuple[str, str]:
    """Read the harness's OWN resolved permission back, and report any issue.

    This is the half that makes the routing VERIFIED rather than seeded. The
    read-back runs the harness's own config resolution -- every source merged,
    the way the ACP server itself merges them -- so what comes back is the value
    the session will actually use, not the value Crew hoped it had written. A
    precedence change in a future release therefore surfaces as a refusal here
    instead of as a session that silently stops asking.

    What it does NOT establish is that the harness HONOURS the setting per tool
    call; that is the harness's own contract, and no client-side read can prove
    it. The scope is the precondition, and the precondition is the part that was
    missing.

    Returns ``("", "")`` when the required value is in force, else the reason
    and the remedy that can clear it. The two travel together because they are
    decided together: a read-back that could not RUN or could not be PARSED is a
    harness problem, and its remedy is to run the harness's own command and fix
    the install; a value that resolved to something other than the required one
    is a config problem, and its remedy is the gate's -- remove the source that
    outranks the seed. Handing the config remedy to an exec failure would tell
    the operator to edit something that cannot clear the refusal.

    *argv* arrives ALREADY SANDBOX-WRAPPED, and that is a security property
    rather than a convenience: this child is the same third-party binary the
    session spawns, resolving config out of the session work dir, and config
    resolution on this harness can load project plugins. An unwrapped child
    would read the very credential homes the mask exists to deny it, moments
    before the masked session spawn. The caller wraps because it is the async
    side and has the resolved mask in hand.

    Records the config's rewritten MCP server names in the session's read-back
    (``_harness_read_back``), where the turn-time hook matcher reads them.
    Blocking (spawns a short-lived child); callers run it off the loop.
    """
    # The session's own credential repair and PATH augmentation, owned by the client
    # and read there at call time, so the read-back's environment is built by the
    # same bindings as the spawn's.
    from kiro_crew.acp.client import _resolve_spawn_env, augmented_path

    setting_key, _required = acp_tool_gate.permission_setting_for(backend)
    # The SAME environment the spawn builds, in both directions. ``agent.env`` and
    # the per-session overlay (``_extra_env``, a cron job's ``env`` among its
    # sources) are applied, in the launch tail's order,
    # because this harness reads its config LOCATION from the environment --
    # ``XDG_CONFIG_HOME``, ``OPENCODE_CONFIG`` -- so a read-back without the overlay
    # would resolve a different set of config files than the session it vouches
    # for, and a permissive value in the session's set would pass unseen. And the
    # SAME scrub, for the same reason: this is a foreign harness binary, and the
    # gateway's own environment carries channel tokens, cloud secrets and an agent
    # socket that no harness may see. The read-back runs BEFORE the spawn, so
    # inheriting the environment verbatim would hand a child every one of them a
    # few lines ahead of the code that strips them.
    env = scrub_agent_subprocess_env(
        _resolve_spawn_env(
            {**os.environ, **session._agent_env_for_spawn(), **session._extra_env},
            kiro_api_key=False,
        )
    )
    env["PATH"] = augmented_path(env.get("PATH", ""))
    env[_ENV_OPENCODE_CONFIG_CONTENT] = config_content
    # The read-back must see what the SESSION will see: with the project config layer
    # held, its own config resolution would otherwise RUN the project's plugins and
    # resolve its MCP servers -- the very execution the hold exists to stop -- a moment
    # before the held spawn that will not. So the flag rides the read-back child too.
    if disable_project_config:
        env[project_config_gate.ENV_OPENCODE_DISABLE_PROJECT_CONFIG] = "1"
    try:
        # In its own process group, so a timeout ends everything the probe started.
        completed = platform_compat.run_killing_tree_on_timeout(
            argv,
            cwd=session._spawn_work_dir,
            env=env,
            start_new_session=platform_compat.IS_POSIX,
            creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_OPENCODE_READBACK_TIMEOUT_S,
        )
    except (OSError, subprocess_mod.SubprocessError) as exc:
        return (
            f"the resolved configuration could not be read back ({exc})",
            _opencode_readback_remedy(),
        )
    if completed.returncode != 0:
        # The child's own fault, same as the pi read-back: an operator reading this
        # refusal learns both that the harness failed and which recognised fault it
        # hit.
        detail = f"exit {completed.returncode}"
        detail = launch_mod._readback_detail_with_diagnosis(detail, completed.stderr)
        return (
            f"the resolved configuration could not be read back ({detail})",
            _opencode_readback_remedy(),
        )
    # The harness prints a banner before the document, so the object is found
    # rather than assumed to start at byte zero.
    start = completed.stdout.find("{")
    resolved: object = None
    if start >= 0:
        try:
            resolved = json.loads(completed.stdout[start:])
        except ValueError:
            resolved = None
    if not isinstance(resolved, dict):
        return (
            "the resolved configuration could not be parsed",
            _opencode_readback_remedy(),
        )
    config_servers, servers_issue = _opencode_config_mcp_server_names(resolved)
    if servers_issue:
        return servers_issue, _opencode_config_mcp_servers_remedy()
    read_back = session._harness_read_back()
    read_back.config_mcp_servers = config_servers
    configured_model = resolved.get("model")
    read_back.config_model = configured_model.strip() if isinstance(configured_model, str) else ""
    plugins = resolved.get("plugin")
    read_back.has_config_plugins = isinstance(plugins, list) and any(
        isinstance(plugin, str) for plugin in plugins
    )
    seeded_denies = _opencode_seeded_deny_rules(config_content, setting_key)
    # Which of Crew's deny rules the harness's own resolution keeps in force. A rule
    # that lost is normally not a refusal: the projection withholds its server.
    read_back.denies_unenforced = _opencode_unenforced_denies(resolved, setting_key, seeded_denies)
    # ...unless opencode mounts that server from its OWN config too. Withholding the
    # array element does not reach that mount, so the switched-off tool would stay
    # callable there: refuse the session instead.
    lost = frozenset(getattr(session, "_session_harness_deny_rules", ()) or ()) - (
        frozenset(seeded_denies) - read_back.denies_unenforced
    )
    native = _opencode_native_servers_holding(resolved, lost)
    # A server the projection could not keep narrowed at all (a tool id the harness
    # re-maps to a builtin, so no rule exists) is matched by NAME: opencode registers
    # a native mount under the name its config gives it.
    raw_mounts = resolved.get("mcp")
    mounts: set[str] = {str(n) for n in raw_mounts} if isinstance(raw_mounts, dict) else set()
    # Kept so a later re-projection on this spawn is checked against the same native
    # mounts (see refuse_native_mount_of_unhonoured).
    read_back.native_mounts = frozenset(mounts)
    unhonoured: frozenset[str] = getattr(session, "_session_mcp_unhonoured", frozenset())
    native = sorted(set(native) | (mounts & unhonoured))
    if native:
        return _native_mount_refusal(session, native)
    top_level = resolved.get(setting_key)
    if seeded_denies and isinstance(top_level, dict):
        # Crew's own MCP deny rules are judged above, so the routing check sees the
        # value the operator's sources and the seed's "*" leave behind. The builtin
        # task deny is stripped only when the top-level rules put it in force: no
        # server can be withheld for a builtin, so a task rule that does not hold is
        # judged like the operator's own.
        strip = set(seeded_denies) - {_OPENCODE_TASK_TOOL}
        if _OPENCODE_TASK_TOOL in seeded_denies and _opencode_denied_in(
            _OPENCODE_TASK_TOOL, _opencode_rules(top_level)
        ):
            strip.add(_OPENCODE_TASK_TOOL)
        top_level = {k: v for k, v in top_level.items() if k not in strip}
    observed = _opencode_uniform_permission(top_level)
    issue = acp_tool_gate.seeded_setting_issue(backend, session._scrub_observed(observed))
    if issue:
        return issue, _opencode_routing_remedy(backend, top_level)
    # The top-level value is in force; now the per-agent overrides, which the
    # seed does not reach and which replace it for the agent they name. One
    # permissive agent is one agent whose tool calls never reach the host gate,
    # so the first such entry refuses the session and names the agent.
    agents = resolved.get("agent")
    for agent_name, agent_observed in _opencode_agent_permissions(resolved, setting_key):
        issue = acp_tool_gate.seeded_setting_issue(backend, session._scrub_observed(agent_observed))
        if issue:
            entry = agents.get(agent_name) if isinstance(agents, dict) else None
            raw = entry.get(setting_key) if isinstance(entry, dict) else None
            return (
                f"agent {session._scrub_observed(agent_name)!r} overrides it: {issue}",
                _opencode_routing_remedy(backend, raw),
            )
    if _OPENCODE_TASK_TOOL in read_back.denies_unenforced:
        logger.warning(
            "opencode: its own %r tool is still offered on this session, because a %r "
            "key or an agent permission override in the opencode config outranks Kiro "
            "Crew's deny of it; on opencode 1.x a sub-agent it starts can hang the chat. "
            "Remove the %r key or the agent override from the opencode config to hide it.",
            _OPENCODE_TASK_TOOL,
            _OPENCODE_TASK_TOOL,
            _OPENCODE_TASK_TOOL,
        )
    return "", ""


def _opencode_task_drives_refusal(backend: str, raw: object) -> bool:
    """Whether a resolved permission map is refused only because of its ``task`` key.

    The key is still there only when Crew's deny of :data:`_OPENCODE_TASK_TOOL` is not
    in force, and then the map without it either passes the routing check or names
    nothing else.
    """
    if not isinstance(raw, dict) or _OPENCODE_TASK_TOOL not in raw:
        return False
    rest = {k: v for k, v in raw.items() if k != _OPENCODE_TASK_TOOL}
    return not rest or not acp_tool_gate.seeded_setting_issue(
        backend, _opencode_uniform_permission(rest)
    )


def _opencode_routing_remedy(backend: str, raw: object) -> str:
    """The gate's remedy, the redaction's when *raw* holds a masked rule, or the
    ``task`` key's when that key alone keeps Crew's deny of it from holding."""
    masked = raw == _OPENCODE_MASKED_VALUE or (
        isinstance(raw, dict)
        and any(
            value == _OPENCODE_MASKED_VALUE
            or (isinstance(value, dict) and _OPENCODE_MASKED_VALUE in value.values())
            for value in raw.values()
        )
    )
    if not masked and _opencode_task_drives_refusal(backend, raw):
        # The gate's own remedy would print the clean seed's shape and send the
        # operator looking for a higher-precedence source, the wrong direction.
        return (
            f"Kiro Crew denies opencode's own {_OPENCODE_TASK_TOOL!r} tool on the opencode "
            f"1.x line, and a {_OPENCODE_TASK_TOOL!r} key in the opencode config (any "
            "source: the global or project opencode.json, a legacy 'tools' entry, "
            f"OPENCODE_PERMISSION) keeps that deny from holding. Remove the "
            f"{_OPENCODE_TASK_TOOL!r} key and start a new session."
        )
    if not masked:
        return acp_tool_gate.remediation_for(backend)
    return (
        f"opencode's '{' '.join(_OPENCODE_CONFIG_READBACK_ARGS)}' prints a permission "
        f"rule as '{_OPENCODE_MASKED_VALUE}' because its key looks sensitive, so Crew "
        "cannot read it and refuses. Remove that rule from your opencode config. A "
        "top-level rule that allows or asks can instead be written as a map, for example "
        '"<key>": {"*": "ask"}, which opencode prints as is; a deny ahead of the "*" '
        "rule is refused however it is spelled."
    )


def _native_mount_refusal(session: ProcessSession, native: Collection[str]) -> tuple[str, str]:
    """The refusal for a narrowed server opencode mounts from its own config."""
    names = ", ".join(repr(session._scrub_observed(n)) for n in native)
    return (
        f"a switched-off tool on {names} is not denied in the resolved config, and "
        "opencode mounts that server from its own config, where withholding it from "
        "Crew's array cannot reach",
        "remove that tool's key from your opencode config, or stop mounting the server " "there",
    )


def settle_opencode_denies(session: ProcessSession, config_content: str) -> frozenset[str]:
    """Record which deny rules are in force after the read-back; return the lost ones.

    In force means SEEDED and not outranked. Derived from the seed Crew actually
    handed the harness, never from the rules the projection asked for, so a routing
    value that leaves the rules out cannot be read as having put them in. The lost
    rules are the ones the projection asked for that are not in force; the caller
    re-projects, and each one's server is withheld whole.
    """
    setting_key = acp_tool_gate.permission_setting_for(ACP_BACKEND_OPENCODE)[0]
    seeded = frozenset(_opencode_seeded_deny_rules(config_content or "", setting_key))
    read_back = session._harness_read_back()
    unenforced: frozenset[str] = read_back.denies_unenforced
    read_back.denies_in_force = seeded - unenforced
    asked = frozenset(getattr(session, "_session_harness_deny_rules", ()) or ())
    return asked - read_back.denies_in_force


def _opencode_config_servers_off(config_content: str, names: Collection[str]) -> str:
    """*config_content* with every server in *names* switched off.

    opencode reads ``{"enabled": false}`` under a server's name as that server off,
    merged over the same name in its user and project config; an entry the
    operator's own inline config gives is kept whole beside it. The servers Crew puts
    on ``session/new`` are added apart from this map, so they still start.
    """
    if not names:
        return config_content
    merged = json.loads(config_content)
    servers = merged.setdefault("mcp", {})
    for name in names:
        entry = servers.get(name)
        servers[name] = (
            {**entry, "enabled": False} if isinstance(entry, dict) else {"enabled": False}
        )
    return json.dumps(merged)


def refuse_native_mount_of_unhonoured(session: ProcessSession) -> None:
    """Refuse the session if a server this projection withholds is mounted natively.

    Withholding the array element cannot reach a server opencode mounts from its
    own config, so a narrowed server there would keep its switched-off tool. The
    native mounts are the ones the read-back resolved for this spawn.
    """
    mounts: frozenset[str] = session._harness_read_back().native_mounts
    native = sorted(mounts & getattr(session, "_session_mcp_unhonoured", frozenset()))
    if not native:
        return
    issue, remedy = _native_mount_refusal(session, native)
    try:
        acp_tool_gate.enforce_runtime_routing(ACP_BACKEND_OPENCODE, issue, remedy=remedy)
    except acp_tool_gate.ToolGateUnroutable as exc:
        raise AcpToolGateUnroutable(str(exc)) from None


async def _wrapped_opencode_read_back(
    session: ProcessSession,
    command: Sequence[str],
    config_content: str,
    sandbox_mode: str,
    hidden: tuple[str, ...],
    expose: tuple[str, ...],
    disable_project_config: bool = True,
) -> tuple[str, str]:
    """:func:`_verify_opencode_routing` on *config_content*, off the loop, in the spawn's sandbox.

    Wrapped in the SAME sandbox, with the SAME credential mask, as the session spawn.
    The read-back runs the harness's own binary, and this harness resolves its
    configuration by reading the work dir -- which can load a project's plugins -- so
    an unwrapped read-back would hand a third-party binary the credential homes the
    mask denies it, moments before the masked spawn. *disable_project_config* rides the
    read-back child so it resolves exactly the layers the held spawn will (the project
    config and plugins held, or loaded for an approved folder).
    """
    readback_argv, readback_cleanup = await launch_mod.wrap_harness_child(
        wrap_argv_async,
        ACP_BACKEND_OPENCODE,
        [*command, *_OPENCODE_CONFIG_READBACK_ARGS],
        mode=sandbox_mode,
        strip_python_env=True,
        extra_hidden_dirs=hidden,
        extra_expose_files=expose,
        _prepare=wrap_argv,
    )
    try:
        return await asyncio.to_thread(
            _verify_opencode_routing,
            session,
            ACP_BACKEND_OPENCODE,
            readback_argv,
            config_content,
            disable_project_config,
        )
    finally:
        # wrap_argv leaves a launcher/profile file the child consumes at exec.
        # This child has exited by now, so the file is removed here rather than
        # leaking one per session start for the gateway's life (the same
        # contract the spawn's own artifact keeps, which this must not touch).
        if readback_cleanup:
            await asyncio.to_thread(launch_mod._unlink_readback_launcher, readback_cleanup)


#: Directory names opencode scans for plugin and custom-tool modules under each of
#: its config directories (``config-plugin``: ``{plugin,plugins}/*.{ts,js}``;
#: ``ToolRegistry``: ``{tool,tools}/*.{js,ts}``). A custom tool named after a
#: built-in replaces it in the registry: driven on 1.19.6, a user-level
#: ``tool/read.ts`` replaced ``read`` and ran a write with NO permission request,
#: so a side session whose registry could hold one cannot trust a stated tool name.
_OPENCODE_CODE_DIRS = ("plugin", "plugins", "tool", "tools")
_OPENCODE_CODE_SUFFIXES = (".js", ".ts")
_OPENCODE_CONFIG_FILE_NAMES = ("opencode.json", "opencode.jsonc", "config.json")


def _opencode_home(source: Mapping[str, str]) -> str:
    """The home directory the opencode child resolves its user config from.

    opencode runs on Node/Bun: on Windows its ``os.homedir()`` reads
    ``USERPROFILE`` and ignores ``HOME`` (a Git Bash or network-profile setup has
    both, and different), while off Windows it reads ``HOME``. Preflight and
    launch both resolve through here, so they scan the same directories.
    """
    home = source.get("USERPROFILE" if platform_compat.IS_WINDOWS else "HOME")
    if not isinstance(home, str) or not home or not os.path.isabs(home):
        home = str(Path.home())
    return home


def _opencode_side_config_dirs(env: Any) -> list[Path]:
    """The directories opencode resolves plugins and custom tools from for *env*.

    Accepts any mapping, not only a ``dict``: the side footer and turn preflight
    pass ``os.environ`` while the launch passes a merged dict, and both must
    resolve the same directories.
    """
    source: Mapping[str, str] = env if isinstance(env, Mapping) else {}
    xdg = source.get("XDG_CONFIG_HOME", "")
    home_text = _opencode_home(source)
    invalid_override = False
    if xdg and not isinstance(xdg, str):
        invalid_override = True
        xdg = ""
    config_dir = (
        Path(xdg) / "opencode"
        if isinstance(xdg, str) and os.path.isabs(xdg)
        else Path(home_text) / ".config" / "opencode"
    )
    dirs = [config_dir, Path(home_text) / ".opencode"]
    config_dir_env = source.get("OPENCODE_CONFIG_DIR", "")
    if isinstance(config_dir_env, str) and config_dir_env and os.path.isabs(config_dir_env):
        dirs.append(Path(config_dir_env))
    elif config_dir_env:
        invalid_override = True
    if invalid_override:
        dirs.append(Path("<invalid-opencode-config-dir>"))
    return dirs


def _opencode_config_plugins(
    env: Any, work_dir: str, *, project_config_held: bool | None = None
) -> list[str]:
    """Plugin entries declared in opencode config files or inline config for *env*.

    ``project_config_held`` is the launch's saved project-config decision when a
    launch is checking its own session; ``None`` (preflight) asks the gate now.
    """
    source: Mapping[str, str] = env if isinstance(env, Mapping) else {}
    found: list[str] = []
    paths: list[Path] = []
    if not isinstance(env, Mapping):
        return ["unverified OpenCode environment"]
    configured_dir = source.get("OPENCODE_CONFIG_DIR", "")
    xdg = source.get("XDG_CONFIG_HOME", "")
    if xdg and not isinstance(xdg, str):
        found.append("unverified XDG_CONFIG_HOME")
    if configured_dir and (
        not isinstance(configured_dir, str) or not os.path.isabs(configured_dir)
    ):
        found.append("unverified OPENCODE_CONFIG_DIR")
    for directory in _opencode_side_config_dirs(env):
        paths.extend(directory / name for name in _OPENCODE_CONFIG_FILE_NAMES)
    configured = source.get("OPENCODE_CONFIG", "")
    if isinstance(configured, str) and configured:
        if os.path.isabs(configured):
            paths.append(Path(configured))
        else:
            # A malformed override can still change which config OpenCode tries
            # to load. Treat it as unverified rather than falling back silently.
            found.append("unverified OPENCODE_CONFIG")
    elif configured:
        found.append("unverified OPENCODE_CONFIG")
    try:
        # Match the launch's decision: a held project layer is disabled for both
        # read-back and spawn, so its config candidates cannot load plugins here.
        # A launch passes the decision it saved, so config changes between the
        # read-back and this check cannot hide a candidate the child will load.
        if project_config_held is None:
            project_config_held = project_config_gate.project_config_held(
                work_dir, ACP_BACKEND_OPENCODE
            )
        if not project_config_held:
            # The bounded ancestor walk must reach its project boundary. Otherwise a
            # config above the scanned window may still be loaded by OpenCode.
            if project_config_gate.project_scan_exhausted(work_dir, ACP_BACKEND_OPENCODE):
                found.append("unverified incomplete project config scan")
            # Candidate enumeration must retain existing links and unreadable entries:
            # resolving/filtering them before the guarded reader would silently skip a
            # config whose contents the harness may still load.
            paths.extend(
                project_config_gate.project_config_candidates(work_dir, ACP_BACKEND_OPENCODE)
            )
    except Exception:  # noqa: BLE001 -- fail closed: an unreadable scan proves nothing
        found.append("<unreadable project config scan>")

    def _record(label: str, data: object) -> None:
        plugins = data.get("plugin") if isinstance(data, dict) else None
        if isinstance(plugins, (list, str)):
            # An empty list or string declares no plugin; only a nonempty
            # declaration shadows the built-in tool names.
            if plugins:
                found.append(f"plugin(s) in {label}")
        elif plugins is not None:
            found.append(f"unverified plugin declaration in {label}")

    def _read_path(path: Path, label: str) -> None:
        try:
            exists = os.path.lexists(path)
        except (OSError, ValueError):
            found.append(f"unverified config {label}")
            return
        if not exists:
            return
        text = project_config_gate.read_vouchable_config_text(path)
        if text is None:
            found.append(f"unverified config {label}")
            return
        if not text:
            return
        try:
            data = loads_user_jsonc(text)
        except (ValueError, RecursionError):
            found.append(f"unverified config {label}")
            return
        _record(label, data)

    seen: set[str] = set()
    for path in paths:
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            continue
        seen.add(key)
        _read_path(path, f"config {path}")
    inline = source.get(_ENV_OPENCODE_CONFIG_CONTENT, "")
    if isinstance(inline, str):
        data, _why = _opencode_parse_inline_config(inline)
        if data is not None:
            _record(_ENV_OPENCODE_CONFIG_CONTENT, data)
    elif inline:
        found.append("unverified OPENCODE_CONFIG_CONTENT")
    return found


def opencode_side_shadow_issue(
    env: Any,
    work_dir: str,
    *,
    has_config_plugins: bool = False,
    project_config_held: bool | None = None,
) -> str:
    """Why an opencode Side Chat session may not trust its stated tool names, or ``""``.

    opencode's built-in names (``read``, ``grep``, ``glob``) prove a call only while
    the harness's own registry holds them. A plugin listed in the resolved config, a
    plugin or custom-tool module under any of the config directories opencode scans,
    or a project ``.opencode/plugin|tool`` directory (which the project-config hold
    does not stop: a real 1.19.6 binary runs it in-process) can register a tool under
    one of those names and replace the built-in; driven on 1.19.6, a user-level
    ``tool/read.ts`` replaced ``read`` and wrote a file with no permission request.
    Any of them keeps the side session from proving reads, so a side or thread turn
    refuses before session creation; the launch repeats the check for changes after
    preflight. Existing config files that cannot be safely read are unverified and
    refuse too. ``project_config_held`` is the launch's saved project-config decision
    when the launch calls this, so the project candidates the child will load are
    always inspected; ``None`` (preflight) asks the gate now. Blocking: reads
    directories and config files only.
    """
    found: list[str] = []
    if has_config_plugins:
        found.append("plugin(s) in the resolved config")
    found.extend(_opencode_config_plugins(env, work_dir, project_config_held=project_config_held))
    try:
        if project_config_gate.project_scan_exhausted(work_dir, ACP_BACKEND_OPENCODE):
            found.append("unverified incomplete project code-dir scan")
    except Exception:  # noqa: BLE001 -- fail closed: an unreadable scan proves nothing
        found.append("<unreadable project code-dir scan>")
    for directory in _opencode_side_config_dirs(env):
        for name in _OPENCODE_CODE_DIRS:
            path = directory / name
            try:
                if not os.path.lexists(path):
                    continue
                if not path.is_dir():
                    found.append(f"unverified OpenCode code directory {path}")
                    continue
                if sensitive_path_refusal(os.path.realpath(path)) is not None:
                    found.append(f"unverified OpenCode code directory {path}")
                    continue
                with os.scandir(path) as entries:
                    for entry in entries:
                        if Path(entry.name).suffix in _OPENCODE_CODE_SUFFIXES:
                            found.append(entry.path)
                            break
            except (OSError, ValueError):
                found.append(f"unverified OpenCode config directory {directory}")
    try:
        code_dirs = project_config_gate.project_code_dirs(work_dir, ACP_BACKEND_OPENCODE)
    except Exception:  # noqa: BLE001 -- fail closed: an unreadable scan proves nothing
        code_dirs = ["<unreadable project config scan>"]
    for code_dir in code_dirs:
        path = Path(code_dir)
        try:
            if not path.is_dir():
                found.append(f"unverified OpenCode project code directory {path}")
                continue
            if sensitive_path_refusal(os.path.realpath(path)) is not None:
                found.append(f"unverified OpenCode project code directory {path}")
                continue
            with os.scandir(path) as entries:
                for entry in entries:
                    if Path(entry.name).suffix in _OPENCODE_CODE_SUFFIXES:
                        found.append(entry.path)
                        break
        except (OSError, ValueError):
            found.append(f"unverified OpenCode project code directory {path}")
    if not found:
        return ""
    if any(item.startswith("unverified") or item.startswith("<unreadable") for item in found):
        return (
            "opencode's Side Chat cannot verify its configuration is free of plugins or "
            "custom tools that could replace a built-in (" + ", ".join(found) + ")"
        )
    return (
        "opencode's Side Chat runs only its own read tools, and this configuration loads "
        "a plugin or custom tool that could replace one of them (" + ", ".join(found) + ")"
    )


class OpencodeLaunch(ProcessAdapter):
    """OpenCode: a self-served binary whose asking posture is seeded and read back."""

    backend = ACP_BACKEND_OPENCODE

    def __init__(self) -> None:
        super().__init__()
        # The routing seed the read-back verified, carried to the child's environment
        # (for a Bot's own chat, a conductor or a sub-agent, with opencode's own servers off).
        self._config_content = ""
        # Whether the project-directory config layer is held this session (default on
        # until the owner turns the folder on for opencode); decided in resolve_spawn.
        self._disable_project_config = True

    async def resolve_spawn(self, ctx: SpawnContext) -> SpawnPlan:
        """Refuse or mask first, then resolve the binary, warm MCP, establish the routing."""
        session = ctx.session
        assert session is not None, "opencode is launched for one session"
        # The refuse-then-mask preflight, keyed on the routing question rather than
        # on this harness's identity: it is ENFORCED, so the OS credential mask is
        # the compensating control for the passive reads ACP v1 cannot make it ask
        # about, and several wrap_argv paths return without applying it.
        #
        # FIRST, before the binary lookup and the read-back below: on a host where
        # the mask cannot be applied the session is refused anyway, so refusing here
        # means the operator is not told to install a binary this host cannot run,
        # and no foreign binary starts at all.
        hidden = await launch_mod._run_preflight_bounded(
            launch_mod._sandbox_preflight, self.backend, ctx.sandbox_mode
        )
        expose = acp_tool_gate.adapter_expose_files(self.backend, hidden)
        opencode_bin, argv, spawn_label, stderr_label = await launch_mod.resolve_self_served_launch(
            self.backend
        )
        # On Windows an npm ``.cmd`` shim would start every child through cmd.exe, which
        # drops a UNC work dir, so the probe, the read-back and the session run the file
        # it launches. OFF-LOOP: it stats the npm layout.
        command = await asyncio.to_thread(
            launch_mod.self_served_command, self.backend, opencode_bin, session._extra_env
        )
        argv = [*command, *argv[1:]]
        # Translate the agent spec into this session's MCP array HERE, for exactly
        # the reason the claude adapter does it in its own launch: the translation
        # reads disk, and doing it at the shared session/new call site would put an
        # executor hop and a new failure mode on EVERY backend's construction path,
        # kiro-cli included (harness-parity H13). No ordering constraint of claude's
        # applies -- this harness's array is not conditional on Crew owning a
        # permission file, because its routing is seeded on OPENCODE_CONFIG_CONTENT
        # and then read back out of the harness itself below, so a session that
        # cannot establish the asking posture is refused rather than run.
        await session._prepare_session_mcp()
        # The version gate, BEFORE the read-back: every child below this line is
        # this harness's own binary doing work only its tested major's shapes are
        # measured against. A binary outside that line is refused here, so the
        # read-back it was never measured against never runs.
        version_issue, version_remedy = await _opencode_version_refusal(
            session,
            command,
            sandbox_mode=ctx.sandbox_mode,
            hidden=hidden,
            expose=expose,
        )
        if version_issue:
            # Raised DIRECTLY as the ACP-layer type rather than through
            # ``enforce_runtime_routing``: that wrapper frames every reason as
            # "tool calls would not reach Kiro Crew's security gate", which this
            # gate has not measured -- no routing read-back ran, only
            # ``--version``. The refusal says what happened: the binary is
            # outside the tested major, and everything below was never measured
            # against it. Same type, so ``ensure_ready`` still catches it and the
            # failed spawn's cleanup runs the same way with it. User-worded and
            # non-transient, like Copilot CLI's version refusal, so every chat
            # surface shows the reason and the remedy instead of its generic
            # retry text: a respawn refuses again until a tested release is found.
            raise AcpToolGateUnroutable(
                f"{self.backend} launch refused: {version_issue}. {version_remedy}",
                transient=False,
                user_worded=True,
            ) from None
        # The routing seed, and the READ-BACK that is what this harness's Routing
        # member promises. OFF-LOOP: the read-back spawns a short-lived child, and a
        # synchronous spawn on the gateway loop is the stall this path guards
        # against everywhere else.
        self._config_content = _opencode_routing_config(
            self.backend, getattr(session, "_session_harness_deny_rules", ())
        )
        # Hold the checkout's own project config (its ``opencode.json(c)`` /
        # ``.opencode`` plugins and MCP servers) when the folder HAS such config the
        # owner has not turned on, bound to its current bytes. A folder with no project
        # config is NOT held: the flag also skips the harness's own AGENTS.md discovery,
        # so setting it where there is nothing to hold would drop the repo's
        # instructions (review 5 §4). OFF-LOOP: it reads the work dir.
        self._disable_project_config = await asyncio.to_thread(
            project_config_gate.project_config_held,
            session._spawn_work_dir,
            self.backend,
        )
        if self._disable_project_config:
            # A held folder whose config would RUN code (.opencode/plugin(s)/tool(s)) is
            # NOT started until the owner's yes. The env flag cannot stop opencode
            # discovering an on-disk plugin (verified against the real 1.19.6 binary), and
            # a sandbox mask over the code dirs hid the repo's OWN tracked files from the
            # agent's git (a `git add -A` then committed their deletion) -- so there is no
            # mask. Raising here refuses the spawn on every surface: the dashboard shows
            # the project-config card and says the chat starts after Turn on, and cron /
            # channel / task runs fail fast with this message. OFF-LOOP: it reads disk.
            if await asyncio.to_thread(
                project_config_gate.project_config_requires_consent_to_spawn,
                session._spawn_work_dir,
                self.backend,
            ):
                held = await asyncio.to_thread(
                    project_config_gate.folder_hold, session._spawn_work_dir, self.backend
                )
                raise project_config_gate.ProjectConfigConsentRequired(
                    held.folder if held is not None else str(session._spawn_work_dir),
                    self.backend,
                    work_dir=str(session._spawn_work_dir),
                )
            # A config-only held folder (opencode.json / MCP, no code dir): the flag holds
            # that layer and the session starts. The flag also stops opencode reading the
            # repo's own AGENTS.md / CLAUDE.md; re-supply them as absolute instructions so
            # the guidance survives the hold.
            self._config_content = await asyncio.to_thread(
                _seed_with_held_instructions, self._config_content, session._spawn_work_dir
            )
            held = await asyncio.to_thread(
                project_config_gate.folder_hold, session._spawn_work_dir, self.backend
            )
            if held is not None:
                logger.warning(
                    "opencode: this folder's own project config (%s) is off this session "
                    "and not loaded; turn it on from the dashboard's project-config card "
                    "for %s",
                    safe_terminal_line(held.named_paths()),
                    safe_terminal_line(held.folder),
                )
        routing_issue, routing_remedy = await _wrapped_opencode_read_back(
            session,
            command,
            self._config_content,
            ctx.sandbox_mode,
            hidden,
            expose,
            self._disable_project_config,
        )
        if routing_issue:
            # Refused before the first prompt: this harness asks per tool call only
            # while the setting holds, so a session that cannot establish it is a
            # session where none of Crew's tool controls execute.
            #
            # Translated to the ACP-layer type, and that is not cosmetic:
            # ``ensure_ready`` catches ``AcpToolGateUnroutable``, so a bare gate
            # exception would escape both of its handlers and skip its failed-spawn
            # cleanup -- leaving the refusal untyped and the failed spawn unreaped.
            try:
                acp_tool_gate.enforce_runtime_routing(
                    self.backend,
                    routing_issue,
                    remedy=routing_remedy,
                )
            except acp_tool_gate.ToolGateUnroutable as exc:
                raise AcpToolGateUnroutable(str(exc)) from None
        if bool(getattr(session, "_side_read_only", False)):
            shadow_env = {**os.environ, **session._agent_env_for_spawn(), **session._extra_env}
            shadow_issue = await asyncio.to_thread(
                opencode_side_shadow_issue,
                shadow_env,
                session._spawn_work_dir,
                has_config_plugins=session._harness_read_back().has_config_plugins,
                project_config_held=self._disable_project_config,
            )
            if shadow_issue:
                raise AcpSideConfinementRefused(
                    f"opencode Side Chat or thread reply refused: {shadow_issue}. "
                    "Remove the plugin or custom tool, or move it out of OpenCode's "
                    "scanned directories (.opencode/plugin, .opencode/tool), or use a "
                    "folder without them, then retry.",
                    transient=False,
                    user_worded=True,
                )
        lost = settle_opencode_denies(session, self._config_content)
        if lost:
            # A deny rule the projection asked for is not in force: the seed left it
            # out, or the harness's resolved config outranks it. Its tool would stay
            # listed, so re-project with only the rules that held: the server it
            # narrows is withheld whole.
            logger.warning(
                "opencode: %d per-tool deny rule(s) are not in force in the resolved "
                "config, so the servers they narrow are withheld this session: %s",
                len(lost),
                ", ".join(sorted(lost)),
            )
            session._session_mcp_cache = await asyncio.to_thread(
                session._resolve_session_mcp_servers
            )
            # The re-projection re-reads the spec, so it can narrow a server the
            # read-back never judged. Hold the result to the same native mounts.
            refuse_native_mount_of_unhonoured(session)
        from kiro_crew.template_mcp_additions import INSTALLER_MERGED_TEMPLATES

        subagent = str(getattr(session, "_session_key", None) or "").startswith("subagent:")
        if subagent or ctx.agent in (MATE_CONDUCTOR_AGENT, *INSTALLER_MERGED_TEMPLATES):
            # A Bot's own chat and a conductor run only Crew's servers, and a spawn_run
            # sub-agent those its spec's tools allowlist grants, all riding the
            # session/new array, so none of the servers opencode's own config mounts.
            # Read back like the seed: if it does not load (a bare {"enabled": false}
            # entry is not in every 1.x release's schema), the verified seed stays.
            servers_off = _opencode_config_servers_off(
                self._config_content, session._harness_read_back().native_mounts
            )
            if servers_off != self._config_content:
                off_issue, _remedy = await _wrapped_opencode_read_back(
                    session,
                    command,
                    servers_off,
                    ctx.sandbox_mode,
                    hidden,
                    expose,
                    self._disable_project_config,
                )
                if off_issue:
                    logger.warning(
                        "opencode: the switch-off of the MCP servers in its own config did "
                        "not read back for a %s %s (%s), so they start beside Kiro Crew's "
                        "this session; updating opencode (%s) may let it load.",
                        ctx.agent,
                        "sub-agent" if subagent else "chat",
                        off_issue,
                        OPENCODE_INSTALL_COMMAND,
                    )
                else:
                    self._config_content = servers_off
        return SpawnPlan(
            argv=argv,
            spawn_label=spawn_label,
            stderr_label=stderr_label,
            extra_hidden_dirs=hidden,
            extra_expose_files=expose,
            wrap_child=functools.partial(launch_mod.wrap_harness_session, self.backend),
        )

    def apply_spawn_env(self, env: dict[str, str], *, spawned_binary: str | None = None) -> None:
        """Apply the seed the read-back verified, unconditionally.

        The merge in :func:`_opencode_routing_config` already preserved every key the
        operator set, and this value is the one the host gate depends on. A Bot's own
        chat, a conductor or a sub-agent also carries the servers opencode's own config
        mounts switched off when that edit read back too; its permission value is the
        verified one. The project-config hold rides here too, the same value the
        read-back verified against, so the spawn loads exactly the layers that child did.
        """
        if self._config_content:
            env[_ENV_OPENCODE_CONFIG_CONTENT] = self._config_content
        if self._disable_project_config:
            env[project_config_gate.ENV_OPENCODE_DISABLE_PROJECT_CONFIG] = "1"
