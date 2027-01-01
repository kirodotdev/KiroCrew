"""In-place capability edits for a MATE-owned config -- no fork, no lineage.

A crewmate's ``mates/agents/<id>.json`` is a severed copy with no live parent, so
the fork path of :mod:`kiro_crew.agent_capabilities` (a ``crew-<hex>`` draft,
lineage, parent-drift checks) does not apply; it would also drag the file back
into ``~/.kiro/agents/``. An edit here is a read-modify-write of that file: apply
the operations, pin ``name``, govern, write in place, behind one optimistic lock
(``stale_revision``) against two tabs. ``CapabilityService`` routes a mate
binding here.

Blocking IO throughout; callers run it off the event loop.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import stat
from pathlib import Path
from typing import Any, Callable

from kiro_crew import agent_state
from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import mate_agents_dir
from kiro_crew.mate_config import has_mate_config, mate_config_path

logger = logging.getLogger(__name__)

SECTIONS = agent_state.CAPABILITY_SECTIONS

#: A file field a Bot edit can take out that is not a capability row: the file's
#: own ``toolsSettings`` (from an add or the upgrade move), one tool's entry per ``remove``.
TOOLS_SETTINGS = "toolsSettings"

#: How often the fence compares a path with the Bot's own name. A save can land between
#: the two looks of one comparison and make one file look like two.
_IDENTITY_LOOKS = 3


def skill_catalog(member: str, catalog: Callable[[str], dict[str, str]]) -> dict[str, str]:
    """The skill catalog for *member*'s in-place path: *catalog* over its project dir.

    *catalog* is ``CapabilityService._catalog``, which takes the resolved project
    directory (``""`` when the binding has none).
    """
    from kiro_crew.config.loader import default_project_dir

    binding = KiroCrewConfig.load().agents.get(member)
    project = default_project_dir(binding.workspace) if binding else ""
    return catalog(str(Path(project).resolve()) if project else "")


def owns_mate_file(member: str, kiro_agent: object) -> bool:
    """Whether a binding of *member* to *kiro_agent* resolves to its own mate file.

    True when ``kiro_agent`` equals the member id AND an owned
    ``mates/agents/<id>.json`` exists for it. Names alone do not decide it: a
    crewmate whose id equals a user-level agent name stays on that shared
    template with no mate file of its own. Stats one file; callers run it off
    the event loop.
    """
    return bool(kiro_agent) and kiro_agent == member and has_mate_config(member)


def binding_is_mate(member: str) -> bool:
    """Whether *member*'s binding resolves to an owned ``mates/agents/<id>.json``.

    The predicate that routes an edit to the in-place path (:func:`owns_mate_file`
    over the member's stored binding). A member still on a shared template
    (``kiro_agent`` != id, or no owned file) takes the ordinary fork path.
    """
    try:
        binding = KiroCrewConfig.load().agents.get(member)
    except Exception:
        logger.debug("config unreadable deciding bot-ness of %r", member, exc_info=True)
        return False
    if binding is None:
        return False
    return owns_mate_file(member, getattr(binding, "kiro_agent", ""))


def _digest(spec: Any) -> str:
    return hashlib.sha256(
        json.dumps(spec, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _revision(spec: Any) -> str:
    """Optimistic-lock token over the owned file's current bytes.

    Not a fork-path ``revision`` (there is no intent/parent to fold in): just a
    digest of the spec on disk, so a save computed against a stale view is
    refused (``stale_revision``) when another writer changed the file first.
    """
    return _digest(spec)


def _names_another_file(own: Path) -> Callable[[Path], bool]:
    """Whether a path is not the file at *own*: the reader's fence for a Bot's own file.

    The reader follows a link at the name and asks this about where it led, then about
    the path of the file it opened. The answer is the file's identity, never its spelling:
    one folder can hold two names that differ only in case. A link at the name is refused,
    so one put there after the checks in :func:`_load_spec` is never read as this Bot's
    file. A name that is gone raises ``OSError``, which the reader takes as a failed read.
    """
    replaced = own.parent.resolve() / f"{own.name} (deleted)"

    def other(path: Path) -> bool:
        if path == replaced:
            # Linux marks the name of a file that was replaced after it was opened. A file
            # that really has the marked name is another file.
            return os.path.lexists(replaced)
        for _ in range(_IDENTITY_LOOKS):
            at_name = os.lstat(own)
            if not stat.S_ISREG(at_name.st_mode):
                return True
            if os.path.samestat(at_name, os.stat(path)):
                return False
        return True

    return other


def _load_spec(member: str, *, unread: list[Path] | None = None) -> tuple[Any, dict]:
    """Read the owned mate spec; refuse a path that escapes the mate dir.

    The file that is read is the one at the Bot's own name, never one a link there leads
    to (:func:`_names_another_file`). *unread*, when given, gets the path when the refusal
    came from a disk that failed the read rather than from a file that was refused.
    """
    from kiro_crew.agent import _read_spec_capped, _spec_path_shape_refusal
    from kiro_crew.agent_capabilities import CapabilityError

    root = mate_agents_dir()
    path = mate_config_path(member)
    try:
        refusal = _spec_path_shape_refusal(path, root)
        fence = _names_another_file(path)
    except (OSError, RuntimeError) as exc:
        if unread is not None and isinstance(exc, OSError):
            unread.append(path)
        raise CapabilityError("invalid_spec") from None
    if refusal is not None:
        raise CapabilityError("invalid_spec")
    spec = _read_spec_capped(path, fence=fence, unread=unread)
    if not isinstance(spec, dict):
        raise CapabilityError("invalid_spec")
    if "systemPrompt" in spec:
        # kiro-cli's other spelling of ``prompt``, which the Bot's worker reads
        # (``prompt`` wins). The rows show and edit that one value, so a saved
        # edit or Remove writes it as ``prompt`` and leaves no second copy behind.
        # A value that is not text is left as written, as the rows read it before.
        from kiro_crew.agent_sdk import agent_specs

        prompt = agent_specs.spec_prompt(spec)
        if prompt is None or isinstance(prompt, str):
            del spec["systemPrompt"]
            if prompt is not None:
                spec["prompt"] = prompt
    return path, spec


def _listed_skills(spec: dict) -> list[str]:
    """The names in *spec*'s own top-level ``skills`` list, in file order.

    An add copies an agent's ``skills`` list into the file as it is, so an entry
    can outlive the agent that listed it. These entries are not rows of
    ``agent_capabilities._rows`` (which reads skills from ``resources``).
    """
    value = spec.get("skills")
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _drop_listed_skills(spec: dict, operations: list[dict]) -> dict:
    """*spec* without the ``skills`` list entries a ``skills`` remove names. In place.

    A skill Remove takes the displayed skill off the crewmate: its catalog row
    (``_apply_operations``) AND the same name in the file's own ``skills`` list.
    Only the named entries leave; every other listed skill stays.
    """
    names = {
        op["id"] for op in operations if op["section"] == "skills" and op["action"] == "remove"
    }
    if not names or not isinstance(spec.get("skills"), list):
        return spec
    kept = [v for v in spec["skills"] if not (isinstance(v, str) and v in names)]
    if kept:
        spec["skills"] = kept
    else:
        spec.pop("skills")
    return spec


def _tools_settings(spec: dict) -> dict:
    """*spec*'s ``toolsSettings`` object; ``{}`` when it has none or holds another type."""
    settings = spec.get(TOOLS_SETTINGS)
    return settings if isinstance(settings, dict) else {}


def _drop_tools_settings(spec: dict, operations: list[dict]) -> dict:
    """*spec* without the ``toolsSettings`` entries a ``toolsSettings`` remove names. In place.

    An add or the upgrade move writes ``toolsSettings`` into the file a tool's entry
    at a time, so a remove takes one tool's entry out whole, its limits and grants
    alike: the worker's next session carries none of it, for ``shell`` no
    ``deniedCommands`` and so no ``spec-unjudged-denies`` hold. Only ``remove``:
    nothing sets one here.
    """
    from kiro_crew.agent_capabilities import CapabilityError

    ops = [op for op in operations if op["section"] == TOOLS_SETTINGS]
    if any(op["action"] != "remove" for op in ops):
        raise CapabilityError("invalid_operation", 400)
    settings = _tools_settings(spec)
    if not ops or not settings:
        return spec
    for op in ops:
        settings.pop(op["id"], None)
    if not settings:
        spec.pop(TOOLS_SETTINGS)
    return spec


def _gateway_settings(section: str, key: str, value: Any, stored: dict) -> Any:
    """The gateway's live entry for a server the file lacks, shown masked as *value*.

    Never a value from the request; ``409 entry_changed`` if it differs from *value*.
    """
    from kiro_crew.agent_capabilities import CapabilityError
    from kiro_crew.dashboard.handlers.member_capability_catalog import (
        gateway_transport_behind,
        masks_settings,
    )

    if section != "mcpServers" or key in stored or not masks_settings(value):
        raise CapabilityError("redacted_value_not_writable", 400)
    live = gateway_transport_behind(key, value)
    if live is None:
        raise CapabilityError("entry_changed")
    return live


def _apply_operations(
    rows: dict[str, dict], operations: list[dict], catalog: dict[str, str]
) -> None:
    """Apply the editor's operations to section *rows* IN PLACE.

    ``set`` adds or updates a row and ``remove`` drops it; a severed copy has no
    ``inherit``. Value rules mirror the fork path.
    """
    from kiro_crew.agent_capabilities import CapabilityError, _contains_mask, _retain_transport
    from kiro_crew.mate_worker import _server_of

    # The stored transports, before any op runs: a masked leaf the editor sends
    # back is restored from here (revision-bound by ``_edit``'s lock), never
    # written as the mask.
    stored = copy.deepcopy(rows.get("mcpServers", {}))
    for op in operations:
        section, key, action = op["section"], op["id"], op["action"]
        if section not in SECTIONS:
            raise CapabilityError("invalid_operation", 400)
        if section in ("prompt", "model") and key != section:
            raise CapabilityError("invalid_scalar_id", 400)
        if action == "inherit":
            # No parent to inherit from on a severed copy.
            raise CapabilityError("mate_has_no_parent", 400)
        if action == "remove":
            rows[section].pop(key, None)
            if section == "mcpServers":
                # Selectors leave with their server; restrictions stay in the file.
                for selector_section in ("tools", "allowedTools"):
                    for ref in list(rows[selector_section]):
                        if _server_of(ref) == key:
                            rows[selector_section].pop(ref)
            continue
        if action != "set":
            raise CapabilityError("invalid_operation", 400)
        value = copy.deepcopy(op.get("value"))
        if "retain_paths" in op:
            original = stored.get(key)
            value = _retain_transport(
                value, op["retain_paths"], original if isinstance(original, dict) else {}
            )
        elif "value" in op and _contains_mask(value):
            value = _gateway_settings(section, key, value, stored)
        if section == "mcpServers":
            if not isinstance(value, dict) or not value or "autoApprove" in value:
                raise CapabilityError("invalid_transport", 400)
            if not agent_state.capability_transport_fields_valid(value):
                raise CapabilityError("invalid_transport", 400)
            rows[section][key] = value
        elif section in ("tools", "allowedTools", "autoApprove"):
            if value is not True:
                raise CapabilityError("invalid_set_value", 400)
            rows[section][key] = True
        elif section == "skills":
            if value is not True or key not in catalog:
                raise CapabilityError("unknown_skill", 400)
            rows[section][key] = catalog[key]
        elif section == "resources":
            if value is True:
                value = key
            # An object row (a knowledge base) has no string to set it to.
            if (
                not isinstance(value, str)
                or value != key
                or isinstance(rows[section].get(key), dict)
            ):
                raise CapabilityError("invalid_resource", 400)
            rows[section][key] = key
        elif section in ("prompt", "model"):
            if not isinstance(value, str) or (section == "model" and not value.strip()):
                raise CapabilityError("invalid_scalar", 400)
            rows[section][key] = value
        else:
            raise CapabilityError("invalid_operation", 400)


#: The capability sections whose rows are approvals.
_APPROVAL_SECTIONS = ("allowedTools", "autoApprove")


def _base_approvals() -> dict[str, set[str]]:
    """The worker base's own approvals by section (none if unreadable). Blocking."""
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    try:
        base = agent_specs.load_agent_spec(mate_agents_dir(), MATE_WORKER_AGENT)
    except agent_specs.AgentSpecUnreadable:
        return {section: set() for section in _APPROVAL_SECTIONS}
    allowed = base.get("allowedTools")
    raw_servers = base.get("mcpServers")
    servers: dict[str, Any] = raw_servers if isinstance(raw_servers, dict) else {}
    auto = {
        f"@{name}/{tool}"
        for name, entry in servers.items()
        if isinstance(entry, dict) and isinstance(entry.get("autoApprove"), list)
        for tool in entry["autoApprove"]
        if isinstance(tool, str)
    }
    return {
        "allowedTools": (
            {r for r in allowed if isinstance(r, str)} if isinstance(allowed, list) else set()
        ),
        "autoApprove": auto,
    }


def _revoked(member: str) -> set[str]:
    """The approvals revoked on crewmate *member*'s file; none when unreadable. Blocking."""
    from kiro_crew import mate_approval_revocations as revocations

    try:
        return set(revocations.revoked(member))
    except revocations.RevocationsUnreadable:
        return set()


def _approval_rows(
    member: str, rows: dict[str, dict], base: dict[str, set[str]] | None = None
) -> dict[str, dict[str, bool]]:
    """Each approval the worker carries or had, and whether it is on. Blocking.

    On when in the file, or granted by the base and not revoked; off when revoked,
    so the owner can switch a base grant off and turn a revoked one back on.
    """
    base = _base_approvals() if base is None else base
    revoked = _revoked(member)
    out: dict[str, dict[str, bool]] = {}
    for section in _APPROVAL_SECTIONS:
        state = dict.fromkeys(rows[section], True)
        for ref in sorted(base[section]):
            state.setdefault(ref, ref not in revoked)
        if section == "allowedTools":  # a revoked file approval, listed once
            others = base["allowedTools"] | base["autoApprove"] | set(rows["autoApprove"])
            # ...and only while its server is still on the crewmate: a removed
            # server takes its approvals with it, so an off row for it would be a
            # switch for a tool the worker does not have.
            servers = set(rows["mcpServers"]) | {
                _approval_server(r) for r in base["allowedTools"] | base["autoApprove"]
            }
            for ref in sorted(revoked - others):
                server = _approval_server(ref)
                if server is None or server in servers:
                    state.setdefault(ref, False)
        out[section] = state
    return out


def _approval_server(ref: str) -> str | None:
    """The server an ``@server`` or ``@server/tool`` approval names; ``None`` for a built-in."""
    return ref[1:].split("/", 1)[0] if ref.startswith("@") else None


def _base_toggles(member: str, body: Any) -> tuple[list[str], list[str]]:
    """``(base approvals *body* switches off, revoked ones it turns on)``. Blocking.

    A base approval is not a file row, so it moves only in the revocation record.
    """
    from kiro_crew.agent_capabilities import validate_request

    base = _base_approvals()
    revoked = _revoked(member)
    off: list[str] = []
    on: list[str] = []
    commit = isinstance(body, dict) and "preview_token" in body
    request = validate_request(body, commit=commit, sections=(*SECTIONS, TOOLS_SETTINGS))
    for op in request["operations"]:
        section, ref, action = op["section"], op["id"], op["action"]
        if section not in _APPROVAL_SECTIONS:
            continue
        if action == "remove" and ref in base[section]:
            off.append(ref)
        elif action == "set" and ref in revoked:
            on.append(ref)
    return list(dict.fromkeys(off)), list(dict.fromkeys(on))


def _view_rows(
    rows: dict[str, dict],
    approvals: dict[str, dict[str, bool]],
    listed: list[str] | None = None,
) -> list[dict]:
    """The editor rows for section *rows*, every one ``state="local"``.

    An approval section lists every approval in *approvals*, on or off; ``prompt``
    and ``model`` always carry a row, valued ``""`` when unset. Every ``skills``
    row whose name is in *listed* (the file's own ``skills`` list,
    ``_listed_skills``) is flagged ``listed``; a listed name that is not already
    a skill row gets a row of its own, so a remove can name it.
    """
    output = []
    names = set(listed or [])
    for section in SECTIONS:
        present = rows[section]
        keys = dict.fromkeys(approvals.get(section, present))
        if section in ("prompt", "model"):
            keys.setdefault(section)
        for key in keys:
            row = {
                "section": section,
                "id": key,
                "label": key,
                "state": "local",
                "present": approvals[section][key] if section in approvals else key in present,
                "value": present.get(key, "" if section in ("prompt", "model") else None),
                "managed": False,
                "shared_reference": section in ("skills", "resources"),
            }
            if section == "skills" and key in names:
                # A catalog skill the list also names: a remove drops both.
                row["listed"] = True
            output.append(row)
        if section == "skills":
            for key in dict.fromkeys(k for k in listed or [] if k not in present):
                output.append(
                    {
                        "section": section,
                        "id": key,
                        "label": key,
                        "state": "local",
                        "present": True,
                        "value": key,
                        "managed": False,
                        "shared_reference": True,
                        "listed": True,
                    }
                )
    return output


def get(member: str, catalog: dict[str, str]) -> dict:
    """The editor view for a mate: its own file, flagged ``mode="mate"``.

    Every row is ``state="local"``; ``revision`` locks the file bytes. The view
    goes through ``safe_view``, so transport credentials show as ``[REDACTED]``.
    """
    from kiro_crew.agent_capabilities import _rows, safe_view

    path, spec = _load_spec(member)
    rows = _rows(spec, catalog)
    output = _view_rows(rows, _approval_rows(member, rows), _listed_skills(spec))
    return safe_view(
        {
            "schema_version": 1,
            "member": member,
            "mode": "mate",
            "revision": _revision(spec),
            "template": {"name": member, "scope": "mate", "available": True},
            "rows": output,
            "connections": [],
            "skills": [{"id": k, "label": k, "shared_reference": True} for k in catalog],
            "parent_changes": [],
            "runtime": {"status": "owned", "saved_revision": _revision(spec), "sessions": []},
            "backend_warning": None,
            "worker": worker_summary(member, catalog),
        }
    )


def worker_summary(member: str, catalog: dict[str, str]) -> dict[str, list[dict]] | None:
    """What the crewmate's WORKER carries, as the rows Built From lists and counts.

    Read from the merged worker spec (``mate_worker.member_worker_spec``), not
    the file alone, so the summary and the Tools / MCP / Skills / Resources lists
    read one set. The Tool settings rows are the file's own ``toolsSettings``
    entries beyond the worker base, each removable. ``None`` when that spec is
    unreadable.
    """
    from kiro_crew import mate_worker

    try:
        spec = mate_worker.member_worker_spec(member)
    except Exception:  # noqa: BLE001 - a summary is display only
        return None

    def _strs(value: Any) -> list[str]:
        return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []

    names = {uri: key for key, uri in reversed(list(catalog.items()))}

    def _skill_key(uri: str) -> str:
        return names[uri] if uri in names else uri

    def _is_skill(uri: str) -> bool:
        """Whether a ``resources`` entry is listed as a skill: a catalog URI or ``skill://``."""
        return uri in names or uri.startswith("skill://")

    def _resource_rows(value: Any) -> dict[str, Any]:
        """The non-skill ``resources`` entries by row key: a knowledge-base object
        is its own row, keyed ``<type>:<name>`` as its stored row is."""
        from kiro_crew.mate_worker import resource_entries

        return {
            key: entry
            for key, entry in resource_entries(value).items()
            if not (isinstance(entry, str) and _is_skill(entry))
        }

    # A row is ``local`` (the removable "Added to mate" band) only when the
    # crewmate's own file carries it BEYOND the worker SOURCE BASE
    # (``kirocrew-mate-worker``, derived from the default template in source and
    # materialized at boot). Everything the base already provides is ``inherited``
    # (the read-only "Comes with" band) — a newly-created mate is a near-copy of
    # that base, so its baseline tools/servers read as "comes with", and only what
    # the owner layered on via Add-abilities reads as "added". File MEMBERSHIP is
    # the wrong test here: it marks a new mate's whole baseline removable, which is
    # what the owner sees as wrong. The diff is ``worker_additions`` — the SAME
    # file-vs-base computation the worker merge and the kit preview use — so the
    # split matches what an add actually writes. Any read failure degrades to
    # all-inherited (nothing removable) — the summary is display only.
    local: dict[str, set[str]] = {
        k: set() for k in ("tools", "allowedTools", "mcpServers", "skills", "resources")
    }
    # The editor rows the file really stores (``agent_capabilities._rows``, the
    # same rows the ``remove`` operation pops from). A displayed row is removable
    # only when it names one of them, or an entry of the file's own ``skills``
    # list: a ``@server`` selector the merge derives from a stored ``*`` has no
    # stored row, so it carries no Remove (it goes with its server).
    stored: dict[str, dict] = {}
    reachers: dict[str, Any] = {}
    listed_skills: set[str] = set()
    added_settings: Any = None
    file_spec: dict[str, Any] = {}
    _path: Any = None
    try:
        from kiro_crew.agent_capabilities import _materialize, _rows
        from kiro_crew.agent_discovery import expand_skill_uri
        from kiro_crew.agent_sdk import agent_specs
        from kiro_crew.agent_sdk.mcp_refs import OtherReach, ReachIndex, glob_free
        from kiro_crew.config.loader import default_project_dir
        from kiro_crew.mate_spec_policy import policy_of, without_held
        from kiro_crew.mate_worker import MATE_WORKER_AGENT, worker_additions
        from kiro_crew.skill_runtime.catalog import (
            _alias_candidates,
            _alias_matches,
            _alias_roots,
            _matches_any,
            _with_canonical_globs,
        )
        from kiro_crew.skills import skills_dir

        # Resolved once per summary: each resolve is a pooled sensitive-path
        # check, and the root is the same for every skill link matched below.
        alias_roots = _alias_roots([skills_dir()])
        _path, file_spec = _load_spec(member)
        base = agent_specs.load_agent_spec(mate_agents_dir(), MATE_WORKER_AGENT)
        binding = KiroCrewConfig.load().agents.get(member)
        project = default_project_dir(binding.workspace) if binding else ""
        skill_path = _path or mate_config_path(member)
        skill_uris = dict.fromkeys([*catalog.values(), *_strs(spec.get("resources"))])
        # Every Remove check below re-derives the granted skills of a candidate
        # spec, so the catalog is expanded once, each catalog path is resolved
        # once and each resource's grant is memoised. A grant is a union over
        # resources: each glob and its canonical spelling match independently,
        # so ``granted(rs)`` is the union of ``granted([r])``.
        skill_paths = [
            (uri, path)
            for uri in skill_uris
            if (path := expand_skill_uri(uri, skill_path, project_dir=project))
        ]
        canonical_cache: dict[tuple[str, str], str] = {}
        resolved_paths: dict[str, str] = {}
        granted_by: dict[str, frozenset[str]] = {}

        def _granted_by(resource: str) -> frozenset[str]:
            hit = granted_by.get(resource)
            if hit is None:
                keys = {_skill_key(resource)}
                glob = expand_skill_uri(resource, skill_path, project_dir=project)
                if glob:
                    globs = _with_canonical_globs([glob], project, canonical_cache)
                    # ``_alias_matches`` is False for every path when the globs
                    # name no ``<prefix>/*/SKILL.md`` alias inside the roots, so
                    # skip its per-path fence check then.
                    aliased = bool(
                        _alias_candidates(
                            globs, dict.fromkeys(globs), {g: g for g in globs}, alias_roots
                        )
                    )
                    keys.update(
                        _skill_key(uri)
                        for uri, path in skill_paths
                        if _matches_any(path, globs, resolved_paths)
                        or (
                            aliased
                            and _alias_matches(Path(path), globs, [skills_dir()], roots=alias_roots)
                        )
                    )
                hit = granted_by[resource] = frozenset(keys)
            return hit

        def _granted_skills(resources: list[str]) -> set[str]:
            return set().union(*map(_granted_by, resources))

        base_skills = _granted_skills(_strs(base.get("resources"))) | set(_strs(base.get("skills")))

        def _effective(candidate: dict) -> dict[str, set[str]]:
            """File additions, expanded over the displayed rows with runtime matching rules."""
            adds = worker_additions({**base, "prompt": ""}, {**candidate, "prompt": ""})
            effective = {
                "tools": set(_strs(adds.get("tools"))),
                "allowedTools": set(_strs(adds.get("allowedTools"))),
                "mcpServers": set(adds.get("mcpServers") or {}),
                "skills": _granted_skills(_strs(adds.get("resources")))
                | set(_strs(adds.get("skills"))),
                "resources": set(_resource_rows(adds.get("resources"))),
            }
            for section in ("tools", "allowedTools"):
                # In list order, and a ref reached here reaches later refs too.
                # Indexed: this runs once per Remove check, so all-pairs matching
                # made a Bot with hundreds of approvals time out.
                reached = effective[section]
                index = ReachIndex(reached)
                for ref in _strs(spec.get(section)):
                    if ref not in reached and index.reaches(ref):
                        reached.add(ref)
                        index.add(ref)
            effective["skills"] -= base_skills
            return effective

        stored = _rows(file_spec, catalog)
        listed_skills = set(_listed_skills(file_spec))
        local = _effective(file_spec)
        reachers = {section: OtherReach(local[section]) for section in ("tools", "allowedTools")}
        added_settings = without_held(policy_of(file_spec), base).get(TOOLS_SETTINGS)
    except Exception:  # noqa: BLE001 - a summary is display only; default to inherited
        logger.debug("worker base/file unreadable; all rows read inherited", exc_info=True)

    def _remove_ref(section: str, key: str) -> dict | None:
        """Offer a stored removal only when applying it makes the displayed item disappear."""
        for where in (("skills", "resources") if section == "skills" else (section,)):
            # A skill named in the file's own ``skills`` list is stored there too:
            # a ``skills`` remove drops it from the list (``_drop_listed_skills``).
            listed = where == "skills" and key in listed_skills
            if key not in stored.get(where, {}) and not listed:
                continue
            if where in reachers and glob_free(key) and not reachers[where].reached_by_another(key):
                # Removing an entry only shrinks the effective set (its reach pass
                # is monotone), so with nothing else reaching *key* it surely goes.
                # Rebuilding the file per row made a read quadratic in approvals.
                return {"section": where, "id": key}
            ops = [{"section": where, "id": key, "action": "remove"}]
            candidate = copy.deepcopy(file_spec)
            candidate_rows = _rows(candidate, catalog)
            _apply_operations(candidate_rows, ops, catalog)
            remaining = _effective(
                _drop_listed_skills(_materialize(candidate, candidate_rows, catalog), ops)
            )
            if key not in remaining[section]:
                return {"section": where, "id": key}
        return None

    def _row(section: str, key: str, value: Any = True) -> dict:
        is_local = key in local.get(section, ())
        return {
            "section": section,
            "id": key,
            # A skill carries no label: the pane names it from its id, a skill
            # URI through ``workerKitLabels.skillLabel``, as the kit preview does.
            "label": "" if section == "skills" else key,
            "state": "local" if is_local else "inherited",
            "present": True,
            "value": value,
            "managed": False,
            "shared_reference": section in ("skills", "resources"),
            "remove": _remove_ref(section, key) if is_local else None,
        }

    rows = [_row("tools", t) for t in dict.fromkeys(_strs(spec.get("tools")))]
    rows += [_row("allowedTools", t) for t in dict.fromkeys(_strs(spec.get("allowedTools")))]
    servers = spec.get("mcpServers")
    for name, entry in (servers if isinstance(servers, dict) else {}).items():
        if isinstance(name, str) and isinstance(entry, dict):
            rows.append(
                _row("mcpServers", name, {k: v for k, v in entry.items() if k != "autoApprove"})
            )
    skills = [_skill_key(uri) for uri in _strs(spec.get("resources")) if _is_skill(uri)]
    skills += _strs(spec.get("skills"))
    rows += [_row("skills", key, key) for key in dict.fromkeys(skills)]
    # Every other resource the worker loads (a ``file://`` document or glob) is a
    # row of its own: the worker reads it, so the list shows it, and one the file
    # adds carries a Remove of its stored ``resources`` row.
    rows += [
        _row("resources", key, entry)
        for key, entry in _resource_rows(spec.get("resources")).items()
    ]
    # Each tool's settings the file adds beyond the base, from an add or the upgrade
    # move (a shell ``deniedCommands`` list among them): Remove takes that tool's
    # entry out, so a person lifts such a limit here instead of in the file.
    rows += [
        {
            "section": TOOLS_SETTINGS,
            "id": tool,
            "label": tool,
            "state": "local",
            "present": True,
            "value": entry,
            "managed": False,
            "shared_reference": False,
            "remove": {"section": TOOLS_SETTINGS, "id": tool},
        }
        for tool, entry in (added_settings if isinstance(added_settings, dict) else {}).items()
    ]
    directions = ""
    if stored.get("prompt"):
        from kiro_crew.mate_worker_kit import _worker_base_or_none, slot_directions

        try:
            directions = slot_directions(file_spec, _worker_base_or_none(), member)
        except Exception:  # noqa: BLE001 - a summary is display only
            logger.debug("Bot directions unreadable; no directions row", exc_info=True)
    if directions:
        # The one behaviour-directions slot an add fills, as the worker merge reads
        # it: only the text beyond the worker's own prompt, so a file copying the
        # template's whole prompt shows none. Remove clears the slot.
        rows.append(
            {
                "section": "prompt",
                "id": "prompt",
                "label": "",
                "state": "local",
                "present": True,
                "value": directions,
                "managed": False,
                "shared_reference": False,
                "remove": {"section": "prompt", "id": "prompt"},
            }
        )
    return {"rows": rows}


def _edit(
    member: str, body: Any, catalog: dict[str, str], *, commit: bool = False
) -> tuple[dict, dict, dict | None]:
    """Shared read-apply-materialize for preview and put.

    Returns the tidied file before and after, and the file to write: ``None`` when
    it would hold what this read found, so a hand edit made meanwhile stays.
    """
    from kiro_crew.agent_capabilities import CapabilityError, _materialize, _rows, validate_request

    request = validate_request(body, commit=commit, sections=(*SECTIONS, TOOLS_SETTINGS))
    from kiro_crew.agent_capabilities_write_back import read_as_written, write_back
    from kiro_crew.platform.governance import sanitize_agent_config_governance

    path, spec = _load_spec(member)
    if request["revision"] != _revision(spec):
        raise CapabilityError("stale_revision")
    rows = _rows(spec, catalog)
    operations = [op for op in request["operations"] if op["section"] != TOOLS_SETTINGS]
    # What tidying alone does to the file, which a save must not write back.
    before = _materialize(spec, rows, catalog)
    before["name"] = member
    _apply_operations(rows, operations, catalog)
    new_spec = _drop_listed_skills(_materialize(spec, rows, catalog), operations)
    _drop_tools_settings(new_spec, request["operations"])
    new_spec["name"] = member
    sanitize_agent_config_governance(new_spec)
    raw = read_as_written(path)
    written = write_back(raw, before, new_spec)
    written["name"] = member
    # A new prompt must not leave kiro-cli's other spelling to win over it.
    if before.get("prompt") != new_spec.get("prompt"):
        written.pop("systemPrompt", None)
    return spec, new_spec, None if _digest(written) == _digest(raw) else written


def preview(member: str, body: Any, catalog: dict[str, str]) -> dict:
    """Preview a mate edit: the resulting view, with a per-row impact diff."""
    from kiro_crew.agent_capabilities import _rows, safe_view

    old_spec, new_spec, _ = _edit(member, body, catalog)
    view = get(member, catalog)
    # Overlay the view onto the PROPOSED spec so the pane shows the edit result.
    proposed_rows = _rows(new_spec, catalog)
    old_rows = _rows(old_spec, catalog)
    impact = []
    for section in SECTIONS:
        for key in dict.fromkeys([*old_rows[section], *proposed_rows[section]]):
            before, after = old_rows[section].get(key), proposed_rows[section].get(key)
            if before == after:
                continue
            if before is None:
                change = "added"
            elif after is None:
                change = "removed"
            else:
                change = "changed"
            impact.append(
                {
                    "member": member,
                    "section": section,
                    "id": key,
                    "change": change,
                    "approval_expanded": section in _APPROVAL_SECTIONS and after is not None,
                }
            )
    # A skill that leaves only the file's own ``skills`` list moves no row above.
    reported = {(row["section"], row["id"]) for row in impact}
    kept = set(_listed_skills(new_spec))
    for key in dict.fromkeys(_listed_skills(old_spec)):
        if key not in kept and ("skills", key) not in reported:
            impact.append(
                {
                    "member": member,
                    "section": "skills",
                    "id": key,
                    "change": "removed",
                    "approval_expanded": False,
                }
            )
    # Nor does a tool's settings leaving the file.
    kept_settings = _tools_settings(new_spec)
    impact += [
        {
            "member": member,
            "section": TOOLS_SETTINGS,
            "id": tool,
            "change": "removed",
            "approval_expanded": False,
        }
        for tool in _tools_settings(old_spec)
        if tool not in kept_settings
    ]
    # A base approval switched off or on moves no file row but is an impact.
    base_off, base_on = _base_toggles(member, body)
    approvals = _approval_rows(member, proposed_rows)
    for section in _APPROVAL_SECTIONS:
        for ref in base_off:
            if ref in approvals[section] and ref not in proposed_rows[section]:
                approvals[section][ref] = False
                impact.append(
                    {
                        "member": member,
                        "section": section,
                        "id": ref,
                        "change": "removed",
                        "approval_expanded": False,
                    }
                )
        for ref in base_on:
            if ref in approvals[section] and not approvals[section][ref]:
                approvals[section][ref] = True
                impact.append(
                    {
                        "member": member,
                        "section": section,
                        "id": ref,
                        "change": "added",
                        "approval_expanded": True,
                    }
                )
    # Rebuild the rows off the PROPOSED spec so the preview reflects the edit.
    view["rows"] = _view_rows(proposed_rows, approvals, _listed_skills(new_spec))
    view["impact"] = impact
    view["preview_token"] = _revision(old_spec)
    view["withheld_approvals"] = []
    # ``view`` came masked from ``get``; the rebuilt rows carry the proposed raw
    # values, so mask again (idempotent on the already-masked fields).
    return safe_view(view)


def put(member: str, body: Any, catalog: dict[str, str]) -> dict:
    """Commit a mate edit: write ``mates/agents/<id>.json`` in place.

    No fork, no ``crew-`` draft, no ``forked_from``/``private_to`` lineage, no
    binding repoint. Governance-sanitised, ``name`` pinned, optimistic-locked on
    the file bytes. Held under the mate-dir spec lock so a concurrent reader
    never sees a half-written file.
    """
    from kiro_crew.agent import agents_spec_lock

    root = mate_agents_dir()
    with agents_spec_lock(root):
        path, spec = _load_spec(member)
        _, new_spec, written = _edit(member, body, catalog, commit=True)
        # The worker base wins for an approval it grants itself, so a removed one
        # is recorded where the worker merge takes it back out. Revocations land
        # first and re-grants only after the file. A failed write takes back the ones
        # this save added.
        # A file the reader would refuse is refused before either is recorded.
        from kiro_crew import mate_approval_revocations as revocations
        from kiro_crew.agent_capabilities import _rows
        from kiro_crew.agent_capabilities_fields import file_bytes, require_readable_size

        removed, added = revocations.changed_approvals(
            _rows(spec, catalog), _rows(new_spec, catalog)
        )
        base_off, base_on = _base_toggles(member, body)
        regrants = list(dict.fromkeys([*added, *base_on]))
        data = b""
        if written is not None:
            data = file_bytes(written)
            require_readable_size(written, data)
        revoking = list(dict.fromkeys([*removed, *base_off]))
        # Read before the file is written, so an unreadable record refuses the whole save.
        held = set(revocations.revoked(member)) if revoking or regrants else set()
        fresh = [r for r in revoking if r not in held]
        revocations.record(member, revoking, [])
        if written is None:
            # Nothing to write (a no-op edit, governance stripped the delta, or
            # only a base approval moved, which lives in the record).
            revocations.record(member, [], regrants)
            return get(member, catalog)
        try:
            atomic_write(path, data, restrict_to_owner=True)
        except BaseException:
            # The old file still holds these approvals, so the record goes back
            # to what it was before this save. Only the ones this save added
            # leave it. If that fails too, the record stays narrower: more asks.
            try:
                revocations.record(member, [], fresh)
            except Exception:  # noqa: BLE001 - the write's own error is the one raised
                logger.warning("Bot %r: revocations kept after a failed write", member)
            raise
        revocations.record(member, [], regrants)
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="owner",
            operation="member_capabilities.mate_edit",
            outcome="success",
            source="dashboard",
            resources=member,
        )
    except Exception:
        logger.debug("SEL audit unavailable for the Bot edit", exc_info=True)
    return get(member, catalog)
