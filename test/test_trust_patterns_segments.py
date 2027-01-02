"""Tests for how a trusted pattern judges each segment of a compound command."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from trust_patterns_helpers import (
    _extract_base_command,
    _legacy_title_command,
    _matches_trusted_pattern,
)

from kiro_crew import browser_host_trust, platform_compat
from kiro_crew.shell_grant_match import shell_grant_covers
from kiro_crew.trust_patterns import (
    approval_command,
    approval_display_command,
    base_trust_patterns,
    canonical_non_shell_trust_key,
    exact_trust_pattern,
    matches_trusted_pattern,
    path_trust_key,
    redirect_outside_grant,
    split_command_segments,
)


class TestMatchesTrustedPatternPiped:
    """Piped commands: each segment checked independently, ALL must match."""

    def test_all_segments_match(self):
        patterns = {"cat /etc/*", "grep /Users/a*"}
        cmd = "Running: cat /etc/hosts | grep /Users/alice"
        assert _matches_trusted_pattern(cmd, patterns) is not None

    def test_one_segment_fails(self):
        patterns = {"cat /etc/*", "grep /Users/a*"}
        cmd = "Running: cat /etc/hosts | grep /Users/bob"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_first_segment_fails(self):
        patterns = {"cat /etc/*", "grep /Users/a*"}
        cmd = "Running: cat /var/log/syslog | grep /Users/alice"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_both_segments_fail(self):
        patterns = {"cat /etc/*", "grep /Users/a*"}
        cmd = "Running: cat /var/log/syslog | grep /Users/bob"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_single_command_still_works(self):
        patterns = {"cat /etc/*"}
        cmd = "Running: cat /etc/hosts"
        assert _matches_trusted_pattern(cmd, patterns) == "cat /etc/*"

    def test_glob_patterns_per_segment(self):
        patterns = {"cat *", "wc *"}
        cmd = "Running: cat /anything | wc -l"
        assert _matches_trusted_pattern(cmd, patterns) is not None

    def test_glob_one_side_missing(self):
        patterns = {"cat *"}
        cmd = "Running: cat /etc/hosts | wc -l"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_three_segments_all_match(self):
        patterns = {"cat *", "grep *", "wc *"}
        cmd = "Running: cat /etc/hosts | grep foo | wc -l"
        assert _matches_trusted_pattern(cmd, patterns) is not None

    def test_three_segments_one_fails(self):
        patterns = {"cat *", "grep *"}
        cmd = "Running: cat /etc/hosts | grep foo | wc -l"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_and_chain_all_match(self):
        patterns = {"make *", "echo *"}
        cmd = "Running: make build && echo done"
        assert _matches_trusted_pattern(cmd, patterns) is not None

    def test_and_chain_one_fails(self):
        patterns = {"make *"}
        cmd = "Running: make build && rm -rf dist"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_semicolon_chain(self):
        patterns = {"mkdir *", "cp *"}
        cmd = "Running: mkdir /tmp/out ; cp file.txt /tmp/out/"
        assert _matches_trusted_pattern(cmd, patterns) is not None

    def test_independent_patterns_per_segment(self):
        # cat trusted for .z* paths, grep trusted for /Users/a* paths
        patterns = {"cat /Users/alice/.z*", "grep /Users/a*"}
        good = "Running: cat /Users/alice/.zshrc | grep /Users/alice"
        bad = "Running: cat /Users/alice/.zshrc | grep /Users/bob"
        assert _matches_trusted_pattern(good, patterns) is not None
        assert _matches_trusted_pattern(bad, patterns) is None

    def test_background_operator_split(self):
        patterns = {"cat *"}
        cmd = "Running: cat foo & rm -rf /"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_background_operator_both_match(self):
        patterns = {"cat *", "echo *"}
        cmd = "Running: cat foo & echo done"
        assert _matches_trusted_pattern(cmd, patterns) is not None

    def test_redirect_ampersand_not_split(self):
        patterns = {"ls *", "grep *"}
        cmd = "Running: ls /tmp 2>&1 | grep foo"
        assert _matches_trusted_pattern(cmd, patterns) is not None

    def test_redirect_stderr_to_file_not_split(self):
        patterns = {"ls *"}
        cmd = "Running: ls /tmp 2>&1"
        assert _matches_trusted_pattern(cmd, patterns) == "ls *"

    def test_redirect_1_to_2_not_split(self):
        patterns = {"echo *"}
        cmd = "Running: echo error 1>&2"
        assert _matches_trusted_pattern(cmd, patterns) == "echo *"

    def test_background_no_space_after(self):
        patterns = {"cat *"}
        cmd = "Running: cat foo &rm -rf /"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_background_no_space_disown(self):
        patterns = {"cat *"}
        cmd = "Running: cat foo &disown"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_redirect_then_background(self):
        patterns = {"cat *"}
        cmd = "Running: cat foo 2>&1& rm -rf /"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_redirect_stdout_stderr_not_split(self):
        patterns = {"ls *"}
        cmd = "Running: ls /tmp &> /dev/null"
        assert _matches_trusted_pattern(cmd, patterns) == "ls *"

    def test_redirect_append_both_not_split(self):
        """``&>>`` stays inside its segment, and that segment writes a file.

        The matcher still reads the line as one ``ls`` segment; the write it
        carries is what the grant does not cover.
        """
        patterns = {"ls *"}
        cmd = "Running: ls /tmp &>> /var/log/out"
        assert _matches_trusted_pattern(cmd, patterns) == "ls *"
        assert redirect_outside_grant(_legacy_title_command(cmd), patterns) is True

    def test_newline_split(self):
        patterns = {"ls *"}
        cmd = "Running: ls /tmp\nrm -rf /"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_newline_both_match(self):
        patterns = {"ls *", "echo *"}
        cmd = "Running: ls /tmp\necho done"
        assert _matches_trusted_pattern(cmd, patterns) is not None

    def test_returns_matched_patterns_for_audit(self):
        patterns = {"cat *", "grep *"}
        cmd = "Running: cat /etc/hosts | grep foo"
        result = _matches_trusted_pattern(cmd, patterns)
        assert result is not None
        assert "cat *" in result
        assert "grep *" in result

    def test_command_substitution_dollar_paren_denied(self):
        patterns = {"cat *"}
        cmd = "Running: cat $(echo /etc/passwd)"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_command_substitution_backtick_denied(self):
        patterns = {"cat *"}
        cmd = "Running: cat `echo /etc/passwd`"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_process_substitution_denied(self):
        patterns = {"diff *"}
        cmd = "Running: diff <(cat /etc/hosts) <(cat /tmp/hosts)"
        assert _matches_trusted_pattern(cmd, patterns) is None

    def test_wildcard_star_matches_all_segments(self):
        patterns = {"*"}
        cmd = "Running: cat /etc/hosts | grep foo | wc -l"
        assert _matches_trusted_pattern(cmd, patterns) is not None


class TestMatchesTrustedPatternQuoted:
    """Separators inside quotes must NOT split the command (fail-closed regression)."""

    def test_quoted_pipe_not_split(self):
        # `grep "a|b"` is a single trusted command; the quoted | must not be
        # treated as a pipe boundary that mis-segments and denies it.
        patterns = {'grep "a|b" *'}
        assert _matches_trusted_pattern('Running: grep "a|b" file.txt', patterns) is not None

    def test_quoted_pipe_with_real_pipe(self):
        # Quoted | stays literal; the real unquoted | still splits — both
        # segments must match.
        patterns = {'grep "x|y" *', "wc *"}
        cmd = 'Running: grep "x|y" f | wc -l'
        assert _matches_trusted_pattern(cmd, patterns) is not None

    def test_quoted_ampersand_not_background_split(self):
        patterns = {'echo "a&b" *'}
        assert _matches_trusted_pattern('Running: echo "a&b" done', patterns) is not None

    def test_quoted_semicolon_not_split(self):
        patterns = {"echo *"}
        # The quoted ; is part of echo's arg; single segment, matches echo.
        assert _matches_trusted_pattern('Running: echo "a;b"', patterns) is not None

    def test_real_pipe_outside_quotes_still_requires_all_segments(self):
        # Regression guard: quote-masking must NOT weaken the per-segment rule
        # for genuinely unquoted pipes — an unmatched segment still denies.
        patterns = {"cat /etc/*"}
        assert _matches_trusted_pattern("Running: cat /etc/hosts | rm -rf /", patterns) is None

    @pytest.mark.parametrize(
        "command",
        [
            'echo "a\\" ; calc ; echo \\"b"',
            'dir "C:\\x\\" ; calc',
            'dir "C:\\x\\" & calc',
            'echo "x\\"; calc; echo "y"',
            'echo \\"\'"; calc; echo "\'"',
            "echo \\'\"'; calc; echo '\"'",
            'echo \\"; calc; echo \\"',
        ],
    )
    def test_on_windows_a_backslash_the_shells_read_apart_leaves_no_segments(self, command):
        """kiro-cli runs PowerShell there, where a backslash escapes nothing; another
        harness runs bash, where it does. The two cut these lines differently."""
        patterns = base_trust_patterns("dir") | base_trust_patterns("echo")
        with patch.object(platform_compat, "IS_WINDOWS", True):
            assert split_command_segments(command) is None
            assert _matches_trusted_pattern(command, patterns) is None

    def test_on_windows_a_backslash_both_shells_read_alike_keeps_its_grant(self):
        patterns = base_trust_patterns("dir") | base_trust_patterns("curl")
        with patch.object(platform_compat, "IS_WINDOWS", True):
            assert _matches_trusted_pattern('dir "C:\\x\\"', patterns) == "dir *"
            assert _matches_trusted_pattern('dir "C:\\Program Files (x86)"', patterns) == "dir *"
            assert _matches_trusted_pattern('dir "C:\\x\\(y\\)"', patterns) == "dir *"
            assert _matches_trusted_pattern('curl -d "{\\"a\\":1}" u', patterns) == "curl *"
            assert split_command_segments('dir "C:\\x" ; calc') == (
                'dir "C:\\x" ; calc',
                ['dir "C:\\x"', "calc"],
            )
            assert _matches_trusted_pattern("dir C:\\x ; calc", patterns) is None

    @pytest.mark.parametrize(
        "command",
        [
            "whoami \rWrite-Output X",
            "whoami \rWrite-Output X\r\n",
            "whoami; Get-Date \rWrite-Output X",
        ],
    )
    def test_on_windows_a_carriage_return_outside_crlf_leaves_no_segments(self, command):
        """PowerShell ends a statement at a carriage return; bash reads it as part of a word."""
        patterns = base_trust_patterns("whoami") | base_trust_patterns("Get-Date")
        with patch.object(platform_compat, "IS_WINDOWS", True):
            assert split_command_segments(command) is None
            assert _matches_trusted_pattern(command, patterns) is None

    def test_on_windows_a_crlf_line_ending_still_splits(self):
        command = "whoami \r\nWrite-Output X"
        patterns = base_trust_patterns("whoami") | base_trust_patterns("Write-Output")
        with patch.object(platform_compat, "IS_WINDOWS", True):
            assert split_command_segments(command) == (command, ["whoami \r", "Write-Output X"])
            assert _matches_trusted_pattern(command, patterns) == "whoami *,Write-Output *"
            assert _matches_trusted_pattern(command, base_trust_patterns("whoami")) is None

    @pytest.mark.parametrize(
        "command",
        [
            'echo "a\u201d ; Write-Output X',
            'echo "a\u201c ; Write-Output X',
            'echo "a\u201e ; Write-Output X',
            "echo 'a\u2018 ; Write-Output X",
            "echo 'a\u2019 ; Write-Output X",
            "echo 'a\u201a ; Write-Output X",
            "echo 'a\u201b ; Write-Output X",
            'echo \u201ca" ; Write-Output X',
        ],
    )
    def test_on_windows_a_typographic_quote_leaves_no_grant(self, command):
        """PowerShell closes a string at a typographic quote; the splitter reads it as text."""
        patterns = base_trust_patterns("echo")
        with patch.object(platform_compat, "IS_WINDOWS", False):
            assert _matches_trusted_pattern(command, patterns) == "echo *"
        with patch.object(platform_compat, "IS_WINDOWS", True):
            assert _matches_trusted_pattern(command, patterns) is None
            assert shell_grant_covers(command, ["echo *"]) is False
            assert split_command_segments(command) is not None
            assert _matches_trusted_pattern('echo "a ; b"', patterns) == "echo *"

    @pytest.mark.parametrize(
        "command",
        [
            "type (Get-Date)",
            "type @(hostname)",
            "type \\(whoami)",
            'type "a\\" (whoami) \\"b"',
        ],
    )
    def test_on_windows_a_paren_outside_quotes_gets_no_grant(self, command):
        """PowerShell runs the command inside a ``(`` outside quotes; the grant
        names only the program before it."""
        with patch.object(platform_compat, "IS_WINDOWS", True):
            assert _matches_trusted_pattern(command, base_trust_patterns("type")) is None


class TestSplitterPlaceholderForgery:
    """A NUL byte in the title forges the splitter's own placeholders.

    ``_split_command_segments`` masks redirects as ``\\x00REDIR\\x00`` and
    quoted separators as ``\\x00SEP{n}\\x00``. Both schemes assume the input
    carries no NUL of its own. A model-authored title (or a ``tool_input``
    command) containing one breaks that assumption two ways: the
    redirect-restore loop draws more placeholders than it masked and raises
    ``StopIteration`` — an unhandled exception on the approval path, which
    aborts the chat turn — and a forged ``\\x00SEP{n}\\x00`` restores to a
    separator the command never contained. A NUL can reach here because JSON
    encodes it as ``\\u0000`` and Python decodes that to a real ``\\x00``; it is
    never legitimate in a command, since ``execve`` cannot carry it in an
    argument. So every path must deny rather than crash.
    """

    def test_forged_redirect_placeholder_denies_instead_of_crashing(self):
        cmd = "Running: echo hi \x00REDIR\x00 there"
        # Must not raise StopIteration; must not be trusted.
        assert _matches_trusted_pattern(cmd, {"echo *"}) is None
        assert _matches_trusted_pattern(cmd, {"*"}) is None

    def test_forged_separator_placeholder_denies(self):
        cmd = "Running: echo hi \x00SEP0\x00 there"
        assert _matches_trusted_pattern(cmd, {"echo *"}) is None

    def test_bare_nul_anywhere_denies(self):
        assert _matches_trusted_pattern("Running: cat /etc/hosts\x00", {"cat *"}) is None

    def test_grant_path_denies_forged_placeholders(self):
        assert _extract_base_command("Running: echo hi \x00REDIR\x00 there") == ""
        assert _extract_base_command("Running: echo hi \x00SEP0\x00 there") == ""

    def test_grant_path_does_not_offer_forged_extra_segments(self):
        # A forged SEP placeholder must not restore into a separator that
        # widens the offered trust set beyond the first binary.
        assert _extract_base_command("Running: echo ok\x00SEP0\x00 rm -rf /") == ""

    def test_nul_free_commands_are_unaffected(self):
        # Guard against the deny becoming over-broad: normal commands, quoted
        # separators and real redirects all still behave as before.
        assert _matches_trusted_pattern("Running: cat /etc/hosts", {"cat *"}) is not None
        assert _matches_trusted_pattern('Running: grep "a|b" f', {'grep "a|b" *'}) is not None
        assert _matches_trusted_pattern("Running: ls 2>&1", {"ls *"}) is not None
        assert _extract_base_command("Running: cat f | wc -l") == "cat,wc"


# One real key of each family a call that is not a shell command is given.
_RESERVED_KEYS = {
    "site": browser_host_trust.trust_key("a.example", "act"),
    "mcp_tool": canonical_non_shell_trust_key("records", "delete_record"),
    "file": path_trust_key("fs_write", "/w/notes.txt"),
}

# How a shell command can spell a key: whole, or as one segment of a line.
_KEY_SPELLINGS = {
    "whole": "{key}",
    "upper_case": "{KEY}",
    "leading_blanks": " \t{key}",
    "leading_no_break_space": "\u00a0{key}",
    "with_arguments": "{key} --force",
    "after_semicolon": "ls; {key}",
    "after_and": "ls && {key}",
    "after_or": "ls || {key}",
    "after_pipe": "ls | {key}",
    "after_background": "ls & {key}",
    "after_line_break": "ls\n{key}",
    "before_a_separator": "{key}; ls",
    "upper_case_segment": "ls; {KEY}",
    "with_a_substitution": "{key} $(date)",
}


def _shell_key(command: str) -> str:
    return approval_command(json.dumps({"command": command}), is_shell=True)


class TestShellCommandSpellingAReservedKey:
    """A shell command that spells a site, MCP tool or file key is given no key.

    With no key the card offers no command grant, so nothing is stored that the
    real key would match, and the next-call match, which starts from the same
    key, never reads a grant of the real key for the shell command.
    """

    @pytest.mark.parametrize("family", sorted(_RESERVED_KEYS))
    @pytest.mark.parametrize("spelling", sorted(_KEY_SPELLINGS))
    def test_gets_no_key(self, family, spelling):
        key = _RESERVED_KEYS[family]
        command = _KEY_SPELLINGS[spelling].format(key=key, KEY=key.upper())
        tool_input = json.dumps({"command": command})
        assert approval_command(tool_input, is_shell=True) == ""
        assert approval_display_command(tool_input, is_shell=True) == ""
        # The raw text form of the input is read the same way.
        assert approval_command(command, is_shell=True) == ""

    @pytest.mark.parametrize("family", sorted(_RESERVED_KEYS))
    def test_on_windows_a_base_name_spelling_one_gets_no_key(self, family):
        """The base grant's split can cut a line the key's own split leaves whole."""
        key = _RESERVED_KEYS[family]
        command = f'dir "a\\;b"; {key}'
        with patch.object(platform_compat, "IS_WINDOWS", True):
            assert split_command_segments(command) is None
            assert _shell_key(command) == ""
            ordinary = 'dir "a\\;b"; echo done'
            assert _shell_key(ordinary) == ordinary

    @pytest.mark.parametrize(
        "command",
        [
            "ls",
            "git status && ls -la",
            # Naming a prefix in an argument is a search, not a key.
            "rg -n 'mcp-trust:v1:' src",
            "echo path-trust:v1:aa:bb",
            "cat notes.txt | grep browser-trust:v1:",
            # A separator inside quotes starts no segment.
            'echo "done; path-trust:v1:aa:bb"',
            # Quoted, it is not the text of a key, and it has no base name.
            "'mcp-trust:v1:aa:bb'",
            # Near a prefix, not one.
            "mcp-trustee --version",
        ],
    )
    def test_an_ordinary_command_keeps_its_key(self, command):
        assert _shell_key(command) == command
        assert approval_display_command(json.dumps({"command": command}), is_shell=True) == command

    def test_a_call_that_is_not_a_shell_command_keeps_its_key_and_its_grant(self):
        mcp_tool = approval_command(
            "", is_shell=False, tool_name="delete_record", mcp_server_name="records"
        )
        assert mcp_tool == _RESERVED_KEYS["mcp_tool"]
        assert mcp_tool == "mcp-trust:v1:" + b"records".hex() + ":" + b"delete_record".hex()
        file = _RESERVED_KEYS["file"]
        assert file == "path-trust:v1:" + b"fs_write".hex() + ":" + b"/w/notes.txt".hex()
        for key in (mcp_tool, file):
            assert matches_trusted_pattern(key, {exact_trust_pattern(key)}) is not None
