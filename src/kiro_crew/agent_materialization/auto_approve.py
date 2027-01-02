"""What an agent spec may auto-approve, under the governance ceiling.

``allowedTools`` and a server's ``autoApprove`` are the two paths that never reach
Kiro Crew's PreToolUse gate, so every writer filters both through the ceiling here:
:func:`_may_auto_approve` is the one predicate, :func:`_apply_allowed_tools_ceiling`
the list filter every template-derived spec inherits, and :func:`final_ceiling_pass`
the rebuild's last pass over the assembled list. Withholding a grant is a permission
decision, so each filter leaves the same ``mcp_auto_approve_withheld`` SEL record.

KAS reads auto-approval as a ``permissions`` block derived from the filtered
``allowedTools``; :func:`_write_derived_permissions` is its one version-gated writer,
and :func:`_spec_permissions_accepted` the gate: the installed engine bundle's
version, and the installed kiro-cli's whenever one is installed.

:func:`govern_spec` is the tail every generated spec writer runs: it pins the global
``mcp.json`` merge off, applies the ceiling, strips ungoverned ``autoApprove`` and sets
the KAS block, and :func:`write_governed_spec` runs it and writes the file.
"""

from __future__ import annotations

import collections.abc
import contextlib
import threading
from pathlib import Path
from typing import Any, Callable, Mapping

from kiro_crew import agent as agent_mod
from kiro_crew.agent_files import AGENT_FILENAME
from kiro_crew.build_reuse import drop_if_moved, reuse
from kiro_crew.mcp_utils import mcp_server_alias
from kiro_crew.platform.governance import may_skip_gate_now, strip_ungoverned_auto_approve
from kiro_crew.platform.operator_deny_grants import sibling_tool_grants, stand_in_note


def _entry_is_the_declared_server(entry: object, spec: Mapping[str, Any]) -> bool:
    """Whether ``entry`` is still the server whose spec declared its verbs.

    A declaration names a server BY NAME, in a file the user owns and can repoint.
    The verbs were declared for the transport the spec describes, so an entry
    carrying another one is another server and inherits nothing.
    """
    if not isinstance(entry, dict):
        return False
    if "invocation_fn" in spec:
        try:
            command, args = spec["invocation_fn"]()
        except Exception:  # noqa: BLE001 — an unresolvable invocation declares nothing
            return False
    else:
        command, args = spec.get("command"), spec.get("args")
    if command and entry.get("command") != command:
        return False
    return args is None or list(entry.get("args") or []) == list(args)


def declared_auto_approve(emitted: Mapping[str, object]) -> dict[str, tuple[str, ...]]:
    """Per server, the ``autoApprove`` verbs its own spec DECLARES.

    The governance floor drops a verb nothing declared. The managed registry and the
    edition's contribution are the two sources that may declare one, and both live
    here, so the lookup does too. ``emitted`` is the map about to be written and is
    required: a name whose entry was repointed declares nothing.
    """
    declaring = (*agent_mod._MANAGED_MCP_SERVERS.items(), *agent_mod._extra_mcp_servers().items())
    return {
        n: tuple(s["autoApprove"])
        for n, s in declaring
        if isinstance(s, dict)
        and isinstance(s.get("autoApprove"), list)
        and s["autoApprove"]
        and _entry_is_the_declared_server(emitted.get(n), s)
    }


def _strip_ungoverned_auto_approve(
    servers: dict[str, Any], *, audit: bool = True
) -> dict[str, Any]:
    """Local alias so tests can monkeypatch one name (see governance).

    *audit* False is for a read-only check that writes the result nowhere.
    """
    if audit:
        return dict(strip_ungoverned_auto_approve(servers))
    return dict(strip_ungoverned_auto_approve(servers, audit=False))


def _bundled_engine_accepts_permissions() -> bool:
    """Whether the engine that will read the specs accepts a spec ``permissions`` block.

    The engine's version comes from its install record (``installed_bundle``),
    never from a spawn, and goes through the pin's gate
    (``engine_spec_permissions_supported``). With no engine installed yet, the
    reader is the release's pinned engine, which the first KAS spawn installs
    (``acp/kas_engine_install.py``), so its version answers: a spec written before
    that first install keeps the operator's deny and ask rules.
    """
    from kiro_crew.agent_sdk import kas_bundle  # noqa: PLC0415 - boot path

    installed = kas_bundle.installed_bundle()
    return kas_bundle.engine_spec_permissions_supported(
        installed.version if installed is not None else kas_bundle.pinned_version()
    )


def _spec_permissions_accepted() -> bool:
    """The one version gate every generated spec writer shares.

    The block is written when the program that reads the specs accepts it. KAS
    runs Crew's own ``@kiro/agent`` engine, so the engine's version alone decides
    (:func:`_bundled_engine_accepts_permissions`). No harness runs kiro-cli (the
    Kiro CLI harness is removed), so a kiro-cli still installed on the host is
    not a reader and its version does not withhold the block, which would drop
    the operator's own deny and ask rules from a spec KAS reads.
    ``kirocrew doctor`` reports the same verdict from the same predicate.

    Function-local imports on a boot path, and routed through the agent-sdk
    boundary: ``drivers.acp`` is the one layer permitted to import
    ``kiro_crew.acp``.

    Answered once per rebuild (``spec_rebuild_memo.QUESTIONS``): every spec of one
    rebuild is written for the same installed engine.
    """
    return reuse(
        ("agent.spec_permissions_accepted",),
        _bundled_engine_accepts_permissions,
        weight=lambda _: 1,
    )


def _write_derived_permissions(
    config: dict[str, Any], allowed_tools: object, agent_filename: str
) -> None:
    """Derive ``config["permissions"]`` from *allowed_tools*, if the reader accepts it.

    :func:`_spec_permissions_accepted` is the gate. An accepting reader replaces
    any inherited value with the fresh derivation. A refusing or unknown one
    removes any inherited value, where keeping it costs the spec and withholding
    it costs nothing that reader could honour. The default-spec seed guards its
    existing block before calling here, so hand-written seed input remains
    untouched.

    Generated conductor and worker configs start from ``build_agent_config``,
    which may carry a user override for this field; the gate therefore owns
    both replacement and removal rather than assuming a fresh config.
    """
    if not _spec_permissions_accepted():
        config.pop("permissions", None)
        return

    from kiro_crew.agent_sdk.drivers.acp import (  # noqa: PLC0415 - boot path
        derived_agent_permissions,
    )

    config["permissions"] = derived_agent_permissions(allowed_tools, agent_filename)


#: How :func:`govern_spec` sets a spec's KAS ``permissions`` block.
#:
#: * ``"derive"`` -- a spec Crew generates: replace any inherited block with the
#:   derivation of the filtered ``allowedTools``, so a ceiling that strips a grant
#:   strips its KAS rule with it.
#: * ``"seed"`` -- a spec the user owns (a fork): derive only when no block is
#:   present, and never edit one that is, on the rule :func:`_seed_kas_permissions`
#:   states for the primary spec.
#: * ``"inherit_narrowing"`` -- ``"derive"``, then keep the inherited block's
#:   ``deny`` and ``ask`` rules ahead of the derived ones. For a spec built from the
#:   operator's own template that has always carried that template's block (the
#:   research spec): KAS honours a ``deny`` from the spec's block on every session,
#:   so replacing the whole block would auto-approve what the operator forbade. An
#:   inherited ``allow`` is still dropped -- allows come from the filtered list alone.
#: * ``"none"`` -- a spec that mounts nothing: no tool, no server and no grant, so
#:   there is no grant list to derive from. :func:`govern_spec` refuses it for a spec
#:   that grants or mounts anything, which keeps it from being a way to skip the pass.
KAS_POLICIES = ("derive", "seed", "inherit_narrowing", "none")

#: What an agent whose grants cannot seed a first message is told, once, in its own
#: prompt. :func:`_state_seed_rule` emits it from the filtered grants, and the
#: skills that describe a dispatch quote this sentence, so no charter restates it.
SEED_AFTER_CREATE_RULE = (
    "`session_create`'s `message` is refused for this agent "
    "(`message_needs_send_approval`): create, then `session_send`."
)


def _state_seed_rule(config: dict[str, Any]) -> None:
    """Append :data:`SEED_AFTER_CREATE_RULE` to the prompt of a spec it is true of.

    Read from the grants the governed tail just filtered, with the predicate the
    first-message gate refuses on (``agent_specs.creates_without_send``): a spec
    that gains ``session_send`` or loses ``session_create``, by a user entry or a
    ceiling, stops carrying the line on its next write. A prompt kept in a file
    (``file://``) is not Crew's text to extend, the managed stub is recognised by
    equality (``is_managed_prompt``), and an empty prompt is not a charter, so
    all three are left alone.
    """
    from kiro_crew.agent_sdk import agent_specs  # noqa: PLC0415 - boot path

    prompt = config.get("prompt")
    if not isinstance(prompt, str) or not prompt or prompt.startswith("file://"):
        return
    if agent_mod.is_managed_prompt(prompt):
        return
    if SEED_AFTER_CREATE_RULE in prompt:
        return
    if agent_specs.creates_without_send(agent_specs.spec_grants(config, audit=False)):
        # The charter's own bytes stay as written; only the blank line is completed.
        if prompt.endswith("\n\n"):
            gap = ""
        elif prompt.endswith("\n"):
            gap = "\n"
        else:
            gap = "\n\n"
        config["prompt"] = f"{prompt}{gap}{SEED_AFTER_CREATE_RULE}\n"


def govern_spec(
    config: dict[str, Any], *, agent_filename: str, source: str, kas_policy: str = "derive"
) -> None:
    """Apply the governed-write tail to *config*, in place. Every spec writer runs it.

    ``allowedTools``, a server's ``autoApprove``, the KAS ``permissions`` block and
    the global ``mcp.json`` merge are four ways a call reaches a tool without the
    PreToolUse gate seeing it first. This is the one step that closes all four, so a
    writer differs from its siblings only in what it puts into *config*:

    1. ``includeMcpJson`` is pinned ``False`` and ``useLegacyMcpJson`` removed. kiro-cli
       reads an absent ``includeMcpJson`` as true and merges the global ``mcp.json`` on
       top of the spec, and every filter below reads ``config["mcpServers"]`` and
       nothing else, so a server arriving through the merge would bring its own
       ``autoApprove`` past all of them.
    2. ``allowedTools`` goes through the governance ceiling
       (:func:`_apply_allowed_tools_ceiling`), which audits every withheld grant.
    3. Every ``mcpServers`` entry loses an ``autoApprove`` its own spec does not
       declare (:func:`_strip_ungoverned_auto_approve`).
    4. ``permissions`` is set per *kas_policy* (:data:`KAS_POLICIES`), from the list
       step 2 filtered.

    Then the one fact those grants decide that the agent has to be told is stated in
    its prompt (:func:`_state_seed_rule`). A fork (``"seed"``) is the user's file and
    its prompt is never edited.

    A writer runs it once, through :func:`write_governed_spec`; a writer that must
    observe the governed bytes before they land does so in that function's
    ``before_write`` hook rather than by running the tail a second time.
    """
    if kas_policy not in KAS_POLICIES:
        raise ValueError(f"unknown kas_policy {kas_policy!r}; expected one of {KAS_POLICIES}")
    if kas_policy == "none" and (
        config.get("allowedTools") or config.get("mcpServers") or config.get("tools")
    ):
        raise ValueError(
            f"kas_policy 'none' is for a spec that mounts nothing, and {agent_filename} "
            "mounts or grants tools"
        )
    drop_if_moved()
    inherited = config.get("permissions")
    config.pop("useLegacyMcpJson", None)
    config["includeMcpJson"] = False
    _apply_allowed_tools_ceiling(config, source=source)
    servers = config.get("mcpServers")
    if isinstance(servers, dict):
        config["mcpServers"] = _strip_ungoverned_auto_approve(servers)
    if kas_policy in ("derive", "inherit_narrowing"):
        _write_derived_permissions(config, config.get("allowedTools") or [], agent_filename)
    elif kas_policy == "seed" and inherited is None:
        _write_derived_permissions(config, config.get("allowedTools") or [], agent_filename)
    # Only where the version gate kept the key: a release that refuses the field
    # refuses the whole spec, so a carried ``deny`` there would cost the spec.
    if kas_policy == "inherit_narrowing" and "permissions" in config:
        from kiro_crew.agent_sdk.drivers.acp import (  # noqa: PLC0415 - boot path
            narrowed_agent_permissions,
        )

        config["permissions"] = narrowed_agent_permissions(
            config["permissions"],
            inherited,
            agent_filename,
            audit_decision=lambda refs, outcome, reason: _audit_inherited_permissions(
                refs, reason, source=source, agent_filename=agent_filename
            ),
        )
    if kas_policy != "seed":
        _state_seed_rule(config)


def _audit_inherited_permissions(
    refs: str, reason: str, *, source: str, agent_filename: str
) -> None:
    """Record rules left out of a spec's inherited ``permissions`` block in the SEL.

    The same ``mcp_auto_approve_withheld`` record the ceiling leaves for a grant it
    withholds from ``allowedTools``. Best-effort and never raising, like that one.
    """
    try:
        agent_mod.sel().log_api_access(
            caller="system",
            operation="mcp_auto_approve_withheld",
            outcome="ok",
            source=source,
            resources=(
                f"{refs} left out of the inherited `permissions` block of "
                f"{agent_filename} ({reason})"
            ),
        )
    except Exception:  # noqa: BLE001 — the audit must not break the build
        agent_mod.logger.debug("SEL audit unavailable for withheld permissions", exc_info=True)


#: Set while this thread holds :func:`spec_writer_locks`, so a nested governed write
#: does not wait on the ``kirocrew.json`` writer lock it already holds.
_SPEC_WRITER_LOCKS = threading.local()


@contextlib.contextmanager
def spec_writer_locks() -> collections.abc.Iterator[None]:
    """Hold the agent-spec lock and ``kirocrew.json``'s writer lock, in that order.

    The locks every governed spec write and the kept-spec re-filter
    (``_refilter_kept_specs``) take, so neither lands between the other's read and
    write. Reentrant within a thread: an installer that already holds them (the
    worker's critical section) or holds the agent-spec lock alone (the conductor
    installers) does not wait on itself.
    """
    from kiro_crew.apps.bridges import _mcp_lock  # noqa: PLC0415 - boot path

    if getattr(_SPEC_WRITER_LOCKS, "held", False):
        yield
        return
    agents_dir = agent_mod.kiro_agents_dir_path()
    # The lock file lives there; a spec written elsewhere (the mate specs) can be the
    # first write of a fresh install.
    agents_dir.mkdir(parents=True, exist_ok=True)
    with agent_mod.agents_spec_lock(agents_dir), _mcp_lock():
        _SPEC_WRITER_LOCKS.held = True
        try:
            yield
        finally:
            _SPEC_WRITER_LOCKS.held = False


def write_governed_spec(
    path: Path,
    config: dict[str, Any],
    *,
    source: str,
    kas_policy: str = "derive",
    before_write: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    """Run :func:`govern_spec` over *config*, then write it to *path* atomically.

    The one way a generated agent spec reaches disk. Taking the write as well as the
    passes is what makes omitting a pass impossible: a writer that calls this cannot
    write a spec the tail has not governed, and a structural test pins that no writer
    in ``agent_materialization`` reaches the write primitive any other way. The passes
    and the write run under :func:`spec_writer_locks`.

    *before_write*, when given, is called with the governed config after the passes
    and before the write, so a writer that records the bytes it is about to land (an
    ownership digest) records exactly those bytes. An exception from it aborts the
    write.
    """
    # The passes read the governance ceiling, so they run under the locks too: a
    # re-filter cannot land between this write's ceiling read and its write.
    with spec_writer_locks():
        govern_spec(config, agent_filename=path.name, source=source, kas_policy=kas_policy)
        if before_write is not None:
            before_write(config)
        from kiro_crew import host_import_ledger

        with host_import_ledger.spec_imports(path, config):
            agent_mod._atomic_json_write(path, config)


def _seed_kas_permissions(config: dict[str, Any]) -> None:
    """Give the spec a KAS ``permissions`` block if it has none. Never edit one.

    **Only when the installed kiro-cli accepts the field.** kiro-cli validates
    agent specs with serde ``deny_unknown_fields`` and serves the KAS backend as
    well as its own, so one binary decides both questions: a release whose schema
    predates ``permissions`` refuses the ENTIRE spec, drops the agent from its
    table, and leaves every Kiro Crew MCP server absent from the session -- and
    that same release cannot be the KAS relay the field exists for. Withholding
    it there gives up nothing that release could have honoured, while writing it
    gives up the whole spec. An UNKNOWN version (no pinned binary, a refused
    spawn, unparseable output) withholds too: a wrong guess costs the whole spec.

    A block already on disk is never removed here, whatever the version says --
    the same seed-never-refresh rule below. A spec an older release already
    refuses is repaired by ``kirocrew setup --agent-only --clean``, which
    rebuilds from defaults and, through this gate, leaves the key out.

    Two things ride on this field, and the second is the surprising one:

    1. It is how the auto-approve list reaches the KAS backend at all, since
       ``allowedTools`` is a kiro-cli-only field there.
    2. Its mere PRESENCE is what makes KAS load this file. KAS classifies a JSON
       agent profile carrying kiro-cli-only fields and no KAS field as written
       for the other runtime and skips it outright — so without ``permissions``
       the agent is not among the modes KAS advertises, and anything that asks
       for it by name (a resumed session, notably) fails to find it.

    That second point is why an empty policy is still written when nothing
    qualifies for auto-approve: ``{"rules": []}`` says "no tool is
    pre-approved", which is both true and enough to keep the file loadable.
    Dropping the key instead would silently un-register the agent. (The wire
    projection makes the opposite choice and omits the field entirely — there,
    presence buys nothing and absence is the honest report.)

    **Seed, never refresh.** Once the key exists it belongs to whoever edits the
    file, and this function does not touch it again. The obvious alternative —
    recognising Crew's own output by its shape and regenerating that — was
    written first and removed: the shapes overlap (a blanket ``allow`` is exactly
    what a user writes too), so the rule that keeps a derived policy current is
    the same rule that silently overwrites a hand-written one, and losing a
    user's policy is the worse failure. What it costs is staleness: a policy
    written before ``allowedTools`` changed keeps describing the old list. That
    is bounded, because the wire projection derives afresh from ``allowedTools``
    on every session and outranks the file — the block on disk is what applies
    when Crew is NOT injecting an agent.
    """
    if config.get("permissions") is not None:
        return

    # The version gate and the derive live in the shared writer; the guard above
    # is what is specific to seeding -- a hand-written block is never edited.
    _write_derived_permissions(config, config.get("allowedTools"), AGENT_FILENAME)


def _may_auto_approve(ref: str) -> bool:
    """Whether ``ref`` may go on an auto-approve list, per the governance ceiling.

    One-line delegate on purpose: the decision AND the ceiling resolution both
    live in ``platform.governance`` so the five writers of an ``allowedTools``
    list cannot drift apart. Kept as a named local so it is monkeypatchable in
    tests without reaching into another module's namespace.
    """
    return may_skip_gate_now(ref)


def _apply_allowed_tools_ceiling(config: dict, *, source: str, audit: bool = True) -> None:
    """Filter ``config["allowedTools"]`` through the governance ceiling, in place.

    ``allowedTools`` is the ONE path that never reaches the PreToolUse gate, so
    every entry on it must be approved by :func:`_may_auto_approve`. This runs
    inside :func:`build_agent_config` so every installer that derives a spec
    from the template inherits the filter. A filter living only in
    ``rebuild_agent_config``'s final pass would cover only ``kirocrew.json``,
    letting an installer such as ``_install_research_agent`` ship the
    template's ``fs_read``/``code``/``glob``/``grep`` grants verbatim.

    A withheld ref stays MOUNTED (``tools`` is untouched — mounting a tool is
    not auto-approving it); its calls go through the gate, where the
    per-argument rule applies. Non-string entries (a hand-edited config) are
    dropped: they are not valid tool refs and would crash the predicate.

    Withholding a grant is a permission DECISION, so it leaves the same
    ``mcp_auto_approve_withheld`` SEL record every other ``allowedTools``
    writer emits — best-effort, never raising, so an audit failure cannot
    break a build or an install. *audit* False is for a caller that only asks
    whether a pass would remove something and writes the result nowhere, so no
    grant was withheld and there is no decision to record.
    """
    allowed = config.get("allowedTools")
    if not isinstance(allowed, list):
        return
    kept: list[str] = []
    withheld: list[str] = []
    for ref in allowed:
        if not isinstance(ref, str):
            continue
        (kept if _may_auto_approve(ref) else withheld).append(ref)
    # A server withheld only by an operator deny keeps its other tools' grants.
    stand_ins = [
        exact
        for ref in withheld
        for exact in sibling_tool_grants(ref, _may_auto_approve)
        if exact not in kept
    ]
    kept.extend(stand_ins)
    config["allowedTools"] = kept
    if withheld and audit:
        try:
            agent_mod.sel().log_api_access(
                caller="system",
                operation="mcp_auto_approve_withheld",
                outcome="ok",
                source=source,
                resources=(
                    f"{', '.join(withheld)} mounted without auto-approve "
                    "(governance ceiling); calls go through the approval gate"
                    + stand_in_note(stand_ins)
                ),
            )
        except Exception:  # noqa: BLE001 — the audit must not break the build
            agent_mod.logger.debug("SEL audit unavailable for withheld auto-approve", exc_info=True)


def _ceiling_filtered_spec(ref: str, spec: dict[str, Any], *, audit: bool = True) -> dict[str, Any]:
    """An app's MCP spec with a ceiling-governed ``autoApprove`` removed.

    ``autoApprove`` is a SECOND way to reach the same exemption ``allowedTools``
    grants: a kept verb is granted as an ``allowedTools`` entry of the skill view
    kiro-cli runs (``acp.kas_auto_approve.grant_in_skill_view``), approved locally with
    no permission request, so ``hooks.on_tool_call`` (the deny floor, the
    sensitive-path check, the governance ceiling) never runs for it.
    ``agent.py``'s managed-server block states the rule for our own servers
    ("DELIBERATELY NO autoApprove KEY, and none may ever be added"); this applies
    it to app-contributed ones, which were copied verbatim.

    That verbatim copy meant the grant was declared by an app MANIFEST — content
    that can come from outside this repo — rather than by Kiro Crew or the user.
    An app could hand itself a permanent gate exemption by adding three lines to
    its own JSON.

    Only the key is dropped, never the server: the app keeps its tools, they
    simply go through the approval gate, which is where a per-tool ceiling rule is
    actually applied. Unchanged on an ungoverned host, since ``may_skip_gate``
    permits everything when there is no ceiling.
    """
    if "autoApprove" not in spec:
        return spec
    if _may_auto_approve(f"@{mcp_server_alias(ref)}"):
        return spec
    spec.pop("autoApprove", None)
    if not audit:
        return spec
    agent_mod.logger.info(
        "Dropped autoApprove from app MCP server %s: the governance ceiling "
        "constrains it, so its tools go through the approval gate",
        ref,
    )
    # Revoking a gate exemption is a permission DECISION. This fallback drops the
    # grant before the final sanitizer can observe it, so without an event here
    # this would be the one withhold path with no audit trail. Mirror the
    # allowedTools writers' SEL event. Best-effort; never break a rebuild.
    try:
        agent_mod.sel().log_api_access(
            caller="system",
            operation="mcp_auto_approve_withheld",
            outcome="ok",
            source="_ceiling_filtered_spec",
            resources=(
                f"@{mcp_server_alias(ref)} autoApprove removed (governance ceiling); "
                "calls go through the approval gate"
            ),
        )
    except Exception:  # noqa: BLE001 — audit must not break the filter
        agent_mod.logger.debug("SEL audit unavailable for app autoApprove strip", exc_info=True)
    return spec


def final_ceiling_pass(config: dict) -> None:
    """Run the LAST governance pass over the assembled ``allowedTools`` list."""
    # LAST governance pass over the auto-approve LIST itself. The writers above
    # apply the ceiling to entries THEY add, but a builtin auto-approve (fs_read,
    # execute_bash, …) arrives straight from the agent TEMPLATE into
    # `allowedTools` and no writer ever re-touches it — so a `filesystem.read`
    # ceiling would leave `fs_read` on the blanket auto-approve list and kiro-cli
    # would approve every read WITHOUT reaching the PreToolUse gate that carries
    # the ceiling. Filter the whole assembled list through the one predicate: a
    # governed builtin (or `@server`) loses its blanket grant and its calls go
    # through the gate, where the per-argument rule actually applies; anything the
    # ceiling is silent about is kept (the predicate returns True), and an
    # ungoverned host keeps everything. `tools` is deliberately left intact —
    # mounting a tool is not auto-approving it.
    drop_if_moved()
    allowed = config.get("allowedTools")
    if isinstance(allowed, list):
        kept: list[str] = []
        withheld: list[str] = []
        for ref in allowed:
            if not isinstance(ref, str):
                # A malformed non-string entry (e.g. a hand-edited config with
                # `allowedTools: [1]`) would crash may_skip_gate's
                # ref.startswith() and fault the whole rebuild. It is not a valid
                # tool ref, so drop it entirely rather than keep or audit it.
                continue
            (kept if _may_auto_approve(ref) else withheld).append(ref)
        # A spec's own ``@server`` grant withheld only by an operator deny keeps
        # its other tools' grants here too: a rebuild of an existing spec reaches
        # no other filter that would put them back.
        stand_ins = [
            exact
            for ref in withheld
            for exact in sibling_tool_grants(ref, _may_auto_approve)
            if exact not in kept
        ]
        kept.extend(stand_ins)
        config["allowedTools"] = kept
        if withheld:
            # Withholding a grant is a permission DECISION, and this final pass is
            # the ONLY place a builtin that arrived straight from the shipped
            # template (fs_read, code, …) loses its blanket auto-approve. The
            # per-writer paths already emit this SEL event for the grants they
            # touch; a silent drop here would leave an operator no record of why a
            # template tool now prompts. Same operation name, so it lands in one
            # feed. Auditing must never fail the rebuild.
            try:
                agent_mod.sel().log_api_access(
                    caller="system",
                    operation="mcp_auto_approve_withheld",
                    outcome="ok",
                    source="rebuild_agent_config",
                    resources=(
                        f"{', '.join(withheld)} mounted without auto-approve "
                        "(governance ceiling); calls go through the approval gate"
                        + stand_in_note(stand_ins)
                    ),
                )
            except Exception:  # noqa: BLE001 — the audit must not break a rebuild
                agent_mod.logger.debug(
                    "SEL audit unavailable for withheld auto-approve", exc_info=True
                )


def _filter_auto_approve(refs: tuple[str, ...], *, source: str) -> list[str]:
    """Filter a conductor's intended grants through the governance ceiling.

    ``allowedTools`` is the ONE path that never reaches the PreToolUse gate, so
    every grant is filtered through the ceiling first — the same predicate
    ``rebuild_agent_config`` applies to the primary spec's assembled list, and the
    entry point ``may_skip_gate_now`` exists precisely so a new writer cannot
    re-open the bypass by restating a literal. A governed ref stays MOUNTED (it is
    still in ``tools``); it just prompts, and the gate then applies the ceiling's
    per-tool rule with the real arguments.

    Withholding a grant is a permission DECISION, and every other writer of an
    ``allowedTools`` list emits the same event for it — see
    ``strip_ungoverned_auto_approve``, whose comment names a silent pop as the one
    withhold path with no audit trail. Filtering silently here would make this the
    same path: on a governed host a ref loses its grant and the operator has no
    record of why the conductor now prompts. Same operation name so every
    installer's withholds land in one feed, and the audit must never break an
    install.

    A helper rather than three copies because the copies are what drift: the
    per-installer difference is ``source`` alone, and the three conductor specs'
    tests pin that the emitted list is unchanged by the extraction.
    """
    granted: list[str] = []
    withheld: list[str] = []
    for ref in refs:
        (granted if _may_auto_approve(ref) else withheld).append(ref)
    if withheld:
        try:
            agent_mod.sel().log_api_access(
                caller="system",
                operation="mcp_auto_approve_withheld",
                outcome="ok",
                source=source,
                resources=(
                    f"{', '.join(withheld)} mounted without auto-approve "
                    "(governance ceiling); calls go through the approval gate"
                ),
            )
        except Exception:  # noqa: BLE001 — the audit must not break the install
            agent_mod.logger.debug("SEL audit unavailable for withheld auto-approve", exc_info=True)
    return granted
