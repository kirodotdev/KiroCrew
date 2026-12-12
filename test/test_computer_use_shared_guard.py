"""The one exception-to-refusal seam the native drivers share.

``backend.run_guarded`` is the only place a native driver's failure becomes a
``DriverResult``. Each driver imports it under the name ``_guarded``, so its call
sites read as before while no driver can carry a copy whose wording or pointer flag
drifts from the others.
"""

from __future__ import annotations

import ast
import inspect
import logging
from pathlib import Path
from types import ModuleType

import pytest

from kiro_crew.computer_use import (
    backend,
    linux_driver,
    linux_driver_apps,
    linux_driver_elements,
    linux_driver_keys,
    linux_driver_pointer,
    macos_driver,
)
from kiro_crew.computer_use import types as cu_types
from kiro_crew.computer_use import (
    windows_driver,
)
from kiro_crew.computer_use.types import ComputerUseError, DriverResult, KeyParseError

_PACKAGE = Path(inspect.getfile(cu_types)).parent
_GUARD_NAMES = frozenset({"_guarded", "run_guarded"})


@pytest.mark.parametrize(
    "driver",
    [
        linux_driver,
        linux_driver_apps,
        linux_driver_elements,
        linux_driver_keys,
        linux_driver_pointer,
        macos_driver,
        windows_driver,
    ],
    ids=lambda module: module.__name__.split(".")[-1],
)
def test_each_native_driver_wraps_its_verbs_in_the_shared_guard(driver: ModuleType) -> None:
    """The Linux driver's verbs run in its owners, so each owner holds the seam too."""
    assert driver._guarded is backend.run_guarded


def test_only_the_seam_defines_a_guard() -> None:
    """A driver that grew its own ``_guarded`` again would bring back a second wording."""
    owners = sorted(
        path.relative_to(_PACKAGE).as_posix()
        for path in _PACKAGE.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in _GUARD_NAMES
    )
    assert owners == ["backend.py"]


def test_a_result_passes_through_untouched() -> None:
    result = DriverResult(ok=True, text="pressed element 3", took_focus=None)
    assert backend.run_guarded("click", lambda: result) is result


@pytest.mark.parametrize(
    "exc", [ComputerUseError("no such element 7"), KeyParseError("unknown key 'hyperr'")]
)
def test_a_model_facing_refusal_keeps_its_own_words(exc: ComputerUseError) -> None:
    def run() -> DriverResult:
        raise exc

    result = backend.run_guarded("press_key", run)
    assert result == DriverResult(ok=False, text=str(exc))


@pytest.mark.parametrize("moved", [True, False])
def test_a_partial_pointer_gesture_says_whether_the_pointer_moved(moved: bool) -> None:
    def run() -> DriverResult:
        raise cu_types.PartialPointerGesture(
            "only 1 of 3 input records landed", pointer_moved=moved
        )

    result = backend.run_guarded("drag", run)
    assert result == DriverResult(
        ok=False, text="only 1 of 3 input records landed", moved_pointer=moved
    )


def test_an_unexpected_failure_names_only_the_verb_and_the_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The exception's own text can hold an internal path, so the model never reads it."""

    def run() -> DriverResult:
        raise OSError("/private/var/folders/xy/internal-path-detail")

    with caplog.at_level(logging.WARNING, logger=backend.__name__):
        result = backend.run_guarded("snapshot", run)

    assert result == DriverResult(ok=False, text="snapshot failed unexpectedly (OSError)")
    [record] = [r for r in caplog.records if r.name == backend.__name__]
    assert record.levelno == logging.WARNING
    assert record.exc_info is not None and record.exc_info[0] is OSError
