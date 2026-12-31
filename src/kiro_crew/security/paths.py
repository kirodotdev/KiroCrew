"""Keystone: the sensitive-path lists, the resolver, the gates.

This is the always-on floor. Every other tier can be narrowed on the argument
that the OS sandbox sees the same thing; these declarations are the record of
what must stay unreadable and unwritable to the agent no matter which sandbox is
in force, and the gates below are what roughly forty modules import by name.

The comments on the declarations (``paths_lists``) carry more weight than the
code does: each one
records why an entry sits on the read-plus-write floor rather than the write-only
tier, which is not recoverable from the list itself. Read them before adding,
moving or removing an entry.

Layered internally. Layer one is declarations, predicates, the bounded resolver
and the public path gates, and it reads nothing else in this package. Layer two is
the command-line orchestrator, :func:`is_sensitive_bash_command`: it composes the
egress tier and the rules catalog, both of which load-import layer one, so it
reaches them through call-time imports in the one body that needs them. The fence
between the two layers is a comment and this module's load-time import list, not
a second file.

Layer one lives in owner modules beside this one, and this module is the import
path of every name they define: ``paths_lists`` holds the declarations,
``paths_resolver`` the bounded resolver, ``paths_wsl_profiles`` the Windows profiles a
WSL host mounts, ``paths_app_rows`` the state of each listing of the rows installed apps
declare, and ``paths_targets`` the home-directory target sets built from them.
The public path gates, their matchers, the scan-size ceiling and layer two stay here.
A read through this module answers with the owner's object, and a write reaches every
owner that binds the name (:mod:`kiro_crew._facade_mirror`).

The command-line gate does not match paths. Sensitive paths are enforced by the OS
sandbox on the agent's process tree and by :func:`is_sensitive_path` on every
resolved path the file tools open; a regex over the text of a shell command added
no protection on top of those and denied ordinary read-only commands, so the
orchestrator carries only the size ceiling, the IMDS detector and the
environment-credential detector.

The resolver is bounded on purpose. A path check runs synchronously on the event
loop against an agent-supplied token, so a stalled automount under that token
would wedge the gateway. Resolution is therefore off-loaded to a small dedicated
pool with a deadline, and a stall fails CLOSED for every path under the stalled
prefix until the mount answers again.
"""

from __future__ import annotations

import asyncio
import importlib as _importlib
import logging
import math
import ntpath
import os
import sys as _sys
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, Sequence

from kiro_crew.edition_install_fence import install_root_write as _install_root_write

from .diagnostics import annotate_refusal, refusal_diagnostic

logger = logging.getLogger(__name__)


#: Longest command ``is_sensitive_bash_command`` will scan. Longer input is
#: REFUSED, not skipped and not scanned: both detectors the gate runs are linear
#: in the subject, so this bound is what turns "linear" into a hard wall-clock
#: ceiling for a gate that runs synchronously on the event loop under a 25 s
#: watchdog (``dashboard.loop_stall_exit_after_secs``). The same number bounds
#: each tool_input string in ``llm_helpers``; a legitimate command this long is a
#: heredoc writing a file, and the tool-input tier already refuses it, so the
#: tiers agree.
MAX_SCANNABLE_COMMAND_CHARS = 20 * 1024

#: Ceiling on a cron SCRIPT BODY the source-body detectors in ``mcp_cron`` will scan.
#: It is a different number from the command ceiling because the two subjects have
#: different legitimate sizes: 20 KiB of shell on one ``Bash`` call is a heredoc, while
#: 20 KiB of cron script is an ordinary script, and a size-keyed refusal there is
#: permanent (re-fired on every tick until someone edits the file). Still a hard
#: ceiling: the full-text detectors are linear, so this bounds their wall time on the
#: event loop. ``mcp_cron._MAX_SCRIPT_SCAN_BYTES`` aliases it so the reader admits
#: exactly what the detectors will scan.
MAX_SCANNABLE_SOURCE_BODY_CHARS = 256 * 1024


def _oversize_refusal(length: int, limit: int) -> str:
    """The pass-0 refusal, in ONE spelling.

    Both entry points refuse above their own ceiling and both must say so the same
    way, because an operator reading the reason is being told which number to compare
    their input against.
    """
    return (
        "Blocked: input is too large to security-scan "
        f"({length} chars > {limit} limit); refused rather than left unscanned"
    )


def _path_in_home_dirs(
    path_str: str,
    home_dirs: list[str],
    base_dir: str | None = None,
    *,
    strict: bool = False,
    pre_resolved: bool = False,
    candidates: set[str] | None = None,
    roots: _ResolvedRoots | None = None,
) -> bool:
    """Return True if *path_str* resolves under any of *home_dirs* (``$HOME``-relative).

    Shared matching core for :func:`is_sensitive_path` (read+write gate,
    ``_SENSITIVE_HOME_DIRS``) and :func:`is_sensitive_write_path` (write-only
    gate, the read+write set PLUS ``_WRITE_PROTECTED_HOME_PATHS``). Keeping one
    implementation means the symlink/casefold hardening below cannot drift
    between the two gates.

    ── Symlink robustness ──
    A workspace symlink pointing at ``~/.aws/credentials`` (absolute OR relative
    ``../../.aws/credentials`` traversal) must NOT be readable through the link.
    We therefore check MULTIPLE candidate forms of the input and return True if
    ANY of them lands in a matched location:

      1. the fully symlink-RESOLVED canonical target (``realpath`` /
         ``Path.resolve`` — follows every symlink in the chain, including
         intermediate directories and the final component).  This is what
         defeats the symlink bypass: the resolved target of the link is
         ``~/.aws/credentials`` even though the link's own name is benign.
      2. the LEXICALLY-normalized path (no symlink following) and the raw
         expanded string — so a path that *textually* names a matched dir is
         still caught when resolution fails (dangling link, permission error).

    ``base_dir`` anchors a *relative* input against the caller's known working
    directory (e.g. the agent's workspace cwd) so a relative title like
    ``sub/cfg.ini`` resolves against the real directory rather than whatever CWD
    the gateway process happens to have.  Absolute inputs are unaffected;
    ``base_dir=None`` preserves the historical CWD-relative behavior.
    ``pre_resolved`` is :func:`_candidate_forms`'s flag of the same name, and
    such a caller is by contract on its own worker thread, so the anchors are
    resolved inline as well (``_home_dir_targets(inline=True)``): the whole
    check then performs no ``mc-pathres`` submission. *candidates* is
    :func:`_candidate_forms`'s answer for these arguments, and *roots*
    :func:`_decision_roots`'s, from a caller that matches one path against several
    lists (:func:`_matches_gate_rows`), so one decision resolves each once.

    A candidate at a floor entry in a profile of a WSL users folder the target set fences
    (its drive has no usable listing, :func:`paths_wsl_profiles._wsl_windows_profiles`), or
    under one, is a stall, not a match (:func:`_raise_if_fenced`).
    """
    if not path_str:
        return False

    try:
        if candidates is None:
            candidates = _candidate_forms(path_str, base_dir, pre_resolved=pre_resolved)
        # The anchors are bounded the same way (see _rebuild_targets_bounded):
        # a stall with no prior canonical resolution to serve refuses too.
        sensitive_targets = _home_dir_targets(home_dirs, inline=pre_resolved, roots=roots)
        _raise_if_fenced(candidates, sensitive_targets)
        from kiro_crew.config.paths import scratch_root_override_path_hint

        scratch_override = scratch_root_override_path_hint()
        if scratch_override is not None:
            from kiro_crew.agent_scratch_trees import OWNERS_FILENAME, TREE_INDEX_FILENAME

            scratch_targets = (
                {os.path.realpath(os.path.expanduser(scratch_override))}
                if pre_resolved
                else _candidate_forms(str(scratch_override))
            )
            scratch_parents = {_match_fold(target) for target in scratch_targets}
            for cand in candidates:
                cand_cf = _match_fold(cand)
                if (
                    os.path.basename(cand_cf) in (TREE_INDEX_FILENAME, OWNERS_FILENAME)
                    or cand_cf.endswith(".tmp")
                ) and os.path.dirname(cand_cf) in scratch_parents:
                    return True
    except PathResolutionStalled:
        # Canonical form unavailable (wedged mount under the path): refuse.  A
        # lexical-only match here would pass a workspace symlink into a
        # credential store for the length of the stall.  A *strict* caller
        # (``sensitive_path_refusal``) wants to REPORT that as what it is rather
        # than as a match, so it gets the exception; the refusal is the same.
        if strict:
            raise
        return True

    # Case-fold both sides for the membership test.  On a case-insensitive
    # filesystem (macOS APFS/HFS+ default — a supported platform) the OS opens
    # ``~/.kirocrew/Security_Policy.json`` and ``~/.kirocrew/security_policy.json``
    # as the SAME file, so a byte-exact comparison would let the agent write its
    # own governance ceiling via an alternate-case path. Folding is strictly more
    # protective (it can only ever over-match an alternate-case variant of an
    # already-sensitive path, which is itself suspicious), so it is safe on
    # case-sensitive Linux too — matching the IGNORECASE bash-read matcher.
    # A target is the candidate or one of its ancestors: look those up rather than
    # scanning every target (:func:`_has_target_ancestor`).
    return any(_has_target_ancestor(_match_fold(cand), sensitive_targets) for cand in candidates)


def _raise_if_fenced(candidates: set[str], targets: set[str], *, parents: bool = False) -> None:
    """Raise the stall of a fenced WSL users folder with a candidate in one of its profiles
    whose spelling there (:func:`paths_wsl_profiles._wsl_fence_spellings`) is one of
    *targets* or under one, or under *parents* sits directly in one. Any other candidate
    under the folder is left to the caller's usual match.
    """
    fences = _wsl_fenced_folders()
    for cand in candidates if fences else ():
        for folder, spelled in _wsl_fence_spellings(cand.casefold(), fences):
            if (
                os.path.dirname(spelled) in targets
                if parents
                else _has_target_ancestor(spelled, targets)
            ):
                # Aliased: bare, these names are facade-mirror exports (_loggable_stall_prefix).
                from .paths_resolver import StallCause as _StallCause
                from .paths_resolver import StallStage as _StallStage
                from .paths_resolver import _stall_prefix as _prefix

                cause, stage = _StallCause.INLINE_TIMEOUT, _StallStage.TARGETS
                raise PathResolutionStalled(folder, _prefix(folder), cause=cause, stage=stage)


def _is_keystone_publish_artifact(
    path_str: str,
    base_dir: str | None = None,
    *,
    strict: bool = False,
    pre_resolved: bool = False,
    parents: list[str] | None = None,
    candidates: set[str] | None = None,
    roots: _ResolvedRoots | None = None,
) -> bool:
    """Return True if *path_str* is the atomic-write temp or lock beside a keystone leaf.

    Closes the gap between a keystone leaf's FINAL name, which
    :data:`_SENSITIVE_HOME_DIRS` fences, and the intermediate inodes its publish
    actually goes through -- see :data:`_KEYSTONE_ARTIFACT_PARENTS` for why the rule is
    derived from the leaf list instead of restated per leaf.

    Two properties are load-bearing:

    - It reuses :func:`_candidate_forms` and :func:`_home_dir_targets`, so the
      symlink-resolution, casefolding and ``KIROCREW_HOME`` re-anchoring cannot drift
      from the main gate. A relocated crew home is covered because a
      ``<crew-prefix>``-rooted entry hits the prefix-stripping arm in
      :func:`_home_dir_targets_uncached`; a symlink aimed at a live temp is covered
      because the resolved form is one of the candidates.
    - The parent is compared for EQUALITY, not by prefix. An artifact is a direct child
      of the leaf's own directory, and a prefix test would sweep every descendant of the
      crew home whose name happens to end in ``.tmp`` -- far wider than this needs, in a
      directory that must stay readable.

    *parents* replaces :data:`_KEYSTONE_ARTIFACT_PARENTS` with that list plus the
    installed apps' declared masks' directories, *candidates* is the path's
    :func:`_candidate_forms` and *roots* the decision's anchor roots (all from
    :func:`_matches_gate_rows`).
    """
    if not path_str:
        return False
    try:
        artifact_parents = (
            _home_dir_targets(_KEYSTONE_ARTIFACT_PARENTS, inline=pre_resolved, roots=roots)
            if parents is None
            else _home_dir_targets(parents, inline=pre_resolved, roots=roots)
        )
        if candidates is None:
            candidates = _candidate_forms(path_str, base_dir, pre_resolved=pre_resolved)
        artifacts = {c for c in candidates if c.casefold().endswith(_KEYSTONE_ARTIFACT_SUFFIXES)}
        _raise_if_fenced(artifacts, artifact_parents, parents=True)
    except PathResolutionStalled:
        if strict:
            raise
        return True  # fail closed: see _path_in_home_dirs
    for cand in candidates:
        cand_cf = _match_fold(cand)
        # Suffixes are authored lowercase and the candidate is casefolded, so this is
        # the same case-insensitive comparison the rest of the gate makes -- on
        # macOS/Windows ``FOO.TMP`` and ``foo.tmp`` are the same file.
        if not cand_cf.endswith(_KEYSTONE_ARTIFACT_SUFFIXES):
            continue
        if os.path.dirname(cand_cf) in artifact_parents:
            return True
    return False


def _matches_gate_rows(
    path_str: str,
    home_dirs: list[str],
    base_dir: str | None = None,
    *,
    strict: bool = False,
    pre_resolved: bool = False,
    candidates: set[str] | None = None,
    roots: _ResolvedRoots | None = None,
) -> bool:
    """Return True if *path_str* is under *home_dirs* or is a crew-home leaf's publish artifact.

    *home_dirs* is a gate's static list (:data:`_SENSITIVE_HOME_DIRS`, or that plus
    :data:`_WRITE_PROTECTED_HOME_PATHS`), matched by :func:`_path_in_home_dirs`, and the
    artifacts are :func:`_is_keystone_publish_artifact`'s. The installed apps' declared
    credential masks (an adopted former built-in's included; the shipped built-ins' are
    static rows) get what a core crew-home secret leaf gets: their rows
    (``paths_targets._app_credential_mask_rows``) are matched as a list of their own when
    there are any, and their directories join the artifact parents. The path is
    resolved once for every list, and the static list is matched before the listing is
    taken, so a stall refuses there before any wait on it. A listing that misses its
    deadline refuses as a stalled resolution does (raised to a *strict* caller) unless
    the static lists match.

    The anchor roots are resolved once here too (:func:`_decision_roots`) and shared
    by every list, fresh for this decision. A caller that checks more lists after
    this one (:func:`sensitive_write_path_refusal`) passes its own *candidates* and
    *roots* so the whole decision still resolves each once.
    """
    if not path_str:
        return False
    if _is_device_namespace(path_str):
        return True  # refused as written: see _is_device_namespace
    try:
        if candidates is None:
            candidates = _candidate_forms(path_str, base_dir, pre_resolved=pre_resolved)
        if roots is None:
            roots = _decision_roots(inline=pre_resolved)
    except PathResolutionStalled:
        if strict:
            raise
        return True  # fail closed: see _path_in_home_dirs

    def under(rows: list[str]) -> bool:
        return _path_in_home_dirs(
            path_str,
            rows,
            base_dir,
            strict=strict,
            pre_resolved=pre_resolved,
            candidates=candidates,
            roots=roots,
        )

    if under(home_dirs):
        return True
    stalled: PathResolutionStalled | None = None
    try:
        rows, parents = _app_credential_mask_rows(inline=pre_resolved)
    except PathResolutionStalled as exc:
        rows, parents, stalled = (), (), exc
    if rows and under(list(rows)):
        return True
    try:
        token = _machine_token_targets(inline=pre_resolved)
    except PathResolutionStalled as exc:
        token, stalled = set(), stalled or exc
    if token and any(_match_fold(cand) in token for cand in candidates):
        return True
    # A canonical spelling is matched as itself, so a name with no artifact suffix is no
    # artifact, and skipping it spares the inline caller an anchor resolution.
    if (
        not pre_resolved
        or _fold_windows_alias(path_str).casefold().endswith(_KEYSTONE_ARTIFACT_SUFFIXES)
    ) and _is_keystone_publish_artifact(
        path_str,
        base_dir,
        strict=strict,
        pre_resolved=pre_resolved,
        parents=_KEYSTONE_ARTIFACT_PARENTS + list(parents),
        candidates=candidates,
        roots=roots,
    ):
        return True
    if stalled is None:
        return False
    if strict:
        raise stalled
    return True  # fail closed: see _path_in_home_dirs


# Credential dot-dirs denied as a path COMPONENT anywhere in an app-picked local
# folder. This broadens the `is_sensitive_path()` floor below, which resolves its
# entries relative to $HOME and pins `.kube`/`.docker` to single leaf files
# (`config`, `config.json`): membership here denies these directory names at any
# depth and covers those two dirs whole. `path_contains_sensitive()` supplies the
# complementary ancestor/root protection. Owned here so every consumer
# (design_critique's local-target guard, and an app backend through
# `backend_sdk.DENIED_ROOT_PARTS`) screens against the same set — a credential
# directory added for one app is automatically denied by the others.
DENIED_ROOT_PARTS = frozenset({".ssh", ".aws", ".gnupg", ".kube", ".docker"})


def is_sensitive_path(path_str: str, base_dir: str | None = None) -> bool:
    """Return True if the path points to a read+write-sensitive location.

    Used across every file-access surface (hooks.on_tool_call, validate_file_path,
    artifacts, dashboard file I/O, knowledge indexing) to block BOTH reads and
    writes of credential files and the governance trust-root
    (:data:`_SENSITIVE_HOME_DIRS`). See :func:`_path_in_home_dirs` for the
    symlink/casefold matching contract.

    Also covers a protected leaf's publish artifacts
    (:func:`_is_keystone_publish_artifact`): the temp an ``atomic_write`` renames over
    the leaf holds the leaf's full payload, so READ is blocked alongside write -- a
    write-only fence there would still disclose ``.env`` or ``token_signing.key`` to a
    reader that wins the race.

    And the installed apps' declared credential masks (:func:`_matches_gate_rows`),
    read from a listing, since an install can add one while the gateway runs.

    The decision is :func:`sensitive_path_refusal`'s plus :func:`as_written_refusal`'s,
    because Kiro Crew's own readers open the spelling as written. A stall is refused
    there (a string) and is therefore ``True`` here: the callers that only hold this
    boolean keep refusing fail-closed; what they lose is the distinct WORDING, which is
    the gate consumers' business.
    """
    if sensitive_path_refusal(path_str, base_dir) is not None:
        return True
    return as_written_refusal(path_str, base_dir) is not None


def is_sensitive_resolved_path(resolved: str, *, follow_expansions: bool = True) -> bool:
    """:func:`is_sensitive_path` for a path the caller has ALREADY canonicalised.

    Same decision and same targets, with NO ``mc-pathres`` submission on either
    half: the candidate is matched lexically, and the anchors (``$HOME``, the
    override roots, the keystone leaves) are resolved inline on the calling
    thread (:func:`_home_dir_targets` with ``inline=True``), fresh on every call
    and keying the same TTL cache the bounded path uses. *resolved* MUST be the
    output of ``os.path.realpath`` (or ``Path.resolve``) that the caller computed
    on its OWN worker thread: the only thing the bounded resolution would add for
    such an input is the same string back, since a canonical path has no link
    left to follow. Handing this an unresolved spelling is a link bypass, and
    calling it from the event loop forfeits the bound the pool exists to give
    that loop. A ``~`` or variable the gate would expand in *resolved* names another path,
    so that spelling is resolved inline on the calling thread unless *follow_expansions*
    is false, which a caller that must follow no link passes (the match stays lexical).
    On WSL so is a spelling with a Windows 8.3 short-shaped name, which ``realpath`` keeps
    (``paths_targets._candidate_forms``).
    Its callers are bulk WALKs that pass only paths they resolved, readers that
    just canonicalised, and two callers that must not resolve (they follow no link and expand
    no 8.3 name, and a miss cannot admit); every shape: ``docs/system-specs/modules/security.md``.

    Why a separate entry point rather than "just call the pool anyway": the pool
    is sized for the event loop (two workers by default, plus two for submitted calls --
    ``executors._MAX_PATH_RESOLVE_WORKERS`` -- so a wedged mount can pin at most
    that many threads), and it is FIFO. A walk over a thousand skill directories, each
    submitting a resolution the walk had already performed plus an anchor
    resolution per call, fills that queue from worker threads while the loop's
    own latency-critical resolutions wait behind it -- not for a slow disk, for
    the queue -- and the accumulated waits cross the loop-stall watchdog. The
    scanner's realpath is unbounded either way (it runs off the loop, and
    ``os.walk`` on the same mount is unbounded too), so the pool bought that
    caller nothing and cost the loop its budget.

    A wedged mount therefore does not surface here as a refusal: it blocks the
    calling thread inside ``realpath``, exactly as that thread's own walk of the
    same mount would. Nothing is admitted while it blocks. On WSL the mount table and the
    fixed ``/mnt/c/Users`` are read on the calling thread too, so that folder blocks as
    ``$HOME`` does (a table that cannot be read lists that folder alone), and each other
    Windows drive is listed, its profiles' floor entries resolved, on a thread of its own
    (:func:`paths_wsl_profiles._wsl_windows_profiles`). A drive is decided by its newest
    listing that finished; while it has none, or that one failed for a reason other than a
    missing users folder, this answers True for only a floor entry in any profile of its
    users folder, the paths under one and the publish temp or lock beside one (at once while
    a listing that missed the budget runs); every other path is decided as usual.
    """
    token = _resolve_expanded_inline.set(follow_expansions)
    try:
        if _matches_gate_rows(resolved, _SENSITIVE_HOME_DIRS, pre_resolved=True):
            return True
    finally:
        _resolve_expanded_inline.reset(token)
    return as_written_refusal(resolved, pre_resolved=True) is not None


def is_sensitive_canonical_path(resolved: str) -> bool:
    """The sensitive-path verdict for a path the CALLER already canonicalised.

    The one entry point for a reader that computed ``os.path.realpath`` or
    ``Path.resolve`` itself and would otherwise hand the result to
    :func:`is_sensitive_path`, which resolves it again on the ``mc-pathres``
    pool and fails closed when the pool misses its budget. Which gate answers
    depends on the calling thread, and that is decided here rather than by the
    caller's say-so:

    * Off the event loop, :func:`is_sensitive_resolved_path` answers inline: no
      pool submission, so a saturated pool cannot refuse a healthy file.
    * On the event loop, :func:`is_sensitive_path` answers, bounded: the inline
      anchor ``realpath`` the pre-resolved gate performs is the blocking call
      the pool exists to keep off the loop, and the anchors (the override
      roots) need not share the caller's mount.

    The decision is the same gate list either way; only the submission path
    differs. The canonical-spelling half of the contract stays the caller's:
    hand this the resolved spelling, never the raw one.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return is_sensitive_resolved_path(resolved)
    return is_sensitive_path(resolved)


def canonical_path_refusal(resolved: str) -> str | None:
    """:func:`is_sensitive_canonical_path` as reason-or-``None``: same gate per thread.

    Only the on-loop (bounded) gate can return the stall wording: off the loop a stall (a
    floor entry in a fenced WSL users folder) is refused with the match wording.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        if is_sensitive_canonical_path(resolved):
            return f"Blocked: access to sensitive path: {resolved}"
        return None
    return sensitive_path_refusal(resolved) or as_written_refusal(resolved)


#: The fixed opening of an unverifiable-path refusal. Consumers tell a stall from a
#: match with :func:`is_unverifiable_path_refusal`, a prefix test, and never by
#: searching the text: both refusals embed the caller-chosen path, and a prefix is
#: the one place that path cannot reach -- a substring test would let a path
#: spelled to contain the phrase pass itself off as a stall.
UNVERIFIABLE_PATH_PREFIX = (
    "Blocked: the path could not be verified against the sensitive-path list within "
    "the resolver budget"
)


def is_unverifiable_path_refusal(reason: str) -> bool:
    """True when *reason* is the stall refusal :func:`sensitive_path_refusal` produces.

    Structural, by the fixed prefix that precedes any caller-influenced text. The
    match refusal opens ``Blocked: access to sensitive path:`` instead, so no path
    spelling can move one refusal into the other's class.
    """
    return reason.startswith(UNVERIFIABLE_PATH_PREFIX)


def sensitive_path_refusal(path_str: str, base_dir: str | None = None) -> str | None:
    """The path tier of the tool gate: the refusal for *path_str*, or ``None``.

    Reason-or-``None`` like the other tiers (``is_sensitive_bash_command``,
    ``audit_bash_exfiltration``, ``is_denied``), so ``hooks.on_tool_call`` applies
    it the same way.

    The ONE decision: :func:`is_sensitive_path` is ``refusal is not None``, plus on Windows
    :func:`as_written_refusal` (below). A path
    whose canonical form (or whose anchors) could not be established within the
    resolve budget is refused exactly as a match is, fail-closed, and this function
    is never a way to let one through -- but the two refusals get different WORDS.
    A match is ``Blocked: access to sensitive path: <path>``. A stall opens with
    :data:`UNVERIFIABLE_PATH_PREFIX`, says the path is NOT a match, and quotes the
    path LAST: a stall reported as a match leads the agent reading it to conclude,
    reasonably and wrongly, that an ordinary project file holds a credential, that
    the session has been locked down, or that a different spelling might pass, and
    each of those costs a wasted round where "could not verify within budget, retry
    shortly" costs one wait.

    A spelling the gate expands is judged by its expansions alone; Kiro Crew's own readers,
    which open it as written, add :func:`as_written_refusal`.

    On Windows a stream of a file (:func:`_without_named_stream`) is refused when the file is.
    """
    refusal = _sensitive_path_refusal_as_named(path_str, base_dir)
    if refusal is None and (file_str := _without_named_stream(path_str)) != path_str:
        return _sensitive_path_refusal_as_named(file_str, base_dir)
    return refusal


def _without_named_stream(path_str: str) -> str:
    r"""*path_str* with a ``:stream`` or ``:stream:$TYPE`` suffix dropped from its last name.

    Windows opens ``C:\d\f:s`` as a stream of ``C:\d\f`` and creates ``f`` when it is
    absent, so the deny gates also judge the file the stream belongs to. Only a deny
    gate calls this: what a stream spelling is ALLOWED to reach is still matched as
    written. The drive (``C:``, a namespace prefix) is split off first, so it is never
    read as a stream. Identity off Windows, where ``:`` is an ordinary name byte.
    """
    # Aliased: the bare name is a facade-mirror export, served by __getattr__ not bound
    # as a global, and importing it unaliased redefines that export.
    from .paths_resolver import _ON_WINDOWS as _on_windows
    from .paths_resolver import _WIN_DEFAULT_STREAM_RE as _default_stream

    if not _on_windows:
        return path_str
    drive, rest = ntpath.splitdrive(path_str)
    cut = max(rest.rfind("\\"), rest.rfind("/")) + 1
    name, colon, stream = rest[cut:].partition(":")
    # A default stream (``::$DATA``) is the namespace fold's to drop, not this one's.
    if not name or not colon or _default_stream.fullmatch(colon + stream):
        return path_str
    return drive + rest[:cut] + name


def _sensitive_path_refusal_as_named(path_str: str, base_dir: str | None) -> str | None:
    """:func:`sensitive_path_refusal` for *path_str* exactly as named (no stream drop)."""
    try:
        matched = _matches_gate_rows(path_str, _SENSITIVE_HOME_DIRS, base_dir, strict=True)
    except PathResolutionStalled as exc:
        return _stall_refusal(exc, path_str)
    return f"Blocked: access to sensitive path: {path_str}" if matched else None


def profile_folder_refusal(
    path_str: str,
    *,
    canonical: bool = False,
    base_dir: str | None = None,
    resolve: bool = False,
    contains: bool = False,
    contains_under: tuple[str, ...] = (),
) -> str | None:
    """:func:`sensitive_path_refusal` matched against the Windows profile-folder rows' targets
    alone (no scratch-root rule), which a spelling can name where its realpath does not;
    *path_str* is matched as written (no expansion), anchored under *base_dir* when relative,
    and resolved as the gate resolves a spelling only when *resolve* is set; *canonical*
    answers as :func:`canonical_path_refusal` (anchors inline off the event loop, bounded on
    it); *contains* also matches an ancestor of a target, as :func:`path_contains_sensitive`
    does; a non-empty *contains_under* limits both matches (a path in a target, a folder
    holding one) to the targets under those roots."""
    inline = False
    if canonical:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            inline = True
    rows = [d for d in _SENSITIVE_HOME_DIRS if d in _PROFILE_FOLDER_LEAVES]
    try:
        candidates = _spelling_forms(path_str, base_dir, pre_resolved=not resolve)
        targets = _home_dir_targets(rows, inline=inline)
    except PathResolutionStalled as exc:
        return _stall_refusal(exc, path_str)
    folds = (str, _fold_same_file_alias, _fold_unc_namespace)  # the spellings the targets carry
    under = tuple(
        f"{_match_fold(fold(r)).rstrip(os.sep)}{os.sep}" for r in contains_under for fold in folds
    )
    held = {t for t in targets if t.startswith(under)} if under else targets
    ancestors = _target_ancestors(held) if contains else frozenset()
    matched = any(
        _has_target_ancestor(_match_fold(c), held) or _match_fold(c).rstrip(os.sep) in ancestors
        for c in candidates
    )
    return f"Blocked: access to sensitive path: {path_str}" if matched else None


def as_written_refusal(
    path_str: str,
    base_dir: str | None = None,
    *,
    pre_resolved: bool = False,
    contains: bool = False,
    handed: str | None = None,
) -> str | None:
    """The refusal for a spelling the gate reads by an expansion, judged as written.

    :func:`sensitive_path_refusal` judges a ``~``, a set ``$NAME`` or a ``%NAME%``
    (:func:`gate_expands_spelling`) by its expansions alone. Kiro Crew's own readers open it
    as written, so on Windows this judges that spelling, anchored under *base_dir* when
    relative, against the profile-folder rows' targets alone (:func:`profile_folder_refusal`):
    resolved as the gate resolves a spelling, unless the caller resolved it (*pre_resolved*:
    matched lexically, its anchors resolved as :func:`canonical_path_refusal` resolves them)
    or marked it (:func:`caller_canonicalised`: matched lexically). *handed* is the absolute
    spelling a reader was given before it resolved *path_str* itself: while a profile-folder
    root is held in its written spelling alone (:func:`_held_roots`) it is
    matched as written against those rows, since where such a root resolves is never looked
    up and so no realpath names it. *contains* also refuses a directory that holds such a
    target (:func:`path_contains_sensitive`). For *handed* only a store under a held root
    counts (a path in it, or with *contains* a folder holding it); a store whose folder
    resolves is left to the realpath check, as on a host with nothing held. A stall refuses
    with the unverifiable wording. ``None`` for any other spelling, and off Windows, where
    those rows do not exist.
    """
    if not _PROFILE_FOLDER_LEAVES:
        return None
    if handed is not None and (roots := _held_roots()):
        # A store whose folder resolves is left to the realpath check, for a path in or above it.
        held = profile_folder_refusal(
            handed, canonical=pre_resolved, contains=contains, contains_under=tuple(roots.values())
        )
        if held is not None:
            return held
    if not gate_expands_spelling(path_str):
        return None
    if pre_resolved:
        return profile_folder_refusal(
            path_str, base_dir=base_dir, canonical=True, contains=contains
        )
    marked = path_str == _caller_canonical.get()
    return profile_folder_refusal(
        path_str, base_dir=base_dir, resolve=not marked, contains=contains
    )


def sensitive_write_path_refusal(path_str: str, base_dir: str | None = None) -> str | None:
    """:func:`is_sensitive_write_path` as reason-or-``None``: same decision except the
    as-written half that boolean adds (:func:`as_written_refusal`); a stall still refuses,
    worded as the stall :func:`sensitive_path_refusal` words it. On Windows a stream of a
    protected file (:func:`_without_named_stream`) is refused as the file is."""
    refusal = _sensitive_write_path_refusal_as_named(path_str, base_dir)
    if refusal is None and (file_str := _without_named_stream(path_str)) != path_str:
        return _sensitive_write_path_refusal_as_named(file_str, base_dir)
    return refusal


def _sensitive_write_path_refusal_as_named(path_str: str, base_dir: str | None) -> str | None:
    """:func:`sensitive_write_path_refusal` for *path_str* exactly as named (no stream drop)."""
    if _is_device_namespace(path_str):
        return f"Blocked: access to sensitive path: {path_str}"  # before any candidate is built
    try:
        # One candidate and one anchor-root resolution for every list below.
        candidates = _candidate_forms(path_str, base_dir) if path_str else set()
        roots = _decision_roots() if path_str else None

        def under(rows: list[str]) -> bool:
            return _path_in_home_dirs(
                path_str, rows, base_dir, strict=True, candidates=candidates, roots=roots
            )

        matched = _matches_gate_rows(
            path_str,
            _SENSITIVE_HOME_DIRS + _WRITE_PROTECTED_HOME_PATHS,
            base_dir,
            strict=True,
            candidates=candidates,
            roots=roots,
        )
        matched = matched or under(_app_readonly_dir_rows())
        if not matched and (rule_rows := _permission_rule_rows()):
            matched = under(rule_rows)
        if not matched and (hooks_targets := _configured_kiro_hooks_targets()):
            # Absolute folders, matched as they are: a home-relative row would be
            # re-anchored under a relocated data home like the crew-home declarations.
            from kiro_crew.config.paths import at_or_under

            # A spelling that differs only in case or Unicode form is asked of the
            # volume, not folded: on one that keeps the difference it is another folder.
            matched = any(
                at_or_under(cand, target, candidate=True)
                for cand in candidates
                for target in hooks_targets
            )
        matched = matched or _native_store_write(path_str, base_dir)
        matched = matched or _install_root_write(path_str, base_dir)
        # Call-time imports: keep the modules off the MCP servers' import budget.
        from kiro_crew.app_manifest_files import app_manifest_write
        from kiro_crew.project_mcp_files import project_mcp_write

        project_mcp = project_mcp_write(path_str, base_dir) or app_manifest_write(
            path_str, candidates, roots
        )
        remedy = project_mcp or (
            matched and _path_in_home_dirs(path_str, _MCP_REGISTRY_ROWS, base_dir, strict=True)
        )
        matched = matched or project_mcp
        if not matched:  # call-time import: kept off the MCP listing path's budget
            from kiro_crew.sandbox_git_control import git_control_write

            matched = git_control_write(path_str, base_dir)
    except PathResolutionStalled as exc:
        return _stall_refusal(exc, path_str)
    if not matched:
        return None
    refusal = f"Blocked: write to protected path: {path_str}"
    return f"{refusal}. {MCP_REGISTRY_REMEDY}" if remedy else refusal


class UnverifiablePathRefusal(str):
    """A stall refusal that keeps which resolver branch refused and the prefix it names.

    A ``str`` because every gate and consumer reads a refusal as text, and the text is
    what the agent is shown. The transport floor's audit row reads the two fields off it
    (``permission_floor.audit_refusal``), so the row says why the path went unverified
    even where the text names no prefix: a stall that charged none names none.
    ``resolver_branch`` is ``<stage>.<cause>`` (``StallStage`` and ``StallCause``).
    """

    #: The two fields the row carries. ``resolver_branch`` is ``<stage>.<cause>``, built
    #: only from :class:`StallStage` and :class:`StallCause` ids, so it is never
    #: path-derived and cannot carry agent text. ``stalled_prefix`` IS path-derived, so
    #: it passes through :func:`_loggable_stall_prefix`, the only guard either needs.
    resolver_branch: str
    stalled_prefix: str

    # A default, as ``copy`` and ``pickle`` rebuild a ``str`` subclass from its text alone.
    def __new__(
        cls, reason: str, stall: PathResolutionStalled | None = None, path_str: str = ""
    ) -> UnverifiablePathRefusal:
        self = super().__new__(cls, reason)
        self.resolver_branch = f"{stall.stage}.{stall.cause}" if stall is not None else ""
        self.stalled_prefix = _loggable_stall_prefix(stall, path_str) if stall is not None else ""
        return self


#: What :func:`_loggable_stall_prefix` records in place of a candidate stall prefix the
#: gate built by expanding a ``$VAR``, ``~`` or a relative base. A fixed marker, never a
#: path, so the row still shows a prefix was computed and withheld rather than leaving the
#: field blank, and no expansion-derived value can reach the log through it.
_WITHHELD_STALL_PREFIX = "<expanded-withheld>"


def _loggable_stall_prefix(stall: PathResolutionStalled, path_str: str) -> str:
    """The stall prefix safe to RECORD in the audit row, or a fixed withheld marker.

    ``stall.prefix`` is the cooldown key, and for a CANDIDATE stall the gate took it from
    the EXPANDED path: ``_candidate_forms`` resolves ``$VARS``, ``~`` and a relative base
    dir before the prefix is computed. So a path the agent only NAMES as ``$SECRET/x``
    yields a prefix holding the VALUE of ``$SECRET``, which ``path_str`` itself does not
    show. Record the prefix only when it is a leading portion of the raw text, i.e.
    expansion added nothing the raw ``path_str`` does not already show; otherwise record
    :data:`_WITHHELD_STALL_PREFIX`, a fixed marker that is never a path. The anchor stages (roots, targets, app-rows)
    resolve ``$HOME`` / ``KIROCREW_HOME``, not agent text, so their prefix is
    operator-known and is always recorded. The cooldown key itself is unchanged; only
    what is logged is. The row's other added field, ``resolver_branch``, is built from
    enum ids alone and needs no guard.
    """
    # Aliased: the bare name is a facade-mirror export, served by __getattr__ not bound
    # as a global, and importing it unaliased redefines that export.
    from .paths_resolver import StallStage as _StallStage

    if stall.stage != _StallStage.CANDIDATE:
        return stall.prefix
    if _fold_windows_alias(path_str).casefold().startswith(stall.prefix.casefold()):
        return stall.prefix
    return _WITHHELD_STALL_PREFIX


def _stall_refusal(exc: PathResolutionStalled, path_str: str) -> UnverifiablePathRefusal:
    # Caller text follows the fixed prefix. The stalled prefix is named only while its
    # cooldown is open: most raises (wait allowance spent, pool saturated, load, clamped
    # grace) never charge it, so naming it there would blame the wrong cause. A stalled
    # anchor rebuild is charged to the home prefix and refuses paths outside it too, so
    # the wait names the checks that touch the prefix, not only paths beneath it.
    now = _path_resolve_clock()
    with _path_resolve_lock:
        until = _path_resolve_degraded.get(exc.prefix, (0.0, 0))[0]
    if until > now:
        cause = f": the check timed out under {exc.prefix!r}"
        wait = (
            f"Path checks that touch that prefix are refused for about "
            f"{max(1, math.ceil(until - now))} s more; retry the same call after that wait"
        )
    else:
        cause = ""
        wait = "Retry the same call after a short wait"
    return UnverifiablePathRefusal(
        f"{UNVERIFIABLE_PATH_PREFIX} (symlink resolution did not complete in time"
        f"{cause}), so it is refused fail-closed. "
        f"This is NOT a match: the path is not known to be sensitive. {wait}; do not "
        f"re-spell it. Path: {path_str!r}",
        exc,
        path_str,
    )


def path_contains_sensitive(
    dir_str: str, base_dir: str | None = None, *, pre_resolved: bool = False
) -> bool:
    """Return True if a read+write-sensitive location lies UNDER *dir_str*.

    The REVERSE direction of :func:`is_sensitive_path`: that gate answers "is
    this path inside a protected location?", this one answers "does this
    directory CONTAIN one?". A bulk operation rooted at *dir_str* — e.g. the
    Notes builtin's ``git add -A`` over an attached vault — sweeps every file
    below the root, so a root that is an ANCESTOR of a credential store (the
    home directory itself, or a parent of ``~/.ssh``) would stage and push the
    credentials wholesale even though the root is not itself a sensitive path.

    List-based, no filesystem walk: the known sensitive roots
    (:data:`_SENSITIVE_HOME_DIRS`, including the crew data-home secret leaves
    and any ``KIROCREW_HOME`` re-anchoring, plus the installed apps' declared
    credential masks) are matched against the directory's candidate forms by a
    set lookup of the directory among the targets' ancestors, so the check costs
    the same whatever the size of the tree under *dir_str*; on WSL a folder in a profile of
    a users folder the target set fences counts too when its spelling there
    (``_wsl_fence_spellings``) holds a floor entry, as the forward gate refuses those
    entries in every profile there. Shares :func:`_candidate_forms` and
    :func:`_home_dir_targets` with :func:`_path_in_home_dirs` so the
    symlink/casefold hardening cannot drift between the two directions.

    ``pre_resolved`` is :func:`_candidate_forms`'s flag of the same name, paired
    with inline anchors exactly as :func:`_path_in_home_dirs` pairs them, and it
    carries :func:`is_sensitive_resolved_path`'s preconditions verbatim: no
    ``mc-pathres`` submission on either half, *dir_str* MUST be the
    ``os.path.realpath`` the caller computed on its OWN worker thread, and a
    caller on the event loop forfeits the bound the pool exists to give it. See
    there for why a bulk walk may claim it. One question per directory, so the
    walk that asks it would pay a pool hop per directory for nothing.

    A spelling the gate expands is also judged as written (:func:`as_written_refusal`
    with *contains*), as a sweep rooted there opens it as written.
    """
    if not dir_str:
        return False
    if _is_device_namespace(dir_str):
        return True  # refused as written: see _is_device_namespace
    try:
        roots = _decision_roots(inline=pre_resolved)
        target_sets = [_home_dir_targets(_SENSITIVE_HOME_DIRS, inline=pre_resolved, roots=roots)]
        if app_rows := list(_app_credential_mask_rows(inline=pre_resolved).rows):
            target_sets.append(_home_dir_targets(app_rows, inline=pre_resolved, roots=roots))
        if token := _machine_token_targets(inline=pre_resolved):
            target_sets.append(token)
        candidates = _candidate_forms(dir_str, base_dir, pre_resolved=pre_resolved)
    except PathResolutionStalled:
        return True  # fail closed: see _path_in_home_dirs
    fences = _wsl_fenced_folders()
    for cand in candidates:
        # Normalize away a trailing separator so `/home/u/` and `/home/u`
        # produce the same prefix (a bare `/` or `C:\` root rstrips to ""/"C:",
        # whose prefix form still matches everything under it — correct: every
        # sensitive path is inside the filesystem root).
        cand_cf = _match_fold(cand).rstrip(os.sep)
        # In a profile of a fenced WSL users folder, also as its targets spell it there.
        spellings = [cand_cf, *(s for _, s in _wsl_fence_spellings(cand_cf, fences))]
        for targets in target_sets:
            # Equality (the dir IS the sensitive path) is is_sensitive_path's
            # job, but including it here fails safe for callers using only this
            # gate. A target lies under the directory exactly when the directory
            # is one of that target's ancestors (:func:`_target_ancestors`), so it
            # is looked up rather than every target scanned.
            if any(s in targets or s in _target_ancestors(targets) for s in spellings):
                return True
    refusal = as_written_refusal(dir_str, base_dir, pre_resolved=pre_resolved, contains=True)
    return refusal is not None


def is_sensitive_write_path(path_str: str, base_dir: str | None = None) -> bool:
    """Return True if the path must not be MODIFIED by an agent tool.

    Superset of :func:`is_sensitive_path`: everything that is read+write blocked
    PLUS the write-only-protected runtime config files
    (:data:`_WRITE_PROTECTED_HOME_PATHS`), which stay readable but must not be
    written by the agent. Enforced at the file-edit tool gate
    (``hooks.on_tool_call`` on the ACP ``edit`` kind) — see
    :data:`_WRITE_PROTECTED_HOME_PATHS` for the rationale.

    The publish-artifact clause is repeated from :func:`is_sensitive_path` rather than
    left to be inherited, because this gate is documented as a SUPERSET of it: omitting
    it here would leave a keystone temp writable through the edit gate while the
    read+write gate refused it, the same one-path-only hole the pairing notes above warn
    about.

    A spelling the gate expands is also judged as written (:func:`as_written_refusal`), as
    in :func:`is_sensitive_path`; the agent's edit gate asks
    :func:`sensitive_write_path_refusal`.
    """
    if sensitive_write_path_refusal(path_str, base_dir) is not None:
        return True
    return as_written_refusal(path_str, base_dir) is not None


def sensitive_home_dirs() -> tuple[str, ...]:
    """Public, read-only view of the read+write-blocked home-relative paths.

    Lets the security-posture surface (``security_posture_controls.py``) enumerate what
    :func:`is_sensitive_path` actually blocks without coupling to the private
    ``_SENSITIVE_HOME_DIRS`` name — the same rationale as
    :func:`get_credential_patterns`. Returned as a tuple so a caller cannot
    mutate the live blocklist.

    The static rows only: the installed apps' declared credential masks
    (:func:`_matches_gate_rows`) are listed per check and are not here, so a
    consumer that derives a fence of its own from this view (the ENFORCED harness's
    credential mask, the posture page) keeps the scope it had.
    """
    return tuple(_SENSITIVE_HOME_DIRS)


def write_protected_home_paths() -> tuple[str, ...]:
    """Public, read-only view of the write-only-protected home-relative paths.

    Companion to :func:`sensitive_home_dirs` — these stay readable but must not
    be written by an agent tool, the app-declared rows after the core ones.
    """
    return (*_WRITE_PROTECTED_HOME_PATHS, *_permission_rule_rows(), *_app_readonly_dir_rows())


def _permission_rule_rows() -> list[str]:
    """kiro-cli's permission rule leaves while their write fence is on.

    Off by default, so the agent may edit them as before; read live at each check, like
    ``mcp.honour_auto_approve`` is. A degraded read that cannot establish the owner's
    choice keeps the fence on.
    """
    try:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = live.snapshot() or KiroCrewConfig.load()
        if cfg._base_unreadable or cfg._overlay_unreadable or "mcp" in cfg.degraded_sections:
            logger.warning(
                "could not establish mcp.protect_kiro_permission_rules from degraded config; "
                "fencing"
            )
            on = True
        else:
            on = cfg.mcp.protect_kiro_permission_rules
    except Exception:  # noqa: BLE001 (an unreadable config must not drop an opted-in fence)
        logger.warning("could not read mcp.protect_kiro_permission_rules; fencing", exc_info=True)
        on = True
    return list(_KIRO_PERMISSION_RULE_LEAVES) if on is True else []


def _configured_kiro_hooks_targets() -> list[str]:
    """The ``agent.kiro_hooks_dir`` folder as absolute targets, so its hooks are fenced too.

    Crew reads the user's hooks from that folder instead of ``~/.kiro/hooks`` (which
    ``_WRITE_PROTECTED_HOME_PATHS`` fences), so an agent's file tools must not write
    there either. Read live from ``config.json`` at each check, as the hooks readers
    read it, and accepted by their rule (``resolve_kiro_hooks_dir``): the folder the
    setting resolves to, a relative one from this process's directory, must lie under
    the resolved ``$HOME``, not equal or hold one of ``kiro_state_roots`` (``~/.kiro``,
    the data home, ``KIRO_HOME``), not be, hold or sit inside the agent scratch root, not
    name anything but a folder, and contain no ``..`` path segment. Both the absolute
    written spelling and resolved folder are targets, matched as the volume compares
    names (``config.paths.at_or_under``).
    No targets when the setting is unset, unreadable or rejected: Crew then reads the
    default folder. The resolution
    goes through the gate's bounded resolver, so a stall raises
    :class:`PathResolutionStalled`, which the gate refuses.
    """
    try:
        from kiro_crew.config import config_path
        from kiro_crew.config.loader_locations import read_merged_config_files

        agent_section = read_merged_config_files(config_path()).get("agent")
        value = agent_section.get("kiro_hooks_dir") if isinstance(agent_section, dict) else None
        if not (isinstance(value, str) and value and "\0" not in value):
            return []
        # Reject ``..`` in the setting and its expanded spelling, as the reader does.
        from kiro_crew.config.paths import (
            _is_unsafe_home,
            kiro_hooks_dir_as_written,
            kiro_hooks_dir_has_parent_segment,
            peek_data_home,
        )

        written = str(kiro_hooks_dir_as_written(value))
        if kiro_hooks_dir_has_parent_segment(value) or kiro_hooks_dir_has_parent_segment(written):
            return []
        try:
            os.fsencode(value)
            os.fsencode(written)
        except (UnicodeEncodeError, ValueError):
            return []
        home = os.path.expanduser("~")
        # ``kiro_state_roots``, resolved below: the data home the readers use, so an
        # override they ignore moves neither root; ``KIRO_HOME`` as set.
        kiro_override = os.environ.get("KIRO_HOME")
        data_home = str(peek_data_home())
        roots = [
            os.path.join(home, ".kiro"),
            data_home,
            *([os.path.expanduser(kiro_override)] if kiro_override else []),
        ]
        # ``agent_scratch.scratch_root``, read without I/O (validating an override here could
        # wait on a share): until this process validates a set override the root is unknown.
        from kiro_crew.agent_scratch import _SUBDIR as _SCRATCH_SUBDIR
        from kiro_crew.config.paths import pinned_scratch_root_override

        scratch_known, override = pinned_scratch_root_override()
        scratch = str(override or os.path.join(data_home, _SCRATCH_SUBDIR))
    except Exception:  # noqa: BLE001 - an unreadable setting leaves Crew on the default
        logger.debug("could not read agent.kiro_hooks_dir for the file fence", exc_info=True)
        return []
    # Aliased, as in _loggable_stall_prefix: the bare names are facade-mirror exports.
    from .paths_resolver import StallCause as _StallCause
    from .paths_resolver import StallStage as _StallStage
    from .paths_resolver import _non_folders as _non_folders_of
    from .paths_resolver import _realpaths_or_none as _resolve_all
    from .paths_resolver import _run_resolution_bounded as _bounded
    from .paths_resolver import _stall_prefix as _prefix_of

    anchors = [written, home, scratch, *roots]

    def _resolve(_expanded: str) -> tuple[list[str | None], bool]:
        answers = _resolve_all(anchors)
        return answers, bool(answers[0] and _non_folders_of([answers[0]])[0])

    # In the resolver child within the gate's budget, as the root anchors are: a
    # folder that does not answer raises PathResolutionStalled, which the gate refuses.
    # The folders are configured, not the agent's, so a stall is the targets'.
    targets = _StallStage.TARGETS
    try:
        found = _bounded(written, _resolve)
    except PathResolutionStalled as exc:
        raise PathResolutionStalled(exc.path, exc.prefix, cause=exc.cause, stage=targets) from None
    if found is None:
        raise PathResolutionStalled(
            written, _prefix_of(written), cause=_StallCause.RESOLUTION_FAILED, stage=targets
        )
    (resolved, real_home, real_scratch, *real_roots), not_a_folder = found
    if not resolved or not real_home or not _strictly_under(resolved, real_home):
        return []
    if not_a_folder:
        return []  # not a folder: the readers reject it too
    if kiro_override and real_roots[2] and _is_unsafe_home(Path(real_roots[2])):
        del real_roots[2]  # ``kiro_home`` ignores it too; ``~/.kiro`` is already listed
    from kiro_crew.config.paths import at_or_under

    if any(r and at_or_under(r, resolved, candidate=False) for r in real_roots):
        return []  # holds Kiro state: the readers reject it too
    if (
        scratch_known
        and real_scratch
        and (
            at_or_under(resolved, real_scratch, candidate=False)
            or at_or_under(real_scratch, resolved, candidate=False)
        )
    ):
        return []  # in or holding the scratch folder: the readers reject it (unknown: fence)
    return list(dict.fromkeys(os.path.normpath(t) for t in (resolved, written)))


def _strictly_under(path: str, root: str) -> bool:
    return os.path.normcase(path).startswith(os.path.normcase(root.rstrip(os.sep)) + os.sep)


def crew_home_prefixes() -> tuple[str, ...]:
    """Public view of the known crew data-home prefixes.

    Used to classify a sensitive path as a Kiro Crew trust root vs. a third-party
    credential store when describing the posture.
    """
    return tuple(_CREW_HOME_PREFIXES)


def sandbox_credential_targets(exclude_leaves: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Absolute, on-disk-case credential targets for an OS sandbox deny list.

    Applies the SAME anchoring as :func:`_home_dir_targets_uncached` -- the
    ``$HOME`` projection of every :data:`_SENSITIVE_HOME_DIRS` leaf, plus each
    env-override re-anchor -- so a caller building a sandbox mask inherits the
    read gate's anchor rules instead of re-deriving them (the gate's WSL Windows
    profile anchors, :func:`paths_wsl_profiles._wsl_windows_profiles`, are not applied
    here, as ``KIROCREW_OS_HOME`` is not). That is the whole point
    of this living here: a mask that projected leaves under ``Path.home()`` only
    would silently miss a credential the operator relocated with
    ``KIROCREW_HOME``, ``CLAUDE_CONFIG_DIR`` or ``CLAUDE_HOME``, which is exactly
    the drift a hand-maintained list already produced once.

    Unlike the read gate's target set the paths are NOT casefolded: that set
    exists to COMPARE against candidate paths, while these are handed to a
    sandbox backend to deny on disk, and a casefolded path denies nothing on a
    case-sensitive filesystem.

    *exclude_leaves* drops a ``$HOME``-relative leaf (and its override
    re-anchors) from the result -- for an adapter whose own OAuth token it must
    still be able to read in order to authenticate. Excluding a leaf here only
    removes it from THIS mask; the read gate still fences it for the agent's own
    file tools, so the two controls keep covering different readers.

    Returns logical paths. The launcher ``os.path.abspath``es what it is handed,
    and the macOS profile emits both a ``subpath`` and a ``literal`` deny for each
    entry, so both a directory and a plain file leaf are valid entries.
    """
    return _anchored_home_targets(exclude_leaves, _SENSITIVE_HOME_DIRS)


def credential_rule_targets() -> tuple[str, ...]:
    """:func:`sandbox_credential_targets`, then :func:`_profile_folder_written_targets`, from ONE
    root lookup: the paths Claude's credential rules and a Side Chat's denied paths name.
    Blocking (resolves the roots); call it off the loop."""
    roots = _resolve_root_anchors(str(Path.home()), profiles=False)  # these rows take none
    masked = _anchored_home_targets((), _SENSITIVE_HOME_DIRS, roots=roots)
    return (*masked, *_profile_folder_written_targets(roots))


def _profile_folder_written_targets(roots: _ResolvedRoots) -> tuple[str, ...]:
    """Each profile-folder store under a moved folder as configured (fully qualified), and each
    one where *roots* find its folder, in the floor's plain spellings: the mask holds one only on
    the home's drive. No store is looked up."""
    home, stores = str(Path.home()), list[str]()
    rows = [
        (leaf, root, found, under)
        for leaf, envs, under in _OVERRIDE_ANCHORED_LEAVES
        if leaf in _PROFILE_FOLDER_LEAVES
        for env, root, found in roots.profile_roots
        if env in envs and root
    ]
    for leaf, root, found, under in rows:
        written = os.path.join(root, *_leaf_segments(under))
        if os.path.normcase(written) != os.path.normcase(os.path.join(home, *_leaf_segments(leaf))):
            stores.append(written)
        if found:
            stores.append(os.path.join(found, *_leaf_segments(under)))
    folds = (str, _fold_same_file_alias, _fold_unc_namespace)
    return tuple(sorted({fold(store) for store in stores for fold in folds}))


def _anchored_home_targets(
    exclude_leaves: tuple[str, ...], leaves: Sequence[str], *, roots: _ResolvedRoots | None = None
) -> tuple[str, ...]:
    """*leaves* less *exclude_leaves*, anchored as :func:`sandbox_credential_targets` says, on
    *roots* when the caller already resolved them."""
    excluded = set(exclude_leaves)
    listed = set(leaves)
    kept = [d for d in leaves if d not in excluded]
    # Resolved INLINE, not through _resolved_root_key: that one is bounded for
    # the event loop and RAISES on a stall, and this runs off the loop already
    # (``_sandbox_preflight`` wraps it in ``asyncio.to_thread``). A sandbox mask
    # must be canonical whatever the disk is doing, so the worker that resolves
    # the roots for the gate is called here directly and waits -- in THIS
    # interpreter, since no bounded-call deadline is armed (``_outside_bounded_call``),
    # so it neither holds a resolver child nor queues ahead of the loop; the spawn
    # side bounds that wait (``_run_preflight_bounded``, 60 s) and refuses the
    # adapter on expiry rather than starting it unmasked. The mask takes no WSL profile.
    resolved = roots or _resolve_root_anchors(str(Path.home()), profiles=False)
    # BOTH home spellings, reusing the two anchors the read gate already keys on.
    # On a host whose home is itself a symlink (``/home/u`` -> ``/local/home/u``) the
    # resolved and logical spellings differ, and the read gate can absorb that because
    # it realpaths a candidate BEFORE comparing. A sandbox deny list gets no such
    # normalisation -- it denies the paths it is handed -- so denying only the resolved
    # form would leave every credential reachable through the symlinked one.
    home_anchors = {resolved.home, resolved.logical_home}
    targets: set[str] = {
        os.path.join(anchor, *_leaf_segments(d)) for anchor in home_anchors for d in kept
    }
    # KIROCREW_HOME: the crew secrets (signing keys, governance ceiling, .env)
    # live directly under the override, not under either default crew prefix.
    if resolved.crew_home:
        for d in kept:
            for prefix in _CREW_HOME_PREFIXES:
                if d == prefix or d.startswith(prefix + "/"):
                    leaf = d[len(prefix) :].lstrip("/")
                    targets.add(
                        os.path.join(resolved.crew_home, *_leaf_segments(leaf))
                        if leaf
                        else resolved.crew_home
                    )
                    break
    # KAS's key store follows ``KIRO_HOME``, as it does in the read gate.
    if resolved.kiro_home and _KAS_KEYS_DIR in kept:
        targets.add(os.path.join(resolved.kiro_home, *_leaf_segments(_KAS_KEYS_DIR)[1:]))
    # A credential store follows its own home override, a profile-folder row its folder as found,
    # else as configured. One whose root is off the drive of both home spellings is not masked:
    # the file tools refuse it, and a volume the mask never checked must not refuse a harness start.
    adapter_roots = dict(resolved.adapter_roots)
    profile_roots = {env: found or root for env, root, found in resolved.profile_roots}
    for leaf, root_envs, under_root in _OVERRIDE_ANCHORED_LEAVES:
        if leaf in excluded or leaf not in listed:
            continue
        profile = leaf in _PROFILE_FOLDER_LEAVES
        for env in root_envs:
            root = profile_roots.get(env) if profile else adapter_roots.get(env)
            if root and (not profile or _on_drive_of(root, *home_anchors)):
                targets.add(os.path.join(root, *_leaf_segments(under_root)))
    # A named policy file is masked wherever its home leaf is, while its loader opens a file.
    for (leaf, env), path in zip(_POLICY_FILE_ENVS, resolved.policy_files):
        if path and leaf in kept and os.path.isfile(Path(os.environ.get(env, "").strip())):
            targets.add(path)
    # kiro-cli's own rows follow ``KIRO_HOME``, as in the write gate's target set
    # (``_home_dir_targets_uncached``); none of them is on the read+write floor.
    if resolved.kiro_home:
        for leaf in _KIRO_CLI_WRITE_TIER_LEAVES:
            if leaf in excluded or leaf not in listed:
                continue
            under = _leaf_segments(leaf)[1:]
            targets.add(os.path.join(resolved.kiro_home, *under) if under else resolved.kiro_home)
    return tuple(sorted(targets))


def write_protected_home_targets(exclude_leaves: tuple[str, ...] = ()) -> tuple[str, ...]:
    """:func:`sandbox_credential_targets` for the static write-only rows, less *exclude_leaves*.

    The rows of :data:`_WRITE_PROTECTED_HOME_PATHS`, anchored under both home
    spellings and under each override root, for a harness rule that must reach
    the write gate before a file tool writes one of them. The rows the write gate
    reads live (kiro-cli's permission rules while their fence is on, the installed
    apps' read-only dirs) are not included, so two sessions build the same set.
    Blocking (resolves the roots); call it off the loop.
    """
    return _anchored_home_targets(exclude_leaves, _WRITE_PROTECTED_HOME_PATHS)


def write_protected_home_target_split(
    leaves: tuple[str, ...],
) -> tuple[tuple[str, ...], frozenset[str]]:
    """:func:`write_protected_home_targets`, and the targets only *leaves* add, from ONE root
    lookup, so the second set cannot fail apart from the first. Blocking; call it off the loop."""
    roots = _resolve_root_anchors(str(Path.home()), profiles=False)
    every = _anchored_home_targets((), _WRITE_PROTECTED_HOME_PATHS, roots=roots)
    rest = _anchored_home_targets(leaves, _WRITE_PROTECTED_HOME_PATHS, roots=roots)
    return every, frozenset(every) - frozenset(rest)


class ReadGateDiskTargets(NamedTuple):
    """The read gate's targets in on-disk case, for a reader that compares inodes."""

    #: Refused as themselves and with everything beneath them.
    targets: tuple[str, ...]
    #: Directories whose direct ``.tmp`` / ``.lock`` children are refused.
    artifact_parents: tuple[str, ...]


def read_gate_disk_targets() -> ReadGateDiskTargets:
    """Every path :func:`is_sensitive_path` refuses, spelled as it is on disk.

    The gate compares casefolded spellings, so it cannot be stat'ed; a reader that must
    recognise a refused file under another name (a hard link) needs the real paths. Built
    from the gate's own sources, none restated: :data:`_SENSITIVE_HOME_DIRS` and the
    installed apps' credential-mask rows anchored as :func:`sandbox_credential_targets`
    anchors them, plus the anchors that function leaves out or filters (each WSL Windows
    profile for the static rows, ``KIROCREW_OS_HOME``, and each profile-folder row on any
    drive, as :func:`_home_dir_targets_uncached` adds them), the machine token file, the
    scratch override's index files, and the keystone artifact parents under the same roots. Blocking (resolves
    the roots, lists the apps and the WSL profiles); call it off the loop. Raises
    :class:`PathResolutionStalled` or :class:`OSError` when a source cannot be read, so a
    caller can refuse rather than judge a partial set.
    """
    rows, app_parents = _app_credential_mask_rows(inline=True)
    leaves = [*_SENSITIVE_HOME_DIRS, *rows]
    parents = [*_KEYSTONE_ARTIFACT_PARENTS, *app_parents]
    resolved = _resolve_root_anchors(str(Path.home()))
    # Each WSL Windows profile, as written and as its listing resolved it, on this drive
    # and on every other drive that answered. The gate anchors only the static rows there.
    # A users folder whose listing has not answered names no profile to anchor on, so the
    # set would be partial: refuse.
    profiles, drives, fenced = resolved.wsl_profiles
    if fenced:
        raise OSError(f"the Windows profiles under {fenced[0]} could not be listed")
    wsl_roots = [root for p, real in profiles for root in (p, real)]
    wsl_roots += [root for p, real, _reals in drives for root in (p, real)]
    # The gate anchors a profile-folder row under its folder as configured and as found,
    # whatever drive it is on; the sandbox anchoring below leaves off-drive ones out.
    profile_roots = {env: (root, found) for env, root, found in resolved.profile_roots}
    profile_rows = [
        (leaf, envs, under)
        for leaf, envs, under in _OVERRIDE_ANCHORED_LEAVES
        if leaf in _PROFILE_FOLDER_LEAVES
    ]

    def anchored(entries: list[str], static: list[str]) -> set[str]:
        found = set(_anchored_home_targets((), entries))
        found.update(os.path.join(r, *_leaf_segments(d)) for r in wsl_roots for d in static)
        if resolved.os_home:
            found.update(os.path.join(resolved.os_home, *_leaf_segments(d)) for d in entries)
        for leaf, envs, under in profile_rows:
            if leaf in entries:
                for env in envs:
                    for root in profile_roots.get(env, ()):
                        if root:
                            found.add(os.path.join(root, *_leaf_segments(under)))
        return found

    targets = anchored(leaves, list(_SENSITIVE_HOME_DIRS))
    artifact_parents = anchored(parents, list(_KEYSTONE_ARTIFACT_PARENTS))
    targets.update(_machine_token_targets_on_disk())
    # The scratch root an override moves: its tree index and owners files are refused,
    # and so are its ``.tmp`` children, listed here because the gate refuses no ``.lock``
    # there (an artifact parent would compare both).
    from kiro_crew.config.paths import scratch_root_override_path_hint

    scratch = scratch_root_override_path_hint()
    if scratch is not None:
        from kiro_crew.agent_scratch_trees import OWNERS_FILENAME, TREE_INDEX_FILENAME

        root = os.path.expanduser(str(scratch))
        targets.update(os.path.join(root, name) for name in (TREE_INDEX_FILENAME, OWNERS_FILENAME))
        try:
            names = os.listdir(root)
        except (FileNotFoundError, NotADirectoryError):
            names = []
        for name in names:
            child = os.path.join(root, name)
            # Only the child itself is refused, so a ``.tmp`` folder is not walked.
            if name.casefold().endswith(".tmp") and _is_file_or_gone(child):
                targets.add(child)
    return ReadGateDiskTargets(tuple(sorted(targets)), tuple(sorted(artifact_parents)))


def _is_file_or_gone(path: str) -> bool:
    """Whether *path* is not a folder: a file, a link to one, or gone. Other errors raise."""
    import stat as _stat

    try:
        return not _stat.S_ISDIR(os.stat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return True


def _machine_token_targets_on_disk() -> tuple[str, ...]:
    """The machine token file as configured, which a stat resolves as its reader does."""
    from kiro_crew.agent_sdk.kas_machine import fenced_token_path  # call time

    path = fenced_token_path()
    if not path or not os.path.isabs(path):
        return ()
    return (path,)


# ---------------------------------------------------------------------------
# Layer two: the command-line orchestrator
# ---------------------------------------------------------------------------
# Everything above is layer one, with the declarations, the bounded resolver and the
# target sets it reads from the owners imported at this module's foot (``paths_lists``,
# ``paths_resolver``, ``paths_wsl_profiles``, ``paths_app_rows``, ``paths_targets``),
# reading nothing in this package but the shell reader one layer below. The gate below
# composes the tiers that sit ABOVE this module -- the egress tier and the rules
# catalog -- each of which load-imports layer one. That is
# why the references to them are call-time imports inside the body that needs them
# and never module-level: a module-level import of either would close a load-time
# cycle, and the alternative, handing them in as parameters, would put the tier
# list in a public signature.


def is_sensitive_bash_command(
    command: str,
    *,
    enabled_ids: "frozenset[str] | None" = None,
) -> str | None:
    """Refuse a bash command that reaches IMDS or leaks environment credentials.

    The subject is a SHELL COMMAND LINE. The two detectors read it with shell grammar
    -- separator runs are redundant, newlines and ``|`` split pipeline stages, an
    ``env | grep`` pipeline is one command -- and none of that holds for a Python
    source file. A caller with a source body in hand must not route it here: every
    shell pass over a source body produces a class of false denial on ordinary
    scripts. The cron script gate (``mcp_cron._vet_script_contents``)
    runs only full-text detectors that are meaningful on source, and the sandbox is the
    runtime control for what a script may open.

    This gate does NOT match PATHS in command text. Sensitive paths are enforced where
    the spelling of a command cannot talk around them: for a process tree it confines,
    the OS sandbox hides the credential stores its tier masks (``~/.gnupg`` in every
    tier; AWS credentials at ``cc`` and ``strict``; SSH keys at ``strict``) and mounts the keystone
    (``security_policy.json``, ``profiles/``, ``admission_policy.json``, ``computer_use.json``)
    read-only in every sandbox tier, and :func:`is_sensitive_path` refuses every resolved
    path the file tools open. A text matcher over ``cat ~/.aws/credentials`` adds no fence
    a respelling cannot undo and denies ordinary read-only commands whenever a fenced
    spelling appears as data (a grep pattern, a commit message, a note), so no such
    matcher runs here; a keystone READ through the shell is permitted by design.

    Three checks, in order:

    * **Pass 0, size ceiling.** A subject longer than
      :data:`MAX_SCANNABLE_COMMAND_CHARS` is refused unscanned.
    * **IMDS access** (``exfil._check_imds_access``) via any IP encoding.
    * **Environment credential exfiltration** (``denied_rules._check_env_credential_access``):
      ``declare -p``, ``env | grep``, ``printenv`` and their kin.

    Returns denial reason string, or None if clean.
    """
    # Call-time imports, layer two. Both tiers load-import this module for the keystone
    # declarations, so a module-level import here would close a load-time cycle; handing
    # them in as parameters would put the tier list in a public signature instead.
    # Resolving them per call also keeps a patch applied to the package attribute
    # observable here, which a name bound at import time would not be.
    from .denied_rules import _check_env_credential_access
    from .exfil import _check_imds_access

    # ── Pass 0: size ceiling ──
    # Both detectors below are linear in the subject, and this bound is what makes
    # that a wall-clock ceiling: the gate runs synchronously on the event loop,
    # so its worst case IS the loop's worst case. An oversized subject is
    # refused, never scanned partially and never let through unscanned -- a
    # denied long command is recoverable by the operator, a stalled gateway and
    # an unscanned command are not.
    #
    # The diagnostic is built HERE rather than inside the refusal producer, which
    # both entry points share and which is handed two numbers rather than the
    # subject. Its span is the whole subject because nothing matched: this refusal
    # is "not scanned", and pointing at a region would name a match that was never
    # attempted. The census behind it is bounded for the same reason the scan is.
    if len(command) > MAX_SCANNABLE_COMMAND_CHARS:
        return annotate_refusal(
            _oversize_refusal(len(command), MAX_SCANNABLE_COMMAND_CHARS),
            refusal_diagnostic("keystone-scan-ceiling", "size-ceiling", command),
        )

    # IMDS access via any IP encoding (decimal, hex, octal, IPv6-mapped)
    imds_result = _check_imds_access(command, enabled_ids=enabled_ids)
    if imds_result:
        return imds_result

    # Environment credential exfiltration (declare -p, env|grep, printenv, etc.)
    env_result = _check_env_credential_access(command)
    if env_result:
        return env_result
    return None


# This module is the import path of every name the path floor offers. The public path
# gates, their matchers and the command-line orchestrator above stay here; layer one's
# declarations, resolver and target sets live in the owner modules below, and a write
# through this module (a patch) reaches every module holding the name
# (:mod:`kiro_crew._facade_mirror`).
# Owners never import this module. New work goes to the owner of its responsibility:
#   ``paths_lists`` -- the sensitive and write-protected declarations
#   ``paths_resolver`` -- the bounded resolver and its stall accounting
#   ``paths_wsl_profiles`` -- the Windows profiles a WSL host mounts
#   ``paths_app_rows`` -- the state of one listing of the rows installed apps declare
#   ``paths_targets`` -- the home-directory target sets and their cache, and the candidate
#   spellings of a path the matchers compare (``_candidate_forms``)
from kiro_crew import _facade_mirror  # noqa: E402

from .paths_lists import (  # noqa: E402
    _CREW_HOME_PREFIXES,
    _KAS_KEYS_DIR,
    _KEYSTONE_ARTIFACT_PARENTS,
    _KEYSTONE_ARTIFACT_SUFFIXES,
    _KIRO_CLI_WRITE_TIER_LEAVES,
    _KIRO_PERMISSION_RULE_LEAVES,
    _MCP_REGISTRY_ROWS,
    _POLICY_FILE_ENVS,
    _PROFILE_FOLDER_LEAVES,
    _SENSITIVE_HOME_DIRS,
    _WRITE_PROTECTED_HOME_PATHS,
    MCP_REGISTRY_REMEDY,
    _leaf_segments,
    _native_store_write,
)
from .paths_resolver import (  # noqa: E402
    PathResolutionStalled,
    _fold_same_file_alias,
    _fold_unc_namespace,
    _fold_windows_alias,
    _is_device_namespace,
    _on_drive_of,
    _path_resolve_clock,
    _path_resolve_degraded,
    _path_resolve_lock,
    gate_expands_spelling,
)
from .paths_targets import (  # noqa: E402
    _OVERRIDE_ANCHORED_LEAVES,
    _app_credential_mask_rows,
    _app_readonly_dir_rows,
    _caller_canonical,
    _candidate_forms,
    _decision_roots,
    _has_target_ancestor,
    _held_roots,
    _home_dir_targets,
    _machine_token_targets,
    _match_fold,
    _resolve_expanded_inline,
    _resolve_root_anchors,
    _ResolvedRoots,
    _spelling_forms,
    _target_ancestors,
)
from .paths_wsl_profiles import _wsl_fence_spellings, _wsl_fenced_folders  # noqa: E402

#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.security.paths_lists",
    "kiro_crew.security.paths_resolver",
    "kiro_crew.security.paths_wsl_profiles",
    "kiro_crew.security.paths_app_rows",
    "kiro_crew.security.paths_targets",
)  # the loop below imports them in this order
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.security.paths_app_rows import (  # noqa: F401
        _AppRowsListing,
        _Listed,
    )
    from kiro_crew.security.paths_lists import (  # noqa: F401
        _APPDATA_ANCHORED_LEAVES,
        _CREW_MCP_JSON_LEAF,
        _CREW_MCP_REGISTRY_ROWS,
        _CREW_SECRET_LEAVES,
        _DESKTOP_COOKIE_DIRS,
        _DESKTOP_PACKAGE_NAMES,
        _DESKTOP_USER_DATA_PARENTS,
        _KIRO_AGENTS_DIR,
        _KIRO_HOOKS_DIR,
        _KIRO_MATE_AGENTS_DIR,
        _KIRO_MATE_STATE_LEAVES,
        _KIRO_SETTINGS_INTERNAL_JSON,
        _KIRO_SETTINGS_MCP_JSON,
        _LEAF_SEPARATOR,
        _NATIVE_ALLOW_STORE_LEAVES,
        _PROFILE_FOLDER_ONLY_ENVS,
    )
    from kiro_crew.security.paths_resolver import (  # noqa: F401
        _ADMIN_SHARE_RE,
        _ASCII_LOWER,
        _CHILD_FAULT_WARN_STREAK,
        _DOT_DOT_SEGMENT_RE,
        _FS_BLOCKING_SYSCALLS,
        _FS_BLOCKING_SYSCALLS_BY_ARCH,
        _LOOPBACK_V4_TEXT_RE,
        _ON_WINDOWS,
        _PATH_RESOLVE_COOLDOWN_MAX_SECS,
        _PATH_RESOLVE_COOLDOWN_SECS,
        _PATH_RESOLVE_GRACE_FACTOR,
        _PATH_RESOLVE_GRACE_MAX_SECS,
        _PATH_RESOLVE_LOAD_MAX_PROBES,
        _PATH_RESOLVE_LOAD_WINDOW_SECS,
        _PATH_RESOLVE_REBUILD_TIMEOUT_SECS,
        _PATH_RESOLVE_TIMEOUT_SECS,
        _PATH_RESOLVE_WAIT_CAP_SECS,
        _PATH_RESOLVE_WAIT_FLOOR_SECS,
        _PATH_RESOLVE_WAIT_WINDOW_SECS,
        _SHARE_PREFIX,
        _SYSTEM_ROOT_RE,
        _SYSTEM_ROOT_SHARE_RE,
        _UNC_DEVICE_PREFIX_RE,
        _UNC_PREFIX_RE,
        _WIN_DEFAULT_STREAM_RE,
        _WIN_DEVICE_NS_RE,
        _WIN_LOCAL_NS_RE,
        StallCause,
        StallStage,
        _absolutized,
        _child_batch,
        _child_blocked_in_filesystem,
        _child_budget,
        _child_fallback_warned,
        _child_fault_streak,
        _child_fault_warned,
        _child_request,
        _climbs_past_drive,
        _expanded_env_root,
        _expanded_spellings,
        _extend_cooldown,
        _fold_loopback_admin_share,
        _fold_windows_namespace,
        _held_off_drive,
        _inline_bounded,
        _is_unc_path,
        _judgment_budget,
        _keeps_short_name,
        _lexical_root,
        _load_arm_budget_spent,
        _local_admin_share,
        _mark_stalled,
        _non_folders,
        _outside_bounded_call,
        _own_share_hosts,
        _path_resolve_load_probes,
        _path_resolve_thread_waits,
        _pool_down_to_last_child,
        _qualified_env_root,
        _realpath_inline,
        _realpath_or_none,
        _realpaths_of_files_in_folders,
        _realpaths_or_none,
        _resolve_on_calling_thread,
        _resolved_env_root,
        _resolved_forms_bounded,
        _resolved_spellings,
        _resolved_spellings_inline,
        _ResolvedT,
        _run_resolution_bounded,
        _running_event_loop,
        _same_folder_on_disk,
        _sample_shows_filesystem_wait,
        _share_host_key,
        _short_names_open,
        _spelling_joins,
        _stall_prefix,
        _system_root,
        _tool_expandvars,
        _trim_windows_name_ends,
        bounded_judgment,
    )
    from kiro_crew.security.paths_targets import (  # noqa: F401
        _ADAPTER_ROOT_ENVS,
        _ADAPTER_SPELLING_ENVS,
        _ANCHOR_ENVS,
        _APP_CREDENTIAL_MASK_ROWS,
        _APP_READONLY_ROWS,
        _APP_ROWS_ABANDON_SECS,
        _APP_ROWS_BUDGET_SECS,
        _APP_ROWS_TTL_SECS,
        _HOME_TARGETS_TTL_COST_RATIO,
        _HOME_TARGETS_TTL_MAX_SECS,
        _HOME_TARGETS_TTL_SECS,
        _NAMES_OPEN_IN_EITHER_UNICODE_FORM,
        _OVERRIDE_ROOT_ENVS,
        _PROFILE_FOLDER_ENVS,
        _TTL_COST_RATIO_DEFAULT,
        _TTL_COST_RATIO_ENV,
        _TTL_COST_RATIO_MAX,
        _TTL_COST_RATIO_MIN,
        _TTL_MAX_SECS_DEFAULT,
        _TTL_MAX_SECS_ENV,
        _TTL_MAX_SECS_MAX,
        _TTL_MAX_SECS_MIN,
        _anchor_targets,
        _app_rows_clock,
        _AppMaskRows,
        _BuiltTargets,
        _cached_home_dir_targets,
        _declarations_generation,
        _env_float,
        _home_dir_targets_uncached,
        _home_targets_cache,
        _home_targets_inline_lock,
        _home_targets_pin_state,
        _home_targets_tier,
        _home_targets_ttl,
        _list_app_credential_mask_rows,
        _list_app_readonly_dir_rows,
        _list_for_home,
        _listed_rows,
        _on_event_loop,
        _rebuild_targets_bounded,
        _report_expiry_pin,
        _resolved_root_key,
        caller_canonicalised,
    )
    from kiro_crew.security.paths_wsl_profiles import (  # noqa: F401
        _ANY_PROFILE,
        _MOUNTINFO,
        _WSL_LISTING_LOCK,
        _WSL_LISTING_LOST_SECS,
        _WSL_LISTING_TTL_SECS,
        _WSL_LOST_LISTINGS_MAX,
        _WSL_WINDOWS_USERS,
        _anchored_under,
        _Anchors,
        _Answer,
        _answered,
        _answers,
        _fixed_job,
        _fixed_listed,
        _fixed_ran,
        _fixed_waited,
        _folded,
        _listed,
        _Profiles,
        _profiles_under,
        _recorded,
        _started,
        _table_read,
        _wsl_drive_targets,
        _wsl_fences,
        _wsl_fixed,
        _wsl_listed,
        _wsl_listing,
        _wsl_lost,
        _wsl_seq,
        _wsl_users_folders,
        _wsl_windows_profiles,
    )
if TYPE_CHECKING:  # names it serves from outside its owners, from their homes
    from kiro_crew import identity_stores  # noqa: F401
    from kiro_crew.agent_sdk import (  # noqa: F401
        host_auth,
        native_allow_stores,
    )
    from kiro_crew.apps import credential_masks  # noqa: F401
    from kiro_crew.executors import (  # noqa: F401
        path_resolve_executor,
    )
    from kiro_crew.identity_stores import (  # noqa: F401
        AUTH_SQLITE_DB,
        AUTH_SQLITE_SIDECAR_SUFFIXES,
        fenced_home_dirs,
        override_anchored_leaves,
    )
    from kiro_crew.memory_stores import (  # noqa: F401
        MEMORY_STORES_DIR_NAME,
    )
    from kiro_crew.subprocess_pool import (  # noqa: F401
        OP_LONG_NAME_SPELLINGS,
        OP_NON_FOLDERS,
        OP_REALPATH_FILE_IN_FOLDER,
        OP_REALPATH_MANY,
        OP_REALPATH_SPELLINGS,
        OP_SAME_FOLDER,
        SubprocessPoolTimeout,
        SubprocessPoolUnavailable,
        pack_strings,
        unpack_strings,
    )
