"""A scheduled job's turn under its job's Trust runs js, cdp, http_get and upload unasked.

Pinned: while a cron turn's Trust holds (``cron_turn_agents.cron_turn_trust``) the
browser card lifts for its ``cron:`` key, as every other call of that turn runs
unasked; a job switched off Trust mid-turn, a Normal or Reads job (no note), another
job's key and a sub-agent run keep today's refusal; a file the strict sandbox hides
is still refused; and the cron stream notes the turn's Trust only while it streams.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_browser_card_ask import _State
from test_browser_ops_route import _install, _no_stream, _Supervisor

from kiro_crew import browser_host_trust as bht
from kiro_crew import cron_turn_agents as notes
from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.dashboard.handlers import browser_card_ask as card
from kiro_crew.dashboard.handlers import browser_ops as mod

_KEY = "cron:ab12cd34:run-1"
_JS = {"expression": "1 + 1"}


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
    sup = _Supervisor()
    _install(monkeypatch, sup)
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
async def test_a_trust_job_runs_upload_and_js_with_no_card(
    ran: list[tuple[str, bool]], tmp_path: Any
) -> None:
    state = _State()
    upload = {"ref": "e4", "path": str(tmp_path / "report.xlsx")}
    with notes.cron_turn_trust(_KEY, lambda: True):
        assert (await _call(_KEY, "js", _JS, state))["ok"] is True
        assert (await _call(_KEY, "upload", upload, state))["ok"] is True
    assert [op for op, _ in ran] == ["js", "upload"] and state.opened == []


@pytest.mark.asyncio
async def test_a_job_switched_off_trust_mid_turn_is_refused_again(
    ran: list[tuple[str, bool]],
) -> None:
    holds = {"trust": True}
    state = _State()
    with notes.cron_turn_trust(_KEY, lambda: holds["trust"]):
        assert (await _call(_KEY, "js", _JS, state))["ok"] is True
        holds["trust"] = False
        answer = await _call(_KEY, "js", _JS, state)
    assert answer == {"ok": False, "code": "needs_person", "error": card.CRON_TEXT}
    assert [op for op, _ in ran] == ["js"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "noted", "text"),
    [
        # A Normal or a Reads job passes no Trust check, so its turn notes none.
        (_KEY, None, "CRON_TEXT"),
        # Another job's Trust never reaches this job's key.
        (_KEY, "cron:ffff0000:run-9", "CRON_TEXT"),
        # A sub-agent run stays refused whatever started it.
        ("subagent:run-1", _KEY, "RUN_TEXT"),
    ],
    ids=["normal-or-reads-job", "another-jobs-key", "sub-agent-run"],
)
async def test_without_its_own_trust_the_step_is_refused(
    ran: list[tuple[str, bool]], key: str, noted: str | None, text: str
) -> None:
    with notes.cron_turn_trust(noted or _KEY, (lambda: True) if noted else None):
        answer = await _call(key, "js", _JS, _State())
    # Named, not imported at collection, so the module's text is read when the test runs.
    assert answer == {"ok": False, "code": "needs_person", "error": getattr(card, text, text)}
    assert ran == []


@pytest.mark.asyncio
async def test_a_trust_job_still_cannot_upload_a_file_the_sandbox_hides(
    ran: list[tuple[str, bool]], tmp_path: Any
) -> None:
    # The op answers ``needs_card`` for a strict-hidden file; the card would list it.
    hidden = tmp_path / "hidden.json"
    hidden.write_bytes(b"{}")
    state = _State()
    with notes.cron_turn_trust(_KEY, lambda: True):
        answer = await _call(_KEY, "upload", {"ref": "e4", "path": str(hidden)}, state)
    assert answer == {"ok": False, "code": "needs_person", "error": card.CRON_HIDDEN_TEXT}
    assert ran == [("upload", True)] and state.opened == []


def test_a_trust_check_that_raises_grants_nothing() -> None:
    def _broken() -> bool:
        raise OSError("store unreadable")

    with notes.cron_turn_trust(_KEY, _broken):
        assert notes.cron_turn_trusted(_KEY) is False


@pytest.mark.parametrize("key", ["dashboard:chat-1", "subagent:run-1", "", None])
def test_only_a_cron_key_is_noted(key: object) -> None:
    with notes.cron_turn_trust(key, lambda: True):
        assert notes._TRUST == {}


def test_an_ending_turn_leaves_a_later_turns_note() -> None:
    first = notes.cron_turn_trust(_KEY, lambda: True)
    first.__enter__()
    with notes.cron_turn_trust(_KEY, lambda: True):
        first.__exit__(None, None, None)
        assert notes.cron_turn_trusted(_KEY) is True
    assert notes.cron_turn_trusted(_KEY) is False


@pytest.mark.asyncio
async def test_the_cron_stream_notes_the_turns_trust_only_while_it_streams() -> None:
    from kiro_crew.slack import gateway as gw

    seen: list[tuple[bool, bool]] = []

    async def _stream(*_args: Any, **kwargs: Any) -> str:
        seen.append((notes.cron_turn_trusted(_KEY), "trust_holds" in kwargs))
        return "done"

    with patch.object(gw, "stream_and_collect", AsyncMock(side_effect=_stream)):
        for holds in (lambda: True, None):
            await gw._cron_stream_with_posttoken_resume(
                MagicMock(),
                "run",
                job_name="nightly",
                directive_refusals=[],
                session_key=_KEY,
                agent="nightly-job",
                trust_holds=holds,
            )
    # A Trust turn is noted and a Normal one is not; the stream never sees the kwarg.
    assert seen == [(True, False), (False, False)]
    assert notes.cron_turn_trusted(_KEY) is False


@pytest.mark.asyncio
async def test_a_cron_note_never_lifts_a_persons_chat(ran: list[tuple[str, bool]]) -> None:
    state = _State()
    with notes.cron_turn_trust(_KEY, lambda: True):
        answer = await _call("dashboard:chat-1", "js", _JS, state)
    assert answer["code"] == "needs_approval" and len(state.opened) == 1 and ran == []
