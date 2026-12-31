"""Agent Plugins ``hooks.json`` rules (spec 1.1.0 §7.3.1).

Kiro Crew runs no plugin hook, so a plugin that declares one is rejected whole,
and so is one whose ``hooks.json`` breaks any rule: a hook can be the plugin's
own control over its skills and servers.
"""

from __future__ import annotations

import builtins
import errno
import json
import os

import pytest
from agent_plugins_helpers import (
    HOOKS_SCHEMA_1_1,
    MCP_SCHEMA_1_1,
    PLUGIN_SCHEMA,
    PLUGIN_SCHEMA_1_1,
    install,
    mcp,
    skill,
    symlink,
)

from kiro_crew.agent_plugins import discover_plugins
from kiro_crew.agent_plugins import hooks_config as hooks_module
from kiro_crew.agent_plugins.hooks_config import (
    HOOKS_INVALID_REASON,
    HOOKS_NOT_RUN_REASON,
    load_hooks_config,
)
from kiro_crew.agent_plugins.manifest import MANIFEST_SCHEMAS
from kiro_crew.agent_plugins.model import HookHandler, Issue

MANIFEST_1_1 = {"$schema": PLUGIN_SCHEMA_1_1, "name": "p"}
HANDLER = {"command": "node", "args": ["${PLUGIN_ROOT}/check.mjs"]}


def _hooks(hooks: object, schema: str = HOOKS_SCHEMA_1_1) -> str:
    return json.dumps({"$schema": schema, "hooks": hooks})


def _one(home, *, manifest=None, **files):
    install(home, "p", manifest=manifest or MANIFEST_1_1, **files)
    (rec,) = discover_plugins(home)
    return rec


def _problems(rec):
    assert rec.state == "invalid" and rec.reason == HOOKS_INVALID_REASON
    return [(i.entry, i.message) for i in rec.issues]


class TestDeclaredHandlers:
    def test_a_plugin_with_handlers_is_rejected_with_its_components(self, tmp_path):
        rec = _one(
            tmp_path,
            **{
                "hooks.json": _hooks({"PreToolUse": [HANDLER]}),
                "skills__s__SKILL.md": skill("s"),
                "mcp.json": mcp({"v": {"type": "stdio", "command": "node"}}, MCP_SCHEMA_1_1),
            },
        )
        assert (rec.state, rec.reason, rec.failed) == ("invalid", HOOKS_NOT_RUN_REASON, False)
        assert rec.skills == () and rec.servers == () and rec.manifest is None
        assert rec.issues == (Issue("plugin", HOOKS_NOT_RUN_REASON),)

    def test_every_event_is_read(self, tmp_path):
        install(tmp_path, "p", manifest=MANIFEST_1_1)
        root = tmp_path / "installed" / "p"
        (root / "bin").mkdir()
        (root / "bin" / "h").write_text("#!/bin/sh\n")
        verdict = hooks_module.parse_hooks_config(
            {
                "$schema": HOOKS_SCHEMA_1_1,
                "hooks": {
                    "SessionStart": [{"command": "./bin/h"}],
                    "UserPromptSubmit": [{"command": "node", "extensions": {"com.x": {"a": 1}}}],
                    "PreToolUse": [HANDLER, {"command": "python3"}],
                    "PostToolUse": [{"command": "node", "args": []}],
                    "Stop": [{"command": "node"}],
                },
            },
            os.path.realpath(root),
            HOOKS_SCHEMA_1_1,
        )
        assert verdict.problems == () and not verdict.failed
        assert [(h.event, h.index, h.command) for h in verdict.handlers] == [
            ("SessionStart", 0, "./bin/h"),
            ("UserPromptSubmit", 0, "node"),
            ("PreToolUse", 0, "node"),
            ("PreToolUse", 1, "python3"),
            ("PostToolUse", 0, "node"),
            ("Stop", 0, "node"),
        ]
        assert verdict.handlers[1].extensions == {"com.x": {"a": 1}}
        # Placeholders stay as written; expansion belongs to a launcher.
        assert verdict.handlers[2] == HookHandler(
            event="PreToolUse", index=0, command="node", args=("${PLUGIN_ROOT}/check.mjs",)
        )

    def test_no_file_or_no_events_loads_the_plugin(self, tmp_path):
        assert _one(tmp_path).state == "off"
        rec = _one(tmp_path / "other", **{"hooks.json": _hooks({})})
        assert (rec.state, rec.issues) == ("off", ())


class TestFileProblems:
    @pytest.mark.parametrize(
        "text, message",
        [
            ("{not json", "hooks.json is not valid JSON"),
            ("[]", "hooks.json must hold a JSON object"),
            (json.dumps({"hooks": {}}), "hooks.json is missing $schema"),
            (
                json.dumps({"$schema": HOOKS_SCHEMA_1_1, "hooks": {}, "x": 1}),
                "hooks.json has an unknown field (x)",
            ),
            (
                _hooks({}, "https://agent-plugins.org/schemas/1.2.0/hooks.schema.json"),
                "hooks.json targets a different version than plugin.json",
            ),
            (json.dumps({"$schema": HOOKS_SCHEMA_1_1}), "hooks.json is missing the hooks object"),
            (_hooks([]), "hooks.json is missing the hooks object"),
        ],
    )
    def test_a_file_problem_rejects_the_plugin(self, tmp_path, text, message):
        rec = _one(tmp_path, **{"hooks.json": text, "skills__s__SKILL.md": skill("s")})
        assert _problems(rec) == [(None, message)] and rec.skills == ()
        assert rec.failed is False

    def test_a_10_plugin_with_any_hooks_json_is_rejected(self, tmp_path):
        rec = _one(
            tmp_path,
            manifest={"$schema": PLUGIN_SCHEMA, "name": "p"},
            **{"hooks.json": "anything"},
        )
        assert _problems(rec) == [
            (None, "hooks.json needs Agent Plugins 1.1.0, but plugin.json targets 1.0.0")
        ]

    def test_a_hooks_json_outside_the_plugin_is_rejected(self, tmp_path):
        outside = tmp_path / "outside.json"
        outside.write_text(_hooks({}))
        root = install(tmp_path / "home", "p", manifest=MANIFEST_1_1)
        symlink(root / "hooks.json", outside)
        (rec,) = discover_plugins(tmp_path / "home")
        assert _problems(rec) == [(None, "hooks.json points outside the plugin folder")]

    def test_a_folder_named_hooks_json_is_rejected(self, tmp_path):
        rec = _one(tmp_path, **{"hooks.json__x": ""})
        assert _problems(rec) == [(None, "hooks.json is not a regular file")]

    def test_an_oversized_file_is_rejected_unread(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hooks_module, "MAX_HOOKS_BYTES", 8)
        rec = _one(tmp_path, **{"hooks.json": _hooks({})})
        assert _problems(rec) == [(None, "hooks.json is too large")]

    def test_a_file_that_grows_past_its_reported_size_is_rejected(self, tmp_path, monkeypatch):
        # A file can report a size of 0 (a pseudo-file) or grow after the size
        # check, so the bound must hold on the read itself.
        monkeypatch.setattr(hooks_module, "MAX_HOOKS_BYTES", 64)
        monkeypatch.setattr(hooks_module.os.path, "getsize", lambda _path: 0)
        rec = _one(tmp_path, **{"hooks.json": _hooks({"Stop": [HANDLER] * 5})})
        assert _problems(rec) == [(None, "hooks.json is too large")]

    def test_bytes_that_are_not_utf8_break_a_rule(self, tmp_path):
        root = install(tmp_path, "p", manifest=MANIFEST_1_1)
        (root / "hooks.json").write_bytes(b"\xff\xfe")
        (rec,) = discover_plugins(tmp_path)
        assert _problems(rec) == [(None, "hooks.json is not UTF-8 text")]

    def test_an_unreadable_file_is_a_failed_read(self, tmp_path, monkeypatch):
        install(tmp_path, "p", manifest=MANIFEST_1_1, **{"hooks.json": _hooks({})})
        real_open = builtins.open

        def refuse(path, *args, **kwargs):
            if os.fspath(path).endswith("hooks.json"):
                raise PermissionError(errno.EACCES, "denied")
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", refuse)
        (rec,) = discover_plugins(tmp_path)
        message = "hooks.json could not be read: PermissionError"
        assert (rec.state, rec.reason, rec.failed) == ("invalid", message, True)
        assert rec.issues == (Issue("plugin", message, failed=True),)


class TestEventAndHandlerProblems:
    @pytest.mark.parametrize(
        "hooks, problems",
        [
            (
                {"preToolUse": [HANDLER]},
                [("preToolUse", "is not an Agent Plugins hook event")],
            ),
            (
                {"SubagentStop": [HANDLER]},
                [("SubagentStop", "is not an Agent Plugins hook event")],
            ),
            ({"Stop": []}, [("Stop", "must be a nonempty list of handlers")]),
            ({"Stop": HANDLER}, [("Stop", "must be a nonempty list of handlers")]),
            ({"Stop": ["node"]}, [("Stop", "handler 1: the handler is not an object")]),
            ({"Stop": [{"args": []}]}, [("Stop", "handler 1: command is missing")]),
            ({"Stop": [{"command": ""}]}, [("Stop", "handler 1: command is missing")]),
            (
                {"Stop": [{"command": "node --flag"}, {"command": "/usr/bin/node"}]},
                [("Stop", "handler 2: command must be a bare name or start with ./")],
            ),
            (
                {"Stop": [{"command": "./missing"}]},
                [("Stop", "handler 1: command is not a file in the plugin folder")],
            ),
            (
                {"Stop": [{"command": "./../escape"}]},
                [("Stop", "handler 1: command points outside the plugin folder")],
            ),
            (
                {"Stop": [{"command": "node", "args": "x"}]},
                [("Stop", "handler 1: args must be a list of strings")],
            ),
            (
                {"Stop": [{"command": "node", "args": [1]}]},
                [("Stop", "handler 1: args must be a list of strings")],
            ),
            (
                {"Stop": [{"command": "node", "matcher": "*"}]},
                [("Stop", "handler 1: unknown field 'matcher'")],
            ),
            (
                {"Stop": [{"command": "node", "extensions": []}]},
                [("Stop", "handler 1: extensions must be an object")],
            ),
            (
                {"Stop": [{"command": "node", "extensions": {"com.x": True}}]},
                [("Stop", "handler 1: extensions['com.x'] must be an object")],
            ),
        ],
    )
    def test_each_problem_rejects_the_plugin_and_is_listed(self, tmp_path, hooks, problems):
        rec = _one(tmp_path, **{"hooks.json": _hooks(hooks)})
        assert _problems(rec) == problems

    def test_a_command_with_spaces_is_one_bare_token(self, tmp_path):
        # "node --flag" holds no separator, so it is one bare name the platform
        # resolves, as for a stdio server; it is listed, not split.
        verdict = hooks_module.parse_hooks_config(
            {"$schema": HOOKS_SCHEMA_1_1, "hooks": {"Stop": [{"command": "node --flag"}]}},
            str(tmp_path),
            HOOKS_SCHEMA_1_1,
        )
        assert verdict.problems == () and verdict.handlers[0].command == "node --flag"

    def test_every_problem_is_listed_not_only_the_first(self, tmp_path):
        rec = _one(
            tmp_path,
            **{"hooks.json": _hooks({"Nope": [HANDLER], "Stop": [HANDLER, {"command": 5}]})},
        )
        assert _problems(rec) == [
            ("Nope", "is not an Agent Plugins hook event"),
            ("Stop", "handler 2: command is missing"),
        ]


def test_the_10_manifest_has_no_hooks_schema():
    with pytest.raises(KeyError):
        hooks_module.HOOKS_SCHEMA_FOR[MANIFEST_SCHEMAS["1.0.0"]]
    assert hooks_module.HOOKS_SCHEMA_FOR[MANIFEST_SCHEMAS["1.1.0"]] == HOOKS_SCHEMA_1_1


def test_loading_writes_nothing(tmp_path):
    root = install(
        tmp_path, "p", manifest=MANIFEST_1_1, **{"hooks.json": _hooks({"Stop": [HANDLER]})}
    )
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    load_hooks_config(os.path.realpath(root), PLUGIN_SCHEMA_1_1)
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before
