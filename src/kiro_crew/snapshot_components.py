"""What a snapshot bundle can carry, and where each component lives in the data home.

The component table is the single source of truth both directions read: staging copies
what a component declares, and restore applies what the bundle's manifest says rode. A
rule about which paths belong to a component, which paths never ship, and how each
component is restored therefore has one home here. Everything is data or a pure question
about it, plus the one filesystem check every component tree root goes through,
:func:`safe_tree_root`.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from types import ModuleType

from kiro_crew import platform_compat
from kiro_crew.cron_service.store import _CRONS_FILE as CRONS_HOME_FILE
from kiro_crew.memory_stores import (
    MEMORY_STORES_DIR_NAME,
    is_host_local_store_state,
    named_store_product_file,
)
from kiro_crew.skill_usage import SKILL_USAGE_FILENAME

#: The cron store's name inside a bundle or export archive. It is the file's name from
#: before the store got its own directory, and stays the archive's name so a bundle
#: reads the same on every build; the data home holds it at :data:`CRONS_HOME_FILE`.
CRONS_ARCHIVE_FILE = "crons.json"


def archive_member_path(rel: str) -> str:
    """The data-home-relative *rel* as an archive holds it.

    Only the cron store differs: the data home keeps it at :data:`CRONS_HOME_FILE`
    (or the directory above it) and every bundle names it :data:`CRONS_ARCHIVE_FILE`.
    """
    posix = PurePosixPath(rel)
    if posix in (PurePosixPath(CRONS_HOME_FILE), PurePosixPath(CRONS_HOME_FILE).parent):
        return CRONS_ARCHIVE_FILE
    return rel


def name_crons_for_archive(stage: Path) -> None:
    """The inverse of :func:`adopt_archive_crons_name`, for a tree about to be archived."""
    staged = stage / CRONS_HOME_FILE
    if os.path.lexists(staged):
        from kiro_crew.atomic_write import replace_with_retry

        replace_with_retry(staged, stage / CRONS_ARCHIVE_FILE)
        staged.parent.rmdir()


class ArchiveCronsUnplaceable(ValueError):
    """An unpacked bundle's ``crons.json`` could not be moved to :data:`CRONS_HOME_FILE`."""


def adopt_archive_crons_name(snap: Path) -> None:
    """Move an unpacked bundle's ``crons.json`` to :data:`CRONS_HOME_FILE`.

    Restore and import address every component file by its data-home path, so the
    unpacked tree is renamed once, right after unpacking, before anything live changes.
    Raises :class:`ArchiveCronsUnplaceable` when the rename fails (for example a bundle
    whose ``cron-store`` is a file): reading such a bundle as carrying no jobs would
    report a restore that dropped them as a success.
    """
    old, new = snap / CRONS_ARCHIVE_FILE, snap / CRONS_HOME_FILE
    if not os.path.lexists(old) or os.path.lexists(new):
        return
    try:
        new.parent.mkdir(exist_ok=True)
        from kiro_crew.atomic_write import replace_with_retry

        replace_with_retry(old, new)
    except OSError as exc:
        raise ArchiveCronsUnplaceable(
            f"this bundle's {CRONS_ARCHIVE_FILE} could not be placed at {CRONS_HOME_FILE} "
            f"({exc.strerror or exc}), so its scheduled jobs would not be restored. "
            "Nothing was changed."
        ) from exc


# Files that must always have 0o600 permissions in snapshots and on restore.
SECURITY_SENSITIVE_FILES: frozenset = frozenset({"sel_hmac.key", "telemetry_salt"})


# Files that must NEVER ride a snapshot: sel_hmac.key is regenerated on restore
# so audit-log HMACs stay bound to the host that wrote them.
# Matched by BASENAME over the ENTIRE tar, so any name added here also drops a user
# file that shares it: keep the set minimal. Beacon files need no entry because no
# component lists them, so they are never staged.
NEVER_SNAPSHOT_FILES: frozenset = frozenset({"sel_hmac.key"})


#: The component carrying each app's ``apps/<name>/data/`` (`manager_records.apps_dir`).
APP_DATA = "app-data"
APPS_DIR = "apps"


#: Data-home-relative paths, besides the host-local half of ``memory_stores/``, that no
#: bundle carries in either direction. ``crew-teams/.lock`` is the advisory lock file
#: `crew_teams.document_lock` opens around every write: empty, this host's runtime state,
#: and recreated by the first locked write on the restoring host. Matched by POSITION, not
#: by name -- ``.lock`` is a name an operator's workspace can easily hold.
_HOST_LOCAL_PATHS: frozenset[tuple[str, ...]] = frozenset(
    {("crew-teams", ".lock"), ("skills", ".inject-switch.lock")}
)


def _is_host_local(rel_parts: tuple[str, ...]) -> bool:
    """Is the data-home-relative path *rel_parts* this host's own runtime state?

    Besides the fixed paths and ``memory_stores/``'s host-local half, that covers the
    pre-event-log activity files in ``members/<slug>/`` (``eventlog/service.py``'s legacy
    names). The event log folds them in as TRUSTED rows until a marker under the fenced
    ``crew-log/`` leaf says the fold is done, and that marker does not ride; the folder is
    agent-writable, so carrying them would let a restored host import rows an agent wrote
    as trusted history.

    Every component is compared as the name a filesystem would open: NTFS writes
    ``a::$DATA`` to ``a``, Win32 trims trailing dots and spaces, and macOS and Windows
    compare case-insensitively, so ``Memory_Stores/.member-api-key`` is the signing key
    there. Matching more spellings only keeps more out, which is the safe direction.
    """
    parts = tuple(p.split(":", 1)[0].rstrip(". ").casefold() for p in rel_parts)
    # App dependencies are provisioned from the installed app's requirements on this host.
    if len(parts) >= 4 and parts[0] == APPS_DIR and parts[2] == "data":
        # Function-local, so loading this module does not load the app manager.
        from kiro_crew.apps.manager import _is_generated_deps_artifact_name

        if _is_generated_deps_artifact_name(parts[3]):
            return True
    if (
        len(parts) == 3
        and parts[0] == "members"
        and parts[2]
        in {
            "activity.jsonl",
            "activity.jsonl.1",
            "activity.jsonl.migrated",
            "activity.jsonl.migrated.1",
        }
    ):
        return True
    return parts in _HOST_LOCAL_PATHS or is_host_local_store_state(parts)


def _may_hold_host_local(rel_parts: tuple[str, ...]) -> bool:
    """Can the extracted DIRECTORY *rel_parts* hold a path :func:`_is_host_local` matches?

    Lets a strip of an extracted bundle descend only where a match is possible, so a deep
    working tree (``workspace/``, ``artifacts/``) is never walked for nothing. Names are
    compared the way :func:`_is_host_local` compares them.
    """
    parts = tuple(p.split(":", 1)[0].rstrip(". ").casefold() for p in rel_parts)
    if not parts or parts[0] == MEMORY_STORES_DIR_NAME:
        return True
    if parts[0] == APPS_DIR:
        return len(parts) <= 2 or (len(parts) == 3 and parts[2] == "data")
    if parts[0] == "members":
        return len(parts) <= 2
    return any(path[: len(parts)] == parts and len(path) > len(parts) for path in _HOST_LOCAL_PATHS)


def _never_ships(member_name: str) -> bool:
    """Is this archive member one no bundle carries in EITHER direction?

    Two rules: `NEVER_SNAPSHOT_FILES` by basename, and the host-local state under
    ``memory_stores/`` (signing key, execution logs, local backups) by position, since
    ``backups`` is a name an operator's workspace can easily hold.

    Members are ``<bundle-root>/<data-home-relative path>``, so the root is dropped before
    the predicate that speaks data-home-relative paths is asked.
    """
    parts = PurePosixPath(member_name).parts
    if parts and parts[-1] in NEVER_SNAPSHOT_FILES:
        return True
    return _is_host_local(parts[1:])


def _tree_roots_replace_clears() -> frozenset[str]:
    """The top-level directories replace mode removes before refilling.

    Derived from the component table rather than listed: a tree added to a component
    is a tree replace clears, and a hand-kept copy would leave extraction's rejection
    filter (``snapshot_archive._rejection_recording_filter``) blind to exactly the tree
    that was added last.
    """
    static = {PurePosixPath(t).parts[0] for s in COMPONENTS.values() for t in s.trees}
    # `app-data` names its trees per run (`component_trees`), all under `apps/`.
    return frozenset(static | {APPS_DIR})


class Purpose(str, Enum):
    """Why a bundle exists. Decides which components may ride in it.

    A bundle's purpose is not cosmetic: ``BACKUP`` restores onto a replacement host
    the operator already controls, so it wants the credentials that make recovery
    turnkey. ``SHARE`` leaves the operator's control, so a component that carries
    credential material must not ride in one. Recording the purpose in the manifest
    is what lets a reader of a bundle know which of the two they are holding.
    """

    BACKUP = "backup"
    SHARE = "share"


class SecretPolicy(str, Enum):
    """A component's declaration about the credential material it carries.

    Every component must declare one. There is deliberately no default: a component
    added without a declaration is refused at staging (see :func:`resolve_components`)
    rather than inheriting whichever value happens to be permissive.

    ``UNRESOLVED`` means nobody has established that the component is safe to hand to
    another person. It rides a ``BACKUP`` bundle unchanged and is refused outright in
    a ``SHARE`` bundle.

    ``SHARE_SAFE`` means someone has, and no component claims it: safety to share is
    about CONTENT (any file, cron ``env`` map or lesson can hold a token), which staging
    cannot tell. The value is kept so the gate has both sides.
    """

    SHARE_SAFE = "share-safe"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class ComponentSpec:
    """What one component stages, and its credential declaration.

    ``files`` are data-home-relative files copied individually; ``trees`` are
    data-home-relative directories copied wholesale. A ``.db`` file in ``files`` is
    copied through the SQLite backup API rather than the filesystem, so a live
    gateway holding the database open still yields a consistent copy.

    ``host_local`` names files of ``files`` that stay in bundles but are never installed by
    a restore, in either mode: this host's own runtime state, kept as it is.
    """

    policy: SecretPolicy
    help: str
    files: tuple[str, ...] = ()
    trees: tuple[str, ...] = ()
    host_local: tuple[str, ...] = ()


# The single source of truth for what a bundle can contain. Both the staging path
# and the restore path read this, so a component cannot be stageable but
# unrestorable (or the reverse) without the mismatch being visible here.
COMPONENTS: dict[str, ComponentSpec] = {
    # Self-contained: the markdown trees under workspace/ are named here so restoring
    # memory does not need the whole (much larger) workspace. `memory_stores/` holds
    # every crew member's named store; its host-local half is excluded by `_never_ships`.
    "memory": ComponentSpec(
        # UNRESOLVED: a note can hold a pasted token. This only governs SHARE bundles;
        # a backup carries memory unredacted.
        policy=SecretPolicy.UNRESOLVED,
        help=(
            "memory.db, memory_index.db (semantic, episodic, lessons), "
            "workspace/memory/ (preferences, projects, history), workspace/knowledge/ "
            "(files; the knowledge database is replaced, not row-merged), "
            "memory_stores/ (every named store's memory; a store's database is "
            "replaced, not row-merged)"
        ),
        files=("memory.db", "memory_index.db"),
        trees=("workspace/memory", "workspace/knowledge", MEMORY_STORES_DIR_NAME),
    ),
    "crons": ComponentSpec(
        # `CronJob.env` is a persisted dict of per-job environment variables
        # (cron_service/model.py), so a job passing an API token carries it in crons.json.
        policy=SecretPolicy.UNRESOLVED,
        help="crons.json (scheduled jobs)",
        files=(CRONS_HOME_FILE,),
    ),
    # Every file a dashboard Settings choice is persisted in rides here, not only
    # config.json: `config.local.json` is the overlay `config set --local` and
    # `save()` keep overlay-owned values in (so they exist NOWHERE else),
    # `ui-prefs.json` is the host backup of the browser-held Settings
    # (`ui_prefs.py`), `notification_settings.json` holds the Settings >
    # Notifications mutes and priorities (`notifications/settings.py`), and `mcp.json`
    # holds the servers added on the MCP Servers page
    # (`dashboard/handlers/mcp_config_files.py`). A bundle without them restores an
    # install whose settings read as reset.
    "config": ComponentSpec(
        policy=SecretPolicy.UNRESOLVED,
        help=(
            "config.json, config.local.json, session_map.json, hooks.json, "
            "ui-prefs.json (dashboard browser settings), notification_settings.json "
            "(notification mutes and priorities), mcp.json (servers added on the MCP "
            "Servers page), project_dir, workspace_dir. session_map.json, project_dir and "
            "workspace_dir ride in the bundle but a restore never installs them; chat "
            "transcripts (sessions/) are not a component"
        ),
        files=(
            "config.json",
            "config.local.json",
            "session_map.json",
            "hooks.json",
            "ui-prefs.json",
            "notification_settings.json",
            "mcp.json",
            "project_dir",
            "workspace_dir",
        ),
        # `project_dir` names the checkout the gateway runs `ensure-node.sh` from at boot;
        # a bundle that also carries `workspace/` could supply pointer and tree together.
        # `workspace_dir` roots every session work directory, outbox and upload root;
        # `session_map.json` holds the folder a resumed session starts in.
        host_local=("project_dir", "session_map.json", "workspace_dir"),
    ),
    "skills": ComponentSpec(
        policy=SecretPolicy.UNRESOLVED,
        help="skills/ directory, skill-usage.json (when each skill was last used)",
        files=(SKILL_USAGE_FILENAME,),
        trees=("skills",),
    ),
    # The crewmate team list: `crew_teams.TEAMS_DIR_NAME` / `TEAMS_FILE_NAME`, one JSON
    # document naming crews that live in config.json. A tree rather than a flat file so the
    # restore paths that already exist for a whole tree carry it; the directory's lock
    # file is host-local and never rides (`_HOST_LOCAL_PATHS`). Team names are the
    # operator's, so UNRESOLVED like every other component.
    "crew-teams": ComponentSpec(
        policy=SecretPolicy.UNRESOLVED,
        help="crew-teams/ directory (teams.json, the Bot team list)",
        trees=("crew-teams",),
    ),
    "workspace": ComponentSpec(
        policy=SecretPolicy.UNRESOLVED,
        help="workspace/, plan_memory/ directories",
        trees=("workspace", "plan_memory"),
    ),
    "notifications": ComponentSpec(
        policy=SecretPolicy.UNRESOLVED,
        help="notifications.jsonl (notification history)",
        files=("notifications.jsonl",),
    ),
    # The sidebar's own stores: folders (`dashboard/folder_repository.py`), the tag
    # vocabulary and tag boards (`state_parts/sidebar_stores.py`) and the recent project
    # list (`chat_api/project_lists.py`). Without the vocabulary, a restored host checks
    # every chat's tags against its default list. `tags_revision_epoch` is this
    # process's own counter and stays behind.
    "dashboard": ComponentSpec(
        policy=SecretPolicy.UNRESOLVED,
        help=(
            "folders.json (sidebar folders), tags.json (the tag list), tag_boards.json, "
            "recent_projects.json"
        ),
        files=("folders.json", "tags.json", "tag_boards.json", "recent_projects.json"),
    ),
    "security": ComponentSpec(
        policy=SecretPolicy.UNRESOLVED,
        help="telemetry_salt (sel_hmac.key excluded — regenerated on restore)",
        files=("telemetry_salt",),
    ),
    # The artifact library: every report, log, diff and generated file an agent or the
    # operator saved. `artifact_folders.json`, the index naming which folder each one sits
    # in, is NOT here: it is a record format whose consumers read fields off each entry,
    # so carrying it means answering what a restore does with a record those consumers
    # cannot use -- a question with its own answer and its own tests. The tree is the data
    # and is what a restored host is missing; an artifact whose folder the destination does
    # not have is shown at the root, which the folder store already does for any id it does
    # not know. The index is tracked as follow-up work rather than carried half-answered.
    "artifacts": ComponentSpec(
        # UNRESOLVED like every other component, and for the plainest reason in the
        # table: an artifact is whatever someone saved. A pasted log, a captured
        # response, a generated script -- staging cannot tell which of them holds a
        # token, so nobody has established that this is safe to hand to another person.
        policy=SecretPolicy.UNRESOLVED,
        help="artifacts/ directory (the artifact library; folder assignments not carried)",
        trees=("artifacts",),
    ),
    "uploads": ComponentSpec(
        # Files the operator handed to the product from their own disk. Same reasoning.
        policy=SecretPolicy.UNRESOLVED,
        help="uploads/ directory (files uploaded through the dashboard and apps)",
        trees=("uploads",),
    ),
    # Each Bot's own folder (`member_space.MEMBERS_DIR_NAME`): its briefing and its
    # Dashboard tab. The Bot's definition rides in `config`, its memory in `memory` and
    # its team in `crew-teams`; without this a restored Bot comes back with no briefing
    # and no dashboard. Its rules and DM binding (`member-records/`) and its event log
    # (`crew-log/`) are in no component, and the legacy activity files here never ride
    # (`_is_host_local`). Literal rather than imported: the members facade is
    # not on the snapshot path, and a test pins the two.
    "members": ComponentSpec(
        # UNRESOLVED: a briefing and a dashboard are files a Bot writes for itself, and
        # either can hold a token it was handed.
        policy=SecretPolicy.UNRESOLVED,
        help="members/ directory (each Bot's briefing and Dashboard tab)",
        trees=("members",),
    ),
    # Named workspace folders. Their trees are not static: staging reads them from the
    # `workspaces` entries in config.json and restore from the bundle's own top-level
    # `workspace-<name>/` directories, both through :func:`component_trees`. Opt-in
    # (`_OPT_IN_COMPONENTS`): one folder can be gigabytes, and a nightly backup that took
    # them by default could cross the archive bound it is under today.
    "named-workspaces": ComponentSpec(
        # UNRESOLVED: a working folder holds whatever a Bot or the operator put there.
        policy=SecretPolicy.UNRESOLVED,
        help=(
            "named workspace folders placed at workspace-<name>/ in the data home "
            "(opt-in: only staged when --components names it)"
        ),
    ),
    # Each installed app's own `apps/<name>/data/` folder (`manager_records.app_data_dir`):
    # its tracked items, settings and records. The app itself is installed on the target,
    # which keeps a `data/` it finds there. Like `named-workspaces` its trees are not
    # static: staging lists the data home's `apps/*/data` and restore the bundle's, both
    # through :func:`component_trees`. A folder holding files the sandbox hides from
    # agents stays out (:func:`app_data_trees`).
    APP_DATA: ComponentSpec(
        # UNRESOLVED: an app keeps whatever it was given there, a pasted token included.
        policy=SecretPolicy.UNRESOLVED,
        help=(
            "apps/<name>/data/ (each app's own data folder; not the app's code, nor a "
            "folder holding files Kiro Crew hides from its agents)"
        ),
    ),
}

#: The component whose trees come from config.json at staging and from the bundle at restore.
NAMED_WORKSPACES = "named-workspaces"

#: Components a snapshot stages only when ``--components`` names them.
_OPT_IN_COMPONENTS: tuple[str, ...] = (NAMED_WORKSPACES,)

#: Every named workspace folder this component carries is a direct child of the data home
#: whose name starts with this. No folder the product owns there does, so a bundle's tree of
#: that shape can never replace one of them (`members/`, `crew-log/`, `apps/`).
_NAMED_WORKSPACE_PREFIX = "workspace-"


#: Names, at any depth under ``workspace/``, that steer an agent session started in that
#: folder (sessions start in ``workspace/<project>/`` folders): each harness's project
#: settings, hooks, skills, agents and MCP servers. Derived from the project config the
#: harness code itself reads or fences, so a harness added there is added here:
#: ``.claude`` (``acp/claude_settings_sources.py:171``, ``native_allow_stores.py:126``),
#: ``.mcp.json`` (Claude's project MCP file), ``.kiro`` (``acp/kas_settings_mcp.py:209``,
#: ``acp/session_mcp.py:1501``, ``acp/kas_skill_scope.py:128``), ``opencode.json``,
#: ``opencode.jsonc``, ``.opencode`` (``native_allow_stores.py:130-132``), ``.pi``
#: (``native_allow_stores.py:135``), ``mimocode.json``, ``mimocode.jsonc``, ``.mimocode``
#: (``native_allow_stores.py:141-143``), ``.codex`` (its project ``config.toml`` layers,
#: ``acp/harness/codex.py:343``). ``.goose`` and ``.goosehints`` are those tools' own
#: project names, named by the security review; nothing in this tree reads them.
#: Plain notes are NOT here, see ``_NOTE_NAMES``.
_AGENT_CONFIG_NAMES = (
    ".claude",
    ".mcp.json",
    ".kiro",
    ".codex",
    ".goose",
    ".goosehints",
    ".opencode",
    "opencode.json",
    "opencode.jsonc",
    ".pi",
    ".mimocode",
    "mimocode.json",
    "mimocode.jsonc",
)

#: The agy CLI's customization folders, at any depth, and the entries in them that run
#: code unasked: lifecycle hooks, plugins and the workspace MCP file (the leaves
#: ``acp/harness/antigravity_cli.py`` refuses and masks). Only these leaves: the rest of
#: such a folder (skills, workflows) is the repository's own and restores as usual.
_AGENT_CONFIG_LEAF_FOLDERS = (".agents", ".agent", "_agents", "_agent")
_AGENT_CONFIG_LEAVES = ("hooks.json", "plugins.json", "plugins", "mcp_config.json")


def is_agent_config(parts: Sequence[str]) -> bool:
    """Whether a path below a workspace tree, given as its *parts*, is agent config a
    restore holds back or lies inside some."""
    folded = [part.casefold() for part in parts]
    return any(part in _AGENT_CONFIG_NAMES for part in folded) or any(
        folder in _AGENT_CONFIG_LEAF_FOLDERS and leaf in _AGENT_CONFIG_LEAVES
        for folder, leaf in zip(folded, folded[1:])
    )


def is_named_workspace_tree(name: str) -> bool:
    """Is *name* a top-level folder name the ``named-workspaces`` component may carry?

    One path component named ``workspace-<rest>``: no separator, NUL, line break or colon
    (a Windows drive prefix or an NTFS stream), and a ``<rest>`` that is not only dots and
    spaces, which Windows trims away.
    """
    return (
        name.startswith(_NAMED_WORKSPACE_PREFIX)
        and bool(name[len(_NAMED_WORKSPACE_PREFIX) :].strip(". "))
        and not any(c in name for c in "/\\:\x00\n\r")
    )


#: The ``named-workspaces`` trees the current snapshot or restore works on. Set by the
#: command for one run (:func:`named_workspace_scope`); empty everywhere else, so a caller
#: that never sets it (the dashboard import, a pre-v3 bundle) restores none.
_NAMED_WORKSPACE_TREES: ContextVar[tuple[str, ...]] = ContextVar(
    "named_workspace_trees", default=()
)


#: The ``app-data`` trees of the current run, ``apps/<name>/data``; set and cleared with
#: the named workspace trees, and empty outside a run the same way.
_APP_DATA_TREES: ContextVar[tuple[str, ...]] = ContextVar("app_data_trees", default=())


def component_trees(name: str) -> tuple[str, ...]:
    """The trees component *name* carries in the current run."""
    if name == NAMED_WORKSPACES:
        return _NAMED_WORKSPACE_TREES.get()
    if name == APP_DATA:
        return _APP_DATA_TREES.get()
    return COMPONENTS[name].trees


def _hidden_app_leaves() -> tuple[tuple[str, ...], ...] | None:
    """Every leaf under ``apps/`` that Kiro Crew hides from its agents, folded.

    The core ``HIDDEN`` table and this host's installed apps' ``credentialMasks``, as
    ``sandbox_aliases._hidden_leaves`` combines them, plus each folder the agent tool gate
    fences whole because its declaration does not read cleanly (as
    ``credential_masks.tool_gate_home_rows`` reads them), read on each call and folded as
    :func:`_is_host_local` folds a name. ``None`` when the declarations cannot be read.
    """
    # Function-local, and read through the modules, so loading this one loads neither.
    from kiro_crew import sandbox_leaves
    from kiro_crew.apps import credential_masks as masks

    try:
        declared = masks.declared_crew_leaves()
        shipped = masks._gate_declarations(masks._builtin_manifests(), masks.CREDENTIAL_MASKS)
        unreadable = (*masks.tool_gate_crew_leaves().unreadable, *shipped[0].unreadable)
    except Exception:  # noqa: BLE001 - judged below as "cannot tell", never fatal here
        return None
    folded = (
        tuple(p.split(":", 1)[0].rstrip(". ").casefold() for p in PurePosixPath(leaf).parts)
        for leaf in (*sandbox_leaves._CREW_HIDDEN_LEAVES, *declared, *unreadable)
    )
    return tuple(parts for parts in folded if parts[:1] == (APPS_DIR,))


def app_data_trees(
    root: Path, *, left_out: list[tuple[str, bool]] | None = None
) -> tuple[str, ...]:
    """The ``apps/<name>/data`` trees under *root* (a data home or a bundle), sorted.

    Names only: each tree is judged where it is copied, by :func:`safe_tree_root`, so a
    ``data`` that is a link is recorded as skipped there (``snapshot_build``), and one
    that is absent is nothing to copy. An app folder that is a link is not listed, nor
    is one of the gateway's ``.``-prefixed sidecars beside the app folders.

    A folder Kiro Crew hides from its agents, or hides a file inside, is not listed either
    (:func:`_hidden_app_leaves`), so neither staging nor a restore touches it: carried
    without its hidden files, a replace would delete the target's own. When the hidden
    leaves cannot be read, no folder is listed. Each tree kept out is appended to
    *left_out* as ``(tree, whether the leaves were read)``.
    """
    try:
        entries = list(os.scandir(root / APPS_DIR))
    except (FileNotFoundError, NotADirectoryError):
        return ()
    trees = sorted(
        f"{APPS_DIR}/{entry.name}/data"
        for entry in entries
        if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False)
    )
    if not trees:
        return ()
    hidden = _hidden_app_leaves()
    carried: list[str] = []
    for tree in trees:
        parts = tuple(p.split(":", 1)[0].rstrip(". ").casefold() for p in PurePosixPath(tree).parts)
        # The leaf is the folder, lies under it, or (the safe direction) above it.
        if hidden is not None and not any(
            leaf[: len(parts)] == parts[: len(leaf)] for leaf in hidden
        ):
            carried.append(tree)
        elif left_out is not None:
            left_out.append((tree, hidden is not None))
    return tuple(carried)


@contextmanager
def named_workspace_scope(trees: tuple[str, ...] = ()) -> Iterator[None]:
    """Hold *trees* as this run's ``named-workspaces`` trees, and clear them on exit.

    :func:`set_named_workspace_trees` inside the block replaces the value; the exit still
    restores what was there before the block.
    """
    token = _NAMED_WORKSPACE_TREES.set(tuple(trees))
    app_token = _APP_DATA_TREES.set(())
    try:
        yield
    finally:
        _APP_DATA_TREES.reset(app_token)
        _NAMED_WORKSPACE_TREES.reset(token)


def set_app_data_trees(trees: tuple[str, ...]) -> None:
    """Replace this run's ``app-data`` trees (inside :func:`named_workspace_scope`)."""
    _APP_DATA_TREES.set(tuple(trees))


def set_named_workspace_trees(trees: tuple[str, ...]) -> None:
    """Replace this run's ``named-workspaces`` trees (inside :func:`named_workspace_scope`)."""
    _NAMED_WORKSPACE_TREES.set(tuple(sorted(t for t in trees if is_named_workspace_tree(t))))


class ComponentRefused(Exception):
    """A requested component cannot ride a bundle of the requested purpose."""


def resolve_components(requested: list[str] | None, purpose: Purpose) -> list[str]:
    """Return the component names to stage, or raise :class:`ComponentRefused`.

    ``None`` means every component except the opt-in ones (`_OPT_IN_COMPONENTS`), which
    ride only when named. The two refusals are the seam's whole point:
    an unknown name never silently stages nothing, and an ``UNRESOLVED`` component
    never rides a ``SHARE`` bundle just because nobody wrote the policy down.

    Duplicates are collapsed, ORDER PRESERVED. Without that, ``--components config,config``
    reaches the staging pass twice for one component, and the second pass hits the exclusive
    create the pinned primitives make -- an uncaught ``FileExistsError`` traceback rather
    than a snapshot. A repeated name is a typo, not a request to stage anything twice, so
    the honest reading is to collapse it rather than to refuse the run.
    """
    names = (
        [c for c in COMPONENTS if c not in _OPT_IN_COMPONENTS]
        if requested is None
        else list(dict.fromkeys(requested))
    )
    unknown = [c for c in names if c not in COMPONENTS]
    if unknown:
        raise ComponentRefused(
            f"unknown component(s): {', '.join(sorted(unknown))} "
            f"(known: {', '.join(sorted(COMPONENTS))})"
        )
    if purpose is Purpose.SHARE:
        blocked = [c for c in names if COMPONENTS[c].policy is SecretPolicy.UNRESOLVED]
        if blocked:
            raise ComponentRefused(
                f"component(s) {', '.join(sorted(blocked))} have no share-safe policy, "
                f"so they cannot ride a '{Purpose.SHARE.value}' bundle. Whether a "
                f"component is safe to hand to someone else is a question about its "
                f"CONTENT — a workspace file, a skill, a cron's env map or a pasted "
                f"lesson can each hold a token — and no component is certified yet. "
                f"Use --purpose {Purpose.BACKUP.value} to back up onto a host you "
                f"control."
            )
    return names


# Derived views, kept because callers and tests read them as the component tables.
CORE_FILES: dict[str, tuple[str, ...]] = {
    name: spec.files for name, spec in COMPONENTS.items() if spec.files
}


# Every core-file name, flattened across components. DERIVED, never hand-listed: recovery
# uses it to tell "this run would have created a regular FILE here" from "something else's
# directory is standing at that name", and a hand-kept copy of the list would drift from the
# component specs exactly when a new component is added -- which is when the distinction
# matters most.
CORE_FILES_FLAT: frozenset[str] = frozenset(f for files in CORE_FILES.values() for f in files)


# Core files that are DERIVED: regenerable from the payload they index, and dropped from an
# off-host bundle by the redaction pass for exactly that reason. Replace has to answer for
# the consequence -- see `_drop_derived_indexes_absent_from_bundle`.
#
# Duplicated from `snapshot_redact._DERIVED_INDEXES` rather than imported: the snapshot
# facade loads that module LAZILY (through `snapshot._redactor`), and an eager import for
# one frozenset would pull it onto the gateway's boot path. A test asserts the two sets
# agree, so a future divergence fails loudly instead of silently restoring a stale index.
_DERIVED_INDEXES: frozenset[str] = frozenset({"memory_index.db"})


# Component files whose consumers read a JSON OBJECT and degrade silently when they do
# not get one. `crons.json` is the sharpest case: its loader wraps `json.loads` in a
# `try` and falls back to "no jobs", and even a well-formed JSON *array* takes the
# `isinstance(data, dict) else []` branch — so a corrupt file discards every scheduled
# job while the restore reports success.
#
# Listed rather than derived, because "ends in .json" is not the property that matters:
# what matters is that a consumer treats an unreadable file as empty instead of as an
# error. A component file added here is validated before it can be installed.
# `mcp.json` is not listed: it is hand-edited and its reader accepts comments
# (`user_json.load_mcp_servers`), which this strict JSON check would refuse.
COMPONENT_JSON_OBJECTS: frozenset[str] = frozenset(
    {
        CRONS_HOME_FILE,
        "config.json",
        "config.local.json",
        "session_map.json",
        "hooks.json",
        "ui-prefs.json",
        "notification_settings.json",
        SKILL_USAGE_FILENAME,
    }
)

#: Component files whose readers expect a JSON LIST, held at restore to that root shape
#: with the reader's own parser: `user_json.loads_user_json` (drops a leading BOM), or
#: plain `json.loads` for those in `_STRICT_JSON_LISTS`.
COMPONENT_JSON_LISTS: frozenset[str] = frozenset(
    {"folders.json", "tags.json", "tag_boards.json", "recent_projects.json"}
)
#: `chat_api/project_lists._load_recent_projects` reads a BOM-prefixed file as empty.
_STRICT_JSON_LISTS: frozenset[str] = frozenset({"recent_projects.json"})

#: Those files whose stores read them through a helper that drops one leading UTF-8
#: byte-order mark (`read_config_text`, `loads_user_json`), so a restore accepts the mark
#: there too. `ui-prefs.json` keeps it refused: its file reader reads such a file as empty.
_BOM_TOLERANT_JSON_OBJECTS: frozenset[str] = frozenset(
    {"config.json", "config.local.json", "notification_settings.json"}
)

#: Those files whose stores parse their bytes with `json.loads` (the hook store, and the
#: scheduler's `decode_store`), so a restore parses them the same way: UTF-8 with or
#: without a byte-order mark, UTF-16 and UTF-32.
_BYTES_PARSED_JSON_OBJECTS: frozenset[str] = frozenset({"hooks.json", "crons.json"})


# Keys inside those files whose value must be a LIST OF OBJECTS, because a reader iterates
# the list and reads fields off each entry. An object at the top level is necessary and not
# sufficient: `{"jobs": ["x"]}` is a valid object whose consumer reaches `.get` on a `str`
# and raises halfway through a merge, with live state already partly changed.
_JSON_OBJECT_LISTS: dict[str, tuple[str, ...]] = {
    "crons.json": ("jobs",),
}


#: The one document a component TREE carries whose reader REFUSES a damaged file rather
#: than reading it empty: `crew_teams.read_teams` raises on anything its parser rejects,
#: which fails every team route and refuses every crew create with no in-product repair.
#: So a restore validates it with THAT parser (`crew_teams.read_document`), not with the
#: flat files' shape check -- a document the shape check admits and the parser refuses
#: (a bad id, an over-cap name, a newer version) would otherwise install and report success.
_TREE_DOCUMENT_VALIDATORS: tuple[tuple[str, str, str], ...] = (
    ("crew-teams", "crew-teams/teams.json", "crew_teams"),
)

#: The settings documents of the `config` component, the files a merge names when it
#: keeps this install's copy. The component's other files are host runtime state.
_CONFIG_SETTINGS_DOCUMENTS: frozenset[str] = frozenset(
    {
        "config.json",
        "config.local.json",
        "hooks.json",
        "ui-prefs.json",
        "notification_settings.json",
        "mcp.json",
    }
)

#: The settings documents a running gateway applies within seconds of their installation.
#: A Replace leaves a live copy of these alone unless the user picks them by name
#: (``--include-config``, the import dialog's checkbox); a missing live file is still filled.
SETTINGS_PICK_FILES: tuple[str, ...] = ("config.json", "config.local.json", "hooks.json")

#: Files a MERGE deliberately never installs from the bundle, even when this install has
#: no copy. Kept beside the component tables so the pre-flight validator and the merge
#: driver cannot disagree about whether one of these files can reach a live consumer.
_MERGE_NEVER_INSTALLS_FILES: frozenset[str] = frozenset({"config.local.json"})


#: Flat component files whose own store reader is stricter than "a JSON object". An
#: installed `{"prefs": []}` or `{"channel_settings": []}` passes that generic check and
#: reads back EMPTY, and a prefs document past the store's key or byte limit makes every
#: later save fail -- so an installed one is held to the same reader the dashboard
#: import uses. Keyed by file name; the value names the validator.
_FLAT_DOCUMENT_VALIDATORS: dict[str, str] = {
    "config.json": "config_document",
    "config.local.json": "config_document",
    "ui-prefs.json": "ui_prefs",
    "notification_settings.json": "notification_settings",
}


#: Component trees that are restored as ONE DOCUMENT under their owner's lock, never as a
#: directory swap. `crew-teams/` holds the team document AND the lock file every writer
#: of that document holds (`crew_teams.document_lock`); removing and recreating the
#: directory would hand a writer already inside the lock a file nobody else can see, and
#: its next commit would land over the restored document. So replace, merge and rollback
#: all go through `crew_teams.install_document` / `remove_document`, which take the same
#: lock and touch only `teams.json`. Keyed by tree name; the value is the document's
#: bundle-relative path, which is also the rollback target's granularity.
_LOCKED_DOCUMENT_TREES: dict[str, str] = {"crew-teams": "crew-teams/teams.json"}


# The tree counterpart of CORE_FILES. Derived from the same specs so a component that
# gains a tree is covered by everything keyed on this without a second edit.
COMPONENT_TREES: dict[str, tuple[str, ...]] = {
    name: spec.trees for name, spec in COMPONENTS.items() if spec.trees
}


# How a component is RESTORED, which is not derivable from what it declares. Both restore
# modes read these instead of naming components inline, so a component added to one of them
# needs no new branch on either path -- and a component in neither is visibly unrestorable
# rather than silently skipped.
#
#: Components whose declared FILES are moved aside and replaced one by one. `memory` is here
#: for its two databases; its TREES are handled separately because they are nested, overlap
#: `workspace` and carry their own clear-then-refill ordering.
_CORE_FILE_COMPONENTS: tuple[str, ...] = (
    "memory",
    "skills",
    "crons",
    "config",
    "notifications",
    "dashboard",
    "security",
)


#: Components restored as whole trees: replace removes the live tree and writes the
#: archive's, merge copies in without overwriting. Every member declares trees ONLY -- a
#: component with a flat file belongs above, where a file is moved aside and replaced.
#: The one exception is `skills`: its tree is restored here, its `skill-usage.json` above.
_WHOLE_TREE_COMPONENTS: tuple[str, ...] = (
    "workspace",
    "skills",
    "crew-teams",
    "artifacts",
    "uploads",
    "members",
    NAMED_WORKSPACES,
    APP_DATA,
)


#: Component trees whose ROOT may be a link this product follows on purpose.
#: `member_folder._open_folder` supports a ``members`` that is a link
#: (``members_is_link``), so a host set up that way is not an unsafe one. Staging records
#: the linked root as skipped rather than refusing the whole snapshot, and a replace whose
#: bundle does not carry the tree leaves it alone. A bundle never follows the link: the
#: archive is uploaded, and a link would ship whatever it names.
_LINKABLE_TREE_ROOTS: frozenset[str] = frozenset({"members"})


#: Components a MERGE does not restore, so it says so rather than importing them by halves.
#: The reason is the DATA's shape, not unfinished work, and :func:`_do_merge` states it at
#: the refusal. Replace restores them completely, which is why this is a mode restriction
#: and not a gap in the component. A Bot's folder is keyed by a slug two machines can
#: share for different Bots, and its files describe each other (the welcome markers, the
#: activity log), so filling in whichever files the live folder lacks would mix two Bots.
_REPLACE_ONLY_COMPONENTS: tuple[str, ...] = ("artifacts", "uploads", "members")


# Databases this product owns that live INSIDE a component tree rather than at the top
# level. Paths are relative to a bundle root, POSIX-separated.
#
# They cannot be derived from `ComponentSpec.files`, which names only top-level files, so
# they are listed. The list is what separates "our database, broken bundle" from "a `.db`
# the operator happens to keep in their own folder": everything here is validated as
# strictly as `memory.db`, and everything else under a tree is only checked when it opens
# as a database at all. A product database added under a tree and left off this list is
# validated leniently, which is the failure this comment exists to prevent.
PRODUCT_TREE_DATABASES: frozenset[str] = frozenset(
    {
        "workspace/knowledge/knowledge.db",
    }
)


def is_product_tree_database(rel: str) -> bool:
    """Is the bundle-relative path *rel* a database this product owns inside a tree?

    The set above lists the FIXED paths. A named store's vector file and index sit at
    ``memory_stores/<name>/memory.db`` and ``.../memory_index.db``, where ``<name>`` is
    the operator's, so they cannot be listed and are recognised by shape instead --
    through the layout owner, so this module holds no second spelling of a store path.
    Both answers carry the same consequence: strict validation on the way in and on the
    way out, exactly as for ``memory.db`` at the root.
    """
    return rel in PRODUCT_TREE_DATABASES or bool(named_store_product_file(PurePosixPath(rel).parts))


COMPONENT_HELP = {name: spec.help for name, spec in COMPONENTS.items()}


VALID_COMPONENTS: tuple[str, ...] = tuple(COMPONENTS)


def _facade() -> ModuleType:
    """``kiro_crew.snapshot``, read from ``sys.modules`` when called: the owners' patch target.

    The owner modules call the helpers and read the limits a test replaces on the facade --
    ``_copytree_safe``, ``_do_replace_mutations``, ``sqlite3``, ``_MAX_ARCHIVE_MEMBERS`` and
    the like -- through this, so a patch of one of those names on ``kiro_crew.snapshot``
    reaches the owners' call sites as it reaches the facade's own code. Every other name an
    owner uses resolves in that owner's own globals. The facade is looked up, never
    imported: it imports every owner and is the only way into them, so it is loaded before
    any owner function runs, and no owner depends on it by import. A stored reference would
    go stale when a test purges and re-imports the facade. A function that reads the facade
    in a loop resolves it once, before the loop.
    """
    return sys.modules["kiro_crew.snapshot"]


def _mc_dir() -> Path:
    # Use the shared resolver so snapshot/restore honor the documented
    # KIROCREW_HOME override (and the same ~/.kiro/crew default) as every other
    # module — not an undocumented KIROCREW_DIR, which would make snapshots
    # silently target the real home even when state was relocated.
    from kiro_crew.config.loader import config_dir
    from kiro_crew.cron_service.store_location import LEGACY_CRONS_FILE, migrate_legacy_store

    home = config_dir()
    # Every snapshot, restore, import and export reads the live cron store at its
    # current path, so a home the gateway has not started on since the move is moved now.
    if os.path.lexists(home / LEGACY_CRONS_FILE):
        migrate_legacy_store(home)
    return home


def safe_tree_root(root: Path, *, what: str, home: Path | None = None) -> Path | None:
    """Return *root* if it is the declared tree AND staying inside the data home.

    THE chokepoint for component tree roots, shared by staging, replace and merge.
    Two independent properties are required:

    **Containment** -- the resolved path is a STRICT descendant of the resolved home.
    ``Path.resolve()`` follows every link and junction; equality is refused because
    ``workspace/memory -> ..`` would sweep ``.env`` and ``sel_hmac.key`` into the archive.

    **Identity** -- no segment from the home down to the root is a link. A redirect
    inside the home (``workspace/memory -> ../apps``) passes containment but would
    upload other data under the component's name.
    """
    base = (home or _facade()._mc_dir()).resolve()
    try:
        resolved = root.resolve()
    except OSError as e:  # broken link, ELOOP, permission on an ancestor
        print(f"⚠️  Skipping unresolvable {what} ({e}): {root}")
        return None
    if base not in resolved.parents:
        print(f"⚠️  Skipping {what} that resolves outside {base}: {root} -> {resolved}")
        return None
    # Identity. Walk the segments BELOW the home only: the home itself is allowed to
    # sit behind a link (a real one often does), and resolving it once already accounted
    # for that. Climbing stops as soon as a parent resolves to the home, so a link above
    # the home is never mistaken for a redirect within it.
    probe = root.absolute()
    while True:
        if platform_compat.is_link_or_junction(probe):
            print(
                f"⚠️  Skipping {what} that is reached through a link: {probe}. "
                "A component tree must be the declared directory, not a redirect to "
                "another one — the archive is uploaded, so a redirect would ship "
                "whatever the link points at."
            )
            return None
        parent = probe.parent
        if parent == probe:
            break
        try:
            if parent.resolve() == base:
                break
        except OSError:
            break
        probe = parent
    return root


def _want(components: list[str] | None, name: str) -> bool:
    return components is None or name in components


class UnsafeComponentRoot(Exception):
    """A selected component's tree root does not resolve inside the data home.

    Raised rather than skipped: a bundle whose manifest claims a component it could not
    read is a backup that lies about its contents, which is worse than a refusal.
    """
