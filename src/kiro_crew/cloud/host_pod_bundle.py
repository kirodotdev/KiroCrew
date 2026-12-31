"""The commits of a local checkout that a host's clone of the checkout's upstream lacks.

``ctx.hosts.pod(..., "up")`` runs a pod of a commit that is usually not pushed
anywhere, so the host cannot fetch it. :func:`build` finds the checkout's upstream
(:func:`upstream`: the remote it tracks, its URL and its default branch, from its own git
config) and packs, in memory, a bundle of ``HEAD --not refs/remotes/<upstream>/<branch>``:
only the commits that branch lacks, which the host fetches from the upstream itself
(``cloud/host_pod_job.py``). When there are none, there is nothing to send and the host
fetches the commit from the upstream. A checkout of the public repository has the public
repository and ``main`` as its upstream, whatever its remote is called.

The bundle is written here, not by ``git bundle create``, so that a partial clone
(``clone --filter=blob:none``) can be shipped with lazy fetching off, as
``git_command_env`` keeps it. :func:`build` writes the v2 bundle header (``# v2 git
bundle``, one ``-<oid>`` line per boundary commit, ``<oid> HEAD``) and packs ``pack-objects
--revs --missing=allow-promisor``. It packs a thin pack first, whose changed files are
deltas against their versions at the boundary, which the host has or fetches from the
public repository while it indexes the pack (``fetch --fix-thin`` in a partial clone). When
the checkout lacks one of those versions, the thin pack fails and :func:`build` packs a
whole pack instead, which carries each changed file whole.
A blob a partial clone lacks is left out only when every promisor remote of the checkout
is its upstream, so the host, itself a partial clone of it, fetches that blob on
checkout; otherwise the call is refused at once (``partial_clone_missing``) with the
command that fetches what is missing.

The checkout is named by the app; every git call runs the trusted ``git``
(``platform_compat.trusted_git_bin``) with ``git_command_env()`` through the sandbox
chokepoint (``sandboxed_spawn_argv``), and the bundle is read from git's stdout with a
cap, so no staged file can be swapped and no oversized pack fills memory.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
import threading
import time
from typing import Any, NamedTuple, Optional

from kiro_crew import platform_compat
from kiro_crew.cloud import host_pod_upstream as hpu
from kiro_crew.platform.update_governance import git_command_env, repo_exec_config_reason

#: The most bytes a bundle may have. The receiver on the host reads it in one stream.
MAX_BUNDLE_BYTES = 64 * 1024 * 1024
#: Seconds all the git calls of one :func:`build` may take together, so ``up`` answers
#: quickly even when a checkout is large or a git call hangs.
BUILD_SECS = 60
#: The most commits sent before that one bundle is cut against.
MAX_SENT_BASES = 8
#: The most boundary commits whose files are checked as delta bases.
_MAX_CHECKED_BOUNDARY = 32
#: The most of a build's :data:`BUILD_SECS` the presence probe may spend.
_PROBE_SECS = BUILD_SECS // 3
#: The most output a listing call may return.
_LISTING_BYTES = 16 << 20
#: Bounds on what ``fetch_bases`` fetches into the checkout for one up.
MAX_FILL_OBJECTS = 20000
MAX_FILL_BYTES = 512 * 1024 * 1024
FILL_SECS = 180

#: The public repository's path on GitHub, as a remote URL may spell it.
_PUBLIC_PATH = "kirodotdev/kirocrew"
_REMOTE_URL_RE = re.compile(
    r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)([^/]+/[^/]+?)(?:\.git)?/?\Z",
    re.IGNORECASE,
)
_REMOTE_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}\Z")
#: An object id as ``fill`` carries it: SHA-1 (40) or SHA-256 (64) lowercase hex.
_OID_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


class BundleRefused(Exception):
    """The checkout cannot be shipped; :attr:`code` says why. Nothing was sent."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class ProbeIncomplete(BundleRefused):
    """:func:`missing_bases` could not read everything it needs, so it names nothing absent."""

    def __init__(self, detail: str) -> None:
        super().__init__("probe_incomplete", detail)


class Bundle(NamedTuple):
    """What travels to the host.

    ``mode`` is ``bundle`` (``data`` holds it), ``github`` (public ``main`` has the
    commit) or ``present`` (the host already holds it, from a commit sent before). For a
    bundle, ``pack`` is ``thin`` or ``whole``, ``bases`` the sent commits it was cut
    against, ``missing_bases`` how many delta bases the checkout lacked, and ``note`` the
    sentence that says why a bundle went whole.
    """

    mode: str
    data: bytes
    sha256: str
    pack: str = ""
    bases: tuple = ()
    missing_bases: int = 0
    note: str = ""
    #: The repository and branch the host fetches the rest from (:func:`upstream`).
    upstream_url: str = ""
    branch: str = ""
    #: For a bundle cut against no sent commit: the commit's own first-parent ancestors the
    #: upstream lacks (at most 8, newest first), which the host may keep from a send the
    #: gateway's list does not name. ``start`` names any of them it keeps.
    asks: tuple = ()
    #: The parts of the note's fill command as data (:func:`checked_fill`), or ``None`` when
    #: the note carries no command. Every value came from this gateway's own git reads.
    fill: Optional[dict] = None
    #: Why the bundle cannot be sent (``bundle_too_large``'s detail), with ``data`` empty:
    #: the caller first asks the host whether it keeps the commit or a better base.
    too_large: str = ""
    #: Whether this build ran ``fetch_bases``'s fetch: one ``up`` fetches at most once.
    fill_ran: bool = False


def is_public_remote(url: str) -> bool:
    """Whether a remote *url* names the public Kiro Crew repository on GitHub."""
    match = _REMOTE_URL_RE.match(url.strip())
    return match is not None and match.group(1).lower() == _PUBLIC_PATH


def _feed(pipe: Any, data: bytes) -> None:
    try:
        pipe.write(data)
        pipe.close()
    except (OSError, ValueError):
        pass


#: The most bytes of a git call's stderr :func:`_git` keeps: the newest ones.
_ERR_TAIL = 8192


def _drain(pipe: Any, tail: bytearray) -> None:
    """Read *pipe* to its end, keeping its last :data:`_ERR_TAIL` bytes in *tail*, then close it.

    The close is this thread's: a buffered stream's ``close`` waits on the read it is in, so
    a caller closing it would wait as long as any process still holds its write end.
    """
    try:
        for chunk in iter(lambda: pipe.read1(1 << 16), b""):
            tail.extend(chunk)
            del tail[:-_ERR_TAIL]
    except (OSError, ValueError):
        pass
    finally:
        try:
            pipe.close()
        except (OSError, ValueError):
            pass


def _kept_lines(pipe: Any, keep: bytes, limit: int) -> bytes:
    """The lines of *pipe* that start with *keep*, read to its end; at most *limit* bytes.

    Every other line is read and dropped, so a listing that names many lines and keeps few
    (``rev-list --boundary``) is bounded by what it keeps, not by what it prints.
    """
    kept = bytearray()
    partial = b""
    for chunk in iter(lambda: pipe.read1(1 << 16), b""):
        lines = (partial + chunk).split(b"\n")
        partial = lines.pop()
        kept.extend(b"".join(line + b"\n" for line in lines if line.startswith(keep)))
        # A line as long as the cap is over it, kept or not: nothing else would bound it.
        if len(kept) >= limit or len(partial) >= limit:
            return bytes((kept + partial)[:limit])
    if partial.startswith(keep):
        kept.extend(partial)
    return bytes(kept[:limit])


def _git(
    checkout: str,
    *args: str,
    limit: int = 1 << 20,
    stdin: bytes = b"",
    deadline: Optional[float] = None,
    budget: float = BUILD_SECS,
    transport: bool = False,
    keep: bytes = b"",
    wrap: tuple = (),
) -> tuple[int, bytes, bytes]:
    """Run one git call in *checkout*; return ``(code, stdout, stderr)``, stdout capped.

    Stderr is read alongside stdout, and only its last 8 KiB are kept. A stdout longer
    than *limit* stops the call and comes back as *limit* + 1 bytes; with *keep*, stdout is
    only its lines that start with it (:func:`_kept_lines`), and the cap counts those
    alone. A call still running at *deadline* (``time.monotonic``) is refused as past *budget*
    seconds. Either stop kills the call's whole session, so a sandbox launcher's forked
    git dies with it and both pipes close. A partial clone's git never fetches an object
    it lacks from a promisor remote (``GIT_NO_LAZY_FETCH``), and unless *transport* is
    set no transport may start at all (``GIT_ALLOW_PROTOCOL`` empty), which also holds on
    a git too old to read ``GIT_NO_LAZY_FETCH``: reading a checkout contacts no remote,
    an object it lacks reads as missing, and the one fetch is :func:`fill_missing`'s,
    from the checked upstream. *wrap* is an argv that execs git as its last words (the
    fill's file-size limit, :func:`_size_limit`).
    """
    from kiro_crew.bounded_read import bounded_read
    from kiro_crew.sandbox import sandboxed_spawn_argv
    from kiro_crew.sandbox_rlimit import popen_limited

    left = (deadline - time.monotonic()) if deadline is not None else float(BUILD_SECS)
    end = time.monotonic() + left
    if left <= 0:
        raise BundleRefused("git_failed", f"git did not finish within {budget} seconds")
    git = platform_compat.trusted_git_bin()
    if not git:
        raise BundleRefused("git_unavailable", "no trusted git on this computer")
    try:
        argv, env, cleanup = sandboxed_spawn_argv(
            [*wrap, git, *args], "standard", env=git_command_env()
        )
    except RuntimeError as exc:
        raise BundleRefused("git_unavailable", f"the sandbox could not start git ({exc})") from None
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_NO_LAZY_FETCH"] = "1"
    if not transport:
        env["GIT_ALLOW_PROTOCOL"] = ""
    try:
        proc = popen_limited(  # noqa: S603 - fixed argv, sandbox-wrapped
            argv,
            cwd=checkout,
            env=env,
            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        expired = threading.Event()

        def _expire() -> None:
            expired.set()
            platform_compat.kill_popen_tree(proc)

        # The timer runs to *end*, not for *left*: the env and the sandbox above took part of it.
        timer = threading.Timer(max(0.0, end - time.monotonic()), _expire)
        timer.daemon = True
        drained = False
        try:
            timer.start()
            assert proc.stdout is not None and proc.stderr is not None
            if stdin:
                # Written from a thread: a reply larger than the pipe holds (cat-file over
                # many ids) would otherwise block both sides until the deadline.
                threading.Thread(target=_feed, args=(proc.stdin, stdin), daemon=True).start()
            # Drained from a thread too, keeping its last 8 KiB: a git that writes more
            # than a pipe holds to stderr while stdout is open would otherwise stall.
            tail = bytearray()
            drain = threading.Thread(target=_drain, args=(proc.stderr, tail), daemon=True)
            drain.start()
            drained = True
            if keep:
                out = _kept_lines(proc.stdout, keep, limit + 1)
            else:
                out = bounded_read(proc.stdout, limit + 1)
            if len(out) > limit:
                platform_compat.kill_popen_tree(proc)
            proc.wait()
            # Git has ended: the timer, which runs to the very deadline the join below is bound
            # by, would otherwise call a finished git expired.
            timer.cancel()
            # Within the deadline: a process git left behind (a shared ssh connection) may hold stderr.
            drain.join(max(0.0, min(5.0, end - time.monotonic())))
            err = bytes(tail)
        finally:
            timer.cancel()
            if proc.returncode is None:
                # Something above raised (a timer or a thread that could not start): the
                # child is not left running behind the refusal.
                platform_compat.kill_popen_tree(proc)
                try:
                    proc.wait()
                except ChildProcessError:
                    pass
            # Stderr is the drain's to close (:func:`_drain`), never this thread's.
            for pipe in (proc.stdin, proc.stdout, None if drained else proc.stderr):
                if pipe is not None:
                    pipe.close()
        if expired.is_set():
            raise BundleRefused("git_failed", f"git did not finish within {budget} seconds")
        return proc.returncode, out, err
    except (OSError, RuntimeError) as exc:
        reason = getattr(exc, "strerror", None) or exc
        raise BundleRefused("git_failed", f"git could not run ({reason})") from None
    finally:
        if cleanup:
            try:
                os.unlink(cleanup)
            except OSError:
                pass


def _raw(
    checkout: str,
    *args: str,
    deadline: Optional[float] = None,
    limit: int = 1 << 20,
    keep: bytes = b"",
) -> bytes:
    """The stdout of one git call as git wrote it; refused when it fails or is over *limit*."""
    code, out, err = _git(checkout, *args, deadline=deadline, limit=limit, keep=keep)
    if len(out) > limit:
        raise BundleRefused("git_failed", "git's output is over the listing cap")
    if code != 0:
        raise BundleRefused("git_failed", err.decode("utf-8", "replace").strip()[-300:])
    return out


def _text(
    checkout: str,
    *args: str,
    deadline: Optional[float] = None,
    limit: int = 1 << 20,
    keep: bytes = b"",
) -> str:
    """The stripped stdout of one git call; refused when it fails or is over *limit* bytes."""
    out = _raw(checkout, *args, deadline=deadline, limit=limit, keep=keep)
    return out.decode("utf-8", "replace").strip()


def _config(
    checkout: str, pattern: str, deadline: Optional[float], *, as_bool: bool = False
) -> list[tuple[str, Optional[str]]]:
    """``(key, value)`` of each config entry whose key matches *pattern*; ``None`` if valueless.

    Read with ``-z``, so a value may hold a newline and a valueless key is told from an
    empty one. *as_bool* has git read each value as it reads a boolean (``true`` or
    ``false``; a valueless key is ``true``). Empty when git finds nothing (exit 1);
    refused, never read as complete, when the output is over the cap or git fails another way.
    """
    args = ("config", "-z", *(("--bool",) if as_bool else ()), "--get-regexp", pattern)
    code, out, err = _git(checkout, *args, deadline=deadline)
    if len(out) > 1 << 20:
        raise BundleRefused("git_failed", "git's output is over the listing cap")
    if code == 1:
        return []
    if code != 0:
        raise BundleRefused("git_failed", err.decode("utf-8", "replace").strip()[-300:])
    entries: list[tuple[str, Optional[str]]] = []
    for item in out.decode("utf-8", "replace").split("\0")[:-1]:
        key, sep, value = item.partition("\n")
        entries.append((key, value if sep else None))
    return entries


def check_checkout(checkout: str, commit: str, deadline: Optional[float] = None) -> str:
    """Refuse unless *checkout* is a git top-level whose ``HEAD`` is *commit*; return its branch.

    The branch is the one ``HEAD`` names, ``""`` when it is detached, and *commit* is that
    branch's tip too: ``HEAD`` may switch between two reads, so the upstream read for this
    branch (:func:`upstream`) is the upstream of a branch *commit* is on.
    """
    from kiro_crew.git_worktree_scope import git_path_output

    if not os.path.isdir(checkout):
        raise BundleRefused("checkout_not_git", "the checkout is not a directory")
    # As git wrote it, less only its line end: a folder name may end in a space or hold a
    # byte that is not UTF-8, and a stripped or replaced name is another folder.
    top = git_path_output(
        os.fsdecode(_raw(checkout, "rev-parse", "--show-toplevel", deadline=deadline))
    )
    if os.path.realpath(top) != os.path.realpath(checkout):
        raise BundleRefused("checkout_not_git", "the path is not the top of a git checkout")
    branch = _head_branch(checkout, deadline)
    head = _text(checkout, "rev-parse", "--verify", "HEAD^{commit}", deadline=deadline)
    if head != commit:
        raise BundleRefused("commit_mismatch", "the checkout's HEAD is not that commit")
    if branch:
        tip = _text(
            checkout, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}", deadline=deadline
        )
        if tip != commit:
            raise BundleRefused("commit_mismatch", "the checkout's branch moved during the check")
    return branch


def _remote_urls(checkout: str, deadline: Optional[float] = None) -> dict[str, str]:
    """``{remote name: url}`` of *checkout*'s remotes with a name of the plain charset.

    The URL is the one ``git fetch`` uses: the remote's first ``url`` with the checkout's
    ``url.<base>.insteadOf`` rewrites applied, as ``git remote get-url`` prints it.
    """
    from kiro_crew.git_worktree_scope import git_path_output

    names: list[str] = []
    for key, _url in _config(checkout, r"^remote\..*\.url$", deadline):
        name = key[len("remote.") : -len(".url")]
        # A leading "-" would read as an option of `git remote get-url`.
        if _REMOTE_NAME_RE.match(name) and not name.startswith("-") and name not in names:
            names.append(name)
    urls: dict[str, str] = {}
    for name in names:
        code, out, _err = _git(checkout, "remote", "get-url", name, deadline=deadline)
        if len(out) > 1 << 20:
            raise BundleRefused("git_failed", "git's output is over the listing cap")
        # Whole, less git's one line end: a space or a line inside the URL stays in it, so
        # the URL checked and sent is the one the checkout's own fetch uses.
        url = git_path_output(out.decode("utf-8", "replace")) if code == 0 else ""
        if url:
            urls[name] = url
    return urls


def promisor_remotes(checkout: str, deadline: Optional[float] = None) -> list[str]:
    """The remotes *checkout* lazily fetches from: empty unless it is a partial clone.

    Each one git reads as such: the remote ``extensions.partialclone`` (or the older
    ``core.partialclone``) names, each remote with ``remote.<name>.promisor`` true as git
    reads a boolean (a valueless key included), and each with a
    ``remote.<name>.partialclonefilter``.
    """
    names: list[str] = []
    for key, value in _config(checkout, r"^remote\..*\.promisor$", deadline, as_bool=True):
        if value == "true":
            names.append(key[len("remote.") : -len(".promisor")])
    pattern = r"^(extensions\.partialclone|core\.partialclone|remote\..*\.partialclonefilter)$"
    for key, value in _config(checkout, pattern, deadline):
        # git prints the section and variable names lower-case and a remote's name (the
        # subsection) as written.
        if key in ("extensions.partialclone", "core.partialclone"):
            if value:
                names.append(value)
        else:
            names.append(key[len("remote.") : -len(".partialclonefilter")])
    return sorted(set(names))


def _has_ref(checkout: str, ref: str, deadline: Optional[float]) -> bool:
    code, _out, _err = _git(checkout, "rev-parse", "--verify", "--quiet", ref, deadline=deadline)
    return code == 0


def _default_branch(checkout: str, remote: str, deadline: Optional[float]) -> str:
    """*remote*'s default branch as the checkout knows it, or ``""``.

    ``refs/remotes/<remote>/HEAD`` (what a clone records), else ``main``, else the older default name,
    each only when the checkout has fetched it.
    """
    code, out, _err = _git(
        checkout, "symbolic-ref", "--quiet", f"refs/remotes/{remote}/HEAD", deadline=deadline
    )
    prefix = f"refs/remotes/{remote}/"
    named = out.decode("utf-8", "replace").strip() if code == 0 else ""
    candidates = [named[len(prefix) :]] if named.startswith(prefix) else []
    for branch in (*candidates, "main", "master"):  # wokeignore:rule=master
        if hpu.branch_allowed(branch) and _has_ref(checkout, prefix + branch, deadline):
            return branch
    return ""


def _head_branch(checkout: str, deadline: Optional[float]) -> str:
    """The branch ``HEAD`` names, ``refs/heads/`` left off, or ``""`` when it names none.

    Read whole, never ``--short``, which spells a branch ``heads/<name>`` when a tag has
    the same name.
    """
    code, out, _err = _git(checkout, "symbolic-ref", "--quiet", "HEAD", deadline=deadline)
    ref = out.decode("utf-8", "replace").strip() if code == 0 else ""
    return ref[len("refs/heads/") :] if ref.startswith("refs/heads/") else ""


def _tracked_remote(checkout: str, branch: str, deadline: Optional[float]) -> str:
    """The remote *branch* tracks (``branch.<name>.remote``), or ``""``."""
    if not branch:
        return ""
    code, out, _err = _git(
        checkout, "config", "--get", f"branch.{branch}.remote", deadline=deadline
    )
    return out.decode("utf-8", "replace").strip() if code == 0 else ""


def upstream(
    checkout: str, deadline: Optional[float] = None, *, branch: Optional[str] = None
) -> hpu.Upstream:
    """The remote *checkout* tracks, its URL and its default branch; refused when none fits.

    The one place that decides the upstream. A remote that names the public repository
    (:func:`is_public_remote`) with a fetched ``main`` wins, as the canonical
    ``ec2.PUBLIC_REPO_URL`` and ``main``. Otherwise, in order, the remote the current branch
    tracks, ``origin``, then the others by name: the first whose URL is allowed
    (:func:`host_pod_upstream.allowed`) and whose default branch is fetched. The URL comes
    from the checkout's config alone; it is never shown whole. *branch* is the current
    branch as :func:`check_checkout` returned it; it is read from ``HEAD`` when not given.
    """
    from kiro_crew.cloud import ec2

    urls = _remote_urls(checkout, deadline)
    for name, url in urls.items():
        if is_public_remote(url) and _has_ref(checkout, f"refs/remotes/{name}/main", deadline):
            return hpu.Upstream(name, ec2.PUBLIC_REPO_URL, "main")
    if branch is None:
        branch = _head_branch(checkout, deadline)
    order = [_tracked_remote(checkout, branch, deadline), "origin", *sorted(urls)]
    refused = ""
    for name in dict.fromkeys(n for n in order if n in urls):
        url = urls[name]
        if not hpu.allowed(url):
            refused = refused or name
            continue
        branch = _default_branch(checkout, name, deadline)
        if branch:
            return hpu.Upstream(name, url, branch)
    if refused:
        raise BundleRefused(
            hpu.UPSTREAM_NOT_ALLOWED,
            f"the URL of the checkout's remote {refused!r} is not one a host may fetch from: "
            "use https://host/path with no user or token, ssh://[user@]host/path or "
            "user@host:path",
        )
    raise BundleRefused(
        "no_public_base",
        "the checkout has no upstream remote with a fetched default branch "
        "(https://host/path, ssh://[user@]host/path or user@host:path)",
    )


def public_main(checkout: str, deadline: Optional[float] = None) -> str:
    """The checkout's ``refs/remotes/<upstream>/<branch>``, or a refusal when it has none."""
    return upstream(checkout, deadline).ref


def _is_upstream(url: str, up: hpu.Upstream) -> bool:
    """Whether a remote *url* is the repository *up* names (any spelling of the public one)."""
    from kiro_crew.cloud import ec2

    if up.url == ec2.PUBLIC_REPO_URL:
        return is_public_remote(url)
    return url.strip() == up.url


def _each_remote(repo: str, listing: str, remotes: list, fetch: str) -> str:
    """A loop that hands the ids *listing* still prints to ``git <fetch> --stdin`` from
    each of *remotes* in turn, and stops once it prints none.

    So a remote that lacks some leaves them to the next, and an empty list never reaches
    a fetch, which given no id on its input fetches the remote's configured branches.
    """
    names = " ".join(shlex.quote(r) for r in remotes) or "origin"
    return (
        f'for r in {names}; do ids=$({listing}); [ -n "$ids" ] || break;'
        f' printf \'%s\\n\' "$ids" | git -C {repo} {fetch} --stdin "$r"; done'
    )


def _missing_refusal(
    checkout: str, names: tuple, sent: tuple, missing: list[str], promisors: list[str]
) -> BundleRefused:
    """``partial_clone_missing`` with the one command that fetches every missing object.

    The command lists the objects itself (``rev-list --missing=print`` of ``HEAD``, which
    :func:`check_checkout` pinned to the commit, against the upstream *names* and the
    *sent* commits the bundle is cut against) and asks each promisor remote in turn for
    what is still missing. It holds no whole object id, so the redactor that runs over the
    detail leaves it whole: a commit is named by its first 16 digits.
    """
    repo = shlex.quote(os.path.realpath(checkout))
    since = " ".join([*(shlex.quote(n) for n in names), *(c[:16] for c in sent)])
    listing = (
        f"git -C {repo} rev-list --objects --missing=print HEAD --not {since} | sed -n 's/^?//p'"
    )
    command = _each_remote(repo, listing, promisors, "fetch --no-tags --no-prune --no-prune-tags")
    base = names[0] if names else "the root"
    return BundleRefused(
        "partial_clone_missing",
        f"the checkout is a partial clone and lacks {len(missing)} object(s) its commits "
        f"since {base} need, and the remote it fetches them from is not the checkout's "
        f"upstream. Fetch them once with this command, run in that clone, then try "
        f"again: {command}",
    )


def _pack(
    checkout: str, commit: str, excluded: tuple, deadline: float, *, thin: bool
) -> tuple[int, bytes, bytes]:
    """``pack-objects`` of ``<commit> --not <excluded>``; *thin* deltas against the boundary."""
    revs = f"{commit}\n--not\n" + "".join(f"{ref}\n" for ref in excluded)
    return _git(
        checkout,
        "pack-objects",
        "--stdout",
        "--revs",
        "--delta-base-offset",
        "--missing=allow-promisor",
        *(["--thin"] if thin else []),
        "-q",
        stdin=revs.encode("ascii"),
        limit=MAX_BUNDLE_BYTES,
        deadline=deadline,
    )


def _sent_here(checkout: str, sent: tuple, deadline: float) -> tuple:
    """The commits of *sent* this checkout has, newest last, at most :data:`MAX_SENT_BASES`."""
    found = []
    for oid in [c for c in sent if isinstance(c, str) and _COMMIT_RE.match(c)][-MAX_SENT_BASES:]:
        code, _out, _err = _git(
            checkout, "rev-parse", "--verify", "--quiet", f"{oid}^{{commit}}", deadline=deadline
        )
        if code == 0 and oid not in found:
            found.append(oid)
    return tuple(found)


class MissingBase(NamedTuple):
    """A file version a thin pack would delta against, absent from a partial clone."""

    oid: str
    path: str
    #: The size of the same file at the commit being sent, the estimate of this one's.
    current_size: int
    #: False when that size was not read (that version is absent too, or the probe did not
    #: settle it), so ``current_size`` estimates nothing.
    size_read: bool = True
    #: False when the probe settled nothing for this version (it ran out of time, or git's
    #: reply stopped short), so it may be present: the pack still goes whole and a fill
    #: still fetches it, but it is never counted as absent.
    checked: bool = True


def _present_sizes(checkout: str, oids: list, deadline: float) -> tuple[dict[str, int], set]:
    """The size of each object of *oids* that *checkout* holds, and the ones not checked.

    A git too old to read ``GIT_NO_LAZY_FETCH`` (before 2.45, such as the one macOS ships)
    tries to fetch the first absent object, is refused any transport, and exits with no
    line for it or anything after, naming that object on stderr. So that object is absent,
    and the probe resumes after it. Each resume settles at least one object, so a current
    git, which answers every object, runs one call. The resumes stop at :data:`_PROBE_SECS`
    or the *deadline*, whichever comes first, so the pack keeps its time; what is still
    pending then is returned as not checked. A reply cut by the output cap names nothing
    past its last whole line, so the probe resumes at the first object it did not answer.
    Any other short reply, or a cut one with no whole line, settles nothing more, so the
    rest is returned as not checked.
    """
    end = min(deadline, time.monotonic() + _PROBE_SECS)
    pending = list(dict.fromkeys(oids))
    sizes: dict[str, int] = {}
    while pending and time.monotonic() < end:
        try:
            code, out, err = _git(
                checkout,
                "cat-file",
                "--batch-check=%(objectname) %(objectsize)",
                stdin="".join(f"{oid}\n" for oid in pending).encode("ascii"),
                limit=_LISTING_BYTES,
                deadline=end,
            )
        except BundleRefused:
            if time.monotonic() < end:
                raise
            break
        # A line cut off by the output cap is no answer.
        lines = out.decode("ascii", "replace").split("\n")[:-1]
        for line in lines:
            oid, _, rest = line.partition(" ")
            if rest.isdigit():
                sizes[oid] = int(rest)
        answered = len(lines)
        pending = pending[answered:]
        if not pending:
            break
        if len(out) > _LISTING_BYTES:
            if not answered:
                break
        elif code != 0 and pending[0].encode("ascii") in err:
            # The id, not git's message, which follows the locale.
            pending = pending[1:]
        else:
            break
    return sizes, set(pending)


def _probe_listing(checkout: str, deadline: float, *args: str, stdin: bytes = b"") -> str:
    """The whole stdout of one probe call, or :class:`ProbeIncomplete` when there is none."""
    try:
        code, out, err = _git(checkout, *args, stdin=stdin, limit=_LISTING_BYTES, deadline=deadline)
    except BundleRefused as exc:
        raise ProbeIncomplete(exc.detail or exc.code) from None
    if len(out) > _LISTING_BYTES:
        raise ProbeIncomplete(f"git {args[0]}'s output is over the listing cap")
    if code != 0:
        raise ProbeIncomplete(
            err.decode("utf-8", "replace").strip()[-200:] or f"git {args[0]} failed"
        )
    return out.decode("utf-8", "replace")


def missing_bases(checkout: str, boundary: list, commit: str, deadline: float) -> list:
    """Each :class:`MissingBase` of the commits from *boundary* to *commit*.

    A thin pack deltas each file version it carries against that file at the boundary.
    So the versions asked for are each boundary commit's file at a path some commit of
    the range writes a new version to (``diff-tree`` of every commit against its parents,
    a version a later commit deletes included, a change of mode alone excluded). In a
    partial clone those versions are often absent, and with lazy fetching off the pack
    then fails. Only commits, trees and the sizes of present objects are read, so this
    costs no blob. A listing that fails, is cut by its cap or runs past the *deadline*
    raises :class:`ProbeIncomplete`, never an empty answer.
    """
    if len(boundary) > _MAX_CHECKED_BOUNDARY:
        raise ProbeIncomplete(f"the range has more than {_MAX_CHECKED_BOUNDARY} boundary commits")
    commits = _probe_listing(checkout, deadline, "rev-list", commit, "--not", *boundary)
    changes = _probe_listing(
        checkout,
        deadline,
        "diff-tree",
        "--stdin",
        "-r",
        "-m",
        "-z",
        "--no-renames",
        "--no-commit-id",
        stdin=commits.encode("ascii", "replace"),
    )
    written: dict[str, str] = {}
    fields = iter(changes.split("\0"))
    for meta in fields:
        if not meta.startswith(":"):
            continue
        path, parts = next(fields, ""), meta.split()
        # A new version at *path* (nonzero, not the parent's): a deletion writes none.
        if len(parts) >= 4 and set(parts[3]) != {"0"} and parts[2] != parts[3]:
            written[path] = parts[3]
    seen: dict[str, tuple[str, str]] = {}
    for edge in boundary if written else []:
        tree = _probe_listing(checkout, deadline, "ls-tree", "-r", "-z", edge)
        for entry in tree.split("\0"):
            meta, _, path = entry.partition("\t")
            parts = meta.split()
            if len(parts) == 3 and parts[0].startswith("10") and path in written:
                seen.setdefault(parts[2], (path, written[path]))
    if not seen:
        return []
    probe = [new for _path, new in seen.values() if set(new) != {"0"}] + list(seen)
    sizes, unchecked = _present_sizes(checkout, probe, deadline)
    return [
        MissingBase(
            oid,
            path,
            sizes.get(new, 0),
            new in sizes,
            oid not in unchecked,
        )
        for oid, (path, new) in seen.items()
        if oid not in sizes
    ]


def _fill_listing(checkout: str, boundary: list, commit: str) -> str:
    """The shell pipeline that prints each :func:`missing_bases` version the clone lacks.

    It lists the earlier versions the same way (the paths each commit since *boundary*
    writes a new version to, then each boundary commit's file at those paths) and keeps
    the ones the clone lacks (``cat-file --batch-check`` with lazy fetching off, so the
    listing itself fetches nothing).
    """
    repo = shlex.quote(checkout)
    git = f"git -C {repo} -c core.quotePath=false"
    edges = " ".join(boundary)
    return (
        f"{{ {git} rev-list {commit} --not {edges}"
        f" | {git} diff-tree --stdin -r -m --no-renames --no-commit-id"
        " | awk -F'\\t' '{split($1, m, \" \"); if (m[4] !~ /^0+$/ && m[3] != m[4]) print \"P \" $2}';"
        f' for b in {edges}; do {git} ls-tree -r "$b"; done | sed "s/^/T /"; }}'
        " | awk '/^P /{p[substr($0, 3)] = 1; next}"
        ' {s = substr($0, 3); t = index(s, "\\t"); split(substr(s, 1, t - 1), m, " ");'
        " if (m[1] ~ /^10/ && (substr(s, t + 1) in p)) print m[3]}' | sort -u"
        f" | GIT_NO_LAZY_FETCH=1 git -C {repo} cat-file --batch-check='%(objectname)'"
        " | awk '$2 == \"missing\" {print $1}'"
    )


def fill_command(checkout: str, boundary: list, commit: str, remotes: Any) -> str:
    """One shell command that fetches every :func:`missing_bases` version, whatever the count.

    It hands what :func:`_fill_listing` prints to ``git fetch --stdin`` from each of
    *remotes* (a name or a list) in turn while any is still missing, the way git itself
    fills a partial clone; with none missing it fetches nothing.
    """
    return _each_remote(
        shlex.quote(checkout),
        _fill_listing(checkout, boundary, commit),
        [remotes] if isinstance(remotes, str) else list(remotes),
        "-c fetch.negotiationAlgorithm=noop fetch --no-tags --no-prune --no-prune-tags"
        " --no-write-fetch-head --recurse-submodules=no --filter=blob:none",
    )


def _remote_name(value: Any) -> bool:
    return isinstance(value, str) and bool(_REMOTE_NAME_RE.match(value)) and value[0] != "-"


def checked_fill(value: Any) -> Optional[dict]:
    """*value* as ``{"checkout", "head", "boundary", "remote", "remotes"}``, or ``None``
    when any part fails.

    ``head`` and each ``boundary`` entry are 40 or 64 lowercase hex characters; ``remote``
    a remote name of the plain charset (``_REMOTE_NAME_RE``, not led by ``-``, which git
    never names a remote and a command would read as an option), and ``remotes`` every
    remote the command asks in turn, ``remote`` first (``[remote]`` when absent);
    ``checkout`` an absolute path with no control character. One bad part drops the whole
    value.
    """
    if not isinstance(value, dict):
        return None
    checkout, head = value.get("checkout"), value.get("head")
    boundary, remote = value.get("boundary"), value.get("remote")
    if not isinstance(checkout, str) or not os.path.isabs(checkout):
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in checkout):
        return None
    if not isinstance(head, str) or not _OID_RE.match(head):
        return None
    if not isinstance(boundary, (list, tuple)) or not boundary:
        return None
    if not all(isinstance(b, str) and _OID_RE.match(b) for b in boundary):
        return None
    if not _remote_name(remote):
        return None
    remotes = value.get("remotes", [remote])
    if not isinstance(remotes, (list, tuple)) or not remotes or remotes[0] != remote:
        return None
    if not all(_remote_name(r) for r in remotes):
        return None
    return {
        "checkout": checkout,
        "head": head,
        "boundary": list(boundary),
        "remote": remote,
        "remotes": list(remotes),
    }


def _whole_note(missing: list, command: str, size: int) -> str:
    # The paths and the estimate describe what was found absent, when any was.
    named = [m for m in missing if m.checked] or missing
    paths = ", ".join(sorted({m.path for m in named if m.path})[:3])
    lacking = sum(m.checked for m in missing)
    unchecked = len(missing) - lacking
    found = (
        f"lacks {lacking} earlier file version(s) a thin bundle deltas against (such as {paths})"
    )
    if unchecked and lacking:
        found += f", and {unchecked} more could not be checked"
    elif unchecked:
        found = (
            f"could not check {unchecked} earlier file version(s) a thin bundle deltas against "
            f"(such as {paths})"
        )
    head = f"sent whole ({size} bytes): this partial clone {found}."
    tail = f"run this in that same clone (it names that clone's HEAD): {command}"
    sized = all(m.size_read for m in missing)
    if not lacking:
        # Nothing was found absent, so a fetch promises no thin bundle and fetch_bases (which
        # may just have run) is not offered again; the command still settles a probe that
        # keeps running out of time.
        return (
            f"{head} None was found absent, so the next bundle checks them again; to fetch "
            f"any that are absent now, {tail}"
        )
    if not sized:
        # fetch_bases refuses a fill no size bounds, so only the command is offered.
        return f"{head} Fetching them once makes the next one thin; {tail}"
    about = _mib(sum(m.current_size for m in named))
    if unchecked:
        # fetch_bases asks for the unchecked ones too, so its transfer may be larger.
        counted = _mib(sum(m.current_size for m in missing))
        about += f" ({counted} counting the {unchecked} that could not be checked)"
    return (
        f"{head} Fetching them once, about {about} before compression, makes the "
        f"next one thin; pass fetch_bases=True to up to let it fetch them, or {tail}"
    )


def _mib(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MiB"


def _probe_run(deadline: float) -> Any:
    """A ``subprocess.run``-shaped runner for the governance config probe of a fill.

    Each git it starts runs through :func:`_git` (the sandbox chokepoint, no transport,
    the listing cap) and ends by *deadline*; one past it raises ``TimeoutExpired`` and one
    that cannot start ``OSError``, which the probe reads as unreadable and so refuses.
    """

    def run(argv: list, *, cwd: str, timeout: float, input: Any = None, **_kw: Any) -> Any:
        try:
            code, out, err = _git(
                cwd,
                *argv[1:],
                stdin=input or b"",
                limit=_LISTING_BYTES,
                deadline=min(deadline, time.monotonic() + timeout),
                budget=FILL_SECS,
            )
        except BundleRefused as exc:
            if exc.detail.startswith("git did not finish"):
                raise subprocess.TimeoutExpired(argv, timeout) from None
            raise OSError(exc.detail or exc.code) from None
        return subprocess.CompletedProcess(argv, code or int(len(out) > _LISTING_BYTES), out, err)

    return run


def _size_limit(limit: int) -> tuple:
    """An argv prefix that runs a command with no file it writes over *limit* bytes, or ``()``.

    The trusted ``sh`` sets it with ``ulimit -f``, and the kernel refuses a write past it, so
    the bound holds for the command and every child it starts (``git fetch``'s
    ``index-pack``). Its block is not the same in every ``sh``: 512 bytes in POSIX, but 1024
    in the bash 3.2 that is macOS's ``sh``, which doubled the cap there
    (:data:`_SIZE_LIMIT_SH`). There is none where no trusted ``sh`` is.
    """
    sh = platform_compat.trusted_system_bin("sh") if os.name == "posix" else None
    if not sh:
        return ()
    return (sh, "-c", _SIZE_LIMIT_SH, "sh", str(limit))


#: Sets the file size limit to ``$1`` bytes, then execs the rest; exit 125 when it cannot.
#: ``ulimit -f`` counts 1024-byte blocks in a bash before 4.0, and in a later bash out of
#: POSIX mode, which is set here; dash, ksh, and zsh count 512-byte blocks.
_SIZE_LIMIT_SH = """\
block=512
case "${BASH_VERSION-}" in
'') ;;
[123].*) block=1024 ;;
*) set -o posix || exit 125 ;;
esac
ulimit -f "$(($1 / block))" || exit 125
shift
exec "$@"
"""


def fill_missing(checkout: str, missing: list, url: str) -> str:
    """Fetch *missing* from the upstream at *url*; ``""`` or why it did not.

    Read-only against that repository: only the listed objects are asked for, by id, from
    the URL the checkout's upstream remote names, with no ref written or pruned. Bounded by
    :data:`MAX_FILL_OBJECTS`, :data:`FILL_SECS`, and :data:`MAX_FILL_BYTES` twice: by the
    estimate from the current versions before it starts, and by what git receives, since
    the earlier versions it fetches can be far larger. git keeps everything it receives
    as one pack file (``fetch.unpackLimit=1``), and that file may not grow past the cap
    (:func:`_size_limit`), so a fetch over it fails and the bundle goes whole. Where no
    such limit can be set nothing is fetched.
    """
    if not hpu.allowed(url):
        # Never a URL off the upstream rules: git reads an argument that starts with `-`
        # as an option, whatever its place.
        return "not fetched: the remote's URL is not an upstream a pod may fetch from"
    unsized = sum(not m.size_read for m in missing)
    if unsized:
        return (
            f"not fetched: no size was read for {unsized} version(s), so nothing bounds the fetch"
        )
    estimate = sum(m.current_size for m in missing)
    if len(missing) > MAX_FILL_OBJECTS or estimate > MAX_FILL_BYTES:
        return (
            f"not fetched: {len(missing)} version(s), about {_mib(estimate)}, is over the "
            f"{MAX_FILL_OBJECTS} or {_mib(MAX_FILL_BYTES)} an up fetches"
        )
    limited = _size_limit(MAX_FILL_BYTES)
    if not limited:
        return "not fetched: this computer has no sh to bound what git downloads"
    end = time.monotonic() + FILL_SECS
    # The fetch runs in the checkout, where its own config still applies: a
    # `url.<x>.insteadOf` there moves the request below the URL argument, so the URL just
    # checked would not be the one contacted. Such a checkout (or one with any other
    # config the unattended update refuses) is not fetched from at all. The probe's git
    # runs as this module's does (:func:`_probe_run`), within the fill's own deadline.
    refused = repo_exec_config_reason(
        checkout, git=platform_compat.trusted_git_bin() or "", run=_probe_run(end)
    )
    if refused:
        return (
            f"not fetched: the checkout's git config is not one a pod fetch runs under ({refused})"
        )
    try:
        code, _out, err = _git(
            checkout,
            "-c",
            "fetch.negotiationAlgorithm=noop",
            # A checkout's `fetch.bundleURI` would download a bundle feed, and write its
            # refs, from a URL other than the one checked.
            "-c",
            "fetch.bundleURI=",
            # One pack whatever the count, the one file the size limit bounds (loose objects
            # would each be a file of their own), and no repack or maintenance after it.
            "-c",
            "fetch.unpackLimit=1",
            "-c",
            "gc.auto=0",
            "-c",
            "maintenance.auto=false",
            "fetch",
            "--no-tags",
            # A checkout's `fetch.prune` or `fetch.pruneTags` would delete its own refs.
            "--no-prune",
            "--no-prune-tags",
            "--no-write-fetch-head",
            "--recurse-submodules=no",
            "--quiet",
            "--stdin",
            "--",
            url,
            stdin="".join(f"{m.oid}\n" for m in missing).encode("ascii"),
            deadline=end,
            budget=FILL_SECS,
            transport=True,
            wrap=limited,
        )
    except BundleRefused as exc:
        # A fill that times out or cannot run leaves the bundle whole, as any failed fill.
        return f"not fetched: {exc.detail or exc.code}"
    if code != 0:
        reason = err.decode("utf-8", "replace").strip()[-200:] or "git failed"
        return f"not fetched: {reason} (a fetch stops past {_mib(MAX_FILL_BYTES)} received)"
    return ""


def _boundary(checkout: str, commit: str, excluded: tuple, since: str, deadline: float) -> list:
    """The boundary commits of ``<commit> --not <excluded>``; refused across a shallow cut.

    A shallow checkout's walk stops at its shallow commits as if they had no parent, so a
    range that reaches one would list no boundary for the parents it hides, and the host's
    fetch of the bundle would fail on them. A commit of the range with no parent is
    checked against its own object, which still names them (``cat-file commit``).
    """
    shallow = _text(checkout, "rev-parse", "--is-shallow-repository", deadline=deadline) == "true"
    # Only the boundary lines count against the listing cap. A shallow checkout's walk also
    # keeps the commits, to find those with no parent.
    edges = _text(
        checkout,
        "rev-list",
        "--boundary",
        "--parents",
        commit,
        "--not",
        *excluded,
        deadline=deadline,
        keep=b"" if shallow else b"-",
    )
    boundary, roots = [], []
    for line in edges.splitlines():
        ids = line.lstrip("-").split()
        if ids and line.startswith("-"):
            boundary.append(ids[0])
        elif len(ids) == 1:
            roots.append(ids[0])
    if not all(_COMMIT_RE.match(oid) for oid in (*boundary, *roots)):
        raise BundleRefused("git_failed", "git named a boundary that is not a commit id")
    for root in roots if shallow else []:
        raw = _text(checkout, "cat-file", "commit", root, deadline=deadline)
        if any(line.startswith("parent ") for line in raw.split("\n\n", 1)[0].splitlines()):
            raise BundleRefused(
                "shallow_checkout",
                f"the checkout is shallow and its commits since {since} reach its shallow "
                f"boundary at {root[:16]}, whose parents it lacks: deepen it (git fetch "
                "--deepen=<n>, or --unshallow) and try again",
            )
    return boundary


def _asks(checkout: str, commit: str, against: tuple, boundary: list, deadline: float) -> tuple:
    """The commit's first-parent ancestors outside *against*, newest first, for ``start``."""
    if not boundary or not _has_ref(checkout, f"{commit}^", deadline):
        return ()
    listing = _text(
        checkout,
        "rev-list",
        "--first-parent",
        "--max-count=%d" % MAX_SENT_BASES,
        f"{commit}^",
        "--not",
        *against,
        deadline=deadline,
    )
    return tuple(c for c in listing.split() if _COMMIT_RE.match(c))


def build(
    checkout: str,
    commit: str,
    *,
    sent: tuple = (),
    fetch_bases: bool = False,
    upstream_tip: str = "",
) -> Bundle:
    """The bundle that carries *commit* of *checkout* to a host. Blocking.

    *sent* are commits the caller checked the host still holds; the bundle leaves out
    what they reach and is cut thin against them. *fetch_bases* lets a partial clone that
    lacks the earlier versions a thin pack needs fetch them first (:func:`fill_missing`),
    off unless the caller asks. Every git call shares one deadline of :data:`BUILD_SECS`,
    and that fetch has its own (:data:`FILL_SECS`). *upstream_tip* is the commit the host
    found the upstream's branch at when it answered that the branch lacks *commit* (the
    checkout's copy of the branch is out of date): the bundle is then cut against that
    commit when the checkout has it, else against the sent commits alone, and is never
    ``github``. A bundle over :data:`MAX_BUNDLE_BYTES` comes back with no data and
    :attr:`Bundle.too_large` set, so the caller can still ask the host whether it needs one.
    """
    if not _COMMIT_RE.match(commit):
        raise BundleRefused("invalid_argument", "the commit is not 40 lowercase hex digits")
    deadline = time.monotonic() + BUILD_SECS
    branch = check_checkout(checkout, commit, deadline)
    up = upstream(checkout, deadline, branch=branch)
    # Every walk below reads *commit* and the upstream's commit id as resolved once here,
    # never ``HEAD`` or the ref's name: a checkout that switches branch or fetches during
    # the build cannot make the pack carry other commits than the header names.
    base = _text(checkout, "rev-parse", "--verify", f"{up.ref}^{{commit}}", deadline=deadline)
    if not _COMMIT_RE.match(base):
        raise BundleRefused("git_failed", "git named an upstream that is not a commit id")
    if upstream_tip:
        known = _COMMIT_RE.match(upstream_tip) and _has_ref(
            checkout, f"{upstream_tip}^{{commit}}", deadline
        )
        against: tuple = (upstream_tip,) if known else ()
        since = upstream_tip[:16] if known else "the root"
    else:
        count = _text(checkout, "rev-list", "--count", commit, "--not", base, deadline=deadline)
        if count == "0":
            return Bundle("github", b"", "", upstream_url=up.url, branch=up.branch)
        against, since = (base,), up.ref
    bases = _sent_here(checkout, tuple(sent), deadline)
    excluded = (*against, *bases)
    if bases:
        left = _text(checkout, "rev-list", "--count", commit, "--not", *excluded, deadline=deadline)
        if left == "0":
            return Bundle("present", b"", "", bases=bases, upstream_url=up.url, branch=up.branch)
    promisors = promisor_remotes(checkout, deadline)
    if promisors:
        urls = _remote_urls(checkout, deadline)
        if not all(_is_upstream(urls.get(name, ""), up) for name in promisors):
            listing = _text(
                checkout,
                "rev-list",
                "--objects",
                "--missing=print",
                commit,
                "--not",
                *excluded,
                deadline=deadline,
                limit=_LISTING_BYTES,
                keep=b"?",
            )
            missing = [line[1:41] for line in listing.splitlines() if line.startswith("?")]
            if missing:
                names = (up.ref,) if against == (base,) else tuple(c[:16] for c in against)
                raise _missing_refusal(checkout, names, bases, missing, promisors)
    boundary = _boundary(checkout, commit, excluded, since, deadline)
    probed = ""
    try:
        absent = missing_bases(checkout, boundary, commit, deadline) if promisors else []
    except ProbeIncomplete as exc:
        absent, probed = [], exc.detail
    filled = ""
    fill_ran = bool(absent and fetch_bases)
    if fill_ran:
        # From the upstream `upstream()` checked, never a promisor remote's own URL.
        filled = fill_missing(checkout, absent, up.url)
        deadline = time.monotonic() + BUILD_SECS
        if not filled:
            try:
                absent = missing_bases(checkout, boundary, commit, deadline)
            except ProbeIncomplete as exc:
                absent, probed = [], exc.detail
            if any(m.checked for m in absent):
                filled = "fetched, but some are still missing"
            elif absent or probed:
                filled = "fetched, but the check after it did not finish"
    kind, note = ("whole", "") if absent else ("thin", "")
    code, pack, err = _pack(checkout, commit, excluded, deadline, thin=not absent)
    if code != 0 and not absent and len(pack) <= MAX_BUNDLE_BYTES:
        # The base check reads trees only; a base it could not foresee is reported too.
        kind = "whole"
        note = (
            "git could not cut a thin bundle here (%s)"
            % (err.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no reason given"])[0][
                -200:
            ]
        )
        if probed:
            note = (
                "the check of the file versions a thin bundle deltas against did not finish "
                f"({probed[-200:]}), and {note}"
            )
        code, pack, err = _pack(checkout, commit, excluded, deadline, thin=False)
    header = "".join(
        ["# v2 git bundle\n", *(f"-{oid}\n" for oid in boundary), f"{commit} HEAD\n", "\n"]
    ).encode("ascii")
    # Read before any refusal for size: the host may keep one of them, and then needs less.
    asks = () if bases else _asks(checkout, commit, against, boundary, deadline)
    if len(pack) + len(header) > MAX_BUNDLE_BYTES:
        return Bundle(
            "bundle",
            b"",
            "",
            bases=bases,
            upstream_url=up.url,
            branch=up.branch,
            asks=asks,
            too_large=f"the commits are over {MAX_BUNDLE_BYTES // (1024 * 1024)} MiB",
            fill_ran=fill_ran,
        )
    if code != 0 or not pack.startswith(b"PACK"):
        raise BundleRefused("git_failed", err.decode("utf-8", "replace").strip()[-300:])
    data = header + pack
    if note:
        note = f"sent whole ({len(data)} bytes): {note}"
    fill = None
    if absent:
        resolved = os.path.realpath(checkout)
        command = fill_command(resolved, boundary, commit, promisors)
        note = _whole_note(absent, command, len(data))
        fill = checked_fill(
            {
                "checkout": resolved,
                "head": commit,
                "boundary": boundary,
                "remote": promisors[0],
                "remotes": promisors,
            }
        )
    if filled and note:
        note = f"fetch_bases {filled}. {note}"
    return Bundle(
        "bundle",
        data,
        hashlib.sha256(data).hexdigest(),
        pack=kind,
        bases=bases,
        missing_bases=sum(m.checked for m in absent),
        note=note,
        upstream_url=up.url,
        branch=up.branch,
        asks=asks,
        fill=fill,
        fill_ran=fill_ran,
    )


__all__ = [
    "MAX_BUNDLE_BYTES",
    "MAX_SENT_BASES",
    "Bundle",
    "BundleRefused",
    "build",
    "check_checkout",
    "checked_fill",
    "MissingBase",
    "fill_command",
    "fill_missing",
    "is_public_remote",
    "missing_bases",
    "promisor_remotes",
    "public_main",
    "upstream",
]
