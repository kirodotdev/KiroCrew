"""Which permissions a new app version asks for that the installed one did not.

An automatic update must never be the moment an app gains a capability. The
manual Update path handles widening in two ways of its own: added
``permissions.api`` / ``permissions.events`` entries are held back until the
owner approves them, and an added ``permissions.sessionApproval`` turns the app
off until it is re-enabled. Every other permission takes effect with the new
manifest, and so does the manifest's ``desktop`` block (the windows and global
shortcuts the desktop shell hosts). An update nobody pressed has no consent
moment at all, so the automatic path refuses any widening before files move and
posts a note instead.

Pure functions over manifest permissions and the ``desktop`` block, so the refusal can be computed both
before a registry clone (from the prefetched manifest, to skip work that would
be thrown away) and again inside ``update_app`` (from the copied manifest,
which is the one that would actually run).
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

from kiro_crew.apps.browser_recipes import GRANT_FAMILY as RECIPE_FAMILY
from kiro_crew.apps.browser_recipes import browser_recipe_grant_entries
from kiro_crew.apps.chat_launch import ChatLaunch, parse_chat_launch
from kiro_crew.apps.connection_call_grants import GRANT_FAMILY as CONNECTION_CALLS
from kiro_crew.apps.connection_call_grants import declared_entries as declared_connection_entries
from kiro_crew.apps.desktop_manifest import (
    _SAME_KEY,
    SHORTCUT_PLATFORMS,
    DesktopConfig,
    DesktopShortcut,
    DesktopWindow,
    canonical_accelerator,
)
from kiro_crew.apps.kas_session_grant import GRANT_FAMILY as KAS_SESSION
from kiro_crew.apps.kas_session_grant import declared_entries as declared_kas_session_entries

#: Error code an update refused for new consent answers with. The automatic
#: updater keys its needs-consent note on it; the route returns it unchanged.
NEEDS_CONSENT_CODE = "app_update_needs_consent"

#: Error code an automatic update answers with when the source it would copy
#: is not newer than what is installed. The index row can advertise a version
#: the clone does not carry; installing it would be a silent downgrade.
NOT_NEWER_CODE = "app_update_not_newer"

#: Each added entry is a widening. ``reachableByUserSessions``, ``desktopCapabilities``,
#: ``browserSites``, ``browser``, ``bots``, ``kiroOperations``, ``githubCli``, ``crewApi``,
#: ``awsCli`` and ``workflows`` are grants the manual Update holds back until the owner approves them on
#: the app's page, as it does a new API path.
_LIST_FIELDS = (
    "api",
    "events",
    "mcpTools",
    "exposeToApps",
    "reachableByUserSessions",
    "desktopCapabilities",
    "browserSites",
    "browser",
    "bots",
    "kiroOperations",
    "githubCli",
    "crewApi",
    "awsCli",
    "workflows",
    "hostData",
    "harnessRequirements",
)
#: ``memberThreads`` is the scope of ``sessionApproval`` that reaches Bot threads. The
#: manual Update disables an app that newly declares it on a held grant, so turning it
#: on is a widening too. ``agentTurns`` lets the app run agent turns through
#: ``ctx.turns`` and ``workerAutoApprove`` lets its workers run tools without asking,
#: so an update that turns either on waits for the owner. ``chatSlots`` lets the app
#: open chats of its own, ``hiddenSessions`` keeps them out of the session lists,
#: ``webhookSource`` takes inbound deliveries on its routes, ``mcpInventory``
#: reads the operator's MCP server and tool names, ``members`` creates and runs
#: Bots of the app's own, ``pullRequests`` reads pull requests under the owner's
#: code site sign-in, ``hosts`` launches remote machines in the owner's AWS
#: account, and ``webhookConnections`` makes webhook tokens for the app's own Bots and
#: chats; each is shown at the trust prompt, so turning one on waits for the owner too.
_BOOL_FIELDS = (
    "storage",
    "network",
    "cron",
    "sessionApproval",
    "memberThreads",
    "spawn",
    "jobs",
    "proposeCrewmate",
    "agentTurns",
    "workerAutoApprove",
    "chatSlots",
    "hiddenSessions",
    "webhookSource",
    "mcpInventory",
    "sandboxedChildren",
    "members",
    "unattended",
    "slack",
    "pods",
    "pullRequests",
    "hosts",
    "webhookConnections",
)
#: ``Permissions`` fields that grant nothing: ``bad_browser_sites``,
#: ``bad_kiro_operations``, ``bad_browser_recipes``, ``bad_aws_cli`` and
#: ``bad_connection_calls`` only record that ``browserSites``, ``kiroOperations``,
#: ``browserRecipes``, ``awsCli`` or ``connectionCalls`` did not parse, and the
#: manifest's validation refuses that. ``unknown_keys`` lists the keys the
#: manifest named that Kiro Crew does not know, which grant nothing either.
_NOT_PERMISSIONS = (
    "bad_browser_sites",
    "bad_kiro_operations",
    "bad_browser_recipes",
    "bad_aws_cli",
    "bad_host_data",
    "bad_connection_calls",
    "bad_harness_requirements",
    "bad_kas_session",
    "unknown_keys",
)
#: ``permissions.memory`` from narrowest to widest.
_MEMORY_RANK = {"": 0, "app-scoped": 1, "shared": 2}


def _get(permissions: Any, key: str) -> Any:
    if isinstance(permissions, dict):
        return permissions.get(key)
    return getattr(permissions, key, None)


def parsed_chat_launch(value: Any) -> ChatLaunch | None:
    """A ``chatLaunch`` value as parsed, from a ``Permissions`` field or a raw dict.

    A raw dict comes without its app's name, so its ``ownKey`` is read as if the prefix
    named the app: the widest reading, which never hides an added key.
    """
    if isinstance(value, ChatLaunch):
        return value
    if not isinstance(value, dict):
        return None
    return parse_chat_launch(value, str(value.get("keyPrefix", "")).removesuffix("-"))


def _strings(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {v for v in value if isinstance(v, str) and v}


def added_list_entries(old: Any, new: Any, key: str) -> list[str]:
    """The entries of the list permission *key* that *new* has and *old* does not, sorted."""
    return sorted(_strings(_get(new, key)) - (set() if old is None else _strings(_get(old, key))))


def widened_permissions(old: Any, new: Any) -> list[str]:
    """Names of the permissions *new* grants beyond *old*, in a stable order.

    *old* and *new* are ``Permissions`` objects or raw manifest dicts. ``None``
    for *old* means the installed manifest could not be read, so nothing is
    known to be approved and every permission *new* declares counts as added.
    A ``memory`` value outside the known scale counts as widened whenever it
    differs, since its meaning cannot be ranked. A ``chatLaunch`` widens unless
    every chat it admits the installed one admitted too (``ChatLaunch.within``). A
    ``browserRecipes`` recipe widens when it is added or any of its steps changed. An ``mcpTools`` list that goes
    from some entries to none counts as widened, because an empty list means
    the app is not limited to named tools.
    """
    if new is None:
        return []
    widened: list[str] = []
    for key in _LIST_FIELDS:
        new_entries = _strings(_get(new, key))
        old_entries = set() if old is None else _strings(_get(old, key))
        if key == "mcpTools" and old is not None:
            # An empty ``mcpTools`` is not "no tools": ``managed_tool_exclusion``
            # reads it as no restriction. So emptying a list widens access, and
            # going from empty to a named list narrows it.
            if old_entries and (not new_entries or new_entries - old_entries):
                widened.append(key)
        elif new_entries - old_entries:
            widened.append(key)
    for key in _BOOL_FIELDS:
        if _get(new, key) is True and (old is None or _get(old, key) is not True):
            widened.append(key)
    # A recipe's grant entry is its whole definition, so a changed step is a new
    # entry the owner has not approved, like an added recipe.
    new_recipes = set(browser_recipe_grant_entries(new)[RECIPE_FAMILY])
    old_recipes = set() if old is None else set(browser_recipe_grant_entries(old)[RECIPE_FAMILY])
    if new_recipes - old_recipes:
        widened.append(RECIPE_FAMILY)
    # ``connectionCalls`` is an object of slug to tools: each ``<slug>/<tool>`` entry is
    # a grant the owner approves, so an added one widens.
    new_calls = set(declared_connection_entries(_get(new, CONNECTION_CALLS)))
    old_calls = (
        set() if old is None else set(declared_connection_entries(_get(old, CONNECTION_CALLS)))
    )
    if new_calls - old_calls:
        widened.append(CONNECTION_CALLS)
    # ``kasSession`` names modes and settings keys: each is an entry the owner approves.
    new_kas = set(declared_kas_session_entries(_get(new, KAS_SESSION)))
    old_kas = set() if old is None else set(declared_kas_session_entries(_get(old, KAS_SESSION)))
    if new_kas - old_kas:
        widened.append(KAS_SESSION)
    new_launch = parsed_chat_launch(_get(new, "chatLaunch"))
    if new_launch is not None and (
        old is None or not new_launch.within(parsed_chat_launch(_get(old, "chatLaunch")))
    ):
        widened.append("chatLaunch")
    new_memory = _get(new, "memory") or ""
    old_memory = "" if old is None else (_get(old, "memory") or "")
    if new_memory != old_memory:
        new_rank = _MEMORY_RANK.get(new_memory) if isinstance(new_memory, str) else None
        old_rank = _MEMORY_RANK.get(old_memory) if isinstance(old_memory, str) else None
        if new_rank is None or old_rank is None or new_rank > old_rank:
            widened.append("memory")
    return widened


def default_chords(shortcut: DesktopShortcut) -> tuple[str, ...]:
    """The keys *shortcut* defaults to on each platform, two spellings of one chord alike.

    Spellings overlap per platform (on macOS ``CommandOrControl``, ``Command`` and
    ``Super`` are all Cmd), so each default is reduced to the keys it presses there.
    """
    chords: list[str] = []
    for platform in SHORTCUT_PLATFORMS:
        chord = shortcut.default_for(platform)
        canonical = canonical_accelerator(chord)[0]
        if canonical:
            *mods, key = canonical.split("+")
            same = _SAME_KEY[0 if platform == "macos" else 1]
            chord = "+".join([*sorted({same.get(m, m) for m in mods}), key])
        chords.append(chord)
    return tuple(chords)


def added_desktop(
    old: DesktopConfig | None, new: DesktopConfig
) -> tuple[list[DesktopWindow], list[DesktopShortcut]]:
    """The windows and shortcuts with which *new* asks the desktop shell for more than *old* did.

    The manifest's ``desktop`` block sits beside ``permissions``, and the trust prompt
    shows its windows with the grants: they run the app's own code on the desktop,
    over every other program. So the block widens when a window is added, changes
    ``kind``, turns ``openOnEnable`` on or starts to span every display, and when a
    shortcut is added or the chord it defaults to changes on any platform (the shell
    holds a chord away from every other program). A window's size, position and
    other panel styling are not compared, so a restyled window still updates on its
    own, and so does a block that only drops or narrows what it asked for. ``None``
    for *old* means the installed manifest could not be read, so every window and
    shortcut *new* declares counts as added.
    """
    old_windows = {} if old is None else {w.id: w for w in old.windows}
    old_chords = {} if old is None else {s.id: default_chords(s) for s in old.shortcuts}

    def _asks_more(window: DesktopWindow) -> bool:
        before = old_windows.get(window.id)
        return (
            before is None
            or window.kind != before.kind
            or (window.openOnEnable and not before.openOnEnable)
            or (window.displays == "all" and before.displays != "all")
        )

    return (
        [w for w in new.windows if _asks_more(w)],
        [s for s in new.shortcuts if old_chords.get(s.id) != default_chords(s)],
    )


def widened_desktop(old: DesktopConfig | None, new: DesktopConfig) -> list[str]:
    """``["desktop"]`` when :func:`added_desktop` names something, else ``[]``."""
    return ["desktop"] if any(added_desktop(old, new)) else []


#: The refusal for an automatic update whose installed manifest cannot be read.
#: Without it nothing is known to be approved, and a new version that declares
#: less (an ``mcpTools`` list dropped to empty means unrestricted) would compare
#: as no widening, so the owner decides instead.
UNREADABLE_BASELINE_REFUSAL = (
    "the installed app's manifest could not be read, so the permissions the new "
    "version asks for cannot be compared with what was approved"
)


def consent_refusal(widened: list[str]) -> str:
    """The error text for an update held back for *widened* permissions."""
    return "the new version asks for permissions this app does not have yet: " + ", ".join(widened)


# The scope an automatic update runs in. A ContextVar rather than a parameter
# because the registry pipeline reaches ``update_app`` several calls down, and
# ``asyncio.to_thread`` copies the context into its worker, so the check at the
# replacement boundary sees the same answer the caller set.
_REFUSE_WIDENING: ContextVar[bool] = ContextVar("app_update_refuse_widening", default=False)


@contextmanager
def refusing_permission_widening() -> Iterator[None]:
    """Within this block, an app update that widens permissions is refused."""
    token = _REFUSE_WIDENING.set(True)
    try:
        yield
    finally:
        _REFUSE_WIDENING.reset(token)


def permission_widening_refused() -> bool:
    """Whether the current update runs inside :func:`refusing_permission_widening`."""
    return _REFUSE_WIDENING.get()
