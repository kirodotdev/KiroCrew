"""An eval session's provider is shut down when its memory context cannot be built.

``EvalRunner._run_session`` starts the provider, then builds the memory context
for a later session's first turn. A build that raises must still end the started
provider, the way a failed turn does, so no backend process outlives the run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.eval.runner import EvalRunner, TurnResult
from kiro_crew.eval.scenario import Session, Turn


class _Provider:
    """The slice of a provider ``_run_session`` touches."""

    model_pin_refused = ""

    def __init__(self) -> None:
        self.started = False
        self.shut_down = 0

    async def start(self) -> None:
        self.started = True

    async def shutdown(self) -> None:
        self.shut_down += 1


class _BrokenContext:
    def build_session_context(self, *, session_key: str, memory_store: str) -> str:
        raise OSError("memory store unreadable")


class _Context:
    def build_session_context(self, *, session_key: str, memory_store: str) -> str:
        return "context: "


def _runner(provider: _Provider, sent: list[str]) -> EvalRunner:
    runner = EvalRunner(provider_factory=lambda _key, **_kw: provider)

    async def _turn(_provider: object, turn: Turn, _key: str) -> TurnResult:
        sent.append(turn.user)
        return TurnResult(user_message=turn.user, agent_response="ok")

    runner._run_turn = _turn  # type: ignore[method-assign]
    return runner


_SESSION = Session(name="later", turns=[Turn(user="hello")])


@pytest.mark.asyncio
async def test_a_context_build_that_raises_still_shuts_the_provider_down(tmp_path: Path) -> None:
    provider = _Provider()
    sent: list[str] = []

    with pytest.raises(OSError, match="memory store unreadable"):
        await _runner(provider, sent)._run_session(_SESSION, tmp_path, ctx_builder=_BrokenContext())

    assert provider.started
    assert sent == []
    assert provider.shut_down == 1, "the started provider must be shut down exactly once"


@pytest.mark.asyncio
async def test_a_built_context_is_prepended_and_the_provider_shut_down_once(
    tmp_path: Path,
) -> None:
    provider = _Provider()
    sent: list[str] = []

    result = await _runner(provider, sent)._run_session(_SESSION, tmp_path, ctx_builder=_Context())

    assert sent == ["context: hello"]
    assert result.turns[0].user_message == "hello"
    assert provider.shut_down == 1
