"""The home-directory target sets the path gates compare a resolved path against.

Every sensitive declaration is resolved under ``$HOME`` and under the roots the
environment overrides (``_OVERRIDE_ROOT_ENVS``, plus each adapter's declared credential
home) through the bounded resolver, built once per root key and cached for a time scaled
to what the build cost. The gates' matchers in ``kiro_crew.security.paths`` ask
``_home_dir_targets`` for a set and the candidate spellings of a path, and a stalled
rebuild raises rather than serving targets anchored on stale roots. A change to how
declared paths become concrete targets goes here.

``kiro_crew.security.paths`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the declarations
in ``paths_lists``, the resolver in ``paths_resolver``, the WSL Windows profiles in
``paths_wsl_profiles`` and each app-row listing's state in ``paths_app_rows``, all below
it.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from sys import platform as _running_platform
from typing import NamedTuple

from kiro_crew import identity_stores
from kiro_crew.agent_sdk import host_auth, native_allow_stores

from .paths_app_rows import _AppRowsListing, _Listed
from .paths_lists import (
    _APPDATA_ANCHORED_LEAVES,
    _CREW_HOME_PREFIXES,
    _GIT_HOME_LEAVES,
    _KAS_KEYS_DIR,
    _KEYSTONE_ARTIFACT_PARENTS,
    _KIRO_CLI_WRITE_TIER_LEAVES,
    _MCP_REGISTRY_ROWS,
    _POLICY_FILE_ENVS,
    _PROFILE_FOLDER_LEAVES,
    _PROFILE_FOLDER_ONLY_ENVS,
    _SENSITIVE_HOME_DIRS,
    _WRITE_PROTECTED_HOME_PATHS,
    _leaf_segments,
)
from .paths_resolver import (
    _PATH_RESOLVE_REBUILD_TIMEOUT_SECS,
    PathResolutionStalled,
    StallCause,
    StallStage,
    _expanded_env_root,
    _expanded_spellings,
    _fold_same_file_alias,
    _fold_unc_namespace,
    _fold_windows_alias,
    _git_home_root,
    _held_off_drive,
    _keeps_short_name,
    _lexical_root,
    _non_folders,
    _on_drive_of,
    _outside_bounded_call,
    _qualified_env_root,
    _realpaths_of_files_in_folders,
    _realpaths_or_none,
    _resolved_forms_bounded,
    _resolved_spellings_inline,
    _run_resolution_bounded,
    _running_event_loop,
    _spelling_joins,
    _stall_prefix,
    _trim_windows_name_ends,
    gate_expands_spelling,
    path_resolve_executor,
)
from .paths_wsl_profiles import (
    _ANY_PROFILE,
    _Anchors,
    _Profiles,
    _wsl_drive_targets,
    _wsl_windows_profiles,
)

logger = logging.getLogger("kiro_crew.security.paths")

#: The one spelling the running gate call's caller resolved itself, or ``None``.
#: Set only by :func:`caller_canonicalised`, for the length of its block.
_caller_canonical: ContextVar[str | None] = ContextVar("_caller_canonical", default=None)

#: Whether a pre-resolved gate call resolves an expanded spelling of its path inline.
#: :func:`~kiro_crew.security.paths.is_sensitive_resolved_path` clears it for the callers
#: that must follow no link (their match stays lexical).
_resolve_expanded_inline: ContextVar[bool] = ContextVar("_resolve_expanded_inline", default=True)

#: macOS volumes (APFS, HFS+) open a name in either Unicode form, composed or decomposed,
#: so names are compared in one form there (:func:`_match_fold`); ext4 and NTFS keep
#: the two forms apart.
_NAMES_OPEN_IN_EITHER_UNICODE_FORM = _running_platform == "darwin"


@contextmanager
def caller_canonicalised(resolved: str) -> Iterator[None]:
    """Mark *resolved* as the caller's own ``realpath`` output for the gates in this block.

    Inside the block, a gate asked about exactly *resolved* (the same string, which
    expanding ``~`` and variables leaves as it is) matches it as given instead of resolving
    it again on the ``mc-pathres`` pool: the child would return ``realpath`` and
    ``Path.resolve`` of a path with no link left to follow, which is that path. Every other
    path a gate is asked about inside the block is resolved as usual, and the anchors as
    that gate always resolves them, so on the bounded gate an anchor stall still refuses.
    The marked spelling is never sent, so the refusals that guard sending a candidate do not
    apply to it; the anchor request each bounded decision sends still meets them, so a spent
    wait allowance or judgment budget, or a saturated pool, still refuses the read.

    *resolved* MUST come from a strict ``os.path.realpath`` that completed (or the kernel's
    path for an open descriptor) on this thread, as the read floor's is before the open: a
    non-strict one can stop at a link loop with a link left in what it returns. Marking a
    spelling that was never resolved lets a link in it pass unfollowed. A relative string
    is never honoured, as ``realpath`` does not return one, nor on WSL a short-named one.
    """
    token = _caller_canonical.set(resolved if os.path.isabs(resolved) else None)
    try:
        yield
    finally:
        _caller_canonical.reset(token)


def _candidate_forms(
    path_str: str, base_dir: str | None = None, *, pre_resolved: bool = False
) -> set[str]:
    """Expand *path_str* into every candidate form the sensitive-path gates match.

    Symlink-resolved forms defeat a link bypass; the lexical forms are the
    fail-safe fallback when resolution cannot complete (over-matching a
    sensitive-looking path is the safe direction). ``base_dir`` anchors a
    relative input against the caller's known working directory. Shared by
    :func:`_path_in_home_dirs` (is the path INSIDE a protected location?) and
    :func:`path_contains_sensitive` (does the path CONTAIN one?) so the
    symlink/anchoring hardening cannot drift between the two directions.

    *pre_resolved* says the caller ALREADY holds the canonical spelling -- the
    output of ``os.path.realpath`` computed on its own thread -- so no
    resolution is submitted to the ``mc-pathres`` pool: the candidates are the
    input and its ``normpath``, which is exactly what :func:`_resolved_spellings`
    returns for a path that has no link left to follow. Reserved for
    :func:`is_sensitive_resolved_path`; see there for why a caller may claim it.
    The spelling a :func:`caller_canonicalised` block marks gets the same
    treatment, with the anchors still resolved by the calling gate.
    """
    spellings = _expanded_spellings(path_str)
    if not pre_resolved:  # a marked spelling is canonical, unless expanded or WSL short-named
        pre_resolved = not gate_expands_spelling(path_str) and path_str == _caller_canonical.get()
        pre_resolved = pre_resolved and not _keeps_short_name(path_str)
    candidates: set[str] = set()
    for raw in spellings:
        # The caller's realpath stands in only for the spelling it resolved: an expansion ($VAR, ~)
        # or a WSL short name is resolved again here, on the calling thread (off the event loop),
        # unless the caller must follow no link, which keeps the lexical match.
        again = raw != path_str or _keeps_short_name(raw)
        expanded_here = pre_resolved and again and _resolve_expanded_inline.get()
        candidates |= _spelling_forms(
            raw, base_dir, pre_resolved=pre_resolved, resolve_inline=expanded_here
        )
    return candidates


def _spelling_forms(
    raw: str, base_dir: str | None, *, pre_resolved: bool, resolve_inline: bool = False
) -> set[str]:
    """The candidate forms of one expanded spelling (see :func:`_candidate_forms`)."""
    # Fold before resolving (a ``\\?\`` spelling would skip resolution as UNC-shaped);
    # the raw spelling stays a lexical candidate, so folding only adds candidates.
    # The namespace-only fold ``unfolded`` stays a candidate too (see _spelling_joins).
    # Anchor a relative input against the supplied workspace dir so it resolves
    # to the real file rather than the gateway's CWD.  Absolutize base_dir
    # itself first — if a caller passes a relative base_dir, os.path.join would
    # re-anchor against the process CWD (the very thing the parameter exists to
    # avoid), giving zero protection when CWD is unrelated to the workspace.
    expanded, unfolded = _spelling_joins(raw, base_dir)

    # Build the candidate forms.  Symlink-resolved forms defeat a link bypass;
    # the lexical forms are the fail-safe fallback when resolution FAILS
    # (over-matching a sensitive-looking path is the safe direction).
    # Resolution is BOUNDED -- see _resolved_forms_bounded: an unbounded lstat on
    # a stalled automount would wedge the event loop from inside on_tool_call.
    # A resolution that does not COMPLETE raises PathResolutionStalled through
    # here, and every gate turns that into a refusal: no lexical-only matching
    # of a path whose canonical form is unknown.
    candidates: set[str] = set()
    for form in dict.fromkeys((expanded, unfolded)):
        if resolve_inline:
            candidates |= _resolved_spellings_inline(form, long_names=True)
        elif not pre_resolved:
            candidates |= _resolved_forms_bounded(form, long_names=True)
    candidates.update((os.path.normpath(expanded), expanded, os.path.normpath(unfolded), unfolded))
    if raw != expanded:
        candidates.update((os.path.normpath(raw), raw))
    # Fold again (a loopback-share CWD or base_dir shows only here), then UNC namespaces; trim.
    candidates.update([_fold_windows_alias(form) for form in candidates])
    candidates.update([_fold_unc_namespace(form) for form in candidates])
    trims = [_trim_windows_name_ends(f, loopback=lb) for f in candidates for lb in (True, False)]
    candidates.update(trims)
    return candidates


def _match_fold(path: str) -> str:
    """*path* as a candidate and a protected row are compared: case-folded and, where a
    name opens in either Unicode form, in one canonical form as well (Unicode's canonical
    caseless match, NFD of the fold of NFD). Each side is folded from its own spelling:
    folding an already folded name can order its combining marks differently."""
    if _NAMES_OPEN_IN_EITHER_UNICODE_FORM and not path.isascii():
        return unicodedata.normalize("NFD", unicodedata.normalize("NFD", path).casefold())
    return path.casefold()


class _BuiltTargets(set[str]):
    """The target set, plus whether building it traversed a symlink.

    A plain ``set`` wherever it is consumed -- membership, iteration, equality
    and the casefold contract are all unchanged -- carrying one extra fact that
    only the CACHE needs and no matcher does: did any path this build actually
    RESOLVED come back spelled differently from the path it was asked about.

    WHICH paths those are is the entire scope of the flag, so they are named here
    rather than left to be read as "every target". The build resolves six classes of path and
    no others: ``$HOME``, ``KIROCREW_OS_HOME``, every entry of the CALLER'S ``home_dirs`` list
    anchored under ``$HOME`` and, for a floor or artifact-parent entry, each Windows profile, each
    such entry that carries a crew prefix, re-anchored under ``KIROCREW_HOME``, each path in
    ``_KIRO_CLI_WRITE_TIER_LEAVES`` -- the agents dir, the MCP registry leaf, the
    permission rule files, the crewmate folder and its state files -- and KAS's
    key store (``_KAS_KEYS_DIR``), re-anchored under ``KIRO_HOME``, and each
    harness credential leaf or POSIX identity-store directory re-anchored under
    its own home override. Every other member of the set -- the
    copies re-anchored under the logical home, the home's realpath and
    ``KIROCREW_OS_HOME`` -- comes from ``_anchor`` or ``_anchor_both_separators``,
    neither of which touches the filesystem, so those copies cannot report a
    traversal at all.

    A symlinked dotfile under ``$HOME`` sets this flag whenever it is a protected
    entry or sits on the path to one, so a dotfile-managed home is a case to look
    for, and the commonest one. The trigger is the union this build resolves: a
    ``home_dirs`` entry under ``$HOME`` or a Windows profile (a linked ``~/.ssh``,
    ``~/.aws`` or ``~/.kiro`` pins every tier whose list carries an entry under it),
    a crew-prefixed entry of the caller's ``home_dirs`` under ``KIROCREW_HOME``, a
    kiro-cli path under ``KIRO_HOME``, or a DECLARED credential leaf under whichever
    harness variable relocates it. So a symlinked ``sessions`` or ``models`` leaf
    under a ``KIROCREW_HOME`` that sits below ``$HOME`` pins the write tier, and a
    symlinked ``goose`` directory pins the tier handed that leaf whether it sits
    under ``~/.config`` or under whatever ``XDG_CONFIG_HOME`` resolves to, because
    the leaf is resolved under each root. What CANNOT set it is a dotfile that is
    neither a protected entry nor on the path to one: no build resolves it. The
    roots themselves cannot either: ``_resolve_root_anchors`` canonicalises every
    root first, so the symlink has to sit BELOW the resolved root -- which is why
    relocating the exported config root alone does not trip it while a symlinked
    ``goose`` directory under it does. Nor can a WSL Windows profile that is a link: the
    listing resolves it with the roots, and it keys the set as they do.

    The LEAF-BEARING override roots are ``KIROCREW_HOME``, ``KIRO_HOME``, and every
    variable in ``host_auth.home_override_env_vars()``. That table is the
    enumeration; naming the variables or their count here would be a second place
    to forget the next harness, which is the documentation defect this docstring
    exists to remove. ``_OVERRIDE_ROOT_ENVS`` carries one more root,
    ``KIROCREW_OS_HOME``, which is resolved as a root but bears no leaf class of
    its own -- its entries are joined lexically by ``_anchor_both_separators``.

    The crew-prefix class is the caller's list, not a fixed set of leaves. The
    crew-prefix arm loops over the ``home_dirs`` it was handed and resolves every
    entry carrying a prefix, and the three callers hand it three different lists:
    the read gate passes ``_SENSITIVE_HOME_DIRS``, ``is_sensitive_write_path``
    passes ``_SENSITIVE_HOME_DIRS + _WRITE_PROTECTED_HOME_PATHS``, and
    ``_is_keystone_publish_artifact`` passes ``_KEYSTONE_ARTIFACT_PARENTS``. So no
    one class of leaf describes the resolved population: on the write tier a
    symlinked write-protected crew leaf that holds no secret sets the flag too,
    and the three builds can disagree about it on one host.

    That fact is what bounds the deeper-leaf staleness the target cache always
    carried. A resolved path that comes back different came through a symlink at
    or below a resolved root, and THAT is the entry a repoint can move out from
    under a cached set. When nothing resolved differently there is no
    resolution-derived entry to go stale, so the long adaptive expiry is safe;
    when one did, the expiry is pinned to the floor. See :func:`_home_targets_ttl`.

    The roots cannot trip it. Every root reaching the builder is already
    canonical (:func:`_resolve_root_anchors` resolved them), so re-resolving one
    returns the same string -- which matters on a host where ``$HOME`` is itself
    a symlink, because flagging that would pin the floor on every cloud desktop
    and the adaptive expiry would never apply anywhere.

    Carried as an ATTRIBUTE rather than a second return value because
    ``_home_dir_targets_uncached`` has several callers and three test doubles. A
    widened signature would break each of them, whereas a double that returns a
    plain ``set`` simply lacks the attribute and reads as the class default
    below -- ``True``, the fail-safe answer, which selects the floor.
    """

    #: Fail-safe: an unknown build is treated as having traversed a symlink, so a
    #: caller that cannot prove otherwise gets the short expiry.
    resolution_differed: bool = True
    #: :func:`_target_ancestors` of this set, computed on first use. The set is never
    #: mutated after the build, so the answer is that of the cached set for its life.
    ancestors: frozenset[str] | None = None


def _target_ancestors(targets: set[str]) -> frozenset[str]:
    """Every ``t[:i]`` with ``t[i] == os.sep``, for each target *t*.

    A directory *d* contains a target, in :func:`path_contains_sensitive`'s sense
    (``t.startswith(d + os.sep)``), exactly when *d* is in this set, so that gate
    looks a candidate up here instead of scanning every target. Kept on a built
    set so it is paid once per build; a plain ``set`` (a test double) pays it per
    call, which only costs time.
    """
    cached = getattr(targets, "ancestors", None)
    if cached is not None:
        return cached
    found: set[str] = set()
    for target in targets:
        i = target.find(os.sep)
        while i != -1:
            found.add(target[:i])
            i = target.find(os.sep, i + 1)
    ancestors = frozenset(found)
    if isinstance(targets, _BuiltTargets):
        targets.ancestors = ancestors
    return ancestors


def _has_target_ancestor(cand_cf: str, targets: set[str]) -> bool:
    """True when *cand_cf* is a target or lies under one.

    The same answer as ``any(cand_cf == t or cand_cf.startswith(t + os.sep) for t
    in targets)``: ``cand_cf.startswith(t + os.sep)`` holds exactly when *t* is
    ``cand_cf[:i]`` for an *i* with ``cand_cf[i] == os.sep``, so the candidate's own
    ancestors are looked up instead. The cost follows the path's depth, not the
    number of targets.
    """
    if cand_cf in targets:
        return True
    i = cand_cf.find(os.sep)
    while i != -1:
        if cand_cf[:i] in targets:
            return True
        i = cand_cf.find(os.sep, i + 1)
    return False


def _home_dir_targets_uncached(
    home_dirs: list[str],
    roots: _ResolvedRoots | None = None,
) -> set[str]:
    """Anchor the ``$HOME``-relative *home_dirs* entries into absolute, casefolded
    on-disk targets.

    Every per-anchor resolved form comes from :func:`_realpaths_or_none`, looked
    up at call time so a test can stand in a recording or wedged resolver at
    module level.  It touches the filesystem, so in production this function
    runs under the bounded core via :func:`_home_dir_targets` (see there
    for why); only direct callers and tests run it inline.

    Two passes over the same anchoring logic (:func:`_anchor_targets`) so the
    per-leaf ``realpath`` calls -- one per entry plus the override re-anchors, a
    few hundred -- travel as ONE child round trip instead of one
    each: the first pass runs with no answers and only records which paths it asks
    for (every anchor derives from *roots* and *home_dirs*, never from an earlier
    answer, so the set is complete), then the batch is resolved and the second pass
    builds the real set from it.

    *roots* optionally supplies the already-resolved :class:`_ResolvedRoots`
    already resolved by the caller. The TTL cache in :func:`_home_dir_targets` MUST pass
    it: resolving the roots here as well would read the filesystem a second
    time, and a root symlink repointed between the two reads would file this
    set under a key naming the OTHER root — caching one root's targets against
    another root's key, which fails OPEN. ``None`` (direct callers and tests)
    resolves them here as before.

    Anchors against BOTH the logical home and its realpath.  On macOS the
    per-user temp/home prefix can itself be reached via OS symlinks (``/var`` →
    ``/private/var``); folding both roots in means a resolved candidate under
    either spelling is still matched.

    ``home_dirs`` entries are authored with POSIX "/" separators, and some are
    multi-segment now (e.g. ".kiro/crew/security_policy.json"). Split on "/"
    and re-join with ``os.path.join`` so the target uses the running OS's
    separator — otherwise on Windows the target keeps a literal "/" in the
    leaf while the candidate forms (realpath/normpath) are all-backslash, they
    never compare equal, and the keystone would silently stop gating its own
    secrets. On POSIX a single-segment entry splits to a 1-element list, so
    this is a no-op there.
    """
    resolved = roots if roots is not None else _resolved_root_key()
    wanted: dict[str, str | None] = {}
    # Both passes spell the same paths, so the second reads the first's joins.
    spelled: dict[tuple[str, str], str] = {}
    _anchor_targets(home_dirs, resolved, wanted, spelled)
    answers = dict(zip(wanted, _realpaths_or_none(list(wanted))))
    return _anchor_targets(home_dirs, resolved, answers, spelled)


def _anchor_targets(
    home_dirs: list[str],
    resolved: _ResolvedRoots,
    resolved_paths: dict[str, str | None],
    spelled: dict[tuple[str, str], str] | None = None,
) -> set[str]:
    """One pass of :func:`_home_dir_targets_uncached`, reading answers from *resolved_paths*.

    A path not in the dict is recorded there as unresolved, which is how the first
    pass enumerates what the second pass needs resolved.

    *spelled* holds each ``(root, entry)`` this BUILD has already joined into a path, so
    the same spelling is joined once across both passes. It is lexical only -- no answer
    from the filesystem is kept in it -- and it never outlives the build.
    """
    if spelled is None:
        spelled = {}
    listed = frozenset(home_dirs)

    def _spelled_under(root: str, d: str) -> str:
        """*d* under *root*, spelled with the running OS's separator."""
        key = (root, d)
        path = spelled.get(key)
        if path is None:
            path = spelled[key] = os.path.join(root, *_leaf_segments(d))
        return path

    # Both supported Crew home prefixes map to the same override leaves.
    # Resolve each identical spelling once within this build; never carry these
    # answers across builds or cache keys, so root and leaf freshness is unchanged.
    def resolve_target(path: str) -> str | None:
        return resolved_paths.setdefault(path, None)

    home = resolved.home
    crew_home = resolved.crew_home
    kiro_home_override = resolved.kiro_home
    logical_home = resolved.logical_home
    os_home = resolved.os_home

    def _anchor(root: str, d: str) -> str:
        return _match_fold(_spelled_under(root, d))

    def _anchor_both_separators(root: str, d: str) -> set[str]:
        """*d* under *root*, spelled with BOTH separators.

        ``_anchor`` joins with the RUNNING OS's separator, which is right for a
        candidate that reached the matcher as a native path. It is not enough for
        a pod root: this anchors a root that arrives from an ENV VARIABLE rather
        than from ``Path.home()``, so the operator's own spelling reaches the set
        and a Windows pod home would otherwise be all-backslash while a candidate
        normalised to forward slashes never compared equal -- the gate silently
        stops covering its own targets on that platform.

        Emitting both spellings is strictly WIDENING -- no target is removed, and a
        path is fenced under either spelling on either platform -- which is the
        right direction for a gate whose documented stance is that a *maybe*
        answers yes. Cheaper and more honest than teaching every candidate path to
        re-derive the separator it should have used.
        """
        parts = _leaf_segments(d)
        return {
            _match_fold(os.path.join(root, *parts)),
            _match_fold("/".join([root.rstrip("/\\"), *parts])),
            _match_fold("\\".join([root.rstrip("/\\"), *parts])),
        }

    sensitive_targets: set[str] = {_anchor(home, d) for d in home_dirs}
    # ``KIROCREW_OS_HOME`` is an ALTERNATE ``$HOME`` (see _resolved_root_key):
    # a pod-spawned kiro-cli child runs with it as its literal HOME, so its
    # credential store and the pod-minted OAuth grants live under this root. Every
    # entry re-anchors here -- the variable relocates the whole home, not just
    # ``.aws`` -- so a secret cannot be moved out from under its own gate.
    #
    # Resolved through ``_realpath_or_none`` for the same reason ``home`` is: it
    # touches the filesystem (and opens the directory on Windows), which is why the
    # whole rebuild runs off the loop, and ``None`` degrades to the lexical anchors
    # already added above rather than raising.
    if os_home:
        for d in home_dirs:
            sensitive_targets |= _anchor_both_separators(os_home, d)
        os_home_real = resolve_target(os_home) or os_home
        if os_home_real.casefold() != os_home.casefold():
            for d in home_dirs:
                sensitive_targets |= _anchor_both_separators(os_home_real, d)
    # ``home`` arrives RESOLVED from the cache key, so this is normally a no-op;
    # it still opens the directory on Windows, which is why the whole rebuild
    # runs off the loop.  None degrades to the lexical anchors already in the set.
    home_real = resolve_target(home) or home
    if home_real.casefold() != home.casefold():
        sensitive_targets |= {_anchor(home_real, d) for d in home_dirs}
    # ``home`` arrives RESOLVED (the cache is keyed on the resolved roots), so
    # the realpath above is normally a no-op and the LOGICAL spelling of a
    # symlinked ``$HOME`` was never anchored -- a gap masked as long as every
    # candidate was itself resolved.  Candidate resolution is now bounded and
    # degrades to the lexical spelling, so anchor the logical home explicitly:
    # ``~/.ssh/id_rsa`` spelled through ``/home/x`` must match even when
    # ``/home/x -> /local/home/x`` could not be followed in time.
    if logical_home.casefold() != home.casefold():
        sensitive_targets |= {_anchor(logical_home, d) for d in home_dirs}
    # Git for Windows' home: Git's own credential leaves under each spelling, plus
    # their resolved forms, which the roots carry (:func:`_git_home_anchored`), so
    # this build never touches Git's home and a stall there never charges ``$HOME``.
    for git_home in resolved.git_home:
        sensitive_targets |= {_anchor(git_home, d) for d in _GIT_HOME_LEAVES if d in listed}
    sensitive_targets |= {real.casefold() for d, real in resolved.git_home_leaves if d in listed}
    # Each WSL Windows profile is one more home for the floor entries and the publish-artifact
    # parents (not a write-only row): each is anchored there and resolved, as under ``$HOME``.
    # A profile that is a link is resolved under the folder the listing resolved it to.
    anchored = [d for d in _SENSITIVE_HOME_DIRS + _KEYSTONE_ARTIFACT_PARENTS if d in listed]
    profiles, drives, fenced = resolved.wsl_profiles if anchored else ((), (), ())
    for p, real in profiles:
        for d in anchored:
            full, under = _spelled_under(p, d), _spelled_under(real, d)
            sensitive_targets |= {_match_fold(full), _match_fold(resolve_target(under) or under)}
    # Every other drive's, from the answer of its own listing job, and each fenced users folder.
    drive_targets, drive_differed = _wsl_drive_targets(drives, fenced, anchored)
    sensitive_targets |= drive_targets
    # When KIROCREW_HOME points to a non-default path, the keystone secrets
    # (token_signing.key, refresh_chains.json, .local_secret, sel_hmac.key,
    # security_policy.json etc.) live directly under it — NOT under either of
    # the default crew home prefixes (~/.kiro/crew, ~/.kirocrew). Without this
    # expansion any "<crew-prefix>/X" entry in the home_dirs list would miss
    # the real file location, letting the agent read/write its own signing key
    # or governance ceiling via the custom KIROCREW_HOME. Strip whichever crew
    # prefix an entry carries and re-anchor the leaf under the env-override
    # root ADDITIONALLY (the ~/-rooted default forms stay, so every location is
    # always covered).
    if crew_home:
        kiro_home = crew_home
        for d in home_dirs:
            for _prefix in _CREW_HOME_PREFIXES:
                # Compare with POSIX separators (home_dirs entries are authored
                # that way) so this matches regardless of the running os.sep.
                if d == _prefix or d.startswith(_prefix + "/"):
                    leaf = d[len(_prefix) :].lstrip("/")
                    full = _spelled_under(kiro_home, leaf) if leaf else kiro_home
                    sensitive_targets.add(_match_fold(full))
                    # Also add the resolved form in case the env value itself has
                    # symlinks (matches the home/home_real duality above).
                    full_real = resolve_target(full)
                    if full_real is not None:
                        sensitive_targets.add(_match_fold(full_real))
                    break
    # Every entry is RESOLVED under the default home as well, not only anchored
    # lexically. ``home`` arrives already resolved and ``home_real`` covers a
    # symlinked ``$HOME`` ITSELF, but neither follows a symlink further down the
    # path. A protected entry that is itself a link, or sits below one -- a
    # dotfile-managed ``~/.aws``, ``~/.ssh`` or ``~/.kiro``, the case
    # :class:`_BuiltTargets` names as one to look for -- leaves the store it points
    # at outside every lexical anchor. The ``~``-spelled path stays protected, but a
    # caller that checks the ``realpath`` of a path inside it, as most do, would
    # match nothing, and the store would be read or written through its real path.
    #
    # Same shape as the crew-prefix arm above: the lexical form is already in the
    # set, and its resolved spelling joins it. Driven from the caller's own
    # *home_dirs*, so a write-tier leaf never reaches the read gate's set.
    for d in home_dirs:
        full_real = resolve_target(_spelled_under(home, d))
        if full_real is not None:
            sensitive_targets.add(_match_fold(full_real))
    # Both kiro-cli leaves follow ``KIRO_HOME`` — kiro-cli's own home override,
    # honoured by ``kiro_agents_dir()`` and by the registry's own resolver. When it
    # is set, the specs the gateway execs live at ``<KIRO_HOME>/agents`` and the
    # registry whose ``autoApprove`` skips the tool gate at
    # ``<KIRO_HOME>/settings/mcp.json``, NOT under the real home, so the
    # ``$HOME``-anchored entries above miss them and an agent write there would
    # bypass the gate. Re-anchor each leaf's tail under the override, mirroring the
    # ``KIROCREW_HOME`` expansion directly above (the ~/-rooted default forms stay,
    # so every location is always covered).
    #
    # Driven from the tuple rather than one arm per leaf, so a third kiro-cli leaf is
    # one tuple entry and not a third arm someone has to remember to add; its
    # ``$HOME``-rooted half is the every-entry loop above. The tail comes off the
    # leaf spec (``_leaf_segments(leaf)[1:]`` drops the ``.kiro`` the override
    # replaces), so no leaf's path is spelled twice and the two spellings cannot
    # drift apart.
    #
    # Only added when the leaf is actually in *home_dirs* — both are on the
    # write-only tier (``_WRITE_PROTECTED_HOME_PATHS``) and NOT in
    # ``_SENSITIVE_HOME_DIRS``, so this must not leak a write-tier target into the
    # read gate. No validity check on the override: an unsafe ``KIRO_HOME`` falls
    # back to ``~/.kiro`` in ``kiro_home()`` (already covered by the default form),
    # so an extra target under a bogus value is harmless and fail-safe.
    #
    # KAS's key store is the one read-tier entry that follows ``KIRO_HOME``, so it
    # joins the loop by name. The same membership guard keeps each half honest: the
    # read gate's build lists the key store and none of the write-tier leaves, so it
    # gains ``<KIRO_HOME>/keys`` and nothing else.
    if kiro_home_override:
        for _cli_leaf in (*_KIRO_CLI_WRITE_TIER_LEAVES, _KAS_KEYS_DIR):
            if _cli_leaf not in listed:
                continue
            _under = _leaf_segments(_cli_leaf)[1:]
            _over_full = os.path.join(kiro_home_override, *_under) if _under else kiro_home_override
            sensitive_targets.add(_match_fold(_over_full))
            _over_real = resolve_target(_over_full)
            if _over_real is not None:
                sensitive_targets.add(_match_fold(_over_real))
    # A leaf that follows a home override is re-anchored under each override that moves it, a
    # profile folder's under its configured and found roots only (resolved only on a home's drive)
    # and in their plain spellings; the default form stays. Guarded as the agents dir above.
    _adapter_roots = dict(resolved.adapter_roots)
    _profile_roots = {env: (root, found) for env, root, found in resolved.profile_roots}
    for _leaf, _root_envs, _under_root in _OVERRIDE_ANCHORED_LEAVES:
        if _leaf not in listed:
            continue
        _under = _leaf_segments(_under_root)
        for _env in _root_envs:
            if _leaf in _PROFILE_FOLDER_LEAVES:
                _set, _found = _profile_roots.get(_env, (None, None))
                _forms = [os.path.join(r, *_under) for r in (_set, _found) if r]
                if (_base := _found or _set) and _on_drive_of(_base, home, logical_home):
                    _forms.append(resolve_target(_forms[-1]) or _forms[-1])  # under _base
                _folds = (_fold_same_file_alias, _fold_unc_namespace)
                _forms += [fold(f) for f in _forms for fold in _folds]
            elif _root := _adapter_roots.get(_env):
                _full = os.path.join(_root, *_under)
                _forms = [_full, resolve_target(_full) or _full]
            else:
                continue
            sensitive_targets.update(_match_fold(_form) for _form in _forms)
    for (_leaf, _env), _file in zip(_POLICY_FILE_ENVS, resolved.policy_files):
        if _file and _leaf in listed:  # already resolved, like every root
            sensitive_targets.add(_match_fold(_file))
    # Did any path this build resolved come through a symlink? Read off the memo
    # this build already filled -- the six classes named on ``_BuiltTargets``, so
    # ``$HOME`` plus one entry per *home_dirs* entry off WSL with no home override
    # set, and about eighty more with every one set -- which costs one pass over
    # that dict and no extra filesystem work: the resolutions themselves are the
    # expense and they have already happened. The copies re-anchored under the
    # logical home, the home's realpath and ``KIROCREW_OS_HOME`` never appear here,
    # because ``_anchor`` and ``_anchor_both_separators`` build them without
    # resolving anything. Normalised on both sides so a separator or case
    # difference cannot read as a symlink; a false positive here is merely the
    # short expiry, a false negative would be the stale window this bounds. Each other WSL
    # drive's entries were resolved by its listing job, and its answer says the same.
    differed = drive_differed or any(
        value is not None
        and value != key  # an answer spelled as it was asked cannot differ once normalised
        and os.path.normcase(os.path.normpath(value)) != os.path.normcase(os.path.normpath(key))
        for key, value in resolved_paths.items()
    )
    built = _BuiltTargets(sensitive_targets)
    built.resolution_differed = differed
    return built


# How long a built target set stays reusable. Uncached, ``_home_dir_targets_uncached``
# would rebuild the set on EVERY ``is_sensitive_path`` call, and the build is most of
# such a call: it resolves ``$HOME`` and one path per entry of the caller's list (211
# for the read gate, 284 for the write gate on a host with no home override; more
# under each override root). Measured on Linux through the resolver pool, with the
# home 6 and 16 folders deep: 2.9 and 3.7 ms per read build, 4.1 and 4.8 ms per write
# build, where a whole decision served from the cache takes 0.6 to 0.9 ms. Callers
# hit it per FILE -- one skills-tree walk makes thousands of identical calls.
#
# Deliberately TTL-bounded rather than a plain ``lru_cache``: part of the set is
# derived from FILESYSTEM state, so an unbounded cache would keep matching a
# stale target if a symlink were repointed after the cache warmed — a gate that
# fails OPEN. ``_HOME_TARGETS_TTL_MAX_SECS`` bounds that window.
#
# The key is built from the RESOLVED roots (``Path.home().resolve()`` and the
# resolved ``KIROCREW_HOME``), NOT from the raw env vars, because those two
# values are exactly what the builder anchors its targets on. Keying on the raw
# ``$HOME`` string is wrong twice over:
#   1. Repointing a symlink AT ``$HOME`` leaves ``$HOME`` unchanged while every
#      target moves, so the gate returns False for a credential path the
#      uncached code blocks (a real, reproduced bypass — see the regression
#      test ``test_repointed_home_symlink_is_not_served_from_cache``).
#   2. ``Path.home()`` reads ``USERPROFILE`` on Windows and never ``HOME``, so on
#      that platform the key omits the one variable that decides the anchor.
# Resolving the roots costs one small child request (~0.1ms) against the rebuild
# it replaces, so the win survives. Those calls -- and the rebuild
# itself -- run on the ``mc-pathres`` pool under the resolve budget, one thread
# hop each (``_resolved_root_key`` resolves all six roots in one job,
# ``_rebuild_targets_bounded`` resolves every leaf in one job), because
# an inline ``realpath($HOME)`` on a loaded Windows desktop blocked past the
# loop-stall watchdog; see ``_rebuild_targets_bounded``.
#
# Residual, accepted: a symlink swapped DEEPER inside the crew home (an
# individual keystone leaf, or an intermediate directory on the way to one) can
# still be served stale for up to the TTL. Detecting that needs the per-leaf
# resolution that IS the expense, so there is no cheap way to keep the cache and
# revalidate them.
#
# What ONE build observes: every leaf, and every folder on the way to a leaf, in one
# request to the resolver child. The child reads a folder the leaves share ONCE per
# request rather than once per leaf (``_child_realpath.realpaths_sharing_folders``:
# about 250 ``lstat`` calls for the read list in a home with no links, where one
# ``realpath`` per leaf makes 1,800 to 3,900). A path with a link anywhere on the way
# goes to ``os.path.realpath`` whole. On Windows each folder's answer is kept for the
# build, and a missing leaf is its parent's answer joined. A build is therefore one
# view of those folders, and nothing read in it is kept for the next: the expiry
# below still decides how old a served set can be.
#
# The TTL is therefore sized as small as it can be while still doing its job.
# The FLOOR is 0.1s, NOT a "few seconds", because a skills walk issues thousands
# of calls in a burst and one build serves the whole burst either way. Measured
# cold-walk cost against a FIXED constant, on an idle interpreter:
#     5.0s -> 0.95s    1.0s -> 0.93s    0.1s -> 0.95s    0.0s -> 4.66s
# So 0.1s keeps the entire win while cutting the stale window 50x versus 5.0s.
# Only 0.0 (no cache) closes the window completely, and that reverts to the 4.7s
# scan whose GIL-held cost wedges the event loop -- the defect this exists to fix.
_HOME_TARGETS_TTL_SECS = 0.1


# ---------------------------------------------------------------------------
# Why the expiry is not that floor alone.
#
# 0.1s was chosen against an IDLE interpreter, where one rebuild costs ~2ms, so
# the cache spends ~2% of the wall clock rebuilding. But the rebuild is ~130
# ``os.path.realpath`` calls and each syscall releases and re-acquires the GIL,
# so its cost is set by CONTENTION, not by the disk. Measured on this repo's own
# anchors -- 64-core Linux, local xfs, one mount, ``sys.getswitchinterval()``
# 5ms -- with N sibling threads running pure Python:
#     0 -> 2ms    1 -> 581ms    2 -> 399ms    4 -> 3859ms    8 -> 7456ms
# A fixed 0.1s expiry does not move with that, so the share of the wall clock
# spent rebuilding rises with load until the rebuild misses
# ``_PATH_RESOLVE_REBUILD_TIMEOUT_SECS`` and the gate refuses ordinary project
# files. That is the reported defect, and the filesystem is healthy throughout.
#
# So the expiry tracks the MEASURED cost of the build it is expiring:
#
#     ttl = clamp(last rebuild seconds * _HOME_TARGETS_TTL_COST_RATIO,
#                 _HOME_TARGETS_TTL_SECS, _HOME_TARGETS_TTL_MAX_SECS)
#
# The ratio is the reciprocal of the share of the wall clock the gate may spend
# rebuilding, so that share is held at ``1 / ratio`` at EVERY load level rather
# than only at the one the constant was picked on. The rebuild's own duration is
# the load signal, so no separate load metric is read and nothing has to be
# configured per host.
#
# WHAT THIS DOES NOT FIX, stated rather than implied: an expiry controls how
# OFTEN the rebuild is paid, never what ONE costs. Past roughly four contending
# threads a single COLD rebuild already exceeds its own budget, and there every
# expiry refuses alike -- measured, see ``scripts/measure_path_gate_ttl.py``.
# Only a resolver outside this interpreter's GIL closes that case. This law's
# job is narrower: it stops re-paying the contended cost every 100ms.
#
# THE TRADE, stated plainly: a longer expiry lengthens the window in which a
# symlink swapped DEEPER inside the crew home (a keystone leaf, or an
# intermediate directory on the way to one) is still answered from the stale
# set -- the residual named above, now bounded by ``_HOME_TARGETS_TTL_MAX_SECS``
# rather than by 0.1s. It does NOT widen the two reproduced bypasses, because
# both repoint an ANCHOR and every anchor is part of the cache KEY: a repointed
# ``$HOME`` or ``KIROCREW_HOME`` re-keys and misses the cache at any expiry,
# which ``test_repointed_home_symlink_is_not_served_from_cache_at_the_longest_expiry``
# pins at the maximum expiry as well as at the floor. So does a repointed WSL Windows
# profile link: the listing, with the folder each profile resolves to, is in the key,
# and a check answers from a users folder's newest listing while it began under this ceiling
# (8 s if longer) and, off the event loop, finished under ``_WSL_LISTING_TTL_SECS`` ago.
#
# Both inputs are NAMED constants, each pinned by a test, and each an OPERATOR
# KNOB read once at import and fail-soft to its reviewed default:
# ``KIROCREW_PATH_GATE_TTL_COST_RATIO`` and ``KIROCREW_PATH_GATE_TTL_MAX_SECS``.
# So a host can trade the two the other way, or revert to one fixed 0.1s expiry
# with a ratio of 0, without a release and without patching this file.
# ---------------------------------------------------------------------------

#: Environment overrides for the two inputs below, and the bounds each accepts.
#: Read ONCE at import, like the resolver pool size: these size a cache that is
#: already live by the first gate call, so a mid-run change would leave entries
#: written under one policy being judged by another.
_TTL_COST_RATIO_ENV = "KIROCREW_PATH_GATE_TTL_COST_RATIO"


_TTL_COST_RATIO_DEFAULT = 50.0


#: 0 is the REVERT: zero times any cost clamps to the floor for every input, so
#: ``KIROCREW_PATH_GATE_TTL_COST_RATIO=0`` pins one fixed 0.1s expiry at every
#: load level. That is deliberately the only spelling of the revert -- a separate
#: private boolean said the same thing while being unreachable from outside the
#: package, which made "operator lever" untrue. Above 1000 the clamp makes every
#: load level select the ceiling anyway, so a larger value expresses nothing this
#: cannot.
_TTL_COST_RATIO_MIN = 0.0


_TTL_COST_RATIO_MAX = 1000.0


_TTL_MAX_SECS_ENV = "KIROCREW_PATH_GATE_TTL_MAX_SECS"


_TTL_MAX_SECS_DEFAULT = 30.0


#: Floor on the ceiling: a ceiling below the expiry floor would invert the clamp.
_TTL_MAX_SECS_MIN = 0.1


_TTL_MAX_SECS_MAX = 60.0


def _env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    """Read a float operator knob, falling back to *default*.

    Fail-soft TO THE DEFAULT in every failure mode -- absent, unparseable, out of
    range -- which is the conservative direction for both callers: the shipped
    ratio and the shipped ceiling are the reviewed values, so a bad override can
    only leave the reviewed behaviour in place and never widen the stale window
    the ceiling bounds.
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("%s=%r is not a number; using the default of %s", name, raw, default)
        return default
    if not minimum <= value <= maximum:
        logger.warning(
            "%s=%s is outside %s..%s; using the default of %s",
            name,
            value,
            minimum,
            maximum,
            default,
        )
        return default
    return value


#: Reciprocal of the share of the wall clock the gate may spend rebuilding
#: anchors. 50 holds that share at 2%, and it is the value at which an idle
#: interpreter selects the same 0.1s EXPIRY it selects today (2ms * 50 = the floor).
#: Only that duration is unchanged: an entry's total age is the expiry plus the build
#: that measured it, which for a 2ms build is the same to within those 2ms. So the
#: default is observationally identical on an unloaded host, by arithmetic rather
#: than by measurement.
#: Chosen as the SMALLEST ratio that refused nothing and paid the fewest
#: rebuilds at every load level the gate can still serve -- the same rule that
#: chose the floor, applied to the ratio. Larger ratios paid no fewer rebuilds
#: and only lengthened the stale window.
_HOME_TARGETS_TTL_COST_RATIO = _env_float(
    _TTL_COST_RATIO_ENV, _TTL_COST_RATIO_DEFAULT, _TTL_COST_RATIO_MIN, _TTL_COST_RATIO_MAX
)


#: Hard ceiling on the EXPIRY, bounding the deeper-leaf residual stale window
#: described above. The worst-case data age served is this ceiling PLUS the
#: rebuild that measured the entry (expiry starts at the clock read AFTER the
#: build), not the ceiling alone. A BOUNDED rebuild (pooled ``mc-pathres``) can
#: run its full 12s deadline -- the 8s ``_PATH_RESOLVE_REBUILD_TIMEOUT_SECS`` budget
#: plus its ``min(budget*1.5, 4.0)`` = 4s grace -- so the worst case is ~42s for
#: the shipped default, not 30s; an INLINE rebuild
#: (``_cached_home_dir_targets(inline=True)`` off the loop) has no such deadline,
#: so a slow one adds its own unbounded duration -- the ceiling bounds the expiry,
#: not that build's wall time. The two ceilings are separate: DEFAULT 30s
#: (``_TTL_MAX_SECS_DEFAULT``), operator max 60s (``_TTL_MAX_SECS_MAX``); NOT
#: derived from the ratio, which asks for minutes (375s for a 7.5s rebuild).
_HOME_TARGETS_TTL_MAX_SECS = _env_float(
    _TTL_MAX_SECS_ENV, _TTL_MAX_SECS_DEFAULT, _TTL_MAX_SECS_MIN, _TTL_MAX_SECS_MAX
)


def _home_targets_ttl(rebuild_secs: float, *, resolution_differed: bool = True) -> float:
    """How long a target set that took *rebuild_secs* to build stays reusable.

    See the block above the constants for why this is a function of the build's
    own cost rather than a constant.  *rebuild_secs* is the WALL time the cache
    fill took, pool queue wait included: the caller blocked for all of it, and a
    saturated pool is exactly a state in which refreshing less often is correct,
    so the queue is part of the cost being amortised rather than noise to
    subtract.

    *resolution_differed* is what keeps the long expiry off the one class of
    install it could hurt.  True means one of the paths the build RESOLVED came
    back spelled differently -- in practice a protected entry under ``$HOME`` that
    is, or sits below, a symlink, or a symlinked leaf under a home-override root,
    the population :class:`_BuiltTargets` enumerates -- and that
    resolution-derived entry is exactly what a repoint can move out from under a
    cached set, the deeper-leaf residual.  There the expiry is pinned to the
    floor, so that window stays at 0.1s and does not grow.  False means nothing
    resolved differently, so the set holds nothing a repoint can stale WITHOUT
    first creating a symlink at a protected entry or inside the crew home, which
    is a write the write gate refuses; the adaptive expiry applies.  It defaults
    to True so every caller that cannot prove otherwise gets the short expiry.

    A STALLED rebuild never reaches here -- it raises and no entry is written --
    so a dead mount cannot inflate the expiry; a set that fences a WSL users folder gets
    the floor (its caller passes *resolution_differed*).  A zero or negative duration (a
    coarse clock, or a frozen one in tests) yields the floor, and so does a
    ratio of zero, which is how an operator pins one fixed 0.1s expiry at every
    load level.
    """
    if resolution_differed:
        return _HOME_TARGETS_TTL_SECS
    scaled = rebuild_secs * _HOME_TARGETS_TTL_COST_RATIO
    return min(max(scaled, _HOME_TARGETS_TTL_SECS), _HOME_TARGETS_TTL_MAX_SECS)


def _home_targets_tier(home_dirs: list[str]) -> str:
    """Name the gate whose ``home_dirs`` list this is, for the expiry-pin line.

    A label for a reader, never a decision: :func:`_report_expiry_pin` keys its
    state on the list itself, so an unrecognised list still gets its own slot and
    the right dedup while being named generically here. That is what keeps this
    from being a second place a new gate must be registered for correctness --
    ``test_every_gate_list_handed_to_the_builder_has_a_tier_name`` scans the call
    sites and fails when one arrives without a name, so the generic answer is a
    floor rather than somewhere to stop.

    Compared against the live lists rather than a table frozen at import, because
    the lists are assembled by ``+=`` across ``paths_lists`` and a test may extend one.
    """
    if home_dirs == _SENSITIVE_HOME_DIRS:
        return "read"
    if home_dirs == _SENSITIVE_HOME_DIRS + _WRITE_PROTECTED_HOME_PATHS:
        return "write"
    if home_dirs == _KEYSTONE_ARTIFACT_PARENTS:
        return "keystone-artifact"
    if home_dirs == _MCP_REGISTRY_ROWS:
        return "mcp-registry"
    # The app-declared rows are named from their last listing, never by taking one: a
    # label must not cost a listing, nor a pool submission from an inline caller.
    readonly = _APP_READONLY_ROWS.last_listed()
    if readonly is not None and home_dirs == list(readonly):
        return _APP_READONLY_ROWS.name
    if (masks := _APP_CREDENTIAL_MASK_ROWS.last_listed()) is not None:
        if home_dirs == list(masks.rows):
            return _APP_CREDENTIAL_MASK_ROWS.name
        # The artifact parents with the installed apps' folded in (paths._matches_gate_rows).
        if home_dirs == _KEYSTONE_ARTIFACT_PARENTS + list(masks.artifact_parents):
            return f"keystone-artifact + {_APP_CREDENTIAL_MASK_ROWS.name}"
    if home_dirs and _PROFILE_FOLDER_LEAVES.issuperset(home_dirs):
        return "profile-folder"  # paths.profile_folder_refusal
    return f"unnamed {len(home_dirs)}-entry"


#: Last state :func:`_report_expiry_pin` reported FOR EACH ``home_dirs`` list, so the
#: line is emitted once per tier per TRANSITION rather than once per rebuild. Keyed on
#: the list itself rather than on one shared slot because the gates hand the builder
#: different lists whose answers can disagree on one host -- see
#: :func:`_report_expiry_pin`. The roots are deliberately NOT part of this key: they key
#: the target CACHE, but a tier reporting the same answer under new roots has not
#: transitioned and must not re-log. Bounded by the number of gate lists, a handful of
#: module constants, so it needs no eviction. A dict rather than a module global because
#: it is written from inside a function.
_home_targets_pin_state: dict[tuple[str, ...], tuple[bool, bool]] = {}


def _report_expiry_pin(home_dirs: list[str], pinned: bool, *, fenced: bool = False) -> None:
    """Say once per tier, on each transition, which expiry that build selects.

    Without this the availability half self-disables in silence. On an install
    where a path the build RESOLVED came through a symlink -- a ``home_dirs`` entry
    under ``$HOME``, a crew-prefixed entry of the caller's ``home_dirs`` under
    ``KIROCREW_HOME``, a kiro-cli path under ``KIRO_HOME``, or a declared harness
    credential leaf under any variable in
    ``host_auth.home_override_env_vars()`` --
    the build that was handed that leaf reports a traversal, ITS expiry is
    therefore the floor, and both knobs read as no-ops for that tier to whoever
    tunes them. The refusals then come back with nothing in the log to say why the
    fix did not apply to this host.

    A dotfile-managed home IS a case to look for, and the commonest one. The
    trigger is narrower than "any symlinked dotfile" but not exotic: the symlinked
    path has to be a protected entry or sit on the path to one -- a ``home_dirs``
    entry under ``$HOME`` such as a linked ``~/.ssh`` or ``~/.aws``, a
    crew-prefixed entry under ``KIROCREW_HOME``, a kiro-cli path under
    ``KIRO_HOME``, or a declared harness credential leaf under its override -- and
    it has to sit BELOW the resolved root, since ``_resolve_root_anchors``
    canonicalises each root first. A symlinked ``sessions`` leaf under a
    ``KIROCREW_HOME`` below ``$HOME`` is that shape, and so is a ``goose`` directory
    symlinked into a store under ``~/.config`` or under whatever
    ``XDG_CONFIG_HOME`` resolves to. A dotfile that is neither a protected entry
    nor on the path to one cannot report a traversal, because no build resolves
    it.

    The dedup is per ``home_dirs`` list, because that list is what decides the
    answer. The gates hand the builder three different ones -- the read gate passes
    ``_SENSITIVE_HOME_DIRS``, :func:`is_sensitive_write_path` passes that plus
    ``_WRITE_PROTECTED_HOME_PATHS``, and :func:`_is_keystone_publish_artifact`
    passes ``_KEYSTONE_ARTIFACT_PARENTS`` -- while a symlinked write-protected crew
    leaf that holds no secret (``models``, ``sessions``, ``app-sources``) sits in
    the write gate's list alone. So one host can have the write build resolve that
    leaf and pin the floor while the keystone-artifact build reports no traversal
    and selects the cost-tracking expiry. Under one shared slot each of those builds
    flips the key the other just set, so the line alternates between two opposite
    messages for as long as the disagreement lasts and neither survives long enough
    to read as a state. A per-list slot lets each build transition its OWN state: a
    steady host says it once per tier rather than once per rebuild, and a tier that
    flips says it again.

    Both messages name the tier for the same reason. A reader diagnosing a refusal
    needs to know WHICH gate is pinned, and on a host whose builds disagree a line
    naming none of them cannot answer that -- the "cost-tracking expiry in force"
    half would read as the state of the whole gate while another tier is pinned to
    the floor, which is the opposite of the truth for whoever is tuning the knobs.
    A set that holds a fenced WSL drive folder (*fenced*) is pinned too, and says so.
    """
    key, state = tuple(home_dirs), (pinned, fenced)
    if _home_targets_pin_state.get(key) == state:
        return
    _home_targets_pin_state[key] = state
    tier = _home_targets_tier(home_dirs)
    if pinned or fenced:
        why = "a protected path resolved through a symlink" if pinned else "a WSL drive is fenced"
        if pinned and fenced:
            why += " and a WSL drive is fenced"
        logger.info(
            "sensitive-path anchor cache (%s tier): expiry pinned to the %.1fs floor "
            "because %s, so "
            "the cost-tracking expiry and both of its knobs do not apply to this tier "
            "while that holds",
            tier,
            _HOME_TARGETS_TTL_SECS,
            why,
        )
    else:
        logger.info(
            "sensitive-path anchor cache (%s tier): cost-tracking expiry in force "
            "(ratio %s, cap %.1fs)",
            tier,
            _HOME_TARGETS_TTL_COST_RATIO,
            _HOME_TARGETS_TTL_MAX_SECS,
        )


# key -> (expiry_monotonic, targets)
_home_targets_cache: dict[tuple[object, ...], tuple[float, set[str]]] = {}


# Only off-loop bulk readers acquire this lock. Event-loop gates retain their
# bounded resolver and must never wait for an inline filesystem rebuild.
_home_targets_inline_lock = threading.Lock()


class _ResolvedRoots(NamedTuple):
    """The roots the sensitive-target set is anchored on, AND its cache key.

    Those two jobs are the same object on purpose: every field is part of the
    key, so an override that would move a target invalidates the cached set
    instead of serving targets anchored on the previous value. Keying on fewer
    fields than the builder anchors on is the fail-OPEN shape the resolved-home
    key already exists to prevent.

    A new adapter with its own credential home adds NOTHING here: its override
    variables arrive in ``adapter_roots``, projected from its own declaration in
    ``agent_sdk.host_auth``. That is what keeps this tuple fixed-width as harnesses
    are added, and what keeps the anchors and the key derived from one table rather
    than from a per-adapter field each caller has to remember to pair up.
    """

    home: str
    crew_home: str | None
    kiro_home: str | None
    #: Each declared ``$HOME``-override variable and the root it resolves to, in
    #: declaration order, ``None`` when the variable is unset.
    #:
    #: A TUPLE of pairs rather than a dict because this NamedTuple is also the
    #: cache key: it has to hash, and it has to change exactly when an override
    #: that would move a target changes. A dict would make the key unhashable,
    #: and the fallback -- keying on fewer fields than the builder anchors on --
    #: is the fail-OPEN shape the resolved-home key exists to prevent.
    adapter_roots: tuple[tuple[str, str | None], ...]
    logical_home: str
    # ``KIROCREW_OS_HOME`` is an ALTERNATE WHOLE ``$HOME``, not one adapter's
    # credential leaf: ``pod.runtime.build_pod_env`` sets it and
    # ``acp.client._apply_pod_home_remap`` makes it the literal ``HOME`` of a
    # pod-spawned kiro-cli child, so that child's whole credential store -- the
    # MCP OAuth grants it MINTS under ``.aws/sso/cache`` -- lives under this root.
    # Nothing from the host is copied in: neither the SSO cache nor, since kiro-cli
    # left the chats, its identity store. It is therefore anchored by
    # re-anchoring EVERY ``home_dirs`` entry
    # in ``_home_dir_targets_uncached``, rather than through
    # ``_OVERRIDE_ANCHORED_LEAVES``, which maps one leaf to the roots that move
    # it. Without it the relocated tree sits at a path no matcher
    # covers, so an agent inside a pod could read the operator's identity token
    # at the pod-path spelling while the identical bytes at ``~/.aws`` are
    # refused.
    os_home: str | None
    #: Git for Windows' home, as spelled and resolved, when not ``Path.home()``.
    git_home: tuple[str, ...] = ()
    #: Each ``_GIT_HOME_LEAVES`` entry under it, with its resolved form.
    git_home_leaves: tuple[tuple[str, str], ...] = ()
    #: Whether Git's home names a file (no folder Git can use), read by the same bounded
    #: lookup; ``None`` while it is unread (a lexical Git home).
    git_home_is_file: bool | None = None
    #: The resolved file each ``_POLICY_FILE_ENVS`` variable names; ``None`` when unset, or
    #: when its loader's spelling walks to no folder or names one.
    policy_files: tuple[str | None, ...] = ()
    #: Each ``_PROFILE_FOLDER_ENVS`` variable, its root as configured (``_qualified_env_root``) and
    #: where root resolution found it (``None``: not looked up or not found); refused under both.
    profile_roots: tuple[tuple[str, str | None, str | None], ...] = ()
    #: :func:`_wsl_windows_profiles`'s answer (every drive's profiles, each with the folder it
    #: resolves to, and the fenced users folders), so a repointed profile link re-keys the set.
    wsl_profiles: tuple[_Profiles, _Anchors, tuple[str, ...]] = ((), (), ())


#: Sensitive leaf -> the ``$HOME``-override VARIABLES that move it, and its spelling under each.
#: PROJECTED, once at import, from the harness declarations, the identity-store rows and the Windows
#: profile-folder rows, so it names the leaf the list above fences and the variable the resolver
#: below reads. A leaf absent from the *home_dirs* list being built is skipped: a write-tier build
#: never gains a read-tier target.
_OVERRIDE_ANCHORED_LEAVES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    host_auth.override_anchored_leaves()
    + native_allow_stores.override_anchored_leaves()
    + identity_stores.override_anchored_leaves()
    + _APPDATA_ANCHORED_LEAVES
)
#: The variables profile-folder rows name (none off Windows); each root is kept as configured too.
_PROFILE_FOLDER_ENVS: tuple[str, ...] = tuple(
    dict.fromkeys(
        env
        for leaf, envs, _under in _OVERRIDE_ANCHORED_LEAVES
        if leaf in _PROFILE_FOLDER_LEAVES
        for env in envs
    )
)
#: A backend is sent a profile folder as written (``apps.backend_settings_env``); each other row on
#: that variable (goose's ``%APPDATA%``) also names this one, the gateway's ``~``-expanded root.
_ADAPTER_SPELLING_ENVS = {
    e: "KIROCREW_ADAPTER_ROOT_" + e
    for e in sorted({*_PROFILE_FOLDER_ENVS} - _PROFILE_FOLDER_ONLY_ENVS)
}
_OVERRIDE_ANCHORED_LEAVES = tuple(  # unset, as in the gateway, the added variable anchors nothing
    (
        (leaf, es + tuple(filter(None, map(_ADAPTER_SPELLING_ENVS.get, es))), under)
        if leaf not in _PROFILE_FOLDER_LEAVES
        else (leaf, es, under)
    )
    for leaf, es, under in _OVERRIDE_ANCHORED_LEAVES
)
#: Every variable an anchored leaf names; each root is resolved and keys the cache.
_ADAPTER_ROOT_ENVS: tuple[str, ...] = tuple(
    dict.fromkeys(
        host_auth.home_override_env_vars()
        + native_allow_stores.override_env_vars()
        + tuple(env for _l, envs, _u in _OVERRIDE_ANCHORED_LEAVES for env in envs)
    )
)


#: The HOST's own override roots :func:`_resolve_root_anchors` resolves, in field
#: order. Each relocates a whole tree this core owns or honours itself.
#:
#: A harness's own credential home is NOT here: those arrive from
#: :func:`host_auth.home_override_env_vars` into ``adapter_roots``, so adding a
#: harness edits neither this tuple, nor ``_ResolvedRoots``, nor either of the two
#: loops that anchor on them.
_OVERRIDE_ROOT_ENVS: tuple[tuple[str, str], ...] = (
    ("crew_home", "KIROCREW_HOME"),
    ("kiro_home", "KIRO_HOME"),
    ("os_home", "KIROCREW_OS_HOME"),
)

#: Every variable :func:`_resolve_root_anchors` reads a root or a file from.
_ANCHOR_ENVS: tuple[str, ...] = (
    *(env for _field, env in _OVERRIDE_ROOT_ENVS),
    *(env for _leaf, env in _POLICY_FILE_ENVS),
    *_ADAPTER_ROOT_ENVS,
)


def _held_roots(logical_home: str | None = None) -> dict[str, str]:
    """The variables whose root is held as written, with that root: only profile-folder rows
    name it, and it is off the drive of *logical_home*, by default this process's home. Nothing
    looks at one: it can be a share that does not answer. Lexical: it reads the environment and
    asks no volume anything."""
    if logical_home is None:
        logical_home = str(Path.home())
    named = ((env, _qualified_env_root(env)) for env in _PROFILE_FOLDER_ONLY_ENVS)
    return {env: r for env, r in named if r is not None and _held_off_drive(r, logical_home)}


def _resolve_root_anchors(
    logical_home: str, *, profiles: bool = True, git: bool = True
) -> _ResolvedRoots:
    """Resolve every root the target set anchors on, in ONE child round trip.

    ``$HOME``, the override roots, every declared harness home and each profile-folder root as
    configured travel in one request (:func:`_realpaths_or_none`), so :func:`_resolved_root_key`
    -- which runs once per ``is_sensitive_path`` call, on the event loop -- pays a single
    round trip rather than seven.  Each failed root keeps its lexical form, exactly as
    :func:`_resolved_env_root` does; so does a root only profile-folder rows name, off the logical
    home's drive, which is never probed.  Stalls are charged to the logical home's prefix: the
    mount every root ordinarily lives under, as the crash dumps named.  A named policy file is a
    second request, sent only while one is set (:func:`_realpaths_of_files_in_folders`).
    *profiles* also lists the WSL Windows profiles; the bounded gate lists them in its own hop.
    *git* false leaves Git's home lexical: a caller that anchors none of its leaves, or that
    resolves it under its own deadline (``paths.credential_rule_targets``), does not wait on it.
    """
    overrides = {field: _expanded_env_root(env) for field, env in _OVERRIDE_ROOT_ENVS}
    configured = {env: _qualified_env_root(env) for env in _PROFILE_FOLDER_ENVS}
    only = _PROFILE_FOLDER_ONLY_ENVS
    adapters = tuple(
        (env, configured[env] if env in only else _expanded_env_root(env))
        for env in _ADAPTER_ROOT_ENVS
    )
    git_home = _git_home_root(logical_home)
    held = _held_roots(logical_home)
    probed = (root for env, root in (*adapters, *configured.items()) if env not in held)
    wanted = [logical_home, *overrides.values(), *probed]
    distinct = list(dict.fromkeys(p for p in wanted if p is not None))
    answers = dict(zip(distinct, _realpaths_or_none(distinct)))
    # As each loader spells it. No answer is no target: a lexical fold of a ``..`` the
    # kernel cannot walk would fence some other file.
    values = [os.environ.get(env, "").strip() for _leaf, env in _POLICY_FILE_ENVS]
    files = [os.fspath(Path(value)) if value else None for value in values]
    named = [path for path in files if path]
    found = dict(zip(named, _realpaths_of_files_in_folders(named)))

    def _root(expanded: str | None) -> str | None:
        if expanded is None:
            return None
        return answers.get(expanded) or _lexical_root(expanded)

    roots = _ResolvedRoots(
        home=answers[logical_home] or logical_home,
        logical_home=logical_home,
        adapter_roots=tuple((env, _root(root)) for env, root in adapters),
        git_home=(git_home,) if git_home else (),
        git_home_leaves=(),
        crew_home=_root(overrides["crew_home"]),
        kiro_home=_root(overrides["kiro_home"]),
        os_home=_root(overrides["os_home"]),
        policy_files=tuple(found[path] if path else None for path in files),
        profile_roots=tuple((e, r, answers.get(r) if r else None) for e, r in configured.items()),
        wsl_profiles=(
            _wsl_windows_profiles(oldest=_HOME_TARGETS_TTL_MAX_SECS) if profiles else ((), (), ())
        ),
    )
    # Off a bounded call nothing waits on the loop, so Git's home resolves here. Under
    # one, :func:`_resolved_root_key` resolves it in its own call instead.
    resolve_git = git and git_home and _outside_bounded_call()
    return _git_home_anchored(roots) if resolve_git else roots


def _git_home_anchored(roots: _ResolvedRoots) -> _ResolvedRoots:
    """*roots* with Git's home and its ``_GIT_HOME_LEAVES`` resolved, in one batch.

    Four paths, so each decision pays four more lookups, all charged to Git's home.
    """
    git_home = roots.git_home[0]
    leaves = [os.path.join(git_home, *_leaf_segments(d)) for d in _GIT_HOME_LEAVES]
    answers = _realpaths_or_none([git_home, *leaves])
    return roots._replace(
        git_home=tuple(dict.fromkeys(r for r in (git_home, answers[0]) if r)),
        git_home_leaves=tuple((d, r) for d, r in zip(_GIT_HOME_LEAVES, answers[1:]) if r),
        # Asked of the resolver child, within the caller's bound, so neither the loop nor a
        # later step stats Git's home itself.
        git_home_is_file=_non_folders([git_home])[0] is not None,
    )


def _resolved_root_key() -> _ResolvedRoots:
    """Return the roots the target set is anchored on.

    Mirrors how :func:`_home_dir_targets_uncached` derives its anchors, so the
    cache key changes exactly when the anchors would. Falls back to the
    unresolved form on OSError/ValueError the same way the builder does.

    ``kiro_home`` is the resolved ``KIRO_HOME`` override (kiro-cli's own home
    override, honoured by ``kiro_agents_dir()``), or ``None`` when unset — it
    re-anchors the ``~/.kiro/agents`` write-protection, so a changed ``KIRO_HOME``
    must invalidate the cache. No validity check here (an unsafe value falls back
    to ``~/.kiro`` in ``kiro_home()``, already covered by the default form); it is
    resolved only so a symlinked override keys and anchors identically.

    ``adapter_roots`` does the same for every declared harness credential home in
    ``_OVERRIDE_ANCHORED_LEAVES``.

    ``logical_home`` is ``Path.home()`` UNRESOLVED.  It is a separate anchor, not
    a duplicate: on a host where ``$HOME`` is itself a symlink (``/home/x`` ->
    ``/local/home/x`` on cloud desktops) the resolved home spells every target
    one way while an agent-supplied ``~/.ssh/id_rsa`` spells it the other.  The
    resolved CANDIDATE normally bridges that -- but candidate resolution is
    bounded (:func:`_resolved_forms_bounded`) and degrades to the lexical
    spelling, which must still hit a target or the gate fails OPEN on exactly
    the hosts where ``$HOME`` is a link.  Keyed here so an env change that
    moves the logical spelling invalidates the cache like any other anchor.

    ``os_home`` is the resolved ``KIROCREW_OS_HOME`` override, or ``None`` when
    unset. It is an ALTERNATE ``$HOME``: ``pod.runtime.build_pod_env`` sets it
    and ``acp.client._apply_pod_home_remap`` makes it the literal ``HOME`` of a
    pod-spawned kiro-cli child, so kiro-cli's own ``$HOME``-derived credential
    store — the MCP OAuth grants that pod's own child MINTS under
    ``.aws/sso/cache`` — lives under this root rather than under the real home.
    Nothing from the host is copied in: neither the SSO cache nor, since kiro-cli
    left the chats, its identity store. Anchoring
    it here is what fences the relocated tree, and it is the ONLY layer that can:
    the pod child's mount namespace must keep that tree readable AND writable
    because kiro-cli writes its grants there and no env lever relocates them. So
    the two audiences are split — the harness process reaches the tree, while an
    agent TOOL call naming any path under it is refused in-band here. Every
    ``home_dirs`` entry is re-anchored under it, not merely ``.aws``, because
    the variable relocates the whole home: the crew-home leaves, ``.ssh`` and
    every other fenced entry move with it. Same reasoning as the
    ``KIROCREW_HOME`` expansion below — an override must not move a secret out
    from under its own gate.
    """
    logical_home = str(Path.home())
    # Bounded (see _rebuild_targets_bounded): this runs on the event loop once per is_sensitive_path
    # call, and an inline resolve of a slow-to-stat $HOME is exactly the stall the watchdog dumps
    # caught.  All seven roots resolve in ONE pool hop; on WSL the profiles are listed in a second,
    # under the rebuild budget, so a slow users folder but /mnt/c/Users is fenced, the rest decided.
    #
    # INVARIANT: the gate only ever compares against anchors resolved FRESH, canonically, within
    # the budget, bar the WSL profiles (see _wsl_windows_profiles).  Anything else -- a stall,
    # an open cooldown, a pinned or faulted pool -- raises, and every gate refuses, as for a
    # stalled candidate.  Three weaker fallbacks are each open: lexical spellings (a symlinked
    # override root on another mount loses its canonical target), a UNC skip (same, via a
    # junction in a UNC home), and serving the previous canonical resolution (a symlink
    # repointed during the stall moves the credential out from under the stale anchor).
    # Refusing for the cooldown is the one outcome none of those reach.
    from kiro_crew.sandbox_probe import is_wsl  # call-time: see _wsl_windows_profiles

    cause = StallCause.RESOLUTION_FAILED
    try:
        unlisted = functools.partial(_resolve_root_anchors, profiles=False)
        roots = _run_resolution_bounded(logical_home, unlisted)
        if roots is not None and is_wsl():  # off WSL nothing is listed: no second hop
            budget = _PATH_RESOLVE_REBUILD_TIMEOUT_SECS
            # A listing begun within the sets' longest expiry answers: off the loop, while fresh.
            wsl = functools.partial(_wsl_windows_profiles, loop=_running_event_loop())
            listed = _run_resolution_bounded(
                logical_home, lambda _home: wsl(oldest=_HOME_TARGETS_TTL_MAX_SECS), budget=budget
            )
            roots = None if listed is None else roots._replace(wsl_profiles=listed)
    except PathResolutionStalled as exc:
        roots, cause = None, exc.cause
    if roots is None:
        raise PathResolutionStalled(
            logical_home, _stall_prefix(logical_home), cause=cause, stage=StallStage.ROOTS
        )
    if roots.git_home:
        # Git's home may sit on a share the profile does not, so it is resolved in a
        # call of its own and a stall is charged to its own prefix. It still refuses,
        # under the invariant above: the gate compares only against roots resolved
        # fresh, and a stale or lexical Git home is neither.
        git_home, lexical = roots.git_home[0], roots
        cause = StallCause.RESOLUTION_FAILED
        try:
            anchored = _run_resolution_bounded(git_home, lambda _: _git_home_anchored(lexical))
        except PathResolutionStalled as exc:
            anchored, cause = None, exc.cause
        if anchored is None:
            raise PathResolutionStalled(
                git_home, _stall_prefix(git_home), cause=cause, stage=StallStage.ROOTS
            )
        return anchored
    return roots


def _decision_roots(*, inline: bool = False) -> _ResolvedRoots:
    """Resolve the anchor roots for ONE gate decision.

    A decision matches a path against several lists, and hands the roots resolved here to
    every :func:`_home_dir_targets` lookup. They are fresh for each decision, or inside
    :func:`gate_walk.one_walk` for the walk; the ``/mnt/c/Users`` listing among them is each
    decision's own in both, begun under ``_HOME_TARGETS_TTL_MAX_SECS`` (8 s if longer) ago
    unless the inline gate listed it, and, off the loop, finished within
    ``_WSL_LISTING_TTL_SECS``. *inline* as :func:`_home_dir_targets`.
    """
    if inline:
        from kiro_crew.gate_walk import shared_roots  # an MCP helper never comes here

        unlisted = functools.partial(_resolve_root_anchors, profiles=False)
        roots = shared_roots(str(Path.home()), _ANCHOR_ENVS, unlisted, _held_roots)
        return roots._replace(wsl_profiles=_wsl_windows_profiles(oldest=_HOME_TARGETS_TTL_MAX_SECS))
    return _resolved_root_key()


def _home_dir_targets(
    home_dirs: list[str], *, inline: bool = False, roots: _ResolvedRoots | None = None
) -> set[str]:
    """TTL-cached :func:`_home_dir_targets_uncached`.

    Keyed on the *home_dirs* list plus the RESOLVED home and crew-home roots
    (see the note above the constant for why the raw env vars are not enough).

    *inline* resolves the anchors and rebuilds the set on the CALLING thread
    instead of through the bounded ``mc-pathres`` hop -- the same stance
    :func:`sandbox_credential_targets` takes, and for the same reason: the
    bound exists to keep the EVENT LOOP responsive, and a caller that is
    already on a worker thread gains nothing from it while its submissions
    queue ahead of the loop's own. Reserved for :func:`is_sensitive_resolved_path`,
    whose contract is exactly such a caller. The freshness invariant is kept:
    the roots are still resolved on every call and key the cache, so a repointed
    root still invalidates; what changes is only WHERE the ``realpath`` runs. A
    wedged mount blocks the calling thread here rather than raising a stall --
    which is what the same thread's own ``os.walk`` on that mount does anyway --
    except each WSL users folder but ``/mnt/c/Users``: its own listing job lists it and resolves
    the floor entries under it, its first listing waited for at most the rebuild budget, so the
    build reads nothing there; a set that fences one is kept for the floor expiry only.

    *roots* is :func:`_decision_roots`'s answer, from a gate that looks up several
    lists for one decision; ``None`` resolves them here. Either way they were
    resolved for this decision, never kept across decisions (a WSL users folder's listing in
    them answers until it is ``_WSL_LISTING_TTL_SECS`` old, and on the event loop until a newer
    one returns: ``/mnt/c/Users``'s, either way, for under ``_HOME_TARGETS_TTL_MAX_SECS`` (8 s if
    longer) from its start, but for one the inline gate listed itself for the decision).

    ponytail: the returned set is the cached instance, not a copy — both
    callers only iterate it. A future caller that MUTATES the result would
    poison the cache for every other caller; copy here if that ever happens.
    """
    # Resolve the roots ONCE and use the same tuple for both the key and the
    # build. Resolving separately lets a root symlink repointed between the two
    # reads file one root's targets under the other root's key — a fail-OPEN
    # TOCTOU, pinned by the regression test
    # test_roots_are_resolved_once_for_key_and_build.
    if inline:
        if roots is None:
            roots = _resolve_root_anchors(str(Path.home()))
        cached = _home_targets_cache.get((tuple(home_dirs),) + roots)
        if cached is not None and time.monotonic() < cached[0]:
            return cached[1]
        with _home_targets_inline_lock:
            # Resolve after acquiring: a queued worker must not reuse anchors
            # captured before another worker's potentially slow rebuild.
            roots = _resolve_root_anchors(str(Path.home()))
            return _cached_home_dir_targets(home_dirs, roots, inline=True)
    if roots is None:
        roots = _resolved_root_key()
    return _cached_home_dir_targets(home_dirs, roots, inline=False)


def _cached_home_dir_targets(
    home_dirs: list[str], roots: _ResolvedRoots, *, inline: bool
) -> set[str]:
    """Share the target cache while coalescing inline builders at the caller."""
    key = (tuple(home_dirs),) + roots
    now = time.monotonic()
    cached = _home_targets_cache.get(key)
    if cached is not None and now < cached[0]:
        return cached[1]
    if inline:
        targets = _home_dir_targets_uncached(home_dirs, roots)
    else:
        targets = _rebuild_targets_bounded(home_dirs, roots)
    # Read the clock AGAIN, and start the expiry here rather than at ``now``.
    # Two reasons, neither of them visible while a rebuild costs 2ms. The interval
    # between the two reads is the measured cost the expiry is a multiple of.
    # And an expiry that started BEFORE the build would already have elapsed by
    # the time a contended build returned -- a 2s build under a 0.1s expiry
    # hands back an entry that is expired on arrival, so the next call rebuilds
    # again and the cache stops being a cache exactly when it matters most.
    built_at = time.monotonic()
    # Read the flag off the built set, defaulting to the fail-safe answer: a test
    # double or any future builder that returns a plain ``set`` carries no
    # attribute and gets the floor rather than the long expiry.
    differed = bool(getattr(targets, "resolution_differed", True))
    # A set that holds a fence (an entry under _ANY_PROFILE) is kept for the floor expiry only.
    fenced = any(_ANY_PROFILE in t for t in targets)
    _report_expiry_pin(home_dirs, differed, fenced=fenced)
    ttl = _home_targets_ttl(max(0.0, built_at - now), resolution_differed=differed or fenced)
    # Bound the dict: the key space is tiny (two constant home_dirs lists ×
    # roots), but a test or embedder that churns KIROCREW_HOME must not grow it
    # without limit.
    if len(_home_targets_cache) > 32:
        _home_targets_cache.clear()
    _home_targets_cache[key] = (built_at + ttl, targets)
    return targets


def _rebuild_targets_bounded(home_dirs: list[str], roots: _ResolvedRoots) -> set[str]:
    """Rebuild the target set on the ``mc-pathres`` pool.

    The anchors -- ``$HOME``, the ``KIROCREW_HOME`` / ``KIRO_HOME`` / adapter
    override roots and the ~40 keystone leaves under them -- are the paths the
    sensitive-target set is built FROM, as opposed to the agent-supplied
    candidate checked AGAINST it.  They are deliberately NOT ``realpath``'d
    inline on the event loop every time the target cache expires: on a Windows
    desktop under heavy disk load (a full test run plus several subagents, all
    being scanned by real-time antivirus) ``realpath($HOME)`` blocks past the
    25s loop-stall watchdog from inside ``on_tool_call``, and the gateway exits
    with every in-flight turn -- the same crash the bounded candidate
    resolution already prevents for the OTHER half of the check.

    The whole rebuild is ONE pool job, not one per leaf: a single bash command
    can drive ~200 rebuilds (``test_chained_cd_expansions_do_not_blow_up_the_gate``),
    and 40 thread hops per rebuild is what turns a 9s gate into a 15s one.  The
    stall bookkeeping is charged to ``roots.home``'s prefix, the mount every
    anchor ordinarily lives under and the one the crash dumps named.

    It carries its OWN budget (``_PATH_RESOLVE_REBUILD_TIMEOUT_SECS``) because that
    single job does a few hundred ``realpath`` calls where a candidate resolution does one or
    two: sharing the candidate's budget sized the wait to the wrong work and let an
    ordinarily-slow rebuild on a loaded host read as a stalled mount.

    A rebuild that does not complete canonically within the budget RAISES, and
    every gate turns that into a refusal -- the same invariant as
    :func:`_resolved_root_key` (see the comment there for the three weaker
    fallbacks review found open: lexical spellings, a UNC skip, and serving the
    previous canonical set).  A pool fault is treated exactly like a stall, and
    a UNC home is probed here too (bounded): the candidate-side UNC shortcut is
    about tokens, not about the fence.  The stall is recorded, so the rebuild
    does not re-probe the wedged mount on every expiry -- it refuses without touching
    the filesystem until the cooldown lapses.
    """
    cause = StallCause.RESOLUTION_FAILED
    try:
        targets = _run_resolution_bounded(
            roots.home,
            lambda _home: _home_dir_targets_uncached(home_dirs, roots),
            budget=_PATH_RESOLVE_REBUILD_TIMEOUT_SECS,
        )
    except PathResolutionStalled as exc:
        targets, cause = None, exc.cause
    if targets is None:
        raise PathResolutionStalled(
            roots.home, _stall_prefix(roots.home), cause=cause, stage=StallStage.TARGETS
        )
    return targets


#: How long one listing of the apps' declared rows is reused (where it is reused at all,
#: :class:`_AppRowsListing`). Only a declaration added within this window, by a change
#: the gateway did not record itself, can be missing from the tool gate: a listing never
#: drops a fence that stood when it was taken, a recorded install, update or uninstall
#: retires it at once (``credential_masks.declarations_generation``), and a running
#: agent's OS sandbox reads the declarations only at its spawn anyway.
_APP_ROWS_TTL_SECS = 1.0
#: A listing's deadline: the anchor rebuild's budget, under its own name so a test can
#: hold the listing without cutting the rebuild short too.
_APP_ROWS_BUDGET_SECS = _PATH_RESOLVE_REBUILD_TIMEOUT_SECS
#: How long a listing stays the one in flight. The next pooled check after that with no
#: fresh listing to reuse abandons it (its thread stays held until it returns) and lists
#: afresh, unless the listing abandoned before it still runs: so abandoning holds at most
#: one more thread of each kind, which the pool has a spare worker for, and while no
#: earlier abandoned listing still runs, a stuck listing refuses checks this long.
_APP_ROWS_ABANDON_SECS = 4 * _APP_ROWS_BUDGET_SECS
#: The clock a listing's expiry and age are read from, patched by tests.
_app_rows_clock = time.monotonic


def _declarations_generation() -> int:
    from kiro_crew.apps import credential_masks  # call time: security never loads apps

    return credential_masks.declarations_generation()


def _list_for_home(lister: Callable[[], _Listed], home: str) -> _Listed:
    """Run *lister* for the ``KIROCREW_HOME`` a listing was submitted for, or refuse.

    A pooled listing can start after its submitter's environment changed, and listing
    then would resolve, and create, a data home no check asked about. So it refuses as a
    stall instead, which the waiting check turns into a refusal.
    """
    if os.environ.get("KIROCREW_HOME", "") != home:
        listed = home or str(Path.home())
        raise PathResolutionStalled(
            listed, _stall_prefix(listed), cause=StallCause.HOME_CHANGED, stage=StallStage.APP_ROWS
        )
    return lister()


def _listed_rows(listing: _AppRowsListing[_Listed], *, inline: bool = False) -> _Listed:
    """*listing*'s rows, listed within a deadline, or from a fresh listing to reuse.

    The listing reads the filesystem, so a caller takes it on the ``mc-pathres``
    threads and waits at most :data:`_APP_ROWS_BUDGET_SECS`. A listing that misses it
    raises :class:`PathResolutionStalled`, which every gate turns into a refusal, and
    stays the one listing in flight for its data home and declarations generation: a
    later pooled caller with no fresh listing to reuse refuses at once rather than wait
    again or start another. A listing in
    flight for :data:`_APP_ROWS_ABANDON_SECS` is abandoned with one warning, and the
    next such caller lists afresh within its own deadline, unless the listing abandoned
    before it still runs: so abandoning a wedged listing holds at most one more thread
    of its kind, which the pool has a spare worker for, and costs at most one more
    deadline, not one per call. *inline* lists
    on the calling thread instead, for :func:`is_sensitive_resolved_path`'s
    worker-thread caller, which must make no pool submission. A listing is reused for
    at most :data:`_APP_ROWS_TTL_SECS`, on the event loop always and elsewhere when
    *listing* says so.

    Rows are only ever served for the declarations generation current when they are
    returned: a check never joins a listing begun before the last recorded install,
    update or uninstall, and a listing such a change overtook is discarded and taken
    again, within the same deadline. One overtaken twice refuses as a stall.
    """
    home = os.environ.get("KIROCREW_HOME", "")
    deadline = time.monotonic() + _APP_ROWS_BUDGET_SECS
    for _attempt in range(2):
        generation = _declarations_generation()
        abandoned_after: float | None = None
        with listing.lock:
            cached = listing.cache if (listing.reuse_off_loop or _on_event_loop()) else None
            if (
                cached is not None
                and cached[1] == home
                and cached[2] == generation
                and _app_rows_clock() < cached[0]
            ):
                return cached[3]
            if inline:
                pending = None
            else:
                pending = listing.pending
                now = _app_rows_clock()
                if (
                    pending is not None
                    and not pending[2].done()
                    and now - pending[4] >= _APP_ROWS_ABANDON_SECS
                    and (listing.abandoned is None or listing.abandoned.done())
                ):
                    listing.abandoned = pending[2]
                    abandoned_after, pending = now - pending[4], None
                if (
                    pending is None
                    or pending[0] != home
                    or pending[1] != generation
                    or pending[2].done()
                ):
                    future = path_resolve_executor().submit(
                        functools.partial(_list_for_home, listing.lister, home)
                    )
                    pending = (home, generation, future, False, now)
                    listing.pending = pending
        if abandoned_after is not None:
            logger.warning(
                "the %s listing has not returned in %.0fs; abandoned it and listing again",
                listing.name,
                abandoned_after,
            )
        if pending is None:
            rows = listing.lister()
        else:
            budget = 0.0 if pending[3] else max(0.0, deadline - time.monotonic())
            try:
                rows = pending[2].result(timeout=budget)
            except FuturesTimeoutError:
                with listing.lock:
                    if listing.pending is pending:
                        listing.pending = (*pending[:3], True, pending[4])
                listed = home or str(Path.home())
                raise PathResolutionStalled(
                    listed,
                    _stall_prefix(listed),
                    cause=(
                        StallCause.LISTING_IN_FLIGHT if pending[3] else StallCause.LISTING_TIMEOUT
                    ),
                    stage=StallStage.APP_ROWS,
                ) from None
        current = _declarations_generation() == generation
        with listing.lock:
            if (
                pending is not None
                and listing.pending is not None
                and listing.pending[2] is pending[2]
            ):
                listing.pending = None
            if current:
                listing.cache = (_app_rows_clock() + _APP_ROWS_TTL_SECS, home, generation, rows)
        if current:
            return rows
    listed = home or str(Path.home())
    raise PathResolutionStalled(
        listed, _stall_prefix(listed), cause=StallCause.LISTING_OVERTAKEN, stage=StallStage.APP_ROWS
    )


def _list_app_readonly_dir_rows() -> tuple[str, ...]:
    """List the ``agentReadOnlyDirs`` rows: scans ``apps/``, stats each manifest and record."""
    from kiro_crew.apps import agent_readonly_dirs  # call time: security never loads apps

    return agent_readonly_dirs.write_protected_home_paths()


class _AppMaskRows(NamedTuple):
    """The installed apps' ``credentialMasks`` as gate rows, less what the static lists hold."""

    #: Fenced with everything beneath them, as a ``_SENSITIVE_HOME_DIRS`` row is.
    rows: tuple[str, ...]
    #: Whose ``.tmp`` / ``.lock`` children are fenced, as a ``_KEYSTONE_ARTIFACT_PARENTS`` one's.
    artifact_parents: tuple[str, ...]


def _list_app_credential_mask_rows() -> _AppMaskRows:
    """List the installed apps' ``credentialMasks`` as gate rows, the same way.

    Only a declared leaf's own directory takes the artifact rule, as in
    ``_KEYSTONE_ARTIFACT_PARENTS``: a directory fenced because its declaration could not
    be read holds every temp a write stages in it, and the one it sits in is not the
    app's data. A row the static lists already hold is left out (a built-in's record
    repeats its shipped declaration), so with only the built-ins there is nothing to match.
    """
    from kiro_crew.apps import credential_masks  # call time: security never loads apps

    listed = credential_masks.tool_gate_home_rows()
    parents = {row.rsplit("/", 1)[0] for row in listed.declared}
    return _AppMaskRows(
        tuple(sorted({*listed.declared, *listed.unreadable}.difference(_SENSITIVE_HOME_DIRS))),
        tuple(sorted(parents.difference(_KEYSTONE_ARTIFACT_PARENTS))),
    )


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


#: The write gate's ``agentReadOnlyDirs`` rows. It runs once per file-edit call, so only
#: the event loop reuses a listing; any other thread lists afresh, as the sandbox does at
#: a spawn. The lister is looked up at call time so a test can patch it.
_APP_READONLY_ROWS = _AppRowsListing(
    "app-readonly-dirs", lambda: _list_app_readonly_dir_rows(), reuse_off_loop=False
)
#: The read gate's rows for the installed apps' ``credentialMasks`` (the shipped
#: built-ins' are static rows in ``paths_lists``). That gate runs on every file a bulk
#: walk or indexer opens from its worker thread, so every thread reuses a listing.
_APP_CREDENTIAL_MASK_ROWS = _AppRowsListing(
    "app-credential-masks", lambda: _list_app_credential_mask_rows(), reuse_off_loop=True
)


def _app_readonly_dir_rows() -> list[str]:
    """The ``agentReadOnlyDirs`` apps declare, as write-only rows (:func:`_listed_rows`)."""
    rows: tuple[str, ...] = _listed_rows(_APP_READONLY_ROWS)
    return list(rows)


def _app_credential_mask_rows(*, inline: bool = False) -> _AppMaskRows:
    """The installed apps' ``credentialMasks``, as read+write rows (:func:`_listed_rows`).

    Every installed tree's and retained record's declaration, adopted former built-ins
    included, at both data-home prefixes; a manifest that is there but does not read
    cleanly fences its app's whole data directory instead
    (``credential_masks.tool_gate_crew_leaves``).
    """
    return _listed_rows(_APP_CREDENTIAL_MASK_ROWS, inline=inline)


def _machine_token_targets(*, inline: bool = False) -> set[str]:
    """The KAS machine token file as read+write targets, or empty when machine mode is off.

    An absolute path, not a ``$HOME`` row: the host puts the file wherever it likes
    (``agent.kas_token_path``, ``agent_sdk/kas_machine.py``). Fenced as itself and as
    its resolved form, folded as every target is; only the engine reads it, by
    opening it itself, so no agent file tool needs it. *inline* is
    :func:`_home_dir_targets`'s flag of the same name. A resolution that stalls raises
    :class:`PathResolutionStalled`, which the gate refuses.
    """
    from kiro_crew.agent_sdk.kas_machine import fenced_token_path  # call time

    path = fenced_token_path()
    if not path or not os.path.isabs(path):
        return set()
    resolved = os.path.realpath(path) if inline else _realpaths_or_none([path])[0]
    return {_match_fold(p) for p in (os.path.normpath(path), resolved) if p}
