"""The unit a stdio server falls back on when its declared ``env.PATH`` moved.

``mcp_sources._merge_command_unit`` keeps the command the previous rebuild resolved
and pairs it with the source's NEW ``args``/``env``, so a PATH edit whose directory
lacks the program still lands the person's edit. A crew-store entry without a
``command`` lays its ``args`` over that unit, and one with an ``env`` drops it
(:func:`overlay_store`), so the store's values always reach the launched unit.
"""

from __future__ import annotations

import copy

#: The keys written with one program: see ``mcp_sources._COMMAND_UNIT_KEYS``.
UNIT_KEYS = ("args", "env")


class Pin(dict):
    """A moved PATH's pin: the entry's resolved command with the new args/env."""


def pin_unit(spec: dict, command: str | None = None) -> Pin:
    """*spec*'s ``args``/``env`` as private copies, with *command* when one is given."""
    # shortcut: a program added to the new PATH later keeps this pin; re-resolve if that bites.
    unit = Pin(copy.deepcopy({k: spec[k] for k in UNIT_KEYS if k in spec}))
    if command is not None:
        unit["command"] = command
    return unit


def overlay_store(entry: dict, pins: dict, name: str, spec: dict) -> None:
    """Lay a commandless crew-store *spec* over the pending pin for *name*.

    A store ``env`` replaces the entry's whole env, so the declared PATH never reaches
    the launched unit: the entry keeps its resolved command and the pin is dropped.
    Store ``args`` alone are laid over the pin, as over the entry.
    """
    if "env" in spec:
        entry["command"] = pins.pop(name)["command"]
    else:
        pins[name].update(pin_unit(spec))
