"""The build names each field of a crew bundle that keeps a host path or the account name.

Such a value ships as written, so the build's notes name its field. The bundle does not
change, and a note prints no text the owner wrote: build output lands in logs.
"""

from __future__ import annotations

import getpass
import json
import random
import re
import subprocess
import sys
from unittest.mock import Mock

import pytest

from kiro_crew.crew_packaging.pipeline import spec as spec_owner

from .test_producer import BUILD_MODULE, _child_env, _posix_only, load_build, make_crew

ACCOUNT = "kestrelbuild"
WIN_HOME = "C:\\Users\\" + ACCOUNT
PATH_KEPT, NAME_KEPT = "absolute host path kept", "build account name kept"

# fmt: off
HOST_PATHS = [
    "/home/a", "hi from /home/a/x", "--dir=/Users/a/x", "first line\n/home/a", "/root", "/root/x",
    "cd /root && run", "/mnt/c/Users/a", "file:///home/a/**", "skill:///Users/a/**/SKILL.md",
    "C:\\Users\\a", "c:/Users/a", "see D:\\x now", "file:///C:/Users/a", "skill://d:\\skills\\**",
    "\\\\server\\share\\file", "-I/home/a/inc", "-v/Users/a:/data", "-IC:\\inc", "FILE:///home/a",
    "/root.", "The files are in /root.", "(/root.)",
]
LOOK_ALIKES = [
    "and/or", "http://host/home/x", "http://h:80/root", "https://h/Users/a", "version C:1", "./home/x",
    "../Users/y", "${BASE}/home/y", "~/home/z", "/rootfs", "/root.txt", "/root.d/x", "/root.5", "/root-ca",
    "/usr/bin/node", "/mnt/data/x", "/home/", "//server/share", "a\\b", "", "x-I/home/a", "1C:\\a", "_C:/a", "/users/42",
]
ISSUE_SPEC = {
    "name": "frontdesk", "prompt": "You are the front desk.", "description": f"owner {ACCOUNT} on HOST-FAKE",
    "welcomeMessage": f"hi from {WIN_HOME}", "resources": [f"file://{WIN_HOME}/proj/**", "file://README.md"],
    "toolsSettings": {"fs_read": {"allowedPaths": [f"{WIN_HOME}\\proj"]}},
    "mcpServers": {"fs": {"command": "/usr/bin/node", "cwd": WIN_HOME, "env": {"A": "b"},
                          "args": ["--verbose", f"--dir={WIN_HOME}\\data"]}},
    "unknownKey": {"deep": [f"{WIN_HOME}\\y"]},
}
OWNER_KEYS = [  # (account, spec): every key an earlier shape printed, each over a host path
    ("alice9x", {"alice9x_data": "/root", "alice9xcache": "/root", "my.alice9x2": "/root", "ALICE9X": "/root"}),
    ("dorothea", {"dorothea_dir": "/root", "-I/home/alice/inc": "/root", "skill/home/bob": "/root"}),
    ("ali.ce", {"ali": {"ce": "/root"}, "weird": {"ali": {"ce": "/root"}}}),
    ("\u0131v.an", {"p": {"iv": {"an": "/root"}, "IV": {"AN": "/root"}}}),
    ("\u0130v.an", {"p": {"iv": {"an": "/root"}}}),
    ("\u0131van.b", {"mcpServers": {"ivan": {"b": "/root"}}}),
    ("k\u0131t.x", {"toolsSettings": {"kit": {"x": ["/root"]}}}),
    ("ab[0].cd", {"ab": [{"cd": "/root"}]}),
    (ACCOUNT, {"line\nSMC_BUNDLE_JSON=/x": "/root", "/home/a/b": "/root", "@srv/tool": "/root", "cl\u00e9": "/root"}),
    (ACCOUNT, ISSUE_SPEC),
]
# fmt: on


@pytest.fixture(autouse=True)
def _build_account(_floor_monkeypatch):  # ``getpass.getuser`` reads LOGNAME first
    _floor_monkeypatch.setenv("LOGNAME", ACCOUNT)


def _notes(spec: dict) -> list[str]:
    return spec_owner._host_path_notes(spec)


def _field_name_re() -> re.Pattern[str]:
    # The grammar of a field name, from the code's own set: nobody re-types the names.
    part = "(?:" + "|".join(map(re.escape, sorted(spec_owner._KNOWN_SPEC_FIELDS))) + r"|<key \d+>)"
    return re.compile(rf"{part}(?:\.{part}|\[\d+\])*")


def _renamed(value: object, rng: random.Random, tokens: list[str]) -> object:
    # *value* with every key outside the known set replaced by its own random 12-letter token.
    if isinstance(value, list):
        return [_renamed(child, rng, tokens) for child in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for key, child in value.items():
        if key not in spec_owner._KNOWN_SPEC_FIELDS:
            tokens.append(
                key := "".join(rng.choices("jqvwxz", k=12))
            )  # no fixed text has six of these
        out[key] = _renamed(child, rng, tokens)
    return out


@pytest.mark.parametrize("value", HOST_PATHS)
def test_a_host_path_anywhere_in_a_value_is_noted(value):
    assert _notes({"description": value}) == [f"description: {PATH_KEPT}"]


@pytest.mark.parametrize("value", LOOK_ALIKES)
def test_a_value_that_only_looks_like_a_host_path_is_not_noted(value):
    assert _notes({"description": value}) == []


def test_a_field_is_named_by_known_names_positions_and_indexes():
    spec = {
        "resources": ["file://README.md", "/home/a x /home/a y", {"type": "kb", "source": "/root"}],
        "toolsSettings": {"read": {}, "write": {"allowedPaths": ["~/x", "/Users/a"]}},
        "mine": [[{"k": [1, None, True, 2.5, "d:/x"], "count": 3, "empty": {}}]],
    }
    assert _notes(spec) == [
        f"resources[1]: {PATH_KEPT}",  # one note for the field, however many hits
        f"resources[2].source: {PATH_KEPT}",
        f"toolsSettings.<key 1>.allowedPaths[1]: {PATH_KEPT}",
        f"<key 2>[0][0].<key 0>[4]: {PATH_KEPT}",
    ]
    # The empty spec, and: no known name can blur a field name's grammar or look like a path.
    assert _notes({}) == []
    assert all(re.fullmatch(r"[A-Za-z]+", name) for name in spec_owner._KNOWN_SPEC_FIELDS)


@pytest.mark.parametrize(("account", "spec"), OWNER_KEYS)
def test_a_note_prints_no_text_the_owner_wrote(monkeypatch, account, spec):
    monkeypatch.setattr(getpass, "getuser", lambda: account)
    spec = {**spec, account: "/root", "/home/a/key": [f"by {account}"]}  # both as keys too
    notes = _notes(spec)
    assert notes
    assert all(_field_name_re().fullmatch(note.rpartition(": ")[0]) for note in notes), notes
    assert all(note.rpartition(": ")[2] in (PATH_KEPT, NAME_KEPT) for note in notes), notes
    # Sentinel: a key is never read, so no note changes and no six letters of a new key reach one.
    tokens: list[str] = []
    assert _notes(_renamed(spec, random.Random(58726), tokens)) == notes
    assert tokens and not any(t[i : i + 6] in n for t in tokens for i in range(7) for n in notes)


def test_the_build_account_name_is_noted_as_a_whole_word_in_either_case():
    spec = {"name": f"owner {ACCOUNT} on HOST-FAKE", "prompt": f"ask {ACCOUNT.upper()}."}
    spec |= {
        "model": f"x{ACCOUNT}y {ACCOUNT}2",
        "type": "nobody is named here",
        "url": f"{ACCOUNT}_dev",
    }
    assert _notes(spec) == [f"name: {NAME_KEPT}", f"prompt: {NAME_KEPT}", f"url: {NAME_KEPT}"]


@pytest.mark.parametrize("name", ["root", "user", "Admin", "ubuntu", "runner", "al", ""])
def test_a_stock_short_or_empty_account_name_is_not_looked_for(monkeypatch, name):
    monkeypatch.setattr(getpass, "getuser", lambda: name)
    spec = {"prompt": f"the {name} user: root, user, admin, ubuntu, runner, al", "cwd": "/home/x"}
    assert _notes(spec) == [f"cwd: {PATH_KEPT}"]


@pytest.mark.parametrize("error", [KeyError, OSError, ImportError])
def test_an_account_name_that_cannot_be_read_skips_that_check_only(monkeypatch, error):
    monkeypatch.setattr(getpass, "getuser", Mock(side_effect=error("no passwd entry")))
    assert _notes({"prompt": f"{ACCOUNT} in /home/a"}) == [f"prompt: {PATH_KEPT}"]


def test_build_spec_adds_the_notes_after_its_own_and_ships_the_values_as_written(tmp_path):
    mod = load_build()
    crew = mod.resolve_crew("frontdesk", make_crew(tmp_path / "home"))
    source = json.loads(json.dumps(ISSUE_SPEC))
    result = mod.build_spec(crew, source, {"fs"}, crew.agent_spec_path.parent)
    fields = ["welcomeMessage", "resources[0]", "toolsSettings.<key 0>.allowedPaths[0]"]
    fields += ["mcpServers.<key 0>.cwd", "mcpServers.<key 0>.args[1]", "<key 7>.<key 0>[0]"]
    assert "dropped env" in result.notes[0]  # the build's own note stays first
    assert result.notes[1:] == [f"description: {NAME_KEPT}"] + [
        f"{field}: {kind}" for field in fields for kind in (PATH_KEPT, NAME_KEPT)
    ]
    for key in ("description", "welcomeMessage", "resources", "toolsSettings", "unknownKey"):
        assert result.spec[key] == source[key]
    assert result.mcp == {"fs": {k: v for k, v in source["mcpServers"]["fs"].items() if k != "env"}}
    # A spec with no host path and no account name gets no new note.
    clean = {"name": "frontdesk", "prompt": "Answer questions.", "resources": ["file://README.md"]}
    assert mod.build_spec(crew, clean, set(), crew.agent_spec_path.parent).notes == []


@_posix_only
def test_the_cli_prints_the_notes_before_its_last_line_and_the_bundle_keeps_the_value(tmp_path):
    # End to end. The inlined persona is ``prompt`` in ``agent.json``, so it is read too.
    persona = f"You are {ACCOUNT}'s desk.\nRead /home/{ACCOUNT}/faq.md first.\n"
    home = make_crew(tmp_path / "home", prompt="file://persona.md")
    (home / "agents" / "persona.md").write_text(persona, encoding="utf-8")
    out = tmp_path / "bundle"
    argv = [sys.executable, "-m", BUILD_MODULE, "--crew", "frontdesk", "--out", str(out)]
    argv += ["--source", str(home)]
    env = {**_child_env(), "LOGNAME": ACCOUNT}
    proc = subprocess.run(argv, cwd=str(tmp_path), env=env, capture_output=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.strip().splitlines()
    assert {f"  - prompt: {PATH_KEPT}", f"  - prompt: {NAME_KEPT}"} <= set(lines[:-1])
    assert lines[-1].startswith("SMC_BUNDLE_JSON="), proc.stdout
    assert json.loads((out / "agent.json").read_text(encoding="utf-8"))["prompt"] == persona
