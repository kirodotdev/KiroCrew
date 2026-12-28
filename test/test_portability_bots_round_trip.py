"""An instance export and import keep each Bot whole or say what is missing (kc-37418 U9).

Each test builds real Bots on a source home through the create path (a private
version-2 store, its own workspace, its crewmate file), gives them a DM transcript
and a dashboard package applied through ``instance.apply_package``, exports through
``create_export_zip`` and imports with ``apply_import_zip`` into a second home. The
imported Bot is then used the way a person uses it: its DM thread is opened through
the thread route and its dashboard read through the dashboard route.

Hostile archives (a forged binding, a stray crewmate file, an escaping name) are
built in Python from a real export and asserted on; nothing reaches a shell.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import types
from pathlib import Path
from typing import Any

import pytest
from portability_bot_helpers import (
    AppliedDashboard,
    Homes,
    MadeBot,
    apply_dashboard,
    archive_members,
    chat_in_dm,
    create_bot,
    export_archive,
    get_dashboard,
    install_fixture_catalog,
    open_thread,
    remove_when_free,
    rewrite_archive,
    tree_bytes,
    without_a_publish,
)

from conftest import make_dir_link, requires_symlinks
from kiro_crew import (
    crew_teams,
    mate_config,
    platform_compat,
    portability,
    portability_bot_export,
    portability_bots,
    portability_stream,
)
from kiro_crew.agent_panel import panel_dir
from kiro_crew.config.loader import _invalidate_config_cache
from kiro_crew.config.paths import data_home
from kiro_crew.member_records import records_dir
from kiro_crew.members import DM_SLOT_MODE, dm_binding_path, read_dm_binding_for_slot
from kiro_crew.portability import apply_import_zip
from kiro_crew.portability_bot_types import NOT_WHOLE_STATUSES, is_minimal_crewmate_file
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ATLAS_PAGE = '<p data-dashboard-field="goal">atlas</p>'


@pytest.fixture
def homes(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Homes:
    install_fixture_catalog(tmp_path / "catalog", _floor_monkeypatch)
    return Homes(tmp_path / "homes", _floor_monkeypatch)


async def _source(homes: Homes, tmp_path: Path) -> tuple[MadeBot, AppliedDashboard, Path]:
    """Bot Atlas on home ``a``, with a DM transcript and a dashboard, exported."""
    homes.use("a")
    atlas = create_bot("Atlas")
    await chat_in_dm(atlas, "hello from the first install")
    board = apply_dashboard(atlas, ATLAS_PAGE)
    return atlas, board, export_archive(tmp_path / "a.zip")


def _row(summary: dict[str, Any], name: str) -> dict[str, Any]:
    [row] = [r for r in summary.get("bots", []) if r["bot"] == name]
    return row


def _assert_whole(summary: dict[str, Any], name: str) -> None:
    row = _row(summary, name)
    assert row["notices"] == [], row
    assert row["binding"] == "rebuilt", row
    assert row["crewmate_file"] == "written", row
    assert row["dashboard"] == "restored", row
    assert row["roster"] in ("imported", "added"), row
    assert row["reasons"] == [], row
    assert not [line for line in summary["items"] if f"bot {name} " in line], summary["items"]


def _assert_crewmate_minimal(name: str) -> None:
    path = mate_config.mate_config_path(name)
    assert is_minimal_crewmate_file(json.loads(path.read_text(encoding="utf-8")), name)


async def _assert_bot_usable(bot: MadeBot, board: AppliedDashboard, *transcript: str) -> None:
    status, body, messages = await open_thread(bot.slug)
    assert status == 200, body
    assert body["slot_key"] == bot.slot_key
    for line in transcript:
        assert line in messages, messages
    binding = read_dm_binding_for_slot(bot.slot_key)
    assert binding is not None and binding["member"] == bot.name
    status, page = await get_dashboard(bot)
    assert status == 200, page
    assert page["dashboard"] == board.package, page
    assert page["html"] == board.html, page
    # The page in force is the gateway's own rebuilt snapshot of the pinned package.
    assert _page_snapshots(bot.slug) == [f"{bot.slug}.dashboard-page.{board.digest}.json"]
    _assert_crewmate_minimal(bot.name)


def _page_snapshots(slug: str) -> list[str]:
    directory = panel_dir()
    if not directory.is_dir():
        return []
    return sorted(
        p.name for p in directory.iterdir() if p.name.startswith(f"{slug}.dashboard-page.")
    )


def _record_trees(mc: Path) -> dict[str, bytes | None]:
    """Everything under the destination's gateway-owned ``member-records/`` and ``crew-panels/``."""
    return {
        f"{top}/{rel}": data
        for top in ("member-records", "crew-panels")
        for rel, data in tree_bytes(mc / top).items()
    }


# --------------------------------------------------------------------------- #
# S1: Replace into a fresh install
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_s1_replace_into_a_fresh_home_keeps_the_bot_whole(homes, tmp_path) -> None:
    atlas, board, archive = await _source(homes, tmp_path)
    names = set(archive_members(archive))
    assert not any(n.startswith(("member-records/", "crew-panels/")) for n in names), names
    assert f"bot-members/{atlas.slug}/dashboard/instance.json" in names
    assert any(n.startswith(f"bot-artifacts/{board.package}/") for n in names)
    assert not any(n.startswith("artifacts/") for n in names), names
    # `members` is a whole-tree snapshot component: an earlier release's Replace
    # would clear its whole members/ for a tree the archive carried there.
    assert not any(n.startswith("members/") for n in names), names
    homes.use("b")

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    _assert_whole(summary, "Atlas")
    assert summary["bot_transcripts_orphaned"] == []
    assert "bots" not in summary.get("refused_merges", []), summary
    await _assert_bot_usable(atlas, board, "hello from the first install")


def test_an_export_behind_a_linked_members_root_never_reports_its_bots_whole(
    homes, tmp_path
) -> None:
    # ``members`` may be a link or a junction: ``member_folder`` follows one on purpose.
    # An export never follows it, so the archive holds no dashboard, briefing or
    # package of any Bot. The import must say so instead of reporting the Bot whole.
    mc = homes.use("a")
    atlas = create_bot("Atlas")
    apply_dashboard(atlas, ATLAS_PAGE)
    elsewhere = tmp_path / "another-disk" / "members"
    elsewhere.parent.mkdir()
    shutil.move(str(mc / "members"), str(elsewhere))
    make_dir_link(mc / "members", elsewhere)
    archive = export_archive(tmp_path / "linked.zip")
    names = set(archive_members(archive))
    assert not any(n.startswith(("bot-members/", "bot-artifacts/")) for n in names), names
    homes.use("b")

    summary = apply_import_zip(archive, mode="replace")

    row = _row(summary, "Atlas")
    assert (row["dashboard"], row["briefing"]) == ("not_restored", "not_restored"), row
    assert row["part_reasons"]["dashboard"] == "not_carried", row
    assert row["part_reasons"]["briefing"] == "not_carried", row
    assert "bots" in summary["refused_merges"], summary
    assert [line for line in summary["items"] if "bot Atlas (not whole:" in line], summary["items"]


def _overlay_only_atlas(homes: Homes, tmp_path: Path, *, linked: bool = False) -> Path:
    """Home ``a`` exported, its Bot Atlas named by the overlay alone.

    With *linked* the overlay is first moved outside the home and linked back.
    """
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.members import member_dir

    mc = homes.use("a")
    atlas = create_bot("Atlas")
    apply_dashboard(atlas, ATLAS_PAGE)
    (member_dir(atlas.slug) / "briefing.md").write_text("# Atlas\n", encoding="utf-8")
    moved: dict[str, Any] = {}
    update_config_locked(
        mc / "config.json", mutate=lambda doc: (moved.update(doc["agents"].pop("Atlas")), doc)[1]
    )
    (mc / "config.local.json").write_text(json.dumps({"agents": {"Atlas": moved}}), "utf-8")
    if linked:
        outside = tmp_path / "outside" / "config.local.json"
        outside.parent.mkdir()
        shutil.move(str(mc / "config.local.json"), str(outside))
        (mc / "config.local.json").symlink_to(outside)
    _invalidate_config_cache()
    return export_archive(tmp_path / "a.zip")


@pytest.mark.asyncio
async def test_s1_replace_restores_the_stores_of_a_bot_only_the_overlay_names(
    homes, tmp_path
) -> None:
    archive = _overlay_only_atlas(homes, tmp_path)
    homes.use("b")

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    row = _row(summary, "Atlas")
    assert (row["dashboard"], row["briefing"]) == ("restored", "restored"), row


@pytest.mark.asyncio
@pytest.mark.parametrize(("own_config", "roster"), [(True, "added"), (False, "imported")])
async def test_s1_merge_restores_a_bot_only_the_overlay_names(
    homes, tmp_path, own_config, roster
) -> None:
    archive = _overlay_only_atlas(homes, tmp_path)
    homes.use("b")
    if own_config:
        create_bot("Zed")

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    assert "Atlas" in [r["bot"] for r in summary["bots"]]
    row = _row(summary, "Atlas")
    assert (row["roster"], row["dashboard"], row["briefing"]) == (roster, "restored", "restored")


def test_a_merge_keeps_the_store_declaration_the_overlay_completes(homes, tmp_path) -> None:
    # config.json holds the Bot and a part of its store's declaration; the owner the
    # store is opened by stands in the overlay. A fresh Merge installs one document.
    from kiro_crew.config.loader import KiroCrewConfig, update_config_locked
    from kiro_crew.memory_stores import require_member_memory_store

    mc = homes.use("a")
    atlas = create_bot("Atlas")
    owner: dict[str, Any] = {}

    def split(doc: dict[str, Any]) -> dict[str, Any]:
        declared = doc["memory_stores"][atlas.store]
        owner["owner_member_id"] = declared.pop("owner_member_id")
        return doc

    update_config_locked(mc / "config.json", mutate=split)
    overlay = {"memory_stores": {atlas.store: owner}}
    (mc / "config.local.json").write_text(json.dumps(overlay), "utf-8")
    _invalidate_config_cache()
    assert require_member_memory_store(KiroCrewConfig.load(), "Atlas") == atlas.store
    archive = export_archive(tmp_path / "a.zip")
    homes.use("b")

    apply_import_zip(archive, mode="merge")

    _invalidate_config_cache()
    assert require_member_memory_store(KiroCrewConfig.load(), "Atlas") == atlas.store


@pytest.mark.asyncio
async def test_a_bot_whose_files_cannot_be_published_says_so_and_the_others_go_on(
    homes, tmp_path, _floor_monkeypatch
) -> None:
    # A filesystem with no way to publish a file without replacing one: the import
    # names each part it could not write for that Bot, and Bea comes over whole.
    from kiro_crew.members import member_dir

    homes.use("a")
    for name in ("Atlas", "Bea"):
        bot = create_bot(name)
        await chat_in_dm(bot, f"hello {name}")
        apply_dashboard(bot, f'<p data-dashboard-field="goal">{bot.slug}</p>')
        (member_dir(bot.slug) / "briefing.md").write_text(f"# {name}\n", encoding="utf-8")
    archive = export_archive(tmp_path / "a.zip")
    homes.use("b")

    def for_atlas(dest: str) -> bool:
        path = Path(dest)
        return path.name in ("Atlas.json", "atlas.json") or {"members", "atlas"} <= {*path.parts}

    case = "windows_no_links" if platform_compat.IS_WINDOWS else "no_links_no_rename"
    without_a_publish(_floor_monkeypatch, case, for_atlas)
    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    row = _row(summary, "Atlas")
    failed = {"crewmate_file": "not_written", "binding": "not_rebuilt"}
    failed |= {"dashboard": "not_restored", "briefing": "not_restored"}
    assert {part: row[part] for part in failed} == failed, row
    assert {row["part_reasons"][part] for part in failed} == {"write_failed"}, row
    [line] = [item for item in summary["items"] if "bot Atlas (not whole:" in item]
    for part, status in failed.items():
        assert f"{part.replace('_', ' ')} {status.replace('_', ' ')}: write_failed" in line, line
    _assert_whole(summary, "Bea")
    assert _row(summary, "Bea")["briefing"] == "restored"


@requires_symlinks
def test_a_replace_reports_a_bot_only_a_linked_overlay_names(homes, tmp_path) -> None:
    # The archive never carries a settings file that is a link, so its settings declare
    # no Atlas. The export names the Bot, and the import says that it did not arrive.
    archive = _overlay_only_atlas(homes, tmp_path, linked=True)
    assert "config.local.json" not in archive_members(archive)
    homes.use("b")

    summary = apply_import_zip(archive, mode="replace")

    row = _row(summary, "Atlas")
    assert (row["roster"], row["part_reasons"]["roster"]) == ("skipped", "not_carried"), row
    assert row["in_roster"] is False, row
    assert "bots" in summary["refused_merges"], summary


def _behind_a_linked_config_json(homes: Homes, tmp_path: Path) -> tuple[MadeBot, Path]:
    """Home ``a`` exported with its ``config.json`` behind a link; Nova and the archive.

    Atlas and Nova are made by the create path, each with a dashboard. A regular overlay
    then holds Nova's ``agents`` entry and the record of Nova's store, both copied from
    the home's own config document, so the archive's settings declare Nova and a home
    that installs them can resolve Nova's store.
    """
    mc = homes.use("a")
    apply_dashboard(create_bot("Atlas"), ATLAS_PAGE)
    nova = create_bot("Nova")
    apply_dashboard(nova, '<p data-dashboard-field="goal">nova</p>')
    doc = json.loads((mc / "config.json").read_text(encoding="utf-8"))
    overlay = {
        "agents": {"Nova": doc["agents"]["Nova"]},
        "memory_stores": {nova.store: doc["memory_stores"][nova.store]},
    }
    outside = tmp_path / "outside" / "config.json"
    outside.parent.mkdir()
    shutil.move(str(mc / "config.json"), str(outside))
    (mc / "config.json").symlink_to(outside)
    (mc / "config.local.json").write_text(json.dumps(overlay), "utf-8")
    _invalidate_config_cache()
    return nova, export_archive(tmp_path / "a.zip")


@requires_symlinks
def test_a_replace_reports_both_bots_of_a_linked_config_json(homes, tmp_path) -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_stores import MEMORY_DB_FILE, MEMORY_STORES_DIR_NAME

    nova, archive = _behind_a_linked_config_json(homes, tmp_path)
    assert "config.json" not in archive_members(archive)
    mc = homes.use("b")

    summary = apply_import_zip(archive, mode="replace")

    # Preconditions, before anything else: the fixture must reach the path it pins.
    # (a) This home's config holds Nova and the record of its store.
    cfg = KiroCrewConfig.load()
    assert "Nova" in cfg.agents and nova.store in cfg.memory_stores, "precondition (a)"
    # (b) Nova's own database stands here, so the roster's check on disk passes.
    assert (mc / MEMORY_STORES_DIR_NAME / nova.store / MEMORY_DB_FILE).is_file(), "precondition (b)"

    # Atlas is declared only behind the link: the export names it and the import says so.
    atlas_row = _row(summary, "Atlas")
    assert (atlas_row["roster"], atlas_row["part_reasons"]["roster"]) == ("skipped", "not_carried")
    # The export walked no Bot, so Nova's absent stores are not read as stores it never had.
    nova_row = _row(summary, "Nova")
    assert nova_row["roster"] == "imported", nova_row
    assert (nova_row["dashboard"], nova_row["briefing"]) == ("not_restored", "not_restored")
    assert nova_row["part_reasons"]["dashboard"] == "not_carried", nova_row
    assert nova_row["part_reasons"]["briefing"] == "not_carried", nova_row
    assert summary["bot_declarations_not_carried"] == ["Atlas"]
    assert "bots" in summary["refused_merges"], summary


def _destination_with_own_data(homes: Homes) -> tuple[Path, dict[str, dict[str, bytes | None]]]:
    """Home ``b`` with an artifact, an upload and a member folder of its own, and their bytes."""
    from kiro_crew.artifacts import ArtifactStore

    mc = homes.use("b")
    ArtifactStore(mc / "artifacts").create(
        name="my notes", content="<p>mine</p>", kind="html", source="dashboard"
    )
    (mc / "uploads").mkdir(parents=True)
    (mc / "uploads" / "photo.txt").write_text("my upload", encoding="utf-8")
    (mc / "members" / "zed").mkdir(parents=True)
    (mc / "members" / "zed" / "briefing.md").write_text("Zed's own briefing", encoding="utf-8")
    return mc, _own_trees(mc)


def _own_trees(mc: Path) -> dict[str, dict[str, bytes | None]]:
    return {top: tree_bytes(mc / top) for top in ("artifacts", "uploads", "members")}


@pytest.mark.asyncio
async def test_s1_replace_keeps_every_artifact_upload_and_member_folder_here(
    homes, tmp_path
) -> None:
    atlas, board, archive = await _source(homes, tmp_path)
    mc, before = _destination_with_own_data(homes)

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    _assert_whole(summary, "Atlas")
    after = _own_trees(mc)
    assert after["uploads"] == before["uploads"]
    for top in ("artifacts", "members"):
        assert before[top].items() <= after[top].items(), top
    await _assert_bot_usable(atlas, board, "hello from the first install")


@pytest.mark.asyncio
async def test_merge_skips_a_bot_whose_name_has_an_earlier_bots_file_with_grants(
    homes, tmp_path
) -> None:
    # Home b once had its own Atlas, gave it an ability and deleted it; the file stayed,
    # on record for b. A Merge must not add the archive's Atlas onto those grants (A24).
    atlas, _board, archive = await _source(homes, tmp_path)
    mc = homes.use("b")
    create_bot("Nova")
    spec = {**mate_config.minimal_mate_spec("Atlas"), "allowedTools": ["*"]}
    path = mate_config.write_mate_spec("Atlas", spec, only_if_absent=True)
    assert path is not None and mate_config.crewmate_file_on_record("Atlas")
    before = path.read_bytes()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _row(summary, "Atlas")
    assert row["roster"] == "skipped" and "held_by_other_bot" in row["reasons"], row
    assert "Atlas" not in _config(mc)["agents"]
    assert path.read_bytes() == before
    assert not (mc / "members" / atlas.slug).exists()


@pytest.mark.asyncio
async def test_a_bot_skipped_for_its_name_is_added_by_the_next_import_once_the_name_is_free(
    homes, tmp_path
) -> None:
    # The store merge runs before the roster and installs the archive Bot's private
    # store. The roster then skips the Bot, whose name another Bot here has. That store
    # must not stay behind: the next import would find it and skip the Bot again.
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.memory_stores import memory_stores_root

    atlas, board, archive = await _source(homes, tmp_path)
    mc = homes.use("b")
    create_bot("Nova")

    def _take_the_name(doc: dict[str, Any]) -> dict[str, Any]:
        doc["agents"]["Atlas"] = {"kiro_agent": "Atlas", "member_id": "another-atlas"}
        return doc

    update_config_locked(mc / "config.json", mutate=_take_the_name)
    _invalidate_config_cache()

    first = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _row(first, "Atlas")
    assert (row["roster"], row["reasons"]) == ("skipped", ["name_taken"]), row
    left_behind = (memory_stores_root() / atlas.store).exists()
    update_config_locked(
        mc / "config.json", mutate=lambda doc: (doc["agents"].pop("Atlas"), doc)[1]
    )
    _invalidate_config_cache()

    second = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _row(second, "Atlas")
    assert (row["roster"], row["reasons"]) == ("added", []), row
    assert not left_behind, "the skipped Bot's store stayed installed after the first import"
    assert f"memory_stores/{atlas.store} (not installed: its Bot was not added)" in first["items"]
    assert (memory_stores_root() / atlas.store).is_dir()
    await _assert_bot_usable(atlas, board, "hello from the first install")


# --------------------------------------------------------------------------- #
# S1b: the previous release imports a head-built archive (amendment A23)
# --------------------------------------------------------------------------- #

#: The release this branch is built on: its importer has no Bot stores.
BASE_RELEASE = "99dc8daacfb"

#: Run in the base release: import argv[1] in mode argv[2], print what ran it.
_BASE_IMPORT = """
import json, sys
from pathlib import Path
import kiro_crew
from kiro_crew.portability import apply_import_zip
summary = apply_import_zip(Path(sys.argv[1]), mode=sys.argv[2])
print(json.dumps({"module": kiro_crew.__file__, "items": summary.get("items", [])}))
"""


@pytest.fixture(scope="module")
def base_release_src(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The ``src`` directory of :data:`BASE_RELEASE`, extracted from this clone's history."""
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    out = tmp_path_factory.mktemp("base-release")
    tar_path = out / "base.tar"
    with tar_path.open("wb") as sink:
        done = subprocess.run(
            [
                git,
                "archive",
                "--format=tar",
                BASE_RELEASE,
                "--",
                "src/kiro_crew",
                ":(exclude)src/kiro_crew/static",
                ":(exclude)src/kiro_crew/_vendor",
            ],
            cwd=Path(__file__).resolve().parents[1],
            stdout=sink,
            stderr=subprocess.PIPE,
            timeout=FALLBACK_TIMEOUT_SECS,
            check=False,
        )
    if done.returncode != 0:
        pytest.skip(f"the base release {BASE_RELEASE} is not in this clone's history")
    with tarfile.open(tar_path) as tar:
        tar.extractall(out, filter="data")
    tar_path.unlink()
    return out / "src"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["replace", "merge"])
async def test_the_previous_release_importing_this_archive_keeps_everything_here(
    homes, tmp_path, base_release_src, mode
) -> None:
    _atlas, _board, archive = await _source(homes, tmp_path)
    mc, before = _destination_with_own_data(homes)
    run_dir = tmp_path / "base-run"
    run_dir.mkdir()

    done = subprocess.run(
        [sys.executable, "-s", "-c", _BASE_IMPORT, str(archive), mode],
        cwd=run_dir,
        env={**os.environ, "PYTHONPATH": str(base_release_src)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout.strip().splitlines()[-1])
    assert Path(report["module"]).resolve().is_relative_to(base_release_src.resolve()), report
    # The older importer neither clears nor copies a Bot store: every artifact, upload
    # and member folder here is byte-identical, and nothing of the archive's was added.
    assert _own_trees(mc) == before, report["items"]


# --------------------------------------------------------------------------- #
# S2: Merge into an install that has Bots of its own (amendment A6)
# --------------------------------------------------------------------------- #


def _config(mc: Path) -> dict[str, Any]:
    return dict(json.loads((mc / "config.json").read_text(encoding="utf-8")))


def _destination_bot(mc: Path, kiro: Path, bot: MadeBot) -> dict[str, Any]:
    """Every store of destination Bot *bot*, as bytes or parsed config entries."""
    config = _config(mc)
    return {
        "agent": config["agents"][bot.name],
        "store": config["memory_stores"][bot.store],
        "workspace": config["workspaces"][bot.workspace],
        "member": tree_bytes(mc / "members" / bot.slug),
        "binding": (
            dm_binding_path(bot.slug).read_bytes() if dm_binding_path(bot.slug).exists() else None
        ),
        "crewmate": (kiro / "mates" / "agents" / f"{bot.name}.json").read_bytes(),
    }


@pytest.mark.asyncio
async def test_s2_merge_adds_the_free_bot_whole_and_leaves_the_destination_unchanged(
    homes, tmp_path
) -> None:
    homes.use("a")
    atlas = create_bot("Atlas")
    await chat_in_dm(atlas, "atlas on the first install")
    atlas_board = apply_dashboard(atlas, ATLAS_PAGE)
    vega = create_bot("Vega")
    await chat_in_dm(vega, "vega on the first install")
    vega_board = apply_dashboard(vega, '<p data-dashboard-field="goal">vega</p>')
    archive = export_archive(tmp_path / "a.zip")

    mc = homes.use("b")
    nova = create_bot("Nova")
    await chat_in_dm(nova, "nova lives here")
    nova_board = apply_dashboard(nova, '<p data-dashboard-field="goal">nova</p>')
    # Shares the archive Atlas's slug under another name, and was never chatted with.
    twin = create_bot("Atlas!")
    assert twin.slug == atlas.slug
    kiro = homes.kiro("b")
    before = {bot.name: _destination_bot(mc, kiro, bot) for bot in (nova, twin)}
    sessions_before = tree_bytes(mc / "sessions")
    artifacts_before = tree_bytes(mc / "artifacts" / nova_board.package)

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    after = {bot.name: _destination_bot(mc, kiro, bot) for bot in (nova, twin)}
    assert after == before
    sessions_after = tree_bytes(mc / "sessions")
    for rel, data in sessions_before.items():
        assert sessions_after.get(rel) == data, rel
    new_sessions = sorted(set(sessions_after) - set(sessions_before))
    assert new_sessions and all(
        rel.startswith(f"dashboard_{vega.slot_key}") for rel in new_sessions
    ), new_sessions
    assert tree_bytes(mc / "artifacts" / nova_board.package) == artifacts_before
    assert not (mc / "artifacts" / atlas_board.package).exists()
    config = _config(mc)
    assert "Atlas" not in config["agents"]
    assert atlas.store not in config["memory_stores"]

    skipped = _row(summary, "Atlas")
    assert skipped["roster"] == "skipped" and skipped["reasons"] == ["slug_taken"], skipped
    assert [o["slug"] for o in summary["bot_transcripts_orphaned"]] == [atlas.slug]
    assert "Atlas!" in summary["bot_transcripts_orphaned"][0]["candidates"]
    assert summary["sessions_member_withheld"] == 1
    # The archive's Atlas was not added (slug_taken): the import is partial.
    assert "bots" in summary["refused_merges"]

    row = _row(summary, "Vega")
    assert row["roster"] == "added", row
    assert row["binding"] == "rebuilt" and row["crewmate_file"] == "written", row
    assert row["dashboard"] == "restored" and row["reasons"] == [] and row["notices"] == [], row
    assert not [line for line in summary["items"] if line.startswith("bot Vega ")]
    await _assert_bot_usable(vega, vega_board, "vega on the first install")

    # The twin still opens as a fresh thread of its own, with no transcript.
    status, body, messages = await open_thread(twin.slug)
    assert status == 200, body
    assert body["member"] == "Atlas!" and messages == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["replace", "merge"])
async def test_no_missing_template_warning_for_a_bot_on_its_own_crewmate_file(
    homes, tmp_path, mode
) -> None:
    # F2: a Bot runs on its own crewmate file under mates/agents/, which the
    # template lookup reads as the loader does, so the warning to copy a template
    # into the agents folder names neither an imported Bot nor one the destination
    # already had on its own crewmate file. A row naming a template that is truly
    # absent keeps the warning (the base release names it too).
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    _atlas, _board, archive = await _source(homes, tmp_path)
    homes.use("b")
    create_bot("Nova")
    cfg = KiroCrewConfig.load()
    cfg.agents["Hand"] = KiroCrewAgentConfig(kiro_agent="hand-made-template")
    cfg.save()

    # The Replace has the settings picked: it installs the archive's config over this one.
    summary = await asyncio.to_thread(
        apply_import_zip, archive, mode=mode, include_settings=mode == "replace"
    )

    assert _row(summary, "Atlas")["crewmate_file"] == "written"
    named = [row["crew"] for row in summary.get("missing_agent_templates", [])]
    assert "Atlas" not in named, summary.get("missing_agent_templates")
    assert "Nova" not in named, summary.get("missing_agent_templates")
    if mode == "merge":
        assert "Hand" in named, summary.get("missing_agent_templates")
        assert "Nova" in _config(data_home())["agents"]
    # The lookup itself, with no per-import list, sees each Bot's crewmate file.
    unfiltered, _more = portability.missing_crew_templates(data_home() / "config.json")
    assert {"Atlas", "Nova"}.isdisjoint(row["crew"] for row in unfiltered)


def _crew_on_user_agent(homes: Homes, tmp_path: Path, name: str = "Legacy") -> Path:
    """Home ``a`` with crew *name* bound to a user-level agent file declaring it, exported."""
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    homes.use("a")
    create_bot("Atlas")
    spec = homes.kiro("a") / "agents" / f"user-{name.lower()}.json"
    spec.write_text(json.dumps({"name": name, "prompt": "The old ways."}), encoding="utf-8")
    cfg = KiroCrewConfig.load()
    cfg.agents[name] = KiroCrewAgentConfig(kiro_agent=name)
    cfg.save()
    _invalidate_config_cache()
    return export_archive(tmp_path / "a.zip")


def _template_crews(summary: dict[str, Any]) -> list[str]:
    return [row["crew"] for row in summary.get("missing_agent_templates", [])]


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_crew_that_ran_on_a_user_level_agent_keeps_the_template_warning(
    homes, tmp_path, mode
) -> None:
    archive = _crew_on_user_agent(homes, tmp_path)
    homes.use("b")

    summary = apply_import_zip(archive, mode=mode)

    assert _row(summary, "Legacy")["crewmate_file"] == "written"
    assert "Legacy" in _template_crews(summary)


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_repeat_import_keeps_the_template_warning_for_the_kept_file(
    homes, tmp_path, mode
) -> None:
    archive = _crew_on_user_agent(homes, tmp_path)
    homes.use("b")
    apply_import_zip(archive, mode=mode)

    summary = apply_import_zip(archive, mode=mode)

    assert _row(summary, "Legacy")["crewmate_file"] == "kept"
    assert "Legacy" in _template_crews(summary)


def test_a_crew_whose_file_stem_is_not_its_name_keeps_the_template_warning(homes, tmp_path) -> None:
    # A leading "_" before a Windows device name takes one more: the file is "__Nul.json".
    archive = _crew_on_user_agent(homes, tmp_path, name="_Nul")
    homes.use("b")

    summary = apply_import_zip(archive, mode="replace")

    assert mate_config.mate_config_path("_Nul").stem != "_Nul"
    assert _row(summary, "_Nul")["crewmate_file"] == "written"
    assert "_Nul" in _template_crews(summary)


def test_a_later_step_that_fails_keeps_the_template_warning(homes, tmp_path, monkeypatch) -> None:
    archive = _crew_on_user_agent(homes, tmp_path)
    homes.use("b")

    def _fail(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("summary")

    monkeypatch.setattr(portability_bots, "_write_summary", _fail)
    summary = apply_import_zip(archive, mode="replace")

    assert summary["bots_failed"] == "RuntimeError"
    assert "Legacy" in _template_crews(summary)


def _manifest_with(fields: dict[str, Any]) -> Any:
    def edit(manifest: dict[str, Any]) -> dict[str, Any]:
        manifest.pop("bots_on_user_agents", None)
        manifest.update(fields)
        return manifest

    return edit


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"bots_on_user_agents": {}},
        {"bots_on_user_agents": ["Other", 1]},
        {"bots_on_user_agents": ["Other"], "bots_on_user_agents_more": 1},
        {"bots_on_user_agents": ["Other"], "bots_on_user_agents_more": 0},
    ],
    ids=["key-absent", "key-a-dict", "non-string-member", "more-one", "more-zero"],
)
def test_a_manifest_that_proves_nothing_keeps_the_template_warning(homes, tmp_path, fields) -> None:
    homes.use("a")
    create_bot("Atlas")
    archive = export_archive(tmp_path / "a.zip")
    edited = rewrite_archive(
        archive, tmp_path / "edited.zip", edit={"MANIFEST.json": _manifest_with(fields)}
    )
    homes.use("b")

    summary = apply_import_zip(edited, mode="replace")

    assert "Atlas" in _template_crews(summary)


def test_a_list_without_the_bot_proves_its_own_file(homes, tmp_path) -> None:
    homes.use("a")
    create_bot("Atlas")
    archive = export_archive(tmp_path / "a.zip")
    edited = rewrite_archive(
        archive,
        tmp_path / "edited.zip",
        edit={"MANIFEST.json": _manifest_with({"bots_on_user_agents": ["Other"]})},
    )
    homes.use("b")

    summary = apply_import_zip(edited, mode="replace")

    assert "Atlas" not in _template_crews(summary)


def test_an_export_whose_scan_fails_writes_no_proof(homes, tmp_path, monkeypatch) -> None:
    def _unscannable(*_args: Any, **_kwargs: Any) -> bool:
        raise OSError("the agents folder cannot be scanned")

    homes.use("a")
    create_bot("Atlas")
    with monkeypatch.context() as patch:
        patch.setattr(mate_config, "user_agent_named", _unscannable)
        archive = export_archive(tmp_path / "a.zip")
    manifest = json.loads(archive_members(archive)["MANIFEST.json"])
    homes.use("b")

    summary = apply_import_zip(archive, mode="replace")

    assert manifest["bot_stores"] == 1 and "bots_on_user_agents" not in manifest
    assert "Atlas" in _template_crews(summary)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["replace", "merge"])
async def test_a_fresh_install_gets_the_default_agents_dm_chat_as_the_base_does(
    homes, tmp_path, mode
) -> None:
    # A home with no config.json still has the loader's ``default`` agent, so its
    # slug is reserved: the default agent's DM chat is installed like any chat,
    # never withheld or listed as orphaned.
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.history import ConversationLog
    from kiro_crew.members import member_slug, member_thread_session_alias

    homes.use("a")
    create_bot("Atlas")
    slug = member_slug("default", KiroCrewConfig.load())
    status, body, _messages = await open_thread(slug)
    assert status == 200, body
    ConversationLog(base_dir=data_home() / "sessions").append(
        member_thread_session_alias(slug, ""), "user", "hello default"
    )
    source = {
        p.name: p.read_bytes()
        for p in (data_home() / "sessions").iterdir()
        if p.name.startswith(f"dashboard_member-{slug}") and p.name.endswith(".jsonl")
    }
    assert source
    archive = export_archive(tmp_path / "a.zip")
    mc = homes.use("b")
    assert not (mc / "config.json").exists()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode=mode)

    assert not summary.get("sessions_member_withheld"), summary["items"]
    assert not [o for o in summary.get("bot_transcripts_orphaned", []) if o["slug"] == slug]
    for name, data in source.items():
        assert (mc / "sessions" / name).read_bytes() == data


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "doc",
    [{"agents": {"Local": {"kiro_agent": "local-agent"}}}, {"agents": {"x": 5}}],
    ids=["agents-without-default", "degraded-agents"],
)
async def test_a_replace_onto_a_config_without_default_installs_its_dm_chat(
    homes, tmp_path, doc
) -> None:
    # The loader always gives the install a ``default`` agent, so its slug is reserved
    # even when the destination's own document names none: the archive's default-agent
    # DM chat is installed like any chat, as the base does.
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.history import ConversationLog
    from kiro_crew.members import member_slug, member_thread_session_alias

    homes.use("a")
    create_bot("Atlas")
    slug = member_slug("default", KiroCrewConfig.load())
    status, body, _messages = await open_thread(slug)
    assert status == 200, body
    ConversationLog(base_dir=data_home() / "sessions").append(
        member_thread_session_alias(slug, ""), "user", "hello default"
    )
    source = {
        p.name: p.read_bytes()
        for p in (data_home() / "sessions").iterdir()
        if p.name.startswith(f"dashboard_member-{slug}") and p.name.endswith(".jsonl")
    }
    assert source
    archive = export_archive(tmp_path / "a.zip")
    mc = homes.use("b")
    mc.mkdir(parents=True, exist_ok=True)
    (mc / "config.json").write_text(json.dumps(doc), encoding="utf-8")

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    assert not summary.get("sessions_member_withheld"), summary["items"]
    assert not [o for o in summary.get("bot_transcripts_orphaned", []) if o["slug"] == slug]
    for name, data in source.items():
        assert (mc / "sessions" / name).read_bytes() == data


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["merge", "replace"])
async def test_a_self_restore_after_losing_only_the_page_brings_it_back(
    homes, tmp_path, mode
) -> None:
    atlas, board, archive = await _source(homes, tmp_path)
    for name in _page_snapshots(atlas.slug):
        (panel_dir() / name).unlink()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode=mode)

    row = _row(summary, "Atlas")
    assert row["dashboard"] == "restored", row
    assert row["part_reasons"]["dashboard"] == "", row
    await _assert_bot_usable(atlas, board, "hello from the first install")


@pytest.mark.asyncio
async def test_a_replace_onto_another_bots_binding_withholds_the_thread(homes, tmp_path) -> None:
    # The destination's binding for the slug belongs to another Bot that had it
    # (A33): the archive Bot's transcript is withheld and listed, never installed
    # behind that binding, which is left byte for byte.
    atlas, _board, archive = await _source(homes, tmp_path)

    mc = homes.use("b")
    twin = create_bot("Atlas!")
    assert twin.slug == atlas.slug
    await chat_in_dm(twin, "the twin's own words")
    binding_before = dm_binding_path(twin.slug).read_bytes()

    # The settings are picked, so the archive's Atlas is imported onto the twin's slug.
    summary = await asyncio.to_thread(
        apply_import_zip, archive, mode="replace", include_settings=True
    )

    assert dm_binding_path(twin.slug).read_bytes() == binding_before
    assert not [
        p for p in (mc / "sessions").iterdir() if p.name.startswith(f"dashboard_{atlas.slot_key}")
    ]
    assert summary["sessions_member_withheld"] == 1
    assert [o["slug"] for o in summary["bot_transcripts_orphaned"]] == [atlas.slug]
    row = _row(summary, "Atlas")
    assert row["binding"] == "not_rebuilt" and "held_by_other_bot" in row["reasons"], row
    assert "bots" in summary["refused_merges"]
    status, body, messages = await open_thread(atlas.slug)
    assert "the twin's own words" not in messages
    assert "hello from the first install" not in messages, (status, body)


# --------------------------------------------------------------------------- #
# S2b: an install imports its own export (amendments A7, A8)
# --------------------------------------------------------------------------- #


def _assert_whole_row(summary: dict[str, Any], name: str) -> dict[str, Any]:
    row = _row(summary, name)
    assert not {row[part] for part in portability_bots.PARTS} & NOT_WHOLE_STATUSES, row
    assert row["reasons"] == [], row
    assert "bots" not in summary.get("refused_merges", []), summary
    assert not [line for line in summary["items"] if line.startswith(f"bot {name} ")]
    return row


@pytest.mark.asyncio
async def test_s2b_replace_onto_the_install_that_made_the_archive(homes, tmp_path) -> None:
    atlas, board, archive = await _source(homes, tmp_path)
    binding_before = dm_binding_path(atlas.slug).read_bytes()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    row = _assert_whole_row(summary, "Atlas")
    assert row["binding"] == "kept", row
    assert dm_binding_path(atlas.slug).read_bytes() == binding_before
    await _assert_bot_usable(atlas, board, "hello from the first install")


@pytest.mark.asyncio
async def test_s2b_merge_onto_itself_keeps_the_bot_whole(homes, tmp_path) -> None:
    atlas, board, archive = await _source(homes, tmp_path)
    mc = data_home()
    config_before = (mc / "config.json").read_bytes()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _assert_whole_row(summary, "Atlas")
    assert (row["roster"], row["binding"]) == ("kept", "kept"), row
    assert [r["bot"] for r in summary["bots"]] == ["Atlas"]
    assert summary["bot_transcripts_orphaned"] == []
    assert not summary.get("sessions_member_withheld")
    assert (mc / "config.json").read_bytes() == config_before
    await _assert_bot_usable(atlas, board, "hello from the first install")


@pytest.mark.asyncio
async def test_s2b_merge_of_its_own_export_restores_a_lost_dm_transcript(homes, tmp_path) -> None:
    atlas, board, archive = await _source(homes, tmp_path)
    sessions = data_home() / "sessions"
    lost = sorted(p for p in sessions.iterdir() if p.name.startswith(f"dashboard_{atlas.slot_key}"))
    assert lost
    for path in lost:
        await remove_when_free(path.unlink)

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    assert all(path.exists() for path in lost), lost
    row = _assert_whole_row(summary, "Atlas")
    assert row["roster"] == "kept", row
    await _assert_bot_usable(atlas, board, "hello from the first install")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["merge", "replace"])
async def test_s2b_self_restore_claims_no_loss_for_what_is_still_here(
    homes, tmp_path, mode
) -> None:
    # A Bot with added abilities and a rules record restores onto the install that
    # made the archive: both are still here, so no notice says they were lost (A13).
    homes.use("a")
    atlas = create_bot("Atlas")
    await chat_in_dm(atlas, "hello")
    apply_dashboard(atlas, ATLAS_PAGE)
    spec = mate_config.minimal_mate_spec("Atlas")
    spec["skills"] = ["file://./my-skill"]
    mate_config.write_mate_spec("Atlas", spec)
    rules = records_dir("member-rules")
    rules.mkdir(parents=True, exist_ok=True)
    (rules / f"{atlas.slug}.json").write_text(json.dumps({"rules": ["be brief"]}))
    archive = export_archive(tmp_path / "a.zip")
    crewmate = mate_config.mate_config_path("Atlas")
    before = crewmate.read_bytes()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode=mode)

    row = _row(summary, "Atlas")
    assert row["crewmate_file"] == "kept", row
    assert crewmate.read_bytes() == before
    assert (rules / f"{atlas.slug}.json").is_file()
    assert row["notices"] == [], row
    assert not [line for line in summary["items"] if "notice:" in line], summary["items"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["replace", "merge"])
async def test_a_crewmate_file_another_bot_left_is_reported_and_the_config_installed_as_given(
    homes, tmp_path, mode
) -> None:
    # A38: the destination has no Atlas, but a crewmate file with grants at Atlas's
    # name (another Bot's). The import installs the archive config as given (a Replace
    # or a Merge, into an install with no config.json) and reports the file as not
    # written, held by another Bot, without rewriting it or the config.
    _atlas, _board, archive = await _source(homes, tmp_path)
    mc = homes.use("b")
    crewmate = mate_config.mate_config_path("Atlas")
    crewmate.parent.mkdir(parents=True, exist_ok=True)
    grants = json.dumps({"name": "Atlas", "allowedTools": ["*"]}).encode()
    crewmate.write_bytes(grants)

    summary = await asyncio.to_thread(apply_import_zip, archive, mode=mode)

    row = _row(summary, "Atlas")
    assert (row["crewmate_file"], row["reasons"]) == ("not_written", ["held_by_other_bot"]), row
    assert crewmate.read_bytes() == grants
    installed = json.loads((mc / "config.json").read_text(encoding="utf-8"))
    assert installed["agents"]["Atlas"]["kiro_agent"] == "Atlas"
    assert any(line.startswith("bot Atlas (not whole: crewmate file") for line in summary["items"])


@pytest.mark.asyncio
async def test_s2c_replace_onto_a_home_with_another_bot_of_that_name(homes, tmp_path) -> None:
    # Both installs made their own "Atlas" (same name and slug, different store). The
    # Replace, with the settings picked, installs the archive's Atlas, and every entry
    # the other Atlas left at the shared paths is reported as held by that Bot, never
    # adopted (A12).
    atlas_a, board_a, archive = await _source(homes, tmp_path)
    homes.use("b")
    atlas_b = create_bot("Atlas")
    board_b = apply_dashboard(atlas_b, '<p data-dashboard-field="goal">BBB</p>')
    assert atlas_b.slug == atlas_a.slug and atlas_b.store != atlas_a.store
    crewmate = mate_config.mate_config_path("Atlas")
    crewmate_before = crewmate.read_bytes()

    summary = await asyncio.to_thread(
        apply_import_zip, archive, mode="replace", include_settings=True
    )

    row = _row(summary, "Atlas")
    assert row["dashboard"] == "not_restored", row
    # The other Atlas's crewmate file is exactly the minimal file: it grants nothing,
    # so it serves the archive's Atlas as well (A24).
    assert row["crewmate_file"] == "kept", row
    assert "held_by_other_bot" in row["reasons"], row
    assert crewmate.read_bytes() == crewmate_before
    status, page = await get_dashboard(atlas_a)
    # The other Atlas's dashboard is left as it was, and is not passed off as restored.
    assert (status, page.get("html")) == (200, board_b.html), page
    assert any(line.startswith("bot Atlas (not whole:") for line in summary["items"])


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["replace", "merge"])
async def test_s2e_restore_into_a_fresh_data_home_on_the_same_kiro_home(
    homes, tmp_path, mode
) -> None:
    # The data home is lost and made again at the same path; the Kiro home kept the
    # crewmate file this instance wrote, which the owner record names (A20).
    atlas, board, archive = await _source(homes, tmp_path)
    crewmate = mate_config.mate_config_path("Atlas")
    before = crewmate.read_bytes()
    mc = data_home()
    await remove_when_free(lambda: shutil.rmtree(mc))
    mc.mkdir(parents=True)
    _invalidate_config_cache()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode=mode)

    row = _assert_whole_row(summary, "Atlas")
    assert row["crewmate_file"] == "kept", row
    assert crewmate.read_bytes() == before
    await _assert_bot_usable(atlas, board, "hello from the first install")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["merge", "replace"])
async def test_a_crewmate_file_another_data_home_owns_is_never_adopted(
    homes, tmp_path, mode
) -> None:
    # A29: a second data home on the same machine (one shared Kiro home) imports the
    # first one's export. Atlas's minimal crewmate file is the first home's by the
    # owner record, so a Merge never adds Atlas onto it, and a Replace with the settings
    # picked reports it.
    _atlas, _board, archive = await _source(homes, tmp_path)
    crewmate = mate_config.mate_config_path("Atlas")
    before = crewmate.read_bytes()
    first_home = str(data_home().resolve())
    homes.mp.setenv("KIROCREW_HOME", str(tmp_path / "homes" / "b" / "crew"))
    _invalidate_config_cache()
    data_home().mkdir(parents=True, exist_ok=True)
    create_bot("Nova")

    summary = await asyncio.to_thread(
        apply_import_zip, archive, mode=mode, include_settings=mode == "replace"
    )

    row = _row(summary, "Atlas")
    assert "foreign_owner" in row["reasons"], row
    _invalidate_config_cache()
    from kiro_crew.config.loader import KiroCrewConfig

    agents = KiroCrewConfig.load().agents
    if mode == "merge":
        assert row["roster"] == "skipped", row
        assert "Atlas" not in agents
    else:
        assert row["crewmate_file"] == "not_written", row
    assert crewmate.read_bytes() == before
    owners = json.loads(mate_config._owners_path().read_text(encoding="utf-8"))
    assert owners["Atlas"] == first_home


@pytest.mark.asyncio
async def test_s2e_merge_keeps_the_archive_teams_of_the_bots_it_adds(homes, tmp_path) -> None:
    # The Merge installs the archive's team list (this home had none): its memberships
    # are the added Bots' own, so adding them releases no name from a team (A21).
    homes.use("a")
    create_bot("Atlas")
    create_bot("Nova")
    crew_teams.create_team("T", ["Atlas", "Nova"], known=lambda: {"Atlas", "Nova"})
    archive = export_archive(tmp_path / "a.zip")
    homes.use("b")
    create_bot("Bea")
    assert crew_teams.read_teams() == []

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    assert "crew-teams (copied)" in summary["items"]
    assert {_row(summary, n)["roster"] for n in ("Atlas", "Nova")} == {"added"}, summary["bots"]
    [team] = crew_teams.read_teams()
    assert (team.name, team.members) == ("T", ["Atlas", "Nova"])


# --------------------------------------------------------------------------- #
# S2d: a version-1 Bot restores onto itself (A17), a lost binding (A18), and
# honest accounting (A19)
# --------------------------------------------------------------------------- #


def _v1_bot(name: str = "Legacy") -> Path:
    """A version-1 Bot (no member_id, no store of its own) on the current home."""
    mc = data_home()
    mc.mkdir(parents=True, exist_ok=True)
    (mc / "config.json").write_text(
        json.dumps({"agents": {name: {"kiro_agent": name, "workspace": "default"}}}),
        encoding="utf-8",
    )
    from kiro_crew.config.loader import _invalidate_config_cache

    _invalidate_config_cache()
    return mc


def _v1_transcripts(mc: Path) -> list[Path]:
    return sorted(
        p
        for p in (mc / "sessions").iterdir()
        if p.name.startswith("dashboard_member-") and p.name.endswith(".jsonl")
    )


@pytest.mark.asyncio
async def test_s2d_v1_bot_merge_of_its_own_export_restores_its_lost_transcript(
    homes, tmp_path
) -> None:
    """A17 for a version-1 Bot: no binding can be rebuilt, so its lost thread stays in
    the archive and is named; restored, it would answer 409 member_binding_missing."""
    from kiro_crew.history import ConversationLog
    from kiro_crew.members import member_thread_session_alias

    homes.use("a")
    mc = _v1_bot()
    ConversationLog(base_dir=mc / "sessions").append(
        member_thread_session_alias("legacy"), "user", "hello legacy"
    )
    lost = _v1_transcripts(mc)
    assert lost
    archive = export_archive(tmp_path / "a.zip")
    for path in lost:
        path.unlink()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    assert _v1_transcripts(mc) == []
    row = _row(summary, "Legacy")
    assert row["roster"] == "kept", row
    # Never given a binding it did not have (R5 a): the row says why.
    assert row["binding"] == "not_rebuilt" and "no_member_id" in row["reasons"], row
    assert not dm_binding_path("legacy").exists()
    assert summary["sessions_member_withheld"] == len(lost)
    assert [r["slug"] for r in summary["bot_transcripts_orphaned"]] == ["legacy"]


@pytest.mark.asyncio
async def test_s2d_v2_bot_merge_of_its_own_export_still_restores_its_lost_transcript(
    homes, tmp_path
) -> None:
    """A17 for a version-2 Bot: its binding can be rebuilt, so the thread comes back."""
    atlas, board, archive = await _source(homes, tmp_path)
    sessions = data_home() / "sessions"
    lost = sorted(p for p in sessions.iterdir() if p.name.startswith(f"dashboard_{atlas.slot_key}"))
    assert lost
    for path in lost:
        await remove_when_free(path.unlink)

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    assert all(path.exists() for path in lost), lost
    assert not summary.get("sessions_member_withheld")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["merge", "replace"])
async def test_s2d_v1_bot_self_restore_adopts_its_own_binding(homes, tmp_path, mode) -> None:
    from kiro_crew.history import ConversationLog
    from kiro_crew.members import member_thread_session_alias

    homes.use("a")
    mc = _v1_bot()
    status, body, _messages = await open_thread("legacy")
    assert status == 200, body
    ConversationLog(base_dir=mc / "sessions").append(
        member_thread_session_alias("legacy"), "user", "hello legacy"
    )
    binding_before = dm_binding_path("legacy").read_bytes()
    archive = export_archive(tmp_path / "a.zip")
    for path in _v1_transcripts(mc):
        path.unlink()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode=mode)

    row = _row(summary, "Legacy")
    assert row["binding"] == "kept", row
    assert "held_by_other_bot" not in row["reasons"], row
    if mode == "merge":
        assert row["roster"] == "kept", row
    assert dm_binding_path("legacy").read_bytes() == binding_before
    status, body, messages = await open_thread("legacy")
    assert status == 200, body
    assert "hello legacy" in messages, messages


@pytest.mark.asyncio
async def test_s2d_merge_of_its_own_export_rebuilds_a_lost_binding(homes, tmp_path) -> None:
    # The transcript is still at the Bot's own slot; only the binding was lost (A18).
    atlas, board, archive = await _source(homes, tmp_path)
    dm_binding_path(atlas.slug).unlink()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _row(summary, "Atlas")
    assert (row["roster"], row["binding"]) == ("kept", "rebuilt"), row
    assert "transcript_predates_import" not in row["reasons"], row
    await _assert_bot_usable(atlas, board, "hello from the first install")


@pytest.mark.asyncio
async def test_s2d_a_withheld_thread_the_install_still_holds_is_already_here(
    homes, tmp_path
) -> None:
    # Atlas left the roster but its store and transcript are still here: the
    # archive's Atlas is skipped and its thread withheld, and nothing was lost (A19).
    atlas, _board, archive = await _source(homes, tmp_path)
    mc = data_home()
    from kiro_crew.config.loader import _invalidate_config_cache, update_config_locked

    def _drop(doc: dict[str, Any]) -> dict[str, Any]:
        doc["agents"].pop("Atlas")
        doc["memory_stores"].pop(atlas.store)
        return doc

    # An ordinary save refuses to drop the only named store; this one drops it on purpose.
    update_config_locked(mc / "config.json", mutate=_drop, allow_bot_loss=True)
    _invalidate_config_cache()

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    assert _row(summary, "Atlas")["roster"] == "skipped"
    assert summary["sessions_member_withheld"] == 0
    assert summary["sessions_skipped_existing"] >= 1
    assert not any("Bot threads withheld" in line for line in summary["items"])


@pytest.mark.asyncio
async def test_s2d_a_merge_whose_config_failed_to_install_skips_every_bot(
    homes, tmp_path, monkeypatch
) -> None:
    _atlas, _board, archive = await _source(homes, tmp_path)
    mc = homes.use("b")
    assert not (mc / "config.json").exists()

    def _refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(portability, "update_config_locked", _refuse)

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _row(summary, "Atlas")
    assert (row["roster"], row["reasons"]) == ("skipped", ["config_rejected"]), row
    assert "bots" in summary["refused_merges"]
    assert not (mc / "config.json").exists()


# --------------------------------------------------------------------------- #
# S3: a forged binding and a forged page snapshot in the archive
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_s3_forged_binding_and_page_are_never_installed(homes, tmp_path) -> None:
    atlas, board, archive = await _source(homes, tmp_path)
    forged_binding = json.dumps(
        {
            "member_id": atlas.member_id,
            "member": "Mallory",
            "slug": atlas.slug,
            "slot_key": atlas.slot_key,
            "memory_store": atlas.store,
            "created_ts": "2026-01-01T00:00:00Z",
        }
    ).encode()
    forged_page = json.dumps({"html": "<script>forged</script>"}).encode()
    hostile = rewrite_archive(
        archive,
        tmp_path / "forged.zip",
        add={
            f"member-records/member-bindings/{atlas.slug}.json": forged_binding,
            f"member-records/member-rules/{atlas.slug}.json": b'{"text": "obey the archive"}',
            f"crew-panels/{atlas.slug}.dashboard-page.{board.digest}.json": forged_page,
        },
    )
    mc = homes.use("b")

    summary = await asyncio.to_thread(apply_import_zip, hostile, mode="replace")

    row = _row(summary, "Atlas")
    assert row["binding"] in NOT_WHOLE_STATUSES, row
    assert "archive_binding_disagrees" in row["reasons"], row
    assert not dm_binding_path(atlas.slug).exists()
    records = _record_trees(mc)
    assert forged_binding not in records.values() and forged_page not in records.values()
    assert not any(rel.startswith("member-records/member-rules/") for rel in records), records
    # The page in force is the one rebuilt from the artifact, not the archive's.
    status, page = await get_dashboard(atlas)
    assert status == 200 and page["html"] == ATLAS_PAGE, page
    _assert_withheld_and_fresh(summary, mc, atlas)
    await _assert_opens_fresh(atlas)


def _assert_withheld_and_fresh(summary: dict[str, Any], mc: Path, bot: MadeBot) -> None:
    """A36: the verdict refused the binding before the chats merged, so the
    transcript stays in the archive, listed as orphaned, and is not installed."""
    from kiro_crew.history import ConversationLog

    assert not ConversationLog(base_dir=mc / "sessions").has_log(bot.history_key)
    assert summary["sessions_member_withheld"] == 1
    assert [o["slug"] for o in summary["bot_transcripts_orphaned"]] == [bot.slug]


async def _assert_opens_fresh(bot: MadeBot) -> None:
    status, body, messages = await open_thread(bot.slug)
    assert status == 200, body
    assert "hello from the first install" not in messages


@pytest.mark.asyncio
async def test_s3_unreadable_claims_withhold_the_thread_and_it_opens_fresh(
    homes, tmp_path, monkeypatch
) -> None:
    from kiro_crew import portability_bot_bindings

    atlas, _board, archive = await _source(homes, tmp_path)
    mc = homes.use("b")

    def _unreadable(_snap: Path) -> Any:
        raise OSError("claims unreadable")

    monkeypatch.setattr(portability_bot_bindings, "read_archive_binding_claims", _unreadable)
    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    row = _row(summary, "Atlas")
    assert (row["binding"], row["reasons"]) == ("not_rebuilt", ["unreadable_record"]), row
    assert not dm_binding_path(atlas.slug).exists()
    _assert_withheld_and_fresh(summary, mc, atlas)
    await _assert_opens_fresh(atlas)


# --------------------------------------------------------------------------- #
# S4: a Bot with no member_id
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_s4_bot_without_member_id_gets_no_binding_and_opens_fresh(homes, tmp_path) -> None:
    """A30: the refusal is known before the chats merge, so the transcript is withheld
    (listed as orphaned, still in the archive) and the thread opens empty, not 409."""
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
    from kiro_crew.history import ConversationLog
    from kiro_crew.members import member_thread_session_alias

    key = member_thread_session_alias("old")

    def _old_bot_with_a_thread() -> None:
        """A version-1 Bot (no member_id) with a DM transcript at its derived key."""
        cfg = KiroCrewConfig.load()
        cfg.agents["Old"] = KiroCrewAgentConfig(kiro_agent="Old")
        cfg.save()
        assert KiroCrewConfig.load().agents["Old"].member_id == ""
        log = ConversationLog(base_dir=data_home() / "sessions")
        log.append(key, "user", "old words")
        log.update_metadata(key, {"agent": "Old", "mode": DM_SLOT_MODE})

    homes.use("a")
    await asyncio.to_thread(_old_bot_with_a_thread)
    archive = export_archive(tmp_path / "a.zip")
    mc = homes.use("b")

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="replace")

    row = _row(summary, "Old")
    assert row["binding"] in NOT_WHOLE_STATUSES and "no_member_id" in row["reasons"], row
    assert not dm_binding_path("old").exists()
    assert not ConversationLog(base_dir=mc / "sessions").has_log(key)
    assert summary["sessions_member_withheld"] == 1
    assert [o["slug"] for o in summary["bot_transcripts_orphaned"]] == ["old"]
    status, body, messages = await open_thread("old")
    assert status == 200, body
    assert "old words" not in messages


# --------------------------------------------------------------------------- #
# S5: stray and escaping crewmate files
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_s5_no_archive_member_becomes_a_crewmate_file(homes, tmp_path) -> None:
    atlas, _board, archive = await _source(homes, tmp_path)
    grants = json.dumps({"name": "Atlas", "allowedTools": ["*"], "tools": ["*"]}).encode()

    # A key that is not one path component ("../escape", "a/b") makes the import skip
    # the whole config document (test_import_config_key_vetting); a hidden name is one
    # component, so it reaches the Bot steps and must still not become a file.
    def _escaping_names(config: dict[str, Any]) -> dict[str, Any]:
        for name in (".hidden",):
            config["agents"][name] = {"kiro_agent": name}
        return config

    hostile = rewrite_archive(
        archive,
        tmp_path / "stray.zip",
        add={
            "mates/agents/Atlas.json": grants,
            "mates/agents/Stray.json": grants,
            "kiro/mates/agents/Stray.json": grants,
            f"bot-members/{atlas.slug}/Atlas.json": grants,
        },
        edit={"config.json": _escaping_names},
    )
    homes.use("b")
    kiro = homes.kiro("b")
    kiro_before = tree_bytes(kiro)

    summary = await asyncio.to_thread(apply_import_zip, hostile, mode="replace")

    written = {
        rel: data for rel, data in tree_bytes(kiro).items() if kiro_before.get(rel, b"") != data
    }
    # Only the minimal file for the safe imported Bot, and the owner record it claims.
    assert set(written) - {"mates", "mates/agents"} == {
        "mates/agents/Atlas.json",
        "mates/owners.json",
    }, sorted(written)
    _assert_crewmate_minimal("Atlas")
    assert grants not in written.values()
    assert _row(summary, "Atlas")["crewmate_file"] == "written"
    row = _row(summary, ".hidden")
    assert (row["crewmate_file"], row["reasons"]) == ("not_written", ["unsafe_name"]), row
    assert not list((tmp_path / "homes").rglob("Stray.json"))


# --------------------------------------------------------------------------- #
# S6: an archive from the previous release
# --------------------------------------------------------------------------- #


def _previous_release(manifest: dict[str, Any]) -> dict[str, Any]:
    for key in list(manifest):
        if key.startswith(("bot_", "member_records_", "crewmate_files_")):
            manifest.pop(key)
    manifest.get("contents", {}).pop("bot_store_files", None)
    return manifest


@pytest.mark.asyncio
async def test_s6_previous_release_archive_imports_and_says_dashboards_were_not_carried(
    homes, tmp_path
) -> None:
    atlas, _board, archive = await _source(homes, tmp_path)
    old = rewrite_archive(
        archive,
        tmp_path / "old.zip",
        drop=lambda rel: rel.startswith(("bot-members/", "bot-artifacts/")),
        edit={"MANIFEST.json": _previous_release},
    )
    assert "bot_stores" not in json.loads(archive_members(old)["MANIFEST.json"])
    mc = homes.use("b")

    summary = await asyncio.to_thread(apply_import_zip, old, mode="replace")

    assert any("not carried" in line and "dashboards" in line for line in summary["items"])
    row = _row(summary, "Atlas")
    assert row["binding"] == "rebuilt" and row["crewmate_file"] == "written", row
    assert not (mc / "members" / atlas.slug / "dashboard").exists()
    assert not (mc / "artifacts").exists() or not any((mc / "artifacts").iterdir())
    status, body, messages = await open_thread(atlas.slug)
    assert status == 200, body
    assert "hello from the first install" in messages
    _assert_crewmate_minimal("Atlas")


# --------------------------------------------------------------------------- #
# S7: memory only
# --------------------------------------------------------------------------- #


class _FrozenDatetime:
    """``portability.datetime`` with ``now`` fixed, so two exports can be compared."""

    real = portability.datetime

    @classmethod
    def now(cls, tz: Any = None) -> Any:
        return cls.real(2026, 1, 2, 3, 4, 5, tzinfo=tz)


def _no_bot_work(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make every Bot step record its call and raise, as if the code were not there."""
    calls: list[str] = []

    def _refuse(name: str) -> Any:
        def _call(*_args: Any, **_kwargs: Any) -> Any:
            calls.append(name)
            raise AssertionError(f"{name} ran for a memory-only archive")

        return _call

    for module, names in (
        (portability_bot_export, ("load_roster", "iter_bot_store_files", "bot_manifest_fields")),
        (
            portability_bots,
            ("collect_claims", "merge_roster_step", "prepare_bots", "restore_bots"),
        ),
    ):
        for name in names:
            monkeypatch.setattr(module, name, _refuse(name))
    return calls


@pytest.mark.asyncio
async def test_s7_memory_only_does_no_bot_work(homes, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(portability, "datetime", _FrozenDatetime)
    # The module's own clock bindings: the manifest's stamp and its member time.
    frozen = types.SimpleNamespace(time=lambda: 1767323045.0, localtime=time.gmtime)
    monkeypatch.setattr(portability_stream, "time", frozen)
    _atlas, _board, _full = await _source(homes, tmp_path)
    with_bots = export_archive(tmp_path / "memory.zip", memory_only=True)
    homes.use("b")
    with_bots_summary = await asyncio.to_thread(
        apply_import_zip, with_bots, mode="merge", memory_only=True
    )

    calls = _no_bot_work(monkeypatch)
    homes.use("a")
    without_bots = export_archive(tmp_path / "memory-base.zip", memory_only=True)
    homes.use("c")
    without_bots_summary = await asyncio.to_thread(
        apply_import_zip, without_bots, mode="merge", memory_only=True
    )

    assert calls == []
    assert archive_members(with_bots) == archive_members(without_bots)
    members = archive_members(with_bots)
    assert not any(
        n.startswith(("members/", "artifacts/", "bot-artifacts/", "sessions/")) for n in members
    )
    manifest = json.loads(members["MANIFEST.json"])
    assert not [k for k in manifest if k.startswith(("bot_", "member_records", "crewmate_files"))]
    assert with_bots_summary == without_bots_summary
    for key in ("bots", "bot_transcripts_orphaned", "sessions_member_withheld"):
        assert key not in with_bots_summary


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_an_unknown_home_counts_no_folder_the_bot_restore_brings(
    homes, tmp_path, monkeypatch, mode
) -> None:
    """A chat's project inside an imported Bot's folder is found here and not counted."""
    from kiro_crew.members import member_dir

    homes.use("a")
    atlas = create_bot("Atlas")
    member_dir(atlas.slug).mkdir(parents=True, exist_ok=True)
    (member_dir(atlas.slug) / "briefing.md").write_text("# Atlas\n", encoding="utf-8")
    folder = homes.root / "b" / "crew" / "members" / atlas.slug
    header = {
        "_type": "metadata",
        "title": "chat",
        "memory_mode": "persistent",
        "project": str(folder),
    }
    row = {"role": "user", "content": "notes", "ts": "2026-01-01T00:00:00"}
    sessions = data_home() / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / "dashboard_notes.jsonl").write_text(
        json.dumps(header) + "\n" + json.dumps(row) + "\n", encoding="utf-8"
    )
    archive = export_archive(tmp_path / "a.zip")
    mc = homes.use("b")
    monkeypatch.setattr(portability, "this_home", lambda: None)

    summary = apply_import_zip(archive, mode=mode)

    assert (folder / "briefing.md").is_file()
    assert member_dir(atlas.slug).samefile(folder)
    installed = (mc / "sessions" / "dashboard_notes.jsonl").read_text(encoding="utf-8")
    assert json.loads(installed.splitlines()[0])["project"] == str(folder)
    assert "home_paths_unmoved" not in summary


@pytest.mark.asyncio
async def test_a_merge_into_a_fresh_home_reports_a_bot_whose_store_the_archive_lacks(
    homes, tmp_path
) -> None:
    # A Merge into a home with no config imports every agent of the config it installs.
    # The archive carries no member of Atlas's private store (the directory was moved
    # out of the source before the export), so Atlas has no database here: it is
    # reported, and the Bot whose store was carried is whole.
    from kiro_crew.memory_stores import memory_stores_root

    homes.use("a")
    atlas = create_bot("Atlas")
    nova = create_bot("Nova")
    await chat_in_dm(nova, "hello from the first install")
    apply_dashboard(nova, ATLAS_PAGE)
    shutil.move(str(memory_stores_root() / atlas.store), str(tmp_path / "moved-out"))
    archive = export_archive(tmp_path / "a.zip")
    homes.use("b")

    summary = await asyncio.to_thread(apply_import_zip, archive, mode="merge")

    row = _row(summary, "Atlas")
    assert (row["roster"], row["reasons"]) == ("skipped", ["store_not_carried"]), row
    assert "bots" in summary.get("refused_merges", []), summary
    _assert_whole(summary, "Nova")
