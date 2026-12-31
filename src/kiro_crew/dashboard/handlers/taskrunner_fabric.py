"""The MCP servers a task run's steps get, as ``POST /api/taskrunner`` names them.

Loaded only with the runtime fabric on. With it off ``mcp_servers`` in the body is ignored.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew import worker_mcp_selection as sel


class StepScope:
    """The servers one start request names; ``None`` for a request that names none."""

    def __init__(self, servers: list[str] | None) -> None:
        self._servers = servers

    def identity(self) -> tuple[Any, ...]:
        """Its part of the replay identity.

        Empty when none is named: the digest is then the one the switch's off side makes,
        so a retry across the switch is the same request.
        """
        return () if self._servers is None else (self._servers,)

    def start_arguments(self) -> dict[str, Any]:
        """What ``start_background`` gets beside the arguments of a run with no scope."""
        return {"mcp_servers": self._servers}

    def refusal(self, exc: BaseException) -> web.Response | None:
        """The answer to a start that *exc* ended over its servers, else ``None``."""
        from kiro_crew.agent import DerivedSpecStale

        if not isinstance(exc, DerivedSpecStale):
            return None
        text = f"{sel.STALE_TEXT}; nothing was started"
        return web.json_response({"error": text, "code": sel.STALE_CODE}, status=400)

    async def reply(self, source: str, execution: Any, agent: Any, run: Any) -> dict[str, Any]:
        """What the answer says of the servers that the steps of *run* get."""
        from kiro_crew.automated_mcp_scope import run_reply_keys, scopes_task_run

        if not scopes_task_run(source, self._servers):
            return {}
        cwd = None if run is None else run.work_dir
        return await run_reply_keys(execution, self._servers, agent=agent, cwd=cwd)


def step_scope(body: dict[str, Any]) -> tuple[StepScope | None, web.Response | None]:
    """The scope *body* names, or the refusal of one the run cannot have, as a spawn's is."""
    try:
        named = sel.parse(body.get("mcp_servers"))
    except sel.SelectionRefused as exc:
        refusal = {"error": str(exc), "code": exc.code}
        return None, web.json_response(refusal, status=400)
    return StepScope(None if named is None else list(named)), None


__all__ = ["StepScope", "step_scope"]
