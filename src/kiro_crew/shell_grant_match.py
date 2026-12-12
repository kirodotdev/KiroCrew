"""The one answer to "does an operator's pattern cover this shell call".

A shell call without a verified MCP identity meets ``hooks.auto_approve_tools``
through this module only, and ``hooks.confirm_tools`` is matched against the targets
it gives as well as the title. The callers: the gate's ``operator-grants`` tier
(``gate_tiers._tier_operator_grants`` and ``_operator_confirms``) and the
dashboard's confirm rung (``dashboard.chat_turn.tool_approval._operator_confirms_call``).
It splits and matches the command as a chat's per-command trust does, with
``trust_patterns.matches_trusted_pattern`` and ``trust_patterns.redirect_outside_grant``:
every segment must match a pattern, a segment that writes through a redirect needs a
pattern that spells it, and a command the splitter refuses is not covered, so it
asks. The title is never read for a grant.

Three steps are operator-specific: a pattern written as a shell title
(``Running: npm test*``) is read without that prefix, ``*`` covers every shell call,
and no other pattern covers a command holding ``#``, ``<<``, ``$'`` or ``${`` together
with a ``;``, ``|``, ``&`` or line break the splitter read as inside quotes.
``test_operator_shell_grants`` pins the callers.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

#: The display prefix a shell call's title carries (``tool_identity._TOOL_TITLE_PREFIXES``).
_SHELL_TITLE_PREFIX = "Running: "


def _as_command_pattern(pattern: str) -> str:
    """*pattern* as it reads against a command: a shell-title prefix removed."""
    if pattern[: len(_SHELL_TITLE_PREFIX)].lower() == _SHELL_TITLE_PREFIX.lower():
        return pattern[len(_SHELL_TITLE_PREFIX) :]
    return pattern


def _split_may_misread(command: str) -> bool:
    """Whether a separator the splitter read as quoted sits beside quoting it does not follow."""
    from kiro_crew.trust_patterns import _UNMODELLED_QUOTING, _mask_quoted_separators

    if not any(c in command for c in _UNMODELLED_QUOTING):
        return False
    # The restore map also holds an escaped ``>``, which separates nothing.
    return any(ch != ">" for ch in _mask_quoted_separators(command)[1].values())


def shell_grant_covers(command: str | None, patterns: Sequence[str]) -> bool:
    """Whether *patterns* cover the shell *command*, as per-command trust decides it."""
    from kiro_crew.trust_patterns import matches_trusted_pattern, redirect_outside_grant

    wanted = {_as_command_pattern(p) for p in patterns if isinstance(p, str) and p}
    wanted.discard("")
    if "*" in wanted:
        return True
    if not command or not wanted or _split_may_misread(command):
        return False
    if matches_trusted_pattern(command, wanted) is None:
        return False
    return not redirect_outside_grant(command, wanted)


def operator_shell_grant(command: str | None, patterns: Sequence[str]) -> Any:
    """The ``operator-grants`` tier's answer for a shell call: approve, or ``None``."""
    from kiro_crew.hooks import ToolHookResult

    if shell_grant_covers(command, patterns):
        return ToolHookResult.auto_approve(identity_grant=False)
    return None


def confirm_targets(command: str | None, shell: bool) -> tuple[str, ...]:
    """What a ``confirm_tools`` pattern is matched against for a shell call.

    The whole command and each segment the splitter gives, bare and with the title
    prefix. A confirm pattern only ever asks, so every spelling is offered.
    """
    from kiro_crew.trust_patterns import split_command_segments

    if not shell or not isinstance(command, str) or not command:
        return ()
    split = split_command_segments(command)
    parts = [command, *(split[1] if split else ())]
    return tuple(t for part in parts for t in (part, f"{_SHELL_TITLE_PREFIX}{part}"))


def event_confirm_targets(event: Any) -> tuple[str, ...]:
    """:func:`confirm_targets` for a permission *event* (the dashboard's confirm rung)."""
    from kiro_crew.name_grant import shell_command_for_event

    return confirm_targets(shell_command_for_event(event), True)
