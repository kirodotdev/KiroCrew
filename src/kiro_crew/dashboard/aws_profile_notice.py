"""The chat notice for an OpenCode session whose Bedrock provider names an AWS profile.

OpenCode's credential mask hides ``~/.aws``, so that profile cannot load and every
Bedrock call signed with it fails. The provider reads the profile from the spawn's
config read-back (``LLMProvider.hidden_aws_profile``); this module shows the warning
once per chat, at turn admission, before that turn's prompt goes out. Turn admission asks
on every turn, so a session an eager start warmed still warns on its first turn; the
eager start itself adds no row, which keeps an untouched chat empty.

The row's English text stays its ``content`` for every other reader; the dashboard
words it from its gateway notice name (``meta.notice``). Like the sibling
``harness_project_config_notice``, the text and the profile are redacted through
``agent_welcome._display_text`` before they reach ``append_and_surface`` (the
transcript broadcast is the registered sink), so no chat-runner composition is needed.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def surface_hidden_aws_profile(state: Any, slot: Any, provider: Any) -> None:
    """One warning row when *provider*'s session names an AWS profile it cannot load.

    Best-effort and in memory: a failed read renders nothing rather than failing the turn.
    """
    from kiro_crew.agent_sdk import host_auth
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard.agent_welcome import _display_text as redact
    from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new, notice_row_shown
    from kiro_crew.dashboard.state import append_and_surface

    try:
        profile = provider.hidden_aws_profile()
    except Exception:  # noqa: BLE001 - a notice must never fail a turn
        logger.debug("could not read the session's hidden AWS profile", exc_info=True)
        return
    if not isinstance(profile, str) or not profile:
        return
    profile = redact(profile)
    text = redact(host_auth.hidden_aws_profile_notice(profile))
    # Skip only while the row is still in the chat: an edit-and-resend or Regenerate
    # that drops it keeps the mark, and the warning must come back.
    if _session_notice_is_new(slot, text) or not notice_row_shown(slot, text):
        meta = gn.gateway_notice_meta(
            gn.GATEWAY_NOTICE_OPENCODE_AWS_PROFILE_HIDDEN, profile=profile
        )
        append_and_surface(state, slot, "notice", text, "msg msg-warn", meta=meta)
