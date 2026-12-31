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


@pytest.mark.parametrize(
    "cmd",
    [
        f'git commit -m "docs: explain shutdown\rrun {_PRODUCT} stop before upgrading"',
        f'gh pr create --title "fix: restart docs" --body "Steps:\r{_PRODUCT} restart\r'
        f'then check {_PRODUCT} status"',
        f'gh issue comment 52034 --body "repro on Windows:\recho hi\r{_PRODUCT} stop"',
        f'git commit -m "subject\r\r\n{_PRODUCT} restart is no longer needed after upgrade"',
        f'Select-String -Path logs\\{_PRODUCT}.log -Pattern "{_PRODUCT} stop\r{_PRODUCT} restart"',
        f'git commit -m "docs: the floor refuses\rssh localhost {_PRODUCT} stop\rby design"',
        f"git commit -m 'it''s fine:\r{_PRODUCT} stop'",
        f'git commit -m "say ""hi""\r{_PRODUCT} stop and `"done`""',
        f"git commit -m \u2018notes:\r{_PRODUCT} stop\u2019",
        f'git commit -F - <# a note #> @"\r{_PRODUCT} stop\r"@',
    ],
    ids=[
        "commit-message",
        "pr-body",
        "issue-comment",
        "cr-cr-lf",
        "select-string-pattern",
        "commit-mentions-ssh",
        "single-quote-doubled",
        "double-quote-doubled-and-backtick",
        "typographic-quotes",
        "here-string",
    ],
)
def test_a_carriage_return_inside_a_powershell_string_stays_data_on_windows(
    monkeypatch: pytest.MonkeyPatch, cmd: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert is_denied(cmd) is None, repr(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        f'echo "now $(echo hi\r{_PRODUCT} stop)"',
        f'echo hi <# " #>\r{_PRODUCT} stop',
        f"echo 'hi\r{_PRODUCT} stop",
        f'echo @"\rx\r"@\r{_PRODUCT} stop',
        f'echo ${{"}}\r{_PRODUCT} stop # "',
        f"echo ${{'}}\r{_PRODUCT} stop # '",
        f'echo "${{"}}"\r{_PRODUCT} stop # "',
        f'echo ${{a`}}"}}\r{_PRODUCT} stop # "',
        f'echo $a#"\r{_PRODUCT} stop # "',
        f'$a =#"\r{_PRODUCT} stop # "',
        f'$a +=#"\r{_PRODUCT} stop # "',
        f'echo -#"\r{_PRODUCT} stop # "',
        f'$a = 1+#"\r({_PRODUCT} stop) # "',
        f'$a = .5+#"\r({_PRODUCT} stop) # "',
        f'@{{ b=#"\r({_PRODUCT} stop) # "\r}}',
        # Accepted over-refusal: PowerShell reads this # as text, but only the parser's mode
        # tells a word from a hashtable key or an expression, so every # opens a comment.
        f'git commit -m fix#12 -m "notes:\r{_PRODUCT} stop before upgrading"',
        f'echo fix#12 "a\rb"\r{_PRODUCT} stop # "',
        f'echo a` #12 "x\ry"\r{_PRODUCT} stop # "',
        f'echo a`;#12 "x\ry"\r{_PRODUCT} stop # "',
    ],
    ids=[
        "subexpression",
        "block-comment-quote",
        "unclosed-string",
        "after-here-string",
        "braced-variable-double-quote",
        "braced-variable-single-quote",
        "braced-variable-in-string",
        "braced-variable-escaped-brace",
        "hash-after-a-variable",
        "hash-after-assignment",
        "hash-after-compound-assignment",
        "hash-after-a-dash",
        "hash-after-a-number-and-operator",
        "hash-after-a-decimal-and-operator",
        "hash-in-a-hashtable-key",
        "mid-word-hash-over-refused",
        "mid-word-hash-before-a-multiline-argument",
        "hash-after-an-escaped-space",
        "hash-after-an-escaped-semicolon",
    ],
)
def test_a_carriage_return_powershell_runs_past_is_a_statement_end_on_windows(
    monkeypatch: pytest.MonkeyPatch, cmd: str
) -> None:
    # Code inside ``$( )`` runs, a quote in a comment opens nothing, and a string left
    # open cuts at every lone carriage return.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert _rule(is_denied(cmd)) == "self-protection-stop", repr(cmd)


def test_a_crlf_pair_in_a_message_value_stays_allowed_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    cmd = f'gh pr create --title t --body "\\\\\r\n`{_PRODUCT} restart\\\\\r\n`"'
    assert is_denied(cmd) is None, repr(cmd)


def test_a_statement_refusal_is_audited_once_for_the_whole_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The refusal is audited once, against the command as submitted, and the push
    # before the carriage return records no allowed push.
    from kiro_crew.security import deny_gate

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    rows: "list[object]" = []

    class _Log:
        def log(self, event: object, **_kwargs: object) -> None:
            rows.append(event)

    log = _Log()
    monkeypatch.setattr(deny_gate, "sel", lambda: log)
    cmd = f"git push origin feature\r{_PRODUCT} stop"
    assert _rule(is_denied(cmd)) == "self-protection-stop"
    written = [(getattr(e, "event_type", ""), getattr(e, "operation", "")) for e in rows]
    assert [kind for kind, _ in written if "push" in kind] == []
    assert [op for kind, op in written if kind == "deny_event"] == [cmd]


@pytest.mark.parametrize("lead", ("echo hi", "printf x", "cat x"))
def test_off_windows_a_lone_carriage_return_stays_inside_the_word(
    monkeypatch: pytest.MonkeyPatch, lead: str
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert is_denied(f"{lead}\r{_PRODUCT} stop") is None


def test_a_call_the_host_also_runs_reads_the_statement_end_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An unplaced workspace call is judged for both shells (``posix_shell`` without
    # ``posix_shell_only``), so the host's PowerShell reading still applies; only a
    # placed guest's ``sh`` alone keeps the carriage return inside the word.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    cmd = f"echo hi\r{_PRODUCT} stop"
    assert _rule(is_denied(cmd, posix_shell=True)) == "self-protection-stop"
    assert is_denied(cmd, posix_shell=True, posix_shell_only=True) is None


@pytest.mark.parametrize("escaped", ["` ", "`;"], ids=["escaped-space", "escaped-semicolon"])
def test_a_hash_after_an_escaped_separator_cuts_every_lone_carriage_return(escaped: str) -> None:
    # A backtick keeps the next blank or operator inside the word, so the ``#`` after it
    # is mid-word: the reader cannot tell text from comment and cuts at every lone CR.
    from kiro_crew.security.shell_normalizer_line_ends import _statement_cuts

    assert _statement_cuts(f'echo a{escaped}#12 "x\ry"\r{_PRODUCT} stop # "') is None
