"""A change card's rows in Slack and Discord: every row shape the catalog emits, read whole.

The card catalog's previews emit a handful of row shapes (``change_card_channel_rows``'
docstring lists them), and the dashboard draws each its own way. These tests draw one
card of each shape through the real renderer for both platforms and pin the line it
shows, that no value reads as a JSON dump, and that a card whose rows the channel
cannot carry is drawn with no buttons, only a link to the dashboard.
"""

from __future__ import annotations

import html
import re
from typing import Any

import pytest

from kiro_crew.dashboard import change_card_channel
from kiro_crew.dashboard.change_card_channel import CardLinks
from kiro_crew.messaging.cards import Platform, gateway_link

CARD_ID = "cc_rowshape1234"
CHAT = gateway_link("http://127.0.0.1:7777/chat?slot=s1", "Open in dashboard")
PLATFORMS = [Platform.SLACK, Platform.DISCORD]


def _card(changes: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {
        "id": CARD_ID,
        "slot_key": "s1",
        "kind": "setting.change",
        "status": "pending",
        "title": "A change",
        "risk": "normal",
        "changes": changes,
        "plan": {"apply": [{"method": "PATCH", "path": "/api/config/kirocrew", "body": {}}]},
        **extra,
    }


def _shown(drawn: change_card_channel.Drawn, platform: Platform) -> str:
    """The text a person reads, the platform's escapes taken off."""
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


def _draw(card: dict[str, Any], platform: Platform) -> change_card_channel.Drawn:
    drawn = change_card_channel.drawn(card, CardLinks(chat=CHAT), platform)
    assert drawn is not None
    return drawn


#: ``(case id, the card's rows, extra card fields, lines the card must show)``.
SHAPES: list[tuple[str, list[dict[str, Any]], dict[str, Any], list[str]]] = [
    (
        "add_and_remove",
        [
            {
                "label": "Allowed tools",
                "field": "allowedTools",
                "add": ["fs_read", "web_search"],
                "remove": ["execute_bash"],
            }
        ],
        {},
        ["Allowed tools: + fs_read, web_search; \u2212 execute_bash"],
    ),
    (
        "list_edit_beside_whole_lists",
        [
            {
                "label": "Hidden models",
                "add": ["model-b"],
                "remove": [],
                "before": ["model-a"],
                "after": ["model-a", "model-b"],
            }
        ],
        {},
        ["Hidden models: + model-b"],
    ),
    (
        "remove_only",
        [{"label": "Environment", "remove": ["API_URL"]}],
        {},
        ["Environment: \u2212 API_URL"],
    ),
    (
        "add_of_mappings",
        [{"label": "Agents", "add": [{"name": "Ana", "scope": "all"}]}],
        {},
        ["Agents: + (name: Ana, scope: all)"],
    ),
    (
        "addition_server",
        [
            {
                "label": "github",
                "addition": {
                    "kind": "server",
                    "name": "github",
                    "origin": "registry",
                    "registry_id": "io.example/github",
                    "registry_name": "",
                    "auto_approve": ["list_issues"],
                },
            },
            {"label": "mcpServers", "add": ["github"], "detail": True},
        ],
        {},
        [
            "Give the worker github. It is installed from the MCP registry "
            "(io.example/github) for this worker only. Runs without asking you: list_issues."
        ],
    ),
    (
        "addition_skill",
        [{"label": "pdf", "addition": {"kind": "skill", "name": "pdf"}}],
        {},
        ["Give the worker the pdf skill."],
    ),
    (
        "memory_rows",
        [
            {
                "field": "memory_change",
                "label": "Fact",
                "action": "delete",
                "memory_kind": "fact",
                "before": "The build uses make",
                "included": True,
                "index": 0,
            },
            {
                "field": "memory_change",
                "label": "Experience",
                "action": "edit",
                "memory_kind": "episode",
                "before": "Shipped on Friday",
                "after": "Shipped on Monday",
                "included": True,
                "index": 1,
            },
            {
                "field": "memory_change",
                "label": "Fact",
                "action": "delete",
                "memory_kind": "fact",
                "before": "Left alone",
                "included": False,
                "index": 2,
            },
        ],
        {"kind": "crewmate.memory"},
        [
            "Delete fact: The build uses make",
            "Edit experience:\nCurrent: Shipped on Friday\nNew: Shipped on Monday",
            "Unticked, so Apply leaves them as they are: 1",
        ],
    ),
    (
        "memory_send",
        [
            {
                "field": "memory_change",
                "label": "Fact",
                "action": "send",
                "memory_kind": "fact",
                "before": "Ports are bound to 0",
                "included": True,
                "index": 0,
            },
            {
                "field": "memory_change",
                "label": "Lesson",
                "action": "send",
                "memory_kind": "directive",
                "before": "Ask before a deploy",
                "included": True,
                "index": 1,
            },
        ],
        {"kind": "memory.send", "params": {"to": "Ana"}},
        ["Lesson \u00b7 Ana follows it: Ask before a deploy", "Fact: Ports are bound to 0"],
    ),
    (
        "hook_runs_in_a_bot",
        [
            {
                "field": "hook_scope_offer",
                "label": "Runs in",
                "bot": "bot-1",
                "bot_name": "Ana",
                "folder": "/work",
                "after": {"bot": "bot-1", "folder": "/work"},
            }
        ],
        {"kind": "hook.create"},
        ["Runs in: Ana and its tasks and Chats working in /work"],
    ),
    (
        "hook_runs_in_every_chat",
        [
            {
                "field": "hook_scope_offer",
                "label": "Runs in",
                "bot": "",
                "bot_name": "",
                "folder": "/work",
                "after": {"bot": "", "folder": ""},
            }
        ],
        {"kind": "hook.create"},
        ["Runs in: All chats"],
    ),
    (
        "hook_fields",
        [
            {"field": "hook_matcher", "label": "Runs before", "after": ""},
            {"field": "hook_effect", "label": "What it does", "after": "can_stop"},
            {"field": "hook_command", "label": "Command", "after": "./check.sh\n--strict"},
        ],
        {"kind": "hook.create"},
        [
            "Runs before: Every tool call",
            "What it does: Before the agent takes a step listed under \u201cRuns before\u201d",
            "Command:\n./check.sh\n--strict",
        ],
    ),
    (
        "hook_matcher_names",
        [{"field": "hook_matcher", "label": "Runs before", "after": "Bash|Write"}],
        {"kind": "hook.create"},
        ["Runs before: Bash or Write"],
    ),
    (
        # A trailing newline is not a list of tool names: the value shows as typed.
        "hook_matcher_trailing_newline",
        [{"field": "hook_matcher", "label": "Runs before", "after": "Bash|Write\n"}],
        {"kind": "hook.create"},
        ["Runs before:\nBash|Write\n"],
    ),
    (
        "heartbeat_offer",
        [
            {
                "field": "heartbeat_offer",
                "label": "Heartbeat (each run uses credits)",
                "after": True,
                "interval": 30,
                "per_day": 48,
            }
        ],
        {"kind": "crewmate.goal"},
        ["Heartbeat (each run uses credits): on. Runs about every 30 min."],
    ),
    (
        "share_offer",
        [{"field": "share_offer", "label": "Sharing", "after": True}],
        {},
        ["Sharing: on"],
    ),
    (
        "carried_avatar",
        [
            {
                "field": "carried_avatar",
                "label": "Picture",
                "after": {"sha256": "ab", "size": 9, "type": "png"},
            }
        ],
        {},
        ["Picture: png picture"],
    ),
    (
        "revision_numbers",
        [{"label": "Revision", "before": 3, "after": 4}],
        {},
        ["Revision: 3 \u2192 4"],
    ),
    (
        "left_out_codes",
        [{"field": "not_imported", "label": "Left out", "after": ["crons", "avatar"]}],
        {},
        ["Left out: Scheduled jobs, Picture"],
    ),
    (
        "imported_crons",
        [
            {
                "field": "import_crons",
                "label": "Schedule",
                "after": [
                    {
                        "name": "Daily digest",
                        "cron_expr": "0 9 * * *",
                        "message": "Send the digest",
                        "timezone": "UTC",
                    }
                ],
            }
        ],
        {},
        ["Daily digest: ", "(0 9 * * *) (arrives paused)\nSend the digest\ntime zone UTC"],
    ),
    (
        "carried_files",
        [
            {
                "field": "carried_scripts",
                "label": "Scripts",
                "after": [{"file": "a.py", "sha256": "1", "size": 2}],
            },
            {
                "field": "carried_skills",
                "label": "Skills",
                "after": [{"name": "pdf", "files": ["a", "b"]}],
            },
            {
                "field": "import_skills",
                "label": "App skills",
                "after": [{"name": "notes", "source": "app:notes"}],
            },
        ],
        {},
        ["Scripts: a.py", "Skills: pdf (files: 2)", "App skills: notes (from the notes app)"],
    ),
    (
        "template_auto_approve",
        [
            {
                "field": "template_auto_approve",
                "label": "Your bots use these unasked",
                "after": [
                    {"name": "github", "host": "api.example.com"},
                    {"name": "local", "command": "npx tool"},
                ],
            }
        ],
        {},
        [
            "Your bots use these unasked: github: reaches the service at api.example.com; "
            "local: runs npx tool on this computer"
        ],
    ),
    (
        "goal_number",
        [{"field": "goal", "label": "Goal", "number": 2, "before": None, "after": "Ship it"}],
        {},
        ["Goal 2: Ship it"],
    ),
    (
        "one_shot_when",
        [{"label": "When", "after": "2026-12-30 09:00", "once": True, "timezone": "UTC"}],
        {},
        ["When: 2026-12-30 09:00 (UTC)"],
    ),
    (
        "approval_mode",
        [
            {
                "field": "approval_mode",
                "label": "Approval mode",
                "before": "normal",
                "after": "trust",
            }
        ],
        {},
        ["Approval mode:\nNormal \u2192 Trust\nWorks in its chat without asking you first."],
    ),
    (
        "plain_values",
        [
            {"label": "Verbosity", "before": "standard", "after": "brief"},
            {"label": "Enabled", "before": False, "after": True},
            {"label": "Server", "after": {"command": "npx", "args": ["tool", "--quiet"]}},
        ],
        {},
        [
            "Verbosity: standard \u2192 brief",
            "Enabled: off \u2192 on",
            "Server: command: npx, args: tool, --quiet",
        ],
    ),
]


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
@pytest.mark.parametrize(
    "changes,extra,expected", [s[1:] for s in SHAPES], ids=[s[0] for s in SHAPES]
)
def test_every_row_shape_reads_whole_beside_its_buttons(platform, changes, extra, expected) -> None:
    drawn = _draw(_card(changes, **extra), platform)
    shown = _shown(drawn, platform)

    for line in expected:
        assert line in shown
    assert "{" not in shown and "not set" not in shown
    assert drawn.ops == {"apply", "decline"}


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_a_memory_row_apply_leaves_alone_is_not_shown(platform) -> None:
    changes, extra, _expected = SHAPES[[s[0] for s in SHAPES].index("memory_rows")][1:]

    assert "Left alone" not in _shown(_draw(_card(changes, **extra), platform), platform)


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
def test_rows_kept_behind_details_are_left_to_the_dashboard(platform) -> None:
    changes, _extra, _expected = SHAPES[[s[0] for s in SHAPES].index("addition_server")][1:]

    shown = _shown(_draw(_card(changes), platform), platform)

    assert "mcpServers" not in shown
    assert "More details: Open in dashboard" in shown


@pytest.mark.parametrize("platform", PLATFORMS, ids=lambda p: p.value)
@pytest.mark.parametrize("status", ["pending", "applied"])
def test_a_card_whose_rows_do_not_fit_has_no_buttons(platform, status) -> None:
    long_command = "\n".join(f"step {n}: " + "x" * 70 for n in range(50))
    card = _card(
        [
            {"field": "hook_command", "label": "Command", "after": long_command},
            {"label": "Verbosity", "before": "standard", "after": "brief"},
        ],
        status=status,
        plan={
            "apply": [{"method": "PATCH", "path": "/api/config/kirocrew", "body": {}}],
            "undo": [{"method": "PATCH", "path": "/api/config/kirocrew", "body": {}}],
        },
    )
    assert change_card_channel.ops_for(card)

    drawn = _draw(card, platform)
    shown = _shown(drawn, platform)

    assert drawn.ops == frozenset()
    if platform is Platform.SLACK:
        assert not [b for b in drawn.rendered.blocks if b["type"] == "actions"]
    else:
        assert drawn.rendered.components == []
    assert "This card is too long to show here: " in shown
    assert "Open in dashboard" in shown
    assert long_command not in shown
