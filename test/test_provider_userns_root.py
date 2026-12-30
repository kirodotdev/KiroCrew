"""Provider CLI checks for a gateway whose uid 0 is a single-id user-namespace root."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import github_runner
from kiro_crew.cloud import ssm

SINGLE_ID_MAP = "         0       1003          1\n"
IDENTITY_MAP = "         0          0 4294967295\n"
MULTI_ID_MAP = "         0       1003          1\n         1     100000      65536\n"
OVERFLOW = 65534

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="POSIX uid ownership checks"
)


@pytest.fixture
def proc_files(monkeypatch):
    """Serve the uid map and overflow uid the test sets through ``platform_compat``."""
    state: dict[str, object] = {"map": None, "overflow": OVERFLOW}
    monkeypatch.setattr(
        github_runner.platform_compat,
        "_read_uid_map",
        lambda which: None if state["map"] is None else str(state["map"]).encode(),
    )
    monkeypatch.setattr(
        github_runner.platform_compat, "_linux_overflow_uid", lambda: state["overflow"]
    )

    def set_map(text: str | None) -> None:
        state["map"] = text

    return set_map, state


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (SINGLE_ID_MAP, OVERFLOW),
        (IDENTITY_MAP, None),
        (MULTI_ID_MAP, None),
        ("         0       0          1\n", None),
        ("garbage\n", None),
        (None, None),
    ],
)
def test_overflow_uid_is_read_only_for_a_single_id_map(proc_files, text, expected) -> None:
    set_map, _ = proc_files
    set_map(text)
    assert github_runner._single_id_userns_overflow_uid() == expected


def test_unreadable_overflow_uid_is_not_a_namespace(proc_files) -> None:
    set_map, state = proc_files
    set_map(SINGLE_ID_MAP)
    state["overflow"] = None
    assert github_runner._single_id_userns_overflow_uid() is None


@pytest.mark.parametrize(
    ("path", "admitted"),
    [
        ("/", True),
        ("/usr", True),
        ("/usr/bin", True),
        ("/usr/bin/gh", True),
        ("/usr/libexec/git-core/git", True),
        ("/usr/lib64/x", True),
        ("/bin/gh", True),
        ("/usr/local", False),
        ("/usr/local/bin/gh", False),
        ("/usr/local/team/bin/gh", False),
        ("/usr/share/gh", False),
        ("/usr/binx/gh", False),
        ("/opt/team/bin/gh", False),
        ("/home/me/bin/gh", False),
    ],
)
def test_system_tree_matches_a_fixed_prefix_set(path, admitted) -> None:
    assert github_runner._in_userns_system_tree(Path(path)) is admitted


def _entry(st_uid: int, mode: int = 0o755):
    return SimpleNamespace(st_uid=st_uid, st_mode=mode)


def _ns_check(path: str, st_uid: int, *, strict: bool = False, mode: int = 0o755) -> None:
    github_runner._check_single_id_userns_component(
        Path(path), _entry(st_uid, mode), label="executable", strict=strict, overflow=OVERFLOW
    )


@pytest.mark.parametrize("strict", [False, True])
def test_namespace_root_owned_component_is_refused(strict) -> None:
    """The gateway and the agent share namespace uid 0, so what it owns the agent can write."""
    with pytest.raises(ValueError, match="writable by the agent in a user namespace"):
        _ns_check("/usr/bin/gh", 0, strict=strict)


def test_overflow_owner_is_refused_in_strict_mode(monkeypatch) -> None:
    monkeypatch.setattr(github_runner.os, "access", lambda *_a: False)
    with pytest.raises(ValueError, match="unverifiable in a user namespace"):
        _ns_check("/usr/bin/gh", OVERFLOW, strict=True)


def test_overflow_owner_outside_the_system_trees_is_refused(monkeypatch) -> None:
    """Another host account's /usr/local tree shows as the overflow uid too."""
    monkeypatch.setattr(github_runner.os, "access", lambda *_a: False)
    _ns_check("/usr/bin/gh", OVERFLOW)
    _ns_check("/", OVERFLOW)
    for path in ("/usr/local/team/bin/gh", "/usr/local/bin/gh", "/opt/team/bin/gh"):
        with pytest.raises(ValueError, match="outside the system directories"):
            _ns_check(path, OVERFLOW)


def test_writable_or_other_owner_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(github_runner.os, "access", lambda *_a: True)
    with pytest.raises(ValueError, match="writable by the gateway user in a user namespace"):
        _ns_check("/usr/bin/gh", OVERFLOW)
    monkeypatch.setattr(github_runner.os, "access", lambda *_a: False)
    with pytest.raises(ValueError, match="writable by the gateway user in a user namespace"):
        _ns_check("/usr/bin/gh", OVERFLOW, mode=0o775)
    with pytest.raises(ValueError, match="uid 1004 is unverifiable"):
        _ns_check("/usr/bin/gh", 1004)


@pytest.mark.parametrize(
    "reason",
    [
        "executable is writable by the agent in a user namespace",
        "executable parent owner is unverifiable in a user namespace",
        "executable is writable by the gateway user in a user namespace",
        "executable is outside the system directories in a user namespace",
        "provider execution is disabled for a root gateway",
    ],
)
def test_aws_classifier_names_namespace_refusals_as_root_gateway(reason) -> None:
    assert ssm._classify_refusal(reason) == ("root_gateway", None)


@pytest.fixture
def root_gateway(monkeypatch, tmp_path, proc_files):
    """A root gateway with a runnable file; components are checked by the namespace rule."""
    executable = tmp_path / "gh"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    monkeypatch.delenv("KIROCREW_PROVIDER_BIN_STRICT", raising=False)
    monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
    monkeypatch.setattr(github_runner.os, "geteuid", lambda: 0, raising=False)
    seen: list[int | None] = []

    def record(path, path_stat, *, overflow, **_kwargs) -> None:
        seen.append(overflow)

    monkeypatch.setattr(github_runner, "_check_single_id_userns_component", record)
    set_map, _ = proc_files
    return executable, set_map, seen


@linux_only
def test_single_id_map_walks_every_component_with_the_namespace_rule(root_gateway) -> None:
    executable, set_map, seen = root_gateway
    set_map(SINGLE_ID_MAP)
    assert github_runner.validate_provider_executable(str(executable)) == str(executable)
    assert seen and set(seen) == {OVERFLOW}
    seen.clear()
    assert github_runner.validate_provider_directory(str(executable.parent))
    assert seen and set(seen) == {OVERFLOW}


@linux_only
@pytest.mark.parametrize("text", [IDENTITY_MAP, MULTI_ID_MAP, "garbage\n", None])
def test_other_maps_keep_the_root_refusal(root_gateway, text) -> None:
    executable, set_map, _ = root_gateway
    set_map(text)
    with pytest.raises(ValueError, match="disabled for a root gateway"):
        github_runner.validate_provider_executable(str(executable))
    with pytest.raises(ValueError, match="disabled for a root gateway"):
        github_runner.validate_provider_directory(str(executable.parent))


@linux_only
def test_map_lost_mid_walk_does_not_pick_the_root_rule(root_gateway, monkeypatch) -> None:
    """The policy is read once at entry: a map that vanishes mid-walk changes nothing."""
    executable, set_map, seen = root_gateway
    set_map(SINGLE_ID_MAP)
    real_record = github_runner._check_single_id_userns_component

    def record_then_drop_map(path, path_stat, **kwargs) -> None:
        set_map(None)
        real_record(path, path_stat, **kwargs)

    monkeypatch.setattr(github_runner, "_check_single_id_userns_component", record_then_drop_map)
    github_runner.validate_provider_executable(str(executable))
    assert len(seen) > 1 and set(seen) == {OVERFLOW}


@linux_only
def test_namespace_root_owned_executable_is_refused_end_to_end(
    monkeypatch, tmp_path, proc_files
) -> None:
    """A binary the namespace root owns is not launched (files stat as uid 0 here)."""
    executable = tmp_path / "gh"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    set_map, _ = proc_files
    set_map(SINGLE_ID_MAP)
    monkeypatch.delenv("KIROCREW_PROVIDER_BIN_STRICT", raising=False)
    monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
    monkeypatch.setattr(github_runner.os, "geteuid", lambda: 0, raising=False)
    real = github_runner._check_single_id_userns_component

    def as_namespace_root(path, path_stat, **kwargs) -> None:
        real(path, _entry(0), **kwargs)

    monkeypatch.setattr(github_runner, "_check_single_id_userns_component", as_namespace_root)
    with pytest.raises(ValueError, match="writable by the agent in a user namespace"):
        github_runner.validate_provider_executable(str(executable))


@linux_only
def test_multicall_link_keeps_its_name_in_a_namespace(monkeypatch, tmp_path) -> None:
    """Root's-alone in a namespace is the relaxed namespace rule, not the strict root rule."""
    monkeypatch.setattr(github_runner, "_check_single_id_userns_component", lambda *a, **k: None)
    assert github_runner._root_alone_can_change(tmp_path, uid=0, userns_overflow=OVERFLOW)
    assert not github_runner._root_alone_can_change(tmp_path, uid=0)


@pytest.mark.parametrize(
    ("path", "mode"),
    [("/usr/local/bin/session-manager-plugin", 0o100777), ("/usr/local/bin", 0o40777)],
)
def test_world_writable_keeps_its_own_reason(path, mode) -> None:
    """A world-writable file or non-sticky directory names that, not the namespace."""
    with pytest.raises(ValueError, match=r"\Aexecutable is world-writable\Z"):
        _ns_check(path, OVERFLOW, mode=mode)
    assert ssm._classify_refusal("executable is world-writable") == ("world_writable", None)


def test_sticky_world_writable_directory_gets_the_namespace_rule() -> None:
    with pytest.raises(ValueError, match="in a user namespace"):
        _ns_check("/tmp", OVERFLOW, mode=0o41777)


@linux_only
def test_strict_mode_keeps_the_root_refusal_in_a_single_id_namespace(
    root_gateway, monkeypatch
) -> None:
    """No owner a single-id namespace shows passes strict, so strict refuses at entry."""
    executable, set_map, seen = root_gateway
    set_map(SINGLE_ID_MAP)
    with pytest.raises(ValueError, match=r"\Aprovider execution is disabled for a root gateway\Z"):
        github_runner.validate_provider_executable(str(executable), require_protected=True)
    monkeypatch.setenv("KIROCREW_PROVIDER_BIN_STRICT", "1")
    with pytest.raises(ValueError, match=r"\Aprovider execution is disabled for a root gateway\Z"):
        github_runner.validate_provider_executable(str(executable))
    with pytest.raises(ValueError, match=r"\Aprovider execution is disabled for a root gateway\Z"):
        github_runner.validate_provider_directory(str(executable.parent))
    assert seen == []
