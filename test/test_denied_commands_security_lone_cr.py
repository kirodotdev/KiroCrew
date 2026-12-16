"""A lone carriage return ends a PowerShell statement, so the deny floor splits on it on Windows.

PowerShell, the shell on a default Windows install, runs ``echo hi`` + CR +
``<product> stop`` as two statements. Bash reads the CR as part of a word, so off
Windows the text stays one command.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew import platform_compat
from kiro_crew.security import is_denied

# Each test starts with the macOS libc and libproc handle caches unbuilt and puts them
# back after, as every test of the test_denied_commands_security family does (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

# Assembled from parts so the product's own stop, restart and mint lines never appear
# whole in this file.
_PRODUCT = "kiro" + "crew"
_VERBS = ("stop", "restart", "tok" + "en")
# Leads that only print their arguments missed the floor; the PowerShell ones did not.
_LEADS = ("echo hi", "printf x", "cat x", "Get-Date", "dir", "Write-Output hi")


def _rule(verdict: "str | None") -> "str | None":
    found = re.search(r"rule=(\S+)", verdict or "")
    return found.group(1) if found else None


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize("lead", _LEADS)
def test_a_lone_carriage_return_is_a_statement_end_on_windows(
    monkeypatch: pytest.MonkeyPatch, lead: str, verb: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    semicolon = _rule(is_denied(f"{lead};{_PRODUCT} {verb}"))
    assert semicolon is not None
    assert _rule(is_denied(f"{lead}\r{_PRODUCT} {verb}")) == semicolon
    # The line feed and CRLF spellings keep the verdict they already had.
    assert _rule(is_denied(f"{lead}\n{_PRODUCT} {verb}")) == semicolon
    assert _rule(is_denied(f"{lead}\r\n{_PRODUCT} {verb}")) == semicolon


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize(
    "lead",
    ["echo hi\\", 'echo "a\\"', "echo hi # '", 'echo hi # "'],
    ids=["backslash", "backslash-quote", "comment-single-quote", "comment-double-quote"],
)
def test_no_quote_or_comment_hides_a_lone_carriage_return_statement_end(
    monkeypatch: pytest.MonkeyPatch, lead: str, verb: str
) -> None:
    # PowerShell reads a backslash as text and ends a ``#`` comment at the CR, so the
    # protected command after it runs as a statement of its own.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    semicolon = _rule(is_denied(f"echo hi;{_PRODUCT} {verb}"))
    assert semicolon is not None
    assert _rule(is_denied(f'{lead}\r{_PRODUCT} {verb} #"')) == semicolon


def test_a_crlf_pair_in_a_message_value_stays_allowed_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    cmd = f'gh pr create --title t --body "\\\\\r\n`{_PRODUCT} restart\\\\\r\n`"'
    assert is_denied(cmd) is None, repr(cmd)


def test_a_statement_refusal_is_audited_once_for_the_whole_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A feature-branch push judged as a statement must not record an allowed push for
    # a command the gate refuses.
    from kiro_crew.security import deny_gate

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    rows: "list[object]" = []

    class _Log:
        def log(self, event: object, **_kwargs: object) -> None:
            rows.append(event)

    monkeypatch.setattr(deny_gate, "SecurityEventLog", _Log)
    cmd = f"git push origin feature\r{_PRODUCT} stop"
    assert _rule(is_denied(cmd)) == "self-protection-stop"
    written = [(getattr(e, "event_type", ""), getattr(e, "operation", "")) for e in rows]
    assert [kind for kind, _ in written if "push" in kind] == []
    assert [op for kind, op in written if kind == "deny_event"] == [cmd]


@pytest.mark.parametrize("writes", [True, False], ids=["audit-written", "audit-fails"])
def test_a_waiver_a_statement_uses_is_audited_against_the_whole_command(
    monkeypatch: pytest.MonkeyPatch, writes: bool
) -> None:
    # An owner's override of a rule only a statement matches is granted only when its
    # ``deny_exception`` row is written, and that row names the command as submitted.
    from kiro_crew.security import deny_gate

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    rows: "list[object]" = []

    class _Log:
        def log(self, event: object, **_kwargs: object) -> None:
            if not writes:
                raise OSError("audit write failed")
            rows.append(event)

    monkeypatch.setattr(deny_gate, "SecurityEventLog", _Log)
    rule, cmd = r"^rm\s", "echo hi\rrm -r build"
    assert is_denied(cmd, denied_regexes=[rule]) is not None
    verdict = is_denied(cmd, denied_regexes=[rule], waived=frozenset({rule}))
    exceptions = [e for e in rows if getattr(e, "event_type", "") == "deny_exception"]
    if writes:
        assert verdict is None
        assert [e.operation for e in exceptions] == [cmd]  # type: ignore[attr-defined]
    else:
        assert verdict is not None
        assert exceptions == []


@pytest.mark.parametrize("lead", ("echo hi", "printf x", "cat x"))
def test_off_windows_a_lone_carriage_return_stays_inside_the_word(
    monkeypatch: pytest.MonkeyPatch, lead: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert is_denied(f"{lead}\r{_PRODUCT} stop") is None
