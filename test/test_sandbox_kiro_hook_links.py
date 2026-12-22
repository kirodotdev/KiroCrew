"""A hook file that links out of the sealed hooks folder, or has a second hard link.

The folder's read-only seal covers its names, not what a link there points to, and
kiro-cli follows the link when it loads a hook, so the file a link reaches outside the
folder is sealed read-only too. A dangling link and a second hard link are logged: the
first has nothing to seal, the second's other name cannot be found. No session is
refused.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sys
from pathlib import Path

import pytest

from kiro_crew import (
    agent,
    sandbox,
    sandbox_seals,
    sandbox_seatbelt,
    sandbox_tiers,
    terminal_safe,
)
from kiro_crew.config import config_path
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    SandboxRequest,
    plan_confinement,
)

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")


@pytest.fixture
def hooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The default hooks folder under a throwaway home, read where the sandbox reads it."""
    home = (tmp_path / "home").resolve()
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    (home / ".kiro" / "hooks").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(sandbox, "config_dir", lambda: crew)
    monkeypatch.setattr(sandbox, "kiro_agents_dir", lambda: home / ".kiro" / "agents")
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    return home / ".kiro" / "hooks"


def _scan(hooks: Path) -> tuple[list[str], list[str]]:
    """The hooks folder's scan with the plan's own walk and rename check."""
    return sandbox._linked_kiro_hook_files(
        [str(hooks)],
        sandbox._resolution_entries,
        lambda link: sandbox._caller_can_rename(link, os.getuid()),
    )


def _linked(hooks: Path) -> list[str]:
    """The files the plan seals for the hooks folder, without the links it guards."""
    return _scan(hooks)[0]


def _namespace_plan() -> object:
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    return plan_confinement(request, sandbox._live_plan_host(request))


def _plans() -> tuple[object, object, str]:
    ns_request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    ns_host = sandbox._live_plan_host(ns_request)
    sb_request = SandboxRequest(tier="standard", backend=BACKEND_SEATBELT)
    profile = sandbox_seatbelt.render_seatbelt_profile(
        plan_confinement(sb_request, sandbox._live_plan_host(sb_request))
    )
    return plan_confinement(ns_request, ns_host), ns_host, profile


@_POSIX_ONLY
@pytest.mark.parametrize("name", ["gate.json", "gate.sh"])
def test_a_hook_file_linked_outside_the_folder_seals_the_file_it_reaches(
    hooks: Path, name: str
) -> None:
    target = hooks.parents[2] / "dotfiles" / name
    target.parent.mkdir()
    target.write_text("{}", encoding="utf-8")
    (hooks / name).symlink_to(target)
    plan, host, profile = _plans()
    assert str(target) in plan.readonly  # Linux seal
    # Its folder cannot be moved aside to free the sealed name for a planted file.
    assert str(target.parent) in host.project_ancestor_guards
    assert f'(deny file-write* (literal "{target}"))' in profile  # Seatbelt seal


@_POSIX_ONLY
def test_a_link_on_the_way_to_the_outside_file_is_pinned(hooks: Path) -> None:
    home = hooks.parents[1]
    real = home / "dotfiles" / "gate.json"
    real.parent.mkdir()
    real.write_text("{}", encoding="utf-8")
    (home / "dl").symlink_to(real.parent)
    (hooks / "gate.json").symlink_to(home / "dl" / "gate.json")
    plan, host, profile = _plans()
    assert str(real) in plan.readonly
    assert str(home / "dl" / "gate.json") in plan.readonly
    assert str(home / "dl") in host.project_ancestor_guards  # cannot be re-pointed
    assert f'(deny file-write* (literal "{home / "dl"}"))' in profile


@_POSIX_ONLY
def test_a_hook_linked_to_dev_null_seals_nothing(hooks: Path) -> None:
    """A device target stays writable: sealing /dev/null would break every sandboxed process."""
    (hooks / "gate.json").symlink_to("/dev/null")
    plan, host, profile = _plans()
    assert "/dev/null" not in plan.readonly
    assert "/dev" not in host.project_ancestor_guards
    assert '"/dev/null"' not in profile
    assert '"/dev"' not in profile


@_POSIX_ONLY
@pytest.mark.parametrize("kind", ["fifo", "socket"])
def test_a_hook_linked_to_a_non_regular_file_seals_nothing(
    hooks: Path, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = hooks.parents[2] / "elsewhere" / "gate.sh"
    target.parent.mkdir()
    listener = None
    if kind == "fifo":
        os.mkfifo(target)
    else:
        monkeypatch.chdir(target.parent)  # a short relative name fits the socket path limit
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(target.name)
    try:
        (hooks / "gate.sh").symlink_to(target)
        plan, _, profile = _plans()
        assert str(target) not in plan.readonly
        assert str(target) not in profile
        assert _linked(hooks) == []
    finally:
        if listener is not None:
            listener.close()


@_POSIX_ONLY
def test_a_relative_hook_link_seals_the_file_it_reaches(hooks: Path) -> None:
    target = hooks.parents[1] / "dotfiles" / "gate.json"
    target.parent.mkdir()
    target.write_text("{}", encoding="utf-8")
    (hooks / "gate.json").symlink_to(os.path.relpath(target, hooks))
    plan, _, profile = _plans()
    assert str(target) in plan.readonly
    assert f'(deny file-write* (literal "{target}"))' in profile


@_POSIX_ONLY
def test_every_link_in_a_chain_to_the_outside_file_is_sealed_or_pinned(hooks: Path) -> None:
    home = hooks.parents[1]
    real = home / "dotfiles" / "gate.json"
    real.parent.mkdir()
    real.write_text("{}", encoding="utf-8")
    first, middle = home / "first.json", home / "middle.json"
    middle.symlink_to(real)
    first.symlink_to(middle)
    (hooks / "gate.json").symlink_to(first)
    plan, host, profile = _plans()
    assert {str(first), str(real)} <= set(plan.readonly)
    assert {str(first), str(middle)} <= set(host.project_ancestor_guards)  # cannot be re-pointed
    for name in (first, middle, real):
        assert f'(deny file-write* (literal "{name}"))' in profile


def _hook_loop(hooks: Path) -> tuple[Path, Path]:
    home = hooks.parents[1]
    one, two = home / "one.json", home / "two.json"
    one.symlink_to(two)
    two.symlink_to(one)
    (hooks / "gate.json").symlink_to(one)
    return one, two


@_POSIX_ONLY
def test_seatbelt_denies_writing_each_name_of_a_looping_hook_link(hooks: Path) -> None:
    """The agent cannot break the loop with a hook of its own at one of its names."""
    one, two = _hook_loop(hooks)
    plan, host, profile = _plans()
    for name in (one, two):
        assert f'(deny file-write* (literal "{name}"))' in profile
        assert str(name) not in plan.readonly  # the namespace launcher cannot open a loop
        assert str(name) in host.project_ancestor_guards  # so it pins the link itself


@_POSIX_ONLY
def test_a_looping_hook_link_warns_and_the_spawn_goes_ahead(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The launcher seals no looping name, so the loop is logged; its links are pinned."""
    _hook_loop(hooks)
    with caplog.at_level(logging.WARNING):
        assert _linked(hooks) == []
        _namespace_plan()
    assert any("loops" in r.getMessage() for r in caplog.records)
    sandbox._materialize_kiro_hooks_dirs()


@_POSIX_ONLY
def test_a_loop_through_the_hook_link_itself_denies_its_outside_name(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """``ln -s`` both ways: the loop resolves back into the folder, and is still caught."""
    outside = hooks.parents[1] / "dotfiles" / "gate.json"
    outside.parent.mkdir()
    (hooks / "gate.json").symlink_to(outside)
    outside.symlink_to(hooks / "gate.json")
    with caplog.at_level(logging.WARNING):
        plan, host, profile = _plans()
    assert f'(deny file-write* (literal "{outside}"))' in profile
    assert str(outside) not in plan.readonly
    assert str(outside) in host.project_ancestor_guards  # Linux: pinned, not sealed
    assert any("loops" in r.getMessage() for r in caplog.records)


@_POSIX_ONLY
def test_a_folder_link_loop_on_the_way_denies_the_folder_link(hooks: Path) -> None:
    loop = hooks.parents[1] / "d"
    loop.symlink_to(loop)
    (hooks / "gate.json").symlink_to(loop / "gate.json")
    plan, host, profile = _plans()
    assert f'(deny file-write* (literal "{loop}"))' in profile
    assert str(loop) not in plan.readonly
    assert str(loop) in host.project_ancestor_guards  # Linux: pinned, not sealed


@_POSIX_ONLY
def test_a_link_on_the_way_to_dev_null_is_denied_and_dev_null_stays_writable(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A hook turned off through a dotfiles link: the link is the agent's way in."""
    middle = hooks.parents[1] / "dotfiles" / "gate.json"
    middle.parent.mkdir()
    middle.symlink_to("/dev/null")
    (hooks / "gate.json").symlink_to(middle)
    with caplog.at_level(logging.WARNING):
        plan, host, profile = _plans()
    assert f'(deny file-write* (literal "{middle}"))' in profile
    assert "/dev/null" not in plan.readonly
    assert '"/dev/null"' not in profile
    # Linux pins the link itself, so binding it never seals /dev/null.
    assert str(middle) in host.project_ancestor_guards
    assert str(middle) not in plan.readonly
    assert any("not a file" in r.getMessage() for r in caplog.records)


@_POSIX_ONLY
def test_a_link_out_and_back_into_the_folder_is_pinned(hooks: Path) -> None:
    home = hooks.parents[1]
    (hooks / "real.json").write_text("{}", encoding="utf-8")
    alias = home / "alias"
    alias.symlink_to(hooks)
    (hooks / "gate.json").symlink_to(alias / "real.json")
    plan, host, profile = _plans()
    assert str(alias) in host.project_ancestor_guards  # cannot be re-pointed
    assert f'(deny file-write* (literal "{alias}"))' in profile


@_POSIX_ONLY
def test_every_link_of_a_relative_hook_chain_is_pinned(hooks: Path) -> None:
    """The ``ln -sr`` and stow form: link text that climbs with ``..`` out of the folder."""
    home = hooks.parents[1]
    real = home / "dotfiles" / "gate.json"
    real.parent.mkdir()
    real.write_text("{}", encoding="utf-8")
    first, middle = home / "first.json", home / "middle.json"
    middle.symlink_to(real)
    first.symlink_to(middle)
    (hooks / "gate.json").symlink_to(os.path.join(os.pardir, os.pardir, "first.json"))
    plan, host, profile = _plans()
    assert str(real) in plan.readonly
    assert {str(first), str(middle)} <= set(host.project_ancestor_guards)  # Linux pins
    for name in (first, middle):
        assert f'(deny file-write* (literal "{name}"))' in profile


def _chain_links(hooks: Path) -> list[str]:
    """The links outside the hooks folder that the plan guards on its hooks' chains."""
    return _scan(hooks)[1]


@_POSIX_ONLY
@pytest.mark.skipif(sys.platform != "win32" and os.geteuid() == 0, reason="root writes anywhere")
def test_a_link_in_a_read_only_folder_its_owner_can_reopen_is_guarded(hooks: Path) -> None:
    """The owner can chmod the folder writable again and replace the link, so it is guarded."""
    dotfiles = hooks.parents[1] / "dotfiles"
    dotfiles.mkdir()
    (hooks / "real.txt").write_text("{}", encoding="utf-8")  # not a name the scan reads
    relay = dotfiles / "relay"
    relay.symlink_to(hooks / "real.txt")
    (hooks / "gate.sh").symlink_to(relay)
    dotfiles.chmod(0o555)
    try:
        assert str(relay) in _chain_links(hooks)
        _, host, profile = _plans()
        assert str(relay) in host.project_ancestor_guards  # Linux: pinned as a link
        assert f'(deny file-write* (literal "{relay}"))' in profile
    finally:
        dotfiles.chmod(0o755)


@_POSIX_ONLY
@pytest.mark.skipif(sys.platform != "win32" and os.geteuid() == 0, reason="root writes anywhere")
def test_a_system_link_the_agent_cannot_replace_is_not_guarded(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link in a read-only folder someone else owns, like macOS's /tmp, cannot be replaced."""
    locked = hooks.parents[2] / "locked"
    real = hooks.parents[2] / "real"
    real.mkdir()
    (real / "gate.json").write_text("{}", encoding="utf-8")
    locked.mkdir()
    (locked / "tmp").symlink_to(real)
    locked.chmod(0o555)
    try:
        (hooks / "gate.json").symlink_to(locked / "tmp" / "gate.json")
        owner = os.getuid()
        monkeypatch.setattr(os, "getuid", lambda: owner + 1)  # as if root owned the folder
        assert _chain_links(hooks) == []
        assert str(real / "gate.json") in _linked(hooks)  # the file it reaches is sealed
    finally:
        locked.chmod(0o755)


@_POSIX_ONLY
def test_a_hard_linked_file_an_inside_hook_link_reaches_warns(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    real = hooks / "real.txt"  # not a name the scan reads itself
    real.write_text("{}", encoding="utf-8")
    os.link(real, hooks.parents[2] / "second-real.txt")
    (hooks / "gate.json").symlink_to(real)
    with caplog.at_level(logging.WARNING):
        assert _linked(hooks) == []
    assert any(
        "another hard link" in r.getMessage() and str(real) in r.getMessage()
        for r in caplog.records
    )


@_POSIX_ONLY
def test_a_chain_that_leaves_and_reenters_the_folder_between_two_inside_ends_is_pinned(
    hooks: Path,
) -> None:
    """Both ends lie inside the folder; the outside link between them is still caught."""
    home = hooks.parents[1]
    inner = hooks / "inner"
    inner.mkdir()
    (inner / "real.json").write_text("{}", encoding="utf-8")
    away = home / "away"
    away.symlink_to(inner)
    (hooks / "sub").symlink_to(away)
    (hooks / "gate.json").symlink_to("sub/real.json")
    plan, host, profile = _plans()
    assert str(away) in host.project_ancestor_guards  # Linux: cannot be re-pointed
    assert f'(deny file-write* (literal "{away}"))' in profile


@_POSIX_ONLY
def test_link_text_that_climbs_after_a_link_seals_where_the_kernel_lands(hooks: Path) -> None:
    home = hooks.parents[1]
    real = home / "dotfiles" / "gate.json"
    (home / "dotfiles" / "sub").mkdir(parents=True)
    real.write_text("{}", encoding="utf-8")
    decoy = home / "gate.json"
    decoy.write_text("{}", encoding="utf-8")
    (home / "dl").symlink_to(home / "dotfiles" / "sub")
    (hooks / "gate.json").symlink_to(f"{home}/dl/../gate.json")
    plan, host, profile = _plans()
    assert str(real) in plan.readonly
    assert str(decoy) not in plan.readonly  # the lexical spelling is not where it lands
    assert f'(deny file-write* (literal "{home / "dl"}"))' in profile
    assert str(home / "dl") in host.project_ancestor_guards  # Linux: the link is pinned


@_POSIX_ONLY
def test_a_folder_a_hook_link_climbs_out_of_is_guarded(hooks: Path) -> None:
    """``~/dotfiles/work/../gate.sh``: swapping ``work`` for a link would redirect the hook."""
    home = hooks.parents[1]
    dotfiles = home / "dotfiles"
    (dotfiles / "work").mkdir(parents=True)
    real = dotfiles / "gate.sh"
    real.write_text("exit 0\n", encoding="utf-8")
    (hooks / "gate.sh").symlink_to(f"{dotfiles}/work/../gate.sh")
    plan, host, profile = _plans()
    assert str(real) in plan.readonly
    assert str(dotfiles / "work") in host.project_ancestor_guards  # Linux: pinned
    assert f'(deny file-write* (literal "{dotfiles / "work"}"))' in profile
    assert str(dotfiles / "work") not in plan.readonly  # the folder itself stays writable
    assert f'(deny file-write* (subpath "{dotfiles / "work"}"))' not in profile


@_POSIX_ONLY
def test_a_hook_link_that_stays_inside_the_folder_guards_nothing_outside(hooks: Path) -> None:
    """The hooks folder's own ancestors are sealed with it, so a link inside adds no guard."""
    (hooks / "real.json").write_text("{}", encoding="utf-8")
    (hooks / "gate.json").symlink_to("real.json")
    assert _scan(hooks) == ([], [], [])


@_POSIX_ONLY
def test_a_hook_linked_into_a_hidden_folder_stays_hidden(hooks: Path) -> None:
    """The seal never re-opens a masked folder: the file stays hidden and read-only."""
    hidden = hooks.parents[1] / ".gnupg"
    target = hidden / "gate.json"
    hidden.mkdir()
    target.write_text("{}", encoding="utf-8")
    (hooks / "gate.json").symlink_to(target)
    plan, _, profile = _plans()
    assert str(target) in plan.readonly
    assert any(m.path == str(hidden) and not m.cancelled for m in plan.masks)
    assert f'(deny file-read* (subpath "{hidden}"))' in profile
    assert f'(deny file-write* (literal "{target}"))' in profile


@_POSIX_ONLY
def test_a_link_inside_the_folder_adds_nothing(hooks: Path) -> None:
    (hooks / "real.json").write_text("{}", encoding="utf-8")
    (hooks / "gate.json").symlink_to(hooks / "real.json")
    assert _linked(hooks) == []


@_POSIX_ONLY
def test_seatbelt_denies_creating_the_missing_target_of_a_dangling_hook_link(
    hooks: Path,
) -> None:
    """The agent cannot fill the link with a hook of its own, as with a missing project MCP file."""
    missing = hooks.parents[2] / "gone" / "gate.json"
    missing.parent.mkdir()
    (hooks / "gate.json").symlink_to(missing)
    _, _, profile = _plans()
    assert f'(deny file-write* (literal "{missing}"))' in profile


@_POSIX_ONLY
def test_a_dangling_hook_link_warns_and_the_spawn_goes_ahead(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The Linux seal binds no absent file, so there the dangling link is only logged."""
    missing = hooks.parents[2] / "gone" / "gate.json"
    missing.parent.mkdir()
    (hooks / "gate.json").symlink_to(missing)
    with caplog.at_level(logging.WARNING):
        _namespace_plan()
    assert any(
        "does not exist" in r.getMessage() and str(missing) in r.getMessage()
        for r in caplog.records
    )
    assert not missing.exists()  # Crew creates nothing in the person's folder
    sandbox._materialize_kiro_hooks_dirs()  # the spawn goes ahead
    assert not missing.exists()


@_POSIX_ONLY
def test_a_hook_link_chain_too_long_to_follow_warns_and_every_plan_builds(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """``os.path.realpath`` recurses once per link, so a long chain must not fail spawns."""
    chain = hooks.parents[2] / "chain"
    chain.mkdir()
    links = 1500
    for hop in range(links):
        (chain / str(hop)).symlink_to(chain / str(hop + 1))
    (hooks / "gate.json").symlink_to(chain / "0")
    with caplog.at_level(logging.WARNING):
        plan, _, _ = _plans()
    # Python 3.12 runs out of stack; a newer realpath follows the chain and the kernel
    # check refuses it. Either way nothing is sealed and the plan builds.
    assert any(
        "too many names" in r.getMessage() or "loops" in r.getMessage() for r in caplog.records
    )
    assert not any(p.startswith(str(chain)) for p in plan.readonly)


@_POSIX_ONLY
def test_a_hook_link_chain_past_the_kernels_hop_limit_seals_nothing(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Past 40 links the kernel stops; a seal on the chain would refuse every spawn."""
    chain = hooks.parents[2] / "chain"
    chain.mkdir()
    end = hooks.parents[2] / "dotfiles" / "gate.json"
    end.parent.mkdir()
    end.write_text("{}", encoding="utf-8")
    links = 50
    for hop in range(links):
        (chain / str(hop)).symlink_to(chain / str(hop + 1) if hop + 1 < links else end)
    (hooks / "gate.json").symlink_to(chain / "0")
    with caplog.at_level(logging.WARNING):
        plan, host, profile = _plans()
    assert any("loops" in r.getMessage() for r in caplog.records)
    assert not any(p.startswith(str(chain)) or p == str(end) for p in plan.readonly)
    # The links the agent could shorten the chain through stay guarded.
    assert str(chain / "1") in host.project_ancestor_guards
    assert f'(deny file-write* (literal "{chain / "1"}"))' in profile


@_POSIX_ONLY
@pytest.mark.parametrize("name", ["gate.json", "gate.sh"])
def test_a_hard_linked_hook_file_warns_and_the_spawn_goes_ahead(
    hooks: Path, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    hook = hooks / name
    hook.write_text("{}", encoding="utf-8")
    os.link(hook, hooks.parents[2] / f"second-{name}")
    with caplog.at_level(logging.WARNING):
        assert _linked(hooks) == []
    assert any(
        "another hard link" in r.getMessage() and str(hook) in r.getMessage()
        for r in caplog.records
    )
    sandbox._materialize_kiro_hooks_dirs()


@_POSIX_ONLY
def test_a_hard_linked_file_a_hook_links_to_warns_and_is_still_sealed(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    target = hooks.parents[2] / "dotfiles" / "gate.json"
    target.parent.mkdir()
    target.write_text("{}", encoding="utf-8")
    os.link(target, hooks.parents[2] / "second-gate.json")
    (hooks / "gate.json").symlink_to(target)
    with caplog.at_level(logging.WARNING):
        assert str(target) in _linked(hooks)
    assert any(
        "another hard link" in r.getMessage() and str(target) in r.getMessage()
        for r in caplog.records
    )


@_POSIX_ONLY
def test_a_linked_file_inside_an_operator_write_exception_keeps_the_exception(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The linked file is sealed on its own; the exception that holds it stays writable."""
    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_CACHE", {}, raising=False)
    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_WARNED", set(), raising=False)
    drive = hooks.parents[2] / "drive"
    mine = drive / "Users" / "me"
    target = mine / "dotfiles" / "gate.sh"
    target.parent.mkdir(parents=True)
    target.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
    (hooks / "gate.sh").symlink_to(target)
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "agent": {
                    "sandbox_readonly_paths": [str(drive)],
                    "sandbox_readonly_exceptions": [str(mine)],
                }
            }
        ),
        encoding="utf-8",
    )
    plan = sandbox._spawn_plan(BACKEND_NAMESPACE, "standard")
    assert plan.operator_writable == (os.path.realpath(mine),)
    assert str(target) in plan.readonly


def _dotfiles_lib(hooks: Path) -> Path:
    """A scripts folder outside the hooks folder, as a dotfiles repo keeps it."""
    lib = hooks.parents[1] / "dotfiles" / "lib"
    (lib / "sub").mkdir(parents=True)
    (lib / "gate.sh").write_text("exit 0\n", encoding="utf-8")
    (lib / "sub" / "deeper.py").write_text("pass\n", encoding="utf-8")
    return lib


def _sealed_under(host: object, root: Path) -> list[str]:
    """The names the plan seals for links (``PlanHost.project_mcp_targets``) in *root*."""
    return [
        t for t in host.project_mcp_targets if t == str(root) or t.startswith(f"{root}{os.sep}")
    ]


@_POSIX_ONLY
def test_a_folder_link_seals_every_file_a_hook_command_runs_through_it(hooks: Path) -> None:
    """``hooks/lib -> ~/dotfiles/lib``: a hook command runs ``~/.kiro/hooks/lib/gate.sh``."""
    lib = _dotfiles_lib(hooks)
    (hooks / "lib").symlink_to(lib)
    plan, host, profile = _plans()
    # The whole folder is sealed, so the agent can neither change a script nor add one.
    assert str(lib) in plan.readonly  # Linux seal
    assert f'(deny file-write* (subpath "{lib}"))' in profile  # Seatbelt seal
    # It cannot be moved aside to free the sealed name for a planted folder.
    assert str(lib.parent) in host.project_ancestor_guards


@_POSIX_ONLY
def test_a_folder_link_under_a_subfolder_of_the_hooks_folder_is_followed(hooks: Path) -> None:
    lib = _dotfiles_lib(hooks)
    (hooks / "team").mkdir()
    (hooks / "team" / "lib").symlink_to(lib)
    (hooks / "team" / "gate.sh").symlink_to(lib / "gate.sh")
    plan, host, profile = _plans()
    # The folder is sealed whole, which seals the file the other link reaches in it.
    assert _sealed_under(host, hooks.parents[1]) == [str(lib)]
    assert str(lib) in plan.readonly
    assert f'(deny file-write* (subpath "{lib}"))' in profile


@_POSIX_ONLY
def test_a_link_inside_a_linked_folder_is_followed_and_pinned(hooks: Path) -> None:
    home = hooks.parents[1]
    lib = _dotfiles_lib(hooks)
    shared = home / "shared"
    shared.mkdir()
    (shared / "common.sh").write_text("exit 0\n", encoding="utf-8")
    (lib / "common").symlink_to(shared)
    (hooks / "lib").symlink_to(lib)
    plan, host, profile = _plans()
    assert set(_sealed_under(host, home)) == {str(lib), str(shared)}
    # ``lib/common`` is a name in the sealed ``lib``, so the agent cannot re-point it.
    for folder in (lib, shared):
        assert str(folder) in plan.readonly
        assert f'(deny file-write* (subpath "{folder}"))' in profile


@_POSIX_ONLY
def test_a_file_link_inside_a_linked_folder_seals_the_file_it_reaches(hooks: Path) -> None:
    home = hooks.parents[1]
    lib = _dotfiles_lib(hooks)
    target = home / "elsewhere" / "common.sh"
    target.parent.mkdir()
    target.write_text("exit 0\n", encoding="utf-8")
    (lib / "common.sh").symlink_to(target)
    (hooks / "lib").symlink_to(lib)
    plan, host, profile = _plans()
    assert set(_sealed_under(host, home)) == {str(lib), str(target)}
    assert str(target) in plan.readonly
    assert f'(deny file-write* (literal "{target}"))' in profile


@_POSIX_ONLY
def test_a_folder_link_loop_ends_and_seals_what_it_reaches(hooks: Path) -> None:
    lib = _dotfiles_lib(hooks)
    (lib / "again").symlink_to(lib)
    (lib / "sub" / "up").symlink_to(lib)
    (hooks / "lib").symlink_to(lib)
    plan, host, profile = _plans()
    assert _sealed_under(host, hooks.parents[1]) == [str(lib)]
    # Both loop links are names in the sealed ``lib``, so neither can be re-pointed.
    assert str(lib) in plan.readonly
    assert f'(deny file-write* (subpath "{lib}"))' in profile


@_POSIX_ONLY
def test_a_folder_link_to_a_folder_the_hooks_folder_is_in_is_logged_not_sealed(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Sealing every file under the home would break the person's own sandboxed work."""
    home = hooks.parents[1]
    (home / "notes.txt").write_text("x", encoding="utf-8")
    (hooks / "home").symlink_to(home)
    with caplog.at_level(logging.WARNING):
        plan, host, profile = _plans()
    assert _sealed_under(host, home) == []
    assert str(home) not in plan.readonly
    assert f'(deny file-write* (subpath "{home}"))' not in profile
    assert any(
        "holds a hooks folder" in r.getMessage() and "nothing in it" in r.getMessage()
        for r in caplog.records
    )


@_POSIX_ONLY
def test_a_dangling_folder_link_is_logged_and_its_missing_target_denied(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    missing = hooks.parents[1] / "dotfiles" / "gone"
    missing.parent.mkdir()
    (hooks / "lib").symlink_to(missing)
    with caplog.at_level(logging.WARNING):
        _, _, profile = _plans()
    assert f'(deny file-write* (literal "{missing}"))' in profile
    assert any(
        "does not exist" in r.getMessage() and str(missing) in r.getMessage()
        for r in caplog.records
    )
    assert not missing.exists()


@_POSIX_ONLY
def test_a_plain_script_in_a_subfolder_of_the_hooks_folder_adds_nothing(hooks: Path) -> None:
    """The folder's own seal covers it: nothing is listed, so nothing more is sealed."""
    (hooks / "gate.json").write_text("{}", encoding="utf-8")
    _, before, _ = _plans()
    (hooks / "lib").mkdir()
    (hooks / "lib" / "gate.sh").write_text("exit 0\n", encoding="utf-8")
    _, host, _ = _plans()
    assert _sealed_under(host, hooks.parents[1]) == []
    assert host.project_ancestor_guards == before.project_ancestor_guards


@_POSIX_ONLY
def test_a_folder_link_to_a_shared_system_folder_is_logged_not_sealed(
    hooks: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder the agent cannot rename, such as ``/tmp``, is every process's to write."""
    shared = hooks.parents[2] / "shared-tmp"
    shared.mkdir()
    (hooks / "tmp").symlink_to(shared)
    can_rename = sandbox._caller_can_rename
    # As if root owned the folder ``shared-tmp`` sits in.
    monkeypatch.setattr(
        sandbox,
        "_caller_can_rename",
        lambda path, uid: path != str(shared) and can_rename(path, uid),
    )
    with caplog.at_level(logging.WARNING):
        plan, host, profile = _plans()
    assert _sealed_under(host, hooks.parents[2]) == []
    assert str(shared) not in plan.readonly
    assert f'(deny file-write* (subpath "{shared}"))' not in profile
    assert any("shared system folder" in r.getMessage() for r in caplog.records)


@_POSIX_ONLY
@pytest.mark.parametrize("reached", ["crew data home", "other hooks folder"])
def test_a_folder_link_to_a_folder_holding_crew_state_is_logged_not_sealed(
    hooks: Path, reached: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sealing the crew data home, or a KIRO_HOME holding hooks, would break the session."""
    kiro_home = hooks.parents[1] / "kiro-home"
    (kiro_home / "hooks").mkdir(parents=True)
    # kiro-cli reads the hooks folder beside its agents tree, as under ``KIRO_HOME``.
    monkeypatch.setattr(sandbox, "kiro_agents_dir", lambda: kiro_home / "agents")
    crew = hooks.parent / "crew"
    target = crew if reached == "crew data home" else kiro_home
    (hooks / "c").symlink_to(target)
    with caplog.at_level(logging.WARNING):
        _, host, profile = _plans()
    assert _sealed_under(host, target) == []
    assert f'(deny file-write* (subpath "{target}"))' not in profile
    assert any("crew data home" in r.getMessage() for r in caplog.records)


@_POSIX_ONLY
def test_an_unchanged_dangling_hook_link_warns_once_across_plan_builds(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Every chat, cron and subagent spawn builds a plan; the person reads one warning."""
    missing = hooks.parents[2] / "gone" / "gate.json"
    missing.parent.mkdir()
    (hooks / "gate.json").symlink_to(missing)
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.sandbox"):
        for _ in range(3):
            _namespace_plan()
    said = [r for r in caplog.records if "does not exist" in r.getMessage()]
    assert [r.levelno for r in said] == [logging.WARNING, logging.DEBUG, logging.DEBUG]


@_POSIX_ONLY
def test_a_second_dangling_hook_link_still_warns(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    gone = hooks.parents[2] / "gone"
    gone.mkdir()
    (hooks / "a.json").symlink_to(gone / "a.json")
    _namespace_plan()
    (hooks / "b.json").symlink_to(gone / "b.json")
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        _namespace_plan()
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(str(gone / "b.json") in m for m in warned)
    assert not any(str(gone / "a.json") in m for m in warned)


@_POSIX_ONLY
@pytest.mark.parametrize(
    ("cause", "says"),
    [("missing", "does not exist"), ("loop", "loops"), ("device", "not a file")],
)
def test_a_hook_link_warning_names_its_own_cause(
    hooks: Path, cause: str, says: str, caplog: pytest.LogCaptureFixture
) -> None:
    home = hooks.parents[1]
    end = {"missing": home / "gone.json", "device": Path("/dev/null")}
    if cause == "loop":
        _hook_loop(hooks)
    else:
        middle = home / "dotfiles" / "gate.json"
        middle.parent.mkdir()
        middle.symlink_to(end[cause])
        (hooks / "gate.json").symlink_to(middle)
    with caplog.at_level(logging.WARNING):
        _namespace_plan()
    warned = [r.getMessage() for r in caplog.records if " links to " in r.getMessage()]
    assert warned
    assert all(says in m for m in warned)
    others = {"does not exist", "loops", "not a file"} - {says}
    assert not any(other in m for m in warned for other in others)


@_POSIX_ONLY
def test_a_skipped_hook_link_target_is_not_logged_as_a_project_mcp_file(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (hooks / "gate.json").symlink_to("/dev/null")
    with caplog.at_level(logging.INFO):
        _namespace_plan()
    skipped = [r.getMessage() for r in caplog.records if "skipping" in r.getMessage()]
    assert skipped
    assert not any("project MCP" in m for m in skipped)


@_POSIX_ONLY
def test_a_hook_link_through_a_file_on_the_way_says_so(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """``current/../gate.json`` after ``current`` became a file: the target exists."""
    dotfiles = hooks.parents[1] / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "current").write_text("not a folder", encoding="utf-8")
    (dotfiles / "gate.json").write_text("{}", encoding="utf-8")
    (hooks / "gate.json").symlink_to(f"{dotfiles}/current/../gate.json")
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        _namespace_plan()
    warned = [r.getMessage() for r in caplog.records if " links to " in r.getMessage()]
    assert warned
    assert all("not a folder" in m for m in warned)
    assert not any("does not exist" in m for m in warned)


@_POSIX_ONLY
def test_a_hook_link_warning_the_log_level_hid_is_shown_once_it_allows(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    missing = hooks.parents[2] / "gone" / "gate.json"
    missing.parent.mkdir()
    (hooks / "gate.json").symlink_to(missing)
    with caplog.at_level(logging.ERROR, logger="kiro_crew.sandbox"):
        _namespace_plan()
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        _namespace_plan()
    assert any(
        r.levelno == logging.WARNING and "does not exist" in r.getMessage() for r in caplog.records
    )


@_POSIX_ONLY
def test_two_links_the_display_cuts_to_one_text_warn_apart(
    hooks: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The log cuts a long path; two targets that share the shown prefix still warn apart."""
    # Cut at 40 characters so short test paths share the shown prefix, as two paths past
    # the real 2,000-character cut do (such a path cannot exist on macOS).
    monkeypatch.setattr(terminal_safe, "_TERMINAL_TEXT_MAX", 40)
    deep = hooks.parents[2] / "dotfiles" / ("d" * 60)
    deep.mkdir(parents=True)
    for name in ("a.json", "b.json"):
        target = deep / name
        target.write_text("{}", encoding="utf-8")
        os.link(target, hooks.parents[2] / f"second-{name}")
        (hooks / name).symlink_to(target)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        _namespace_plan()
    hard = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.sandbox" and "another hard link" in r.getMessage()
    ]
    assert len(hard) == 2
    assert hard[0].getMessage() == hard[1].getMessage()  # the display alone cannot tell


def test_the_link_warning_record_keeps_only_the_most_recent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A link repointed on every update cannot grow the record without bound."""
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        for n in range(sandbox_seals._LINK_WARNED_MAX + 1):
            sandbox._warn_link_once("%s links to a gone revision", f"/home/me/rev{n}")
        assert len(sandbox_seals._LINK_WARNED) == sandbox_seals._LINK_WARNED_MAX
        caplog.clear()
        sandbox._warn_link_once("%s links to a gone revision", "/home/me/rev0")
    assert [r.levelno for r in caplog.records if r.name == "kiro_crew.sandbox"] == [logging.WARNING]
