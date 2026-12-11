"""A typed HTTPS URL still clones when gh or glab prefers ssh and no SSH key works.

The clone goes over ssh when the forge CLI's ``git_protocol`` is ssh. When ssh then
refuses to authenticate (``Permission denied (publickey)``, or a host key it cannot
verify), the same validated repository is cloned once over HTTPS, so a public repo
clones and a private one can use the CLI's HTTPS login. Any other ssh failure is
reported as it was. When both attempts fail, the error names each transport.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import clone_setup
from kiro_crew.apps.builtins.auto_improvement.backend.clone_setup import DISABLED_NO_PUSH

_REAL_RUN = subprocess.run

_PUBLICKEY = (
    "Cloning into '/scratch/o--r'...\n"
    "git@github.com: Permission denied (publickey).\n"
    "fatal: Could not read from remote repository.\n"
    "\n"
    "Please make sure you have the correct access rights\n"
    "and the repository exists.\n"
)
_HOST_KEY = "Host key verification failed.\nfatal: Could not read from remote repository.\n"
_UNREACHABLE = (
    "ssh: connect to host github.com port 22: Network is unreachable\n"
    "fatal: Could not read from remote repository.\n"
)
#: An unauthenticated HTTPS clone of a private or missing GitHub repository.
_HTTPS_NO_LOGIN = (
    "Cloning into '/scratch/o--r'...\n"
    "fatal: could not read Username for 'https://github.com': No such device or address\n"
)

#: What each transport answers: the stderr of a failed clone, ``None`` to succeed, or an
#: exception the clone raises.
Outcomes = dict[str, str | BaseException | None]


def _clone_url_of(argv: list[str]) -> str:
    return argv[argv.index("origin", argv.index("clone")) + 1]


def _transport(url: str) -> str:
    return "ssh" if url.startswith("git@") else url.partition("://")[0]


@pytest.fixture
def no_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clone_setup, "_host_is_blocked", lambda host: False)


def _setup(
    tmp_path: Path, url: str, outcomes: Outcomes
) -> tuple[dict, str, list[tuple[list[str], dict[str, str]]]]:
    """Run setup with ``git clone`` faked per transport and every other git call real."""
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    clones: list[tuple[list[str], dict[str, str]]] = []
    isolated = clone_setup._git_env()

    def _run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "clone" not in argv:
            return _REAL_RUN(argv, **kwargs)
        clones.append((list(argv), dict(kwargs["env"])))
        clone_url = _clone_url_of(argv)
        outcome = outcomes[_transport(clone_url)]
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome is not None:
            return subprocess.CompletedProcess(argv, 128, "", outcome)
        dest = argv[-1]
        _REAL_RUN(["git", "init", "-q", dest], check=True, cwd=kwargs["cwd"], env=isolated)
        _REAL_RUN(
            ["git", "-C", dest, "remote", "add", "origin", clone_url],
            check=True,
            cwd=kwargs["cwd"],
            env=isolated,
        )
        return subprocess.CompletedProcess(argv, 0, "", "")

    with mock.patch.object(clone_setup.subprocess, "run", side_effect=_run):
        result, err = clone_setup.setup_safe_clone(url, root)
    return result, err, clones


def _prefer_ssh(monkeypatch: pytest.MonkeyPatch, gh: bool = True, glab: bool = False) -> None:
    monkeypatch.setattr(clone_setup, "_gh_prefers_ssh", lambda: gh)
    monkeypatch.setattr(clone_setup, "_glab_prefers_ssh", lambda host: glab)


def test_a_public_https_url_clones_when_ssh_refuses_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    _prefer_ssh(monkeypatch)

    result, err, clones = _setup(
        tmp_path, "https://github.com/o/r", {"ssh": _PUBLICKEY, "https": None}
    )

    assert err == ""
    assert [_clone_url_of(argv) for argv, _ in clones] == [
        "git@github.com:o/r.git",
        "https://github.com/o/r.git",
    ]
    # The URL that worked is what later fetches and pushes are given.
    assert result["origin_url"] == "https://github.com/o/r.git"
    assert result["push_disabled"] is True
    clone = Path(result["clone"])
    assert clone_setup._origin_urls(clone, push=False) == [DISABLED_NO_PUSH]


def test_the_https_retry_keeps_every_check_of_the_first_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    _prefer_ssh(monkeypatch)

    _, err, clones = _setup(tmp_path, "https://github.com/o/r", {"ssh": _PUBLICKEY, "https": None})

    assert err == ""
    (ssh_argv, ssh_env), (https_argv, https_env) = clones
    safe = list(clone_setup._GIT_SAFE_CONFIG)
    for argv in (ssh_argv, https_argv):
        assert argv[1 : 1 + len(safe)] == safe
        assert [a for a in argv if a.startswith("credential.helper=")] == [
            "credential.helper=!gh auth git-credential"
        ]
    for env in (ssh_env, https_env):
        assert env["GIT_CONFIG_GLOBAL"] == os.devnull
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    # Each attempt may use only its own transport.
    assert ssh_env["GIT_ALLOW_PROTOCOL"] == "ssh"
    assert https_env["GIT_ALLOW_PROTOCOL"] == "https"


def test_a_host_key_refusal_also_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    _prefer_ssh(monkeypatch)

    result, err, clones = _setup(
        tmp_path, "https://github.com/o/r", {"ssh": _HOST_KEY, "https": None}
    )

    assert err == ""
    assert len(clones) == 2
    assert result["origin_url"] == "https://github.com/o/r.git"


def test_a_working_ssh_key_still_clones_over_ssh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    _prefer_ssh(monkeypatch)

    result, err, clones = _setup(
        tmp_path, "https://github.com/o/r", {"ssh": None, "https": "unused"}
    )

    assert err == ""
    assert len(clones) == 1
    assert result["origin_url"] == "git@github.com:o/r.git"


def test_when_both_transports_fail_the_error_names_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    _prefer_ssh(monkeypatch)

    result, err, clones = _setup(
        tmp_path, "https://github.com/o/r", {"ssh": _PUBLICKEY, "https": _HTTPS_NO_LOGIN}
    )

    assert result == {}
    assert len(clones) == 2
    assert err == (
        "git clone failed: over ssh: git@github.com: Permission denied (publickey). "
        "fatal: Could not read from remote repository.; over https: fatal: could not read "
        "Username for 'https://github.com': No such device or address"
    )
    assert not (tmp_path / "root" / "o--r").exists()


def test_a_timed_out_https_retry_still_names_the_ssh_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    _prefer_ssh(monkeypatch)
    timeout = subprocess.TimeoutExpired(["git", "clone"], 300)

    result, err, clones = _setup(
        tmp_path, "https://github.com/o/r", {"ssh": _PUBLICKEY, "https": timeout}
    )

    assert result == {}
    assert len(clones) == 2
    assert "over ssh: git@github.com: Permission denied (publickey)." in err
    assert err.endswith("; over https: timed out after 300s.")


def test_the_https_retry_checks_the_host_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prefer_ssh(monkeypatch)
    answers = iter([False, True])
    seen: list[str] = []

    def _blocked(host: str) -> bool:
        seen.append(host)
        return next(answers)

    monkeypatch.setattr(clone_setup, "_host_is_blocked", _blocked)

    result, err, clones = _setup(
        tmp_path, "https://github.com/o/r", {"ssh": _PUBLICKEY, "https": None}
    )

    assert seen == ["github.com", "github.com"]
    assert result == {}
    assert len(clones) == 1
    assert err.endswith("; over https: URL host is not allowed (blocked address).")


def test_a_reused_fallback_clone_keeps_the_https_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    _prefer_ssh(monkeypatch)
    outcomes: Outcomes = {"ssh": _PUBLICKEY, "https": None}

    first, first_err, _ = _setup(tmp_path, "https://github.com/o/r", outcomes)
    second, second_err, clones = _setup(tmp_path, "https://github.com/o/r", outcomes)

    assert first_err == "" and second_err == ""
    assert second["reused"] is True
    assert clones == []
    assert second["origin_url"] == "https://github.com/o/r.git"


def test_a_reused_ssh_clone_keeps_the_ssh_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    _prefer_ssh(monkeypatch)
    outcomes: Outcomes = {"ssh": None, "https": "unused"}

    _setup(tmp_path, "https://github.com/o/r", outcomes)
    second, err, _ = _setup(tmp_path, "https://github.com/o/r", outcomes)

    assert err == "" and second["reused"] is True
    assert second["origin_url"] == "git@github.com:o/r.git"


def test_an_ssh_failure_that_is_not_an_auth_refusal_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    _prefer_ssh(monkeypatch)

    result, err, clones = _setup(
        tmp_path, "https://github.com/o/r", {"ssh": _UNREACHABLE, "https": None}
    )

    assert result == {}
    assert len(clones) == 1
    assert err == (
        "git clone failed: ssh: connect to host github.com port 22: Network is unreachable "
        "fatal: Could not read from remote repository."
    )


@pytest.mark.parametrize(
    "url",
    ["https://github.com/o/r.git/", "https://github.com/o/r.git", "https://www.github.com/o/r/"],
)
def test_the_retry_rebuilds_the_url_from_the_validated_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None, url: str
) -> None:
    _prefer_ssh(monkeypatch)

    result, err, clones = _setup(tmp_path, url, {"ssh": _PUBLICKEY, "https": None})

    assert err == ""
    assert _clone_url_of(clones[1][0]) == "https://github.com/o/r.git"
    assert result["origin_url"] == "https://github.com/o/r.git"


def test_a_gitlab_ssh_refusal_falls_back_to_https(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    _prefer_ssh(monkeypatch, gh=False, glab=True)

    result, err, clones = _setup(
        tmp_path, "https://gitlab.com/g/sub/p", {"ssh": _PUBLICKEY, "https": None}
    )

    assert err == ""
    assert [_clone_url_of(argv) for argv, _ in clones] == [
        "git@gitlab.com:g/sub/p.git",
        "https://gitlab.com/g/sub/p.git",
    ]
    https_argv, https_env = clones[1]
    assert "credential.helper=!glab auth git-credential" in https_argv
    assert https_env["GITLAB_HOST"] == "gitlab.com"
    assert result["origin_url"] == "https://gitlab.com/g/sub/p.git"


def test_without_gh_the_clone_is_https_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_dns: None
) -> None:
    monkeypatch.setattr(clone_setup.shutil, "which", lambda name: None)
    monkeypatch.setattr(clone_setup, "_glab_prefers_ssh", lambda host: False)

    result, err, clones = _setup(
        tmp_path, "https://github.com/o/r", {"ssh": "unused", "https": _HTTPS_NO_LOGIN}
    )

    assert result == {}
    assert len(clones) == 1
    assert _clone_url_of(clones[0][0]) == "https://github.com/o/r.git"
    assert err == (
        "git clone failed: fatal: could not read Username for 'https://github.com': "
        "No such device or address"
    )
