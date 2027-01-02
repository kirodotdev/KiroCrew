"""The in-band notes that tell a member's agent which sources its essentials left out.

Each note is a ``(source label, text)`` document that names what the snapshot skipped,
so the agent does not assume the contents of a file it was never given. A builder over a
list returns ``None`` when the list is empty. Callers match the ``ESSENTIAL_*_SOURCE``
labels to tell these notes from the documents themselves.
"""

from __future__ import annotations

import ntpath
from pathlib import Path

from kiro_crew.member_essential_limits import _MAX_DOCUMENTS, _MAX_SOURCE_BYTES

#: Source label of the in-band notice that names guides left out of the envelope.
ESSENTIAL_OMISSION_SOURCE = "essential-context#omitted"
#: Source-label prefix of the in-band notice that names wildcard entries pruned as
#: managed state; the full label appends ``:<template>``.
ESSENTIAL_MANAGED_SKIP_SOURCE = "essential-context#managed-skipped"
#: Source label of the in-band notice that names linked entries the implicit
#: steering scan left out instead of refusing the whole turn.
ESSENTIAL_LINKED_SKIP_SOURCE = "essential-context#linked-skipped"
#: Source-label prefix of the in-band notice that names declared literal
#: resources skipped because they do not exist; the full label appends ``:<template>``.
ESSENTIAL_MISSING_SKIP_SOURCE = "essential-context#missing-skipped"
#: Source-label prefix of the in-band notice that names paths an ABSOLUTE
#: declaration reaches through a link whose target is outside the admitted root
#: (home, reached through a linked folder such as ``~/workplace``), left out unread
#: instead of refusing the whole turn; the full label appends ``:<template>``.
ESSENTIAL_OUTSIDE_SKIP_SOURCE = "essential-context#outside-skipped"
#: Source-label prefix of the in-band notice that names steering documents the
#: no-follow descriptor read refused (a hard link, a reparse point that is not a
#: link) and that were left out instead of refusing the whole turn; the full
#: label appends ``:<template>``.
ESSENTIAL_UNREADABLE_SKIP_SOURCE = "essential-context#unreadable-skipped"
#: Source-label prefix of the in-band notice that names steering documents over
#: the per-file read cap, left out instead of refusing the whole turn; the full
#: label appends ``:<template>``.
ESSENTIAL_OVERSIZED_SKIP_SOURCE = "essential-context#oversized-skipped"
#: Source-label prefix of the in-band notice that names steering documents left
#: out because the snapshot already holds ``_MAX_DOCUMENTS`` documents, instead
#: of refusing the whole turn; the full label appends ``:<template>``.
ESSENTIAL_OVER_CAP_SKIP_SOURCE = "essential-context#over-cap-skipped"
#: Source label of the in-band notice that says the project itself was not read,
#: because it is a WSL distro folder with no drive letter linked to it.
ESSENTIAL_WSL_PROJECT_SKIP_SOURCE = "essential-context#wsl-project-skipped"
_MAX_SKIPPED_LISTED = 10


def _unread_wsl_project_note(project: str) -> tuple[str, str]:
    """The in-band note for a project the file gate refuses as a WSL distro's share."""
    share = ntpath.splitdrive(ntpath.normpath(project))[0]
    return (
        ESSENTIAL_WSL_PROJECT_SKIP_SOURCE,
        f"PROJECT FILES NOT IN THIS SNAPSHOT. {project} is a WSL folder with no Windows drive "
        "letter linked to it, and this snapshot does not read files over that network path. "
        "It carries none of the project's AGENTS.md, SOUL.md, .kiro/steering, .kiro/agents or "
        "files the agent template declares relative to the project, and any persona in it "
        "comes from outside the project. The host may still load some of them itself, so their "
        "text can appear elsewhere in your context. With a custom agent, stored memory and "
        "lessons are withheld too, because an agent file in the project could turn them off "
        "and was not read. To have all of this, "
        f'ask the user to link a drive letter (for example net use W: "{share}") or to run '
        "Kiro Crew inside WSL.",
    )


def _omitted_guide(path: Path, root: Path) -> tuple[str, str]:
    """The in-band note that stands in for a guide :func:`_read_implicit_guide` refused."""
    return (
        f"{path}#omitted",
        f"PROJECT GUIDE NOT LOADED. {path.name} in {root} could not be read safely: it is "
        "a link to a file outside this project, a link whose target is missing, a managed "
        "memory file, a hard link, or otherwise unreadable. Do not assume its contents. "
        f"If it should apply, ask the user to make {path.name} a regular file inside {root}.",
    )


def _skipped_managed_note(skipped: list[Path], template: str) -> tuple[str, str] | None:
    """The in-band note naming wildcard entries pruned as managed state, or ``None``.

    The prune is a name-prefix heuristic and stays fail-safe: an entry whose
    top-level name starts with ``memory``/``lessons`` in a managed workspace is
    never read. An ordinary project entry can share that prefix, so -- like the
    ``#omitted`` note for a refused guide -- the agent is told which entries were
    left out instead of the snapshot dropping them without a trace.

    The source is keyed by *template*: a turn that merges the owner template's
    documents with a different execution template's must see two distinct
    sources, since each template's globs can skip different entries.
    """
    unique = list(dict.fromkeys(skipped))
    if not unique:
        return None
    listed = ", ".join(str(path) for path in unique[:_MAX_SKIPPED_LISTED])
    more = len(unique) - _MAX_SKIPPED_LISTED
    if more > 0:
        listed += f", and {more} more"
    return (
        f"{ESSENTIAL_MANAGED_SKIP_SOURCE}:{template}",
        f"PROJECT ENTRIES NOT LOADED. {len(unique)} entr{'y' if len(unique) == 1 else 'ies'} "
        f"matched a declared resource pattern but were skipped because the name matches "
        f"managed memory/lessons state: {listed}. Do not assume their contents. If one is "
        "project content, ask the user to rename it so its name does not start with "
        "'memory' or 'lessons'.",
    )


def _skipped_linked_note(linked: list[Path]) -> tuple[str, str] | None:
    """The in-band note naming steering links the implicit scan left out, or ``None``.

    Global and project steering are read because they exist, not because a
    template names them -- the same footing as the project-root ``AGENTS.md`` in
    :func:`_read_implicit_guide`. A link there therefore must not refuse every
    session start of the member; it is left out, still unread, and named here so
    the agent does not assume its contents. kiro-cli itself follows the link and
    may load the file natively.
    """
    unique = list(dict.fromkeys(linked))
    if not unique:
        return None
    listed = ", ".join(str(path) for path in unique[:_MAX_SKIPPED_LISTED])
    more = len(unique) - _MAX_SKIPPED_LISTED
    if more > 0:
        listed += f", and {more} more"
    return (
        ESSENTIAL_LINKED_SKIP_SOURCE,
        f"LINKED STEERING NOT IN THIS SNAPSHOT. {len(unique)} "
        f"entr{'y' if len(unique) == 1 else 'ies'} on the steering scan path "
        f"{'is a link' if len(unique) == 1 else 'are links'}, which this snapshot does "
        f"not read: {listed}. The host may still load linked steering natively, so its "
        "text can appear elsewhere in your context; this note only says the snapshot "
        "does not carry it.",
    )


def _skipped_unreadable_note(unreadable: list[Path], template: str) -> tuple[str, str] | None:
    """The in-band note naming steering documents the descriptor read refused, or ``None``.

    An installer that places steering by hard link (or a file that carries a
    reparse point that is not a link) passes the path screen and containment,
    then is refused by :func:`safe_read_file_bytes_nolink`. The file is still
    not read; only the consequence differs: it is left out and named here, so
    the member starts and the agent does not assume its contents. kiro-cli
    reads the file natively.
    """
    unique = list(dict.fromkeys(unreadable))
    if not unique:
        return None
    listed = ", ".join(str(path) for path in unique[:_MAX_SKIPPED_LISTED])
    more = len(unique) - _MAX_SKIPPED_LISTED
    if more > 0:
        listed += f", and {more} more"
    return (
        f"{ESSENTIAL_UNREADABLE_SKIP_SOURCE}:{template}",
        f"STEERING NOT IN THIS SNAPSHOT. {len(unique)} steering "
        f"file{'' if len(unique) == 1 else 's'} could not be read safely (a hard link, "
        f"a reparse point that is not a link, or otherwise unreadable) and "
        f"{'was' if len(unique) == 1 else 'were'} left out: {listed}. The host may "
        "still load them natively, so their text can appear elsewhere in your context; "
        "this note only says the snapshot does not carry them.",
    )


def _skipped_oversized_note(
    oversized: list[tuple[Path, int]], template: str
) -> tuple[str, str] | None:
    """The in-band note naming steering documents over the read cap, or ``None``.

    Each entry is ``(path, measured size in bytes)``. The file is not read past
    the cap and is left out whole, so the member starts and the agent does not assume
    its contents; the note gives the size and the cap so the user knows what to
    trim. kiro-cli applies its own limits when it loads the file natively.
    """
    unique = list(dict.fromkeys(oversized))
    if not unique:
        return None
    listed = ", ".join(f"{path} ({size:,} bytes)" for path, size in unique[:_MAX_SKIPPED_LISTED])
    more = len(unique) - _MAX_SKIPPED_LISTED
    if more > 0:
        listed += f", and {more} more"
    return (
        f"{ESSENTIAL_OVERSIZED_SKIP_SOURCE}:{template}",
        f"STEERING NOT IN THIS SNAPSHOT. {len(unique)} steering "
        f"file{'' if len(unique) == 1 else 's'} {'is' if len(unique) == 1 else 'are'} "
        f"over the {_MAX_SOURCE_BYTES:,}-byte per-file limit and "
        f"{'was' if len(unique) == 1 else 'were'} left out: {listed}. The host may "
        "still load them natively, so their text can appear elsewhere in your context; "
        "this note only says the snapshot does not carry them. To load one here, "
        "ask the user to shorten it or split it into smaller files.",
    )


def _skipped_over_cap_note(over_cap: list[Path], template: str) -> tuple[str, str] | None:
    """The in-band note naming steering left out past the document cap, or ``None``.

    Global and project steering are read because they exist, so a steering folder
    with more than ``_MAX_DOCUMENTS`` files must not stop every member turn. The
    first files in the scan's sorted order are kept, the rest are left out unread,
    and this note says how many and names the first few. A member's own sources
    (persona, ``SOUL.md``, declared non-steering resources) take a slot from the
    last kept steering file before they would be refused.
    """
    # Sorted, so the first files named are the ones right after the last kept one.
    unique = sorted(dict.fromkeys(over_cap), key=str)
    if not unique:
        return None
    listed = ", ".join(str(path) for path in unique[:_MAX_SKIPPED_LISTED])
    more = len(unique) - _MAX_SKIPPED_LISTED
    if more > 0:
        listed += f", and {more} more"
    return (
        f"{ESSENTIAL_OVER_CAP_SKIP_SOURCE}:{template}",
        f"STEERING NOT IN THIS SNAPSHOT. {len(unique)} steering "
        f"file{'' if len(unique) == 1 else 's'} {'was' if len(unique) == 1 else 'were'} "
        f"left out because this snapshot holds at most {_MAX_DOCUMENTS} documents: "
        f"{listed}. The host may still load them natively, so their text can appear "
        "elsewhere in your context; this note only says the snapshot does not carry "
        "them. To load them here, ask the user to merge small steering files or move "
        "ones this agent does not need out of the steering folder.",
    )


def _missing_declared_note(missing: list[Path], template: str) -> tuple[str, str] | None:
    """The in-band note naming declared resources that do not exist, or ``None``.

    kiro-cli skips a declared ``file://`` resource that is absent, so a template
    shipping ``file://AGENTS.md`` (or a subagent starting in an empty folder)
    must not refuse the session here either. Like the ``#omitted`` note for a
    refused guide, the agent is told which declared files were not there.
    """
    unique = list(dict.fromkeys(missing))
    if not unique:
        return None
    listed = ", ".join(str(path) for path in unique[:_MAX_SKIPPED_LISTED])
    more = len(unique) - _MAX_SKIPPED_LISTED
    if more > 0:
        listed += f", and {more} more"
    return (
        f"{ESSENTIAL_MISSING_SKIP_SOURCE}:{template}",
        f"DECLARED RESOURCES NOT FOUND. {len(unique)} "
        f"file{'' if len(unique) == 1 else 's'} the agent template declares "
        f"{'does' if len(unique) == 1 else 'do'} not exist and "
        f"{'was' if len(unique) == 1 else 'were'} skipped: {listed}. Do not assume "
        "their contents.",
    )


def _outside_declared_note(outside: list[Path], template: str) -> tuple[str, str] | None:
    """The in-band note naming absolute declarations left out as outside home, or ``None``.

    On a cloud desktop a folder under home (such as ``~/workplace``) is often
    a link to another volume. kiro-cli follows the link and loads what the
    template declares there; the snapshot does not read outside its root, so the
    link is left out unread and named here, and the member still starts.
    """
    unique = list(dict.fromkeys(outside))
    if not unique:
        return None
    listed = ", ".join(str(path) for path in unique[:_MAX_SKIPPED_LISTED])
    more = len(unique) - _MAX_SKIPPED_LISTED
    if more > 0:
        listed += f", and {more} more"
    return (
        f"{ESSENTIAL_OUTSIDE_SKIP_SOURCE}:{template}",
        f"DECLARED RESOURCES NOT IN THIS SNAPSHOT. {len(unique)} "
        f"path{'' if len(unique) == 1 else 's'} the agent template declares by absolute "
        f"path {'resolves' if len(unique) == 1 else 'resolve'} outside the home folder "
        f"(for example through a linked folder) and {'was' if len(unique) == 1 else 'were'} "
        f"left out unread: {listed}. The host may still load them natively, so their text "
        "can appear elsewhere in your context; this note only says the snapshot does not "
        "carry them. To load one here, ask the user to keep a regular copy of it inside "
        "the home folder and declare that path.",
    )
