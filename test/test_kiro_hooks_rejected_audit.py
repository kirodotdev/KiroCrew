"""The security-log row for a refused hook document names the refused field.

Each refusal in ``normalize_spec_hooks`` writes one ``kiro_hooks_rejected`` row.
The row says which field failed and what it held (``field=matcher
value=^my_tool$``), plus the hook's name and command when the document has
them, so a refused matcher is never written as ``command=``.
"""

from __future__ import annotations

import pytest
from redaction_structured_cases import github_classic

import kiro_crew.agent as agent_mod
from kiro_crew.agent_materialization.kiro_hooks import (
    _MAX_HOOK_NAME_LEN,
    _MAX_HOOK_PAYLOAD_LEN,
    _MAX_SPEC_HOOK_DOCUMENTS,
    normalize_spec_hooks,
)

_CMD = "/usr/local/bin/guard.sh"


@pytest.fixture()
def events(monkeypatch) -> list:
    captured: list = []

    class _Log:
        def log(self, event) -> None:
            captured.append(event)

    monkeypatch.setattr(agent_mod, "sel", lambda: _Log())
    return captured


def _doc(**overrides) -> dict:
    doc: dict = {
        "name": "guard",
        "trigger": "PreToolUse",
        "action": {"type": "command", "command": _CMD},
    }
    doc.update(overrides)
    return doc


def _only_row(events: list) -> str:
    assert len(events) == 1, [e.resources for e in events]
    assert events[0].operation == "kiro_hooks_rejected"
    return events[0].resources


@pytest.mark.parametrize(
    ("document", "resources", "reason"),
    [
        (
            _doc(matcher="^my_tool$"),
            f"event=kiro_hooks field=matcher name=guard command={_CMD} value=^my_tool$",
            "invalid matcher",
        ),
        (
            _doc(trigger="NoSuchTrigger"),
            f"event=kiro_hooks field=trigger name=guard command={_CMD} value=NoSuchTrigger",
            "unknown trigger",
        ),
        (
            _doc(name=""),
            f"event=kiro_hooks field=name command={_CMD} value=",
            "name is empty",
        ),
        (
            _doc(name="n" * (_MAX_HOOK_NAME_LEN + 1)),
            f"event=kiro_hooks field=name command={_CMD} value={'n' * 200}",
            "name too long",
        ),
        (
            _doc(timeout=0),
            f"event=kiro_hooks field=timeout name=guard command={_CMD} value=0",
            "timeout not a positive integer",
        ),
        (
            _doc(description=3),
            f"event=kiro_hooks field=description name=guard command={_CMD} value=3",
            "description has the wrong type",
        ),
        (
            _doc(action="run it"),
            "event=kiro_hooks field=action name=guard value=run it",
            "action is not an object",
        ),
        (
            _doc(action={"type": "shell", "command": _CMD}),
            "event=kiro_hooks field=action.type name=guard value=shell",
            "unknown action type",
        ),
        (
            _doc(action={"type": "agent"}),
            "event=kiro_hooks field=action.prompt name=guard value=None",
            "agent action without prompt",
        ),
        (
            _doc(action={"type": "command", "command": ""}),
            "event=kiro_hooks field=action.command name=guard value=",
            "command action without command",
        ),
    ],
    ids=[
        "matcher",
        "trigger",
        "empty-name",
        "long-name",
        "timeout",
        "wrong-type",
        "action",
        "action-type",
        "no-prompt",
        "no-command",
    ],
)
def test_a_refused_document_names_the_field_and_the_hook(
    events, document, resources, reason
) -> None:
    assert normalize_spec_hooks([document]) == []
    assert _only_row(events) == resources
    assert events[0].error == reason


def test_an_overlong_command_is_the_value_and_not_repeated(events) -> None:
    command = "c" * (_MAX_HOOK_PAYLOAD_LEN + 1)
    normalize_spec_hooks([_doc(action={"type": "command", "command": command})])
    row = _only_row(events)
    assert row == f"event=kiro_hooks field=action.command name=guard value={'c' * 200}"
    assert events[0].error == "command too long"


def test_a_document_that_is_not_an_object(events) -> None:
    normalize_spec_hooks(["not-a-doc"])
    assert _only_row(events) == "event=kiro_hooks field=document value=not-a-doc"


def test_hooks_that_are_not_an_array(events) -> None:
    normalize_spec_hooks("hooks")
    assert _only_row(events) == "event=kiro_hooks field=hooks value=hooks"


def test_too_many_documents_names_the_count(events) -> None:
    normalize_spec_hooks([_doc()] * (_MAX_SPEC_HOOK_DOCUMENTS + 1))
    row = _only_row(events)
    assert row == f"event=kiro_hooks field=hooks value={_MAX_SPEC_HOOK_DOCUMENTS + 1}"
    assert events[0].error == "document limit exceeded"


def test_a_prompt_action_names_no_command(events) -> None:
    normalize_spec_hooks([_doc(matcher="^x$", action={"type": "agent", "prompt": "check"})])
    assert _only_row(events) == "event=kiro_hooks field=matcher name=guard value=^x$"


def test_a_credential_in_the_hook_command_is_redacted(events) -> None:
    sample = github_classic(seed=202)
    normalize_spec_hooks(
        [_doc(matcher="^x$", action={"type": "command", "command": f"run --token {sample}"})]
    )
    row = _only_row(events)
    assert "field=matcher" in row
    assert sample not in row and sample[:8] not in row


def test_a_credential_in_the_refused_value_is_redacted(events) -> None:
    sample = github_classic(seed=203)
    normalize_spec_hooks([_doc(trigger=f"x{sample}")])
    row = _only_row(events)
    assert "field=trigger" in row
    assert sample not in row and sample[:8] not in row


def test_the_object_form_row_is_unchanged(events) -> None:
    """A caller that names no field keeps the command-only row."""
    agent_mod._sel_hook_rejected("preToolUse", _CMD, "invalid matcher")
    assert _only_row(events) == f"event=preToolUse command={_CMD}"


def test_object_form_entries_not_a_list_name_the_entries(events) -> None:
    from kiro_crew.agent import _apply_user_kiro_hooks

    config: dict = {"hooks": {}}
    cfg = {"agent": {"kiro_hooks": {"preToolUse": "oops"}, "kiro_hooks_autoimport": False}}
    _apply_user_kiro_hooks(config, cfg)
    rows = [e.resources for e in events if e.operation == "kiro_hooks_rejected"]
    assert "event=preToolUse field=entries value=oops" in rows, rows


def test_object_form_unknown_event_names_the_entries(events) -> None:
    from kiro_crew.agent import _apply_user_kiro_hooks

    config: dict = {"hooks": {}}
    cfg = {"agent": {"kiro_hooks": {"noSuchEvent": ["x"]}, "kiro_hooks_autoimport": False}}
    _apply_user_kiro_hooks(config, cfg)
    rows = [e.resources for e in events if e.operation == "kiro_hooks_rejected"]
    assert "event=noSuchEvent field=entries value=['x']" in rows, rows


@pytest.mark.parametrize(
    ("hooks", "resources"),
    [
        ({"noSuchEvent": "x"}, "event=noSuchEvent field=entries value=x"),
        ({"preToolUse": ["x"]}, "event=PreToolUse field=entry value=x"),
        ("x", "event=hooks field=hooks value=x"),
    ],
    ids=["entries", "entry", "hooks"],
)
def test_a_crew_fired_spec_hook_names_the_refused_field(events, hooks, resources) -> None:
    from kiro_crew.agent_sdk import spec_hooks

    assert spec_hooks.spec_script_hooks("a1", {"hooks": hooks}) == []
    rows = [e.resources for e in events if e.operation == "kiro_hooks_rejected"]
    assert resources in rows, rows


def test_object_form_entry_without_a_command_names_the_entry(events) -> None:
    from kiro_crew.agent import _apply_user_kiro_hooks

    config: dict = {"hooks": {}}
    entries = [{"matcher": "x"}]
    cfg = {"agent": {"kiro_hooks": {"preToolUse": entries}, "kiro_hooks_autoimport": False}}
    _apply_user_kiro_hooks(config, cfg)
    rows = [e.resources for e in events if e.operation == "kiro_hooks_rejected"]
    assert "event=preToolUse field=entry value={'matcher': 'x'}" in rows, rows
