"""Member inclusion: the member identity section and the V2 essentials envelope.

A member's prompt is built from four layers with distinct owners -- the derived
``[MEMBER IDENTITY]``, the product protocol ``[HOW YOU WORK]``, the user's
``[PERMANENT RULES]`` and the member's own ``[CURRENT ASSIGNMENT]`` briefing -- and,
for a Memory V2 member, an essentials envelope that carries its persona, project
documents, folder steering and memory anchors. Every variable payload is scrubbed
of member-authority markers before the genuine headers are minted around it.

Which turns receive the section, and when the rules gate runs, is decided by the
``members.member_turn_context`` chokepoint at the call sites in
``ContextBuilder.build_message`` and ``build_session_context``; the desk predicates
(``_desk_withheld``, ``_template_selected_on_member_store``) and the
dispatch-capability gate live in :mod:`kiro_crew.context_assembly.member_gates`.
``ContextBuilder._build_member_section`` and ``_build_v2_essentials`` delegate
here, and this module reaches the section only through the builder, so a patch of
either method applies everywhere.

New member layers and envelope rules belong here.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.context_assembly import agent_spec as _agent_spec
from kiro_crew.context_assembly import inclusion as _inclusion
from kiro_crew.context_assembly import markers as _markers

if TYPE_CHECKING:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.folder_steering import SteeringCollection

logger = logging.getLogger("kiro_crew.context")


def harness_loads_global_steering(provider_type: str | None) -> bool:
    """Whether the harness behind *provider_type* loads ``~/.kiro/steering`` itself.

    Asked of the backend that carries the label
    (``SessionCapabilities.loads_steering_natively``). A label no known backend
    carries, ``None`` and ``""`` answer False.

    shortcut: the harness reads the tree under its Kiro home (``KIRO_HOME``), while
    the essentials read the host ``~/.kiro``; under a relocated ``KIRO_HOME`` the
    two differ, so this answers False and the essentials keep their copy. Drop
    the check once the essentials read the Kiro home's tree.
    """
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.kas_tool_names import backend_of_provider_label
    from kiro_crew.config.paths import kiro_home

    backend = backend_of_provider_label(provider_type)
    if backend is None or not capabilities_for(backend).loads_steering_natively:
        return False
    return os.path.realpath(kiro_home()) == os.path.realpath(Path.home() / ".kiro")


def essential_envelope_cap(allowance: int = 0) -> int:
    """The member essentials ceiling, including generated prompt text."""
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    return ctx.ESSENTIAL_MAX_CHARS + allowance


def _essential_part_cost(source: str, body: str) -> int:
    """The characters one document adds, exactly as ``render_essentials`` renders it."""
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    return (
        len(f"[Essential source: {ctx._neutralize_structural_markers(source)}]\n")
        + len(ctx._neutralize_structural_markers(_markers._scrub_member_payload(body)))
        + 1
    )


def _held_natively(native: dict[str, str], execution_template: str, source: str, body: str) -> bool:
    """Whether the engine's launch record *native* holds *body* for *source* verbatim."""
    return (
        native.get(source) == body or native.get(f"template://{execution_template}#prompt") == body
    )


def _fit_folder_steering_into_envelope(
    documents: list[tuple[str, str]],
    folder_docs: "SteeringCollection | list[tuple[str, str]]",
    *,
    identity: str,
    owner: str,
    allowance: int = 0,
    quiet: bool = False,
) -> list[tuple[str, str]]:
    """The prefix of *folder_docs* that fits the essentials envelope beside *documents*.

    ``render_essentials`` REFUSES an envelope over ``ESSENTIAL_MAX_CHARS`` or
    ``_MAX_DOCUMENTS``, which is right for a member's own essentials. Folder
    steering is operator-pointed guidance the non-member path truncates, so
    documents are admitted in order while both bounds hold and the tail is
    dropped. The cost arithmetic mirrors the renderer part for part, so the
    fitted envelope never reaches its refusal.

    A dropped tail is never silent: ONE extra document
    (``FOLDER_STEERING_OMISSION_SOURCE``) states the counts, and fitted
    documents are given back from the tail until it fits, so the notice is the
    last thing to go. If even a minimal notice does not fit, the turn gets no
    folder steering, logged at warning. *allowance* is ``render_essentials``'s.
    *quiet* logs at debug and records no omission, as the guide fit's does.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    cap = essential_envelope_cap(allowance)
    if isinstance(folder_docs, ctx.SteeringCollection):
        candidates = folder_docs.documents
        ceilings = folder_docs.omissions
    else:
        candidates = folder_docs
        ceilings = []
    try:
        used = len(ctx.render_essentials(documents, identity=identity, allowance=allowance))
    except ctx.MemberEssentialContextError:
        # The member's own essentials already exceed the envelope; the caller's
        # render raises with its own diagnostic. Folder steering adds nothing.
        return []
    count_room = ctx._MAX_DOCUMENTS - len(documents)
    fitted: list[tuple[str, str]] = []
    for source, body in candidates:
        if len(fitted) >= count_room:
            break
        # A folder document's source is a HOST FILENAME an agent can choose, and
        # ``render_essentials`` scrubs member-authority markers from bodies
        # only -- its source labels are trusted member sources. A folder label
        # is not one of those, so it is scrubbed here, before costing, and the
        # scrubbed spelling is what the envelope carries.
        source = _markers._scrub_member_payload(source)
        cost = _essential_part_cost(source, body)
        if used + cost > cap:
            break
        used += cost
        fitted.append((source, body))
    while True:
        dropped = len(candidates) - len(fitted)
        if not dropped and not ceilings:
            return fitted
        # Imported at call time, like every Kiro Crew name an owner reads. Each pass
        # gives back one more document, and the last pass is the one the envelope
        # carries, so a later record replaces this one.
        from kiro_crew import context_omissions

        if not quiet:
            context_omissions.record(
                context_omissions.FOLDER_STEERING,
                "cap",
                omitted=dropped,
                total=len(candidates),
                budget_chars=cap,
            )
        lines = [ctx.render_omission_notice(omission) for omission in ceilings]
        if dropped:
            lines.append(
                f"[FOLDER STEERING OMISSION: {dropped} more document(s) were not loaded -- "
                f"they do not fit beside this member's own essentials. "
                f"The standards above are incomplete.]"
            )
        notice = (ctx.FOLDER_STEERING_OMISSION_SOURCE, "\n".join(lines))
        # The count ceiling bounds the member's OWN declared essentials; the
        # renderer enforces only characters. So the notice alone may take ONE
        # slot past ``count_room``, or a full member would lose folder steering
        # without a trace.
        if used + _essential_part_cost(*notice) <= cap:
            logger.debug(
                "folder steering truncated for member %s: %d of %d documents fit the envelope",
                owner,
                len(fitted),
                len(candidates),
            )
            return [*fitted, notice]
        if not fitted:
            # Nothing left to give back. One last, minimal line: it says only
            # that folder steering exists and was omitted, so the envelope that
            # replaces every prior snapshot never drops the rules in silence.
            minimal = (
                ctx.FOLDER_STEERING_OMISSION_SOURCE,
                "[FOLDER STEERING OMISSION: this folder declares steering that does not fit "
                "beside this member's own essentials; none of it is loaded.]",
            )
            if used + _essential_part_cost(*minimal) <= cap:
                logger.log(
                    logging.DEBUG if quiet else logging.WARNING,
                    "folder steering omitted entirely for member %s: only the minimal notice fits",
                    owner,
                )
                return [minimal]
            logger.log(
                logging.DEBUG if quiet else logging.WARNING,
                "folder steering omitted entirely for member %s: the essentials envelope "
                "has no room even for the omission notice",
                owner,
            )
            return []
        used -= _essential_part_cost(*fitted.pop())


def _fit_member_guides_into_envelope(
    documents: list[tuple[str, str]],
    guides: frozenset[str],
    *,
    identity: str,
    owner: str,
    allowance: int = 0,
    held: frozenset[str] = frozenset(),
    quiet: bool = False,
) -> tuple[list[tuple[str, str]], int]:
    """``(documents, guides left out)`` so an over-budget envelope renders, not refuses.

    Guides (*guides*: every source but the member's core) leave WHOLE from the
    tail of declaration order until the rest plus ONE in-band notice fits; then
    each left-out guide, in declaration order, is given back if it still fits,
    so a guide too large to fit does not take the smaller ones after it out.
    The notice names each left-out guide with its size, or only counts them when
    that is all that fits. A fitting envelope is returned unchanged. A core that
    does not fit beside even the short notice is returned as is, so
    ``render_essentials`` refuses it with its own diagnostic. Nothing is read
    here: a source the readers refused has already raised. *allowance* is
    ``render_essentials``'s.

    *held* names guides the engine already loaded verbatim, which the caller
    passes with empty bodies: they leave only after every other guide, and are
    never named or counted in the notice, since the model has them. *quiet*
    logs at debug and records no omission, for a form the session is not
    expected to receive.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.member_essential_context import ESSENTIAL_OMISSION_SOURCE

    cap = essential_envelope_cap(allowance)
    try:
        used = len(ctx.render_essentials([], identity=identity, allowance=allowance))
    except ctx.MemberEssentialContextError:
        return documents, 0  # the identity alone overflows; the caller's render refuses
    costs = [_essential_part_cost(*document) for document in documents]
    used += sum(costs)
    if used <= cap:
        return documents, 0

    def _named(out: list[int]) -> list[int]:
        return [i for i in out if documents[i][0] not in held]

    def _notice(out: list[int], used: int) -> tuple[str, str] | None:
        """The notice for *out*; ``("", "")`` when only held guides are out."""
        named = _named(out)
        if not named:
            return ("", "") if used <= cap else None
        lead = (
            f"ESSENTIAL CONTEXT INCOMPLETE. {len(named)} guide document(s) for this agent were "
            f"left out of this snapshot because the essential context is limited to {cap} "
            "characters"
        )
        tail = (
            ". They are left out for size, not removed. Do not assume their contents; if one "
            "matters for this task, read the file directly or ask the user."
        )
        listed = ", ".join(
            f"{documents[i][0]} ({len(documents[i][1]):,} characters)" for i in named
        )
        for body in (f"{lead}: {listed}{tail}", lead + tail):
            if used + _essential_part_cost(ESSENTIAL_OMISSION_SOURCE, body) <= cap:
                return (ESSENTIAL_OMISSION_SOURCE, body)
        return None

    out: list[int] = []
    notice = None
    guide_indices = [i for i, (source, _) in enumerate(documents) if source in guides]
    # Taken from the end: every other guide, tail first, then the held headers.
    order = [i for i in guide_indices if documents[i][0] in held] + [
        i for i in guide_indices if documents[i][0] not in held
    ]
    for index in reversed(order):
        out = sorted([*out, index])
        used -= costs[index]
        notice = _notice(out, used)
        if notice is not None:
            break
    if notice is None:
        return documents, 0
    for index in list(out):
        rest = [i for i in out if i != index]
        given_back = _notice(rest, used + costs[index]) if rest else None
        if given_back is not None:
            out, used, notice = rest, used + costs[index], given_back
    named = _named(out)
    if not quiet:
        from kiro_crew import context_omissions

        context_omissions.record(
            context_omissions.MEMBER_GUIDES,
            "cap",
            omitted=len(named),
            total=len(guide_indices),
            budget_chars=cap,
        )
    logger.log(
        logging.DEBUG if quiet or not named else logging.WARNING,
        "essential context for member %s is over its %d-character limit; %d guide(s) left out: %s",
        owner,
        cap,
        len(named),
        ", ".join(f"{documents[i][0]} ({len(documents[i][1])} characters)" for i in named),
    )
    left = set(out)
    kept = [d for i, d in enumerate(documents) if i not in left]
    return kept + ([notice] if notice[0] else []), len(out)


def _prompt(key: str) -> str:
    """Crewmate prompt piece *key* (``kiro_crew/crewmate_prompts.json``).

    Imported at call time: an owner here imports no Kiro Crew module at module
    scope, and the loader reads only the standard library and its JSON file.
    """
    from kiro_crew import crewmate_prompts

    return crewmate_prompts.text(key)


def _fill(key: str, /, **values: str) -> str:
    """:func:`_prompt` with its named placeholders filled (``crewmate_prompts.fill``)."""
    from kiro_crew import crewmate_prompts

    return crewmate_prompts.fill(key, **values)


# Product-owned working protocol for crew members (layer 2 of the member
# system prompt — see ContextBuilder._build_member_section for the layer
# model). Identical for every member; per-member content lives in the
# derived identity layer above it and the rules/briefing layers below it.
_MEMBER_HOW_YOU_WORK_COMMON = _prompt("conductor.how_you_work")

# Item 6 of the working protocol — the briefing-maintenance instruction. Kept
# out of the shared constant because it is only true where layer 4 actually
# injects (``members.member_briefing_supported``): telling a member on a
# platform whose briefing reads fail closed to maintain the section sends it
# into a futile write-then-never-injected loop.
_MEMBER_BRIEFING_ITEM = _prompt("conductor.briefing_item")

# The softened item 6 for platforms where layer 4 is unavailable: name the
# gap and redirect the working-memory habit somewhere that works, instead of
# instructing upkeep of a file that will never be injected.
_MEMBER_BRIEFING_ITEM_UNAVAILABLE = _prompt("conductor.briefing_item_unavailable")

# Item 6 for a crewmate whose sessions mount no built-in that writes files
# (``member_mate_tools.binding_has_file_write``), as every conductor template does
# on purpose (``agent_materialization/conductor_agents.py``). It names the gap and
# keeps working memory in the DM thread. A briefing on disk is still read, but it
# is now the USER's note: it may be out of date and the thread wins. A crewmate
# with the ``kirocrew-mate`` tools writes through ``save_notes`` and never gets
# this item. The text speaks of the TEMPLATE, since a harness that does not
# enforce a spec's ``tools`` (claude, codex) still offers its own writers.
_MEMBER_BRIEFING_ITEM_NO_FILE_TOOLS = _prompt("conductor.briefing_item_no_file_tools")

# Item 7 — the crewmate's own Dashboard page, appended to EVERY briefing variant:
# the gateway renders the tab from the instance store, independent of layer 4.
#
# THE CREWMATE drives its own page, in its own thread: ``_MEMBER_PANEL_GRANTS``
# grants it every tool this item names, and it is the only caller whose identity the
# panel's tools can resolve. They go through ``mcp_core.require_strict_session_key``,
# which resolves the CALLING session and never a parent through a ``/proc`` walk,
# because that walk is how a subagent would reach a page that is not its own. A
# member DM session has that identity. A subagent has no dashboard slot, so the
# gateway refuses each of its dashboard calls (``no_dashboard_slot``,
# ``agent_panel_publish._resolve_publishing_crew``). The item therefore names no
# subagent for page work, the ``kirocrew-dashboard-manager`` one included; a test
# guards it:
# ``test_dashboard_manager_agent.py::test_no_bot_prompt_sends_a_page_job_to_a_subagent``
_MEMBER_DASHBOARD_ITEM = _prompt("conductor.dashboard_item")


# The full protocol: the shared items, the briefing item, and the page item. The
# shape every layer-4-capable platform injects for a member that can write its
# briefing, and the one the behaviour-layer tests pin.
_MEMBER_HOW_YOU_WORK = _MEMBER_HOW_YOU_WORK_COMMON + _MEMBER_BRIEFING_ITEM + _MEMBER_DASHBOARD_ITEM


#: The identity sentence about the crewmate's own record when its sessions load
#: the ``kirocrew-mate`` tools (:func:`member_mate_tools.binding_has_mate_tools`).
_MATE_TOOLS_IDENTITY = _prompt("conductor.mate_tools_identity")

#: The same sentence for a crewmate whose sessions do not load those tools: the
#: user makes each of these changes on the crewmate's own pages.
_NO_MATE_TOOLS_IDENTITY = _prompt("conductor.no_mate_tools_identity")


def _read_goal_block(slug: str, member: str) -> str:
    """The member's goal block (:func:`member_goals.context_block`), or ``""``.

    Total: a goal is not a safety layer, so an unreadable record degrades to no
    goal block rather than aborting the turn the way unreadable rules do.
    """
    from kiro_crew import member_goals

    try:
        return member_goals.context_block(member_goals.read_goals(slug, member))
    except Exception:
        logger.warning("goal record unreadable for %r; injecting no goal", slug, exc_info=True)
        return ""


def _resolve_member(cfg: Any, member: str, *, strict: bool) -> tuple[str, str, Any]:
    """``(slug, config key, config)`` of the member a section is built for.

    *strict* takes *member* as a persisted member ID only; otherwise a configured
    name with no ID resolves by its slug, and anything else as an ID. Raises
    ``MemberSlugError`` or ``ValueError`` when it does not resolve.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.execution_context import member_config_for_id

    if not strict and member in cfg.agents and not getattr(cfg.agents[member], "member_id", ""):
        return ctx.slug_for_name(member), member, cfg.agents[member]
    alias, crew = member_config_for_id(cfg, member)
    return member, alias, crew


def member_soul(member: str, *, member_is_id: bool) -> tuple[str, bool]:
    """``(text, voice)`` of the Soul of the member a turn runs as.

    Resolved as :func:`build_member_section` resolves it (*member_is_id* is its
    ``strict``), so a turn whose member section carries no Soul is never told its
    Soul replaces the reply style. ``("", False)`` for no member, one that does not
    resolve, or one with no Soul of its own. Blocking file IO.
    """
    if not member:
        return "", False
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.config import load_memo
    from kiro_crew.members import read_member_soul

    try:
        slug, name, _crew = _resolve_member(
            load_memo.memoized("context.config", ctx.KiroCrewConfig.load, lambda c: c),
            member,
            strict=member_is_id,
        )
    except (ctx.MemberSlugError, ValueError):
        return "", False
    text, voice = read_member_soul(slug, name)
    # The section shows the scrubbed text and skips an empty one; a Soul the scrub
    # empties must not drop the reply style with nothing in its place.
    if not _markers._scrub_member_payload(text).strip():
        return "", False
    return text, voice


def _writing_style_crew_shared(dashboard_state: Any) -> bool:
    """Whether the rewrite route refuses this Crew as shared; a mode that cannot be read is yes.

    The read of the route's sharing condition (``handlers.member_restyle._shared``), for
    the owner's principal, so the desk names ``restyle_as_owner`` only where it can answer.
    """
    from kiro_crew.shared_crew.memory_changes import crew_is_shared_strict
    from kiro_crew.shared_crew.owner import owner_principal

    try:
        return crew_is_shared_strict(dashboard_state, owner_principal())
    except Exception:  # noqa: BLE001 - the route refuses an unreadable mode too
        return True


def build_member_section(
    member: str,
    *,
    strict: bool = False,
    include_briefing: bool = True,
    desk_withheld: bool = False,
    dispatch_mounted: bool | None = None,
    briefing_out: list[str] | None = None,
    soul_override: tuple[str, bool] | None = None,
    dashboard_state: Any = None,
    crew_text_out: list[str] | None = None,
    own_library: bool = True,
    own_worker: bool = False,
    session_key: str | None = None,
) -> str:
    """Assemble the four-layer identity for a member's bound execution.

    ``briefing_out``, when given, receives the layer-4 text and the
    ``[DASHBOARD]`` block after it, exactly as they sit in the section, so a
    delivery can acknowledge them apart from the rest: both change on their own,
    the briefing on an edit and the block on every ``dashboard_save``.

    ``crew_text_out``, when given, receives each piece of Kiro Crew's own text
    the identity carries (the Slack seat's brief, the writing-style line), so the
    essentials cap can count it on top as it counts a conductor's charter.

    ``own_library`` is ``mate_worker.is_told_of_own_library`` for the turn: false when its
    documents go to the Global library, and for a delegate on another template.
    ``own_worker`` is ``mate_worker.is_own_worker_execution`` for the turn.

    ``session_key`` is the chat the section is built for: the pinned-memory sentence is
    left out of one that may not pin (``pinned_memory.is_told``). ``None`` names no chat,
    as a Soul or profile save measures the largest section, and keeps the sentence.

    ``dashboard_state`` is the dashboard's state (``ContextBuilder.dashboard_state``),
    handed to the ``[DASHBOARD]`` block so it reads the session folds of the unit
    the Dashboard tab draws; ``None`` reads the slot's newest unit.

    Layer ownership (precedence is the injection order — earlier outranks
    later — with ONE stated exception: layer 3's header explicitly claims
    precedence over the whole section, protocol included, so the user's
    safety boundary is never formally outranked by product prose):

    1. ``[MEMBER IDENTITY]`` — derived from the crew's registered config
       (name, description, triggers). Auto-generated: works even for a
       crew whose description is empty, which is exactly the case that
       needs a floor.
    2. ``[HOW YOU WORK]`` — the product-owned working protocol
       (:data:`_MEMBER_HOW_YOU_WORK`), identical for every member except
       item 6, which follows whether layer 4 is injected and whether the
       member's spec can write its briefing.
    3. ``[PERMANENT RULES]`` — user-owned. Read from the gateway-only
       ``member-records/member-rules/`` directory, so nothing the member runs can
       rewrite it; omitted entirely when the user has not written rules.
    3b. ``[YOUR GOALS]`` — the goals (user-owned, numbered) and the key results'
       text, target and linked goal numbers (no readings, so a reading never
       changes the section), from ``member-records/member-goals/``
       (:mod:`kiro_crew.member_goals`), bounded; omitted when there is none.
    4. ``[CURRENT ASSIGNMENT]`` — member-owned working memory, read
       (capped) from the member's own agent-writable briefing file. A member
       whose spec mounts no built-in that writes files
       (:func:`kiro_crew.member_mate_tools.binding_has_file_write`) still has
       it read, and item 6 and this layer's header tell it that it cannot write
       the file, that only the user edits or deletes it, and that it may be
       out of date.

    ``desk_withheld`` is the verdict of :func:`_desk_withheld` for the turn
    being built: the section is the member's identity and rules ONLY. Layers
    2 and 4 describe how the member runs its own desk — the DM thread — so
    both are withheld, with no placeholder and no briefing read, when no
    caller named this turn as that desk (an ordinary chat that resolved to
    the crew alias, a cron, channel or delegated turn) or when the store runs
    under an explicitly selected template (the desk protocol's "hand
    substantial work to a separate session" item is what a template picked
    to do that work must not be told). Layer 1 stays, minus the sentence
    that describes the DM thread, because the memory the turn reads and
    writes is that member's; layer 3 stays because the user's bounds on a
    member follow its memory, not its surface or template.

    ``dispatch_mounted`` is the live session's ``member_dispatch_mounted``
    (``None`` when no session evidence reached the build). The tracking sentence
    names the ledger tools only where :func:`_member_dispatch_held` also teaches
    the operating-mode block, so a turn is never told to track worker hand-offs
    it cannot make.

    V1 retains its existing optional-layer failure behavior. V2 passes
    ``strict=True`` with a stable member ID, never a configured-name fallback,
    and never suppresses assembly errors. An existing but
    unreadable permanent-rules file aborts both versions. Briefing retains
    its existing bounded reader and explicit truncation notice; privacy or
    memory-scope withholding skips that working-memory layer entirely.

    Blocking file IO inside — callers reach this via ``build_message``,
    which chat paths already run off-loop.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.config import load_memo

    try:
        cfg = load_memo.memoized("context.config", ctx.KiroCrewConfig.load, lambda c: c)
        slug, member, crew = _resolve_member(cfg, member, strict=strict)
    except (ctx.MemberSlugError, ValueError):
        if strict:
            raise
        return ""
    crew_key = member
    # Type-guarded, not just None-guarded: these fields come from an
    # operator-editable JSON file, and a hand-edited non-string value
    # (`"description": 1`) must degrade to the identity floor rather than
    # crash the member's chat turn on `.strip()`.
    _desc = getattr(crew, "description", "") if crew else ""
    _trig = getattr(crew, "triggers", "") if crew else ""
    description = _desc.strip() if isinstance(_desc, str) else ""
    triggers = _trig.strip() if isinstance(_trig, str) else ""
    # The name the user typed and sees, which a rename changes; the key stays.
    # A non-string ``display_name`` reads as none, so the label is the key.
    from kiro_crew.agent_files import member_label

    display = member_label(
        crew_key, crew if isinstance(getattr(crew, "display_name", ""), str) else None
    )
    # Rules are read OUTSIDE the total-degrade guard, deliberately: every
    # other failure degrades this section to an ordinary session, but for
    # the one safety-relevant layer that degrade IS the fail-open — a
    # member the user bounded would keep running with no bounds at all.
    # An unreadable rules file therefore propagates and ABORTS the turn:
    # the member does not run until the user repairs or clears the file.
    # (Missing file still reads as "" — the normal unbounded-by-choice
    # state — and the file is gateway-written atomically, so corruption
    # is an operator-level event, not a routine one.)
    rules = ctx.read_member_rules(slug, member)
    goals = _read_goal_block(slug, member)
    from kiro_crew.members import read_member_soul

    soul, soul_voice = read_member_soul(slug, member) if soul_override is None else soul_override
    from kiro_crew.member_writing_style import read_writing_style

    # Only whether the owner's writing style is in use reaches the section, never its text.
    writing_style = read_writing_style(slug, member)
    writing_style_in_use = writing_style is not None and writing_style.in_use
    from kiro_crew.member_mate_tools import binding_has_file_write, binding_has_mate_tools

    has_mate_tools = binding_has_mate_tools(crew, crew_key)
    # Layer-4 availability decides the briefing read and the wording of item 6 and
    # the placeholder: where the briefing read fails closed (Windows,
    # member_briefing_supported) the section says the layer is unavailable. A turn
    # with the desk withheld reads no briefing at all.
    briefing_ok = include_briefing and not desk_withheld and ctx.member_briefing_supported()
    # Whether the member can keep that layer itself: a file writer in its spec, or
    # the ``kirocrew-mate`` tools (``save_notes``) whatever its template mounts.
    briefing_writable = briefing_ok and (has_mate_tools or binding_has_file_write(crew))
    briefing = ""
    briefing_path = ""
    if briefing_ok:
        try:
            briefing = ctx.read_member_briefing(slug)
            briefing_path = str(ctx.member_briefing_path(slug))
        except Exception:
            if strict:
                raise
            logger.warning(
                "member section degraded to ordinary session for %r", member, exc_info=True
            )
            return ""

    # Every VARIABLE payload is scrubbed before the genuine headers are
    # minted around it — see _MEMBER_MARKER_RES for why this runs at
    # content time rather than in the structural-marker scan.
    member = _markers._scrub_member_payload(member)
    display = _markers._scrub_member_payload(display)
    description = _markers._scrub_member_payload(description)
    triggers = _markers._scrub_member_payload(triggers)
    rules = _markers._scrub_member_payload(rules)
    briefing = _markers._scrub_member_payload(briefing)
    goals = _markers._scrub_member_payload(goals)
    soul = _markers._scrub_member_payload(soul)

    identity = [_fill("conductor.identity_head", name=display, member=member)]
    if description:
        identity.append(_fill("conductor.identity_role", description=description))
    if triggers:
        identity.append(_fill("conductor.identity_remit", triggers=triggers))
    if not desk_withheld:
        # The one identity sentence that describes the DM thread itself: an
        # ordinary chat, a cron turn or a delegate on this member's store is
        # not that thread, so the sentence goes with the desk layers.
        identity.append(_prompt("conductor.dm_thread"))
        # A Slack grant delivers into this thread, and only a tool call answers on
        # Slack: said once here, where a compaction re-injects it.
        from kiro_crew.channel_host.bot_grant import slack_chat_brief

        slack_brief = slack_chat_brief(crew_key)
        if slack_brief:
            identity.append(slack_brief)
            if crew_text_out is not None:
                crew_text_out.append(slack_brief)
        # The member's own record, named here so the model knows the tools exist
        # (Tool Search defers their schemas): what is its to change at once and
        # what is the user's to grant through a card. Only when its sessions
        # actually load them: a spec without the server gets the pages instead.
        mate_tools_identity = _MATE_TOOLS_IDENTITY if has_mate_tools else _NO_MATE_TOOLS_IDENTITY
        # The ledger tools are named only where this chat's spec mounts them
        # (``member_mate_tools.binding_ledger_off_reason``) AND the operating-mode
        # block is taught: its sentence is about tasks handed to workers, which a turn
        # without the ``session_*`` tools cannot hand (``_member_dispatch_held``, the
        # same verdict ``session_start`` gives that block).
        from kiro_crew.member_mate_tools import (
            LEDGER_OFF_CONFIG,
            LEDGER_OFF_UNREADABLE,
            binding_ledger_off_reason,
        )

        off = binding_ledger_off_reason(crew)
        tracking = (
            "conductor.tracking_ledger"
            if not off and ctx._member_dispatch_held(dispatch_mounted, cfg, crew_key)
            else "conductor.tracking"
        )
        off_key = {
            LEDGER_OFF_UNREADABLE: "conductor.tracking_off_unreadable",
            LEDGER_OFF_CONFIG: "conductor.tracking_off_config",
        }.get(off)
        identity.append(
            mate_tools_identity
            + _prompt(tracking)
            # Fail closed but never silently (owner decision in docs/decisions, cases N3 and N4).
            + (_prompt(off_key) if off_key else "")
        )
        if (
            has_mate_tools
            and writing_style_in_use
            and not _writing_style_crew_shared(dashboard_state)
        ):
            # Names ``restyle_as_owner``. The tool is listed in every Bot's own chat
            # and refuses ``writing_style_off`` until the style is in use and
            # ``writing_style_shared`` on a shared Crew, so only this line follows the
            # record and the sharing mode.
            line = _prompt("conductor.writing_style_line")
            identity.append(line)
            if crew_text_out is not None:
                crew_text_out.append(line)

    parts = ["\n".join(identity)]
    if not desk_withheld:
        parts.append("\n\n")
        parts.append(
            _MEMBER_HOW_YOU_WORK
            if briefing_writable
            # Item 7 rides on every variant: the Dashboard tab is rendered by the
            # gateway from the instance store, so it exists on a platform whose
            # briefing reads fail closed, and for a member that cannot write its
            # briefing, exactly as it does anywhere else.
            else _MEMBER_HOW_YOU_WORK_COMMON
            + (
                _MEMBER_BRIEFING_ITEM_NO_FILE_TOOLS
                if briefing_ok
                else _MEMBER_BRIEFING_ITEM_UNAVAILABLE
            )
            + _MEMBER_DASHBOARD_ITEM
        )
        # One sentence on pinned memory while it is on and this chat may pin.
        from kiro_crew import pinned_memory

        if (
            pinned_memory.configured_mode() != pinned_memory.MODE_OFF
            if session_key is None
            else pinned_memory.is_told(session_key)
        ):
            parts.append(_prompt("conductor.pinned_memory_item"))
        # Every crewmate-only concept and tool, named once in one compact block.
        parts.append(_prompt("conductor.crew_log_section"))
    # Only a Bot with a member id has a knowledge library of its own; without one
    # its documents go to the Global library, so it is told nothing of this.
    row_member_id = getattr(crew, "member_id", "")
    if own_library and row_member_id:
        parts.append(_prompt("worker.knowledge" if own_worker else "conductor.knowledge_item"))
        if crew_text_out is not None:
            crew_text_out.append(parts[-1])
    if rules:
        # The header names what it outranks. Without the protocol layer there
        # is no "working protocol above" to name, so that clause goes with it.
        outranked = "" if desk_withheld else _prompt("conductor.rules_outranks_protocol")
        parts.append(_fill("conductor.rules_head", outranked=outranked) + rules)
    if goals:
        readings = _prompt(
            "conductor.goal_readings_tools"
            if has_mate_tools
            else "conductor.goal_readings_no_tools"
        )
        parts.append(_fill("conductor.goals_head", readings=readings) + goals)
    if soul:
        # Below the rules and goals, so both outrank it; data the user wrote, not a
        # rule. With its voice switch on, the turn leaves out the global reply style
        # (member_soul_voice), and the header says the Soul takes its place.
        voice = _prompt("conductor.soul_voice") if soul_voice else ""
        parts.append(_fill("conductor.soul_head", voice=voice) + soul)
    # Where the span a delivery acknowledges apart begins: the briefing, else the
    # ``[DASHBOARD]`` block. Nothing is appended between the two.
    volatile_from: int | None = None
    if briefing_writable:
        parts.append(
            _fill("conductor.assignment_head", briefing_path=str(briefing_path))
            + (briefing if briefing else _prompt("conductor.assignment_empty"))
        )
        volatile_from = len(parts) - 1
    elif briefing_ok:
        # Read, but not the member's to write, so the header says whose file it
        # is now: it names the file, so a member can point the user at a stale
        # one, and says it may be out of date, because a briefing written before
        # the member lost its file tools stays injected until the user changes
        # it. The empty placeholder carries no invitation to start one.
        parts.append(
            _fill("conductor.assignment_head_read_only", briefing_path=str(briefing_path))
            + (briefing if briefing else _prompt("conductor.assignment_empty_read_only"))
        )
        volatile_from = len(parts) - 1
    elif desk_withheld:
        # No layer 4 and no placeholder: placeholders speak to a member AT ITS
        # DESK, and a turn off the desk has no layer 4 to miss. Its memory scope
        # is stated as for any non-member session ([CONTEXT SCOPE]). Ordered
        # before the scope arm so a withheld memory group cannot mint a
        # placeholder naming a layer the delegate never has.
        pass
    elif not include_briefing:
        parts.append(_prompt("conductor.assignment_withheld"))
    else:
        parts.append(_prompt("conductor.assignment_unavailable"))
    if not desk_withheld:
        # The page in force, the member's fields, and a pointer to its upkeep
        # skill. Rides with item 7 so it is re-injected after a compaction; the
        # detail stays behind `dashboard_fields` and the skill, since this block
        # is paid for on every build.
        from kiro_crew import dashboard_agentic

        dashboard = dashboard_agentic.turn_block(slug, member, state=dashboard_state)
        if dashboard:
            parts.append("\n\n" + dashboard)
            if volatile_from is None:
                volatile_from = len(parts) - 1
    if briefing_out is not None and volatile_from is not None:
        briefing_out.append("".join(parts[volatile_from:]))
    parts.append("\n[END MEMBER IDENTITY]\n\n")
    return "".join(parts)


def build_v2_essentials(
    builder: ContextBuilder,
    memory_store: str | None,
    *,
    member: str,
    member_is_id: bool,
    project: str | None,
    template_dir: str | None = None,
    workspace: str | None,
    blocks_reads: bool,
    context_groups: frozenset[str] | None,
    profile_overrides: dict[str, str] | None,
    native_documents: dict[str, str] | None,
    native_envelope_out: list[str] | None,
    execution_template: str,
    member_template: str,
    conditional_index: bool,
    trigger_text: str,
    steering_dirs: tuple[str, ...],
    desk_withheld: bool,
    provider_type: str | None,
    dispatch_mounted: bool | None = None,
    briefing_out: list[str] | None = None,
    loads_project_memory: bool = False,
    user_memory_loaded: frozenset[str] = frozenset(),
    soul_override: tuple[str, bool] | None = None,
    own_library: bool = True,
    own_worker: bool = False,
    recalls: bool = True,
    session_key: str | None = None,
) -> str:
    """Refresh complete member essentials without opening learned memory.

    ``recalls`` says whether the session's agent can call ``memory_recall``; the
    on-demand memory note names it and is left out otherwise.

    ``soul_override``, when given, is a Soul save's candidate ``(text, voice)``,
    built in place of the stored Soul so the save can be refused when it would
    push the envelope over its cap.

    ``briefing_out``, when given, receives the member's ``[CURRENT ASSIGNMENT]``
    and ``[DASHBOARD]`` text as rendered inside the returned envelope.

    ``desk_withheld`` is :func:`_desk_withheld`'s verdict for the turn being
    built and is handed to the member-section builder unchanged: the
    envelope keeps the member's identity, rules, documents and anchors, and
    withholds only the desk protocol and briefing.

    ``provider_type`` names the harness serving the session. Only kiro-cli
    (``SessionCapabilities.inherits_kiro_default_resources``) honours
    ``chat.disableInheritingDefaultResources``,
    so its verdict is read once here, where the harness is known, and handed
    to every consumer; no consumer reads the setting itself. ``None`` means
    the harness is not known to be kiro-cli, so the opt-out is not read and
    the snapshot keeps inheriting: a caller that omits it can never drop the
    global steering on a harness that has nothing delivering it instead.

    ``template_dir`` is a directory whose ``.kiro/agents`` is searched for the
    templates when ``project`` is ``None``; no project guide is read from it.

    ``loads_project_memory`` is the live provider's record that the session loads
    the project's memory files (``LLMProvider.loads_project_memory``). With
    ``provider_type`` it decides whether the harness reads ``<project>/AGENTS.md``
    itself, the same answer the steering load takes, and the snapshot then leaves
    that file out. ``user_memory_loaded`` names the user's own memory files
    Claude Code loaded (``LLMProvider.user_memory_loaded``): a guide that is one of them
    is left out, a core document never is.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.member_essential_context import (
        MemberEssentialContextError,
        _readable_project,
        documents_for_member,
        member_context_identity,
        render_essentials,
    )
    from kiro_crew.memory import _DEFAULT_PREFERENCES, _DEFAULT_PROJECTS
    from kiro_crew.steering_selection import message_paths

    owner, template = member_context_identity(member, member_is_id=member_is_id)
    template = member_template or template
    if not owner:
        return ""
    # Same config intersection as build_session_context, so a group the operator
    # disabled is withheld here too.
    #
    # EXCEPT with profile_overrides, which makes this a VALIDATOR
    # (_validate_private_profile_update): it must see the full candidate set, or
    # a profile over the combined cap would save while injection is off and then
    # break every later member build.
    if profile_overrides is None:
        context_groups = ctx._config_scoped_groups(context_groups)
    reads = not blocks_reads and _inclusion._group_included(
        context_groups, _inclusion.CONTEXT_GROUP_MEMORY
    )
    include_project = not blocks_reads and _inclusion._group_included(
        context_groups, _inclusion.CONTEXT_GROUP_PROJECT
    )
    briefing: list[str] = []
    crew_text: list[str] = []
    identity = builder._build_member_section(
        owner,
        strict=True,
        include_briefing=reads,
        desk_withheld=desk_withheld,
        dispatch_mounted=dispatch_mounted,
        briefing_out=briefing,
        soul_override=soul_override,
        crew_text_out=crew_text,
        own_library=own_library,
        own_worker=own_worker,
        session_key=session_key,
    )
    # A validation pass measures the largest envelope any harness can build,
    # so it keeps inheritance and never reads kiro-cli's opt-out. On a normal
    # turn, the setting changes what a member loads only on a session
    # kiro-cli serves: every other harness keeps inheriting. Read once, where
    # the project group applies, and pass the verdict to the snapshot and the
    # folder-steering dedup below so the two cannot disagree.
    inherits_default_resources = True
    if (
        profile_overrides is None
        and include_project
        and ctx.label_inherits_kiro_defaults(provider_type)
    ):
        inherits_default_resources = ctx.member_inherits_default_resources(project)
    # A harness that loads the global steering tree itself would get it twice
    # if the snapshot sent it too. A validation pass keeps it, as it keeps
    # inheritance.
    loads_global_steering = (
        profile_overrides is None
        and include_project
        and harness_loads_global_steering(provider_type)
    )
    # ``None`` for a WSL folder whose files the essentials leave out, so none is opened here.
    readable_project = _readable_project(project)
    # A validation pass keeps the file, as it keeps inheritance.
    reads_agents_md = (
        profile_overrides is None
        and include_project
        and _agent_spec.harness_reads_agents_md(
            provider_type, readable_project, loads_project_memory=loads_project_memory
        )
    )
    # The member's CORE (persona prompt, SOUL.md, context settings, the
    # profile anchors and recall note appended below) is never left out; every
    # other document the readers return is a guide the fit below may drop whole.
    core_sources: set[str] = set()
    # A prompt Kiro Crew writes for its own agent (a conductor's charter) is not
    # the user's to trim, so it rides on top of the cap the rest shares.
    generated_sources: set[str] = set()
    # A Bot with a Soul of its own has it in its member section, so the folder's
    # SOUL.md (shared by every Bot working there) is left out for it.
    project_soul = not (
        soul_override if soul_override is not None else member_soul(owner, member_is_id=True)
    )[0]
    documents = documents_for_member(
        template,
        project,
        conditional_index=conditional_index,
        context_settings=True,
        trigger_text=trigger_text,
        include_project=include_project,
        inherits_default_resources=inherits_default_resources,
        harness_reads_agents_md=reads_agents_md,
        harness_loads_global_steering=loads_global_steering,
        core_sources_out=core_sources,
        generated_sources_out=generated_sources,
        template_dir=template_dir,
        project_soul=project_soul,
    )
    if execution_template and execution_template != template:
        sources = dict(documents)
        for source, body in documents_for_member(
            execution_template,
            project,
            conditional_index=conditional_index,
            context_settings=True,
            trigger_text=trigger_text,
            include_project=include_project,
            inherits_default_resources=inherits_default_resources,
            harness_reads_agents_md=reads_agents_md,
            harness_loads_global_steering=loads_global_steering,
            core_sources_out=core_sources,
            generated_sources_out=generated_sources,
            template_dir=template_dir,
            project_soul=project_soul,
        ):
            if source in sources and sources[source] != body:
                raise MemberEssentialContextError(
                    f"Essential source {source}: changed during preparation"
                )
            # A pointer wins over the other template's body, whose template lacked the longer
            # name the message spells; a core body, such as a persona file, stays beside it.
            guide = source.removesuffix("#selection")
            if guide not in core_sources:
                if source == guide and f"{guide}#selection" in sources:
                    continue
                if source != guide:
                    sources.pop(guide, None)
            sources[source] = body
        documents = list(sources.items())
    message_paths.cache_clear()  # every guide has read the message: keep none of it
    # A guide Claude Code loads itself from ``~/.claude/rules`` would reach
    # the member twice. A validation pass keeps it, as it keeps inheritance.
    if profile_overrides is None and include_project:
        from kiro_crew.platform_compat_links import strip_extended_length_prefix

        harness_loaded = _agent_spec.claude_loaded_user_files(
            provider_type, readable_project, user_memory_loaded=user_memory_loaded
        )
        documents = [
            (source, body)
            for source, body in documents
            if source in core_sources
            or not os.path.isabs(source)
            or strip_extended_length_prefix(Path(source).resolve()) not in harness_loaded
        ]
    # Folder steering rides INSIDE the member's essentials envelope, after the
    # template/project documents (which keep precedence) and before the memory
    # files; the native envelope keeps their bodies (none is host-native). The
    # envelope's bounds (64 documents, ``ESSENTIAL_MAX_CHARS``) are a BUDGET for
    # it, not a fault: a large folder drops its tail rather than abort every
    # member turn. Candidates are collected here and fitted just before render,
    # once the memory documents are known.
    #
    # The ``.kiro/steering`` trees count as delivered only while the snapshot
    # delivered them; under kiro-cli's default-resources opt-out, a folder
    # carries the documents the template did not. Same decision as
    # _render_folder_steering_section.
    guide_sources = frozenset(source for source, _ in documents) - core_sources
    # The guides the engine already loaded, word for word (*native_documents*,
    # the launch record). The native form below carries their headers only, so
    # its fit charges those and never names them as left out. A body that
    # differs from the record is complete text, and so is every guide when
    # there is no record (a resume, a validation pass, a kiro-cli record past
    # its byte gate).
    native = native_documents or {}
    held = frozenset(
        source
        for source, body in documents
        if source in guide_sources and _held_natively(native, execution_template, source, body)
    )
    folder_docs: SteeringCollection = ctx.SteeringCollection()
    folder_insert_at = len(documents)
    if steering_dirs and include_project:
        folder_docs = ctx.collect_folder_steering(
            steering_dirs,
            project=project,
            skip_delivered_roots=inherits_default_resources,
            delivered_sources=(
                tuple(source for source, _ in documents) if not inherits_default_resources else ()
            ),
        )
    if reads:
        from kiro_crew.memory_stores import memory_store_dir_for

        # Manual anchors are ordinary member documents, independent of DB
        # readiness. Never initialize learned memory to render a persona.
        memory = ctx.MemoryStore(
            workspace=memory_store_dir_for(memory_store or "default"), memory_version=2
        )
        for path, empty in (
            (memory._preferences_file, _DEFAULT_PREFERENCES),
            (memory._projects_file, _DEFAULT_PROJECTS),
        ):
            if profile_overrides is not None and path.name in profile_overrides:
                body = profile_overrides[path.name]
            else:
                try:
                    entry = memory._guarded_entry(
                        path,
                        require_readable=True,
                        missing_ok=False,
                    )
                except OSError as exc:
                    raise MemberEssentialContextError(f"Essential source {path}: {exc}") from exc
                body = entry["content"]
            if body.strip() and body.strip() != empty.strip():
                documents.append((str(path), body))
        if recalls:
            documents.append(
                (
                    "on-demand memory",
                    "For a specific earlier fact, decision or experience, call memory_recall "
                    "with a precise question. Use only the returned relevant snippets and "
                    "their sources. No search runs automatically; skip recall when the "
                    "current conversation already answers the question.",
                )
            )
    # Guides first, then folder steering into what is left. Every guide
    # sits before ``folder_insert_at`` and the notice is appended last, so the
    # insertion point moves back by exactly the number left out.
    allowance = sum(
        _essential_part_cost(source, body)
        for source, body in documents
        if source in generated_sources
    )
    # Kiro Crew's own text in the identity (the Slack seat's brief, the writing-style
    # line) is not the user's: it rides on top of the cap too, so a grant or the
    # switch never fails the desk. Measured from what the identity build inserted,
    # never looked up again.
    allowance += sum(len(ctx._neutralize_structural_markers(text)) + 1 for text in crew_text)

    def _fit(
        documents: list[tuple[str, str]], allowance: int, *, held: frozenset[str], quiet: bool
    ) -> list[tuple[str, str]]:
        documents, left_out = _fit_member_guides_into_envelope(
            documents,
            guide_sources,
            identity=identity,
            owner=owner,
            allowance=allowance,
            held=held,
            quiet=quiet,
        )
        documents = list(documents)
        if folder_docs:
            fitted = _fit_folder_steering_into_envelope(
                documents,
                folder_docs,
                identity=identity,
                owner=owner,
                allowance=allowance,
                quiet=quiet,
            )
            at = folder_insert_at - left_out
            documents[at:at] = fitted
        return documents

    def _header_only(documents: list[tuple[str, str]]) -> list[tuple[str, str]]:
        return [
            (source, "" if _held_natively(native, execution_template, source, body) else body)
            for source, body in documents
        ]

    # The complete form is fitted on full bodies whatever the engine holds: it
    # is what a session that does not hold them receives. When the engine holds
    # some guides, the native form is fitted apart on header-only bodies, and
    # is the one whose drops are reported. The delivery receipt digests both.
    native_fit = bool(held) and native_envelope_out is not None
    complete = _fit(documents, allowance, held=frozenset(), quiet=native_fit)
    native_envelope = ""
    if native_fit:
        native_form = _header_only(documents)
        native_allowance = allowance - sum(
            _essential_part_cost(source, body) - _essential_part_cost(source, header)
            for (source, body), (_, header) in zip(documents, native_form)
            if source in generated_sources
        )
        native_form = _fit(native_form, native_allowance, held=held, quiet=False)
        native_envelope = render_essentials(
            _header_only(native_form), identity=identity, allowance=native_allowance
        )
    envelope = render_essentials(complete, identity=identity, allowance=allowance)
    if briefing_out is not None and briefing:
        # Neutralized as render_essentials neutralizes the identity around it.
        briefing_out.append(ctx._neutralize_structural_markers(briefing[0]))
    if native_envelope_out is not None:
        native_envelope_out.append(
            native_envelope
            or render_essentials(_header_only(complete), identity=identity, allowance=allowance)
        )
    return envelope


def operating_mode_block(agent_label: str, *, ledger: bool = False, one_call: bool = True) -> str:
    """The ``[CREW MEMBER OPERATING MODE]`` block for a member's pinned DM session.

    The member is a CONTROLLER: its DM thread stays the identity/management loop
    while real work runs in worker sessions it dispatches and patrols. The
    ``session_*`` tools this block names arrive as a per-session mount of the
    dashboard session-control server (``members.member_dispatch_session_server``),
    and the server authorizes member callers automatically
    (``dashboard/session_control_parts/caller_access.py``), bounded to sessions the member created
    itself -- so the instructions hold with zero configuration.

    *ledger* is :func:`kiro_crew.member_mate_tools.binding_has_ledger_tools` for
    the crewmate: only then is ``conductor.patrol`` appended, which teaches the
    record-create-bind-seed dispatch for tracked work and the gated
    ``watch="work-ledger"`` patrol with its renewal. Without it the worker report
    is the patrol and no loop is armed. *one_call* is :func:`dispatches_in_one_call`
    (:func:`ledger_rules_block`).
    """
    # The label is the crewmate's config key, a user-written payload: scrub it the
    # way build_member_section scrubs it for [MEMBER IDENTITY], so both blocks
    # name the crewmate identically and neither carries a forged marker.
    block = _fill(
        "conductor.operating_mode", agent_label=_markers._scrub_member_payload(agent_label)
    )
    if ledger:
        block += ledger_rules_block("conductor.patrol", one_call=one_call)
    return block


def dispatches_in_one_call(record: Any) -> bool:
    """Whether Bot *record*'s chats are taught one ``work_dispatch`` call per item.

    Only while its approval mode is ``trust`` (an unset mode opens in trust) after
    the approval-modes policy's clamp, as the thread's seed applies it:
    ``work_dispatch`` is in no Bot grant, so in any other mode each call waits for
    an approval, while the four calls it replaces are pre-approved. Read when the
    prompt renders, so a later change takes effect at the next session start or
    compaction. shortcut: the Profile mode, not a chat's own later mode or one
    turn's grant; a per-turn choice needs a per-turn prompt part.
    """
    from kiro_crew.approval_mode_policy import clamp_session_mode
    from kiro_crew.config.sections_agent_fields import (
        MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE,
        coerce_member_approval_mode,
    )

    mode = coerce_member_approval_mode(getattr(record, "approval_mode", ""))
    return clamp_session_mode(mode or MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE) == "trust"


def operating_mode_part(
    cfg: Any,
    *,
    mode: str,
    session_key: str | None,
    dispatch_mounted: bool | None,
    agent_label: str,
) -> str:
    """:func:`operating_mode_block` for a turn that carries it, or ``""``.

    One gate for both turns that do: the session start, and the first turn after a
    compaction, which drops the block with the rest of the session start. A member's
    pinned DM slot gets it while its session holds the dispatch tools
    (``member_gates._member_dispatch_held``).

    A crewmate's chat runs on the shared conductor template, so *agent_label* names
    that template. The block must name the crewmate, by the same name its
    ``[MEMBER IDENTITY]`` block uses: the config key, not the slug-like ``member_id``.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.crewmate_harness import crewmate_for_session
    from kiro_crew.member_mate_tools import binding_has_ledger_tools
    from kiro_crew.members import DM_SLOT_MODE

    if mode != DM_SLOT_MODE:
        return ""
    crewmate = crewmate_for_session(cfg, session_key)
    if not ctx._member_dispatch_held(dispatch_mounted, cfg, crewmate):
        return ""
    record = cfg.agents.get(crewmate)
    ledger = binding_has_ledger_tools(record)
    return operating_mode_block(
        crewmate or agent_label,
        ledger=ledger,
        one_call=ledger and dispatches_in_one_call(record),
    )


def ledger_rules_block(key: str, *, one_call: bool = True) -> str:
    """Crewmate piece *key* with each placeholder filled by the ledger-conductor rule
    of that name (``agent_parts/spec_prompts.py`` ``_LEDGER_CONDUCTOR_RULES``).

    Those rules are the one copy the root conductor's charter is assembled from as
    well, so a rule both conductors carry cannot drift between them. A placeholder
    that names no rule raises ``KeyError``, so a renamed rule fails at the first
    render rather than reaching a crewmate as a hole. The charter's own outer
    spacing is stripped; the piece lays its rules out itself. Without *one_call*
    the ``dispatch_in_one_call`` rule gives way to ``conductor.four_calls``.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew import crewmate_prompts

    rules = {name: text.strip() for name, text in agent_mod._LEDGER_CONDUCTOR_RULES.items()}
    if not one_call:
        rules["dispatch_in_one_call"] = _prompt("conductor.four_calls")
    return _fill(key, **{name: rules[name] for name in crewmate_prompts.placeholders(key)})


def resolve_turn_owner(
    execution_context: Any,
    session_key: str | None,
    member: str,
    memory_store: str | None,
    blocks_reads: bool,
) -> tuple[Any, str, str, str | None, bool]:
    """``(execution_context, desk_member, member, memory_store, blocks_reads)`` for a turn.

    The caller's ``member=`` names this turn as the member's DESK (the dashboard
    passes it for a ``mode == "member"`` slot only). It decides the desk layers and
    nothing else; the execution record decides whose identity, rules and memory the
    turn carries, and a temporary record withholds every memory read.
    """
    if execution_context is None and session_key:
        from kiro_crew.execution_context import read_session_execution

        execution_context = read_session_execution(session_key)
    desk_member = member
    if execution_context is not None:
        member = execution_context.member_id or (
            execution_context.selection_name if execution_context.selection_kind == "member" else ""
        )
        memory_store = execution_context.store.legacy_name
        blocks_reads = blocks_reads or execution_context.memory_mode == "temporary"
    return execution_context, desk_member, member, memory_store, blocks_reads
