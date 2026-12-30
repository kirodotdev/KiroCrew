"""Which steering files one chat receives: the verdicts the per-chat list shows.

A read-only plan, never a second loader. Where Crew writes the steering text, the
verdict is read from the writer itself; where a harness loads it, the plan says so:

1. A crew member's chat carries its steering in the member essentials envelope
   (``context_assembly.member``), which decides per guide: ``briefing``.
2. KAS reports ``native_steering`` and loads the trees itself, honouring
   ``inclusion``: ``harness``.
3. kiro-cli loads them from Crew's view while the workspace inherits its default
   resources (``context._project_steering_delivered``), and otherwise loads the
   documents the agent's own ``resources`` name: ``harness`` for those, ``no``
   for the rest, and ``harness`` with ``agent_spec_unread`` when the plan cannot
   tell which spec serves the chat.
4. The Claude Code seam, Codex, OpenCode and Pi load them through ``steering_resources_part``,
   only for the Kiro Crew default agent. The documents come from
   :func:`kiro_crew.context_assembly.agent_spec.steering_resource_documents`, the
   same list the loader joins: ``yes`` for each it keeps, ``no`` for one it reads
   and withholds, ``no`` for a listed file it does not pick up, and a row of its own
   for a document it loads from outside the two trees (``AGENTS.md`` on Claude
   Code). Codex, OpenCode and Pi read the project's ``AGENTS.md`` themselves, and so
   does a Claude Code session that loads the project's memory files when its
   ``CLAUDE.md`` imports or links to it (:func:`claude_memory_imports_agents_md`), so
   there the load and the list leave it out. A steering file a live Claude Code
   session loads itself from ``~/.claude/rules``
   (:func:`claude_user_memory_files`) is ``harness`` for any agent, a member's
   chat included: Crew leaves its own copy out.
5. Every other harness has no path for them: ``no``.

Folder steering (``steering_dirs``) is rendered by Crew on every harness; the caller
renders it the way the turn does (the same delivery snapshot and cap) and passes
which documents the bounded section kept. A member chat's folder guides are
``briefing``: its essentials envelope decides them.
"""

from __future__ import annotations

import contextvars
import hashlib
import itertools
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Final, TypeGuard

from kiro_crew.hooks import safe_read_prefix, validate_file_path
from kiro_crew.messaging.split import FENCE_OUTSIDE, iter_fence_lines
from kiro_crew.platform_compat_links import strip_extended_length_prefix

logger = logging.getLogger(__name__)

#: Values of ``reaches``. ``harness`` and ``briefing`` mean another loader decides
#: by its own rules, so the list does not claim either way.
REACHES_YES: Final = "yes"
REACHES_NO: Final = "no"
REACHES_HARNESS: Final = "harness"
REACHES_BRIEFING: Final = "briefing"

#: Values of ``reason``, one per gate above; ``""`` for a ``yes``.
REASON_MEMBER_BRIEFING: Final = "member_briefing"
REASON_HARNESS_NATIVE: Final = "harness_native"
REASON_AGENT_RESOURCES: Final = "agent_resources"
REASON_AGENT_SPEC_UNREAD: Final = "agent_spec_unread"
REASON_INHERITANCE_OFF: Final = "inheritance_off"
REASON_CUSTOM_AGENT: Final = "custom_agent"
REASON_INCLUSION_WITHHELD: Final = "inclusion_withheld"
REASON_LINK_NOT_ADMITTED: Final = "link_not_admitted"
REASON_NOT_LOADED: Final = "not_loaded"
REASON_FOLDER_CAP: Final = "folder_cap"
REASON_HARNESS_HAS_NO_PATH: Final = "harness_has_no_path"
REASON_SWITCHED_OFF: Final = "switched_off"

#: Values of ``switch``: whether this chat can switch the file off.
SWITCH_ON: Final = "on"
SWITCH_OFF: Final = "off"
SWITCH_UNAVAILABLE: Final = "unavailable"
SWITCH_NONE: Final = "none"

#: Values of a document's state in Crew's steering load.
LOADER_KEPT: Final = "kept"
LOADER_WITHHELD: Final = "withheld"

_ALWAYS: Final = "always"
#: ``applies`` for a document whose mode the listing could not read.
APPLIES_UNKNOWN: Final = "unknown"

#: Claude Code's documented maximum depth of nested ``@path`` imports.
_CLAUDE_IMPORT_HOPS: Final = 5
#: Import targets one walk judges, as many files as the steering listing lists; the
#: text of a memory file cannot make the walk do more, and later imports are not followed.
_CLAUDE_IMPORT_TARGETS: Final = 500
#: An ``@path`` token at a line start or after whitespace; ``\ `` escapes a space.
#: A backtick-quoted `` `@path` `` is not one: a backtick precedes its ``@``.
_CLAUDE_IMPORT: Final = re.compile(r"(?:^|(?<=\s))@((?:\\ |\S)+)")
#: A run of backticks: an inline code span opens with one and closes at the next run
#: of the same length.
_BACKTICK_RUN: Final = re.compile(r"`+")
#: Bytes of each memory or imported file scanned, the steering listing's per-file cap.
_CLAUDE_MEMORY_READ_BYTES: Final = 262_144
#: Seconds one read of the user's rules may hold a session start or a turn.
_USER_MEMORY_READ_S: Final = 5.0
#: Held by the one read that runs, until its disk answers.
_user_memory_reading = threading.Lock()
#: Set while that read is past its time.
_user_memory_late = threading.Event()


def declared_steering_targets(agent: str | None, project: str | None) -> frozenset[Path] | None:
    """Resolved ``.md`` targets the agent's own ``file://`` resources match, or ``None``.

    Read the way :func:`kiro_crew.context._load_steering_resources` reads
    ``kirocrew.json``: through the hardened agent-spec reader, each entry anchored by
    ``_steering_glob_anchor``. ``None`` means the plan cannot tell which spec kiro-cli
    serves (:func:`_served_spec`), so the caller must not claim either way.
    """
    from kiro_crew.context_assembly.agent_spec import _steering_glob_anchor
    from kiro_crew.file_uri import file_uri_path_text

    served = _served_spec(agent, project)
    if served is None:
        return None
    project_root = Path(project).expanduser() if project else None
    declared = served[1].get("resources", [])
    targets: set[Path] = set()
    for res in declared if isinstance(declared, list) else []:
        if not isinstance(res, str) or not res.startswith("file://"):
            continue
        try:
            anchor, pattern = _steering_glob_anchor(file_uri_path_text(res), project_root)
            # Spelled plain, as `_resolved_target` is, so the two match under a
            # ``\\?\`` project directory too.
            targets.update(
                strip_extended_length_prefix(p.resolve())
                for p in anchor.glob(pattern)
                if p.suffix == ".md"
            )
        except (OSError, ValueError, RuntimeError):
            continue
    return frozenset(targets)


def _served_spec(agent: str | None, project: str | None) -> tuple[Path, dict[str, Any]] | None:
    """The spec file kiro-cli serves for *agent* and what it holds, or ``None`` for one that
    cannot be told: a pinned name, a project spec of that name (kiro-cli reads it first),
    or a spec that cannot be read."""
    from kiro_crew import context as ctx
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.agent_spec_pins import spec_pin_for
    from kiro_crew.config.paths import project_agents_dir

    name = agent or "kirocrew"
    if spec_pin_for(name) is not None:
        return None
    if project and (project_agents_dir(Path(project).expanduser()) / f"{name}.json").exists():
        return None
    spec_path = ctx.kiro_agents_dir() / f"{name}.json"
    if not spec_path.is_file():
        return None
    spec = _read_agent_spec(spec_path, operation="steering_plan", source="dashboard")
    return None if spec is None else (spec_path, spec)


def may_load(path: Path, agent: str | None, project: str) -> bool:
    """Whether a session of *agent* in *project* can load *path*, by the agent's own
    ``file://`` resources and prompt or a ``CLAUDE.md``. Blocking; a disk error is raised.

    The ``CLAUDE.md`` files count for the gateway's own Claude directory and for every
    harness profile's, since any of them may be the one the session runs on.

    ``True`` when the spec cannot be told. Each file is looked for as the loader looks for it
    (``_steering_glob_anchor``, with the entries it adds itself; the walk of the imports), so a
    link that it follows counts for what it leads to.
    """
    from kiro_crew.agent_sdk.agent_specs import expand_prompt_ref, spec_prompt
    from kiro_crew.config.paths import at_or_under
    from kiro_crew.context_assembly import agent_spec
    from kiro_crew.file_uri import file_uri_path_text

    served = _served_spec(agent, project)
    if served is None or not isinstance(served[1].get("resources", []), list):
        return True
    spec_path, spec = served
    # A chat of any harness profile reads its own directory's CLAUDE.md and imports,
    # and which profile the asking chat runs on is not known here: count them all.
    from kiro_crew.agent_sdk.harness_profiles import fenced_profile_roots

    places = [*_claude_memory_targets(project, with_missing=True)]
    for variable, root in fenced_profile_roots():
        if variable == "CLAUDE_CONFIG_DIR":
            places += _claude_memory_targets(project, root, with_missing=True)
    prompt = spec_prompt(spec)
    if isinstance(prompt, str) and prompt.startswith("file://"):
        places.append(spec_path.parent / expand_prompt_ref(file_uri_path_text(prompt)))
    is_new = not os.path.lexists(path)
    project_root = Path(project).expanduser() if project else None
    for entry in (
        *spec.get("resources", []),
        agent_spec._GLOBAL_DEFAULT_RESOURCE,
        *agent_spec._PROJECT_DEFAULT_RESOURCES,
    ):
        if not isinstance(entry, str) or not entry.startswith("file://"):
            continue
        anchor, pattern = agent_spec._steering_glob_anchor(file_uri_path_text(entry), project_root)
        places += anchor.glob(pattern)
        if is_new:
            places += _places_of_a_new_file(anchor, Path(pattern), path.suffix)
    plain = (strip_extended_length_prefix(place.resolve()) for place in places)
    return any(at_or_under(path, place, candidate=True) for place in plain)


def _places_of_a_new_file(anchor: Path, pattern: Path, ending: str) -> Iterator[Path]:
    """Where *pattern* can find a file with *ending* that is not there yet: the place it names,
    or the folder where its wildcards start and each one that they find. *anchor* is no pattern."""

    def is_open(text: str) -> bool:
        return any(mark in text for mark in "*?[")

    named = list(itertools.takewhile(lambda part: not is_open(part), pattern.parts))
    asked = pattern.suffix.casefold()
    if len(named) == len(pattern.parts) or asked in ("", ending) or is_open(asked):
        yield anchor.joinpath(*named)
        if is_open(str(pattern.parent)):
            yield from anchor.glob(str(pattern.parent))


def entries_matching_a_file(entries: Sequence[str], project: str | None) -> list[str]:
    """The ``file://`` *entries* that match at least one file, in order.

    Each is anchored as kiro-cli anchors it (``_steering_glob_anchor``). An entry
    matching nothing loads nothing on any backend, so a row naming it as unread
    would report a loss that cannot happen. One that cannot be resolved is kept:
    the plan cannot tell, so it must not hide it.
    """
    from kiro_crew.context_assembly.agent_spec import _steering_glob_anchor
    from kiro_crew.file_uri import file_uri_path_text

    project_root = Path(project).expanduser() if project else None
    kept: list[str] = []
    for entry in entries:
        try:
            anchor, pattern = _steering_glob_anchor(file_uri_path_text(entry), project_root)
            if any(p.is_file() for p in anchor.glob(pattern)):
                kept.append(entry)
        except (OSError, ValueError, RuntimeError):
            kept.append(entry)
    return kept


def _loads_through_crew(
    provider_type: str, native_steering: bool, agent: str | None, is_member: bool
) -> bool:
    """Whether this chat's turns run Crew's steering load (``steering_resources_part``)."""
    from kiro_crew import context as ctx
    from kiro_crew.agent_files import is_kirocrew_default_agent

    return (
        not is_member
        and not native_steering
        and ctx.acp_driver.crew_loads_spec_steering(provider_type)
        and (not agent or is_kirocrew_default_agent(agent))
    )


def tree_verdict(
    *,
    provider_type: str,
    native_steering: bool,
    project: str | None,
    agent: str | None,
    is_member: bool,
    target: Path | None = None,
    declared: Collection[Path] | None = None,
    loaded: str | None = None,
    linked: bool = False,
    harness_loaded: Collection[Path] = frozenset(),
) -> tuple[str, str]:
    """``(reaches, reason)`` for one global or project steering document.

    *provider_type* is the session's provider label (``provider_label``). *target* is
    the document's resolved path. *declared* is :func:`declared_steering_targets` for
    the chat's agent. *loaded* is the document's state in Crew's steering load
    (:data:`LOADER_KEPT`, :data:`LOADER_WITHHELD`, or ``None`` when that load does
    not pick it up), and *linked* whether the listing found it through a link.
    *harness_loaded* are resolved files this session's Claude Code loads itself
    (``claude_loaded_user_files``), whoever the chat's agent is.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    if target is not None and target in harness_loaded:
        return REACHES_HARNESS, REASON_HARNESS_NATIVE
    if is_member:
        return REACHES_BRIEFING, REASON_MEMBER_BRIEFING
    if native_steering:
        return REACHES_HARNESS, REASON_HARNESS_NATIVE
    if ctx.label_inherits_kiro_defaults(provider_type):
        if ctx._project_steering_delivered(provider_type, False, project):
            return REACHES_HARNESS, REASON_HARNESS_NATIVE
        if declared is None:
            return REACHES_HARNESS, REASON_AGENT_SPEC_UNREAD
        if target is not None and target in declared:
            return REACHES_HARNESS, REASON_AGENT_RESOURCES
        return REACHES_NO, REASON_INHERITANCE_OFF
    if ctx.acp_driver.crew_loads_spec_steering(provider_type):
        if not _loads_through_crew(provider_type, native_steering, agent, is_member):
            return REACHES_NO, REASON_CUSTOM_AGENT
        if loaded == LOADER_KEPT:
            return REACHES_YES, ""
        if loaded == LOADER_WITHHELD:
            return REACHES_NO, REASON_INCLUSION_WITHHELD
        return REACHES_NO, REASON_LINK_NOT_ADMITTED if linked else REASON_NOT_LOADED
    return REACHES_NO, REASON_HARNESS_HAS_NO_PATH


def _tree_root(entry: dict[str, Any], project: str | None) -> Path | None:
    """The steering tree one listed entry sits in, or ``None`` when it has none."""
    if entry.get("source") == "user":
        return Path.home() / ".kiro" / "steering"
    if project:
        return Path(project) / ".kiro" / "steering"
    return None


def _resolved_target(entry: dict[str, Any], project: str | None) -> Path | None:
    r"""The resolved path of one listed entry, or ``None`` when it has none.

    Spelled without Windows' ``\\?\`` prefix, as every steering identity the plan
    compares is (the load's documents, the switched-off set, the memory targets):
    a ``\\?\`` project directory or a racing resolve keeps the prefix, and one
    spelling in a set of plain ones would read a loaded document as not loaded.
    """
    root = _tree_root(entry, project)
    rel = entry.get("rel")
    if root is None or not isinstance(rel, str) or not rel:
        return None
    try:
        return strip_extended_length_prefix((root / rel).resolve())
    except (OSError, RuntimeError):
        return None


def _inside_tree(target: Path, entry: dict[str, Any], project: str | None) -> bool:
    """Whether *target* resolves inside the entry's own steering tree.

    A link out of the tree can name a file the harness loads by itself
    (``~/.claude/CLAUDE.md``), so only an in-tree file is Crew's alone to send.
    Only the home or project anchor is resolved: ``.kiro/steering`` is appended
    as written, so a tree root that is itself a link elsewhere holds nothing.
    """
    if entry.get("source") == "user":
        anchor = Path.home()
    elif project:
        anchor = Path(project)
    else:
        return False
    try:
        tree = strip_extended_length_prefix(anchor.resolve()) / ".kiro" / "steering"
        return strip_extended_length_prefix(target).is_relative_to(tree)
    except (OSError, RuntimeError):
        return False


def _claude_memory_targets(
    project: str | None, config_dir: str | None = None, *, with_missing: bool = False
) -> frozenset[Path]:
    """Resolved targets of the memory files Claude Code reads by itself.

    ``CLAUDE.md`` in the user's Claude config directory (the one the ``claude``
    CLI resolves: *config_dir*, the chat's own ``CLAUDE_CONFIG_DIR`` when a harness
    profile sets one, else the gateway's ``CLAUDE_CONFIG_DIR``, else ``~/.claude``),
    and ``CLAUDE.md``, ``CLAUDE.local.md`` and ``.claude/CLAUDE.md`` in the project
    and each folder above it. A memory file that is a link into a steering tree makes that tree
    file natively read, and so does every file it imports: ``@path`` imports are
    followed relative to the importing file, ``~/`` expanded, outside fenced code
    blocks, up to five hops and :data:`_CLAUDE_IMPORT_TARGETS` targets. *with_missing*
    adds what would be read once a file is there: the names and imports with none yet.
    """
    # The resolution the ``claude`` CLI makes; ``acp.claude_settings_sources`` holds
    # the same rule, which application code may not import.
    override = config_dir or os.environ.get("CLAUDE_CONFIG_DIR")
    names: list[Path] = [(Path(override) if override else Path.home() / ".claude") / "CLAUDE.md"]
    if project:
        try:
            start = Path(project).expanduser().resolve()
        except (OSError, RuntimeError):
            start = None
        for folder in (start, *start.parents) if start is not None else ():
            names += [folder / "CLAUDE.md", folder / "CLAUDE.local.md"]
            names.append(folder / ".claude" / "CLAUDE.md")
    found: set[Path] = set()
    missing: set[Path] = set()
    held: list[Path] = []
    for name in names:
        try:
            if name.is_file():
                found.add(strip_extended_length_prefix(name.resolve()))
                held.append(name)
            elif with_missing:
                missing.add(strip_extended_length_prefix(name.resolve()))
        except (OSError, RuntimeError):
            continue
    _walk_claude_imports(held, found, missing=missing)
    return frozenset(found | missing) if with_missing else frozenset(found)


def claude_imports_inside(holders: Sequence[Path], root: Path) -> list[Path]:
    """Resolved files the ``@`` imports of *holders* bring from inside *root*, in walk order.

    The walk :func:`_claude_memory_targets` makes, except that a target outside *root*
    is neither returned nor followed.
    """
    found: set[Path] = set()
    for holder in holders:
        try:
            found.add(strip_extended_length_prefix(holder.resolve()))
        except (OSError, RuntimeError):
            continue
    return _walk_claude_imports(list(holders), found, inside=root)


def _walk_claude_imports(
    held: list[Path],
    found: set[Path],
    *,
    inside: Path | None = None,
    missing: set[Path] | None = None,
) -> list[Path]:
    """Follow the ``@`` imports of *held*, adding each admitted target to *found*.

    Up to :data:`_CLAUDE_IMPORT_HOPS` hops and :data:`_CLAUDE_IMPORT_TARGETS` targets.
    Returns the targets newly reached, resolved, in walk order; with *inside*, only
    those under it. *missing* receives each target that the path gate lets through and
    where nothing is yet.
    """
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive

    reached_all: list[Path] = []
    judged = 0
    for _hop in range(_CLAUDE_IMPORT_HOPS):
        reached: list[Path] = []
        for target in _claude_imports(held):
            judged += 1
            if judged > _CLAUDE_IMPORT_TARGETS:
                return reached_all
            # The path gate before any stat: the target is file text, and on Windows
            # a stat of a UNC path it names is an SMB lookup of that host. Judged
            # inline (off the loop here), not one resolver round trip per token.
            canonical = validate_file_path(_share_as_drive(str(target)), canonical_gate=True)
            if not _claude_import_admitted(canonical):
                if missing is not None and canonical and not os.path.lexists(canonical):
                    missing.add(Path(strip_extended_length_prefix(canonical)))
                continue
            plain = Path(strip_extended_length_prefix(canonical))
            if plain in found or (inside is not None and not plain.is_relative_to(inside)):
                continue
            found.add(plain)
            reached.append(target)
            reached_all.append(plain)
        held = reached
    return reached_all


def _sandbox_masks() -> tuple[str, ...]:
    """The folders Crew's sandbox can hide from the Claude Code process in any tier: each
    tier's own under the home folder, and Crew's data home, taken whole. Each resolved
    and in one letter case, with a separator at its end."""
    from kiro_crew.config.paths import config_dir
    from kiro_crew.platform.context import current_context

    policy = current_context().sandbox
    home = Path.home()
    tiers = {*policy.strict_dirs(), *policy.cc_dirs()}
    folders = (config_dir(), *(home / name for name in tiers))
    return tuple(f"{os.path.realpath(folder)}{os.sep}".casefold() for folder in folders)


def _is_plain(path: Path, masks: tuple[str, ...]) -> bool:
    """Whether *path*, as written, has no link in it, is not on a network path, is not
    under one of *masks*, and passes the path gate.

    The written path is judged first: on Windows the gate contacts a share it names.
    """
    if path.as_posix().startswith(("//", "/net/", "/Network/")):
        return False
    if f"{path}{os.sep}".casefold().startswith(masks):
        return False
    canonical = validate_file_path(str(path), canonical_gate=True)
    return canonical is not None and strip_extended_length_prefix(canonical) == str(path)


def _plain_file(entry: Path, home: Path, masks: tuple[str, ...]) -> Path | None:
    """The file *entry* is, or the one its single link names, when nothing else on either
    path is a link (:func:`_is_plain`); otherwise ``None``. *entry* sits in a plain folder.

    So the path as written is the path the disk takes, and no folder the sandbox hides
    can be on it unseen. *home* is the resolved home folder, which is often a link.
    """
    if not entry.is_symlink():
        return entry if _is_plain(entry, masks) else None
    named = Path(strip_extended_length_prefix(os.readlink(entry)))
    below = named.as_posix()
    while below.startswith("../"):
        below = below[3:]
    if ".." in Path(below).parts:
        return None  # a step up from a folder that may itself be a link
    named = Path(os.path.normpath(entry.parent / named))
    if named.is_relative_to(Path.home()):
        named = home / named.relative_to(Path.home())
    return named if _is_plain(named, masks) else None


def _markdown_in(folder: Path) -> list[Path]:
    """The ``.md`` names directly in *folder*, hidden ones aside."""
    names = sorted(os.listdir(folder)) if folder.is_dir() else []
    return [folder / name for name in names if name.endswith(".md") and name[0] != "."]


def _claude_whole_rule(path: Path) -> bytes | None:
    """The bytes of the rule at *path* when Claude Code loads it whole at a session's
    start, else ``None``.

    Not one whose front matter names ``paths`` (it loads only beside a matching file),
    nor one past the read cap.
    """
    if not _claude_import_admitted(str(path)):
        return None
    head = safe_read_prefix(str(path), _CLAUDE_MEMORY_READ_BYTES + 1)
    if head is None or len(head) > _CLAUDE_MEMORY_READ_BYTES:
        return None
    opened = head.decode("utf-8", errors="replace").removeprefix("\ufeff").lstrip()
    if opened.startswith("---"):
        # A quoted key can spell the name with escapes, so a backslash is a doubt.
        front = opened[3:].partition("\n---")[0]
        if "paths" in front or "\\" in front:
            return None
    return head


def _shared_claude_rules(project: str | None, *, launched: bool) -> dict[str, Path]:
    """The files :func:`claude_user_memory_files` names, under the stamps
    :func:`claude_user_memory_stamps` describes."""
    from kiro_crew.agent_sdk.claude_user_memory import (
        a_source_withholds_user_memory,
        next_launch_loads_user_memory,
    )

    if os.environ.get("CLAUDE_CONFIG_DIR") or not Path.home().is_absolute():
        return {}
    if a_source_withholds_user_memory(project):
        return {}
    if not launched and not next_launch_loads_user_memory():
        return {}
    masks = _sandbox_masks()
    home = Path(os.path.realpath(Path.home()))
    claude, steering = home / ".claude", home / ".kiro" / "steering"
    rules = claude / "rules"
    if not (_is_plain(rules, masks) and _is_plain(steering, masks)):
        return {}
    sent = {_plain_file(entry, home, masks) for entry in _markdown_in(steering)}

    def times(rule: Path, file: Path) -> list[tuple[int, int, int]]:
        way = [rule.lstat(), file.stat(), rules.stat()]
        # Claude Code itself writes in ``~/.claude``, and most programs in the home folder.
        if file.parent not in (home, claude):
            way.append(file.parent.stat())
        settings = claude / "settings.json"
        if settings.exists():
            way += [settings.lstat(), settings.stat()]
        # On Windows ``st_ctime_ns`` is when a file was made, so neither time is enough alone.
        return [(step.st_ctime_ns, step.st_mtime_ns, step.st_size) for step in way]

    found: dict[str, Path] = {}
    for rule in _markdown_in(rules):
        try:
            file = _plain_file(rule, home, masks)
            if file is None or file not in sent:
                continue
            seen = times(rule, file)
            # The system opens the link itself here: text such as ``team.md/`` names no file.
            body = _claude_whole_rule(file) if os.path.samefile(rule, file) else None
            if (
                body is not None
                and _plain_file(rule, home, masks) == file
                and times(rule, file) == seen
            ):
                digest = hashlib.sha256(repr(seen).encode() + body).hexdigest()
                found[f"{digest}:{file}"] = file
        except OSError:
            continue
    return found


def _read_in_time(read: Callable[[], dict[str, Path]]) -> dict[str, Path]:
    """What *read* answers, or nothing when it fails or takes too long.

    A file can be on a disk that does not answer, and nothing ends a system call that
    waits for one. So the read has a thread of its own, which never holds the process
    open. One runs at a time, and nobody waits behind a late one.
    """
    end = time.monotonic() + _USER_MEMORY_READ_S
    wait = 0.0 if _user_memory_late.is_set() else _USER_MEMORY_READ_S
    if not _user_memory_reading.acquire(timeout=wait):
        return {}
    answers: list[dict[str, Path]] = []

    def run() -> None:
        try:
            answers.append(read())
        except Exception as exc:  # noqa: BLE001 - a steering read must never fail a turn
            logger.debug("claude user memory not read: %s", type(exc).__name__)
        finally:
            _user_memory_late.clear()
            _user_memory_reading.release()

    reader = threading.Thread(
        target=contextvars.copy_context().run, args=(run,), name="claude-user-memory", daemon=True
    )
    try:
        reader.start()
    except RuntimeError as exc:  # no thread to be had
        _user_memory_reading.release()
        logger.debug("claude user memory not read: %s", type(exc).__name__)
        return {}
    reader.join(max(0.0, end - time.monotonic()))
    if reader.is_alive():
        _user_memory_late.set()
        logger.debug("claude user memory not read in time")
        return {}
    return answers[0] if answers else {}


def claude_user_memory_files(project: str | None) -> frozenset[Path]:
    """Files directly in both ``~/.kiro/steering`` and ``~/.claude/rules`` that Claude
    Code is certain to load whole.

    On each side the file itself or one link to it, with no other link on the way
    (:func:`_plain_file`). Empty with a ``CLAUDE_CONFIG_DIR``, or when a settings file or
    the environment of a process launched now can keep Claude Code from a rule. Read from
    disk on every call. A file left out here is only sent twice; one wrongly listed would
    reach the chat never, so every doubt leaves the file out.
    """
    return frozenset(_read_in_time(lambda: _shared_claude_rules(project, launched=False)).values())


def claude_user_memory_stamps(project: str | None) -> dict[str, Path]:
    """The :func:`claude_user_memory_files` of a running process, whose own environment
    its session answers for (``LLMProvider.user_memory_loaded``).

    Each is under a stamp: a digest of its bytes and of the times and sizes of it, its
    link, their folders and the user's settings file, then its path. So a file that was
    edited, or taken out and put back, gets a new stamp: Claude Code may have read its
    folder in between.
    """
    return _read_in_time(lambda: _shared_claude_rules(project, launched=True))


def stamped_paths(stamps: Iterable[str]) -> frozenset[str]:
    """The path in each of *stamps* (:func:`claude_user_memory_stamps`)."""
    return frozenset(stamp.split(":", 1)[1] for stamp in stamps)


def claude_memory_imports_agents_md(project: str | None) -> bool:
    """Whether the project's own Claude Code memory file brings ``<project>/AGENTS.md``.

    ``<project>/CLAUDE.md`` or ``<project>/.claude/CLAUDE.md`` either resolves to that
    file (a link) or carries a direct ``@`` import of it, resolved relative to its own
    folder. Read from disk on every call, never cached. A chain of imports, a memory
    file in a folder above, ``CLAUDE.local.md`` and the user's own ``CLAUDE.md`` are not
    counted: a miss only leaves Crew's copy in.
    """
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive

    if not project:
        return False
    try:
        root = Path(project).expanduser()
        agents_md = (root / "AGENTS.md").resolve()
    except (OSError, RuntimeError):
        return False
    holders: list[Path] = []
    for name in (root / "CLAUDE.md", root / ".claude" / "CLAUDE.md"):
        try:
            if not name.is_file():
                continue
            if name.resolve() == agents_md:
                return True
        except (OSError, RuntimeError):
            continue
        holders.append(name)
    for target in _claude_imports(holders):
        # The path gate before any stat, as in :func:`_claude_memory_targets`.
        canonical = validate_file_path(_share_as_drive(str(target)), canonical_gate=True)
        if _claude_import_admitted(canonical) and Path(canonical) == agents_md:
            return True
    return False


def _claude_import_admitted(canonical: str | None) -> TypeGuard[str]:
    """Whether a gated ``@`` import target is a file; a skip is logged with its reason only.

    The reason word and nothing else, never the path, so a support bundle can tell a
    gate refusal (a spelling the canonical gate turned away) from a missing file.
    """
    if canonical is None:
        logger.debug("claude import skipped: reason=gate_refused")
        return False
    if not os.path.isfile(canonical):
        logger.debug("claude import skipped: reason=not_a_file")
        return False
    return True


def _without_code_spans(line: str) -> str:
    """*line* with each inline code span cut out: Claude Code expands no import in one.

    A span opens at a run of backticks and closes at the next run of the same length;
    a run with no partner is literal text. One pass over the runs, so a line of
    backticks costs time in proportion to its length.
    """
    runs = list(_BACKTICK_RUN.finditer(line))
    if len(runs) < 2:
        return line
    partner: list[int | None] = [None] * len(runs)
    later: dict[int, int] = {}
    for i in range(len(runs) - 1, -1, -1):
        size = len(runs[i].group())
        partner[i] = later.get(size)
        later[size] = i
    kept: list[str] = []
    start = i = 0
    while i < len(runs):
        close = partner[i]
        if close is None:
            i += 1
            continue
        # One backtick in its place, so an ``@`` glued to the closing run stays no import.
        kept += [line[start : runs[i].start()], "`"]
        start = runs[close].end()
        i = close + 1
    kept.append(line[start:])
    return "".join(kept)


def _claude_imports(holders: Iterable[Path]) -> Iterator[Path]:
    """The ``@path`` imports in *holders*, outside fenced code blocks and inline code
    spans, read lazily."""
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive

    for holder in holders:
        # Through the sensitive-path gate: an import can name a credential file.
        head = safe_read_prefix(_share_as_drive(str(holder)), _CLAUDE_MEMORY_READ_BYTES)
        if head is None:
            continue
        # A byte-order mark is not part of line 1: left in, it hides an import there.
        text = head.decode("utf-8", errors="replace").removeprefix("\ufeff")
        # The shared fence machine decides what is inside a block. Lines reach it with
        # their indentation removed, as this reader has always read them, so a fence
        # nested in a list item still counts as one.
        dedented = "\n".join(line.lstrip() for line in text.splitlines())
        for line, role in iter_fence_lines(dedented):
            if role != FENCE_OUTSIDE:
                continue
            for match in _CLAUDE_IMPORT.finditer(_without_code_spans(line)):
                path = match.group(1).replace("\\ ", " ")
                if path.startswith("~/"):
                    yield Path.home() / path[2:]
                else:
                    # An absolute *path* replaces ``holder.parent`` whole.
                    yield holder.parent / path


def chat_steering_plan(
    *,
    listed: Sequence[dict[str, Any]],
    folder_documents: Sequence[str],
    provider_type: str,
    native_steering: bool,
    project: str | None,
    agent: str | None,
    is_member: bool,
    folder_cut: Sequence[str] = (),
    loader_documents: Sequence[tuple[str, Path, bool]] = (),
    loader_omitted: Collection[Path] = frozenset(),
    folder_resolved: Mapping[str, str] | None = None,
    steering_off: Collection[str] = frozenset(),
    harness_loaded: Collection[Path] | None = None,
    claude_config_dir: str | None = None,
) -> list[dict[str, str]]:
    """One row per steering file this chat may receive.

    *listed* is ``list_steering_blocking``'s ``files`` (sources ``user`` and
    ``workspace``). *folder_documents* is the display path of every folder document
    the bounded folder section keeps and *folder_cut* of every one it leaves out, in
    the same spelling. A listed file the folder delivers (a folder that declares a
    tree the harness does not load) keeps one row, marked ``yes``.
    *loader_documents* is ``(display path, resolved path, kept)`` for each document
    Crew's steering load admits, one the harness loads itself included, and
    *loader_omitted* the resolved paths of the kept ones its budget leaves out.
    *folder_resolved* maps a folder document's display path to its resolved path, and
    *steering_off* holds the resolved paths this chat switched off (:mod:`kiro_crew.steering_off`); the caller still lists those.
    *harness_loaded* is :func:`tree_verdict`'s, ``None`` for a chat with no live session.
    *claude_config_dir* is the chat's own ``CLAUDE_CONFIG_DIR`` when a harness profile
    sets one (:func:`_claude_memory_targets`).
    """
    from kiro_crew import context as ctx

    no_session = harness_loaded is None
    harness_loaded = harness_loaded or frozenset()
    folder_resolved = folder_resolved or {}

    declared = (
        declared_steering_targets(agent, project)
        if ctx.label_inherits_kiro_defaults(provider_type) and not native_steering and not is_member
        else None
    )

    via_seam = _loads_through_crew(provider_type, native_steering, agent, is_member)
    # The switch is offered where the backend's capability record honours it
    # (Claude Code today); Codex runs the same load but is not offered it.
    from kiro_crew.steering_off import honoured_for as steering_off_honoured

    honoured = steering_off_honoured(provider_type)
    switchable = via_seam and honoured
    # Files Claude Code reads by itself through a memory file or a user rule that
    # resolves to them: Crew's copy is then not the only one, so no switch is offered
    # for them. With no session yet, the user rules are those one starting now would load.
    natively_read: frozenset[Path] = frozenset()
    user_rules = claude_user_memory_files(project) if no_session and honoured else harness_loaded
    if switchable:
        natively_read = _claude_memory_targets(project, claude_config_dir).union(user_rules)
    load = {resolved: kept for _display, resolved, kept in loader_documents} if via_seam else {}
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    used: set[Path] = set()
    via_folder = set(folder_documents)
    # Files the folder section also sends: Crew's loader copy is then not the only
    # one, so no switch is offered for them.
    folder_sent = {folder_resolved[p] for p in folder_documents if p in folder_resolved}
    cut_by_folder = set(folder_cut)
    # A member chat's essentials envelope decides its folder guides too.
    folder_yes = (REACHES_BRIEFING, REASON_MEMBER_BRIEFING) if is_member else (REACHES_YES, "")
    for entry in listed:
        source = "global" if entry.get("source") == "user" else "project"
        # A link the listing did not read carries the default, not its own mode.
        readable = bool(entry.get("readable", True))
        applies = str(entry.get("inclusion") or _ALWAYS) if readable else APPLIES_UNKNOWN
        path = str(entry.get("path") or "")
        target = _resolved_target(entry, project)
        if path in via_folder:
            reaches, reason = folder_yes
        else:
            kept = load.get(target) if target is not None else None
            if target is not None and kept is not None:
                used.add(target)
                if not readable and kept:
                    applies = _ALWAYS
            if kept is None:
                loaded = None
            elif kept:
                loaded = LOADER_KEPT
            else:
                loaded = LOADER_WITHHELD
            reaches, reason = tree_verdict(
                provider_type=provider_type,
                native_steering=native_steering,
                project=project,
                agent=agent,
                is_member=is_member,
                target=target,
                declared=declared,
                loaded=loaded,
                linked=bool(entry.get("linked")),
                harness_loaded=harness_loaded,
            )
            # The folder would have carried it, and its section cap is why it does not.
            if reaches == REACHES_NO and path in cut_by_folder:
                reason = REASON_FOLDER_CAP
            # Crew's load keeps it, but past the load's own budget, and nothing else
            # (a folder document, a file Claude Code reads itself) sends it.
            if (
                reaches == REACHES_YES
                and target in loader_omitted
                and target not in natively_read
                and str(target) not in folder_sent
            ):
                reaches, reason = REACHES_NO, REASON_NOT_LOADED
        # What Crew leaves out, the session's own start still brings.
        if reaches == REACHES_NO and target is not None and target in user_rules:
            reaches, reason = REACHES_HARNESS, REASON_HARNESS_NATIVE
        # Claude Code reads no ``inclusion``: a file it loads is there from the start.
        if target is not None and target in user_rules:
            applies = _ALWAYS
        seen.add(path)
        # Crew's load drops a stored switch-off for this file's text whichever row
        # was switched, so a row for the same file through a link reads it too.
        dropped_by_load = (
            switchable
            and target is not None
            and load.get(target) is True
            and str(target) not in folder_sent
            and target not in natively_read
            and path not in via_folder
        )
        # Switchable only for an in-tree file Crew's own Claude Code load sends: the
        # folder section, a file the load withholds and anything outside the two
        # trees are not switchable.
        crew_written = (
            dropped_by_load and target is not None and _inside_tree(target, entry, project)
        )
        rows.append(
            _switched(
                {
                    "name": str(entry.get("name") or ""),
                    "path": path,
                    "source": source,
                    "applies": applies,
                    "reaches": reaches,
                    "reason": reason,
                },
                resolved=str(target) if target is not None else folder_resolved.get(path, ""),
                crew_written=crew_written,
                steering_off=steering_off,
                dropped_by_load=dropped_by_load,
            )
        )
    for display, resolved, kept in loader_documents if via_seam else ():
        if resolved in used or display in seen or str(resolved) in folder_sent:
            continue
        seen.add(display)
        if resolved in harness_loaded:
            verdict = (REACHES_HARNESS, REASON_HARNESS_NATIVE)
        elif kept and resolved in loader_omitted and resolved not in natively_read:
            verdict = (REACHES_NO, REASON_NOT_LOADED)
        elif kept:
            verdict = (REACHES_YES, "")
        else:
            verdict = (REACHES_NO, REASON_INCLUSION_WITHHELD)
        rows.append(
            _switched(
                {
                    "name": display.replace("\\", "/").rsplit("/", 1)[-1],
                    "path": display,
                    "source": "agent",
                    # A document past the budget still always applies.
                    "applies": _ALWAYS if kept or verdict[0] != REACHES_NO else APPLIES_UNKNOWN,
                    "reaches": verdict[0],
                    "reason": verdict[1],
                },
                resolved=str(resolved),
                # Outside the two trees: the harness may load it by itself.
                crew_written=False,
                steering_off=steering_off,
            )
        )
    for path, reaches, reason in [
        *((p, *folder_yes) for p in folder_documents),
        *((p, REACHES_NO, REASON_FOLDER_CAP) for p in folder_cut),
    ]:
        if path in seen:
            continue
        seen.add(path)
        rows.append(
            _switched(
                {
                    "name": path.replace("\\", "/").rsplit("/", 1)[-1],
                    "path": path,
                    "source": "folder",
                    "applies": _ALWAYS,
                    "reaches": reaches,
                    "reason": reason,
                },
                resolved=folder_resolved.get(path, ""),
                crew_written=False,
                steering_off=steering_off,
            )
        )
    return rows


def _switched(
    row: dict[str, str],
    *,
    resolved: str,
    crew_written: bool,
    steering_off: Collection[str],
    dropped_by_load: bool = False,
) -> dict[str, str]:
    """*row* with its ``switch`` state, and the verdict a switched-off file gets.

    ``on``/``off`` only for an in-tree file Crew's steering load sends on a Claude
    Code chat, the one sender the plan can name for these files; ``unavailable`` where
    the harness loads the file itself; ``none`` everywhere else, Codex, the folder
    section and the load's own out-of-tree documents (``AGENTS.md``, ``CLAUDE.md``)
    included. A row with no switch whose text the load drops because the same file
    was switched off through another row (*dropped_by_load*) reads switched off too.
    *resolved* rides
    along as ``resolved`` for the switch route and is dropped before the response.
    """
    if crew_written and resolved:
        if resolved in steering_off:
            row.update(reaches=REACHES_NO, reason=REASON_SWITCHED_OFF, switch=SWITCH_OFF)
        else:
            row["switch"] = SWITCH_ON
    elif dropped_by_load and resolved and resolved in steering_off:
        row.update(reaches=REACHES_NO, reason=REASON_SWITCHED_OFF, switch=SWITCH_NONE)
    elif row["reaches"] == REACHES_HARNESS:
        row["switch"] = SWITCH_UNAVAILABLE
    else:
        row["switch"] = SWITCH_NONE
    row["resolved"] = resolved
    return row
