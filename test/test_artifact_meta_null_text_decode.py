"""A ``null`` name in ``meta.json`` reads as the slug, never as ``"None"``.

The default of ``str(raw.get("name", slug))`` covers only an ABSENT key, so a ``null``
name needs its own read: a page row, a Bot's read and a star toggle's write-back all see
the slug. ``created_at``, ``updated_at``, ``description`` and ``session_key`` keep ``str()``
as written, because the guards, the retention sweep and the session scope compare them: a replaced
artifact still differs from the one a caller read, and an edited widget stays edited.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.artifacts import MAX_AUTO_WIDGET_ARTIFACTS, ArtifactReplacedError, ArtifactStore
from kiro_crew.dashboard.handlers.artifacts_parts.library_reads import _scan_artifacts

_SLUG = "q3-report"
_SESSION = "chat-7-1785396512"
_COMPARED = ("created_at", "updated_at", "description", "session_key")


@pytest.fixture
def store(tmp_path):
    s = ArtifactStore(root=tmp_path / "artifacts")
    s.create(
        name="Q3 report",
        content="<p>quarterly numbers</p>",
        slug=_SLUG,
        description="numbers",
        session_key=_SESSION,
    )
    return s


def _edit(store: ArtifactStore, *, slug: str = _SLUG, **values: object) -> None:
    path = store._artifact_dir(slug) / "meta.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    for key, value in values.items():
        if value is _DROP:
            raw.pop(key, None)
        else:
            raw[key] = value
    path.write_text(json.dumps(raw), encoding="utf-8")


_DROP = object()


def test_a_null_name_lists_as_the_slug_not_the_word_none(store):
    _edit(store, name=None)
    rows = _scan_artifacts(store, store.list(), "", want_snippet=False, do_content=False)
    assert [r["name"] for r in rows if r["slug"] == _SLUG] == [_SLUG]  # the page's list route
    assert store.get(_SLUG).to_dict()["name"] == _SLUG


def test_a_null_name_reads_exactly_like_an_absent_one(store):
    _edit(store, name=_DROP)
    absent = store.get(_SLUG).name
    _edit(store, name=None)
    assert store.get(_SLUG).name == absent == _SLUG


def test_a_metadata_write_does_not_store_the_word_none_as_the_name(store):
    _edit(store, name=None)
    store.set_pinned(_SLUG, True)
    raw = json.loads((store._artifact_dir(_SLUG) / "meta.json").read_text("utf-8"))
    assert raw["name"] == _SLUG, f"a star toggle stored name {raw['name']!r}"


# ── compared fields: read through str() as written ───────────────────────────


@pytest.mark.parametrize("field", _COMPARED)
def test_a_compared_field_reads_through_str_as_written(store, field):
    _edit(store, **{field: None})
    assert getattr(store.get(_SLUG), field) == str(None)


def test_a_guarded_delete_refuses_a_replacement_whose_created_at_is_absent(store):
    _edit(store, created_at=None)
    seen = store.get(_SLUG).created_at
    _edit(store, created_at=_DROP)  # the slug now holds another generation
    with pytest.raises(ArtifactReplacedError):
        store.delete(_SLUG, expect_created_at=seen)
    with pytest.raises(ArtifactReplacedError):
        store.update(_SLUG, content="<p>stale write</p>", expect_created_at=seen)
    assert store.get(_SLUG).content == "<p>quarterly numbers</p>"


def _auto(store: ArtifactStore, slug: str) -> None:
    store.create(name=slug, content="<div>w</div>", slug=slug, kind="widget", auto_registered=True)


def test_the_sweep_keeps_an_edited_widget_whose_updated_at_is_null(store):
    for i in range(MAX_AUTO_WIDGET_ARTIFACTS + 5):
        _auto(store, f"auto-{i:03d}")
    store.update("auto-150", content="<div>refined by the agent</div>")
    _edit(store, slug="auto-150", updated_at=None)
    assert store.prune_auto_widgets() == 4
    assert "auto-150" in {a.slug for a in store.list()}, "an edited widget was deleted"


# ── left alone: what main already reads correctly ────────────────────────────


def test_well_formed_text_fields_are_unchanged(store):
    art = store.get(_SLUG)
    assert (art.name, art.description, art.session_key) == ("Q3 report", "numbers", _SESSION)
    assert art.created_at and art.created_at == art.updated_at
    assert art.created_at.endswith("+00:00")


@pytest.mark.parametrize(("value", "read_as"), [(7, "7"), (2.5, "2.5"), (False, "False"), ("", "")])
def test_a_non_null_name_reads_as_before(store, value, read_as):
    _edit(store, name=value)
    assert store.get(_SLUG).name == read_as
