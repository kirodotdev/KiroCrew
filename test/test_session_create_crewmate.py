"""``_store_s_crewmate``: the crewmate whose own store a caller runs on.

A crewmate's worker runs as a template, so its attested record names the
crewmate by id (or, for an id-less crewmate, by selection) and carries its
store. The answer is that crewmate's record only when the caller's store IS
that crewmate's own; anything else, including a lookup that fails, is ``None``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import memory_stores
from kiro_crew.dashboard import session_control as sc

RECORD = SimpleNamespace(name="the crewmate's record")


def _execution(*, member_id=None, selection_kind="", selection_name="", store="mate-store"):
    return SimpleNamespace(
        member_id=member_id,
        selection_kind=selection_kind,
        selection_name=selection_name,
        store=SimpleNamespace(store_id=store),
    )


@pytest.fixture
def mate(monkeypatch):
    """Crewmate ``mate`` (id ``m-1``) whose own store is ``mate-store``."""
    cfg = SimpleNamespace(agents={"mate": RECORD})
    monkeypatch.setattr(
        sc,
        "member_config_for_id",
        lambda cfg, member_id: ("mate", RECORD) if member_id == "m-1" else ("", None),
    )
    monkeypatch.setattr(
        memory_stores,
        "require_member_memory_store",
        lambda cfg, alias, require_directory=True: f"{alias}-store",
    )
    return cfg


def test_a_worker_on_its_crewmates_store_answers_that_crewmate_by_id(mate):
    assert sc._store_s_crewmate(mate, _execution(member_id="m-1")) is RECORD


def test_an_id_less_crewmate_is_found_by_its_selection(mate):
    execution = _execution(selection_kind="member", selection_name="mate")
    assert sc._store_s_crewmate(mate, execution) is RECORD


def test_a_store_that_is_not_the_crewmates_own_answers_none(mate):
    assert sc._store_s_crewmate(mate, _execution(member_id="m-1", store="global")) is None


def test_a_caller_that_names_no_crewmate_answers_none(mate):
    assert sc._store_s_crewmate(mate, _execution(selection_kind="template")) is None


def test_an_unknown_crewmate_answers_none(mate):
    assert sc._store_s_crewmate(mate, _execution(member_id="m-gone")) is None


def test_a_failed_store_lookup_answers_none(mate, monkeypatch):
    def ambiguous(cfg, alias, require_directory=True):
        raise ValueError("two crewmates claim this store")

    monkeypatch.setattr(memory_stores, "require_member_memory_store", ambiguous)

    assert sc._store_s_crewmate(mate, _execution(member_id="m-1")) is None
