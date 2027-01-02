"""What a ``theme.install`` change card may preview, and who proposed it.

``preview_theme_install`` reads one pinned ``theme.json`` for the card through
``_read_theme_card_manifest``, asking the proposer's ``filesystem.read``
(``theme_card_read_allowed``). ``theme_card_proposer`` reads the proposing
session and agents back from a stored card, and ``_card_press_record`` finds the
card behind an admitted press of ``POST /api/themes/install``. The press itself
runs :func:`~kiro_crew.dashboard.handlers.themes_install._do_install` with the
preview as ``expect``.

Served through :mod:`kiro_crew.dashboard.handlers.themes`, which callers and
tests import and patch; this module never imports it.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.handlers.themes_install import (
    _continues_legacy_pack,
    _installed_theme_revision,
    _path_is_at_or_under,
    _resolve_local_source,
)
from kiro_crew.dashboard.theme_validate import (
    _OFFICIAL_THEME_SLUGS,
    _THEME_DEFAULT_EMOJI,
    _THEME_EMOJI_MAX_LEN,
    _THEME_FILE_CAPS,
    _THEME_FORMAT_VERSION,
    _THEME_LEGACY_SLUG,
    _THEME_MANIFEST_NAME,
    _THEME_MAX_LEVEL,
    _THEME_NAME_MAX_LEN,
    _installed_theme_dir,
    _slugify_theme_name,
    _theme_identity_source,
    _themes_dir,
)
from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.user_json import loads_user_json

if TYPE_CHECKING:
    from aiohttp import web

#: A card preview's refusal when an editor theme (``themes/<slug>.json``) holds the slot.
_THEME_EDITOR_SLUG_TAKEN = "an editor theme already uses this pack's name"
_THEME_OFFICIAL_SLUG_TAKEN = "a theme that comes with Kiro Crew already uses this pack's name"


def _read_theme_card_manifest(
    source: Any, read_allowed: Callable[[str], bool]
) -> tuple[dict[str, Any] | None, str | None]:
    """Read the manifest facts a ``theme.install`` card may preview.

    This intentionally reads only ``theme.json`` through the existing pinned,
    no-link, size-capped chokepoint. Settings validates the complete pack at
    press time through ``_do_install``. *read_allowed* is the proposer's
    ``filesystem.read`` (:func:`theme_card_read_allowed`), asked of the resolved
    path before the open and of the opened file; a refusal reads as a bad manifest.
    """
    candidate = source if isinstance(source, dict) else {}
    if candidate.get("type") != "local":
        return None, "source.type must be 'local'"
    root, error = _resolve_local_source(candidate.get("path", ""))
    if error is not None or root is None:
        return None, error or "invalid source"
    # The press refuses a source that holds the themes directory (_do_install).
    if _path_is_at_or_under(_themes_dir(), root):
        return None, "source directory must not contain the themes directory"
    manifest_path = str(root / _THEME_MANIFEST_NAME)
    if not read_allowed(manifest_path):
        return None, "invalid theme manifest"
    # The no-link reader resolves the name before its open, so a manifest linked
    # to a file inside the pack would read here; the press's copy walk lstat()s
    # every entry and refuses it, so refuse it the same way before reading.
    try:
        if not stat.S_ISREG(os.lstat(manifest_path).st_mode):
            return None, "invalid theme manifest"
    except OSError:
        return None, "invalid theme manifest"
    try:
        raw = safe_read_file_bytes_nolink(
            manifest_path,
            within_root=str(root),
            max_bytes=_THEME_FILE_CAPS["manifest"],
            # The gate the Settings copy uses, so a stalled resolver refuses neither.
            canonical_gate=True,
            opened_path_allowed=read_allowed,
        )
    except (FileTooLargeError, OSError, ValueError):
        return None, "invalid theme manifest"
    if raw is None:
        return None, "invalid theme manifest"
    try:
        manifest = loads_user_json(raw.decode("utf-8"))
    except (RecursionError, UnicodeDecodeError, ValueError):
        return None, "invalid theme manifest"
    if not isinstance(manifest, dict):
        return None, "invalid theme manifest"

    fmt = manifest.get("formatVersion")
    if not isinstance(fmt, int) or isinstance(fmt, bool) or not (1 <= fmt <= _THEME_FORMAT_VERSION):
        return None, "invalid theme manifest"
    level = manifest.get("level", 0)
    if (
        not isinstance(level, int)
        or isinstance(level, bool)
        or not (0 <= level <= _THEME_MAX_LEVEL)
    ):
        return None, "invalid theme manifest"
    name = manifest.get("name", "")
    if not isinstance(name, str) or not name.strip():
        return None, "invalid theme manifest"
    emoji = manifest.get("emoji", _THEME_DEFAULT_EMOJI)
    if not isinstance(emoji, str):
        return None, "invalid theme manifest"
    try:
        # The card stores both as UTF-8; JSON accepts an escaped lone surrogate
        # that cannot be encoded, so refuse it here rather than at the store.
        name.encode("utf-8")
        emoji.encode("utf-8")
    except UnicodeEncodeError:
        return None, "invalid theme manifest"

    identity = _theme_identity_source(manifest)
    slug = _slugify_theme_name(identity)
    # The same destination rule the install applies, so the card names the slot
    # the press will write and labels install vs update from that slot. The rule
    # compares the installed legacy pack's manifest: the proposer's read check is
    # asked of it too, and a refusal refuses the preview instead of reading as
    # "a different pack" (which would say whether the two match).
    refused: list[str] = []

    def legacy_read_allowed(path: str) -> bool:
        if read_allowed(path):
            return True
        refused.append(path)
        return False

    continues = _continues_legacy_pack(slug, identity, root, legacy_read_allowed)
    if refused:
        return None, "invalid theme manifest"
    destination = _THEME_LEGACY_SLUG if continues else slug
    # The press refuses a source at or under the slot it would replace.
    if _path_is_at_or_under(root, _installed_theme_dir(destination)):
        return None, "source directory is inside the install destination"
    if (_themes_dir() / f"{destination}.json").exists():
        # The press refuses this slot under its lock, so a card for it could never apply.
        return None, _THEME_EDITOR_SLUG_TAKEN
    if destination in _OFFICIAL_THEME_SLUGS:
        # A pack here would replace a theme that ships with Kiro Crew, which this
        # card does not offer. shortcut: Settings still can; label it there if asked.
        return None, _THEME_OFFICIAL_SLUG_TAKEN
    try:
        installed = _installed_theme_revision(destination)
    except OSError:
        return None, "invalid theme manifest"
    return (
        {
            "name": name.strip()[:_THEME_NAME_MAX_LEN] or "pack",
            "slug": slug,
            "destination_slug": destination,
            "emoji": emoji.strip()[:_THEME_EMOJI_MAX_LEN] or _THEME_DEFAULT_EMOJI,
            "level": level,
            # Preview reads the manifest only. Settings checks both palettes at
            # press time, so the card says that instead of claiming a count.
            "variables": {"dark": None, "light": None},
            "action": "update" if installed is not None else "install",
            # Which install the card was shown, checked again under the slot's lock.
            "installed": installed,
        },
        None,
    )


def preview_theme_install(source: Any, read_allowed: Callable[[str], bool]) -> dict[str, Any]:
    """Return manifest-only facts for a local ``theme.install`` proposal."""
    context, error = _read_theme_card_manifest(source, read_allowed)
    return context if context is not None else {"error": error or "invalid theme"}


def theme_card_read_allowed(
    session_key: str, agents: tuple[str, ...] = ()
) -> Callable[[str], bool]:
    """Whether a theme card's proposer may read a path, asked the way admission asks.

    The session's ``filesystem.read`` first, then each of *agents* a ``task``
    profile names, under that profile: it can refuse, never permit. Each answer
    is audited as the card preview. Fail-closed.
    """
    from kiro_crew.dashboard.handlers.governance_reads import read_permitted
    from kiro_crew.platform.governance_profiles import resolve_task_bound_profile

    def allowed(path: str) -> bool:
        if not read_permitted(session_key, "", "", path, audit_tool="theme_install_preview"):
            return False
        try:
            bound = [agent for agent in agents if resolve_task_bound_profile(agent) is not None]
        except Exception:  # noqa: BLE001 - unevaluable denies
            return False
        return all(
            read_permitted(session_key, agent, "", path, audit_tool="theme_install_preview")
            for agent in bound
        )

    return allowed


def theme_card_proposer(record: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    """A theme card's proposing session and agents, ``("", ())`` when it records neither.

    The preview stores the agents it asked as ``context["proposer_agents"]``. A card
    without that record (an earlier build's) has no known proposer, so it is refused.
    """
    context = record.get("context")
    agents = context.get("proposer_agents") if isinstance(context, dict) else None
    key = record.get("session_key")
    if not (isinstance(key, str) and key and isinstance(agents, list)):
        return "", ()
    if not all(isinstance(agent, str) and agent for agent in agents):
        return "", ()
    return key, tuple(agents)


def _card_press_record(request: web.Request) -> dict[str, Any] | None:
    """The stored card of an admitted theme-card press, ``{}`` if unreadable, else ``None``."""
    from kiro_crew.dashboard.handlers.change_cards import (
        HEADER_CARD_ID,
        CardError,
        card_store_for,
        is_admitted_card_step,
    )

    if not is_admitted_card_step(request):
        return None
    try:
        return card_store_for(request.app["state"]).get(request.headers.get(HEADER_CARD_ID))
    except CardError:
        return {}
