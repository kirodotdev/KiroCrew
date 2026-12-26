"""``is_third_party`` reads the first-party app names only for a name no shipped manifest declares.

A name is third party when it is not first party (``_first_party_apps``: a shipped
manifest declares it and the built-in owns its slot) and no shipped manifest declares it
(``_shipped_first_party_roots`` and ``shipped_tools``). The first-party names read every
built-in's install record, so a shipped name is answered from the shipped names alone,
and a pinned one from its own record too (a pinned app's tools beyond its frozen block
wait for approval: ``test_app_agent_tools_pinned_approval.py``).
Each ``list_apps`` row that declares ``agentTools`` asks, so a listing of built-ins reads
none of their records for it. The ``provenance`` fixture stands the three sources in.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from test_app_agent_tools_third_party import (  # noqa: F401 - autouse fixtures
    _block,
    _install,
    _quiet_sel,
    _tool,
    provenance,
)

from kiro_crew.apps import app_agent_tools
from kiro_crew.apps import manager as apps_manager
from kiro_crew.apps.builtin_adoption_pins import frozen_limit_input, load_adoption_pins

#: The module's own sources, taken before any fixture stands them in.
_REAL_SOURCES = {
    name: getattr(app_agent_tools, name)
    for name in (
        "_first_party_apps",
        "_first_party_manifest",
        "shipped_tools",
        "_shipped_first_party_roots",
    )
}


@pytest.fixture
def first_party(request: pytest.FixtureRequest) -> set[str]:
    """The names the autouse ``provenance`` fixture answers as shipped and first party."""
    return request.getfixturevalue("provenance")["first_party"]


def _install_with_tools(name: str) -> None:
    _install(name, _block(_tool(f"{name.replace('-', '_')}_note")))


def _count_first_party_reads(monkeypatch: Any) -> list[int]:
    calls: list[int] = []
    real = app_agent_tools._first_party_apps

    def counting() -> frozenset[str]:
        calls.append(1)
        return real()

    monkeypatch.setattr(app_agent_tools, "_first_party_apps", counting)
    return calls


def test_a_shipped_name_is_answered_without_the_first_party_names(monkeypatch, first_party):
    first_party.update({"app-a", "app-b"})
    calls = _count_first_party_reads(monkeypatch)

    assert app_agent_tools.is_third_party("app-a") is False
    assert app_agent_tools.is_third_party("app-b") is False
    assert calls == []


def test_a_listing_of_shipped_apps_reads_no_first_party_names(monkeypatch, first_party):
    first_party.update({"app-a", "app-b", "app-c"})
    for name in ("app-a", "app-b", "app-c"):
        _install_with_tools(name)
    calls = _count_first_party_reads(monkeypatch)

    rows = apps_manager.list_apps()

    assert [r["name"] for r in rows] == ["app-a", "app-b", "app-c"]
    assert all("agentToolsGrant" not in r for r in rows)
    assert calls == []


def test_another_name_still_reads_the_names_on_every_lookup(monkeypatch, first_party):
    # A third-party app's row asks as on main: each lookup reads the names again.
    first_party.add("built-in")
    for name in ("app-a", "app-b"):
        _install_with_tools(name)
    calls = _count_first_party_reads(monkeypatch)

    rows = apps_manager.list_apps()

    assert [[t["name"] for t in r["agentToolsGrant"]["approved"]] for r in rows] == [
        ["app_a_note"],
        ["app_b_note"],
    ]
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("in_roots", "in_tools", "trusted"), list(itertools.product((False, True), repeat=3))
)
def test_the_answer_is_mains_for_every_source(monkeypatch, in_roots, in_tools, trusted):
    # The three sources answered independently, the first-party names included when no
    # shipped manifest declares the name: third party exactly when no source claims it.
    name = "app-x"
    _install_with_tools(name)
    roots = {name: apps_manager.app_dir(name)} if in_roots else {}
    tools = tuple(app_agent_tools._collect([name], drop_clashes=False)) if in_tools else ()
    monkeypatch.setattr(app_agent_tools, "_shipped_first_party_roots", lambda: roots)
    monkeypatch.setattr(app_agent_tools, "shipped_tools", lambda: tools)
    monkeypatch.setattr(
        app_agent_tools, "_first_party_apps", lambda: frozenset({name} if trusted else ())
    )
    assert bool(tools) is in_tools, "premise: the shipped tools name the app"

    expected = not (in_roots or in_tools or trusted)
    assert app_agent_tools.is_third_party(name) is expected
    assert app_agent_tools._third_party_names(["other", name]) == ["other"] + (
        [name] if expected else []
    )


def test_a_listing_of_registered_built_ins_reads_none_of_their_records_for_it(
    monkeypatch,
):
    # The real sources: registration installs the built-ins, and a row asks
    # is_third_party only when it declares agentTools. No shipped copy declares any, so
    # the listing also holds an adopted Dev Fleet record declaring the block its pin row
    # froze: its copy is deleted, and its name is answered from those frozen tools.
    for name, real in _REAL_SOURCES.items():
        monkeypatch.setattr(app_agent_tools, name, real)
    app_agent_tools.shipped_tools.cache_clear()
    frozen = frozen_limit_input(load_adoption_pins()["dev-fleet"], "agentTools")
    assert "dev-fleet" in {t.app for t in app_agent_tools.shipped_tools()}, "premise: frozen"
    apps_manager.register_builtin_apps()
    _install("dev-fleet", frozen)
    # Adopted: installed from the pin's repository. Its name reads its own record only.
    record = apps_manager._read_installed("dev-fleet", check_consent=False)
    record.origin = "registry"
    record.source = "registry:dev-fleet"
    record.sourceUrl = load_adoption_pins()["dev-fleet"].repository
    apps_manager._write_installed("dev-fleet", record)
    asking: list[str] = []
    asked: list[str] = []
    real_owns = apps_manager.builtin_owns_installed

    def counting(name: str) -> bool:
        if asking:  # only the ownership reads a row's third-party question makes
            asked.append(name)
        return real_owns(name)

    monkeypatch.setattr(apps_manager, "builtin_owns_installed", counting)
    is_third_party = app_agent_tools.is_third_party
    rows_asked: list[str] = []

    def is_third_party_counting(name: str) -> bool:
        rows_asked.append(name)
        asking.append(name)
        try:
            return is_third_party(name)
        finally:
            asking.remove(name)

    monkeypatch.setattr(app_agent_tools, "is_third_party", is_third_party_counting)

    rows = apps_manager.list_apps()

    assert "dev-fleet" in rows_asked, "premise: the former built-in's row declares agentTools"
    assert set(rows_asked) <= {r["name"] for r in rows}
    assert asked == []


def test_one_name_is_read_fresh_on_each_lookup(monkeypatch):
    # Nothing is kept between lookups: the same unshipped name follows the names read.
    trusted: set[str] = set()
    monkeypatch.setattr(app_agent_tools, "_shipped_first_party_roots", lambda: {})
    monkeypatch.setattr(app_agent_tools, "shipped_tools", lambda: ())
    monkeypatch.setattr(app_agent_tools, "_first_party_apps", lambda: frozenset(trusted))

    assert app_agent_tools.is_third_party("app-x") is True
    trusted.add("app-x")
    assert app_agent_tools.is_third_party("app-x") is False
    trusted.clear()
    assert app_agent_tools.is_third_party("app-x") is True


def test_no_name_or_only_shipped_names_read_none(monkeypatch, first_party):
    first_party.update({"app-a", "app-b"})
    for name in ("app-a", "app-b"):
        _install_with_tools(name)
    calls = _count_first_party_reads(monkeypatch)

    # third_party_tools() passes every installed name; declared_tools() still reads the
    # names on its own when its cache is cold, so only this batch is counted here.
    assert app_agent_tools._third_party_names([]) == []
    assert app_agent_tools._third_party_names(["app-a", "app-b"]) == []
    assert calls == []


def test_the_unreadable_names_warning_comes_only_when_the_names_are_read(
    monkeypatch, caplog, first_party
):
    # The first-party read logs when it fails. A shipped name is answered without that
    # read and logs nothing; any other name reads it, logs, and answers third party.
    first_party.add("app-a")
    monkeypatch.setattr(app_agent_tools, "_first_party_apps", _REAL_SOURCES["_first_party_apps"])

    def unreadable() -> frozenset[str]:
        raise RuntimeError("a built-in record does not read")

    monkeypatch.setattr("kiro_crew.apps.execution.builtin_app_names", unreadable)
    warning = "first-party app names unreadable"

    with caplog.at_level("WARNING", logger=app_agent_tools.logger.name):
        assert app_agent_tools.is_third_party("app-a") is False
    assert warning not in caplog.text
    with caplog.at_level("WARNING", logger=app_agent_tools.logger.name):
        assert app_agent_tools.is_third_party("app-x") is True
    assert warning in caplog.text


def test_a_mixed_batch_keeps_mains_order_and_reads_once(monkeypatch, first_party):
    # Repeated unshipped names around a shipped one: kept in order, duplicates kept,
    # and the first-party names read once for the whole batch.
    first_party.add("app-s")
    calls = _count_first_party_reads(monkeypatch)

    names = app_agent_tools._third_party_names(["app-x", "app-s", "app-y", "app-x"])

    assert names == ["app-x", "app-y", "app-x"]
    assert len(calls) == 1
