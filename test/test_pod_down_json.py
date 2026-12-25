"""``pod down --json`` and ``--expect-missing``: one named outcome per teardown.

A caller that removes a worktree after stopping its pod must tell a finished teardown
from a refusal, a hand-over to a new pod and a stop that did not complete, without
parsing prose, and must never read any of the last three as success: the exit status is
0 for ``stopped`` and ``reclaimed`` only. ``--expect-missing`` adds the second guard such a
caller needs, refusing while the expected checkout is still on disk, judged under the
same lock as ``--expect-checkout`` and before anything is stopped. The text form keeps
its output and exit codes. The fixtures come from ``pod_helpers.py``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import types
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

from conftest import requires_symlinks
from kiro_crew import platform_compat, platform_compat_files
from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import cli_down, read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

#: Every key the object carries, whatever the outcome.
_KEYS = {"name", "outcome", "pin", "checkout", "was_up", "had_home", "refused", "error"}


@pytest.fixture
def plane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    monkeypatch.setenv("KIROCREW_POD_WORKTREES_ROOT", str(tmp_path / "wts"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setattr(rt, "is_active", lambda cfg, n: True)
    cfg = PodConfig.load()
    cfg.pods_dir.mkdir(parents=True)
    return cfg


class _Stop:
    """What ``stop_pod`` answers, and what it prints on stdout first, set per test."""

    def __init__(self) -> None:
        self.result = _cp()
        self.prints = ""


@pytest.fixture
def stop() -> _Stop:
    return _Stop()


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch, stop: _Stop) -> list[object]:
    """What ran, in order: the lock, the pin read, the missing check, the stop, each audit row."""
    seen: list[object] = []
    real_pin = read_json.pin
    real_missing = cli_down.missing_refusal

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

    def _missing(checkout: str) -> str | None:
        seen.append("missing")
        return real_missing(checkout)

    def _stop(cfg: PodConfig, name: str) -> object:
        seen.append("stop")
        if stop.prints:
            print(stop.prints)
        return stop.result

    monkeypatch.setattr(rt, "pod_name_mutex", _mutex)
    monkeypatch.setattr(read_json, "pin", _pin)
    monkeypatch.setattr(cli_down, "missing_refusal", _missing)
    monkeypatch.setattr(rt, "stop_pod", _stop)
    monkeypatch.setattr(
        pod_cli,
        "_audit",
        lambda op, outcome, resources="", error="": seen.append((op, outcome, resources, error)),
    )
    return seen


def _down(
    cfg: PodConfig,
    events: list[object],
    *,
    json_out: bool = True,
    expect: str | None = None,
    expect_missing: bool = False,
) -> None:
    """Run ``pod down demo`` through the verb table, recording only what the verb does."""
    events.clear()
    args = argparse.Namespace(
        name="demo", json=json_out, expect_checkout=expect, expect_missing=expect_missing
    )
    pod_cli._VERBS["down"](cfg, args)


def _document_of(out: str) -> dict:
    assert out.count("\n") == 1, f"one object on one line, got {out!r}"
    doc = json.loads(out)
    assert set(doc) == _KEYS
    return doc


def _document(capsys: pytest.CaptureFixture) -> dict:
    return _document_of(capsys.readouterr().out)


def _exit_code(run) -> int:
    try:
        run()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


class TestOutcomes:
    def test_a_running_pod_is_stopped(
        self, plane: PodConfig, tmp_path: Path, events: list[object], capsys
    ) -> None:
        checkout = _ready_worktree(tmp_path / "wts", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(checkout)})
        _down(plane, events)
        assert _document(capsys) == {
            "name": "demo",
            "outcome": cli_down.STOPPED,
            "pin": read_json.PIN_PINNED,
            "checkout": str(checkout),
            "was_up": True,
            "had_home": False,
            "refused": None,
            "error": None,
        }
        assert events == ["lock", "pin", "stop", "unlock"] + [
            ("pod.down", "allowed", "name=demo was_up=True", "")
        ]
        assert not plane.env_file("demo").exists()

    def test_a_held_env_file_is_removed_once_the_hold_ends(
        self,
        plane: PodConfig,
        tmp_path: Path,
        events: list[object],
        monkeypatch: pytest.MonkeyPatch,
        capsys,
    ) -> None:
        checkout = _ready_worktree(tmp_path / "wts", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(checkout)})
        env_file = plane.env_file("demo")
        real_unlink = os.unlink
        faults: list[object] = []

        def held_unlink(path, *args, **kwargs) -> None:
            if Path(path) == env_file and len(faults) < 2:
                faults.append(path)
                exc = PermissionError(13, "The process cannot access the file", str(path))
                setattr(exc, "winerror", 32)
                raise exc
            real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(platform_compat_files, "_RMTREE_BACKOFF_SECONDS", 0)
        monkeypatch.setattr(os, "unlink", held_unlink)
        _down(plane, events)
        assert _document(capsys)["outcome"] == cli_down.STOPPED
        assert len(faults) == 2
        assert not env_file.exists()
        assert events[-1] == ("pod.down", "allowed", "name=demo was_up=True", "")

    def test_a_home_left_behind_is_reclaimed(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, events: list[object], capsys
    ) -> None:
        monkeypatch.setattr(rt, "is_active", lambda cfg, n: False)
        plane.home_dir("demo").mkdir(parents=True)
        _down(plane, events)
        doc = _document(capsys)
        assert (doc["outcome"], doc["was_up"], doc["had_home"]) == (
            cli_down.RECLAIMED,
            False,
            True,
        )
        assert (doc["pin"], doc["checkout"], doc["error"]) == (read_json.PIN_ABSENT, None, None)

    def test_a_name_with_nothing_left_is_reclaimed(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, events: list[object], capsys
    ) -> None:
        monkeypatch.setattr(rt, "is_active", lambda cfg, n: False)
        _down(plane, events)
        doc = _document(capsys)
        assert (doc["outcome"], doc["was_up"], doc["had_home"]) == (
            cli_down.RECLAIMED,
            False,
            False,
        )

    def test_a_name_claimed_mid_teardown_is_handed_over(
        self, plane: PodConfig, tmp_path: Path, stop: _Stop, events: list[object], capsys
    ) -> None:
        """The new pod's pin stays, and the exit says this was not a finished teardown."""
        theirs = _ready_worktree(tmp_path / "new-clone", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(theirs)})
        before = plane.env_file("demo").read_bytes()
        stop.result = _cp(stdout=rt.RECLAIMED_MARKER)
        assert _exit_code(lambda: _down(plane, events)) == 1
        captured = capsys.readouterr()
        doc = json.loads(captured.out)
        assert (doc["outcome"], doc["refused"], doc["was_up"]) == (
            cli_down.HANDED_OVER,
            None,
            True,
        )
        assert "a new pod claimed the name" in doc["error"]
        assert "reclaimed by a new pod" in captured.err
        assert events == [
            "lock",
            "pin",
            "stop",
            ("pod.down", "allowed", "name=demo was_up=True reclaimed=1", ""),
            "unlock",
        ]
        assert plane.env_file("demo").read_bytes() == before

    def test_the_text_form_of_a_hand_over_is_unchanged(
        self, plane: PodConfig, stop: _Stop, events: list[object], capsys
    ) -> None:
        stop.result = _cp(stdout=rt.RECLAIMED_MARKER)
        assert _exit_code(lambda: _down(plane, events, json_out=False)) == 0
        assert capsys.readouterr().out == (
            "pod 'demo' stopped — the name was immediately reclaimed by a new pod, whose "
            "state was left untouched\n"
        )

    def test_a_stop_that_fails_is_failed_and_keeps_the_pin(
        self, plane: PodConfig, tmp_path: Path, stop: _Stop, events: list[object], capsys
    ) -> None:
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(tmp_path / "co")})
        stop.result = _cp(returncode=1, stderr="its isolated HOME is still there")
        assert _exit_code(lambda: _down(plane, events)) == 1
        captured = capsys.readouterr()
        doc = json.loads(captured.out)
        assert (doc["outcome"], doc["refused"], doc["was_up"], doc["error"]) == (
            cli_down.FAILED,
            None,
            True,
            "its isolated HOME is still there",
        )
        assert "pod: stopping pod demo failed: its isolated HOME is still there" in captured.err
        assert ("pod.down", "failure", "name=demo", "stop rc=1") in events
        assert plane.env_file("demo").exists()

    def test_a_silent_failed_stop_names_its_return_code(
        self, plane: PodConfig, stop: _Stop, events: list[object], capsys
    ) -> None:
        stop.result = _cp(returncode=3)
        assert _exit_code(lambda: _down(plane, events)) == 1
        assert json.loads(capsys.readouterr().out)["error"] == "stop rc=3"


class TestTheTeardownsOwnOutput:
    """``stop_pod`` and ``cleanup_home`` print diagnostics to stdout. Under ``--json``
    they go to stderr, kept and never parsed, so stdout is the one object whatever the
    teardown printed; the text form prints them where it always has."""

    _NOISE = "pod cleanup did not fully remove /x: still present"

    @pytest.mark.parametrize(
        ("result", "code", "outcome"),
        [(_cp(returncode=1, stderr="teardown incomplete"), 1, cli_down.FAILED), (_cp(), 0, None)],
        ids=["failed", "stopped"],
    )
    def test_json_keeps_stdout_for_the_object(
        self,
        plane: PodConfig,
        stop: _Stop,
        events: list[object],
        capsys,
        result: object,
        code: int,
        outcome: str | None,
    ) -> None:
        stop.prints, stop.result = self._NOISE, result
        assert _exit_code(lambda: _down(plane, events)) == code
        captured = capsys.readouterr()
        doc = _document_of(captured.out)
        assert doc["outcome"] == (outcome or cli_down.STOPPED)
        assert self._NOISE in captured.err

    def test_a_stop_that_raises_still_shows_what_it_printed(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, events: list[object], capsys
    ) -> None:
        def _stop(cfg: PodConfig, name: str) -> object:
            print(self._NOISE)
            raise rt.PodError("the user manager did not answer")

        monkeypatch.setattr(rt, "stop_pod", _stop)
        with pytest.raises(rt.PodError):
            _down(plane, events)
        captured = capsys.readouterr()
        assert captured.out == ""
        assert self._NOISE in captured.err

    def test_the_text_form_prints_them_on_stdout(
        self, plane: PodConfig, stop: _Stop, events: list[object], capsys
    ) -> None:
        stop.prints = self._NOISE
        _down(plane, events, json_out=False)
        out = capsys.readouterr().out
        assert out.startswith(self._NOISE + "\n") and "stopped" in out


class TestTheLinuxNoOpStop:
    """A failed stop of a name that was not running and left no home: the text form
    keeps calling it nothing to stop, and ``--json`` reports it as ``failed``."""

    @pytest.fixture
    def not_loaded(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, stop: _Stop, tmp_path: Path
    ) -> PodConfig:
        monkeypatch.setattr(rt, "is_active", lambda cfg, n: False)
        stop.result = _cp(returncode=5, stderr="Unit kirocrew-pod@demo.service not loaded.")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(tmp_path / "co")})
        return plane

    def test_json_reports_failed_and_leaves_the_pin(
        self, not_loaded: PodConfig, events: list[object], capsys
    ) -> None:
        assert _exit_code(lambda: _down(not_loaded, events)) == 1
        doc = json.loads(capsys.readouterr().out)
        assert (doc["outcome"], doc["was_up"], doc["had_home"], doc["refused"]) == (
            cli_down.FAILED,
            False,
            False,
            None,
        )
        assert doc["error"] == "Unit kirocrew-pod@demo.service not loaded."
        assert ("pod.down", "failure", "name=demo", "stop rc=5") in events
        assert not_loaded.env_file("demo").exists()

    def test_the_text_form_is_unchanged(
        self, not_loaded: PodConfig, events: list[object], capsys
    ) -> None:
        assert _exit_code(lambda: _down(not_loaded, events, json_out=False)) == 0
        captured = capsys.readouterr()
        assert captured.out == "pod 'demo' was not running (nothing to stop)\n"
        assert captured.err == ""
        assert events[-1] == ("pod.down", "allowed", "name=demo was_up=False", "")
        assert "pin" not in events
        assert not not_loaded.env_file("demo").exists()


class TestExpectCheckout:
    def test_another_checkout_refuses_with_its_guard_named(
        self, plane: PodConfig, tmp_path: Path, events: list[object], capsys
    ) -> None:
        ours = _ready_worktree(tmp_path / "wts", "demo")
        theirs = _ready_worktree(tmp_path / "other-clone", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(theirs)})
        before = plane.env_file("demo").read_bytes()
        assert _exit_code(lambda: _down(plane, events, expect=str(ours))) == 1
        captured = capsys.readouterr()
        assert json.loads(captured.out) == {
            "name": "demo",
            "outcome": cli_down.FAILED,
            "pin": read_json.PIN_PINNED,
            "checkout": str(theirs),
            "was_up": None,
            "had_home": None,
            "refused": cli_down.EXPECT_CHECKOUT,
            "error": "the pod is pinned to another checkout",
        }
        assert "pod: demo: the pod is pinned to another checkout; nothing was stopped" in (
            captured.err
        )
        # One pin read serves the compare and the object.
        assert events == [
            "lock",
            "pin",
            ("pod.down", "denied", "name=demo", "the pod is pinned to another checkout"),
            "unlock",
        ]
        assert plane.env_file("demo").read_bytes() == before

    def test_the_same_checkout_is_stopped(
        self, plane: PodConfig, tmp_path: Path, events: list[object], capsys
    ) -> None:
        ours = _ready_worktree(tmp_path / "wts", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(ours)})
        _down(plane, events, expect=str(ours))
        assert _document(capsys)["outcome"] == cli_down.STOPPED
        assert events[:4] == ["lock", "pin", "stop", "unlock"]


class TestExpectMissing:
    def test_a_checkout_still_on_disk_refuses_and_stops_nothing(
        self, plane: PodConfig, tmp_path: Path, events: list[object], capsys
    ) -> None:
        ours = _ready_worktree(tmp_path / "wts", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(ours)})
        before = plane.env_file("demo").read_bytes()
        code = _exit_code(lambda: _down(plane, events, expect=str(ours), expect_missing=True))
        assert code == 1
        captured = capsys.readouterr()
        doc = json.loads(captured.out)
        assert (doc["outcome"], doc["refused"], doc["error"]) == (
            cli_down.FAILED,
            cli_down.EXPECT_MISSING,
            "the expected checkout is still on disk",
        )
        assert (doc["was_up"], doc["had_home"]) == (None, None)
        reason = "the expected checkout is still on disk"
        assert f"pod: demo: {reason}; nothing was stopped" in captured.err
        assert events == [
            "lock",
            "pin",
            "missing",
            ("pod.down", "denied", "name=demo", reason),
            "unlock",
        ]
        assert plane.env_file("demo").read_bytes() == before

    def test_the_text_form_refuses_the_same_way(
        self, plane: PodConfig, tmp_path: Path, events: list[object], capsys
    ) -> None:
        ours = _ready_worktree(tmp_path / "wts", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(ours)})
        run = lambda: _down(  # noqa: E731
            plane, events, json_out=False, expect=str(ours), expect_missing=True
        )
        assert _exit_code(run) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "the expected checkout is still on disk; nothing was stopped" in captured.err
        assert "stop" not in events

    def test_a_checkout_that_is_gone_is_stopped(
        self, plane: PodConfig, tmp_path: Path, events: list[object], capsys
    ) -> None:
        """Both guards pass under the lock, in order, before the stop."""
        gone = tmp_path / "wts" / "demo"
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(gone)})
        _down(plane, events, expect=str(gone), expect_missing=True)
        doc = _document(capsys)
        assert (doc["outcome"], doc["refused"], doc["checkout"]) == (
            cli_down.STOPPED,
            None,
            str(gone),
        )
        assert events[:5] == ["lock", "pin", "missing", "stop", "unlock"]
        assert not plane.env_file("demo").exists()

    def test_the_pin_compare_decides_first(
        self, plane: PodConfig, tmp_path: Path, events: list[object], capsys
    ) -> None:
        """A pin naming another checkout refuses as that, and the path is never looked at."""
        ours = _ready_worktree(tmp_path / "wts", "demo")
        theirs = _ready_worktree(tmp_path / "other-clone", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(theirs)})
        code = _exit_code(lambda: _down(plane, events, expect=str(ours), expect_missing=True))
        assert code == 1
        assert json.loads(capsys.readouterr().out)["refused"] == cli_down.EXPECT_CHECKOUT
        assert "missing" not in events and "stop" not in events

    def test_without_expect_checkout_it_is_a_usage_error(
        self, plane: PodConfig, events: list[object], capsys
    ) -> None:
        assert _exit_code(lambda: _down(plane, events, expect_missing=True)) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "--expect-missing needs --expect-checkout PATH" in captured.err
        assert events == []

    @requires_symlinks
    def test_a_dangling_link_at_the_path_is_present(self, tmp_path: Path) -> None:
        link = tmp_path / "demo"
        link.symlink_to(tmp_path / "nowhere")
        assert cli_down.missing_refusal(str(link)) == "the expected checkout is still on disk"

    @requires_symlinks
    @pytest.mark.skipif(
        not platform_compat.IS_POSIX, reason="POSIX resolves a link before . and .."
    )
    @pytest.mark.parametrize("suffix", ["/", "//", "/.", "/./"])
    def test_a_dangling_link_spelled_to_be_followed_is_present(
        self, tmp_path: Path, suffix: str
    ) -> None:
        """A trailing separator or ``.`` makes the system follow the link, which the
        spelled path alone would read as gone; its last name still holds the link.
        ``os.lstat`` on the string, since ``Path`` would drop the suffix."""
        link = tmp_path / "demo"
        link.symlink_to(tmp_path / "nowhere")
        spelled = str(link) + suffix
        with pytest.raises((FileNotFoundError, NotADirectoryError)):
            os.lstat(spelled)
        assert cli_down.missing_refusal(spelled) == "the expected checkout is still on disk"

    @requires_symlinks
    @pytest.mark.skipif(
        not platform_compat.IS_POSIX, reason="POSIX resolves a link before . and .."
    )
    def test_a_dotdot_after_a_link_is_judged_where_it_really_leads(self, tmp_path: Path) -> None:
        """``link/../demo`` reaches the link target's sibling, which is on disk, while its
        lexical form names a path that is not: either answering is present."""
        (tmp_path / "far" / "dir").mkdir(parents=True)
        (tmp_path / "far" / "demo").mkdir()
        (tmp_path / "near").mkdir()
        (tmp_path / "near" / "link").symlink_to(tmp_path / "far" / "dir")
        spelled = str(tmp_path / "near" / "link" / ".." / "demo")
        assert not (tmp_path / "near" / "demo").exists()
        assert cli_down.missing_refusal(spelled) == "the expected checkout is still on disk"

    def test_a_trailing_separator_on_a_gone_path_is_still_absent(self, tmp_path: Path) -> None:
        assert cli_down.missing_refusal(str(tmp_path / "gone") + "/") is None

    def test_a_path_whose_parent_is_gone_is_absent(self, tmp_path: Path) -> None:
        assert cli_down.missing_refusal(str(tmp_path / "nothing" / "demo")) is None

    @pytest.mark.skipif(not platform_compat.IS_POSIX, reason="ENOTDIR is the POSIX answer")
    def test_a_path_under_a_file_is_absent(self, tmp_path: Path) -> None:
        afile = tmp_path / "afile"
        afile.write_text("x", encoding="utf-8")
        assert cli_down.missing_refusal(str(afile / "demo")) is None

    def test_a_path_that_cannot_be_looked_at_refuses(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _denied(path: str) -> object:
            raise PermissionError(13, "Permission denied", path)

        monkeypatch.setattr(cli_down, "os", types.SimpleNamespace(lstat=_denied, path=os.path))
        assert cli_down.missing_refusal("/locked/demo") == (
            "cannot tell whether the expected checkout is on disk (Permission denied)"
        )

    def test_an_empty_path_refuses(self) -> None:
        assert cli_down.missing_refusal("") == "no checkout was named to expect"


@pytest.mark.parametrize(
    ("active", "result", "code", "outcome"),
    [
        (True, _cp(), 0, cli_down.STOPPED),
        (False, _cp(), 0, cli_down.RECLAIMED),
        (True, _cp(stdout=rt.RECLAIMED_MARKER), 1, cli_down.HANDED_OVER),
        (True, _cp(returncode=1, stderr="x"), 1, cli_down.FAILED),
        (False, _cp(returncode=5, stderr="x"), 1, cli_down.FAILED),
    ],
)
def test_the_exit_status_is_zero_for_a_finished_teardown_only(
    plane: PodConfig,
    monkeypatch: pytest.MonkeyPatch,
    stop: _Stop,
    events: list[object],
    capsys,
    active: bool,
    result: object,
    code: int,
    outcome: str,
) -> None:
    monkeypatch.setattr(rt, "is_active", lambda cfg, n: active)
    stop.result = result
    assert _exit_code(lambda: _down(plane, events)) == code
    doc = json.loads(capsys.readouterr().out)
    assert set(doc) == _KEYS and doc["outcome"] == outcome
    assert (code == 0) == (doc["outcome"] in (cli_down.STOPPED, cli_down.RECLAIMED))


def test_the_parser_takes_both_flags() -> None:
    from kiro_crew import cli_parser_admin

    parser = argparse.ArgumentParser()
    cli_parser_admin.register_pod_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(
        ["pod", "down", "demo", "--expect-checkout", "/w/demo", "--expect-missing", "--json"]
    )
    assert (args.expect_checkout, args.expect_missing, args.json) == ("/w/demo", True, True)
    bare = parser.parse_args(["pod", "down", "demo"])
    assert (bare.expect_checkout, bare.expect_missing, bare.json) == (None, False, False)
