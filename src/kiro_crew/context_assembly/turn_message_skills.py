"""A turn's triggered skills: which skills its words load, as bodies or pointer lines.

Part of ``turn_message.build_message``, which decides where in the turn they go. A
match injects the skill's full body; an unconfined skill with
``inject_on_trigger: false`` gets a pointer line instead, and so does a body this
session already carries. Confined project skills always take the body path, so
every read stays behind descriptor confinement. Every name callers rebind on
:mod:`kiro_crew.context` is read through it at call time.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

    from kiro_crew.skills import SkillsLoader

logger = logging.getLogger("kiro_crew.context")


#: The built-in skill that drives the ``computer_*`` tools. A turn cannot use it
#: while the session's Computer Use reading is off (no ``kirocrew-computer``
#: server was mounted), so the trigger path neither matches nor offers it then.
_COMPUTER_USE_SKILL = "computer-use"


def _mapped_trigger_keys(
    skills: SkillsLoader, project: str | Path | None, mapped: list[str]
) -> set[str]:
    """The keys a mapped agent's triggers may inject.

    Triggers match and load the copy that wins each key, so a key whose mapped
    copy is not that winner (it carries its own ``mapping_root``) must not
    trigger: it would inject the other copy's body.
    """
    return {
        row["key"]
        for row in skills.scoped_skills(project_dir=project, only=mapped)
        if not row.get("mapping_root")
    }


def prior_turns_reader(
    self: Any, session_key: str | None, exclude_last_n: int
) -> Callable[[], list[dict]]:
    """A reader of the session's last messages, for a decision point that may send them.

    A bounded tail read of the transcript, role and content only. A callable, so a point
    pays for it only after its gate check. *exclude_last_n* drops the current message if it
    is already flushed. Roles are restricted at the read, so tool output is never projected.
    """

    def read() -> list[dict]:
        from kiro_crew.decisions.points import HISTORY_ROLES, MAX_HISTORY_MESSAGES

        if not session_key or self.conversation_log is None:
            return []
        return self.conversation_log.recent(
            session_key,
            max_messages=MAX_HISTORY_MESSAGES,
            roles=HISTORY_ROLES,
            exclude_last_n=exclude_last_n,
        )

    return read


def append_triggered_skills(
    self: Any,
    parts: list[str],
    *,
    text: str,
    skill_trigger_text: str | None,
    trigger_skills: tuple[str, ...] | None,
    agent: str | None,
    is_custom: bool,
    minimal_context: bool,
    session_key: str | None,
    is_new_session: bool,
    resumed: bool,
    needs_reinjection: bool | None,
    project: str | None,
    template_dir: str | None,
    provider_type: str | None,
    exclude_last_n: int,
    skill_bodies_session: str | None,
) -> None:
    """Append this turn's triggered skill bodies and pointer lines to *parts*.

    *self* is the ``ContextBuilder``; the other values are ``build_message``'s own.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.skill_runtime.listing import escape_surrogates

    # Triggered skills (not for custom agents). A match injects the full body; an
    # unconfined skill with `inject_on_trigger: false` gets a pointer line instead.
    # Confined project skills always take the body path so every read stays behind
    # descriptor confinement.
    #
    # Triggers read `skill_trigger_text` when given, else the turn text. Empty
    # means the person wrote nothing this turn, so Kiro Crew's own words
    # ("do NOT restart from scratch") cannot load a skill.
    trigger_text = text if skill_trigger_text is None else skill_trigger_text
    from kiro_crew import worker_trigger_skills

    # A worker's conductor-chosen list turns matching on for it, over those keys only.
    listed = worker_trigger_skills.listed_for(agent, trigger_skills)
    if (not is_custom or listed is not None) and not minimal_context and trigger_text:
        # A skill for a feature the backend did not mount describes tools the turn
        # cannot call. Same per-session reading as the prompt's Computer Use block.
        # A fresh session re-takes it here, since a prompt without the block's
        # token never would; a resume re-took it above.
        unusable = (
            ()
            if self._session_computer_use_gate(
                session_key or "", refresh=is_new_session and not resumed
            )
            else (_COMPUTER_USE_SKILL,)
        )

        # Jev (skills.select): when on, one pick REPLACES the trigger match. It is
        # handed to the loader so its single SEL row records the set actually
        # injected (an empty pick too), and it takes the same body/pointer,
        # confinement and audit path. The bounded wait is paid on THIS thread:
        # `build_message` runs only under `run_in_embed_pool`, so the captured
        # loop runs only the `decide` await.
        def select() -> list[str] | None:
            from kiro_crew.decisions.points.skills_select import selected_skills

            return selected_skills(
                self.skills,
                trigger_text,
                project,
                session_key=session_key,
                loop=self._decisions_loop,
                history_source=prior_turns_reader(self, session_key, exclude_last_n),
                unusable=unusable,
                only=listed,
            )

        # The agent's spec is found where its template lives (template_dir for
        # a sub-agent with no project); its mapping only narrows the triggered
        # set, which, like scoped_skills, reads from *project* alone.
        template_root = project or template_dir
        if listed is not None:
            # The list lives on a line the worker can write, so it is held to the
            # session's own scope, as skill_search reads it, before the match and
            # its audit row.
            listed = worker_trigger_skills.in_session_scope(
                self.skills,
                listed,
                session_key=session_key or "",
                agent=agent or "",
                project_dir=project,
                scope_root=template_root,
                provider_type=provider_type,
            )
        triggered = self.skills.get_triggered_skills(
            trigger_text, project_dir=project, select=select, unusable=unusable, only=listed
        )
        mapped: list[str] = []
        if triggered:
            from kiro_crew.agent_discovery import SkillScopeResolutionError

            try:
                # Strict, as skill_search is: a scope that cannot be read
                # admits no triggered skill rather than every one.
                pinned = ctx.pinned_skill_globs(session_key, project_dir=template_root, strict=True)
                if pinned is not None:
                    mapped = pinned
                elif agent:
                    # The session key names a Bot's worker's crewmate, whose
                    # merged spec holds the worker's mapping.
                    mapped = ctx.agent_skill_globs(
                        agent,
                        project_dir=template_root,
                        strict=True,
                        session_key=session_key or "",
                    )
            except SkillScopeResolutionError as exc:
                logger.warning(
                    "Triggered skills dropped: the skill scope of agent %r cannot be resolved: %s",
                    agent,
                    exc,
                )
                triggered = []
        if mapped:
            allowed = _mapped_trigger_keys(self.skills, project, mapped)
            triggered = [key for key in triggered if key in allowed]
        elif triggered:
            # A session that maps nothing does not take another agent's own skills.
            owned = self.skills._agent_owned_keys(project)
            triggered = [key for key in triggered if key not in owned]

        if triggered:
            enforced, pointer_only = self.skills.split_triggered(triggered, project)
            # Log the split: a pointer the agent never reads leaves no other trace.
            logger.info(
                "Triggered skills: %s (bodies=%s pointers=%s)",
                escape_surrogates(", ".join(triggered)),
                escape_surrogates(", ".join(enforced) or "-"),
                escape_surrogates(", ".join(pointer_only) or "-"),
            )
            # (skill_key, stripped_body, body_sha256), collected first so the
            # dedup decision runs once as a single guarded transaction.
            loadable: list[tuple[str, str, str]] = []
            for name in enforced:
                # Pass the project: a matched project skill loads as None
                # without it. Its read goes through the containment-checked reader.
                content = self.skills.load_visible_skill(name, project)
                if content:
                    stripped = self.skills.strip_frontmatter(content)
                    # Keyed by the body's hash, so an edited skill re-injects.
                    digest = hashlib.sha256(stripped.encode("utf-8")).hexdigest()
                    loadable.append((name, stripped, digest))
            # Demote bodies already sent this session to a pointer and record
            # the rest; a fresh or re-injected window resets the record.
            # Confined project skills have no pointer form (trigger_hint omits
            # them), so they are never demoted and always re-inject.
            confined = self.skills.confined_triggered(
                [name for name, _stripped, _digest in loadable], project
            )
            demote = self._dedup_triggered_bodies(
                skill_bodies_session,
                agent,
                reset=is_new_session or needs_reinjection,
                candidates=[
                    (name, digest) for name, _stripped, digest in loadable if name not in confined
                ],
            )
            demoted: list[str] = []
            for name, stripped, _digest in loadable:
                if name in demote:
                    # Already in the window: pointer line, and no recorded use.
                    demoted.append(name)
                    continue
                safe_name = ctx._neutralize_structural_markers(name)
                safe_name = escape_surrogates(safe_name.replace("\r", " ").replace("\n", " "))
                safe_stripped = ctx._neutralize_structural_markers(stripped)
                parts.append(f"[Skill: {safe_name}]\n{safe_stripped}\n[End of skill]\n\n")
                # Only a delivered body earns weight in the hotness ledger.
                self.skills._record_use(name)
            # A demoted body still tells the agent the skill applies: hand
            # it the same pointer line an `inject_on_trigger: false` skill
            # gets, preserving match order (enforced before opted-out).
            hint = self.skills.trigger_hint(demoted + pointer_only, project)
            if hint:
                parts.append(ctx._neutralize_structural_markers(hint))
            # The matcher's `skill_trigger` row is written before this dedup and
            # still names a demoted body as delivered. When a demotion happened,
            # add a row naming what the prompt actually carries.
            if demoted:
                delivered_bodies = [
                    name for name, _stripped, _digest in loadable if name not in demote
                ]
                pointers = demoted + pointer_only
                cap = self._SKILL_DELIVERY_AUDIT_NAMES
                name_len = self._SKILL_DELIVERY_AUDIT_NAME_LEN

                def _capped(names: list[str]) -> tuple[str, int]:
                    # At most ``cap`` names of ``name_len`` chars each, plus
                    # the dropped count so a truncated row reads as truncated.
                    kept = [n[:name_len] for n in names[:cap]]
                    return ",".join(kept), max(0, len(names) - cap)

                bodies_s, bodies_omitted = _capped(delivered_bodies)
                pointers_s, pointers_omitted = _capped(pointers)
                demoted_s, demoted_omitted = _capped(demoted)
                ctx.sel().log_tool_invocation(
                    session_key="skills",
                    tool_name="skill_delivery",
                    tool_kind="permission",
                    outcome="triggered",
                    metadata={
                        "bodies": bodies_s,
                        "pointers": pointers_s,
                        "demoted": demoted_s,
                        "bodies_omitted": str(bodies_omitted),
                        "pointers_omitted": str(pointers_omitted),
                        "demoted_omitted": str(demoted_omitted),
                    },
                )
