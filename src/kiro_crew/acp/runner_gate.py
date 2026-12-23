"""Kiro Crew's gate for a DeepSeek chat, held where its harness runs: on the runner.

A ``dsh`` that Kiro Crew's plugin was composed into asks before every tool call, and a call that
completes without a yes means the gate is gone (``harness.deepseek.gate_tripwire_issue``). On a
runner several clients answer one conversation, the person's computer and the chat's own Kiro Crew
among them, and none of them sees what another was asked. The session host sees every ask, every
answer and every call, so it keeps that record (:class:`GateLedger`) and says so in the harness's
``initialize`` answer (:func:`say_held`). A client told so keeps none of its own
(:func:`held_there`); one that is not, because the runner is an older one, goes on as before.
"""

from __future__ import annotations

from typing import Any, Mapping

_META = "_meta"
_HELD = "kirocrew/gate"
_ALLOW_KINDS = ("allow_once", "allow_always")


def say_held(init_result: Any) -> Any:
    """``init_result`` with the word that the session host holds the gate's record."""
    if not isinstance(init_result, dict):
        return init_result
    said = init_result.get("agentCapabilities")
    capabilities = said if isinstance(said, dict) else {}
    meta = capabilities.get(_META)
    meta = {**(meta if isinstance(meta, dict) else {}), _HELD: True}
    return {**init_result, "agentCapabilities": {**capabilities, _META: meta}}


def held_there(agent_capabilities: Mapping[str, Any]) -> bool:
    """Whether the session host said that it holds the gate's record."""
    meta = agent_capabilities.get(_META)
    return isinstance(meta, dict) and meta.get(_HELD) is True


class GateLedger:
    """What one harness process asked, and what it was allowed, by conversation."""

    def __init__(self) -> None:
        # circular import: the harness imports this module for :func:`held_there`.
        from kiro_crew.acp.harness import deepseek

        self._gate = deepseek
        self._sessions: dict[str, Any] = {}

    def _of(self, params: Any) -> Any:
        conversation = str(params.get("sessionId") or "") if isinstance(params, dict) else ""
        return self._sessions.setdefault(conversation, self._gate._DeepseekSession())

    @staticmethod
    def _call(ask: dict[str, Any]) -> str:
        params = ask.get("params")
        call = params.get("toolCall") if isinstance(params, dict) else None
        named = call.get("toolCallId") if isinstance(call, dict) else None
        return named if isinstance(named, str) else ""

    def asked(self, ask: dict[str, Any]) -> None:
        call = self._call(ask)
        if call and ask.get("method") == "session/request_permission":
            state = self._of(ask.get("params"))
            state.asked.add(call)
            state.approved.discard(call)

    def answered(self, ask: dict[str, Any], answer: dict[str, Any]) -> None:
        """Take in ``answer`` as it goes to the harness: only a chosen allow is a yes."""
        call, params, result = self._call(ask), ask.get("params"), answer.get("result")
        outcome = result.get("outcome") if isinstance(result, dict) else None
        if not call or not isinstance(outcome, dict) or outcome.get("outcome") != "selected":
            return
        options = params.get("options") if isinstance(params, dict) else None
        for option in options if isinstance(options, list) else []:
            if (
                isinstance(option, dict)
                and option.get("kind") in _ALLOW_KINDS
                and option.get("optionId") == outcome.get("optionId")
            ):
                self._of(params).approved.add(call)

    def issue(self, msg: dict[str, Any]) -> str:
        """Why the harness must stop on ``msg``, one of its notifications, or ``""``."""
        params = msg.get("params")
        update = params.get("update") if isinstance(params, dict) else None
        return self._gate.gate_tripwire_issue(self._of(params), update)


__all__ = ["GateLedger", "held_there", "say_held"]
