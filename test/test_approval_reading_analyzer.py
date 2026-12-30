"""The approval card's reading of a shell command (``kiro_crew.approval_reading``).

Every command here is text handed to a pure function; nothing is run.
"""

from __future__ import annotations

import json
import re

import pytest

from kiro_crew.approval_reading import analyzer

_SERVER = "aws ec2 terminate-instances --instance-ids i-1"


def _shown(reading: dict) -> str:
    return "\n".join(
        "".join(seg["t"] for seg in line["segs"])
        for step in reading["steps"]
        for line in step["lines"]
    )


def _losses(reading: dict) -> dict[str, int]:
    return {entry["noun"]: entry["count"] for entry in reading["losses"]}


@pytest.mark.parametrize(
    "command",
    [
        _SERVER,
        f"sudo {_SERVER}",
        f"env FOO=1 timeout 5 {_SERVER}",
        f"bash -c '{_SERVER}'",
        f"cd x && {_SERVER}",
        f'echo "$({_SERVER})"',
        f"X=$({_SERVER})",
        f"bash <<'EOF'\n{_SERVER}\nEOF",
        'A="aws --region us-west-2"\n$A ec2 terminate-instances --instance-ids i-1',
        f"f() {{ {_SERVER}; }}; f",
        f"./aws {_SERVER[4:]}",
        f"ssh host '{_SERVER}'",
    ],
)
def test_every_wrapper_form_marks_the_delete_or_says_not_checked(command: str) -> None:
    reading = analyzer.analyze(command)

    assert reading["ok"]
    assert any(step.get("bad") for step in reading["steps"]) or reading["unchecked"]
    assert _losses(reading), command


@pytest.mark.parametrize(
    ("command", "noun", "count"),
    [
        ("aws ec2 terminate-instances --instance-ids i-1 i-2", "server", 2),
        ("aws ec2 terminate-instances --instance-ids $IDS", "server", 0),
        ("aws s3 rm s3://b/p --recursive", "files", 0),
        ("rm a b", "files", 2),
        ("rm -rf /data", "files", 0),
        ("rm *.log", "files", 0),
        ("find . -name '*.o' -delete", "files", 0),
        ("git push -f origin main", "remote_history", 0),
        ("git push origin +main", "remote_history", 0),
        ("git -C /r reset --hard origin/main", "local_changes", 0),
        ("git clean -fd", "untracked_files", 0),
        ("xargs rm < list", "files", 0),
        ("python3 - <<'EOF'\nimport shutil\nshutil.rmtree('d')\nEOF", "files", 0),
    ],
)
def test_irreversible_steps_are_named_with_their_count(command: str, noun: str, count: int) -> None:
    assert _losses(analyzer.analyze(command)) == {noun: count}


@pytest.mark.parametrize(
    ("command", "said"),
    [
        ("find . -name '*.log' | xargs rm", True),
        ("find . -print0 2>/dev/null | xargs -0 tar -czf a.tgz", True),
        ("find . | sudo xargs rm", True),
        ("cat list | xargs rm", False),
        ("xargs rm < list", False),
        ("find . | xargs rm < list", False),
        ("find . | xargs -a list rm", False),
        ("find . -printf '%f' | xargs rm", False),
        ("find . -exec cat {} + | xargs rm", False),
        ("find . $MORE | xargs rm", False),
        ("find . 2>&1 | xargs rm", False),
        ("find . | sort | xargs rm", False),
        ("find . ; xargs rm", False),
        ("./find . | xargs rm", False),
        ("find() { echo /etc; }; find . | xargs rm", False),
    ],
)
def test_xargs_names_find_only_when_find_feeds_it(command: str, said: bool) -> None:
    reading = analyzer.analyze(command)

    text = json.dumps(reading)
    assert ("d.pack_found" in text or "s.delete_found_above" in text) is said, command


@pytest.mark.parametrize(
    "command",
    [
        "echo 'rm -rf /'",
        "grep -n 'terminate-instances' notes.txt",
        "git commit -m 'aws ec2 terminate-instances'",
        "cat > notes.txt <<'EOF'\nrm -rf /\nEOF",
        "git push origin branch",
        "ls -la",
    ],
)
def test_a_command_that_only_mentions_a_delete_reports_none(command: str) -> None:
    reading = analyzer.analyze(command)

    assert reading["ok"]
    assert reading["losses"] == []


def test_comments_are_left_out_of_visual_and_kept_in_raw() -> None:
    command = (
        "# safe to run\nls -la # really\ncat > x.sh <<'EOF'\n# harmless\nrm old\nEOF\necho '# kept'"
    )

    reading = analyzer.analyze(command)

    shown = _shown(reading)
    assert "safe to run" not in shown and "really" not in shown and "harmless" not in shown
    assert "echo '# kept'" in shown and "rm old" in shown
    assert reading["raw"] == command


def test_nothing_but_comments_and_blank_lines_is_dropped() -> None:
    command = "cd a && ls | head -3; for f in *; do echo $f; done\nX=1 make\n\n(cd b; pwd) > out"

    shown = _shown(analyzer.analyze(command))

    assert "".join(shown.split()) == "".join(command.split())


@pytest.mark.parametrize(
    ("command", "key"),
    [
        ("frobnicate --all", "u.unknown"),
        ("./grep x", "u.local_program"),
        ("PATH=/tmp:$PATH grep x", "u.path_changed"),
        ("source env.sh && grep x y", "u.source"),
        ("$TOOL delete", "u.dynamic"),
        ("python3 missing.py", "u.script_folder"),
        ("make deploy", "u.project_code"),
    ],
)
def test_what_was_not_understood_is_said(command: str, key: str) -> None:
    reading = analyzer.analyze(command)

    keys = {
        message["k"]
        for step in reading["steps"]
        for message in (step["title"], *step.get("notes", []))
    }
    assert key in keys
    assert reading["unchecked"]


def test_a_local_program_of_the_same_name_gets_no_description() -> None:
    reading = analyzer.analyze("grep x y", locate=lambda name: f"/home/u/bin/{name}")

    assert reading["steps"][0]["title"]["k"] == "u.local_program"
    assert not any(
        seg.get("k", "").startswith("p.") for seg in reading["steps"][0]["lines"][0]["segs"]
    )


def test_a_script_is_named_for_reading_and_its_calls_are_listed() -> None:
    command = "cd /w && python3 job.py"
    assert analyzer.files_run(command) == ["/w/job.py"]

    source = "import shutil  # tidy\nshutil.rmtree('/data')\nprint('x')\n"
    reading = analyzer.analyze(command, {"/w/job.py": analyzer.Script(source)})

    step = reading["steps"][1]
    assert step["bad"]
    assert [block["title"]["k"] for block in step["scripts"][0]["blocks"]] == [
        "c.import",
        "c.delete_path",
        "c.print",
    ]
    assert "tidy" not in json.dumps(step["scripts"])
    assert _losses(reading) == {"files": 0}


def test_a_script_that_was_not_read_says_why() -> None:
    reading = analyzer.analyze("bash /w/run.sh", {"/w/run.sh": analyzer.Script(None, "protected")})

    assert reading["steps"][0]["scripts"] == [{"name": "/w/run.sh", "reason": "protected"}]
    assert reading["unchecked"]


@pytest.mark.parametrize(
    "command", ["", "# only a comment", "x " * 20_000], ids=["empty", "comment", "oversize"]
)
def test_what_cannot_be_broken_into_steps_is_shown_raw(command: str) -> None:
    assert analyzer.analyze(command) == {"v": 1, "ok": False, "raw": command}


def _lines(command: str) -> list[tuple[str, dict[str, str]]]:
    return [
        (message["k"], message.get("a", {}))
        for step in analyzer.analyze(command)["steps"]
        for message in (step["title"], *step.get("notes", []))
    ]


@pytest.mark.parametrize(
    "command, key, args",
    [
        ("mkdir -p b && cp n.txt b/", "d.copy_into_replace", {"path": "n.txt", "to": "b"}),
        ("cp -n a b", "d.copy_to", {"path": "a", "to": "b"}),
        ("mv a b", "d.move_to_replace", {"path": "a", "to": "b"}),
        ("cp a b c d e/", "d.copy_into_replace", {"path": "\x01many 4", "to": "e"}),
        (
            "find /t -name '*.log' -delete",
            "s.delete_found_deep",
            {"what": "\x01ext .log", "path": "/t"},
        ),
        ("find /t -maxdepth 1 -delete", "s.delete_found", {"what": "\x01files", "path": "/t"}),
        ("find /t -mtime +7 -delete", "s.delete_found_search", {"what": "\x01files", "path": "/t"}),
        ('rm -rf "$D"/*', "s.delete_inside", {"path": '"$D"'}),
        ("aws s3 rm s3://b/t --recursive", "s.delete.files_tree", {"path": "s3://b/t"}),
        ("aws s3 cp r.csv s3://b/r/", "d.cloud_upload", {"path": "r.csv", "to": "s3://b/r/"}),
        ("echo 'x $Y' >> f", "s.append_some_text", {"path": "f"}),
        (
            "curl -d @s.json https://e.example/u",
            "d.send_file",
            {"path": "s.json", "to": "https://e.example/u"},
        ),
    ],
)
def test_a_line_names_what_is_acted_on(command: str, key: str, args: dict[str, str]) -> None:
    lines = _lines(command)

    assert (key, args) in lines or (key, {k: v.strip('"') for k, v in args.items()}) in lines, lines


def test_text_cannot_pose_as_a_worded_name() -> None:
    assert analyzer.analyze("rm '\x01here'")["ok"] is False


_SIGNS = [
    'quiet() { "$@" >/dev/null 2>&1; }\nquiet ls a',
    'f() { echo "$1" "$#" "$@"; }',
    'echo "$?" "$!" "$$" "$0" "$HOME" "${x:-y}" "${#x}" "$(date)" `date` $((1 + 2))',
    "a && b || c | d |& e ; f & g",
    "a > o >> p < i 2> e &> all 2>&1 >&2",
    "cat <<EOF\nx\nEOF",
    "grep x <<< y",
    "ls *.log file?.txt [ab].c {1,2} ~/x",
    "[ -f x ] && ! test -d y",
]


@pytest.mark.parametrize("command", _SIGNS)
def test_every_sign_has_a_meaning(command: str) -> None:
    reading = analyzer.analyze(command)
    bare = [
        segment["t"]
        for step in reading["steps"]
        for segments in [[s for line in step["lines"] for s in line["segs"]]]
        for i, segment in enumerate(segments)
        if "k" not in segment and "p" not in segment and segment.get("c") != "cm"
        # Grouping marks and quotes stay plain, as does text inside quotes.
        and segment.get("c") != "st"
        # A ";" that only closes a group is a grouping mark.
        and not "".join(s["t"] for s in segments[i + 1 :]).lstrip().startswith("}")
        and re.search(r"[$&|<>*?~!\[]|;", re.sub(r"'[^']*'|\\.", "", segment["t"]))
    ]

    assert reading["ok"] and not bare, bare
