"""Coverage for the SSM plugin-install plan and the polling/liveness edge paths.

The hint, download plan and installer sequence branch on platform and package manager,
and a wrong branch silently blocks tunnels. Also pins ``run_command`` tolerating an
unparseable mid-poll invocation and ``wait_for_local_port`` refusing a listener that
appeared after the SSM child died.
"""

from __future__ import annotations

import hashlib
import io
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import pytest

from kiro_crew.cloud import aws, ssm
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _stub_bin(name: str) -> str:
    """An absolute ``which``-style stub path that is valid on every platform.

    Absolute because PATH-hijack guards refuse relative paths; with a directory because
    some call sites take ``Path(x).name``. Rooted at ``tempfile.gettempdir()`` for Windows.
    """
    return str(Path(tempfile.gettempdir()) / "stub-bin" / name)


def _system_bin(name: str) -> str:
    """What the trusted lookup answers for a tool in a fixed system folder."""
    return f"/usr/bin/{name}"


class _Resp(io.BytesIO):
    """A ``urlopen`` response: the body, usable as a context manager."""

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        return None


@pytest.fixture
def fake_platform(monkeypatch):
    """Pin platform.system()/machine(), a ``which`` allowlist and the system-folder lookup.

    ``available`` is what ``PATH`` finds; ``trusted`` is what the fixed system folders
    hold. The second is pinned too because a build host can carry a real ``dnf``.
    """

    def _apply(
        system: str,
        machine: str = "x86_64",
        available: tuple[str, ...] = (),
        trusted: tuple[str, ...] = (),
    ) -> None:
        monkeypatch.setattr(ssm.platform, "system", lambda: system)
        monkeypatch.setattr(ssm.platform, "machine", lambda: machine)
        monkeypatch.setattr(
            ssm.shutil,
            "which",
            lambda name: _stub_bin(name) if name in available else None,
        )
        monkeypatch.setattr(
            ssm.platform_compat,
            "trusted_system_bin",
            lambda name: _system_bin(name) if name in trusted else None,
        )

    return _apply


# GNU `sha256sum -c` reading "<hex>  <path>" lines from stdin: exit 0 only when
# every file matches. Any other use exits 2, so a one-liner that grew another
# sha256sum call is caught.
_GNU_SHA256SUM_CHECK = """import hashlib, sys
if sys.argv[1:] != ["-c"]:
    sys.exit(2)
ok = True
for line in sys.stdin.read().splitlines():
    digest, path = line.split("  ", 1)
    with open(path, "rb") as f:
        ok = ok and hashlib.sha256(f.read()).hexdigest() == digest
sys.exit(0 if ok else 1)
"""


def _host_has_gnu_sha256sum() -> bool:
    if shutil.which("sha256sum") is None:
        return False
    probe = subprocess.run(
        ["sha256sum", "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    return probe.returncode == 0 and "GNU" in probe.stdout


class TestInstallCommandHint:
    def test_macos_prefers_brew_when_present(self, fake_platform) -> None:
        fake_platform("Darwin", "arm64", available=("brew",))
        assert ssm.session_manager_plugin_install_command() == (
            "brew install --cask session-manager-plugin"
        )

    def test_macos_without_brew_downloads_the_pkg_into_a_private_dir(self, fake_platform) -> None:
        fake_platform("Darwin", "arm64")
        cmd = ssm.session_manager_plugin_install_command()
        assert "mac_arm64/session-manager-plugin.pkg" in cmd
        assert 'd="$(mktemp -d)"' in cmd
        assert 'p="$d/session-manager-plugin.pkg"' in cmd

    def test_macos_intel_uses_the_non_arm_package(self, fake_platform) -> None:
        fake_platform("Darwin", "x86_64")
        assert f"/{ssm._SSM_PLUGIN_VERSION}/mac/session-manager-plugin.pkg" in (
            ssm.session_manager_plugin_install_command()
        )

    @pytest.mark.skipif(
        os.name == "nt" or shutil.which("bash", path=os.defpath) is None,
        reason="runs the POSIX install line",
    )
    def test_macos_pkg_line_links_the_plugin_and_replaces_nothing(
        self, fake_platform, monkeypatch, tmp_path
    ) -> None:
        """Pasted three times in one shell: a new install, an update, and over a stranger's file."""
        # Looked up before fake_platform: it patches the shared `shutil.which`.
        bash = shutil.which("bash", path=os.defpath)
        fake_platform("Darwin", "arm64")
        monkeypatch.setattr(ssm.github_runner, "strict_provider_bins", lambda: False)
        root = tmp_path / "usr local"
        packed = root / "sessionmanagerplugin" / "bin" / "session-manager-plugin"
        line = ssm.session_manager_plugin_install_command().replace("/usr/local", '"$ROOT"')
        script = f"""
        curl() {{ :; }}; shasum() {{ cat > /dev/null; }}
        sudo() {{
            echo "$1"
            [ "$1" = installer ] || {{ "${{1##*/}}" "${{@:2}}"; return; }}
            mkdir -p "$ROOT/sessionmanagerplugin/bin"
            touch "$ROOT/sessionmanagerplugin/bin/session-manager-plugin"
        }}
        plugin="$ROOT/bin/session-manager-plugin"
        {line}; echo "$?"; readlink "$plugin"
        {line}; echo "$?"; readlink "$plugin"
        rm "$plugin"; echo mine > "$plugin"
        {line} 2> /dev/null; echo "$?"; cat "$plugin"
        """
        root.mkdir()
        ran = subprocess.run(
            [bash, "-c", script],
            cwd=tmp_path,
            env={
                **os.environ,
                "PATH": os.defpath,
                "ROOT": str(root),
                "TMPDIR": str(tmp_path),
            },
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
            check=False,
        )
        new = ["installer", "/bin/mkdir", "/bin/ln", "0", str(packed)]
        update = ["installer", "0", str(packed)]
        assert ran.stdout.splitlines() == [*new, *update, "installer", "/bin/ln", "1", "mine"]

        monkeypatch.setattr(ssm.github_runner, "strict_provider_bins", lambda: True)
        assert "/bin/ln" not in ssm.session_manager_plugin_install_command()

    def test_debian_host_gets_a_deb_one_liner(self, fake_platform) -> None:
        fake_platform("Linux", "x86_64", available=("dpkg",))
        cmd = ssm.session_manager_plugin_install_command()
        assert "ubuntu_64bit/session-manager-plugin.deb" in cmd
        assert 'd="$(mktemp -d)"' in cmd

    def test_debian_arm_host_gets_the_arm_deb(self, fake_platform) -> None:
        fake_platform("Linux", "aarch64", available=("dpkg",))
        assert "ubuntu_arm64/session-manager-plugin.deb" in (
            ssm.session_manager_plugin_install_command()
        )

    def test_rpm_host_installs_the_checked_file_not_the_url(self, fake_platform) -> None:
        fake_platform("Linux", "x86_64", available=("dnf",))
        cmd = ssm.session_manager_plugin_install_command()
        assert "linux_64bit/session-manager-plugin.rpm" in cmd
        assert '| sha256sum -c && sudo dnf install -y "$p"' in cmd

    @pytest.mark.skipif(
        os.name == "nt" or shutil.which("bash") is None,
        reason="runs the POSIX one-liner",
    )
    @pytest.mark.parametrize(("matches", "sudo_exit"), [(True, 0), (True, 1), (False, 0)])
    def test_deb_one_liner_reaches_sudo_only_on_a_matching_download(
        self, fake_platform, monkeypatch, tmp_path, matches, sudo_exit
    ) -> None:
        """...and exits non-zero when the check or sudo fails, so a failure shows."""
        payload = tmp_path / "payload.deb"
        payload.write_bytes(b"pretend deb")
        pinned = hashlib.sha256(payload.read_bytes()).hexdigest() if matches else "0" * 64
        monkeypatch.setitem(ssm._SSM_PLUGIN_SHA256, "ubuntu_64bit", pinned)
        # Probed before fake_platform: it patches the shared `shutil.which`.
        gnu_sha256sum = _host_has_gnu_sha256sum()
        fake_platform("Linux", "x86_64", available=("dpkg",))
        cmd = ssm.session_manager_plugin_install_command()
        marker = tmp_path / "sudo-ran"
        stubs = tmp_path / "bin"
        stubs.mkdir()
        (stubs / "curl").write_text(
            '#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = "-o" ] && out="$2"; shift; done\n'
            f'cp "{payload}" "$out"\n',
            encoding="utf-8",
        )
        (stubs / "sudo").write_text(
            f'#!/bin/sh\ntouch "{marker}"\nexit {sudo_exit}\n', encoding="utf-8"
        )
        if not gnu_sha256sum:
            # The one-liner targets Debian's GNU `sha256sum -c`, which reads its
            # list from stdin. macOS ships a BSD `sha256sum` that prints its
            # usage for that, so stand in for the GNU check on such a host.
            checker = tmp_path / "sha256sum_check.py"
            checker.write_text(_GNU_SHA256SUM_CHECK, encoding="utf-8")
            (stubs / "sha256sum").write_text(
                f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(checker))} "$@"\n',
                encoding="utf-8",
            )
        for stub in stubs.iterdir():
            stub.chmod(0o755)
        proc = subprocess.run(
            ["bash", "-c", cmd],
            cwd=tmp_path,
            env={
                **os.environ,
                "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
                "TMPDIR": str(tmp_path),
            },
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
            check=False,
        )
        assert marker.exists() is matches, proc.stdout + proc.stderr
        assert (proc.returncode == 0) is (matches and sudo_exit == 0), proc.stderr
        assert not [p for p in tmp_path.iterdir() if p.name.startswith("tmp.")]

    def test_linux_without_a_package_manager_has_no_one_liner(self, fake_platform) -> None:
        fake_platform("Linux", "x86_64")
        assert ssm.session_manager_plugin_install_command() == ""

    def test_unsupported_platform_has_no_one_liner(self, fake_platform) -> None:
        fake_platform("Windows", "x86_64", available=("dpkg", "brew"))
        assert ssm.session_manager_plugin_install_command() == ""


class TestInstallPlan:
    def test_macos_plan_symlinks_into_usr_local_bin(self, fake_platform, tmp_path) -> None:
        fake_platform("Darwin", "arm64")
        plan = ssm._session_manager_plugin_install_plan(tmp_path)
        assert plan is not None
        url, _sha256, package_path, commands = plan
        assert url.startswith("https://s3.amazonaws.com/")
        assert package_path == tmp_path / "session-manager-plugin.pkg"
        assert commands[0][:2] == ["sudo", "installer"]
        assert commands[-1][:2] == ["sudo", "ln"]

    def test_non_posix_platform_has_no_plan(self, fake_platform, tmp_path) -> None:
        fake_platform("Windows", "x86_64")
        assert ssm._session_manager_plugin_install_plan(tmp_path) is None

    def test_can_install_is_true_only_where_a_plan_exists(self, fake_platform) -> None:
        fake_platform("Windows", "x86_64", available=("dpkg",))
        assert ssm.session_manager_plugin_can_install() is False
        fake_platform("Linux", "x86_64", available=("dpkg",))
        assert ssm.session_manager_plugin_can_install() is True

    def test_dpkg_plan_installs_the_deb(self, fake_platform, tmp_path) -> None:
        fake_platform("Linux", "x86_64", available=("dpkg",))
        plan = ssm._session_manager_plugin_install_plan(tmp_path)
        assert plan is not None
        _url, _sha256, package_path, commands = plan
        assert commands == [["sudo", "dpkg", "-i", str(package_path)]]

    def test_rpm_plan_prefers_a_resolver_when_available(self, fake_platform, tmp_path) -> None:
        fake_platform("Linux", "aarch64", available=("rpm", "yum"), trusted=("yum",))
        plan = ssm._session_manager_plugin_install_plan(tmp_path)
        assert plan is not None
        url, _sha256, package_path, commands = plan
        assert "linux_arm64" in url
        assert commands == [["sudo", _system_bin("yum"), "install", "-y", str(package_path)]]

    def test_rpm_plan_falls_back_to_rpm_upgrade(self, fake_platform, tmp_path) -> None:
        fake_platform("Linux", "x86_64", available=("rpm",))
        plan = ssm._session_manager_plugin_install_plan(tmp_path)
        assert plan is not None
        _url, _sha256, package_path, commands = plan
        assert commands == [["sudo", "rpm", "-Uvh", str(package_path)]]

    @pytest.mark.parametrize(
        ("on_path", "in_system_folders", "expected"),
        [
            pytest.param(("rpm", "dnf"), ("dnf",), "dnf", id="dnf-only"),
            pytest.param(("rpm", "yum"), ("yum",), "yum", id="yum-only"),
            pytest.param(("rpm", "dnf", "yum"), ("dnf", "yum"), "dnf", id="both"),
            pytest.param(("rpm",), (), None, id="neither"),
            pytest.param(("rpm", "dnf", "yum"), (), None, id="only-outside-system-folders"),
            pytest.param(("rpm", "dnf"), ("yum",), "yum", id="dnf-outside-yum-inside"),
            pytest.param(("rpm",), ("dnf",), "dnf", id="system-dnf-not-on-path"),
        ],
    )
    def test_rpm_plan_never_hands_sudo_an_installer_found_on_path(
        self, fake_platform, tmp_path, on_path, in_system_folders, expected
    ) -> None:
        """sudo runs an absolute path as given, so a ``PATH`` hit must not reach its argv."""
        fake_platform("Linux", "x86_64", available=on_path, trusted=in_system_folders)

        plan = ssm._session_manager_plugin_install_plan(tmp_path)

        assert plan is not None
        _url, _sha256, package_path, commands = plan
        if expected is None:
            assert commands == [["sudo", "rpm", "-Uvh", str(package_path)]]
        else:
            assert commands == [["sudo", _system_bin(expected), "install", "-y", str(package_path)]]
        found_on_path = {_stub_bin(name) for name in on_path}
        assert not found_on_path & {arg for argv in commands for arg in argv}

    def test_rpm_plan_skips_a_dnf_planted_first_on_path(self, monkeypatch, tmp_path) -> None:
        """The real lookups: a ``dnf`` in ``~/.local/bin`` loses to the system folder's."""
        if ssm.platform_compat.IS_WINDOWS:  # pragma: no cover - POSIX binary resolution
            pytest.skip("POSIX binary resolution")
        user_bin = tmp_path / "home" / ".local" / "bin"
        system_bin = tmp_path / "usr" / "bin"
        for folder, names in ((user_bin, ("dnf",)), (system_bin, ("rpm", "dnf"))):
            folder.mkdir(parents=True)
            for name in names:
                tool = folder / name
                tool.write_text("#!/bin/sh\nexit 0\n")
                tool.chmod(0o755)
        monkeypatch.setattr(ssm.platform, "system", lambda: "Linux")
        monkeypatch.setattr(ssm.platform, "machine", lambda: "x86_64")
        monkeypatch.setenv("PATH", os.pathsep.join((str(user_bin), str(system_bin))))
        monkeypatch.setattr(ssm.platform_compat, "_TRUSTED_SYSTEM_BIN_DIRS", (str(system_bin),))
        assert shutil.which("dnf") == str(user_bin / "dnf")

        plan = ssm._session_manager_plugin_install_plan(tmp_path)

        assert plan is not None
        _url, _sha256, package_path, commands = plan
        assert commands == [["sudo", str(system_bin / "dnf"), "install", "-y", str(package_path)]]

    def test_linux_without_any_package_tool_has_no_plan(self, fake_platform, tmp_path) -> None:
        fake_platform("Linux", "x86_64")
        assert ssm._session_manager_plugin_install_plan(tmp_path) is None


class TestInstallSessionManagerPlugin:
    @pytest.fixture(autouse=True)
    def _sudo_can_prompt(self, _floor_monkeypatch) -> None:
        """The host's terminal, sudo setup and installed plugin must not decide these tests."""
        _floor_monkeypatch.setattr(ssm, "_sudo_cannot_prompt", lambda: False)
        _floor_monkeypatch.setattr(ssm, "session_manager_plugin_refusal", lambda: None)

    def test_no_terminal_for_a_sudo_password_says_so_when_the_install_fails(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(ssm, "_sudo_cannot_prompt", lambda: True)
        monkeypatch.setattr(
            ssm,
            "_session_manager_plugin_install_plan",
            lambda tmp: ("https://example.invalid/p.deb", "0" * 64, tmp / "p.deb", [["sudo"]]),
        )
        ran: list[object] = []
        monkeypatch.setattr(ssm, "_download_file", lambda *a: ran.append("download"))
        monkeypatch.setattr(
            ssm, "_run_install_command", lambda argv: ran.append(argv) or (1, "", "")
        )
        result = ssm.install_session_manager_plugin()
        assert result.ok is False
        assert result.message == (
            "Installing it needs your admin password, and with no terminal sudo cannot ask for it."
        )
        assert ran == ["download", ["sudo"]]

    def test_a_sudo_rule_for_only_the_installer_still_installs(self, monkeypatch) -> None:
        """`sudo -n true` failing must not refuse an installer sudo lets run."""
        states = iter([False, True])
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: next(states))
        monkeypatch.setattr(ssm, "_sudo_cannot_prompt", lambda: True)
        monkeypatch.setattr(
            ssm,
            "_session_manager_plugin_install_plan",
            lambda tmp: (
                "https://example.invalid/p.deb",
                "0" * 64,
                tmp / "p.deb",
                [["sudo", "dpkg", "-i", "p.deb"]],
            ),
        )
        ran: list[object] = []
        monkeypatch.setattr(ssm, "_download_file", lambda *a: ran.append("download"))
        monkeypatch.setattr(
            ssm, "_run_install_command", lambda argv: ran.append(argv) or (0, "", "")
        )
        result = ssm.install_session_manager_plugin()
        assert result.ok is True
        assert result.message == "session-manager-plugin installed"
        assert ran == ["download", ["sudo", "dpkg", "-i", "p.deb"]]

    def test_already_installed_short_circuits(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: True)
        result = ssm.install_session_manager_plugin()
        assert result.ok is True
        assert "already installed" in result.message

    def test_unplannable_platform_returns_the_doc_hint(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(ssm, "_session_manager_plugin_install_plan", lambda _tmp: None)
        result = ssm.install_session_manager_plugin()
        assert result.ok is False
        assert "session-manager-working-with-install-plugin" in result.message

    def test_download_failure_is_reported(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(
            ssm,
            "_session_manager_plugin_install_plan",
            lambda tmp: ("https://example.invalid/p.deb", "0" * 64, tmp / "p.deb", []),
        )

        def _boom(_url, _dest, _sha256):
            raise OSError("network unreachable")

        monkeypatch.setattr(ssm, "_download_file", _boom)
        result = ssm.install_session_manager_plugin()
        assert result.ok is False
        assert "Could not download" in result.message

    def test_a_checksum_mismatch_is_refused_before_any_install_step(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(
            ssm,
            "_session_manager_plugin_install_plan",
            lambda tmp: (
                "https://example.invalid/p.deb",
                hashlib.sha256(b"the pinned package").hexdigest(),
                tmp / "p.deb",
                [["sudo", "dpkg", "-i", "p.deb"]],
            ),
        )
        monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout=0: _Resp(b"swapped"))
        ran: list[list[str]] = []
        monkeypatch.setattr(
            ssm, "_run_install_command", lambda argv: ran.append(argv) or (0, "", "")
        )
        result = ssm.install_session_manager_plugin()
        assert result.ok is False
        assert "checksum mismatch" in result.message
        assert ran == []

    def test_failed_install_command_is_reported_with_its_argv(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(
            ssm,
            "_session_manager_plugin_install_plan",
            lambda tmp: (
                "https://example.invalid/p.deb",
                "0" * 64,
                tmp / "p.deb",
                [["sudo", "dpkg", "-i", "p.deb"]],
            ),
        )
        monkeypatch.setattr(ssm, "_download_file", lambda _u, _d, _s: None)
        monkeypatch.setattr(ssm, "_run_install_command", lambda argv: (1, "", "dpkg: refused"))
        result = ssm.install_session_manager_plugin()
        assert result.ok is False
        assert "sudo dpkg -i p.deb" in result.message
        assert "dpkg: refused" in result.message

    def test_installer_that_leaves_no_binary_is_not_a_success(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        monkeypatch.setattr(
            ssm,
            "_session_manager_plugin_install_plan",
            lambda tmp: ("https://example.invalid/p.deb", "0" * 64, tmp / "p.deb", []),
        )
        monkeypatch.setattr(ssm, "_download_file", lambda _u, _d, _s: None)
        result = ssm.install_session_manager_plugin()
        assert result.ok is False
        assert "was not found on PATH" in result.message

    def test_successful_install_reports_ok(self, monkeypatch) -> None:
        states = iter([False, True])
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: next(states))
        monkeypatch.setattr(
            ssm,
            "_session_manager_plugin_install_plan",
            lambda tmp: (
                "https://example.invalid/p.deb",
                "0" * 64,
                tmp / "p.deb",
                [["sudo", "true"]],
            ),
        )
        monkeypatch.setattr(ssm, "_download_file", lambda _u, _d, _s: None)
        monkeypatch.setattr(ssm, "_run_install_command", lambda argv: (0, "", ""))
        result = ssm.install_session_manager_plugin()
        assert result.ok is True
        assert result.message == "session-manager-plugin installed"


class TestSudoCannotPrompt:
    @pytest.mark.parametrize(
        ("has_terminal", "sudo", "expected"),
        [
            (True, "never run", False),
            (False, 0, False),
            (False, 1, True),
            (False, "missing", False),
        ],
    )
    def test_only_a_password_with_no_terminal_counts(
        self, monkeypatch, has_terminal, sudo, expected
    ) -> None:
        def _open(path, mode):
            assert (path, mode) == ("/dev/tty", "rb")
            if not has_terminal:
                raise OSError("no controlling terminal")
            return io.BytesIO()

        def _run(argv, **kwargs):
            assert sudo != "never run"
            assert argv == ["sudo", "-n", "true"]
            assert kwargs["stdin"] is subprocess.DEVNULL
            if sudo == "missing":
                raise FileNotFoundError("sudo")
            return subprocess.CompletedProcess(argv, sudo)

        monkeypatch.setattr(ssm, "open", _open, raising=False)
        monkeypatch.setattr(ssm.subprocess, "run", _run)
        assert ssm._sudo_cannot_prompt() is expected


class TestPluginPrerequisite:
    def test_require_raises_with_the_install_hint(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: False)
        with pytest.raises(aws.AWSError) as exc:
            ssm.require_session_manager_plugin()
        assert "session-manager-plugin is not installed" in str(exc.value)

    def test_require_is_silent_when_present(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm, "session_manager_plugin_installed", lambda: True)
        assert ssm.require_session_manager_plugin() is None

    def test_installed_probe_goes_through_the_shared_resolver(self, monkeypatch) -> None:
        """The probe resolves through the deploy engine's shared resolver,
        so it searches the well-known install dirs too.

        AWS's .pkg links the plugin into /usr/local/bin, absent from the launchd PATH a
        GUI-launched gateway inherits. Hence the ``path=`` kwarg below.
        """
        monkeypatch.setattr(ssm.shutil, "which", lambda name, path=None: None)
        assert ssm.session_manager_plugin_installed() is False
        monkeypatch.setattr(ssm.shutil, "which", lambda name, path=None: _stub_bin(name))
        assert ssm.session_manager_plugin_installed() is True


class TestSmallHelpers:
    def test_download_refuses_non_https(self, tmp_path) -> None:
        with pytest.raises(ValueError, match="non-HTTPS"):
            ssm._download_file("http://example.invalid/p.deb", tmp_path / "p.deb", "0" * 64)

    def test_download_streams_the_body_to_disk(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setattr(
            urllib.request, "urlopen", lambda url, timeout=0: _Resp(b"package-bytes")
        )
        dest = tmp_path / "p.deb"
        sha256 = hashlib.sha256(b"package-bytes").hexdigest()
        ssm._download_file("https://example.invalid/p.deb", dest, sha256)
        assert dest.read_bytes() == b"package-bytes"

    def test_missing_installer_binary_reports_127(self, monkeypatch) -> None:
        def _boom(argv, check=False):
            raise FileNotFoundError("no dpkg here")

        monkeypatch.setattr(ssm.subprocess, "run", _boom)
        rc, out, err = ssm._run_install_command(["dpkg", "-i", "p.deb"])
        assert (rc, out) == (127, "")
        assert "no dpkg here" in err

    def test_install_command_returncode_is_passed_through(self, monkeypatch) -> None:
        class _Proc:
            returncode = 4

        monkeypatch.setattr(ssm.subprocess, "run", lambda argv, check=False: _Proc())
        assert ssm._run_install_command(["sudo", "true"]) == (4, "", "")

    def test_install_error_uses_the_last_stderr_line(self) -> None:
        msg = ssm._install_error(["sudo", "dpkg"], "warning\nreal failure\n")
        assert msg == "`sudo dpkg` failed: real failure"

    def test_install_error_falls_back_without_stderr(self) -> None:
        assert "installer returned non-zero" in ssm._install_error(["sudo", "dpkg"], "   ")

    def test_json_str_list_renders_a_json_array(self) -> None:
        assert ssm._json_str_list(["echo 'hi'"]) == "[\"echo 'hi'\"]"

    def test_normalized_arch_maps_aarch64_to_arm64(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm.platform, "machine", lambda: "AArch64")
        assert ssm._normalized_arch() == "arm64"
        monkeypatch.setattr(ssm.platform, "machine", lambda: "AMD64")
        assert ssm._normalized_arch() == "x86_64"


class _FakeSocket:
    """Fake TCP socket whose connect_ex outcome is scripted."""

    def __init__(self, results: list[int]) -> None:
        self._results = results
        self.timeouts: list[float] = []

    def __call__(self, *_a, **_k) -> "_FakeSocket":
        return self

    def __enter__(self) -> "_FakeSocket":
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def settimeout(self, secs: float) -> None:
        self.timeouts.append(secs)

    def connect_ex(self, _addr) -> int:
        return self._results.pop(0) if self._results else 1


class TestPortProbes:
    def test_occupied_port_is_not_free(self, monkeypatch) -> None:
        import socket

        monkeypatch.setattr(socket, "socket", _FakeSocket([0]))
        assert ssm.port_is_free(5599) is False

    def test_unused_port_is_free(self, monkeypatch) -> None:
        import socket

        monkeypatch.setattr(socket, "socket", _FakeSocket([111]))
        assert ssm.port_is_free(5599) is True

    def test_wait_returns_true_once_the_tunnel_accepts(self, monkeypatch) -> None:
        import socket

        monkeypatch.setattr(socket, "socket", _FakeSocket([111, 0]))
        monkeypatch.setattr(ssm, "_sleep", lambda _s: None)
        assert ssm.wait_for_local_port(5599, timeout=5.0) is True

    def test_wait_gives_up_after_the_timeout(self, monkeypatch) -> None:
        import socket

        naps: list[float] = []
        monkeypatch.setattr(socket, "socket", _FakeSocket([111, 111]))
        monkeypatch.setattr(ssm, "_sleep", lambda secs: naps.append(secs))
        assert ssm.wait_for_local_port(5599, timeout=1.0) is False
        assert naps == [0.5, 0.5]

    def test_wait_refuses_a_listener_that_outlived_the_ssm_child(self, monkeypatch) -> None:
        import socket

        class _Dead:
            def poll(self) -> int:
                return 1

        monkeypatch.setattr(
            socket, "socket", lambda *a, **k: pytest.fail("probed after the child exited")
        )
        assert ssm.wait_for_local_port(5599, timeout=5.0, proc=_Dead()) is False


class _FakeProc:
    def __init__(self, *, pid: int = 4242, poll: int | None = None, wait_exc=None) -> None:
        self.pid = pid
        self._poll = poll
        self._wait_exc = wait_exc
        self.terminated = False
        self.killed = False
        self.waited = 0

    def poll(self) -> int | None:
        return self._poll

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        self.waited += 1
        if self._wait_exc is not None:
            raise self._wait_exc
        return 0


#: A resolved absolute path standing in for what ``trusted_system_bin`` returns
#: on Windows. The value is never reached: every spawn here is stubbed.
_TASKKILL_BIN = r"C:\Windows\System32\taskkill.exe"


class TestKillPortForward:
    def test_none_and_already_exited_are_noops(self) -> None:
        assert ssm.kill_port_forward(None) is None
        proc = _FakeProc(poll=0)
        ssm.kill_port_forward(proc)
        assert proc.terminated is False

    def test_windows_tree_kill_is_preferred(self, monkeypatch) -> None:
        calls: list[list[str]] = []

        def _run(argv, **_kwargs):
            calls.append(argv)

            class _R:
                returncode = 0

            return _R()

        monkeypatch.setattr(ssm.os, "name", "nt")
        monkeypatch.setattr(ssm.subprocess, "run", _run)
        # Stubbed so the branch runs on a POSIX CI host, where a real lookup for
        # a Windows-only tool answers None.
        monkeypatch.setattr(ssm.platform_compat, "trusted_system_bin", lambda name: _TASKKILL_BIN)
        proc = _FakeProc()
        ssm.kill_port_forward(proc)
        assert calls == [[_TASKKILL_BIN, "/T", "/F", "/PID", "4242"]]
        assert proc.terminated is False

    def test_taskkill_is_resolved_from_the_trusted_system_dirs(self, monkeypatch) -> None:
        """A bare argv name is a PATH-hijack seam on exactly this teardown path.

        `CreateProcess` searches the image dir and CWD before `PATH`, which can lead with
        agent-writable dirs. `AGENTS.md` requires `trusted_system_bin` for `taskkill`.
        """
        calls: list[list[str]] = []

        def _run(argv, **_kwargs):
            calls.append(argv)

            class _R:
                returncode = 0

            return _R()

        monkeypatch.setattr(ssm.os, "name", "nt")
        monkeypatch.setattr(ssm.subprocess, "run", _run)
        monkeypatch.setattr(
            ssm.platform_compat,
            "trusted_system_bin",
            lambda name: _TASKKILL_BIN if name == "taskkill" else None,
        )

        ssm.kill_port_forward(_FakeProc())

        assert calls == [[_TASKKILL_BIN, "/T", "/F", "/PID", "4242"]]
        assert calls[0][0] != "taskkill"

    def test_an_unresolvable_taskkill_spawns_nothing_and_falls_back(self, monkeypatch) -> None:
        """``None`` means unavailable, and the fallback must not spawn a bare name.

        Degrading to `["taskkill", ...]` when the trusted lookup misses would put
        the hijack back on exactly the host where the vetted copy is absent.
        """
        monkeypatch.setattr(ssm.os, "name", "nt")
        monkeypatch.setattr(
            ssm.subprocess, "run", lambda argv, **k: pytest.fail(f"spawned {argv!r}")
        )
        monkeypatch.setattr(ssm.platform_compat, "trusted_system_bin", lambda name: None)
        monkeypatch.setattr(
            ssm.os,
            "getpgid",
            lambda pid: (_ for _ in ()).throw(ProcessLookupError()),
            # Windows has no os.getpgid; these tests SIMULATE the nt branch and must
            # still run there. Same convention as test_cloud_ssm.py.
            raising=False,
        )
        proc = _FakeProc()

        ssm.kill_port_forward(proc)

        assert proc.terminated is True

    def test_windows_taskkill_failure_falls_back_to_terminate(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm.os, "name", "nt")
        monkeypatch.setattr(
            ssm.subprocess, "run", lambda argv, **k: (_ for _ in ()).throw(OSError("no taskkill"))
        )
        monkeypatch.setattr(
            ssm.os,
            "getpgid",
            lambda pid: (_ for _ in ()).throw(ProcessLookupError()),
            # Windows has no os.getpgid; these tests SIMULATE the nt branch and must
            # still run there. Same convention as test_cloud_ssm.py.
            raising=False,
        )
        proc = _FakeProc()
        ssm.kill_port_forward(proc)
        assert proc.terminated is True

    def test_windows_pidless_process_falls_back(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm.os, "name", "nt")
        monkeypatch.setattr(
            ssm.subprocess, "run", lambda argv, **k: pytest.fail("taskkill without a pid")
        )
        monkeypatch.setattr(
            ssm.os,
            "getpgid",
            lambda pid: (_ for _ in ()).throw(ProcessLookupError()),
            # Windows has no os.getpgid; these tests SIMULATE the nt branch and must
            # still run there. Same convention as test_cloud_ssm.py.
            raising=False,
        )

        class _Pidless:
            def poll(self) -> None:
                return None

            def terminate(self) -> None:
                self.terminated = True

            def wait(self, timeout: float | None = None) -> int:
                return 0

        proc = _Pidless()
        ssm.kill_port_forward(proc)
        assert getattr(proc, "terminated", False) is True

    def test_windows_taskkill_that_leaves_the_child_alive_falls_back(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm.os, "name", "nt")

        class _R:
            returncode = 0

        monkeypatch.setattr(ssm.subprocess, "run", lambda argv, **k: _R())
        monkeypatch.setattr(
            ssm.os,
            "getpgid",
            lambda pid: (_ for _ in ()).throw(ProcessLookupError()),
            # Windows has no os.getpgid; these tests SIMULATE the nt branch and must
            # still run there. Same convention as test_cloud_ssm.py.
            raising=False,
        )
        proc = _FakeProc(wait_exc=subprocess.TimeoutExpired(cmd="taskkill", timeout=5))
        ssm.kill_port_forward(proc)
        assert proc.terminated is True

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX group signal path")
    def test_posix_signals_the_whole_group(self, monkeypatch) -> None:
        signalled: list[tuple[int, int]] = []
        monkeypatch.setattr(ssm.os, "name", "posix")
        monkeypatch.setattr(ssm.os, "getpgid", lambda pid: 999)
        monkeypatch.setattr(ssm.os, "killpg", lambda pgid, sig: signalled.append((pgid, sig)))
        proc = _FakeProc()
        ssm.kill_port_forward(proc)
        assert signalled and signalled[0][0] == 999
        assert proc.terminated is False


class TestRunCommand:
    def test_invalid_run_as_user_is_refused_before_any_call(self, monkeypatch) -> None:
        monkeypatch.setattr(
            ssm.aws,
            "checked_json",
            lambda *a, **k: pytest.fail("sent a command with an unvalidated run_as"),
        )
        with pytest.raises(aws.AWSError, match="invalid run_as"):
            ssm.run_command("i-0abc", "echo hi", run_as="root; rm -rf /")

    def test_missing_command_id_is_an_error(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm.aws, "checked_json", lambda *a, **k: {"Command": {}})
        with pytest.raises(aws.AWSError, match="no CommandId"):
            ssm.run_command("i-0abc", "echo hi")

    def test_non_dict_send_response_is_an_error(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm.aws, "checked_json", lambda *a, **k: ["unexpected"])
        with pytest.raises(aws.AWSError, match="no CommandId"):
            ssm.run_command("i-0abc", "echo hi")

    def test_unparseable_invocation_keeps_polling_then_times_out(self, monkeypatch) -> None:
        monkeypatch.setattr(
            ssm.aws, "checked_json", lambda *a, **k: {"Command": {"CommandId": "cmd-1"}}
        )
        monkeypatch.setattr(ssm.aws, "run_aws", lambda *a, **k: (0, "{not json", "poll noise"))
        naps: list[int] = []
        monkeypatch.setattr(ssm, "_sleep", lambda secs: naps.append(secs))
        result = ssm.run_command("i-0abc", "echo hi", total_wait=6)
        assert result.status == "TimedOut"
        assert result.exit_code == -1
        assert naps == [3, 3]

    def test_non_integer_response_code_degrades_to_minus_one(self, monkeypatch) -> None:
        monkeypatch.setattr(
            ssm.aws, "checked_json", lambda *a, **k: {"Command": {"CommandId": "cmd-1"}}
        )
        payload = '{"Status": "Failed", "ResponseCode": null, "StandardErrorContent": "boom"}'
        monkeypatch.setattr(ssm.aws, "run_aws", lambda *a, **k: (0, payload, ""))
        result = ssm.run_command("i-0abc", "echo hi")
        assert (result.status, result.exit_code, result.stderr) == ("Failed", -1, "boom")
        assert result.ok is False

    def test_successful_invocation_is_ok(self, monkeypatch) -> None:
        sent: dict[str, object] = {}

        def _checked_json(argv, profile, region, action=""):
            sent["argv"] = argv
            return {"Command": {"CommandId": "cmd-1"}}

        payload = '{"Status": "Success", "ResponseCode": 0, "StandardOutputContent": "done"}'
        monkeypatch.setattr(ssm.aws, "checked_json", _checked_json)
        monkeypatch.setattr(ssm.aws, "run_aws", lambda *a, **k: (0, payload, ""))
        result = ssm.run_command("i-0abc", "printf done")
        assert result.ok is True
        assert result.stdout == "done"
        # The remote script is base64-wrapped so SSM cannot mangle newlines.
        assert "base64 -d | sudo -u ec2-user -i bash" in str(sent["argv"])

    def test_poll_failure_then_timeout_returns_the_stderr(self, monkeypatch) -> None:
        monkeypatch.setattr(
            ssm.aws, "checked_json", lambda *a, **k: {"Command": {"CommandId": "cmd-1"}}
        )
        monkeypatch.setattr(ssm.aws, "run_aws", lambda *a, **k: (255, "", "InvocationDoesNotExist"))
        monkeypatch.setattr(ssm, "_sleep", lambda _s: None)
        result = ssm.run_command("i-0abc", "echo hi", total_wait=0)
        assert result.status == "TimedOut"
        assert result.stderr == "InvocationDoesNotExist"


class TestInstanceIsManaged:
    def test_online_ping_status_is_managed(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm.aws, "run_aws", lambda *a, **k: (0, "Online\n", ""))
        assert ssm.instance_is_managed("i-0abc") is True

    def test_offline_or_failed_call_is_not_managed(self, monkeypatch) -> None:
        monkeypatch.setattr(ssm.aws, "run_aws", lambda *a, **k: (0, "ConnectionLost\n", ""))
        assert ssm.instance_is_managed("i-0abc") is False
        monkeypatch.setattr(ssm.aws, "run_aws", lambda *a, **k: (255, "", "denied"))
        assert ssm.instance_is_managed("i-0abc") is False


def test_wrap_remote_command_is_single_line(tmp_path: Path) -> None:
    wrapped = ssm._wrap_remote_command("set -e\necho hi\n", "ec2-user")
    assert "\n" not in wrapped
    assert wrapped.startswith("echo ")
