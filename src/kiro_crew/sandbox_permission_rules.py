"""kiro-cli's permission rule files, read-only in the OS sandbox while their fence is on.

``mcp.protect_kiro_permission_rules`` (off by default) refuses the agent's file-edit
tools on the rule files kiro-cli and KAS read by themselves: ``permissions.yaml`` and
``permissions.json`` in ``settings`` and the ``workspace-roots`` folder
(``security.paths._permission_rule_rows``, read at each call; a config read that cannot
establish the owner's choice keeps the fence on). While the fence is on, each of the same
names that is absent or of the kind kiro-cli reads there (on Linux, a ``workspace-roots``
with no filesystem mounted below it) is sealed read-only for every sandboxed child too,
so a command the agent runs cannot write it either. Each launch
reads the fence once (:func:`fenced_leaves`): ``sandbox_argv.namespace_argv`` before its
pre-spawn passes record identities, ``sandbox_argv._live_plan_host`` for a Seatbelt
spawn. From that reading the Linux seal gets its names
(:func:`materialize_permission_rules`) and :func:`permission_rule_targets` joins
kiro-cli's other trusted files (``PlanHost.kiro_agents_targets``), and both launchers
seal them, with their parents guarded against rename. While it is off, nothing here adds
a target or creates a name.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from kiro_crew.terminal_safe import safe_terminal_line

# Logged under the sandbox's name, which operator log filters and the tests' caplog
# scopes key on.
logger = logging.getLogger("kiro_crew.sandbox")

#: What kiro-cli writes to a new ``permissions.yaml`` before its first rule: no rules,
#: which kiro-cli, KAS and Kiro Crew's own readers find none in. While it exists the
#: engine reads it, not a ``permissions.json`` beside it.
_EMPTY_RULES_DOCUMENT = b"rules: []\n"

#: Where the gateway reads the mounts of its own namespace, the ones a Linux launch
#: inherits locked.
_MOUNTINFO = "/proc/self/mountinfo"


def fenced_leaves() -> list[str]:
    """The fenced ``$HOME``-relative leaves, or ``[]`` while the fence is off. One launch
    reads it once and hands that list to :func:`permission_rule_targets` and, on Linux,
    to :func:`materialize_permission_rules`."""
    # Call-time import: the security paths load above the sandbox owners.
    from kiro_crew.security import paths

    return list(paths._permission_rule_rows())


def _spelled(raw: str) -> str | None:
    """``raw``, anchored to the working directory when relative, with its ``.`` and ``..``
    parts collapsed as text, or its resolved path when that text names another directory
    (a ``..`` right after a link). ``None`` for a relative ``raw`` with no working
    directory."""
    if not os.path.isabs(raw):
        try:
            raw = os.path.join(os.getcwd(), raw)
        except OSError:
            return None
    lexical = os.path.normpath(raw)
    resolved = os.path.realpath(raw)
    return lexical if os.path.realpath(lexical) == resolved else resolved


def _kiro_homes() -> list[str]:
    """kiro-cli's home as the sandbox spells it: ``~/.kiro``, and ``KIRO_HOME`` resolved
    and, for an accepted override, as written (a relative one anchored to the working
    directory, and left out without one). Each is absolute and names the directory it
    resolves to, never another one. Never raises."""
    from kiro_crew.config.paths import kiro_home

    homes: list[str | None] = []
    try:
        homes.append(_spelled(str(Path.home() / ".kiro")))
        home = kiro_home()
        homes.append(_spelled(str(home)))
        override = os.environ.get("KIRO_HOME")
        if override and Path(override).expanduser().resolve() == home:
            homes.append(_spelled(os.path.expanduser(override)))
    except Exception:  # pragma: no cover - defensive; a spawn must not fail on this
        logger.debug("could not resolve kiro-cli's home for the rule seal", exc_info=True)
    return [home for home in dict.fromkeys(homes) if home is not None]


def _of_its_kind(spelling: str) -> bool:
    """Whether ``spelling`` is absent (its lookup ends in ENOENT; one through a regular
    file is left out like another kind) or the kind kiro-cli reads there: a folder for
    ``workspace-roots``, a regular file for a rule file. Warns when it is not."""
    folder = os.path.basename(spelling) == "workspace-roots"
    try:
        mode = os.stat(spelling).st_mode  # follows a link: its target's kind
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        mode = 0
    if (stat.S_ISDIR if folder else stat.S_ISREG)(mode):
        return True
    logger.warning(
        "not sealing %s read-only: it is not %s",
        safe_terminal_line(spelling),
        "a folder" if folder else "a regular file",
    )
    return False


def permission_rule_targets(leaves: Sequence[str]) -> list[str]:
    """Each of *leaves* (:func:`fenced_leaves`) under every kiro home spelling, or ``[]``
    for none, with its resolved path beside it (Seatbelt matches that one) when the
    spelling reaches that path or a lookup there ends in nothing (ENOENT). A leaf that
    exists as another kind than kiro-cli reads there, or whose lookup fails another way
    (a path through a file), is left out, its resolved path too. So is a
    ``workspace-roots`` folder with a filesystem mounted below it (``_MOUNTINFO``), since
    the Linux launcher's non-recursive seal cannot cover a mount it inherits locked.
    Never raises."""
    # Each leaf is a ``/``-separated constant under ``.kiro/``: cut the prefix as text and
    # take its parts as a POSIX path, so no part of this asks for the working directory (a
    # deleted one must not fail a spawn).
    parts_of = [PurePosixPath(leaf.removeprefix(".kiro/")).parts for leaf in leaves]
    spellings = [
        os.path.join(home, *parts)
        for home in (_kiro_homes() if parts_of else [])
        for parts in parts_of
    ]
    spellings = [spelling for spelling in spellings if _of_its_kind(spelling)]
    mountinfo: bytes | None = None
    for spelling in tuple(spellings):
        if os.path.basename(spelling) != "workspace-roots" or not os.path.isdir(spelling):
            continue
        # Call-time import, as the mount sweep makes: the launcher's own mountinfo reader.
        from kiro_crew.sandbox_launcher_program import _mount_points_below

        if mountinfo is None:
            try:
                with open(_MOUNTINFO, "rb") as fh:
                    mountinfo = fh.read()
            except OSError:  # no mount list (macOS): nothing is mounted below it
                mountinfo = b""
        try:
            below = _mount_points_below(os.fsencode(os.path.realpath(spelling)), mountinfo)
        except (OSError, ValueError):  # pragma: no cover - defensive
            continue
        if below:
            logger.warning(
                "not sealing %s read-only: a filesystem is mounted below it",
                safe_terminal_line(spelling),
            )
            spellings.remove(spelling)
    for spelling in tuple(spellings):
        try:
            resolved = os.path.realpath(spelling)
        except (OSError, ValueError):  # pragma: no cover - defensive
            continue
        # A link through a missing folder and then ``..`` resolves, as text, onto a path
        # the link does not reach, one that can exist or run through a file: kept only
        # when a lookup there ends in nothing (ENOENT).
        if not os.path.exists(spelling):
            try:
                os.lstat(resolved)
                continue
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                continue
        spellings.append(resolved)
    return list(dict.fromkeys(spellings))


def materialize_permission_rules(leaves: Sequence[str]) -> None:
    """Give the Linux seal a name to bind while the fence is on, that is while *leaves*
    (from :func:`fenced_leaves`) is not empty; for ``[]`` nothing is created.

    The namespace launcher seals only a name that exists. Under each kiro home that
    exists, an absent ``workspace-roots`` folder is created (0o700), and so is
    ``settings/permissions.yaml`` holding :data:`_EMPTY_RULES_DOCUMENT` when neither
    rule file name exists, a link counting as existing (``settings`` is made 0o700 when
    missing). A name that exists, a link included, is never touched. The file is published whole
    (``sandbox_seals._publish_empty_ceiling``), so a failed write leaves no file. Never
    raises: a name that cannot be created is logged and left unsealed for this spawn,
    and the file-edit tools stay refused on it either way.
    """
    from kiro_crew.sandbox_seals import _publish_empty_ceiling

    if not leaves:
        return
    for home in _kiro_homes():
        if not os.path.isdir(home):
            continue
        settings = os.path.join(home, "settings")
        names = [os.path.join(home, "workspace-roots")]
        if not any(
            os.path.lexists(os.path.join(settings, name))
            for name in ("permissions.yaml", "permissions.json")
        ):
            names.append(os.path.join(settings, "permissions.yaml"))
        for name in names:
            try:
                if os.path.lexists(name):
                    continue
                if name.endswith(".yaml"):
                    if not os.path.lexists(settings):
                        os.mkdir(settings, 0o700)
                    if _publish_empty_ceiling(name, settings, _EMPTY_RULES_DOCUMENT):
                        continue
                    if not os.path.lexists(name):
                        raise OSError(0, "the write failed")
                else:
                    os.mkdir(name, 0o700)
            except FileExistsError:
                continue
            except OSError as exc:
                logger.warning(
                    "could not create %s to seal it read-only: %s",
                    safe_terminal_line(name),
                    exc.strerror or exc,
                )
