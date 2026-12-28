"""The first crewmate (``mate``) through an instance export and import.

The same two data homes as ``test_portability_bots_round_trip`` (its fixture and helpers
are reused). The boot-time crewmate is a Bot of the export. A Replace with the settings
picked brings it whole onto a fresh install, a Merge never takes the destination's own
(nor does a Replace that keeps the settings), an install's own
used crewmate is kept and reported, a self-restore brings back its lost DM chat, and
its chat is listed and not installed onto another install's ``mate``. The tests of the
thread-file helpers these cases use are here as well.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
import test_portability_bots_round_trip
from portability_bot_helpers import (
    AppliedDashboard,
    Homes,
    MadeBot,
    apply_dashboard,
    archive_members,
    boot_first_crewmate,
    chat_in_dm,
    create_bot,
    export_archive,
    get_dashboard,
    open_thread,
    remove_when_free,
    rewrite_archive,
    tree_bytes,
)
from test_portability_bots_round_trip import _assert_whole_row, _config, _row

from kiro_crew import crew_teams, mate_config
from kiro_crew.members import dm_binding_path, read_dm_binding_for_slot
from kiro_crew.portability import apply_import_zip
from kiro_crew.portability_bot_types import is_minimal_crewmate_file

#: The two data homes those tests use, registered here under the same name.
homes = test_portability_bots_round_trip.homes


MATE_PAGE = '<p data-dashboard-field="goal">mate</p>'


async def _used_mate(homes: Homes, tmp_path: Path) -> tuple[MadeBot, AppliedDashboard, Path]:
    """Home ``a``'s boot-time ``mate``, used: a DM chat, a dashboard and a briefing; exported."""
    from kiro_crew.members import member_dir

    homes.use("a")
    mate = boot_first_crewmate()
    await chat_in_dm(mate, "hello mate")
    board = apply_dashboard(mate, MATE_PAGE)
    (member_dir(mate.slug) / "briefing.md").write_text("# mate's briefing\n", encoding="utf-8")
    return mate, board, export_archive(tmp_path / "a.zip")


def _thread_files(mc: Path, bot: MadeBot) -> dict[str, bytes | None]:
    """The slot's files under ``sessions/``, name -> bytes; a lock sidecar is ``None`` and never opened.

    While the conversation log holds a sidecar's lock, Windows refuses to read it.
    """
    sessions = mc / "sessions"
    if not sessions.is_dir():
        return {}
    return {
        p.name: None if p.name.endswith(".lock") else p.read_bytes()
        for p in sessions.iterdir()
        if p.is_file() and p.name.startswith(f"dashboard_{bot.slot_key}")
    }


async def _assert_mate_usable(mate: MadeBot, board: AppliedDashboard) -> None:
    from kiro_crew.members import member_dir

    status, body, messages = await open_thread(mate.slug)
    assert status == 200 and body["slot_key"] == mate.slot_key, body
    assert "hello mate" in messages, messages
    binding = read_dm_binding_for_slot(mate.slot_key)
    assert binding is not None and binding["member"] == "mate"
    status, page = await get_dashboard(mate)
    assert status == 200 and page["html"] == board.html, page
    assert (member_dir(mate.slug) / "briefing.md").read_text(encoding="utf-8") == (
        "# mate's briefing\n"
    )


def test_the_first_crewmate_is_a_bot_of_the_export() -> None:
    # A42: only ``default`` and the mate service names are reserved.
    from kiro_crew.agent_files import ASSISTANT_MEMBER_NAME, MATE_SERVICE_AGENT_NAMES
    from kiro_crew.portability_bot_types import is_reserved_bot_name

    assert not is_reserved_bot_name(ASSISTANT_MEMBER_NAME)
    assert is_reserved_bot_name("default")
    assert all(is_reserved_bot_name(n) for n in MATE_SERVICE_AGENT_NAMES)


def _mate_here(mc: Path, mate: MadeBot) -> dict[str, Any]:
    """Every part of destination Bot *mate*, as bytes or parsed entries, and the teams."""
    from kiro_crew.config.paths import config_dir
    from kiro_crew.member_workspace import workspace_dir_name
    from kiro_crew.memory_stores import memory_stores_root

    config = _config(mc)
    return {
        "agent": config["agents"].get(mate.name),
        "store": config["memory_stores"].get(mate.store),
        "workspace": config["workspaces"].get(mate.workspace),
        "store_dir": tree_bytes(memory_stores_root() / mate.store),
        "workspace_dir": tree_bytes(config_dir() / workspace_dir_name(mate.workspace)),
        "member": tree_bytes(mc / "members" / mate.slug),
        "crewmate": mate_config.mate_config_path(mate.name).read_bytes(),
        "teams": [(t.name, list(t.members)) for t in crew_teams.read_teams()],
    }


@pytest.mark.asyncio
async def test_a_replace_onto_a_fresh_install_brings_the_archives_first_crewmate_whole(
    homes, tmp_path
) -> None:
    # A45: a Replace with the settings picked installs the archive config as given; the
    # second install's own boot-time crewmate file adds nothing to the worker, so it
    # serves the imported mate (kept), which arrives whole with its chat, dashboard,
    # briefing and binding. The second install has a config.json of its own, so a
    # Replace that keeps the settings judges the archive's mate as a Merge does
    # (``test_portability_bots_replace_settings``).
    mate_a, board, archive = await _used_mate(homes, tmp_path)
    members = archive_members(archive)
    assert f"bot-members/{mate_a.slug}/dashboard/instance.json" in members
    assert f"bot-members/{mate_a.slug}/briefing.md" in members

    mc = homes.use("b")
    mate_b = boot_first_crewmate()
    assert mate_b.store != mate_a.store
    boot_file = mate_config.mate_config_path("mate").read_bytes()
    # The boot migration's file, not the bytes of the create path's minimal file,
    # yet one that grants nothing more.
    assert json.loads(boot_file) != mate_config.minimal_mate_spec("mate")
    assert is_minimal_crewmate_file(json.loads(boot_file), "mate")

    summary = await asyncio.to_thread(
        apply_import_zip, archive, mode="replace", include_settings=True
    )

    row = _assert_whole_row(summary, "mate")
    assert row["roster"] == "imported", row
    assert (row["binding"], row["dashboard"], row["briefing"]) == (
        "rebuilt",
        "restored",
        "restored",
    ), row
    assert row["crewmate_file"] == "kept", row
    assert "bots" not in summary.get("refused_merges", [])
    assert _config(mc)["agents"]["mate"]["memory_store"] == mate_a.store
    assert mate_config.mate_config_path("mate").read_bytes() == boot_file
    await _assert_mate_usable(mate_a, board)


#: A server the host's user-level Kiro MCP config names.
HOST_SERVER = {"command": "host-tool", "args": ["serve"]}


def _default_agent_with_host_server(homes: Homes, name: str) -> None:
    """Pair *name*'s default agent as a host whose Kiro MCP config names a server has it.

    The agent writer folds the user-level ``settings/mcp.json`` servers into the default
    agent ``kirocrew.json``, and the boot migration seeds the first crewmate's file from
    that agent (``mate_config_migration._default_template_file``).
    """
    spec = {
        "name": "kirocrew",
        "prompt": "",
        "mcpServers": {"host-tool": HOST_SERVER},
        "tools": ["@host-tool"],
        "allowedTools": ["@host-tool"],
    }
    path = homes.kiro(name) / "agents" / "kirocrew.json"
    path.write_text(json.dumps(spec), encoding="utf-8")


@pytest.mark.asyncio
async def test_a_replace_onto_a_fresh_install_holds_a_boot_file_carrying_host_servers(
    homes, tmp_path
) -> None:
    # A24/A45: on a host whose Kiro MCP config names a server, the second install's
    # boot-time crewmate file carries that server and grants its tools, which this
    # install gave its own first crewmate. It is not minimal, so it is never the
    # imported mate's own: not_written / held_by_other_bot, left byte for byte, and the
    # mate still opens with everything else whole.
    mate_a, board, archive = await _used_mate(homes, tmp_path)
    mc = homes.use("b")
    _default_agent_with_host_server(homes, "b")
    boot_first_crewmate()
    path = mate_config.mate_config_path("mate")
    boot_file = path.read_bytes()
    boot = json.loads(boot_file)
    assert boot["mcpServers"] == {"host-tool": HOST_SERVER}, boot
    assert "@host-tool" in boot["allowedTools"], boot
    assert not is_minimal_crewmate_file(boot, "mate")
    assert mate_config.crewmate_file_recorded_here("mate")

    # The settings are picked: the second install has a config.json of its own.
    summary = await asyncio.to_thread(
        apply_import_zip, archive, mode="replace", include_settings=True
    )

    row = _row(summary, "mate")
    assert row["crewmate_file"] == "not_written", row
    assert row["part_reasons"]["crewmate_file"] == "held_by_other_bot", row
    assert row["reasons"] == ["held_by_other_bot"], row
    assert (row["roster"], row["binding"], row["dashboard"], row["briefing"]) == (
        "imported",
        "rebuilt",
        "restored",
        "restored",
    ), row
    assert "bots" in summary["refused_merges"]
    assert any(
        line.startswith("bot mate (not whole: crewmate file") for line in summary["items"]
    ), summary["items"]
    assert path.read_bytes() == boot_file
    assert _config(mc)["agents"]["mate"]["memory_store"] == mate_a.store
    await _assert_mate_usable(mate_a, board)


@pytest.mark.asyncio
@pytest.mark.parametrize("used", [False, True])
async def test_a_merge_never_takes_the_destinations_first_crewmate(homes, tmp_path, used) -> None:
    # A45: no heuristic can see all a Bot holds, so a Merge skips the archive's mate
    # with name_taken whatever the destination's mate looks like: one never used
    # (only on a team), or one used (a memory in its private store, and on a team).
    # Nothing of the destination's mate changes: its config, store and workspace
    # entries, their folders, its member folder, its crewmate file, its team.
    from kiro_crew.memory_stores import memory_stores_root

    _mate_a, _board, archive = await _used_mate(homes, tmp_path)
    mc = homes.use("b")
    mate_b = boot_first_crewmate()
    if used:
        memory = memory_stores_root() / mate_b.store / "memory"
        memory.mkdir(parents=True, exist_ok=True)
        (memory / "preferences.md").write_text("The owner's sister is Ana.\n", encoding="utf-8")
    crew_teams.create_team("Home", ["mate"], known=lambda: {"mate"})
    before = _mate_here(mc, mate_b)
    assert before["teams"] == [("Home", ["mate"])]

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _row(summary, "mate")
    assert (row["roster"], row["reasons"]) == ("skipped", ["name_taken"]), row
    assert row["in_roster"] is False, row
    # The archive's mate was not added, so the import is partial and says so.
    assert "bots" in summary["refused_merges"]
    assert _mate_here(mc, mate_b) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["replace", "merge"])
async def test_an_installs_own_used_first_crewmate_is_kept_and_reported(
    homes, tmp_path, mode
) -> None:
    # A45: a ``mate`` someone used here (its chat and binding) is another Bot of that
    # name: Merge reports name_taken and a Replace with the settings picked reports
    # held_by_other_bot, as for any Bot,
    # and the destination mate's binding, chat and crewmate file are left byte-for-byte.
    _mate_a, _board, archive = await _used_mate(homes, tmp_path)
    mc = homes.use("b")
    mate_b = boot_first_crewmate()
    await chat_in_dm(mate_b, "the second install's own words")
    kept = {
        "binding": dm_binding_path(mate_b.slug).read_bytes(),
        "thread": _thread_files(mc, mate_b),
        "crewmate": mate_config.mate_config_path("mate").read_bytes(),
    }
    entry = _config(mc)["agents"]["mate"]

    # The Replace has the settings picked, so it installs the archive's config.
    summary = await asyncio.to_thread(
        apply_import_zip, archive, mode=mode, include_settings=mode == "replace"
    )

    row = _row(summary, "mate")
    if mode == "merge":
        assert (row["roster"], row["reasons"]) == ("skipped", ["name_taken"]), row
        assert row["in_roster"] is False
        assert _config(mc)["agents"]["mate"] == entry
    else:
        # Its file grants nothing, so it serves the imported mate; its binding does not.
        assert row["binding"] == "not_rebuilt", row
        assert row["part_reasons"]["binding"] == "held_by_other_bot", row
    # Either way the archive's mate is not whole here, so the import is partial.
    assert "bots" in summary["refused_merges"]
    assert dm_binding_path(mate_b.slug).read_bytes() == kept["binding"]
    assert _thread_files(mc, mate_b) == kept["thread"]
    assert mate_config.mate_config_path("mate").read_bytes() == kept["crewmate"]


@pytest.mark.asyncio
async def test_the_first_crewmates_added_abilities_are_named_on_the_way_over(
    homes, tmp_path
) -> None:
    # A42/A45: the archive's mate had abilities added to its file; the import does
    # not carry them, so its row says it starts from the starting abilities only.
    homes.use("a")
    mate = boot_first_crewmate()
    await chat_in_dm(mate, "hello mate")
    spec = json.loads(mate_config.mate_config_path("mate").read_text(encoding="utf-8"))
    spec["skills"] = ["file://./my-skill"]
    mate_config.write_mate_spec("mate", spec)
    archive = export_archive(tmp_path / "a.zip")
    manifest = json.loads(archive_members(archive)["MANIFEST.json"])
    assert "mate" in manifest["crewmate_files_customised"]

    homes.use("b")
    boot_first_crewmate()
    # A Replace with the settings picked, so the archive's mate is imported here: the
    # boot-time file it keeps grants nothing, as the minimal file.
    summary = await asyncio.to_thread(
        apply_import_zip, archive, mode="replace", include_settings=True
    )

    assert _row(summary, "mate")["crewmate_file"] == "kept"
    assert _row(summary, "mate")["notices"] == ["starting_abilities_only"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["replace", "merge"])
async def test_a_self_restore_brings_back_the_first_crewmates_lost_dm_chat(
    homes, tmp_path, mode
) -> None:
    # A42: the first crewmate is an ordinary Bot; restoring onto the install that made
    # the archive keeps it whole and puts back the chat it lost.
    mc = homes.use("a")
    mate = boot_first_crewmate()
    await chat_in_dm(mate, "hello mate")
    binding_before = dm_binding_path(mate.slug).read_bytes()
    archive = export_archive(tmp_path / "a.zip")
    thread = _thread_files(mc, mate)
    assert thread
    for name in thread:
        await remove_when_free((mc / "sessions" / name).unlink)

    summary = await asyncio.to_thread(apply_import_zip, archive, mode=mode)

    assert _thread_files(mc, mate) == thread
    assert dm_binding_path(mate.slug).read_bytes() == binding_before
    row = _assert_whole_row(summary, "mate")
    assert row["binding"] == "kept", row
    status, body, messages = await open_thread(mate.slug)
    assert status == 200 and "hello mate" in messages, (status, body, messages)


@pytest.mark.asyncio
async def test_the_first_crewmates_chat_onto_another_installs_mate_is_listed_not_installed(
    homes, tmp_path
) -> None:
    # A45: the archive's mate is skipped with name_taken like any Bot whose name is
    # taken here, so its chat is withheld and listed as an orphan, and the
    # destination's own mate thread and binding stay as they were.
    homes.use("a")
    mate_a = boot_first_crewmate()
    await chat_in_dm(mate_a, "hello mate")
    archive = export_archive(tmp_path / "a.zip")
    mc = homes.use("b")
    mate_b = boot_first_crewmate()
    await chat_in_dm(mate_b, "the second install's own words")
    kept = (_thread_files(mc, mate_b), dm_binding_path(mate_b.slug).read_bytes())

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _row(summary, "mate")
    assert (row["roster"], row["reasons"]) == ("skipped", ["name_taken"]), row
    assert _thread_files(mc, mate_a) == {}
    assert summary["sessions_member_withheld"] == 1
    assert [o["slug"] for o in summary["bot_transcripts_orphaned"]] == [mate_a.slug]
    assert (_thread_files(mc, mate_b), dm_binding_path(mate_b.slug).read_bytes()) == kept


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("claimant", ["default", "mate"])
async def test_an_archive_entry_naming_another_bots_slug_opens_no_thread_on_it(
    homes, tmp_path, mode, claimant
) -> None:
    # A42: reserved slugs come from the destination's reserved names only, and a slug
    # a Bot uses is never one; so an archive entry (reserved or not) that names the
    # slug of a Bot here never lets the archive's thread install under that Bot.
    homes.use("a")
    atlas = create_bot("Atlas")
    await chat_in_dm(atlas, "hello from the first install")
    archive = rewrite_archive(
        export_archive(tmp_path / "a.zip"),
        tmp_path / "hostile.zip",
        edit={
            "config.json": lambda doc: {
                **doc,
                "agents": {**doc["agents"], claimant: {"member_id": atlas.slug}},
            }
        },
    )
    mc = homes.use("b")
    twin = create_bot("Atlas!")
    assert twin.slug == atlas.slug
    await chat_in_dm(twin, "the twin's own words")
    binding = dm_binding_path(twin.slug).read_bytes()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode=mode)

    assert dm_binding_path(twin.slug).read_bytes() == binding
    assert _thread_files(mc, atlas) == {}
    assert summary["sessions_member_withheld"] == 1, summary


@pytest.mark.asyncio
async def test_remove_when_free_tries_again_while_the_file_is_in_use() -> None:
    calls: list[int] = []

    def remove() -> None:
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError(13, "in use")

    await remove_when_free(remove)

    assert len(calls) == 3


@pytest.mark.asyncio
async def test_remove_when_free_raises_any_other_error_at_once() -> None:
    calls: list[int] = []

    def remove() -> None:
        calls.append(1)
        raise FileNotFoundError(2, "gone")

    with pytest.raises(FileNotFoundError):
        await remove_when_free(remove)

    assert len(calls) == 1


def test_thread_files_lists_a_lock_sidecar_without_opening_it(tmp_path, monkeypatch) -> None:
    bot = MadeBot(name="Atlas", slug="atlas", member_id="m-1", store="atlas-mem", workspace="atlas")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    stem = f"dashboard_{bot.slot_key}"
    (sessions / f"{stem}.jsonl").write_bytes(b"chat")
    (sessions / f"{stem}.jsonl.lock").write_bytes(b"")

    def refusing(real):
        def opened(path, *args, **kwargs):
            if isinstance(path, (str, bytes, os.PathLike)) and os.fsdecode(path).endswith(".lock"):
                raise PermissionError(13, "Permission denied")
            return real(path, *args, **kwargs)

        return opened

    monkeypatch.setattr(Path, "open", refusing(Path.open))
    monkeypatch.setattr("builtins.open", refusing(open))
    monkeypatch.setattr(os, "open", refusing(os.open))

    assert _thread_files(tmp_path, bot) == {f"{stem}.jsonl": b"chat", f"{stem}.jsonl.lock": None}
