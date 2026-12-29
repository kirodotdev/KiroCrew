"""Read a consolidation's semantic items in the shapes a model gives them.

``read_delete_flags`` reads each item's ``delete`` as the boolean it names.
``value_from_value_json`` reads a fact given under the memory table's field name.

The consolidation prompt asks for each semantic item as ``{"key", "value",
"confidence"}``, but the stored rows it shows for the model to update come as
``{"key", "value_json", "confidence"}``, where ``value_json`` is the row's value as
JSON text (``history_consolidation_pass``). A model that copies the table's shape
answers every item of its pass with ``value_json`` and no ``value``, and both write
paths then skip each one as an item with no value, so the whole pass stores none of
its facts. The memory copy path already reads ``value_json`` the same way
(``vector_memory_member``).

A ``lesson.*`` row is the one the table does not show as JSON text: its
``value_json`` holds the rule's prose (``_semantic_snapshot``'s ``_prompt_value``),
so a ``lesson.*`` item that copies that shape carries the prose itself, which is
read as its value as it stands.
"""

from __future__ import annotations

import json
import logging

from kiro_crew.llm_helpers import read_llm_flag


def read_delete_flags(result: dict, logger: logging.Logger) -> dict:
    """*result* with each semantic item's ``delete`` a boolean, so readers can test its truth.

    A model can send the boolean as text, and the text ``"false"`` is truthy, which
    would remove the fact the item updates. An item whose ``delete`` names neither
    boolean is dropped whole: it is not known whether it removes the fact or updates
    it, so it does neither. A missing or null ``delete`` is an update.

    Runs on the shared result ahead of every stage that reads ``delete``, and again in
    each writer, where it changes nothing it has already read. Returns *result* itself
    when no item changed, else a shallow copy. Only the dropped count is logged.
    """
    items = result.get("semantic") if isinstance(result, dict) else None
    if not isinstance(items, list):
        return result
    read: list = []
    changed = False
    dropped = 0
    for item in items:
        delete = item.get("delete") if isinstance(item, dict) else None
        if delete is not None and not isinstance(delete, bool):
            changed = True
            flag = read_llm_flag(delete)
            if flag is None:
                dropped += 1
                continue
            item = {**item, "delete": flag}
        read.append(item)
    if dropped:
        logger.warning(
            "Consolidation skipped %d semantic item(s) whose delete is neither true nor false",
            dropped,
        )
    return {**result, "semantic": read} if changed else result


def value_from_value_json(result: dict, logger: logging.Logger) -> dict:
    """*result* with each write that holds its fact only as ``value_json`` given it as ``value``.

    An item is read this way only when its ``value`` is missing or null, it is not
    a delete, and its ``value_json`` is a string that decodes as JSON to anything but
    null. The decoded value is the fact the table shows in that field, so nothing is
    guessed, and the writers then treat it exactly as that ``value``. Every other
    item is left as it is, for the writers' own rules to decide (a missing or null
    value is skipped, an empty one refused): an item that also has a ``value``,
    which wins, and one whose ``value_json`` is not a string, cannot be decoded as
    JSON or decodes to null. The one exception is a ``lesson.*`` item whose text
    cannot be decoded: the table shows a lesson row's ``value_json`` as its rule's
    prose, not as JSON text, so that text is the rule the table shows and is read
    as the value unchanged, for the lesson reroute to judge as a rule. Text that
    is blank, that opens like JSON (``{``, ``[`` or ``"``: a broken JSON value,
    not prose), or that carries the `` — NOT: `` separator the table puts between
    a rule and its negative (which part of it is the rule is not known here) is
    left as it is.

    Runs once on the shared result before it branches to either write path, so the
    V1 writer and the member store's ``apply_consolidation`` read the same items.
    Returns *result* itself when no item changed, else a shallow copy. Only the
    count is logged, never a key or a value.
    """
    items = result.get("semantic") if isinstance(result, dict) else None
    if not isinstance(items, list):
        return result
    read: list = []
    recovered = 0
    for item in items:
        text = item.get("value_json") if isinstance(item, dict) else None
        if isinstance(text, str) and item.get("value") is None and not item.get("delete"):
            try:
                value = json.loads(text)
            except RecursionError:
                # Nesting too deep to decode, which skips this item only.
                value = None
            except ValueError:
                value = _lesson_prose(item.get("key"), text)
            if value is not None:
                item = {name: field for name, field in item.items() if name != "value_json"}
                item["value"] = value
                recovered += 1
        read.append(item)
    if not recovered:
        return result
    logger.info(
        "Consolidation read %d semantic item(s) from value_json, the memory table's field name",
        recovered,
    )
    return {**result, "semantic": read}


def _lesson_prose(key: object, text: str) -> str | None:
    """*text* when it is the rule prose the table shows for a ``lesson.*`` row, else None."""
    if not (isinstance(key, str) and key.startswith("lesson.")):
        return None
    if not text.strip() or text.lstrip()[0] in '{["':
        return None
    from kiro_crew.vector_memory_runtime.lessons import _LESSON_NEGATIVE_SEP

    return None if _LESSON_NEGATIVE_SEP in text else text
