"""Per-test isolation of the Crew-owned OAuth sign-in's unanswered marks."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_unanswered_crew_oauth_sign_ins():
    """Start every test with no stored client marked as unanswered.

    ``crew_oauth_dcr._unanswered`` keeps, per connection, the client id of a
    sign-in whose link was shown and never answered. A mark one test left would
    make a later test's Connect register a new client instead of reusing the
    stored one.
    """
    getattr(sys.modules.get("kiro_crew.connections.crew_oauth_dcr"), "_unanswered", {}).clear()
    yield
    getattr(sys.modules.get("kiro_crew.connections.crew_oauth_dcr"), "_unanswered", {}).clear()
