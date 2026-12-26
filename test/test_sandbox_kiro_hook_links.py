"""Hook links are sealed, and unsealable Linux hard links refuse a spawn.

The folder's read-only seal covers its names, not what a link there points to, and
kiro-cli follows the link when it loads a hook, so the file a link reaches outside the
folder is sealed read-only too. A dangling link is logged because it has nothing to
seal. On Linux a second hard link the sandboxed user could write refuses the spawn;
macOS logs the name.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from kiro_crew import (
    agent,
    flock_compat,
    sandbox,
    sandbox_seals,
    sandbox_seatbelt,
    sandbox_tiers,
    temp_reclaim,
    terminal_safe,
)
from kiro_crew.config import config_path
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    CarveoutProbe,
    PlanHost,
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
    monkeypatch.setattr(temp_reclaim, "_mount_points", lambda: [])
    return home / ".kiro" / "hooks"


def _scan(hooks: Path, uid: int | None = None) -> tuple[list[str], list[str]]:
    """The hooks folder's scan with the plan's own walk and rename check, as *uid*."""
    caller = os.getuid() if uid is None else uid
    return sandbox._linked_kiro_hook_files(
        [str(hooks)],
        sandbox._resolution_entries,
        lambda link: sandbox._caller_can_rename(link, caller),
    )


def _linked(hooks: Path, uid: int | None = None) -> list[str]:
    """The files the plan seals for the hooks folder, without the links it guards."""
    return _scan(hooks, uid)[0]


def _namespace_plan() -> object:
    return sandbox._spawn_plan(BACKEND_NAMESPACE, "standard")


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


def _chain_links(hooks: Path, uid: int | None = None) -> list[str]:
    """The links outside the hooks folder that the plan guards on its hooks' chains."""
    return _scan(hooks, uid)[1]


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
def test_a_system_link_the_agent_cannot_replace_is_not_guarded(hooks: Path) -> None:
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
        other = os.getuid() + 1  # as if root owned the folder
        assert _chain_links(hooks, other) == []
        assert str(real / "gate.json") in _linked(hooks, other)  # the file it reaches is sealed
    finally:
        locked.chmod(0o755)


@_POSIX_ONLY
def test_a_hard_linked_file_an_inside_hook_link_reaches_warns_in_the_scan(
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
def test_a_dangling_agent_spec_keeps_its_missing_final_target(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = hooks.parents[1]
    agents = home / ".kiro" / "agents"
    agents.mkdir()
    target_parent = home / "agent-targets"
    target_parent.mkdir()
    linked_parent = home / "linked-agent-targets"
    linked_parent.symlink_to(target_parent)
    written = linked_parent / "missing.json"
    resolved = target_parent / "missing.json"
    link = agents / "dangling.json"
    link.symlink_to(written)
    monkeypatch.setattr(sandbox, "_resolved_kiro_agents_targets", lambda: [str(agents)])

    resolution_way = sandbox._resolution_entries(str(link))
    assert str(resolved) not in resolution_way
    assert os.path.realpath(written) == str(resolved)

    _plan, host, profile = _plans()

    assert {str(written), str(resolved)} <= set(host.project_mcp_targets)
    for target in (written, resolved):
        assert f'(deny file-write* (literal "{target}"))' in profile


@_POSIX_ONLY
def test_an_agent_spec_through_a_removed_folder_keeps_its_missing_target(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = hooks.parents[1]
    agents = home / ".kiro" / "agents"
    agents.mkdir()
    target_parent = home / "agent-targets"
    target_parent.mkdir()
    written = target_parent / "retired" / "spec.json"
    link = agents / "retired.json"
    link.symlink_to(written)
    monkeypatch.setattr(sandbox, "_resolved_kiro_agents_targets", lambda: [str(agents)])

    _plan, host, profile = _plans()

    assert str(written) in host.project_mcp_targets
    assert f'(deny file-write* (literal "{written}"))' in profile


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
def test_a_41_link_hook_chain_to_a_hard_linked_file_warns_and_does_not_refuse(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The kernel cannot reach the hard-linked end, so the spawn is not refused."""
    chain = hooks.parents[2] / "chain"
    chain.mkdir()
    end = hooks.parents[2] / "dotfiles" / "gate.json"
    end.parent.mkdir()
    end.write_text("{}", encoding="utf-8")
    os.link(end, hooks.parents[2] / "second-gate.json")
    links = 40  # The hook link itself is the forty-first link the kernel follows.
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
def test_a_hook_link_chain_past_the_hop_limit_does_not_seal_a_missing_target(
    hooks: Path,
) -> None:
    chain = hooks.parents[2] / "chain"
    chain.mkdir()
    target = hooks.parents[1] / "x" / "gate.sh"
    target.parent.mkdir()
    links = 40
    for hop in range(links):
        (chain / str(hop)).symlink_to(chain / str(hop + 1) if hop + 1 < links else target)
    (hooks / "gate.sh").symlink_to(chain / "0")

    plan = _namespace_plan()

    assert str(target.parent) not in plan.readonly


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
@pytest.mark.parametrize("name", ["gate.json", "gate.sh"])
def test_a_hard_linked_hook_file_refuses_the_spawn(hooks: Path, name: str) -> None:
    hook = hooks / name
    hook.write_text("{}", encoding="utf-8")
    os.link(hook, hooks.parents[2] / f"second-{name}")

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    message = str(raised.value)
    assert str(hook) in message
    assert "copy it to a new name and move that over it" in message
    assert message.endswith("Refusing the spawn.")


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_an_immutable_hard_linked_hook_file_is_allowed(
    hooks: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = hooks / "gate.json"
    hook.write_text("{}", encoding="utf-8")
    os.link(hook, hooks.parents[2] / "second-gate.json")

    def immutable_flags(
        _fd: int, _request: int, flags: bytearray, _mutate_flag: bool = True
    ) -> int:
        flags[:] = (0x00000010).to_bytes(4, byteorder=sys.byteorder)
        return 0

    monkeypatch.setattr(flock_compat, "ioctl", immutable_flags)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        _namespace_plan()

    assert any(
        "another hard link" in record.getMessage() and str(hook) in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hard_linked_hook_file_whose_flags_cannot_be_read_refuses(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = hooks / "gate.json"
    hook.write_text("{}", encoding="utf-8")
    os.link(hook, hooks.parents[2] / "second-gate.json")

    def unreadable_flags(
        _fd: int, _request: int, _flags: bytearray, _mutate_flag: bool = True
    ) -> int:
        raise OSError(errno.ENOTTY, "inode flags unavailable")

    monkeypatch.setattr(flock_compat, "ioctl", unreadable_flags)

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    assert str(hook) in str(raised.value)


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hook_link_to_a_hard_linked_hook_in_the_same_folder_names_the_target(
    hooks: Path,
) -> None:
    target = hooks / "gate.sh"
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    os.link(target, hooks.parents[2] / "gate-backup.sh")
    (hooks / "active.sh").symlink_to(target)

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    message = str(raised.value)
    assert str(target) in message
    assert "copy it to a new name and move that over it" in message
    assert "Replace the hook link" not in message


def _out_of_descriptors(name: str) -> OSError:
    return OSError(errno.EMFILE, os.strerror(errno.EMFILE), name)


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hook_link_check_that_runs_out_of_descriptors_refuses_the_spawn(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = hooks.parents[2] / "dotfiles" / "gate.json"
    target.parent.mkdir()
    target.write_text("{}", encoding="utf-8")
    os.link(target, hooks.parents[2] / "second-gate.json")
    link = hooks / "gate.json"
    link.symlink_to(target)
    real_open = os.open

    def open_without_descriptors(path, flags, *args, **kwargs):  # type: ignore[no-untyped-def]
        if os.fspath(path) == str(link) and flags & getattr(os, "O_PATH", 0):
            raise _out_of_descriptors(os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_without_descriptors)

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    message = str(raised.value)
    assert str(link) in message
    assert "could not be checked for another hard link" in message


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hooks_folder_that_cannot_be_listed_for_lack_of_descriptors_refuses_the_spawn(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (hooks / "gate.json").write_text("{}", encoding="utf-8")
    real_scandir = os.scandir
    folder = os.path.realpath(hooks)

    def scandir_without_descriptors(path=".", *args, **kwargs):  # type: ignore[no-untyped-def]
        if not isinstance(path, int) and os.fspath(path) == folder:
            raise _out_of_descriptors(folder)
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir_without_descriptors)

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    assert folder in str(raised.value)
    assert "could not be checked for another hard link" in str(raised.value)


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_refusing_scan_of_a_folder_it_cannot_list_for_lack_of_descriptors_refuses(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_scandir = os.scandir
    folder = os.path.realpath(hooks)

    def scandir_without_descriptors(path=".", *args, **kwargs):  # type: ignore[no-untyped-def]
        if not isinstance(path, int) and os.fspath(path) == folder:
            raise _out_of_descriptors(folder)
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir_without_descriptors)

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        sandbox._linked_kiro_hook_files(
            [str(hooks)],
            sandbox._resolution_entries,
            lambda link: sandbox._caller_can_rename(link, os.getuid()),
            refuse_hard_links=True,
        )

    assert folder in str(raised.value)
    assert _scan(hooks) == ([], [], [])


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hook_name_that_cannot_be_read_for_lack_of_descriptors_refuses_the_spawn(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = hooks.parents[2] / "dotfiles" / "gate.json"
    target.parent.mkdir()
    target.write_text("{}", encoding="utf-8")
    link = hooks / "gate.json"
    link.symlink_to(target)
    real_readlink = os.readlink

    def readlink_without_descriptors(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if os.fspath(path) == str(link):
            raise _out_of_descriptors(os.fspath(path))
        return real_readlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", readlink_without_descriptors)

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    assert str(link) in str(raised.value)
    assert "could not be checked for another hard link" in str(raised.value)


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hard_linked_file_a_hook_links_to_refuses_the_spawn(hooks: Path) -> None:
    target = hooks.parents[2] / "dotfiles" / "gate.json"
    target.parent.mkdir()
    target.write_text("{}", encoding="utf-8")
    os.link(target, hooks.parents[2] / "second-gate.json")
    (hooks / "gate.json").symlink_to(target)

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    message = str(raised.value)
    assert str(hooks / "gate.json") in message
    assert str(target) in message
    assert "Replace the hook link" in message
    assert message.endswith("Refusing the spawn.")


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hard_linked_file_nobody_can_read_a_hook_links_to_refuses_the_spawn(
    hooks: Path,
) -> None:
    """A file the agent owns but cannot read is still one it can make writable."""
    target = hooks.parents[2] / "dotfiles" / "gate.json"
    target.parent.mkdir()
    target.write_text("{}", encoding="utf-8")
    os.link(target, hooks.parents[2] / "second-gate.json")
    target.chmod(0o222)
    (hooks / "gate.json").symlink_to(target)

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    assert str(target) in str(raised.value)


def _another_users_hard_linked_target(
    hooks: Path, mode: int, monkeypatch: pytest.MonkeyPatch
) -> Path:
    # A hook link to a two-name file another user owns, as a root-owned system program
    # with two links is: the owner check reads a uid that is not this file's.
    target = hooks.parents[2] / "system" / "perl"
    target.parent.mkdir()
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    target.chmod(mode)
    os.link(target, hooks.parents[2] / "system" / "perl5")
    (hooks / "perl").symlink_to(target)
    monkeypatch.setattr(sandbox_seals.platform_compat, "effective_uid", lambda: os.geteuid() + 1)
    return target


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hard_linked_0775_file_an_unmatched_group_owns_is_allowed(
    hooks: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _another_users_hard_linked_target(hooks, 0o775, monkeypatch)
    monkeypatch.setattr(os, "access", lambda *_args, **_kwargs: False)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        _namespace_plan()

    assert any(
        "another hard link" in record.getMessage() and str(target) in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hard_linked_file_no_name_can_write_is_allowed(
    hooks: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _another_users_hard_linked_target(hooks, 0o755, monkeypatch)
    monkeypatch.setattr(os, "access", lambda *_args, **_kwargs: False)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        _namespace_plan()

    assert any(
        "another hard link" in record.getMessage() and str(target) in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hard_linked_0775_file_in_the_agents_group_refuses(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _another_users_hard_linked_target(hooks, 0o775, monkeypatch)
    monkeypatch.setattr(os, "access", lambda *_args, **_kwargs: True)

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    assert str(target) in str(raised.value)


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_read_only_mount_falls_back_to_group_write_bits(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _another_users_hard_linked_target(hooks, 0o775, monkeypatch)
    monkeypatch.setattr(os, "access", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(os, "fstatvfs", lambda _fd: SimpleNamespace(f_flag=os.ST_RDONLY))

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    assert str(target) in str(raised.value)


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_single_link_hook_keeps_the_same_sealed_targets(hooks: Path) -> None:
    target = hooks.parents[2] / "dotfiles" / "gate.json"
    target.parent.mkdir()
    target.write_text("{}", encoding="utf-8")
    hook = hooks / "gate.json"
    hook.symlink_to(target)

    _, host, _ = _plans()

    assert str(target) in host.project_mcp_targets
    assert os.stat(target).st_nlink == 1


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hard_linked_agent_spec_still_warns(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    agents = hooks.parent / "agents"
    agents.mkdir()
    spec = agents / "mine.json"
    spec.write_text("{}", encoding="utf-8")
    os.link(spec, hooks.parents[2] / "second-mine.json")

    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        _namespace_plan()

    assert any(
        "another hard link" in record.getMessage() and str(spec) in record.getMessage()
        for record in caplog.records
    )


@_POSIX_ONLY
def test_a_hard_linked_hook_file_off_linux_still_warns(
    hooks: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = hooks / "gate.json"
    hook.write_text("{}", encoding="utf-8")
    os.link(hook, hooks.parents[2] / "second-gate.json")
    monkeypatch.setattr(sandbox_seals.platform_compat, "IS_LINUX", False)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        _namespace_plan()

    assert any(
        "another hard link" in record.getMessage() and str(hook) in record.getMessage()
        for record in caplog.records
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


def _broken_link(hooks: Path, shape: str) -> tuple[Path, Path]:
    """A hook link that cannot load: the name that is not there, and the folder holding it."""
    dotfiles = hooks.parents[1] / "dotfiles"
    dotfiles.mkdir()
    if shape == "missing-folder":  # the link names a folder that is not there before ``..``
        (dotfiles / "gate.sh").write_text("exit 0\n", encoding="utf-8")
        (hooks / "gate.sh").symlink_to(f"{dotfiles}/missing/../gate.sh")
        return dotfiles / "missing", dotfiles
    (hooks / "gate.json").symlink_to(dotfiles / "gone.json")  # the file it reaches is gone
    return dotfiles / "gone.json", dotfiles


@_POSIX_ONLY
@pytest.mark.parametrize("seatbelt", [False, True])
def test_broken_hook_link_seals_resolve_no_kept_folders_without_a_linux_decision(
    hooks: Path, seatbelt: bool
) -> None:
    """No broken name, and Seatbelt's name deny, need no work or tool folder lookup."""
    work = hooks.parents[2] / "workspace"
    work.mkdir()
    missing = hooks.parents[2] / "dotfiles" / "gone.json"
    missing.parent.mkdir()
    read: list[str] = []

    class RecordedWorkFolder:
        """The work folder, recording each read of its path. The work and tool folders
        are resolved together, so no read means neither was looked up. Nothing is
        patched, so no other code sees the recording."""

        def __fspath__(self) -> str:
            read.append(str(work))
            return str(work)

    names = [str(missing)] if seatbelt else []
    sealable = None if seatbelt else lambda _folder: True

    assert sandbox_seals._broken_hook_link_seals(
        names,
        [],
        sealable,
        work_folders=(cast(str, RecordedWorkFolder()),),
    ) == ([], names)
    assert read == []


@_POSIX_ONLY
@pytest.mark.parametrize("shape", ["missing-folder", "missing-file"])
def test_a_broken_hook_link_seals_the_folder_that_would_hold_the_name(
    hooks: Path, shape: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Linux: whatever the agent created at the absent name would load as the hook, and a
    bind cannot cover a name that is not there, so the folder that would hold it is sealed."""
    _absent, folder = _broken_link(hooks, shape)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        plan = _namespace_plan()
    assert str(folder) in plan.readonly
    assert any("sealed read-only" in r.getMessage() for r in caplog.records)


@_POSIX_ONLY
def test_each_broken_hook_name_in_one_folder_is_reported_once(hooks: Path) -> None:
    dotfiles = hooks.parents[1] / "dotfiles"
    dotfiles.mkdir()
    old = dotfiles / "old"
    retired = dotfiles / "retired"
    (hooks / "a.sh").symlink_to(old / ".." / "a.sh")
    (hooks / "b.sh").symlink_to(retired / ".." / "b.sh")

    plan = _namespace_plan()

    assert plan.broken_hook_folders == (
        (str(old), str(dotfiles), ""),
        (str(retired), str(dotfiles), ""),
    )
    assert plan.readonly.count(str(dotfiles)) == 1


@_POSIX_ONLY
@pytest.mark.parametrize("shape", ["missing-folder", "missing-file"])
def test_a_broken_hook_link_denies_creating_the_name_on_seatbelt(hooks: Path, shape: str) -> None:
    """macOS: a path rule covers a name not created yet, so only the name is denied."""
    absent, folder = _broken_link(hooks, shape)
    _plan, _host, profile = _plans()
    assert f'(deny file-write* (literal "{absent}"))' in profile
    assert f'(deny file-write* (subpath "{folder}"))' not in profile


@_POSIX_ONLY
@pytest.mark.parametrize("holder", ["home", "project"])
def test_an_existing_hook_target_past_a_missing_name_keeps_its_seal(
    hooks: Path, holder: str
) -> None:
    home = hooks.parents[1]
    root = home if holder == "home" else home / "workspace"
    target = root / "dotfiles" / "gate.sh"
    target.parent.mkdir(parents=True)
    target.write_text("exit 0\n", encoding="utf-8")
    (hooks / "gate.sh").symlink_to(root / "missing" / ".." / "dotfiles" / "gate.sh")
    project = root / "project"
    project.mkdir(exist_ok=True)
    request = SandboxRequest(
        tier="standard",
        backend=BACKEND_NAMESPACE,
        project_folder=str(project) if holder == "project" else "",
    )

    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)

    assert str(target) in host.project_mcp_targets
    assert str(target) in plan.readonly
    assert str(target.parent) in host.project_ancestor_guards


@_POSIX_ONLY
def test_a_broken_hook_link_ignores_names_after_the_first_missing_component(
    hooks: Path,
) -> None:
    home = hooks.parents[1]
    old = home / "old"
    archive = home / "archive"
    old.mkdir()
    archive.mkdir()
    missing = old / "missing"
    lexical_target = archive / "gate.sh"
    (hooks / "gate.sh").symlink_to(old / "missing" / ".." / ".." / "archive" / "gate.sh")

    plan, _host, profile = _plans()

    assert str(old) in plan.readonly
    assert str(archive) not in plan.readonly
    assert f'(deny file-write* (literal "{missing}"))' in profile
    assert f'(deny file-write* (literal "{lexical_target}"))' in profile


@_POSIX_ONLY
def test_a_hook_link_stops_before_names_after_a_regular_file(hooks: Path) -> None:
    home = hooks.parents[1]
    old = home / "old"
    archive = home / "archive"
    old.write_text("not a folder\n", encoding="utf-8")
    archive.mkdir()
    absent = archive / "missing"
    (hooks / "gate.sh").symlink_to(old / ".." / "archive" / "missing" / "gate.sh")

    plan, host, profile = _plans()

    assert str(old) in host.project_ancestor_guards
    assert str(archive) in host.project_ancestor_guards
    assert f'(deny file-write* (literal "{old}"))' in profile
    assert str(archive) not in plan.readonly
    assert f'(deny file-write* (literal "{absent}"))' not in profile


@_POSIX_ONLY
def test_a_broken_hook_link_into_the_home_seals_nothing_whole(
    hooks: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The home holds the hooks folder: it is never sealed, and the gap is logged."""
    home = hooks.parents[1]
    (hooks / "gate.json").symlink_to(home / "gone.json")
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        plan = _namespace_plan()
    assert str(home) not in plan.readonly
    assert any(
        "Kiro Crew does not seal that folder; whether the name can be created is left to "
        "the folder's permissions and other sandbox rules" in r.getMessage()
        for r in caplog.records
    )


@_POSIX_ONLY
@pytest.mark.parametrize(
    ("field", "via_link"),
    [
        ("project_folder", False),
        ("project_folder", True),
        ("exec_cwd", False),
        ("extra_writable_dirs", False),
        ("extra_visible_dirs", True),
    ],
)
def test_a_broken_hook_link_never_seals_a_folder_the_spawn_works_in(
    hooks: Path, field: str, via_link: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """The folder that would hold the name is wherever the first missing one sits, so a
    deleted repo next to the spawn's project must not turn the project read-only, also
    when the link names it through a linked folder (``~/ws -> ~/real``)."""
    home = hooks.parents[1]
    src = home / "real" / "src" if via_link else home / "src"
    (src / "project").mkdir(parents=True)
    if via_link:
        (home / "ws").symlink_to(home / "real")
    written = home / "ws" / "src" if via_link else src
    (hooks / "gate.sh").symlink_to(written / "toolrepo" / "hooks" / "gate.sh")
    project = str(src / "project")
    value = (project,) if field.startswith("extra_") else project
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE, **{field: value})
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        plan = plan_confinement(request, sandbox._live_plan_host(request))
    assert not {str(src), str(written)} & set(plan.readonly)
    assert str(src) in _namespace_plan().readonly  # with no spawn folder under it, sealed
    assert any(
        "Kiro Crew does not seal that folder; whether the name can be created is left to "
        "the folder's permissions and other sandbox rules" in r.getMessage()
        for r in caplog.records
    )


@_POSIX_ONLY
def test_a_broken_hook_link_never_seals_over_an_operator_writable_exception(
    hooks: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_CACHE", {}, raising=False)
    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_WARNED", set(), raising=False)
    archive = hooks.parents[1] / "archive"
    exports = archive / "exports"
    exports.mkdir(parents=True)
    (hooks / "gate.sh").symlink_to(archive / "gate.sh")
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "agent": {
                    "sandbox_readonly_paths": [str(archive)],
                    "sandbox_readonly_exceptions": [str(exports)],
                }
            }
        ),
        encoding="utf-8",
    )

    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        plan = _namespace_plan()

    assert str(archive) not in plan.readonly
    assert any(
        str(archive) in record.getMessage() and "does not seal that folder" in record.getMessage()
        for record in caplog.records
    )


@_POSIX_ONLY
def test_a_rejected_operator_exception_does_not_keep_a_broken_hook_folder_open(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_CACHE", {}, raising=False)
    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_WARNED", set(), raising=False)
    archive = hooks.parents[1] / "archive"
    exports = archive / "exports"
    control = hooks.parents[1] / "control"
    exports.mkdir(parents=True)
    control.mkdir()
    (hooks / "gate.sh").symlink_to(archive / "gate.sh")
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "agent": {
                    "sandbox_readonly_paths": [str(control)],
                    "sandbox_readonly_exceptions": [str(exports)],
                }
            }
        ),
        encoding="utf-8",
    )

    plan = _namespace_plan()

    assert str(exports) not in plan.operator_writable
    assert str(archive) in plan.readonly


@_POSIX_ONLY
def test_a_private_window_below_a_broken_hook_folder_keeps_it_open(hooks: Path) -> None:
    tools = hooks.parents[1] / "tools"
    sdk = tools / "sdk"
    sdk.mkdir(parents=True)
    (hooks / "gate.sh").symlink_to(tools / "missing.sh")
    request = SandboxRequest(
        tier="standard",
        backend=BACKEND_NAMESPACE,
        extra_hidden_dirs=(str(tools),),
        extra_private_dirs=(str(sdk),),
    )

    plan = plan_confinement(request, sandbox._live_plan_host(request))

    assert str(sdk) in plan.windows
    assert str(tools) not in plan.readonly


def test_broken_hook_folder_decision_uses_only_mounts_in_the_final_plan(tmp_path: Path) -> None:
    home = tmp_path / "home"
    folder = home / "dotfiles"
    absent = folder / "missing.sh"
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    masked_host = PlanHost(
        home=str(home),
        tier_dirs=("dotfiles/masked",),
        broken_hook_folders=((str(absent), str(folder)),),
        host_mount_points=(),
    )

    masked_plan = plan_confinement(request, masked_host)

    assert str(folder) not in masked_plan.readonly
    assert masked_plan.broken_hook_folders == (
        (str(absent), str(folder), "the sandbox places a mount at or below it"),
    )

    readonly_host = PlanHost(
        home=str(home),
        kiro_agents_targets=(str(folder / "already-sealed"),),
        broken_hook_folders=((str(absent), str(folder)),),
        host_mount_points=(),
    )

    readonly_plan = plan_confinement(request, readonly_host)

    assert {str(folder), str(folder / "already-sealed")} <= set(readonly_plan.readonly)
    assert readonly_plan.broken_hook_folders == ((str(absent), str(folder), ""),)


def test_a_moved_store_mask_keeps_its_broken_hook_folder_open(tmp_path: Path) -> None:
    home = tmp_path / "home"
    folder = home / "dotfiles"
    absent = folder / "missing.sh"
    moved_store_file = folder / "credentials"
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    host = PlanHost(
        home=str(home),
        moved_store_files=(str(moved_store_file),),
        broken_hook_folders=((str(absent), str(folder)),),
        host_mount_points=(),
    )

    plan = plan_confinement(request, host)

    assert str(moved_store_file) in plan.files
    assert str(folder) not in plan.readonly
    assert plan.broken_hook_folders == (
        (str(absent), str(folder), "the sandbox places a mount at or below it"),
    )


def test_a_write_carve_out_above_a_broken_hook_folder_keeps_it_open(tmp_path: Path) -> None:
    run = tmp_path / "crew" / "run"
    checkout = run / "checkout"
    folder = checkout / "hooks-target"
    absent = folder / "missing.sh"
    request = SandboxRequest(
        tier="standard", backend=BACKEND_NAMESPACE, extra_writable_dirs=(str(checkout),)
    )
    host = PlanHost(
        home=str(tmp_path / "home"),
        voice_runtime_parents=(str(run),),
        carveout_probes=(
            CarveoutProbe(
                raw=str(checkout),
                lexical=str(checkout),
                canonical=str(checkout),
                is_dir=True,
            ),
        ),
        broken_hook_folders=((str(absent), str(folder)),),
        host_mount_points=(),
    )

    plan = plan_confinement(request, host)

    assert str(checkout) in plan.writable
    assert str(folder) not in plan.readonly
    assert plan.broken_hook_folders == (
        (str(absent), str(folder), "a writable sandbox mount covers it"),
    )


@_POSIX_ONLY
@pytest.mark.parametrize("caller_owns_folder", [False, True])
def test_a_broken_hook_link_in_a_sticky_parent_only_seals_an_owned_folder(
    hooks: Path, monkeypatch: pytest.MonkeyPatch, caller_owns_folder: bool
) -> None:
    shared = hooks.parents[2] / "shared-cache"
    shared.mkdir()
    shared.chmod(0o1777)
    cache = shared / "build-cache"
    cache.mkdir()
    (hooks / "gate.sh").symlink_to(cache / "missing.sh")
    caller_uid = os.getuid() if caller_owns_folder else os.getuid() + 1
    monkeypatch.setattr(sandbox.platform_compat, "effective_uid", lambda: caller_uid)

    plan = _namespace_plan()

    assert (str(cache) in plan.readonly) is caller_owns_folder


@_POSIX_ONLY
def test_a_broken_hook_link_folder_with_a_mount_below_stays_open(
    hooks: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    tools = hooks.parents[1] / "tools"
    (tools / "sdk").mkdir(parents=True)
    (hooks / "gate.sh").symlink_to(tools / "missing.sh")
    monkeypatch.setattr(temp_reclaim, "_mount_points", lambda: [str(tools / "sdk")])

    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        mounted_plan = _namespace_plan()

    assert str(tools) not in mounted_plan.readonly
    assert any(
        "is kept open because" in record.getMessage()
        and "filesystem is mounted" in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()
    monkeypatch.setattr(temp_reclaim, "_mount_points", lambda: None)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        unreadable_plan = _namespace_plan()
    assert str(tools) not in unreadable_plan.readonly
    assert any(
        "is kept open because the host mount table could not be read; like a shared "
        "system folder" in record.getMessage()
        for record in caplog.records
    )

    monkeypatch.setattr(temp_reclaim, "_mount_points", lambda: [])
    assert str(tools) in _namespace_plan().readonly


@_POSIX_ONLY
def test_a_broken_hook_link_never_seals_a_per_user_tool_folder(hooks: Path) -> None:
    """``~/.config`` is written by every session's tools: a hook linked into an app's
    folder there that was then removed seals nothing whole."""
    config = hooks.parents[1] / ".config"
    config.mkdir(exist_ok=True)
    (hooks / "gate.sh").symlink_to(config / "toolx" / "hooks" / "gate.sh")
    assert str(config) not in _namespace_plan().readonly


@_POSIX_ONLY
def test_a_relative_xdg_tool_folder_does_not_exempt_a_broken_hook_folder(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = hooks.parents[1]
    dotfiles = home / "dotfiles"
    dotfiles.mkdir()
    (hooks / "gate.sh").symlink_to(dotfiles / "missing" / "gate.sh")
    monkeypatch.chdir(home)
    monkeypatch.setenv("XDG_CACHE_HOME", "dotfiles/cache")

    assert str(dotfiles) in _namespace_plan().readonly


@_POSIX_ONLY
def test_a_hook_link_that_loads_seals_no_folder_for_it(hooks: Path) -> None:
    """A working link seals only the file it reaches, never the folder around it."""
    dotfiles = hooks.parents[1] / "dotfiles"
    (dotfiles / "work").mkdir(parents=True)
    (dotfiles / "gate.sh").write_text("exit 0\n", encoding="utf-8")
    (hooks / "gate.sh").symlink_to(f"{dotfiles}/work/../gate.sh")
    plan, _host, profile = _plans()
    assert str(dotfiles) not in plan.readonly
    assert f'(deny file-write* (subpath "{dotfiles}"))' not in profile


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
    monkeypatch.setattr(sandbox_seals.platform_compat, "IS_LINUX", False)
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


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hard_linked_file_in_configured_hooks_dir_refuses_linux_spawn(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writable second hard link on a regular file in agent.kiro_hooks_dir refuses spawn."""
    from kiro_crew import sandbox_argv

    configured = hooks.parents[2] / "custom-hooks"
    configured.mkdir()
    hook = configured / "gate.json"
    hook.write_text("{}", encoding="utf-8")
    os.link(hook, hooks.parents[2] / "second-custom-gate.json")
    monkeypatch.setattr(sandbox_argv, "_configured_kiro_hooks_dirs", lambda: [str(configured)])

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()

    message = str(raised.value)
    assert str(hook) in message
    assert "has another hard link" in message


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_configured_hooks_dir_without_hard_links_or_with_symlink_starts(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regular files with one link pass, and symlinks inside configured hooks are not followed."""
    from kiro_crew import sandbox_argv

    configured = hooks.parents[2] / "custom-hooks"
    configured.mkdir()
    (configured / "ok.json").write_text("{}", encoding="utf-8")
    outside = hooks.parents[2] / "outside-hook.json"
    outside.write_text("{}", encoding="utf-8")
    os.link(outside, hooks.parents[2] / "outside-hook-copy.json")
    (configured / "linked.json").symlink_to(outside)
    monkeypatch.setattr(sandbox_argv, "_configured_kiro_hooks_dirs", lambda: [str(configured)])

    _namespace_plan()


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_two_hard_links_both_directly_in_configured_hooks_dir_start(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two names for one file both directly in agent.kiro_hooks_dir are both sealed read-only."""
    from kiro_crew import sandbox_argv

    configured = hooks.parents[2] / "custom-hooks"
    configured.mkdir()
    hook = configured / "gate.json"
    hook.write_text("{}", encoding="utf-8")
    os.link(hook, configured / "gate-alias.json")
    monkeypatch.setattr(sandbox_argv, "_configured_kiro_hooks_dirs", lambda: [str(configured)])

    _namespace_plan()


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_configured_hooks_hard_link_exemption_requires_matching_mount_id(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bind-mounted or unverifiable entry is not counted toward the sealed hard-link exemption."""
    from kiro_crew import sandbox_argv, sandbox_seals

    configured = hooks.parents[2] / "custom-hooks"
    configured.mkdir()
    hook = configured / "gate.json"
    hook.write_text("{}", encoding="utf-8")
    os.link(hook, configured / "gate-alias.json")
    monkeypatch.setattr(sandbox_argv, "_configured_kiro_hooks_dirs", lambda: [str(configured)])

    # Different mount ID on one entry (as with a file bind mount) retains the writable-link check.
    calls = 0

    def fake_different_mount(fd: int) -> bytes:
        nonlocal calls
        calls += 1
        return b"42" if calls < 3 else b"99"

    monkeypatch.setattr(sandbox_seals, "_fd_mount_id", fake_different_mount)
    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        _namespace_plan()
    assert "has another hard link" in str(raised.value)

    # Unreadable mount identity retains the writable-link check.
    monkeypatch.setattr(sandbox_seals, "_fd_mount_id", lambda _fd: None)
    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised_unknown:
        _namespace_plan()
    assert "has another hard link" in str(raised_unknown.value)
