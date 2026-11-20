"""Creating, reading, writing, deleting and repairing surfaces in the gateway.

The store keeps each surface's record current as it writes and resumes reads from a
savepoint beside the unit; these tests pin the write order, the repair sweep, the
per-caller type limits and the rule that a conversation's surface tag grants nothing
the unit does not confirm.
"""

from __future__ import annotations

import pytest

from kiro_crew.artifacts import ArtifactStore
from kiro_crew.crew_log.schema import KIND_SURFACE
from kiro_crew.crew_log.store import CrewLog, crew_log_dir
from kiro_crew.surfaces import store as surfaces
from kiro_crew.surfaces.store import AGENT_TYPES, PERSON_TYPES, SurfaceError

INTRO = {"section": "intro"}
PLAN = {"section": "plan"}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    surfaces.reset_for_tests()
    yield
    surfaces.reset_for_tests()


@pytest.fixture
def store(tmp_path) -> ArtifactStore:
    return ArtifactStore(root=tmp_path / "artifacts")


def _canvas(store: ArtifactStore, name: str = "Roadmap") -> str:
    return store.create(name=name, content='{"shapes": []}', kind="canvas").slug


def _person(sid: str, entry_type: str, data: dict) -> None:
    surfaces.append(sid, entry_type, data, src="dashboard", allowed=PERSON_TYPES)


def _agent(sid: str, entry_type: str, data: dict) -> None:
    surfaces.append(sid, entry_type, data, src="gateway", allowed=AGENT_TYPES)


def test_create_writes_the_unit_then_the_index(store) -> None:
    slug = _canvas(store)
    version = store.get(slug).version
    record = surfaces.create(store, slug, name="Q1")
    assert record.target == {"adapter": "canvas", "artifact": slug}
    assert record.name == "Q1"
    assert CrewLog.exists(KIND_SURFACE, record.id)
    art = store.get(slug)
    assert art.surfaces == [record.id]
    assert art.version == version


def test_the_adapter_follows_the_artifact_kind(store) -> None:
    md = store.create(name="Doc", content="# Doc", kind="markdown").slug
    page = store.create(name="Page", content="<p>x</p>", kind="html").slug
    assert surfaces.create(store, md).target["adapter"] == "md"
    assert surfaces.create(store, page).target["adapter"] == "generic-file"


def test_create_refuses_a_missing_artifact(store) -> None:
    with pytest.raises(SurfaceError) as caught:
        surfaces.create(store, "no-such-doc")
    assert caught.value.code == "artifact_not_found"


def test_person_and_agent_writes_fold_into_the_record(store) -> None:
    sid = surfaces.create(store, _canvas(store)).id
    _person(
        sid,
        "surface/conductor_set",
        {"conversation": "dashboard:c1", "agent": "kirocrew-surface-conductor"},
    )
    _person(sid, "thread/opened", {"thread": "t1", "anchor": INTRO, "conversation": "dashboard:t1"})
    _person(sid, "access/set", {"default": "allow", "rules": [{"anchor": INTRO, "rule": "deny"}]})
    _agent(sid, "status/set", {"anchor": PLAN, "state": "running", "label": "Drafting"})
    record = surfaces.read(sid)
    assert record.conductor == {
        "conversation": "dashboard:c1",
        "agent": "kirocrew-surface-conductor",
    }
    assert list(record.threads) == ["t1"]
    assert record.to_dict()["access"]["rules"] == [{"anchor": INTRO, "rule": "deny"}]
    assert record.to_dict()["status"][0]["label"] == "Drafting"


@pytest.mark.parametrize(
    ("writer", "entry_type", "data"),
    [
        (_person, "status/set", {"anchor": PLAN, "state": "running"}),
        (_agent, "access/set", {"default": "deny"}),
        (_agent, "thread/opened", {"thread": "t1", "anchor": INTRO, "conversation": "x"}),
        (_person, "surface/opened", {"target": {"adapter": "md", "artifact": "x"}}),
    ],
)
def test_each_caller_writes_only_its_own_types(store, writer, entry_type, data) -> None:
    sid = surfaces.create(store, _canvas(store)).id
    with pytest.raises(SurfaceError) as caught:
        writer(sid, entry_type, data)
    assert caught.value.code == "type_not_allowed"


@pytest.mark.parametrize(
    ("entry_type", "data", "code"),
    [
        ("thread/anchor_changed", {"thread": "t9", "lost": True}, "unknown_thread"),
        ("thread/anchor_changed", {"thread": "t1"}, "bad_anchor_change"),
        (
            "thread/anchor_changed",
            {"thread": "t1", "lost": True, "anchor": PLAN},
            "bad_anchor_change",
        ),
        ("thread/opened", {"thread": "t1", "anchor": INTRO, "conversation": "x"}, "thread_exists"),
        ("thread/opened", {"thread": "t2", "anchor": {}, "conversation": "x"}, "bad_anchor"),
        (
            "thread/opened",
            {"thread": "t2", "anchor": {"q": "x" * 3000}, "conversation": "x"},
            "bad_anchor",
        ),
        ("access/set", {"default": "maybe"}, "bad_entry"),
    ],
)
def test_the_writer_rules_refuse_before_anything_lands(store, entry_type, data, code) -> None:
    sid = surfaces.create(store, _canvas(store)).id
    _person(sid, "thread/opened", {"thread": "t1", "anchor": INTRO, "conversation": "dashboard:t1"})
    before = CrewLog.open(KIND_SURFACE, sid).last_seq
    with pytest.raises(SurfaceError) as caught:
        _person(sid, entry_type, data)
    assert caught.value.code == code
    assert CrewLog.open(KIND_SURFACE, sid).last_seq == before


def test_a_closed_thread_takes_no_more_changes(store) -> None:
    sid = surfaces.create(store, _canvas(store)).id
    _person(sid, "thread/opened", {"thread": "t1", "anchor": INTRO, "conversation": "dashboard:t1"})
    _person(sid, "thread/closed", {"thread": "t1"})
    with pytest.raises(SurfaceError) as caught:
        _person(sid, "thread/anchor_changed", {"thread": "t1", "anchor": PLAN})
    assert caught.value.code == "thread_closed"


def test_a_long_status_label_is_refused(store) -> None:
    sid = surfaces.create(store, _canvas(store)).id
    with pytest.raises(SurfaceError) as caught:
        _agent(sid, "status/set", {"anchor": PLAN, "state": "running", "label": "x" * 201})
    assert caught.value.code == "label_too_long"


def test_a_read_after_restart_resumes_from_the_savepoint(store, monkeypatch) -> None:
    sid = surfaces.create(store, _canvas(store)).id
    _agent(sid, "status/set", {"anchor": PLAN, "state": "running"})
    expected = surfaces.read(sid).to_dict()
    surfaces.reset_for_tests()

    def _no_rebuild(*_a, **_k):
        raise AssertionError("a valid savepoint must not rebuild")

    monkeypatch.setattr(surfaces, "rebuild", _no_rebuild)
    assert surfaces.read(sid).to_dict() == expected


def test_a_missing_savepoint_rebuilds_the_same_record(store) -> None:
    sid = surfaces.create(store, _canvas(store)).id
    _person(sid, "thread/opened", {"thread": "t1", "anchor": INTRO, "conversation": "dashboard:t1"})
    _agent(sid, "status/set", {"anchor": PLAN, "state": "done"})
    expected = surfaces.read(sid).to_dict()
    surfaces.reset_for_tests()
    (crew_log_dir(KIND_SURFACE, sid) / "surface-record.json").unlink()
    assert surfaces.read(sid).to_dict() == expected
    assert (crew_log_dir(KIND_SURFACE, sid) / "surface-record.json").is_file()


def test_a_damaged_savepoint_rebuilds(store) -> None:
    sid = surfaces.create(store, _canvas(store)).id
    _agent(sid, "status/set", {"anchor": PLAN, "state": "done"})
    expected = surfaces.read(sid).to_dict()
    surfaces.reset_for_tests()
    (crew_log_dir(KIND_SURFACE, sid) / "surface-record.json").write_text("{nope", encoding="utf-8")
    assert surfaces.read(sid).to_dict() == expected


def test_delete_removes_the_index_entry_then_the_unit(store) -> None:
    slug = _canvas(store)
    sid = surfaces.create(store, slug).id
    surfaces.delete(store, sid)
    assert store.get(slug).surfaces == []
    assert not CrewLog.exists(KIND_SURFACE, sid)
    with pytest.raises(SurfaceError) as caught:
        surfaces.read(sid)
    assert caught.value.code == "surface_not_found"


def test_opening_an_artifact_drops_a_surface_whose_unit_is_gone(store) -> None:
    slug = _canvas(store)
    kept = surfaces.create(store, slug).id
    store.set_surfaces(slug, [kept, "srf_gone0000000000"])
    live = surfaces.live_surfaces(store, slug)
    assert [r.id for r in live] == [kept]
    assert store.get(slug).surfaces == [kept]


def _orphan(slug: str, sid: str = "srf_orphan00000001") -> str:
    """A unit written as a create interrupted before the index write leaves it."""
    log = CrewLog.create(KIND_SURFACE, sid)
    log.append("surface/opened", {"target": {"adapter": "canvas", "artifact": slug}}, src="gateway")
    log.release_ownership()
    return sid


def test_repair_relinks_an_interrupted_create(store) -> None:
    slug = _canvas(store)
    sid = _orphan(slug)
    assert surfaces.repair(store) == {"relinked": 1, "removed": 0, "failed": 0}
    assert store.get(slug).surfaces == [sid]
    assert surfaces.repair(store) == {"relinked": 0, "removed": 0, "failed": 0}


def test_repair_removes_a_unit_whose_target_is_gone(store) -> None:
    sid = _orphan("deleted-doc")
    assert surfaces.repair(store) == {"relinked": 0, "removed": 1, "failed": 0}
    assert not CrewLog.exists(KIND_SURFACE, sid)


def _tagged_surface(store) -> str:
    sid = surfaces.create(store, _canvas(store)).id
    _person(sid, "surface/conductor_set", {"conversation": "dashboard:c1", "agent": "kirocrew"})
    _person(sid, "thread/opened", {"thread": "t1", "anchor": INTRO, "conversation": "dashboard:t1"})
    return sid


def test_a_tag_the_unit_confirms_names_the_surface(store) -> None:
    sid = _tagged_surface(store)
    assert surfaces.surface_for_conversation("dashboard:c1", {"id": sid}) == (sid, "")
    assert surfaces.surface_for_conversation("dashboard:t1", {"id": sid, "thread": "t1"}) == (
        sid,
        "t1",
    )


@pytest.mark.parametrize(
    ("slot", "tag"),
    [
        ("dashboard:intruder", "conductor"),
        ("dashboard:intruder", "thread"),
        ("dashboard:t1", "conductor"),
        ("dashboard:c1", None),
        ("dashboard:c1", "not-a-surface"),
    ],
)
def test_a_tag_the_unit_does_not_confirm_grants_nothing(store, slot, tag) -> None:
    sid = _tagged_surface(store)
    tags = {
        "conductor": {"id": sid},
        "thread": {"id": sid, "thread": "t1"},
        "not-a-surface": {"id": "dashboard:c1"},
        None: None,
    }
    assert surfaces.surface_for_conversation(slot, tags[tag]) is None


def test_a_closed_thread_no_longer_names_the_surface(store) -> None:
    sid = _tagged_surface(store)
    _person(sid, "thread/closed", {"thread": "t1"})
    assert surfaces.surface_for_conversation("dashboard:t1", {"id": sid, "thread": "t1"}) is None
