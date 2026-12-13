"""Per-turn token budget driven exclusively by provider receipts.

The provider-round and tool-call ceilings bound how many requests a turn may
issue; this budget additionally bounds how many provider-reported tokens those
requests may consume. Only exact provider receipts feed the counter, so a
missing or zero counter is never turned into a fabricated estimate. The soft
limit only injects a one-shot convergence notice into the model prompt; the
hard limit terminates the turn.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..config import read_raw_config

DEFAULT_SOFT_LIMIT = 256_000
DEFAULT_HARD_LIMIT = 32_000_000

# Distinguishes an absent preference (use the product default) from a present
# but unusable one (disable the threshold).
_MISSING = object()


def _coerce_limit(value: object, default: int | None) -> int | None:
    """Resolve one preference value into a positive limit or ``None``.

    A missing key uses ``default``. An explicit ``None``, ``0`` or a negative
    number disables that threshold, so an operator can opt out. Any other
    unusable value (bool, float, string, ...) is a configuration mistake rather
    than an opt-out, so it falls back to ``default`` and keeps the guard on.
    """
    if value is _MISSING:
        return default
    if value is None:
        return None
    if type(value) is int:
        return value if value > 0 else None
    return default


@dataclass
class TurnTokenBudget:
    """Cumulative provider-token budget for one user turn."""

    soft_limit: int | None
    hard_limit: int | None
    total_tokens: int = 0
    rounds: int = 0
    soft_notified: bool = False

    @classmethod
    def from_preferences(cls) -> "TurnTokenBudget":
        """Build a budget from ``preferences``; config errors fall back to defaults.

        This optional safety feature must never abort a turn, so a damaged
        configuration is treated like missing preferences rather than raised.
        """
        try:
            raw = read_raw_config()
        except Exception:
            raw = {}
        prefs = raw.get("preferences") if isinstance(raw, dict) else None
        if not isinstance(prefs, dict):
            prefs = {}
        return cls(
            soft_limit=_coerce_limit(
                prefs.get("turn_token_soft_limit", _MISSING), DEFAULT_SOFT_LIMIT
            ),
            hard_limit=_coerce_limit(
                prefs.get("turn_token_hard_limit", _MISSING), DEFAULT_HARD_LIMIT
            ),
        )

    def update(self, input_tokens: int, output_tokens: int) -> None:
        """Absorb one cumulative provider receipt for this turn.

        The loop state counters are cumulative, so assignment (not addition)
        keeps repeated calls with the same receipt idempotent for the total.
        """
        self.total_tokens = max(0, int(input_tokens)) + max(0, int(output_tokens))
        self.rounds += 1

    @property
    def status(self) -> str:
        """``hard`` wins over ``soft``; an unset threshold never triggers.

        The hard limit stops a turn once it is *exceeded*, so it uses a strict
        comparison; the soft limit warns as soon as it is *reached*, so a hint
        arrives at the configured value.
        """
        if self.hard_limit is not None and self.total_tokens > self.hard_limit:
            return "hard"
        if self.soft_limit is not None and self.total_tokens >= self.soft_limit:
            return "soft"
        return "ok"

    def notice_text(self) -> str:
        """One-shot English convergence notice; contains no user content."""
        return (
            f"This turn has already consumed {self.total_tokens} provider tokens "
            f"(soft limit {self.soft_limit}). Please converge now: do not re-read "
            f"large outputs, reuse results you already have, and either give the "
            f"final answer or take the smallest next step."
        )

    def summary(self) -> dict[str, int | None]:
        """Event-safe snapshot; never includes user content."""
        return {
            "total_tokens": self.total_tokens,
            "soft_limit": self.soft_limit,
            "hard_limit": self.hard_limit,
            "rounds": self.rounds,
        }
