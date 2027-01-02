"""Gate shapes stay linear on long whitespace runs and keep their verdicts.

The gate reads the four command-position rows with a skip after their opener that
leaves out the newline (each row's own text is unchanged), and the git-publish floor
and the product-import reader skip whitespace after their own opener the same way: a
newline is itself an opener. The decoder-literal reader's whitespace is optional as
a unit with the parens, a function definition keeps one whitespace run in one place,
a ``name()`` definition starts only where a word starts, the read-only
classifier splits a command on its separators alone, and the ``%`` format reader
gives each zero of a format spec and each space after ``%`` one reading.
The two readers of a brace group (the read-only classifier's expansion check and the
git-publish floor's glue check) keep the comma and the ``..`` out of the class in
front of them, so each brace alternative cuts a group in one place. The star over a
group's plain characters and single dots is possessive, and one search of ``{`` then
100,000 characters (letters, ``.a`` pairs or spaces) peaks under 100,001 traced bytes.
"""

from __future__ import annotations

import itertools
import json
import re
import subprocess
import sys

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import (
    _K,
    _NAME,
    _PK,
    _RULE_KILL,
    _RULE_MINT,
    _TOK,
    _denied_by,
    _rule_pattern,
)

from conftest import assert_rejected_without_backtracking
from kiro_crew import security
from kiro_crew.security import (
    argv_floor_git,
    argv_floor_ssh,
    deny_gate,
    inline_payload,
    readonly_bash,
)
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import default_timeout

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_ROWS = (_RULE_MINT, _RULE_KILL, "sandbox-escape-git-tar-self", "sandbox-escape-ssh-self")
#: The opener each of those rows starts an alternative with, and the skip after it
#: in the row's text.
_OPENER = "(?:\\A|[;&|\\n`]|\\$\\()"
_ROW_SKIP = "[\\s\"'(]*"
#: One canonical denied command per row (the kill row has two halves).
_DENIED = {
    _RULE_MINT: (_NAME + " " + _TOK,),
    _RULE_KILL: (_PK + " " + _NAME, _K + " $(pgrep -f " + _NAME + ")"),
    "sandbox-escape-git-tar-self": ("git clone localhost:x",),
    "sandbox-escape-ssh-self": ("ssh localhost id",),
}
_SKIP_RUNS = (
    *("\n", "\r", "\x0b", "\x0c", "\xa0", "\u2028", "\u3000"),
    *("\n \n", " \n\t", " \r\n", "(\n'", '"\n('),
)
_LEADS = ("", "x;", "x&&", "x|", "echo a", "echo a ", "$(", "`")


_EVERY_CODE_POINT = "".join(map(chr, range(0x110000)))


def _code_points(character_class: str) -> set[int]:
    return {ord(m.group()) for m in re.finditer(character_class, _EVERY_CODE_POINT, re.IGNORECASE)}


def _skip_classes_read_after_each_opener(rule_id: str) -> list[str]:
    read = security._linearize_deny_pattern(_rule_pattern(rule_id))
    classes = []
    start = read.find(_OPENER)
    while start != -1:
        start += len(_OPENER)
        classes.append(read[start : read.index("]*", start) + 1])
        start = read.find(_OPENER, start)
    return classes


@pytest.mark.parametrize("rule_id", _ROWS)
def test_the_gate_skips_whitespace_without_a_newline_after_each_rows_opener(rule_id):
    classes = _skip_classes_read_after_each_opener(rule_id)
    assert len(classes) == _rule_pattern(rule_id).count(_OPENER + _ROW_SKIP) > 0
    written = _code_points(_ROW_SKIP[:-1]) - {10}
    for skip in classes:
        assert _code_points(skip) == written, skip


def test_only_those_rows_hold_the_command_position_skip():
    # The rewrite keeps a verdict only where the opener begins the pattern or an
    # alternative, as in these rows; a new row holding it needs that check first.
    holders = {r.id for r in security.BUILTIN_DENIED_RULES if _OPENER + _ROW_SKIP in r.pattern}
    assert holders == set(_ROWS)


@pytest.mark.parametrize("rule_id", _ROWS)
def test_a_command_position_row_is_linear_on_a_newline_run(rule_id):
    matcher = security._deny_matcher(_rule_pattern(rule_id))

    def reject(text: str) -> None:
        assert not matcher.match(text)

    assert_rejected_without_backtracking(reject, lambda n: "\n" * n)


def test_a_command_position_row_is_linear_on_mixed_newlines_and_spaces():
    matcher = security._deny_matcher(_rule_pattern(_RULE_MINT))

    def reject(text: str) -> None:
        assert not matcher.match(text)

    assert_rejected_without_backtracking(reject, lambda n: "\n " * n)


@pytest.mark.parametrize("rule_id", _ROWS)
def test_a_command_position_row_gives_the_verdict_of_its_text(rule_id):
    written = re.compile(_rule_pattern(rule_id), re.IGNORECASE)
    matcher = security._deny_matcher(_rule_pattern(rule_id))
    for command in (*_DENIED[rule_id], "echo " + _DENIED[rule_id][0], "ls -la"):
        for lead in _LEADS:
            for run in _SKIP_RUNS:
                text = lead + run + command
                assert bool(written.search(text)) == matcher.match(text), repr(text)


@pytest.mark.parametrize("rule_id", _ROWS)
def test_a_skip_run_with_a_newline_still_matches(rule_id):
    matcher = security._deny_matcher(_rule_pattern(rule_id))
    for command in _DENIED[rule_id]:
        for run in ("\n", "\n \n", " \r\n\t", "(\n'", "\u3000\n\xa0"):
            assert matcher.match("x;" + run + command), repr(run + command)


def test_a_user_pattern_with_the_opener_inside_it_is_read_as_written():
    # Mid-pattern, the opener's newline is not a fresh start: ``foo`` must come first.
    pattern = "foo" + _OPENER + _ROW_SKIP + "bar"
    assert security._linearize_deny_pattern(pattern) == pattern
    assert security._deny_matcher(pattern).match("foo\n\nbar")


# Each linear-cost test below whose fix is a regex constant times that regex as its
# reader calls it, so no reader's Python walk is in the timing: the product-import
# reader's walk allocates per token, and a gen-2 collection over the suite's heap is
# charged to the thread's CPU at the long pumps.


def test_the_decoder_literal_reader_is_linear_on_a_whitespace_run():
    def reject(text: str) -> None:
        assert inline_payload._INLINE_B64_LITERAL_RE.fullmatch(text) is None

    assert_rejected_without_backtracking(reject, lambda n: " " * n + ")")


@pytest.mark.parametrize("spaced", ["{}", "({})", "  (( {} ))  ", "(\t{}\n)", "(( {}))"])
def test_the_decoder_literal_reader_still_reads_a_parenthesised_literal(spaced):
    match = inline_payload._INLINE_B64_LITERAL_RE.fullmatch(spaced.format("'a2lyb2NyZXc='"))
    assert match is not None and match.group(2) == "a2lyb2NyZXc="


def test_the_function_definition_reader_is_linear_on_one_long_word():
    def reject(text: str) -> None:
        assert next(argv_floor_ssh._FUNCTION_DEF_RE.finditer(text), None) is None

    assert_rejected_without_backtracking(reject, lambda n: "ssh " + "a" * n)


def test_the_function_definition_reader_is_linear_on_spaces_after_a_keyword_name():
    def reject(text: str) -> None:
        assert next(argv_floor_ssh._FUNCTION_DEF_RE.finditer(text), None) is None

    assert_rejected_without_backtracking(reject, lambda n: "function f" + " " * (3 * n) + "x")


@pytest.mark.parametrize(
    ("text", "name"),
    [
        *(
            ("f(){ x; }", "f"),
            ("9f() { x; }", "f"),
            ("a-b() { x; }", "b"),
            ("x1y () { x; }", "x1y"),
        ),
        *(("function g { x; }", "g"), ("function g ( ) { x; }", "g"), ("function g(){ x; }", "g")),
        ("function g\n(\n)\n{ x; }", "g"),
    ],
)
def test_the_function_definition_reader_captures_the_same_name(text, name):
    match = argv_floor_ssh._FUNCTION_DEF_RE.search(text)
    assert match is not None and (match.group(1) or match.group(2)) == name
    assert match.group(3) == " x; "


def _with_the_prior_skip(current: re.Pattern[str]) -> re.Pattern[str]:
    """*current* with the skip after its opener spelled ``\\s*``, which takes ``\\n`` too."""
    return re.compile(current.pattern.replace("[^\\S\\n]*", "\\s*", 1))


_GIT_FLOOR_REGEXES = ("_GIT_PUBLISH_RE", "_GIT_PUBLISH_SUBST_PROGRAM_RE")
#: Lowercased, as ``_is_git_publish`` receives its text.
_GIT_COMMANDS = (
    *("git push", "git -c a=b push origin", "git -c a=b x push", "git stash push"),
    *("$(echo git) push", "`echo git` push", "${git} push", "$git push", "echo push"),
)


@pytest.mark.parametrize("unit", ["\n", "\n ", "\r\n"])
@pytest.mark.parametrize("name", _GIT_FLOOR_REGEXES)
def test_the_git_publish_floor_is_linear_on_a_newline_run(name, unit):
    regex = getattr(argv_floor_git, name)

    def reject(text: str) -> None:
        assert regex.search(text) is None

    assert_rejected_without_backtracking(reject, lambda n: unit * n)


@pytest.mark.parametrize("name", _GIT_FLOOR_REGEXES)
def test_the_git_publish_floor_gives_its_prior_verdict(name):
    current = getattr(argv_floor_git, name)
    prior = _with_the_prior_skip(current)
    for command in _GIT_COMMANDS:
        for lead in (*_LEADS, "("):
            for run in _SKIP_RUNS:
                text = lead + run + command
                assert bool(prior.search(text)) == bool(current.search(text)), repr(text)


def test_a_newline_run_before_git_push_is_still_a_publish():
    for run in ("\n", "\n \n", " \r\n\t", "\n\n\n", "\u3000\n\xa0"):
        for command in ("git push", "$git push", "`echo git` push"):
            assert argv_floor_git._is_git_publish("x;" + run + command), repr(run + command)


_IMPORTS = (
    *("import kiro_crew", "from kiro_crew import x", "from kiro_crew.cli import main"),
    *("import os, kiro_crew", "import os as o, kiro_crew"),
    *("import kiro_crewx", "x.import kiro_crew"),
)


def test_the_product_import_reader_is_linear_on_a_newline_run():
    def reject(text: str) -> None:
        assert inline_payload._PRODUCT_IMPORT_RE.search(text) is None

    assert_rejected_without_backtracking(reject, lambda n: "\n" * n + "kiro_crew")


def test_the_product_import_reader_gives_its_prior_verdict():
    current = inline_payload._PRODUCT_IMPORT_RE
    prior = _with_the_prior_skip(current)
    for statement in _IMPORTS:
        for lead in ("", "x", "x;", "if a:", "def f():", "a = 1"):
            for run in _SKIP_RUNS:
                text = lead + run + statement
                assert bool(prior.search(text)) == bool(current.search(text)), repr(text)


def test_a_newline_run_before_a_product_import_still_reads_as_one():
    for run in ("\n", "\n \n", " \r\n\t", "\n\n\n", ":\n  "):
        text = "x = 1" + run + "import kiro_crew"
        assert inline_payload._PRODUCT_IMPORT_RE.search(text), repr(text)


def test_the_read_only_classifier_is_linear_on_a_whitespace_run():
    def reject(text: str) -> None:
        assert readonly_bash.is_read_only_bash(text)

    assert_rejected_without_backtracking(reject, lambda n: "ls" + " " * n + "x")


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("ls \n\n && \t pwd", ""),
        ("ls\u3000;\u3000pwd", ""),
        ("ls ;; pwd", ""),
        ("ls  |  grep x", ""),
        ("ls &&  \n  ", ""),
        ("ls \n | \n grep x", "unsafe shell pattern"),
        ("ls ; \n rm x", "command 'rm' is not on the read-only allowlist"),
    ],
)
def test_whitespace_around_a_separator_gives_the_same_read_only_verdict(command, reason):
    assert readonly_bash.unsafe_bash_reason(command) == reason


def test_the_format_spec_reader_is_linear_on_a_run_of_zeros():
    def reject(text: str) -> None:
        assert deny_gate._FORMAT_SPEC_RE.search(text) is None

    assert_rejected_without_backtracking(reject, lambda n: "%" + "0" * n + "%")


def test_the_percent_format_reader_is_linear_on_spaces_after_the_operator():
    def reject(text: str) -> None:
        assert deny_gate._PERCENT_FORMAT_RE.search(text) is None

    assert_rejected_without_backtracking(reject, lambda n: '"a" %' + " " * n + "x")


_PRIOR_FORMAT_SPEC_RE = re.compile(r"%[-+ #0]*\d*(?:\.\d+)?[sridfge]")
_PRIOR_PERCENT_FORMAT_RE = re.compile(
    r"""(['"])([^'"]*)\1\s*%\s*\(?\s*((?:['"][^'"]*['"]\s*,?\s*)+)\)?"""
)


def test_the_percent_format_readers_give_their_prior_matches():
    specs = ("s", "d", "05d", "005s", "0s", "10s", "-010.2f", "+ #0r", "0.3e", ".2f", "0", "0x")
    specs += ("\uff11s", "0\uff10s", "\u0661\u0660d")  # non-ASCII decimal digits
    for spec in specs:
        text = "%" + spec + " %00 %"
        prior = [m.span() for m in _PRIOR_FORMAT_SPEC_RE.finditer(text)]
        assert [m.span() for m in deny_gate._FORMAT_SPEC_RE.finditer(text)] == prior, text
    for gap in ("", " ", "  ", " ( ", "(", "(  ", " \t(\n"):
        for close in ("", ")", " )"):
            text = 'x("%s %s" %' + gap + '"a", "b"' + close + ")"
            prior = _PRIOR_PERCENT_FORMAT_RE.search(text)
            current = deny_gate._PERCENT_FORMAT_RE.search(text)
            assert prior is not None and current is not None, text
            assert current.groups() == prior.groups(), text


@pytest.mark.parametrize(
    "payload",
    ['os.system("%05s %s" % ("{n}", "{v}"))', 'os.system("%s %0s" %   (  "{n}", "{v}"))'],
)
def test_a_zero_flagged_or_spaced_percent_format_still_reads_as_a_mint(payload):
    body = payload.format(n=_NAME, v=_TOK)
    assert _denied_by("python -c " + chr(39) + body + chr(39)) == _RULE_MINT + "-argv"


#: The two readers of a brace group with a comma or ``..`` in it, and each one's text
#: from before its brace alternatives kept the separator out of the class in front of it.
_BRACE_READERS = {
    "read-only": (
        readonly_bash._SHELL_EXPANSION_RE,
        re.compile(
            r"\$['\"{]|\$[A-Za-z_][A-Za-z0-9_]*|\$[0-9@*#?$!\-]"
            r"|\{[^{}\s]*,[^{}\s]*\}|\{[^{}\s]*\.\.[^{}\s]*\}"
        ),
    ),
    "git-publish": (
        argv_floor_git._AMBIGUOUS_EXPANSION_RE,
        re.compile(r"\$\(|\$\{|`|\{[^{}]*(?:,|\.\.)[^{}]*\}"),
    ),
}


@pytest.mark.parametrize("unit", [",", ".", ",.", ".,", "a,", "a..", "..a"])
@pytest.mark.parametrize("reader", _BRACE_READERS)
def test_a_brace_reader_is_linear_on_a_brace_that_never_closes(reader, unit):
    current, _prior = _BRACE_READERS[reader]

    def reject(text: str) -> None:
        assert current.search(text) is None

    assert_rejected_without_backtracking(reject, lambda n: "{" + unit * n)


# The test below starts one fresh ``-I -S`` interpreter whose one import line is
# ``import json, re, sys, tracemalloc`` (no site hook, so no coverage tracer), and gives
# that interpreter the pattern, flags and text of every case. For each case this probe
# starts tracing, searches the whole text once, records the traced peak and stops tracing.
_SEARCH_PEAK_PROBE = (
    "import json, re, sys, tracemalloc\n"
    "peaks = []\n"
    "for pattern, flags, text in json.load(sys.stdin):\n"
    "    regex = re.compile(pattern, flags)\n"
    "    regex.search(text[:64])\n"
    "    tracemalloc.start()\n"
    "    regex.search(text)\n"
    "    peaks.append(tracemalloc.get_traced_memory()[1])\n"
    "    tracemalloc.stop()\n"
    "print(json.dumps(peaks))\n"
)


def test_a_brace_reader_peaks_under_a_byte_per_character_of_a_long_group(tmp_path):
    # With a star that is not possessive the same search measured about 130 bytes per
    # character on CPython 3.12: a record for each turn of the star.
    cases = [
        (reader, fill, "{" + fill * (100_000 // len(fill)))
        for reader in _BRACE_READERS
        for fill in ("a", ".a", " ")
    ]
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", _SEARCH_PEAK_PROBE],
        input=json.dumps(
            [[_BRACE_READERS[r][0].pattern, _BRACE_READERS[r][0].flags, t] for r, _, t in cases]
        ),
        cwd=tmp_path,
        capture_output=True,
        timeout=default_timeout(),
        check=False,
        **UTF8_TEXT,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    for (reader, fill, text), peak in zip(cases, json.loads(done.stdout), strict=True):
        assert peak < len(text), (reader, fill, peak)


@pytest.mark.parametrize("reader", _BRACE_READERS)
def test_a_brace_reader_gives_its_prior_match_on_every_short_text(reader):
    current, prior = _BRACE_READERS[reader]
    for alphabet, longest in (("{},. a", 6), ("{},.$`(\n", 4)):
        for length in range(longest + 1):
            for chars in itertools.product(alphabet, repeat=length):
                text = "".join(chars)
                was, now = prior.search(text), current.search(text)
                assert (was and was.span()) == (now and now.span()), repr(text)


@pytest.fixture
def _off_windows(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Pins ``platform_compat.IS_WINDOWS`` to False, on every host: the read-only
    classifier's Windows arm does not judge a line that holds a ``{`` with no ``$`` right
    before it."""
    _floor_monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)


@pytest.mark.usefixtures("_off_windows")
@pytest.mark.parametrize("unit", [",", "."])
def test_the_read_only_classifier_is_linear_on_a_brace_that_never_closes(unit):
    def reject(text: str) -> None:
        assert readonly_bash.is_read_only_bash(text)

    assert_rejected_without_backtracking(reject, lambda n: "wc -l {" + unit * n)


@pytest.mark.parametrize("unit", [",", "."])
def test_the_git_publish_floor_is_linear_on_a_brace_that_never_closes(unit):
    def reject(text: str) -> None:
        assert argv_floor_git._git_publish_floor_tags(text) == frozenset()

    assert_rejected_without_backtracking(reject, lambda n: "git push origin {" + unit * n)


@pytest.mark.usefixtures("_off_windows")
@pytest.mark.parametrize(
    ("inside", "expands"),
    [
        *(("a,b", True), ("a.,b", True), (".,", True), ("a.b,c", True), ("1..5", True)),
        *(("a.b..c", True), ("...", True), ("a", False), ("a.b", False), (".", False)),
    ],
)
def test_a_closed_brace_group_keeps_its_verdict_at_both_gates(inside, expands):
    reason = "not read-only: a shell expansion hides the real argument" if expands else ""
    assert readonly_bash.unsafe_bash_reason("wc -l x{" + inside + "}") == reason
    tags = argv_floor_git._git_publish_floor_tags("git push origin x{" + inside + "}")
    assert (argv_floor_git._GIT_PUBLISH_UNGATED in tags) == expands
