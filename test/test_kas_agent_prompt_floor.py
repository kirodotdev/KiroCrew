"""A KAS that drops a custom agent's prompt: warn, never refuse.

KAS 0.66.43 (kiro-cli 2.32.0) dropped the prompt of every ``customAgents`` entry,
the crewmate worker's included; KAS 0.66.58 (kiro-cli 2.33.1) applies it. Every
KAS spawn now runs Kiro Crew's own engine, judged by its own release: a spawn
records no kiro-cli notice, and the engine at the pin applies the prompt. A notice a
harness does carry reaches a session that registers a ``customAgents`` batch, and
a new chat shows it in the row the steer floor (``steer_version_issue``) uses. The
chat still runs and the card is unchanged.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.acp import kas_bundle as kas_bundle_install
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness import kas_version_floors
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.kas_version_floors import kas_agent_prompt_issue
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.agent_sdk.backend_cards import card_payload
from kiro_crew.dashboard import chat_runner
from kiro_crew.providers.acp import AcpProvider

KAS_FRAMES = Path(__file__).resolve().parent / "fixtures" / "acp_frames" / "kas"
#: A custom agent bound with customAgents + set_mode on KAS 0.66.43 (kiro-cli 2.32.0).
OLD_CAPTURE = KAS_FRAMES / "saved-spec-live.jsonl"
#: The crewmate worker kit, whose added prompt KAS 0.66.58 (kiro-cli 2.33.1) followed.
NEW_CAPTURE = KAS_FRAMES / "worker-kit-live.jsonl"
AGENTS = [{"id": "kirocrew"}]


#: The kiro-cli the notice names (its update step names this file).
_KIRO_CLI = "/opt/kiro/bin/kiro-cli"


@pytest.fixture(autouse=True)
def _posix_step(_floor_monkeypatch):
    """The notice text here is the POSIX spelling; the Windows one has its own test.

    The fixture paths are literal POSIX or Windows spellings, so they are taken as
    already real: resolving one on the other OS would prefix a drive or the cwd.
    """
    _floor_monkeypatch.setattr(kas_version_floors, "_ON_WINDOWS", False)
    _floor_monkeypatch.setattr(kas_version_floors, "_real_path", lambda path: path)


def _header(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8").splitlines()[0])["_meta"]


def _capture_kiro_cli(path: Path) -> tuple[int, int, int]:
    """The kiro-cli release a capture was taken on, read from its header."""
    meta = _header(path)
    text = meta.get("kiro_cli_version") or re.search(r"kiro-cli (\d+\.\d+\.\d+)", meta["note"])[1]
    return tuple(int(part) for part in text.split("."))  # type: ignore[return-value]


OLD, NEW = _capture_kiro_cli(OLD_CAPTURE), _capture_kiro_cli(NEW_CAPTURE)


def test_the_captures_are_the_measured_engines():
    assert (_header(OLD_CAPTURE)["agent_version"], OLD) == ("0.66.43", (2, 32, 0))
    assert (_header(NEW_CAPTURE)["agent_version"], NEW) == ("0.66.58", (2, 33, 1))


def test_the_old_capture_warns_with_installed_minimum_and_fix():
    issue = kas_agent_prompt_issue(OLD, _KIRO_CLI, {})
    assert f"kiro-cli 2.32.0 at {_KIRO_CLI} is older than 2.33.1" in issue
    # The step updates the copy the notice names, by its full path.
    assert f"{_KIRO_CLI} update" in issue


@pytest.mark.parametrize("version", [NEW, (2, 35, 1), None])
def test_the_new_capture_and_an_unknown_version_are_silent(version):
    assert kas_agent_prompt_issue(version, _KIRO_CLI, {}) == ""


def test_a_path_with_a_space_is_quoted_for_the_shell(tmp_path, monkeypatch):
    folder = tmp_path / "Kiro CLI.app" / "Contents" / "MacOS"
    folder.mkdir(parents=True)
    binary = str(folder / "kiro-cli")
    monkeypatch.setattr(kas_version_floors.shutil, "which", lambda _name: None)
    step = kas_version_floors.kiro_cli_update_step(binary, {}, windows=False)
    assert step.splitlines()[-1] == f"{shlex.quote(binary)} update"
    assert " " in binary and shlex.quote(binary).startswith("'")


def test_on_windows_the_step_runs_from_powershell_and_cmd():
    binary = r"C:\Users\o'k\AppData\Local\Kiro-Cli\kiro-cli.exe"
    step = kas_version_floors.kiro_cli_update_step(binary, {}, windows=True)
    quoted = binary.replace("'", "''")
    assert step.splitlines()[-1] == f"powershell.exe -NoProfile -Command \"& '{quoted}' update\""


@pytest.mark.parametrize(
    ("binary", "command"),
    [
        ("/opt/homebrew/Caskroom/kiro-cli/3.0.0/kiro-cli", "brew upgrade --cask kiro-cli"),
        ("/home/u/.toolbox/tools/kiro-cli/3.0.0/kiro-cli", "toolbox update kiro-cli"),
        (r"C:\Users\u\AppData\Local\Toolbox\bin\kiro-cli.exe", "toolbox update kiro-cli"),
        (
            r"C:\Users\u\AppData\Local\Toolbox\tools\kiro-cli\3.0.0\kiro-cli.exe",
            "toolbox update kiro-cli",
        ),
    ],
)
def test_a_managed_install_is_updated_by_its_manager(binary, command):
    step = kas_version_floors.kiro_cli_update_step(binary, {}, windows=binary.startswith("C:"))
    assert step.splitlines()[-1] == command


def test_a_windows_toolbox_under_a_moved_local_app_data_is_found(monkeypatch):
    """``env._windows_toolbox_root`` names the root when LOCALAPPDATA is not the default."""
    from kiro_crew import env

    monkeypatch.setattr(env, "_windows_toolbox_root", lambda _home, _pin: r"D:\Data\Toolbox")
    binary = r"D:\Data\Toolbox\bin\kiro-cli.exe"
    step = kas_version_floors.kiro_cli_update_step(binary, {}, windows=True)
    assert step.splitlines()[-1] == "toolbox update kiro-cli"


@pytest.mark.parametrize(
    "binary",
    [
        r"C:\Users\u\AppData\Local\Kiro-Cli\kiro-cli.exe",
        r"C:\Program Files\Kiro-Cli\kiro-cli.exe",
    ],
)
def test_a_windows_install_outside_toolbox_updates_itself(binary):
    step = kas_version_floors.kiro_cli_update_step(binary, {}, windows=True)
    assert step.splitlines()[-1] == (f"powershell.exe -NoProfile -Command \"& '{binary}' update\"")


@pytest.mark.parametrize("binary", ["/usr/bin/kiro-cli", "/usr/lib/kiro-cli/bin/kiro-cli"])
def test_a_linux_package_is_updated_by_its_package_manager(binary):
    """A .deb or RPM install is root's and the package's: no self-update, no sudo."""
    step = kas_version_floors.kiro_cli_update_step(binary, {}, windows=False)
    assert step == (
        "To update that copy, upgrade its kiro-cli package (dnf, or a new .deb "
        "with dpkg), then restart Kiro Crew."
    )
    assert "sudo" not in step


def test_a_container_copy_in_usr_local_bin_updates_itself():
    """``/usr/local/bin`` is where the installer and container images put kiro-cli."""
    step = kas_version_floors.kiro_cli_update_step("/usr/local/bin/kiro-cli", {}, windows=False)
    assert step.splitlines()[-1] == "/usr/local/bin/kiro-cli update"


def test_a_posix_toolbox_folder_name_is_not_a_windows_toolbox_on_posix():
    """``AppData/Local/Toolbox`` means Toolbox only on Windows."""
    binary = "/home/u/AppData/Local/Toolbox/kiro-cli"
    step = kas_version_floors.kiro_cli_update_step(binary, {}, windows=False)
    assert step.splitlines()[-1] == f"{binary} update"


def test_an_app_in_the_users_own_applications_is_not_the_casks(tmp_path, monkeypatch):
    """A cask installs into /Applications; a copy in ~/Applications updates itself."""
    binary = "/Users/u/Applications/Kiro CLI.app/Contents/MacOS/kiro-cli"
    brew = tmp_path / "bin" / "brew"
    brew.parent.mkdir()
    brew.write_text("", encoding="utf-8")
    (tmp_path / "Caskroom" / "kiro-cli").mkdir(parents=True)
    monkeypatch.setattr(kas_version_floors.shutil, "which", lambda _name: str(brew))
    step = kas_version_floors.kiro_cli_update_step(binary, {}, windows=False)
    assert step.splitlines()[-1] == f"{shlex.quote(binary)} update"


def test_a_cask_app_in_applications_is_updated_by_homebrew(tmp_path, monkeypatch):
    binary = "/Applications/Kiro CLI.app/Contents/MacOS/kiro-cli"
    brew = tmp_path / "bin" / "brew"
    brew.parent.mkdir()
    brew.write_text("", encoding="utf-8")
    (tmp_path / "Caskroom" / "kiro-cli").mkdir(parents=True)
    monkeypatch.setattr(kas_version_floors.shutil, "which", lambda _name: str(brew))
    step = kas_version_floors.kiro_cli_update_step(binary, {}, windows=False)
    assert step.splitlines()[-1] == "brew upgrade --cask kiro-cli"


def test_the_desktop_apps_own_copy_changes_with_the_app(tmp_path):
    environ = {"KIROCREW_BUNDLED_KIRO_DIR": str(tmp_path)}
    step = kas_version_floors.kiro_cli_update_step(
        str(tmp_path / "kiro-cli"), environ, windows=False
    )
    assert step == "To update that copy, update the Kiro Crew app, then restart it."


def _ctx(tmp_path):
    return SpawnContext(agent="a", work_dir=str(tmp_path), model=None, environ={}, home=tmp_path)


def _bundle(monkeypatch, tmp_path, version="0.66.33"):
    bundle = SimpleNamespace(
        version=version, node_version="22", node_bin=tmp_path / "node", acp_server=tmp_path / "s"
    )
    monkeypatch.setattr(kas_bundle_install, "installed_bundle", lambda: bundle)


@pytest.mark.asyncio
async def test_a_spawn_clears_a_notice_the_harness_carried(monkeypatch, tmp_path):
    """Crew's own engine is not described by kiro-cli's release."""
    harness = kas_harness.KasHarness()
    harness.agent_prompt_notice = kas_agent_prompt_issue(OLD, _KIRO_CLI, {})
    _bundle(monkeypatch, tmp_path)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert harness.agent_prompt_notice == ""


@pytest.mark.asyncio
async def test_a_respawn_onto_an_old_engine_drops_what_an_earlier_spawn_established(
    monkeypatch, tmp_path
):
    """Crew's own engine is judged by its own release, so a respawn onto one below
    the engine floor does not keep what an earlier process established."""
    harness = kas_harness.KasHarness()
    harness.agent_prompt_applied = True
    harness.session_head_sent = True
    _bundle(monkeypatch, tmp_path)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert not harness.agent_prompt_applied
    assert not harness.session_head_sent


@pytest.mark.asyncio
async def test_crews_own_engine_at_the_pin_applies_the_prompt_and_takes_no_head(
    monkeypatch, tmp_path
):
    """The pinned engine is past the release that applies a custom agent's prompt;
    the session head stays off it, the engine it was not measured on."""
    from kiro_crew.acp.kas_pin import KAS_PIN_VERSION

    harness = kas_harness.KasHarness()
    _bundle(monkeypatch, tmp_path, version=KAS_PIN_VERSION)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert harness.agent_prompt_applied
    assert not harness.session_head_sent


@pytest.mark.parametrize(("agents", "warns"), [(AGENTS, True), ([], False), (None, False)])
def test_a_session_carries_it_only_when_it_registered_custom_agents(agents, warns):
    harness = kas_harness.KasHarness()
    harness.agent_prompt_notice = kas_agent_prompt_issue(OLD, _KIRO_CLI, {})
    handle = SimpleNamespace()
    harness.record_session_projection(handle, agents, "kirocrew")
    assert bool(handle.kas_agent_prompt_notice) is warns


def test_the_provider_reads_the_session_record():
    notice = kas_agent_prompt_issue(OLD, _KIRO_CLI, {})
    session = AcpSessionProvider.__new__(AcpSessionProvider)
    session._handle = SimpleNamespace(kas_agent_prompt_notice=notice)
    assert session.kas_agent_prompt_notice == notice
    read = AcpProvider.agent_prompt_upgrade_notice.fget
    assert read(SimpleNamespace(_client=session)) == notice
    assert read(SimpleNamespace(_client=SimpleNamespace())) == ""


def _surface(monkeypatch, **client):
    rows = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args))
    chat_runner._notice_steer_upgrade(object(), object(), SimpleNamespace(**client))
    return rows


def test_a_new_session_below_the_floor_gets_one_notice_row(monkeypatch):
    notice = kas_agent_prompt_issue(OLD, _KIRO_CLI, {})
    rows = _surface(monkeypatch, steer_upgrade_notice="", agent_prompt_upgrade_notice=notice)
    assert len(rows) == 1
    assert rows[0][2] == "notice"
    assert "2.33.1" in rows[0][3] and "kiro-cli update" in rows[0][3]


@pytest.mark.parametrize("notice", ["", None, object()])
def test_no_row_at_or_above_the_floor(monkeypatch, notice):
    assert _surface(monkeypatch, agent_prompt_upgrade_notice=notice) == []


def test_the_card_is_unchanged(monkeypatch):
    before = card_payload("kas")
    monkeypatch.setattr("kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: OLD)
    assert card_payload("kas") == before
    assert all(line["available"] for line in before["capabilities"])
