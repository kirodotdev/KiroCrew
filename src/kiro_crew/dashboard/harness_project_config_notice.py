"""The chat notice for a folder's own opencode / MiMo Code / Codex project config a session held.

An opencode or MiMo Code session leaves out the checkout's own ``opencode.json(c)`` /
``.opencode`` (or the MiMo equivalents) until the owner turns the folder on for that
backend (:mod:`kiro_crew.agent_sdk.project_config_gate`). One row per folder says so,
lists the plugins and MCP servers the files would run, and carries the same Turn on link
as the KAS project-hooks row (``website/src/pages/chat/ProjectHooksNotice.tsx``), whose
``on`` records the files' digests.

Like the sibling ``agent_no_tools_notice``, the row's text and command rows are redacted
through ``agent_welcome._display_text`` before they reach ``append_and_surface`` (the
transcript broadcast is the registered sink), so no chat-runner composition is needed.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: ``meta.project_hooks`` value the KAS card reads as "off"
#: (``website/src/pages/chat/projectHooksNoticeMatch.ts`` keys on ``!== 'off'``). The
#: KAS owner module defines the same literal; duplicated here to avoid importing a
#: ``chat_turn`` owner module into this notice (runner-composition contract).
_PROJECT_HOOKS_OFF = "off"
#: The longest command a row shows, matching the KAS row's bound.
_ROW_COMMAND_CHARS = 500


async def surface_harness_project_config(state: Any, slot: Any, client: Any) -> None:
    """One notice row per folder on a new opencode / MiMo Code / Codex session that holds its config.

    Best-effort: a failed check renders nothing rather than failing the turn. Only for
    a gated harness (opencode / MiMo Code / Codex); every other backend returns at once.
    """
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.agent_sdk.project_config_gate import is_gated_backend

    try:
        backend = capabilities_of(client).backend
        if not is_gated_backend(backend):
            return
    except Exception:  # noqa: BLE001 - a notice must never fail a turn
        return
    from kiro_crew.agent_sdk.codex_transcripts import spawn_env_overrides

    await _surface_for_folder(
        state, slot, getattr(client, "cwd", ""), backend, spawn_env_overrides(client)
    )


def _command_rows(rows: list[tuple[str, str]], redact: Any) -> list[dict[str, str]]:
    """The read-only ``{when, command}`` rows for the card's "Show commands".

    Each command is redacted WHOLE before it is cut: a cut first could split a
    credential so the redactor cannot recognise what is left of it. The row list is
    sliced with the SAME :data:`~kiro_crew.agent_sdk.project_config_gate._MAX_NAMED`
    bound that :func:`_notice_rows` capped on, not a separate literal: a second, larger
    literal here would let rows the ``+N more`` summary already folded away reappear, or
    rows it counted drop out.
    """
    from kiro_crew.agent_sdk.project_config_gate import _MAX_NAMED

    out: list[dict[str, str]] = []
    for what, detail in rows[:_MAX_NAMED]:
        shown = redact(detail)
        if len(shown) > _ROW_COMMAND_CHARS:
            shown = f"{shown[:_ROW_COMMAND_CHARS]}… (cut, {len(shown)} chars)"
        out.append({"when": what, "command": shown})
    return out


async def _surface_for_folder(
    state: Any, slot: Any, work_dir: Any, backend: str, env_overrides: Any = None
) -> int:
    """The row for *work_dir*'s held config; returns 1 when a row was shown, else 0.

    *env_overrides* is the session's ``extra_env``, so a Codex card names the servers
    off in this folder against the ``CODEX_HOME`` that session reads."""
    from kiro_crew.agent_sdk.project_config_gate import (
        folder_hold,
        held_notice_saved_text,
        held_notice_text,
    )
    from kiro_crew.dashboard.agent_welcome import _display_text as redact
    from kiro_crew.dashboard.chat_utils_injected_rows import SPEC_HOOKS_NOTICE_KIND
    from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new, notice_row_shown
    from kiro_crew.dashboard.state import append_and_surface

    try:
        if not isinstance(work_dir, str) or not work_dir:
            return 0
        hold = await asyncio.to_thread(folder_hold, work_dir, backend, env_overrides)
    except Exception:  # noqa: BLE001 - a notice must never fail a turn
        logger.debug("could not check the folder's harness project config", exc_info=True)
        return 0
    if hold is None:
        return 0
    text = redact(held_notice_text(hold))
    # The digest is part of the dedup key: when the config changes but its file paths do
    # not, the notice text is identical, so without the digest the replacement card would
    # be suppressed and the stale card's Turn on would 409 forever. Keying on the digest
    # gives a fresh card for the changed bytes.
    # Skip only when the card was ALREADY shown AND its row is still in the chat (the KAS
    # card's rule, turn_spec_hooks). After an edit-resend or Regenerate truncates the row,
    # the mark stays but the row is gone, so re-surface the card -- otherwise that chat has
    # no Turn on left and can never approve the folder.
    if not _session_notice_is_new(slot, text, hold.folder, hold.digest) and notice_row_shown(
        slot, text
    ):
        return 0
    append_and_surface(
        state,
        slot,
        "notice",
        text,
        "msg msg-info",
        meta={
            "kind": SPEC_HOOKS_NOTICE_KIND,
            "project_hooks": _PROJECT_HOOKS_OFF,
            "project_hooks_folder": hold.folder,
            # The card reads this tier back, not a KAS agent's hooks, so its live state
            # tracks the harness project config (held vs on), never the hook fingerprint.
            "project_hooks_tier": "harness",
            # The one backend this row speaks for, so the read-back reports THIS backend's
            # state alone: with both opencode and MiMo held in a folder, an opencode card
            # must not read back off because MiMo is held (and vice versa).
            "project_hooks_backend": backend,
            # The digest of the bytes this card is showing. Turn on carries it back, so a
            # config edit between this notice and the click re-asks instead of being
            # approved unseen.
            "project_hooks_digest": hold.digest,
            # Non-empty when the config cannot be vouched for at all: the card then shows
            # the reason and omits Turn on, since no yes can cover it.
            "project_hooks_blocked": hold.blocked,
            "project_hooks_commands": _command_rows(hold.rows, redact),
            "project_hooks_saved_text": redact(held_notice_saved_text(hold)),
        },
    )
    return 1
