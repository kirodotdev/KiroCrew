"""``kirocrew update``: bring this install up to date from its git checkout, a wheel
release or its managed venv.

Holds the update command with the memory snapshot it takes first, the check against a
running gateway's own update state, the agent-config refresh after an update, and the
wheel and managed-venv paths. ``kirocrew update approve`` is in ``cli_server_requests``.

Split out of ``kiro_crew.cli_server``, which stays the import path and the patch target: every
name here is reached as ``kiro_crew.cli_server.<name>``, and a patch through that facade
reaches this module (``kiro_crew._facade_mirror``). Nothing here imports the facade.
New update work goes here.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import NoReturn

from kiro_crew import dep_sync, platform_compat
from kiro_crew._bootstrap import _source_checkout_root
from kiro_crew.beacon import distribution
from kiro_crew.cli_server_peer import (
    _GatewayPeerRefused,
    _owner_verified_secret_urlopen,
    loopback_dial_host,
    loopback_url_host,
)
from kiro_crew.config.loader import read_local_secret
from kiro_crew.env import node_augmented_path, node_bin_dirs
from kiro_crew.frontend import build_frontend_sync
from kiro_crew.git_divergence import (
    UNREADABLE_UNPARSEABLE,
    DivergenceUnreadable,
    count_divergence_sync,
)
from kiro_crew.git_tmp_packs import UPDATE_FETCH_TIMEOUT_S, reap_stale_tmp_packs
from kiro_crew.kiro_cli import PATH_ONLY_INSTALL_NOTE, is_bundled_kiro_cli, pin_kiro_cli
from kiro_crew.platform import release_apply, update_pending
from kiro_crew.platform.update_capability import (
    EXTERNALLY_MANAGED_MESSAGES,
    MANAGED_BY_GIT,
    derive_capability,
)
from kiro_crew.port_resolution import resolve_client_port
from kiro_crew.subprocess_utf8 import UTF8_TEXT


def _snapshot_memory_or_exit() -> None:
    """Copy every memory store, or refuse to let the caller rewrite this install.

    Called immediately before each updater, never once at the top of ``_update``: the
    interval guard is bypassed here, so a no-op or refused update must not spend a
    retention slot on a copy nothing was going to change. ``memory.backup_keep`` is
    passed for the same reason -- the sweep's own default would prune a longer
    configured history. A copy that did not land exits 1, because rewriting the install
    around the one store nothing else can rebuild is the loss this prevents.
    """
    from kiro_crew import memory_backup
    from kiro_crew.platform.wheel_apply import snapshot_memory_before_update, snapshot_refusal

    copied, failure = snapshot_memory_before_update()
    if failure:
        print(f"  ❌ {snapshot_refusal(failure)}")
        sys.exit(1)
    # Named as the DEFAULT store's directory: a bare path beside a count covering every
    # store would point at the wrong place.
    newest = memory_backup.newest_backup()
    where = f"; default store copies in {newest.parent}" if newest is not None else ""
    print(f"  💾 Memory snapshot: {copied} store(s) copied{where}\n")


#: Branches a detached checkout may update from, in the order they are tried.
#: Exactly the reviewed primary lines (``update_governance.PRIMARY_BRANCHES``),
#: so the choice is never read from ``refs/remotes/origin/HEAD``, which one
#: ``git remote set-head`` can repoint (see ``is_primary_branch``).
_DETACHED_BRANCH_ORDER = ("main", "mainline", "master")  # wokeignore:rule=master


#: How long one ``git ls-remote`` of origin may take: the listing before a fetch
#: and the release finish's proof of HEAD's tag.
_ORIGIN_READ_TIMEOUT_S = 60


def _remote_refs_present(
    proj: str, fetch_env: dict[str, str], refs: list[str], what: str
) -> set[str]:
    """Which of *refs* origin has, asked with one ``git ls-remote``.

    Asks the remote itself, the same way the fetch reaches it, and only about
    *refs*. Exits 1 when origin cannot be read; *what* names the refs in that
    message (``"branches"``, ``"release tags"``).
    """
    try:
        result = platform_compat.run_killing_tree_on_timeout(
            # `--upload-pack` for the same reason as the fetch in `_update`.
            ["git", "ls-remote", "--upload-pack=git-upload-pack", "origin", *refs],
            cwd=proj,
            env=fetch_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_ORIGIN_READ_TIMEOUT_S,
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired as exc:
        logging.getLogger("kiro_crew.cli_server").warning(
            "git ls-remote timed out after %ss during update", exc.timeout
        )
        print(f"  ❌ Could not list origin's {what} (git ls-remote timed out after {exc.timeout}s)")
        sys.exit(1)
    if result.returncode != 0:
        print(f"  ❌ Could not list origin's {what}:\n{result.stderr.strip()}")
        sys.exit(1)
    return {line.split("\t", 1)[1].strip() for line in result.stdout.splitlines() if "\t" in line}


def _detached_upstream_branch(proj: str, fetch_env: dict[str, str]) -> str:
    """The first primary branch origin has, for a checkout on no branch.

    Asks origin only about the names in :data:`_DETACHED_BRANCH_ORDER`. Exits 1
    with the fix when origin has none of them or cannot be read.
    """
    refs = [f"refs/heads/{name}" for name in _DETACHED_BRANCH_ORDER]
    found = _remote_refs_present(proj, fetch_env, refs, "branches")
    for name, ref in zip(_DETACHED_BRANCH_ORDER, refs):
        if ref in found:
            print(f"  ℹ  This checkout is on no branch; updating from origin/{name}.")
            return name
    names = ", ".join(_DETACHED_BRANCH_ORDER)
    print("  ❌ This checkout is on no branch, and origin has none of these branches:")
    print(f"      {names}")
    print("  Check out the branch to update from, then retry:")
    print("      git checkout -B <branch> origin/<branch>")
    sys.exit(1)


def _is_release_tag(name: str) -> bool:
    """Whether *name* is a tag :func:`~kiro_crew.release_channel.release_refs` produces."""
    from kiro_crew.release_channel import release_refs

    return name.startswith("v") and name in release_refs(name[1:])


def _head_oid(proj: str, env: dict[str, str]) -> str:
    """HEAD's commit OID, or ``""`` when it cannot be read."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD^{commit}"],
            cwd=proj,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired:
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _is_shallow_clone(proj: str, env: dict[str, str]) -> bool:
    """Whether the checkout is a shallow clone; ``False`` when it cannot be read."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--is-shallow-repository"],
            cwd=proj,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0 and result.stdout.strip() == "true"


def _release_tag_checkout(proj: str, env: dict[str, str]) -> tuple[str, list[str]] | None:
    """``(HEAD's OID, the release tags at HEAD)`` for a checkout detached at one, else ``None``.

    A cloud crew launched from a packaged install is a depth-1 clone of one
    release tag. HEAD can carry several (``v0.13.1-rc.2`` and ``v0.13.1`` on one
    commit). Unreadable reads as ``None``: the update then does what it does for
    any checkout on no branch.
    """
    head = _head_oid(proj, env)
    if not head:
        return None
    try:
        result = subprocess.run(
            ["git", "for-each-ref", "--points-at=HEAD", "--format=%(refname:strip=2)", "refs/tags"],
            cwd=proj,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired:
        return None
    if result.returncode != 0:
        return None
    tags = [name for name in result.stdout.split() if _is_release_tag(name)]
    return (head, tags) if tags else None


def _release_update_tag(
    proj: str, fetch_env: dict[str, str], release: str, head_tags: list[str]
) -> tuple[str, str]:
    """The release tag to move to, and the already-current message when there is none.

    The tag is the first of ``release_refs(release)`` origin has. An empty tag means
    the checkout is already on that release or a newer one. Exits 1 when no tag maps
    onto *release* or origin has none of them, before anything is fetched.
    """
    from kiro_crew.release_channel import _is_newer, release_refs

    candidates = release_refs(release)
    if not candidates:
        print(f"  ❌ --release {release!r} names no release tag; nothing was changed.")
        sys.exit(1)
    found = _remote_refs_present(
        proj, fetch_env, [f"refs/tags/{tag}" for tag in candidates], "release tags"
    )
    tag = next((t for t in candidates if f"refs/tags/{t}" in found), None)
    if tag is None:
        print(f"  ❌ origin has none of the release tags for {release!r}; nothing was changed:")
        print(f"      {', '.join(candidates)}")
        sys.exit(1)
    if not all(_is_newer(tag[1:], at[1:]) is True for at in head_tags):
        return "", _already_on_release_message(tag, head_tags)
    print(
        f"  ℹ  This checkout is on release {', '.join(head_tags)}; updating to release tag {tag}."
    )
    return tag, ""


def _already_on_release_message(tag: str, head_tags: list[str]) -> str:
    return (
        f"\n✅ This checkout is already on release {tag} or a newer one ({', '.join(head_tags)})."
    )


def _origin_tag_commits(proj: str, tags: list[str], env: dict[str, str]) -> set[str]:
    """The commits origin names for *tags*, peeled for annotated tags; empty on failure."""
    if not tags:
        return set()
    refs = [f"refs/tags/{tag}{suffix}" for tag in tags for suffix in ("", "^{}")]
    try:
        result = platform_compat.run_killing_tree_on_timeout(
            # Same reason as the fetch: the repository's upload-pack must not run.
            ["git", "ls-remote", "--upload-pack=git-upload-pack", "origin", *refs],
            cwd=proj,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_ORIGIN_READ_TIMEOUT_S,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if result.returncode != 0:
        return set()
    # An annotated tag contributes its object and its peel; a lightweight tag
    # contributes its commit. HEAD is a commit, so its match is the peel.
    return {line.split("\t", 1)[0] for line in (result.stdout or "").splitlines() if "\t" in line}


def _build_up_to_date(
    proj: str,
    git_env: dict[str, str],
    announce: str,
    *,
    release_tags: tuple[str, ...] = (),
    fetch_env: dict[str, str] | None = None,
    tracked_inputs_only: bool = False,
) -> bool:
    """Run the up-to-date build path; whether it reached the build and install.

    This is the rebuild path for a stale dashboard, shared with the pending
    finish so the two cannot drift: re-check repo-named git drivers after the
    fetch, refuse a tracked edit, snapshot memory, then build and install.
    *tracked_inputs_only* also refuses what that check cannot see (:func:`_refuse_build_inputs`).
    """
    from kiro_crew.platform.update_governance import repo_exec_config_reason
    from kiro_crew.platform.update_stale_dashboard import has_tracked_changes

    print(announce)
    _exec_config = repo_exec_config_reason(proj, git="git", human_transport=True)
    if _exec_config:
        print(f"  🛡️  Update refused: {_exec_config}, which git would run during the update.")
        print("      Remove it from the checkout's git config, then retry.")
        sys.exit(1)
    if has_tracked_changes(proj, git_env):
        print("  ⚠️  Not rebuilt, because this checkout has uncommitted changes.")
        print(f"      To build the dashboard with them, run `make build` in {proj}")
        return False
    if tracked_inputs_only:
        _refuse_build_inputs(proj, git_env)
    if release_tags:
        head = _head_oid(proj, git_env)
        if not head or head not in _origin_tag_commits(
            proj, list(release_tags), fetch_env or git_env
        ):
            print("  ❌ Could not confirm this release on origin; not finishing the update.")
            sys.exit(1)
    _snapshot_memory_or_exit()
    _build_and_install(proj)
    return True


#: The line a pending finish prints first: neutral about what happens next,
#: because a checkout with local code is not finished and one without it is.
_PENDING_ANNOUNCE = (
    "  ⚠️  An earlier update of this checkout did not finish its install and dashboard build."
)

#: The second line when local commits (or an unreadable count) stop the finish.
_FINISH_LOCAL_CODE = "      Run `make build` in {proj} if you have not done so since."


def _refuse_finish(proj: str, message: str) -> NoReturn:
    """Print the exit's own message and why the pending update stays pending; exit 1.

    The hub and the boot-time update restart into the new code on exit 0.
    """
    print(message)
    print(_PENDING_ANNOUNCE)
    print(_FINISH_LOCAL_CODE.format(proj=proj))
    sys.exit(1)


def _refuse_build_inputs(proj: str, git_env: dict[str, str]) -> None:
    """Exit 1 when the build could use a file that is not HEAD's, or git cannot say.

    Two kinds pass the tracked-edit check: an edit git is told not to look at
    (``assume-unchanged``, ``skip-worktree``), and a file git does not track.
    """
    from kiro_crew.platform.update_governance import hidden_worktree_edits
    from kiro_crew.platform.update_stale_dashboard import (
        UNTRACKED_INPUTS_COMMANDS,
        untracked_build_inputs,
    )
    from kiro_crew.terminal_safe import safe_terminal_line

    hidden, untracked = hidden_worktree_edits(proj), untracked_build_inputs(proj, git_env)
    if hidden is None or untracked is None:
        print("  ❌ Not finished: could not check for files that are not the update's own.")
    elif found := hidden + untracked:
        print("  ❌ Not finished: the build could use these files, which are not the update's own:")
        for name in found[:10]:
            print(f"      {safe_terminal_line(name)}")
        if len(found) > 10:
            print(f"      and {len(found) - 10} more")
        print("      Undo, move or remove them, then run the same update again.")
    else:
        return
    print(f"      To see hidden edits (lower case or S) and files git does not track, in {proj}:")
    for command in ("git ls-files -v", *UNTRACKED_INPUTS_COMMANDS):
        print(f"        {command}")
    sys.exit(1)


def _finish_pending(
    proj: str,
    git_env: dict[str, str],
    message: str,
    *,
    target: str = "",
    release_tags: tuple[str, ...] = (),
    fetch_env: dict[str, str] | None = None,
) -> None:
    """Finish an update that stopped after its reset, or print *message*.

    No record is the ordinary up-to-date exit. A record runs the shared
    up-to-date build path and is removed only after it succeeds. That build
    runs the checkout's own scripts, so it is allowed only while the checkout
    holds the revision this run fetched: no local commit ahead of the pinned
    *target*, no uncommitted edit, hidden ones included, and no build input git
    does not track (the build path's own checks), and, for a release, origin
    naming HEAD's tag. Every refusal leaves the record and exits 1. A local
    commit, or a count that cannot be read, prints *message*, the pending
    notice and the `make build` line. A release exit before any fetch has no
    *target*; its origin tag check is the guard.
    """
    marker = update_pending.marker_path(proj, git_env)
    if marker is None or not update_pending.present(marker):
        print(message)
        return
    if target:
        # Against the commit this run fetched, never a ref name a concurrent
        # fetch could move. An unreadable count is a refusal, not a zero.
        counts = count_divergence_sync(proj, target, env=git_env)
        if isinstance(counts, DivergenceUnreadable) or counts.ahead:
            _refuse_finish(proj, message)
    if not _build_up_to_date(
        proj,
        git_env,
        _PENDING_ANNOUNCE,
        release_tags=release_tags,
        fetch_env=fetch_env,
        tracked_inputs_only=True,
    ):
        sys.exit(1)
    _clear_pending(marker)


def _clear_pending(marker: Path) -> None:
    try:
        update_pending.remove(marker)
    except OSError as exc:
        print(
            f"  ⚠️  Could not clear the in-progress record ({exc});"
            " the next kirocrew update will finish this one again."
        )


def _untracked_collisions(proj: str, target: str, env: dict[str, str]) -> list[str] | None:
    """Untracked paths a hard reset to *target* would overwrite, or ``None`` if unreadable.

    Renames are not detected, so a rename destination lists as the added path it is.
    A path *target* adds is absent from HEAD, so an entry on disk there is an
    untracked (or ignored) file. So is a non-directory standing where *target*
    needs a directory, unless HEAD tracks it: the diff lists that one as deleted,
    and the reset replaces it like any tracked change. A directory standing where
    *target* adds a file is a collision only when it holds a file the reset does
    not delete. A path the reset deletes under another spelling of the same name
    (a case-only rename) is not one on a filesystem where both spellings are one file.
    """
    try:
        changed = subprocess.run(
            ["git", "diff", "--name-status", "-z", "--no-renames", "HEAD", target],
            cwd=proj,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return None
    if changed.returncode != 0:
        return None
    fields = [f.decode("utf-8", "surrogateescape") for f in changed.stdout.split(b"\0") if f]
    added: list[str] = []
    removed: set[str] = set()
    for status, name in zip(fields[0::2], fields[1::2]):
        if status.startswith("A"):
            added.append(name)
        elif status.startswith("D"):
            removed.add(name)
    root = Path(proj)
    by_fold = {n.casefold(): n for n in removed}

    def _removed(path: str) -> bool:
        """Whether the reset deletes what sits at *path* on disk, under any case."""
        if path in removed:
            return True
        twin = by_fold.get(path.casefold())
        if twin is None:
            return False
        # On a case-insensitive filesystem the two spellings are one file; on a
        # case-sensitive one they are two, and the added spelling is the untracked one.
        try:
            return os.path.samestat(os.lstat(root / path), os.lstat(root / twin))
        except OSError:
            return False

    def _all_removed_below(directory: Path) -> bool:
        """Whether every file under *directory* is one the reset deletes."""
        for here, dirs, files in os.walk(directory):
            # os.walk lists a link to a directory under dirs. Its own link test is
            # os.path.islink, False for a Windows junction, so it would enter one and
            # judge this directory by the target's files, which are not this checkout's.
            links = [d for d in dirs if platform_compat.is_link_or_junction(os.path.join(here, d))]
            dirs[:] = [d for d in dirs if d not in links]
            for file_name in [*files, *links]:
                if not _removed(Path(here, file_name).relative_to(root).as_posix()):
                    return False
        return True

    found: list[str] = []
    for name in added:
        parts = Path(name).parts
        for end in range(1, len(parts)):
            ancestor = "/".join(parts[:end])
            at = root / ancestor
            if _removed(ancestor):
                continue
            if os.path.lexists(at) and (at.is_symlink() or not at.is_dir()):
                found.append(ancestor)
                break
        else:
            at = root / name
            if not os.path.lexists(at) or _removed(name):
                continue
            if at.is_dir() and not at.is_symlink() and _all_removed_below(at):
                continue
            found.append(name)
    return list(dict.fromkeys(found))


def _update(force: bool = False, release: str | None = None) -> None:
    """Update Kiro Crew — dispatches based on install layout.

    Three install layouts, three update paths:

    * **git checkout** — fetch + reset --hard + rebuild (existing path).
      The reset only runs for a FAST-FORWARDABLE checkout (behind its
      upstream, not ahead). A checkout that has DIVERGED (committed local
      work both ahead of and behind ``origin/<branch>``) is refused: the
      hard reset would discard the local commits, and the tracked-change
      prompt only covers uncommitted edits. ``force=True`` (the ``--force``
      CLI flag) is the explicit opt-in that lets the reset discard them.
      An ahead-only checkout has nothing to pull and is reported as up to
      date without resetting. A checkout detached exactly at a release tag
      moves to the release tag of *release* (``--release``) instead of
      origin's primary branch, fetching only that tag and never an older
      one; every other install ignores *release*.
    * **wheel / cli.sh** — fetch the release feed, compare versions, and
      re-run the installer if newer. This is the path that was missing and
      caused the ``KIROCREW_PROJECT_DIR not set`` error for cli.sh installs.
    * **externally managed** (desktop app, Docker) — print guidance on how
      to update via the correct surface instead of failing with an opaque error.
    """
    from kiro_crew.platform.update_layout import InstallLayout

    print("👻 Updating Kiro Crew…\n")

    # A policy-defined provider OWNS the update on this host. Checked before any
    # layout dispatch so a manual `kirocrew update` cannot run the built-in
    # git/CDN mechanism the administrator excluded.
    from kiro_crew.platform.update_capability import UNAVAILABLE_COMMANDS_UNSUPPORTED
    from kiro_crew.platform.update_provider import (
        apply_policy_update,
        commands_refused_here,
        resolve_provider,
    )

    # A provider that is not configured to apply -- check-only, or on Windows, where
    # every provider command refuses -- is not about to rewrite anything.
    _provider = resolve_provider()
    if _provider is not None and _provider.can_apply():
        _snapshot_memory_or_exit()
    applied = asyncio.run(apply_policy_update())
    if applied is not None:
        if applied:
            print("\n✅ Update applied by the policy-defined update command.")
            print("\n  Restart the gateway to use the new version:")
            print("    kirocrew restart")
        else:
            if commands_refused_here():
                print(f"\n❌ {EXTERNALLY_MANAGED_MESSAGES[UNAVAILABLE_COMMANDS_UNSUPPORTED]}")
            else:
                print("\n❌ The policy-defined update command failed.")
                print("  The log above says why.")
            print("  Not falling back to the built-in updater: this host's policy")
            print("  selects its own update mechanism.")
            sys.exit(1)
        return

    # Run outside the clone with no saved project dir, a source install has no
    # KIROCREW_PROJECT_DIR; the checkout its code loads from is still the one to update.
    proj = os.environ.get("KIROCREW_PROJECT_DIR", "") or str(_source_checkout_root() or "")
    # Dispatch on the shared derivation, not on the git probe alone. The probe
    # answers "is this a working tree", which is NOT the same question as "who
    # owns updating this install": a container or a desktop bundle pointed at a
    # checkout would otherwise take the git path here and reset a tree its own
    # updater owns. `derive_capability` puts the externally managed stamp first
    # for exactly that reason, and this is the surface that has to honour it.
    capability = derive_capability(install_root=proj)

    if capability.managed_by != MANAGED_BY_GIT:
        from kiro_crew.platform.update_capability import MANAGED_BY_ELECTRON

        if capability.managed_by == MANAGED_BY_ELECTRON and not capability.defers:
            # A Windows desktop install with no desktop app hosting it.
            from kiro_crew.cli_desktop_update import update_desktop_install

            update_desktop_install()
            return
        if capability.defers:
            reason = capability.unavailable_reason or ""
            print(f"  ℹ️  This install ({distribution()}) is managed externally.")
            print(f"  {EXTERNALLY_MANAGED_MESSAGES.get(reason, '')}")
            return

        # Wheel / cli.sh install path.
        layout = InstallLayout(
            kind=distribution() or "wheel",
            proj=proj,
            is_git=False,
            is_externally_managed=False,
            guidance="",
        )
        _update_wheel(layout)
        return

    print(f"  📂 {proj}")

    from kiro_crew.platform.update_governance import (
        git_command_env,
        repo_exec_config_reason,
        resolve_remote_url,
        update_blocked_reason,
    )
    from kiro_crew.platform.update_partial_clone import fetch_missing_objects
    from kiro_crew.platform.update_stale_dashboard import dashboard_is_stale

    # One env for every git call below, built first: it strips an inherited
    # `GIT_DIR`, so the branch, the guards and the reset all judge `proj`, and it
    # reads no agent-writable global config. Only the fetch keeps the operator's
    # transport setup (`_fetch_env`, below).
    _git_env = git_command_env()

    try:
        branch_result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=proj,
            env=_git_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired as exc:
        logging.getLogger("kiro_crew.cli_server").warning(
            "git rev-parse timed out after %ss during update", exc.timeout
        )
        print("❌ Could not determine current branch (git rev-parse timed out)")
        sys.exit(1)
    if branch_result.returncode != 0:
        print("❌ Could not determine current branch")
        sys.exit(1)
    # A detached HEAD (or no branch name at all) has no branch of its own to
    # follow. Its upstream is picked from origin's own branches further down,
    # once the remote has passed the source pin.
    branch = branch_result.stdout.strip()
    if branch == "HEAD":
        branch = ""
    detached = not branch

    # Source pin, checked before the fetch so a blocked update never touches the
    # tree. A human at a terminal is not the authorization: the fleet decides
    # which remote this host may take code from.
    # The fetch reads the operator's own global config (their credential helper,
    # ssh command), as it did before; the pin judges that same view.
    _fetch_env = git_command_env(human_transport=True)
    _blocked = update_blocked_reason(
        resolve_remote_url(proj, fetch_env=_fetch_env, remote="origin")
    )
    if _blocked:
        print(f"  🛡️  Update blocked by security policy: {_blocked}")
        sys.exit(1)

    # The checkout is a tree agents can write, and `fetch`, `status` and
    # `reset --hard` below EXEC programs its own git config names (hooks,
    # `core.fsmonitor`, `filter.<name>.smudge`). A human typing `kirocrew update`
    # has not agreed to run those. Fixed-name keys are pinned by `git_command_env`;
    # a repo-named driver cannot be pinned, so it is refused, as on the dashboard
    # and unattended paths.
    _exec_config = repo_exec_config_reason(proj, git="git", human_transport=True)
    if _exec_config:
        print(f"  🛡️  Update refused: {_exec_config}, which git would run during the update.")
        print("      Remove it from the checkout's git config, then retry.")
        sys.exit(1)

    fetch_ref = branch
    fetch_opts: list[str] = []
    # The OID HEAD had when a release-tag update started; "" on every other path.
    release_head = ""
    head_tags: list[str] = []
    release_tag = ""
    if (
        release is not None
        and not branch
        and (at_release := _release_tag_checkout(proj, _git_env)) is not None
    ):
        release_head, head_tags = at_release
        release_tag, already_message = _release_update_tag(proj, _fetch_env, release, head_tags)
        if not release_tag:
            _finish_pending(
                proj,
                _git_env,
                already_message,
                release_tags=tuple(head_tags),
                fetch_env=_fetch_env,
            )
            return
        # Only that tag: origin's branches share no history with it. Depth 1 only
        # on a shallow clone: on a complete one `--depth` would make it shallow.
        # No leading `+`, so a local tag of that name is never overwritten (a
        # clash fails the fetch); the tag written here is what lets the next
        # update recognise the checkout.
        fetch_opts = ["--depth", "1"] if _is_shallow_clone(proj, _git_env) else []
        fetch_opts.append("--no-tags")
        fetch_ref = f"refs/tags/{release_tag}:refs/tags/{release_tag}"
    elif not branch:
        branch = _detached_upstream_branch(proj, _fetch_env)
        # Spelled as a full refspec: a detached clone (a tag, or `--single-branch`
        # of another branch) may map no fetch refspec to this branch, and a bare
        # name would then fill only FETCH_HEAD, leaving the pin below unresolved.
        fetch_ref = f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
    # What every message below names as the upstream, and the ref the pin reads.
    upstream = release_tag or f"origin/{branch}"  # short-origin-ok: printed, never run
    upstream_ref = f"refs/tags/{release_tag}" if release_tag else f"refs/remotes/origin/{branch}"
    # Every printed retry repeats the release path's flag, or it would run the main path.
    release_opt = f" --release {release}" if release_tag else ""

    # Fetch + reset --hard: no merge conflicts, untracked files preserved
    print("  ⬇️  git fetch…")
    try:
        result = platform_compat.run_killing_tree_on_timeout(
            # `--upload-pack` beats every configured upload-pack (an env pin does
            # not: git takes the first value it reads, the repository's). The bare
            # name is what an ssh server accepts.
            ["git", "fetch", "--upload-pack=git-upload-pack", *fetch_opts, "origin", fetch_ref],
            cwd=proj,
            env=_fetch_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=UPDATE_FETCH_TIMEOUT_S,
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired as exc:
        logging.getLogger("kiro_crew.cli_server").warning(
            "git fetch timed out after %ss during update", exc.timeout
        )
        print(f"  ❌ git fetch timed out after {exc.timeout:g}s and kept nothing it downloaded.")
        print(f"  Run `kirocrew update{release_opt}` again to retry the fetch.")
        sys.exit(1)
    finally:
        # A killed fetch leaves its partial pack. The update check's reaper takes
        # every one older than its threshold, so this run's goes on a later run.
        reap_stale_tmp_packs(proj)
    if result.returncode != 0:
        print(f"  ❌ git fetch failed:\n{result.stderr.strip()}")
        sys.exit(1)

    # Pin the fetched upstream to one commit. Every judgment below -- "already
    # up to date", the divergence counts, the interpreter floor -- and the reset
    # itself name this OID rather than origin/<branch>, so they all describe
    # the same revision by construction: a fetch run concurrently from another
    # terminal can move the name, never the pin. Spelled as the full
    # remote-tracking ref: the short form is resolved with tags ahead of
    # remotes, so a tag named `origin/<branch>` -- which a fetch auto-follows
    # from the remote -- would otherwise be what every judgment and the reset
    # took as the upstream.
    try:
        pin_result = subprocess.run(
            ["git", "rev-parse", "--verify", f"{upstream_ref}^{{commit}}"],
            cwd=proj,
            env=_git_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired as exc:
        logging.getLogger("kiro_crew.cli_server").warning(
            "git rev-parse timed out after %ss during update", exc.timeout
        )
        print(f"  ❌ Could not resolve {upstream} (git rev-parse timed out)")
        sys.exit(1)
    target = pin_result.stdout.strip()
    if pin_result.returncode != 0 or not target:
        print(f"  ❌ Could not resolve {upstream}:\n{pin_result.stderr.strip()}")
        sys.exit(1)

    # Check if there are new commits
    try:
        diff_result = subprocess.run(
            # No textconv/external diff: a driver named by repo config planted
            # while the fetch ran would otherwise run here, before the
            # post-fetch exec-config re-check.
            ["git", "diff", "--no-textconv", "--no-ext-diff", "HEAD", target, "--quiet"],
            cwd=proj,
            env=_git_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
        up_to_date = diff_result.returncode == 0
    except subprocess.TimeoutExpired as exc:
        logging.getLogger("kiro_crew.cli_server").warning(
            "git diff timed out after %ss during update", exc.timeout
        )
        # Same branch a non-zero exit takes: assume new commits exist and let
        # the divergence guard below re-classify before anything destructive.
        print("  ⚠️  git diff timed out — continuing to the divergence check")
        up_to_date = False
    if up_to_date:
        marker = update_pending.marker_path(proj, _git_env)
        if marker is not None and update_pending.present(marker):
            _finish_pending(
                proj,
                _git_env,
                "\n✅ Already up to date!",
                target=target,
                release_tags=tuple(head_tags) if release_tag else (),
                fetch_env=_fetch_env,
            )
            return
        if not dashboard_is_stale(proj, _git_env):
            print("\n✅ Already up to date!")
            return
        # A `git pull` moved the code without building it, or an earlier update's
        # build did not finish. The build runs the checkout's own scripts, as it does
        # after a reset, so it gets the reset's guarantee: the files are the upstream
        # revision's.
        _build_up_to_date(
            proj,
            _git_env,
            "  ℹ️  The code is up to date, but the dashboard was built from another version.",
        )
        return

    # Divergence guard. The hard reset below discards local COMMITTED work,
    # and the tracked-change prompt after this only sees uncommitted edits —
    # a checkout carrying its own commits passes that prompt silently.
    # Mirror the dashboard check's verdict: only a fast-forwardable checkout
    # (behind and not ahead) proceeds to the reset; ahead-only has nothing to
    # pull and returns without resetting; true divergence refuses unless the
    # operator explicitly opted in with --force. Counted against the pinned
    # commit — exactly what the reset targets.
    #
    # This runs TWICE — once here, once immediately before the reset — because
    # the prompt below makes the gap to the destructive step unbounded. Both
    # calls go through one classifier so the two sites differ only in what they
    # PRINT, never in which states they recognise: a state handled in one and
    # forgotten in the other is how a guard grows a hole.
    def _divergence_verdict() -> tuple[str, int, int]:
        """Classify HEAD against the pinned upstream commit for the reset decision.

        Returns ``(verdict, ahead, behind)`` where verdict is one of:

        * ``"unreadable"`` — the comparison could not be read; the caller must
          refuse, since a guard that cannot count must not wave a destructive
          reset through.
        * ``"up_to_date"`` — nothing to pull (``behind == 0``), so
          origin/<branch> is an ancestor of HEAD and the reset could only
          REMOVE commits. Never resettable, ``--force`` included: that flag
          exists to let a real update discard diverged work, not to delete
          commits when there is nothing to update to.
        * ``"diverged"`` — ahead AND behind; resettable only under ``--force``.
        * ``"fast_forward"`` — behind and not ahead; nothing of its own to lose.
          On a release-tag update this is the answer, uncounted, while HEAD is
          still the commit the update started from, or ``"up_to_date"`` when the
          tag is on that commit too: that commit is a release tag's own, which
          the tag keeps reachable, and a depth-1 history cannot be counted. Once
          HEAD has moved it is counted like any other, and a depth-1 history
          reads as diverged.
        """
        if release_head and _head_oid(proj, _git_env) == release_head:
            return ("up_to_date" if target == release_head else "fast_forward"), 0, 0
        # Same env as the reset, so the guard judges the repository it resets.
        counts = count_divergence_sync(proj, target, env=_git_env)
        if isinstance(counts, DivergenceUnreadable):
            if counts.reason == UNREADABLE_UNPARSEABLE:
                print(f"  ❌ Could not parse the commit counts against {upstream}:")
                print(f"     {counts.detail!r}")
            else:
                print(f"  ❌ Could not compare HEAD against {upstream}:")
                print(f"     {counts.detail}")
            return "unreadable", -1, -1
        ahead, behind = counts.ahead, counts.behind
        if behind == 0:
            return "up_to_date", ahead, behind
        if ahead > 0:
            return "diverged", ahead, behind
        return "fast_forward", ahead, behind

    def _up_to_date_message(ahead: int) -> str:
        suffix = f" ({ahead} local commit(s) ahead of {upstream})" if ahead else ""
        message = f"\n✅ Already up to date!{suffix}"
        if dashboard_is_stale(proj, _git_env):
            message += "\n  ⚠️  The dashboard was built from another version."
            message += f"\n      To build it from this checkout, run `make build` in {proj}"
        return message

    verdict, ahead, behind = _divergence_verdict()
    if verdict == "unreadable":
        sys.exit(1)
    if verdict == "up_to_date":
        _finish_pending(
            proj,
            _git_env,
            _up_to_date_message(ahead),
            target=target,
            release_tags=tuple(head_tags) if release_tag else (),
            fetch_env=_fetch_env,
        )
        return
    if verdict == "diverged":
        if not force:
            # --release moves only a checkout on no branch.
            at_release = _release_tag_checkout(proj, _git_env) if detached else None
            if at_release is not None:
                # The commits ahead are the release's own, not work done here.
                print(f"  ⚠️  This checkout is on release {', '.join(at_release[1])}, and")
                print(f"      {ahead} of that release's commit(s) are not on {upstream}.")
                print("  To move to a newer release:")
                print("      kirocrew update --release VERSION")
                print(f"  To follow {upstream} instead (the release tag stays in the checkout):")
                print("      kirocrew update --force")
                sys.exit(1)
            print(f"  ⚠️  This checkout has diverged from {upstream}:")
            print(f"      {ahead} local commit(s) not on {upstream}, {behind} behind.")
            print("  A hard reset would discard the local commits. Reconcile instead:")
            print(f"      git rebase {upstream}    (or: git merge {upstream})")
            print("  Or discard the local commits explicitly:")
            print(f"      kirocrew update{release_opt} --force")
            sys.exit(1)
        print(f"  ⚠️  --force: discarding {ahead} local commit(s) not on {upstream}.")

    # A partial clone's fetch brought commits and no file contents, and every call
    # below runs with on-demand downloads off. Each download names `origin` again,
    # so the source pin and the config are judged again right before it: the fetch
    # above can take its full timeout, and the checkout is agent-writable.
    def _download_refusal() -> str:
        blocked = update_blocked_reason(
            resolve_remote_url(proj, fetch_env=_fetch_env, remote="origin")
        )
        if blocked:
            return f"blocked by security policy: {blocked}"
        exec_config = repo_exec_config_reason(proj, git="git", human_transport=True)
        return f"{exec_config} is in the checkout's git config; remove it" if exec_config else ""

    missing_reason = fetch_missing_objects(
        proj, target, env=_git_env, fetch_env=_fetch_env, refusal=_download_refusal
    )
    if missing_reason:
        print(f"  ❌ Could not download the new version's files: {missing_reason}")
        print(f"  Nothing was changed. Run `kirocrew update{release_opt}` again to retry.")
        sys.exit(1)

    # Interpreter floor of the pinned revision, read from the commit itself. The
    # reinstall below would refuse it anyway, but only after the reset has moved
    # the tree to code this venv cannot import -- leaving a running gateway
    # serving old code out of memory while every lazy import reads the new
    # files, and every later `kirocrew update` repeating the reset and the
    # refusal. Judged here: before the operator is asked to discard anything,
    # and outside the re-classification that must stay adjacent to the reset.
    try:
        floor_breach = dep_sync.incoming_python_floor_breach(
            Path(proj), target, Path(sys.executable), env=_git_env
        )
    except dep_sync.IncomingFloorUnreadable as exc:
        # Unreadable is not absent: a git failure here must refuse, or it is
        # the one way the revision the gate exists to keep out still lands.
        print(f"  ❌ Could not read the incoming revision's interpreter requirement: {exc}")
        sys.exit(1)
    if floor_breach:
        print(f"  ❌ Refusing to update: {floor_breach}")
        sys.exit(1)

    # Re-read the repo-named driver config before `status`: the fetch above can
    # take its full timeout, and `status` runs a `filter.<name>.clean` planted in
    # that window on every stat-dirty file.
    _exec_config = repo_exec_config_reason(proj, git="git", human_transport=True)
    if _exec_config:
        print(f"  🛡️  Update refused: {_exec_config}, which git would run during the update.")
        print("      Remove it from the checkout's git config, then retry.")
        sys.exit(1)

    # Warn about local tracked-file changes before discarding
    try:
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=proj,
            env=_git_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired as exc:
        logging.getLogger("kiro_crew.cli_server").warning(
            "git status timed out after %ss during update", exc.timeout
        )
        # Fail closed: this check exists to warn before the hard reset
        # discards local tracked changes, so an unreadable answer must
        # refuse the reset — same stance as the unreadable-divergence guard.
        print("  ❌ Could not check for local changes (git status timed out)")
        sys.exit(1)
    if status.returncode != 0:
        # A failed status prints nothing, which would read as a clean tree and
        # skip the prompt. Refuse, like the timeout above.
        print(f"  ❌ Could not check for local changes (git status exited {status.returncode})")
        detail = (status.stderr or "").strip()
        if detail:
            print(f"      {detail.splitlines()[0]}")
        sys.exit(1)
    tracked_changes = [
        line for line in status.stdout.strip().splitlines() if not line.startswith("??")
    ]
    if tracked_changes:
        count = len(tracked_changes)
        files = "1 file" if count == 1 else f"{count} files"
        rerun = f"kirocrew update{release_opt}" + (" --force" if force else "")
        print(f"  ⚠️  You have uncommitted changes in {files}. Updating will discard them:")
        for line in tracked_changes[:10]:
            print(f"      {line}")
        if count > 10:
            print(f"      … and {count - 10} more")
        # The folder goes on a line of its own, not into a command: no one
        # quoting keeps every legal path literal in sh, cmd.exe and PowerShell.
        print("  Answer N to keep them. To keep them and still update, go to the checkout:")
        print(f"      {proj}")
        print("  and run there:")
        print("      git stash")
        print(f"      {rerun}")
        print("      git stash pop")
        try:
            resp = input("  Discard these changes and update anyway? [y/N] ").strip().lower()
        except EOFError:
            # No terminal to answer on (piped or closed stdin) reads as N.
            print()
            resp = ""
        if resp != "y":
            print("  Aborted. Your changes were kept; nothing was updated.")
            sys.exit(0)

    # Re-classify immediately before the reset. The verdict above is a
    # snapshot, and the prompt makes the gap to the reset unbounded:
    # committing the listed changes in another terminal is the natural way to
    # rescue them, and rebasing them onto the upstream afterwards is the
    # natural next step — the first leaves the snapshot stale, the second
    # turns the checkout ahead-only, and both end in the reset deleting the
    # commits the operator just made to save that work. Only HEAD can move
    # here: the reset targets the pinned commit, which no concurrent fetch can
    # rewrite, so this needs no second network round trip.
    verdict, ahead, behind = _divergence_verdict()
    if verdict == "unreadable":
        sys.exit(1)
    if verdict == "up_to_date":
        # Not an error: the operator's own commits made the update unnecessary.
        # Unresettable even under --force, exactly as in the first pass.
        _finish_pending(
            proj,
            _git_env,
            _up_to_date_message(ahead),
            target=target,
            release_tags=tuple(head_tags) if release_tag else (),
            fetch_env=_fetch_env,
        )
        return
    if verdict == "diverged" and not force:
        print(f"  ⚠️  Refusing to reset: {ahead} local commit(s) appeared on HEAD while")
        print("      this update was waiting, which a hard reset would discard.")
        print(f"      Reconcile with: git rebase {upstream}")
        sys.exit(1)

    # Re-read the repo-named driver config right before the reset: the fetch and
    # the prompt above leave an unbounded gap, and a `filter.<name>.smudge`
    # planted in it would run on the reset's checkout.
    _exec_config = repo_exec_config_reason(proj, git="git", human_transport=True)
    if _exec_config:
        print(f"  🛡️  Update refused: {_exec_config}, which git would run during the reset.")
        print("      Remove it from the checkout's git config, then retry.")
        sys.exit(1)

    collisions = _untracked_collisions(proj, target, _git_env)
    if collisions is None:
        print("  ❌ Could not check for untracked files the update would overwrite")
        sys.exit(1)
    if collisions:
        # `git reset --hard` replaces an untracked file at a path the target adds
        # without a word, and the `??` lines skipped above never named it.
        print("  ❌ Refusing to update: untracked files would be overwritten:")
        for name in collisions[:10]:
            print(f"      {name}")
        print(
            "  ❌ Update refused: move or remove these untracked files: "
            + ", ".join(collisions[:10])
        )
        sys.exit(1)

    _snapshot_memory_or_exit()
    marker = update_pending.marker_path(proj, _git_env)
    recorded = False
    try:
        if marker is None:
            raise OSError("git named no location for it")
        update_pending.write(marker, target)
        recorded = True
    except OSError as exc:
        print(
            f"  ⚠️  Could not record this update as in progress ({exc}); if it is"
            " interrupted, the next kirocrew update will not notice."
        )
    print(f"  🔄 git reset --hard {upstream} ({target[:12]})…")
    # No timeout. A timeout's kill lands mid-checkout: git has removed the old
    # revision's files but not yet written the new ones, so HEAD stays put,
    # `.git/index.lock` stays behind, and the package fails to import, so
    # this command cannot even start again to repair it. The env pins and the
    # driver refusal above leave the reset none of the repository's programs
    # to run, so it waits only on the disk; one that stalls there is the
    # operator's to interrupt with Ctrl-C, which git handles by releasing its
    # lock.
    result = subprocess.run(
        ["git", "reset", "--hard", target],
        cwd=proj,
        env=_git_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        **UTF8_TEXT,
    )
    if result.returncode != 0:
        print(f"  ❌ git reset failed:\n{result.stderr.strip()}")
        sys.exit(1)

    # Update the optional kiro-cli backend if present. Pinned to an absolute
    # path from the known install directories, with the inherited PATH excluded:
    # a bare argv0 is re-resolved inside exec against a PATH that can lead with
    # an agent-writable directory, and a `which` probe's answer is not what exec
    # would run. No pin -> skip the step; a PATH-only install is reported so the
    # operator knows why it was skipped and which override puts it back.
    # On the KAS bundle route kiro-cli -- present or not -- is not part of what
    # runs: the engine is Crew's own install, which the release install below
    # lays down for the new release's pin (``release_apply``). Decided before the
    # kiro-cli pin so a host without kiro-cli prints the reason, not a PATH note.
    # Local import: this body runs on the ``cli_server`` facade's globals.
    from kiro_crew import crewmate_harness
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.config import KiroCrewConfig

    # No configured harness choice (main, crewmate, a Bot's pin, an enabled failover
    # chain) spawns kiro-cli. An unreadable config reads as "one does", so the step
    # keeps running as it did.
    try:
        no_kiro_cli_role = not crewmate_harness.kiro_cli_runs_anywhere(KiroCrewConfig.load())
    except Exception:
        no_kiro_cli_role = False
    # The KAS reason is printed only when no configured role names kiro-cli
    # (``crewmate_harness.kiro_cli_runs_anywhere``); otherwise the step runs.
    if no_kiro_cli_role and kas_bundle.kas_selected_for_a_role():
        print(
            "  ℹ️  kiro-cli update skipped: KAS runs Kiro Crew's own engine bundle, not kiro-cli."
        )
        kiro_cli_bin, unpinned_kiro_cli = None, False
    elif no_kiro_cli_role:
        # The self-update has no result this install reads, and a slow link makes
        # it run to its 120 s timeout while the gateway is down.
        print("  ℹ️  kiro-cli update skipped: no selected backend runs kiro-cli.")
        kiro_cli_bin, unpinned_kiro_cli = None, False
    else:
        kiro_cli_bin, unpinned_kiro_cli = pin_kiro_cli()
    if kiro_cli_bin is None and unpinned_kiro_cli:
        print(f"  ⚠️  kiro-cli update skipped: {PATH_ONLY_INSTALL_NOTE}")
    if kiro_cli_bin is not None and is_bundled_kiro_cli(kiro_cli_bin, os.environ):
        # The desktop app's bundled copy lives inside the signed bundle and is
        # replaced by the app update, never in place.
        print("  ℹ️  kiro-cli is the desktop app's bundled copy; it updates with the app")
        kiro_cli_bin = None
    if kiro_cli_bin is not None:
        print("  🔄 kiro-cli update")
        try:
            subprocess.run(
                [kiro_cli_bin, "update"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=120,
            )
        except subprocess.TimeoutExpired as exc:
            logging.getLogger("kiro_crew.cli_server").warning(
                "kiro-cli update timed out after %ss; skipping (best-effort)", exc.timeout
            )
            print("  ⚠️  kiro-cli update timed out — run manually: kiro-cli update")
        except OSError as exc:
            # A kiro-cli file that cannot start (truncated, wrong architecture, a
            # script whose interpreter is gone). The checkout has already moved,
            # so the install and the dashboard build below must still run.
            logging.getLogger("kiro_crew.cli_server").warning(
                "kiro-cli update could not run (%s); skipping (best-effort)", exc
            )
            print(f"  ⚠️  kiro-cli update could not run ({exc}) — run manually: kiro-cli update")

    _build_and_install(proj)
    if recorded and marker is not None:
        _clear_pending(marker)


def _build_and_install(proj: str) -> None:
    """Build the dashboard and install the revision *proj* has checked out.

    The last part of an update, also run alone when only the dashboard is behind.
    Exits 1 when the install or the build fails.
    """
    # Ensure a supported Node.js for frontend builds
    from kiro_crew.cli_gateway_boot import _ensure_node  # read here: a patch seam
    from kiro_crew.platform.update_governance import git_command_env
    from kiro_crew.platform.update_stale_dashboard import dashboard_is_stale

    print("  🔄 Checking Node.js…")
    _ensure_node(proj)
    # ensure-node.sh records the node it chose in <data home>/node-bin-dir but
    # cannot change this process's PATH. Put the node dirs first, so the build's
    # npm lookup and npm's own `node` both resolve that toolchain.
    node_bin_dirs.cache_clear()
    os.environ["PATH"] = node_augmented_path(os.environ.get("PATH", ""))

    # Build the dashboard frontend assets (npm), then reinstall the package. A
    # failed build does not skip the install (the tree has already moved, and
    # its dependencies must land); it fails the update after it, before the
    # restart hint, because restarting would serve the new backend the previous
    # bundle.
    build = build_frontend_sync(Path(proj))

    # Install the pulled release into this CLI's own venv: its code, then the
    # KAS engine it pins (release_apply). `kirocrew update` is itself run FROM
    # the console script pip would have to rewrite, so on Windows the reinstall
    # cannot succeed and dep_sync substitutes a dependency-only sync (it reports,
    # rather than silently tolerating, a revision that repointed the script —
    # that is the one case still needing a terminal without kirocrew running).
    print("  🔨 Installing the pulled revision…")

    def _emit(message: str, error: bool) -> None:
        print(f"  {'❌' if error else '•'} {message}")

    rc = release_apply.apply_release(
        release_apply.GitRelease(Path(proj), Path(sys.executable), _emit, trusted_env=False)
    )
    if rc != 0:
        sys.exit(1)
    if build.outcome == "failed":
        print(f"  ❌ {build.failure_message()}")
        see_log = "; see the log above" if build.tail else ""
        print(f"      Do not restart the gateway until the dashboard builds{see_log}.")
        sys.exit(1)

    if build.outcome == "skipped" and dashboard_is_stale(proj, git_command_env()):
        print("\n⚠️  Kiro Crew updated, except the dashboard, which is still the previous version.")
        # Not `kirocrew update`: on a release-tag checkout that moves to a branch.
        print(f"  Fix the warning above, then run `make build` in {proj}")
    else:
        print("\n✅ Kiro Crew updated!")

    _refresh_agent_config(proj)

    # Reconcile the running gateway's update badge. The reset above moved the
    # tree, but a long-lived gateway keeps serving the pre-update verdict from
    # its cache until the next 12-hourly poll, a manual check, or a restart --
    # so the About panel shows "Update available" for a checkout that is now
    # current. Poke it to drop the cache and re-check. Best-effort: the update
    # has already succeeded, so a gateway that is not running or a call that
    # fails must not change the outcome or the exit code.
    _revalidate_gateway_update_check()

    # A running gateway keeps serving the code it imported at boot, so the pulled
    # revision takes effect only after a restart -- the same hint the wheel,
    # managed-venv and provider paths print.
    print("\n  Restart the gateway to use the new version:")
    print("    kirocrew restart")


def _revalidate_gateway_update_check() -> None:
    """Best-effort: tell the running gateway to re-check for updates now.

    Called at the end of a successful git-checkout update so the About panel's
    "Update available" badge reconciles immediately instead of waiting for the
    next scheduled poll. Reuses the CLI's own loopback transport and the
    per-generation local secret, the same pair `kirocrew token` and
    `kirocrew logout` use to reach the gateway.

    No gateway (no secret to reach one) returns silently — the next boot
    re-checks anyway. A reachable gateway that refuses or errors prints one
    fallback line. Nothing here raises, and nothing changes the exit code: the
    update has already succeeded.
    """
    try:
        port = resolve_client_port(None)
        # The secret must reach only THIS install's gateway: a stale configured
        # port bound by a co-resident local user would otherwise receive the
        # shared local secret -- the live gateway's own accepted credential --
        # which they could replay to mint owner tokens. The proof is bound to
        # the connection that carries it (_owner_verified_secret_urlopen), not
        # checked on one connection and sent on another, which would leave the
        # gateway free to die and a foreign listener free to bind the port in
        # between.
        secret = read_local_secret(port, dial_host=loopback_dial_host(port))
        if not secret:
            # No gateway running (or no secret to reach one) -- the next boot
            # re-checks anyway, so there is nothing to reconcile.
            return
        req = urllib.request.Request(
            f"http://{loopback_url_host(port)}:{port}/api/update/revalidate",
            method="POST",
            headers={"X-Local-Secret": secret, "Content-Type": "application/json"},
            data=b"{}",
        )
        with _owner_verified_secret_urlopen(
            req, port, timeout=5, operation="gateway_update_revalidate"
        ) as resp:
            if int(resp.status) == 200:
                print("  🔄 Update badge refreshed on the running gateway")
                return
        print("  ℹ️  Could not refresh the update badge; it reconciles on next check")
    except (
        _GatewayPeerRefused,
        http.client.HTTPException,
        OSError,
        ValueError,
        urllib.error.URLError,
    ):
        # Includes a gateway that is not up (connection refused), a peer whose
        # ownership could not be proven on the connection, and any malformed
        # response. The update stands regardless.
        print("  ℹ️  Could not refresh the update badge; it reconciles on next check")


def _refresh_agent_config(proj: str) -> None:
    """Re-install agent config so new denied commands take effect.

    Runs as a subprocess since the current process has old code loaded. The
    refresh is best-effort: the update itself has already succeeded, so any
    failure here downgrades to a warning telling the operator to re-run setup.

    Two hardening properties this call site must keep:

    * ``stdin`` is ``DEVNULL``. With ``capture_output=True`` the child's
      output is piped into a buffer nobody displays until the call returns,
      so any prompt it asks is invisible — and with an inherited terminal it
      would block silently until the timeout. EOF on stdin makes a prompt
      return immediately instead of hanging (``_input_or_skip`` takes its
      ``_SetupAborted`` path, which exits 1 and lands on the failed-refresh
      warning below; a bare ``input()`` gets ``EOFError``), structurally,
      without relying on every
      prompt in setup to guard itself with an isatty check.
    * ``TimeoutExpired`` is caught. It is raised, not returned, so without a
      handler a slow refresh would traceback out of ``kirocrew update`` right
      after the success banner printed.
    """
    print("  🔒 Refreshing agent config…")
    try:
        r = subprocess.run(
            platform_compat.isolated_python_argv("-P", "-m", "kiro_crew", "setup", "--agent-only"),
            cwd=proj,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired as exc:
        logging.getLogger("kiro_crew.cli_server").warning(
            "agent-only config refresh timed out after %ss; skipping (best-effort)", exc.timeout
        )
        print("  ⚠️  Agent config refresh timed out — run: kirocrew setup --agent-only")
        return
    if r.returncode == 0:
        print("  ✅ Agent config refreshed (deniedCommands + hooks updated)")
    else:
        print("  ⚠️  Agent config refresh failed — run: kirocrew setup --agent-only")


#: How long ``kirocrew update`` waits for the release feed, name lookup included.
_FEED_TIMEOUT_SECS = 15.0


def _update_wheel(layout) -> None:
    """Update a wheel/cli.sh install by checking the release feed and re-running the installer.

    This is the path taken when ``derive_capability`` hands the update to Kiro Crew's
    own installer — the standard state for ``curl | sh`` installs where the venv at
    ``~/.kiro/crew-venv`` has no source tree.
    """

    from kiro_crew import __version__ as local_version
    from kiro_crew.platform import wheel_apply
    from kiro_crew.platform.update_layout import (
        non_managed_pip_update_hint,
        release_channel,
        wheel_update_command,
    )
    from kiro_crew.platform.wheel_engine import running_from_managed_venv, running_from_pipx

    channel = release_channel()
    # The one preflight every apply route runs, in its one order: the policy
    # source pin on both CDN bases (a pinned fleet's wheel installs cannot bypass
    # the ceiling), then the shape of the operator-set KIROCREW_CDN_BASE, which
    # flows through wheel_update_command() into ``sh -c``.
    try:
        feed_base, artifact_base = wheel_apply.preflight_bases()
    except wheel_apply.WheelApplyRefused as exc:
        if exc.code == "blocked_by_policy":
            print(f"  🛡️  Update blocked by security policy: {exc.message}")
        else:
            print("  ❌ CDN base URL contains disallowed characters")
        sys.exit(1)
    feed_url = f"{feed_base}/feed/{channel}/latest-cli.json"

    print(f"  📦 Install type: {layout.kind} (channel: {channel})")
    # feed_url embeds the CDN base; a userinfo-bearing KIROCREW_CDN_BASE
    # (user:pass@host) passes cdn_bases_are_safe() and would otherwise land in
    # terminal scrollback. Redact the displayed form; the fetch below still uses
    # the real feed_url.
    from kiro_crew.security import redact_credentials

    shown_feed_url, _ = redact_credentials(feed_url)
    print(f"  📡 Checking {shown_feed_url}…")

    # Fetch the release feed (scheme-validated to satisfy SAST — cdn_bases()
    # already enforces https but Semgrep cannot see through the indirection).
    if not feed_url.startswith("https://"):
        print(f"  ❌ Refusing non-HTTPS feed URL: {shown_feed_url}")
        sys.exit(1)
    import threading

    from kiro_crew.asset_downloader import network_failure_cause

    # The socket timeout starts after the name lookup, which has none, so the whole
    # fetch runs on a daemon thread and is abandoned, not cancelled, at the deadline:
    # the lookup cannot be interrupted (as ``dashboard.urls._resolve_hostname_bounded``).
    feed_timeout = _FEED_TIMEOUT_SECS
    fetched: list[bytes] = []
    failed: list[BaseException] = []

    def _fetch() -> None:
        try:
            req = urllib.request.Request(feed_url, headers={"User-Agent": "kirocrew-update/1"})
            with urllib.request.urlopen(  # nosemgrep: dynamic-urllib-use-detected
                req, timeout=feed_timeout
            ) as resp:
                fetched.append(resp.read(65536 + 1))
        except BaseException as exc:  # noqa: BLE001 - handed to the waiting thread below
            failed.append(exc)

    worker = threading.Thread(target=_fetch, name="kc-update-feed", daemon=True)
    try:
        worker.start()
    except RuntimeError:
        _fetch()  # no thread to spare: fetch here, as before, with no deadline on the lookup
    else:
        worker.join(feed_timeout)
    try:
        if failed:
            raise failed[0]
        if not fetched:
            raise TimeoutError(f"no answer within {feed_timeout:.0f} s")
        raw = fetched[0]
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"  ❌ Could not reach release feed: {network_failure_cause(e) or e}")
        print("\n  To update manually, run:")
        print(f"    {wheel_update_command(channel)}")
        sys.exit(1)

    if len(raw) > 65536:
        print("  ❌ Release feed response too large — may be corrupted")
        sys.exit(1)

    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        print("  ❌ Release feed is not valid JSON")
        sys.exit(1)

    if not isinstance(manifest, dict):
        print("  ❌ Release feed has unexpected format")
        sys.exit(1)

    if manifest.get("schema") != "kirocrew-cli-artifact-manifest-v1":
        print("  ❌ Release feed schema mismatch — update the installer first")
        print(f"    {wheel_update_command(channel)}")
        sys.exit(1)

    if manifest.get("channel") != channel:
        print(f"  ❌ Feed channel mismatch (expected {channel}, got {manifest.get('channel')})")
        sys.exit(1)

    remote_version = manifest.get("version", "")
    if not remote_version or not isinstance(remote_version, str):
        print("  ❌ No version in release feed")
        sys.exit(1)

    print(f"  📋 Current: {local_version}")
    print(f"  📋 Latest:  {remote_version}")

    # Compare versions using the same logic as the dashboard
    from kiro_crew.release_channel import _is_newer

    newer = _is_newer(remote_version, local_version)
    if newer is None:
        print("  ⚠️  Could not compare versions — updating anyway to be safe")
    elif not newer:
        _report_already_latest(local_version)
        return

    # The managed-venv shape takes the shadow path: the new version is built
    # into a fresh sibling tree while this install keeps working, verified,
    # then promoted atomically. The running gateway is never overwritten in
    # place — its restart picks the new tree up through the stable link. Every
    # other shape (pipx, a bare venv the operator manages) keeps the
    # installer re-run, whose behavior is owned by cli.sh.
    if running_from_managed_venv():
        _update_managed_venv(channel, feed_base, artifact_base, remote_version)
        return

    # A plain `pip install` into an environment the user manages (not pipx, not
    # the installer's managed venv) must NOT take the installer re-run: that
    # builds a SECOND copy (a pipx venv, or a managed venv plus a ~/.local/bin
    # symlink) while the environment serving the user keeps the old version, and
    # prints success anyway. pipx installs keep the re-run — the installer owns
    # that venv and upgrades it in place. Refuse with the in-place upgrade hint
    # instead, on every platform (this also replaces the uninformative Windows
    # exit-1 the installer path produced).
    if not running_from_pipx():
        upgrade, restart = non_managed_pip_update_hint()
        from kiro_crew.security import redact_credentials

        print("\n  ⚠️  This looks like a plain `pip install` in an environment you manage.")
        print("  Re-running the installer would add a second copy and leave this one")
        if upgrade.command is not None:
            # The upgrade command embeds the CDN base, and a userinfo-bearing
            # KIROCREW_CDN_BASE (user:pass@host) passes _SAFE_CDN_BASE_RE — so the
            # PRINTED form runs the same credential redaction the gateway sibling
            # applies to its logged form. The command stays runnable; only the
            # displayed credential is stripped.
            printed_upgrade, _ = redact_credentials(upgrade.command)
            print(f"  on {local_version}. Upgrade this environment in place instead:")
            print(f"    {printed_upgrade}")
            print("  then restart the gateway to use the new version:")
            print(f"    {restart}")
        else:
            # The signed wheel could not be fetched/verified, so there is no
            # safe command to hand over — a name-resolving --extra-index-url form
            # would reopen the dependency-confusion vector. Report the failure
            # with retry/manual-install guidance instead. The note carries the
            # channel artifact URL (which embeds the CDN base), so it runs the
            # same credential redaction as the command would.
            printed_note, _ = redact_credentials(upgrade.note)
            print(f"  on {local_version}. The signed upgrade {printed_note}")
            print("  Once upgraded, restart the gateway to use the new version:")
            print(f"    {restart}")
        sys.exit(1)

    # Run the installer
    cmd = wheel_update_command(channel)
    print("\n  🔄 Running installer…")
    print(f"     {cmd}\n")

    # Platform guard: cli.sh is a POSIX shell script; on Windows there is no sh.
    if sys.platform == "win32":
        print("  ❌ Wheel self-update is not supported on Windows.")
        print("  To update manually, run in PowerShell:")
        print(f"    {cmd}")
        sys.exit(1)

    # After the Windows refusal, so a host that cannot self-update never spends a copy.
    _snapshot_memory_or_exit()
    # The installer moves the venv aside and restores it from its TERM trap,
    # so it is never killed outright: it runs in its own session (one group to
    # signal, not ours) and a timeout or Ctrl-C stops it with SIGTERM and a
    # rollback grace before anything is SIGKILLed.
    from kiro_crew.platform.update_provider import INSTALLER_TIMEOUT_TERM_GRACE_SECS

    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(["sh", "-c", cmd], start_new_session=True)
        returncode = proc.wait(timeout=300)
    except FileNotFoundError:
        print("  ❌ 'sh' not found — cannot run the installer.")
        print("  To update manually, run:")
        print(f"    {cmd}")
        sys.exit(1)
    except subprocess.TimeoutExpired:
        if proc is not None:
            try:
                platform_compat.terminate_and_reap_sync(
                    proc, grace=INSTALLER_TIMEOUT_TERM_GRACE_SECS
                )
            except KeyboardInterrupt:
                pass  # the stop already completed; still print the guidance below
        print("\n  ❌ Installer timed out (5 min)")
        print("  Try running manually:")
        print(f"    {cmd}")
        sys.exit(1)
    except KeyboardInterrupt:
        # The installer is outside the terminal's foreground group now, so
        # Ctrl-C reaches only this process; pass the stop on gracefully.
        if proc is not None:
            print("\n  Stopping the installer (it restores the previous install)…")
            try:
                platform_compat.terminate_and_reap_sync(
                    proc, grace=INSTALLER_TIMEOUT_TERM_GRACE_SECS
                )
            except KeyboardInterrupt:
                pass  # a second Ctrl-C during the stop; the stop already completed
        sys.exit(130)
    if returncode != 0:
        print(f"\n  ❌ Installer exited with code {returncode}")
        print("  Try running manually:")
        print(f"    {cmd}")
        sys.exit(1)

    print(f"\n✅ Kiro Crew updated to {remote_version}!")
    print("\n  Restart the gateway to use the new version:")
    print("    kirocrew restart")


def _report_already_latest(local_version: str) -> None:
    """The "nothing to install" outcome, checked against the running gateway.

    An update never restarts a running gateway, so the newest version can be on
    disk while the gateway still serves an older one (the reading ``kirocrew
    doctor``'s ``running:`` row makes). Then the next step is a restart, and this
    says so; a gateway that is down, does not name its version, or runs this same
    version gets the plain "already on the latest" line.
    """
    from kiro_crew.doctor_checks.services import _running_gateway_version
    from kiro_crew.release_channel import _is_newer

    running = _running_gateway_version(resolve_client_port(None))
    if running is not None and _is_newer(local_version, running):
        print(f"\n✅ {local_version} is installed, but the running gateway is still {running}.")
        print("   Restart the gateway to switch to it:")
        print("     kirocrew restart")
        return
    print("\n✅ Already on the latest version!")


def _gateway_holds_update_lock() -> bool:
    """Is the update lock held by this home's running gateway?

    Compares the update lock's holder with the gateway lock's holder; either one
    unknown answers ``False``.
    """
    from kiro_crew import gateway_lock
    from kiro_crew.config.loader import config_dir
    from kiro_crew.platform.wheel_engine import update_lock_holder_pid

    holder = update_lock_holder_pid()
    if holder is None:
        return False
    try:
        return gateway_lock.lock_holder(config_dir()).pid == holder
    except gateway_lock.LockProbeError:
        return False


def _update_managed_venv(
    channel: str, feed_base: str, artifact_base: str, remote_version: str
) -> None:
    """``kirocrew update`` on the managed venv: the shadow engine, in this shell.

    The new version is built into a fresh sibling tree while this install keeps
    working, verified, then promoted atomically; the running gateway is never
    overwritten in place, and its restart picks the new tree up through the
    stable link. Memory readiness is checked before anything is downloaded and
    the copy taken just before promotion, the same steps every apply route runs.
    Children get THIS shell's full environment (``trusted_env=False``), so a
    toolchain on the operator's PATH reaches a source build. How the apply ended
    is read through the one classification the gateway uses, and the installer
    re-run is offered only where it is a real way forward: never while another
    update holds the lock (it would race that apply's promotion) and never for a
    refused memory copy (it would perform the un-copied update).
    """
    from kiro_crew.platform import release_apply, wheel_apply
    from kiro_crew.platform.wheel_engine import WheelUpdateError

    print("\n  🔄 Building the new version beside the current one…")

    def _progress(msg: str) -> None:
        print(f"     {msg}")

    failure: BaseException | None = None
    reattach = False
    try:
        # Inside the try: a feed version outside the release grammar is refused here.
        reattach = wheel_apply.userns_reattach_needed(remote_version)
        # The release, not the wheel: the new version's KAS engine is
        # installed before the stable link flips.
        promoted = release_apply.apply_release(
            release_apply.WheelRelease(
                channel=channel,
                feed_base=feed_base,
                artifact_base=artifact_base,
                expected_version=remote_version,
                progress=_progress,
                preflight=wheel_apply.check_memory_ready,
                before_promote=wheel_apply.memory_snapshot_hook(_progress),
                trusted_env=False,
            )
        )
    except (WheelUpdateError, OSError) as exc:
        # The engine wraps its own I/O failures in WheelUpdateError, but
        # staging-filesystem errors raised outside those conversion sites (a
        # full or unwritable disk at mkdir/tempdir time) surface as raw OSError;
        # both take the operator-facing path instead of a traceback.
        failure = exc
    outcome = wheel_apply.classify(failure)
    if outcome.status == "promoted":
        print(f"\n✅ Kiro Crew {remote_version} installed at {promoted}")
        if reattach:
            print(f"\n  ⚠️  {wheel_apply.userns_reattach_after_apply(remote_version)}")
            return
        print("\n  Restart the gateway to switch to it:")
        print("    kirocrew restart")
        return
    # Redacted: failure text can quote the URL it tried, which may carry
    # credentials from a token-bearing KIROCREW_CDN_BASE.
    message = wheel_apply.shown_failure_text(str(failure), limit=None)
    if outcome.status == "busy":
        if _gateway_holds_update_lock():
            # Not a failure, but the gateway never restarts onto its own update.
            print("\n  ⏳ The running gateway is already installing an update. It does not")
            print("     restart itself: once the install finishes, restart it to switch to")
            print("     the new version:")
            print("       kirocrew restart")
            print("     If `kirocrew --version` has not changed when it is done, run")
            print("     `kirocrew update` again.")
            return
        print(f"\n  ⏳ {message}")
        print("     Another update (possibly the gateway's own) is in progress. Wait for it")
        print("     to finish, then run `kirocrew update` again.")
        sys.exit(1)
    print(f"\n  ❌ {message}")
    if outcome.status in ("snapshot_failed", "deferred"):
        sys.exit(1)
    if outcome.status == "incompatible":
        print(f"  {wheel_apply.incompatible_remedy(channel)}")
        sys.exit(1)
    print("  The current install was not modified. To update by")
    print("  re-running the installer instead:")
    print(f"    {wheel_apply.installer_rerun_command(channel)}")
    sys.exit(1)
