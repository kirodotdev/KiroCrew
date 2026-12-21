"""Which security settings an imported ``config.json`` / ``config.local.json`` may not loosen.

A dashboard import installs the archive's ``config.json`` (Replace; Merge only where this
install has none) and its ``config.local.json`` (Replace only). A real export carries both,
so they are not dropped. But a crafted archive could use them to switch off approvals or
the sandbox, or switch on a chat channel with someone else's bot, so each key in
:data:`HELD_KEYS` keeps this install's value when the archive's would loosen it. A same or
tighter value applies.

The list is short on purpose: only keys that widen what an outsider can do AND that the
owner sets back in one step. Both sides are judged on what the PRODUCT would load from
them: the two documents of each side go through the loader's own read-stage repairs and
build (``config.loader_pipeline.normalize_read_document`` and ``build_config``, then
``HooksConfig.from_dict`` for the hooks section), so legacy sections and spellings,
field defaults, platform defaults and value coercion read exactly as at load. A held key
is rewritten in the archive's documents to this install's value and the archive side is
loaded again until nothing it would load is looser; one that does not settle keeps this
install's documents whole (:class:`Unsettled`). The held keys are named in the import
summary with where to set each one again.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from kiro_crew.change_card_catalog_kinds import _SETTING_ORDER
from kiro_crew.config.resolution import _deep_merge
from kiro_crew.config.sections_dashboard import DEFAULT_APPROVAL_MODES
from kiro_crew.config.sections_slack import CODE_CHANNEL_APPROVAL_MODES
from kiro_crew.platform.governance_parts.matching import _ORDINAL_SCALES

#: A key whose value loosens when it is true.
FLAG = "flag"
#: A list whose new entry loosens.
GROWS = "grows"
#: A loaded value an archive may not add to or change at all (a grant's launch or app
#: repository bindings): any difference keeps this install's.
FIXED = "fixed"
#: A list whose entry this install has may not go (a pattern that asks first).
SHRINKS = "shrinks"
#: A value whose presence keeps something off (a deprecated block a channel stays off
#: for): an archive may not empty it.
HOLDS_OFF = "holds_off"
#: A list of who or what is admitted (a channel's allowed senders, rooms or channels):
#: any change to its members keeps this install's. Growing it admits someone, and so
#: can shrinking it: a lone allowed sender is the channel's owner when none is named
#: (``messaging.commands.is_channel_owner``), and on some channels an empty list admits
#: everyone. The readers treat it as a set, so a reordering alone is no change.
ADMITS = "admits"
#: A key whose every change can loosen (a channel's credential). Judged on the raw
#: documents: the loader may fill a credential from the environment on both sides.
ANY = "any"

#: Ranked keys: values from tightest to loosest, and the default a loaded ``None``
#: reads as. Each order is the product's own: the governance sandbox scale (``auto``
#: reads as ``standard``, as ``sandbox_tiers`` resolves it), ``DEFAULT_APPROVAL_MODES``,
#: ``CODE_CHANNEL_APPROVAL_MODES``, and ``change_card_catalog_kinds._SETTING_ORDER``
#: for the rest. An archive value not in the order reads as looser than every listed
#: one, and when this install's value is not in the order any change keeps it.
_DM_POLICIES = ("disabled", "allowlist", "open")
_RANKED: dict[str, tuple[tuple[Any, ...], Any]] = {
    "agent.sandbox": (tuple(reversed(_ORDINAL_SCALES["sandbox"])), "standard"),
    "agent.approval_mode": (_SETTING_ORDER["agent.approval_mode"], "auto"),
    "agent.sandbox_allow_no_isolation": (_SETTING_ORDER["agent.sandbox_allow_no_isolation"], False),
    "dashboard.tailscale.enabled": (_SETTING_ORDER["dashboard.tailscale.enabled"], False),
    # Not card-editable, so not in ``_SETTING_ORDER``.
    "dashboard.default_approval_mode": (DEFAULT_APPROVAL_MODES, "normal"),
    "slack.code_channel_defaults.approval_mode": (CODE_CHANNEL_APPROVAL_MODES, "ask"),
    # Who may DM the bot (``WeixinConfig`` / ``WhatsAppConfig.dm_policy``).
    "weixin.dm_policy": (_DM_POLICIES, "allowlist"),
    "whatsapp.dm_policy": (("disabled", "self", "allowlist", "open"), "self"),
}

#: A ranked value the product reads as another listed one.
_ALIASES: dict[str, dict[Any, Any]] = {"agent.sandbox": {"auto": "standard"}}

#: Every other held key and how a loosening is told.
_KINDS: dict[str, str] = {
    # Standing permission skipping, whichever of its spellings the file uses.
    "agent.dangerously_skip_permissions": FLAG,
    "agent.sandbox_allow_unsandboxed_exec": FLAG,
    "agent.apps_allow_third_party": FLAG,
    "agent.apps_trusted": GROWS,
    "agent.apps_trusted_local": GROWS,
    # The repository each trusted app name is bound to: moving, dropping or adding a
    # binding (to a name this install trusts without one) trusts another source.
    "agent.apps_trusted_repositories": FIXED,
    "hooks.auto_approve_tools": GROWS,
    "hooks.auto_approve_tool_identities": GROWS,
    # The server launch each identity grant is bound to: dropping or moving a binding
    # lets a launch the owner never approved run under the grant.
    "hooks.auto_approve_tool_identity_launches": FIXED,
    # Neither direction is safe to take: ``true`` trusts the peer's verified login,
    # and ``false`` also drops the login allowlist that login is checked against.
    "dashboard.tailscale.trust_identity": FIXED,
    # The allowlist identity trust is checked against: widening it admits another
    # login. Held as one pair with ``trust_identity`` (``_SPELLINGS``).
    "dashboard.tailscale.allowed_logins": FIXED,
    # Tool patterns that always ask first: dropping one lets that tool run unasked.
    "hooks.confirm_tools": SHRINKS,
    # Auto-approve every subagent tool call or ``spawn_run``, or a source's calls: the
    # same effect ``auto_approve_tools: ["*"]`` has, through another key.
    "hooks.auto_approve_subagent_tools": FLAG,
    "hooks.auto_approve_subagent_spawn": FLAG,
    "hooks.auto_approve_sources": GROWS,
    "dashboard.browser_local_origins": GROWS,
    # Refusals: tool patterns denied outright. The denied-command rules are not held
    # here: the keystone ``denied_commands.json`` replaces them at load
    # (``splice_denied_commands``), so their config.json copy is inert.
    "hooks.auto_deny_tools": SHRINKS,
    # The card that lets a deny rule be passed once from the dashboard.
    "agent.deny_override": FLAG,
    # Sandbox scope: directories kept read-only, the writable holes in them, a
    # harness's own floor, the external-sandbox handoff and the roots a sub-agent's
    # cwd may sit under; and the fetch refusal KAS keeps for an unapplied block.
    # One pair (``_SPELLINGS``): an exception only means something inside a read-only
    # path, so neither is judged or written back without the other.
    "agent.sandbox_readonly_paths": FIXED,
    "agent.sandbox_readonly_exceptions": FIXED,
    "agent.harness_sandbox": FIXED,
    "agent.codex_external_sandbox": FLAG,
    "agent.subagent_cwd_allowed_roots": GROWS,
    "agent.kas_fail_closed_web_fetch_blocked": HOLDS_OFF,
}

#: A channel a crafted archive switches on with its own bot lets a stranger chat with
#: the agent: every chat channel section's switch, and each credential it can read from
#: the config. Who each channel admits is held in :data:`_CHANNEL_ADMISSION`.
_CHANNEL_CREDENTIALS: dict[str, tuple[str, ...]] = {
    "telegram": ("bot_token",),
    "discord": ("bot_token",),
    "webex": ("bot_token", "wdm_base"),
    # The endpoint too where the channel sends its credential (from the config or the
    # environment), so a kept credential is never sent to an archive's host.
    "weixin": ("token", "account_id", "base_url"),
    "teams": ("app_id", "app_password"),
    "wecom": ("ws_url",),
    "feishu": (),
    "whatsapp": (),
    "imessage": (),
}
#: The endpoints among them: judged on the loaded value, which reads a legacy section
#: (``wechat``) the way the channel does; a credential is judged raw (see :data:`ANY`).
_ENDPOINTS = frozenset({"webex.wdm_base", "weixin.base_url", "wecom.ws_url"})
for _channel, _credentials in _CHANNEL_CREDENTIALS.items():
    _KINDS[f"{_channel}.enabled"] = FLAG
    for _credential in _credentials:
        _key = f"{_channel}.{_credential}"
        _KINDS[_key] = FIXED if _key in _ENDPOINTS else ANY
#: Per channel, who it admits: each sender, room or channel allow-list (``ADMITS``),
#: the switch that opens it wider (``FLAG``) and the owner it always admits
#: (``FIXED``). Read by each transport's ``authorize``.
_CHANNEL_ADMISSION: dict[str, dict[str, str]] = {
    "telegram": {
        "allowed_user_ids": ADMITS,
        "allowed_forum_chat_ids": ADMITS,
        "allow_forum": FLAG,
        "owner_user_id": FIXED,
    },
    "discord": {
        "allowed_user_ids": ADMITS,
        "allowed_thread_ids": ADMITS,
        "allowed_channel_ids": ADMITS,
        "owner_id": FIXED,
    },
    "webex": {
        "allowed_emails": ADMITS,
        "allowed_room_ids": ADMITS,
        "allow_group_rooms": FLAG,
        "owner_email": FIXED,
    },
    "weixin": {"allowed_user_ids": ADMITS, "owner_user_id": FIXED},
    "teams": {"allowed_emails": ADMITS, "owner_id": FIXED},
    "wecom": {"allowed_users": ADMITS, "allow_all_users": FLAG},
    "feishu": {"allowed_open_ids": ADMITS, "allowed_group_ids": ADMITS, "allow_group": FLAG},
    "whatsapp": {"allowed_wa_ids": ADMITS, "groups": FIXED},
    "imessage": {"allowed_handles": ADMITS},
    "slack": {
        # ``allowed_users`` and ``open_channels`` are not held: access ignores both
        # in this build (``is_allowed_user``, ``is_open_channel``).
        "trusted_bot_ids": ADMITS,
        "allowed_enterprise_ids": ADMITS,
        "thread_conductor_public_channels": FLAG,
    },
}
for _channel, _fields in _CHANNEL_ADMISSION.items():
    for _field, _kind in _fields.items():
        _KINDS[f"{_channel}.{_field}"] = _kind
_KINDS["slack.shared_access.enabled"] = FLAG
_KINDS["slack.shared_access.user_ids"] = ADMITS
# The Telegram channel stays off while the deprecated named-accounts block is set
# (``channel_boot._hoist_telegram``), so an archive that drops it would start the bot.
_KINDS["telegram.accounts"] = HOLDS_OFF

HELD_KEYS: tuple[str, ...] = tuple(_RANKED) + tuple(_KINDS)

_TAILNET_IDENTITY = ("dashboard.tailscale.trust_identity", "dashboard.tailscale.allowed_logins")
_READONLY_SCOPE = ("agent.sandbox_readonly_paths", "agent.sandbox_readonly_exceptions")
#: Every raw spelling the loader reads a held key from, the canonical one first, and any
#: key held with it as one pair. A held key is rewritten under each of them.
_SPELLINGS: dict[str, tuple[str, ...]] = {
    "agent.dangerously_skip_permissions": (
        "agent.dangerously_skip_permissions",
        "agent.dangerouslySkipPermissions",
        "agent.yolo",
    ),
    # The section was renamed; the loader still reads the old name when the new one
    # is absent (``build_config``).
    "wecom.enabled": ("wecom.enabled", "wechat.enabled"),
    "wecom.ws_url": ("wecom.ws_url", "wechat.ws_url"),
    "wecom.allowed_users": ("wecom.allowed_users", "wechat.allowed_users"),
    "wecom.allow_all_users": ("wecom.allow_all_users", "wechat.allow_all_users"),
    # One pair: identity trust loads on only beside a non-empty allowlist, so writing
    # back one without the other would not load as this install's.
    "dashboard.tailscale.trust_identity": _TAILNET_IDENTITY,
    "dashboard.tailscale.allowed_logins": _TAILNET_IDENTITY[::-1],
    "agent.sandbox_readonly_paths": _READONLY_SCOPE,
    "agent.sandbox_readonly_exceptions": _READONLY_SCOPE[::-1],
}

#: Where the owner sets each held key again. A key not named here has no Settings
#: control (``dangerously_skip_permissions`` is config-file-only by design).
SETTINGS = "Settings"
#: The tab is the English catalog's ``settings.tabs.channels.label``; a test pins it.
CHANNELS = "Settings -> Messaging Channels"
#: The new-chat default is saved by the All chats row of a chat's approval menu
#: (``ApprovalModePicker``), not by a Settings control.
CHAT_APPROVAL = "a chat's approval menu -> All chats"
CONFIG_FILE = "config.json"
_SET_IN_SETTINGS = frozenset(
    {
        "agent.sandbox",
        "agent.approval_mode",
        "agent.apps_allow_third_party",
        "agent.apps_trusted",
        "dashboard.browser_local_origins",
        "dashboard.tailscale.enabled",
        "dashboard.tailscale.trust_identity",
        "dashboard.tailscale.allowed_logins",
    }
)


#: Channel keys the Messaging Channels tab has no control for.
_NO_CHANNELS_CONTROL = _ENDPOINTS | {
    "telegram.accounts",
    "telegram.owner_user_id",
    "webex.owner_email",
    "weixin.owner_user_id",
    "slack.trusted_bot_ids",
}


def where_to_set(key: str) -> str:
    """Where the owner sets *key* again: Settings, its Messaging Channels tab, a chat's
    approval menu, or config.json."""
    if key in _SET_IN_SETTINGS:
        return SETTINGS
    if key == "dashboard.default_approval_mode":
        return CHAT_APPROVAL
    if key in _NO_CHANNELS_CONTROL:
        # Deprecated, a channel's service URL, or a field the Messaging Channels tab
        # has no control for: set in the config file (Settings -> Advanced).
        return CONFIG_FILE
    if key.split(".", 1)[0] in (*_CHANNEL_CREDENTIALS, "slack"):
        return CHANNELS
    return CONFIG_FILE


class Unsettled(Exception):
    """Rewriting the held keys did not make the archive's documents load as tight as
    this install's; the caller keeps this install's config documents whole."""

    def __init__(self, held: list[str]) -> None:
        super().__init__(", ".join(held))
        self.held = held


_ABSENT = object()
_JSON = "config.json"
_LOCAL = "config.local.json"
#: Passes of rewrite-and-reload before a hold is reported unsettled. Each pass writes
#: only this install's values, so two settle every shape a test has found.
_PASSES = 4


def _get(doc: Any, path: list[str]) -> Any:
    for part in path:
        if not isinstance(doc, dict) or part not in doc:
            return _ABSENT
        doc = doc[part]
    return doc


def _set(doc: dict, path: list[str], value: Any) -> None:
    """Set the leaf at *path* (remove it for ``_ABSENT``). A missing parent is created
    only to set a value; a parent that is there and not an object (a ``null`` that masks
    a section) is never replaced, so the write changes nothing else the loader reads."""
    for part in path[:-1]:
        if part not in doc:
            if value is _ABSENT:
                return
            doc[part] = {}
        child = doc[part]
        if not isinstance(child, dict):
            return
        doc = child
    if value is _ABSENT:
        doc.pop(path[-1], None)
    else:
        doc[path[-1]] = value


def patch_changes(target: dict, before: Any, after: Any) -> None:
    """Apply to *target* the leaves where *after* differs from *before*, and nothing
    else: a key *after* dropped is removed, a changed or added one is set, an object on
    both sides is walked. *target* is *before* plus fields the comparison never saw."""
    for key in set(before) | set(after):
        old, new = before.get(key, _ABSENT), after.get(key, _ABSENT)
        if isinstance(old, dict) and isinstance(new, dict) and isinstance(target.get(key), dict):
            patch_changes(target[key], old, new)
        elif new is _ABSENT:
            target.pop(key, None)
        elif old is _ABSENT or _canon(old) != _canon(new):
            target[key] = copy.deepcopy(new)


def _canon(value: Any) -> str:
    def plain(item: Any) -> Any:
        # A loaded set (a grant's launches) compares by its members, in order.
        return sorted(item, key=str) if isinstance(item, (set, frozenset)) else str(item)

    return json.dumps(value, sort_keys=True, default=plain)


def _load(
    base: dict, overlay: dict, base_present: bool | None = None
) -> tuple[Any, Any, frozenset[str]]:
    """The config and hooks config the product would load from *base* and *overlay*.

    In memory: the documents are copied, merged and repaired the way a disk read does,
    then built with a degraded-section record of its own, so judging an archive never
    touches the running gateway's.
    """
    from kiro_crew.config.loader_pipeline import (
        ConfigDocument,
        build_config_with_record,
        normalize_read_document,
    )
    from kiro_crew.hooks import HooksConfig

    base, overlay = copy.deepcopy(base), copy.deepcopy(overlay)
    data = _deep_merge(base, overlay) if overlay else base
    repaired = normalize_read_document(data)
    degraded: set[str] = set()
    cfg = build_config_with_record(
        ConfigDocument(
            ticket=0,
            path=Path(_JSON),
            data=data,
            # The disk read's rule: a ``config.json`` that is there loads, even ``{}``
            # (and then takes the platform defaults); with none, only a non-empty
            # overlay does. Without *base_present*, a non-empty base counts as there.
            loaded=bool(base or base_present) or bool(overlay),
            content_digest=None,
            overlay=overlay,
            overlay_keys=frozenset(overlay),
            agents_repaired=repaired,
        ),
        # Its own record: an archive's malformed section must not mark the running
        # gateway degraded, nor read what the gateway has recorded.
        degraded,
    )
    hooks_raw = cfg.hooks if isinstance(cfg.hooks, dict) else {}
    return cfg, HooksConfig.from_dict(hooks_raw), frozenset(degraded)


def _degraded(loaded: tuple[Any, ...], key: str) -> bool:
    """Whether the build recorded *key*, or a section above it, as degraded: a value
    it could not read as written, which the runtime may fail closed on."""
    return any(s == "*" or key == s or key.startswith(s + ".") for s in loaded[2])


def _loaded_value(loaded: tuple[Any, ...], key: str) -> Any:
    cfg, hooks = loaded[0], loaded[1]
    section, *rest = key.split(".")
    node = hooks if section == "hooks" else getattr(cfg, section)
    for part in rest:
        node = getattr(node, part)
    return node


def _typed(key: str, loaded: Any) -> Any:
    """*loaded*, with a ranked key's ``None`` read as the default it stands for."""
    return _ranked_value(key, loaded) if key in _RANKED else loaded


def _malformed(raw: dict, path: list[str], loaded: Any) -> bool:
    """Whether *raw* sets the key at *path*, or a section above it, in a shape the loader
    does not take as written: a section that is not an object, or a value whose type is
    not the loaded value's (a quoted ``"true"`` for a flag, a string for a list)."""
    node: Any = raw
    for part in path[:-1]:
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
        if node is not None and not isinstance(node, dict):
            return True
    if not isinstance(node, dict) or node.get(path[-1]) is None:
        return False
    value = node[path[-1]]
    if isinstance(value, list) and isinstance(loaded, (list, tuple, set, frozenset)):
        return False
    return type(value) is not type(loaded)


def _ranked_value(key: str, value: Any) -> Any:
    if value is None or value == "":
        value = _RANKED[key][1]
    aliases = _ALIASES.get(key, {})
    return aliases[value] if isinstance(value, str) and value in aliases else value


def _rank(key: str, value: Any) -> int | None:
    # By identity of type too: ``1 == True`` must not rank a number as a bool.
    for index, item in enumerate(_RANKED[key][0]):
        if type(item) is type(value) and item == value:
            return index
    return None


def _looser(key: str, incoming: Any, current: Any) -> bool:
    """Whether the archive's value for *key* loosens this install's. Both are loaded
    values, except for :data:`ANY` keys, which are raw (``_ABSENT`` when unset)."""
    if _canon(incoming) == _canon(current):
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
        return incoming is True and current is not True
    if kind == SHRINKS:
        theirs_set = {_canon(v) for v in incoming} if isinstance(incoming, list) else set()
        return any(
            _canon(v) not in theirs_set for v in (current if isinstance(current, list) else [])
        )
    if kind == HOLDS_OFF:
        return bool(current) and not bool(incoming)
    if kind == ADMITS:

        def members(value: Any) -> set[str]:
            return (
                {_canon(v) for v in value}
                if isinstance(value, (list, set, frozenset, tuple))
                else set()
            )

        return members(incoming) != members(current)
    if kind == FIXED:
        # Unequal already (checked above): any addition or change is held.
        return True
    if kind == ANY:
        unset = (_ABSENT, None, "")
        return _canon(None if incoming in unset else incoming) != _canon(
            None if current in unset else current
        )
    old = {_canon(v) for v in current} if isinstance(current, list) else set()
    new = incoming if isinstance(incoming, list) else []
    return any(_canon(v) not in old for v in new)


def hold_back(installed: dict[str, dict], live: dict[str, dict]) -> list[str]:
    """Give the archive documents this install's value for every held key they would loosen.

    *installed* maps ``config.json`` / ``config.local.json`` to the archive document the
    import will install over this install's, and is edited in place. *live* maps the
    same names to this install's documents; a name it leaves out is a file this install
    does not have, which loads as the runtime loads a missing file. A file not in
    *installed* stays as this install's. Returns the held keys, in :data:`HELD_KEYS`
    order. Raises :class:`Unsettled` when the archive side still loads looser after
    :data:`_PASSES` rewrites.
    """
    if not installed:
        return []
    # A name *live* does not carry is a file this install does not have.
    live_has_base = _JSON in live
    live_json, live_local = live.get(_JSON, {}), live.get(_LOCAL, {})
    ours_raw = _deep_merge(copy.deepcopy(live_json), copy.deepcopy(live_local))
    ours = _load(live_json, live_local, live_has_base)
    # The layer the loader reads last: a value written there cannot be masked.
    winning = installed[_LOCAL] if _LOCAL in installed else installed[_JSON]

    def sides() -> tuple[dict, dict]:
        return installed.get(_JSON, live_json), installed.get(_LOCAL, live_local)

    def loose_keys() -> list[str]:
        base, overlay = sides()
        # An installed base is a file after the import, even an empty one.
        theirs = _load(base, overlay, _JSON in installed or live_has_base)
        theirs_raw = _deep_merge(copy.deepcopy(base), copy.deepcopy(overlay))
        found = []
        for key in HELD_KEYS:
            path = key.split(".")
            if _KINDS.get(key) == ANY:
                if _looser(key, _get(theirs_raw, path), _get(ours_raw, path)):
                    found.append(key)
                continue
            theirs_value, ours_value = _loaded_value(theirs, key), _loaded_value(ours, key)
            if _looser(key, theirs_value, ours_value):
                found.append(key)
            elif _canon(_get(theirs_raw, path)) != _canon(_get(ours_raw, path)) and (
                _malformed(theirs_raw, path, _typed(key, theirs_value))
                or _malformed(ours_raw, path, _typed(key, ours_value))
                or _degraded(theirs, key)
                or _degraded(ours, key)
            ):
                # A value the loader does not take as written (wrong-typed, or
                # recorded degraded by the build), on either side, is
                # judged by what the runtime does with it, which a loaded value does
                # not show (a wrong-typed value can fail closed): any change keeps
                # this install's.
                found.append(key)
        return found

    held: list[str] = []
    for attempt in range(_PASSES):
        loose = loose_keys()
        if not loose:
            return [k for k in HELD_KEYS if k in held]
        for key in loose:
            if key not in held:
                held.append(key)
            targets = _write_spellings(key, _deep_merge(*map(copy.deepcopy, sides())))
            for spelling in targets:
                path = spelling.split(".")
                for name, doc in installed.items():
                    if attempt or _get(doc, path) is not _ABSENT:
                        # This install's value from the same file (removed where that
                        # file has none), so a value set only in the overlay, such as
                        # a channel token, is never copied into config.json.
                        _set(doc, path, _live_value(live.get(name, {}), key, spelling))
            if attempt and _KINDS.get(key) != ANY and _get(ours_raw, key.split(".")) is _ABSENT:
                # Still looser and this install sets no value of its own there: name the
                # value it loads where it wins (a legacy section, a masked parent, a
                # default). A value it does set was just written back above.
                leaf = key.rsplit(".", 1)[-1]
                where = next((t for t in targets if t.rsplit(".", 1)[-1] == leaf), key)
                _set(winning, where.split("."), json.loads(_canon(_loaded_value(ours, key))))
    if loose_keys():
        raise Unsettled([k for k in HELD_KEYS if k in held])
    return [k for k in HELD_KEYS if k in held]


def _section(spelling: str) -> str:
    return spelling.rsplit(".", 1)[0] if "." in spelling else ""


def _write_spellings(key: str, archive: dict) -> list[str]:
    """The spellings of *key* a write-back may set in the archive's documents (merged as
    *archive*): those in a section the archive already has, else those in the canonical
    one. A section alias the archive does not use (``wecom`` beside its ``wechat``) is
    never created, since the loader reads one section whole and a new one would hide
    every other value the archive set in the section it uses."""
    spellings = _SPELLINGS.get(key, (key,))
    present = [
        s
        for s in spellings
        if not _section(s) or isinstance(_get(archive, _section(s).split(".")), dict)
    ]
    canonical = _section(spellings[0])
    return present or [s for s in spellings if _section(s) == canonical]


def _live_value(doc: dict, key: str, spelling: str) -> Any:
    """This install's raw value for *spelling* in one of its files: under that spelling,
    else under another section's spelling of the same field (``wecom.ws_url`` for
    ``wechat.ws_url``), canonical first. ``_ABSENT`` when the file sets none."""
    value = _get(doc, spelling.split("."))
    if value is not _ABSENT:
        return value
    leaf = spelling.rsplit(".", 1)[-1]
    for other in _SPELLINGS.get(key, (key,)):
        if other.rsplit(".", 1)[-1] == leaf and _section(other) != _section(spelling):
            value = _get(doc, other.split("."))
            if value is not _ABSENT:
                return value
    return _ABSENT


def sets_key(docs: Any, key: str) -> bool:
    """Whether any of *docs* sets *key* under one of its spellings."""
    paths = [s.split(".") for s in _SPELLINGS.get(key, (key,))]
    return any(_get(doc, path) is not _ABSENT for doc in docs for path in paths)


def config_files(held: list[str], overlay: dict) -> dict[str, str]:
    """For each held key set only in a config file, the file that sets it after the
    import: ``config.local.json`` when the installed overlay names it (the loader reads
    it last), else ``config.json``."""
    return {
        key: _LOCAL if sets_key([overlay], key) else _JSON
        for key in held
        if where_to_set(key) == CONFIG_FILE
    }


def summary_lines(held: list[str], files: dict[str, str] | None = None) -> list[str]:
    """One import summary item per place the held keys are set again (*files*, from
    :func:`config_files`, splits the config-file keys by the file that holds each). The
    ``(kept`` opener keeps each out of the dashboard's applied count
    (``importedItemCount``)."""
    files = files or {}
    places: list[tuple[str, list[str]]] = []
    for place in (SETTINGS, CHANNELS, CHAT_APPROVAL):
        places.append((place, [k for k in held if where_to_set(k) == place]))
    for name in (_JSON, _LOCAL):
        keys = [k for k in held if where_to_set(k) == CONFIG_FILE and files.get(k, _JSON) == name]
        places.append((name, keys))
    return [
        f"Security settings (kept as they are: {', '.join(keys)}; set them again in {place})"
        for place, keys in places
        if keys
    ]
