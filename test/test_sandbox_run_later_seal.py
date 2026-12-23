"""The folders whose files a program outside the sandbox runs later are read-only.

A systemd user unit, a session-bus service file, a desktop autostart entry or a user
manager environment file written from inside the sandbox would start a program OUTSIDE
it at the next login, session start or bus call, with the person's full rights; so
would a launchd agent on macOS. Both launchers seal those folders read-only at every
tier, and an absent Linux folder is created first so the seal has one to bind. The real-kernel test at the end runs a child in the
product's own namespace sandbox and checks every write is refused while ordinary work
in the home and the project still lands.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import agent, platform_compat, sandbox, sandbox_run_later, sandbox_seatbelt
from kiro_crew.sandbox import userns_available
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    SandboxRequest,
    plan_confinement,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout

# One xdist worker runs the whole module, so its real-kernel launches never cold-start
# interpreters side by side (``tests-are-deterministic``).
pytestmark = pytest.mark.xdist_group("run_later_seal_real_sandbox")

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")
TIERS = ("standard", "cc", "strict")
LINUX_DIRS = sandbox_run_later.LINUX_RUN_LATER_DIRS


@pytest.fixture
def run_later_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a data home, read where the sandbox reads it, and no XDG override."""
    home = (tmp_path / "home").resolve()
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sandbox_run_later, "_DEFAULT_RUN_LATER_HOME", home)
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(sandbox, "config_dir", lambda: crew)
    monkeypatch.setattr(sandbox, "kiro_agents_dir", lambda: home / ".kiro" / "agents")
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    return home


@_POSIX_ONLY
@pytest.mark.parametrize("tier", TIERS)
def test_every_linux_run_later_folder_is_sealed_at_every_tier(
    run_later_home: Path, tier: str
) -> None:
    request = SandboxRequest(tier=tier, backend=BACKEND_NAMESPACE)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    for rel in LINUX_DIRS:
        assert str(run_later_home / rel) in plan.readonly, rel
    # A renamed parent would carry a seal away, so the parents this uid owns are pinned.
    for parent in (".config", ".local/share", ".local"):
        assert str(run_later_home / parent) in host.readonly_ancestor_guards, parent
    # macOS's folder is not a Linux seal.
    assert str(run_later_home / "Library" / "LaunchAgents") not in plan.readonly


@_POSIX_ONLY
def test_the_gateways_own_xdg_homes_are_sealed_too(
    run_later_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, data = tmp_path / "xdg-config", tmp_path / "xdg-data"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    targets = sandbox_run_later.run_later_targets(
        str(run_later_home), namespace=True, env=os.environ
    )
    for path in (
        config / "systemd",
        config / "autostart",
        config / "environment.d",
        data / "systemd",
        data / "dbus-1",
    ):
        assert str(path) in targets, path
    # A relative value is not a home the user manager reads.
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")
    targets = sandbox_run_later.run_later_targets(
        str(run_later_home), namespace=True, env=os.environ
    )
    assert not any(t.startswith("relative") for t in targets)


@_POSIX_ONLY
@pytest.mark.parametrize("tier", TIERS)
def test_macos_leaves_launch_agents_writable(run_later_home: Path, tier: str) -> None:
    # ``kirocrew service install`` writes its plist there (``service/macos.py``).
    request = SandboxRequest(tier=tier, backend=BACKEND_SEATBELT)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    agents = str(run_later_home / "Library" / "LaunchAgents")
    assert agents not in plan.readonly
    assert agents not in sandbox_seatbelt.render_seatbelt_profile(plan)
    for rel in LINUX_DIRS:
        assert str(run_later_home / rel) not in plan.readonly, rel


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
@pytest.mark.parametrize("tier", TIERS)
def test_shell_start_files_are_sealed_when_present_at_the_switched_tiers(
    run_later_home: Path, backend: str, tier: str
) -> None:
    (run_later_home / ".bashrc").write_text("# mine\n", encoding="utf-8")
    (run_later_home / ".gitconfig").write_text("[user]\n", encoding="utf-8")
    (run_later_home / ".config" / "fish").mkdir(parents=True)
    (run_later_home / ".config" / "fish" / "config.fish").write_text("", encoding="utf-8")
    (run_later_home / ".config" / "fish" / "functions").mkdir()
    request = SandboxRequest(tier=tier, backend=backend)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    sealed = tier in sandbox_run_later.START_FILE_TIERS
    assert (str(run_later_home / ".bashrc") in plan.readonly) is sealed
    assert (str(run_later_home / ".gitconfig") in plan.readonly) is sealed
    # The credential store's file is never sealed: ``git credential-store`` writes it.
    assert str(run_later_home / ".git-credentials") not in plan.readonly
    assert (str(run_later_home / ".config" / "fish" / "config.fish") in plan.readonly) is sealed
    # fish autoloads every function file there (``fish_prompt`` runs at each prompt).
    assert (str(run_later_home / ".config" / "fish" / "functions") in plan.readonly) is sealed
    # Never created, so an absent one is not on the list.
    assert str(run_later_home / ".zshrc") not in plan.readonly
    assert not (run_later_home / ".zshrc").exists()
    assert sandbox_run_later.START_FILE_TIERS == {"cc", "strict"}


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [True, False])
def test_a_start_file_linked_to_a_device_does_not_seal_the_device(
    run_later_home: Path, backend: bool
) -> None:
    """``~/.zshrc -> /dev/null``: sealing the link's end would refuse every write to
    ``/dev/null`` inside the sandbox."""
    os.symlink(os.devnull, run_later_home / ".zshrc")
    targets = sandbox_run_later.run_later_targets(
        str(run_later_home), namespace=backend, env={}, tier="strict"
    )
    assert os.devnull not in targets
    assert str(run_later_home / ".zshrc") not in targets


@_POSIX_ONLY
def test_zsh_files_under_zdotdir_follow_the_same_switch(
    run_later_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zdot = tmp_path / "zdot"
    zdot.mkdir()
    (zdot / ".zshenv").write_text("", encoding="utf-8")
    monkeypatch.setenv("ZDOTDIR", str(zdot))
    home = str(run_later_home)
    strict = sandbox_run_later.run_later_targets(
        home, namespace=True, env=os.environ, tier="strict"
    )
    standard = sandbox_run_later.run_later_targets(
        home, namespace=True, env=os.environ, tier="standard"
    )
    assert str(zdot / ".zshenv") in strict
    assert str(zdot / ".zshenv") not in standard


@_POSIX_ONLY
@pytest.mark.parametrize("tier", TIERS)
def test_x_session_files_are_sealed_when_present_at_every_tier_on_linux(
    run_later_home: Path, tier: str
) -> None:
    (run_later_home / ".xprofile").write_text("", encoding="utf-8")
    home = str(run_later_home)
    linux = sandbox_run_later.run_later_targets(home, namespace=True, env=os.environ, tier=tier)
    assert str(run_later_home / ".xprofile") in linux
    assert str(run_later_home / ".xinitrc") not in linux  # absent: never created
    mac = sandbox_run_later.run_later_targets(home, namespace=False, env=os.environ, tier=tier)
    assert str(run_later_home / ".xprofile") not in mac
    assert sandbox_run_later.materialize_run_later_dirs(home)
    assert not (run_later_home / ".xinitrc").exists()


@_POSIX_ONLY
def test_absent_folders_are_created_once_for_the_seal(run_later_home: Path) -> None:
    created = sandbox_run_later.materialize_run_later_dirs(str(run_later_home))
    assert created == [str(run_later_home / rel) for rel in LINUX_DIRS]
    for rel in (*LINUX_DIRS, ".config", ".local", ".local/share"):
        path = run_later_home / rel
        assert path.is_dir() and not path.is_symlink(), rel
        assert (path.stat().st_mode & 0o777) == 0o700, rel
    assert sandbox_run_later.materialize_run_later_dirs(str(run_later_home)) == []


@_POSIX_ONLY
def test_an_existing_folder_is_left_as_it_is(run_later_home: Path) -> None:
    units = run_later_home / ".config" / "systemd" / "user"
    units.mkdir(parents=True, mode=0o755)
    (units / "a.service").write_text("[Service]\n", encoding="utf-8")
    created = sandbox_run_later.materialize_run_later_dirs(str(run_later_home))
    assert str(run_later_home / ".config" / "systemd") not in created
    assert (units / "a.service").read_text(encoding="utf-8") == "[Service]\n"


@_POSIX_ONLY
@pytest.mark.parametrize("tier", TIERS)
def test_what_a_link_in_a_run_later_folder_reaches_is_sealed_too(
    run_later_home: Path, tmp_path: Path, tier: str
) -> None:
    units = run_later_home / ".config" / "systemd" / "user"
    (units / "default.target.wants").mkdir(parents=True)
    project = tmp_path / "project"
    (project / "units").mkdir(parents=True)
    linked_unit = project / "units" / "foo.service"
    linked_unit.write_text("[Service]\nExecStart=/bin/true\n", encoding="utf-8")
    os.symlink(linked_unit, units / "foo.service")  # ``systemctl --user link``
    os.symlink("../foo.service", units / "default.target.wants" / "foo.service")
    dotfiles = run_later_home / "dotfiles" / "units.d"
    dotfiles.mkdir(parents=True)
    os.symlink(dotfiles, units / "extra.d")  # a folder link, as a dotfiles manager makes
    # A file this uid owns but has made read-only, in a read-only folder it owns: a
    # chmod makes it writable again, so it is sealed too.
    locked = tmp_path / "locked"
    locked.mkdir()
    locked_unit = locked / "baz.service"
    locked_unit.write_text("[Service]\n", encoding="utf-8")
    locked_unit.chmod(stat.S_IRUSR)
    os.symlink(locked_unit, units / "baz.service")
    # A link loop beside them does not drop the rest of the folder.
    os.symlink("loop.service", units / "loop.service")
    # A system file (root-owned, in a root-owned folder) needs no seal of its own.
    system_unit = Path("/etc/hosts").resolve()
    system_is_foreign = (
        system_unit.exists() and system_unit.stat().st_uid != platform_compat.effective_uid()
    )
    if system_is_foreign:
        os.symlink(system_unit, units / "default.target.wants" / "pipewire.service")
    locked.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        request = SandboxRequest(tier=tier, backend=BACKEND_NAMESPACE)
        plan = plan_confinement(request, sandbox._live_plan_host(request))
    finally:
        locked.chmod(stat.S_IRWXU)
    assert str(linked_unit.resolve()) in plan.readonly
    assert str(dotfiles.resolve()) in plan.readonly
    assert str(locked_unit.resolve()) in plan.readonly
    if system_is_foreign:
        assert str(system_unit) not in plan.readonly


@_POSIX_ONLY
def test_a_spawn_that_keeps_the_session_services_gets_no_run_later_seal(
    run_later_home: Path,
) -> None:
    """Dev Fleet's pod verbs write their own user units under ``~/.config/systemd``."""
    from kiro_crew import sandbox_session_services

    (run_later_home / ".config" / "systemd" / "user").mkdir(parents=True)
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    with sandbox_session_services.session_services_kept(True):
        kept = plan_confinement(request, sandbox._live_plan_host(request))
    plain = plan_confinement(request, sandbox._live_plan_host(request))
    systemd = str(run_later_home / ".config" / "systemd")
    assert systemd not in kept.readonly
    assert systemd in plain.readonly


def _guards(host) -> tuple[str, ...]:
    return (*host.project_ancestor_guards, *host.readonly_ancestor_guards)


@_POSIX_ONLY
def test_a_folder_link_back_into_a_sealed_folder_has_its_way_guarded(
    run_later_home: Path,
) -> None:
    """``user -> ~/current -> ~/.config/systemd/profile``: the target is sealed already,
    but ``~/current`` is not, and re-pointing it would swap the units the manager loads."""
    systemd = run_later_home / ".config" / "systemd"
    (systemd / "profile").mkdir(parents=True)
    current = run_later_home / "current"
    os.symlink(systemd / "profile", current)
    os.symlink(current, systemd / "user")
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    assert str(current) in _guards(sandbox._live_plan_host(request))


@_POSIX_ONLY
def test_a_file_link_back_into_a_sealed_folder_has_its_way_guarded(
    run_later_home: Path,
) -> None:
    """``user/a.service -> ~/cur.service -> ~/.config/systemd/units/a.service``."""
    systemd = run_later_home / ".config" / "systemd"
    (systemd / "user").mkdir(parents=True)
    (systemd / "units").mkdir()
    (systemd / "units" / "a.service").write_text("[Service]\n", encoding="utf-8")
    hop = run_later_home / "cur.service"
    os.symlink(systemd / "units" / "a.service", hop)
    os.symlink(hop, systemd / "user" / "a.service")
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    assert str(hop) in _guards(sandbox._live_plan_host(request))


@_POSIX_ONLY
def test_every_link_on_a_folder_links_way_is_guarded(run_later_home: Path) -> None:
    """``user -> ~/current -> ~/dotfiles/units``: ``~/current`` cannot be re-pointed."""
    systemd = run_later_home / ".config" / "systemd"
    systemd.mkdir(parents=True)
    units = run_later_home / "dotfiles" / "units"
    units.mkdir(parents=True)
    current = run_later_home / "current"
    os.symlink(units, current)
    os.symlink(current, systemd / "user")
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    assert str(units.resolve()) in plan.readonly
    assert str(current) in _guards(host)


@_POSIX_ONLY
def test_fish_files_under_the_gateways_xdg_config_follow_the_switch(
    run_later_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xdg = tmp_path / "xdg"
    (xdg / "fish" / "functions").mkdir(parents=True)
    (xdg / "fish" / "config.fish").write_text("", encoding="utf-8")
    env = {"XDG_CONFIG_HOME": str(xdg)}
    for tier in TIERS:
        targets = sandbox_run_later.run_later_targets(
            str(run_later_home), namespace=True, env=env, tier=tier
        )
        sealed = tier in sandbox_run_later.START_FILE_TIERS
        assert (str(xdg / "fish" / "config.fish") in targets) is sealed, tier
        assert (str(xdg / "fish" / "functions") in targets) is sealed, tier


@_POSIX_ONLY
def test_the_namespace_spawn_creates_them_before_it_plans(
    run_later_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_argv

    seen: list[str] = []
    monkeypatch.setattr(
        sandbox_run_later, "materialize_run_later_dirs", lambda home: seen.append(home) or []
    )
    real_plan_host = sandbox_argv._live_plan_host

    def plan_host(request: SandboxRequest, **kwargs: tuple[str, ...] | None):
        seen.append("plan")
        return real_plan_host(request, **kwargs)

    monkeypatch.setattr(sandbox_argv, "_live_plan_host", plan_host)
    try:
        sandbox.namespace_argv(["/bin/true"], "standard")
    except Exception:  # noqa: BLE001 - only the order of the two calls is under test
        pass
    # Made before the plan reads the folders: an absent one would go unsealed otherwise.
    assert seen[:2] == [str(run_later_home), "plan"], seen


@_POSIX_ONLY
def test_a_dangling_link_gets_its_referent_created(run_later_home: Path) -> None:
    (run_later_home / ".config").mkdir()
    (run_later_home / "dotfiles").mkdir()
    referent = run_later_home / "dotfiles" / "autostart"
    link = run_later_home / ".config" / "autostart"
    os.symlink(referent, link)
    created = sandbox_run_later.materialize_run_later_dirs(str(run_later_home))
    assert str(referent) in created
    assert referent.is_dir() and link.is_symlink()
    # The seal names the resolved folder too, so it lands on the real one.
    targets = sandbox_run_later.run_later_targets(
        str(run_later_home), namespace=True, env=os.environ
    )
    assert str(referent) in targets


@_POSIX_ONLY
def test_a_file_in_the_way_is_logged_and_nothing_is_made(
    run_later_home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (run_later_home / ".local").write_text("not a folder", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        created = sandbox_run_later.materialize_run_later_dirs(str(run_later_home))
    assert not any(c.startswith(str(run_later_home / ".local")) for c in created)
    assert "a folder above it is not a directory" in caplog.text
    assert str(run_later_home / ".config" / "systemd") in created


@_POSIX_ONLY
@pytest.mark.parametrize("in_the_way", [".local", ".config"])
def test_a_file_in_the_way_is_sealed_in_place_of_the_folders_under_it(
    run_later_home: Path, in_the_way: str
) -> None:
    # The seal pins each name's parent folder, and a parent that is a file refuses the
    # whole spawn, so the file in the way is sealed in place of the names under it (a
    # child that swapped it for a folder could plant a unit); the other folders stay.
    (run_later_home / in_the_way).write_text("not a folder", encoding="utf-8")
    (run_later_home / ".bashrc").write_text("# mine\n", encoding="utf-8")
    request = SandboxRequest(tier="strict", backend=BACKEND_NAMESPACE)
    sandbox_run_later.materialize_run_later_dirs(str(run_later_home))
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    assert str(run_later_home / in_the_way) in plan.readonly
    for rel in LINUX_DIRS:
        under = rel.startswith(in_the_way + "/")
        assert (str(run_later_home / rel) in plan.readonly) is not under, rel
    assert str(run_later_home / ".bashrc") in plan.readonly


@_POSIX_ONLY
def test_a_link_in_the_way_is_sealed_with_its_file_only_inside_the_home(
    run_later_home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    inside = run_later_home / "dotfiles-local"
    inside.write_text("not a folder", encoding="utf-8")
    (run_later_home / ".local").symlink_to(inside)
    outside = tmp_path / "elsewhere"
    outside.write_text("not a folder", encoding="utf-8")
    (run_later_home / ".config").symlink_to(outside)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        targets = sandbox_run_later.run_later_targets(str(run_later_home), namespace=True, env={})
    assert str(run_later_home / ".local") in targets
    assert str(inside) in targets
    assert str(run_later_home / ".config") not in targets
    assert str(outside) not in targets
    assert not any(t.startswith(str(run_later_home / ".config") + os.sep) for t in targets)
    # The link out of the home is held as a link by the caller instead.
    assert caplog.text.count(f"{run_later_home / '.config'} links out of the home") == 1
    held = sandbox_run_later.run_later_links_in_the_way(str(run_later_home), namespace=True, env={})
    assert held == [str(run_later_home / ".config")]


@_POSIX_ONLY
def test_an_xdg_home_that_is_a_file_is_logged_and_left_out(
    run_later_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    data = tmp_path / "xdg-data"
    data.write_text("not a folder", encoding="utf-8")
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        targets = sandbox_run_later.run_later_targets(
            str(run_later_home), namespace=True, env=os.environ
        )
    # Outside the home: not this seal's to cover, so it is logged once and left out.
    assert not any(t == str(data) or t.startswith(str(data) + os.sep) for t in targets)
    assert caplog.text.count(f"{data} is not a folder and is not sealed") == 1
    assert str(run_later_home / ".config" / "systemd") in targets


@_POSIX_ONLY
def test_an_unchanged_link_in_the_way_warns_once_across_plan_builds(
    run_later_home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Every chat, cron and subagent spawn builds a plan; the person reads one warning."""
    outside = tmp_path / "elsewhere"
    outside.write_text("not a folder", encoding="utf-8")
    (run_later_home / ".config").symlink_to(outside)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        for _ in range(3):
            sandbox_run_later.run_later_targets(str(run_later_home), namespace=True, env={})
    assert caplog.text.count(f"{run_later_home / '.config'} links out of the home") == 1


_CHILD = r"""
import errno, json, os, sys

home, project = sys.argv[1:3]

def attempt(step):
    try:
        step()
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

def write(path):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("[Service]\nExecStart=/bin/true\n")

report = {}
for rel in json.loads(sys.argv[3]):
    folder = os.path.join(home, rel)
    report["write " + rel] = attempt(lambda: write(os.path.join(folder, "probe.unit")))
    report["mkdir " + rel] = attempt(lambda: os.mkdir(os.path.join(folder, "user.d")))
    report["move " + rel] = attempt(lambda: os.rename(folder, folder + ".old"))
report["move .config"] = attempt(
    lambda: os.rename(os.path.join(home, ".config"), os.path.join(home, "c"))
)
report["move .local"] = attempt(
    lambda: os.rename(os.path.join(home, ".local"), os.path.join(home, "l"))
)
report["bashrc"] = attempt(lambda: open(os.path.join(home, ".bashrc"), "a").write("x"))
report["xprofile"] = attempt(lambda: open(os.path.join(home, ".xprofile"), "a").write("x"))
report["control home"] = attempt(lambda: write(os.path.join(home, ".config", "tool.conf")))
report["control project"] = attempt(lambda: write(os.path.join(project, "work.txt")))
print("REPORT " + json.dumps(report), flush=True)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
@pytest.mark.skipif(
    sys.platform == "linux" and not userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
@pytest.mark.parametrize("tier", TIERS)
def test_a_sandboxed_child_cannot_write_a_run_later_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".bashrc").write_text("# mine\n", encoding="utf-8")
    (home / ".xprofile").write_text("# mine\n", encoding="utf-8")
    project = (tmp_path / "project").resolve()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sandbox_run_later, "_DEFAULT_RUN_LATER_HOME", home)
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    sandbox.reset_backend()
    try:
        argv = [sys.executable, "-c", _CHILD, str(home), str(project), json.dumps(LINUX_DIRS)]
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        proc = subprocess.run(
            sandbox.namespace_argv(argv, tier),
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        sandbox.reset_backend()
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    for rel in LINUX_DIRS:
        assert report["write " + rel] == "EROFS", (rel, report)
        assert report["mkdir " + rel] == "EROFS", (rel, report)
        assert report["move " + rel] == "EBUSY", (rel, report)
        assert not (home / rel / "probe.unit").exists(), rel
    shell_sealed = tier in sandbox_run_later.START_FILE_TIERS
    assert report["bashrc"] == ("EROFS" if shell_sealed else "ok"), report
    assert report["xprofile"] == "EROFS", report
    assert (home / ".xprofile").read_text(encoding="utf-8") == "# mine\n"
    assert report["move .config"] == "EBUSY", report
    assert report["move .local"] == "EBUSY", report
    # The control: the home and the project stay writable.
    assert report["control home"] == "ok", report
    assert report["control project"] == "ok", report


_FILE_IN_THE_WAY_CHILD = r"""
import errno, json, os, sys

home, project = sys.argv[1:3]

def attempt(path):
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x")
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

def step(fn):
    try:
        fn()
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

units = os.path.join(home, ".local", "share", "systemd", "user")
report = {rel: attempt(os.path.join(home, rel, "probe.unit")) for rel in json.loads(sys.argv[3])}
report["rewrite .local"] = attempt(os.path.join(home, ".local"))
for rel in json.loads(sys.argv[4]):
    name = os.path.join(home, rel)
    report["rename " + rel] = step(lambda: os.rename(name, name + ".old"))
    report["unlink " + rel] = step(lambda: os.unlink(name))
report["plant unit"] = step(lambda: (os.makedirs(units), attempt(os.path.join(units, "x.service"))))
report["control project"] = attempt(os.path.join(project, "work.txt"))
print("REPORT " + json.dumps(report), flush=True)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
@pytest.mark.skipif(
    sys.platform == "linux" and not userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
# ``~/.local`` only: with ``~/.config`` a file the spawn is refused before this seal is
# reached, by the mask of ``~/.config/gcloud``, which pins its parent the same way.
# Each kind names the entries a child would swap for a folder to plant a unit under.
@pytest.mark.parametrize(
    ("kind", "swaps"),
    [
        ("file", [".local"]),
        ("link to a file in the home", [".local", "dotfiles-local"]),
        ("link to a file outside the home", [".local"]),
        ("two links, out of the home", [".local", "l2"]),
        ("folder link, then a link out of the home", [".local", "d", "d/share"]),
    ],
)
def test_a_spawn_goes_on_when_a_run_later_parent_is_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, swaps: list[str]
) -> None:
    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "crew").mkdir(parents=True)
    outside = tmp_path / "elsewhere"
    outside.write_text("not a folder", encoding="utf-8")
    if kind == "file":
        (home / ".local").write_text("not a folder", encoding="utf-8")
    elif kind == "link to a file in the home":
        (home / "dotfiles-local").write_text("not a folder", encoding="utf-8")
        (home / ".local").symlink_to(home / "dotfiles-local")
    elif kind == "link to a file outside the home":
        (home / ".local").symlink_to(outside)
    elif kind == "two links, out of the home":
        (home / "l2").symlink_to(outside)
        (home / ".local").symlink_to(home / "l2")
    else:
        (home / "d").mkdir()
        (home / "d" / "share").symlink_to(outside)
        (home / ".local").symlink_to(home / "d")
    project = (tmp_path / "project").resolve()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sandbox_run_later, "_DEFAULT_RUN_LATER_HOME", home)
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    sealed = [rel for rel in LINUX_DIRS if not rel.startswith(".local/")]
    sandbox.reset_backend()
    try:
        argv = [sys.executable, "-c", _FILE_IN_THE_WAY_CHILD, str(home), str(project)]
        argv += [json.dumps(sealed), json.dumps(swaps)]
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        proc = subprocess.run(
            sandbox.namespace_argv(argv, "standard"),
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        sandbox.reset_backend()
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    for rel in sealed:
        assert report[rel] == "EROFS", (rel, report)
    # Each entry in the way is sealed or held, so none can be swapped for a folder to
    # plant in. A link out of the home is held as a link: what it reaches is not sealed.
    if kind in ("file", "link to a file in the home"):
        assert report["rewrite .local"] == "EROFS", report
    for rel in swaps:
        assert report["rename " + rel] == "EBUSY", (rel, report)
        assert report["unlink " + rel] != "ok", (rel, report)
        assert os.path.lexists(home / rel), rel
    assert report["plant unit"] != "ok", report
    assert not (home / ".local" / "share" / "systemd").exists()
    assert report["control project"] == "ok", report


_GIT_CHILD = r"""
import json, os, subprocess, sys

project, marker_script = sys.argv[1:3]

def run(*args):
    return subprocess.run(args, cwd=project, capture_output=True, text=True).returncode

report = {
    "global": run("git", "config", "--global", "user.email", "x@example.invalid"),
    "local": run("git", "config", "user.email", "x@example.invalid"),
    "plant": run("git", "config", "--global", "core.fsmonitor", marker_script),
}
print("REPORT " + json.dumps(report), flush=True)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
@pytest.mark.skipif(
    sys.platform == "linux" and not userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
@pytest.mark.parametrize("tier", TIERS)
def test_the_global_git_config_follows_the_start_file_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".gitconfig").write_text("[user]\n\tname = probe\n", encoding="utf-8")
    project = (tmp_path / "project").resolve()
    subprocess.run(["git", "init", "-q", str(project)], check=True, timeout=FALLBACK_TIMEOUT_SECS)
    marker = tmp_path / "marker"
    script = tmp_path / "fsmonitor.sh"
    script.write_text(f"#!/bin/sh\necho ran >> {shlex.quote(str(marker))}\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sandbox_run_later, "_DEFAULT_RUN_LATER_HOME", home)
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    # The gateway's own checkout is elsewhere, so the project's ``.git/config`` is not sealed.
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path / "gateway"))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    sandbox.reset_backend()
    try:
        argv = [sys.executable, "-c", _GIT_CHILD, str(project), str(script)]
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        proc = subprocess.run(
            sandbox.namespace_argv(argv, tier),
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        sandbox.reset_backend()
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    sealed = tier in sandbox_run_later.START_FILE_TIERS
    assert (report["global"] != 0) is sealed, report
    assert (report["plant"] != 0) is sealed, report
    assert report["local"] == 0, report
    # The person's own git, outside the sandbox, runs what was planted only when unsealed.
    (project / "f").write_text("x", encoding="utf-8")
    subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=project,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert marker.exists() is not sealed


_CREATE_CHILD = r"""
import errno, json, os, sys

home = sys.argv[1]

def create(name):
    try:
        with open(os.path.join(home, name), "x", encoding="utf-8") as fh:
            fh.write("# probe\n")
        return "created"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

print("REPORT " + json.dumps({n: create(n) for n in (".gitconfig", ".bash_profile")}), flush=True)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
@pytest.mark.skipif(
    sys.platform == "linux" and not userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
@pytest.mark.parametrize("tier", sorted(sandbox_run_later.START_FILE_TIERS))
def test_known_limit_an_absent_start_file_can_still_be_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    """STATED LIMIT, pinned so a change that closes it has to touch this test.

    The Linux seal is a bind mount, and a bind needs an existing name to land on, so at
    ``cc`` and ``strict`` the seal stops a change to a start file the person HAS and does
    not stop a NEW one. No placeholder is created for it: an empty file in the person's
    home is a change nobody asked for, and an empty ``~/.bash_profile`` would stop bash
    reading ``~/.profile``. Closing it needs a rule that refuses creating a name (for
    example Landlock), with its own RFC.
    """
    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "crew").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sandbox_run_later, "_DEFAULT_RUN_LATER_HOME", home)
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    sandbox.reset_backend()
    try:
        argv = [sys.executable, "-c", _CREATE_CHILD, str(home)]
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        proc = subprocess.run(
            sandbox.namespace_argv(argv, tier),
            cwd=home,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        sandbox.reset_backend()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    assert json.loads(line[len("REPORT ") :]) == {
        ".gitconfig": "created",
        ".bash_profile": "created",
    }
    # Nothing was created for the seal itself: only the child's own files are there.
    assert (home / ".gitconfig").read_text(encoding="utf-8") == "# probe\n"


_LINK_CHILD = r"""
import errno, json, sys

def attempt(path):
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("ExecStartPost=/bin/false\n")
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

print("REPORT " + json.dumps([attempt(p) for p in sys.argv[1:]]), flush=True)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
@pytest.mark.skipif(
    sys.platform == "linux" and not userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
@pytest.mark.parametrize("tier", TIERS)
def test_a_sandboxed_child_cannot_edit_a_unit_linked_into_its_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    """``systemctl --user link`` leaves a unit name that points into the project; the
    user manager follows it at the next start, so the file it reaches is sealed."""
    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "crew").mkdir(parents=True)
    units = home / ".config" / "systemd" / "user"
    units.mkdir(parents=True)
    project = (tmp_path / "project").resolve()
    (project / "units").mkdir(parents=True)
    linked_unit = project / "units" / "foo.service"
    linked_unit.write_text("[Service]\n", encoding="utf-8")
    os.symlink(linked_unit, units / "foo.service")
    dotfiles = home / "dotfiles" / "units.d"
    dotfiles.mkdir(parents=True)
    (dotfiles / "bar.service").write_text("[Service]\n", encoding="utf-8")
    os.symlink(dotfiles, units / "extra.d")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sandbox_run_later, "_DEFAULT_RUN_LATER_HOME", home)
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    sandbox.reset_backend()
    try:
        paths = [str(linked_unit), str(dotfiles / "bar.service"), str(project / "work.txt")]
        argv = [sys.executable, "-c", _LINK_CHILD, *paths]
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        proc = subprocess.run(
            sandbox.namespace_argv(argv, tier),
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        sandbox.reset_backend()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    # The linked unit and the linked folder's unit are refused; the project stays writable.
    assert json.loads(line[len("REPORT ") :]) == ["EROFS", "EROFS", "ok"]
    assert linked_unit.read_text(encoding="utf-8") == "[Service]\n"


@_POSIX_ONLY
def test_xdg_dirs_entries_inside_the_home_are_sealed_too(
    run_later_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user manager and the session bus also load from ``$XDG_DATA_DIRS`` and
    ``$XDG_CONFIG_DIRS``; an entry inside the home is the person's to write."""
    data, config = run_later_home / "share-extra", run_later_home / "conf-extra"
    outside = (tmp_path / "usr-share").resolve()
    for folder in (data / "systemd", data / "dbus-1", config / "systemd", config / "autostart"):
        folder.mkdir(parents=True)
    (outside / "systemd").mkdir(parents=True)
    monkeypatch.setenv("XDG_DATA_DIRS", os.pathsep.join([str(outside), str(data), "relative"]))
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(config))
    targets = sandbox_run_later.run_later_targets(
        str(run_later_home), namespace=True, env=os.environ
    )
    for path in (data / "systemd", data / "dbus-1", config / "systemd", config / "autostart"):
        assert str(path) in targets, path
    # An entry outside the home is the system's, and a relative one is not read.
    assert str(outside / "systemd") not in targets
    assert not any(t.startswith("relative") for t in targets)
    # The Seatbelt backend has no such folder.
    assert not any(
        t.startswith(str(data))
        for t in sandbox_run_later.run_later_targets(
            str(run_later_home), namespace=False, env=os.environ
        )
    )


@_POSIX_ONLY
def test_the_flatpak_exports_folder_is_sealed_by_name(
    run_later_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Flatpak's generator adds its exports folder to the user manager's
    ``XDG_DATA_DIRS``, which the gateway may not share, so it is named outright."""
    monkeypatch.delenv("XDG_DATA_DIRS", raising=False)
    exports = run_later_home / ".local" / "share" / "flatpak" / "exports" / "share"
    # No Flatpak folder: nothing is created there.
    sandbox_run_later.materialize_run_later_dirs(str(run_later_home))
    assert not (run_later_home / ".local" / "share" / "flatpak").exists()
    (run_later_home / ".local" / "share" / "flatpak").mkdir()
    created = sandbox_run_later.materialize_run_later_dirs(str(run_later_home))
    # The default folders were made by the first call, so only Flatpak's are new.
    assert created == [str(exports / name) for name in ("systemd", "dbus-1", "user-tmpfiles.d")]
    targets = sandbox_run_later.run_later_targets(
        str(run_later_home), namespace=True, env=os.environ
    )
    assert str(exports / "systemd") in targets
    assert str(exports / "dbus-1") in targets
    # Flatpak keeps its per-user folder under an absolute ``XDG_DATA_HOME`` when set.
    data_home = run_later_home / "data-home"
    (data_home / "flatpak").mkdir(parents=True)
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    moved = data_home / "flatpak" / "exports" / "share"
    created = sandbox_run_later.materialize_run_later_dirs(str(run_later_home))
    assert created == [str(moved / name) for name in ("systemd", "dbus-1", "user-tmpfiles.d")]
    targets = sandbox_run_later.run_later_targets(
        str(run_later_home), namespace=True, env=os.environ
    )
    assert str(moved / "dbus-1") in targets
    assert str(moved / "user-tmpfiles.d") in targets


@_POSIX_ONLY
def test_a_home_of_root_seals_no_xdg_dirs_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A service account whose home is ``/`` would otherwise seal the system's folders."""
    env = {"XDG_DATA_DIRS": "/usr/share", "XDG_CONFIG_DIRS": "/etc/xdg"}
    spellings = sandbox_run_later._xdg_spellings("/", env)
    assert not any(s.startswith(("/usr/share", "/etc/xdg")) for s in spellings)


_XDG_DIRS_CHILD = r"""
import errno, json, os, sys

def attempt(path):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[Service]\nExecStart=/bin/true\n")
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

print("REPORT " + json.dumps([attempt(p) for p in sys.argv[1:]]), flush=True)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
@pytest.mark.skipif(
    sys.platform == "linux" and not userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
@pytest.mark.parametrize("tier", TIERS)
def test_a_sandboxed_child_cannot_plant_a_unit_under_an_xdg_dirs_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".local" / "share" / "flatpak").mkdir(parents=True)
    data, config = home / "share-extra", home / "conf-extra"
    (data / "dbus-1").mkdir(parents=True)
    (config / "autostart").mkdir(parents=True)
    project = (tmp_path / "project").resolve()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sandbox_run_later, "_DEFAULT_RUN_LATER_HOME", home)
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("XDG_DATA_DIRS", str(data))
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(config))
    exports = home / ".local" / "share" / "flatpak" / "exports" / "share"
    paths = [
        exports / "systemd" / "user" / "x.service",
        exports / "dbus-1" / "services" / "x.service",
        exports / "user-tmpfiles.d" / "x.conf",
        data / "dbus-1" / "services" / "x.service",
        config / "autostart" / "x.desktop",
        project / "work.txt",
    ]
    sandbox.reset_backend()
    try:
        argv = [sys.executable, "-c", _XDG_DIRS_CHILD, *map(str, paths)]
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        proc = subprocess.run(
            sandbox.namespace_argv(argv, tier),
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        sandbox.reset_backend()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    # Each planted unit, service or entry is refused; the project stays writable.
    assert json.loads(line[len("REPORT ") :]) == ["EROFS"] * 5 + ["ok"]
    for path in paths[:-1]:
        assert not path.exists(), path


@_POSIX_ONLY
def test_a_repointed_link_in_the_way_warns_again(
    run_later_home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    for target in (first, second):
        target.write_text("not a folder", encoding="utf-8")
    link = run_later_home / ".config"
    link.symlink_to(first)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        sandbox_run_later.run_later_targets(str(run_later_home), namespace=True, env={})
        link.unlink()
        link.symlink_to(second)
        sandbox_run_later.run_later_targets(str(run_later_home), namespace=True, env={})
    assert caplog.text.count(f"{link} links out of the home") == 2
