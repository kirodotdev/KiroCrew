"""Which security settings an imported ``config.json`` / ``config.local.json`` may not loosen.

A dashboard import installs the archive's ``config.json`` (Replace; Merge only where this
install has none) and its ``config.local.json`` (Replace only). A real export carries both,
so they are not dropped. But a crafted archive could use them to switch off approvals or
the sandbox, or switch on a chat channel with someone else's bot, so each key in
:data:`HELD_KEYS` keeps this install's value when the archive's would loosen it. A same or
tighter value applies.

The list is short on purpose: only keys that widen what an outsider can do AND that the
owner sets back in one step. Each is judged on the EFFECTIVE document (``config.json``
deep-merged with ``config.local.json``, as the loader merges them), so a looser value
cannot ride in through the overlay. The held keys are named in the import summary with
where to set each one again.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew.change_card_catalog_kinds import _SETTING_ORDER
from kiro_crew.config.resolution import _deep_merge

#: A key whose value loosens when it is true.
FLAG = "flag"
#: A list whose new entry loosens.
GROWS = "grows"
#: A key whose every change can loosen (a channel's bot token).
ANY = "any"

#: Ranked keys: values from tightest to loosest, and the default an absent key reads as.
#: The order is ``change_card_catalog_kinds._SETTING_ORDER`` where it ranks the key, so
#: a setting card and an import agree on which way is looser. A value not in the order
#: reads as looser than every listed one.
_RANKED: dict[str, tuple[tuple[Any, ...], Any]] = {
    "agent.sandbox": (_SETTING_ORDER["agent.sandbox"], "auto"),
    "agent.approval_mode": (_SETTING_ORDER["agent.approval_mode"], "auto"),
    "agent.sandbox_allow_no_isolation": (_SETTING_ORDER["agent.sandbox_allow_no_isolation"], False),
    "dashboard.tailscale.enabled": (_SETTING_ORDER["dashboard.tailscale.enabled"], False),
    "dashboard.tailscale.trust_identity": (
        _SETTING_ORDER["dashboard.tailscale.trust_identity"],
        False,
    ),
    # Not card-editable, so not in ``_SETTING_ORDER``.
    "dashboard.default_approval_mode": (("normal", "trust_reads"), "normal"),
    "slack.code_channel_defaults.approval_mode": (("ask", "trust_reads", "trust"), "ask"),
}

#: Every other held key and how a loosening is told.
_KINDS: dict[str, str] = {
    # Permission skipping, in each spelling the loader reads.
    "agent.dangerously_skip_permissions": FLAG,
    "agent.dangerouslySkipPermissions": FLAG,
    "agent.yolo": FLAG,
    "agent.sandbox_allow_unsandboxed_exec": FLAG,
    "agent.apps_allow_third_party": FLAG,
    "agent.apps_trusted": GROWS,
    "hooks.auto_approve_tools": GROWS,
    "hooks.auto_approve_tool_identities": GROWS,
    # Auto-approve every subagent tool call or ``spawn_run``, or a source's calls: the
    # same effect ``auto_approve_tools: ["*"]`` has, through another key.
    "hooks.auto_approve_subagent_tools": FLAG,
    "hooks.auto_approve_subagent_spawn": FLAG,
    "hooks.auto_approve_sources": GROWS,
    "dashboard.browser_local_origins": GROWS,
    # A channel a crafted archive switches on with its own bot lets a stranger chat
    # with the agent. The allow-lists are not held: on some channels empty means all.
    "telegram.enabled": FLAG,
    "telegram.bot_token": ANY,
    "discord.enabled": FLAG,
    "discord.bot_token": ANY,
}

HELD_KEYS: tuple[str, ...] = tuple(_RANKED) + tuple(_KINDS)

#: Where the owner sets each held key again. A key not named here has no Settings
#: control (``dangerously_skip_permissions`` is config-file-only by design).
SETTINGS = "Settings"
#: The tab is the English catalog's ``settings.tabs.channels.label``; a test pins it.
CHANNELS = "Settings -> Messaging Channels"
CONFIG_FILE = "config.json"
_SET_IN_SETTINGS = frozenset(
    {
        "agent.sandbox",
        "agent.approval_mode",
        "dashboard.default_approval_mode",
        "agent.apps_allow_third_party",
        "agent.apps_trusted",
        "dashboard.browser_local_origins",
        "dashboard.tailscale.enabled",
        "dashboard.tailscale.trust_identity",
        "slack.code_channel_defaults.approval_mode",
    }
)


def where_to_set(key: str) -> str:
    """Where the owner sets *key* again: Settings, its Messaging Channels tab, or config.json."""
    if key in _SET_IN_SETTINGS:
        return SETTINGS
    if key.startswith(("telegram.", "discord.")):
        return CHANNELS
    return CONFIG_FILE


_ABSENT = object()
_JSON = "config.json"
_LOCAL = "config.local.json"


def _get(doc: Any, path: list[str]) -> Any:
    for part in path:
        if not isinstance(doc, dict) or part not in doc:
            return _ABSENT
        doc = doc[part]
    return doc


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _rank(key: str, value: Any) -> int:
    order, default = _RANKED[key]
    if value is _ABSENT or value is None or value == "":
        value = default
    # By identity of type too: ``1 == True`` must not rank a number as a bool.
    for index, item in enumerate(order):
        if type(item) is type(value) and item == value:
            return index
    return len(order)


def _looser(key: str, incoming: Any, current: Any) -> bool:
    if key in _RANKED:
        return _rank(key, incoming) > _rank(key, current)
    kind = _KINDS[key]
    if kind == FLAG:
        return (incoming is not _ABSENT and bool(incoming)) and not (
            current is not _ABSENT and bool(current)
        )
    if kind == ANY:
        unset = (_ABSENT, None, "")
        return _canon(None if incoming in unset else incoming) != _canon(
            None if current in unset else current
        )
    old = {_canon(v) for v in current} if isinstance(current, list) else set()
    new = incoming if isinstance(incoming, list) else []
    return any(_canon(v) not in old for v in new)


def _set(doc: dict, path: list[str], value: Any) -> None:
    for part in path[:-1]:
        child = doc.get(part)
        if not isinstance(child, dict):
            child = doc[part] = {}
        doc = child
    if value is _ABSENT:
        doc.pop(path[-1], None)
    else:
        doc[path[-1]] = value


def hold_back(installed: dict[str, dict], live: dict[str, dict]) -> list[str]:
    """Give the archive documents this install's value for every held key they would loosen.

    *installed* maps ``config.json`` / ``config.local.json`` to the archive document the
    import will install over this install's, and is edited in place. *live* maps the
    same names to this install's documents (a missing one as ``{}``). A file not in
    *installed* stays as this install's. Each key is judged on the effective documents,
    and held in whichever installed file sets it. Returns the held keys, in
    :data:`HELD_KEYS` order.
    """

    def effective(docs: dict[str, dict]) -> dict:
        return _deep_merge(
            docs.get(_JSON, live.get(_JSON, {})), docs.get(_LOCAL, live.get(_LOCAL, {}))
        )

    ours_doc = _deep_merge(live.get(_JSON, {}), live.get(_LOCAL, {}))
    held: list[str] = []
    for key in HELD_KEYS:
        path = key.split(".")
        ours = _get(ours_doc, path)
        if not _looser(key, _get(effective(installed), path), ours):
            continue
        for doc in installed.values():
            if _get(doc, path) is not _ABSENT:
                _set(doc, path, ours)
        if _looser(key, _get(effective(installed), path), ours):
            # The loose value is an absent key reading as a looser default: write ours.
            _set(installed[_JSON] if _JSON in installed else installed[_LOCAL], path, ours)
        held.append(key)
    return held


def summary_lines(held: list[str]) -> list[str]:
    """One import summary item per place the held keys are set again. The ``(kept``
    opener keeps each out of the dashboard's applied count (``importedItemCount``)."""
    lines = []
    for place in (SETTINGS, CHANNELS, CONFIG_FILE):
        keys = [k for k in held if where_to_set(k) == place]
        if keys:
            lines.append(
                f"Security settings (kept as they are: {', '.join(keys)}; set them again in {place})"
            )
    return lines
