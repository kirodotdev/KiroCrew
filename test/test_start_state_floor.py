"""The floor forgets what a gateway start leaves in the process, before and after a test.

Each value below is written by production code on a path a test drives and is read by the
next start, search or page request in the same process. Driven on the real fixture code for
one cycle, so a single test sees both ends.
"""

from __future__ import annotations

import conftest_resets_apps
import conftest_resets_dashboard
import conftest_resets_launcher
import pytest

from kiro_crew import boot_image, boot_prefetch
from kiro_crew.apps import teardown
from kiro_crew.dashboard import page_files
from kiro_crew.dashboard.handlers import files

VALUES = [
    pytest.param(
        conftest_resets_launcher._imports_as_python_ships_them,
        lambda: boot_image._State.at_ready,
        lambda: setattr(boot_image._State, "at_ready", ("a_module",)),
        (),
        id="the modules of a start that was ready",
    ),
    pytest.param(
        conftest_resets_launcher._imports_as_python_ships_them,
        lambda: boot_image._State.already_loaded,
        lambda: setattr(boot_image._State, "already_loaded", frozenset({"a_module"})),
        frozenset(),
        id="the modules an image was installed over",
    ),
    pytest.param(
        conftest_resets_launcher._imports_as_python_ships_them,
        lambda: boot_prefetch.started,
        lambda: setattr(boot_prefetch, "started", True),
        False,
        id="that this process reads ahead",
    ),
    pytest.param(
        conftest_resets_dashboard._forget_dashboard_plain_caches,
        lambda: page_files._INDEX_HTML_CACHE,
        lambda: setattr(page_files, "_INDEX_HTML_CACHE", (1, "<html>")),
        None,
        id="the page of another build",
    ),
    pytest.param(
        conftest_resets_dashboard._forget_dashboard_plain_caches,
        lambda: files._GREP_REFUSALS_LOGGED,
        lambda: files._GREP_REFUSALS_LOGGED.add("no_backend"),
        set(),
        id="the refusals a search has logged",
    ),
    pytest.param(
        conftest_resets_apps._forget_app_start,
        lambda: teardown._telling,
        lambda: teardown._telling.add(object()),  # type: ignore[arg-type]
        set(),
        id="the tasks that tell an app of a closed tab",
    ),
]


@pytest.mark.parametrize("floor, value, write, cold", VALUES)
def test_a_start_leaves_nothing_to_the_next_test(floor, value, write, cold) -> None:
    guard = floor()
    write()
    next(guard)
    assert value() == cold, "a value from before the test reaches it"
    write()
    with pytest.raises(StopIteration):
        next(guard)
    assert value() == cold, "the test's own value outlives it"
