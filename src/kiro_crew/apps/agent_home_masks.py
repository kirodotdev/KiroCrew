"""``agentHomeMasks`` in ``app.json``: home paths hidden from the app's own agents.

An app whose agents must not reach the person's sign-ins names them::

    "agentHomeMasks": {
        "hide": [".config/glab-cli", ".netrc", ".git-credentials"]
    }

``hide`` lists ``$HOME``-relative paths, folders or files.

``agentWritableDirs`` (opt-in, a list of ``$HOME``-relative folders) makes the home
folder, ``/tmp`` and ``/var/tmp`` read-only for the app's agents except those folders,
the session's working folder and its scratch folder (``acp.launch_app_masks``).

The masks apply to every agent process started for a session bound to one of the app's
own agents (``agent_launch.bind_session_app_agent``), whatever ``agent.sandbox`` says:
the launch tail raises such a spawn to the ``standard`` tier when the gateway's is
``off`` (``acp.launch.resolve_app_home_masks``). A session that is not bound to an app's
agent is not touched. Masks only add: nothing here lifts a mask of any tier.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

MANIFEST_KEY = "agentHomeMasks"
#: Opt-in: the ``$HOME``-relative folders the app's agents may write; all else read-only.
WRITABLE_KEY = "agentWritableDirs"
MAX_ENTRIES = 32
_KEYS = frozenset({"hide"})
#: Hiding the data home or the agents folder would stop the agent itself from starting.
_RESERVED_TOPS = frozenset({".kiro", ".kirocrew"})


class HomeMasksUnreadable(RuntimeError):
    """A session is bound to an app whose manifest cannot be read, so its masks are unknown."""


@dataclass(frozen=True)
class HomeMasks:
    """One app's valid ``agentHomeMasks`` entries."""

    hide: tuple[str, ...] = ()
    #: ``agentWritableDirs``: ``None`` when the app did not opt in.
    writable: tuple[str, ...] | None = None

    def paths(self) -> tuple[str, ...]:
        """Every ``$HOME``-relative path to hide."""
        return self.hide

    def active(self) -> bool:
        """Whether the app asks anything of its agents' spawns."""
        return bool(self.paths()) or self.writable is not None


def _entry_error(entry: object, *, reserved: bool = True) -> str:
    if not isinstance(entry, str) or not entry or len(entry) > 255:
        return "must be a non-empty path of at most 255 characters"
    if entry.startswith("/") or "\\" in entry or ":" in entry or "\0" in entry:
        return "must be relative to the home folder"
    # The path drops an empty or '.' part, so an entry that holds one reads back changed.
    path = PurePosixPath(entry)
    if str(path) != entry or not path.parts or ".." in path.parts:
        return "must not hold an empty, '.' or '..' part"
    if reserved and path.parts[0] in _RESERVED_TOPS:
        return "must not be or sit beneath the Kiro data folders (.kiro, .kirocrew)"
    return ""


def writable_errors(value: object) -> list[str]:
    """Validation errors for a manifest's ``agentWritableDirs`` value (``None`` is fine).

    Entries are ``$HOME``-relative like ``hide``'s. One under the Kiro data folders is
    accepted here; the sandbox plan refuses any that would re-open a Kiro Crew seal.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        return [f"{WRITABLE_KEY} must be a list of paths"]
    if len(value) > MAX_ENTRIES:
        return [f"{WRITABLE_KEY} must list at most {MAX_ENTRIES} paths"]
    return [
        f"{WRITABLE_KEY}[{index}] {problem}"
        for index, entry in enumerate(value)
        if (problem := _entry_error(entry, reserved=False))
    ]


def valid_writable(value: object) -> list[str] | None:
    """The valid ``agentWritableDirs`` entries, or ``None`` when the key is off or malformed."""
    if not isinstance(value, list) or len(value) > MAX_ENTRIES:
        return None
    return [entry for entry in value if not _entry_error(entry, reserved=False)]


def declaration_errors(value: object) -> list[str]:
    """Validation errors for a manifest's ``agentHomeMasks`` value (``None`` is fine)."""
    if value is None:
        return []
    if not isinstance(value, dict):
        return [f"{MANIFEST_KEY} must be an object"]
    errors = [f"{MANIFEST_KEY} has an unknown key: {key}" for key in sorted(set(value) - _KEYS)]
    hide = value.get("hide", [])
    if not isinstance(hide, list):
        errors.append(f"{MANIFEST_KEY}.hide must be a list of paths")
    elif len(hide) > MAX_ENTRIES:
        errors.append(f"{MANIFEST_KEY}.hide must list at most {MAX_ENTRIES} paths")
    else:
        for index, entry in enumerate(hide):
            problem = _entry_error(entry)
            if problem:
                errors.append(f"{MANIFEST_KEY}.hide[{index}] {problem}")
    return errors


def valid_declaration(value: object) -> dict[str, Any]:
    """The valid part of *value*, as the manifest keeps it (``{}`` for none)."""
    if not isinstance(value, dict):
        return {}
    kept: dict[str, Any] = {}
    hide = value.get("hide")
    if isinstance(hide, list) and len(hide) <= MAX_ENTRIES:
        kept["hide"] = [entry for entry in hide if not _entry_error(entry)]
    return kept


def parse(value: object) -> HomeMasks:
    """*value*'s valid entries as :class:`HomeMasks`."""
    kept = valid_declaration(value)
    return HomeMasks(tuple(dict.fromkeys(kept.get("hide", ()))))


def _registration_manifest(app_name: str) -> Any:
    """The manifest *app_name*'s agents were registered from, or ``None`` when unreadable."""
    from kiro_crew.apps.bridges import _registration_source

    return _registration_source(app_name)[0]


def declared_for_session(session_key: str) -> HomeMasks | None:
    """The masks of the app whose own agent *session_key* runs, or ``None`` when unbound.

    Read from the manifest the app's agents were registered from. Raises
    :class:`HomeMasksUnreadable` when the session is bound and that manifest cannot be
    read: its masks are unknown, so the caller refuses the spawn. Blocking file I/O.
    """
    from kiro_crew.apps.agent_launch import bound_app

    app = bound_app(session_key)
    if not app:
        return None
    manifest = _registration_manifest(app)
    if manifest is None:
        raise HomeMasksUnreadable(app)
    masks = parse(getattr(manifest, "agentHomeMasks", None))
    writable = valid_writable(getattr(manifest, "agentWritableDirs", None))
    if writable is None:
        return masks
    return HomeMasks(masks.hide, tuple(dict.fromkeys(writable)))


def session_declares_masks(session_key: str) -> bool:
    """Whether *session_key* runs an app's own agent whose app hides home paths from it.

    Such a session needs a process of its own: a pooled or shared one was started
    without its masks. A manifest that cannot be read answers True, so the spawn's own
    resolution refuses it. Blocking file I/O for a bound session only.
    """
    try:
        declared = declared_for_session(session_key)
    except HomeMasksUnreadable:
        return True
    return declared is not None and declared.active()
