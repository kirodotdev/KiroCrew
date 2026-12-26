"""Reusable Block Kit builders for KiroCrew slash commands.

All functions return raw Block Kit dicts (no slack_sdk dependency).
Action IDs follow the mc_<command>_<action>[_<id>] convention.
"""

from __future__ import annotations

import json

from kiro_crew.messaging.cards import (
    Actions,
    Button,
    Card,
    Context,
    Fit,
    Platform,
    Section,
    Text,
    render,
)
from kiro_crew.slack.format import LINK_DASHBOARD_ACTION

_MAX_MSG_CHARS = 4000
_MAX_MESSAGES = 5
_SLACK_TEXT_LIMIT = 3000
# Slack allows 50 blocks per message; the remove handler appends a context
# note, so a list shows header + 48 rows, or header + 47 rows + "and N more".
_MAX_LIST_ROWS = 47
# Slack's cap on a plain_text_input initial_value.
_MODAL_INPUT_MAX = 3000


def _capped_rows(ids: list[str]) -> list[str]:
    """Sorted rows to show: all through 48 (they fit with the note), else 47."""
    rows = sorted(ids)
    return rows if len(rows) <= _MAX_LIST_ROWS + 1 else rows[:_MAX_LIST_ROWS]


def _more_row(hidden: int) -> dict:
    return {
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": f"_…and {hidden} more_"}],
    }


def _msg_elements(messages: list[dict]) -> list[dict]:
    """Build rich_text_list elements from session messages."""
    from kiro_crew.security import redact_and_truncate

    items: list[dict] = []
    for msg in messages[-_MAX_MESSAGES:]:
        role = msg.get("role", "user")
        emoji = "robot_face" if role == "assistant" else "bust_in_silhouette"
        text = redact_and_truncate(msg.get("content") or "", max_chars=_MAX_MSG_CHARS)
        items.append(
            {
                "type": "rich_text_section",
                "elements": [
                    {"type": "emoji", "name": emoji},
                    {"type": "text", "text": f" {text}"},
                ],
            }
        )
    return items


def session_task_card(
    idx: int,
    key: str,
    title: str,
    agent: str,
    status: str,
    messages: list[dict],
) -> list[dict]:
    """Task card block + resume button for a session."""
    if status == "active":
        emoji, card_status = "🟢", "in_progress"
    elif status == "paused":
        emoji, card_status = "⏸️", "complete"
    elif status == "ended":
        # Only reachable when a caller asked for dismissed rows, so the glyph
        # has to separate "you ended this one" from a merely idle row —
        # otherwise the opt-in shows the two as the same thing.
        emoji, card_status = "🛑", "complete"
    else:
        emoji, card_status = "⚫", "complete"

    items = _msg_elements(messages)
    card: dict = {
        "type": "task_card",
        "task_id": f"session_{idx}",
        "title": f"{emoji} {title} — {agent or 'kirocrew'} agent",
        "status": card_status,
    }
    if items:
        card["details"] = {
            "type": "rich_text",
            "elements": [
                {
                    "type": "rich_text_list",
                    "style": "bullet",
                    "elements": items,
                }
            ],
        }
    blocks: list[dict] = [
        card,
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "▶️ Resume"},
                    "action_id": f"mc_session_resume_{key}",
                    "value": json.dumps({"key": key, "title": title}),
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "⏹️ End"},
                    "action_id": f"mc_session_end_{key}",
                    "value": key,
                    "style": "danger",
                },
            ],
        },
    ]
    return blocks


def command_hint_block(command: str, description: str) -> dict:
    """Single section block showing a command and its description."""
    return {
        "type": "section",
        "text": {"type": "mrkdwn", "text": f"`{command}` — {description}"},
    }


def dashboard_link_block(url: str, link_mins: int, session_mins: int) -> list[dict]:
    """Section with clickable dashboard link and expiry info."""
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"🔗 <{url}|*Open Dashboard*>\n"
                    f"⏱ Click within {link_mins}m · session lasts {session_mins}m"
                ),
            },
        },
    ]


def deprecation_warning_block(old_cmd: str, new_cmd: str) -> dict:
    """Context block warning that a bang command is deprecated."""
    return {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": f"⚠️ `{old_cmd}` is deprecated. Use `{new_cmd}` instead.",
            }
        ],
    }


def voice_config_modal(
    tts_enabled: bool = False,
    auto_speak: bool = False,
    voice: str = "Ruth",
    engine: str = "generative",
    speed: str = "100%",
    pitch: str = "+0%",
    aws_profile: str = "",
    region: str = "",
) -> dict:
    """Modal view for voice/TTS configuration (callback_id: mc_voice_config)."""
    voices = [
        ("Ruth", "Ruth (US F)"),
        ("Matthew", "Matthew (US M)"),
        ("Arthur", "Arthur (UK M)"),
        ("Brian", "Brian (UK M)"),
        ("Amy", "Amy (UK F)"),
        ("Joanna", "Joanna (US F)"),
        ("Stephen", "Stephen (US M)"),
        ("Gregory", "Gregory (US M)"),
        ("Danielle", "Danielle (US F)"),
    ]
    engines = [
        ("generative", "Generative"),
        ("neural", "Neural"),
        ("long-form", "Long-form"),
        ("standard", "Standard"),
    ]
    speeds = ["80%", "90%", "95%", "100%", "110%", "120%", "130%", "150%"]
    pitches = ["-20%", "-10%", "-5%", "+0%", "+5%", "+10%", "+20%"]

    def _opts(pairs: list) -> list[dict]:
        return [{"text": {"type": "plain_text", "text": l}, "value": v} for v, l in pairs]

    def _str_opts(vals: list[str]) -> list[dict]:
        return [{"text": {"type": "plain_text", "text": v}, "value": v} for v in vals]

    def _initial(opts: list[dict], val: str, fallback: int = 0) -> dict:
        return next((o for o in opts if o["value"] == val), opts[fallback])

    voice_opts = _opts(voices)
    engine_opts = _opts(engines)
    speed_opts = _str_opts(speeds)
    pitch_opts = _str_opts(pitches)

    _enabled_opt = {
        "text": {"type": "plain_text", "text": "Enable TTS voice replies"},
        "value": "enabled",
    }
    _auto_opt = {
        "text": {"type": "plain_text", "text": "Auto-speak every response"},
        "value": "auto_speak",
    }

    initial_checks = []
    if tts_enabled:
        initial_checks.append(_enabled_opt)
    if auto_speak:
        initial_checks.append(_auto_opt)

    blocks: list[dict] = [
        {
            "type": "input",
            "block_id": "tts_enabled_block",
            "optional": True,
            "element": {
                "type": "checkboxes",
                "action_id": "mc_voice_tts_enabled",
                "options": [_enabled_opt, _auto_opt],
                **({"initial_options": initial_checks} if initial_checks else {}),
            },
            "label": {"type": "plain_text", "text": "Text-to-Speech"},
        },
        {
            "type": "input",
            "block_id": "voice_block",
            "element": {
                "type": "static_select",
                "action_id": "mc_voice_voice",
                "options": voice_opts,
                "initial_option": _initial(voice_opts, voice),
            },
            "label": {"type": "plain_text", "text": "Voice"},
        },
        {
            "type": "input",
            "block_id": "engine_block",
            "element": {
                "type": "static_select",
                "action_id": "mc_voice_engine",
                "options": engine_opts,
                "initial_option": _initial(engine_opts, engine),
            },
            "label": {"type": "plain_text", "text": "Engine"},
        },
        {
            "type": "input",
            "block_id": "speed_block",
            "element": {
                "type": "static_select",
                "action_id": "mc_voice_speed",
                "options": speed_opts,
                "initial_option": _initial(speed_opts, speed, 3),
            },
            "label": {"type": "plain_text", "text": "Speed"},
        },
        {
            "type": "input",
            "block_id": "pitch_block",
            "element": {
                "type": "static_select",
                "action_id": "mc_voice_pitch",
                "options": pitch_opts,
                "initial_option": _initial(pitch_opts, pitch, 3),
            },
            "label": {"type": "plain_text", "text": "Pitch"},
        },
        {
            "type": "input",
            "block_id": "profile_block",
            "optional": True,
            "element": {
                "type": "plain_text_input",
                "action_id": "mc_voice_profile",
                "placeholder": {"type": "plain_text", "text": "default"},
                **({"initial_value": aws_profile} if aws_profile else {}),
            },
            "label": {"type": "plain_text", "text": "AWS Profile"},
        },
        {
            "type": "input",
            "block_id": "region_block",
            "optional": True,
            "element": {
                "type": "plain_text_input",
                "action_id": "mc_voice_region",
                "placeholder": {"type": "plain_text", "text": "us-east-1"},
                **({"initial_value": region} if region else {}),
            },
            "label": {"type": "plain_text", "text": "AWS Region"},
        },
    ]

    return {
        "type": "modal",
        "callback_id": "mc_voice_config",
        "title": {"type": "plain_text", "text": "Voice Settings"},
        "submit": {"type": "plain_text", "text": "Save"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": blocks,
    }


def allowlist_list_block(user_ids: list[str]) -> list[dict]:
    """List allowed users with per-user remove buttons."""
    if not user_ids:
        return [
            {"type": "section", "text": {"type": "mrkdwn", "text": "_No users on the allowlist._"}}
        ]
    blocks: list[dict] = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Allowlist* ({len(user_ids)} users)"},
        },
    ]
    for uid in _capped_rows(user_ids):
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"<@{uid}>"},
                "accessory": {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "🚫 Remove"},
                    "action_id": f"mc_allowlist_remove_{uid}",
                    "value": uid,
                    "style": "danger",
                },
            }
        )
    if len(user_ids) > _MAX_LIST_ROWS + 1:
        blocks.append(_more_row(len(user_ids) - _MAX_LIST_ROWS))
    return blocks


def channel_list_block(channel_ids: list[str]) -> list[dict]:
    """List tracked channels with per-channel remove buttons."""
    if not channel_ids:
        return [{"type": "section", "text": {"type": "mrkdwn", "text": "_No tracked channels._"}}]
    blocks: list[dict] = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Tracked Channels* ({len(channel_ids)})"},
        },
    ]
    for cid in _capped_rows(channel_ids):
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"<#{cid}>"},
                "accessory": {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "🚫 Remove"},
                    "action_id": f"mc_channel_remove_{cid}",
                    "value": cid,
                    "style": "danger",
                },
            }
        )
    if len(channel_ids) > _MAX_LIST_ROWS + 1:
        blocks.append(_more_row(len(channel_ids) - _MAX_LIST_ROWS))
    return blocks


# ---------------------------------------------------------------------------
# Channels management modal
# ---------------------------------------------------------------------------

_ACTIVATION_OPTIONS = [
    ("always", "⚡ always", "Respond to every message"),
    ("mention", "🔔 mention", "Only when @mentioned"),
    ("observe", "👀 observe", "Record all, respond when @mentioned"),
    ("review", "📋 review", "Draft for approval before posting"),
    ("off", "🔇 off", "Ignore completely"),
]


def channels_modal(
    channels: list[dict],
    agent_names: list[str] | None = None,
) -> dict:
    """Modal for managing tracked channels with per-channel activation and agent.

    *channels*: ``[{"channel_id": "C...", "activation": "mention", "agent": ""}, ...]``
    *agent_names*: available agent names from ~/.kiro/agents/
    """
    blocks: list[dict] = []
    agents = agent_names or []

    if not channels:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "_No tracked channels yet._"},
            }
        )
    else:
        for ch in channels:
            cid = ch["channel_id"]
            cur = ch.get("activation", "mention")
            cur_agent = ch.get("agent", "")
            # Row 1: channel name + remove button
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"<#{cid}>"},
                    "accessory": {
                        "type": "button",
                        "action_id": f"mc_ch_remove_{cid}",
                        "text": {"type": "plain_text", "text": "✕ Remove"},
                        "style": "danger",
                        "value": cid,
                        "confirm": {
                            "title": {"type": "plain_text", "text": "Remove channel?"},
                            "text": {"type": "mrkdwn", "text": f"Stop tracking <#{cid}>?"},
                            "confirm": {"type": "plain_text", "text": "Remove"},
                            "deny": {"type": "plain_text", "text": "Cancel"},
                        },
                    },
                }
            )
            # Row 2: activation mode + agent selector
            opts = [
                {
                    "text": {"type": "plain_text", "text": label},
                    "description": {"type": "plain_text", "text": desc},
                    "value": val,
                }
                for val, label, desc in _ACTIVATION_OPTIONS
            ]
            initial = next((o for o in opts if o["value"] == cur), opts[1])
            elements: list[dict] = [
                {
                    "type": "static_select",
                    "action_id": f"mc_ch_activation_{cid}",
                    "initial_option": initial,
                    "options": opts,
                }
            ]
            if agents:
                agent_opts = [
                    {"text": {"type": "plain_text", "text": "🤖 default"}, "value": "__default__"},
                ] + [{"text": {"type": "plain_text", "text": n[:75]}, "value": n} for n in agents]
                agent_initial = next(
                    (o for o in agent_opts if o["value"] == (cur_agent or "__default__")),
                    agent_opts[0],
                )
                elements.append(
                    {
                        "type": "static_select",
                        "action_id": f"mc_ch_agent_{cid}",
                        "initial_option": agent_initial,
                        "options": agent_opts,
                    }
                )
            blocks.append(
                {
                    "type": "actions",
                    "block_id": f"mc_ch_actions_{cid}",
                    "elements": elements,
                }
            )
            blocks.append({"type": "divider"})

    # Add channel picker at the bottom (conversations_select includes private channels)
    blocks.append(
        {
            "type": "actions",
            "block_id": "mc_ch_add_block",
            "elements": [
                {
                    "type": "conversations_select",
                    "action_id": "mc_ch_add",
                    "placeholder": {"type": "plain_text", "text": "➕ Add a channel…"},
                    "filter": {
                        "include": ["public", "private"],
                        "exclude_bot_users": True,
                        "exclude_external_shared_channels": True,
                    },
                }
            ],
        }
    )

    return {
        "type": "modal",
        "callback_id": "mc_channels_modal",
        "title": {"type": "plain_text", "text": "Tracked Channels"},
        "blocks": blocks,
    }


# ---------------------------------------------------------------------------
# Review mode: ephemeral draft blocks + edit modal
# ---------------------------------------------------------------------------

# Action ID prefix for review mode buttons
REVIEW_ACTION_APPROVE = "mc_review_approve"
REVIEW_ACTION_EDIT = "mc_review_edit"
REVIEW_ACTION_REVISE = "mc_review_revise"
REVIEW_ACTION_CANCEL = "mc_review_cancel"


def _slack_blocks(card: Card) -> list[dict]:
    return render(card, Platform.SLACK).blocks


# The four Stop and working cards hold constant text, declared Fit.REFUSE: it is
# far under every Slack cap. Their only variable input is the session key, in the
# ids and the button value. A session key has no length bound, so those declare
# Fit.KEEP: an over-cap key goes out unchanged, as the hand-built payload did, and
# Slack answers it the same way. A builder never raises where it returned blocks.


def build_stopping_blocks(session_key: str) -> list[dict]:
    """Ephemeral 'Stopping…' message with a Kill Now escalation button."""
    return _slack_blocks(
        Card(
            body=(
                Section(
                    text=Text(
                        ("⏹  **Stopping…**\nCooperative cancel in progress.",),
                        fit=Fit.REFUSE,
                    )
                ),
                Actions(
                    buttons=(
                        Button(
                            label="Kill Now",
                            action_id="stop_kill_now",
                            value=session_key,
                            style="danger",
                            fit=Fit.KEEP,
                        ),
                    ),
                    id=f"stop-actions-{session_key}",
                    fit=Fit.KEEP,
                ),
            )
        )
    )


def build_stopped_blocks() -> list[dict]:
    """Resolved ephemeral: cooperative cancel succeeded."""
    return _slack_blocks(Card(body=(Section(text=Text(("⏹  **[Stopped]**",), fit=Fit.REFUSE)),)))


def build_stop_failed_blocks() -> list[dict]:
    """Resolved ephemeral: cooperative cancel failed, session was hard-killed."""
    return _slack_blocks(
        Card(body=(Section(text=Text(("⛔  **[Stop Failed, Session Reset]**",), fit=Fit.REFUSE)),))
    )


def build_working_blocks(session_key: str, *, include_dashboard_link: bool = False) -> list[dict]:
    """Inline 'working' message with a Stop button shown during execution.

    ``include_dashboard_link`` also adds the "Link to Dashboard" button, so a
    long turn can be linked to a dashboard session the moment it starts instead
    of only from the timing footer at turn end. The caller applies the same gate
    the footer uses (threaded, not already linked, dashboard present); this
    builder just renders what it is told. That button is the one
    ``format.build_link_dashboard_button`` builds: constant, with no value.
    """
    buttons = [
        Button(
            label="⏹ Stop",
            action_id=f"mc_inline_stop_{session_key}",
            value=session_key,
            style="danger",
            fit=Fit.KEEP,
        )
    ]
    if include_dashboard_link:
        buttons.append(
            Button(label="Link to Dashboard", action_id=LINK_DASHBOARD_ACTION, fit=Fit.REFUSE)
        )
    return _slack_blocks(
        Card(
            body=(
                Context(items=(Text(("⏳ _Working…_",), fit=Fit.REFUSE),)),
                Actions(buttons=tuple(buttons)),
            )
        )
    )


def review_draft_blocks(draft_text: str, draft_key: str) -> list[dict]:
    """Build Block Kit blocks for an ephemeral review-mode draft.

    The *draft_key* (channel|thread_ts|uuid) is encoded in button values so the
    interaction handler can look up the draft and know where to post.
    """
    display = draft_text[:2950] + "…" if len(draft_text) > _SLACK_TEXT_LIMIT else draft_text
    return [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "📝 *Draft response:*"},
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": display},
        },
        {"type": "divider"},
        {
            "type": "actions",
            "block_id": "mc_review_actions",
            "elements": [
                {
                    "type": "button",
                    "action_id": REVIEW_ACTION_APPROVE,
                    "text": {"type": "plain_text", "text": "✅ Approve"},
                    "style": "primary",
                    "value": draft_key,
                },
                {
                    "type": "button",
                    "action_id": REVIEW_ACTION_EDIT,
                    "text": {"type": "plain_text", "text": "✏️ Manual Override"},
                    "value": draft_key,
                },
                {
                    "type": "button",
                    "action_id": REVIEW_ACTION_REVISE,
                    "text": {"type": "plain_text", "text": "🤖 Refine with AI"},
                    "value": draft_key,
                },
                {
                    "type": "button",
                    "action_id": REVIEW_ACTION_CANCEL,
                    "text": {"type": "plain_text", "text": "❌ Cancel"},
                    "style": "danger",
                    "value": draft_key,
                },
            ],
        },
    ]


def review_edit_modal(draft_text: str, draft_key: str) -> dict:
    """Modal for editing a review-mode draft before posting.

    Slack caps ``initial_value`` at 3000 characters, so a longer draft is cut and
    the input says so: the edit posts what the input holds.
    """
    cut = len(draft_text) > _MODAL_INPUT_MAX
    return {
        "type": "modal",
        "callback_id": "mc_review_edit_submit",
        "private_metadata": draft_key,
        "title": {"type": "plain_text", "text": "Manual Override"},
        "submit": {"type": "plain_text", "text": "Post"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "input",
                "block_id": "mc_review_edit_block",
                "label": {"type": "plain_text", "text": "Response"},
                **(
                    {
                        "hint": {
                            "type": "plain_text",
                            "text": f"The draft is {len(draft_text)} characters long; only the "
                            f"first {_MODAL_INPUT_MAX} are shown, and the rest is dropped on post.",
                        }
                    }
                    if cut
                    else {}
                ),
                "element": {
                    "type": "plain_text_input",
                    "action_id": "mc_review_edit_input",
                    "multiline": True,
                    "initial_value": draft_text[:_MODAL_INPUT_MAX],
                },
            }
        ],
    }


def review_revise_modal(draft_key: str) -> dict:
    """Modal for providing LLM feedback to revise a review-mode draft."""
    return {
        "type": "modal",
        "callback_id": "mc_review_revise_submit",
        "private_metadata": draft_key,
        "title": {"type": "plain_text", "text": "Refine with AI"},
        "submit": {"type": "plain_text", "text": "Revise"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "input",
                "block_id": "mc_review_revise_block",
                "label": {"type": "plain_text", "text": "What should I change?"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "mc_review_revise_input",
                    "multiline": True,
                    "placeholder": {
                        "type": "plain_text",
                        "text": "e.g. make it shorter, add timeline dates, softer tone...",
                    },
                },
            }
        ],
    }
