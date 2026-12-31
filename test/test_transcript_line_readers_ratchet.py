"""Code that takes a chat's file apart line by line is on a list, so none is new by accident.

A chat's file can hold a state line: a ``metadata`` line after the first one that says the
chat is closed or what is queued (``kiro_crew.history_state_line``). Code that reads the
first line alone misses it, and code that counts or copies lines can take it for a message.
A new reader fails here. Read the chat through ``ConversationLog``, or handle a state line as
the module's docstring says, add the reader to ``test_history_state_line`` and list it below.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import kiro_crew

ROOT = Path(kiro_crew.__file__).parent

#: Calls that give a file's lines one by one.
_LINES = {
    "bounded_records",
    "strict_raw_records_with_offsets",
    "raw_records_with_offsets",
    "_iter_splitlines",
    "splitlines",
    "readline",
    "readlines",
}
#: Calls that make a row of one.
_ROWS = {"loads", "parsed", "message_row", "_message_record", "row_of"}
#: What code that has a chat's file in hand says.
_CHAT = re.compile(r"""["']_type["']|\._path\(|sessions_dir|["']sessions["']|transcript""")

#: What each does with a state line.
SKIPS = "takes message rows only"
FOLDS = "puts the state on the first line before it writes"
READS = "puts the state over the first line it read"
NO_CHAT = "reads another kind of file"
KNOWN = {
    "builtin_skills/pipeline-conductor/scripts/credit_spend.py::rollup": NO_CHAT,
    "cli_chat_headless.py::spend_slots": SKIPS,
    "crewmate_prune_migration.py::_transcript_has_a_turn": SKIPS,
    "dashboard/chat_persistence_parts/save_transaction.py::_save_slot_to_history": FOLDS,
    "dashboard/crew_api_event_records.py::_lines": NO_CHAT,
    "dashboard/handlers/crew_worker_recap.py::_parent_row_ids": SKIPS,
    "dashboard/handlers/crew_worker_recap.py::read": SKIPS,
    "dashboard/handlers/member_usage.py::_read_shard": NO_CHAT,
    "dashboard/handlers/usage_context.py::context_occupancy": NO_CHAT,
    "dashboard/handlers/usage_cost.py::_window_rows": NO_CHAT,
    "dashboard/handlers/usage_cost.py::cost_breakdown": NO_CHAT,
    "dashboard/handlers/usage_history.py::_parse_token_history": NO_CHAT,
    "dashboard/handlers/usage_sessions.py::_count_transcript": NO_CHAT,
    "dashboard/handlers/usage_sessions.py::_shard_sessions": NO_CHAT,
    "dashboard/handlers/usage_spend.py::daily_spend": NO_CHAT,
    "dashboard/handlers/usage_spend.py::slot_spend": NO_CHAT,
    "dashboard/slot_buffers.py::_note_row_committed": SKIPS,
    "dashboard/slot_persistence/metadata_values.py::first_row_time": SKIPS,
    "dashboard/slot_persistence/write_guards.py::prefix_rows_after_rotation": SKIPS,
    "feature_videos.py::_probe_mate_thread_has_user_turn": SKIPS,
    "history_archive_text.py::_parse_segment": SKIPS,
    "history_archive_text.py::readable_rotated_count": SKIPS,
    "history_late_results.py::rows": SKIPS,
    "history_late_results.py::saved_rows": SKIPS,
    "history_projection.py::_metadata_replacement": FOLDS,
    "history_projection.py::clear_closed": FOLDS,
    "history_projection_reads.py::_read_message_range": SKIPS,
    "history_projection_reads.py::_read_messages_locked": SKIPS,
    "history_projection_reads.py::_read_tail_messages": SKIPS,
    "history_projection_reads.py::_row_index": SKIPS,
    "history_projection_reads.py::_rows_backwards": SKIPS,
    "history_projection_reads.py::read_rotated_messages": SKIPS,
    "history_projection_reads.py::recent_from_source": SKIPS,
    "history_rewrite.py::_maybe_rotate": FOLDS,
    "history_rewrite.py::_rewrite_session_locked": FOLDS,
    "history_search.py::_iter_message_texts": SKIPS,
    "history_search.py::rows": SKIPS,
    "home_path_rewrite.py::_read_header": FOLDS,
    "kiro_prerequisite_service.py::_holds_a_message": SKIPS,
    "kiro_prerequisite_service.py::_read": SKIPS,
    "messaging/sessions_view.py::_collect_recent_sessions": READS,
    "messaging/sessions_view.py::_rank_by_human_activity": READS,
    "slack/interactions.py::_handle_resume_choice": SKIPS,
    "usage_model_outcomes.py::read_rows": NO_CHAT,
    "usage_rows.py::slot_turn_rows": NO_CHAT,
}


def _called(node: ast.AST) -> set[str]:
    calls = (c.func for c in ast.walk(node) if isinstance(c, ast.Call))
    return {f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "") for f in calls}


def _code(node: ast.AST) -> str:
    """*node*'s code without its docstring: what it says of chats must be in the code."""
    first = node.body[0]  # type: ignore[attr-defined]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        node.body = node.body[1:] or [ast.Pass()]  # type: ignore[attr-defined]
    return ast.unparse(node)


def _walks_a_file(node: ast.AST) -> bool:
    """``for line in handle`` where ``handle`` was opened here."""
    names = {
        item.optional_vars.id
        for w in ast.walk(node)
        if isinstance(w, ast.With)
        for item in w.items
        if isinstance(item.optional_vars, ast.Name) and "open" in _called(item.context_expr)
    }
    loops = (n.iter for n in ast.walk(node) if isinstance(n, (ast.For, ast.comprehension)))
    return any(names & {n.id for n in ast.walk(it) if isinstance(n, ast.Name)} for it in loops)


def readers(source: str, name: str) -> set[str]:
    if not _CHAT.search(source) or not any(word in source for word in _ROWS):
        return set()  # most files, without parsing them
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            called = _called(node)
            if (called & _LINES or _walks_a_file(node)) and called & _ROWS:
                if _CHAT.search(_code(node)):
                    found.add(f"{name}::{node.name}")
    return found


def test_every_line_reader_of_a_chat_is_known() -> None:
    found: set[str] = set()
    for path in ROOT.rglob("*.py"):
        found |= readers(path.read_text(encoding="utf-8"), path.relative_to(ROOT).as_posix())
    assert (
        found - KNOWN.keys() == set()
    ), "new code reads a chat's file line by line: see the docstring"
    assert KNOWN.keys() - found == set(), "no longer reads a chat's file: take it off the list"


def test_a_new_reader_is_found() -> None:
    new = (
        "def closed_chats(sessions_dir):\n"
        "    for path in sessions_dir.glob('*.jsonl'):\n"
        "        with open(path) as handle:\n"
        "            yield json.loads(handle.readline()).get('closed')\n"
        "def turns(log, key):\n"
        "    with open(log._path(key)) as handle:\n"
        "        return sum('role' in json.loads(line) for line in handle)\n"
    )
    assert readers(new, "new.py") == {"new.py::closed_chats", "new.py::turns"}
