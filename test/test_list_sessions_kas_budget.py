"""A ``list_sessions`` reply fits the tool-result cut of the engine its caller runs on.

The one question the tool asks the gateway first (``POST /api/sessions/history-access``)
names a smaller ``read_budget`` for a caller on an engine that shows a tool result whole
only under a smaller cut. The listing, local or of a crew, keeps the newest sessions that
fit under that budget and says how many older ones it left out. A caller on another engine
gets no budget, and its reply is the plain listing.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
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
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.validation import build_tool_response

CALLER = "dashboard:global-v1"
_KEY = re.compile(r"`(dashboard_s(\d+))`")
_NOTE = re.compile(
    r"Only the newest (\d+) of (\d+) sessions are listed, to fit one tool reply; "
    r"the (\d+) older ones are left out\. search_chat_history finds an older session by its words\."
)
_TITLE = re.compile(r"Sessions .*? \((\d+), newest first\):")
_CUT = " \u2026[truncated]"


@pytest.fixture(autouse=True)
def _caller(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", CALLER)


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


@pytest.fixture
def on_kas(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return _answer(monkeypatch, PROVIDER_LABEL_KAS)


def _gateway(monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any], summary: str = "") -> None:
    """Stand the gateway in: *answer* to the history-access question, *summary* per session."""

    def post(path: str, payload: Any = None, **_kwargs: Any) -> dict[str, Any]:
        if path == shared_turn.HISTORY_ACCESS_PATH:
            return answer
        keys = (payload or {}).get("keys", [])
        return {"summaries": {key: summary for key in keys}}

    monkeypatch.setattr(mcp_core, "_post", post)


def _store(tmp_path, monkeypatch: pytest.MonkeyPatch, count: int, title_len: int) -> None:
    """*count* sessions with *title_len*-character titles; the higher the number, the newer."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    log = ConversationLog(base_dir=tmp_path / "sessions")
    for n in range(count):
        key = f"dashboard_s{n:03d}"
        log.append(key, "user", f"plan the review number {n}")
        log.set_title(key, f"Session {n:03d} about {'the quarterly review ' * 12}"[:title_len])
        # One minute apart, so "newest" is not a tie of file times.
        stamp = 1_700_000_000 + 60 * n
        _age(tmp_path, key, stamp)


def _age(home: Path, key: str, stamp: int) -> None:
    """Set the last-write time of *key*'s transcript to *stamp*."""
    path = home / "sessions" / f"{key}.jsonl"
    os.utime(path, (stamp, stamp))


def _sent(**args: Any) -> str:
    """The reply the caller's model receives for a ``list_sessions`` call."""
    out = mcp_core._call_tool_inner("list_sessions", args)
    return build_tool_response(out)["content"][0]["text"]


def _shown(reply: str) -> list[int]:
    return [int(m.group(2)) for m in _KEY.finditer(reply)]


def _assert_fitted(reply: str, budget: int, asked: int) -> None:
    shown = _shown(reply)
    assert len(reply) < budget, len(reply)
    assert 0 < len(shown) < asked, "some, not all, of the sessions are listed"
    assert shown == list(range(asked - 1, asked - 1 - len(shown), -1)), "the newest, newest first"
    assert _TITLE.search(reply).group(1) == str(len(shown)), "the title counts the rows shown"
    note = _NOTE.search(reply)
    assert note, "a line says rows were left out"
    assert tuple(map(int, note.groups())) == (len(shown), asked, asked - len(shown))


def test_a_long_listing_on_kas_fits_its_budget_and_names_the_rest(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    _store(tmp_path, monkeypatch, 100, 200)
    _gateway(monkeypatch, {"ok": True})
    whole = _sent(limit=100)
    assert (
        len(whole) > on_kas["read_budget"]
    ), "100 sessions pass the budget when the caller has none"
    _gateway(monkeypatch, on_kas)
    _assert_fitted(_sent(limit=100), on_kas["read_budget"], 100)


def test_a_long_listing_with_summaries_on_kas_fits_its_budget(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    _store(tmp_path, monkeypatch, 100, 60)
    _gateway(monkeypatch, on_kas, summary="A made-up summary of the session. " * 8)
    _assert_fitted(_sent(limit=100, summarize=True), on_kas["read_budget"], 100)


def test_a_long_crew_listing_on_kas_fits_its_budget(
    monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    rows = [
        {"key": f"dashboard_s{n:03d}", "title": "Rollout " + "x" * 200, "preview": "p" * 100}
        for n in range(99, -1, -1)
    ]
    rows[50]["title"] = 2026  # a title stored as a number is listed as stored
    monkeypatch.setattr(sessions, "_refuse_crew_read", lambda *a: "")
    _gateway(monkeypatch, on_kas)
    monkeypatch.setattr(mcp_core, "_get", lambda path, *a, **k: {"sessions": rows})
    _assert_fitted(_sent(limit=100, crew="chick"), on_kas["read_budget"], 100)


def test_a_listing_that_fits_is_the_plain_rendering(
    monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    rows = [
        {
            "key": "dashboard_s001",
            "title": "Rollout",
            "agent": "kirocrew",
            "size_bytes": 1500,
            "created": "2026-01-02T03:04:05+00:00",
            "preview": "first line",
        },
        {"key": "dashboard_s000"},
    ]
    monkeypatch.setattr(sessions, "_refuse_crew_read", lambda *a: "")
    monkeypatch.setattr(mcp_core, "_get", lambda path, *a, **k: {"sessions": rows})
    expected = (
        "\U0001f5c2\ufe0f Sessions on crew 'chick' (2, newest first):\n"
        "\n"
        "---\n"
        "**Rollout**  \u00b7  `dashboard_s001`\n"
        "_agent=kirocrew  \u00b7  transcript 1.5 KB  \u00b7  created 2026-01-02T03:04_\n"
        "\n"
        "first line\n"
        "\n"
        "---\n"
        "**dashboard_s000**  \u00b7  `dashboard_s000`"
    )
    for answer in (on_kas, {"ok": True}):
        _gateway(monkeypatch, answer)
        assert _sent(crew="chick") == expected


def test_a_local_listing_that_fits_names_no_rows_left_out(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    _store(tmp_path, monkeypatch, 2, 40)
    _gateway(monkeypatch, on_kas)
    reply = _sent()
    assert reply.startswith("\U0001f5c2\ufe0f Sessions in this workspace (2, newest first):\n")
    assert _shown(reply) == [1, 0]
    assert "left out" not in reply


def test_a_caller_with_no_budget_gets_every_session(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store(tmp_path, monkeypatch, 100, 200)
    for label in (PROVIDER_LABEL_DEFAULT, None):
        answer = _answer(monkeypatch, label)
        assert answer == {"ok": True}
        _gateway(monkeypatch, answer)
        reply = _sent(limit=100)
        assert _shown(reply) == list(range(99, -1, -1))
        assert "left out" not in reply


def test_a_title_past_a_quarter_of_the_budget_is_cut_short(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    _store(tmp_path, monkeypatch, 5, 60)
    # A stored title has no bound of its own: a session created by name keeps the whole name.
    ConversationLog(base_dir=tmp_path / "sessions").set_title("dashboard_s004", "t" * 40_000)
    _gateway(monkeypatch, on_kas)
    reply = _sent()
    budget = on_kas["read_budget"]
    assert len(reply) < budget, len(reply)
    assert _shown(reply) == [4, 3, 2, 1, 0], "every session is listed, each with its key"
    kept = budget // 4 - len(_CUT)
    assert f"**{'t' * kept}{_CUT}**" in reply, "the title's first quarter of the budget, marked"
    assert "left out" not in reply


def test_a_title_cut_short_never_leaves_part_of_a_credential(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    _store(tmp_path, monkeypatch, 5, 60)
    token = github_classic()
    kept = on_kas["read_budget"] // 4 - len(_CUT)
    # The cut falls inside the token, which redaction recognizes only whole.
    title = "t" * (kept - 20) + token + "t" * 40_000
    ConversationLog(base_dir=tmp_path / "sessions").set_title("dashboard_s004", title)
    _gateway(monkeypatch, on_kas)
    reply = _sent()
    assert _CUT in reply and _shown(reply) == [4, 3, 2, 1, 0]
    assert token[:12] not in reply, "no fragment of the credential is sent"


def test_rows_the_sanitizer_shortens_are_kept_while_they_fit(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    # "e" and a combining acute normalize to one character, so each title halves when sent.
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    log = ConversationLog(base_dir=tmp_path / "sessions")
    for n in range(100):
        key = f"dashboard_s{n:03d}"
        log.append(key, "user", f"plan the review number {n}")
        log.set_title(key, "e\u0301" * 250)
        _age(tmp_path, key, 1_700_000_000 + 60 * n)
    _gateway(monkeypatch, on_kas)
    reply = _sent(limit=100)
    _assert_fitted(reply, on_kas["read_budget"], 100)
    row = len(reply.rsplit("\n---\n", 1)[1]) + len("\n---\n") + 1
    assert len(reply) + row > on_kas["read_budget"], "one more row would not have fitted"


def test_a_long_title_on_a_listing_that_fits_is_sent_whole(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    _store(tmp_path, monkeypatch, 2, 60)
    title = "t" * 12_000
    ConversationLog(base_dir=tmp_path / "sessions").set_title("dashboard_s001", title)
    _gateway(monkeypatch, on_kas)
    reply = _sent()
    assert len(title) > on_kas["read_budget"] // 4, "longer than a fitted listing keeps"
    assert f"**{title}**" in reply and _CUT not in reply
    assert _shown(reply) == [1, 0]


def test_the_newest_session_is_listed_when_its_block_passes_the_budget_alone(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    _store(tmp_path, monkeypatch, 5, 60)
    _gateway(monkeypatch, on_kas, summary="a long made-up summary " * 1500)
    reply = _sent(summarize=True)
    assert len(reply) > on_kas["read_budget"], "one session's block passes the budget"
    assert _shown(reply) == [4], "the newest session is still listed"
    assert _NOTE.search(reply).groups() == ("1", "5", "4")
    assert _TITLE.search(reply).group(1) == "1"


def test_text_the_sanitizer_lengthens_is_still_fitted(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    # U+FB2C normalizes to three characters, so each title triples in the sent reply.
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    log = ConversationLog(base_dir=tmp_path / "sessions")
    for n in range(100):
        key = f"dashboard_s{n:03d}"
        log.append(key, "user", f"plan the review number {n}")
        log.set_title(key, "\ufb2c" * 100)
        _age(tmp_path, key, 1_700_000_000 + 60 * n)
    _gateway(monkeypatch, on_kas)
    reply = _sent(limit=100)
    assert len(reply) < on_kas["read_budget"], len(reply)
    assert _NOTE.search(reply), "rows were left out"
    assert _shown(reply) == list(range(99, 99 - len(_shown(reply)), -1))


def _redaction_passes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record the length of every text the tool hands to history redaction."""
    passes: list[int] = []
    real = mcp_core._redact_history_output

    def redact(text: str) -> str:
        passes.append(len(text))
        return real(text)

    monkeypatch.setattr(mcp_core, "_redact_history_output", redact)
    return passes


def test_a_fitted_listing_redacts_the_reply_four_times(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    _store(tmp_path, monkeypatch, 100, 200)
    _gateway(monkeypatch, on_kas)
    passes = _redaction_passes(monkeypatch)
    _assert_fitted(_sent(limit=100), on_kas["read_budget"], 100)
    assert len(passes) == 4, "the whole listing, the title alone, the sessions kept, one more"
    assert passes[1] < passes[2] < passes[3] < passes[0], passes


def test_a_listing_that_fits_its_budget_redacts_the_reply_once(
    tmp_path, monkeypatch: pytest.MonkeyPatch, on_kas: dict[str, Any]
) -> None:
    _store(tmp_path, monkeypatch, 100, 60)
    _gateway(monkeypatch, on_kas)
    passes = _redaction_passes(monkeypatch)
    reply = _sent(limit=100)
    assert len(reply) * 3 > on_kas["read_budget"], "long enough to be measured as sent"
    assert _shown(reply) == list(range(99, -1, -1)) and "left out" not in reply
    assert len(passes) == 1, passes
