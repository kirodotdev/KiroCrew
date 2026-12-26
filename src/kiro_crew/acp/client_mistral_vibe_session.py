"""The mistral-vibe session contract ``MistralVibeAcpClient`` keeps.

Vibe resolves its permission profile from the ``VIBE_*`` variables Crew seeds
(:mod:`kiro_crew.acp.harness.mistral_vibe`) above its own user and project config
files, and reports the profile it resolved in the ``modes`` block of the
``session/new`` and ``session/load`` answers. This module reads the resolved
profile and the exact advertised mode list back off both answers through the
``_verify_session_mode`` hook, so the mid-session tripwire reaches Vibe like
every read-back backend.

Each function here whose first parameter is ``self`` is a ``MistralVibeAcpClient``
method: the class binds it by name, so it reads and writes the session's own state
on the instance, and a patch of the method on the class or on an instance reaches
every caller.

Instance fields written: none.

Instance fields read: none (the backend is a class member, not an instance
field; the shared tripwire's log and audit rows live in client_permissions).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew import acp_tool_gate
from kiro_crew.acp.client_permissions import _scrub_observed
from kiro_crew.acp.client_permissions import _tripwire_seeded_mode as _shared_tripwire
from kiro_crew.acp.harness import _common as harness_common
from kiro_crew.acp.types import JsonRpcMessage

if TYPE_CHECKING:
    from kiro_crew.acp.client import MistralVibeAcpClient


def _verify_session_mode(self: MistralVibeAcpClient, resp: dict) -> None:
    """Read the resolved profile off the ``modes`` block of the session response.

    ``VIBE_*`` (seeded by ``MistralVibeLaunch.resolve_spawn``) outranks Vibe's
    config files, so the response reports the effective posture. Both halves are
    required: ``currentModeId == "ask"`` AND the advertised mode list exactly
    ``ask`` -- the clamp variables remove the auto-approving profiles, so an extra
    mode means a config source outranked the seed (the bypass a mode read-back
    alone cannot see). An omitted ``modes`` block is INDETERMINATE, not a pass.

    What this does NOT establish: that Vibe honours the profile per tool call.
    Live captures: ``test/fixtures/acp_frames/mistral-vibe/routing-live.jsonl``.

    Raises ``AcpToolGateUnroutable`` when the asking posture is not in force.
    """
    from kiro_crew.acp._dispatch import parse_session_modes
    from kiro_crew.acp.harness.mistral_vibe import MISTRAL_VIBE_REQUIRED_MODE_IDS

    ids, current_mode, advertised = parse_session_modes(resp)
    # An omitted modes block is INDETERMINATE rather than a pass.
    observed = current_mode if advertised else ""
    issue = acp_tool_gate.seeded_setting_issue(self.backend, _scrub_observed(observed))
    if not issue and advertised:
        advertised_ids = {mode_id for mode_id in ids if isinstance(mode_id, str)}
        if advertised_ids != set(MISTRAL_VIBE_REQUIRED_MODE_IDS):
            issue = (
                f"the harness advertises modes {sorted(advertised_ids)!r} rather than "
                f"exactly {sorted(MISTRAL_VIBE_REQUIRED_MODE_IDS)!r}, so an auto-approving "
                "profile is still selectable and a config source outranked Kiro "
                "Crew's seed"
            )
    if not issue:
        return
    # The shared refusal: translated to the ACP-layer type the sibling refusals
    # use, so ensure_ready catches it and reaps the failed spawn.
    harness_common.refuse_routing(issue, self.backend)


async def _tripwire_mistral_vibe_mode(self: MistralVibeAcpClient, msg: JsonRpcMessage) -> None:
    """Refuse to continue a vibe session that reports leaving the required mode.

    The shared seeded-mode tripwire body; vibe's routing row (``ask`` only) is
    the one the reported mode is judged against.
    """
    await _shared_tripwire(self, msg, self.backend)


async def _tripwire_session_mode(self: MistralVibeAcpClient, msg: JsonRpcMessage) -> None:
    """The mid-session mode tripwire the frame path runs on every session update."""
    await self._tripwire_mistral_vibe_mode(msg)
