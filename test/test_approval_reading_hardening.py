"""Cases where a card's reading must warn, or give up, rather than look harmless.

Every command here is text handed to a pure function or a file reader; nothing is run.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew.approval_reading import analyzer, gateway


def _nouns(reading: dict) -> list[str]:
    return [entry["noun"] for entry in reading["losses"]]


@pytest.mark.parametrize("command", ["echo a\\ #b; rm -rf x", "echo a\\ #b\nrm -rf x"])
def test_text_the_shell_reader_did_not_account_for_is_shown_raw(command: str) -> None:
    reading = analyzer.analyze(command)

    assert reading["ok"] is False
    assert reading["raw"] == command


@pytest.mark.parametrize(
    "command",
    [
        "echo $(date) `pwd` 2>&1 >>log",
        "ls \\\n -l",
        "if [ -f a ]; then\n  cat a\nfi",
        "ls # a note",
    ],
)
def test_ordinary_shell_is_still_broken_into_steps(command: str) -> None:
    assert analyzer.analyze(command)["ok"]


@pytest.mark.parametrize(
    "command",
    ["cp new.sh task.sh && bash task.sh", "./build.sh && bash task.sh"],
)
def test_a_script_that_may_have_been_rewritten_is_not_shown(command: str) -> None:
    reading = analyzer.analyze(command, {"task.sh": analyzer.Script("echo old\n")})

    assert reading["unchecked"]
    assert "echo old" not in str(reading["steps"])


def test_words_after_the_script_are_not_the_shells_flags() -> None:
    files = {"task.sh": analyzer.Script("rm a\n")}

    assert _nouns(analyzer.analyze("bash task.sh -c 'echo x'", files)) == ["files"]


@pytest.mark.parametrize("command", ["bash -n task.sh", "sh -o noexec task.sh"])
def test_a_syntax_check_runs_nothing(command: str) -> None:
    reading = analyzer.analyze(command, {"task.sh": analyzer.Script("rm a\n")})

    assert reading["unchecked"]
    assert not reading["losses"]


@pytest.mark.parametrize(
    "code",
    [
        'p="a"\nimport os\np=input()\nos.remove(p)',
        'import os\np="a"\nfor p in q:\n    os.remove(p)',
    ],
)
def test_a_reassigned_name_is_not_read_as_its_first_value(code: str) -> None:
    reading = analyzer.analyze(f"python3 -c '{code}'")

    assert "'path': 'a'" not in str(reading["steps"])


def test_path_open_takes_the_mode_first() -> None:
    reading = analyzer.analyze("""python3 -c 'from pathlib import Path\nPath("a").open("w")'""")

    assert "c.write_path" in str(reading["steps"])


@pytest.mark.parametrize(
    "code",
    ["import os\nos.rename(a, b)", "p.replace(q)", "launch()", "open(a, m)"],
)
def test_an_unrecognised_python_call_is_not_checked(code: str) -> None:
    assert analyzer.analyze(f"python3 -c '{code}'")["unchecked"]


@pytest.mark.parametrize(
    ("command", "nouns"),
    [
        ("find . -name rm", []),
        ("find . -exec rm {} \\;", ["files"]),
        ("find . -name x -delete", ["files"]),
        ("git push -n --force", []),
        ("git clean -nfd", []),
        ("git checkout a/b.txt", ["local_changes"]),
        ("git checkout main", []),
        ("X=./grep; $X foo", []),
    ],
)
def test_losses_follow_what_would_really_happen(command: str, nouns: list[str]) -> None:
    assert _nouns(analyzer.analyze(command)) == nouns


@pytest.mark.parametrize(
    "command",
    ["find . -exec python3 x.py {} \\;", "git checkout main", "X=./grep; $X foo"],
)
def test_what_is_not_followed_is_not_checked(command: str) -> None:
    assert analyzer.analyze(command)["unchecked"]


def test_an_exported_value_replaces_the_earlier_one() -> None:
    reading = analyzer.analyze("dest=old; export dest=new; rm $dest")

    assert "'path': 'new'" in str(reading["steps"])


@pytest.mark.parametrize("path", ["//host/share/x.sh", "\\\\host\\share\\x.sh"])
def test_a_network_share_is_refused_without_touching_it(path, monkeypatch) -> None:
    def fail(*args, **kwargs):
        raise AssertionError("probed")

    monkeypatch.setattr(gateway.os.path, "realpath", fail)

    assert gateway.read_script(path, "/tmp").reason == "not_regular"


def test_a_remote_folders_script_is_not_read_from_this_host(tmp_path) -> None:
    script = tmp_path / "x.sh"
    script.write_text("echo local\n")

    assert gateway.read_script(str(script), gateway.REMOTE_CWD).text is None


def test_a_remote_workspace_command_carries_no_local_folder() -> None:
    event = SimpleNamespace(
        is_shell=True,
        shell_command="./x.sh",
        tool_input="",
        session_cwd="/tmp",
        remote_workspace_server="box",
    )

    assert gateway.reading_args(event)["shell_cwd"] == gateway.REMOTE_CWD


def test_an_oversize_command_is_not_kept(monkeypatch) -> None:
    monkeypatch.setattr(gateway, "_kept", type(gateway._kept)())

    assert asyncio.run(gateway.keep_reading("x" * (analyzer.MAX_COMMAND + 1))) == ""
    assert not gateway._kept
