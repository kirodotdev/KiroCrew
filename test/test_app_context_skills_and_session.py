"""The job and spawn errors on the backend SDK, and ``ctx.skills_dir`` and
``ctx.is_restricted_session`` (seam level 22).

What is pinned: the error names are the gateway's own classes, so an ``except`` against
either spelling catches both; ``ctx.skills_dir`` is the registration's own folder for the
context's name and no other; and ``ctx.is_restricted_session`` is the host's own predicate,
answering ``True`` for a session it has no state, no key or no record for.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import bridges, job_sdk, spawn_sdk
from kiro_crew.apps.backend_sdk import errors as sdk_errors
from kiro_crew.apps.context import AppContext
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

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

_RECOGNIZE = "kiro_crew.dashboard.handlers.cron._recognize_session"
_RESTRICTED = "kiro_crew.dashboard.handlers._shared._is_restricted_session"


def _request(state: Any, session_key: str | None = "dashboard:ui") -> SimpleNamespace:
    headers = {} if session_key is None else {"X-Session-Key": session_key}
    return SimpleNamespace(app={"state": state}, headers=headers)


def _check(ctx: AppContext, request: Any) -> bool:
    return asyncio.run(
        asyncio.wait_for(ctx.is_restricted_session(request), timeout=FALLBACK_TIMEOUT_SECS)
    )


def _never(*args: Any, **kwargs: Any) -> bool:
    raise AssertionError("the restricted-mode half ran for a session it did not recognise")


def test_both_halves_of_the_host_gate_run_in_its_order(monkeypatch, tmp_path: Path) -> None:
    from kiro_crew.history import is_incognito_transcript

    calls: list[tuple] = []

    async def recognize(state, sk, operation, *, blocks_persisted_mode):
        calls.append(("recognize", state, sk, operation, blocks_persisted_mode))
        return None

    def judge(state: Any, request: Any) -> bool:
        calls.append(("restricted", state, request))
        return request.headers["X-Session-Key"].strip() == "web:guest-1"

    monkeypatch.setattr(_RECOGNIZE, recognize)
    monkeypatch.setattr(_RESTRICTED, judge)
    ctx = _ctx(tmp_path)
    state = object()
    guest = _request(state, " web:guest-1 ")
    owner = _request(state)
    assert _check(ctx, guest) is True
    assert _check(ctx, owner) is False
    operation = f"{APP}.session_check"
    assert calls == [
        ("recognize", state, "web:guest-1", operation, is_incognito_transcript),
        ("restricted", state, guest),
        ("recognize", state, "dashboard:ui", operation, is_incognito_transcript),
        ("restricted", state, owner),
    ]


def test_a_session_the_host_does_not_recognise_is_restricted(monkeypatch, tmp_path: Path) -> None:
    async def refuse(state, sk, operation, *, blocks_persisted_mode):
        return object()

    monkeypatch.setattr(_RECOGNIZE, refuse)
    monkeypatch.setattr(_RESTRICTED, _never)
    assert _check(_ctx(tmp_path), _request(object(), "dashboard:made-up-slot")) is True


@pytest.fixture
def audit_rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    recorder = SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: recorder)
    return rows


def test_a_missing_session_key_is_restricted_and_audited_as_the_app(
    monkeypatch, tmp_path: Path, audit_rows
) -> None:
    monkeypatch.setattr(_RESTRICTED, _never)
    assert _check(_ctx(tmp_path), _request(SimpleNamespace(), None)) is True
    assert [(r["operation"], r["outcome"], r["resources"]) for r in audit_rows] == [
        (f"{APP}.session_check", "denied", "missing_session_key")
    ]


def test_a_made_up_session_key_is_restricted(monkeypatch, tmp_path: Path, audit_rows) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.cron_caller_session._probe_persisted_session",
        lambda slot_name: (False, None),
    )
    monkeypatch.setattr(_RESTRICTED, _never)
    state = SimpleNamespace(_slots={}, _restricted_keys=set(), sessions=None, subagents=None)
    assert _check(_ctx(tmp_path), _request(state, "dashboard:made-up-slot")) is True
    assert [r["outcome"] for r in audit_rows] == ["denied"]


def test_a_check_that_raises_is_restricted(monkeypatch, tmp_path: Path) -> None:
    async def broken(state, sk, operation, *, blocks_persisted_mode):
        raise RuntimeError("state unreadable")

    monkeypatch.setattr(_RECOGNIZE, broken)
    monkeypatch.setattr(_RESTRICTED, _never)
    assert _check(_ctx(tmp_path), _request(object())) is True


@pytest.mark.parametrize(
    "request_",
    [SimpleNamespace(app={}, headers={}), SimpleNamespace(headers={}), object()],
)
def test_a_request_with_no_state_is_restricted(monkeypatch, tmp_path: Path, request_) -> None:
    monkeypatch.setattr(_RESTRICTED, _never)
    assert _check(_ctx(tmp_path), request_) is True
