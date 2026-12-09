"""The cron vetting path refuses the declared extglob over-refusals of main's benign list."""

from __future__ import annotations

import pytest
from ssh_self_extglob_over_refusals import BANG_GROUP_OVER_REFUSED

from kiro_crew.mcp_cron import _vet_shell_command


@pytest.fixture(autouse=True)
def _cron_caller_is_named(named_cron_caller):
    yield


@pytest.mark.parametrize("cmd", BANG_GROUP_OVER_REFUSED)
def test_a_bang_group_is_a_declared_over_refusal(cmd):
    assert _vet_shell_command(cmd) is not None, f"should refuse: {cmd!r}"
