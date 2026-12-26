"""Per-channel notification settings.

User preferences for each notification channel: mute, priority override, and
the notification bridge's route. Stored in ``~/.kiro/crew/notification_settings.json`` as::

    {"channel_settings": {"system.heartbeat": {"muted": true},
                          "system.monitor": {},
                          "system.update": {},
                          "oncall-radar.ticket-update": {"priority": "critical"},
                          "system.approval": {"deliver_to": ["slack"],
                                              "deliver_min_priority": "critical"}}}

Every file this build writes contains a ``system.monitor`` and a ``system.update``
entry, possibly empty ones, each recording that its one-time seed from
``system.agent`` is done.
Empty entries stay out of :meth:`ChannelSettings.all_settings`.

Semantics (applied at the delivery sink, keeping the bus pure):

- **muted**: the note is still delivered to history (history is a cache and
  the user asked to silence, not to destroy) but is stamped ``silenced: true``
  and its priority forced to ``passive``, so every attention surface (badge
  count, sound, native banner, feed styling) skips it.
- **priority**: user override wins over the producer-requested priority and
  the channel default.
- **deliver_to** / **deliver_min_priority**: the channel's bridge route -- which
  chat transports receive its notes as an owner DM, and the lowest effective
  priority that routes. Absent means no bridging. Read by
  ``notifications.bridge.BridgeDispatcher``, never by :meth:`ChannelSettings.apply`,
  which shapes the note every sink sees.
- ``system.approval`` is protected: it cannot be muted and its priority
  cannot be lowered (approval still interrupts while heartbeat can be
  silenced everywhere). Protection is about attention, so a protected channel
  may be routed like any other.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.fields import _coerce_bool
from kiro_crew.config.loader import config_dir
from kiro_crew.notifications.bridge import BRIDGE_TRANSPORTS, DELIVER_MIN_PRIORITIES
from kiro_crew.notifications.bus import MONITOR_CHANNEL, PRIORITIES, UPDATE_CHANNEL
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

# Channels whose attention semantics the user may not weaken: approvals gate
# agent actions, so silencing them would stall work invisibly.
PROTECTED_CHANNELS = frozenset({"system.approval"})

_SETTINGS_FILENAME = "notification_settings.json"
# One-time seed: when a stored settings mapping has no key for one of these
# channels, its ``system.agent`` entry is copied to that channel in memory: each
# carries notices that would otherwise land on ``system.agent``. Every subsequent
# write retains a key for each, including an empty entry for an unmuted channel,
# so its presence records that that channel's seed is complete.
_SEED_SOURCE_CHANNEL = "system.agent"
_SEEDED_CHANNELS = (MONITOR_CHANNEL, UPDATE_CHANNEL)
_lock = threading.Lock()


def _priority_override(channel: str, entry: dict[str, Any]) -> str | None:
    """*entry*'s priority override for *channel* as delivery honours it, else ``None``.

    Protected channels keep their attention floor even for rows that never went
    through ``update`` (a hand-edited settings file): a non-critical override on
    ``system.approval`` is ignored.
    """
    override = entry.get("priority") if entry else None
    if override not in PRIORITIES or (channel in PROTECTED_CHANNELS and override != "critical"):
        return None
    return str(override)


def _settings_path():
    return config_dir() / _SETTINGS_FILENAME


class ChannelSettingsError(ValueError):
    """Invalid channel settings input (unknown priority, protected channel)."""


#: Longest channel name an import keeps, matching the settings endpoint's own bound.
_MAX_CHANNEL_LEN = 256

#: Most channels an import keeps. Channels are declared by the product (``system.*``
#: plus one per connector or crew surface), so a real file holds a few dozen entries;
#: 512 keeps every legitimate mapping with an order of magnitude to spare while
#: refusing a crafted archive the room to grow the parsed mapping without bound.
_MAX_IMPORT_CHANNELS = 512


def validate_deliver_to(value: Any) -> list[str]:
    """*value* as a stored ``deliver_to``: known transport ids, each once, in order.

    Raises :class:`ChannelSettingsError` for anything else.
    """
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        raise ChannelSettingsError("deliver_to must be a list of transport ids")
    unknown = [t for t in value if t not in BRIDGE_TRANSPORTS]
    if unknown:
        raise ChannelSettingsError(
            f"deliver_to names unknown transports {unknown!r}; known: {BRIDGE_TRANSPORTS}"
        )
    return list(dict.fromkeys(value))


def validate_deliver_min_priority(value: Any) -> str:
    """*value* as a stored ``deliver_min_priority``; raises when it is not one."""
    if value not in DELIVER_MIN_PRIORITIES:
        raise ChannelSettingsError(
            f"deliver_min_priority must be one of {DELIVER_MIN_PRIORITIES}, got {value!r}"
        )
    return str(value)


def _with_route(
    entry: dict[str, Any], deliver_to: list[str] | None, deliver_min_priority: str | None
) -> dict[str, Any]:
    """*entry* with a validated route change applied; raises on a floor with no route.

    An empty ``deliver_to`` clears the route, floor included, so an unrouted
    channel stores nothing about bridging.
    """
    if deliver_to is not None:
        if deliver_to:
            entry["deliver_to"] = deliver_to
        else:
            entry.pop("deliver_to", None)
            entry.pop("deliver_min_priority", None)
    if deliver_min_priority is not None:
        if not entry.get("deliver_to"):
            raise ChannelSettingsError("deliver_min_priority needs a non-empty deliver_to")
        entry["deliver_min_priority"] = deliver_min_priority
    return entry


def _read_stored_strict(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The stored mapping; ``{}`` only when the file is absent or holds none.

    Raises when the file exists but cannot be read or parsed, so a caller that
    already holds a good mapping can tell "read, and empty" from "not read".
    *path* defaults to the settings file; a worker thread is handed the path its
    caller resolved, since :func:`config_dir` can resolve per thread.
    """
    path = path or _settings_path()
    if not path.exists():
        return {}
    data = loads_user_json(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    raw = data.get("channel_settings", {})
    if not isinstance(raw, dict):
        return {}
    return {ch: _with_bool_mute(ch, entry) for ch, entry in raw.items() if isinstance(entry, dict)}


def _with_bool_mute(channel: str, entry: dict[str, Any]) -> dict[str, Any]:
    """*entry* with a hand-written non-boolean ``muted`` read as the boolean it means.

    The writers store only ``true`` (unmuted is the key's absence), but the file is
    user-editable, and ``"false"`` would otherwise read as muted. The value is read
    by the config's own hand-edit reader (:func:`_coerce_bool`), falling back to its
    truthiness. Nothing is refused: the value is read and a warning names it.
    """
    entry = dict(entry)
    value = entry.get("muted")
    if "muted" not in entry or isinstance(value, bool):
        return entry
    muted = _coerce_bool(value, bool(value))
    logger.warning(
        "Notification settings: %s has a non-boolean muted value %r; read as %s",
        channel,
        value,
        "muted" if muted else "unmuted",
    )
    if muted:
        entry["muted"] = True
    else:
        entry.pop("muted")
    return entry


#: Shortest gap between two re-reads of a file that could not be read at boot
#: (see ChannelSettings._current).
_RELOAD_INTERVAL_S = 1.0


def _read_stored() -> dict[str, dict[str, Any]] | None:
    """The stored mapping, or ``None`` when the file exists but is unusable."""
    path = _settings_path()
    try:
        return _read_stored_strict()
    except Exception:
        # Corrupt or held settings must not take down the gateway; the caller
        # falls back to defaults until the file reads (see ChannelSettings._current).
        logger.warning(
            "Failed to load %s; using defaults until it can be read", path, exc_info=True
        )
    return None


def _move_unreadable_aside() -> None:
    """Rename the settings file to ``<name>.corrupt-<UTC stamp>`` before a write.

    Called under :data:`_lock` when the file exists but cannot be read or parsed,
    so the write that follows never destroys the only copy of the user's mutes.
    The file is renamed, never rewritten, so the copy holds the exact bytes. A
    rename that fails raises ``OSError``, the same error a failed write raises,
    and nothing is written.
    """
    path = _settings_path()
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    suffix = 1
    while os.path.lexists(target):
        target = path.with_name(f"{path.name}.corrupt-{stamp}-{suffix}")
        suffix += 1
    try:
        os.rename(path, target)
    except FileNotFoundError:
        return  # Gone since the read: there is nothing left to keep.
    logger.warning(
        "%s could not be read; kept its contents at %s and wrote the new settings in its place",
        path,
        target.name,
    )


def _seeded(settings: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """*settings* with the one-time ``system.agent`` seed of each seeded channel applied.

    The seeded channels are ``system.monitor`` and ``system.update``. Each one
    with no key receives a copy of the stored ``system.agent`` entry; a stored
    key for one of them, including an empty entry, records that its seed is
    complete. The copy is made in memory on every load, so a boot never writes
    the file, and until an update persists the entry every load derives the
    same seed from the same file.
    """
    source = settings.get(_SEED_SOURCE_CHANNEL)
    if source is None:
        return settings
    missing = [channel for channel in _SEEDED_CHANNELS if channel not in settings]
    return {**settings, **{channel: dict(source) for channel in missing}}


def parse_imported_settings(text: str) -> tuple[dict[str, dict[str, Any]], int]:
    """Validate a ``notification_settings.json`` taken from an import archive.

    Returns ``(channel_settings, dropped)``. Raises :class:`ChannelSettingsError`
    when the document is not this file's shape at all -- not JSON, not an object,
    or a ``channel_settings`` that is not an object -- so the import reports it and
    installs nothing. Below that level a value the live writer would refuse is
    DROPPED and counted rather than failing the whole file: an unknown priority, a
    non-boolean ``muted``, a field this build does not know, an over-long channel
    name, a channel past :data:`_MAX_IMPORT_CHANNELS`, and anything that would mute
    ``system.approval`` or lower its priority. A ``deliver_to`` that is not a list of
    known transports, and a ``deliver_min_priority`` that is not a floor or has no
    route beside it, are dropped the same way. A channel whose every field was
    refused is dropped whole rather than kept as ``{}``: an empty row would still
    land on the install (replace writes it out, and a planted ``system.monitor`` or
    ``system.update`` key would mark that one-time seed complete). The archive is
    untrusted input, so it gets :meth:`ChannelSettings.update`'s rules, never a
    looser set.
    """
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ChannelSettingsError(f"not valid JSON ({exc})") from None
    if not isinstance(doc, dict):
        raise ChannelSettingsError("not a JSON object")
    raw = doc.get("channel_settings", {})
    if not isinstance(raw, dict):
        raise ChannelSettingsError("'channel_settings' is not an object")
    kept: dict[str, dict[str, Any]] = {}
    dropped = 0
    for channel, entry in raw.items():
        if not isinstance(entry, dict) or not channel or len(channel) > _MAX_CHANNEL_LEN:
            dropped += 1
            continue
        if len(kept) >= _MAX_IMPORT_CHANNELS:
            # Refused BEFORE any field is retained, so a channel past the cap
            # gets no row anywhere; the overflow is counted with the other drops.
            dropped += 1
            continue
        clean: dict[str, Any] = {}
        refused = 0
        for field, value in entry.items():
            if field == "muted" and value is True and channel not in PROTECTED_CHANNELS:
                clean["muted"] = True
            elif field == "muted" and value is False:
                pass  # unmuted is the absence of the key, as update() stores it
            elif (
                field == "priority"
                and value in PRIORITIES
                and (channel not in PROTECTED_CHANNELS or value == "critical")
            ):
                clean["priority"] = value
            elif field == "deliver_to":
                try:
                    route = validate_deliver_to(value)
                except ChannelSettingsError:
                    refused += 1
                    continue
                if route:
                    clean["deliver_to"] = route
            elif field == "deliver_min_priority":
                if value in DELIVER_MIN_PRIORITIES:
                    clean["deliver_min_priority"] = value
                else:
                    refused += 1
            else:
                refused += 1
        if "deliver_min_priority" in clean and "deliver_to" not in clean:
            # A floor with no route beside it is refused, as update() refuses it.
            del clean["deliver_min_priority"]
            refused += 1
        dropped += refused
        if refused and not clean:
            # Every field was refused: keep no row at all (see the docstring). An
            # entry that is legitimately empty ({} or only muted:false) still
            # rides.
            continue
        kept[channel] = clean
    return _seeded(kept), dropped


class ChannelSettings:
    """Load/store/apply per-channel user settings.

    In-memory dict guarded by a lock; writes are atomic-rename. Owned by
    ``DashboardState`` (one instance per gateway) like the bus and the rate
    limiter.
    """

    def __init__(self) -> None:
        self._settings: dict[str, dict[str, Any]] = {}
        # Whether memory matches the file. False after a boot read that failed,
        # so update() reads the file again (and keeps it aside if it still
        # cannot) before its first write, instead of writing defaults over it,
        # and get() / all_settings() have it read again on a worker thread
        # (see _current), so the stored mutes apply once the file can be read.
        self._loaded = False
        self._next_reload = 0.0
        # Held while a re-read thread is in flight, so at most one runs.
        self._reload_guard = threading.Lock()
        self._reload_thread: threading.Thread | None = None
        self._load()

    def _load(self) -> None:
        """Bind memory to the file, or to defaults when it cannot be read."""
        stored = _read_stored()
        self._loaded = stored is not None
        self._settings = _seeded(stored or {})

    def _rebase_before_write(self) -> None:
        """Make memory match the file before the first write after a failed load.

        Called under :data:`_lock`. A read that succeeds now (the holder let go)
        rebases memory on the file. One that still fails moves the file aside
        (:func:`_move_unreadable_aside`), so the write keeps working and the
        stored mutes survive in the ``.corrupt-`` copy.
        """
        if self._loaded:
            return
        try:
            self._settings = _seeded(_read_stored_strict())
        except Exception:
            _move_unreadable_aside()
        self._loaded = True

    @contextmanager
    def replacing_file(self, installed: dict[str, dict[str, Any]] | None = None) -> Iterator[None]:
        """Hold the writer lock while something other than :meth:`update` swaps the file.

        The settings import's replace mode swaps ``notification_settings.json``
        under a running gateway. Without the lock, an :meth:`update` landing during
        the swap writes its PRE-import mapping over the restored file; without the
        re-read, the in-memory copy keeps applying the old mutes and the next
        :meth:`update` writes them back. Both happen inside one lock hold, so no
        writer runs between the swap and the re-read. The new mapping is built first
        and bound in one step, so a lock-free reader never sees an empty interim.

        *installed* is the validated mapping the swap writes. When the swap
        succeeds, memory takes THAT mapping instead of re-reading the file: a
        transient read error would turn the re-read into an empty mapping, and the
        next :meth:`update` would write it over the restored mutes. When the swap
        raised, the file is re-read, because whatever it holds then (the restored
        one, or the rolled-back one) is what memory must match.
        """
        with _lock:
            try:
                yield
            except BaseException:
                # A refused or failed swap: match whatever the file holds now. If it
                # cannot be read, keep the mapping already in memory -- falling back
                # to {} here would drop every mute, and the next update() would write
                # that loss to disk.
                try:
                    self._settings = _seeded(_read_stored_strict())
                    self._loaded = True
                except Exception:
                    logger.warning(
                        "Failed to re-read %s after a failed settings swap; "
                        "keeping the settings already loaded",
                        _settings_path(),
                        exc_info=True,
                    )
                raise
            if installed is None:
                self._load()
            else:
                self._settings = _seeded({ch: dict(entry) for ch, entry in installed.items()})
                self._loaded = True

    @staticmethod
    def _payload(channel_settings: dict[str, dict[str, Any]]) -> str:
        return json.dumps({"channel_settings": channel_settings}, indent=2)

    def all_settings(self) -> dict[str, dict[str, Any]]:
        """Snapshot of every channel's non-empty stored settings.

        Lock-free: ``update()`` rebinds ``self._settings`` to a fresh dict
        (never mutates in place), so readers see either the old or the new
        complete mapping. Loop-side callers (``apply()`` on every delivery)
        therefore never block on a worker-thread writer holding the lock
        across the file write.
        """
        settings = self._current()
        return {ch: dict(entry) for ch, entry in settings.items() if entry}

    def get(self, channel: str) -> dict[str, Any]:
        """One channel's stored settings (lock-free; see all_settings)."""
        return dict(self._current().get(channel, {}))

    def _current(self) -> dict[str, dict[str, Any]]:
        """The mapping readers use; starts a re-read of a file the boot read could not.

        Without the re-read, a file held open at boot (on Windows, a sync client, a
        virus scanner or a backup tool opened without read sharing)
        leaves every stored mute off until the next :meth:`update`. Readers run on
        the gateway's event loop, so they only ever return memory: the file is read
        on a worker thread, at most one at a time and at most once per
        :data:`_RELOAD_INTERVAL_S`, and the mapping it reads applies from the next
        read on.
        """
        if not self._loaded and time.monotonic() >= self._next_reload:
            if self._reload_guard.acquire(blocking=False):
                self._next_reload = time.monotonic() + _RELOAD_INTERVAL_S
                self._reload_thread = threading.Thread(
                    target=self._reload_quietly,
                    args=(_settings_path(),),
                    name="notification-settings-reload",
                    daemon=True,
                )
                self._reload_thread.start()
        return self._settings

    def _reload_quietly(self, path: Path) -> None:
        """Bind memory to *path* if it reads now; keep the current mapping if not.

        Runs on the re-read thread, under :data:`_lock`, so it never binds a
        mapping older than one :meth:`update` just committed.
        """
        try:
            with _lock:
                if self._loaded:
                    return
                try:
                    stored = _read_stored_strict(path)
                except Exception:
                    return  # The boot read already logged why; this retries silently.
                self._settings = _seeded(stored)
                self._loaded = True
            logger.info("Loaded %s after it could not be read at boot", path)
        finally:
            self._reload_guard.release()

    def update(
        self,
        channel: str,
        *,
        muted: bool | None = None,
        priority: str | None = None,
        clear_priority: bool = False,
        deliver_to: list[str] | None = None,
        deliver_min_priority: str | None = None,
    ) -> dict[str, Any]:
        """Update one channel's settings and persist. Returns the new entry.

        ``deliver_to`` replaces the route (``[]`` clears it, floor included);
        ``deliver_min_priority`` sets the floor of a route that exists after this
        update. ``None`` leaves either as it is.

        Raises :class:`ChannelSettingsError` for an unknown priority value, an
        attempt to mute / lower a protected channel, an unknown transport or
        floor, or a floor with no route.
        """
        if deliver_to is not None:
            deliver_to = validate_deliver_to(deliver_to)
        if deliver_min_priority is not None:
            deliver_min_priority = validate_deliver_min_priority(deliver_min_priority)
        if priority is not None and priority not in PRIORITIES:
            raise ChannelSettingsError(f"priority must be one of {PRIORITIES}, got {priority!r}")
        if channel in PROTECTED_CHANNELS:
            if muted:
                raise ChannelSettingsError(f"{channel} cannot be muted")
            if priority is not None and priority != "critical":
                raise ChannelSettingsError(f"{channel} priority cannot be lowered")
        # _lock serializes WRITERS only (read-modify-write below); readers
        # are lock-free because this method rebinds self._settings wholesale.
        with _lock:
            self._rebase_before_write()
            entry = dict(self._settings.get(channel, {}))
            if muted is not None:
                if muted:
                    entry["muted"] = True
                else:
                    entry.pop("muted", None)
            if clear_priority:
                entry.pop("priority", None)
            elif priority is not None:
                entry["priority"] = priority
            entry = _with_route(entry, deliver_to, deliver_min_priority)
            # Persist the candidate FIRST, commit memory only on success:
            # otherwise a full/read-only filesystem would leave the rejected
            # setting active in memory (until restart) while disk kept the
            # old value -- runtime disagreeing with both the HTTP response
            # and persisted configuration.
            candidate = dict(self._settings)
            if entry:
                candidate[channel] = entry
            else:
                candidate.pop(channel, None)
            # Every write keeps a key for each seeded channel ({} when unset) as
            # the record that its seed ran; see _seeded.
            for seeded in _SEEDED_CHANNELS:
                candidate.setdefault(seeded, {})
            payload = self._payload(candidate)
            atomic_write(_settings_path(), payload)
            self._settings = candidate
            return dict(entry)

    def install_imported(self, incoming: dict[str, dict[str, Any]]) -> bool:
        """Install an archive's settings, only where this install has no settings file.

        *incoming* must come from :func:`parse_imported_settings`, which has
        already applied the same field and protected-channel rules
        :meth:`update` enforces. The dashboard Merge's path in, so it follows
        that merge's never-overwrite contract: an install that already keeps a
        ``notification_settings.json`` keeps it whole. Decided under the same
        lock :meth:`update` writes under, so an update that creates the file
        first wins; persisted before memory is committed, exactly as
        :meth:`update` does. Returns whether the file was written.
        """
        with _lock:
            path = _settings_path()
            if os.path.lexists(path):
                return False
            candidate = {channel: dict(entry) for channel, entry in incoming.items()}
            # Every write keeps a key for each seeded channel ({} when unset), as
            # update() does: the record that its seed ran (see _seeded).
            for seeded in _SEEDED_CHANNELS:
                candidate.setdefault(seeded, {})
            atomic_write(path, self._payload(candidate))
            self._settings = candidate
            self._loaded = True
            return True

    def priority_override(self, channel: Any) -> str | None:
        """The priority the person set for *channel* that :meth:`apply` honours, else ``None``."""
        if not isinstance(channel, str) or not channel:
            return None
        return _priority_override(channel, self.get(channel))

    def apply(self, note: dict[str, Any]) -> dict[str, Any]:
        """Apply the note's channel settings in place and return it.

        Mute stamps ``silenced: true`` and forces priority ``passive`` (all
        attention surfaces key off these); a priority override replaces the
        effective priority. Notes without a channel pass through untouched.
        """
        channel = note.get("channel")
        if not channel:
            return note
        entry = self.get(channel)
        if not entry:
            return note
        override = _priority_override(channel, entry)
        if override is not None:
            note["priority"] = override
        if entry.get("muted") and channel not in PROTECTED_CHANNELS:
            note["silenced"] = True
            note["priority"] = "passive"
        return note
