"""What reaches the prompt: the skills directory, required bodies and trigger delivery.

``get_context`` renders the bounded startup directory, or the explicit unbudgeted
legacy reader. On the budgeted path every operator ``always: true`` body is charged
against ``PINNED_SKILL_BODIES_CAP``, and one that cannot fit or load raises rather
than being trimmed. A trusted project's ``always: true`` bodies have their own
budget and are skipped with a warning instead, so a repository cannot fail a session.
``split_triggered`` and ``trigger_hint`` decide how a trigger match is
delivered: a body by default, a one-line pointer for an unconfined skill that
opted out. Matching itself (``SkillsLoader.get_triggered_skills``) lives in
``kiro_crew.skills_selection``.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import re
import sys
import time
from collections.abc import Collection
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from kiro_crew.skill_runtime import listing as _listing

if TYPE_CHECKING:
    from kiro_crew.skills import SkillsLoader

logger = logging.getLogger("kiro_crew.skills")

#: Characters of skipped project ``always: true`` entries kept for the warning,
#: and separately for the in-prompt notice, before the rest are only counted. The
#: keys come from a checked-out repository, which chooses how many there are.
_SKIPPED_PROJECT_KEYS_MAX_CHARS = 2000
#: Characters of each skipped key the warning keeps; the notice keeps whole keys,
#: since a cut key cannot be read back.
_SKIPPED_PROJECT_KEY_LOG_CHARS = 200

#: Packaged skills a row would tell a reader nothing about: a deprecated alias of
#: ``goal-conductor``, and the helper code ``living-ui`` says when to read.
_ROWLESS_SKILLS = ("goal-ledger-conductor", "living-ui-blocks")
#: Packaged skills whose procedure needs a macOS host.
_MACOS_SKILLS = ("ios-simulator-preview",)


class SkippedProjectSkills:
    """Project ``always: true`` skills left out, bounded where they are retained.

    ``count`` covers every skipped row. ``logged`` (warning items, each key's
    ``repr`` cut to ``_SKIPPED_PROJECT_KEY_LOG_CHARS`` plus its quotes) and
    ``notice`` (whole-key read pointers) each keep only their leading items that
    fit ``_SKIPPED_PROJECT_KEYS_MAX_CHARS`` together. The warning always names the
    first row; the notice names none whose pointer alone is past the bound. Each
    list closes at its first item that does not fit, so the rows it names are the
    first ones skipped.
    """

    def __init__(self) -> None:
        self.count = 0
        self.logged: list[str] = []
        self.notice: list[str] = []
        self._logged_chars = 0
        self._notice_chars = 0
        self._logged_closed = False
        self._notice_closed = False

    def add(self, key: str, reason: str) -> None:
        self.count += 1
        if not self._logged_closed:
            # Capped AFTER rendering as well: ``repr`` turns a non-printable code
            # point into as many as ten characters, so the cut key alone does not
            # bound what is kept (the two extra characters are the quotes).
            shown = repr(key[:_SKIPPED_PROJECT_KEY_LOG_CHARS])[: _SKIPPED_PROJECT_KEY_LOG_CHARS + 2]
            item = f"{shown} ({reason})"
            self._logged_chars += len(item) + 2
            if self._logged_chars > _SKIPPED_PROJECT_KEYS_MAX_CHARS and self.logged:
                self._logged_closed = True
            else:
                self.logged.append(item)
        if not self._notice_closed:
            line = f"- skill_search(action='read', key={key!r})"
            self._notice_chars += len(line) + 2
            if self._notice_chars > _SKIPPED_PROJECT_KEYS_MAX_CHARS:
                self._notice_closed = True
            else:
                self.notice.append(line)


def _namespace_groups(skills: list[dict]) -> list[tuple[str, int]]:
    """Family label and member count for the skills the discovery entry omits.

    Eight names out of a thousand skills describe what the operator used lately,
    not what the machine can do, and the tail is reachable only by a search whose
    keywords the model has to guess. A family label plus its size is the cheapest
    thing that answers "is there anything here about X": one short line, flat in
    the number of skills, and phrased in the same vocabulary the keys use, so
    ``app-* (40)`` is already a usable query.

    The label is the key's FIRST segment — the directory for a nested key
    (``kirocrew-dev/babysit`` -> ``kirocrew-dev/``), otherwise the leading hyphen
    token (``web-verify`` -> ``web-*``). One rule, so the line cannot reorder
    itself as skills are added. A family of one is left out: its label would carry
    no more than the name already does.
    """
    counts: dict[str, int] = {}
    for skill in skills:
        key = str(skill.get("key", ""))
        if "/" in key:
            label = key.split("/", 1)[0] + "/"
        elif "-" in key:
            label = key.split("-", 1)[0] + "-*"
        else:
            continue
        counts[label] = counts.get(label, 0) + 1
    return sorted(
        ((label, count) for label, count in counts.items() if count > 1),
        key=lambda pair: (-pair[1], pair[0]),
    )


def _is_package_key(key: str) -> bool:
    """Whether *key* names a package's skill an agent maps: ``mapped/<digest>/<leaf>``."""
    return re.fullmatch(r"mapped/[0-9a-f]{16}/[^/]+", key) is not None


#: How many user-only skills :func:`_user_only_hint` names.
_USER_ONLY_NAMES_MAX = 20


def _user_only_hint(skills: list[dict]) -> str:
    """The sentence that stands for the user-only *skills*, which get no row; ``""`` for none.

    Measured wording. Without the names, a listed skill with a similar name was loaded in
    place of the one the user named. Without "merely sounds like one", a request for a
    handoff document started the handoff skill.
    """
    # 64 characters is the longest name the Agent Skills format allows.
    names = sorted({" ".join(str(s["name"]).split())[:64] for s in skills})
    if not names:
        return ""
    more = len(names) - _USER_ONLY_NAMES_MAX
    listed = ", ".join(names[:_USER_ONLY_NAMES_MAX]) + (f" and {more} more" if more > 0 else "")
    return (
        f"Only the user starts these skills: {listed}. A request that merely sounds like one "
        "is not a request for it: do that work yourself. When the user asks for one as a "
        "skill, skill_search that exact name first, not a similar row."
    )


def _index_header(by_key: bool, hint: str = "") -> str:
    """The startup index's instructions, offering the exact-key read when *by_key*.

    Measured wording: saying what a row starts with, and "the key, not the path", is what
    stops the model passing the path as the key. A shorter form that only said "bold key"
    did not. *hint* is :func:`_user_only_hint`.
    """
    if by_key:
        rows = "`key: when to use it -> file`"
        load = (
            ": read the file, or skill_search(action='read', key='<key>') "
            "with the key, not the path"
        )
    else:
        rows, load = "`name: when to use it -> how to load it`", ""
    return (
        f"## Available Skills\n\nRows are {rows}. Before acting on a request that matches a "
        f"row, load it and follow it{load}. Run scripts from its directory. "
        "skill_search(query) searches; action='list' pages through all."
        + (f" {hint}" if hint else "")
        + "\n\n"
    )


def _index_row(skill: dict, description: str) -> str:
    """One startup index line: the key ``skill_search`` reads, then how to load the skill.

    The key is shown because a row with only a name and a path makes the model pass the
    path as the key and get refused. The path stays because it is what makes the model
    open the skill at all: rows without it had the user's own skills loaded less often,
    and an agent may have no ``skill_search``. A package's key carries a digest that says
    nothing to the model, so its row keeps the name.
    """
    key, name = str(skill["key"]), str(skill["name"])
    shown_key, shown_name = _listing.escape_surrogates(key), _listing.escape_surrogates(name)
    if _is_package_key(key):
        label = f"**{shown_name}**"
    else:
        label = f"**{shown_key}**" + (
            "" if name in (key, PurePosixPath(key).name) else f" ({shown_name})"
        )
    # A checkout's path is never offered: a direct read would skip the trust gate.
    # Spelled as a read: a bare argument is a search, which can miss the skill it names.
    load = (
        f"skill_search(action='read', key={key!r})"
        if skill.get("confine_root")
        else f"`{_listing.escape_surrogates(skill['path'])}`"
    )
    return f"- {label}: {description} -> {load}"


def _family_line(skills: list[dict]) -> str:
    """One short line naming the families *skills* belong to, or ``""``.

    Bounded at :data:`_FAMILY_LINE_MAX_LABELS` labels, with the rest reported as
    a count, so the cost of this line does not scale with the catalog.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    groups = _namespace_groups(skills)
    if not groups:
        return ""
    shown, rest = groups[: sk._FAMILY_LINE_MAX_LABELS], groups[sk._FAMILY_LINE_MAX_LABELS :]
    text = ", ".join(f"{label} ({count})" for label, count in shown)
    if rest:
        text += f", +{len(rest)} more"
    return _listing.escape_surrogates(text)


def split_triggered(
    loader: SkillsLoader, names: list[str], project_dir: str | Path | None = None
) -> tuple[list[str], list[str]]:
    """Split matched *names* into (inject-body, pointer-only), order preserved.

    Full-body injection is the DEFAULT: a matched skill's procedure lands in
    the prompt whether or not the agent chooses to read a file. An
    unconfined skill opts out with ``inject_on_trigger: false``, which
    reduces its contribution to a single pointer line naming it and its
    path. Confined project skills always inject their body: handing the
    agent a live path would bypass the descriptor-confined reader if the
    checkout replaced ``SKILL.md`` after discovery.

    The default is deliberately the expensive one. A pointer makes delivery
    voluntary, so a skill authored to be *obeyed* on match — a mandatory
    pre-flight check, say — would be silently skipped by an agent that
    declines to read it, and a silent miss is the failure mode with no
    signal to catch it. Defaulting the other way would make forgetting the
    field fail open. Opting out is a per-skill statement that the skill is
    an offer rather than a mandate, which only its author can make.
    """
    enforced: list[str] = []
    pointer_only: list[str] = []
    for name in names:
        # project_dir must reach here: get_triggered_skills can match a
        # trusted project's own skill, and resolving project-blind would
        # return None and DROP it — no body and no pointer, so a matched
        # skill would silently contribute nothing.
        found = loader._resolve_path_and_root(name, project_dir)
        if found is None:
            continue
        skill_file, within = found
        # A reader on the per-message path: one SKILL.md that is not UTF-8
        # costs its own match, never the turn (rationale on the helper).
        meta = loader._readable_frontmatter(skill_file, within=within)
        if meta is None:
            continue
        if within is None and meta.get("inject_on_trigger", "").strip().lower() == "false":
            pointer_only.append(name)
        else:
            enforced.append(name)
    return enforced, pointer_only


def confined_triggered(
    loader: SkillsLoader, names: list[str], project_dir: str | Path | None = None
) -> set[str]:
    """Return the subset of *names* that are CONFINED project skills.

    A confined project skill (``within is not None``) has no pointer form:
    :func:`trigger_hint` omits it defensively, because a live path would let the
    agent read the file outside the descriptor-confined reader. So a caller that
    demotes an already-sent body to its pointer — the per-session dedup in
    ``ContextBuilder`` — must exclude these: demoting one would make it vanish
    from the prompt entirely (no body, no pointer) rather than fall back to the
    pointer. They always re-inject the body, which is cheap insurance against a
    silent miss and matches ``split_triggered``'s own confined-always-body rule.
    """
    confined: set[str] = set()
    for name in names:
        found = loader._resolve_path_and_root(name, project_dir)
        if found is None:
            continue
        _skill_file, within = found
        if within is not None:
            confined.add(name)
    return confined


def trigger_hint(
    loader: SkillsLoader, names: list[str], project_dir: str | Path | None = None
) -> str:
    """Return a pointer block naming *names* and where to read each one.

    The counterpart to :meth:`get_triggered_skills` for an unconfined skill
    that opted out of full-body injection with ``inject_on_trigger: false``:
    the matcher decides which skills look relevant, and this renders that
    verdict as one line per skill instead of the skill's body. A body costs
    8k-34k chars and is charged again on every turn the match repeats; a line
    costs ~150. Confined project skills are omitted defensively because the
    agent would follow the path outside the confined reader.

    The agent reaches the procedure the same way ``get_context``'s
    ``## Available Skills`` block already directs it to — by reading the
    path. The wording deliberately does NOT ask for a re-read of a skill
    already present earlier in the conversation: ACP replays native
    history, so that content is still in the window, and a needless ``cat``
    would spend a tool round-trip only to put the body back in as tool
    output.

    Returns ``""`` for an empty *names* (no block, not an empty header).
    """
    lines: list[str] = []
    for name in names:
        # project_dir must reach here for the same reason it must reach
        # split_triggered: a trusted project's own skill can match, and
        # resolving project-blind drops it -- the pointer block would name
        # nothing and the operator would see a match that led nowhere.
        found = loader._resolve_path_and_root(name, project_dir)
        if found is None:
            continue
        skill_file, within = found
        if within is not None:
            continue
        # A reader on the per-message path: one SKILL.md that is not UTF-8
        # costs its own pointer line, never the turn (rationale on the helper).
        meta = loader._readable_frontmatter(skill_file, within=within)
        if meta is None:
            continue
        desc = loader._short_desc(
            meta.get("description", "") or _listing.escape_surrogates(name), suffix="…"
        )
        lines.append(
            f"- **{_listing.escape_surrogates(meta.get('name', name))}**: {desc} → "
            f"`{_listing.escape_surrogates(skill_file)}`"
        )
    if not lines:
        return ""
    return (
        "[Relevant skills for this message]\n"
        "These skills match this message. If one applies, read its file "
        "before acting — unless it already appears earlier in this "
        "conversation, in which case you already have its instructions.\n"
        + "\n".join(lines)
        + "\n[End of relevant skills]\n\n"
    )


def get_context(
    loader: SkillsLoader,
    budget: int | None = None,
    only: list[str] | None = None,
    project_dir: str | Path | None = None,
    project_body_budget: int | None = None,
    *,
    discovery_only: bool = False,
    required_parts_out: list[str] | None = None,
    index_counts_out: dict[str, int] | None = None,
    unlisted: Collection[str] = (),
) -> str:
    """Build a bounded directory over the agent's resolved available set.

    Mapping grants availability, not eager body delivery. Ordinary global and
    confined skills load on demand through scoped search/list/read. The
    operator's required ``always:true`` bodies share PINNED_SKILL_BODIES_CAP;
    exceeding it raises SkillContextCapacityError instead of silently dropping
    instructions. A project's ``always:true`` bodies use *project_body_budget*
    (``budget`` when None) and degrade to directory rows with a warning.

    ``budget`` bounds optional discovery characters. ``discovery_only`` selects
    the shorter pointer; both variants expose complete paginated discovery.
    ``required_parts_out`` separates complete required bodies for the caller's
    protected-content admission. ``only=[]`` admits nothing. The explicit
    ``budget=None`` catalog reader retains its legacy unbudgeted rendering.
    ``index_counts_out`` receives ``{"listed": N, "total": M}`` for the on-demand
    index of a budgeted render: *total* on-demand skills, of which *listed* reached
    the model by name (the pinned bodies above are injected whole and not counted).
    The dashboard's Context budget screen reads it, so the figure it shows is the
    one admission arithmetic that renders the block, not a second estimate.
    *total* counts a gated row too: a whole-catalog render (*only* None) leaves out
    the packaged skills :func:`_listed` gates, the caller's *unlisted* keys among them,
    and every other route to a gated skill (search, list, read, ``$key``, triggers)
    stays as it was. A mapped render lists its whole mapping.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    all_skills = loader.scoped_skills(project_dir=project_dir, only=only)
    # Scope BEFORE anything is rendered. Dropping a repo-scoped skill only
    # from the injected body still leaves its summary line in the index, and
    # the index tells the agent to read the full file for anything related —
    # so an out-of-scope skill stays one `cat` away and its repo-specific
    # procedure gets applied to the wrong project. Filtering the list is the
    # single place that covers the index, both renderers, and the pinned set.
    # Collapse verified byte-identical copies of the same skill before
    # anything is rendered, for the same reason the scope filter above
    # lives here: this is the single place that covers the index, both
    # renderers, and the pinned set. Multi-root installs commonly
    # materialize one skill twice — a package tree and a flat mirror of it
    # — at different key depths, so `_iter_uncached`'s per-key shadowing
    # never sees the collision and the injected index carries N identical
    # summary lines (and, for a pinned skill, N identical full bodies).
    # Dropping a copy is only safe when the bytes are the same, and
    # `_dedupe_identical_skills` verifies exactly that: same-metadata rows
    # whose content differs are all kept.
    all_skills = _listing._dedupe_identical_skills(all_skills)
    # A skill only the user may start is never offered, in either renderer.
    offered = [s for s in all_skills if not s.get("user_only")]
    user_only_hint = _user_only_hint([s for s in all_skills if s.get("user_only")])
    all_skills = offered
    # A first-run scope whose discovery pass has not finished enumerates to
    # nothing, and nothing is indistinguishable from a machine with no skills.
    # That matters here and nowhere else: `always: true` bodies are REQUIRED
    # instructions, so returning "" would drop them with no signal — the one
    # outcome the loader refuses everywhere else (see SkillContextCapacityError,
    # which fails loudly rather than trimming a required body). A first run
    # cannot know which skills are `always: true` without enumerating, so the
    # honest answer is neither to block the turn on the walk nor to present a
    # truncated set as complete: state that discovery is still running, so the
    # agent knows its instructions may be incomplete and can re-read them once
    # it finishes. Emitted whether or not mapped rows made `all_skills`
    # non-empty, because an incomplete catalog is incomplete either way.
    notice = (
        sk._DISCOVERY_IN_PROGRESS_NOTICE if loader.catalog_status(project_dir) == "building" else ""
    )
    if not all_skills and not (user_only_hint and budget is not None):
        return notice
    if budget is None:
        return notice + loader._legacy_context(
            all_skills,
            restricted=only is not None,
            project_dir=project_dir,
            project_body_budget=project_body_budget,
        )
    # Pinned rows are keyed by "key" (the dir-relative path, e.g.
    # "team-capabilities/build-helper"), NOT the frontmatter "name": the same
    # identifier the usage ledger records through _record_use() and
    # _rank_key() scores, so the pinned check, usage and ranking agree.
    pinned = {str(s["key"]) for s in all_skills if s.get("always")}

    parts: list[str] = []
    pinned_spent = 0

    # The operator's own pinned skills: full content, always injected, and a
    # body that cannot be delivered fails the session rather than vanishing.
    # Confined project rows are excluded here: a checked-out repository must
    # not be able to fail every session in that project.
    for s in all_skills:
        if s["key"] not in pinned or s.get("confine_root"):
            continue
        remaining = max(0, sk.PINNED_SKILL_BODIES_CAP - pinned_spent)
        content = loader.read_scoped_skill(
            str(s["key"]), only=only, project_dir=project_dir, max_bytes=remaining
        )
        if content is None:
            raise sk.SkillContextCapacityError(
                f"Required skill {s['key']!r} could not be loaded within "
                f"the {sk.PINNED_SKILL_BODIES_CAP}-byte total startup instruction "
                "capacity, or its file was unreadable. Reduce always:true skills "
                "or their bodies and verify the file before retrying."
            )
        stripped = loader.strip_frontmatter(content)
        rendered = f"### Skill: {_listing.escape_surrogates(s['key'])}\n\n{stripped}"
        pinned_spent += len(rendered.encode("utf-8")) + 8
        if pinned_spent + 64 > sk.PINNED_SKILL_BODIES_CAP:
            raise sk.SkillContextCapacityError(
                f"Required skills exceed the {sk.PINNED_SKILL_BODIES_CAP}-byte "
                "startup instruction capacity; reduce always:true skills."
            )
        parts.append(rendered)

    # A trusted project's pinned skills ride their own budget, through the same
    # descriptor-pinned, byte-capped reader as before. A path is never offered for
    # a later direct read, since that read would sit outside the gate. A body that
    # does not fit or cannot be read is skipped with a warning, named in a notice
    # in the required block, and returned to the directory below.
    project_pinned = [s for s in all_skills if s["key"] in pinned and s.get("confine_root")]
    project_parts: list[str] = []
    # A skipped row is discarded from *pinned* as it is skipped, which returns it
    # to the directory without retaining its key a second time.
    skipped = loader._append_project_skill_bodies(
        project_parts,
        project_pinned,
        project_dir,
        project_body_budget if project_body_budget is not None else budget,
        pinned,
    )
    parts.extend(project_parts)
    if skipped.count:
        logger.warning(
            "%d always: true skill(s) from trusted project %r were not injected: %s%s. "
            "They stay listed for skill_search. Reduce the project's always: true skills "
            "or their bodies, or revoke the project-skill trust grant for that project "
            "to stop loading its skills.",
            skipped.count,
            str(project_pinned[0]["confine_root"]),
            "; ".join(skipped.logged),
            (
                f"; and {skipped.count - len(skipped.logged)} more"
                if skipped.count > len(skipped.logged)
                else ""
            ),
        )
        # In the prompt, not only in the log: the agent has to know a required
        # instruction is missing. It reads one on demand rather than all of them,
        # which would spend the context the project budget exists to protect.
        notice_lines = list(skipped.notice)
        if skipped.count > len(notice_lines):
            notice_lines.append(
                f"- ...and {skipped.count - len(notice_lines)} more not named here."
            )
        parts.append(
            "### Project skills not injected\n\n"
            "This project marks these skills always: true, but they did not fit this "
            "session's project skill budget or could not be read. Read one when its "
            "topic applies to the task:\n" + "\n".join(notice_lines)
        )

    def wrap(items: list[str]) -> str:
        if not items:
            return ""
        return "[Skills:]\n" + "\n\n---\n\n".join(items) + "\n[End of skills]\n\n"

    required = wrap(parts)
    if required_parts_out is not None and required:
        required_parts_out.append(required)
    # Without a split consumer, required bodies still spend the total
    # allowance before optional entries. They are never clipped to fit it.
    # The discovery notice is charged here too, so an incomplete catalog cannot
    # push the assembled block past the caller's budget.
    optional_budget = max(
        0, budget - len(notice) - (len(required) if required_parts_out is None else 0)
    )
    optional: list[str] = []
    on_demand = [s for s in all_skills if s["key"] not in pinned]
    listable = on_demand if only is not None else [s for s in on_demand if _listed(s, unlisted)]
    if on_demand and discovery_only:
        pointer = (
            "## Skill discovery\n\n"
            "Use skill_search(query) to search this agent’s available skills. "
            "Use skill_search(action='list', offset=0) to browse all pages and "
            "skill_search(action='read', key='full/key') for exact instructions. "
            "Search returns confined project bodies safely; never read project paths directly. "
            "Read returned instructions before use; $skillname loads an explicit skill.\n"
        )
        # Equal usage ranks fall back to key order so the eight names shown
        # do not depend on directory iteration order.
        in_key_order = sorted(listable, key=lambda s: s["key"])
        named: set[str] = set()
        for skill in loader._user_first(sorted(in_key_order, key=loader._rank_key, reverse=True))[
            : sk._INDEX_HEAD_SLOTS
        ]:
            line = (
                f"- {_listing.escape_surrogates(skill['key'])}: "
                f"{loader._short_desc(skill['description'])[:100]}\n"
            )
            if len(wrap([pointer + line])) <= optional_budget:
                pointer += line
                named.add(str(skill["key"]))
        # The count, after the names: the eight-name entry otherwise reads as
        # complete, and the model has no way to know how much of the catalog it
        # hides. Charged like every other line, and ahead of the family hint:
        # a budget too small for both keeps the count, never a name already
        # admitted.
        if len(named) < len(on_demand):
            line = (
                f"{len(named)} of {len(on_demand)} skills listed here; "
                "skill_search reaches the rest.\n"
            )
            if len(wrap([pointer + line])) <= optional_budget:
                pointer += line
        # Families last, and only over what was NOT named: the line exists to
        # cover what the entry hides, so repeating a family whose members are
        # all listed spends the budget saying nothing and can crowd out a
        # family that is genuinely unreachable. A name that did not fit is
        # still hidden, so only an admitted one is excluded here.
        groups = _family_line([s for s in listable if str(s["key"]) not in named])
        if groups:
            line = f"More families: {groups}\n"
            if len(wrap([pointer + line])) <= optional_budget:
                pointer += line
        # Last, so it never takes the room of a line about a skill the model may start.
        if user_only_hint and len(wrap([f"{pointer}{user_only_hint}\n"])) <= optional_budget:
            pointer += f"{user_only_hint}\n"
        if len(wrap([pointer])) <= optional_budget:
            optional.append(pointer)
        if index_counts_out is not None:
            index_counts_out["listed"] = len(named) if optional else 0
            index_counts_out["total"] = len(on_demand)
    elif on_demand:
        ranked = loader._user_first(sorted(listable, key=loader._rank_key, reverse=True))
        # The key read is offered only when every row shows its key (see _index_row).
        by_key = not any(_is_package_key(str(s["key"])) for s in ranked)
        header = _index_header(by_key)

        def summary(lines: list[str], hidden: list[dict]) -> str:
            # *hidden* is passed in rather than derived from the row count: the
            # admission loop below SKIPS a row that does not fit and keeps
            # trying later ones, so the admitted rows are not a prefix of
            # `candidates` and a tail slice would name the wrong skills.
            footer: list[str] = []
            if hidden:
                footer.append(
                    f"- _...and {len(hidden)} more skill(s) not shown here. Find them "
                    "with scoped search or paginated list above._"
                )
                families = _family_line(hidden)
                if families:
                    footer.append(f"- _Families not shown: {families}._")
            return header + "\n".join(lines + footer)

        candidates = [_index_row(s, loader._short_desc(s["description"])) for s in ranked]
        # An allowance the instructions would fill on their own gets the shorter form,
        # so it still lists a skill.
        one_row = len(wrap([summary([], ranked)])) + min(map(len, candidates), default=0) + 1
        if min(one_row, len(wrap([summary(candidates, [])]))) > optional_budget:
            by_key = False
            header = _index_header(by_key)
        # The user-only sentence never takes the room of a row: it joins the instructions
        # of a complete index, and else follows the rows, each only where it fits.
        plain, header = header, _index_header(by_key, user_only_hint)
        if len(wrap([summary(candidates, [])])) > optional_budget:
            header = plain
        lines: list[str] = []
        admitted: list[int] = []
        hidden: list[dict] = []
        if len(wrap(optional + [summary(candidates, [])])) <= optional_budget:
            # A complete index needs no omission footer; reserve none when
            # it fits, including the exact-fit boundary.
            lines = candidates
        else:
            remaining = optional_budget - len(wrap([summary([], ranked)]))
            for index, candidate in enumerate(candidates):
                cost = len(candidate) + 1
                if cost <= remaining:
                    admitted.append(index)
                    remaining -= cost
            taken = set(admitted)
            lines = [candidates[i] for i in admitted]
            hidden = [s for i, s in enumerate(ranked) if i not in taken]
        block = summary(lines, hidden)
        # Removing rows can change which family labels win the bounded hint.
        # Reconcile that exact footer without slicing a name or instruction.
        while lines and len(wrap(optional + [block])) > optional_budget:
            admitted.pop()
            taken = set(admitted)
            lines = [candidates[i] for i in admitted]
            hidden = [row for i, row in enumerate(ranked) if i not in taken]
            block = summary(lines, hidden)
        if user_only_hint and header == plain:
            followed = f"{block}\n\n{user_only_hint}"
            if len(wrap(optional + [followed])) <= optional_budget:
                block = followed
        admitted_block = len(wrap(optional + [block])) <= optional_budget
        if admitted_block:
            optional.append(block)
        if index_counts_out is not None:
            index_counts_out["listed"] = len(lines) if admitted_block else 0
            index_counts_out["total"] = len(on_demand)
    else:
        # Nothing to list, but the user can still name a skill that was held back.
        alone = f"## Available Skills\n\n{user_only_hint}\n"
        if user_only_hint and len(wrap([alone])) <= optional_budget:
            optional.append(alone)
        if index_counts_out is not None:
            index_counts_out["listed"] = 0
            index_counts_out["total"] = 0

    return notice + (required if required_parts_out is None else "") + wrap(optional)


def _listed(skill: dict, unlisted: Collection[str]) -> bool:
    """Whether a whole-catalog index gives *skill* a row of its own.

    Not for one of :data:`_ROWLESS_SKILLS`, one of :data:`_MACOS_SKILLS` on another
    host, or a key the caller names in *unlisted*. Each is left out for what the
    packaged skill does, so a skill the user wrote in that folder, or edited there,
    keeps its row.
    """
    key = str(skill["key"])
    left_out = (
        key in unlisted
        or key in _ROWLESS_SKILLS
        or (key in _MACOS_SKILLS and sys.platform != "darwin")
    )
    return not (left_out and _is_packaged_file(skill))


def _is_packaged_file(skill: dict) -> bool:
    """Whether the row's ``SKILL.md`` is byte for byte the one the package ships.

    Read off the digest the row carries. The builtin sync's provenance marker cannot
    tell: it stays beside an installed copy the user then edits.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    digest = skill.get("content_digest")
    return bool(digest) and digest == _packaged_digest(sk._BUILTIN_SKILLS_DIR / str(skill["key"]))


@functools.lru_cache(maxsize=32)
def _packaged_digest(folder: Path) -> str:
    """SHA-256 of the packaged ``SKILL.md`` in *folder*, or ``""`` when there is none.

    Read once per process, as the packaged tree does not change while it runs.
    """
    try:
        return hashlib.sha256((folder / "SKILL.md").read_bytes()).hexdigest()
    except OSError:
        return ""


def _legacy_context(
    loader: SkillsLoader,
    all_skills: list[dict],
    restricted: bool = False,
    project_dir: str | Path | None = None,
    project_body_budget: int | None = None,
) -> str:
    """Explicit unbudgeted reader, not the default startup path.

    Full content for unconfined pinned (``always: true``) skills, bounded
    bodies for confined project skills, and a one-line summary for every
    unconfined on-demand skill, unranked and untruncated. Project bodies
    replace their unsafe live-path summaries; unconfined skills retain the
    behavior from before lazy loading.

    *restricted* marks *all_skills* as already narrowed by an agent's
    ``skill://`` mapping, so the always-loaded set is narrowed to match: a
    pinned skill outside the mapping must NOT be force-injected, or the
    mapping would not actually bound what the agent sees.

    *project_dir* is forwarded to the ``repo_scope`` gate so this path
    scopes pinned skills exactly as the lazy-load path does — the default
    block must not be the one that leaks a repo-scoped skill.
    """
    always = loader.get_always_skills(project_dir)
    if not restricted:
        # A session that maps nothing does not take another agent's own skills.
        owned = loader._agent_owned_keys(project_dir)
        always = [a for a in always if a not in owned]
    else:
        allowed = {s["key"] for s in all_skills} | {s["name"] for s in all_skills}
        # Always-loading reads the winning copy by key, so a key whose mapped
        # copy is another root's (it carries its own mapping_root) is left out.
        shadowed = {s["key"] for s in all_skills if s.get("mapping_root")}
        always = [a for a in always if a in allowed and a not in shadowed]
    parts: list[str] = []
    project_skills = [s for s in all_skills if s.get("confine_root")]
    project_keys = {s["key"] for s in project_skills}
    # Full content for unconfined always-loaded skills. Confined pinned
    # skills join every other project row in the bounded loop below.
    for name in always:
        if name in project_keys:
            continue
        content = loader.load_visible_skill(name, project_dir)
        if content:
            stripped = loader.strip_frontmatter(content)
            parts.append(f"### Skill: {_listing.escape_surrogates(name)}\n\n{stripped}")
    loader._append_project_skill_bodies(parts, project_skills, project_dir, project_body_budget)
    # Summary for on-demand skills
    on_demand = [s for s in all_skills if s["name"] not in always and not s.get("confine_root")]
    if on_demand:
        summary_lines = [
            "## Available Skills",
            "",
            "If a user request relates to any skill below, read the full "
            "skill file first with `cat <path>` before responding.",
            "To run a skill's scripts, `cd` into the directory containing its `SKILL.md`.",
            "",
        ]
        for s in on_demand:
            summary_lines.append(
                f"- **{_listing.escape_surrogates(s['name'])}**: {loader._short_desc(s['description'])} → "
                f"`{_listing.escape_surrogates(s['path'])}`"
            )
        parts.append("\n".join(summary_lines))
    return "[Skills:]\n" + "\n\n---\n\n".join(parts) + "\n[End of skills]\n\n"


def _append_project_skill_bodies(
    loader: SkillsLoader,
    parts: list[str],
    project_skills: list[dict],
    project_dir: str | Path | None,
    budget: int | None,
    pinned: set[str] | None = None,
) -> SkippedProjectSkills:
    """Append confined bodies without reading beyond the section budget.

    Returns the skills left out, bounded at retention. Each one is also
    discarded from *pinned*, when given (the caller's set is mutated), so it
    rejoins the directory.
    """
    skipped = SkippedProjectSkills()

    def skip(key: str, reason: str) -> None:
        skipped.add(key, reason)
        if pinned is not None:
            pinned.discard(key)

    over_budget = f"past the room left in the project skill budget of {budget}"
    wrapper_size = len("[Skills:]\n") + len("\n[End of skills]\n\n")
    separator_size = len("\n\n---\n\n")
    used = wrapper_size + sum(len(part) for part in parts)
    if parts:
        used += separator_size * (len(parts) - 1)

    for skill in project_skills:
        key = str(skill["key"])
        prefix = f"### Skill: {_listing.escape_surrogates(key)}\n\n"
        next_separator = separator_size if parts else 0
        max_bytes: int | None = None
        if budget is not None:
            max_bytes = budget - used - next_separator - len(prefix)
            # The enumeration's size is only a hint because the file can be
            # replaced afterward. It avoids opening a file that cannot fit;
            # max_bytes on the descriptor-pinned read closes the race.
            if max_bytes <= 0 or int(skill.get("size_bytes", 0)) > max_bytes:
                skip(key, over_budget)
                continue
        content = loader.load_selected_skill(
            key,
            skill["path"],
            skill["confine_root"],
            project_dir=project_dir,
            max_bytes=max_bytes,
        )
        if not content:
            skip(key, "unreadable, empty or over its byte limit")
            continue
        # Re-checked on the bytes actually delivered: the listing read that
        # scoped this row came earlier, and the file can change in between.
        meta = loader._parse_frontmatter_text(content)
        scope = meta.get("repo_scope", "").strip()
        if scope and not loader._repo_scope_satisfied(scope, project_dir):
            continue  # out of scope: neither delivered nor named, like any scoped row
        part = prefix + loader.strip_frontmatter(content)
        if budget is not None and used + next_separator + len(part) > budget:
            skip(key, over_budget)
            continue
        parts.append(part)
        used += next_separator + len(part)
    return skipped


def _recency_boost(loader: SkillsLoader, path_str: str, fingerprint: str = "") -> float:
    """Return the file mtime if the skill is newer than the boost window,
    else 0.0. Lets a freshly-added, never-used skill rank above stale unused
    ones (cold-start protection) without flooding the top of the list.

    The mtime comes from the row's stat *fingerprint* when it carries one, so
    ranking adds no syscall to a turn: ``list_skills`` already recorded that
    stat, or reused the one the catalog walk took. Ranking every row on the
    calling thread was the second O(N) stat pass a message paid, next to the
    metadata validation one. A row with no usable fingerprint — a confined
    project row, or a mapped row whose fingerprint carries its mapping root —
    is stat'ed exactly as before.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    mtime, _size = _listing._fingerprint_mtime_and_size(fingerprint) if fingerprint else (None, 0)
    if mtime is None:
        try:
            mtime = Path(path_str).stat().st_mtime
        except OSError:
            return 0.0
    return mtime if (time.time() - mtime) < sk._NEW_SKILL_BOOST_WINDOW_SECS else 0.0


def _arrival_boost(loader: SkillsLoader, s: dict) -> float:
    """Return the file's change time if the user's skill *s* arrived within the
    boost window, else 0.0.

    A copy or an unpack can keep the source's modification time, so a skill
    installed today can look months old to ``_recency_boost``. The change time
    is set when the copy is made (on Windows it is the creation time, which a
    copy also sets). It comes from the row's fingerprint, so the file is not
    stat'ed again; a confined project row has no fingerprint and gets no boost
    here. A restore or a mode change moves it as well, so those skills count as
    new for the same window.

    Only the user's own skills count. The builtin sync re-copies shipped skills
    on an update and keeps their packaged times on purpose, so their change time
    would make every updated one look new.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    changed = _listing._fingerprint_ctime(str(s.get("fingerprint") or ""))
    if changed is None or (time.time() - changed) >= sk._NEW_SKILL_BOOST_WINDOW_SECS:
        return 0.0
    return changed if loader._is_user_authored(s) else 0.0


def _rank_key(loader: SkillsLoader, s: dict) -> tuple[float, float]:
    """Sort key for on-demand skills: (usage_hits, effective_recency).
    Higher sorts first. Falls back to recency-only if the ledger is absent."""
    boost = loader._recency_boost(s["path"], str(s.get("fingerprint") or ""))
    boost = max(boost, _arrival_boost(loader, s))
    if loader._usage is None:
        return (0.0, boost)
    return loader._usage.score(s["key"], recency_boost=boost)


def _short_desc(desc: str, suffix: str = "...") -> str:
    """Collapse whitespace and truncate a description for the summary line.

    Cuts on a word boundary when one falls in the last fifth of the budget so
    the line ends on a readable word instead of mid-token; a description with
    no such boundary (one very long token) is cut hard.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    d = " ".join((desc or "").split())
    if len(d) <= sk._SHORT_DESC_CHARS:
        return d
    cut = d[: sk._SHORT_DESC_CHARS]
    space = cut.rfind(" ")
    if space >= sk._SHORT_DESC_CHARS * 4 // 5:
        cut = cut[:space]
    return cut.rstrip() + suffix
