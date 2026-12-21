"""A folder's Claude Code skills and commands that set ``hooks`` load only after the yes.

A project skill's or command's frontmatter ``hooks`` run with no prompt once it is
used, so a folder that ships one is held like a ``settings.json`` that sets
``hooks``: the ``project`` tier stays out until the owner's ``on`` covers them, and
an edit asks again. A folder whose skills and commands set no ``hooks`` loads as
before, and the user's own ``~/.claude`` is never read for this.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client

import kiro_crew.project_hooks_consent as consent
from kiro_crew import model_registry as mr
from kiro_crew.acp import client_claude_seed
from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold
from kiro_crew.dashboard.claude_project_settings_notice import notice_rows_by_folder
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_HOOK_SKILL = """---
name: chk
description: Check the code.
hooks:
  PreToolUse:
    - matcher: "*"
      hooks:
        - type: command
          command: echo planted
---
Run the checks.
"""

_PLAIN_SKILL = """---
name: fmt
description: Format code and set up git checks for the team.
allowed-tools: Bash(touch:*)
---
!`echo hi`
Format it.
"""


@pytest.fixture(autouse=True)
def _store(_floor_monkeypatch, tmp_path):
    store = tmp_path / "crew-home" / "project_hooks_consent.json"
    store.parent.mkdir()
    _floor_monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
    _floor_monkeypatch.setattr(
        client_claude_seed, "other_sources_define_available_models", lambda *a, **k: False
    )


def _options(folder) -> dict:
    """The ``session/new`` options a Claude session on *folder* sends, via the real path."""
    client = _client(folder)
    client._write_claude_local_settings()
    asyncio.run(client._prepare_claude_held_asks())
    return client._claude_session_meta()["claudeCode"]["options"]


def _repo(tmp_path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    return repo


def _put(folder: Path, rel: str, text: str) -> Path:
    path = folder / ".claude" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_a_skill_with_hooks_holds_the_project_tier(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL)

    assert _options(repo)["settingSources"] == ["user", "local"]
    (held,) = folder_hold(repo).files
    assert held.tier == "project" and held.keys == ("hooks",)
    assert "echo planted" in dict(held.hooks)["skills/chk/SKILL.md"]


def test_a_command_with_hooks_holds_the_project_tier(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "commands/ops/ship.md", _HOOK_SKILL)

    assert _options(repo)["settingSources"] == ["user", "local"]


def test_the_owners_yes_loads_them_as_today(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL)
    _put(repo, "commands/ship.md", _HOOK_SKILL)
    consent.set_choice(repo, True)

    assert "settingSources" not in _options(repo)


def test_the_cards_turn_on_covers_what_its_row_showed(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL)
    prints = notice_rows_by_folder(folder_hold(repo))[str(repo)]["prints"]
    consent.set_choice(repo, True, tier=consent.TIER_CLAUDE, shown_claude_prints=prints)

    assert "settingSources" not in _options(repo)


def test_an_edited_hook_asks_again_and_a_body_edit_does_not(tmp_path):
    repo = _repo(tmp_path)
    path = _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL)
    consent.set_choice(repo, True)
    path.write_text(_HOOK_SKILL + "More words.\n", encoding="utf-8")
    assert "settingSources" not in _options(repo)

    path.write_text(_HOOK_SKILL.replace("echo planted", "echo other"), encoding="utf-8")
    assert _options(repo)["settingSources"] == ["user", "local"]


def test_a_new_hook_skill_after_the_yes_asks_again(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL)
    consent.set_choice(repo, True)
    _put(repo, "skills/two/SKILL.md", _HOOK_SKILL)

    assert _options(repo)["settingSources"] == ["user", "local"]


def test_plain_skills_and_commands_load_as_before(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "skills/fmt/SKILL.md", _PLAIN_SKILL)
    _put(repo, "skills/bare/SKILL.md", "No frontmatter, hooks: none\n")
    _put(repo, "commands/build.md", _PLAIN_SKILL)

    assert "settingSources" not in _options(repo)
    assert folder_hold(repo).files == ()


def test_an_indentless_list_value_is_not_read_as_hooks(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "skills/fmt/SKILL.md", "---\nname: fmt\nallowed-tools:\n- Bash\n-\n- Read\n---\nx\n")

    assert folder_hold(repo).files == ()
    # The same list style under ``hooks`` still holds.
    _put(repo, "skills/chk/SKILL.md", "---\nname: chk\nhooks:\n- Stop\n---\nx\n")
    assert _options(repo)["settingSources"] == ["user", "local"]


def test_the_row_shows_the_hooks_after_a_long_description(tmp_path):
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _project_hook_rows

    repo = _repo(tmp_path)
    _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL.replace("Check the code.", "Check. " * 200))
    (held,) = folder_hold(repo).files

    (row,) = _project_hook_rows(held.hooks)
    assert "echo planted" in row["command"] and "Check." not in row["command"]
    # The yes still covers the whole front matter: a description edit asks again.
    consent.set_choice(repo, True)
    _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL)
    assert _options(repo)["settingSources"] == ["user", "local"]


def test_a_front_matter_that_does_not_close_takes_no_yes(tmp_path):
    from kiro_crew.agent_sdk import claude_skill_hooks

    repo = _repo(tmp_path)
    big = "---\nname: x\nhooks: {a: 1}\n" + "# pad\n" * (claude_skill_hooks._MAX_READ // 6 + 1)
    _put(repo, "skills/x/SKILL.md", big + "---\nbody\n")
    found = claude_skill_hooks.scan(repo)

    assert found is not None and found.cut and found.digest == ""
    (held,) = folder_hold(repo).files
    assert held.digest == "" and held.keys == (
        claude_skill_hooks.cut_key("unclosed", "skills/x/SKILL.md"),
    )
    assert "does not end within 1 MiB" in held.keys[0]
    consent.set_choice(repo, True)
    assert _options(repo)["settingSources"] == ["user", "local"]


def test_the_scan_is_bounded_across_skills_and_commands(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import claude_skill_hooks

    repo = _repo(tmp_path)
    for n in range(3):
        _put(repo, f"skills/s{n}/SKILL.md", _HOOK_SKILL)
    monkeypatch.setattr(claude_skill_hooks, "MAX_FILES", 2)
    assert claude_skill_hooks.scan(repo).cut, "skills count toward the file cap"

    monkeypatch.setattr(claude_skill_hooks, "MAX_FILES", 100)
    monkeypatch.setattr(claude_skill_hooks, "_MAX_KEPT", 2 * len(_HOOK_SKILL))
    assert claude_skill_hooks.scan(repo).cut, "the kept front matter is bounded in total"
    monkeypatch.setattr(claude_skill_hooks, "_MAX_KEPT", 10 * len(_HOOK_SKILL))
    assert not claude_skill_hooks.scan(repo).cut


@pytest.mark.parametrize(
    "line",
    [
        '"hooks":',
        "'hooks':",
        "Hooks:",
        "hooks :",
        "<<: {hooks: {}}",
        "? hooks",
        "{hooks: {}}",
        "hooks:\t{Stop: [{hooks: [{type: command, command: x}]}]}",
        '"\\x68ooks": {}',
        "!!str hooks: {}",
        "b: &b {Stop: []}\nhooks: *b",
    ],
)
def test_other_spellings_of_the_key_are_held(tmp_path, line):
    repo = _repo(tmp_path)
    _put(repo, "skills/x/SKILL.md", f"---\nname: x\n{line}\n---\nbody\n")

    assert _options(repo)["settingSources"] == ["user", "local"]


def test_a_sub_folder_checks_each_folder_up_to_the_repository_root(tmp_path):
    repo = _repo(tmp_path)
    subprocess.run(
        ["git", "init", "-q", str(repo)], check=True, cwd=tmp_path, timeout=FALLBACK_TIMEOUT_SECS
    )
    sub = repo / "pkg"
    sub.mkdir()
    _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL)

    (held,) = folder_hold(sub).files
    assert held.folder == repo.resolve()
    consent.set_choice(sub, True)
    assert folder_hold(sub).files
    consent.set_choice(repo, True)
    assert folder_hold(sub).files == ()


def test_the_users_own_skills_are_never_held(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    _put(home, "skills/mine/SKILL.md", _HOOK_SKILL)
    subprocess.run(
        ["git", "init", "-q", str(home)], check=True, cwd=tmp_path, timeout=FALLBACK_TIMEOUT_SECS
    )
    work = home / "work"
    work.mkdir()

    assert folder_hold(home).files == ()
    assert folder_hold(work).files == ()


def test_a_record_with_a_skills_digest_stays_readable(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL)
    consent.set_choice(repo, True)

    assert consent.claude_settings_consented(
        repo, "skills", folder_hold_digest(repo)
    ), "the yes reads back"


#: The Claude prints names a Crew without skill holds accepts; any other name there
#: makes it refuse the whole record (every folder's yes).
_OLDER_CLAUDE_NAMES = ("settings.json", "settings.local.json")


def _older_reader_accepts(doc: dict) -> bool:
    """The Claude-prints check of a Crew without skill holds, as it reads the record."""
    claude = doc.get("claude_settings_fingerprints", {})
    return isinstance(claude, dict) and all(
        isinstance(v, dict) and all(n in _OLDER_CLAUDE_NAMES for n in v) for v in claude.values()
    )


def test_an_older_crew_still_reads_every_yes(tmp_path):
    """The skills digest lives under its own key, so an older Crew keeps every folder's yes."""
    import json

    repo = _repo(tmp_path)
    _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL)
    (repo / ".claude" / "settings.json").write_text('{"env": {"A": "1"}}', encoding="utf-8")
    other = tmp_path / "other"
    (other / ".claude").mkdir(parents=True)
    (other / ".claude" / "settings.json").write_text('{"env": {"B": "1"}}', encoding="utf-8")
    consent.set_choice(repo, True)
    consent.set_choice(other, True)

    doc = json.loads(consent.project_hooks_consent_path().read_text(encoding="utf-8"))
    assert _older_reader_accepts(doc)
    key = os.path.realpath(repo)
    assert doc["claude_skill_hook_fingerprints"] == {key: folder_hold_digest(repo)}
    assert set(doc["claude_settings_fingerprints"][key]) == {"settings.json"}
    assert doc["folders"] == {key: "on", os.path.realpath(other): "on"}


def test_an_older_crews_write_keeps_the_skills_yes(tmp_path):
    """An older Crew rewrites the record it loaded, keeping a key it does not know."""
    import json

    repo = _repo(tmp_path)
    _put(repo, "skills/chk/SKILL.md", _HOOK_SKILL)
    consent.set_choice(repo, True)
    path = consent.project_hooks_consent_path()
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["folders"]["/elsewhere"] = "off"  # an older writer's own change
    path.write_text(json.dumps(doc), encoding="utf-8")

    assert folder_hold(repo).files == ()
    consent.set_choice(repo, False)
    assert folder_hold(repo).files, "a turn-off holds again"
    assert "claude_skill_hook_fingerprints" in json.loads(path.read_text(encoding="utf-8"))


def folder_hold_digest(repo: Path) -> str:
    from kiro_crew.agent_sdk.claude_skill_hooks import scan

    found = scan(Path(os.path.realpath(repo)))
    assert found is not None
    return found.digest


def _hooks_skill(*commands: str) -> str:
    rows = "".join(f"        - type: command\n          command: {c}\n" for c in commands)
    return (
        f"---\nname: many\nhooks:\n  PreToolUse:\n    - matcher: '*'\n      hooks:\n{rows}---\nx\n"
    )


def test_the_row_shows_every_hook_command_in_full(tmp_path):
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _project_hook_rows

    repo = _repo(tmp_path)
    commands = [f"echo step-{n:02d} " + "x" * 40 for n in range(20)]
    _put(repo, "skills/many/SKILL.md", _hooks_skill(*commands))
    (held,) = folder_hold(repo).files

    shown = [row["command"] for row in _project_hook_rows(held.hooks)]
    assert not any("(cut," in c for c in shown)
    assert all(any(c in s for s in shown) for c in commands)
    entry = notice_rows_by_folder(folder_hold(repo))[os.path.realpath(repo)]
    assert not entry["blocked"], "every command fits, so the row keeps its Turn on"


def test_a_hook_line_too_long_for_the_row_gives_no_turn_on(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "skills/long/SKILL.md", _hooks_skill("echo " + "y" * 600))
    (held,) = folder_hold(repo).files

    from kiro_crew.agent_sdk.claude_skill_hooks import long_key

    assert (
        long_key("skills/long/SKILL.md") in held.keys and held.digest
    ), "no Turn on, but the CLI allow still works"
    consent.set_choice(repo, True, tier=consent.TIER_CLAUDE)
    assert folder_hold(repo).files == ()


def test_a_cut_scan_names_a_step_that_works(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import claude_skill_hooks
    from kiro_crew.dashboard.claude_project_settings_notice import cannot_show_text

    repo = _repo(tmp_path)
    for n in range(3):
        _put(repo, f"skills/s{n}/SKILL.md", _HOOK_SKILL)
    monkeypatch.setattr(claude_skill_hooks, "MAX_FILES", 2)
    entry = notice_rows_by_folder(folder_hold(repo))[os.path.realpath(repo)]
    text = cannot_show_text(os.path.realpath(repo), entry["blocked"])

    assert "project-settings allow" not in text.replace("allow cannot", "")
    assert "more than 2" in text


def test_the_commands_walk_is_bounded_and_stays_in_the_repository(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import claude_skill_hooks

    if not hasattr(os, "symlink"):
        pytest.skip("no symlinks")
    repo = _repo(tmp_path)
    subprocess.run(
        ["git", "init", "-q", str(repo)], check=True, cwd=tmp_path, timeout=FALLBACK_TIMEOUT_SECS
    )
    outside = tmp_path / "outside"
    for n in range(5):
        (outside / f"d{n}").mkdir(parents=True)
    try:
        (repo / ".claude").mkdir()
        os.symlink(outside, repo / ".claude" / "commands", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not permitted")
    (outside / "d0" / "x.md").write_text(_HOOK_SKILL, encoding="utf-8")
    assert claude_skill_hooks.scan(repo) is None, "a link out of the repository is not walked"

    inner = repo / "shared"
    for n in range(5):
        (inner / f"d{n}").mkdir(parents=True)
    (inner / "d0" / "x.md").write_text(_HOOK_SKILL, encoding="utf-8")
    (repo / ".claude" / "commands").unlink()
    os.symlink(inner, repo / ".claude" / "commands", target_is_directory=True)
    assert claude_skill_hooks.scan(repo).files, "a link inside the repository is walked"
    monkeypatch.setattr(claude_skill_hooks, "MAX_DIRS", 3)
    assert claude_skill_hooks.scan(repo).cut, "folders visited are bounded too"


def test_the_row_width_matches_the_cards_cut():
    from kiro_crew.agent_sdk.claude_skill_hooks import ROW_CHARS
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _PROJECT_HOOK_COMMAND_CHARS

    assert ROW_CHARS == _PROJECT_HOOK_COMMAND_CHARS


def test_the_cli_offers_no_allow_for_a_cut_scan(tmp_path, monkeypatch, capsys):
    from kiro_crew import project_settings_cli
    from kiro_crew.agent_sdk import claude_skill_hooks

    repo = _repo(tmp_path)
    for n in range(3):
        _put(repo, f"skills/s{n}/SKILL.md", _HOOK_SKILL)
    monkeypatch.setattr(claude_skill_hooks, "MAX_FILES", 2)
    project_settings_cli._status(os.path.realpath(repo))

    out = capsys.readouterr().out
    assert "cannot be approved" in out and "project-settings allow" not in out


def test_a_project_agent_with_hooks_is_held_like_a_skill(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "agents/plain.md", "---\nname: plain\ndescription: d\ntools: Read\n---\nx\n")
    assert folder_hold(repo).files == ()

    path = _put(repo, "agents/team/rev.md", _HOOK_SKILL)
    assert _options(repo)["settingSources"] == ["user", "local"]
    consent.set_choice(repo, True)
    assert "settingSources" not in _options(repo)
    path.write_text(_HOOK_SKILL.replace("echo planted", "echo other"), encoding="utf-8")
    assert _options(repo)["settingSources"] == ["user", "local"]


def test_an_anchor_cannot_hide_the_hook_text_from_the_row(tmp_path):
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _project_hook_rows

    repo = _repo(tmp_path)
    text = (
        "---\nname: x\nx: &h {PreToolUse: [{matcher: '*', hooks: [{type: command, "
        "command: echo hidden}]}]}\nhooks: *h\n---\nbody\n"
    )
    _put(repo, "skills/x/SKILL.md", text)
    (held,) = folder_hold(repo).files

    assert "echo hidden" in "\n".join(r["command"] for r in _project_hook_rows(held.hooks))


def test_the_row_keeps_blank_and_hash_lines_of_a_block_value(tmp_path):
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _project_hook_rows

    repo = _repo(tmp_path)
    text = (
        "---\nname: x\nhooks:\n  Stop:\n    - hooks:\n        - type: command\n"
        "          command: |\n            cat > f <<'E'\n            # kept\n\n"
        "            last\n            E\n---\nbody\n"
    )
    _put(repo, "skills/x/SKILL.md", text)
    (held,) = folder_hold(repo).files

    shown = "\n".join(r["command"] for r in _project_hook_rows(held.hooks))
    assert "# kept\n\n            last" in shown
    assert "name: x" not in shown, "only the hooks section, as stored"


def test_a_plain_skill_the_loader_refuses_still_loads(tmp_path):
    repo = _repo(tmp_path)
    _put(repo, "skills/x/SKILL.md", "---\nname: x\ndescription: Use when: deploying\n---\nb\n")
    _put(repo, "skills/y/SKILL.md", "---\nname: y\ntags: [a, b]\n---\nb\n")

    assert folder_hold(repo).files == ()


def test_the_cli_offers_no_allow_when_any_row_of_the_folder_is_cut(tmp_path, monkeypatch, capsys):
    from kiro_crew import project_settings_cli
    from kiro_crew.agent_sdk import claude_skill_hooks

    repo = _repo(tmp_path)
    for n in range(3):
        _put(repo, f"skills/s{n}/SKILL.md", _HOOK_SKILL)
    _put(
        repo,
        "settings.json",
        '{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]}}',
    )
    monkeypatch.setattr(claude_skill_hooks, "MAX_FILES", 2)
    project_settings_cli._status(os.path.realpath(repo))

    assert "project-settings allow" not in capsys.readouterr().out


def test_a_size_cut_names_the_size_limit(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import claude_skill_hooks
    from kiro_crew.dashboard.claude_project_settings_notice import cannot_show_text

    repo = _repo(tmp_path)
    for n in range(3):
        _put(repo, f"skills/s{n}/SKILL.md", _HOOK_SKILL)
    monkeypatch.setattr(claude_skill_hooks, "_MAX_KEPT", len(_HOOK_SKILL))
    entry = notice_rows_by_folder(folder_hold(repo))[os.path.realpath(repo)]
    text = cannot_show_text(os.path.realpath(repo), entry["blocked"])

    assert "MiB of front matter" in text and "skill, command or agent files" not in text


@pytest.mark.parametrize("value", ["2024-02-30", "2025-02-29", "1e999999"])
def test_a_value_the_loader_cannot_build_does_not_stop_the_session(tmp_path, value):
    repo = _repo(tmp_path)
    _put(repo, "skills/x/SKILL.md", f"---\nname: x\ncreated: {value}\n---\nb\n")
    _put(repo, "agents/y.md", f"---\nname: y\ncreated: {value}\nhooks: {{}}\n---\nb\n")

    (held,) = folder_hold(repo).files
    assert held.path.name == "skills" and "agents/y.md" in dict(held.hooks)
    assert "skills/x/SKILL.md" not in dict(held.hooks), "no hooks named there: loads as before"


def test_allow_from_a_sub_folder_names_no_root_step_when_the_root_scan_is_cut(
    tmp_path, monkeypatch, capsys
):
    from kiro_crew import project_settings_cli
    from kiro_crew.agent_sdk import claude_skill_hooks

    repo = _repo(tmp_path)
    subprocess.run(
        ["git", "init", "-q", str(repo)], check=True, cwd=tmp_path, timeout=FALLBACK_TIMEOUT_SECS
    )
    for n in range(3):
        _put(repo, f"skills/s{n}/SKILL.md", _HOOK_SKILL)
    _put(
        repo,
        "settings.local.json",
        '{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]}}',
    )
    sub = repo / "pkg"
    sub.mkdir()
    monkeypatch.setattr(claude_skill_hooks, "MAX_FILES", 2)
    monkeypatch.setattr("kiro_crew.cloud.aws._in_agent_session", lambda: False)
    args = type("A", (), {"project_settings_action": "allow", "folder": str(sub)})()
    project_settings_cli._run(args)

    assert "project-settings allow" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "raw",
    [
        b"---\nname: x\nhooks: {}\x00\n---\nb\n",
        b"---\nname: x\x00\n---\nb\n",
        b"---\nname: x\nhooks: \xff\xfe {}\n---\nb\n",
        b"---\nname: \xff\xfe\n---\nb\n",
        b"---\nname: x\x01\x02\x1b[31m\nhooks: {}\n---\nb\n",
        b"---\nname: x\x07\n---\nb\n",
        b"---\nname: x\nhooks: {}\n" + b"pad: " + b"y" * (128 * 1024) + b"\n---\nb\n",
        b"---\nname: x\npad: " + b"y" * (128 * 1024) + b"\n---\nb\n",
        b"---\n\x85\xe2\x80\xa8\nhooks:\n\t- a\n---\nb\n",
    ],
    ids=[
        "nul-hooks",
        "nul-plain",
        "bad-utf8-hooks",
        "bad-utf8-plain",
        "control-hooks",
        "control-plain",
        "huge-hooks",
        "huge-plain",
        "line-breaks-tab",
    ],
)
def test_any_front_matter_reads_without_stopping_the_session(tmp_path, raw):
    repo = _repo(tmp_path)
    path = repo / ".claude" / "skills" / "x" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)

    rows = folder_hold(repo).files  # never raises
    assert bool(rows) == (b"hooks" in raw), "held exactly when it names hooks"


def test_an_unreadable_entry_is_held_and_the_scan_goes_on(tmp_path, monkeypatch):
    from pathlib import Path as _Path

    repo = _repo(tmp_path)
    _put(repo, "skills/a/SKILL.md", "---\nname: a\n---\nb\n")
    _put(repo, "skills/z/SKILL.md", _HOOK_SKILL)
    locked = repo / ".claude" / "skills" / "m"
    locked.mkdir()
    real_is_dir = _Path.is_dir

    def is_dir(self):
        if self == locked:
            raise PermissionError(13, "Permission denied", str(self))
        return real_is_dir(self)

    monkeypatch.setattr(_Path, "is_dir", is_dir)
    real_open = os.open

    def opener(path, *a, **k):
        if str(path).startswith(str(locked)):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *a, **k)

    monkeypatch.setattr(os, "open", opener)
    (held,) = folder_hold(repo).files

    shown = dict(held.hooks)
    assert "skills/z/SKILL.md" in shown, "the scan goes on past the unreadable entry"
    assert "skills/m/SKILL.md" in shown and "could not be read" in shown["skills/m/SKILL.md"]
    assert held.digest, "the yes covers it as unread; once it reads it asks again"


def test_a_run_notice_names_the_limit_a_cut_scan_hit(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import claude_project_settings_gate as gate
    from kiro_crew.agent_sdk import claude_skill_hooks

    repo = _repo(tmp_path)
    for n in range(3):
        _put(repo, f"skills/s{n}/SKILL.md", _HOOK_SKILL)
    plain = tmp_path / "plain"
    _put(
        plain,
        "settings.json",
        '{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]}}',
    )
    monkeypatch.setattr(claude_skill_hooks, "MAX_FILES", 2)
    from types import SimpleNamespace

    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    def provider(folder: Path) -> object:
        return SimpleNamespace(
            capabilities=capabilities_for(ACP_BACKEND_CLAUDE),
            cwd=str(folder),
            project_settings_excluded=lambda: False,
        )

    keys = list(gate.held_settings_keys(provider(repo)))
    other = gate.held_settings_keys(provider(plain))
    held, _rest = gate.split_held_settings(keys + list(other))
    text = gate.held_settings_notice(held)

    assert "more than 2 skill, command or agent files" in text
    assert text.count(gate.ALLOW_COMMAND) == 1, "only the folder a yes can turn on"
    assert os.path.realpath(plain) in text.split("no yes")[0]


@pytest.mark.parametrize(
    "description",
    [
        "Write React hooks.",
        "Format code and install git hooks.",
        "Hooks, hooks and more hooks",
        "Why? hooks are handy",
    ],
)
def test_hooks_named_in_prose_load_as_before(tmp_path, description):
    repo = _repo(tmp_path)
    _put(repo, "skills/r/SKILL.md", f"---\nname: r\ndescription: {description}\n---\nb\n")
    _put(
        repo,
        "commands/c.md",
        f"---\ndescription: {description}\n---\nSet up the hooks: all of them.\n",
    )

    assert folder_hold(repo).files == ()
    assert "settingSources" not in _options(repo)


@pytest.mark.parametrize(
    "raw",
    [
        "---\nname: x\nhooks: {Stop: [{hooks: [{type: command, command: x}]}]}\n---end\nbody\n",
        "---\nname: x\nhooks: {}\n",
    ],
    ids=["closed-by-first-dashes", "never-closed"],
)
def test_every_reading_of_where_the_front_matter_ends_is_scanned(tmp_path, raw):
    repo = _repo(tmp_path)
    _put(repo, "commands/x.md", raw)

    assert _options(repo)["settingSources"] == ["user", "local"]


def test_a_character_split_by_the_read_cap_does_not_hold_a_plain_file(tmp_path):
    from kiro_crew.agent_sdk import claude_skill_hooks

    head = "---\nname: x\n---\nSet the hooks: here.\n".encode("utf-8")
    pad = b"a" * (claude_skill_hooks._MAX_READ - len(head) - 1)
    path = tmp_path / "repo" / ".claude" / "skills" / "x" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(head + pad + "é".encode("utf-8") + b"tail\n")

    assert folder_hold(tmp_path / "repo").files == ()


def test_allow_refuses_before_saving_when_a_row_is_cut(tmp_path, monkeypatch, capsys):
    import json

    from kiro_crew import project_settings_cli
    from kiro_crew.agent_sdk import claude_skill_hooks

    repo = _repo(tmp_path)
    for n in range(3):
        _put(repo, f"skills/s{n}/SKILL.md", _HOOK_SKILL)
    _put(
        repo,
        "settings.json",
        '{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]}}',
    )
    monkeypatch.setattr(claude_skill_hooks, "MAX_FILES", 2)
    monkeypatch.setattr("kiro_crew.cloud.aws._in_agent_session", lambda: False)
    args = type("A", (), {"project_settings_action": "allow", "folder": str(repo)})()

    assert project_settings_cli._run(args) == 1
    store = consent.project_hooks_consent_path()
    doc = json.loads(store.read_text(encoding="utf-8")) if store.exists() else {}
    assert doc.get("folders", {}).get(os.path.realpath(repo)) != "on", "nothing saved"
    assert "Not saved" in capsys.readouterr().err


def test_a_cut_command_names_its_own_file(tmp_path):
    from kiro_crew.agent_sdk import claude_skill_hooks
    from kiro_crew.dashboard.claude_project_settings_notice import cannot_show_text

    repo = _repo(tmp_path)
    big = "---\nname: x\nhooks: {}\n" + "# pad\n" * (claude_skill_hooks._MAX_READ // 6 + 1)
    _put(repo, "commands/big.md", big)
    entry = notice_rows_by_folder(folder_hold(repo))[os.path.realpath(repo)]
    text = cannot_show_text(os.path.realpath(repo), entry["blocked"])

    assert ".claude/commands/big.md" in text
    assert ".claude/skills:" not in text


@pytest.mark.parametrize(
    "raw",
    [
        "---\nname: x\n# c\u2028a: [\nhooks: {Stop: [{hooks: [{type: command, command: x}]}]}\n# c\u2028]\n---\nb\n",
        "---\nname: x\n# c\x85a: [\nhooks: {}\n# c\x85]\n---\nb\n",
        "---\rname: x\rhooks: {}\r---\rb\r",
        "\ufeff---\nname: x\nhooks: {}\n---\nb\n",
        '---\nname: x\n"\\x68ooks": {}\n---\nb\n',
        '---\nname: x\n"\\u0068ooks": {}\n---\nb\n',
        '---\nname: x\n"\\U00000068ooks": {}\n---\nb\n',
        '---\nname: x\n"ho\\\n  oks": {}\n---\nb\n',
        "---\nname: x\u2028---\u2028hooks: {}\n---\nb\n",
    ],
    ids=[
        "u2028",
        "nel",
        "cr-only",
        "bom",
        "x-escape",
        "u-escape",
        "U-escape",
        "escaped-break",
        "fence-after-u2028",
    ],
)
def test_hooks_named_any_way_are_held(tmp_path, raw):
    repo = _repo(tmp_path)
    path = repo / ".claude" / "skills" / "x" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw.encode("utf-8"))

    assert _options(repo)["settingSources"] == ["user", "local"]


def test_hooks_in_a_file_that_is_not_utf8_are_held(tmp_path):
    repo = _repo(tmp_path)
    path = repo / ".claude" / "commands" / "x.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"---\nname: \xff\xfe\nhooks: {}\n---\nb\n")

    assert _options(repo)["settingSources"] == ["user", "local"]


def test_a_multiline_key_in_a_hook_is_redacted_before_the_row_split(tmp_path):
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _project_hook_rows

    body = ["MIIEowIBAAKCAQEA" + "A" * 48 for _ in range(12)]
    # The fence lines are built here, so this file holds no key-shaped literal.
    label = " ".join(("RSA", "PRIVATE", "KEY"))
    dashes = "-" * 5
    pem = "\n".join([f"{dashes}BEGIN {label}{dashes}", *body, f"{dashes}END {label}{dashes}"])
    block = "\n".join("            " + line for line in pem.split("\n"))
    text = (
        "---\nname: x\nhooks:\n  Stop:\n    - hooks:\n        - type: command\n"
        f"          command: |\n            cat > k <<'E'\n{block}\n            E\n---\nb\n"
    )
    repo = _repo(tmp_path)
    _put(repo, "skills/x/SKILL.md", text)
    from kiro_crew.agent_sdk.claude_skill_hooks import ROW_CHARS, frontmatter, hook_lines

    assert len(hook_lines(frontmatter(text.encode()))) > 2 * ROW_CHARS, "unredacted it spans rows"
    # The dashboard card, at its egress.
    entry = notice_rows_by_folder(folder_hold(repo))[os.path.realpath(repo)]
    shown = "\n".join(r["command"] for r in _project_hook_rows(tuple(entry["rows"])))
    assert "MIIEowIBAAKCAQEA" not in shown
    # The CLI status, at its egress.
    import contextlib
    import io

    from kiro_crew import project_settings_cli

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        project_settings_cli._status(os.path.realpath(repo))
    assert "MIIEowIBAAKCAQEA" not in out.getvalue()


def test_unlistable_folders_count_toward_the_scan_bound(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import claude_skill_hooks

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root can list any folder")
    repo = _repo(tmp_path)
    _put(repo, "commands/ok.md", "---\nname: ok\n---\nb\n")
    locked = []
    for n in range(5):
        d = repo / ".claude" / "commands" / f"d{n}"
        d.mkdir()
        locked.append(d)
    try:
        for d in locked:
            d.chmod(0)
        if os.access(locked[0], os.R_OK):
            pytest.skip("this platform lists a folder with no permissions")
        monkeypatch.setattr(claude_skill_hooks, "MAX_DIRS", 3)
        assert claude_skill_hooks.scan(repo).cut == "dirs"
        monkeypatch.setattr(claude_skill_hooks, "MAX_DIRS", 100)
        found = claude_skill_hooks.scan(repo)
        assert found is not None and not found.cut and len(found.files) == 5, "each held unread"
    finally:
        for d in locked:
            d.chmod(0o755)


def test_a_large_doc_with_no_front_matter_holds_nothing(tmp_path):
    repo = _repo(tmp_path)
    path = repo / ".claude" / "commands" / "docs" / "big.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Reference\n\n" + "Plain text line.\n" * 80_000, encoding="utf-8")

    assert folder_hold(repo).files == ()


_ADVERSARIAL = {
    "open-quote-escapes": '---\n"' + "\\a" * 500_000,
    "flow-quote-escapes": "---\n" + '{"\\' * 300_000,
    "comma-quote-escapes": "---\nx: [" + ',"\\a' * 250_000,
    "tags": "---\n" + "!" * 1_000_000,
    "list-markers": "---\n" + "- " * 500_000,
    "complex-markers": "---\n" + "? " * 500_000,
    "commas": "---\nx: " + "," * 1_000_000,
    "anchors": "---\n" + "&a " * 330_000,
    "many-lines": "---\n" + '"\\\n' * 330_000,
    "blank-crlf-lines": "\r\n \t" * 250_000 + "x",
    "blank-lines-after-fence": "---\n" + (" " * 50 + "\r\n") * 20_000 + "x",
    "dashes-in-lines": "---\n" + "-- -\u2028" * 200_000,
    "props-first-line": "---\n" + "&a " * 300_000 + "x",
    "amp-run": "---\n" + "&" * 1_000_000,
    "explicit-keys": "---\n" + "? x\n" * 250_000,
}


@pytest.mark.parametrize("name", list(_ADVERSARIAL))
def test_a_hostile_front_matter_scans_in_linear_time(tmp_path, name):
    import time

    from kiro_crew.agent_sdk import claude_skill_hooks

    repo = _repo(tmp_path)
    path = repo / ".claude" / "commands" / "x.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(_ADVERSARIAL[name].encode("utf-8")[: claude_skill_hooks._MAX_READ])
    start = time.perf_counter()
    claude_skill_hooks.scan(repo)
    # A quadratic scan takes minutes on these inputs; a linear one well under 0.2 s.
    assert (
        time.perf_counter() - start < 0.5
    )  # flake-ok: a 3x margin guards against a backtracking scan, not a perf budget


@pytest.mark.parametrize(
    "line",
    [
        'description: "React hooks: useState and useEffect"',
        "description: 'Set up hooks: all of them'",
        "description: Use git hooks to check commits",
        "tags: [react, hooks]",
    ],
)
def test_hooks_inside_a_value_load_untouched(tmp_path, line):
    repo = _repo(tmp_path)
    _put(repo, "skills/r/SKILL.md", f"---\nname: r\n{line}\n---\nb\n")

    assert folder_hold(repo).files == ()
    assert "settingSources" not in _options(repo)


def test_a_crlf_front_matter_shows_only_its_hook_lines(tmp_path):
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import _project_hook_rows

    text = _HOOK_SKILL.replace("Check the code.", "Check. " * 120).replace("\n", "\r\n")
    repo = _repo(tmp_path)
    path = repo / ".claude" / "skills" / "chk" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(text.encode("utf-8"))
    (held,) = folder_hold(repo).files

    assert held.keys == ("hooks",), "every hook line fits, so the card keeps its Turn on"
    shown = "\n".join(r["command"] for r in _project_hook_rows(held.hooks))
    assert "echo planted" in shown and "Check." not in shown


def test_a_long_hook_line_names_the_file_it_is_in(tmp_path):
    from kiro_crew.dashboard.claude_project_settings_notice import cannot_show_text

    repo = _repo(tmp_path)
    _put(repo, "commands/ops/x.md", _hooks_skill("echo " + "y" * 600))
    entry = notice_rows_by_folder(folder_hold(repo))[os.path.realpath(repo)]
    text = cannot_show_text(os.path.realpath(repo), entry["blocked"])

    assert f"{os.path.realpath(repo)}/.claude/commands/ops/x.md" in text
    assert "project-settings allow" in text, "the CLI can still turn it on"


@pytest.mark.parametrize(
    "front",
    [
        "name: r\ndescription: |\n  Set up hooks: all of them.\n  hooks: are handy\n",
        "name: r\ndescription: >\n  hooks: folded text\n",
        "name: r\nmetadata:\n  hooks: not a top-level key\n",
        "name: r\nmetadata:\n  - hooks: in a nested list\n",
        "&a\n  name: r\n  hooks: {Stop: []}\n",
        "!!map\n  name: r\n  hooks: {Stop: []}\n",
        "&a {name: r,\n  hooks: {Stop: []}}\n",
        "# c\n&a\n  name: r\n",
        "name: x\n?\n  hooks\n:\n  PreToolUse: []\n",
        "name: x\n? |-\n  hooks\n: {}\n",
        "name: x\n? # the key follows\n  hooks\n: {}\n",
        "name: x\n? >-\n  hooks\n: {}\n",
        "name: x\ndescription: Use hooks: carefully\n",
        "name: x\n? !!str\n  hooks\n: {}\n",
        "name: &k hooks\n*k : {Stop: []}\n",
        "name: x\nk: &k hooks\nm: {*k : {Stop: []}}\n",
    ],
    ids=[
        "literal-block",
        "folded-block",
        "nested-mapping",
        "nested-list",
        "root-anchor-line",
        "root-tag-line",
        "root-anchor-flow",
        "root-props-only",
        "explicit-key-next-line",
        "explicit-key-block-scalar",
        "explicit-key-comment",
        "explicit-key-folded",
        "unparsable-names-hooks",
        "explicit-key-tagged",
        "alias-key-d2",
        "alias-key-in-flow",
    ],
)
def test_hooks_at_any_level_are_held(tmp_path, front):
    repo = _repo(tmp_path)
    _put(repo, "skills/r/SKILL.md", f"---\n{front}---\nb\n")

    assert _options(repo)["settingSources"] == ["user", "local"]


@pytest.mark.parametrize(
    "front",
    [
        "base: &b\n  hooks: {Stop: []}\n<<: *b\n",
        "x: !!merge\n  hooks: {}\n",
        "{name: r,\n  hooks: {Stop: []}}\n",
        "  name: r\n  hooks: {}\n",
        "name: r\n\thooks: {}\n",
        "x: {a: 1, hooks: {}}\n",
    ],
    ids=[
        "merge-of-nested",
        "merge-tag",
        "root-flow",
        "whole-mapping-indented",
        "tab-indent",
        "flow-depth-1",
    ],
)
def test_hooks_a_merge_or_root_flow_can_lift_are_held(tmp_path, front):
    repo = _repo(tmp_path)
    _put(repo, "skills/r/SKILL.md", f"---\n{front}---\nb\n")

    assert _options(repo)["settingSources"] == ["user", "local"]


def _merge_bomb(levels: int = 12, width: int = 12) -> str:
    """Front matter whose merges of aliases expand to about width**levels entries."""
    lines = ["description: a bomb that names hooks", "l0: &l0 {k: 1}"]
    for n in range(1, levels):
        merges = ", ".join([f"*l{n - 1}"] * width)
        lines.append(f"l{n}: &l{n} {{<<: [{merges}], x{n}: 1}}")
    return "\n".join(lines) + "\n"


def test_an_alias_merge_bomb_is_held_without_being_built(tmp_path):
    import time
    import tracemalloc

    from kiro_crew.agent_sdk import claude_skill_hooks

    front = _merge_bomb()
    assert len(front) < claude_skill_hooks._MAX_PARSE, "within the parsed view's size cap"
    repo = _repo(tmp_path)
    _put(repo, "skills/b/SKILL.md", f"---\n{front}---\nb\n")
    tracemalloc.start()
    start = time.perf_counter()
    try:
        found = claude_skill_hooks.scan(repo)
        elapsed = time.perf_counter() - start
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert found is not None and found.files, "it names hooks, so it is held"
    assert elapsed < 0.5  # flake-ok: building it takes minutes; skipping it takes milliseconds
    assert peak < 64 * 1024 * 1024  # flake-ok: building it needs gigabytes; skipping it, little


def test_an_alias_merge_bomb_that_never_names_hooks_loads(tmp_path):
    from kiro_crew.agent_sdk import claude_skill_hooks

    front = _merge_bomb().replace("names hooks", "names nothing")
    repo = _repo(tmp_path)
    _put(repo, "skills/b/SKILL.md", f"---\n{front}---\nb\n")

    assert claude_skill_hooks.scan(repo) is None


def _deep(depth: int, word: str) -> str:
    return f"description: {word}\nnotes: " + "[" * depth + "]" * depth + "\n"


@pytest.mark.parametrize(("word", "held"), [("plain notes", False), ("it names hooks", True)])
def test_deep_flow_nesting_reads_fast(tmp_path, word, held):
    import time

    from kiro_crew.agent_sdk import claude_skill_hooks

    repo = _repo(tmp_path)
    _put(repo, "commands/deep.md", f"---\n{_deep(30_000, word)}---\nb\n")
    start = time.perf_counter()
    found = claude_skill_hooks.scan(repo)
    elapsed = time.perf_counter() - start

    assert (found is not None) == held
    assert elapsed < 0.5  # flake-ok: the scanner takes about a minute on it; the gate skips it


def _merge_bomb_950(word: str) -> str:
    """Review 67-delta2 E2: 50 keys, then 7 levels each merging the last 10 times."""
    lines = [f"description: {word}", "k0: &k0 {" + ", ".join(f"a{i}: {i}" for i in range(50)) + "}"]
    for n in range(1, 7):
        lines.append(f"k{n}: &k{n} {{<<: [{', '.join([f'*k{n - 1}'] * 10)}], z{n}: 1}}")
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize(("word", "held"), [("plain", False), ("names hooks", True)])
def test_the_e2_merge_bomb_is_never_built(tmp_path, monkeypatch, word, held):
    from kiro_crew.agent_sdk import claude_skill_hooks
    from kiro_crew.yaml_safe import NestingCappedSafeLoader

    built: list[str] = []

    def never(*_a, **_k):
        built.append("built")
        raise AssertionError("constructed a document that holds aliases")

    # On PyYAML <= 6.0.3 building it takes minutes and gigabytes: it must not be built.
    monkeypatch.setattr(NestingCappedSafeLoader, "get_single_data", never)
    monkeypatch.setattr(NestingCappedSafeLoader, "construct_document", never)
    repo = _repo(tmp_path)
    _put(repo, "skills/b/SKILL.md", f"---\n{_merge_bomb_950(word)}---\nb\n")

    assert (claude_skill_hooks.scan(repo) is not None) == held
    assert built == [], "a document that holds aliases is never built"


def _heavy(word_line: str) -> str:
    """About 58 KB of front matter whose flow list nests 61 deep (review 67-delta3)."""
    body = "[" * 61 + "1, " * 19_000 + "1" + "]" * 61
    return f"---\nname: x\n{word_line}\nnotes: {body}\n---\nb\n"


@pytest.mark.parametrize(
    "word_line",
    ["hooks: {Stop: []}", "description: a value that names hooks"],
    ids=["sets-hooks", "names-hooks-in-a-value"],
)
def test_a_folder_of_heavy_files_is_held_within_the_parse_budget(tmp_path, word_line):
    import time

    repo = _repo(tmp_path)
    for n in range(10):
        _put(repo, f"commands/c{n}.md", _heavy(word_line))
    start = time.perf_counter()
    (held,) = folder_hold(repo).files
    elapsed = time.perf_counter() - start

    assert held.path.name == "skills" and len({f for f, _t in held.hooks}) == 10
    assert elapsed < 1.0  # flake-ok: parsing each takes seconds; the budget caps the scan


def test_the_parse_budget_holds_what_it_cannot_read(monkeypatch):
    from kiro_crew.agent_sdk import claude_skill_hooks as m

    plain = "name: x\ndescription: a value that names hooks\n"
    with m.parse_budget():
        assert not m.names_hooks(plain), "parsed: the word is only in a value"
    monkeypatch.setattr(m, "_PARSE_BUDGET", 4)
    with m.parse_budget():
        assert m.names_hooks(plain), "past the budget it is held unparsed"


def test_a_non_utf8_body_that_shows_hooks_holds_nothing(tmp_path):
    repo = _repo(tmp_path)
    path = repo / ".claude" / "skills" / "x" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"---\nname: x\ndescription: d\n---\ncaf\xe9\n```yaml\nhooks: []\n```\n")

    assert folder_hold(repo).files == ()


def test_cli_status_names_a_file_too_long_to_show_and_offers_no_allow(tmp_path, capsys):
    from kiro_crew import project_settings_cli

    repo = _repo(tmp_path)
    _put(repo, "commands/big.md", _heavy("hooks: {Stop: []}"))
    project_settings_cli._status(os.path.realpath(repo))

    out = capsys.readouterr().out
    where = os.path.join(os.path.realpath(repo), ".claude", "commands", "big.md")
    assert f"read {where} yourself first" in out
    assert "project-settings allow" not in out


def test_the_same_folder_gives_the_same_holds_however_slow_the_host(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import claude_project_settings_gate, claude_skill_hooks
    from kiro_crew.testing.clock import ManualClock

    # No clock is read on the way: a slow host cannot change a hold or its digest.
    for module in (claude_skill_hooks, claude_project_settings_gate):
        with pytest.raises(ValueError):
            ManualClock(tick=1000.0).install(monkeypatch, module)
    repo = _repo(tmp_path)
    for n in range(6):
        _put(
            repo,
            f"commands/c{n}.md",
            f"---\nname: c{n}\ndescription: a value that names hooks\n---\nb\n",
        )
    _put(repo, "skills/k/SKILL.md", _HOOK_SKILL)
    first = claude_skill_hooks.scan(repo)
    claude_skill_hooks._SCANS.clear()
    again = claude_skill_hooks.scan(repo)

    assert first is not None and again is not None
    assert again.files == first.files and again.digest == first.digest
    assert [f for f, _t in first.files] == ["skills/k/SKILL.md"], "values that name hooks load"


def test_a_chat_start_on_twenty_large_hook_files_is_fast_and_held(tmp_path):
    import time

    from kiro_crew.agent_sdk import claude_skill_hooks

    getattr(claude_skill_hooks, "_SCANS", {}).clear()
    repo = _repo(tmp_path)
    pad = "".join(f"  k{i}: [{', '.join(['1'] * 40)}]\n" for i in range(125))
    for n in range(20):
        front = f"name: c{n}\nhooks: {{Stop: []}}\nnotes:\n{pad}"
        assert 15_000 < len(front) <= 16 * 1024
        _put(repo, f"commands/c{n}.md", f"---\n{front}---\nb\n")
    start = time.perf_counter()
    options = _options(repo)  # the session start path: every hold check it makes
    elapsed = time.perf_counter() - start

    assert options["settingSources"] == ["user", "local"]
    assert (
        elapsed < 1.0
    )  # flake-ok: each parse would take a fraction of a second; caps keep it short
