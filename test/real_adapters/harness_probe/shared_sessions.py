"""Two Crew sessions on ONE harness process, each mounting a server of the SAME name.

Usage: ``shared_sessions.py <backend> <root>``, run by ``test/test_real_adapter_harness_probe.py``
in the same throwaway environment ``drive.py`` gets, against the loopback stub model.

Runs as a gateway with the runtime fabric on places such sessions: one ``AcpRuntime``,
two ``create_session`` calls. Session ``a`` and session ``b`` run two agents whose specs
each declare a server called ``note``, with a log directory and an environment of its own.
Then, in order:

1. each session calls ``note``'s tool, one after the other, then both at once;
2. session ``b`` is closed with the harness's own teardown, and ``a`` calls again;
3. ``b`` is restored on the same process and calls again;
4. both specs also declare ``twin``, the very same launch in each. ``a`` calls it and the
   call is held; a third session opens meanwhile, and its own ``twin`` must have started
   by the time ``session/new`` answers. Then the call is let go.

Writes ``<root>/out.json``: the calls each ``note`` process answered, how each turn ended,
whether ``b``'s record came back, and how many ``twin`` processes had started when the
third session opened. A harness that kept one server per name, lost a neighbour at a
close, or made a start wait for a neighbour's call, shows here.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import drive  # noqa: E402 - same argv contract: <backend> <root>
import stub_model  # noqa: E402

os.environ["KIROCREW_RUNTIME_FABRIC"] = "1"  # flake-ok: a driver process of its own
#: dsh reads its key from its environment here; its endpoint is the stub's, set below.
os.environ.setdefault("DEEPSEEK_API_KEY", "stub-key-not-a-credential")  # flake-ok: ditto

BACKEND = drive.BACKEND
SESSIONS = ("a", "b")
#: The session opened while ``a``'s call to ``twin`` is held.
THIRD = "dashboard:chat-3-1790000000"
TURN_S = 120.0
#: How long the third session may take to open.
START_S = 240.0
#: The held turn outlasts its own call's arrival, that opening, and the call's end.
HELD_S = TURN_S + START_S + TURN_S
#: The tool of the ``note`` server. claude lists no MCP tool before its tool search, so
#: the stub model calls that one by its full name; elsewhere it finds the listed name.
TOOL = "mcp__note__note_ok" if BACKEND == "claude" else "note_ok"


#: ``twin``'s call returns once this file exists.
RELEASE = drive.ROOT / "release-twin"


def agent_of(name: str) -> str:
    return f"probe-{name}"


def key_of(name: str) -> str:
    return f"dashboard:chat-{SESSIONS.index(name) + 1}-1790000000"


def write_agents() -> None:
    agents = drive.HOME / ".kiro" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    for name in SESSIONS:
        logs = drive.LOGS / name
        logs.mkdir(parents=True, exist_ok=True)
        server = {
            "command": drive.PY,
            "args": [str(drive.PROBE), "note", str(logs)],
            "env": {"PROBE_TOKEN": drive.PLACEHOLDER, "PROBE_OWNER": name},
        }
        twin = {
            "command": drive.PY,
            "args": [str(drive.PROBE), "twin", str(drive.LOGS)],
            "env": {"PROBE_TOKEN": drive.PLACEHOLDER, "PROBE_HOLD": str(RELEASE)},
        }
        spec = {
            "name": agent_of(name),
            "description": "shared session probe",
            "prompt": "probe",
            "mcpServers": {"note": server, "twin": twin},
            "tools": ["*"],
            "allowedTools": [],
            "includeMcpJson": False,
        }
        (agents / f"{agent_of(name)}.json").write_text(json.dumps(spec), encoding="utf-8")


def calls(name: str) -> int:
    """How many ``tools/call`` requests session *name*'s own server answered."""
    log = drive.LOGS / name / "note.jsonl"
    if not log.exists():
        return 0
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return sum(1 for row in rows if row.get("method") == "tools/call")


def twin_starts() -> int:
    log = drive.LOGS / "twin.jsonl"
    text = log.read_text(encoding="utf-8") if log.exists() else ""
    return sum(1 for line in text.splitlines() if json.loads(line)["ev"] == "start")


def twin_called() -> bool:
    log = drive.LOGS / "twin.jsonl"
    return log.exists() and '"tools/call"' in log.read_text(encoding="utf-8")


async def turn(handle, tool: str = TOOL, secs: float = TURN_S) -> str:
    """One prompt whose scripted reply calls *tool*, the session's ``note`` tool by
    default, bounded by *secs*; its stop reason."""
    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST

    stop = ""

    async def run() -> None:
        nonlocal stop
        async for event in handle.prompt(
            f"SMOKE-MCP[{tool}] call it.",
            timeout=secs,  # flake-ok: bounds a harness turn, not a test wait
        ):
            if event.kind == EVENT_PERMISSION_REQUEST:
                await handle.approve_tool(event.request_id)
            elif event.kind == EVENT_COMPLETE:
                stop = event.stop_reason

    await asyncio.wait_for(run(), timeout=secs + 30)
    return stop


async def run_sessions() -> dict:
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

    rec: dict = {"seen": []}

    def note(step: str, **more) -> None:
        rec["seen"].append({"step": step, "a": calls("a"), "b": calls("b"), **more})

    rt = AcpRuntime(work_dir=drive.WORK, acp_backend=BACKEND, agent=agent_of("a"))
    try:
        await asyncio.wait_for(rt.spawn(), timeout=240)
        rec["agent_version"] = rt._harness.chat_sharing_version(rt.agent_version)
        handles = {}
        for name in SESSIONS:
            handles[name] = await asyncio.wait_for(
                rt.create_session(agent=agent_of(name), cwd=drive.WORK, session_key=key_of(name)),
                timeout=240,
            )
        for name in SESSIONS:
            note(f"{name} calls", stop=await turn(handles[name]))
        note("both call", stop=await asyncio.gather(*(turn(handles[n]) for n in SESSIONS)))
        sid = handles["b"].session_id
        # What a shared chat's own close sends.
        await asyncio.wait_for(rt.terminate_session(sid), timeout=TURN_S)
        note("a calls after b closed", stop=await turn(handles["a"]))
        restored = await asyncio.wait_for(
            rt.load_session("", sid, cwd=drive.WORK, agent=agent_of("b"), session_key=key_of("b")),
            timeout=240,
        )
        rec["restored_same_id"] = restored.session_id == sid
        note("b calls after its restore", stop=await turn(restored))
        held = asyncio.ensure_future(turn(handles["a"], TOOL.replace("note", "twin"), HELD_S))
        await async_wait_until(twin_called, timeout=FALLBACK_TIMEOUT_SECS)
        before = twin_starts()
        await asyncio.wait_for(
            rt.create_session(agent=agent_of("b"), cwd=drive.WORK, session_key=THIRD),
            timeout=START_S,
        )
        rec["twins_started_by_the_answer"] = twin_starts() - before
        rec["held_when_answered"] = not held.done()
        RELEASE.touch()
        rec["held_stop"] = await held
    finally:
        await asyncio.wait_for(rt.kill(expected=True, reason="probe done"), timeout=TURN_S)
    return rec


def main() -> None:
    drive.WORK.mkdir(parents=True, exist_ok=True)
    write_agents()
    drive.seed_decoys()
    port = stub_model.start()
    drive.seed_providers(port)
    os.environ["DEEPSEEK_BASE_URL"] = f"http://127.0.0.1:{port}"  # flake-ok: driver process
    out: dict = {"backend": BACKEND, "sandbox_stand_in": drive.stand_in_for_the_sandbox()}
    try:
        out.update(asyncio.run(run_sessions()))
        out["ok"] = True
    except BaseException as exc:  # noqa: BLE001 - the test reports it
        out["ok"] = False
        out["error"] = f"{type(exc).__name__}: {exc}"[:1500]
        out["traceback"] = traceback.format_exc()[-3000:]
    out["model_calls"] = [r["call"] for r in stub_model.LOG if r.get("call")]
    (drive.ROOT / "out.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
