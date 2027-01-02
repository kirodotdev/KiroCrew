"""What find_ui tells Mate to do next for a few question shapes.

A named app is the item to act on, not words to search for; a result with no
guide is answered in words without promising one; a preview feature is
answered in words; a miss on the control's own words is said plainly.
"""

from __future__ import annotations

import pytest
from ui_index_planted_app import plant_packaged_app

from kiro_crew import mcp_guide, ui_index


@pytest.mark.parametrize(
    "template,lang",
    [
        ("uninstall {app}", "en"),
        ("remove the {app} app", "en"),
        ("卸载 {app}", "zh-CN"),
        ("删除 {app} 应用", "zh-CN"),
    ],
)
def test_uninstalling_a_named_app_reaches_the_uninstall_guide_with_that_app_as_pick(
    template: str, lang: str, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    # The app is planted, so the case does not depend on which built-ins ship.
    query = template.format(app=plant_packaged_app(monkeypatch, tmp_path))
    d = ui_index.find_ui(query, lang)
    assert d["status"] == "ok" and not d["ambiguous"], d
    top = d["results"][0]
    assert top["id"] == "apps.library.tile-uninstall"
    assert top["guide_ref"]["action_id"] == "ui.show"
    named = d["named_item"]
    assert named in query
    nxt = mcp_guide._find_ui_next(d)
    assert nxt and f'"pick": "{named}"' in nxt


def test_an_app_name_without_an_app_action_is_searched_as_words() -> None:
    d = ui_index.find_ui("open Command Bar", "en")
    assert "named_item" not in d
    assert d["results"][0]["id"] == "shell.search"


def test_a_result_without_any_guide_is_answered_in_words_and_promises_none() -> None:
    # The approval-mode picker is the agent's own ceiling: no guide is handed
    # out, and Mate must not say it can show it.
    d = ui_index.find_ui("approval mode", "en")
    assert d["results"][0]["id"] == "composer.approval-mode"
    assert "guide_ref" not in d["results"][0] and "find_ref" not in d["results"][0]
    nxt = mcp_guide._find_ui_next(d)
    assert nxt == mcp_guide._NO_GUIDE_NOTE
    assert "Never say you can show" in nxt


def test_a_preview_feature_is_answered_in_words_without_offering_to_show_it() -> None:
    for query, lang in (("artifact deploy", "en"), ("coder url", "en")):
        nxt = mcp_guide._find_ui_next(ui_index.find_ui(query, lang))
        assert nxt == mcp_guide._PREVIEW_NOTE, query
        assert "Never say you can show" in nxt and "preview" in nxt


def test_a_setting_on_a_preview_gated_settings_tab_is_answered_in_words() -> None:
    # Session Environments' tab renders only with its preview on, so a guide to
    # one of its settings would open Settings without the control on it.
    d = ui_index.find_ui("coder url", "en")
    hit = next(r for r in d["results"] if r.get("setting_id") == "session-environments.coder-url")
    assert any(
        q.get("kind") == "preview_flag" and q.get("setting_id") == "developer.session-environments"
        for p in hit["placements"]
        for q in p["requires"]
    )
    assert mcp_guide._find_ui_next(d) == mcp_guide._PREVIEW_NOTE


def test_a_miss_is_said_plainly_once_the_retry_misses_too() -> None:
    d = ui_index.find_ui("export a skill", "en")
    assert d["status"] == "no_match"
    nxt = mcp_guide._find_ui_next(d)
    assert nxt == mcp_guide._FIND_UI_RETRY_NOTE
    assert "say plainly that the dashboard has no such control" in nxt


def test_a_removal_is_described_only_from_the_pages_own_words() -> None:
    d = ui_index.find_ui("delete schedule", "en")
    nxt = mcp_guide._find_ui_next(d)
    assert nxt and "caution_text" in nxt and "cannot be undone" not in nxt
