"""Slack tool-step labels never show env assignments, absolute paths or the host."""

from __future__ import annotations

import asyncio
import os
import shlex
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from test_slack_renderer import _Provider, _RecSlack  # noqa: E402

from kiro_crew.acp.types import (  # noqa: E402
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    AcpEvent,
)
from kiro_crew.messaging import TurnDriver  # noqa: E402
from kiro_crew.slack.renderer import SlackRenderer  # noqa: E402
from kiro_crew.slack.step_labels import (  # noqa: E402
    FALLBACK_LABEL,
    HOST_PLACEHOLDER,
    slack_step_label,
)

HOME = str(Path.home())
WORKTREE = f"{HOME}/src/project"
SPACED_WORKTREE = r"C:\kc project\src" if sys.platform == "win32" else "/srv/kc project/src"
VENV = shlex.quote(f"{SPACED_WORKTREE}/.venv")


class TestSlackStepLabel:
    def test_the_reported_venv_command_loses_its_assignment_and_paths(self):
        raw = f"VENV={VENV}; $VENV/bin/python -m pytest -q test/test_x.py"
        label = slack_step_label(raw, SPACED_WORKTREE)
        assert label == "$VENV/bin/python -m pytest -q test/test_x.py"
        assert SPACED_WORKTREE not in label and "VENV=" not in label

    def test_a_path_under_the_worktree_is_relative_to_it(self):
        label = slack_step_label(f"cat {WORKTREE}/src/kiro_crew/app.py", WORKTREE)
        assert label == "cat src/kiro_crew/app.py"

    def test_the_worktree_itself_is_dot(self):
        assert slack_step_label(f"cd {WORKTREE} && git status", WORKTREE) == "cd . && git status"

    def test_a_path_under_home_is_tilde_relative(self):
        label = slack_step_label(f"ls {HOME}/.kiro/crew/workspace", WORKTREE)
        assert label == "ls ~/.kiro/crew/workspace"

    def test_any_other_absolute_path_keeps_only_its_last_parts(self):
        assert slack_step_label("python /opt/tools/bin/run.py", "") == "python …/bin/run.py"

    def test_device_and_one_component_paths_stay(self):
        assert slack_step_label("make 2>/dev/null > /tmp", "") == "make 2>/dev/null > /tmp"

    def test_prefix_and_exported_assignments_are_dropped(self):
        assert slack_step_label("PYTHONPATH=src FOO='a b' pytest -q", "") == "pytest -q"
        assert slack_step_label("export TOKEN_DIR=/x/y && make", "") == "make"
        assert slack_step_label("cd src; X=1 make test", "") == "cd src; make test"

    def test_posix_assignment_values_read_as_before_the_windows_rules(self):
        # The Windows branches sit beside the POSIX grammar and leave it as
        # it was: an unquoted value reads through quotes up to a separator.
        for raw, want in (
            ('export PATH=$PATH:"/opt/tools/bin" && make', "make"),
            ('A=x"y" make', "make"),
            ('A="abc make', "make"),
            ("A='a b' B=\"c d\" make", "make"),
            ('sh -c "cd a; X=1" && rm -rf build', 'sh -c "cd a&& rm -rf build'),
        ):
            assert slack_step_label(raw, "") == want, raw

    def test_arguments_that_look_like_assignments_are_kept(self):
        assert slack_step_label("git config user.name=bob", "") == "git config user.name=bob"
        assert slack_step_label("grep -n 'a=b' f.txt --color=never", "") == (
            "grep -n 'a=b' f.txt --color=never"
        )

    def test_urls_and_relative_paths_are_left_alone(self):
        text = "curl https://github.com/kirodotdev/KiroCrew/pull/1 -o out/x.json"
        assert slack_step_label(text, "") == text

    def test_this_hosts_name_is_hidden(self):
        host = socket.gethostname()
        if len(host) < 3:
            pytest.skip("host name too short to tell apart")
        label = slack_step_label(f"ssh {host} uptime", "")
        assert host not in label and HOST_PLACEHOLDER in label

    def test_paths_glued_to_flags_urls_and_hosts_are_scrubbed(self):
        for raw, want in (
            (f"gcc -I{WORKTREE}/inc -o{HOME}/out", "gcc -Iinc -o~/out"),
            (f"curl file://{HOME}/x", "curl file://~/x"),
            (f"rsync a box:{HOME}/b", "rsync a box:~/b"),
            (f"run --path=/opt/a:{HOME}/bin", "run --path=…/opt/a:~/bin"),
        ):
            assert slack_step_label(raw, WORKTREE) == want, raw

    def test_assignments_after_command_words_and_line_starts_are_dropped(self):
        assert slack_step_label("sudo FOO=x make", "") == "sudo make"
        assert slack_step_label("time A=1 B=2 make", "") == "time make"
        assert (
            slack_step_label("cd src\nVENV=x\n$VENV/bin/python", "") == "cd src\n$VENV/bin/python"
        )

    def test_line_breaks_are_kept_for_the_first_line_cut(self):
        assert slack_step_label("echo a\necho b", "") == "echo a\necho b"

    def test_a_windows_root_followed_by_either_separator_is_relative(self):
        # A Windows path is often written with ``/`` after a ``\``-separated root.
        cwd = "C:\\Users\\me\\src\\project"
        assert slack_step_label(f"cat {cwd}/src/app.py", cwd) == "cat src/app.py"
        assert slack_step_label(f"cat {cwd}\\src\\app.py", cwd) == "cat src\\app.py"

    def test_windows_cwd_and_home_in_another_letter_case_are_relative(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        # Windows paths are case-insensitive, so the session's own folders
        # match whatever case the command wrote them in. Placeholder paths.
        monkeypatch.setenv("HOME", "C:\\Home\\user")
        cwd = "C:\\Home\\user\\proj"
        assert slack_step_label("type c:\\home\\USER\\proj\\a.txt", cwd) == "type a.txt"
        assert slack_step_label("type c:\\home\\USER\\notes\\a.txt", cwd) == "type ~/notes\\a.txt"
        assert slack_step_label("cd C:\\HOME\\USER\\PROJ && dir", cwd) == "cd . && dir"

    def test_a_posix_cwd_in_another_letter_case_is_not_matched(self):
        # POSIX paths are case-sensitive: ``/SRV/ME/PROJ`` is another folder.
        assert slack_step_label("cat /SRV/ME/PROJ/a.py", "/srv/me/proj") == "cat /SRV/ME/PROJ/a.py"

    def test_windows_drive_and_unc_paths_keep_only_their_last_parts(self):
        for raw, want in (
            ("Get-Content D:\\clients\\acme\\deep\\file.txt", "Get-Content …\\deep\\file.txt"),
            ("type C:\\ProgramData\\Acme\\secret\\cfg.ini", "type …\\secret\\cfg.ini"),
            ("type C:/ProgramData/Acme/secret/cfg.ini", "type …\\secret\\cfg.ini"),
            ("copy \\\\fileserver\\hr\\salaries\\q3.xlsx .", "copy …\\salaries\\q3.xlsx ."),
            ("net use \\\\fileserver\\hr", "net use …"),
            ("type \\\\?\\C:\\Users\\jane\\secret\\x.txt", "type …\\secret\\x.txt"),
            ("run --out=D:\\a\\b\\c.txt", "run --out=…\\b\\c.txt"),
        ):
            assert slack_step_label(raw, "") == want, raw

    def test_a_one_part_drive_path_and_non_paths_stay(self):
        for text in (
            "dir C:\\Windows",
            "grep -E 'x:\\d' f.txt",
            "curl https://example.com/a/b",
            "printf 'a\\\\b'",
        ):
            assert slack_step_label(text, "") == text, text

    def test_powershell_and_cmd_environment_assignments_are_dropped(self):
        for raw, want in (
            ("$env:API_KEY='dummy'; python run.py", "python run.py"),
            ('$Env:API_KEY = "dummy"; python run.py', "python run.py"),
            ("cd src; $env:A='1'; $env:B=2; make", "cd src; make"),
            ("set API_KEY=dummy && python run.py", "python run.py"),
            ("SET API_KEY=dummy && python run.py", "python run.py"),
            ('set "API_KEY=dummy value" && python run.py', "python run.py"),
            ("set NOTE=internal project name && python run.py", "python run.py"),
            ("set NOTE=internal^\nconfidential && python run.py", "python run.py"),
            ("set NOTE=internal^\r\nconfidential && python run.py", "python run.py"),
            ('set NOTE="internal & confidential" && python run.py', "python run.py"),
            ('set "NOTE=internal ""confidential"" data" && python run.py', "python run.py"),
            ('set "NOTE=a & b" & python run.py', "& python run.py"),
            # A quote after plain text ends the value; the suffix stays visible.
            ('set NOTE=a"b & | < > c"d && python run.py', '"b & | < > c"d && python run.py'),
            ("set NOTE=a^&b^|c^<d^>e && python run.py", "python run.py"),
            ('set NOTE=a^"b & python run.py', "& python run.py"),
            ("set NOTE=a^^& python run.py", "& python run.py"),
            ('set NOTE="a^" & python run.py', "& python run.py"),
            (r'set A="C:\dir\" & x', "& x"),
            ("set NOTE=a|python run.py", "|python run.py"),
            ("set NOTE=a>out.txt", ">out.txt"),
            ("set NOTE=a<input.txt", "<input.txt"),
            # Limit: an unclosed quote is not a value, so its text stays visible.
            (
                'set NOTE="unfinished & value\npython run.py',
                '"unfinished & value\npython run.py',
            ),
            ('set NOTE="unfinished & value', '"unfinished & value'),
            ("$env:NOTE='internal ''confidential'' data'; python run.py", "python run.py"),
            ('$env:NOTE="internal ""confidential"" data"; python run.py', "python run.py"),
            ('$env:NOTE="a `"b`" c"; python run.py', "python run.py"),
            (r'$env:NOTE="a\`"b c"; python run.py', "python run.py"),
            (r'$env:NOTE="C:\dir\"; python run.py', "python run.py"),
            ("$env:NOTE=a` b`;c; python run.py", "python run.py"),
            ("$env:NOTE=internal`\nconfidential; python run.py", "python run.py"),
            ("$env:NOTE=internal`\r\nconfidential; python run.py", "python run.py"),
            ("$env:NOTE='internal\nconfidential'; python run.py", "python run.py"),
            ('$env:NOTE="internal\nconfidential"; python run.py', "python run.py"),
            # Limit: an unclosed quote is not a value, so its text stays visible.
            ("$env:NOTE='unfinished value\npython run.py", "'unfinished value\npython run.py"),
            ('$env:NOTE="unfinished value', '"unfinished value'),
        ):
            assert slack_step_label(raw, "") == want, raw

    def test_a_cmd_value_ends_at_a_block_close(self):
        raw = "if exist build (set CLEAN=1) else (del /q out)"
        assert slack_step_label(raw, "") == "if exist build () else (del /q out)"
        assert slack_step_label("set A=(x)y && z", "") == "z"

    def test_a_shell_variable_before_a_colon_is_not_a_drive(self):
        assert slack_step_label("scp $h:/etc/hosts .", "") == "scp $h:/etc/hosts ."

    def test_set_without_an_assignment_stays(self):
        assert slack_step_label("set -euo pipefail; make", "") == "set -euo pipefail; make"
        assert slack_step_label("echo $env:PATH", "") == "echo $env:PATH"

    def test_a_cmd_set_value_does_not_run_past_its_statement(self):
        # Title-case ``Set`` starts a sentence, not a cmd assignment.
        text = "Set DEBUG=1 and rerun the failing test"
        assert slack_step_label(text, "") == text
        # A ``;`` before a space ends the value; a cmd PATH list has none.
        for raw, want in (
            ("cd x; set PS4=+; make", "cd x; make"),
            (
                'psql -c "BEGIN; SET search_path=app; SELECT * FROM users"',
                'psql -c "BEGIN; SELECT * FROM users"',
            ),
            (r"set PATH=C:\a;C:\b && x", "x"),
        ):
            assert slack_step_label(raw, "") == want, raw

    def test_a_quote_after_a_value_does_not_hide_the_next_command(self):
        # The closing quote of an enclosing string is not an unclosed quote in
        # the value before it: only a quote that opens the value runs on.
        for raw, want in (
            (
                'psql -c "BEGIN; SET search_path=app" && dropdb prod',
                'psql -c "BEGIN; " && dropdb prod',
            ),
            ('pwsh -c "cd a; $env:X=1" ; Remove-Item b', 'pwsh -c "cd a; " ; Remove-Item b'),
            ('cmd /c "cd a & set X=1" & del b', 'cmd /c "cd a & " & del b'),
            (
                'pwsh -c "cd a; $env:X=1" ; Remove-Item "b"',
                'pwsh -c "cd a; " ; Remove-Item "b"',
            ),
            ('cmd /c "cd a & set X=1" & del "b"', 'cmd /c "cd a & " & del "b"'),
            # An escape before the enclosing quote also ends quote concatenation.
            (
                'pwsh -c "cd a; $env:X=`1" ; Remove-Item "b"',
                'pwsh -c "cd a; " ; Remove-Item "b"',
            ),
            ('cmd /c "cd a & set X=^1" & del "b"', 'cmd /c "cd a & " & del "b"'),
        ):
            assert slack_step_label(raw, "") == want, raw

    def test_a_quoted_value_does_not_pair_with_an_enclosing_quote(self):
        # A quoted value counts only when closed and followed by a boundary;
        # otherwise it is empty and the trailing command stays visible.
        for raw, want in (
            (
                'pwsh -c "cd a; $env:X=\'1\'" ; Remove-Item "b"',
                'pwsh -c "cd a; \'1\'" ; Remove-Item "b"',
            ),
            (
                "pwsh -c 'cd a; $env:X=\"1\"' ; Remove-Item 'b'",
                "pwsh -c 'cd a; \"1\"' ; Remove-Item 'b'",
            ),
            ('cmd /c "cd a & set X="1"" & del "b"', 'cmd /c "cd a & "1"" & del "b"'),
            ('cmd /c "cd a & set "X=1"" & del "b"', 'cmd /c "cd a & set "X=1"" & del "b"'),
            # Only one quote kind joins: a later argument quoted with the other
            # kind and led by a space does not pair with the enclosing close.
            (
                'pwsh -c "cd a; $env:X=\'1\'" ; Remove-Item " b"',
                'pwsh -c "cd a; \'1\'" ; Remove-Item " b"',
            ),
        ):
            assert slack_step_label(raw, "") == want, raw

    def test_a_doubled_leading_slash_is_still_shortened(self):
        # POSIX keeps a leading ``//`` as a root of its own; it is still a
        # filesystem location and is shortened like ``/``.
        assert slack_step_label("cat //opt/secret/deep/file.txt", "") == "cat …/deep/file.txt"
        assert slack_step_label("//usr/local/bin/tool", "") == "…/bin/tool"
        assert slack_step_label("cat /opt/secret/deep/file.txt", "") == "cat …/deep/file.txt"

    def test_a_path_shaped_argument_that_is_not_a_location_stays(self):
        assert slack_step_label("Search for /api/v1/users", "") == "Search for /api/v1/users"
        assert slack_step_label("sed 's/a/b/' x", "") == "sed 's/a/b/' x"

    def test_a_long_assignment_chain_is_cheap(self, monkeypatch: pytest.MonkeyPatch):
        # Cheap by bound, not by a clock: the scrub only ever reads the first
        # MAX_LABEL_INPUT_CHARS of a label, however long the model made it.
        from kiro_crew.slack import step_labels

        real = step_labels._ASSIGNMENTS
        seen: list[int] = []

        class _Recording:
            def sub(self, repl, text):
                seen.append(len(text))
                return real.sub(repl, text)

        monkeypatch.setattr(step_labels, "_ASSIGNMENTS", _Recording())
        assert slack_step_label("A=1 " * 32000 + "make", "") == FALLBACK_LABEL
        assert seen == [step_labels.MAX_LABEL_INPUT_CHARS]

    def test_escaped_line_breaks_in_an_unclosed_quote_are_linear(self):
        # Cheap by bound, not by a clock: an escape that could read CRLF whole
        # or as CR then LF made a failed closing quote try 2**n parses, so this
        # hung. Each escape now reads one way; the value stops before the quote.
        for head, esc in (('$env:A=x"', "`"), ('set A=x"', "^")):
            crlf = slack_step_label(head + (esc + "\r\n") * 60 + " make", "")
            assert crlf == '"' + "\n".join([esc] * 60 + ["make"]), head
            mixed = slack_step_label(head + (esc + "\r" + esc + "\n") * 60 + " make", "")
            assert mixed == '"' + "\n".join([f"{esc} {esc}"] * 60 + ["make"]), head
        # A quote that opens the value reaches the escape patterns themselves.
        for head, esc in (('$env:A="', "`"), ('A="', "\\")):
            crlf = slack_step_label(head + (esc + "\r\n") * 60 + " make", "")
            mixed = slack_step_label(head + (esc + "\r" + esc + "\n") * 60 + " make", "")
            assert crlf.endswith("make") and mixed.endswith("make"), head

    def test_humanized_titles_pass_through(self):
        assert slack_step_label("Read config/loader.py", WORKTREE) == "Read config/loader.py"
        assert slack_step_label("Git status", WORKTREE) == "Git status"

    def test_a_label_that_was_only_an_assignment_reads_as_an_action(self):
        assert slack_step_label(f"VENV={VENV}", SPACED_WORKTREE) == FALLBACK_LABEL


class TestSlackRendererStepLabels:
    """Through the real driver and renderer: what the thread shows of a step."""

    def test_no_step_row_status_or_detail_shows_the_worktree_path(self):
        rec = _RecSlack()
        renderer = SlackRenderer(rec, "C1", "t1", reactions_enabled=False)
        renderer.authorize_upload_root(SPACED_WORKTREE)
        command = f"VENV={VENV}; $VENV/bin/python -m pytest -q"
        events = [
            AcpEvent(
                kind=EVENT_TOOL_CALL,
                tool_call_id="a",
                title=command,
                tool_kind="execute",
                tool_input=f'{{"command": "{command}"}}',
                is_shell=True,
            ),
            AcpEvent(kind=EVENT_TEXT_CHUNK, text="Tests pass."),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]
        asyncio.run(TurnDriver(_Provider(events), renderer, approval_mode="auto").run("x"))
        shown = [
            str(kw.get(k, ""))
            for m, kw in rec.calls
            if m in ("append_task", "set_thread_status")
            for k in ("title", "details", "status")
        ]
        assert shown, rec.calls
        assert not [
            s for s in shown if any(m in s for m in (HOME, SPACED_WORKTREE, ".venv", "VENV="))
        ], shown
        titles = [kw["title"] for m, kw in rec.calls if m == "append_task"]
        assert titles[0].startswith("$VENV/bin/python -m pytest"), titles
