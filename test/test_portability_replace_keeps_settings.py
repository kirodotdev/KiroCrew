"""A dashboard import in Replace keeps this install's settings documents unless picked.

``config.json``, ``config.local.json`` and ``hooks.json`` of the archive take effect on a
running gateway within seconds of being installed, so a Replace installs them over an
EXISTING file only when the request carries the explicit pick (``include_settings``). A
missing live file is still filled from the archive, and everything else Replace does is
unchanged.
"""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.hooks import ScriptHookStore
from kiro_crew.portability import apply_import_zip

MARKER = {"agent": {"provider": "archive-marker"}}
LIVE = {"agent": {"provider": "live-original"}}
SETTINGS = ("config.json", "config.local.json", "hooks.json")


def _archive(path: Path) -> Path:
    """A minimal archive that carries the three settings documents and one skill."""
    with zipfile.ZipFile(str(path), "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/config.json", json.dumps(MARKER))
        zf.writestr("snap/config.local.json", json.dumps({"agent": {"model": "archive-local"}}))
        zf.writestr("snap/hooks.json", json.dumps({"hooks": []}))
        zf.writestr("snap/skills/pick-me/SKILL.md", "archive skill")
    return path


def _live_home(tmp_path: Path, *, with_settings: bool) -> Path:
    home = tmp_path / "live_home"
    home.mkdir()
    if with_settings:
        (home / "config.json").write_text(json.dumps(LIVE), encoding="utf-8")
        (home / "config.local.json").write_text(json.dumps({"x": 1}), encoding="utf-8")
        (home / "hooks.json").write_text(json.dumps({"hooks": [{"id": "live"}]}), encoding="utf-8")
    return home


def _import(zip_path: Path, home: Path, **kwargs) -> dict:
    with patch("kiro_crew.portability.config_dir", return_value=home):
        with patch.dict(os.environ, {"KIROCREW_HOME": str(home)}):
            return apply_import_zip(zip_path, mode="replace", **kwargs)


def test_replace_without_the_pick_keeps_the_three_live_documents(tmp_path):
    home = _live_home(tmp_path, with_settings=True)
    before = {name: (home / name).read_bytes() for name in SETTINGS}

    summary = _import(_archive(tmp_path / "a.zip"), home)

    for name in SETTINGS:
        assert (home / name).read_bytes() == before[name], name
    assert (home / "skills" / "pick-me" / "SKILL.md").read_text(encoding="utf-8") == (
        "archive skill"
    ), "the rest of Replace is unchanged"
    assert sorted(summary["settings_kept"]) == sorted(SETTINGS), summary


def test_replace_with_the_pick_replaces_them_and_backs_up_the_old_ones(tmp_path):
    home = _live_home(tmp_path, with_settings=True)

    summary = _import(_archive(tmp_path / "a.zip"), home, include_settings=True)

    assert json.loads((home / "config.json").read_text(encoding="utf-8")) == MARKER
    assert "archive-local" in (home / "config.local.json").read_text(encoding="utf-8")
    assert not any(n in summary.get("settings_kept", []) for n in SETTINGS), summary
    backed_up = [p.name for p in home.rglob("config.json") if p != home / "config.json"]
    assert backed_up, "the old config.json must be saved before it is replaced"


def test_replace_installs_the_archives_documents_where_the_live_ones_are_absent(tmp_path):
    home = _live_home(tmp_path, with_settings=False)

    summary = _import(_archive(tmp_path / "a.zip"), home)

    assert json.loads((home / "config.json").read_text(encoding="utf-8")) == MARKER
    assert (home / "hooks.json").is_file()
    assert not any(n in summary.get("settings_kept", []) for n in SETTINGS), summary


def test_a_marker_config_imported_without_the_pick_is_not_seen_by_a_fresh_load(
    tmp_path, monkeypatch
):
    from kiro_crew.config import loader_document

    home = _live_home(tmp_path, with_settings=True)
    _import(_archive(tmp_path / "a.zip"), home)

    seen = loader_document.read_config_for_update(home / "config.json")
    assert seen["agent"]["provider"] == "live-original", seen


@pytest.mark.parametrize("pick", [False, True])
def test_the_summary_names_what_it_kept_only_when_not_picked(tmp_path, pick):
    home = _live_home(tmp_path, with_settings=True)
    summary = _import(_archive(tmp_path / "a.zip"), home, include_settings=pick)
    assert bool(summary.get("settings_kept")) is (not pick), summary


def test_the_summary_names_the_documents_installed_over_a_missing_live_file(tmp_path):
    home = _live_home(tmp_path, with_settings=False)

    summary = _import(_archive(tmp_path / "a.zip"), home)

    assert sorted(summary["settings_installed"]) == sorted(SETTINGS), summary
    assert "settings_kept" not in summary


def test_the_summary_names_the_picked_documents_as_installed(tmp_path):
    home = _live_home(tmp_path, with_settings=True)

    summary = _import(_archive(tmp_path / "a.zip"), home, include_settings=True)

    assert sorted(summary["settings_installed"]) == sorted(SETTINGS), summary


def test_nothing_is_reported_installed_when_every_live_document_is_kept(tmp_path):
    home = _live_home(tmp_path, with_settings=True)

    summary = _import(_archive(tmp_path / "a.zip"), home)

    assert "settings_installed" not in summary, summary


def test_an_overlay_withheld_beside_a_kept_config_is_not_reported_kept(tmp_path):
    """This install has no config.local.json, so nothing of its was kept; the archive's is
    not installed because it would outrank the kept config.json."""
    home = tmp_path / "live_home"
    home.mkdir()
    (home / "config.json").write_text(json.dumps(LIVE), encoding="utf-8")

    summary = _import(_archive(tmp_path / "a.zip"), home)

    assert summary["settings_not_installed"] == ["config.local.json"], summary
    assert "config.local.json" not in summary["settings_kept"], summary
    assert "config.local.json" not in summary.get("settings_installed", []), summary
    assert not (home / "config.local.json").exists()


def test_the_pick_installs_the_overlay_so_none_is_reported_not_installed(tmp_path):
    home = tmp_path / "live_home"
    home.mkdir()
    (home / "config.json").write_text(json.dumps(LIVE), encoding="utf-8")

    summary = _import(_archive(tmp_path / "a.zip"), home, include_settings=True)

    assert "settings_not_installed" not in summary, summary
    assert (home / "config.local.json").is_file()


HOOK_DOC = {
    "hooks": [{"id": "h1", "name": "shell-hook", "event": "UserPromptSubmit", "command": "echo x"}]
}


@pytest.mark.parametrize(
    ("live_hooks", "pick", "named"),
    [(True, False, False), (True, True, True), (False, False, True)],
)
def test_replace_names_disabled_hooks_only_when_it_installs_hooks_json(
    tmp_path, live_hooks, pick, named
):
    """The disabled hooks belong to the archive's hooks.json, so a Replace that kept the
    live file has disabled nothing and must not report it."""
    home = tmp_path / "live_home"
    home.mkdir()
    if live_hooks:
        (home / "hooks.json").write_text(json.dumps({"hooks": []}), encoding="utf-8")
    zip_path = tmp_path / "h.zip"
    with zipfile.ZipFile(str(zip_path), "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/hooks.json", json.dumps(HOOK_DOC))

    summary = _import(zip_path, home, include_settings=pick)

    assert (summary.get("disabled_hooks") == ["shell-hook"]) is named, summary
    if not named:
        assert "disabled_hooks" not in summary
        assert json.loads((home / "hooks.json").read_text(encoding="utf-8")) == {"hooks": []}


@pytest.mark.parametrize(
    ("document", "installed"),
    [
        (b'{"hooks": [', False),
        (b"[]", False),
        (b'{"hooks": {}}', False),
        (b'{"hooks": [null]}', False),
        (b'{"hooks": [{"id": "a"}, {"id": "a"}]}', False),
        (b'{"hooks": [{"id": "a"}, {"id": "b", "event": "Gone"}]}', False),
        (b'{"hooks": [{"id": "a", "event": "PreToolUse", "matcher": ["x"]}]}', False),
        (
            b'{"hooks": [{"id": "a", "event": "PreToolUse", "matcher": ["x"], "enabled": false}]}',
            True,
        ),
        (b'{"hooks": [{"id": "a", "event": "PreToolUse", "command": null}]}', False),
        (b'{"hooks": [{"id": "a", "event": "PreToolUse", "run_count": null}]}', False),
        (b'{"hooks": [{"id": "a", "event": "PreToolUse", "run_count": 3}]}', True),
        (b'{"hooks": [{"id": "a", "event": "Stop", "command": null, "run_count": null}]}', True),
        (b'{"hooks": [{"id": "a", "event": "PreToolUse", "matcher": "x"}]}', True),
        (b'{"hooks": [{"id": "a", "event": "PostToolUse", "matcher": ["x"]}]}', True),
        (json.dumps({"hooks": [{"id": "a", "skills": ["s"]}]}).encode("utf-16"), True),
    ],
    ids=[
        "torn",
        "not-an-object",
        "no-list",
        "null",
        "same-id",
        "unknown-event",
        "matcher-not-text",
        "matcher-not-text-but-off",
        "command-null",
        "count-null",
        "count-number",
        "nulls-on-no-gate",
        "matcher-text",
        "matcher-not-text-on-no-gate",
        "utf-16",
    ],
)
def test_the_pick_installs_only_a_hooks_file_the_store_can_load(tmp_path, document, installed):
    home = _live_home(tmp_path, with_settings=True)
    live = (home / "hooks.json").read_bytes()
    zip_path = tmp_path / "h.zip"
    with zipfile.ZipFile(str(zip_path), "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/config.json", json.dumps(MARKER))
        zf.writestr("snap/hooks.json", document)

    summary = _import(zip_path, home, include_settings=True)

    # Installed as UTF-8: `register_hook` and the webhook readers of this file take no other.
    expected = json.dumps(json.loads(document), indent=2).encode("utf-8") if installed else live
    assert (home / "hooks.json").read_bytes() == expected
    assert summary.get("refused_merges", []) == ([] if installed else ["hooks"])
    assert "config.json" in summary["settings_installed"], "the rest is imported"


@pytest.mark.parametrize(
    ("entries", "named"),
    [
        ([None], "hook 1 cannot be loaded"),
        ([{"id": "a"}, {"id": "a"}], "hook 2 id 'a' repeats an earlier id"),
        ([{"id": "a"}, {"id": "b", "event": "Gone"}], "hook 2 id 'b' event 'Gone' cannot be"),
        ([{"event": "PreToolUse", "matcher": ["x"]}], "hook 1 event 'PreToolUse' has a matcher"),
        ([{"event": "PreToolUse", "command": None}], "'PreToolUse' has a command that is not"),
        ([{"event": "PreToolUse", "run_count": "2"}], "'PreToolUse' has a run_count that is not"),
        ([None] * 5, "hook 5 cannot be loaded))"),
        ([None] * 9, "hook 5 cannot be loaded; 4 later entries not checked))"),
    ],
    ids=[
        "null",
        "same-id",
        "unknown-event",
        "matcher-not-text",
        "command-null",
        "count-text",
        "five",
        "more-than-five",
    ],
)
def test_the_answer_names_the_entry_that_kept_the_hooks_out(tmp_path, entries, named):
    home = _live_home(tmp_path, with_settings=True)
    zip_path = tmp_path / "h.zip"
    with zipfile.ZipFile(str(zip_path), "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/hooks.json", json.dumps({"hooks": entries}))

    summary = _import(zip_path, home, include_settings=True)

    assert named in next(item for item in summary["items"] if item.startswith("hooks ("))


@pytest.mark.parametrize(
    ("live", "pick", "hooks"),
    [
        (None, True, ["a"]),
        (b'{"hooks": [', True, ["a"]),
        (b'{"hooks": [{"id": "live"}, null]}', True, ["a"]),
        (b'{"hooks": [{"id": "live"}]}', False, ["live"]),
    ],
    ids=["none", "damaged", "a-bad-entry-too", "kept"],
)
def test_one_bad_entry_refuses_only_a_file_that_would_replace_a_working_one(
    tmp_path, live, pick, hooks
):
    home = _live_home(tmp_path, with_settings=False)
    if live is not None:
        (home / "hooks.json").write_bytes(live)
    zip_path = tmp_path / "h.zip"
    with zipfile.ZipFile(str(zip_path), "w") as zf:
        zf.writestr("snap/MANIFEST.json", json.dumps({"version": 2}))
        zf.writestr("snap/hooks.json", '{"hooks": [{"id": "a"}, {"id": "b", "event": "Gone"}]}')

    summary = _import(zip_path, home, include_settings=pick)

    assert [hook.id for hook in ScriptHookStore(config_dir=home).list_all()] == hooks
    assert "refused_merges" not in summary
