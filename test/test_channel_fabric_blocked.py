"""``work_grant_mcp`` is a channel agent's blocked tool with the Runtime Fabric on only.

Off, main's list (``channel_containment.CHANNEL_AGENT_BLOCKED_TOOLS``, byte-equal to
main) decides, and main has no such tool. On, every spelling that blocks
``work_dispatch`` (the same containment reason, on main's list) blocks
``work_grant_mcp`` too, and every spelling that does not, does not.
"""

import pytest

from kiro_crew import channel
from kiro_crew.channel_containment import CHANNEL_AGENT_BLOCKED_TOOLS

_SPELLINGS = (
    "{t}",
    "Run {t}",
    "mcp__kirocrew-dashboard__{t}",
    "kirocrew-dashboard___{t}",
    "kirocrew-dashboard_{t}",
    "@kirocrew-dashboard/{t}",
    "Editing {t}.py",
    "/tmp/{t}_backup",
    "x{t}",
    "{t}s",
)


def test_mains_list_has_no_fabric_tool():
    assert "work_grant_mcp" not in CHANNEL_AGENT_BLOCKED_TOOLS
    assert "work_dispatch" in CHANNEL_AGENT_BLOCKED_TOOLS


@pytest.mark.parametrize("spelling", _SPELLINGS)
def test_off_work_grant_mcp_is_not_blocked(monkeypatch, spelling):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert channel._blocked_tool_named(spelling.format(t="work_grant_mcp")) is False


@pytest.mark.parametrize("spelling", _SPELLINGS)
def test_on_work_grant_mcp_is_blocked_wherever_work_dispatch_is(monkeypatch, spelling):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    expected = channel._blocked_tool_named(spelling.format(t="work_dispatch"))
    assert channel._blocked_tool_named(spelling.format(t="work_grant_mcp")) is expected
