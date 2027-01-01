"""Characterization: what ``register_hook`` answers, refusing and admitting.

Event-routing plan, Phase 0 (contract row "register_hook"). A later adapter that
routes ``register_hook`` through a new core must give an agent these same answers.
Pinned as ``main`` answers today:

* a blank ``hook_id`` is refused by the schema check before the tool body runs
  (``ValidationError``, ``hook_id: required``): the body's own
  ``"Error: hook_id is required"`` line is unreachable from a blank value;
* a caller ``_resolve_session_key_strict`` cannot name is NOT refused: it is the
  legacy Global caller the code keeps on purpose ("Unidentified legacy Global
  callers retain their existing explicit Global behavior", ``mcp_tools/control.py``),
  so the hook is registered as ``hook:<id>``;
* an Incognito or Temporary caller is refused with one fixed line and nothing is
  written to ``hooks.json``.

``hooks.json`` is shared with ``ScriptHookStore``, which keeps the owner's script
hooks as a list under the top-level key ``hooks``. The last block pins that a
registration cannot land on that key, or on any other value that is not a
registration, and that every id next to it registers as before.
"""

from __future__ import annotations

import json
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import execution_context, webhooks
from kiro_crew.execution_context import (
    bind_session_execution,
    execution_for_store,
    execution_from_record,
)
from kiro_crew.hooks import ScriptHookStore
from kiro_crew.mcp_tools import control
from kiro_crew.validation import ValidationError


@pytest.fixture(autouse=True)
def _no_sel():
    with patch.object(control.mcp_core, "sel", return_value=MagicMock()):
        yield


def _hooks_path():
    return control.mcp_core.config_dir() / "hooks.json"


def _hooks_file_bytes() -> bytes | None:
    path = _hooks_path()
    return path.read_bytes() if path.exists() else None


def test_a_blank_hook_id_is_refused_by_the_schema_check() -> None:
    before = _hooks_file_bytes()
    with pytest.raises(ValidationError, match="hook_id: required"):
        control.register_hook("register_hook", {"hook_id": "  ", "context_summary": "x"})
    assert _hooks_file_bytes() == before


def test_an_unidentified_caller_registers_a_global_hook(monkeypatch) -> None:
    monkeypatch.setattr(control.mcp_core, "_api_base", lambda: "http://[::1]:6776")
    with patch.object(control.mcp_core, "_resolve_session_key_strict", return_value=""):
        result = control.register_hook(
            "register_hook", {"hook_id": "review:pr-1", "context_summary": "wait for review"}
        )
    lines = result.splitlines()
    assert lines[0] == "Hook registered: review:pr-1"
    assert lines[1] == "Session key: hook:review:pr-1"
    assert lines[2] == "Webhook URL: http://[::1]:6776/api/hooks/agent"
    entry = json.loads(_hooks_path().read_text(encoding="utf-8"))["review:pr-1"]
    assert entry["session_key"] == "hook:review:pr-1"
    assert entry["context_summary"] == "wait for review"


def test_the_answer_sends_the_user_to_the_kind_of_token_this_url_takes() -> None:
    """A connection's token, the first kind Settings offers, is refused at the callback URL."""
    with patch.object(control.mcp_core, "_resolve_session_key_strict", return_value=""):
        result = control.register_hook(
            "register_hook", {"hook_id": "review:pr-1", "context_summary": "wait for review"}
        )
    assert "Settings > Webhooks > Advanced" in result
    assert "403 token_has_a_target" in result
    tool = next(t for t in control.schemas() if t["name"] == "register_hook")
    assert "use webhook_connection" in tool["description"]


@pytest.mark.parametrize("mode", ["incognito", "temporary"])
def test_an_incognito_or_temporary_caller_is_refused(mode: str) -> None:
    key = f"dashboard:char-{mode}"
    bind_session_execution(key, execution_for_store("", memory_mode=mode))
    before = _hooks_file_bytes()
    with patch.object(control.mcp_core, "_resolve_session_key_strict", return_value=key):
        result = control.register_hook(
            "register_hook", {"hook_id": "review:pr-1", "context_summary": "DO NOT PERSIST"}
        )
    assert result == "Error: hook registration is disabled for Incognito and Temporary sessions"
    assert _hooks_file_bytes() == before


_RESERVED = "Error: the hook id 'hooks' is reserved for the script hooks kept in hooks.json"
_NOT_A_REGISTRATION = (
    "Error: hooks.json holds something under this id that is not a webhook registration"
)


def _seed_script_hooks() -> bytes:
    """Two script hooks saved by the shipped store, one of them a PreToolUse guard."""
    store = ScriptHookStore(control.mcp_core.config_dir())
    store.create({"name": "block-prod-deploy", "event": "PreToolUse", "command": "true"})
    store.create({"name": "fmt", "event": "Stop", "command": "true"})
    return _hooks_path().read_bytes()


def _script_hook_names() -> list[str]:
    """What a fresh store loads from the file, which is what a gateway start does."""
    store = ScriptHookStore(control.mcp_core.config_dir())
    assert store._load_failed is False
    return sorted(h.name for h in store.list_all())


def _register_global(hook_id: str, summary: str = "wait for review") -> str:
    with patch.object(control.mcp_core, "_resolve_session_key_strict", return_value=""):
        return control.register_hook(
            "register_hook", {"hook_id": hook_id, "context_summary": summary}
        )


@pytest.mark.parametrize("hook_id", ["hooks", "  hooks\t"], ids=["exact", "padded"])
def test_the_script_hook_key_is_refused_as_a_hook_id(hook_id: str) -> None:
    before = _seed_script_hooks()
    result = _register_global(hook_id)
    assert result.startswith(_RESERVED)
    assert _hooks_path().read_bytes() == before
    assert _script_hook_names() == ["block-prod-deploy", "fmt"]


def test_the_script_hook_key_is_refused_before_any_hooks_file_exists() -> None:
    assert not _hooks_path().exists(), "premise: a fresh data home has no hooks.json"
    assert _register_global("hooks").startswith(_RESERVED)
    assert not _hooks_path().exists()


@pytest.mark.parametrize(
    "foreign",
    [["a", "list"], "text", 7, None, {"note": "not a registration"}],
    ids=["list", "string", "number", "null", "other-object"],
)
def test_an_id_that_holds_something_else_is_refused(foreign: object) -> None:
    _seed_script_hooks()
    path = _hooks_path()
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["release-notes"] = foreign
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    before = path.read_bytes()
    result = _register_global("release-notes")
    assert result.startswith(_NOT_A_REGISTRATION)
    assert path.read_bytes() == before


def test_a_row_with_the_callers_identity_but_no_summary_is_refused_too() -> None:
    _seed_script_hooks()
    path = _hooks_path()
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["half-row"] = {
        "session_key": "hook:half-row",
        "execution_context": execution_for_store("").to_record(),
    }
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    before = path.read_bytes()
    assert not webhooks.is_context_registration(doc["half-row"])
    assert _register_global("half-row").startswith(_NOT_A_REGISTRATION)
    assert path.read_bytes() == before


@pytest.mark.parametrize("hook_id", ["Hooks", "HOOKS", "hook", "hooks2", "hooks:pr-1", "my hooks"])
def test_an_id_next_to_the_script_hook_key_registers_as_before(hook_id: str) -> None:
    _seed_script_hooks()
    result = _register_global(hook_id)
    assert result.splitlines()[0] == f"Hook registered: {hook_id}"
    stored = json.loads(_hooks_path().read_text(encoding="utf-8"))
    assert stored[hook_id]["session_key"] == f"hook:{hook_id}"
    assert _script_hook_names() == ["block-prod-deploy", "fmt"]


def test_a_member_may_still_use_the_word_because_its_id_gets_a_prefix(monkeypatch) -> None:
    record = execution_for_store("").to_record()
    record.update(
        member_id="m1",
        store={"store_id": "m1-store", "member_id": "m1"},
        selection_kind="member",
        template_id="t",
        selection_name="m1",
    )
    member = execution_from_record({"execution_context": record})
    monkeypatch.setattr(execution_context, "capture_session_execution", lambda key: member)
    _seed_script_hooks()
    result = _register_global("hooks")
    assert result.splitlines()[0] == "Hook registered: m1-store:hooks"
    stored = json.loads(_hooks_path().read_text(encoding="utf-8"))
    assert stored["m1-store:hooks"]["session_key"] == "hook:m1-store:hooks"
    assert _script_hook_names() == ["block-prod-deploy", "fmt"]


@pytest.mark.parametrize("summary_key", ["context_summary", "summary"])
def test_a_registration_saved_earlier_is_still_replaced(summary_key: str) -> None:
    _seed_script_hooks()
    path = _hooks_path()
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["deploy"] = {"session_key": "hook:deploy", summary_key: "old", "registered_at": 1.0}
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    assert webhooks.is_context_registration(doc["deploy"])
    result = _register_global("deploy", "new")
    assert result.splitlines()[0] == "Hook registered: deploy"
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["deploy"]["context_summary"] == "new"
    assert _script_hook_names() == ["block-prod-deploy", "fmt"]


@pytest.mark.parametrize(
    ("app", "refused"),
    [("local-grant:grt_0123456789abcdef", True), ("local-grant:gone", True), ("notely", False)],
)
def test_a_grants_session_registers_no_hook_and_none_it_left_runs(app: str, refused: bool) -> None:
    from kiro_crew.dashboard.handlers.hooks_webhook_intake import _load_hook_execution

    key = "dashboard:resp-g-0a"
    execution = replace(execution_for_store(""), app=app)
    bind_session_execution(key, execution)
    before = _hooks_file_bytes()
    with patch.object(control.mcp_core, "_resolve_session_key_strict", return_value=key):
        result = control.register_hook(
            "register_hook", {"hook_id": "review:pr-1", "context_summary": "x"}
        )
    assert result.startswith("Error: a turn started by an app cannot") is refused
    assert (_hooks_file_bytes() == before) is refused

    stored = {"left": {"session_key": "hook:left", "execution_context": execution.to_record()}}
    _hooks_path().write_text(json.dumps(stored), encoding="utf-8")
    if refused:
        with pytest.raises(ValueError, match="app's grant"):
            _load_hook_execution("hook:left")
    else:
        assert _load_hook_execution("hook:left") == execution
