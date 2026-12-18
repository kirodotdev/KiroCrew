"""Where skills may live: the trusted skill roots and the containment of a skill path.

The edition's and the package's skill roots, the app-declared skill directories, and
``_resolve_skill_root``, which decides which root a requested skill path belongs to
and refuses one that escapes it.

Served through :mod:`kiro_crew.dashboard.handlers._shared`, which callers and tests
import and patch; this module never imports it."""

from __future__ import annotations

import hashlib
import logging
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterable

from kiro_crew import platform_compat
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers._shared_workspace import active_project_dir
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.security import is_sensitive_path
from kiro_crew.skill_package_key import (  # noqa: F401
    _HEX,
    _PACKAGE_QUALIFIER_BYTES,
    split_package_key,
)
from kiro_crew.skills import _trusted_skill_roots, skills_dir

logger = logging.getLogger("kiro_crew.dashboard.handlers._shared")

#: The open build's view, None outside one. A context variable, so a pool thread started
#: without the build's context resolves every path whole.
_LISTING_VIEW: ContextVar[_ResolveView | None] = ContextVar("listing_resolve_view", default=None)


def _resolve_whole(path: Path, strict: bool) -> Path:
    """``path.resolve()``, called as the listing called it before the view existed."""
    return path.resolve(strict=True) if strict else path.resolve()


class _ResolveView:
    """``Path.resolve`` answers for ONE catalog build, each folder read once.

    ``Path.resolve`` walks a path from the root, one ``lstat`` per folder, and the
    catalog build resolves several thousand paths that share a few dozen folders.
    Where ``$HOME`` sits under a link every one of them reads the whole chain again,
    and in a busy gateway each read waits for the GIL. Here a path is its parent's
    answer joined with its own name, so a build reads each folder once.

    The answer is ``Path.resolve``'s: a parent's canonical form plus a name that is
    no link IS the canonical path. A leaf that is a link, a leaf that cannot be read,
    and a path that is relative or holds an empty, ``.`` or ``..`` name go to
    ``Path.resolve`` whole, so link targets, loops and errors come from the standard
    library. Answers live for one build, and only for a name that could be read and,
    for a link, a target that exists: a name missing now may be created before the
    build ends, and a path under it must then be resolved through it.
    """

    def __init__(self) -> None:
        self._answers: dict[tuple[str, bool], Path] = {}

    def resolve(self, path: Path, *, strict: bool = False) -> Path:
        text = os.fspath(path)
        key = (text, strict)
        known = self._answers.get(key)
        if known is not None:
            return known
        answer, keep = self._resolve_uncached(path, text, strict)
        if keep:
            self._answers[key] = answer
        return answer

    def _resolve_uncached(self, path: Path, text: str, strict: bool) -> tuple[Path, bool]:
        """The answer for *path*, and whether the build may reuse it."""
        parent, leaf = os.path.split(text)
        plain = (
            os.sep == "/"
            and text.startswith("/")
            and not text.startswith("//")
            and all(name not in ("", ".", "..") for name in text[1:].split(os.sep))
        )
        if not plain:
            return _resolve_whole(path, strict), False
        try:
            base = parent if parent == "/" else os.fspath(self.resolve(Path(parent)))
        except (OSError, RuntimeError):
            return _resolve_whole(path, strict), False
        candidate = os.path.join(base, leaf)
        try:
            is_link = stat.S_ISLNK(os.lstat(candidate).st_mode)
        except (OSError, ValueError):
            return _resolve_whole(path, strict), False
        if is_link:
            link = type(path)(candidate)
            try:
                return _resolve_whole(link, True), True
            except (OSError, RuntimeError):
                if strict:
                    raise
            # A link whose target is missing may gain one before the build ends.
            return _resolve_whole(link, False), False
        return type(path)(candidate), True


@contextmanager
def one_listing_view() -> Iterator[None]:
    """Let :func:`listing_resolve` share folder reads until the block ends."""
    if _LISTING_VIEW.get() is not None:
        yield
        return
    token = _LISTING_VIEW.set(_ResolveView())
    try:
        yield
    finally:
        _LISTING_VIEW.reset(token)


def listing_resolve(path: Path, *, strict: bool = False) -> Path:
    """``path.resolve(strict=strict)``, through the open listing view when there is one."""
    view = _LISTING_VIEW.get()
    if view is None:
        return _resolve_whole(path, strict)
    return view.resolve(path, strict=strict)


def _edition_skill_roots() -> list[Path]:
    """Return edition-contributed SKILL.md source roots (CPP seam).

    Reads ``McpToolingProvider.extra_skills()`` fail-closed through
    ``safe_context_call`` (public Default: ``[]``), so on a vanilla OSS install
    there are no roots to discover and the edition skill helpers below
    return "nothing found" rather than globbing a hardcoded home-dir tree.
    Deferred import (sel.py pattern) so this module never imports the platform
    package at module load.
    """
    from kiro_crew.platform.context import current_context, safe_context_call

    roots: list[Path] = safe_context_call(
        lambda: list(current_context().mcp_tooling.extra_skills()),
        fallback_factory=list,
        log_message="extra_skills lookup failed; using none",
    )
    return [Path(r) for r in roots]


def _canonical_skill_roots() -> list[Path]:
    """Skill roots the CORE owns and keys under its own prefixes.

    ``extra_skills()`` legitimately advertises some of these — the data home and
    ``~/.kiro/skills`` — so the loader indexes them. They must not ALSO be
    searched or keyed as ``package/``, or one file gets two identities and a
    ``package/<name>`` request can be answered with the user's own editable skill.

    State-free on purpose, so every consumer gets the exclusion by default;
    ``<project>/.kiro/skills`` needs a chat slot and is added by the caller that
    has one.
    """
    out: list[Path] = [Path.home() / ".kiro" / "skills", skills_dir()]
    try:
        # ``resolve()``, not just ``expanduser()``: a RELATIVE extra_paths entry
        # would otherwise key the catalog by a relative root, and the persisted
        # ``skill://`` URI would then resolve against whatever cwd the next
        # kiro-cli session starts in — silently loading a different skill, or
        # none. A skill root must be a stable absolute location.
        extra_paths = KiroCrewConfig.load().skills.extra_paths
    except Exception:
        logger.debug("failed to load extra skill paths from config", exc_info=True)
        return out
    for p in extra_paths:
        # Per entry: one unresolvable entry is skipped, not every root after it.
        try:
            out.append(Path(p).expanduser().resolve())
        except (OSError, RuntimeError, ValueError):
            logger.debug("skipping an unresolvable extra skill path", exc_info=True)
    return out


def _path_identity(path: Path) -> Path:
    r"""*path* resolved and spelled one way, for comparing and naming roots and files.

    Windows' ``Path.resolve()`` keeps a ``\\?\`` prefix it was given, so a root and
    its extended-length spelling would otherwise read as two places. Raises what
    ``resolve()`` raises.
    """
    return platform_compat.strip_extended_length_prefix(listing_resolve(path))


def _resolved_set(paths: Iterable[Path]) -> set[Path]:
    """Resolved forms of *paths*, skipping any that cannot be resolved.

    ``Path.resolve()`` raises ``RuntimeError`` (not ``OSError``) on a symlink
    loop, so both are caught: an unresolvable root simply does not participate in
    identity comparisons.
    """
    out: set[Path] = set()
    for p in paths:
        try:
            out.add(_path_identity(p))
        except (OSError, RuntimeError):
            continue
    return out


def _edition_package_roots(canonical: set[Path] | None = None) -> list[Path]:
    """Edition roots that are genuinely ``package/`` territory.

    The single source of truth for "which advertised roots are package roots",
    shared by key enumeration and path resolution — if those two disagree, the
    catalog offers a key the resolver refuses, or worse resolves to a file the
    catalog never listed.

    An unresolvable root is KEPT: it cannot be compared for identity, and
    dropping it would silently remove a root that is otherwise served.
    """
    owned = set(canonical) if canonical is not None else _resolved_set(_canonical_skill_roots())
    out: list[Path] = []
    for root in _edition_skill_roots():
        try:
            resolved = _path_identity(root)
        except (OSError, RuntimeError):
            out.append(root)
            continue
        if resolved in owned:
            continue
        owned.add(resolved)
        out.append(root)
    return out


def _dedupe_resolved(paths: list[Path]) -> list[Path]:
    """Collapse paths that resolve to the same file, preserving order.

    One skill is routinely reachable through two roots — an edition may advertise
    both a directory and a symlink into it — and that is NOT an ambiguity. Only
    distinct FILES are.

    ``platform_compat.resolve_refusing_loops`` raises ``RuntimeError`` (not
    ``OSError``) on a symlink loop, and a looping ``SKILL.md`` is yielded by
    ``glob`` because a literal pattern matches the dirent without following it.
    Catching only ``OSError`` would turn that into a 500 on a browser-triggered
    request, so an unresolvable path is skipped instead: it cannot be read anyway.
    """
    out: list[Path] = []
    seen: set[Path] = set()
    for p in paths:
        try:
            key = platform_compat.strip_extended_length_prefix(
                platform_compat.resolve_refusing_loops(p)
            )
        except (OSError, RuntimeError):
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def package_root_qualifier(root: Path) -> str | None:
    """A stable token naming *root*, for ``package/<qualifier>:<rel>`` keys.

    Two package roots can bundle the same relative path, and ``package/<rel>``
    then names two files. The qualifier picks one root. It is a digest of the
    root's canonical path, so an alias of a root (its Windows extended-length
    spelling included) shares its token, the token survives restarts and
    unrelated installs, and it never carries ``:``, ``/`` or a glob character.
    ``None`` when the root cannot be canonicalised.
    """
    try:
        basis = os.fsencode(str(_path_identity(root)))
    except (OSError, RuntimeError, ValueError):
        return None
    return hashlib.blake2b(basis, digest_size=_PACKAGE_QUALIFIER_BYTES).hexdigest()


def resolved_skill_file(raw: object) -> Path | None:
    """The canonical ``SKILL.md`` a listed row's ``path`` names, or ``None``.

    A row may carry the skill directory instead of the file. Two rows naming one
    file through a root and its alias compare equal here.
    """
    if not raw:
        return None
    try:
        path = Path(str(raw))
        if path.is_dir():
            path = path / "SKILL.md"
        return _path_identity(path)
    except (OSError, RuntimeError, ValueError):
        return None


def fold_package_keys(per_root: list[tuple[Path, dict[str, Path]]]) -> dict[str, Path]:
    """Merge per-root ``package/<rel>`` catalogs, qualifying keys that collide.

    A key one distinct file claims stays as it is. A key two or more distinct
    files claim is replaced by one ``package/<qualifier>:<rel>`` key per copy,
    because :func:`_resolve_package_skill_path` refuses the bare key for it. A
    root with no qualifier drops its colliding copy rather than share a key.
    """
    claims: dict[str, list[tuple[Path, Path]]] = {}
    for root, entries in per_root:
        for key, skill_md in entries.items():
            claims.setdefault(key, []).append((root, skill_md))
    out: dict[str, Path] = {}
    for key, copies in claims.items():
        distinct: dict[Path, tuple[Path, Path]] = {}
        for root, skill_md in copies:
            try:
                distinct.setdefault(_path_identity(skill_md), (root, skill_md))
            except (OSError, RuntimeError):
                continue
        if len(distinct) == 1:
            out[key] = next(iter(distinct.values()))[1]
            continue
        rel = key[len("package/") :]
        for root, skill_md in distinct.values():
            qualifier = package_root_qualifier(root)
            if qualifier is not None:
                out.setdefault(f"package/{qualifier}:{rel}", skill_md)
    return out


def _resolve_package_skill_path(name: str, canonical: set[Path] | None = None) -> Path | None:
    """Find SKILL.md for an edition-contributed skill by its key remainder.

    Searched over the ``package/`` territory of the edition skill roots
    (:func:`_edition_package_roots`) — NOT every advertised root. A root the core
    already keys as ``kiro-user/`` or unprefixed is excluded, so a
    ``package/<name>`` request can never be answered with the user's own editable
    skill; *canonical* lets a caller that knows the active project add
    ``<project>/.kiro/skills`` to that exclusion.

    Two layouts are supported, in precedence order:

    1. ``<root>/<name>/SKILL.md`` — *name* is the path relative to the root, which
       is how a row keyed ``package/<rel>`` addresses its file.
    2. ``<root>/<pkg>/<name>/SKILL.md`` — *name* is a leaf under some package
       directory, for an edition that keys rows by leaf.

    An exact relative-path hit wins over a nested leaf hit. Within a tier, two
    DISTINCT files matching is a genuine ambiguity — the same relative path
    bundled by two packages — so an unqualified *name* returns ``None`` and logs
    instead of picking one. Serving an arbitrary one of the two looks completely
    successful and shows the wrong skill's content, which is the failure mode
    worth being loud about. ``<qualifier>:<rel>`` (see
    :func:`package_root_qualifier`) searches only the root that qualifier names,
    which is how each colliding copy stays addressable.
    """
    qualifier, name = split_package_key(name)
    roots = _edition_package_roots(canonical)
    if qualifier is not None:
        roots = [r for r in roots if package_root_qualifier(r) == qualifier]
    exact: list[Path] = []
    nested: list[Path] = []
    for root in roots:
        exact.extend(root.glob(f"{name}/SKILL.md"))
        nested.extend(root.glob(f"*/{name}/SKILL.md"))
    for tier, label in ((exact, "relative path"), (nested, "leaf name")):
        candidates = _dedupe_resolved(tier)
        if len(candidates) == 1:
            return candidates[0]
        if candidates:
            logger.warning(
                "edition skill %r matches %d distinct files by %s (%s); refusing "
                "to guess — address one copy as package/<qualifier>:<path>",
                name,
                len(candidates),
                label,
                ", ".join(sorted(str(p) for p in candidates)),
            )
            return None
    return None


# The ONE key prefix whose leaf skill directory may be a symlink pointing
# anywhere. Editions install ``~/.kiro/skills/<name>`` as a link to their own
# tree (AIM ``--local`` and friends), so refusing it there would 404 a shape
# people actually run. Under every other prefix a leaf that resolves outside its
# root is admitted only when it lands in an app skill provider root (see
# :func:`_leaf_is_contained`), because an unconstrained leaf link is a
# whole-filesystem read primitive: ``<project>/.kiro/skills/x -> /etc`` would
# serve /etc through the tree and file endpoints. ``is_sensitive_path`` is no
# backstop for that — it is a $HOME-anchored credential denylist, not a
# containment check.
LEAF_SYMLINK_PREFIX = "kiro-user/"


def _path_at_or_under(path: Path, root: Path) -> bool:
    """Whether *path* IS *root* or sits under it. Both must be resolved.

    Windows' extended-length prefix is folded off both first: two separate resolves
    can disagree on it, and the lone prefix would read as an escape.
    """
    from kiro_crew.platform_compat import strip_extended_length_prefix

    path = strip_extended_length_prefix(path)
    root = strip_extended_length_prefix(root)
    return path == root or root in path.parents


def _unc_share(path: str) -> str | None:
    r"""The network share a Windows *path* may reach, or ``None`` for a local path.

    Judged fail-closed, as :func:`kiro_crew.hooks.is_unc_shape` judges a ``\\?\`` path and
    here a ``\\.\`` path too: the device namespace holds aliases of a share
    (``\\?\GLOBALROOT\Device\Mup\...``, ``\\.\Global\UNC\...``) that no list of
    spellings covers. So a path led by two separators of either style may reach one
    unless it is a local drive's device path (``\\?\C:\x``, ``\\.\C:\x``).
    ``\\server\share\x``, ``//server/share/x``, ``\\?\UNC\server\share\x`` and
    ``\\.\UNC\server\share\x`` answer ``\\server\share``, lowercased. Any other device
    path answers ``""``, a share no root is on, and so does one whose ``..`` climbs past
    its drive or share: Windows folds a device path's ``..`` up to the device prefix
    (``\\.\C:\..\GLOBALROOT\...``). A drive (``C:\x``, ``C:x``), a root (``\x``,
    ``\??\UNC\...`` included, since a join keeps the root's drive) and a relative path
    are local.
    """
    spelled = path.replace("/", "\\")
    if not spelled.startswith("\\\\"):
        return None
    head, *parts = spelled[2:].split("\\")
    if head not in ("?", "."):
        return f"\\\\{head}\\{parts[0] if parts else ''}".lower()
    drive = parts[0] if parts else ""
    unc = len(parts) > 2 and drive.upper() == "UNC"
    depth = 0
    for part in parts[3 if unc else 1 :]:
        if part == "..":
            depth -= 1
            if depth < 0:
                return ""
        elif part not in ("", "."):
            depth += 1
    if drive[1:] == ":" and drive[0].isascii() and drive[0].isalpha():
        return None
    return f"\\\\{parts[1]}\\{parts[2]}".lower() if unc else ""


def _names_another_share(rel: str, root: Path) -> bool:
    """Whether, on Windows, *rel* may reach a network share that *root* is not on.

    Joined onto *root*, such a value replaces it, so a stat of the join would reach
    that share's host before the containment check refuses the path. The callers
    refuse it first, with the 404 that check gives when the share does not answer.
    *root* is compared as given and resolved, since a mapped drive resolves to its
    share; nothing is called on *rel*. A drive or local device value is not refused
    here.
    """
    share = _unc_share(rel) if os.name == "nt" else None
    if share is None:
        return False
    if not share:
        return True
    if share == _unc_share(str(root)):
        return False
    try:
        return share != _unc_share(str(root.resolve()))
    except (OSError, RuntimeError):
        return True


def _declared_app_skill_dirs(resolved: Path) -> list[Path]:
    """The skill directories the app OWNING *resolved* declares, resolved.

    ``apps.bridges._register_skills`` links ``app_root / p`` for each ``p`` in
    that app's ``manifest.skills``, so this is the exact set of targets a skills
    link can legitimately have. Read through ``bridges._registration_source``,
    which for a shipped builtin is the immutable package copy rather than
    mutable installed metadata. Empty — admitting nothing — when *resolved* names
    no app, the app declares no skills, or its manifest cannot be read.
    """
    from kiro_crew.apps.execution import shipped_builtin_app_name_at

    # A shipped builtin is found by the package root it resolves into: its
    # directory name need not match its manifest name.
    app_name = shipped_builtin_app_name_at(resolved) or ""
    roots = [] if app_name else _trusted_skill_roots()
    for root in roots:
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            continue
        parts = rel.parts
        # ``<data home>/apps/<app>/…`` and the package's
        # ``<kiro_crew>/apps/builtins/<app>/…``.
        if parts[:2] == ("apps", "builtins") and len(parts) > 2:
            app_name = parts[2]
        elif parts:
            app_name = parts[0]
        if app_name:
            break
    if not app_name:
        return []
    try:
        from kiro_crew.apps import bridges  # deferred: heavy import chain

        manifest, app_root = bridges._registration_source(app_name)
    except Exception:  # noqa: BLE001 — an unreadable app admits nothing
        logger.debug("app skill sources unavailable for %r", app_name, exc_info=True)
        return []
    if manifest is None:
        return []
    out: list[Path] = []
    for declared in getattr(manifest, "skills", []) or []:
        try:
            out.append((app_root / str(declared)).resolve(strict=True))
        except (OSError, RuntimeError):
            continue
    return out


def _leaf_is_contained(resolved: Path, root_resolved: Path, prefix_allows_link: bool) -> bool:
    """Whether a RESOLVED skill directory may be served under its root.

    Inside the root is always fine. Outside it, two sources are legitimate and
    nothing else is:

    * the prefix in :data:`LEAF_SYMLINK_PREFIX`, where an edition installs
      ``~/.kiro/skills/<name>`` as a link into its own tree;
    * a directory an app DECLARES as a skill — ``apps.bridges._register_skills``
      links each one into the kirocrew skills root (namespaced AND flat) with the
      target in the app's own tree, so those land outside the root by
      construction.

    The declared directories, NOT the app's root: an app tree also holds that
    app's data, tokens and rendered configs, and ``<root>/x -> <app>/data`` must
    not serve them. Taking the set from the manifest the bridge registers from is
    what keeps the browse side from admitting more than the bridge links.
    """
    if _path_at_or_under(resolved, root_resolved):
        return True
    if prefix_allows_link:
        return True
    return any(
        _path_at_or_under(resolved, declared) for declared in _declared_app_skill_dirs(resolved)
    )


def _resolve_skill_root(name: str, state: DashboardState, session_key: str = "") -> Path | None:
    """Return the absolute skill directory for *name*, or None.

    Accepts the same nested-name scheme used by the existing skill API:
    - ``foo`` → ``~/.kiro/crew/skills/foo``
    - ``utils/tiny-url`` → ``~/.kiro/crew/skills/utils/tiny-url``
    - ``package/<skill>`` → resolved via _resolve_package_skill_path() lookup
    - ``kiro-user/<skill>`` → ``~/.kiro/skills/<skill>``
    - ``kiro-org/<skill>``, ``kiro-cloud/<skill>`` → Kiro cloud's replica
      (:func:`kiro_crew.kiro_cloud_skills.replica_skill_roots`)
    - ``kiro-workspace/<skill>`` → ``<project>/.kiro/skills/<skill>``

    *session_key* scopes ``kiro-workspace/`` to the requesting chat slot's
    project. Without it, resolution falls back to the single project shared by
    every slot — and fails closed to ``None`` when open slots disagree, since
    guessing could read the wrong checkout.

    The returned path is always under one of the allowed roots — paths
    that try to escape via ``..`` or symlinks are rejected. The single
    exception is a ``kiro-user/`` leaf symlink; see
    :data:`LEAF_SYMLINK_PREFIX`.
    """
    from kiro_crew.kiro_cloud_skills import REPLICA_KEY_PREFIXES, replica_skill_roots

    if not name or ".." in name or name.startswith("/"):
        return None
    # Only the edition-install prefix may resolve to a leaf outside its root.
    allow_leaf_symlink = name.startswith(LEAF_SYMLINK_PREFIX)
    if name.startswith("kiro-user/"):
        rel = name[len("kiro-user/") :]
        root = Path.home() / ".kiro" / "skills"
    elif name.startswith(REPLICA_KEY_PREFIXES):
        # Kiro cloud's skills, read-only (``kiro_cloud_skills``). No tree while KAS
        # syncs the replica or its state is unreadable: then the key resolves to
        # nothing, as an uninstalled skill's does.
        cloud = next(
            (
                (name[len(source) + 1 :], tree)
                for source, tree in replica_skill_roots()
                if name.startswith(f"{source}/")
            ),
            None,
        )
        if cloud is None:
            return None
        rel, root = cloud
    elif name.startswith("kiro-workspace/"):
        rel = name[len("kiro-workspace/") :]
        # NOT trust-gated, deliberately: reading a SKILL.md is how the operator
        # decides whether to grant trust in the first place, so requiring the
        # grant to view the file would make the consent decision blind. The
        # boundary that matters -- an unconsented project skill never reaching the
        # agent's context -- is enforced in SkillsLoader. Uses the permissive
        # resolver so the documented keyless single-project fallback and the
        # two-project behaviour stay as they are.
        proj = active_project_dir(state, session_key)
        if proj is None:
            return None
        root = proj / ".kiro" / "skills"
    elif name.startswith("package/"):
        # Locate via existing helper (sync version). The active project's
        # ``.kiro/skills`` joins the canonical exclusion here because this caller
        # is the one that knows the chat slot.
        pkg_rel = name[len("package/") :]
        canonical = _resolved_set(_canonical_skill_roots())
        proj = active_project_dir(state, session_key)
        if proj is not None:
            canonical |= _resolved_set([proj / ".kiro" / "skills"])
        path = _resolve_package_skill_path(pkg_rel, canonical)
        if not path:
            return None
        candidate = path.parent
        if is_sensitive_path(str(candidate)):
            return None
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            return None
        # Re-check the *resolved* target — a symlink within the package path could
        # point at a sensitive location that the unresolved check missed
        # (consistent with the kirocrew/kiro branches below).
        if is_sensitive_path(str(resolved)):
            return None
        # Leaf containment, as the shared block below applies it to every other
        # prefix: the resolved skill directory must sit at or under one of the
        # package roots it was searched in. This branch returns early, so the
        # check belongs here too — an edition packager can plant
        # ``<edition-root>/x -> /outside`` exactly like any other root, and
        # ``package/`` carries no leaf-symlink allowance. An unresolvable root
        # contains nothing, so a leaf found only through one fails closed.
        package_roots = _resolved_set(_edition_package_roots(canonical))
        if not any(_path_at_or_under(resolved, r) for r in package_roots):
            return None
        return resolved
    else:
        # ``kirocrew`` skills live under the active config home, which honors
        # KIROCREW_HOME (e.g. isolated dev gateways).  Hardcoding
        # ``~/.kirocrew`` here would 404 every skill in a KIROCREW_HOME-isolated
        # deployment even though SkillsLoader (the GET /api/skills source)
        # resolves them correctly.
        rel = name
        # Reject empty, traversal, absolute, and home-expansion inputs before
        # any filesystem probing. pathlib collapses ``Path(root) / "/etc"`` to
        # ``/etc`` (absolute RHS overrides the base), so an un-rejected absolute
        # or ``~`` prefix would let _probe() run is_dir() on arbitrary paths
        # before the containment check. On Windows a value that may reach a
        # network share (_unc_share) does the same; it replaces every root alike,
        # so it is checked against the first one.
        if (
            not rel
            or ".." in rel
            or rel.startswith("/")
            or rel.startswith("~")
            or _names_another_share(rel, skills_dir())
        ):
            return None
        # Root precedence must match SkillsLoader.load_skill(): kirocrew ->
        # user extra_paths -> edition skill roots (lowest). Otherwise the tree
        # endpoint could display a different directory than load_skill() reads.
        roots = [skills_dir()]
        try:
            extra_paths = KiroCrewConfig.load().skills.extra_paths
        except Exception:
            logger.debug("failed to load extra skill paths from config", exc_info=True)
            extra_paths = []
        for p in extra_paths:
            # Per entry: one unexpandable ``~user`` must not drop every extra root.
            try:
                roots.append(Path(p).expanduser())
            except (OSError, RuntimeError, ValueError):
                logger.debug("skipping an unresolvable extra skill path", exc_info=True)
        roots.extend(_edition_skill_roots())

        def _probe(r: Path) -> bool:
            try:
                return (r / rel).is_dir()
            except OSError:
                return False

        root = next((r for r in roots if _probe(r)), skills_dir())
    if _names_another_share(rel, root):
        # The prefixed remainders above, before the first stat of the join.
        return None
    candidate = root / rel
    if not candidate.is_dir():
        return None
    if is_sensitive_path(str(candidate)):
        return None
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        # ``RuntimeError`` is what a symlink loop raises on some CPythons, and a
        # standing loop is already filtered by ``is_dir()`` above — so what
        # reaches here is a leaf that BECAME one after that check. Either way the
        # skill is refused; this function answers a request and must not turn an
        # unresolvable name into a 500.
        return None
    # Containment + symlink policy.  Skills can be nested under category
    # directories (``utils/multi-badger`` → ``<root>/utils/multi-badger``), so
    # the candidate's *parent* must resolve to a location at or under the
    # trusted root — that is what rejects a symlinked *intermediate* directory
    # which would let ``a/b`` escape the tree.
    #
    # The LEAF is held to the same rule, with the two documented exceptions in
    # :func:`_leaf_is_contained` — the edition-install prefix, and an app skill
    # provider root. Otherwise a parent-only check is an escape, so the resolved
    # target itself must be inside the root. That target is finally checked
    # against the sensitive-path list, which narrows the exceptions but does not
    # bound them.
    try:
        parent_resolved = candidate.parent.resolve(strict=True)
        root_resolved = root.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not _path_at_or_under(parent_resolved, root_resolved):
        return None
    if not _leaf_is_contained(resolved, root_resolved, allow_leaf_symlink):
        return None
    if is_sensitive_path(str(resolved)):
        return None
    return resolved
