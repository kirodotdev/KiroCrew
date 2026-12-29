"""A saved prompt saved as UTF-16 or UTF-32 is refused and named, never decoded.

Windows PowerShell 5.1's ``>`` and ``Out-File`` write UTF-16 with a byte-order mark.
Such a file is not read as the prompt: the ``@`` mention and ``/prompts get`` refuse
it with the shared re-save reason (``user_json.wide_bom_reason``), and the Prompts
listing and the scoped detail give that reason as the description.
"""

from __future__ import annotations

import asyncio
import codecs
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from prompts_helpers import _isolate_home  # noqa: F401
from prompts_helpers import _no_turn_tail  # noqa: F401
from prompts_helpers import mock_sel_fixture  # noqa: F401
from prompts_helpers import _list_request, _ss, _write_request

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.handlers import _extract_sop_description, api_prompt_detail, api_prompts

_TEXT = "---\ndescription: demo\n---\nSay hello.\n"

_WIDE = [
    pytest.param(codecs.BOM_UTF16_LE + _TEXT.encode("utf-16-le"), "UTF-16", id="utf-16-le-mark"),
    pytest.param(codecs.BOM_UTF16_BE + _TEXT.encode("utf-16-be"), "UTF-16", id="utf-16-be-mark"),
    pytest.param(_TEXT.encode("utf-16-le"), "UTF-16", id="utf-16-le-no-mark"),
    pytest.param(codecs.BOM_UTF32_LE + _TEXT.encode("utf-32-le"), "UTF-32", id="utf-32-le-mark"),
]


def _saved_prompt(home, raw: bytes):
    d = home / ".kiro" / "prompts"
    d.mkdir(parents=True, exist_ok=True)
    path = d / "demo.md"
    path.write_bytes(raw)
    return path


def _reason(family: str) -> str:
    return f"it is saved as {family}; re-save it as UTF-8"


@pytest.mark.parametrize(("raw", "family"), _WIDE)
def test_an_at_mention_of_it_is_refused_with_the_re_save_reason(
    tmp_path, mock_sel, monkeypatch, raw, family
):
    _saved_prompt(tmp_path, raw)
    logged: list[tuple[str, ...]] = []
    emit = chat_runner.crew_log_emit
    monkeypatch.setattr(emit, "on_message_received", lambda *a, **k: logged.append(("received",)))
    monkeypatch.setattr(emit, "on_turn_refused", lambda *a, **k: logged.append(("refused", a[2])))
    state = _make_state(tmp_path)
    client = MagicMock()
    client.shutdown = AsyncMock()
    client.stream = MagicMock(side_effect=AssertionError("the turn reached the model"))
    state.sessions.get_or_create = AsyncMock(return_value=(client, False, False))
    state.sessions.release = MagicMock()
    state.sessions.record_failure = AsyncMock()
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state._background_tasks = set()
    slot = state.get_or_create_slot("t")

    asyncio.run(_run_chat(state, slot, "@demo hi"))

    texts = [m.get("content", "") for m in slot.messages]
    assert f"Prompt **@demo** blocked — {_reason(family)}." in texts, texts
    assert not any("Loaded prompt" in t or "\x00" in t for t in texts), texts
    client.stream.assert_not_called()
    # The session's log records the typed input, then the refusal and its reason.
    assert logged == [("received",), ("refused", "wrong_encoding")]


@pytest.mark.parametrize(("raw", "family"), _WIDE)
def test_prompts_get_of_it_is_refused_with_the_re_save_reason(
    tmp_path, mock_sel, monkeypatch, raw, family
):
    _saved_prompt(tmp_path, raw)
    s, sl = _ss()
    expanded: list[str] = []
    original_run_chat = _run_chat

    async def _capture(state, slot, msg, **kw):
        if msg.startswith("Execute the following instructions:"):
            expanded.append(msg)
            return
        await original_run_chat(state, slot, msg, **kw)

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _capture)

    asyncio.run(_capture(s, sl, "/prompts get demo"))

    texts = [m[1] for m in sl.messages]
    assert f"Prompt **@demo** blocked — {_reason(family)}." in texts, texts
    assert expanded == []
    assert not any("not found" in t for t in texts), texts


@pytest.mark.parametrize(("raw", "family"), _WIDE)
def test_the_prompts_listing_gives_the_re_save_reason_as_its_description(
    tmp_path, mock_sel, raw, family
):
    path = _saved_prompt(tmp_path, raw)

    rows = json.loads(asyncio.run(api_prompts(_list_request())).body)

    assert [r["description"] for r in rows if r["name"] == "demo"] == [_reason(family)]
    # A package SOP's description goes through the other listing reader.
    assert _extract_sop_description(path) == _reason(family)


@pytest.mark.parametrize(("raw", "family"), _WIDE)
def test_the_scoped_detail_gives_the_same_description(tmp_path, mock_sel, raw, family):
    _saved_prompt(tmp_path, raw)

    resp = asyncio.run(api_prompt_detail(_write_request("GET", "demo")))

    assert resp.status == 200
    assert json.loads(resp.body)["description"] == _reason(family)
