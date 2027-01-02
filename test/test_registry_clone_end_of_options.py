"""A dash-led registry ``git_url`` never reaches ``git clone`` as an option.

Two layers: the shared URL gate refuses a remote that starts with ``-`` (or an
``ssh://`` authority that does), and each of the four registry clone argv lists
puts ``--`` before the URL. Ordinary https, scp and ssh remotes are unchanged.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from kiro_crew.apps.git_install import GitInstallError, validate_git_url
from kiro_crew.apps.registry_pipeline import git_targets
from kiro_crew.apps.registry_pipeline.sources import is_clone_host_trusted

_SRC = Path(git_targets.__file__).resolve().parents[1]

#: The four registry clone sites: ``(file, URL variable)``.
_CLONE_SITES = (
    ("registry_pipeline/indexes.py", "git_url"),
    ("routes_art.py", "git_url"),
    ("registry_pipeline/checkout.py", "git_url"),
    ("registry_pipeline/manifests.py", "git_url"),
)

_DASH_LED = (
    "--upload-pack=x@github.com:o/r",
    "-ux@github.com:o/r",
    "--bare@github.com:o/r",
    "ssh://-oProxyCommand=x@github.com/o/r",
)

_LEGIT = (
    "https://github.com/o/r.git",
    "git@github.com:o/r.git",
    "ssh://git@github.com/o/r.git",
)


def _clone_argv_lists(rel: str, var: str) -> list[list[ast.expr]]:
    tree = ast.parse((_SRC / rel).read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.List):
            continue
        consts = [e.value for e in node.elts if isinstance(e, ast.Constant)]
        names = [e.id for e in node.elts if isinstance(e, ast.Name)]
        if "clone" in consts and var in names:
            found.append(node.elts)
    return found


@pytest.mark.parametrize(("rel", "var"), _CLONE_SITES)
def test_each_registry_clone_argv_ends_options_before_the_url(rel: str, var: str) -> None:
    lists = _clone_argv_lists(rel, var)
    assert lists, f"{rel}: no clone argv found"
    for elts in lists:
        at = next(i for i, e in enumerate(elts) if isinstance(e, ast.Name) and e.id == var)
        before = elts[at - 1]
        assert isinstance(before, ast.Constant) and before.value == "--", rel


@pytest.mark.parametrize("url", _DASH_LED)
def test_gate_refuses_a_dash_led_remote(url: str) -> None:
    assert git_targets._git_target_is_unsupported(url) is True
    assert git_targets._git_url_host(url) == ""
    assert git_targets._looks_like_git_url(url) is False
    assert is_clone_host_trusted(url) is False


@pytest.mark.parametrize("url", _LEGIT)
def test_ordinary_remotes_on_a_trusted_host_pass_as_before(url: str) -> None:
    assert git_targets._git_target_is_unsupported(url) is False
    assert git_targets._git_url_host(url) == "github.com"
    assert git_targets._looks_like_git_url(url) is True
    assert is_clone_host_trusted(url) is True


def test_a_dash_inside_a_remote_is_still_fine() -> None:
    """Only a LEADING dash is refused: dashes in user, host or path stay valid."""
    for url in (
        "https://github.com/my-org/my-repo.git",
        "git-user@github.com:my-org/my-repo.git",
        "ssh://deploy-bot@github.com/my-org/my-repo.git",
        "https://-x.example/o/r.git",
    ):
        assert git_targets._git_target_is_unsupported(url) is False, url
    assert is_clone_host_trusted("git-user@github.com:my-org/my-repo.git") is True


@pytest.mark.parametrize("url", ["--upload-pack=x@github.com:o/r", "ssh://-build@github.com/o/r"])
def test_app_install_names_the_leading_dash(url: str) -> None:
    with pytest.raises(GitInstallError, match="starts with '-'"):
        validate_git_url(url)


def test_app_install_still_accepts_an_ordinary_url() -> None:
    assert validate_git_url("https://github.com/o/r.git") == "https://github.com/o/r.git"
