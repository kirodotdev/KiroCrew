"""A gateway whose uid 0 is one unprivileged outside uid runs provider CLIs."""

from __future__ import annotations

import pytest

from kiro_crew import github_runner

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
    monkeypatch.setattr(github_runner, "check_provider_path_component", lambda *a, **k: None)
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
    assert github_runner.validate_provider_executable(str(executable)) == str(executable)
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


def test_unmapped_owner_is_trusted_only_in_a_single_id_namespace(
    root_gateway, monkeypatch, tmp_path
) -> None:
    _, set_map = root_gateway
    overflow = tmp_path / "overflowuid"
    overflow.write_text("65534\n")
    monkeypatch.setattr(github_runner, "_OVERFLOW_UID_FILE", str(overflow))
    set_map(SINGLE_ID_MAP)
    assert github_runner._is_unmapped_owner(65534)
    assert not github_runner._is_unmapped_owner(1000)
    set_map(IDENTITY_MAP)
    assert not github_runner._is_unmapped_owner(65534)
