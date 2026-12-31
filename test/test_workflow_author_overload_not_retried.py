"""Workflow authoring does not retry a cold start the agents slice refused as overloaded.

``AcpRuntimeOverloaded`` is the one ``AcpRequestTimeout`` whose retry verdict is
``transient = False`` (``acp/session_handle_runtime_contract.py``): a retry spawns a
fresh agent process straight back into the throttled slice and waits the whole
``initialize`` budget again. The workflows spec (G3) says author-session startup
retries only transient ACP startup failures. These tests drive the real
``WorkflowService.author`` and count the session starts it asks for.
"""

from __future__ import annotations

import pytest
from test_workflows_service import GOOD_SCRIPT, StartupScriptedSessions, _patch_stream

import kiro_crew.workflows.service as svc_mod
from kiro_crew.acp.runtime import AcpRequestTimeout, AcpRuntimeDead, AcpRuntimeOverloaded
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio


def _no_startup_backoff(monkeypatch) -> None:
    # The back-off is not what is measured; zero keeps the retried starts fast.
    monkeypatch.setattr(
        svc_mod, "_AUTHOR_STARTUP_BACKOFF_SECS", (0.0, 0.0)  # flake-ok: zero back-off, no wait
    )


async def test_an_overloaded_cold_start_is_not_retried(monkeypatch) -> None:
    _no_startup_backoff(monkeypatch)
    overloads = [AcpRuntimeOverloaded(f"initialize went unanswered ({n})") for n in (1, 2, 3)]
    sessions = StartupScriptedSessions(overloads)
    progress: list[str] = []

    with pytest.raises(AcpRuntimeOverloaded) as raised:
        await WorkflowService(sessions=sessions).author("x", on_progress=progress.append)

    # One cold start: the overload is raised as it came, naming its own remedy.
    assert len(sessions.acquired) == 1, sessions.acquired
    assert raised.value is overloads[0]
    assert sessions.destroyed == [key for key, _ in sessions.acquired]
    assert not any("temporarily unavailable" in line for line in progress), progress


async def test_a_plain_initialize_timeout_is_still_retried_to_the_budget(monkeypatch) -> None:
    _no_startup_backoff(monkeypatch)
    timeouts = [AcpRequestTimeout(f"initialize timed out ({n})") for n in (1, 2, 3)]
    sessions = StartupScriptedSessions(timeouts)

    with pytest.raises(AcpRequestTimeout) as raised:
        await WorkflowService(sessions=sessions).author("x")

    assert raised.value is timeouts[2]
    keys = [key for key, _ in sessions.acquired]
    assert len(keys) == 3 and len(set(keys)) == 3, keys


async def test_a_dead_runtime_at_startup_is_still_retried(monkeypatch) -> None:
    _no_startup_backoff(monkeypatch)
    _patch_stream(monkeypatch, [GOOD_SCRIPT])
    sessions = StartupScriptedSessions([AcpRuntimeDead("process exited during initialize")])

    out = await WorkflowService(sessions=sessions).author("x")

    assert out["ok"] is True
    assert len(sessions.acquired) == 2
