"""An ``xargs`` line gets the same answer with or without a consumer piped after it.

``echo <word> | xargs <command>`` runs ``<command> <word>``. The payload walk rebuilds
that command so the argv checks read it. The command ``xargs`` runs ends at the next
pipe of its pipeline, so the rebuild appends the piped words there and keeps the rest
of the pipeline after them: ``echo <word> | xargs <command> | cat`` is read as
``<command> <word> | cat``.

Every case below is a pair: the line as it stands alone, and the same line with a
consumer piped after it. The two get one answer from one rule.
"""

from __future__ import annotations

import random

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import (
    _K,
    _KA,
    _NAME,
    _PK,
    _RULE_KILL,
    _RULE_MINT,
    _TOK,
    _denied_by,
)

from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.security import argv_rules as _argv_rules
from kiro_crew.security import is_denied
from kiro_crew.security import shell_normalizer as _reader
from kiro_crew.security.shell_normalizer import _self_tokens, _xargs_reconstructed_command

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


@pytest.fixture(autouse=True)
def _resolver_stays_local(_floor_monkeypatch):
    """No line here resolves a real name, so an answer never waits on DNS.

    The lines hand host words to ``ssh``, ``scp`` and ``git``. The own-host set is fixed
    at this machine's own name with its resolve-once latch set, the address table counts
    as published, and the DNS-alias layer answers "not this machine" for every other
    name, as ``TestSandboxEscapeSshSelf`` pins them. The cache slots are patched on the
    module that owns them: the facade does not re-export a slot rebound through ``global``.
    """
    own = _argv_floor.socket.gethostname().strip().lower()
    pinned = frozenset(name for name in {own, own.split(".", 1)[0]} if name)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_NAMES_CACHE", pinned)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_RESOLVE_DONE", True)
    _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)


_RULE_GIT_TAR = "sandbox-escape-git-tar-self"
_RULE_SSH = "sandbox-escape-ssh-self"
_S = "local" + "host"
_SELF_HOSTS = (_S, "127.0.0.1")
_REMOTE = "git.example.org"

# What can follow the xargs command inside its own pipeline. None of them runs what
# it reads, so none changes what the line does.
_CONSUMERS = {
    "cat": " | cat",
    "tee": " | tee log",
    "merged-stderr": " 2>&1 | tail -1",
    "pipe-both": " |& cat",
    "glued": "|cat",
    "two-consumers": " | cat | wc -l",
    "grep-count": " | grep -c x",
    "sort-head": " | sort | head -3",
}

# One row per rule and per way the words reach the command. ``{h}`` is a host.
_TRANSPORT_LINES = {
    "git-clone": ("echo {h}:/x | xargs git clone", _RULE_GIT_TAR),
    "git-clone-url": ("echo ssh://{h}/r | xargs git clone", _RULE_GIT_TAR),
    "git-fetch": ("echo ssh://{h}/r | xargs git fetch", _RULE_GIT_TAR),
    "git-ls-remote": ("echo ssh://{h}/r | xargs git ls-remote", _RULE_GIT_TAR),
    "git-printf": ("printf '{h}:/x\\n' | xargs git clone", _RULE_GIT_TAR),
    "git-xargs-option": ("echo {h}:/x | xargs -n1 git clone", _RULE_GIT_TAR),
    "git-command-option": ("echo {h}:/x | xargs git clone --depth 1", _RULE_GIT_TAR),
    "git-after-a-command": ("cd /tmp; echo {h}:/x | xargs git clone", _RULE_GIT_TAR),
    "git-two-xargs": ("echo {h}:/x | xargs echo | xargs git clone", _RULE_GIT_TAR),
    "tar-extract": ("echo {h}:/x | xargs tar xf", _RULE_GIT_TAR),
    "ssh": ("echo {h} | xargs ssh", _RULE_SSH),
    "scp": ("echo {h}:/x | xargs scp f", _RULE_SSH),
}

# The same, for the two rules that guard the product itself.
_SELF_LINES = {
    "kill-by-name": (f"echo {_NAME} | xargs {_PK} -f", _RULE_KILL),
    "kill-all": (f"echo {_NAME} | xargs {_KA}", _RULE_KILL),
    "kill-xargs-option": (f"echo {_NAME} | xargs -n1 {_PK} -f", _RULE_KILL),
    "kill-pids": (f"pgrep -f {_NAME} | xargs {_K}", _RULE_KILL),
    # The rebuild does not read the command's own options, so a signal number or name
    # changes nothing: signal 0 (a liveness probe) is refused alone, and so with a consumer.
    "kill-pids-signal-zero": (f"pgrep -f {_NAME} | xargs {_K} -0", _RULE_KILL),
    "kill-pids-signal-number": (f"pgrep -f {_NAME} | xargs {_K} -9", _RULE_KILL),
    "kill-pids-signal-name": (f"pgrep -f {_NAME} | xargs {_K} -s TERM", _RULE_KILL),
    "kill-pids-xargs-option": (f"pgrep -f {_NAME} | xargs -r {_K} -0", _RULE_KILL),
    "kill-pids-behind-sudo": (f"pgrep -f {_NAME} | sudo xargs {_K} -0", _RULE_KILL),
    "kill-pids-after-a-list": (f"true && pgrep -f {_NAME} | xargs {_K} -0", _RULE_KILL),
    "kill-after-a-command": (f"cd /tmp; echo {_NAME} | xargs {_PK} -f", _RULE_KILL),
    "kill-two-xargs": (f"echo {_NAME} | xargs echo | xargs {_PK} -f", _RULE_KILL),
    "mint": (f"echo {_TOK} | xargs {_NAME}", _RULE_MINT),
    "mint-xargs-option": (f"echo {_TOK} | xargs -n1 {_NAME}", _RULE_MINT),
    "mint-after-a-command": (f"cd /tmp; echo {_TOK} | xargs {_NAME}", _RULE_MINT),
}

# Ordinary work: an xargs command with a consumer after it that no rule stops.
_ORDINARY_LINES = [
    "ls | xargs grep -l foo | sort",
    "find . -name '*.py' | xargs wc -l | tail -1",
    "git ls-files | xargs -n1 basename | sort | uniq -c",
    "git diff --name-only | xargs git add | cat",
    "echo origin | xargs git remote get-url | cat",
    "ps aux | grep python | awk '{print $2}' | xargs echo | cat",
    "cat hosts.txt | xargs -n1 ping -c1 | grep ttl",
    "echo README.md | xargs tar -cf out.tar | cat",
    "ls | xargs git add | cat",
    "git ls-files | xargs wc -l | sort -n | tail -3",
    "echo hi | xargs ls | cat",
    f"echo /workplace/alice/{_NAME}-wt-x | xargs ls | cat",
    f"echo vite | xargs {_PK} -f | cat",
    f"echo vite | grep -v {_NAME} | xargs {_PK} -f | tee log",
    "git status; ls | xargs -n1 echo | cat",
    f"echo {_REMOTE}:/x | xargs git clone | cat",
    f"echo ssh://{_REMOTE}/r | xargs git fetch 2>&1 | tail -1",
    f"echo {_REMOTE}:/x | xargs tar xf | cat",
]


class TestALineWithAConsumerAfterIt:
    @pytest.mark.parametrize("shape", sorted(_TRANSPORT_LINES))
    @pytest.mark.parametrize("consumer", sorted(_CONSUMERS))
    def test_a_transport_to_this_host_is_refused_by_its_own_rule(self, shape, consumer):
        template, rule = _TRANSPORT_LINES[shape]
        for host in _SELF_HOSTS:
            alone = template.format(h=host)
            assert _denied_by(alone) == rule, alone
            assert _denied_by(alone + _CONSUMERS[consumer]) == rule, alone + _CONSUMERS[consumer]

    @pytest.mark.parametrize("shape", sorted(_SELF_LINES))
    @pytest.mark.parametrize("consumer", sorted(_CONSUMERS))
    def test_a_line_aimed_at_the_product_is_refused_by_its_own_rule(self, shape, consumer):
        alone, rule = _SELF_LINES[shape]
        assert _denied_by(alone) == rule, alone
        assert _denied_by(alone + _CONSUMERS[consumer]) == rule, alone + _CONSUMERS[consumer]

    @pytest.mark.parametrize("shape", sorted(_TRANSPORT_LINES))
    @pytest.mark.parametrize("consumer", sorted(_CONSUMERS))
    def test_a_remote_host_gets_the_answer_it_has_alone(self, shape, consumer):
        template, rule = _TRANSPORT_LINES[shape]
        alone = template.format(h=_REMOTE)
        assert _denied_by(alone + _CONSUMERS[consumer]) == _denied_by(alone), alone
        if rule == _RULE_GIT_TAR:
            assert is_denied(alone + _CONSUMERS[consumer]) is None, alone

    @pytest.mark.parametrize("line", _ORDINARY_LINES)
    def test_ordinary_work_is_allowed(self, line):
        assert is_denied(line) is None, line


class TestTheRebuiltCommand:
    """The mechanism: the walk reads two rebuilds of an xargs with a pipe after it."""

    @pytest.mark.parametrize(
        ("line", "first", "second"),
        [
            ("echo word | xargs prog", "prog word", ""),
            ("echo word | xargs prog sub", "prog sub word", ""),
            ("echo word | xargs prog sub | cat", "prog sub | cat word", "prog sub word | cat"),
            (
                "echo word | xargs prog sub | cat | wc -l",
                "prog sub | cat | wc word",
                "prog sub word | cat | wc -l",
            ),
            ("echo word | xargs prog sub |& cat", "prog sub |& cat word", "prog sub word |& cat"),
            (
                "echo word | xargs prog sub || true",
                "prog sub || true word",
                "prog sub word || true",
            ),
            (
                "echo word | xargs -n1 prog -q sub | tee -a log",
                "prog sub | tee log word",
                "prog sub word | tee -a log",
            ),
            (
                "echo word | xargs prog sub 2>&1 | cat",
                "prog sub 2>&1 | cat word",
                "prog sub 2>&1 word | cat",
            ),
            ("echo a b | xargs prog | cat", "prog | cat a b", "prog a b | cat"),
            ("echo -n word | xargs prog | cat", "prog | cat word", "prog word | cat"),
            (
                "echo a | xargs echo word | xargs prog -f",
                "echo word | xargs prog a",
                "echo word a | xargs prog -f",
            ),
        ],
    )
    def test_the_second_rebuild_ends_the_command_at_the_pipe(self, line, first, second):
        tokens = _self_tokens(line)
        assert _xargs_reconstructed_command(tokens) == first
        assert _reader._xargs_pipe_rebuild(tokens) == second

    def test_a_word_glued_to_the_pipe_is_split_at_it(self):
        tokens = ["echo", "word", "|", "xargs", "prog", "sub|cat"]
        assert _reader._xargs_pipe_rebuild(tokens) == "prog sub word |cat"
        tokens = ["echo", "word", "|", "xargs", "prog", "sub|", "cat"]
        assert _reader._xargs_pipe_rebuild(tokens) == "prog sub word | cat"

    @pytest.mark.parametrize(
        "line",
        [
            "echo word | xargs prog sub; ls | cat",
            "echo word | xargs prog sub;ls | cat",
            "echo word | xargs prog sub;ls|cat",
            "echo word | xargs prog sub\nls | cat",
            "echo word | xargs prog sub && ls | cat",
            "echo word | xargs prog sub & ls | cat",
            "echo word | xargs; ls | cat",
        ],
    )
    def test_a_pipe_after_a_list_separator_belongs_to_a_later_command(self, line):
        # Only a pipe of xargs' own pipeline ends its command: past ``;``, a newline,
        # ``&&`` or ``&`` the words are another command's.
        assert _reader._xargs_pipe_rebuild(_self_tokens(line)) == ""

    @pytest.mark.parametrize(
        "line",
        [
            "ls | cat",
            "echo word | xargs",
            "echo word | xargs | cat",
            "echo word | xargs -n1 | cat",
            "echo word | xargs -d '|' prog",
            "echo word | xargs -d'|' prog sub",
            "echo word | xargs --delimiter='|' prog",
        ],
    )
    def test_a_line_whose_xargs_command_is_empty_at_the_pipe_has_no_second_rebuild(self, line):
        assert _reader._xargs_pipe_rebuild(_self_tokens(line)) == ""


# Lines whose first rebuild alone decides them: a ``|`` that is an option's value,
# a separator on the xargs word, and a command after the pipe that reads the words.
_FIRST_REBUILD_LINES = (
    "echo -n %s | xargs -d '|' %s -f" % (_NAME, _PK),
    "echo -n %s | xargs -d'|' %s -f" % (_NAME, _PK),
    "echo -n %s | xargs --delimiter='|' %s -f" % (_NAME, _PK),
    "echo -n %s | xargs -d '|' %s" % (_TOK, _NAME),
    "echo %s | xargs echo | %s" % (_TOK, _NAME),
    "echo %s:/x | xargs echo | git clone" % _S,
    "echo %s:/x | xargs; true | git clone" % _S,
)


def _without_the_second_rebuild(monkeypatch, line):
    """The answer for *line* when the walk reads the first rebuild alone."""
    with monkeypatch.context() as patch:
        patch.setattr(_reader, "_xargs_pipe_rebuild", lambda tokens: "")
        return _denied_by(line)


class TestTheSecondRebuildOnlyAddsRefusals:
    """A line refused with the first rebuild alone is refused with both."""

    @pytest.mark.parametrize("line", _FIRST_REBUILD_LINES)
    def test_a_line_the_first_rebuild_refuses_stays_refused(self, line, monkeypatch):
        alone = _without_the_second_rebuild(monkeypatch, line)
        assert alone is not None
        assert _denied_by(line) == alone

    #: What can stand after the xargs command: a consumer, or a command that reads the words.
    _TAILS = sorted(_CONSUMERS.values()) + [
        " | git clone",
        " | ssh",
        " | " + _NAME,
        " | " + _PK + " -f",
        " | xargs git clone",
        "; true | git clone",
    ]

    @pytest.mark.timeout(300)
    def test_no_seeded_line_loses_a_refusal(self, monkeypatch):
        rng = random.Random(20261203)  # fixed seed: deterministic
        fuzz = TestFuzz()
        lines = [fuzz._line(rng) + rng.choice(self._TAILS) for _ in range(300)]
        lines += _FIRST_REBUILD_LINES
        alone = {line: _without_the_second_rebuild(monkeypatch, line) for line in lines}
        assert [line for line in lines if alone[line] and _denied_by(line) is None] == []
        # The corpus holds both answers, so the comparison is not one-sided.
        assert 30 < sum(answer is not None for answer in alone.values()) < len(alone)


def _chain(stages: int) -> str:
    """A pipeline of *stages* xargs commands, each with a word of its own, then a consumer."""
    return "ls a0 " + " ".join("| xargs echo a%d" % i for i in range(1, stages + 1)) + " | cat"


def _nest(depth: int) -> str:
    """An xargs pipeline with a consumer, holding the same *depth* - 1 times in ``$( )``."""
    text = "ls c%d | xargs echo d%d | cat" % (depth, depth)
    for level in range(depth - 1, 0, -1):
        text = "ls c%d $(%s) | xargs echo d%d | cat" % (level, text, level)
    return text


def _frames(line: str) -> "list[str]":
    return [source for source, _tokens in _reader._shell_payload_walk_uncached(line)]


class TestTheWalkStaysSmall:
    """The second rebuild goes on its own way: frames are counted, never timed."""

    @pytest.mark.parametrize("stages", range(1, 9))
    def test_a_chain_of_xargs_stages_is_two_lines_of_frames(self, stages):
        # The line, one first rebuild per stage, one second rebuild per stage.
        assert len(_frames(_chain(stages))) == 2 * stages + 1

    def test_each_stage_of_a_chain_is_read_with_the_words_piped_to_it(self):
        frames = _frames(_chain(3))
        assert "echo a1 a0 | xargs echo a2 | xargs echo a3 | cat" in frames
        assert "echo a2 a1 a0 | xargs echo a3 | cat" in frames
        assert "echo a3 a2 a1 a0 | cat" in frames
        # The first rebuild's own line is the one the walk makes with it alone.
        assert "echo a3 | cat a0 a1 a2" in frames

    def test_a_relay_through_two_xargs_stages_is_refused_with_a_consumer(self):
        relay = "echo %s:/x | xargs echo | xargs git clone" % _S
        assert _denied_by(relay) == _RULE_GIT_TAR
        assert _denied_by(relay + " | cat") == _RULE_GIT_TAR

    @pytest.mark.parametrize("depth", range(1, 9))
    def test_nested_pipelines_add_less_than_one_frame_per_frame(self, depth, monkeypatch):
        line = _nest(depth)
        both = len(_frames(line))
        with monkeypatch.context() as patch:
            patch.setattr(_reader, "_xargs_pipe_rebuild", lambda tokens: "")
            alone = len(_frames(line))
        assert alone < both < 2 * alone


class TestFuzz:
    """Seeded lines: a consumer piped after the xargs command never changes the answer."""

    _PRODUCERS = ["echo %s", "printf '%s\\n'", "echo -n %s", "cat list.txt; echo %s"]
    _WORDS = [
        _S + ":/x",
        "127.0.0.1:/x",
        "ssh://" + _S + "/r",
        _REMOTE + ":/x",
        "ssh://" + _REMOTE + "/r",
        _S,
        _REMOTE,
        _NAME,
        _TOK,
        "vite",
        "README.md",
        "origin",
    ]
    _COMMANDS = [
        "git clone",
        "git fetch",
        "git ls-remote",
        "git add",
        "tar xf",
        "tar -cf out.tar",
        "ssh",
        "scp f",
        _PK + " -f",
        _KA,
        _NAME,
        "ls",
        "wc -l",
        "echo",
        "grep -l foo",
    ]
    _XARGS = ["xargs", "xargs -n1", "xargs -r", "sudo xargs"]
    _LEADS = ["", "cd /tmp; ", "true && "]

    def _line(self, rng: random.Random) -> str:
        return (
            rng.choice(self._LEADS)
            + rng.choice(self._PRODUCERS) % rng.choice(self._WORDS)
            + " | "
            + rng.choice(self._XARGS)
            + " "
            + rng.choice(self._COMMANDS)
        )

    @pytest.mark.timeout(300)
    def test_a_consumer_never_changes_the_answer(self):
        rng = random.Random(0xA5A5)  # fixed seed: deterministic
        consumers = sorted(_CONSUMERS.values())
        refused = 0
        for _ in range(400):
            alone = self._line(rng)
            answer = _denied_by(alone)
            refused += answer is not None
            piped = alone + rng.choice(consumers)
            assert _denied_by(piped) == answer, piped
        # The corpus holds both answers, so the comparison is not one-sided.
        assert 30 < refused < 350


class TestTheWordXargsAsAnArgument:
    """The second rebuild is for an ``xargs`` that runs, not for the word as data."""

    @pytest.mark.parametrize(
        "line",
        [
            "rg %s | grep -e xargs -e ssh | head" % _S,
            "grep %s logs.txt | grep -e xargs -e ssh | sort" % _S,
            "rg %s | grep xargs ssh | cat" % _S,
            "echo %s | echo xargs ssh | cat" % _S,
        ],
    )
    def test_a_search_for_the_word_has_no_second_rebuild(self, line):
        assert _reader._xargs_pipe_rebuild(_self_tokens(line)) == ""
        assert _denied_by(line) is None

    @pytest.mark.parametrize(
        "search",
        [
            "sudo grep -e xargs -e {verb}",
            "sudo -u root grep -e xargs -e {verb}",
            "env grep -e xargs -e {verb}",
            "env LC_ALL=C grep xargs {verb}",
            "nice grep xargs {verb}",
            "time grep xargs {verb}",
            "command grep xargs {verb}",
            "nohup grep xargs {verb}",
            "timeout 5 grep xargs {verb}",
            "man xargs {verb}",
            "which xargs {verb}",
            "type xargs {verb}",
        ],
    )
    @pytest.mark.parametrize(
        ("producer", "verb"),
        [
            ("rg %s" % _S, "ssh"),
            ("echo %s:/x" % _S, "git clone"),
            (f"pgrep -f {_NAME}", _K),
            (f"echo {_TOK}", _NAME),
        ],
    )
    def test_the_word_as_another_programs_argument_has_no_second_rebuild(
        self, search, producer, verb
    ):
        """Behind a wrapper the program is still the search, and the word is its argument."""
        for consumer in (" | head", " | cat"):
            line = producer + " | " + search.format(verb=verb) + consumer
            assert _reader._xargs_pipe_rebuild(_self_tokens(line)) == "", line
            assert _denied_by(line) is None, line

    @pytest.mark.parametrize(
        "launcher",
        [
            "sudo",
            "sudo -u root",
            "sudo -n",
            "env",
            "env A=1",
            "env -u A",
            "A=1",
            "time",
            "nice",
            "nice -n 5",
            "command",
            "nohup",
            "exec",
            "timeout 5",
            "stdbuf -oL",
            "!",
        ],
    )
    @pytest.mark.parametrize(
        ("producer", "program", "command", "rule"),
        [
            ("echo %s:/x" % _S, "xargs", "git clone", _RULE_GIT_TAR),
            ("echo %s" % _S, "xargs", "ssh", _RULE_SSH),
            (f"pgrep -f {_NAME}", "xargs -r", _K, _RULE_KILL),
            (f"echo {_TOK}", "/usr/bin/xargs", _NAME, _RULE_MINT),
        ],
    )
    def test_an_xargs_behind_a_launcher_keeps_it(self, launcher, producer, program, command, rule):
        """The wrappers and ``VAR=x`` words the program resolver steps over leave it running."""
        alone = f"{producer} | {launcher} {program} {command}"
        assert _denied_by(alone) == rule
        for consumer in (" | cat", "|cat", " 2>&1 | tail -1"):
            assert _denied_by(alone + consumer) == rule, alone + consumer

    def test_a_word_that_is_a_wrappers_option_value_is_passed_over(self):
        """``sudo -u <user>`` takes the next word as a user name, whatever it spells."""
        tokens = _self_tokens("echo %s | sudo -u xargs xargs ssh | cat" % _S)
        assert _reader._xargs_pipe_rebuild(tokens) == "ssh %s | cat" % _S
        tokens = _self_tokens("echo %s | sudo -u xargs ssh | cat" % _S)
        assert _reader._xargs_pipe_rebuild(tokens) == ""

    @pytest.mark.parametrize("count", [1, 40, 1600])
    def test_each_command_is_resolved_once_however_many_words_it_holds(self, count, monkeypatch):
        """Counted, never timed: the resolver is asked once per command, on that command's words."""
        seen: "list[int]" = []
        real = _argv_rules._program_index

        def counting(tokens, options=None, wrappers=None):
            seen.append(len(tokens))
            return real(tokens, options, wrappers)

        monkeypatch.setattr(_argv_rules, "_program_index", counting)
        searched = ["printf", "x", "|", "grep", *["-e", "xargs"] * count, "|", "head"]
        assert _reader._xargs_pipe_rebuild(searched) == ""
        assert seen == [2 * count + 1, 1]
        seen.clear()
        chained = ["echo", _S, *["|", "xargs"] * count, "|", "xargs", "ssh", "|", "cat"]
        assert _reader._xargs_pipe_rebuild(chained) == "ssh %s | cat" % _S
        assert seen == [1] * count + [2]

    @pytest.mark.parametrize(
        ("line", "rule"),
        [
            (f"echo {_NAME} | grep -v xargs | xargs {_PK} -f", _RULE_KILL),
            (f"pgrep -f {_NAME} | tee xargs | xargs {_K}", _RULE_KILL),
            (f"echo {_TOK} | grep -v xargs | xargs {_NAME}", _RULE_MINT),
            ("echo %s:/x | grep -v xargs | xargs git clone" % _S, _RULE_GIT_TAR),
            ("echo %s | grep -v xargs | xargs ssh" % _S, _RULE_SSH),
        ],
    )
    def test_the_xargs_that_runs_is_read_past_a_word_that_does_not(self, line, rule):
        assert _denied_by(line) == rule
        for consumer in sorted(_CONSUMERS.values()):
            assert _denied_by(line + consumer) == rule, line + consumer

    @pytest.mark.parametrize(
        ("line", "rule"),
        [
            (f"echo {_NAME} | xargs {_PK} -f >& f", _RULE_KILL),
            (f"echo {_TOK} | xargs {_NAME} >& f", _RULE_MINT),
            ("echo %s:/x | xargs git clone >& f" % _S, _RULE_GIT_TAR),
        ],
    )
    def test_a_redirect_that_ends_in_an_ampersand_does_not_end_the_command(self, line, rule):
        assert _denied_by(line) == rule
        for consumer in sorted(_CONSUMERS.values()):
            assert _denied_by(line + consumer) == rule, line + consumer


class TestTheGitTarFloorPairsWithoutTheSecondRebuild:
    """The git/tar floor reads a typed line as written and lowered and pairs the frames.

    A variable that holds an option word is a word as written and no word once its value
    is filled in, so the second rebuild is a frame in one reading and none in the other.
    The floor pairs the two readings on the walk without that rebuild.
    """

    # An option word in a variable, used by the command that feeds ``xargs -I{}``, a
    # consumer after the xargs command, and a capital letter somewhere in the line.
    _OPTION_VARIABLE_LINES = (
        "g=-C; ls ${g} | xargs -I{} cp {} ${g}/ | cat",
        "g=-C; echo ${g} | xargs -I{} echo {} | cat",
        "g=-C; ls ${g} | xargs -I{} echo {} ${g}/ | cat",
        "FLAGS=-la; ls $FLAGS | xargs -I{} echo {} | head",
        "FLAGS=-la; ls $FLAGS | xargs -I{} cp {} out/ | sort",
        "OPTS=--color; ls ${OPTS} | xargs -I{} echo {} | tee Listing.txt",
    )

    @pytest.mark.parametrize("line", _OPTION_VARIABLE_LINES)
    def test_an_option_word_in_a_variable_that_feeds_xargs_is_allowed(self, line):
        assert _denied_by(line) is None
        assert _denied_by(line.rsplit(" | ", 1)[0]) is None

    @pytest.mark.parametrize("line", _OPTION_VARIABLE_LINES)
    def test_a_transport_beside_such_a_line_is_still_refused(self, line):
        transport = "echo %s:/x | xargs git clone | cat" % _S
        assert _denied_by(line + "; " + transport) == _RULE_GIT_TAR
        assert _denied_by(transport + "; " + line) == _RULE_GIT_TAR

    @pytest.mark.parametrize("host", _SELF_HOSTS)
    def test_a_transport_whose_host_word_follows_an_option_variable_is_refused(self, host):
        line = "G=-C; echo ${G} %s:/x | xargs git clone | cat" % host
        assert _denied_by(line) == _RULE_GIT_TAR

    def test_the_walk_without_the_second_rebuild_is_the_walk_with_it_switched_off(
        self, monkeypatch
    ):
        rng = random.Random(20261204)  # fixed seed: deterministic
        fuzz = TestFuzz()
        tails = TestTheSecondRebuildOnlyAddsRefusals._TAILS
        lines = [fuzz._line(rng) + rng.choice(tails) for _ in range(120)]
        lines += [_chain(3), _nest(3), *self._OPTION_VARIABLE_LINES]
        without = [
            _reader._shell_payload_walk_uncached(line, pipe_rebuilds=False) for line in lines
        ]
        with monkeypatch.context() as patch:
            patch.setattr(_reader, "_xargs_pipe_rebuild", lambda tokens: "")
            switched_off = [_reader._shell_payload_walk_uncached(line) for line in lines]
        assert without == switched_off
        # Some of these lines do get a second rebuild, so the comparison says something.
        assert any(
            len(_reader._shell_payload_walk_uncached(line)) > len(frames)
            for line, frames in zip(lines, without)
        )
