# SPDX-License-Identifier: Apache-2.0
"""Write a Bot file back changed only where a save changed it (:func:`write_back`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from kiro_crew.agent_capabilities import CapabilityError
from kiro_crew.agent_capabilities_fields import FieldRefusal

_NAME_LISTS = ("tools", "allowedTools", "resources", "skills", "excludedTools")


def read_as_written(path: Path) -> dict:
    """*path*'s JSON with nothing tidied. The caller already read it safely once."""
    from kiro_crew.hooks import safe_read_file_bytes_nolink

    data = safe_read_file_bytes_nolink(str(path), str(path.parent))
    if data is None:
        raise CapabilityError("invalid_spec")
    return json.loads(data.decode("utf-8-sig"))


def write_back(raw: dict, before: dict, after: dict, top: bool = True) -> dict:
    """*raw* with what differs between the tidied *before* and *after* applied.

    A top-level list of names keeps its entries and order. A list further down,
    such as a server's ``args``, is ordered and is written as *after* has it. A
    changed top-level field holding another kind of value (``null`` where a list
    goes) is refused by name.
    """
    out = dict(raw)
    for key in {**before, **after}:
        if key in before and key in after and _same(before[key], after[key]):
            continue
        if key not in after:
            # The governance filter drops an empty ``autoApprove``; it grants nothing.
            if key != "autoApprove" or before[key] != []:
                out.pop(key, None)
            continue
        new, old = after[key], before.get(key)
        if key in out and isinstance(new, (dict, list)):
            if top and not isinstance(out[key], type(new)):
                raise FieldRefusal(key)
            if isinstance(new, dict) and isinstance(out[key], dict):
                new = write_back(out[key], old if isinstance(old, dict) else {}, new, False)
            elif top and key in _NAME_LISTS:
                old = old if isinstance(old, list) else []
                kept = [v for v in out[key] if v in new or v not in old]
                new = kept + [v for v in new if v not in old and v not in kept]
        out[key] = new
    return out


def _same(one: Any, other: Any) -> bool:
    """Equal as JSON, so ``1``, ``1.0`` and ``true`` stay apart."""
    return json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)
