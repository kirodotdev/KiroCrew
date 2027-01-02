"""The opencode 2.x routing read-back: its two children, and the judge over them.

Moved whole from :mod:`kiro_crew.acp.harness.opencode`, which imports these names back,
so that module stays the import path its callers use. The helpers and seams this code
shares with the 1.x read-back are read from that module at call time, so a patch there
reaches them here too.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Collection, Sequence

from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.harness.base import ProcessSession
from kiro_crew.agent_sdk.backends import ACP_BACKEND_OPENCODE

_OPENCODE_V2_READBACKS = (("debug", "agents", "--standalone"), ("debug", "config", "--standalone"))


def _verify_opencode_v2_routing(
    session: ProcessSession,
    argvs: tuple[list[str], list[str]],
    config_content: str,
    crew_servers: Collection[str],
    disable_project_config: bool = True,
) -> tuple[str, str]:
    """The 2.x read-back: resolve agents and sources, then judge them.

    Both children get the read-back environment, and neither ever sees a launch
    stamp: ``debug agents`` starts the configured MCP servers, and the stamps are
    written only at spawn. Records what the guard found on the session's read-back.
    Blocking; callers run it off the loop.
    """
    from kiro_crew.acp.harness import opencode as oc
    from kiro_crew.acp.harness.opencode_v2 import judge_opencode_v2

    env = oc._opencode_readback_env(session, config_content, disable_project_config)
    env["OPENCODE_DB"] = _opencode_v2_db(env)
    stdouts = []
    for argv in argvs:
        completed, failure = oc._run_opencode_readback(session, argv, env)
        if completed is None:
            return failure, oc._opencode_readback_remedy()
        stdouts.append(completed.stdout)
    deny_rules = tuple(getattr(session, "_session_harness_deny_rules", ()) or ())
    verdict = judge_opencode_v2(
        stdouts[0],
        stdouts[1],
        json.loads(config_content),
        crew_servers,
        deny_rules,
        unreadable_remedy=oc._opencode_readback_remedy(),
    )
    if verdict.issue:
        return verdict.issue, verdict.remedy
    mounted = {**verdict.native_entries, **{name: {} for name in crew_servers}}
    config_servers, servers_issue = oc._opencode_config_mcp_server_names({"mcp": mounted})
    if servers_issue:
        return servers_issue, oc._opencode_config_mcp_servers_remedy()
    read_back = session._harness_read_back()
    read_back.config_mcp_servers = config_servers
    read_back.config_model = verdict.config_model
    read_back.denies_unenforced = verdict.denies_unenforced
    read_back.native_mounts = verdict.native_mounts
    read_back.crew_mounts = verdict.crew_mounts
    lost = frozenset(deny_rules) & verdict.denies_unenforced
    native = oc._opencode_native_servers_holding({"mcp": verdict.native_entries}, lost)
    unhonoured: frozenset[str] = getattr(session, "_session_mcp_unhonoured", frozenset())
    native = sorted(set(native) | (verdict.native_mounts & unhonoured))
    if native:
        return oc._native_mount_refusal(session, native)
    return "", ""


async def _wrapped_opencode_v2_read_back(
    session: ProcessSession,
    command: Sequence[str],
    config_content: str,
    crew_servers: Collection[str],
    sandbox_mode: str,
    hidden: tuple[str, ...],
    expose: tuple[str, ...],
    disable_project_config: bool = True,
) -> tuple[str, str]:
    """:func:`_verify_opencode_v2_routing`, off the loop, each child in the spawn's sandbox."""
    from kiro_crew.acp.harness import opencode as oc

    wrapped: list[list[str]] = []
    cleanups: list[str] = []
    try:
        for args in _OPENCODE_V2_READBACKS:
            argv, cleanup = await launch_mod.wrap_harness_child(
                oc.wrap_argv_async,
                ACP_BACKEND_OPENCODE,
                [*command, *args],
                mode=sandbox_mode,
                strip_python_env=True,
                extra_hidden_dirs=hidden,
                extra_expose_files=expose,
                _prepare=oc.wrap_argv,
            )
            wrapped.append(argv)
            if cleanup:
                cleanups.append(cleanup)
        return await asyncio.to_thread(
            _verify_opencode_v2_routing,
            session,
            (wrapped[0], wrapped[1]),
            config_content,
            crew_servers,
            disable_project_config,
        )
    finally:
        for cleanup in cleanups:
            await asyncio.to_thread(launch_mod._unlink_readback_launcher, cleanup)


def _opencode_v2_db(env: dict[str, str]) -> str:
    """The 2.x session database beside 1.x's, for the read-back children and the spawn."""
    if env.get("OPENCODE_DB") == ":memory:":
        return ":memory:"
    data = env.get("XDG_DATA_HOME") or os.path.join(
        env.get("HOME") or os.path.expanduser("~"), ".local", "share"
    )
    return os.path.join(data, "opencode", "opencode-v2.db")
