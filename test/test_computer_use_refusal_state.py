"""A refusal of an element that is not recognised shows the window as it is now.

Such an action acts on nothing (``test_computer_use_recognise.py`` pins when it is refused).
Its reply carries the window read again: the ``Error:`` line, a blank line,
``Current state:`` and the tree, rendered and cached as a ``computer_get_state`` read
would be, so the model's next call can use an index from that tree instead of reading
the window first. What these tests pin:

* the reply carries the tree, nothing acted, and the next call acts on an index from that
  tree with no read in between;
* the read reproduces the refused snapshot's walk budget, without pixels;
* a session that held no snapshot, and an index past the snapshot, are refused with no tree;
* a read that fails leaves the plain refusal, which says to read the window again;
* the read is audited once, before it, as an allowed call naming the window it reads;
* the tree passes the same redaction as any tree, and the refusal's sentence keeps its
  own egress pass;
* a snapshot has no age limit, and the shared index holds a bounded number of them, with no
  picture in any.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import render
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    MAX_INDEXED_WINDOWS,
    MAX_TEXT_LIMIT,
    TOOL_CLICK,
    TOOL_GET_STATE,
    DriverResult,
    Snapshot,
)
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FakeComputerUseBackend,
    FakeNode,
)
from kiro_crew.testing.synthetic_credentials import github_classic

_SESSION = "dashboard:main"
_OTHER = "dashboard:other"
_HEADER = "\n\nCurrent state:\n"


def _window(*titles: str) -> FakeNode:
    return FakeNode(
        role="AXWindow",
        title="Documents",
        children=tuple(FakeNode(role="AXButton", title=t, actions=("AXPress",)) for t in titles),
    )


@pytest.fixture(name="files")
def files_fixture(keystone: Path, fake_backend: FakeComputerUseBackend) -> FakeComputerUseBackend:
    _enable(keystone)
    fake_backend.stage_tree(FAKE_FILES_APP.key, _window("Save", "Close"))
    return fake_backend


def _cached(session_key: str = _SESSION) -> "Snapshot | None":
    return cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=session_key)


def _index_of(title: str, session_key: str = _SESSION) -> int:
    snap = _cached(session_key)
    assert snap is not None, "no snapshot is cached"
    return next(rec.index for rec in snap.elements if rec.title == title)


def _read(**args: object) -> str:
    args.setdefault("screenshot", False)
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, **args)
    assert not out.startswith(ERROR_PREFIX), out
    return out


def _clicks(fake: FakeComputerUseBackend) -> list[dict[str, object]]:
    return [kwargs for name, kwargs in fake.calls if name == "click"]


def _age(session_key: str = _SESSION) -> None:
    """This session read the window a day ago."""
    snap = _cached(session_key)
    assert snap is not None
    cu_index.get_shared_index().put(
        replace(snap, captured_at=snap.captured_at - 86_400), session_key=session_key
    )


def _snapshots(fake: FakeComputerUseBackend) -> list[dict[str, object]]:
    return [kwargs for name, kwargs in fake.calls if name == "snapshot"]


class TestADriftShowsTheWindowNow:
    def test_the_refusal_carries_the_tree_and_nothing_acted(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read()
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "Delete")
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        line, _, tree = out.partition(_HEADER)
        assert line == (
            f'{ERROR_PREFIX}element_index {index} was AXButton "Save" when computer_get_state '
            "read the window, and which element that is now cannot be told. "
            f"{cu_tools.REFUSAL_READ_AGAIN}"
        )
        assert '"Delete"' in tree and '"Close"' in tree
        assert _clicks(files) == []

    def test_the_next_call_acts_on_an_index_from_that_tree(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read()
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "Delete")
        _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        reads = len(_snapshots(files))
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_index_of("Close"))
        assert not out.startswith(ERROR_PREFIX), out
        assert len(_clicks(files)) == 1
        # The drift walk and the refresh of the click: no read in between.
        assert len(_snapshots(files)) == reads + 2

    def test_the_read_reproduces_the_refused_walk_budget_without_pixels(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read(max_tree_nodes=777, screenshot=True)
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "Delete")
        before = len(_snapshots(files))
        _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        # The walk that did not find it, then the refusal's own read.
        walks = _snapshots(files)[before:]
        assert len(walks) == 2
        assert (walks[-1]["max_nodes"], walks[-1]["want_image"]) == (777, False)

    def test_a_long_title_stays_one_short_line_ahead_of_the_whole_tree(
        self, files: FakeComputerUseBackend
    ) -> None:
        """The description is clipped, so the refusal fits the room left for it."""
        _read(text_limit=MAX_TEXT_LIMIT)
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "line\n" * 20_000)
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        line, _, tree = out.partition(_HEADER)
        assert "\n" not in line
        assert len(line) < render.RESPONSE_RESERVE
        assert render.reply_length(out) <= render.REPLY_LIMIT
        assert '"Close"' in tree
        assert _clicks(files) == []


class TestAReadHasNoAgeLimit:
    def test_an_index_from_a_day_ago_acts(self, files: FakeComputerUseBackend) -> None:
        _read()
        index = _index_of("Save")
        _age()
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        assert not out.startswith(ERROR_PREFIX), out
        assert [click["index"] for click in _clicks(files)] == [index]

    def test_what_is_not_there_any_more_is_refused_at_any_age(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read()
        index = _index_of("Save")
        _age()
        files.restage_title(FAKE_FILES_APP.key, index, "Delete")
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        assert _HEADER in out
        assert _clicks(files) == []


class TestAReadThatFails:
    def test_a_read_that_fails_leaves_the_plain_refusal(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _read()
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "Delete")
        walk, walks = files.snapshot, iter((True, False))

        def busy_after_the_first(app: object, req: object) -> DriverResult:
            if next(walks):
                return walk(app, req)  # type: ignore[arg-type]
            return DriverResult(ok=False, text="the window is busy")

        monkeypatch.setattr(files, "snapshot", busy_after_the_first)
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        assert out.startswith(f"{ERROR_PREFIX}element_index {index} was AXButton ")
        assert out.endswith("cannot be told. Call computer_get_state again.")
        assert _HEADER not in out
        assert _clicks(files) == []


class TestEveryOtherRefusalIsUnchanged:
    def test_a_session_that_held_no_snapshot_gets_no_tree(
        self, files: FakeComputerUseBackend
    ) -> None:
        _read()
        index = _index_of("Save")
        out = cu_tools.dispatch_tool(
            TOOL_CLICK, {"app": FAKE_FILES_APP.name, "element_index": index}, session_key=_OTHER
        )
        assert out == (
            f"{ERROR_PREFIX}no state for '{FAKE_FILES_APP.bundle_id}'. "
            "Call computer_get_state first."
        )
        assert _cached(_OTHER) is None

    def test_an_index_past_the_snapshot_gets_no_tree(self, files: FakeComputerUseBackend) -> None:
        _read()
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=999)
        assert out.startswith(f"{ERROR_PREFIX}element_index 999 is not in the last state")
        assert _HEADER not in out


class TestTheTreeIsShapedAsAnyTree:
    def test_a_credential_in_the_window_is_redacted_in_the_tree_and_the_line(
        self, files: FakeComputerUseBackend
    ) -> None:
        key = github_classic()
        _read()
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, f"token {key}")
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        assert _HEADER in out
        assert key not in out


def _audit_trail(
    monkeypatch: pytest.MonkeyPatch, fake: FakeComputerUseBackend
) -> list[dict[str, object]]:
    """Every SEL row the dispatcher writes, with a ``snapshot`` entry at each walk."""
    trail: list[dict[str, object]] = []

    class _Sel:
        def log_tool_invocation(self, **kwargs: object) -> None:
            trail.append(kwargs)

    walk = fake.snapshot

    def recorded(app: object, req: object) -> object:
        trail.append({"snapshot": True})
        return walk(app, req)  # type: ignore[arg-type]

    monkeypatch.setattr(cu_tools, "sel", lambda: _Sel())
    monkeypatch.setattr(fake, "snapshot", recorded)
    return trail


def _named_allows(trail: list[dict[str, object]]) -> list[int]:
    """Where in *trail* a click is audited as allowed, naming the window."""
    return [
        at
        for at, row in enumerate(trail)
        if row.get("tool_name") == TOOL_CLICK
        and row.get("outcome") == "allowed"
        and row.get("resources") == FAKE_FILES_APP.label
    ]


class TestTheReadIsAuditedWithTheWindowItReads:
    """As any read is: an allowed row naming the window, once, before the walk."""

    def test_a_drift_refusal(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _read()
        index = _index_of("Save")
        files.restage_title(FAKE_FILES_APP.key, index, "Delete")
        trail = _audit_trail(monkeypatch, files)
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=index)
        assert _HEADER in out
        walks = [at for at, row in enumerate(trail) if "snapshot" in row]
        [allowed] = _named_allows(trail)
        assert len(walks) == 2 and allowed < walks[0], trail


class TestTheIndexIsBoundedByNumber:
    def test_it_keeps_no_picture(self, files: FakeComputerUseBackend) -> None:
        out = _read(screenshot=True)
        assert "Screenshot: " in out
        held = _cached()
        assert held is not None and held.elements and held.image_jpeg == b""

    def test_the_window_read_longest_ago_goes_first(self) -> None:
        idx = cu_index.SnapshotIndex()
        for n in range(MAX_INDEXED_WINDOWS + 1):
            idx.put(Snapshot(app=FAKE_FILES_APP), session_key=f"s{n}")
        assert len(idx) == MAX_INDEXED_WINDOWS
        assert idx.app_keys("s0") == () and idx.app_keys("s1") != ()
