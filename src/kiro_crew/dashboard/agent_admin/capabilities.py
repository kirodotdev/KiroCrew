"""The edition ``CapabilityManager`` routes: MCP, skill, agent-package and plugin list, install, uninstall and sync, and the MCP registry browse."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.agents import (
        _CAPABILITY_UNAVAILABLE,
        _MAX_CAPABILITY_PACKAGE_LEN,
        _VALID_CAPABILITY_PACKAGE_RE,
        DashboardState,
        SharedAgentHomeRefused,
        _capability_manager,
        _err500,
        _get_config_lock,
        _redact_external,
        _require_owner,
        _sel,
        clear_list_agents_cache,
        logger,
        read_bounded_json,
        rebuild_agent_spec,
    )


def _is_valid_capability_package(name: str) -> bool:
    """Return True if *name* is a well-formed, non-traversal package name.

    The structural twin of ``mcp._is_valid_mcp_name``, for the package-shaped ids
    the capability seam takes. Anchoring the first character to alphanumeric is
    what makes flag injection (``--force``, ``-o``) impossible, and ``..`` is
    rejected explicitly even though the charset would admit it.
    """
    if not name or len(name) > _MAX_CAPABILITY_PACKAGE_LEN:
        return False
    if ".." in name:  # reject path traversal even if it matches the charset
        return False
    return bool(_VALID_CAPABILITY_PACKAGE_RE.fullmatch(name))


def _audit_capability(operation: str, outcome: str, resource: str) -> None:
    """Emit a SEL line naming the package a capability mutation touched.

    ``sel_audit_middleware`` already logs every mutating request, but only with
    ``resources=request.path`` — it never reads the body. That records "an agent
    package was installed" and not WHICH one. Installing an agent package
    materializes new spawnable agent configs (persisted into ``config.json`` by
    ``_do_agents_sync`` and treated as the spawn allowlist by
    ``subagent._validate_agent``) plus new skills and prompt sources, so the
    package name is the one fact an incident responder needs. Mirrors
    ``mcp_discover``'s explicit per-outcome audit.
    """
    try:
        _sel().log_api_access(
            caller="dashboard",
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=f"capability:{resource}",
        )
    except Exception:  # audit must never change the outcome
        logger.debug("capability audit emit failed", exc_info=True)


async def api_capability_mcp_list(request: web.Request) -> web.Response:
    """GET /api/capability/mcp — list installed MCP servers (edition capability manager)."""
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    try:
        return web.json_response(await mgr.list_mcp())
    except Exception as exc:
        return _err500(exc)


async def api_capability_mcp_install(request: web.Request) -> web.Response:
    """POST /api/capability/mcp/install — install an MCP server via the capability manager."""
    denied = await _require_owner(request, "capability_mcp_install")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    # A non-string value (``{"server_id": 1}``) is a 400 like a missing one, not
    # an AttributeError -> 500; ``_mutate_agent_package`` guards the same way.
    server_id = body.get("server_id")
    server_id = server_id.strip() if isinstance(server_id, str) else ""
    if not server_id:
        return web.json_response({"error": "server_id required"}, status=400)
    # Check ownership and both registries before installing the package.
    # A refusal during spec sync would leave the package installed.
    from kiro_crew.dashboard.handlers.mcp import (  # noqa: E402 circular: mcp imports agents
        _agent_home_not_owned,
        _global_mcp_json,
        _kirocrew_mcp_json,
        _load_json_or_empty,
    )
    from kiro_crew.mcp_file_save import HalfSaved

    not_owned = await asyncio.to_thread(_agent_home_not_owned, server_id)
    if not_owned is not None:
        return not_owned
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    try:
        from kiro_crew.apps.dependencies import install_for_person

        await asyncio.to_thread(_load_json_or_empty, _global_mcp_json())
        await asyncio.to_thread(_load_json_or_empty, _kirocrew_mcp_json())
        res = await install_for_person(mgr, "mcp", server_id)
        if not res.ok:
            return web.json_response({"error": (res.message or "install failed")[:500]}, status=500)
        from kiro_crew.dashboard.handlers.mcp import (  # noqa: E402 circular: mcp imports agents
            _get_mcp_lock,
            _mark_live_sessions,
            _offload_config_write,
            _sync_mcp_to_agent,
        )

        async with _get_mcp_lock(), _get_config_lock():
            # Off the loop: _sync_mcp_to_agent acquires bridges' synchronous
            # _mcp_lock and does a full RMW of kirocrew.json. If a concurrent app
            # registration holds that lock, a direct call would block the gateway
            # loop until it releases. Every other caller offloads — match it.
            try:
                await _offload_config_write(_sync_mcp_to_agent, server_id, True)
            except SharedAgentHomeRefused:
                # Reached only when ownership flipped DURING the package call
                # above: the preflight ran before it. Answered as the refusal it
                # is, like every other write failure on this path.
                from kiro_crew.dashboard.handlers.mcp import (  # noqa: E402 circular
                    _agent_home_not_owned_response,
                )

                return _agent_home_not_owned_response(server_id)
        _mark_live_sessions(request)
        state: DashboardState = request.app["state"]
        from kiro_crew.dashboard import agent_folders

        await agent_folders.announce_written(state)
        return web.json_response({"ok": True, "server_id": server_id})
    except HalfSaved:
        raise
    except Exception as exc:
        return _err500(exc)


async def api_capability_mcp_uninstall(request: web.Request) -> web.Response:
    """POST /api/capability/mcp/uninstall — uninstall an MCP server via the capability manager."""
    denied = await _require_owner(request, "capability_mcp_uninstall")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    # A non-string value (``{"server_id": 1}``) is a 400 like a missing one, not
    # an AttributeError -> 500; ``_mutate_agent_package`` guards the same way.
    server_id = body.get("server_id")
    server_id = server_id.strip() if isinstance(server_id, str) else ""
    if not server_id:
        return web.json_response({"error": "server_id required"}, status=400)
    # Ownership BEFORE the first mutation: the package manager runs ahead of
    # the spec write, so a refusal reached only at the write leaves the
    # package uninstalled while the spec still mounts it.
    from kiro_crew.dashboard.handlers.mcp import (  # noqa: E402 circular: mcp imports agents
        _agent_home_not_owned,
        _app_owned_server_refusal,
        _builtin_server_refusal,
    )

    # Kiro Crew's own servers are never uninstalled, and an app's server only
    # goes with its app: the rebuild would write it back.
    builtin = await _builtin_server_refusal(server_id)
    if builtin is not None:
        return builtin
    app_owned = await _app_owned_server_refusal(server_id)
    if app_owned is not None:
        return app_owned

    not_owned = await asyncio.to_thread(_agent_home_not_owned, server_id)
    if not_owned is not None:
        return not_owned
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    try:
        from kiro_crew.apps.dependencies import uninstall_for_person

        res = await uninstall_for_person(mgr, "mcp", server_id)
        if not res.ok:
            return web.json_response(
                {"error": (res.message or "uninstall failed")[:500]}, status=500
            )
        from kiro_crew.dashboard.handlers.mcp import (  # noqa: E402 circular: mcp imports agents
            _mark_live_sessions,
            _sync_mcp_to_agent,
        )

        async with _get_config_lock():
            # Off the loop for the same reason as install: the synchronous
            # _mcp_lock RMW must not block the gateway if app registration holds it.
            try:
                await asyncio.to_thread(lambda: _sync_mcp_to_agent(server_id, False, remove=True))
            except SharedAgentHomeRefused:
                # Reached only when ownership flipped DURING the package call
                # above: the preflight ran before it. Answered as the refusal it
                # is, like every other write failure on this path.
                from kiro_crew.dashboard.handlers.mcp import (  # noqa: E402 circular
                    _agent_home_not_owned_response,
                )

                return _agent_home_not_owned_response(server_id)
        _mark_live_sessions(request)
        state: DashboardState = request.app["state"]
        from kiro_crew.dashboard import agent_folders

        await agent_folders.announce_written(state)
        return web.json_response({"ok": True, "server_id": server_id})
    except Exception as exc:
        return _err500(exc)


async def api_capability_skills_list(request: web.Request) -> web.Response:
    """GET /api/capability/skills — list installed skill packages (edition capability manager)."""
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    try:
        return web.json_response(await mgr.list_skills())
    except Exception as exc:
        return _err500(exc)


async def api_capability_skills_install(request: web.Request) -> web.Response:
    """POST /api/capability/skills/install — install a skill package.

    Takes only ``package``; any version/source resolution is owned by the
    edition's capability manager (no Amazon-internal version-set field is
    exposed on the public API).
    """
    denied = await _require_owner(request, "capability_skills_install")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    # A non-string value (``{"package": []}``) is a 400 like a missing one, not
    # an AttributeError -> 500; ``_mutate_agent_package`` guards the same way.
    package = body.get("package")
    package = package.strip() if isinstance(package, str) else ""
    if not package:
        return web.json_response({"error": "package required"}, status=400)
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    try:
        from kiro_crew.apps.dependencies import install_for_person

        res = await install_for_person(mgr, "skills", package)
        if not res.ok:
            return web.json_response({"error": (res.message or "install failed")[:500]}, status=500)
        # Regenerate agent config to pick up new skill paths, and REPORT whether
        # it landed. rebuild_agent_spec does filesystem-heavy config rebuilding —
        # offload it so it never blocks the asyncio event loop (chat/heartbeat)
        # under a slow FS. The package install above already landed and survives a
        # declined rebuild (the shared-home guard refuses on a non-default data
        # home), so a False verdict is not an error — the response says the package
        # installed but the agent spec may still carry the previous skill paths.
        spec_rewritten = await asyncio.to_thread(rebuild_agent_spec, "skill install")
        state: DashboardState = request.app["state"]
        from kiro_crew.dashboard import agent_folders

        await agent_folders.announce_written(state)
        return web.json_response(
            {"ok": True, "package": package, "agent_spec_rewritten": spec_rewritten}
        )
    except Exception as exc:
        return _err500(exc)


async def api_capability_skills_uninstall(request: web.Request) -> web.Response:
    """POST /api/capability/skills/uninstall — uninstall a skill package."""
    denied = await _require_owner(request, "capability_skills_uninstall")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    # A non-string value (``{"package": []}``) is a 400 like a missing one, not
    # an AttributeError -> 500; ``_mutate_agent_package`` guards the same way.
    package = body.get("package")
    package = package.strip() if isinstance(package, str) else ""
    if not package:
        return web.json_response({"error": "package required"}, status=400)
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    try:
        from kiro_crew.apps.dependencies import uninstall_for_person

        res = await uninstall_for_person(mgr, "skills", package)
        if not res.ok:
            return web.json_response(
                {"error": (res.message or "uninstall failed")[:500]}, status=500
            )
        # Rebuild the agent config to drop the removed skill paths, and REPORT
        # whether it landed. The uninstall above already landed and survives a
        # declined rebuild, so a False verdict is not an error: the response says
        # the package was removed but the agent spec may still mount it.
        spec_rewritten = await asyncio.to_thread(rebuild_agent_spec, "skill uninstall")
        state: DashboardState = request.app["state"]
        from kiro_crew.dashboard import agent_folders

        await agent_folders.announce_written(state)
        return web.json_response(
            {"ok": True, "package": package, "agent_spec_rewritten": spec_rewritten}
        )
    except Exception as exc:
        return _err500(exc)


async def _mutate_agent_package(request: web.Request, *, install: bool) -> web.Response:
    """Shared body for the agent-package install/uninstall handlers.

    The two differ only in which seam op they call and the failure noun, and both
    must rebuild the agent config afterwards: an agent package carries agents plus
    its own skills and prompt sources, so the on-disk catalog and the generated
    agent config are both stale until ``rebuild_agent_spec()`` re-runs. Its verdict
    rides back on the response as ``agent_spec_rewritten`` so the dashboard can say
    the package landed but the spec may not have moved (a shared-home guard on a
    non-default data home declines the write).

    Mirrors the guards ``mcp_discover.api_mcp_discover_install`` applies to the
    same seam: an allowlist on the name BEFORE it leaves core, ``_redact_external``
    on the manager's message, and an explicit SEL line naming the package.
    """
    denied = await _require_owner(
        request, f"capability_agent_{'install' if install else 'uninstall'}"
    )
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    # A body that is valid JSON but not an object (or carries a non-string
    # ``package``) must be a 400, not an unhandled AttributeError -> 500.
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be an object", "code": "body_not_object"}, status=400
        )
    package = body.get("package")
    if not isinstance(package, str):
        return web.json_response({"error": "package required"}, status=400)
    package = package.strip()
    if not package:
        return web.json_response({"error": "package required"}, status=400)
    # The name crosses into the edition manager verbatim, and that manager owns
    # its own invocation grammar — so bound it here rather than trusting every
    # edition to reject a traversal or a shell metacharacter. Same allowlist the
    # MCP mutation endpoints use.
    if not _is_valid_capability_package(package):
        return web.json_response({"error": f"Invalid package name '{package[:64]}'"}, status=400)
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    verb = "install" if install else "uninstall"
    try:
        res = await (mgr.install_agent(package) if install else mgr.uninstall_agent(package))
        if not res.ok:
            _audit_capability(f"capability_agent_{verb}", "error", package)
            # The message is edition subprocess output in all but name: it can
            # echo a registry URL with an embedded token, so it is redacted (both
            # scans) and then length-bounded before reaching the dashboard.
            message = _redact_external(res.message or f"{verb} failed")[:500]
            return web.json_response({"error": message}, status=500)
        # Filesystem-heavy config rebuild — offload so it never blocks the asyncio
        # event loop (chat turn + liveness heartbeat) on a slow FS. REPORT whether
        # it landed: the package op above already landed and survives a declined
        # rebuild (the shared-home guard refuses on a non-default data home), so a
        # False verdict is not an error — the response says the package was
        # installed/removed but the agent spec may still carry the previous shape.
        spec_rewritten = await asyncio.to_thread(rebuild_agent_spec, f"agent {verb}")
        # list_agents() caches on a (count, newest-mtime-ns) signature, so a
        # mutation landing inside one mtime tick would otherwise serve a stale
        # catalog until some unrelated write bumped the signature. Cleared
        # regardless of the spec verdict: the on-disk package catalog changed even
        # when the shared-home guard declined to rewrite the generated spec.
        clear_list_agents_cache()
        state: DashboardState = request.app["state"]
        from kiro_crew.dashboard import agent_folders

        await agent_folders.announce_written(state)
        _audit_capability(f"capability_agent_{verb}", "ok", package)
        return web.json_response(
            {"ok": True, "package": package, "agent_spec_rewritten": spec_rewritten}
        )
    except Exception as exc:
        return _err500(exc)


async def api_capability_agents_install(request: web.Request) -> web.Response:
    """POST /api/capability/agents/install — install an agent package."""
    return await _mutate_agent_package(request, install=True)


async def api_capability_agents_uninstall(request: web.Request) -> web.Response:
    """POST /api/capability/agents/uninstall — uninstall an agent package."""
    return await _mutate_agent_package(request, install=False)


async def api_capability_plugins_list(request: web.Request) -> web.Response:
    """GET /api/capability/plugins — installed plugin packages + the drift set.

    Returns the installed rows AND ``out_of_sync`` in one response: the dashboard
    renders them together (a list plus a "reconcile N packages" affordance), and
    splitting them would mean two polls that can disagree mid-install.

    The two reads are independent, so they run CONCURRENTLY rather than in
    sequence. Each carries its own ``CAPABILITY_READ_TIMEOUT`` bound, and that
    bound is sized tight precisely because the dashboard POLLS the list endpoints
    — awaiting them one after the other would let a single request pend for twice
    the designed budget and accumulate pending gateway tasks per poll, which is
    the wedge class the bound exists to prevent. Gathering caps the endpoint at
    one read bound and halves its latency.
    """
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    try:
        plugins, out_of_sync = await asyncio.gather(mgr.list_plugins(), mgr.plugins_out_of_sync())
        return web.json_response({"plugins": plugins, "out_of_sync": out_of_sync})
    except Exception as exc:
        return _err500(exc)


async def api_capability_plugins_sync(request: web.Request) -> web.Response:
    """POST /api/capability/plugins/sync — reconcile plugins with agent packages."""
    denied = await _require_owner(request, "capability_plugins_sync")
    if denied is not None:
        return denied
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    try:
        res = await mgr.sync_plugins()
        if not res.ok:
            _audit_capability("capability_plugins_sync", "error", "*")
            message = _redact_external(res.message or "sync failed")[:500]
            return web.json_response({"error": message}, status=500)
        state: DashboardState = request.app["state"]
        from kiro_crew.dashboard import agent_folders

        await agent_folders.announce_written(state)
        _audit_capability("capability_plugins_sync", "ok", "*")
        # Redacted AND length-bounded on the success path too: this message names
        # what was reconciled and can carry edition subprocess output, so it gets
        # the same treatment as the failure path rather than passing through raw.
        return web.json_response({"ok": True, "message": _redact_external(res.message or "")[:500]})
    except Exception as exc:
        return _err500(exc)


async def api_capability_agents_list(request: web.Request) -> web.Response:
    """GET /api/capability/agents — list installed agent packages (edition capability manager)."""
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    try:
        return web.json_response(await mgr.list_agents())
    except Exception as exc:
        return _err500(exc)


async def api_capability_mcp_registry(request: web.Request) -> web.Response:
    """GET /api/capability/mcp/registry — browse available MCP servers from the registry.

    The capability manager owns registry-output parsing and returns entries
    directly (conventional keys: id, installed, title, tier, description); the
    core passes them through verbatim.
    """
    mgr = _capability_manager()
    if not mgr.available():
        return web.json_response({"error": _CAPABILITY_UNAVAILABLE}, status=503)
    try:
        return web.json_response({"servers": await mgr.registry()})
    except Exception as exc:
        return _err500(exc)
