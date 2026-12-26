"""A profile that could not be loaded keeps every pin-only row refused.

The profile may be the one that pinned the ADA print row, and its bind may be
lost with it (an empty or unparseable file at boot), so no surface resolves to
it. Every surface that adds profile pins then refuses the pin-only rows, as it
did before they became pin-only.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from kiro_crew import hooks, security
from kiro_crew.computer_use import policy
from kiro_crew.computer_use.types import AppRef, PolicyConfig
from kiro_crew.dashboard.handlers.security import build_denied_commands_snapshot
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.context import current_context, scoped_context

RULE_ID = "credential-exfil-ada-credentials-print"
PATTERN = r"ada\s+credentials\s+print"
COMMAND = "ada credentials print --account 1"
SESSION = "dashboard:slot1"
_APP = AppRef(name="Zibblefax", pid=4242, bundle_id="com.example.zibblefax")
_GOOD = {
    "name": "desk",
    "bind": {"type": "surface", "id": "dashboard"},
    "commands": {"mode": "deny", "deny": [PATTERN]},
}


@pytest.fixture
def profiles_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    directory = tmp_path / "profiles"
    directory.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", directory)
    gp.reset_store()
    yield directory
    gp.reset_store()


def _gate(command: str = COMMAND) -> object:
    manager = hooks.HookManager(hooks.splice_denied_commands(hooks.HooksConfig()))
    return manager.on_tool_call(
        f"Running: {command}",
        session_key=SESSION,
        agent="kirocrew",
        tool_kind="execute",
        command=command,
        is_shell=True,
    )


def _typed(text: str = COMMAND) -> str | None:
    return policy.check_input_target(_APP, None, text, PolicyConfig(), session_key=SESSION)


def _denied(result: object) -> bool:
    return str(getattr(result, "action", "")).lower().endswith("deny")


@pytest.mark.parametrize("body", ["", '{"name": "desk", "bind": {"type": "surf', "[1, 2]"])
def test_profile_invalid_at_boot_refuses_pin_only_rows(profiles_dir: Path, body: str) -> None:
    (profiles_dir / "desk.json").write_text(body)
    with scoped_context(replace(current_context(), governance=None)):
        assert gp.resolve_active_scope(SESSION) is None, "the bind was expected to be lost"
        assert _denied(_gate())
        assert _typed() is not None
        assert security.is_denied(COMMAND) is not None
        assert PATTERN in hooks.effective_denied_regexes_from_config()
        row = next(r for r in build_denied_commands_snapshot()["builtins"] if r["id"] == RULE_ID)
        assert row["enabled"] and row["pinned"]
        # Only the pin-only rows are added: other commands keep their answer.
        assert _typed("ada credentials update") is None
        assert not _denied(_gate("ada credentials print --help"))


def test_warm_fallback_keeps_the_row_listed(profiles_dir: Path) -> None:
    path = profiles_dir / "desk.json"
    path.write_text(json.dumps(_GOOD))
    with scoped_context(replace(current_context(), governance=None)):
        assert gp.resolve_active_scope(SESSION) is not None
        path.write_text("{not json")
        bound = gp.resolve_active_scope(SESSION)
        assert bound is not None and bound.fallback_reason
        row = next(r for r in build_denied_commands_snapshot()["builtins"] if r["id"] == RULE_ID)
        assert row["enabled"] and row["pinned"]


def test_all_profiles_valid_and_unpinned_allows(profiles_dir: Path) -> None:
    (profiles_dir / "desk.json").write_text(
        json.dumps({**_GOOD, "commands": {"mode": "deny", "deny": ["curl *"]}})
    )
    with scoped_context(replace(current_context(), governance=None)):
        assert not _denied(_gate())
        assert _typed() is None
        assert security.is_denied(COMMAND) is None
        assert RULE_ID not in {r["id"] for r in build_denied_commands_snapshot()["builtins"]}


def test_valid_pinning_profile_still_refuses(profiles_dir: Path) -> None:
    (profiles_dir / "desk.json").write_text(json.dumps(_GOOD))
    with scoped_context(replace(current_context(), governance=None)):
        assert _denied(_gate())
        assert _typed() is not None


def test_event_loop_reads_the_loaded_snapshot_without_a_walk(
    profiles_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (profiles_dir / "desk.json").write_text("")
    assert gp.profile_load_failed()

    def _no_walk(path: Path) -> tuple:
        raise AssertionError("profile store walked on the event loop")

    monkeypatch.setattr(gp, "_dir_fingerprint", _no_walk)

    async def _on_loop() -> bool:
        return gp.profile_load_failed()

    assert asyncio.run(_on_loop())
