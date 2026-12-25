"""A stand-in for the dashboard registry leaves with the test that installed it.

Three test files put a stand-in in place of ``kiro_crew.dashboard_templates.instance`` for
one test. ``kiro_crew.dashboard.handlers.member_dashboard`` binds that module when it is
first imported, so a first import under the stand-in keeps it for the rest of the process,
and a later test that reads a Bot's dashboard fails. Each helper is called here the way
its file calls it. Each case drops the handler module first, so the handler is imported
anew in every case: by the helper, before its stand-in goes in, or, with a helper that
does not preload it, by the case itself while the stand-in is in place.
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
