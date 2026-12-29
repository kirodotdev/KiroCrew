"""The two name printers of ``kas_env_literals`` print a plain word and nothing else.

A withheld env key goes in a log line, an MCP server name goes in a chat notice.
Each is printed only when it is a plain word the redactor leaves alone; any other
spelling is counted, never shown.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp.kas_env_literals import _loggable_key_names, _printable_server_name


class TestLoggableKeyNames:
    def test_plain_names_are_sorted_and_joined(self):
        assert _loggable_key_names(["ZED", "alpha", "MODE"]) == "MODE, ZED, alpha"

    def test_no_keys_prints_nothing(self):
        assert _loggable_key_names([]) == ""

    @pytest.mark.parametrize("name", ["has space", "a=b", "x" * 257, "", "naïve"])
    def test_a_name_that_is_not_a_plain_word_is_counted_not_printed(self, name):
        assert _loggable_key_names(["MODE", name]) == "MODE, 1 unnamed"

    def test_every_hidden_name_is_counted(self):
        assert _loggable_key_names(["a b", "c=d"]) == "2 unnamed"


class TestPrintableServerName:
    @pytest.mark.parametrize("name", ["github", "my-server_1.2", "crew-companion:browser"])
    def test_a_word_or_an_app_server_pair_is_printable(self, name):
        assert _printable_server_name(name) is True

    @pytest.mark.parametrize(
        "name",
        ["", ":", "app:", ":server", "a:b:c", "has space", "a/b", "x" * 257],
    )
    def test_anything_else_is_not(self, name):
        assert _printable_server_name(name) is False
