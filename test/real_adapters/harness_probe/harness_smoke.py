"""Drive ONE harness through a short Zed-style scenario set, through Crew's own ACP code.

Usage: ``harness_smoke.py <backend> <root>``, run by ``test/test_real_adapter_harness_probe.py``
in the same throwaway environment ``drive.py`` gets (``HOME``, ``KIROCREW_HOME``,
``XDG_*`` and ``TMPDIR`` under *root*), against the same loopback stub model and
placeholder keys. It reuses ``drive.py``'s seeding, so the harness sees the
configuration the probe measured.

The scenarios, in order, on one session and then a resumed one:

=================  ==========================================================
``turn``           a text prompt ends ``end_turn`` with the stub's reply
``tool_call``      the model calls the harness's shell tool; an approval is
                   granted; the command ran and the turn ends ``end_turn``
``permission``     the same call is asked through ``session/request_permission``
                   and DENIED; the command did not run and the turn ends
``cancel``         a long command is approved, ``session/cancel`` is sent while
                   it runs, and the turn ends ``cancelled``
``resume``         the session is closed, a new process restores it by id, and a
                   prompt there ends ``end_turn`` with the earlier prompt's tag
                   in the history the model is sent
``close``          the restored session's process, which must have started, has
                   exited and been reaped once ``shutdown`` returns
=================  ==========================================================

A harness the test runs with ``PROBE_NO_TURN=1`` (its default model cannot be
pointed at the stub; ``_NO_TURN`` in ``test_real_adapter_harness_probe.py``) runs
only ``resume`` without its history check, and ``close``; the others are recorded
as ``skipped`` with the reason.

Writes ``<root>/out.json``: ``{backend, agent_version, scenarios: {name: {status,
detail}}}``, ``status`` one of ``pass``, ``fail``, ``skipped``. A scenario never
stops the ones after it unless the session it needs is gone.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import drive  # noqa: E402 - same argv contract: <backend> <root>
import stub_model  # noqa: E402

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until  # noqa: E402

BACKEND = drive.BACKEND
ROOT = drive.ROOT
WORK = drive.WORK
#: This harness's session runs against the stub but its turn cannot (set by the test).
NO_TURN = os.environ.get("PROBE_NO_TURN") == "1"
SCENARIOS = ("turn", "tool_call", "permission", "cancel", "resume", "close")
TURN_S = float(os.environ.get("SMOKE_TURN_S", "120"))
#: The cancel scenario's command: publish that it started, then stay alive until cancel.
#: It is not a bare ``sleep`` because Claude Code refuses a standalone long sleep.
STARTED_FILE = "smoke-started.txt"
LONG_COMMAND = f"touch {STARTED_FILE} && python3 -c 'import time; time.sleep(60)'"
#: The mode every session asks for: the ask-first one, so a shell call reaches
#: ``session/request_permission``. Only the claude client reads it; with none,
#: claude starts in whatever mode its own settings name.
PERMISSION_MODE = "default"


class _Ids:
    n = 0

    @classmethod
    def next(cls) -> str:
        cls.n += 1
        return f"SMOKE-ID-{cls.n}"


async def _turn(
    client,
    prompt: str,
    *,
    on_permission: str,
    cancel_started: Path | None = None,
) -> dict:
    """One prompt through ``stream_events``, the reader the dashboard uses, with each
    permission request answered per *on_permission* (``allow`` / ``deny``).

    With *cancel_started*, ``session/cancel`` goes out only after the command creates
    that path, whether the harness asks permission or starts from its tool-call frame."""
    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        EVENT_TEXT_CHUNK,
        EVENT_TOOL_CALL,
    )

    seen: dict = {"text": "", "tool_calls": 0, "permissions": 0, "stop_reason": None}
    cancel_task: asyncio.Task | None = None
    cancel_wait_started_at: list[float] = []
    cancelled_at: list[float] = []

    async def cancel_when_started(started_path: Path):
        cancel_wait_started_at.append(time.monotonic())
        try:
            await async_wait_until(
                started_path.exists,
                timeout=FALLBACK_TIMEOUT_SECS,
                describe=lambda: f"{started_path} was never created",
            )
        except AssertionError:
            seen["started"] = False
            seen["cancel_wait_s"] = round(time.monotonic() - cancel_wait_started_at[0], 2)
            return
        seen["started"] = True
        seen["cancel_wait_s"] = round(time.monotonic() - cancel_wait_started_at[0], 2)
        cancelled_at.append(time.monotonic())
        await client.cancel_session()

    def arm_cancel():
        nonlocal cancel_task
        if cancel_started is not None and cancel_task is None:
            cancel_task = asyncio.ensure_future(cancel_when_started(cancel_started))

    async def run():
        async for event in client.stream_events(
            prompt, timeout=TURN_S  # flake-ok: bounds a harness turn, not a test wait
        ):
            if event.kind == EVENT_TEXT_CHUNK:
                seen["text"] += event.text
            elif event.kind == EVENT_TOOL_CALL:
                seen["tool_calls"] += 1
                if not seen["permissions"]:
                    arm_cancel()
            elif event.kind == EVENT_PERMISSION_REQUEST:
                seen["permissions"] += 1
                if on_permission == "deny":
                    await client.reject_tool(event.request_id)
                else:
                    await client.approve_tool(event.request_id)
                    arm_cancel()
            elif event.kind == EVENT_COMPLETE:
                seen["stop_reason"] = event.stop_reason
                return

    try:
        await asyncio.wait_for(run(), timeout=TURN_S + 30)
    finally:
        if cancel_task is not None and not cancel_task.done():
            cancel_task.cancel()
            await asyncio.gather(cancel_task, return_exceptions=True)
        if cancel_wait_started_at:
            seen.setdefault("started", False)
            seen.setdefault("cancel_wait_s", round(time.monotonic() - cancel_wait_started_at[0], 2))
    if cancelled_at:
        seen["cancel_ack_s"] = round(time.monotonic() - cancelled_at[0], 2)
    seen["text"] = seen["text"][:200]
    return seen


def _check(cond: bool, detail: dict | str) -> dict:
    return {"status": "pass" if cond else "fail", "detail": detail}


async def run_scenarios() -> dict:
    from kiro_crew.acp.client import AcpClient

    results: dict[str, dict] = {}
    skip = {"status": "skipped", "detail": f"{BACKEND}: its model cannot be served by the stub"}
    client = AcpClient(
        work_dir=WORK,
        acp_backend=BACKEND,
        session_key=drive.SESSION_KEY,
        permission_mode=PERMISSION_MODE,
    )
    first_id = _Ids.next()
    version = ""
    sid = ""
    try:
        await asyncio.wait_for(
            client.ensure_ready(), timeout=240
        )  # flake-ok: bounds a harness process, not a test wait
        version = client.agent_version
        sid = client._session_id or ""
        if NO_TURN:
            for name in ("turn", "tool_call", "permission", "cancel"):
                results[name] = skip
        else:
            seen = await _turn(client, f"{first_id} SMOKE-TEXT say hi.", on_permission="allow")
            results["turn"] = _check(
                seen["stop_reason"] == "end_turn" and "STUB-OK" in seen["text"], seen
            )
            ran = WORK / "smoke-ran.txt"
            seen = await _turn(
                client,
                f"{_Ids.next()} SMOKE-TOOL[echo ok > {ran.name}] run it.",
                on_permission="allow",
            )
            seen["ran"] = ran.exists()
            results["tool_call"] = _check(
                seen["tool_calls"] >= 1 and seen["ran"] and seen["stop_reason"] == "end_turn",
                seen,
            )
            denied = WORK / "smoke-denied.txt"
            seen = await _turn(
                client,
                f"{_Ids.next()} SMOKE-TOOL[echo no > {denied.name}] run it.",
                on_permission="deny",
            )
            seen["ran"] = denied.exists()
            results["permission"] = _check(
                seen["permissions"] >= 1 and not seen["ran"] and seen["stop_reason"] == "end_turn",
                seen,
            )
            started = WORK / STARTED_FILE
            started.unlink(missing_ok=True)
            seen = await _turn(
                client,
                f"{_Ids.next()} SMOKE-TOOL[{LONG_COMMAND}] run it.",
                on_permission="allow",
                cancel_started=started,
            )
            results["cancel"] = _check(
                seen.get("started") is True and seen["stop_reason"] == "cancelled", seen
            )
    except BaseException as exc:  # noqa: BLE001 - recorded, the test reads it
        results.setdefault("error", {"status": "fail", "detail": _err(exc)})
    finally:
        try:
            await asyncio.wait_for(
                client.shutdown(), timeout=60
            )  # flake-ok: bounds a harness process, not a test wait
        except BaseException as exc:  # noqa: BLE001
            results["close_first"] = {"status": "fail", "detail": _err(exc)}

    # resume: a new process restores the session by id.
    again = AcpClient(
        work_dir=WORK,
        acp_backend=BACKEND,
        session_key=drive.SESSION_KEY,
        permission_mode=PERMISSION_MODE,
    )
    try:
        if not sid:
            results["resume"] = {"status": "fail", "detail": "no session id to restore"}
        else:
            again.set_resume_session_id(sid)
            await asyncio.wait_for(
                again.ensure_ready(), timeout=240
            )  # flake-ok: bounds a harness process, not a test wait
            detail: dict = {"resumed": bool(again._resumed), "same_id": again._session_id == sid}
            ok = detail["resumed"] and detail["same_id"]
            if not NO_TURN:
                before = len(stub_model.LOG)
                seen = await _turn(again, f"{_Ids.next()} SMOKE-TEXT again.", on_permission="allow")
                ids = {i for r in stub_model.LOG[before:] for i in r.get("ids", [])}
                detail.update(seen, history=first_id in ids)
                ok = ok and seen["stop_reason"] == "end_turn" and detail["history"]
            results["resume"] = _check(ok, detail)
    except BaseException as exc:  # noqa: BLE001
        results["resume"] = {"status": "fail", "detail": _err(exc)}
    finally:
        # Captured BEFORE shutdown: its `_reset_state` sets `_process` to None, so a
        # read after it would pass a session whose process never started.
        proc = getattr(again, "_process", None)
        try:
            await asyncio.wait_for(
                again.shutdown(), timeout=60
            )  # flake-ok: bounds a harness process, not a test wait
            # A reaped return code is what Crew itself counts as exited
            # (`_reset_state`'s `root_confirmed_dead`); the force kill waits for it.
            exited = proc is not None and proc.returncode is not None
            detail = {
                "had_process": proc is not None,
                "pid": getattr(proc, "pid", None),
                "process_alive": proc is not None and proc.returncode is None,
                "returncode": getattr(proc, "returncode", None),
                "tree_confirmed_dead": getattr(again, "_process_tree_confirmed_dead", None),
            }
            results["close"] = _check(exited, detail)
        except BaseException as exc:  # noqa: BLE001
            results["close"] = {"status": "fail", "detail": _err(exc)}
    return {"agent_version": version, "scenarios": results}


def _err(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:600]


def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    drive.LOGS.mkdir(parents=True, exist_ok=True)
    drive.write_spec()
    drive.seed_decoys()
    drive.seed_providers(stub_model.start())
    out: dict = {"backend": BACKEND, "sandbox_stand_in": drive.stand_in_for_the_sandbox()}
    try:
        out.update(asyncio.run(run_scenarios()))
        out["ok"] = True
    except BaseException as exc:  # noqa: BLE001 - the test reports it
        out["ok"] = False
        out["error"] = _err(exc)
        out["traceback"] = traceback.format_exc()[-3000:]
    out["model_requests"] = [
        {"path": r["path"], "call": r.get("call"), "ids": r.get("ids")} for r in stub_model.LOG
    ][-40:]
    (ROOT / "out.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
