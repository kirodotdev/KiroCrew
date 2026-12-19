"""Dependency preflight — reports rather than repairs.

The interesting behaviour is entirely in the failure shapes: ``gh`` present but not
logged in must be distinguishable from ``gh`` absent (the first is a `gh auth login`,
the second an install), and only ``ruff`` may ever be installed — never a system-wide
install and never an authenticated CLI.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import deps


def _stub_bin(name: str) -> str:
    """An absolute ``which``-style stub path that is valid on every platform.

    Absolute because the PATH-hijack guards refuse a relative binary path, and with a
    directory component because some call sites take ``Path(x).name`` -- a bare name
    would make that assertion vacuous. Rooted at ``tempfile.gettempdir()``, the
    portable root the cross-platform gate recommends, rather than a ``/usr/bin``
    literal that does not exist on Windows. Nothing is created or executed here.
    """
    return str(Path(tempfile.gettempdir()) / "stub-bin" / name)


def _proc(returncode: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["x"], returncode=returncode, stdout="", stderr=stderr)


@pytest.fixture
def which(monkeypatch: pytest.MonkeyPatch):
    """Control what is 'on PATH' for one test."""
    table: dict[str, str] = {}

    def _fake(binary: str) -> str | None:
        # Windows asks by full PATH-entry path, so key on the name alone.
        return table.get(os.path.basename(binary))

    monkeypatch.setattr(deps.shutil, "which", _fake)
    return table


class TestWhich:
    def test_a_found_binary_yields_its_path(self, which: dict[str, str]) -> None:
        which["git"] = _stub_bin("git")
        assert deps._which("git") == _stub_bin("git")

    def test_a_missing_binary_yields_the_empty_string_not_none(self, which: dict[str, str]) -> None:
        """Callers do ``bool(path)`` and put the value straight in ``detail``."""
        assert deps._which("nope") == ""

    @pytest.mark.skipif(sys.platform == "win32", reason="emulates Windows lookup on POSIX")
    def test_windows_skips_the_working_directory(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Windows' bare-name lookup tries the cwd first; only PATH's absolute entries count."""
        cwd, on_path = tmp_path / "cwd", tmp_path / "bin"
        for d in (cwd, on_path):
            d.mkdir()
            (d / "ruff").write_bytes(b"")
            (d / "ruff").chmod(0o755)
        real = shutil.which

        def cwd_first(
            cmd: str, mode: int = os.F_OK | os.X_OK, path: str | None = None
        ) -> str | None:
            if os.path.dirname(cmd):
                return real(cmd, mode)
            return real(cmd, mode, os.pathsep.join([os.curdir, path or os.environ["PATH"]]))

        monkeypatch.chdir(cwd)
        monkeypatch.setenv("PATH", os.pathsep.join(["relative", str(on_path)]))
        monkeypatch.setattr(deps.shutil, "which", cwd_first)
        monkeypatch.setattr(os, "name", "nt")
        assert deps._which("ruff") == str(on_path / "ruff")
        monkeypatch.setenv("PATH", "relative")
        assert deps._which("ruff") == ""
        # Stub the pip launch: nothing installs, and no WindowsPath is built on POSIX.
        monkeypatch.setattr(deps.platform_compat, "isolated_python_argv", lambda *a: ["py", *a])
        monkeypatch.setattr(deps.subprocess, "run", lambda *_a, **_k: _proc(0))
        assert deps.install_deps()["installed"] == ["ruff"]


class TestGlabAuthenticated:
    """glab's login is checked on the target host alone, with the host-pinned env."""

    def test_the_probe_names_the_target_host_and_withholds_the_saas_token(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        which["glab"] = _stub_bin("glab")
        monkeypatch.setenv("GITLAB_TOKEN", "glpat-saas")
        monkeypatch.setenv("GITLAB_HOST", "elsewhere.example")
        seen: dict[str, Any] = {}

        def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            seen["cmd"], seen["env"] = cmd, kwargs.get("env")
            return _proc(0)

        monkeypatch.setattr(deps.subprocess, "run", _run)
        assert deps._glab_authenticated("gitlab.corp.example") == (True, "authenticated")
        assert seen["cmd"] == ["glab", "auth", "status", "--hostname", "gitlab.corp.example"]
        assert seen["env"]["GITLAB_HOST"] == "gitlab.corp.example"
        assert "GITLAB_TOKEN" not in seen["env"]

    @pytest.mark.parametrize(
        ("target_url", "host"),
        [
            ("https://gitlab.example.com:8443/g/p", "gitlab.example.com:8443"),
            ("https://www.gitlab.com/g/p", "gitlab.com"),
            ("https://GitLab.example.com:443/g/p", "gitlab.example.com"),
            ("http://gitlab.example.com/g/p", ""),
        ],
    )
    def test_the_probe_uses_the_host_intake_stores(
        self, target_url: str, host: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A non-443 port is kept and ``www.gitlab.com`` folds to ``gitlab.com``, so an
        authenticated target is not reported as logged out."""
        monkeypatch.setattr(deps, "read_json", lambda *_a: {"target_url": target_url})
        assert deps._configured_host() == host

    def test_a_github_target_never_runs_glab(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        which["glab"] = _stub_bin("glab")
        which["gh"] = _stub_bin("gh")
        monkeypatch.setattr(deps, "_configured_provider", lambda: deps.PROVIDER_GITHUB)
        ran: list[list[str]] = []

        def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            ran.append(cmd)
            return _proc(0)

        monkeypatch.setattr(deps.subprocess, "run", _run)
        report = deps.check_deps()
        assert not [cmd for cmd in ran if cmd and cmd[0] == "glab"]
        assert {d["id"]: d for d in report["deps"]}["glab"]["ok"] is True


class TestGhAuthenticated:
    def test_gh_absent_is_reported_without_running_anything(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _boom(*a: Any, **k: Any) -> Any:  # pragma: no cover - must not be reached
            raise AssertionError("gh must not be executed when it is not on PATH")

        monkeypatch.setattr(deps.subprocess, "run", _boom)
        ok, detail = deps._gh_authenticated()
        assert ok is False
        assert detail == "gh is not on PATH"

    def test_a_live_login_is_authenticated(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        which["gh"] = _stub_bin("gh")
        seen: dict[str, Any] = {}

        def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            seen["cmd"] = cmd
            seen["timeout"] = kwargs.get("timeout")
            return _proc(0)

        monkeypatch.setattr(deps.subprocess, "run", _run)
        assert deps._gh_authenticated() == (True, "authenticated")
        assert seen["cmd"] == ["gh", "auth", "status"]
        assert seen["timeout"] == deps._PROBE_TIMEOUT_S

    def test_present_but_logged_out_points_at_gh_auth_login(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Presence on PATH is not enough — this is the case the probe exists for."""
        which["gh"] = _stub_bin("gh")
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(1))
        ok, detail = deps._gh_authenticated()
        assert ok is False
        assert "gh auth login" in detail

    @pytest.mark.parametrize(
        "exc",
        [OSError("no exec"), subprocess.TimeoutExpired(cmd="gh", timeout=15.0)],
    )
    def test_a_probe_that_cannot_run_degrades_to_not_ok(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch, exc: Exception
    ) -> None:
        which["gh"] = _stub_bin("gh")

        def _run(*a: Any, **k: Any) -> Any:
            raise exc

        monkeypatch.setattr(deps.subprocess, "run", _run)
        ok, detail = deps._gh_authenticated()
        assert ok is False
        assert detail.startswith("could not run gh auth status:")


class TestCheckDeps:
    def test_everything_present_is_ok_with_nothing_blocking(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        which.update(
            {
                "git": _stub_bin("git"),
                "gh": _stub_bin("gh"),
                "glab": _stub_bin("glab"),
                "ruff": _stub_bin("ruff"),
            }
        )
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(0))
        report = deps.check_deps()
        assert report["ok"] is True
        assert report["blocking"] == []
        by_id = {d["id"]: d for d in report["deps"]}
        assert set(by_id) == {"git", "gh", "glab", "pytest", "ruff"}
        assert by_id["git"]["detail"] == _stub_bin("git")
        assert by_id["ruff"]["installable"] is True
        assert by_id["gh"]["installable"] is False
        assert by_id["glab"]["installable"] is False

    def test_a_missing_required_binary_blocks_the_run(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        which["gh"] = _stub_bin("gh")
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(0))
        report = deps.check_deps()
        assert report["ok"] is False
        assert report["blocking"] == ["git"]
        by_id = {d["id"]: d for d in report["deps"]}
        assert by_id["git"]["ok"] is False
        assert by_id["git"]["detail"] == "not found on PATH"

    def test_a_missing_optional_binary_only_narrows_discovery(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        which.update({"git": _stub_bin("git"), "gh": _stub_bin("gh")})
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(0))
        report = deps.check_deps()
        assert report["ok"] is True
        assert report["blocking"] == []
        ruff = next(d for d in report["deps"] if d["id"] == "ruff")
        assert ruff["ok"] is False
        assert ruff["required"] is False
        assert "compile check" in ruff["detail"]

    def test_both_required_entries_can_block_at_once(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With a GitHub target configured, git and gh can block together."""
        monkeypatch.setattr(deps, "_configured_provider", lambda: deps.PROVIDER_GITHUB)
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(0))
        report = deps.check_deps()
        assert report["blocking"] == ["git", "gh"]
        assert report["ok"] is False

    def test_a_gitlab_target_requires_glab_not_gh(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The forge CLI requirement follows the configured target's provider."""
        monkeypatch.setattr(deps, "_configured_provider", lambda: deps.PROVIDER_GITLAB)
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(0))
        report = deps.check_deps()
        assert report["blocking"] == ["git", "glab"]
        by_id = {d["id"]: d for d in report["deps"]}
        assert by_id["gh"]["required"] is False
        assert by_id["glab"]["required"] is True
        assert "glab auth login" in by_id["glab"]["fix"]

    def test_no_configured_target_leaves_both_forge_clis_optional(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Neither CLI can block setup before a repository is connected."""
        which["git"] = _stub_bin("git")
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(0))
        report = deps.check_deps()
        assert report["ok"] is True
        assert report["blocking"] == []
        by_id = {d["id"]: d for d in report["deps"]}
        assert by_id["gh"]["required"] is False
        assert by_id["glab"]["required"] is False


class TestInstallDeps:
    def test_an_already_present_ruff_is_a_no_op(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        which["ruff"] = _stub_bin("ruff")

        def _boom(*a: Any, **k: Any) -> Any:  # pragma: no cover - must not be reached
            raise AssertionError("pip must not run when ruff is already present")

        monkeypatch.setattr(deps.subprocess, "run", _boom)
        assert deps.install_deps() == {
            "ok": True,
            "installed": [],
            "detail": "ruff already present",
        }

    def test_a_successful_install_uses_this_interpreters_pip_only(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import site

        monkeypatch.setattr(site, "ENABLE_USER_SITE", False)
        monkeypatch.setattr(deps.platform_compat, "is_bundled_interpreter", lambda: False)
        seen: dict[str, Any] = {}

        def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            seen["cmd"] = cmd
            return _proc(0)

        monkeypatch.setattr(deps.subprocess, "run", _run)
        assert deps.install_deps() == {
            "ok": True,
            "installed": ["ruff"],
            "detail": "ruff installed",
        }
        assert seen["cmd"] == [
            sys.executable,
            "-s",
            "-m",
            "pip",
            "install",
            "--quiet",
            "ruff",
        ]

    def test_a_pip_failure_reports_the_last_stderr_line(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            deps.subprocess,
            "run",
            lambda *a, **k: _proc(1, stderr="warming up\nERROR: no matching distribution\n"),
        )
        out = deps.install_deps()
        assert out["ok"] is False
        assert out["installed"] == []
        assert out["error"] == "pip failed: ERROR: no matching distribution"

    def test_a_pip_failure_reports_pips_error_not_its_upgrade_notice(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """pip checks for a newer pip after a failed install too, so its last
        lines can be its upgrade notice; the reason is still its ERROR line."""
        error = "ERROR: Could not install packages due to an OSError: [Errno 13] Permission denied"
        stderr = (
            f"{error}\n"
            "\n"
            "[notice] A new release of pip is available: 25.0.1 -> 26.3\n"
            "[notice] To update, run: pip install --upgrade pip\n"
        )
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(1, stderr=stderr))
        assert deps.install_deps() == {
            "ok": False,
            "installed": [],
            "error": f"pip failed: {error}",
        }

    def test_a_pip_failure_reports_its_last_error_line_over_later_detail(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stderr = (
            "ERROR: first error\n"
            "ERROR: Could not find a version that satisfies the requirement ruff\n"
            "    trailing detail\n"
        )
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(1, stderr=stderr))
        assert deps.install_deps()["error"] == (
            "pip failed: ERROR: Could not find a version that satisfies the requirement ruff"
        )

    def test_a_pip_failure_with_no_error_line_reports_its_last_line_before_the_notice(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stderr = (
            "Killed\n"
            "[notice] A new release of pip is available: 25.0.1 -> 26.3\n"
            "[notice] To update, run: pip install --upgrade pip\n"
        )
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(1, stderr=stderr))
        assert deps.install_deps()["error"] == "pip failed: Killed"

    def test_a_pip_failure_with_only_notice_lines_reports_no_notice(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stderr = "[notice] To update, run: pip install --upgrade pip\n"
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(1, stderr=stderr))
        assert deps.install_deps()["error"] == "pip failed: "

    def test_a_pip_failure_with_no_stderr_still_reports_an_error(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An empty stderr must not IndexError."""
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(2, stderr=""))
        out = deps.install_deps()
        assert out["ok"] is False
        assert out["error"] == "pip failed: "

    def test_a_pip_failure_line_is_truncated(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(1, stderr="x" * 500))
        out = deps.install_deps()
        assert out["error"] == "pip failed: " + "x" * 200

    def test_a_pip_failure_does_not_leak_index_credentials_to_the_payload(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The child pip inherits the gateway env, so an authenticated private
        index reaches it; on an auth failure pip echoes the raw request URL —
        token and all — to stderr. That tail line is returned in the handler's
        ``error`` payload, which surfaces in the dashboard, so the token must
        never survive into it.
        """
        token = "s3cr3t-index-token"  # a fake secret, only asserted absent
        stderr = (
            "WARNING: Retrying (Retry(total=0)) after connection broken\n"
            f"ERROR: Could not install ruff from "
            f"https://ci-bot:{token}@pypi.internal.example.com/simple/ruff/\n"
        )
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(1, stderr=stderr))
        out = deps.install_deps()
        assert out["ok"] is False
        assert out["installed"] == []
        assert token not in out["error"]
        assert "[REDACTED" in out["error"]

    def test_a_pip_failure_credential_is_redacted_before_it_is_bounded(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Redact-before-bound invariant: the credential is laid out so the
        200-char bound falls INSIDE the token. Bound-before-redact would keep
        an unredacted token prefix that does not match the credential regex
        — the exact fragment shape the serving route's own redaction pass
        cannot recognise — so this test goes red if the redact and the bound
        are ever reordered.
        """
        token = "TOKENedge9876543210"  # a fake secret, only asserted absent
        userinfo = "https://ci-bot:"
        # Lay the token out to START at index 190 of the tail line, so the
        # 200-char bound cuts ten characters into it.
        pad = "x" * (190 - len("ERROR: ") - len(userinfo))
        line = f"ERROR: {pad}{userinfo}{token}@pypi.internal.example.com/simple/ruff/"
        stderr = f"warming up\n{line}\n"
        # Premise guards: the guarded line must be the tail line the bound is
        # actually applied to, and the token must straddle the boundary — or
        # this test silently stops pinning the invariant.
        assert stderr.strip().splitlines()[-1] == line
        start = line.index(token)
        assert start < 200 < start + len(token)
        monkeypatch.setattr(deps.subprocess, "run", lambda *a, **k: _proc(1, stderr=stderr))
        out = deps.install_deps()
        assert out["ok"] is False
        assert token not in out["error"]
        # The exact fragment a bound-before-redact implementation would leak —
        # everything of the token left of the bound — must be absent too.
        leaked_prefix = token[: 200 - start]
        assert leaked_prefix and leaked_prefix not in out["error"]

    @pytest.mark.parametrize(
        "exc",
        [OSError("no pip"), subprocess.TimeoutExpired(cmd="pip", timeout=300.0)],
    )
    def test_an_install_that_cannot_run_is_reported_not_raised(
        self, which: dict[str, str], monkeypatch: pytest.MonkeyPatch, exc: Exception
    ) -> None:
        def _run(*a: Any, **k: Any) -> Any:
            raise exc

        monkeypatch.setattr(deps.subprocess, "run", _run)
        out = deps.install_deps()
        assert out["ok"] is False
        assert out["installed"] == []
        assert out["error"].startswith("install failed:")
