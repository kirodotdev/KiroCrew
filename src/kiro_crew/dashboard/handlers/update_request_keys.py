"""Request-scoped keys a caller sets before it dispatches ``PUT /api/agents/{name}``.

``agent_admin/crew_update.py`` reads them under the lock that commits the save. The
Owner Bot config route (``crew_api_owner_bot_config.py``) sets them; no dashboard
call does, so with every key absent the route saves as before.
"""

from __future__ import annotations

from typing import Final

#: Refuse a ``starters`` list ``409 starters_masked`` when the record loaded under
#: the lock holds a starter the roster mask hides (a list sent would delete it).
REQ_REFUSE_MASKED_STARTERS: Final = "crew_api_refuse_masked_starters"
#: Report what the save changed: the route then sets :data:`REQ_CHANGES` to
#: ``{field: (replaced, stored)}``, captured under the lock that commits the save,
#: for each field it wrote.
REQ_CAPTURE_CHANGES: Final = "crew_api_capture_changes"
REQ_CHANGES: Final = "crew_api_changes"
