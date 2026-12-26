"""Turning Task Runner on or off in a test's own data home (``taskrunner.enabled``)."""

from __future__ import annotations

import json

import pytest
from real_data_home import refuse_real_home


def turn_task_runner_off() -> None:
    """Write ``taskrunner.enabled: false`` to the config.json of this test's data home."""
    _write_switch(False)


def turn_task_runner_on() -> None:
    """Write ``taskrunner.enabled: true``: a new install starts with Task Runner off."""
    _write_switch(True)


@pytest.fixture
def task_runner_on() -> None:
    """Task Runner turned on, for a test that starts a run and is not about the switch.

    Opt in per module with ``pytestmark = pytest.mark.usefixtures("task_runner_on")``.
    """
    turn_task_runner_on()


def _write_switch(on: bool) -> None:
    """Set the switch in this data home's config.json, keeping any other key there."""
    # Call-time import: test/conftest.py binds the fixture, and collection must not
    # load the config package for it (test_conftest_import_budget).
    from kiro_crew.config import loader

    refuse_real_home()
    path = loader.config_path()  # looked up per call: a test may patch it
    refuse_real_home(path)  # what is written, when a test patched the resolver
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    section = data.get("taskrunner")
    data["taskrunner"] = {**(section if isinstance(section, dict) else {}), "enabled": on}
    path.write_text(json.dumps(data), encoding="utf-8")
