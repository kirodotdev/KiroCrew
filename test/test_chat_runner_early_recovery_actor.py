"""The turn actor must be bound before anything that can queue a recovery.

``_queue_recovery`` stamps the turn's actor onto the entry it requeues, and the
handlers that call it also serve failures raised during PRE-TURN setup -- before
the dispatch block that refines the actor has run. A local read before its
assignment raises ``UnboundLocalError`` from inside the handler, which buries the
failure the handler exists to recover from.

These tests drive the real ``_run_chat`` and make setup fail, so the recovery
path runs for real rather than being reasoned about.
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.acp.client import AcpError, AcpProcessDied
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_delivery import START_BACKGROUND_META_KEY
from kiro_crew.dashboard.chat_runner import TURN_ACTOR_META_KEY, _run_chat


def _requeued(slot) -> list[dict]:
    """The rows the recovery path put back, still carrying their stamp.

    A requeue at index 0 of an idle slot is consumed straight into the transcript
    as an ``inject`` row rather than sitting on the queue, and the row keeps the
    ``meta`` it was inserted with -- which is the stamp under test.
    """
    return [m for m in slot.messages if m.get("role") == "inject"]


def _state_and_slot(tmp_path: Path, name: str = "early-recovery-slot"):
    state = _make_state(tmp_path)
    state.sessions.get_or_create = AsyncMock(return_value=(MagicMock(), False, False))
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.set_approval_policy = MagicMock()
    state.sessions.check_context_usage = MagicMock()
    state.sessions.get_slack_link = MagicMock(return_value=(None, None))
    state.sessions.record_failure = AsyncMock()
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.is_yolo_active = MagicMock(return_value=False)
    state._background_tasks = set()
    slot = state.get_or_create_slot(name)
    slot.append("user", "hello", "msg msg-u")
    client = state.sessions.get_or_create.return_value[0]
    client.shutdown = AsyncMock()
    return state, slot, client


class TestSetupFailureReachesRecoveryWithoutCrashing:
    """The failures that reach a requeue are ACP-specific, so these raise those.

    ``get_or_create`` runs inside the guarded region and well before the dispatch
    block, so a backend that dies there is the real shape of "the turn failed
    before its actor was refined".
    """

    @pytest.mark.asyncio
    async def test_a_backend_that_dies_during_setup_still_requeues(self, tmp_path, caplog) -> None:
        state, slot, _client = _state_and_slot(tmp_path)
        state.sessions.get_or_create = AsyncMock(
            side_effect=AcpProcessDied("backend died during setup")
        )
        with caplog.at_level("DEBUG"):
            await _run_chat(state, slot, "test message")

        queued = _requeued(slot)
        assert "UnboundLocalError" not in caplog.text
        assert queued, "the failure never reached a requeue -- the test proves nothing"
        assert all(
            isinstance(item.get("meta"), dict) for item in queued
        ), "a requeued entry carries no meta to stamp"
        assert all(TURN_ACTOR_META_KEY in item["meta"] for item in queued)

    @pytest.mark.asyncio
    async def test_a_prompt_error_during_setup_reports_itself_not_a_name_error(
        self, tmp_path, caplog
    ) -> None:
        """This handler reports rather than requeues, so the property is narrower:
        what surfaces is the ACP error, not a crash inside the handler that
        replaced it."""
        state, slot, _client = _state_and_slot(tmp_path)
        state.sessions.get_or_create = AsyncMock(side_effect=AcpError("prompt refused"))
        with caplog.at_level("DEBUG"):
            await _run_chat(state, slot, "test message")

        assert "UnboundLocalError" not in caplog.text
        assert "prompt refused" in caplog.text

    @pytest.mark.asyncio
    async def test_an_image_rejection_during_setup_reports_itself_not_a_name_error(
        self, tmp_path, caplog
    ) -> None:
        """The retained-image arm reads the prompt the turn sent, and a turn that fails
        during setup never assembled one, so the ACP error is what surfaces."""
        state, slot, _client = _state_and_slot(tmp_path)
        rejected = AcpError("The model could not process an image", transient=False)
        rejected.structural_terminal = True
        rejected.image_format_unsupported = True
        state.sessions.get_or_create = AsyncMock(side_effect=rejected)
        with caplog.at_level("DEBUG"):
            await _run_chat(state, slot, "test message")

        assert "UnboundLocalError" not in caplog.text
        assert "could not process an image" in caplog.text

    @pytest.mark.parametrize("background", [False, True])
    @pytest.mark.asyncio
    async def test_a_retry_keeps_the_background_start_its_turn_asked_for(
        self, tmp_path, background, monkeypatch
    ) -> None:
        """A bulk-resumed turn that dies is retried at the same BACKGROUND start
        priority: its requeue carries ``START_BACKGROUND_META_KEY`` exactly when
        the turn did, so the retry never claims the person-only start reserve."""
        state, slot, _client = _state_and_slot(tmp_path)
        state.sessions.get_or_create = AsyncMock(side_effect=AcpProcessDied("died"))
        inserted: list[dict] = []
        real_insert = type(slot).queue_insert

        def recording_insert(self, index, content, *args, **kwargs):
            inserted.append(dict(kwargs.get("meta") or {}))
            return real_insert(self, index, content, *args, **kwargs)

        monkeypatch.setattr(type(slot), "queue_insert", recording_insert)
        await _run_chat(state, slot, "test message", _turn_start_background=background)

        assert inserted, "the failure never reached a requeue -- the test proves nothing"
        assert (inserted[0].get(START_BACKGROUND_META_KEY) is True) is background

    @pytest.mark.asyncio
    async def test_the_requeued_entry_carries_the_actor_bound_at_entry(
        self, tmp_path, caplog
    ) -> None:
        """A cron turn that dies in setup is retried AS a cron turn."""
        state, slot, _client = _state_and_slot(tmp_path)
        state.sessions.get_or_create = AsyncMock(side_effect=AcpProcessDied("died"))
        with caplog.at_level("DEBUG"):
            await _run_chat(state, slot, "test message", _turn_actor="cron")

        queued = _requeued(slot)
        assert "UnboundLocalError" not in caplog.text
        assert queued, "the failure never reached a requeue -- the test proves nothing"
        assert queued[0].get("meta", {}).get(TURN_ACTOR_META_KEY) == "cron"

    @pytest.mark.asyncio
    async def test_a_self_wake_whose_cold_start_dies_is_not_retried_as_a_user_turn(
        self, tmp_path, caplog
    ) -> None:
        """A self-wake that dies in cold start is recovered as itself, not as ``user``.

        A self-wake names no ``_turn_actor``, and cold start sits before the dispatch
        block, so the actor must be complete AT the binding.
        """
        state, slot, _client = _state_and_slot(tmp_path)
        state.sessions.get_or_create = AsyncMock(side_effect=AcpProcessDied("cold start died"))

        with caplog.at_level("DEBUG"):
            await _run_chat(state, slot, "nudge", _directive_self_wake=True)

        queued = _requeued(slot)
        assert "UnboundLocalError" not in caplog.text
        assert queued, "the failure never reached a requeue -- the test proves nothing"
        assert queued[0].get("meta", {}).get(TURN_ACTOR_META_KEY) == "autonudge"

    @pytest.mark.asyncio
    async def test_a_named_dispatch_actor_outranks_the_self_wake_flag(
        self, tmp_path, caplog
    ) -> None:
        # The flag says how the turn was woken; the argument says who it belongs to.
        # A dispatch that named an actor and also set the flag is that actor's turn.
        state, slot, _client = _state_and_slot(tmp_path)
        state.sessions.get_or_create = AsyncMock(side_effect=AcpProcessDied("died"))

        with caplog.at_level("DEBUG"):
            await _run_chat(state, slot, "msg", _turn_actor="cron", _directive_self_wake=True)

        queued = _requeued(slot)
        assert queued
        assert queued[0].get("meta", {}).get(TURN_ACTOR_META_KEY) == "cron"


class TestTheBindingIsStructural:
    """A dynamic test covers the paths it drives; this covers every other one.

    The recovery handlers sit thousands of lines below the assignment, so the
    invariant that matters is positional: the actor is bound before the try whose
    handlers requeue.
    """

    def test_the_actor_is_bound_before_any_try_that_queues_a_recovery(self) -> None:
        tree = ast.parse(
            "\n".join(
                turn_file.read_text(encoding="utf-8")
                for turn_file in [
                    *sorted(Path(chat_runner.__file__).with_name("chat_turn").glob("*.py")),
                    Path(chat_runner.__file__),
                ]
                if turn_file.name != "__init__.py"
            )
        )
        fn = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_run_chat"
        )

        def _binds(scope: ast.AST) -> list[int]:
            return [
                target.lineno
                for stmt in ast.walk(scope)
                if isinstance(stmt, ast.Assign)
                for target in stmt.targets
                if isinstance(target, ast.Name) and target.id == "_crew_log_actor"
            ]

        # A turn phase (``_turn_*``) that binds the actor binds it for _run_chat at the
        # call that awaits it, and must bind it before any recovery-queuing try of its own.
        binders = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name.startswith("_turn_")
            and _binds(node)
        ]
        bound_at = min(
            _binds(fn)
            + [
                call.lineno
                for call in ast.walk(fn)
                if isinstance(call, ast.Call)
                and getattr(call.func, "id", "") in {phase.name for phase in binders}
            ]
        )

        # A handler queues a recovery itself, or through the turn phase it awaits.
        queuing_phases = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name.startswith(("_on_", "_turn_"))
            and any(
                isinstance(call, ast.Call) and getattr(call.func, "id", "") == "_queue_recovery"
                for call in ast.walk(node)
            )
        }

        def _queues_recovery(node: ast.AST) -> bool:
            return any(
                isinstance(call, ast.Call)
                and getattr(call.func, "id", "") in {"_queue_recovery", *queuing_phases}
                for call in ast.walk(node)
            )

        guarded: list[int] = []
        for node in ast.walk(fn):
            if not isinstance(node, ast.Try):
                continue
            handlers: list[ast.AST] = list(node.handlers)
            if node.finalbody:
                handlers.append(ast.Module(body=node.finalbody, type_ignores=[]))
            if any(_queues_recovery(h) for h in handlers):
                guarded.append(node.body[0].lineno)

        assert guarded, "no try block queues a recovery -- has the path moved?"
        for phase in binders:
            own = [
                node.body[0].lineno
                for node in ast.walk(phase)
                if isinstance(node, ast.Try)
                and any(
                    _queues_recovery(h)
                    for h in [*node.handlers, ast.Module(body=node.finalbody, type_ignores=[])]
                )
            ]
            assert not own or min(_binds(phase)) < min(own), phase.name
        assert bound_at < min(guarded), (
            f"_crew_log_actor is bound at line {bound_at}, after a recovery-queuing "
            f"try that starts at line {min(guarded)}: a failure before the "
            f"assignment would read it unbound"
        )
