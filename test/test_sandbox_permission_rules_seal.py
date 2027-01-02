"""kiro-cli's permission rule files are read-only in the OS sandbox while their fence is on.

``mcp.protect_kiro_permission_rules`` already refused the file tools on them
(``test_kiro_permission_rules_write_fence``); this pins the OS half, so a sandboxed shell
cannot write them either while the switch is on. With the switch off the sandbox is as
it was. The Linux launcher can only seal a name that exists, so an absent rule file is
created first with the empty rule list kiro-cli writes itself.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox, sandbox_seatbelt
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    PlanHost,
    SandboxRequest,
    plan_confinement,
)
from kiro_crew.testing.wait import default_timeout

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

_LEAVES = ("settings/permissions.yaml", "settings/permissions.json", "workspace-roots")


def _pin_fence(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    """Pin ``mcp.protect_kiro_permission_rules`` through the live read the gate makes."""
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.mcp.protect_kiro_permission_rules = on
    monkeypatch.setattr(live, "snapshot", lambda: cfg)


@pytest.fixture
def kiro(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A ``$HOME`` of its own with an empty ``~/.kiro``; returns ``~/.kiro``."""
    home = tmp_path / "home"
    (home / ".kiro").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    return home / ".kiro"


def _rule_paths(kiro_dir: Path) -> list[str]:
    return [str(kiro_dir.joinpath(*leaf.split("/"))) for leaf in _LEAVES]


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_the_rule_files_are_read_only_on_both_launchers_while_the_fence_is_on(
    kiro: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    _pin_fence(monkeypatch, True)
    request = SandboxRequest(tier="standard", backend=backend)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    for path in _rule_paths(kiro):
        assert path in host.kiro_agents_targets
        assert path in plan.readonly
    # Renaming the folders that hold them is refused too.
    assert str(kiro / "settings") in host.readonly_ancestor_guards
    assert str(kiro) in host.readonly_ancestor_guards


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_the_fence_off_leaves_the_sandbox_as_it_was(
    kiro: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    _pin_fence(monkeypatch, False)
    request = SandboxRequest(tier="standard", backend=backend)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    for path in _rule_paths(kiro):
        assert path not in host.kiro_agents_targets
        assert path not in plan.readonly


@_POSIX_ONLY
def test_the_seatbelt_profile_denies_writing_an_absent_rule_file(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pin_fence(monkeypatch, True)
    request = SandboxRequest(tier="standard", backend=BACKEND_SEATBELT)
    profile = sandbox_seatbelt.render_seatbelt_profile(
        plan_confinement(request, sandbox._live_plan_host(request))
    )
    for path in _rule_paths(kiro):
        assert f'(deny file-write* (literal "{path}"))' in profile
    assert f'(deny file-write* (subpath "{kiro / "workspace-roots"}"))' in profile


@_POSIX_ONLY
def test_a_kiro_home_override_seals_its_rule_files_too(
    kiro: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "kiro-elsewhere"
    other.mkdir()
    monkeypatch.setenv("KIRO_HOME", str(other))
    _pin_fence(monkeypatch, True)
    host = sandbox._live_plan_host(SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE))
    for path in (*_rule_paths(kiro), *_rule_paths(other)):
        assert path in host.kiro_agents_targets


@_POSIX_ONLY
def test_a_kiro_home_override_with_dotdot_after_a_link_names_only_where_it_resolves(
    kiro: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.sandbox_permission_rules import (
        fenced_leaves,
        materialize_permission_rules,
        permission_rule_targets,
    )

    # ``<a>/link/..`` resolves to the parent of the link's target; collapsed as text it
    # names ``<a>``, a directory that is not kiro-cli's home.
    target = tmp_path / "kiro-real"
    (target / "inner").mkdir(parents=True)
    lexical = tmp_path / "a"
    lexical.mkdir()
    (lexical / "link").symlink_to(target / "inner")
    monkeypatch.setenv("KIRO_HOME", f"{lexical}/link/..")
    _pin_fence(monkeypatch, True)
    targets = permission_rule_targets(fenced_leaves())
    for path in _rule_paths(target.resolve()):
        assert path in targets
    elsewhere = (str(lexical) + os.sep, str(lexical.resolve()) + os.sep)
    assert not [t for t in targets if t.startswith(elsewhere)]
    materialize_permission_rules(fenced_leaves())
    assert sorted(p.name for p in lexical.iterdir()) == ["link"]


@_POSIX_ONLY
def test_a_relative_kiro_home_is_anchored_to_the_gateways_working_directory(
    kiro: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.sandbox_permission_rules import fenced_leaves, permission_rule_targets

    # A relative target would be resolved again in each chat's workspace.
    cwd = tmp_path / "gateway-cwd"
    (cwd / "rel-kiro" / "workspace-roots").mkdir(parents=True)
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("KIRO_HOME", "rel-kiro")
    _pin_fence(monkeypatch, True)
    targets = permission_rule_targets(fenced_leaves())
    assert targets and all(os.path.isabs(t) for t in targets), targets
    for path in _rule_paths((cwd / "rel-kiro").resolve()):
        assert path in targets


@_POSIX_ONLY
@pytest.mark.parametrize(
    ("leaf", "kind"),
    [
        ("settings/permissions.yaml", "folder"),
        ("settings/permissions.yaml", "device"),
        ("workspace-roots", "file"),
        ("settings/permissions.yaml", "through-file"),
    ],
)
def test_a_rule_name_linked_to_another_kind_is_not_sealed(
    kiro: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    leaf: str,
    kind: str,
) -> None:
    from kiro_crew.sandbox_permission_rules import fenced_leaves, permission_rule_targets

    target = Path(os.devnull) if kind == "device" else tmp_path / "dotfiles"
    if kind == "folder":
        target.mkdir()
    elif kind == "file":
        target.write_text("not a folder\n", encoding="utf-8")
    elif kind == "through-file":
        target = tmp_path / "afile" / "permissions.yaml"
        target.parent.write_text("not a folder\n", encoding="utf-8")
    link = kiro.joinpath(*leaf.split("/"))
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    _pin_fence(monkeypatch, True)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        targets = permission_rule_targets(fenced_leaves())
    for path in (str(link), str(target), str(target.resolve())):
        assert path not in targets, targets
    assert str(link) in caplog.text
    for path in _rule_paths(kiro):
        assert path == str(link) or path in targets


@_POSIX_ONLY
@pytest.mark.parametrize("where", ["below", "at"])
def test_a_workspace_roots_with_a_filesystem_mounted_below_it_is_not_sealed(
    kiro: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    where: str,
) -> None:
    from kiro_crew import sandbox_permission_rules
    from kiro_crew.sandbox_permission_rules import fenced_leaves, permission_rule_targets

    # The Linux launcher's per-folder seal cannot cover a mount the launch inherits locked.
    folder = kiro / "workspace-roots"
    (folder / "bucket").mkdir(parents=True)
    point = os.path.realpath(folder) + ("/bucket" if where == "below" else "")
    escaped = point.replace(" ", "\\040")  # how mountinfo writes a space
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_bytes(
        os.fsencode(f"36 25 0:31 / {escaped} rw,relatime shared:1 - tmpfs tmpfs rw\n")
    )
    monkeypatch.setattr(sandbox_permission_rules, "_MOUNTINFO", str(mountinfo), raising=False)
    _pin_fence(monkeypatch, True)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        targets = permission_rule_targets(fenced_leaves())
    for name in ("permissions.yaml", "permissions.json"):
        assert str(kiro / "settings" / name) in targets, targets
    if where == "at":
        assert str(folder) in targets, targets
        assert "mounted below" not in caplog.text
        return
    for path in (str(folder), os.path.realpath(folder)):
        assert path not in targets, targets
    assert f"not sealing {folder} read-only: a filesystem is mounted below it" in caplog.text


@_POSIX_ONLY
@pytest.mark.parametrize("leaf", _LEAVES)
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_a_dangling_rule_link_through_dotdot_does_not_seal_the_folder_it_spells(
    kiro: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str, leaf: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    real = tmp_path / "kiro-real"
    (real / "settings").mkdir(parents=True)
    kiro.rmdir()
    kiro.symlink_to(real)
    link = real.joinpath(*leaf.split("/"))
    # ``gone`` is missing, so the link reaches nothing; collapsed as text it names
    # ``project``, an existing folder.
    link.symlink_to(f"{tmp_path}/gone/../project")
    _pin_fence(monkeypatch, True)
    request = SandboxRequest(tier="standard", backend=backend)
    host = sandbox._live_plan_host(request)
    assert str(kiro.joinpath(*leaf.split("/"))) in host.kiro_agents_targets
    assert str(project) not in host.kiro_agents_targets
    assert str(project) not in plan_confinement(request, host).readonly
    for other in (o for o in _LEAVES if o != leaf):
        assert str(real.joinpath(*other.split("/"))) in host.kiro_agents_targets
    # Through a regular file instead: what the stored target spells is neither sealed nor
    # guarded, and the link itself stays.
    afile = tmp_path / "afile"
    afile.write_text("not a folder\n", encoding="utf-8")
    link.unlink()
    link.symlink_to(f"{tmp_path}/gone/../afile/x")
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    assert str(kiro.joinpath(*leaf.split("/"))) in host.kiro_agents_targets
    for path in (str(afile / "x"), str(afile)):
        assert path not in host.kiro_agents_targets
        assert path not in plan.readonly
        assert path not in plan.runtime_ancestor_guards
    # A link to a target that does not exist yet keeps it, and so does one that reaches it.
    rules = tmp_path / "gone" / "rules"
    link.unlink()
    link.symlink_to(rules)
    assert str(rules) in sandbox._live_plan_host(request).kiro_agents_targets
    rules.parent.mkdir()
    if leaf == "workspace-roots":
        rules.mkdir()
    else:
        rules.write_text("rules: []\n", encoding="utf-8")
    assert str(rules) in sandbox._live_plan_host(request).kiro_agents_targets


@_POSIX_ONLY
def test_an_absent_rule_file_is_created_empty_so_the_linux_seal_has_a_file(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.sandbox_permission_rules import fenced_leaves, materialize_permission_rules

    _pin_fence(monkeypatch, True)
    materialize_permission_rules(fenced_leaves())
    rules = kiro / "settings" / "permissions.yaml"
    # The same bytes kiro-cli writes before its first saved rule: no rules.
    assert rules.read_bytes() == b"rules: []\n"
    assert rules.stat().st_mode & 0o777 == 0o600
    assert (kiro / "settings").stat().st_mode & 0o777 == 0o700
    assert (kiro / "workspace-roots").is_dir()
    assert (kiro / "workspace-roots").stat().st_mode & 0o777 == 0o700
    assert not (kiro / "settings" / "permissions.json").exists()


@_POSIX_ONLY
@pytest.mark.parametrize("present", ["permissions.yaml", "permissions.json"])
def test_an_existing_rule_file_is_left_alone_and_no_second_one_is_added(
    kiro: Path, monkeypatch: pytest.MonkeyPatch, present: str
) -> None:
    from kiro_crew.sandbox_permission_rules import fenced_leaves, materialize_permission_rules

    settings = kiro / "settings"
    settings.mkdir()
    (settings / present).write_text("the user's own rules\n", encoding="utf-8")
    _pin_fence(monkeypatch, True)
    materialize_permission_rules(fenced_leaves())
    assert sorted(p.name for p in settings.iterdir()) == [present]
    assert (settings / present).read_text(encoding="utf-8") == "the user's own rules\n"


@_POSIX_ONLY
def test_the_fence_off_creates_nothing(kiro: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.sandbox_permission_rules import fenced_leaves, materialize_permission_rules

    _pin_fence(monkeypatch, False)
    materialize_permission_rules(fenced_leaves())
    assert list(kiro.iterdir()) == []


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)
def test_one_linux_launch_creates_and_seals_the_rule_files_from_one_reading_of_the_switch(
    kiro: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_argv
    from kiro_crew.security import paths

    # On at the launch's first reading of the switch, off at any later one.
    reads: list[None] = []

    def flipping() -> list[str]:
        reads.append(None)
        return list(paths._KIRO_PERMISSION_RULE_LEAVES) if len(reads) == 1 else []

    monkeypatch.setattr(paths, "_permission_rule_rows", flipping)
    hosts: list[PlanHost] = []
    live_plan_host = sandbox_argv._live_plan_host

    def recorded(request: SandboxRequest, **kwargs: tuple[str, ...] | None) -> PlanHost:
        hosts.append(live_plan_host(request, **kwargs))
        return hosts[-1]

    monkeypatch.setattr(sandbox_argv, "_live_plan_host", recorded)
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    try:
        sandbox.namespace_argv([sys.executable, "-c", "pass"], "standard")
    finally:
        sandbox.reset_backend()
    # Both halves saw the first reading: the absent names were created, and are sealed.
    assert (kiro / "settings" / "permissions.yaml").read_bytes() == b"rules: []\n"
    assert (kiro / "workspace-roots").is_dir()
    assert len(hosts) == 1
    for path in _rule_paths(kiro):
        assert path in hosts[0].kiro_agents_targets


#: Runs inside the sandbox. Each step reports whether it worked, never raises.
_PROBE = r"""
import json, os, sys

kiro = sys.argv[1]
out = {}

def step(name, fn):
    try:
        fn()
        out[name] = True
    except OSError as exc:
        out[name] = exc.errno

def append(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("x\n")

def create(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("x\n")

step("append_rules", lambda: append(os.path.join(kiro, "settings", "permissions.yaml")))
step("create_workspace_rules",
     lambda: create(os.path.join(kiro, "workspace-roots", "w", "permissions.yaml")))
step("rename_settings", lambda: os.rename(os.path.join(kiro, "settings"),
                                          os.path.join(kiro, "settings-moved")))
print("REPORT " + json.dumps(out), flush=True)
"""


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)
@pytest.mark.skipif(
    not sandbox.userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
@pytest.mark.xdist_group("permission_rules_seal_real_sandbox")
@pytest.mark.parametrize("fence", ["on", "off"])
@pytest.mark.parametrize("existing", [True, False])
def test_a_sandboxed_shell_writes_the_rule_files_only_while_the_fence_is_off(
    kiro: Path, monkeypatch: pytest.MonkeyPatch, fence: str, existing: bool
) -> None:
    rules = kiro / "settings" / "permissions.yaml"
    if existing:
        rules.parent.mkdir()
        rules.write_text("rules: []\n", encoding="utf-8")
    _pin_fence(monkeypatch, fence == "on")
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    try:
        argv = sandbox.namespace_argv([sys.executable, "-c", _PROBE, str(kiro)], "standard")
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        run = subprocess.run(
            argv,
            cwd=str(kiro.parent),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
            check=False,
        )
    finally:
        sandbox.reset_backend()
    lines = [line for line in run.stdout.splitlines() if line.startswith("REPORT ")]
    assert lines, f"exit {run.returncode}\n{run.stdout}\n{run.stderr}"
    report = json.loads(lines[-1][len("REPORT ") :])
    if fence == "off":
        assert report["append_rules"] is True, report
        assert report["create_workspace_rules"] is True, report
        return
    for name in ("append_rules", "create_workspace_rules", "rename_settings"):
        assert report[name] is not True, f"{name} succeeded inside the sandbox: {report}"
    assert rules.read_text(encoding="utf-8") == "rules: []\n"
    assert not (kiro / "workspace-roots" / "w").exists()
    assert not (kiro / "settings-moved").exists()
