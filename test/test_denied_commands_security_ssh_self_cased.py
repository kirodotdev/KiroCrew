"""Tests for how the ssh-to-self floor reads a nested text in the case it was typed.

A ``$( )``, backtick or double-quoted substitution body, a quoted script that opens with
an assignment and a function body bound to a same-line call are each judged as a command
line of their own. Each gets the line's own reading of a wrapper's options as typed
(``sudo -H`` takes no value, ``sudo -h`` does), and keeps the lowered reading where the
typed text does not give it back at the same place, holds a here-document, had a value
substituted into it or carries a shell payload of its own, so a body never gets the
here-document data view.
"""

from __future__ import annotations

import pytest
from denied_builtins_on import manager_with_builtins_on
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew import security
from kiro_crew.hooks import TOOL_ALLOW, TOOL_DENY, ToolCall
from kiro_crew.security import argv_floor as _argv_floor

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_RULE = "sandbox-escape-ssh-self"


def _floor_reader(name: str):
    """The facade's *name*, read by name: a tree without that reader (prove.py's reverted
    tree) fails the test that asks for it instead of erroring."""
    reader = getattr(_argv_floor, name, None)
    if reader is None:
        pytest.fail(f"kiro_crew.security.argv_floor serves no {name}")
    return reader


@pytest.fixture(autouse=True)
def _pin_own_host_cache(request, _floor_monkeypatch):
    """The own-host pin of ``TestSandboxEscapeSshSelf``: a fixed name cache with the
    resolve-once latch set, so no resolver thread starts, and a DNS alias verdict
    of "not self", so no test resolves a real name."""
    own_mp = pytest.MonkeyPatch()
    request.addfinalizer(own_mp.undo)
    own = security.socket.gethostname().strip().lower()
    pinned = frozenset(name for name in {own, own.split(".", 1)[0]} if name)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_NAMES_CACHE", pinned)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_RESOLVE_DONE", True)
    _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
    own_mp.setattr(_argv_floor, "_OWN_HOST_RESOLVE_NEXT_TRY", float("inf"))
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)


@pytest.mark.parametrize(
    ("cmd", "refused"),
    [
        # ``sudo -H`` takes no value, so ``ls`` is the program and the globs are its
        # operands, as on the plain line.
        ("echo $(sudo -H ls s* l*)", False),
        ("echo `sudo -H ls s* l*`", False),
        ("echo $(echo hi; sudo -H ls s* l*)", False),
        ('echo "$(echo hi; sudo -H ls s* l*)"', False),
        # ``sudo -h`` takes ``ls`` and runs ``s*``; an allowed body that lowers to the
        # same text must not stand in for it.
        ("echo $(echo hi; sudo -h ls s* l*)", True),
        ("echo `sudo -H ls s* l*` `sudo -h ls s* l*`", True),
        ("echo $(echo hi; sudo -H ls s* l*) $(echo hi; sudo -h ls s* l*)", True),
        # Where the typed text lowers to another length, a body keeps the lowered reading.
        ("echo İ $(echo hi; sudo -H ls s* l*)", True),
        # The line's own double-quoted reader reads a lone body as written too.
        ('echo "$(sudo -H ls s* l*)"', False),
        ('echo "$(sudo -h ls s* l*)"', True),
        # ``sudo -e`` edits its operands and runs no program, as on the plain line.
        ("echo $(echo hi; sudo -e s?h local*)", False),
        # An upper-case option that takes a value still takes the next word.
        ("echo $(echo hi; sudo -T 5 s* l*)", True),
        ("echo $(echo id | xargs -I{} -S 5 s* l* {})", True),
        ("echo $(echo hi; env -U root s* l*)", True),
        # A body does not get the line's here-document data view: what the heredoc
        # prints is run here.
        ('x="`cat <<EOF\n""\nssh -p 22 localhost id\nEOF\n`"; eval "$x"', True),
        ('eval "`python3 - <<EOF\nprint("""# say "hi\nssh -p 22 localhost id""")\nEOF\n`"', True),
    ],
)
def test_a_substitution_body_reads_wrapper_options_as_written(cmd, refused):
    assert _denied_by(cmd) == (_RULE if refused else None), cmd


@pytest.mark.parametrize(
    ("cmd", "refused"),
    [
        # A quoted assignment script, a double-quoted ``$( )`` body and a bound function
        # body read a wrapper's options as written too: ``sudo -H`` and ``sudo -P`` take
        # no value, so the globs are the operands of the program after them.
        ("bash -c 'x=1; sudo -H ls s[s]h local*'", False),
        ("BASH -c 'x=1; sudo -H ls s[s]h local*'", False),
        ("BASH -c 'x=1; sudo -h ls s[s]h local*'", True),
        ("bash -c 'DIR=/srv/data; cd \"$DIR\" && sudo -H du -sh s* l*'", False),
        ("sh -c 'X=1; sudo -P ls -l s* l*'", False),
        ('echo "$(sudo -H ls s?h local*)"', False),
        ("f(){ sudo -H ls s[s]h $1; }; f local*", False),
        ('f(){ sudo -H ls "$1" "$2"; }; f s?h local*', False),
        # A glob verb run right after the option, and the value-taking ``-h``, are refused.
        ("bash -c 'x=1; sudo -H s?h local* id'", True),
        ("sh -c 'X=1; sudo -P s?h local* id'", True),
        ('echo "$(sudo -H s?h local* id)"', True),
        ("f(){ sudo -H s?h $1 id; }; f local*", True),
        ("bash -c 'x=1; sudo -h ls s[s]h local*'", True),
        ('echo "$(sudo -h ls s?h local*)"', True),
        ("f(){ sudo -h ls s[s]h $1; }; f local*", True),
        # A call argument keeps its written case too: ``-P`` takes no value.
        ("f(){ sudo -H $1 s?h local* ID; }; f -P", True),
        # Two spellings of one script, a value the pre-walk substitutes (typed, spliced from
        # a static substitution or written behind an empty one), a shell named in upper case
        # whose script lowers to another's, and a nested text that carries a shell payload
        # of its own keep the lowered reading.
        ("bash -c 'x=1; sudo -E s?h local* id' ; bash -c 'x=1; sudo -e s?h local* ID'", True),
        ("x=e; x=E; f(){ sudo $1 s?h local* ID; }; f -$x", True),
        ('x=-e; x=-E; echo "$(sudo $x s?h local* ID)"', True),
        ("x=$(echo e); x=$(echo E); f(){ sudo $1 s?h local* ID; }; f -$x", True),
        ("x=`echo e`; x=`echo E`; f(){ sudo $1 s?h local* ID; }; f -$x", True),
        ("x=$()e; x=E; f(){ sudo $1 s?h local* ID; }; f -$x", True),
        ('x=-$(echo e); x=-$(echo E); echo "$(sudo $x s?h local* X)"', True),
        ("bash -c 'x=$(echo e); x=$(echo E); sudo -$x s?h local* ID'", True),
        # So does an option word built from a same-line value or a substitution.
        ("bash -c 'K=e ; sudo -${K^^} s?h local* ID'", True),
        ('echo "$(K=e; sudo -${K^^} s?h local* ID)"', True),
        ("f(){ K=e; sudo -${K^^} $1 local* ID; }; f s?h", True),
        ("bash -c 'Y=1; declare -u K=e ; sudo -$K s?h local* ID'", True),
        ("bash -c 'y=1; x=e; x=E; sudo -$x s?h local* ID'", True),
        ('echo "$(sudo -$(echo e | tr a-z A-Z) s?h local* X)"', True),
        ("f(){ sudo $1 s?h local* X; }; f -$(echo e | tr a-z A-Z)", True),
        ('echo "$(sudo -`echo e | tr a-z A-Z` s?h local* X)"', True),
        (
            "BASH -c $'x=1;\\x20sudo -h ls s[s]h local*' ;"
            " bash -c 'x=1; sudo -H ls s[s]h local*'",
            True,
        ),
        (
            "echo \"$(BASH -c 'y=1; echo a' ; bash -c 'x=1; sudo -E s?h local* id' ;"
            " bash -c 'x=1; sudo -e s?h local* id')\"",
            True,
        ),
    ],
)
def test_a_nested_reading_reads_wrapper_options_as_written(cmd, refused):
    assert _denied_by(cmd) == (_RULE if refused else None), cmd


@pytest.mark.parametrize(
    ("cmd", "action"),
    [
        ("bash -c 'x=1; sudo -H ls s[s]h local*'", TOOL_ALLOW),
        ("bash -c 'DIR=/srv/data; cd \"$DIR\" && sudo -H du -sh s* l*'", TOOL_ALLOW),
        ("sh -c 'X=1; sudo -P ls -l s* l*'", TOOL_ALLOW),
        ('echo "$(sudo -H ls s?h local*)"', TOOL_ALLOW),
        ("f(){ sudo -H ls s[s]h $1; }; f local*", TOOL_ALLOW),
        ("bash -c 'x=1; sudo -H s?h local* id'", TOOL_DENY),
        ("bash -c 'x=1; sudo -h ls s[s]h local*'", TOOL_DENY),
    ],
)
def test_the_tool_gate_reads_a_nested_line_under_its_display_title(cmd, action):
    """The tool gate judges the title (``Running: <command>``) as well as the command,
    and the title's upper case lies outside every nested text."""
    call = ToolCall(title=f"Running: {cmd}", is_shell=True, command=cmd)
    assert manager_with_builtins_on().judge(call).action == action, cmd


@pytest.mark.parametrize(
    ("cmd", "written"),
    [
        ("bash -c 'x=1; sudo -H ls s[s]h local*'", ["x=1; sudo -H ls s[s]h local*"]),
        ("sh -c 'X=1; sudo -P ls -l s* l*'", ["X=1; sudo -P ls -l s* l*"]),
        # Upper case elsewhere in the line: an environment prefix, the tool title's prefix.
        ("X=1 bash -c 'x=1; sudo -H ls s[s]h local*'", ["x=1; sudo -H ls s[s]h local*"]),
        ("Running: bash -c 'x=1; sudo -H ls s[s]h local*'", ["x=1; sudo -H ls s[s]h local*"]),
        # Two spellings that lower to one script: neither stands for the other.
        (
            "bash -c 'x=1; sudo -E s?h local* id' ; bash -c 'x=1; sudo -e s?h local* ID'",
            [None],
        ),
        (
            "BASH -c 'y=1; echo a' ; bash -c 'x=1; sudo -E s?h local* id' ;"
            " bash -c 'x=1; sudo -e s?h local* ID'",
            [None, None],
        ),
        # A shell named in upper case is found in both lines, and can carry a script that
        # lowers to another's (here through an ANSI-C escape).
        ("BASH -c 'x=1; sudo -H ls s[s]h local*'", ["x=1; sudo -H ls s[s]h local*"]),
        (
            "BASH -c $'x=1;\\x20sudo -h ls s[s]h local*' ;"
            " bash -c 'x=1; sudo -H ls s[s]h local*'",
            [None],
        ),
        # The same text printed as data, in either spelling: the lowered script has two places.
        ("bash -c 'x=1; sudo -h ls s[s]h local*' ; echo 'x=1; sudo -H ls s[s]h local*'", [None]),
        ("bash -c 'x=1; sudo -H ls s[s]h local*' ; echo 'x=1; sudo -h ls s[s]h local*'", [None]),
        # A script that carries a shell payload of its own keeps the lowered reading; the
        # payload's own script does not.
        (
            "bash -c 'x=1; bash -c \"y=1; sudo -H ls s[s]h local*\"'",
            [None, "y=1; sudo -H ls s[s]h local*"],
        ),
    ],
)
def test_a_quoted_script_keeps_its_written_case_only_where_it_is_written_once(cmd, written):
    lowered = cmd.lower()
    scripts = _argv_floor._quoted_assignment_scripts(lowered)
    assert _floor_reader("_written_scripts")(lowered, cmd, scripts) == written, cmd


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("x=1; sudo -H ls s[s]h local*", True),
        ('DIR=/srv/data; cd "$DIR" && sudo -H du -sh s* l*', True),
        ("f(){ sudo -H ls s[s]h $1; }; f local*", True),
        ("x=e; x=E; sudo -$x s?h local*", False),
        ("x=$(echo e); x=$(echo E); f -$x", False),
        ("x=`echo e`; x=`echo E`; f -$x", False),
        ("x=$()e; x=E; f -$x", False),
        ("sudo -$(echo e | tr a-z A-Z) s?h local* X", False),
        ("sudo -H ls s$()* l*", False),
        ("K=e; sudo -${K^^} s?h local* ID", False),
        ("K=e; sudo -${K^^} s?h local* ID; echo -e", False),
        ("Y=1; declare -u K=e ; sudo -$K s?h local* ID", False),
    ],
)
def test_a_written_text_whose_pre_walk_substitutes_a_value_is_not_used(written, kept):
    """Where the pre-walk changes the text, or its frame tokens build a word with a ``-``
    from a same-line value, the text is not used: an option word read as written is then
    always one typed that way."""
    assert _floor_reader("_unsubstituted")(written) == (written if kept else None), written


@pytest.mark.parametrize(
    ("cmd", "written"),
    [
        ('echo "$(sudo -H ls s* l*)"', ["sudo -H ls s* l*"]),
        ('echo "$(sudo -h ls s* l*)" "$(sudo -H ls s* l*)"', [None, "sudo -H ls s* l*"]),
    ],
)
def test_a_double_quoted_body_keeps_its_written_case_at_its_own_span(cmd, written):
    lowered = cmd.lower()
    bodies = _argv_floor._double_quoted_substitution_bodies(lowered, False)
    assert _floor_reader("_written_bodies")(bodies, lowered, cmd, False) == written, cmd
