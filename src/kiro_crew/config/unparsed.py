"""Whether a loaded config is the defaults standing in for a layer that did not read.

``KiroCrewConfig.load()`` answers a ``config.json`` or ``config.local.json`` that is
present but does not read or parse with the declared defaults, and marks the snapshot
(``_base_unreadable``, ``_overlay_unreadable``). A layer that exists as a name but reads
as absent, such as a link whose target is gone, loads as an absent file and is marked
``_config_layer_unread``. A pass that deletes by a setting the owner may have changed
asks this first: on any of these snapshots the owner's value is not known, so the pass
deletes nothing by that setting, and the first pass after the layer reads again
catches up.
"""

from __future__ import annotations


def read_as_defaults(cfg: object) -> bool:
    """True when *cfg* came from a load that could not read a config layer whole."""
    return (
        bool(getattr(cfg, "_base_unreadable", False))
        or bool(getattr(cfg, "_overlay_unreadable", False))
        or bool(getattr(cfg, "_config_layer_unread", False))
    )
