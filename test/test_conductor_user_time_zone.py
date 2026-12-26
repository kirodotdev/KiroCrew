"""Every conductor writes the times a person reads in that person's own zone.

GitHub and CI run logs stamp UTC (``2026-12-02T01:16:00Z``); the work ledger
stamps the gateway host's own clock with its offset (``2026-12-01T17:16:00-08:00``)
and its wake times in UTC. The one place the configured zone (``config.json``
``timezone``, the zone ``cron_add`` uses) reaches a conductor is the
``[CURRENT DATE]`` line. With nothing tying the two together, conductors copied
``01:16Z`` straight into their replies. Each agent that conducts must be
told to convert, by the one shared rule ``_LEDGER_CONDUCTOR_RULES`` holds.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew import agent


def _conductor_prompt(name: str) -> str:
    from kiro_crew.agent_materialization import conductor_agents
    from kiro_crew.context_assembly import member

    if name == "kirocrew-conductor":
        return agent._CONDUCTOR_SYSTEM_PROMPT
    if name == "kirocrew-team-lead":
        return agent._SHARED_CONDUCTOR_RULES_BLOCK
    if name == "kirocrew-mate-conductor":
        return member.operating_mode_block("Cove", ledger=True)
    if name == "kirocrew-pipeline-conductor":
        return conductor_agents._conductor_prompt(agent._PIPELINE_CONDUCTOR_SYSTEM_PROMPT)
    if name == "kirocrew-security-conductor":
        return conductor_agents._conductor_prompt(agent._SECURITY_CONDUCTOR_SYSTEM_PROMPT)
    return member.ledger_rules_block("worker.conducts")


@pytest.mark.parametrize(
    "name",
    [
        "kirocrew-conductor",
        "kirocrew-team-lead",
        "kirocrew-mate-conductor",
        "kirocrew-pipeline-conductor",
        "kirocrew-security-conductor",
        "conducting-worker",
    ],
)
def test_every_conductor_is_told_to_write_times_in_the_current_date_zone(name: str) -> None:
    text = " ".join(_conductor_prompt(name).split())
    rule = next(
        (s for s in re.split(r"(?<=\.)\s+", text) if "[CURRENT DATE]" in s and "UTC" in s), ""
    )
    assert rule, f"{name} has no rule converting UTC stamps to the [CURRENT DATE] zone"
