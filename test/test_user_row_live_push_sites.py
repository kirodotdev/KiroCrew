"""Every production append of a ``user`` row that an open chat is not pushed, with why.

``_ChatSlot.append("user", ...)`` sends the row to an open chat only with
``broadcast_user=True``: by default a composer is taken to have drawn it already.
That holds only for a message typed in this dashboard. A row another sender writes
(an app, a Crew API or OpenAI-compatible caller, a schedule run, a restart note)
reaches an open chat only after a reload unless it is pushed, through
``append_and_surface(..., broadcast_user=True)``.

This registry is the guard. It walks ``src/kiro_crew`` for every call whose first
argument is the literal ``"user"`` and that names a row's content, ``x.append(...)``
or ``append_and_surface(state, slot, ...)``, charged to its innermost enclosing
function. A call that pushes the row (``broadcast_user=True``) needs no entry. Every
other call is pinned here with the reason no open chat needs it pushed, so a new
site fails until its author decides.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

import kiro_crew

#: Directories under ``src/kiro_crew`` that hold tests or test helpers.
_SKIP_DIRS = frozenset({"tests", "container_tests", "testing"})

#: (module relative to src/kiro_crew, innermost function) -> why it is not pushed.
NOT_PUSHED: dict[tuple[str, str], str] = {
    ("dashboard/channel_slots.py", "project_channel_turn_live"): (
        "caller's choice: broadcast_user is the caller's argument; Discord and Telegram "
        "pass True"
    ),
    ("dashboard/chat_api/chat_send.py", "_api_chat_send"): (
        "drawn: the dashboard composer that sent it drew it, and a correlated send is "
        "echoed to every pane by its sendId"
    ),
    ("dashboard/decision_cards_gate.py", "append_answer_row"): (
        "drawn: a decision-card answer's row, appended only by _api_chat_send, which "
        "then sends it like its other user rows (_publish_user_row)"
    ),
    ("dashboard/chat_delivery.py", "steer_into_running_turn"): (
        "drawn: the steer_push frame sent right after the row draws it in every open chat"
    ),
    ("dashboard/chat_regenerate.py", "api_chat_slot_edit_resend"): (
        "never shown: a prospective copy of the slot the edit checks, not a live window"
    ),
    ("dashboard/chat_rewind.py", "api_chat_slot_rewind"): (
        "never shown: a prospective copy of the slot the rewind checks, not a live window"
    ),
    ("dashboard/crew_api_bot_wake.py", "_new_slot"): (
        "no open chat: a wake's own slot, exempt from the dashboard cards "
        "(_dashboard_card_exempt) and removed when its turn ends"
    ),
    ("dashboard/crew_api_responses.py", "_run"): (
        "no open chat: one request's own resp- slot (_dashboard_card_exempt), removed "
        "when the request returns"
    ),
    ("dashboard/crew_api_responses.py", "_start_nudge"): (
        "no open chat: the same one-request slot _run made (_dashboard_card_exempt)"
    ),
    ("dashboard/crew_api_schedule_runs.py", "_turn"): (
        "no open chat: one run's own resp- slot (_dashboard_card_exempt), removed when "
        "the run ends"
    ),
    ("dashboard/openai_compat.py", "api_completions"): (
        "no open chat: the unpushed append is for a slot this request made (no chat "
        "named, or a new one); a named existing chat is pushed"
    ),
    ("dashboard/handlers/taskrunner.py", "api_taskrunner_to_chat"): (
        "drawn on open: a fresh plan or review tab; the caller opens it from this "
        "response and reads the row from slot detail"
    ),
    ("slack/handler_runtime/finalize.py", "_mirror_to_dashboard"): (
        "drawn: the function sends the row to the open chat itself through " "slot._on_message"
    ),
}


def _func_name(stack: list[ast.AST]) -> str:
    for node in reversed(stack):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node.name
    return "<module>"


def _user_row_call(node: ast.Call) -> bool:
    """A call that appends a ``user`` row: ``x.append("user", content, ...)``."""
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "append":
        args = node.args
    elif isinstance(func, ast.Name) and func.id == "append_and_surface":
        args = node.args[2:]
    else:
        return False
    return len(args) >= 2 and isinstance(args[0], ast.Constant) and args[0].value == "user"


def _pushes(node: ast.Call) -> bool:
    return any(
        kw.arg == "broadcast_user" and isinstance(kw.value, ast.Constant) and kw.value.value is True
        for kw in node.keywords
    )


def _sites() -> dict[tuple[str, str], bool]:
    """(module, function) -> whether every user-row append there pushes the row."""
    root = Path(kiro_crew.__file__).parent
    found: dict[tuple[str, str], bool] = {}
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if _SKIP_DIRS.intersection(rel.parts):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        stack: list[ast.AST] = []

        def visit(node: ast.AST, rel: Path = rel) -> None:
            stack.append(node)
            if isinstance(node, ast.Call) and _user_row_call(node):
                key = (rel.as_posix(), _func_name(stack))
                found[key] = found.get(key, True) and _pushes(node)
            for child in ast.iter_child_nodes(node):
                visit(child)
            stack.pop()

        visit(tree)
    return found


class TestUserRowLivePushSites(unittest.TestCase):
    def test_every_unpushed_user_row_is_classified(self):
        unpushed = {site for site, pushed in _sites().items() if not pushed}
        missing = sorted(unpushed - NOT_PUSHED.keys())
        self.assertEqual(
            missing,
            [],
            "a user row no open chat is pushed: append it with "
            "append_and_surface(..., broadcast_user=True), or add the site to NOT_PUSHED "
            "with why no open chat needs it",
        )

    def test_no_stale_entry(self):
        unpushed = {site for site, pushed in _sites().items() if not pushed}
        self.assertEqual(sorted(NOT_PUSHED.keys() - unpushed), [])

    def test_every_verdict_has_a_known_kind(self):
        kinds = (
            "drawn:",
            "drawn on open:",
            "never shown:",
            "no open chat:",
            "caller's choice:",
        )
        for site, verdict in NOT_PUSHED.items():
            with self.subTest(site=site):
                self.assertTrue(verdict.startswith(kinds), verdict)
