"""``recommendation_propose`` on ``kirocrew-mate``: its listing and its call.

Its own module, loaded only while the ``bot_recommendations`` Feature Preview is on
(listing) or for a call, so a Bot without the preview loads none of it, as the
decision card tools are kept (:mod:`kiro_crew.mcp_mate_decision_cards`). The gateway
checks every candidate (:mod:`kiro_crew.member_recommendations`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_mate_tool_list as _own


def definition() -> dict[str, Any]:
    """``recommendation_propose``: listed only while its Feature Preview is on.

    The candidate shape is the stable contract the gateway checks
    (``member_recommendations.clean_candidate``); its limits are spelled out here so
    the listing loads nothing of the store.
    """
    return {
        "name": "recommendation_propose",
        "description": _own.OWN_CHAT_ONLY
        + (
            "On a Heartbeat wake, when a next step for your owner meets the rules "
            "below, call it once with up to 5 candidates; your Heartbeat must be on. "
            "Kiro Crew opens a short ask on some wakes (at most one per 4 hours); "
            "outside an open ask nothing is saved, and the answer says so. It keeps "
            "at most 3, only those it checks as high confidence: every evidence "
            "pointer must be a goal, key result or work item of your own (ids from "
            "goal_read and your work ledger), at least 2 of them, one touched in the "
            "last 7 days, and each still true now (a key result still short of its "
            "target, a work item still open). One it drops is never shown, so send "
            "only what you would stand behind, and none when nothing qualifies. The "
            "answer names each candidate as kept, merged or dropped, with the rule it "
            "failed. Kept ones wait in the Recommendations tab of your profile for "
            "your owner to accept, put off or dismiss; accepting sends the prompt to "
            "you as your owner's message. Do not mention the call in the chat."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "candidates": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 5,
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "enum": ["task", "automate", "tidy"]},
                            "title": {"type": "string", "minLength": 1, "maxLength": 120},
                            "why": {"type": "string", "minLength": 1, "maxLength": 600},
                            "prompt": {"type": "string", "minLength": 1, "maxLength": 2000},
                            "done_when": {"type": "string", "minLength": 1, "maxLength": 300},
                            "effort": {"type": "string", "enum": ["small", "medium", "large"]},
                            "goal_ref": {"type": "string", "minLength": 1, "maxLength": 64},
                            "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                            "evidence": {
                                "type": "array",
                                "minItems": 2,
                                "maxItems": 6,
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "kind": {
                                            "type": "string",
                                            "enum": ["goal", "key_result", "work_item"],
                                        },
                                        "id": {"type": "string", "minLength": 1, "maxLength": 64},
                                    },
                                    "required": ["kind", "id"],
                                    "additionalProperties": False,
                                },
                            },
                        },
                        "required": [
                            "kind",
                            "title",
                            "why",
                            "prompt",
                            "done_when",
                            "confidence",
                            "evidence",
                        ],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["candidates"],
            "additionalProperties": False,
        },
    }


def call(
    args: dict[str, Any],
    sk: str,
    post: Callable[..., dict[str, Any]],
    write_refused: Callable[[str, dict[str, Any], str, str], str | None],
    render: Callable[[dict[str, Any]], str],
) -> str:
    """One ``recommendation_propose`` call, answered for the Bot."""
    d = post(
        "/api/member/self/recommendations/propose",
        {"candidates": args.get("candidates")},
        session_key=sk,
    )
    refused = write_refused(
        "recommendation_propose",
        d,
        "No recommendation was saved; do not say one was.",
        "A second call in one ask is refused; wait for the next Heartbeat wake.",
    )
    if refused:
        return refused
    kept = d.get("kept") or []
    return render(
        {
            **d,
            "next": (
                f"{len(kept)} kept for your owner to review"
                if kept
                else (
                    "Merged into existing recommendations"
                    if d.get("merged")
                    else "None qualified; nothing is shown"
                )
            )
            + ". Say nothing about it in the chat.",
        }
    )
