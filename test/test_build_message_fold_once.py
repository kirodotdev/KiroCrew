"""``build_message`` folds the context before the turn once, not once per question asked of it.

The final prompt is folded through the multibyte table (``str.translate``). The reported
user span and the prompt segments both need the folded length of everything before the
turn, and ``str.translate`` is per-character, so that length is the length of the prefix's
own fold. A first-turn prompt carries tens of kilobytes of context ahead of the request,
and a separate fold of that prefix for each answer cost a full pass over it each time.
The test counts the characters ``str.translate`` is handed, never the time it takes.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager

from kiro_crew.context import ContextBuilder
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader


@contextmanager
def _folded_chars(box: list[int]):
    """Add the length of every string handed to ``str.translate`` to ``box[0]``."""
    monitoring = sys.monitoring
    tool = next(i for i in (3, 4) if monitoring.get_tool(i) is None)

    def on_call(_code, _offset, callable_, arg0):
        if getattr(callable_, "__name__", "") == "translate" and isinstance(arg0, str):
            box[0] += len(arg0)

    monitoring.use_tool_id(tool, "fold-count")
    try:
        monitoring.register_callback(tool, monitoring.events.CALL, on_call)
        monitoring.set_events(tool, monitoring.events.CALL)
        yield
    finally:
        monitoring.set_events(tool, monitoring.events.NO_EVENTS)
        monitoring.register_callback(tool, monitoring.events.CALL, None)
        monitoring.free_tool_id(tool)


def _build(tmp_path, prefix: str) -> tuple[int, str, list[int]]:
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    typed = "go ahead \u2014 now"
    span: list[int] = []
    box = [0]
    with _folded_chars(box):
        msg, _ = builder.build_message(
            typed,
            is_new_session=False,
            request_prefix_context=prefix,
            user_text_range=(0, len(typed)),
            user_span_out=span,
        )
    return box[0], msg, span


def test_the_prefix_is_folded_once(tmp_path):
    prefix = "[Procedure]\n" + "context line \u2014 with a dash \u2026 and more\n" * 400
    base, _msg, _span = _build(tmp_path, "")
    total, msg, span = _build(tmp_path, prefix)
    # One pass over the prefix hands translate len(prefix) characters; the rest of the
    # prompt costs what the empty-prefix build cost.
    assert total - base <= 1.5 * len(prefix), (total - base, len(prefix))
    # The reported span is still exactly the user's folded text.
    assert msg[span[0] : span[1]] == "go ahead -- now"
