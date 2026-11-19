"""The ``surface`` crew log kind, its fold, and the artifact's ``surfaces`` index.

A surface unit holds one surface's threads, access rules and status. It is written
only by the gateway and the dashboard, accepts only its own four domains, is never
aged by the retention sweep, and folds to the surface record.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.artifact_store.records import surface_ids_from_raw
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.crew_log.entry_types import SURFACE_ENTRY_TYPES, render_markdown
from kiro_crew.crew_log.errors import (
    CODE_BAD_DATA_FIELD,
    CODE_BAD_SRC,
    CODE_EVENT_TYPE_NOT_OWNED,
    CODE_NAMESPACE_VIOLATION,
    CrewLogError,
)
from kiro_crew.crew_log.schema import (
    KIND_SESSION,
    KIND_SURFACE,
    KINDS,
    SurfaceHeader,
    check_ownership,
)
from kiro_crew.crew_log.store import CrewLog, crew_log_dir
from kiro_crew.crew_log.store_retention import sweep_expired
from kiro_crew.surfaces.record import fold_surface

SURFACE = "srf_9f2c"
CANVAS = {"adapter": "canvas", "artifact": "roadmap"}
INTRO = {"section": "intro"}
PLAN = {"section": "plan"}


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


def _new_unit() -> CrewLog:
    return CrewLog.create(KIND_SURFACE, SURFACE)


def _read_surface(surface_id: str):
    """The record of *surface_id*, folded from its whole unit."""
    log = CrewLog.open(KIND_SURFACE, surface_id)
    return fold_surface(surface_id, log.iter_from(1, known=SURFACE_ENTRY_TYPES.keys()))


def _append_all(log: CrewLog) -> None:
    log.append("surface/opened", {"target": CANVAS, "name": "Roadmap"}, src="gateway")
    log.append(
        "surface/conductor_set",
        {"conversation": "dashboard:c1", "agent": "kirocrew-surface-conductor"},
        src="gateway",
    )
    log.append(
        "thread/opened",
        {"thread": "t1", "anchor": INTRO, "conversation": "dashboard:t1", "agent": "kirocrew"},
        src="dashboard",
    )
    log.append(
        "thread/opened",
        {"thread": "t2", "anchor": PLAN, "conversation": "dashboard:t2"},
        src="dashboard",
    )
    log.append(
        "thread/anchor_changed",
        {"thread": "t1", "lost": True, "last_text": "Intro"},
        src="gateway",
    )
    log.append("thread/closed", {"thread": "t2"}, src="dashboard")
    log.append(
        "access/set",
        {"default": "allow", "rules": [{"anchor": INTRO, "rule": "deny"}]},
        src="dashboard",
    )
    log.append(
        "status/set",
        {"anchor": PLAN, "state": "running", "label": "Drafting", "conversation": "dashboard:c1"},
        src="gateway",
    )
    log.append("status/set", {"anchor": INTRO, "state": "done"}, src="gateway")
    log.append("status/cleared", {"anchor": INTRO}, src="gateway")
    log.append(
        "surface/target_changed",
        {"target": {"adapter": "md", "artifact": "roadmap-doc"}},
        src="gateway",
    )


def test_surface_is_a_kind_with_its_own_header() -> None:
    assert KIND_SURFACE in KINDS
    log = _new_unit()
    assert isinstance(log.header, SurfaceHeader)
    assert log.header.to_dict()["type"] == "surface"
    assert crew_log_dir(KIND_SURFACE, SURFACE).parent.name == "surfaces"


def test_every_declared_type_folds_to_the_documented_record() -> None:
    log = _new_unit()
    _append_all(log)
    record = _read_surface(SURFACE)
    assert record.to_dict() == {
        "id": SURFACE,
        "target": {"adapter": "md", "artifact": "roadmap-doc"},
        "name": "Roadmap",
        "conductor": {"conversation": "dashboard:c1", "agent": "kirocrew-surface-conductor"},
        "threads": [
            {
                "id": "t1",
                "conversation": "dashboard:t1",
                "agent": "kirocrew",
                "anchor": None,
                "lost": True,
                "last_text": "Intro",
                "closed": False,
            },
            {
                "id": "t2",
                "conversation": "dashboard:t2",
                "agent": None,
                "anchor": PLAN,
                "lost": False,
                "last_text": None,
                "closed": True,
            },
        ],
        "access": {"default": "allow", "rules": [{"anchor": INTRO, "rule": "deny"}]},
        "status": [
            {
                "anchor": PLAN,
                "state": "running",
                "label": "Drafting",
                "conversation": "dashboard:c1",
            }
        ],
        "last_seq": 11,
    }
    # Every declared type took part, so a type added without a fold step shows here.
    assert {entry.type for entry in log.iter_from(1)} == set(SURFACE_ENTRY_TYPES)


def test_continuing_a_fold_matches_folding_the_whole_unit() -> None:
    log = _new_unit()
    _append_all(log)
    entries = list(log.iter_from(1))
    head = fold_surface(SURFACE, entries[:5])
    continued = fold_surface(SURFACE, entries[5:], into=head)
    assert continued.to_dict() == fold_surface(SURFACE, entries).to_dict()


def test_a_found_anchor_clears_lost() -> None:
    log = _new_unit()
    log.append("surface/opened", {"target": CANVAS}, src="gateway")
    log.append(
        "thread/opened",
        {"thread": "t1", "anchor": INTRO, "conversation": "dashboard:t1"},
        src="dashboard",
    )
    log.append("thread/anchor_changed", {"thread": "t1", "lost": True}, src="gateway")
    log.append("thread/anchor_changed", {"thread": "t1", "anchor": PLAN}, src="gateway")
    thread = _read_surface(SURFACE).threads["t1"]
    assert (thread.lost, thread.anchor) == (False, PLAN)


def test_status_is_keyed_by_anchor_whatever_the_key_order() -> None:
    log = _new_unit()
    log.append("status/set", {"anchor": {"a": 1, "b": 2}, "state": "running"}, src="gateway")
    log.append("status/cleared", {"anchor": {"b": 2, "a": 1}}, src="gateway")
    assert _read_surface(SURFACE).status == {}


def test_an_empty_unit_folds_to_defaults() -> None:
    record = fold_surface(SURFACE, [])
    assert record.access_default == "allow"
    assert (record.target, record.threads, record.status) == (None, {}, {})


@pytest.mark.parametrize("entry_type", sorted(SURFACE_ENTRY_TYPES))
def test_a_surface_type_is_refused_in_a_session_unit(entry_type: str) -> None:
    with pytest.raises(CrewLogError) as caught:
        check_ownership(KIND_SESSION, entry_type, "gateway")
    assert caught.value.code == CODE_EVENT_TYPE_NOT_OWNED


def test_a_session_type_is_refused_in_a_surface_unit() -> None:
    log = _new_unit()
    with pytest.raises(CrewLogError) as caught:
        log.append("turn/started", {"turn": 1}, src="gateway")
    assert caught.value.code == CODE_EVENT_TYPE_NOT_OWNED


@pytest.mark.parametrize("src", ["app:artifacts", "crew:qa", "patrol", "acp"])
def test_only_the_gateway_and_dashboard_write_a_surface_unit(src: str) -> None:
    log = _new_unit()
    with pytest.raises(CrewLogError) as caught:
        log.append("status/set", {"anchor": INTRO, "state": "running"}, src=src)
    assert caught.value.code == CODE_BAD_SRC


def test_a_guest_type_is_refused_in_a_surface_unit() -> None:
    with pytest.raises(CrewLogError) as caught:
        check_ownership(KIND_SURFACE, "app:artifacts/note", "gateway")
    assert caught.value.code == CODE_NAMESPACE_VIOLATION


def test_an_unknown_adapter_is_refused() -> None:
    log = _new_unit()
    with pytest.raises(CrewLogError) as caught:
        log.append(
            "surface/opened", {"target": {"adapter": "pptx", "artifact": "x"}}, src="gateway"
        )
    assert caught.value.code == CODE_BAD_DATA_FIELD


def test_the_retention_sweep_never_ages_a_surface_unit() -> None:
    log = _new_unit()
    log.append("surface/opened", {"target": CANVAS}, src="gateway")
    sweep_expired(0, now=4_000_000_000.0)
    assert CrewLog.exists(KIND_SURFACE, SURFACE)
    assert _read_surface(SURFACE).target == CANVAS


def test_setting_surfaces_does_not_bump_the_version(tmp_path) -> None:
    store = ArtifactStore(root=tmp_path / "artifacts")
    art = store.create(name="Roadmap", content="# Roadmap", kind="markdown")
    updated = store.set_surfaces(art.slug, [SURFACE, SURFACE, "srf_2"])
    assert updated.version == art.version
    assert updated.surfaces == [SURFACE, "srf_2"]
    assert store.get(art.slug).surfaces == [SURFACE, "srf_2"]


def test_setting_surfaces_refuses_an_invalid_id(tmp_path) -> None:
    store = ArtifactStore(root=tmp_path / "artifacts")
    art = store.create(name="Roadmap", content="# Roadmap", kind="markdown")
    with pytest.raises(CrewLogError):
        store.set_surfaces(art.slug, ["../escape"])


def test_a_record_without_the_field_loads_with_no_surfaces(tmp_path) -> None:
    store = ArtifactStore(root=tmp_path / "artifacts")
    art = store.create(name="Roadmap", content="# Roadmap", kind="markdown")
    meta_path = next((tmp_path / "artifacts").rglob("meta.json"))
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.pop("surfaces", None)
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert store.get(art.slug).surfaces == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, []),
        ("srf_1", []),
        (["srf_1", "", 3, None, "srf_1", "srf_2"], ["srf_1", "srf_2"]),
    ],
)
def test_surfaces_load_tolerantly(raw, expected) -> None:
    assert surface_ids_from_raw(raw) == expected


def test_the_reference_page_carries_the_generated_tables() -> None:
    page = Path(__file__).resolve().parents[1] / "docs/reference/crew-log/surface-types.md"
    generated = render_markdown(KIND_SURFACE).split("\n", 2)[2].replace("## `", "### `")
    assert generated.rstrip() in page.read_text(encoding="utf-8"), (
        "surface-types.md is out of step with SURFACE_ENTRY_TYPES; regenerate its "
        "Types section from render_markdown('surface')"
    )
