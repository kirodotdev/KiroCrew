"""A gateway whose uid 0 is one unprivileged outside uid runs provider CLIs."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import github_runner

_REAL_COMPONENT_CHECK = github_runner.check_provider_path_component
SINGLE_ID_MAP = "         0       1003          1\n"
IDENTITY_MAP = "         0          0 4294967295\n"
MULTI_ID_MAP = "         0       1003          1\n         1     100000      65536\n"


@pytest.fixture
def root_gateway(monkeypatch, tmp_path):
    """A root gateway with a runnable file and a settable uid map."""
    executable = tmp_path / "gh"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    monkeypatch.delenv("KIROCREW_PROVIDER_BIN_STRICT", raising=False)
    monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
    monkeypatch.setattr(github_runner.os, "geteuid", lambda: 0)
    monkeypatch.setattr(
        github_runner, "check_provider_path_component", lambda *a, **k: None
    )
    uid_map = tmp_path / "uid_map"
    monkeypatch.setattr(github_runner, "_UID_MAP", str(uid_map))

    def set_map(text: str | None) -> None:
        if text is not None:
            uid_map.write_text(text)

    return executable, set_map


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (SINGLE_ID_MAP, True),
        (IDENTITY_MAP, False),
        (MULTI_ID_MAP, False),
        ("garbage\n", False),
        (None, False),
    ],
)
def test_single_id_userns_root_reads_the_map(root_gateway, text, expected) -> None:
    _, set_map = root_gateway
    set_map(text)
    assert github_runner._single_id_userns_root() is expected


def test_single_id_map_admits_the_executable(root_gateway) -> None:
    executable, set_map = root_gateway
    set_map(SINGLE_ID_MAP)
    assert github_runner.validate_provider_executable(str(executable)) == str(
        executable
    )
    assert github_runner.validate_provider_executable(
        str(executable), require_protected=True
    ) == str(executable)


@pytest.mark.parametrize("text", [IDENTITY_MAP, MULTI_ID_MAP, "garbage\n", None])
def test_other_maps_keep_the_root_refusal(root_gateway, text) -> None:
    executable, set_map = root_gateway
    set_map(text)
    with pytest.raises(ValueError, match="disabled for a root gateway"):
        github_runner.validate_provider_executable(str(executable))
    with pytest.raises(ValueError, match="disabled for a root gateway"):
        github_runner.validate_provider_directory(str(executable.parent))


def test_single_id_map_admits_the_directory(root_gateway) -> None:
    executable, set_map = root_gateway
    set_map(SINGLE_ID_MAP)
    assert github_runner.validate_provider_directory(str(executable.parent))


def _entry(st_uid: int, mode: int = 0o755):
    return SimpleNamespace(st_uid=st_uid, st_mode=mode)


@pytest.fixture
def overflow_file(monkeypatch, tmp_path):
    path = tmp_path / "overflowuid"
    path.write_text("65534\n")
    monkeypatch.setattr(github_runner, "_OVERFLOW_UID_FILE", str(path))


@pytest.mark.parametrize("strict", [False, True])
def test_namespace_root_owned_component_is_refused(overflow_file, strict) -> None:
    """The gateway and the agent share namespace uid 0, so what it owns the agent can write."""
    with pytest.raises(ValueError, match="namespace root"):
        github_runner._check_single_id_userns_component(
            Path("/usr/bin/gh"), _entry(0), label="executable", strict=strict
        )


def test_overflow_owner_is_refused_in_strict_mode(overflow_file, monkeypatch) -> None:
    monkeypatch.setattr(github_runner.os, "access", lambda *_a: False)
    with pytest.raises(ValueError, match="unverifiable"):
        github_runner._check_single_id_userns_component(
            Path("/usr/bin/gh"), _entry(65534), label="executable", strict=True
        )


def test_overflow_owner_is_admitted_only_under_a_system_directory(
    overflow_file, monkeypatch
) -> None:
    monkeypatch.setattr(github_runner.os, "access", lambda *_a: False)
    check = github_runner._check_single_id_userns_component
    check(Path("/usr/bin/gh"), _entry(65534), label="executable", strict=False)
    check(Path("/"), _entry(65534), label="executable parent", strict=False)
    with pytest.raises(ValueError, match="outside the system directories"):
        check(Path("/opt/team/bin/gh"), _entry(65534), label="executable", strict=False)


def test_writable_or_other_owner_is_refused(overflow_file, monkeypatch) -> None:
    check = github_runner._check_single_id_userns_component
    monkeypatch.setattr(github_runner.os, "access", lambda *_a: True)
    with pytest.raises(ValueError, match="writable"):
        check(Path("/usr/bin/gh"), _entry(65534), label="executable", strict=False)
    monkeypatch.setattr(github_runner.os, "access", lambda *_a: False)
    with pytest.raises(ValueError, match="writable"):
        check(
            Path("/usr/bin/gh"), _entry(65534, 0o775), label="executable", strict=False
        )
    with pytest.raises(ValueError, match="another user"):
        check(Path("/usr/bin/gh"), _entry(1004), label="executable", strict=False)


def test_component_check_routes_by_namespace(
    root_gateway, monkeypatch, tmp_path
) -> None:
    """The namespace policy applies to a single-id root and to nothing else."""
    _, set_map = root_gateway
    seen: list[str] = []
    monkeypatch.setattr(
        github_runner,
        "_check_single_id_userns_component",
        lambda *a, **k: seen.append("ns"),
    )
    set_map(SINGLE_ID_MAP)
    real = _REAL_COMPONENT_CHECK
    real(tmp_path, label="c", uid=0, strict=False)
    assert seen == ["ns"]
    set_map(IDENTITY_MAP)
    real(tmp_path, label="c", uid=tmp_path.stat().st_uid, strict=False)
    assert seen == ["ns"]


_REAL_NS_CHECK = github_runner._check_single_id_userns_component


def _namespace_root_owns_everything(path, path_stat, **kwargs) -> None:
    """Stand in for a rootfs whose files stat as namespace uid 0."""
    _REAL_NS_CHECK(path, _entry(0), **kwargs)


def test_user_owned_executable_is_refused_end_to_end(monkeypatch, tmp_path) -> None:
    """A binary the namespace root owns (here: the test user) is not launched."""
    executable = tmp_path / "gh"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    uid_map = tmp_path / "uid_map"
    uid_map.write_text(SINGLE_ID_MAP)
    monkeypatch.delenv("KIROCREW_PROVIDER_BIN_STRICT", raising=False)
    monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())
    monkeypatch.setattr(github_runner, "_UID_MAP", str(uid_map))
    monkeypatch.setattr(github_runner.os, "geteuid", lambda: 0)
    monkeypatch.setattr(
        github_runner,
        "_check_single_id_userns_component",
        _namespace_root_owns_everything,
    )
    with pytest.raises(ValueError, match="namespace root"):
        github_runner.validate_provider_executable(str(executable))
