"""A message that is only a prompt command the KAS session advertised reaches it as typed.

KAS (kiro-cli's v3 engine) lists a session's prompts in ``available_commands_update``:
its file prompts and the prompts of its connected MCP servers, an agent SOP among them,
each marked ``_meta.kiro.type: "prompt"`` and kept under its kebab-cased name with the
name as written in ``_meta.kiro.originalName``. The engine runs ``/<name>`` only when the
prompt text starts with it. The dashboard sends ``/agent-sop:canary`` as ordinary text,
after Crew's context, so the engine never runs the SOP and the model reads the words.

The doubles stop at the provider port: ``stream`` is the context-bearing prompt and
``stream_command`` is the raw command, which a KAS session sends as the whole
``session/prompt`` text (``providers/acp_turns.stream_command``). A real
``ContextBuilder`` builds the prompt, so the recorded text is what the engine is sent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state

from kiro_crew.acp import client_transport
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.client_transport import (
    ADVERTISED_COMMAND_NAME_MAX_CHARS,
    ADVERTISED_COMMANDS_MAX,
    bounded_commands,
)
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard.chat_runner import (
    _forwards_harness_command,
    _run_chat,
    effective_session_key,
)
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

SOP = "/agent-sop:canary"

# One row of each kind KAS lists, in the shape its ``available_commands_update`` sends.
SOP_PROMPT = {
    "name": "agent-sopcanary",
    "description": "Reply with one canary word",
    "input": {"hint": ""},
    "_meta": {"kiro": {"type": "prompt", "originalName": "agent-sop:canary"}},
}
CUSTOM_AGENT = {
    "name": "reviewer",
    "description": "Reviews a change",
    "input": {"hint": "task to delegate"},
    "_meta": {"kiro": {"type": "custom-agent", "originalName": "reviewer"}},
}
PROMPT_NAMED_TOOLS = {
    "name": "tools",
    "description": "A saved prompt that happens to be called tools",
    "input": {"hint": ""},
    "_meta": {"kiro": {"type": "prompt", "originalName": "tools"}},
}


@pytest.fixture(autouse=True)
def _no_spec_hooks(_floor_monkeypatch):
    """These doubles carry no spec projection to refresh."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner._prepare_spec_hooks",
        AsyncMock(return_value=([], False, None)),
    )

    async def _claimed(_sessions, _key, _agent, claimed, _claim):
        return claimed

    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner.reproject_claimed_session", _claimed
    )


def _named_like_the_prompt(kind: str) -> dict:
    """A *kind* row KAS lists under the SOP prompt's own kebab name."""
    return {**CUSTOM_AGENT, "name": SOP_PROMPT["name"], "_meta": {"kiro": {"type": kind}}}


def _context_builder(tmp_path):
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )


def _live(tmp_path, backend: str, advertised: list[dict], client: Any = None):
    """A chat whose live *backend* session advertised *advertised*; returns what it sent.

    The provider answers ``advertised_commands`` with the rows a client keeps of that
    frame (``client_transport.bounded_commands``). A real *client* is used as given,
    with only its two stream ports recorded.
    """
    if client is None:
        client = MagicMock(spec=AcpProvider)
        client.capabilities = capabilities_for(backend)
        client.manual_compact_unsupported_backend = None
        client.is_process_alive.return_value = True
        client.advertised_commands.return_value = bounded_commands(
            "sop-session", advertised, prompts_only=backend == ACP_BACKEND_KAS
        )
    sent: list[tuple[str, str]] = []

    def _recorder(channel: str):
        async def _record(msg, *_a, **_k):
            sent.append((channel, msg if isinstance(msg, str) else repr(msg)))
            return
            yield  # pragma: no cover - generator shape only

        return _record

    client.stream = _recorder("stream")
    client.stream_command = _recorder("stream_command")

    state = _make_state(tmp_path, context_builder=_context_builder(tmp_path))
    state.sessions.get_or_create = AsyncMock(return_value=(client, False, False))
    state.sessions.release = MagicMock()
    state.sessions.discard_conversation = AsyncMock(return_value=True)
    state.sessions.reset = AsyncMock(return_value=False)
    state.sessions.set_approval_policy = MagicMock()
    state.sessions.check_context_usage = MagicMock()
    state.sessions.record_failure = AsyncMock()
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.is_yolo_active = MagicMock(return_value=False)
    state._background_tasks = set()
    slot = state.get_or_create_slot("sop-slash-slot")
    state.sessions._sessions = {effective_session_key(slot): SimpleNamespace(provider=client)}
    state.sessions.get_provider = MagicMock(return_value=client)
    state.sessions.is_provider_alive = AsyncMock(return_value=True)
    return state, slot, sent


def _shown(sent: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """*sent* with each text cut to its first and last 70 characters, for a failure message."""
    return [(ch, t if len(t) < 160 else f"{t[:70]!r} ... {t[-70:]!r}") for ch, t in sent]


class TestOnlyTheCommand:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("message", [SOP, "/agent-sopcanary"])
    async def test_an_advertised_prompt_reaches_kas_as_the_command(self, tmp_path, message):
        """RED on main: the command goes out through ``stream`` behind Crew's context."""
        state, slot, sent = _live(tmp_path, ACP_BACKEND_KAS, [SOP_PROMPT])

        await _run_chat(state, slot, message)

        assert sent == [("stream_command", message)], _shown(sent)

    @pytest.mark.asyncio
    async def test_claude_already_gets_it_raw(self, tmp_path):
        state, slot, sent = _live(tmp_path, ACP_BACKEND_CLAUDE, [SOP_PROMPT])

        await _run_chat(state, slot, SOP)

        assert sent == [("stream_command", SOP)], _shown(sent)


class TestNearbyInputsKeepTheirPath:
    """What the fix must leave as it is on main."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "message, advertised",
        [
            # Text after the command: not shown to run on the engine, so it stays text.
            (f"{SOP} fix the build", [SOP_PROMPT]),
            # A name the session did not advertise.
            ("/agent-sop:other", [SOP_PROMPT]),
            # A custom agent runs the task under its own model, tools and permissions.
            ("/reviewer", [CUSTOM_AGENT]),
            # A skill, steering file or agent listed under the prompt's own name could
            # take the lookup.
            *(
                (SOP, [SOP_PROMPT, _named_like_the_prompt(kind)])
                for kind in ("skill", "steering", "custom-agent")
            ),
        ],
    )
    async def test_kas_keeps_it_as_text_behind_the_context(self, tmp_path, message, advertised):
        state, slot, sent = _live(tmp_path, ACP_BACKEND_KAS, advertised)

        await _run_chat(state, slot, message)

        assert [ch for ch, _ in sent] == ["stream"], _shown(sent)
        text = sent[0][1]
        assert not text.startswith(message.split()[0]), _shown(sent)
        assert text.rstrip().endswith(message), _shown(sent)

    @pytest.mark.asyncio
    async def test_a_crew_command_keeps_the_dashboard_answer_when_a_prompt_shares_its_name(
        self, tmp_path
    ):
        """``/tools trust x`` would change a tool grant; the dashboard answers it."""
        state, slot, sent = _live(tmp_path, ACP_BACKEND_KAS, [PROMPT_NAMED_TOOLS])

        await _run_chat(state, slot, "/tools trust x")

        assert sent == [], _shown(sent)
        assert any(
            "doesn't work with KAS" in m.get("content", "") for m in slot.messages
        ), slot.messages

    @pytest.mark.asyncio
    async def test_a_kiro_cli_only_command_keeps_the_dashboard_answer(self, tmp_path):
        """``/plan`` is answered on KAS by the dashboard, a prompt of that name or not."""
        plan = {**SOP_PROMPT, "name": "plan", "_meta": {"kiro": {"type": "prompt"}}}
        state, slot, sent = _live(tmp_path, ACP_BACKEND_KAS, [plan])

        await _run_chat(state, slot, "/plan")

        assert ("stream_command", "/plan") not in sent, _shown(sent)

    @pytest.mark.asyncio
    async def test_the_users_own_quick_prompt_of_that_name_stays_a_macro(
        self, tmp_path, monkeypatch
    ):
        home = tmp_path / "home"
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        (home / ".kiro" / "prompts").mkdir(parents=True)
        (home / ".kiro" / "prompts" / "cr.md").write_text(
            "---\nslash_command: true\n---\nReview {arg}.\n", encoding="utf-8"
        )
        state, slot, sent = _live(tmp_path, ACP_BACKEND_KAS, [{**SOP_PROMPT, "name": "cr"}])

        await _run_chat(state, slot, "/cr")

        assert [ch for ch, _ in sent] == ["stream"], _shown(sent)

    @pytest.mark.asyncio
    async def test_a_session_that_is_not_alive_lends_no_list(self, tmp_path):
        state, _slot, _sent = _live(tmp_path, ACP_BACKEND_KAS, [SOP_PROMPT])
        state.sessions.is_provider_alive = AsyncMock(return_value=False)

        with patch(
            "kiro_crew.dashboard.chat_runner.select_provider_backend",
            return_value=ACP_BACKEND_KAS,
        ):
            assert not await _forwards_harness_command(
                state, "dashboard:sop-slash-slot", SOP, cc_provider=False, message=SOP
            )

    @pytest.mark.asyncio
    async def test_an_apps_turn_keeps_it_as_text(self, tmp_path):
        """An app's send was judged when it arrived, maybe on a cold session, so the
        turn that runs it once the session is live never forwards it."""
        state, slot, sent = _live(tmp_path, ACP_BACKEND_KAS, [SOP_PROMPT])

        await _run_chat(state, slot, SOP, _turn_actor="app")

        assert [ch for ch, _ in sent] == ["stream"], _shown(sent)

    @pytest.mark.asyncio
    async def test_a_turn_restored_from_disk_keeps_it_as_text(self, tmp_path):
        """A restored entry names no actor, so it may be an app's: it stays text."""
        state, slot, sent = _live(tmp_path, ACP_BACKEND_KAS, [SOP_PROMPT])

        await _run_chat(state, slot, SOP, _turn_provenance_restored=True)

        assert [ch for ch, _ in sent] == ["stream"], _shown(sent)

    @pytest.mark.asyncio
    async def test_kiro_cli_v2_keeps_it_as_text(self, tmp_path):
        """Its command channel runs only kiro-cli's own command names."""
        state, slot, sent = _live(tmp_path, ACP_BACKEND_KIRO, [SOP_PROMPT])

        await _run_chat(state, slot, SOP)

        assert [ch for ch, _ in sent] == ["stream"], _shown(sent)


def _advertising_frame(commands: list[dict] | None = None) -> JsonRpcMessage:
    return JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": "kas-session-1",
            "update": {
                "sessionUpdate": "available_commands_update",
                "availableCommands": [SOP_PROMPT, CUSTOM_AGENT] if commands is None else commands,
            },
        },
    )


def _kas_long_list() -> list[dict]:
    """A list in the order KAS sends it: every custom agent, then every skill, then the
    prompts. The counts are a live capture's (205 agents, 340 skills, 18 prompts); the
    names are made up."""
    rows = [
        {"name": f"{kind}-{i}", "description": "", "_meta": {"kiro": {"type": kind}}}
        for kind, count in (("custom-agent", 205), ("skill", 340))
        for i in range(count)
    ]
    prompts = [
        {**SOP_PROMPT, "name": name, "_meta": {"kiro": {"type": "prompt", "originalName": name}}}
        for name in (f"prompt-{i}" for i in range(18))
    ]
    return rows + prompts


def _kept_if_kas(backend: str) -> list[dict[str, str]]:
    rows = bounded_commands("kas-session-1", [SOP_PROMPT, CUSTOM_AGENT], prompts_only=True)
    return rows if backend == ACP_BACKEND_KAS else []


def _provider(handle: AcpSessionHandle) -> AcpSessionProvider:
    return AcpSessionProvider(handle, handle._runtime)


async def _between_turns(backend: str) -> AcpSessionHandle:
    """A handle whose queue held the frame between turns, after one prompt ran the
    pre-turn drain over it; the fake engine refuses the prompt itself."""
    handle = _shared_handle(backend)
    handle._queue.put_nowait(_advertising_frame())
    handle._runtime.send_request = AsyncMock(side_effect=RuntimeError("no engine"))
    gen = handle.prompt("hi", timeout=FALLBACK_TIMEOUT_SECS)
    with pytest.raises(RuntimeError, match="no engine"):
        await finished(gen.__anext__(), "the prompt the fake engine refuses")
    await gen.aclose()
    assert handle._queue.empty()
    return handle


def _shared_handle(backend: str) -> AcpSessionHandle:
    """A shared-runtime handle on a fake runtime of *backend*."""
    runtime = MagicMock(spec=AcpRuntime)
    runtime.acp_backend = backend
    runtime._session_harness_states = {}
    return AcpSessionHandle("kas-session-1", asyncio.Queue(), runtime)


async def _kas_client_after(commands: list[dict]) -> AcpClient:
    """A per-chat KAS client that has read one ``available_commands_update`` of *commands*."""
    message = _advertising_frame(commands)
    frame = {"jsonrpc": "2.0", "method": message.method, "params": message.params}
    client = AcpClient(acp_backend=ACP_BACKEND_KAS)
    reader = asyncio.StreamReader()
    reader.feed_data((json.dumps(frame) + "\n").encode())
    client._process = SimpleNamespace(stdout=reader, returncode=None)
    client._session_id = "kas-session-1"
    assert await client._read_message() is not None
    return client


class TestKasKeepsWhatItAdvertised:
    @pytest.mark.asyncio
    async def test_a_kas_client_keeps_the_prompt_rows(self):
        """RED on main: only claude's list is kept, so a KAS chat has none to read."""
        client = await _kas_client_after([SOP_PROMPT, CUSTOM_AGENT])

        assert "agent-sopcanary" in {row["name"] for row in client.advertised_commands()}

    def test_a_shared_runtime_kas_session_keeps_them_on_its_handle(self):
        """RED on main: the shared runtime's handle dropped the list, so the chat's
        ``AcpSessionProvider`` had none to give the slash gate."""
        runtime = MagicMock(spec=AcpRuntime)
        runtime.acp_backend = ACP_BACKEND_KAS
        runtime._session_harness_states = {}
        handle = AcpSessionHandle("kas-session-1", asyncio.Queue(), runtime)
        frame = JsonRpcMessage(
            method="session/update",
            params={
                "sessionId": "kas-session-1",
                "update": {
                    "sessionUpdate": "available_commands_update",
                    "availableCommands": [SOP_PROMPT, CUSTOM_AGENT],
                },
            },
        )

        assert handle._handle_update(frame) == []

        rows = AcpSessionProvider(handle, runtime).advertised_commands()
        assert rows == _kept_if_kas(ACP_BACKEND_KAS)
        # The slash gate reads nothing else, so the custom agent is not kept.
        assert {row["name"]: row.get("type") for row in rows} == {"agent-sopcanary": "prompt"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_KIRO], ids=["kas", "kiro"])
    async def test_the_init_drain_keeps_them_on_a_kas_handle_only(self, backend):
        """RED before the init drain read it: KAS sends the list after the
        ``session/new`` answer, where only ``drain_init`` reads it."""
        handle = _shared_handle(backend)
        handle._queue.put_nowait(_advertising_frame())
        # The runtime's end-of-stream marker ends the drain without a quiet wait.
        handle._queue.put_nowait(None)

        await finished(handle.drain_init(no_report_ceiling=0), "the init drain")

        assert handle._queue.get_nowait() is None and handle._queue.empty()
        assert _provider(handle).advertised_commands() == _kept_if_kas(backend)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_KIRO], ids=["kas", "kiro"])
    async def test_the_pre_turn_drain_keeps_them_on_a_kas_handle_only(self, backend):
        """RED before the pre-turn drain read it: KAS re-sends the list after each
        prompt's answer, and the next prompt's drain discarded it as state."""
        handle = await _between_turns(backend)

        assert _provider(handle).advertised_commands() == _kept_if_kas(backend)

    @pytest.mark.asyncio
    async def test_a_prompt_kas_advertised_between_turns_runs_as_the_command(self, tmp_path):
        """RED before the pre-turn drain read it: the shared runtime's provider had no
        list, so the next turn sent ``/agent-sop:canary`` as text behind the context."""
        handle = await _between_turns(ACP_BACKEND_KAS)
        provider = _provider(handle)
        provider.is_process_alive = MagicMock(return_value=True)  # type: ignore[method-assign]
        state, slot, sent = _live(tmp_path, ACP_BACKEND_KAS, [], client=provider)

        await _run_chat(state, slot, SOP)

        assert sent == [("stream_command", SOP)], _shown(sent)

    def test_a_handle_keeps_every_prompt_kas_lists_after_its_agents_and_skills(self, caplog):
        """RED on main: the bound kept the first 256 rows, all custom agents and skills,
        so none of the prompts KAS lists last was kept, and each update said 307 rows
        were left out although the gate reads none of them."""
        handle = _shared_handle(ACP_BACKEND_KAS)

        with caplog.at_level("WARNING", logger="kiro_crew.acp.client"):
            assert handle._handle_update(_advertising_frame(_kas_long_list())) == []

        rows = _provider(handle).advertised_commands()
        assert [(row["name"], row["type"]) for row in rows] == [
            (f"prompt-{i}", "prompt") for i in range(18)
        ]
        assert _warned(caplog, {"kas-session-1"}) == []

    @pytest.mark.asyncio
    async def test_a_client_keeps_every_prompt_of_a_long_list_too(self):
        """RED on main: as on the shared runtime's handle."""
        client = await _kas_client_after(_kas_long_list())

        assert [row["name"] for row in client.advertised_commands()] == [
            f"prompt-{i}" for i in range(18)
        ]

    @pytest.mark.asyncio
    async def test_the_last_prompt_of_a_long_list_runs_as_the_command(self, tmp_path):
        """RED on main: the prompt fell past the bound, so ``/prompt-17`` went out as
        text behind Crew's context."""
        handle = _shared_handle(ACP_BACKEND_KAS)
        handle._handle_update(_advertising_frame(_kas_long_list()))
        provider = _provider(handle)
        provider.is_process_alive = MagicMock(return_value=True)  # type: ignore[method-assign]
        state, slot, sent = _live(tmp_path, ACP_BACKEND_KAS, [], client=provider)

        await _run_chat(state, slot, "/prompt-17")

        assert sent == [("stream_command", "/prompt-17")], _shown(sent)

    def test_a_name_another_row_shares_past_the_bound_is_no_prompt(self):
        """The clash is read over the whole list, not only the rows the bound keeps."""
        filler = [
            {"name": f"skill-{i}", "_meta": {"kiro": {"type": "skill"}}}
            for i in range(ADVERTISED_COMMANDS_MAX - 1)
        ]
        rows = [SOP_PROMPT, *filler, _named_like_the_prompt("custom-agent")]

        kept = bounded_commands("kas-session-1", rows)

        assert len(kept) == ADVERTISED_COMMANDS_MAX
        assert kept[0]["name"] == SOP_PROMPT["name"]
        assert "type" not in kept[0]
        assert bounded_commands("kas-session-1", rows, prompts_only=True) == []

    def test_a_row_whose_name_is_not_text_is_skipped(self):
        rows = [{"name": ["agent-sopcanary"], "_meta": {"kiro": {"type": "skill"}}}, SOP_PROMPT]

        [kept] = bounded_commands("kas-session-1", rows)

        assert kept["type"] == "prompt"

    def test_a_prompt_row_keeps_its_original_name_within_the_name_bound(self):
        over = "x" * (ADVERTISED_COMMAND_NAME_MAX_CHARS + 1)
        row = {**SOP_PROMPT, "_meta": {"kiro": {"type": "prompt", "originalName": over}}}

        [kept, kept_over] = bounded_commands("kas-session-1", [SOP_PROMPT, row])

        assert kept["original_name"] == "agent-sop:canary"
        assert kept_over["type"] == "prompt"
        assert "original_name" not in kept_over


_OMISSION_LINE = re.compile(
    r"session (?P<session>\S+) advertised (?P<count>\d+) command\(s\) "
    r"(?:past the \d+ kept|with a name over \d+ characters);"
)


def _warned(caplog, sessions: set[str]) -> list[tuple[str, str]]:
    """The session and count of each omission WARNING the bound logged for *sessions*,
    in order. Any other record (another logger, or a warning a background worker logs
    meanwhile) is not one."""
    said = []
    for record in caplog.records:
        line = _OMISSION_LINE.match(record.getMessage())
        if (
            record.name == "kiro_crew.acp.client"
            and record.levelno == logging.WARNING
            and line is not None
            and line["session"] in sessions
        ):
            said.append((line["session"], line["count"]))
    return said


class TestWhatTheBoundLeavesOutIsSaidOncePerSession:
    """A session re-sends its list (KAS after each prompt's answer, claude after its
    first prompt), and each update replaces the last."""

    def test_a_resent_list_is_said_once_and_again_only_when_it_drops_more(self, caplog):
        """RED on main: each update of the same list said it again."""

        def rows(over: int) -> list[dict]:
            return [{"name": f"c{i}"} for i in range(ADVERTISED_COMMANDS_MAX + over)]

        with caplog.at_level("WARNING", logger="kiro_crew.acp.client"):
            for session_id, over in (("s-1", 5), ("s-1", 5), ("s-1", 3), ("s-1", 7), ("s-2", 5)):
                assert len(bounded_commands(session_id, rows(over))) == ADVERTISED_COMMANDS_MAX

        assert _warned(caplog, {"s-1", "s-2"}) == [("s-1", "5"), ("s-1", "7"), ("s-2", "5")]

    def test_an_overlong_name_is_said_once_per_session_too(self, caplog):
        """RED on main: as above, for a name over its bound."""
        rows = [{"name": "n" * (ADVERTISED_COMMAND_NAME_MAX_CHARS + 1)}, {"name": "short"}]

        with caplog.at_level("WARNING", logger="kiro_crew.acp.client"):
            for _ in range(3):
                assert bounded_commands("s-1", rows) == [{"name": "short", "description": ""}]

        assert _warned(caplog, {"s-1"}) == [("s-1", "1")]

    def test_at_the_bound_a_growing_session_keeps_what_the_others_were_told(
        self, caplog, monkeypatch
    ):
        """RED on e2335be59e4c: a larger drop at the bound cleared the whole memo, so
        every other session's unchanged resend was said again. Now a held key is updated
        in place, and only a new key evicts one entry, the oldest."""
        monkeypatch.setattr(client_transport, "_SAID_OMITTED_MAX", 3)

        def rows(over: int) -> list[dict]:
            return [{"name": f"c{i}"} for i in range(ADVERTISED_COMMANDS_MAX + over)]

        sends = [("s-1", 1), ("s-2", 1), ("s-3", 1), ("s-1", 2), ("s-2", 1), ("s-3", 1)]
        # A new session at the bound evicts the oldest key (s-1) and nothing else.
        sends += [("s-4", 1), ("s-3", 1), ("s-1", 2)]
        with caplog.at_level("WARNING", logger="kiro_crew.acp.client"):
            for session_id, over in sends:
                bounded_commands(session_id, rows(over))

        assert _warned(caplog, {"s-1", "s-2", "s-3", "s-4"}) == [
            ("s-1", "1"),
            ("s-2", "1"),
            ("s-3", "1"),
            ("s-1", "2"),
            ("s-4", "1"),
            ("s-1", "2"),
        ]
