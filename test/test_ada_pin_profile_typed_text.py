"""A governance PROFILE's pin of the pin-only ADA row refuses computer-use typed text."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from kiro_crew import security
from kiro_crew.computer_use import policy
from kiro_crew.computer_use.types import AppRef, PolicyConfig
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.context import current_context, scoped_context

PATTERN = r"ada\s+credentials\s+print"
COMMAND = "ada credentials print --account 1"
SESSION = "dashboard:slot1"
_APP = AppRef(name="Zibblefax", pid=4242, bundle_id="com.example.zibblefax")


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Path, list[bool]]]:
    """A fresh profiles dir, and per store walk whether it ran on an event loop."""
    directory = tmp_path / "profiles"
    directory.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", directory)
    gp.reset_store()
    seen: list[bool] = []
    real = gp._dir_fingerprint

    def _recording(path: Path) -> tuple:
        seen.append(gp._on_event_loop())
        return real(path)

    monkeypatch.setattr(gp, "_dir_fingerprint", _recording)
    yield directory, seen
    gp.reset_store()


def _bind_profile(directory: Path, deny: list[str]) -> None:
    body = {
        "name": "desk",
        "bind": {"type": "surface", "id": "dashboard"},
        "commands": {"mode": "deny", "deny": deny},
    }
    (directory / "desk.json").write_text(json.dumps(body))


def _typed(text: str = COMMAND) -> str | None:
    return policy.check_input_target(_APP, None, text, PolicyConfig(), session_key=SESSION)


@pytest.mark.parametrize("pinned", [False, True])
def test_profile_pin_refuses_typed_text(pinned: bool, store: tuple[Path, list[bool]]) -> None:
    directory, walks = store
    _bind_profile(directory, [PATTERN] if pinned else ["curl *"])
    with scoped_context(replace(current_context(), governance=None)):
        # The pin comes from the profile alone: the ceiling pins nothing.
        assert not security.pinned_builtin_command_ids()
        bound = gp.resolve_active_scope(SESSION)
        assert bound is not None and bound.name == "desk" and not bound.fallback_reason
        refusal = _typed()
    if pinned:
        assert refusal is not None and PATTERN in refusal
    else:
        assert refusal is None
    assert walks and not any(walks), "the profile store was walked on an event loop"


def test_on_the_event_loop_no_walk_and_fail_closed(
    store: tuple[Path, list[bool]], monkeypatch: pytest.MonkeyPatch
) -> None:
    directory, _walks = store
    _bind_profile(directory, ["curl *"])

    def _no_walk(path: Path) -> tuple:
        raise AssertionError("profile store walked on the event loop")

    monkeypatch.setattr(gp, "_dir_fingerprint", _no_walk)

    async def _on_loop() -> str | None:
        return _typed()

    with scoped_context(replace(current_context(), governance=None)):
        refusal = asyncio.run(_on_loop())
    assert refusal is not None and PATTERN in refusal


def test_resolution_failure_fails_closed(
    store: tuple[Path, list[bool]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("profile store unavailable")

    monkeypatch.setattr(gp, "resolve_active_scope", _raise)
    with scoped_context(replace(current_context(), governance=None)):
        assert _typed() is not None
        # A failure fails the pin-only rows closed, and turns no built-in row on:
        # every built-in ships off.
        assert _typed("rm -rf /opt/build") is None
        assert _typed("ada credentials update") is None
