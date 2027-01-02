"""One write of the local authorization record, between its audit rows.

Every change the owner or an App's lifecycle makes to a grant goes through
:func:`write_audited`, so its rows say what the record holds:

* ``requested`` is stored first, for each change. If it cannot be, nothing is written.
* The change's own outcome (``revoked``, ``updated``) follows only once the new record is
  in place, also when syncing it then fails and the caller is told the write failed.

``requested`` with no row after it means the change was not made, or that its last row was
lost; the list of grants says which.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from kiro_crew.dashboard.local_authorization import LocalAuthorization

logger = logging.getLogger(__name__)

REQUESTED = "requested"


class Change(NamedTuple):
    """One change the write makes, as its audit rows name it."""

    operation: str
    #: The outcome once the record holds the change.
    done: str
    resources: str


def write_audited(
    store: LocalAuthorization,
    serialized: str,
    changes: Iterable[Change],
    *,
    caller: str,
    log: Callable[..., Any],
) -> None:
    """Write *serialized*, which makes *changes*, as *caller*, with *log* taking each row."""
    changes = list(changes)

    def row(change: Change, outcome: str) -> None:
        log(
            caller=caller,
            operation=change.operation,
            outcome=outcome,
            source="local-authorization",
            resources=change.resources,
            # The last row is queued: a busy log must not keep a revoke from stopping turns.
            critical=outcome == REQUESTED,
        )

    def written() -> None:
        for change in changes:
            try:
                row(change, change.done)
            except Exception:
                # The change is made: a lost row must not have it answered as failed.
                logger.warning(
                    "%s was done and its audit row was not written", change.operation, exc_info=True
                )

    for change in changes:
        row(change, REQUESTED)
    store._write(serialized, written)
