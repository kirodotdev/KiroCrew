"""Host grants a SHIPPED built-in app declares for itself, read through one seam.

Some built-in apps need something from the host that no App Kit manifest field can
ask for: a spawn-time resource profile, an environment variable ``minimal_env()``
would strip, a strict-internal route the agent's MCP tools reach, a config.json
section the unrecognized-key warning must not scold. Spelled as core literals, each
would name the app, and the app could not leave the repository without a core edit.

So the core names no app. Each built-in package listed in ``BUILTIN_NAMES`` MAY ship
a ``host_grants`` submodule holding one ``HOST_GRANTS`` mapping of plain data; this
module reads every such mapping once and answers the core's questions from them. With
no built-in shipping one, every answer is empty and the core behaves as if no app
asked for anything.

Trust. Only packages in ``BUILTIN_NAMES`` are read, so a grant is shipped package code
reviewed in this repository, never a manifest field an installed or registry app could
claim. A row may grant only its OWN app: ``app`` must equal the package's installed
name, and every path it contributes must sit under that app's own
``/api/apps/<app>/`` or ``/apps/<app>/`` namespace, so one built-in cannot widen
another's surface or a core route. A forwarded environment variable must be a
``KIROCREW_`` name, so the seam cannot hand an app backend an arbitrary
host credential. A malformed row raises at load rather than being skipped: a shipped
grant that silently stopped applying would fail toward a weaker or broken app with no
signal.

One field grants nothing and only withholds: ``owner_held_api_entries`` names exact
``permissions.api`` entries of the app's own copy that its owner approves, not the
shipping (``manager.builtin_approved_grants``), as ``unattended`` and ``pods`` are. The
app-token scope check refuses each until then, ahead of the app's own-namespace admit
(:func:`held_api_entries`).

``host_grants`` is a data module by contract. The loader imports the app's package to
reach it, so a built-in that ships one keeps its package ``__init__`` free of heavy
imports: the readers of this seam run in the MCP servers and the config loader as
well as in the gateway.

A copy that leaves the wheel leaves its grants in its pin row. The release that deletes
the copy freezes its ``HOST_GRANTS`` into ``deletedCopy.hostGrants``
(``builtin_adoption_pins.HOST_GRANTS_KEY``, written by ``scripts/adoption_pin.py
freeze``), and once no wheel copy of that app ships, :func:`frozen_host_grants` reads the
row instead, held to the same rules for the row's name. It is read fail-closed: a pin
table that cannot be read, a row the loader dropped and a row with no frozen grants
grant nothing. A read that raises is never cached, so the next call reads again, and
while it fails the relay refuses every path a frozen row could name, not none
(:func:`is_relay_credential_path`). The row's relay refusal applies whatever the app's
record is, since it only refuses. Its other fields apply only while the record is the
former built-in adopted under pin trust (``builtin_adoption_gate.adopted_under_pin_trust``),
so an app installed under the same name from anywhere else gets none of them, with one
exception that grants nothing: ``config_top_keys`` only keeps the unrecognized-key
warning quiet, and the config loader reads it while it loads, before an adoption can be
read, so it is taken from every frozen row. A frozen ``owner_held_api_entries`` is read
from the row in hand by the baseline an adoption compares with
(``builtin_adoption_baseline.deleted_copy_baseline``).
"""

from __future__ import annotations

import ast
import functools
import importlib
import json
import logging
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_GRANTS_SUBMODULE = "host_grants"
_GRANTS_NAME = "HOST_GRANTS"
_ENV_NAMESPACE = "KIROCREW_"
#: The roots of an app's own namespace, ``<root><app>/...``: the only place a row's
#: paths may sit (:func:`_namespace_app`).
_APP_NAMESPACE_ROOTS = ("/api/apps/", "/apps/")
#: ``builtin_adoption_pins.HOST_GRANTS_KEY``, its module name, table and harness
#: override, restated so a process whose pin table froze no grants loads neither that
#: module nor any other to learn so (this one is read on the config loader's and every
#: MCP server's path); a test pins each equal to the loader's.
_FROZEN_KEY = "hostGrants"
_PIN_LOADER = "kiro_crew.apps.builtin_adoption_pins"
_PIN_TABLE = Path(__file__).resolve().parent / "adoption-pins.json"
_HARNESS_PIN_TABLE_ENV = "KIROCREW_HARNESS_ADOPTION_PINS"
#: ``token_auth_app_scope.EXACT_API_ENTRY_MARK``, restated so this module loads no
#: dashboard module; a test pins the two equal.
_EXACT_API_ENTRY_MARK = "="
_OWNER_HELD_API_FIELD = "owner_held_api_entries"


@dataclass(frozen=True)
class HostGrants:
    """What one built-in app asks of the host. Every field defaults to "nothing"."""

    #: The app's installed name (``app.json`` ``name``), e.g. the hyphenated form of
    #: its package name.
    app: str
    #: Spawn this app's backend with ``RLIMIT_PROFILE_BUILD`` instead of
    #: ``RLIMIT_PROFILE_TOOL``: it is the ANCESTOR of real build workloads (vite,
    #: pip) that a 1024-descriptor hard cap starves.
    build_rlimit: bool = False
    #: Operator-set variables forwarded to EVERY app backend's environment, which
    #: ``minimal_env()`` would otherwise strip. Exact names.
    backend_env_names: tuple[str, ...] = ()
    #: As ``backend_env_names``, matched by prefix.
    backend_env_prefixes: tuple[str, ...] = ()
    #: Top-level ``config.json`` sections the app reads straight from the file. The
    #: unrecognized-top-level-key warning skips them while they hold a JSON object.
    config_top_keys: tuple[str, ...] = ()
    #: EXACT paths admitted to the strict-internal tier (loopback plus
    #: ``X-Internal-Secret``, no cookie fall-through). Never a prefix: the tier
    #: matches ``path == p or path.startswith(p + "/")``.
    strict_internal_paths: tuple[str, ...] = ()
    #: EXACT paths that mint or return a local credential, refused to every relayed
    #: caller by ``kiro_relay.limits``.
    relay_credential_paths: tuple[str, ...] = ()
    #: EXACT ``permissions.api`` entries of the app's copy (``=`` and a path in its own
    #: namespace) that only the owner approves, even on a built-in: shipping the copy
    #: approves none of them (``manager.builtin_approved_grants``), an adoption
    #: carries each held until the owner approves it on the app's page
    #: (``builtin_adoption_checks.held_outside_carried``), and the app's token is
    #: refused each until then (:func:`held_api_entries`).
    owner_held_api_entries: tuple[str, ...] = ()


_TUPLE_FIELDS = frozenset(
    f.name for f in fields(HostGrants) if f.name not in {"app", "build_rlimit"}
)
_BOOL_FIELDS = frozenset({"build_rlimit"})


def _installed_name(package: str) -> str:
    return package.replace("_", "-")


def _namespace_app(path: str) -> str:
    """The app whose own namespace holds *path* below its root, or ``""``.

    ``/api/apps/<app>/<rest>`` or ``/apps/<app>/<rest>`` with *rest* not empty: the shape
    every path a row grants must have, and so the shape the relay's closed fallback
    refuses (:func:`is_relay_credential_path`).
    """
    for root in _APP_NAMESPACE_ROOTS:
        if path.startswith(root):
            app, sep, rest = path[len(root) :].partition("/")
            return app if sep and rest else ""
    return ""


def _parse(package: str, raw: object) -> HostGrants:
    """One ``HOST_GRANTS`` mapping as a :class:`HostGrants`, or ``ValueError``."""
    where = f"kiro_crew.apps.builtins.{package}.{_GRANTS_SUBMODULE}.{_GRANTS_NAME}"
    return _parse_row(raw, _installed_name(package), where, sequences=(tuple, list))


def _parse_row(raw: object, owner: str, where: str, *, sequences: tuple[type, ...]) -> HostGrants:
    """*raw* as app *owner*'s :class:`HostGrants`, or ``ValueError`` naming *where*.

    The one rule set for a shipped row and a frozen one: *sequences* is the container a
    list field may be, a tuple or list in a data module and a JSON list in a pin row.
    """
    if not isinstance(raw, Mapping):
        raise ValueError(f"{where} must be a mapping, not {type(raw).__name__}")
    unknown = set(raw) - {f.name for f in fields(HostGrants)}
    if unknown:
        raise ValueError(f"{where} has unknown keys: {sorted(unknown)}")
    app = raw.get("app")
    if app != owner:
        raise ValueError(f"{where} grants {app!r}; a built-in may grant only itself")
    values: dict[str, object] = {"app": app}
    for name in _BOOL_FIELDS & set(raw):
        if not isinstance(raw[name], bool):
            raise ValueError(f"{where}[{name!r}] must be a bool")
        values[name] = raw[name]
    for name in _TUPLE_FIELDS & set(raw):
        items = raw[name]
        # *sequences* says which container this row may use; the literal pair after it
        # is what a type checker narrows on.
        if (
            not isinstance(items, sequences)
            or not isinstance(items, (tuple, list))
            or not all(isinstance(i, str) and i for i in items)
        ):
            raise ValueError(f"{where}[{name!r}] must be a sequence of non-empty strings")
        values[name] = tuple(items)
    grants = HostGrants(**values)  # type: ignore[arg-type]
    for env in grants.backend_env_names + grants.backend_env_prefixes:
        if not env.startswith(_ENV_NAMESPACE) or env == _ENV_NAMESPACE:
            raise ValueError(f"{where} forwards {env!r}; only {_ENV_NAMESPACE}* names may")
    for path in grants.strict_internal_paths + grants.relay_credential_paths:
        if _namespace_app(path) != grants.app or path.endswith("/"):
            raise ValueError(f"{where} claims {path!r}, outside the app's own namespace")
    for entry in grants.owner_held_api_entries:
        path = entry.removeprefix(_EXACT_API_ENTRY_MARK)
        if path == entry or _namespace_app(path) != grants.app or path.endswith("/"):
            raise ValueError(f"{where} holds {entry!r}, not an exact entry in its own namespace")
    return grants


@functools.lru_cache(maxsize=1)
def builtin_host_grants() -> tuple[HostGrants, ...]:
    """Every shipped built-in's grants, in ``BUILTIN_NAMES`` order. Read once."""
    from kiro_crew.apps import builtins

    root = Path(builtins.__file__).parent
    out: list[HostGrants] = []
    for package in builtins.BUILTIN_NAMES:
        # Looked for on disk before importing: an import would run EVERY built-in's
        # package ``__init__`` (some register heavy route modules there) on the MCP
        # server and config-loader paths, for packages that grant nothing.
        if not (root / package / f"{_GRANTS_SUBMODULE}.py").is_file():
            continue
        module = importlib.import_module(f"{builtins.__name__}.{package}.{_GRANTS_SUBMODULE}")
        out.append(_parse(package, getattr(module, "HOST_GRANTS", None)))
    return tuple(out)


def frozen_host_grants_error(raw: object, name: str) -> str:
    """Why *raw* is not app *name*'s ``deletedCopy.hostGrants`` object, or ``""``.

    The shipped row's rules for *name* (its own app, its own namespace, ``KIROCREW_*``
    variables), with every list field a JSON list and at least one field beside ``app``,
    since a copy that granted nothing freezes no object.
    """
    if not isinstance(raw, Mapping) or set(raw) <= {"app"}:
        return "is not an object granting at least one field"
    try:
        _parse_row(raw, name, "deletedCopy.hostGrants", sequences=(list,))
    except ValueError as exc:
        return str(exc)
    return ""


def freeze_copy_host_grants(copy_root: Path, name: object) -> dict[str, Any]:
    """The ``deletedCopy.hostGrants`` object of the copy at *copy_root*, or ``{}``.

    Read from the copy's ``host_grants.py`` source and never imported, as the other
    frozen inputs are (``adoption_pin.py`` freezes a copy written out of git history):
    its top-level ``HOST_GRANTS`` literal, held to the shipped row's rules for *name*,
    the copy's manifest name. The object keeps ``app`` and each field the copy set to
    something, as a JSON list, so it says what the copy granted and nothing else. A
    module with no literal mapping, or one those rules refuse, raises, so a copy whose
    grants a pin row could not carry is never frozen without them.
    """
    path = copy_root / f"{_GRANTS_SUBMODULE}.py"
    if not path.is_file():
        return {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        targets = list(node.targets) if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(t, ast.Name) and t.id == _GRANTS_NAME for t in targets):
            continue
        if not isinstance(name, str):
            raise ValueError(f"{path}: the copy's manifest has no name to grant")
        grants = _parse_row(ast.literal_eval(node.value), name, str(path), sequences=(tuple, list))
        frozen: dict[str, Any] = {"app": grants.app}
        for field in fields(HostGrants):
            value = getattr(grants, field.name)
            if field.name != "app" and value:
                frozen[field.name] = list(value) if isinstance(value, tuple) else value
        return frozen
    raise ValueError(f"{path} has no literal {_GRANTS_NAME} mapping")


@functools.lru_cache(maxsize=1)
def _read_frozen_host_grants() -> tuple[HostGrants, ...]:
    """The grants each pin row froze from a wheel copy this build does not ship. Read once.

    A pinned app with no wheel copy (:func:`_shipped_copies`) whose row carries
    ``deletedCopy.hostGrants``, in name order. A table whose text never names that key
    froze none, so the pin loader is left unloaded then (:func:`_pin_table_may_freeze`).
    Raises when anything cannot be read: ``lru_cache`` keeps a value this returns and
    never a call that raised, so a failed read is read again on the next call.
    """
    if not _pin_table_may_freeze():
        return ()
    from kiro_crew.apps.builtin_adoption_pins import frozen_limit_input, load_adoption_pins

    shipped = _shipped_copies()
    out: list[HostGrants] = []
    for name, pin in sorted(load_adoption_pins().items()):
        if name in shipped:
            continue
        raw = frozen_limit_input(pin, _FROZEN_KEY)
        if raw is not None:
            where = f"adoption pin {name!r} deletedCopy.hostGrants"
            out.append(_parse_row(raw, name, where, sequences=(list,)))
    return tuple(out)


#: Whether a failed frozen read was logged: once per process, as every later call that
#: also fails reads again (:func:`_frozen_or_none`).
_unreadable_logged = False


def _frozen_or_none() -> tuple[HostGrants, ...] | None:
    """:func:`_read_frozen_host_grants`, or None when that read raised."""
    global _unreadable_logged
    try:
        return _read_frozen_host_grants()
    except Exception:  # noqa: BLE001 - an unreadable frozen row grants nothing
        if not _unreadable_logged:
            _unreadable_logged = True
            logger.warning(
                "frozen host grants unreadable; none apply, and the relay and the app-token"
                " scope check refuse every app path a frozen row could name until a read"
                " succeeds",
                exc_info=True,
            )
        return None


def frozen_host_grants() -> tuple[HostGrants, ...]:
    """The grants each pin row froze from a wheel copy this build does not ship.

    Fail-closed: the pin loader has already dropped a row whose frozen grants break the
    rules, and a read that raises grants nothing, is logged once and is read again on
    the next call (:func:`_read_frozen_host_grants`).
    """
    return _frozen_or_none() or ()


def _shipped_copies() -> frozenset[str]:
    """The apps this build ships a wheel copy of: a shipped row, or a built-in package
    directory holding an ``app.json``. Only an app outside it is read from a frozen row.

    Listed from the tree, never looked up by a name, so a name a request carries
    (:func:`_could_be_frozen`) is only ever compared, never made into a path.
    """
    from kiro_crew.apps import builtins

    names = {grants.app for grants in builtin_host_grants()}
    with os.scandir(Path(builtins.__file__).parent) as entries:
        for entry in entries:
            if entry.is_dir() and (Path(entry.path) / "app.json").is_file():
                names.add(_installed_name(entry.name))
    return frozenset(names)


def _ships_copy(name: str) -> bool:
    """Whether this build ships app *name*'s wheel copy (:func:`_shipped_copies`)."""
    return name in _shipped_copies()


def _pin_table_may_freeze() -> bool:
    """Whether a pin row could carry frozen host grants, read without the pin loader.

    The table ships immutable and ``adoption_pin.py`` writes it with ``json.dumps``, so a
    key its text never names is in no row; once this process has the loader, the loader
    decides. The same raw read ``credential_masks.pin_table_may_freeze`` makes for its
    own keys, kept to the standard library here.
    """
    if _PIN_LOADER in sys.modules:
        return True
    path = os.environ.get(_HARNESS_PIN_TABLE_ENV) or str(_PIN_TABLE)
    try:
        return json.dumps(_FROZEN_KEY) in Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        # The loader reads such a table as empty, so it froze nothing either.
        return False


def _adopted_frozen_grants() -> tuple[HostGrants, ...]:
    """:func:`frozen_host_grants` whose record is adopted under pin trust, read now.

    The adoption gate is imported only when a row froze grants, so a host with none
    never loads the app manager on the config loader's or an MCP server's path. A read
    that fails is not adopted (``adopted_under_pin_trust`` never raises).
    """
    frozen = frozen_host_grants()
    if not frozen:
        return ()
    from kiro_crew.apps.builtin_adoption_gate import adopted_under_pin_trust

    return tuple(grants for grants in frozen if adopted_under_pin_trust(grants.app))


def build_rlimit_apps() -> frozenset[str]:
    """Apps whose backend spawns with the BUILD rlimit profile."""
    rows = builtin_host_grants() + _adopted_frozen_grants()
    return frozenset(g.app for g in rows if g.build_rlimit)


def backend_env_names() -> tuple[str, ...]:
    """Exact variable names forwarded to every app backend."""
    rows = builtin_host_grants() + _adopted_frozen_grants()
    return tuple(dict.fromkeys(n for g in rows for n in g.backend_env_names))


def backend_env_prefixes() -> tuple[str, ...]:
    """Variable-name prefixes forwarded to every app backend."""
    rows = builtin_host_grants() + _adopted_frozen_grants()
    return tuple(dict.fromkeys(p for g in rows for p in g.backend_env_prefixes))


def config_top_keys() -> frozenset[str]:
    """Top-level ``config.json`` sections a built-in app reads from the file."""
    rows = builtin_host_grants() + frozen_host_grants()
    return frozenset(k for g in rows for k in g.config_top_keys)


def strict_internal_paths() -> frozenset[str]:
    """Exact strict-internal paths the built-ins contribute."""
    rows = builtin_host_grants() + _adopted_frozen_grants()
    return frozenset(p for g in rows for p in g.strict_internal_paths)


def owner_held_api_entries(name: str) -> frozenset[str]:
    """The ``permissions.api`` entries of built-in *name*'s shipped copy only its owner approves.

    The shipped row's alone: they are read while that copy ships, when the record it
    rewrites is the baseline. With no wheel copy, the pin row's frozen copy carries them
    (:func:`frozen_owner_held_api_entries`).
    """
    rows = [g for g in builtin_host_grants() if g.app == name]
    return frozenset(e for g in rows for e in g.owner_held_api_entries)


def held_api_entries(name: str) -> frozenset[str] | None:
    """The ``api`` entries app *name*'s live or frozen row holds for its owner, read now.

    The app-token scope check refuses each to the app's token until the owner has
    approved it (``token_auth_app_scope.app_token_path_allowed``): the shipped row's
    (:func:`owner_held_api_entries`) and, once no wheel copy ships, the pin row's. A
    frozen row's entries apply whatever the app's record, as they only refuse, the way
    its relay paths do (:func:`relay_credential_paths`).

    None while the frozen read fails for an app a pin row could name
    (:func:`_could_be_frozen`): that read cannot say which entries the row holds, so
    the scope check holds every path of the app's own namespace the owner has not
    approved (:func:`in_own_namespace`), as the relay refuses them then
    (:func:`is_relay_credential_path`). A shipped copy's are its row's alone, as no
    frozen row is read beside it.
    """
    shipped = owner_held_api_entries(name)
    frozen = _frozen_or_none()
    if frozen is None:
        return None if _could_be_frozen(name) else shipped
    return shipped | frozenset(e for g in frozen if g.app == name for e in g.owner_held_api_entries)


def in_own_namespace(name: str, path: str) -> bool:
    """Whether *path* is below app *name*'s own namespace root, where a row's paths are."""
    return _namespace_app(path) == name


def frozen_owner_held_api_entries(raw: object) -> frozenset[str]:
    """The ``owner_held_api_entries`` a ``deletedCopy.hostGrants`` object *raw* froze.

    The pin loader drops a row whose object breaks the shipped row's rules
    (:func:`frozen_host_grants_error`), so *raw* is such an object or absent, and an
    absent one holds no entry.
    """
    entries = raw.get(_OWNER_HELD_API_FIELD) if isinstance(raw, Mapping) else None
    if not isinstance(entries, list):
        return frozenset()
    return frozenset(e for e in entries if isinstance(e, str))


def relay_credential_paths() -> frozenset[str]:
    """Exact credential-minting paths the built-ins contribute to the relay refusal.

    Every frozen row's too, whatever the record: the set only refuses. A frozen read that
    fails adds none here; the relay asks :func:`is_relay_credential_path`, which refuses
    in their place.
    """
    return _relay_paths(builtin_host_grants() + frozen_host_grants())


def is_relay_credential_path(path: str) -> bool:
    """Whether the built-ins' host grants refuse *path* to every relayed caller.

    *path* as ``kiro_relay.limits`` matches it: decoded, canonical, a trailing ``/``
    trimmed. A path of :func:`relay_credential_paths`, read on this call, so the refusal
    never depends on when its reader was imported. While the frozen read fails, every
    path a frozen row could name is refused as well: one in the own namespace of an app
    a pin row may name and this build ships no copy of (:func:`_namespace_app`,
    :func:`_could_be_frozen`), since a read that failed cannot say which of them a row
    froze. A shipped copy's namespace is not, as no
    frozen row is read beside it, unless whether it ships cannot be told either. A path
    outside every app's namespace is in no row, so nothing is read for it.
    """
    app = _namespace_app(path)
    if not app:
        return False
    shipped = builtin_host_grants()
    frozen = _frozen_or_none()
    if frozen is None:
        return path in _relay_paths(shipped) or _could_be_frozen(app)
    return path in _relay_paths(shipped + frozen)


def _relay_paths(rows: tuple[HostGrants, ...]) -> frozenset[str]:
    return frozenset(p for g in rows for p in g.relay_credential_paths)


def _could_be_frozen(app: str) -> bool:
    """Whether a frozen row could be read for *app*.

    *app* must be a name a pin row may carry (``manifest_names.app_name_error``, the rule
    the pin loader drops a row by, which refuses the segments of the shared
    ``/api/apps/<segment>`` routes) and ship no copy. When that cannot be told, it could.
    """
    try:
        from kiro_crew.apps.manifest_names import app_name_error

        if app_name_error(app) is not None:
            return False
        return not _ships_copy(app)
    except Exception:  # noqa: BLE001 - a name that cannot be told is no exception
        return True
