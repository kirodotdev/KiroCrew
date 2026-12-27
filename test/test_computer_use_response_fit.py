"""A tree longer than the response cap keeps its notes, and the rows it cuts refuse.

The transport keeps only the first ``MAX_RESPONSE_LEN`` characters of a result. A
1,200-node page with long rows renders past that; a cut there would land mid-row and
take the truncation notes, the window origin line and the screenshot path with it,
and leave every index past it in the cache to be acted on unseen. The renderer stops
at a row boundary under ``TREE_RESPONSE_BUDGET`` with every note kept, names the
response size as the cause, and the cache keeps only the rows the model saw. What a
reply writes ahead of the tree (a launch line, an action's line, a refusal) is cut to
``AHEAD_LIMIT`` from its middle, so a window title or app name with no bound of its own
cannot push the tree's last rows past the transport's cut.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Iterator

import pytest
from computer_use_token_fixtures import WINDOWS, ModeledWindowBackend, WindowModel

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import policy, render, screencast
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.types import (
    DEFAULT_MAX_TREE_NODES,
    ERROR_PREFIX,
    SNAPSHOT_TTL_SECS,
    STATE_FILE_NAME,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    WINDOW_ORIGIN_NOTE,
    AppRef,
    ElementRec,
    Snapshot,
)
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend
from kiro_crew.validation_parts.input_bounds import MAX_RESPONSE_LEN

_SESSION = "dashboard:main"
_APP = AppRef(name="Fixture", pid=4242, bundle_id="dev.kirocrew.fixture", window_id=7)
_BOUNDS = (10.0, 20.0, 800.0, 600.0)
_ORIGIN = WINDOW_ORIGIN_NOTE.format(x=10, y=20, width=800, height=600)
_SHOT = "/tmp/kirocrew-computer-shots/shot-1-abc.jpeg"
#: Added to every titled row of the long-row page, so its walk renders past the cap.
_LONGER = " and the rest of a heading long enough to fill a wide row"


def _snap(rows: int, title: str = "row title padded to a typical web row length") -> Snapshot:
    elements = tuple(
        ElementRec(index=i, role="AXButton", title=f"{title} {i}", actions=("AXPress",), depth=2)
        for i in range(rows)
    )
    return Snapshot(
        app=_APP,
        elements=elements,
        window_title="Long page",
        truncated=True,
        window_bounds=_BOUNDS,
        image_path=_SHOT,
        image_jpeg=b"\0" * 100,
        image_width=1280,
        image_height=960,
    )


class TestTheCutKeepsTheNotes:
    def test_a_tree_over_the_budget_ends_at_a_row_with_its_notes(self):
        snap = _snap(3000)
        text = render.render_tree(snap, text_limit=500)
        assert len(text) <= render.TREE_RESPONSE_BUDGET
        assert text.shown is not None
        shown = len(text.shown)
        assert 0 < shown < 3000
        note = render.RESPONSE_CUT_NOTE.format(shown=shown, total=3000)
        lines = text.splitlines()
        cut_at = lines.index(note)
        # The line before the note is the last shown row, whole.
        assert lines[cut_at - 1].endswith(
            f'{shown - 1} button "{snap.elements[shown - 1].title}" [AXPress]'
        )
        assert text.shown == frozenset(range(shown))
        # The walk's own truncation note, the window origin and the screenshot line stay.
        assert "[tree truncated at 3000 nodes]" in text
        assert _ORIGIN in text
        assert _SHOT in text

    def test_a_tree_under_the_budget_is_shown_whole(self):
        text = render.render_tree(_snap(40), text_limit=500)
        assert text.shown is None
        assert "to fit the response size" not in text
        assert text.count('button "row title') == 40

    def test_the_cut_holds_when_redaction_lengthens_the_rows(self, monkeypatch: pytest.MonkeyPatch):
        """Redaction rewrites the joined text, so the rows it was planned from can
        render longer than measured; the cut is measured again after it."""
        real = policy.redact_result
        monkeypatch.setattr(
            policy, "redact_result", lambda text: real(text).replace("padded", "p" * 40)
        )
        text = render.render_tree(_snap(3000), text_limit=500)
        assert len(text) <= render.TREE_RESPONSE_BUDGET
        assert _ORIGIN in text


class TestTheCacheKeepsOnlyTheShownRows:
    def test_only_the_rendered_entry_is_narrowed(self):
        index = cu_index.SnapshotIndex()
        first = _snap(5)
        later = replace(_snap(5), window_title="walked again")
        index.put(first, session_key=_SESSION)
        index.put(later, session_key=_SESSION)
        index.keep_shown(first, frozenset({0}), session_key=_SESSION)
        # ``now`` is the snapshots' own stamp, so neither has aged.
        cached = index.get(first.key, session_key=_SESSION, now=first.captured_at)
        assert cached is later
        assert len(cached.elements) == 5

    def test_the_rendered_entry_keeps_its_shown_rows(self):
        index = cu_index.SnapshotIndex()
        snap = _snap(5)
        index.put(snap, session_key=_SESSION)
        index.keep_shown(snap, frozenset({0, 1}), session_key=_SESSION)
        cached = index.get(snap.key, session_key=_SESSION, now=snap.captured_at)
        assert [rec.index for rec in cached.elements] == [0, 1]
        # It says so: what is not here may still be in the window.
        assert cached.narrowed is True and snap.narrowed is False
        index.keep_shown(cached, frozenset({0, 1}), session_key=_SESSION)
        assert index.get(snap.key, session_key=_SESSION, now=snap.captured_at).narrowed is True


@pytest.fixture(name="modeled")
def modeled_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ModeledWindowBackend]:
    """The dispatcher on a scratch data home, serving the modeled windows."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / STATE_FILE_NAME).write_text(json.dumps({"enabled": True}), encoding="utf-8")
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0.0)
    monkeypatch.setattr(screencast, "emit_snapshot_frame", lambda snap: False)
    backend = ModeledWindowBackend()
    cu_backend.register_computer_use_backend(lambda: backend)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    try:
        yield backend
    finally:
        cu_backend.register_computer_use_backend(FakeComputerUseBackend)
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()


def _longer(model: WindowModel) -> WindowModel:
    def rows(recs: tuple[ElementRec, ...]) -> tuple[ElementRec, ...]:
        return tuple(replace(rec, title=rec.title + _LONGER) if rec.title else rec for rec in recs)

    return replace(model, before=rows(model.before), after=rows(model.after))


class TestThroughTheDispatcher:
    def test_a_long_page_fits_and_an_index_past_the_cut_refuses(
        self, modeled: ModeledWindowBackend
    ):
        model = _longer(WINDOWS["web-1200-r86"])
        modeled.serve(model)
        app = model.app.name
        shown = cu_tools.dispatch_tool(TOOL_GET_STATE, {"app": app}, session_key=_SESSION)
        assert len(shown) <= MAX_RESPONSE_LEN
        assert "to fit the response size" in shown
        x, y, width, height = model.bounds
        origin = WINDOW_ORIGIN_NOTE.format(
            x=round(x), y=round(y), width=round(width), height=round(height)
        )
        assert origin in shown

        # The walk read DEFAULT_MAX_TREE_NODES rows; the first one past the cut was
        # walked and cached, but not shown, so it refuses.
        count = int(shown.split("[tree cut after ", 1)[1].split(" ", 1)[0])
        assert 0 < count < DEFAULT_MAX_TREE_NODES
        refused = cu_tools.dispatch_tool(
            TOOL_CLICK, {"app": app, "element_index": count}, session_key=_SESSION
        )
        assert refused.startswith("Error:")
        assert f"element_index {count} is not in the last state" in refused
        assert modeled.acted is False

        # The last row shown is still acted on.
        cu_tools.dispatch_tool(
            TOOL_CLICK, {"app": app, "element_index": count - 1}, session_key=_SESSION
        )
        assert modeled.acted is True


#: A window title with no bound of its own, as a browser tab can carry, in words so the
#: redaction pass leaves it whole.
_LONG_TITLE = "a very long page title " * 330
#: A packaged Windows app is named by its window title, in both name and bundle id.
_PACKAGED = f"{_LONG_TITLE}- Photos"


def _long_page(**app: str) -> WindowModel:
    """The long-row page, its window renamed by *app*, so its tree fills the budget."""
    model = _longer(WINDOWS["web-1200-r86"])
    return replace(model, app=replace(model.app, **app))


def _ahead(out: str, header: str) -> str:
    """What *out* writes ahead of its tree, once the whole reply fits the transport."""
    head, sep, tree = out.partition(header)
    assert sep, out[:300]
    assert len(out) <= MAX_RESPONSE_LEN
    assert len(head) <= render.AHEAD_LIMIT
    # The tree's own cut note survived, so every row it shows reached the model.
    assert "to fit the response size" in tree
    return head


class TestTheLinesAheadOfATreeFit:
    def test_an_already_running_window_with_a_long_title(self, modeled: ModeledWindowBackend):
        modeled.serve(_long_page(window_title=_LONG_TITLE))
        out = cu_tools.dispatch_tool(
            TOOL_LAUNCH_APP, {"app": "Google Chrome"}, session_key=_SESSION
        )
        head = _ahead(out, "\n\nCurrent state:\n")
        assert head.startswith(f"{ERROR_PREFIX}'Google Chrome' already has a window on screen")
        assert head.endswith(f"so it was NOT launched again. {cu_tools.REFUSAL_READ_AGAIN}")

    def test_a_launched_window_with_a_long_title(self, modeled: ModeledWindowBackend):
        model = _long_page(window_title=_LONG_TITLE)
        modeled.serve(model)
        modeled.apps, modeled.launchable = (), (model.app,)
        out = cu_tools.dispatch_tool(
            TOOL_LAUNCH_APP, {"app": "Google Chrome"}, session_key=_SESSION
        )
        head = _ahead(out, "\n\nRefreshed state:\n")
        assert head.startswith("launched Google Chrome; its window 'a very long page title")
        assert "' is on screen after " in head

    def test_an_action_line_naming_a_long_app_name(self, modeled: ModeledWindowBackend):
        model = _long_page(name=_PACKAGED, bundle_id=_PACKAGED)
        detail = f"left-clicked (300, 400) in {_PACKAGED} 1x"
        modeled.serve(replace(model, tool=TOOL_CLICK, args={"x": 300, "y": 400}, detail=detail))
        out = cu_tools.dispatch_tool(
            TOOL_CLICK, {"app": "Photos", "x": 300, "y": 400}, session_key=_SESSION
        )
        head = _ahead(out, "\n\nRefreshed state:\n")
        assert head.startswith("left-clicked (300, 400) in a very long page title")
        assert modeled.acted is True

    def test_a_stale_refusal_naming_a_long_app_name(self, modeled: ModeledWindowBackend):
        model = _long_page(name=_PACKAGED, bundle_id=_PACKAGED)
        modeled.serve(model)
        cu_tools.dispatch_tool(TOOL_GET_STATE, {"app": "Photos"}, session_key=_SESSION)
        idx = cu_index.get_shared_index()
        snap = idx.held(model.app.window_key, session_key=_SESSION)
        assert snap is not None
        aged = replace(snap, captured_at=snap.captured_at - SNAPSHOT_TTL_SECS - 30)
        idx.put(aged, session_key=_SESSION)
        out = cu_tools.dispatch_tool(
            TOOL_CLICK, {"app": "Photos", "element_index": 0}, session_key=_SESSION
        )
        head = _ahead(out, "\n\nCurrent state:\n")
        assert head.startswith(f"{ERROR_PREFIX}state for 'a very long page title")
        assert head.endswith(f"s old. {cu_tools.REFUSAL_READ_AGAIN}")
        assert modeled.acted is False


class TestFitAhead:
    def test_a_short_text_is_unchanged(self):
        assert render.fit_ahead("left click at (1, 2)\nEffect: confirmed.") == (
            "left click at (1, 2)\nEffect: confirmed."
        )

    def test_a_long_text_keeps_both_ends_and_loses_its_middle(self):
        text = f"launched Photos; its window '{_LONG_TITLE}' is on screen after 1.0s"
        cut = render.fit_ahead(text)
        assert len(cut) <= render.AHEAD_LIMIT
        start, _, end = cut.partition("…")
        assert text.startswith(start) and text.endswith(end)
        assert len(start) > render.AHEAD_LIMIT // 3 and len(end) > render.AHEAD_LIMIT // 3

    def test_neither_cut_splits_a_grapheme_cluster(self):
        family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
        cut = render.fit_ahead(family * render.AHEAD_LIMIT)
        start, _, end = cut.partition("…")
        assert len(cut) <= render.AHEAD_LIMIT
        assert start and end
        assert len(start) % len(family) == 0 and len(end) % len(family) == 0
