"""A launch of an app that already has a window shows that window, so the next call acts.

``computer_launch_app`` on an app that is already on screen still opens no second copy
and still answers with the ``Error:`` line naming the window. That window is then read
as ``computer_get_state`` reads it for the session (the target policy on the window
found, the walk, the floors, the ceiling and the cache), so the reply carries a blank
line, ``Current state:`` and the tree, and the model's next call can act on an index
from it without reading the window first. What these tests pin:

* the reply carries the tree, nothing was launched, and the next call acts on an index
  from that tree with no read in between;
* the read takes the configured budgets, without pixels, and is cached for this session
  only, and the audit names the window read;
* a window the target policy refuses gets that policy's refusal, without its title,
  and is not read;
* a read that fails gets the plain refusal, which says to read the window;
* a window holding a password field shows no value; a credential in the window title is
  redacted from the line and the tree;
* the driver's refusal text is the same sentence as before, and it carries the window;
* the server instructions say the refusal carries the window's tree.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew import mcp_instructions
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import what_changed
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    REFUSAL_DENIED_APP,
    TOOL_CLICK,
    TOOL_LAUNCH_APP,
    AppRef,
    DriverResult,
    LaunchIdentity,
    Snapshot,
)
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FAKE_LOGIN_APP,
    FAKE_SECRET_VALUE,
    FakeComputerUseBackend,
    FakeNode,
)
from kiro_crew.testing.synthetic_credentials import github_classic

_SESSION = "dashboard:main"
_OTHER = "dashboard:other"
_HEADER = "\n\nCurrent state:\n"
_PLAIN_FILES = (
    f"{ERROR_PREFIX}'Fake Files' already has a window on screen ('Documents'), so it was "
    "NOT launched again. Call computer_get_state to read it"
)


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


def _launch(app: str = FAKE_FILES_APP.name) -> str:
    return _dispatch(TOOL_LAUNCH_APP, app=app)


def _cached(app: AppRef = FAKE_FILES_APP, session_key: str = _SESSION) -> "Snapshot | None":
    return cu_index.get_shared_index().get(app.window_key, session_key=session_key)


def _index_of(title: str) -> int:
    snap = _cached()
    assert snap is not None, "no snapshot is cached"
    return next(rec.index for rec in snap.elements if rec.title == title)


def _calls(fake: FakeComputerUseBackend, name: str) -> list[dict[str, object]]:
    return [kwargs for called, kwargs in fake.calls if called == name]


class TestTheRunningWindowIsShown:
    def test_the_refusal_carries_the_tree_and_nothing_was_launched(
        self, files: FakeComputerUseBackend
    ) -> None:
        apps = files.apps
        out = _launch()
        line, _, tree = out.partition(_HEADER)
        assert line == (
            f"{ERROR_PREFIX}'Fake Files' already has a window on screen ('Documents'), so "
            f"it was NOT launched again. {cu_tools.REFUSAL_READ_AGAIN}"
        )
        assert '"Save"' in tree and '"Close"' in tree
        assert files.apps == apps
        assert [name for name, _kw in files.calls] == ["launch_app", "snapshot"]

    def test_the_next_call_acts_on_an_index_from_that_tree(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Nothing changes here, so the refresh would be made again for a moment.
        monkeypatch.setattr(what_changed, "WAIT_SECS", 0.0)
        _launch()
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_index_of("Save"))
        assert not out.startswith(ERROR_PREFIX), out
        assert len(_calls(files, "click")) == 1
        # The launch's read, the drift walk and the refresh of the click: no read
        # in between.
        assert len(_calls(files, "snapshot")) == 3

    def test_the_read_takes_the_configured_budgets_without_pixels(
        self, files: FakeComputerUseBackend
    ) -> None:
        _launch()
        [walk] = _calls(files, "snapshot")
        budget = service.snapshot_request()
        assert (walk["max_nodes"], walk["max_depth"], walk["want_image"]) == (
            budget.max_nodes,
            budget.max_depth,
            False,
        )

    def test_the_read_is_cached_for_this_session_only(self, files: FakeComputerUseBackend) -> None:
        _launch()
        assert _cached() is not None
        assert _cached(session_key=_OTHER) is None

    def test_the_audit_names_the_window_it_read(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """As a launch's row names what it started: the call's own row has no target."""
        rows: list[dict[str, object]] = []

        class _Sel:
            def log_tool_invocation(self, **kwargs: object) -> None:
                rows.append(kwargs)

        walk = files.snapshot

        def recorded(app: AppRef, req: object) -> DriverResult:
            rows.append({"snapshot": True})
            return walk(app, req)  # type: ignore[arg-type]

        monkeypatch.setattr(cu_tools, "sel", lambda: _Sel())
        monkeypatch.setattr(files, "snapshot", recorded)
        _launch()
        named = [
            at
            for at, row in enumerate(rows)
            if row.get("tool_name") == TOOL_LAUNCH_APP
            and row.get("outcome") == "allowed"
            and row.get("resources") == FAKE_FILES_APP.label
        ]
        # Once, and before the walk.
        [read] = [at for at, row in enumerate(rows) if "snapshot" in row]
        assert len(named) == 1 and named[0] < read, rows


class TestARefusedWindowIsNotNamed:
    def test_a_window_the_policy_refuses_gets_its_refusal_and_is_not_read(
        self, keystone: Path, files: FakeComputerUseBackend
    ) -> None:
        # The name the caller typed passes; the window found is titled with a denied
        # name, so the reply is the refusal any verb gives for it, without its title.
        _enable(keystone, extra_denied_apps=["Documents"])
        apps = files.apps
        assert _launch() == ERROR_PREFIX + REFUSAL_DENIED_APP.format(
            app=FAKE_FILES_APP.bundle_id, reason="added to the blocked list by the operator"
        )
        assert _calls(files, "snapshot") == []
        assert _cached() is None
        assert files.apps == apps


class TestThePlainRefusalStays:
    def test_a_read_that_fails_leaves_the_plain_refusal(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        busy = DriverResult(ok=False, text="the window is busy")
        monkeypatch.setattr(files, "snapshot", lambda app, req: busy)
        assert _launch() == _PLAIN_FILES


class TestTheTreeIsShapedAsAnyTree:
    def test_a_password_field_shows_no_value(self, files: FakeComputerUseBackend) -> None:
        out = _launch(FAKE_LOGIN_APP.name)
        assert _HEADER in out
        assert FAKE_SECRET_VALUE not in out
        snap = _cached(FAKE_LOGIN_APP)
        assert snap is not None and snap.has_secure and not snap.image_path

    def test_a_credential_in_the_window_title_is_redacted(
        self, files: FakeComputerUseBackend
    ) -> None:
        key = github_classic()
        files.apps = tuple(
            replace(ref, window_title=f"token {key}") if ref == FAKE_FILES_APP else ref
            for ref in files.apps
        )
        out = _launch()
        assert _HEADER in out
        assert key not in out


class TestTheDriverCarriesTheWindow:
    def test_run_launch_returns_the_window_it_found_with_the_same_sentence(self) -> None:
        running = AppRef(
            name="Notepad", pid=4242, bundle_id="notepad.exe", window_title="memo - Notepad"
        )
        spawned: list[str] = []
        result = cu_backend.run_launch(
            "notepad",
            resolve=lambda query: ("notepad.exe", "Notepad"),
            find=lambda name: running,
            spawn=spawned.append,
            identity=lambda target, name: LaunchIdentity(display=name, key=target),
        )
        assert isinstance(result, cu_backend.RunningResult)
        assert result.text == (
            "'Notepad' already has a window on screen ('memo - Notepad'), so it was NOT "
            "launched again. Call computer_get_state to read it"
        )
        assert result.fact == (
            "'Notepad' already has a window on screen ('memo - Notepad'), so it was NOT "
            "launched again."
        )
        assert (result.ok, result.running, spawned) == (False, running, [])

    def test_the_service_raises_with_that_window(self, files: FakeComputerUseBackend) -> None:
        with pytest.raises(cu_backend.AlreadyRunning) as raised:
            service.get_shared_service().launch_app(FAKE_FILES_APP.name)
        assert raised.value.running == FAKE_FILES_APP
        assert str(raised.value) == _PLAIN_FILES.removeprefix(ERROR_PREFIX)


def test_the_server_instructions_say_the_refusal_carries_the_tree() -> None:
    text = " ".join(mcp_instructions.COMPUTER.split())
    assert "no second copy is opened: the refusal names that window and carries its tree" in text
    assert "snapshot that instead" not in text
