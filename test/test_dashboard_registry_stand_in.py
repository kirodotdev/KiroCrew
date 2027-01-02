"""A stand-in for the dashboard registry leaves with the test that installed it.

Four test files put a stand-in in place of ``kiro_crew.dashboard_templates.instance`` for
one test. ``kiro_crew.dashboard.handlers.member_dashboard`` binds that module when it is
first imported, so a first import under the stand-in keeps it for the rest of the process,
and a later test that reads a Bot's dashboard fails. Each helper is called here the way
its file calls it. Each case drops the handler module first, so the handler is imported
anew in every case: by the helper, before its stand-in goes in, or, with a helper that
does not preload it, by the case itself while the stand-in is in place. The fourth file,
``test_dynamic_dashboard``, installs its stand-ins inside two class helpers and five test
methods, so those helpers and methods are run here the way that file runs them.
"""

from __future__ import annotations

import importlib
import sys
from typing import Any

import pytest

_HANDLER = "kiro_crew.dashboard.handlers.member_dashboard"

_HELPERS: list[tuple[str, str, dict[str, Any]]] = [
    ("test_agent_panel_routes_dashboard", "_adopt_dashboard", {}),
    ("test_agent_panel_routes_dashboard", "_default_dashboard", {}),
    ("test_dashboard_page_refusal_answered", "_unadopted", {"has_page": True}),
    ("test_agent_panel_routes_page", "_page_store", {}),
]


@pytest.mark.parametrize(("module", "helper", "kwargs"), _HELPERS)
def test_the_handler_holds_the_real_registry_after_a_stand_in_test(
    monkeypatch: pytest.MonkeyPatch, module: str, helper: str, kwargs: dict[str, Any]
) -> None:
    install = getattr(importlib.import_module(module), helper)
    handlers = importlib.import_module("kiro_crew.dashboard.handlers")
    monkeypatch.delitem(sys.modules, _HANDLER, raising=False)
    monkeypatch.delattr(handlers, "member_dashboard", raising=False)

    with monkeypatch.context() as patch:
        install(patch, **kwargs)
        stand_in = sys.modules["kiro_crew.dashboard_templates.instance"]
        assert importlib.import_module("kiro_crew.dashboard_templates").instance is stand_in
        member_dashboard = importlib.import_module(_HANDLER)
    registry = importlib.import_module("kiro_crew.dashboard_templates.instance")

    assert registry is not stand_in
    assert member_dashboard.instance is registry


def test_the_stand_in_answers_both_spellings_while_it_is_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_panel_routes_helpers import install_registry_stand_in

    store = object()
    install_registry_stand_in(monkeypatch, store)
    package = importlib.import_module("kiro_crew.dashboard_templates")

    assert sys.modules["kiro_crew.dashboard_templates.instance"] is store
    assert package.instance is store


def _seam_case(name: str, *args: Any) -> Any:
    """One instance seam case of ``test_dynamic_dashboard``, run as that file runs it."""
    return pytest.param(
        lambda cases, patch: getattr(cases.TestTheInstanceSeam(), name)(patch, *args), id=name
    )


_DYNAMIC_DASHBOARD_INSTALLS = [
    pytest.param(
        lambda cases, patch: cases.TestTheRealPackagePath().gate(patch, no_template=True),
        id="the package gate with no template",
    ),
    pytest.param(
        lambda cases, patch: cases.TestThePackageSeam().store(patch),
        id="the package seam's store",
    ),
    _seam_case("test_a_live_record_resolves_to_its_parsed_manifest_and_version"),
    _seam_case("test_a_record_that_cannot_be_checked_resolves_to_no_instance", "empty"),
    _seam_case("test_a_stale_record_still_resolves_because_its_own_manifest_parses"),
    _seam_case("test_a_live_record_whose_manifest_will_not_parse_resolves_to_none"),
    _seam_case("test_a_store_that_raises_resolves_to_none_rather_than_a_500"),
]


@pytest.mark.parametrize("install", _DYNAMIC_DASHBOARD_INSTALLS)
def test_the_handler_holds_the_real_registry_after_a_dynamic_dashboard_stand_in(
    monkeypatch: pytest.MonkeyPatch, install: Any
) -> None:
    cases = importlib.import_module("test_dynamic_dashboard")
    handlers = importlib.import_module("kiro_crew.dashboard.handlers")
    monkeypatch.delitem(sys.modules, _HANDLER, raising=False)
    monkeypatch.delattr(handlers, "member_dashboard", raising=False)

    with monkeypatch.context() as patch:
        install(cases, patch)
        stand_in = importlib.import_module("kiro_crew.dashboard_templates").instance
        member_dashboard = importlib.import_module(_HANDLER)
    registry = importlib.import_module("kiro_crew.dashboard_templates.instance")

    assert registry is not stand_in
    assert member_dashboard.instance is registry
