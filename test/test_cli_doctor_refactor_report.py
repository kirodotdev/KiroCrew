"""The whole ``kirocrew doctor`` report, frozen as text.

The section tests beside this file each pin one section. What none of them pins is
the ORCHESTRATION: which sections run, in what order, which headers and rows the
orchestrator prints itself, which values it threads from one section into the next
(the resolved kiro-cli binary, the project directory, the dashboard host and port,
the loaded credentials), how every section's issues aggregate into the closing
verdict, and the exit status. This file pins those, byte for byte, on four hosts.

Every section the orchestrator calls BY NAME is replaced with a marker through
``kiro_crew.cli_doctor`` -- the patch target every other doctor test uses -- so a
marker that stops printing is also a patch seam that stopped reaching its call site.
The rows the orchestrator composes from its own probes run for real, against probes
pinned here. Linux only: the rows describe a Linux host, and the platform branches
each section takes are the section tests' subject.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
import urllib.error
from datetime import timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from default_data_home_helpers import default_data_home  # noqa: F401

from kiro_crew import _llama_lib_path, cli_doctor, loopback_http
from kiro_crew.agent_sdk import kiro_cli_release
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.doctor_checks import access, agents, install, mcp, services
from kiro_crew.platform import PlatformCompositionError
from kiro_crew.service import live_target

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the frozen report describes a Linux host"
)

#: Every section the orchestrator calls by name, in call order on a host where all
#: of them run. A marker prints ``<<name>>`` in the report where the section's own
#: output would be.
_SECTIONS = (
    "_doctor_headless_auth",
    "_doctor_claude_backend",
    "_doctor_codex_backend",
    "_doctor_agent_auth",
    "_doctor_effective_model",
    "_doctor_member_dispatchability",
    "_doctor_member_memory_bindings",
    "render_doctor_section",
    "_doctor_managed_service_policy",
    "_doctor_data_home",
    "_doctor_data_home_owner",
    "_doctor_cron_script_sources",
    "_doctor_skill_currency",
    "_doctor_deprecated_agent_specs",
    "_doctor_path_launcher",
    "_doctor_service_launch",
    "_doctor_trust_root",
    "_doctor_signing_key",
    "_doctor_name_grant_platform_scope",
    "_doctor_strict_identity",
    "_doctor_mcp_gateway_daemon",
    "_doctor_mcp_share_refused",
    "_doctor_dropped_mcp_servers",
    "_doctor_unresolved_mcp_refs",
    "_doctor_backend_ability_cards",
    "_doctor_selected_backend_projection",
    "_doctor_credentials",
    "_doctor_agents_janitor",
    "_doctor_kas",
    "_doctor_pod_session_bus",
    "_doctor_sandbox",
    "_doctor_live_target_pointer",
    "_doctor_masked_credential_aliases",
    "_doctor_memory_pressure",
    "_doctor_runtime_tmpfs",
    "_doctor_temp_directories",
    "_doctor_cli_installer_residue",
    "_doctor_cron_health",
    "_doctor_task_store",
    "_doctor_overload_resilience",
    "doctor_dead_paths",
    "_doctor_mcp_tools",
    "_doctor_mcp_governance",
    "_doctor_import_path",
    "_doctor_source_checkout",
    "_doctor_model_url_reachable",
    "_doctor_discord",
    "_doctor_whatsapp",
    "_doctor_kiro_chat_delegate",
)

#: The sections that take the shared ``issues`` list, so a marker can add to it.
_TAKES_ISSUES = frozenset(_SECTIONS) - {
    "_doctor_claude_backend",
    "_doctor_agent_auth",
    "_doctor_data_home",
    "_doctor_path_launcher",
    "_doctor_service_launch",
    "_doctor_trust_root",
    "_doctor_name_grant_platform_scope",
    "_doctor_strict_identity",
    "_doctor_unresolved_mcp_refs",
    "_doctor_backend_ability_cards",
    "_doctor_selected_backend_projection",
    "_doctor_overload_resilience",
    "_doctor_source_checkout",
}

#: Sections defined in a family AFTER the move. The facade forwards only the names
#: it held before, so these are stubbed on their family module.
_FAMILY_ONLY = {
    "_doctor_codex_backend": agents,
    "_doctor_signing_key": access,
    "_doctor_kiro_chat_delegate": services,
    "_doctor_service_launch": install,
    "_doctor_dropped_mcp_servers": mcp,
}

_GATED_OFF = frozenset({"kirocrew-computer"})
_KIRO = "/opt/kiro/bin/kiro-cli"
#: What follows a kiro-cli version inside the tested range.
_TESTED = " (tested range 2.27.0 to 3.x)"
#: The Connectivity row of a Kiro CLI role: the version the launcher answers.
_KIRO_ROWS = f"  kiro-cli:    ✅ kiro-cli 3.1.0{_TESTED}\n"
#: The Connectivity row of the default host: KAS runs Kiro Crew's own engine, so
#: the row names that engine and never spawns kiro-cli.
_ENGINE_ROWS = "  engine:      ⏭  no KAS bundle installed (see the KAS backend section)\n"


#: Where a section's signature puts the shared ``issues`` list, for the ones that do
#: not take it first.
_ISSUES_POSITION = {
    "_doctor_effective_model": 2,
    "_doctor_member_dispatchability": 1,
    "_doctor_member_memory_bindings": 1,
    "_doctor_deprecated_agent_specs": 1,
    "_doctor_mcp_share_refused": 1,
    "_doctor_mcp_tools": 1,
    "_doctor_mcp_governance": 1,
    "_doctor_discord": 3,
    "_doctor_whatsapp": 1,
    "_doctor_kiro_chat_delegate": 1,
}


def _issues_arg(name: str, args: tuple) -> list[str]:
    """The ``issues`` list a section was handed."""
    return args[_ISSUES_POSITION.get(name, 0)]


class _Host:
    """One pinned host: the probes the orchestrator reads, and a call log."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp = tmp_path
        self.mp = monkeypatch
        self.calls: list[tuple[str, tuple, dict]] = []
        self.issue_from: set[str] = set()
        self.which: dict[str, str] = {}
        self.runs: dict[tuple[str, ...], subprocess.CompletedProcess | BaseException] = {}
        self.urls: dict[str, object] = {}
        self.home = tmp_path / "datahome"
        self.home.mkdir()
        self.agents = tmp_path / "agents"
        self.agents.mkdir()
        self.cfg = KiroCrewConfig()
        self.cfg.stt.enabled = False
        self.cfg.agent.model = "auto"
        self.cfg.agent.approval_mode = "reads"
        self.cfg.dashboard.url = "http://localhost:8765"
        self.creds: dict[str, str] = {}
        self.readiness: list[SimpleNamespace] = []
        self.install()

    def install(self) -> None:
        from kiro_crew.doctor_checks import confinement

        mp = self.mp
        for var in (
            "KIROCREW_PROJECT_DIR",
            "SSH_CONNECTION",
            "SSH_CLIENT",
            "KIROCREW_PORT",
            "KIROCREW_BIND",
            "LLAMA_CPP_LIB_PATH",
            "KIRO_CHAT_LOG_FILE",
        ):
            mp.delenv(var, raising=False)
        mp.setattr(cli_doctor, "__file__", str(self.tmp / "pkg" / "src" / "kiro_crew" / "x.py"))
        mp.setattr(cli_doctor, "KIRO_AGENTS_DIR", self.agents)
        mp.setattr(cli_doctor, "config_dir", lambda: self.home)
        mp.setattr(cli_doctor, "data_home", lambda: self.home)
        mp.setattr(cli_doctor, "warm_backend", lambda timeout=None: None)
        mp.setattr(cli_doctor, "_mc_version", "9.9.9")
        mp.setattr(live_target, "selected_version", lambda: ("9.9.9", None))
        mp.setattr(cli_doctor, "MIN_NODE_VERSION", (20, 0, 0))
        mp.setattr(KiroCrewConfig, "load", classmethod(lambda cls: self.cfg))
        mp.setattr(KiroCrewConfig, "load_credentials", lambda cfg, **kw: dict(self.creds))
        # The memory index is on by default; its row must not depend on whether this
        # interpreter has the optional usearch extra.
        usearch = ModuleType("usearch")
        usearch.index = ModuleType("usearch.index")  # type: ignore[attr-defined]
        mp.setitem(sys.modules, "usearch", usearch)
        mp.setitem(sys.modules, "usearch.index", usearch.index)  # type: ignore[attr-defined]
        # A test run from an agent's shell is itself confined: pin the vantage.
        mp.setattr(confinement, "_doctor_vantage_confined", lambda: False)
        mp.setattr(cli_doctor, "resolve_kiro_cli", lambda: self.kiro)
        # The engine KAS runs: none installed, whatever an engine root on this
        # host or an earlier test in this worker holds.
        mp.setattr(cli_doctor.kas_bundle, "installed_bundle", lambda *a, **k: None)
        mp.setattr(cli_doctor.kas_bundle, "installed_engine_label", lambda: None)
        mp.setattr(cli_doctor.shutil, "which", lambda name, **_kw: self.which.get(name))
        mp.setattr(cli_doctor.gateway_lock, "lock_holder", self._lock_holder)
        mp.setattr(
            cli_doctor, "derive_capability", lambda: SimpleNamespace(managed_by=self.managed_by)
        )
        mp.setattr(cli_doctor.subprocess, "run", self._run)
        mp.setattr(cli_doctor.urllib.request, "urlopen", self._urlopen)
        mp.setattr(loopback_http, "loopback_urlopen", self._urlopen)
        mp.setattr(services, "_direct_urlopen", self._urlopen)
        mp.setattr(cli_doctor, "current_context", lambda: self.ctx)
        mp.setattr(cli_doctor, "_agent_spec_model_problems", self._model_pins)
        mp.setattr(cli_doctor, "_doctor_gated_off_mcps", lambda: _GATED_OFF)
        mp.setattr(cli_doctor, "_source_checkout_root", lambda: self.source_root)
        mp.setattr(cli_doctor, "_venv_deps_ok", lambda venv_py: self.venv_deps_ok)
        mp.setattr(cli_doctor, "pip_install_channel_available", lambda: self.pip_ok)
        mp.setattr(cli_doctor, "pip_install_command_for", lambda *s: "PIP " + " ".join(s))
        mp.setattr(cli_doctor, "pip_install_command", lambda extra: f"PIP-EXTRA {extra}")
        mp.setattr(cli_doctor, "_load_llama_class", lambda: self.llama)
        mp.setattr(cli_doctor, "_platform_libs_dirname", lambda: self.libs_dir)
        mp.setattr(cli_doctor, "verify_vendored_libs", lambda: self.vendored)
        # The lib-path row reads the start-up record as well as the variable cleared
        # above, and a start-up step that ran earlier in this process leaves that record.
        mp.setattr(cli_doctor, "dropped_inherited_lib_path", lambda: None)
        mp.setattr(cli_doctor, "resolve_custom_model", lambda: self.custom_model)
        mp.setattr(cli_doctor, "model_file_present", lambda path=None: self.model_present)
        mp.setattr(cli_doctor, "default_model_path", lambda: self.tmp / "model.gguf")
        mp.setattr(cli_doctor, "availability_detail", lambda stt_config=None: self.stt_engine)
        mp.setattr(cli_doctor, "ensure_ffmpeg_in_path", lambda: None)
        mp.setattr(cli_doctor, "_find_ffmpeg", lambda: self.ffmpeg)
        mp.setattr(cli_doctor.stt, "resolve_model", lambda name: self.stt_model)
        mp.setattr(cli_doctor.stt, "is_present", lambda model: False)
        mp.setattr(cli_doctor.stt, "models_dir", lambda: self.tmp / "stt")
        mp.setattr(cli_doctor.platform_compat, "is_bundled_interpreter", lambda: False)
        mp.setattr(cli_doctor._plat, "system", lambda: "Linux")
        mp.setattr(cli_doctor, "get_dumps_dir", lambda: self.tmp / "dumps")
        mp.setattr(cli_doctor, "newest_dump_with_stacks", lambda d=None: self.dump)
        mp.setattr(cli_doctor, "dump_age_seconds", lambda p: self.dump_age)
        mp.setattr(cli_doctor, "dumps_with_stacks", lambda d=None: self.stalls)
        mp.setattr(cli_doctor, "dump_superseded", lambda p, d=None: self.superseded)
        mp.setattr(
            cli_doctor, "dump_first_stack_lines", lambda p, max_lines=5: ['File "loop.py", 1']
        )
        mp.setattr(cli_doctor, "attribute_dump", lambda p, base: self.attribution)
        mp.setattr(cli_doctor, "dump_fired_at", lambda p: "2026-11-07T18:28:28Z")
        mp.setattr(cli_doctor, "describe", lambda a: ["surface: cron", "job: nightly"])
        mp.setattr(cli_doctor, "job_pause_state_from_disk", lambda job_id: self.paused)
        mp.setattr(cli_doctor, "machine_hostname", lambda: "devbox")
        # A test host that is itself a Session Manager shell must not change the report.
        mp.setattr("kiro_crew.dashboard.urls.is_ssm_session", lambda: False)
        mp.setattr(cli_doctor, "is_local_only", lambda host, has_slack: self.local)
        import kiro_crew._sqlite_compat as sqlite_compat
        import kiro_crew.channels as channels

        mp.setattr(sqlite_compat, "fts5_available", lambda: self.fts5)
        # The timezone-data row reads the host's zone files; pin both probes so
        # the host's real data never decides.
        mp.setattr(install, "_tz_probe_offset", lambda: self.tz_offset)
        mp.setattr(install, "_tz_data_from_system", lambda: True)
        mp.setattr(channels, "channel_readiness", lambda cfg, creds: tuple(self.readiness))
        import kiro_crew.doctor_checks.resources as resources

        # Added after the sections moved, so the facade does not forward it: the
        # marker goes on the family that defines it. The real section reads the
        # host's process table, which no frozen report can pin.
        mp.setattr(resources, "_doctor_acp_runtimes", self._marker("_doctor_acp_runtimes"))
        # Same reason: the real section reads the host's kernel limits and cgroup tree.
        mp.setattr(resources, "_doctor_task_ceilings", self._marker("_doctor_task_ceilings"))
        import kiro_crew.doctor_checks.scratch as scratch

        # Same reason: the real section walks the scratch root under the data home.
        mp.setattr(scratch, "_doctor_unowned_scratch", self._marker("_doctor_unowned_scratch"))
        import kiro_crew.doctor_checks.workload as workload

        # Same reason: added after the move. The real section walks the host's
        # ledger stores, which no frozen report can pin.
        mp.setattr(workload, "_doctor_ledger_backlog", self._marker("_doctor_ledger_backlog"))
        # Same reason: it reads the session tree checkpoint's marker under the data home.
        mp.setattr(
            workload,
            "_doctor_session_tree_checkpoint",
            self._marker("_doctor_session_tree_checkpoint"),
        )
        mp.setitem(sys.modules, "faiss", None)
        mp.setitem(sys.modules, "amazon_transcribe", None)
        mp.setitem(sys.modules, "amazon_transcribe.client", None)
        mp.setitem(sys.modules, "boto3", None)
        for name in _SECTIONS:
            if name in _FAMILY_ONLY:
                # A section added after the move is not re-exported through the
                # facade (see test_cli_doctor_refactor_facade), so it is stubbed
                # on the family that defines it.
                mp.setattr(_FAMILY_ONLY[name], name, self._marker(name))
                continue
            mp.setattr(cli_doctor, name, self._marker(name))

        self.kiro: str | None = _KIRO
        self.gateway_pid: int | str | None = None
        self.managed_by = "wheel"
        self.ctx = SimpleNamespace(
            profile="standalone",
            jail=SimpleNamespace(
                status_detail=lambda: "no jail backend (public build)", available=lambda: False
            ),
            slack_gate=SimpleNamespace(validate_enterprise=lambda token, extra_ids: True),
        )
        self.pins: list[tuple[str, str, str]] | None = []
        self.source_root: Path | None = None
        self.venv_deps_ok = True
        self.pip_ok = True
        self.llama: object = object
        self.libs_dir: str | None = "linux-x86_64"
        self.vendored: dict[str, list[str]] = {}
        self.custom_model: object = None
        self.model_present = True
        self.stt_engine = SimpleNamespace(ok=True, detail="", code="")
        self.ffmpeg: str | None = "/usr/bin/ffmpeg"
        self.stt_model = SimpleNamespace(
            name="base.en", filename="base.en.bin", size_bytes=148_000_000
        )
        self.dump: Path | None = None
        self.dump_age = 0.0
        self.stalls = 0
        self.superseded = False
        self.attribution = SimpleNamespace(is_cron=False, job=None, host_pause_secs=None)
        self.paused: str | None = None
        self.local = True
        self.fts5 = True
        self.tz_offset = timedelta(hours=-7)

    def _marker(self, name: str):
        def marker(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            print(f"  <<{name}>>")
            if name in self.issue_from and name in _TAKES_ISSUES:
                _issues_arg(name, args).append(f"{name} issue")

        return marker

    def _lock_holder(self, home):
        if self.gateway_pid == "indeterminate":
            raise cli_doctor.gateway_lock.LockProbeError("probe could not answer")
        return SimpleNamespace(pid=self.gateway_pid)

    def _model_pins(self, project_dir=None, provider="acp", cfg=None):
        kwargs = {"project_dir": project_dir, "cfg": cfg}
        self.calls.append(("_agent_spec_model_problems", (), kwargs))
        return self.pins

    def _run(self, argv, *args, **kwargs):
        key = tuple(str(part) for part in argv)
        if key not in self.runs:
            raise AssertionError(f"doctor spawned an unpinned command: {key}")
        answer = self.runs[key]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def _urlopen(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        answer = self.urls.get(url, urllib.error.URLError("nothing listens here"))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def called(self, name: str) -> tuple[tuple, dict]:
        matches = [(a, k) for n, a, k in self.calls if n == name]
        assert len(matches) == 1, (name, len(matches))
        return matches[0]

    def run(self, capsys, **kwargs) -> tuple[str, int | None]:
        code: int | None = None
        try:
            cli_doctor._doctor(**kwargs)
        except SystemExit as exc:
            code = exc.code
        out = capsys.readouterr().out
        # The project_dir remedy lines shell-quote the file they name, which adds quotes
        # once the run root holds a character the shell reads, such as "(".
        project_dir_file = str(self.home / "project_dir")
        out = out.replace(shlex.quote(project_dir_file), project_dir_file)
        out = out.replace(str(self.tmp), "<TMP>")
        out = out.replace(sys.executable, "<PYTHON>").replace(sys.version.split()[0], "<PYVER>")
        return out, code


def _done(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")


class _Response:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


@pytest.fixture
def host(tmp_path, monkeypatch) -> _Host:
    return _Host(tmp_path, monkeypatch)


_READY = """\
Kiro Crew Doctor 👻

Platform
  edition:     ✅ standalone
  jail:        ⏭  no jail backend (public build)
Dependencies
  kiro-cli:    ✅ /opt/kiro/bin/kiro-cli
  <<_doctor_headless_auth>>
  <<_doctor_claude_backend>>
  <<_doctor_codex_backend>>
  <<_doctor_agent_auth>>
  git:         ✅ /usr/bin/git
  node:        ✅ /usr/bin/node (v22.3.0)

Project
  source dir:  ✅ <TMP>/checkout (Kiro Crew source checkout)
  git repo:    ✅

Agent
  config:      ✅ <TMP>/agents/kirocrew.json
  model pins:  ✅ no unusable spellings in agent specs

Configuration
  config dir:  ✅ <TMP>/datahome
  provider:    acp
  model:       auto
  approval:    reads
  dashboard:   http://localhost:8765
  bind:        127.0.0.1 (local-only, SSH tunnel for remote)
  auth:        token required — loopback is not exempt (CLI/MCP use the local secret)
  <<_doctor_effective_model>>
  <<_doctor_member_dispatchability>>
  <<_doctor_member_memory_bindings>>
  <<render_doctor_section>>
  <<_doctor_managed_service_policy>>
  <<_doctor_data_home>>
  <<_doctor_data_home_owner>>
  <<_doctor_cron_script_sources>>
  <<_doctor_skill_currency>>
  <<_doctor_deprecated_agent_specs>>
  <<_doctor_path_launcher>>
  <<_doctor_service_launch>>
  <<_doctor_trust_root>>
  <<_doctor_signing_key>>
  <<_doctor_name_grant_platform_scope>>
  <<_doctor_strict_identity>>
  <<_doctor_mcp_gateway_daemon>>
  <<_doctor_mcp_share_refused>>
  <<_doctor_dropped_mcp_servers>>
  <<_doctor_unresolved_mcp_refs>>
  <<_doctor_backend_ability_cards>>
  <<_doctor_selected_backend_projection>>
  <<_doctor_credentials>>
  <<_doctor_agents_janitor>>
  <<_doctor_kas>>
  <<_doctor_pod_session_bus>>
  <<_doctor_sandbox>>
  <<_doctor_live_target_pointer>>
  <<_doctor_masked_credential_aliases>>
  <<_doctor_memory_pressure>>
  <<_doctor_acp_runtimes>>
  <<_doctor_task_ceilings>>
  <<_doctor_runtime_tmpfs>>
  <<_doctor_unowned_scratch>>
  <<_doctor_temp_directories>>
  <<_doctor_cli_installer_residue>>
  <<_doctor_cron_health>>
  <<_doctor_task_store>>
  <<_doctor_overload_resilience>>
  <<_doctor_ledger_backlog>>
  <<doctor_dead_paths>>

MCP Tools
  <<_doctor_mcp_tools>>
  <<_doctor_mcp_governance>>

Runtime
  python:      ✅ <PYTHON> (<PYVER>)
  kiro_crew:   ✅ 9.9.9
  deps:        ✅ websockets, slack_sdk, aiohttp available
  <<_doctor_import_path>>
  sqlite fts5: ✅ available
  tz data:     ✅ current (IANA tzdb 2026b or later)
               Sample check on America/Vancouver, not your configured zone.

Vector Memory (in-process embeddings)
  runtime:     ✅ vendored llama-cpp-python importable
  faiss:       ⏹ not installed (optional) — episodic recall uses the stdlib fallback; installing faiss-cpu accelerates it
               Install: PIP faiss-cpu
  model:       ✅ <TMP>/model.gguf
  embeddings:  ✅ always-on
  index:       ✅ memory index 'on' (local backend)

Speech-to-Text
  status:      ⏹ disabled (enable from dashboard → Settings → Voice → Speech-to-Text)
  ffmpeg:      ✅ available

Slack Integration
  status:      ⏭  not configured (optional)
  setup:       run 'kirocrew setup --slack', or connect any channel
               (Slack, Discord, Telegram, …) from the dashboard
  <<_doctor_discord>>
  <<_doctor_whatsapp>>

Other Channels
  status:      ⏭  none enabled (optional)
  setup:       connect one from the dashboard's Settings > Messaging Channels

Loop-stall Crash Dumps
  dumps:       ✅ no crash dumps found (healthy)
  dump dir:    <TMP>/dumps
  <<_doctor_session_tree_checkpoint>>

Connectivity
  engine:      ⏭  no KAS bundle installed (see the KAS backend section)
  <<_doctor_kiro_chat_delegate>>
  gateway:     ⏹  not running

✅ Kiro Crew is ready!
"""

#: The same host with the Kiro CLI backend selected for both roles: its
#: Connectivity row asks the launcher for its version.
_READY_KIRO = _READY.replace(_ENGINE_ROWS, _KIRO_ROWS)


def _ready(host: _Host) -> None:
    checkout = host.tmp / "checkout"
    for marker in ("skills", "src/kiro_crew", ".git"):
        (checkout / marker).mkdir(parents=True)
    host.mp.setenv("KIROCREW_PROJECT_DIR", str(checkout))
    (host.agents / "kirocrew.json").write_text("{}", encoding="utf-8")
    host.which.update(git="/usr/bin/git", node="/usr/bin/node")
    host.runs[("/usr/bin/node", "-v")] = _done("v22.3.0\n")
    host.runs[(_KIRO, "--version")] = _done("kiro-cli 3.1.0\n")
    (host.tmp / "dumps").mkdir()
    host.readiness = [
        SimpleNamespace(
            channel_type="telegram",
            enabled=False,
            ready=False,
            missing_credentials=(),
            missing_config=(),
        )
    ]


def test_a_ready_host_prints_every_section_in_order_and_passes(host, capsys) -> None:
    _ready(host)

    out, code = host.run(capsys)

    assert out == _READY
    assert code is None
    # The sections that take a positional input receive the orchestrator's values.
    args, _ = host.called("_doctor_effective_model")
    assert args[0] is host.cfg and args[1] == str(host.tmp / "checkout")
    args, kwargs = host.called("_doctor_mcp_tools")
    assert args[0] == host.agents / "kirocrew.json" and kwargs == {"gated_off": _GATED_OFF}
    args, kwargs = host.called("_doctor_mcp_governance")
    assert args[0] == host.agents / "kirocrew.json" and kwargs["gated_off"] is _GATED_OFF
    args, kwargs = host.called("doctor_dead_paths")
    assert kwargs == {"agents_dir": host.agents}
    args, _ = host.called("_doctor_agents_janitor")
    assert args[1] is host.cfg.agent.sweep_agents_backups
    args, _ = host.called("_doctor_discord")
    assert args[0] is host.cfg and args[1] == {} and args[2] == 8765
    args, _ = host.called("_agent_spec_model_problems")
    assert host.called("_agent_spec_model_problems")[1] == {
        "project_dir": str(host.tmp / "checkout"),
        "cfg": host.cfg,
    }
    # One issues list threads through every section that reports into it.
    lists = {id(_issues_arg(n, a)) for n, a, _k in host.calls if n in _TAKES_ISSUES}
    assert len(lists) == 1


_LAUNCH_FAILURES = pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (subprocess.TimeoutExpired([_KIRO, "--version"], 5), "--version did not answer in 5s"),
        (
            FileNotFoundError(2, "No such file or directory"),
            "cannot be launched (No such file or directory)",
        ),
        (PermissionError(13, "Permission denied"), "cannot be launched (Permission denied)"),
    ],
    ids=["hangs", "missing", "not-executable"],
)


def _run_with_launch_failure(host, capsys, failure: BaseException) -> tuple[str, int | None]:
    host.runs[(_KIRO, "--version")] = failure
    try:
        return host.run(capsys)
    except (subprocess.TimeoutExpired, OSError) as exc:
        pytest.fail(f"doctor raised {exc!r} instead of printing the kiro-cli row")


@pytest.mark.parametrize(
    "member_backend", ["claude", ACP_BACKEND_KAS], ids=["claude-member", "kas-member"]
)
def test_a_kiro_cli_no_selected_route_runs_is_never_launched_and_doctor_passes(
    host, capsys, member_backend: str
) -> None:
    """A launcher left on PATH that no role runs is reported, never executed.

    No ``--version`` answer is pinned, so a spawn fails the run as an unpinned
    command: a stale launcher that hangs cannot hold doctor for the timeout.
    """
    _ready(host)
    host.cfg.agent.acp_backend = "claude"
    host.cfg.agent.member_acp_backend = member_backend
    host.runs.pop((_KIRO, "--version"), None)

    out, code = host.run(capsys)

    if member_backend == ACP_BACKEND_KAS:
        # KAS crewmates run Crew's own engine: the engine row reports it, as on a
        # KAS main, and kiro-cli is still never launched.
        assert out == _READY
    else:
        row = "  kiro-cli:    ⏭  not probed (no selected backend runs it)\n"
        assert out == _READY.replace(_ENGINE_ROWS, row)
    assert code is None


@pytest.mark.parametrize(
    ("backend", "member_backend"),
    [
        (ACP_BACKEND_KIRO, "claude"),
        ("claude", ACP_BACKEND_KIRO),
        (ACP_BACKEND_KIRO, ACP_BACKEND_KAS),
    ],
)
@_LAUNCH_FAILURES
def test_a_kiro_cli_a_selected_route_runs_is_an_issue_and_doctor_still_summarizes(
    host, capsys, backend, member_backend, failure, reason
) -> None:
    _ready(host)
    host.cfg.agent.acp_backend = backend
    host.cfg.agent.member_acp_backend = member_backend

    out, code = _run_with_launch_failure(host, capsys, failure)

    assert f"  kiro-cli:    ❌ {reason} (a selected backend runs it)\n" in out
    assert out.endswith(f"❌ Fix these issues: kiro-cli {reason}\n")
    assert code == 1


@pytest.mark.parametrize("kas_bundle", [False, True])
@_LAUNCH_FAILURES
def test_a_kas_host_never_launches_kiro_cli_whatever_kas_bundle_says(
    host, capsys, kas_bundle: bool, failure: BaseException, reason: str
) -> None:
    """KAS runs Kiro Crew's own engine, so a broken launcher is never asked."""
    _ready(host)
    host.cfg.agent.acp_backend = ACP_BACKEND_KAS
    host.cfg.agent.member_acp_backend = "claude"
    host.cfg.agent.kas_bundle = kas_bundle

    out, code = _run_with_launch_failure(host, capsys, failure)

    assert out == _READY
    assert reason not in out
    assert code is None


def _kiro_roles(host: _Host) -> None:
    host.cfg.agent.acp_backend = ACP_BACKEND_KIRO
    host.cfg.agent.member_acp_backend = ACP_BACKEND_KIRO


@pytest.mark.parametrize("version", ["4.0.0", "2.26.9"], ids=["newer", "older"])
def test_a_kiro_cli_outside_the_tested_range_is_a_warning_row_and_doctor_passes(
    host, capsys, version: str
) -> None:
    _ready(host)
    _kiro_roles(host)
    host.runs[(_KIRO, "--version")] = _done(f"kiro-cli {version}\n")

    out, code = host.run(capsys)

    # The row carries the notice a new chat shows, in the chat's own words.
    notice = kiro_cli_release.kiro_cli_untested_version_notice(version)
    assert notice.startswith(f"kiro-cli {version} is outside the tested range 2.27.0 to 3.x")
    rows = f"  kiro-cli:    ✅ kiro-cli {version}{_TESTED}\n               ⚠  {notice}\n"
    assert out == _READY_KIRO.replace(_KIRO_ROWS, rows)
    assert code is None


def test_a_kiro_cli_inside_the_tested_range_shows_the_range_and_no_warning(host, capsys) -> None:
    _ready(host)
    _kiro_roles(host)
    host.runs[(_KIRO, "--version")] = _done("kiro-cli 3.6.0\n")

    out, code = host.run(capsys)

    assert out == _READY_KIRO.replace("kiro-cli 3.1.0", "kiro-cli 3.6.0")
    assert code is None


def test_a_kiro_cli_version_that_does_not_parse_keeps_the_bare_row(host, capsys) -> None:
    _ready(host)
    _kiro_roles(host)
    host.runs[(_KIRO, "--version")] = _done("kiro-cli (dev build)\n")

    out, code = host.run(capsys)

    assert out == _READY_KIRO.replace(_KIRO_ROWS, "  kiro-cli:    ✅ kiro-cli (dev build)\n")
    assert code is None


def test_a_host_whose_roles_run_no_kas_relay_gets_no_engine_row(host, capsys) -> None:
    _ready(host)
    _kiro_roles(host)

    out, _code = host.run(capsys)

    assert f"  kiro-cli:    ✅ kiro-cli 3.1.0{_TESTED}\n  <<_doctor_kiro_chat_delegate>>\n" in out
    assert "KAS engine" not in out
    # Doctor has no reader of a relay engine kiro-cli unpacked: no route runs it.
    assert not hasattr(kiro_cli_release, "kas_relay_engine_version")


@pytest.mark.parametrize(
    ("backend", "member_backend", "kas_bundle", "fatal"),
    [
        (ACP_BACKEND_KIRO, "claude", False, True),
        ("claude", ACP_BACKEND_KIRO, False, True),
        # The main role on Crew's own engine does not cover a Bot role on Kiro CLI.
        (ACP_BACKEND_KAS, ACP_BACKEND_KIRO, True, True),
        # KAS is not counted: it runs Crew's own engine, whatever kas_bundle says.
        ("claude", ACP_BACKEND_KAS, False, False),
    ],
)
def test_a_missing_kiro_cli_is_an_issue_only_when_a_selected_kiro_cli_role_runs_it(
    host, capsys, backend, member_backend, kas_bundle, fatal
) -> None:
    _ready(host)
    host.kiro = None
    host.cfg.agent.acp_backend = backend
    host.cfg.agent.member_acp_backend = member_backend
    host.cfg.agent.kas_bundle = kas_bundle

    out, code = host.run(capsys)

    if fatal:
        assert "  kiro-cli:    ❌ not found (a selected backend runs it)\n" in out
        assert out.endswith("❌ Fix these issues: kiro-cli not found\n")
        assert code == 1
    else:
        assert (
            "  kiro-cli:    ⏭  not installed; not needed (KAS runs Kiro Crew's own engine bundle)\n"
            in out
        )
        assert code is None


def test_a_start_up_record_of_an_inherited_lib_path_leaves_the_report_unchanged(
    host, capsys
) -> None:
    """A start-up step that ran earlier in the process records the lib path it removed."""
    _ready(host)
    installed = host.tmp / "old" / "kiro_crew" / "_vendor" / "llama_cpp_libs" / "linux_x86_64"
    host.mp.setattr(_llama_lib_path, "_dropped_inherited", str(installed))

    out, code = host.run(capsys)

    assert out == _READY
    assert code is None


_BROKEN = """\
Kiro Crew Doctor 👻

Platform
  edition:     ❌ composition failed: companion missing
Dependencies
  kiro-cli:    ⏭  not installed; not needed (no selected harness runs it)
  <<_doctor_claude_backend>>
  <<_doctor_codex_backend>>
  <<_doctor_agent_auth>>
  git:         ❌ not found (needed for kirocrew update)
  node:        ❌ v18.19.0 < v20.0.0
               Fix: Node.js v18.19.0 is too old: Kiro Crew needs v20.0.0 or newer. Update Node.js: install 24 LTS from https://nodejs.org, or run `nvm install 24` / `mise use -g node@24`.

Project
  source dir:  ❌ stale — points to deleted <TMP>/gone
               Fix: rm <TMP>/datahome/project_dir

Agent
  config:      ❌ not found (run kirocrew setup)
  model pin:   ❌ 'kirocrew': 'claude-4' is not a model kiro-cli serves
                  the registry maps that spelling to 'claude-sonnet-4'

Configuration
  config dir:  ✅ <TMP>/datahome
  provider:    acp
  model:       auto
  approval:    reads
  dashboard:   http://0.0.0.0:9999
  bind:        0.0.0.0 (all interfaces)
  auth:        ✅ token auth required (via !dashboard)
  auth:        ⚠️  Slack not configured — token generation unavailable
  <<_doctor_effective_model>>
  <<_doctor_member_dispatchability>>
  <<_doctor_member_memory_bindings>>
  <<render_doctor_section>>
  <<_doctor_managed_service_policy>>
  <<_doctor_data_home>>
  <<_doctor_data_home_owner>>
  <<_doctor_cron_script_sources>>
  <<_doctor_skill_currency>>
  <<_doctor_deprecated_agent_specs>>
  <<_doctor_path_launcher>>
  <<_doctor_service_launch>>
  <<_doctor_trust_root>>
  <<_doctor_signing_key>>
  <<_doctor_name_grant_platform_scope>>
  <<_doctor_strict_identity>>
  <<_doctor_mcp_gateway_daemon>>
  <<_doctor_mcp_share_refused>>
  <<_doctor_dropped_mcp_servers>>
  <<_doctor_unresolved_mcp_refs>>
  <<_doctor_backend_ability_cards>>
  <<_doctor_selected_backend_projection>>
  <<_doctor_credentials>>
  <<_doctor_agents_janitor>>
  <<_doctor_kas>>
  <<_doctor_pod_session_bus>>
  <<_doctor_sandbox>>
  <<_doctor_live_target_pointer>>
  <<_doctor_masked_credential_aliases>>
  <<_doctor_memory_pressure>>
  <<_doctor_acp_runtimes>>
  <<_doctor_task_ceilings>>
  <<_doctor_runtime_tmpfs>>
  <<_doctor_unowned_scratch>>
  <<_doctor_temp_directories>>
  <<_doctor_cli_installer_residue>>
  <<_doctor_cron_health>>
  <<_doctor_task_store>>
  <<_doctor_overload_resilience>>
  <<_doctor_ledger_backlog>>
  <<doctor_dead_paths>>

MCP Tools

Runtime
  python:      ✅ <TMP>/pkg/.venv/bin/python3 (Python 3.12.1)
  kiro_crew:   ✅ 9.9.9
  deps:        ❌ missing modules (websockets/slack_sdk/aiohttp)
  <<_doctor_import_path>>
  sqlite fts5: ❌ missing (memory/knowledge search will fail)
               Or use a Python whose SQLite was built with FTS5.
  tz data:     ⚠️  out of date (older than IANA tzdb 2026b)
               It still moves America/Vancouver back to UTC-8 on
               2026-11-01, so a job in that zone runs an hour late.
               Fix: install your operating system's updates (on Linux, its
               tzdata package), then restart the gateway.
  <<_doctor_source_checkout>>

Vector Memory (in-process embeddings)
  runtime:     ❌ vendored runtime failed to load
               Missing native libs for linux-x86_64: libllama.so, libggml.so
               This install's vendored llama.cpp is incomplete (packaging
               defect, not an unsupported platform) — reinstall Kiro Crew
               from a current release to restore vector memory.
  faiss:       ⏹ not installed (optional) — episodic recall uses the stdlib fallback; installing faiss-cpu accelerates it
  model:       ❌ custom model unusable — not a GGUF file
  embeddings:  ✅ always-on
  index:       ✅ memory index 'on' (local backend)

Speech-to-Text
  provider:    ✅ local
  engine:      ⚠️  install the voice extra
  model:       ⏹ base.en not downloaded yet (148 MB, fetched on first use)
  ffmpeg:      ⚠️  not found
               Fix: download the audio decoder from the dashboard (Settings → Voice → Speech-to-Text), or install ffmpeg into /usr/local/bin

Slack Integration
  status:      ⏭  not configured (optional)
  setup:       run 'kirocrew setup --slack', or connect any channel
               (Slack, Discord, Telegram, …) from the dashboard
  <<_doctor_discord>>
  <<_doctor_whatsapp>>

Other Channels
  telegram:    ❌ enabled but missing TELEGRAM_BOT_TOKEN and telegram.allowed_chat_ids
               The channel will not start.
               Set TELEGRAM_BOT_TOKEN in Settings > Messaging Channels, or in ~/.kiro/crew/.env
               Set telegram.allowed_chat_ids in Settings > Messaging Channels (saved to config.json)

Loop-stall Crash Dumps
  last dump:   ⚠️  crash-1.dump (fired 2026-11-07T18:28:28Z, 2.0h ago)
  MainThread stuck at:
    File "loop.py", 1
  attribution:
    surface: cron
    job: nightly
    job is currently auto-paused
  dump dir:    <TMP>/dumps
  <<_doctor_session_tree_checkpoint>>

Connectivity
  kiro-cli:    ⏭  skipped (not installed)
  <<_doctor_kiro_chat_delegate>>
  gateway:     ✅ running (token auth enabled)
  running:     ⚠️  8.8.8, on disk 9.9.9 (restart needed)
               Fix: `kirocrew restart` (the gateway still runs the old code)

  💡 Remote access: Run on your LOCAL machine:
     ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:9999:127.0.0.1:9999 -L "[::1]:9999:127.0.0.1:9999" <the host you ssh to>
     (this machine calls itself devbox)
     If ssh says a port is in use, do not open the link. Close your earlier ssh forward, or
     remove its LocalForward line from your ssh config, and run it again.
     No IPv6 on your computer? Leave out the -L that starts with [::1].
     Then run: kirocrew token
  auth check:  ❌ external access allowed without token!

❌ Fix these issues: platform composition failed: companion missing, git, node, stale project_dir, agent config, agent model pin, dashboard auth: remote bind without Slack, _doctor_effective_model issue, render_doctor_section issue, _doctor_credentials issue, _doctor_sandbox issue, _doctor_live_target_pointer issue, doctor_dead_paths issue, python deps, _doctor_import_path issue, sqlite fts5, timezone data out of date, embedding runtime, custom embedding model unusable, _doctor_discord issue, _doctor_whatsapp issue, telegram: missing TELEGRAM_BOT_TOKEN and telegram.allowed_chat_ids, loop-stall dump attributed to cron job 'nightly' ('job-7'), recent loop-stall crash dump (2h ago), gateway restart needed (running version differs from on-disk), dashboard auth: no token required on external interface
"""


@pytest.mark.parametrize("root_name", ["plain", "tmp.d+x(y"])
@pytest.mark.usefixtures("default_data_home")
def test_a_broken_host_reports_every_issue_in_order_and_exits_one(
    root_name, tmp_path, monkeypatch, capsys
) -> None:
    """The second root holds a ``(``, as a ``$TMPDIR`` can, so a remedy line shell-quotes it."""
    root = tmp_path / root_name
    root.mkdir()
    host = _Host(root, monkeypatch)
    host.kiro = None
    # A role that runs Node from PATH, so the old Node below is a fault: the default
    # KAS backend runs its engine bundle's own Node instead.
    host.cfg.agent.acp_backend = "claude"
    host.cfg.agent.member_acp_backend = "claude"
    # A git checkout without git, and a running gateway without its agent spec:
    # both are real faults, so both rows stay red.
    host.managed_by = cli_doctor.MANAGED_BY_GIT
    host.gateway_pid = 4242
    host.which.update(node="/usr/bin/node")
    host.runs[("/usr/bin/node", "-v")] = _done("v18.19.0\n")
    # The frozen report asserts the DEFAULT (nodejs.org / nvm) node remedy. Pin a
    # modern glibc so node_too_old_message does not switch to the old-glibc branch
    # on an AL2 (glibc 2.26) developer host and redden this byte-for-byte report.
    from kiro_crew import constants as _constants

    host.mp.setattr(_constants, "_host_glibc_version", lambda: (2, 35))
    venv_py = host.tmp / "pkg" / ".venv" / "bin" / "python3"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")
    host.runs[(str(venv_py), "--version")] = _done("Python 3.12.1\n")
    host.venv_deps_ok = False
    (host.home / "project_dir").write_text(str(host.tmp / "gone") + "\n", encoding="utf-8")
    host.pins = [("kirocrew", "claude-4", "claude-sonnet-4")]
    host.cfg.dashboard.url = "http://0.0.0.0:9999"
    host.local = False
    host.cfg.stt.enabled = True
    host.cfg.stt.provider = "local"
    host.stt_engine = SimpleNamespace(
        ok=False, detail="install the voice extra", code="stt_extra_missing"
    )
    host.ffmpeg = None
    host.pip_ok = False
    host.fts5 = False
    host.tz_offset = timedelta(hours=-8)
    host.llama = None
    host.vendored = {"linux-x86_64": ["libllama.so", "libggml.so"]}
    host.custom_model = SimpleNamespace(
        error="not a GGUF file", path=host.tmp / "m.gguf", model_id="m", dim=384
    )
    host.source_root = host.tmp / "repo"
    host.readiness = [
        SimpleNamespace(
            channel_type="telegram",
            enabled=True,
            ready=False,
            missing_credentials=("TELEGRAM_BOT_TOKEN",),
            missing_config=("allowed_chat_ids",),
        )
    ]
    host.dump = host.tmp / "dumps" / "crash-1.dump"
    host.dump_age = 7200.0
    host.stalls = 1
    host.attribution = SimpleNamespace(
        is_cron=True, job=SimpleNamespace(job_id="job-7", name="nightly"), host_pause_secs=None
    )
    host.paused = "auto-paused"
    host.urls["http://127.0.0.1:9999/api/status"] = urllib.error.HTTPError(
        "http://127.0.0.1:9999/api/status", 401, "unauthorized", None, None
    )
    host.urls["http://0.0.0.0:9999/api/status"] = _Response(200, b"{}")
    # The gateway still serves the version from before an update.
    host.urls["http://127.0.0.1:9999/api/health"] = _Response(200, b'{"version": "8.8.8"}')
    host.mp.setenv("SSH_CONNECTION", "10.0.0.1 22 10.0.0.2 22")
    host.mp.setitem(sys.modules, "slack_sdk", None)
    host.issue_from = {
        "_doctor_headless_auth",
        "_doctor_effective_model",
        "render_doctor_section",
        "_doctor_credentials",
        "_doctor_sandbox",
        "_doctor_live_target_pointer",
        "doctor_dead_paths",
        "_doctor_import_path",
        "_doctor_discord",
        "_doctor_whatsapp",
    }

    out, code = host.run(capsys, platform_boot_error=PlatformCompositionError("companion missing"))

    assert out == _BROKEN
    assert code == 1
    # No kiro-cli means no service-visibility row, and no agent spec means no MCP probe.
    assert not [
        n for n, _a, _k in host.calls if n in ("_doctor_headless_auth", "_doctor_mcp_tools")
    ]
    args, _ = host.called("_doctor_source_checkout")
    assert args == (host.tmp / "repo",)
    args, _ = host.called("_doctor_discord")
    assert args[2] == 9999


def test_a_fresh_wheel_install_without_git_or_agent_spec_passes(host, capsys) -> None:
    """Right after cli.sh: no git, no gateway run yet. Both are normal, not faults."""
    _ready(host)
    del host.which["git"]
    (host.agents / "kirocrew.json").unlink()

    out, code = host.run(capsys)

    assert "  git:         ⏭  not found (not needed: this install updates without git)\n" in out
    assert "  config:      ⏭  not created yet (kirocrew gateway creates it on start)\n" in out
    assert "❌" not in out
    assert code is None


def test_a_missing_agent_spec_stays_red_when_the_lock_probe_cannot_answer(host, capsys) -> None:
    """No proof that no gateway runs: the missing spec is still reported as a fault."""
    _ready(host)
    (host.agents / "kirocrew.json").unlink()
    host.gateway_pid = "indeterminate"

    out, code = host.run(capsys)

    assert "  config:      ❌ not found (run kirocrew setup)\n" in out
    assert "agent config" in out.splitlines()[-1]
    assert code == 1


_SLACK = """\
Slack Integration
  tokens:      ✅ configured
  owner:       ✅ U123
  workspace:   ❌ not in configured workspace allowlist
               The gateway will refuse to connect.
  <<_doctor_discord>>
"""


def test_slack_and_cloud_transcription_rows(host, capsys) -> None:
    _ready(host)
    host.creds = {
        "SLACK_APP_TOKEN": "xapp-1",
        "SLACK_BOT_TOKEN": "xoxb-1",
        "KIROCREW_OWNER_ID": "U123",
    }
    host.ctx.slack_gate = SimpleNamespace(validate_enterprise=lambda token, extra_ids: False)
    host.cfg.stt.enabled = True
    host.cfg.stt.provider = "transcribe"

    out, code = host.run(capsys)

    assert _SLACK in out
    assert (
        "Speech-to-Text\n"
        "  provider:    ✅ transcribe\n"
        "  ffmpeg:      ✅ available\n"
        "  transcribe:  ⏹ optional cloud STT not installed\n"
        "               Install: PIP-EXTRA voice-aws\n"
        "  boto3:       ⏹ optional AWS SDK not installed\n"
        "               Install: PIP-EXTRA voice-aws\n"
        "\n"
    ) in out
    assert out.endswith("❌ Fix these issues: slack workspace: not in allowlist\n")
    assert code == 1
    args, _ = host.called("_doctor_discord")
    assert args[1] == host.creds


@pytest.mark.parametrize(
    ("boot_error", "asked", "row"),
    [
        (
            None,
            ["0.0.0.0"],
            "  bind:        0.0.0.0 (set by KIROCREW_BIND; --headless binds 127.0.0.1)",
        ),
        (
            PlatformCompositionError("companion missing"),
            [],
            "  bind:        127.0.0.1 (local-only, SSH tunnel for remote)",
        ),
    ],
)
def test_the_bind_row_asks_the_policy_only_after_a_boot_that_composed(
    host, capsys, boot_error, asked, row
) -> None:
    from kiro_crew.dashboard import urls

    seen: list[str] = []
    host.mp.setattr(urls, "bind_permitted", lambda address, **kw: seen.append(address) or not kw)
    host.mp.setenv("KIROCREW_BIND", "0.0.0.0")

    out, _code = host.run(capsys, platform_boot_error=boot_error)

    assert [line for line in out.splitlines() if line.startswith("  bind:")] == [row]
    assert seen == asked


@pytest.mark.parametrize(
    ("backend", "member_backend", "kas_bundle", "required"),
    [
        (ACP_BACKEND_KIRO, "claude", False, True),
        # KAS runs Kiro Crew's own engine, never kiro-cli-chat, whatever a saved
        # agent.kas_bundle says.
        (ACP_BACKEND_KAS, "claude", False, False),
        (ACP_BACKEND_KAS, ACP_BACKEND_KAS, True, False),
        ("claude", "claude", False, False),
        ("claude", ACP_BACKEND_KAS, False, False),
        ("claude", ACP_BACKEND_KAS, True, False),
        # The loader resolves member_acp_backend through the selection gate, so
        # an unservable crewmate pick arrives here as the Kiro CLI floor.
        ("claude", ACP_BACKEND_KIRO, False, True),
        ("claude", ACP_BACKEND_KIRO, True, True),
        (ACP_BACKEND_KIRO, ACP_BACKEND_KAS, False, True),
    ],
)
def test_chat_delegate_row_is_fatal_only_for_a_harness_that_spawns_kiro_cli(
    host, capsys, backend, member_backend, kas_bundle, required
) -> None:
    _ready(host)
    host.cfg.agent.acp_backend = backend
    host.cfg.agent.member_acp_backend = member_backend
    host.cfg.agent.kas_bundle = kas_bundle

    host.run(capsys)

    args, kwargs = host.called("_doctor_kiro_chat_delegate")
    assert args[0] == _KIRO
    assert kwargs == {
        "required": required,
        "kiro_role": ACP_BACKEND_KIRO in (backend, member_backend),
    }


@pytest.mark.parametrize(
    ("backend", "member_backend", "kas_bundle", "required"),
    [
        (ACP_BACKEND_KIRO, "claude", False, True),
        (ACP_BACKEND_KAS, "claude", False, False),
        (ACP_BACKEND_KAS, ACP_BACKEND_KAS, True, False),
        ("claude", "claude", False, False),
        ("claude", ACP_BACKEND_KAS, False, False),
        ("claude", ACP_BACKEND_KIRO, True, True),
    ],
)
def test_kiro_sandbox_row_is_fatal_only_for_a_harness_that_spawns_kiro_cli(
    host, capsys, monkeypatch, backend, member_backend, kas_bundle, required
) -> None:
    """kiro-cli's own sandbox blocks Crew's MCP servers only in a kiro-cli spawn."""
    from kiro_crew.doctor_checks import confinement

    _ready(host)
    host.cfg.agent.acp_backend = backend
    host.cfg.agent.member_acp_backend = member_backend
    host.cfg.agent.kas_bundle = kas_bundle
    seen: list[dict] = []
    monkeypatch.setattr(
        confinement,
        "_doctor_kiro_sandbox_blocks_crew_mcp",
        lambda issues, **kwargs: seen.append(kwargs),
    )

    host.run(capsys)

    assert seen == [{"required": required}]


@pytest.mark.parametrize("unreadable", [True, False], ids=["unreadable", "readable"])
def test_channel_sections_learn_whether_the_credentials_were_readable(
    host, capsys, monkeypatch, unreadable
) -> None:
    """The Configuration section's denied credentials read reaches every channel check."""
    from kiro_crew.doctor_checks import channels, confinement

    _ready(host)
    seen: dict[str, dict] = {}
    for name in ("_doctor_slack", "_doctor_other_channels"):
        monkeypatch.setattr(
            channels, name, lambda *_a, _name=name, **kw: seen.__setitem__(_name, kw)
        )
    if unreadable:

        def _denied(cfg, **_kw):
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(KiroCrewConfig, "load_credentials", _denied)
        monkeypatch.setattr(confinement, "_doctor_vantage_confined", lambda: True)

    host.run(capsys)

    seen["_doctor_discord"] = host.called("_doctor_discord")[1]
    for name in ("_doctor_slack", "_doctor_discord", "_doctor_other_channels"):
        assert seen[name] == {"creds_unreadable": unreadable}, name


_BUNDLE = """\
Kiro Crew Doctor 👻

Collecting diagnostics bundle (secrets are redacted)...

  ✅ bundle: <TMP>/diag.zip
     2 file(s) · 3 secret(s) redacted
     skipped (not found): gateway.log
  ⚠️  Check the zip for chat text and personal details before you share it.

  Open a GitHub issue (then drag the zip in):
  https://example.invalid/issues/new
"""


def _pin_bundle_alignment(monkeypatch) -> None:
    monkeypatch.setattr(services, "_bundle_version_alignment", lambda: "aligned (1.2.3)")


def test_bundle_mode_prints_only_the_bundle(host, capsys, monkeypatch) -> None:
    result = SimpleNamespace(
        zip_path=host.tmp / "diag.zip",
        included=["a", "b"],
        total_redactions=3,
        skipped=["gateway.log"],
        login_residuals={},
    )
    collected: list[dict] = []
    _pin_bundle_alignment(monkeypatch)
    monkeypatch.setattr(
        cli_doctor.diagnostics,
        "collect_bundle",
        lambda **kwargs: collected.append(kwargs) or result,
    )
    monkeypatch.setattr(
        cli_doctor.diagnostics, "terminal_issue_url", lambda r: "https://example.invalid/issues/new"
    )

    out, code = host.run(capsys, bundle=True)

    assert out == _BUNDLE
    assert code is None
    assert host.calls == []
    assert collected == [{"version_alignment": "aligned (1.2.3)", "outside_gateway": True}]


def test_bundle_mode_names_a_chat_log_it_refused(host, capsys, monkeypatch) -> None:
    """A KIRO_CHAT_LOG_FILE the bundle refuses is named with the bundle, not only logged."""
    result = cli_doctor.diagnostics.BundleResult(
        zip_path=host.tmp / "diag.zip", filename="diag.zip"
    )
    _pin_bundle_alignment(monkeypatch)
    monkeypatch.setattr(cli_doctor.diagnostics, "collect_bundle", lambda **_: result)
    monkeypatch.setattr(
        cli_doctor.diagnostics, "terminal_issue_url", lambda r: "https://example.invalid/issues/new"
    )
    # The refusal rule itself is pinned in test_diagnostics; here, what doctor prints.
    monkeypatch.setattr(
        cli_doctor.diagnostics,
        "refused_chat_log_override",
        lambda: host.tmp / ".netrc",
        raising=False,
    )

    out, _ = host.run(capsys, bundle=True)

    assert "     left out: KIRO_CHAT_LOG_FILE (<TMP>/.netrc) is a sensitive path\n" in out


def test_bundle_mode_warns_about_a_login_the_scrub_left(host, capsys, monkeypatch) -> None:
    result = cli_doctor.diagnostics.BundleResult(
        zip_path=host.tmp / "diag.zip", filename="diag.zip", login_residuals={"gateway.log": 1}
    )
    _pin_bundle_alignment(monkeypatch)
    monkeypatch.setattr(cli_doctor.diagnostics, "collect_bundle", lambda **_: result)
    monkeypatch.setattr(
        cli_doctor.diagnostics, "terminal_issue_url", lambda r: "https://example.invalid/issues/new"
    )

    out, _ = host.run(capsys, bundle=True)

    assert (
        "     0 file(s) · 0 secret(s) redacted\n"
        "  ⚠️  1 login occurrence(s) left in 1 file(s) (gateway.log):"
        " search the zip for your login before posting it.\n"
        "  ⚠️  Check the zip for chat text and personal details before you share it.\n"
        "\n  Open a GitHub issue (then drag the zip in):\n"
    ) in out


def test_bundle_mode_prints_the_bundle_when_the_companion_does_not_compose(
    host, capsys, monkeypatch
) -> None:
    result = cli_doctor.diagnostics.BundleResult(
        zip_path=host.tmp / "diag.zip", filename="diag.zip"
    )
    _pin_bundle_alignment(monkeypatch)
    monkeypatch.setattr(cli_doctor.diagnostics, "collect_bundle", lambda **_: result)

    def refuse_context():
        raise PlatformCompositionError("companion did not compose")

    monkeypatch.setattr(cli_doctor.diagnostics, "current_context", refuse_context)

    out, code = host.run(capsys, bundle=True)

    assert "  ✅ bundle: <TMP>/diag.zip\n" in out
    assert out.endswith("\n  Issue link skipped: the platform companion does not compose.\n")
    assert "Open a GitHub issue" not in out
    assert "github.com" not in out
    assert code is None
    assert host.calls == []


@pytest.mark.usefixtures("default_data_home")
def test_bundle_mode_exits_one_when_the_bundle_cannot_be_written(host, capsys, monkeypatch) -> None:
    def refuse(**_):
        raise OSError("disk full")

    _pin_bundle_alignment(monkeypatch)
    monkeypatch.setattr(cli_doctor.diagnostics, "collect_bundle", refuse)

    out, code = host.run(capsys, bundle=True)

    assert out.endswith(
        "  ❌ could not write the diagnostics bundle: disk full\n"
        "     Check that ~/.kiro/crew is writable and has free space.\n"
    )
    assert code == 1


def test_bundle_route_without_node_on_path_reads_the_bundles_node(
    host, capsys, monkeypatch
) -> None:
    """The node row on the KAS bundle route names the engine's own Node, not an install."""
    _ready(host)
    host.kiro = None
    del host.which["node"]
    monkeypatch.setattr(cli_doctor.kas_bundle, "kas_selected_for_a_role", lambda: True)
    monkeypatch.setattr(
        cli_doctor.kas_bundle,
        "installed_bundle",
        lambda: SimpleNamespace(node_version="22.23.3"),
    )
    monkeypatch.setattr(cli_doctor.kas_bundle, "installed_engine_label", lambda: "KAS 0.66.33")

    out, code = host.run(capsys)

    assert (
        "  node:        ⏭  not on PATH; not needed "
        "(KAS runs its engine bundle's own Node 22.23.3)\n"
    ) in out
    assert "Fix: install Node.js" not in out
    assert "node" not in (out.rsplit("Fix these issues:", 1)[1] if code else "")


@pytest.mark.parametrize(("member_backend", "fails"), [(ACP_BACKEND_KAS, False), ("claude", True)])
def test_bundle_route_judges_an_old_node_by_every_selected_role(
    host, capsys, monkeypatch, member_backend, fails
) -> None:
    """An old Node on PATH is only a warning when every selected role runs on the
    bundle; a Bot role on Claude's adapter spawns on that Node, so it still fails."""
    _ready(host)
    host.kiro = None
    host.runs[("/usr/bin/node", "-v")] = _done("v18.19.0\n")
    host.cfg.agent.acp_backend = ACP_BACKEND_KAS
    host.cfg.agent.member_acp_backend = member_backend
    monkeypatch.setattr(cli_doctor.kas_bundle, "kas_selected_for_a_role", lambda: True)
    monkeypatch.setattr(
        cli_doctor.kas_bundle,
        "installed_bundle",
        lambda: SimpleNamespace(node_version="22.23.3"),
    )
    monkeypatch.setattr(cli_doctor.kas_bundle, "installed_engine_label", lambda: "KAS 0.66.33")

    out, code = host.run(capsys)

    listed = out.rsplit("Fix these issues:", 1)[1].split("\n", 1)[0] if code else ""
    if fails:
        assert "  node:        ❌ v18.19.0 < " in out
        assert "node" in [item.strip() for item in listed.split(",")]
    else:
        assert "  node:        ⚠  v18.19.0 on PATH < " in out
        assert "engine bundle's own Node 22.23.3" in out
        assert "node" not in [item.strip() for item in listed.split(",")]
