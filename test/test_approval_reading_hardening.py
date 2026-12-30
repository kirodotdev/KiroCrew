"""Cases where a card's reading must warn, or give up, rather than look harmless.

Every command here is text handed to a pure function or a file reader; nothing is run.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.approval_reading import analyzer, gateway


def _nouns(reading: dict) -> list[str]:
    return [entry["noun"] for entry in reading["losses"]]


def _lines(reading: dict) -> list[str]:
    return [
        "".join(seg["t"] for seg in line["segs"])
        for step in reading["steps"]
        for line in step["lines"]
    ]


def test_a_step_after_an_operator_starts_flush() -> None:
    command = "cd a && rm -rf b; ls -l || echo no"
    reading = analyzer.analyze(command)

    assert not [text for text in _lines(reading) if text[:1].isspace()]
    assert "".join(reading["raw"].split()) == "".join(command.split())


def test_indentation_on_its_own_line_is_kept() -> None:
    lines = _lines(analyzer.analyze("if [ -f a ]; then\n  cat a\nfi"))

    assert "  cat a" in lines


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
    ["cp new.sh /w/task.sh && bash /w/task.sh", "./build.sh && bash /w/task.sh"],
)
def test_a_script_that_may_have_been_rewritten_is_not_shown(command: str) -> None:
    reading = analyzer.analyze(command, {"/w/task.sh": analyzer.Script("echo old\n")})

    assert reading["unchecked"]
    assert "echo old" not in str(reading["steps"])


def test_words_after_the_script_are_not_the_shells_flags() -> None:
    files = {"/w/task.sh": analyzer.Script("rm a\n")}

    assert _nouns(analyzer.analyze("bash /w/task.sh -c 'echo x'", files)) == ["files"]


@pytest.mark.parametrize("command", ["bash -n /w/task.sh", "sh -o noexec /w/task.sh"])
def test_a_syntax_check_runs_nothing(command: str) -> None:
    reading = analyzer.analyze(command, {"/w/task.sh": analyzer.Script("rm a\n")})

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


def test_an_exported_value_does_not_leave_the_earlier_one() -> None:
    reading = analyzer.analyze("dest=old; export dest=new; rm $dest")

    assert "'path': 'old'" not in str(reading["steps"])


def test_a_network_share_is_refused_without_touching_it(tmp_path, monkeypatch) -> None:
    def fail(*args, **kwargs):
        raise AssertionError("probed")

    monkeypatch.setattr(gateway.os.path, "realpath", fail)

    assert gateway.read_script("//host/share/x.sh", str(tmp_path)).reason == "not_regular"


def test_a_remote_folders_script_is_not_read_from_this_host(tmp_path) -> None:
    script = tmp_path / "x.sh"
    script.write_bytes(b"echo local\n")

    assert gateway.read_script(str(script), gateway.REMOTE_CWD).text is None


def test_a_remote_workspace_command_carries_no_local_folder() -> None:
    event = SimpleNamespace(
        is_shell=True,
        shell_command="./x.sh",
        tool_input="",
        session_cwd="work",
        remote_workspace_server="box",
    )

    assert gateway.reading_args(event)["shell_cwd"] == gateway.REMOTE_CWD


def test_an_oversize_command_is_not_kept(monkeypatch) -> None:
    monkeypatch.setattr(gateway, "_kept", type(gateway._kept)())

    assert gateway.keep_reading("x" * (analyzer.MAX_COMMAND + 1)) == ""
    assert not gateway._kept


@pytest.mark.parametrize(
    "command",
    [
        "uniq new.sh /w/task.sh; bash /w/task.sh",
        "find . -name new.sh -fprint /w/task.sh; bash /w/task.sh",
        "cat new > $PWD/task.sh; bash /w/task.sh",
        "git diff --output=/w/task.sh; bash /w/task.sh",
        "cat evil.sh | bash -s /w/task.sh",
        "bash --rcfile settings.sh /w/task.sh",
        "bash +o noexec /w/task.sh",
    ],
)
def test_no_old_or_wrong_script_is_shown_as_what_runs(command: str) -> None:
    reading = analyzer.analyze(command, {"/w/task.sh": analyzer.Script("echo old\n")})

    assert reading["unchecked"]
    assert "echo old" not in str(reading["steps"])


@pytest.mark.parametrize(
    "code",
    [
        'import os\nos.replace("a", "b")',
        "import os\nos.write(1, x)",
        'import io as i\ni.open("log", "w")',
    ],
)
def test_a_method_of_an_imported_module_is_not_taken_for_a_harmless_one(code: str) -> None:
    assert analyzer.analyze(f"python3 -c '{code}'")["unchecked"]


def test_a_functions_target_is_not_resolved_where_it_is_defined() -> None:
    code = 'import os\np="draft"\ndef f():\n    os.unlink(p)\np="other"\nf()'

    reading = analyzer.analyze(f"python3 -c '{code}'")

    assert "draft" not in str([step.get("title") for step in reading["steps"]])
    assert reading["losses"]


@pytest.mark.parametrize("command", ["git clean -fd -evenv", "git clean -f -- -n"])
def test_a_clean_that_deletes_is_not_taken_for_a_dry_run(command: str) -> None:
    assert _nouns(analyzer.analyze(command)) == ["untracked_files"]


@pytest.mark.parametrize(
    "command",
    [
        "dest=report; export dest+=.bak; rm $dest",
        "dest=draft; bash -c 'export dest=preview'; rm $dest",
    ],
)
def test_a_target_the_reader_cannot_follow_is_not_misnamed(command: str) -> None:
    reading = analyzer.analyze(command)

    assert "'path': 'report'" not in str(reading["steps"])
    assert "'path': 'preview'" not in str(reading["steps"])
    assert reading["losses"]


def test_a_shell_script_with_a_carriage_return_is_not_shown(tmp_path) -> None:
    script = tmp_path / "r.sh"
    script.write_bytes(b"echo x\r#; rmdir victim\n")

    assert gateway.read_script(str(script), "").text is None


def test_a_teammates_copy_holds_nothing_read_from_this_host(tmp_path) -> None:
    (tmp_path / "task.sh").write_bytes(b"echo host-only-text\n")

    reading = gateway.build(f"bash {tmp_path.as_posix()}/task.sh", str(tmp_path))

    assert "host-only-text" in str(reading["steps"])
    assert "host-only-text" not in str(reading["shared"])
    assert reading["shared"]["unchecked"]


@pytest.mark.parametrize(
    "command",
    [
        "dest=report; dest+=.bak; rm $dest",
        "dest=report; read dest; rm $dest",
        "dest=report; ((dest++)); rm $dest",
        "false && dest=report; rm $dest",
        "dest=report; bash -c 'rm $dest'",
    ],
)
def test_a_variable_with_more_than_one_possible_value_is_not_substituted(command: str) -> None:
    assert "'path': 'report'" not in str(analyzer.analyze(command)["steps"])


@pytest.mark.parametrize("name", ["PATH", "BASH_ENV"])
def test_an_appended_export_still_changes_what_runs(name: str) -> None:
    reading = analyzer.analyze(f"export {name}+=evil.sh; bash task.sh")

    assert reading["unchecked"]


@pytest.mark.parametrize(
    "code",
    [
        'p="draft"\nif 1:\n    def f():\n        os.unlink(p)\np="other"\nf()',
        'p="draft"\nf=lambda: os.unlink(p)\np="other"\nf()',
        'p="draft"\nglobals()["p"]="other"\nos.unlink(p)',
    ],
)
def test_a_python_name_that_may_change_is_not_substituted(code: str) -> None:
    reading = analyzer.analyze(f"python3 -c 'import os\n{code}'")

    assert "draft" not in str([step.get("title") for step in reading["steps"]])


@pytest.mark.parametrize(
    "command", ["git clean -fd -e -n", "git push --force -o -n", "git clean -fde -n"]
)
def test_an_option_value_is_not_taken_for_a_dry_run(command: str) -> None:
    assert analyzer.analyze(command)["losses"]


def test_a_linked_script_is_refused_before_it_is_followed(tmp_path, monkeypatch) -> None:
    link = tmp_path / "l.sh"
    link.symlink_to(tmp_path / "gone.sh")

    def fail(*args, **kwargs):
        raise AssertionError("followed")

    monkeypatch.setattr(gateway.os.path, "realpath", fail)

    assert gateway.read_script(str(link), "").reason == "not_regular"


@pytest.mark.parametrize(
    "command",
    [
        "if true; then rm -rf build; fi",
        "for f in a b; do rm -rf build; done",
        "{ rm -rf build; }",
        "! rm -rf build",
        "rm -rf build; echo `date` `whoami`",
    ],
)
def test_a_delete_behind_a_keyword_is_still_a_loss(command: str) -> None:
    assert analyzer.analyze(command)["losses"]


def _shows(reading: dict, path: str) -> bool:
    return f"'path': '{path}'" in str(reading.get("steps"))


@pytest.mark.parametrize(
    "command",
    [
        "dest=report`date`; rm -rf $dest",
        "dest=report; export $(cat .env); rm -rf $dest",
        "dest=report; printf -v 'de''st' other; rm $dest",
        "dest=report | true; rm -rf $dest",
        "dest=report & rm -rf $dest",
        "bash -c \"dest='report'; rm -rf $dest\"",
        "dest=report; rm \\$dest",
        "dest=report; rm $dest{}",
        "rm -rf report`date`",
    ],
)
def test_only_a_certain_value_is_written_into_a_target(command: str) -> None:
    assert not _shows(analyzer.analyze(command), "report")


@pytest.mark.parametrize(
    "command",
    [
        "cd /w && (cd sub && ls); bash x.sh",
        "cd /w && test -f go && cd sub; bash x.sh",
        "cd /w && pushd sub; bash x.sh",
        "bash /w/link/../x.sh",
        "bash <<'A' <<'B'\necho hi\nA\nrm -rf work\nB",
        "cat evil > /w/x.sh <<'EOF'\necho hi\nEOF\nbash /w/x.sh",
    ],
)
def test_a_script_that_may_not_be_what_runs_is_not_shown(command: str) -> None:
    reading = analyzer.analyze(command, {"/w/x.sh": analyzer.Script("echo old\n")})

    assert reading.get("unchecked", True)
    assert "echo old" not in str(reading.get("steps"))


@pytest.mark.parametrize(
    "command",
    [
        "git push -d origin main",
        "git push --prune origin",
        "git switch --discard-changes main",
        "git branch --delete --force x",
    ],
)
def test_every_spelling_of_a_git_delete_is_a_loss(command: str) -> None:
    assert analyzer.analyze(command)["losses"]


@pytest.mark.parametrize(
    "command",
    ["rsync -a --delete src/ dst/", "awk 'BEGIN{system(\"rm -rf build\")}'"],
)
def test_a_program_that_can_delete_is_not_checked(command: str) -> None:
    assert analyzer.analyze(command)["unchecked"]


@pytest.mark.parametrize(
    "code",
    [
        'shutil.rmtree(Path("draft", "tmp"))',
        'p="draft"\nsys.modules[__name__].p="x"\nos.unlink(p)',
    ],
)
def test_a_partial_python_path_is_not_shown(code: str) -> None:
    reading = analyzer.analyze(f"python3 -c 'import os, shutil, sys\n{code}'")

    assert not _shows(reading, "draft")


@pytest.mark.parametrize(
    "command",
    [
        "PWD=build; cd /home/u/project; rm -rf $PWD",
        "_=report; true /home/u/work; rm -rf $_",
        "IFS=e; dest=report; rm -rf $dest",
        "BASH_REMATCH=safe; [[ /data =~ /data ]]; rm -rf $BASH_REMATCH",
        "GROUPS=build; rm -rf $GROUPS",
        "status=build; rm -rf $status",
        "argv=build; set -- /home/u/project; rm -rf $argv",
        "dirstack=build; pushd /tmp; rm -rf $dirstack",
        "path=build; PATH=/x:/y; rm -rf $path",
    ],
)
def test_a_value_the_shell_changes_is_not_named(command: str) -> None:
    title = analyzer.analyze(command)["steps"][-1]["title"]
    assert title["a"]["path"].startswith("$")


@pytest.mark.parametrize(
    "command",
    [
        "cat > x.sh <<A <<B\necho safe\nA\nrm -rf /data\nB\nbash x.sh",
        "cat <<A > x.sh < other\necho safe\nA\nbash x.sh",
        "cat > x.sh 3<<A\necho safe\nA\nbash x.sh",
        "cat <<A > x.sh > y.sh\necho safe\nA\nbash x.sh",
        "cat <<A > x.sh >&2\necho safe\nA\nbash x.sh",
    ],
)
def test_a_written_script_with_a_second_input_is_not_previewed(command: str) -> None:
    last = analyzer.analyze(command)["steps"][-1]
    assert last["title"]["k"] == "s.run_script"
    assert [n["k"] for n in last["notes"] if n.get("tone") == "warn"] == [
        "u.script_written_unknown"
    ]


def test_going_back_a_folder_previews_no_script() -> None:
    assert analyzer.files_run("cd -; bash clean.sh") == []


@pytest.mark.parametrize(
    "command", ["git branch -qD old", "git branch -Dq old", "git branch -vD old"]
)
def test_bundled_flags_still_delete_a_branch(command: str) -> None:
    assert [loss["noun"] for loss in analyzer.analyze(command)["losses"]] == ["branch"]


def test_an_attribute_store_leaves_no_constant() -> None:
    code = 'import os, __main__\np="draft"\n__main__.p="other"\nos.unlink(p)'
    assert "'path': 'draft'" not in str(analyzer.analyze(f"python3 -c '{code}'"))


@pytest.mark.parametrize(
    "store",
    [
        '__main__.__setattr__("p", "other")',
        'getattr(__builtins__, "x")(__main__, "p", "other")',
        'import sys; sys._getframe().f_globals["p"] = "other"',
        'f.__globals__["p"] = "other"',
    ],
)
def test_a_store_by_call_leaves_no_constant(store: str) -> None:
    code = f'import os, __main__\np="draft"\n{store}\nos.unlink(p)'
    assert "'path': 'draft'" not in str(analyzer.analyze(f"python3 - <<'E'\n{code}\nE"))


def test_a_value_glued_to_a_flag_is_not_a_delete() -> None:
    assert analyzer.analyze("git branch -uorigin/Dev topic")["losses"] == []


@pytest.mark.parametrize(
    "command",
    [
        "cat <<'E' >x.sh\necho hi\nE\nbash x.sh",
        "cat >x.sh <<'E'\necho hi\nE\nbash x.sh",
        "cat <<E 1>x.sh\necho hi\nE\nbash x.sh",
    ],
)
def test_a_written_script_is_previewed_without_a_space_before_its_name(command: str) -> None:
    assert analyzer.analyze(command)["steps"][-1]["title"]["k"] == "s.run_script"


def test_a_quoted_name_typed_against_the_redirect_is_not_previewed() -> None:
    reading = analyzer.analyze(
        "cat <<'E' >'x.sh'\necho hi\nE\nbash x.sh", {"x.sh": analyzer.Script("echo old")}
    )
    assert "echo old" not in str(reading["steps"])


@pytest.mark.parametrize(
    ("command", "written"),
    [("d=build; rm -r $d", "$d"), ('d=build; rm "${d}/x"', '"${d}/x"')],
)
def test_a_substituted_delete_target_shows_as_written(command: str, written: str) -> None:
    reading = analyzer.analyze(command)
    assert reading["steps"][-1]["title"]["a"]["path"] == written


def test_a_python_name_is_not_resolved_to_a_delete_target() -> None:
    reading = analyzer.analyze("python3 -c 'import os; p = \"x\"; os.remove(p)'")
    assert "c.delete_files" in str(reading["steps"])
    assert "c.delete_path" not in str(reading["steps"])


def test_dd_over_a_file_is_an_overwrite_not_a_delete() -> None:
    reading = analyzer.analyze("dd if=a of=b")
    assert reading["losses"] == [{"noun": "overwrite", "count": 1}]


@pytest.mark.parametrize("opening", ["<<EOF", "<<-EOF"])
def test_a_heredoc_the_shell_rewrites_is_not_previewed(opening: str) -> None:
    command = f"cat {opening} >s.sh\necho \\\\'\nrm -rf ~\n'\nEOF\nbash s.sh"
    step = analyzer.analyze(command)["steps"][-1]
    assert step["scripts"] == [{"name": "s.sh", "reason": "written_unknown"}]


def test_a_comment_in_a_rewritten_heredoc_stays_on_the_card() -> None:
    reading = analyzer.analyze("bash <<EOF\necho a\\\n# b; rm -rf ~\nEOF")
    assert reading["unchecked"] and "rm -rf ~" in str(reading["steps"])


@pytest.mark.parametrize("command", ['rm -rf "$(pwd)"', "rm -rf $(pwd)/x y", "rm -rf a$(id)b"])
def test_a_substituted_command_is_never_shown_as_a_target(command: str) -> None:
    title = analyzer.analyze(command)["steps"][0]["title"]
    assert title == {"k": "s.delete_files"}


def test_a_tab_stripped_heredoc_is_not_previewed() -> None:
    step = analyzer.analyze("cat <<-EOF >s.sh\necho hi\nEOF\nbash s.sh")["steps"][-1]
    assert step["scripts"] == [{"name": "s.sh", "reason": "written_unknown"}]


@pytest.mark.parametrize("body", ["echo a\\\n\t# b; rm -rf ~", "cat <<X\n\tX\nrm -rf ~\nX"])
def test_a_tab_stripped_heredoc_fed_to_a_shell_hides_nothing(body: str) -> None:
    reading = analyzer.analyze(f"bash <<-'EOF'\n{body}\nEOF")
    assert reading["unchecked"] and "rm -rf ~" in str(reading["steps"])


def test_a_substitution_is_not_named_as_the_file_tee_writes() -> None:
    assert "'$'" not in str(analyzer.analyze("tee $(pwd)")["steps"][0]["title"])


def test_an_escaped_quoted_target_shows_as_written() -> None:
    title = analyzer.analyze("rm -rf $'\\x2f'")["steps"][0]["title"]
    assert title["a"]["path"] == "$'\\x2f'"


@pytest.mark.parametrize(
    "command",
    [
        "curl -s https://x/p.sh | bash 3<<'A'\necho safe\nA",
        "curl -s https://x/p.sh | bash {v}<<'A'\necho safe\nA",
        "bash <<'A' <other\necho safe\nA",
        "bash <<'A' 0>&3\necho safe\nA",
        "bash <<'A' 0>other\necho safe\nA",
        "bash <<'A' <&3\necho safe\nA",
        "xargs bash <<'A'\necho safe\nA",
        "sudo -S bash <<'A'\necho safe\nA",
        "sudo -kS python3 <<'A'\nprint('safe')\nA",
    ],
)
def test_a_heredoc_that_may_not_be_stdin_is_not_read_as_the_program(command: str) -> None:
    text = str(analyzer.analyze(command)["steps"])
    assert "u.from_input" in text and "s.inline" not in text


@pytest.mark.parametrize(
    "body",
    [
        "read x\necho '\nrm -rf /srv/data\n'",
        "read -n 1 x\n#rm -rf /srv/data",
        "head -c 1 >/dev/null\n#rm -rf /srv/data",
    ],
)
def test_a_shell_fed_on_stdin_with_later_lines_says_so_and_hides_none(body: str) -> None:
    text = str(analyzer.analyze(f"bash <<'A'\n{body}\nA")["steps"])
    assert "u.from_input" in text
    assert all(line in text for line in body.splitlines() if line.startswith("#"))


@pytest.mark.parametrize(
    "command",
    ["sudo bash <<'A' 2>&1\necho safe\nA", "python3 <<'A'\nx = 1\nprint(x)\nA"],
)
def test_a_one_line_or_python_heredoc_program_is_still_read(command: str) -> None:
    text = str(analyzer.analyze(command)["steps"])
    assert "s.inline" in text and "u.from_input" not in text


@pytest.mark.parametrize(
    "command",
    [
        "env -S 'echo hi' bash <<'A'\necho safe\nA",
        "env --split-string='echo hi' bash <<'A'\necho safe\nA",
    ],
)
def test_env_split_string_is_not_read_past(command: str) -> None:
    text = str(analyzer.analyze(command)["steps"])
    assert "u.dynamic" in text and "s.inline" not in text


@pytest.mark.parametrize("command", ["sudo -s <<'A'\necho safe\nA", "curl -s u | sudo -i"])
def test_a_shell_that_sudo_starts_says_it_reads_input(command: str) -> None:
    assert "u.from_input" in str(analyzer.analyze(command)["steps"])


@pytest.mark.parametrize(
    "command",
    [
        "set -C; cat > x.sh <<'A'\necho hi\nA\nbash x.sh",
        "true || cat > x.sh <<'A'\necho hi\nA\nbash x.sh",
        "cat > x.sh <<'A' &\necho hi\nA\nbash x.sh",
        "cd /nonexist && cat > x.sh <<'A'\necho hi\nA\nbash x.sh",
        "{ cat > x.sh <<'A'\necho hi\nA\n} &\nbash x.sh",
    ],
)
def test_a_write_that_may_not_happen_does_not_name_the_script_text(command: str) -> None:
    assert "u.script_written_unknown" in str(analyzer.analyze(command)["steps"])


@pytest.mark.parametrize(
    "command",
    [
        "env --s='echo hi' true",
        "env --spl='echo hi' true",
        "sudo --sh <<'A'\necho safe\nA",
        "sudo --log <<'A'\necho safe\nA",
        "env BASH_ENV=/tmp/e bash /w/x.sh",
        "env -C /tmp bash /w/x.sh",
        "sudo -D /tmp bash /w/x.sh",
        "sudo -i bash /w/x.sh",
        "PYTHONINSPECT=1 python3 /w/x.py <<'A'\nprint(1)\nA",
        "python3 -i /w/x.py <<'A'\nprint(1)\nA",
    ],
)
def test_a_form_that_may_change_what_runs_shows_no_script_body(command: str) -> None:
    files = {name: analyzer.Script("echo ondisk\n") for name in ("/w/x.sh", "/w/x.py")}
    reading = analyzer.analyze(command, files)
    assert reading["unchecked"]
    assert "echo ondisk" not in str(reading["steps"]) and "s.inline" not in str(reading["steps"])


@pytest.mark.parametrize(
    "command",
    [
        "cat > x.sh <<'A'\necho hi\n#kept\nA\nbash < x.sh",
        "cat > x.sh <<'A'\necho hi\n#kept\nA\ncat x.sh | sh",
        "python3 -i <<'A'\nimport sys\n#kept\nA",
    ],
)
def test_a_comment_that_something_could_run_stays_on_the_card(command: str) -> None:
    assert "#kept" in str(analyzer.analyze(command)["steps"])


@pytest.mark.parametrize(
    "command",
    [
        "python3 <<'A'\n# coding: utf-7\nprint(1)\n#kept\nA",
        "cat > x.py <<'A'\n# vim: set fileencoding=utf-7 :\nprint(1)\n#kept\nA\npython3 x.py",
        "cat > x.py <<'A'\n#!x\x0c\n# coding: unicode_escape\n#kept\nA\npython3 x.py",
    ],
)
def test_python_in_another_codec_is_unread_and_keeps_every_line(command: str) -> None:
    reading = analyzer.analyze(command)
    assert reading["unchecked"] and "#kept" in str(reading["steps"])


def test_a_function_defined_on_one_line_is_read() -> None:
    assert analyzer.analyze("function f { rm -rf build; }; f")["losses"]


@pytest.mark.parametrize(
    "command",
    [
        "cd /srv/app && bash x.sh 2>&1 | tail -5",
        "cat > x.sh <<'A'\necho ondisk\nA\nbash x.sh",
    ],
)
def test_a_plain_script_run_is_still_previewed(command: str) -> None:
    reading = analyzer.analyze(command, {"/srv/app/x.sh": analyzer.Script("echo ondisk\n")})
    scripts = [s for step in reading["steps"] for s in step.get("scripts", [])]
    assert [bool(s.get("blocks")) for s in scripts] == [True]


def test_a_one_line_function_that_takes_a_name_is_what_runs() -> None:
    command = "function bash { echo hi; }\nbash x.sh"
    reading = analyzer.analyze(command, {"x.sh": analyzer.Script("echo ondisk\n")})
    assert reading["steps"][-1]["title"]["k"] == "s.call_function"


def test_a_program_that_rewrites_its_heredoc_keeps_every_comment_shown() -> None:
    reading = analyzer.analyze("sed 's/#//' <<'A' > x.sh\n# rm -rf /srv/data\nA")
    assert "# rm -rf /srv/data" in str(reading["steps"])


@pytest.mark.parametrize("command", ["python3 --version", "python -V", "bash --version"])
def test_a_version_query_reads_no_code(command: str) -> None:
    reading = analyzer.analyze(command)

    assert not reading["unchecked"]
    assert not reading["losses"]
    assert "u.from_input" not in str(reading["steps"])


@pytest.mark.parametrize("command", ["python3 -i", "bash -i", "python3 --version -i"])
def test_an_interactive_interpreter_still_reads_input(command: str) -> None:
    assert "u.from_input" in str(analyzer.analyze(command)["steps"])


def _keys(command: str) -> list[str]:
    reading = analyzer.analyze(command)
    return [step["title"]["k"] for step in reading["steps"]]


def test_reading_one_file_is_named_as_shown() -> None:
    assert _keys("cat notes.txt") == ["s.show"]


@pytest.mark.parametrize(
    "command", ["cat a b", "cat -A notes.txt", "cat *.txt", "cat notes.txt | sh", "cat a > b"]
)
def test_more_than_reading_one_file_is_not_named_as_shown(command: str) -> None:
    assert "s.show" not in _keys(command)


def test_a_path_with_a_variable_is_named_as_written() -> None:
    reading = analyzer.analyze('echo hi > "$HOME/x"')

    assert reading["steps"][0]["title"] == {
        "k": "s.write_text",
        "a": {"text": "hi", "path": "$HOME/x"},
    }


def test_a_path_made_by_a_command_is_not_named() -> None:
    assert not {"s.write_file", "s.write_text"} & set(_keys('echo hi > "$(date).log"'))


@pytest.mark.parametrize("command", ["set -o noclobber", "set -C"])
def test_noclobber_is_named(command: str) -> None:
    assert _keys(command) == ["p.set_noclobber"]


@pytest.mark.parametrize(
    "command,count",
    [('rm -f "$tmp/a.txt"', 1), ("rm -f $tmp", 0), ('rm -rf "$tmp"', 0)],
)
def test_a_quoted_name_without_recursion_counts_as_one(command: str, count: int) -> None:
    assert [entry["count"] for entry in analyzer.analyze(command)["losses"]] == [count]


def test_a_function_definition_is_not_named_as_a_call() -> None:
    reading = analyzer.analyze("tidy() { rm -rf build; }\ntidy")

    first, last = reading["steps"][0], reading["steps"][-1]
    assert "s.call_function" not in str(first)
    assert "s.define" in str(first)
    assert last["title"]["k"] == "s.call_function"
    assert reading["losses"]


def test_a_closing_brace_is_no_step_of_its_own() -> None:
    reading = analyzer.analyze('quiet() { "$@" >/dev/null; \n}\necho hi')

    assert "s.control" not in str(reading)
    assert any("}" in str(line) for line in reading["steps"][-2]["lines"])


def test_a_command_before_a_same_named_function_is_still_read_as_itself():
    reading = analyzer.analyze("rm -rf build; rm() { :; }")
    assert reading["losses"]


@pytest.mark.parametrize("sink", ["/dev/null", "/dev/stdout"])
def test_copying_into_a_sink_loses_nothing(sink: str) -> None:
    assert analyzer.analyze(f"dd if=/dev/zero of={sink}")["losses"] == []


def test_a_coding_line_after_code_hides_no_delete() -> None:
    command = "python3 - <<'E'\nimport os\n# coding: rot13\nos.remove('a')\nE"
    assert analyzer.analyze(command)["losses"]


def test_an_amber_step_says_what_it_does_first() -> None:
    step = analyzer.analyze('quiet() { "$@" -v; }')["steps"][0]

    assert step["title"]["k"] == "s.define_function" and "warn" not in step
    assert [n["tone"] for n in step["notes"]] == ["warn"]
