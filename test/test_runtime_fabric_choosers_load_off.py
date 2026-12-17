"""With the Runtime Fabric off, no site loads ``fabric_fields``, ``fabric_texts`` or
``dashboard.listen_backlog``, and each answers main's value.

The sites a gateway runs at boot (the installed specs, the crewmate pieces, the
listeners' backlog) and the ones it runs later (a Bot's ledger rules and conducting
kit, a conductor's wake line, a member session's KAS projection, a tool table's
validator) are all driven in one fresh interpreter, so no earlier test can have loaded
a chooser. Each expected value is main's expression over main's constants.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The module-scoped probe starts one interpreter child: one worker runs every case.
pytestmark = pytest.mark.xdist_group(name="test_runtime_fabric_choosers_load_off")

_CHOOSERS = (
    "kiro_crew.fabric_fields",
    "kiro_crew.fabric_texts",
    "kiro_crew.dashboard.listen_backlog",
)

_PROBE = r"""
import json, sys

from kiro_crew import agent as a, crewmate_prompts
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.agent_materialization import conductor_agents as c, service_agents as s
from kiro_crew.agent_materialization import worker_agent as w
from kiro_crew.context_assembly import member
from kiro_crew.dashboard import agent_ipc
from kiro_crew.ledger_wake import WAKE_READ_POINTER, wake_turn_text
from kiro_crew.mate_worker_conducts import conducting_worker_kit
from kiro_crew.mcp_tools.table import ToolTable
from kiro_crew.context_assembly.output_contract import ASK_CORE, WORKER_ASK_TAIL

ok = {}
rules = crewmate_prompts._table()["worker.coding_rules"]
ok["worker_prompt"] = w.worker_prompt() == (
    f"{a._WORKER_SYSTEM_PROMPT.rstrip()}\n\n{rules}\n\n{ASK_CORE}{WORKER_ASK_TAIL}"
)
ok["conductor_shipped_grants"] = c._conductor_shipped_grants() == c._conductor_shipped(
    a._CONDUCTOR_CORE_GRANTS, a._CONDUCTOR_DASHBOARD_GRANTS, a._LEDGER_CONDUCTOR_WORK_GRANTS
)
spec = c._conductor_spec(
    name="kirocrew-conductor", description="d", filename="kirocrew-conductor.json", source="probe"
)
ok["conductor_spec"] = spec["prompt"] == c.with_conductor_ask(a._CONDUCTOR_SYSTEM_PROMPT)
cfg = {"tools": ["@kirocrew-dashboard"], "allowedTools": []}
s._mount_team_lead_dispatch(cfg)
ok["team_lead_dispatch"] = set(a._CONDUCTOR_DASHBOARD_GRANTS) <= set(cfg["allowedTools"])
cap = {}
s.auto_approve.write_governed_spec = lambda path, config, source=None, **k: cap.setdefault("c", config)
s._install_team_lead_agent()
ok["team_lead_spec"] = cap["c"]["prompt"] == c.with_conductor_ask(
    f"{a._TEAM_LEAD_SYSTEM_PROMPT.rstrip()}\n\n{a._SHARED_CONDUCTOR_RULES_BLOCK}"
)
ok["crewmate_text"] = all(
    crewmate_prompts.text(k) == v for k, v in crewmate_prompts._table().items()
)
ok["fabric_backlog"] = agent_ipc.fabric_backlog() == {}
ok["ledger_rules_block"] = all(
    member.ledger_rules_block(key)
    == member._fill(
        key,
        **{n: a._LEDGER_CONDUCTOR_RULES[n].strip() for n in crewmate_prompts.placeholders(key)},
    )
    for key in ("conductor.patrol", "worker.conducts")
)
kit = conducting_worker_kit({"allowedTools": ["x"], "prompt": "p"})
ok["conducting_worker_kit"] = kit["allowedTools"] == list(
    dict.fromkeys(["x", *a._LEDGER_CONDUCTOR_WORK_GRANTS, *a._CONDUCTOR_DASHBOARD_GRANTS])
)
ok["wake_turn_text"] = wake_turn_text("item x changed") == f"item x changed\n{WAKE_READ_POINTER}"
out = to_client_custom_agent(
    "a", {"tools": [], "allowedTools": []}, "p", member_dispatch=True, session_key="member-bob"
)
allow = [r["match"] for r in out["permissions"]["rules"] if r["effect"] == "allow"]
ok["kas_member_dispatch"] = allow == [sorted(g[1:] for g in a._MEMBER_DASHBOARD_GRANTS)]
ok["table_validate"] = ToolTable("s", []).validate("no_such_tool", {"a": 1}) == {"a": 1}
loaded = [m for m in json.loads(sys.argv[1]) if m in sys.modules]
print(json.dumps({"ok": ok, "loaded": loaded}))
"""


def _probe(tmp_path: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    home = tmp_path / "person"
    home.mkdir()
    env["HOME"] = env["USERPROFILE"] = str(home)
    env["KIROCREW_HOME"] = str(tmp_path / "crew")
    env["KIROCREW_RUNTIME_FABRIC"] = "0"
    env["PYTHONPATH"] = str(Path(kiro_crew.__file__).parent.parent)
    out = subprocess.run(
        [sys.executable, "-c", _PROBE, json.dumps(_CHOOSERS)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    ).stdout
    return json.loads(out.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def probed(tmp_path_factory) -> dict:
    return _probe(tmp_path_factory.mktemp("choosers-off"))


def test_off_no_site_loads_a_fabric_chooser(probed):
    assert probed["loaded"] == []


@pytest.mark.parametrize(
    "site",
    [
        "worker_prompt",
        "conductor_shipped_grants",
        "conductor_spec",
        "team_lead_dispatch",
        "team_lead_spec",
        "crewmate_text",
        "fabric_backlog",
        "ledger_rules_block",
        "conducting_worker_kit",
        "wake_turn_text",
        "kas_member_dispatch",
        "table_validate",
    ],
)
def test_off_each_site_answers_mains_value(probed, site):
    assert probed["ok"][site] is True
