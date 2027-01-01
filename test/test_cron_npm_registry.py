"""A scheduled job's npm reads the person's registries, never a credential.

The cc and strict tiers hide ``~/.npmrc``; ``cron_npm_registry`` hands the job a copy that
holds only registry addresses. Every case plants a synthetic token and checks that the
copy, the child's environment and the log carry none of it, in any spelling.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import stat
import subprocess
from pathlib import Path
from urllib.parse import unquote

import pytest

from kiro_crew import cron_npm_registry
from kiro_crew.cron_npm_registry import COPY_NAME, USERCONFIG_ENV, npm_registry_env
from kiro_crew.testing.synthetic_credentials import synth
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

TOKEN = "npm_" + synth(36, seed=63440)
MIRROR = "https://mirror.example.test/npm/"
# The resolved path: on Windows only it can start npm.cmd.
NPM = shutil.which("npm")


def line(key: str, url: str) -> str:
    return f"{key}={json.dumps(url)}\n"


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


def _no_token(where: str) -> None:
    for form in (where, unquote(where), where.lower()):
        assert TOKEN.lower() not in form.lower()
    assert "\\u0040" not in where and "\\u003a" not in where


def _run(
    home: Path, scratch: Path, npmrc: str, caplog, env: dict | None = None
) -> tuple[str, dict]:
    (home / ".npmrc").write_text(npmrc, encoding="utf-8", newline="")
    for leftover in scratch.iterdir():
        leftover.unlink()
    child_env = dict(env or {})
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.cron_script"):
        child_env.update(npm_registry_env(scratch, child_env))
    copy = scratch / COPY_NAME
    text = copy.read_text(encoding="utf-8") if copy.exists() else ""
    for where in (
        text,
        repr({k: v for k, v in child_env.items() if k not in (env or {})}),
        caplog.text,
    ):
        _no_token(where)
    return text, child_env


def test_only_registry_lines_reach_the_copy(home, scratch, caplog) -> None:
    npmrc = (
        f"registry={MIRROR}\n"
        f"//other.example.test/:_authToken={TOKEN}\n"
        "email=me@example.test\n"
    )
    text, env = _run(home, scratch, npmrc, caplog)
    assert text == line("registry", MIRROR)
    assert env == {USERCONFIG_ENV: str(scratch / COPY_NAME)}
    if os.name == "posix":
        assert stat.S_IMODE((scratch / COPY_NAME).stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "npmrc",
    [
        f"//mirror.example.test/npm/:_authToken={TOKEN}\nregistry={MIRROR}\n",  # above
        f"registry={MIRROR}\n//mirror.example.test/:_auth={TOKEN}\n",  # below
        f"registry={MIRROR}\n_auth={TOKEN}\n",  # top level
        f"registry={MIRROR}\n//MIRROR.example.test:443/:_password={TOKEN}\n",  # case, port
        # An auth key whose host is a variable the job does not have: assume it is ours.
        f"registry={MIRROR}\n//${{NOT_SET}}/:_authToken={TOKEN}\n",
    ],
)
def test_plain_registry_with_an_auth_line_for_its_host_is_not_passed(
    home, scratch, caplog, npmrc
) -> None:
    assert _run(home, scratch, npmrc, caplog) == ("", {})


def test_auth_key_with_a_variable_host_is_expanded(home, scratch, caplog) -> None:
    npmrc = "registry=https://${H}/\n//${H}/:_authToken=${T}\n"
    text, _env = _run(home, scratch, npmrc, caplog, env={"H": "mirror.example.test", "T": TOKEN})
    assert text == ""


@pytest.mark.parametrize(
    "setting",
    [
        "cafile=/etc/ca.pem",
        "strict-ssl=false",
        "proxy=http://proxy.example.test:3128/",
        "ca[]=PEM",
        "cert=PEMDATA",
        "key=PEMDATA",
    ],
)
def test_a_plain_registry_that_needs_more_settings_is_not_passed(
    home, scratch, caplog, setting
) -> None:
    npmrc = f"registry={MIRROR}\n{setting}\n@acme:registry=https://acme.example.test/\n"
    text, _env = _run(home, scratch, npmrc, caplog)
    assert text == line("@acme:registry", "https://acme.example.test/")


LONG_URL = "https://long.example.test/" + "a" * 4096 + "/"


def test_a_very_long_line_is_skipped_and_the_others_are_kept(home, scratch, caplog) -> None:
    npmrc = (
        f"registry={MIRROR}\n"
        "@long:registry=https://short.example.test/\n"
        f"@long:registry={LONG_URL}\n"  # npm takes this later one, so neither is copied
        "@acme:registry=https://acme.example.test/\n"
    )
    text, _env = _run(home, scratch, npmrc, caplog)
    # The skipped line may be a long sign-in, so the plain registry stays out too.
    assert text == line("@acme:registry", "https://acme.example.test/")


def test_a_value_made_long_by_the_job_env_is_skipped(home, scratch, caplog) -> None:
    npmrc = "@long:registry=${R}\n@acme:registry=https://acme.example.test/\n"
    text, _env = _run(home, scratch, npmrc, caplog, env={"R": LONG_URL})
    assert text == line("@acme:registry", "https://acme.example.test/")


def test_scope_is_always_passed_without_its_sign_in_and_logged(home, scratch, caplog) -> None:
    npmrc = (
        f"@acme:registry=https://me:{TOKEN}@private.example.test/npm/\n"
        f"//private.example.test/npm/:_authToken={TOKEN}\n"
        f"registry=https://me:{TOKEN}@mirror.example.test/\n"
    )
    text, _env = _run(home, scratch, npmrc, caplog)
    assert text == line("@acme:registry", "https://private.example.test/npm/")
    assert "@acme goes to private.example.test without its sign-in" in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        f"https://private.example.test/{TOKEN}/",  # path, the value is also an auth line
        f"https://npm-proxy.example.test/{synth(22, seed=7)}/acme/",  # path, no auth line
        f"https://{synth(24, seed=8)}.example.test/",  # a host label
        "https://private.example.test/%" + f"{ord(TOKEN[0]):02X}{TOKEN[1:]}/",  # encoded
    ],
)
def test_a_url_holding_a_token_is_dropped_scope_too(home, scratch, caplog, url) -> None:
    npmrc = f"@acme:registry={url}\n//private.example.test/:_authToken={TOKEN}\n"
    assert _run(home, scratch, npmrc, caplog)[0] == ""


@pytest.mark.parametrize(
    "segment",
    ["6f1c2b9e-4d3a-4e8f-9b7a-1c2d3e4f5a6b", "abcdefabcdefabcdefabcdefabcdefab", "a1b2c3d4e5f6"],
)
@pytest.mark.parametrize("key", ["registry", "@acme:registry"])
def test_a_path_segment_that_may_be_a_key_is_dropped(home, scratch, caplog, key, segment) -> None:
    url = f"https://feed.example.test/feed/{segment}/"
    assert _run(home, scratch, line(key, url), caplog)[0] == ""


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.example.test/api/v4/projects/12345678/packages/npm/",
        "https://gitlab.example.test/api/v4/groups/4567/-/packages/npm/",
        "https://npm.pkg.github.com/",
        "https://pkgs.dev.azure.com/myorg/myproject/_packaging/myfeed/npm/registry/",
        "https://pkgs.dev.azure.com/myorg/_packaging/myfeed/npm/registry/",
        "https://mydomain-123456789012.d.codeartifact.us-east-1.amazonaws.com/npm/my-repo/",
        "https://artifactory.example.test/artifactory/api/npm/npm-virtual/",
        "https://nexus.example.test/repository/npm-group/",
        "http://localhost:4873/",
    ],
)
def test_common_registry_urls_are_copied(home, scratch, caplog, url) -> None:
    assert _run(home, scratch, line("registry", url), caplog)[0] == line("registry", url)


def test_a_gitlab_project_scope_is_copied(home, scratch, caplog) -> None:
    url = "https://gitlab.example.test/api/v4/projects/12345678/packages/npm/"
    text, _env = _run(home, scratch, line("@acme:registry", url), caplog)
    assert text == line("@acme:registry", url)


def test_a_feed_user_name_in_its_own_url_does_not_drop_the_scope(home, scratch, caplog) -> None:
    feed = "https://pkgs.dev.azure.com/myorg/_packaging/feed/npm/registry/"
    npmrc = (
        f"@myorg:registry={feed}\n"
        "//pkgs.dev.azure.com/myorg/_packaging/feed/npm/registry/:username=myorg\n"
        f"//pkgs.dev.azure.com/myorg/_packaging/feed/npm/registry/:_password={TOKEN}\n"
    )
    text, _env = _run(home, scratch, npmrc, caplog)
    assert text == line("@myorg:registry", feed)
    assert caplog.text.count("@myorg goes to pkgs.dev.azure.com without its sign-in") == 1


@pytest.mark.skipif(os.name != "posix", reason="a directory opens read-only only on POSIX")
def test_a_directory_at_npmrc_sets_nothing_and_closes_its_descriptor(
    home, scratch, monkeypatch
) -> None:
    (home / ".npmrc").mkdir()
    opened: list[int] = []
    closed: list[int] = []
    real_open, real_close = os.open, os.close

    def record_open(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)
        if Path(path) == home / ".npmrc":
            opened.append(fd)
        return fd

    def record_close(fd):
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(cron_npm_registry.os, "open", record_open)
    monkeypatch.setattr(cron_npm_registry.os, "close", record_close)
    assert npm_registry_env(scratch, {}) == {}
    assert len(opened) == 1 and opened[0] in closed


def test_query_and_fragment_are_cut(home, scratch, caplog) -> None:
    npmrc = f"@beta:registry=https://beta.example.test/npm/?token={TOKEN}#{TOKEN}\n"
    text, _env = _run(home, scratch, npmrc, caplog)
    assert text == line("@beta:registry", "https://beta.example.test/npm/")


def test_json_escapes_in_a_quoted_value_read_as_npm_reads_them(home, scratch, caplog) -> None:
    hidden = f"https://bob\\u003a{TOKEN}\\u0040mirror.example.test/"
    text, _env = _run(home, scratch, f'registry="{hidden}"\n', caplog)
    assert text == ""  # npm reads bob:<token>@: a sign-in, so it is dropped


def test_odd_spacing_quotes_cr_comments_and_duplicates_parse_as_npm_does(
    home, scratch, caplog
) -> None:
    npmrc = (
        "; a comment\r\n"
        "# registry=https://commented.example.test/\r\n"
        "registry = https://first.example.test/\r\n"
        f'   registry   =   "{MIRROR}"   \r\n'
        "@acme:registry=https://acme.example.test/a ; trailing comment\r\n"
        "@beta:registry='https://beta.example.test/a;b'\r\n"
        "[x] y=1\r\n"
        f"//unrelated.example.test/:_authToken={TOKEN}\r\n"
    )
    text, _env = _run(home, scratch, npmrc, caplog)
    assert text == (
        line("registry", MIRROR)
        + line("@acme:registry", "https://acme.example.test/a")
        + line("@beta:registry", "https://beta.example.test/a;b")
    )


def test_second_look_cases_never_copy_a_token(home, scratch, caplog) -> None:
    digits = "1234567890" * 3
    npmrc = (
        "@esc:registry=https://host.example.test/\\${NPM_TOKEN}/\n"
        f"//digits.example.test/:_authToken='{digits}'\n"
        f"@d:registry=https://digits.example.test/{digits}/\n"
        "x='" + "[" * 100_000 + "'\n"
    )
    text, _env = _run(home, scratch, npmrc, caplog, env={"NPM_TOKEN": TOKEN})
    assert text == "" and digits not in text


def test_a_section_ends_the_top_level_keys(home, scratch, caplog) -> None:
    text, _env = _run(home, scratch, f"[auth]\nregistry={MIRROR}\n", caplog)
    assert text == ""


def test_env_reference_uses_the_child_env_and_drops_when_unset(home, scratch, caplog) -> None:
    npmrc = "registry=${MIRROR_URL}\n@acme:registry=${NOT_SET}/acme/\n@b:registry=${NO?}https://b.example.test/\n"
    text, env = _run(home, scratch, npmrc, caplog, env={"MIRROR_URL": MIRROR})
    assert text == line("registry", MIRROR) + line("@b:registry", "https://b.example.test/")
    assert env[USERCONFIG_ENV] == str(scratch / COPY_NAME)


def test_a_value_from_undecodable_env_bytes_never_raises(home, scratch, caplog) -> None:
    env = {"SURR": "mirror\udcff.example.test"}
    text, _out = _run(home, scratch, "registry=https://${SURR}/\n", caplog, env=env)
    assert "\\udcff" in text or text == ""


def test_a_user_config_the_person_chose_is_left_alone(home, scratch, caplog) -> None:
    text, env = _run(
        home, scratch, f"registry={MIRROR}\n", caplog, env={"NPM_CONFIG_USERCONFIG": "/x"}
    )
    assert text == "" and env == {"NPM_CONFIG_USERCONFIG": "/x"}


def test_no_npmrc_or_nothing_to_pass_sets_nothing(home, scratch, caplog) -> None:
    assert npm_registry_env(scratch, {}) == {}
    text, env = _run(home, scratch, "registry=file:///etc/passwd\nregistry=not a url\n", caplog)
    assert text == "" and env == {}


@pytest.mark.skipif(os.name != "posix", reason="a mode-0 file and a FIFO are POSIX shapes")
def test_an_unreadable_or_fifo_npmrc_sets_nothing_and_logs_no_value(home, scratch, caplog) -> None:
    npmrc = home / ".npmrc"
    npmrc.write_text(f"registry={MIRROR}\n//x/:_authToken={TOKEN}\n", encoding="utf-8")
    if not (hasattr(os, "geteuid") and os.geteuid() == 0):
        npmrc.chmod(0)
        try:
            with caplog.at_level(logging.DEBUG, logger="kiro_crew.cron_script"):
                assert npm_registry_env(scratch, {}) == {}
        finally:
            npmrc.chmod(0o600)
        assert "PermissionError" in caplog.text
        assert TOKEN not in caplog.text and MIRROR not in caplog.text
    npmrc.unlink()
    os.mkfifo(npmrc)
    assert npm_registry_env(scratch, {}) == {}  # returns at once, never blocks


def test_windows_gets_no_copy(home, scratch, monkeypatch) -> None:
    """The Windows launcher does not hide ~/.npmrc: a copy would only drop its tokens."""
    monkeypatch.setattr(cron_npm_registry.platform_compat, "IS_WINDOWS", True)
    (home / ".npmrc").write_text(f"registry={MIRROR}\n", encoding="utf-8")
    assert npm_registry_env(scratch, {}) == {}


@pytest.mark.skipif(NPM is None, reason="needs a real npm")
def test_real_npm_reads_the_copy_below_a_project_npmrc_and_a_job_override(
    home, scratch, caplog, tmp_path
) -> None:
    _text, env = _run(home, scratch, f"registry={MIRROR}\n@acme:registry={MIRROR}acme/\n", caplog)
    (home / ".npmrc").write_text("", encoding="utf-8")  # the sandbox's empty stand-in
    base = {k: v for k, v in os.environ.items() if not k.lower().startswith("npm_config_")}
    base.update(env, HOME=str(home), npm_config_cache=str(tmp_path / "cache"))
    base["NODE_DISABLE_COMPILE_CACHE"] = "1"  # node would leave a cache in the shared temp

    def get(key: str, cwd: Path, *extra: str) -> str:
        out = subprocess.run(
            [str(NPM), "config", "get", key, *extra],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=cwd,
            env=base,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        return out.stdout.strip()

    assert get("registry", home) == MIRROR
    assert get("@acme:registry", home) == f"{MIRROR}acme/"
    # The way out for a scope the public registry serves: the job names it itself.
    public = "https://registry.npmjs.org/"
    assert get("@acme:registry", home, f"--@acme:registry={public}") == public
    project = tmp_path / "project"
    project.mkdir()
    (project / "package.json").write_text('{"name":"p","version":"1.0.0"}', encoding="utf-8")
    (project / ".npmrc").write_text("registry=https://project.example.test/\n", encoding="utf-8")
    assert get("registry", project) == "https://project.example.test/"


@pytest.mark.skipif(os.name != "posix", reason="the command cron path under test is POSIX")
def test_a_command_cron_child_gets_the_copy_when_the_sandbox_hides_npmrc(home, monkeypatch) -> None:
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
        'cat "$npm_config_userconfig"; env',
        timeout=FALLBACK_TIMEOUT_SECS,
        job_id="npm-registry-test",
    )
    assert result["status"] == "ok", result
    assert line("registry", MIRROR).strip() in result["output"]
    _no_token(result["output"])


@pytest.mark.skipif(os.name != "posix", reason="the script cron path under test is POSIX")
@pytest.mark.parametrize("wrapped", [True, False])
def test_a_script_cron_child_gets_the_copy_only_when_the_sandbox_hides_npmrc(
    home, tmp_path, monkeypatch, wrapped: bool
) -> None:
    from kiro_crew import cron_script

    crew = tmp_path / "crew"
    (crew / "crons").mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setattr("kiro_crew.cron_script.config_dir", lambda: crew)
    monkeypatch.setattr("kiro_crew.agent_scratch.config_dir", lambda: crew)
    monkeypatch.delenv("npm_config_userconfig", raising=False)
    monkeypatch.delenv("NPM_CONFIG_USERCONFIG", raising=False)
    (home / ".npmrc").write_text(
        f"registry={MIRROR}\n//x.example.test/:_authToken={TOKEN}\n", encoding="utf-8"
    )
    script = crew / "crons" / "npm_probe.py"
    script.write_text("def run(ctx):\n    pass\n", encoding="utf-8")
    # A changed argv stands for a sandbox that hides ~/.npmrc; an unchanged one hides nothing.
    monkeypatch.setattr(
        cron_script,
        "wrap_argv",
        lambda argv, **_kw: (["/usr/bin/env", *argv] if wrapped else list(argv), None),
    )
    seen: list[tuple[dict[str, str], str]] = []

    def _record(argv, **kwargs):
        # Read here: the runner removes a scratch dir no child got.
        env = kwargs["env"]
        copy = Path(env[USERCONFIG_ENV]) if USERCONFIG_ENV in env else None
        seen.append((env, copy.read_text(encoding="utf-8") if copy else ""))
        raise OSError("no child in this test")

    monkeypatch.setattr(cron_script, "popen_limited", _record)
    try:
        cron_script.run_script_sandboxed(f"{script}:run", "npm-registry-script")
    except OSError:
        pass
    assert len(seen) == 1
    env, copy = seen[0]
    if not wrapped:
        assert USERCONFIG_ENV not in env
        return
    assert copy == line("registry", MIRROR)
    _no_token(copy + repr(env))
