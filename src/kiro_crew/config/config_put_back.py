"""Put a kept version of ``config.json`` back: the one write behind ``kirocrew config restore``
and the **Put back** button in Settings > Security.

It works on a full disk, over a file that cannot be read or does not parse, and over an
outside edit held for review. The version it replaces is kept first, so it can be undone.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from kiro_crew.config import config_history, config_history_writes, loosening_provenance
from kiro_crew.config.config_history import Copy
from kiro_crew.config.superseded_defaults import ack_explicit_write_tree
from kiro_crew.user_json import strict_json_equal


class SettingsMoved(Exception):
    """The settings in effect are not the version the owner was shown."""


@dataclass
class PutBack:
    #: The settings that were in effect, ``None`` when no readable file said them.
    replaced: dict | None = None
    #: Whether an outside edit was waiting for review, and what it said if it parsed.
    held: bool = False
    held_edit: dict | None = None
    #: The version was in effect already, so nothing was written.
    unchanged: bool = False
    #: The version in effect now: the writer can drop a key that *document* still had.
    now: str = ""


def put_back(copy: Copy, document: dict, *, over: str | None = None) -> PutBack:
    """Make *document*, the settings *copy* holds, the settings in effect.

    With *over*, only while :func:`shown` still says that: :class:`SettingsMoved` otherwise.
    Raises ``ConfigReadError``, ``ConfigWriteRefused`` or ``OSError``, with nothing changed.
    Blocks on the disk and the config lock.
    """
    from kiro_crew.config.loader import config_path, update_config_locked

    result = PutBack()

    def _mutate(current: dict) -> dict | None:
        if over is not None and shown(current) != over:
            raise SettingsMoved()
        result.replaced = saved(dict(current))
        on_disk = _on_disk()
        same = config_history.digest(current) == copy.digest
        if loosening_provenance.leaf_pending(loosening_provenance.LEAF_CONFIG):
            result.held, result.held_edit = config_path().exists(), on_disk
        elif same and on_disk is not None:
            result.unchanged = True
            return None
        # The owner chose these values, as an edit does, so a retired default among them stays.
        ack_changed_values("", {**current, "meta": None}, {**document, "meta": None})
        return dict(document)

    with config_history_writes.replacing_config():
        # The copy keeps its own ``meta``: the stamp says which release wrote it, and
        # the upgrades an older copy still needs read it.
        written = update_config_locked(
            config_path(),
            mutate=_mutate,
            stamp_meta=False,
            on_corrupt="reset",
            resolving_pending=True,
            lock_held=True,
        )
    result.now = config_history.digest(written)
    return result


def shown(current: dict) -> str:
    """What the owner is shown as in effect: the version of *current*, and which outside edit
    waits for review, if one does: a restore sets it aside too."""
    return config_history.digest(current) + (f"+{_held_edit()}" if edit_waits() else "")


def edit_waits() -> bool:
    """Whether an outside edit waits for review. One that cannot be told waits."""
    try:
        return loosening_provenance.leaf_pending(loosening_provenance.LEAF_CONFIG)
    except OSError:
        return True


def _held_edit() -> str:
    """Which file it is, whatever it says."""
    from kiro_crew.config.loader import config_path

    try:
        content = loosening_provenance.read_regular_with_retry(config_path())
    except OSError:
        return "unreadable"
    return hashlib.sha256(content).hexdigest()[:12]


def in_effect() -> dict | None:
    """The settings in effect, ``None`` when there is no readable ``config.json``."""
    from kiro_crew.config.loader import ConfigReadError, config_path, read_config_for_update

    try:
        return saved(read_config_for_update(config_path()))
    except ConfigReadError:
        return None


def saved(current: dict) -> dict | None:
    """*current*, or ``None`` when no file says it: none and a broken one also read as ``{}``."""
    return current if current or config_history_writes.an_empty_version_exists() else None


def ack_changed_values(prefix: str, old: object, new: object) -> None:
    """Ack each value of *new* that differs from *old*, as ``config set`` acks what it writes.

    Values the edit left as they were are not acked: they are not a choice made now.
    """
    if isinstance(old, dict) and isinstance(new, dict):
        for child, child_value in new.items():
            key = f"{prefix}.{child}" if prefix else child
            if child in old:
                ack_changed_values(key, old[child], child_value)
            else:
                ack_explicit_write_tree(key, child_value)
    elif not strict_json_equal(old, new):
        ack_explicit_write_tree(prefix, new)


def _on_disk() -> dict | None:
    """The file itself as settings, ``None`` when it is missing or does not parse."""
    from kiro_crew.config.loader import config_path

    try:
        return config_history.parse(loosening_provenance.read_regular_with_retry(config_path()))
    except OSError:
        return None
