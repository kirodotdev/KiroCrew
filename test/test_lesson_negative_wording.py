from __future__ import annotations

from kiro_crew.mcp_tools.catalog.learn import schemas


def test_learn_add_asks_for_the_thing_to_avoid_not_a_prohibition() -> None:
    """The page and the context prefix "Don't:"/"NOT:", so a "Do not" value inverts."""
    tool = next(t for t in schemas() if t["name"] == "learn_add")
    field = tool["inputSchema"]["properties"]["negative"]
    assert "without a leading 'do not' or 'never'" in field["description"]
