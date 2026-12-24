"""The tool stores the gateway's environment moves out from under a tier mask.

A tier that hides a tool's store at its ``$HOME`` default also hides it where the tool's
own variable moves it (``_MOVED_STORE_VARS``). ``sandbox_argv._live_plan_host`` imports
this module when it gathers a spawn's host facts (``live_moved_store_targets``), so a
helper that only imports the sandbox never loads it.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from kiro_crew import sandbox_plan

logger = logging.getLogger("kiro_crew.sandbox")


#: Where a tool's own environment variable moves a store that a tier entry hides at its
#: ``$HOME`` default: ``(tier entry, variable, leaf joined to the value, store is a file)``.
#: ``KUBECONFIG`` holds a list, split on ``os.pathsep``. A row for a Go tool, which cleans
#: a ``..`` as text, is also named in ``_moved_store_targets``.
_MOVED_STORE_VARS: tuple[tuple[str, str, str, bool], ...] = (
    (".config/gh", "GH_CONFIG_DIR", "", False),
    (".config/gh", "XDG_CONFIG_HOME", "gh", False),
    (".docker", "DOCKER_CONFIG", "", False),
    (".config/gcloud", "CLOUDSDK_CONFIG", "", False),
    (".aws", "AWS_CONFIG_FILE", "", True),
    (".aws", "AWS_SHARED_CREDENTIALS_FILE", "", True),
    (".kube", "KUBECONFIG", "", True),
)

#: For each policy file name, its walk at the first plan this process built that saw the
#: name: the name, each entry on its way and the regular file it reached, else ``None``;
#: written once. That plan comes before any child it sandboxes ran, so for the gateway it
#: is the way to the file it loaded at its start.
_FIRST_REACHED: dict[str, tuple[str, ...] | None] = {}

#: ``(message, setting, tier)`` of each line this process has logged (:func:`_note`).
_NOTED: set[tuple[str, str, str]] = set()

#: Where the owner finds why a tool looks signed out: the tool itself does not say.
_STORE_HIDDEN = (
    "At the %(tier)s sandbox level, commands cannot see a sign-in that %(setting)s moves. "
    "If a tool looks signed out there, this is why. See agent.sandbox in the configuration "
    "guide."
)
_PROJECT_HIDDEN = (
    "A session's project folder lies inside a tool's sign-in folder that %(setting)s moves. "
    "The %(tier)s sandbox level hides that folder, so the session cannot see its project. "
    "Move the project, or change %(setting)s and restart Kiro Crew."
)


def _note(message: str, setting: str, tier: str) -> None:
    """Log *message* once per process for *setting* at *tier*, never with a value or path.

    One process plans at more than one tier, and a store hidden at one can be readable at
    another.
    """
    if (message, setting, tier) not in _NOTED:
        _NOTED.add((message, setting, tier))
        logger.warning(message, {"setting": setting, "tier": tier})


def _moved_store_targets(
    home: str,
    tier_dirs: tuple[str, ...],
    request: sandbox_plan.SandboxRequest,
    *,
    roots: tuple[str, ...],
    policy_files: tuple[str, ...],
    first_reached: Mapping[str, tuple[str, ...] | None],
    ceilings: tuple[str, ...],
    kiro_cli_ceilings: tuple[tuple[str, tuple[str, ...]], ...],
    walk: Callable[[str], tuple[list[str], bool, str | None]],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """The tool stores the gateway's environment moves out from under a tier mask.

    Returns ``(dirs, files, parents, carved)``. For each ``_MOVED_STORE_VARS`` row whose
    entry is in *tier_dirs*, the absolute path its variable names, when that path holds a
    store of the row's kind (a regular file or a folder, links followed) whose resolved
    path lies outside every tier entry the spawn keeps masked, each as named (a resolved
    path crosses no link,
    so one inside an entry as named is what that entry's mask holds on either backend), or
    inside a private or read-only window of *request* (each resolved), which reopens what
    it holds, so it is also listed under that window's spelling, and is not a folder
    holding ``$HOME`` under either spelling. Nor is it a store whose
    resolved path is or lies inside *request*'s ``project_folder``, where the agent works (a
    mask there makes git see the store's tracked files as deleted), as that folder's own
    *walk* reaches it, counted only when the folder is absolute, is not and does not hold
    ``$HOME`` under either spelling, and neither that walk nor the store's own crosses a link
    the agent could have replaced. A store whose resolved path
    equals or holds one of *roots* (what the gateway owns before any sandboxed child
    starts), each resolved, is never masked: the mask would hide what the seal keeps
    readable. A policy file is what one of *policy_files*, as its loader names it, reaches
    by its own walk, counted when that is a regular file and either the walk crosses no
    link the agent could have replaced and the file has no other name, or that name, the
    entries on its way and the file are the walk *first_reached* gives for that name (the
    backend that loads that policy walks there). On the namespace backend a store holding
    any of those of a counted policy is never masked, so the loader's walk still reaches
    the file and the plan's own seal on it holds, as when no variable moves the store. On
    Seatbelt nor is a store equal to a counted file, unless the store's own walk crosses
    such a link; a folder store holding any of them is listed, and *carved* holds, of the
    name, each link on the way and the file, each spelled under each spelling the store is
    masked at that holds its folder, which Seatbelt carves out of the store's read deny
    there. So a file made at a
    missing policy name exposes, on Seatbelt, its own bytes and, as metadata, the folders
    from the store down to it, and on the namespace backend the store that holds it. *walk*
    gives, for a value, the entries it steps on that exist, whether one of them is a link
    the agent could have replaced, and what it reaches (``None`` when nothing); whether a
    link is replaceable also reads the link's folder. When a store's walk crosses such a
    link, nor is a store inside a root or equal to, holding or inside what one of
    *ceilings*, or a name of *kiro_cli_ceilings* (each paired with the spellings its own
    seal takes), each as named, reaches by its own walk, counted when that walk crosses no
    such link, or, for a name of *kiro_cli_ceilings* on Seatbelt, when what it reaches is
    one of its own seal's spellings, which the profile write-denies, so no writer that
    profile confines can create or replace what is there: kiro-cli's registry and hooks
    folders are sealed as resolved too, its agents tree only as ``kiro_agents_dir`` spells
    it, which is resolved only under ``KIRO_HOME``. Its permission rule files and
    ``workspace-roots`` folder (names only while ``mcp.protect_kiro_permission_rules`` is
    on) count, as named, only when their own walk crosses no such link, on both backends,
    and are paired with no spelling: they were writable while that switch was off.
    Through such a link kiro-cli's internal settings file (a folder at its name is not
    sealed) and an agents tree sealed only as named reach a name a sandboxed child may have
    created or replaced, and that walk counts on neither backend, even onto another name's
    resolved seal: that is a ``realpath``, which that name's own walk need not reach (a
    ``..`` past a missing name). A store whose walk crosses no such link is never checked
    against *ceilings* or *kiro_cli_ceilings*, names the agent may create. A store that
    opens but whose walk reaches nothing is
    skipped: a name on its way changed during the build. gh reads ``GH_CONFIG_DIR`` whenever
    it is set and not empty, so the ``XDG_CONFIG_HOME`` row applies only otherwise. A device
    or other special file is never masked: ``/dev/null`` is how a tool's config is switched
    off. A row is skipped when the spawn reads its default store anyway: *request* lifts the
    entry (``extra_visible_dirs``) or re-exposes a file inside it (the cc tier's
    ``~/.aws/config``, a harness's ``extra_expose_files``), so the tool reads the same store
    wherever its variable points. An AWS file value is first expanded as botocore does
    (variables, then a leading ``~``); the other values are not expanded. Relative values
    are skipped. The kind is read from the kernel's walk of the value as written, the walk
    the tool's own open makes, so a value that walk fails on for a reason other than a
    missing name or a folder it may not search (a file before a ``/`` or a ``..``) is
    skipped. The gh and docker values are first cleaned as text, as Go's ``filepath.Join``
    does, so a ``..`` drops the name before it; a value of any other row with a ``..`` part
    is listed by its resolved path. Each check against ``$HOME``, the project folder,
    *roots*, a private or read-only window, a policy file's walk or what a ceiling
    reaches compares two paths that exist by the identity of the inner one or a folder
    above it, read with no link followed (``_inside``), so another spelling of one
    folder counts as that folder; a path not there, one with a link on it, or a folder
    on the way that cannot be opened, is compared by name, and a file with a second name
    equals another path only by name. A carve's folder is compared with each spelling the
    store is masked at the same way.

    A store is listed by its resolved path, which the namespace launcher masks once
    whatever names reach it. On Seatbelt, whose rules are paths, a path that is not there
    yet is listed too, since a rule applies once the store is created and Seatbelt matches
    the resolved spelling (``/tmp`` and ``/var`` are links on macOS), but never when its
    resolved path exists while the value does not open: realpath then stepped a ``..``
    (the value's or a link target's) past a missing or locked folder, onto another file.
    One named inside a tier entry is listed only when it resolves outside them all or
    inside a private or read-only window. A store that holds a read-only window is also
    listed as that window's resolved path spells it, so the plan refuses that window under
    another letter case too.
    Seatbelt also lists the path as named, unless it lies inside a kept tier entry, whose
    rule holds that name. *parents*, on Seatbelt only, for each store the spawn does not
    lift, are its value's *walk* entries (each link as itself, a folder a ``..`` climbs out
    of), the store and its folder, rename-guarded like a project file's parents; they may
    be the person's own folders, so no operator exception is checked against them. The
    namespace backend guards none of them, as for a tier entry.
    """
    from kiro_crew import sandbox_plan  # on use: a helper's start never needs the plan
    from kiro_crew.sandbox_tiers import _CC_EXPOSE_FILES

    visible = request.extra_visible_dirs
    keep_missing = request.backend != sandbox_plan.BACKEND_NAMESPACE
    home_spellings = (os.path.normpath(home), os.path.realpath(home))
    exposed = (
        *(os.path.join(home, rel) for rel in _CC_EXPOSE_FILES if request.tier == "cc"),
        *(os.path.abspath(path) for path in request.extra_expose_files),
    )
    defaults = [
        entry
        for entry in (os.path.normpath(os.path.join(home, rel)) for rel in tier_dirs)
        if not sandbox_plan.hidden_path_contains_visible_path(entry, visible)
    ]
    project: str | None = None  # what the project folder reaches, on first use
    roots_real: tuple[str, ...] = ()  # resolved on first use
    policies: dict[str, tuple[str, ...]] | None = None  # each policy file's name: its walk
    trusted: set[str] | None = None  # what the ceilings reach, on first use
    walked: dict[str, None] = {}
    carved: dict[str, None] = {}
    dirs: dict[str, None] = {}
    files: dict[str, None] = {}
    for rel, name, leaf, is_file in _MOVED_STORE_VARS:
        default = os.path.join(home, rel)
        if rel not in tier_dirs or sandbox_plan.hidden_path_contains_visible_path(default, visible):
            continue
        if any(sandbox_plan.path_within(path, default) for path in exposed):
            continue
        if name == "XDG_CONFIG_HOME" and os.environ.get("GH_CONFIG_DIR"):
            continue  # gh opens GH_CONFIG_DIR, not this folder
        raw = os.environ.get(name, "")
        for value in raw.split(os.pathsep) if name == "KUBECONFIG" else [raw]:
            if name in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
                # botocore expands variables, then a leading ``~``, before it opens the file.
                value = os.path.expanduser(os.path.expandvars(value))
            if not os.path.isabs(value):
                continue
            joined = os.path.join(value, leaf) if leaf else value
            if name in ("GH_CONFIG_DIR", "XDG_CONFIG_HOME", "DOCKER_CONFIG"):
                # gh and docker are Go: filepath.Join drops a ``..`` as text before any open.
                joined = os.path.normpath(joined)
            # The kind comes from the tool's own open of the value as written: a file before
            # a ``/`` or ``..`` fails it, though normpath or realpath steps past that file; a
            # missing name or a locked folder leaves a store not there yet.
            try:
                mode: int | None = os.stat(joined).st_mode
            except (FileNotFoundError, PermissionError):
                mode = None
            except OSError:
                continue
            if mode is None and not keep_missing:
                continue
            if mode is not None and not (stat.S_ISREG(mode) if is_file else stat.S_ISDIR(mode)):
                continue
            # One walk gives what the value reaches and whether a link on it was replaceable.
            way, planted, reached = walk(joined)
            if reached is None and mode is not None:
                continue  # it opened, so a name on its way changed during this build
            # Only a store not there yet (Seatbelt) is resolved apart from its walk.
            real = reached or os.path.realpath(joined)
            # A ``..`` climbs out of the links before it, so only the resolved path names it.
            path = real if os.pardir in joined.split(os.sep) else os.path.normpath(joined)
            named_in_default = any(sandbox_plan.path_within(path, entry) for entry in defaults)
            if not is_file and _inside(os.path.normpath(home), path):
                continue
            # A value that does not open, resolved onto something that exists: realpath took a
            # ``..`` (the value's or a link target's) past a name that walk stops at.
            if mode is None and os.path.lexists(real):
                continue
            if not is_file and any(_inside(h, real) for h in home_spellings):
                continue
            # The agent works in its project folder, where a mask makes git see the store deleted.
            # A link the agent could have replaced, on either walk, may point anywhere, and a
            # folder holding $HOME would hold every store there: no lift.
            if project is None and not planted:
                folder = request.project_folder
                _, linked, found = walk(folder) if os.path.isabs(folder) else ([], True, None)
                project = "" if linked else found or ""
                if project and any(_inside(h, project) for h in home_spellings):
                    project = ""
            if not planted and project and _inside(real, project):
                continue
            roots_real = roots_real or tuple(os.path.realpath(p) for p in roots)
            if any(_inside(root, real) for root in roots_real):
                continue
            if policies is None:
                # The backend that loads a policy walks to it, even through a store. A
                # replaceable link may be re-pointed onto the same file by another way.
                policies = {
                    n: hops
                    for n in policy_files
                    for way, linked, o in (walk(n),)
                    if o and (count := _file_names(o))
                    for hops in ((n, *way, o),)
                    if (count == 1 and not linked) or first_reached.get(n) == hops
                }
            # Linux leaves a store holding any step of a policy's walk unmasked, where the
            # plan seals that file. Seatbelt masks it but for the links and that file,
            # unless it is that file (not a missing name below it) and reached through no
            # link the agent may have made.
            if any(
                (
                    (_inside(real, hops[-1]) == hops[-1] and not planted)
                    if keep_missing
                    else any(_inside(h, real) for h in hops)
                )
                for hops in policies.values()
            ):
                continue
            if planted:
                if trusted is None:
                    # A link on a ceiling's way may be the agent's, so that walk counts
                    # only for a kiro-cli name whose own seal Seatbelt puts on what it
                    # reaches.
                    trusted = {
                        o
                        for name, seals in (*((c, ()) for c in ceilings), *kiro_cli_ceilings)
                        for _, linked, o in (walk(name),)
                        if o and (not linked or (keep_missing and o in seals))
                    }
                if any(_inside(real, p) or _inside(p, real) for p in (*roots_real, *trusted)):
                    continue
            # A resolved path crosses no link, so one inside a kept entry as named is what
            # that entry's mask holds on either backend. A private or read-only window of
            # the spawn reopens what it holds, so a store inside one keeps its own mask,
            # also under the window's resolved spelling: the window filters and the
            # launcher match a mask to a window as text.
            windowed = [
                spelled
                for w in (*request.extra_private_dirs, *request.extra_readonly_windows)
                if (spelled := _inside(real, os.path.realpath(w)))
            ]
            # A read-only window inside a store is refused; under another spelling of the
            # store, the store as the window spells it is what that refusal compares.
            for w in request.extra_readonly_windows:
                opened = os.path.realpath(w)
                inner = _inside(opened, real)
                below = os.path.relpath(inner, real) if inner else os.curdir
                if inner != opened and below != os.curdir:
                    up = [os.pardir] * len(below.split(os.sep))
                    windowed.append(os.path.normpath(os.path.join(opened, *up)))
            if (
                (mode is not None or named_in_default)
                and not windowed
                and any(sandbox_plan.path_within(real, entry) for entry in defaults)
            ):
                continue
            kept = files if is_file else dirs
            named = (path,) if keep_missing and not named_in_default else ()
            spellings = [*named, real, *windowed]
            kept.update(dict.fromkeys(spellings))
            # The plan masks no store that holds a folder the spawn is to see.
            lifted = sandbox_plan.hidden_path_contains_visible_path(real, visible)
            if mode is not None and not lifted:
                _note(_STORE_HIDDEN, name, request.tier)
                folder = request.project_folder
                # Resolved, unlike the exemption above: nothing is lifted by this answer.
                if (
                    not is_file
                    and os.path.isabs(folder)
                    and _inside(os.path.realpath(folder), real)
                ):
                    _note(_PROJECT_HIDDEN, name, request.tier)
            if not is_file:
                # A folder on the way is never carved: that would open its listing. Each
                # hop is spelled under each spelling the store is masked at, by its folder:
                # a link has no identity of its own.
                carved.update(
                    (os.path.join(held, os.path.basename(p)), None)
                    for hops in policies.values()
                    for p in hops
                    if p in (hops[0], hops[-1]) or os.path.islink(p)
                    for spelling in spellings
                    if (held := _inside(os.path.dirname(p), spelling))
                )
            if keep_missing and not lifted:
                walked.update((e, None) for e in way if not sandbox_plan.path_within(e, real))
    parents = tuple(
        entry
        for target in (*dirs, *files)
        if keep_missing and not sandbox_plan.hidden_path_contains_visible_path(target, visible)
        for entry in (target, os.path.dirname(target))
        if os.path.lexists(entry)
    )
    return tuple(dirs), tuple(files), (*walked, *parents), tuple(carved)


def live_moved_store_targets(
    home: str,
    tier_dirs: tuple[str, ...],
    request: sandbox_plan.SandboxRequest,
    *,
    links: dict[str, str | bool],
    replaceable: Callable[[str], bool],
    crew_root: str,
    kiro_cli_seals: tuple[
        tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]
    ],
    install_root_targets: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """``_moved_store_targets`` for the live host: the roots, the ceilings and the walk.

    *links* is the plan build's shared ``readlink`` cache, which the seals' walks use too;
    *replaceable* says whether the sandboxed user could replace a link; *kiro_cli_seals* are
    the spellings the plan seals kiro-cli's agents tree, registry, internal settings file,
    hooks folders and permission rules (its rule files and ``workspace-roots`` folder, only
    while ``mcp.protect_kiro_permission_rules`` is on) at, one tuple each; the last only
    tells whether that switch is on. The internal settings file is a plain ceiling: a
    folder a link at or above its name reaches is not sealed. A policy file name this
    process has not planned with yet first has its whole walk recorded in
    ``_FIRST_REACHED``.
    """
    # Call-time imports: the owners' current bindings, which a facade patch reaches.
    from kiro_crew import sandbox_plan
    from kiro_crew.config.paths import kiro_home
    from kiro_crew.sandbox_seals import _default_kiro_hooks_dirs
    from kiro_crew.sandbox_workspace import _resolution_entries
    from kiro_crew.security.paths_lists import _KIRO_PERMISSION_RULE_LEAVES

    # ``kiro_home()`` resolves ``KIRO_HOME``: re-spell what lies under it as the variable
    # names it, the spelling the registry seal also takes (``sandbox_seals``), made
    # absolute as ``Path.resolve`` makes it. An error keeps what ``kiro_home()`` gave, or
    # ``~/.kiro`` when it fails.
    resolved_kiro_home = as_set = str(Path(home, ".kiro"))
    override = os.environ.get("KIRO_HOME")
    try:
        resolved_kiro_home = as_set = str(kiro_home())
        if override and str(Path(override).expanduser().resolve()) == resolved_kiro_home:
            as_set = os.path.abspath(os.path.expanduser(override))
    except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
        pass

    def named(spelling: str) -> str:
        inside = sandbox_plan.path_within(spelling, resolved_kiro_home)
        return as_set + spelling[len(resolved_kiro_home) :] if inside else spelling

    def walk(value: str) -> tuple[list[str], bool, str | None]:
        # Walked as written: a ``..`` climbs out of the folder the kernel reached so far.
        reached: list[str] = []
        way = _resolution_entries(value, links, reached, as_written=True)
        planted = any(isinstance(links.get(e), str) and replaceable(e) for e in way)
        return [e for e in way if os.path.lexists(e)], planted, reached[0] if reached else None

    policy_files = _named_policy_files()
    for name in policy_files:
        if name not in _FIRST_REACHED:
            way, _, reached = walk(name)
            _FIRST_REACHED.setdefault(
                name, (name, *way, reached) if reached and _file_names(reached) else None
            )
    # A mask on what the gateway owns, or on what a trusted ceiling reaches, hides a seal.
    agents, registry, internal_settings, hooks, permission_rules = kiro_cli_seals
    return _moved_store_targets(
        home,
        tier_dirs,
        request,
        roots=(crew_root, *install_root_targets),
        policy_files=policy_files,
        first_reached=_FIRST_REACHED,
        # A crew-home leaf's own walk reaches inside the data home or crosses a link the
        # sandboxed user owns, so *roots* already covers it.
        ceilings=internal_settings[:1],
        # kiro-cli's files as named, each with its own seal's spellings (a rule name with
        # none): a resolved copy is what a link reached when read earlier.
        kiro_cli_ceilings=(
            *((named(spelling), agents) for spelling in agents),
            *(
                (os.path.join(h, "settings", "mcp.json"), registry)
                for h in (str(Path(home, ".kiro")), as_set)
            ),
            *((named(spelling), hooks) for spelling in _default_kiro_hooks_dirs()),
            # Writable while the switch was off, so what a link there reaches is trusted
            # on neither backend.
            *(
                (os.path.join(h, *PurePosixPath(leaf.removeprefix(".kiro/")).parts), ())
                for h in ((str(Path(home, ".kiro")), as_set) if permission_rules else ())
                for leaf in _KIRO_PERMISSION_RULE_LEAVES
            ),
        ),
        walk=walk,
    )


def _named_policy_files() -> tuple[str, ...]:
    """The policy files the governance variables name, as their loader spells them.

    The spelling ``project_mcp_files.policy_file_targets`` seals first: the stripped value
    read as a ``Path``, a relative one joined to the cwd. Never its resolved copy, which
    is what a link reached when it was read.
    """
    from kiro_crew.security.paths_lists import _POLICY_FILE_ENVS

    named: list[str] = []
    for _leaf, env in _POLICY_FILE_ENVS:
        value = os.environ.get(env, "").strip()
        if not value:
            continue
        path = os.fspath(Path(value))
        if not os.path.isabs(path):
            try:
                path = os.path.join(os.getcwd(), path)
            except OSError:  # no working directory, so the loader cannot open it either
                continue
        named.append(path)
    return tuple(named)


def _file_names(path: str) -> int:
    """How many names the regular file at *path* has; 0 when it is not one."""
    try:
        info = os.stat(path)
    except OSError:
        return 0
    return info.st_nlink if stat.S_ISREG(info.st_mode) else 0


def _inside(path: str, folder: str) -> str | None:
    """*path* spelled under *folder* when it is or lies inside it, by name or by identity.

    By name *path* comes back as given; by identity, *folder* normalized joined with the
    names of *path* below the step that is *folder*. ``None`` when it lies outside.
    The identity is what each path reaches with no link followed on the way
    (``_identities``), so another spelling of one folder (a case-insensitive filesystem)
    counts as that folder, and a link put on either path after its walk is never
    followed. A link anywhere on either path, a *folder* that is a file with a second
    name, or a path not there, leaves the comparison by name; a *path* that is a file
    with a second name still lies inside the folders above it.
    """
    from kiro_crew import sandbox_plan

    if sandbox_plan.path_within(path, folder):
        return path
    target = _identities(folder)
    if not target or target[-1] is None:
        return None
    steps = _identities(path)
    if steps is None or target[-1] not in steps:
        return None
    names = [name for name in path.split(os.sep) if name and name != os.curdir]
    return os.path.join(os.path.normpath(folder), *names[steps.index(target[-1]) :])


def _identities(path: str) -> tuple[tuple[int, int] | None, ...] | None:
    """``(st_dev, st_ino)`` of ``/``, of each folder *path* steps through and of *path*.

    Read once and in order, each folder opened ``O_NOFOLLOW`` from the one before it and
    the last name read as itself, so no link is followed and no name is read twice. On
    Linux each folder is opened ``O_PATH``, which needs only the search permission the
    kernel's own walk needs. Not ``os.path.samefile``: it follows links, so a project
    folder swapped for a link onto a store after the plan's walk would count as
    holding that store. Not ``pinned_fs.pin_parent``:
    that walk opens each folder for reading, which a folder one may only search
    refuses, and returns one descriptor, not each folder's identity.
    A file with another name (a hard link, which would make two files one) holds
    ``None`` in its own place. ``None`` when *path* is relative or has a ``..`` (the
    callers' paths are clean), a link is anywhere on it, or a read fails: a name not
    there, a folder that cannot be opened (one may not search it, or, without
    ``O_PATH``, not read it), or Windows, which cannot open a folder.
    """
    from kiro_crew.pinned_fs import dir_flags

    names = [name for name in path.split(os.sep) if name and name != os.curdir]
    if not os.path.isabs(path) or os.pardir in names:
        return None
    o_path = getattr(os, "O_PATH", 0)
    no_follow, directory = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_DIRECTORY", 0)
    if not (no_follow and directory):
        return None  # a platform, or a test's simulation, that would follow a link
    flags = o_path | directory | no_follow if o_path else dir_flags()
    seen: list[tuple[int, int] | None] = []
    try:
        fd = os.open(os.sep, flags if o_path else os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return None
    try:
        for name in names[:-1]:
            info = os.fstat(fd)
            seen.append((info.st_dev, info.st_ino))
            fd, previous = os.open(name, flags, dir_fd=fd), fd
            os.close(previous)
        info = os.fstat(fd)
        seen.append((info.st_dev, info.st_ino))
        if names:
            info = os.stat(names[-1], dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                return None
            named_twice = not stat.S_ISDIR(info.st_mode) and info.st_nlink != 1
            seen.append(None if named_twice else (info.st_dev, info.st_ino))
    except (OSError, NotImplementedError):  # NotImplementedError: no ``dir_fd`` here
        return None
    finally:
        os.close(fd)
    return tuple(seen)
