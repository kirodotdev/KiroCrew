"""The config documents the instance import's Bot steps read, merge and write.

The same destination home as ``test_portability_bots`` (its ``dest`` fixture is reused),
and two real data homes for the cases that need a whole export. The Bot steps never let
the loader's write-back change ``config.json``. The destination's and the archive's Bots
are read with ``config.local.json`` merged over ``config.json``. A Merge installs no
config its second vetting refuses. A new Bot that shares the slug of a Bot already here
is judged by its own name.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import test_portability_bots

from conftest import requires_symlinks
from kiro_crew import portability, portability_bots

#: The destination home those tests use, registered here under the same name.
dest = test_portability_bots.dest


# -- the Bot steps never let the loader's write-back change config.json (C1) --------


@pytest.fixture
def homes(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    from portability_bot_helpers import Homes, install_fixture_catalog

    install_fixture_catalog(tmp_path / "catalog", _floor_monkeypatch)
    return Homes(tmp_path / "homes", _floor_monkeypatch)


#: The keys the loader's write-back adds to a config.json that predates them.
_WRITE_BACK_KEYS = ("agent", "default_agent")


def _unmigrate(doc: dict) -> dict:
    """*doc* as an older release left it: no ``meta`` and none of the write-back's keys."""
    return {k: v for k, v in doc.items() if k not in ("meta", *_WRITE_BACK_KEYS)}


def _unmigrated_destination(homes, name: str = "b") -> dict:
    """Home *name* with its own Bot Atlas and an unmigrated ``config.json``; that document."""
    from portability_bot_helpers import create_bot

    from kiro_crew.config.loader import _invalidate_config_cache
    from kiro_crew.config.paths import config_dir

    homes.use(name)
    create_bot("Atlas")
    path = config_dir() / "config.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    original = {"dashboard": {"language": "de"}, "agents": {"Atlas": doc["agents"]["Atlas"]}}
    for key in ("memory_stores", "workspaces"):
        if key in doc:
            original[key] = doc[key]
    path.write_text(json.dumps(original), encoding="utf-8")
    _invalidate_config_cache()
    return original


def _nova_archive(homes, tmp_path: Path) -> Path:
    from portability_bot_helpers import create_bot, export_archive

    homes.use("a")
    create_bot("Nova")
    return export_archive(tmp_path / "a.zip")


def test_a_merge_adding_a_bot_writes_only_its_entries_into_an_unmigrated_config(homes, tmp_path):
    from kiro_crew.config.paths import config_dir

    archive = _nova_archive(homes, tmp_path)
    original = _unmigrated_destination(homes)
    path = config_dir() / "config.json"

    summary = portability.apply_import_zip(archive, mode="merge")

    assert [(r["bot"], r["roster"]) for r in summary["bots"]] == [("Nova", "added")]
    after = json.loads(path.read_text(encoding="utf-8"))
    assert set(after.pop("meta")) == {"lastTouchedVersion", "lastTouchedAt"}
    for key in _WRITE_BACK_KEYS:
        assert key not in after, key
    sections = ("agents", "memory_stores", "workspaces")
    assert {k: v for k, v in after.items() if k not in sections} == {
        k: v for k, v in original.items() if k not in sections
    }
    assert set(after["agents"]) - set(original["agents"]) == {"Nova"}
    nova = after["agents"]["Nova"]
    for key, own in (("memory_stores", nova["memory_store"]), ("workspaces", nova["workspace"])):
        assert set(after[key]) - set(original[key]) == {own}, key
    for key in sections:
        assert {k: v for k, v in after[key].items() if k in original[key]} == original[key]


@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_no_bot_step_lets_the_write_back_change_config_json(homes, tmp_path, monkeypatch, mode):
    import inspect

    from portability_bot_helpers import rewrite_archive

    from kiro_crew.config import loader as config_loader
    from kiro_crew.config import loader_pipeline
    from kiro_crew.config.paths import config_dir

    archive = _nova_archive(homes, tmp_path)
    if mode == "merge":
        _unmigrated_destination(homes)
    else:
        archive = rewrite_archive(archive, tmp_path / "b.zip", edit={"config.json": _unmigrate})
        homes.use("c")
    path = config_dir() / "config.json"
    real = loader_pipeline.persist_write_back
    calls: list[dict] = []

    def recording(cfg, doc):
        before = path.read_bytes() if path.exists() else b""
        in_lock = any(f.function == "update_config_locked" for f in inspect.stack())
        real(cfg, doc)
        after = path.read_bytes() if path.exists() else b""
        calls.append({"in_lock": in_lock, "changed": after != before})

    # Through the facade, which routes the patch to the binding the loader reads.
    monkeypatch.setattr(config_loader, "persist_write_back", recording)
    assert loader_pipeline.persist_write_back is recording

    summary = portability.apply_import_zip(archive, mode=mode)

    assert [r["bot"] for r in summary["bots"] if r["bot"] == "Nova"] == ["Nova"]
    assert not [call for call in calls if call["changed"]], calls


# Main's `starters: list[str]` agent field: a Merge must take a list of text and still
# reject anything else.
@pytest.mark.parametrize(
    ("kind", "value", "ok"),
    [
        (list[str], ["hi", "there"], True),
        (list[str], [], True),
        (list[str], ["hi", 3], False),
        (list[str], "hi", False),
        (list[int], [1], False),
        (dict[str, str], {}, False),
        (str, "hi", True),
    ],
)
def test_the_merge_type_check_takes_only_a_list_of_text_as_a_list(kind, value, ok):
    from kiro_crew import portability_bot_roster

    assert portability_bot_roster._field_value_ok(kind, value) is ok


def test_a_merged_entry_keeps_its_starters_and_rejects_a_bad_one():
    from kiro_crew import portability_bot_roster

    base = {"kiro_agent": "Nova", "member_id": "nova", "memory_store": "nova", "workspace": "nova"}
    good = portability_bot_roster.merged_entry("Nova", {**base, "starters": ["hi", "hi", " "]})
    assert good is not None
    # Kept as a save keeps them: the repeat and the blank one are left out.
    assert good["starters"] == ["hi"]
    # The same entry differing only in `starters` is rejected for that field alone.
    assert portability_bot_roster.merged_entry("Nova", {**base, "starters": ["hi", 3]}) is None
    assert portability_bot_roster.merged_entry("Nova", dict(base)) is not None


@pytest.mark.parametrize("linked", [False, pytest.param(True, marks=requires_symlinks)])
def test_destination_bots_lists_a_bot_only_the_overlay_names(tmp_path, linked):
    mc = tmp_path / "home"
    mc.mkdir()
    atlas = {"member_id": "atlas", "memory_store": "atlas-store"}
    (mc / "config.json").write_text(json.dumps({"agents": {"Atlas": atlas}}))
    overlay = {"agents": {"Nova": {"member_id": "nova", "memory_store": "nova-store"}}}
    target = tmp_path / "elsewhere.json" if linked else mc / "config.local.json"
    target.write_text(json.dumps(overlay))
    if linked:
        (mc / "config.local.json").symlink_to(target)

    assert portability_bots.destination_bots(mc) == {
        "Atlas": ("atlas", "atlas-store"),
        "Nova": ("nova", "nova-store"),
    }


_ATLAS = {"member_id": "atlas", "memory_store": "atlas"}
_ARCHIVE = {"agents": {"Atlas": _ATLAS, "Zed": {"member_id": "zed", "memory_store": "zed"}}}


@pytest.mark.parametrize(
    ("overlay", "agents"),
    [
        ({"agents": {"Nova": {}}}, {**_ARCHIVE["agents"], "Nova": {}}),
        (
            {"agents": {"Atlas": {"member_id": "atlas-7"}}},
            {**_ARCHIVE["agents"], "Atlas": {"member_id": "atlas-7", "memory_store": "atlas"}},
        ),
        ({"agents": []}, []),
    ],
)
def test_the_archives_effective_config_is_its_overlay_merged_over_its_config(overlay, agents):
    vetted = {"config.json": _ARCHIVE, "config.local.json": overlay}
    before = copy.deepcopy(vetted)

    assert portability_bots.archive_effective_config(vetted)["agents"] == agents
    assert vetted == before


def test_the_archives_effective_config_with_one_document_is_that_document():
    effective = portability_bots.archive_effective_config
    assert effective({"config.json": _ARCHIVE}) is _ARCHIVE
    assert effective({"config.local.json": {"agents": {"Nova": {}}}}) == {"agents": {"Nova": {}}}
    assert effective({}) is None


def test_the_archive_roster_needs_the_archives_own_config_json(tmp_path):
    roster = portability_bots._archive_roster
    both = {"Atlas": ("atlas", "atlas"), "Zed": ("zed", "zed")}
    assert roster({"config.json": _ARCHIVE}) == both
    # The overlay is merged over it, as the source ran it; an entry with no identity
    # and the reserved name are not Bots.
    overlay = {"agents": {"Atlas": {"member_id": "atlas-7"}, "Nova": {}, "Odd": 7, "default": {}}}
    assert roster({"config.json": _ARCHIVE, "config.local.json": overlay}) == {
        "Atlas": ("atlas-7", "atlas"),
        "Zed": ("zed", "zed"),
        "Nova": ("", "default"),
    }
    # An overlay alone does not say which Bot its source ran under a name, and an
    # archive whose config.json was refused carries none: neither names a Bot.
    assert roster({"config.local.json": overlay}) == {}
    assert roster({}) == {}
    before_import, snap = portability_bots.before_import, tmp_path / "snap"
    assert before_import(snap, tmp_path, {"config.json": _ARCHIVE}).archive_roster == both
    assert before_import(snap, tmp_path, {}).archive_roster == {}
    # A PreImport made by hand read no roster, so nothing is checked against one.
    assert portability_bots.PreImport().archive_roster is None
    assert portability_bots.PreparedBots().carried_slugs is None


@pytest.mark.parametrize(
    ("vetted", "kept", "skipped"),
    [
        ({"config.json": _ARCHIVE, "config.local.json": {"agents": []}}, True, ["Atlas", "Zed"]),
        ({"config.json": _ARCHIVE, "config.local.json": {"agents": None}}, True, ["Atlas", "Zed"]),
        ({"config.json": _ARCHIVE, "config.local.json": {"agents": []}}, False, ["Atlas", "Zed"]),
        ({"config.local.json": {"agents": {"Nova": {}}}}, False, ["Nova"]),
    ],
)
def test_a_merge_skips_the_archive_bots_it_neither_adds_nor_installs(
    tmp_path, vetted, kept, skipped
):
    summary = {"settings_kept": ["config.json"] * kept}

    step = portability_bots.merge_roster_step(
        tmp_path, vetted, summary, stores_added=(), config_installed=False
    )

    assert step.names == []
    assert [(o.bot, o.reason) for o in step.skipped] == [(n, "config_rejected") for n in skipped]


def test_a_home_with_only_the_overlay_is_not_fresh_and_has_its_bots(tmp_path):
    snap, mc = tmp_path / "snap", tmp_path / "home"
    mc.mkdir()
    assert portability_bots.before_import(snap, mc, {}).had_config is False
    overlay = {"agents": {"Nova": {"member_id": "nova", "memory_store": "nova"}}}
    (mc / "config.local.json").write_text(json.dumps(overlay))

    pre = portability_bots.before_import(snap, mc, {})

    assert pre.had_config is True
    assert pre.destination == {"Nova": ("nova", "nova")}
    assert portability_bots.PreparedBots(pre=pre).fresh_home is False


_NOVA = {
    "agents": {"Nova": {"member_id": "nova", "memory_store": "nova", "workspace": "nova"}},
    "memory_stores": {"nova": {}},
    "workspaces": {"nova": "n"},
}


@pytest.mark.parametrize(
    ("config", "overlay", "installed"),
    [
        (_ARCHIVE, {"gateway": {"port": 9}, "agents": {"Atlas": {"model": "m"}}}, _ARCHIVE),
        (_ARCHIVE, {"agents": []}, _ARCHIVE),
        (
            _ARCHIVE,
            {"agents": {"Atlas": {"member_id": "atlas-7"}}},
            {"agents": {**_ARCHIVE["agents"], "Atlas": {**_ATLAS, "member_id": "atlas-7"}}},
        ),
        ({"agents": [], "gateway": {"port": 1}}, _NOVA, {**_NOVA, "gateway": {"port": 1}}),
    ],
)
def test_the_config_a_merge_installs_takes_only_new_bots_from_the_overlay(
    config, overlay, installed
):
    vetted = {"config.json": config, "config.local.json": overlay}
    before = copy.deepcopy(vetted)

    document = portability_bots.archive_config_to_install(vetted)

    assert document == installed
    assert vetted == before
    assert portability.config_document_refusal(document) is None
    assert portability_bots.archive_config_to_install({"config.local.json": overlay}) is None


def test_a_merge_installs_no_config_its_second_vetting_refuses(dest, monkeypatch):
    vetted = {"config.json": _ARCHIVE, "config.local.json": {"agents": {"Nova": {}}}}

    def refuse(doc):
        return "nova" if "Nova" in doc["agents"] else None

    monkeypatch.setattr(portability, "config_document_refusal", refuse)
    summary: dict = {"items": []}

    assert portability._merge_settings(dest, vetted, summary, None) is False

    assert not (dest / "config.json").exists()
    assert summary["items"][0] == "config (skipped: the archive's config.json is unsafe: nova)"
    assert summary["refused_merges"] == ["config"]


def test_bots_a_merge_installs_keep_their_rows_when_the_config_is_unread(tmp_path, monkeypatch):
    before_import, snap = portability_bots.before_import, tmp_path / "snap"
    vetted = {"config.json": _ARCHIVE, "config.local.json": {"agents": []}}
    pre = before_import(snap, tmp_path, vetted)
    monkeypatch.setattr(portability_bots, "_installed_config", lambda: 1 / 0)

    prepared = portability_bots.prepare_bots(tmp_path, portability_bots.RosterStep(), pre)

    assert [(o.bot, o.reason) for o in prepared.outcomes] == [
        ("Atlas", "unreadable_record"),
        ("Zed", "unreadable_record"),
    ]
    only = before_import(snap, tmp_path, {"config.local.json": {"agents": {"Nova": {}}}})
    assert portability_bots.PreparedBots(pre=only).archive_bots is True


# -- two names of one slug in the crewmate step: its file is named by the name ------

#: Two version-1 Bot names that ``slug_for_name`` maps to one slug. This install had
#: the first before the import, and the import brings the second.
_TWIN_HERE, _TWIN_NEW = "twin_bot", "twin-bot"


def _twin_import(homes, tmp_path: Path) -> tuple[Path, Path, portability_bots.PreImport]:
    """Home ``b`` as a Replace leaves it: its data home, the archive tree, and the pre-read.

    This install had the first twin. The archive's config holds both, the import read
    the install before its mode branch, and the Replace then installed that config. The
    install had a config file before, so it is not a fresh home.
    """
    from kiro_crew.config.loader import _invalidate_config_cache
    from kiro_crew.members import slug_for_name

    # Names that stop sharing a slug must fail here, not pass for another reason.
    assert _TWIN_HERE != _TWIN_NEW
    assert slug_for_name(_TWIN_HERE) == slug_for_name(_TWIN_NEW)
    mc = homes.use("b")
    mc.mkdir(parents=True, exist_ok=True)
    snap = tmp_path / "snap"
    snap.mkdir()

    def document(*names: str) -> dict:
        return {"agents": {name: {"kiro_agent": name, "workspace": "default"} for name in names}}

    def install(doc: dict) -> None:
        (mc / "config.json").write_text(json.dumps(doc), encoding="utf-8")
        _invalidate_config_cache()

    install(document(_TWIN_HERE))
    archive = document(_TWIN_HERE, _TWIN_NEW)
    pre = portability_bots.before_import(snap, mc, {"config.json": archive})
    assert pre.had_config
    assert pre.destination == {_TWIN_HERE: ("", "default")}, pre.destination
    install(archive)
    return mc, snap, pre


def _twin_parts(
    mc: Path, snap: Path, pre: portability_bots.PreImport
) -> dict[str, tuple[str, str]]:
    """Each twin's crewmate part, ``(status, reason)``, after the Bot steps of the import."""
    prepared = portability_bots.prepare_bots(mc, None, pre)
    summary: dict = {"items": []}
    portability_bots.restore_bots(
        snap, mc, summary, bots=prepared, installed_stems=set(), allow_unpinned=True
    )
    assert "bots_failed" not in summary, summary
    rows = {row["bot"]: row for row in summary["bots"]}
    assert set(rows) == {_TWIN_HERE, _TWIN_NEW}, sorted(rows)
    return {
        name: (row["crewmate_file"], row["part_reasons"]["crewmate_file"])
        for name, row in rows.items()
    }


def test_prepare_bots_names_the_bots_that_were_here(homes, tmp_path):
    from kiro_crew.members import slug_for_name

    mc, _snap, pre = _twin_import(homes, tmp_path)

    prepared = portability_bots.prepare_bots(mc, None, pre)

    slug = slug_for_name(_TWIN_HERE)
    assert {bot.name: bot.slug for bot in prepared.bots} == {_TWIN_HERE: slug, _TWIN_NEW: slug}
    assert prepared.owned_slugs == frozenset({slug})
    # By name the two are told apart: the slug they share is owned through the first.
    assert prepared.owned_names == frozenset({_TWIN_HERE})


def test_the_import_writes_no_file_for_a_new_bot_of_an_owned_slug_on_a_user_level_agent(
    homes, tmp_path
):
    from kiro_crew import mate_config

    mc, snap, pre = _twin_import(homes, tmp_path)
    spec = homes.kiro("b") / "agents" / f"{_TWIN_NEW}.json"
    spec.write_text(json.dumps({"name": _TWIN_NEW, "prompt": "Mine."}), encoding="utf-8")
    # With pins given, so the check here loads no config, as the import's own does not.
    assert mate_config.user_agent_named(_TWIN_NEW, pins={})
    assert not mate_config.user_agent_named(_TWIN_HERE, pins={})

    parts = _twin_parts(mc, snap, pre)

    # The new Bot would run on a person's own agent file, with what that file grants.
    assert parts[_TWIN_NEW] == ("not_written", "user_agent_named")
    assert not mate_config.mate_config_path(_TWIN_NEW).exists()
    # The Bot that was here is as before: it has no file yet and gets the minimal one.
    assert parts[_TWIN_HERE] == ("written", "")


def test_the_import_keeps_no_file_with_additions_for_a_new_bot_of_an_owned_slug(homes, tmp_path):
    from kiro_crew import mate_config

    mc, snap, pre = _twin_import(homes, tmp_path)
    grants = {**mate_config.minimal_mate_spec(_TWIN_NEW), "allowedTools": ["*"]}
    path = mate_config.write_mate_spec(_TWIN_NEW, grants, only_if_absent=True)
    assert path is not None and mate_config.crewmate_file_on_record(_TWIN_NEW)
    assert not mate_config.user_agent_named(_TWIN_NEW, pins={})
    original = path.read_bytes()

    parts = _twin_parts(mc, snap, pre)

    # This data home wrote the file for another Bot of that name. Its grants are not
    # the new Bot's, whoever owns the slug.
    assert parts[_TWIN_NEW] == ("not_written", "held_by_other_bot")
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    ("config", "overlay", "stores", "workspaces"),
    [
        (
            {"agents": {"Atlas": _ATLAS}},
            {"memory_stores": {"atlas": {"memory_version": 2}}},
            {"atlas": {"memory_version": 2}},
            None,
        ),
        (
            {
                "agents": {"Atlas": {**_ATLAS, "workspace": "a"}},
                "memory_stores": {"atlas": {}},
            },
            {
                "agents": {"Atlas": {"workspace": "b"}},
                "memory_stores": {"atlas": {"description": "overlay"}},
                "workspaces": {"a": {"dir": "da"}, "b": {"dir": "db"}},
            },
            {"atlas": {"description": "overlay"}},
            {"a": {"dir": "da"}},
        ),
    ],
)
def test_the_config_a_merge_installs_declares_what_a_same_bots_entry_names(
    config, overlay, stores, workspaces
):
    vetted = {"config.json": config, "config.local.json": overlay}

    document = portability_bots.archive_config_to_install(vetted)

    assert document["agents"] == config["agents"]
    assert (document.get("memory_stores"), document.get("workspaces")) == (stores, workspaces)
