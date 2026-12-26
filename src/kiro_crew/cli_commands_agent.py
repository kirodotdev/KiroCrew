"""``kirocrew agent``: list, create, update and delete crew agents, and reset a model pin.

``_handle_agent`` checks names, labels, ``--model`` (``_agent_model_or_exit``),
``--backend`` (``_agent_backend_or_exit``) and ``--memory-store``
(``_memory_store_or_exit``) against a config snapshot. ``create`` and
``update`` persist through ``memory_stores.persist_member_config``; ``delete`` writes
through ``cli_commands_workspace._locked_config_write`` and re-checks its precondition
inside the lock, then runs the dashboard delete's teardown
(``_remove_deleted_agent_leftovers``). ``_agent_reset_model`` serves ``agent reset-model``.

An owner of the mirror facade ``kiro_crew.cli_commands``: callers and tests reach every
name here as ``kiro_crew.cli_commands.<name>``, and a patch through the facade reaches
this module. This module never imports the facade.
"""

from __future__ import annotations

import argparse
import sys

from kiro_crew import crew_teams, model_registry
from kiro_crew.agent import reset_agent_model
from kiro_crew.agent_sdk.provider_identity import is_claude_code
from kiro_crew.cli_commands_workspace import _CliConflict, _locked_config_write
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, coerce_dict_section
from kiro_crew.config.sections import normalize_agent_model
from kiro_crew.external_text import external_text_requires_redaction
from kiro_crew.member_memory_auth import require_member_memory_creation
from kiro_crew.member_workspace import (
    MemberWorkspaceUnavailable,
    provision_member_workspace,
    retire_unpublished_workspace,
)
from kiro_crew.members import MemberNameError, check_crew_label, key_new_crew, validate_member_name
from kiro_crew.memory_stores import (
    DEFAULT_MEMORY_STORE,
    UnknownMemoryStore,
    memory_store_binding_defect,
    memory_store_namespace_lock,
    persist_member_config,
    provision_member_memory,
    retire_unpublished_allocation,
)
from kiro_crew.terminal_safe import safe_terminal_line
from kiro_crew.validation import _MODEL_NAME_RE, MAX_SHORT_STRING, TEMPLATE_NAME_RE


def _kiro_agent_or_exit(name: str) -> None:
    """Refuse a ``--kiro-agent`` value its pattern does not admit, naming the shape."""
    if TEMPLATE_NAME_RE.fullmatch(name):
        return
    # Read here, not at module level: the facade mirrors every module-level import
    # of its owners, and its import inventory is frozen.
    from kiro_crew.validation import TEMPLATE_NAME_HINT

    print(f"Error: invalid kiro agent name ({TEMPLATE_NAME_HINT})", file=sys.stderr)
    sys.exit(1)


def _memory_store_or_exit(raw: str) -> str:
    """Return *raw* when it may bind a crew to a memory store, else exit 1.

    The same predicate the dashboard verbs apply, so the two surfaces cannot
    persist different sets of values into one ``config.json``. Only the SHAPE is
    refused: an undeclared but well-formed name is accepted and warned about, since
    no verb here can declare a store either.

    ``repr`` on the value, not the bare string: it arrives from a shell argument
    and can carry an OSC/ANSI sequence, and this message goes to a terminal.
    """
    defect = memory_store_binding_defect(raw)
    if defect is not None:
        print(
            f"Error: memory store {raw!r} is not a usable store name ({defect}); use "
            "lowercase letters, digits and hyphens, or '' for the default store",
            file=sys.stderr,
        )
        sys.exit(1)
    return raw


def _agent_list_label(label: str) -> str:
    """*label* as one ``kirocrew agent list`` cell.

    The label is written by the dashboard, the CLI and a crewmate's own
    ``update_self``, so it is printed confined to one line with no live
    terminal controls, and a credential-shaped one is masked the way the
    dashboard roster masks it.
    """
    if not label:
        return ""
    if external_text_requires_redaction(label):
        return "(hidden: credential-shaped)"
    return safe_terminal_line(label)


def _agent_backend_or_exit(raw: str, cfg: KiroCrewConfig) -> str:
    """The ``--backend`` value to store as an agent's harness pin, or exit with the reason.

    ``""`` clears the pin. Anything else must pass the rule the crew editor's save
    applies (``crewmate_harness.harness_pin_rejected``), read here without the
    gateway floor's host verdicts; a pin the gateway finds unservable is refused at
    session start (H17).
    """
    # Read here, not at module level: the cli_commands facade serves every
    # module-level name of this owner, and its composition contract
    # (test_every_served_name_is_defined_by_the_owner_serving_it) refuses a
    # served name this module does not define.
    from kiro_crew.crewmate_harness import harness_pin_rejected

    reason = harness_pin_rejected(raw, cfg)
    if reason:
        print(f"Error: {reason}", file=sys.stderr)
        sys.exit(1)
    return raw.strip()


def _agent_model_or_exit(
    raw: str,
    cfg: KiroCrewConfig,
    crew: str = "",
    acp_backend: str | None = None,
    *,
    for_workers: bool = False,
) -> str:
    """The ``--model`` value to store on an agent, or exit with the reason.

    ``""`` and ``auto`` both mean "no pin", stored as ``""`` the way the crew
    editor stores them. A CLI call is judged on shape (the same pattern
    ``cron add --model`` checks), then by the gates the crew editor runs
    before it reaches entitlement: a wrong-flavour id kiro-cli does not serve
    (``model_registry.acp_id_correction``), the backend-aware display-only
    check (``_model_rejected_reason``, judged against the same harness the crew
    editor picks with ``_pin_entitlement_backend``), and, on an
    ``acp``-namespace harness, a registered model kiro-cli has no id for
    (``_no_kiro_id_reason``, which the crew editor runs only with no live
    catalog). Entitlement itself needs a live session's advertised list, which
    this offline command does not have, so an unknown id is accepted, as the
    crew editor accepts it with no live session. *crew* names the agent being
    updated, so a crewmate that pins its own harness is judged against it;
    *acp_backend* is a pin about to be stored (``None`` reads *crew*'s record), and
    *for_workers* judges a worker model on the worker's harness.
    """
    model = normalize_agent_model(raw)
    if not model:
        return ""
    if len(model) > MAX_SHORT_STRING:
        # A plain id's segment is unbounded in the pattern, so a well-formed id can
        # be refused by the length cap alone; name the cap, not the shape it has.
        print(
            f"Error: invalid model format (expected at most {MAX_SHORT_STRING} characters)",
            file=sys.stderr,
        )
        sys.exit(1)
    if not _MODEL_NAME_RE.match(model):
        # Read here, not at module level: the facade mirrors every module-level
        # import of its owners, and its import inventory is frozen.
        from kiro_crew.validation import MODEL_NAME_HINT

        print(f"Error: invalid model format ({MODEL_NAME_HINT})", file=sys.stderr)
        sys.exit(1)
    if is_claude_code(cfg.agent.provider):
        return model
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable
    from kiro_crew.dashboard.handlers.agents import _pin_entitlement_backend

    try:
        backend = _pin_entitlement_backend(cfg, crew, acp_backend, for_workers=for_workers)
    except CrewmateHarnessUnavailable as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    from kiro_crew.crewmate_harness import kiro_spelling_applies

    # Judged on the harness the pin runs on: one with its own model ids takes
    # those ids as written.
    correction = model_registry.acp_id_correction(model) if kiro_spelling_applies(backend) else None
    if correction:
        print(
            f"Error: {model!r} is not a model kiro-cli serves; the registry maps that "
            f"spelling to {correction!r}. Confirm that is the model you want, or use 'auto'.",
            file=sys.stderr,
        )
        sys.exit(1)
    # Imported here, as the crew editor's own validator imports it, so the
    # dashboard modules load only when a --model value is actually judged.
    from kiro_crew.dashboard.chat_handlers import _model_rejected_reason
    from kiro_crew.dashboard.handlers.core import _no_kiro_id_reason

    reason = _model_rejected_reason(model, backend) or _no_kiro_id_reason(model, backend)
    if reason:
        print(f"Error: {reason}", file=sys.stderr)
        sys.exit(1)
    return model


def _agent_list_model(model: str) -> str:
    """*model* as one ``kirocrew agent list`` cell; an unpinned agent inherits."""
    return _agent_list_label(normalize_agent_model(model)) or "(inherit)"


def _handle_agent(args: argparse.Namespace) -> None:
    """Dispatch agent subcommands: list, create, update, delete."""

    action = getattr(args, "agent_action", None)
    if action == "validate":
        # Offline by design: a config that does not load must not stop a spec check.
        from kiro_crew.cli_agent_validate import agent_validate

        agent_validate(args)
        return
    cfg = KiroCrewConfig.load()

    if action == "list":
        default = cfg.default_agent
        print(
            f"{'NAME':<20} {'KIRO_AGENT':<20} {'WORKSPACE':<15} "
            f"{'MEMORY_STORE':<15} {'MODEL':<20} {'SOURCE':<12} DISPLAY_NAME"
        )
        for name, agent in cfg.agents.items():
            marker = " *" if name == default else ""
            # The loader keeps a malformed ``memory_store`` binding as written
            # (pinning it to the default would attach the member to the shared
            # store), so show the defect here instead of failing the listing.
            memory_store = agent.memory_store
            if not isinstance(memory_store, str):
                memory_store = f"(invalid: {type(memory_store).__name__})"
            # Every cell prints the same way, on one line, so a stored value
            # holding a newline or control character cannot break the table.
            print(
                f"{safe_terminal_line(name) + marker:<20} "
                f"{safe_terminal_line(str(agent.kiro_agent)):<20} "
                f"{safe_terminal_line(str(agent.workspace)):<15} "
                f"{safe_terminal_line(memory_store):<15} "
                f"{_agent_list_model(agent.model):<20} "
                f"{safe_terminal_line(str(getattr(agent, 'source', 'kirocrew'))):<12} "
                f"{_agent_list_label(agent.display_name)}".rstrip()
            )

    elif action == "create":
        if external_text_requires_redaction(args.name):
            print("Error: invalid Bot name (credential-shaped text)", file=sys.stderr)
            sys.exit(1)
        try:
            validate_member_name(args.name)
        except MemberNameError as exc:
            print(f"Error: invalid Bot name ({exc})", file=sys.stderr)
            sys.exit(1)
        # Same keying as POST /api/agents.
        keyed = key_new_crew(
            args.name, (getattr(args, "display_name", None) or "").strip(), cfg.agents
        )
        if keyed.taken:
            print(f"Error: agent '{keyed.taken}' already exists", file=sys.stderr)
            sys.exit(1)
        args.name, display_name = keyed.key, keyed.display_name
        _kiro_agent_or_exit(args.kiro_agent)
        from kiro_crew.mate_config import start_template_refusal

        template_refusal = start_template_refusal(args.kiro_agent, args.name)
        if template_refusal:
            print(f"Error: {template_refusal}", file=sys.stderr)
            sys.exit(1)
        memory_store = _memory_store_or_exit(args.memory_store)
        if memory_store not in ("", DEFAULT_MEMORY_STORE):
            print(
                "Error: members receive an empty member memory store automatically",
                file=sys.stderr,
            )
            sys.exit(1)
        acp_backend = _agent_backend_or_exit(getattr(args, "backend", None) or "", cfg)
        model = _agent_model_or_exit(getattr(args, "model", None) or "", cfg, "", acp_backend)
        from kiro_crew.mate_config import user_agent_named

        if args.kiro_agent == args.name or user_agent_named(args.name):
            # Its own file is resolved under its name; a template of that name
            # would leave it on that template (the create route refuses too).
            print(
                f"Error: a template is already named '{args.name}'; give this crew " "another name",
                file=sys.stderr,
            )
            sys.exit(1)
        # Local import, like the other owner-module imports here: a module-level
        # binding would be re-served by the cli_commands facade mirror and trip
        # its composition contract (every served name must be owner-DEFINED).
        from kiro_crew.crew_avatar_seed import default_icon_avatar
        from kiro_crew.member_workspace import DEFAULT_WORKSPACE

        # Saved as given, as `agent update` does, but an unconfigured name falls
        # back to another workspace's directory, so the caller is told.
        if (
            args.workspace
            and args.workspace not in cfg.workspaces
            and args.workspace not in (DEFAULT_WORKSPACE, cfg.default_workspace)
        ):
            print(
                f"Warning: workspace '{safe_terminal_line(args.workspace)}' is not "
                "configured; the crew shares a fallback workspace directory",
                file=sys.stderr,
            )
        # A crew that carried this name before may still be listed on a team
        # (every removal path drops it best-effort). persist_member_config
        # purges that INSIDE the registry's locked mutation, right before the
        # name is registered, on every create path; a purge that cannot be made
        # refuses the create (TeamsUnavailable, answered below).
        cfg.agents[args.name] = KiroCrewAgentConfig(
            kiro_agent=args.kiro_agent,
            workspace=args.workspace,
            memory_store=memory_store,
            display_name=display_name,
            model=model,
            acp_backend=acp_backend,
            # `kirocrew agent create` supplies no avatar, so default to the same
            # name-seeded ICON the UI posts rather than the trait ghost a missing
            # override renders as. Seeded from the shown name
            # (`display_name or key`), identical to the API create path.
            avatar=default_icon_avatar(display_name or args.name),
        )
        previous_store = cfg.agents[args.name].memory_store
        previous_member_id = cfg.agents[args.name].member_id
        previous_workspace = cfg.agents[args.name].workspace
        new_workspace = ""
        try:
            require_member_memory_creation(args.name)
            provision_member_memory(cfg, args.name)
            new_workspace = provision_member_workspace(cfg, args.name)
            persist_member_config(cfg, args.name, create=True, new_workspace=new_workspace)
        except BaseException as exc:
            retire_unpublished_workspace(
                cfg, args.name, new_workspace, previous_workspace=previous_workspace
            )
            allocated = cfg.agents[args.name].memory_store
            if allocated != previous_store:
                retire_unpublished_allocation(
                    cfg,
                    args.name,
                    allocated,
                    previous_store=previous_store,
                    previous_member_id=previous_member_id,
                )
            if isinstance(exc, crew_teams.TeamsUnavailable):
                print(
                    f"Error: cannot create agent '{args.name}': a previous crew of that "
                    f"name may still be on a team and the crew-teams store is unavailable "
                    f"({exc}); fix or remove {crew_teams.teams_path()} (an absent file "
                    "reads as no teams), then retry",
                    file=sys.stderr,
                )
                sys.exit(1)
            if not isinstance(exc, (OSError, UnknownMemoryStore, MemberWorkspaceUnavailable)):
                raise
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        created = cfg.agents[args.name]
        if display_name:
            print(f"Created agent: {args.name} (display name: {display_name})")
        else:
            print(f"Created agent: {args.name}")
        print(f"Workspace: {created.workspace}")
        if created.model:
            print(f"Model: {created.model}")
        if created.acp_backend:
            print(f"Harness: {created.acp_backend}")
        # The same eager copy the create route runs, so a crewmate made here
        # chats on the conductor and hands its work to its worker.
        from kiro_crew.mate_config import MateConfigError, adopt_own_file

        try:
            adopt_own_file(args.name)
        except MateConfigError as exc:
            print(
                f"Warning: {display_name or args.name} keeps running as {args.kiro_agent}: "
                f"its own file was not written ({exc})",
                file=sys.stderr,
            )

    elif action == "update":
        if args.name not in cfg.agents:
            print(f"Error: agent '{args.name}' not found", file=sys.stderr)
            sys.exit(1)
        agent = cfg.agents[args.name]
        prior_memory_store = agent.memory_store
        if args.memory_store is not None and args.memory_store != prior_memory_store:
            print("Error: a member's memory cannot be rebound or shared", file=sys.stderr)
            sys.exit(1)
        if args.kiro_agent is not None:
            _kiro_agent_or_exit(args.kiro_agent)
            agent.kiro_agent = args.kiro_agent
        # Blank keeps the current binding, as the dashboard PUT does: a stored
        # "" resolves to the shared default workspace, so saving it would move
        # this member's files onto the shared tree.
        new_workspace = args.workspace
        if new_workspace is not None and not new_workspace.strip():
            print("Note: blank --workspace ignored; the workspace is unchanged", file=sys.stderr)
            new_workspace = None
        if (
            args.kiro_agent is None
            and new_workspace is None
            and getattr(args, "model", None) is None
            and getattr(args, "display_name", None) is None
            and getattr(args, "backend", None) is None
        ):
            # Nothing to write: saying "Updated" here would report a change
            # that never happened. Exit 0 stays, so a script calling it keeps working.
            print(
                f"Warning: nothing to update for agent '{args.name}'; pass --kiro-agent, "
                "--workspace, --display-name, --model or --backend",
                file=sys.stderr,
            )
            return
        new_backend = getattr(args, "backend", None)
        if new_backend is not None:
            new_backend = _agent_backend_or_exit(new_backend, cfg)
        if new_workspace is not None:
            from kiro_crew.member_workspace import DEFAULT_WORKSPACE

            # Saved as before, but an unconfigured name falls back to another
            # workspace's directory, so the caller is told.
            if (
                new_workspace != agent.workspace
                and new_workspace not in cfg.workspaces
                and new_workspace not in (DEFAULT_WORKSPACE, cfg.default_workspace)
            ):
                print(
                    f"Warning: workspace '{safe_terminal_line(new_workspace)}' is not "
                    "configured; the crew shares a fallback workspace directory",
                    file=sys.stderr,
                )
            agent.workspace = new_workspace
        new_model = getattr(args, "model", None)
        if new_model is not None:
            agent.model = _agent_model_or_exit(new_model, cfg, args.name, new_backend)
        if new_backend is not None and new_backend != (agent.acp_backend or ""):
            # The stored pins are re-judged as the crew editor re-judges them: a
            # model the new harness cannot serve would refuse every session.
            if new_model is None and agent.model:
                _agent_model_or_exit(agent.model, cfg, args.name, new_backend)
            if agent.worker_model:
                _agent_model_or_exit(
                    agent.worker_model, cfg, args.name, new_backend, for_workers=True
                )
        if new_backend is not None:
            agent.acp_backend = new_backend
        new_label = getattr(args, "display_name", None)
        if new_label is not None:
            try:
                agent.display_name = check_crew_label(args.name, new_label.strip(), cfg.agents)
            except MemberNameError as exc:
                print(f"Error: invalid display name ({exc})", file=sys.stderr)
                sys.exit(1)
        try:
            changed_fields = {
                field
                for field in ("kiro_agent", "workspace", "display_name", "model")
                if getattr(args, field, None) is not None
            }
            if new_backend is not None:
                changed_fields.add("acp_backend")
            if new_workspace is None:
                changed_fields.discard("workspace")
            if agent.memory_store != prior_memory_store:
                changed_fields.add("memory_store")
            persist_member_config(
                cfg,
                args.name,
                expected_store=prior_memory_store,
                changed_fields=changed_fields,
            )
        except BaseException as exc:
            if not isinstance(exc, (OSError, UnknownMemoryStore)):
                raise
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        if new_label is not None:
            shown = agent.display_name or args.name
            print(f"Updated agent: {args.name} (display name: {shown})")
        else:
            print(f"Updated agent: {args.name}")
        if new_model is not None:
            print(f"Model: {agent.model or '(inherit)'}")
        if new_backend is not None:
            print(f"Harness: {agent.acp_backend or '(inherit)'}")

    elif action == "delete":
        if args.name not in cfg.agents:
            print(f"Error: agent '{args.name}' not found", file=sys.stderr)
            sys.exit(1)
        if args.name == cfg.default_agent:
            print(
                f"Error: cannot delete default agent '{args.name}'",
                file=sys.stderr,
            )
            sys.exit(1)

        # The teardown below removes the crew's goal check-in jobs from the cron store,
        # which a sandboxed process cannot write; refuse before the delete commits.
        from kiro_crew.cron_service.store_location import sandbox_store_refusal

        refusal = sandbox_store_refusal(
            "kirocrew agent delete", "Run it from your own terminal, outside the sandbox."
        )
        if refusal:
            print(refusal, file=sys.stderr)
            sys.exit(1)

        bound_template = ""

        def _mutate_agent_delete(doc: dict) -> dict:
            nonlocal bound_template
            agents = coerce_dict_section(doc, "agents")
            if args.name not in agents:
                raise _CliConflict(f"agent '{args.name}' not found")
            # Re-check the default in-lock, at the authoritative TOP-LEVEL key
            # (loader reads `data.get("default_agent")`); the agent-section
            # key is the migration-era location and is checked as well.
            agent_section = doc.get("agent")
            if doc.get("default_agent") == args.name or (
                isinstance(agent_section, dict) and agent_section.get("default_agent") == args.name
            ):
                raise _CliConflict(f"cannot delete default agent '{args.name}'")
            # The PERSISTED binding, read in the same lock as the delete: the
            # private-copy cleanup needs it to prove the copy was this crew's.
            entry = agents[args.name]
            bound = entry.get("kiro_agent") if isinstance(entry, dict) else ""
            bound_template = bound if isinstance(bound, str) else ""
            from kiro_crew.member_memory_adopt import stamp_former_owner

            kept[:] = [stamp_former_owner(doc, entry, args.name)]
            del agents[args.name]
            return doc

        kept: list[str | None] = []

        # Same best-effort drop as the dashboard delete route, and in the same
        # place: AFTER the registry write has committed and still INSIDE its
        # lock. After the commit, so a config write that fails leaves the
        # membership as it was (the crew stays, on its team); inside the lock,
        # so a same-name create in another process (which needs this lock)
        # cannot land between the delete and the drop. A stale team entry is
        # hidden by every reader and never turns a committed delete into a
        # failure; the recreate-under-the-same-name harm is closed on the
        # create path (release_name), not here.
        def _drop_from_team() -> None:
            from kiro_crew.member_memory_adopt import stop_copies_of_deleted

            crew_teams.drop_member(args.name)
            # The copies into the kept store end after the commit too.
            for store in kept:
                stop_copies_of_deleted(store)

        # The teardown runs under the same namespace hold as the delete: a
        # same-name create in another process needs that hold too, so it cannot
        # land a new avatar or private copy that the teardown would then remove.
        with memory_store_namespace_lock():
            _locked_config_write(_mutate_agent_delete, after_write=_drop_from_team)
            print(f"Deleted agent: {args.name}")
            cleaned = _remove_deleted_agent_leftovers(args.name, cfg, bound_template)
        if not cleaned:
            sys.exit(1)

    elif action == "reset-model":
        _agent_reset_model(args)

    elif action == "pin":
        from kiro_crew.cli_agent_pin import agent_pin

        agent_pin(args)

    else:
        # No sub-action or an unknown one: a usage error. Print to stderr and
        # exit 2, the argparse convention, so a script does not read 0 after a
        # typo.
        print(
            "Usage: kirocrew agent {list|create|update|delete|pin|validate|reset-model}",
            file=sys.stderr,
        )
        sys.exit(2)


#: How a failed teardown step names what it could not remove.
_LEFTOVER_FAILED = {
    "avatar": "the avatar",
    "goal check-in": "the goal check-ins",
    "page refresh job": "the page refresh jobs",
    "worktree": "the worktrees",
    "private template copy": "the private template copy",
}


def _remove_deleted_agent_leftovers(name: str, cfg: KiroCrewConfig, bound_template: str) -> bool:
    """Run the dashboard delete's teardown for a crew the CLI just deleted.

    The same ``_remove_member_leftovers`` the ``DELETE /api/agents/{name}`` route
    runs, so both deletes take the avatar, goal check-ins, worktrees and private
    template copy. Prints one line per thing removed or kept and one stderr line
    per step that failed; every step runs either way. Returns False when any
    step failed, so the caller exits non-zero over a delete that has committed.
    """
    import asyncio

    from kiro_crew.config import config_dir
    from kiro_crew.cron import CronService
    from kiro_crew.dashboard.handlers.agents import _remove_member_leftovers

    report: list[tuple[str, str, str]] = []
    crons = None
    try:
        crons = CronService(base_dir=config_dir())
    except Exception:  # noqa: BLE001 - the other steps still run
        report += [("failed", "goal check-in", ""), ("failed", "page refresh job", "")]
    report += asyncio.run(_remove_member_leftovers(name, cfg, bound_template, crons, "cli"))
    ok = True
    for outcome, kind, detail in report:
        shown = f": {safe_terminal_line(detail)}" if detail else ""
        if outcome == "failed":
            print(f"Error: could not remove {_LEFTOVER_FAILED[kind]} of '{name}'", file=sys.stderr)
            ok = False
        else:
            print(f"{outcome.capitalize()} {kind}{shown}")
    return ok


def _agent_reset_model(args: argparse.Namespace) -> None:
    """Clear an agent spec's pinned model (``kirocrew agent reset-model``).

    The explicit, narrow way back to the shipped default model. It exists
    because ownership of a spec's ``model`` cannot be inferred: a value an older
    build's propagation wrote and one the user typed in by hand are
    byte-identical on disk, so nothing may reclassify a pin behind the user's
    back. Before this, the only ways out were the dashboard's Agent Templates
    editor (clear the model) and ``kirocrew setup --clean``, which also
    regenerates the whole spec and discards every other customization with it.
    """
    name = getattr(args, "agent", None) or "kirocrew"
    try:
        spec_path, previous = reset_agent_model(name)
    except FileNotFoundError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        sys.exit(1)
    except ValueError as exc:
        # Ambiguous: two specs claim the name and the runtime's choice between
        # them is undefined, so resetting either could strip the wrong one.
        print(f"❌ {exc}", file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        print(f"❌ Could not write the agent spec: {exc}", file=sys.stderr)
        sys.exit(1)

    if previous:
        # repr on BOTH the model and the path. Neither is trusted input: an
        # installed app writes specs into the agents directory and a cloned
        # repository can ship one, so an OSC/ANSI sequence can arrive in the
        # `model` value AND in the FILENAME -- the declared-name scan returns
        # whichever file declares the requested name, so its path is attacker-
        # shaped even though *name* itself is grammar-validated.
        print(f"✅ Cleared {name}'s pinned model ({previous!r}) in {str(spec_path)!r}")
    else:
        print(f"✅ {name} had no pinned model in {str(spec_path)!r}")
    if name == "kirocrew":
        # The order the rebuild of the main spec takes them in. Read here: the
        # facade's inventory of module-level imports is frozen.
        from kiro_crew.agent import _user_overrides_path

        print("   Restart the gateway to apply. It then takes the first of these that is set:")
        print("   the global agent.model (unless auto), the model in")
        print(f"   {str(_user_overrides_path())!r}, the shipped default.")
        return
    print("   It now tracks the shipped default; restart the gateway to apply.")
