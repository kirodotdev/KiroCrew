"""One deny judgement reads each text once, and reading once changes no verdict.

``security.call_views`` lets a pure reader keep its answers for the length of one
``is_denied`` call. Two things have to hold for that to be safe, and each has its
tests here.

The verdict is the same with the memo and without. Every corpus row is judged
twice: by ``is_denied`` as the gate calls it, and by the same function with no call
memo open, where every reader computes afresh. A reader that is not pure, or a
shared answer some caller edited, shows up as two verdicts for one command. The
corpus is the shortest command per refusal the gate's own tests exercise and a
spread of commands they expect to pass (``fixtures/deny_gate_call_sharing_corpus.json``,
inputs only), the security conductor's golden paths, and generated long commands.

Nothing outlives the call. The memo opens when a call starts and is dropped when it
returns, so no verdict can depend on an earlier one.
"""

from __future__ import annotations

import ast
import json
import shlex
from pathlib import Path

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

from kiro_crew.hooks import TOOL_DENY, HookManager
from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.security import is_denied, shell_commands, shell_normalizer
from kiro_crew.security.call_views import (
    _CALL_VIEWS,
    once_per_call,
    read_cut_short,
    sharing_views,
)

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


@pytest.fixture(autouse=True)
def _no_remote_host_is_looked_up(_floor_monkeypatch):
    """A few corpus rows name a remote host, and the gate asks DNS whether a host is
    this machine. A test reaches no host but loopback, so that answer is fixed here,
    as the ssh rows' own tests fix it: not this machine."""
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)


_TEST_DIR = Path(__file__).parent
_FIXTURE = _TEST_DIR / "fixtures" / "deny_gate_call_sharing_corpus.json"
_GOLDEN_PATHS = (
    _TEST_DIR.parent
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "security-conductor"
    / "golden-paths.json"
)


def _python_heredoc(lines: int) -> str:
    body = "\n".join(
        f"print('line {i}:', compute_total(rows[{i}], scale=1.5))" for i in range(lines)
    )
    return f"python3 - <<'EOF'\nimport json\n{body}\nEOF"


def _one_line(chars: int) -> str:
    base = (
        "grep -rn --include='*.py' 'def compute_total' src/kiro_crew/dashboard src/kiro_crew/acp "
    )
    return (base * (chars // len(base) + 1))[:chars].rstrip()


_LONG_LINE = _one_line(1000)

#: Long commands, where one judgement asks the same reader about the same text most often.
_GENERATED = [
    *(_python_heredoc(lines) for lines in (1, 10, 50)),
    *(_one_line(chars) for chars in (100, 1000, 3000)),
    *(" && ".join(f"test -f build/out-{i}.json" for i in range(parts)) for parts in (2, 10, 50)),
    "bash <<'EOF'\n" + "\n".join(f"echo step {i} && ls -la out-{i}" for i in range(20)) + "\nEOF",
    "bash -c " + shlex.quote("; ".join(f"echo {i} | tee log-{i}.txt" for i in range(20))),
    " ; ".join(f'X{i}=$HOME/dir-{i}; ls "$X{i}"' for i in range(20)),
]


def _corpus() -> list[str]:
    rows = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    golden = json.loads(_GOLDEN_PATHS.read_text(encoding="utf-8"))["golden_paths"]
    commands = [
        *rows["refused"],
        *rows["allowed"],
        *(row["command_or_flow"] for row in golden if row["kind"] == "shell"),
        *_GENERATED,
    ]
    return list(dict.fromkeys(commands))


_CORPUS = _corpus()


def test_the_corpus_holds_refusals_passes_and_long_commands():
    """A corpus that lost a part would still pass every row it has left."""
    rows = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    assert len(rows["refused"]) >= 50 and len(rows["allowed"]) >= 100
    assert all(is_denied(command) for command in rows["refused"])
    assert len(_CORPUS) >= len(rows["refused"]) + len(rows["allowed"]) + len(_GENERATED)


@pytest.mark.parametrize("command", _CORPUS, ids=[f"row{i}" for i in range(len(_CORPUS))])
def test_a_shared_call_and_an_unshared_call_give_one_verdict(command):
    # beneath the script-block reading
    unshared = is_denied.__wrapped__.__wrapped__.__wrapped__.__wrapped__(command)
    assert _CALL_VIEWS.get() is None
    assert is_denied(command) == unshared
    assert _CALL_VIEWS.get() is None


class _CountingShlex:
    """``shlex`` as the normalizer sees it, noting each text handed to ``split``."""

    def __init__(self) -> None:
        self.split_texts: list[str] = []

    def split(self, text, *args, **kwargs):  # type: ignore[no-untyped-def]
        self.split_texts.append(text)
        return shlex.split(text, *args, **kwargs)

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        return getattr(shlex, name)


@pytest.mark.parametrize(
    "command",
    [
        "echo ok",
        "grep -rn foo src | sort | head -5",
        _LONG_LINE,
        "bash -c 'make lint && make test' 2>&1 | tee build.log",
        'OUT=$HOME/out; mkdir -p "$OUT" && ls "$OUT"',
    ],
    ids=["one-word", "pipeline", "long-line", "nested-shell", "assignment"],
)
def test_one_gate_call_tokenizes_each_text_once(monkeypatch, command):
    counting = _CountingShlex()
    monkeypatch.setattr(shell_normalizer, "shlex", counting)
    assert is_denied(command) is None
    assert counting.split_texts
    assert len(counting.split_texts) == len(set(counting.split_texts))


_COMMIT_LINE = "Keep the shell reader cheap when a commit body is long and wrapped.\n"
_COMMIT_BODY = _COMMIT_LINE * (8192 // len(_COMMIT_LINE) + 1)


@pytest.mark.parametrize(
    "command",
    [
        f"git commit -m \"$(cat <<'EOF'\n{_COMMIT_BODY}EOF\n)\"",
        f"gh pr create --title t --body \"$(cat <<'EOF'\n{_COMMIT_BODY}EOF\n)\"",
    ],
    ids=["commit-8k", "pr-body-8k"],
)
def test_an_8k_heredoc_body_is_paren_walked_a_bounded_number_of_times(monkeypatch, command):
    """Agents write commit and PR bodies as ``"$(cat <<'EOF' ... EOF)"``. Each floor asks
    where that substitution closes; inside one judgement the answer is read once, not once
    per asking floor (an unshared judgement walks the 8 KB body over a hundred times).
    A count, not a clock: the number of walks is fixed by the code, not the runner."""
    from kiro_crew.security import shell_normalizer_walk as walk

    walked: list[int] = []
    real = walk._close_paren_walk

    def counting(text, *args):  # type: ignore[no-untyped-def]
        walked.append(len(text))
        return real(text, *args)

    monkeypatch.setattr(walk, "_close_paren_walk", counting)
    assert is_denied(command) is None
    assert walked
    assert len(walked) <= 32


def test_a_marked_reader_keys_on_every_argument_and_keyword():
    asked: list[tuple] = []

    @once_per_call(fresh=list)
    def reader(text: str, start: int = 0, *, flag: bool = False) -> list[str]:
        asked.append((text, start, flag))
        return [text[start:], str(flag)]

    @sharing_views
    def call() -> list[list[str]]:
        return [reader("ab"), reader("ab", 1), reader("ab", flag=True), reader("ab", 1)]

    assert call() == [["ab", "False"], ["b", "False"], ["ab", "True"], ["b", "False"]]
    assert asked == [("ab", 0, False), ("ab", 1, False), ("ab", 0, True)]


def test_outside_a_call_a_marked_reader_computes_every_time():
    asked: list[str] = []

    @once_per_call()
    def reader(text: str) -> str:
        asked.append(text)
        return text.upper()

    assert _CALL_VIEWS.get() is None
    assert [reader("a"), reader("a")] == ["A", "A"]
    assert asked == ["a", "a"]


def test_inside_one_call_a_marked_reader_computes_each_text_once():
    asked: list[str] = []

    @once_per_call()
    def reader(text: str) -> str:
        asked.append(text)
        return text.upper()

    @sharing_views
    def call() -> list[str]:
        return [reader("a"), reader("b"), reader("a"), reader("")]

    assert call() == ["A", "B", "A", ""]
    assert asked == ["a", "b", ""]


def test_two_marked_readers_never_share_an_answer():
    @once_per_call()
    def upper(text: str) -> str:
        return text.upper()

    @once_per_call()
    def doubled(text: str) -> str:
        return text + text

    @sharing_views
    def call() -> tuple[str, str, str]:
        return upper("ab"), doubled("ab"), upper("ab")

    assert call() == ("AB", "abab", "AB")


def test_each_caller_gets_its_own_copy_of_a_mutable_answer():
    @once_per_call(fresh=list)
    def words(text: str) -> list[str]:
        return text.split()

    @sharing_views
    def call() -> tuple[list[str], list[str]]:
        first = words("a b")
        first.append("edited")
        second = words("a b")
        second.clear()
        return first, words("a b")

    first, third = call()
    assert first == ["a", "b", "edited"]
    assert third == ["a", "b"]


def test_an_answer_that_raised_is_not_kept():
    asked: list[str] = []

    @once_per_call()
    def reader(text: str) -> str:
        asked.append(text)
        raise ValueError(text)

    @sharing_views
    def call() -> None:
        for _ in range(2):
            with pytest.raises(ValueError):
                reader("a")

    call()
    assert asked == ["a", "a"]


def test_nothing_is_kept_between_calls():
    asked: list[str] = []

    @once_per_call()
    def reader(text: str) -> str:
        asked.append(text)
        return text

    @sharing_views
    def call() -> str:
        assert _CALL_VIEWS.get() == {}
        return reader("a") + reader("a")

    assert call() == "aa"
    assert _CALL_VIEWS.get() is None
    assert call() == "aa"
    assert asked == ["a", "a"]


def test_a_call_that_raises_drops_its_memo():
    @sharing_views
    def call() -> None:
        raise RuntimeError("the call failed")

    with pytest.raises(RuntimeError):
        call()
    assert _CALL_VIEWS.get() is None


def test_one_judgement_resolves_the_effective_deny_set_once(monkeypatch):
    """The enabled rule ids and the deny-rules tier read one resolution of the set."""
    resolved: list[object] = []
    real = HookManager._effective_denied

    def counting(self, ctx):  # type: ignore[no-untyped-def]
        resolved.append(ctx)
        return real(self, ctx)

    monkeypatch.setattr(HookManager, "_effective_denied", counting)
    command = "git status --short | head -5"
    result = HookManager().on_tool_call(
        command,
        tool_kind="execute",
        raw_params={"command": command, "cwd": "/tmp"},
        command=command,
        is_shell=True,
        kas_builtin_ids=True,
        harness_builtin_tool="execute_bash",
        session_key="dashboard:test-deny-set-once",
        agent="kirocrew",
        resolved_agent="kirocrew",
    )
    assert result.action != TOOL_DENY
    assert len(resolved) == 1


def test_two_gate_calls_share_no_entry_and_nothing_survives_either(monkeypatch):
    """The memo's life is one ``is_denied`` call: each call opens its own and drops it."""
    from kiro_crew.security import deny_gate

    memos: list[dict] = []
    real = deny_gate._deny_pattern_passes

    def noting(*args, **kwargs):  # type: ignore[no-untyped-def]
        memos.append(_CALL_VIEWS.get())
        return real(*args, **kwargs)

    monkeypatch.setattr(deny_gate, "_deny_pattern_passes", noting)
    assert is_denied("echo first-marker | sort") is None
    assert _CALL_VIEWS.get() is None
    assert is_denied("echo second-marker | sort") is None
    assert _CALL_VIEWS.get() is None
    first, second = memos
    assert first and second and first is not second
    assert any("first-marker" in str(key) for key in first)
    assert not any("first-marker" in str(key) for key in second)
    assert not any("second-marker" in str(key) for key in first)


def test_a_reader_with_a_state_is_read_again_under_another_state():
    mode = ["a"]
    asked: list[str] = []

    @once_per_call(state=lambda: mode[0])
    def reader(text: str) -> str:
        asked.append(text + mode[0])
        return text + mode[0]

    @sharing_views
    def call() -> list[str]:
        answers = [reader("x")]
        mode[0] = "b"
        answers.append(reader("x"))
        mode[0] = "a"
        return [*answers, reader("x")]

    assert call() == ["xa", "xb", "xa"]
    assert asked == ["xa", "xb"]


def test_a_reader_of_words_takes_a_list_and_keys_on_what_it_holds():
    asked: list[tuple] = []

    @once_per_call(fresh=set, words=True)
    def reader(words: list[str], other: list[str] | None = None) -> set[str]:
        asked.append((tuple(words), other and tuple(other)))
        return {*words, *(other or ())}

    @sharing_views
    def call() -> list[set[str]]:
        words = ["a", "b"]
        answers = [reader(words), reader(["a", "b"]), reader(words, other=["c"])]
        answers[0].clear()
        words.append("d")
        return [*answers[1:], reader(words), reader(["a", "b"])]

    assert call() == [{"a", "b"}, {"a", "b", "c"}, {"a", "b", "d"}, {"a", "b"}]
    assert asked == [(("a", "b"), None), (("a", "b"), ("c",)), (("a", "b", "d"), None)]


def test_a_bounded_reader_keeps_no_more_than_its_bound_and_answers_the_same():
    asked: list[str] = []

    @once_per_call(most=5)
    def reader(text: str) -> str:
        asked.append(text)
        return text.upper()

    @sharing_views
    def call() -> list[str]:
        return [reader(text) for text in ("abc", "defg", "de", "abc", "defg", "de")]

    assert call() == ["ABC", "DEFG", "DE", "ABC", "DEFG", "DE"]
    assert asked == ["abc", "defg", "de", "defg"]  # the long one is read afresh each time
    assert call() and len(asked) == 8  # nothing is kept between calls


def test_an_answer_that_rests_on_a_read_out_of_stack_is_not_kept():
    """Nor is the answer of a reader that called it: a caller less deep reads both in full."""
    deep = [True]
    asked: list[str] = []

    @once_per_call()
    def inner(text: str) -> str:
        asked.append(text)
        if deep[0]:
            read_cut_short()
            return ""
        return text

    @once_per_call()
    def outer(text: str) -> str:
        return f"<{inner(text)}>"

    @sharing_views
    def call() -> list[str]:
        answers = [outer("x"), inner("x")]
        deep[0] = False
        return [*answers, *(outer("x") for _ in range(3)), inner("x")]

    assert call() == ["<>", "", "<x>", "<x>", "<x>", "x"]
    assert len(asked) == 3  # two in the deep, one after: what is read in full then is kept


def test_tokens_that_a_deep_caller_could_not_read_are_read_again(monkeypatch):
    real = shell_normalizer.normalize_shell_command
    failures = [RecursionError()]

    def once_too_deep(text: str) -> list[str]:
        if failures:
            raise failures.pop()
        return real(text)

    monkeypatch.setattr(shell_normalizer, "normalize_shell_command", once_too_deep)

    @sharing_views
    def call() -> list[list[str]]:
        return [shell_normalizer._self_tokens("rm x") for _ in range(2)]

    assert call() == [[], ["rm", "x"]]


#: A note with code marks, a stray apostrophe and an ssh word, as an agent writes one.
_NOTE = "it's \\`ssh b\\` in \\$(y), see \\`X=1 a\\`. " * 6


def test_a_text_that_many_walks_meet_is_read_once(monkeypatch):
    """The floors walk one line in several readings, and each walk meets the same nested texts."""
    read: list[str] = []
    real = shell_commands._program_words_bare

    def counting(text: str) -> str:
        read.append(text)
        return real(text)

    monkeypatch.setattr(shell_commands, "_program_words_bare", counting)
    assert is_denied(f'gh pr create --body "{_NOTE}"') is None
    assert len(read) > 50
    assert len(read) == len(set(read))


@pytest.mark.parametrize(
    "command", [f'echo "{_NOTE}"; kirocrew restart', f'echo "{_NOTE}`kirocrew restart`"']
)
def test_a_command_beside_such_a_note_is_refused_in_a_shared_and_an_unshared_call(command):
    unshared = is_denied.__wrapped__.__wrapped__.__wrapped__.__wrapped__(command)
    assert unshared is not None and is_denied(command) == unshared


def _free_names(node: ast.AST, renamed: dict[str, str]) -> set[str]:
    """The names *node* takes from its module, or from a module it names, as defined there."""
    own = {n.arg for n in ast.walk(node) if isinstance(n, ast.arg)}
    own |= {
        n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    }
    own |= {n.name for n in ast.walk(node) if isinstance(n, ast.FunctionDef) and n is not node}
    found = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} - own
    found |= {
        n.attr
        for n in ast.walk(node)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id not in own
    }
    return {renamed.get(name, name) for name in found}


def _flags_outside_the_key(sources: list[str]) -> dict[str, set[str]]:
    """For each kept reader in *sources*, the context variables its answer can depend on,
    through every function it can call, that its ``state`` does not read."""
    uses: dict[str, set[str]] = {}
    flags: set[str] = set()
    states: dict[str, str | None] = {}
    for tree in map(ast.parse, sources):
        renamed = {
            a.asname: a.name
            for n in ast.walk(tree)
            if isinstance(n, ast.ImportFrom)
            for a in n.names
            if a.asname
        }
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
                if ast.unparse(node.value.func).endswith("ContextVar"):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    flags |= {ast.unparse(target) for target in targets}
            if not isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                continue
            marks = [
                mark
                for mark in node.decorator_list
                if isinstance(mark, ast.Call) and ast.unparse(mark.func).endswith("once_per_call")
            ]
            for mark in marks:
                named = [ast.unparse(k.value) for k in mark.keywords if k.arg == "state"]
                states[node.name] = named[0] if named else None
            node.decorator_list = []
            uses[node.name] = uses.get(node.name, set()) | _free_names(node, renamed)

    uses.pop("read_cut_short", None)  # it only says that an answer is not to be kept
    uses.pop("note_row", None)  # and it that a verdict is not

    def reached(name: str) -> set[str]:
        met, left = {name}, [name]
        while left:
            new = uses.get(left.pop(), set()) - met
            met |= new
            left += new
        return met & flags

    missing = {
        name: reached(name) - (reached(state) if state else set()) for name, state in states.items()
    }
    return {name: names for name, names in missing.items() if names}


def test_every_context_flag_a_kept_reader_can_read_is_in_its_key():
    """A flag that changes an answer but not its key hands one reading the other's answer."""
    folder = Path(_argv_floor.__file__).parent
    missing = _flags_outside_the_key([p.read_text("utf-8") for p in sorted(folder.glob("*.py"))])
    # Each takes one thing from the call's own memo, and it decides no answer but by the key.
    assert missing == {
        "_git_push_name_may_run": {"_CALL_VIEWS"},  # the submitted line, fixed for the call
        "_frame_payloads": {"_CALL_VIEWS"},  # an answer kept there under the same words
        "_self_tokens": {"_CALL_VIEWS"},  # the substitution budget: once spent, a refusal
        "_masked_script": {"_CALL_VIEWS"},  # heredoc spans, kept there under the same text
    }


def test_the_search_for_flags_follows_calls_modules_and_new_names():
    flags = "A = ContextVar('a')\nB: object = contextvars.ContextVar('b')\n"
    helpers = "def deep():\n    return m.B.get()\n\n\ndef both():\n    return A.get(), B.get()\n"
    readers = (
        "from x import deep as d\n"
        "@once_per_call()\ndef bad(t):\n    return [d() for _ in t]\n"
        "@once_per_call(state=both)\ndef good(t):\n    return A.get(), d()\n"
        "@once_per_call()\ndef pure(A):\n    return A\n"
    )
    assert _flags_outside_the_key([flags, helpers, readers]) == {"bad": {"B"}}
