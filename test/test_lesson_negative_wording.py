from __future__ import annotations

from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.mcp_tools.catalog.learn import schemas
from kiro_crew.memory_provider.contract import MemoryItem
from kiro_crew.memory_provider.render import lesson_text


def test_learn_add_asks_for_the_thing_to_avoid_not_a_prohibition() -> None:
    """The page and the context prefix "Don't:"/"NOT:", so a "Do not" value inverts."""
    tool = next(t for t in schemas() if t["name"] == "learn_add")
    field = tool["inputSchema"]["properties"]["negative"]
    assert "without a leading 'do not' or 'never'" in field["description"]


def test_every_context_render_marks_the_thing_to_avoid(tmp_path) -> None:
    """A value without "do not" is only a prohibition if the reader adds "NOT:"."""
    store = LessonStore(tmp_path)
    store.save(Lesson(ts="", rule="use the checklist", category="tool", negative="rushing"))
    assert "use the checklist — NOT: rushing" in store.get_context()
    item = MemoryItem(id="1", kind="lesson", text="use the checklist", meta={"negative": "rushing"})
    assert lesson_text(item) == "use the checklist — NOT: rushing"
