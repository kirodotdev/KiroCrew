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
  drifted declaration lists nothing, and narrower (fewer tools) is accepted. Once a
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


def _read_data_home_manifest(name: str) -> AppManifest:
    """Read the app manifest without following links."""
    from kiro_crew import hooks
    from kiro_crew.apps.manager import app_dir
    from kiro_crew.user_json import loads_user_json

    root = app_dir(name)
    raw = hooks.safe_read_file_bytes_nolink(str(root / "app.json"), str(root))
    if raw is None:
        raise ValueError("app.json is unreadable")
    data = loads_user_json(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"app.json must be a JSON object, got {type(data).__name__}")
    return AppManifest.from_dict(data)


def _adopted_manifest(name: str) -> AppManifest | None:
    """The adopted record's own ``app.json``; its tools are held to the wheel copy's."""
    try:
        return _read_data_home_manifest(name)
    except Exception:  # noqa: BLE001 - an unreadable manifest declares nothing
        logger.warning("app %s: adopted manifest unreadable; agentTools ignored", name)
        return None


def _within_wheel_copy(name: str, tools: list[DeclaredTool]) -> list[DeclaredTool]:
    """The *tools* of *name* that equal a declaration of its wheel copy, route included.

    The copy's as :func:`shipped_tools` reads it: the shipped block, or the one the pin
    row froze once a release deleted the copy.
    """
    ceiling = [t for t in shipped_tools() if t.app == name]
    kept = [t for t in tools if t in ceiling]
    if len(kept) != len(tools):
        beyond = sorted(t.name for t in tools if t not in ceiling)
        logger.warning("app %s: agentTools beyond the wheel copy's ignored: %s", name, beyond)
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
        logger.warning("app %s: shipped manifest unreadable; agentTools ignored", name)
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


def _third_party_manifest(name: str) -> AppManifest | None:
    """*name*'s data-home ``app.json`` when its block may list, else ``None``.

    A third-party block names tools in the app's own namespace only: a stated
    ``namespace`` keeps a former core tool's name for a first-party app, and no
    third-party app has one. A ``strictSession`` tool acts as the calling session,
    which stays first-party only, so a block that declares one lists nothing.
    """
    try:
        manifest = _read_data_home_manifest(name)
    except Exception:  # noqa: BLE001 - an unreadable manifest declares nothing
        logger.warning("app %s: manifest unreadable; agentTools ignored", name)
        return None
    block = manifest.agentTools
    if block.namespace and block.namespace != name.replace("-", "_"):
        logger.warning("app %s: agentTools namespace %r ignored", name, block.namespace)
        return None
    if any(tool.strict_session for tool in block.tools):
        logger.warning("app %s: strictSession agentTools are first-party only", name)
        return None
    return manifest


def _third_party_names(installed: list[str]) -> list[str]:
    """The *installed* names that are not first party, not adopted, and no shipped app's.

    A shipped app's name is never third party, so the first-party names, which read
    every built-in's install record, are read only when some other name is asked.
    """
    # Adopted candidates come from shipped_tools(), so shipped names already exclude them.
    # Its apps add a deleted copy's pin-frozen name; it reads no record, so no get_app.
    shipped = frozenset(_shipped_first_party_roots()) | {t.app for t in shipped_tools()}
    rest = [n for n in installed if n not in shipped]
    if not rest:
        return []
    trusted = _first_party_apps()
    return [n for n in rest if n not in trusted]


def is_third_party(name: str) -> bool:
    """Whether installed app *name* is third party, so its tools list only once approved."""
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

    A third-party app is an installed app that is not first party, not adopted and
    not under a shipped manifest's name. Its block is read from its data-home
    ``app.json``, and a tool is kept only when the app's approved ``agentTools`` set
    holds the tool's current entry (``apps/agent_tool_grants.py``), so a new or changed
    declaration lists nothing until the owner approves it. A name a first-party app
    declares, installed or shipped, stays the first-party app's, and a name two
    third-party apps declare is neither's.

    The approved set lives in a store the session sandbox masks, so this reader
    answers in the gateway only; inside a sandbox it finds no approval and lists
    nothing (``mcp_tools/catalog/app_tools.py`` asks the gateway instead).
    """
    global _third_party_cache
    from kiro_crew.apps.manager import apps_dir

    rows = _fingerprint(str(apps_dir()))
    if not rows:
        return ()
    names = _third_party_names([row[0] for row in rows[1:]])
    # Only the declarations are cached. The approval filter runs on every lookup: a
    # lookup inside an update's swap or an install's record write is granted nothing,
    # and a cached empty answer would outlive that window under an unchanged key.
    key = (rows, tuple(names))
    with _cache_lock:
        cached = (
            _third_party_cache[1] if _third_party_cache and _third_party_cache[0] == key else None
        )
    if cached is None:
        first_party = {t.name for t in shipped_tools()} | {t.name for t in declared_tools()}
        found = [
            t for t in _collect(names, read=_third_party_manifest) if t.name not in first_party
        ]
        cached = tuple(replace(t, third_party=True) for t in found)
        with _cache_lock:
            _third_party_cache = (key, cached)
    return tuple(_approved_only(cached))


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
    block = AgentToolsConfig.from_value({"route": row.get("route"), "tools": [row.get("tool")]})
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
