"""``ComputerUseConfig`` is defined in ``config.sections_computer_use``, and every path
that hands it out gives the one class.

``config.integration_sections`` imports it so a caller that imports it by that path
keeps working, and the ``config.sections`` and ``config.loader`` facades bind it by
import. A second class at any of them would split the section in two: a config built
through one path would not be an instance of the class read through another.
"""

from __future__ import annotations

import importlib

import pytest

_HOME = "kiro_crew.config.sections_computer_use"

#: The modules that hand the class out by import.
_IMPORT_PATHS = (
    "kiro_crew.config.integration_sections",
    "kiro_crew.config.sections",
    "kiro_crew.config.loader",
)


def _home_class() -> type:
    # Resolved inside each test, not at import, so a tree without the module fails
    # these tests one by one instead of stopping the file from collecting.
    return importlib.import_module(_HOME).ComputerUseConfig


def test_the_class_is_defined_in_its_own_module() -> None:
    assert _home_class().__module__ == _HOME


@pytest.mark.parametrize("path", _IMPORT_PATHS)
def test_every_import_path_hands_out_the_one_class(path: str) -> None:
    assert importlib.import_module(path).ComputerUseConfig is _home_class()


def test_a_default_config_and_a_built_section_are_that_class() -> None:
    from kiro_crew.config import loader, section_builders

    assert type(loader.KiroCrewConfig().computer_use) is _home_class()
    assert type(section_builders._build_computer_use_config({})) is _home_class()
