"""The always-on rm floor and self floors read a word the way bash expands it.

bash expands a brace group first, then substitutions, and a case-insensitive file system
runs ``RM`` as ``rm``. So a glued substitution that prints nothing (``$HOME$()``), a brace
group (``{~,}``) or an upper-case program word passes no floor its plain spelling meets.
Each shape below is paired with that plain spelling, judged by the floors alone.
"""

from __future__ import annotations

import pytest

from kiro_crew import security
from kiro_crew.security import shell_normalizer


def _rule(command: str, **kwargs: object) -> "str | None":
    refusal = security.is_denied(command, denied_regexes=[], **kwargs)
    return None if refusal is None else refusal.splitlines()[0].rsplit(": ", 1)[-1]


_HOME = "local-destructive-rm-wipe-home"
_ROOT = "local-destructive-rm-wipe-root"


@pytest.mark.parametrize(
    ("shape", "plain", "rule"),
    [
        # a glued substitution that may print nothing
        ("rm -rf ~/$()", "rm -rf ~/", _HOME),
        ("rm -rf $HOME$()", "rm -rf $HOME", _HOME),
        ('rm -rf "$HOME"$()', 'rm -rf "$HOME"', _HOME),
        ("rm -rf $HOME/$(true)", "rm -rf $HOME/", _HOME),
        ("rm -rf ~/*$()", "rm -rf ~/*", _HOME),
        ("rm -rf /*$()", "rm -rf /*", _ROOT),
        ("r$()m -rf ~", "rm -rf ~", _HOME),
        ("r$(true)m -rf ~", "rm -rf ~", _HOME),
        ("r`:`m -rf /", "rm -rf /", _ROOT),
        ("rm -rf $(printf /)", "rm -rf /", _ROOT),
        ("rm -rf `printf '%s' ~`", "rm -rf ~", _HOME),
        ("rm -r$()f ~", "rm -rf ~", _HOME),
        # a substitution that prints the target
        ("rm -rf $(echo ~)", "rm -rf ~", _HOME),
        ("rm -rf `echo /`", "rm -rf /", _ROOT),
        # a brace group
        ("rm -rf {~,}", "rm -rf ~", _HOME),
        ("rm -rf {~,}/", "rm -rf ~/", _HOME),
        ("rm -rf {/,}*", "rm -rf /*", _ROOT),
        ("r{m,} -rf ~", "rm -rf ~", _HOME),
        # case
        ("RM -rf ~", "rm -rf ~", _HOME),
        ("RM -rf /", "rm -rf /", _ROOT),
        ("R$()M -rf ~", "rm -rf ~", _HOME),
        # read out even after a leading ~, which bash keeps literal: over-refused on purpose
        ("rm -rf ~$(true)", "rm -rf ~", _HOME),
        ("rm -fr ~$()/", "rm -fr ~/", _HOME),
        ("rm -rf $(echo $HOME)", "rm -rf $HOME", _HOME),
        ("rm -rf $(echo ${HOME}/)", "rm -rf ${HOME}/", _HOME),
        ("r$(printf '')m -rf ~", "rm -rf ~", _HOME),
        ("R$(true)M -rf ~", "rm -rf ~", _HOME),
        ("/bin/RM -rf ~", "/bin/rm -rf ~", _HOME),
        ("SUDO rm -rf ~", "sudo rm -rf ~", _HOME),
        ("bash -c 'RM -rf ~'", "bash -c 'rm -rf ~'", _HOME),
    ],
)
def test_the_rm_floor_reads_the_expanded_word(shape, plain, rule):
    assert _rule(plain) == rule
    assert _rule(shape) == rule, shape


@pytest.mark.parametrize(
    ("shape", "plain", "rule"),
    [
        ("kirocrew restart$()", "kirocrew restart", "self-protection-restart"),
        ("kirocrew {restart,}", "kirocrew restart", "self-protection-restart"),
        ("kirocrew re{start,}", "kirocrew restart", "self-protection-restart"),
        ("kirocrew stop$()", "kirocrew stop", "self-protection-stop"),
        ("kirocrew update$()", "kirocrew update", "self-protection-update"),
        (
            "kirocrew gateway restart$()",
            "kirocrew gateway restart",
            "self-protection-gateway-restart",
        ),
        ("kirocrew cron remove$() x", "kirocrew cron remove x", "self-protection-cron-remove"),
        ("bash -c 'kirocrew restart$()'", "bash -c 'kirocrew restart'", "self-protection-restart"),
        ("nohup kirocrew stop$() &", "nohup kirocrew stop &", "self-protection-stop"),
        ("kill $(pidof kiro{,}crew)", "kill $(pidof kirocrew)", "self-protection-kill"),
        ("kill $(pgrep -f kiro{c..c}rew)", "kill $(pgrep -f kirocrew)", "self-protection-kill"),
        ("pkill -f kiro{c..c}rew", "pkill -f kirocrew", "self-protection-kill"),
    ],
)
def test_the_self_floors_read_the_expanded_word(shape, plain, rule):
    assert _rule_default(plain) == rule
    assert _rule_default(shape) == rule, shape


def _rule_default(command: str) -> "str | None":
    """The self-protection kill floor is row-backed, so it is judged with the shipped rows."""
    refusal = security.is_denied(command)
    if refusal is None:
        return None
    for line in refusal.splitlines():
        if line.startswith("Refusal diagnostic: rule="):
            return line.split("rule=", 1)[1].split()[0]
    return refusal.splitlines()[0].rsplit(": ", 1)[-1]


def test_an_empty_substitution_goes_before_the_wrapper_strip():
    assert shell_normalizer._normalize_operand("restart$()") == "restart"
    assert shell_normalizer._normalize_operand("'restart$()'") == "restart"
    assert shell_normalizer._normalize_operand("(restart)") == "restart"


@pytest.mark.parametrize(
    "command",
    [
        # a substitution that is a word of its own, or inside double quotes, is a real path
        "rm -rf $(mktemp -d)",
        "rm -rf $(go env GOCACHE)/*",
        "rm -rf `go env GOMODCACHE`/*",
        "rm -rf $(pip cache dir)/*",
        'rm -rf $(cygpath -u "$TEMP")/*',
        "rm -rf $(printf '%s/.cache' ~)",
        # a quoted or escaped brace is literal
        "rm -rf '/{,archive}'",
        "rm -rf \\{~,}",
        "SUDO -l rm -rf ~",
        # a printed quoted word is literal text, and only one line is read
        "rm -rf $(printf %s '~')",
        "rm -rf $(echo ./build\ncd /)",
        "x=`git -C r rev-parse HEAD` || exit 1; rm -rf ./build",
        'rm -rf "$(go env GOCACHE)"/*',
        'rm -rf "$HOME/$(basename "$PWD")"',
        "rm -rf ~/{a,b}",
        "rm -rf {a,b}",
        "echo {restart,}",
        "kirocrew {status,}",
        "kirocrew status$()",
        "RM -rf ./build",
    ],
)
def test_a_command_the_plain_spelling_allows_stays_allowed(command):
    assert _rule(command) is None, command


def test_a_brace_in_an_assignment_value_stays_literal():
    # bash expands no brace in an assignment's value, nor in what the variable reads
    assert _rule_default('name=kiro{,}crew; killall "$name"') is None
    assert _rule_default("killall kiro{,}crew") == "self-protection-kill"


def test_a_long_argument_list_keeps_the_expanded_target():
    files = " ".join(f"f{n}" for n in range(300))
    assert _rule(f"rm -rf {files} {{~,}}") == _HOME


@pytest.mark.parametrize(
    ("command", "rule"),
    [
        # repeated alternatives stay small, so stacked groups pass no cap
        ("rm -rf {~,}{,}{,}{,}{,}{,}{,}{,}{,}", _HOME),
    ],
)
def test_the_rm_floor_reads_a_large_brace_product(command, rule):
    assert _rule(command) == rule, command


@pytest.mark.parametrize(
    "command",
    [
        "killall kiro{,}{,}{,}{,}{,}{,}{,}{,}{,}crew",
        # a NAME= word after the program word is an argument bash brace-expands
        "pkill -f x=\\|kiro{,}crew",
        "a={1,2} pkill -f kiro{,}crew",
    ],
)
def test_the_kill_floor_reads_braces_past_the_assignment_position(command):
    assert _rule_default(command) == "self-protection-kill", command


@pytest.mark.parametrize(
    "command",
    [
        "git -C $(echo $HOME)/project status",
        "ls $(printf %s $HOME/src)",
        "echo $(echo $HOME)",
    ],
)
def test_a_read_out_frame_keeps_the_git_tar_walks_paired(command):
    from kiro_crew.security import argv_floor

    assert not argv_floor._is_git_tar_to_self(command.lower(), raw_text=command), command


@pytest.mark.parametrize(
    ("shape", "rule"),
    [
        # the program word, with its substitutions and parameters dropped, spells rm
        ('r"$(true)"m -rf ~', _HOME),
        ("r$(printf %s)m -rf ~", _HOME),
        ("r$(echo -n)m -rf ~", _HOME),
        ("r$(true; true)m -rf ~", _HOME),
        ("r${x}m -rf ~", _HOME),
        # a quoted word a printf prints
        ("rm -rf $(printf '/')", _ROOT),
        ('rm -rf $(printf %s "$HOME")', _HOME),
    ],
)
def test_the_rm_floor_reads_the_program_word_without_its_substitutions(shape, rule):
    assert _rule(shape) == rule, shape


@pytest.mark.parametrize(
    ("shape", "rule"),
    [
        ("kiro$(true)crew restart", "self-protection-restart"),
        ('kiro"$(true)"crew stop', "self-protection-stop"),
    ],
)
def test_the_self_floors_read_the_program_word_without_its_substitutions(shape, rule):
    assert _rule_default(shape) == rule, shape


@pytest.mark.parametrize(
    "command",
    [
        "$EDITOR notes.md",
        '"$(which python3)" -m pip install requests',
        "$PYTHON -m pytest -q test/test_x.py",
        "${CC:-gcc} -o app main.c",
        '$SHELL -c "echo hi"',
        '"$VIRTUAL_ENV/bin/pip" install -e .',
        "$HOME/.local/bin/uv sync",
        '"$(git rev-parse --show-toplevel)/scripts/test.sh"',
        "$(npm bin)/eslint src",
        '"$JAVA_HOME/bin/java" -version',
        "$GOPATH/bin/golangci-lint run",
        'rm -rf "$(mktemp -d)"',
        "rm -rf $(go env GOCACHE)/*",
        'rm -rf "$(pip cache dir)"/*',
        "rm -f $(git ls-files -d)",
        "rm -rf build-$(uname -m)",
        'rm -f "$(basename "$f").bak"',
        'rm -rf "$TMPDIR/run-$(date +%s)"',
        "rm -rf `git rev-parse --show-toplevel`/dist",
        'rm -f $(find . -name "*.pyc")',
    ],
)
def test_a_daily_command_with_a_substitution_stays_allowed(command):
    assert _rule(command) is None, command


def test_the_read_out_walks_the_quote_states_once(monkeypatch):
    """Many spans cost one quote walk, so a long line stays linear on the event loop."""
    from kiro_crew.security import shell_commands, shell_normalizer_walk

    calls = 0
    real = shell_normalizer_walk._quote_states

    def counted(text):
        nonlocal calls
        calls += 1
        return real(text)

    monkeypatch.setattr(shell_normalizer_walk, "_quote_states", counted)
    for command in ("`:`" * 300, "a" + "$(x)" * 300, "`:` $(x) " * 150):
        calls = 0
        shell_commands.substitutions_read_out(command)
        assert calls == 1, command[:20]


@pytest.mark.parametrize(
    ("shape", "rule"),
    [
        # a parameter, backtick or ANSI-C quote in the program word, past launchers and shells
        ('exec r"$(true)"m -rf ~', _HOME),
        ("sh -c 'r\"$(true)\"m -rf ~'", _HOME),
        ('r"`true`"m -rf ~', _HOME),
        ("r$'\\x6d' -rf ~", _HOME),
        ("kiro${x}crew stop", "self-protection-stop"),
        ("KIRO${x}CREW stop", "self-protection-stop"),
        ("sudo kiro${x}crew stop", "self-protection-stop"),
        ("sudo -u root kiro${x}crew stop", "self-protection-stop"),
        ("nice -n 5 kiro${x}crew stop", "self-protection-stop"),
        ("bash -c 'kiro${x}crew restart'", "self-protection-restart"),
        # the same in the subcommand word
        ("kirocrew st${x}op", "self-protection-stop"),
        ('kirocrew "$(true)"stop', "self-protection-stop"),
        ('kirocrew re"$(true)"start', "self-protection-restart"),
    ],
)
def test_the_floors_read_a_bare_program_and_subcommand_word(shape, rule):
    assert _rule_default(shape) == rule, shape


@pytest.mark.parametrize(
    "command",
    ["kirocrew status", 'kirocrew chat -m "$(cat notes.md)"', "sudo $EDITOR /etc/hosts"],
)
def test_a_bare_word_reading_leaves_other_commands_allowed(command):
    assert _rule_default(command) is None, command


@pytest.mark.parametrize(
    "command",
    [
        # a word past the expansion cap keeps its literal reading: no protected target
        "rm -rf build/{a..z}{a..z}",
        "rm -rf build/{0..9}{0..9}{0..9}",
        "rm -rf .pytest-shards/{1..20}-{1..20}",
        'rm -rf "$TMPDIR"/kc-e2e-{a..z}{a..z}',
    ],
)
def test_a_large_brace_cleanup_stays_allowed(command):
    assert _rule(command) is None, command


def test_many_literal_groups_keep_the_brace_read_linear():
    """A word of thousands of groups is not expanded group by group: it keeps its
    literal reading, so the brace view adds nothing."""
    from kiro_crew.security import shell_commands

    word = "./build" + "{}" * 5000 + "{,}" * 3300
    assert shell_commands.brace_expanded(f"rm -rf {word}", str.split) is None


@pytest.mark.parametrize(
    ("command", "rule"),
    [
        # an apostrophe inside double quotes after a substitution opens no single quote
        ('echo "$(date) it\'s"; rm -rf $HOME$()', _HOME),
        ('git commit -m "$(cat msg) don\'t"; r$(true)m -rf ~', _HOME),
    ],
)
def test_a_span_after_a_quoted_substitution_is_read(command, rule):
    assert _rule(command) == rule, command


def test_a_subcommand_reading_keeps_option_values_and_nested_spans():
    # an option's value is message data: its ``;`` starts no command
    assert _rule("kirocrew chat --message=$'Explain this sequence: cd /tmp; rm -rf ~'") is None
    # a span's own command does not shift the outer word's edit
    for tail in ("", "; echo hi", " && ls"):
        command = 'kirocrew re"$(t${x}rue)"start' + tail
        assert _rule_default(command) == "self-protection-restart", command
