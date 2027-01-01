"""The tools by which a live voice acts in the person's apps, and what a call of one has to say."""

from __future__ import annotations

import json
from typing import Any, Final, Mapping

from kiro_crew.computer_use import saving
from kiro_crew.computer_use.desktop_agent import items
from kiro_crew.dashboard.live_voice_places import Refused, fold_name, on_one_line
from kiro_crew.platform.interfaces_conversation import ConversationTool


def _text(description: str) -> dict[str, str]:
    return {"type": "string", "description": description}


def saves(arguments: "Mapping[str, Any]") -> bool:
    """Whether a step with these *arguments* asks an app to save, by its key or its name."""
    names = (str(arguments.get(one) or "") for one in ("target", "option"))
    return saving.is_key(str(arguments.get("key") or "")) or any(map(saving.is_name, names))


def _schema(required: "tuple[str, ...]" = (), **fields: Any) -> dict[str, Any]:
    return {"type": "object", "properties": fields, "required": list(required)}


_TARGET = "What it is called on the screen, or what it is for, such as 'New Note' or 'the red one'."
_YES_NO = {"type": "boolean"}
_ENTER = {**_YES_NO, "description": "True to press Return after it, as for a search."}
_FINAL = {
    **_YES_NO,
    "description": "True when this press itself sends or publishes something, orders or pays, "
    "deletes, hands something in, gives away access or rights, ends a contract or a membership, or "
    "puts something live for others, whatever the button is called. False for all else: opening, "
    "choosing, searching, saving, going on, working out a sum, adding to a cart, starting or "
    "stopping a timer, music or a device, turning something up or down.",
}
TOOLS: Final = (
    ConversationTool(
        "open_app",
        "Opens an app of the computer, or brings it to the front.",
        _schema(
            ("name",),
            name=_text("The app's name."),
            called=_text(
                "The person's own words for it, exactly as they said them, such as 'the editor' or "
                "'the browser'. Leave it out when they named no app."
            ),
        ),
    ),
    ConversationTool(
        "look",
        "What the window in front shows: its text, buttons, fields and lists, in reading "
        "order. Use it to answer a question about the screen, or when you do not know what is there.",
        _schema(about=_text("Only the part with these words. Leave it out for all of it.")),
    ),
    ConversationTool(
        "press",
        "Presses a button, a link or a tab, or picks an entry of a list.",
        _schema(
            ("target", "final"),
            target=_text(_TARGET),
            final=_FINAL,
        ),
    ),
    ConversationTool(
        "open_item",
        "Opens a file, a folder or an entry of a list, as a double click does.",
        _schema(("target",), target=_text("Its name.")),
    ),
    ConversationTool(
        "type_text",
        "Types text into a field or a document, beside what stands there, or changes a part of it, "
        "such as one word or the last line.",
        _schema(
            ("text",),
            text=_text(
                "The text. With 'old', only what comes in place of those words, with its capitals, "
                "such as 'Tuesday'."
            ),
            old=_text(
                "Only to change a part of what stands there: the very words that go, such as 'Monday' "
                "for 'change Monday to Tuesday'. For 'the last line' the words of that line."
            ),
            into=_text("The field. Leave it out for the one with the cursor."),
            where={
                "type": "string",
                "enum": ["cursor", "end"],
                "description": "At the cursor, or on a new line at the end. Leave it out with 'old'.",
            },
            enter=_ENTER,
        ),
    ),
    ConversationTool(
        "replace_all",
        "Puts a text in place of ALL that stands in a field or a document, for 'replace it all with' "
        "or 'change the subject to'. What stands there is gone then. To write, add or change a part, "
        "use type_text.",
        _schema(
            ("text",),
            text=_text("The new text."),
            into=_text("The field. Leave it out for the one with the cursor."),
            enter=_ENTER,
        ),
    ),
    ConversationTool(
        "put_back",
        "Puts back the text of the person that you last put another one in place of, for 'change it "
        "back' or 'undo that'. Once more, and the one before that comes back. What was only added goes "
        "with press_key cmd+z.",
        _schema(),
    ),
    ConversationTool(
        "choose",
        "Picks one entry of a menu button or a drop-down list.",
        _schema(
            ("option", "menu", "final"),
            option=_text("The entry."),
            menu=_text("What the menu is called."),
            final=_FINAL,
        ),
    ),
    ConversationTool(
        "set_switch",
        "Turns a switch or a tick box on or off. It stays as it is when it is so already.",
        _schema(
            ("target", "on"),
            target=_text(_TARGET),
            on={**_YES_NO, "description": "True for on."},
            final={
                **_YES_NO,
                "description": "True when that by itself gives others access, makes something "
                "public or spends money.",
            },
        ),
    ),
    ConversationTool(
        "scroll",
        "Scrolls the window in front.",
        _schema(
            ("direction",),
            direction={
                "type": "string",
                "enum": ["up", "down", "left", "right", "top", "bottom"],
            },
        ),
    ),
    ConversationTool(
        "press_key",
        "Presses a key or a shortcut, such as escape, down or cmd+n.",
        _schema(("key",), key=_text("The key.")),
    ),
    ConversationTool("go_back", "Goes back to what was shown before.", _schema()),
)
NAMES: Final = frozenset(tool.name for tool in TOOLS)
#: Their text is new to the person's screen, and can be typed once more on purpose.
TYPES_TEXT: Final = frozenset({"type_text", "replace_all"})
#: Done once more, they leave things as they are.
SAME_AGAIN: Final = frozenset({"look", "open_app", "set_switch"})
#: The arguments that name a thing.
_NAMING: Final = frozenset({"name", "target", "menu", "option", "into"})
_TYPES: Final = {"boolean": bool, "string": str}


def step_key(name: str, arguments: Mapping[str, Any]) -> int:
    """One number for a step, however the model words this time what it is for: ``Cooler`` is
    ``button "Cooler"``, and ``Light-1`` is no ``Light_1``. Its text can be long."""
    said = {k: _meant(str(v)) if k in _NAMING else v for k, v in arguments.items()}
    for how in ("final", "where", "enter", "called"):
        said.pop(how, None)
    return hash(json.dumps([name, said], sort_keys=True))


def _meant(words: str) -> "tuple[object, ...]":
    name, place = items.meant(words)
    return name, place, "" if place else fold_name(items.beside(words)), _signs(words)


def _signs(words: str) -> str:
    """What is neither a letter nor a space in the name of *words*."""
    head, _bracket, tail = words.rpartition(" (")
    name = items.quoted(words) or (head if " of " in tail else words.partition(' at "')[0])
    return "".join(c for c in name if not (c.isalnum() or c.isspace()))


def must_say(name: str, arguments: Mapping[str, Any]) -> None:
    """Raise when the call leaves out what its tool needs, or says it in another type: a missing
    "on" is no "off"."""
    schema = next(tool.schema for tool in TOOLS if tool.name == name)
    for what, asked in schema["properties"].items():
        value = arguments.get(what)
        if value is None and what not in schema["required"]:
            continue
        if not isinstance(value, _TYPES[asked["type"]]):
            raise Refused(f"say {what!r}, as a {asked['type']}")


def step_said(name: str, arguments: Mapping[str, Any]) -> str:
    what = next((arguments[key] for key in ("target", "name", "key") if arguments.get(key)), "")
    if text := " ".join(str(arguments.get("text") or "").split()):
        what = f'"{text}"'
    return on_one_line(f"{name.replace('_', ' ')} {what}", 80)


__all__ = [
    "NAMES",
    "SAME_AGAIN",
    "TOOLS",
    "TYPES_TEXT",
    "must_say",
    "saves",
    "step_key",
    "step_said",
]
