"""A scheduled job's run on Trust runs js, cdp, http_get and upload with no card.

From PR #56921 by buluoray, on the run's own note (``cron_service.run_mode``): a job
switched off Trust mid-run, a Normal or Reads job and another job's key are refused with
the scheduled job's own text, and a file the strict sandbox hides is still refused.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest
from test_browser_card_ask import _State
from test_browser_ops_route import _install, _no_stream, _Supervisor

from kiro_crew import browser_host_trust as bht
from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.cron_service import run_mode
from kiro_crew.dashboard.handlers import browser_card_ask as card
from kiro_crew.dashboard.handlers import browser_ops as mod

_KEY = "cron:ab12cd34:run-1"
_JS = {"expression": "1 + 1"}


def _on(mode: str) -> Callable[[], str]:
    return lambda: mode


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    _floor_monkeypatch.setattr(mod, "_sel", lambda: MagicMock())
    _floor_monkeypatch.setattr(bht, "_pending", {})
    hub_mod.reset_live_hub()
    yield
    hub_mod.reset_live_hub()


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """The ops that reached the browser, with whether the upload ran strict."""
    seen: list[tuple[str, bool]] = []
    _install(monkeypatch, _Supervisor())
    _no_stream(monkeypatch)

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        seen.append((op, bool(ctx.upload_strict)))
        if op == "upload" and str(args.get("path")).endswith("hidden.json"):
            return {"ok": False, "code": "needs_card", "error": "hidden"}
        return {"ok": True}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    return seen


async def _call(key: str, op: str, args: dict[str, Any], state: _State) -> dict[str, Any]:
    answer, _status = await mod.run_browser_op(key, op, args, state=state)
    return answer


@pytest.mark.asyncio
async def test_a_trust_job_runs_upload_and_js_with_no_card(ran, tmp_path):
    state = _State()
    run_mode.begin(_KEY, _on("auto"))
    upload = {"ref": "e4", "path": str(tmp_path / "report.xlsx")}
    assert (await _call(_KEY, "js", _JS, state))["ok"] is True
    assert (await _call(_KEY, "upload", upload, state))["ok"] is True
    assert [op for op, _ in ran] == ["js", "upload"] and state.opened == []


@pytest.mark.asyncio
async def test_a_job_switched_off_trust_mid_run_is_refused_again(ran):
    now = {"mode": "auto"}
    run_mode.begin(_KEY, lambda: now["mode"])
    assert (await _call(_KEY, "js", _JS, _State()))["ok"] is True
    now["mode"] = ""
    answer = await _call(_KEY, "js", _JS, _State())
    assert answer == {"ok": False, "code": "needs_person", "error": card.CRON_TEXT}
    assert [op for op, _ in ran] == ["js"]


@pytest.mark.parametrize(
    ("key", "mode"),
    [(_KEY, ""), (_KEY, "trust_reads"), ("cron:ffff0000:run-9", "auto")],
    ids=["normal", "reads", "another_jobs_key"],
)
@pytest.mark.asyncio
async def test_without_its_own_trust_the_step_is_refused(ran, key, mode):
    run_mode.begin(key, _on(mode))
    answer = await _call(_KEY, "js", _JS, _State())
    assert answer == {"ok": False, "code": "needs_person", "error": card.CRON_TEXT}
    assert ran == []


@pytest.mark.asyncio
async def test_a_trust_job_still_cannot_upload_a_file_the_sandbox_hides(ran, tmp_path):
    hidden = tmp_path / "hidden.json"
    hidden.write_bytes(b"{}")
    state = _State()
    run_mode.begin(_KEY, _on("auto"))
    answer = await _call(_KEY, "upload", {"ref": "e4", "path": str(hidden)}, state)
    assert answer == {"ok": False, "code": "needs_person", "error": card.CRON_HIDDEN_TEXT}
    assert ran == [("upload", True)] and state.opened == []


def test_a_mode_that_cannot_be_read_grants_nothing():
    def _broken() -> str:
        raise OSError("store unreadable")

    run_mode.begin(_KEY, _broken)
    assert run_mode.trusts(_KEY) is False


def test_an_ending_run_leaves_a_later_runs_note():
    first, second = _on("auto"), _on("auto")
    run_mode.begin(_KEY, first)
    run_mode.begin(_KEY, second)
    run_mode.end(_KEY, first)
    assert run_mode.trusts(_KEY) is True
    run_mode.end(_KEY, second)
    assert run_mode.trusts(_KEY) is False


@pytest.mark.asyncio
async def test_a_jobs_trust_never_lifts_a_persons_chat(ran):
    state = _State()
    run_mode.begin(_KEY, _on("auto"))
    answer = await _call("dashboard:chat-1", "js", _JS, state)
    assert answer["code"] == "needs_approval" and len(state.opened) == 1 and ran == []
