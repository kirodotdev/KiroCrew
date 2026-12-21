"""Each gateway status row composed outside the dashboard carries its notice token.

These rows build their text from another component's output -- an exception, a
containment-change phrase, a start error, a formatter's card -- so the dashboard
could not localize them from a bare English ``content``. Each now ships a
``meta["notice"]`` token (and, where its copy interpolates values,
``meta["notice_args"]``), so the frontend renders the fixed frame in the reader's
language and the variable part verbatim inside it.

One assertion per row KIND, each RED on origin/main (the token does not exist
there). ``test_transient_notice_parity.py`` separately pins every token against
the frontend table and every wording against the LEGACY pattern it maps to.
"""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.testing.wait import default_timeout


class _Slot:
    """Captures ``append`` calls; the row families here read nothing else off it."""

    def __init__(self, key: str = "s1", messages=None):
        self.key = key
        self.messages = list(messages or [])
        self.appended: list[dict] = []

    def append(self, role, content, cls, ts="", *, broadcast=True, meta=None):
        row = {"role": role, "content": content, "cls": cls, "meta": meta}
        self.appended.append(row)
        self.messages.append(row)

    # turn_marker reconcile touches these; the no-row branch never runs here.
    def __getattr__(self, _name):  # pragma: no cover - only hit by unused attrs
        return None


def _notice(row: dict) -> str | None:
    meta = row["meta"] or {}
    return meta.get(gn.GATEWAY_NOTICE_META_KEY)


def _args(row: dict) -> dict:
    return (row["meta"] or {}).get(gn.GATEWAY_NOTICE_ARGS_KEY, {})


def test_turn_timeout_notice_tokens_and_args() -> None:
    from kiro_crew.dashboard import turn_dispatch as td

    text, token, args = td.turn_timeout_notice(600, None, td.TURN_LIMIT_GLOBAL)
    assert token == gn.GATEWAY_NOTICE_TURN_TIMEOUT
    # Structured args: a NUMBER plus a unit key, so the frontend words the limit
    # with its own plural keys. The English content still reads "10-minute".
    assert args["limit_value"] == 10
    assert args["limit_unit"] == "minute"
    assert args["limit_scope"] == td.TURN_LIMIT_GLOBAL
    assert "10-minute" in text
    # No pre-worded English limit/hint rides in the args any more.
    assert "limit" not in args and "hint" not in args

    _t2, token2, args2 = td.turn_timeout_notice(5400, "timeout", td.TURN_LIMIT_SESSION)
    assert token2 == gn.GATEWAY_NOTICE_TURN_TIMEOUT_NATIVE_PENDING
    assert args2["limit_value"] == 1.5
    assert args2["limit_unit"] == "hour"
    assert args2["limit_scope"] == td.TURN_LIMIT_SESSION
    assert "1.5-hour" in _t2


def test_background_turn_abandoned_notice_token_and_args() -> None:
    from kiro_crew.dashboard import turn_dispatch as td

    text, token, args = td.background_turn_abandoned_notice(120)
    assert token == gn.GATEWAY_NOTICE_BACKGROUND_TURN_ABANDONED
    # A NUMBER, not the English "2 minutes": the frontend words the plural.
    assert args == {"waited_minutes": 2}
    assert "2 minutes" in text


def test_finish_turn_task_abandoned_call_site_carries_its_token() -> None:
    # Pins the CALL SITE, not just the helper: finish_turn_task must stamp the
    # abandoned-turn card's notice token + args on the appended row. Removing the
    # meta from this append (buluoray's mutation) makes this fail, where the
    # helper-return test above would stay green.
    from kiro_crew.dashboard import turn_dispatch as td

    class _DoneTask:
        def cancelled(self) -> bool:
            return False

        def exception(self):
            return td.BackgroundTurnAbandoned(120.0, cap=4)

    class _State:
        def __init__(self) -> None:
            self._background_tasks: set = set()
            self.pushed = 0

        def push_slots_update(self) -> None:
            self.pushed += 1

    slot = _Slot()
    # timeout_secs is never read on this branch (BackgroundTurnAbandoned returns
    # before the ceiling path); pull it from the test clock so the duration seam
    # is not a bare literal.
    td.finish_turn_task(_State(), slot, _DoneTask(), timeout_secs=default_timeout())

    (row,) = slot.appended
    assert _notice(row) == gn.GATEWAY_NOTICE_BACKGROUND_TURN_ABANDONED
    assert _args(row) == {"waited_minutes": 2}


def test_close_interruption_row_carries_its_token() -> None:
    from kiro_crew.dashboard.slot_persistence import turn_marker as tm

    slot = _Slot()
    assert tm.record_close_interruption(slot) is True
    (row,) = slot.appended
    assert _notice(row) == gn.GATEWAY_NOTICE_TURN_INTERRUPTED_CLOSE
    # The kind the reconcile already stamped is preserved beside the token.
    assert row["meta"]["kind"] == tm._CLOSE_INTERRUPTION_KIND


def test_meta_shape_for_composed_rows() -> None:
    # The composed families interpolate values; each rides under notice_args.
    dropped = gn.gateway_notice_meta(
        gn.GATEWAY_NOTICE_SEND_DROPPED, target="s2", change="a constraint changed", excerpt=""
    )
    assert dropped[gn.GATEWAY_NOTICE_META_KEY] == "send_dropped"
    assert dropped[gn.GATEWAY_NOTICE_ARGS_KEY] == {
        "target": "s2",
        "change": "a constraint changed",
        "excerpt": "",
    }
    eager = gn.gateway_notice_meta(
        gn.GATEWAY_NOTICE_EAGER_SPAWN_STOPPED, failures=3, detail="BootError"
    )
    assert eager[gn.GATEWAY_NOTICE_ARGS_KEY] == {"failures": 3, "detail": "BootError"}
    # A frame-only row carries the token alone, no args.
    assert gn.gateway_notice_meta(gn.GATEWAY_NOTICE_TURN_FAILED_BEFORE_START) == {
        gn.GATEWAY_NOTICE_META_KEY: "turn_failed_before_start"
    }


def test_note_failed_before_the_try_tokenizes_both_variants() -> None:
    from kiro_crew.dashboard.chat_turn.queue_cycle import (
        TURN_FAILED_META,
        _note_failed_before_the_try,
        _TurnExit,
    )

    plain = _Slot()
    exit_plain = _TurnExit()
    _note_failed_before_the_try(plain, exit_plain)
    (row,) = plain.appended
    assert _notice(row) == gn.GATEWAY_NOTICE_TURN_FAILED_BEFORE_START
    assert row["meta"][TURN_FAILED_META] is True

    cmd = _Slot()
    exit_cmd = _TurnExit()
    exit_cmd.local_command = "/status"
    _note_failed_before_the_try(cmd, exit_cmd)
    (row2,) = cmd.appended
    assert _notice(row2) == gn.GATEWAY_NOTICE_LOCAL_COMMAND_FAILED_BEFORE_START
    assert _args(row2) == {"command": "/status"}
    assert row2["meta"][TURN_FAILED_META] is True


# --- Every tokenized KIND maps its exact wording to its token, via the frontend
# --- LEGACY table (the same resolution the dashboard does for a pre-token row on
# --- disk). Red on main: these tokens are absent there. Covers the kinds whose
# --- append content the parity literal-site scan skips (a concatenation, a local
# --- variable), so each still has a dedicated per-kind assertion here.
def _legacy_token_of(text: str) -> str | None:
    import re
    from pathlib import Path

    fe = Path(__file__).resolve().parents[1] / "website/src/pages/chat/gatewayNotice.ts"
    body = re.search(
        r"^const LEGACY\b[^=]*=\s*\[(?P<body>.*?)^\]",
        fe.read_text(encoding="utf-8"),
        re.DOTALL | re.MULTILINE,
    ).group("body")
    for src, token in re.findall(r"re:\s*/(\^.*?\$)/u,\s*token:\s*'([a-z_]+)'", body):
        if re.compile(src.replace("(?<", "(?P<")).match(text):
            return token
    return None


def test_every_tokenized_kind_maps_its_wording_to_its_token() -> None:
    cases = {
        # steer_queue
        "⚠️ Queued message dropped: a mirror became unverified after it was queued, so the "
        "authorization that admitted it no longer holds.": "queued_message_dropped",
        # delivery_containment, both sender notices
        "⚠️ Message you sent to s2 was dropped before it ran: a constraint changed after it "
        "was queued, so the authorization that admitted it no longer holds. It was not "
        'delivered and will not run. Text: "hi"': "send_dropped",
        "⚠️ Message you sent to s2 was discarded before it ran: it was cancelled from that "
        "session's queue. It was not delivered and will not run.": "send_discarded",
        # eager_spawn
        "This chat's agent failed to start 3 times in a row, so it will not be started again "
        "in the background. Send a message to try again. Last error: BootError": "eager_spawn_stopped",
        # turn_marker, both reconcile rows
        "This turn was interrupted when the app restarted. Review the partial output above, "
        "then resume to continue.": "turn_interrupted_restart",
        "This turn was interrupted when its chat was closed. Review the partial output above, "
        "then resume to continue.": "turn_interrupted_close",
        # crew_runtime_session
        "This crew's turn never started: it waited for a free background-turn slot and gave "
        "up. Nothing ran and nothing was rolled back. The crew gets another turn on its next "
        "signal or idle cycle; raise `dashboard.max_background_turns` if the fleet is queueing "
        "at the cap.": "crew_turn_no_permit",
        # turn_dispatch, both cards
        "⏱️ This turn hit the 10-minute limit and was stopped. Work already written to disk is "
        "still there — nothing was rolled back. Send a message to continue from where it "
        "stopped. To allow longer turns, raise it in Settings.": "turn_timeout",
        "⏱️ This turn never started: it waited 2 minutes for a free background-turn slot and "
        "gave up. Nothing ran and nothing was rolled back; the next message or loop cycle "
        "starts a new turn. If turns keep queueing at the cap, raise "
        "`dashboard.max_background_turns`.": "background_turn_abandoned",
        # turn_failures capability card
        "capability_tool_limits_unsupported: This crew member's saved capabilities turn off "
        "single tools on an MCP server. The backend its chats run on (agent.member_acp_backend) "
        "cannot turn off single tools, so they would be on. On the member's Capabilities page, "
        "turn the whole server off or turn those tools back on, then start a new "
        "chat.": "capability_tool_limits_unsupported",
    }
    for text, token in cases.items():
        assert _legacy_token_of(text) == token, (token, text)


def test_stay_english_rows_are_not_tokenized() -> None:
    # The pure-exception / formatter-output rows keep their English with a
    # documented reason, so their wording maps to NO token.
    assert _legacy_token_of("Some provider SDK exception text") is None
    assert (
        _legacy_token_of("Clip can't run here: its agent runs only on the KAS or Kiro backend.")
        is None
    )


# --- The ACP handle's auto-rejected sub-agent permission notice, appended by
# --- native_cards before the sub-agent's card exists. Red on main: the handler
# --- ignored the reason there, so the row had no token. The event is built as a
# --- namespace (the handler reads attributes only) and the reason and token are
# --- their wire values, so the parent commit fails on the assertions.
def _untracked_subagent_turn(slot: _Slot):
    from types import SimpleNamespace

    return SimpleNamespace(
        slot=slot, _native_tc_card={}, _native_tracker={}, _native_child_tc=set()
    )


def _activity(text: str, reason: str = "", title: str = ""):
    from types import SimpleNamespace

    from kiro_crew.acp.types import EVENT_SUBAGENT_ACTIVITY

    return SimpleNamespace(
        kind=EVENT_SUBAGENT_ACTIVITY,
        sub_session_id="child-a",
        tool_call_id="",
        text=text,
        title=title,
        auto_reject_reason=reason,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "phrase", "token"),
    [
        ("stranded_between_turns", "stranded between turns", "permission_auto_rejected_stranded"),
        (
            "missing_security_context",
            "missing security context",
            "permission_auto_rejected_no_security_context",
        ),
    ],
)
async def test_auto_rejected_permission_notice_carries_its_token(reason, phrase, token) -> None:
    import asyncio

    from kiro_crew.dashboard.chat_turn.native_cards import _on_subagent_activity

    slot = _Slot()
    text = f"Blocked: permission auto-rejected ({phrase}): Running: sha256sum x"
    event = _activity(text, reason, "Running: sha256sum x")
    await asyncio.wait_for(
        _on_subagent_activity(_untracked_subagent_turn(slot), event),
        timeout=default_timeout(),
    )
    (row,) = slot.appended
    assert row["role"] == "notice"
    assert row["content"] == text
    assert _notice(row) == token
    assert _args(row) == {"tool": "Running: sha256sum x"}


@pytest.mark.asyncio
async def test_reasonless_rejection_notice_stays_tokenless() -> None:
    import asyncio

    from kiro_crew.dashboard.chat_turn.native_cards import _on_subagent_activity

    slot = _Slot()
    await asyncio.wait_for(
        _on_subagent_activity(
            _untracked_subagent_turn(slot), _activity("Blocked: some other refusal")
        ),
        timeout=default_timeout(),
    )
    (row,) = slot.appended
    assert row["content"] == "Blocked: some other refusal"
    assert row["meta"] is None


# --- Where a harness behind the Windows harness mask can write, said before its card.
def _provider(backend: str):
    from types import SimpleNamespace

    from kiro_crew.agent_sdk.capabilities import capabilities_for

    return SimpleNamespace(capabilities=capabilities_for(backend))


def _ask(kind: str = "edit", server: str = ""):
    from types import SimpleNamespace

    return SimpleNamespace(tool_kind=kind, mcp_server_name=server)


def _saved_chat(base_dir, key: str = "dashboard:s1"):
    """The log of a chat with a metadata line, as its first turn leaves it."""
    from kiro_crew.history import ConversationLog

    log = ConversationLog(base_dir=base_dir)
    log.update_metadata(key, {"title": "probe"})
    return log


@pytest.mark.asyncio
async def test_write_limit_is_said_once_per_chat_and_harness(tmp_path, monkeypatch) -> None:
    import asyncio

    from kiro_crew.dashboard.harness_notice_rows import note_write_limit

    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    slot, log = _Slot(), await asyncio.to_thread(_saved_chat, tmp_path)
    # OpenCode's own ask for a path outside the project arrives as kind "other".
    for kind in ("other", "execute"):
        await note_write_limit(slot, _provider("opencode"), _ask(kind), log, read_only=False)
    # After a restart: a new log, and a slot whose loaded window lost the row.
    restored, log = _Slot(), await asyncio.to_thread(_saved_chat, tmp_path)
    for backend in ("opencode", "codex", "codex"):
        await note_write_limit(restored, _provider(backend), _ask(), log, read_only=False)
    assert [[(_notice(row), _args(row)) for row in s.appended] for s in (slot, restored)] == [
        [(gn.GATEWAY_NOTICE_HARNESS_WRITE_LIMIT, {"harness": "OpenCode"})],
        [(gn.GATEWAY_NOTICE_HARNESS_WRITE_LIMIT, {"harness": "OpenAI Codex"})],
    ]
    said = slot.appended[0]["content"]
    assert "OpenCode is set up to write in this chat's project folder." in said
    assert "Approving can't make a protected folder, such as your user folder, writable." in said


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("windows", "backend", "ask", "read_only"),
    [
        (False, "opencode", _ask(), False),
        (True, "claude", _ask(), False),
        (True, "opencode", _ask("read"), False),
        (True, "opencode", _ask(server="github"), False),
        (True, "opencode", _ask("execute"), True),
    ],
)
async def test_write_limit_is_silent_where_it_does_not_apply(
    tmp_path, monkeypatch, windows, backend, ask, read_only
) -> None:
    import asyncio

    from kiro_crew.dashboard.harness_notice_rows import note_write_limit

    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    slot, log = _Slot(), await asyncio.to_thread(_saved_chat, tmp_path)
    await note_write_limit(slot, _provider(backend), ask, log, read_only=read_only)
    assert slot.appended == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "writable", "expected"),
    [
        ("", True, ["notice", "permission"]),
        ("git rev-parse HEAD", True, ["permission"]),
        # The chat's metadata line cannot be written: no row, and the card still comes.
        ("", False, ["permission"]),
    ],
)
async def test_the_write_limit_row_comes_before_a_write_card_only(
    tmp_path, monkeypatch, command, writable, expected
) -> None:
    import asyncio
    import json
    from unittest.mock import MagicMock

    import dashboard_approval_helpers as h

    from kiro_crew.dashboard.chat import _run_chat

    monkeypatch.setattr(
        "kiro_crew.dashboard.harness_notice_rows.windows_write_limit", lambda b: b == "opencode"
    )
    state, client = h._make_state(tmp_path, context_builder=h._context_builder())
    client.capabilities = _provider("opencode").capabilities
    slot = h._make_slot("chat-1-limit")
    state.conversation_log = await asyncio.to_thread(_saved_chat, tmp_path, f"dashboard:{slot.key}")
    if not writable:
        failing = MagicMock(side_effect=OSError("read-only"))
        monkeypatch.setattr(state.conversation_log, "update_metadata_if", failing)
    ask = h._permission_event()
    if command:
        # A git read: the card's read-only flag stays empty for it, the row still waits.
        ask = h._permission_event(title=command, tool_kind="execute")
        ask.is_shell, ask.tool_input = True, json.dumps({"command": command})
    h._set_stream(client, [ask, h._complete_event()])
    answer = asyncio.create_task(h._answer_approval(slot, "req-1", "approved"))
    try:
        with h._patch_stats():
            await asyncio.wait_for(_run_chat(state, slot, "hello"), timeout=default_timeout())
    finally:
        await h._drain(answer)
    shown = [
        row["role"]
        for row in slot.messages
        if row["role"] == "permission"
        or (row.get("meta") or {}).get("notice") == gn.GATEWAY_NOTICE_HARNESS_WRITE_LIMIT
    ]
    assert shown == expected
