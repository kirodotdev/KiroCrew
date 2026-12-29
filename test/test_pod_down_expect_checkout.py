"""``pod down --expect-checkout``: stop a pod only when it is pinned to the checkout named.

An app that removes a worktree stops that worktree's pod first, and a pod name is a
worktree basename shared by every clone, so the stop must not land on another clone's
pod. The check reads the pin fail-closed under the pod's own lock, in the same hold as
the stop and the reclaim, so nothing can re-pin the name in between. The fixtures come
from ``pod_helpers.py``.
"""

from __future__ import annotations

import argparse
import contextlib
import os
from pathlib import Path
from typing import Iterator

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cp,
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
)

from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig


@pytest.fixture
def plane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    monkeypatch.setenv("KIROCREW_POD_WORKTREES_ROOT", str(tmp_path / "wts"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setattr(rt, "is_active", lambda cfg, n: True)
    cfg = PodConfig.load()
    cfg.pods_dir.mkdir(parents=True)
    return cfg


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """What ran, in order: the lock, the pin read, the stop and every audit row."""
    seen: list[object] = []
    real_pin = read_json.pin

    @contextlib.contextmanager
    def _mutex(cfg: PodConfig, name: str) -> Iterator[None]:
        seen.append("lock")
        try:
            yield
        finally:
            seen.append("unlock")

    def _pin(cfg: PodConfig, name: str) -> dict[str, str | None]:
        seen.append("pin")
        return real_pin(cfg, name)

    def _stop(cfg: PodConfig, name: str) -> object:
        seen.append("stop")
        return _cp()

    monkeypatch.setattr(rt, "pod_name_mutex", _mutex)
    monkeypatch.setattr(read_json, "pin", _pin)
    monkeypatch.setattr(rt, "stop_pod", _stop)
    monkeypatch.setattr(
        pod_cli,
        "_audit",
        lambda op, outcome, resources="", error="": seen.append((op, outcome, resources, error)),
    )
    return seen


def _down(cfg: PodConfig, expect: str | None, events: list[object]) -> None:
    """Run ``pod down demo``, recording only what the verb itself does.

    ``write_env_file`` takes the pod's lock too, so a test's setup would otherwise
    appear in the record ahead of the verb.
    """
    events.clear()
    pod_cli._down(cfg, argparse.Namespace(name="demo", expect_checkout=expect))


def test_the_pin_is_read_under_the_lock_before_the_stop(
    plane: PodConfig, tmp_path: Path, events: list[object]
) -> None:
    checkout = _ready_worktree(tmp_path / "wts", "demo")
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(checkout)})
    _down(plane, str(checkout), events)
    assert events[:4] == ["lock", "pin", "stop", "unlock"]
    assert events[4] == ("pod.down", "allowed", "name=demo was_up=True", "")
    assert not plane.env_file("demo").exists()


def test_the_same_checkout_by_another_spelling_is_the_same(
    plane: PodConfig, tmp_path: Path, events: list[object]
) -> None:
    checkout = _ready_worktree(tmp_path / "wts", "demo")
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(checkout)})
    _down(plane, str(checkout / ".." / "demo") + os.sep, events)
    assert "stop" in events


def _refused(plane: PodConfig, events: list[object], expect: str, reason: str, capsys) -> None:
    before = plane.env_file("demo").read_bytes() if plane.env_file("demo").is_file() else None
    with pytest.raises(SystemExit) as exc:
        _down(plane, expect, events)
    assert exc.value.code == 1
    assert "stop" not in events
    assert events == ["lock", "pin", ("pod.down", "denied", "name=demo", reason), "unlock"]
    assert f"pod: demo: {reason}; nothing was stopped" in capsys.readouterr().err
    after = plane.env_file("demo").read_bytes() if plane.env_file("demo").is_file() else None
    assert after == before


def test_another_checkout_refuses_and_stops_nothing(
    plane: PodConfig, tmp_path: Path, events: list[object], capsys
) -> None:
    ours = _ready_worktree(tmp_path / "wts", "demo")
    theirs = _ready_worktree(tmp_path / "other-clone", "demo")
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(theirs)})
    _refused(plane, events, str(ours), "the pod is pinned to another checkout", capsys)


def test_no_env_file_refuses(
    plane: PodConfig, tmp_path: Path, events: list[object], capsys
) -> None:
    ours = _ready_worktree(tmp_path / "wts", "demo")
    _refused(plane, events, str(ours), "the pod's checkout pin is absent", capsys)


def test_an_env_file_without_a_checkout_refuses(
    plane: PodConfig, tmp_path: Path, events: list[object], capsys
) -> None:
    ours = _ready_worktree(tmp_path / "wts", "demo")
    rt.write_env_file(plane, "demo", {"MEMORY": "8G"})
    _refused(plane, events, str(ours), "the pod's checkout pin is unset", capsys)


def test_an_unreadable_pin_refuses(
    plane: PodConfig, tmp_path: Path, events: list[object], capsys
) -> None:
    """A hardlink: the pin could be another file's bytes, naming our checkout."""
    ours = _ready_worktree(tmp_path / "wts", "demo")
    other = tmp_path / "other.env"
    other.write_text(f"CHECKOUT='{ours}'\n", encoding="utf-8")
    os.link(other, plane.env_file("demo"))
    _refused(plane, events, str(ours), "the pod's checkout pin is unreadable", capsys)


def test_an_empty_expected_checkout_refuses_without_reading(
    plane: PodConfig, tmp_path: Path, events: list[object], capsys
) -> None:
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(tmp_path)})
    with pytest.raises(SystemExit):
        _down(plane, "", events)
    assert events == [
        "lock",
        ("pod.down", "denied", "name=demo", "no checkout was named to expect"),
        "unlock",
    ]


def test_an_identity_that_cannot_be_read_refuses(
    plane: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(tmp_path)})

    def _denied(a: object, b: object) -> bool:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(read_json.os.path, "samefile", _denied)
    assert read_json.pin_refusal(plane, "demo", str(tmp_path)) == (
        "the pinned checkout cannot be compared"
    )


def test_two_checkouts_that_differ_only_in_case_are_two(plane: PodConfig, tmp_path: Path) -> None:
    """Identity, not a case-folded spelling, decides where the directory is case-sensitive."""
    upper = tmp_path / "Clone" / "demo"
    upper.mkdir(parents=True)
    lower = tmp_path / "clone" / "demo"
    if lower.exists():
        pytest.skip("this file system folds case, so the two spellings are one directory")
    lower.mkdir(parents=True)
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(upper)})
    assert read_json.pin_refusal(plane, "demo", str(lower)) == (
        "the pod is pinned to another checkout"
    )
    assert read_json.pin_refusal(plane, "demo", str(upper)) is None


def test_a_pinned_checkout_that_is_gone_matches_only_its_own_path(
    plane: PodConfig, tmp_path: Path
) -> None:
    gone = tmp_path / "gone" / "demo"
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(gone)})
    assert read_json.pin_refusal(plane, "demo", str(gone)) is None
    assert read_json.pin_refusal(plane, "demo", str(tmp_path / "GONE" / "demo")) == (
        "the pod is pinned to another checkout"
    )
    existing = _ready_worktree(tmp_path / "wts", "demo")
    assert read_json.pin_refusal(plane, "demo", str(existing)) == (
        "the pod is pinned to another checkout"
    )


def test_without_the_flag_the_stop_is_unchanged(
    plane: PodConfig, tmp_path: Path, events: list[object]
) -> None:
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(tmp_path / "anything")})
    _down(plane, None, events)
    assert "pin" not in events and "stop" in events


def test_the_parser_takes_the_flag() -> None:
    from kiro_crew import cli_parser_admin

    parser = argparse.ArgumentParser()
    cli_parser_admin.register_pod_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["pod", "down", "demo", "--expect-checkout", "/w/demo"])
    assert args.expect_checkout == "/w/demo"
    assert parser.parse_args(["pod", "down", "demo"]).expect_checkout is None
