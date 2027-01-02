"""The deny gate answers a repeated allow from memory, and says what a judgement would say.

* **A repeat judges nothing.** The budget counts judgements, never time.
* **A kept answer is a judgement's answer.** The call-sharing corpus and generated lines are asked
  twice. Each answer, its notes and its audit rows equal those of the gate with its memory off.
  ``DENY_GATE_MEMORY_LINES`` sets how many generated lines one run asks about.
* **The key holds what an allow depends on.** Each argument of the gate is in it, and a trace of
  the judgement of every kept allow finds no read outside it.
* **Everything else is judged each time.**
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import source_corpus
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from deny_judgement_helpers import AuditRows, OutsideReads, gate_commands, outcome

from kiro_crew import hooks, platform_compat, security
from kiro_crew.platform.context import current_context
from kiro_crew.platform.security_authority import PolicyAuthority
from kiro_crew.security import (
    argv_floor,
    deny_audit_rows,
    deny_gate,
    deny_gate_memory,
    is_denied,
)
from kiro_crew.security.denied_rules import PIN_ONLY_DENIED_RULES, EffectiveDenied
from kiro_crew.shell_audit_log import (
    _POSIX_AUDIT_HOOK_PREFIX,
    previous_windows_audit_hook_command,
    windows_audit_hook_command,
)

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_LINES = int(os.environ.get("DENY_GATE_MEMORY_LINES", "150"))


@pytest.fixture(autouse=True)
def _a_home_and_no_lookup(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """``~`` has a home in both variables it is read from, and no test asks DNS about a host."""
    _floor_monkeypatch.setenv("HOME", str(tmp_path))
    _floor_monkeypatch.setenv("USERPROFILE", str(tmp_path))
    _floor_monkeypatch.setattr(argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> AuditRows:
    log = AuditRows()
    monkeypatch.setattr(deny_gate, "sel", lambda: log)
    return log


@pytest.fixture
def judged(monkeypatch: pytest.MonkeyPatch, audit: AuditRows) -> list[str]:
    """Each text the gate judges, in order. A kept answer adds none."""
    texts: list[str] = []
    real = deny_gate._nested_past_cap

    def counted(text: str) -> bool:
        texts.append(text)
        return real(text)

    monkeypatch.setattr(deny_gate, "_nested_past_cap", counted)
    return texts


def _every_row() -> list[str]:
    """Every shipped rule on, the pin-only ones too: the most a judgement ever reads."""
    pins = [rule.id for rule in PIN_ONLY_DENIED_RULES]
    return security.compute_effective_denied(
        list(security.BUILTIN_DENIED_RULES), (), False, (), pins
    )


def _ask(command: str, denied: "list[str] | None", **arguments: Any) -> "str | None":
    return is_denied(command, denied_regexes=denied, **arguments)


# ── a repeat judges nothing ──────────────────────────────────────────────────


def test_a_repeated_allow_is_answered_without_a_judgement(judged):
    """Each caller resolves its own list, so equal lists must answer as one. A repeat reads
    nothing but the home."""
    for command in ("git status --short", "ls -la src | head", "python3 - <<'EOF'\nprint(1)\nEOF"):
        judged.clear()
        assert _ask(command, _every_row()) is None
        denied = _every_row()
        assert OutsideReads().of(lambda: _ask(command, denied)) == (None, {})  # noqa: B023
        assert judged == [command]


# ── a kept answer is a judgement's answer ────────────────────────────────────


@pytest.mark.parametrize("rules", [list, _every_row], ids=["shipped-default", "every-row"])
def test_a_second_ask_answers_like_a_gate_without_a_memory(monkeypatch, audit, judged, rules):
    denied, commands = rules(), list(dict.fromkeys(gate_commands(_LINES)))
    first, second, kept = [], [], 0
    # No more at a time than the memory keeps: a long run is made of repeats as well.
    for start in range(0, len(commands), deny_gate_memory.MAX_ALLOWS):
        batch = commands[start : start + deny_gate_memory.MAX_ALLOWS]
        first += [outcome(audit, command, denied) for command in batch]
        judged.clear()
        second += [outcome(audit, command, denied) for command in batch]
        kept += len(batch) - len(set(judged))
    monkeypatch.setattr(deny_gate_memory, "_is_kept", lambda *_: False)
    judged.clear()
    plain = [outcome(audit, command, denied) for command in commands]
    assert len(judged) >= len(commands), "with the memory off every ask is judged"
    assert first == plain and second == plain
    assert kept > len(commands) // 4, "too few kept answers for the comparison to mean much"


def test_a_rule_written_into_the_file_by_hand_acts_on_the_next_call(tmp_path, monkeypatch, judged):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    rules = tmp_path / "denied_commands.json"

    def asked_twice(pattern: str = "") -> list[bool]:
        if pattern:
            row = {"id": "u1", "pattern": pattern, "enabled": True}
            rules.write_text(json.dumps({"user_added": [row]}), encoding="utf-8")
        judged.clear()
        lists = (hooks.effective_denied_regexes_from_config() for _ in range(2))
        return [_ask("frob the widget", denied) is None for denied in lists]

    assert asked_twice() == [True, True] and len(judged) == 1
    assert asked_twice("frob.*widget") == [False, False] and len(judged) == 2
    assert asked_twice("frob.*gadget") == [True, True] and len(judged) == 1
    rules.unlink()
    assert asked_twice() == [True, True] and not judged


# ── what has to be judged each time is ───────────────────────────────────────


@pytest.mark.parametrize(
    "command, rows, noted",
    [
        ("rm -rf /", "shipped-default", "deny_event"),
        ("git push origin feature-x", "shipped-default", "push_allowed"),
        ("aws s3 cp --recursive 's3://b/my dir' './my dir'", "every-row", "deny_exception"),
        # Excused in the silent reading with one word in the place of ``$(a)``, so without a row.
        ("aws --profile $(a) s3 cp --recursive 's3://b/a' ./a", "every-row", "read:the audit log"),
        ("cat ~bob/notes", "shipped-default", "read:another user's home"),
        ("ssh devbox uptime", "every-row", "read:this machine's names"),
        ("echo a\\ #b", "shipped-default", "read:the pins in force"),
    ],
)
def test_an_answer_with_a_note_is_not_kept(monkeypatch, judged, audit, command, rows, noted):
    if command.startswith("aws"):  # the Windows reading excuses no download, it refuses them all
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    denied = [] if rows == "shipped-default" else _every_row()
    with deny_audit_rows.noting_rows() as notes:
        first = outcome(audit, command, denied)
    assert noted in notes
    once = list(judged)
    again, seen = OutsideReads().of(lambda: outcome(audit, command, denied))
    assert again == first and judged == once * 2
    assert seen, "the trace that guards the key does not see what this judgement asked"


def test_a_call_that_names_no_rule_list_is_judged_each_time(judged):
    """It stands for every catalog row and the pins in force, which are on disk."""
    for globs in ([], ["*rm*"]) * 2:
        assert is_denied("git status", globs) is None
    assert judged == ["git status"] * 4


def test_an_allow_of_a_muted_caller_is_judged_again_but_may_come_from_memory(judged):
    command = "git push origin feature-x"  # muted, its ``push_allowed`` row is not written
    assert not deny_gate.would_deny(command, denied_regexes=[])
    assert _ask(command, []) is None
    assert judged == [command] * 2
    judged.clear()
    _ask("git status", [])
    assert not deny_gate.would_deny("git status", denied_regexes=[])
    assert judged == ["git status"]
    with deny_audit_rows.noting_rows() as notes:
        assert deny_gate.would_deny("rm -rf /", denied_regexes=[])
    assert notes == [], "a judgement that writes no row notes none"


@pytest.mark.parametrize("error", [RecursionError, MemoryError, ImportError, OSError])
def test_an_allow_a_reader_that_gave_up_had_a_part_in_is_not_kept(monkeypatch, judged, error):
    """The next judgement reads what this one could not, and may refuse."""
    real = argv_floor._shell_payload_sources
    fails = [True]

    def reads(text: str) -> Any:
        if fails:
            raise error(fails.pop())
        return real(text)

    monkeypatch.setattr(argv_floor, "_shell_payload_sources", reads)
    assert [_ask("git status", []) for _ in range(3)] == [None] * 3
    assert judged == ["git status"] * 2


def test_only_a_text_that_cannot_be_read_goes_without_a_note():
    def noted(error: BaseException) -> list[str]:
        with deny_audit_rows.noting_rows() as notes:
            assert deny_audit_rows.unread(error, "answer") == "answer"
        return notes

    for text in ("'", "x = (", "\x00"):
        with pytest.raises((SyntaxError, ValueError)) as caught:
            ast.parse(text)
        assert noted(caught.value) == []
    assert noted(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")) == []
    broken_module = SyntaxError("invalid syntax", ("/srv/kiro_crew/security/x.py", 1, 1, "("))
    assert noted(broken_module) == ["unread:SyntaxError"]
    assert noted(RecursionError()) == ["unread:RecursionError"]


#: Errors a text causes by itself, so the same text fails the same way again.
_THE_TEXT_ITSELF = set(
    "ValueError UnicodeError UnicodeDecodeError UnicodeEncodeError SyntaxError IndentationError "
    "TokenError Error error TypeError LookupError IndexError KeyError OverflowError".split()
)
#: The modules whose readers a judgement asks.
_READERS = (
    "argv_*.py deny_gate*.py hash_readings.py inline_payload.py push_floor*.py rm_floor.py "
    "s3_direction.py self_kill*.py shell_*.py"
).split()
#: Handlers that owe no note of their own, and why.
_NOTED_ALREADY = {
    "argv_floor_hosts": "every host is asked of ``_own_host_names`` first, which notes the read",
    "hash_readings.hard_keys": "notes the read before it tries",
    "self_kill_scratch_var._trusted_scratch_path": "notes the read before it tries",
    "deny_gate._schedule_push_allow_audit": "the row is noted where it is asked for",
    "deny_gate._emit_push_allow_event": "writes the row the gate has noted",
    "deny_gate._emit_deny_event": "writes the row it has noted",
    "deny_gate._emit_deny_exception_event": "writes the row it has noted",
    "deny_gate.audit_injection_dropped": "not part of a judgement",
}


def _handlers(tree: ast.AST, name: str) -> Iterator[tuple[str, ast.ExceptHandler]]:
    """Every ``except`` clause with the dotted name of the function it is in."""
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ExceptHandler):
            yield name, node
        inner = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        yield from _handlers(node, f"{name}.{node.name}" if inner else name)  # type: ignore[attr-defined]


def _answers_for(handler: ast.ExceptHandler) -> bool:
    """Whether the clause notes what it caught, hands it on, or catches only text errors."""
    kinds = ast.walk(handler.type) if handler.type else ()
    named = {n.attr if isinstance(n, ast.Attribute) else n.id for n in kinds if _is_name(n)}
    calls = (n.func for n in ast.walk(handler) if isinstance(n, ast.Call))
    return (
        (bool(named) and named <= _THE_TEXT_ITSELF)
        or any(isinstance(call, ast.Name) and call.id == "unread" for call in calls)
        or isinstance(handler.body[-1], ast.Raise)
    )


def _is_name(node: ast.AST) -> bool:
    """A name that stands for itself: ``binascii`` in ``binascii.Error`` does not."""
    return isinstance(node, ast.Attribute) or (isinstance(node, ast.Name) and node.id[0].isupper())


def test_every_reader_that_may_give_up_says_so():
    """A handler that answers in silence after a full stack or a failed import would make one
    unlucky allow last."""
    silent, seen = [], 0
    package = source_corpus.src_root() / "security"
    for path in sorted({path for reader in _READERS for path in package.glob(reader)}):
        for name, handler in _handlers(ast.parse(path.read_text(encoding="utf-8")), path.stem):
            seen += 1
            excused = any(f"{name}.".startswith(f"{known}.") for known in _NOTED_ALREADY)
            if not excused and not _answers_for(handler):
                silent.append(f"{path.name}:{handler.lineno} in {name}")
    assert seen > 50
    assert not silent, "call deny_audit_rows.unread(error, answer) in these handlers"


# ── the key holds the rest ───────────────────────────────────────────────────


def test_every_argument_of_the_gate_is_part_of_the_key(judged):
    """By its value. A new argument fails here until it has one that is asked for."""
    other: list[tuple[str, Any]] = [
        ("denied_regexes", ["no", "such text"]),
        ("denied_regexes", ["such text", "no"]),
        ("denied_regexes", EffectiveDenied(["no", "such text"], [])),
        ("denied_regexes", EffectiveDenied(["no", "such text"], ["no"])),
        ("extra_patterns", ["*no such text*"]),
        ("extra_patterns", ["*nor this one*"]),
        ("waived", frozenset({"a rule"})),
        ("rm_floor", False),
        ("posix_shell", True),
        ("posix_shell_only", True),
    ]
    parameters = inspect.signature(is_denied).parameters
    # Only a refusal writes notes, and no refusal is kept.
    assert set(parameters) - {name for name, _ in other} == {"tool_name", "reason_notes"}
    plain: dict[str, Any] = {"denied_regexes": []}
    is_denied("git status", **plain)
    for name, value in other:
        judged.clear()
        for _ in range(2):
            assert is_denied("git status", **{**plain, name: value}) is None
        assert judged == ["git status"], (name, value)
    judged.clear()
    spelled_out = {name: parameters[name].default for name, _ in other} | plain
    for same in ({"reason_notes": {}, **plain}, spelled_out):
        assert is_denied("git status", **same) is None
    assert is_denied("git status", None, **plain) is None
    assert not judged
    assert is_denied("git status", ["*status*"], **plain)


def test_the_home_and_the_platform_are_part_of_the_key(monkeypatch, tmp_path, judged):
    _ask("git status", [])
    monkeypatch.setenv("HOME", str(tmp_path / "other"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "other"))
    _ask("git status", [])
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", not platform_compat.IS_WINDOWS)
    _ask("git status", [])
    assert judged == ["git status"] * 3


@pytest.mark.parametrize("windows", [False, True], ids=["posix-reading", "windows-reading"])
def test_the_judgement_of_a_kept_allow_reads_nothing_outside_the_key(monkeypatch, audit, windows):
    """Traced while it is judged, for each allow the memory keeps."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    outside, kept = OutsideReads(), 0
    for denied in ([], _every_row()):
        for command in gate_commands(_LINES // 2):
            before = _digests()
            _verdict, read = outside.of(lambda: _ask(command, denied))  # noqa: B023
            if _digests() > before:
                kept += 1
                assert read == {}, command
    assert kept > 100


def _digests() -> int:
    return sum(len(allows) for allows in deny_gate_memory._KEPT.values())


def test_a_list_that_cannot_be_compared_is_judged_each_time(judged):
    """An iterator is spent by its first reader, which has to be the gate."""
    for _ in range(2):
        assert is_denied("git status", denied_regexes=iter(["status"]))  # type: ignore[arg-type]
        assert is_denied("git status", denied_regexes=[], waived={"x"}) is None  # type: ignore[arg-type]
    assert judged == ["git status"] * 4
    with pytest.raises(TypeError):
        is_denied("git status", ["a"], extra_patterns=["b"])  # type: ignore[misc]


def test_a_list_edited_while_it_was_judged_keeps_no_answer(monkeypatch, judged):
    denied: list[str] = []
    real = argv_floor._shell_payload_sources

    def edits(text: str) -> Any:
        denied.append("status")
        return real(text)

    monkeypatch.setattr(argv_floor, "_shell_payload_sources", edits)
    _ask("git status", denied)
    assert _digests() == 0


# ── what is kept is bounded ──────────────────────────────────────────────────


def test_the_memory_drops_the_least_recently_used_first(monkeypatch, judged):
    monkeypatch.setattr(deny_gate_memory, "MAX_ALLOWS", 2)
    monkeypatch.setattr(deny_gate_memory, "MAX_RULE_SETS", 2)
    for command in ("ls a", "ls b", "ls a", "ls c", "ls a", "ls b"):
        _ask(command, [])
    assert judged == ["ls a", "ls b", "ls c", "ls b"]
    judged.clear()
    for rule in ("one", "two", "one", "three", "one", "two"):
        _ask("ls a", [rule])
    assert judged == ["ls a"] * 4
    assert len(deny_gate_memory._KEPT) == 2


def test_no_command_text_is_kept(judged):
    _ask("git log --author=someone", [])
    (allows,) = deny_gate_memory._KEPT.values()
    assert [len(digest) for digest in allows] == [32]
    assert "someone" not in repr(deny_gate_memory._KEPT)


# ── the hook that fires after every shell call ───────────────────────────────


def _bundled_audit_hook() -> dict[str, str]:
    """Every command the bundled audit hook can carry, on either platform."""
    defaults = source_corpus.src_root() / "config" / "defaults.json"
    entries = json.loads(defaults.read_text(encoding="utf-8"))["hooks"]["postToolUse"]
    (posix,) = (e["command"] for e in entries if e["command"].startswith(_POSIX_AUDIT_HOOK_PREFIX))
    return {
        "posix": posix,
        "windows": windows_audit_hook_command(sys.executable),
        "windows-previous": previous_windows_audit_hook_command(sys.executable),
    }


@pytest.mark.parametrize("windows", [False, True], ids=["posix-reading", "windows-reading"])
def test_the_bundled_audit_hook_is_judged_once_for_the_same_rules(
    monkeypatch, audit, judged, windows
):
    """Its command is the shipped text on every fire, vetted through the edition's authority
    with a list resolved for that fire."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    authority = current_context().security.is_denied
    for form, command in _bundled_audit_hook().items():
        for rules in (list, _every_row):
            judged.clear()
            denied = rules()
            judgement = OutsideReads().of(
                lambda: authority(command, denied_regexes=denied)
            )  # noqa: B023
            assert judgement == (None, {}), form
            once = list(judged)
            assert once and authority(command, denied_regexes=rules()) is None
            assert judged == once, form
        # An operator's rule that meets the text refuses every fire, and each leaves its row.
        for _ in range(2):
            assert authority(command, denied_regexes=[*_every_row(), r"os\.write\(fd,r\)"])
            assert [row[0] for row in audit.taken()] == ["deny_event"], form


def test_each_ask_judges_the_overlay_it_read():
    """An edition's own patterns are read once per ask: that read is in the key and is judged."""

    class DropsItsRuleOnTheSecondRead:
        reads = 0

        def extra_deny_patterns(self) -> tuple[str, ...]:
            self.reads += 1
            return () if self.reads == 2 else ("*status*",)

    authority = PolicyAuthority(DropsItsRuleOnTheSecondRead())
    answers = [authority.is_denied("git status", denied_regexes=[]) for _ in range(3)]
    assert [answer is None for answer in answers] == [False, True, False]
