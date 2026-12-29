"""``pod up --checkout``: boot the checkout named, pinned to its real path under the pod's lock.

An app that checked a checkout before asking for a pod must get a pod pinned to exactly
that directory. The path is resolved once, every link on the way followed, and that one
real path is the one provisioned, compared with the pin, pinned and booted, so a link
swapped afterwards changes nothing. A pin naming another checkout, or one that cannot be
read, refuses and starts nothing: once before any build, and again under the pod's lock,
where the compare decides. The fixtures come from ``pod_helpers.py``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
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
    requires_posix_pod_lifecycle,
)

from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import provision as prov
from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.links import make_dir_link


@pytest.fixture
def plane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    """A pod plane where the name ``demo`` resolves to no checkout, so only the flag can."""
    monkeypatch.setenv("KIROCREW_POD_WORKTREES_ROOT", str(tmp_path / "wts"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setattr(rt, "_git_worktrees", lambda ref: {})
    monkeypatch.setattr(rt, "require_backend", lambda: None)
    # Insulate `_up` from the host's real port occupancy (see test_pod_cli.TestUpVerb).
    monkeypatch.setattr(rt, "_port_is_free", lambda _p: True)
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    monkeypatch.setattr(rt, "is_active", lambda cfg, n: False)
    monkeypatch.setattr(pod_cli, "_wait_healthy", lambda cfg, n, p, tries=0, **_kw: 403)
    monkeypatch.setattr(rt, "mint_token", lambda cfg, n, ttl: "tok-9")
    cfg = PodConfig.load()
    cfg.pods_dir.mkdir(parents=True)
    return cfg


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """What ran, in order: the outermost lock hold, the pin compare, the pin, the start, audits.

    The real mutex still runs; only its outermost hold is recorded, because the env-file
    write and the start re-acquire it inside the verb's own hold.
    """
    seen: list[object] = []
    depth = [0]
    real_mutex = rt.pod_name_mutex
    real_refusal = read_json.repin_refusal
    real_pin = rt.pin_checkout

    @contextlib.contextmanager
    def _mutex(cfg: PodConfig, name: str) -> Iterator[None]:
        if depth[0] == 0:
            seen.append("lock")
        depth[0] += 1
        try:
            with real_mutex(cfg, name):
                yield
        finally:
            depth[0] -= 1
            if depth[0] == 0:
                seen.append("unlock")

    def _refusal(cfg: PodConfig, name: str, checkout: str) -> str | None:
        seen.append(("check", checkout))
        return real_refusal(cfg, name, checkout)

    def _pin(cfg: PodConfig, name: str, checkout: Path) -> None:
        seen.append(("pin", str(checkout)))
        real_pin(cfg, name, checkout)

    def _systemctl(*args: str, **_kw: object) -> object:
        if args[:1] == ("start",):
            seen.append("start")
        return _cp(returncode=0)

    monkeypatch.setattr(rt, "pod_name_mutex", _mutex)
    monkeypatch.setattr(read_json, "repin_refusal", _refusal)
    monkeypatch.setattr(rt, "pin_checkout", _pin)
    monkeypatch.setattr(rt, "systemctl", _systemctl)
    monkeypatch.setattr(
        pod_cli,
        "_audit",
        lambda op, outcome, resources="", error="": seen.append((op, outcome, resources, error)),
    )
    return seen


def _up(cfg: PodConfig, checkout: str | None, events: list[object]) -> None:
    """Run ``pod up demo --json [--checkout PATH]``; the handle is on stdout.

    ``write_env_file`` takes the pod's lock too, so a test's setup would otherwise
    appear in the record ahead of the verb.
    """
    events.clear()
    args = argparse.Namespace(
        # flake-ok: ttl is the token lifetime `up` records, not a wait or deadline
        name="demo",
        json=True,
        seed="",
        ttl="2h",
        provision=False,
    )
    if checkout is not None:
        args.checkout = checkout
    pod_cli._up(cfg, args)


def _handle(capsys: pytest.CaptureFixture) -> dict:
    return json.loads(capsys.readouterr().out)


def _pinned(cfg: PodConfig) -> str:
    return rt.read_env_file(cfg, "demo").get("CHECKOUT", "")


def _real(path: Path) -> str:
    return os.path.realpath(path)


def _link(link: Path, target: Path) -> Path:
    if link.is_symlink():
        link.unlink()
    make_dir_link(link, target)
    return link


@requires_posix_pod_lifecycle
class TestPinsTheRealPath:
    def test_a_symlinked_checkout_pins_and_boots_its_target(
        self, plane: PodConfig, tmp_path: Path, events: list[object], capsys
    ) -> None:
        clone = _ready_worktree(tmp_path / "clones", "demo")
        link = _link(tmp_path / "via-link", clone)
        _up(plane, str(link), events)
        real = _real(clone)
        assert _pinned(plane) == real
        assert _handle(capsys)["checkout"] == real
        assert ("pod.up", "allowed") in [e[:2] for e in events if isinstance(e, tuple)]

    def test_the_pin_is_compared_and_written_in_the_same_hold_as_the_start(
        self, plane: PodConfig, tmp_path: Path, events: list[object]
    ) -> None:
        """A first compare before any build, then the deciding one under the lock."""
        clone = _ready_worktree(tmp_path / "clones", "demo")
        _up(plane, str(clone), events)
        real = _real(clone)
        assert events[:2] == [("check", real), "lock"]
        held = events[1 : events.index("unlock") + 1]
        assert held[:3] == ["lock", ("check", real), ("pin", real)]
        assert "start" in held

    def test_a_link_swapped_after_the_check_changes_nothing(
        self, plane: PodConfig, tmp_path: Path, events: list[object], monkeypatch, capsys
    ) -> None:
        """The path compared and pinned is the one resolved, never the link re-read."""
        clone = _ready_worktree(tmp_path / "clones", "demo")
        other = _ready_worktree(tmp_path / "other-clone", "demo")
        link = _link(tmp_path / "via-link", clone)
        compare = read_json.repin_refusal

        def _swap_then_compare(cfg: PodConfig, name: str, checkout: str) -> str | None:
            if link.resolve() != Path(_real(other)):
                _link(link, other)
            return compare(cfg, name, checkout)

        monkeypatch.setattr(read_json, "repin_refusal", _swap_then_compare)
        _up(plane, str(link), events)
        assert _real(link) == _real(other)
        assert _pinned(plane) == _real(clone)
        assert _handle(capsys)["checkout"] == _real(clone)

    def test_a_home_relative_path_is_expanded(
        self, plane: PodConfig, events: list[object], capsys
    ) -> None:
        clone = _ready_worktree(Path.home() / "clones", "demo")
        _up(plane, "~/clones/demo", events)
        assert _pinned(plane) == _real(clone)

    def test_an_unpinned_env_file_takes_the_checkout_and_keeps_its_settings(
        self, plane: PodConfig, tmp_path: Path, events: list[object]
    ) -> None:
        rt.write_env_file(plane, "demo", {"MEMORY": "8G"})
        clone = _ready_worktree(tmp_path / "clones", "demo")
        _up(plane, str(clone), events)
        env = rt.read_env_file(plane, "demo")
        assert (env["CHECKOUT"], env["MEMORY"]) == (_real(clone), "8G")

    def test_the_same_checkout_by_another_spelling_is_accepted(
        self, plane: PodConfig, tmp_path: Path, events: list[object]
    ) -> None:
        """Identity decides, so a pod pinned through a link takes the real path."""
        clone = _ready_worktree(tmp_path / "clones", "demo")
        link = _link(tmp_path / "via-link", clone)
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(link)})
        _up(plane, str(clone), events)
        assert _pinned(plane) == _real(clone)


@requires_posix_pod_lifecycle
class TestRefusesBeforeAnythingStarts:
    def _refused(
        self, plane: PodConfig, events: list[object], checkout: str, capsys
    ) -> tuple[str, bytes | None]:
        env = plane.env_file("demo")
        before = env.read_bytes() if env.is_file() else None
        with pytest.raises(SystemExit) as exc:
            _up(plane, checkout, events)
        assert exc.value.code == 1
        assert "start" not in events
        assert not any(isinstance(e, tuple) and e[0] == "pin" for e in events)
        after = env.read_bytes() if env.is_file() else None
        assert after == before
        return capsys.readouterr().err, after

    @pytest.mark.parametrize("kind", ["missing", "dangling-link", "a-file", "empty"])
    def test_a_path_that_does_not_resolve_to_a_directory(
        self, plane: PodConfig, tmp_path: Path, events: list[object], capsys, kind: str
    ) -> None:
        if kind == "missing":
            checkout = str(tmp_path / "no-such-clone")
        elif kind == "dangling-link":
            checkout = str(_link(tmp_path / "via-link", tmp_path / "gone"))
        elif kind == "a-file":
            target = tmp_path / "clone.txt"
            target.write_text("not a checkout", encoding="utf-8")
            checkout = str(target)
        else:
            checkout = ""
        err, after = self._refused(plane, events, checkout, capsys)
        assert after is None
        assert "lock" not in events
        assert "--checkout" in err

    def test_a_pod_pinned_to_another_checkout_builds_nothing(
        self, plane: PodConfig, tmp_path: Path, events: list[object], monkeypatch, capsys
    ) -> None:
        ours = _ready_worktree(tmp_path / "clones", "demo", venv=False, dist=False)
        theirs = _ready_worktree(tmp_path / "other-clone", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(theirs)})
        monkeypatch.setattr(prov, "ensure_venv", lambda *a, **k: pytest.fail("built a venv"))
        monkeypatch.setattr(prov, "provision", lambda *a, **k: pytest.fail("provisioned"))
        reason = "the pod is pinned to another checkout"
        err, _ = self._refused(plane, events, str(ours), capsys)
        assert events == [("check", _real(ours)), ("pod.up", "denied", "name=demo", reason)]
        assert f"pod: demo: {reason}; nothing was started" in err
        assert _pinned(plane) == str(theirs)

    def test_a_repin_after_the_first_check_is_refused_under_the_lock(
        self, plane: PodConfig, tmp_path: Path, events: list[object], monkeypatch, capsys
    ) -> None:
        """The first compare is advisory: another process may pin the name during the build."""
        ours = _ready_worktree(tmp_path / "clones", "demo")
        theirs = _ready_worktree(tmp_path / "other-clone", "demo")
        real_has_dist = prov.has_dist

        def _pinned_meanwhile(checkout: Path) -> bool:
            rt.write_env_file(plane, "demo", {"CHECKOUT": str(theirs)})
            return real_has_dist(checkout)

        monkeypatch.setattr(prov, "has_dist", _pinned_meanwhile)
        reason = "the pod is pinned to another checkout"
        with pytest.raises(SystemExit):
            _up(plane, str(ours), events)
        assert events[0] == ("check", _real(ours))
        assert events[-4:] == [
            "lock",
            ("check", _real(ours)),
            ("pod.up", "denied", "name=demo", reason),
            "unlock",
        ]
        assert "start" not in events
        assert not any(isinstance(e, tuple) and e[0] == "pin" for e in events)
        assert _pinned(plane) == str(theirs)
        assert f"pod: demo: {reason}; nothing was started" in capsys.readouterr().err

    def test_a_pin_that_cannot_be_read(
        self, plane: PodConfig, tmp_path: Path, events: list[object], capsys
    ) -> None:
        """A hardlink: the pin could be another file's bytes, naming our checkout."""
        ours = _ready_worktree(tmp_path / "clones", "demo")
        other = tmp_path / "other.env"
        other.write_text(f"CHECKOUT='{ours}'\n", encoding="utf-8")
        os.link(other, plane.env_file("demo"))
        reason = "the pod's checkout pin is unreadable"
        err, _ = self._refused(plane, events, str(ours), capsys)
        assert events == [("check", _real(ours)), ("pod.up", "denied", "name=demo", reason)]
        assert f"pod: demo: {reason}; nothing was started" in err
        assert os.stat(plane.env_file("demo")).st_nlink == 2


@requires_posix_pod_lifecycle
def test_without_the_flag_the_name_resolves_and_nothing_is_compared(
    plane: PodConfig, tmp_path: Path, events: list[object], capsys
) -> None:
    checkout = _ready_worktree(tmp_path / "wts", "demo")
    _up(plane, None, events)
    assert not any(isinstance(e, tuple) and e[0] == "check" for e in events)
    assert _pinned(plane) == str(checkout)
    assert _handle(capsys)["checkout"] == str(checkout)


def test_repin_refusal_takes_an_absent_or_unset_pin(plane: PodConfig, tmp_path: Path) -> None:
    """Unlike ``pod down --expect-checkout``, a pod with no pin yet is free to take one."""
    assert read_json.repin_refusal(plane, "demo", str(tmp_path)) is None
    rt.write_env_file(plane, "demo", {"MEMORY": "8G"})
    assert read_json.repin_refusal(plane, "demo", str(tmp_path)) is None
    rt.write_env_file(plane, "demo", {"CHECKOUT": str(tmp_path / "elsewhere")})
    assert read_json.repin_refusal(plane, "demo", str(tmp_path)) == (
        "the pod is pinned to another checkout"
    )


def test_the_parser_takes_the_flag() -> None:
    from kiro_crew import cli_parser_admin

    parser = argparse.ArgumentParser()
    cli_parser_admin.register_pod_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["pod", "up", "demo", "--checkout", "/w/demo"])
    assert args.checkout == "/w/demo"
    assert parser.parse_args(["pod", "up", "demo"]).checkout is None
