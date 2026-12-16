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
def test_a_backslash_does_not_hide_a_lone_carriage_return_statement_end(
    monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    # PowerShell reads the backslash as text, so the carriage return still ends the
    # ``echo`` statement there, though bash would read ``\`` + CR as an escape.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    semicolon = _rule(is_denied(f"echo hi;{_PRODUCT} {verb}"))
    assert semicolon is not None
    assert _rule(is_denied(f"echo hi\\\r{_PRODUCT} {verb}")) == semicolon
    # So does a quote bash reads as escaped: PowerShell closes ``"a\"`` there.
    assert _rule(is_denied(f'echo "a\\"\r{_PRODUCT} {verb} #"')) == semicolon


@pytest.mark.parametrize(
    "cmd",
    [
        f"echo 'hi\r{_PRODUCT} stop'",
        f"echo 'hi\r{_PRODUCT}' stop",
        # A CR inside a double-quoted message value is data, and so is the CR of a
        # CRLF pair after an escaped backslash: neither is a statement end.
        f'gh pr create --title t --body "\\\\\r\n`{_PRODUCT} restart\\\\\r\n`"',
    ],
    ids=["quoted-verb", "quoted-product", "message-value-crlf"],
)
def test_a_quoted_carriage_return_stays_data_on_windows(
    monkeypatch: pytest.MonkeyPatch, cmd: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert is_denied(cmd) is None, repr(cmd)


@pytest.mark.parametrize("lead", ("echo hi", "printf x", "cat x"))
def test_off_windows_a_lone_carriage_return_stays_inside_the_word(
    monkeypatch: pytest.MonkeyPatch, lead: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert is_denied(f"{lead}\r{_PRODUCT} stop") is None
