"""A member named twice in ``config.json`` or ``config.local.json`` is reported.

Contract under test:
- ``syntax_report.repeated_keys`` names each member a JSON text gives more than
  once, as a dotted key, and names nothing for a text with none, a text that does
  not parse, or one nested too deep;
- a load that reads such a file from disk logs one WARNING per file that names the
  file and the dotted key, cut short and as ``repr``;
- the loaded settings are the ones the same file gives with only the last copy of
  each member, which is what the loader gave before it reported anything;
- a load served from the cache, a file with no repeat and a file that is not one
  object log no such warning, and ``config.local.json`` is left as written.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from kiro_crew.config import syntax_report
from kiro_crew.config.loader import KiroCrewConfig, config_local_path, config_path

LOADER_LOG = "kiro_crew.config.loader"
DENY = '"hooks": {"auto_deny_tools": ["Bash(rm*)"]}'
CONFIRM = '"hooks": {"confirm_tools": ["x"]}'


def _repeat_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOADER_LOG and "more than once" in record.getMessage()
    ]


def _settled_document() -> dict:
    """A ``config.json`` document that a load has nothing left to migrate in."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"dashboard": {"theme": "dark"}}\n', encoding="utf-8")
    KiroCrewConfig.load()
    return json.loads(path.read_text(encoding="utf-8"))


def _write_with_members(document: dict, *members: str) -> Path:
    """Write *document* to ``config.json`` with the raw *members* added at its end."""
    path = config_path()
    text = json.dumps(document, indent=2)
    path.write_text(text[: text.rindex("}")] + "," + ",".join(members) + "}\n", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("text", "named"),
    [
        pytest.param("{" + DENY + "," + CONFIRM + "}", ("hooks",), id="section"),
        pytest.param(
            '{"hooks": {"auto_deny_tools": ["a"], "auto_deny_tools": []}}',
            ("hooks.auto_deny_tools",),
            id="key-in-section",
        ),
        pytest.param(
            '{"agent": {"approval_mode": "interactive", "approval_mode": "auto"}}',
            ("agent.approval_mode",),
            id="scalar",
        ),
        pytest.param(
            '{"agents": {"a": {"avatar": {"x": 1, "x": 2}}}}',
            ("agents.a.avatar.x",),
            id="nested-object",
        ),
        pytest.param(
            '{"agents": {"a": {"tags": [{"id": 1}, {"id": 1, "id": 2}]}}}',
            ("agents.a.tags[1].id",),
            id="inside-a-list",
        ),
        pytest.param('{"a": 1, "a": 2, "a": 3}', ("a",), id="three-copies-named-once"),
        pytest.param(
            '{"b": {"y": 1, "y": 2}, "a": 1, "a": 2}', ("a", "b.y"), id="own-names-then-members"
        ),
        pytest.param(
            '{"hooks": {"k": 1, "k": 2}, "hooks": {"k": 3}}',
            ("hooks",),
            id="repeat-inside-a-copy-that-lost",
        ),
        pytest.param('[{"a": 1, "a": 2}]', ("[0].a",), id="not-one-object"),
        pytest.param('{"a": 1, "b": {"a": 1}, "c": [{"a": 1}]}', (), id="same-name-other-object"),
        pytest.param('{"a": 1,}', (), id="does-not-parse"),
        pytest.param("", (), id="empty"),
        pytest.param("[" * 200_000, (), id="too-deep-to-parse"),
    ],
)
def test_repeated_keys_names_each_repeated_member(text: str, named: tuple[str, ...]) -> None:
    assert syntax_report.repeated_keys(text) == named
    assert syntax_report.repeated_keys(text.encode("utf-8")) == named


def test_a_repeat_under_deep_nesting_is_named_without_recursion() -> None:
    depth = 400
    text = '{"n": ' * depth + '{"k": 1, "k": 2}' + "}" * depth

    assert syntax_report.repeated_keys(text) == ("n." * depth + "k",)


def test_the_repro_two_hooks_sections_are_reported_and_the_last_one_loads(
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{\n  " + DENY + ",\n  " + CONFIRM + "\n}\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        cfg = KiroCrewConfig.load()

    (warning,) = _repeat_warnings(caplog)
    assert "config.json names these keys more than once: 'hooks'." in warning
    assert "config.local.json" not in warning
    assert cfg.hooks == {"confirm_tools": ["x"]}


@pytest.mark.parametrize(
    ("repeated", "last_only", "named"),
    [
        pytest.param([DENY, CONFIRM], [CONFIRM], "'hooks'", id="section"),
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
            id="clamped-value",
        ),
    ],
)
def test_a_repeat_loads_as_the_same_file_with_only_the_last_copy(
    repeated: list[str], last_only: list[str], named: str, caplog: pytest.LogCaptureFixture
) -> None:
    document = _settled_document()
    for name in ("hooks", "agent", "resource_limits"):
        document.pop(name, None)

    _write_with_members(document, *last_only)
    expected = KiroCrewConfig.load().to_dict()
    _write_with_members(document, *repeated)
    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        loaded = KiroCrewConfig.load().to_dict()

    assert loaded == expected
    (warning,) = _repeat_warnings(caplog)
    assert f"config.json names these keys more than once: {named}." in warning


def test_a_repeat_only_in_the_overlay_names_the_overlay_and_leaves_it_as_written(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_with_members(_settled_document(), '"hooks": {"confirm_tools": ["base"]}')
    local = config_local_path()
    written = "{\n  " + DENY + ",\n  " + CONFIRM + "\n}\n"
    local.write_text(written, encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        cfg = KiroCrewConfig.load()

    (warning,) = _repeat_warnings(caplog)
    assert "config.local.json names these keys more than once: 'hooks'." in warning
    assert cfg.hooks == {"confirm_tools": ["x"]}
    assert local.read_text(encoding="utf-8") == written


def test_a_repeat_in_both_files_is_reported_once_for_each(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_with_members(_settled_document(), DENY, CONFIRM)
    config_local_path().write_text(
        '{"agent": {"approval_mode": "interactive", "approval_mode": "auto"}}', encoding="utf-8"
    )

    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        KiroCrewConfig.load()

    base, overlay = _repeat_warnings(caplog)
    assert "config.json names these keys more than once: 'hooks'." in base
    assert "config.local.json names these keys more than once: 'agent.approval_mode'." in overlay


def test_a_file_with_a_byte_order_mark_is_read_and_its_repeat_reported(
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = _write_with_members(_settled_document(), DENY, CONFIRM)
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())

    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        cfg = KiroCrewConfig.load()

    assert cfg.hooks == {"confirm_tools": ["x"]}
    assert len(_repeat_warnings(caplog)) == 1


def test_a_load_served_from_the_cache_does_not_repeat_the_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = _write_with_members(_settled_document(), DENY, CONFIRM)

    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        KiroCrewConfig.load()
        on_disk = path.read_bytes()
        KiroCrewConfig.load()

    assert len(_repeat_warnings(caplog)) == 1
    # A settled document has nothing to migrate, so neither load wrote the file.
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

    with caplog.at_level(logging.WARNING, logger=LOADER_LOG):
        KiroCrewConfig.load()

    assert _repeat_warnings(caplog) == []


def test_the_warning_cuts_names_short_and_lists_at_most_ten(
    caplog: pytest.LogCaptureFixture,
) -> None:
    long_name = "k" * 200
    members = ", ".join(f'"n{i}": 1, "n{i}": 2' for i in range(12))
    text = '{"line\\nbreak": 1, "line\\nbreak": 2, "%s": 1, "%s": 2, %s}' % (
        long_name,
        long_name,
        members,
    )

    with caplog.at_level(logging.WARNING, logger="test.repeats"):
        names = syntax_report.log_repeated_keys(
            logging.getLogger("test.repeats"), "config.json", text
        )

    assert len(names) == 14
    (record,) = caplog.records
    message = record.getMessage()
    assert "\n" not in message
    assert "'line\\nbreak'" in message
    assert repr("k" * 80) in message
    assert "k" * 81 not in message
    assert "'n7'" in message
    assert "'n8'" not in message
    assert message.count("more than once") == 1
    assert "'n7' and 4 more. The last copy" in message
