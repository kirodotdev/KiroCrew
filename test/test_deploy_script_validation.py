"""Unit tests for argument validation in attach_backend.py and detach_backend.py."""

import importlib.util
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS_DIR = (
    Path(__file__).parent.parent
    / "src"
    / "kiro_crew"
    / "deploy"
    / "skills"
    / "artifact-deploy"
    / "scripts"
)


def _load_script(name: str):
    """Import a script as a module via importlib (standalone-execution path)."""
    path = SCRIPTS_DIR / name
    spec = importlib.util.spec_from_file_location(name.replace(".", "_"), path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    # Don't pollute sys.modules permanently
    spec.loader.exec_module(mod)
    return mod


class _InputsBothScriptsAccept:
    """Valid inputs that ``attach_backend.py`` and ``detach_backend.py`` both accept.

    Each validation class below takes this as a base and loads its own script into
    ``self.mod``, so every node id stays ``<Class>::<test>``.
    """

    def test_valid_args_pass(self, capsys):
        """Known-good inputs should not raise."""
        assert (
            self.mod._validate_args("my-profile", "us-west-2", "E1A2B3C4D5E6F7", "my-app") is None
        )
        assert capsys.readouterr().err == ""

    def test_sso_plus_profile_passes(self, capsys):
        """IAM Identity Center derived names contain '+'."""
        assert (
            self.mod._validate_args("AdminAccess+dev", "us-west-2", "E1A2B3C4D5E6F7", "my-app")
            is None
        )
        assert capsys.readouterr().err == ""


class TestAttachBackendValidation(_InputsBothScriptsAccept):
    @pytest.fixture(autouse=True)
    def _mod(self):
        self.mod = _load_script("attach_backend.py")

    def test_empty_profile_allowed(self, capsys):
        """Empty profile (default) should pass."""
        assert self.mod._validate_args("", "us-east-1", "ABCDEFGHIJKLM", "demo-app") is None
        assert capsys.readouterr().err == ""

    def test_invalid_region_rejects(self):
        with pytest.raises(SystemExit) as exc:
            self.mod._validate_args("", "INVALID", "E1A2B3C4D5E6F7", "slug")
        assert exc.value.code == 2

    def test_invalid_dist_id_rejects(self):
        with pytest.raises(SystemExit) as exc:
            self.mod._validate_args("", "us-west-2", "too-short", "slug")
        assert exc.value.code == 2

    def test_invalid_slug_rejects(self):
        with pytest.raises(SystemExit) as exc:
            self.mod._validate_args("", "us-west-2", "E1A2B3C4D5E6F7", "UPPERCASE")
        assert exc.value.code == 2

    def test_invalid_profile_rejects(self):
        with pytest.raises(SystemExit) as exc:
            self.mod._validate_args("has spaces!", "us-west-2", "E1A2B3C4D5E6F7", "slug")
        assert exc.value.code == 2

    def test_14_char_dist_id_valid(self, capsys):
        """14-char dist IDs are valid."""
        assert self.mod._validate_args("", "eu-west-1", "E1A2B3C4D5E6F8", "app") is None
        assert capsys.readouterr().err == ""

    def test_dist_id_lowercase_rejects(self):
        """Lowercase dist IDs should be rejected."""
        with pytest.raises(SystemExit) as exc:
            self.mod._validate_args("", "us-west-2", "e1a2b3c4d5e6f7", "slug")
        assert exc.value.code == 2


class TestDetachBackendValidation(_InputsBothScriptsAccept):
    @pytest.fixture(autouse=True)
    def _mod(self):
        self.mod = _load_script("detach_backend.py")

    def test_empty_profile_allowed(self, capsys):
        assert self.mod._validate_args("", "ap-southeast-2", "ABCDEFGHIJKLM", "demo") is None
        assert capsys.readouterr().err == ""

    def test_invalid_region_rejects(self):
        with pytest.raises(SystemExit) as exc:
            self.mod._validate_args("", "not-a-region", "E1A2B3C4D5E6F7", "slug")
        assert exc.value.code == 2

    def test_invalid_dist_id_rejects(self):
        with pytest.raises(SystemExit) as exc:
            self.mod._validate_args("", "us-west-2", "short", "slug")
        assert exc.value.code == 2

    def test_invalid_slug_rejects(self):
        with pytest.raises(SystemExit) as exc:
            self.mod._validate_args("", "us-west-2", "E1A2B3C4D5E6F7", "-starts-with-dash")
        assert exc.value.code == 2


_VALID_ARGS = {"region": "us-east-1", "dist_id": "E1A2B3C4D5E6F7", "slug": "my-app"}


@pytest.mark.parametrize("script", ["attach_backend.py", "detach_backend.py"])
@pytest.mark.parametrize("field", ["region", "dist_id", "slug"])
def test_trailing_newline_rejects(script, field):
    """A value with a trailing newline must exit 2, like the profile check."""
    mod = _load_script(script)
    args = dict(_VALID_ARGS)
    args[field] += "\n"
    with pytest.raises(SystemExit) as exc:
        mod._validate_args("", args["region"], args["dist_id"], args["slug"])
    assert exc.value.code == 2


class TestAwsSpawnFlow:
    """The ``aws()`` helper in both scripts: timeout, temp-profile cleanup, exit codes.

    These scripts mutate a live CloudFront distribution, so the failure handling
    around the spawn must be pinned, not just inspected: the temp sandbox profile
    is unlinked on EVERY outcome, a hung AWS CLI is bounded by the timeout, and a
    nonzero CLI exit propagates as the script's own exit code with stderr shown.

    ``popen_limited`` / ``sandboxed_spawn_argv`` are imported function-locally from
    ``kiro_crew.sandbox`` (the fail-closed import), so the patch point is the
    sandbox module itself, not the script module.
    """

    @pytest.fixture(params=["attach_backend.py", "detach_backend.py"])
    def mod(self, request):
        return _load_script(request.param)

    @pytest.fixture
    def profile_file(self, tmp_path):
        p = tmp_path / "sandbox.sb"
        p.write_text("(version 1)", encoding="utf-8")
        return p

    def _patch(self, monkeypatch, profile_file, communicate, returncode=0):
        import kiro_crew.sandbox as sandbox

        proc = SimpleNamespace(
            returncode=returncode, communicate=communicate, stdout=None, stderr=None
        )
        monkeypatch.setattr(
            sandbox, "sandboxed_spawn_argv", lambda cmd: (list(cmd), {}, str(profile_file))
        )
        monkeypatch.setattr(sandbox, "popen_limited", lambda argv, **kw: proc)
        return proc

    def test_success_returns_stdout_and_cleans_up(self, mod, monkeypatch, profile_file):
        seen = {}

        def _communicate(timeout):
            seen["timeout"] = timeout
            return "{}", ""

        self._patch(monkeypatch, profile_file, _communicate)
        assert mod.aws("", "us-west-2", "cloudfront", "list-distributions") == "{}"
        # The unbounded-spawn fix: a stalled endpoint cannot hang the script.
        assert seen["timeout"] == 300
        assert not profile_file.exists(), "temp sandbox profile must be unlinked on success"

    def test_timeout_exits_1_and_cleans_up(self, mod, monkeypatch, profile_file, capsys):
        from kiro_crew.deploy import engine

        ended = []

        def _communicate(timeout):
            raise subprocess.TimeoutExpired(cmd=["aws"], timeout=timeout)

        proc = self._patch(monkeypatch, profile_file, _communicate)
        monkeypatch.setattr(engine, "end_aws_tree", ended.append)
        with pytest.raises(SystemExit) as exc:
            mod.aws("", "us-west-2", "cloudfront", "get-distribution")
        assert exc.value.code == 1
        assert ended == [proc], "the CLI under the sandbox launcher must be ended too"
        assert "timed out" in capsys.readouterr().err
        assert not profile_file.exists(), "temp sandbox profile must be unlinked on timeout"

    def test_cli_failure_propagates_exit_code_and_cleans_up(
        self, mod, monkeypatch, profile_file, capsys
    ):
        self._patch(monkeypatch, profile_file, lambda timeout: ("", "AccessDenied\n"), 7)
        with pytest.raises(SystemExit) as exc:
            mod.aws("", "us-west-2", "cloudfront", "get-distribution")
        assert exc.value.code == 7
        assert "AccessDenied" in capsys.readouterr().err
        assert not profile_file.exists(), "temp sandbox profile must be unlinked on CLI failure"


class TestAwsHelperResolvesAbsolutely:
    """The scripts' aws() spawn helper must resolve the CLI absolutely under a
    GUI-launched gateway's minimal PATH via the deploy engine's shared
    well-known-dirs resolver."""

    @pytest.fixture(params=["attach_backend.py", "detach_backend.py"])
    def mod(self, request):
        return _load_script(request.param)

    @pytest.mark.skipif(
        os.name == "nt",
        reason="fallback install dirs are POSIX literals; dead on Windows by design",
    )
    def test_cmd_head_absolute_under_minimal_path(self, mod, monkeypatch, tmp_path):
        from kiro_crew import github_runner, sandbox
        from kiro_crew.deploy import engine

        fake_aws = tmp_path / "aws"
        fake_aws.write_text("#!/bin/sh\n", encoding="utf-8")
        fake_aws.chmod(0o755)
        empty_bin = tmp_path / "emptybin"
        empty_bin.mkdir()
        monkeypatch.setenv("PATH", str(empty_bin))
        monkeypatch.setattr(engine, "_AWS_BIN_DIRS", (str(tmp_path),))
        monkeypatch.setattr(github_runner, "validate_provider_executable", lambda c: c)

        seen: dict = {}

        def fake_spawn_argv(cmd):
            seen["cmd"] = list(cmd)
            return list(cmd), {}, None

        def fake_popen_limited(argv, **kwargs):
            return SimpleNamespace(returncode=0, communicate=lambda timeout: ("{}", ""))

        # The helper imports these lazily from kiro_crew.sandbox at call time,
        # so patching the sandbox module attributes intercepts the spawn.
        monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", fake_spawn_argv)
        monkeypatch.setattr(sandbox, "popen_limited", fake_popen_limited)

        out = mod.aws("dev", "us-west-2", "sts", "get-caller-identity")
        assert out == "{}"
        assert seen["cmd"][0] == str(fake_aws)  # absolute, not a bare "aws"
        assert seen["cmd"][1:] == [
            "--profile",
            "dev",
            "--region",
            "us-west-2",
            "sts",
            "get-caller-identity",
        ]
