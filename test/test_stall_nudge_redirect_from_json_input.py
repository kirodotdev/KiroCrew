"""The tool-stall continue-nudge names the file a stalled shell call redirected into.

The command reaches ``build_tool_stall_recovery_prompt`` as the cached tool input:
the call's JSON arguments, dumped with ``indent=2`` (``client_tool_events``), as
``ToolCallState.command`` keeps them and the watchdog's terminal event carries them.
A redirect target that ends the command must come out as the file, not as the
file plus the JSON's closing quote and comma.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.dashboard.state_parts.injected_turns import (
    build_tool_stall_recovery_prompt,
    extract_log_redirect_target,
)


def _cached_input(raw: dict) -> str:
    # The shape client_tool_events caches for a dict rawInput.
    return json.dumps(raw, indent=2)


@pytest.mark.parametrize(
    "raw, expected",
    [
        # KAS / Claude-style shell call: command first, more keys after it.
        (
            {
                "command": "npm test > test.log",
                "description": "Run tests",
                "run_in_background": False,
            },
            "test.log",
        ),
        # Recorded kiro frame shape (test/fixtures): command, then cwd.
        ({"command": "echo PROBE-RAN > probe-ran.txt", "cwd": "/work"}, "probe-ran.txt"),
        # Codex wraps the shell text in a login shell's single quotes.
        ({"command": "/bin/zsh -lc 'make all > build.log'", "cwd": "/work"}, "build.log"),
        # A multi-line command: the JSON escape of the newline is not part of the name.
        ({"command": "cd app\nmake > build.log\necho done", "cwd": "/work"}, "build.log"),
        # A quoted target: the JSON escapes of its quotes are not part of the name.
        ({"command": 'make > "build.log"', "cwd": "/work"}, "build.log"),
    ],
)
def test_redirect_target_read_from_the_cached_json_input(raw, expected):
    assert extract_log_redirect_target(_cached_input(raw)) == expected


@pytest.mark.parametrize(
    "command, expected",
    [
        # Raw shell text reads as before, JSON-looking words inside it included.
        ("make > build.log 2>&1", "build.log"),
        ("""printf '{"command": "noop"}' > build.log""", "build.log"),
        # A shell brace group opens with ``{`` too, but it is not a JSON input.
        ("""{ printf '{"command": "x"}'; } > out.log""", "out.log"),
        # A codex argv list has no ``command`` string: the dump is scanned as it is.
        (_cached_input({"command": ["bash", "-lc", "make > b.log"], "cwd": "/w"}), "b.log"),
    ],
)
def test_inputs_without_a_command_string_read_as_before(command, expected):
    assert extract_log_redirect_target(command) == expected


def test_nudge_tells_the_model_the_real_log_file():
    body = build_tool_stall_recovery_prompt(
        "Run tests",
        1800,
        command=_cached_input({"command": "npm test > test.log", "description": "Run tests"}),
    )
    assert "redirected to `test.log` " in body
    # Counted: exactly one redirect hint, naming the file and nothing else.
    assert body.count("redirected to `") == 1
    assert 'test.log",' not in body
