"""A Replace and this install's settings: what each choice does to the Bots.

The same two data homes as ``test_portability_bots_round_trip`` (its fixture and helpers
are reused), and the used first crewmate of ``test_portability_bots_first_crewmate``. A
Replace keeps a live ``config.json`` unless the settings are picked. One
that keeps the file decides the roster as a Merge does: a free archive Bot is added
whole, a Bot of a taken name is named, and a Bot this install keeps whose store the
replace took away or swapped is reported. One that installs the file imports every
Bot of it. Seven tests use the bare destination home of ``test_portability_bots`` and
a stand-in for the replace: three for a version-1 Bot on a named store, three for an
archive Bot whose line names no way out, and one for a version-1 archive Bot whose
line names the way out. The last two test functions use the two data homes again,
with the states of ``test_portability_bots_crewmate_table`` at an archive Bot's name:
a file there that the import did not write leaves the way out unnamed.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest
import test_portability_bots
import test_portability_bots_round_trip
from portability_bot_helpers import (
    archive_members,
    boot_first_crewmate,
    chat_in_dm,
    create_bot,
    export_archive,
    rewrite_archive,
)
from test_portability_bots import _manifest, _replace
from test_portability_bots_crewmate_table import _put_state
from test_portability_bots_first_crewmate import _assert_mate_usable, _mate_here, _used_mate
from test_portability_bots_round_trip import (
    _assert_bot_usable,
    _assert_whole,
    _config,
    _row,
    _source,
)

from kiro_crew import mate_config, portability
from kiro_crew.memory_stores import (
    MEMBER_BACKUPS_DIR_NAME,
    MEMORY_STORES_DIR_NAME,
    memory_stores_root,
)
from kiro_crew.portability import apply_import_zip

#: The fixtures those tests use, registered here under the same names.
homes = test_portability_bots_round_trip.homes
dest = test_portability_bots.dest
fake_replace = test_portability_bots.fake_replace

#: Where a Replace keeps the named stores it clears, relative to the data home.
BACKUPS = f"{MEMORY_STORES_DIR_NAME}/{MEMBER_BACKUPS_DIR_NAME}"


def _kept_aside(store: str) -> bool:
    """Whether a rollback folder of the named stores holds *store*."""
    backups = memory_stores_root() / MEMBER_BACKUPS_DIR_NAME
    return backups.is_dir() and any((saved / store).is_dir() for saved in backups.iterdir())


@pytest.mark.asyncio
async def test_a_replace_that_keeps_the_config_adds_the_free_bot_whole(homes, tmp_path) -> None:
    atlas, board, archive = await _source(homes, tmp_path)
    mc = homes.use("b")
    nova = create_bot("Nova")
    await chat_in_dm(nova, "nova lives here")
    entry = _config(mc)["agents"]["Nova"]

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    assert "config.json" in summary["settings_kept"], summary
    _assert_whole(summary, "Atlas")
    assert _row(summary, "Atlas")["roster"] == "added"
    config = _config(mc)
    assert config["agents"]["Nova"] == entry
    assert config["agents"]["Atlas"]["memory_store"] == atlas.store
    await _assert_bot_usable(atlas, board, "hello from the first install")


@pytest.mark.asyncio
async def test_a_replace_that_keeps_the_config_reports_a_kept_bot_whose_store_it_took(
    homes, tmp_path
) -> None:
    # The archive carries named stores, so the replace clears ``memory_stores/`` and
    # refills it. Nova stays in the roster and its store is kept aside, not here.
    _atlas, _board, archive = await _source(homes, tmp_path)
    mc = homes.use("b")
    nova = create_bot("Nova")
    assert (memory_stores_root() / nova.store).is_dir()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    row = _row(summary, "Nova")
    assert (row["roster"], row["reasons"]) == ("skipped", ["store_not_carried"]), row
    assert row["in_roster"] is True, row
    assert "bots" in summary["refused_merges"]
    assert "Nova" in _config(mc)["agents"]
    assert not (memory_stores_root() / nova.store).exists()
    assert _kept_aside(nova.store)
    # The summary says where the store is now.
    [place] = [line for line in summary["items"] if line.startswith("bot Nova (memory store ")]
    assert place.startswith(f"bot Nova (memory store moved aside by this Replace: {BACKUPS}/pre-")
    assert place.endswith(f"/{nova.store})"), place


def test_a_replace_that_keeps_the_config_reports_a_kept_bot_on_a_store_name_the_archive_carries(
    homes, tmp_path
) -> None:
    # The archive carries a folder under the name of Nova's store, with another Bot's
    # database in it. The replace swaps the folder, so one is there before and after and
    # no store was moved aside. The reader's check on the Bots this install keeps finds
    # that the store is not Nova's.
    homes.use("a")
    ada = create_bot("Ada")
    archive = export_archive(tmp_path / "a.zip")
    homes.use("b")
    nova = create_bot("Nova")
    theirs = f"{MEMORY_STORES_DIR_NAME}/{ada.store}/"
    copied = {
        f"{MEMORY_STORES_DIR_NAME}/{nova.store}/{rel.removeprefix(theirs)}": data
        for rel, data in archive_members(archive).items()
        if rel.startswith(theirs)
    }
    assert copied, "the archive carries the files of Ada's store"
    shared = rewrite_archive(archive, tmp_path / "shared.zip", add=copied)

    summary = apply_import_zip(shared, mode="replace")

    assert "config.json" in summary["settings_kept"], summary
    row = _row(summary, "Nova")
    assert (row["roster"], row["reasons"]) == ("skipped", ["store_not_owned"]), row
    assert row["in_roster"] is True, row
    assert (memory_stores_root() / nova.store).is_dir()
    assert "bot Nova (not whole: roster skipped: store_not_owned)" in summary["items"]
    assert not [line for line in summary["items"] if line.startswith("bot Nova (memory store ")]
    assert "bots" in summary["refused_merges"]


@pytest.mark.asyncio
async def test_a_replace_that_keeps_the_config_never_takes_the_destinations_first_crewmate(
    homes, tmp_path
) -> None:
    # The Merge's rule, for the same reason: no heuristic can see all a Bot holds, so
    # the archive's ``mate`` is skipped with name_taken on an install that has its own.
    # Its private store, which the replace installed, goes back out. The row also says
    # that the store of the ``mate`` here is not where its entry names it.
    mate_a, _board, archive = await _used_mate(homes, tmp_path)
    mc = homes.use("b")
    mate_b = boot_first_crewmate()
    entry = _config(mc)["agents"]["mate"]
    crewmate = mate_config.mate_config_path("mate").read_bytes()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    row = _row(summary, "mate")
    assert row["roster"] == "skipped", row
    assert row["part_reasons"]["roster"] == "name_taken", row
    assert row["reasons"] == ["name_taken", "store_not_carried"], row
    assert row["in_roster"] is False, row
    assert "bots" in summary["refused_merges"]
    assert _config(mc)["agents"]["mate"] == entry
    assert mate_config.mate_config_path("mate").read_bytes() == crewmate
    assert not (memory_stores_root() / mate_a.store).exists()
    assert [o["slug"] for o in summary["bot_transcripts_orphaned"]] == [mate_a.slug]
    assert _kept_aside(mate_b.store)
    # Two facts stand under the one name, in one row: the archive's ``mate`` was not
    # added, and the store of the ``mate`` here was moved aside. The line names the way
    # out, and a second line says where that store is.
    assert (
        "bot mate (not whole: roster skipped: name_taken; roster skipped: store_not_carried; "
        "a Replace that also replaces the settings installs this Bot)"
    ) in summary["items"]
    [place] = [line for line in summary["items"] if line.startswith("bot mate (memory store ")]
    assert place.endswith(f"/{mate_b.store})"), place


@pytest.mark.asyncio
async def test_a_replace_with_the_settings_picked_installs_the_archives_roster(
    homes, tmp_path
) -> None:
    atlas, board, archive = await _source(homes, tmp_path)
    mc = homes.use("b")
    create_bot("Nova")

    summary = await asyncio.to_thread(
        apply_import_zip, archive, mode="replace", include_settings=True
    )

    assert "config.json" in summary["settings_installed"], summary
    assert "settings_kept" not in summary
    assert _row(summary, "Atlas")["roster"] == "imported"
    assert "Nova" not in _config(mc)["agents"]
    await _assert_bot_usable(atlas, board, "hello from the first install")


@pytest.mark.asyncio
async def test_a_replace_that_keeps_the_config_keeps_the_first_crewmate_it_exported(
    homes, tmp_path
) -> None:
    # A self-restore: the archive's ``mate`` is the Bot this install has.
    mate, board, archive = await _used_mate(homes, tmp_path)
    mc = homes.use("a")
    before = _mate_here(mc, mate)

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    row = _row(summary, "mate")
    assert (row["roster"], row["reasons"]) == ("kept", []), row
    assert "bots" not in summary.get("refused_merges", [])
    after = _mate_here(mc, mate)
    assert (after["agent"], after["crewmate"]) == (before["agent"], before["crewmate"])
    await _assert_mate_usable(mate, board)


# --------------------------------------------------------------------------- #
# A version-1 Bot on a named store, which a Replace can move aside
# --------------------------------------------------------------------------- #

SAVED = "pre-restore-20260101T000000Z"


@pytest.fixture
def clearing_replace(monkeypatch):
    """A stand-in for `_do_replace` that moves every named store aside.

    It moves each entry under ``memory_stores/`` whose name has no leading dot to the
    rollback folder ``.member-backups/<SAVED>/`` and puts nothing in its place,
    whatever the archive carries. It leaves this install's ``config.json`` as it is,
    and writes the archive's over it when the settings are picked.
    """

    def _do_replace(snap, mc, components, *, allow_unpinned=False, include_settings=False):
        if include_settings:
            (mc / "config.json").write_bytes((snap / "config.json").read_bytes())
        stores = mc / MEMORY_STORES_DIR_NAME
        if not stores.is_dir():
            return
        saved = stores / MEMBER_BACKUPS_DIR_NAME / SAVED
        for store in sorted(p for p in stores.iterdir() if not p.name.startswith(".")):
            saved.mkdir(parents=True, exist_ok=True)
            shutil.move(str(store), str(saved / store.name))

    monkeypatch.setattr(portability, "_do_replace", _do_replace)


def _old_on_a_named_store(dest: Path, *, folder: bool, in_archive: bool = False) -> dict:
    """Give this install version-1 Bot ``Old`` on named store ``old-mem``.

    Returns the members of an archive whose config names no Bot, or with *in_archive*
    the same Bot on the same store. The archive carries no store folder.
    """
    doc = {
        "agents": {"Old": {"kiro_agent": "Old", "memory_store": "old-mem"}},
        "memory_stores": {"old-mem": {}},
    }
    (dest / "config.json").write_text(json.dumps(doc), encoding="utf-8")
    if folder:
        (dest / MEMORY_STORES_DIR_NAME / "old-mem").mkdir(parents=True)
    archive_doc = doc if in_archive else {"agents": {}}
    return {"MANIFEST.json": _manifest(), "config.json": json.dumps(archive_doc)}


def test_a_version_1_bot_whose_store_folder_a_replace_moved_gets_a_row_and_the_place(
    tmp_path, dest, clearing_replace
):
    # The reader's check on disk looks at version-2 Bots alone. A version-1 Bot whose
    # store had a folder before the import and has none after it gets its row here.
    members = _old_on_a_named_store(dest, folder=True)

    summary = _replace(tmp_path, members)

    [row] = summary["bots"]
    assert (row["bot"], row["roster"], row["reasons"]) == ("Old", "skipped", ["store_not_carried"])
    assert row["in_roster"] is True, row
    assert "bot Old (not whole: roster skipped: store_not_carried)" in summary["items"]
    place = f"{BACKUPS}/{SAVED}/old-mem"
    assert f"bot Old (memory store moved aside by this Replace: {place})" in summary["items"]
    assert "bots" in summary["refused_merges"]


def test_a_version_1_bot_with_no_store_folder_before_a_replace_gets_no_row(
    tmp_path, dest, clearing_replace
):
    # A version-1 Bot's named store can have no folder: use never creates it. The
    # replace moved nothing of it, so the import says nothing of it.
    members = _old_on_a_named_store(dest, folder=False)

    summary = _replace(tmp_path, members)

    assert summary["bots"] == []
    assert not [line for line in summary["items"] if line.startswith("bot Old ")]
    assert "bots" not in summary.get("refused_merges", [])


def test_a_replace_with_the_settings_picked_reports_a_version_1_bot_whose_store_it_moved(
    tmp_path, dest, clearing_replace
):
    # The archive's config holds the same version-1 Bot on the same named store, and
    # the archive carries no folder for that store. The settings are picked, so the Bot
    # is one of the installed config, and its store folder is gone all the same.
    members = _old_on_a_named_store(dest, folder=True, in_archive=True)

    summary = _replace(tmp_path, members, include_settings=True)

    assert "config.json" in summary["settings_installed"], summary
    [row] = summary["bots"]
    assert (row["bot"], row["roster"], row["reasons"]) == ("Old", "skipped", ["store_not_carried"])
    assert row["in_roster"] is True, row
    assert "bot Old (not whole: roster skipped: store_not_carried)" in summary["items"]
    place = f"{BACKUPS}/{SAVED}/old-mem"
    assert f"bot Old (memory store moved aside by this Replace: {place})" in summary["items"]
    assert "bots" in summary["refused_merges"]


# --------------------------------------------------------------------------- #
# The way out is named for a Bot that the settings pick brings
# --------------------------------------------------------------------------- #


def test_a_bot_whose_entry_the_step_rejects_gets_no_way_out_words(tmp_path, dest, fake_replace):
    # The step rejects this entry: it names a member id and no store of its own. A
    # Replace that also replaces the settings installs the entry as it stands, so the
    # line names no way out.
    (dest / "config.json").write_text(json.dumps({"agents": {}}), encoding="utf-8")
    entry = {
        "kiro_agent": "Vega",
        "member_id": "vega",
        "memory_store": "default",
        "workspace": "member-vega",
    }
    members = {"MANIFEST.json": _manifest(), "config.json": json.dumps({"agents": {"Vega": entry}})}

    summary = _replace(tmp_path, members)

    assert "config.json" in summary["settings_kept"], summary
    [row] = summary["bots"]
    assert (row["bot"], row["roster"], row["reasons"]) == ("Vega", "skipped", ["config_rejected"])
    assert "bot Vega (not whole: roster skipped: config_rejected)" in summary["items"]
    assert not [line for line in summary["items"] if "also replaces the settings" in line]


def _nova_on_a_store_the_archive_lacks() -> dict:
    """The members of an archive whose config names version-2 Bot ``Nova``.

    The entry is whole and names store ``nova-mem``. The archive carries no folder for
    that store.
    """
    entry = {
        "kiro_agent": "Nova",
        "member_id": "nova",
        "memory_store": "nova-mem",
        "workspace": "member-nova",
    }
    doc = {
        "agents": {"Nova": entry},
        "memory_stores": {"nova-mem": {"owner_member_id": "nova", "memory_version": 2}},
    }
    return {"MANIFEST.json": _manifest(), "config.json": json.dumps(doc)}


def test_a_free_bot_whose_store_the_archive_lacks_gets_no_way_out_words(
    tmp_path, dest, fake_replace
):
    # A Replace that also replaces the settings installs no folder for a store the
    # archive does not carry, so the line names no way out.
    (dest / "config.json").write_text(json.dumps({"agents": {}}), encoding="utf-8")

    summary = _replace(tmp_path, _nova_on_a_store_the_archive_lacks())

    assert "config.json" in summary["settings_kept"], summary
    [row] = summary["bots"]
    assert (row["bot"], row["roster"], row["reasons"]) == ("Nova", "skipped", ["store_not_carried"])
    assert "bot Nova (not whole: roster skipped: store_not_carried)" in summary["items"]
    assert not [line for line in summary["items"] if "also replaces the settings" in line]


def test_a_bot_of_a_taken_name_whose_store_the_archive_lacks_gets_no_way_out_words(
    tmp_path, dest, fake_replace
):
    # This install has another Bot named Nova, so the step answers name_taken before
    # it looks at the store. The archive carries no folder for that store, so the line
    # names no way out here too.
    mine = {"agents": {"Nova": {"kiro_agent": "Nova"}}}
    (dest / "config.json").write_text(json.dumps(mine), encoding="utf-8")

    summary = _replace(tmp_path, _nova_on_a_store_the_archive_lacks())

    assert "config.json" in summary["settings_kept"], summary
    [row] = summary["bots"]
    assert (row["bot"], row["roster"], row["reasons"]) == ("Nova", "skipped", ["name_taken"])
    assert row["in_roster"] is False, row
    assert "bot Nova (not whole: roster skipped: name_taken)" in summary["items"]
    assert not [line for line in summary["items"] if "also replaces the settings" in line]


@pytest.mark.parametrize(
    "store", [{}, {"memory_store": "default"}], ids=["no-store", "default-store"]
)
def test_a_version_1_bot_on_no_store_of_its_own_gets_the_way_out_words(
    tmp_path, dest, fake_replace, store
):
    # The step adds no version-1 Bot (no_member_id). This entry names no memory store,
    # or the default one, so no store of the archive has to come with it, and the line
    # names the way out.
    (dest / "config.json").write_text(json.dumps({"agents": {}}), encoding="utf-8")
    entry = {"kiro_agent": "Legacy", **store}
    members = {
        "MANIFEST.json": _manifest(),
        "config.json": json.dumps({"agents": {"Legacy": entry}}),
    }

    summary = _replace(tmp_path, members)

    assert "config.json" in summary["settings_kept"], summary
    [row] = summary["bots"]
    assert (row["bot"], row["roster"], row["reasons"]) == ("Legacy", "skipped", ["no_member_id"])
    assert (
        "bot Legacy (not whole: roster skipped: no_member_id; "
        "a Replace that also replaces the settings installs this Bot)"
    ) in summary["items"]


# --------------------------------------------------------------------------- #
# No way out is named for a Bot whose name a file holds
# --------------------------------------------------------------------------- #


def _ada_exported(homes, tmp_path) -> Path:
    """Bot ``Ada`` on home ``a``, exported."""
    homes.use("a")
    create_bot("Ada")
    return export_archive(tmp_path / "a.zip")


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("grants_own", "held_by_other_bot"),
        ("grants_foreign", "foreign_owner"),
        ("user_agent", "user_agent_named"),
    ],
)
def test_a_free_bot_whose_name_a_file_holds_gets_no_way_out_words(
    homes, tmp_path, state, reason
) -> None:
    # Ada is free here but for a file at its name that the import did not write. A
    # Replace that also replaces the settings installs Ada as its own agent, and Ada
    # then runs on that file and its grants, so the line names no way out.
    archive = _ada_exported(homes, tmp_path)
    homes.use("b")
    create_bot("Nova")
    _put_state(state, homes, tmp_path)

    summary = apply_import_zip(archive, mode="replace")

    assert "config.json" in summary["settings_kept"], summary
    row = _row(summary, "Ada")
    assert (row["roster"], row["reasons"]) == ("skipped", [reason]), row
    assert f"bot Ada (not whole: roster skipped: {reason})" in summary["items"]
    assert not [line for line in summary["items"] if "also replaces the settings" in line]


def test_a_bot_of_a_taken_name_whose_file_has_additions_gets_no_way_out_words(
    homes, tmp_path
) -> None:
    # This install has another Ada, so the step answers name_taken and not what its
    # scan found: the file at that name has additions. A Replace that also replaces the
    # settings gives the archive's Ada that file and its grants, so the line names no
    # way out. A taken name whose file grants nothing keeps the words (the first
    # crewmate's test above).
    archive = _ada_exported(homes, tmp_path)
    homes.use("b")
    create_bot("Ada")
    _put_state("grants_own", homes, tmp_path)

    summary = apply_import_zip(archive, mode="replace")

    assert "config.json" in summary["settings_kept"], summary
    row = _row(summary, "Ada")
    assert row["part_reasons"]["roster"] == "name_taken", row
    assert row["reasons"] == ["name_taken", "store_not_carried"], row
    assert (
        "bot Ada (not whole: roster skipped: name_taken; roster skipped: store_not_carried)"
    ) in summary["items"]
    assert not [line for line in summary["items"] if "also replaces the settings" in line]
