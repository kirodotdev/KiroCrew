"""A Bot the source ran behind a linked settings file (``bot_declarations_not_carried``).

The export lists the Bots whose declaration its archived settings do not carry. These
tests pin what the import does with that list: a roster row for a listed name this
install does not hold, the summary's list and its line, and a listed Bot that is given
nothing of the archive's folder. The recording fakes, the ``dest`` home and the helpers
are those of ``test_portability_bots``. The two data homes are those of
``test_portability_bots_config``.
"""

from __future__ import annotations

import json
from pathlib import Path

import test_portability_bots
import test_portability_bots_config
from test_portability_bots import Units, _bot, _config, _manifest, _replace, _summary_for

from kiro_crew import portability, portability_bots

#: The fixtures those tests use, registered here under the same names.
dest = test_portability_bots.dest
fake_replace = test_portability_bots.fake_replace
homes = test_portability_bots_config.homes


# -- a Bot the source ran behind a linked settings file (bot_declarations_not_carried) --

#: The manifest key that names the Bots whose declaration the archived settings do not carry.
_LEFT_OUT = "bot_declarations_not_carried"
_NOTICE = "bots ({} declared in a linked settings file at the source were not carried)"
_BOARD = '<p data-dashboard-field="goal">atlas</p>'


def test_destination_bots_are_the_declared_identities_of_the_document(tmp_path):
    from kiro_crew import portability_bot_types

    doc = {
        "agents": {
            "Old": {"memory_store": "work"},
            "Atlas": {"member_id": "atlas", "memory_store": "atlas-mem"},
            "default": {},
            "Odd": {"member_id": 7},
            "Flat": "not an object",
        }
    }

    declared = portability_bot_types.declared_identities(doc)

    assert declared == {"Old": ("", "work"), "Atlas": ("atlas", "atlas-mem")}
    assert portability_bots.destination_bots(tmp_path, doc) == declared


class TestDeclarationsNotCarried:
    """What the import says and does for the names an export lists as left out."""

    @staticmethod
    def _import(tmp_path, listed, *installed: str) -> dict:
        return _replace(
            tmp_path,
            {
                "MANIFEST.json": _manifest(**{_LEFT_OUT: listed}),
                "config.json": _config(*installed),
            },
        )

    def test_a_listed_bot_this_install_does_not_hold_gets_a_row(
        self, tmp_path, dest, monkeypatch, fake_replace
    ):
        Units(monkeypatch, [_bot("Atlas")])

        summary = self._import(tmp_path, ["Nova"], "Atlas")

        rows = {row["bot"]: row for row in summary["bots"]}
        nova = rows["Nova"]
        assert (nova["roster"], nova["part_reasons"]["roster"]) == ("skipped", "not_carried"), nova
        assert (nova["slug"], nova["in_roster"]) == ("", False), nova
        line = "bot Nova (not whole: roster skipped: not_carried)"
        assert line in summary["items"] and line in summary["report_items"]
        assert "bots" in summary["refused_merges"]

    def test_a_listed_name_this_install_holds_and_did_not_import_adds_no_row(
        self, tmp_path, dest, monkeypatch, fake_replace
    ):
        # Control. The installed config has a Nova that the import did not bring in:
        # whether it is the listed Bot cannot be told by a name, so it keeps what it has.
        Units(monkeypatch, [_bot("Atlas")])

        summary = self._import(tmp_path, ["Nova"], "Atlas", "Nova")

        assert [row["bot"] for row in summary["bots"]] == ["Atlas"]

    def test_a_reserved_name_or_an_entry_that_is_no_text_adds_no_row(
        self, tmp_path, dest, monkeypatch, fake_replace
    ):
        # Control. The list is archive-authored: it is read as names only.
        Units(monkeypatch, [_bot("Atlas")])

        summary = self._import(tmp_path, ["default", 7, None, ["Nova"]], "Atlas")

        assert [row["bot"] for row in summary["bots"]] == ["Atlas"]
        assert _LEFT_OUT not in summary

    def test_the_more_count_adds_one_line_and_the_summary_key(self):
        summary = _summary_for([_bot("Atlas")], [], bot_stores=1, **{f"{_LEFT_OUT}_more": 3})

        assert summary[f"{_LEFT_OUT}_more"] == 3
        line = "bots (3 more were declared in a linked settings file and not carried)"
        assert line in summary["items"] and line in summary["report_items"]

    def test_the_notice_names_the_listed_bots_and_alone_makes_no_import_partial(self):
        listed = ["Nova", "default", "Atlas", 7]

        summary = _summary_for([_bot("Atlas")], [], bot_stores=1, **{_LEFT_OUT: listed})

        assert summary[_LEFT_OUT] == ["Atlas", "Nova"]
        assert _NOTICE.format(2) in summary["items"]
        assert _NOTICE.format(2) in summary["report_items"]
        assert "refused_merges" not in summary

    def test_a_list_of_reserved_names_only_writes_no_notice(self):
        # Control: nothing is said for a list that names no Bot.
        summary = _summary_for([_bot("Atlas")], [], bot_stores=1, **{_LEFT_OUT: ["default"]})

        assert _LEFT_OUT not in summary
        assert not [line for line in summary["items"] if "linked settings file" in line]

    def test_the_notice_counts_every_listed_name_past_the_row_cap(self, monkeypatch):
        monkeypatch.setattr(portability_bots, "MAX_BOT_ROWS", 2)

        summary = _summary_for(
            [_bot("Atlas")], [], bot_stores=1, **{_LEFT_OUT: ["Cy", "Bea", "Atlas"]}
        )

        assert summary[_LEFT_OUT] == ["Atlas", "Bea"]
        assert _NOTICE.format(3) in summary["items"]


def _listed(archive: Path, *names: object) -> Path:
    """*archive* with *names* in its manifest's list of Bots a linked settings file declared."""
    from portability_bot_helpers import rewrite_archive

    def edit(manifest: dict) -> dict:
        manifest[_LEFT_OUT] = list(names)
        return manifest

    target = archive.with_name(f"listed-{archive.name}")
    return rewrite_archive(archive, target, edit={"MANIFEST.json": edit})


def _stores(summary: dict, name: str) -> tuple[tuple[str, str], tuple[str, str]]:
    """Bot *name*'s dashboard and briefing parts in the summary, each ``(status, reason)``."""
    [row] = [r for r in summary["bots"] if r["bot"] == name]
    reasons = row["part_reasons"]
    return (row["dashboard"], reasons["dashboard"]), (row["briefing"], reasons["briefing"])


def test_a_listed_bot_new_here_has_its_absent_stores_judged_not_carried(homes, tmp_path):
    from portability_bot_helpers import archive_members, create_bot, export_archive

    homes.use("a")
    create_bot("Atlas")
    archive = export_archive(tmp_path / "a.zip")
    held = sorted(name for name in archive_members(archive) if name.startswith("bot-members/"))
    assert held == [], held
    homes.use("b")

    summary = portability.apply_import_zip(_listed(archive, "Atlas"), mode="replace")

    # The archive's settings do not declare the Bot the source ran under this name, so a
    # store the archive lacks is not known to be one that Bot never had.
    assert _stores(summary, "Atlas") == (("not_restored", "not_carried"),) * 2
    assert "bots" in summary["refused_merges"]


def test_a_listed_bot_new_here_is_not_given_the_archives_folder(homes, tmp_path):
    from portability_bot_helpers import apply_dashboard, archive_members, create_bot, export_archive

    mc = homes.use("a")
    atlas = create_bot("Atlas")
    board = apply_dashboard(atlas, _BOARD)
    (mc / "members" / atlas.slug / "briefing.md").write_text("theirs\n", encoding="utf-8")
    archive = export_archive(tmp_path / "a.zip")
    carried = archive_members(archive)
    assert f"bot-members/{atlas.slug}/briefing.md" in carried
    assert f"bot-members/{atlas.slug}/dashboard/instance.json" in carried
    mc = homes.use("b")

    summary = portability.apply_import_zip(_listed(archive, "Atlas"), mode="replace")

    # The archive's own config declares this Atlas, so its slug is a carried one. The
    # list says the folder at that slug was carried for the Bot the source ran.
    assert _stores(summary, "Atlas") == (("not_restored", "carried_for_other_bot"),) * 2
    folder = mc / "members" / atlas.slug
    assert not (folder / "briefing.md").exists() and not (folder / "dashboard").exists()
    assert not (mc / "artifacts" / board.package).exists()
    assert "bots" in summary["refused_merges"]
    assert summary[_LEFT_OUT] == ["Atlas"]
    assert _NOTICE.format(1) in summary["report_items"]


def _self_restore_of_a_listed_bot(homes, tmp_path) -> dict:
    """The summary of a Replace onto the install that made the archive, its one Bot listed."""
    from portability_bot_helpers import create_bot, export_archive

    homes.use("a")
    create_bot("Atlas")
    archive = export_archive(tmp_path / "a.zip")
    return portability.apply_import_zip(_listed(archive, "Atlas"), mode="replace")


def test_a_listed_bot_that_was_here_keeps_an_absent_store_as_none(homes, tmp_path):
    # Control. This install's own Bot is not marked for a part it never had.
    summary = _self_restore_of_a_listed_bot(homes, tmp_path)

    assert _stores(summary, "Atlas") == (("none", ""),) * 2
    assert "bots" not in summary.get("refused_merges", [])


def test_the_notice_is_written_for_a_listed_bot_that_was_here_and_the_import_stays_whole(
    homes, tmp_path
):
    summary = _self_restore_of_a_listed_bot(homes, tmp_path)

    assert summary[_LEFT_OUT] == ["Atlas"]
    assert _NOTICE.format(1) in summary["items"]
    assert _NOTICE.format(1) in summary["report_items"]
    assert "bots" not in summary.get("refused_merges", [])


def _atlas_on_work(homes, home: str):
    """Home *home* with the version-1 Bot Atlas on store ``work``: its data home and the Bot."""
    from portability_bot_helpers import MadeBot

    from kiro_crew.config.loader import _invalidate_config_cache

    mc = homes.use(home)
    mc.mkdir(parents=True, exist_ok=True)
    entry = {"kiro_agent": "Atlas", "workspace": "default", "memory_store": "work"}
    doc = {"agents": {"Atlas": entry}, "memory_stores": {"work": {}}}
    (mc / "config.json").write_text(json.dumps(doc), encoding="utf-8")
    _invalidate_config_cache()
    return mc, MadeBot(name="Atlas", slug="atlas", member_id="", store="work", workspace="default")


def _listed_atlas_on_work(homes, tmp_path) -> Path:
    """Home ``a`` exported: Atlas on ``work`` with a dashboard and a briefing, and listed."""
    from portability_bot_helpers import apply_dashboard, archive_members, export_archive

    mc, atlas = _atlas_on_work(homes, "a")
    apply_dashboard(atlas, _BOARD)
    (mc / "members" / "atlas" / "briefing.md").write_text("theirs\n", encoding="utf-8")
    archive = export_archive(tmp_path / "a.zip")
    carried = archive_members(archive)
    assert "bot-members/atlas/briefing.md" in carried
    assert "bot-members/atlas/dashboard/instance.json" in carried
    assert json.loads(carried["config.json"])["agents"]["Atlas"]["memory_store"] == "work"
    return _listed(archive, "Atlas")


def test_a_listed_bot_that_was_here_is_not_given_the_archives_folder(homes, tmp_path, monkeypatch):
    from portability_bot_helpers import tree_bytes

    listed = _listed_atlas_on_work(homes, tmp_path)
    mc, _mine = _atlas_on_work(homes, "b")
    prepared: list[portability_bots.PreparedBots] = []
    real = portability_bots.prepare_bots

    def spy(*args, **kwargs):
        prepared.append(real(*args, **kwargs))
        return prepared[-1]

    monkeypatch.setattr(portability_bots, "prepare_bots", spy)

    summary = portability.apply_import_zip(listed, mode="replace")

    # This install had Atlas with the identity the archive's settings declare. The
    # folder at its slug was carried for the Bot the source ran, so it is withheld here too.
    assert [bots.owned_names for bots in prepared] == [frozenset({"Atlas"})]
    assert _stores(summary, "Atlas") == (("not_restored", "carried_for_other_bot"),) * 2
    assert tree_bytes(mc / "members" / "atlas") == {}
    assert "bots" in summary["refused_merges"]
    assert summary[_LEFT_OUT] == ["Atlas"]
    assert _NOTICE.format(1) in summary["report_items"]


def test_a_listed_bot_that_was_here_keeps_its_own_dashboard_and_is_given_no_briefing(
    homes, tmp_path
):
    from portability_bot_helpers import apply_dashboard, tree_bytes

    listed = _listed_atlas_on_work(homes, tmp_path)
    mc, mine = _atlas_on_work(homes, "b")
    apply_dashboard(mine, '<p data-dashboard-field="goal">mine</p>')
    folder = mc / "members" / "atlas"
    before = tree_bytes(folder)
    assert before and "briefing.md" not in before
    packages = sorted(entry.name for entry in (mc / "artifacts").iterdir())

    summary = portability.apply_import_zip(listed, mode="replace")

    dashboard, briefing = _stores(summary, "Atlas")
    # The briefing first: it is the part the archive would add to this Bot's folder.
    assert briefing == ("not_restored", "carried_for_other_bot")
    assert dashboard == ("kept", "")
    assert tree_bytes(folder) == before
    assert sorted(entry.name for entry in (mc / "artifacts").iterdir()) == packages
    assert "bots" in summary["refused_merges"]
