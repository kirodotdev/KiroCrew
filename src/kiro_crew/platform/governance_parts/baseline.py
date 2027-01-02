"""The LTS built-in baseline policy: each governed scope's minimal set.

Data only. In an LTS build a scope the remote policy does not name is
answered from this table instead of being permitted (RFC
``docs/request-for-change/rfc-crew-lts-edition.md``, decision D3 and the
appendix "Minimal set" column). The remote policy may widen past it; nothing
local can, because a profile only ever narrows the policy level it sits under.

``BASELINE_CONTROLS`` maps a ``SCOPE_CATALOG`` scope to the raw control a policy
document would carry for it, parsed by the same per-control parser a remote
policy goes through. ``BASELINE_UNGATED`` lists the scopes that keep Crew's own
default, with the reason: the three ordinals, and the open controls of D3
(appendix "Crew default"), which the organisation's
governance is meant to control. A remote policy that names an ungated scope still
answers it.
Every catalog scope (aliases aside) is in exactly one of the two;
``test_governance_lts_baseline.py`` fails on a new scope that is in
neither. ``BASELINE_INNER_LISTS`` holds the inner lists a remote policy must name
itself: one it leaves out keeps its baseline even though it named the capability.

``approval_modes`` allows ``normal``, ``trust`` and ``trust_reads``, so only ``yolo``
is off; a remote ``permission_mode`` rule may narrow it down to ``normal``. The
approval mode default stays ``normal``: under it an open ``filesystem.write`` call, and an open ``commands``
call that is not read-only, still asks first.
"""

from __future__ import annotations

from typing import Dict, Mapping

_OFF: Mapping[str, object] = {"mode": "allow", "allow": []}
_CAPABILITY_OFF: Mapping[str, object] = {"enabled": False}
# The appendix rows "Deploy regions", "Publish audiences" and "Deploy accounts":
# off, with no minimal set.
_PUBLISH_LISTS_OFF: Mapping[str, Mapping[str, object]] = {
    "regions": _OFF,
    "audience": _OFF,
    "accounts": _OFF,
}
#: ``capabilities.decisions`` ``providers`` (``decisions.capability.provider_ids``):
#: every decision model but hosted Jev, plus Clef (``PROVIDER_CLEF``). Spelled here
#: because this module is data only; ``test_decisions_lts_jev_lock.py`` pins it.
_DECISION_PROVIDERS: Mapping[str, object] = {
    "mode": "allow",
    "allow": ["plumb-4b", "strands-decider-2b", "laya", "sagemaker", "clef"],
}

BASELINE_CONTROLS: Dict[str, Mapping[str, object]] = {
    # Only ``yolo`` is off; ``normal`` is the catalog floor a rule cannot remove.
    "approval_modes": {"mode": "allow", "allow": ["normal", "trust", "trust_reads"]},
    # Kept off by the owner (D3), while ``apps`` opened.
    "app_versions": _OFF,
    "network.egress": _OFF,
    # Kept off by the owner (D3): chat services send data off the machine, and
    # their KGL control has not shipped.
    "channels": {"members": _OFF},
    "yolo_duration": _OFF,
    "webhooks": _OFF,
    # KAS (RFC D6). The Kiro CLI harness (``POLICY_ID_KIRO``) needs a remote rule.
    # KAS is also the LTS floor (``acp_backends.governance_floor_backend``),
    # so it is never submitted to this scope; the row records the minimal set.
    "agent_backend": {"mode": "allow", "allow": ["kas"]},
    # The bundled model only (RFC D13): a custom file or an Ollama server needs an
    # ``embedding_model_use`` rule.
    "memory.embedding_sources": {"mode": "allow", "allow": ["bundled"]},
    "capabilities.browse": _CAPABILITY_OFF,
    "capabilities.script_hooks": _CAPABILITY_OFF,
    "capabilities.messaging": _CAPABILITY_OFF,
    "capabilities.agentcore": _CAPABILITY_OFF,
    # Kept off by the owner: artifact publishing will move to Kiro Space, under
    # its own rule. ``BASELINE_INNER_LISTS`` still keeps the publish lists off
    # when a remote policy turns this on.
    "capabilities.publish": _CAPABILITY_OFF,
    "capabilities.theme_install": _CAPABILITY_OFF,
    # A Bot applying its own goal and milestones without the owner's card: off in
    # an LTS build until the organisation's policy opens it.
    "capabilities.bot_self_apply": _CAPABILITY_OFF,
    "capabilities.telemetry": _CAPABILITY_OFF,
    # Memory text leaves the machine for the Kiro account; a remote policy turns it on.
    "capabilities.memory_cloud_sync": _CAPABILITY_OFF,
    "capabilities.tailnet_origin": _CAPABILITY_OFF,
    # ``dashboard.urls._BIND_LOCAL``; never queried, since loopback is the floor.
    "bind_address": {"mode": "allow", "allow": ["127.0.0.1"]},
    # This machine's loopback origins are the floor and are never queried.
    "dashboard_origins": _OFF,
    "capabilities.computer_use": _CAPABILITY_OFF,
    "capabilities.keep_screen_awake": _CAPABILITY_OFF,
    "capabilities.mobile_connect": _CAPABILITY_OFF,
    "capabilities.social_share": _CAPABILITY_OFF,
    "capabilities.bot_share": _CAPABILITY_OFF,
    "capabilities.feature_videos_download": _CAPABILITY_OFF,
    # On, with the non-Jev decision models only (RFC D13). Hosted
    # Jev and hand-written endpoints are refused in code whatever a tier says
    # (``decisions.capability.edition_refuses``), so a policy cannot widen to them.
    "capabilities.decisions": {"enabled": True, "scopes": {"providers": _DECISION_PROVIDERS}},
    # Kept off by the owner (D3), with ``app_versions``.
    "capabilities.extension_install": _CAPABILITY_OFF,
    # Kept off by the owner (D3), with ``app_versions``.
    "capabilities.app_dev_mode": _CAPABILITY_OFF,
    # Kiro Cloud Sessions was removed; the row stays so existing policies parse.
    "capabilities.kiro_cloud_sessions": _CAPABILITY_OFF,
    # Credential redaction stays on, on every path the owner's setting reaches.
    "capabilities.credential_redaction_off": _CAPABILITY_OFF,
}

#: Inner lists of a capability that keep their baseline when the remote policy
#: names the capability but not the list. Without this, a policy that turns
#: ``publish`` on to name its destinations would leave every region, audience and
#: account open, because an unnamed inner list permits.
BASELINE_INNER_LISTS: Dict[str, Mapping[str, Mapping[str, object]]] = {
    "capabilities.publish": _PUBLISH_LISTS_OFF,
    "capabilities.decisions": {"providers": _DECISION_PROVIDERS},
}

_OPEN = "open control (RFC D3): "

BASELINE_UNGATED: Dict[str, str] = {
    "approval_mode": "ordinal; never item-queried, so Crew's own approval default applies",
    "sandbox.min_level": "ordinal; unnamed keeps Crew's sandbox default, and the organisation's "
    "crew_sandbox_min_level can only raise it (RFC D7)",
    "command_chains": "ordinal; unnamed keeps the whole-command reading",
    "mcp": _OPEN + "MCP servers are meant to be governed by KAS and KGL",
    "mcp_servers": _OPEN + "every MCP server runs unless a policy names the key",
    "unattended_web_tools": _OPEN
    + "with no `ask` rule on `web_fetch` or `web_search`, trust approves them as before",
    "tools": _OPEN + "a remote policy that names tools still decides; each call meets its own rows",
    "commands": _OPEN
    + "under the default `normal` mode a command that is not read-only still asks",
    "filesystem.read": _OPEN + "the local floor still locks credential files",
    "filesystem.write": _OPEN
    + "under `normal` each write still asks; the local floor still applies",
    "capabilities.spawn": _OPEN + "a sub-agent runs under its parent's governance",
    "capabilities.cron": _OPEN + "scheduled jobs are meant to be governed by KGL (`cron`)",
    "apps": _OPEN + "app versions and extension install stay off",
    "capabilities.memory_writes": _OPEN
    + "memory is a core feature; its data is local and never leaves the machine",
    "capabilities.theme_persona": _OPEN + "it changes tone only, from a theme installed locally",
    "capabilities.milestones": _OPEN
    + "local UI only; the user still opts in through Feature Preview and settings",
    "capabilities.decisions_local": _OPEN
    + "a local model; it only narrows `capabilities.decisions`",
    "external_access.registry_hosts": _OPEN
    + "Discover queries every registry unless a policy names the key",
}

# LTS minimal values for the policy-only fields outside ``controls``, filled
# into the authority before tiers compose (``tiers._with_lts_baseline``) so a
# local tier can only narrow them, and read again where each is consumed.
#: ``updates.channel`` (appendix "Update channel", D11): ``lts``, the edition's own
#: channel. Fixed: no tier, the central one included, moves it. Not one of
#: ``carriers.UPDATE_CHANNELS``, so an ``oss`` policy cannot pin it.
LTS_UPDATE_CHANNEL = "lts"
#: ``yolo_max_seconds`` (appendix "Auto-approval duration"): the shortest selectable
#: duration, ``agent.yolo_duration`` ``30m``. The baseline already denies ``yolo``.
LTS_YOLO_MAX_SECONDS = 1800
#: ``channels.posture.slack.allowed_channel_ids`` (appendix "Slack channels"): none.
LTS_SLACK_CHANNELS: Mapping[str, object] = _OFF
