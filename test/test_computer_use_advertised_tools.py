"""What ``kirocrew-computer`` tells the model, pinned three ways.

**The eleven tools, as ``tools/list`` advertises them, against a checked-in copy.**
``test/fixtures/computer_use_tools_list.json`` holds two halves, and they change on
different terms.

* **The shape** is every key of every tool except its descriptions: names, types,
  bounds, enums and required lists, in the order the model reads them. It is the
  frozen contract in the spec's tool table, it is the same on every platform, and it
  is compared strictly. A diff that moves it changes the contract and updates the
  fixture in the same diff.
* **The text** is each tool's description and each argument's. It differs by
  platform only where the app examples do, so it is pinned per group of platforms
  that share it. Wording is allowed to change: the diff that moves a description
  replaces its entry and says why in one line.

Read-only. A failure prints the diff and the entries to paste; nothing writes the
fixture.

**Every type, enum and bound advertised is the one its validator enforces.**
``MCP_COMPUTER_SCHEMAS`` is the enforcement point and the advertised ``inputSchema``
is what the model reads. Both take their numbers from ``computer_use.types``, but
nothing held them together. An advertised bound looser than the validator's teaches
the model a call that is always refused, and a tighter one hides a value the
validator accepts. ``test_mcp_computer.py`` pins the names and the required lists;
this pins the rest of what each argument says. The check compares only the keywords
the computer tools use. An advertised keyword it does not know is reported, so a new
one is compared before it ships instead of passing unchecked.

**No end-of-task call is asked for, and a screenshot read is priced truly.** Cached
state expires on its own (``SNAPSHOT_TTL_SECS``), so a ``computer_end_turn`` at the
end of every task is one request that changes nothing the next turn can see. The
skill and the server instructions therefore stop asking for it, and the tool's own
description says when it helps instead. A screenshot read is priced as what it costs:
the image stays in the history, so every later request carries it again.
"""

from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any, Iterator

import pytest

import kiro_crew
from kiro_crew import mcp_computer, mcp_instructions
from kiro_crew.computer_use.types import (
    ALL_TOOLS,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    SNAPSHOT_TTL_SECS,
    TOOL_END_TURN,
    TOOL_SCROLL,
)
from kiro_crew.validation import MCP_COMPUTER_SCHEMAS
from kiro_crew.validation_parts.field_engine import FieldSpec

#: The platforms a shipped driver runs on, each of which may word the tools its own way.
ADVERTISING_PLATFORMS = (PLATFORM_MACOS, PLATFORM_LINUX, PLATFORM_WINDOWS)


def advertised_on(platform: str) -> list[dict[str, Any]]:
    """The eleven tool definitions as the shim advertises them on *platform*.

    The definitions read the platform once, for the app examples in their text, so
    every platform's list can be read on any host.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mcp_computer, "platform_id_for_current_os", lambda: platform)
        return mcp_computer._tool_definitions()


# ── The tool list against its checked-in copy ──

FIXTURE = Path(__file__).parent / "fixtures" / "computer_use_tools_list.json"
_SHOWN = "test/fixtures/computer_use_tools_list.json"
_PLACEHOLDER = "<one line: why this text changed>"


def _split(node: dict[str, Any], path: str, text: dict[str, str]) -> dict[str, Any]:
    """*node* without its descriptions, which go into *text* under each argument's path."""
    shape: dict[str, Any] = {}
    for key, value in node.items():
        if key == "description":
            text[path] = value
        elif key == "properties":
            shape[key] = {
                name: _split(sub, f"{path}.{name}" if path else name, text)
                for name, sub in value.items()
            }
        elif key == "items" and isinstance(value, dict):
            shape[key] = _split(value, f"{path}[]", text)
        else:
            shape[key] = value
    return shape


def _halves(tools: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The shape of *tools*, in order, and each tool's text by name."""
    shapes: list[dict[str, Any]] = []
    texts: dict[str, Any] = {}
    for tool in tools:
        arguments: dict[str, str] = {}
        shape: dict[str, Any] = {}
        for key, value in tool.items():
            if key == "inputSchema":
                shape[key] = _split(value, "", arguments)
            elif key != "description":
                shape[key] = value
        shapes.append(shape)
        texts[tool["name"]] = {"description": tool.get("description", ""), "arguments": arguments}
    return shapes, texts


def _render(value: Any) -> list[str]:
    return json.dumps(value, indent=2).splitlines()


def _pinned() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _group_of(platform: str) -> dict[str, Any]:
    return next(group for group in _pinned()["text"] if platform in group["platforms"])


def _without_why(entry: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in entry.items() if key != "why"}


def test_the_fixture_pins_every_tool_once_and_every_platform_once() -> None:
    pinned = _pinned()
    assert [tool["name"] for tool in pinned["tools"]] == list(ALL_TOOLS)
    for group in pinned["text"]:
        assert list(group["tools"]) == list(ALL_TOOLS), group["platforms"]
    platforms = [platform for group in pinned["text"] for platform in group["platforms"]]
    assert sorted(platforms) == sorted(ADVERTISING_PLATFORMS)


@pytest.mark.parametrize("platform", ADVERTISING_PLATFORMS)
def test_the_advertised_shape_is_the_pinned_one(platform: str) -> None:
    shapes, _texts = _halves(advertised_on(platform))
    pinned, live = _render(_pinned()["tools"]), _render(shapes)
    assert live == pinned, "\n".join(
        (
            f"the computer-use tool schemas advertised on {platform} differ from {_SHOWN}. "
            "They are the frozen contract in the spec's tool table and the same on every "
            "platform, so a change here is a contract change, and the same diff updates "
            "the fixture:",
            *difflib.unified_diff(pinned, live, _SHOWN, f"advertised on {platform}", lineterm=""),
        )
    )


@pytest.mark.parametrize("platform", ADVERTISING_PLATFORMS)
def test_the_advertised_text_is_the_pinned_one(platform: str) -> None:
    group = _group_of(platform)
    _shapes, texts = _halves(advertised_on(platform))
    pinned = {name: _without_why(entry) for name, entry in group["tools"].items()}
    moved = {name: text for name, text in texts.items() if pinned.get(name) != text}
    assert not moved, "\n".join(
        (
            f"the text of {len(moved)} computer-use tool(s) advertised on {platform} differs "
            f"from the {group['platforms']} group in {_SHOWN}. Replace each entry below and "
            "say why in one line. If only some of the group's platforms moved, give them a "
            "group of their own.",
            *difflib.unified_diff(
                _render(pinned), _render(texts), _SHOWN, f"advertised on {platform}", lineterm=""
            ),
            "Entries to paste:",
            *(
                f'"{name}": {json.dumps({"why": _PLACEHOLDER, **text}, indent=2)},'
                for name, text in moved.items()
            ),
        )
    )


def test_every_text_pin_says_why_in_one_line() -> None:
    for group in _pinned()["text"]:
        for name, entry in group["tools"].items():
            why = entry["why"].strip()
            assert why and "\n" not in why and why != _PLACEHOLDER, (group["platforms"], name)


def test_the_split_moves_every_description_out_of_the_shape() -> None:
    """A description left in the shape would make wording a contract change."""
    tool = {
        "name": "t",
        "description": "the tool",
        "inputSchema": {
            "type": "object",
            "properties": {
                "a": {"type": "string", "description": "first"},
                "b": {
                    "type": "array",
                    "description": "second",
                    "items": {
                        "type": "object",
                        "properties": {"c": {"type": "integer", "description": "third"}},
                    },
                },
            },
            "required": ["a"],
        },
    }
    shapes, texts = _halves([tool])
    assert "description" not in json.dumps(shapes)
    assert shapes[0]["inputSchema"]["required"] == ["a"]
    assert texts == {
        "t": {
            "description": "the tool",
            "arguments": {"a": "first", "b": "second", "b[].c": "third"},
        }
    }


# ── Each advertised argument against its validator ──

#: The JSON type each validated Python type is advertised as. A coordinate is
#: ``(int, float)`` because a model writes ``400`` as often as ``400.5``.
_JSON_TYPE: dict[Any, str] = {
    str: "string",
    int: "integer",
    bool: "boolean",
    (int, float): "number",
}

#: The keywords an advertised argument may carry, each compared below.
_COMPARED = frozenset({"type", "description", "enum", "minimum", "maximum", "maxLength", "default"})

#: The keys an advertised ``inputSchema`` may carry at its top.
_SCHEMA_KEYS = frozenset({"type", "properties", "required"})

#: Validated string lengths the advertised schema leaves out, each with why.
_LENGTH_NOT_ADVERTISED = {
    "app": (
        "the validator's shared ceiling on a name, far past any app name; advertising "
        "it would change the frozen schema"
    ),
}


def _allowed(spec: FieldSpec) -> frozenset[str] | None:
    return spec.allowed() if callable(spec.allowed) else spec.allowed


def _disagreements(prop: dict[str, Any], spec: FieldSpec) -> Iterator[str]:
    """What the advertised *prop* says that its validated *spec* does not enforce."""
    for key in prop:
        if key not in _COMPARED:
            yield f"advertises {key!r}, which this check does not compare"
    json_type = _JSON_TYPE.get(spec.type)
    if json_type is None:
        yield f"validates {spec.type!r}, which has no JSON type here"
    elif prop.get("type") != json_type:
        yield f"advertises type {prop.get('type')!r}; the validator takes {json_type!r}"
    allowed = _allowed(spec)
    enum = prop.get("enum")
    if allowed is None:
        if enum is not None:
            yield f"advertises enum {enum}; the validator takes any value"
    elif enum is None:
        yield f"the validator takes only {sorted(allowed)}; no enum is advertised"
    elif len(enum) != len(set(enum)) or set(enum) != allowed:
        yield f"advertises enum {enum}; the validator takes {sorted(allowed)}"
    elif spec.max_len and any(len(value) > spec.max_len for value in enum):
        yield f"advertises an enum value longer than the validator's {spec.max_len}"
    for key, bound in (("minimum", spec.min_val), ("maximum", spec.max_val)):
        if prop.get(key) != bound:
            yield f"advertises {key} {prop.get(key)!r}; the validator's is {bound!r}"
    if "maxLength" in prop:
        if prop["maxLength"] != spec.max_len:
            yield f"advertises maxLength {prop['maxLength']}; the validator's is {spec.max_len}"
    elif json_type == "string" and allowed is None and spec.max_len:
        if spec.name not in _LENGTH_NOT_ADVERTISED:
            yield f"the validator's length bound {spec.max_len} is not advertised"
    if "default" in prop and prop["default"] != spec.default:
        yield f"advertises default {prop['default']!r}; the validator's is {spec.default!r}"


def _tool_disagreements(tool: dict[str, Any]) -> Iterator[str]:
    name = tool["name"]
    schema = tool["inputSchema"]
    for key in schema:
        if key not in _SCHEMA_KEYS:
            yield f"{name}: its inputSchema carries {key!r}, which this check does not compare"
    specs = {spec.name: spec for spec in MCP_COMPUTER_SCHEMAS[name].fields}
    advertised = schema.get("properties") or {}
    served = sorted(spec.name for spec in specs.values() if spec.advertised)
    if sorted(advertised) != served:
        yield f"{name}: advertises {sorted(advertised)}; the validator serves {served}"
    for arg, prop in advertised.items():
        if arg in specs:
            yield from (f"{name}.{arg}: {gap}" for gap in _disagreements(prop, specs[arg]))


@pytest.mark.parametrize("platform", ADVERTISING_PLATFORMS)
def test_every_advertised_argument_says_what_its_validator_enforces(platform: str) -> None:
    gaps = [gap for tool in advertised_on(platform) for gap in _tool_disagreements(tool)]
    assert gaps == [], "\n".join(gaps)


def test_each_unadvertised_length_is_a_validated_one_with_a_reason() -> None:
    """Each exception names a field the validator bounds, so a stale one fails here."""
    for name, why in _LENGTH_NOT_ADVERTISED.items():
        assert why.strip() and "\n" not in why, name
        assert any(
            spec.name == name and spec.max_len
            for schema in MCP_COMPUTER_SCHEMAS.values()
            for spec in schema.fields
        ), f"{name} has no validated length to leave unadvertised"


class TestTheCheckSeesEachDisagreement:
    """The checker against planted pairs, so a check that compared nothing fails here."""

    _COUNT = FieldSpec("count", int, min_val=1, max_val=3)
    _MODE = FieldSpec("mode", str, max_len=4, allowed=frozenset({"on", "off"}))
    _TEXT = FieldSpec("text", str, max_len=5)

    def test_an_agreeing_pair_reports_nothing(self) -> None:
        for prop, spec in (
            ({"type": "integer", "minimum": 1, "maximum": 3, "description": "d"}, self._COUNT),
            ({"type": "string", "enum": ["off", "on"]}, self._MODE),
            ({"type": "string", "maxLength": 5}, self._TEXT),
        ):
            assert list(_disagreements(prop, spec)) == [], prop

    @pytest.mark.parametrize(
        "prop",
        [
            {"type": "number", "minimum": 1, "maximum": 3},
            {"type": "integer", "minimum": 0, "maximum": 3},
            {"type": "integer", "minimum": 1, "maximum": 4},
            {"type": "integer", "minimum": 1},
            {"type": "integer", "minimum": 1, "maximum": 3, "enum": [1, 2]},
            {"type": "integer", "minimum": 1, "maximum": 3, "multipleOf": 1},
            {"type": "integer", "minimum": 1, "maximum": 3, "default": 2},
        ],
    )
    def test_a_numeric_disagreement_is_reported(self, prop: dict[str, Any]) -> None:
        assert list(_disagreements(prop, self._COUNT)), prop

    @pytest.mark.parametrize(
        "enum", [None, ["on"], ["on", "off", "auto"], ["on", "on", "off"]], ids=str
    )
    def test_an_enum_disagreement_is_reported(self, enum: list[str] | None) -> None:
        prop: dict[str, Any] = {"type": "string"}
        if enum is not None:
            prop["enum"] = enum
        assert list(_disagreements(prop, self._MODE)), prop

    def test_an_enum_value_past_the_length_bound_is_reported(self) -> None:
        spec = FieldSpec("mode", str, max_len=2, allowed=frozenset({"on", "off"}))
        assert list(_disagreements({"type": "string", "enum": ["on", "off"]}, spec))

    @pytest.mark.parametrize("prop", [{"type": "string", "maxLength": 6}, {"type": "string"}])
    def test_a_length_disagreement_is_reported(self, prop: dict[str, Any]) -> None:
        assert list(_disagreements(prop, self._TEXT)), prop

    def test_a_served_field_left_unadvertised_is_reported(self) -> None:
        tool = next(t for t in advertised_on(ADVERTISING_PLATFORMS[0]) if t["name"] == TOOL_SCROLL)
        del tool["inputSchema"]["properties"]["pages"]
        assert list(_tool_disagreements(tool))


# ── What the instructions and the skill ask for ──

_SKILL = Path(kiro_crew.__file__).parent / "builtin_skills" / "computer-use" / "SKILL.md"


def _skill() -> str:
    return _SKILL.read_text(encoding="utf-8")


def _code_lines(markdown: str) -> list[str]:
    """Every line inside a fenced block of *markdown*."""
    lines: list[str] = []
    inside = False
    for line in markdown.splitlines():
        if line.startswith("```"):
            inside = not inside
            continue
        if inside:
            lines.append(line.strip())
    return lines


def _end_turn_description() -> str:
    specs = {spec["name"]: spec for spec in mcp_computer._tool_definitions()}
    return specs[TOOL_END_TURN]["description"]


class TestNoEndOfTaskCall:
    def test_the_server_instructions_do_not_ask_for_it(self):
        assert TOOL_END_TURN not in mcp_instructions.COMPUTER

    def test_no_skill_example_calls_it(self):
        calls = [line for line in _code_lines(_skill()) if line.startswith(f"{TOOL_END_TURN}(")]
        assert calls == []

    def test_the_description_says_state_expires_on_its_own(self):
        description = _end_turn_description()
        assert f"expires on its own {SNAPSHOT_TTL_SECS} seconds" in description
        assert "does not need to end with it" in description


class TestAScreenshotReadIsPricedTruly:
    def test_the_instructions_say_the_image_stays_in_the_history(self):
        text = mcp_instructions.COMPUTER
        assert "every later request" in text
        assert "~8K tokens" not in text

    def test_the_skill_says_the_image_stays_in_the_history(self):
        text = " ".join(_skill().split())
        assert "adds about 1,000 to 2,000 tokens to every later request" in text
        assert "8,000 tokens" not in text
