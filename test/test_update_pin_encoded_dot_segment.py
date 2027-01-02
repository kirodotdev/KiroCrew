"""Update source pin: a percent-encoded dot segment cannot escape the pin.

Git percent-decodes a URL remote before it opens it, so
``file:///srv/repos/approved/%2e%2e/evil.git`` opens ``/srv/repos/evil.git``.
The pin's ``*`` spans ``/``, so the dot-segment refusal must read the decoded
components, not the raw text.
"""

from __future__ import annotations

import pytest

from kiro_crew.platform.governance import UpdatePins


@pytest.mark.parametrize(
    "url",
    [
        "file:///srv/repos/approved/%2e%2e/evil.git",
        "file:///srv/repos/approved/%2E%2E/evil.git",
        "file:///srv/repos/approved/.%2e/evil.git",
        "file:///srv/repos/approved/%2e./evil.git",
        "file:///srv/repos/approved/%2e/evil.git",
        "file:///srv/repos/approved/ok%2f..%2fevil.git",
        "file:///srv/repos/approved/ok%5c..%5cevil.git",
    ],
)
def test_encoded_dot_segment_cannot_escape_the_pin(url):
    assert not UpdatePins(source="file:///srv/repos/approved/*").permits_source(url)


@pytest.mark.parametrize(
    "url",
    [
        "file:///srv/repos/approved/my%20repo.git",
        "file:///srv/repos/approved/v1.%2e.git",
        "file:///srv/repos/approved/ok.git",
    ],
)
def test_an_escape_that_is_no_dot_segment_still_matches(url):
    assert UpdatePins(source="file:///srv/repos/approved/*").permits_source(url)


@pytest.mark.parametrize(
    "path",
    ["/srv/mirrors/%2e/crew.git", "/srv/mirrors/%2e%2e/crew.git", "host:mirrors/%2e%2e/crew.git"],
)
def test_a_plain_path_keeps_its_literal_escape(path):
    # git opens a plain or SCP-style path as written, so ``%2e%2e`` is a folder name.
    assert UpdatePins(source=path).permits_source(path)


def test_a_plain_path_dot_segment_is_still_refused():
    assert not UpdatePins(source="/srv/approved/*").permits_source("/srv/approved/../evil.git")
