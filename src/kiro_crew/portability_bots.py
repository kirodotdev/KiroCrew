"""The instance import's per-Bot restore: the steps `portability.apply_import_zip` runs.

An instance import keeps every Bot whole or says what is missing (per Bot for the
first ``MAX_BOT_ROWS`` by name, then as a count). The work is split
by store into the ``portability_bot_*`` units, and this module runs them in order:

1. :func:`before_import`, before the mode branch, reads the archive's binding files as
   claims that can only veto a rebuilt binding (the Replace strip would remove them),
   and records which Bots this install had, so a later step can tell a Bot's own
   existing entry from one another Bot of that name or slug left here.
2. Replace passes :data:`INSTANCE_REPLACE_COMPONENTS`, so the destination's artifact
   library, uploads, Bot folders (``members/``) and dashboard files (folders, tags, tag
   boards, recents) are never cleared by an instance import, and an archive's
   ``members/`` tree is never installed; the import adds the archive's chat folders
   itself, add-only.
3. :func:`merge_roster_step`, in a Merge right after the named-store merge, keeps the
   archive Bots that are already here (an install merging its own export) and adds the
   ones that are free, on a destination that kept its own config, unless the locked
   write judges no Bot (``portability_bot_roster.merge_roster``), when it skips them all.
   A Replace keeps a live ``config.json`` unless the settings are picked, so one that
   kept it over the archive's runs the same step right after the replace
   (:func:`replace_roster_step`).
4. :func:`prepare_bots` loads the destination config once, derives each imported
   Bot's DM-thread slot from it, and judges each Bot's binding with the rebuild's
   own ladder (``portability_bot_bindings.binding_ladder``);
   :func:`allowed_member_stems` lets the chat merge install a Bot's thread only when
   that verdict keeps or rebuilds its binding, or the Bot was here before.
5. :func:`restore_bots` installs the Bot stores, writes the minimal crewmate files,
   rebuilds the bindings, lists the orphaned threads and writes ``summary["bots"]``.

Every step after the mode branch reports a failure in the summary and never raises:
the import has already written the data home by then, and a raised error would show a
failed import over one that landed. A memory-only import runs none of this.

"""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew import (
    platform_compat,
    portability_bot_bindings,
    portability_bot_crewmates,
    portability_bot_export,
    portability_bot_roster,
    portability_bot_stores,
)
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.portability_bot_bindings import REBUILD
from kiro_crew.portability_bot_types import (
    DECLARATIONS_NOT_CARRIED,
    LOAD_CONFIG,
    MEMBER_STORES_NOT_CARRIED,
    NOT_WHOLE_STATUSES,
    NOTICES,
    PARTS,
    RESERVED_DEFAULT_MEMBER,
    ImportedBot,
    PartOutcome,
    crewmate_file_state,
    declared_identities,
    is_reserved_bot_name,
    raw_entry_identity,
    raw_entry_slug,
    safe_path_component,
)
from kiro_crew.snapshot import COMPONENTS

logger = logging.getLogger("kiro_crew.portability")

#: The snapshot components an instance Replace restores: every one except the artifact
#: library, the uploads, the Bots' folders and the dashboard's four files. A whole-tree
#: component the archive carries is removed and refilled. An instance export carries only
#: the artifacts the roster's dashboards pin, so passing ``artifacts`` or ``uploads`` would
#: erase every other artifact or upload here. ``members`` would install a hand-built
#: archive's ``members/`` tree unchecked and remove every Bot folder it does not carry: a
#: Bot's folder files arrive only from ``bot-members/<slug>/`` (``BOT_MEMBERS_DIR``),
#: add-only through the checked Bot stores, and the CLI snapshot restore keeps its own
#: whole-tree Replace of ``members/``. ``dashboard`` (``folders.json``, ``tags.json``,
#: ``tag_boards.json``, ``recent_projects.json``) is left out: this install's tags, tag boards
#: and recents stay as they are, and the import adds the archive's chat folders to
#: ``folders.json`` itself, add-only (``import_folders``).
INSTANCE_REPLACE_COMPONENTS: tuple[str, ...] = tuple(
    name for name in COMPONENTS if name not in ("artifacts", "uploads", "members", "dashboard")
)

#: Most Bot rows a summary lists; ``bots_more`` counts the rest.
MAX_BOT_ROWS = 200
#: Most orphaned member threads a summary lists; ``bot_transcripts_orphaned_more``
#: counts the rest.
MAX_ORPHAN_ROWS = 200
#: Most destination Bot names one orphan row lists.
MAX_ORPHAN_CANDIDATES = 20
#: Most names the import reads from each of the manifest's Bot lists. The export
#: writes at most 500 and counts the rest in a ``_more`` key.
_MAX_MANIFEST_NAMES = 500

#: The manifest's record kinds and the notice each one raises.
_RECORD_NOTICES: tuple[tuple[str, str], ...] = (
    ("member-rules", "rules_not_carried"),
    ("member-goals", "goals_not_carried"),
)

#: The notice of a Bot whose dashboard page, put in force by this import from a record
#: or a package the archive carried, declares refresh scripts. Its ``items`` line and
#: the row's ``page_scripts`` carry the count.
PAGE_SCRIPTS_NOTICE = "page_scripts_off"


def _clip(text: object) -> str:
    from kiro_crew import portability

    return str(portability._clip(str(text)))


@dataclass
class RosterStep:
    """What the roster step decided: the Bot names to import, and the Bots it skipped.

    ``names`` is ``None`` when no step decided the roster Bot by Bot, and every agent
    of the installed config is then imported. That is so when this import installed
    the whole config (a Replace that installed ``config.json``, or a Merge into an
    install that had none), and in a Replace whose archive holds no ``config.json``
    once the vetting ran: the archive carried none, or the vetting refused the file
    and deleted it before the replace. This install's ``config.json`` then stays as it
    is, or absent when it has none, and no roster step runs. Otherwise the step decided
    the roster Bot by Bot (:attr:`added`).
    ``kept`` names the archive Bots the step kept as already here (also in
    ``names``; none when its locked write judged no Bot); their roster part is
    ``kept`` once :func:`prepare_bots` resolves them (else ``store_not_owned``,
    ``store_not_carried`` or ``unreadable_record``). ``slugs`` holds the archive slug of
    each skipped Bot. ``held`` names the archive Bots for whose name the step's scan
    gave an answer (``RosterMerge.held``). It is empty when the step has no scan
    result: no ``names`` are set, or every Bot was skipped ``config_rejected`` with
    none judged (:func:`_rejected_step`). ``replaced`` says the step ran in a Replace
    that kept this install's ``config.json`` (:func:`replace_roster_step`): when the
    archive carries named stores, the replace put them in place of this install's, so
    :func:`prepare_bots` also reports each Bot this install keeps whose store is not
    its own. ``way_out`` names the Bots such a step skipped whose line names the way
    out, a Replace with the settings picked (:func:`_way_out`).
    """

    names: list[str] | None = None
    skipped: list[PartOutcome] = field(default_factory=list)
    slugs: dict[str, str] = field(default_factory=dict)
    kept: list[str] = field(default_factory=list)
    held: frozenset[str] = frozenset()
    replaced: bool = False
    way_out: frozenset[str] = frozenset()

    @property
    def added(self) -> bool:
        """Whether the roster step decided the Bots (``names`` is set).

        Then :func:`prepare_bots` sets ``PreparedBots.roster_status``, the roster status
        of a Bot no roster row names, to ``added``, not ``imported``; a kept Bot that
        :func:`portability_bot_roster.imported_bots` resolves has its own ``kept`` row,
        one it cannot resolve a ``store_not_owned``, ``store_not_carried`` or
        ``unreadable_record`` one. It is set
        in a Merge that kept this install's ``config.json``, in a Replace that kept it
        over the archive's, and in a Merge whose archive config did not install
        (:func:`_rejected_step`: no name, every Bot ``config_rejected``).
        """
        return self.names is not None


@dataclass
class PreImport:
    """What the import read before its mode branch changed anything.

    ``claims`` is :func:`collect_claims`. ``destination`` holds each Bot this install
    had before the import, name -> ``(member_id, memory_store)``, from its own
    config document. ``archive_config`` is the archive's roster document: every
    Bot either archive config file names. ``archive_roster`` holds each Bot the
    archive's source ran, in the same shape as ``destination``
    (:func:`_archive_roster`; ``None``: not read, as for a ``PreImport`` made by hand).
    ``had_config`` says the destination had a config file, a ``config.json`` or a
    ``config.local.json`` entry (unread is had).
    ``sessions`` is the archive's ``sessions/`` listing
    (``portability_bot_bindings.sessions_listing``), taken once here and shared by the
    chat merge and the orphan list (``None``: not taken, each lists it itself);
    ``member_stems`` holds the member-thread transcript stems it carries.
    ``destination_slugs`` holds the slug of every Bot this install had, and
    ``reserved_slugs`` the slug this install's own config gave each reserved name
    (``portability_bot_types.is_reserved_bot_name``; :func:`_destination_reserved_slugs`),
    read here so a config the import installs never decides one.
    ``stores_here`` names each named memory store a Bot of ``destination`` is on that
    had a folder under ``memory_stores/`` then: one of them with no folder after the
    import was moved aside by a Replace (:func:`_moved_stores`).
    """

    claims: dict[str, Any] | None = None
    destination: dict[str, tuple[str, str]] = field(default_factory=dict)
    stores_here: frozenset[str] = frozenset()
    destination_slugs: frozenset[str] = frozenset()
    reserved_slugs: frozenset[str] = frozenset()
    archive_config: object = None
    archive_roster: dict[str, tuple[str, str]] | None = None
    had_config: bool = True
    member_stems: frozenset[str] = frozenset()
    sessions: dict[str, os.DirEntry] | None = None


@dataclass
class PreparedBots:
    """The imported Bots with their derived slots, and the roster outcomes so far.

    ``owned_slugs`` holds the slug of each imported Bot that this install already had
    (:func:`was_here`): an entry at one of its paths is its own. ``owned_names`` holds
    the names of those same Bots, for the crewmate step: a crewmate file is named by
    the Bot's name, and two names can derive one slug. ``carried_slugs``
    holds the slug of each imported Bot the archive's own config names as that same Bot
    (``PreImport.archive_roster``, by the same rule): the stores the archive holds at
    its slug were carried for it. ``None`` when no archive roster was read, which
    checks nothing. ``pre`` is the
    :class:`PreImport` this import read before its mode branch; ``claims``,
    ``sessions``, ``fresh_home`` (this install had neither config file before the
    import) and ``archive_bots`` (the archive config names a Bot) read it. ``config``
    is the destination config loaded once after the mode branch (``None`` when it
    could not be read), which every later step reads. ``verdicts`` holds, by Bot name,
    the binding verdict and generation (``portability_bot_bindings.binding_ladder``)
    judged for each Bot whose thread the archive carries; ``rebuild_bindings`` acts on
    it instead of judging again. ``in_roster`` names the Bots of the import the loaded
    installed config really holds (:func:`_in_roster`: an imported Bot, or one it could
    not set up, only when that config has an agent of its name); empty when that
    config cannot be read, so no row claims a Bot is there.
    ``withheld`` maps each imported
    Bot, whose member thread the archive carries and whose
    binding verdict (``portability_bot_bindings.binding_ladder``) neither keeps nor
    rebuilds it, to that verdict's reason: its transcript is not installed. A Bot
    this install had whose thread is here already is not listed.
    ``reserved_slugs`` holds the slugs this install's own config gave the reserved
    names before the import (``PreImport.reserved_slugs``), less every slug a Bot uses
    (an imported one, one of the installed config, or one this install had): their
    member threads are out of the Bot processing and judged by the chat merge like any
    chat.
    ``unproven_files`` names each imported Bot whose crewmate part is not ``not_needed``
    and whose crewmate file is the minimal file right after the crewmate step, unless
    the manifest proves the Bot ran on its own crewmate file at the source
    (:func:`_unproven_files`). :func:`restore_bots` sets
    it; the import's template warning does not count those files as installed.
    ``moved_stores`` maps each Bot this install keeps whose store folder a Replace
    moved aside (:func:`_moved_stores`) to the place that folder is kept at
    (:func:`_backup_place`). ``way_out`` names the archive Bots whose line names the
    way out, a Replace with the settings picked (``RosterStep.way_out``): those the
    roster step of a Replace that kept this install's ``config.json`` skipped for a
    reason other than ``config_rejected``, for whose name the step's scan gave no
    answer, and whose archive entry names the default store, no store, or a store the
    replace installed.
    """

    bots: list[ImportedBot] = field(default_factory=list)
    outcomes: list[PartOutcome] = field(default_factory=list)
    slugs: dict[str, str] = field(default_factory=dict)
    roster_status: str = "imported"
    owned_slugs: frozenset[str] = frozenset()
    owned_names: frozenset[str] = frozenset()
    carried_slugs: frozenset[str] | None = None
    pre: PreImport = field(default_factory=PreImport)
    config: Any = None
    withheld: dict[str, str] = field(default_factory=dict)
    reserved_slugs: frozenset[str] = frozenset()
    verdicts: dict[str, tuple[PartOutcome, str]] = field(default_factory=dict)
    in_roster: frozenset[str] = frozenset()
    unproven_files: frozenset[str] = frozenset()
    moved_stores: dict[str, str] = field(default_factory=dict)
    way_out: frozenset[str] = frozenset()

    @property
    def claims(self) -> dict[str, Any] | None:
        return self.pre.claims

    @property
    def sessions(self) -> dict[str, os.DirEntry] | None:
        return self.pre.sessions

    @property
    def fresh_home(self) -> bool:
        return not self.pre.had_config

    @property
    def archive_bots(self) -> bool:
        return bool(_archive_agents(self.pre.archive_config))


def collect_claims(snap: Path) -> dict[str, Any] | None:
    """The archive's binding files by slug, read before anything can remove them.

    ``None`` when they could not be read at all: a claim can only veto a rebuilt
    binding, so an unread claim set rebuilds none (fail closed, `restore_bots`).
    """
    try:
        claims = portability_bot_bindings.read_archive_binding_claims(snap)
    except Exception:  # noqa: BLE001 - any failure only withholds the rebuild
        logger.warning("Could not read the archive's Bot binding claims", exc_info=True)
        return None
    return claims if isinstance(claims, dict) else None


def _destination_document(mc: Path) -> Mapping[str, Any] | None:
    """This install's config document (``portability_bot_export.read_effective_document``)."""
    try:
        return portability_bot_export.read_effective_document(str(mc))
    except Exception:  # noqa: BLE001 - an unread roster owns nothing
        logger.warning("Could not read this install's Bot roster", exc_info=True)
        return None


def destination_bots(mc: Path, doc: Any = LOAD_CONFIG) -> dict[str, tuple[str, str]]:
    """This install's Bots as its config names them: name -> (member_id, store).

    Read as a document (``portability_bot_export.read_effective_document``: ``config.json``
    with ``config.local.json`` merged over it), never through the loader; *doc* is that
    document when the caller read it already. Each entry's
    identity is ``portability_bot_types.raw_entry_identity``, so a version-1 Bot is
    listed with an empty ``member_id``; an entry with no identity (not an object, or a
    value that is not a string) is not listed: it can be the same Bot as no archive
    Bot. Empty when there is no readable config. The rule is
    ``portability_bot_types.declared_identities``, the one an export lists the Bots of
    its settings by.
    """
    if doc is LOAD_CONFIG:
        doc = _destination_document(mc)
    return declared_identities(doc)


def _sessions_listing(snap: Path) -> dict[str, os.DirEntry] | None:
    try:
        return portability_bot_bindings.sessions_listing(snap)
    except Exception:  # noqa: BLE001 - not taken: each step lists it itself
        logger.warning("Could not list the archive's chats", exc_info=True)
        return None


def _archive_member_stems(snap: Path, listing: dict[str, os.DirEntry] | None) -> frozenset[str]:
    try:
        return frozenset(portability_bot_bindings.archive_member_stems(snap, listing=listing))
    except Exception:  # noqa: BLE001 - unlisted stems withhold nothing early
        logger.warning("Could not list the archive's member threads", exc_info=True)
        return frozenset()


def _destination_slugs(doc: Any) -> frozenset[str]:
    """The slug of every Bot (no reserved name) config document *doc* holds."""
    agents = doc.get("agents") if isinstance(doc, Mapping) else None
    if not isinstance(agents, Mapping):
        return frozenset()
    slugs = {_archive_slug(str(n), agents) for n in agents if not is_reserved_bot_name(n)}
    slugs.discard("")
    return frozenset(slugs)


def _destination_reserved_slugs(doc: Any) -> frozenset[str]:
    """The slug config document *doc* gives each reserved name it holds, and ``default``'s.

    The ``default`` agent's (``RESERVED_DEFAULT_MEMBER``) slug is always listed: from
    its entry when *doc* has one, else the slug its name derives. The loader gives an
    install a ``default`` agent whatever the document holds (an empty or degraded
    ``agents`` table, or no readable config at all), and the import may install a
    config that has one, so a ``default`` thread is never judged as a Bot's. A slug a
    Bot uses is taken out again (:func:`_reserved_slugs`).
    """
    agents = doc.get("agents") if isinstance(doc, Mapping) else None
    if not isinstance(agents, Mapping):
        agents = {}
    slugs = {_archive_slug(str(n), agents) for n in agents if is_reserved_bot_name(n)}
    if RESERVED_DEFAULT_MEMBER not in agents:
        slugs.add(_archive_slug(RESERVED_DEFAULT_MEMBER, {}))
    slugs.discard("")
    return frozenset(slugs)


def _stores_with_a_folder(mc: Path, bots: Mapping[str, tuple[str, str]]) -> frozenset[str]:
    """The named stores the Bots of *bots* are on that have a folder under ``memory_stores/``.

    *bots* maps name -> ``(member_id, memory_store)``. The default store and a value
    that is no store name are left out. Never raises: a folder that cannot be looked
    at counts as absent, so nothing is later said to have been moved.
    """
    from kiro_crew.memory_stores import (
        DEFAULT_MEMORY_STORE,
        MEMORY_STORES_DIR_NAME,
        memory_store_name_defect,
    )

    here: set[str] = set()
    for _member_id, store in bots.values():
        try:
            if (
                store
                and store != DEFAULT_MEMORY_STORE
                and memory_store_name_defect(store) is None
                and (mc / MEMORY_STORES_DIR_NAME / store).is_dir()
            ):
                here.add(store)
        except Exception:  # noqa: BLE001 - an unseen folder is not claimed
            logger.debug("Could not look at memory store %r", store, exc_info=True)
    return frozenset(here)


def _moved_stores(mc: Path, config: Any, pre: PreImport) -> dict[str, str]:
    """The Bots this install keeps whose store folder a Replace moved aside: name -> store.

    A Bot counts when the installed *config* still holds it as the same Bot on the
    store it was on before the import (``PreImport.destination``), that store had a
    folder then (``PreImport.stores_here``) and nothing is at its path now. No step
    but a Replace takes away a store folder that was here before the import: when the
    archive carries named stores, it saves ``memory_stores/`` to a rollback folder,
    clears it and refills it from the archive. A store with no folder before
    the import is not listed: a version-1 Bot's named store can have none, and nothing
    was moved. Empty when *config* was not read. Never raises.
    """
    from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME

    moved: dict[str, str] = {}
    if config is None:
        return moved
    for name, (member_id, store) in pre.destination.items():
        try:
            agent = config.agents.get(name)
            if (
                agent is not None
                and (agent.member_id, agent.memory_store) == (member_id, store)
                and store in pre.stores_here
                and not os.path.lexists(mc / MEMORY_STORES_DIR_NAME / store)
            ):
                moved[name] = store
        except Exception:  # noqa: BLE001 - unknown: nothing is said to have moved
            logger.debug("Could not check the store of Bot %r", name, exc_info=True)
    return moved


def _backup_place(mc: Path, store: str) -> str:
    """Where a Replace kept store *store* aside, as a path relative to the data home.

    The last ``pre-restore-*`` folder by name under ``memory_stores/.member-backups/``
    that holds a folder of that name: ``snapshot._do_replace`` saves the named stores
    there before it clears them. That is the newest one unless ten or more rollback
    folders share one second. The backups folder itself when none is found. Never raises.
    """
    from kiro_crew.memory_stores import MEMBER_BACKUPS_DIR_NAME, MEMORY_STORES_DIR_NAME

    place = f"{MEMORY_STORES_DIR_NAME}/{MEMBER_BACKUPS_DIR_NAME}"
    try:
        saved = sorted(
            entry.name
            for entry in os.scandir(mc / MEMORY_STORES_DIR_NAME / MEMBER_BACKUPS_DIR_NAME)
            if entry.name.startswith("pre-restore-") and (Path(entry.path) / store).is_dir()
        )
    except OSError:
        return place
    return f"{place}/{saved[-1]}/{store}" if saved else place


def before_import(snap: Path, mc: Path, vetted_settings: Mapping[str, object]) -> PreImport:
    """Read, before the mode branch, what the later Bot steps need from before it. Never raises."""
    sessions = _sessions_listing(snap)
    doc = _destination_document(mc)
    destination = destination_bots(mc, doc)
    return PreImport(
        claims=collect_claims(snap),
        destination=destination,
        stores_here=_stores_with_a_folder(mc, destination),
        destination_slugs=_destination_slugs(doc),
        reserved_slugs=_destination_reserved_slugs(doc),
        archive_config=archive_config_to_install(vetted_settings)
        or archive_effective_config(vetted_settings),
        archive_roster=_archive_roster(vetted_settings),
        had_config=any(os.path.lexists(mc / f) for f in ("config.json", "config.local.json")),
        member_stems=_archive_member_stems(snap, sessions),
        sessions=sessions,
    )


def was_here(bot: ImportedBot, destination: Mapping[str, tuple[str, str]]) -> bool:
    """Whether this install had *bot* itself before the import (the same-Bot rule).

    The same name, the same ``member_id`` (empty on both sides for a version-1 Bot)
    and the same memory store; any other Bot that had the name or slug is a
    different Bot.
    """
    return destination.get(bot.name) == (bot.member_id, bot.memory_store)


def _archive_slug(name: str, agents: Mapping[str, Any]) -> str:
    """The slug the archive config gives Bot *name*, or ``""`` when it names none valid."""
    try:
        return raw_entry_slug(name, agents.get(name))
    except Exception:  # noqa: BLE001 - archive-authored; an unusable one shows no slug
        return ""


def _archive_agents(archive_config: object) -> dict[str, Any]:
    """The archive config's Bots by name: its ``agents`` table without ``default``."""
    agents = archive_config.get("agents") if isinstance(archive_config, dict) else None
    if not isinstance(agents, dict):
        return {}
    return {str(k): v for k, v in agents.items() if not is_reserved_bot_name(k)}


def archive_effective_config(vetted_settings: Mapping[str, object]) -> object:
    """The archive's config as its source install ran it.

    The vetted ``config.local.json`` object merged over the vetted ``config.json``
    object (empty when there is none) by the loader's ``_deep_merge``; with no vetted
    overlay object, the ``config.json`` value as it is. Neither input is written.
    """
    from kiro_crew.config.resolution import _deep_merge

    base = vetted_settings.get("config.json")
    overlay = vetted_settings.get("config.local.json")
    if not isinstance(overlay, dict):
        return base
    return _deep_merge(base if isinstance(base, dict) else {}, overlay)


def _archive_roster(vetted_settings: Mapping[str, object]) -> dict[str, tuple[str, str]]:
    """The Bots the archive's source ran, name -> ``(member_id, memory_store)``.

    Read from :func:`archive_effective_config`, the document an export names its
    ``bot-members/<slug>/`` folders by, with each identity ``raw_entry_identity`` (an
    entry with none is not listed). Empty unless the archive's ``config.json`` passed
    its vetting: an overlay alone does not say which Bot its source ran under a name,
    and an archive whose config was refused names none. So whose stores the archive
    holds at a slug is decided by a document the import accepted
    (``PreparedBots.carried_slugs``).
    """
    if not isinstance(vetted_settings.get("config.json"), dict):
        return {}
    roster: dict[str, tuple[str, str]] = {}
    for name, entry in _archive_agents(archive_effective_config(vetted_settings)).items():
        identity = raw_entry_identity(entry)
        if identity is not None:
            roster[name] = identity
    return roster


def archive_config_to_install(vetted_settings: Mapping[str, object]) -> object:
    """The document a Merge installs as ``config.json`` in an install that has none.

    The vetted archive ``config.json``, changed only for each Bot of
    :func:`archive_effective_config` that it does not hold as the same Bot
    (``portability_bot_roster.same_bot``): that Bot's ``agents`` entry, and the
    ``memory_stores`` and ``workspaces`` entries it names, are set to the effective
    document's where it holds them, so a Bot the archive's overlay adds or
    re-identifies is installed as the export named its files. For a same Bot the
    ``agents`` entry stays, and each ``memory_stores`` or ``workspaces`` entry it
    names is the effective document's: ``config.json`` may lack it, or hold a part
    the overlay completes. Nothing else of the overlay is taken. A section that is not
    an object counts as empty when an entry is set in it. ``None`` with no vetted
    ``config.json``. Neither input is written.
    """
    from kiro_crew.portability_bot_roster import same_bot

    base = vetted_settings.get("config.json")
    effective = archive_effective_config(vetted_settings)
    if not isinstance(base, dict) or not isinstance(effective, dict):
        return base
    out = dict(base)
    agents = base.get("agents")
    held: Mapping[str, Any] = agents if isinstance(agents, dict) else {}
    for name, entry in _archive_agents(effective).items():
        same = same_bot(name, entry, held)
        # The entry installed for a same Bot is config.json's: its names are declared.
        installed = held[name] if same else entry
        named = installed if isinstance(installed, dict) else {}
        for key, ref in (
            ("agents", name),
            ("memory_stores", named.get("memory_store")),
            ("workspaces", named.get("workspace")),
        ):
            section = effective.get(key)
            if isinstance(ref, str) and isinstance(section, dict) and ref in section:
                if same and key == "agents":
                    continue
                if out.get(key) is base.get(key):
                    out[key] = dict(base[key]) if isinstance(base.get(key), dict) else {}
                out[key][ref] = section[ref]
    return out


def merge_roster_step(
    mc: Path,
    vetted_settings: Mapping[str, object],
    summary: dict,
    *,
    stores_added: Iterable[str],
    config_installed: bool,
    teams_installed: bool = False,
) -> RosterStep:
    """Decide the roster of a Merge, then take back the stores of the Bots it skipped.

    :func:`_roster_step` decides which archive Bots are imported. The named-store merge
    ran before it and installed every archive store this install lacked, each Bot's
    private store included, so :func:`_withdraw_skipped_stores` then moves aside the ones
    whose Bot was not imported; each gets an ``items`` line saying it was not installed,
    and one saying where it is kept.
    :func:`replace_roster_step` calls this too, with the stores the replace installed
    as *stores_added*, and the private store of each Bot that step skipped goes back
    out by the same rule.
    """
    from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME

    added = frozenset(s for s in stores_added if isinstance(s, str))
    step = _roster_step(
        mc,
        vetted_settings,
        summary,
        stores_added=added,
        config_installed=config_installed,
        teams_installed=teams_installed,
    )
    archive = {
        **_archive_agents(archive_config_to_install(vetted_settings)),
        **_archive_agents(archive_effective_config(vetted_settings)),
    }
    notes: list[str] = []
    for store in _withdraw_skipped_stores(archive, step, added, notes=notes):
        summary["items"].append(
            f"{MEMORY_STORES_DIR_NAME}/{_clip(store)} (not installed: its Bot was not added)"
        )
    if notes:
        summary["items"].extend(notes)
    return step


def replace_roster_step(
    snap: Path, mc: Path, vetted_settings: Mapping[str, object], summary: dict
) -> RosterStep:
    """Decide the roster of a Replace that kept this install's ``config.json``.

    A Replace keeps a live ``config.json`` unless the settings are picked, so a plain
    one leaves the archive's Bots undeclared on an install that has a config. The
    Merge's step then decides their roster (:func:`merge_roster_step`, which reads
    ``settings_kept``): it keeps each archive Bot that is already here, adds each free
    one by the same add-only write, and names every other one with its reason. The
    stores this import created are the
    archive's named stores the replace installed: ``snapshot._do_replace`` clears
    ``memory_stores/`` and refills it from an archive that carries named stores, and
    an archive that carries none adds none and leaves the live stores. The archive's
    ``crew-teams`` document counts as installed when the archive carries one. Like
    the Merge's step, a roster write that fails skips the Bots it would have added.
    The step it returns is marked ``replaced`` and carries ``way_out``
    (:func:`_way_out`).
    """
    from kiro_crew import crew_teams
    from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME
    from kiro_crew.snapshot import _bundle_carries_named_stores

    added: list[str] = []
    try:
        if _bundle_carries_named_stores(snap):
            added = sorted(
                entry.name
                for entry in os.scandir(snap / MEMORY_STORES_DIR_NAME)
                if not entry.name.startswith(".")
                and entry.is_dir(follow_symlinks=False)
                and (mc / MEMORY_STORES_DIR_NAME / entry.name).is_dir()
            )
    except OSError:  # no store tree in the archive: the replace installed no store
        added = []
    teams = snap / crew_teams.TEAMS_DIR_NAME / crew_teams.TEAMS_FILE_NAME
    step = merge_roster_step(
        mc,
        vetted_settings,
        summary,
        stores_added=added,
        config_installed=False,
        teams_installed=teams.is_file(),
    )
    step.replaced = True
    step.way_out = _way_out(step, vetted_settings, frozenset(added))
    return step


def _way_out(
    step: RosterStep, vetted_settings: Mapping[str, object], installed: frozenset[str]
) -> frozenset[str]:
    """The Bots *step* skipped whose line names the way out, a Replace with the settings picked.

    Such a Replace installs each archive entry as it stands. A skipped Bot counts when
    all three of these hold. The step did not reject its entry (``config_rejected``).
    The step's scan gave no answer for its name (``RosterStep.held``): installed as its
    own agent, a Bot whose name a file holds runs on that file and its grants. The
    memory store its archive entry names is the default one, or none, or one of
    *installed*, the stores this replace installed. A Bot whose entry names any other
    store is left out whatever reason the step skipped it for: this replace installed
    no folder for that store, and one with the settings picked installs the same stores.

    The scan asks for the Bot's own name and reads what is at that name, so the rule
    is wrong at two edges. With no file at the name and an owner record that cannot be
    read, the scan gives no answer and the Bot counts, though that Replace cannot write
    its crewmate file (``not_written`` / ``write_failed``). An archive Bot that runs on
    another agent's name (its ``kiro_agent`` is not its own name) is left out when a
    file holds its own name here, though that Replace checks no file for it
    (``not_needed``).
    """
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    archive = {
        **_archive_agents(archive_config_to_install(vetted_settings)),
        **_archive_agents(archive_effective_config(vetted_settings)),
    }
    names: set[str] = set()
    for outcome in step.skipped:
        store = _private_store(archive.get(outcome.bot))
        carried = not store or store == DEFAULT_MEMORY_STORE or store in installed
        if carried and outcome.reason != "config_rejected" and outcome.bot not in step.held:
            names.add(outcome.bot)
    return frozenset(names)


def _private_store(entry: Any) -> str:
    """The memory store an archive agent entry names as its own, or ``""``."""
    store = entry.get("memory_store") if isinstance(entry, Mapping) else None
    return store if isinstance(store, str) else ""


def _stores_named_in(config: Any) -> set[str]:
    """Every store a ``memory_stores`` entry or an agent of *config* names."""
    return set(config.memory_stores) | {a.memory_store for a in config.agents.values()}


def _set_store_aside(aside: Path, store_dir: Path) -> bool:
    """Rename *store_dir* to *aside*, True when it went; one that will not move stays."""
    try:
        platform_compat.make_owner_only_dir(aside.parent)
        rename_with_retry(store_dir, aside)
    except OSError:
        logger.warning("memory store %s was not moved aside", store_dir.name, exc_info=True)
        return False
    return True


def _set_aside_unless_named(store: str, aside: Path) -> bool:
    """Move the folder of *store* to *aside* unless ``config.json`` names it; True when it went.

    The checks are those of ``memory_stores.retire_unpublished_allocation``, which
    deletes: the store namespace lock, which every create publishes under, is held
    over the read and the move, and ``config.json`` is read under its own lock. A
    config that cannot be read raises, and the store stays.
    """
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.memory_stores import _named_store_dir, memory_store_namespace_lock

    named = True

    def inspect(data: dict) -> None:
        nonlocal named
        agents, stores = data.get("agents"), data.get("memory_stores")
        named = (isinstance(stores, dict) and store in stores) or (
            isinstance(agents, dict)
            and any(isinstance(e, dict) and e.get("memory_store") == store for e in agents.values())
        )

    with memory_store_namespace_lock():
        update_config_locked(mutate=inspect)
        if named:
            return False
        return _set_store_aside(aside, _named_store_dir(store))


def _put_store_back(aside: Path, root: Path, store: str) -> None:
    """Rename *aside* to the free name ``root/store``; raise when anything is there.

    Under the namespace lock every store is created and published under. The rename
    itself refuses a taken name too: a plain POSIX one would replace an empty folder.
    ``NotImplementedError`` where the host has no such rename.
    """
    from kiro_crew.memory_stores import memory_store_namespace_lock

    with memory_store_namespace_lock(root):
        if platform_compat.IS_WINDOWS:
            rename_with_retry(aside, root / store)
            return
        src_fd = os.open(aside.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            dst_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                platform_compat.rename_noreplace(
                    aside.name, store, src_dir_fd=src_fd, dst_dir_fd=dst_fd
                )
            finally:
                os.close(dst_fd)
        finally:
            os.close(src_fd)


def _withdraw_skipped_stores(
    archive: Mapping[str, Any],
    step: RosterStep,
    stores_added: frozenset[str],
    *,
    notes: list[str] | None = None,
) -> list[str]:
    """Take back the private stores this import installed for archive Bots it did not import.

    A Bot the roster skips would otherwise leave its store here with no entry naming
    it, and the next import of the same archive would find that directory and skip the
    Bot with ``store_taken`` however the first conflict was cleared. A store goes back
    out when all of these hold: this import created it (*stores_added*); an archive Bot
    the step skipped names it as its ``memory_store`` (*archive*: every Bot either
    archive config file names); no Bot the step imports does; its name has the shape of
    a named store; and this install's config view (:func:`_installed_config`:
    ``config.json`` with the overlay, read after the roster write) names it in no
    ``memory_stores`` entry and no agent.

    The store is taken out under the store namespace lock, with ``config.json`` read
    again under its own lock (:func:`_set_aside_unless_named`), and a config that
    cannot be read keeps it. Nothing is deleted: the store is moved into
    ``memory_stores/.member-backups/skipped-<id>/``. The config view is then read
    once more; a store it names now, or one that cannot be checked, is moved back,
    or, when something is at its name by then, stays aside. Returns the names
    withdrawn, sorted, with one that another import took out first; *notes* gets a line
    for each store left aside here. Never raises: a store that stays is logged.
    """
    from kiro_crew.memory_stores import (
        DEFAULT_MEMORY_STORE,
        MEMBER_BACKUPS_DIR_NAME,
        MEMORY_STORES_DIR_NAME,
        memory_store_name_defect,
        memory_stores_root,
    )

    imported = {_private_store(archive.get(name)) for name in step.names or ()}
    candidates = {
        store
        for outcome in step.skipped
        if (store := _private_store(archive.get(outcome.bot))) in stores_added
        and store not in imported
        and store != DEFAULT_MEMORY_STORE
        and memory_store_name_defect(store) is None
    }
    if not candidates:
        return []
    try:
        named = _stores_named_in(_installed_config())
    except Exception:  # noqa: BLE001 - an unread config proves no store unreferenced
        logger.warning("Could not read the config to withdraw skipped Bots' stores", exc_info=True)
        return []
    root = memory_stores_root()
    notes = [] if notes is None else notes
    withdrawn: list[str] = []
    for store in sorted(candidates - named):
        aside = root / MEMBER_BACKUPS_DIR_NAME / f"skipped-{secrets.token_hex(8)}" / store
        try:
            removed = _set_aside_unless_named(store, aside)
        except Exception:  # noqa: BLE001 - the import goes on; the store stays
            logger.warning("Could not withdraw a skipped Bot's store", exc_info=True)
            removed = False
        if not removed:
            if os.path.lexists(root / store):
                logger.warning("import: a skipped Bot's store %r stayed installed", store)
            else:
                # Another import took it out first, and its own note names the place.
                withdrawn.append(store)
            continue
        line = f"{MEMORY_STORES_DIR_NAME}/{_clip(store)}"
        kept = f"{MEMORY_STORES_DIR_NAME}/{aside.relative_to(root).as_posix()}"
        # A save may have named it between the read above and the move.
        try:
            unnamed = store not in _stores_named_in(_installed_config())
        except Exception:  # noqa: BLE001 - unread: it may be named, so it goes back
            logger.warning("Could not read the config again", exc_info=True)
            unnamed = False
        if unnamed:
            withdrawn.append(store)
            notes.append(f"{kept} (the store this import installed, kept aside)")
            continue
        try:
            _put_store_back(aside, root, store)
        except Exception:  # noqa: BLE001 - the import goes on; the store stays aside
            logger.warning("import: the store %r stayed aside", store, exc_info=True)
            notes.append(f"{line} (named again: the one this import installed is at {kept})")
    return withdrawn


def _roster_step(
    mc: Path,
    vetted_settings: Mapping[str, object],
    summary: dict,
    *,
    stores_added: Iterable[str],
    config_installed: bool,
    teams_installed: bool = False,
) -> RosterStep:
    """Decide the roster of a Merge, after its settings and named-store merges ran.

    When the destination kept its own ``config.json`` (`_merge_settings` named it in
    ``settings_kept``), ``portability_bot_roster.merge_roster`` keeps the archive Bots
    that are already here and adds the ones that are free (unless its locked write
    judges no Bot, when it skips them all), and only those are
    imported. When *config_installed* (this Merge installed the config
    into an install that had none), that config is the roster and all of it is
    imported. Otherwise no Bot is imported: when the archive carried a config
    naming Bots that could not be installed, each of them gets a roster row
    ``skipped`` with reason ``config_rejected``. The archive's Bots are those of
    :func:`archive_effective_config`; when its overlay's ``agents`` is no object and it
    names none, each Bot of the archive's ``config.json`` gets that row.
    *teams_installed* says this import
    installed the archive's ``crew-teams`` document: ``merge_roster`` then releases
    no added name, so an added Bot is on each team that document lists its name on.
    A Replace that kept this install's ``config.json`` over the archive's runs this
    too (:func:`replace_roster_step`): the replace named the file in ``settings_kept``,
    and *stores_added* are the stores it installed.
    """
    archive_config = archive_effective_config(vetted_settings)
    agents = _archive_agents(archive_config)
    # Every Bot either archive config file names: the rows of a Merge that imports none.
    named = _archive_agents(archive_config_to_install(vetted_settings)) or agents
    if "config.json" not in summary.get("settings_kept", ()):
        return RosterStep() if config_installed else _rejected_step(named)
    if not agents or not isinstance(archive_config, Mapping):
        return _rejected_step(named)
    try:
        merged = portability_bot_roster.merge_roster(
            archive_config,
            mc,
            stores_added=frozenset(stores_added),
            teams_installed=teams_installed,
        )
    except Exception:  # noqa: BLE001 - a failed roster merge imports no archive Bot
        logger.warning("Could not merge the archive's Bot roster", exc_info=True)
        return _rejected_step(agents)
    slugs = {o.bot: _archive_slug(o.bot, agents) for o in merged.skipped}
    return RosterStep(
        names=merged.added + merged.kept,
        skipped=list(merged.skipped),
        slugs=slugs,
        kept=list(merged.kept),
        held=frozenset(merged.held),
    )


def _rejected_step(agents: Mapping[str, Any]) -> RosterStep:
    """A step that imports no Bot and skips each of *agents* with ``config_rejected``."""
    skipped = [PartOutcome(name, "roster", "skipped", "config_rejected") for name in agents]
    slugs = {o.bot: _archive_slug(o.bot, agents) for o in skipped}
    return RosterStep(names=[], skipped=skipped, slugs=slugs)


def _installed_config() -> Any:
    """The destination config as the import left it: the config view every Bot step reads.

    Built from the document with the loader's two pure stages
    (``loader_pipeline.read_config_document`` then ``build_config``), never through
    ``KiroCrewConfig.load``: its write-back (``persist_write_back``) migrates an
    unmigrated ``config.json`` on disk, and a Merge keeps this install's config as it
    is. The view differs from a full load only in the write-back's in-memory half,
    which it skips whole: the ``default`` crew row seeded when ``agents`` is empty,
    ``default_agent``, the star-default template moved into ``agent.default_agent``,
    ``connections_ui`` turned back on, and each confirmed superseded-default adoption
    (the legacy ``skills.lazy_load`` rewrite among them). No Bot step reads any of
    those (the reserved name is never a Bot). The validated-data cache is dropped
    before the read, so the import's own write is seen, and after it, so the next
    ordinary load reads the file and decides its migration itself.
    """
    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
    from kiro_crew.config.loader_pipeline import build_config, read_config_document

    _invalidate_config_cache()
    try:
        return build_config(read_config_document(), KiroCrewConfig)
    finally:
        _invalidate_config_cache()


def spec_pins_of(config: Any) -> dict[str, str]:
    """The spec pins of config view *config* (``agent_spec_pins._derive_pins``).

    ``{}`` for an unread config: no pin applies, the fail-closed reading
    ``agent_spec_pins.spec_pins`` gives a config it cannot load.
    """
    from kiro_crew import agent_spec_pins

    try:
        return agent_spec_pins._derive_pins(config)
    except Exception:  # noqa: BLE001 - no pins is the fail-closed reading
        logger.warning("Could not read the spec pins of the import's config", exc_info=True)
        return {}


def prepare_bots(mc: Path, step: RosterStep | None, pre: PreImport | None = None) -> PreparedBots:
    """The imported Bots and their DM-thread slots, through ``imported_bots``.

    *step* is the roster step of a Merge, or of a Replace that kept this install's
    ``config.json`` over the archive's, or ``None`` for any other Replace. That is one
    that installed the archive's ``config.json``, and one whose archive holds no
    ``config.json`` once the vetting ran (it carried none, or the vetting refused the
    file), which leaves this install's ``config.json`` as it is, or absent when it has
    none, and runs no roster step. With ``None``
    every agent of the installed
    config is imported. The installed config is loaded here, once, and kept on the
    result for every later step. When it cannot be read, the names are the step's, or
    when ``step.names`` is ``None`` the archive config's
    (*pre*), so every Bot is still reported (a summary row for the first
    ``MAX_BOT_ROWS`` by name, the rest counted). After a step marked ``replaced``,
    each Bot this install had that the step did not import is checked by the same
    rule and gets a roster row when its store is not its own
    (``store_not_carried``, ``store_not_owned`` or ``unreadable_record``). Never
    raises: a failure becomes a skipped roster row with reason
    ``unreadable_record`` for each Bot it covers.
    """
    step = step if step is not None else RosterStep()
    pre = pre if pre is not None else PreImport()
    archive_agents = _archive_agents(pre.archive_config)
    prepared = PreparedBots(
        outcomes=list(step.skipped),
        slugs=dict(step.slugs),
        roster_status="added" if step.added else "imported",
        pre=pre,
    )
    config: Any = None
    try:
        config = prepared.config = _installed_config()
        # The reserved ``default`` agent is not a Bot: no member thread, crewmate file or
        # dashboard belongs to it, so a Replace lists only the roster's Bots.
        installed = [n for n in config.agents if not is_reserved_bot_name(n)]
    except Exception:  # noqa: BLE001 - name the Bots another way; their rows say why
        logger.warning("Could not read the installed config", exc_info=True)
        installed = list(archive_agents)
    names = installed if step.names is None else list(step.names)
    try:
        prepared.bots, outcomes = portability_bot_roster.imported_bots(mc, names, config=config)
        prepared.outcomes.extend(outcomes)
        prepared.outcomes.extend(
            PartOutcome(b.name, "roster", "kept") for b in prepared.bots if b.name in step.kept
        )
    except Exception:  # noqa: BLE001 - the data home is written; report, never raise
        logger.warning("Could not read the imported Bots", exc_info=True)
        prepared.bots = []
        prepared.outcomes.extend(
            PartOutcome(name, "roster", "skipped", "unreadable_record") for name in names
        )
    # After a Replace that kept this install's config: when the archive carries named
    # stores, the replace put them in place of this install's. A Bot this install keeps
    # that the step did not import gets the row the reader's check gives it, when the
    # check gives one. It is no imported Bot and has no part.
    others = [n for n in pre.destination if n not in names] if step.replaced else []
    if others:
        _resolved, rows = portability_bot_roster.imported_bots(mc, others, config=config)
        prepared.outcomes.extend(rows)
    # A store folder that was here before the import and is not now was moved aside by a
    # Replace. Its Bot is no imported Bot. A version-1 Bot gets its row here, since the
    # reader's check on disk looks at version-2 Bots alone.
    moved = _moved_stores(mc, config, pre)
    reported = {o.bot for o in prepared.outcomes if o.reason == "store_not_carried"}
    prepared.outcomes.extend(
        PartOutcome(name, "roster", "skipped", "store_not_carried")
        for name in moved
        if name not in reported
    )
    prepared.bots = [bot for bot in prepared.bots if bot.name not in moved]
    prepared.moved_stores = {name: _backup_place(mc, store) for name, store in moved.items()}
    prepared.way_out = step.way_out
    for outcome in prepared.outcomes:
        if outcome.bot not in prepared.slugs:
            prepared.slugs[outcome.bot] = _installed_slug(outcome.bot, config, archive_agents)
    for bot in prepared.bots:
        prepared.slugs[bot.name] = bot.slug
    # A name the step skipped keeps the archive Bot's row, which is not in the roster.
    skipped = {outcome.bot for outcome in step.skipped}
    prepared.in_roster = _in_roster(config, names + [n for n in others if n not in skipped])
    here = [bot for bot in prepared.bots if was_here(bot, pre.destination)]
    prepared.owned_slugs = frozenset(bot.slug for bot in here)
    # By name for the crewmate step: its file is named by the Bot's name, and two
    # names can derive one slug.
    prepared.owned_names = frozenset(bot.name for bot in here)
    roster = pre.archive_roster
    if roster is not None:
        # The same-Bot rule again, against the archive's roster: only such a Bot's
        # slug names stores the archive carried for it.
        prepared.carried_slugs = frozenset(
            bot.slug
            for bot in prepared.bots
            if roster.get(bot.name) == (bot.member_id, bot.memory_store)
        )
    prepared.withheld, prepared.verdicts = _withheld_threads(mc, prepared, pre.member_stems)
    prepared.reserved_slugs = _reserved_slugs(config, prepared)
    return prepared


def _in_roster(config: Any, names: list[str]) -> frozenset[str]:
    """The Bots of *names* the loaded installed *config* holds; empty when it was not read.

    *names* are the Bots this import set out to import (the installed config's own, or
    the Merge roster step's added and kept ones): each counts only when that config
    really has an agent of that name, never because the step named it. Unknown when
    the config cannot be read, so no row then claims the Bot is there.
    """
    if config is None:
        return frozenset()
    try:
        agents = config.agents
        return frozenset(n for n in names if isinstance(n, str) and n in agents)
    except Exception:  # noqa: BLE001 - unknown: no row claims the Bot is there
        logger.warning("Could not read the installed roster's names", exc_info=True)
        return frozenset()


def _reserved_slugs(config: Any, prepared: PreparedBots) -> frozenset[str]:
    """The reserved names' slugs this install had (``PreImport.reserved_slugs``), less every Bot's.

    They come from the destination's own config as it was before the import, never
    from a config the import installed. A slug an imported Bot, a Bot the roster step
    skipped, any archive entry that is not a reserved name, a Bot of the installed
    config *config* or a Bot this install had uses is never one: its member threads
    are a Bot's, withheld or judged as one, never passed through as any chat.
    """
    from kiro_crew import members

    archive_agents = _archive_agents(prepared.pre.archive_config)
    used: set[str] = {bot.slug for bot in prepared.bots} | set(prepared.pre.destination_slugs)
    used.update(prepared.slugs.values())
    used.update(_archive_slug(name, archive_agents) for name in archive_agents)
    for name in getattr(config, "agents", None) or ():
        if is_reserved_bot_name(name):
            continue
        try:
            used.add(str(members.member_slug(name, config)))
        except Exception:  # noqa: BLE001 - no slug, nothing it could take from another
            logger.debug("No slug for agent %r", name, exc_info=True)
    return frozenset(prepared.pre.reserved_slugs - used - {""})


def _withheld_threads(
    mc: Path, prepared: PreparedBots, member_stems: frozenset[str]
) -> tuple[dict[str, str], dict[str, tuple[PartOutcome, str]]]:
    """``(withheld, verdicts)``, judged before the chat merge.

    *verdicts* holds the binding verdict (``portability_bot_bindings.binding_ladder``,
    the ladder the rebuild runs) of every Bot whose thread the archive carries.
    *withheld* maps Bot name -> why its archive thread is withheld. A Bot whose slug
    is in ``owned_slugs`` and whose thread is here already is never listed. Any other
    whose thread the archive carries is listed unless its verdict is ``kept`` or
    rebuilt; one whose verdict cannot be computed is listed with ``unreadable_record``.
    """
    owned = prepared.owned_slugs
    withheld: dict[str, str] = {}
    verdicts: dict[str, tuple[PartOutcome, str]] = {}

    def here_already(bot: ImportedBot, stem: str) -> bool:
        # An owned slug is exempt only for a thread this install has already: one
        # it does not have goes in under a binding that holds, as every other's.
        return bot.slug in owned and portability_bot_bindings._destination_transcript_exists(
            mc, stem
        )

    for bot in prepared.bots:
        stem = ""
        try:
            stem = portability_bot_bindings.member_stem(bot.slot_key)
            if stem not in member_stems:
                continue
            verdict = verdicts[bot.name] = portability_bot_bindings.binding_ladder(
                mc, bot, prepared.claims, prepared.config, owned_slugs=owned
            )
        except Exception:  # noqa: BLE001 - an unjudged binding opens no thread
            logger.warning("Could not judge the binding of Bot %r", bot.name, exc_info=True)
            if not here_already(bot, stem):
                withheld[bot.name] = "unreadable_record"
            continue
        if verdict[0].status not in ("kept", REBUILD) and not here_already(bot, stem):
            withheld[bot.name] = verdict[0].reason or "unreadable_record"
    return withheld, verdicts


def _installed_slug(name: str, config: Any, archive_agents: Mapping[str, Any]) -> str:
    """The slug *config* gives Bot *name*; the archive's when *config* is unread."""
    from kiro_crew import members

    if config is None:
        return _archive_slug(name, archive_agents)
    try:
        return str(members.member_slug(name, config))
    except Exception:  # noqa: BLE001 - a row without a slug still names the Bot
        return ""


def member_thread_withheld(allowed: Callable[[str], bool] | None, stem: str) -> bool:
    """Whether `_merge_sessions` withholds the archive transcript *stem*.

    It does when *stem* is a member thread (``portability_bot_bindings.is_member_stem``)
    that *allowed* does not accept. ``False`` when *allowed* is ``None``: the stem is
    judged like any other chat. The caller counts a withheld stem this install
    already holds as "already here" (nothing was lost), any other in
    ``sessions_member_withheld``.
    """
    if allowed is None or not portability_bot_bindings.is_member_stem(stem):
        return False
    return not allowed(stem)


def allowed_member_stems(
    bots: PreparedBots | Iterable[ImportedBot] | None,
) -> Callable[[str], bool] | None:
    """The `_merge_sessions` predicate: a member-thread stem of an imported Bot slot.

    A Bot in ``PreparedBots.withheld`` is left out: its binding will not be rebuilt,
    so its transcript is withheld (and listed as orphaned, unless a transcript of that
    stem is already here).
    A stem of a reserved Bot's slug (``PreparedBots.reserved_slugs``) is accepted: the
    chat merge installs it as any chat, when its file name is free.
    ``None`` (a memory-only import, which prepares no Bots) answers ``None``, which
    keeps the chat merge's judgement of a member thread as it is for any chat.
    """
    if bots is None:
        return None
    reserved: frozenset[str] = frozenset()
    if isinstance(bots, PreparedBots):
        reserved = bots.reserved_slugs
        bots = _thread_bots(bots)
    allowed: set[str] = set()
    for bot in bots:
        try:
            allowed.add(portability_bot_bindings.member_stem(bot.slot_key))
        except Exception:  # noqa: BLE001 - a slot with no stem installs no thread
            logger.warning("No transcript stem for Bot %r", bot.name, exc_info=True)
    if not reserved:
        return allowed.__contains__

    def accepted(stem: str) -> bool:
        return stem in allowed or portability_bot_bindings.stem_slug(stem) in reserved

    return accepted


def _thread_bots(bots: PreparedBots) -> list[ImportedBot]:
    """The imported Bots whose member thread the import installs (none withheld)."""
    return [bot for bot in bots.bots if bot.name not in bots.withheld]


def _read_manifest(snap: Path) -> dict:
    from kiro_crew import portability

    try:
        return portability._read_archive_object(snap / "MANIFEST.json")
    except Exception:  # noqa: BLE001 - an unreadable manifest declares nothing
        return {}


def _manifest_names(manifest: Mapping[str, Any], key: str) -> frozenset[str]:
    value = manifest.get(key)
    if not isinstance(value, list):
        return frozenset()
    return frozenset(v for v in value[:_MAX_MANIFEST_NAMES] if isinstance(v, str))


def _manifest_records(manifest: Mapping[str, Any]) -> dict[str, frozenset[str]]:
    value = manifest.get("member_records_not_carried")
    if not isinstance(value, dict):
        return {}
    records: dict[str, frozenset[str]] = {}
    for slug, kinds in list(value.items())[:_MAX_MANIFEST_NAMES]:
        if isinstance(slug, str) and isinstance(kinds, list):
            records[slug] = frozenset(k for k in kinds if isinstance(k, str))
    return records


def _more_count(manifest: Mapping[str, Any], key: str) -> int:
    value = manifest.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _per_bot(
    bots: list[ImportedBot],
    parts: Mapping[str, str],
    call: Callable[[list[ImportedBot]], Iterable[PartOutcome]],
) -> list[PartOutcome]:
    """Run *call* once with every Bot; *parts* maps each part the unit owns to its failed status.

    When that call raises it is not retried: what it wrote before raising is not
    known, so every Bot gets, for EVERY part in *parts*, that status with reason
    ``write_failed``.
    """
    if not bots:
        return []
    try:
        return list(call(list(bots)))
    except Exception:  # noqa: BLE001 - the data home is written; report every Bot's parts
        logger.warning("%s restore failed for every Bot", "/".join(parts), exc_info=True)
    return [
        PartOutcome(bot.name, part, status, "write_failed")
        for bot in bots
        for part, status in parts.items()
    ]


def _part_outcome(outcomes: list[PartOutcome], part: str) -> PartOutcome | None:
    """The one outcome a row reports for *part*: its first not-whole one, else its first."""
    mine = [o for o in outcomes if o.part == part]
    for outcome in mine:
        if outcome.status in NOT_WHOLE_STATUSES:
            return outcome
    return mine[0] if mine else None


def _part_status(outcomes: list[PartOutcome], part: str, default: str) -> str:
    """The status of :func:`_part_outcome` for *part*; *default* when no unit reported it."""
    chosen = _part_outcome(outcomes, part)
    return chosen.status if chosen is not None else default


def _part_reason(outcomes: list[PartOutcome], part: str) -> str:
    """The reason of :func:`_part_outcome` for *part*; ``""`` for none."""
    chosen = _part_outcome(outcomes, part)
    return chosen.reason if chosen is not None else ""


def _row(
    name: str,
    slug: str,
    outcomes: list[PartOutcome],
    notices: list[str],
    roster: str,
    *,
    in_roster: bool,
    page_scripts: int = 0,
) -> dict[str, Any]:
    """One ``summary["bots"]`` row.

    Every part's status, ``part_reasons`` (part -> the reason of that status, ``""``
    when none), the merged ``reasons`` list (kept for older readers), the notices and
    ``in_roster`` (the installed config holds the Bot after the import; ``False`` also
    when that config could not be read, so it is known only when ``True``). A Bot with
    the ``page_scripts_off`` notice also has ``page_scripts``, the number of refresh
    scripts its imported dashboard page declares; any other row has no such key.
    """
    row: dict[str, Any] = {"bot": _clip(name), "slug": _clip(slug)}
    # Every part, so a Bot that is not whole shows which: ``none`` where no unit reported
    # (the roster part: the roster status, ``added`` or ``imported``).
    for part in PARTS:
        row[part] = _part_status(outcomes, part, roster if part == "roster" else "none")
    row["part_reasons"] = {part: _part_reason(outcomes, part) for part in PARTS}
    reasons: list[str] = []
    for outcome in outcomes:
        if outcome.reason and outcome.reason not in reasons:
            reasons.append(outcome.reason)
    row["reasons"] = reasons
    row["notices"] = notices
    row["in_roster"] = in_roster
    if page_scripts:
        row["page_scripts"] = page_scripts
    return row


def _missing_text(outcomes: list[PartOutcome]) -> str:
    missing = []
    for part in PARTS:
        for o in outcomes:
            if o.part == part and not o.whole:
                text = f"{part.replace('_', ' ')} {o.status.replace('_', ' ')}"
                missing.append(f"{text}: {o.reason}" if o.reason else text)
    return "; ".join(missing)


def _destination_has_record(kind: str, slug: str) -> bool:
    """Whether this install holds a *kind* record for *slug*; ``False`` when unknown."""
    from kiro_crew.member_records import records_dir

    try:
        return os.path.lexists(records_dir(kind) / f"{slug}.json")
    except Exception:  # noqa: BLE001 - unknown reads as lost, so the notice is shown
        return False


def _notices_for(
    name: str,
    slug: str,
    abilities: Mapping[str, list[str]],
    records: Mapping[str, frozenset[str]],
) -> list[str]:
    """What Bot *name* arrived without: a notice only for something not here after the import."""
    notices = [n for n in abilities.get(name, []) if n in NOTICES]
    kinds = records.get(slug, frozenset())
    notices.extend(
        notice
        for kind, notice in _RECORD_NOTICES
        if kind in kinds and not _destination_has_record(kind, slug)
    )
    return notices


def _orphan_rows(rows: object) -> list[dict[str, Any]]:
    clipped: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        candidates = row.get("candidates")
        names = list(candidates) if isinstance(candidates, (list, tuple)) else []
        clipped.append(
            {
                "slug": _clip(row.get("slug", "")),
                "generation": _clip(row.get("generation", "")),
                "candidates": [_clip(n) for n in names[:MAX_ORPHAN_CANDIDATES]],
            }
        )
    return clipped


def restore_bots(
    snap: Path,
    mc: Path,
    summary: dict,
    *,
    bots: PreparedBots,
    installed_stems: Iterable[str],
    allow_unpinned: bool,
    manifest: Mapping[str, Any] | None = None,
) -> None:
    """Restore each imported Bot's stores, crewmate file and binding, and report.

    Runs ``install_bot_stores``, ``restore_crewmate_files``, ``rebuild_bindings``
    (each once with every Bot, see :func:`_per_bot`; a Bot in
    ``PreparedBots.withheld`` is not rebuilt and its binding is ``not_rebuilt`` with
    that reason) and then ``orphan_transcripts``, both on ``PreparedBots.config``,
    and writes the summary keys
    ``bots`` (``bots_more``), ``bot_transcripts_orphaned`` and the items lines, each
    also listed in ``report_items`` (:func:`report_lines`).
    ``bot_dashboards_not_carried`` is reported only when the archive config names at
    least one Bot, and ``bot_binding_claims_unread`` only when the archive holds more
    binding files than the import examines
    (``portability_bot_bindings.MAX_CLAIM_FILES``).
    ``bot_page_scripts_off`` is written only when the stores step put in force, for a
    listed Bot, a dashboard page that declares refresh scripts: one ``<Bot> (<count>)``
    string per such Bot, beside that Bot's ``page_scripts_off`` notice.
    ``PreparedBots.unproven_files`` is set right after the crewmate
    step, so it holds also when a later step fails. Never raises: a failure of the
    whole step sets ``bots_failed`` to the exception's class name, with an items line.
    """
    summary.setdefault("report_items", [])
    try:
        _restore_bots(
            snap,
            mc,
            summary,
            bots=bots,
            installed_stems=frozenset(installed_stems),
            allow_unpinned=allow_unpinned,
            manifest=_read_manifest(snap) if manifest is None else manifest,
        )
    except Exception as exc:  # noqa: BLE001 - the data home is written; report, never raise
        logger.warning("Bot restore failed", exc_info=True)
        failed = _clip(type(exc).__name__)
        summary["bots_failed"] = failed
        report_lines(summary, [f"bots (failed: {failed})"])
        _flag_refused(summary)


def report_lines(summary: dict, lines: Iterable[str]) -> None:
    """Append the Bot report *lines* to ``summary["items"]`` and list them in ``report_items``.

    ``items`` is the import's result list, returned in its JSON response (no CLI
    command runs this import). ``report_items`` holds exactly these strings,
    so the Portability tab can leave them out of its count of restored items
    without matching their text. Set (empty) whenever the Bot step ran.
    """
    lines = list(lines)
    summary["items"].extend(lines)
    summary.setdefault("report_items", []).extend(lines)


def _flag_refused(summary: dict) -> None:
    refused = summary.setdefault("refused_merges", [])
    if "bots" not in refused:
        refused.append("bots")


def _restore_bots(
    snap: Path,
    mc: Path,
    summary: dict,
    *,
    bots: PreparedBots,
    installed_stems: frozenset[str],
    allow_unpinned: bool,
    manifest: Mapping[str, Any],
) -> None:
    customised = _manifest_names(manifest, "crewmate_files_customised")
    records = _manifest_records(manifest)
    # The Bots the source ran whose declaration its archived settings do not carry: a
    # settings file behind a link declared them (``portability_bot_export``).
    left_out = _manifest_names(manifest, DECLARATIONS_NOT_CARRIED)
    imported = list(bots.bots)
    outcomes = list(bots.outcomes)
    owned = bots.owned_slugs
    claims = bots.claims

    # Each unit's call runs inside the capture, so one that raises costs that part
    # of every Bot, reported, and never the steps after it.
    store_notices: dict[str, list[str]] = {}
    # Bot name -> how many refresh scripts the page the stores step put in force declares.
    page_scripts: dict[str, int] = {}
    # Bot name -> what the stores step set aside or had to leave in place.
    store_notes: dict[str, list[str]] = {}
    outcomes += _per_bot(
        imported,
        {"dashboard": "not_restored", "briefing": "not_restored"},
        lambda some: portability_bot_stores.install_bot_stores(
            snap,
            mc,
            some,
            allow_unpinned=allow_unpinned,
            owned_slugs=owned,
            notices=store_notices,
            page_scripts=page_scripts,
            notes=store_notes,
            # The export left every Bot's member stores out (a linked ``members``
            # root, or a linked ``config.json``): a Bot with no carried store is then
            # not one that had none.
            not_carried=MEMBER_STORES_NOT_CARRIED in manifest,
            # The archive's folder at a slug goes only to the Bot it was carried for.
            carried_slugs=bots.carried_slugs,
            # A listed name's folder was carried for the Bot the source ran, and the
            # archive's settings declare another: nothing of it is installed here. A
            # store the archive lacks is not one such a Bot never had, unless this
            # install had the Bot itself before the import.
            withheld_for=left_out,
            not_carried_for=left_out - bots.owned_names,
        ),
    )
    minimal_kept: set[str] = set()
    crewmate_notices: dict[str, list[str]] = {}
    crewmates = _per_bot(
        imported,
        {"crewmate_file": "not_written"},
        lambda some: portability_bot_crewmates.restore_crewmate_files(
            some,
            # By name, not by slug: a crewmate file is named by the Bot's name.
            owned_names=bots.owned_names,
            fresh_home=bots.fresh_home,
            minimal=minimal_kept,
            notices=crewmate_notices,
            pins=spec_pins_of(bots.config),
        ),
    )
    outcomes += crewmates
    # Stored before any later step runs, so a step that raises does not lose it.
    bots.unproven_files = _unproven_files(crewmates, manifest)
    # A Bot whose thread was withheld has the binding verdict that withheld it.
    outcomes += [
        PartOutcome(name, "binding", "not_rebuilt", reason)
        for name, reason in bots.withheld.items()
    ]
    threads = _thread_bots(bots)
    outcomes += _per_bot(
        threads,
        {"binding": "not_rebuilt"},
        lambda some: portability_bot_bindings.rebuild_bindings(
            mc,
            some,
            claims,
            installed_stems,
            owned_slugs=owned,
            config=bots.config,
            verdicts=bots.verdicts,
        ),
    )
    try:
        found, orphans_more = portability_bot_bindings.orphan_transcripts(
            snap,
            threads,
            bots.config,
            mc=mc,
            listing=bots.sessions,
            passthrough_slugs=bots.reserved_slugs,
        )
        orphans = _orphan_rows(found)
    except Exception:  # noqa: BLE001 - the orphan list is a report; lose it, not the import
        logger.warning("Could not list the orphaned member threads", exc_info=True)
        orphans, orphans_more = [], 0
    outcomes += _left_out_rows(left_out, bots, outcomes)
    written = _minimal_file_bots(crewmates, minimal_kept)
    _write_summary(
        summary,
        bots,
        outcomes,
        orphans,
        _merged_notices(
            _ability_notices(imported, customised, written), crewmate_notices, store_notices
        ),
        records,
        manifest,
        archive_bots=bots.archive_bots,
        orphans_more=orphans_more,
        page_scripts=page_scripts,
        notes=store_notes,
    )


def _left_out_rows(
    left_out: Iterable[str], bots: PreparedBots, outcomes: Iterable[PartOutcome]
) -> list[PartOutcome]:
    """A roster row for each listed Bot that this install does not hold after the import.

    *left_out* are the names of the manifest's ``bot_declarations_not_carried``: the
    Bots the source ran whose declaration its archived settings do not carry. A name
    gets ``skipped`` / ``not_carried`` unless it is reserved, is an imported Bot,
    already has an outcome, or is an agent of the installed config (unread: it holds
    none). A name the install holds and did not import keeps what it has: whether it
    is the listed Bot cannot be told by a name.
    """
    seen = {bot.name for bot in bots.bots} | {outcome.bot for outcome in outcomes}
    try:
        held = set(bots.config.agents) if bots.config is not None else set()
    except Exception:  # noqa: BLE001 - an unread roster holds no name
        held = set()
    return [
        PartOutcome(name, "roster", "skipped", "not_carried")
        for name in sorted(left_out)
        if not is_reserved_bot_name(name) and name not in seen and name not in held
    ]


def _merged_notices(*maps: Mapping[str, Iterable[str]]) -> dict[str, list[str]]:
    """The steps' notices by Bot name, in step order, each notice once per Bot.

    The crewmate-file notices (``crewmate_file_notices``, then
    ``restore_crewmate_files(notices=...)``) come before the stores' notices
    (``install_bot_stores(notices=...)``); :func:`_notices_for` keeps only the
    closed ``NOTICES`` vocabulary.
    """
    merged: dict[str, list[str]] = {}
    for notices in maps:
        for name, listed in notices.items():
            mine = merged.setdefault(name, [])
            for notice in listed:
                if isinstance(notice, str) and notice not in mine:
                    mine.append(notice)
    return merged


def _proven_own_files(manifest: Mapping[str, Any]) -> Callable[[str], bool]:
    """Whether the manifest proves a Bot of that name ran on its own crewmate file.

    Only a ``bots_on_user_agents`` list of strings with no ``bots_on_user_agents_more``
    key proves anything: a name it does not hold had no user-level agent file at the
    source. Any other reading (absent, another type, a member that is not a string, a
    ``_more`` key of any value) proves no name.
    """
    listed = manifest.get("bots_on_user_agents")
    if (
        not isinstance(listed, list)
        or not all(isinstance(name, str) for name in listed)
        or "bots_on_user_agents_more" in manifest
    ):
        return lambda _name: False
    on_user_agents = frozenset(listed)
    return lambda name: name not in on_user_agents


def _unproven_files(
    crewmates: Iterable[PartOutcome], manifest: Mapping[str, Any]
) -> frozenset[str]:
    """``PreparedBots.unproven_files``: the stand-ins the manifest does not prove.

    A stand-in is a Bot whose crewmate part is not ``not_needed`` and whose crewmate
    file reads as the minimal file now (``crewmate_file_state``), whoever wrote it.
    A name that could not be a crewmate file name is never opened. When the reading
    fails, every Bot whose part is not ``not_needed`` is named, the strict answer.
    """
    needed = [o.bot for o in crewmates if o.status != "not_needed"]
    try:
        proven = _proven_own_files(manifest)
        return frozenset(
            name
            for name in needed
            if safe_path_component(name)
            and crewmate_file_state(name) == "minimal"
            and not proven(name)
        )
    except Exception:  # noqa: BLE001 - doubt names every Bot; the import goes on
        logger.warning("Could not tell which crewmate files are the Bots' own", exc_info=True)
        return frozenset(needed)


def _minimal_file_bots(
    crewmates: Iterable[PartOutcome], minimal_kept: Iterable[str]
) -> frozenset[str]:
    """The Bots that run on the minimal crewmate file after the import, with no added abilities.

    Each Bot whose minimal file this import wrote, and each Bot this install did not
    have whose kept file the crewmate step itself judged the minimal file
    (*minimal_kept*, filled by ``portability_bot_crewmates.restore_crewmate_files``),
    when its outcome is still ``kept``.
    """
    minimal = frozenset(minimal_kept)
    return frozenset(
        o.bot
        for o in crewmates
        if o.status == "written" or (o.status == "kept" and o.bot in minimal)
    )


def _ability_notices(
    imported: list[ImportedBot], customised: frozenset[str], written: frozenset[str]
) -> dict[str, list[str]]:
    """``crewmate_file_notices``: Bot name -> its crewmate-file notices.

    *written* names the Bots that run on the minimal crewmate file after the import
    (:func:`_minimal_file_bots`): only they get ``starting_abilities_only``, for an
    exported file with additions (*customised*). A Bot whose crewmate part is
    ``not_written`` gets that part's status instead.
    """
    try:
        return portability_bot_crewmates.crewmate_file_notices(
            imported, customised, written=written
        )
    except Exception:  # noqa: BLE001 - the notice is the archive's own list; say it anyway
        logger.warning("Could not read the crewmate-file notices", exc_info=True)
        return {
            b.name: ["starting_abilities_only"]
            for b in imported
            if b.name in customised and b.name in written
        }


def _write_summary(
    summary: dict,
    bots: PreparedBots,
    outcomes: list[PartOutcome],
    orphans: list[dict[str, Any]],
    abilities: Mapping[str, list[str]],
    records: Mapping[str, frozenset[str]],
    manifest: Mapping[str, Any],
    *,
    archive_bots: bool,
    orphans_more: int = 0,
    page_scripts: Mapping[str, int] | None = None,
    notes: Mapping[str, list[str]] | None = None,
) -> None:
    by_bot: dict[str, list[PartOutcome]] = {}
    for outcome in outcomes:
        by_bot.setdefault(outcome.bot, []).append(outcome)
    for bot in bots.bots:
        by_bot.setdefault(bot.name, [])
    imported = {bot.name for bot in bots.bots}
    rows: list[dict[str, Any]] = []
    lines: list[str] = []
    # ``<Bot> (<count>)`` for each listed Bot whose imported page declares refresh scripts.
    scripts_off: list[str] = []
    any_refused = False
    more = 0
    for name in sorted(by_bot, key=lambda n: (n.casefold(), n)):
        parts = by_bot[name]
        whole = all(o.whole for o in parts)
        # Any Bot that is not whole makes the import a refused merge, an archive Bot
        # the roster step did not add included: the archive held it and it is not here.
        any_refused = any_refused or not whole
        if len(rows) >= MAX_BOT_ROWS:
            # Past the cap a Bot is only counted: no row, no notice read, no line.
            more += 1
            continue
        slug = bots.slugs.get(name, "")
        # A notice says what an imported Bot arrived without; a skipped Bot has its row.
        notices = _notices_for(name, slug, abilities, records) if name in imported else []
        # The stores step counted the refresh scripts of the page it put in force for this Bot.
        scripts = (page_scripts or {}).get(name, 0) if name in imported else 0
        if scripts:
            notices.append(PAGE_SCRIPTS_NOTICE)
            scripts_off.append(f"{_clip(name)} ({scripts})")
        rows.append(
            _row(
                name,
                slug,
                parts,
                notices,
                bots.roster_status,
                in_roster=name in bots.in_roster,
                page_scripts=scripts,
            )
        )
        if not whole:
            missing = _missing_text(parts)
            if name in bots.way_out:
                # Skipped by the roster step of a Replace that kept this install's settings.
                missing += "; a Replace that also replaces the settings installs this Bot"
            lines.append(f"bot {_clip(name)} (not whole: {missing})")
        if name in bots.moved_stores:
            # The place is this install's own text and is written whole: the backups
            # folder, a rollback folder's name and a store name that passed its check.
            lines.append(
                f"bot {_clip(name)} (memory store moved aside by this Replace: "
                f"{bots.moved_stores[name]})"
            )
        # This install's own text, like the line above: paths under a checked slug.
        lines.extend(f"bot {_clip(name)} ({note})" for note in (notes or {}).get(name, ()))
        for notice in notices:
            if notice == PAGE_SCRIPTS_NOTICE:
                # One line with the count and where the scripts wait, not the bare word.
                lines.append(
                    f"bot {_clip(name)} (page scripts: {scripts}, from the archive; a new "
                    "or changed one is off until you turn it on in Schedule)"
                )
                continue
            lines.append(f"bot {_clip(name)} (notice: {notice})")
    summary["bots"] = rows
    if scripts_off:
        # A name list in the form of the import's switched-off lists (``paused_crons``):
        # the Portability tab names these Bots beside the link to Schedule.
        summary["bot_page_scripts_off"] = scripts_off
    if more > 0:
        summary["bots_more"] = more
        lines.append(f"bots ({more} more not listed)")
    summary["bot_transcripts_orphaned"] = orphans
    if orphans_more:
        summary["bot_transcripts_orphaned_more"] = orphans_more
    # An archive with no Bot carried no dashboard to lose, whatever its age.
    if archive_bots and "bot_stores" not in manifest:
        summary["bot_dashboards_not_carried"] = True
        lines.append("bot dashboards (not carried: the archive was made before Bot stores)")
    # Binding files past the read cap were counted and never opened. Say how many: a
    # Bot one of them may name has its binding ``not_rebuilt`` / ``unreadable_record``.
    claims_unread = portability_bot_bindings.unread_claims(bots.claims)
    if claims_unread:
        summary["bot_binding_claims_unread"] = claims_unread
        lines.append(
            f"bot bindings ({claims_unread} archive binding files past the first "
            f"{portability_bot_bindings.MAX_CLAIM_FILES} were not read)"
        )
    records_more = _more_count(manifest, "member_records_not_carried_more")
    if records_more:
        summary["member_records_not_carried_more"] = records_more
        lines.append(f"bots ({records_more} more had rules or goals that were not carried)")
    customised_more = _more_count(manifest, "crewmate_files_customised_more")
    if customised_more:
        summary["crewmate_files_customised_more"] = customised_more
        lines.append(f"bots ({customised_more} more had added abilities that were not carried)")
    declared_more = _more_count(manifest, f"{DECLARATIONS_NOT_CARRIED}_more")
    if declared_more:
        summary[f"{DECLARATIONS_NOT_CARRIED}_more"] = declared_more
        lines.append(
            f"bots ({declared_more} more were declared in a linked settings file and not carried)"
        )
    # Every import of an archive that lists such a Bot says so, whatever each row says.
    declared = sorted(
        name
        for name in _manifest_names(manifest, DECLARATIONS_NOT_CARRIED)
        if not is_reserved_bot_name(name)
    )
    if declared:
        summary[DECLARATIONS_NOT_CARRIED] = [_clip(name) for name in declared[:MAX_BOT_ROWS]]
        lines.append(
            f"bots ({len(declared)} declared in a linked settings file at the source "
            "were not carried)"
        )
    report_lines(summary, lines)
    if any_refused:
        _flag_refused(summary)
