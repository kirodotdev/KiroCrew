"""A word the shell fills in takes no command away from a rule.

The shared reader ends a command's words at ``$(...)``, so the words behind one are read
apart from their program. The gate and the cloud card also read the line with each such word
as one word of its command, and the line inside it. They must give the answer they give for
the same command with a plain word there: no less, and no more.
"""

from __future__ import annotations

import shlex

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

import kiro_crew.sel as sel_mod
from kiro_crew.security import (
    argv_floor,
    deny_gate,
    deny_gate_filled_words,
    is_denied,
    soft_confirm,
    would_deny,
)
from kiro_crew.security.deny_waiver import deny_reason_key
from kiro_crew.security.shell_outer_words import SPAN, other_lines

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

#: The ways a shell fills a word in.
_FILLED = [
    "$(a)",
    "`a`",
    "$(a $(b))",
    "$(a `b`)",
    "$((1 + 2))",
    "<(a)",
    "a/$(b)/c",
    '"$(a)"',
    '"$(a b)"',
    '"a-$(b c)-d"',
]
#: Commands whose rule needs the program and a word behind another one, which ``{}`` is.
_COMMANDS = [
    "git -C {} push " + "origin main",
    "git -C {} push --force " + "origin main",
    "aws --profile {} ec2 terminate-instances --instance-ids i-1",
    "aws --region {} s3 rb s3://bucket --force",
    "gcloud --project {} projects delete x",
    "sudo -u {} rm " + "-rf /",
    "dd bs={} if=/dev/zero of=" + "/dev/sda",
    "rm " + "-rf {} /",
]
#: Everyday commands with a filled-in word.
_EVERYDAY = [
    "git -C $(git rev-parse --show-toplevel) push origin my-branch",
    "git -C $(git rev-parse --show-toplevel) status",
    "git checkout $(git rev-parse HEAD~1)",
    "git tag v$(cat VERSION) && echo `date`",
    'git commit -m "$(cat message.txt)"',
    "aws --region $(aws configure get region) s3 ls",
    "aws ec2 describe-instances --instance-ids $(cat ids)",
    "gcloud --project $(gcloud config get project) projects list",
    "rm -rf $(mktemp -d)",
    "rm -rf $(mktemp -d)/cache",
    "find $(pwd) -name '*.pyc' -delete",
    "docker rm $(docker ps -aq)",
    "kill $(cat server.pid)",
    "cd $(git rev-parse --show-toplevel) && npm test",
    "diff <(sort a) <(sort b)",
    "env A=$(pwd) make build",
    'X="$(pwd)"; git -C `cat f` push origin feat/y',
    'git commit -m "$(date)" && git -C `cat f` push origin feat/y',
    'git -C "$(pwd)" merge origin/main && git -C $(jq -r ".name" a.json) push origin feat/y',
]


@pytest.fixture(autouse=True)
def _no_host_is_looked_up(_floor_monkeypatch):
    _floor_monkeypatch.setattr(argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)
    soft_confirm.reset_cache()
    yield
    soft_confirm.reset_cache()


@pytest.fixture
def audit_rows(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, object]]:
    """Each row the gate writes: ``event_type``, ``operation``, ``read_as``."""
    rows: list[tuple[str, str, object]] = []

    class _RecordingLog:
        def log(self, event: sel_mod.SecurityEvent, **_kwargs: object) -> None:
            rows.append((event.event_type, event.operation, event.metadata.get("read_as")))

    monkeypatch.setattr(deny_gate, "sel", lambda: _RecordingLog())
    return rows


def _cards(command: str) -> set[tuple[str, tuple[str, ...]]]:
    return {(hit.row.id, hit.root) for hit in soft_confirm.matching_hits(command)}


@pytest.mark.parametrize("filled", _FILLED)
@pytest.mark.parametrize("command", _COMMANDS)
def test_a_filled_in_word_gets_the_answer_of_a_plain_one(command: str, filled: str) -> None:
    plain, line = command.format("x1"), command.format(filled)
    assert would_deny(plain) or _cards(plain)
    assert bool(would_deny(line)) == bool(would_deny(plain))
    if would_deny(plain, denied_regexes=[]):
        assert would_deny(line, denied_regexes=[])
    assert _cards(line) == _cards(plain)


@pytest.mark.parametrize("command", _COMMANDS)
@pytest.mark.parametrize(
    "line",
    [
        "bash -c '{}'",
        "eval '{}'",
        "echo $(bash -c '{}')",
        "sudo -u $(a) sh -c '{}'",
        "X=$({} \\\n)",
    ],
)
def test_a_command_inside_another_line_gets_that_answer_too(line: str, command: str) -> None:
    for filled in ("$(a)", "`a`"):
        said = [line.format(command.format(word)) for word in (filled, "x1")]
        assert bool(would_deny(said[0])) == bool(would_deny(said[1]))
        assert _cards(said[0]) == _cards(said[1])


@pytest.mark.parametrize(
    "word", ["${P}$(a)", "x{$(a)", '"a&$(b)"', '"a;$(b)"', "--do$(a)", "a!$(b)"]
)
def test_a_sign_inside_a_word_starts_no_command(word: str) -> None:
    line = _COMMANDS[3].format(word)
    assert would_deny(line) is not None and _cards(line)


@pytest.mark.parametrize(
    "line",
    [
        "echo 'see {} and git' '{} " + "push origin main'",
        "git commit -m 'a {} b' -m '" + "push origin main'",
        "printf '%s' '" + "rm {}' '-rf /'",
        "rg '" + "git push --force origin main' {}",
        "echo 'a $(git) $(" + "push origin main)' {}",
    ],
)
def test_texts_in_quotes_make_no_command_together(line: str) -> None:
    assert all(would_deny(line.replace("{}", word)) is None for word in ("$(ls)", "x1"))


def test_many_texts_in_single_quotes_are_one_more_line() -> None:
    line = "echo " + " ".join(f"'x $(a{n}) b'" for n in range(200))
    (other,) = other_lines(line)
    assert other.count(SPAN) == 200 and len(other) < 2 * len(line)


@pytest.mark.parametrize(
    "before", ["", "a; ", "a && ", "a |", "{ ", "! ", "( ", "if ", "while ", "do ", "a & ", 'b; "']
)
def test_a_filled_in_program_stays(before: str) -> None:
    line = f"{before}$(a) b c"
    assert all(SPAN not in other for other in other_lines(line))


@pytest.mark.parametrize("command", _EVERYDAY)
def test_an_everyday_command_gets_nothing_new(command: str) -> None:
    for line in other_lines(command):
        assert would_deny(line) is None, line
        assert not _cards(line), line


@pytest.mark.parametrize("command", _COMMANDS)
def test_no_answer_rests_on_the_filled_in_word_alone(command: str) -> None:
    """Each word in turn is filled in: where a plain word there ends the match, so does this."""
    words = command.format("x1").split(" ")
    for i in range(len(words)):
        plain, line = (" ".join([*words[:i], w, *words[i + 1 :]]) for w in ("x1", "$(a)"))
        if would_deny(plain) is None:
            assert all(would_deny(other) is None for other in other_lines(line)), line
        assert _cards(line) <= _cards(plain), line


@pytest.mark.parametrize("filled", _FILLED)
@pytest.mark.parametrize(
    "command",
    [
        "ssh -p {} HERE id",
        "ssh {}@HERE id",
        "sudo -u {} ssh HERE id",
        "scp {} HERE:/tmp/x",
        "rsync -a {} HERE:/tmp/x",
        'echo "{} ran; ssh HERE id"',
        "echo {} # bash -c 'x=ssh; $x HERE id'",
        "git -C {} status; ssh HERE id",
    ],
)
def test_the_connection_to_this_machine_keeps_the_answer_of_its_own_floor(
    command: str, filled: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = command.format(filled).replace("HERE", "local" + "host")
    answers = [would_deny(line), would_deny(line, denied_regexes=[])]
    assert other_lines(line) or filled == "<(a)"  # in double quotes that one is text
    monkeypatch.setattr(deny_gate_filled_words, "other_lines", lambda _command: ())
    assert [would_deny(line), would_deny(line, denied_regexes=[])] == answers


def test_the_line_inside_each_word_is_judged_too() -> None:
    stop = "systemctl --user " + "stop kirocrew"
    assert would_deny(stop) is not None
    for line in (f'echo "see \\`x\\` and `{stop}`"', f'echo "a \\` b `{stop}`"'):
        assert would_deny(line) is not None


def test_a_hash_right_behind_a_filled_in_word_opens_no_comment() -> None:
    line = f"echo $(a)#1; {_COMMANDS[3].format('$(b c)')}"
    assert would_deny(line) is not None and _cards(line)


def test_an_owners_rule_does_not_meet_the_placeholder() -> None:
    assert would_deny("ls $(pwd)", denied_regexes=[r"[^\x00-\x7f]"]) is None
    assert would_deny("ls $(pwd) caf\u00e9", denied_regexes=[r"[^\x00-\x7f]"]) is not None


@pytest.mark.parametrize(
    ("command", "lines"),
    [
        # A sum is no command, but a word filled in there holds one.
        ("echo $((C * 0)) $((1 + $(a)))", (f"echo {SPAN} {SPAN}", "a")),
        # The number of the shell, then a bracket.
        ('echo "$$(a b)" $$(a)', ()),
        # The program itself: what comes after it is a command of its own.
        ("$(a) b c; d $(e) f", (f"$(a) b c; d {SPAN} f", "a", "e")),
        # In a message, text in escaped marks is text.
        (
            'gh pr create --body "$(cat <<E\nRun \\`a b\\` then\nE\n)"',
            (f'gh pr create --body "{SPAN}"',),
        ),
        # A text in single quotes can be a line for another shell, so it is read in its place.
        (
            "n=`printf '%s' '\\`a b\\`'`",
            (f"n={SPAN}", "printf '%s' 'a b'"),
        ),
        ("a # it's $(b)\nc 'f $(d e)' '$5'", (f"a # it's $(b)\nc 'f {SPAN} ;\nd e ;\n' '$5'",)),
        # Its first word is the program and stays, so the line is given with the whole text too.
        ("a $(b) '$(c) d'", (f"a {SPAN} '$(c) d'", f"a {SPAN} 'c'", "b")),
        # A comment with one quote in it opens nothing.
        ("a # it's\nc 'x $(d)'", (f"a # it's\nc 'x {SPAN} ;\nd ;\n'",)),
        # A dollar sign behind a backslash is a letter, so the next one opens a word.
        (r"a \$$(b)", (rf"a \${SPAN}", "b")),
        (r"a \\$$(b)", ()),
        # The shell joins the lines before it reads them.
        ("X=$(a $(b) \\\n c)", (f"X={SPAN}", f"a {SPAN}  c", "b")),
    ],
)
def test_only_what_means_the_same_is_read_on_its_own(command: str, lines: tuple[str, ...]) -> None:
    assert other_lines(command) == lines


def test_other_lines_holds_each_reading_and_each_inside_once() -> None:
    assert other_lines("git status") == ()
    assert other_lines("ls $(pwd) $(pwd) a") == (f"ls {SPAN} {SPAN} a", "pwd")
    assert other_lines('ls "$(dirname `pwd` x)"') == (
        f'ls "{SPAN}"',
        f"dirname {SPAN} x",
        "pwd",
    )


@pytest.mark.parametrize("line", ["ls " + "$(ls " * 9 + ")" * 9, "ls `pwd a", "ls $(pwd"])
def test_a_line_that_cannot_be_read_keeps_the_answer_it_has(line: str) -> None:
    assert other_lines(line) == ()
    assert would_deny(line) is None


def test_the_refusal_is_the_rules_own_and_a_waiver_lifts_it(
    audit_rows: list[tuple[str, str, object]],
) -> None:
    command = "aws --profile `a $(b)` s3 rb s3://bucket --force"
    plain = is_denied(command.replace("`a $(b)`", "x1"))
    assert plain is not None
    key = deny_reason_key(plain)
    audit_rows.clear()
    reason = would_deny(command)
    assert reason is not None and deny_reason_key(reason) == key
    assert audit_rows == []
    assert is_denied(command) == reason
    # One row, which names the command as it was submitted.
    assert audit_rows == [("deny_event", command, "filled_words")]
    audit_rows.clear()
    assert is_denied(command, waived=frozenset({key})) is None
    assert audit_rows == [("deny_exception", command, "filled_words")]


def test_a_command_refused_as_written_keeps_its_reason_and_its_row(
    audit_rows: list[tuple[str, str, object]],
) -> None:
    command = "kirocrew " + "restart; aws --profile $(a $(b)) s3 rb s3://bucket --force"
    below = is_denied.__wrapped__.__wrapped__
    assert below(command) is not None
    rows = audit_rows[:]
    audit_rows.clear()
    assert is_denied(command) == below(command)
    assert audit_rows[: len(rows)] == rows and all(row[2] is None for row in audit_rows)


def test_a_push_that_passes_is_audited_once(audit_rows: list[tuple[str, str, object]]) -> None:
    command = "echo $(a) && git " + "push origin feat"
    assert is_denied.__wrapped__.__wrapped__(command) is None
    rows = [row for row in audit_rows if row[0] == "push_allowed"]
    audit_rows.clear()
    assert is_denied(command) is None
    assert [row for row in audit_rows if row[0] == "push_allowed"] == rows


def test_one_service_gives_one_card_and_no_exact_allow() -> None:
    line = "aws --region $(a) s3 rb s3://one && aws s3 rb s3://two"
    hits = soft_confirm.matching_hits(line)
    assert len({(hit.row.id, hit.root) for hit in hits}) == 1
    (hit,) = soft_confirm.matching_hits("aws --region $(a) s3 rb s3://one")
    assert hit.root == ("aws", "s3", "rb") and hit.exact == ()


@pytest.mark.parametrize("line", ["aws $(a) rb s3://one", "aws s3 $(a) s3://one", "aws $(a)"])
def test_a_filled_in_service_or_verb_gives_no_card(line: str) -> None:
    assert not _cards(line)


def test_the_words_of_a_reading_split_as_the_shell_splits_them() -> None:
    reading, _inside = other_lines("git -C $(pwd) push")
    assert shlex.split(reading) == ["git", "-C", SPAN, "push"]
