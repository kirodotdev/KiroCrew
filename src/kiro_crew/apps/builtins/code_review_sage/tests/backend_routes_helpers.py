"""Shared harness for the Code Review Sage backend-route tests (``test_backend_routes*.py``).

``_load_routes_module`` loads a private copy of ``backend/routes.py`` for one test. The kept
``test_backend_routes.py`` and its planted_links, consolidation, run_lifecycle and followup
parts import it from here, as do the endpoint tests that call the route handlers, and
``test_review_queue.py`` and ``test_user_repos.py`` reach it through the kept file. A helper
only one part uses stays in that part.
"""

import pytest

from kiro_crew.testing.module_table import load_private_copy


def _load_routes_module():
    # The copy is registered only while its body runs, so nothing outlives the call.
    with pytest.MonkeyPatch.context() as patcher:
        return load_private_copy(
            "kiro_crew.apps.builtins.code_review_sage.backend.routes",
            "sage_backend_routes_under_test",
            patcher,
        )
