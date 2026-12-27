# SPDX-License-Identifier: Apache-2.0
"""Name the field of an agent file that the capability rows cannot read.

``agent_capabilities._rows`` refuses a file whose field has the wrong type, so a
save never rewrites the owner's text into a shape they did not write. The
refusal names the field (``mcpServers.tickets.autoApprove``) so the owner knows
what to fix. A field name comes from the file's own keys and is cut short, and
no value is ever named.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew import agent_state
from kiro_crew.agent_capabilities import CapabilityError

#: The longest field name a refusal carries. Keys are the owner's own text.
_FIELD_CHARS = 200


class FieldRefusal(CapabilityError):
    """``invalid_spec`` about one field, which ``detail`` names."""

    def __init__(self, field: str, code: str = "invalid_spec", status: int = 409) -> None:
        super().__init__(code, status)
        self.detail = field[:_FIELD_CHARS]


def shown_file(member: str) -> str:
    """Where *member*'s own Bot file is, for the owner to open: ``~/...`` under home.

    ``""`` for a member that is not a Bot, whose refusal names its field only. A
    path outside the home folder is named by its file name alone. A ``KIRO_HOME``
    is read resolved, so a home folder reached through a link counts by either
    spelling.
    """
    from pathlib import Path

    from kiro_crew import mate_capabilities
    from kiro_crew.mate_config import mate_config_path

    if not mate_capabilities.binding_is_mate(member):
        return ""
    path = mate_config_path(member)
    home = Path.home()
    for root in dict.fromkeys((home, home.resolve())):
        try:
            return "~/" + path.relative_to(root).as_posix()
        except ValueError:
            continue
    return path.name


def transport_field(name: str, transport: Any) -> str:
    """The first field of *transport* the transport check refuses, as a dotted name.

    Each field is checked alone. The one rule that reads two fields (an empty
    ``url`` is allowed beside a ``command``) refuses ``url`` alone, so a whole
    entry that the check refuses is named by the server when no field is.
    """
    if isinstance(transport, dict):
        for key, value in transport.items():
            if key == "url" and "command" in transport and value == "":
                continue
            if not agent_state.capability_transport_fields_valid({key: value}):
                return f"mcpServers.{name}.{key}"
    return f"mcpServers.{name}"


def file_bytes(spec: dict) -> bytes:
    """The bytes a Bot file holding *spec* is written as on this platform.

    Measure these and write these same bytes: on Windows text mode writes every
    newline as two bytes, so a count of the text would come out short.
    """
    from kiro_crew.atomic_write import text_bytes

    return text_bytes(json.dumps(spec, indent=2) + "\n")


def require_readable_size(spec: dict, data: bytes) -> None:
    """Refuse *data* with 413 ``spec_too_large`` when the reader would refuse it."""
    field = oversize_field(spec, data)
    if field is not None:
        raise FieldRefusal(field, "spec_too_large", 413)


def oversize_field(spec: dict, data: bytes) -> str | None:
    """The largest field of *spec* when *data*, its file, is too large to read back, else ``None``.

    The agent file reader stops at ``hooks.MAX_FILE_BYTES`` so a huge file in a
    directory the user can write is never read into memory whole. A save past
    that size would succeed and leave a file that no page or route can open
    again, its removal included. The largest field is named, a server by name.
    """
    from kiro_crew import hooks

    if len(data) <= hooks.MAX_FILE_BYTES:
        return None
    sizes: dict[str, int] = {}
    for key, value in spec.items():
        if key == "mcpServers" and isinstance(value, dict) and value:
            for name, entry in value.items():
                sizes[f"mcpServers.{name}"] = len(json.dumps(entry, indent=2))
        else:
            sizes[str(key)] = len(json.dumps(value, indent=2))
    return max(sizes, key=sizes.__getitem__) if sizes else ""


def approval_names(name: str, transport: dict) -> list[str]:
    """The tool names of *transport*'s ``autoApprove``, refusing any other shape.

    A text value is not split into letters, and an object is not read as its
    keys: either would save an approval the owner never wrote.
    """
    approved = transport.get("autoApprove", [])
    if not isinstance(approved, list) or not all(isinstance(t, str) for t in approved):
        raise FieldRefusal(f"mcpServers.{name}.autoApprove")
    return approved
