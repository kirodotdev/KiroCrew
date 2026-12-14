"""Main's answer with the runtime fabric off for the KAS projection, the permission
floor's hooks read and the config document, and the fabric's answer on.

Off, importing the KAS harness or the permission floor loads no fabric-only module
(``cpu_lane``, ``worker_mcp_selection``, ``kas_app_loader``, ``config.floor_hooks``),
as on main.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

_FABRIC_ONLY = (
    "kiro_crew.cpu_lane",
    "kiro_crew.worker_mcp_selection",
    "kiro_crew.acp.kas_app_loader",
    "kiro_crew.config.floor_hooks",
)


@pytest.mark.parametrize("module", ["kiro_crew.acp.harness.kas", "kiro_crew.permission_floor"])
def test_off_the_import_loads_no_fabric_only_module(module, tmp_path):
    probe = (
        "import json, sys, importlib; importlib.import_module(%r); "
        "print(json.dumps([m for m in %r if m in sys.modules]))" % (module, _FABRIC_ONLY)
    )
    env = {
        **os.environ,
        "KIROCREW_HOME": str(tmp_path),
        "KIROCREW_RUNTIME_FABRIC": "0",
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if p),
    }
    out = subprocess.run(
        [sys.executable, "-c", probe],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []


def test_off_a_stored_sharing_preview_logs_nothing_at_the_freeze(monkeypatch, caplog):
    from types import SimpleNamespace

    from kiro_crew import edition_locks

    previews = {"chat_runtime_sharing": True}
    cfg = SimpleNamespace(dashboard=SimpleNamespace(feature_previews=previews))
    monkeypatch.setenv(edition_locks.RUNTIME_FABRIC_ENV, "0")
    with caplog.at_level("WARNING", logger="kiro_crew.edition_locks"):
        assert edition_locks.freeze_runtime_fabric(cfg) is False
    assert os.environ[edition_locks.RUNTIME_FABRIC_ENV] == "0"
    assert [r.getMessage() for r in caplog.records] == []


@pytest.mark.parametrize(
    "fabric, expected",
    [
        # B=41b3bb88f3c value: [tenants_bucket(n) for n in (10, 11, 33, 65, 500)]
        ("0", ["8-10", "11+", "11+", "11+", "11+"]),
        ("1", ["8-10", "11-32", "33-64", "65+", "65+"]),
    ],
)
def test_the_tenant_buckets_are_mains_off_and_the_fabrics_on(fabric, expected, monkeypatch):
    from kiro_crew.metrics.chat_runtime_share import tenants_bucket

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    assert [tenants_bucket(n) for n in (10, 11, 33, 65, 500)] == expected


_FABRIC_KEYS = (
    ("agent", "chat_runtime_sharing_isolate_people"),
    ("agent", "learned_throttle_cap"),
    ("agent", "workflow_default_width"),
    ("dashboard", "session_create_rate"),
    ("memory", "consolidate_dispatched_workers"),
    ("resource_limits", "background_cpu_weight"),
    ("work_ledger", "auto_resume"),
    ("work_ledger", "auto_resume_tries"),
)


@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
def test_the_document_carries_the_fabrics_keys_only_on(fabric, monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    d = KiroCrewConfig().to_dict()
    # B=41b3bb88f3c value: a default to_dict() carries none of these keys
    present = [(s, k) for s, k in _FABRIC_KEYS if k in d.get(s, {})]
    assert present == ([] if fabric == "0" else list(_FABRIC_KEYS))


def test_off_a_stored_value_that_differs_from_the_default_is_kept(monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    cfg = KiroCrewConfig()
    cfg.work_ledger.auto_resume = not cfg.work_ledger.auto_resume
    assert cfg.to_dict()["work_ledger"]["auto_resume"] is cfg.work_ledger.auto_resume


@pytest.mark.parametrize(
    "fabric, expected",
    [
        # B=41b3bb88f3c value: [_agent_section_fields({"chat_runtime_sharing_max_sessions": v})
        #   .chat_runtime_sharing_max_sessions for v in (0, 1, 8, 64, 100, 600)]
        ("0", [1, 1, 8, 64, 64, 64]),
        ("1", [0, 1, 8, 64, 100, 512]),
    ],
)
def test_the_sharing_cap_is_clamped_as_main_off_and_wider_on(fabric, expected, monkeypatch):
    from kiro_crew.config.loader_builders import _agent_section_fields

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    got = [
        _agent_section_fields(
            {"chat_runtime_sharing_max_sessions": v}
        ).chat_runtime_sharing_max_sessions
        for v in (0, 1, 8, 64, 100, 600)
    ]
    assert got == expected


def test_a_load_before_the_freeze_reads_the_documents_switch(monkeypatch):
    from kiro_crew.config.loader_builders import _agent_section_fields

    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    on = {"dashboard": {"feature_previews": {"runtime_fabric": True}}}
    agent = _agent_section_fields({"chat_runtime_sharing_max_sessions": 100}, on)
    assert agent.chat_runtime_sharing_max_sessions == 100
    assert (
        _agent_section_fields(
            {"chat_runtime_sharing_max_sessions": 100}
        ).chat_runtime_sharing_max_sessions
        == 64
    )


_CORE_AND_FOLLOWERS = [
    "kirocrew-core",
    "kirocrew-cron",
    "kirocrew-guide",
    "kirocrew-mate",
    "kirocrew-panel",
    "kirocrew-dashboard",
    "kirocrew-work",
    "kirocrew-crew-log",
    "kirocrew-debug",
]


def test_off_the_stub_set_is_mains_and_reads_no_fabric_module(monkeypatch):
    import sys

    from kiro_crew.config.integration_sections import _resolve_stub_servers

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.delitem(sys.modules, "kiro_crew.config.integration_sections_fabric", raising=False)
    inputs = ({}, {"enabled": True}, {"stub_overrides": {"kirocrew-core": True}})
    # B=41b3bb88f3c value: [_resolve_stub_servers(d) for d in inputs]
    assert [_resolve_stub_servers(d) for d in inputs] == [
        [],
        [],
        _CORE_AND_FOLLOWERS[1:] + ["kirocrew-core"],
    ]
    assert "kiro_crew.config.integration_sections_fabric" not in sys.modules
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert _resolve_stub_servers({"enabled": True}) == _CORE_AND_FOLLOWERS


_CLI_PROBE = """
import json, os, sys
sys.argv = ["kirocrew", *json.loads(sys.argv[1])]
from kiro_crew import cli, cli_server

async def _stop(*a, **k):
    print("GATEWAY", os.environ.get("KIROCREW_RUNTIME_FABRIC"))
    raise SystemExit(0)

cli_server.run_gateway = _stop
try:
    cli.main()
except SystemExit:
    pass
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.edition_locks import runtime_fabric_on

cfg = KiroCrewConfig.load()
print("ANSWER", json.dumps([
    runtime_fabric_on(),
    cfg.agent.chat_runtime_sharing_max_sessions,
    "kirocrew-core" in cfg.mcp_gateway.stub_servers,
    os.environ.get("KIROCREW_RUNTIME_FABRIC"),
]))
"""


def _cli(tmp_path, argv, stored_on, env_value=None):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    previews = {"runtime_fabric": True} if stored_on else {}
    (home / "config.json").write_text(
        json.dumps(
            {
                "dashboard": {"feature_previews": previews},
                "agent": {"chat_runtime_sharing_max_sessions": 100},
                "mcp_gateway": {"enabled": True},
            }
        ),
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_RUNTIME_FABRIC"}
    env.update(KIROCREW_HOME=str(home), PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
    if env_value is not None:
        env["KIROCREW_RUNTIME_FABRIC"] = env_value
    out = subprocess.run(
        [sys.executable, "-c", _CLI_PROBE, json.dumps(argv)],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    lines = out.stdout.splitlines()
    answer = next((json.loads(x[7:]) for x in lines if x.startswith("ANSWER ")), None)
    gateway = next((x[8:] for x in lines if x.startswith("GATEWAY ")), None)
    return answer, gateway, out.stderr


def test_a_command_no_gateway_started_gives_one_answer_with_the_preview_stored_on(tmp_path):
    answer, _gw, err = _cli(tmp_path, ["config", "get", "agent.model"], stored_on=True)
    assert answer == [True, 100, True, "1"], err[-2000:]


def test_off_a_command_no_gateway_started_reads_mains_answers_and_sets_nothing(tmp_path):
    answer, _gw, err = _cli(tmp_path, ["config", "get", "agent.model"], stored_on=False)
    # B=41b3bb88f3c value: the clamp reads a stored 100 as 64 and no stub is added
    assert answer == [False, 64, False, None], err[-2000:]


@pytest.mark.parametrize("stored_on, exported", [(False, "1"), (True, "0")])
def test_the_gateway_drops_an_inherited_value_before_its_own_freeze(tmp_path, stored_on, exported):
    _answer, gateway, err = _cli(
        tmp_path, ["gateway", "--port", "47911"], stored_on=stored_on, env_value=exported
    )
    assert gateway == "None", err[-2000:]
