"""Which words of a command the card may preview, and that the code is quoted exactly."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew.acp.types import AcpEvent
from kiro_crew.approval_reading import gateway
from kiro_crew.approval_reading.analyzer import Script, analyze

# Words inside the commands being read.
TMP = "/tmp"

#: No path is marked on Windows: which shell runs the command is not known.
posix_only = pytest.mark.skipif(os.name == "nt", reason="no previews on Windows")


def _segs(reading):
    return [s for step in reading["steps"] for line in step["lines"] for s in line["segs"]]


def _marked(command: str, cwd: str) -> list[str]:
    return [s["p"] for s in _segs(gateway.build(command, cwd)) if "p" in s]


@pytest.fixture
def work(tmp_path, monkeypatch):
    (tmp_path / "old-logs").mkdir()
    (tmp_path / "notes.txt").write_text("a\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    return str(tmp_path)


@posix_only
@pytest.mark.parametrize(
    "command",
    [
        "cd {w} && cat notes.txt",
        "cd {w} && ls -la && cat notes.txt",
        "cd {w} &&\ncat notes.txt",
        "cat {w}/notes.txt",
        "cat ~/notes.txt",
        'cat "$HOME/notes.txt"',
        "cd {w} && head -n 5 notes.txt",
    ],
)
def test_marked_when_the_folder_is_certain(work, command):
    marked = _marked(command.replace("{w}", work), "/nowhere")
    assert os.path.join(work, "notes.txt") in marked


@posix_only
@pytest.mark.parametrize(
    "command",
    [
        # The shell may have kept a folder from an earlier call.
        "cat notes.txt",
        "rm ./notes.txt",
        # ``cd`` may fail, and the next command runs anyway.
        "cd {w} ; cat notes.txt",
        "cd {w}\ncat notes.txt",
        "cd {w} || cat notes.txt",
        "cd {w} && ls; cat notes.txt",
        # A variable or a subshell on the way.
        "cd {w} && echo $X && cat notes.txt",
        "cd {w} && (cd sub) && cat notes.txt",
        "cd {w} && echo `pwd` && cat notes.txt",
        "cd {w} && source ./env.sh && cat notes.txt",
        "cd {w} && eval 'cd /srv' && cat notes.txt",
        "cd {w} && CDPATH=/srv cd sub && cat notes.txt",
        "true && cd {w} && cat notes.txt",
        "cd $DIR && cat notes.txt",
        # Quoted, a tilde is a plain character; a changed HOME is another folder.
        'rm ~"/notes.txt"',
        "rm ~\\/notes.txt",
        "rm '~/notes.txt'",
        "export HOME=/srv && rm ~/notes.txt",
        'HOME=/srv; rm "$HOME/notes.txt"',
        "unset HOME; rm ~/notes.txt",
        # Not a plain file operand.
        "cd {w} && rm *.log",
        "cd {w} && rm $TARGET",
        'cd {w} && rm "$TARGET"',
        "cd {w} && rm old-{a,b}",
        "cd {w} && rm ../notes.txt",
        "cd {w} && ssh host rm notes.txt",
        "cd {w} && find . -name notes.txt",
        "cd {w} && head --bytes 3 notes.txt",
        "cd {w} && xargs rm notes.txt",
    ],
)
def test_no_mark_when_the_file_is_not_certain(work, command):
    marked = _marked(command.replace("{w}", work), work)
    assert [p for p in marked if p != work] == []


@posix_only
def test_every_path_after_a_certain_cd(work):
    command = f"cd {work} && rm -rf old-logs && cat notes.txt"
    assert _marked(command, "/nowhere") == [
        work,
        os.path.join(work, "old-logs"),
        os.path.join(work, "notes.txt"),
    ]


@posix_only
def test_write_target_is_marked_as_current_content(work):
    reading = gateway.build(f"cd {work} && echo hi > notes.txt", work)
    assert [s.get("w") for s in _segs(reading) if s.get("p", "").endswith("notes.txt")] == [True]


@posix_only
def test_link_is_not_previewed(work):
    link = os.path.join(work, "link")
    os.symlink(os.path.join(work, "notes.txt"), link)
    assert _marked(f"rm {link}", work) == []


@posix_only
def test_no_marks_on_another_machine_or_in_a_teammate_copy(work):
    command = f"cat {work}/notes.txt"
    assert _marked(command, gateway.REMOTE_CWD) == []
    assert not [s for s in _segs(gateway.build(command, work)["shared"]) if "p" in s]


@pytest.mark.parametrize(
    "command",
    [
        "cd /tmp/demo && ls -la && cp notes.txt build/ && git status --short",
        "echo 'cleaning the   build output' && python3 --version && echo ready > build/status",
        "cat a.txt | grep x | wc -l; echo done",
    ],
)
def test_the_code_is_the_command(command):
    lines = [line for step in analyze(command)["steps"] for line in step["lines"]]
    shown = ["".join(s["t"] for s in line["segs"]) for line in lines]
    assert " ".join(shown) == command


@pytest.mark.parametrize(
    "command",
    [
        'echo "a   \nb"',
        'echo "x; rm -rf y"',
        'echo x"; rm -rf ~; "y',
        "cat > a.py <<'E'\nif 1:\n    pass\n\n    pass  \nE",
        "echo 'a\n\nb'",
    ],
)
def test_quoted_and_here_document_text_is_exact(command):
    reading = analyze(command)
    shown = [
        "".join(s["t"] for s in line["segs"]) for step in reading["steps"] for line in step["lines"]
    ]
    assert "\n".join(shown) == command
    assert ";" not in [s["t"] for s in _segs(reading) if s.get("c") == "op"]


@posix_only
@pytest.mark.parametrize(
    "command",
    [
        "cd '~' && cat notes.txt",
        'cd "~/a" && cat notes.txt',
        "cd \\~ && cat notes.txt",
        "cd {w}* && cat notes.txt",
        "cd {w} && builtin cd /srv && cat notes.txt",
        "cd {w} && command cd /srv && cat notes.txt",
        "cd {w} && trap 'cd /srv' DEBUG && cat notes.txt",
        "cd {w} && time cd /srv && cat notes.txt",
        "cd {w} && c\\d /srv && cat notes.txt",
    ],
)
def test_no_mark_after_a_command_that_may_move(work, command):
    marked = _marked(command.replace("{w}", work), work)
    assert not [p for p in marked if p.endswith("notes.txt")]


@pytest.mark.parametrize(
    "command",
    [
        "bash run.sh",
        "cd /tmp/demo; bash run.sh",
        "cd sub && bash run.sh",
        "cd '~' && bash run.sh",
        "cd /tmp/w /tmp/s && bash run.sh",
        "cd /tmp/demo && builtin cd /srv && bash run.sh",
    ],
)
def test_no_script_is_read_from_an_uncertain_folder(command):
    reading = analyze(command)
    assert reading["steps"][-1]["scripts"][0].get("reason")
    assert gateway.files_run(command) == []


@pytest.mark.parametrize("command", ["bash /tmp/demo/run.sh", "cd /tmp/demo && bash run.sh"])
def test_a_script_is_read_from_a_certain_folder(command):
    assert gateway.files_run(command) == [f"{TMP}/demo/run.sh"]


@posix_only
def test_a_folder_named_by_the_request_is_the_base(work):
    (Path(work) / "run.sh").write_text("rm -rf /tmp/demo/build\n")
    reading = gateway.build("bash run.sh && cat notes.txt", "/nowhere", work)

    assert f"{TMP}/demo/build" in str(reading["steps"][0]["scripts"][0]["blocks"])
    assert os.path.join(work, "notes.txt") in [s.get("p") for s in _segs(reading)]
    shared = reading["shared"]["steps"][0]
    assert "blocks" not in str(shared["scripts"])
    assert [w["a"]["path"] for w in shared["warnings"]] == [f"{TMP}/demo/build"]


@pytest.mark.parametrize(
    "command", ["cd sub; cat notes.txt", "source e.sh && cat notes.txt", "rm '~/notes.txt'"]
)
def test_the_named_folder_is_dropped_when_the_command_may_leave_it(command):
    assert not [s for s in _segs(analyze(command, folder="/w")) if "p" in s]


def test_a_script_marks_its_absolute_paths_only():
    script = {"/w/run.sh": Script("rm a\nrm /b\nssh host rm /c\n")}
    blocks = analyze("bash /w/run.sh", script)["steps"][0]["scripts"][0]["blocks"]
    marked = [s["p"] for b in blocks for line in b["lines"] for s in line["segs"] if "p" in s]
    assert marked == ["/b"]


@pytest.mark.parametrize(
    ("named", "raw", "base"),
    [
        (True, {"command": "ls", "cwd": "/w"}, "/w"),
        (True, {"command": "ls", "working_dir": "/w"}, ""),
        (True, {"command": "ls", "working_dir": "/w", "cwd": "/c"}, "/c"),
        (True, {"command": "ls", "cwd": "w"}, ""),
        (False, {"command": "ls", "cwd": "/w"}, ""),
    ],
)
def test_only_a_harness_that_names_the_folder_is_believed(named, raw, base):
    event = AcpEvent(
        kind="permission_request",
        is_shell=True,
        raw_tool_params=raw,
        shell_names_folder=named,
        session_cwd="/s",
    )
    assert gateway.reading_args(event)["shell_run_cwd"] == base
