"""Every route that writes to one chat, sorted by what it can do to a card answer's row.

A decision card's answer row is the gateway's words (``card_answer_rewrite_refusal``).
A route that replaces a user row's words, or cuts the chat at one to send others, asks
that refusal before any change; one that runs the same row again unchanged leaves the
card alone. A route added under ``/api/chat/slots/{slot}/`` or a ``/v1`` chat path that
is not sorted here fails this file until someone decides which it is.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

from kiro_crew.dashboard import chat
from kiro_crew.dashboard.crew_api_chat_names import CHAT_PATH
from kiro_crew.dashboard.crew_api_chat_names import MESSAGES_PATH as CHAT_MESSAGES_PATH
from kiro_crew.dashboard.crew_api_chat_names import PATH as CHATS_PATH

SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"

#: Replace a user row's words, or cut the chat there and send other words.
REWRITES = {"/edit-resend": "api_chat_slot_edit_resend", "/rewind": "api_chat_slot_rewind"}
#: Run a user row again with its words unchanged; the card is neither reopened nor
#: settled again, since only a send writes an answer row.
RERUNS_SAME = {"/regenerate", "/repair-images"}
#: A queued entry, not a row: its own ``409 queue_item_card_answer``.
QUEUE_EDIT = {"/queue/{queue_id}", "/queue/{queue_id}/editing"}
#: A steer taken back: a card's answer is never marked retractable (``chat_delivery``).
STEER_TAKE_BACK = {"/steers/{mid}/retract"}
#: Never change a user row's words.
NO_REWRITE = {
    *("/agent", "/approve", "/approve-for-me", "/auto-mode", "/autocompact", "/color"),
    *("/context", "/continue", "/discard", "/drop", "/end-wait", "/fast", "/folder"),
    *("/followup", "/fork", "/generate-title", "/interrupt", "/merge-back", "/mirror-link"),
    *("/mirror-pause", "/mirror-unlink", "/mode", "/model", "/muted", "/mutes-opened"),
    *("/note", "/pin", "/project", "/promote", "/queue/order", "/reload", "/resume"),
    *("/side/close", "/side/open", "/side/stop", "/side/turn", "/slack-link"),
    *("/slack-pause", "/slack-unlink", "/steering", "/stop", "/summary"),
    *("/switch-variant", "/tags", "/title", "/todo", "/turn-timeout", "/ultracode"),
    *("/work-item", "/workspace", "/background-tasks/cancel-all", "/background-tasks/move"),
    *("/background-tasks/{task_id}/cancel", "/crew-workers/pause", "/crew-workers/resume"),
    *("/crew-workers/{worker}/approve", "/crew-workers/{worker}/steer", "/elicitation"),
    *("/environment", "/environment/file", "/limit-continue", "/merge-back/draft"),
    *("/question/answer", "/question/dismiss", "/question/steer", "/reasoning-effort"),
    *("/reset-conversation", "/side/queue/{queue_id}", "/source-links-off", "/terminal-run"),
    *("/start-now", "/workflow-launch"),
}
#: ``/v1`` chat writes: a title or model change, a new chat, a new message.
V1_NO_REWRITE = {CHAT_PATH, CHATS_PATH, CHAT_MESSAGES_PATH}

_SLOT_WRITE = re.compile(r'add_(?:post|patch|put)\(\s*"/api/chat/slots/\{slot\}(/[^"]*)"')
_V1_WRITE = re.compile(r"add_(?:post|patch|put)\(\s*(CHAT_PATH|CHATS_PATH|CHAT_MESSAGES_PATH)\b")


def _registered(pattern: re.Pattern[str]) -> set[str]:
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        found.update(pattern.findall(path.read_text(encoding="utf-8")))
    return found


def test_every_slot_write_route_is_sorted() -> None:
    sorted_routes = set(REWRITES) | RERUNS_SAME | QUEUE_EDIT | STEER_TAKE_BACK | NO_REWRITE
    assert _registered(_SLOT_WRITE) == sorted_routes


def test_every_v1_chat_write_route_is_sorted() -> None:
    names = {"CHAT_PATH": CHAT_PATH, "CHATS_PATH": CHATS_PATH}
    names["CHAT_MESSAGES_PATH"] = CHAT_MESSAGES_PATH
    assert {names[n] for n in _registered(_V1_WRITE)} == V1_NO_REWRITE


def test_every_rewriting_route_asks_the_card_answer_refusal() -> None:
    for handler in REWRITES.values():
        assert "card_answer_rewrite_refusal(" in inspect.getsource(getattr(chat, handler))
