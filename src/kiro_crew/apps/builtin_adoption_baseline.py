"""What a deleted wheel copy gave E9 and the limits only a wheel copy supplies.

While a pinned app's wheel copy ships, ``register_builtin_apps`` rewrites the
builtin-owned record from it at every start: the record's ``app.json`` copy, and an
approved set of everything that copy declares (``manager.builtin_approved_grants``) but
an unattended or pods grant and a ``hostData`` or ``api`` entry only the owner approves,
which keep only the owner's stored approval.
E9 (``builtin_adoption_checks.permission_refusal``) and the swap (``update_app``
under an adoption) compare the pinned tree with that record. A release that deletes
the copy ends the rewrite, so a host that never adopted keeps whatever its last
booted release wrote, which can be an older, narrower copy. The release that deletes
a copy therefore freezes the copy's E9 input into its pin row
(``builtin_adoption_pins.DELETED_COPY_KEY``, printed by
``scripts/adoption_pin.py freeze``), and with no wheel copy both comparisons read
that instead of the record: the host adopts exactly as one that booted the last
release with the copy and then upgraded.

Some core limits read their input from the wheel copy alone (app-kit-platform.md § 33,
rows 1 to 4, 6 and 9): the stdio server ceiling and the own-server grant (the copy's
``mcpServers`` and its agents' names), the ``agentTools`` ceiling and the
``app-own-tools`` gate row (its ``agentTools``), the built-in host grants (its
``host_grants`` data), and the built-in leg of the credential masks and agent read-only
directories. The same freeze carries each of those inputs
(:data:`builtin_adoption_pins.DELETED_COPY_LIMIT_KEYS`), and with no wheel copy each
reader reads it from the row (``builtin_adoption_pins.frozen_limit_input``), so every
limit answers as the last shipped copy made it answer, and nothing past it.

A copy may also ship an ``agent_placeholders`` module computing agent-template names
beyond the host set, which a tree adopted at an earlier pin can still name. The freeze
carries the module's ``HOST_SPELLINGS`` table, each of those names spelled in host
placeholders alone (``builtin_adoption_pins.PLACEHOLDER_SPELLINGS_KEY``), and with no
wheel copy :func:`no_copy_placeholder_values` renders them for a record adopted under pin
trust, so its agents keep registering.

Of the seams a copy's ``seams`` module registers, one is data rather than code: the worker
slot mode its page creates throwaway slots under. The freeze carries it
(``builtin_adoption_pins.WORKER_SLOT_MODES_KEY``, read by
:func:`copy_worker_slot_modes`), and with no wheel copy the seam registry registers it
from the row, so a host whose adopted page still sends that mode keeps creating its
worker slots. A provider seam is code and is never frozen.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § Former built-in
adoption, "A pin row with no wheel copy".
"""

from __future__ import annotations

import ast
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.apps.builtin_adoption_pins import (
    HOST_GRANTS_KEY,
    PLACEHOLDER_RE,
    PLACEHOLDER_SPELLINGS_KEY,
    SPELLING_SEGMENT_SEP,
    WORKER_SLOT_MODES_KEY,
    AdoptionPin,
    adoption_pin,
    frozen_limit_input,
    placeholder_spellings_error,
    worker_slot_modes_error,
)
from kiro_crew.apps.seams import BUILTIN_SEAMS_MODULE

#: The frozen input of the gate's agent-to-app map: the names the copy's agents declare.
AGENT_NAMES_KEY = "agentNames"
#: A built-in's own agent-template placeholder module, the one
#: ``bridges_agents._placeholder_values`` imports, and the table in it that the freeze reads.
PLACEHOLDERS_MODULE = "agent_placeholders.py"
HOST_SPELLINGS = "HOST_SPELLINGS"
#: The ``seams`` call a copy registers its worker slot mode with, which the freeze reads.
WORKER_SLOT_MODE_CALL = "register_worker_slot_mode"


@dataclass(frozen=True)
class GrantBaseline:
    """The replaced side of E9 and of the adoption swap, in place of the record's copy.

    ``permissions`` is the parsed ``permissions`` the direct checks read (each on/off
    flag E9 holds to the copy, session control and ``chatLaunch``);
    ``grants`` is ``point_grants.grant_source`` of the same copy; ``approved`` is the
    approved set the held-back check starts from. On the record path each is what the
    record holds, None where it holds nothing (no readable copy, no stored set).
    ``owner_held_api`` is the frozen copy's ``api`` entries only the owner approves
    (``builtin_host_grants.frozen_owner_held_api_entries``), which both checks carry held.
    """

    permissions: Any
    grants: dict[str, list[str]] | None
    approved: dict[str, list[str]] | None
    owner_held_api: frozenset[str] = frozenset()


def freeze_grant_inputs(app_json: dict[str, Any]) -> dict[str, Any]:
    """E9's half of a ``deletedCopy`` object, from a wheel copy's raw ``app.json``.

    Derived through the readers E9 and ``register_builtin_apps`` run, never by naming
    keys: the copy's own ``permissions`` object verbatim, and every grant family
    ``grant_source`` reads from the copy that declares an entry, so a family
    registered later is carried with no change here. A family left out declared
    nothing, which is how :func:`deleted_copy_baseline` reads it.
    """
    from kiro_crew.apps.point_grants import grant_source

    permissions = app_json.get("permissions")
    grants = grant_source(app_json) or {}
    return {
        "permissions": permissions if isinstance(permissions, dict) else {},
        "grants": {family: list(entries) for family, entries in grants.items() if entries},
    }


def freeze_deleted_copy(copy_root: Path) -> dict[str, Any]:
    """The ``deletedCopy`` object of the wheel copy whose package directory is *copy_root*.

    :func:`freeze_grant_inputs` of its ``app.json``, and the input of each limit only a
    wheel copy supplies, read by that limit's own reader and carried only when the copy
    declares one, so a copy that supplied none adds nothing to the row:

    - ``mcpServers``: the parsed manifest's servers, the ceiling of E10 and of the
      own-server grant (``builtin_adoption_mcp.carried_server``);
    - ``agentTools``: the parsed block, the ceiling and deny universe of
      ``app_agent_tools``;
    - :data:`AGENT_NAMES_KEY`: the names its agent files declare as the gate's
      agent-to-app map reads them (``execution.declared_agent_names``). The map names an
      adopted app's agents only beside a server it keeps or a tool its copy declares
      (``builtin_adoption_gate._publish``), so a copy with neither freezes no names;
    - ``credentialMasks`` and ``agentReadOnlyDirs``: the built-in leg's entries for the
      package (``credential_masks.builtin_package_entries``, which takes the app's name
      from the directory, as that leg does);
    - ``hostGrants``: the ``host_grants`` module's ``HOST_GRANTS``, the fields it set
      (``builtin_host_grants.freeze_copy_host_grants``), which that seam reads once the
      copy is gone;
    - ``placeholderSpellings``: the ``agent_placeholders`` module's spellings
      (:func:`host_spellings`), no limit but what an adopted tree's agents may still name;
    - ``workerSlotModes``: the worker slot mode the ``seams`` module registers
      (:func:`copy_worker_slot_modes`), the one built-in seam a row can carry.

    *copy_root* is made absolute once, here, so every reader reads the same directory
    whatever the working directory; only the agent reader then resolves it, as
    ``builtin_app_agents`` resolves a shipped root before its containment check.
    """
    from kiro_crew.apps import agent_readonly_dirs, credential_masks
    from kiro_crew.apps.builtin_host_grants import freeze_copy_host_grants
    from kiro_crew.apps.execution import declared_agent_names
    from kiro_crew.apps.manifest import AppManifest
    from kiro_crew.user_json import loads_user_json

    package = copy_root.absolute()
    root = package.resolve()
    raw = loads_user_json((package / "app.json").read_text(encoding="utf-8"))
    manifest = AppManifest.from_dict(raw)
    frozen = freeze_grant_inputs(raw)
    servers = dict(manifest.mcpServers)
    named = bool(servers or manifest.agentTools.tools)
    inputs: dict[str, Any] = {
        "mcpServers": servers,
        AGENT_NAMES_KEY: declared_agent_names(root, raw) if named else [],
        "agentTools": manifest.agentTools.to_dict(),
    }
    for kind in (credential_masks.CREDENTIAL_MASKS, agent_readonly_dirs.KIND):
        inputs[kind.key] = list(credential_masks.builtin_package_entries(package, kind))
    inputs[HOST_GRANTS_KEY] = freeze_copy_host_grants(package, raw.get("name"))
    inputs[PLACEHOLDER_SPELLINGS_KEY] = host_spellings(package)
    inputs[WORKER_SLOT_MODES_KEY] = copy_worker_slot_modes(package, raw.get("name"))
    frozen.update({key: value for key, value in inputs.items() if value})
    return frozen


def copy_worker_slot_modes(copy_root: Path, name: Any) -> list[str]:
    """The worker slot modes the copy's ``seams`` module registers, or ``[]``.

    Read from the source and never imported, as :func:`host_spellings` reads its table:
    each :data:`WORKER_SLOT_MODE_CALL` call's one argument is a string literal or a name
    the module binds to one at its top level. A call this cannot resolve, or a mode that
    is not the copy's own manifest *name* (``builtin_adoption_pins.worker_slot_modes_error``),
    raises, so a copy whose mode a pin row could not carry is never frozen without it.
    The provider seams the module may also register are code, and are not read here.
    """
    path = copy_root / f"{BUILTIN_SEAMS_MODULE}.py"
    if not path.is_file():
        return []
    tree = ast.parse(path.read_text(encoding="utf-8"))
    bound: dict[str, str] = {}
    for stmt in tree.body:
        if not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            continue
        value = stmt.value.value if isinstance(stmt.value, ast.Constant) else None
        targets = list(stmt.targets) if isinstance(stmt, ast.Assign) else [stmt.target]
        for target in targets:
            if isinstance(target, ast.Name) and isinstance(value, str):
                bound[target.id] = value
    modes: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if called != WORKER_SLOT_MODE_CALL:
            continue
        arg = node.args[0] if len(node.args) == 1 and not node.keywords else None
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            mode = arg.value
        elif isinstance(arg, ast.Name) and arg.id in bound:
            mode = bound[arg.id]
        else:
            raise ValueError(f"{path}:{node.lineno}: a worker slot mode this cannot resolve")
        if mode not in modes:
            modes.append(mode)
    if modes:
        error = worker_slot_modes_error(modes, name)
        if error:
            raise ValueError(f"{path}: {WORKER_SLOT_MODE_CALL}: {error}")
    return modes


def host_spellings(copy_root: Path) -> dict[str, str]:
    """The :data:`HOST_SPELLINGS` table of the copy's :data:`PLACEHOLDERS_MODULE`, or ``{}``.

    Read from the source and never imported: ``adoption_pin.py`` freezes a copy written
    out of git history, which cannot be imported. A module with no literal table, or one
    ``builtin_adoption_pins.placeholder_spellings_error`` refuses, raises, so a copy whose
    names a pin row could not render is never frozen without them. That the table says
    what ``placeholder_values()`` computes is the copy's own test's to pin.
    """
    path = copy_root / PLACEHOLDERS_MODULE
    if not path.is_file():
        return {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        targets: list[ast.expr] = (
            list(node.targets) if isinstance(node, ast.Assign) else [node.target]
        )
        if not any(
            isinstance(target, ast.Name) and target.id == HOST_SPELLINGS for target in targets
        ):
            continue
        table = ast.literal_eval(node.value)
        error = placeholder_spellings_error(table)
        if error:
            raise ValueError(f"{path}: {HOST_SPELLINGS}: {error}")
        return dict(table)
    raise ValueError(f"{path} has no literal {HOST_SPELLINGS} table")


def render_spelling(spelling: str, host: dict[str, str]) -> str | None:
    """*spelling* with each host placeholder replaced from *host*, or None when one is missing.

    The relative segments are joined with this host's separator, so a spelled path
    renders exactly as the module that computed it wrote it.
    """
    rendered: list[str] = []
    end = 0
    for match in PLACEHOLDER_RE.finditer(spelling):
        value = host.get(match.group(0))
        if value is None:
            return None
        rendered += [spelling[end : match.start()].replace(SPELLING_SEGMENT_SEP, os.sep), value]
        end = match.end()
    rendered.append(spelling[end:].replace(SPELLING_SEGMENT_SEP, os.sep))
    return "".join(rendered)


def deleted_copy_baseline(
    document: dict[str, Any], owner_approved: dict[str, list[str]] | None = None
) -> GrantBaseline:
    """The baseline a ``deletedCopy`` object stands for: the record its copy registered.

    ``permissions`` parses as a record copy's does, and ``approved`` is what
    ``register_builtin_apps`` stores from that copy at a start that read
    *owner_approved*, the record's stored set, so the adoption ends with the grants the
    wheel-rewrite path would have carried, no more. An unattended or pods grant, and a
    ``hostData`` entry only the owner approves, keeps the owner's stored approval; with
    none stored (``None`` included) it is held, and the owner approves it on the adopted
    app's page. So does an ``api`` entry the copy's frozen ``host_grants`` row holds for
    its owner (``builtin_host_grants.frozen_owner_held_api_entries``).
    """
    from kiro_crew.apps.builtin_host_grants import frozen_owner_held_api_entries
    from kiro_crew.apps.manager import builtin_approved_grants
    from kiro_crew.apps.manifest import Permissions

    raw_permissions = document.get("permissions")
    grants = {family: list(entries) for family, entries in document.get("grants", {}).items()}
    held_api = frozen_owner_held_api_entries(document.get(HOST_GRANTS_KEY))
    return GrantBaseline(
        permissions=(
            Permissions.from_dict(raw_permissions)
            if isinstance(raw_permissions, dict)
            else Permissions()
        ),
        grants=grants,
        approved=builtin_approved_grants(grants, owner_approved, held_api),
        owner_held_api=held_api,
    )


def wheel_copy_ships(name: str) -> bool:
    """Whether this wheel still ships a built-in copy named *name*."""
    from kiro_crew.apps.execution import _shipped_builtin_apps

    return any(shipped == name for _root, shipped in _shipped_builtin_apps())


def no_copy_limit_input(pin: AdoptionPin | None, key: str) -> Any:
    """``builtin_adoption_pins.frozen_limit_input`` once *pin*'s wheel copy is gone.

    None while the copy ships: its reader reads the copy then, and a frozen value
    beside it is never read. Blocking only for a row that carries one: it scans the wheel.
    """
    if pin is None or not pin.deleted_copy or wheel_copy_ships(pin.name):
        return None
    return frozen_limit_input(pin, key)


def no_copy_baseline(pin: AdoptionPin) -> GrantBaseline | None:
    """*pin*'s frozen copy once the wheel copy is gone; None while the copy ships.

    While the copy ships, the record ``register_builtin_apps`` rewrites from it is
    the baseline and a ``deletedCopy`` on the row is never read. A row with neither
    vouches for nothing: its baseline is empty, so any grant the pinned tree
    declares is held back (``permission_widening``). The record's stored set is read
    from the protected store by the reader a start reads it with
    (``manager._read_approved_grants``, which fails closed to an empty set), never from
    the app's tree or the row. Blocking: it scans the wheel.
    """
    if wheel_copy_ships(pin.name):
        return None
    from kiro_crew.apps.manager import _read_approved_grants

    document = json.loads(pin.deleted_copy) if pin.deleted_copy else {}
    return deleted_copy_baseline(document, _read_approved_grants(pin.name))


def no_copy_placeholder_values(
    name: str, names: frozenset[str], host: dict[str, str]
) -> dict[str, str]:
    """What *name*'s deleted copy's ``agent_placeholders`` gave for *names*, from its pin row.

    Only once the wheel copy is gone (:func:`no_copy_limit_input`) and only for a record
    adopted under pin trust (``builtin_adoption_gate.adopted_under_pin_trust``): each of
    *names* the row's frozen spellings spell, rendered through *host*, the host values
    the gateway computed for this render. Anything else, and a name whose spelling needs
    a host value *host* lacks, is left out, so the template naming it stays unregistered.
    """
    spellings = no_copy_limit_input(adoption_pin(name), PLACEHOLDER_SPELLINGS_KEY)
    spelled = names & frozenset(spellings) if isinstance(spellings, dict) else frozenset()
    if not spelled:
        return {}
    from kiro_crew.apps.builtin_adoption_gate import adopted_under_pin_trust

    if not adopted_under_pin_trust(name):
        return {}
    values: dict[str, str] = {}
    for key in sorted(spelled):
        rendered = render_spelling(spellings[key], host)
        if rendered is not None:
            values[key] = rendered
    return values
