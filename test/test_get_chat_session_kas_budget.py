"""A ``get_chat_session`` read fits the tool-result cut of the engine its caller runs on.

KAS saves a tool result of 30,000 characters or more to a file and shows the model
only its first and last 500. The tool reads the transcript in its own process, and the
one question it asks the gateway first (``POST /api/sessions/history-access``) names a
smaller ``read_budget`` for a caller on KAS. The tool fits the reply to it as it fits
any read past the cut, naming the newer messages it left out. A caller on another
engine gets no budget, and its reply is unchanged.
"""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import mcp_core
from kiro_crew.acp.types import PROVIDER_LABEL_DEFAULT, PROVIDER_LABEL_KAS
from kiro_crew.dashboard import shared_turn
from kiro_crew.history import ConversationLog
from kiro_crew.mcp_tools import sessions
from kiro_crew.validation import build_tool_response

CALLER = "dashboard:global-v1"
KEY = "dashboard_chat-long"
#: KAS saves a tool result of this many characters or more to a file.
_KAS_CUT = 30_000
_ROW = re.compile(r"\*\*(?:User|Assistant):\*\* \[m(\d+)\] ")
_READ_REST = re.compile(r"and max_messages=(\d+) to read the last \1;")


@pytest.fixture(autouse=True)
def _caller(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", CALLER)


def _messages(count: int) -> list[dict[str, str]]:
    """*count* messages of 1,000 characters, user and assistant in turn."""
    return [
        {"role": "user" if n % 2 == 0 else "assistant", "content": f"[m{n}] " + "x" * 1000}
        for n in range(count)
    ]


def _answer(monkeypatch: pytest.MonkeyPatch, label: str | None) -> dict[str, Any]:
    """The gateway's history-access answer for a caller whose engine is labelled *label*."""
    asked: list[str] = []
    monkeypatch.setattr("kiro_crew.agent_discovery.served_provider_label", lambda served: label)
    app = web.Application()
    app["state"] = SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda key: asked.append(key) or object())
    )
    request = make_mocked_request(
        "POST", shared_turn.HISTORY_ACCESS_PATH, app=app, headers={"X-Session-Key": CALLER}
    )
    response = asyncio.run(shared_turn.api_history_access(request))
    assert response.status == 200 and asked == [CALLER], "the caller's own engine"
    return json.loads(response.text)


def _read_all(monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any], **args: Any) -> list[str]:
    """Every reply the caller's model receives, following each note to the next read."""
    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda path, *a, **k: answer if path == shared_turn.HISTORY_ACCESS_PATH else {},
    )
    sent: list[str] = []
    while True:
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": KEY, **args})
        sent.append(build_tool_response(out)["content"][0]["text"])
        rest = _READ_REST.search(sent[-1])
        if not rest or len(sent) > 50:
            return sent
        args = {**args, "max_messages": int(rest.group(1))}


@pytest.mark.parametrize("read", ["local", "crew"])
def test_a_default_read_on_kas_fits_its_cut_and_names_the_rest(
    tmp_path, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    messages = _messages(50)
    args: dict[str, Any] = {}
    if read == "local":
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        log = ConversationLog(base_dir=tmp_path / "sessions")
        for message in messages:
            log.append(KEY, message["role"], message["content"])
    else:
        monkeypatch.setattr(sessions, "_refuse_crew_read", lambda *a: "")
        monkeypatch.setattr(
            mcp_core,
            "_get",
            lambda path, *a, **k: {
                "messages": messages[-int(re.search(r"max_messages=(\d+)", path).group(1)) :]
            },
        )
        args = {"crew": "chick"}

    on_kas = _answer(monkeypatch, PROVIDER_LABEL_KAS)
    assert on_kas["read_budget"] < _KAS_CUT and on_kas["ok"] is True
    elsewhere = _answer(monkeypatch, PROVIDER_LABEL_DEFAULT)
    assert elsewhere == {"ok": True} == _answer(monkeypatch, None)

    (whole,) = _read_all(monkeypatch, elsewhere, **args)
    assert len(whole) > _KAS_CUT, "50 messages of 1,000 characters pass KAS's cut"
    assert [int(m.group(1)) for m in _ROW.finditer(whole)] == list(range(50))

    replies = _read_all(monkeypatch, on_kas, **args)
    assert len(replies) > 1, "the read did not fit under KAS's cut, so it names the rest"
    assert all(len(reply) < _KAS_CUT for reply in replies), [len(r) for r in replies]
    seen = [int(m.group(1)) for reply in replies for m in _ROW.finditer(reply)]
    assert seen == list(range(50)), "the replies hold every message once, in order"
