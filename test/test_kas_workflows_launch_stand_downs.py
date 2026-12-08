"""A stand-down main adds to the background start reaches the launch route's table first.

The Kiro Workflows launch route (``handlers/kas_workflows.py`` ``_live_chat_provider``)
brings a chat's session up itself instead of scheduling the background start
(``dashboard/chat_turn/eager_spawn.py``). For each state where the background start
stands down, the route either keeps today's no-session 409 or does the step a turn takes
before its claim, and each of those rows is decided in the stand-downs table
(``_TABLE``). Without a decision, a stand-down added there later reaches a person first:
one in the start's own functions never reaches the route, which then starts a session
where a turn would wait, and one in the functions the route shares answers today's 409
where a turn would set something up and go on.

The pin reads the turn's source (``test_source_pin_budget.py`` budgets that read) because
no recorded turn can stand in for it: a stand-down is a start that never happens, so no
``TurnRecord`` shows one main adds.
"""

from __future__ import annotations

import ast
import copy
from collections import Counter
from collections.abc import Iterator

import source_corpus

#: The stand-downs table: the Kiro Workflows spec's subsection that holds it.
_TABLE = 'docs/system-specs/modules/kas-workflows.md, "A launch and the background start"'

_STAND_DOWN_CHANGED = (
    "a stand-down of the background start was added or removed; decide the launch route's "
    f"row for it in {_TABLE} (keep today's 409, or do the turn's own step) and update this pin"
)

#: The background start's functions from a chat's signal to a kept session, each with the
#: answer its return gives for no session. ``_slot_session_start`` and
#: ``_keep_claimed_session`` are the ones the route calls too.
_START_FUNCTIONS: dict[str, object] = {
    "schedule_eager_spawn": None,
    "_eager_spawn": None,
    "_slot_session_start": None,
    "_spawn_admitted_prefetch": None,
    "_keep_claimed_session": False,
}

#: Each stand-down as the guards around its return, grouped by function. "Row" is a row
#: of the table's first part, "after-claim row" one of its "After the claim" part, and
#: "bullet" one of the notes under the first part.
_PINNED: list[tuple[str, ...]] = [
    # Rows 6, 1, 5 and 3; the except is a failed read of rows 6 and 1.
    ("schedule_eager_spawn", "cfg is None or not cfg.session.eager_spawn"),
    ("schedule_eager_spawn", "admission_active()"),
    ("schedule_eager_spawn", "except Exception"),
    ("schedule_eager_spawn", "_eager_spawn_held_off()"),
    ("schedule_eager_spawn", "app_agent_binding_applies()"),
    # No session manager on the state, which has no row. The chat closed or replaced:
    # the route's 400 for a closed chat. A running turn: met again in
    # ``_slot_session_start``. Then rows 3 and 4, bullet 1 (the reset that could not
    # land), row 2, a resume start with no resume hint (the route then claims fresh),
    # ``_slot_session_start``'s own stand-downs, the shutdown check noted under the
    # after-claim rows, and bullet 5 (the memory-pressure hold and the host-memory
    # allowance).
    ("_eager_spawn", "sessions is None"),
    ("_eager_spawn", "state.get_slot() is not slot"),
    ("_eager_spawn", "slot.running"),
    ("_eager_spawn", "app_agent_binding_applies()"),
    ("_eager_spawn", "_eager_spawn_sem.locked()"),
    ("_eager_spawn", "slot._pending_reset_history_key"),
    ("_eager_spawn", "await _runs_on_a_session_environment()"),
    ("_eager_spawn", "allow_resume", "not sessions.resumable_hint()"),
    ("_eager_spawn", "start is None"),
    ("_eager_spawn", "shutdown_event.is_set()"),
    ("_eager_spawn", "allowance > 0 and _pressure_hold_blocks_prewarm()"),
    ("_eager_spawn", "not await _admit_prefetch()"),
    # Bullet 4, the binding checks, which the route meets as today's 409.
    ("_slot_session_start", "app_session_selects_bot()"),
    ("_slot_session_start", "except Exception"),
    ("_slot_session_start", "slot._app and (not resolved_ok)"),
    ("_slot_session_start", "slot.agent and (not resolved_ok)"),
    ("_slot_session_start", "not isinstance()"),
    (
        "_slot_session_start",
        "restored_store and (not isinstance() or restored_store != resolved_store)",
    ),
    (
        "_slot_session_start",
        "selected_store != DEFAULT_MEMORY_STORE",
        "version == 2 and isinstance() and owner",
    ),
    (
        "_slot_session_start",
        "selected_store != DEFAULT_MEMORY_STORE",
        "version != 1 or owner != ''",
    ),
    ("_slot_session_start", "allow_resume and resume_takes_tool_search_replay()"),
    (
        "_slot_session_start",
        "state.get_slot() is not slot or slot.running or _slot_binding() != _bound",
    ),
    (
        "_slot_session_start",
        "state.get_slot() is not slot or slot.running or _slot_binding() != _bound",
    ),
    # After-claim row 2 (bullet 2, a resume with nothing saved), then rows 5 to 7 with
    # the background start's own steps after them (rows 12 to 14).
    ("_spawn_admitted_prefetch", "except SpeculativeResumeRefused"),
    ("_spawn_admitted_prefetch", "not kept or not is_new"),
    # After-claim rows 6 and 7, which the route meets too: the 400 for a closed chat,
    # today's 409 for a rebound one.
    ("_keep_claimed_session", "await _remove_if_slot_closed()"),
    ("_keep_claimed_session", "await _remove_if_bindings_changed()"),
]


class _WithoutCallArguments(ast.NodeTransformer):
    """Drops every call's arguments, so a predicate reads as its name alone."""

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        node.args = []
        node.keywords = []
        return node


def _predicate(test: ast.expr) -> str:
    """*test* as source, each call's arguments left out."""
    return ast.unparse(_WithoutCallArguments().visit(copy.deepcopy(test)))


def _no_session_returns(
    statements: list[ast.stmt], answer: object, guards: tuple[str, ...]
) -> Iterator[tuple[str, ...]]:
    """The guards of every ``return`` of *answer* in *statements*, nested blocks included."""
    for statement in statements:
        if isinstance(statement, ast.Return):
            value = statement.value
            if value is None or (isinstance(value, ast.Constant) and value.value is answer):
                yield guards
        elif isinstance(statement, ast.If):
            condition = _predicate(statement.test)
            yield from _no_session_returns(statement.body, answer, (*guards, condition))
            yield from _no_session_returns(
                statement.orelse, answer, (*guards, f"not ({condition})")
            )
        elif isinstance(statement, ast.Try):
            for block in (statement.body, statement.orelse, statement.finalbody):
                yield from _no_session_returns(block, answer, guards)
            for handler in statement.handlers:
                caught = "except" if handler.type is None else f"except {_predicate(handler.type)}"
                yield from _no_session_returns(handler.body, answer, (*guards, caught))
        elif isinstance(statement, (ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)):
            yield from _no_session_returns(statement.body, answer, guards)
            yield from _no_session_returns(getattr(statement, "orelse", []), answer, guards)


def test_a_stand_down_main_adds_reaches_the_launch_routes_table_before_a_person() -> None:
    """The background start's stand-downs are the ones the table has a launch row for.

    Read from ``eager_spawn.py``'s source, as the module keeps no list of them: every
    ``return`` of no session in the start's functions, as the conditions of the ``if``
    and ``except`` blocks around it, printed by ``ast`` with each call's arguments left
    out. Formatting, comments, log lines, line numbers, the order of the checks and
    what a predicate is passed leave the reading as it is; a check added, removed or
    reading another predicate changes it. A count of the returns stays the same when
    one check replaces another, and the checks' text or line numbers change with every
    nearby edit.
    """
    # Given: the background start's module as it is on disk.
    path = source_corpus.src_root() / "dashboard" / "chat_turn" / "eager_spawn.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in _START_FUNCTIONS
    }
    assert sorted(functions) == sorted(_START_FUNCTIONS), _STAND_DOWN_CHANGED

    # When: every return of no session is read with the guards around it.
    stand_downs = [
        (name, *guards)
        for name, answer in _START_FUNCTIONS.items()
        for guards in _no_session_returns(functions[name].body, answer, ())
    ]

    # Then: they are the pinned stand-downs, each with its row in the table. Counted, so
    # the diff names the stand-down added or removed and not the first one out of place.
    assert Counter(stand_downs) == Counter(_PINNED), _STAND_DOWN_CHANGED
