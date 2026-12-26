"""A member named twice in ``config.json`` or ``config.local.json`` is reported.

Contract under test:
- ``user_json.repeated_keys`` names each member a JSON text gives more than
  once, as a dotted key, at most eleven of them, nothing for a text with none, and
  ``None`` for one it does not scan: over its size cap, unparsable or too deep;
- a load that reads such a file from disk logs one WARNING per file that names the
  file and the dotted key, cut short and as ``repr``, and never a value;
- the load gives the settings, and writes the ``config.json``, that the same file
  gives with only the last copy of each member, which is what it did before it
  reported anything, and ``config.json.bak`` holds the text it replaced;
- a scan that raises and a file over the cap load as before and log at INFO that
  the file was not checked; a load served from the cache, a file with no repeat
  and one that is not one object log nothing new; ``config.local.json`` is left
  as written.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from kiro_crew import user_json
from kiro_crew.config.loader import KiroCrewConfig, config_local_path, config_path
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

LOADER_LOG = "kiro_crew.config.loader"
DENY = '"hooks": {"auto_deny_tools": ["Bash(rm*)"]}'
CONFIRM = '"hooks": {"confirm_tools": ["x"]}'
#: Value texts the cases below put in a repeated member; none may reach the log.
VALUES = ("Bash(rm*)", "interactive", "99999999", SAMPLE_SLACK_BOT_TOKEN)


def _repeat_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    found = [
        record
        for record in caplog.records
        if record.name == LOADER_LOG and "more than once" in record.getMessage()
    ]
    for record in found:
        logged = record.getMessage() + repr(record.args)
        assert not [value for value in VALUES if value in logged]
    return [record.getMessage() for record in found]


def _not_checked(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "not checked" in r.getMessage()]


def _object(*members: str) -> str:
    return "{\n  " + ",\n  ".join(members) + "\n}\n"


def _load_unmigrated(text: str) -> tuple[dict, dict]:
    """Load *text* as ``config.json``: the settings, and the document the load wrote."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    settings = KiroCrewConfig.load().to_dict()
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["meta"].pop("lastTouchedAt")
    return settings, written


def _settled(*members: str) -> Path:
    """A ``config.json`` a load has nothing left to migrate in, with *members* added."""
    _settings, document = _load_unmigrated('{"dashboard": {"theme": "dark"}}\n')
    text = json.dumps(document, indent=2)
    path = config_path()
    path.write_text(text[: text.rindex("}")] + "," + ",".join(members) + "}\n", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("text", "named"),
    [
        pytest.param(_object(DENY, CONFIRM), ("hooks",), id="section"),
        pytest.param(
            '{"hooks": {"auto_deny_tools": ["a"], "auto_deny_tools": []}}',
            ("hooks.auto_deny_tools",),
            id="key-in-section",
        ),
        pytest.param(
            '{"agents": {"a": {"avatar": {"x": 1, "x": 2}}}}',
            ("agents.a.avatar.x",),
            id="nested-object",
        ),
        pytest.param(
            '{"agents": {"a": {"tags": [[], [{"id": 1}, {"id": 1, "id": 2}]]}}}',
            ("agents.a.tags[1][1].id",),
            id="inside-lists",
        ),
        pytest.param('{"a": 1, "a": 2, "a": 3}', ("a",), id="three-copies-named-once"),
        pytest.param(
            '{"b": {"y": 1, "y": 2}, "a": 1, "a": 2, "c": 1, "c": 2}',
            ("a", "c", "b.y"),
            id="own-names-then-members",
        ),
        pytest.param(
            '{"hooks": {"k": 1, "k": 2}, "hooks": {"k": 3}}',
            ("hooks",),
            id="repeat-inside-a-copy-that-lost",
        ),
        pytest.param('[{"a": 1, "a": 2}]', ("[0].a",), id="not-one-object"),
        pytest.param(
            "{" + ", ".join(f'"n{i}": 1, "n{i}": 2' for i in range(30)) + "}",
            tuple(f"n{i}" for i in range(11)),
            id="stops-at-eleven",
        ),
        pytest.param('{"a": NaN, "a": 1e999, "a": -0}', ("a",), id="odd-numbers"),
        pytest.param('{"a": 1, "b": {"a": 1}, "c": [{"a": 1}]}', (), id="same-name-other-object"),
        pytest.param('{"a": 1, "a": 2,}', None, id="does-not-parse"),
        pytest.param("", None, id="empty"),
        pytest.param("[" * 200_000, None, id="too-deep-to-parse"),
    ],
)
def test_repeated_keys_names_each_repeated_member(text: str, named: tuple[str, ...] | None) -> None:
    assert user_json.repeated_keys(text) == named
    assert user_json.repeated_keys(text.encode("utf-8")) == named


def test_a_repeat_under_deep_nesting_is_named_without_recursion() -> None:
    depth = 400
    text = '{"n": ' * depth + '{"k": 1, "k": 2}' + "}" * depth

    assert user_json.repeated_keys(text) == ("n." * depth + "k",)


@pytest.mark.parametrize(
    ("repeated", "last_only", "named"),
    [
        pytest.param([DENY, CONFIRM], [CONFIRM], "'hooks'", id="the-reported-two-sections"),
        pytest.param(
            ['"hooks": {"auto_deny_tools": ["Bash(rm*)"], "auto_deny_tools": []}'],
            ['"hooks": {"auto_deny_tools": []}'],
            "'hooks.auto_deny_tools'",
            id="key-in-section",
        ),
        pytest.param(
            ['"agent": {"approval_mode": "interactive", "approval_mode": "auto"}'],
            ['"agent": {"approval_mode": "auto"}'],
            "'agent.approval_mode'",
            id="scalar",
        ),
        pytest.param(
            ['"agent": {"session_control": false, "session_control": true}'],
            ['"agent": {"session_control": true}'],
            "'agent.session_control'",
            id="security-switch-last-on",
        ),
        pytest.param(
            ['"agent": {"session_control": true, "session_control": "false"}'],
            ['"agent": {"session_control": "false"}'],
            "'agent.session_control'",
            id="security-switch-last-malformed",
        ),
        pytest.param(
            ['"resource_limits": {"max_memory_mb": 512, "max_memory_mb": 99999999}'],
            ['"resource_limits": {"max_memory_mb": 99999999}'],
            "'resource_limits.max_memory_mb'",
            id="resource-limit",
        ),
        pytest.param(
            ['"slack": {"bot_token": "%s", "bot_token": ""}' % SAMPLE_SLACK_BOT_TOKEN],
            ['"slack": {"bot_token": ""}'],
            "'slack.bot_token'",
            id="credential-value",
        ),
    ],
)
def test_a_repeat_loads_and_is_written_as_the_same_file_with_only_the_last_copy(
    repeated: list[str], last_only: list[str], named: str, caplog: pytest.LogCaptureFixture
) -> None:
    # The first load of this home also writes its one-time markers; the two loads
    # compared below both start after it, from a file with the default crew to seed.
    _load_unmigrated("{}\n")
    expected = _load_unmigrated(_object(*last_only))

    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        loaded = _load_unmigrated(_object(*repeated))

    assert loaded == expected
    (warning,) = _repeat_warnings(caplog)
    assert f"config.json names these keys more than once: {named}. Only the last copy" in warning
    backup = Path(str(config_path()) + ".bak")
    assert backup.read_text(encoding="utf-8") == _object(*repeated)


def test_a_repeat_only_in_the_overlay_names_the_overlay_and_leaves_it_as_written(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _settled('"hooks": {"confirm_tools": ["base"]}')
    local = config_local_path()
    local.write_text(_object(DENY, CONFIRM), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        cfg = KiroCrewConfig.load()

    (warning,) = _repeat_warnings(caplog)
    assert "config.local.json names these keys more than once: 'hooks'." in warning
    assert cfg.hooks == {"confirm_tools": ["x"]}
    assert local.read_text(encoding="utf-8") == _object(DENY, CONFIRM)


def test_a_repeat_in_both_files_is_reported_once_for_each(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _settled(DENY, CONFIRM)
    config_local_path().write_text(
        '{"agent": {"approval_mode": "interactive", "approval_mode": "auto"}}', encoding="utf-8"
    )

    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        KiroCrewConfig.load()

    base, overlay = _repeat_warnings(caplog)
    assert "config.json names these keys more than once: 'hooks'." in base
    assert "config.local.json names these keys more than once: 'agent.approval_mode'." in overlay


def test_a_cached_load_does_not_warn_again_and_a_settled_file_is_not_written(
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = _settled(DENY, CONFIRM)
    # A byte order mark in front is dropped by the read, as for any config file.
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    on_disk = path.read_bytes()

    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        first = KiroCrewConfig.load()
        second = KiroCrewConfig.load()

    assert first.hooks == second.hooks == {"confirm_tools": ["x"]}
    assert len(_repeat_warnings(caplog)) == 1
    assert path.read_bytes() == on_disk


@pytest.mark.parametrize(
    "text",
    [
        pytest.param('{"hooks": {"confirm_tools": ["x"]}}', id="no-repeat"),
        pytest.param('[{"a": 1, "a": 2}]', id="not-one-object"),
        pytest.param('{"a": 1, "a": 2,}', id="does-not-parse"),
        pytest.param('{\n  // note\n  "a": 1, "a": 2\n}', id="comment"),
    ],
)
def test_no_repeat_warning_for_a_file_without_one_or_one_the_loader_does_not_take(
    text: str, caplog: pytest.LogCaptureFixture
) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")

    with caplog.at_level(logging.INFO, logger=LOADER_LOG):
        KiroCrewConfig.load()

    assert _repeat_warnings(caplog) == []
    assert _not_checked(caplog) == []


@pytest.mark.parametrize("error", [RuntimeError("scan"), MemoryError(), RecursionError()])
def test_a_scan_that_raises_reports_nothing_and_the_file_loads_as_before(
    error: BaseException, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load_unmigrated("{}\n")
    expected = _load_unmigrated(_object(CONFIRM))

    def _raise(_text: object) -> tuple[str, ...]:
        raise error

    monkeypatch.setattr(user_json, "repeated_keys", _raise)
    with caplog.at_level(logging.INFO, logger=LOADER_LOG):
        loaded = _load_unmigrated(_object(DENY, CONFIRM))

    assert loaded == expected
    assert _repeat_warnings(caplog) == []
    assert _not_checked(caplog) == ["Config: config.json was not checked for repeated keys."]


def test_a_file_over_the_scan_cap_loads_as_before_and_is_not_scanned(
    caplog: pytest.LogCaptureFixture,
) -> None:
    padding = '"padding": "%s"' % ("x" * user_json.REPEAT_SCAN_MAX)
    _load_unmigrated("{}\n")
    expected = _load_unmigrated(_object(CONFIRM, padding))

    with caplog.at_level(logging.INFO, logger=LOADER_LOG):
        loaded = _load_unmigrated(_object(DENY, CONFIRM, padding))

    assert loaded == expected
    assert loaded[0]["hooks"] == {"confirm_tools": ["x"]}
    assert _repeat_warnings(caplog) == []
    assert _not_checked(caplog) == ["Config: config.json was not checked for repeated keys."]
    assert user_json.repeated_keys(_object(DENY, CONFIRM, padding)) is None
    assert user_json.repeated_keys(_object(DENY, CONFIRM)) == ("hooks",)


def test_the_warning_cuts_names_short_and_lists_at_most_ten(
    caplog: pytest.LogCaptureFixture,
) -> None:
    long_name = "k" * 200
    members = ", ".join(f'"n{i}": 1, "n{i}": 2' for i in range(12))
    text = (
        f'{{"line\\nbreak": 1, "line\\nbreak": 2, "{long_name}": 1, "{long_name}": 2, {members}}}'
    )

    with caplog.at_level(logging.WARNING, logger="test.repeats"):
        user_json.log_repeated_keys(logging.getLogger("test.repeats"), "config.json", text)

    (record,) = [r for r in caplog.records if r.name == "test.repeats"]
    message = record.getMessage()
    assert "\n" not in message
    assert "'line\\nbreak'" in message
    assert repr("k" * 80) in message
    assert "k" * 81 not in message
    assert "'n7' and more. Only the last copy" in message
    assert "'n8'" not in message
