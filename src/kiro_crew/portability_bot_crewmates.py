"""The crewmate file an instance import writes for each imported Bot.

An archive never carries a crewmate file: one can hold grant keys
(``allowedTools``, ``autoApprove``, ``permissions``) and MCP server entries that
launch commands, which an import must not install without a person acting. The
import instead writes the minimal file (:func:`kiro_crew.mate_config.write_mate_config`)
for each imported Bot that runs as its own agent, and only where no file is at
the path: an existing file, this instance's or another's, is left byte-for-byte
unchanged. A file whose crewmate owner record names another data home is that
instance's: the part is ``not_written`` with ``foreign_owner``. Any other existing
file counts as the Bot's own (``kept``) only when the destination had the same Bot
before the import, when the file is the minimal file (no grants either way), or when
the owner record names this data home and the destination had neither config file
before the import (:func:`_own_claim`); otherwise it belongs to another
Bot that had the name, and the part is ``not_written`` with ``held_by_other_bot``.
No archive byte is read here.

A Bot whose name a user-level agent file declares runs on that file whatever the
import writes (a user-level file of that name wins, ``mate_worker._mate_file_on_disk``),
so no crewmate file is written for it. Its part is ``not_needed`` with reason
``user_agent_named`` when the destination had the same Bot before the import, or had
neither config file before it; a Bot accepted only through that fresh home also gets
the notice ``runs_on_user_agent``, so the import says the new Bot runs on the
user-level agent of its name rather than on a file from the archive. Any other Bot of
that name is ``not_written`` with ``user_agent_named``. The check reads the spec pins
of the import's own config view, never the live config through the loader.

A Bot the exporting host listed in ``crewmate_files_customised`` had abilities
added to its file that this import does not carry. When this import wrote the
minimal file for it, its summary row carries the notice ``starting_abilities_only``
(:func:`crewmate_file_notices`; rows go to the first 200 Bots by name, the rest are
only counted); a file already here keeps what it has.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Collection, Iterable, Mapping, Sequence

from kiro_crew import mate_config
from kiro_crew.config import paths as paths_mod
from kiro_crew.portability_bot_types import (
    ImportedBot,
    PartOutcome,
    crewmate_file_state,
    safe_path_component,
)

logger = logging.getLogger(__name__)

PART = "crewmate_file"

#: The notice a Bot whose exported crewmate file had added abilities gets.
NOTICE_STARTING_ABILITIES_ONLY = "starting_abilities_only"
#: The notice a Bot gets when the import accepts it only because this data home had neither
#: config file before it (*fresh_home*), and it runs on the user-level agent of its name.
NOTICE_RUNS_ON_USER_AGENT = "runs_on_user_agent"

#: What makes an existing crewmate file a Bot's own (:func:`_own_claim`).
_OWNED, _MINIMAL, _FRESH_OWN = "owned", "minimal", "fresh_own"


def safe_crewmate_name(name: str) -> bool:
    """Whether *name* may name a crewmate file: one plain leaf inside ``mate_agents_dir()``.

    Refuses a name ``portability_bot_types.safe_path_component`` refuses (empty, a
    slash, backslash or NUL, a leading dot), and any name whose file path does not
    resolve directly inside the crewmate folder.
    """
    if not safe_path_component(name):
        return False
    try:
        folder = os.path.realpath(paths_mod.mate_agents_dir())
        target = os.path.realpath(mate_config.mate_config_path(name))
    except (OSError, ValueError):
        return False
    return os.path.dirname(target) == folder


def _restore_one(
    bot: ImportedBot,
    owned_names: Collection[str] | None,
    fresh_home: bool,
    minimal: set[str] | None = None,
    *,
    notices: dict[str, list[str]] | None = None,
    pins: Mapping[str, str] | None = None,
) -> PartOutcome:
    def outcome(status: str, reason: str = "") -> PartOutcome:
        return PartOutcome(bot=bot.name, part=PART, status=status, reason=reason)

    if bot.kiro_agent != bot.name:
        return outcome("not_needed")
    if not safe_crewmate_name(bot.name):
        return outcome("not_written", "unsafe_name")
    if mate_config.user_agent_named(bot.name, pins=pins):
        return _on_user_agent(bot, owned_names, fresh_home, notices)
    try:
        path = mate_config.write_mate_config(bot.name, only_if_absent=True)
    except mate_config.ForeignMateFileError:
        return outcome("not_written", "foreign_owner")
    except mate_config.MateConfigError as exc:
        logger.warning("import could not write the crewmate file of Bot %r: %s", bot.name, exc)
        return outcome("not_written", "write_failed")
    if path is not None:
        return outcome("written")
    if _owner_of(bot.name) == "foreign":
        return outcome("not_written", "foreign_owner")
    claim = _own_claim(bot, owned_names, fresh_home=fresh_home)
    if not claim:
        return outcome("not_written", "held_by_other_bot")
    if claim == _MINIMAL and minimal is not None:
        minimal.add(bot.name)
    return outcome("kept")


def _on_user_agent(
    bot: ImportedBot,
    owned_names: Collection[str] | None,
    fresh_home: bool,
    notices: dict[str, list[str]] | None,
) -> PartOutcome:
    """The part of *bot*, whose name a user-level agent file declares.

    ``not_needed`` with ``user_agent_named`` when the destination had the same Bot
    (its name is in *owned_names*; ``None``: every Bot), or had neither config file
    before the import (*fresh_home*): the Bot runs on that file as the loader binds
    it. A Bot accepted only through *fresh_home* gets :data:`NOTICE_RUNS_ON_USER_AGENT`
    in *notices*. Otherwise ``not_written`` with ``user_agent_named``. Not the
    :data:`_FRESH_OWN` rule: a user-level agent file has no owner record. The same Bot
    is told by its name, never by its slug: the file a Bot runs on is found by its
    name, and two names can derive one slug.
    """
    reason = "user_agent_named"
    if owned_names is None or bot.name in owned_names:
        return PartOutcome(bot=bot.name, part=PART, status="not_needed", reason=reason)
    if not fresh_home:
        return PartOutcome(bot=bot.name, part=PART, status="not_written", reason=reason)
    if notices is not None:
        listed = notices.setdefault(bot.name, [])
        if NOTICE_RUNS_ON_USER_AGENT not in listed:
            listed.append(NOTICE_RUNS_ON_USER_AGENT)
    return PartOutcome(bot=bot.name, part=PART, status="not_needed", reason=reason)


def _own_claim(bot: ImportedBot, owned_names: Collection[str] | None, *, fresh_home: bool) -> str:
    """Which rule makes an existing crewmate file at *bot*'s name *bot*'s own; ``""`` for none.

    Never when the crewmate owner record names ANOTHER data home
    (:func:`_owner_of`): that file is another instance's, whatever it holds.
    Otherwise :data:`_OWNED` when the destination had the same Bot before the import
    (its name is in *owned_names*; ``None``: every Bot); :data:`_MINIMAL` when the
    file is the minimal file :func:`mate_config.write_mate_config` writes for that name
    (``portability_bot_types.crewmate_file_state``: it grants nothing, whoever wrote
    it); :data:`_FRESH_OWN` when the destination had neither config file before the
    import (*fresh_home*) and the owner record names this data home: a backup restored
    into a fresh data home at the same path, on a host whose Kiro home kept the file.
    A file with additions that this data home wrote for a Bot its roster does not hold
    is not the imported Bot's: it carries that other Bot's grants. The same Bot is
    told by its name, since the file is named by it: a Bot that shares only the slug
    of one that was here is not that Bot.
    """
    owner = _owner_of(bot.name)
    if owner == "foreign":
        return ""
    if owned_names is None or bot.name in owned_names:
        return _OWNED
    if crewmate_file_state(bot.name) == "minimal":
        return _MINIMAL
    return _FRESH_OWN if fresh_home and owner == "own" else ""


def _owner_of(name: str) -> str:
    """``own``, ``foreign`` or ``none`` by the crewmate owner record; ``unreadable``
    when the record exists but cannot be read."""
    try:
        if mate_config.crewmate_file_foreign(name):
            return "foreign"
        return "own" if mate_config.crewmate_file_recorded_here(name) else "none"
    except mate_config.MateConfigError:
        return "unreadable"


def crewmate_name_held(
    name: str, *, fresh_home: bool = False, pins: Mapping[str, str] | None = None
) -> str:
    """Why an added Bot named *name* would resolve to a file this import did not write.

    ``user_agent_named`` when a user-level agent declares *name* (read with the spec
    *pins* given, ``mate_config.user_agent_named``), else :func:`crewmate_file_held`.
    ``""`` when neither holds the name. ``merge_roster`` asks it for every archive name
    before the config lock, uses ``foreign_owner`` for any name that is not the same
    Bot, and any other answer only when the roster checks find no earlier reason. A
    Merge adds a Bot as running as its own agent
    (``kiro_agent`` is its name), so with either one here it would run with grants the
    import never wrote.
    """
    if mate_config.user_agent_named(name, pins=pins):
        return "user_agent_named"
    return crewmate_file_held(name, fresh_home=fresh_home)


def crewmate_file_held(name: str, *, fresh_home: bool = False) -> str:
    """Why the crewmate file at *name*'s path (a link included) is not an added Bot's.

    ``foreign_owner`` when the owner record names another data home (that file is
    never this Bot's and never free); ``held_by_other_bot`` when it is not the added
    Bot's by the rule of :func:`_own_claim` for a Bot the destination did
    not have (it is not the minimal file, and not *fresh_home* with the record naming
    this data home), or when the owner record cannot be read, so whose file it is is
    unknown. ``""`` when no entry is at the path or it is free.
    """
    if not os.path.lexists(mate_config.mate_config_path(name)):
        return ""
    owner = _owner_of(name)
    if owner == "foreign":
        return "foreign_owner"
    if owner == "unreadable":
        return "held_by_other_bot"
    if crewmate_file_state(name) == "minimal" or (fresh_home and owner == "own"):
        return ""
    return "held_by_other_bot"


def restore_crewmate_files(
    bots: Sequence[ImportedBot],
    *,
    owned_names: Collection[str] | None = None,
    fresh_home: bool = False,
    minimal: set[str] | None = None,
    notices: dict[str, list[str]] | None = None,
    pins: Mapping[str, str] | None = None,
) -> list[PartOutcome]:
    """Write the minimal crewmate file of each imported Bot that has none; one outcome per Bot.

    ``not_needed`` for a Bot whose ``kiro_agent`` is not its own name, and with
    ``user_agent_named`` for one whose name a user-level agent file declares when it
    was here or *fresh_home* (:func:`_on_user_agent`); ``written`` when this call
    created the file; ``kept`` when a file was already there and it is the Bot's own
    (:func:`_own_claim`; *fresh_home* says the destination had neither config file
    before the import), ``not_written`` with ``held_by_other_bot`` when one was there
    and it is not; ``not_written`` with ``unsafe_name``, ``user_agent_named``,
    ``foreign_owner`` or ``write_failed`` otherwise. Never raises for one Bot: an
    unexpected error is that Bot's ``write_failed``. What the archive says about a
    customised file changes nothing written here; :func:`crewmate_file_notices`
    reports it. *owned_names* names the Bots this install had as the same Bot before
    the import (``None``: every Bot), by name and not by slug: a crewmate file is named
    by the Bot's name, and two names can derive one slug.
    *minimal*, when given, receives the name of each Bot the destination
    did not have whose ``kept`` file this step judged to be the minimal file, so the
    caller reads that classification instead of the file again. *notices*, when
    given, receives by Bot name the notice ``runs_on_user_agent`` of each Bot that
    runs on a user-level agent file and was accepted only through *fresh_home*.
    *pins* are the spec pins of the import's config view
    (``agent_spec_pins._derive_pins``), which the user-level agent check reads instead
    of the live config; ``None`` reads the live pins.
    """
    outcomes: list[PartOutcome] = []
    for bot in bots:
        try:
            outcomes.append(
                _restore_one(bot, owned_names, fresh_home, minimal, notices=notices, pins=pins)
            )
        except Exception:  # noqa: BLE001 - one Bot's failure is reported, never raised
            logger.exception("import crewmate file step failed for Bot %r", bot.name)
            outcomes.append(
                PartOutcome(bot=bot.name, part=PART, status="not_written", reason="write_failed")
            )
    return outcomes


def crewmate_file_notices(
    bots: Sequence[ImportedBot], customised: Iterable[str], *, written: Collection[str]
) -> dict[str, list[str]]:
    """The crewmate-file notices per imported Bot name: ``starting_abilities_only``
    for each Bot the archive lists in ``crewmate_files_customised`` that runs on the
    minimal file after the import (its name is in *written*, the caller's
    ``portability_bots._minimal_file_bots``: each Bot whose minimal file this import
    wrote, and each Bot new here whose kept file the crewmate step judged minimal).

    A kept file of a Bot this install already had is that Bot's own, so the import
    took nothing from it and it gets no notice. Archive names that match no imported
    Bot are ignored, and a Bot with no notice is absent from the map.
    """
    listed = {name for name in customised if isinstance(name, str)}
    return {
        bot.name: [NOTICE_STARTING_ABILITIES_ONLY]
        for bot in bots
        if bot.name in listed and bot.name in written
    }
