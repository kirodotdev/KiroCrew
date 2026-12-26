"""What ``kirocrew config pending`` prints beyond the diff rows.

A config Apply names the ``restart=True`` keys whose loaded value it moved, as ``config
set`` does, quoted as the listing quotes a key. A file whose bytes differ while no key
does is listed with the sentence Settings > Security shows for it.

The conftest pins ``KIROCREW_HOME`` per test, so ``config_dir()`` is a fresh temp dir.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from kiro_crew import cli, cli_config_pending
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.paths import config_dir

RESTART_KEY = "dashboard.restore_window_minutes"  # restart=True in the schema
RESTART_LINE = "Restart the gateway for a running instance to pick up: "
LAYOUT_LINE = "No setting changed; only the file's layout is different."


@pytest.fixture(autouse=True)
def _sealed(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _floor_monkeypatch.setattr(cli_config_pending, "sel", lambda: MagicMock())


def _doc(**sections: object) -> bytes:
    return (json.dumps(sections) + "\n").encode()


def _pending(leaf: str, saved: bytes, edit: bytes | None) -> str:
    """*leaf* endorsed as *saved*, then changed outside Kiro Crew to *edit*; its signature."""
    lp.record(leaf, saved, strict=True)
    path = config_dir() / leaf
    if edit is None:
        path.unlink(missing_ok=True)
        return lp.REMOVED_SIGNATURE
    path.write_bytes(edit)
    return lp.disk_signature(edit)


def _run(monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    monkeypatch.setattr(cli.sys, "argv", ["kirocrew", "config", "pending", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


@pytest.mark.parametrize("leaf", [lp.LEAF_CONFIG, lp.LEAF_CONFIG_LOCAL])
@pytest.mark.parametrize(
    "saved",
    [_doc(dashboard={"restore_window_minutes": 30}), _doc(agent={"bot_name": "Kiro"})],
    ids=["key-changed", "section-added"],
)
def test_apply_of_a_restart_marked_key_names_it_in_the_restart_line(
    monkeypatch: pytest.MonkeyPatch, capsys, leaf: str, saved: bytes
) -> None:
    signature = _pending(leaf, saved, _doc(dashboard={"restore_window_minutes": 120}))

    assert _run(monkeypatch, "apply", leaf, signature) == 0

    out = capsys.readouterr().out
    assert out == (
        f"✅ Applied the outside change to {leaf}.\n"
        f'{RESTART_LINE}"{RESTART_KEY}" (kirocrew restart)\n'
    )


def test_apply_names_a_removed_restart_marked_key_and_only_the_marked_ones(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    saved = _doc(
        agent={"bot_name": "Kiro"},
        dashboard={"restore_window_minutes": 30, "auto_open_browser": True},
    )
    signature = _pending(lp.LEAF_CONFIG, saved, _doc(agent={"bot_name": "Hand"}))

    assert _run(monkeypatch, "apply", "config.json", signature) == 0

    out = capsys.readouterr().out
    assert f'{RESTART_LINE}"dashboard.auto_open_browser", "{RESTART_KEY}" (kirocrew restart)' in out
    assert "bot_name" not in out


def test_a_restart_marked_key_the_edit_wrote_cannot_drive_the_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    signature = _pending(
        lp.LEAF_CONFIG,
        _doc(agent={"bot_name": "Kiro"}),
        _doc(mcp_gateway={"stub_overrides": {"\x1b[2Kx": {}}}),
    )

    assert _run(monkeypatch, "apply", "config.json", signature) == 0

    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert f'{RESTART_LINE}"mcp_gateway.stub_overrides.\\u001b[2Kx" (kirocrew restart)' in out


@pytest.mark.parametrize(
    "local, saved, edit",
    [
        (None, _doc(agent={"bot_name": "Kiro"}), _doc(agent={"bot_name": "Hand"})),
        (
            _doc(dashboard={"restore_window_minutes": 45}),
            _doc(dashboard={"restore_window_minutes": 30}),
            _doc(dashboard={"restore_window_minutes": 120}),
        ),
        (
            None,
            _doc(agent={"dangerously_skip_permissions": False}),
            _doc(agent={"dangerously_skip_permissions": False, "yolo": True}),
        ),
    ],
    ids=["hot-key-only", "overlay-shadows-it", "current-name-outranks-older-spelling"],
)
def test_an_apply_that_moves_no_loaded_restart_key_asks_for_no_restart(
    monkeypatch: pytest.MonkeyPatch, capsys, local: bytes | None, saved: bytes, edit: bytes
) -> None:
    if local is not None:
        lp.record(lp.LEAF_CONFIG_LOCAL, local, strict=True)
        (config_dir() / lp.LEAF_CONFIG_LOCAL).write_bytes(local)
    signature = _pending(lp.LEAF_CONFIG, saved, edit)

    assert _run(monkeypatch, "apply", "config.json", signature) == 0

    assert capsys.readouterr().out == "✅ Applied the outside change to config.json.\n"


def test_discard_asks_for_no_restart(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    signature = _pending(
        lp.LEAF_CONFIG,
        _doc(dashboard={"restore_window_minutes": 30}),
        _doc(dashboard={"restore_window_minutes": 120}),
    )

    assert _run(monkeypatch, "discard", "config.json", signature) == 0

    out = capsys.readouterr().out
    assert "the saved version is back" in out
    assert "Restart" not in out


def test_denied_commands_apply_keeps_its_own_restart_line(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    signature = _pending(
        lp.LEAF_DENIED_COMMANDS, b'{"disable_all": false}\n', b'{"disable_all": true}\n'
    )

    assert _run(monkeypatch, "apply", "denied_commands.json", signature) == 0

    assert capsys.readouterr().out == (
        "✅ Applied the outside change to denied_commands.json.\n"
        "Restart the gateway for a running instance to pick it up.\n"
    )


SAVED = {"agent": {"bot_name": "Kiro", "role": "helper"}}
SAVED_BYTES = (json.dumps(SAVED) + "\n").encode()


@pytest.mark.parametrize("leaf", list(lp.PROTECTED_LEAVES))
@pytest.mark.parametrize(
    "edit",
    [
        json.dumps(SAVED, indent=4).encode(),
        (json.dumps({"agent": {"role": "helper", "bot_name": "Kiro"}}) + "\n").encode(),
    ],
    ids=["reindented", "keys-reordered"],
)
def test_a_layout_only_edit_says_no_setting_changed(
    monkeypatch: pytest.MonkeyPatch, capsys, leaf: str, edit: bytes
) -> None:
    signature = _pending(leaf, SAVED_BYTES, edit)

    assert _run(monkeypatch) == 0

    assert capsys.readouterr().out == (
        f"{leaf} was changed outside Kiro Crew; the saved version stays in effect.\n"
        f"  {LAYOUT_LINE}\n"
        f"  Apply:   kirocrew config pending apply {leaf} {signature}\n"
        f"  Discard: kirocrew config pending discard {leaf} {signature}\n"
    )


@pytest.mark.parametrize(
    "edit",
    [
        (json.dumps({"agent": {"bot_name": "Hand", "role": "helper"}}) + "\n").encode(),
        b'{"agent": ',
        None,
    ],
    ids=["key-changed", "not-json", "removed"],
)
def test_other_edits_do_not_claim_only_the_layout_changed(
    monkeypatch: pytest.MonkeyPatch, capsys, edit: bytes | None
) -> None:
    _pending(lp.LEAF_CONFIG, SAVED_BYTES, edit)

    assert _run(monkeypatch) == 0

    out = capsys.readouterr().out
    assert "config.json" in out
    assert LAYOUT_LINE not in out


def test_a_cut_short_diff_does_not_claim_only_the_layout_changed(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    entry = {"leaf": "config.json", "signature": "s", "disk_valid": True, "removed": False}
    monkeypatch.setattr(
        lp, "pending_changes", lambda: [{**entry, "changes": [], "truncated": True}]
    )

    assert _run(monkeypatch) == 0

    out = capsys.readouterr().out
    assert "(more changes not shown)" in out
    assert LAYOUT_LINE not in out


@pytest.mark.parametrize("spelling", ["yolo", "dangerouslySkipPermissions"])
def test_apply_of_an_older_spelling_names_the_key_it_loads_as(
    monkeypatch: pytest.MonkeyPatch, capsys, spelling: str
) -> None:
    signature = _pending(
        lp.LEAF_CONFIG, _doc(agent={"bot_name": "Kiro"}), _doc(agent={spelling: True})
    )

    assert _run(monkeypatch, "apply", "config.json", signature) == 0

    out = capsys.readouterr().out
    assert f'{RESTART_LINE}"agent.dangerously_skip_permissions" (kirocrew restart)' in out


def test_a_save_after_the_listed_version_is_not_named_as_the_applys(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from kiro_crew.dashboard.handlers import config_pending

    signature = _pending(
        lp.LEAF_CONFIG, _doc(agent={"bot_name": "Kiro"}), _doc(agent={"bot_name": "Hand"})
    )
    real = config_pending.resolve_pending

    async def resolve_then_another_save(*args: object) -> bool:
        restart = await real(*args)
        local = _doc(dashboard={"restore_window_minutes": 120})
        lp.record(lp.LEAF_CONFIG_LOCAL, local, strict=True)
        (config_dir() / lp.LEAF_CONFIG_LOCAL).write_bytes(local)
        return restart

    monkeypatch.setattr(config_pending, "resolve_pending", resolve_then_another_save)

    assert _run(monkeypatch, "apply", "config.json", signature) == 0

    assert capsys.readouterr().out == "✅ Applied the outside change to config.json.\n"


def test_an_unreadable_other_file_still_lets_the_apply_through(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    (config_dir() / lp.LEAF_CONFIG_LOCAL).write_bytes(b'{"agent": {"bot_name": "Caf\xe9"}}')
    signature = _pending(
        lp.LEAF_CONFIG,
        _doc(dashboard={"restore_window_minutes": 30}),
        _doc(dashboard={"restore_window_minutes": 120}),
    )

    assert _run(monkeypatch, "apply", "config.json", signature) == 0

    assert f'{RESTART_LINE}"{RESTART_KEY}" (kirocrew restart)' in capsys.readouterr().out
    assert lp.LEAF_CONFIG not in [p["leaf"] for p in lp.pending_changes()]


def test_an_apply_of_a_body_nested_past_the_bound_is_refused_as_on_main(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    deep = ("{" + '"a":{' * 980 + "}" * 980 + "}").encode()
    signature = _pending(lp.LEAF_CONFIG, _doc(agent={"bot_name": "Kiro"}), deep)

    assert _run(monkeypatch, "apply", "config.json", signature) == 1

    assert "config.json is not valid JSON" in capsys.readouterr().err
