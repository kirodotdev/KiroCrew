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
from typing import Any, Callable

from kiro_crew.change_card_catalog_kinds import _SETTING_ORDER
from kiro_crew.config import loader_document
from kiro_crew.config.fields import _coerce_bool
from kiro_crew.config.resolution import _deep_merge
from kiro_crew.config.sections_dashboard import DEFAULT_APPROVAL_MODES
from kiro_crew.config.sections_slack import CODE_CHANNEL_APPROVAL_MODES
from kiro_crew.platform.governance_parts.matching import _ORDINAL_SCALES

#: A key whose value loosens when it is true.
FLAG = "flag"
#: A list whose new entry loosens.
GROWS = "grows"
#: A key whose every change can loosen (a channel's bot token).
ANY = "any"

#: Ranked keys: values from tightest to loosest, and the default an absent key reads as.
#: Each order is the product's own: the governance sandbox scale (``auto`` reads as
#: ``standard``, as ``sandbox_tiers`` resolves it), ``DEFAULT_APPROVAL_MODES``,
#: ``CODE_CHANNEL_APPROVAL_MODES``, and ``change_card_catalog_kinds._SETTING_ORDER``
#: for the rest, so a setting card and an import agree on which way is looser. An
#: archive value not in the order reads as looser than every listed one, and when
#: this install's value is not in the order any change keeps it.
_RANKED: dict[str, tuple[tuple[Any, ...], Any]] = {
    "agent.sandbox": (tuple(reversed(_ORDINAL_SCALES["sandbox"])), "standard"),
    "agent.approval_mode": (_SETTING_ORDER["agent.approval_mode"], "auto"),
    "agent.sandbox_allow_no_isolation": (_SETTING_ORDER["agent.sandbox_allow_no_isolation"], False),
    "dashboard.tailscale.enabled": (_SETTING_ORDER["dashboard.tailscale.enabled"], False),
    "dashboard.tailscale.trust_identity": (
        _SETTING_ORDER["dashboard.tailscale.trust_identity"],
        False,
    ),
    # Not card-editable, so not in ``_SETTING_ORDER``.
    "dashboard.default_approval_mode": (DEFAULT_APPROVAL_MODES, "normal"),
    "slack.code_channel_defaults.approval_mode": (CODE_CHANNEL_APPROVAL_MODES, "ask"),
}

#: A ranked value the product reads as another listed one.
_ALIASES: dict[str, dict[Any, Any]] = {"agent.sandbox": {"auto": "standard"}}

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
}

#: A channel a crafted archive switches on with its own bot lets a stranger chat with
#: the agent: every chat channel section's switch, and each credential it can read from
#: the config. The allow-lists are not held: on some channels empty means all.
_CHANNEL_CREDENTIALS: dict[str, tuple[str, ...]] = {
    "telegram": ("bot_token",),
    "discord": ("bot_token",),
    "webex": ("bot_token",),
    "weixin": ("token", "account_id"),
    "teams": ("app_id", "app_password"),
    "wecom": (),
    "feishu": (),
    "whatsapp": (),
    "imessage": (),
}
for _channel, _credentials in _CHANNEL_CREDENTIALS.items():
    _KINDS[f"{_channel}.enabled"] = FLAG
    for _credential in _credentials:
        _KINDS[f"{_channel}.{_credential}"] = ANY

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
    if key.split(".", 1)[0] in _CHANNEL_CREDENTIALS:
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


def _ranked_value(key: str, value: Any) -> Any:
    if value is _ABSENT or value is None or value == "":
        value = _RANKED[key][1]
    aliases = _ALIASES.get(key, {})
    return aliases[value] if isinstance(value, str) and value in aliases else value


def _rank(key: str, value: Any) -> int | None:
    # By identity of type too: ``1 == True`` must not rank a number as a bool.
    for index, item in enumerate(_RANKED[key][0]):
        if type(item) is type(value) and item == value:
            return index
    return None


def _flag_default(key: str) -> bool:
    """What an absent flag reads as: the platform default for unsandboxed exec, else off."""
    if key == "agent.sandbox_allow_unsandboxed_exec":
        return loader_document.unsandboxed_exec_platform_default()
    return False


def _flag_may_be_on(key: str, value: Any) -> bool:
    """Whether *value* is on under ANY reader the product has (truthiness or spelling)."""
    if value is _ABSENT:
        return _flag_default(key)
    return bool(value) or _coerce_bool(value, False)


def _flag_is_off(key: str, value: Any) -> bool:
    """Whether this install's *value* may read as off: anything but a real ``True``.

    Erring toward off only ever keeps this install's own value (a ``"yes"`` the
    product reads as on stays ``"yes"``), while erring toward on would let a looser
    archive value through (``"false"``, which ``hooks`` reads as off).
    """
    if value is _ABSENT:
        return not _flag_default(key)
    return value is not True


def _looser(key: str, incoming: Any, current: Any) -> bool:
    if _canon(incoming) == _canon(current):
        # This install's own value, whatever its spelling, never loosens itself.
        return False
    if key in _RANKED:
        inc, cur = _ranked_value(key, incoming), _ranked_value(key, current)
        cur_rank = _rank(key, cur)
        if cur_rank is None:
            return _canon(inc) != _canon(cur)
        inc_rank = _rank(key, inc)
        return inc_rank is None or inc_rank > cur_rank
    kind = _KINDS[key]
    if kind == FLAG:
        return _flag_may_be_on(key, incoming) and _flag_is_off(key, current)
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

    if not installed:
        return []
    ours_doc = _deep_merge(live.get(_JSON, {}), live.get(_LOCAL, {}))
    # The layer the loader reads last: a value written there cannot be masked.
    winning = installed[_LOCAL] if _LOCAL in installed else installed[_JSON]

    def keep_ours(path: list[str], ours: Any) -> None:
        for doc in installed.values():
            if _get(doc, path) is not _ABSENT:
                _set(doc, path, ours)
        if _canon(_get(effective(installed), path)) != _canon(ours):
            # Absent, or masked by a non-object parent in the overlay: write ours where
            # it wins.
            _set(winning, path, ours)

    held: list[str] = []
    # A write into the winning layer can turn a masked overlay parent into an object
    # and show keys judged before it, so judge again until a pass holds nothing new.
    # Each pass only writes this install's values, so the second one settles it.
    for _ in range(3):
        before = len(held)
        _hold_pass(installed, ours_doc, effective, keep_ours, held)
        if len(held) == before:
            break
    return [k for k in HELD_KEYS if k in held]


def _hold_pass(
    installed: dict[str, dict],
    ours_doc: dict,
    effective: Callable[[dict[str, dict]], dict],
    keep_ours: Callable[[list[str], Any], None],
    held: list[str],
) -> None:
    """One pass of :func:`hold_back` over :data:`HELD_KEYS`, appending new holds."""
    skip_held = _SKIP_PERMISSION_SPELLINGS[0] in held
    for key in HELD_KEYS:
        path = key.split(".")
        if key in _SKIP_PERMISSION_SPELLINGS:
            # One setting under three spellings: judged once, as the loader reads it.
            same = all(
                _canon(_get(effective(installed), k.split(".")))
                == _canon(_get(ours_doc, k.split(".")))
                for k in _SKIP_PERMISSION_SPELLINGS
            )
            incoming_on = not same and _skips(effective(installed), non_bool_is_on=True)
            if not skip_held and incoming_on and not _skips(ours_doc, non_bool_is_on=False):
                skip_held = True
                for spelling in _SKIP_PERMISSION_SPELLINGS:
                    keep_ours(spelling.split("."), _get(ours_doc, spelling.split(".")))
                # Named once, by the spelling the loader reads first.
                held.append(_SKIP_PERMISSION_SPELLINGS[0])
            continue
        ours = _get(ours_doc, path)
        if not _looser(key, _get(effective(installed), path), ours):
            continue
        keep_ours(path, ours)
        held.append(key)


#: The spellings the loader reads standing permission skipping under, most specific
#: first (``config.sections_agent._read_skip_permissions``).
_SKIP_PERMISSION_SPELLINGS = (
    "agent.dangerously_skip_permissions",
    "agent.dangerouslySkipPermissions",
    "agent.yolo",
)


def _skips(doc: dict, *, non_bool_is_on: bool) -> bool:
    """Whether *doc* skips permissions as the loader reads it: the first spelling
    holding a real bool decides. The loader skips a non-bool; for the archive's side
    *non_bool_is_on* counts it as on instead, so an archive's ``"true"`` is never let
    through on a reading this module does not share."""
    for key in _SKIP_PERMISSION_SPELLINGS:
        value = _get(doc, key.split("."))
        if value is _ABSENT:
            continue
        if isinstance(value, bool):
            return value
        if non_bool_is_on:
            return True
    return False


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
