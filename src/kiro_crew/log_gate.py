"""Write an INFO line an operator needs while the gateway log keeps its default gate.

The ``kiro_crew`` logger is the gateway log's one level gate, and ``agent.log_level``
leaves it at WARNING by default, which drops every INFO line. A few INFO lines are
for exactly the user who runs at that default, so they are written while the gate
is at WARNING or below; an operator who sets it above WARNING silences them with
the rest.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping


def info_past_default_gate(
    logger: logging.Logger, msg: str, *args: object, extra: Mapping[str, object] | None = None
) -> None:
    """Write one INFO record on *logger* while its level gate is at WARNING or below.

    *extra* sets attributes on the record, as it does for ``Logger.info``.
    """
    if logger.isEnabledFor(logging.WARNING) and logger.manager.disable < logging.INFO:
        # ``Logger.info`` would drop it at the default gate; ``handle`` skips only
        # that level test, so the logger's filters and handlers still apply.
        logger.handle(
            logger.makeRecord(logger.name, logging.INFO, __file__, 0, msg, args, None, extra=extra)
        )
