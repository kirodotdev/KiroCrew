"""Restoring config says, once, that the chats themselves are not carried.

The dashboard lists chats from `sessions/*.jsonl`. No component carries
`sessions/`, so a device move loses the chat history silently. Until the chats
can ride, a restore that brings `config` prints ONE warning.
"""

from __future__ import annotations

from pathlib import Path

from test_snapshot import _setup_fake_kirocrew, unpinnable_argv

from kiro_crew import snapshot as snap

WARNING = "chat history is not included in this restore"
CREATE_NOTICE = "Chat history is not in this bundle"


def _home(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _setup_fake_kirocrew(home)
    (home / "sessions").mkdir()
    (home / "sessions" / "dashboard_chat-a.jsonl").write_text('{"_type": "metadata"}\n')
    return home


def _snapshot(tmp_path: Path, *components: str) -> Path:
    out = tmp_path / "out"
    argv = [str(out), *(("--components", ",".join(components)) if components else ())]
    assert snap.snapshot_main([*argv, *unpinnable_argv()]) == 0
    return next(out.glob("kirocrew-snapshot-*.tar.gz"))


def _restore(bundle: Path, mode: str, *components: str) -> int:
    argv = [str(bundle), "--mode", mode, "--force"]
    if components:
        argv += ["--components", ",".join(components)]
    return snap.restore_main([*argv, *unpinnable_argv()])


def test_restoring_config_warns_once(tmp_path, monkeypatch, capsys):
    _home(tmp_path, monkeypatch)
    bundle = _snapshot(tmp_path)
    capsys.readouterr()
    assert _restore(bundle, "replace") == 0
    assert capsys.readouterr().out.count(WARNING) == 1


def test_a_merge_of_config_warns_once_even_with_a_live_resume_map(tmp_path, monkeypatch, capsys):
    # session_map.json is the kiro-cli resume map, not the chat list, so its
    # presence on either side says nothing about whether the chats arrived.
    _home(tmp_path, monkeypatch)
    bundle = _snapshot(tmp_path, "config")
    capsys.readouterr()
    assert _restore(bundle, "merge", "config") == 0
    assert capsys.readouterr().out.count(WARNING) == 1


def test_it_warns_even_when_the_bundle_has_no_resume_map(tmp_path, monkeypatch, capsys):
    home = _home(tmp_path, monkeypatch)
    (home / "session_map.json").unlink()
    bundle = _snapshot(tmp_path)
    capsys.readouterr()
    assert _restore(bundle, "replace") == 0
    assert capsys.readouterr().out.count(WARNING) == 1


def test_creating_a_bundle_with_config_notes_chats_are_left_out(tmp_path, monkeypatch, capsys):
    _home(tmp_path, monkeypatch)
    _snapshot(tmp_path)
    assert capsys.readouterr().out.count(CREATE_NOTICE) == 1


def test_creating_a_bundle_without_config_prints_no_chat_notice(tmp_path, monkeypatch, capsys):
    _home(tmp_path, monkeypatch)
    out = tmp_path / "out"
    assert snap.snapshot_main([str(out), "--components", "memory", *unpinnable_argv()]) == 0
    assert CREATE_NOTICE not in capsys.readouterr().out


def test_both_commands_say_what_the_bots_were_given_does_not_ride(tmp_path, monkeypatch, capsys):
    """Those files are in ``<kiro home>/mates``, outside the data home a bundle is made of."""
    _home(tmp_path, monkeypatch)
    bundle = _snapshot(tmp_path)
    made = capsys.readouterr().out
    assert _restore(bundle, "merge", "config") == 0
    restored = capsys.readouterr().out
    for said in (made, restored):
        (line,) = [ln for ln in said.splitlines() if "each Bot was given" in ln]
        assert "et them again for each Bot" in line and "copy" not in line
    assert _restore(bundle, "merge", "memory") == 0
    assert "each Bot was given" not in capsys.readouterr().out


def test_config_help_says_what_a_restore_does_not_install(capsys):
    snap._list_components()
    (config_row,) = [line for line in capsys.readouterr().out.splitlines() if "  config " in line]
    assert "session_map.json, project_dir and workspace_dir ride in the bundle" in config_row
    assert "a restore never installs them" in config_row
    assert "chat transcripts (sessions/) are not a component" in config_row


def test_no_warning_when_config_is_not_restored(tmp_path, monkeypatch, capsys):
    _home(tmp_path, monkeypatch)
    bundle = _snapshot(tmp_path)
    capsys.readouterr()
    assert _restore(bundle, "replace", "crons") == 0
    assert WARNING not in capsys.readouterr().out


def test_a_bundle_says_that_webhooks_and_watches_stay_behind(tmp_path, monkeypatch, capsys):
    notice = "Webhook connections and watches (webhooks/) are not in the bundle"
    _home(tmp_path, monkeypatch)
    bundle = _snapshot(tmp_path)
    assert capsys.readouterr().out.count(notice) == 1
    assert _restore(bundle, "replace") == 0
    assert capsys.readouterr().out.count(notice) == 1
    assert _restore(bundle, "merge", "memory") == 0
    assert notice not in capsys.readouterr().out
