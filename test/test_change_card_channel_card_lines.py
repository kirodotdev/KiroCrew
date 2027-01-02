"""What a change card in Slack or Discord says beside its rows, as the dashboard says it.

A channel card is read by everyone in the conversation, so it names an MCP server's
environment and header entries without their values. It says what Apply does to the
open chats, which Bots a change reaches ("Affects"), every warning the card carries,
and whose reason the reason is. Each line uses the dashboard's own words, read here
from its English catalog.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import change_card_catalog_plans, change_card_mcp_server, change_card_project_mcp
from kiro_crew.dashboard import change_card_channel
from kiro_crew.dashboard.change_card_channel import CardLinks
from kiro_crew.messaging.cards import Platform, gateway_link

CHAT = gateway_link("http://127.0.0.1:7777/chat?slot=s1", "Open in dashboard")
PLATFORMS = [Platform.SLACK, Platform.DISCORD]
_LOCALE = Path(__file__).resolve().parents[1] / "website/src/i18n/locales/en.manual.json"
WORDS = {
    key: text.replace("{{productName}}", "Kiro Crew") if isinstance(text, str) else text
    for key, text in json.loads(_LOCALE.read_text(encoding="utf-8"))["components"][
        "changeCards"
    ].items()
}
_RESTART = {"method": "POST", "path": "/api/sessions/restart", "body": {}}
_STUB = {"method": "POST", "path": "/api/mcp-gateway/servers/stub", "body": {"stub": True}}
_SAVE = {"method": "POST", "path": "/api/mcp-gateway/servers", "body": {}}


def _card(changes: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {
        "id": "cc_cardlines1234",
        "slot_key": "s1",
        "kind": "setting.change",
        "status": "pending",
        "title": "A change",
        "risk": "normal",
        "changes": changes,
        "plan": {"apply": [{"method": "PATCH", "path": "/api/config/kirocrew", "body": {}}]},
        **extra,
    }


def _mcp_card(changes: list[dict[str, Any]], apply: list[dict[str, Any]], **params: Any) -> dict:
    return _card(
        changes,
        kind=change_card_mcp_server.KIND_MCP_SERVER,
        title="Change the MCP server notes",
        risk="code_exec",
        params={"action": "change", "server": "notes", **params},
        plan={"apply": apply},
    )


def _read(card: dict[str, Any], platform: Platform) -> str:
    """The text a person reads, the platform's escapes taken off."""
    drawn = change_card_channel.drawn(card, CardLinks(chat=CHAT), platform)
    assert drawn is not None
    if platform is Platform.DISCORD:
        content = re.sub(r"\[([^\]]*)\]\(http[^)]*\)", r"\1", drawn.rendered.content)
        return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", content)
    texts = []
    for block in drawn.rendered.blocks:
        if block["type"] == "section":
            texts.append(block["text"]["text"])
        elif block["type"] == "context":
            texts.extend(e["text"] for e in block["elements"])
    return html.unescape(re.sub(r"<[^|>]+\|([^>]+)>", r"\1", "\n\n".join(texts)))


# ── An MCP server's environment and headers: names, never values ──────────────

_BEFORE = {
    "command": "notes-mcp",
    "env": {"API_BASE": "val-old-base-1111", "GONE_KEY": "val-gone-2222", "SAME": "val-same-0000"},
    "headers": {"X-Team": "val-team-old-3333"},
}
_AFTER = {
    "command": "notes-mcp",
    "env": {"API_BASE": "val-new-base-4444", "NEW_KEY": "val-new-5555", "SAME": "val-same-0000"},
    "headers": {"X-Team": "val-team-new-6666"},
}
_VALUES = ("val-old-base-1111", "val-gone-2222", "val-new-base-4444", "val-new-5555")
_VALUES += ("val-team-old-3333", "val-team-new-6666", "val-same-0000")


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_a_server_change_names_its_entries_and_shows_no_value(platform) -> None:
    rows = change_card_mcp_server.entry_rows(_BEFORE, _AFTER)
    shown = _read(_mcp_card(rows, [_SAVE]), platform)

    assert not [value for value in _VALUES if value in shown]
    assert "Environment: added NEW_KEY; changed API_BASE; removed GONE_KEY" in shown
    assert "Headers: changed X-Team" in shown
    assert "SAME" not in shown


def test_the_dashboard_rows_still_carry_the_values() -> None:
    rows = {r["label"]: r for r in change_card_mcp_server.entry_rows(_BEFORE, _AFTER)}
    assert "API_BASE=val-new-base-4444" in rows["Environment"]["add"]
    assert "GONE_KEY=val-gone-2222" in rows["Environment"]["remove"]
    assert "X-Team: val-team-old-3333" in rows["Headers"]["remove"]


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_a_new_custom_server_names_its_entries_and_shows_no_value(platform) -> None:
    spec = {"command": "notes-mcp", "env": {"TOKEN_FILE": "val-spec-7777"}}
    rows = change_card_catalog_plans._server_spec_rows("notes", spec)
    shown = _read(_card(rows), platform)

    assert "val-spec-7777" not in shown
    assert "notes env: added TOKEN_FILE" in shown


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_a_project_server_names_its_entries_and_shows_no_value(platform) -> None:
    rows = change_card_project_mcp._pair_rows(
        "Environment", "=", {"API_BASE": "val-proj-8888"}, None
    )
    shown = _read(_card(rows), platform)

    assert "val-proj-8888" not in shown
    assert "Environment: added API_BASE" in shown


# ── What Apply does to the open chats ─────────────────────────────────────────


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_a_server_card_says_apply_restarts_the_open_chats(platform) -> None:
    on = _read(_mcp_card([{"label": "Command", "after": "x"}], [_SAVE, _RESTART]), platform)
    assert f"{WORDS['mcp_server_use_now']}: on" in on

    card = _mcp_card([{"label": "Command", "after": "x"}], [_SAVE], use_now=False)
    assert f"{WORDS['mcp_server_use_now']}: off" in _read(card, platform)

    remove = _mcp_card([{"label": "Command", "remove": ["x"]}], [_SAVE, _RESTART], action="remove")
    assert f"{WORDS['mcp_server_use_now_remove']}: on" in _read(remove, platform)


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_a_server_card_says_when_apply_restarts_the_chats_whatever_the_box_says(platform) -> None:
    cost = WORDS["mcp_server_restart_cost"]
    row = [{"label": "Command", "after": "x"}]
    assert cost in _read(_mcp_card(row, [_STUB, _RESTART]), platform)
    assert cost in _read(_mcp_card(row, [_SAVE, _RESTART], use_now=False), platform)
    assert cost not in _read(_mcp_card(row, [_SAVE, _RESTART]), platform)


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_only_a_server_card_speaks_of_restarting_chats(platform) -> None:
    shown = _read(_card([{"label": "Verbosity", "after": "full"}]), platform)
    assert WORDS["mcp_server_use_now"] not in shown


# ── Affects: which Bots a change reaches ──────────────────────────────────────


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_a_template_card_names_every_bot_it_reaches(platform) -> None:
    scope = {"members": ["Ana", "Bo", "Cy"], "count": 3, "templates": ["Helper"]}
    shown = _read(_card([{"label": "Tools", "add": ["search"]}], scope=scope), platform)
    assert f"{WORDS['scope_label']}: Ana, Bo, Cy" in shown


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_a_scope_with_unnamed_bots_says_how_many(platform) -> None:
    some = _read(_card([{"label": "Tools"}], scope={"members": ["Ana"], "count": 3}), platform)
    assert WORDS["scope_count_other"].replace("{{count}}", "3") + ": Ana" in some
    one = _read(_card([{"label": "Tools"}], scope={"members": [], "count": 1}), platform)
    assert WORDS["scope_count_one"].replace("{{count}}", "1") in one


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_affects_is_left_out_only_when_it_repeats_the_title(platform) -> None:
    own = {"members": ["Ana"], "count": 1, "only_this_member": True}
    label = f"{WORDS['scope_label']}: Ana"
    assert label not in _read(
        _card([{"label": "Model"}], title="Change Ana's model", scope=own), platform
    )
    assert label in _read(_card([{"label": "Model"}], title="Change Anagram", scope=own), platform)
    # A scope the gateway does not mark as the card's own subject keeps its row.
    plain = {"members": ["Ana"], "count": 1}
    assert label in _read(
        _card([{"label": "Model"}], title="Change Ana's model", scope=plain), platform
    )


# ── Every warning, above the buttons ──────────────────────────────────────────


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_a_card_that_runs_code_and_widens_shows_both_warnings(platform) -> None:
    card = _card([{"label": "Tools", "add": ["search"]}], risk="code_exec", widen=True)
    shown = _read(card, platform)
    assert WORDS["risk_code_exec"] in shown
    assert WORDS["risk_widen"] in shown
    # A Crew reached from another computer runs the code where it runs, not where the
    # card is read.
    assert "the computer that runs Kiro Crew" in shown


def test_both_warnings_stand_above_slacks_buttons() -> None:
    card = _card([{"label": "Tools", "add": ["search"]}], risk="code_exec", widen=True)
    drawn = change_card_channel.drawn(card, CardLinks(chat=CHAT), Platform.SLACK)
    assert drawn is not None
    kinds = [b["type"] for b in drawn.rendered.blocks]
    texts = [json.dumps(b, ensure_ascii=False) for b in drawn.rendered.blocks]
    actions = kinds.index("actions")
    for warning in (WORDS["risk_code_exec"], WORDS["risk_widen"]):
        assert any(warning in t for t in texts[:actions])


# ── Whose reason the reason is ────────────────────────────────────────────────


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_the_reason_says_whose_it_is(platform) -> None:
    label = WORDS["reason_label"].replace("{{name}}", "Kiro Crew")
    shown = _read(_card([{"label": "Verbosity"}], reason="the owner asked for it"), platform)
    assert f"{label}: the owner asked for it" in shown

    server = _mcp_card([{"label": "Command", "after": "x"}], [_SAVE], use_now=False)
    server["reason"] = "notes need a newer build"
    assert f"{WORDS['reason_why']}: notes need a newer build" in _read(server, platform)
