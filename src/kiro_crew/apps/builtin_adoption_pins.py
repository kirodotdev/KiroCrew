"""The wheel-pinned table of former built-in apps that move to their own repository.

``adoption-pins.json`` ships beside this module and is immutable once installed:
it is the integrity anchor for adoption (``commit``, ``archiveSha256`` and
``treeSha256``). Core names no app here: each row is data, written from the output
of ``scripts/adoption_pin.py compute``, and the row of an app whose wheel copy a
release deletes also carries what ``adoption_pin.py freeze`` printed from that copy
(:data:`DELETED_COPY_KEY`). Every validation failure fails toward "no adoption",
which is the behaviour a host without this table already has.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § Former built-in
adoption.
"""

from __future__ import annotations

import copy
import functools
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The data file. Tests repoint this seam and call ``load_adoption_pins.cache_clear()``.
_PINS_PATH = Path(__file__).resolve().parent / "adoption-pins.json"

#: Harness-only: a test-owned pin table read INSTEAD of the shipped one. The
#: integration and E2E harnesses set it to an empty table, so a harness boot
#: fetches nothing, and a test that drives adoption writes a fixture pin there.
#: Setting it needs the same control of the gateway's environment as
#: ``PYTHONPATH``; every digest check still runs against the table's own values.
HARNESS_PINS_ENV = "KIROCREW_HARNESS_ADOPTION_PINS"

SCHEMA_VERSION = 1

#: A bound on a listing mistake, not on an attacker: the file ships in the wheel.
MAX_PINS = 64

_ROW_KEYS = frozenset(
    {
        "name",
        "repository",
        "commit",
        "version",
        "treeSha256",
        "archiveSha256",
        "minAppSdkLevel",
        "legacyNav",
    }
)
_NAV_KEYS = frozenset({"route", "icon"})
#: The one optional key of a shipped row: what the app's deleted wheel copy gave E9 and
#: the limits only a wheel copy supplies, which a row carries once that copy is gone
#: (``builtin_adoption_baseline``).
DELETED_COPY_KEY = "deletedCopy"
_DELETED_COPY_KEYS = frozenset({"permissions", "grants"})
#: The optional key of a :data:`DELETED_COPY_KEY` object that carries the copy's own
#: ``host_grants`` data (app-kit-platform.md § 33 row 6): its ``HOST_GRANTS`` mapping,
#: the fields it set and no others, which ``builtin_host_grants`` reads once the copy is
#: gone. Held to that module's own row rules for the row's name
#: (``builtin_host_grants.frozen_host_grants_error``); any other value drops the row.
HOST_GRANTS_KEY = "hostGrants"
#: The optional keys of a :data:`DELETED_COPY_KEY` object, each the input of a limit only
#: a wheel copy supplies (app-kit-platform.md § 33 rows 1-4, 6 and 9), present only when
#: the copy declared one. Each is the copy's manifest key, but for ``agentNames`` (the
#: names its ``agents`` files declare) and :data:`HOST_GRANTS_KEY`.
DELETED_COPY_LIMIT_KEYS = frozenset(
    {
        "mcpServers",
        "agentNames",
        "agentTools",
        "credentialMasks",
        "agentReadOnlyDirs",
        HOST_GRANTS_KEY,
    }
)
#: The keys of :data:`DELETED_COPY_LIMIT_KEYS` whose value is an object, not a list.
_OBJECT_LIMIT_KEYS = frozenset({"mcpServers", "agentTools", HOST_GRANTS_KEY})
#: The optional key of a :data:`DELETED_COPY_KEY` object that is no limit: how the copy's
#: ``agent_placeholders`` module spelled each name it added in host placeholders alone, so
#: a tree adopted at a pin whose agents still name them keeps registering once the module
#: is gone (``builtin_adoption_baseline.no_copy_placeholder_values``).
PLACEHOLDER_SPELLINGS_KEY = "placeholderSpellings"
#: The optional key of a :data:`DELETED_COPY_KEY` object that carries the one built-in
#: seam a row can stand for (app-kit-platform.md § 33 row 5): the worker slot mode the
#: copy's ``seams`` module registered, always ``[<the row's name>]``, so a host whose page
#: creates its worker slots under that mode keeps creating them once the module is gone
#: (``seams._register_frozen_worker_slot_modes``).
WORKER_SLOT_MODES_KEY = "workerSlotModes"
#: The optional key of a shipped row that is no limit either: the slot-key prefixes the
#: built-in's worker slots were opened under before ``ctx.chat_slots`` existed (each
#: ``<word>-``, never the app's own ``<name>-``), so the app's ``ctx.chat_slots`` keeps
#: reaching the slots it already holds under them (app-kit-platform.md § 41, "Legacy
#: keys"). Ownership is still the slot's ``_app``: a prefix only lets the key be spelled.
LEGACY_SLOT_KEY_PREFIXES_KEY = "legacySlotKeyPrefixes"
_LEGACY_SLOT_KEY_PREFIX_RE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*-")
_LEGACY_SLOT_KEY_PREFIX_MAX = 32
_LEGACY_SLOT_KEY_PREFIXES_MAX = 4
#: The optional key of a shipped row that is no limit either: the core-declared crew
#: log entry types the built-in's own ledger writer appended to its worker slots' logs
#: before ``ctx.chat_slots`` existed (each ``<domain>/<action>``, never an ``app:`` guest
#: type), so the app's ``read_log(..., legacy=True)`` keeps reading the record it already
#: holds under them (app-kit-platform.md § 41, "Crew log"). It reads only: nothing can be
#: appended under such a type through the seam.
LEGACY_LOG_ENTRY_TYPES_KEY = "legacyLogEntryTypes"
_LEGACY_LOG_ENTRY_TYPE_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}/[a-z][a-z0-9_-]{0,63}")
_LEGACY_LOG_ENTRY_TYPES_MAX = 4
#: The optional keys of a shipped row that carry no limit and are written by hand.
_LEGACY_ROW_KEYS = frozenset({LEGACY_SLOT_KEY_PREFIXES_KEY, LEGACY_LOG_ENTRY_TYPES_KEY})
#: The optional key of a shipped row that carries what the store's trust card shows for
#: the pinned commit: ``official_catalog.pin_disclosure`` of its ``app.json``, written by
#: ``adoption_pin.py compute`` and checked by ``verify``. A store row takes a newer pin
#: only from a row that has it, so the card lists what the install approves.
DISCLOSURE_KEY = "disclosure"
_DISCLOSURE_KEYS = frozenset({"permissions", "agentTools"})
#: An agent-template placeholder, as ``bridges_agents`` matches one.
PLACEHOLDER_RE = re.compile(r"\{[A-Z][A-Z0-9_]*\}")
#: ``agent_template_values.HOST_PLACEHOLDERS``, restated because this module loads while
#: ``security`` imports and that one needs the app manager; a test pins the two equal.
#: The two that name a directory may carry a relative path in a spelling; the other two
#: stand whole, and ``{PATH_SEP}`` only joins entries.
_HOST_DIR_PLACEHOLDERS = ("{APP_ROOT}", "{APP_DATA}")
_HOST_WHOLE_PLACEHOLDERS = ("{UV_BIN}", "{HOST_PATH}")
_HOST_PATH_SEP = "{PATH_SEP}"
HOST_PLACEHOLDER_NAMES = frozenset(
    {*_HOST_DIR_PLACEHOLDERS, *_HOST_WHOLE_PLACEHOLDERS, _HOST_PATH_SEP}
)
#: What joins the relative segments of a spelling, whatever the host's own separator:
#: ``builtin_adoption_baseline.render_spelling`` writes this host's in its place.
SPELLING_SEGMENT_SEP = "/"
_SPELLING_SEGMENT_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
#: The one extra key a harness table's row may carry: an absolute path to a
#: codeload-shaped archive of the pinned commit, read instead of the codeload GET
#: (and in place of the git fetch), still checked against ``archiveSha256``.
_HARNESS_ARCHIVE_KEY = "harnessArchive"

_REPOSITORY_RE = re.compile(r"https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
_ROUTE_RE = re.compile(r"/[a-z0-9]+(?:-[a-z0-9]+)*")
_ICON_RE = re.compile(r"[A-Z][A-Za-z0-9]{0,63}")


@dataclass(frozen=True)
class AdoptionPin:
    """One validated pin row."""

    name: str
    repository: str
    commit: str
    version: str
    tree_sha256: str
    archive_sha256: str
    min_app_sdk_level: int
    legacy_route: str
    legacy_icon: str
    #: Set only on a row of a :data:`HARNESS_PINS_ENV` table.
    harness_archive: str = ""
    #: The row's :data:`DELETED_COPY_KEY` object as canonical JSON text, so the cached
    #: pin stays immutable; ``""`` when the row has none.
    deleted_copy: str = ""
    #: The row's :data:`LEGACY_SLOT_KEY_PREFIXES_KEY`; ``()`` when the row has none.
    legacy_slot_key_prefixes: tuple[str, ...] = ()
    #: The row's :data:`LEGACY_LOG_ENTRY_TYPES_KEY`; ``()`` when the row has none.
    legacy_log_entry_types: tuple[str, ...] = ()
    #: The row's :data:`DISCLOSURE_KEY` object as canonical JSON text; ``""`` when the
    #: row has none (an app that discloses nothing has ``"{}"``).
    disclosure: str = ""

    @property
    def owner_repo(self) -> tuple[str, str]:
        """``(owner, repo)`` parsed from :attr:`repository` (validated at load)."""
        match = _REPOSITORY_RE.fullmatch(self.repository)
        if match is None:  # pragma: no cover - a loaded pin always matches
            raise ValueError("pin repository is not a validated GitHub URL")
        return match.group(1), match.group(2)

    @property
    def archive_url(self) -> str:
        """The codeload archive for :attr:`commit`. Derived, never authored."""
        owner, repo = self.owner_repo
        return f"https://codeload.github.com/{owner}/{repo}/tar.gz/{self.commit}"

    @property
    def archive_root(self) -> str:
        """The single top-level directory codeload puts every member under."""
        return f"{self.owner_repo[1]}-{self.commit}"


def _row_error(row: Any, *, harness: bool = False) -> str:
    """Why *row* is not a valid pin, or ``""``."""
    # The light module: the sandbox's mask reader loads this table while ``security``
    # imports (``credential_masks``' frozen leg), before ``apps.manifest`` can load.
    from kiro_crew.apps.manifest_names import app_name_error

    if not isinstance(row, dict):
        return "a row is not an object"
    keys = set(row)
    if harness and _HARNESS_ARCHIVE_KEY in keys:
        archive = row[_HARNESS_ARCHIVE_KEY]
        if not isinstance(archive, str) or not Path(archive).is_absolute():
            return f"{_HARNESS_ARCHIVE_KEY} is not an absolute path"
        keys.discard(_HARNESS_ARCHIVE_KEY)
    if DELETED_COPY_KEY in keys:
        error = deleted_copy_error(row[DELETED_COPY_KEY])
        if error:
            return error
        keys.discard(DELETED_COPY_KEY)
    if DISCLOSURE_KEY in keys:
        error = disclosure_error(row[DISCLOSURE_KEY])
        if error:
            return f"{DISCLOSURE_KEY}: {error}"
        keys.discard(DISCLOSURE_KEY)
    legacy_keys = keys & _LEGACY_ROW_KEYS
    keys -= legacy_keys
    if keys != _ROW_KEYS:
        return f"keys {sorted(keys ^ _ROW_KEYS)} are unknown or missing"
    name = row["name"]
    if not isinstance(name, str) or app_name_error(name) is not None:
        return "name is not an admissible app name"
    if LEGACY_SLOT_KEY_PREFIXES_KEY in legacy_keys:
        error = legacy_slot_key_prefixes_error(row[LEGACY_SLOT_KEY_PREFIXES_KEY], name)
        if error:
            return f"{LEGACY_SLOT_KEY_PREFIXES_KEY}: {error}"
    if LEGACY_LOG_ENTRY_TYPES_KEY in legacy_keys:
        error = legacy_log_entry_types_error(row[LEGACY_LOG_ENTRY_TYPES_KEY])
        if error:
            return f"{LEGACY_LOG_ENTRY_TYPES_KEY}: {error}"
    frozen = row.get(DELETED_COPY_KEY)
    if isinstance(frozen, dict) and WORKER_SLOT_MODES_KEY in frozen:
        error = worker_slot_modes_error(frozen[WORKER_SLOT_MODES_KEY], name)
        if error:
            return f"{DELETED_COPY_KEY}.{WORKER_SLOT_MODES_KEY}: {error}"
    if isinstance(frozen, dict) and HOST_GRANTS_KEY in frozen:
        # The light module, as ``manifest_names`` above: it imports nothing of the app
        # manager, so this table still loads while ``security`` imports.
        from kiro_crew.apps.builtin_host_grants import frozen_host_grants_error

        error = frozen_host_grants_error(frozen[HOST_GRANTS_KEY], name)
        if error:
            return f"{DELETED_COPY_KEY}.{HOST_GRANTS_KEY}: {error}"
    repository = row["repository"]
    if (
        not isinstance(repository, str)
        or not _REPOSITORY_RE.fullmatch(repository)
        or repository.endswith(".git")
    ):
        return "repository is not https://github.com/<owner>/<repo>"
    for key, pattern in (
        ("commit", _COMMIT_RE),
        ("treeSha256", _SHA256_RE),
        ("archiveSha256", _SHA256_RE),
        ("version", _VERSION_RE),
    ):
        value = row[key]
        if not isinstance(value, str) or not pattern.fullmatch(value):
            return f"{key} has the wrong shape"
    level = row["minAppSdkLevel"]
    if not isinstance(level, int) or isinstance(level, bool) or level < 1:
        return "minAppSdkLevel is not an integer of at least 1"
    return legacy_nav_error(row["legacyNav"])


def disclosure_error(value: Any) -> str:
    """Why *value* is not a :data:`DISCLOSURE_KEY` object, or ``""``.

    Only the shape: the content is what ``official_catalog.pin_disclosure`` printed for
    the pinned ``app.json``, and ``adoption_pin.py verify`` re-derives it from the tree.
    """
    if not isinstance(value, dict):
        return "is not an object"
    if not set(value) <= _DISCLOSURE_KEYS:
        return f"keys {sorted(set(value) - _DISCLOSURE_KEYS)} are unknown"
    if not all(isinstance(part, dict) for part in value.values()):
        return "a part is not an object"
    return ""


def legacy_nav_error(nav: Any) -> str:
    """Why *nav* is not a ``legacyNav`` ``{route, icon}`` object, or ``""``.

    The pin row and the copy the gateway records at adoption
    (``builtin_adoption_markers.coerce_adoption_nav``) are held to this one shape.
    """
    if not isinstance(nav, dict) or set(nav) != _NAV_KEYS:
        return "legacyNav must hold exactly route and icon"
    if not isinstance(nav["route"], str) or not _ROUTE_RE.fullmatch(nav["route"]):
        return "legacyNav.route has the wrong shape"
    if not isinstance(nav["icon"], str) or not _ICON_RE.fullmatch(nav["icon"]):
        return "legacyNav.icon has the wrong shape"
    return ""


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def deleted_copy_error(value: Any) -> str:
    """Why *value* is not a :data:`DELETED_COPY_KEY` object, or ``""``.

    ``permissions`` is the deleted copy's own ``permissions`` object and ``grants`` maps
    a grant family to the entries the copy declared in it. Of
    :data:`DELETED_COPY_LIMIT_KEYS`, ``mcpServers``, ``agentTools`` and
    :data:`HOST_GRANTS_KEY` are objects and the rest are lists of names or entries,
    :data:`PLACEHOLDER_SPELLINGS_KEY` is held to :func:`placeholder_spellings_error`, and
    :data:`WORKER_SLOT_MODES_KEY` is a list of names here and the row's own name alone in
    the row (:func:`worker_slot_modes_error`), as :data:`HOST_GRANTS_KEY` is held to the
    row's name there.
    Only the shape is checked here; what the object must equal is ``adoption_pin.py
    verify``'s.
    """
    optional = DELETED_COPY_LIMIT_KEYS | {PLACEHOLDER_SPELLINGS_KEY, WORKER_SLOT_MODES_KEY}
    if not isinstance(value, dict) or not (
        _DELETED_COPY_KEYS <= set(value) <= _DELETED_COPY_KEYS | optional
    ):
        return (
            f"{DELETED_COPY_KEY} must hold permissions and grants, and only"
            f" {sorted(optional)} beside them"
        )
    if PLACEHOLDER_SPELLINGS_KEY in value:
        error = placeholder_spellings_error(value[PLACEHOLDER_SPELLINGS_KEY])
        if error:
            return f"{DELETED_COPY_KEY}.{PLACEHOLDER_SPELLINGS_KEY}: {error}"
    if not isinstance(value["permissions"], dict):
        return f"{DELETED_COPY_KEY}.permissions is not an object"
    grants = value["grants"]
    if not isinstance(grants, dict) or not all(
        isinstance(family, str) and family and _is_string_list(entries)
        for family, entries in grants.items()
    ):
        return f"{DELETED_COPY_KEY}.grants is not a map of grant families to entry lists"
    for key in sorted((DELETED_COPY_LIMIT_KEYS | {WORKER_SLOT_MODES_KEY}) & set(value)):
        frozen = value[key]
        if key in _OBJECT_LIMIT_KEYS:
            if (
                not isinstance(frozen, dict)
                or not frozen
                or not all(isinstance(k, str) and k for k in frozen)
            ):
                return f"{DELETED_COPY_KEY}.{key} is not a non-empty object"
        elif not frozen or not _is_string_list(frozen):
            return f"{DELETED_COPY_KEY}.{key} is not a non-empty list of strings"
    return ""


def worker_slot_modes_error(value: Any, name: str) -> str:
    """Why *value* is not app *name*'s :data:`WORKER_SLOT_MODES_KEY` list, or ``""``.

    Exactly ``[name]``: a copy registers its own manifest name as the mode of its worker
    slots (``seams.register_worker_slot_mode``), so a row carries that mode and no other
    app's, and never opens a mode the chat create paths would refuse otherwise for a
    name it does not own.
    """
    if value != [name]:
        return f"is not [{name!r}], the row's own name"
    return ""


def legacy_slot_key_prefixes_error(value: Any, name: str) -> str:
    """Why *value* is not app *name*'s :data:`LEGACY_SLOT_KEY_PREFIXES_KEY` list, or ``""``.

    One to four distinct prefixes, each lowercase words joined by ``-`` and ending in
    ``-``, at most 32 characters. None may be or extend the app's own ``<name>-``,
    which ``ctx.chat_slots`` already accepts, so a row only ever names a prefix the
    app's slots were opened under before it had one.
    """
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= _LEGACY_SLOT_KEY_PREFIXES_MAX
        or len(set(map(str, value))) != len(value)
    ):
        return f"is not a list of 1 to {_LEGACY_SLOT_KEY_PREFIXES_MAX} distinct prefixes"
    for prefix in value:
        if (
            not isinstance(prefix, str)
            or len(prefix) > _LEGACY_SLOT_KEY_PREFIX_MAX
            or not _LEGACY_SLOT_KEY_PREFIX_RE.fullmatch(prefix)
        ):
            return f"{prefix!r} is not a <word>- prefix of at most {_LEGACY_SLOT_KEY_PREFIX_MAX}"
        if prefix.startswith(f"{name}-"):
            return f"{prefix!r} is the app's own {name}- prefix"
    return ""


def legacy_slot_key_prefixes(name: str) -> tuple[str, ...]:
    """The legacy slot-key prefixes *name*'s pin row carries, or ``()``. Never raises."""
    try:
        pin = adoption_pin(name)
    except Exception:  # noqa: BLE001 - an unreadable table carries no prefix
        logger.warning("adoption pins: legacy slot-key prefixes unreadable", exc_info=True)
        return ()
    return pin.legacy_slot_key_prefixes if pin is not None else ()


def legacy_log_entry_types_error(value: Any) -> str:
    """Why *value* is not a :data:`LEGACY_LOG_ENTRY_TYPES_KEY` list, or ``""``.

    One to four distinct entry types, each ``<domain>/<action>`` in lowercase letters,
    digits, ``_`` and ``-``: a type a core ledger writer declares. None may be an ``app:``
    guest type, which an app already reads as its own and no row needs to name.
    """
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= _LEGACY_LOG_ENTRY_TYPES_MAX
        or len(set(map(str, value))) != len(value)
    ):
        return f"is not a list of 1 to {_LEGACY_LOG_ENTRY_TYPES_MAX} distinct entry types"
    for entry_type in value:
        if not isinstance(entry_type, str) or not _LEGACY_LOG_ENTRY_TYPE_RE.fullmatch(entry_type):
            return f"{entry_type!r} is not a core <domain>/<action> entry type"
    return ""


class PinTableUnreadable(RuntimeError):
    """The pin table, or one app's row of it, could not be read as written."""


def legacy_log_entry_types(name: str) -> tuple[str, ...]:
    """The legacy crew log entry types *name*'s pin row carries; ``()`` with no row or none.

    Fails closed, unlike :func:`legacy_slot_key_prefixes`: a read that silently lost the
    types would hand the app back a record missing everything its built-in wrote, and the
    app would fold it as the whole. So :class:`PinTableUnreadable` is raised when the table
    could not be read (absent, unreadable, an unknown schema or a malformed list) and when
    a row naming *name* was dropped as invalid or duplicated.
    """
    table = load_adoption_pins()
    if getattr(table, "readable", False) is not True:
        raise PinTableUnreadable("the adoption pin table could not be read")
    if name in getattr(table, "dropped", frozenset()):
        raise PinTableUnreadable(f"the adoption pin row for {name!r} could not be read")
    pin = table.get(name)
    return pin.legacy_log_entry_types if pin is not None else ()


def placeholder_spellings_error(value: Any) -> str:
    """Why *value* is not a :data:`PLACEHOLDER_SPELLINGS_KEY` map, or ``""``.

    A non-empty map from placeholders outside :data:`HOST_PLACEHOLDER_NAMES` to a
    spelling in host placeholders alone: one or more entries joined by ``{PATH_SEP}``,
    each ``{UV_BIN}`` or ``{HOST_PATH}`` whole, or ``{APP_ROOT}`` or ``{APP_DATA}``
    followed by ``/``-separated relative segments. So a spelling names no other
    placeholder, no absolute path and no ``..``, and renders only to what the host set
    already gives any app: its own root and data directory, the gateway's ``PATH`` and
    ``uv``.
    """
    if not isinstance(value, dict) or not value:
        return "not a non-empty object"
    for name, spelling in value.items():
        if (
            not isinstance(name, str)
            or not PLACEHOLDER_RE.fullmatch(name)
            or name in HOST_PLACEHOLDER_NAMES
        ):
            return f"{name!r} is not a placeholder outside the host set"
        if (
            not isinstance(spelling, str)
            or ".." in spelling
            or not all(_is_spelling_entry(entry) for entry in spelling.split(_HOST_PATH_SEP))
        ):
            return f"{name} is not spelled in host placeholders and relative path segments"
    return ""


def _is_spelling_entry(entry: str) -> bool:
    """Whether *entry* is one ``{PATH_SEP}``-separated entry of a valid spelling."""
    if entry in _HOST_WHOLE_PLACEHOLDERS:
        return True
    for root in _HOST_DIR_PLACEHOLDERS:
        if entry.startswith(root):
            rest = entry[len(root) :]
            head, _, segments = rest.partition(SPELLING_SEGMENT_SEP)
            return not rest or (
                not head
                and all(
                    _SPELLING_SEGMENT_RE.fullmatch(part)
                    for part in segments.split(SPELLING_SEGMENT_SEP)
                )
            )
    return False


@functools.lru_cache(maxsize=MAX_PINS)
def _frozen_document(text: str) -> dict[str, Any]:
    """A row's ``deletedCopy`` text parsed once; never handed out, only copied from."""
    document = json.loads(text)
    return document if isinstance(document, dict) else {}


def frozen_limit_input(pin: AdoptionPin | None, key: str) -> Any:
    """The input *key* of a limit that *pin*'s row froze from its deleted copy, or None.

    *key* is one of :data:`DELETED_COPY_LIMIT_KEYS`, :data:`PLACEHOLDER_SPELLINGS_KEY` or
    :data:`WORKER_SLOT_MODES_KEY`;
    a copy that declared nothing under it left it out, and so does a row with no
    ``deletedCopy``. No check that the copy is gone: the caller asks only for a name
    whose wheel copy its own scan of the shipped copies did not find
    (``builtin_adoption_baseline.no_copy_limit_input`` checks that itself). A copy, so a
    caller cannot change what the next one reads.
    """
    if pin is None or not pin.deleted_copy:
        return None
    return copy.deepcopy(_frozen_document(pin.deleted_copy).get(key))


class PinTable(dict[str, AdoptionPin]):
    """The validated rows by app name, and whether the table itself read as written.

    A ``dict`` of :class:`AdoptionPin` to every caller that only looks a row up.
    ``readable`` is ``False`` when the table was absent or could not be read as a pins
    document at all, and ``dropped`` names every row that was dropped as invalid or
    duplicated, so a reader that must not take a missing row for no row
    (:func:`legacy_log_entry_types`) can tell the two apart.
    """

    def __init__(
        self,
        pins: dict[str, AdoptionPin] | None = None,
        *,
        readable: bool = False,
        dropped: frozenset[str] = frozenset(),
    ) -> None:
        super().__init__(pins or {})
        self.readable = readable
        self.dropped = dropped


def _row_name(row: Any) -> str:
    """The ``name`` a dropped *row* spelled, or ``""``."""
    name = row.get("name") if isinstance(row, dict) else None
    return name if isinstance(name, str) else ""


def parse_adoption_pins(document: Any, *, harness: bool = False) -> PinTable:
    """Validate a parsed pins document. Never raises; a bad row is dropped and logged.

    *harness* admits :data:`_HARNESS_ARCHIVE_KEY`; the shipped table never has it.
    """
    if not isinstance(document, dict) or document.get("schemaVersion") != SCHEMA_VERSION:
        logger.error("adoption pins: unknown schema; no app is adopted")
        return PinTable()
    rows = document.get("pins")
    if not isinstance(rows, list):
        logger.error("adoption pins: 'pins' is not a list; no app is adopted")
        return PinTable()
    if len(rows) > MAX_PINS:
        logger.error("adoption pins: %d rows exceed the cap of %d", len(rows), MAX_PINS)
        return PinTable()
    valid: dict[str, AdoptionPin] = {}
    duplicated: set[str] = set()
    dropped: set[str] = set()
    for index, row in enumerate(rows):
        error = _row_error(row, harness=harness)
        if error:
            logger.error("adoption pins: row %d dropped: %s", index, error)
            dropped.add(_row_name(row))
            continue
        name = row["name"]
        if name in valid or name in duplicated:
            duplicated.add(name)
            valid.pop(name, None)
            continue
        valid[name] = AdoptionPin(
            name=name,
            repository=row["repository"],
            commit=row["commit"],
            version=row["version"],
            tree_sha256=row["treeSha256"],
            archive_sha256=row["archiveSha256"],
            min_app_sdk_level=row["minAppSdkLevel"],
            legacy_route=row["legacyNav"]["route"],
            legacy_icon=row["legacyNav"]["icon"],
            harness_archive=row.get(_HARNESS_ARCHIVE_KEY, ""),
            deleted_copy=(
                json.dumps(row[DELETED_COPY_KEY], sort_keys=True) if DELETED_COPY_KEY in row else ""
            ),
            legacy_slot_key_prefixes=tuple(row.get(LEGACY_SLOT_KEY_PREFIXES_KEY) or ()),
            legacy_log_entry_types=tuple(row.get(LEGACY_LOG_ENTRY_TYPES_KEY) or ()),
            disclosure=(
                json.dumps(row[DISCLOSURE_KEY], sort_keys=True) if DISCLOSURE_KEY in row else ""
            ),
        )
    for name in sorted(duplicated):
        logger.error("adoption pins: %r is pinned more than once; every row dropped", name)
    return PinTable(valid, readable=True, dropped=frozenset(dropped | duplicated) - {""})


@functools.lru_cache(maxsize=1)
def load_adoption_pins() -> PinTable:
    """The validated pin table, read once per process (the wheel file is immutable).

    The :data:`HARNESS_PINS_ENV` table when that is set, else the shipped one. An absent
    or unreadable table is an empty one that is not ``readable``.
    """
    override = os.environ.get(HARNESS_PINS_ENV, "")
    path = Path(override) if override else _PINS_PATH
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return PinTable()
    except (OSError, UnicodeError, ValueError) as exc:
        logger.error("adoption pins unreadable (%s); no app is adopted", exc)
        return PinTable()
    return parse_adoption_pins(document, harness=bool(override))


def adoption_pin(name: str) -> AdoptionPin | None:
    """The pin for *name*, or None."""
    return load_adoption_pins().get(name)


def adoption_pin_names() -> frozenset[str]:
    """Every pinned app name."""
    return frozenset(load_adoption_pins())
