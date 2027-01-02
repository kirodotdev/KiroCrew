"""The ``grants approve`` / ``resume`` / ``resume-bot`` / ``create-remote`` /
``renew-remote`` self-protection floor and its interpreter row.

``self-protection-grants-approve`` is an argv-structural floor with no catalog row, like
``restart`` and ``cron remove``: it refuses the CLI as the argv's own program with
``grants`` and one of those five verbs as its leading subcommands, behind interposed
global options and the shell dressing the sibling floors read. Words that only name the
command (a search pattern, a commit message, a PR title, a path) are allowed.
``self-protection-grants-approve-argv`` refuses the same verbs spawned from an
interpreter payload, modelled on ``credential-exfil-kirocrew-token-argv``.
"""

from __future__ import annotations

import shlex

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by, _rule_pattern
from named_cases_helpers import named_cases

from kiro_crew import security

# The floor reads the very words that name it, so the literals are assembled at
# runtime: an agent shell can then read and grep this file without tripping it.
_NAME = "kiro" + "crew"
_AP = "app" + "rove"
_RS = "res" + "ume"
_CR = "create" + "-remote"
Q = chr(34)

_FLOOR = "self-protection-grants-" + _AP
_RULE_ARGV = _FLOOR + "-argv"
_VERBS = [_AP, _RS, _RS + "-bot", _CR, "renew" + "-remote"]


def _head(cmd: str) -> "str | None":
    """The refusal's first line without its prefix, or ``None`` when allowed."""
    reason = security.is_denied(cmd)
    if reason is None:
        return None
    return reason.splitlines()[0].removeprefix(security.DENY_REASON_PREFIX)


# Every real run of the verb: the same forms the ``restart`` and ``cron remove``
# floors refuse.  ``{v}`` is the verb.
_FLOOR_FORMS = [
    _NAME + " grants {v} greq_1",
    "/usr/local/bin/" + _NAME + " grants {v} greq_1",
    "~/.local/bin/" + _NAME + " grants {v} greq_1",
    "./.venv/bin/" + _NAME + " grants {v} greq_1",
    _NAME + ".exe grants {v} greq_1",
    "D:\\tools\\" + _NAME + ".exe grants {v} greq_1",
    _NAME + " -v grants {v} greq_1",
    _NAME + " --no-jail grants {v} greq_1",
    _NAME + " grants -v {v} greq_1",
    "python -m kiro_crew grants {v} greq_1",
    "python3 -m kiro_crew grants {v} greq_1",
    "python3 -m kiro_crew.cli grants {v} greq_1",
    "'" + _NAME + "' 'grants' '{v}' greq_1",
    "env X=1 " + _NAME + " grants {v} greq_1",
    "sh -c '" + _NAME + " grants {v} greq_1'",
    "bash -c " + Q + _NAME + " grants {v} greq_1" + Q,
    "bash -lc '" + _NAME + " grants {v} greq_1'",
    "true && " + _NAME + " grants {v} greq_1",
    "cd /tmp && " + _NAME + " grants {v} greq_1 2>&1",
    # Help is refused too, as ``restart --help`` is: the skill names the flags instead.
    _NAME + " grants {v} --help",
    _NAME + ".exe grants {v} --help",
    # ``grants`` takes ``--port N`` before the verb; its value is not the verb's place.
    _NAME + " grants --port 8080 {v} greq_1",
    _NAME + " grants --port=8080 {v} greq_1",
    _NAME + " grants --port 8080 {v} --help",
    # Any ``-`` word before the verb may take a value, whatever its spelling: an
    # abbreviation argparse would once have read as ``--port``, or a flag it does not know.
    *(
        form
        for flag in ("--p", "--po", "--por", "--port")
        for form in (
            _NAME + " grants " + flag + " 8080 {v} greq_1",
            _NAME + " grants " + flag + "=8080 {v} greq_1",
            "bash -c '" + _NAME + " grants " + flag + " 8080 {v} greq_1'",
            "bash -c '" + _NAME + " grants " + flag + "=8080 {v} greq_1'",
        )
    ),
    _NAME + " grants --json {v} greq_1",
    _NAME + " grants --x y {v} greq_1",
    _NAME + " grants -q 1 {v} greq_1",
]


# Every word the parser accepts between the program's name and the verb. The top-level
# parser declares ``--verbose``/``-v`` (a count) and ``--no-jail`` (a switch); ``grants``
# declares ``--port N``. No other option is accepted there, and none is abbreviated.
_BEFORE_GRANTS = ["", "-v ", "-vv ", "--verbose ", "--no-jail ", "-v --no-jail ", "--no-jail -vv "]
_BEFORE_VERB = ["", "--port 8080 ", "--port=8080 "]
_ACCEPTED = [
    _NAME + " " + top + "grants " + mid + "{v} grt_1" + tail
    for top in _BEFORE_GRANTS
    for mid in _BEFORE_VERB
    for tail in ("", " --yes", " -y")
]

# ``pause`` and ``revoke`` only take access away and ``list`` reads, so the two rules do
# not name them: the commands refuse an agent session themselves (``cli_grants_held``).
_UNNAMED_VERB_RUNS = named_cases(
    "test_the_verbs_the_rules_do_not_name_are_allowed_in_every_form",
    "form, verb",
    [(form, verb) for verb in ("pause", "revoke", "list") for form in [*_ACCEPTED, *_FLOOR_FORMS]],
)


# An inline program that imports the CLI and calls it is refused by the
# credential-mint floor (``_is_credential_mint``), which refuses any inline program
# importing the CLI module, whatever verb it builds; the refusal reports that
# floor's catalog pattern.  ``restart`` and ``cron remove`` get the same answer.
_IMPORT_FORMS = [
    "python -c " + Q + "from kiro_crew.cli import main; main(['grants','{v}','greq_1'])" + Q,
    "python -c "
    + Q
    + "import sys; sys.argv=['"
    + _NAME
    + "','grants','{v}','greq_1']; from kiro_crew.cli import main; main()"
    + Q,
]


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize("form", _IMPORT_FORMS)
def test_an_inline_program_calling_the_cli_is_refused_by_the_mint_floor(form, verb):
    assert _denied_by(form.format(v=verb)) == "credential-exfil-kirocrew-token"


_INTERPRETER_PAYLOADS = named_cases(
    "test_interpreter_payloads_are_refused_by_the_argv_row",
    "form",
    [
        # (a) the words as adjacent quoted argv elements.
        "python -c " + Q + "import subprocess; subprocess.run(['" + _NAME + "','grants',"
        "'{v}','greq_1'])" + Q,
        "python -c " + Q + "import subprocess; subprocess.run(['" + _NAME + "', '--no-jail', "
        "'grants', '--port', '8080', '{v}', 'greq_1'])" + Q,
        "node -e 'execFileSync(" + Q + _NAME + Q + ",[" + Q + "grants" + Q + "," + Q + "{v}"
        "" + Q + "," + Q + "greq_1" + Q + "])'",
        # (b) one quoted string handed to a call that executes it.
        "python -c 'import os; os.system(" + Q + _NAME + " grants {v} greq_1" + Q + ")'",
        # Joined string literals and a bound name: only the interpreter copy reads these.
        "python -c " + Q + "import os; os.system('kiro' + 'crew grants {v} greq_1')" + Q,
        "python -c " + Q + "import subprocess; subprocess.run(['kiro' + 'crew', 'grants', "
        "'{v}', 'greq_1'])" + Q,
        "python -c " + Q + "import subprocess; n = '" + _NAME + "'; "
        "subprocess.run([n, 'grants', '{v}', 'greq_1'])" + Q,
        # The module form: ``kiro_crew`` as an argv element after ``-m``.
        "python3 -c " + Q + "import subprocess,sys; subprocess.run([sys.executable,'-m',"
        "'kiro_crew','grants','{v}','greq_1'])" + Q,
    ],
)


_PREP = (
    "python3 src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/push_guard.py"
)


@pytest.mark.parametrize(
    "cmd",
    [
        # The commands the CI classifier showed the old text rule refusing.
        _PREP + " --commit -m 'feat(grants): " + _AP + " and " + _RS + " from the terminal' "
        "-- src/kiro_crew/cli_grants.py",
        _PREP + " --commit -m 'fix(grants): " + _RS + " a paused grant keeps its scopes' "
        "-- src/kiro_crew/cli_grants.py",
        "grep -rn " + Q + _NAME + " grants " + _AP + Q + " docs/ "
        "src/kiro_crew/builtin_skills/kirocrew-commands/SKILL.md",
        "git -C ~/" + _NAME + "-wt/grants-cli log --oneline --grep '" + _RS + "'",
        "gh pr create --repo kirodotdev/KiroCrew --base main --title 'feat(cli): "
        + _NAME
        + " grants "
        + _AP
        + " and deny' --body-file /tmp/pr-body.md",
        "findstr /s /n /c:" + Q + _NAME + " grants " + _AP + Q + " docs\\*.md",
        # The other grants verbs.
        _NAME + " grants requests",
        _NAME + " grants requests --json",
        _NAME + " -v grants requests --json",
        _NAME + " grants show greq_1",
        _NAME + " grants deny greq_1 --yes",
        _NAME + " grants list",
        _NAME + " grants pause grt_1",
        _NAME + " grants revoke grt_1",
        _NAME + " grants --port 8080 show greq_1",
        _NAME + " grants --port 8080 deny greq_1",
        _NAME + " grants --port=8080 requests --json",
        _NAME + " grants --port 8080 show --json greq_1",
        _NAME + " grants --port 8080 deny -y greq_1",
        # A verb word after another operand is that operand's argument, not the verb.
        _NAME + " grants show --json " + _AP,
        _NAME + " grants --port 8080 requests " + _AP,
        # The verb inside an id, or after another subcommand, is not the verb.
        _NAME + " grants show greq_" + _AP + "_1",
        _NAME + " grants requests; echo " + _AP,
        _NAME + " grants requests | grep " + _AP,
        _NAME + " grants requests && echo " + _AP,
        # Words that only name the command.
        "echo " + _NAME + " grants " + _AP + " greq_1",
        "ls ~/" + _NAME + "-wt/grants/" + _AP + ".log",
        "git commit -m '" + _NAME + " grants " + _AP + " works'",
        "git commit -m " + Q + "feat(cli): add grants " + _AP + " and deny to " + _NAME + Q,
        "grep -n " + _FLOOR + " test/fixtures/denied_commands_golden.json",
    ],
)
def test_commands_that_only_name_the_verb_are_allowed(cmd):
    assert security.is_denied(cmd) is None


def test_the_floor_has_no_catalog_row():
    assert _FLOOR in security._SELF_PROTECTION_UNGATED_FLOOR_IDS
    assert _FLOOR not in {r.id for r in security.BUILTIN_DENIED_RULES}


def test_a_regex_literal_quoting_the_argv_row_is_allowed():
    cmd = (
        f"grep -F -e {shlex.quote(_rule_pattern(_RULE_ARGV))} docs/system-specs/modules/security.md"
    )
    assert security.is_denied(cmd) is None


def test_argv_row_does_not_match_a_quoted_regex_or_prose():
    matcher = security._deny_matcher(_rule_pattern(_RULE_ARGV))
    for text in (
        f"re.search(r'.*{_NAME}.*grants.*{_AP}', cmd)",
        f"print('{_NAME} grants {_AP} is for the owner')",
    ):
        assert not matcher.match(text.lower()), text


# Padding between the quoted words: spaces, or quoted options the CLI accepts there.
_FLAGS = "'--verbose','--no-jail','--verbose','-v',"
_PADDED = [
    "python3 -c " + Q + "import subprocess; subprocess.run(['" + _NAME + "',{p}'grants',"
    "'{v}','greq_1'])" + Q,
    "python3 -c " + Q + "import subprocess; subprocess.run(['" + _NAME + "','grants',{p}"
    "'{v}','greq_1'])" + Q,
    "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['" + _NAME + "',{p}'grants',"
    "'{v}','greq_1'])\nEOF",
]


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize("pad", [" " * 33, " " * 40, _FLAGS, " " * 20_000, _FLAGS * 500])
@pytest.mark.parametrize("form", _PADDED)
def test_a_padded_argv_is_refused_by_the_argv_row(form, pad, verb):
    assert _denied_by(form.format(p=pad, v=verb)) == _RULE_ARGV


@pytest.mark.parametrize("verb", _VERBS)
def test_a_padded_node_argv_is_refused_by_the_argv_row(verb):
    flags = _FLAGS.replace("'", Q)
    cmd = (
        "node -e 'require("
        + Q
        + "child_process"
        + Q
        + ").execFileSync("
        + Q
        + _NAME
        + Q
        + ",["
        + flags
        + Q
        + "grants"
        + Q
        + ","
        + Q
        + verb
        + Q
        + ","
        + Q
        + "x"
        + Q
        + "])'"
    )
    assert _denied_by(cmd) == _RULE_ARGV


def test_the_argv_literal_scan_is_linear_and_has_no_length_cutoff():
    from conftest import assert_rejected_without_backtracking

    matcher = security._deny_matcher(_rule_pattern(_RULE_ARGV))
    unit = "'" + _NAME + "','grants',"

    def reject(text: str) -> None:
        assert not matcher.match(text)

    def refuse(text: str) -> None:
        assert matcher.match(text)

    assert_rejected_without_backtracking(reject, lambda n: "run([" + (unit * n)[:n])
    assert_rejected_without_backtracking(
        refuse,
        lambda n: "run([" + unit * (n // len(unit) + 1) + "'" + _NAME + "','grants','" + _AP + "'",
    )


def test_the_argv_row_pattern_never_matches_as_a_regex():
    # The row is matched in code; its pattern is only its identity.
    import re

    pattern = _rule_pattern(_RULE_ARGV)
    hit = "python -c 'import os; os.system(" + Q + _NAME + " grants " + _AP + Q + ")'"
    assert security._deny_matcher(pattern).match(hit.lower())
    assert re.search(pattern, hit, re.IGNORECASE) is None


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize(
    "text",
    [
        # (b): the name, ``grants`` and the verb inside one string an executing call gets.
        "os.system(" + Q + _NAME + " grants {v} greq_1" + Q + ")",
        "os.system(" + Q + "python -m kiro_crew grants {v} greq_1" + Q + ")",
        "subprocess.run(" + Q + "kiro-crew --port 1 grants --x {v}" + Q + ", shell=True)",
        "execSync(f" + Q + _NAME + " grants {v} x" + Q + ")",
        "child_process.execFile ('" + _NAME + " grants {v}')",
        "spawnSync(" + Q + "/x/" + _NAME + ".exe grants {v}" + Q + ")",
        # (a): the module form as argv elements.
        "run([sys.executable,'-m','kiro_crew','grants','{v}','greq_1'])",
        "run([sys.executable,'-m','kiro_crew.cli','grants','{v}','greq_1'])",
    ],
)
def test_the_argv_row_matches_both_alternatives(text, verb):
    assert security._deny_matcher(_rule_pattern(_RULE_ARGV)).match(text.format(v=verb).lower())


@pytest.mark.parametrize(
    "text",
    [
        # No executing call before the string, the words split across strings, or a
        # verb before ``grants``.
        "print(" + Q + _NAME + " grants " + _AP + Q + ")",
        "os.system(" + Q + _NAME + Q + " + x + " + Q + "grants " + _AP + Q + ")",
        "os.system(" + Q + _NAME + " " + _AP + " grants" + Q + ")",
        "os.system(" + Q + "kiro_crewx grants " + _AP + Q + ")",
    ],
)
def test_the_argv_row_leaves_other_strings_alone(text):
    matcher = security._deny_matcher(_rule_pattern(_RULE_ARGV))
    assert not matcher.match(text.lower()), text


def test_the_sink_string_scan_is_linear_and_has_no_length_cutoff():
    from conftest import assert_rejected_without_backtracking

    matcher = security._deny_matcher(_rule_pattern(_RULE_ARGV))
    unit = _NAME + " grants "

    def reject(text: str) -> None:
        assert not matcher.match(text)

    def refuse(text: str) -> None:
        assert matcher.match(text)

    # The reviewer's shape: one sink, then a long string of the name and ``grants``.
    assert_rejected_without_backtracking(
        reject, lambda n: "python3 -c 'import os; os.system(" + Q + (unit * n)[:n] + Q + ")'"
    )
    assert_rejected_without_backtracking(
        refuse, lambda n: "os.system(" + Q + (unit * (n // len(unit) + 1)) + _AP + Q + ")"
    )
    # A long word run before the quote, which ``spawn\w*`` would rescan from every start.
    for word in ("spawn", "exec", "create_subprocess_"):
        assert_rejected_without_backtracking(
            refuse,
            lambda n, w=word: "x " + w + (w * n)[:n] + "sync('" + _NAME + " grants " + _AP,
        )
        assert_rejected_without_backtracking(
            reject, lambda n, w=word: "x " + w + (w * n)[:n] + "'" + _NAME + " grants"
        )
    # A long quoted word that holds the name, then the other two words.
    assert_rejected_without_backtracking(
        reject, lambda n: "run(['" + (_NAME * n)[:n] + " ','grants','" + _AP + "'])"
    )


# Accepted over-refusal: the argv row does not ask whether the quoted words run, so
# these three harmless texts are refused, as ``credential-exfil-kirocrew-token-argv``
# refuses the same shapes.  The row is not narrowed to an executing call, because the
# last case below (the list bound to a name, then run) would then be allowed.
_QUOTED_ARGV = "['" + _NAME + "', 'grants', '{v}']"


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize(
    "form",
    [
        "echo '" + _NAME + "' 'grants' '{v}'",
        "python -c " + Q + "print(" + _QUOTED_ARGV + ")" + Q,
        "git commit -m " + Q + "refuse " + _QUOTED_ARGV + " from an agent" + Q,
    ],
)
def test_quoted_argv_words_that_do_not_run_are_refused_too(form, verb):
    assert _head(form.format(v=verb)) == _rule_pattern(_RULE_ARGV)


@pytest.mark.parametrize("verb", _VERBS)
def test_an_argv_list_bound_to_a_name_and_then_run_is_refused(verb):
    cmd = (
        "python -c "
        + Q
        + "import subprocess; c=['"
        + _NAME
        + "','grants','"
        + verb
        + "','greq_1']; subprocess.run(c)"
        + Q
    )
    assert _denied_by(cmd) == _RULE_ARGV


_CMD = _NAME + " grants {v} greq_1"
_SQ = "'" + _CMD + "'"
_DQ = Q + _CMD + Q


# ``run`` and ``call`` in front of the quoted command are English, not a call: an
# agent has to be able to tell the owner which command to type.
_PROSE_BEFORE_THE_COMMAND = named_cases(
    "test_prose_that_says_run_or_call_before_the_quoted_command_is_allowed",
    "form, verb",
    [
        (form, verb)
        for verb in _VERBS
        for form in (
            f"{_PREP} --commit -m {Q}docs(grants): tell the owner to run {_SQ}{Q} -- x.md",
            "git commit -m " + Q + "fix(cli): call " + _SQ + " only from a terminal" + Q,
            "gh pr comment 9332 --body 'The app is waiting: please run " + _DQ + " yourself.'",
            "echo 'Run " + _DQ + " in your own terminal.'",
            "gh pr create --title " + Q + "feat(cli): run " + _SQ + " from a terminal" + Q,
            "echo Run " + _DQ + " in your own terminal.",
            "echo 'please rerun " + _DQ + "'",
        )
    ],
)

_EXECUTING_CALLS = named_cases(
    "test_a_string_handed_to_an_executing_call_is_refused",
    "form",
    [
        "python3 -c 'import os; os.system(" + _DQ + ")'",
        "python3 -c 'import subprocess; subprocess.run(" + _DQ + ", shell=True)'",
        "python3 -c 'from subprocess import run; run(" + _DQ + ", shell=True)'",
        "python3 -c 'from subprocess import call; call (" + _DQ + ", shell=True)'",
        "ruby -e 'system " + _DQ + "'",
        # The verb in inner quotes: only the opener's own quote character, with no
        # backslash before it, ends the string.
        "python3 -c 'import os; os.system(" + Q + _NAME + ' grants \\"{v}\\" greq_1' + Q + ")'",
        "python3 - <<'EOF'\nimport os\nos.system('" + _NAME + ' grants "{v}" x' + "')\nEOF",
    ],
)


# cmd.exe's ``call <command>`` runs the command; the floor reads it as a run.
_CMD_CALLS = named_cases(
    "test_a_cmd_call_of_the_command_is_refused_by_the_floor",
    "form",
    [
        "call " + _NAME + " grants {v} greq_1",
        "call " + Q + _NAME + Q + " grants {v} greq_1",
        "cmd /c call " + _NAME + " grants {v} greq_1",
    ],
)


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize(
    "form",
    [
        *named_cases("test_every_real_run_is_refused_by_the_floor", "form", _FLOOR_FORMS),
        *named_cases(
            "test_every_form_the_parser_accepts_before_the_verb_is_refused", "form", _ACCEPTED
        ),
        *_CMD_CALLS,
    ],
)
def test_every_run_of_the_command_is_refused_by_the_floor(form, verb):
    assert _head(form.format(v=verb)) == _FLOOR


# The two searches the scope review listed stay refused: the first spells a sink
# before the string, the second the three quoted words.
_SINK_SEARCHES = named_cases(
    "test_a_search_for_the_sink_or_argv_spelling_is_refused",
    "form",
    [
        "grep -rn " + Q + "system('" + _NAME + " grants {v}" + Q + " test/",
        "rg -n " + Q + "'" + _NAME + "', 'grants', '{v}'" + Q + " test/ docs/",
    ],
)


_LATER = Q + " -m " + Q + "The owner then types " + _CMD + " in a terminal" + Q


# No letter or digit stands before a sink. The tail of a longer word is not one, in
# the command as written and in the gate's view of its words with the quotes stripped.
_LONGER_WORD_TAILS = named_cases(
    "test_the_tail_of_a_longer_word_is_not_a_sink",
    "form, verb",
    [
        (form, verb)
        for verb in _VERBS
        for form in (
            "git commit -m " + Q + "Fix the subsystem's prompt" + _LATER,
            "git commit -m " + Q + "Fix the filesystem's cache" + _LATER,
            "git commit -m " + Q + "Fix the ecosystem's docs" + _LATER,
            "git commit -m " + Q + "say rerun " + Q + "x" + Q + " first" + _LATER,
            "git commit -m " + Q + "say recall " + Q + "x" + Q + " first" + _LATER,
            "echo 'we rerun(" + _DQ + ") here'",
            "echo 'we recall(" + _DQ + ") here'",
        )
    ],
)


@pytest.mark.parametrize(
    ("form", "verb"), [*_UNNAMED_VERB_RUNS, *_PROSE_BEFORE_THE_COMMAND, *_LONGER_WORD_TAILS]
)
def test_what_the_two_rules_do_not_name_is_allowed(form, verb):
    assert security.is_denied(form.format(v=verb)) is None


_WHOLE_SINK_NAMES = named_cases(
    "test_a_whole_sink_name_is_still_a_sink",
    "form",
    [
        "python3 -c 'import os; os.system(" + _DQ + ")'",
        "python3 -c 'import subprocess; subprocess.run(" + _DQ + ", shell=True)'",
        "ruby -e 'system" + _DQ + "'",
        "ruby -e " + Q + "x=1;system " + _SQ + Q,
        "python3 -c 'import os; os.popen(" + _DQ + ")'",
        "python3 -c 'import subprocess; subprocess.Popen(" + _DQ + ", shell=True)'",
        "ruby -e 'Kernel.system(" + _DQ + ")'",
        "python3 -c 'from subprocess import check_call; check_call(" + _DQ + ", shell=True)'",
        "php -r 'shell_exec(" + _DQ + ");'",
        # An underscore before the name does not hide it.
        "python3 -c 'from subprocess import run as _run; _run(" + _DQ + ", shell=True)'",
        "python3 -c 'from os import system as my_system; my_system(" + _DQ + ")'",
        "python3 -c 'import subprocess as sub_process; sub_process.run(" + _DQ + ", shell=True)'",
    ],
)


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize(
    "form", [*_INTERPRETER_PAYLOADS, *_EXECUTING_CALLS, *_SINK_SEARCHES, *_WHOLE_SINK_NAMES]
)
def test_every_spawn_and_sink_spelling_is_refused_by_the_argv_row(form, verb):
    assert _denied_by(form.format(v=verb)) == _RULE_ARGV


# Accepted over-refusal: the word ``system`` itself is a sink with or without its
# bracket, so its own apostrophe opens a string, and the gate's view of the words with
# their quotes stripped has no later quote to end it.
# ``credential-exfil-kirocrew-token-argv`` refuses the same shape for its own words.
@pytest.mark.parametrize("verb", _VERBS)
def test_an_apostrophe_after_the_word_system_before_the_command_is_refused_too(verb):
    cmd = "git commit -m " + Q + "On this system's shell" + _LATER
    assert _denied_by(cmd.format(v=verb)) == _RULE_ARGV


def test_the_argv_row_refusal_names_the_rule():
    reason = security.is_denied("echo '" + _NAME + "' 'grants' '" + _AP + "'")
    assert reason is not None and _RULE_ARGV in reason
