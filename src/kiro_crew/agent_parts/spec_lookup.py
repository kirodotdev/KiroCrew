"""Finding an agent's spec file on disk and reading it safely.

The capped read, the path-shape checks, ``agent_spec_path`` and the Markdown spec
beside it, a conflicting spec for one name, and the checkout's own spec that shadows
an installed one. New work on locating or reading a spec goes here.

Composed onto ``kiro_crew.agent``, the import path and patch target of every name
here; see :mod:`kiro_crew.agent_parts`.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from kiro_crew.agent import (
        AmbiguousAgentSpecError,
        _declared_project_agent_name,
        _read_agent_spec,
        agent_spec_candidates,
        is_markdown_spec,
        is_registered_agent_name,
        is_sensitive_canonical_path,
        iter_agent_spec_files,
        kiro_agents_dir_path,
        logger,
        platform_compat,
        project_agent_files,
        project_agent_name,
        project_agents_dir,
    )


def _read_spec_capped(
    path: Path,
    *,
    unread: list[Path] | None = None,
    fence: Callable[[Path], bool] | None = None,
) -> dict | None:
    """Parse an agent spec through the hardened, SIZE-CAPPED read gate.

    ``agent_discovery._read_agent_spec`` is what that module documents as the one
    reader for both agent scopes: it reads via ``hooks.safe_read_file_bytes``, so
    a multi-gigabyte "agent config" in a user-writable, tool-shared directory is
    refused at the cap instead of being slurped into memory, and it also rejects
    non-UTF-8 bytes, AppleDouble sidecars and JSON that is not an object.

    A thin wrapper rather than a direct call at each site, so the reason the
    capped reader is used lives in one place. *unread* and *fence* are the reader's:
    the first gets *path* when the disk failed the read, the second is asked about the
    resolved path and about the path of the file that was opened.
    """
    # Passed only when asked for: tests stand in for the reader with the plain call shape.
    asked = {"unread": unread, "fence": fence}
    extra: dict[str, Any] = {key: value for key, value in asked.items() if value is not None}
    return _read_agent_spec(path, operation="agent_spec_lookup", source="unknown", **extra)


#: The declared names :func:`_scanned_name` read, by path and file identity, kept
#: across session starts with the runtime fabric on: every start of every chat
#: scanned the same folder again (2.6% of the gateway's held GIL at 100 chats).
#: Bounded; a full table starts over. Off it stays empty, as on main.
_SCANNED_NAMES: dict[tuple[str, tuple[int, ...]], tuple[str | None]] = {}
_SCANNED_NAMES_MAX = 4096


def _scanned_name(path: Path) -> tuple[str | None] | None:
    """The ``name`` *path*'s spec declares, for the scan of :func:`_resolve_spec_path`.

    ``None`` when the file is not a JSON object; ``(None,)`` when it declares no
    string name. Read through :func:`_read_spec_capped`. One session start runs that
    scan once for its own agent and once for each sub-agent target, over the same
    folder. Inside ``build_reuse.one_build`` a file is read once and only its
    declared name is kept, under the file's identity (device, inode, size,
    modification and change times), so a spec written meanwhile, a materialized one
    included, is read again.
    """
    from kiro_crew.build_reuse import reuse
    from kiro_crew.edition_locks import runtime_fabric_on

    def read() -> tuple[str | None] | None:
        data = _read_spec_capped(path)
        if not isinstance(data, dict):
            return None
        declared = data.get("name")
        return (declared if isinstance(declared, str) else None,)

    if runtime_fabric_on():
        from kiro_crew.spec_lookup_fabric import scanned_name  # noqa: PLC0415 -- on only

        return scanned_name(path, read, _SCANNED_NAMES, _SCANNED_NAMES_MAX)
    st = path.lstat()
    identity = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    return reuse(
        ("agent-spec-name", str(path), identity),
        read,
        weight=lambda kept: len(str(path)) + len((kept or (None,))[0] or ""),
    )


def _remembered_name(path: Path) -> tuple[str | None] | None:
    """:func:`_scanned_name`, kept in :mod:`kiro_crew.agent_spec_names` for later scans,
    which pass over *path* while it declares another agent."""
    from kiro_crew.agent_spec_names import remember
    from kiro_crew.build_reuse import file_identity

    before = file_identity(path)
    scanned = _scanned_name(path)
    if scanned is not None:
        remember(path, before, scanned[0])
    return scanned


def _spec_path_is_safe(path: Path, agents_dir: Path) -> bool:
    """True when *path* is a real file inside *agents_dir*, safe to read and rewrite.

    A spec is read and then written back, so a SYMLINK is refused rather than
    followed. Following one would read the target and write a modified copy into
    the agents directory, which launders the contents of a file the reader may
    not otherwise be allowed to open -- a governance-fenced path, for instance --
    into a location that is freely readable. (The rewrite itself does not corrupt
    the target: ``_atomic_json_write`` goes through ``os.replace``, which swaps
    the link rather than writing through it. The copy-out is the problem.)

    Also refuses a resolved path that leaves the agents directory, and any
    sensitive path, which is the same fence ``kiro_crew.agent`` already applies before
    touching a resolved path elsewhere.

    A metadata probe that itself fails (``OSError``) is refused too: for a
    caller about to rewrite in place, not knowing the shape is the same as a
    bad one. A caller that must tell the two apart -- the conductor installer,
    which leaves a spec alone rather than lose its entries over a probe that may
    succeed next time -- asks :func:`_spec_path_shape_refusal` directly.
    """
    try:
        return _spec_path_shape_refusal(path, agents_dir) is None
    except OSError:
        return False


def _spec_path_shape_refusal(path: Path, agents_dir: Path) -> str | None:
    """Why *path* is not a plain spec file inside *agents_dir*, or ``None`` when it is.

    The one implementation of :func:`_spec_path_is_safe`'s fence, kept apart so
    its two outcomes stay distinct: a SHAPE that is refused for good (a link at
    the spec's name, a path that resolves outside the agents directory or onto a
    sensitive target) comes back as the reason, while a probe that failed to read
    the metadata at all -- a stale NFS handle, an I/O error on the directory --
    raises the ``OSError`` for the caller to classify. Collapsing both to "unsafe"
    is right for a caller that only needs permission to rewrite; it is wrong for
    one that would REPLACE the file on that answer, because then a transient error
    on the probe would destroy a spec that was intact.

    The resolved path is judged on :func:`security.is_sensitive_canonical_path`:
    off the event loop it answers inline, so a resolver child that misses its
    deadline cannot refuse a plain spec as a sensitive target.
    """
    # Not ``path.is_symlink()``: from Python 3.14 it reads a failed probe as "no link".
    probe = platform_compat.stat_unless_absent(path, follow_symlinks=False)
    if probe is not None and stat.S_ISLNK(probe.st_mode):
        return "a link stands at the spec's name"
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.resolved_pass_fabric import resolved_in_folder  # noqa: PLC0415 -- on only

        resolved, agents_resolved = resolved_in_folder(path, agents_dir)
    else:
        resolved = path.resolve()
        agents_resolved = agents_dir.resolve()
    if resolved.parent != agents_resolved:
        # Booleans, never a path: Windows can resolve one side alone to its
        # extended-length spelling, which this comparison reads as an escape.
        strip = platform_compat.strip_extended_length_prefix
        logger.debug(
            "spec path refused: outside agents dir; resolved_ext_prefix=%s "
            "agents_ext_prefix=%s equal_after_prefix_strip=%s",
            str(resolved.parent).startswith("\\\\?\\"),
            str(agents_resolved).startswith("\\\\?\\"),
            strip(resolved.parent) == strip(agents_resolved),
        )
        return "the path resolves outside the agents directory"
    if is_sensitive_canonical_path(str(resolved)):
        return "the path resolves to a sensitive target"
    return None


def agent_spec_path(name: str, *, agents_dir: Path | None = None) -> Path | None:
    """Return the kiro spec file for *name*, or ``None`` if absent.

    ``agents_dir`` selects one explicit scope for callers that resolve the
    provider's cwd before the user registry. Omission keeps the user-level
    behavior; parsing, unreadable-file handling and ambiguity rules are shared.

    Prefers ``<agents dir>/<name>.json`` or ``<name>.md`` and falls back to a
    scan for a spec whose ``name`` field matches, mirroring how the dashboard's
    per-agent handler resolves an agent to a file (a spec's filename and its
    ``name`` are not required to agree). Both on-disk forms are scanned (see
    :mod:`kiro_crew.agent_spec_format`); a markdown result is a READ-ONLY
    resolution, and every writer that receives one refuses rather than
    serializing JSON over a markdown file.

    A malformed or path-shaped *name* returns ``None``, so a traversal such as
    ``../../something`` cannot escape the agents directory. Symlinked and other
    unsafe candidates are also refused; see :func:`_spec_path_is_safe`.

    A DECLARED ``name`` wins over a matching filename, which is the order the
    other two resolvers already use (``_resolve_named_agent_model`` and the
    dashboard's per-agent handler both test ``data["name"] == agent`` before the
    stem). Preferring the filename would let ``<name>.json`` that declares a
    DIFFERENT agent be selected, and since the caller then writes to it, that
    clears the wrong agent's pin while the requested one stays pinned. The
    filename is accepted only when no spec declares this name -- see below.

    Raises :class:`~kiro_crew.agent_discovery.AmbiguousAgentSpecError` (a
    ``ValueError``) when TWO safe specs declare the same name. The runtime
    iterates the directory unordered, so which of them is live is undefined, and
    a writer cannot pick without risking clearing the pin nothing is reading.
    A reader that needs the file a session runs asks :func:`session_agent_spec_path`.
    """
    return _resolve_spec_path(name, agents_dir, follow_pin=False)


def session_agent_spec_path(name: str, *, agents_dir: Path | None = None) -> Path | None:
    """:func:`agent_spec_path` for a READER: the file a session of *name* runs.

    Two or more safe specs declaring *name* resolve through ``agent.spec_pins``
    (:func:`kiro_crew.agent_spec_pins.pin_decision`): the pinned claimant is
    returned, a pin naming none of them raises
    :class:`~kiro_crew.agent_discovery.AgentSpecPinError`, and no pin raises
    :class:`~kiro_crew.agent_discovery.AmbiguousAgentSpecError` naming the
    ``kirocrew agent pin`` command for each file. Writers keep
    :func:`agent_spec_path`: the files belong to the package installer, so a pin
    chooses what runs and never what Kiro Crew writes.
    """
    return _resolve_spec_path(name, agents_dir, follow_pin=True)


def claimed_agent_names(agents_dir: Path) -> frozenset[str]:
    """Every name :func:`agent_spec_path` can find a spec for in *agents_dir*.

    Each spec's filename stem and the name it declares, from one read of the folder. For
    a caller that asks about many names: one that is missing here has no spec, and one
    that is here still needs the lookup, which decides between two claimants and refuses
    an unsafe file. The files are screened as the lookup screens them.
    """
    names: set[str] = set()
    for spec_path in iter_agent_spec_files(agents_dir) if agents_dir.is_dir() else ():
        names.add(spec_path.stem)
        if not _spec_path_is_safe(spec_path, agents_dir):
            continue
        try:
            scanned = _remembered_name(spec_path)
        except (OSError, ValueError):
            continue
        if scanned is not None and scanned[0]:
            names.add(scanned[0])
    return frozenset(names)


def _resolve_spec_path(name: str, agents_dir: Path | None, *, follow_pin: bool) -> Path | None:
    """The one body of :func:`agent_spec_path` and :func:`session_agent_spec_path`."""
    if not is_registered_agent_name(name):
        return None
    if agents_dir is None:
        from kiro_crew.config.paths import spec_dir_for

        agents_dir = spec_dir_for(name, kiro_agents_dir_path())
    if not agents_dir.is_dir():
        return None

    if follow_pin:
        pinned = _claimed_pin_path(name, agents_dir)
        if pinned is not None:
            # A pinned link is no path answer: the caller falls back to its linked
            # reader, which reads the link behind that consumer's own fence and
            # follows the same pin, and never to the other claimant.
            return pinned if _spec_path_is_safe(pinned, agents_dir) else None
    from kiro_crew.agent_spec_names import declares_another

    direct = set(agent_spec_candidates(agents_dir, name))
    declared_matches: list[Path] = []
    fallbacks: list[Path] = []
    for spec_path in iter_agent_spec_files(agents_dir):
        if spec_path not in direct and declares_another(spec_path, name):
            continue
        if not _spec_path_is_safe(spec_path, agents_dir):
            continue
        try:
            scanned = _remembered_name(spec_path)
        except (OSError, ValueError):
            continue
        if scanned is None:
            continue
        (declared,) = scanned
        if declared == name:
            declared_matches.append(spec_path)
        elif spec_path in direct:
            # Right filename. Accepted as the fallback even when it declares a
            # DIFFERENT name, because the runtime resolver matches on
            # `data["name"] == agent OR path.stem == agent` -- so with nothing
            # declaring this name, the stem match makes THIS file the live spec,
            # and refusing it would leave a live pin unresettable. Only used when
            # no declared match is found, and a declared match alongside it is the
            # ambiguity the
            # caller refuses rather than resolves.
            fallbacks.append(spec_path)
    if len(declared_matches) > 1 and follow_pin:
        return _pinned_spec_path(name, declared_matches)
    if len(declared_matches) > 1:
        # Paths are repr'd: a filename in this user-writable, tool-shared
        # directory is untrusted input, and this message is printed to a terminal.
        # The typed subclass lets a caller that can answer its own question
        # despite the ambiguity (the spawn gate, see require_fork_governance)
        # tell it apart from every other ValueError; ``except ValueError``
        # callers are unaffected.
        raise AmbiguousAgentSpecError(
            f"{len(declared_matches)} specs declare the name {name!r}: "
            f"{', '.join(repr(str(p)) for p in declared_matches)}. The runtime iterates the "
            f"directory unordered, so which one is live is undefined -- remove or rename "
            f"one before resetting."
        )
    if declared_matches:
        return declared_matches[0]
    # At most one: the scan already drops a ``<name>.md`` shadowed by its
    # ``<name>.json`` twin (JSON wins), so both never reach this list.
    return fallbacks[0] if fallbacks else None


def _claimed_pin_path(name: str, agents_dir: Path) -> Path | None:
    """The file ``agent.spec_pins`` picks for *name*, as the session resolver sees it.

    Asks :func:`kiro_crew.agent_discovery.declared_spec_claim`, the resolver KAS
    starts the session from, so the pin picks the same claimant for a reader even
    when it is a link the writer fence below refuses. ``None`` when there is no pin
    or the pin has nothing to choose; a broken pin or an unpinned contest raises as
    that resolver does.
    """
    from kiro_crew import agent_spec_pins
    from kiro_crew.agent_discovery import declared_spec_claim

    if agent_spec_pins.spec_pin_for(name) is None:
        return None
    claim = declared_spec_claim(
        agents_dir, name, operation="session_agent_spec_path", source="unknown"
    )
    # Kept even when the claim is the lone claimant (``pinned`` is false then): the
    # scan below skips a linked file, so dropping the claim here would let a
    # filename fallback declaring another name answer instead.
    return claim.path if claim is not None else None


def _pinned_spec_path(name: str, declared_matches: list[Path]) -> Path:
    """The claimant ``agent.spec_pins`` selects among *declared_matches*, or raise.

    Raises :class:`~kiro_crew.agent_discovery.AgentSpecPinError` for a pin naming
    none of them and :class:`~kiro_crew.agent_discovery.AmbiguousAgentSpecError`
    for no pin. Unlike the parse-reading resolver, identical claimants are not
    admitted here without a pin: the caller is handed a path, not a parse.
    """
    from kiro_crew import agent_spec_pins
    from kiro_crew.agent_discovery import AgentSpecPinError

    file_names = [path.name for path in declared_matches]
    decision, pin = agent_spec_pins.pin_decision(name, file_names)
    if decision == "use":
        return next(path for path in declared_matches if path.name == pin)
    if decision == "broken":
        assert pin is not None
        raise AgentSpecPinError(
            agent_spec_pins.broken_pin_message(name, pin, file_names),
            pin=pin,
            paths=declared_matches,
            agent=name,
        )
    raise AmbiguousAgentSpecError(
        agent_spec_pins.ambiguous_message(
            name, [str(path) for path in declared_matches], file_names
        ),
        paths=declared_matches,
        agent=name,
    )


def markdown_spec_for_agent(agent: str, work_dir: str | Path | None = None) -> Path | None:
    """The markdown file *agent* is defined in when NO JSON spec claims it, else ``None``.

    Only the KAS backend reads the markdown form; kiro-cli discovers ``*.json``
    alone, so a markdown-only agent selected there is not the active mode after
    ``session/new`` and the runtime's activation guard refuses the session. That
    guard asks this on its refusal branch, to name the file in its message
    instead of prescribing a JSON repair. The question is therefore whether
    kiro-cli, which does not see markdown at all, finds a JSON spec for the
    name anywhere in its own resolution order -- the project checkout's
    ``.kiro/agents`` first, then the user directory. A project ``foo.md``
    beside a user-level ``foo.json`` is NOT markdown-only: kiro-cli skips the
    markdown file and runs the JSON one, so this returns ``None``. A markdown
    file is returned only when both scopes hold no JSON spec for the name; the
    project file is named when both scopes have one.

    Never raises: an ambiguous or unreadable resolution is ``None`` here, and
    the resolver that owns that refusal reports it on its own path.
    """
    project_markdown: Path | None = None
    try:
        if work_dir:
            for spec in project_agent_files(
                work_dir, operation="markdown_spec_lookup", source="unknown"
            ):
                if project_agent_name(spec) != agent:
                    continue
                if not is_markdown_spec(spec):
                    return None
                if project_markdown is None:
                    project_markdown = spec
        path = agent_spec_path(agent)
    except (OSError, ValueError):
        return None
    if path is not None and not is_markdown_spec(path):
        return None
    if project_markdown is not None:
        return project_markdown
    return path


def _conflicting_spec_for(name: str, chosen: Path, agents_dir: Path) -> Path | None:
    """Return a DIFFERENT safe spec whose FILENAME also claims *name*.

    The runtime resolver (``KiroCrewConfig._resolve_named_agent_model``) accepts
    EITHER a declared-name match or a filename match -- ``data["name"] == agent
    or path.stem == agent`` -- and iterates ``glob("*.json")``, which is
    unordered. So when ``<name>.json`` declares a different agent AND another
    file declares *name*, which of the two the runtime actually uses is
    UNDEFINED: it is whichever the filesystem yields first.

    A reset cannot pick correctly in that state. Clearing either one can leave
    the live pin in place and strip the model from a spec nothing is reading, so
    the caller refuses instead of guessing.
    """
    # The JSON filename only: a ``<name>.md`` beside a chosen ``<name>.json`` is
    # shadowed (JSON wins), not a competing claimant; a chosen ``<name>.md`` has
    # no JSON twin by construction, since the twin would have been chosen.
    direct = agents_dir / f"{name}.json"
    if direct == chosen or not direct.is_file():
        return None
    if not _spec_path_is_safe(direct, agents_dir):
        return None
    return direct


def is_installed_agents_dir(project_agents: Path) -> bool:
    """Is a checkout's agents directory the one Kiro Crew installs into?

    A session whose cwd is the home directory has ``<cwd>/.kiro/agents`` equal to
    ``~/.kiro/agents``, so the installed spec would read as its own shadow. Compared
    by file identity, so a second spelling of the home directory (a symlinked
    ``/home`` on a host that keeps it elsewhere) answers the same. A directory that
    cannot be compared answers ``False``: the caller then treats it as a checkout,
    which for the governance callers is the fail-closed direction.
    """
    try:
        return os.path.samefile(project_agents, kiro_agents_dir_path())
    except OSError:
        return False


def _project_shadow_of(
    agent: str,
    work_dir: str | Path | None,
    *,
    markdown_specs: bool = True,
    dispatchable_only: bool = False,
) -> Path | None:
    """A checkout's own spec for *agent*, or ``None``.

    ``<work_dir>/.kiro/agents/`` is the ONLY project location kiro-cli resolves
    ``--agent`` against (see ``docs/reference/kiro-cli/custom-agents``, and
    :func:`agent_discovery.project_agent_files`, which states the same rule for every
    other consumer). There is no parent walk to match: a spec one directory up is not
    dispatchable, so it is not a shadow. The declared ``name`` beats the filename, which
    is why the comparison goes through :func:`agent_discovery.project_agent_name` rather
    than the stem -- a file called anything at all can declare ``kirocrew-worker``.

    Two keywords narrow WHICH project files count, and the default of each is the
    behaviour this function had before they existed. Both matter to a caller asking
    "would the host dispatch this", and neither matters to one asking "does the
    checkout make any claim on this name" -- a governance refusal, say, for which a
    file in any form and any state is a claim.

    ``markdown_specs=False`` narrows to the JSON form, for a host that dispatches
    that alone. The narrowing happens INSIDE the scan, not to its result:
    ``project_agent_files`` sorts by stem and this returns the first declared-name
    match, so a differing-stem pair (``a.md`` and ``z.json``, both declaring ``foo``)
    yields the markdown file first. Filtering afterwards would answer "no shadow"
    while a dispatchable ``z.json`` sat right there. The same-stem pair needs no such
    care: ``iter_agent_spec_files`` already drops ``<stem>.md`` when ``<stem>.json``
    exists.

    ``dispatchable_only=True`` additionally skips a spec that does not PARSE.
    :func:`agent_discovery.project_agent_name` falls back to the filename stem for a
    malformed file, so a broken ``foo.json`` otherwise matches ``foo`` and shadows a
    perfectly good user-level agent of that name -- while kiro-cli, which reports it
    as an error and offers no such mode, runs the user-level one. The distinction is
    :func:`agent_discovery._declared_project_agent_name`, whose ``None`` means exactly
    "does not parse" and which already applies the filename fallback for a spec that
    parses without a ``name`` field.

    A checkout whose ``.kiro/agents`` IS the installed agents directory
    (:func:`is_installed_agents_dir`) holds no spec of its own, so nothing there is a
    shadow. A session whose project is the home directory has
    ``<work_dir>/.kiro/agents`` equal to ``~/.kiro/agents``, and every installed spec
    would otherwise read as a checkout's copy of itself: the worker derivation Kiro
    Crew wrote refused its own dispatch on that reading, and the message sent the user
    to delete the installed spec.

    Never raises: an unreadable checkout answers "no shadow", and the caller's own
    fail-closed rule covers what it cannot see.
    """
    if not work_dir:
        return None
    try:
        specs = project_agent_files(work_dir, operation="agent_project_shadow", source="unknown")
        # After the scan, whose fence refuses a protected project root before anything
        # under it is touched: the identity check stats the directory too.
        if specs and is_installed_agents_dir(project_agents_dir(work_dir)):
            return None
        for spec in specs:
            if not markdown_specs and is_markdown_spec(spec):
                continue
            if dispatchable_only:
                if _declared_project_agent_name(spec) == agent:
                    return spec
                continue
            if project_agent_name(spec) == agent:
                return spec
    except OSError:
        logger.debug("could not scan %s for project agents", work_dir, exc_info=True)
    return None
