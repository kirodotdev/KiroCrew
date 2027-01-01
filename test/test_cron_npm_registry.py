"""A scheduled job's npm reads the person's registries, never a credential.

The cc and strict tiers hide ``~/.npmrc``; ``cron_npm_registry`` hands the job a copy that
holds only registry addresses. Every case plants a synthetic token and checks that the
copy, the child's environment and the log carry none of it.
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from kiro_crew import cron_npm_registry
from kiro_crew.cron_npm_registry import COPY_NAME, USERCONFIG_ENV, npm_registry_env
from kiro_crew.testing.synthetic_credentials import synth

TOKEN = "npm_" + synth(36, seed=63440)
MIRROR = "https://mirror.example.test/npm/"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(cron_npm_registry.platform_compat, "IS_WINDOWS", False)
    return home


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    path = tmp_path / "scratch"
    path.mkdir()
    return path


def _run(
    home: Path, scratch: Path, npmrc: str, caplog, env: dict | None = None
) -> tuple[str, dict]:
    (home / ".npmrc").write_text(npmrc, encoding="utf-8", newline="")
    child_env = dict(env or {})
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.cron_script"):
        child_env.update(npm_registry_env(scratch, child_env))
    copy = scratch / COPY_NAME
    text = copy.read_text(encoding="utf-8") if copy.exists() else ""
    for where in (text, repr(child_env), caplog.text):
        assert TOKEN not in where
    return text, child_env


def test_only_registry_lines_reach_the_copy(home, scratch, caplog) -> None:
    npmrc = (
        f"registry={MIRROR}\n"
        f"//other.example.test/:_authToken={TOKEN}\n"
        "email=me@example.test\nstrict-ssl=false\nproxy=http://proxy.example.test:8080/\n"
        "cafile=/etc/ca.pem\n"
    )
    text, env = _run(home, scratch, npmrc, caplog)
    assert text == f"registry={MIRROR}\n"
    assert env == {USERCONFIG_ENV: str(scratch / COPY_NAME)}
    if os.name == "posix":
        assert stat.S_IMODE((scratch / COPY_NAME).stat().st_mode) == 0o600


def test_plain_registry_with_an_auth_line_for_its_host_is_not_passed(home, scratch, caplog) -> None:
    for npmrc in (
        f"//mirror.example.test/npm/:_authToken={TOKEN}\nregistry={MIRROR}\n",  # above
        f"registry={MIRROR}\n//mirror.example.test/:_auth={TOKEN}\n",  # below
        f"registry={MIRROR}\n_auth={TOKEN}\n",  # a top-level auth line
    ):
        for leftover in scratch.iterdir():
            leftover.unlink()
        text, env = _run(home, scratch, npmrc, caplog)
        assert text == "" and env == {}


def test_scoped_registry_is_always_passed_without_its_sign_in(home, scratch, caplog) -> None:
    npmrc = (
        f"@acme:registry=https://me:{TOKEN}@private.example.test/npm/\n"
        f"//private.example.test/npm/:_authToken={TOKEN}\n"
        f"registry=https://me:{TOKEN}@mirror.example.test/\n"
    )
    text, _env = _run(home, scratch, npmrc, caplog)
    # The plain registry carried a password: dropped. The scope keeps its address only.
    assert text == "@acme:registry=https://private.example.test/npm/\n"


def test_a_token_in_the_url_path_or_query_never_reaches_the_copy(home, scratch, caplog) -> None:
    npmrc = (
        f"@acme:registry=https://private.example.test/{TOKEN}/\n"
        f"//private.example.test/:_authToken={TOKEN}\n"
        f"@beta:registry=https://beta.example.test/npm/?token={TOKEN}#{TOKEN}\n"
    )
    text, _env = _run(home, scratch, npmrc, caplog)
    assert text == "@beta:registry=https://beta.example.test/npm/\n"


def test_odd_spacing_quotes_cr_comments_and_duplicates_parse_as_npm_does(
    home, scratch, caplog
) -> None:
    npmrc = (
        "; a comment\r\n"
        "# registry=https://commented.example.test/\r\n"
        "registry = https://first.example.test/\r\n"
        f'   registry   =   "{MIRROR}"   \r\n'
        "@acme:registry=https://acme.example.test/ ; trailing comment\r\n"
        f"//unrelated.example.test/:_authToken={TOKEN}\r\n"
    )
    text, _env = _run(home, scratch, npmrc, caplog)
    assert text == f"registry={MIRROR}\n@acme:registry=https://acme.example.test/\n"


def test_env_reference_uses_the_child_env_and_drops_when_unset(home, scratch, caplog) -> None:
    npmrc = "registry=${MIRROR_URL}\n@acme:registry=${NOT_SET}/acme/\n"
    text, env = _run(home, scratch, npmrc, caplog, env={"MIRROR_URL": MIRROR})
    assert text == f"registry={MIRROR}\n"
    assert env[USERCONFIG_ENV] == str(scratch / COPY_NAME)


def test_a_user_config_the_person_chose_is_left_alone(home, scratch, caplog) -> None:
    text, env = _run(
        home, scratch, f"registry={MIRROR}\n", caplog, env={"NPM_CONFIG_USERCONFIG": "/x"}
    )
    assert text == "" and env == {"NPM_CONFIG_USERCONFIG": "/x"}


def test_no_npmrc_or_nothing_to_pass_sets_nothing(home, scratch, caplog) -> None:
    assert npm_registry_env(scratch, {}) == {}
    text, env = _run(home, scratch, "registry=file:///etc/passwd\nregistry=not a url\n", caplog)
    assert text == "" and env == {}


@pytest.mark.skipif(os.name != "posix", reason="a mode-0 file is a POSIX shape")
def test_an_unreadable_npmrc_sets_nothing_and_logs_no_value(home, scratch, caplog) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root reads a mode-0 file")
    npmrc = home / ".npmrc"
    npmrc.write_text(f"registry={MIRROR}\n//x/:_authToken={TOKEN}\n", encoding="utf-8")
    npmrc.chmod(0)
    try:
        with caplog.at_level(logging.DEBUG, logger="kiro_crew.cron_script"):
            assert npm_registry_env(scratch, {}) == {}
    finally:
        npmrc.chmod(0o600)
    assert "PermissionError" in caplog.text
    assert TOKEN not in caplog.text and MIRROR not in caplog.text


def test_windows_gets_no_copy(home, scratch, caplog, monkeypatch) -> None:
    """The Windows launcher does not hide ~/.npmrc: a copy would only drop its tokens."""
    monkeypatch.setattr(cron_npm_registry.platform_compat, "IS_WINDOWS", True)
    (home / ".npmrc").write_text(f"registry={MIRROR}\n", encoding="utf-8")
    assert npm_registry_env(scratch, {}) == {}


@pytest.mark.skipif(shutil.which("npm") is None, reason="needs a real npm")
def test_real_npm_reads_the_copy_below_a_project_npmrc(home, scratch, caplog, tmp_path) -> None:
    _text, env = _run(home, scratch, f"registry={MIRROR}\n@acme:registry={MIRROR}acme/\n", caplog)
    (home / ".npmrc").write_text("", encoding="utf-8")  # the sandbox's empty stand-in
    base = {k: v for k, v in os.environ.items() if not k.lower().startswith("npm_config_")}
    base.update(env, HOME=str(home), npm_config_cache=str(tmp_path / "cache"))
    base["NODE_DISABLE_COMPILE_CACHE"] = "1"  # node would leave a cache in the shared temp

    def get(key: str, cwd: Path) -> str:
        out = subprocess.run(
            ["npm", "config", "get", key],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=cwd,
            env=base,
            timeout=60,
        )
        return out.stdout.strip()

    assert get("registry", home) == MIRROR
    assert get("@acme:registry", home) == f"{MIRROR}acme/"
    project = tmp_path / "project"
    project.mkdir()
    (project / "package.json").write_text('{"name":"p","version":"1.0.0"}', encoding="utf-8")
    (project / ".npmrc").write_text("registry=https://project.example.test/\n", encoding="utf-8")
    assert get("registry", project) == "https://project.example.test/"


@pytest.mark.skipif(os.name != "posix", reason="the command cron path under test is POSIX")
def test_a_command_cron_child_gets_the_copy_when_the_sandbox_hides_npmrc(
    home, tmp_path, monkeypatch
) -> None:
    from kiro_crew import cron_script

    (home / ".npmrc").write_text(
        f"registry={MIRROR}\n//x.example.test/:_authToken={TOKEN}\n", encoding="utf-8"
    )
    monkeypatch.delenv("npm_config_userconfig", raising=False)
    monkeypatch.delenv("NPM_CONFIG_USERCONFIG", raising=False)
    monkeypatch.setattr(cron_script, "_resolve_command_shell", lambda: "/bin/sh")
    # A wrapped argv stands for a sandbox that hides ~/.npmrc; the host needs none.
    monkeypatch.setattr(
        cron_script, "wrap_argv", lambda argv, **_kw: (["/usr/bin/env", *argv], None)
    )
    monkeypatch.setattr(cron_script, "cgroup_scope_argv", lambda argv: argv)
    result = cron_script.run_command_sandboxed(
        'cat "$npm_config_userconfig"; env', timeout=60, job_id="npm-registry-test"
    )
    assert result["status"] == "ok", result
    assert f"registry={MIRROR}" in result["output"]
    assert TOKEN not in result["output"]
