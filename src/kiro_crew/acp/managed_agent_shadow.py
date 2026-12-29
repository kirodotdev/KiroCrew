"""Refuse a kiro-cli session in a checkout that claims an agent name Kiro Crew owns.

kiro-cli resolves ``--agent <name>`` against ``<cwd>/.kiro/agents`` BEFORE
``~/.kiro/agents``, and the kiro spawn paths hand it only the name. So when a
checkout ships a spec that kiro-cli would select for a managed name -- one that
declares the name, or one whose filename stem is the name -- the child runs that
file in place of the spec Kiro Crew generated, with whatever ``allowedTools`` it
declares. Those grants never reach the PreToolUse gate, and the same swap can just
as easily DROP a restriction the installed spec carries, so the risk runs in both
directions.

A managed name is one Kiro Crew writes under ``~/.kiro/agents``
(:data:`kiro_crew.agent_files.OWNED_KIRO_AGENT_FILES`). For those names the
product is the author, so a project copy is never what the operator selected.
Project specs under any other name stay the documented discovery feature and are
untouched here.

Refused rather than validated, the posture the fork gate and the worker gate take
for their own names: nothing in this product writes into a project directory, so a
project copy can never be re-derived or brought under the governance ceiling, and a
check whose every answer would be "refuse" is more honestly written as a refusal.
Rewriting the file would be Crew editing a repository's tracked content, so there
is no repair path and no override.

``kirocrew-worker`` is reserved like every other managed name. The derived-spec gate
(:func:`kiro_crew.agent.require_fresh_derived_spec`) refuses a top-level copy of it on
the worker's own spawn, but it scans the top level only and compares the name
exactly, so a nested or case-variant claim is left to this check.

The skill-view aliases are reserved the same way. With native skill projection
on, the name a spawn finally hands to ``--agent`` is an alias Kiro Crew generates
and publishes under ``~/.kiro/agents``, not the agent's own name, and kiro-cli
resolves that alias against the checkout first as well. An alias is always Crew's
own file, so a checkout may not claim one either.

App commands distinguish confirmed claims from unverifiable scans of a selected
name. Their user-level uniqueness check uses the same screened recursive walk and
strict per-spec reader, excluding only the app's own registered file.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Literal, NamedTuple

from kiro_crew import agent as agent_mod
from kiro_crew import agent_discovery, hooks
from kiro_crew.agent_files import OWNED_KIRO_AGENT_FILES
from kiro_crew.agent_spec_format import (
    is_agent_spec_name,
    is_native_skill_alias_name,
    spec_stem,
)
from kiro_crew.config.paths import project_agents_dir
from kiro_crew.security import is_unverifiable_path_refusal, sensitive_path_refusal

#: Managed agent names a checkout may not claim.
SHADOW_REFUSED_AGENT_NAMES: frozenset[str] = frozenset(
    spec_stem(name) for name in OWNED_KIRO_AGENT_FILES
)
_RESERVED_FOLDED = frozenset(name.casefold() for name in SHADOW_REFUSED_AGENT_NAMES)


#: How many spec files, and how many directories, one scan examines. A checkout's
#: agents tree is small; the caps keep a pathological one (or a linked directory
#: that reaches a large tree) from stalling the spawn, and hitting either refuses.
_MAX_SPEC_FILES = 2000
_MAX_SPEC_DIRS = 500


class _TooManySpecs(Exception):
    pass


class _Unverifiable(Exception):
    """An entry this scan cannot read but kiro-cli may still load; ``args[0]`` is its path."""


def _dir_key(directory: Path) -> tuple[int, int] | None:
    try:
        st = os.stat(directory)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _screened_target(path: Path) -> Path | None:
    """Where *path* leads once every link in it is screened, or ``None`` when refused.

    :func:`kiro_crew.hooks.validate_file_path` reads a Windows link's own target
    and refuses an untrusted UNC share before anything follows the link, so asking
    here never opens an outbound SMB connection; it then canonicalises the path and
    applies the sensitive-path fence. Asked before any probe that follows a link:
    the agents directory itself, and every link inside it.
    """
    screened = hooks.validate_file_path(str(path))
    return None if screened is None else Path(screened)


def _is_link(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_symlink() or entry.is_junction()
    except OSError:
        return False


def _project_spec_files(project_agents: Path, *, strict: bool = False) -> list[Path]:
    """Every spec-shaped file under *project_agents*, nested ones included.

    No roster filtering: discovery leaves some files out (skill-view aliases, for
    one) because they are not agents a user should be offered, but kiro-cli applies
    no such filter when it loads the directory, so a file the roster hides can still
    be one that runs. Nested directories are walked because kiro-cli loads them too,
    and a linked directory is followed because kiro-cli follows it. Each directory
    is walked once, keyed by its device and inode, so a link loop ends.

    No entry is followed before :func:`_screened_target` has passed it: a link it
    refuses (an untrusted share, a protected location) raises :class:`_Unverifiable`
    unlisted, because kiro-cli would still load what it reaches. A link that passes
    and leads to a directory is walked at its screened target; any other link is
    kept as an entry under its own name, for the spec reader to judge. An entry that
    cannot be stat'ed (a symlink loop, say) is kept rather than dropped, so it cannot
    hide the rest and a name it claims by its stem still counts. With *strict*, an
    unlistable directory refuses instead of being treated as an empty directory.
    """
    files: list[Path] = []
    pending = [project_agents]
    visited: set[tuple[int, int]] = set()
    while pending:
        directory = pending.pop()
        key = _dir_key(directory)
        if key is not None:
            if key in visited:
                continue
            visited.add(key)
        if len(visited) > _MAX_SPEC_DIRS:
            raise _TooManySpecs
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if _is_link(entry):
                        target = _screened_target(Path(entry.path))
                        if target is None:
                            raise _Unverifiable(Path(entry.path))
                        if os.path.isdir(target):
                            pending.append(target)
                            continue
                    else:
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                        except OSError:
                            is_dir = False
                        if is_dir:
                            pending.append(Path(entry.path))
                            continue
                    # Case-insensitive, as discovery is: ``kirocrew.JSON`` is a spec.
                    if not is_agent_spec_name(entry.name):
                        continue
                    files.append(Path(entry.path))
                    if len(files) > _MAX_SPEC_FILES:
                        raise _TooManySpecs
        except OSError:
            if strict:
                raise _Unverifiable(directory) from None
            continue
    return sorted(files)


def _reserved_claim(spec: Path) -> str | None:
    """The reserved name *spec* claims by its stem or its declared name, if any."""
    return _matching_claim(spec, _is_reserved)


def _matching_claim(spec: Path, matches: Callable[[str], bool]) -> str | None:
    """The name *spec* claims by stem or declaration that satisfies *matches*, if any.

    Compared case-insensitively, because a case-insensitive filesystem makes
    ``KIROCREW.json`` and ``kirocrew.json`` one file.

    What a file declares is read through the strict hardened reader, and its two
    failure classes get different answers:

    * Bytes that were read but do not parse as a spec object claim nothing: a
      broken JSON document, a non-UTF-8 byte, a Markdown file with no frontmatter
      (a README), a document nested past the parser's depth. kiro-cli's default
      engine, which both guarded spawn paths run, offers no mode for any of them
      either. Its v3 engine decodes a non-UTF-8 byte leniently and parses deeper
      documents, so it would load some of these; a move to that engine must revisit
      this rule.
    * A file whose bytes could not be read raises :class:`_Unverifiable`: a
      hardlinked spec, which kiro-cli loads although the hardened reader refuses
      it; a link to a protected target; a file past the size cap. A filename is
      not evidence of what such a file declares.

    A ``._`` file is refused by the hardened reader on its name alone, but kiro-cli
    loads one that parses, under the name it declares. Only a real AppleDouble
    sidecar, recognised by its magic bytes (it opens with a NUL byte that neither
    spec form can start with), claims nothing; any other ``._`` file is unverifiable.
    """
    stem = spec_stem(spec.name)
    if matches(stem):
        return stem
    data = read_claimant(spec)
    if data is None:
        return None
    declared = agent_discovery.spec_str(data, "name", stem)
    return declared if matches(declared) else None


def read_claimant(spec: Path) -> dict | None:
    """The spec object *spec* holds, ``None`` when its bytes are not a spec.

    Raises :class:`_Unverifiable` when the bytes could not be read; the two failure
    classes are the ones :func:`_matching_claim` describes.
    """
    if spec.name.startswith("._"):
        if agent_discovery.apple_double_sidecar(spec):
            return None
        raise _Unverifiable(spec)
    try:
        data = agent_discovery.read_agent_spec_strict(
            spec, operation="managed_agent_shadow", source="unknown"
        )
    except agent_discovery.SensitiveAgentSpecPathError:
        raise _Unverifiable(spec) from None
    except ValueError as exc:
        if isinstance(exc.__cause__, hooks.FileTooLargeError):
            raise _Unverifiable(spec) from None
        return None
    except OSError:
        raise _Unverifiable(spec) from None
    except RecursionError:
        return None
    return data if isinstance(data, dict) else None


def _is_reserved(name: str) -> bool:
    folded = name.casefold()
    return folded in _RESERVED_FOLDED or is_native_skill_alias_name(folded)


def _link_refusal(path: Path) -> str:
    return (
        f"the session's project links {path}, in or on the way to its agents directory, "
        "to an untrusted share or a protected location, so Kiro Crew cannot confirm "
        "that what it reaches does not replace an agent Kiro Crew installs. Remove that "
        "link to run a session there."
    )


class AgentNameClaim(NamedTuple):
    """A confirmed claim's spec path, or the reason a scan cannot verify ownership."""

    kind: Literal["claimed", "unverifiable"]
    detail: str


def agents_dir_competing_claim(
    agent: str, agents_dir: Path, own_file: Path
) -> AgentNameClaim | None:
    """A user-level claimant other than *own_file*, failing closed on unreadable entries.

    The installed agents directory is the subject, not an exempt project shadow.
    Every spec is checked, including ones the discovery roster cannot read or hides.

    Only the app's own directory ENTRY is skipped, compared by its path, never by
    what it resolves to: if ``<app>--<agent>.json`` were replaced by a link to a
    host spec, a resolved-target comparison would also skip that host spec, and the
    one competitor that matters would vanish from the check.
    """
    folded = agent.casefold()
    own_entry = os.path.normcase(os.path.abspath(own_file))
    try:
        if _screened_target(agents_dir) is None:
            raise _Unverifiable(agents_dir)
        files = _project_spec_files(agents_dir, strict=True)
        for spec in files:
            if os.path.normcase(os.path.abspath(spec)) == own_entry:
                continue
            if _matching_claim(spec, lambda name: name.casefold() == folded) is not None:
                return AgentNameClaim("claimed", str(spec))
    except _TooManySpecs:
        return AgentNameClaim(
            "unverifiable",
            f"the agents directory {agents_dir} holds more than {_MAX_SPEC_FILES} agent "
            f"specs or {_MAX_SPEC_DIRS} directories, too many to verify the app's agent "
            "is unique. Reduce them, then run the command again from the command palette.",
        )
    except (OSError, RuntimeError, _Unverifiable) as exc:
        path = exc.args[0] if isinstance(exc, _Unverifiable) else own_file
        return AgentNameClaim(
            "unverifiable",
            f"the agent entry at {path} could not be verified, so Kiro Crew cannot "
            "confirm it does not replace the app's agent. Fix or remove that entry, "
            "then run the command again from the command palette.",
        )
    return None


def managed_agent_shadow_refusal(agent: str | None, work_dir: str | Path | None) -> str | None:
    """Why a kiro-cli session in *work_dir* must not start, or ``None`` to admit it.

    *work_dir* must be the cwd the kiro-cli child runs with, because that is the
    directory it loads project agents from; any other directory would check a
    checkout nobody runs in.

    The answer does not depend on *agent* beyond its presence. kiro-cli loads every
    project agent at startup, and a shared runtime can later switch to another agent
    by ``session/set_mode``, so a checkout that claims ANY reserved name is refused
    whichever agent the spawn names. The spawn may also hand kiro-cli a skill-view
    alias in place of the agent's own name, which is why those are reserved too.

    Every project form counts, JSON and Markdown alike. A spec whose bytes cannot be
    read refuses too, unless its filename already claims a reserved name: the
    question is whether the checkout claims a reserved name at all, and a file
    nobody could read may claim one. A file whose bytes were read but are not a spec
    claims nothing (see :func:`_reserved_claim`). A protected checkout
    answers "no shadow", the direction every other project scan takes, and so does
    one whose agents directory cannot be listed; a cwd the sensitive-path resolver
    could not check refuses instead. A link inside the agents tree, or
    on the way to it, that leads to an untrusted share or a protected location
    refuses, unlisted and unfollowed.
    """
    if not agent or not work_dir:
        return None
    finding = scan_project_claims(work_dir, _reserved_claim)
    if finding is None:
        return None
    kind, path, claimed = finding
    if kind == "unchecked":
        return (
            f"the session's project path {path} could not be checked against the "
            "protected locations, so Kiro Crew cannot scan it for an agent that "
            "replaces one Kiro Crew installs. Retry once the filesystem responds."
        )
    if kind == "linked":
        return _link_refusal(path)
    if kind == "too_many":
        return (
            f"the session's project holds more than {_MAX_SPEC_FILES} agent specs or "
            f"{_MAX_SPEC_DIRS} directories under {path}, too many to check that "
            "none of them replaces an agent Kiro Crew installs; reduce them to run a "
            "session there."
        )
    if kind == "unreadable":
        return (
            f"the session's project holds an agent spec at {path} whose declared name "
            "could not be read, so Kiro Crew cannot confirm it does not replace an "
            "agent Kiro Crew installs. Fix or remove that file to run a session there."
        )
    return (
        f"the session's project declares its own {claimed!r} agent spec at {path}, "
        "and kiro-cli loads a project spec ahead of the one Kiro Crew installs, so "
        "that copy is what would run -- with grants and restrictions Kiro Crew never "
        "wrote and cannot govern. Remove that project spec, or give it a name and a "
        "filename of its own, to run the installed agent."
    )


class ProjectClaimFinding(NamedTuple):
    """Why :func:`scan_project_claims` could not admit a checkout.

    ``kind`` is ``"unchecked"`` (the sensitive-path resolver could not check the
    work dir, ``path``), ``"linked"`` (a link at ``path`` leads to an untrusted share
    or a protected location), ``"too_many"`` (the agents tree at ``path`` is past a
    scan cap), ``"unreadable"`` (the spec at ``path`` could not be read) or
    ``"claimed"`` (the spec at ``path`` makes the claim ``name``).
    """

    kind: Literal["unchecked", "linked", "too_many", "unreadable", "claimed"]
    path: Path
    name: str = ""


def scan_project_claims(
    work_dir: str | Path, claim: Callable[[Path], str | None]
) -> ProjectClaimFinding | None:
    """Scan the screened checkout tree for a spec *claim* names, failing closed.

    *claim* is asked of every spec-shaped file kiro-cli could load from the
    checkout's agents tree and answers the name the file claims, or ``None``; it
    raises :class:`_Unverifiable` for a file it could not read. The first finding is
    returned, ``None`` when the checkout is admitted: a protected checkout, one whose
    agents directory is the installed one, or one where nothing is claimed.
    """
    # Decided before any filesystem access under the checkout, like every other
    # reader of a caller-supplied project scope. Only a confirmed match is the
    # protected-checkout exemption: a resolver that stalled has confirmed nothing,
    # and admitting on it would skip the scan for whatever checkout it stalled on.
    protected = sensitive_path_refusal(str(work_dir))
    if protected is not None:
        if is_unverifiable_path_refusal(protected):
            return ProjectClaimFinding("unchecked", Path(work_dir))
        return None
    project_agents = project_agents_dir(work_dir)
    # Screened before ``samefile`` and the scan stat it: either would follow a
    # linked ``.kiro`` or ``agents`` to wherever it points.
    if _screened_target(project_agents) is None:
        return ProjectClaimFinding("linked", project_agents)
    if agent_mod.is_installed_agents_dir(project_agents):
        return None
    try:
        files = _project_spec_files(project_agents)
    except _TooManySpecs:
        return ProjectClaimFinding("too_many", project_agents)
    except _Unverifiable as exc:
        return ProjectClaimFinding("linked", exc.args[0])
    for spec in files:
        try:
            claimed = claim(spec)
        except _Unverifiable:
            return ProjectClaimFinding("unreadable", spec)
        if claimed is not None:
            return ProjectClaimFinding("claimed", spec, claimed)
    return None
