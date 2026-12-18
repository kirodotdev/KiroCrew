"""Read a consolidation fact the model gave under the memory table's field name.

The consolidation prompt asks for each semantic item as ``{"key", "value",
"confidence"}``, but the stored rows it shows for the model to update come as
``{"key", "value_json", "confidence"}``, where ``value_json`` is the row's value as
JSON text (``history_consolidation_pass``). A model that copies the table's shape
answers every item of its pass with ``value_json`` and no ``value``, and both write
paths then skip each one as an item with no value, so the whole pass stores none of
its facts. The memory copy path already reads ``value_json`` the same way
(``vector_memory_member``).
"""

from __future__ import annotations

import json
import logging


def value_from_value_json(result: dict, logger: logging.Logger) -> dict:
    """*result* with each write that holds its fact only as ``value_json`` given it as ``value``.

    An item is read this way only when its ``value`` is missing or null, it is not
    a delete, and its ``value_json`` is a string that decodes as JSON to anything but
    null. The decoded value is the fact the table shows in that field, so nothing is
    guessed, and the writers then treat it exactly as that ``value``. Every other
    item is left as it is, for the writers' own rules to decide (a missing or null
    value is skipped, an empty one refused): an item that also has a ``value``,
    which wins, and one whose ``value_json`` is not a string, cannot be decoded as
    JSON or decodes to null.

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
            except (ValueError, RecursionError):
                # RecursionError: nesting too deep to decode, which skips this item only.
                value = None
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
