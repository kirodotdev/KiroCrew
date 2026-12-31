"""Plant a retired session entry as the earlier build that owned its domain wrote it.

A retired type (``entry_types.RETIRED_SESSION_ENTRY_TYPES``) is undeclared and its domain
left ``schema.TYPE_OWNERSHIP``, so this build refuses an append of one. Logs an earlier
build wrote still hold such entries, and the readers that keep them (the folds'
vocabulary, retention, the legacy read) are tested against them, so a test appends one
with the domain owned again, only inside :func:`earlier_build_owning_retired_types`.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator

import pytest

from kiro_crew.crew_log import schema
from kiro_crew.crew_log.entry_types import RETIRED_SESSION_ENTRY_TYPES

#: One ``radar/recorded`` entry, the retired type, shaped as the Issue Radar built-in's
#: crew ledger appended it, signed ``gateway`` and naming no slot.
RADAR_RECORDED = {
    "crew_id": "c_0a1b2c3d",
    "owner": "kirodotdev",
    "repo": "KiroCrew",  # brand-ok: the repo half of the slug, an identifier
    "number": 2251,
    "event": "investigating",
    "event_kind": "investigate",
}


@contextlib.contextmanager
def earlier_build_owning_retired_types() -> Iterator[None]:
    """``TYPE_OWNERSHIP`` owns every retired type's domain again until the block ends.

    An append the writer makes on its own thread reads the same table, so a block that
    queues one holds it until the writer has drained.
    """
    domains = {entry_type.split("/", 1)[0] for entry_type in RETIRED_SESSION_ENTRY_TYPES}
    owned = schema.TYPE_OWNERSHIP[schema.KIND_SESSION] | domains
    with pytest.MonkeyPatch.context() as earlier_build:
        earlier_build.setitem(schema.TYPE_OWNERSHIP, schema.KIND_SESSION, owned)
        yield
