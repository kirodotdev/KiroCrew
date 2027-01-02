"""The deny gate reads a command once per check, and no shortcut changes an answer.

* **A shared answer is the answer.** Each time ``once_per_call`` hands out a reader's kept answer,
  the reader is asked again on the spot and must say the same, so an input the key leaves out (a
  context variable its ``state=`` does not name), or an answer a caller edited, fails.
* **A shortcut skips only work.** Some readers return at once when the text holds none of the
  characters they act on, and two passes are left out when they could only repeat an answer.
  Each such test is taken out of the function (``_without``) and both forms are asked the same.

The budget at the end counts how often a judgement walks the text, never how long it took.
"""

from __future__ import annotations

import ast
import collections
import functools
import inspect
import sys
import textwrap
from collections.abc import Callable, Iterable
from typing import Any

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from deny_gate_generated_commands import CommandGenerator
from deny_judgement_helpers import SEED, AuditRows, gate_commands, outcome

from kiro_crew import platform_compat
from kiro_crew.security import (
    argv_floor,
    argv_floor_git,
    argv_floor_git_tar,
    argv_floor_ssh,
    argv_floor_ssh_words,
    deny_gate,
    deny_gate_memory,
    is_denied,
    shell_normalizer,
    shell_normalizer_walk,
)
from kiro_crew.security.call_views import (
    _CALL_VIEWS,
    SUBSTITUTION_BUDGET_CHARS,
    sharing_views,
    substitution_budget_spent,
)

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


@pytest.fixture(autouse=True)
def _every_ask_is_judged_and_asks_no_dns(_floor_monkeypatch):
    _floor_monkeypatch.setattr(deny_gate_memory, "_is_kept", lambda *_: False)
    _floor_monkeypatch.setattr(argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> AuditRows:
    log = AuditRows()
    monkeypatch.setattr(deny_gate, "sel", lambda: log)
    return log


def _near_the_budget() -> list[str]:
    """Commands whose variable uses add about as much text as one check may add."""
    return [
        f"X={'a' * size}; echo " + "$X " * uses
        for size in (1_000, 2_500)
        for uses in (7, 8, 9, 19, 20, 21, 22)
        if size * uses < 2 * SUBSTITUTION_BUDGET_CHARS
    ]


# ── a shared answer is the answer ────────────────────────────────────────────


class _AskedAgain(dict[Any, Any]):
    """A call's views that check each answer a marked reader is handed from them."""

    def __init__(self) -> None:
        super().__init__()
        self.checked: collections.Counter[str] = collections.Counter()
        self._checking = False

    def __getitem__(self, key: Any) -> Any:
        kept = super().__getitem__(key)
        if not self._checking and isinstance(key, tuple) and inspect.isfunction(key[0]):
            fn, args, *more = key  # then the keyword items if it was given any, then its state
            named = bool(more) and all(isinstance(i, tuple) and i[0] in _names(fn) for i in more[0])
            self._checking = True
            try:
                fresh = fn(*args, **(dict(more[0]) if named else {}))
            finally:
                self._checking = False
            # Past the substitution budget a variable stays as written, and the gate refuses.
            assert (
                fresh == kept or substitution_budget_spent()
            ), f"{fn.__module__}.{fn.__name__} gives two answers in one call"
            self.checked[fn.__name__] += 1
        return kept


def _names(fn: Callable[..., Any]) -> tuple[str, ...]:
    return fn.__code__.co_varnames[: fn.__code__.co_argcount + fn.__code__.co_kwonlyargcount]


def _beneath_the_views() -> Callable[..., "str | None"]:
    """``is_denied`` with no call memo of its own, for a test that opens one."""
    judge: Any = is_denied
    while judge.__wrapped__.__code__ is not sharing_views(lambda: None).__code__:
        judge = judge.__wrapped__
    return judge.__wrapped__.__wrapped__


@pytest.mark.parametrize("rows", ["every-row", "shipped-default"])
def test_an_answer_read_once_is_the_answer_every_later_asker_would_get(audit, rows):
    judge = _beneath_the_views()
    checked: collections.Counter[str] = collections.Counter()
    denied: "list[str] | None" = None if rows == "every-row" else []
    for command in [*gate_commands(250), *_near_the_budget()]:
        views = _AskedAgain()
        before = _CALL_VIEWS.get()
        _CALL_VIEWS.set(views)
        try:
            verdict = judge(command, denied_regexes=denied)
        finally:
            _CALL_VIEWS.set(before)
        assert verdict == is_denied(command, denied_regexes=denied), command
        checked += views.checked
    # Readers were asked more than once, so the check ran on them.
    for reader in ("_self_cli_calls", "_self_tokens", "_frame_payloads", "_masked_script"):
        assert checked[reader], reader


# ── a shortcut skips only work ───────────────────────────────────────────────


def _without(function: Any, *guards: str) -> Any:
    """*function* compiled again with each ``if`` on one of *guards* taken out, body and all.

    Each guard must be found exactly once, so a reworded one fails here and not silently.
    """
    function = inspect.unwrap(function)
    wanted = [ast.unparse(ast.parse(guard, mode="eval")) for guard in guards]
    found: list[str] = []

    class _Drop(ast.NodeTransformer):
        def visit_If(self, node: ast.If) -> ast.AST:
            self.generic_visit(node)
            if ast.unparse(node.test) in wanted:
                found.append(ast.unparse(node.test))
                return ast.Pass()
            return node

    tree = _Drop().visit(ast.parse(textwrap.dedent(inspect.getsource(function))))
    assert sorted(found) == sorted(wanted), f"{function.__name__}: found {found}"
    tree.body[0].decorator_list = []
    scope: dict[str, Any] = {}
    # The source is one of this repository's own functions, no external input.
    # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    exec(
        compile(ast.fix_missing_locations(tree), function.__code__.co_filename, "exec"),
        function.__globals__,
        scope,
    )
    return scope[function.__name__]


def _texts() -> list[str]:
    """Whole commands, their pieces, and each with its quoted separators masked."""
    commands = CommandGenerator(SEED + 1).lines(1_200)
    pieces = [word for command in commands for word in command.split(" ")]
    lines = [line for command in commands for line in command.split("\n")]
    masked = [argv_floor_ssh._mask_quoted_separators(command) for command in commands]
    return list(dict.fromkeys([*commands, *pieces, *lines, *masked]))


_TEXT_SHORTCUTS = [
    (argv_floor_ssh_words._unmask_separators, "_SENTINEL_RE.search(text) is None"),
    (
        shell_normalizer_walk._substitution_bodies,
        "not any(opener in text for opener in _SUBSTITUTION_OPENERS)",
    ),
]


def _differences(
    first: Callable[[Any], Any], second: Callable[[Any], Any], asked: Iterable[Any]
) -> list[Any]:
    return [what for what in asked if first(what) != second(what)]


@pytest.mark.parametrize(
    "function, guard", _TEXT_SHORTCUTS, ids=[fn.__name__ for fn, _guard in _TEXT_SHORTCUTS]
)
def test_a_text_without_the_characters_a_reader_acts_on_reads_the_same(function, guard):
    texts = _texts()
    read, full = inspect.unwrap(function), _without(function, guard)
    assert not _differences(read, full, texts)
    if function is shell_normalizer_walk._substitution_bodies:  # a script's source, too
        raw = functools.partial(functools.partial, raw_source=True)
        assert not _differences(raw(read), raw(full), texts)


def test_words_without_push_hold_no_git_push_pair():
    read = argv_floor_git._has_git_push_word_pair
    full = _without(read, 'not any("push" in token for token in tokens)')
    argvs = [shell_normalizer._shell_tokens(text) for text in gate_commands(1_500)]
    pairs = [(git, word) for git in ("git", "(git") for word in ("push", "push)", "pull")]
    argvs += [[*argv, *pair] for argv in argvs[:300] for pair in pairs]
    assert not _differences(read, full, [argv for argv in argvs if argv])
    assert read([]) is False


@pytest.mark.parametrize("rows", ["every-row", "shipped-default"])
@pytest.mark.parametrize(
    "module, name, guards",
    [
        (argv_floor_git_tar, "_read_at_both_splits", ("glue and not met",)),
        (deny_gate, "_deny_pattern_passes", ("not all_patterns",)),
    ],
    ids=["glued-boundaries", "pattern-passes"],
)
def test_a_pass_left_out_could_only_repeat_an_answer(
    monkeypatch, audit, module, name, guards, rows
):
    """The verdict, its notes and its audit rows, with the pass left out and with it run."""
    denied: "list[str] | None" = None if rows == "every-row" else []
    commands = [*gate_commands(350), *_near_the_budget()]
    short = [outcome(audit, command, denied) for command in commands]
    monkeypatch.setattr(module, name, _without(getattr(module, name), *guards))
    full = [outcome(audit, command, denied) for command in commands]
    assert full == short
    assert sum(verdict is not None for verdict, _notes, _rows in short) > 50


# ── how often one check walks the text ───────────────────────────────────────

_FILES = " ".join(f"test/unit/test_{n}.py" for n in range(20))
_EVERYDAY = {
    "listing": "ls -la src",
    "test run": f"pytest -q -k case_7 --maxfail=1 -p no:cacheprovider {_FILES}",
    "pipeline": "cd /work/r1 && git log --oneline -n 7 | head -20 && grep -rn 'x7' src"
    " --include='*.py' | sort | uniq -c > o7.txt",
    "heredoc": "python3 - <<'EOF'\nimport json\nprint(json.dumps({'a': 1}))\nEOF",
}


def _walk_steps(call: Callable[[], Any]) -> int:
    """How often the one quote-state walk is resumed while *call* runs: once per character."""
    walk = shell_normalizer_walk._iter_shell_chars.__code__
    steps = [0]

    def seen(frame: Any, event: str, arg: Any) -> None:
        steps[0] += event == "call" and frame.f_code is walk

    before = sys.getprofile()
    sys.setprofile(seen)
    try:
        call()
    finally:
        sys.setprofile(before)
    return steps[0]


@pytest.mark.parametrize(
    "windows, name, shipped_default, every_row",
    [
        (False, "listing", 2, 4),
        (False, "test run", 2, 6),
        (False, "pipeline", 4, 12),
        (False, "heredoc", 9, 32),
        (True, "heredoc", 18, 64),  # a script of several lines is read for two shells
    ],
)
def test_a_check_walks_an_everyday_command_a_few_times(
    monkeypatch, windows, name, shipped_default, every_row
):
    """Whole-text walks per check. A floor that walks the text again for itself adds its own
    walks to every command, so this is where twenty of them would show."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    command = _EVERYDAY[name]
    for denied, walks in (([], shipped_default), (None, every_row)):
        is_denied(command, denied_regexes=denied)  # what a first call loads is not counted
        steps = _walk_steps(lambda: is_denied(command, denied_regexes=denied))  # noqa: B023
        assert steps <= walks * (len(command) + 1), (steps / len(command), walks)
    # The count itself counts: a quoted newline is only found by the walk.
    assert _walk_steps(lambda: is_denied("echo 'a\nb'\nls", denied_regexes=[])) > 0
