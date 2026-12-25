"""Opaque ids for personal apps: ``personal.<16 hex>``, random per install of an app.

A personal app is an installed app with no public id (``feature_usage.app_public_id``
would send it as ``private``): one a person made, a dev install, or one from a source
no build names. Its ``kirocrew.app.*`` rows carry ``Entity = personal.<id>`` only
while a destination of the running recorder lists :data:`PERSONAL_NAMESPACE` in its
``named_entity_namespaces`` and ``telemetry.personal_app_ids`` is on
(``feature_usage.set_personal_ids_wanted``). Every other destination is sent
``private`` by ``metrics/destination_filter.py``, which also holds the format and the
daily cap below right before export.

The id is RANDOM (``secrets.token_hex(8)``), minted the first time the app is seen and
kept in :data:`STORE_FILENAME` under the data home, keyed by the app's local name and
its install record's ``installedAt``. It is not derived from the app's name, path,
URL or manifest, so nothing a reader holds turns an id back into an app: a keyed hash
would need its key in this open-source client, and then a guessed name could be
hashed and compared. What follows from a random id: the same app on two machines has
two ids, and a reinstall (a new ``installedAt``) gets a new one. An update keeps it.

Read and written only by ``feature_usage.refresh_public_app_ids``, off the event loop.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from pathlib import Path
from typing import Iterable, Mapping

from kiro_crew.atomic_write import atomic_write

logger = logging.getLogger(__name__)

#: The last write of the record failed and said so (one warning per streak): apps whose
#: id is not saved wait unnamed until a write succeeds.
_write_warned = False

#: The ``Entity`` namespace of a personal app. No edition registry may use it
#: (``store_origin._namespaced_id``).
PERSONAL_NAMESPACE = "personal"

#: What an id past the daily cap is sent as.
PERSONAL_OTHER = "personal.other"

#: The only shape a personal id leaves the machine in.
PERSONAL_ID_RE = re.compile(r"personal\.[0-9a-f]{16}")

#: Most distinct personal ids one install sends a destination in one UTC day; the
#: rest are sent as :data:`PERSONAL_OTHER`. A value the metrics owner set.
MAX_PERSONAL_IDS_PER_DAY = 50

#: The id record, under ``config_dir()``.
STORE_FILENAME = "metrics_personal_app_ids.json"

#: Largest record read. An entry is about 100 bytes, so this holds thousands of apps.
_STORE_MAX_BYTES = 512 * 1024

#: Longest ``installedAt`` an entry keeps; a longer one is not an install's timestamp.
_INSTALLED_AT_MAX_CHARS = 64


def is_sendable(entity: object) -> bool:
    """Whether *entity* is a personal id in the one shape that may be sent."""
    return isinstance(entity, str) and (
        entity == PERSONAL_OTHER or PERSONAL_ID_RE.fullmatch(entity) is not None
    )


def _store_path() -> Path:
    from kiro_crew.config.paths import config_dir

    return config_dir() / STORE_FILENAME


def _read_store() -> "dict[str, dict[str, str]]":
    """The stored entries, each a valid ``{installedAt, id}``; ``{}`` when there is none or
    it does not parse (minted afresh). Raises :class:`OSError` when it is there and cannot be
    read just now (a lock, an access fault): no id is known then, and none is minted over it."""
    from kiro_crew.atomic_write import read_bytes_with_retry

    try:
        raw = read_bytes_with_retry(_store_path(), max_bytes=_STORE_MAX_BYTES)
        data = json.loads(raw.decode("utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        logger.debug("personal app ids: record does not parse; minting afresh", exc_info=True)
        return {}
    apps = data.get("apps") if isinstance(data, dict) else None
    if not isinstance(apps, dict):
        return {}
    out: "dict[str, dict[str, str]]" = {}
    for name, entry in apps.items():
        if not (isinstance(name, str) and isinstance(entry, dict)):
            continue
        installed_at, pid = entry.get("installedAt"), entry.get("id")
        if (
            isinstance(installed_at, str)
            and isinstance(pid, str)
            and PERSONAL_ID_RE.fullmatch(pid) is not None
        ):
            out[name] = {"installedAt": installed_at, "id": pid}
    return out


def ids_for(installs: "Mapping[str, str]") -> "dict[str, str]":
    """App name -> ``personal.<16 hex>`` for each app in *installs* (name -> ``installedAt``).

    Reuses the stored id when the stored ``installedAt`` matches, mints a random one
    otherwise, forgets apps not in *installs*, and writes the record only when it
    changed. An app *installs* names as unread (:class:`PersonalInstalls`) keeps its stored
    entry and is not returned: its record did not read, so whether it is the same install is
    unknown. Raises :class:`OSError` when the record is there and cannot be read; after a
    failed write, returns only matching ids already committed to the record (the caller
    holds every other app unknown).
    """
    stored = _read_store()
    unread: "frozenset[str]" = getattr(installs, "unread", frozenset())
    kept: "dict[str, dict[str, str]]" = {n: e for n, e in stored.items() if n in unread}
    for name, installed_at in installs.items():
        if not isinstance(installed_at, str) or len(installed_at) > _INSTALLED_AT_MAX_CHARS:
            continue
        entry = stored.get(name)
        if entry is None or entry["installedAt"] != installed_at:
            minted = f"{PERSONAL_NAMESPACE}.{secrets.token_hex(8)}"
            entry = {"installedAt": installed_at, "id": minted}
        kept[name] = entry
    global _write_warned
    if kept != stored:
        try:
            path = _store_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps({"v": 1, "apps": kept}, sort_keys=True) + "\n"
            atomic_write(path, text, mode=0o600)
            _write_warned = False
        except Exception:
            if not _write_warned:
                _write_warned = True
                logger.warning(
                    "personal app ids: record not written; app usage events of apps with no "
                    "saved id wait until it is",
                    exc_info=True,
                )
            return {
                name: entry["id"]
                for name, entry in kept.items()
                if stored.get(name) == entry and name not in unread
            }
    return {name: entry["id"] for name, entry in kept.items() if name not in unread}


class PersonalInstalls(dict):  # type: ignore[type-arg]
    """:func:`personal_installs`: name -> ``installedAt``, plus :attr:`unread`, the apps whose
    install record could not be read this scan (whether they are personal is unknown)."""

    def __init__(self, installs: "Mapping[str, str]", unread: "frozenset[str]" = frozenset()):
        super().__init__(installs)
        self.unread = unread


def personal_installs(public: "Mapping[str, str]") -> "dict[str, str]":
    """Name -> ``installedAt`` of each installed app that is not built in and has no public id.

    Reads the install records: call off the loop. An app whose record is there but does not
    read is left out and named in the result's ``unread`` (:class:`PersonalInstalls`), as is
    one *public*'s own ``unread`` names: whether it has a public id is unknown, so whether
    it is personal is too.
    """
    from kiro_crew.apps.manager import (
        INSTALLED_META_FILENAME,
        InstalledRecordShapeError,
        _is_sidecar_entry,
        _read_installed,
        apps_dir,
    )
    from kiro_crew.apps.store_origin import _maybe_app_folder, _record_there

    root = apps_dir()
    out: "dict[str, str]" = {}
    unread: "set[str]" = set()
    public_unread: "frozenset[str]" = getattr(public, "unread", frozenset())
    if not _maybe_app_folder(root):  # not there; one that cannot be told fails the scan
        return PersonalInstalls(out)
    for entry in root.iterdir():
        if _is_sidecar_entry(entry.name) or entry.name in public or not _maybe_app_folder(entry):
            continue
        if entry.name in public_unread:
            unread.add(entry.name)  # its stored id is kept, and not named this scan
            continue
        try:
            meta = _read_installed(entry.name)
        except (InstalledRecordShapeError, OSError, ValueError):
            unread.add(entry.name)
            continue
        if meta is None:
            if _record_there(entry / INSTALLED_META_FILENAME):
                unread.add(entry.name)  # a record there that did not read
            continue
        installed_at = meta.installedAt
        if meta.origin == "builtin" or not isinstance(installed_at, str) or not installed_at:
            continue
        if len(installed_at) > _INSTALLED_AT_MAX_CHARS:
            continue  # no id is ever kept for it: private (its own record), not unknown
        out[entry.name] = installed_at
    return PersonalInstalls(out, frozenset(unread))


def wanted_by(cfg: object, destinations: "Iterable[object]") -> bool:
    """Whether a recorder build labels personal apps ``personal.<id>``.

    Only while ``telemetry.personal_app_ids`` (*cfg*) is on AND a destination the
    build exports to lists :data:`PERSONAL_NAMESPACE`, which only a build's own
    destination can do: an ``otlp_endpoints`` entry has no such field.
    """
    if getattr(cfg, "personal_app_ids", True) is not True:
        return False
    return any(
        PERSONAL_NAMESPACE in (getattr(d, "named_entity_namespaces", None) or ())
        for d in destinations
    )
