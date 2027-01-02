"""Data-home and workspace locations derived from ``config_dir()`` at call time.

The pure primitives live in the leaf :mod:`kiro_crew.config.paths`. An owner of the
:mod:`kiro_crew.config.loader` facade; it never imports the facade.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import stat as _stat
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.atomic_write import retry_read_sharing_window
from kiro_crew.config import loosening_provenance
from kiro_crew.config.paths import (
    _WORKSPACE_DIR_NAME,
    OUTBOX_DIR_NAME,
    _default_workspace_base,
    _safe_dir_name,
    config_dir,
    config_package_dir,
)
from kiro_crew.user_json import strip_utf8_bom

if TYPE_CHECKING:
    from kiro_crew.config.sections import WorkspaceConfig

logger = logging.getLogger("kiro_crew.config.loader")


def _workspace_dir_file() -> Path:
    """Return the path to the saved workspace_dir file, respecting KIROCREW_HOME."""
    return config_dir() / "workspace_dir"


def normalize_workspace_path(raw: str) -> Path:
    """Drop ONE symmetric outer quote pair (keeping its inside verbatim), expand ``~``."""
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        raw = text[1:-1]
    try:
        return Path(raw).expanduser()
    except RuntimeError:  # ``~unknown-user``: stays relative, so callers fall back
        return Path(raw)


def _resolve_workspace_root(root: Path, *, create: bool = True) -> Path:
    """Realpath-normalize a workspace root, by default after ensuring it exists.

    On hosts with a symlinked ``$HOME``/workspace path (e.g. ``/home/<u> ->
    /local/home/<u>``, ``/home/<u>/workplace -> /workplace/<u>``) the symlink-form
    root and its resolved form name the same directory via different strings. The
    per-session work_dir built from this root is passed as the spawn cwd and
    persisted as ``cwd`` in session_map.json. If the stored cwd is the symlink form
    while the transcript is written under the resolved form, cold resume misses and
    silently falls back to a fresh session.

    Normalizing here, at the single source, makes the SAME resolved path flow into
    spawn cwd and the persisted session_map cwd so write and resume always agree.
    This mirrors the existing ``os.path.realpath`` in ``default_project_dir``.

    ``create=False`` is for a read-only caller (the doctor) that must not leave a
    workspace tree behind on a host where no gateway ever ran; realpath of a
    missing path resolves the components that do exist.
    """
    if not root.is_absolute():
        # A relative root would be created under whatever CWD this process has.
        logger.warning("workspace root %r is not absolute; using the default", str(root))
        root = _default_workspace_base() / _WORKSPACE_DIR_NAME
    if create:
        try:
            _create_workspace_root(root)
        except (FileExistsError, NotADirectoryError) as exc:
            blocker = _first_non_directory_on_path(root)
            if blocker is None:
                raise
            raise NotADirectoryError(
                errno.ENOTDIR, _workspace_blocker_message(root, blocker), str(blocker)
            ) from exc
    return Path(os.path.realpath(str(root)))


def _create_workspace_root(root: Path) -> None:
    """Make sure *root* exists; on Windows a new root outside the profile gets its own list.

    Outside the profile a new folder inherits whatever its parent grants (a secondary
    NTFS drive gives ``Authenticated Users: Modify``), and the session folders and the
    outbox made in the root inherit from it. So there the root itself is made by
    :func:`platform_compat.mkdir_with_user_entry`: on Python 3.12.4 and later its own
    protected list (SYSTEM, Administrators, its owner and, when a list naming this user
    can be built, this user) is set in the create call, so no list is written by path
    afterwards. A FAT or exFAT drive keeps no access list, so a root there is open as
    before. A root that already exists is left as it is; a root under the profile,
    the folders above the root and every POSIX root are made as before.
    """
    if platform_compat.IS_POSIX:
        root.mkdir(parents=True, exist_ok=True)
        return
    if "\x00" in str(root):  # the Windows create call would stop at the NUL; os.mkdir refuses it
        raise OSError(errno.EINVAL, "embedded null character in path", str(root))
    if root.is_dir():  # an existing root keeps its access list
        return
    if _is_under_profile(root):
        root.mkdir(parents=True, exist_ok=True)
        return
    # Windows folds ``..`` out of a path before it creates anything; the parent is taken the same way.
    Path(os.path.normpath(root)).parent.mkdir(parents=True, exist_ok=True)
    try:
        platform_compat.mkdir_with_user_entry(root)
    except OSError:
        if not root.is_dir():  # as ``Path.mkdir(exist_ok=True)``: the caller names a blocker
            raise


def _is_under_profile(path: Path) -> bool:
    try:
        home = os.path.normcase(os.path.realpath(Path.home()))
    except RuntimeError:  # no profile variable to read: nothing is under it
        return False
    try:
        return os.path.commonpath([home, os.path.normcase(os.path.realpath(path))]) == home
    except ValueError:  # on another drive
        return False


def _first_non_directory_on_path(root: Path) -> Path | None:
    """The outermost component of *root* that exists but is not a directory.

    A dangling link (``~/workplace`` pointing at a volume that is not mounted yet)
    or a plain file anywhere on the chain makes ``mkdir(parents=True)`` fail with
    an error that names a pathlib internal. This finds the component to name.
    """
    for candidate in (*reversed(root.parents), root):
        if os.path.lexists(candidate) and not candidate.is_dir():
            return candidate
    return None


def _workspace_blocker_message(root: Path, blocker: Path) -> str:
    """Name what blocks creating the workspace *root* and how to fix it."""
    if os.path.islink(blocker) and not os.path.exists(blocker):
        what = f"{blocker} is a link to {os.readlink(blocker)}, which does not exist"
        fix = "mount or create the link's target, or repair the link"
    elif os.path.islink(blocker):
        what = f"{blocker} is a link to {os.readlink(blocker)}, which is not a directory"
        fix = "repair the link"
    else:
        what = f"{blocker} exists but is not a directory"
        fix = "move that file aside"
    return (
        f"cannot create the workspace root {root}: {what}. Fix: {fix}, or set "
        "KIROCREW_WORKSPACE to another directory"
    )


def workspace_root(*, create: bool = True) -> Path:
    """Return the top-level workspace root for LLM sessions and tasks.

    Resolution order:
    1. ``KIROCREW_WORKSPACE`` env var (no subdirectory appended)
    2. Saved path in ``config_dir()/workspace_dir`` (written by ``kirocrew setup``)
    3. Platform default with ``kirocrew-workspace`` subdirectory

    Values are unquoted and ``~``-expanded; a non-absolute root is replaced by (3).
    The chosen root is realpath-normalized (see ``_resolve_workspace_root``) so
    sessions resume correctly on hosts with a symlinked home/workspace path. It is
    created unless ``create=False``, which only resolves the configured path.
    A saved root that cannot be used is replaced by (3) with a warning; when (3)
    fails too, the error names both roots.

    With nothing chosen (no override, no saved path), a default that cannot be
    created (a ``~/workplace`` link to a volume that is gone, a file in the way,
    no permission) is replaced by :func:`fallback_workspace_root` with a warning,
    so the gateway still starts. The switch holds for the rest of the process, so
    every caller, ``create=False`` included, keeps seeing one root. Nothing is
    saved: the next start uses the default again once it can be created.
    """
    override = os.environ.get("KIROCREW_WORKSPACE")
    if override:
        return _resolve_workspace_root(normalize_workspace_path(override), create=create)
    saved = _read_saved_workspace_dir(_workspace_dir_file())
    if not saved:
        if _fallen_back is not None:
            return _resolve_workspace_root(_fallen_back, create=create)
        # Choosing the default can fail too: the macOS probe of /Volumes/workplace
        # raises when /Volumes cannot be searched.
        default: Path | str = "the default workspace root"
        try:
            default = _default_workspace_base() / _WORKSPACE_DIR_NAME
            return _resolve_workspace_root(default, create=create)
        except OSError as exc:
            if not create:
                raise
            return _fall_back_from(default, exc)
    saved_root = normalize_workspace_path(saved)
    try:
        return _resolve_workspace_root(saved_root, create=create)
    except OSError as exc:
        # A saved root that cannot be resolved or created (a component is a
        # file, a permission refusal, a volume not mounted yet) falls back to
        # the default, so a bad saved path alone never stops the gateway.
        saved_error = exc
    default = _default_workspace_base() / _WORKSPACE_DIR_NAME
    try:
        root = _resolve_workspace_root(default, create=create)
    except OSError as exc:
        # Neither root leaves a workspace to run in, so this stays an error. It
        # keeps the default's own type, so a caller's ``except`` still matches.
        raise type(exc)(
            exc.errno,
            f"cannot use the saved workspace root {saved_root} ({saved_error}) or the "
            f"default {default} ({exc})",
        ) from exc
    logger.warning(
        "the saved workspace root %s cannot be used (%s); using the default %s",
        saved_root,
        saved_error,
        root,
    )
    return root


#: The fallback this process switched to, or ``None``. One value for the process, not
#: one per default path: on macOS the default's path itself changes when the volume
#: mounts, and a volume that mounts later must not move session folders, the outbox
#: or run directories while they are in use. ``create=False`` callers that match
#: paths against the root then agree with the callers that created them.
_fallen_back: Path | None = None


def fallback_workspace_root() -> Path:
    """The workspace root used when the default cannot be created: ``<data home>-workspace``.

    Beside the data home, never inside it: the essential-context guard refuses every
    path under the data home outside a memory workspace as managed state, so a
    session folder there would lose its project resources each turn. One per data
    home, so a ``KIROCREW_HOME`` override keeps its own task-run registry. The same
    spelling as ``testing.harness.harness_workspace_root``.
    """
    home = config_dir()
    return home.with_name(f"{home.name}-workspace")


#: Set beside ``KIROCREW_WORKSPACE`` when :func:`_fall_back_from` exported it, so a
#: value the person set to the same folder is never mistaken for the export.
WORKSPACE_FALLBACK_ENV = "KIROCREW_WORKSPACE_IS_FALLBACK"


def env_without_workspace_fallback(env: Mapping[str, str]) -> dict[str, str]:
    """A copy of *env* for a NEW gateway, without an inherited fallback root.

    A gateway on its fallback exports it as ``KIROCREW_WORKSPACE`` to everything it
    starts, an agent's shell included. A gateway started from there (``kirocrew
    restart``) must not read that as a root the person chose, or it would skip the
    saved root, the default and the saved-root boot wait for good. Only a value
    carrying :data:`WORKSPACE_FALLBACK_ENV` is the export; any other is kept, even one
    naming the same folder.
    """
    out = dict(env)
    if out.pop(WORKSPACE_FALLBACK_ENV, None) is None:
        return out
    value = out.get("KIROCREW_WORKSPACE")
    if value and os.path.realpath(value) == os.path.realpath(fallback_workspace_root()):
        del out["KIROCREW_WORKSPACE"]
    return out


def _fall_back_from(default: Path | str, default_error: OSError) -> Path:
    """Switch this process to :func:`fallback_workspace_root` and log it once.

    Only for an install that chose no root, so a start does not stop on a folder
    the person never picked. When the fallback fails too, the error names both
    roots and keeps the default's own type, so a caller's ``except`` still matches.
    """
    fallback = fallback_workspace_root()
    try:
        root = _resolve_workspace_root(fallback)
    except OSError as exc:
        raise type(default_error)(
            default_error.errno,
            f"cannot use the default workspace root {default} ({default_error}) or "
            f"{fallback} ({exc})",
            default_error.filename,
        ) from exc
    global _fallen_back
    if _fallen_back is None:
        _fallen_back = fallback
        # Every process this one starts from now on (MCP backends, helpers) inherits
        # the same root: a volume that mounts later must not give a child its own
        # default, or files it writes land outside this process's outbox.
        os.environ["KIROCREW_WORKSPACE"] = str(root)
        os.environ[WORKSPACE_FALLBACK_ENV] = "1"
        logger.warning(
            "Kiro Crew could not create the workspace folder %s (%s) and is using %s. "
            "To choose the folder, run `kirocrew setup` or set KIROCREW_WORKSPACE.",
            default,
            default_error,
            root,
        )
    return root


def pending_saved_workspace_root() -> Path | None:
    """The saved workspace root when it is not there yet, else ``None``.

    "Not there yet" is a saved root, with no ``KIROCREW_WORKSPACE`` override, that is
    absolute, does not exist and cannot be created, where nothing on its path is a
    plain file or a link to one: what blocks it is a dangling link (a volume that is
    not mounted yet) or an ancestor that cannot be written (a root-owned mount
    parent). Those can clear on their own; a file in the way cannot, so it answers
    ``None`` and :func:`workspace_root` falls back at once, as it always did. A root
    that exists costs one read of the saved-path file and one existence check. A root
    that can be created is created here, as :func:`workspace_root` would create it.
    """
    if os.environ.get("KIROCREW_WORKSPACE"):
        return None
    saved = _read_saved_workspace_dir(_workspace_dir_file())
    if not saved:
        return None
    root = normalize_workspace_path(saved)
    if not root.is_absolute() or os.path.exists(root):
        return None
    try:
        _resolve_workspace_root(root)
    except OSError:
        pass
    else:
        return None
    # The blocker exists by name, so one that does not exist when followed is a
    # dangling link; a plain file, or a link to one, exists either way.
    blocker = _first_non_directory_on_path(root)
    if blocker is None or not os.path.exists(blocker):
        return root
    return None


def _read_saved_workspace_dir(path: Path) -> str:
    """The path saved in *path* (``config_dir()/workspace_dir``), or ``""`` when there is none.

    The file is one hand-editable line, so a leading UTF-8 BOM (an editor's "UTF-8
    with BOM") is dropped: left in, ``str.strip`` keeps it and the path reads as
    relative, which moves the workspace. A file that is not UTF-8 or cannot be read
    reads as no saved path, with a warning, rather than raising out of every caller
    of :func:`workspace_root`. Each caller passes its own ``_workspace_dir_file()``,
    so a test patching that name where it is used still reaches the read.
    """
    if not path.is_file():
        return ""
    try:
        return strip_utf8_bom(path.read_text(encoding="utf-8")).strip()
    except UnicodeDecodeError:
        logger.warning("%s is not UTF-8; using the default workspace", path)
    except OSError as exc:
        logger.warning("%s cannot be read (%s); using the default workspace", path, exc)
    return ""


def _session_work_dir(session_key: str | None) -> Path:
    """Return a per-session subdirectory under workspace_root()."""
    root = workspace_root()
    if session_key:
        return root / _safe_dir_name(session_key)
    return root / "_default"


def outbox_dir() -> Path:
    """Return the outbox directory for agent-to-user file delivery."""
    d = workspace_root() / OUTBOX_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return config_dir() / "config.json"


def read_config_text(path: Path, *, any_depth: bool = False) -> str:
    """The text of ``config.json`` / ``config.local.json``, without a leading BOM.

    Both files are hand-edited, and an editor that saves "UTF-8 with BOM" puts a
    U+FEFF in front that ``json.loads`` refuses. The mark is dropped by
    :func:`kiro_crew.user_json.strip_utf8_bom`, the one place that already does it
    for the other user-owned JSON files. Writers keep emitting plain UTF-8, so a
    locked write removes the mark. Every in-tree reader of the live files comes
    through here (``test_config_json_bom.test_every_config_reader_tolerates_a_bom``
    pins it); readers of COPIES of them -- the pod seed and export bundles -- and
    ``agent._load_json`` strip the same mark with
    :func:`~kiro_crew.user_json.strip_utf8_bom` directly.

    A file that is not UTF-8 raises :class:`~kiro_crew.config.resolution.ConfigNotUtf8Error`,
    a ``UnicodeDecodeError`` whose text names the line and the fix. One nested too deep
    to parse raises ``json.JSONDecodeError`` here, so each reader gives it the answer it
    has for a damaged file, never a crash. *any_depth* returns that text all the same, for
    a caller that does not parse it or answers for the depth itself.
    """
    try:
        text = strip_utf8_bom(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        # Deferred: test_owner_modules_import_only_downward pins this module's imports.
        from kiro_crew.config.resolution import ConfigNotUtf8Error

        raise ConfigNotUtf8Error(path, exc) from None
    return text if any_depth else _refuse_too_deep(text)


def _refuse_too_deep(text: str) -> str:
    """*text*, unless it is nested too deep to parse; any other fault is the caller's to find."""
    try:
        json.loads(text)
    except RecursionError:
        raise json.JSONDecodeError("Nested too deep to read", "", 0) from None
    except ValueError:
        pass
    return text


def read_endorsed_config_text(path: Path, *, any_depth: bool = False) -> str:
    """:func:`read_config_text` as the loader reads the file at *path*.

    For a reader whose answer feeds sandbox or security enforcement, or the read half
    of a write: where the sandbox seals the protected leaves, a tampered, deleted or
    unreadable one reads as its gateway-endorsed copy
    (:func:`~kiro_crew.config.loosening_provenance.reconciled_bytes`), so the reader
    agrees with the load. Any other path, and every path elsewhere, reads exactly as
    :func:`read_config_text`, *any_depth* included. Raises ``FileNotFoundError`` when there
    is neither a file nor a copy to serve.
    """
    leaf = loosening_provenance.leaf_for(path)
    if leaf is None:
        return read_config_text(path, any_depth=any_depth)
    content = loosening_provenance.reconciled_bytes(
        leaf, path, lambda p: read_config_text(p, any_depth=True).encode("utf-8")
    )
    if content is None:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(path))
    text = strip_utf8_bom(content.decode("utf-8"))
    return text if any_depth else _refuse_too_deep(text)


def read_merged_config_files(*paths: Path, strict: bool = False) -> dict:
    """The config documents at *paths*, each merged over the one before.

    Never raises unless *strict*: then an absent file still contributes nothing,
    but one that cannot be read or parsed raises, for a caller that must not
    mistake a half-written file for an empty one.

    The raw counterpart of the loader's overlay for a reader that must stay off the
    config dataclass graph: callers pass ``config.json`` then ``config.local.json``
    (from their own path helpers, so a test patching those still reaches the read),
    and the whole documents merge with :func:`~kiro_crew.config.resolution._deep_merge`
    BEFORE any section is read, as the loader does, so an overlay ``"x": null``
    replaces the base section. A file that is absent, unreadable or not an object
    contributes nothing. Each file reads as the load reads it
    (:func:`read_endorsed_config_text`).
    """
    from kiro_crew.config.resolution import _deep_merge

    merged: dict = {}
    for path in paths:
        try:
            document = json.loads(read_endorsed_config_text(path))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RecursionError):
            if strict:
                raise
            continue
        if isinstance(document, dict):
            merged = _deep_merge(merged, document)
    return merged


def overlay_pins(*key_path: str) -> bool:
    """Whether ``config.local.json`` sets the key at *key_path*.

    That overlay deep-merges OVER ``config.json``, so a Settings switch that
    writes the BASE file snaps back to the overlay's value after a successful
    write. A surface reporting this can say why instead of looking broken.

    Best-effort: an unreadable, non-UTF-8 or malformed overlay reports "not
    pinned" rather than raising, matching the loader itself (it warns and marks
    the file degraded). The effective value a caller reports is authoritative
    either way. One helper rather than one per key: the shadowing mechanism is
    the overlay, not the key.
    """
    return overlay_entry(*key_path)[0]


def overlay_entry(*key_path: str) -> tuple[bool, object]:
    """``(sets, value)``: whether ``config.local.json`` sets the key at *key_path*, and to what.

    :func:`overlay_pins` with the value the overlay holds there, read the same
    best-effort way; ``value`` is ``None`` when the overlay does not set the key.
    """
    try:
        path = config_local_path()
        # Read as the load reads it, through its sharing-window retry and with no
        # is_file() check first: a deleted overlay whose endorsed copy is in force
        # still pins. FileNotFoundError (an OSError) means neither exists.
        # ValueError covers JSONDecodeError AND the UnicodeDecodeError a file
        # saved in a non-UTF-8 code page raises.
        node: object = json.loads(
            retry_read_sharing_window(lambda: read_endorsed_config_text(path), path)
        )
    except (OSError, ValueError, RecursionError):
        return False, None
    if isinstance(node, dict):
        from kiro_crew.config.resolution import _overlay_under_current_names

        node = _overlay_under_current_names(node)
    for key in key_path[:-1]:
        if not isinstance(node, dict):
            return False, None
        node = node.get(key)
    if isinstance(node, dict) and key_path[-1] in node:
        return True, node[key_path[-1]]
    return False, None


def config_local_path() -> Path:
    """Return path to config.local.json — an overlay whose keys win over config.json."""
    return config_dir() / "config.local.json"


def denied_commands_path() -> Path:
    """Return path to denied_commands.json — the denied-command state.

    This is a KEYSTONE trust-root file (on ``security._SENSITIVE_HOME_DIRS``):
    it holds ``{enabled_ids, disable_all, disabled_ids, user_added}``, which
    built-in deny rules the owner turned on (each ships off) and their own rules.
    It lives OUTSIDE the agent-readable ``config.json``; the file tools refuse it,
    the OS sandbox mounts it read-only at spawn, and where the Linux seal lapses at
    the gateway's next save of it, ``loosening_provenance`` serves the endorsed copy,
    so an auto-approved/YOLO agent shell the sandbox confines cannot turn off its own
    deny ceiling. Only the operator
    edits it out-of-band — through the dashboard ``/api/security/…`` endpoints,
    which do not route through the agent tool gate. Respects ``KIROCREW_HOME``.
    """
    return config_dir() / "denied_commands.json"


def registry_trust_path() -> Path:
    """Return path to registry_trust.json — operator grants of ``owner`` trust to
    hand-configured app registries.

    This is a KEYSTONE trust-root file (on ``security._SENSITIVE_HOME_DIRS``),
    for the same reason as :func:`denied_commands_path`: a grant lets the
    registries it names have their apps cloned with the machine's git identity,
    so it must be a decision only the operator can make. ``config.json`` is
    agent-writable (any shell form), which is exactly why the registry rows there
    can never carry the tier themselves; the grant lives here, out of the agent's
    reach, and the operator edits it through the dashboard
    ``/api/security/trusted-registries`` endpoints. Holds
    ``{"version": 1, "owner_trusted": ["<credential-free repo url>", ...]}``.
    Respects ``KIROCREW_HOME``.
    """
    return config_dir() / "registry_trust.json"


def computer_use_state_path() -> Path:
    """Return path to computer_use.json — the computer-use primary enable.

    Same KEYSTONE reasoning as :func:`denied_commands_path`, and the leaf is on
    ``security._CREW_SECRET_LEAVES`` for the same reason: enabling computer use
    grants full desktop observation plus input synthesis into the operator's real
    applications, which is a security ceiling, not a preference. Keeping it out
    of the agent-readable ``config.json`` is what makes it un-flippable by a
    prompt-injected agent — ``is_sensitive_path`` blocks the tool path and the
    OS sandbox mounts the keystone read-only for the agent's shell.

    Holds ``{enabled, allowed_apps, extra_denied_apps}``; every read fails soft
    to DISABLED (see ``computer_use.enable_state``). The only writer is the
    dashboard ``/api/computer-use/config`` PUT, which does not route through the
    agent tool gate. Respects ``KIROCREW_HOME``.

    Note the deliberate asymmetry with the ``computer_use`` section of
    ``config.json``: that section carries display/limit knobs ONLY and has no
    ``enabled`` field, precisely so there is exactly one place the feature can be
    turned on and it is not one the agent can reach.
    """
    return config_dir() / "computer_use.json"


def oauth_endpoints_path() -> Path:
    """Return path to oauth_endpoints.json — the operator OAuth-endpoint extension.

    Same KEYSTONE reasoning as :func:`denied_commands_path` and
    :func:`computer_use_state_path`, and the leaf is on
    ``security._CREW_SECRET_LEAVES`` for the same reason: each listed endpoint
    widens the banner-only OAuth entropy carve-out (``security.py``'s
    ``_OAUTH_AUTHORIZATION_ENDPOINTS``), so an agent that could write this file
    could exempt an attacker-controlled host from the exfiltration heuristics —
    it is a trust boundary, not a preference. ``is_sensitive_path`` blocks the
    tool path and the OS sandbox mounts the keystone read-only for the shell.

    Holds ``{"additional_authorization_endpoints": [{"host": …, "path": …}]}``;
    every read fails soft to an EMPTY extension set (see
    ``security._load_operator_oauth_endpoints``). There is no dashboard writer:
    the operator hand-edits the file out-of-band. Respects ``KIROCREW_HOME``.
    """
    return config_dir() / "oauth_endpoints.json"


def aws_consent_path() -> Path:
    """Return path to aws_service_consent.json — paid-AWS-service consent.

    Same KEYSTONE reasoning as :func:`computer_use_state_path`, and the leaf is
    on ``security._CREW_SECRET_LEAVES`` for the same reason: a recorded consent
    to call a PAID AWS service is an authorization, not a preference. Storing it
    in ``config.json`` would leave it writable by any auto-approved agent shell,
    so a prompt-injected agent could mint the grant and consent, on the
    operator's behalf, to spending the operator's money in an account it picked.
    ``is_sensitive_path`` blocks the tool path and the OS sandbox mounts the
    keystone read-only for the shell.

    Holds ``{"<service>": {profile, region, account, arn, granted_at}}``; every
    read fails soft to NO CONSENT (see ``aws_consent.read_grant``). The writer is
    the authenticated dashboard ``/api/aws/consent`` handler, which opens the path
    directly rather than through this gate. Respects ``KIROCREW_HOME``.
    """
    return config_dir() / "aws_service_consent.json"


def decisions_consent_path() -> Path:
    """Return path to decisions_consent.json — consent to send conversation state to Jev.

    Same KEYSTONE reasoning as :func:`aws_consent_path`, and the leaf is on
    ``security._CREW_SECRET_LEAVES`` for the same reason: enabling the decision
    seam sends message text and skill descriptions to an external, paid provider,
    which is an egress authorization, not a preference. Kept out of the
    agent-writable ``config.json`` so a prompt-injected shell cannot flip it and
    have the live config watcher start the egress; ``is_sensitive_path`` blocks
    the tool path and the OS sandbox mounts the keystone read-only for the shell.

    Holds ``{"enabled": bool, "endpoint": str}`` -- the switch and the provider
    address the owner consented to; every read fails soft to NOT CONSENTED (see
    ``decisions.consent``). The only writer is the authenticated, browser-only
    dashboard ``PUT /api/decisions/consent`` handler, which opens the path
    directly rather than through this gate. Respects ``KIROCREW_HOME``.

    The ``decisions`` section of ``config.json`` deliberately carries NO
    ``enabled`` field: sampling share and provider knobs only, so there is exactly
    one place the seam can be switched on and it is not one the agent can reach.
    """
    return config_dir() / "decisions_consent.json"


def memory_provider_consent_path() -> Path:
    """Return path to memory_provider_consent.json — consent to send memory off this machine.

    Same KEYSTONE class as :func:`decisions_consent_path`: a memory provider whose app
    states ``egress: "remote"`` sends preferences, lessons and transcripts to a
    service elsewhere, which is an egress authorization, not a preference. Each grant
    is bound to one provider id and the app version the owner agreed to, so a new
    version asks again. READONLY in the sandbox so an agent cannot grant itself the
    egress; the only writer is the owner's ``PUT /api/memory/provider``. Every read
    fails soft to NOT CONSENTED. Respects ``KIROCREW_HOME``.
    """
    return config_dir() / "memory_provider_consent.json"


def duplex_voice_choice_path() -> Path:
    """Return path to duplex_voice_choice.json, a KEYSTONE: the provider the owner picked to
    hear the microphone (``computer_use.desktop_agent.voice_choice``)."""
    return config_dir() / "duplex_voice_choice.json"


def memory_provider_migrations_dir() -> Path:
    """Return the directory holding memory move jobs and their id ledgers.

    Each job is ``<id>.json`` (state, options, checkpoint, counts) and
    ``<id>.ledger.jsonl`` (one line per item moved: origin id, target id, outcome and
    a text hash; never memory text). The ledger is the list a rollback deletes from
    the target, so a writable copy would let an agent have Crew delete provider items
    of its choosing: READONLY in the sandbox, written only by the gateway's
    ``/api/memory/provider/migrations`` routes. Respects ``KIROCREW_HOME``.
    """
    return config_dir() / "memory_provider_migrations"


def memory_cloud_sync_dir() -> Path:
    """Return the directory holding the memory cloud sync state.

    ``instance.json`` (this data home's instance id and name), one ``<namespace>.json``
    (the listing cursor and, per cloud record, the local item paired with it and a
    content digest; never memory text), ``status.json`` (when the next round is due
    and what the last one did, in counts) and ``launch-import.json`` (the one-time import from
    another instance, if any: its source, owner, destination and count). A row decides which local item a removal the
    owner made in Kiro Files deletes and which cloud record a missing local item
    deletes, so a writable copy would let an agent have a pass delete memory of its
    choosing: READONLY in the sandbox, written only by the gateway's sync pass.
    Respects ``KIROCREW_HOME``.
    """
    return config_dir() / "memory_cloud_sync"


def memory_provider_bench_dir() -> Path:
    """Return the directory holding provider benchmark runs and own-memory eval sets.

    A run is ``<id>.json`` (options, state, checkpoint), ``<id>.ledger.jsonl`` (one line
    per scratch store a run created and whether its reset read back empty),
    ``<id>.results.jsonl`` (ids and scores per query, never memory text) and
    ``<id>.report.json``. ``evalsets/<id>/`` holds an own-memory snapshot copy and its
    probes. The ledger names the stores a cleanup resets, so a writable copy would let
    an agent point a reset at a store of its choosing: READONLY in the sandbox, written
    only by the gateway's ``/api/memory/provider/bench`` routes. Respects
    ``KIROCREW_HOME``.
    """
    return config_dir() / "memory_provider_bench"


def credential_redaction_path() -> Path:
    """Return path to credential_redaction.json -- the credential-redaction switch.

    Same KEYSTONE reasoning as :func:`aws_consent_path`, and the leaf
    is on ``security._CREW_SECRET_LEAVES`` for the same reason: turning the
    credential scrubber OFF is an authorization, not a preference. Stored in the
    agent-readable ``config.json`` it would be writable by any auto-approved agent
    shell, so a prompt-injected agent could switch off the very pass that keeps
    the secrets it can read out of the owner's dashboard file viewer (the one
    surface the switch governs). ``is_sensitive_path`` blocks the tool path and
    the OS sandbox mounts the keystone read-only for the shell.

    Holds ``{"enabled": bool, "changed_at": str}``; a missing, unreadable or
    malformed file reads as ENABLED (see ``security.redaction_switch``), so the
    fail direction is always "keep redacting". The only writer is the
    authenticated, OWNER-gated dashboard ``/api/security/credential-redaction``
    handler. Respects ``KIROCREW_HOME``.
    """
    return config_dir() / "credential_redaction.json"


def shared_crew_preview_path() -> Path:
    """Return path to shared_crew_preview.json -- the owner's Shared Crew preview switch.

    A KEYSTONE for the same reason as :func:`decisions_consent_path`: turning
    Shared Crew on opens this machine to other people, which is an
    authorization, not a preference. Stored in the agent-writable ``config.json``
    it would be one settings edit away for a prompt-injected agent. The leaf is
    on ``security._CREW_SECRET_LEAVES`` for the tool path and the OS sandbox
    mounts it read-only for the shell.

    Holds ``{"enabled": bool}``. A missing, unreadable or malformed file reads
    as OFF, so the fail direction is the shipped default. The only writer is the
    owner-only ``PUT /api/shared-crew/preview`` handler, which opens the path
    directly. Respects ``KIROCREW_HOME``.
    """
    return config_dir() / "shared_crew_preview.json"


def ssh_auth_sock_consent_path() -> Path:
    """Return path to ssh_auth_sock_consent.json -- the SSH-agent forward consent.

    Same KEYSTONE reasoning as :func:`aws_consent_path`, and the leaf is on
    ``security._CREW_SECRET_LEAVES`` for the same reason: keeping
    ``SSH_AUTH_SOCK`` in the agent subprocess environment grants USE of the
    operator's ssh-agent keys -- signing, git-over-SSH, and any authentication
    the socket reaches -- for the lifetime of the session. That is an
    authorization, not a preference. Stored in the agent-readable ``config.json``
    it would be writable by any auto-approved agent shell, so a prompt-injected
    agent could flip its own forwarding on and a subagent it spawns would then
    authenticate as the operator with keys the sandbox exists to keep out of its
    reach. ``is_sensitive_path`` blocks the tool path and the OS sandbox mounts
    the keystone read-only for the agent's shell, so the consent is
    un-flippable from inside the sandbox.

    Holds ``{"enabled": bool, "mcp_gateway_backends": [str], "coder_agent_env":
    bool}``; every read fails
    soft to DISABLED (see ``ssh_auth_sock_consent``). The owner-gated dashboard
    handler (``dashboard/handlers/ssh_auth_sock_consent.py``) is the only in-tree
    writer; a hand edit from outside the agent sandbox still works. There is
    deliberately NO CLI verb -- a terminal command that records the grant on
    request is a grant an automated caller can take. Respects
    ``KIROCREW_HOME``.
    """
    return config_dir() / "ssh_auth_sock_consent.json"


def project_hooks_consent_path() -> Path:
    """Return path to project_hooks_consent.json -- the per-folder project-hooks choice.

    Same KEYSTONE reasoning as :func:`ssh_auth_sock_consent_path`: the record
    decides whether the hooks in a checkout's own agent spec run as commands, so
    it is an authorization, not a preference, and lives on
    ``security._CREW_SECRET_LEAVES`` where neither the agent's file tools nor its
    sandboxed shell can write it. The only writers are the OWNER-gated dashboard
    handler and the gateway's own once-per-folder notice mark
    (``project_hooks_consent``). Respects ``KIROCREW_HOME``.
    """
    return config_dir() / "project_hooks_consent.json"


def read_local_secret(port: int, dial_host: str | None = None) -> str:
    """Read the internal-API credential for the gateway on *port*.

    Single home for the secret read that callers (cron scripts, MCP tool bridges,
    CLI) need to authenticate to the gateway's internal API. Returns empty string
    when no credential can be read.

    Resolution depends on whether the caller can name the ADDRESS it dials:

    * With *dial_host* -- the loopback host the caller is about to send the
      credential to (``127.0.0.1``, ``localhost``, ``::1``) -- the credential is
      resolved per LISTENER: :func:`run_marker.read_listener_secret` returns the
      value published under every loopback family that host reaches. When it
      returns a value, that value is used. When it returns nothing, the answer
      turns on WHY:

      - The gateway published NO listener entry for this port at all
        (:func:`run_marker.has_listener_entries` is false) -- an older gateway,
        or one that could not name its bound address. There is no OTHER
        listener's credential on this port to confuse it with, so this falls back
        to the port-keyed read and then the shared file, exactly as an
        address-less caller does. This is the pre-per-listener world, not the
        desync, and withholding the credential here would stop an ordinary
        install from authenticating at all.
      - Listener entries EXIST but none covers the family *dial_host* reaches.
        A gateway bound some address other than the one being dialled, so the
        port-keyed read could hand back a DIFFERENT listener's credential -- the
        exact desync this issue closes. This FAILS CLOSED (returns ``""``): no
        fallback, because the fallback is the bug.

    * Without *dial_host* -- a caller that structurally cannot name an address --
      resolution is per LISTENER for the port only: ``run/gateway-<port>.secret``,
      then the shared ``.local_secret``. This is the pre-existing behaviour, kept
      for the callers section 12.1 names as resolving a port and nothing finer.

    Every reader that constructs a loopback URL a line or two away from this call
    SHOULD pass that URL's host as *dial_host*, so the credential is paired to the
    listener it will actually reach. *port* stays REQUIRED regardless: the
    credential is a function of the dial target, so inferring the target here
    would let a caller dial one gateway while authenticating for another -- the
    exact desync, reintroduced one call site at a time and invisible at the call
    site.
    """
    # Function-local: port_resolution imports this module, so a module-level
    # import would be circular.
    from kiro_crew.instances import run_marker

    if dial_host:
        try:
            listener = run_marker.read_listener_secret(int(port), dial_host)
            if listener:
                return listener
            # An empty listener read is a REFUSAL unless the gateway PROVABLY
            # published no listener entries at all -- only then does this port
            # predate the per-listener publish and the port-keyed read below is
            # safe and required. ``has_listener_entries`` is three-valued: a
            # proven-empty ``False`` re-opens the fallback; ``True`` (entries
            # exist, none covered the family) and ``None`` (could not enumerate,
            # so absence is unproven) both FAIL CLOSED here -- an unreadable
            # ``run/`` must not silently downgrade to the shared credential.
            if run_marker.has_listener_entries(int(port)) is not False:
                return ""
        except Exception:
            return ""
    try:
        per_port = run_marker.read_secret(int(port))
    except Exception:
        per_port = ""
    if per_port:
        return per_port
    try:
        return (config_dir() / ".local_secret").read_text().strip()
    except OSError:
        return ""


class WorkspaceDirUnusable(Exception):
    """A workspace ``dir`` cannot be materialized as a directory.

    ``code`` is the stable token both writers map onto their own error contract
    (the dashboard's 409 body ``code``; the CLI's exit-1 message):
    ``workspace_dir_not_a_directory`` when the path exists as something that is
    not a directory, ``workspace_dir_uncreatable`` for everything else (a missing
    parent, a parent swapped for a link, a permission error).
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _PinnedCreateRefusal(Exception):
    """pinned_fs's refusal for the workspace create, mapped by the caller."""


def materialize_workspace_dir(validated: Path, *, leaf: Path, display: str) -> None:
    """Make *validated* exist as a directory: adopt one that is there, create one that is not.

    One writer-side rule shared by the dashboard handler and the CLI: a published
    workspace must name a usable directory for provider cwd and project documents.

    *validated* is the path AS THE CALLER'S VALIDATION RESOLVED IT (``Path.resolve()``
    at validation time). This function never resolves it again: resolving here would
    follow whatever a parent component points at by now, which is the exact swap the
    pinned create exists to refuse (see :func:`pinned_fs.pin_parent`).

    An existing DIRECTORY is adopted untouched (pointing a new workspace at a folder
    the owner already keeps is the normal case for an absolute ``dir``). Anything
    else that exists at the name is refused, as is a missing PARENT: only the final
    component is ever created, so a mistyped nested ``dir`` fails here instead of
    committing an entry that breaks an unrelated member later.

    Adoption AND creation are judged through the PINNED parent where the platform
    can pin: every parent component is opened with ``O_NOFOLLOW`` relative to the
    previous one, and the final name is inspected or made relative to that
    descriptor. A component swapped for a link after validation is therefore
    refused rather than followed. That is the discipline every other write under a
    validated path in this product keeps (:mod:`kiro_crew.pinned_fs`). Where nothing
    can be pinned (Windows: no ``dir_fd``, no ``O_NOFOLLOW``), both checks are by
    name, which is that module's documented limit, not a silent substitute.

    Not a rollback site: the directory this makes is left in place when the
    caller's config write later fails. It is reachable only through the entry
    written in the same locked section, and a concurrent create can already have
    adopted it, so deleting it is the unsafe option.

    *leaf* is the same path BEFORE resolution. Resolving follows a link at the
    final name, so *validated* alone never shows one: the entry the caller
    registers is the unresolved spelling, and a link or junction there is
    refused on every platform. It is normalized first, so a ``..`` through a
    missing component cannot make the probe miss the name resolution lands on.
    """
    if platform_compat.is_link_or_junction(os.path.normpath(leaf)):
        raise WorkspaceDirUnusable(
            "workspace_dir_not_a_directory",
            f"'{display}' is a link, not a directory; choose another dir or remove it first",
        )
    if pinned_fs.supports_pinned_walk():
        try:
            parent_fd = pinned_fs.pin_parent(
                str(validated.parent),
                what=f"workspace directory {display!r}",
                refusal=_PinnedCreateRefusal,
            )
            try:
                st = pinned_fs.stat_at(parent_fd, validated.name)
                if st is None:
                    try:
                        os.mkdir(validated.name, dir_fd=parent_fd)
                        return
                    except FileExistsError:
                        st = pinned_fs.stat_at(parent_fd, validated.name)
                if st is not None and _stat.S_ISDIR(st.st_mode):
                    return
                raise WorkspaceDirUnusable(
                    "workspace_dir_not_a_directory",
                    f"'{display}' exists and is not a directory; "
                    "choose another dir or remove it first",
                )
            finally:
                os.close(parent_fd)
        except _PinnedCreateRefusal as exc:
            raise WorkspaceDirUnusable(
                "workspace_dir_uncreatable", f"Directory '{display}' could not be created: {exc}"
            ) from exc
        except OSError as exc:
            raise WorkspaceDirUnusable(
                "workspace_dir_uncreatable",
                f"Directory '{display}' could not be created: {exc.strerror or exc}",
            ) from exc

    # By name here, so a link at the name must be screened out explicitly: a
    # Windows junction answers is_dir() True and is_symlink() False, and the
    # pinned arm above refuses every link through its lstat.
    if not platform_compat.is_link_or_junction(validated) and validated.is_dir():
        return
    try:
        os.mkdir(validated)
    except FileExistsError as exc:
        # EEXIST is the filesystem itself saying something is at the name: a
        # racer's directory is the state this create wanted, while a file, a
        # socket, a dangling link, a symlink or a junction cannot serve as a workspace, and
        # registering one writes back exactly the unusable entry this prevents.
        if not platform_compat.is_link_or_junction(validated) and validated.is_dir():
            return
        raise WorkspaceDirUnusable(
            "workspace_dir_not_a_directory",
            f"'{display}' exists and is not a directory; choose another dir or remove it first",
        ) from exc
    except OSError as exc:
        raise WorkspaceDirUnusable(
            "workspace_dir_uncreatable",
            f"Directory '{display}' could not be created: {exc.strerror or exc}",
        ) from exc
    # A device name (Windows ``NUL``) takes the mkdir and leaves no directory.
    if not validated.is_dir():
        raise WorkspaceDirUnusable(
            "workspace_dir_not_a_directory",
            f"'{display}' exists and is not a directory; choose another dir or remove it first",
        )


def workspace_dir_from_entry(entry: WorkspaceConfig | None) -> Path:
    """The directory a ``workspaces`` entry names, by the ONE placement rule.

    ``entry.dir`` may be absolute (anywhere on the host) or relative to the
    data home; an absent entry or an empty ``dir`` is the base workspace
    directory under ``config_dir()``. :func:`workspace_dir_for` applies this
    after its own config load; a caller that already holds a
    :class:`KiroCrewConfig` snapshot (the folder-steering memory-store fence)
    applies it directly to that snapshot's entries so every workspace it fences
    comes from the same load -- a second load per name could observe a
    different document (a concurrent write, a transient read failure) and
    silently fall back to the base directory for a workspace the first load
    had placed elsewhere.
    """
    # Function-local: the schema stack is heavy, and the per-session Connection
    # bridge imports this module only for :func:`read_local_secret`.
    from kiro_crew.config.sections import WorkspaceConfig

    dirname = entry.dir if entry is not None and entry.dir else WorkspaceConfig().dir
    p = Path(dirname).expanduser()
    if p.is_absolute():
        return p
    return config_dir() / dirname


def _is_broad_root(real: str) -> bool:
    """Whether real path *real* is exactly the filesystem root, the owner's home or the data home.

    Exact match only: a folder below any of them is not broad.
    """
    norm = os.path.normcase(real)
    if os.path.dirname(norm) == norm:  # "/" or a bare drive root
        return True
    broad = (os.path.expanduser("~"), str(config_dir()))
    return norm in {os.path.normcase(os.path.realpath(p)) for p in broad}


def usable_workspace_dir_from_entry(
    entry: WorkspaceConfig | None, name: str = "", *, must_exist: bool = True
) -> Path:
    """:func:`workspace_dir_from_entry`, held to the rule chat applies to a workspace folder.

    A folder on the sensitive-path list, a broad root (the filesystem root, the owner's
    home folder or the data home, matched exactly), or missing when *must_exist*, is not
    used as the working directory of a scheduled run or a channel turn: the base workspace
    folder is returned instead and one line is logged. A scheduled run passes
    ``must_exist=False``: a folder that is not there yet is created on use, so the
    missing half does not apply. The folder is returned as its realpath, the path that was
    judged, and a link that appeared on it since is refused. The base folder itself is
    returned as it is.
    """
    ws = workspace_dir_from_entry(entry)
    base = workspace_dir_from_entry(None)
    if ws == base:
        return ws
    from kiro_crew.security import is_sensitive_canonical_path  # circular import

    try:
        real = os.path.realpath(str(ws))
        if (
            (not must_exist or os.path.isdir(real))
            and not _is_broad_root(real)
            and not is_sensitive_canonical_path(real)
        ):
            # Return the path judged. It resolves to itself only while no link sits on
            # it, so one swapped in since the judgment is refused here, not followed.
            if os.path.realpath(real) == real:
                return Path(real)
    except Exception:  # noqa: BLE001 - an unjudgeable folder is not used
        pass
    logger.warning(
        "workspace %r: its folder is not usable (sensitive, a broad root, or missing); "
        "using the base workspace folder",
        name,
    )
    return base


def resolve_agent_config_path() -> Path:
    """Return defaults.json, preferring project-dir override for development.

    All modules that need the agent config path should call this instead
    of reimplementing the resolution chain.
    """
    proj = os.environ.get("KIROCREW_PROJECT_DIR")
    if proj:
        p = Path(proj) / "agents" / "defaults.json"
        if p.exists():
            return p
    return config_package_dir() / "defaults.json"
