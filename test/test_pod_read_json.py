"""The facts ``pod status --json`` names, and the identity on each ``pod ls --json`` row.

An app that drives the pod CLI must be able to refuse an action on a pod that is not
pinned to the checkout it means without reading the pods directory itself, so the pin
read is fail-closed: only a missing env file is ``absent``, and every file that cannot be
read positively is ``unreadable``, names no checkout and writes one denial row. The same
app must tell "no pod can start on this host" from "could not ask", so ``backend_present``
is ``false`` only for the backend gate's proof of absence. The fixtures come from
``pod_helpers.py``.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
)

from kiro_crew import platform_compat
from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import provision as prov
from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig


@pytest.fixture
def plane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    """A pod plane under *tmp_path* with every service-manager probe answered."""
    monkeypatch.setenv("KIROCREW_POD_WORKTREES_ROOT", str(tmp_path / "wts"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setattr(rt, "_git_worktrees", lambda ref: {})
    monkeypatch.setattr(rt, "require_backend", lambda: None)
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    monkeypatch.setattr(rt, "is_active", lambda cfg, n: False)
    monkeypatch.setattr(rt, "health", lambda cfg, n, p: 0)
    cfg = PodConfig.load()
    cfg.pods_dir.mkdir(parents=True)
    return cfg


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str, str]]:
    rows: list[tuple[str, str, str, str]] = []
    monkeypatch.setattr(
        pod_cli,
        "_audit",
        lambda op, outcome, resources="", error="": rows.append((op, outcome, resources, error)),
    )
    return rows


def _status(cfg: PodConfig, capsys: pytest.CaptureFixture, name: str = "demo") -> dict:
    pod_cli._status(cfg, argparse.Namespace(name=name, json=True))
    return json.loads(capsys.readouterr().out)


class TestPin:
    def test_no_env_file_is_absent(self, plane: PodConfig, capsys, audits) -> None:
        row = _status(plane, capsys)
        assert (row["pin"], row["checkout"]) == (read_json.PIN_ABSENT, None)
        assert audits == []

    def test_a_pinned_checkout_is_named_as_boot_expands_it(
        self, plane: PodConfig, tmp_path: Path, capsys, audits
    ) -> None:
        checkout = _ready_worktree(tmp_path / "wts", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(checkout), "MEMORY": "8G"})
        row = _status(plane, capsys)
        assert (row["pin"], row["checkout"]) == (read_json.PIN_PINNED, str(checkout))
        assert audits == []

    def test_an_env_file_without_a_checkout_is_unset(
        self, plane: PodConfig, capsys, audits
    ) -> None:
        rt.write_env_file(plane, "demo", {"MEMORY": "8G"})
        row = _status(plane, capsys)
        assert (row["pin"], row["checkout"]) == (read_json.PIN_UNSET, None)
        assert audits == []

    def test_a_hardlinked_env_file_is_unreadable_and_audited(
        self, plane: PodConfig, tmp_path: Path, capsys, audits
    ) -> None:
        """Two names on one inode: the pin could be another file's bytes."""
        other = tmp_path / "other.env"
        other.write_text(f"CHECKOUT='{tmp_path}'\n", encoding="utf-8")
        os.link(other, plane.env_file("demo"))
        row = _status(plane, capsys)
        assert (row["pin"], row["checkout"], row["build"]) == (
            read_json.PIN_UNREADABLE,
            None,
            None,
        )
        assert audits == [("pod.status", "denied", "name=demo", "checkout pin unreadable")]

    def test_a_symlinked_env_file_is_unreadable_and_audited(
        self, plane: PodConfig, tmp_path: Path, capsys, audits
    ) -> None:
        """The pods directory is agent-writable: a link there must never name a checkout."""
        target = tmp_path / "planted.env"
        target.write_text(f"CHECKOUT='{tmp_path}'\n", encoding="utf-8")
        plane.env_file("demo").symlink_to(target)
        row = _status(plane, capsys)
        assert (row["pin"], row["checkout"], row["build"]) == (
            read_json.PIN_UNREADABLE,
            None,
            None,
        )
        assert audits == [("pod.status", "denied", "name=demo", "checkout pin unreadable")]

    def test_a_symlink_to_another_pod_env_file_is_unreadable_and_audited(
        self, plane: PodConfig, tmp_path: Path, capsys, audits
    ) -> None:
        """A link whose target is a plain one-link file inside the pods directory is refused too.

        Resolving the name before the no-follow open would land on the target, which
        passes every other check, and name another pod's checkout as this one's pin.
        """
        rt.write_env_file(plane, "other", {"CHECKOUT": str(tmp_path / "elsewhere")})
        plane.env_file("demo").symlink_to(plane.env_file("other"))
        row = _status(plane, capsys)
        assert (row["pin"], row["checkout"], row["build"]) == (
            read_json.PIN_UNREADABLE,
            None,
            None,
        )
        assert audits == [("pod.status", "denied", "name=demo", "checkout pin unreadable")]

    def test_a_directory_at_the_env_file_is_unreadable(
        self, plane: PodConfig, capsys, audits
    ) -> None:
        plane.env_file("demo").mkdir()
        assert _status(plane, capsys)["pin"] == read_json.PIN_UNREADABLE
        assert [a[1] for a in audits] == ["denied"]

    def test_an_env_file_that_does_not_decode_is_unreadable(self, plane: PodConfig, capsys) -> None:
        """The pin read names no checkout; the verb itself already refuses such a file.

        ``pod status`` reads the pod's limits from the same file before the pin, and that
        read raises for a wide encoding, so no document is printed at all.
        """
        plane.env_file("demo").write_bytes("CHECKOUT=/x\n".encode("utf-16"))
        assert read_json.pin(plane, "demo") == {
            "pin": read_json.PIN_UNREADABLE,
            "checkout": None,
        }
        with pytest.raises(rt.PodError, match="UTF-16"):
            pod_cli._status(plane, argparse.Namespace(name="demo", json=True))
        assert capsys.readouterr().out == ""

    def test_an_env_file_over_the_cap_is_unreadable(self, plane: PodConfig, capsys, audits) -> None:
        plane.env_file("demo").write_bytes(b"#" * (read_json._PIN_MAX_BYTES + 1))
        assert _status(plane, capsys)["pin"] == read_json.PIN_UNREADABLE

    @pytest.mark.parametrize("error", [PermissionError("denied"), OSError("io")])
    def test_an_open_that_fails_is_unreadable_not_absent(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, error: OSError
    ) -> None:
        """Only FileNotFoundError says the file is missing; any other open error is unknown."""
        rt.write_env_file(plane, "demo", {"CHECKOUT": "/x"})

        def _fail(path: object, **k: object) -> int:
            raise error

        monkeypatch.setattr(platform_compat, "open_file_no_reparse", _fail)
        assert read_json.pin(plane, "demo") == {
            "pin": read_json.PIN_UNREADABLE,
            "checkout": None,
        }

    def test_the_open_is_the_no_reparse_open_of_the_name(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The leaf is opened at its own name, never at a resolved path."""
        rt.write_env_file(plane, "demo", {"CHECKOUT": "/x"})
        real = platform_compat.open_file_no_reparse
        seen: list[tuple[str, dict[str, object]]] = []

        def _record(path: object, **k: object) -> int:
            seen.append((str(path), k))
            return real(path, **k)

        monkeypatch.setattr(platform_compat, "open_file_no_reparse", _record)
        assert read_json.pin(plane, "demo")["pin"] == read_json.PIN_PINNED
        assert seen == [(str(plane.env_file("demo")), {"nonblocking": True, "links_only": True})]

    def test_a_quoted_checkout_keeps_a_space_it_ends_in(
        self, plane: PodConfig, tmp_path: Path
    ) -> None:
        """The value as the parser leaves it, which is what boot reads."""
        checkout = f"{tmp_path / 'demo'} "
        rt.write_env_file(plane, "demo", {"CHECKOUT": checkout})
        assert read_json.pin(plane, "demo") == {
            "pin": read_json.PIN_PINNED,
            "checkout": checkout,
        }

    def test_a_checkout_that_cannot_be_expanded_is_unreadable(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A ``~user`` naming no account raises from ``expanduser``; it names no checkout."""
        rt.write_env_file(plane, "demo", {"CHECKOUT": "~no-such-account/x"})

        def _no_home(self: Path) -> Path:
            raise RuntimeError("Could not determine home directory.")

        monkeypatch.setattr(read_json.Path, "expanduser", _no_home)
        assert read_json.pin(plane, "demo") == {
            "pin": read_json.PIN_UNREADABLE,
            "checkout": None,
        }


class TestBuild:
    def test_the_pinned_checkout_reports_its_venv_and_dist(
        self, plane: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, audits
    ) -> None:
        checkout = _ready_worktree(tmp_path / "wts", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(checkout)})
        monkeypatch.setattr(
            prov, "has_venv", lambda co, require_stamp=True: co == checkout and not require_stamp
        )
        monkeypatch.setattr(prov, "has_dist", lambda co: co == checkout)
        assert _status(plane, capsys)["build"] == {
            "checkout": str(checkout),
            "venv": False,
            "venv_present": True,
            "dist": True,
        }

    def test_an_unpinned_name_resolves_without_the_pin(
        self, plane: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The pin was already read strictly; the fail-open re-read must not stand in."""
        checkout = _ready_worktree(tmp_path / "wts", "demo")
        calls: list[bool] = []

        def _resolve(cfg: PodConfig, name: str, *, cwd: Path | None = None, use_pin: bool = True):
            calls.append(use_pin)
            return checkout

        monkeypatch.setattr(rt, "resolve_checkout", _resolve)
        monkeypatch.setattr(prov, "has_venv", lambda co, require_stamp=True: True)
        monkeypatch.setattr(prov, "has_dist", lambda co: True)
        doc = read_json.build(plane, "demo", read_json.pin(plane, "demo"))
        assert doc is not None and doc["checkout"] == str(checkout)
        assert calls == [False]

    def test_a_pinned_checkout_that_is_gone_resolves_as_up_would(
        self, plane: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fallback = _ready_worktree(tmp_path / "wts", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(tmp_path / "gone")})
        monkeypatch.setattr(
            rt, "resolve_checkout", lambda cfg, name, *, cwd=None, use_pin=True: fallback
        )
        monkeypatch.setattr(prov, "has_venv", lambda co, require_stamp=True: False)
        monkeypatch.setattr(prov, "has_dist", lambda co: False)
        doc = read_json.build(plane, "demo", read_json.pin(plane, "demo"))
        assert doc == {
            "checkout": str(fallback),
            "venv": False,
            "venv_present": False,
            "dist": False,
        }

    def test_a_pinned_checkout_that_cannot_be_stated_prints_the_document(
        self, plane: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, audits
    ) -> None:
        """A pin under a folder the CLI cannot search is ``build: null``, not a traceback."""
        unsearchable = tmp_path / "locked" / "demo"
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(unsearchable)})
        real_is_dir = Path.is_dir

        def _is_dir(self: Path) -> bool:
            if self == unsearchable:
                raise PermissionError(13, "Permission denied", str(self))
            return real_is_dir(self)

        monkeypatch.setattr(read_json.Path, "is_dir", _is_dir)
        row = _status(plane, capsys)
        assert (row["pin"], row["checkout"], row["build"]) == (
            read_json.PIN_PINNED,
            str(unsearchable),
            None,
        )

    def test_no_checkout_is_null(self, plane: PodConfig, capsys, audits) -> None:
        assert _status(plane, capsys, name="nowhere")["build"] is None

    def test_an_unreadable_pin_guesses_no_checkout(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            rt,
            "resolve_checkout",
            lambda *a, **k: pytest.fail("no checkout past an unreadable pin"),
        )
        unreadable = {"pin": read_json.PIN_UNREADABLE, "checkout": None}
        assert read_json.build(plane, "demo", unreadable) is None

    def test_a_probe_that_fails_is_null(
        self, plane: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        checkout = _ready_worktree(tmp_path / "wts", "demo")
        rt.write_env_file(plane, "demo", {"CHECKOUT": str(checkout)})

        def _fail(co: Path) -> bool:
            raise OSError("unreadable tree")

        monkeypatch.setattr(prov, "has_dist", _fail)
        assert read_json.build(plane, "demo", read_json.pin(plane, "demo")) is None


class TestBackendPresent:
    """``backend_present``: the backend gate's answer, read on every host by the JSON form."""

    @pytest.mark.parametrize("host", ["linux", "macos", "windows"])
    def test_a_gate_that_passes_is_present(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys, host: str
    ) -> None:
        asked: list[str] = []
        monkeypatch.setattr(rt, "IS_LINUX", host == "linux")
        monkeypatch.setattr(rt, "IS_MACOS", host == "macos")
        monkeypatch.setattr(rt, "IS_WINDOWS", host == "windows")
        monkeypatch.setattr(rt, "require_backend", lambda: asked.append("gate"))
        row = _status(plane, capsys)
        assert (row["backend_present"], row["status"]) == (True, "down")
        assert asked == ["gate"]

    @pytest.mark.parametrize("host", ["linux", "macos", "windows"])
    def test_a_proven_absence_is_named_and_the_pod_still_asked(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys, host: str
    ) -> None:
        """An absence says no pod can start here; whether one runs is still read."""

        def _absent() -> None:
            raise rt.PodBackendAbsent("no user service manager on this host")

        asked: list[str] = []
        monkeypatch.setattr(rt, "IS_LINUX", host == "linux")
        monkeypatch.setattr(rt, "IS_MACOS", host == "macos")
        monkeypatch.setattr(rt, "IS_WINDOWS", host == "windows")
        monkeypatch.setattr(rt, "require_backend", _absent)
        monkeypatch.setattr(rt, "is_active", lambda cfg, n: bool(asked.append(n)))
        monkeypatch.setattr(rt, "health", lambda *a: pytest.fail("probed a port"))
        row = _status(plane, capsys)
        assert (row["backend_present"], row["status"], row["health"]) == (False, "down", 0)
        assert asked == ["demo"]
        assert (row["name"], row["home"]) == ("demo", str(plane.home_dir("demo")))

    def test_a_pod_running_past_a_refused_task_reads_up(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """Task Scheduler refusing a new task stops no pod it already runs."""

        def _refused() -> None:
            raise rt.PodBackendAbsent("Task Scheduler refused to create this user's task")

        monkeypatch.setattr(rt, "IS_LINUX", False)
        monkeypatch.setattr(rt, "IS_WINDOWS", True)
        monkeypatch.setattr(rt, "require_backend", _refused)
        monkeypatch.setattr(rt, "is_active", lambda cfg, n: True)
        monkeypatch.setattr(rt, "health", lambda cfg, n, p: 200)
        row = _status(plane, capsys)
        assert (row["backend_present"], row["status"], row["health"]) == (False, "up", 200)

    def test_a_liveness_read_that_needs_the_absent_backend_is_down(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """systemd's unit read needs the user bus, and with none no unit of it runs."""

        def _absent(*_a: object) -> bool:
            raise rt.PodBackendAbsent("no user session bus")

        monkeypatch.setattr(rt, "require_backend", lambda: _absent())
        monkeypatch.setattr(rt, "is_active", _absent)
        monkeypatch.setattr(rt, "health", lambda *a: pytest.fail("probed a port"))
        row = _status(plane, capsys)
        assert (row["backend_present"], row["status"], row["health"]) == (False, "down", 0)
        assert read_json.running(plane, "demo") is False

    def test_any_other_refusal_is_still_a_refusal(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """A probe that did not answer proves nothing, so it never reads as absent."""

        def _unanswered() -> None:
            raise rt.PodError("the user manager did not answer")

        monkeypatch.setattr(rt, "require_backend", _unanswered)
        with pytest.raises(rt.PodError, match="did not answer"):
            pod_cli._status(plane, argparse.Namespace(name="demo", json=True))
        assert capsys.readouterr().out == ""

    def test_the_helper_is_the_gates_answer(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(rt, "require_backend", lambda: None)
        assert read_json.backend_present() is True

        def _absent() -> None:
            raise rt.PodBackendAbsent("absent")

        monkeypatch.setattr(rt, "require_backend", _absent)
        assert read_json.backend_present() is False

    def test_the_text_status_off_linux_asks_no_gate(
        self, plane: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        """The one-line form gates on Linux only; elsewhere it asks the unit directly."""
        monkeypatch.setattr(rt, "IS_LINUX", False)
        monkeypatch.setattr(rt, "IS_MACOS", True)
        monkeypatch.setattr(rt, "require_backend", lambda: pytest.fail("text status gated"))
        pod_cli._status(plane, argparse.Namespace(name="demo", json=False))
        assert capsys.readouterr().out.startswith("demo: down")


def test_the_text_status_reads_no_pin(
    plane: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys, audits
) -> None:
    """The one-line form is unchanged: only --json reads and reports the pin."""
    monkeypatch.setattr(read_json, "pin", lambda *a: pytest.fail("text status read the pin"))
    pod_cli._status(plane, argparse.Namespace(name="demo", json=False))
    assert capsys.readouterr().out.startswith("demo: down")


def test_each_ls_row_names_its_unit_and_home(
    plane: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(rt, "active_names", lambda cfg: {"alpha", "beta"})
    pod_cli._ls(plane, argparse.Namespace(json=True))
    rows = json.loads(capsys.readouterr().out)
    assert [(r["name"], r["unit"], r["home"]) for r in rows] == [
        (n, rt.pod_unit(plane, n), str(plane.home_dir(n))) for n in ("alpha", "beta")
    ]
