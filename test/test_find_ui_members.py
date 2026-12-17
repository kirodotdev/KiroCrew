"""``find_ui`` goldens for the Crewmates area (``website/src/uiLocations/areas/members.ts``).

Reads the committed (packaged) index.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from kiro_crew import ui_index


@pytest.fixture(autouse=True, scope="module")
def _fresh_cache() -> None:
    # Once per module: the cache is keyed on the index file's path, mtime and size,
    # so a stale entry from another file is re-read anyway, and nothing here writes
    # to a loaded index. Clearing it per test re-parsed the index for every case.
    ui_index._cache.update(key=None, index=None)


@pytest.fixture(autouse=True)
def _no_auto_tier(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The committed tiers only, whatever dashboard build this checkout has:
    # the build-time auto tier is pinned in test_find_ui_auto.py.
    _floor_monkeypatch.setattr(ui_index, "AUTO_INDEX_PATH", tmp_path / "no-auto-tier.json")


def _path(placement: dict[str, Any]) -> list[str]:
    return [seg["label"] for seg in placement["path"]]


def _hit(query: str, lang: str, target: str) -> dict[str, Any]:
    d = ui_index.find_ui(query, lang)
    assert d["status"] == "ok", d
    return next(r for r in d["results"] if r["id"] == target)


def _conditions(placement: dict[str, Any]) -> list[str]:
    return [r["id"] for r in placement["requires"] if r["kind"] == "condition"]


def _has_preview_flag(placement: dict[str, Any]) -> bool:
    return any(r["kind"] == "preview_flag" for r in placement["requires"])


# (query, lang, id, path in the query's language, conditions)
_GOLDENS = [
    # Crewmates page: the empty roster's hero.
    (
        "make a new crewmate",
        "en",
        "members.new",
        ["Bots", "New bot"],
        ["no_crewmates"],
    ),
    ("新建队友", "zh-CN", "members.new", ["Bot", "新建 Bot"], ["no_crewmates"]),
    (
        "advanced crewmate setup",
        "en",
        "members.new-advanced",
        ["Bots", "Advanced"],
        ["no_crewmates"],
    ),
    ("高级队友设置", "zh-CN", "members.new-advanced", ["Bot", "高级"], ["no_crewmates"]),
    # Crewmates page: the header "Add…" menu, once a crewmate exists.
    (
        "advanced crewmate setup",
        "en",
        "members.add-menu",
        ["Bots", "Add…"],
        ["has_crewmates"],
    ),
    (
        "高级队友设置",
        "zh-CN",
        "members.add-menu",
        ["Bot", "添加…"],
        ["has_crewmates"],
    ),
    ("添加队友", "zh-CN", "members.add-menu", ["Bot", "添加…"], ["has_crewmates"]),
    # Crewmates page: the open crewmate.
    (
        "edit my crewmate",
        "en",
        "members.edit",
        ["Bots", "Profile"],
        ["crewmate_selected"],
    ),
    ("编辑队友", "zh-CN", "members.edit", ["Bot", "资料卡"], ["crewmate_selected"]),
    (
        "crewmate details",
        "en",
        "members.details",
        ["Bots", "Dashboard & files"],
        ["crewmate_selected", "crewmate_panel_not_docked"],
    ),
    (
        "队友详情",
        "zh-CN",
        "members.details",
        ["Bot", "仪表板和文件"],
        ["crewmate_selected", "crewmate_panel_not_docked"],
    ),
    # Customize > Crewmates.
    ("add a new agent", "en", "agents.add", ["Customize", "Bots", "New bot"], []),
    ("创建代理", "zh-CN", "agents.add", ["自定义", "Bot", "新建 Bot"], []),
    (
        "create a crewmate",
        "en",
        "agents.create-first",
        ["Customize", "Bots", "Create your first bot"],
        ["no_crewmates"],
    ),
    (
        "创建队友",
        "zh-CN",
        "agents.create-first",
        ["自定义", "Bot", "创建你的第一个 Bot"],
        ["no_crewmates"],
    ),
    (
        "change my crewmate's avatar",
        "en",
        "agents.edit-avatar",
        ["Customize", "Bots", "General", "Edit avatar"],
        ["crewmate_editor_open"],
    ),
    (
        "修改头像",
        "zh-CN",
        "agents.edit-avatar",
        ["自定义", "Bot", "常规", "编辑头像"],
        ["crewmate_editor_open"],
    ),
    (
        "delete an agent",
        "en",
        "agents.delete",
        ["Customize", "Bots", "Danger Zone", "Delete bot"],
        ["crewmate_editor_open"],
    ),
    (
        "删除代理",
        "zh-CN",
        "agents.delete",
        ["自定义", "Bot", "危险区域", "删除 Bot"],
        ["crewmate_editor_open"],
    ),
]


@pytest.mark.parametrize(("query", "lang", "target", "path", "conds"), _GOLDENS)
def test_crewmate_controls_are_found_with_their_path_and_state(
    query: str, lang: str, target: str, path: list[str], conds: list[str]
) -> None:
    hit = _hit(query, lang, target)
    (placement,) = hit["placements"]
    assert _path(placement) == path
    assert _conditions(placement) == conds
    # Crewmates needs no opt-in: no crew control names a preview switch.
    assert not _has_preview_flag(placement)


def test_creating_a_crewmate_names_every_host_and_the_state_that_draws_it() -> None:
    d = ui_index.find_ui("create a crewmate", "en")
    assert d["status"] == "ok"
    by_id = {r["id"]: r for r in d["results"]}
    assert {"members.new", "agents.add", "agents.create-first"} <= set(by_id)
    assert _conditions(by_id["members.new"]["placements"][0]) == ["no_crewmates"]
    assert _conditions(by_id["agents.add"]["placements"][0]) == []
    assert by_id["members.new"]["placements"][0]["route"] == "/members"
    assert by_id["agents.add"]["placements"][0]["route"] == "/capabilities?tab=crews"
    zh = {r["id"] for r in ui_index.find_ui("创建队友", "zh-CN")["results"]}
    assert {"members.new", "agents.add", "agents.create-first"} <= zh


def test_menu_items_hang_under_the_add_menu() -> None:
    for target in ("members.add-menu.new",):
        (p,) = ui_index.find_ui(target, "en")["results"][0]["placements"]
        assert [s["id"] for s in p["path"]] == ["page.members", "members.add-menu", target]
        assert p["path"][-1]["role"] == "target"


@pytest.mark.parametrize(
    ("query", "lang"),
    [
        ("make new friends", "en"),
        ("edit a photo", "en"),
        ("where are my keys", "en"),
        ("chat about dinner", "en"),
        ("交新朋友", "zh-CN"),
        ("编辑照片", "zh-CN"),
    ],
)
def test_unrelated_questions_are_no_match(query: str, lang: str) -> None:
    assert ui_index.find_ui(query, lang)["status"] == "no_match"


@pytest.mark.parametrize(
    ("query", "lang"),
    [
        ("switch this Bot to auto", "en"),
        ("how do I switch this bot to auto", "en"),
        ("把 Bot 切换到自动", "zh-CN"),
    ],
)
def test_switching_a_bot_to_auto_opens_the_bots_own_model_field(query: str, lang: str) -> None:
    """The Bot's own model field, not Settings > Chat > Default Model: the default
    has no effect on a Bot that sets its own model."""
    d = ui_index.find_ui(query, lang)
    assert d["status"] == "ok", d
    assert d["results"][0]["id"] == "agents.model"


@pytest.mark.parametrize(
    ("query", "lang"),
    [
        ("set the model to auto", "en"),
        ("make the chat follow the default model", "en"),
        ("follow the default model", "en"),
        ("bot auto reply", "en"),
        ("跟随默认模型", "zh-CN"),
    ],
)
def test_a_question_about_something_else_does_not_open_the_bots_model_field(
    query: str, lang: str
) -> None:
    """A question about the chat's model, or about a Bot but not its model, does not
    get the Bot's model field."""
    ids = [r["id"] for r in ui_index.find_ui(query, lang).get("results", [])]
    assert "agents.model" not in ids


# A bot's own chat draws none of the ordinary message box's session controls
# (CrewComposer's SESSION_CHROME_PROPS). Its model, its effort and the
# threshold at which its chats are summarized are set on its Settings page,
# its approval mode on that page's Permissions row and its workspace on its
# Profile tab, so a question about one of them in a bot chat leads there.
@pytest.mark.parametrize(
    ("query", "target", "path"),
    [
        ("reasoning effort in a bot chat", "members.settings", ["Bots", "Settings"]),
        ("change the Bot's effort", "members.settings", ["Bots", "Settings"]),
        ("context window in a bot chat", "members.settings", ["Bots", "Settings"]),
        ("model picker in a bot chat", "members.settings", ["Bots", "Settings"]),
        ("model chip bot thread", "members.settings", ["Bots", "Settings"]),
        ("approval mode in a bot chat", "members.permissions", ["Bots", "Permissions"]),
        ("change the Bot's approval mode", "members.permissions", ["Bots", "Permissions"]),
        ("workspace in a bot chat", "members.profile-tab", ["Bots", "Profile"]),
        ("project in a bot chat", "members.profile-tab", ["Bots", "Profile"]),
    ],
)
def test_a_session_control_asked_for_in_a_bot_chat_leads_to_the_bots_profile_card(
    query: str, target: str, path: list[str]
) -> None:
    d = ui_index.find_ui(query, "en")
    assert d["status"] == "ok", d
    top = d["results"][0]
    assert top["id"] == target
    assert top["match"] == "search_term"
    (placement,) = top["placements"]
    assert _path(placement) == path
    assert _conditions(placement) == ["crewmate_selected"]


@pytest.mark.parametrize(
    "query",
    [
        "Workers at once",
        "Workers can conduct",
        "where do I change how many workers my Bot runs at once",
        "how many workers at once in a bot chat",
        "let workers conduct in a bot chat",
    ],
)
def test_a_bots_worker_rows_lead_to_its_settings_page(query: str) -> None:
    d = ui_index.find_ui(query, "en")
    assert d["status"] == "ok", d
    top = d["results"][0]
    assert top["id"] == "members.settings"
    (placement,) = top["placements"]
    assert _path(placement) == ["Bots", "Settings"]


# Workers a conductor chat or a workflow runs are not a Bot's: with no bot
# named, these questions never reach the Bot's settings page.
@pytest.mark.parametrize(
    "query",
    [
        "how many workers run at once",
        "how many workers at once",
        "how many workers at once in conductor mode",
        "how many workers at once in a workflow",
        "workflow workers at once",
        "let workers conduct in conductor mode",
    ],
)
def test_a_worker_question_with_no_bot_named_never_leads_to_the_bots_settings(query: str) -> None:
    ids = [r["id"] for r in ui_index.find_ui(query, "en").get("results") or []]
    assert "members.settings" not in ids


_BOT_PROFILE_CARD = {"members.settings", "members.permissions", "members.profile-tab"}


# The same controls asked about with no bot named belong to the ordinary chat.
# A term with one bot word can answer these too, so each shape is pinned: the
# bare name, the name in a chat, a possessive, the bare words "bot chat", and
# mixed-script input that holds "bot" only inside "Robot".
@pytest.mark.parametrize(
    ("query", "lang"),
    [
        ("reasoning effort", "en"),
        ("approval mode", "en"),
        ("context window", "en"),
        ("reasoning effort in chat", "en"),
        ("approval mode in chat", "en"),
        ("context window in chat", "en"),
        ("workspace in chat", "en"),
        ("project in chat", "en"),
        ("how much context is left", "en"),
        ("this chat's context window", "en"),
        ("the agent's reasoning effort", "en"),
        ("bot chat", "en"),
        ("Robot workspace在哪里？", "zh-CN"),
        # One word of a term swapped or added: a channel's name for
        # "crewmate", "model" for "workspace". The channel's own settings
        # answer these once the guide retries with shorter words.
        ("telegram bot context window", "en"),
        ("telegram bot reasoning effort", "en"),
        ("discord bot approval mode", "en"),
        ("which teams workspace does my bot chat in", "en"),
        ("bot crewmate chat history", "en"),
        ("model in a bot crewmate chat", "en"),
        ("model picker in chat", "en"),
        ("model chip in a chat thread", "en"),
        ("telegram bot model picker", "en"),
        ("model picker in a telegram bot chat", "en"),
    ],
)
def test_a_session_control_asked_for_with_no_bot_named_never_leads_to_the_bots_profile_card(
    query: str, lang: str
) -> None:
    ids = [r["id"] for r in ui_index.find_ui(query, lang).get("results") or []]
    assert not _BOT_PROFILE_CARD & set(ids)


# The Slack workspace a Bot answers in is a Slack channel setting, not the
# Bot's own workspace: a question about it keeps the Slack card first.
@pytest.mark.parametrize(
    "query", ["which slack workspace is my bot in", "slack workspace for the bot"]
)
def test_a_question_about_a_bots_slack_workspace_keeps_the_slack_card_first(query: str) -> None:
    d = ui_index.find_ui(query, "en")
    assert d["status"] == "ok", d
    assert d["results"][0]["id"] == "settings.sub.channels.slack"
