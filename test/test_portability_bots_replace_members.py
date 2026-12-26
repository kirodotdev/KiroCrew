"""An instance Replace never installs an archive's ``members/`` tree.

``portability_bots.INSTANCE_REPLACE_COMPONENTS`` leaves the ``members`` component out of
``_do_replace``, as it leaves out ``artifacts`` and ``uploads``: every file already in
a Bot folder here stays byte-for-byte, and a Bot's folder files arrive only from
``bot-members/<slug>/``, add-only, through the checked Bot stores (Atlas's folder
gains its dashboard). No export writes a ``members/`` tree, so the archive
here is hand-built: a real export with ``members/`` members added to it.

``bot-members/<slug>/`` is named by slug alone, so it goes only to the Bot the
archive's own config names there. A Replace whose archive config is refused keeps this
install's config and its Bots, and installs no archive Bot's stores into them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from portability_bot_helpers import (
    Homes,
    apply_dashboard,
    archive_members,
    create_bot,
    export_archive,
    install_fixture_catalog,
    rewrite_archive,
    tree_bytes,
)

from kiro_crew.config.paths import data_home
from kiro_crew.portability import apply_import_zip

ATLAS_PAGE = '<p data-dashboard-field="goal">atlas</p>'


@pytest.fixture
def homes(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Homes:
    install_fixture_catalog(tmp_path / "catalog", _floor_monkeypatch)
    return Homes(tmp_path / "homes", _floor_monkeypatch)


@pytest.mark.parametrize("include_settings", [False, True], ids=["kept", "picked"])
def test_a_replace_never_installs_an_archives_members_tree(
    homes: Homes, tmp_path: Path, include_settings: bool
) -> None:
    # Home b has Zed, so it has a config.json. With the settings kept, the roster step
    # adds Atlas beside Zed. With the settings picked, the archive's config takes the
    # place of this one. Zed's folder stays byte for byte in both.
    homes.use("a")
    atlas = create_bot("Atlas")
    apply_dashboard(atlas, ATLAS_PAGE)
    archive = export_archive(tmp_path / "a.zip")
    assert not any(name.startswith("members/") for name in archive_members(archive))

    homes.use("b")
    zed = create_bot("Zed")
    mc = data_home()
    zed_folder = mc / "members" / zed.slug
    zed_folder.mkdir(parents=True, exist_ok=True)
    (zed_folder / "briefing.md").write_text("Zed's own\n", encoding="utf-8")
    # Live files of a Bot the archive names, left by an earlier Bot of that slug.
    atlas_folder = mc / "members" / atlas.slug
    atlas_folder.mkdir(parents=True, exist_ok=True)
    (atlas_folder / "activity.jsonl").write_text('{"kind": "here"}\n', encoding="utf-8")
    (atlas_folder / "welcome_owed.json").write_text('{"owed": true}\n', encoding="utf-8")
    before = tree_bytes(mc / "members")

    crafted = rewrite_archive(
        archive,
        tmp_path / "crafted.zip",
        add={
            f"members/{atlas.slug}/briefing.md": b"from a members tree\n",
            f"members/{atlas.slug}/activity.jsonl": b'{"kind": "forged"}\n',
            f"members/{atlas.slug}/welcome_owed.json": b'{"owed": false}\n',
            f"members/{zed.slug}/briefing.md": b"forged for Zed\n",
        },
    )
    summary = apply_import_zip(crafted, mode="replace", include_settings=include_settings)

    kept = "config.json" in summary.get("settings_kept", [])
    assert kept is not include_settings, summary
    after = tree_bytes(mc / "members")
    zed_before = {k: v for k, v in before.items() if k.startswith(f"{zed.slug}/")}
    assert {k: v for k, v in after.items() if k.startswith(f"{zed.slug}/")} == zed_before
    assert (zed_folder / "briefing.md").read_text(encoding="utf-8") == "Zed's own\n"
    for live in ("activity.jsonl", "welcome_owed.json"):
        assert after[f"{atlas.slug}/{live}"] == before[f"{atlas.slug}/{live}"], live
    assert not (atlas_folder / "briefing.md").exists()
    # Atlas's dashboard came from bot-members/, through the Bot stores.
    assert (atlas_folder / "dashboard" / "instance.json").is_file()
    [row] = [r for r in summary["bots"] if r["bot"] == "Atlas"]
    assert row["dashboard"] == "restored", row


def _refused_config(config: dict[str, Any]) -> dict[str, Any]:
    """The archive's config with a key the import's vetting refuses the document for."""
    config["agents"]["../escape"] = {}
    return config


def test_a_replace_that_keeps_this_installs_config_installs_no_archive_store(
    homes: Homes, tmp_path: Path
) -> None:
    # Both installs have a Bot named Atlas, so both use one slug. The archive's config
    # is refused: this install keeps its own config and its own Atlas, and the folder
    # the archive holds at that slug was carried for the archive's Atlas.
    mc = homes.use("a")
    theirs = create_bot("Atlas")
    board = apply_dashboard(theirs, ATLAS_PAGE)
    (mc / "members" / theirs.slug / "briefing.md").write_text("theirs\n", encoding="utf-8")
    archive = export_archive(tmp_path / "a.zip")
    carried = archive_members(archive)
    assert f"bot-members/{theirs.slug}/briefing.md" in carried
    assert f"bot-members/{theirs.slug}/dashboard/instance.json" in carried
    refused = rewrite_archive(
        archive, tmp_path / "refused.zip", edit={"config.json": _refused_config}
    )

    mc = homes.use("b")
    mine = create_bot("Atlas")
    assert mine.slug == theirs.slug

    summary = apply_import_zip(refused, mode="replace")

    assert "config" in summary["refused_merges"], summary
    folder = mc / "members" / mine.slug
    assert not (folder / "briefing.md").exists()
    assert not (folder / "dashboard").exists()
    assert not (mc / "artifacts" / board.package).exists()
    [row] = [r for r in summary["bots"] if r["bot"] == "Atlas"]
    # The Replace also replaced this install's memory stores with the archive's, so
    # this install's Atlas has no database of its own here: it is reported at the
    # roster, and no store step runs for it.
    assert (row["roster"], row["reasons"]) == ("skipped", ["store_not_carried"]), row
    assert (row["dashboard"], row["briefing"]) == ("none", "none"), row
    assert "bots" in summary["refused_merges"], summary


def _v1_atlas() -> Path:
    """This install's Atlas as a version-1 Bot: no ``member_id`` and no store of its own."""
    from kiro_crew.config.loader import _invalidate_config_cache

    mc = data_home()
    mc.mkdir(parents=True, exist_ok=True)
    (mc / "config.json").write_text(
        json.dumps({"agents": {"Atlas": {"kiro_agent": "Atlas", "workspace": "default"}}}),
        encoding="utf-8",
    )
    _invalidate_config_cache()
    return mc


def test_a_replace_that_keeps_a_version_1_bot_installs_no_archive_store(
    homes: Homes, tmp_path: Path
) -> None:
    # The same refused Replace, where this install's Atlas is a version-1 Bot. It has no
    # database to check, so it is an imported Bot and the store step is what answers:
    # the folder the archive holds at its slug was carried for the archive's Atlas.
    from kiro_crew.members import slug_for_name

    mc = homes.use("a")
    theirs = create_bot("Atlas")
    board = apply_dashboard(theirs, ATLAS_PAGE)
    (mc / "members" / theirs.slug / "briefing.md").write_text("theirs\n", encoding="utf-8")
    archive = export_archive(tmp_path / "a.zip")
    carried = archive_members(archive)
    assert f"bot-members/{theirs.slug}/briefing.md" in carried
    assert f"bot-members/{theirs.slug}/dashboard/instance.json" in carried
    refused = rewrite_archive(
        archive, tmp_path / "refused.zip", edit={"config.json": _refused_config}
    )

    homes.use("b")
    mc = _v1_atlas()
    assert slug_for_name("Atlas") == theirs.slug

    summary = apply_import_zip(refused, mode="replace")

    assert "config" in summary["refused_merges"], summary
    folder = mc / "members" / theirs.slug
    assert not (folder / "briefing.md").exists()
    assert not (folder / "dashboard").exists()
    assert not (mc / "artifacts" / board.package).exists()
    [row] = [r for r in summary["bots"] if r["bot"] == "Atlas"]
    assert row["roster"] == "imported", row
    assert (row["dashboard"], row["briefing"]) == ("not_restored", "not_restored"), row
    reasons = row["part_reasons"]
    assert reasons["dashboard"] == "carried_for_other_bot", row
    assert reasons["briefing"] == "carried_for_other_bot", row
    assert "bots" in summary["refused_merges"], summary
