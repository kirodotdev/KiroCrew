"""Main's answer with the runtime fabric off for the KAS projection
and the config document, and the fabric's answer on.

Off, importing the KAS harness loads no fabric-only module
(``cpu_lane``, ``worker_mcp_selection``, ``kas_app_loader``),
as on main.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from kiro_crew import platform_compat
from kiro_crew.console_ascii import to_ascii_symbols
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_FABRIC_ONLY = (
    "kiro_crew.cpu_lane",
    "kiro_crew.worker_mcp_selection",
    "kiro_crew.acp.kas_app_loader",
)


@pytest.mark.parametrize("module", ["kiro_crew.acp.harness.kas"])
@pytest.mark.xdist_group(name="subprocess_spawn")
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
        timeout=FALLBACK_TIMEOUT_SECS,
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
    assert [r.getMessage() for r in caplog.records if r.name == "kiro_crew.edition_locks"] == []


@pytest.mark.parametrize(
    "fabric, expected",
    [
        # MAIN_BASE value: [tenants_bucket(n) for n in (10, 11, 33, 65, 500)]
        ("0", ["8-10", "11+", "11+", "11+", "11+"]),
        ("1", ["8-10", "11-32", "33-64", "65+", "65+"]),
    ],
)
def test_the_tenant_buckets_are_mains_off_and_the_fabrics_on(fabric, expected, monkeypatch):
    from kiro_crew.metrics.chat_runtime_share import tenants_bucket

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    assert [tenants_bucket(n) for n in (10, 11, 33, 65, 500)] == expected


_FABRIC_KEYS = (
    ("agent", "workflow_default_width"),
    ("dashboard", "session_create_rate"),
    ("resource_limits", "background_cpu_weight"),
    ("work_ledger", "auto_resume"),
    ("work_ledger", "auto_resume_tries"),
)


@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
def test_the_document_carries_the_fabrics_keys_only_on(fabric, monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    d = KiroCrewConfig().to_dict()
    # MAIN_BASE value: a default to_dict() carries none of these keys
    present = [(s, k) for s, k in _FABRIC_KEYS if k in d.get(s, {})]
    assert present == ([] if fabric == "0" else list(_FABRIC_KEYS))


def test_off_a_value_set_only_in_memory_is_not_emitted(monkeypatch):
    # Off, main's capture holds what a file stores (test_runtime_fabric_off_stored_
    # fabric_keys.py); main had no such field to set.
    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    cfg = KiroCrewConfig()
    cfg.work_ledger.auto_resume = not cfg.work_ledger.auto_resume
    assert "auto_resume" not in cfg.to_dict()["work_ledger"]


@pytest.mark.parametrize(
    "fabric, expected",
    [
        # MAIN_BASE value: [_agent_section_fields({"chat_runtime_sharing_max_sessions": v})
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
    fabric = "kiro_crew.config.integration_sections_fabric"
    inputs = ({}, {"enabled": True}, {"stub_overrides": {"kirocrew-core": True}})
    # Put back before the switch goes on, so that no second copy of it is ever loaded.
    with monkeypatch.context() as unloaded:
        unloaded.delitem(sys.modules, fabric, raising=False)
        # MAIN_BASE value: [_resolve_stub_servers(d) for d in inputs]
        assert [_resolve_stub_servers(d) for d in inputs] == [
            [],
            [],
            _CORE_AND_FOLLOWERS[1:] + ["kirocrew-core"],
        ]
        assert fabric not in sys.modules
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
# The gateway command installs Node on a host without one.
cli._ensure_node = lambda *a, **k: True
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
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    lines = out.stdout.splitlines()
    answer = next((json.loads(x[7:]) for x in lines if x.startswith("ANSWER ")), None)
    gateway = next((x[8:] for x in lines if x.startswith("GATEWAY ")), None)
    return answer, gateway, out.stderr


@pytest.mark.xdist_group(name="subprocess_spawn")
def test_a_command_no_gateway_started_gives_one_answer_with_the_preview_stored_on(tmp_path):
    answer, _gw, err = _cli(tmp_path, ["config", "get", "agent.model"], stored_on=True)
    assert answer == [True, 100, True, "1"], err[-2000:]


@pytest.mark.xdist_group(name="subprocess_spawn")
def test_off_a_command_no_gateway_started_reads_mains_answers_and_sets_nothing(tmp_path):
    answer, _gw, err = _cli(tmp_path, ["config", "get", "agent.model"], stored_on=False)
    # MAIN_BASE value: the clamp reads a stored 100 as 64 and no stub is added
    assert answer == [False, 64, False, None], err[-2000:]


@pytest.mark.parametrize("stored_on, exported", [(False, "1"), (True, "0")])
@pytest.mark.xdist_group(name="subprocess_spawn")
def test_the_gateway_drops_an_inherited_value_and_freezes_the_stored_one(
    tmp_path, stored_on, exported
):
    _answer, gateway, err = _cli(
        tmp_path, ["gateway", "--port", "47911"], stored_on=stored_on, env_value=exported
    )
    assert gateway == ("1" if stored_on else "0"), err[-2000:]


_FABRIC_PATHS = [f"{s}.{k}" for s, k in _FABRIC_KEYS]


_MAINS_SETTINGS_SCRIPT = """
import hashlib, json
from kiro_crew.config import schema
paths = [e.path for e in schema.SCHEMA_REGISTRY]
print(len(paths), hashlib.sha256(json.dumps(paths).encode()).hexdigest())
"""


def test_off_the_settings_schema_serves_mains_keys_and_none_of_the_fabrics(monkeypatch, tmp_path):
    import hashlib

    from runtime_fabric_main_parent import main_value

    from kiro_crew.config import schema
    from kiro_crew.dashboard.handlers import config_all_settings as all_settings

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    paths = [e.path for e in schema.served_entries(schema.SCHEMA_REGISTRY)]
    # The switch's own preview row is served off: it is how the fabric is turned on.
    mains = [p for p in paths if p != "dashboard.feature_previews.runtime_fabric"]
    # MAIN_BASE value: sha256(json.dumps([e.path for e in SCHEMA_REGISTRY])), 1076
    # paths
    digest = hashlib.sha256(json.dumps(mains).encode()).hexdigest()
    pin = "1076 91f54b55b265340320083ddad9ac0a40c8ac61dd55272811607b47c6330ffd1d"
    ours = f"{len(mains)} {digest}"
    assert ours == main_value(
        tmp_path, _MAINS_SETTINGS_SCRIPT, pin, ours=ours, what="settings schema paths"
    )
    by_path = {e.path: e for e in schema.SCHEMA_REGISTRY}
    for path in _FABRIC_PATHS:
        assert all_settings.descriptor(by_path[path]) is None, path
        assert all_settings.generic_spec(path) is None, path


def test_on_the_settings_schema_serves_the_fabrics_keys(monkeypatch):
    from kiro_crew.config import schema
    from kiro_crew.dashboard.handlers import config_all_settings as all_settings

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    paths = {e.path for e in schema.served_entries(schema.SCHEMA_REGISTRY)}
    assert set(_FABRIC_PATHS) <= paths
    assert all_settings.generic_spec("dashboard.session_create_rate") is not None


@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
@pytest.mark.xdist_group(name="subprocess_spawn")
def test_the_served_help_is_mains_off_and_the_fabrics_on(fabric, tmp_path):
    probe = (
        "import json, sys\n"
        "from kiro_crew.config import schema\n"
        "by = {e.path: e for e in schema.SCHEMA_REGISTRY}\n"
        "d = schema.config_entry_to_dict(by['session.max_per_creator'])\n"
        "print(json.dumps([d['help'] == by['session.max_per_creator'].help,"
        " 'runtime' in d['help'].lower(),"
        " [m for m in sys.modules if m.startswith('kiro_crew.') and m.endswith('_fabric')]]))\n"
    )
    env = {
        **os.environ,
        "KIROCREW_HOME": str(tmp_path),
        "KIROCREW_RUNTIME_FABRIC": fabric,
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if p),
    }
    out = subprocess.run(
        [sys.executable, "-c", probe],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    mains, names_fabric, loaded = json.loads(out.stdout.strip().splitlines()[-1])
    if fabric == "0":
        assert (mains, names_fabric, loaded) == (True, False, [])
    else:
        assert (mains, names_fabric) == (False, True)
        assert "kiro_crew.config.sections_session_fabric" in loaded


@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
def test_a_patch_of_a_fabric_key_is_refused_off_as_an_unknown_key(fabric, monkeypatch):
    from kiro_crew.dashboard.handlers.core_config_schema import _editable_config_spec

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    specs = [_editable_config_spec(path) for path in _FABRIC_PATHS]
    # Off, each answers as main's unknown key (no rule: "field not editable").
    if fabric == "0":
        assert specs == [None] * len(_FABRIC_PATHS)
    else:
        assert all(spec is not None for spec in specs)


def _config_set(tmp_path, fabric, key, value):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    stored = {"work_ledger": {"auto_resume": False}}
    (home / "config.json").write_text(json.dumps(stored), encoding="utf-8")
    env = {
        **os.environ,
        "KIROCREW_HOME": str(home),
        "KIROCREW_RUNTIME_FABRIC": fabric,
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if p),
    }
    probe = (
        "import sys; sys.argv = ['kirocrew', *sys.argv[1:]]; from kiro_crew import cli; cli.main()"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe, "config", "set", key, value],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    written = json.loads((home / "config.json").read_text(encoding="utf-8"))
    return out.returncode, out.stdout, out.stderr, written.get("work_ledger", {})


def _as_captured(text: str) -> str:
    """*text* as a captured CLI prints it here: Windows spells the symbols in ASCII."""
    return to_ascii_symbols(text) if platform_compat.IS_WINDOWS else text


@pytest.mark.parametrize("key", ["work_ledger.auto_resume", "dashboard.session_create_rate"])
@pytest.mark.xdist_group(name="subprocess_spawn")
def test_off_config_set_of_a_fabric_key_is_refused_as_mains_unknown_key(key, tmp_path):
    rc, stdout, stderr, ledger = _config_set(tmp_path, "0", key, "5" if "rate" in key else "true")
    # MAIN_BASE value: `kirocrew config set <key> <value>` on this file
    said = f"❌ Unknown key: {key}\n"
    if key == "work_ledger.auto_resume":
        said += (
            "   It is in config.json, but this version does not read it, "
            "so setting it changes nothing.\n"
        )
    assert (rc, stdout, stderr, ledger) == (1, "", _as_captured(said), {"auto_resume": False})


@pytest.mark.xdist_group(name="subprocess_spawn")
def test_on_config_set_of_a_fabric_key_writes_it(tmp_path):
    rc, stdout, stderr, ledger = _config_set(tmp_path, "1", "work_ledger.auto_resume", "true")
    assert (rc, stdout, ledger.get("auto_resume")) == (
        0,
        _as_captured("✅ work_ledger.auto_resume = true\n"),
        True,
    ), stderr


@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
def test_the_stub_servers_help_is_mains_off_and_the_fabrics_on(fabric, monkeypatch):
    from kiro_crew.config import schema

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    [entry] = [e for e in schema.SCHEMA_REGISTRY if e.path == "mcp_gateway.stub_servers"]
    served = schema.config_entry_to_dict(entry)["help"]
    # MAIN_BASE value: the help main serves; on, the help names the preview
    assert (served == entry.help, "with the Runtime Fabric preview" in served) == (
        (True, False) if fabric == "0" else (False, True)
    )
