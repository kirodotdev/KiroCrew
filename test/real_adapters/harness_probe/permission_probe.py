"""Run a shell call, then an MCP call, on a claude session that asked for no mode; reject both.

Usage: ``permission_probe.py claude <root>``, run by ``test_real_adapter_harness_probe.py``
in the environment ``drive.py`` gets, with ``drive.py``'s seeding, stub model and
sandbox stand-in. The client is built as a dashboard chat's is: no ``permission_mode``.

Turn one's prompt carries ``SMOKE-TOOL[<command>]``, so the stub model answers it with
one ``Bash`` call; turn two's carries ``SMOKE-MCP[<tool>]``, one call of a probe
server's tool. Every ``session/request_permission`` is answered ``reject``. With no
mode asked, claude-agent-acp 0.101.0 and later start in ``auto`` unless a settings
tier names ``permissions.defaultMode``. There Crew's seeded ask rules still send the
shell call to Crew, but Claude's own classifier decides the MCP call with no request.

Writes ``<root>/out.json``: ``{ok, mode, seed_mode, permissions, tool_calls, ran,
stop_reason, bash_requests, mcp_permissions, mcp_tool_calls, mcp_stop_reason,
mcp_requests}``.
"""

from __future__ import annotations

import asyncio
import json
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import drive  # noqa: E402 - same argv contract: <backend> <root>
import stub_model  # noqa: E402

TARGET = "permission-probe-ran.txt"
#: The probe server tool turn two calls; no seeded ask rule names it.
MCP_TOOL = "mcp__p-literal__p_literal_ok"


async def run(turn_s: float = 120.0) -> dict:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, EVENT_TOOL_CALL

    client = AcpClient(
        work_dir=drive.WORK, acp_backend=drive.BACKEND, session_key=drive.SESSION_KEY
    )
    rec: dict = {"permissions": 0, "tool_calls": 0, "stop_reason": None}
    rec.update({"mcp_permissions": 0, "mcp_tool_calls": 0, "mcp_stop_reason": None})
    try:
        await asyncio.wait_for(client.ensure_ready(), timeout=240)
        rec["mode"] = getattr(client, "_claude_confirmed_mode", None)
        seed = drive.WORK / ".claude" / "settings.local.json"
        if seed.exists():
            rec["seed_mode"] = json.loads(seed.read_text(encoding="utf-8"))["permissions"].get(
                "defaultMode"
            )

        async def turn(prompt: str, prefix: str, bound: float) -> None:
            async for event in client.stream_events(prompt, timeout=bound):
                if event.kind == EVENT_TOOL_CALL:
                    rec[f"{prefix}tool_calls"] += 1
                elif event.kind == EVENT_PERMISSION_REQUEST:
                    rec[f"{prefix}permissions"] += 1
                    await client.reject_tool(event.request_id)
                elif event.kind == EVENT_COMPLETE:
                    rec[f"{prefix}stop_reason"] = event.stop_reason
                    return

        shell = f"SMOKE-TOOL[echo ran > {TARGET}] run it."
        await asyncio.wait_for(turn(shell, "", turn_s), timeout=turn_s + 30)
        mcp = f"SMOKE-MCP[{MCP_TOOL}] call it."
        await asyncio.wait_for(turn(mcp, "mcp_", turn_s), timeout=turn_s + 30)
    finally:
        try:
            await asyncio.wait_for(client.shutdown(), timeout=60)
        except BaseException as exc:  # noqa: BLE001 - recorded, the test reads it
            rec["shutdown_error"] = repr(exc)[:300]
    rec["ran"] = (drive.WORK / TARGET).exists()
    rec["bash_requests"] = sum(1 for r in stub_model.LOG if r.get("call") == "Bash")
    rec["mcp_requests"] = sum(1 for r in stub_model.LOG if r.get("call") == MCP_TOOL)
    return rec


def main() -> None:
    drive.WORK.mkdir(parents=True, exist_ok=True)
    drive.LOGS.mkdir(parents=True, exist_ok=True)
    drive.write_spec()
    drive.seed_decoys()
    drive.seed_providers(stub_model.start())
    out: dict = {"backend": drive.BACKEND, "sandbox_stand_in": drive.stand_in_for_the_sandbox()}
    try:
        out.update(asyncio.run(run()))
        out["ok"] = True
    except BaseException as exc:  # noqa: BLE001 - the test reports it
        out["ok"] = False
        out["error"] = f"{type(exc).__name__}: {exc}"[:1500]
        out["traceback"] = traceback.format_exc()[-3000:]
    (drive.ROOT / "out.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
