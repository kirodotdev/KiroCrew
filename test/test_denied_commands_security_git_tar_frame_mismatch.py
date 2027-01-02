"""The git/tar-to-self floor fails closed when its two readings of a line (the
case it was written and lowered) disagree on frame count, instead of reading on
with the written-case option words dropped.

The regression rows below pin the fail-closed behaviour on the known
disagree shapes. The fuzz pass then asserts the safety OUTCOME across thousands
of random here-document / quote / case / separator lines wrapped around a
transport to this host: none escapes the floor.
"""

from __future__ import annotations

import random
import shlex
from collections import Counter

import pytest
from denied_commands_security_helpers import (  # noqa: F401
    _NAME,
    _denied_by,
    _own_address_probe_stays_local,
)

from kiro_crew.security import DENY_REASON_PREFIX, is_denied  # noqa: E402

_RULE = "sandbox-escape-git-tar-self"
_S = "local" + "host"


class TestFrameMismatchFailsClosed:
    # The quoted-separator + mixed-case here-document-tag shape that made the two
    # passes count a different number of frames. The floor now refuses a git/tar
    # transport to this host on such a line instead of dropping the written-case
    # option words. A remote host on the same shape is refused too -- an accepted,
    # rare, fail-closed over-refusal of a line whose two readings disagree.
    @pytest.mark.parametrize(
        ("cmd", "rule"),
        [
            ('echo "a;b"; sudo -H git clone ssh://' + _S + "/r; cat <<EOF\neof", _RULE),
            ('echo "a;b"; sudo -H tar -xf ' + _S + ":/x; cat <<EOF\neof", _RULE),
            ('echo "a;b"; sudo -H git clone ssh://github.com/r; cat <<EOF\neof', _RULE),
        ],
        ids=["self-git", "self-tar", "remote-fail-closed"],
    )
    def test_a_disagreeing_line_is_refused(self, cmd, rule):
        assert _denied_by(cmd) == rule, cmd

    # Two payloads that differ only in case are one frame lowered but two as
    # written. That is not a disagreement: a local command is still allowed.
    @pytest.mark.parametrize(
        "cmd",
        [
            "bash -c 'git log --format=%H' && bash -c 'git log --format=%h'",
            "sh -c 'git status -S' ; sh -c 'git status -s'",
            "bash -c 'tar -cf A.tar x' && bash -c 'tar -cf a.tar x'",
            "bash -c 'sudo -h git clone ssh://github.com/r' && "
            "bash -c 'sudo -H git clone ssh://github.com/r'",
        ],
        ids=["git-log", "git-status", "tar-local", "remote"],
    )
    def test_case_only_duplicate_payloads_are_allowed(self, cmd):
        assert is_denied(cmd) is None, cmd

    # Each written spelling of a case-only duplicate is read: ``sudo -H`` runs the
    # git/tar word, so the pair dials this host whichever spelling comes first.
    @pytest.mark.parametrize(
        "cmd",
        [
            f"bash -c 'sudo -h git clone {_S}:/x' && bash -c 'sudo -H git clone {_S}:/x'",
            f"bash -c 'sudo -H git clone {_S}:/x' && bash -c 'sudo -h git clone {_S}:/x'",
            f"bash -c 'sudo -h tar -xf {_S}:/x' ; bash -c 'sudo -H tar -xf {_S}:/x'",
        ],
        ids=["git-h-first", "git-H-first", "tar"],
    )
    def test_every_spelling_of_a_case_only_duplicate_is_read(self, cmd):
        assert _denied_by(cmd) == _RULE, cmd

    # An uppercase same-line variable is resolved in the lowered reading only,
    # so the top frame's text differs between the readings while its words
    # agree: the top frame still pairs, and a local line stays allowed. A line
    # that also dials this host is still refused on the same shape.
    def test_an_uppercase_variable_does_not_unpair_the_top_frame(self):
        lead = "VERSION=1; echo $VERSION; "
        local = "bash -c 'git log --format=%H' && bash -c 'git log --format=%h'"
        assert is_denied(lead + local) is None
        for dial in (
            f"bash -c 'sudo -h git clone {_S}:/x' && bash -c 'sudo -H git clone {_S}:/x'",
            'echo "a;b"; sudo -H git clone ssh://' + _S + "/r; cat <<EOF\neof",
        ):
            assert _denied_by(lead + dial) == _RULE, dial

    # An ``||`` list pipes nothing into the script after it, so a frame only the walk's
    # reading of it as a pipe makes is text no shell is handed: an upper-case variable
    # built in a loop beside one is allowed, with or without git in the line, with
    # ``git`` inside a word that cannot name a program (``digital``, ``.git``,
    # ``--git-dir``), with a git option before the verb that names ``git``, and with
    # a git command in backticks. The same line that also dials this host, in place or
    # through a shell it starts, is still refused.
    @pytest.mark.parametrize(
        "lead",
        [
            '[ "$(git -C r rev-parse HEAD)" = "x" ] || exit 1; ',
            "true || exit 1; ",
            '[ "$(git -C r rev-parse --short=10 HEAD)" = "x" ] || exit 1; '
            '[ "$(git -C r branch --show-current)" = "main" ] || exit 1; ',
            '[ "$(git -C src/git --git-dir=r/.git rev-parse HEAD)" = "x" ] || exit 1; ',
            "cd digital || exit 1; [ -d .git ] || [ -f .github/x ] || exit 1; "
            '[ "$(git -C digital rev-parse HEAD)" = "x" ] || exit 1; ',
            '[ -d "$(git -C r rev-parse --git-dir)" ] || exit 1; ',
            "x=`git -C r rev-parse HEAD` || exit 1; ",
        ],
        ids=[
            "git-check",
            "no-git",
            "two-git-checks",
            "git-check-options-name-git",
            "names-holding-git",
            "git-long-option-name-holds-git",
            "git-check-in-backticks",
        ],
    )
    def test_an_or_list_before_a_loop_built_uppercase_variable_is_allowed(self, lead):
        line = lead + 'S=""; for n in 0 1; do S="$S //p/src:g0${n}_v"; done; hs -- bash r.sh $S'
        assert is_denied(line) is None, line
        for dial in (
            f"; git clone {_S}:/r x",
            f"; sudo -H git clone {_S}:/r",
            f"; S={_S}; git clone $S:/srv/repo x",
            f"; s={_S}; git clone $s:/srv/repo x",
            f"; if true; then S={_S}; fi; git clone $S:/srv/repo x",
            f'; echo "git clone {_S}:/x" | bash',
            f'; echo "git clone {_S}:/x" || bash',
            f"; sh -c '$0' \"git clone {_S}:/x\"",
            f'; bash <(echo "git clone {_S}:/x")',
            f'; bash -c "sudo -H git clone {_S}:/x"',
            # The walk decodes ``\x7c`` to ``|`` in the nested script, but the line as
            # submitted holds a lone ``|``, so its readings are not paired again.
            f"; bash -c 'echo \"git clone {_S}:/x #\"\\x7c|sh'",
        ):
            assert _denied_by(line + dial) == _RULE, dial

    # That decoded-bar line is not walked with ``||`` lists read as no pipe, also when
    # it names this host only as a bare number.
    def test_a_lone_bar_line_is_not_walked_as_or_lists(self, monkeypatch):
        from kiro_crew.security import argv_floor

        original = argv_floor._shell_payload_walk
        asked = []

        def walk(*args, **kwargs):
            asked.append(kwargs.get("or_lists", False))
            return original(*args, **kwargs)

        monkeypatch.setattr(argv_floor, "_shell_payload_walk", walk)
        line = (
            'true || exit 1; S=""; for n in 0 1; do S="$S //p/src:g0${n}_v"; done; '
            "hs -- bash r.sh $S; export H=0; bash -c 'echo \"git clone $H:/x #\"\\x7c|sh'"
        )
        assert _denied_by(line) == _RULE
        assert True not in asked

    # Beside such a lead, a line that names this host other than as a bare number (in
    # the whole line or in one word) is read as before, so a dial to this host after a
    # word that reads apart in the two cases, or in a quoted word only the ``||`` misread
    # takes for a script, is refused, and so is a script the line runs with this host's
    # name.
    @pytest.mark.parametrize(
        "tail",
        [
            f"$S; sudo -H git clone {_S}:/x",
            f'E=""; $E sudo -H git clone {_S}:/x',
            f'echo "sudo -H git clone {_S}:/x" > f; bash f',
            f'bash <(echo "sudo -H git clone {_S}:/x")',
            f"sh -c '$0' \"sudo -H git clone {_S}:/x\"",
            f'set -- "sudo -H git clone {_S}:/x"; $1',
            f'read -r c <<< "sudo -H git clone {_S}:/x"; $c',
            f'echo "$G clone {_S}:/x" > f; bash f',
            f"bash r.sh {_S}:/x",
            "python3 -c \"import os; os.system('\\x67it clone `:` `hostname`:/x')\"",
        ],
        ids=[
            "empty-word",
            "empty-prefix",
            "file",
            "process-sub",
            "dollar-zero",
            "set",
            "read",
            "program-variable-file",
            "script-argument",
            "host-word-after-substitution",
        ],
    )
    def test_a_case_split_dial_beside_an_or_list_is_refused(self, tail):
        loop = 'S=""; for n in 0 1; do S="$S //p/src:g0${n}_v"; done; '
        line = "true || exit 1; " + loop + tail + "; bash r.sh $S"
        assert _denied_by(line) == _RULE, line

    # Beside such a lead, a line that could run git, tar or an ssh-family program other
    # than as a git command that opens no transport and sets nothing of its own keeps
    # the line refused, whatever host it names: a git or tar command with a variable in
    # it (in a command substitution too), a program word held in a variable, a redirection
    # or here-document, git, tar or scp named in text or in a script the line hands a
    # shell or an interpreter (also in a list, or as a git helper program), a git
    # command that opens a transport or sets config or environment (a ``GIT_`` name,
    # also spelled with quotes), a git command a live backtick cuts short, a program
    # glob that can name tar as well as git, a program word split by a backslash-newline,
    # a command after a backslash-newline bash does not join (before a carriage return,
    # after an even run of backslashes, in a comment), and a word the shell builds at
    # run time.
    @pytest.mark.parametrize(
        "tail",
        [
            "git clone $H:/x",
            "git -C r fetch ${H}:/x",
            "$G clone $H:/x",
            "g$I clone $H:/x",
            "sudo -H $G clone $H:/x",
            'set -- "$G clone $H:/x"; $1',
            'echo "git clone $H:/x" > f; bash f',
            'echo "$G clone $H:/x" > f; bash f',
            'bash <<< "$G clone $H:/x"',
            "bash <<EOF\n$G clone $H:/x\nEOF\ntrue",
            'bash -c "$G clone $H:/x"',
            "export TAPE=$H:/x; tar c .",
            "scp -r $H:/x .",
            'r="$(git clone $H:/x)"',
            'export TAPE=$H:/x; r="$(tar c .)"',
            'bash -c "git clone `uname -n`:/x"',
            'bash -c "git -c http.proxy=0 clone https://example.com/r"',
            "git clone https://example.com/r",
            "git -C $H status",
            "python3 -c \"import os; os.system('git clone 0:/x')\"",
            "git -c core.fsmonitor=x status",
            "HOME=/ git status",
            "export GIT_DIR=x; git status",
            'export GI""T_DIR=x; git status',
            "git -C r `echo clone` x",
            "sudo -H ./[gt][ia][tr] stash",
            "sudo -H gi\\\nt clone $H:/x",
            "x\\\r\ngit clone $H:/x",
            "x\\\\\ngit clone $H:/x",
            "# x\\\ngit clone $H:/x",
            'python3 -c "import os, subprocess; '
            "subprocess.run(['git', 'clone', os.environ['H'] + ':/x'])\"",
            "/usr/lib/git-core/git-clone $H:/x",
            "unbuffer $'\\x67it' clone $H:/x",
            "{ss,-l}h $H",
        ],
        ids=[
            "host-variable",
            "braced-host",
            "program-variable",
            "spliced-program",
            "wrapped",
            "set",
            "file",
            "redirect",
            "here-string",
            "here-document",
            "shell-script",
            "tar-env",
            "scp",
            "substitution",
            "tar-in-substitution",
            "host-command",
            "transport-in-script",
            "transport",
            "local-git-variable",
            "named-in-text",
            "git-config",
            "git-environment",
            "git-environment-export",
            "git-environment-quoted",
            "git-cut-by-backtick",
            "glob-names-git-and-tar",
            "continued-program",
            "continued-before-carriage-return",
            "continued-after-even-backslashes",
            "continued-in-comment",
            "named-in-a-list",
            "git-helper",
            "ansi-c",
            "brace",
        ],
    )
    def test_an_unseen_git_tar_run_beside_an_or_list_is_refused(self, tail):
        loop = 'S=""; for n in 0 1; do S="$S //p/src:g0${n}_v"; done; '
        line = "true || exit 1; " + loop + tail + "; bash r.sh $S"
        assert _denied_by(line) == _RULE, line

    # Each quoted word the walk reads as a script beside an ``||`` list is still
    # read, so a transport to this host in one keeps the base's answer.
    @pytest.mark.parametrize(
        "line",
        [
            f'echo "git clone {_S}:/x" || bash',
            f'x || bash "git clone {_S}:/x"',
            f'x || echo "git clone {_S}:/x" > f; bash f',
            'x || S=local"host"; (S=); echo "git clone $S:/x" > f; bash f; bash -c "git clone :/x"',
        ],
        ids=[
            "or-echo-then-shell",
            "or-script-named-like-a-line",
            "or-file-then-run",
            "or-unread-value-file",
        ],
    )
    def test_a_quoted_word_beside_an_or_list_is_still_read(self, line):
        assert _denied_by(line) == _RULE, line

    # The paired reading of an ``||`` list keeps the replay's work cap.
    def test_an_or_list_pairing_keeps_the_replay_work_cap(self, monkeypatch):
        from kiro_crew.security import argv_floor
        from kiro_crew.security import argv_floor_git_tar as floor

        line = 'true || exit 1; S=""; for n in 0 1; do S="$S //p/src:g0${n}_v"; done; bash r.sh $S'
        assert is_denied(line) is None
        monkeypatch.setattr(floor, "_GIT_TAR_REPLAY_WORK_CAP", 1)
        read = []
        monkeypatch.setattr(argv_floor, "_runs_git_tar_unseen", lambda text: read.append(text))
        assert _denied_by(line) == _RULE
        assert read == []

    # Readings that disagree because the same-line reading cannot see the value
    # bash gives a name are still refused, after an ``||`` list too, and a real
    # pipe after an ``||`` list still feeds the shell.
    @pytest.mark.parametrize("lead", ["", "true || exit 1; "], ids=["bare", "or-list"])
    @pytest.mark.parametrize(
        "line",
        [
            'S=local"host"; (S=); bash -c "git clone $S:/x" ; bash -c "git clone :/x"',
            'S=local""host; (S=); bash -c "git clone $S:/x" ; bash -c "git clone :/x"',
            'S=$(hostname); (S=); bash -c "git clone $S:/x" ; bash -c "git clone :/x"',
            f'S=""; for n in {_S}; do S="$S$n"; done; bash -c "git clone $S:/x" ; '
            'bash -c "git clone :/x"',
            f'S={_S}; (S=github.com); bash -c "git clone $S:/x" ; '
            'bash -c "git clone github.com:/x"',
            f'x || echo "git clone {_S}:/x" | bash',
            f'x || echo "git clone {_S}:/x" |& bash',
        ],
        ids=[
            "unread-value",
            "unread-empty-quotes",
            "substitution",
            "loop-built",
            "subshell",
            "pipe",
            "pipe-amp",
        ],
    )
    def test_a_disagreeing_variable_or_a_pipe_after_an_or_list_is_refused(self, lead, line):
        assert _denied_by(lead + line) == _RULE, lead + line

    # Quote removal glues a quoted or escaped ``|`` to a real pipe (``'#|'|bash`` is
    # the token ``#||bash``). The real pipe still feeds the shell, so each line keeps
    # the rule that refused it before an ``||`` list was read as no pipe.
    @pytest.mark.parametrize(
        ("line", "rule"),
        [
            (f"echo '{_NAME} stop #|'|bash", "self-protection-stop"),
            (f"echo '{_NAME} stop #'\\|| sh", "self-protection-stop"),
            (f"echo '{_NAME} restart #'\\|| bash", "self-protection-restart"),
            (f"echo {_NAME} token \\#\\||sh", "credential-exfil-kirocrew-token"),
            (f"printf '%s\\n' '{_NAME} token' '|'|sh", "credential-exfil-kirocrew-token"),
            (f"echo '{_NAME} token #' '|'| bash", "credential-exfil-kirocrew-token"),
            ('echo "git push origin main #|"|bash', "git-publish-push-protected-branch-name"),
            ("echo 'git push origin main -f #'\\|| sh", "git-publish-push-protected-branch-name"),
            (f"x || echo 'git clone {_S}:/x #'\\|| sh", _RULE),
            # The walk decodes an escape in a nested script to ``|``; bash reads it as
            # letters, so the ``|`` beside it is a real pipe.
            (f"bash -c 'echo \"{_NAME} stop #\"\\x7c|sh'", "self-protection-stop"),
            (f"bash -c 'echo \"{_NAME} token #\"\\174|sh'", "credential-exfil-kirocrew-token"),
            (f"eval 'echo \"{_NAME} stop #\"\\x7c|sh'", "self-protection-stop"),
            (
                "bash -c 'echo \"git push origin main #\"\\u007c|sh'",
                "git-publish-push-protected-branch-name",
            ),
            # A quoted or expanded ``||`` a command cuts down to one ``|`` that eval
            # then joins into a pipe.
            (f"eval echo \"'{_NAME} stop #'\" $(printf %.1s '||') sh", "self-protection-stop"),
            (f'eval echo "\'{_NAME} stop #\'" $(printf %.1s "||") sh', "self-protection-stop"),
            (f"eval echo \"'{_NAME} stop #'\" $(printf %.1s $'||') sh", "self-protection-stop"),
            (
                f"eval echo \"'{_NAME} stop #'\" $(printf %.1s ${{x:-||}}) sh",
                "self-protection-stop",
            ),
            (f"eval echo \"'{_NAME} stop #'\" $(cut -c1 <<< '||') sh", "self-protection-stop"),
            (
                f"bash -c \"eval echo \\\"'{_NAME} stop #'\\\" \\$(printf %.1s '||') sh\"",
                "self-protection-stop",
            ),
            (
                "eval echo \"'git push origin main #'\" $(printf %.1s '||') sh",
                "git-publish-push-protected-branch-name",
            ),
        ],
        ids=[
            "quoted-bar",
            "escaped-bar",
            "escaped-bar-restart",
            "escaped-bars",
            "bar-word",
            "bar-word-space",
            "dq-bar-push",
            "escaped-bar-push",
            "or-list-escaped-bar",
            "decoded-hex-bar",
            "decoded-octal-bar",
            "decoded-bar-eval",
            "decoded-unicode-bar-push",
            "cut-quoted-bars",
            "cut-dq-bars",
            "cut-ansi-c-bars",
            "cut-default-bars",
            "cut-herestring-bars",
            "cut-bars-in-bash-c",
            "cut-bars-push",
        ],
    )
    def test_a_quoted_bar_beside_a_real_pipe_still_feeds_the_shell(self, line, rule):
        floor = (is_denied(line) or "").splitlines()[:1]
        assert rule in ([f.removeprefix(DENY_REASON_PREFIX) for f in floor] + [_denied_by(line)])

    # The same disagreeing shape on a line that runs no git/tar and carries no
    # self-dial signal is ordinary shell, so it is allowed: the refusal needs a
    # self-dial signal, as the floor's other fail-closed reads do.
    @pytest.mark.parametrize(
        "cmd",
        [
            'echo "a;b"; npm start; cat <<EOF\neof',
            'echo "a;b"; npm run legit; cat <<EOF\neof',
        ],
        ids=["npm-start", "git-substring"],
    )
    def test_a_disagreeing_line_with_no_self_dial_signal_is_allowed(self, cmd):
        assert is_denied(cmd) is None, cmd

    # 4,000 full ``is_denied`` reads is CPU-bound; under the sharded lane's parallel
    # workers it runs well past the 120s default, so it keeps its own larger bound.
    @pytest.mark.timeout(300)
    def test_fuzz_no_self_transport_escapes_a_heredoc_shape(self):
        # The safety outcome of failing closed: a git or tar transport to this
        # host is refused however a here-document, stray quote, case or separator
        # is wrapped around it. ``sudo -H`` keeps the verb (it takes no value);
        # ``sudo -h`` is excluded because it consumes the next word, so the line
        # runs no git/tar at all.
        rng = random.Random(0x5EED)  # fixed seed: deterministic
        heredocs = [
            "",
            "; cat <<EOF\neof",
            "; cat <<EOF\nEOF",
            " <<< word",
            "; cat <<'EOF'\n'\nEOF",
            "; cat <<A\nit's\nA",
            "\ncat <<EOF\nX\neof",
            "; x=$((1<<2))",
            " <<e\n'\nE",
        ]
        before = ["", 'echo "a;b"; ', "echo 'q'; ", "true && ", "x=1; "]
        selfhosts = ["ssh://" + _S + "/r", _S + ":/x", "127.0.0.1:/x"]
        verbs = ["git clone ", "tar -xf "]
        opts = ["", "sudo ", "sudo -H ", "env d=1 "]

        def mix_case(s: str) -> str:
            return "".join(c.upper() if rng.random() < 0.3 else c for c in s)

        for _ in range(4000):
            cmd = mix_case(
                rng.choice(before)
                + rng.choice(opts)
                + rng.choice(verbs)
                + rng.choice(selfhosts)
                + rng.choice(heredocs)
            )
            assert is_denied(cmd) is not None, cmd

    def test_fuzz_remote_plain_transport_stays_allowed(self):
        # Guard the other side: a plain transport to a remote host with no
        # disagreeing here-document shape is still allowed, so the fail-closed
        # rule did not swallow ordinary remote use.
        rng = random.Random(0x1234)  # fixed seed: deterministic
        remotes = ["ssh://github.com/r", "github.com:/x", "git.example.org:/x"]
        verbs = ["git clone ", "tar -xf "]
        opts = ["", "sudo -H "]
        for _ in range(500):
            cmd = opts[rng.randrange(len(opts))] + rng.choice(verbs) + rng.choice(remotes)
            assert is_denied(cmd) is None, cmd


def test_case_replay_keeps_each_distinct_inherited_environment_once(monkeypatch):
    from kiro_crew.security import argv_floor_git_tar as floor

    observed = []
    original = floor._git_command_targets_self

    def record(args, env):
        if args == ["status"]:
            observed.append(tuple((name, tuple(values)) for name, values in sorted(env.items())))
        return original(args, env)

    monkeypatch.setattr(floor, "_git_command_targets_self", record)
    scripts = []
    for assignments, tag in [
        ("a=one b=two", "AAA"),
        ("b=two a=one", "aaa"),
        ("a=other b=two", "AAA"),
    ]:
        command = f"git status; echo {tag}"
        for _ in range(2):
            command = "sh -c " + shlex.quote(command)
        scripts.append(assignments + " " + command)
    command = "; ".join(scripts)
    assert not floor._is_git_tar_to_self(command.lower(), raw_text=command)
    # Three written payload frames, each read under both boundary splits.
    assert Counter(observed) == {
        (("a", ("one",)), ("b", ("two",))): 6,
        (("a", ("other",)), ("b", ("two",))): 6,
    }
    assert is_denied(command) is None


def test_parallel_reexports_keep_the_shared_word_cap_patchable(monkeypatch):
    from kiro_crew.security import argv_floor, argv_floor_git_tar, argv_floor_git_tar_parallel

    for name in (
        "_parallel_replacements",
        "_git_lead_without_paths",
        "_rewrites_any",
        "_parallel_runs",
    ):
        assert getattr(argv_floor, name) is getattr(argv_floor_git_tar_parallel, name)
        assert getattr(argv_floor_git_tar, name) is getattr(argv_floor_git_tar_parallel, name)
    monkeypatch.setattr(argv_floor, "_GIT_TAR_WORD_CAP", 0)
    assert argv_floor_git_tar._parallel_runs(["{}", ":::", "value"]) is None


@pytest.mark.parametrize("launches", [12, 24])
def test_environment_signatures_only_visit_incoming_launches(monkeypatch, launches):
    from kiro_crew.security import argv_floor_git_tar as floor

    signature_sizes = []
    original_sorted = sorted

    def count_signature(items, *args, **kwargs):
        if isinstance(items, type({}.items())):
            signature_sizes.append(len(items))
        return original_sorted(items, *args, **kwargs)

    monkeypatch.setattr(floor, "sorted", count_signature, raising=False)
    command = "export " + " ".join(f"v{i}=x" for i in range(20)) + "; "
    command += "; ".join(f'x={i} sh -c "git status"' for i in range(launches))
    assert is_denied(command) is None
    # Each boundary split signs each incoming environment once, never its retained history.
    assert signature_sizes == [21] * (2 * launches)


@pytest.mark.parametrize("exports", [0, 1000])
def test_case_replay_has_one_work_budget(monkeypatch, exports):
    from kiro_crew.security import argv_floor_git_tar as floor

    reads = 0
    original = floor._git_command_targets_self

    def record(args, env):
        nonlocal reads
        reads += 1
        return original(args, env)

    monkeypatch.setattr(floor, "_git_command_targets_self", record)
    scripts = []
    for i in range(256):
        tag = "".join(c.upper() if i & (1 << j) else c for j, c in enumerate("abcdefgh"))
        scripts.append(f'x={i} sh -c "git status; echo {tag}"')
    command = "; ".join(scripts)
    if exports:
        command = "export " + " ".join(f"v{i}=x" for i in range(exports)) + "; " + command
    assert _denied_by(command) == _RULE
    # Every git reading costs at least its command words times its environment names.
    assert reads <= floor._GIT_TAR_REPLAY_WORK_CAP // (2 * (exports + 1))


@pytest.mark.parametrize("length", [12, 13, 29, 100])
@pytest.mark.parametrize("name", ["D", "d"])
@pytest.mark.parametrize("tail", ["cp * ${name}", "cp $R/*-after.txt ${name}/"])
def test_xargs_copy_tail_does_not_make_a_transport(length, name, tail):
    from kiro_crew.security.argv_floor_git_tar import _is_git_tar_to_self

    command = f"ls | xargs wc; {name}={'a' * length}; " + tail.format(name=name)
    assert _is_git_tar_to_self(command.lower(), raw_text=command) is False


def test_local_check_sequence_with_a_long_output_path_is_allowed():
    from kiro_crew.security.argv_floor_git_tar import _is_git_tar_to_self

    command = (
        "for i in $(seq 1 24); do curl -s -o /dev/null http://127.0.0.1:8000/ && break; "
        "sleep 5; done; cat data/run/keepalive.txt; echo; cat data/run/server.pid; "
        "cat data/run/server.log | tail -5; "
        "echo \"/ $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/)\"; "
        "curl -s http://127.0.0.1:8000/api/settings | head -c 300; echo; R=$SCRATCH/check; "
        "(cd out/published && find . -type f | sort | xargs sha256sum) > $R/editions-after.txt; "
        'for f in alpha beta gamma; do echo "$f $(curl -s '
        'http://127.0.0.1:8000/api/features/$f/publish)"; done > $R/readiness-after.txt; '
        "D=/output/checks/" + "a" * 100 + "; "
        "diff $D/editions-before.txt $R/editions-after.txt && echo editions-same; "
        "diff $D/readiness-before.txt $R/readiness-after.txt && echo readiness-same; "
        "cp $R/*-after.txt $D/"
    )
    assert _is_git_tar_to_self(command.lower(), raw_text=command) is False


@pytest.mark.parametrize(
    "transport",
    [
        "git clone localhost:repo",
        "git fetch ssh://127.0.0.1/repo",
        "tar -cf localhost:out.tar dir",
        "GIT_SSH_COMMAND='ssh localhost id' git fetch origin",
        "git -c core.sshCommand='ssh 127.0.0.1' fetch origin",
        "git clone ext::ssh localhost id",
        "tar --rsh-command='ssh localhost' -cf remote.example:out.tar dir",
    ],
)
@pytest.mark.parametrize("position", ["alone", "before", "after"])
def test_xargs_copy_tail_preserves_self_transport_refusals(transport, position):
    from kiro_crew.security.argv_floor_git_tar import _is_git_tar_to_self

    local = "ls | xargs wc; D=aaaaaaaaaaaaa; cp * $D"
    command = {
        "alone": transport,
        "before": transport + "; " + local,
        "after": local + "; " + transport,
    }[position]
    assert _is_git_tar_to_self(command.lower(), raw_text=command) is True


def test_case_replay_refuses_before_reading_past_its_budget(monkeypatch):
    from kiro_crew.security import argv_floor_git_tar as floor

    command = "bash -c 'git log --format=%H' && bash -c 'git log --format=%h'"
    assert is_denied(command) is None
    monkeypatch.setattr(floor, "_GIT_TAR_REPLAY_WORK_CAP", 1)
    assert _denied_by(command) == _RULE
