"""The one result object ``kirocrew chat -m ... --json`` prints (:class:`ChatResult`)."""

from __future__ import annotations

import json
import math
from typing import Any

from kiro_crew.agent_sdk.drivers.acp_vocab import classify_stop_reason, engine_served_model

TIMEOUT, SANDBOX, BACKEND = "timeout", "sandbox", "backend"
#: The contract's eight usage counts, as ``TurnUsage`` names them; no ``context_sum_tokens``.
_USAGE = "input_tokens output_tokens cache_creation_tokens cache_read_tokens"
USAGE_FIELDS = tuple(f"{_USAGE} credits cost_usd duration_ms num_turns".split())


class ChatTurnFailed(Exception):
    """Ends the turn on a failure :class:`ChatResult` already recorded."""


def _finite(value: Any) -> Any:
    if isinstance(value, int):
        return value
    return value if isinstance(value, float) and math.isfinite(value) else None


class ChatResult:
    """What one ``-m`` turn produced, collected while it runs."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.completion: Any = None
        self.model: str | None = None
        self.error: dict[str, str] | None = None
        self._interrupted = False

    def note_interrupted(self) -> None:
        self._interrupted = True

    def note_model(self, provider: Any) -> None:
        """The model the session served, the engine's move first; ``None`` for none or Auto."""
        served = engine_served_model(provider) or getattr(provider, "served_model", "")
        known = isinstance(served, str) and served.strip().lower() not in ("", "auto")
        self.model = served if known else None

    def fail(self, kind: str, message: str) -> ChatTurnFailed:
        """Record the first failure; return the exception that ends the turn."""
        if self.error is None:
            self.error = {"kind": kind, "message": message}
        return ChatTurnFailed(message)

    def end_turn(self) -> None:
        """Record a failure when the finished stream is not a success.

        It does not raise: plain mode returns here and the caller records the
        turn for ``--continue``, so this mode returns here too.
        """
        event = self.completion
        reason = str(getattr(event, "stop_reason", "") or "")
        if event is None:
            self.fail(TIMEOUT, "the stream ended before the turn completed")
        elif self._interrupted:
            self.fail(BACKEND, "the backend interrupted the turn's tool use")
        elif getattr(event, "synthetic_completion", False):
            self.fail(TIMEOUT, "the backend never sent the turn's result")
        elif not classify_stop_reason(reason).is_success:
            self.fail(BACKEND, f"the turn ended with stop reason {reason!r}")

    def to_json(self, text: str, message: str) -> str:
        """The object as one ASCII-only JSON line; *text* and *message* arrive redacted."""
        usage = getattr(self.completion, "usage", None)
        error = self.error and {**self.error, "message": message}
        payload: dict[str, Any] = {"schema": 1, "ok": error is None, "text": text}
        payload["model"] = self.model
        payload["usage"] = {name: _finite(getattr(usage, name, 0)) for name in USAGE_FIELDS}
        payload["error"] = error
        return json.dumps(payload, ensure_ascii=True, allow_nan=False)
