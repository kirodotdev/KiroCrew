# SPDX-License-Identifier: Apache-2.0
"""A save changes a Bot file only where the request changes it.

Every field of the file is given every odd value, then each kind of save runs.
Either the save is refused and the file is byte for byte as written, or every
key the save was not asked to change parses back the same, in the same order.
"""

# flake8: noqa: F811 - the imported names are pytest fixtures
from __future__ import annotations

import json

import pytest
from test_mate_capabilities_field_types import _add_template, bot, kit  # noqa: F401

from kiro_crew import mate_capabilities
from kiro_crew.agent_capabilities import CapabilityError
from kiro_crew.agent_capabilities_write_back import write_back

FIELDS = (
    "description",
    "prompt",
    "systemPrompt",
    "model",
    "mcpServers",
    "tools",
    "allowedTools",
    "resources",
    "skills",
    "excludedTools",
    "toolsSettings",
    "hooks",
    "permissions",
    "includeMcpJson",
    "a key nobody has heard of",
)
ODD = {
    "null": None,
    "number": 1,
    "bool": True,
    "empty text": "",
    "text": "shell",
    "empty list": [],
    "nested": {"a": {"b": [1, 1]}},
    "duplicates": ["x", "x"],
    "non-text entries": [1, {"name": "custom"}, None],
    "unknown key": {"never seen": None},
}
SERVER = {"command": "t", "autoApprove": []}
# What each save is asked to change, and the list entries it is asked to take out.
SAVES = {
    "set a tool": ([("tools", "extra", True)], {"tools"}, []),
    "set the prompt": ([("prompt", "prompt", "new")], {"prompt", "systemPrompt"}, []),
    "set the model": ([("model", "model", "auto")], {"model"}, []),
    "add a server": ([("mcpServers", "docs", {"command": "d"})], {"mcpServers"}, []),
    "remove a server": (
        [("mcpServers", "tickets", None)],
        {"mcpServers", "tools", "allowedTools"},
        ["@tickets"],
    ),
    "add an agent": (
        None,
        {"mcpServers", "tools", "allowedTools", "skills", "resources", "excludedTools"},
        [],
    ),
}


def _text(value) -> str:
    return json.dumps(value, sort_keys=True)


def _save(kit, operations) -> None:
    if operations is None:
        revision = kit.preview("pixel", {"template": "release-bot"})["revision"]
        kit.apply("pixel", {"template": "release-bot", "revision": revision})
        return
    revision = mate_capabilities.get("pixel", {})["revision"]
    body = {
        "revision": revision,
        "preview_token": revision,
        "operations": [
            (
                {"section": s, "id": i, "action": "remove"}
                if v is None
                else {"section": s, "id": i, "action": "set", "value": v}
            )
            for s, i, v in operations
        ],
    }
    mate_capabilities.put("pixel", body, {})


@pytest.mark.parametrize("save", SAVES)
@pytest.mark.parametrize("odd", ODD)
@pytest.mark.parametrize("field", FIELDS)
def test_a_save_changes_only_what_it_was_asked_to(bot, kit, tmp_path, field, odd, save):
    path, write = bot
    _add_template(tmp_path, skills=["triage"], excludedTools=["@jira/delete_issue"])
    before = {"name": "pixel", "mcpServers": {"tickets": SERVER}, "tools": ["@tickets"]}
    before[field] = ODD[odd]
    written = write(before)
    operations, changed, removed = SAVES[save]

    try:
        _save(kit, operations)
    except (CapabilityError, kit.WorkerKitError):
        assert path.read_bytes() == written
        return

    after = json.loads(path.read_text(encoding="utf-8"))
    untouched = (set(before) | set(after)) - changed - {"name"}
    assert {k: _text(after[k]) for k in untouched if k in after} == {
        k: _text(before[k]) for k in untouched if k in before
    }
    assert [k for k in after if k in before] == [k for k in before if k in after]
    for key in changed & set(before) & {"tools", "allowedTools", "skills", "resources",
                                        "excludedTools", "mcpServers"}:  # fmt: skip
        held = before[key]
        if _text(after.get(key)) == _text(held):
            continue
        assert isinstance(held, (list, dict)), (key, held, after.get(key))
        if isinstance(held, list):
            kept = [v for v in held if v not in removed]
            assert after.get(key, [])[: len(kept)] == kept
        else:
            for name, entry in held.items():
                if f"@{name}" not in removed:
                    assert _text(after[key][name]) == _text(entry)


def test_removing_a_listed_skill_keeps_an_entry_that_is_not_a_name():
    spec = {"skills": ["release", {"name": "custom"}]}
    remove = [{"section": "skills", "id": "release", "action": "remove"}]

    assert mate_capabilities._drop_listed_skills(spec, remove) == {"skills": [{"name": "custom"}]}


@pytest.mark.parametrize(
    "args",
    [["-y", "--registry", "url", "pkg"], ["pkg", "-y"], ["-e", "A=1", "-e", "B=2"]],
    ids=["inserted", "reordered", "a repeated flag"],
)
def test_a_server_argument_list_is_saved_in_the_order_sent(bot, kit, args):
    path, write = bot
    held = {"command": "t", "args": ["-e", "A=1"] if "-e" in args else ["-y", "pkg"]}
    write({"name": "pixel", "mcpServers": {"tickets": held}})

    _save(kit, [("mcpServers", "tickets", {"command": "t", "args": args})])

    assert json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["tickets"]["args"] == args


def test_a_hook_written_as_one_object_takes_the_list_an_add_writes():
    own, added = {"command": "echo own"}, {"command": "deny.sh"}
    raw = {"hooks": {"preToolUse": own}}

    written = write_back(raw, raw, {"hooks": {"preToolUse": [own, added]}})

    assert written == {"hooks": {"preToolUse": [own, added]}}


def test_an_empty_list_a_save_takes_out_is_taken_out():
    raw = {"args": [], "autoApprove": []}

    assert write_back(raw, raw, {}) == {"autoApprove": []}
