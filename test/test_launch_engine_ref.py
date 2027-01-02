"""A packaged install's cloud launch pins its own release tag on the clone path.

``kirocrew-ec2.yaml`` defaults ``KirocrewRef`` to ``main``. A checkout ships its
own source, so the default is inert for it; a packaged install has no checkout,
takes the public-repo clone, and with no ref at the call site the instance
installs ``main`` while this machine runs a release —
the remote-crew version gate (``apps.version.versions_compatible``) then
refuses the pair on ``major.minor``. The fix lives in ``ec2.deploy`` because BOTH callers
that can reach the clone path (``launch_engine.RealLaunchEngine.provision`` for
the dashboard, ``wizard._deploy_with_progress`` for the CLI) pass no ref, and a
seam fix covers a caller that does not exist yet.

The tag probe is a ``git ls-remote`` round trip, or with no trusted ``git`` one
HTTPS GET of GitHub's REST API: neither is ever run here, both always mocked.
"""

from __future__ import annotations

import http.client
import io
import os
import subprocess
import urllib.error
import urllib.request

import pytest

import kiro_crew.cloud.source as source_mod
from kiro_crew.cloud import aws, ec2, launch_engine, release_dashboard, sizes

_BOUNDARY_ARN = "arn:aws:iam::123456789012:policy/kirocrew-instance-boundary"


def _template_default(param: str) -> str:
    text = (ec2.Path(ec2.__file__).parent / "templates" / "kirocrew-ec2.yaml").read_text(
        encoding="utf-8"
    )
    block = text.split(f"  {param}:\n", 1)[1]
    for line in block.splitlines():
        if line.strip().startswith("Default:"):
            return line.split("Default:", 1)[1].strip()
    raise AssertionError(f"{param} has no Default in the template")


def _real_deploy(monkeypatch, captured: dict) -> None:
    """Mock every AWS call ``deploy`` makes so the argv it builds can be read."""
    monkeypatch.setattr(source_mod, "find_repo_root", lambda: None)
    monkeypatch.setattr(ec2, "find_stack", lambda *a, **k: None)
    monkeypatch.setattr(source_mod, "ensure_instance_boundary", lambda *a, **k: _BOUNDARY_ARN)
    monkeypatch.setattr(
        source_mod, "upload_source", lambda *a, **k: pytest.fail("no checkout: nothing to upload")
    )
    monkeypatch.setattr(ec2, "discover_network", lambda *a, **k: ("vpc-1", "subnet-1", "igw"))
    monkeypatch.setattr(ec2, "assert_download_hosts_resolvable", lambda *a, **k: None)

    def fake_run(argv, profile="", region="", *, timeout=ec2._DEPLOY_TIMEOUT, proc_sink=None):
        captured["argv"] = argv
        return (0, "ok", "")

    monkeypatch.setattr(aws, "run_aws", fake_run)
    monkeypatch.setattr(
        ec2, "describe", lambda *a, **k: {"instance_id": "i-1", "stack_status": "CREATE_COMPLETE"}
    )


def _overrides(argv: list[str]) -> dict[str, str]:
    """The ``Key=Value`` parameter overrides of a ``cloudformation deploy`` argv."""
    return dict(a.split("=", 1) for a in argv if "=" in a and not a.startswith("-"))


class TestPublicRepoUrl:
    def test_probe_asks_the_remote_the_template_clones(self) -> None:
        """A tag confirmed on one remote and cloned from another proves nothing."""
        assert ec2.PUBLIC_REPO_URL == _template_default("KirocrewRepo")

    def test_https_probe_asks_the_same_repository(self) -> None:
        """The no-git fallback must confirm the tag on the repo the instance clones."""
        from kiro_crew.cloud import github_tag_probe

        owner_repo = ec2.PUBLIC_REPO_URL.removeprefix("https://github.com/").removesuffix(".git")
        api = f"https://api.github.com/repos/{owner_repo}/git/ref/tags/"
        assert github_tag_probe.PUBLIC_TAG_API_URL == api

    def test_template_still_defaults_to_main(self) -> None:
        """The fallback the WARNING promises ("the instance will run main")."""
        assert _template_default("KirocrewRef") == "main"


_TRUSTED_GIT = "/usr/bin/git"


@pytest.fixture
def trusted_git(monkeypatch):
    """A trusted ``git`` resolves; tests that want none override it."""
    monkeypatch.setattr(ec2.platform_compat, "trusted_git_bin", lambda: _TRUSTED_GIT)


class _Response:
    """What ``urllib.request.urlopen`` hands back, reduced to what the probe reads."""

    def __init__(self, status: int) -> None:
        self.status = status

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *exc) -> None:
        return None


class TestReleaseTagExists:
    @pytest.mark.parametrize("windows", [False, True])
    def test_asks_trusted_git_for_exactly_that_tag(self, monkeypatch, trusted_git, windows) -> None:
        """On Windows the argv pins Schannel at command scope: the masked system
        gitconfig is where Git for Windows' installer selects it."""
        monkeypatch.setattr(ec2.platform_compat, "IS_WINDOWS", windows)
        seen: dict = {}

        def fake_run(argv, **kw):
            seen["argv"] = argv
            seen["kw"] = kw
            return subprocess.CompletedProcess(argv, 0, "abc\trefs/tags/v0.7.0\n", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert ec2.release_tag_exists("v0.7.0") is True
        tls = ["-c", "http.sslBackend=schannel"] if windows else []
        assert seen["argv"] == [
            _TRUSTED_GIT,
            *tls,
            "ls-remote",
            "--exit-code",
            "--tags",
            "--",
            ec2.PUBLIC_REPO_URL,
            "refs/tags/v0.7.0",
        ]
        assert seen["kw"]["stdin"] is subprocess.DEVNULL
        assert seen["kw"]["timeout"] == ec2._REF_PROBE_TIMEOUT_SECONDS
        assert seen["kw"]["encoding"] == "utf-8"
        # The pin restores one key; the system and global files stay masked.
        assert seen["kw"]["env"]["GIT_CONFIG_NOSYSTEM"] == "1"
        assert seen["kw"]["env"]["GIT_CONFIG_GLOBAL"] == os.devnull

    def test_git_reads_nothing_anyone_planted(self, monkeypatch, trusted_git) -> None:
        """No inherited GIT_*, no global / system config, no prompt for a credential,
        and no repository-local config from wherever the gateway happens to sit. The
        env half is `code_fingerprint.hardened_git_env`, the gateway's one recipe."""
        monkeypatch.setenv("GIT_DIR", "/somewhere/else/.git")
        monkeypatch.setenv("GIT_SSH_COMMAND", "evil")
        monkeypatch.setenv("HOME", "/home/someone")
        seen: dict = {}

        def fake_run(argv, **kw):
            seen["env"] = kw["env"]
            seen["cwd"] = kw["cwd"]
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        ec2.release_tag_exists("v0.7.0")
        env = seen["env"]
        # Besides the exec-key pins (GIT_CONFIG_COUNT/KEY_n/VALUE_n), nothing.
        pins = {k for k in env if k == "GIT_CONFIG_COUNT" or k.startswith("GIT_CONFIG_KEY_")}
        pins |= {k for k in env if k.startswith("GIT_CONFIG_VALUE_")}
        assert {k for k in env if k.startswith("GIT_")} - pins == {
            "GIT_CONFIG_GLOBAL",
            "GIT_CONFIG_NOSYSTEM",
            "GIT_TERMINAL_PROMPT",
            "GIT_CEILING_DIRECTORIES",
        }
        pinned = {
            env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"]
            for i in range(int(env["GIT_CONFIG_COUNT"]))
        }
        assert pinned["core.fsmonitor"] == "false"
        assert pinned["core.hooksPath"] == os.devnull
        assert env["GIT_CONFIG_GLOBAL"] == os.devnull
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["HOME"] == "/home/someone"
        # Repo-local config is found by walking up from cwd, so the walk starts
        # in the trusted git's own (system, agent-unwritable) directory and the
        # ceiling stops it climbing out of there.
        trusted_dir = ec2.Path(_TRUSTED_GIT).resolve().parent
        assert seen["cwd"] == trusted_dir
        assert env["GIT_CEILING_DIRECTORIES"] == str(trusted_dir)

    def test_env_is_the_shared_hardened_recipe(self, monkeypatch, trusted_git) -> None:
        """One hardened-git env in the codebase; the probe must not grow its own."""
        seen: dict = {}
        monkeypatch.setattr(
            ec2.code_fingerprint, "hardened_git_env", lambda **pins: seen.update(pins) or {"X": "1"}
        )
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda argv, **kw: seen.update(env=kw["env"])
            or subprocess.CompletedProcess(argv, 0, "", ""),
        )
        ec2.release_tag_exists("v0.7.0")
        assert seen["env"] == {"X": "1"}
        assert set(seen) == {"GIT_CEILING_DIRECTORIES", "env"}

    def test_probe_never_runs_from_the_gateway_cwd(
        self, monkeypatch, trusted_git, tmp_path
    ) -> None:
        """A planted `.git/config` in the process cwd must not be what the probe reads."""
        monkeypatch.chdir(tmp_path)
        seen: dict = {}

        def fake_run(argv, **kw):
            seen["cwd"] = kw["cwd"]
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        ec2.release_tag_exists("v0.7.0")
        assert seen["cwd"] != tmp_path
        assert seen["cwd"] == ec2.Path(_TRUSTED_GIT).resolve().parent

    def test_no_trusted_git_is_a_miss_and_never_spawns(self, monkeypatch, caplog) -> None:
        """A PATH shim must not run with the gateway's privileges; no git = no probe.

        A fork has no HTTPS twin to ask, so it must not touch the network either."""
        monkeypatch.setattr(ec2.platform_compat, "trusted_git_bin", lambda: None)
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not spawn"))
        monkeypatch.setattr(
            urllib.request, "urlopen", lambda *a, **k: pytest.fail("a fork has no HTTPS probe")
        )
        with caplog.at_level("WARNING", logger="kiro_crew.cloud.ec2"):
            assert ec2.release_tag_exists("v0.7.0", "https://example.com/fork.git") is False
        assert "no trusted git" in caplog.text

    @pytest.mark.parametrize("repo", ["", ec2.PUBLIC_REPO_URL])
    def test_no_trusted_git_confirms_the_public_tag_over_https(self, monkeypatch, repo) -> None:
        """A machine with no git (most Windows desktops) still pins its own release."""
        monkeypatch.setattr(ec2.platform_compat, "trusted_git_bin", lambda: None)
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not spawn"))
        seen: dict = {}

        def fake_urlopen(request, timeout):
            seen["url"], seen["timeout"] = request.full_url, timeout
            seen["accept"] = request.get_header("Accept")
            seen["agent"] = request.get_header("User-agent")
            return _Response(200)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        assert ec2.release_tag_exists("v0.7.0", repo) is True
        assert seen["url"] == "https://api.github.com/repos/kirodotdev/KiroCrew/git/ref/tags/v0.7.0"
        assert seen["timeout"] == ec2._REF_PROBE_TIMEOUT_SECONDS
        assert seen["accept"] == "application/vnd.github+json"
        assert seen["agent"]

    @pytest.mark.parametrize(
        "exc, answer",
        [
            (urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b"")), False),  # type: ignore[arg-type]
            (urllib.error.HTTPError("u", 403, "rate limited", {}, io.BytesIO(b"")), None),  # type: ignore[arg-type]
            (urllib.error.URLError("no network"), None),
            (
                urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"),
                None,
            ),
            (TimeoutError("timed out"), None),
            (http.client.BadStatusLine("garbled"), None),
        ],
    )
    def test_https_probe_failure_is_a_miss_or_undecided(
        self, monkeypatch, exc, answer, caplog
    ) -> None:
        """Only a 404 says the tag is absent; any other failure could not tell."""
        monkeypatch.setattr(ec2.platform_compat, "trusted_git_bin", lambda: None)

        def raiser(request, timeout):
            raise exc

        monkeypatch.setattr(urllib.request, "urlopen", raiser)
        with caplog.at_level("WARNING"):
            assert ec2.release_tag_exists("v0.7.0") is answer
        assert "v0.7.0" in caplog.text

    def test_explicit_repo_is_the_remote_probed(self, monkeypatch, trusted_git) -> None:
        seen: dict = {}

        def fake_run(argv, **kw):
            seen["argv"] = argv
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert ec2.release_tag_exists("v0.7.0", "https://example.com/fork.git") is True
        assert seen["argv"][-2] == "https://example.com/fork.git"

    @pytest.mark.parametrize("returncode, answer", [(2, False), (128, None)])
    def test_non_zero_exit_is_a_miss_or_undecided(
        self, monkeypatch, trusted_git, returncode, answer, caplog
    ) -> None:
        """2 = no such ref; 128 = the remote could not be reached, so no answer."""
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda argv, **kw: subprocess.CompletedProcess(argv, returncode, "", "fatal"),
        )
        with caplog.at_level("WARNING", logger="kiro_crew.cloud.ec2"):
            assert ec2.release_tag_exists("v0.7.0") is answer
        assert "v0.7.0" in caplog.text

    @pytest.mark.parametrize(
        "exc",
        [
            FileNotFoundError("git"),
            subprocess.TimeoutExpired(["git"], 15.0),
            PermissionError("git"),
        ],
    )
    def test_spawn_failure_is_undecided(self, monkeypatch, trusted_git, exc, caplog) -> None:
        def raiser(argv, **kw):
            raise exc

        monkeypatch.setattr(subprocess, "run", raiser)
        with caplog.at_level("WARNING", logger="kiro_crew.cloud.ec2"):
            assert ec2.release_tag_exists("v0.7.0") is None
        assert "could not probe" in caplog.text


class TestResolvePublicRef:
    def test_hit_returns_this_builds_tag(self, monkeypatch) -> None:
        monkeypatch.setattr(ec2, "__version__", "0.7.0.5")
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.7.0.5")
        probed: list = []

        def fake_exists(ref, repo=""):
            probed.append((ref, repo))
            return True

        monkeypatch.setattr(ec2, "release_tag_exists", fake_exists)
        assert ec2.resolve_public_ref() == "v0.7.0"
        assert probed == [("v0.7.0", "")]

    def test_insider_wheel_tries_rc_tag_second(self, monkeypatch) -> None:
        """release.yml writes `rcN` for `-insider.N` and `-rc.N` tags alike, so a
        miss on the insider spelling probes the rc spelling before giving up."""
        monkeypatch.setattr(ec2, "__version__", "0.7.0rc5")
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.7.0rc5")
        probed: list = []

        def fake_exists(ref, repo=""):
            probed.append(ref)
            return ref == "v0.7.0-rc.5"

        monkeypatch.setattr(ec2, "release_tag_exists", fake_exists)
        assert ec2.resolve_public_ref() == "v0.7.0-rc.5"
        assert probed == ["v0.7.0-insider.5", "v0.7.0-rc.5"]

    def test_insider_hit_stops_at_the_first_tag(self, monkeypatch) -> None:
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.7.0rc5")
        probed: list = []

        def fake_exists(ref, repo=""):
            probed.append(ref)
            return True

        monkeypatch.setattr(ec2, "release_tag_exists", fake_exists)
        assert ec2.resolve_public_ref() == "v0.7.0-insider.5"
        assert probed == ["v0.7.0-insider.5"]

    def test_miss_is_empty_and_says_main(self, monkeypatch, caplog) -> None:
        """The miss is said in words a user can act on: a development build that
        this Kiro Crew may refuse to pair with."""
        monkeypatch.setattr(ec2, "__version__", "0.7.0")
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.7.0")
        monkeypatch.setattr(ec2, "release_tag_exists", lambda ref, repo="": False)
        with caplog.at_level("WARNING", logger="kiro_crew.cloud.ec2"):
            assert ec2.resolve_public_ref() == ""
        text = caplog.text
        assert "could not confirm release tag v0.7.0" in text
        assert "development build from main" in text and "refuse to pair" in text

    def test_undecided_probe_stops_the_launch_naming_the_fix(self, monkeypatch) -> None:
        """A refused certificate must not quietly become an install of main."""
        monkeypatch.setattr(ec2, "__version__", "0.7.0rc5")
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.7.0rc5")
        answers = {"v0.7.0-insider.5": False, "v0.7.0-rc.5": None}
        monkeypatch.setattr(ec2, "release_tag_exists", lambda ref, repo="": answers[ref])
        with pytest.raises(aws.AWSError) as err:
            ec2.resolve_public_ref()
        text = str(err.value)
        assert "v0.7.0-insider.5 / v0.7.0-rc.5" in text
        assert "stopped before creating anything" in text
        assert "certificate store" in text and "HTTPS_PROXY" in text
        # The dashboard's launch job shows the first 400 characters.
        assert len(text) <= 400

    def test_undecided_then_confirmed_pins_the_tag(self, monkeypatch) -> None:
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.7.0rc5")
        answers = {"v0.7.0-insider.5": None, "v0.7.0-rc.5": True}
        monkeypatch.setattr(ec2, "release_tag_exists", lambda ref, repo="": answers[ref])
        assert ec2.resolve_public_ref() == "v0.7.0-rc.5"

    def test_no_trusted_git_and_a_refused_certificate_stops(self, monkeypatch) -> None:
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.7.0")
        monkeypatch.setattr(ec2.platform_compat, "trusted_git_bin", lambda: None)

        def refused(request, timeout):
            raise urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED]")

        monkeypatch.setattr(urllib.request, "urlopen", refused)
        with pytest.raises(aws.AWSError, match="api.github.com"):
            ec2.resolve_public_ref()

    def test_no_trusted_git_still_pins_this_builds_tag(self, monkeypatch) -> None:
        monkeypatch.setattr(ec2, "__version__", "0.7.0")
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.7.0")
        monkeypatch.setattr(ec2.platform_compat, "trusted_git_bin", lambda: None)
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not spawn"))
        monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: _Response(200))
        assert ec2.resolve_public_ref() == "v0.7.0"

    def test_nightly_never_probes(self, monkeypatch, caplog) -> None:
        monkeypatch.setattr(ec2, "__version__", "0.8.0.dev20260922")
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.8.0.dev20260922")
        monkeypatch.setattr(
            ec2, "release_tag_exists", lambda *a, **k: pytest.fail("nightly has no tag to probe")
        )
        with caplog.at_level("WARNING", logger="kiro_crew.cloud.ec2"):
            assert ec2.resolve_public_ref() == ""
        assert "0.8.0.dev20260922" in caplog.text and "will run main" in caplog.text

    def test_probe_targets_the_callers_repo(self, monkeypatch) -> None:
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.7.0")
        probed: list = []
        monkeypatch.setattr(
            ec2, "release_tag_exists", lambda ref, repo="": probed.append(repo) or True
        )
        ec2.resolve_public_ref("https://example.com/fork.git")
        assert probed == ["https://example.com/fork.git"]


class TestDeployPinsTheRef:
    """The seam every launcher passes through, on the real (non-dry) path."""

    def test_public_clone_pins_the_release_tag(self, monkeypatch) -> None:
        captured: dict = {}
        _real_deploy(monkeypatch, captured)
        monkeypatch.setattr(ec2, "resolve_public_ref", lambda repo="": "v0.7.0")

        ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1")

        overrides = _overrides(captured["argv"])
        assert overrides["KirocrewRef"] == "v0.7.0"
        assert "SourceBucket" not in overrides

    def test_probe_miss_keeps_the_template_default(self, monkeypatch) -> None:
        """A parity refusal must never become a boot failure: no ref, not a bad one."""
        captured: dict = {}
        _real_deploy(monkeypatch, captured)
        monkeypatch.setattr(ec2, "resolve_public_ref", lambda repo="": "")

        ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1")

        assert "KirocrewRef" not in _overrides(captured["argv"])

    @pytest.mark.parametrize("tag, said", [("", 1), ("v0.7.0", 0)], ids=["miss", "hit"])
    def test_probe_miss_tells_the_caller_main_stands(self, monkeypatch, tag, said) -> None:
        """The CLI's terminal shows no internal record, so a miss reaches it as a sentence."""
        _real_deploy(monkeypatch, {})
        monkeypatch.setattr(ec2, "resolve_public_ref", lambda repo="": tag)
        notes: list[str] = []

        ec2.deploy(
            tag="t1",
            tier=sizes.default_tier(),
            profile="dev",
            region="us-east-1",
            on_main_fallback=notes.append,
        )

        assert len(notes) == said
        assert all("development build from main" in note for note in notes)

    def test_undecided_probe_creates_nothing(self, monkeypatch) -> None:
        captured: dict = {}
        _real_deploy(monkeypatch, captured)
        monkeypatch.setattr(ec2.release_channel, "__version__", "0.7.0")
        monkeypatch.setattr(ec2, "release_tag_exists", lambda ref, repo="": None)
        monkeypatch.setattr(
            source_mod,
            "ensure_instance_boundary",
            lambda *a, **k: pytest.fail("nothing may be created"),
        )

        with pytest.raises(aws.AWSError):
            ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1")

        assert "argv" not in captured

    def test_explicit_ref_wins_over_the_release_tag(self, monkeypatch) -> None:
        captured: dict = {}
        _real_deploy(monkeypatch, captured)
        monkeypatch.setattr(
            ec2, "resolve_public_ref", lambda repo="": pytest.fail("explicit ref: no probe")
        )

        ec2.deploy(
            tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1", ref="my-branch"
        )

        assert _overrides(captured["argv"])["KirocrewRef"] == "my-branch"

    def test_checkout_ships_source_and_never_probes(self, monkeypatch) -> None:
        captured: dict = {}
        _real_deploy(monkeypatch, captured)
        monkeypatch.setattr(source_mod, "find_repo_root", lambda: object())
        monkeypatch.setattr(source_mod, "upload_source", lambda *a, **k: ("bucket", "key"))
        monkeypatch.setattr(
            ec2, "resolve_public_ref", lambda repo="": pytest.fail("checkout: no probe")
        )

        ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1")

        overrides = _overrides(captured["argv"])
        assert overrides["SourceBucket"] == "bucket"
        assert "KirocrewRef" not in overrides

    def test_dry_run_stays_offline(self, monkeypatch) -> None:
        monkeypatch.setattr(source_mod, "find_repo_root", lambda: None)
        monkeypatch.setattr(aws, "run_aws", lambda *a, **k: pytest.fail("dry run must not hit AWS"))
        monkeypatch.setattr(
            ec2, "resolve_public_ref", lambda repo="": pytest.fail("dry run must not probe")
        )
        r = ec2.deploy(tag="t1", tier=sizes.default_tier(), dry_run=True)
        assert not any(a.startswith("KirocrewRef=") for a in r.argv)

    def test_probe_repo_is_the_clone_repo(self, monkeypatch) -> None:
        captured: dict = {}
        _real_deploy(monkeypatch, captured)
        probed: list = []
        monkeypatch.setattr(
            ec2, "resolve_public_ref", lambda repo="": probed.append(repo) or "v0.7.0"
        )

        ec2.deploy(
            tag="t1",
            tier=sizes.default_tier(),
            profile="dev",
            region="us-east-1",
            repo="https://example.com/fork.git",
        )

        assert probed == ["https://example.com/fork.git"]
        overrides = _overrides(captured["argv"])
        assert overrides["KirocrewRepo"] == "https://example.com/fork.git"
        assert overrides["KirocrewRef"] == "v0.7.0"

    _WHEEL = "https://download.crew.kiro.dev/cli/stable/0.7.0/kirocrew-0.7.0-py3-none-any.whl"
    _SHA = "a" * 64

    @pytest.mark.parametrize("repo", ["", ec2.PUBLIC_REPO_URL], ids=["default", "explicit"])
    def test_public_release_clone_passes_the_signed_dashboard(self, monkeypatch, repo) -> None:
        captured: dict = {}
        _real_deploy(monkeypatch, captured)
        monkeypatch.setattr(ec2, "resolve_public_ref", lambda repo="": "v0.7.0")
        calls: list = []
        monkeypatch.setattr(
            release_dashboard,
            "signed_wheel",
            lambda timeout: calls.append(timeout) or (self._WHEEL, self._SHA),
        )

        ec2.deploy(
            tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1", repo=repo
        )

        overrides = _overrides(captured["argv"])
        assert overrides["DashboardWheelUrl"] == self._WHEEL
        assert overrides["DashboardWheelSha256"] == self._SHA
        assert calls == [ec2._REF_PROBE_TIMEOUT_SECONDS]

    def test_no_signed_dashboard_passes_neither_parameter(self, monkeypatch) -> None:
        captured: dict = {}
        _real_deploy(monkeypatch, captured)
        monkeypatch.setattr(ec2, "resolve_public_ref", lambda repo="": "v0.7.0")
        monkeypatch.setattr(release_dashboard, "signed_wheel", lambda timeout: ("", ""))

        ec2.deploy(tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1")

        overrides = _overrides(captured["argv"])
        assert overrides["KirocrewRef"] == "v0.7.0"
        assert not {"DashboardWheelUrl", "DashboardWheelSha256"} & set(overrides)

    @pytest.mark.parametrize(
        "how", ["explicit-ref", "checkout", "fork", "main-fallback", "dry-run"]
    )
    def test_other_launch_shapes_never_ask_for_the_dashboard(self, monkeypatch, how) -> None:
        captured: dict = {}
        _real_deploy(monkeypatch, captured)
        monkeypatch.setattr(
            release_dashboard,
            "signed_wheel",
            lambda timeout: pytest.fail(f"{how}: no dashboard lookup"),
        )
        monkeypatch.setattr(ec2, "resolve_public_ref", lambda repo="": "v0.7.0")
        kwargs: dict = {"tag": "t1", "tier": sizes.default_tier()}
        if how == "explicit-ref":
            kwargs["ref"] = "v0.7.0"
        elif how == "checkout":
            monkeypatch.setattr(source_mod, "find_repo_root", lambda: object())
            monkeypatch.setattr(source_mod, "upload_source", lambda *a, **k: ("bucket", "key"))
        elif how == "fork":
            kwargs["repo"] = "https://example.com/fork.git"
        elif how == "main-fallback":
            monkeypatch.setattr(ec2, "resolve_public_ref", lambda repo="": "")
        else:
            kwargs["dry_run"] = True

        result = ec2.deploy(**kwargs)

        argv = result.argv if how == "dry-run" else captured["argv"]
        assert not any(a.startswith("DashboardWheel") for a in argv)


class TestLaunchersReachTheSeam:
    """Both entry points that can take the clone path leave the ref to ``deploy``."""

    def test_dashboard_provision_passes_no_ref(self, monkeypatch) -> None:
        seen: dict = {}

        def fake_deploy(**kw):
            seen.update(kw)
            return ec2.DeployResult(
                tag="t1", stack_name="s", region="us-east-1", status="ok", instance_id="i-1"
            )

        monkeypatch.setattr(launch_engine.ec2, "deploy", fake_deploy)
        iid = launch_engine.RealLaunchEngine().provision(
            tag="t1", size_key=sizes.default_tier().key, profile="dev", region="us-east-1"
        )
        assert iid == "i-1"
        assert "ref" not in seen and "ship_source" not in seen

    def test_cli_wizard_passes_no_ref(self, monkeypatch) -> None:
        from kiro_crew.cloud import wizard

        seen: dict = {}

        def fake_deploy(**kw):
            seen.update(kw)
            return ec2.DeployResult(
                tag="t1", stack_name="s", region="us-east-1", status="ok", instance_id="i-1"
            )

        monkeypatch.setattr(wizard.ec2, "deploy", fake_deploy)
        monkeypatch.setattr(wizard, "_stream_progress", lambda *a, **k: None)
        wizard._deploy_with_progress(
            tag="t1", tier=sizes.default_tier(), profile="dev", region="us-east-1"
        )
        assert "ref" not in seen and "ship_source" not in seen
