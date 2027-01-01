"""A pressed Update asks once when the new version gains something the moment it lands.

``update_app`` holds an added grant (``STAGED_GRANT_FAMILIES``: API paths, Bots, hosts
and so on) back until the owner approves it on the app's page, and turns an app off
that newly asks for session control. Everything else a manifest adds works at once:
the chats an app may open, its desktop windows and shortcuts, a schedule, sub-agents.
Nothing named those before the person pressed Update, so an update a person asked for
is refused with :data:`ASK_CODE`, the list of what is new and a digest of that list.
The same request with the digest goes through.

The digest covers the app, the version and the added entries, exactly what the list shows,
with a shortcut's keys in one spelling and the whole new chat launch (:func:`_covered`).
Two places compare it with the manifest they are about to register, under the app's
lifecycle lock: ``update_app``, and the registration of a self-managed app
(:func:`settled`). So a yes to one version never approves another. It is never stored. The
check runs earlier too, so that a no comes before anything ran or stopped: a local folder
before its app is stopped, a registry app on the prefetched and the cloned manifest, then on
what its build and its ``onInstall`` left. The first two ask only a request without a digest.

A build or a script can rewrite the manifest, so one update can ask more than once. Its
answer then carries the digests already given with the new one (:data:`_JOIN`), and each
check takes any of them: the person said yes to each of those lists.

An automatic update asks nobody: it refuses any widening (``update_consent``). An
adoption of a former built-in has a consent of its own and never enters this scope.
"""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from kiro_crew.apps.update_consent import (
    added_desktop,
    added_list_entries,
    default_chords,
    parsed_chat_launch,
    widened_permissions,
)

if TYPE_CHECKING:
    from kiro_crew.apps.manager import UpdateWaits

#: The code of an update that waits for the person's yes to what it adds.
ASK_CODE = "app_update_adds_permissions"
#: Session control: an update that newly asks for it leaves the app off until the owner
#: turns it on again and confirms it there.
_SESSION_CONTROL = ("sessionApproval", "memberThreads")

#: Between the digests of one request.
_JOIN = "."
#: Digests one request may carry: more than the manifests one update can show.
_MOST = 8
_DIGEST = re.compile(r"[0-9a-f]{64}")

# The digests the request carries; ``None`` outside a pressed update. A ContextVar because
# the registry pipeline reaches ``update_app`` several calls down
# (``update_consent._REFUSE_WIDENING``).
_ASKING: ContextVar[tuple[str, ...] | None] = ContextVar("app_update_asking", default=None)


@contextmanager
def asking(consent: Any) -> Iterator[None]:
    """Within this block an app update asks for what it adds, unless *consent* names it."""
    token = _ASKING.set(_digests(consent))
    try:
        yield
    finally:
        _ASKING.reset(token)


def _digests(consent: Any) -> tuple[str, ...]:
    """The digests *consent* carries, none unless it is exactly a list this module gave."""
    if not isinstance(consent, str):
        return ()
    given = consent.split(_JOIN)
    if len(given) > _MOST or not all(_DIGEST.fullmatch(one) for one in given):
        return ()
    return tuple(given)


def additions(old: Any, new: Any) -> dict[str, Any]:
    """What *new* gains at once beyond *old* (``AppManifest``), ``{}`` for nothing.

    ``permissions`` maps each added permission to what is new in it, and ``desktop``
    holds the windows and shortcuts that are new or ask for more. ``None`` for *old*
    means the installed manifest cannot be read, so all of it counts as new. An
    ``mcpTools`` of ``[]`` means the app may use every tool, not only named ones.
    """
    from kiro_crew.apps.manager import STAGED_GRANT_FAMILIES

    before = None if old is None else old.permissions
    permissions: dict[str, Any] = {}
    for family in widened_permissions(before, new.permissions):
        if family in STAGED_GRANT_FAMILIES or family in _SESSION_CONTROL:
            continue
        value = getattr(new.permissions, family)
        if family == "memory" and value.strip().lower() in ("", "false", "none"):
            continue  # A JSON ``false`` is stored as text and asks for nothing.
        if family == "chatLaunch":
            value = _added_launch(None if before is None else before.chatLaunch, value)
        elif family == "exposeToApps" and before is not None and "*" in before.exposeToApps:
            continue  # Every app could see them already.
        elif isinstance(value, list):
            value = added_list_entries(None if old is None else before, new.permissions, family)
        permissions[family] = value
    if old is None and not new.permissions.mcpTools:
        # Not "no tools": see above. Whether it was limited before is not known.
        permissions["mcpTools"] = []
    windows, shortcuts = added_desktop(None if old is None else old.desktop, new.desktop)
    desktop: dict[str, Any] = {}
    if windows:
        desktop["windows"] = _shown(windows, _WINDOW_FIELDS)
    if shortcuts:
        desktop["shortcuts"] = _shown(shortcuts, _SHORTCUT_FIELDS)
    return {
        **({"permissions": permissions} if permissions else {}),
        **({"desktop": desktop} if desktop else {}),
    }


#: What the person is shown, and so what the digest covers, of a window and a shortcut. A
#: new size or script of a window they allowed is not asked about again.
_WINDOW_FIELDS = ("id", "kind", "openOnEnable", "displays")
_SHORTCUT_FIELDS = ("id", "accelerator", "platformAccelerators")


def _shown(entries: list[Any], fields: tuple[str, ...]) -> list[dict[str, Any]]:
    """By name: the order a manifest lists them in says nothing."""
    whole = sorted((entry.to_dict() for entry in entries), key=lambda entry: str(entry["id"]))
    return [{key: entry[key] for key in fields if key in entry} for entry in whole]


def _added_launch(old: Any, new: Any) -> dict[str, Any] | bool:
    """What the ``chatLaunch`` *new* admits beyond *old*: all of it, or, with ``changed``
    set, only what changed.

    The agents that are new, a key or a folder that is another one (an empty folder means
    none), and in ``gains`` which agents get which memory modes with it: a new agent all of
    them, a known one the new modes, and under another key or folder every agent all.
    """
    launch, before = parsed_chat_launch(new), parsed_chat_launch(old)
    if launch is None:
        return True
    agents, modes = sorted(launch.agents), list(launch.memory_modes)
    if before is None:
        return {**launch.to_dict(), "agents": agents}
    added: dict[str, Any] = {"changed": True}
    if new_agents := [a for a in agents if a not in before.agents]:
        added["agents"] = new_agents
    another_key = launch.key_prefix != before.key_prefix or (launch.own_key and not before.own_key)
    if another_key:
        added["keyPrefix"] = launch.key_prefix
        if launch.own_key:
            added["ownKey"] = True
    if launch.folder != before.folder:
        added["folder"] = launch.folder
    all_new = agents if another_key or launch.folder != before.folder else new_agents
    gains = [(all_new, modes)]
    gains.append(
        (
            [a for a in agents if a not in all_new],
            [m for m in modes if m not in before.memory_modes],
        )
    )
    added["gains"] = [{"agents": who, "memoryModes": what} for who, what in gains if who and what]
    return added


def _covered(new: Any, added: dict[str, Any]) -> dict[str, Any]:
    """What a yes to *added* covers: *added*, with the keys of a shortcut as each platform
    holds them (one binding has many spellings), and with the whole chat launch of *new*,
    since its agents, modes, key and folder admit a chat only together."""
    covered = {family: dict(entries) for family, entries in added.items()}
    if "chatLaunch" in covered.get("permissions", {}):
        launch = parsed_chat_launch(new.permissions.chatLaunch)
        whole = None if launch is None else {**launch.to_dict(), "agents": sorted(launch.agents)}
        covered["permissions"]["chatLaunch"] = [added["permissions"]["chatLaunch"], whole]
    if "shortcuts" in covered.get("desktop", {}):
        shown = {shortcut["id"] for shortcut in added["desktop"]["shortcuts"]}
        covered["desktop"]["shortcuts"] = sorted(
            [s.id, default_chords(s)] for s in new.desktop.shortcuts if s.id in shown
        )
    return covered


def consent_for(new: Any, added: dict[str, Any]) -> str:
    """The digest that approves exactly *added* in the manifest *new*."""
    covered = [new.name, new.version, _covered(new, added)]
    text = json.dumps(covered, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def added_names(added: dict[str, Any]) -> list[str]:
    """The names of what *added* holds, for a log line and a one-line answer."""
    return [*added.get("permissions", {}), *(["desktop"] if added.get("desktop") else [])]


def question(
    old: Any, new: Any, *, early: bool = False, checkout_bytes: bytes | None = None
) -> dict[str, Any] | None:
    """What this update must ask before it goes on, as the fields of its answer.

    ``None`` when nobody asked for the update, it adds nothing, or the request names
    exactly this. An *early* look only spares a build: it asks a request without a digest
    and leaves one with any digest to the checks after the build.
    """
    given = _ASKING.get()
    if given is None or (early and given):
        return None
    added = additions(old, new)
    if not added:
        return None
    consent = consent_for(new, added)
    if checkout_bytes is not None:
        consent = hashlib.sha256(consent.encode("ascii") + checkout_bytes).hexdigest()
    if consent in given:
        return None
    # A build can write another version each time. Then no yes is ever the last one, so the
    # update ends with an error that asks nothing.
    more = _JOIN.join([*given, consent]) if len(given) < _MOST else None
    return {"version": new.version, "added": added, "consent": more}


def refusal(name: str, asks: dict[str, Any]) -> dict[str, Any]:
    """The answer of an update that waits for the yes :func:`question` asks for."""
    _audit(name, asks["version"], asks["added"], "rejected")
    return {"ok": False, "name": name, "error": refusal_text(asks), "code": ASK_CODE, **asks}


def waits(name: str, asks: dict[str, Any]) -> UpdateWaits:
    """:func:`refusal` as the result ``update_app`` returns."""
    from kiro_crew.apps.manager import UpdateWaits

    _audit(name, asks["version"], asks["added"], "rejected")
    return UpdateWaits(
        ok=False, name=name, error=refusal_text(asks), error_code=ASK_CODE, asks=asks
    )


def refusal_text(asks: dict[str, Any]) -> str:
    """The sentence for a caller that shows no list of its own."""
    if asks["consent"] is None:
        return (
            f"what the new version asks for changed {_MOST} times while it was being "
            "installed, so nobody can agree to it; nothing was updated. Tell the app's maker"
        )
    return (
        f"version {asks['version']} asks for more than the installed one "
        f"({', '.join(added_names(asks['added']))}); nothing was updated. Review it on the "
        "app's page and update from there"
    )


def _audit(name: str, version: str, added: dict[str, Any], outcome: str) -> None:
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller="app_update",
        operation="update_permissions",
        outcome=outcome,
        resources=f"name={name!r} version={version} added={','.join(added_names(added))}",
    )


def settled(
    name: str, old: Any, new: Any, *, checkout_bytes: bytes | None = None
) -> dict[str, Any] | None:
    """:func:`question` right before *new* is registered, with the yes on record."""
    asks = question(old, new, checkout_bytes=checkout_bytes)
    if asks is None and _ASKING.get() and (added := additions(old, new)):
        _audit(name, new.version, added, "allowed")
    return asks


def installed_question(name: str, new: Any, *, early: bool = False) -> dict[str, Any] | None:
    """:func:`question` against the installed app *name*. Blocking."""
    if _ASKING.get() is None:
        return None
    from kiro_crew.apps.manager import get_app, get_app_manifest

    if get_app(name) is None:
        return None
    return question(get_app_manifest(name), new, early=early)


def settled_installed(name: str, new: Any) -> dict[str, Any] | None:
    """:func:`settled` against the installed app *name*. Blocking."""
    if _ASKING.get() is None:
        return None
    from kiro_crew.apps.manager import get_app, get_app_manifest

    return None if get_app(name) is None else settled(name, get_app_manifest(name), new)


def folder_question(name: str, source: str) -> dict[str, Any] | None:
    """:func:`installed_question` for the app folder *source*. Blocking.

    A folder ``update_app`` would refuse asks nothing: its own refusal is the answer.
    """
    if _ASKING.get() is None:
        return None
    from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, _validate_source_path
    from kiro_crew.apps.manifest import AppManifest

    try:
        folder = Path(source).expanduser().resolve()
        if not folder.is_dir() or _validate_source_path(folder):
            return None
        manifest = AppManifest.from_json_file(folder / APP_MANIFEST_FILENAME)
    except (OSError, RuntimeError, ValueError):
        return None
    if manifest.name != name:
        return None
    return installed_question(name, manifest)


def added_lines(added: dict[str, Any]) -> list[str]:
    """*added* in plain words for the terminal, nothing left out. A line that starts with a
    space goes on with the entry above it."""
    lines: list[str] = []
    for family, value in added.get("permissions", {}).items():
        if family == "chatLaunch" and isinstance(value, dict):
            lines += _launch_lines(value)
        elif family == "mcpTools" and not value:
            lines.append("Use every Kiro Crew tool in its agents, not only named ones")
        elif family == "mcpTools":
            lines += _listed("Use these Kiro Crew tools in its agents", value)
        elif family == "exposeToApps":
            lines += _listed("Show its chats and sub-agents to other apps", value)
        elif family == "memory":
            lines.append(f"Memory access: {value}")
        else:
            lines.append(_WORDS.get(family, family))
    desktop = added.get("desktop", {})
    lines += _listed("Desktop windows", [_window(w) for w in desktop.get("windows", [])])
    keys = [_keys(shortcut) for shortcut in desktop.get("shortcuts", [])]
    lines += _listed("Keyboard shortcuts that work in every program", keys)
    return lines


def _launch_lines(launch: dict[str, Any]) -> list[str]:
    lines = _listed("Open chats for you with", launch.get("agents", [])) or [
        "Open chats for you, now"
    ]
    if key := launch.get("keyPrefix"):
        own = f"{key[:-1]} or " if launch.get("ownKey") else ""
        lines.append(f"  under the chat key {own}{key}...")
    if "folder" in launch:
        folder = launch["folder"]
        lines.append(f"  in the folder {folder}" if folder else "  in no folder")
    if modes := launch.get("memoryModes"):
        lines.append(f"  memory: {', '.join(modes)}")
    for gain in launch.get("gains", []):
        who, what = ", ".join(gain["agents"]), ", ".join(gain["memoryModes"])
        lines.append(f"  memory with {who}: {what}")
    return lines


#: Entries of a list on one line of the terminal.
_ENTRIES_A_LINE = 8


def _listed(what: str, entries: list[str]) -> list[str]:
    rows = [entries[at : at + _ENTRIES_A_LINE] for at in range(0, len(entries), _ENTRIES_A_LINE)]
    return [f"{what if at == 0 else '  and'}: {', '.join(row)}" for at, row in enumerate(rows)]


_WINDOW_KINDS = {"overlay": "see-through", "panel": "above other windows", "background": "hidden"}


def _window(window: dict[str, Any]) -> str:
    kind = str(window.get("kind", ""))
    about = [
        _WINDOW_KINDS.get(kind, kind),
        *(["over every display"] if window.get("displays") == "all" else []),
        *(["opens by itself"] if window.get("openOnEnable") else []),
    ]
    return f"{window['id']} ({', '.join(about)})"


def _keys(shortcut: dict[str, Any]) -> str:
    own = shortcut.get("platformAccelerators") or {}
    elsewhere = [f"{keys} on {platform}" for platform, keys in sorted(own.items())]
    return f"{shortcut['id']}: " + " / ".join([str(shortcut["accelerator"]), *elsewhere])


_WORDS = {
    "storage": "Keep data of its own",
    "network": "Use the network",
    "cron": "Run on a schedule",
    "spawn": "Start sub-agents in the background",
    "jobs": "Run long jobs in the background",
    "proposeCrewmate": "Propose a new Bot to you",
    "agentTurns": "Run agent turns of its own",
    "chatSlots": "Open and run chats of its own",
    "hiddenSessions": "Keep its own chats out of the session list",
    "webhookSource": "Receive webhooks",
    "mcpInventory": "See the names of your MCP servers and tools",
    "sandboxedChildren": "Keep sandboxed programs of its own running",
}
