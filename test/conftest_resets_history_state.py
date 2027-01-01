"""No transcript that an earlier test searched counts as searched in the next one."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_searched_transcripts():
    """``kiro_crew.history_state_places._folders`` holds, per sessions folder, how far each
    transcript was searched, when a failed search is due again and whether searches wait for
    a start's own. A later test whose folder has the same name would take them for its own."""
    places = sys.modules.get("kiro_crew.history_state_places")
    if places is not None:
        places._folders.clear()
    yield
    places = sys.modules.get("kiro_crew.history_state_places")
    if places is not None:
        places._folders.clear()
