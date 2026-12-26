"""The answer a channel settings save gives for a key ``config.local.json`` sets."""

from __future__ import annotations

import json
from typing import Mapping

from aiohttp import web


def overlay_value(section: str, key: str) -> tuple[bool, object]:
    """``overlay_entry(section, key)``, with an overlay nested too deep to parse setting nothing."""
    from kiro_crew.config.loader import overlay_entry

    try:
        return overlay_entry(section, key)
    except RecursionError:
        return False, None


def overlay_owned_key(section: str, staged: Mapping[str, object]) -> str:
    """The first staged key ``config.local.json`` sets, staged with another value, else ``""``.

    ``config.local.json`` merges over ``config.json``, so a save of such a key
    would write a value that never takes effect. A staged value equal to the
    overlay's own or to the one in force is not counted: it changes nothing, and
    the channel panels send fields they did not change (Teams sends every field
    it shows, WhatsApp commits its folder name on blur). The value in force is
    the one the load gives, as the GET shows it: a threshold pulled down to its
    pair, a group given its defaults, a wrong-typed value dropped. An overlay
    the load cannot read sets nothing. File IO: call it off the event loop.
    """
    from kiro_crew.config.loader import build_config, read_config_document

    pinned = {}
    for key in staged:
        sets, value = overlay_value(section, key)
        if sets:
            pinned[key] = value
    if not pinned:
        return ""
    try:
        in_force = getattr(build_config(read_config_document()), section)
    except RecursionError:
        return ""
    return next(
        (
            key
            for key, value in pinned.items()
            # JSON equality, not Python's: an overlay 1 is no echo of true.
            if json.dumps(staged[key], sort_keys=True) != json.dumps(value, sort_keys=True)
            and staged[key] != getattr(in_force, key)
        ),
        "",
    )


def overlay_owned_response(dotted_key: str) -> web.Response:
    """The Settings save's 409 for *dotted_key*, which ``config.local.json`` sets."""
    return web.json_response(
        {
            "error": f"{dotted_key} is set in config.local.json, which overrides this "
            "setting. Change or remove it there.",
            "code": "config_overlay_owned",
            "overlay_override": True,
        },
        status=409,
    )
