"""What the agent's spec and prompt files contribute to a prompt.

The ``[AGENT SYSTEM PROMPT]`` contract: which file a session's contract comes from
(:func:`_resolve_agent_prompt`, :func:`_load_agent_prompt`, :func:`_read_prompt_file`),
the bot name and the template tokens it carries (:func:`_resolve_prompt_templates`),
and the per-session readings those tokens resolve to -- the delegation cap, the
Computer Use gate and the browse gate, each read once per session
(:func:`_session_reading`) -- with the skills its skill index leaves out: those the
rendered contract's off-blocks name, and those that start agents where the session
may not (:func:`contract_unlisted`). Beside it,
the other reads of an agent's spec: its ``includeCrewContext`` flag
(:func:`_read_include_crew_context`), its ``includeCrossSessionContext`` flag
(:func:`_read_include_cross_session_context`) and the Claude Code steering load
(:func:`_load_steering_resources`) with its admission gate
(:func:`steering_target_admissible`).

``_prompt_path``, ``_shipped_prompt``, ``kiro_agents_dir`` and ``has_dashboard_surface``
are read through :mod:`kiro_crew.context` at call time, because callers rebind them
there. Template code reads ``ContextBuilder`` attributes through the class, and the
methods read builder state through ``self``, so a class or instance patch applies.

Builder state read and written: ``_bot_name``; ``_cap_figures`` and
``_cap_figures_lock``; ``_computer_use_gates`` and ``_computer_use_gates_lock``;
``_browser_gates`` and ``_browser_gates_lock``; ``_engine_subagent_gates`` and
``_engine_subagent_gates_lock``; ``_contract_unlisted`` and
``_contract_unlisted_lock``; the class constants
``_CAP_FIGURE_SESSIONS``, ``_MAX_SUBAGENTS_TOKEN`` and ``_COMPUTER_USE_TOKEN``.

New agent-spec reads and prompt templates belong here.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.context_assembly import output_contract as _output_contract
from kiro_crew.context_assembly import sections as _sections
from kiro_crew.context_assembly import turn_message_skills as _turn_skills

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Any

    from kiro_crew.context import _ReadingT

logger = logging.getLogger("kiro_crew.context")

_WIDGET_TOKEN = "{{WIDGET_BLOCK}}"


def agent_prompt_not_held(agent_prompt: str, native_prompt: str) -> str:
    """Return the part of *agent_prompt* absent from the harness's native prompt.

    Harness records normalize the prompt they carry. Compare the same normalized
    text, and remove a held prefix only at a line boundary so an appended contract
    section still reaches the model.
    """
    prompt = agent_prompt.strip()
    held = native_prompt.strip()
    if held and prompt.startswith(held):
        rest = prompt[len(held) :]
        if not rest or rest.startswith("\n"):
            return rest.strip()
    return agent_prompt


def steering_target_admissible(resolved: Path, base: Path | None = None) -> bool:
    r"""Admission gate for a steering document's RESOLVED path.

    The session loader (:func:`_load_steering_resources`) admits a glob hit —
    symlinks included, since ``Path.resolve()`` follows them — when the target
    stays under the trust base, is a regular file, and is not a sensitive
    location. The loader passes each entry's own anchor as *base* (the
    project, the home, or an absolute entry's glob-free prefix); *base*
    defaults to ``$HOME``. The dashboard's steering listing admits a leaf
    symlink through this same predicate with the source's LINK trust base
    (``$HOME`` for ``user``, the steering root itself for ``workspace``), so
    a repository-committed link
    can never read outside the root it ships in, and the ``user`` case cannot
    disagree with what the loader injects.

    The containment compare folds Windows' ``\\?\`` prefix off both sides
    first, lexically: a resolve racing a swap of the target keeps it, and the
    document must not be left out of a session for that spelling alone. The
    ``is_file`` and sensitivity checks read *resolved* as given.
    """
    return steering_target_refusal(resolved, base) is None


def steering_target_refusal(resolved: Path, base: Path | None = None) -> str | None:
    """Why :func:`steering_target_admissible` refuses *resolved*, or ``None`` if it admits it.

    The first test that fails, as a word a log line can carry without the path:
    ``outside_base``, ``not_a_file`` or ``sensitive``.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.platform_compat_links import strip_extended_length_prefix

    base_resolved = strip_extended_length_prefix(str((base or Path.home()).resolve()))
    if not base_resolved.endswith(os.sep):
        base_resolved += os.sep  # a filesystem root already ends in one
    if not strip_extended_length_prefix(str(resolved)).startswith(base_resolved):
        return "outside_base"
    if not resolved.is_file():
        return "not_a_file"
    if ctx.is_sensitive_path(str(resolved)):
        return "sensitive"
    return None


#: The project half of the resources kiro-cli adds to an agent's own while a
#: workspace inherits its defaults (``acp/skill_projection_parts/preparation.py``):
#: the project's steering and ``AGENTS.md``, when a project is bound. The global
#: half is ``_GLOBAL_DEFAULT_RESOURCE``. A harness this load serves reads none of
#: them from the spec. Codex, OpenCode and Pi read ``AGENTS.md`` from their working
#: directory, and Claude Code reads it through a project ``CLAUDE.md`` that imports it
#: when its session loads the project's memory files, so the load leaves that file out
#: there (:func:`harness_reads_agents_md`).
_PROJECT_DEFAULT_RESOURCES = ("file://.kiro/steering/**/*.md", "file://AGENTS.md")

#: The project's own Claude Code memory files. Claude Code loads them only with the
#: ``project`` setting source, so a Claude session that leaves that source out (its
#: folder's settings files are held, or excluded) gets them from this load instead,
#: with the markdown files their ``@`` imports bring from inside the project
#: (:func:`_claude_memory_imports`).
_CLAUDE_MEMORY_NAMES = ("CLAUDE.md", ".claude/CLAUDE.md")
_CLAUDE_MEMORY_RESOURCES = tuple(f"file://{name}" for name in _CLAUDE_MEMORY_NAMES)
#: The owner's own ``CLAUDE.local.md``, which Claude Code loads with the ``local``
#: setting source instead: carried only while that source is left out.
_CLAUDE_LOCAL_MEMORY_RESOURCE = "file://CLAUDE.local.md"


#: The global half: the operator's steering under the host ``~/.kiro``. It stays
#: there under a relocated ``KIRO_HOME`` because the folder-steering dedup
#: (``folder_steering._double_load_roots``) skips the host tree as delivered on
#: the harnesses this load serves, and a root it skips must be the root this load
#: reads.
_GLOBAL_DEFAULT_RESOURCE = "file://~/.kiro/steering/**/*.md"


def _steering_glob_anchor(pattern: str, project: Path | None) -> tuple[Path, str]:
    """``(anchor directory, glob relative to it)`` for one ``file://`` *pattern*.

    kiro-cli's anchoring: ``~/`` is the home, an absolute path is globbed from
    its own glob-free prefix, and anything else is relative to the session's
    project, or to the home when none is bound. The anchor is also the trust
    base the hits are admitted against.
    """
    if pattern.startswith("~/"):
        return Path.home(), pattern[2:]
    path = Path(pattern)
    if not path.is_absolute():
        return (project or Path.home()), pattern
    parts = path.parts
    split = next(
        (i for i, part in enumerate(parts) if any(c in part for c in "*?[")), len(parts) - 1
    )
    return Path(*parts[:split]), str(Path(*parts[split:]))


def harness_reads_agents_md(
    provider_type: str | None, project: str | None, *, loads_project_memory: bool = False
) -> bool:
    """Whether the session's harness reads ``<project>/AGENTS.md`` itself.

    Codex, OpenCode and Pi do, by label. Claude Code does only when both hold:
    *loads_project_memory*, the live provider's own record that this session loads
    the project's memory files (``LLMProvider.loads_project_memory``), and the
    project's ``CLAUDE.md`` or ``.claude/CLAUDE.md`` bringing that file, read from
    disk on every call (:func:`kiro_crew.steering_plan.claude_memory_imports_agents_md`).
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    if ctx.acp_driver.reads_project_agents_md(provider_type):
        return True
    if not (loads_project_memory and ctx.is_claude_code(provider_type)):
        return False
    from kiro_crew.steering_plan import claude_memory_imports_agents_md

    return claude_memory_imports_agents_md(project)


def claude_loaded_user_files(
    provider_type: str | None, project: str | None, *, user_memory_loaded: frozenset[str]
) -> frozenset[Path]:
    """Resolved steering files the session's Claude Code loads whole from
    ``~/.claude/rules``, so Crew sends none of them again.

    Empty on every other harness. *user_memory_loaded* is the live provider's record of
    the files this session loaded when it started (``LLMProvider.user_memory_loaded``).
    Claude Code does not read them again until a compaction, so a file counts only while
    the disk still answers the same (:func:`kiro_crew.steering_plan.claude_user_memory_stamps`):
    one linked or edited since is sent by Crew.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    if not isinstance(user_memory_loaded, frozenset) or not user_memory_loaded:
        return frozenset()
    if not ctx.is_claude_code(provider_type):
        return frozenset()
    from kiro_crew.steering_plan import claude_user_memory_stamps

    now = claude_user_memory_stamps(project)
    return frozenset(path for stamp, path in now.items() if stamp in user_memory_loaded)


def _parent_claude_memory(project_root: Path | None) -> list[str]:
    """``file://`` entries for the ``CLAUDE.md`` files of each folder above *project_root*,
    up to and including its repository root (the nearest folder with a ``.git`` entry).

    Claude Code loads those parent files with the ``project`` setting source too. Outside
    a repository, and at the home folder, none are added.
    shortcut: folders above the repository root are not walked; add them if a held
    session ever needs a parent outside its repository.
    """
    if project_root is None:
        return []
    import glob

    try:
        start = project_root.resolve()
        home = Path.home().resolve()
        parents = list(start.parents)
        # Never at or above home: its .claude is the user tier, already loaded.
        if home in parents:
            parents = parents[: parents.index(home)]
        root = next((p for p in parents if (p / ".git").exists()), None)
    except (OSError, RuntimeError):
        return []
    if root is None or (start / ".git").exists():
        return []
    entries: list[str] = []
    for folder in parents[: parents.index(root) + 1]:
        anchor = glob.escape(folder.as_posix())
        entries += [f"file://{anchor}/{name}" for name in _CLAUDE_MEMORY_NAMES]
    return entries


def _claude_memory_imports(memory: list[str], project_root: Path | None) -> list[str]:
    """``file://`` entries for the markdown files the ``@`` imports of *memory* bring.

    *memory* are the carried memory entries; only the files the admission gate admits
    for them are read. An import is followed as Claude Code follows it
    (:func:`kiro_crew.steering_plan.claude_imports_inside`), but only inside
    *project_root*, and each entry names its file by its absolute path, glob-escaped,
    so the gate re-checks that file when the load reads it. A file the load already
    reads (the project's ``AGENTS.md`` among its defaults) is read once.
    shortcut: an import that leaves the project, such as a repository root
    ``CLAUDE.md``'s for a sub-folder chat, is not carried, and a member whose
    snapshot holds ``AGENTS.md`` gets a second copy when ``CLAUDE.md`` imports it.
    """
    if project_root is None or not memory:
        return []
    import glob

    from kiro_crew.platform_compat_links import strip_extended_length_prefix
    from kiro_crew.steering_plan import claude_imports_inside

    holders = [
        path
        for path, _resolved, _body in _admitted_documents(
            memory, project_root, set(), linked_anywhere=frozenset(memory)
        )
    ]
    try:
        targets = claude_imports_inside(
            holders, strip_extended_length_prefix(project_root.resolve())
        )
    except Exception as exc:  # noqa: BLE001 - a steering read must never fail a turn
        logger.debug("claude memory imports skipped: %s", type(exc).__name__)
        return []
    return [f"file://{glob.escape(t.as_posix())}" for t in targets if t.suffix == ".md"]


def crew_loads_claude_memory(
    provider_type: str | None, project: str | None, *, loads_project_memory: bool
) -> bool:
    """Whether the steering load carries the project's ``CLAUDE.md`` files.

    True on a Claude Code session with a project whose envelope left the ``project``
    setting source out (*loads_project_memory* False), so Claude Code does not read them.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    return bool(project) and not loads_project_memory and ctx.is_claude_code(provider_type)


def crew_loads_claude_local_memory(
    provider_type: str | None, project: str | None, *, local_memory_held: bool | None = None
) -> bool:
    """Whether the steering load carries the project's ``CLAUDE.local.md``.

    True on a Claude Code session whose folder's ``settings.local.json`` is held, so
    the ``local`` setting source is left out and Claude Code does not read it.
    *local_memory_held* is the live session's own record of that, taken as its envelope
    was built (``LLMProvider.local_memory_held``): a Turn on saved since does not reach
    the running session, so it keeps carrying the file until a new session starts.
    ``None`` (no live session, or no envelope sent yet) reads the folder instead.
    shortcut: a session that excludes every tier for the owner's own local file does
    not get it.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    if not project or not ctx.is_claude_code(provider_type):
        return False
    if local_memory_held is not None:
        return local_memory_held
    try:
        from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold

        return "local" in folder_hold(project).tiers
    except Exception:  # noqa: BLE001 - a steering read must never fail a turn
        logger.debug("could not check the folder's local Claude settings", exc_info=True)
        return False


def _load_steering_resources(
    project: str | None = None,
    excluded: Collection[str] = frozenset(),
    *,
    harness_reads_agents_md: bool = False,
    claude_memory: bool = False,
    claude_memory_only: bool = False,
    claude_local_memory: bool = False,
    harness_loaded: Collection[Path] = frozenset(),
) -> str:
    """The steering text :func:`steering_resource_documents` keeps, joined.

    *excluded* holds the resolved paths this chat switched off
    (:mod:`kiro_crew.steering_off`); those documents are left out. Both sides of
    that compare are spelled without Windows' extended-length prefix.
    """
    from kiro_crew.platform_compat_links import strip_extended_length_prefix

    off = {strip_extended_length_prefix(p) for p in excluded}
    documents = [
        (path, body)
        for path, resolved, body in steering_resource_documents(
            project,
            harness_reads_agents_md=harness_reads_agents_md,
            claude_memory=claude_memory,
            claude_memory_only=claude_memory_only,
            claude_local_memory=claude_local_memory,
            harness_loaded=harness_loaded,
        )
        if body is not None and str(resolved) not in off
    ]
    from kiro_crew import steering_budget

    parts, omitted = steering_budget.budget_steering_documents(documents)
    if omitted:
        logger.info(
            "steering resources over budget: %d document(s) left out (limits: %d documents, "
            "%d characters)",
            len(omitted),
            steering_budget.STEERING_RESOURCES_MAX_DOCUMENTS,
            steering_budget.STEERING_RESOURCES_MAX_CHARS,
        )
    elif parts:
        logger.debug(
            "loaded %d steering bytes from %d files", sum(len(p) for p in parts), len(parts)
        )
    return "\n".join(parts)


def steering_resource_documents(
    project: str | None = None,
    *,
    harness_reads_agents_md: bool = False,
    claude_memory: bool = False,
    claude_memory_only: bool = False,
    claude_local_memory: bool = False,
    harness_loaded: Collection[Path] = frozenset(),
) -> list[tuple[Path, Path, str | None]]:
    r"""``(path, resolved, body)`` for each document the steering load admits.

    *resolved* is the document's identity for every later compare (the chat's
    switched-off set, the per-chat steering list), spelled without Windows'
    ``\\?\`` prefix like the resolves those sets hold; *path* is what is read.

    The one reader behind :func:`_load_steering_resources` and the dashboard's
    per-chat steering list, so the two cannot disagree. *body* is ``None`` for an
    admitted document :func:`kiro_crew.folder_steering.every_session_body` withholds.

    *harness_reads_agents_md* says the harness reads ``<project>/AGENTS.md`` itself
    (:func:`harness_reads_agents_md`). The load then leaves that file out, whether the
    default or the spec's own entry names it, because the harness reads it
    whatever the spec lists, and a second copy only doubles its tokens.

    *claude_memory* adds the project's ``CLAUDE.md`` files
    (:data:`_CLAUDE_MEMORY_RESOURCES`), for a Claude session that does not load them
    itself, through the same admission gate. *claude_memory_only* loads those files
    alone, for a member or named-agent session whose own steering arrives elsewhere.
    *claude_local_memory* adds ``CLAUDE.local.md`` (:func:`crew_loads_claude_local_memory`).
    *harness_loaded* are resolved files the harness loads itself
    (:func:`claude_loaded_user_files`), left out as ``AGENTS.md`` is.

    Loads steering files from the agent config's resources array.

    kiro-cli injects these automatically for its sessions; the dashboard
    must do it explicitly so that dashboard chat sessions also benefit
    from project-specific steering conventions. Only loads ``file://``
    resources matching ``*.md``, each anchored by
    :func:`_steering_glob_anchor` against *project*, plus the defaults
    kiro-cli adds (``_GLOBAL_DEFAULT_RESOURCE``, and
    ``_PROJECT_DEFAULT_RESOURCES`` when *project* is set), and of those only
    the documents :func:`kiro_crew.folder_steering.every_session_body` keeps:
    one declaring ``inclusion`` ``manual``, ``auto`` or ``fileMatch`` is
    withheld, and the front matter is stripped from the rest. A document two
    entries match is read once. An entry that cannot be globbed or read skips
    only itself.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.platform_compat_links import strip_extended_length_prefix

    try:
        project_root = Path(project).expanduser() if project else None
        local_memory = (
            (_CLAUDE_LOCAL_MEMORY_RESOURCE,)
            if claude_local_memory and project_root is not None
            else ()
        )
        if claude_memory_only:
            # A member or named-agent session: its own steering arrives elsewhere,
            # and only the project's Claude memory files need this load.
            resources = [
                *(_CLAUDE_MEMORY_RESOURCES if claude_memory and project_root is not None else ()),
                *(_parent_claude_memory(project_root) if claude_memory else ()),
                *local_memory,
            ]
            return _admitted_documents(
                [*resources, *_claude_memory_imports(resources, project_root)],
                project_root,
                set(harness_loaded),
                linked_anywhere=frozenset(resources),
            )
        cfg_path = ctx.kiro_agents_dir() / "kirocrew.json"
        if not cfg_path.exists():
            return []
        # The agents dir is user-writable and shared with other tools, so the
        # spec goes through the hardened agent-spec reader. ``safe_read_file``
        # screens the resolved target but reads it with an unbounded
        # ``fh.read()`` -- the size cap guards ``safe_read_file_bytes``, the
        # other helper -- and emits no SEL event, so it would read an oversized
        # spec whole here and audit no refusal. Every outcome the blanket
        # ``except`` below would absorb (PermissionError on a sensitive target,
        # AttributeError on non-object JSON) arrives as ``None`` and returns
        # the same empty string, without the read.
        from kiro_crew.agent_discovery import _read_agent_spec

        cfg = _read_agent_spec(
            cfg_path,
            operation="steering_resources",
            source="unknown",
        )
        if cfg is None:
            return []
        declared = cfg.get("resources", [])
        memory = [
            *(_CLAUDE_MEMORY_RESOURCES if claude_memory and project_root is not None else ()),
            *(_parent_claude_memory(project_root) if claude_memory else ()),
            *local_memory,
        ]
        resources = [
            *(declared if isinstance(declared, list) else []),
            _GLOBAL_DEFAULT_RESOURCE,
            *(_PROJECT_DEFAULT_RESOURCES if project_root is not None else ()),
            *memory,
            *_claude_memory_imports(memory, project_root),
        ]
        # Matched by resolved path, as the de-duplication below is: an entry
        # that reaches the same file another way is the same file. Folded like
        # every identity compare here, so a resolve that kept the ``\\?\``
        # prefix cannot admit a second copy of a document.
        read_by_harness = set(harness_loaded)
        if harness_reads_agents_md and project_root is not None:
            read_by_harness.add(
                strip_extended_length_prefix((project_root / "AGENTS.md").resolve())
            )
    except Exception as exc:
        logger.debug("steering load failed: %s", type(exc).__name__)
        return []
    return _admitted_documents(
        resources, project_root, read_by_harness, linked_anywhere=frozenset(memory)
    )


def _admitted_documents(
    resources: list[Any],
    project_root: Path | None,
    seen: set[Path],
    *,
    linked_anywhere: frozenset[str] = frozenset(),
) -> list[tuple[Path, Path, str | None]]:
    """``(path, resolved, body)`` for each ``file://`` *resources* hit the gate admits.

    *seen* holds resolved paths already read (or read by the harness), skipped here.
    *linked_anywhere* are the Claude memory entries this load adds for a held session:
    Claude Code follows their links wherever they lead (a dotfiles ``CLAUDE.md``, a
    monorepo sibling's), so their target is checked for being a markdown file and not
    a sensitive path, never for staying under its glob anchor.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.file_uri import file_uri_path_text
    from kiro_crew.folder_steering import every_session_body
    from kiro_crew.platform_compat_links import strip_extended_length_prefix

    documents: list[tuple[Path, Path, str | None]] = []
    for res in resources:
        if not isinstance(res, str) or not res.startswith("file://"):
            continue
        try:
            anchor, pattern = _steering_glob_anchor(file_uri_path_text(res), project_root)
            hits = sorted(anchor.glob(pattern))
        except Exception as exc:
            # pathlib refuses some patterns outright; skip this entry only.
            logger.debug("steering resource skipped: %s", type(exc).__name__)
            continue
        for p in hits:
            if p.suffix != ".md":
                continue
            try:
                resolved = p.resolve()
                plain = strip_extended_length_prefix(resolved)
                if plain in seen:
                    continue
                base = Path(resolved.anchor) if res in linked_anywhere else anchor
                refusal = steering_target_refusal(resolved, base=base)
                if refusal is None and res in linked_anywhere and resolved.suffix != ".md":
                    # A memory link is followed wherever it leads, but only to a
                    # markdown file: never to /proc/self/environ or any other file.
                    refusal = "not_markdown"
                if refusal is not None:
                    logger.debug("steering document not admitted: reason=%s", refusal)
                    continue
                body = every_session_body(ctx.safe_read_file(str(p)))
            except Exception as exc:
                logger.debug("steering document skipped: %s", type(exc).__name__)
                continue
            seen.add(plain)
            documents.append((p, plain, body))
    return documents


def _read_include_crew_context(agent: str, pins: Mapping[str, str] | None = None) -> bool:
    """Read ``includeCrewContext`` from *agent*'s materialized JSON. True on any miss.

    Reuses ``_load_agent_prompt``'s sensitive-path-gated scan: skip ``._`` macOS
    sidecars, ``resolve(strict=True)``, refuse a sensitive resolved target, tolerate
    ``ValueError``/``OSError``, and match on the declared ``name`` (or the filename
    stem). Returns ``True`` unless the matched spec carries an explicit boolean
    ``false`` — an absent flag, a non-boolean value, a missing/unreadable spec, or a
    directory error all default to injecting, reproducing the pre-opt-out behavior.
    """
    from kiro_crew import agent_spec_pins
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    try:
        candidates = ctx.iter_agent_spec_files(ctx.kiro_agents_dir(), ordered=False)
    except OSError:
        return True

    def rows() -> Iterator[tuple[Any, Path]]:
        for f in candidates:
            if f.name.startswith("._"):
                continue
            try:
                resolved = f.resolve(strict=True)
            except OSError:
                continue
            if ctx.is_sensitive_path(str(resolved)):
                continue
            try:
                # Read through the guarded reader (not resolved.read_text): it
                # re-resolves, refuses a sensitive target, and opens O_NOFOLLOW —
                # closing the TOCTOU where the final path component is swapped to a
                # symlink into ~/.aws etc. AFTER the is_sensitive_path check above.
                yield ctx.parse_agent_spec_text(ctx.safe_read_file(str(f)), f), f
            except (OSError, ValueError):
                continue

    # The first spec declaring or named after *agent*, or the pinned claimant when
    # ``agent.spec_pins`` chooses among several (``pick_spec_row``).
    data = agent_spec_pins.pick_spec_row(rows(), agent, pins)
    if data is None:
        return True
    val = data.get("includeCrewContext", True)
    # Honor only an explicit boolean; anything else defaults to inject.
    return val if isinstance(val, bool) else True


def _read_include_cross_session_context(
    agent: str, project: str | None = None, *, spec_path: Path | None = None
) -> bool:
    """Whether the spec *agent*'s session runs keeps other sessions' memory and lessons.

    The spec is found the way :func:`_load_agent_prompt` finds it, so the flag and
    the prompt always come from one file: *spec_path* for a session pinned to a
    file, else *agent* resolved project-first, then in the global and crewmate
    agents directories with ``agent.spec_pins`` applied.

    ``True`` when no spec declares the agent, or its spec does not carry
    ``includeCrossSessionContext``: every agent written before the key existed. A
    spec that carries the key keeps the stored blocks only when the value is exactly
    ``true``. The key decides what a session may read, so every other outcome
    withholds: ``false``, a value that is not a boolean (``"true"``, ``1``,
    ``null``), a resolved or pinned file that cannot be read, and a lookup that is
    refused (a project spec of that name that cannot be read, an ambiguous name, a
    pin no claimant matches, an unsafe project).

    Read on every build and never kept: an author who adds the key must not wait
    for a restart for it to hold.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.member_essential_context import read_template_spec

    try:
        if spec_path is not None:
            data = _read_agent_spec(spec_path, operation="agent_context_scope", source="context")
        else:
            resolved = read_template_spec(
                agent, project, operation="agent_context_scope", source="context"
            )
            if resolved is None:
                return True
            data = resolved[1]
    except (OSError, ValueError, ctx.FileTooLargeError) as exc:
        logger.warning(
            "Agent %r: its spec could not be resolved (%s); stored memory and lessons "
            "are withheld from this build",
            agent,
            type(exc).__name__,
        )
        return False
    if data is None:
        logger.warning(
            "Agent %r: its spec could not be read; stored memory and lessons are "
            "withheld from this build",
            agent,
        )
        return False
    if "includeCrossSessionContext" not in data:
        return True
    return data["includeCrossSessionContext"] is True


def _read_prompt_file(pp: Path) -> str:
    """Read the resolved agent prompt; a bad user override degrades to the shipped one.

    ``_prompt_path`` returns the user's ``~/.kiro/crew/prompt.md`` ahead of the
    shipped prompt whenever it exists, and that file is hand-authored: Windows
    PowerShell 5.1 redirection writes it as UTF-16 with a BOM, so a strict UTF-8
    read raises ``UnicodeDecodeError`` -- a ``ValueError``, not an ``OSError``.
    Both provider branches of ``_resolve_agent_prompt`` read through here, and
    so does ``_load_agent_prompt`` for a spec carrying the managed contract (the
    same file), so one guard covers both failure families (``OSError``:
    missing/unreadable; ``UnicodeDecodeError``: misencoded) and both degrade the
    same way: one WARNING naming the file and the cause, then the shipped prompt,
    so the turn still answers. When the file that failed IS the shipped prompt
    there is nothing left to fall to, and "" is the "no contract" answer. A
    custom agent's OWN ``file://`` prompt keeps that loader's bounded reader.

    The read goes through ``safe_read_file``: the override lives at a path an
    in-sandbox agent may write, so a symlink planted there pointing at a
    credential file is refused (``PermissionError``, an ``OSError``) and degrades
    like any other unreadable override instead of entering the model context.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    try:
        return ctx.safe_read_file(str(pp))
    except (OSError, UnicodeDecodeError) as exc:
        fallback = ctx._shipped_prompt()
        if fallback == pp:
            logger.warning("Shipped prompt %s could not be read (%s); no agent prompt", pp, exc)
            return ""
        logger.warning(
            "Ignoring prompt override %s (%s); using the shipped prompt %s", pp, exc, fallback
        )
        try:
            return ctx.safe_read_file(str(fallback))
        except (OSError, UnicodeDecodeError) as exc2:
            logger.warning(
                "Shipped prompt %s could not be read (%s); no agent prompt", fallback, exc2
            )
            return ""


def _substitute_bot_name(self, prompt: str) -> str:
    """Replace {bot_name} placeholder in prompt text.

    The name is read from the config watcher's snapshot at every
    substitution -- a plain attribute read, safe on the worker threads
    ``build_message`` runs on -- so an ``agent.bot_name`` write from any
    writer names the bot on the next turn. The loader has already
    sanitized the snapshot's value. The constructor's name is the fallback:
    it is the operator's boot-time value or the provider default, and is
    what an embedder with no watcher (the CLI, tests) gets.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    snap = ctx.live.snapshot()
    live_name = getattr(getattr(snap, "agent", None), "bot_name", "") if snap is not None else ""
    return prompt.replace("{bot_name}", live_name or self._bot_name)


def _live_cap_figure() -> str:
    """The concurrent sub-agent cap in force, as a prompt spells it.

    ``agent.max_subagents`` (or ``agent.subagent_auto_max`` when it is 0) is
    a ceiling the adaptive controller may have cut after admitted work kept
    failing, so the figure is the cap IN FORCE -- a registry read
    (``resource_status.adaptive_exec_cap``) this gateway-process path can
    afford. When no controller runs here (the CLI, tests) the configured
    ceiling is used and labelled as one. ``resolve_max_subagents`` never
    answers 0, so a figure is always defined; "several" is left only for a
    config that cannot be read. The live reading moves with the
    controller, which is why a session holds one: see
    :meth:`_session_cap_figure`.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    cap = ctx.resource_status.adaptive_exec_cap()
    if cap > 0:
        return str(cap)
    # Lazy import: kiro_crew.subagent imports this module, so a
    # top-level import would cycle.
    try:
        from kiro_crew.config import load_memo
        from kiro_crew.subagent import (  # circular import: subagent -> context
            resolve_max_subagents,
        )

        ceiling = resolve_max_subagents(
            load_memo.memoized("context.config", ctx.KiroCrewConfig.load, lambda c: c)
        )
    except Exception:
        ceiling = 0
    return f"{ceiling} (configured ceiling)" if ceiling > 0 else "several"


def _cap_memo_key(session_key: str) -> str:
    """The memo's key for a session: a fixed-size digest of its key.

    ``_CAP_FIGURE_SESSIONS`` caps how MANY readings are held, and a count
    caps memory only when each thing held is itself bounded. A session key
    reaches ``build_message`` from the caller at whatever length it likes, and
    an entry leaves the memo only by eviction, never when its session closes,
    so an oversized key would stay retained. Digesting it makes every
    retained key the same size and the cap govern bytes as well as entries.

    ``surrogatepass`` on the encode so a key carrying a surrogate — a skill
    directory name the filesystem layer round-tripped through ``os.fsdecode``
    because its bytes were not valid UTF-8 — hashes to a stable digest
    instead of raising ``UnicodeEncodeError`` and aborting the turn. The
    digest only has to be stable per input, not reversible, so passing the
    surrogate bytes straight through is correct.
    """
    return hashlib.sha256(session_key.encode("utf-8", "surrogatepass")).hexdigest()


def _session_cap_figure(self, session_key: str, *, refresh: bool) -> str:
    """One session's reading of the delegation cap, taken once.

    The contract block is rendered twice for a session -- at session start,
    and again when compaction restores it -- while the reading underneath
    the figure moves with host load. Reading it per assembly therefore hands
    a compacted session a contract that differs from the one it was given,
    in a number it never chose. A session start takes the reading and every
    later rendering for that session reuses it, so the figure still tracks
    the host from session to session while one session's contract holds
    still. A session whose start this process did not serve has no reading
    and takes a live one.

    The memo holds ``_CAP_FIGURE_SESSIONS`` readings, so on a gateway that
    starts more sessions than that the reuse is not unconditional: an evicted
    session's restoring render finds no reading and takes a live one, which
    is the drift this method otherwise removes. Eviction therefore takes the
    least recently USED entry rather than the oldest one -- a hit moves its
    key to the end, so a session that keeps rendering its contract stops
    being the next one dropped. That orders the victims sensibly; it does not
    make the reuse a guarantee, and nothing distinguishes an evicted session
    from one this process never started.

    One builder serves every session in the gateway and is reached from a
    thread executor, so a sibling thread can evict this key between a
    lookup and a second read of it -- eviction takes the oldest entry, and
    the restoring render of the oldest session is exactly the caller that
    would read it back. The figure is therefore returned as a local, and the
    lookup, eviction and insertion are held under one lock.
    """
    return self._session_reading(
        self._cap_figures,
        self._cap_figures_lock,
        session_key,
        self._live_cap_figure,
        refresh=refresh,
    )


def _session_reading(
    self,
    memo: dict[str, _ReadingT],
    lock: threading.Lock,
    session_key: str,
    live: Callable[[], _ReadingT],
    *,
    refresh: bool,
) -> _ReadingT:
    """One session's reading of a host-derived prompt token, from *memo*.

    The transaction :meth:`_session_cap_figure` describes, for any token whose
    value a session must hold still: a session start (``refresh``) takes a
    *live* reading, every later render reuses it, and the lookup, eviction and
    insertion run under *lock* with the reading handed back as a local.
    """
    key = self._cap_memo_key(session_key)
    with lock:
        if not refresh:
            cached = memo.get(key)
            if cached is not None:
                memo[key] = memo.pop(key)
                return cached
        reading = live()
        # A session start on a held key is the newest use: dropping the old entry
        # first puts the replacement at the end, where eviction reaches it last.
        memo.pop(key, None)
        if len(memo) >= self._CAP_FIGURE_SESSIONS:
            memo.pop(next(iter(memo)), None)
        memo[key] = reading
        return reading


def _live_computer_use_gate() -> bool:
    """Whether the agent spec mounts ``kirocrew-computer`` on this host now.

    The spec gate itself (``agent._computer_use_spec_gate``), not a second
    reading of the keystone, so the section a prompt carries and the server the
    spec emits answer from one predicate. It fails closed, and so does this: a
    failure to reach it yields the short pointer, never a section describing
    tools the session may not have.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    try:
        # Through the module object, so a substituted gate is the one called.
        return bool(ctx._agent_module._computer_use_spec_gate())
    except Exception:
        logger.debug("computer-use spec gate unreadable; prompt gets the pointer", exc_info=True)
        return False


def _session_computer_use_gate(self, session_key: str, *, refresh: bool) -> bool:
    """One session's reading of the Computer Use spec gate, per backend.

    The block has to match the tools the session's CURRENT backend mounted,
    and a backend loads its MCP servers from the spec when it spawns. So the
    reading is taken when one spawns -- at session start, and again when a
    resume (``session/load``) starts a new backend for the same session -- and
    a compaction's re-render reuses it. Between those points the keystone can
    still move: the dashboard's switch rebuilds the spec and resets every
    session, which ends in a resume, while any other writer leaves the running
    backend as it was. A live reading at compaction would follow the second
    kind of move to tools the session does not have.
    """
    return self._session_reading(
        self._computer_use_gates,
        self._computer_use_gates_lock,
        session_key,
        self._live_computer_use_gate,
        refresh=refresh,
    )


def _live_browser_gate() -> bool:
    """Whether browsing is set up on this host now, or will be once the first op repairs it.

    ``browser_harness.ops.browsing_available`` is the predicate the gateway's op
    route answers ``not_installed`` by: while it is False the tool refuses every
    op. Unlike that check this fails OPEN. An unreadable state keeps the whole
    section, because a section kept by mistake costs tokens while one dropped by
    mistake leaves a working browser without its loopback and takeover rules.
    An install an update broke keeps it too: the first op reinstalls it
    (``repair_browser_harness``), and a session told that the tool refuses every
    op would never make that op.

    shortcut: a repair that failed and left the marker still reads as repairable
    here, because the job's outcome lives only in the gateway's memory; that op
    then answers ``not_installed``. A session started while the repair rebuilds the
    venv (marker removed) reads not installed and gets the pointer. Read the job
    here once its outcome is on disk.
    """
    try:
        # Function-local: an owner takes no Kiro Crew import at module scope, so
        # loading the context does not load the browser plane.
        from kiro_crew.browser_harness import install as harness_install
        from kiro_crew.browser_harness import ops as browser_ops
        from kiro_crew.config.paths import config_dir

        home = config_dir()
        if browser_ops.browsing_available(home):
            return True
        return harness_install.broke_after_install(home)
    except Exception:
        logger.debug("browse gate unreadable; prompt keeps the Browser section", exc_info=True)
        return True


#: The packaged skills whose procedure is to start agents or sessions and manage them.
_AGENT_STARTING_SKILLS = (
    "best-of-n",
    "goal-conductor",
    "llm-council",
    "pipeline-conductor",
    "security-conductor",
    "team-lead",
)


def contract_unlisted(contract: str, *, spawns_forbidden: bool = False) -> tuple[str, ...]:
    """The skill keys that the index of *contract*'s session leaves out.

    A contract carries the Computer Use or the Browser off-block only while the
    session has no such tools, and each block names the skill to read should they
    arrive mid-session, so for that session the block is the line that reaches the
    skill and an index row would only repeat it. ``browser-auth`` is reached from
    ``web-browse``, the skill the Browser block names. Read from the rendered text,
    so a contract without the block -- a custom agent's own prompt -- keeps every
    row. *spawns_forbidden*: the contract carries no sub-agent span because the
    session was told not to create agents, so it cannot carry out a skill whose
    procedure starts them (:data:`_AGENT_STARTING_SKILLS`).
    """
    named = (
        (_sections._COMPUTER_USE_UNAVAILABLE, (_turn_skills._COMPUTER_USE_SKILL,)),
        (_sections._BROWSER_UNAVAILABLE, ("web-browse", "browser-auth")),
    )
    keys = tuple(key for block, keys in named if block in contract for key in keys)
    return keys + _AGENT_STARTING_SKILLS if spawns_forbidden else keys


def _session_unlisted_skills(self, session_key: str, agent: str | None) -> tuple[str, ...]:
    """The skill keys *session_key*'s contract keeps out of its skill index.

    Read from the record :func:`_resolve_agent_prompt` leaves at each render of the
    session's contract, and only for the agent that render was for. No record, or
    one for another agent, keeps every row: a row listed by mistake costs its
    characters, while one dropped by mistake is a skill no line in the session's
    context names.
    """
    with self._contract_unlisted_lock:
        held = self._contract_unlisted.get(self._cap_memo_key(session_key))
    if held is None or held[0] != _named_agent(agent):
        return ()
    return held[1]


def _named_agent(agent: str | None) -> str:
    """*agent* by name: no agent named is the default one."""
    from kiro_crew.agent_sdk.kas_engine_subagents import DEFAULT_AGENT

    return agent or DEFAULT_AGENT


def _resolve_prompt_templates(
    prompt: str,
    session_key: str,
    cap_figure: str = "",
    *,
    computer_use: bool | None = None,
    browser: bool | None = None,
) -> str:
    """Resolve conditional template blocks in prompt text.

    Dashboard sessions get a short widget pointer; Slack/CLI get it stripped.
    The ``{{MAX_SUBAGENTS}}`` token is replaced with the delegation capacity
    the model can actually fan out to: ``cap_figure`` when the caller holds
    that session's reading, otherwise a live one. Resolved for every
    transport (not just dashboard), before the widget-block branch.
    ``{{COMPUTER_USE_BLOCK}}`` is empty when the agent spec mounts
    ``kirocrew-computer`` (``computer_use`` when the caller holds that session's
    reading, otherwise a live one), because the server's MCP ``instructions``
    carry its usage text, and a short pointer to the setting when it does not. The section marked by ``{{BROWSER_BEGIN}}``
    and ``{{BROWSER_END}}`` stays while browsing is set up on this host
    (``browser``, or a live reading), and becomes a short pointer while it is not.
    The ``{{SLACK_BEGIN}}`` span and each ``{{PERSON_CHAT_BEGIN}}`` span go for a
    session no person reads (``sections.no_person_reads``: a sub-agent's or a workflow
    run's own *session_key* that no dashboard tab shows), and the
    ``{{AGENT_READER_BEGIN}}`` span stays only there.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    if ctx.ContextBuilder._MAX_SUBAGENTS_TOKEN in prompt:
        prompt = prompt.replace(
            ctx.ContextBuilder._MAX_SUBAGENTS_TOKEN,
            cap_figure or ctx.ContextBuilder._live_cap_figure(),
        )

    if ctx.ContextBuilder._COMPUTER_USE_TOKEN in prompt:
        mounted = (
            ctx.ContextBuilder._live_computer_use_gate() if computer_use is None else computer_use
        )
        prompt = prompt.replace(
            ctx.ContextBuilder._COMPUTER_USE_TOKEN, _sections.computer_use_block(mounted)
        )

    if _sections.BROWSER_BEGIN in prompt or _sections.BROWSER_END in prompt:
        available = _live_browser_gate() if browser is None else browser
        prompt = _sections.browser_section(prompt, available)

    # The Slack span reads the key alone, which never changes within a session.
    # The person-chat spans read it too, and for a ``subagent:`` key also whether a
    # dashboard tab shows it (a workflow's result tab), the reading the widget
    # block below takes.
    if _sections.SLACK_BEGIN in prompt or _sections.SLACK_END in prompt:
        prompt = _sections.slack_section(prompt, session_key)
    if any(marker in prompt for marker in _sections.READER_MARKERS):
        prompt = _sections.person_chat_section(prompt, session_key)

    if _sections.PINNED_MEMORY_TOKEN in prompt:
        from kiro_crew import pinned_memory, pinned_memory_upkeep

        # Read live, not snapshotted per session like the host-derived tokens: it is
        # what carries the line to a running chat after the switch flips. A prompt
        # the harness holds then differs from it, so a compaction re-sends it whole.
        # A chat unreadable now is asked again by the next turn's intro.
        told = pinned_memory.is_told(session_key)
        prompt = _sections.resolve_pinned_memory(prompt, told)
        if told:
            pinned_memory_upkeep.told(session_key)

    # The per-agent choice is made in ``_resolve_agent_prompt``, which knows the
    # agent. A caller that reaches here without it keeps the section.
    if _sections.SUBAGENTS_BEGIN in prompt or _sections.SUBAGENTS_END in prompt:
        prompt = _sections.subagent_section(prompt, conductor=False)

    from kiro_crew.config import load_memo

    cfg = load_memo.memoized("context.config", ctx.KiroCrewConfig.load, lambda c: c)

    # A copied agent spec may still carry the retired
    # ``{{VERBOSITY_BLOCK}}`` token (it lived in every shipped prompt until
    # the block moved into session context). Strip it so the literal
    # never reaches the model; the preferences themselves arrive through
    # ``_build_response_preferences_section``.
    prompt = prompt.replace("{{VERBOSITY_BLOCK}}", "")

    # Widgets and artifacts need a chat window to render in, which is a
    # property of where the session is DISPLAYED, not where it started: a
    # Slack-born conversation with its dashboard tab open can render both.
    if not ctx.has_dashboard_surface(session_key or ""):
        return prompt.replace("{{WIDGET_BLOCK}}", "")

    density = getattr(cfg.dashboard, "widget_density", "more")
    return prompt.replace("{{WIDGET_BLOCK}}", _sections.widget_block(density))


def _load_agent_prompt(
    agent: str,
    project: str | None = None,
    *,
    owner_template: str = "",
    spec_path: Path | None = None,
    unread_out: list[Path] | None = None,
    managed_out: list[bool] | None = None,
) -> str:
    """Read the resolved execution prompt, excluding an owner source in essentials.

    *spec_path* is the file a pinned session runs from (``skill_scope_pin``), read
    by its path instead of resolving *agent* by name project-first. A ``file://``
    prompt it cannot use is appended to *unread_out*. ``True`` is appended to
    *managed_out* when the spec carries the managed contract, so the text returned
    is Kiro Crew's own contract file.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.agent_sdk.agent_specs import spec_prompt
    from kiro_crew.file_uri import file_uri_path_text
    from kiro_crew.member_essential_context import read_template_spec

    try:
        if spec_path is not None:
            resolved: tuple[Path, dict | None] | None = (
                spec_path,
                _read_agent_spec(spec_path, operation="agent_prompt", source="context"),
            )
        else:
            resolved = read_template_spec(
                agent, project, operation="agent_prompt", source="context"
            )
        if resolved is None:
            return ""
        path, data = resolved
        if data is None:
            return ""
        prompt = spec_prompt(data) or ""
        if not isinstance(prompt, str):
            return ""
        # The managed contract resolves to the contract file for EVERY spec
        # carrying it, owner template or not: a fork or template copy
        # inherits _NATIVE_PROMPT_STUB verbatim, and returned literally the
        # stub text would be that agent's whole persona. An owner template's
        # own prompt is delivered via essentials, so it is omitted here.
        # The contract file is the same one the default branch reads, so it
        # takes the same reader: a bad user override degrades to the shipped
        # prompt with a WARNING instead of silently erasing the contract.
        if ctx.is_managed_prompt(prompt):
            if managed_out is not None:
                managed_out.append(True)
            return _read_prompt_file(ctx._prompt_path())
        if agent == owner_template:
            return ""
        if prompt.startswith("file://"):
            return _read_agent_prompt_file(
                agent, file_uri_path_text(prompt), path, project, unread_out=unread_out
            )
        return prompt
    except (OSError, ValueError, ctx.FileTooLargeError):
        return ""


def _is_checkout_spec(spec_path: Path, project: str | None) -> bool:
    """Whether *spec_path* is a project checkout's spec (``<project>/.kiro/agents``).

    The same test ``resolve_relative_prompt_path`` uses to pick the project root
    as the containment root. A path that cannot be resolved counts as a checkout,
    so the stricter rule applies.
    """
    if not project:
        return False
    from kiro_crew.config.paths import project_agents_dir

    try:
        return spec_path.parent.resolve() == project_agents_dir(Path(project).resolve()).resolve()
    except (OSError, RuntimeError, ValueError):
        return True


def _read_agent_prompt_file(
    agent: str,
    ref: str,
    spec_path: Path,
    project: str | None,
    *,
    unread_out: list[Path] | None = None,
) -> str:
    """The text of a custom agent's ``file://`` prompt *ref*, or "" with a WARNING naming it.

    *ref* is expanded as KAS expands it (``$VAR``, ``~``:
    :func:`kiro_crew.agent_sdk.agent_specs.expand_prompt_ref`). A relative path stays
    inside its template root (``resolve_relative_prompt_path``). Relative or
    absolute, the resolved path must pass KAS's prompt-path check
    (:func:`kiro_crew.agent_sdk.agent_specs.is_unsafe_prompt_path`), since the
    text is sent to the model. A project checkout's spec is held to its project
    root for an expanded or absolute path too: the path is resolved (symlinks
    followed) and read only when it stays inside that root
    (:func:`_is_checkout_spec`). A file that is missing, refused, unreadable or
    empty degrades to "" (the session runs without the persona) and is named in
    one WARNING, so the operator can see why; a caller that passes *unread_out*
    gets it appended there instead and names it itself.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.agent_sdk.agent_specs import expand_prompt_ref, is_unsafe_prompt_path
    from kiro_crew.member_essential_context import _share_as_drive, resolve_relative_prompt_path

    def _unread(name: object, why: str) -> str:
        if unread_out is not None:
            unread_out.append(Path(str(name)))
            return ""
        logger.warning(
            "Agent %s's prompt file %r is %s, so this session runs without that prompt",
            agent,
            str(name),
            why,
        )
        return ""

    try:
        source = expand_prompt_ref(ref)
        if source.is_absolute() and not _is_checkout_spec(spec_path, project):
            handed, source = source, source.resolve()
            if is_unsafe_prompt_path(source, handed):
                return _unread(source, "not an allowed location")
            text = ctx.safe_read_file(str(source))
        else:
            # An absolute *source* replaces the anchor in this join, so the same
            # resolve-then-contain check holds a checkout's expanded path to its root.
            resolved_source = resolve_relative_prompt_path(source, spec_path, project)
            if resolved_source is None:
                return _unread(ref, "outside the agent's folder")
            source, root = resolved_source
            if is_unsafe_prompt_path(source.resolve(), source):
                return _unread(source, "not an allowed location")
            prompt_bytes = ctx.safe_read_file_bytes_nolink(
                _share_as_drive(str(source)), within_root=str(root)
            )
            if prompt_bytes is None:
                return _unread(source, "refused at read time")
            text = prompt_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except (OSError, RuntimeError, ValueError, ctx.FileTooLargeError) as exc:
        return _unread(ref, f"unreadable ({type(exc).__name__})")
    if not text.strip():
        return _unread(source, "empty")
    return text


def _crewmate_worker_prompt(
    agent: str, base_prompt: str, session_key: str, mounted: bool | None = None
) -> str:
    """*base_prompt*, or for a crewmate's worker session the prompt its worker runs.

    *base_prompt* is the contract this block selected (the worker is a default-named
    agent, so the default one). A worker session gets the worker's own principles
    after it, in the shape ``service_agents._install_mate_worker_agent`` writes the
    on-disk base, then its crewmate's addition, read through the one seam
    (``mate_worker.worker_session_spec``, the session's execution record) that KAS's
    wire spec and the mirrored hosts' MCP array read too. The addition is worked
    out against the on-disk worker base, the literal base KAS hands the seam, so a
    crewmate file whose prompt repeats that base adds nothing here either. Only a worker whose
    backend gets its prompt from this block alone
    (``ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT``: claude, codex, pi)
    carries both here; KAS's wire spec already does, so its block keeps the base.
    Any other agent, or no session, keeps the base too. *mounted* is whether the live
    session's start mounted session control (its ``member_dispatch_mounted``), so the
    conducting rules ride this block only for a worker that holds the tools they name;
    ``None`` (no session evidence) reads the switch.
    """
    from kiro_crew.mate_worker import (
        MATE_WORKER_AGENT,
        WorkerKitUnreadable,
        mate_worker_prompt,
        worker_prompt_in_context_block,
        worker_session_spec,
    )

    if agent != MATE_WORKER_AGENT or not session_key or not base_prompt:
        return base_prompt
    if not worker_prompt_in_context_block(session_key):
        return base_prompt
    worker_base = f"{base_prompt.rstrip()}\n\n{mate_worker_prompt()}"
    from kiro_crew.agent_sdk.agent_specs import AgentSpecUnreadable
    from kiro_crew.mate_config_migration import _worker_base

    try:
        disk = _worker_base().get("prompt")
        disk_prompt = disk if isinstance(disk, str) else ""
        # Without the channel rewrite, so the Bot's additions come off the disk prompt
        # intact; a channel session's rewrite is applied to the whole block below.
        merged = worker_session_spec(
            {"prompt": disk_prompt}, session_key, mounted=mounted, channel=False
        ).get("prompt")
    except (WorkerKitUnreadable, AgentSpecUnreadable):
        # The session itself is refused where its spec is projected; the
        # contract keeps the worker's base rather than failing the turn's assembly.
        logger.warning("worker session %s: Bot prompt unreadable", session_key)
        return worker_base
    merged = merged if isinstance(merged, str) else ""
    addition = merged[len(disk_prompt) :].strip() if merged.startswith(disk_prompt) else ""
    block = f"{worker_base}\n\n{addition}" if addition else worker_base
    from kiro_crew.channel_host.bot_messaging_session import channel_session_spec

    rewritten = channel_session_spec({"prompt": block}, session_key).get("prompt")
    return rewritten if isinstance(rewritten, str) else block


def _resolve_agent_prompt(
    self,
    agent: str | None,
    *,
    project: str | None,
    mode: str,
    session_key: str | None,
    private_owner: bool,
    session_start: bool,
    provider_type: str | None = None,
    member_dispatch_mounted: bool | None = None,
    spawns_forbidden: bool = False,
    managed_out: list[bool] | None = None,
) -> str:
    """Return the agent contract for the ``[AGENT SYSTEM PROMPT]`` block, or "".

    Session start and post-compaction reinjection both call this, so the
    contract a compacted session gets back is the one it started with. Only
    a session start takes a fresh reading of the delegation cap; the call
    that restores the block reuses the session's own. *member_dispatch_mounted*
    is the live session's own answer for its session-control mount, which a
    crewmate worker's conducting rules follow (:func:`_crewmate_worker_prompt`).
    *spawns_forbidden*: the session's spawn told it not to create agents (a
    sub-agent run that names no agent), so Kiro Crew's own contract carries no
    sub-agent span (:func:`sections.subagent_section`), and the skill index no row
    for a skill that starts agents (:func:`contract_unlisted`). That holds for a custom
    agent whose spec carries the managed contract (a fork) too: KAS sends it the
    stub and renders nothing live. A custom agent's own prompt keeps what its
    author wrote: KAS renders that prompt into its wire definition live, without
    this reading (``kas_prompt.with_rendered_prompt``), so a block without the span
    would not match the held text and would be sent as well.
    *managed_out* gets True for such a fork.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.agent_files import is_kirocrew_default_agent
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.kas_tool_names import backend_of_provider_label
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT

    is_custom = bool(agent) and not is_kirocrew_default_agent(agent)
    # Asked of the backend behind the provider label
    # (``SessionCapabilities.crew_sends_persona_prompt``); a label no known backend
    # carries, ``None`` and ``""`` answer False.
    backend = backend_of_provider_label(provider_type)
    sends_persona = backend is not None and capabilities_for(backend).crew_sends_persona_prompt
    # Set when a custom agent's spec carries the managed contract, so its text is
    # Kiro Crew's own contract, as the default agent's is.
    managed: list[bool] = [] if managed_out is None else managed_out
    agent_prompt: str
    if sends_persona and not is_custom:
        # CC gets the same Kiro Crew persona prompt as kiro — including
        # the Output Format rules (diff blocks, image embeds, OPTIONS)
        # which are dashboard UI contracts, not kiro-specific. Only the
        # ``kiro-cli`` transport name is respelled ``claude code``; the
        # product name and the ``~/.kiro/...`` data-home paths stay, because
        # they are the same on every backend.
        # A custom agent keeps its own prompt on every provider.
        try:
            pp = ctx._prompt_path()
            agent_prompt = _read_prompt_file(pp)
            agent_prompt = agent_prompt.replace("kiro-cli", "claude code")
            agent_prompt = agent_prompt.strip()
        except Exception:
            agent_prompt = ""
    elif is_custom:
        from kiro_crew.member_essential_context import _readable_project  # as the essentials do

        agent_prompt = self._load_agent_prompt(
            agent or "",
            _readable_project(project) if private_owner else project,
            owner_template=(agent or "") if private_owner else "",
            spec_path=ctx.pinned_session_skill_spec(session_key),
            managed_out=managed,
        )
    else:
        pp = ctx._prompt_path()
        logger.debug("Prompt selection: mode=%r → %s", mode, pp)
        agent_prompt = _read_prompt_file(pp)
    key = session_key or ""
    # One reading for the contract's sub-agent span and the index rows that go with
    # it. A crewmate's conductor keeps its own delegation rule, which says the same.
    spawns_forbidden = (
        spawns_forbidden and (not is_custom or bool(managed)) and agent != MATE_CONDUCTOR_AGENT
    )
    # Any host-derived token in this prompt must be snapshotted per session:
    # the contract block is asserted byte-identical across a session's
    # renders, so a token resolved live on each render cannot hold it. The
    # ``browser`` tool is mounted whatever this reads and re-checks at each
    # call, so a session start is the only reading the section needs.
    rendered = _render_contract(
        agent,
        agent_prompt,
        session_key,
        cap_figure=lambda: self._session_cap_figure(key, refresh=session_start),
        computer_use=lambda: self._session_computer_use_gate(key, refresh=session_start),
        browser=lambda: self._session_reading(
            self._browser_gates,
            self._browser_gates_lock,
            key,
            _live_browser_gate,
            refresh=session_start,
        ),
        substitute_bot_name=self._substitute_bot_name,
        engine_subagents=lambda: self._session_reading(
            self._engine_subagent_gates,
            self._engine_subagent_gates_lock,
            key,
            lambda: _live_engine_subagents(provider_type, agent, key),
            refresh=session_start,
        ),
        # Not snapshotted here: the record already holds still between a session's
        # starts and loads, and a load must change it (``contract_jobs_mode``).
        background_jobs=lambda: _live_background_jobs(provider_type, key),
        spawn_instead=lambda: _live_spawn_instead(provider_type, agent, key),
        member_dispatch_mounted=member_dispatch_mounted,
        spawns_forbidden=spawns_forbidden,
    )
    # A repo's or the owner's conductor.md (``kiro_crew.worker_guidance``), after a
    # shipped conductor's whole contract. "" in the LTS edition.
    from kiro_crew import worker_guidance as _guidance

    # Taken at every render, so the skill index assembled after it follows the
    # contract this render produced (``_session_unlisted_skills``).
    if session_key:
        self._session_reading(
            self._contract_unlisted,
            self._contract_unlisted_lock,
            session_key,
            lambda: (
                _named_agent(agent),
                contract_unlisted(rendered, spawns_forbidden=spawns_forbidden),
            ),
            refresh=True,
        )
    if not rendered:
        return rendered
    return rendered + _guidance.conductor_rules_section(agent, project)


def _live_engine_subagents(provider_type: str | None, agent: str | None, key: str) -> str:
    """A live reading of how *key*'s contract names the engine's sub-agent tool."""
    from kiro_crew.agent_sdk.kas_engine_subagents import contract_engine_subagent_mode

    # No agent named is the default agent, as ``_resolve_agent_prompt`` reads it, so
    # this reading agrees with the session head's, which names it.
    return contract_engine_subagent_mode(provider_type, _named_agent(agent), key)


def _live_background_jobs(provider_type: str | None, key: str) -> str:
    """A live reading of how *key*'s contract tells of background jobs
    (``background_job_contract.contract_jobs_mode``): ``""`` where it does not."""
    from kiro_crew.agent_sdk.background_job_contract import contract_jobs_mode

    return contract_jobs_mode(provider_type, key)


def _live_spawn_instead(provider_type: str | None, agent: str | None, key: str) -> str:
    """The ``spawn_sub_agents`` line a KAS start noted for *key*, on KAS only: a chat
    that moved to another backend keeps its key but not KAS's denies."""
    from kiro_crew.agent_sdk.kas_engine_subagents import spawn_instead_line
    from kiro_crew.agent_sdk.kas_tool_names import is_kas_provider_label

    if not is_kas_provider_label(provider_type):
        return ""
    return spawn_instead_line(key, _named_agent(agent))


def _fill_live_bot_name(prompt: str) -> str:
    """``{bot_name}`` filled outside the builder: the live name, else the configured
    one (a CLI chat starts no config watcher), else KAS's default."""
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    snap = ctx.live.snapshot()
    name = getattr(getattr(snap, "agent", None), "bot_name", "") if snap is not None else ""
    name = name or ctx.KiroCrewConfig.load().agent.bot_name
    return prompt.replace("{bot_name}", name or "Kiro")  # brand-ok


def render_live_contract(
    agent: str, agent_prompt: str, session_key: str, provider_label: str
) -> str:
    """:func:`_render_contract` on live readings: the session head's render
    (:mod:`kiro_crew.session_head`) and the KAS wire prompt's (:mod:`kiro_crew.acp.kas_prompt`)."""
    return _render_contract(
        agent,
        agent_prompt,
        session_key,
        cap_figure=_live_cap_figure,
        computer_use=_live_computer_use_gate,
        browser=_live_browser_gate,
        substitute_bot_name=_fill_live_bot_name,
        engine_subagents=lambda: _live_engine_subagents(provider_label, agent, session_key),
        background_jobs=lambda: _live_background_jobs(provider_label, session_key),
        spawn_instead=lambda: _live_spawn_instead(provider_label, agent, session_key),
    )


def _render_contract(
    agent: str | None,
    agent_prompt: str,
    session_key: str | None,
    *,
    cap_figure: Callable[[], str],
    computer_use: Callable[[], bool],
    browser: Callable[[], bool],
    substitute_bot_name: Callable[[str], str],
    engine_subagents: Callable[[], str] = lambda: "",
    background_jobs: Callable[[], str] = lambda: "",
    spawn_instead: Callable[[], str] = lambda: "",
    member_dispatch_mounted: bool | None = None,
    spawns_forbidden: bool = False,
) -> str:
    """The ``[AGENT SYSTEM PROMPT]`` text for *agent_prompt*, the agent's raw contract.

    The one renderer of the block: the builder passes its per-session readings of
    the host-derived tokens, and :func:`render_live_contract` passes live ones for
    the session head and the KAS wire prompt, so the renders
    agree byte for byte whenever the readings do. Each reading is taken only when
    its token is in the prompt. *spawns_forbidden* drops the sub-agent span
    (:func:`_resolve_agent_prompt`). The live render leaves it off: no sub-agent
    gets a session head, and the other text it renders, a custom agent's own prompt
    on KAS's wire and in Claude's envelope, keeps its span.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.crew_mode import CONDUCTOR_TEMPLATES
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT
    from kiro_crew.members import is_member_session_key

    # After every branch: the worker is a default-named agent, so it takes the
    # default contract above, and its crewmate's prompt follows that base.
    agent_prompt = _crewmate_worker_prompt(
        agent or "", agent_prompt, session_key or "", member_dispatch_mounted
    )
    # That worker reports to its crewmate's conductor, not to a person, so it
    # drops the widget pointer the default contract carries.
    if agent == MATE_WORKER_AGENT:
        agent_prompt = agent_prompt.replace(_WIDGET_TOKEN, "")
    # A crewmate's conductor dispatches to worker sessions and mounts no spawn
    # tools, so it gets its own delegation rule where the sub-agent span was.
    # Resolved before the capacity token below, which sits inside that span.
    # A session without a member key never gets the session tools, so outside its
    # own thread it is told to do the work itself. The key never changes within
    # a session, so every render of the block agrees. A sub-agent told not to
    # create agents gets no span.
    if _sections.SUBAGENTS_BEGIN in agent_prompt or _sections.SUBAGENTS_END in agent_prompt:
        agent_prompt = _sections.subagent_section(
            agent_prompt,
            conductor=agent == MATE_CONDUCTOR_AGENT,
            own_thread=is_member_session_key(session_key),
            forbidden=spawns_forbidden,
        )
    # A KAS chat whose agent mounts the engine's own sub-agent tool: the one
    # ``spawn_sub_agents`` sentence names that tool instead (the kas_subagents preview).
    from kiro_crew.agent_sdk import kas_engine_subagents as _engine

    if _engine.sub_agents_sentence(agent_prompt):
        if engine_subagents():
            agent_prompt = _engine.with_engine_sentence(agent_prompt)
    # A KAS session whose start stated background jobs on, whatever its agent: it is
    # told how to start a job and how one ends, worded for a run that waits for its own
    # jobs or for a chat. Then a worker or conductor: how its jobs meet its reports, and
    # with jobs off how it stops a process, which ``config/prompt.md`` tells the others.
    from kiro_crew.agent_sdk.background_job_contract import CONTRACT_JOBS_RUN
    from kiro_crew.agent_sdk.background_tasks import CHAT_CONDUCTOR, chat_kind, is_bot_thread

    jobs = background_jobs()
    kind = chat_kind(session_key or "", agent or "")
    if jobs:
        agent_prompt = _sections.background_jobs_section(
            agent_prompt, run=jobs == CONTRACT_JOBS_RUN, conductor=kind == CHAT_CONDUCTOR
        )
    if jobs and is_bot_thread(session_key or "", agent or ""):
        # A Bot's thread runs workers whose jobs are live work, as a conductor does.
        kind = CHAT_CONDUCTOR
    role_rule = _sections.background_jobs_role_rule(kind, jobs=bool(jobs))
    if role_rule and role_rule not in agent_prompt:
        agent_prompt = f"{agent_prompt}\n\n{role_rule}" if agent_prompt else role_rule
    # A KAS chat whose sub-agent tool is denied listed agents that a session of their
    # own runs: it is told to start them with ``spawn_sub_agents``. Recorded at the
    # session's start, before either render, so the block and the wire prompt agree.
    line = "" if spawns_forbidden else spawn_instead()
    if line and line not in agent_prompt:
        agent_prompt = f"{agent_prompt}\n\n{line}" if agent_prompt else line
    # Native Windows refuses a ``command`` cron, so the rule names a ``script`` job,
    # and its shell is PowerShell, so a background-jobs watch loop is put in words.
    from kiro_crew import platform_compat

    if platform_compat.IS_WINDOWS:
        agent_prompt = _sections.windows_cron_section(agent_prompt)
    # The Bot conductor's spec prompt is the shared stub, so its ask policy (the
    # shared core and conductor tail, the same constants Conductor mode carries)
    # rides here at agent rank. After any user prompt.md is read, so a custom
    # charter keeps it too.
    if agent == MATE_CONDUCTOR_AGENT:
        ask = _output_contract.ASK_CORE + _output_contract.CONDUCTOR_ASK_TAIL
        agent_prompt = f"{agent_prompt}\n\n{ask}" if agent_prompt else ask
    # Every shipped conductor talks to a person in the dashboard chat, so it gets
    # the widget pointer here, not as a token in its spec: kiro-cli loads that
    # spec prompt natively and a crewmate's essentials deliver it verbatim, and
    # neither resolves a token. This block is the one copy resolved per surface,
    # and the only one a private crewmate gets, so it may hold just the pointer.
    if agent in CONDUCTOR_TEMPLATES and _WIDGET_TOKEN not in agent_prompt:
        agent_prompt = f"{agent_prompt}\n\n{_WIDGET_TOKEN}" if agent_prompt else _WIDGET_TOKEN
    if not agent_prompt:
        return ""
    builder = ctx.ContextBuilder
    figure = cap_figure() if builder._MAX_SUBAGENTS_TOKEN in agent_prompt else ""
    mounted = computer_use() if builder._COMPUTER_USE_TOKEN in agent_prompt else None
    available = browser() if _sections.BROWSER_BEGIN in agent_prompt else None
    agent_prompt = builder._resolve_prompt_templates(
        agent_prompt, session_key or "", figure, computer_use=mounted, browser=available
    )
    # Off the dashboard the pointer resolves to nothing, which leaves a prompt
    # that held only the pointer empty: no block rather than a blank one.
    if not agent_prompt.strip():
        return ""
    # A dispatched worker's guidance file (``kiro_crew.worker_guidance``), after the
    # stock prompt and after every placeholder above is filled, so nothing in a
    # repo's text is ever resolved. "" in the LTS edition.
    from kiro_crew import worker_guidance as _guidance

    guidance = (
        _guidance.worker_guidance_for_session(session_key or "")
        if agent in _guidance.WORKER_AGENTS
        else ""
    )
    return substitute_bot_name(agent_prompt) + guidance
