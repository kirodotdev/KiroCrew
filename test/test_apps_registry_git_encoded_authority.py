"""Clone-host gate: a percent escape in a git-decoded authority has no host.

Git percent-decodes an ``ssh://`` or ``git://`` URL before it splits out the
user and host, so ``ssh://git%40evil.example%2f@github.com/o/r.git`` makes ssh
dial ``git@evil.example``. Read raw, the same text names ``github.com``, a
trusted forge, and the clone would run with ``~/.ssh`` exposed. curl does not
decode an http(s) authority, so an escaped username there keeps its host.
"""

from __future__ import annotations

import pytest

from kiro_crew.apps.registry_pipeline.git_targets import (
    _clone_sandbox_mode,
    _git_target_is_unsupported,
    _git_url_host,
)

_DECODED_ELSEWHERE = [
    "ssh://git%40evil.example%2f@github.com/o/r.git",  # ssh dials git@evil.example
    "ssh://git%3Ax@github.com/o/r.git",  # ssh gets user "git:x"
    "git+ssh://git%40evil.example%2f@github.com/o/r.git",
    "git://evil.example%2f@github.com/o/r.git",  # git dials evil.example
    "ssh://git@%67ithub.com/o/r.git",
]


@pytest.mark.parametrize("url", _DECODED_ELSEWHERE)
def test_an_escaped_authority_has_no_host(url):
    assert _git_url_host(url) == ""
    assert _git_target_is_unsupported(url)
    assert _clone_sandbox_mode(url) == "strict"


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("ssh://git@github.com/o/r.git", "github.com"),
        ("ssh://git@github.com/o/r%20x.git", "github.com"),  # an escape in the path
        ("https://me%40corp.example@github.com/o/r.git", "github.com"),
        ("git@github.com:o/r.git", "github.com"),
    ],
)
def test_a_plain_authority_keeps_its_host(url, host):
    assert _git_url_host(url) == host
    assert not _git_target_is_unsupported(url)


def test_a_plain_ssh_forge_still_exposes_keys():
    assert _clone_sandbox_mode("ssh://git@github.com/o/r.git") == "standard"
