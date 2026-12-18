"""KAS below kiro-cli 2.33.1 drops a custom agent's prompt: warn, never refuse.

KAS 0.66.43 (kiro-cli 2.32.0) dropped the prompt of every ``customAgents`` entry,
the crewmate worker's included; KAS 0.66.58 (kiro-cli 2.33.1) applies it. The
relay spawn records the notice for the release it launched, a session that
registers a ``customAgents`` batch carries it, and a new chat shows it in the row
the steer floor (``steer_version_issue``) uses. The chat still runs and the card is unchanged.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.acp import client as client_mod
from kiro_crew.acp import kas_bundle as kas_bundle_install
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness import kas_version_floors
from kiro_crew.acp.harness.base import SpawnContext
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
#: A kiro-cli Crew pins ahead of PATH (``kiro_cli.known_kiro_cli_dirs``).
PINNED = "/home/u/.local/bin/kiro-cli"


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


def test_the_old_capture_names_the_binary_and_the_step_that_updates_it():
    issue = kas_harness.kas_agent_prompt_issue(OLD, PINNED, {})
    assert issue == (
        "This kiro-cli does not apply an agent's own prompt: "
        f"kiro-cli 2.32.0 at {PINNED} is older than 2.33.1. "
        "To update that copy, run this, then restart Kiro Crew:\n"
        f"{PINNED} update"
    )


@pytest.mark.parametrize("version", [NEW, (2, 35, 1), None])
def test_the_new_capture_and_an_unknown_version_are_silent(version):
    assert kas_harness.kas_agent_prompt_issue(version, PINNED, {}) == ""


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


def _relay(monkeypatch, tmp_path, version):
    async def _bin(**_kw):
        return str(tmp_path / "kiro-cli")

    async def _no_vault():
        return False

    monkeypatch.setattr(kas_harness, "_bundle_route_selected", lambda: False)
    monkeypatch.setattr(kas_harness, "installed_kiro_cli_version", lambda: version)
    monkeypatch.setattr(kas_harness, "resolved_kiro_cli_version", lambda _bin, **_kw: version)
    monkeypatch.setattr(client_mod, "_resolve_kiro_bin_for_spawn", _bin)
    monkeypatch.setattr(kas_harness, "vault_holds_identity_off_loop", _no_vault)


def _ctx(tmp_path):
    return SpawnContext(agent="a", work_dir=str(tmp_path), model=None, environ={}, home=tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize(("version", "warns"), [(OLD, True), (NEW, False)])
async def test_the_relay_spawn_records_the_notice_for_its_release(
    monkeypatch, tmp_path, version, warns
):
    harness = kas_harness.KasHarness()
    _relay(monkeypatch, tmp_path, version)
    plan = await harness.resolve_spawn(_ctx(tmp_path))
    assert plan.argv
    assert bool(harness.agent_prompt_notice) is warns


@pytest.mark.asyncio
async def test_both_notices_name_the_spawned_binary_and_its_version(monkeypatch, tmp_path):
    """The spawned file is the one both notices describe and the one their step updates."""
    harness = kas_harness.KasHarness()
    _relay(monkeypatch, tmp_path, (2, 23, 1))
    await harness.resolve_spawn(_ctx(tmp_path))
    spawned = tmp_path / "kiro-cli"
    for notice in (harness.agent_prompt_notice, harness.client_origin_notice):
        assert f"kiro-cli 2.23.1 at {spawned} is older than " in notice
        assert notice.splitlines()[-1] == f"{shlex.quote(str(spawned))} update"


@pytest.mark.asyncio
async def test_the_agent_prompt_notice_reads_the_spawned_binary_not_the_pin(monkeypatch, tmp_path):
    """An old kiro-cli spawned while the pin reads newer is still warned about."""
    harness = kas_harness.KasHarness()
    _relay(monkeypatch, tmp_path, OLD)
    monkeypatch.setattr(kas_harness, "installed_kiro_cli_version", lambda: NEW)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert f"kiro-cli 2.32.0 at {tmp_path / 'kiro-cli'} " in harness.agent_prompt_notice
    # The notice and the first-message fallback read the same version.
    assert not harness.agent_prompt_applied
    assert not harness.session_head_sent


@pytest.mark.asyncio
async def test_a_new_spawned_kiro_cli_applies_the_prompt_whatever_the_pin_reads(
    monkeypatch, tmp_path
):
    """An old pin beside a newer spawned kiro-cli: the running one decides."""
    harness = kas_harness.KasHarness()
    _relay(monkeypatch, tmp_path, (3, 11, 1))
    monkeypatch.setattr(kas_harness, "installed_kiro_cli_version", lambda: OLD)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert harness.agent_prompt_notice == ""
    assert harness.agent_prompt_applied
    assert harness.session_head_sent


@pytest.mark.asyncio
@pytest.mark.parametrize(("pin", "applied"), [(NEW, True), (OLD, False), (None, False)])
async def test_an_unknown_spawned_version_is_judged_by_the_pin(monkeypatch, tmp_path, pin, applied):
    """No version read yet for the running kiro-cli (a cold PATH probe): no notice,
    and the pin decides, so a prompt the engine applies is not sent twice."""
    harness = kas_harness.KasHarness()
    _relay(monkeypatch, tmp_path, None)
    monkeypatch.setattr(kas_harness, "installed_kiro_cli_version", lambda: pin)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert harness.agent_prompt_notice == ""
    assert harness.agent_prompt_applied is applied
    assert harness.session_head_sent is applied


def _bundle(monkeypatch, tmp_path, version="0.66.33"):
    bundle = SimpleNamespace(
        version=version, node_version="22", node_bin=tmp_path / "node", acp_server=tmp_path / "s"
    )
    monkeypatch.setattr(kas_harness, "_bundle_route_selected", lambda: True)
    monkeypatch.setattr(kas_bundle_install, "installed_bundle", lambda: bundle)


@pytest.mark.asyncio
async def test_a_bundle_respawn_clears_what_a_relay_spawn_recorded(monkeypatch, tmp_path):
    """Crew's own engine is not described by kiro-cli's release."""
    harness = kas_harness.KasHarness()
    _relay(monkeypatch, tmp_path, OLD)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert harness.agent_prompt_notice
    _bundle(monkeypatch, tmp_path)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert harness.agent_prompt_notice == ""


@pytest.mark.asyncio
async def test_a_respawn_onto_an_old_engine_drops_what_the_relay_established(monkeypatch, tmp_path):
    """Crew's own engine is judged by its own release, so a respawn onto one below
    the engine floor does not keep what a relay release at the floor established."""
    harness = kas_harness.KasHarness()
    _relay(monkeypatch, tmp_path, NEW)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert harness.agent_prompt_applied
    assert harness.session_head_sent
    _bundle(monkeypatch, tmp_path)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert not harness.agent_prompt_applied
    assert not harness.session_head_sent


@pytest.mark.asyncio
async def test_crews_own_engine_at_the_pin_applies_the_prompt_and_takes_no_head(
    monkeypatch, tmp_path
):
    """The pinned engine is past the release that applies a custom agent's prompt;
    the session head stays on the relay, the route it was measured on."""
    from kiro_crew.acp.kas_pin import KAS_PIN_VERSION

    harness = kas_harness.KasHarness()
    _bundle(monkeypatch, tmp_path, version=KAS_PIN_VERSION)
    await harness.resolve_spawn(_ctx(tmp_path))
    assert harness.agent_prompt_applied
    assert not harness.session_head_sent


@pytest.mark.parametrize(("agents", "warns"), [(AGENTS, True), ([], False), (None, False)])
def test_a_session_carries_it_only_when_it_registered_custom_agents(agents, warns):
    harness = kas_harness.KasHarness()
    harness.agent_prompt_notice = kas_harness.kas_agent_prompt_issue(OLD, PINNED, {})
    handle = SimpleNamespace()
    harness.record_session_projection(handle, agents, "kirocrew")
    assert bool(handle.kas_agent_prompt_notice) is warns


def test_the_provider_reads_the_session_record():
    notice = kas_harness.kas_agent_prompt_issue(OLD, PINNED, {})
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
    notice = kas_harness.kas_agent_prompt_issue(OLD, PINNED, {})
    rows = _surface(monkeypatch, steer_upgrade_notice="", agent_prompt_upgrade_notice=notice)
    assert len(rows) == 1
    assert rows[0][2] == "notice"
    assert "2.33.1" in rows[0][3] and rows[0][3].endswith(f"{PINNED} update")


@pytest.mark.parametrize("notice", ["", None, object()])
def test_no_row_at_or_above_the_floor(monkeypatch, notice):
    assert _surface(monkeypatch, agent_prompt_upgrade_notice=notice) == []


def test_the_card_is_unchanged(monkeypatch):
    before = card_payload("kas")
    monkeypatch.setattr(kas_harness, "installed_kiro_cli_version", lambda: OLD)
    assert card_payload("kas") == before
    assert all(line["available"] for line in before["capabilities"])
