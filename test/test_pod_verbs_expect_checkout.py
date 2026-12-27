"""``--expect-checkout`` on the pod verbs that act by name: the compare and the act in one lock.

A host job owns one checkout's pod, and the owner may run a pod of the same name from
another checkout. ``restart``, ``logs``, ``api``, ``token`` and ``url`` take the same
guard as ``pod down`` (``test_pod_down_expect_checkout.py``): the pin is read and compared
under the pod's lock, and the action runs inside that lock, so a ``down`` and ``up`` from
another checkout cannot take the name between the compare and the act. The fixtures come
from ``pod_helpers.py``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
)

from kiro_crew import cli_parser_admin
from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

GUARDED_VERBS = ("restart", "logs", "api", "token", "url")


@pytest.fixture
def plane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    monkeypatch.setenv("KIROCREW_POD_WORKTREES_ROOT", str(tmp_path / "wts"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    cfg = PodConfig.load()
    cfg.pods_dir.mkdir(parents=True)
    return cfg


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """What ran, in order: the lock, the pin read, each verb's action and every denial."""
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

    def _act(what: str, value: Any) -> Callable[..., Any]:
        def _do(*_a: Any, **_k: Any) -> Any:
            seen.append(what)
            return value

        return _do

    monkeypatch.setattr(rt, "pod_name_mutex", _mutex)
    monkeypatch.setattr(read_json, "pin", _pin)
    monkeypatch.setattr(rt, "mint_token", _act("token", "tok"))
    monkeypatch.setattr(rt, "pod_api", _act("api", (200, "{}")))
    monkeypatch.setattr(read_json, "logs", _act("logs", {"name": "demo", "log": "x"}))
    monkeypatch.setattr(read_json, "running", _act("running", True))
    monkeypatch.setattr(rt, "restart_pod", _act("restart", None))
    monkeypatch.setattr(rt, "require_backend", lambda: None)
    monkeypatch.setattr(pod_cli, "_require_up_user_bus", lambda *_a: None)
    monkeypatch.setattr(
        pod_cli,
        "_audit",
        lambda op, outcome, resources="", error="": (
            seen.append((op, outcome, error)) if outcome == "denied" else None
        ),
    )
    return seen


def _args(_verb: str, expect: str | None) -> argparse.Namespace:
    return argparse.Namespace(
        name="demo",
        expect_checkout=expect,
        json=True,
        lines=20,
        ttl="2h",  # flake-ok: a CLI argument; the stubbed mint never waits on it
        method="GET",
        path="/api/health",
        data="",
        allow_write=False,
        wait_secs=None,  # flake-ok: a CLI argument; no restart runs in these tests
        memory=None,
        cpu=None,
    )


def _run(verb: str, cfg: PodConfig, expect: str | None, events: list[object]) -> None:
    events.clear()
    getattr(pod_cli, f"_{verb}")(cfg, _args(verb, expect))


@pytest.mark.parametrize("verb", GUARDED_VERBS)
def test_a_pod_pinned_to_another_checkout_is_not_acted_on(
    verb: str, plane: PodConfig, tmp_path: Path, events: list[object], capsys
) -> None:
    mine = _ready_worktree(tmp_path / "wts", "demo")
    owners = _ready_worktree(tmp_path / "owner", "demo")
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(owners)})
    with pytest.raises(SystemExit) as exc:
        _run(verb, plane, str(mine), events)
    assert exc.value.code == 1
    reason = "the pod is pinned to another checkout"
    assert events == ["lock", "pin", (f"pod.{verb}", "denied", reason), "unlock"]
    doc = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert doc["refused"] == "expect_checkout" and doc["pin"] == "pinned"
    assert doc["checkout"] == str(owners)


@pytest.mark.parametrize("verb", GUARDED_VERBS)
def test_no_pod_of_that_name_is_refused_as_absent(
    verb: str, plane: PodConfig, tmp_path: Path, events: list[object], capsys
) -> None:
    mine = _ready_worktree(tmp_path / "wts", "demo")
    with pytest.raises(SystemExit):
        _run(verb, plane, str(mine), events)
    doc = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert doc["refused"] == "expect_checkout" and doc["pin"] == "absent"


@pytest.mark.parametrize(
    "verb, action", [("logs", "logs"), ("api", "api"), ("token", "token"), ("url", "running")]
)
def test_the_own_pods_action_runs_inside_the_lock_that_judged_its_pin(
    verb: str, action: str, plane: PodConfig, tmp_path: Path, events: list[object], capsys
) -> None:
    mine = _ready_worktree(tmp_path / "wts", "demo")
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(mine)})
    _run(verb, plane, str(mine), events)
    assert events[:2] == ["lock", "pin"] and events[-1] == "unlock"
    assert action in events[2:-1]


def test_the_url_under_the_guard_says_whether_that_pod_is_up(
    plane: PodConfig, tmp_path: Path, events: list[object], capsys
) -> None:
    mine = _ready_worktree(tmp_path / "wts", "demo")
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(mine)})
    _run("url", plane, str(mine), events)
    assert json.loads(capsys.readouterr().out)["status"] == "up"


def test_without_the_option_no_lock_or_pin_read_is_added(
    plane: PodConfig, events: list[object], capsys
) -> None:
    _run("token", plane, None, events)
    assert events == ["token"]


@pytest.mark.parametrize("verb", GUARDED_VERBS + ("down",))
def test_every_verb_that_acts_by_name_takes_the_option(verb: str) -> None:
    parser = argparse.ArgumentParser()
    cli_parser_admin.register_pod_parser(parser.add_subparsers(dest="cmd"))
    rest = {"api": ["GET", "health"]}.get(verb, [])
    parsed = parser.parse_args(["pod", verb, "demo", *rest, "--expect-checkout", "/x"])
    assert parsed.expect_checkout == "/x"
