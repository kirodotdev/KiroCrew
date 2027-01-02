"""One Bot, N workers, one wake: what the Bot is told after the wake turn fails.

Real code: ``_run_chat`` for the workers, the Bot and the person, ``SessionManager``,
``ContextBuilder``, the ``mate_thread_wakes`` flush, the queue hand-off, the transcript.
Faked: only the ACP child's ``stream``. A provider error is built by the
repository's own ``_raise_acp_error`` from the wire frame in ``usage_limit_fakes``.

Order: the person's turn keeps the Bot busy while N workers finish -> that turn ends
-> the wake goes out and meets *failure* (``a+b``: its retry meets ``b``; *crossed*: a cleanup drops the row that wake started after, and the
person writes before its turn has ended) -> the failure is over -> the person writes 3 times.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import MagicMock, patch

from chat_runner_coverage_helpers import _complete, _runner_state
from real_data_home import refuse_real_home
from real_session_manager import fake_provider, real_sessions
from usage_limit_fakes import kas_402_error

from kiro_crew import members as members_mod
from kiro_crew.acp import request_limit_gate
from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, config_dir
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import (  # noqa: F401 - loaded before anything is patched
    chat,
    chat_handlers,
    chat_runner,
    mate_thread_wakes,
)
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.turn_dispatch import spawn_guarded_turn
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_stores import provision_member_memory
from kiro_crew.providers.base import LLMEvent
from kiro_crew.skills import SkillsLoader

BOT = "atlas"
BOUND = 60.0


def _error(kind: str) -> Exception:
    from kiro_crew.acp.transport_errors import AcpProcessDied, _raise_acp_error

    if kind == "process_died":
        return AcpProcessDied("kiro-cli exited")
    if kind == "usage_limit":
        frame, backend = kas_402_error(), "kas"
    else:
        frame = {"code": -32603, "message": "Internal error", "data": "HTTP 500 Server Error"}
        backend = "kas"
    try:
        _raise_acp_error(frame, backend=backend)
    except Exception as exc:  # noqa: BLE001 - the built error is the result
        assert bool(getattr(exc, "usage_limit", False)) is (kind == "usage_limit"), exc
        return exc
    raise AssertionError("no error raised")


class _Model:
    """The ACP child's stream: a worker answers its task, the Bot answers any prompt."""

    def __init__(self) -> None:
        self.failure: str | None = None  # what the Bot's next prompt meets
        self.then: list[str] = []  # what each prompt after that one meets
        self.started = asyncio.Event()  # the Bot's first turn reached the model
        self.gate = asyncio.Event()  # holds that turn open
        self.answered: list[str] = []  # Bot prompts the model answered
        self.refused: list[str] = []  # Bot prompts that met the failure
        self.on_refusal: list = []  # called once, before the first of them fails

    async def stream(self, prompt: str, **_kw):
        # The real transports' last steps before the write, whatever the prompt meets then.
        await request_limit_gate.before_send()
        request_limit_gate.going_out()
        if "WORKER-TASK-" in prompt:
            n = prompt.split("WORKER-TASK-")[1].split(".")[0]
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"WORKER-RESULT-{n}. All done.")
            yield _complete()
            return
        if self.failure:
            kind = self.failure
            if kind != "usage_limit":
                # One bad answer each; the limit lasts until its reset.
                self.failure = self.then.pop(0) if self.then else None
            self.refused.append(prompt)
            while self.on_refusal:
                self.on_refusal.pop()()
            raise _error(kind)
        self.answered.append(prompt)
        self.started.set()
        await asyncio.wait_for(self.gate.wait(), BOUND)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Understood.")
        yield _complete()


async def _until_idle(state) -> None:
    """Every turn, flush, queued retry and background job has ended."""
    for _ in range(200):
        tasks = [t for t in getattr(state, "_background_tasks", ()) if not t.done()]
        tasks += [
            t for t in (getattr(state, "_mate_wake_tasks", None) or {}).values() if not t.done()
        ]
        tasks += [s.task for s in state._slots.values() if s.task is not None and not s.task.done()]
        if not tasks:
            return
        await asyncio.wait_for(asyncio.wait(set(tasks)), BOUND)
    raise AssertionError("never idle")


def _send(state, slot, text: str) -> None:
    """What the dashboard's send handler does for a person's message on an idle chat."""
    slot.append("user", text, "msg msg-u")
    slot.task = spawn_guarded_turn(
        state, slot, chat_runner._run_chat(state, slot, text, _directive_user_origin=True)
    )


def _limit_rows(rows) -> int:
    return sum((m.get("meta") or {}).get("kind") == "usage_limit" for m in rows)


async def run(
    home: Path,
    failure: str | None,
    workers: int,
    *,
    follow: str = "message",
    crossed: bool = False,
) -> dict:
    refuse_real_home()
    # Everything below writes under these two; a link already in either may lead out.
    refuse_real_home(home, *home.rglob("*"), *config_dir().rglob("*"))
    cfg = KiroCrewConfig.load()
    cfg.agents[BOT] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    provision_member_memory(cfg, BOT)
    cfg.save()
    skills = SkillsLoader(skills_path=home / "skills", install_builtins=False)
    builder = ContextBuilder(
        memory=MemoryStore(workspace=home / "ws"),
        skills=skills,
        lessons=LessonStore(base_dir=home / "lessons"),
    )
    state, client = _runner_state(home, context_builder=builder)
    client.set_mcp_report_changed_hook = MagicMock()
    client.set_mcp_consent_hook = MagicMock()
    client.client.pop_pending_oauth_requests = MagicMock(return_value=[])
    # Synchronous on the real client: an AsyncMock child would leave a coroutine unawaited.
    client.client.reclaim = MagicMock()
    client.note_user_message = MagicMock()
    client.settings_withheld_reason = MagicMock(return_value="")
    client._handle = client._sess = client.provider = None  # the billing read walks these
    model = _Model()
    client.stream = model.stream
    client.stream_command = model.stream
    state.sessions = real_sessions(fake_provider(client))
    state.notify = MagicMock()
    push = MagicMock(wraps=state.notification_bus.push)
    state.notification_bus.push = push
    slug = members_mod.member_slug(BOT)
    key = members_mod.member_slot_key(slug)
    members_mod.write_dm_binding(slug, member=BOT, slot_key=key)
    bot = state.get_or_create_slot(key, agent=BOT, mode=members_mod.DM_SLOT_MODE)
    bot._titled = True

    writes = ["Are you there?"] if crossed else []
    after_card = chat_runner._note_cycle_start_failure

    def drop_start_row() -> None:
        start = mate_thread_wakes.limited._carried(state)[bot][1]
        bot.messages[:] = [m for m in bot.messages if m is not start]

    def card_written(*args, **kw) -> None:  # the first call after the error card is written
        while writes:
            bot.append("user", writes.pop(), "msg msg-u")
        after_card(*args, **kw)

    if crossed:
        model.on_refusal = [drop_start_row]

    with (
        patch.object(chat_runner, "_note_cycle_start_failure", card_written),
        patch.object(chat_runner, "sel", MagicMock()),
        # Only the back-off waits: the ladder itself is real.
        patch.object(chat_runner, "transient_retry_delay", lambda _n: 0.0),
    ):
        # 1. The Bot is busy with the person while its workers finish.
        _send(state, bot, "How is it going?")
        await asyncio.wait_for(model.started.wait(), BOUND)
        for n in range(1, workers + 1):
            worker = state.get_or_create_slot(f"chat-worker-{n}")
            worker._titled = True
            worker._created_by = bot.key
            worker._lineage_minted = True
            text = f"WORKER-TASK-{n}. Do it."
            worker.append("user", text, "msg msg-u")
            worker.task = spawn_guarded_turn(
                state, worker, chat_runner._run_chat(state, worker, text)
            )
            await asyncio.wait_for(asyncio.shield(worker.task), BOUND)
        waiting = len(mate_thread_wakes._pending(state).get(key, {}))
        assert waiting == workers, f"{waiting} of {workers} reports recorded"
        # 2. The Bot's turn ends; the one wake goes out and meets the failure.
        model.failure, *model.then = failure.split("+") if failure else [None]
        model.gate.set()
        await _until_idle(state)
        limit_rows = _limit_rows(bot.messages)
        saved = await asyncio.to_thread(state.conversation_log.read_messages, slot_history_key(bot))
        groups = [str(call.args[0].group_key or "") for call in push.call_args_list]
        bells = sum(group.startswith("turn-died:") for group in groups)
        owed = len(mate_thread_wakes._pending(state).get(key, {}))
        queued = len(bot._queue)
        error_kinds = [
            (m.get("meta") or {}).get("kind") for m in bot.messages if m.get("role") == "error"
        ]
        wake_prompts = [p for p in model.refused if "WORKER-RESULT-" in p]
        in_wake = sum(
            any(f"WORKER-RESULT-{n}." in p for p in wake_prompts) for n in range(1, workers + 1)
        )
        assert not writes and not model.on_refusal, "the crossing did not happen"
        # 3. The limit has reset.
        model.failure = None
        before = len(model.answered)
        if follow == "resume":
            await chat_handlers.continue_slot_turn(state, bot, directive_user_origin=True)
            await _until_idle(state)
        for text in ("Any news?", "What did the workers find?", "Anything else?"):
            _send(state, bot, text)
            await _until_idle(state)
        later = model.answered[before:]

    told = {
        n for n in range(1, workers + 1) if any(f"WORKER-RESULT-{n}." in p for p in model.answered)
    }
    told_once = sum(
        sum(f"WORKER-RESULT-{n}." in p for p in model.answered) == 1 for n in range(1, workers + 1)
    )
    rows = [str(m.get("content", "")) for m in bot.messages]
    rows += [
        str(m.get("content", ""))
        for m in await asyncio.to_thread(
            state.conversation_log.read_messages, slot_history_key(bot)
        )
    ]
    return {
        "failure": failure or "none",
        "workers": workers,
        "in_failed_wake": in_wake,
        "failed_wakes": len(wake_prompts),
        "error_kinds": error_kinds,
        "limit_rows": (limit_rows, _limit_rows(saved)),
        "bells": bells,
        "owed_after_wake": owed,
        "queued_after_wake": queued,
        "owed_at_end": len(mate_thread_wakes._pending(state).get(key, {})),
        "later_prompts": len(later),
        "in_transcript": sum(
            any(f"WORKER-RESULT-{n}." in r for r in rows) for n in range(1, workers + 1)
        ),
        "told": len(told),
        "told_once": told_once,
        "lost": workers - len(told),
    }
