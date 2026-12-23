"""Whether a loaded config is the defaults standing in for a file that did not parse.

``KiroCrewConfig.load()`` answers a ``config.json`` or ``config.local.json`` that is
present but does not parse with the declared defaults, and marks the snapshot
(``_base_unreadable``, ``_overlay_unreadable``). A pass that deletes by a setting the
owner may have changed asks this first: on such a snapshot the owner's value is not
known, so the pass deletes nothing by that setting, and the first pass after the
file is fixed catches up.
"""

from __future__ import annotations


def read_as_defaults(cfg: object) -> bool:
    """True when *cfg* came from a load that could not parse a config file whole."""
    return bool(getattr(cfg, "_base_unreadable", False)) or bool(
        getattr(cfg, "_overlay_unreadable", False)
    )
