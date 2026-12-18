"""The backend SDK's ``is_sensitive_write_path`` and ``aws_executable`` (seam level 60).

What is pinned: both names are exported at level 60 and bound lazily; each is the
gateway's own function looked up at call time, so nothing is a copy; the write gate
answers the edit gate's verdict as a ``bool``, refusing a readable runtime config file the
read gate lets through; the ``aws`` lookup answers the chokepoint's absolute path, and
``None`` for its bare-name fallback and for a relative answer, never a bare name.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew import security
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.deploy import engine


@pytest.mark.parametrize(
    ("name", "submodule"),
    [("is_sensitive_write_path", "paths"), ("aws_executable", "tools")],
)
def test_each_name_is_exported_at_seam_level_sixty(name: str, submodule: str) -> None:
    assert name in sdk.__all__ and name in dir(sdk)
    assert sdk._LAZY_EXPORTS[name] == submodule
    assert sdk._EXPORT_LEVELS[name] == 60 <= sdk.SDK_LEVEL
    assert callable(getattr(sdk, name))


def test_the_write_gate_refuses_the_runtime_config_the_read_gate_allows() -> None:
    config = str(Path.home() / ".kiro" / "crew" / "config.json")
    assert sdk.is_sensitive_path(config) is False
    assert sdk.is_sensitive_write_path(config) is True


def test_the_write_gate_refuses_what_the_read_gate_refuses() -> None:
    credentials = str(Path.home() / ".aws" / "credentials")
    assert sdk.is_sensitive_path(credentials) is True
    assert sdk.is_sensitive_write_path(credentials) is True


def test_the_write_gate_allows_an_ordinary_file(tmp_path: Path) -> None:
    assert sdk.is_sensitive_write_path(str(tmp_path / "out.mp4")) is False


def test_the_write_gate_is_the_security_function_looked_up_at_call_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def gate(path: str) -> str:
        asked.append(path)
        return "truthy"

    monkeypatch.setattr(security, "is_sensitive_write_path", gate)
    assert sdk.is_sensitive_write_path("/some/where") is True
    assert asked == ["/some/where"]


def test_the_aws_lookup_answers_the_chokepoint_absolute_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    found = str(tmp_path / "bin" / "aws")
    calls: list[None] = []

    def resolve() -> str:
        calls.append(None)
        return found

    monkeypatch.setattr(engine, "resolve_aws_bin", resolve)
    assert sdk.aws_executable() == found
    assert len(calls) == 1


@pytest.mark.parametrize("answer", ["aws", os.path.join("bin", "aws"), "", None])
def test_the_aws_lookup_never_answers_a_bare_or_relative_name(
    monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    monkeypatch.setattr(engine, "resolve_aws_bin", lambda: answer)
    assert sdk.aws_executable() is None


def test_the_aws_lookup_with_nothing_installed_is_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr(engine, "_aws_bin_dirs", lambda: ())
    assert sdk.aws_executable() is None
