"""The agent tools apps declare, read once per manifest or approval change, for every reader.

An app's manifest ``agentTools`` block (``apps/manifest_agent_tools.py``) declares MCP
tools the app serves from its own process. Three core readers build on this module, and
none of them names an app:

- the ``kirocrew-core`` MCP server lists each declared tool (``mcp_tools/app_tools.py``)
  and validates a call's arguments against the declared schema, through the same field
  engine every core tool uses (:func:`build_tool_schema`);
- that server forwards a validated call to the ONE gateway route
  ``POST /api/app-tools/call``, a strict internal path;
- the gateway handler (``dashboard/handlers/app_agent_tools.py``) checks the call again
  against the declaration and hands it to the app's own declared route.

Trust. A declaration is data the core checks; no app code is imported here or in the
MCP server. A FIRST-PARTY app's block is read with no grant, in one of two ways:

- a name in ``execution.builtin_app_names()`` (a shipped manifest declares it AND the
  builtin owns the installed slot), with the block read from that shipped
  ``app.json``, never from the data-home copy;
- a former built-in adopted from its pin, which ``builtin_adoption_gate.
  adopted_under_pin_trust`` answers (the wheel pins it, the record is adopted from the
  pin's repository, and the operator's execution grant is bound to that repository and
  covers the installed code: the trust the own-server tool-gate grant rests on). Its
  wheel copy is released, so the block is read from the adopted record's own
  ``app.json``, and a tool is kept only when it equals, route included, one the wheel
  copy's shipped block declares: the wheel copy is the ceiling, so an edited or
  drifted declaration lists nothing here, and narrower (fewer tools) is accepted. Once a
  release deletes the wheel copy, the block its pin row froze from that copy stands in
  for it (:func:`shipped_tools`), so the ceiling is the last shipped copy's, no wider.

The tools are listed under ``kirocrew-core``, which the default agent auto-approves as
a whole server, so a tool listed there skips the permission prompt. A third-party app's
block is therefore listed only tool by tool, as the owner approved it: the install card
shows each declared tool, installing approves those entries, and an update that adds or
changes a tool holds it back until the owner approves it on the app's page
(:func:`third_party_tools`, ``apps/agent_tool_grants.py``). Those rules are narrower:
the block is read from the data-home ``app.json``, with no stated ``namespace`` other
than the app's own, no ``strictSession`` tool, and no name a first-party tool has.
A pinned former built-in's record that is not the built-in's is third party for every
tool beyond its ceiling: all of a checkout installed from a folder or a fork, and the
changed or new tools of a record adopted from the pin's repository, whose tools equal
to the ceiling still list with no grant (:func:`_pinned_record_kind`,
:func:`ceiling_entries`). For that name alone, the namespace its pin row or wheel copy
declares is the app's own too, and a name the deny universe holds for that same app is
no clash (:func:`_pinned_namespace`).

The reader keeps a tool only when the app's whole block parsed cleanly, its name is in
the app's namespace, and no other app declares the same name. A name a core tool
already has is never the app's: the MCP domain (``mcp_tools/app_tools.py``) drops it,
so the core tool keeps its handler and schema. The deny universe of an app agent
(:func:`shipped_tools`) names every tool a shipped first-party manifest declares, whether
its app is installed, switched off or neither, so a scoped agent is never handed a tool
by an install that happens after it was materialized; the gateway refuses a call to an
app that is not enabled. A deleted wheel copy's frozen block is in that universe too,
so a tool its adopted record lists is still withheld from every other app's agent.

The scan stats ``<apps dir>/<name>/app.json`` for every installed app and caches the
result on each file's ``(mtime_ns, size)`` and on the first-party sets, so a
``tools/list`` costs one stat per app plus one read of the shipped manifests, and the
adopted-record trust is read only for an installed name whose wheel copy declares tools.
"""

from __future__ import annotations

import copy
import functools
import logging
import os
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.apps.manifest import (
    MAX_ARRAY_ITEMS,
    MAX_STRING_ARGUMENT_CHARS,
    AgentToolDecl,
    AppManifest,
)
from kiro_crew.apps.manifest_agent_tools import AgentToolsConfig

if TYPE_CHECKING:
    from kiro_crew.validation_parts.field_engine import ToolSchema

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeclaredTool:
    """One tool an app declares, with the app and route that serve it."""

    app: str
    route: str
    decl: AgentToolDecl
    #: The app is not first party: the tool is listed only once the owner approved it.
    third_party: bool = False

    @property
    def name(self) -> str:
        return self.decl.name


_cache_lock = threading.Lock()
_cache: tuple[tuple[Any, ...], tuple[DeclaredTool, ...]] | None = None
_third_party_cache: tuple[tuple[Any, ...], tuple[DeclaredTool, ...]] | None = None


def _fingerprint(root: str) -> tuple[Any, ...]:
    rows: list[tuple[str, int, int]] = []
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return ()
    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            st = os.stat(os.path.join(entry.path, "app.json"))
        except OSError:
            continue
        rows.append((entry.name, st.st_mtime_ns, st.st_size))
    return (root, *rows)


def _first_party_apps() -> frozenset[str]:
    """The apps whose declarations may be listed: see the module docstring's Trust."""
    from kiro_crew.apps.execution import builtin_app_names

    try:
        return builtin_app_names()
    except Exception:  # noqa: BLE001 - an unreadable provenance trusts no app
        logger.warning("first-party app names unreadable; no app agent tool is listed")
        return frozenset()


def adopted_first_party_apps(
    names: Iterable[str], builtin: frozenset[str] = frozenset()
) -> frozenset[str]:
    """Those of *names* that are former built-ins adopted from their pin, *builtin* aside.

    See the module docstring's Trust. Only a name the wheel copy declares tools for (or,
    once deleted, its pin row's frozen block, :func:`shipped_tools`) is asked, so a host
    with no such adopted record reads no config here. The tool gate's agent-to-app map
    keeps the agents of the same apps (``builtin_adoption_gate._publish``), so the gate
    knows an adopted app's own agents exactly when this set names the app.
    """
    candidates = {t.app for t in shipped_tools()}.intersection(names) - builtin
    if not candidates:
        return frozenset()
    from kiro_crew.apps.builtin_adoption_gate import adopted_under_pin_trust

    return frozenset(name for name in sorted(candidates) if adopted_under_pin_trust(name))


def read_manifest_data_nolink(root: Path) -> dict[str, Any]:
    """The ``app.json`` object of app folder *root*, read the one way the host reads one.

    Bounded, never through a link or a hardlinked or non-regular file, and only inside
    *root* (``hooks.safe_read_file_bytes_nolink``). The data home's record and the
    release command (``adoption_pin.py ceiling``) both read through here, so a manifest
    the host refuses is refused for both. Raises ``ValueError`` when the read is refused
    or the file is not a JSON object.
    """
    from kiro_crew import hooks
    from kiro_crew.user_json import loads_user_json

    raw = hooks.safe_read_file_bytes_nolink(str(root / "app.json"), str(root))
    if raw is None:
        raise ValueError("app.json is unreadable")
    data = loads_user_json(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"app.json must be a JSON object, got {type(data).__name__}")
    return data


def _read_data_home_manifest(name: str) -> AppManifest:
    """Read the app manifest without following links."""
    from kiro_crew.apps.manager import app_dir

    return AppManifest.from_dict(read_manifest_data_nolink(app_dir(name)))


def _adopted_manifest(name: str) -> AppManifest | None:
    """The adopted record's own ``app.json``; its tools are held to the wheel copy's."""
    try:
        return _read_data_home_manifest(name)
    except Exception:  # noqa: BLE001 - an unreadable manifest declares nothing
        logger.warning("app %s: adopted manifest unreadable; agentTools ignored", name)
        return None


def _entry_of(tool: DeclaredTool) -> str:
    """*tool*'s grant entry: the one identity the listing, the page and an update share."""
    from kiro_crew.apps.agent_tool_grants import tool_entry

    return tool_entry(tool.route, tool.decl)


def _within_wheel_copy(name: str, tools: list[DeclaredTool]) -> list[DeclaredTool]:
    """The *tools* of *name* whose grant entry is one its wheel copy declares, route included.

    The copy's as :func:`shipped_tools` reads it: the shipped block, or the one the pin
    row froze once a release deleted the copy. The entry, not parsed equality, decides,
    so a declaration that only spells a number differently is beyond the ceiling here
    exactly as the app's page and an update count it.
    """
    ceiling = {_entry_of(t) for t in _ceiling(name)}
    kept = [t for t in tools if _entry_of(t) in ceiling]
    if len(kept) != len(tools):
        beyond = sorted(t.name for t in tools if _entry_of(t) not in ceiling)
        logger.info("agentTools beyond the ceiling wait for approval: %s", beyond)
    return kept


def _first_party_manifest(name: str) -> AppManifest | None:
    """*name*'s SHIPPED manifest, or ``None`` when no shipped copy serves it now."""
    from kiro_crew.apps.execution import shipped_builtin_app_root

    root = shipped_builtin_app_root(name)
    return None if root is None else _read_shipped_manifest(name, root)


def _read_shipped_manifest(name: str, root: Path) -> AppManifest | None:
    try:
        return AppManifest.from_json_file(root / "app.json")
    except Exception:  # noqa: BLE001 - an unreadable shipped manifest declares nothing
        logger.warning("a shipped manifest is unreadable; its agentTools are ignored")
        return None


def _shipped_first_party_roots() -> dict[str, Path]:
    """Every app a shipped manifest declares, installed or not, by name: the deny universe's apps.

    Read with no release check: that check reads config, and a released app's name only
    stays withheld.
    """
    from kiro_crew.apps.execution import _shipped_builtin_apps

    roots: dict[str, Path] = {}
    for root, name in _shipped_builtin_apps():
        roots.setdefault(name, root)
    return roots


def _frozen_copy_manifests(shipped: Iterable[str]) -> dict[str, AppManifest]:
    """Each pinned app with no wheel copy among *shipped*, as the ``agentTools`` its row froze.

    The block the pin row froze from the copy a release deleted
    (``builtin_adoption_pins.frozen_limit_input``), parsed as a shipped manifest's is,
    so it lists, withholds and caps exactly as that copy did. A row that froze none, or
    a table that does not read, adds nothing. Every ``kirocrew-core`` listing reads
    this, so the table is loaded only when it can freeze a block
    (``credential_masks.pin_table_may_freeze``).
    """
    from kiro_crew.apps.credential_masks import pin_table_may_freeze

    if not pin_table_may_freeze("agentTools"):
        return {}
    from kiro_crew.apps.builtin_adoption_pins import frozen_limit_input, load_adoption_pins
    from kiro_crew.apps.manifest_agent_tools import AgentToolsConfig

    pins = load_adoption_pins()
    manifests: dict[str, AppManifest] = {}
    for name in sorted(set(pins) - set(shipped)):
        block = frozen_limit_input(pins[name], "agentTools")
        if block:
            manifests[name] = AppManifest(name=name, agentTools=AgentToolsConfig.from_value(block))
    return manifests


def _collect(
    names: Iterable[str],
    *,
    drop_clashes: bool = True,
    read: Callable[[str], AppManifest | None] | None = None,
    bound: frozenset[str] = frozenset(),
    reserved: dict[str, str] | None = None,
) -> tuple[DeclaredTool, ...]:
    # Looked up per call, not bound as the default, so the module global stays the seam.
    reader = _first_party_manifest if read is None else read
    found: list[DeclaredTool] = []
    for name in names:
        manifest = reader(name)
        if manifest is None or manifest.name != name:
            continue
        block = manifest.agentTools
        if not block.tools:
            continue
        errors = block.validate(name)
        if errors:
            logger.warning("app %s: agentTools ignored: %s", name, "; ".join(errors))
            continue
        tools = [DeclaredTool(app=name, route=block.route, decl=t) for t in block.tools]
        found.extend(_within_wheel_copy(name, tools) if name in bound else tools)
    if reserved:
        # A name *reserved* holds for one app is never another app's, so a declaration of
        # it by another app is dropped before it can make the owner's tool a clash.
        found = [t for t in found if reserved.get(t.name, t.app) == t.app]
    if not drop_clashes:
        # The deny universe keeps a clashing name once: naming it there only withholds.
        first: dict[str, DeclaredTool] = {}
        for tool in found:
            first.setdefault(tool.name, tool)
        return tuple(first.values())
    counts: dict[str, int] = {}
    for tool in found:
        counts[tool.name] = counts.get(tool.name, 0) + 1
    clashes = sorted(n for n, c in counts.items() if c > 1)
    if clashes:
        # Neither app gets the name: picking one would make the answer depend on order.
        logger.warning("agent tools declared by more than one app are ignored: %s", clashes)
    return tuple(t for t in found if counts[t.name] == 1)


def _scan(
    rows: tuple[Any, ...], trusted: frozenset[str], adopted: frozenset[str] = frozenset()
) -> tuple[DeclaredTool, ...]:
    def _read(name: str) -> AppManifest | None:
        return _adopted_manifest(name) if name in adopted else _first_party_manifest(name)

    names = (name for name, _mtime, _size in rows[1:] if name in trusted or name in adopted)
    return _collect(names, read=_read, bound=adopted)


def declared_tools() -> tuple[DeclaredTool, ...]:
    """Every tool a first-party app declares, enabled or not, in app-name order."""
    global _cache
    from kiro_crew.apps.manager import apps_dir

    rows = _fingerprint(str(apps_dir()))
    trusted = _first_party_apps() if rows else frozenset()
    adopted = (
        adopted_first_party_apps((row[0] for row in rows[1:]), trusted) if rows else frozenset()
    )
    key = (rows, trusted, adopted)
    with _cache_lock:
        if _cache is not None and _cache[0] == key:
            return _cache[1]
    tools = _scan(rows, trusted, adopted) if rows else ()
    with _cache_lock:
        _cache = (key, tools)
    return tools


@functools.lru_cache(maxsize=1)
def shipped_tools() -> tuple[DeclaredTool, ...]:
    """Every tool a shipped first-party manifest declares, whether or not its app is installed.

    This is the set an app agent's deny universe must name. The agent's
    ``managedToolPolicy.exclude`` is computed once, when the agent is materialized
    (``apps.permissions.managed_tool_exclusion``), and installing a first-party app
    afterwards does not materialize it again. So a tool must be in the universe before
    its app is installed, or a scoped agent could call it once the app is. Naming a tool
    here only ever withholds it; :func:`declared_tools` still decides what is listed and
    called. Both read the shipped ``app.json``, so a shipped manifest that cannot be read
    is neither named here nor listed there.

    Read once per process, and without the release check :func:`_first_party_manifest`
    makes: that check reads config, which a names-only tool listing never does, and an
    app released by adoption only leaves a name that is still withheld. A pinned app
    whose wheel copy a release deleted is read from the block its pin row froze
    (:func:`_frozen_copy_manifests`), so the universe, and the adopted record's ceiling
    (:func:`_within_wheel_copy`), stay what the last shipped copy made them.
    """
    roots = _shipped_first_party_roots()
    frozen = _frozen_copy_manifests(roots)

    def read(name: str) -> AppManifest | None:
        return _read_shipped_manifest(name, roots[name]) if name in roots else frozen[name]

    return _collect(sorted({*roots, *frozen}), drop_clashes=False, read=read)


def _pinned_namespace(name: str) -> str:
    """The ``agentTools`` namespace the wheel vouches for pinned app *name*, or ``""``.

    The one a pinned app's shipped wheel copy states, or, once a release deleted the
    copy, the one its pin row froze. Data the wheel ships, never the installed
    manifest, so an app cannot claim a namespace for itself. Never raises.
    """
    try:
        from kiro_crew.apps.builtin_adoption_pins import adoption_pin, frozen_limit_input

        pin = adoption_pin(name)
        if pin is None:
            return ""
        root = _shipped_first_party_roots().get(name)
        if root is not None:
            shipped = _read_shipped_manifest(name, root)
            return shipped.agentTools.namespace if shipped and shipped.name == name else ""
        frozen = frozen_limit_input(pin, "agentTools")
        return AgentToolsConfig.from_value(frozen).namespace if frozen else ""
    except Exception:  # noqa: BLE001 - an unreadable pin vouches for nothing
        logger.warning("a pinned agentTools namespace is unreadable", exc_info=True)
        return ""


#: :func:`_pinned_record_kind`'s answers for a pinned name's record.
_RELEASED = "released"
_ADOPTED = "adopted"


def _pinned_record_kind(name: str) -> str:
    """Which of a pinned *name*'s non-built-in records is installed: ``adopted``, ``released`` or ``""``.

    ``adopted`` is a record installed from the pin's repository
    (``builtin_adoption.record_is_adopted_from``); ``released`` is any other record that
    is not the built-in's (a checkout installed from a folder, a fork). ``""`` is no
    pin, no record, the built-in's record or an unreadable one. A released record holds
    no first-party trust, and an adopted one lists with no grant only the tools equal
    to its ceiling (:func:`_within_wheel_copy`); every other tool of either lists as a
    third-party app's does, once the owner approves it. An edit of the record can only
    fail this closed: claiming the built-in's source lists nothing, and claiming the
    pin's repository makes the frozen tools depend on the full pin trust
    (``builtin_adoption_gate.adopted_under_pin_trust``). Reads the record only, so a
    caller building an app row does not re-enter ``get_app``; never raises.
    """
    try:
        from kiro_crew.apps.builtin_adoption import record_is_adopted_from
        from kiro_crew.apps.builtin_adoption_pins import adoption_pin
        from kiro_crew.apps.manager import (
            INSTALLED_META_FILENAME,
            InstalledApp,
            _builtin_owns_install,
            _owner_json,
            app_dir,
        )

        pin = adoption_pin(name)
        if pin is None:
            return ""
        # The record sits in a tree the app can write: read through the owner lookup's
        # screened, bounded reader, which refuses a link into a protected location and a
        # non-regular, oversized or hardlinked file.
        raw = _owner_json(app_dir(name) / INSTALLED_META_FILENAME)
        record = InstalledApp.from_dict(raw) if raw is not None else None
        if record is None or _builtin_owns_install(record):
            return ""
        return _ADOPTED if record_is_adopted_from(record, pin.repository) else _RELEASED
    except Exception:  # noqa: BLE001 - unknown provenance makes no app third party
        logger.warning("a pinned record's provenance is unreadable", exc_info=True)
        return ""


def _ceiling(name: str) -> list[DeclaredTool]:
    """The tools *name*'s adopted record lists with no grant: its wheel copy's, else frozen."""
    return [t for t in shipped_tools() if t.app == name]


def frozen_entries(name: str) -> frozenset[str] | None:
    """The entries of the tools *name*'s ceiling holds, whatever its record (wheel data only).

    The entries a built-in's approved set stores by shipping
    (``manager.builtin_approved_grants``), so ``builtin_owner_held`` counts each of them
    only once the owner approved it. ``None`` when the ceiling cannot be verified for a
    name the pin table may pin: its row was dropped, the table could not be validated
    (a truncated table may have lost any app's row) or read, the row freezes tools the
    ceiling read does not hold, or the row froze no copy and the wheel copy it stands for
    is missing, does not read or does not validate; the caller then holds every stored
    entry back, and an
    approval the owner gave counts still (``builtin_owner_held.record_consent`` names
    every agent-tool approval). A name a validated table does not pin gets an empty set.
    Never raises.
    """
    try:
        from kiro_crew.apps.builtin_adoption_pins import (
            adoption_pin,
            frozen_limit_input,
            load_adoption_pins,
        )

        table = load_adoption_pins()
        if name in getattr(table, "dropped", frozenset()):
            return None
        if getattr(table, "readable", False) is not True:
            return None
        entries = frozenset(_entry_of(t) for t in _ceiling(name))
        pin = adoption_pin(name)
        if entries or pin is None:
            return entries
        if pin.deleted_copy:
            # The copy a release deleted declared no tools, or it did and the read lost them.
            return None if frozen_limit_input(pin, "agentTools") else entries
        # No frozen copy: the wheel copy is the baseline, so an empty one is verified only
        # when it reads under the app's name with a block that parses and declares no tool.
        root = _shipped_first_party_roots().get(name)
        shipped = _read_shipped_manifest(name, root) if root is not None else None
        if shipped is None or shipped.name != name:
            return None
        if shipped.agentTools.tools or shipped.agentTools.errors:
            return None
        return entries
    except Exception:  # noqa: BLE001 - an unverified ceiling holds every entry back
        logger.warning("an agentTools ceiling is unreadable", exc_info=True)
        return None


def ceiling_entries(name: str) -> frozenset[str]:
    """The ``agentTools`` entries of *name* that need no approval, or an empty set.

    Only for a pinned name whose record is adopted (:func:`_pinned_record_kind`): the
    entries of the tools its ceiling holds, which it lists with no grant. Its page
    offers none of them and an update that keeps them counts none as waiting
    (``agent_tool_grants.agent_tools_grant_row``, ``manager_records._widening_entries``);
    every other declared tool of the app waits for the owner's approval. An unpinned
    name reads only the pin table. Never raises.
    """
    if _pinned_record_kind(name) != _ADOPTED:
        return frozenset()
    return frozenset(_entry_of(t) for t in _ceiling(name))


def _rest_may_list(name: str, block: AgentToolsConfig) -> bool:
    """Whether third-party *block* of *name* can list at all once its tools are approved.

    The listing (:func:`_third_party_manifest`), the approval state
    (:func:`_held_block_lists`) and the release report (``adoption_pin.py ceiling``) all
    decide by this one rule.
    """
    if not _third_party_namespace_allowed(name, block.namespace):
        return False
    return not any(tool.strict_session for tool in block.tools)


def incoming_ceiling(name: str, repository: str) -> frozenset[str] | None:
    """The ceiling entries *name*'s record will have once an update writes it from *repository*.

    ``None`` when *name* is not pinned, so the caller reads the live record. Otherwise
    the entries :func:`ceiling_entries` will answer after the write: the ceiling's when
    *repository* is the pin's, none when it is another source. Read through
    :func:`tool_approval`. Never raises.
    """
    try:
        from kiro_crew.apps.builtin_adoption import _same_target
        from kiro_crew.apps.builtin_adoption_pins import adoption_pin

        pin = adoption_pin(name)
        if pin is None:
            return None
        if repository and _same_target(repository, pin.repository):
            return frozen_entries(name) or frozenset()
        return frozenset()
    except Exception:  # noqa: BLE001 - unknown provenance reads the live record
        logger.warning("an incoming agentTools ceiling is unreadable", exc_info=True)
        return None


def _held_block_lists(name: str, manifest: Any, free: frozenset[str]) -> bool:
    """Whether *manifest*'s ``agentTools`` other than *free* can list once approved.

    False when the manifest does not name *name* or its block does not validate, or
    when what is left once the *free* tools are out states a namespace the app may not
    state or declares a ``strictSession`` tool (:func:`_rest_may_list`): the rules the
    listing applies (:func:`_collect`, :func:`_third_party_manifest`). Never raises.
    """
    from kiro_crew.apps.agent_tool_grants import manifest_block, tool_entry

    try:
        named = (
            manifest.get("name") if isinstance(manifest, dict) else getattr(manifest, "name", "")
        )
        if named != name:
            return False
        block = manifest_block(manifest)
        if not block.route or block.validate(name):
            return False
        rest = [t for t in block.tools if tool_entry(block.route, t) not in free]
        return _rest_may_list(name, replace(block, tools=rest))
    except Exception:  # noqa: BLE001 - an unreadable block offers nothing to approve
        logger.warning("an agentTools block is unreadable", exc_info=True)
        return False


class ToolApproval:
    """What app *name*'s ``agentTools`` need from the owner, for one record.

    The one answer every reader of the approval state takes: the app's page
    (``agent_tool_grants.agent_tools_grant_row``), what an install, update,
    re-registration or adoption counts as waiting (``manager_records._widening_entries``),
    the approval's audit (``manager_activation.enable_app``) and the registry install's
    off-loop step. Built by :func:`tool_approval`; each field is read once, on first use,
    so a caller with no held tool reads no provenance. :meth:`resolve` reads them all
    (off the loop, where a caller promised that).

    - ``third_party``: some of the app's tools list only once the owner approves them.
    - ``free``: the entries that list with no grant (an adopted record's ceiling).
    - ``approvable``: the entries that list once approved; empty when the rest of the
      block could never list, so none of it is offered or counted as waiting.
    - ``revoked``: the tool names the owner turned off, ``None`` when unreadable (then
      nothing is offered).
    """

    def __init__(self, name: str, manifest: Any, repository: str | None, live: bool) -> None:
        self.name = name
        self._manifest = manifest
        self._repository = repository
        self._live = live

    @functools.cached_property
    def _incoming(self) -> frozenset[str] | None:
        if self._repository is None:
            return None
        return incoming_ceiling(self.name, self._repository)

    @functools.cached_property
    def third_party(self) -> bool:
        return True if self._incoming is not None else is_third_party(self.name)

    @functools.cached_property
    def free(self) -> frozenset[str]:
        if self._incoming is not None:
            return self._incoming
        return ceiling_entries(self.name) if self.third_party else frozenset()

    @functools.cached_property
    def approvable(self) -> frozenset[str]:
        from kiro_crew.apps.agent_tool_grants import agent_tool_grant_entries

        if not self.third_party:
            return frozenset()
        manifest = self._manifest
        if self._live:
            # The installed record: what the listing reads of it, the host's no-follow
            # read, is what can list, so a file it refuses offers nothing either.
            try:
                manifest = _read_data_home_manifest(self.name)
            except Exception:  # noqa: BLE001 - an unreadable manifest offers nothing
                return frozenset()
        if not _held_block_lists(self.name, manifest, self.free):
            return frozenset()
        declared = agent_tool_grant_entries(manifest).get("agentTools", [])
        # A name the wheel reserves for another app never lists for this one
        # (:func:`third_party_tools`). Wheel data only: every first-party tool is in it,
        # and reading the installed apps here would re-enter the app row being built.
        taken = {t.name for t in shipped_tools() if t.app != self.name}
        return frozenset(
            e for e in declared if e not in self.free and e.partition("@")[0] not in taken
        )

    @functools.cached_property
    def revoked(self) -> frozenset[str] | None:
        from kiro_crew.apps import protected_app_state

        return protected_app_state.revoked_agent_tools_or_none(self.name)

    def offers(self, entry: str) -> bool:
        """Whether the page offers *entry* for approval (when it is not approved yet)."""
        off = self.revoked
        return off is not None and entry in self.approvable and entry.partition("@")[0] not in off

    def resolve(self) -> ToolApproval:
        """Read every field now, so a later reader reads no provenance."""
        if self.third_party:
            _ = (self.free, self.approvable, self.revoked)
        return self


def tool_approval(
    name: str, manifest: Any, *, repository: str | None = None, live: bool = False
) -> ToolApproval:
    """The :class:`ToolApproval` of *name*'s ``agentTools`` in *manifest*.

    With no *repository* it reads the live record. A writer passes the repository
    coordinate the record it writes will carry (``""`` for a local one), so what waits
    is computed for that record, never the one it replaces (:func:`incoming_ceiling`).
    ``live`` says *manifest* is the installed one (the page, its approval, the waiting
    note): what can be approved is then read from the app folder as the listing reads
    it, so the page offers nothing the listing would refuse.
    """
    return ToolApproval(name, manifest, repository, live)


def _third_party_namespace_allowed(name: str, namespace: str) -> bool:
    """Whether third-party app *name* may state *namespace*: its own, or its pinned one."""
    if not namespace or namespace == name.replace("-", "_"):
        return True
    return namespace == _pinned_namespace(name)


def _third_party_manifest(name: str, ceiling: frozenset[str] = frozenset()) -> AppManifest | None:
    """*name*'s data-home ``app.json`` when its block may list, else ``None``.

    A third-party block names tools in the app's own namespace only: a stated
    ``namespace`` keeps a former core tool's name for a first-party app, and no
    third-party app has one, but for a pinned name the namespace the wheel vouches
    for (:func:`_pinned_namespace`). A ``strictSession`` tool acts as the calling
    session, which stays first-party only, so a block that declares one lists nothing.
    The tools whose entry *ceiling* holds (an adopted record's, which list with no
    grant) are left out first, so these rules apply to the rest of the block only.
    """
    try:
        manifest = _read_data_home_manifest(name)
    except Exception:  # noqa: BLE001 - an unreadable manifest declares nothing
        logger.warning("app %s: manifest unreadable; agentTools ignored", name)
        return None
    block = manifest.agentTools
    errors = block.validate(name)
    if errors:
        # The whole block, before the ceiling is left out, as ``_held_block_lists`` reads it.
        logger.warning("third-party agentTools ignored: %s", "; ".join(errors))
        return None
    if ceiling:
        from kiro_crew.apps.agent_tool_grants import tool_entry

        rest = [t for t in block.tools if tool_entry(block.route, t) not in ceiling]
        block = replace(block, tools=rest)
        manifest = replace(manifest, agentTools=block)
    if not _rest_may_list(name, block):
        logger.warning(
            "third-party agentTools ignored: namespace %r or a strictSession tool (first party only)",
            block.namespace,
        )
        return None
    return manifest


def _third_party_names(installed: list[str]) -> list[str]:
    """The *installed* names whose tools list only once the owner approves them.

    An installed app that is not first party, not adopted and no shipped app's, and a
    pinned name whose record is adopted or released (:func:`_pinned_record_kind`), for
    the tools beyond its ceiling. Any other shipped name is not third party, so the
    first-party names, which read every built-in's install record, are read only when
    an unshipped name is asked; a pinned name reads its own record instead.
    """
    shipped = frozenset(_shipped_first_party_roots()) | {t.app for t in shipped_tools()}
    pinned = {n for n in shipped.intersection(installed) if _pinned_record_kind(n)}
    if not any(n not in shipped for n in installed):
        return [n for n in installed if n in pinned]
    trusted = _first_party_apps()
    return [n for n in installed if n in pinned or (n not in shipped and n not in trusted)]


def is_third_party(name: str) -> bool:
    """Whether some of installed app *name*'s tools list only once the owner approves them.

    All of a third-party app's; an adopted pinned app's beyond :func:`ceiling_entries`.
    """
    return bool(_third_party_names([name]))


def _approved_only(tools: Iterable[DeclaredTool]) -> list[DeclaredTool]:
    """The *tools* whose ``agentTools`` entry their app's approved set holds."""
    from kiro_crew.apps.agent_tool_grants import GRANT_FAMILY, tool_entry
    from kiro_crew.apps.manager import staged_app_grants

    by_app: dict[str, list[DeclaredTool]] = {}
    for tool in tools:
        by_app.setdefault(tool.app, []).append(tool)
    kept: list[DeclaredTool] = []
    for app, app_tools in by_app.items():
        entries = {tool_entry(t.route, t.decl): t for t in app_tools}
        approved = set(staged_app_grants(app, GRANT_FAMILY, lambda: list(entries)))
        kept.extend(t for entry, t in entries.items() if entry in approved)
    return kept


def third_party_tools() -> tuple[DeclaredTool, ...]:
    """The tools of the installed third-party apps that the owner approved, enabled or not.

    The declarations come from :func:`_listable_third_party_tools`; this keeps the ones
    the owner approved.
    """
    return tuple(_approved_only(_listable_third_party_tools()))


def held_tools() -> tuple[DeclaredTool, ...]:
    """The tools of installed third-party apps that wait for the owner's approval.

    A tool that would list once approved (:func:`_listable_third_party_tools`) whose
    current entry the app's approved set does not hold, and that the app's page offers
    for approval (:meth:`ToolApproval.offers`): what an update that adds or changes a
    tool leaves. A tool the owner turned off is not waiting, and an app whose turned-off
    list cannot be read offers none. Gateway only, as :func:`third_party_tools` is.
    """
    from kiro_crew.apps.agent_tool_grants import tool_entry

    listable = _listable_third_party_tools()
    approved = {(t.app, t.name) for t in _approved_only(listable)}
    rest = [t for t in listable if (t.app, t.name) not in approved]
    held: list[DeclaredTool] = []
    for app in sorted({t.app for t in rest}):
        approval = tool_approval(app, None, live=True)
        held.extend(
            t for t in rest if t.app == app and approval.offers(tool_entry(t.route, t.decl))
        )
    return tuple(held)


def _listable_third_party_tools() -> tuple[DeclaredTool, ...]:
    """The tools of the installed third-party apps that list once approved.

    A third-party app is an installed app that is not first party, not adopted and
    not under a shipped manifest's name, or a pinned app whose record is not the
    built-in's (:func:`_pinned_record_kind`); an adopted one's tools equal to its
    ceiling are left out, as they list with no grant. Its block is read from its data-home
    ``app.json``. A tool lists only when the app's approved ``agentTools`` set holds
    the tool's current entry (``apps/agent_tool_grants.py``), so a new or changed
    declaration lists nothing until the owner approves it: :func:`third_party_tools`
    keeps those, :func:`held_tools` the rest. A name a first-party app declares,
    installed or shipped, stays the first-party app's (a shipped name is the same
    app's own for its released record), and a name two third-party apps declare is
    neither's.

    The approved set lives in a store the session sandbox masks, so both readers
    answer in the gateway only; inside a sandbox they find no approval
    (``mcp_tools/catalog/app_tools.py`` asks the gateway instead).
    """
    global _third_party_cache
    from kiro_crew.apps.manager import apps_dir

    rows = _fingerprint(str(apps_dir()))
    if not rows:
        return ()
    names = _third_party_names([row[0] for row in rows[1:]])
    # The record decides, not app.json, so it is in the key.
    adopted = tuple(n for n in names if _pinned_record_kind(n) == _ADOPTED)
    # Only the declarations are cached. The approval filter runs on every lookup: a
    # lookup inside an update's swap or an install's record write is granted nothing,
    # and a cached empty answer would outlive that window under an unchanged key.
    key = (rows, tuple(names), adopted)
    with _cache_lock:
        cached = (
            _third_party_cache[1] if _third_party_cache and _third_party_cache[0] == key else None
        )
    if cached is None:
        # A name the deny universe holds is its app's: another app never gets it, while
        # a pinned app's own record may (it is that app, held to approval here).
        universe = {t.name: t.app for t in shipped_tools()}
        listed = {t.name for t in declared_tools()}
        found = [
            t
            for t in _collect(
                names,
                # The ceiling of a name the key classified as adopted, from wheel data
                # alone: the record is read once per scan, for the key.
                read=lambda n: _third_party_manifest(
                    n, frozenset(_entry_of(t) for t in _ceiling(n)) if n in adopted else frozenset()
                ),
                reserved=universe,
            )
            if t.name not in listed
        ]
        cached = tuple(replace(t, third_party=True) for t in found)
        with _cache_lock:
            _third_party_cache = (key, cached)
    return cached


def tool_row(tool: DeclaredTool) -> dict[str, Any]:
    """*tool* as the gateway's listing route answers it: the app, the route, and the
    declaration in its manifest form, so :func:`tool_from_row` parses it again."""
    decl = tool.decl
    raw: dict[str, Any] = {
        "name": decl.name,
        "description": decl.description,
        "inputSchema": copy.deepcopy(decl.input_schema),
        "maxResultChars": decl.max_result_chars,
        "strictSession": decl.strict_session,
        "timeoutSeconds": decl.timeout_seconds,
        "result": decl.result,
    }
    if decl.title:
        raw["title"] = decl.title
    return {"app": tool.app, "route": tool.route, "tool": raw}


def tool_from_row(row: Any) -> DeclaredTool | None:
    """The third-party tool a listing row names, checked as a manifest block is; else ``None``."""
    if not isinstance(row, dict) or not isinstance(row.get("app"), str):
        return None
    raw: dict[str, Any] = {"route": row.get("route"), "tools": [row.get("tool")]}
    block = AgentToolsConfig.from_value(raw)
    if block.validate(row["app"]):
        # A pinned app's released record names its tools in the namespace the wheel
        # vouches for, read here from the wheel, never from the row.
        namespace = _pinned_namespace(row["app"])
        if namespace:
            block = AgentToolsConfig.from_value({**raw, "namespace": namespace})
    if block.validate(row["app"]) or len(block.tools) != 1 or block.tools[0].strict_session:
        return None
    return DeclaredTool(app=row["app"], route=block.route, decl=block.tools[0], third_party=True)


def declared_tool(name: str) -> DeclaredTool | None:
    """The tool called *name* that a first-party app declares or the owner approved, or ``None``.

    The gateway's reader: a third-party tool is looked up only when no first-party one
    has the name, and only this process can read the owner's approvals.
    """
    for tool in declared_tools():
        if tool.name == name:
            return tool
    for tool in third_party_tools():
        if tool.name == name:
            return tool
    return None


def build_tool_schema(tool: DeclaredTool) -> ToolSchema:
    """The field-engine schema of *tool*: the same checks a core tool's arguments get.

    String arguments are sanitized and bounded (``maxLength``, else
    :data:`MAX_STRING_ARGUMENT_CHARS`) and an ``enum`` is enforced; numbers and
    integers reject a bool and honour ``minimum`` / ``maximum``; an array checks its
    item type (an integer item rejects a bool too), item length and ``maxItems``, else
    :data:`MAX_ARRAY_ITEMS`. An argument the schema does not declare is refused, as for
    every core tool.
    """
    from kiro_crew.validation_parts.field_engine import FieldSpec, ToolSchema, ValidationError

    schema = tool.decl.input_schema
    required = set(schema.get("required", ()))
    specs: list[FieldSpec] = []
    int_arrays: list[str] = []
    for arg, prop in schema.get("properties", {}).items():
        kind = prop["type"]
        if kind == "string":
            enum = prop.get("enum")
            specs.append(
                FieldSpec(
                    arg,
                    str,
                    required=arg in required,
                    max_len=prop.get("maxLength", MAX_STRING_ARGUMENT_CHARS),
                    allowed=frozenset(enum) if enum else None,
                )
            )
        elif kind in ("integer", "number"):
            specs.append(
                FieldSpec(
                    arg,
                    int if kind == "integer" else (int, float),
                    required=arg in required,
                    min_val=prop.get("minimum"),
                    max_val=prop.get("maximum"),
                )
            )
        elif kind == "boolean":
            specs.append(FieldSpec(arg, bool, required=arg in required))
        else:
            items = prop["items"]
            item_is_str = items["type"] == "string"
            if not item_is_str:
                int_arrays.append(arg)
            specs.append(
                FieldSpec(
                    arg,
                    list,
                    required=arg in required,
                    item_type=str if item_is_str else int,
                    item_max_len=(
                        items.get("maxLength", MAX_STRING_ARGUMENT_CHARS) if item_is_str else 0
                    ),
                    max_items=prop.get("maxItems", MAX_ARRAY_ITEMS),
                )
            )

    def _no_bool_items(cleaned: dict[str, Any]) -> None:
        # The field engine checks an item with ``isinstance(item, int)``, which a bool
        # passes; a top-level integer refuses one, and so does an integer item here.
        for arg in int_arrays:
            for i, item in enumerate(cleaned.get(arg) or ()):
                if isinstance(item, bool):
                    raise ValidationError(arg, f"item[{i}]: expected int, got bool")

    return ToolSchema(
        tool_name=tool.name,
        fields=specs,
        custom_validator=_no_bool_items if int_arrays else None,
    )
