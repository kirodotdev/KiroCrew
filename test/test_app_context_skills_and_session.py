"""The job and spawn errors on the backend SDK, and ``ctx.skills_dir`` and
``ctx.is_restricted_session`` (seam level 22).

What is pinned: the error names are the gateway's own classes, so an ``except`` against
either spelling catches both; ``ctx.skills_dir`` is the registration's own folder for the
context's name and no other; and ``ctx.is_restricted_session`` is the host's own predicate,
answering ``True`` when it has no state to judge by.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import bridges, job_sdk, spawn_sdk
from kiro_crew.apps.backend_sdk import errors as sdk_errors
from kiro_crew.apps.context import AppContext

APP = "seam-probe"


# ── the error names ─────────────────────────────────────────────────────────


def test_the_error_names_are_exported_at_seam_level_twenty_two() -> None:
    for name in ("JobError", "SpawnError", "UnknownJobKind"):
        assert name in sdk.__all__ and name in dir(sdk), name
        assert sdk._LAZY_EXPORTS[name] == "errors", name
        assert sdk._EXPORT_LEVELS[name] == 22 <= sdk.SDK_LEVEL, name
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "errors"}
    assert routed == set(sdk_errors.__all__)


def test_the_error_names_are_the_gateway_classes() -> None:
    assert sdk.JobError is job_sdk.JobError
    assert sdk.UnknownJobKind is job_sdk.UnknownJobKind
    assert sdk.SpawnError is spawn_sdk.SpawnError
    assert issubclass(sdk.UnknownJobKind, sdk.JobError)


def test_a_spawn_decline_is_caught_and_read_through_the_public_name() -> None:
    with pytest.raises(sdk.SpawnError) as caught:
        raise spawn_sdk.SpawnError("no capacity", declined=True)
    assert caught.value.declined is True


# ── ctx.skills_dir ──────────────────────────────────────────────────────────


def _ctx(tmp_path: Path) -> AppContext:
    return AppContext(name=APP, data_dir=tmp_path / "data")


def test_skills_dir_is_the_registration_folder_of_this_app(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    assert ctx.skills_dir == bridges.app_skills_dir(APP)
    assert ctx.skills_dir.name == APP
    assert ctx.skills_dir.is_absolute()
    assert not ctx.skills_dir.exists()


def test_skills_dir_is_read_at_each_access(monkeypatch, tmp_path: Path) -> None:
    asked: list[str] = []

    def where(name: str) -> Path:
        asked.append(name)
        return tmp_path / "skills" / name

    monkeypatch.setattr(bridges, "app_skills_dir", where)
    ctx = _ctx(tmp_path)
    assert ctx.skills_dir == tmp_path / "skills" / APP
    assert ctx.skills_dir == tmp_path / "skills" / APP
    assert asked == [APP, APP]


# ── ctx.is_restricted_session ───────────────────────────────────────────────


def _request(state: Any, session_key: str = "dashboard:ui") -> SimpleNamespace:
    return SimpleNamespace(app={"state": state}, headers={"X-Session-Key": session_key})


def test_is_restricted_session_is_the_host_predicate(monkeypatch, tmp_path: Path) -> None:
    seen: list[tuple] = []

    def judge(state: Any, request: Any) -> bool:
        seen.append((state, request))
        return request.headers["X-Session-Key"] == "web:guest-1"

    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared._is_restricted_session", judge)
    ctx = _ctx(tmp_path)
    state = object()
    guest = _request(state, "web:guest-1")
    owner = _request(state)
    assert ctx.is_restricted_session(guest) is True
    assert ctx.is_restricted_session(owner) is False
    assert seen == [(state, guest), (state, owner)]


@pytest.mark.parametrize(
    "request_",
    [SimpleNamespace(app={}, headers={}), SimpleNamespace(headers={}), object()],
)
def test_a_request_with_no_state_is_restricted(monkeypatch, tmp_path: Path, request_) -> None:
    def never(state: Any, request: Any) -> bool:
        raise AssertionError("judged without a state")

    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared._is_restricted_session", never)
    assert _ctx(tmp_path).is_restricted_session(request_) is True
