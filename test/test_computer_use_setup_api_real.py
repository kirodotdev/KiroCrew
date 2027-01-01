"""The setup routes against the REAL ``kiro_crew.computer_use.setup`` module.

``test_computer_use_setup_api.py`` pins the handler against a fake module; these cases
pin that the real module's documents survive the handler's shaping unchanged, and run
verify -> ready -> reset through the routes over a stub backend.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import check_record, desktop_session, enable_state
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import setup
from kiro_crew.computer_use.types import (
    AppRef,
    DriverResult,
    ElementRec,
    PolicyConfig,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.dashboard.handlers import computer_use_setup as setup_api

OWNER = "U0OWNER0000"
#: A Linux X11 desktop as the built-in driver reports route ``x``.
X11 = desktop_session.SessionInfo(
    kind=desktop_session.KIND_X11,
    detail="X11 display :1 (Fake X Server)",
    supported=True,
    capabilities=desktop_session.capability_flags(
        tree=True, shot=True, background=True, foreground=True, window=True
    ),
    limitations=(ls.LIMIT_FOREGROUND_INPUT,),
    check_identity=(("route", "x"), ("display", ":1")),
)
PASSED = check_record.CheckEntry(
    identity=X11.check_identity, version="0", passed=True, at=0.0, detail="read 2 controls"
)


def _status(**kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = dict(
        platform="linux",
        keystone_enabled=True,
        locked=False,
        session=X11,
        check=PASSED,
    )
    args.update(kw)
    return setup.build_status(**args)


AQUA = desktop_session.SessionInfo(kind=desktop_session.KIND_AQUA, detail="desktop", supported=True)
WAYLAND = desktop_session.SessionInfo(
    kind=desktop_session.KIND_WAYLAND,
    detail="Wayland session",
    supported=False,
    capabilities=dict(desktop_session.NO_CAPS),
    limitations=(ls.R_WAYLAND,),
)
NO_DISPLAY = desktop_session.SessionInfo(
    kind=desktop_session.KIND_NONE,
    detail="no X11 display",
    supported=False,
    limitations=(ls.R_NO_DISPLAY,),
)

SCENARIOS = {
    "ready": _status(),
    "disabled": _status(keystone_enabled=False),
    "policy_locked": _status(locked=True),
    "not_configured": _status(check=None),
    "validating": _status(check=None, verifying=True),
    "error": _status(check=dataclasses.replace(PASSED, passed=False, detail="x")),
    "unnamed_desktop": _status(session=dataclasses.replace(X11, check_identity=()), check=None),
    "session0": _status(platform="windows", session=desktop_session.detect_windows(0), check=None),
    "windows_ready": _status(
        platform="windows", session=desktop_session.detect_windows(1), check=None
    ),
    "no_desktop": _status(session=NO_DISPLAY, check=None),
    "wayland": _status(session=WAYLAND, check=None),
    "mac_native": _status(platform="macos", session=AQUA, check=None),
    "mac_native_ready": _status(platform="macos", session=AQUA),
    "mac_native_waiting": _status(
        platform="macos",
        session=AQUA,
        check=dataclasses.replace(PASSED, passed=False, waiting=True, detail="still waiting"),
    ),
    "mac_native_no_session": _status(
        platform="macos", session=desktop_session.detect_macos(console_uid=0), check=None
    ),
    "unknown_os": _status(
        platform="unknown",
        session=desktop_session.SessionInfo(
            kind=desktop_session.KIND_NONE, detail="unsupported operating system", supported=False
        ),
        check=None,
    ),
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_the_handler_keeps_every_real_document_intact(name: str) -> None:
    doc = SCENARIOS[name]
    assert setup_api.shape_document(doc) == json.loads(json.dumps(doc))


def test_no_desktop_is_never_reported_as_error() -> None:
    assert SCENARIOS["session0"]["state"] == "temporarily_unavailable"
    assert SCENARIOS["session0"]["session"]["kind"] == "session0"
    assert SCENARIOS["no_desktop"]["state"] == "temporarily_unavailable"
    assert SCENARIOS["no_desktop"]["session"]["kind"] == "none"
    assert SCENARIOS["wayland"]["state"] == "unsupported"
    assert SCENARIOS["wayland"]["session"]["kind"] == "wayland"


def test_setup_fixable_refusals_name_the_settings_page() -> None:
    """The chat offers the setup button only when a refusal names this page."""
    from kiro_crew.computer_use.types import REFUSAL_DISABLED

    assert "Settings -> Computer Use" in REFUSAL_DISABLED


# ── verify -> ready -> reset through the routes ──

GEDIT = AppRef(name="gedit", pid=40, bundle_id="org.gnome.gedit", window_id=7)


class _StubBackend:
    """The shared backend as the desktop check sees it; any call but the two reads fails."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def list_apps(self) -> DriverResult:
        self.calls.append("list_apps")
        return DriverResult(ok=True, apps=(GEDIT,))

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        self.calls.append(f"snapshot:{app.name}")
        snap = Snapshot(
            app=app,
            elements=(ElementRec(index=0, role="frame"), ElementRec(index=1, role="push button")),
            image_jpeg=b"jpeg",
            image_width=320,
            image_height=200,
        )
        return DriverResult(ok=True, snapshot=snap)

    def __getattr__(self, name: str) -> Any:
        pytest.fail(f"the desktop check called {name}")


def _app() -> web.Application:
    @web.middleware
    async def owner(request: web.Request, handler):  # type: ignore[no-untyped-def]
        request["user"], request["app"] = OWNER, ""
        return await handler(request)

    app = web.Application(middlewares=[owner])
    app["state"] = SimpleNamespace(owner_id=OWNER)
    app.router.add_get("/api/computer-use/setup", setup_api.api_computer_use_setup_get)
    app.router.add_post("/api/computer-use/setup", setup_api.api_computer_use_setup_post)
    return app


def _steps(doc: dict[str, Any]) -> dict[str, str]:
    return {s["id"]: s["status"] for s in doc["steps"]}


@pytest.mark.asyncio
async def test_verify_ready_and_reset_through_the_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    backend = _StubBackend()
    monkeypatch.setattr(setup, "_home", lambda h: home)
    monkeypatch.setattr(setup, "_platform", lambda: "linux")
    monkeypatch.setattr(ls, "setup_session_info", lambda *a, **kw: X11)
    monkeypatch.setattr(backend_mod, "get_shared_backend", lambda: backend)
    monkeypatch.setattr(enable_state, "load_policy_config", lambda state=None: PolicyConfig())
    monkeypatch.setattr(setup_api, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(setup_api, "_inflight", None)
    enable_state.save_state({"enabled": True})

    async with TestClient(TestServer(_app())) as client:
        first = await (await client.get("/api/computer-use/setup")).json()
        assert first["state"] == "not_configured"
        assert _steps(first) == {"verify": "current", "ready": "pending"}
        done = await (
            await client.post("/api/computer-use/setup", json={"action": "verify"})
        ).json()
        assert done["state"] == "ready", done
        assert _steps(done) == {"verify": "done", "ready": "done"}
        assert (check_record.leaf_dir(home) / check_record.RECORD_FILE).is_file()
        reset = await (
            await client.post("/api/computer-use/setup", json={"action": "reset"})
        ).json()
    assert reset["state"] == "not_configured", reset
    assert not (check_record.leaf_dir(home) / check_record.RECORD_FILE).exists()
    assert backend.calls == ["list_apps", "snapshot:gedit"]
