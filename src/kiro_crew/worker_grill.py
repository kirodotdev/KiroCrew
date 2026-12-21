"""Worker grill: a conductor may offer a fast worker grill.

A conductor's dashboard turn carries :data:`GUIDANCE`: when a choice has two
plausible paths and a wrong pick is costly, offer "let workers grill it first" in
``[OPTIONS:]``, answer a pick with one ``[GRILL: {...}]`` line, and on the owner's
start dispatch one moderator worker that runs the quick-chat protocol in the
goal-conductor skill's ``references/worker-grill.md``. That replaces the skill's
unasked debate offer.

The LTS edition, which does not offer conductor mode, carries none of it: there the
skill's own rule for offering a debate (``references/worker-debate.md``) stands.
"""

from __future__ import annotations

from typing import Final

from kiro_crew.agent_files import (
    CONDUCTOR_AGENT_FILENAME,
    LEDGER_CONDUCTOR_AGENT_FILENAME,
    MATE_CONDUCTOR_AGENT_FILENAME,
    TEAM_LEAD_AGENT_FILENAME,
)

#: The agents that read the goal-conductor skill and dispatch workers: the
#: conductor (and its deprecated ledger alias), the team lead Crew Mode runs on, and
#: a Bot's conductor. The guidance names that skill's reference file, so an agent
#: without the skill is never told to read it. Derived from the filenames the
#: runtime installs, so a renamed spec cannot leave a stale literal.
GRILL_AGENTS: Final[frozenset[str]] = frozenset(
    name.removesuffix(".json")
    for name in (
        CONDUCTOR_AGENT_FILENAME,
        LEDGER_CONDUCTOR_AGENT_FILENAME,
        TEAM_LEAD_AGENT_FILENAME,
        MATE_CONDUCTOR_AGENT_FILENAME,
    )
)

#: The paragraph a conductor's dashboard turn carries.
GUIDANCE: Final[str] = (
    "\n\n(Worker grill: it replaces the goal-conductor skill's unasked "
    "debate offer. When a reply already asks the owner one of (a)-(e), the choice "
    "has two or more plausible paths "
    "AND a wrong pick is costly -- it crosses a security, data, approval or trust "
    "boundary, changes a contract others depend on, or follows a failed attempt or a "
    "reviewer's design block -- add \"Let workers grill it first\" to that reply's "
    "[OPTIONS:]. Never on an offer, a status or a report, nor for a small clear fix, "
    "CI or rebase work, wording, an "
    "emergency, or a choice the owner already made. When the owner picks it, reply "
    "with one line, on its own and before any [OPTIONS:] line: "
    '[GRILL: {"q":"<question>","must":"<must achieve>","skip":"<out of scope>",'
    '"who":[{"name":"A","stance":"<side>"},{"name":"B","stance":"<side>"}],'
    '"minutes":15}] -- q, must, skip at most 200 chars each; who 2-3 entries, name '
    "at most 20 chars, stance at most 80; minutes an integer 1-60; valid JSON. "
    "End that reply with an [OPTIONS:] line of two choices in the owner's language: "
    "start the grill, and skip it, so the owner can answer where no discussion card "
    "is drawn. The card's messages may be in any language. A start is one opening "
    "line plus three labelled lines (question, must, not discussing) carrying the "
    "owner's edits, plus at most one `key: <value>` line; a further line starting "
    "with two spaces continues the labelled line above it, and picture references "
    "may come before the opening line: give the moderator each picture's absolute "
    "path as written. A start choice without the "
    "labelled lines uses the card as written. The other lines follow the owner's "
    "language; the key line is a wire value, never translated, matched only as a "
    "whole line, its value opaque. On a start, dispatch ONE kirocrew-worker as "
    "moderator, following "
    "references/worker-grill.md in the goal-conductor skill; for a keyed start, end "
    "its item title with `grill key:<value>`. A start is ignored, in whatever "
    "language it comes, when any grill item's title, open or closed, ends in exactly "
    "its `grill key:<value>`, "
    "or, with no key line, when its question already has an open grill item: never "
    "a second moderator. A skip choice or the card's decline, in "
    "any language, keyed or not, "
    "drops it. The moderator ends with a brief, never questions: on its done, post "
    "the brief link and its one-line conclusion, then an [OPTIONS:] choice in the "
    "owner's language to run another grill; picking it gives a new card whose q is "
    "the point the owner disliked. A formal debate runs only when the owner names "
    "one.)"
)


def worker_grill_enabled() -> bool:
    """Whether this build offers the worker grill: every build but LTS.

    The same edition lock as conductor mode (``slack.features.conductor_mode_offered``).
    """
    from kiro_crew.edition_locks import local_enable_locked

    return not local_enable_locked("feature_previews")


def guidance_for(agent: str | None) -> str:
    """:data:`GUIDANCE` for a conductor *agent* in a build that offers it, else ``""``."""
    if not agent or agent not in GRILL_AGENTS:
        return ""
    return GUIDANCE if worker_grill_enabled() else ""
