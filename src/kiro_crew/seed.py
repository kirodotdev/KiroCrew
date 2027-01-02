"""``kirocrew gateway --seed FIXTURE`` — copy a hand-authored fixture into ``$KIROCREW_HOME``.

Fixtures ship as package data at ``src/kiro_crew/tests_fixtures/<name>/``.
Each fixture is a valid ``KIROCREW_HOME`` tree with a ``fixture.yaml``
declaring ``schema-version``. Shipping inside the package is what lets
``kirocrew gateway --seed`` work after ``pip`` installs the wheel into
``site-packages/kiro_crew/`` (a source-tree-relative path walk would
not find ``<repo>/test/fixtures/`` from there).
"""

from __future__ import annotations

import errno
import logging
import os
import shutil
import stat
import sys
import textwrap
from pathlib import Path

try:  # py3.9+ stdlib; kept in a try so older runtimes raise cleanly.
    from importlib.resources import files as _resource_files
except ImportError:  # pragma: no cover — KiroCrew targets py3.10.
    _resource_files = None  # type: ignore[assignment]

# ``kiro_crew.sel`` is a first-party module shipped in the same package, so
# we import it at top level like every other caller (``subagent.py``,
# ``taskrunner.py``, ``dashboard/stt_stream.py``, ...). An ImportError here
# would mean the KiroCrew install itself is broken — there's no scenario
# where it's optional. ``_safe_audit`` still handles *runtime* SEL failures
# (read-only ``$HOME``, HMAC-key write failure) via its broad except.
from kiro_crew import gateway_lock, pinned_fs, platform_compat
from kiro_crew.config.paths import _default_home, _legacy_home
from kiro_crew.gateway_system_guard import GUARD_FILENAME, HeldByOtherSystemError, take
from kiro_crew.sel import sel

# Exit codes.
EXIT_OK = 0
EXIT_IO_ERROR = 1
EXIT_GUARDRAIL = 2

# Name of the package-data directory that holds the shipped fixtures.
# Kept as a constant so the ``seeded_home`` helper reuses the same name.
_FIXTURES_PKG = "tests_fixtures"


class SeedError(Exception):
    """Guardrail violation or lookup failure. ``code`` is the intended exit code.

    ``guardrail`` is a short code-controlled discriminator used in SEL audit
    events (see ``_safe_audit`` in ``seed_cmd``). Keeping it separate from
    the human-readable message keeps the audit stream path-free AND
    SOC-meaningful — ``type(exc).__name__`` would always be ``"SeedError"``
    and the message contains resolved filesystem paths we must NOT leak.
    """

    # Guardrail constants. Used in audit ``resources=... reason=<guardrail>`` strings,
    # so any change here has an audit-schema impact — prefer additive.
    GUARDRAIL_UNSET_HOME = "unset_home"
    GUARDRAIL_MAIN_HOME = "main_home"
    GUARDRAIL_NON_EMPTY = "non_empty"
    GUARDRAIL_SYMLINK_REPLACE = "symlink_replace"
    GUARDRAIL_SYMLINK_EMPTY = "symlink_empty"
    GUARDRAIL_DANGLING_SYMLINK = "dangling_symlink"
    GUARDRAIL_NOT_A_DIRECTORY = "not_a_directory"
    GUARDRAIL_BAD_NAME = "bad_name"
    GUARDRAIL_UNKNOWN_FIXTURE = "unknown_fixture"
    GUARDRAIL_ROOT_ESCAPE = "root_escape"
    GUARDRAIL_RESOLVE_FAILED = "resolve_failed"
    GUARDRAIL_GATEWAY_LOCK = "gateway_lock"

    def __init__(
        self,
        message: str,
        *,
        code: int = EXIT_GUARDRAIL,
        guardrail: str = "unknown",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.guardrail = guardrail


def _fixtures_root() -> Path:
    """Locate the checked-in fixtures tree.

    Uses ``importlib.resources`` so the path works both in source-checkout
    workspaces (``src/kiro_crew/tests_fixtures/``) and in the pip-installed
    layout where the package lives under
    ``site-packages/kiro_crew/``. ``files()`` returns a ``Traversable``
    which, for the regular filesystem loader KiroCrew uses, is a real
    ``PosixPath`` — no ``as_file`` context manager gymnastics needed.
    """
    if _resource_files is None:  # pragma: no cover — see import guard above.
        raise SeedError(
            "importlib.resources unavailable — need Python >= 3.9",
            guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
        )
    return Path(str(_resource_files("kiro_crew") / _FIXTURES_PKG))


FIXTURE_MANIFEST = "fixture.yaml"


def available_fixtures() -> list[str]:
    """Return every shipped fixture name in stable order."""
    root = _fixtures_root()
    try:
        return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return []


def _description_block(lines: list[str], start: int, *, literal: bool) -> str:
    """Read one indented manifest scalar, preserving literal newlines."""
    continuations: list[str] = []
    for line in lines[start:]:
        if line and not line[0].isspace():
            break
        continuations.append(line)
    if not any(line.strip() for line in continuations):
        return ""
    dedented = textwrap.dedent("\n".join(continuations)).strip()
    return dedented if literal else " ".join(dedented.split())


def fixture_summary(name: str) -> str:
    """Return the complete description from a fixture manifest.

    Fixture manifests use a deliberately small YAML subset. Reading one scalar
    does not justify making PyYAML a runtime dependency, so this parser accepts
    either a one-line ``description: value`` or an indented ``|``/``>`` block.
    Literal blocks preserve newlines; folded blocks become one whitespace-normalized
    paragraph. A missing or malformed description is documentation loss, not a
    reason for scenario discovery to fail.
    """
    try:
        lines = (_resolve_fixture(name) / FIXTURE_MANIFEST).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError, SeedError):
        return ""

    prefix = "description:"
    block_markers = {"|", "|-", "|+", ">", ">-", ">+"}
    for index, line in enumerate(lines):
        if not line.startswith(prefix):
            continue
        value = line[len(prefix) :].strip()
        if value not in block_markers:
            return value
        return _description_block(lines, index + 1, literal=value.startswith("|"))
    return ""


def _resolve_fixture(name: str) -> Path:
    """Return the path to fixture ``name``, or raise ``SeedError``.

    Rejects path-traversal attempts (``--seed ../../.ssh``) before
    ``shutil.copytree`` ever sees the path. Multiple gates are needed because
    each alone is bypassable:

    - Empty or ``.``-only names resolve to the fixtures root itself — would
      copy the whole ``tests_fixtures/`` tree into ``$KIROCREW_HOME``.
    - Path-separator / ``..`` character checks catch the obvious traversal
      cases (``../../.ssh``, ``foo/bar``).
    - A final ``relative_to`` containment check catches symlinks inside the
      fixtures tree that resolve outside it (e.g.
      ``tests_fixtures/foo -> ../../.ssh``).
    - A post-resolve ``candidate != root`` check catches the edge case
      where all character-level gates pass but the resolved path still
      picks the root itself — reachable only through a self-symlink inside
      ``tests_fixtures/`` (e.g. ``tests_fixtures/self -> .``); strings
      like ``"./"`` are caught earlier at the empty-or-root gate.
    - NUL-byte / control-char rejection at the empty-or-root gate: a name
      like ``"foo\x00bar"`` would otherwise let ``(root / name).resolve()``
      raise a bare ``ValueError``, bypassing both the plain-ASCII
      ``seed: error:`` contract AND the SEL audit event in ``seed_cmd``.
    """
    if name in ("", ".", "./") or any(ord(c) < 0x20 for c in name):
        raise SeedError(
            f"fixture name is empty or refers to the root: {name!r}",
            guardrail=SeedError.GUARDRAIL_BAD_NAME,
        )
    if "/" in name or "\\" in name or ".." in Path(name).parts:
        raise SeedError(
            f"fixture name has path separators or '..': {name!r}",
            guardrail=SeedError.GUARDRAIL_BAD_NAME,
        )
    root = _fixtures_root()
    candidate = (root / name).resolve()
    if not candidate.is_dir():
        # List the available fixtures so the user doesn't have to go read
        # ``src/kiro_crew/tests_fixtures/`` or the PRD. Sorted for stable
        # test assertions and so ``empty`` / ``minimal`` / ``rich`` land
        # in the obvious order.
        available = available_fixtures()
        available_str = ", ".join(available) if available else "(none)"
        raise SeedError(
            f"unknown fixture: {name!r}. Available fixtures: {available_str}.",
            guardrail=SeedError.GUARDRAIL_UNKNOWN_FIXTURE,
        )
    resolved_root = root.resolve()
    if candidate == resolved_root:
        raise SeedError(
            f"fixture name resolves to fixtures root: {name!r}",
            guardrail=SeedError.GUARDRAIL_BAD_NAME,
        )
    try:
        candidate.relative_to(resolved_root)
    except ValueError as exc:
        raise SeedError(
            f"fixture name escapes fixtures root: {name!r}",
            guardrail=SeedError.GUARDRAIL_ROOT_ESCAPE,
        ) from exc
    return candidate


def copy_fixture_into_dir_fd(fixture_name: str, dst_fd: int) -> None:
    """Copy one shipped fixture into an already-pinned empty directory.

    Both source and destination are traversed through directory descriptors;
    no destination component is reopened by name. The completion manifest is
    deliberately NOT copied: callers use it as the completion marker, so they
    finish descriptor-relative setup under the same held root and then publish
    the marker last via :func:`publish_fixture_manifest`. A failed partial copy
    therefore cannot be mistaken for a finished seed on the next boot.

    This cannot delegate to ``stage_tree_pinned``: that helper accepts a
    destination PATH and opens/closes its root internally, while this boundary
    must retain the caller-owned final-home descriptor through copy, setup, and
    marker publication. A post-copy identity check can detect a raced by-name
    reopen, but cannot undo bytes already written through the wrong root.

    This also deliberately does not reuse :func:`seed`, the implementation behind
    ``gateway --seed``. That command is a cross-platform, explicit dev-home replace
    tool: it copies by path before one foreground gateway start and can be rerun with
    ``--seed-replace`` after interruption. A systemd pod instead writes an already
    created final home, must survive automatic restart without accepting a partial
    tree, and keeps config setup under the same held descriptor. The two surfaces
    share fixture payloads, while the pod path applies the stricter symlink,
    non-regular-entry, sanitization, and completion-marker contract.
    """
    src = _resolve_fixture(fixture_name)
    manifest_seen = False

    def _refuse_skip(reason: str, path: str) -> None:
        raise SeedError(
            f"fixture {fixture_name!r} contains an unsupported {reason}: {path}",
            guardrail=SeedError.GUARDRAIL_ROOT_ESCAPE,
        )

    def _walk(src_fd: int, target_fd: int, display: Path) -> None:
        nonlocal manifest_seen
        for name in sorted(os.listdir(src_fd)):
            if display == src and name == FIXTURE_MANIFEST:
                manifest_seen = True
                continue
            shown = display / name
            st = os.stat(name, dir_fd=src_fd, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                _refuse_skip(pinned_fs.SKIP_SYMLINK, str(shown))
            if stat.S_ISDIR(st.st_mode):
                try:
                    os.mkdir(name, 0o700, dir_fd=target_fd)
                except FileExistsError as exc:
                    raise SeedError(
                        f"seed destination name was occupied during copy: {shown}",
                        guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
                    ) from exc
                child_src = os.open(name, pinned_fs.dir_flags(), dir_fd=src_fd)
                child_dst = os.open(name, pinned_fs.dir_flags(), dir_fd=target_fd)
                try:
                    _walk(child_src, child_dst, shown)
                finally:
                    os.close(child_dst)
                    os.close(child_src)
                continue
            if not stat.S_ISREG(st.st_mode):
                _refuse_skip(pinned_fs.SKIP_NOT_REGULAR, str(shown))
            try:
                copied = pinned_fs.copy_file_pinned(
                    str(shown),
                    dir_fd=src_fd,
                    name=name,
                    dst_dir_fd=target_fd,
                    dst_name=name,
                    force_mode=0o600,
                    on_skip=_refuse_skip,
                )
            except FileExistsError as exc:
                raise SeedError(
                    f"seed destination name was occupied during copy: {shown}",
                    guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
                ) from exc
            if not copied:  # pragma: no cover - the reporter above always raises
                raise SeedError(
                    f"fixture entry could not be copied: {shown}",
                    guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
                )

    src_fd = pinned_fs.open_dir_pinned(
        src,
        what=f"fixture {fixture_name!r}",
        refusal=SeedError,
    )
    try:
        _walk(src_fd, dst_fd, src)
        if not manifest_seen:
            raise SeedError(
                f"fixture {fixture_name!r} has no {FIXTURE_MANIFEST} completion marker",
                guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
            )
    finally:
        os.close(src_fd)


def copy_fixture_into_witnessed_dir(fixture_name: str, home_dir: Path) -> None:
    """Copy one shipped fixture into a directory the CALLER just created and witnessed.

    The win32 twin of :func:`copy_fixture_into_dir_fd`, and it exists because that
    function's whole mechanism is unavailable here: Windows has no ``dir_fd``, so a
    destination cannot be addressed relative to a held descriptor at all.

    What is preserved, and what is not:

    * The SOURCE is still fully pinned. Each fixture file is opened once and handed
      to :func:`pinned_fs.copy_file_pinned` as ``src_fd``, which is documented as the
      only pinned source form on this platform, and each source directory is screened
      with :func:`pinned_fs.is_reparse_point` before it is descended.
    * Every DESTINATION is created ``O_CREAT | O_EXCL`` under *home_dir*, so this
      function can only ever add entries it created. It cannot overwrite anything,
      and an occupied name is an error rather than a silent replace.
    * What is NOT preserved is destination ancestor pinning. *home_dir* is reached by
      name on every entry, which is sound only because the caller created that
      directory fresh and holds an open handle plus an
      :func:`pinned_fs.fd_real_path` witness for it -- the documented exception for
      "a path this process just created". The caller re-witnesses before publishing
      the completion marker, so a swap during the copy is detected and the seed is
      refused rather than booted.

    The manifest is deliberately not copied, exactly as in the descriptor twin: the
    caller publishes it last through
    :func:`publish_fixture_manifest_into_witnessed_dir` so a partial tree can never
    carry a completion marker.
    """
    src = _resolve_fixture(fixture_name)
    manifest_seen = False

    def _refuse_skip(reason: str, path: str) -> None:
        raise SeedError(
            f"fixture {fixture_name!r} contains an unsupported {reason}: {path}",
            guardrail=SeedError.GUARDRAIL_ROOT_ESCAPE,
        )

    def _walk(src_dir: Path, dst_dir: Path, display: Path) -> None:
        nonlocal manifest_seen
        # PIN the source directory for the whole of its own listing. On Windows the
        # handle is opened without FILE_SHARE_DELETE, so neither this directory nor
        # any directory ABOVE it can be renamed or deleted while it is held, and the
        # open itself refuses a junction sitting at the name. Screening with
        # `is_reparse_point` and then descending by name is a check-to-descend
        # window instead, and an adversary that can plant the junction picks when to
        # plant it. The listing below is still by name, which is why every entry is
        # settled by an ATOMIC open rather than by a stat that precedes one.
        #
        # The refusal is mapped back onto this function's own error contract: the pin
        # reports a reparse point as NotADirectoryError (or ELOOP on POSIX), and
        # callers of the seeder are documented to see `unsupported symlink`.
        try:
            src_pin = platform_compat.pin_directory(src_dir)
        except NotADirectoryError:
            _refuse_skip(pinned_fs.SKIP_SYMLINK, str(display))
            raise  # pragma: no cover - _refuse_skip always raises
        except OSError as exc:
            if getattr(exc, "errno", None) == errno.ELOOP:
                _refuse_skip(pinned_fs.SKIP_SYMLINK, str(display))
            raise
        try:
            entries = sorted(os.listdir(src_dir))
        except OSError:
            os.close(src_pin)
            raise
        try:
            for name in entries:
                if display == src and name == FIXTURE_MANIFEST:
                    manifest_seen = True
                    continue
                shown = display / name
                src_entry = src_dir / name
                # An EARLY reject with the clearest message. It is not the authority:
                # a screen by name can go stale, so the atomic opens below settle what
                # the name really is. Defense in depth, the same pairing
                # `open_file_no_reparse` carries at its other call sites.
                if pinned_fs.is_reparse_point(src_entry):
                    _refuse_skip(pinned_fs.SKIP_SYMLINK, str(shown))
                # lstat CLASSIFIES; it does not authorize. The pinned open below is
                # the authority on what the name really is, and it refuses the
                # mismatch itself (IsADirectoryError / NotADirectoryError), so a
                # swap between these two calls cannot promote a link into a copy.
                st = os.lstat(src_entry)
                if stat.S_ISDIR(st.st_mode):
                    child = dst_dir / name
                    try:
                        child.mkdir(mode=0o700)
                    except FileExistsError as exc:
                        raise SeedError(
                            f"seed destination name was occupied during copy: {shown}",
                            guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
                        ) from exc
                    _walk(src_entry, child, shown)
                    continue
                if not stat.S_ISREG(st.st_mode):
                    _refuse_skip(pinned_fs.SKIP_NOT_REGULAR, str(shown))
                # The source descriptor is opened ONCE and handed over; copy_file_pinned
                # takes ownership and fstats it, so the bytes copied are the bytes of the
                # inode this open reached rather than of whatever the name means later.
                #
                # `open_file_no_reparse`, not `os.open`: on Windows
                # `getattr(os, "O_NOFOLLOW", 0)` is 0, so a plain `os.open` FOLLOWS a
                # reparse point at the leaf and the earlier screen was only a
                # prediction about it. This refuses the reparse point in the same
                # operation that opens the file, which is what makes "opened once and
                # handed over" a fact on this platform rather than a claim.
                try:
                    src_fd = platform_compat.open_file_no_reparse(src_entry)
                except OSError as exc:
                    if getattr(exc, "errno", None) == errno.ELOOP:
                        _refuse_skip(pinned_fs.SKIP_SYMLINK, str(shown))
                    if isinstance(exc, IsADirectoryError):
                        # The name changed kind between the classifier and this open.
                        _refuse_skip(pinned_fs.SKIP_NOT_REGULAR, str(shown))
                    raise
                try:
                    copied = pinned_fs.copy_file_pinned(
                        str(shown),
                        str(dst_dir / name),
                        src_fd=src_fd,
                        force_mode=0o600,
                        on_skip=_refuse_skip,
                    )
                except FileExistsError as exc:
                    raise SeedError(
                        f"seed destination name was occupied during copy: {shown}",
                        guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
                    ) from exc
                if not copied:  # pragma: no cover - the reporter above always raises
                    raise SeedError(
                        f"fixture entry could not be copied: {shown}",
                        guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
                    )
        finally:
            os.close(src_pin)

    # Early reject at the ROOT, for the message; `pin_directory` inside `_walk` is
    # what actually settles it, in the same operation that opens it.
    if pinned_fs.is_reparse_point(src):
        _refuse_skip(pinned_fs.SKIP_SYMLINK, str(src))
    _walk(src, home_dir, src)
    if not manifest_seen:
        raise SeedError(
            f"fixture {fixture_name!r} has no {FIXTURE_MANIFEST} completion marker",
            guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
        )


def publish_fixture_manifest_into_witnessed_dir(fixture_name: str, home_dir: Path) -> None:
    """Publish the completion manifest into a caller-witnessed seeded home.

    The commit step of the win32 seeding transaction, and the twin of
    :func:`publish_fixture_manifest`. The source is pinned by descriptor and the
    destination is an ``O_EXCL`` create under *home_dir*, so the marker can only
    appear once and only over a tree this process finished writing.
    """
    src = _resolve_fixture(fixture_name) / FIXTURE_MANIFEST
    if pinned_fs.is_reparse_point(src):
        raise SeedError(
            f"fixture {fixture_name!r} completion marker is a link: {src}",
            guardrail=SeedError.GUARDRAIL_ROOT_ESCAPE,
        )

    def _refuse_skip(reason: str, path: str) -> None:
        raise SeedError(
            f"fixture {fixture_name!r} completion marker is an unsupported {reason}: {path}",
            guardrail=SeedError.GUARDRAIL_ROOT_ESCAPE,
        )

    # Same pairing as the tree walk: the screen above is the early message, and this
    # open is the authority. `os.open` with `getattr(os, "O_NOFOLLOW", 0)` is NOT --
    # that flag is 0 on Windows, so a reparse point planted at the marker name after
    # the screen would be FOLLOWED and a host file's contents would be published as
    # this pod's completion marker, inside a home the agent can read.
    try:
        src_fd = platform_compat.open_file_no_reparse(src)
    except IsADirectoryError:
        _refuse_skip(pinned_fs.SKIP_NOT_REGULAR, str(src))
        raise  # pragma: no cover - _refuse_skip always raises
    except OSError as exc:
        if getattr(exc, "errno", None) == errno.ELOOP:
            raise SeedError(
                f"fixture {fixture_name!r} completion marker is a link: {src}",
                guardrail=SeedError.GUARDRAIL_ROOT_ESCAPE,
            ) from exc
        raise
    copied = pinned_fs.copy_file_pinned(
        str(src),
        str(home_dir / FIXTURE_MANIFEST),
        src_fd=src_fd,
        force_mode=0o600,
        on_skip=_refuse_skip,
    )
    if not copied:  # pragma: no cover - the reporter above always raises
        raise SeedError(
            f"fixture {fixture_name!r} completion marker could not be copied",
            guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
        )


def publish_fixture_manifest(fixture_name: str, dst_fd: int) -> None:
    """Publish the fixture's completion manifest into an already-seeded home.

    This is the commit step of the seeding transaction: it runs only after
    :func:`copy_fixture_into_dir_fd` and the caller's descriptor-relative setup
    both succeeded, writing the marker through the same held destination
    descriptor so the completion signal can never appear over a partial tree.
    """
    src = _resolve_fixture(fixture_name)

    def _refuse_skip(reason: str, path: str) -> None:
        raise SeedError(
            f"fixture {fixture_name!r} contains an unsupported {reason}: {path}",
            guardrail=SeedError.GUARDRAIL_ROOT_ESCAPE,
        )

    src_fd = pinned_fs.open_dir_pinned(
        src,
        what=f"fixture {fixture_name!r}",
        refusal=SeedError,
    )
    try:
        copied = pinned_fs.copy_file_pinned(
            str(src / FIXTURE_MANIFEST),
            dir_fd=src_fd,
            name=FIXTURE_MANIFEST,
            dst_dir_fd=dst_fd,
            dst_name=FIXTURE_MANIFEST,
            force_mode=0o600,
            on_skip=_refuse_skip,
        )
    except FileNotFoundError as exc:
        raise SeedError(
            f"fixture {fixture_name!r} has no {FIXTURE_MANIFEST} completion marker",
            guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
        ) from exc
    except FileExistsError as exc:
        raise SeedError(
            f"seed destination already holds {FIXTURE_MANIFEST}; refusing to re-publish",
            guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
        ) from exc
    finally:
        os.close(src_fd)
    if not copied:  # pragma: no cover - the reporter above always raises
        raise SeedError(
            f"fixture completion marker could not be published: {FIXTURE_MANIFEST}",
            guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
        )


def _protected_homes() -> set[Path]:
    """Return the resolved gateway homes we refuse to seed into, ever.

    These are the paths that could hold a dev's LIVE gateway state, so seeding
    into them — even with ``--seed-replace`` — is the single most destructive
    outcome this tool could produce and is always refused:

    * ``_default_home()`` → ``~/.kiro/crew`` — the current main gateway home.
    * ``_legacy_home()`` → ``~/.kirocrew`` — the pre-move home. A box that
      hasn't migrated yet (or was rolled back) still keeps its real data here,
      so it must stay protected until the user removes it themselves.

    Each is ``.resolve()``-d to collapse symlinks along the way.

    Uses ``_default_home()`` / ``_legacy_home()`` rather than ``config_dir()`` on
    purpose: seeding requires ``$KIROCREW_HOME`` to be set, so ``config_dir()``
    would return that override itself and the guardrail equality check would
    always fire. The guardrail must compare against the DEFAULT (non-override)
    homes. Extracted as a helper so tests can monkeypatch ``Path.home()``
    directly (``$HOME`` alone does not reach it on Windows) and exercise the
    guardrail on synthetic default-home paths.
    """
    homes: set[Path] = set()
    for home in (_default_home(), _legacy_home()):
        try:
            homes.add(home.resolve())
        except OSError:
            homes.add(home)
    return homes


def _holds_a_main_home(target: Path) -> bool:
    """Whether the resolved *target* holds a main gateway home, which emptying it would delete.

    A main home counts where it resolves to and where each entry on its own path is stored
    (that entry's parent resolved, then its name), so a main home that is a link, or sits
    below one, is found in the folder holding that link too.
    """
    for home in (_default_home(), _legacy_home()):
        stored = [p.parent.resolve() / p.name for p in (home, *home.parents)]
        if any(path.is_relative_to(target) for path in (home.resolve(), *stored)):
            return True
    return False


def _resolve_target(*, for_main_home_check: bool = False) -> Path:
    """Return ``$KIROCREW_HOME`` as a ``Path``, or raise ``SeedError``.

    ``expanduser()`` is applied so ``KIROCREW_HOME=~/dev`` works. Pass
    ``for_main_home_check=True`` to additionally ``resolve()`` the path so
    a symlinked ``KIROCREW_HOME`` pointing at ``~/.kiro/crew`` is caught by
    the main-home guardrail. The unresolved form is used for ``copytree`` /
    ``rmtree`` because a non-existent target is valid input to those.
    """
    raw = os.environ.get("KIROCREW_HOME")
    if not raw:
        raise SeedError(
            "$KIROCREW_HOME is not set. Point it at a dev directory "
            "(e.g. KIROCREW_HOME=~/.kirocrew-dev kirocrew gateway --seed empty).",
            guardrail=SeedError.GUARDRAIL_UNSET_HOME,
        )
    target = Path(raw).expanduser()
    if for_main_home_check:
        # ``resolve(strict=False)`` tolerates non-existent targets while
        # still collapsing any symlinks that DO exist along the way. That
        # catches ``$KIROCREW_HOME -> ~/.kiro/crew`` even when the symlink
        # target doesn't exist yet on some platforms.
        #
        # On resolution failure (broken symlink chain, permission error,
        # exotic cross-mount issues) we MUST fail closed — falling back
        # to the unresolved path would silently bypass the main-home
        # guardrail: if the unresolved path is actually a symlink to
        # ``~/.kiro/crew`` that ``resolve()`` couldn't evaluate, the
        # guardrail comparison won't match, and ``--seed-replace`` would
        # then ``rmtree`` the dev's live gateway home. That's the one
        # outcome this tool must never produce.
        try:
            target = target.resolve(strict=False)
        except OSError as exc:
            raise SeedError(
                f"cannot resolve $KIROCREW_HOME ({raw!r}) for main-home "
                f"safety check — refusing to proceed: {exc}",
                guardrail=SeedError.GUARDRAIL_RESOLVE_FAILED,
            ) from exc
    return target


def seed(fixture_name: str, *, replace: bool = False) -> None:
    """Copy fixture ``fixture_name`` into ``$KIROCREW_HOME``.

    Raises ``SeedError`` on guardrail violations. Enforces, in order:

    1. **Main-home guardrail** — refuses when ``$KIROCREW_HOME`` resolves to
       ``~/.kiro/crew`` (the dev's live gateway home) or to a folder holding it
       (:func:`_holds_a_main_home`). This guardrail is
       ABSOLUTE: ``replace=True`` does NOT override it. Clobbering the
       main gateway is the one outcome we never want to enable.
    2. **Non-empty guardrail** — refuses when the target exists and contains
       anything, unless ``replace=True``. With ``replace=True``, the
       target is emptied under its gateway lock, then copytree. The sequence is not
       atomic — documented in this docstring — but that's acceptable for a
       dev tool. The caller can re-run with ``--seed-replace`` to clean up.

    ``symlinks`` is left at the ``shutil.copytree`` default (``False``) so
    symlinks inside fixtures are followed; no shipped fixture contains a
    symlink today.
    """
    src = _resolve_fixture(fixture_name)
    # ``_resolve_target`` is called twice deliberately: first with
    # ``for_main_home_check=True`` to apply ``resolve()`` (symlink-collapsed
    # form, used ONLY for the main-home equality check), then again without
    # the flag to get the unresolved user-provided path for the actual
    # ``copytree`` / ``rmtree`` work. ``resolve()`` would rewrite a symlinked
    # ``$KIROCREW_HOME`` into its target and we'd copy/rmtree the wrong
    # location; conversely, the raw path can't be trusted for the main-home
    # guardrail because ``KIROCREW_HOME=~/my-link`` where ``my-link -> ~/.kiro/crew``
    # would bypass the string compare. Two calls keeps each value's purpose
    # explicit at the cost of one extra ``os.environ`` lookup — acceptable.
    dst_resolved = _resolve_target(for_main_home_check=True)
    if dst_resolved in _protected_homes():
        raise SeedError(
            f"refusing to seed main gateway home: {dst_resolved}. "
            "Point $KIROCREW_HOME at a separate dev directory "
            "(e.g. ~/.kirocrew-dev).",
            guardrail=SeedError.GUARDRAIL_MAIN_HOME,
        )
    if _holds_a_main_home(dst_resolved):
        raise SeedError(
            f"refusing to seed {dst_resolved}: it holds a main gateway home. "
            "Point $KIROCREW_HOME at a separate dev directory "
            "(e.g. ~/.kirocrew-dev).",
            guardrail=SeedError.GUARDRAIL_MAIN_HOME,
        )
    dst = _resolve_target()

    # Dangling link: ``dst.exists()`` follows links, so a link whose target
    # has been deleted (or never existed) returns ``False``. That means it
    # bypasses every ``exists()``-gated branch below AND falls straight into
    # ``shutil.copytree(src, dst)``, which raises a raw ``FileExistsError``
    # because the link's path entry itself is still on the filesystem. The
    # link test must be the reparse-point oracle the sibling guardrails below
    # already use, not ``is_symlink()``: a Windows directory JUNCTION -- the
    # shape ``platform_compat.symlink_or_junction`` and any unelevated
    # Windows writer produce -- answers False to ``is_symlink()``, and when
    # dangling also to ``exists()``, so an ``is_symlink()`` guard let it
    # fall through to the raw ``FileExistsError``. ``lstat`` sees the entry
    # itself, so the oracle holds for a dangling link too. Keep this guard
    # FIRST among the link / not-a-dir checks — both the populated-link and
    # empty-link guardrails below rely on ``exists()`` returning ``True``,
    # so they don't fire here.
    if pinned_fs.is_reparse_point(dst) and not dst.exists():
        raise SeedError(
            f"$KIROCREW_HOME is a dangling symlink or junction: {dst}. "
            "Point it at a real directory (or remove the link so seed "
            "can create a fresh directory).",
            guardrail=SeedError.GUARDRAIL_DANGLING_SYMLINK,
        )

    # ``$KIROCREW_HOME`` pointing at a regular file (or a symlink to one) would
    # reach ``dst.iterdir()`` below and raise a raw ``NotADirectoryError`` —
    # EXIT_IO_ERROR with a cryptic message. Refuse up front with a guardrail so the
    # user gets the plain ``seed: error:`` prefix and the SEL stream records
    # ``guardrail=not_a_directory`` instead of a raw OS error type. ``is_dir()``
    # follows symlinks, so ``exists() and not is_dir()`` catches both regular
    # files AND symlink-to-file; symlink-to-empty-dir and symlink-to-populated-dir
    # still flow through the non-empty branch below (which has its own
    # symlink-specific guardrails). Keep this ahead of ``iterdir()``.
    if dst.exists() and not dst.is_dir():
        raise SeedError(
            f"$KIROCREW_HOME is not a directory: {dst}. "
            "Point it at a directory (will be created if absent) or a dev dir.",
            guardrail=SeedError.GUARDRAIL_NOT_A_DIRECTORY,
        )

    if dst.exists() and any(dst.iterdir()):
        # Symlinked non-empty target: refuse regardless of ``replace``. The
        # downstream ``rmtree`` would follow the link and delete the link
        # target; even the ``--replace``-less path leads the user into a
        # dead end — ``GUARDRAIL_NON_EMPTY`` would tell them to pass
        # ``--seed-replace``, then ``GUARDRAIL_SYMLINK_REPLACE`` would
        # refuse it. Short-circuit with the actionable message on the
        # first attempt. Uses ``GUARDRAIL_SYMLINK_REPLACE`` since the
        # populated-symlink case is the "rmtree would follow the link"
        # risk the name calls out; ``GUARDRAIL_SYMLINK_EMPTY`` distinguishes
        # the empty-symlink branch below.
        if pinned_fs.is_reparse_point(dst):
            raise SeedError(
                f"refusing to seed into a symlinked or junctioned "
                f"$KIROCREW_HOME: {dst}. Point it at a real directory.",
                guardrail=SeedError.GUARDRAIL_SYMLINK_REPLACE,
            )
        if not replace:
            raise SeedError(
                f"$KIROCREW_HOME is not empty: {dst}. "
                "Pass --seed-replace to wipe it and re-seed.",
                guardrail=SeedError.GUARDRAIL_NON_EMPTY,
            )
    elif dst.exists() and pinned_fs.is_reparse_point(dst):
        # Empty-but-existing symlink: ``shutil.copytree(src, dst)`` would
        # raise ``FileExistsError`` with a raw message because the symlink
        # itself exists as a path. Falling through to the ``OSError`` branch
        # in ``seed_cmd`` lands as EXIT_IO_ERROR with
        # ``reason=FileExistsError`` in the audit — technically correct but
        # cryptic. Refuse explicitly with a symlink-empty guardrail so the
        # same symlink-is-dangerous message pattern applies whether the link
        # target is empty or populated.
        raise SeedError(
            f"refusing to seed into a symlinked or junctioned "
            f"$KIROCREW_HOME: {dst}. Point it at a real directory.",
            guardrail=SeedError.GUARDRAIL_SYMLINK_EMPTY,
        )
    # An empty or absent target takes the same locked path and is never removed.
    _seed_holding_gateway_lock(src, dst, replace=replace)


def _seed_holding_gateway_lock(src: Path, dst: Path, *, replace: bool) -> None:
    """Empty the home *dst* and copy fixture *src* into it under its gateway lock.

    A gateway holds ``gateway.lock`` and the home directory for its whole life, so a held
    home is refused with the lock's own refusal, and no gateway starts on it until the
    copy ends. The directory and its lock file are emptied around, not removed: a new
    directory at the same path would be one nobody holds. A lock file only this seed made
    is removed again. Without *replace*, a home holding anything but its lock file when it
    is listed under the lock is refused. Homes inside *dst* are probed (:func:`_held_home_inside`).
    """
    dst.mkdir(parents=True, exist_ok=True)
    home_fd = _open_home(dst)
    where = dst if home_fd is None else home_fd
    made_lock_file = gateway_lock.LOCK_FILENAME not in os.listdir(where)
    try:
        held = gateway_lock.GatewayLock(dst).acquire()
    except gateway_lock.GatewayLockError as exc:
        if home_fd is not None:
            os.close(home_fd)
        raise SeedError(
            f"nothing was deleted or copied: {exc}",
            guardrail=SeedError.GUARDRAIL_GATEWAY_LOCK,
        ) from exc
    try:
        _refuse_a_moved_home(dst, home_fd)
        # The guard file stays: removing its name would end a hold another process has on it.
        lock_files = (gateway_lock.LOCK_FILENAME, GUARD_FILENAME)
        entries = [name for name in os.listdir(where) if name not in lock_files]
        if entries and not replace:
            raise SeedError(
                f"$KIROCREW_HOME is not empty: {dst}. "
                "Pass --seed-replace to wipe it and re-seed.",
                guardrail=SeedError.GUARDRAIL_NON_EMPTY,
            )
        if (inner := _held_home_inside(dst)) is not None:
            raise SeedError(
                f"nothing was deleted or copied: {inner}",
                guardrail=SeedError.GUARDRAIL_GATEWAY_LOCK,
            )
        for name in entries:
            _remove_entry(dst, home_fd, name)
        _refuse_a_moved_home(dst, home_fd)
        shutil.copytree(src, dst, dirs_exist_ok=True)
    finally:
        # POSIX removes a lock file this seed made while it still holds the directory;
        # Windows cannot delete a file held open, so there it goes after the release.
        if made_lock_file and not platform_compat.IS_WINDOWS:
            _remove_quietly(dst, home_fd, gateway_lock.LOCK_FILENAME)
        held.release()
        if made_lock_file and platform_compat.IS_WINDOWS:
            _remove_quietly(dst, home_fd, gateway_lock.LOCK_FILENAME)
        if home_fd is not None:
            os.close(home_fd)


def _open_home(dst: Path) -> int | None:
    """A descriptor on the home *dst*, opened without following a link; None on Windows.

    Windows checks for a link here, because taking the lock leaves the guard file behind.
    """
    if not pinned_fs.supports_pinned_tree_walk():
        _refuse_a_moved_home(dst, None)
        return None
    try:
        return pinned_fs.open_dir_pinned(dst, what="seed target")
    except pinned_fs.PinnedPathRefusal as exc:
        raise SeedError(
            f"nothing was deleted or copied: {exc}",
            guardrail=SeedError.GUARDRAIL_SYMLINK_REPLACE,
        ) from exc


def _refuse_a_moved_home(dst: Path, home_fd: int | None) -> None:
    """Refuse when *dst* is a link or leads to a directory other than the one *home_fd* holds."""
    try:
        if home_fd is None:
            moved = platform_compat.is_link_or_junction(dst)
        else:
            moved = not os.path.samestat(os.fstat(home_fd), os.lstat(dst))
    except OSError:
        moved = True
    if moved:
        raise SeedError(
            f"refusing to seed {dst}: it was replaced while the seed ran",
            guardrail=SeedError.GUARDRAIL_SYMLINK_REPLACE,
        )


def _remove_entry(dst: Path, home_fd: int | None, name: str) -> None:
    """Remove *name* from the home; a link is removed itself, never followed."""
    if home_fd is None:
        entry = dst / name
        if platform_compat.is_link_or_junction(entry) or not entry.is_dir():
            platform_compat.unlink_link_or_junction(entry)
        else:
            shutil.rmtree(entry)
    elif stat.S_ISDIR(os.stat(name, dir_fd=home_fd, follow_symlinks=False).st_mode):
        shutil.rmtree(name, dir_fd=home_fd)
    else:
        os.unlink(name, dir_fd=home_fd)


def _remove_quietly(dst: Path, home_fd: int | None, name: str) -> None:
    """Remove *name* from the home; one that cannot be removed only stays behind."""
    try:
        _remove_entry(dst, home_fd, name)
    except OSError:
        pass


def _held_home_inside(root: Path) -> str | None:
    """Why a home below *root* is a gateway's, or ``None`` when none is seen held.

    Each directory below *root* is asked through ``gateway_lock.lock_holder`` and, where it
    has one, its system guard; a probe that cannot answer counts as held. Links are not
    followed; an unlistable directory raises.
    shortcut: a probe, not a held lock, so an inner gateway that starts after it is not
    seen; hold each inner lock through the wipe if homes inside a home become supported.
    """

    def _raise(exc: OSError) -> None:
        raise exc

    for dirpath, dirnames, _filenames in os.walk(root, onerror=_raise):
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not platform_compat.is_link_or_junction(here / d)]
        if here == root:
            continue
        try:
            holder = gateway_lock.lock_holder(here)
        except gateway_lock.LockProbeError as exc:
            return f"whether a gateway holds {here} cannot be determined ({exc})"
        if holder.pid is not None:
            return f"{here} is a home a gateway (pid {holder.pid}) still holds"
        # A gateway of the other system shows only on its guard file.
        if (here / GUARD_FILENAME).exists():
            try:
                fd = take(here)
            except HeldByOtherSystemError as exc:
                return str(exc)
            except OSError as exc:
                return f"whether a gateway holds {here} cannot be determined ({exc})"
            if fd is not None:
                os.close(fd)
    return None


def seed_cmd(args) -> int:  # noqa: ANN001 — argparse.Namespace at call site
    """CLI entry point — catches ``SeedError`` and maps to exit codes.

    Error prefix is plain ASCII ``seed: error:`` so CI terminals without
    a UTF-8 locale don't swallow the message.

    Emits a SEL audit event on every invocation (allowed / denied / error)
    per the repo's security-controls guideline — ``seed`` writes an entire
    directory tree into ``$KIROCREW_HOME`` and 1.B's ``--seed-replace`` will
    ``rmtree`` first, so an audit trail is required now and cheaper to
    retrofit in 1.A than later.
    """
    fixture = args.seed  # required when gateway --seed was passed
    # ``--seed-replace`` on the CLI becomes ``args.seed_replace`` via argparse's
    # dash-to-underscore conversion. Kept as plain ``replace=`` inside the
    # module because the kwarg is module-internal (no flag collision risk
    # at the Python call site).
    replace = bool(getattr(args, "seed_replace", False))
    # Capture invocation-time env state BEFORE ``seed()`` runs — otherwise
    # this flag is always ``True`` on the success path (if ``KIROCREW_HOME``
    # were unset, ``_resolve_target()`` would have raised ``SeedError`` and
    # we'd be in the ``except SeedError`` branch, not here).  Capturing up
    # front keeps the flag meaningful.
    target_set = "KIROCREW_HOME" in os.environ
    try:
        seed(fixture, replace=replace)
    except SeedError as exc:
        print(f"seed: error: {exc}", file=sys.stderr)
        # EXIT_GUARDRAIL = user-input rejection ("denied"). SeedError with any
        # other code (reserved for 1.B's EXIT_IO_ERROR) maps to "error".
        # Log ``exc.guardrail`` (short code-controlled constant) rather than
        # ``{exc}`` — the message text can contain resolved filesystem
        # paths we must NOT leak to the SEL stream. ``target_set`` is
        # still presence-only. See class docstring on SeedError for the
        # full list of guardrail values an SOC analyst might see.
        _safe_audit(
            outcome="denied" if exc.code == EXIT_GUARDRAIL else "error",
            resources=f"fixture={fixture!r} replace={replace} guardrail={exc.guardrail}",
        )
        return exc.code
    except OSError as exc:
        # ``shutil.copytree`` raises ``FileExistsError`` when ``dst`` exists
        # (without --seed-replace; with --seed-replace we rmtree first so this
        # path is reached for disk-full / permission / similar OSErrors only).
        # Map the raw OSError to EXIT_IO_ERROR so the ``seed: error:`` prefix
        # + SEL audit contracts are preserved instead of leaking a traceback.
        #
        # Log only the exception TYPE in the audit stream (not ``{exc}``):
        # ``FileExistsError``'s string representation includes the full
        # target path (e.g. ``[Errno 17] File exists: '/home/user/dev'``)
        # which would defeat the ``target_set`` presence-only design below.
        # The user still sees the full detail on stderr for debuggability.
        print(f"seed: error: {exc}", file=sys.stderr)
        _safe_audit(
            outcome="error",
            resources=f"fixture={fixture!r} replace={replace} reason={type(exc).__name__}",
        )
        return EXIT_IO_ERROR
    _safe_audit(
        outcome="allowed",
        # ``{fixture!r}`` escapes control chars so a crafted name like
        # ``"foo\n<forged-event>"`` can't inject fake rows into the SEL
        # JSONL log (and ``sel.py`` json.dumps-escapes again downstream).
        # ``target_set`` records presence-only (captured pre-``seed()``) —
        # never the raw path, which would leak ``$HOME``-derived info.
        # ``replace`` records whether the rmtree path was taken.
        resources=(f"fixture={fixture!r} target_set={target_set} replace={replace}"),
    )
    return EXIT_OK


def _safe_audit(*, outcome: str, resources: str) -> None:
    """Emit a SEL audit event; swallow any failure.

    SEL singleton init (``SecurityEventLog.__init__``) calls
    ``self._dir.mkdir(...)`` and ``_load_or_create_hmac_key()`` which can
    raise ``OSError`` / ``PermissionError`` in sandboxed CI accounts or
    read-only ``$HOME`` scenarios. ``seed_cmd``'s contract is "plain
    ASCII ``seed: error:`` prefix on every failure, clean exit code" —
    audit emission must never change user-visible exit behavior.

    Pattern matches ``dashboard/chat.py``'s forward-callback handling
    (``except Exception: logger.warning(...)``). Using ``.warning`` (not
    ``.debug``) is deliberate: the ``seed`` subcommand short-circuits in
    ``cli.py`` before ``logging.basicConfig()`` runs, so a ``.debug``
    call would be silently dropped by Python's last-resort handler
    (WARNING+ only). ``.warning`` survives the last-resort handler and
    emits one line to stderr on the rare path where SEL init fails —
    preserving the security-controls audit-observability requirement
    requirement.  SEL init failures are rare
    (once per read-only $HOME install), so the stderr line is not
    spammy; the alternative — silent drop — would violate the guideline
    even if the debug-level comment at the call site pretended otherwise.
    """
    # ``sel`` is imported at module level.  If SEL init itself fails at call
    # time (``SecurityEventLog.__init__`` does ``mkdir`` + HMAC-key load in
    # read-only $HOME / sandboxed CI), the broad ``except`` below catches it
    # and logs a WARNING — we never let the tool crash just because the
    # audit sink is unavailable.
    try:
        sel().log_api_access(
            caller="cli",
            operation="seed",
            outcome=outcome,
            source="cli",
            resources=resources,
        )
    except Exception:  # noqa: BLE001 — audit must never fail the tool.
        logging.getLogger(__name__).warning("seed: SEL audit emit failed", exc_info=True)
