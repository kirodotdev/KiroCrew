"""``find_ui`` knows the apps installed on this host by name.

An app that ships from its own repository has no packaged manifest under
``apps/builtins``, yet once installed it is the app a person names in
"uninstall <app>". These tests plant installed records under
the test's own data home, read through the listing the Apps page uses, and
check that such a name is the pick, that a core page keeps its own words, and
that a record which cannot be read is skipped.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import mcp_guide, ui_index

#: A display name no packaged app, registry entry or indexed location carries.
INSTALLED_APP = "Marigold Ledger"
#: The same, for the one packaged app a test plants.
PACKAGED_APP = "Juniper Atlas"
#: Their zh-CN names, which a manifest gives in ``l10n.zh-CN.displayName``.
INSTALLED_APP_ZH = "金盏花账本"
PACKAGED_APP_ZH = "杜松图册"
#: A two-character zh-CN name: a CJK name needs two characters, not three.
INSTALLED_APP_ZH_SHORT = "账簿"


@pytest.fixture(autouse=True, scope="module")
def _fresh_cache() -> None:
    ui_index._cache.update(key=None, index=None)


@pytest.fixture(autouse=True)
def _no_auto_tier(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The committed tiers only, whatever dashboard build this checkout has.
    _floor_monkeypatch.setattr(ui_index, "AUTO_INDEX_PATH", tmp_path / "no-auto-tier.json")


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An empty data home of this test's own, which the app listing reads."""
    root = tmp_path / "kirocrew-home"
    root.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(root))
    return root


def _plant(home: Path, name: str, record: str, manifest: str) -> None:
    app = home / "apps" / name
    app.mkdir(parents=True)
    (app / "installed.json").write_text(record, encoding="utf-8")
    (app / "app.json").write_text(manifest, encoding="utf-8")


def _record(name: str, display: str) -> str:
    return json.dumps(
        {
            "name": name,
            "displayName": display,
            "version": "1.0.0",
            "origin": "registry",
            "enabled": True,
        }
    )


def _manifest(name: str, display: str, zh_name: str = "") -> str:
    manifest: dict[str, Any] = {"name": name, "displayName": display, "version": "1.0.0"}
    if zh_name:
        manifest["l10n"] = {"zh-CN": {"displayName": zh_name}}
    return json.dumps(manifest, ensure_ascii=False)


def _install(home: Path, name: str, display: str) -> None:
    """An installed app that no packaged manifest names."""
    _plant(home, name, _record(name, display), _manifest(name, display))


def _assert_uninstall_pick(d: dict[str, Any], named: str) -> None:
    assert d["status"] == "ok" and not d["ambiguous"], d
    top = d["results"][0]
    assert top["id"] == "apps.library.tile-uninstall"
    assert top["guide_ref"]["action_id"] == "ui.show"
    assert d["named_item"] == named
    nxt = mcp_guide._find_ui_next(d)
    assert nxt and f'"pick": "{named}"' in nxt


@pytest.mark.parametrize(
    ("template", "lang"),
    [
        ("uninstall {app}", "en"),
        ("remove the {app} app", "en"),
        ("卸载 {app}", "zh-CN"),
        ("删除 {app} 应用", "zh-CN"),
    ],
)
def test_an_installed_app_named_in_an_uninstall_question_is_the_pick(
    home: Path, template: str, lang: str
) -> None:
    _install(home, "marigold-ledger", INSTALLED_APP)
    _assert_uninstall_pick(
        ui_index.find_ui(template.format(app=INSTALLED_APP), lang), INSTALLED_APP
    )


@pytest.mark.parametrize("display", ["An App", "App"])
@pytest.mark.parametrize("question", ["uninstall {app}", "uninstall an app"])
def test_a_name_the_action_question_carries_again_is_taken_out_once(
    home: Path, display: str, question: str
) -> None:
    # "uninstall <app>" is searched as "uninstall an app", which holds these
    # names again; the action question is searched as words, not re-read, so
    # the search ends with an answer.
    _install(home, "plain-name", display)
    d = ui_index.find_ui(question.format(app=display), "en")
    assert d["status"] == "ok", d
    assert "uninstall" in d["results"][0]["id"]
    assert d.get("named_item") in (None, display)


@pytest.mark.parametrize("zh_name", [INSTALLED_APP_ZH, INSTALLED_APP_ZH_SHORT])
@pytest.mark.parametrize("template", ["卸载 {app}", "卸载{app}", "删除 {app} 应用"])
def test_an_installed_app_is_found_by_its_localized_name_too(
    home: Path, template: str, zh_name: str
) -> None:
    # The dashboard shows a zh-CN reader the manifest's zh-CN name. The pick is
    # still the record's display name: the Library card carries it as its alias
    # in every locale, so it binds the card whichever language the tab shows.
    manifest = _manifest("marigold-ledger", INSTALLED_APP, zh_name)
    _plant(home, "marigold-ledger", _record("marigold-ledger", INSTALLED_APP), manifest)
    d = ui_index.find_ui(template.format(app=zh_name), "zh-CN")
    _assert_uninstall_pick(d, INSTALLED_APP)
    _assert_uninstall_pick(ui_index.find_ui(f"uninstall {INSTALLED_APP}", "en"), INSTALLED_APP)


def test_an_installed_app_name_without_an_app_action_is_searched_as_words(home: Path) -> None:
    _install(home, "marigold-ledger", INSTALLED_APP)
    assert "named_item" not in ui_index.find_ui(f"open {INSTALLED_APP}", "en")


@pytest.mark.parametrize(("lang", "template"), [("en", "uninstall {app}"), ("zh-CN", "卸载{app}")])
def test_a_core_page_keeps_its_name_when_an_installed_app_has_it_too(
    home: Path, lang: str, template: str
) -> None:
    # The page's own label in that locale (the zh-CN one is two characters),
    # read from the index rather than copied here.
    label = ui_index.find_ui("page.schedule", lang)["results"][0]["label"]
    question = template.format(app=label)
    before = ui_index.find_ui(question, lang)
    # In English the app's own name is the label; in zh-CN its localized name is.
    display, zh_name = (label, "") if lang == "en" else ("Same Words", label)
    manifest = _manifest("same-words", display, zh_name)
    _plant(home, "same-words", _record("same-words", display), manifest)
    # The tie: the app's name, asked alone, is the core page's.
    alone = ui_index.find_ui(label, lang)
    assert alone["status"] == "ok"
    assert "page.schedule" in [r["id"] for r in alone["results"]]
    after = ui_index.find_ui(question, lang)
    assert "named_item" not in after
    assert after == before


def test_an_installed_app_whose_record_cannot_be_read_is_skipped(home: Path) -> None:
    _install(home, "marigold-ledger", INSTALLED_APP)
    # A manifest that is not JSON leaves the app no display name to match.
    _plant(home, "torn-manifest", _record("torn-manifest", "Copper Wren"), "{not json")
    # A record that is not JSON leaves the app out of the listing.
    _plant(home, "torn-record", "{not json", _manifest("torn-record", "Slate Heron"))
    for name in ("Copper Wren", "Slate Heron"):
        d = ui_index.find_ui(f"uninstall {name}", "en")
        assert "error" not in d and "named_item" not in d, d
    _assert_uninstall_pick(ui_index.find_ui(f"uninstall {INSTALLED_APP}", "en"), INSTALLED_APP)


def test_a_listing_that_fails_leaves_the_packaged_names_working(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    packaged = tmp_path / "packaged" / "juniper_atlas"
    packaged.mkdir(parents=True)
    manifest = _manifest("juniper-atlas", PACKAGED_APP, PACKAGED_APP_ZH)
    (packaged / "app.json").write_text(manifest, encoding="utf-8")
    monkeypatch.setattr(ui_index, "_BUILTIN_APPS_DIR", packaged.parent)
    monkeypatch.setattr(ui_index, "_app_names_cache", None)
    _install(home, "marigold-ledger", INSTALLED_APP)

    def unlistable() -> list[dict[str, Any]]:
        raise OSError("the apps folder cannot be listed")

    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", unlistable)
    d = ui_index.find_ui(f"uninstall {INSTALLED_APP}", "en")
    assert "error" not in d and "named_item" not in d, d
    _assert_uninstall_pick(ui_index.find_ui(f"uninstall {PACKAGED_APP}", "en"), PACKAGED_APP)
    d = ui_index.find_ui(f"卸载 {PACKAGED_APP_ZH}", "zh-CN")
    _assert_uninstall_pick(d, PACKAGED_APP)
